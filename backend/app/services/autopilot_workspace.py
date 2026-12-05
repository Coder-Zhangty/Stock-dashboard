"""One SQLite transaction for the cloud layout, chart objects, alert rules and staged drafts."""
import asyncio
from hashlib import sha256
import json
from secrets import token_urlsafe
from uuid import uuid4

from fastapi import HTTPException

from app.core.database import get_db
from app.schemas.autopilot import DraftInput
from app.schemas.cloud_workspace import WorkspaceLayout
from app.schemas.drawings import DrawingObject
from app.schemas.trading import OrderRequest
from app.schemas.workspace_alert import AlertCreate
from app.services import autopilot_risk as risk, broker_adapters, cloud_workspace as cloud, paper_trading as paper, trading_gateway
from app.services import autopilot_events as events
from app.services.workspace_quota import enforce_alerts

DRAFT_MS = 30 * 60_000


async def require_write(user, broker):
    settings = await risk.policy(user.id, broker)
    if settings["effective"]["autonomy_level"] == "L1":
        raise PermissionError("L1 is read-only")


def get_row(conn, table, owner, key):
    # All table and primary-key choices are internal, never accepted from the request.
    sql = {"draft": "SELECT * FROM staged_draft_orders WHERE user_id=? AND draft_id=?",
           "plan": "SELECT * FROM autopilot_workspace_transactions WHERE user_id=? AND id=?"}[table]
    row = conn.execute(sql, (owner, key)).fetchone()
    if not row:
        raise LookupError("Autopilot resource not found")
    return row


def read_draft(row):
    expired = row["status"] == "STAGED_PENDING" and row["expires_at"] <= risk.now_ms()
    payload = json.loads(row["payload_json"])
    return payload | {
        "draft_id": row["draft_id"], "transaction_id": row["transaction_id"], "revision": row["revision"],
        "status": "EXPIRED" if expired else row["status"], "expires_at": row["expires_at"], "created_at": row["expires_at"] - DRAFT_MS,
        "requires_user_confirmation": True, "order_id": row["order_id"],
        "max_loss_usd": payload["max_loss_amount"] if payload["currency"] == "USD" else None,
    }


def list_drafts(owner):
    with get_db() as conn:
        rows = conn.execute("""SELECT * FROM staged_draft_orders WHERE user_id=?
            ORDER BY expires_at DESC LIMIT 80""", (owner,)).fetchall()
        return [read_draft(row) for row in rows]


async def price_draft(user, body, thesis=""):
    await require_write(user, body.broker)
    canonical = risk.trading_risk.instrument(body)
    if (canonical.market, canonical.symbol) != (body.market, body.symbol):
        raise ValueError("Use canonical instruments")
    account = await broker_adapters.adapter(user, body.broker).account(user.id)
    decision = await risk.assess(user.id, body, account)
    return {
        "symbol": body.symbol, "market": body.market, "broker": body.broker, "side": body.side, "order_type": "LIMIT",
        "entry_price": body.entry_price, "stop_loss_price": body.stop_loss_price, "take_profit_price": body.take_profit_price,
        "thesis_summary": thesis[:500], "recommended_qty": decision["recommended_qty"], "max_loss_amount": decision["max_loss_amount"],
        "risk_reward_ratio": decision["risk_reward_ratio"], "risk_check_passed": decision["allowed"],
        "risk_warnings": decision["warnings"], "currency": decision["currency"],
        "risk_budget": decision["risk_budget"], "buying_power": decision["buying_power"], "lot_size": decision["sizing"]["lot_size"],
        "atr_14": decision["sizing"]["atr_14"],
    }


def insert_draft(conn, owner, payload, transaction=None):
    identifier = f"drf_{uuid4().hex}"
    row = conn.execute("""INSERT INTO staged_draft_orders
        (draft_id,user_id,transaction_id,status,expires_at,payload_json)
        VALUES (?,?,?,'STAGED_PENDING',?,?) RETURNING *
    """, (identifier, owner, transaction, risk.now_ms() + DRAFT_MS, json.dumps(payload))).fetchone()
    return read_draft(row)


async def stage(user, body):
    payload = await price_draft(user, body)
    with get_db() as conn:
        return insert_draft(conn, user.id, payload)


def checked_draft(row, revision):
    draft = read_draft(row)
    if draft["status"] != "STAGED_PENDING" or draft["revision"] != revision:
        raise HTTPException(409, "Draft expired, was edited, or was already confirmed")
    return draft


