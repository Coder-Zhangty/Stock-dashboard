import asyncio
import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from fastapi.responses import StreamingResponse
from pydantic import SecretStr

from app.api.deps import SessionUser, get_current_user
from app.api.routes.auth import require_origin
from app.api.routes.drawings import require_workspace_header
from app.api.routes.indicator_studio import resolve
from app.core.config import settings
from app.schemas.canvas_agent import AgentChartResponse, CanvasAgentRequest, DeviceAnalysis, TransactionState
from app.schemas.cloud_workspace import Contract
from app.services import autopilot_risk, canvas_agent, terminal_connections

router = APIRouter(prefix="/api/canvas-agent", tags=["chart agent"], dependencies=[Depends(require_workspace_header)])
User = Annotated[SessionUser, Depends(get_current_user)]


class ModelSettings(Contract):
    provider: str | None = None
    model: str | None = None
    api_key: SecretStr | None = None


@router.get("/model-settings")
def model_settings(user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return terminal_connections.model_config(user.id)


@router.put("/model-settings", dependencies=[Depends(require_origin)])
def save_model_settings(body: ModelSettings, user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return terminal_connections.set_model(user.id, body.provider, body.model,
                                              body.api_key.get_secret_value() if body.api_key else None)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


async def read_only(user):
    if not settings.autopilot_enabled:
        return False
    try:
        return (await autopilot_risk.policy(user.id, "GLOBAL"))["effective"]["autonomy_level"] == "L1"
    except RuntimeError:
        return True


@router.post("/analyze", response_model=AgentChartResponse, response_model_exclude_none=True)
async def analyze(body: CanvasAgentRequest, user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not body.diagnose_only and await read_only(user):
        body = body.model_copy(update={"diagnose_only": True})
    return await resolve(canvas_agent.analyze(user, body))


@router.post("/analyze/stream", dependencies=[Depends(require_origin)])
async def stream_analysis(body: CanvasAgentRequest, user: User):
    if not body.diagnose_only and await read_only(user):
        body = body.model_copy(update={"diagnose_only": True})

    async def events():
        task = asyncio.create_task(resolve(canvas_agent.analyze(user, body)))
        try:
            while not task.done():
                done, _ = await asyncio.wait({task}, timeout=10)
                if not done:
                    yield ": working\n\n"
            result = task.result()
            yield f"event: done\ndata: {result.model_dump_json(exclude_none=True)}\n\n"
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {"message": exc.detail}
            yield f"event: error\ndata: {json.dumps(detail | {'status': exc.status_code})}\n\n"
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.post("/device-context")
async def device_context(body: CanvasAgentRequest, user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not body.diagnose_only and await read_only(user):
        body = body.model_copy(update={"diagnose_only": True})
    return await resolve(canvas_agent.device_context(user, body))


@router.post("/device-complete", response_model=AgentChartResponse, response_model_exclude_none=True)
async def device_complete(body: DeviceAnalysis, user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    request = body.request
    if not request.diagnose_only and await read_only(user):
        request = request.model_copy(update={"diagnose_only": True})
    return await resolve(canvas_agent.device_complete(user, request, body.content, body.tool_calls))


@router.post("/device-debate", dependencies=[Depends(require_origin)])
async def device_debate(body: CanvasAgentRequest, user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await resolve(canvas_agent.device_debate(user, body))


@router.put("/transactions/{transaction_id}", status_code=204)
async def change_state(transaction_id: Annotated[str, Path(pattern=r"^tx_[0-9a-f]{32}$")], body: TransactionState, user: User):
    if body.active and await read_only(user):
        raise HTTPException(403, "Workspace agent is read-only")
    try:
        await asyncio.to_thread(canvas_agent.set_active, user.id, transaction_id, body.active, device=user.session_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (canvas_agent.Conflict, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc
    return Response(status_code=204)
