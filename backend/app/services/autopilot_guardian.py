"""Evaluate the recorded thesis against confirmed structure, flow and positioning."""
import asyncio
from datetime import UTC, datetime, timedelta
import json
from statistics import median
from uuid import uuid4

from app.core.database import get_db
from app.schemas.trading import Broker, OrderRequest, TradeConfirm
from app.services import (
    autopilot_intelligence as intel, autopilot_lifecycle as lifecycle, autopilot_risk, broker_adapters, institutional_store,
    market_sentiment, order_flow, personal_playbook, trading_gateway, trading_risk,
)


def deviations(row, bars, flow, positioning):
    entry = json.loads(row["entry_json"])
    market_data = (entry.get("chart") or {}).get("annotations", {})
    pattern = next((item for item in (entry.get("chart") or {}).get("patterns", [])
                    if item.get("invalidation") and row["direction"] * (entry["price"] - item["invalidation"]) > 0), None)
    direction = row["direction"]
    thresholds = {"POC": market_data.get("poc"),
                  "STRUCTURE": market_data.get("support" if direction > 0 else "resistance"),
                  "PATTERN": pattern and pattern["invalidation"], "INITIAL_STOP": entry.get("stop")}
    result = []
    for name, threshold in thresholds.items():
        if (threshold and direction * (threshold - entry["price"]) < 0 and len(bars) >= 2
                and all(direction * (bar["close"] - threshold) < 0 for bar in bars[-2:])):
            result.append({"id": name, "severity": 4 if name == "INITIAL_STOP" else 3, "value": threshold,
                           "detail": f"连续两根确认 K 线穿越初始 {name} 防线 {threshold:g}"})
    if flow and flow.method in {"aggressor", "quote_estimate", "minute_taker"} and len(bars) >= 4:
        cvd = {bar.timestamp: bar.cvd for bar in flow.bars}
        latest = bars[-4:]
        if (all(bar["timestamp"] in cvd for bar in latest)
                and direction * (latest[-1]["close"] - latest[0]["close"]) > 0
                and direction * (cvd[latest[-1]["timestamp"]] - cvd[latest[0]["timestamp"]]) < 0):
            result.append({"id": "CVD_DIVERGENCE", "severity": 3, "detail": f"价格和 CVD 反向 · {flow.source}"})
    flow_rows, regime = positioning or ([], {})
    numbers = flow_rows[0].get("numbers", {}) if flow_rows else {}
    key = "extra_large_net_flow"
    readings = [float(item["numbers"][key]) for item in flow_rows[1:30]
                if key in item["numbers"] and item["source"] == flow_rows[0]["source"]
                and item.get("currency") == flow_rows[0].get("currency")]
    if key in numbers and len(readings) >= 10 and direction * float(numbers[key]) < -2 * median(map(abs, readings)):
        result.append({"id": "BLOCK_FLOW", "severity": 3, "detail": f"超大单净流反转 · {flow_rows[0]['source']}"})
    ranks = regime.get("percentiles") or {}
    if all(ranks.get(metric, 0) > .95 for metric in ("social_heat", "turnover")):
        result.append({"id": "CROWDING", "severity": 3, "detail": "社交热度和换手率均超过三年95%历史分位"})
    coverage = {"cvd": flow.source if flow else None, "positioning": regime.get("status", "unavailable"),
                "social_and_turnover_3y": all(metric in ranks for metric in ("social_heat", "turnover"))}
    return result, coverage


def positions_for(market, symbol):
    with get_db() as conn:
        return conn.execute("""SELECT p.*,u.name,u.email,u.role,u.workspace_tier FROM autopilot_position_lifecycle p
            JOIN users u ON u.id=p.user_id WHERE p.market=? AND p.symbol=? AND p.closed_at IS NULL
              AND u.status='active' AND u.deleted_at IS NULL""", (market, symbol)).fetchall()


def advance(owner, key, stamp, triggered):
    with get_db() as conn:
        return conn.execute("""UPDATE autopilot_position_lifecycle SET last_evaluated_at=?,
            status=CASE WHEN ? THEN 'WARNING_TRIGGERED' ELSE 'ACTIVE' END
            WHERE user_id=? AND position_id=? AND closed_at IS NULL AND coalesce(last_evaluated_at,0)<?""",
            (stamp, triggered, owner, key, stamp)).rowcount