async def edit_draft(user, key, change):
    with get_db() as conn:
        previous = checked_draft(get_row(conn, "draft", user.id, key), change.revision)
    body = DraftInput(**{name: previous[name] for name in ("market", "symbol", "side", "broker")},
                      **change.model_dump(exclude={"revision"}))
    payload = await price_draft(user, body, previous["thesis_summary"])
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        checked_draft(get_row(conn, "draft", user.id, key), change.revision)
        conn.execute("DELETE FROM autopilot_confirmations WHERE user_id=? AND (resource=? OR resource GLOB ?)",
                     (user.id, key, f"rule:{key}:*"))
        row = conn.execute("""UPDATE staged_draft_orders SET revision=revision+1,payload_json=?
            WHERE draft_id=? AND user_id=? RETURNING *""", (json.dumps(payload), key, user.id)).fetchone()
        atr = payload["atr_14"]
        if atr:
            direction = 1 if previous["side"] == "BUY" else -1
            widening = direction * (float(previous["stop_loss_price"]) - float(payload["stop_loss_price"])) / atr
            events.enqueue(conn, "FEEDBACK", f"{key}:edit:{row['revision']}", risk.now_ms(),
                           {"type": "DRAFT_EDIT", "resource": key, "stop_delta_atr": widening}, owner=user.id)
        return read_draft(row)


def proof(conn, user, resource, revision):
    if not user.session_id:
        raise PermissionError("An authenticated device session is required")
    token = token_urlsafe(32)
    now = risk.now_ms()
    conn.execute("DELETE FROM autopilot_confirmations WHERE expires_at<=? OR (user_id=? AND session_id=? AND resource=?)",
                 (now, user.id, user.session_id, resource))
    conn.execute("INSERT INTO autopilot_confirmations VALUES(?,?,?,?,?,?)",
                 (sha256(token.encode()).hexdigest(), user.id, user.session_id, resource, revision, now + 60_000))
    return token


def consume(conn, user, resource, revision, token):
    if not user.session_id or not conn.execute("""DELETE FROM autopilot_confirmations
        WHERE token_hash=? AND user_id=? AND session_id=? AND resource=? AND revision=? AND expires_at>?
    """, (sha256(token.encode()).hexdigest(), user.id, user.session_id, resource, revision, risk.now_ms())).rowcount:
        raise PermissionError("A fresh, single-use confirmation is required")


async def confirm_preview(user, key, revision):
    with get_db() as conn:
        draft = checked_draft(get_row(conn, "draft", user.id, key), revision)
    await require_write(user, draft["broker"])
    if not draft["risk_check_passed"]:
        raise PermissionError("The draft failed risk checks")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        checked_draft(get_row(conn, "draft", user.id, key), revision)
        return {"token": proof(conn, user, key, revision), "draft": draft}


async def confirm(user, key, revision, token):
    with get_db() as conn:
        row = get_row(conn, "draft", user.id, key)
        if row["status"] == "CONFIRMED_SENT" and row["order_id"]:
            return read_draft(row)
        draft = checked_draft(row, revision)
    await require_write(user, draft["broker"])
    if draft["broker"] != "PAPER":
        raise PermissionError("Live broker execution is blocked without independently verified telemetry")
    order_request = OrderRequest(**{name: draft[name] for name in ("market", "symbol", "side", "broker", "entry_price",
        "stop_loss_price", "take_profit_price")}, quantity=draft["recommended_qty"], client_id=key)
    venue = broker_adapters.adapter(user, order_request.broker)
    async with trading_gateway.lock(user.id, order_request.broker):
        _, sizing = await trading_gateway.guard(user, order_request, venue, autonomous=True)
        with get_db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = get_row(conn, "draft", user.id, key)
            if row["status"] == "CONFIRMED_SENT":
                return read_draft(row)
            checked_draft(row, revision)
            consume(conn, user, key, revision, token)
            risk.check_paper_opening(conn, user.id)
            order = paper.make_order(order_request, risk_sizing=sizing)
            paper.insert(conn, user.id, order, order_request.model_dump_json())
            row = conn.execute("""UPDATE staged_draft_orders SET status='CONFIRMED_SENT',order_id=?
                WHERE draft_id=? AND user_id=? RETURNING *""", (order.order_id, key, user.id)).fetchone()
            events.enqueue(conn, "FEEDBACK", f"{key}:accepted", risk.now_ms(),
                           {"type": "DRAFT_OUTCOME", "resource": key, "accepted": True}, owner=user.id)
            return read_draft(row)


