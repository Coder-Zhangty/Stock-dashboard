"""Private execution risk service. The public application is its only caller."""
import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal, ROUND_FLOOR
from hmac import compare_digest
import json
from pathlib import Path
from time import time
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool
from pydantic import Field

from app.core.config import settings
from app.schemas.autopilot import Account, GuardInput, Owner, Policy, PolicyWrite, RiskEvent
from app.schemas.cloud_workspace import Contract
from app.schemas.autopilot_daemon import BiasAction

HEARTBEAT_MS = 5_000
POOL = None


@asynccontextmanager
async def lifespan(_):
    global POOL
    if len(settings.autopilot_risk_token) < 32 or not settings.autopilot_risk_database_url:
        raise RuntimeError("Configure the private risk database and a strong service token")
    pool = ConnectionPool(settings.autopilot_risk_database_url, min_size=1, max_size=12, timeout=2,
                          kwargs={"row_factory": dict_row, "connect_timeout": 3}, open=False)
    try:
        pool.open(wait=True, timeout=5)
        with pool.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('trade-autopilot-risk-migrations'))")
            migrations = Path(__file__).resolve().parents[1] / "migrations"
            for name in ("003_autopilot_risk.sql", "005_settings_risk_limits.sql"):
                conn.execute((migrations / name).read_text("utf-8"))
        POOL = pool
        yield
    finally:
        POOL = None
        pool.close()


app = FastAPI(title="Private Autopilot Risk Gateway", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def authorized(authorization):
    expected = settings.autopilot_risk_token
    return len(expected) >= 32 and compare_digest(authorization.encode(), f"Bearer {expected}".encode())


def service_only(authorization: Annotated[str, Header()] = ""):
    if not authorized(authorization):
        raise HTTPException(403, "Risk service denied")


auth = [Depends(service_only)]


def check_storage():
    with POOL.connection(timeout=1) as conn:
        conn.execute("SELECT 1")


@app.websocket("/heartbeat")
async def heartbeat(socket: WebSocket):
    if not authorized(socket.headers.get("authorization", "")):
        await socket.close(code=1008)
        return
    await socket.accept()
    try:
        while await socket.receive_text() == "heartbeat":
            await asyncio.to_thread(check_storage)
            await socket.send_text("ready")
    except WebSocketDisconnect:
        pass


@app.websocket("/kills/live")
async def kill_stream(socket: WebSocket):
    if not authorized(socket.headers.get("authorization", "")):
        await socket.close(code=1008)
        return
    conn = await asyncio.to_thread(Connection.connect, settings.autopilot_risk_database_url, autocommit=True, connect_timeout=3)
    try:
        await asyncio.to_thread(conn.execute, "LISTEN autopilot_kill")
        await socket.accept()

        async def publish():
            while True:
                events = await asyncio.to_thread(lambda: list(conn.notifies(timeout=1, stop_after=1)))
                for event in events:
                    await socket.send_text(event.payload)

        publisher = asyncio.create_task(publish())
        receiver = asyncio.create_task(socket.receive())
        try:
            completed, _ = await asyncio.wait({publisher, receiver}, return_when=asyncio.FIRST_COMPLETED)
            for task in completed:
                task.result()
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            publisher.cancel()
            receiver.cancel()
            await asyncio.gather(publisher, receiver, return_exceptions=True)
    finally:
        await asyncio.to_thread(conn.close)


class Change(PolicyWrite):
    consent_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None
    consent_session: Owner | None = None


def account_lock(conn, owner, broker):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"{owner}:{broker}",))


