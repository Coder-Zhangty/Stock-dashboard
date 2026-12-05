from contextlib import contextmanager
import asyncio
from decimal import Decimal
from hashlib import sha256
from hmac import compare_digest
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from pydantic import Field

from app.api.deps import SessionUser, get_current_user
from app.api.routes.drawings import require_workspace_header
from app.core.config import settings
from app.core.database import get_db
from app.core.security import verify_password
from app.schemas.autopilot import (
    Account, CONSENT, CONSENT_TEXT, DraftEdit, DraftInput, MetaAgentAutopilotResponse, PlanRequest, PolicyWrite, StagedDraftOrder,
)
from app.schemas.cloud_workspace import Contract
from app.schemas.autopilot_daemon import BiasAction, BrokerFill, GuardianAction, PlaybookRule, PlaybookTag, Release
from app.services import auth_identity, auth_passkeys, autopilot_planner, autopilot_risk, autopilot_rules, autopilot_workspace
from app.services import (
    autopilot_daemon, autopilot_events, autopilot_guardian, autopilot_intelligence, autopilot_lifecycle, broker_adapters,
    personal_playbook, trading_risk,
)

router = APIRouter(prefix="/api/v1/autopilot", tags=["autopilot"])
User = Annotated[SessionUser, Depends(get_current_user)]
Write = [Depends(require_workspace_header)]
DraftID = Annotated[str, Path(pattern=r"^drf_[0-9a-f]{32}$")]
PlanID = Annotated[str, Path(pattern=r"^plan_[0-9a-f]{32}$")]
COUNTER = "autopilot_step_up"


