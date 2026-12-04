import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.api.deps import get_optional_user
from app.api.routes.drawings import require_workspace_header
from app.core.database import get_db

from app.schemas.indicator import (IndicatorCalculation, IndicatorCatalogItem, IndicatorPayload, InlineIndicatorRequest,
                                   InlineIndicatorResult, PopularityRequest)
from app.schemas.market_series import StandardOHLCV
from app.services.indicator_engine import REGISTRY, STUDIES, calculate, catalog as registered_catalog, evaluate_series, manifest_for, validate_params
from app.services.market_gateway import MarketUnavailable, series_markets

router = APIRouter(prefix="/api/indicators", tags=["indicators"])
WORKERS = asyncio.Semaphore(6)


@router.get("", response_model=list[IndicatorCatalogItem], response_model_exclude_none=True)
def catalog(response: Response):
    response.headers["Cache-Control"] = "public, max-age=600"
    return registered_catalog()


@router.get("/popular", response_model=list[str])
def popular():
    cutoff = (datetime.now(timezone.utc).date() - timedelta(days=29)).isoformat()
    with get_db() as conn:
        rows = conn.execute(
            """SELECT indicator_id,COUNT(*) AS hits FROM indicator_popularity WHERE day>=?
               GROUP BY indicator_id ORDER BY hits DESC, indicator_id LIMIT 50""", (cutoff,),
        ).fetchall()
    return [row["indicator_id"] for row in rows if manifest_for(row["indicator_id"])]


@router.post("/usage", status_code=204, dependencies=[Depends(require_workspace_header)])
def usage(body: PopularityRequest, request: Request, user=Depends(get_optional_user)):
    if not manifest_for(body.indicator_id):
        raise HTTPException(404, "Unknown public indicator")
    visitor = f"account:{user.id}" if user else f"ip:{request.client.host if request.client else 'unknown'}"
    now = datetime.now(timezone.utc).date()
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO indicator_popularity VALUES(?,?,?)",
                     (body.indicator_id, now.isoformat(), sha256(f"{now}:{visitor}".encode()).hexdigest()))
        conn.execute("DELETE FROM indicator_popularity WHERE day<?", ((now - timedelta(days=34)).isoformat(),))


@router.post("/evaluate", response_model=list[InlineIndicatorResult], response_model_exclude_none=True)
async def evaluate(request: InlineIndicatorRequest):
    try:
        series_markets(request.symbol, request.market)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    history = StandardOHLCV(symbol=request.symbol, market=request.market, timeframe=request.timeframe, bars=request.bars,
                             adjustment="provider", source="chart", volume_unit=request.volume_unit)

    def work():
        results = []
        for item in request.studies:
            try:
                if item.indicator_id not in STUDIES:
                    raise ValueError("This indicator does not use chart-provided data")
                entry = REGISTRY[item.indicator_id]
                payload = evaluate_series(entry, history, validate_params(entry, item.params))
                results.append(InlineIndicatorResult(instance_id=item.instance_id, payload=payload))
            except (ValueError, TypeError, KeyError, IndexError, ArithmeticError) as exc:
                results.append(InlineIndicatorResult(instance_id=item.instance_id, error=str(exc)[:220]))
        return results

    async with WORKERS:
        return await asyncio.to_thread(work)


@router.post("/calculate", response_model=IndicatorPayload, response_model_exclude_none=True)
async def compute(request: IndicatorCalculation):
    if not manifest_for(request.indicator_id):
        raise HTTPException(404, "Unknown indicator")
    try:
        async with WORKERS:
            return await calculate(request)
    except MarketUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "The market data provider is unavailable.") from exc
    except (ValueError, TypeError, KeyError, IndexError, ArithmeticError) as exc:
        raise HTTPException(422, str(exc)) from exc
