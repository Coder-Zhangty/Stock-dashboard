"""Capture trade lifecycles at the execution boundary, then enrich immutable fill evidence."""
import asyncio
from datetime import UTC, datetime
import json
from math import isfinite
from types import SimpleNamespace
from uuid import uuid4

import httpx
from fastapi.encoders import jsonable_encoder

from app.core.config import settings
from app.core.database import get_db
from app.services import (
    autopilot_events as events, canvas_agent, institutional_finance, institutional_research, institutional_store, knowledge_patterns, market_sentiment,
    personal_playbook, research_center_finance, research_facts, ta,
)
from app.services.indicator_clock import confirmed_bars
from app.services.market_gateway import load_series


def fill(conn, owner, order, qty, price, stamp, *, fee=None, bar=None, timing="VENUE_RECONCILIATION"):
    if not settings.autopilot_enabled or qty <= 0 or price <= 0:
        return
    current = conn.execute("""SELECT * FROM autopilot_position_lifecycle
        WHERE user_id=? AND broker=? AND market=? AND symbol=? AND closed_at IS NULL""",
        (owner, order.broker, order.market, order.symbol)).fetchone()
    side = 1 if order.side == "BUY" else -1
    evidence = {"order_id": order.order_id, "price": price, "quantity": qty, "observed_at": stamp, "timing": timing,
                "bar": bar.model_dump(mode="json") if bar else None, "stop": order.stop_loss_price,
                "target": order.take_profit_price, "actual_fees": fee, "thesis": None}
    if current and current["direction"] != side:
        size = min(current["quantity"], qty)
        net = current["direction"] * (price - current["basis"]) * size - (fee or 0) * size / qty
        left = current["quantity"] - size
        if left <= 1e-9:
            conn.execute("""UPDATE autopilot_position_lifecycle SET quantity=0,closed_at=?,status='CLOSED',
                realized=realized+?,exit_json=? WHERE position_id=?""",
                (stamp, net, json.dumps(evidence), current["position_id"]))
            events.enqueue(conn, "FILL", f"{current['position_id']}:closed", stamp, {"position_id": current["position_id"], "closed": True},
                           market=order.market, symbol=order.symbol, owner=owner)
        else:
            conn.execute("UPDATE autopilot_position_lifecycle SET quantity=?,realized=realized+? WHERE position_id=?",
                         (left, net, current["position_id"]))
        qty -= size
        fee = (fee or 0) * qty / (qty + size)
        current = None
    if qty <= 1e-9 or order.reduce_only:
        return
    if current:
        total = current["quantity"] + qty
        basis = (current["basis"] * current["quantity"] + price * qty) / total
        conn.execute("""UPDATE autopilot_position_lifecycle SET quantity=?,basis=?,opening_value=opening_value+?,realized=realized-?
            WHERE position_id=?""", (total, basis, price * qty, fee or 0, current["position_id"]))
        return
    draft = conn.execute("SELECT payload_json FROM staged_draft_orders WHERE user_id=? AND order_id=?", (owner, order.order_id)).fetchone()
    if draft:
        evidence["thesis"] = json.loads(draft["payload_json"]).get("thesis_summary")
    key = uuid4().hex
    conn.execute("""INSERT INTO autopilot_position_lifecycle
        (position_id,user_id,broker,market,symbol,direction,quantity,basis,opened_at,opening_value,realized,entry_json)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (key, owner, order.broker, order.market, order.symbol, side, qty, price, stamp, price * qty, -(fee or 0), json.dumps(evidence)))
    events.enqueue(conn, "FILL", f"{key}:opened", stamp, {"position_id": key, "closed": False},
                   market=order.market, symbol=order.symbol, owner=owner)


def venue_fill(conn, owner, order, stamp):
    if (not settings.autopilot_enabled or order.broker == "PAPER" or order.broker in streaming_brokers()
            or not order.filled_price or order.filled_qty <= 0):
        return
    last = conn.execute("SELECT total_qty,total_value FROM autopilot_observed_fills WHERE user_id=? AND broker=? AND order_id=?",
                        (owner, order.broker, order.order_id)).fetchone()
    qty = order.filled_qty - (last["total_qty"] if last else 0)
    total = order.filled_qty * order.filled_price
    if qty <= 1e-9:
        return
    price = (total - (last["total_value"] if last else 0)) / qty
    if price <= 0 or not isfinite(price):
        return
    fill(conn, owner, order, qty, price, order.filled_at or stamp, timing="VENUE" if order.filled_at else "VENUE_RECONCILIATION")
    conn.execute("""INSERT INTO autopilot_observed_fills VALUES(?,?,?,?,?)
        ON CONFLICT(user_id,broker,order_id) DO UPDATE SET total_qty=excluded.total_qty,total_value=excluded.total_value""",
        (owner, order.broker, order.order_id, order.filled_qty, total))


def streaming_brokers():
    return {item.strip().upper() for item in settings.autopilot_fill_brokers.split(",") if item.strip()} - {"PAPER"}


def record_broker_fill(body):
    stamp = int(body.timestamp.timestamp() * 1000)
    # Replay is supported, but the broker bridge must send data in execution-time order.
    if not 0 <= events.now_ms() - stamp <= 7 * 86_400_000:
        raise ValueError("Execution time is unavailable, in the future, or outside the replay window")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        prior = conn.execute("SELECT max(occurred_at) FROM autopilot_fill_receipts WHERE user_id=? AND broker=?",
                             (body.user_id, body.broker)).fetchone()[0]
        if not conn.execute("INSERT OR IGNORE INTO autopilot_fill_receipts VALUES(?,?,?,?)",
                            (body.user_id, body.broker, body.execution_id, stamp)).rowcount:
            return False
        if prior is not None and stamp < prior:
            raise ValueError("Executions must be replayed in timestamp order")
        fields = SimpleNamespace(order_id=body.order_reference, market=body.market, symbol=body.symbol, side=body.side,
            broker=body.broker, stop_loss_price=body.initial_stop, take_profit_price=body.target, reduce_only=body.reduce_only)
        fill(conn, body.user_id, fields, body.quantity, body.price, stamp, fee=body.fee, timing="VENUE")
    return True


def mark(conn, market, symbol, bar, opened, closed, broker=None, exclude_paper=False):
    if not settings.autopilot_enabled:
        return
    rows = conn.execute("""SELECT position_id,direction,basis,mfe,mae FROM autopilot_position_lifecycle
        WHERE market=? AND symbol=? AND closed_at IS NULL AND opened_at<=? AND (? IS NULL OR broker=?)
        AND (?=0 OR broker!='PAPER')""", (market, symbol, opened, broker, broker, exclude_paper)).fetchall()
    for row in rows:
        high, low = ((bar.high, bar.low) if row["direction"] == 1 else (bar.low, bar.high))
        favorable = (high / row["basis"] - 1) * row["direction"]
        adverse = (low / row["basis"] - 1) * row["direction"]
        conn.execute("UPDATE autopilot_position_lifecycle SET mfe=max(coalesce(mfe,0),?),mae=min(coalesce(mae,0),?) WHERE position_id=?",
                     (favorable, adverse, row["position_id"]))
    if rows:
        events.enqueue(conn, "MARK", f"{closed}:{broker or 'all'}", closed, {"bar": bar.model_dump(mode="json"), "paper": broker == "PAPER"},
                       market=market, symbol=symbol)


async def optional(awaitable, seconds=9):
    try:
        async with asyncio.timeout(seconds):
            return await awaitable
    except (TimeoutError, OSError, RuntimeError, LookupError, ValueError, httpx.HTTPError):
        return None


def finite(value):
    return float(value) if value is not None and isfinite(float(value)) else None


async def technical(market, symbol, stamp, timeframe="1D", count=90):
    series = await load_series(symbol, market, timeframe, count)
    bars = [bar for bar, _ in confirmed_bars(series, (market,), stamp)]
    if not bars:
        return None
    rows = bars[-60:]
    closes = [bar.close for bar in rows]
    baseline = rows[-21:-1]
    average_volume = sum(row.volume for row in baseline) / len(baseline) if baseline else 0
    profile = await asyncio.to_thread(research_facts.profile_levels, rows)
    poc, vah, val = profile or (None, None, None)
    atr = ta.atr([item.high for item in rows], [item.low for item in rows], closes, 14)[-1] if len(rows) >= 15 else None
    support = min((row.low for row in baseline), default=None)
    resistance = max((row.high for row in baseline), default=None)
    bullish_divergence = None
    if len(rows) >= 36:
        rsi = ta.rsi(closes, 14)
        first = min(range(len(rows) - 20, len(rows) - 5), key=lambda index: rows[index].low)
        latest = min(range(len(rows) - 5, len(rows)), key=lambda index: rows[index].low)
        if finite(rsi[first]) is not None and finite(rsi[latest]) is not None:
            bullish_divergence = bool(rows[latest].low < rows[first].low and rsi[latest] > rsi[first])
    study = {"atr14": finite(atr), "ema20": finite(ta.ema(closes, 20)[-1]) if len(rows) >= 20 else None,
             "bullish_divergence": bullish_divergence}
    structure = ("BREAKOUT" if resistance and closes[-1] > resistance else
                 "BREAKDOWN" if support and closes[-1] < support else "RANGE")
    patterns = knowledge_patterns.detect([knowledge_patterns.Candle(bar.open, bar.high, bar.low, bar.close, bar.volume) for bar in rows],
                                         use_volume=series.volume_unit != "none")
    return {"source": series.source, "as_of": stamp, "timeframe": timeframe,
            "bars": [bar.model_dump(mode="json") for bar in rows], "annotations": {"poc": poc, "vah": vah, "val": val,
            "support": support, "resistance": resistance}, "indicators": study, "structure": structure,
            "patterns": [{"id": key, "name": kind, "context": context, "invalidation": stop} for key, kind, context, stop, _ in patterns],
            "volume_ratio": rows[-1].volume / average_volume if average_volume > 0 else None,
            "return_pct": (closes[-1] / closes[-2] - 1) if len(closes) > 1 and closes[-2] > 0 else None}


async def snapshot(market, symbol, stamp):
    cutoff = datetime.fromtimestamp(stamp / 1000, UTC)
    flags = research_center_finance.features()
    chart, intraday, f10, sentiment, surprise, earnings = await asyncio.gather(
        optional(technical(market, symbol, stamp)),
        optional(technical(market, symbol, stamp, "5m", 120)),
        optional(institutional_finance.financial_review(market, symbol, cutoff)) if market != "CRYPTO" and "institutional" in flags else absent(),
        optional(market_sentiment.dashboard(market, f"{market}:{symbol}", cutoff)) if "sentiment" in flags else absent(),
        optional(institutional_research.consensus_for(market, symbol, cutoff)) if market != "CRYPTO" and "institutional" in flags else absent(),
        optional(asyncio.to_thread(institutional_store.next_earnings, f"{market}:{symbol}", cutoff)) if market != "CRYPTO" else absent(),
    )
    valuation = f10.get("valuation", {}) if f10 else {}
    fear = sentiment.get("market_fear_greed", {}).get("score") if sentiment else None
    features = {"market": market, "symbol": symbol, "structure": chart and chart["structure"],
                "patterns": [item["name"] for item in chart["patterns"]] if chart else [],
                "volume_ratio": chart and chart["volume_ratio"], "fear_greed": finite(fear),
                **{name: finite(valuation.get(metric, {}).get("percentiles", {}).get("3", {}).get("rank"))
                   for name, metric in (("pe_percentile", "pe_ttm"), ("pb_percentile", "pb"))}}
    return jsonable_encoder({"chart": chart, "intraday_chart": intraday, "f10": f10, "fear_greed": fear,
                             "catalyst": surprise and surprise.get("surprise"),
                             "next_earnings": earnings, "features": features, "as_of": stamp})


async def absent():
    return None


def get(owner, key):
    with get_db() as conn:
        return conn.execute("SELECT * FROM autopilot_position_lifecycle WHERE user_id=? AND position_id=?", (owner, key)).fetchone()


async def review(user, archive):
    classification = archive["classification"]
    fallback = {
        "DISCIPLINED_LOSS": "按初始失效条件退出，亏损属于计划内结果。",
        "UNPLANNED_GAIN": "盈利但持仓跌破初始风控线，不能据此确认纪律有效。",
        "INSUFFICIENT_EVIDENCE": "开仓纪律或持仓路径证据不全，无法归因。",
        "FOLLOWED": "已观察到的成交与初始风险条件一致。",
    }[classification]
    try:
        provider, _, model, runtime = await asyncio.to_thread(canvas_agent.routed_model, user, None, "multi_agent_debate")
        if provider == "mock" or not runtime or not runtime.api_key:
            return fallback
        data = {key: archive[key] for key in ("classification", "return_pct", "mfe", "mae")}
        response = await optional(canvas_agent.completion(runtime, {"model": model, "max_tokens": 130, "messages": [
            {"role": "system", "content": "用不超过100汉字复述既定纪律分类与交易复盘建议，不得重新分类或添加事实。"},
            {"role": "user", "content": json.dumps(data)},
        ]}), 5)
        text = response.get("content") if response else None
        return text.strip()[:100] if isinstance(text, str) and text.strip() else fallback
    except (RuntimeError, PermissionError, ValueError):
        return fallback


async def on_fill(user, event):
    key = event.data["position_id"]
    current = await asyncio.to_thread(get, user.id, key)
    if not current:
        return
    entry = json.loads(current["entry_json"])
    if "features" not in entry:
        entry |= await snapshot(current["market"], current["symbol"], current["opened_at"])
    archived = current["archive_json"]
    if current["closed_at"] and not archived:
        exit_ = json.loads(current["exit_json"])
        exit_ |= await snapshot(current["market"], current["symbol"], current["closed_at"])
        performance = current["realized"] / current["opening_value"]
        baseline = entry.get("stop")
        breached = baseline and current["mae"] is not None and current["mae"] < current["direction"] * (baseline / entry["price"] - 1)
        stopped = baseline and current["direction"] * (exit_["price"] - baseline) <= 0
        kind = ("UNPLANNED_GAIN" if performance > 0 and breached else
                "DISCIPLINED_LOSS" if performance <= 0 and stopped else "FOLLOWED" if baseline and current["mae"] is not None and not breached
                else "INSUFFICIENT_EVIDENCE")
        archive = {"entry": entry, "exit": exit_, "return_pct": performance, "mfe": current["mfe"], "mae": current["mae"],
                   "classification": kind, "realized_pnl": current["realized"], "fees_verified": current["broker"] == "PAPER"}
        archive["comment"] = await review(user, archive)
        archived = json.dumps(archive, ensure_ascii=False)
    with get_db() as conn:
        conn.execute("""UPDATE autopilot_position_lifecycle SET entry_json=?,archive_json=coalesce(archive_json,?),
            archive_version=CASE WHEN ? IS NULL THEN archive_version ELSE 1 END WHERE user_id=? AND position_id=?""",
            (json.dumps(entry, ensure_ascii=False), archived, archived, user.id, key))
    await asyncio.to_thread(personal_playbook.project_guardian, get(user.id, key))


def list_positions(owner, closed, limit=50):
    with get_db() as conn:
        rows = conn.execute("""SELECT * FROM autopilot_position_lifecycle WHERE user_id=? AND
                (closed_at IS NOT NULL)=? ORDER BY coalesce(closed_at,opened_at) DESC LIMIT ?""", (owner, closed, limit)).fetchall()
    return [{key: row[key] for key in ("position_id", "broker", "market", "symbol", "direction", "quantity", "basis", "opened_at",
                                     "closed_at", "status", "mfe", "mae", "last_evaluated_at")} |
            {"entry": json.loads(row["entry_json"]), "archive": json.loads(row["archive_json"]) if row["archive_json"] else None}
            for row in rows]