def enabled(response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not settings.autopilot_enabled:
        raise HTTPException(404, "autopilot_disabled")


private = [Depends(enabled)]


@contextmanager
def errors():
    try:
        yield
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (RuntimeError, TimeoutError) as exc:
        raise HTTPException(503, "Autopilot data or risk service is unavailable") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/capabilities")
def capabilities(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"enabled": settings.autopilot_enabled, "live_execution": False, "risk_disclosure": CONSENT,
            "risk_disclosure_text": CONSENT_TEXT,
            "passkey_available": auth_passkeys.origin() is not None, "daemon_available": bool(settings.autopilot_events_redis_url),
            "playbook_available": personal_playbook.available()}


@router.get("/policies/{account}", dependencies=private)
async def get_policy(account: Account, user: User):
    with errors():
        return await autopilot_risk.policy(user.id, account)


@router.put("/policies/{account}", dependencies=private + Write)
async def set_policy(account: Account, body: PolicyWrite, user: User):
    if body.autonomy_level == "L3":
        raise HTTPException(403, "L3 requires a password, passkey and signed risk disclosure")
    return await save_policy(account, body, user)


async def save_policy(account, body, user, digest=None):
    with errors():
        data = body.model_dump(mode="json")
        if digest:
            data.update(consent_digest=digest, consent_session=user.session_id)
        result = await autopilot_risk.call("PUT", f"/policies/{user.id}/{account}", data)
        autopilot_daemon.invalidate(user.id)
        if account in {"GLOBAL", "PAPER"}:
            if body.autonomy_level != "L3":
                await asyncio.to_thread(autopilot_rules.disarm, user.id)
            paper_policy = result if account == "PAPER" else await autopilot_risk.policy(user.id, "PAPER")
            await asyncio.to_thread(autopilot_risk.set_paper_limit, user.id,
                                    float(paper_policy["effective"]["daily_max_drawdown_pct"]))
        return result


class HighRiskIntent(Contract):
    policy: PolicyWrite
    accepted: Literal[True]


@router.post("/policies/{account}/confirm-risk", dependencies=private + Write)
async def confirm_high_risk(account: Account, body: HighRiskIntent, user: User):
    if body.policy.autonomy_level == "L3" or body.policy.max_risk_per_trade_pct <= Decimal(".03"):
        raise HTTPException(422, "Use this confirmation only for policies above 3% outside L3")
    digest = sha256(f"settings-risk-v1:{account}:{body.policy.model_dump_json()}".encode()).hexdigest()
    return await save_policy(account, body.policy, user, digest)


class L3Intent(Contract):
    policy: PolicyWrite
    disclosure: str = Field(max_length=100)
    accepted: bool


class L3Start(L3Intent):
    password: str = Field(min_length=1, max_length=256)


class L3Finish(L3Intent):
    challenge: str = Field(min_length=40, max_length=80)
    binding: str = Field(min_length=40, max_length=80)
    credential: dict = Field(max_length=12)


def consent(account, body):
    if not body.accepted or body.disclosure != CONSENT or body.policy.autonomy_level != "L3":
        raise HTTPException(422, "The current L3 risk disclosure must be explicitly accepted")
    return sha256(f"{CONSENT}:{CONSENT_TEXT}:{account}:{body.policy.model_dump_json()}".encode()).hexdigest()


@router.post("/policies/{account}/step-up", dependencies=private + Write)
def begin_l3(account: Account, body: L3Start, request: Request, user: User):
    auth_identity.throttle(request, COUNTER, 10)
    digest = consent(account, body)
    with get_db() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id=?", (user.id,)).fetchone()
    if not row or not row["password_hash"] or not verify_password(body.password, row["password_hash"]):
        raise HTTPException(403, "Password verification failed")
    challenge, options = auth_passkeys.begin_step_up(request, user)
    with get_db() as conn:
        resource = f"l3:{challenge}:{digest}"
        binding = autopilot_workspace.proof(conn, user, resource, body.policy.version)
    return {"challenge": challenge, "binding": binding, "options": options}


@router.post("/policies/{account}/step-up/verify", dependencies=private + Write)
async def finish_l3(account: Account, body: L3Finish, request: Request, user: User):
    auth_identity.throttle(request, COUNTER, 10)
    digest = consent(account, body)
    with errors():
        with get_db() as conn:
            autopilot_workspace.consume(conn, user, f"l3:{body.challenge}:{digest}", body.policy.version, body.binding)
        auth_passkeys.finish_step_up(request, user, body.challenge, body.credential)
        return await save_policy(account, body.policy, user, digest)


@router.get("/notices", dependencies=private)
def notices(user: User):
    with get_db() as conn:
        return [dict(row) | {"severity": "CRITICAL", "kind": "DAILY_KILL_SWITCH"} for row in conn.execute(
            "SELECT broker,trade_day,created_at FROM autopilot_notices WHERE user_id=? AND trade_day=?",
            (user.id, autopilot_risk.day_for()))]


@router.post("/plans", dependencies=private + Write, response_model=MetaAgentAutopilotResponse)
async def make_plan(body: PlanRequest, user: User):
    with errors():
        return await autopilot_planner.plan(user, body)


@router.post("/plans/{key}/apply", dependencies=private + Write, response_model=MetaAgentAutopilotResponse)
async def apply(key: PlanID, user: User):
    with errors():
        return await autopilot_workspace.apply(user, key)


@router.post("/plans/{key}/undo", dependencies=private + Write)
def undo(key: PlanID, user: User):
    with errors():
        return autopilot_workspace.undo(user, key)


@router.get("/plans", dependencies=private)
def history(user: User):
    return autopilot_workspace.history(user.id)


@router.get("/drafts", dependencies=private, response_model=list[StagedDraftOrder])
def drafts(user: User):
    return autopilot_workspace.list_drafts(user.id)


@router.post("/drafts", dependencies=private + Write, response_model=StagedDraftOrder)
async def stage(body: DraftInput, user: User):
    with errors():
        return await autopilot_workspace.stage(user, body)


@router.patch("/drafts/{key}", dependencies=private + Write, response_model=StagedDraftOrder)
async def edit(key: DraftID, body: DraftEdit, user: User):
    with errors():
        return await autopilot_workspace.edit_draft(user, key, body)


class Preview(Contract):
    revision: int = Field(ge=0)


class Confirm(Preview):
    token: str = Field(min_length=40, max_length=80)
    confirmed: bool


@router.post("/drafts/{key}/rule-preview", dependencies=private + Write)
async def preview_rule(key: DraftID, body: Preview, user: User):
    with errors():
        return await autopilot_rules.preview(user, key, body.revision)


@router.post("/drafts/{key}/arm-rule", dependencies=private + Write)
async def arm_rule(key: DraftID, body: Confirm, user: User):
    if not body.confirmed:
        raise HTTPException(403, "Explicit rule authorization is required")
    with errors():
        return await autopilot_rules.arm(user, key, body.revision, body.token)


@router.post("/drafts/{key}/confirm-preview", dependencies=private + Write)
async def preview(key: DraftID, body: Preview, user: User):
    with errors():
        return await autopilot_workspace.confirm_preview(user, key, body.revision)


@router.post("/drafts/{key}/confirm", dependencies=private + Write, response_model=StagedDraftOrder)
async def confirm(key: DraftID, body: Confirm, user: User):
    if not body.confirmed:
        raise HTTPException(403, "Explicit confirmation is required")
    with errors():
        return await autopilot_workspace.confirm(user, key, body.revision, body.token)


@router.delete("/drafts/{key}", dependencies=private + Write, status_code=204)
def reject(key: DraftID, revision: int, user: User):
    with errors():
        with get_db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = autopilot_workspace.get_row(conn, "draft", user.id, key)
            if row["status"] == "RULE_ARMED" and row["revision"] == revision:
                conn.execute("UPDATE autopilot_rules SET status='REJECTED' WHERE draft_id=? AND status='ARMED'", (key,))
            else:
                autopilot_workspace.checked_draft(row, revision)
            conn.execute("UPDATE staged_draft_orders SET status='REJECTED',revision=revision+1 WHERE draft_id=? AND user_id=?",
                         (key, user.id))
            conn.execute("DELETE FROM autopilot_confirmations WHERE user_id=? AND resource=?", (user.id, key))
            autopilot_events.enqueue(conn, "FEEDBACK", f"{key}:rejected", autopilot_risk.now_ms(),
                                    {"type": "DRAFT_OUTCOME", "resource": key, "accepted": False}, owner=user.id)
    return Response(status_code=204)


@router.post("/events/release", status_code=202, dependencies=private)
def receive_release(body: Release, authorization: Annotated[str, Header()] = ""):
    token = settings.autopilot_release_token
    if len(token) < 32 or not compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(403, "Release feed denied")
    sources = {value.strip() for value in settings.autopilot_release_sources.split(",") if value.strip()}
    if body.source not in sources:
        raise HTTPException(403, "Release source is not authorized")
    with errors():
        if body.symbol:
            canonical = trading_risk.instrument(body)
            body = body.model_copy(update={"market": canonical.market, "symbol": canonical.symbol})
        autopilot_daemon.ingest(body)
    return {"accepted": True}


@router.post("/events/fill", status_code=202, dependencies=private)
def receive_fill(body: BrokerFill, authorization: Annotated[str, Header()] = ""):
    token = settings.autopilot_fill_token
    if len(token) < 32 or not compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(403, "Broker fill feed denied")
    user = autopilot_daemon.user_for(body.user_id)
    if (not user or body.broker not in autopilot_lifecycle.streaming_brokers()
            or body.broker not in broker_adapters.enabled_brokers(user)):
        raise HTTPException(403, "Broker account is not authorized")
    with errors():
        canonical = trading_risk.instrument(body)
        body = body.model_copy(update={"market": canonical.market, "symbol": canonical.symbol})
        return {"recorded": autopilot_lifecycle.record_broker_fill(body)}


@router.get("/intelligence", dependencies=private)
def intelligence(user: User, limit: int = Query(default=45, ge=1, le=100)):
    return autopilot_intelligence.read(user.id, limit=limit)


@router.get("/positions", dependencies=private)
def positions(user: User, closed: bool = False, limit: int = Query(default=35, ge=1, le=100)):
    return autopilot_lifecycle.list_positions(user.id, closed, limit)


def find_intelligence(owner, key):
    entries = autopilot_intelligence.read(owner, str(key), 1)
    if not entries:
        raise LookupError("Intelligence card not found")
    return entries[0]


@router.post("/intelligence/{key}/guardian", dependencies=private + Write)
async def guardian_action(key: UUID, body: GuardianAction, user: User):
    with errors():
        return await autopilot_guardian.act(user, find_intelligence(user.id, key), body)


@router.post("/intelligence/{key}/bias", dependencies=private + Write)
async def bias_action(key: UUID, body: BiasAction, user: User):
    with errors():
        report = find_intelligence(user.id, key)
        if report["kind"] != "BEHAVIOR_AUDIT" or body.kind not in {item["kind"] for item in report["audit"]["recommended_controls"]}:
            raise PermissionError("The audit does not recommend this control")
        activated = await autopilot_risk.call("PUT", f"/bias/{user.id}", body.model_dump(mode="json"))
        await asyncio.to_thread(autopilot_risk.apply_bias_locally, user.id, body.kind)
        return activated


class LinkedLayout(Contract):
    workspace_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,90}$")
    workspace_version: int = Field(ge=1)


