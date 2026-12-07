"""Authenticated durable research tasks and verified artifacts."""
import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta, timezone
import json
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import jwt
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse

from app.api.deps import SessionUser, access_user, get_current_user
from app.api.routes.auth import browser_write
from app.core.config import settings
from app.schemas.research_center import ResearchMarket
from app.schemas.research_workflow import (
    ArchiveQuery, ArchiveTags, BacktestDraftRequest, BacktestRunRequest, BacktestSpec, EventStudyRequest,
    ResearchModelRoute, ResearchSnapshot, RunRequest, RunView, Status,
)
from app.services import knowledge_store, research_center as center, research_center_finance as finance, research_center_store, workspace_quota
from app.services.llm_router import ProviderFailure
from app.services.research_workflow import archive, backtest, backtest_draft, events as event_study, evidence, narrative, policy, store

router = APIRouter(prefix="/api/v1/research-center/runs", tags=["research workflow"])
event_router = APIRouter(prefix="/api/v1/research-center/event-studies", tags=["research event studies"])
backtest_router = APIRouter(prefix="/api/v1/research-center/backtests", tags=["research backtests"])
User = Annotated[SessionUser, Depends(get_current_user)]
PRIVATE = {"Cache-Control": "private, no-store"}
KEY = Annotated[str, Header(alias="Idempotency-Key", min_length=12, max_length=100, pattern=r"^[A-Za-z0-9_-]+$")]
LIMIT = Annotated[int, Query(ge=1, le=100)]
STREAM_CLIENTS = asyncio.Semaphore(48)


def is_private_path(path):
    prefix, _, resource = path.removeprefix("/api/v1/research-center/").partition("/")
    if path.startswith("/api/v1/research-center/"):
        return prefix in {"runs", "event-studies", "backtests", "criteria", "inbox", "screen"} or (
            prefix == "industry-workflow" and resource.endswith("/notes"))
    if path.startswith("/api/library"):
        return True
    return path == "/api/v1/portfolios" or path.startswith("/api/v1/portfolios/")


def error(status, code):
    return HTTPException(status, {"code": code, "message_key": f"research_workflow.{code}"}, headers=PRIVATE)


def prevent_cache(response: Response):
    response.headers.update(PRIVATE)
    if not policy.enabled():
        raise error(404, "feature_disabled")


router.dependencies.append(Depends(prevent_cache))
event_router.dependencies.append(Depends(prevent_cache))
backtest_router.dependencies.append(Depends(prevent_cache))


@asynccontextmanager
async def result():
    try:
        yield
    except (store.Conflict, research_center_store.ExpiredSnapshot, jwt.ExpiredSignatureError) as exc:
        raise error(409, "research_version_conflict") from exc
    except evidence.InputRevoked as exc:
        raise error(403, "source_permission_changed") from exc
    except policy.ArchiveExpired as exc:
        raise error(410, "research_archive_expired") from exc
    except store.QuotaExceeded as exc:
        raise error(429, "research_quota_reached") from exc
    except (store.Unavailable, knowledge_store.KnowledgeUnavailable) as exc:
        raise error(503, "research_storage_unavailable") from exc
    except LookupError as exc:
        raise error(404, "research_record_not_found") from exc
    except (jwt.InvalidTokenError, ValueError, TypeError, KeyError) as exc:
        raise error(422, "invalid_research_request") from exc


def view(row):
    return RunView(run_id=row["run_id"], instrument={"market": row["market"], "code": row["code"]},
                   as_of=row["as_of"], status=row["status"], last_seq=row["last_seq"], created_at=row["created_at"],
                   finished_at=row["finished_at"], stages=row.get("stages", ()),
                   evidence_snapshot_id=row["snapshot_id"], report_available=row["report_available"],
                    parent_run_id=row["plan"].get("baseline_run_id"), archive_removed_reason=row["archive_removed_reason"],
                    archive_removal_pending=row.get("archive_removal_pending", False))


