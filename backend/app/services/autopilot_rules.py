"""L3 paper execution of a signed, finite rule over confirmed candles."""
import asyncio
from hashlib import sha256
from hmac import compare_digest, digest
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException

from app.core.config import settings
from app.core.database import get_db
from app.schemas.autopilot import DraftSpec
from app.schemas.cloud_workspace import Contract
from app.schemas.trading import OrderRequest
from app.services import autopilot_risk as risk, autopilot_workspace as workspace, broker_adapters, paper_trading as paper, trading_gateway
from app.services import autopilot_events as events
from app.services.indicator_clock import confirmed_bars
from app.services.market_gateway import load_series


class Rule(Contract):
    version: Literal[1] = 1
    draft: DraftSpec

    def crossed(self, before, after):
        entry = float(self.draft.entry_price)
        if self.draft.side == "BUY":
            return before.close < entry <= after.close
        return before.close > entry >= after.close

    def trailing_stop(self, close):
        entry, stop = float(self.draft.entry_price), float(self.draft.stop_loss_price)
        distance = abs(entry - stop)
        return close - distance if self.draft.side == "BUY" else close + distance

    def request(self, key):
        return OrderRequest(**self.draft.model_dump(include={"market", "symbol", "side", "broker", "entry_price",
            "stop_loss_price", "take_profit_price", "order_type"}), quantity=self.draft.recommended_qty, client_id=key)


async def require_l3(user):
    if (await risk.policy(user.id, "PAPER"))["effective"]["autonomy_level"] != "L3":
        raise PermissionError("Effective L3 permission is required for paper rule hosting")


