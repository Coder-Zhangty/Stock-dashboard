import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from app.api.deps import SessionUser, get_current_user
from app.api.routes.drawings import require_workspace_header
from app.schemas.market_series import Market, Timeframe
from app.schemas.microstructure import AgentUpdate, AnalogsRequest, OptionWalls, OrderFlow, PatternMatching, ReviewRequest
from app.services import chart_review, historical_analogs, option_walls, order_flow
from app.services.workspace_quota import use_deep_agent

router = APIRouter(prefix="/api/microstructure", tags=["microstructure"])
write = [Depends(require_workspace_header)]


@router.get("/flow", response_model=OrderFlow)
async def flow(symbol: str = Query(min_length=1, max_length=40), market: Market = "US", timeframe: Timeframe = "15m",
               ticks: bool = False, as_of: int | None = Query(default=None, ge=0, le=4_102_444_800_000)):
    try:
        return await order_flow.flow(market, symbol, timeframe, ticks, as_of)
    except (httpx.HTTPError, RuntimeError) as exc:
        raise HTTPException(503, "Order-flow history is unavailable") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/options", response_model=OptionWalls)
async def options(symbol: str = Query(min_length=1, max_length=40), market: Market = "US"):
    try:
        return await option_walls.walls(market, symbol)
    except (httpx.HTTPError, RuntimeError) as exc:
        raise HTTPException(503, "Options providers are unavailable") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/analogs", response_model=PatternMatching, dependencies=write)
async def analogs(request: AnalogsRequest):
    try:
        return await historical_analogs.find_analogs(request)
    except (httpx.HTTPError, RuntimeError) as exc:
        raise HTTPException(503, "Historical analog data is unavailable") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/review", dependencies=write)
async def review(request: ReviewRequest, user: SessionUser = Depends(get_current_user)):
    use_deep_agent(user)
    async def events():
        try:
            async for result in chart_review.review(user, request):
                yield result.model_dump_json() + "\n"
        except (ValueError, PermissionError, httpx.HTTPError, RuntimeError) as exc:
            yield AgentUpdate(role="technical_agent", error=str(exc)[:200]).model_dump_json() + "\n"

    return StreamingResponse(events(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
