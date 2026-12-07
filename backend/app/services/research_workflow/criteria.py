"""Encrypted owner-scoped follow-up rules with revisioned decisions and a durable inbox."""
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.core.secrets import SecretsManager
from app.services import indicator_clock, research_center_finance as finance
from app.services.research_workflow import delivery, store


def seal(owner, criterion, payload):
    return SecretsManager(settings).encrypt(json.dumps({"owner": owner, "criterion": str(criterion), "payload": payload}, ensure_ascii=False))


def unseal(owner, criterion, content):
    value = json.loads(SecretsManager(settings).decrypt(content))
    if (value.get("owner"), value.get("criterion")) != (owner, str(criterion)):
        raise store.Conflict
    return value["payload"]


def reminder_time(market, day, timezone):
    zone = ZoneInfo(timezone)
    exchange_day = datetime.combine(day, datetime.min.time(), zone).astimezone(ZoneInfo(finance.TZ[market])).date()
    for offset in range(12):
        bounds = indicator_clock.session(market, exchange_day + timedelta(days=offset))
        if bounds:
            close = datetime.fromtimestamp(bounds[-1][1] / 1000, UTC)
            if close.astimezone(zone).date() >= day:
                return close + timedelta(minutes=15)
    raise ValueError("exchange_calendar_unavailable")


def read_model(row):
    content = unseal(row["owner_id"], row["criterion_id"], row["sealed_content"])
    return {key: value for key, value in row.items() if key not in {"owner_id", "sealed_content"}} | content


def reschedule(conn, owner, criterion, revision, market, due_on, timezone):
    conn.execute("""
        INSERT INTO research_workflow.criterion_schedule(owner_id,criterion_id,revision,notify_at) VALUES(%s,%s,%s,%s)
        ON CONFLICT(criterion_id) DO UPDATE SET revision=excluded.revision,notify_at=excluded.notify_at
    """, (owner, criterion, revision, reminder_time(market, due_on, timezone)))


def create(owner, request):
    criterion = uuid4()
    market = request.instrument.market
    code = finance.code_for(market, request.instrument.code)
    if not 2000 <= request.due_on.year <= 2099:
        raise ValueError
    if request.notify_push and not delivery.enabled():
        raise ValueError("research_criteria_push_disabled")
    content = seal(owner, criterion, {"title": request.title, "statement": request.statement})
    with store.connection() as conn:
        store.set_owner(conn, owner)
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 818195))", (owner,))
        if conn.execute("""SELECT count(*) AS count FROM research_workflow.criteria WHERE owner_id=%s""",
                        (owner,)).fetchone()["count"] >= 200:
            raise store.QuotaExceeded
        if request.origin_run_id:
            run = store._get(conn, owner, request.origin_run_id)
            if (run["market"], run["code"]) != (market, code) or not run["report_available"]:
                raise store.Conflict
        row = conn.execute("""
            INSERT INTO research_workflow.criteria(owner_id,criterion_id,market,code,kind,due_on,timezone,sealed_content,origin_run_id,
                                                   notify_push,quiet_start,quiet_end)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *
        """, (owner, criterion, market, code, request.kind, request.due_on, request.timezone,
              content, request.origin_run_id, request.notify_push, request.quiet_start, request.quiet_end)).fetchone()
        reschedule(conn, owner, criterion, 1, market, request.due_on, request.timezone)
        return read_model(row)


def mutate(owner, criterion, request, *, review):
    with store.connection() as conn:
        store.set_owner(conn, owner)
        current = conn.execute("""SELECT * FROM research_workflow.criteria
            WHERE owner_id=%s AND criterion_id=%s FOR UPDATE""", (owner, criterion)).fetchone()
        if not current:
            raise LookupError
        if current["revision"] != request.revision:
            raise store.Conflict
        due_on, timezone = (current["due_on"], current["timezone"]) if review else (request.due_on, request.timezone)
        status = request.outcome if review else current["status"]
        notify = current["notify_push"] if review or request.notify_push is None else request.notify_push
        quiet_start, quiet_end = (current["quiet_start"], current["quiet_end"]) if review or request.quiet_start is None else (
            request.quiet_start, request.quiet_end)
        if notify and not current["notify_push"] and not delivery.enabled():
            raise ValueError("research_criteria_push_disabled")
        if not 2000 <= due_on.year <= 2099 or (not review and status != "pending"):
            raise store.Conflict
        revision = current["revision"] + 1
        row = conn.execute("""UPDATE research_workflow.criteria
            SET status=%s,due_on=%s,timezone=%s,revision=%s,notify_push=%s,quiet_start=%s,quiet_end=%s,updated_at=now()
            WHERE owner_id=%s AND criterion_id=%s RETURNING *""",
                           (status, due_on, timezone, revision, notify, quiet_start, quiet_end, owner, criterion)).fetchone()
        detail = ({"status": status, "note": request.note} if review else
                   {"before": current["due_on"].isoformat(), "after": due_on.isoformat(), "timezone": timezone,
                    "notify_push": notify, "quiet_start": quiet_start, "quiet_end": quiet_end})
        conn.execute("""INSERT INTO research_workflow.criterion_activity(owner_id,criterion_id,revision,change_type,sealed_content)
             VALUES(%s,%s,%s,%s,%s)""", (owner, criterion, revision, "review" if review else "rescheduled", seal(owner, criterion, detail)))
        conn.execute("""UPDATE research_workflow.criterion_delivery SET state='cancelled',lease=NULL
            WHERE owner_id=%s AND criterion_id=%s AND state IN ('waiting','sending')""", (owner, criterion))
        if status != "pending":
            conn.execute("DELETE FROM research_workflow.criterion_schedule WHERE owner_id=%s AND criterion_id=%s", (owner, criterion))
        else:
            reschedule(conn, owner, criterion, revision, row["market"], due_on, timezone)
        return read_model(row)