def load_policy(conn, owner, account):
    rows = conn.execute("SELECT * FROM autopilot_policies WHERE user_id=%s AND account IN ('GLOBAL',%s)", (owner, account)).fetchall()
    policies = {row["account"]: (Policy.model_validate({key: row[key] for key in Policy.model_fields}), row["version"])
                for row in rows}
    global_policy, global_version = policies.get("GLOBAL", (Policy(), 0))
    configured, version = policies.get(account, (global_policy, 0))
    effective = configured if account == "GLOBAL" else configured.model_copy(update={
        "autonomy_level": min(global_policy.autonomy_level, configured.autonomy_level),
        "max_risk_per_trade_pct": min(global_policy.max_risk_per_trade_pct, configured.max_risk_per_trade_pct),
        "daily_max_drawdown_pct": min(global_policy.daily_max_drawdown_pct, configured.daily_max_drawdown_pct),
        "max_correlation_threshold": min(global_policy.max_correlation_threshold, configured.max_correlation_threshold),
        "cooldown_after_loss_minutes": max(global_policy.cooldown_after_loss_minutes, configured.cooldown_after_loss_minutes),
        "enabled_daemons": [item for item in configured.enabled_daemons if item in global_policy.enabled_daemons],
    })
    controls = conn.execute("SELECT control FROM autopilot_bias_controls WHERE user_id=%s ORDER BY control", (owner,)).fetchall()
    return {"configured": configured, "effective": effective, "version": global_version if account == "GLOBAL" else version,
            "bias_controls": [row["control"] for row in controls]}


@app.get("/policies/{owner}/{account}", dependencies=auth)
def policy(owner: Owner, account: Account):
    with POOL.connection() as conn:
        return load_policy(conn, owner, account)


@app.put("/policies/{owner}/{account}", dependencies=auth)
def update(owner: Owner, account: Account, body: Change):
    if body.autonomy_level == "L3" and (not body.consent_digest or not body.consent_session):
        raise HTTPException(403, "L3 requires verified step-up and signed risk consent")
    with POOL.connection() as conn:
        account_lock(conn, owner, "GLOBAL")
        current = load_policy(conn, owner, account)
        if current["version"] != body.version:
            raise HTTPException(409, "Policy was changed on another device")
        if (body.max_risk_per_trade_pct > Decimal(".03")
                and body.max_risk_per_trade_pct > current["configured"].max_risk_per_trade_pct
                and (not body.consent_digest or not body.consent_session)):
            raise HTTPException(403, "Increasing per-trade risk above 3% requires explicit confirmation")
        conn.execute("""INSERT INTO autopilot_policies
            (user_id,account,autonomy_level,max_risk_per_trade_pct,daily_max_drawdown_pct,max_correlation_threshold,
             cooldown_after_loss_minutes,enabled_daemons,consent_digest)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (user_id,account) DO UPDATE SET
                autonomy_level=excluded.autonomy_level,max_risk_per_trade_pct=excluded.max_risk_per_trade_pct,
                daily_max_drawdown_pct=excluded.daily_max_drawdown_pct,max_correlation_threshold=excluded.max_correlation_threshold,
                cooldown_after_loss_minutes=excluded.cooldown_after_loss_minutes,enabled_daemons=excluded.enabled_daemons,
                consent_digest=excluded.consent_digest,version=autopilot_policies.version+1,updated_at=now()
        """, (owner, account, body.autonomy_level, body.max_risk_per_trade_pct, body.daily_max_drawdown_pct,
              body.max_correlation_threshold, body.cooldown_after_loss_minutes, Jsonb(list(dict.fromkeys(body.enabled_daemons))),
              body.consent_digest if body.autonomy_level == "L3" else None))
        saved = load_policy(conn, owner, account)
        conn.execute("""INSERT INTO autopilot_policy_audit(user_id,account,version,policy,consent_digest,consent_session)
            VALUES(%s,%s,%s,%s,%s,%s)""", (owner, account, saved["version"],
            Jsonb(saved["configured"].model_dump(mode="json")), body.consent_digest, body.consent_session))
        return saved