def save_plan(user, request, payload):
    key, stamp = payload["plan_id"], risk.now_ms()
    with get_db() as conn:
        conn.execute("DELETE FROM autopilot_workspace_transactions WHERE user_id=? AND status='PREPARED' AND expires_at<=?",
                     (user.id, stamp))
        conn.execute("""INSERT INTO autopilot_workspace_transactions
            (id,user_id,workspace_id,broker,status,expected_layout_version,payload_json,created_at,expires_at)
            VALUES (?,?,?,?,'PREPARED',?,?,?,?)""", (key, user.id, request.workspace_id, request.broker, request.workspace_version,
                                                  json.dumps(payload), stamp, stamp + 5 * 60_000))
    return payload


def apply_sql(user, key):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        plan = get_row(conn, "plan", user.id, key)
        payload = json.loads(plan["payload_json"])
        if plan["status"] == "APPLIED":
            return payload
        if plan["status"] != "PREPARED" or plan["expires_at"] <= risk.now_ms():
            raise HTTPException(409, "Plan expired or was already undone")
        changes = payload.get("workspace_reconstruction")
        if not changes and not payload.get("draft_specs"):
            raise ValueError("There are no verified actions to apply")
        layout_id = plan["workspace_id"]
        before = {"layout": None, "drawings": [], "alerts": []}
        version = None
        stamp = risk.now_ms()
        previous = conn.execute("""SELECT id FROM autopilot_workspace_transactions
            WHERE user_id=? AND status='APPLIED' ORDER BY rowid DESC LIMIT 1""", (user.id,)).fetchone()
        if changes:
            original = cloud._row(conn, user.id, layout_id)
            if not original or original["version"] != plan["expected_layout_version"]:
                raise HTTPException(409, "Cloud workspace changed after planning")
            before["layout"] = dict(original)
            layout = WorkspaceLayout.model_validate(changes["layout"])
            cloud._validate_layout(user, layout)
            result = cloud._write(conn, user.id, layout_id, original["name"], original["version"], layout.model_dump_json(),
                                  device=user.session_id)
            version = result["version"]
            changes["transaction_id"] = key
            changes["snapshot"] = cloud._snapshot(user, result).model_dump(mode="json")
            for data in changes["drawings"]:
                drawing = DrawingObject.model_validate(data)
                value = drawing.model_dump_json()
                conn.execute("INSERT INTO chart_drawings VALUES(?,?,?,?,?)",
                             (user.id, drawing.market, drawing.symbol, drawing.drawing_id, value))
                resource = f"{drawing.market}:{drawing.symbol}:{drawing.drawing_id}"
                cloud.record_object(conn, user.id, "drawings", resource, None, value, device=user.session_id)
                before["drawings"].append((drawing.market, drawing.symbol, drawing.drawing_id, value))
            for data in changes["alerts"]:
                alert = AlertCreate.model_validate(data)
                enforce_alerts(conn, user.id)
                alert_id = f"alt_{uuid4().hex}"
                conn.execute("""INSERT INTO workspace_alerts
                    (id,user_id,symbol,market,timeframe,name,condition_json,message,armed_at,evaluated_through)
                    VALUES(?,?,?,?,?,?,?,?,?,?)""", (alert_id, user.id, alert.symbol, alert.market, alert.timeframe, alert.name,
                    alert.condition.model_dump_json(), alert.message, stamp, stamp))
                before["alerts"].append(alert_id)
                cloud.publish(conn, user.id, "alerts", alert_id)
        payload["staged_draft_orders"] = [insert_draft(conn, user.id, item, key) for item in payload.get("draft_specs", [])]
        for _, _, drawing_id, _ in before["drawings"]:
            events.enqueue(conn, "FEEDBACK", f"{drawing_id}:accepted", stamp,
                           {"type": "DRAWING_OUTCOME", "resource": drawing_id, "accepted": True}, owner=user.id)
        payload["applied"] = True
        conn.execute("""UPDATE autopilot_workspace_transactions SET status='APPLIED',predecessor=?,
            applied_layout_version=?,before_json=?,payload_json=? WHERE id=?""",
            (previous["id"] if previous else None, version, json.dumps(before), json.dumps(payload), key))
        return payload


