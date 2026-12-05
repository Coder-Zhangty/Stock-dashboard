"""Server-only client for the pre-broker risk boundary and local paper fail-safe."""
import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
import json
from threading import Event, Thread
from time import time
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

import httpx
from fastapi import HTTPException
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect as sync_connect

from app.core.config import settings
from app.core.database import get_db
from app.schemas.autopilot import GuardInput, Policy
from app.schemas.trading import Asset
from app.services import paper_trading as paper, research_scan, trading_risk
from app.services.indicator_clock import confirmed_bars

PAPER_CLOCK = 0


def now_ms():
    return int(time() * 1000)


def day_for(stamp=None):
    return datetime.fromtimestamp((stamp if stamp is not None else now_ms()) / 1000, UTC).date().isoformat()


def private_url():
    base = settings.autopilot_risk_url.rstrip("/")
    url = urlsplit(base)
    if (url.scheme not in {"http", "https"} or not url.hostname or url.username or url.fragment or url.query
            or url.scheme == "http" and url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or len(settings.autopilot_risk_token) < 32):
        raise RuntimeError("The private risk gateway is not configured")
    return base


def authorization():
    return {"Authorization": f"Bearer {settings.autopilot_risk_token}"}


async def call(method, path, body=None):
    base = private_url()
    try:
        async with httpx.AsyncClient(timeout=3, follow_redirects=False, trust_env=False) as client:
            response = await client.request(method, f"{base}{path}", json=body,
                                            headers=authorization())
        if response.status_code in {403, 409, 422}:
            raise HTTPException(response.status_code, response.json().get("detail", "Risk gateway rejected the request"))
        response.raise_for_status()
        return response.json() if response.content else None
    except (httpx.HTTPError, ValueError) as exc:
        raise RuntimeError("The private risk gateway is unavailable") from exc


async def policy(owner, broker):
    return await call("GET", f"/policies/{owner}/{broker}")


def paper_values(conn, owner, denomination):
    rows = conn.execute("SELECT market,symbol,quantity,mark,average_price FROM paper_trade_positions WHERE user_id=?", (owner,)).fetchall()
    positions = [row for row in rows if paper.currency(row["market"], row["symbol"]) == denomination]
    equity = paper.wallet(conn, owner, denomination) + sum(row["quantity"] * row["mark"] for row in positions)
    pnl = sum((row["mark"] - row["average_price"]) * row["quantity"] for row in positions)
    return equity, pnl


def paper_day(conn, owner, denomination, day):
    current = conn.execute("SELECT * FROM paper_autopilot_days WHERE user_id=? AND day=? AND currency=?",
                           (owner, day, denomination)).fetchone()
    if current:
        return current
    equity, pnl = paper_values(conn, owner, denomination)
    return conn.execute("""INSERT INTO paper_autopilot_days
        (user_id,day,currency,opening_equity,opening_unrealized) VALUES(?,?,?,?,?) RETURNING *
    """, (owner, day, denomination, equity, pnl)).fetchone()


def append_realized(conn, owner, denomination, day, realized, loss_at=None):
    conn.execute("""UPDATE paper_autopilot_days SET realized=realized+?,
        last_loss_at=COALESCE(?,last_loss_at) WHERE user_id=? AND day=? AND currency=?
    """, (realized, loss_at, owner, day, denomination))


def cancel_paper(conn, owner, day, stamp):
    conn.execute("""UPDATE trade_orders SET status='CANCELLED',
        order_json=json_set(order_json,'$.status','CANCELLED','$.revision',COALESCE(json_extract(order_json,'$.revision'),0)+1,
                            '$.venue_notice','DAILY_KILL_SWITCH')
        WHERE user_id=? AND broker='PAPER' AND status IN ('OPEN','PARTIAL')""", (owner,))
    conn.execute("""UPDATE staged_draft_orders SET status='REJECTED',revision=revision+1
        WHERE user_id=? AND status='RULE_ARMED'""", (owner,))
    conn.execute("UPDATE autopilot_rules SET status='REJECTED',last_error='DAILY_KILL_SWITCH' WHERE user_id=? AND status='ARMED'", (owner,))
    conn.execute("""INSERT OR IGNORE INTO autopilot_notices(user_id,broker,trade_day,created_at)
        VALUES(?, 'PAPER', ?, ?)""", (owner, day, stamp))
    conn.execute("""INSERT OR IGNORE INTO autopilot_notice_delivery(id,user_id,broker,trade_day,next_at)
        VALUES(?,?,'PAPER',?,?)""", (str(uuid5(NAMESPACE_URL, f"autopilot-kill:{owner}:PAPER:{day}")), owner, day, stamp))