@app.put("/bias/{owner}", dependencies=auth)
def enable_bias(owner: Owner, body: BiasAction):
    with POOL.connection() as conn:
        account_lock(conn, owner, "GLOBAL")
        if load_policy(conn, owner, "PAPER")["effective"].autonomy_level == "L1":
            raise HTTPException(403, "L1 is read-only")
        conn.execute("INSERT INTO autopilot_bias_controls(user_id,control) VALUES(%s,%s) ON CONFLICT DO NOTHING", (owner, body.kind))
        return {"enabled": body.kind}


def decide(body, effective, state, tripped, now, controls=()):
    warnings, blockers = [], []
    gap = abs(body.entry - body.stop)
    if body.autonomous and effective.autonomy_level == "L1":
        blockers.append("L1_READ_ONLY")
    if not body.reduce_only:
        if tripped:
            blockers.append("DAILY_KILL_SWITCH")
        if (not state or state["currency"] != body.currency or now - state["heartbeat_at"] > HEARTBEAT_MS
                or now - state["observed_at"] > HEARTBEAT_MS):
            blockers.append("HEARTBEAT_OR_ACCOUNT_STALE")
        elif (last_loss := state["last_loss_at"]) and now - last_loss < 60_000 * effective.cooldown_after_loss_minutes:
            blockers.append("POST_LOSS_COOLDOWN")
        if body.atr is None:
            blockers.append("ATR_UNAVAILABLE")
        elif gap < Decimal(".8") * body.atr:
            warnings.append("STOP_BELOW_0_8_ATR")
        for exposure in body.exposures:
            if exposure.weight <= .15:
                continue
            if exposure.correlation is None or exposure.sessions < 60:
                blockers.append("CORRELATION_UNVERIFIED")
            elif Decimal(str(exposure.correlation)) > effective.max_correlation_threshold:
                blockers.append("CORRELATED_CONCENTRATION")
    risk_pct = min(effective.max_risk_per_trade_pct, body.risk_per_trade_pct)
    if not body.reduce_only and "OVERHEAT_HALF" in controls:
        if body.fear_greed is None:
            blockers.append("SENTIMENT_NOT_VERIFIED")
        elif body.fear_greed > 80:
            risk_pct /= 2
            warnings.append("OVERHEAT_HALF_SIZE")
    if (not body.reduce_only and "LARGE_LOSS_COOLDOWN" in controls and body.latest_large_loss_at
            and 0 <= now - body.latest_large_loss_at < 30 * 60_000):
        blockers.append("POST_LARGE_LOSS_COOLDOWN")
    budget = body.equity * risk_pct
    units = min(budget / (gap + body.entry * Decimal(".003")), body.buying_power / (body.entry * Decimal("1.002")))
    recommended = (units / body.lot).to_integral_value(rounding=ROUND_FLOOR) * body.lot
    reward = abs(body.target - body.entry) / gap if body.target is not None else None
    if not body.reduce_only and (recommended <= 0 or body.quantity is not None and body.quantity > recommended):
        blockers.append("RISK_OR_BUYING_POWER_LIMIT")
    if body.autonomous and not body.reduce_only and (reward is None or reward < Decimal("1.8")):
        blockers.append("REWARD_RISK_BELOW_1_8")
    return {"allowed": not blockers, "recommended_qty": recommended, "max_loss_amount": recommended * gap,
            "risk_reward_ratio": reward, "warnings": list(dict.fromkeys([*blockers, *warnings])),
            "currency": body.currency, "autonomy_level": effective.autonomy_level,
            "risk_per_trade_pct": risk_pct}


def clock():
    now = int(time() * 1000)
    return now, datetime.fromtimestamp(now / 1000, UTC).date()