async def apply(user, key):
    with get_db() as conn:
        plan = get_row(conn, "plan", user.id, key)
    await require_write(user, plan["broker"])
    return await asyncio.to_thread(apply_sql, user, key)


def undo(user, key):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        plan = get_row(conn, "plan", user.id, key)
        if plan["status"] == "UNDONE":
            return {"undone": True, "snapshot": None}
        if plan["status"] != "APPLIED" or conn.execute("""SELECT 1 FROM autopilot_workspace_transactions
                WHERE user_id=? AND predecessor=? AND status='APPLIED'""", (user.id, key)).fetchone():
            raise HTTPException(409, "Undo the most recent transaction first")
        retained = [row["order_id"] for row in conn.execute(
            "SELECT order_id FROM staged_draft_orders WHERE transaction_id=? AND status='CONFIRMED_SENT'", (key,))]
        before = json.loads(plan["before_json"])
        snapshot = None
        if original := before["layout"]:
            current = cloud._row(conn, user.id, plan["workspace_id"])
            if not current or current["version"] != plan["applied_layout_version"]:
                raise HTTPException(409, "Workspace was edited outside this transaction")
        conn.execute("""DELETE FROM autopilot_confirmations WHERE user_id=? AND EXISTS
            (SELECT 1 FROM staged_draft_orders d WHERE d.transaction_id=?
            AND (resource=d.draft_id OR resource GLOB ('rule:' || d.draft_id || ':*')))""", (user.id, key))
        removed_drafts = conn.execute("""DELETE FROM staged_draft_orders WHERE transaction_id=? AND status!='CONFIRMED_SENT'
            RETURNING draft_id""", (key,)).fetchall()
        for draft in removed_drafts:
            events.enqueue(conn, "FEEDBACK", f"{draft['draft_id']}:undone", risk.now_ms(),
                           {"type": "DRAFT_OUTCOME", "resource": draft["draft_id"], "accepted": False}, owner=user.id)
        for alert in reversed(before["alerts"]):
            if not conn.execute("DELETE FROM workspace_alerts WHERE user_id=? AND id=? AND revision=0", (user.id, alert)).rowcount:
                raise HTTPException(409, "An alert was edited outside the transaction")
            cloud.publish(conn, user.id, "alerts", alert)
        for market, symbol, drawing_id, value in reversed(before["drawings"]):
            deleted = conn.execute("""DELETE FROM chart_drawings
                WHERE user_id=? AND market=? AND symbol=? AND drawing_id=? AND drawing_json=?""",
                (user.id, market, symbol, drawing_id, value)).rowcount
            if not deleted:
                raise HTTPException(409, "A chart object was edited outside the transaction")
            cloud.record_object(conn, user.id, "drawings", f"{market}:{symbol}:{drawing_id}", value, None, device=user.session_id)
        if original:
            result = cloud._write(conn, user.id, plan["workspace_id"], original["name"], current["version"],
                original["snapshot_json"], device=user.session_id)
            snapshot = cloud._snapshot(user, result)
            conn.execute("""UPDATE autopilot_workspace_transactions SET applied_layout_version=?
                WHERE id=(SELECT id FROM autopilot_workspace_transactions
                    WHERE user_id=? AND workspace_id=? AND status='APPLIED' AND rowid<?
                        AND applied_layout_version IS NOT NULL ORDER BY rowid DESC LIMIT 1)
                AND applied_layout_version=?""", (result["version"], user.id, plan["workspace_id"],
                conn.execute("SELECT rowid FROM autopilot_workspace_transactions WHERE id=?", (key,)).fetchone()[0],
                original["version"]))
        conn.execute("UPDATE autopilot_workspace_transactions SET status='UNDONE' WHERE id=?", (key,))
        return {"undone": True, "snapshot": snapshot, "retained_order_ids": retained}


def history(owner):
    with get_db() as conn:
        return [{"plan_id": row["id"], "workspace_id": row["workspace_id"], "created_at": row["created_at"],
                 "intent_summary": json.loads(row["payload_json"])["intent_summary"]}
                for row in conn.execute("""SELECT * FROM autopilot_workspace_transactions WHERE user_id=? AND status='APPLIED'
                    ORDER BY rowid DESC LIMIT 30""", (owner,))]
