"""Run research jobs outside the web process."""
import asyncio
from contextlib import suppress
from datetime import date
import logging
from time import monotonic

import httpx

from app.core.database import get_db
from app.schemas.research_center import Target
from app.schemas.research_workflow import BacktestSpec, ResearchSnapshot
from app.services import market_gateway, research_center_finance as finance, research_center_store
from app.services.research_workflow import backtest, criteria, delivery, documents, events, evidence, narrative, policy, store

logger = logging.getLogger(__name__)


def active_account(owner):
    with get_db() as conn:
        return conn.execute("SELECT 1 FROM users WHERE id=? AND status='active' AND deleted_at IS NULL", (owner,)).fetchone() is not None


def deleted_accounts():
    with get_db() as conn:
        return [row["owner_id"] for row in conn.execute("SELECT owner_id FROM research_owner_purges ORDER BY requested_at LIMIT 10")]


def acknowledge_purge(owner):
    with get_db() as conn:
        conn.execute("DELETE FROM research_owner_purges WHERE owner_id=?", (owner,))


def archive_owners(after):
    with get_db() as conn:
        return [row["id"] for row in conn.execute("SELECT id FROM users WHERE id>? ORDER BY id LIMIT 20", (after,))]


async def pulse(job, operation):
    while True:
        await asyncio.sleep(12)
        if not await asyncio.to_thread(store.renew, job) or not await asyncio.to_thread(active_account, job["owner_id"]):
            operation.cancel()
            return


async def execute(job):
    if not await asyncio.to_thread(active_account, job["owner_id"]):
        await asyncio.to_thread(store.finish, job, "cancelled", code="account_inactive")
        return
    plan = job["plan"]
    if job["market"] not in policy.markets() or plan["policy_revision"] != policy.REVISION:
        raise evidence.InputRevoked
    if plan.get("kind") == "backtest":
        spec = BacktestSpec.model_validate(plan["spec"])
        inputs = await asyncio.to_thread(store.snapshot, job["owner_id"], job["run_id"])
        if inputs is None:
            inputs = await backtest.collect(spec, job["as_of"])
            if not await asyncio.to_thread(store.freeze, job, inputs):
                await asyncio.to_thread(store.finish, job, "cancelled")
                return
        report = await asyncio.to_thread(backtest.run, spec, job["as_of"], inputs)
        if not await asyncio.to_thread(active_account, job["owner_id"]):
            await asyncio.to_thread(store.finish, job, "cancelled", code="account_inactive")
            return
        await asyncio.to_thread(store.finish, job, "complete", report=report)
        return
    if plan.get("kind") == "event_study":
        start = date.fromisoformat(plan["start"])
        inputs = await asyncio.to_thread(store.snapshot, job["owner_id"], job["run_id"])
        if inputs is None:
            inputs = await events.collect(job["market"], job["code"], start, job["as_of"], plan.get("event_type", "earnings"))
            if not await asyncio.to_thread(store.freeze, job, inputs):
                await asyncio.to_thread(store.finish, job, "cancelled")
                return
        report = await asyncio.to_thread(events.run, job["market"], start, job["as_of"], inputs)
        if not await asyncio.to_thread(active_account, job["owner_id"]):
            await asyncio.to_thread(store.finish, job, "cancelled", code="account_inactive")
            return
        complete = report["filing_coverage"]["state"] == "ready" and all(
            window["count"] >= report["minimum_sample"] for window in report["windows"])
        await asyncio.to_thread(store.finish, job, "complete" if complete else "incomplete", report=report)
        return
    persisted = await asyncio.to_thread(store.snapshot, job["owner_id"], job["run_id"])
    if persisted is None:
        target = Target(market=job["market"], code=job["code"])
        snapshot = await evidence.collect(target, job["as_of"], set(plan["sources"]), plan.get("snapshot_id"))
        if not await asyncio.to_thread(store.freeze, job, snapshot.model_dump(mode="json")):
            await asyncio.to_thread(store.finish, job, "cancelled")
            return
    else:
        snapshot = ResearchSnapshot.model_validate(persisted)
    evidence.qualified(snapshot)
    stages = evidence.sections(snapshot)
    for position, stage in enumerate(stages[:-1]):
        if not await asyncio.to_thread(store.checkpoint, job, position, stage.model_dump(mode="json")):
            await asyncio.to_thread(store.finish, job, "cancelled")
            return
    analysis = None
    if plan.get("analysis") and snapshot.evidence:
        analysis, gap = await narrative.run(job, snapshot)
        if gap:
            stages[-1] = stages[-1].model_copy(update={"status": "incomplete", "gaps": [*stages[-1].gaps, gap]})
    if not await asyncio.to_thread(active_account, job["owner_id"]):
        await asyncio.to_thread(store.finish, job, "cancelled", code="account_inactive")
        return
    evidence.qualified(snapshot)
    report = {"method": "deterministic_research_v1", "instrument": snapshot.instrument.model_dump(),
              "name": snapshot.name, "as_of": snapshot.as_of.isoformat(), "policy_revision": snapshot.policy_revision,
              "sections": [stage.model_dump(mode="json") for stage in stages], "analysis": analysis,
              "highlights": evidence.highlights(snapshot, stages)}
    if not (snapshot.evidence or snapshot.calculations):
        await asyncio.to_thread(store.finish, job, "failed", code="no_qualified_evidence")
        return
    await asyncio.to_thread(store.finish, job, "incomplete" if any(stage.gaps for stage in stages) else "complete",
                            report=report, final_stage=stages[-1].model_dump(mode="json"))