def disarm(user_id):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""UPDATE staged_draft_orders SET status='REJECTED',revision=revision+1
            WHERE user_id=? AND status='RULE_ARMED'""", (user_id,))
        conn.execute("""UPDATE trade_orders SET status='CANCELLED',order_json=json_set(order_json,'$.status','CANCELLED',
            '$.revision',json_extract(order_json,'$.revision')+1,'$.venue_notice','L3_PERMISSION_REVOKED')
            WHERE user_id=? AND broker='PAPER' AND status='OPEN' AND client_id IN (
                SELECT id FROM autopilot_rules WHERE user_id=? AND status='ORDERED')""", (user_id, user_id))
        conn.execute("UPDATE autopilot_rules SET status='REJECTED',last_error='L3_PERMISSION_REVOKED' WHERE user_id=? AND status IN ('ARMED','ORDERED')",
                     (user_id,))


def backtest(rule, bars):
    """Use the same next-bar limit and deterministic stop/target ordering as paper execution."""
    request = rule.request("rule-backtest")
    simulated = paper.make_order(request)
    position, pending, result, triggers, closed = None, False, 0.0, 0, 0
    direction = 1 if request.side == "BUY" else -1
    for previous, bar in zip(bars, bars[1:]):
        if position is not None:
            price, stop = position
            protection = simulated.model_copy(update={"side": "SELL" if direction == 1 else "BUY",
                "order_type": "STOP", "entry_price": stop, "bracket": "SL"})
            target = protection.model_copy(update={"order_type": "LIMIT", "entry_price": request.take_profit_price, "bracket": "TP"})
            for leg in sorted((protection, target), key=lambda item: paper.bar_priority(item, bar)):
                if (execution := paper.executable_price(leg, bar)) is not None:
                    result += direction * (execution - price) - paper.FEE * (price + execution)
                    position = None
                    closed += 1
                    break
            if position is not None:
                next_stop = rule.trailing_stop(bar.close)
                position = (price, max(stop, next_stop) if direction == 1 else min(stop, next_stop))
        elif pending:
            if (entry := paper.conditioned_entry(simulated, bar)) is not None:
                position = (entry, request.stop_loss_price)
                pending = False
        elif rule.crossed(previous, bar):
            triggers += 1
            pending = True
    return {"confirmed_bars": len(bars), "triggers": triggers, "completed_positions": closed,
            "net_result_per_unit": round(result, 8), "validated": len(bars) >= 60 and closed > 0}


def canonical(rule):
    return rule.model_dump_json()


def signature(owner, payload):
    risk.private_url()
    return digest(settings.autopilot_risk_token.encode(), f"autopilot-rule-v1:{owner}:{payload}".encode(), "sha256").hex()


def for_draft(draft):
    if draft["broker"] != "PAPER" or not draft["risk_check_passed"]:
        raise PermissionError("Rule hosting requires a risk-checked paper draft")
    return Rule(draft=DraftSpec.model_validate({field: draft[field] for field in DraftSpec.model_fields if field in draft}))


async def preview(user, key, revision):
    await require_l3(user)
    with get_db() as conn:
        draft = workspace.checked_draft(workspace.get_row(conn, "draft", user.id, key), revision)
    rule = for_draft(draft)
    asset = rule.draft
    series = await load_series(asset.symbol, asset.market, "1D", 400)
    bars = [bar for bar, _ in confirmed_bars(series, (asset.market,), risk.now_ms() - 60_000)]
    result = await asyncio.to_thread(backtest, rule, bars)
    if not result["validated"]:
        return {"backtest": result, "token": None}
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        workspace.checked_draft(workspace.get_row(conn, "draft", user.id, key), revision)
        token = workspace.proof(conn, user, f"rule:{key}:{sha256(canonical(rule).encode()).hexdigest()}", revision)
    return {"backtest": result, "token": token, "trigger": "CONFIRMED_5M_CLOSE_CROSSES_ENTRY", "trailing": "INITIAL_STOP_DISTANCE"}


async def arm(user, key, revision, token):
    await require_l3(user)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        draft = workspace.checked_draft(workspace.get_row(conn, "draft", user.id, key), revision)
        rule = for_draft(draft)
        payload = canonical(rule)
        workspace.consume(conn, user, f"rule:{key}:{sha256(payload.encode()).hexdigest()}", revision, token)
        stamp = risk.now_ms()
        risk.check_paper_opening(conn, user.id)
        rule_id = f"rule_{uuid4().hex}"
        conn.execute("""INSERT INTO autopilot_rules(id,user_id,draft_id,market,symbol,spec_json,signature,armed_at,expires_at,last_bar,status)
            VALUES(?,?,?,?,?,?,?,?,?,?,'ARMED')""", (rule_id, user.id, key, draft["market"], draft["symbol"], payload,
            signature(user.id, payload), stamp, draft["expires_at"], stamp))
        conn.execute("UPDATE staged_draft_orders SET status='RULE_ARMED',revision=revision+1 WHERE user_id=? AND draft_id=?", (user.id, key))
        events.enqueue(conn, "FEEDBACK", f"{key}:armed", stamp,
                       {"type": "DRAFT_OUTCOME", "resource": key, "accepted": True}, owner=user.id)
    return {"rule_id": rule_id, "status": "ARMED"}


def register_order(conn, row, request, sizing, through):
    risk.check_paper_opening(conn, row["user_id"])
    exact = conn.execute("SELECT status,last_bar FROM autopilot_rules WHERE id=?", (row["id"],)).fetchone()
    if not exact or exact["status"] != "ARMED" or exact["last_bar"] != row["last_bar"]:
        return
    order = paper.make_order(request, risk_sizing=sizing)
    existing = conn.execute("""SELECT 1 FROM trade_orders WHERE user_id=? AND broker='PAPER' AND status='OPEN'
        AND json_extract(order_json,'$.reduce_only')=0 AND json_extract(order_json,'$.market')=?
        AND json_extract(order_json,'$.symbol')=?""", (row["user_id"], row["market"], row["symbol"])).fetchone()
    if existing:
        raise ValueError("Another opening order is pending")
    paper.insert(conn, row["user_id"], order, request.model_dump_json())
    conn.execute("UPDATE autopilot_rules SET status='ORDERED',last_bar=? WHERE id=?", (through, row["id"]))
    conn.execute("UPDATE staged_draft_orders SET status='CONFIRMED_SENT',order_id=? WHERE draft_id=?", (order.order_id, row["draft_id"]))


def trail(conn, row, rule, last):
    stop = rule.trailing_stop(last.close)
    record = conn.execute("""SELECT t.order_json FROM trade_orders t JOIN staged_draft_orders d
        ON json_extract(t.order_json,'$.parent_id')=d.order_id
        WHERE d.draft_id=? AND t.status='OPEN' AND json_extract(t.order_json,'$.bracket')='SL'""", (row["draft_id"],)).fetchone()
    if not record:
        active = conn.execute("""SELECT 1 FROM trade_orders t JOIN staged_draft_orders d ON t.id=d.order_id
            WHERE d.draft_id=? AND t.status='OPEN'""", (row["draft_id"],)).fetchone()
        return "ORDERED" if active else "COMPLETE"
    order = paper.ChartOrder.model_validate_json(record["order_json"])
    if stop > 0 and (stop > order.entry_price if order.side == "SELL" else stop < order.entry_price):
        paper.save(conn, order.model_copy(update={"entry_price": stop, "revision": order.revision + 1}))
    return "ORDERED"


async def on_bars(market, symbol, bars):
    from app.api.deps import user_from_row

    if len(bars) < 2 or not 0 <= risk.now_ms() - bars[-1][1][1] <= 15 * 60_000:
        return
    with get_db() as conn:
        entries = conn.execute("""SELECT r.*,u.name,u.email,u.role,u.workspace_tier FROM autopilot_rules r
            JOIN users u ON r.user_id=u.id WHERE r.market=? AND r.symbol=? AND r.status IN ('ARMED','ORDERED')
            AND u.status='active' AND u.deleted_at IS NULL""", (market, symbol)).fetchall()
    (before, _), (last, (_, through)) = bars[-2:]
    for row in entries:
        if row["last_bar"] >= through:
            continue
        user = user_from_row(dict(row) | {"id": row["user_id"]})
        error = None
        status = row["status"]
        try:
            if not compare_digest(row["signature"], signature(row["user_id"], row["spec_json"])):
                raise PermissionError("Rule signature is invalid")
            rule = Rule.model_validate_json(row["spec_json"])
            await require_l3(user)
            if row["status"] == "ORDERED":
                with get_db() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    status = trail(conn, row, rule, last)
            elif row["expires_at"] > risk.now_ms() and rule.crossed(before, last):
                request = rule.request(row["id"])
                venue = broker_adapters.adapter(user, "PAPER")
                async with trading_gateway.lock(user.id, "PAPER"):
                    _, sizing = await trading_gateway.guard(user, request, venue, autonomous=True)
                    with get_db() as conn:
                        conn.execute("BEGIN IMMEDIATE")
                        register_order(conn, row, request, sizing, through)
        except (ValueError, PermissionError, RuntimeError, HTTPException) as exc:
            error = str(exc)[:240]
        with get_db() as conn:
            expired = row["status"] == "ARMED" and row["expires_at"] <= risk.now_ms()
            updated = conn.execute("""UPDATE autopilot_rules SET last_bar=?,last_error=?,status=?
                WHERE id=? AND last_bar=?""", (through, error, "EXPIRED" if expired else status, row["id"], row["last_bar"]))
            if expired and updated.rowcount:
                conn.execute("UPDATE staged_draft_orders SET status='EXPIRED' WHERE draft_id=? AND status='RULE_ARMED'", (row["draft_id"],))
