import httpx
from fastapi import APIRouter, Depends, HTTPException, Response

from app.api.deps import SessionUser, get_optional_user
from app.api.routes.drawings import require_workspace_header
from app.schemas.replay import ReplayAction, ReplayStart, ReplayUpdate
from app.services import replay_service
from app.services.market_gateway import MarketUnavailable

router = APIRouter(prefix="/api/replay", tags=["replay"], dependencies=[Depends(require_workspace_header)])


@router.post("/start", response_model=ReplayUpdate)
async def start(request: ReplayStart, response: Response, user: SessionUser | None = Depends(get_optional_user)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await replay_service.start_replay(user.id if user else None, request)
    except (MarketUnavailable, httpx.HTTPError) as exc:
        raise HTTPException(503, "Market history is currently unavailable") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/action", response_model=ReplayUpdate)
async def action(request: ReplayAction, response: Response, user: SessionUser | None = Depends(get_optional_user)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return replay_service.act(user.id if user else None, request)
    except replay_service.ReplayNotFound as exc:
        raise HTTPException(404, str(exc)) from exc
    except replay_service.ReplayConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