def locked(conn, owner, day):
    return conn.execute("SELECT 1 FROM autopilot_notices WHERE user_id=? AND broker='PAPER' AND trade_day=?",
                        (owner, day)).fetchone() is not None


def check_paper_opening(conn, owner):
    stamp = now_ms()
    if locked(conn, owner, day_for(stamp)):
        raise PermissionError("DAILY_KILL_SWITCH")
    if not 0 <= stamp - PAPER_CLOCK <= 5_000:
        raise PermissionError("HEARTBEAT_OR_ACCOUNT_STALE")
    if conn.execute("SELECT 1 FROM autopilot_local_bias_controls WHERE user_id=? AND control='LARGE_LOSS_COOLDOWN'", (owner,)).fetchone():
        if recent_large_loss(conn, owner, "PAPER", stamp):
            raise PermissionError("POST_LARGE_LOSS_COOLDOWN")


def recent_large_loss(conn, owner, broker, stamp):
    row = conn.execute("""SELECT max(closed_at) FROM autopilot_position_lifecycle WHERE user_id=? AND broker=?
        AND closed_at BETWEEN ? AND ? AND realized<=-.015*opening_value""",
        (owner, broker, stamp - 30 * 60_000, stamp)).fetchone()
    return row[0]


def apply_bias_locally(owner, control):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        inserted = conn.execute("INSERT OR IGNORE INTO autopilot_local_bias_controls VALUES(?,?)", (owner, control)).rowcount
        if inserted:
            conn.execute("""UPDATE trade_orders SET status='CANCELLED',order_json=json_set(order_json,'$.status','CANCELLED',
                '$.revision',json_extract(order_json,'$.revision')+1,'$.venue_notice','RISK_POLICY_CHANGED')
                WHERE user_id=? AND broker='PAPER' AND status='OPEN' AND coalesce(json_extract(order_json,'$.reduce_only'),0)=0""", (owner,))


def trip_paper(conn, owner, denomination, day, stamp):
    row = paper_day(conn, owner, denomination, day)
    if row["tripped_at"]:
        return True
    _, pnl = paper_values(conn, owner, denomination)
    limit = conn.execute("SELECT loss_limit FROM paper_autopilot_limits WHERE user_id=?", (owner,)).fetchone()
    if -(row["realized"] + pnl - row["opening_unrealized"]) < max(0, row["opening_equity"]) * (limit[0] if limit else .03):
        return False
    conn.execute("UPDATE paper_autopilot_days SET tripped_at=? WHERE user_id=? AND day=? AND currency=?",
                 (stamp, owner, day, denomination))
    cancel_paper(conn, owner, day, stamp)
    return True