@event_router.post("", status_code=202, dependencies=browser_write)
async def start_event_study(body: EventStudyRequest, user: User, idempotency_key: KEY, response: Response):
    async with result():
        target = body.instrument
        if ("event_studies" not in finance.features() or target.market not in policy.markets()
                or not event_study.permitted(target.market)):
            raise error(403, "event_study_not_enabled")
        if ((body.event_type in {"repurchase", "unlock"} and target.market != "CN")
                or body.event_type == "unlock" and not event_study.unlock_enabled()):
            raise error(403, "event_type_not_available")
        if not await asyncio.to_thread(store.ready):
            raise store.Unavailable
        target = target.model_copy(update={"code": finance.code_for(target.market, target.code)})
        cutoff = finance.utcnow()
        today = cutoff.astimezone(ZoneInfo(finance.TZ[target.market])).date()
        start = body.start or today - timedelta(days=365)
        if not 0 <= (today - start).days <= 3 * 366:
            raise ValueError("invalid_event_window")
        fingerprint = store.digest({"kind": "event_study", **body.model_copy(update={"instrument": target}).model_dump(
            mode="json", exclude={"event_type"} if body.event_type == "earnings" else None)})
        quota = workspace_quota.quota_for(user.tier)
        plan = {"kind": "event_study", "start": start.isoformat(), "policy_revision": policy.REVISION,
                "event_type": body.event_type}
        row = await asyncio.to_thread(store.enqueue, user.id, idempotency_key, fingerprint, target, cutoff, plan,
                                      quota.deep_agent_daily, quota.concurrent_scans)
        response.headers["Location"] = f"{event_router.prefix}/{row['run_id']}"
        return view(row)


@event_router.get("/{run_id}")
async def event_result(run_id: UUID, user: User):
    async with result():
        return await artifact(user.id, run_id, "event_study")


async def artifact(owner, run_id, kind):
    row = await asyncio.to_thread(store.get, owner, run_id)
    if row["plan"].get("kind") != kind:
        raise LookupError
    report = await asyncio.to_thread(store.report, owner, run_id) if row["report_available"] else None
    if report and not set(report["sources"]) <= policy.retained_sources():
        raise evidence.InputRevoked
    return {"run": view(row), "result": report}


def backtest_plan(body):
    if "research_backtest" not in finance.features():
        raise error(404, "feature_disabled")
    target = body.instrument.model_copy(update={"code": finance.code_for(body.instrument.market, body.instrument.code)})
    if target.market not in policy.markets():
        raise error(403, "research_market_unavailable")
    return backtest.plan(body.model_copy(update={"instrument": target}))


@backtest_router.post("/plan", dependencies=browser_write)
async def plan_backtest(body: BacktestSpec, user: User):
    async with result():
        return await asyncio.to_thread(backtest_plan, body)


async def draft_route(user):
    if not {"research_backtest", "research_backtest_model"} <= finance.features():
        raise error(404, "feature_disabled")
    selected, runtime = await asyncio.to_thread(narrative.route, user.id)
    if not selected or not runtime:
        raise error(403, "research_model_unavailable")
    return ResearchModelRoute.model_validate(selected), runtime


@backtest_router.get("/draft-route")
async def backtest_draft_route(user: User):
    async with result():
        route, _ = await draft_route(user)
        return route


@backtest_router.post("/draft", dependencies=browser_write)
async def draft_backtest(body: BacktestDraftRequest, user: User, request: Request):
    async with result():
        target = body.instrument.model_copy(update={"code": finance.code_for(body.instrument.market, body.instrument.code)})
        if target.market not in policy.markets() or not backtest.permitted(target.market):
            raise error(403, "research_market_unavailable")
        route, runtime = await draft_route(user)
        if route != body.route:
            raise store.Conflict
        unsupported = backtest_draft.explicit_unsupported(body.instructions)
        if unsupported:
            return {"state": "unsupported", "issues": unsupported}
        lease = await asyncio.to_thread(workspace_quota.acquire_scan, user.id, user.tier)
        try:
            await asyncio.to_thread(workspace_quota.use_deep_agent, user)
            try:
                draft = await backtest_draft.interpret(runtime, target, body.instructions, route.model)
            except (ProviderFailure, TimeoutError, ValueError) as exc:
                raise error(503, "backtest_model_draft_unavailable") from exc
            current = await asyncio.to_thread(access_user, request)
            if not current or (current.id, current.session_id) != (user.id, user.session_id):
                raise error(401, "session_not_active")
            proposed = backtest_draft.review(target, draft)
            if not isinstance(proposed, BacktestSpec):
                return proposed
            return {"state": "review", "plan": await asyncio.to_thread(backtest_plan, proposed)}
        finally:
            await asyncio.to_thread(workspace_quota.release_scan, lease)