@app.post("/evaluate", dependencies=auth)
def evaluate(body: GuardInput):
    with POOL.connection() as conn:
        account_lock(conn, body.owner, "GLOBAL")
        account_lock(conn, body.owner, body.broker)
        now, today = clock()
        policy = load_policy(conn, body.owner, body.broker)
        state = conn.execute("""SELECT * FROM autopilot_risk_days
            WHERE user_id=%s AND broker=%s AND account_key=%s AND trade_day=%s
        """, (body.owner, body.broker, body.account_key, today)).fetchone()
        tripped = conn.execute("""SELECT 1 FROM autopilot_risk_days
            WHERE user_id=%s AND broker=%s AND trade_day=%s AND tripped_at IS NOT NULL LIMIT 1
        """, (body.owner, body.broker, today)).fetchone()
        return decide(body, policy["effective"], state, bool(tripped), now, policy["bias_controls"])


@app.post("/observe", dependencies=auth)
def observe(event: RiskEvent):
    with POOL.connection() as conn:
        account_lock(conn, event.owner, "GLOBAL")
        account_lock(conn, event.owner, event.broker)
        now, today = clock()
        if (not 0 <= now - event.heartbeat_at <= HEARTBEAT_MS or not 0 <= now - event.observed_at <= HEARTBEAT_MS
                or event.last_loss_at is not None and event.last_loss_at > event.observed_at):
            raise HTTPException(422, "Risk telemetry timestamp is stale or in the future")
        policy = load_policy(conn, event.owner, event.broker)["effective"]
        key = (event.owner, event.broker, event.account_key, today)
        row = conn.execute("""INSERT INTO autopilot_risk_days
                (user_id,broker,account_key,trade_day,currency,opening_equity,realized_pnl,unrealized_pnl,observed_at,heartbeat_at,last_loss_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(user_id,broker,account_key,trade_day) DO UPDATE SET
                observed_at=excluded.observed_at,heartbeat_at=excluded.heartbeat_at,
                last_loss_at=GREATEST(excluded.last_loss_at, autopilot_risk_days.last_loss_at),
                realized_pnl=excluded.realized_pnl,unrealized_pnl=excluded.unrealized_pnl
            WHERE excluded.observed_at > autopilot_risk_days.observed_at
              AND excluded.heartbeat_at >= autopilot_risk_days.heartbeat_at
              AND excluded.currency=autopilot_risk_days.currency
            RETURNING *
        """, (*key, event.currency, event.opening_equity, event.realized_pnl, event.unrealized_pnl,
              event.observed_at, event.heartbeat_at, event.last_loss_at)).fetchone()
        if not row:
            return {"state": "unchanged"}
        if row["tripped_at"]:
            return {"state": "locked"}
        if -(row["realized_pnl"] + row["unrealized_pnl"]) < row["opening_equity"] * policy.daily_max_drawdown_pct:
            return {"state": "ready"}
        conn.execute("""UPDATE autopilot_risk_days SET tripped_at=%s
            WHERE (user_id,broker,account_key,trade_day)=(%s,%s,%s,%s)""", (now, *key))
        kill = conn.execute("""INSERT INTO autopilot_kill_outbox(user_id,broker,account_key,trade_day,tripped_at)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING event_id""", (*key, now)).fetchone()
        if kill:
            notification = {"event_id": kill["event_id"], "owner": event.owner, "broker": event.broker,
                            "account_key": event.account_key, "trade_day": today.isoformat(), "tripped_at": now}
            conn.execute("SELECT pg_notify('autopilot_kill', %s)", (json.dumps(notification),))
        return {"state": "locked", "event_id": kill["event_id"] if kill else None}


@app.get("/kills", dependencies=auth)
def pending_kills():
    with POOL.connection() as conn:
        return conn.execute("""SELECT event_id,replace(user_id::text,'-','') AS owner,broker,account_key,trade_day,tripped_at
            FROM autopilot_kill_outbox WHERE acknowledged_at IS NULL ORDER BY event_id LIMIT 100""").fetchall()


@app.post("/kills/{event_id}/ack", dependencies=auth, status_code=204)
def ack(event_id: int):
    with POOL.connection() as conn:
        conn.execute("UPDATE autopilot_kill_outbox SET acknowledged_at=%s WHERE event_id=%s", (clock()[0], event_id))