@router.post("/intelligence/{key}/layout", dependencies=private + Write)
async def linked_layout(key: UUID, body: LinkedLayout, user: User):
    from app.schemas.autopilot import ScanIntent, WorkspaceReconstructionPayload

    with errors():
        row = find_intelligence(user.id, key)
        if not row["kind"].startswith("RADAR:") or len(row["related"]) < 2:
            raise PermissionError("No verified linked workspace is available")
        await autopilot_workspace.require_write(user, "GLOBAL")
        request = PlanRequest(prompt="Linked market analysis", symbol=row["symbol"], market=row["market"], **body.model_dump())
        plan_id = f"plan_{uuid4().hex}"
        intent = ScanIntent(universe="anchor", layout=True, drawings=True, top=4)
        anchor = row["evidence"].get("vpvr") or {}
        peers = []
        for peer in row["related"]:
            chart = peer["chart"]
            bar = chart["bars"][-1]
            levels = chart["annotations"]
            if levels.get("support") and levels.get("resistance"):
                peers.append({"symbol": peer["symbol"], "market": peer["market"], "timestamp": bar["timestamp"],
                              "support": levels["support"], "resistance": levels["resistance"], "close": bar["close"], "levels": levels})
        if anchor.get("support") and anchor.get("resistance"):
            price = row["evidence"].get("close")
            if price:
                peers.insert(0, {"symbol": row["symbol"], "market": row["market"], "timestamp": row["occurred_at"],
                                 "support": anchor["support"], "resistance": anchor["resistance"], "close": price, "levels": anchor})
        level = (await autopilot_risk.policy(user.id, "GLOBAL"))["effective"]["autonomy_level"]
        ctx = {"request": request, "user": user, "intent": intent, "level": level, "plan_key": plan_id}
        output = await autopilot_planner.reconstruct(ctx, {"rank": {"items": peers}})
        if not output.get("workspace"):
            raise ValueError(output.get("reason", "Workspace cannot be reconstructed"))
        workspace = WorkspaceReconstructionPayload.model_validate(output["workspace"])
        return await asyncio.to_thread(autopilot_workspace.save_plan, user, request, jsonable_encoder({
            "plan_id": plan_id, "intent_summary": row["headline"], "intent": intent, "autonomy_level_applied": level,
            "applied": False, "planner": "deterministic", "as_of_timestamp": row["occurred_at"],
            "execution_steps_trace": [], "candidates": [], "workspace_reconstruction": workspace, "draft_specs": [],
            "staged_draft_orders": [], "playbook_alignment_note": None, "sentiment": [], "historical_analogs": [],
            "empty_reasons": {}, "suggested_relaxations": [],
        }))