@backtest_router.post("/runs", status_code=202, dependencies=browser_write)
async def start_backtest(body: BacktestRunRequest, user: User, idempotency_key: KEY, response: Response):
    async with result():
        prepared = await asyncio.to_thread(backtest_plan, body.spec)
        if prepared["digest"] != body.plan_digest:
            raise store.Conflict
        if not await asyncio.to_thread(store.ready):
            raise store.Unavailable
        spec = BacktestSpec.model_validate(prepared["spec"])
        quota = workspace_quota.quota_for(user.tier)
        plan = {"kind": "backtest", "policy_revision": policy.REVISION, "spec": prepared["spec"]}
        row = await asyncio.to_thread(store.enqueue, user.id, idempotency_key, store.digest(plan), spec.instrument,
                                      finance.utcnow(), plan, quota.deep_agent_daily, quota.concurrent_scans)
        response.headers["Location"] = f"{backtest_router.prefix}/runs/{row['run_id']}"
        return view(row)


@backtest_router.get("/runs/{run_id}")
async def backtest_result(run_id: UUID, user: User):
    async with result():
        return await artifact(user.id, run_id, "backtest")


@router.post("", status_code=202, dependencies=browser_write)
async def start(body: RunRequest, user: User, idempotency_key: KEY, response: Response):
    async with result():
        if body.instrument.market not in policy.markets():
            raise error(403, "research_market_unavailable")
        if not await asyncio.to_thread(store.ready):
            raise store.Unavailable
        target = body.instrument.model_copy(update={"code": finance.code_for(body.instrument.market, body.instrument.code)})
        fingerprint = store.digest(body.model_copy(update={"instrument": target}).model_dump(
            mode="json", exclude={"include_debate"} if not body.include_debate else None))
        row = await asyncio.to_thread(store.attempt, user.id, idempotency_key, fingerprint)
        if row is None:
            cutoff = body.as_of or finance.utcnow()
            frozen, parent = None, None
            if body.baseline_run_id:
                if body.as_of or body.snapshot_id:
                    raise store.Conflict
                _, baseline = await published(user.id, body.baseline_run_id)
                if baseline.instrument != target or baseline.policy_revision != policy.REVISION:
                    raise store.Conflict
                frozen = baseline.model_dump(mode="json")
                cutoff, parent = baseline.as_of, str(body.baseline_run_id)
            if body.snapshot_id:
                old = await center.f10_snapshot(target.market, target.code, body.snapshot_id)
                source_cutoff = datetime.fromisoformat(old["as_of"])
                if body.as_of and cutoff != source_cutoff:
                    raise store.Conflict
                cutoff = source_cutoff
            if cutoff > finance.utcnow() or cutoff.year < 2000:
                raise ValueError("as_of_out_of_range")
            plan = {"policy_revision": policy.REVISION, "sources": sorted(policy.retained_sources(target.market)),
                    "snapshot_id": body.snapshot_id, "baseline_run_id": parent}
            if body.include_debate and "workflow_debate" not in finance.features():
                raise error(403, "research_debate_unavailable")
            if body.include_model_analysis or body.include_debate:
                approved = policy.model_sources()
                if "workflow_model" not in finance.features() or not approved:
                    raise error(403, "research_model_unavailable")
                selected, _ = await asyncio.to_thread(narrative.route, user.id)
                if selected is None:
                    raise error(403, "research_model_unavailable")
                version = narrative.DEBATE_VERSION if body.include_debate else narrative.VERSION
                plan["analysis"] = {"version": version, "route": selected, "locale": body.locale,
                                    "allowed_sources": sorted(approved)}
            quota = workspace_quota.quota_for(user.tier)
            row = await asyncio.to_thread(store.enqueue, user.id, idempotency_key, fingerprint, target, cutoff, plan,
                                          quota.deep_agent_daily, quota.concurrent_scans, frozen=frozen)
        response.headers["Location"] = f"{router.prefix}/{row['run_id']}"
        return view(row)


def cursor_for(row, user, filters):
    return jwt.encode({"sub": user.id, "purpose": "research_runs", "filters": filters,
                       "stamp": row["created_at"].isoformat(), "run": str(row["run_id"]),
                       "exp": datetime.now(timezone.utc) + timedelta(minutes=30)}, settings.jwt_secret, algorithm="HS256")


