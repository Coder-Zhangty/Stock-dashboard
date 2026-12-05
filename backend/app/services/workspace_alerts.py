"""Closed-bar alert evaluation, durable events and a leased webhook outbox."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import defaultdict
from secrets import token_urlsafe
from time import time
from uuid import uuid4

import httpx
from pydantic import TypeAdapter

from app.core.config import settings
from app.core.database import get_db
from app.core.secrets import SecretsManager
from app.schemas.drawings import DrawingObject
from app.schemas.workspace_alert import AlertCreate, AlertCreated, AlertEvent, AlertRecord, Condition, DrawingRule, IndicatorRule
from app.services import alert_webhook, indicator_studio
from app.services.indicator_clock import confirmed_bars
from app.services.indicator_engine import REGISTRY, compute_builtin, validate_params
from app.services.market_gateway import ADAPTERS, load_series, series_markets

logger = logging.getLogger(__name__)
condition_adapter = TypeAdapter(Condition)
PLACEHOLDERS = re.compile(r"\{(symbol|timeframe|close|condition_name)\}")


class AlertNotFound(LookupError):
    pass


def now_ms():
    return int(time() * 1000)


def drawing_for(row, drawing_id: str) -> DrawingObject:
    with get_db() as connection:
        drawing = connection.execute(
            """SELECT drawing_json FROM chart_drawings
               WHERE user_id=? AND market=? AND symbol=? AND drawing_id=? AND drawing_json IS NOT NULL""",
            (row["user_id"], row["market"], row["symbol"], drawing_id),
        ).fetchone()
    if drawing is None:
        raise ValueError("The bound drawing no longer exists")
    shape = DrawingObject.model_validate_json(drawing["drawing_json"])
    if shape.tool_type not in {"horizontal_line", "trend_line", "ray"}:
        raise ValueError("Choose a horizontal line, trend line or ray")
    if len(shape.points) > 1 and shape.points[0].timestamp == shape.points[1].timestamp:
        raise ValueError("The line anchors must have different timestamps")
    return shape


def signal_definition(user_id: str, condition: IndicatorRule):
    custom = None
    if condition.indicator_id.startswith("ai_"):
        try:
            custom = indicator_studio.get_saved(user_id, condition.indicator_id)
        except indicator_studio.IndicatorNotFound as exc:
            raise ValueError("The bound indicator no longer exists") from exc
        manifest = custom.manifest
    else:
        manifest = REGISTRY.get(condition.indicator_id)
        if manifest is None:
            raise ValueError("Unknown indicator")
    signals = {plot.id for plot in manifest.plots if plot.type == "marker"}
    if custom and custom.has_strategy:
        signals.update({"entry", "exit"})
    if condition.signal not in signals:
        raise ValueError("Choose a Boolean indicator signal")
    return manifest, custom, validate_params(manifest, condition.params)


def record(row) -> AlertRecord:
    fields = {key: row[key] for key in AlertRecord.model_fields if key != "condition"}
    return AlertRecord(**fields, condition=condition_adapter.validate_json(row["condition_json"]))


def create_rule(user_id: str, request: AlertCreate) -> AlertCreated:
    from app.services.cloud_workspace import publish
    from app.services.terminal_connections import webhook_default
    from app.services.workspace_quota import enforce_alerts

    markets = series_markets(request.symbol, request.market)
    if any(request.timeframe not in ADAPTERS[market].timeframes for market in markets):
        raise ValueError("The requested timeframe is unavailable for the symbol")
    condition = request.condition
    if isinstance(condition, DrawingRule):
        drawing_for({"user_id": user_id, "symbol": request.symbol, "market": request.market}, condition.drawing_id)
    if isinstance(condition, IndicatorRule):
        _, _, params = signal_definition(user_id, condition)
        condition = condition.model_copy(update={"params": params})
    url = alert_webhook.endpoint(request.webhook_url) if request.webhook_url else None
    secrets = SecretsManager(settings)
    armed = now_ms()
    rule_id = f"alt_{uuid4().hex}"
    with get_db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        enforce_alerts(connection, user_id)
        if request.use_account_webhook and url is None:
            url = webhook_default(connection, user_id)
        secret = token_urlsafe(32) if url else None
        row = connection.execute(
            """INSERT INTO workspace_alerts (id, user_id, symbol, market, timeframe, name, condition_json, message,
               webhook_host, webhook_url_enc, webhook_secret_enc, armed_at, evaluated_through)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
            (rule_id, user_id, request.symbol, request.market, request.timeframe, request.name, condition.model_dump_json(),
             request.message, url.host if url else None, secrets.encrypt(str(url)) if url else None,
             secrets.encrypt(secret) if secret else None, armed, armed),
        ).fetchone()
        result = AlertCreated(**record(row).model_dump(), webhook_secret=secret)
        publish(connection, user_id, "alerts", rule_id)
    return result