@router.get("/playbook", dependencies=private)
def playbook(user: User):
    with errors():
        return personal_playbook.list_memories(user.id)


@router.post("/playbook/rules", dependencies=private + Write)
def add_rule(body: PlaybookRule, user: User):
    from app.services import sync_journal

    with errors():
        conditions = personal_playbook.conditions(body.content_markdown)
        value = personal_playbook.save(user.id, "IRON_RULE", body.title, body.content_markdown, tags=conditions)
        with get_db() as conn:
            sync_journal.record(conn, user.id, "PLAYBOOK", value["memory_id"], {"memory_id": value["memory_id"]}, device=user.session_id)
        return value


@router.put("/playbook/trades/{position}", dependencies=private + Write)
def tag_trade(position: UUID, body: PlaybookTag, user: User):
    with errors():
        return personal_playbook.tag_trade(user.id, position.hex, body.memory_type, body.comments)


@router.delete("/playbook/{key}", dependencies=private + Write, status_code=204)
def delete_memory(key: UUID, user: User):
    from app.services import sync_journal

    with errors():
        if not personal_playbook.delete(user.id, key):
            raise LookupError("Playbook memory not found")
        with get_db() as conn:
            sync_journal.record(conn, user.id, "PLAYBOOK", str(key), None, device=user.session_id)
    return Response(status_code=204)