@router.get("")
async def list_runs(user: User, market: ResearchMarket | None = None, code: Annotated[str | None, Query(max_length=20)] = None,
                     cursor: Annotated[str | None, Query(max_length=1000)] = None, limit: LIMIT = 20,
                     kind: Literal["company", "event_study", "backtest", "all"] = "company",
                     status: Status | None = None, created_from: date | None = None, created_until: date | None = None):
    async with result():
        if (market is None) != (code is None):
            raise ValueError
        if market:
            code = finance.code_for(market, code)
        if created_from and created_until and created_from >= created_until:
            raise ValueError("invalid_archive_dates")
        start = datetime.combine(created_from, time.min, timezone.utc) if created_from else None
        end = datetime.combine(created_until, time.min, timezone.utc) if created_until else None
        filters = [market, code, kind, status, start.isoformat() if start else None, end.isoformat() if end else None, limit]
        before = (None, None)
        if cursor:
            page = jwt.decode(cursor, settings.jwt_secret, algorithms=["HS256"], options={"require": ["exp", "sub"]})
            if (page.get("sub"), page.get("purpose"), page.get("filters")) != (
                user.id, "research_runs", filters
            ):
                raise ValueError
            before = (datetime.fromisoformat(page["stamp"]), UUID(page["run"]))
        rows = await asyncio.to_thread(store.listing, user.id, market, code, before, limit + 1,
                                       None if kind == "all" else kind, status=status, start=start, end=end)
        return {"items": [view(row) for row in rows[:limit]],
                 "cursor": cursor_for(rows[limit-1], user, filters) if len(rows) > limit else None}


@router.get("/audit-chain")
async def audit_chain(user: User, after_seq: Annotated[int, Query(ge=0, le=2**63-1)] = 0, limit: LIMIT = 50):
    async with result():
        rows = await asyncio.to_thread(store.audit_chain, user.id, after_seq, limit + 1)
        return {"method": "canonical-json-sha256-v1", "entries": rows[:limit],
                "next_after": rows[limit-1]["sequence"] if len(rows) > limit else None}


@router.post("/archive", dependencies=browser_write)
async def search_archive(body: ArchiveQuery, user: User):
    async with result():
        if body.start and body.end and body.start >= body.end:
            raise ValueError("invalid_archive_dates")
        if target := body.instrument:
            body = body.model_copy(update={"instrument": target.model_copy(
                update={"code": finance.code_for(target.market, target.code)})})
        kinds = sorted(archive.visible_kinds() & {body.kind} if body.kind else archive.visible_kinds())
        fingerprint = store.digest([body.model_dump(mode="json", exclude={"cursor"}), kinds])
        before = (None, None, None)
        if body.cursor:
            page = jwt.decode(body.cursor, settings.jwt_secret, algorithms=["HS256"], options={"require": ["exp", "sub"]})
            if (page.get("sub"), page.get("purpose"), page.get("filters")) != (user.id, "research_archive_v1", fingerprint):
                raise store.Conflict
            before = (datetime.fromisoformat(page["stamp"]), UUID(page["record"]), page["kind"])
        rows = await asyncio.to_thread(archive.search, user.id, body, before, kinds)
        cursor = None
        if len(rows) > body.limit:
            last = rows[body.limit-1]
            cursor = jwt.encode({"sub": user.id, "purpose": "research_archive_v1", "filters": fingerprint,
                                 "stamp": last["created_at"].isoformat(), "record": str(last["record_id"]), "kind": last["kind"],
                                 "exp": datetime.now(timezone.utc) + timedelta(minutes=30)}, settings.jwt_secret, algorithm="HS256")
        return {"items": rows[:body.limit], "cursor": cursor}


@router.put("/archive/tags", dependencies=browser_write)
async def archive_tags(body: ArchiveTags, user: User):
    async with result():
        return await asyncio.to_thread(archive.set_tags, user.id, body)


@router.get("/{run_id}")
async def read_run(run_id: UUID, user: User):
    async with result():
        return view(await asyncio.to_thread(store.get, user.id, run_id))


@router.post("/{run_id}/cancel", dependencies=browser_write)
async def cancel(run_id: UUID, user: User):
    async with result():
        return view(await asyncio.to_thread(store.cancel, user.id, run_id))