def list_rules(user_id: str) -> list[AlertRecord]:
    with get_db() as connection:
        rows = connection.execute(
            "SELECT * FROM workspace_alerts WHERE user_id=? ORDER BY armed_at DESC, id", (user_id,),
        ).fetchall()
    return [record(row) for row in rows]


def toggle_rule(user_id: str, rule_id: str, enabled: bool) -> AlertRecord:
    from app.services.cloud_workspace import publish
    from app.services.workspace_quota import enforce_alerts

    now = now_ms()
    with get_db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute("SELECT * FROM workspace_alerts WHERE user_id=? AND id=?", (user_id, rule_id)).fetchone()
        if not existing:
            raise AlertNotFound("Alert not found")
        if bool(existing["enabled"]) == enabled:
            return record(existing)
        if enabled:
            enforce_alerts(connection, user_id)
        row = connection.execute(
            """UPDATE workspace_alerts SET enabled=?, armed_at=?, evaluated_through=?, last_error=NULL, revision=revision+1
               WHERE user_id=? AND id=? AND enabled != ? RETURNING *""",
            (enabled, now, now, user_id, rule_id, enabled),
        ).fetchone()
        if not row:
            row = connection.execute("SELECT * FROM workspace_alerts WHERE user_id=? AND id=?", (user_id, rule_id)).fetchone()
        if not row:
            raise AlertNotFound("Alert not found")
        if not enabled:
            connection.execute(
                """UPDATE workspace_alert_events SET status='cancelled', next_at=NULL, lease=NULL
                   WHERE alert_id=? AND status IN ('pending','sending')""", (rule_id,),
            )
            connection.execute(
                """UPDATE alert_notifications SET state='cancelled',lease=NULL
                   WHERE state IN ('waiting','sending') AND event_id IN (SELECT id FROM workspace_alert_events WHERE alert_id=?)""",
                (rule_id,),
            )
        publish(connection, user_id, "alerts", rule_id)
    return record(row)


def delete_rule(user_id: str, rule_id: str):
    from app.services.cloud_workspace import publish

    with get_db() as connection:
        if not connection.execute("DELETE FROM workspace_alerts WHERE user_id=? AND id=?", (user_id, rule_id)).rowcount:
            raise AlertNotFound("Alert not found")
        publish(connection, user_id, "alerts", rule_id)


def list_events(user_id: str, limit: int) -> list[AlertEvent]:
    with get_db() as connection:
        rows = connection.execute(
            """SELECT e.* FROM workspace_alert_events e JOIN workspace_alerts a ON a.id=e.alert_id
               WHERE a.user_id=? ORDER BY e.timestamp DESC, e.rowid DESC LIMIT ?""", (user_id, limit),
        ).fetchall()
    events = []
    for row in rows:
        payload = json.loads(row["payload_json"])
        events.append(AlertEvent(
            id=row["id"], alert_id=row["alert_id"], timestamp=row["timestamp"], symbol=payload["symbol"],
            timeframe=payload["timeframe"], condition_name=payload["condition_name"], message=payload["custom_message"],
            price=payload["price_snapshot"]["close"], status=row["status"], attempts=row["attempts"], error=row["error"],
        ))
    return events


def drawing_level(drawing: DrawingObject, timestamp: int) -> float | None:
    first = drawing.points[0]
    if drawing.tool_type == "horizontal_line":
        return first.price
    second = drawing.points[1]
    if drawing.tool_type == "trend_line" and timestamp < min(first.timestamp, second.timestamp):
        return None
    if drawing.tool_type == "ray" and (timestamp - first.timestamp) * (second.timestamp - first.timestamp) < 0:
        return None
    return first.price + (second.price - first.price) * (timestamp - first.timestamp) / (second.timestamp - first.timestamp)


