"""User-scoped Redis consumer and exchange-calendar event producers."""
import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import json
import logging
from time import monotonic

from app.api.deps import user_from_row
from app.core.config import settings
from app.core.database import get_db
from app.schemas.autopilot_daemon import Release
from app.services import (
    autopilot_bias, autopilot_events as events, autopilot_guardian as guardian, autopilot_intelligence as intel,
    autopilot_lifecycle as life, autopilot_risk as risk, autopilot_workflows as workflows, broker_adapters,
    institutional_store, personal_playbook, research_center_calendar, research_radar, trading_gateway,
)
from app.services.indicator_clock import confirmed_bars, session
from app.services.market_gateway import load_series

LOG = logging.getLogger(__name__)
POLICIES = {}
WATCH_CURSOR = 0


def user_for(owner):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE id=? AND status='active' AND deleted_at IS NULL", (owner,)).fetchone()
        return user_from_row(row) if row else None


async def policy(owner, broker="GLOBAL"):
    key = owner, broker
    if (cached := POLICIES.get(key)) and monotonic() - cached[0] < 15:
        return cached[1]
    result = (await risk.policy(owner, broker))["effective"]
    if len(POLICIES) > 5000:
        POLICIES.clear()
    POLICIES[key] = monotonic(), result
    return result


def invalidate(owner):
    for key in list(POLICIES):
        if key[0] == owner:
            POLICIES.pop(key, None)


async def relevant(user, event, module):
    if event.owner and user.id != event.owner:
        return False
    if event.market:
        watched = await asyncio.to_thread(workflows.symbols, user.id)
        keys = [(event.market, event.symbol)] if event.symbol else [key for key in watched if key[0] == event.market]
        if not any(key in watched for key in keys):
            return False
        if event.symbol and watched[keys[0]]:
            policies = await asyncio.gather(*(policy(user.id, broker) for broker in watched[keys[0]]))
            return any(module in chosen["enabled_daemons"] for chosen in policies)
    return module in (await policy(user.id))["enabled_daemons"]


def feedback(event):
    if not personal_playbook.available():
        return
    owner = event.owner
    entries = []
    with get_db() as conn:
        rows = conn.execute("""SELECT payload FROM autopilot_event_outbox WHERE occurred_at>=?
            AND json_extract(payload,'$.owner')=? AND json_extract(payload,'$.kind')='FEEDBACK'
            ORDER BY occurred_at DESC LIMIT 1000""", (event.occurred_at - 90 * 86_400_000, owner)).fetchall()
        for row in rows:
            entries.append(json.loads(row["payload"])["data"])
    latest = {}
    for row in entries:
        latest.setdefault((row["type"], row["resource"]), row)
    draws = [row["accepted"] for row in latest.values() if row["type"] == "DRAWING_OUTCOME"]
    drafts = [row["accepted"] for row in latest.values() if row["type"] == "DRAFT_OUTCOME"]
    drawing_edits = [row for row in latest.values() if row["type"] == "DRAWING_EDIT"]
    offsets = [row["stop_delta_atr"] for row in latest.values() if row["type"] == "DRAFT_EDIT" and row.get("stop_delta_atr") is not None]
    if not (draws or drafts or offsets or drawing_edits):
        return
    from statistics import median

    tags = {"drawing_adoption": sum(draws) / len(draws) if draws else None,
            "draft_adoption": sum(drafts) / len(drafts) if drafts else None,
            "stop_offset_atr": max(-.3, min(.3, median(offsets))) if len(offsets) >= 3 else None,
            "drawing_samples": len(draws), "draft_samples": len(drafts), "stop_samples": len(offsets),
            "drawings_edited": len(drawing_edits), "drawing_style_changes": sum(row["style_changed"] for row in drawing_edits)}
    personal_playbook.save(owner, "PREFERENCE", "预埋单与画线使用偏好",
                          "从最近90日的已记录采纳、拒绝和止损调整中归纳。", tags=tags, origin="interaction-feedback")