async def evaluate(event, policies):
    if autopilot_risk.now_ms() - event.occurred_at > 15 * 60_000:
        return
    rows = await asyncio.to_thread(positions_for, event.market, event.symbol)
    eligible = [row for row in rows if row["opened_at"] < event.occurred_at and (row["last_evaluated_at"] or 0) < event.occurred_at
                and (row["broker"] == "PAPER") == event.data["paper"]]
    if not eligible:
        return
    cutoff = datetime.fromtimestamp(event.occurred_at / 1000, UTC)
    scope = f"{event.market}:{event.symbol}"
    chart, flow, positioning = await asyncio.gather(
        lifecycle.optional(lifecycle.technical(event.market, event.symbol, event.occurred_at, "5m", 90)),
        lifecycle.optional(order_flow.flow(event.market, event.symbol, "5m", True, event.occurred_at)),
        lifecycle.optional(asyncio.to_thread(institutional_store.records, "positioning", scope, cutoff, 1800, since=cutoff-timedelta(days=1095))),
    )
    if not chart:
        raise RuntimeError("Guardian's confirmed chart is unavailable")
    regime = market_sentiment.positioning(positioning or [], cutoff)
    for row in eligible:
        owner = row["user_id"]
        policy = await policies(owner, row["broker"])
        if "THESIS_GUARDIAN" not in policy["enabled_daemons"]:
            continue
        signals, coverage = deviations(row, chart["bars"], flow, (positioning or [], regime))
        if signals:
            evidence = json.loads(row["entry_json"])
            actions = []
            if policy["autonomy_level"] != "L1":
                if evidence.get("stop"):
                    actions.append({"action_id": "break_even", "label": "上移止损至成本保本线", "action_type": "ADJUST_STOP_LOSS",
                                    "target_price": row["basis"]})
                actions.append({"action_id": "trim_half", "label": "减半仓位", "action_type": "PARTIAL_CLOSE", "close_ratio": .5})
            priority = max(signal["severity"] for signal in signals)
            intel.publish(owner, event, f"GUARDIAN:{row['broker']}", row["position_id"], priority, {
                "guardian_id": row["position_id"], "position_id": row["position_id"], "symbol": row["symbol"], "market": row["market"],
                "severity": intel.LABELS[priority], "headline": f"{row['symbol']} 持仓逻辑预警",
                "original_thesis": evidence.get("thesis") or "手动开仓：按初始止损与确认结构监测。",
                "current_deviations": [signal["detail"] for signal in signals], "recommended_actions": actions, "coverage": coverage,
            }, price=chart["bars"][-1]["close"])
        if advance(owner, row["position_id"], event.occurred_at, bool(signals)):
            await asyncio.to_thread(personal_playbook.project_guardian, lifecycle.get(owner, row["position_id"]))


async def act(user, alert, action):
    if not alert["kind"].startswith("GUARDIAN:") or action.kind not in {item["action_type"] for item in alert["recommended_actions"]}:
        raise PermissionError("This guardian action is not available")
    row = lifecycle.get(user.id, alert["position_id"])
    if not row or row["closed_at"] or row["status"] != "WARNING_TRIGGERED":
        raise LookupError("Active alerted position not found")
    if autopilot_risk.now_ms() - alert["occurred_at"] > 30 * 60_000:
        raise PermissionError("Guardian action expired")
    broker: Broker = row["broker"]
    if (await autopilot_risk.policy(user.id, broker))["effective"]["autonomy_level"] == "L1":
        raise PermissionError("L1 is read-only")
    venue = broker_adapters.adapter(user, broker)
    snapshot = await venue.account(user.id)
    holding = next((item for item in snapshot.positions if (item.market, item.symbol) == (row["market"], row["symbol"])
                    and item.quantity * row["direction"] > 0), None)
    if not holding or holding.mark is None:
        raise PermissionError("A verified holding and mark are required")
    if action.kind == "ADJUST_STOP_LOSS":
        price = holding.average_price
        if row["direction"] * (holding.mark - price) <= 0:
            raise ValueError("The mark has not moved beyond break-even")
        stops = [order for order in await trading_gateway.sync_orders(user, broker)
                 if order.market == row["market"] and order.symbol == row["symbol"] and order.bracket == "SL"
                 and not order.read_only and order.status == "OPEN" and order.entry_price
                 and row["direction"] * (price - order.entry_price) > 0]
        if not stops:
            raise ValueError("No eligible protective stops can be tightened")
        if broker == "PAPER":
            from app.services import paper_trading as paper

            with get_db() as conn:
                conn.execute("BEGIN IMMEDIATE")
                for order in stops:
                    _, new = paper.order_row(conn, user.id, order.order_id)
                    if new.revision != order.revision or new.status != "OPEN":
                        raise ValueError("Protective orders changed")
                    paper.save(conn, new.model_copy(update={"entry_price": price, "revision": new.revision + 1}))
            return {"adjusted": len(stops), "target_price": price}
        if len(stops) > 1:
            raise ValueError("Review multiple live protective stops through the broker")
        return await trading_gateway.change_order(user, broker, stops[0].order_id, stops[0].revision, price=price)
    qty = trading_risk.floor_lot(abs(holding.quantity) / 2, trading_risk.lot(holding.market))
    if qty <= 0:
        raise ValueError("Half the position is smaller than one tradable lot")
    order = OrderRequest(market=holding.market, symbol=holding.symbol, broker=broker, quantity=qty, order_type="MARKET",
                         side="SELL" if holding.quantity > 0 else "BUY", reduce_only=True,
                         client_id=f"guard_{alert['id'].replace('-', '')}")
    existing = trading_gateway.idempotent(user, order)
    if existing:
        return existing
    preview = await trading_gateway.preview(user, order)
    return await trading_gateway.place(user, TradeConfirm(token=preview.token, confirm_live=broker != "PAPER"))
