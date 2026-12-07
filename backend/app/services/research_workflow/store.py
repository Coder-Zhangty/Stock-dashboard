"""PostgreSQL queue, fenced checkpoints, and account-scoped research records."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

from app.core.config import settings
from app.schemas.research_workflow import STAGES
from app.services.research_workflow import policy

MIGRATIONS = Path(__file__).resolve().parents[3] / "migrations"
TERMINAL = ("complete", "incomplete", "failed", "cancelled")
LEASE = timedelta(seconds=60)
MAX_CLAIMS = 4
POOL = None
OPTIONS = {"row_factory": dict_row, "connect_timeout": 3,
           "options": "-c statement_timeout=5000 -c lock_timeout=2500"}


class Unavailable(RuntimeError):
    pass


class Conflict(RuntimeError):
    pass


class QuotaExceeded(RuntimeError):
    pass


class LeaseLost(RuntimeError):
    pass


def digest(payload):
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False,
                             separators=(",", ":")).encode()).hexdigest()


@contextmanager
def connection():
    if not settings.research_workflow_database_url:
        raise Unavailable
    try:
        manager = POOL.connection() if POOL is not None else psycopg.connect(settings.research_workflow_database_url, **OPTIONS)
        with manager as conn:
            yield conn
    except (psycopg.Error, PoolTimeout) as exc:
        raise Unavailable from exc


@asynccontextmanager
async def lifespan():
    global POOL
    if not settings.research_workflow_database_url:
        yield
        return
    pool = ConnectionPool(settings.research_workflow_database_url, min_size=0, max_size=8, timeout=3,
                          kwargs=OPTIONS, open=False)
    pool.open()
    POOL = pool
    try:
        yield
    finally:
        POOL = None
        await asyncio.to_thread(pool.close)


def set_owner(conn, owner):
    conn.execute("SELECT set_config('trade.research_owner', %s, true)", (owner,))


def ready():
    try:
        with connection() as conn:
            row = conn.execute("""
                 SELECT EXISTS(SELECT 1 FROM information_schema.columns
                     WHERE table_schema='research_workflow' AND table_name='library_chunks' AND column_name='embedding') AS installed,
                       rolsuper OR rolbypassrls AS bypass,
                       EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                               WHERE n.nspname='research_workflow' AND c.relkind='r'
                               AND pg_has_role(c.relowner, 'MEMBER')) AS owns_tables
                FROM pg_roles WHERE rolname=current_user
            """).fetchone()
            return row["installed"] and not row["bypass"] and not row["owns_tables"]
    except Unavailable:
        return False


def migrate(dsn):
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(721615088)")
        for migration in ("007_research_workflow.sql", "008_research_criteria.sql", "009_portfolio_ledger.sql",
                          "010_research_library.sql", "011_industry_notes.sql", "012_research_audit.sql",
                          "013_document_answers.sql", "014_portfolio_corrections.sql", "015_research_delivery.sql",
                          "016_portfolio_migration_receipts.sql", "017_research_retention.sql", "018_document_index_jobs.sql",
                          "019_research_archive_tags.sql", "020_research_dispatch.sql", "021_research_document_vectors.sql"):
            conn.execute((MIGRATIONS / migration).read_text(encoding="utf-8"))


def emit(conn, owner, run, kind, details=None):
    row = conn.execute("""
        UPDATE research_workflow.runs SET last_seq=last_seq+1 WHERE owner_id=%s AND run_id=%s
        RETURNING last_seq
    """, (owner, run)).fetchone()
    conn.execute("INSERT INTO research_workflow.events(owner_id,run_id,seq,kind,details) VALUES(%s,%s,%s,%s,%s)",
                 (owner, run, row["last_seq"], kind, Jsonb(details or {})))


def attempt(owner, idempotency_key, request_hash):
    with connection() as conn:
        set_owner(conn, owner)
        old = conn.execute("SELECT run_id,request_hash FROM research_workflow.runs WHERE owner_id=%s AND idempotency_key=%s",
                           (owner, idempotency_key)).fetchone()
        if old and old["request_hash"] != request_hash:
            raise Conflict
        return _get(conn, owner, old["run_id"]) if old else None


def enqueue(owner, key, request_hash, target, as_of, plan, daily_limit, concurrent_limit, *, frozen=None):
    with connection() as conn:
        set_owner(conn, owner)
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 818192))", (owner,))
        old = conn.execute("SELECT run_id,request_hash FROM research_workflow.runs WHERE owner_id=%s AND idempotency_key=%s",
                           (owner, key)).fetchone()
        if old:
            if old["request_hash"] != request_hash:
                raise Conflict
            return _get(conn, owner, old["run_id"])
        used = conn.execute("""
            SELECT count(*) FILTER (WHERE status IN ('queued','running','cancel_requested')) AS active,
                   count(*) FILTER (WHERE created_at >= date_trunc('day', now() AT TIME ZONE 'UTC')
                                                AT TIME ZONE 'UTC') AS daily
            FROM research_workflow.runs WHERE owner_id=%s
        """, (owner,)).fetchone()
        if used["daily"] >= daily_limit or used["active"] >= concurrent_limit:
            raise QuotaExceeded
        conn.execute("SELECT pg_advisory_xact_lock(818193)")
        if conn.execute("SELECT count(*) AS count FROM research_workflow.queue").fetchone()["count"] >= max(
            1, settings.research_workflow_queue_limit
        ):
            raise QuotaExceeded
        run = uuid4()
        conn.execute("""
            INSERT INTO research_workflow.runs(run_id,owner_id,market,code,as_of,status,request_hash,idempotency_key,plan)
            VALUES(%s,%s,%s,%s,%s,'queued',%s,%s,%s)
        """, (run, owner, target.market, target.code, as_of, request_hash, key, Jsonb(plan)))
        conn.execute("INSERT INTO research_workflow.queue(run_id,owner_id,is_backtest) VALUES(%s,%s,%s)",
                     (run, owner, plan.get("kind") == "backtest"))
        emit(conn, owner, run, "queued")
        if frozen is not None:
            parent = plan.get("baseline_run_id")
            inherited = None
            if parent:
                inherited = archive_row(conn, owner, parent, lock=True)
                if inherited is None or inherited["digest"] != digest(frozen) or inherited["market"] != target.market:
                    raise Conflict
                check_archive(conn, inherited)
            save_snapshot(conn, owner, run, target.market, frozen, inherited)
        return _get(conn, owner, run)


def claim(is_backtest=None):
    with connection() as conn:
        row = conn.execute("""
            SELECT run_id,owner_id,generation FROM research_workflow.queue
            WHERE available_at<=now() AND (%s::boolean IS NULL OR is_backtest=%s)
            ORDER BY available_at,run_id FOR UPDATE SKIP LOCKED LIMIT 1
        """, (is_backtest, is_backtest)).fetchone()
        if row is None:
            return None
        owner, run = row["owner_id"], row["run_id"]
        set_owner(conn, owner)
        current = conn.execute("SELECT * FROM research_workflow.runs WHERE owner_id=%s AND run_id=%s FOR UPDATE",
                               (owner, run)).fetchone()
        if current["status"] == "cancel_requested" or row["generation"] >= MAX_CLAIMS:
            state = "cancelled" if current["status"] == "cancel_requested" else "failed"
            _finish(conn, owner, run, state, {"code": "worker_recovery_exhausted"} if state == "failed" else {})
            return None
        generation = conn.execute("""
            UPDATE research_workflow.queue SET generation=generation+1, available_at=now()+%s WHERE run_id=%s
            RETURNING generation
        """, (LEASE, run)).fetchone()["generation"]
        conn.execute("UPDATE research_workflow.runs SET status='running' WHERE owner_id=%s AND run_id=%s", (owner, run))
        emit(conn, owner, run, "running" if generation == 1 else "recovered")
        return {**current, "generation": generation}


@contextmanager
def leased(job):
    owner, run = job["owner_id"], job["run_id"]
    with connection() as conn:
        set_owner(conn, owner)
        valid = conn.execute("""
            UPDATE research_workflow.queue SET available_at=now()+%s
            WHERE run_id=%s AND owner_id=%s AND generation=%s AND available_at>now()
            RETURNING run_id
        """, (LEASE, run, owner, job["generation"])).fetchone()
        if not valid:
            raise LeaseLost
        row = conn.execute("SELECT status FROM research_workflow.runs WHERE owner_id=%s AND run_id=%s FOR UPDATE",
                           (owner, run)).fetchone()
        yield conn, owner, run, row["status"]


def renew(job):
    with leased(job) as (_, __, ___, status):
        return status != "cancel_requested"


def _finish(conn, owner, run, status, details):
    conn.execute("""
        UPDATE research_workflow.runs SET status=%s,finished_at=now() WHERE owner_id=%s AND run_id=%s
    """, (status, owner, run))
    conn.execute("DELETE FROM research_workflow.queue WHERE run_id=%s AND owner_id=%s", (run, owner))
    emit(conn, owner, run, status, details)


def cancel(owner, run):
    with connection() as conn:
        set_owner(conn, owner)
        # Worker and request take locks in the same order (queue, then run).
        conn.execute("SELECT run_id FROM research_workflow.queue WHERE owner_id=%s AND run_id=%s FOR UPDATE", (owner, run))
        row = conn.execute("SELECT status FROM research_workflow.runs WHERE owner_id=%s AND run_id=%s FOR UPDATE",
                           (owner, run)).fetchone()
        if not row:
            raise LookupError
        if row["status"] == "queued":
            _finish(conn, owner, run, "cancelled", {})
        elif row["status"] == "running":
            conn.execute("UPDATE research_workflow.runs SET status='cancel_requested' WHERE owner_id=%s AND run_id=%s", (owner, run))
            emit(conn, owner, run, "cancel_requested")
        return _get(conn, owner, run)


def archive_row(conn, owner, run, *, lock=False, verify=True):
    row = conn.execute("""SELECT s.*,r.market,r.created_at FROM research_workflow.snapshots s
        JOIN research_workflow.runs r USING(owner_id,run_id) WHERE owner_id=%s AND run_id=%s""" +
        (" FOR SHARE OF s" if lock else ""), (owner, run)).fetchone()
    if verify and row and digest(row["payload"]) != row["digest"]:
        raise Conflict
    return row


def archive_bounds(conn, row):
    origin = row["retained_from"]
    if origin is None:
        # Before retention was installed, a rerun did not persist its parent's retention clock.
        origin = conn.execute("""WITH RECURSIVE ancestry AS (
            SELECT run_id, created_at, plan FROM research_workflow.runs WHERE owner_id=%s AND run_id=%s
            UNION
            SELECT p.run_id,p.created_at,p.plan FROM research_workflow.runs p JOIN ancestry child
              ON p.run_id::text=child.plan->>'baseline_run_id' WHERE p.owner_id=%s
        ) SELECT min(created_at) AS created_at FROM ancestry""", (row["owner_id"], row["run_id"], row["owner_id"])).fetchone()["created_at"]
    requirements = policy.archive_requirements(row["payload"], row["market"])
    expires = origin + policy.lifetime(row["market"], requirements)
    return origin, min(row["retain_until"], expires) if row["retain_until"] else expires


def check_archive(conn, row):
    origin, expires = archive_bounds(conn, row)
    if expires <= datetime.now(UTC):
        raise policy.ArchiveExpired
    return origin, expires


def snapshot(owner, run):
    with connection() as conn:
        set_owner(conn, owner)
        row = archive_row(conn, owner, run)
        if row is None:
            return None
        check_archive(conn, row)
        return row["payload"]


def save_snapshot(conn, owner, run, market, payload, inherited=None):
    now = datetime.now(UTC)
    limit = policy.lifetime(market, policy.archive_requirements(payload, market))
    origin, expires = check_archive(conn, inherited) if inherited else (now, now + limit)
    conn.execute("""
         INSERT INTO research_workflow.snapshots(run_id,owner_id,snapshot_id,payload,digest,retained_from,retain_until)
         VALUES(%s,%s,%s,%s,%s,%s,%s)
     """, (run, owner, uuid4(), Jsonb(payload), digest(payload), origin, min(expires, origin + limit)))
    conn.execute("INSERT INTO research_workflow.archive_review(run_id,owner_id) VALUES(%s,%s)", (run, owner))
    emit(conn, owner, run, "snapshot_ready")


def freeze(job, payload):
    with leased(job) as (conn, owner, run, status):
        if status == "cancel_requested":
            return False
        save_snapshot(conn, owner, run, job["market"], payload)
        return True


def checkpoint(job, position, payload):
    with leased(job) as (conn, owner, run, status):
        if status == "cancel_requested":
            return False
        row = conn.execute("""
            INSERT INTO research_workflow.stages(run_id,owner_id,position,payload) VALUES(%s,%s,%s,%s)
            ON CONFLICT (run_id,position) DO NOTHING RETURNING position
        """, (run, owner, position, Jsonb(payload))).fetchone()
        if row:
            emit(conn, owner, run, "stage_validated", {"stage": STAGES[position], "status": payload["status"]})
        return True


def begin_model(job):
    with leased(job) as (conn, owner, run, status):
        if status == "cancel_requested":
            return False
        existing = conn.execute("""
            SELECT 1 FROM research_workflow.events WHERE owner_id=%s AND run_id=%s AND kind='model_started'
        """, (owner, run)).fetchone()
        if existing is not None:
            return False
        emit(conn, owner, run, "model_started")
        return True


def append_audit(conn, owner, run, operation, artifact_digest):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 818194))", (owner,))
    head = conn.execute("""SELECT sequence,digest FROM research_workflow.audit_entries
        WHERE owner_id=%s ORDER BY sequence DESC LIMIT 1""", (owner,)).fetchone()
    sequence = head["sequence"] + 1 if head else 1
    payload = {"operation": operation, "sequence": sequence, "record": str(run), "previous": head["digest"] if head else None,
               "artifact_sha256": artifact_digest, "at": datetime.now(UTC).isoformat()}
    entry_digest = digest(payload)
    conn.execute("INSERT INTO research_workflow.audit_entries VALUES (%s,%s,%s,%s)",
                 (owner, sequence, Jsonb(payload), entry_digest))
    return {"sequence": sequence, "sha256": entry_digest}


def audit_export(owner, run, artifact_digest):
    with connection() as conn:
        set_owner(conn, owner)
        row = conn.execute("SELECT run_id FROM research_workflow.runs WHERE owner_id=%s AND run_id=%s FOR KEY SHARE",
                           (owner, run)).fetchone()
        if not row:
            raise LookupError
        snapshot = archive_row(conn, owner, run)
        if snapshot is None:
            raise policy.ArchiveExpired
        check_archive(conn, snapshot)
        return append_audit(conn, owner, run, "export", artifact_digest)


def audit_head(owner):
    with connection() as conn:
        set_owner(conn, owner)
        row = conn.execute("""SELECT sequence,payload,digest FROM research_workflow.audit_entries
            WHERE owner_id=%s ORDER BY sequence DESC LIMIT 1""", (owner,)).fetchone()
        if row is None:
            return None
        if digest(row["payload"]) != row["digest"]:
            raise Conflict
        return {"sequence": row["sequence"], "sha256": row["digest"]}


def audit_chain(owner, after, limit):
    with connection() as conn:
        set_owner(conn, owner)
        return conn.execute("""SELECT sequence,payload,digest AS sha256 FROM research_workflow.audit_entries
            WHERE owner_id=%s AND sequence>%s ORDER BY sequence LIMIT %s""", (owner, after, limit)).fetchall()


def finish(job, status, *, report=None, code=None, final_stage=None):
    with leased(job) as (conn, owner, run, current):
        if current == "cancel_requested":
            status, report, code = "cancelled", None, None
        if report is not None:
            archive = archive_row(conn, owner, run)
            if archive is None:
                raise Conflict
            check_archive(conn, archive)
            if final_stage is not None:
                conn.execute("""
                    INSERT INTO research_workflow.stages(run_id,owner_id,position,payload) VALUES(%s,%s,%s,%s)
                """, (run, owner, len(STAGES)-1, Jsonb(final_stage)))
                emit(conn, owner, run, "stage_validated", {"stage": "report", "status": final_stage["status"]})
            report_digest = digest(report)
            conn.execute("INSERT INTO research_workflow.reports(run_id,owner_id,payload,digest) VALUES(%s,%s,%s,%s)",
                          (run, owner, Jsonb(report), report_digest))
            append_audit(conn, owner, run, "publish", report_digest)
        _finish(conn, owner, run, status, {"code": code} if code else {})


def _get(conn, owner, run):
    row = conn.execute("""
         SELECT r.*,CASE WHEN s.retain_until IS NULL OR s.retain_until>now() THEN s.snapshot_id END AS snapshot_id,
                (p.run_id IS NOT NULL AND (s.retain_until IS NULL OR s.retain_until>now())) AS report_available
        FROM research_workflow.runs r LEFT JOIN research_workflow.snapshots s USING(owner_id,run_id)
        LEFT JOIN research_workflow.reports p USING(owner_id,run_id) WHERE r.owner_id=%s AND r.run_id=%s
    """, (owner, run)).fetchone()
    if row is None:
        raise LookupError
    return row


def get(owner, run):
    with connection() as conn:
        set_owner(conn, owner)
        row = _get(conn, owner, run)
        try:
            snapshot = archive_row(conn, owner, run)
            if snapshot:
                check_archive(conn, snapshot)
            else:
                return {**row, "report_available": False, "snapshot_id": None, "stages": []}
        except (policy.InputRevoked, policy.ArchiveExpired, Conflict) as exc:
            return {**row, "report_available": False, "snapshot_id": None, "stages": [],
                    "archive_removed_reason": archive_reason(exc), "archive_removal_pending": True}
        stages = conn.execute("""
            SELECT payload FROM research_workflow.stages WHERE owner_id=%s AND run_id=%s ORDER BY position
        """, (owner, run)).fetchall()
        return {**row, "stages": [stage["payload"] for stage in stages]}


def listing(owner, market, code, before, limit, kind="company", *, status=None, start=None, end=None):
    with connection() as conn:
        set_owner(conn, owner)
        return conn.execute("""
             SELECT r.*,CASE WHEN s.retain_until IS NULL OR s.retain_until>now() THEN s.snapshot_id END AS snapshot_id,
                    (p.run_id IS NOT NULL AND (s.retain_until IS NULL OR s.retain_until>now())) AS report_available
            FROM research_workflow.runs r LEFT JOIN research_workflow.snapshots s USING(owner_id,run_id)
            LEFT JOIN research_workflow.reports p USING(owner_id,run_id)
            WHERE r.owner_id=%s AND (%s::text IS NULL OR r.market=%s AND r.code=%s)
                 AND (%s::text IS NULL OR COALESCE(r.plan->>'kind','company')=%s)
                 AND (%s::text IS NULL OR r.status=%s)
                 AND (%s::timestamptz IS NULL OR r.created_at >= %s)
                 AND (%s::timestamptz IS NULL OR r.created_at < %s)
                 AND (%s::timestamptz IS NULL OR (r.created_at,r.run_id) < (%s,%s))
             ORDER BY r.created_at DESC,r.run_id DESC LIMIT %s
         """, (owner, market, market, code, kind, kind, status, status, start, start, end, end, before[0], *before, limit)).fetchall()


def events(owner, run, after, limit):
    return progress(owner, run, after, limit)[1]


def progress(owner, run, after, limit):
    with connection() as conn:
        set_owner(conn, owner)
        state = conn.execute("""SELECT status,last_seq FROM research_workflow.runs WHERE owner_id=%s AND run_id=%s""",
                             (owner, run)).fetchone()
        if not state:
            raise LookupError
        rows = conn.execute("""
             SELECT seq,kind,details,at FROM research_workflow.events WHERE owner_id=%s AND run_id=%s AND seq>%s
             ORDER BY seq LIMIT %s
         """, (owner, run, after, limit)).fetchall()
        return state, rows


def report_snapshot(owner, run, *, kind=None):
    with connection() as conn:
        set_owner(conn, owner)
        row = conn.execute("""SELECT p.payload,p.digest FROM research_workflow.reports p
            JOIN research_workflow.runs r USING(owner_id,run_id)
            WHERE r.run_id=%s AND r.owner_id=%s AND (%s::text IS NULL OR COALESCE(r.plan->>'kind','company')=%s)""",
                           (run, owner, kind, kind)).fetchone()
        if not row:
            current = _get(conn, owner, run)
            if kind and current["plan"].get("kind", "company") != kind:
                raise LookupError
            if current["archive_removed_reason"] == "source_permission_changed":
                raise policy.InputRevoked
            if current["archive_removed_reason"] == "archive_integrity_failed":
                raise Conflict
            if current["archive_removed_reason"]:
                raise policy.ArchiveExpired
            raise LookupError
        if digest(row["payload"]) != row["digest"]:
            raise Conflict
        snapshot = archive_row(conn, owner, run)
        if snapshot is None:
            raise policy.ArchiveExpired
        check_archive(conn, snapshot)
        return row["payload"], snapshot["payload"]


def report(owner, run):
    return report_snapshot(owner, run)[0]


def schedule_existing_archives(owners):
    with connection() as conn:
        for owner in owners:
            set_owner(conn, owner)
            conn.execute("""INSERT INTO research_workflow.archive_review(run_id,owner_id)
                SELECT s.run_id,s.owner_id FROM research_workflow.snapshots s
                WHERE s.owner_id=%s AND s.retained_from IS NULL
                  AND NOT EXISTS (SELECT 1 FROM research_workflow.archive_review q WHERE q.run_id=s.run_id)
                ORDER BY s.run_id LIMIT 50 ON CONFLICT DO NOTHING""", (owner,))


def due_archives():
    with connection() as conn:
        return conn.execute("""WITH due AS (
            SELECT run_id FROM research_workflow.archive_review WHERE review_at<=now()
            ORDER BY review_at,run_id LIMIT 20 FOR UPDATE SKIP LOCKED
        ) UPDATE research_workflow.archive_review q SET review_at=now()+interval '5 minutes'
          FROM due WHERE q.run_id=due.run_id RETURNING q.run_id,q.owner_id""").fetchall()


def archive_reason(exc):
    return {policy.InputRevoked: "source_permission_changed", policy.ArchiveExpired: "retention_expired",
            Conflict: "archive_integrity_failed"}[type(exc)]


def review_archive(owner, run):
    with connection() as conn:
        set_owner(conn, owner)
        current = conn.execute("""SELECT status FROM research_workflow.runs WHERE owner_id=%s AND run_id=%s
            FOR UPDATE SKIP LOCKED""", (owner, run)).fetchone()
        if current is None or current["status"] not in TERMINAL:
            return
        row = archive_row(conn, owner, run, verify=False)
        if not row:
            conn.execute("DELETE FROM research_workflow.archive_review WHERE owner_id=%s AND run_id=%s", (owner, run))
            return
        now = datetime.now(UTC)
        try:
            if digest(row["payload"]) != row["digest"]:
                raise Conflict
            origin, expires = check_archive(conn, row)
        except (policy.InputRevoked, policy.ArchiveExpired, Conflict) as exc:
            reason = archive_reason(exc)
            # Preserve the run and minimal audit metadata, never the expired payload or its stage citations.
            for table in ("reports", "snapshots", "stages", "archive_review"):
                conn.execute(f"DELETE FROM research_workflow.{table} WHERE owner_id=%s AND run_id=%s", (owner, run))
            conn.execute("UPDATE research_workflow.runs SET archive_removed_reason=%s WHERE owner_id=%s AND run_id=%s",
                         (reason, owner, run))
            append_audit(conn, owner, run, reason, row["digest"])
            emit(conn, owner, run, "archive_removed", {"code": reason})
        else:
            conn.execute("UPDATE research_workflow.snapshots SET retained_from=%s,retain_until=%s WHERE owner_id=%s AND run_id=%s",
                         (origin, expires, owner, run))
            conn.execute("UPDATE research_workflow.archive_review SET review_at=%s WHERE owner_id=%s AND run_id=%s",
                         (min(expires, now + timedelta(minutes=15)), owner, run))


def purge_owner(owner):
    with connection() as conn:
        set_owner(conn, owner)
        conn.execute("DELETE FROM research_workflow.queue WHERE owner_id=%s", (owner,))
        conn.execute("DELETE FROM research_workflow.criteria WHERE owner_id=%s", (owner,))
        conn.execute("DELETE FROM research_workflow.runs WHERE owner_id=%s", (owner,))
        conn.execute("DELETE FROM research_workflow.portfolios WHERE owner_id=%s", (owner,))
        conn.execute("DELETE FROM research_workflow.document_index_requests WHERE owner_id=%s", (owner,))
        conn.execute("DELETE FROM research_workflow.library_versions WHERE owner_id=%s", (owner,))
        conn.execute("DELETE FROM research_workflow.industry_notes WHERE owner_id=%s", (owner,))
        conn.execute("DELETE FROM research_workflow.audit_entries WHERE owner_id=%s", (owner,))