@router.get("/{run_id}/events")
async def read_events(run_id: UUID, user: User, request: Request,
                      after_seq: Annotated[int, Query(ge=0, le=2**63-1)] = 0, limit: LIMIT = 50,
                      last_event_id: Annotated[int | None, Header(alias="Last-Event-ID", ge=0, le=2**63-1)] = None):
    if "text/event-stream" not in request.headers.get("accept", "").lower():
        async with result():
            return {"items": await asyncio.to_thread(store.events, user.id, run_id, after_seq, limit)}

    if STREAM_CLIENTS.locked():
        raise error(429, "research_event_stream_busy")
    cursor = max(after_seq, last_event_id or 0)
    async with result():
        initial = await asyncio.to_thread(store.progress, user.id, run_id, cursor, limit)
        if cursor > initial[0]["last_seq"]:
            raise error(409, "research_event_cursor_invalid")

    async def updates():
        if STREAM_CLIENTS.locked():
            return
        async with STREAM_CLIENTS:
            deadline = monotonic() + 30
            heartbeat = monotonic()
            current = cursor
            state, batch = initial
            while policy.enabled() and monotonic() < deadline:
                if await request.is_disconnected():
                    return
                resolved = await asyncio.to_thread(access_user, request)
                if not resolved or (resolved.id, resolved.session_id) != (user.id, user.session_id):
                    return
                for item in batch:
                    current = item["seq"]
                    yield f"id: {current}\ndata: {json.dumps(jsonable_encoder(item), ensure_ascii=True, separators=(',', ':'))}\n\n"
                if state["status"] in store.TERMINAL and current >= state["last_seq"]:
                    return
                if not batch:
                    if monotonic() - heartbeat >= 8:
                        yield ": keepalive\n\n"
                        heartbeat = monotonic()
                    await asyncio.sleep(1)
                try:
                    state, batch = await asyncio.to_thread(store.progress, user.id, run_id, current, limit)
                except (LookupError, store.Unavailable):
                    return

    return StreamingResponse(updates(), media_type="text/event-stream", headers={**PRIVATE, "X-Accel-Buffering": "no"})


async def published(owner, run_id):
    report, raw = await asyncio.to_thread(store.report_snapshot, owner, run_id, kind="company")
    snapshot = ResearchSnapshot.model_validate(raw)
    evidence.qualified(snapshot)
    values = evidence.verify(snapshot)
    if any(not set(section["references"]) <= values.keys() for section in report["sections"]):
        raise store.Conflict
    if "highlights" in report and report["highlights"] != evidence.highlights(snapshot, evidence.sections(snapshot)):
        raise store.Conflict
    if report.get("analysis") and any(not set(claim["references"]) <= values.keys() for claim in report["analysis"]["claims"]):
        raise store.Conflict
    return report, snapshot


@router.get("/{run_id}/report")
async def read_report(run_id: UUID, user: User):
    async with result():
        report, snapshot = await published(user.id, run_id)
        return report if visible_analysis(report, snapshot) else {**report, "analysis": None}


def visible_analysis(report, snapshot):
    analysis = report.get("analysis")
    if not analysis or "workflow_model" not in finance.features():
        return None
    if analysis["method"] == narrative.DEBATE_VERSION and "workflow_debate" not in finance.features():
        return None
    sources = set(analysis.get("sources", snapshot.sources))
    allowed = narrative.scoped_values(snapshot, sources, approved_datasets=True)
    ids = analysis.get("input_ids")
    if ids is not None:
        if not set(ids) <= allowed.keys():
            return None
    elif not sources <= policy.model_sources() or (
        policy.source_rules(settings.research_workflow_source_rules) is not None and
        not set(narrative.scoped_values(snapshot, sources)) <= allowed.keys()
    ):
        return None
    return analysis


@router.get("/{run_id}/audit")
async def audit(run_id: UUID, user: User):
    async with result():
        report, snapshot = await published(user.id, run_id)
        return {"method": "canonical-json-sha256-v1", "run_id": run_id, "policy_revision": snapshot.policy_revision,
                "evidence_sha256": store.digest(snapshot.model_dump(mode="json")), "report_sha256": store.digest(report),
                "owner_audit_head": await asyncio.to_thread(store.audit_head, user.id)}


