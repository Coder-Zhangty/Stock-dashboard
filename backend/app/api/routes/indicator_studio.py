from collections.abc import Awaitable
from typing import Annotated, TypeVar

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Response

from app.api.deps import SessionUser, get_current_user
from app.api.routes.drawings import require_workspace_header
from app.schemas.indicator import IndicatorCalculation, IndicatorPayload
from app.schemas.indicator_studio import (
    GENERATED_ID, BacktestReport, BacktestRequest, ChartContext, GeneratedIndicator, GeneratedSummary, GenerationRequest, ManualScriptRequest,
)
from app.services import indicator_studio as studio
from app.services.indicator_process import SandboxTimeout
from app.services.market_gateway import MarketUnavailable
from app.services.workspace_quota import use_deep_agent

router = APIRouter(prefix="/api/indicator-studio", tags=["indicator studio"])
User = Annotated[SessionUser, Depends(get_current_user)]
IndicatorId = Annotated[str, Path(pattern=GENERATED_ID)]
workspace_request = [Depends(require_workspace_header)]
T = TypeVar("T")


async def resolve(operation: Awaitable[T]) -> T:
    from app.services.knowledge_store import KnowledgeUnavailable
    from app.services.llm_router import DeviceBackup, ProviderFailure

    try:
        return await operation
    except studio.IndicatorNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except studio.GenerationBusy as exc:
        raise HTTPException(429, str(exc)) from exc
    except (studio.ModelUnavailable, MarketUnavailable, KnowledgeUnavailable) as exc:
        raise HTTPException(503, str(exc)) from exc
    except SandboxTimeout as exc:
        raise HTTPException(504, str(exc)) from exc
    except (httpx.TimeoutException, TimeoutError) as exc:
        raise HTTPException(504, "The request timed out. Try again shortly.") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "The upstream provider could not complete the request.") from exc
    except DeviceBackup as exc:
        raise HTTPException(422, {"code": "AI_DEVICE_BACKUP", "message": exc.reason}) from exc
    except ProviderFailure as exc:
        raise HTTPException(502, str(exc)) from exc
    except (ValueError, OverflowError) as exc:
        raise HTTPException(422, str(exc)[:420]) from exc


@router.get("", response_model=list[GeneratedSummary], response_model_exclude_none=True)
def list_indicators(user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return studio.list_saved(user.id)


@router.post("/generate", response_model=GeneratedIndicator, dependencies=workspace_request, status_code=201)
async def generate(request: GenerationRequest, user: User):
    use_deep_agent(user)
    return await resolve(studio.generate(user, request))


@router.post("/example", response_model=GeneratedIndicator, dependencies=workspace_request, status_code=201)
async def example(request: ChartContext, user: User):
    return await resolve(studio.install_example(user, request))


@router.post("/manual", response_model=GeneratedIndicator, dependencies=workspace_request, status_code=201)
async def save_manual(request: ManualScriptRequest, user: User):
    return await resolve(studio.install_manual(user, request))


@router.post("/calculate", response_model=IndicatorPayload, response_model_exclude_none=True, dependencies=workspace_request)
async def calculate(request: IndicatorCalculation, user: User):
    return await resolve(studio.calculate_saved(user, request))


@router.post("/backtest", response_model=BacktestReport, dependencies=workspace_request)
async def backtest(request: BacktestRequest, user: User):
    return await resolve(studio.backtest(user, request))


@router.get("/{indicator_id}", response_model=GeneratedIndicator, response_model_exclude_none=True)
def get_indicator(indicator_id: IndicatorId, user: User, response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return studio.get_saved(user.id, indicator_id)
    except studio.IndicatorNotFound as exc:
        raise HTTPException(404, str(exc)) from exc


@router.delete("/{indicator_id}", status_code=204, dependencies=workspace_request)
def delete_indicator(indicator_id: IndicatorId, user: User):
    try:
        studio.remove_saved(user.id, indicator_id, device=user.session_id)
    except studio.IndicatorNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    return Response(status_code=204)
