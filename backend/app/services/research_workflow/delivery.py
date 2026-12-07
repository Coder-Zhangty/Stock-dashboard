"""Generic due-checkpoint pushes using the existing APNs/FCM and device registry."""
import asyncio
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from psycopg.types.json import Jsonb

from app.core.config import settings
from app.services import alert_routing, research_center_finance as finance
from app.services.mobile_push import MobilePush
from app.services.research_workflow import store

MAX_DELAY = timedelta(hours=36)


def enabled():
    if not {"research_criteria", "research_criteria_push"} <= finance.features():
        return False
    return bool(settings.alert_fcm_service_account_file
                or all((settings.alert_apns_team_id, settings.alert_apns_key_id, settings.alert_apns_key_file, settings.alert_apns_topic))
                or settings.alert_push_gateway_token and any((settings.alert_apns_gateway, settings.alert_fcm_gateway,
                                                               settings.alert_android_gateway)))


def outside_quiet_hours(stamp, zone_name, quiet_start="22:00", quiet_end="08:00"):
    zone = ZoneInfo(zone_name)
    start, end = time.fromisoformat(quiet_start), time.fromisoformat(quiet_end)
    if start == end:
        return stamp
    today = stamp.astimezone(zone).date()
    for day in (today - timedelta(days=1), today):
        opening = datetime.combine(day, start, zone)
        closing = datetime.combine(day + timedelta(days=start > end), end, zone)
        # Cover both interpretations when a local clock changes overnight.
        first = min(opening.astimezone(UTC), opening.replace(fold=1).astimezone(UTC))
        last = max(closing.astimezone(UTC), closing.replace(fold=1).astimezone(UTC))
        if first <= stamp < last:
            return last
    return stamp


def claim():
    with store.connection() as conn:
        conn.execute("""UPDATE research_workflow.criterion_delivery SET state='cancelled',lease=NULL
            WHERE state IN ('waiting','sending') AND expires_at<=now()""")
        return conn.execute("""WITH ready AS (
            SELECT event_id FROM research_workflow.criterion_delivery
            WHERE state IN ('waiting','sending') AND next_at<=now() AND expires_at>now()
            ORDER BY next_at,event_id FOR UPDATE SKIP LOCKED LIMIT 4
        ) UPDATE research_workflow.criterion_delivery AS d SET state='sending',lease=%s,next_at=now()+interval '60 seconds'
          FROM ready WHERE ready.event_id=d.event_id RETURNING d.*""", (uuid4(),)).fetchall()


def pending(job):
    with store.connection() as conn:
        store.set_owner(conn, job["owner_id"])
        return conn.execute("""SELECT c.timezone,c.quiet_start,c.quiet_end FROM research_workflow.criteria c
            JOIN research_workflow.criterion_delivery d USING(owner_id,criterion_id,revision)
            JOIN research_workflow.criterion_inbox i USING(owner_id,criterion_id,revision)
            WHERE d.owner_id=%s AND d.event_id=%s AND d.lease=%s AND d.expires_at>now()
                  AND c.status='pending' AND c.notify_push AND i.read_at IS NULL""",
                            (job["owner_id"], job["event_id"], job["lease"])).fetchone()


def finish(job, state, delivered, attempts, next_at):
    with store.connection() as conn:
        conn.execute("""UPDATE research_workflow.criterion_delivery
            SET state=%s,delivered=%s,attempts=%s,next_at=%s,lease=NULL WHERE event_id=%s AND lease=%s""",
                     (state, Jsonb(sorted(delivered)), attempts, next_at, job["event_id"], job["lease"]))


async def dispatch(active_account):
    jobs = await asyncio.to_thread(claim)
    if not jobs:
        return
    async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False, http2=True,
                                 limits=httpx.Limits(max_connections=16)) as client:
        provider = MobilePush(client)
        await asyncio.gather(*(push(client, job, active_account, provider) for job in jobs))


async def push(client, job, active_account, provider):
    now = finance.utcnow()
    delivered = set(job["delivered"])
    attempts = job["attempts"]
    current = await asyncio.to_thread(pending, job)
    if not current or not enabled() or not await asyncio.to_thread(active_account, job["owner_id"]):
        await asyncio.to_thread(finish, job, "cancelled", delivered, attempts, now)
        return
    next_at = outside_quiet_hours(now, current["timezone"], current["quiet_start"], current["quiet_end"])
    if next_at > now:
        await asyncio.to_thread(finish, job, "waiting", delivered, attempts, next_at)
        return
    notice = {"type": "RESEARCH_CHECKPOINT", "event_id": str(job["event_id"]), "title": "投研提醒 · Research reminder",
              "message": "打开应用查看研究收件箱。 Open the app to check your research inbox.", "deep_link": "app://chart"}
    delivered, retry = await alert_routing.deliver_to_devices(client, job["owner_id"], notice, delivered, provider)
    attempts += 1
    state = "waiting" if retry and attempts < 5 else "delivered" if delivered else "undelivered"
    await asyncio.to_thread(finish, job, state, delivered, attempts, now+timedelta(seconds=5*2**attempts))