@router.post("/{run_id}/share-card", dependencies=browser_write)
async def share_card(run_id: UUID, user: User):
    async with result():
        if "workflow_export" not in finance.features() or not policy.export_sources():
            raise error(403, "research_export_not_enabled")
        _, snapshot = await published(user.id, run_id)
        facts = [item.model_dump(mode="json", include={
            "metric_id", "value", "unit", "currency", "period_start", "period_end", "valuation_date",
            "available_at", "standard", "source_id", "source_ref",
        }) for item in snapshot.evidence if item.metric_id != "consensus_eps_contribution" and
            item.source_id in policy.export_sources(snapshot.instrument.market, policy.evidence_dataset(item.metric_id))]
        if not facts:
            raise error(403, "research_export_has_no_approved_facts")
        payload = {"method": "approved_raw_facts_share_card_v1", "instrument": snapshot.instrument.model_dump(mode="json"),
                   "as_of": snapshot.as_of.isoformat(), "policy_revision": snapshot.policy_revision,
                   "facts": facts, "gaps": [gap.model_dump(mode="json") for gap in snapshot.gaps]}
        return {"card": payload, "audit": await asyncio.to_thread(store.audit_export, user.id, run_id, store.digest(payload))}


@router.get("/{run_id}/evidence")
async def read_evidence(run_id: UUID, user: User, offset: Annotated[int, Query(ge=0, le=5000)] = 0, limit: LIMIT = 100,
                        proof: Annotated[str | None, Query(pattern=r"^e:[0-9a-f]{32}$")] = None):
    async with result():
        _, snapshot = await published(user.id, run_id)
        values = snapshot.evidence if proof is None else [item for item in snapshot.evidence if item.evidence_id == proof]
        return {"items": values[offset:offset+limit], "total": len(values), "raw_retention": "link_only"}


@router.get("/{run_id}/calculations")
async def read_calculations(run_id: UUID, user: User, offset: Annotated[int, Query(ge=0, le=5000)] = 0, limit: LIMIT = 100,
                            proof: Annotated[str | None, Query(pattern=r"^c:[0-9a-f]{32}$")] = None):
    async with result():
        _, snapshot = await published(user.id, run_id)
        values = snapshot.calculations if proof is None else [item for item in snapshot.calculations if item.calculation_id == proof]
        return {"items": values[offset:offset+limit], "total": len(values)}


def align(snapshot):
    origins = {row.evidence_id: (row.source_id,) for row in snapshot.evidence}
    for row in snapshot.calculations:
        origins[row.calculation_id] = tuple(sorted({source for key in row.input_ids for source in origins[key]}))
    output = {}
    for row in [*snapshot.evidence, *snapshot.calculations]:
        if row.metric_id == "consensus_eps_contribution":
            continue
        reference = getattr(row, "evidence_id", getattr(row, "calculation_id", None))
        key = (row.metric_id, row.unit, row.currency or "", row.period_start or "", row.period_end or "",
               row.valuation_date or "", origins[reference], getattr(row, "formula", ""), getattr(row, "standard", "") or "")
        reading = {"metric_id": row.metric_id, "value": str(row.value), "unit": row.unit, "currency": row.currency,
                   "period_end": row.period_end, "valuation_date": row.valuation_date,
                   "reference": reference}
        if key in output and (output[key] is None or output[key]["value"] != reading["value"]):
            output[key] = None
        else:
            output[key] = reading
    return output


@router.get("/{run_id}/compare")
async def compare(run_id: UUID, base_run_id: UUID, user: User):
    async with result():
        (new_report, new), (old_report, old) = await asyncio.gather(published(user.id, run_id), published(user.id, base_run_id))
        if new.instrument != old.instrument or run_id == base_run_id:
            raise store.Conflict
        before, after = align(old), align(new)
        rows = []
        for key in sorted(before.keys() | after.keys(), key=str):
            left, right = before.get(key), after.get(key)
            if not left and not right:
                continue
            state = ("not_comparable" if (left is None and key in before) or (right is None and key in after)
                     else "added" if left is None else "removed" if right is None
                     else "unchanged" if finance.num(left["value"]) == finance.num(right["value"]) else "changed")
            if state != "unchanged":
                rows.append({"state": state, "before": left, "after": right})
        same_inputs = store.digest(old.model_dump(mode="json")) == store.digest(new.model_dump(mode="json"))
        previous, current = visible_analysis(old_report, old), visible_analysis(new_report, new)
        return {"items": rows, "base_as_of": old.as_of, "as_of": new.as_of, "same_inputs": same_inputs,
                 "model": (current or {}).get("model"),
                 "base_model": (previous or {}).get("model"),
                 "model_comparison": narrative.compare_quality(previous, current, same_snapshot=same_inputs),
                "sections": [{"stage": current["stage"], "before": previous["status"], "after": current["status"]}
                             for previous, current in zip(old_report["sections"], new_report["sections"], strict=True)]}
