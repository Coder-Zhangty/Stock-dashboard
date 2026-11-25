import httpx
from fastapi import APIRouter, HTTPException

from app.schemas.indicator import IndicatorCalculation, IndicatorManifest, IndicatorPayload
from app.services.indicator_engine import REGISTRY, calculate
from app.services.market_gateway import MarketUnavailable

router = APIRouter(prefix="/api/indicators", tags=["indicators"])


@router.get("", response_model=list[IndicatorManifest], response_model_exclude_none=True)
async def catalog():
    return list(REGISTRY.values())


@router.post("/calculate", response_model=IndicatorPayload, response_model_exclude_none=True)
async def compute(request: IndicatorCalculation):
    if request.indicator_id not in REGISTRY:
        raise HTTPException(404, "Unknown indicator")
    try:
        return await calculate(request)
    except MarketUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "The market data provider is unavailable.") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