def listing(owner, criterion=None):
    with store.connection() as conn:
        store.set_owner(conn, owner)
        rows = conn.execute("""
            SELECT * FROM research_workflow.criteria WHERE owner_id=%s AND (%s::uuid IS NULL OR criterion_id=%s)
            ORDER BY (status='pending') DESC,due_on,criterion_id LIMIT 100
        """, (owner, criterion, criterion)).fetchall()
        if criterion and not rows:
            raise LookupError
        return [read_model(row) for row in rows]


def history(owner, criterion):
    with store.connection() as conn:
        store.set_owner(conn, owner)
        if not conn.execute("SELECT 1 FROM research_workflow.criteria WHERE owner_id=%s AND criterion_id=%s",
                            (owner, criterion)).fetchone():
            raise LookupError
        rows = conn.execute("""SELECT revision,change_type,sealed_content,at FROM research_workflow.criterion_activity
            WHERE owner_id=%s AND criterion_id=%s ORDER BY revision DESC LIMIT 100""", (owner, criterion)).fetchall()
        return [{key: value for key, value in row.items() if key != "sealed_content"}
                | unseal(owner, criterion, row["sealed_content"]) for row in rows]


def due():
    with store.connection() as conn:
        return conn.execute("""
            SELECT owner_id,criterion_id,revision FROM research_workflow.criterion_schedule WHERE notify_at<=now()
            ORDER BY notify_at LIMIT 30
        """).fetchall()


def make_notice(item, active):
    owner, criterion, revision = item["owner_id"], item["criterion_id"], item["revision"]
    with store.connection() as conn:
        store.set_owner(conn, owner)
        current = conn.execute("""SELECT status,revision,notify_push,timezone,quiet_start,quiet_end
            FROM research_workflow.criteria WHERE owner_id=%s AND criterion_id=%s
            FOR UPDATE""", (owner, criterion)).fetchone()
        if not current or current["revision"] != revision or current["status"] != "pending":
            return
        scheduled = conn.execute("""DELETE FROM research_workflow.criterion_schedule
            WHERE owner_id=%s AND criterion_id=%s AND revision=%s AND notify_at<=now() RETURNING notify_at""",
            (owner, criterion, revision)).fetchone()
        if scheduled and active:
            conn.execute("""INSERT INTO research_workflow.criterion_inbox(owner_id,criterion_id,revision)
                 VALUES(%s,%s,%s) ON CONFLICT DO NOTHING""", (owner, criterion, revision))
            expires = scheduled["notify_at"] + delivery.MAX_DELAY
            if delivery.enabled() and current["notify_push"] and (now := finance.utcnow()) < expires:
                next_at = delivery.outside_quiet_hours(now, current["timezone"], current["quiet_start"], current["quiet_end"])
                conn.execute("""INSERT INTO research_workflow.criterion_delivery(event_id,owner_id,criterion_id,revision,next_at,expires_at)
                    VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""", (uuid4(), owner, criterion, revision, next_at, expires))


def inbox(owner):
    with store.connection() as conn:
        store.set_owner(conn, owner)
        return conn.execute("""
            SELECT i.criterion_id,i.revision,i.created_at,i.read_at,c.due_on,c.market,c.code,c.kind,d.state AS push_state
            FROM research_workflow.criterion_inbox i JOIN research_workflow.criteria c USING(owner_id,criterion_id)
            LEFT JOIN research_workflow.criterion_delivery d ON d.owner_id=i.owner_id AND d.criterion_id=i.criterion_id AND d.revision=i.revision
            WHERE i.owner_id=%s AND c.revision=i.revision ORDER BY i.created_at DESC LIMIT 100
        """, (owner,)).fetchall()


def mark_read(owner, criterion, revision):
    with store.connection() as conn:
        store.set_owner(conn, owner)
        row = conn.execute("""UPDATE research_workflow.criterion_inbox SET read_at=COALESCE(read_at,now())
            WHERE owner_id=%s AND criterion_id=%s AND revision=%s RETURNING read_at""", (owner, criterion, revision)).fetchone()
        if not row:
            raise LookupError
        return row