def crossed(operator: str, previous: float, current: float) -> bool:
    if operator == "cross_up":
        return previous <= 0 < current
    return previous >= 0 > current


def matches(condition, current, previous, drawing) -> bool:
    if isinstance(condition, DrawingRule):
        level = drawing_level(drawing, current.timestamp)
        if level is None:
            return False
        if condition.operator == "touch":
            return current.low <= level <= current.high
        old_level = drawing_level(drawing, previous.timestamp) if previous else None
        return old_level is not None and crossed(condition.operator, previous.close - old_level, current.close - level)
    if previous is None:
        return False
    if condition.operator in {"enter_channel", "leave_channel"}:
        before = condition.level <= previous.close <= condition.upper
        inside = condition.level <= current.close <= condition.upper
        return (not before and inside) if condition.operator == "enter_channel" else (before and not inside)
    return crossed(condition.operator, previous.close - condition.level, current.close - condition.level)


def payload_for(row, bar, confirmed_at: int, event_id: str, condition) -> dict:
    substitutions = {"symbol": row["symbol"], "timeframe": row["timeframe"], "close": str(bar.close), "condition_name": row["name"]}
    message = PLACEHOLDERS.sub(lambda match: substitutions[match[1]], row["message"] or "{symbol} {timeframe}: {condition_name} · {close}")
    payload = {
        "event": "ALERT_TRIGGERED", "event_id": event_id, "alert_id": row["id"], "timestamp": confirmed_at,
        "bar_timestamp": bar.timestamp, "symbol": row["symbol"], "market": row["market"], "timeframe": row["timeframe"],
        "trigger_type": {"price": "price", "drawing": "drawing", "indicator": "indicator_signal"}[condition.kind],
        "condition_name": row["name"], "price_snapshot": bar.model_dump(exclude={"timestamp"}), "custom_message": message,
    }
    if isinstance(condition, IndicatorRule):
        payload["indicator_snapshot"] = {"indicator_id": condition.indicator_id, "signal": condition.signal, "value": True}
    return payload