async def process(event):
    if event.kind == "MARK":
        await guardian.evaluate(event, policy)
        return
    if event.kind in {"FILL", "WEEKLY", "FEEDBACK", "RADAR_ENRICH"}:
        user = await asyncio.to_thread(user_for, event.owner)
        if not user:
            return
        if event.kind == "FILL":
            await life.on_fill(user, event)
        elif event.kind == "WEEKLY":
            if "WEEKLY_BIAS" in (await policy(user.id))["enabled_daemons"]:
                trades = await asyncio.to_thread(life.list_positions, user.id, True, 5_000)
                brokers = {row["broker"] for row in trades}
                active = {broker for broker in brokers if "WEEKLY_BIAS" in (await policy(user.id, broker))["enabled_daemons"]}
                await asyncio.to_thread(autopilot_bias.report, user, event, [row for row in trades if row["broker"] in active])
        elif event.kind == "FEEDBACK":
            await asyncio.to_thread(feedback, event)
        elif await relevant(user, event, "INTRADAY_ANOMALY"):
            cards = await asyncio.to_thread(intel.read, user.id, event.data["card_id"], 1)
            if cards:
                context = await workflows.radar_context(user, event, cards[0])
                await asyncio.to_thread(intel.amend, user.id, event.data["card_id"], context)
        return
    age = events.now_ms() - event.occurred_at
    if age > (15 if event.kind == "RADAR" else 120) * 60_000:
        return
    module = "PRE_MARKET" if event.kind == "PRE_MARKET" else "INTRADAY_ANOMALY"
    users = [await asyncio.to_thread(user_for, event.owner)] if event.owner else await asyncio.to_thread(workflows.subjects)
    release_snapshot = None
    for user in users:
        if not user or not await relevant(user, event, module):
            continue
        if event.kind == "PRE_MARKET":
            payload = await workflows.briefing(user, event)
            if payload:
                intel.publish(user.id, event, "PRE_MARKET", event.market, 3 if any(item["held"] for item in payload["risks"]) else 2,
                              payload, cooldown=False)
        elif event.kind == "RELEASE":
            if release_snapshot is None:
                release_snapshot = await workflows.release(event)
            difference = release_snapshot["surprise"]
            priority = 3 if difference not in (None, 0) or event.data["kind"] == "FOMC" else 2
            intel.publish(user.id, event, "RELEASE", event.data["event_id"], priority, release_snapshot, cooldown=False)
        else:
            scope = f"{event.market}:{event.symbol}"
            data = event.data
            severity = 4 if data["kind"] == "breakout" and abs(data["return_pct"]) >= 3 else (
                3 if data["kind"] in {"volume", "breakout"} or abs(data["return_pct"]) >= 1.5 else 2)
            topic = f"RADAR:{data['kind']}"
            if intel.due(user.id, event, topic, scope, severity, data["close"]):
                payload = await workflows.radar(user, event)
                intel.publish(user.id, event, topic, scope, severity, payload, price=data["close"], enrich=True)


def ingest(release):
    stamp = int(release.occurred_at.timestamp() * 1000)
    if not 0 <= events.now_ms() - stamp <= 120 * 60_000:
        raise ValueError("Only recently released, non-future observations are accepted")
    events.emit("RELEASE", release.event_id, stamp, release.model_dump(mode="json"),
                market=release.market, symbol=release.symbol)