async def run_job(job):
    operation = asyncio.create_task(execute(job))
    heartbeat = asyncio.create_task(pulse(job, operation))
    try:
        done, _ = await asyncio.wait((operation, heartbeat), timeout=90, return_when=asyncio.FIRST_COMPLETED)
        if heartbeat in done:
            heartbeat.result()
        if operation in done and not operation.cancelled():
            operation.result()
        elif not done:
            await asyncio.to_thread(store.finish, job, "failed", code="run_timed_out")
        else:
            await asyncio.to_thread(store.finish, job, "cancelled")
    except (store.LeaseLost, store.Unavailable):
        # A new lease can resume safely from the last committed checkpoint.
        return
    except Exception as exc:
        if isinstance(exc, research_center_store.ExpiredSnapshot):
            reason = "source_snapshot_expired"
        elif isinstance(exc, policy.ArchiveExpired):
            reason = "retention_expired"
        elif isinstance(exc, evidence.InputRevoked):
            reason = "source_permission_changed"
        elif isinstance(exc, research_center_store.NoDataset):
            reason = "instrument_not_found"
        elif isinstance(exc, (market_gateway.MarketUnavailable, httpx.HTTPError, TimeoutError)):
            reason = "source_unavailable"
        else:
            reason = "validation_failed"
        logger.warning("Research run %s: %s (%s)", job["run_id"], reason, type(exc).__name__)
        with suppress(store.LeaseLost, store.Unavailable):
            await asyncio.to_thread(store.finish, job, "failed", code=reason)
    finally:
        operation.cancel()
        heartbeat.cancel()
        await asyncio.gather(operation, heartbeat, return_exceptions=True)


async def work_loop(is_backtest):
    while True:
        try:
            job = await asyncio.to_thread(store.claim, is_backtest)
            if job is not None:
                await run_job(job)
                continue
        except store.Unavailable:
            logger.warning("Research dispatch is temporarily unavailable")
        await asyncio.sleep(1)


async def maintenance():
    next_inbox = 0.0
    next_purge = 0.0
    next_delivery = 0.0
    next_archive_scan = 0.0
    archive_cursor = ""
    while True:
        try:
            if monotonic() >= next_purge:
                next_purge = monotonic() + 30
                for owner in await asyncio.to_thread(deleted_accounts):
                    await asyncio.to_thread(store.purge_owner, owner)
                    await asyncio.to_thread(acknowledge_purge, owner)
                for item in await asyncio.to_thread(store.due_archives):
                    await asyncio.to_thread(store.review_archive, item["owner_id"], item["run_id"])
            if monotonic() >= next_archive_scan:
                owners = await asyncio.to_thread(archive_owners, archive_cursor)
                if owners:
                    await asyncio.to_thread(store.schedule_existing_archives, owners)
                    archive_cursor = owners[-1]
                else:
                    archive_cursor = ""
                next_archive_scan = monotonic() + (15 if owners else 3600)
            if monotonic() >= next_inbox and "research_criteria" in finance.features():
                next_inbox = monotonic() + 15
                for notice in await asyncio.to_thread(criteria.due):
                    active = await asyncio.to_thread(active_account, notice["owner_id"])
                    await asyncio.to_thread(criteria.make_notice, notice, active)
            if monotonic() >= next_delivery and delivery.enabled():
                next_delivery = monotonic() + 10
                await delivery.dispatch(active_account)
        except store.Unavailable:
            logger.warning("Research maintenance is temporarily unavailable")
        await asyncio.sleep(1)


async def serve():
    async with store.lifespan():
        if not policy.enabled() or not await asyncio.to_thread(store.ready):
            raise SystemExit("Research workflow is disabled or the isolated PostgreSQL runtime role is not ready.")
        async with asyncio.TaskGroup() as group:
            group.create_task(work_loop(False))
            group.create_task(work_loop(True))
            group.create_task(maintenance())
            if "research_library" in finance.features():
                group.create_task(documents.work_index(active_account))