def commit_evaluation(row, through: int, events: list[dict]):
    from app.services.alert_routing import enqueue

    with get_db() as connection:
        result = connection.execute(
            """UPDATE workspace_alerts SET evaluated_through=?, last_error=NULL,
               last_triggered_at=COALESCE(?, last_triggered_at)
               WHERE id=? AND enabled=1 AND revision=? AND evaluated_through=?""",
            (through, events[-1]["timestamp"] if events else None, row["id"], row["revision"], row["evaluated_through"]),
        )
        if not result.rowcount:
            return
        status = "pending" if row["webhook_url_enc"] else "local"
        for event in events:
            inserted = connection.execute(
                """INSERT OR IGNORE INTO workspace_alert_events (id,alert_id,bar_timestamp,timestamp,payload_json,status,next_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (event["event_id"], row["id"], event["bar_timestamp"], event["timestamp"],
                 json.dumps(event, ensure_ascii=False, separators=(",", ":"), allow_nan=False), status,
                 now_ms() if status == "pending" else None),
            )
            if inserted.rowcount:
                enqueue(connection, row["user_id"], event["event_id"])


def record_error(row, message: str):
    with get_db() as connection:
        connection.execute(
            "UPDATE workspace_alerts SET last_error=? WHERE id=? AND revision=? AND evaluated_through=? AND enabled=1",
            (message, row["id"], row["revision"], row["evaluated_through"]),
        )


async def evaluate_group(market, symbol, timeframe, rules, as_of):
    try:
        markets = series_markets(symbol, market)
        series = await load_series(symbol, market, timeframe, 390, fresh=True)
        history = await asyncio.to_thread(confirmed_bars, series, markets, as_of)
        eligible = [(bar, span[1]) for bar, span in history]
    except Exception:
        for row in rules:
            record_error(row, "Market data is currently unavailable")
        logger.warning("Alert market data unavailable for %s:%s %s", market, symbol, timeframe, exc_info=True)
        return
    if not eligible:
        return
    bars = [bar for bar, _ in eligible]
    confirmed = series.model_copy(update={"bars": bars})
    cache = {}
    for row in rules:
        if eligible[-1][1] <= row["evaluated_through"]:
            continue
        try:
            condition = condition_adapter.validate_json(row["condition_json"])
            drawing = drawing_for(row, condition.drawing_id) if isinstance(condition, DrawingRule) else None
            signals = None
            if isinstance(condition, IndicatorRule):
                manifest, custom, params = signal_definition(row["user_id"], condition)
                key = (manifest.indicator_id, json.dumps(params, sort_keys=True))
                if key not in cache:
                    if custom:
                        cache[key] = await indicator_studio.evaluate_definition(custom, confirmed, params)
                    else:
                        cache[key] = await asyncio.to_thread(compute_builtin, manifest.indicator_id, confirmed, params)
                signals = cache[key][condition.signal]
            events = []
            for index, (bar, closed_at) in enumerate(eligible):
                if closed_at <= row["evaluated_through"]:
                    continue
                hit = signals[index] == 1 if signals is not None else matches(condition, bar, bars[index - 1] if index else None, drawing)
                if hit:
                    events.append(payload_for(row, bar, closed_at, uuid4().hex, condition))
            commit_evaluation(row, eligible[-1][1], events)
        except (ValueError, RuntimeError, KeyError) as exc:
            record_error(row, str(exc)[:250])


async def poll_alerts():
    as_of = now_ms()
    with get_db() as connection:
        rows = connection.execute("SELECT * FROM workspace_alerts WHERE enabled=1").fetchall()
    groups = defaultdict(list)
    for row in rows:
        groups[(row["market"], row["symbol"], row["timeframe"])].append(row)
    jobs = iter(groups.items())

    async def consume():
        for (market, symbol, timeframe), rules in jobs:
            try:
                await evaluate_group(market, symbol, timeframe, rules, as_of)
            except Exception:
                logger.exception("Alert evaluation failed for %s:%s %s", market, symbol, timeframe)

    await asyncio.gather(*(consume() for _ in range(min(4, len(groups)))))


def claim_deliveries(now: int) -> list:
    lease = uuid4().hex
    with get_db() as connection:
        return connection.execute(
            """UPDATE workspace_alert_events SET status='sending', lease=?, next_at=?
               WHERE id IN (SELECT e.id FROM workspace_alert_events e JOIN workspace_alerts a ON a.id=e.alert_id
                     WHERE a.enabled=1 AND e.status IN ('pending','sending') AND e.next_at <= ?
                     ORDER BY e.next_at LIMIT 8)
               RETURNING *""", (lease, now + 90_000, now),
        ).fetchall()


async def send_event(client: httpx.AsyncClient, row):
    with get_db() as connection:
        rule = connection.execute(
            """SELECT a.webhook_url_enc, a.webhook_secret_enc FROM workspace_alerts a
               JOIN workspace_alert_events e ON e.alert_id=a.id
               WHERE a.enabled=1 AND a.id=? AND e.id=? AND e.lease=? AND e.status='sending'""",
            (row["alert_id"], row["id"], row["lease"]),
        ).fetchone()
    if not rule:
        return
    attempts = row["attempts"] + 1
    error = None
    retryable = False
    try:
        secrets = SecretsManager(settings)
        url = alert_webhook.endpoint(secrets.decrypt(rule["webhook_url_enc"]))
        secret = secrets.decrypt(rule["webhook_secret_enc"])
        code = await alert_webhook.deliver(client, url, row["payload_json"].encode(), secret, row["id"])
        if not 200 <= code < 300:
            error = f"HTTP {code}"
            retryable = code in {408, 425, 429} or 500 <= code < 600
    except ValueError as exc:
        error = str(exc)
    except (httpx.Error, RuntimeError, TimeoutError):
        error = "A network error prevented webhook delivery"
        retryable = True
    retry_at = now_ms() + 30_000 * 2 ** (attempts - 1) if error and retryable and attempts < 5 else None
    status = "pending" if retry_at is not None else "failed" if error else "delivered"
    with get_db() as connection:
        connection.execute(
            """UPDATE workspace_alert_events SET status=?, attempts=?, error=?, next_at=?, lease=NULL
               WHERE id=? AND lease=?""", (status, attempts, error, retry_at, row["id"], row["lease"]),
        )


async def dispatch_alerts():
    jobs = claim_deliveries(now_ms())
    if jobs:
        # Connection pooling by pinned IP would otherwise allow reuse across hostnames.
        limits = httpx.Limits(max_connections=4, max_keepalive_connections=0)
        async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False, limits=limits) as client:
            await asyncio.gather(*(send_event(client, row) for row in jobs))