async def scheduled():
    stamp = events.now_ms()
    utc = datetime.fromtimestamp(stamp / 1000, UTC)
    users = await asyncio.to_thread(workflows.subjects)
    for user in users:
        with get_db() as conn:
            if utc.weekday() == 6:
                sunday = int(utc.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
                events.enqueue(conn, "WEEKLY", utc.date().isoformat(), sunday, {}, owner=user.id)
            for market in ("CN", "HK", "US"):
                slots = session(market, utc.date())
                if slots:
                    due = slots[0][0] - 30 * 60_000
                    if due <= stamp <= due + 5 * 60_000:
                        events.enqueue(conn, "PRE_MARKET", str(due), due, {"opens_at": slots[0][0]}, market=market, owner=user.id)


async def scan_watch():
    global WATCH_CURSOR
    now = events.now_ms()
    today = datetime.fromtimestamp(now / 1000, UTC).date()
    watched = await asyncio.to_thread(lambda: sorted({key for user in workflows.subjects() for key in workflows.symbols(user.id)}))
    active = [key for key in watched if any(start <= now <= end + 300_000 for start, end in session(key[0], today))]
    if not active:
        return
    selected = (active + active)[WATCH_CURSOR % len(active):WATCH_CURSOR % len(active) + min(48, len(active))]
    WATCH_CURSOR += len(selected)

    async def sample(key):
        market, symbol = key
        series = await life.optional(load_series(symbol, market, "5m", 650), 5)
        if not series:
            return
        pairs = confirmed_bars(series, (market,), now - 20_000)
        if not pairs or now - pairs[-1][1][1] > 12 * 60_000:
            return
        bar, (opening, closed) = pairs[-1]
        detected = research_radar.detect(market, symbol, [item for item, _ in pairs], 5, series.volume_unit != "none")
        with get_db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for item in detected:
                events.enqueue(conn, "RADAR", f"{item.kind}:{closed}", closed, item.model_dump(mode="json"), market=market, symbol=symbol)
            life.mark(conn, market, symbol, bar, opening, closed, exclude_paper=True)
    await workflows.limited(selected, sample)


async def scan_releases():
    now = datetime.now(UTC)
    watched = await asyncio.to_thread(lambda: sorted({key for user in workflows.subjects() for key in workflows.symbols(user.id) if key[0] != "CRYPTO"}))
    dataset = await life.optional(research_center_calendar.calendar(now.date() - timedelta(days=1), now.date(), "UTC",
                                  {"CN", "HK", "US"}, {"earnings", "macro"}, watched), 15)
    for item in (dataset[0] if dataset else []):
        if item["status"] != "released" or not item.get("occurred_at"):
            continue
        title = item["title"]
        kind = "EARNINGS" if item["kind"] == "earnings" else "CPI" if "cpi" in title.casefold() or "消费者价格" in title else (
            "FOMC" if "fomc" in title.casefold() else None)
        if not kind:
            continue
        at = datetime.fromisoformat(item["occurred_at"])
        if not timedelta(0) <= now - at <= timedelta(hours=2):
            continue
        ingest(Release(event_id=item["event_id"], kind=kind, market=item["region"], symbol=(item["instrument"] or {}).get("code"),
                       title=title, source=item["source"], occurred_at=at,
                       actual=item.get("actual"), consensus=item.get("estimate"), previous=item.get("previous"), unit=item.get("unit")))


async def enrich_releases():
    from app.schemas.autopilot_daemon import DaemonEvent

    with get_db() as conn:
        reads = conn.execute("""SELECT id,event_id,occurred_at,payload_json FROM autopilot_intelligence
            WHERE kind='RELEASE' AND occurred_at BETWEEN ? AND ? AND json_extract(payload_json,'$.opening_gap') IS NULL
            ORDER BY occurred_at DESC LIMIT 60""",
            (events.now_ms() - 16 * 60 * 60_000, events.now_ms() - 6 * 60_000)).fetchall()
    by_event = {}
    for row in reads:
        by_event.setdefault(row["event_id"], []).append(row)

    async def update(rows):
        row = rows[0]
        old = json.loads(row["payload_json"])
        event = DaemonEvent(id=row["event_id"].split(":")[0], market=old["market"], symbol=old.get("symbol"),
                            occurred_at=row["occurred_at"], data=old["release"], kind="RELEASE")
        fresh = await workflows.release(event)
        if fresh["opening_gap"] is None:
            return
        for key in ("options", "opening_gap", "gap_evidence"):
            fresh[key] = fresh[key] if fresh[key] is not None else old.get(key)
        fresh["coverage"]["iv"] |= old.get("coverage", {}).get("iv", False)
        with get_db() as conn:
            conn.executemany("UPDATE autopilot_intelligence SET payload_json=? WHERE id=?",
                             [(json.dumps(fresh, ensure_ascii=False), entry["id"]) for entry in rows])
    await workflows.limited(list(by_event.values())[:8], update, parallel=4)


async def reconcile_live():
    owners = await asyncio.to_thread(workflows.subjects)
    async def update(pair):
        user, name = pair
        await life.optional(trading_gateway.sync_orders(user, name), 12)
    await workflows.limited([(user, name) for user in owners for name in broker_adapters.enabled_brokers(user) if name != "PAPER"], update)


@asynccontextmanager
async def lifespan():
    if not settings.autopilot_enabled:
        yield
        return
    if settings.knowledge_database_url and (settings.autopilot_events_redis_url or personal_playbook.available()):
        await asyncio.to_thread(personal_playbook.migrate)
    if not settings.autopilot_events_redis_url:
        yield
        return
    task = asyncio.create_task(events.run(process), name="autopilot-daemon")
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
