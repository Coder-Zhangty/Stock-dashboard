import asyncio
from contextlib import aclosing

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from app.api.deps import SessionUser, get_current_user, get_optional_user
from app.api.routes.drawings import require_workspace_header
from app.schemas.market_series import Market, Timeframe
from app.schemas.research import Attribution, AttributionRequest, RadarFeed, ScanRequest, ScanUpdate, Timeline
from app.services import indicator_studio, research_events, research_radar, research_scan
from app.services.workspace_quota import acquire_scan, release_scan

router = APIRouter(prefix="/api/research", tags=["research"])
STREAM_HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}


@router.post("/scan", dependencies=[Depends(require_workspace_header)])
async def scan(request: ScanRequest, connection: Request, user: SessionUser | None = Depends(get_optional_user)):
    owner = user.id if user else f"guest:{connection.client.host if connection.client else 'unknown'}"
    lease = await asyncio.to_thread(acquire_scan, owner, user.tier if user else "FREE")

    async def updates():
        progress = ScanUpdate(status="running", total=0, processed=0, unavailable=0, matches=[])
        try:
            async with asyncio.timeout(875), aclosing(research_scan.scan(request, user.id if user else None)) as stream:
                async for progress in stream:
                    yield progress.model_dump_json() + "\n"
        except (ValueError, PermissionError, indicator_studio.IndicatorNotFound) as exc:
            yield progress.model_copy(update={"status": "error", "matches": [], "message": str(exc)[:250]}).model_dump_json() + "\n"
        except Exception:
            yield progress.model_copy(update={"status": "error", "matches": [], "message": "The scan source or cache is unavailable."}).model_dump_json() + "\n"

    return StreamingResponse(updates(), media_type="application/x-ndjson", headers=STREAM_HEADERS,
                             background=BackgroundTask(release_scan, lease))


@router.get("/radar", response_model=RadarFeed)
async def radar():
    return research_radar.SNAPSHOT


@router.get("/radar/stream")
async def radar_stream():
    async def updates():
        last = object()
        while True:
            snapshot = research_radar.SNAPSHOT
            if snapshot is not last:
                yield f"data: {snapshot.model_dump_json()}\n\n"
                last = snapshot
            else:
                yield ": heartbeat\n\n"
            await asyncio.sleep(5)

    return StreamingResponse(updates(), media_type="text/event-stream", headers=STREAM_HEADERS)


@router.get("/timeline", response_model=Timeline)
async def timeline(symbol: str = Query(min_length=1, max_length=160), market: Market = "US",
                   timeframe: Timeframe = "1D",
                   start: int = Query(ge=0, le=4_102_444_800_000), end: int = Query(ge=0, le=4_102_444_800_000)):
    if start > end:
        raise HTTPException(422, "Start must precede end")
    try:
        return await research_events.timeline(market, symbol, timeframe, start, end)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/attribute", response_model=Attribution, dependencies=[Depends(require_workspace_header)])
async def attribute(request: AttributionRequest, user: SessionUser = Depends(get_current_user)):
    try:
        return await research_events.attribute(request)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
