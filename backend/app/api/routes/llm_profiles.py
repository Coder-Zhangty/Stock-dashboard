from contextlib import contextmanager
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from app.api.deps import SessionUser, get_current_user
from app.api.routes.auth import browser_write
from app.core.database import get_db
from app.core.security import verify_password
from app.schemas.cloud_workspace import Contract
from app.schemas.llm_profiles import DeviceHealth, PasskeyProof, Preferences, Probe, ProfileInput, SecretProof
from app.services import auth_identity, auth_passkeys, auth_totp, knowledge_store, llm_profiles as store
from app.services.llm_router import ProviderFailure, UniversalLLMRouter, is_device_direct, secret_values

router = APIRouter(prefix="/api/v1/ai/providers", tags=["AI providers"])
User = Annotated[SessionUser, Depends(get_current_user)]


class DraftProbe(Contract):
    draft: ProfileInput
    profileId: UUID | None = None


@contextmanager
def errors(response):
    response.headers["Cache-Control"] = "no-store"
    try:
        yield
    except store.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except knowledge_store.KnowledgeUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ProviderFailure as exc:
        raise HTTPException(422, {"upstreamStatus": exc.status, "reason": exc.reason}) from exc


@router.get("")
def read(user: User, response: Response):
    with errors(response):
        return store.list_profiles(user.id)


@router.post("", status_code=201, dependencies=browser_write)
def create(body: ProfileInput, user: User, response: Response):
    with errors(response):
        return store.save(user.id, body)


@router.put("/preferences", dependencies=browser_write)
def preferences(body: Preferences, user: User, response: Response):
    with errors(response):
        return store.update_preferences(user.id, body)


@router.put("/{profile_id}", dependencies=browser_write)
def update(profile_id: UUID, body: ProfileInput, user: User, response: Response):
    with errors(response):
        return store.save(user.id, body, profile_id)


@router.delete("/{profile_id}", status_code=204, dependencies=browser_write)
def delete(profile_id: UUID, user: User, response: Response, revision: int = Query(ge=1)):
    with errors(response):
        store.delete(user.id, profile_id, revision)


@router.post("/{profile_id}/copy", status_code=201, dependencies=browser_write)
def duplicate(profile_id: UUID, user: User, response: Response):
    with errors(response):
        source = store.read(user.id, profile_id)
        body = ProfileInput.model_validate({key: value for key, value in source.items() if key in ProfileInput.model_fields}
                                          | {"profileName": source["profileName"][:56] + " (copy)", "apiKeys": None, "customHeaders": None})
        return store.save(user.id, body, source=profile_id)


@router.post("/{profile_id}/reveal", dependencies=browser_write)
def reveal(profile_id: UUID, body: SecretProof | PasskeyProof, user: User, request: Request, response: Response):
    identity = user.id
    auth_identity.throttle(request, "reveal_ai_profile", 8, target=identity)
    if isinstance(body, PasskeyProof):
        auth_passkeys.finish_step_up(request, user, body.challenge, body.credential, purpose=f"ai_profile:{profile_id}")
    else:
        with get_db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            password = conn.execute("SELECT password_hash FROM users WHERE id=?", (identity,)).fetchone()
            if not password or not password[0] or not verify_password(body.password.get_secret_value(), password[0]):
                raise HTTPException(403, "Password verification failed")
            auth_totp.check(conn, identity, auth_totp.active(conn, identity), body.totp)
    with errors(response):
        values = store.read(identity, profile_id)
        return {key: values[key] for key in ("apiKeys", "customHeaders")}


@router.post("/{profile_id}/reveal/options", dependencies=browser_write)
def reveal_options(profile_id: UUID, user: User, request: Request, response: Response):
    auth_identity.throttle(request, "reveal_ai_options", 15, target=user.id)
    with errors(response):
        with store.connection(user.id) as conn:
            store.require_profile(conn, user.id, profile_id)
        challenge, options = auth_passkeys.begin_step_up(request, user, purpose=f"ai_profile:{profile_id}")
        return {"challenge": challenge, "options": options}


@router.post("/fetch-models", dependencies=browser_write)
async def models(body: Probe | DraftProbe, user: User, request: Request, response: Response):
    from starlette.concurrency import run_in_threadpool
    auth_identity.throttle(request, "ai_models", 40, seconds=60, target=user.id)
    with errors(response):
        if isinstance(body, DraftProbe):
            draft = body.draft
            if body.profileId:
                data = await run_in_threadpool(store.read, user.id, body.profileId)
                if data["baseUrl"] != draft.baseUrl and (draft.apiKeys is None or draft.customHeaders is None):
                    raise ValueError("Replace or confirm saved credentials before testing a different destination")
            else:
                data = {}
            data.update(draft.model_dump(exclude={"apiKeys", "customHeaders"}) | secret_values(draft.apiKeys, draft.customHeaders))
        else:
            data = await run_in_threadpool(store.read, user.id, body.profileId)
        return {"models": await UniversalLLMRouter(data).models()}


@router.post("/test", dependencies=browser_write)
async def test_provider(body: Probe, user: User, request: Request, response: Response):
    from starlette.concurrency import run_in_threadpool
    auth_identity.throttle(request, "ai_test", 25, seconds=60, target=user.id)
    with errors(response):
        data = await run_in_threadpool(store.read, user.id, body.profileId)
        model = body.model or next((item["id"] for item in data["models"]), None)
        if not model:
            raise ValueError("Add or select a model before testing")
        result = await UniversalLLMRouter(data).probe(model)
        return await run_in_threadpool(store.health, user.id, body.profileId, data["revision"], result)


@router.post("/test-research", dependencies=browser_write)
async def test_research(body: Probe, user: User, request: Request, response: Response):
    from starlette.concurrency import run_in_threadpool
    auth_identity.throttle(request, "ai_research_test", 6, seconds=60, target=user.id)
    with errors(response):
        data = await run_in_threadpool(store.read, user.id, body.profileId)
        if is_device_direct(data):
            raise ValueError("Research probes require a server-proxy profile")
        models = [item["id"] for item in data["models"]]
        model = body.model or next(iter(models), None)
        if model not in models:
            raise ValueError("Select a model belonging to this profile")
        result = await UniversalLLMRouter(data).research_probe(model)
        return await run_in_threadpool(store.research_health, user.id, body.profileId, data["revision"], result)


@router.put("/{profile_id}/device-health", dependencies=browser_write)
def device_health(profile_id: UUID, body: DeviceHealth, user: User, response: Response):
    with errors(response):
        with store.connection(user.id) as conn:
            profile = store.require_profile(conn, user.id, profile_id)
            if not is_device_direct({"routeMode": profile["route_mode"], "baseUrl": profile["base_url"]}) or body.model not in {
                m["id"] for m in profile["available_models"]
            }:
                raise ValueError("Device probes require a model on a device-direct profile")
        return store.health(user.id, profile_id, body.revision,
                            body.model_dump(exclude={"revision"}, exclude_none=True) | {"source": "device"})