def set_paper_limit(owner, limit):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""INSERT INTO paper_autopilot_limits VALUES (?,?)
            ON CONFLICT(user_id) DO UPDATE SET loss_limit=excluded.loss_limit""", (owner, limit))
        stamp = now_ms()
        day = day_for(stamp)
        for row in conn.execute("SELECT currency FROM paper_autopilot_days WHERE user_id=? AND day=?", (owner, day)).fetchall():
            trip_paper(conn, owner, row["currency"], day, stamp)


def paper_observation(owner, denomination, loss_limit=None):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        stamp, day = now_ms(), day_for()
        if loss_limit is not None:
            conn.execute("""INSERT INTO paper_autopilot_limits VALUES (?,?)
                ON CONFLICT(user_id) DO UPDATE SET loss_limit=excluded.loss_limit""", (owner, loss_limit))
        row = paper_day(conn, owner, denomination, day)
        _, pnl = paper_values(conn, owner, denomination)
        trip_paper(conn, owner, denomination, day, stamp)
        return {"owner": owner, "broker": "PAPER", "account_key": f"paper-{denomination}", "currency": denomination,
                "opening_equity": str(row["opening_equity"]), "realized_pnl": str(row["realized"]),
                "unrealized_pnl": str(pnl - row["opening_unrealized"]), "observed_at": stamp, "heartbeat_at": PAPER_CLOCK,
                "last_loss_at": row["last_loss_at"]}


def exposure_rows(request, account, assets, histories, now):
    matrix = trading_risk.matrix_for(assets, histories, "pearson", now)
    index = {(asset.market, asset.symbol): i for i, asset in enumerate(assets)}
    balances = {row.currency: row.equity for row in account.balances}
    result = []
    for position in account.positions:
        if not position.quantity:
            continue
        i = index[position.market, position.symbol]
        equity = balances.get(position.currency)
        if not equity or equity <= 0 or position.mark is None or position.mark <= 0:
            result.append({"weight": 1, "correlation": None, "sessions": 0})
            continue
        sign = (1 if position.quantity > 0 else -1) * (1 if request.side == "BUY" else -1)
        corr = matrix.coefficients[0][i]
        result.append({"weight": abs(position.quantity) * position.mark / equity,
                       "correlation": corr * sign if corr is not None else None, "sessions": matrix.samples[0][i]})
    return result


async def assess(owner, request, account, *, quantity=None, autonomous=True):
    options = await policy(owner, request.broker)
    effective = Policy.model_validate(options["effective"])
    controls = options.get("bias_controls", [])
    currency = paper.currency(request.market, request.symbol)
    balance = next((row for row in account.balances if row.currency == currency and row.equity > 0), None)
    if not balance:
        raise ValueError("No positive account equity in the instrument currency")
    if request.broker != "PAPER":
        # Current live adapters cannot attest to provider heartbeat plus realized/unrealized day P&L.
        raise PermissionError("Verified live broker telemetry is not connected to the independent risk service")
    assets = [Asset(market=m, symbol=s) for m, s in dict.fromkeys([(request.market, request.symbol),
              *((p.market, p.symbol) for p in account.positions if p.quantity)])]
    histories = await trading_risk.histories(assets, count=125)
    cutoff = now_ms() - 60_000
    for index, (asset, series) in enumerate(zip(assets, histories, strict=True)):
        expected = research_scan.latest_expected_close(asset.market, "1D", cutoff)
        bars = confirmed_bars(series, (asset.market,), cutoff) if series else []
        if not bars or not expected or bars[-1][1][1] < expected:
            histories[index] = None
    risk, exposure = await asyncio.gather(
        asyncio.to_thread(trading_risk.compute_risk, request, account, assets, histories, cutoff),
        asyncio.to_thread(exposure_rows, request, account, assets, histories, cutoff),
    )
    observed = await asyncio.to_thread(paper_observation, owner, currency, float(effective.daily_max_drawdown_pct))
    if observed["heartbeat_at"]:
        await call("POST", "/observe", observed)
    fear, loss = None, None
    if "OVERHEAT_HALF" in controls:
        from app.services import autopilot_lifecycle, market_sentiment

        cutoff_time = datetime.now(UTC)
        snapshot = await autopilot_lifecycle.optional(market_sentiment.dashboard(request.market, request.market, cutoff_time), 3)
        if snapshot:
            fear = snapshot["market_fear_greed"].get("score")
    if "LARGE_LOSS_COOLDOWN" in controls:
        with get_db() as conn:
            loss = recent_large_loss(conn, owner, request.broker, now_ms())
    body = GuardInput(owner=owner, broker=request.broker, account_key=observed["account_key"], currency=currency,
                    equity=Decimal(str(balance.equity)), buying_power=Decimal(str(max(0, balance.buying_power))),
                    entry=request.entry_price, stop=request.stop_loss_price, target=request.take_profit_price,
                    quantity=quantity, risk_per_trade_pct=request.risk_per_trade_pct, lot=trading_risk.lot(request.market),
                    atr=risk.atr_14 if risk.atr_14 else None,
                     exposures=exposure, autonomous=autonomous, fear_greed=fear, latest_large_loss_at=loss)
    decision = await call("POST", "/evaluate", body.model_dump(mode="json"))
    qty = float(decision["recommended_qty"])
    decision["risk_budget"] = balance.equity * float(decision["risk_per_trade_pct"])
    decision["buying_power"] = max(0, balance.buying_power)
    decision["sizing"] = risk.model_dump() | {
        "recommended_qty": qty, "nominal_weight": qty * request.entry_price / balance.equity,
        "max_loss_amount": decision["max_loss_amount"], "risk_per_trade_pct": decision["risk_per_trade_pct"],
        "risk_reward_ratio": decision["risk_reward_ratio"], "risk_warnings": decision["warnings"],
        "correlation_block": "CORRELATED_CONCENTRATION" in decision["warnings"],
        "portfolio_max_correlation": max((row["correlation"] for row in exposure
                                          if row["sessions"] >= 60 and row["correlation"] is not None), default=None),
        "data_complete": not {"ATR_UNAVAILABLE", "CORRELATION_UNVERIFIED", "HEARTBEAT_OR_ACCOUNT_STALE"}.intersection(decision["warnings"]),
    }
    return decision


def _cancel_received(row):
    day = row["trade_day"]
    if row["broker"] != "PAPER":
        return False
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if day == day_for() and not locked(conn, row["owner"], day):
            cancel_paper(conn, row["owner"], day, row["tripped_at"])
    return True


def _trips():
    with get_db() as conn:
        return conn.execute("""SELECT user_id,currency FROM paper_autopilot_days
            WHERE day=? AND tripped_at IS NOT NULL ORDER BY tripped_at DESC LIMIT 50""", (day_for(),)).fetchall()


async def monitor():
    try:
        kills = await call("GET", "/kills")
        for row in kills:
            if await asyncio.to_thread(_cancel_received, row):
                await call("POST", f"/kills/{row['event_id']}/ack")
        for row in await asyncio.to_thread(_trips):
            await call("POST", "/observe", await asyncio.to_thread(paper_observation, row["user_id"], row["currency"]))
    except (RuntimeError, ValueError, HTTPException):
        pass


def websocket_for(path):
    base = private_url()
    return connect("ws" + base[4:] + path, additional_headers=authorization(), open_timeout=2,
                   close_timeout=1, ping_interval=15, proxy=None, max_size=2048)


async def watch_heartbeat():
    global PAPER_CLOCK
    while True:
        try:
            async with websocket_for("/heartbeat") as socket:
                while True:
                    await socket.send("heartbeat")
                    async with asyncio.timeout(2):
                        if await socket.recv() != "ready":
                            raise RuntimeError("Unexpected risk heartbeat")
                    PAPER_CLOCK = now_ms()
                    await asyncio.sleep(1)
        except (OSError, RuntimeError, WebSocketException, TimeoutError):
            # Keep the last verified timestamp; local opening checks expire it at five seconds.
            await asyncio.sleep(1)


def watch_kills(stop: Event):
    # Keep dispatch independent of chart requests, scanners and the scheduler's event loop.
    with httpx.Client(timeout=2, trust_env=False, follow_redirects=False) as client:
        while not stop.is_set():
            try:
                base = private_url()
                with sync_connect("ws" + base[4:] + "/kills/live", additional_headers=authorization(), proxy=None,
                                  open_timeout=2, close_timeout=1, ping_interval=15, max_size=2048) as socket:
                    while not stop.is_set():
                        try:
                            message = socket.recv(timeout=1)
                        except TimeoutError:
                            continue
                        row = json.loads(message)
                        if _cancel_received(row):
                            client.post(f"{base}/kills/{row['event_id']}/ack", headers=authorization()).raise_for_status()
            except (OSError, RuntimeError, ValueError, WebSocketException, httpx.HTTPError, TimeoutError):
                # The scheduler retries any committed cancel event that was not acknowledged.
                stop.wait(1)


@asynccontextmanager
async def lifespan():
    if not settings.autopilot_enabled:
        yield
        return
    heartbeat = asyncio.create_task(watch_heartbeat())
    stop = Event()
    worker = Thread(target=watch_kills, args=(stop,), name="autopilot-kill-receiver", daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop.set()
        heartbeat.cancel()
        await asyncio.gather(heartbeat, return_exceptions=True)
        await asyncio.to_thread(worker.join, 4)
