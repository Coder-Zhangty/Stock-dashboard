import httpx
from fastapi import APIRouter, HTTPException, Query

from app.schemas.market_series import Adjustment, Market, StandardOHLCV, Timeframe
from app.services.market_gateway import MarketUnavailable, load_series

router = APIRouter(prefix="/api/market", tags=["market-series"])


@router.get("/series", response_model=StandardOHLCV, response_model_exclude_none=True)
async def series(
    symbol: str = Query(min_length=1, max_length=160),
    market: Market = "US",
    timeframe: Timeframe = "1D",
    count: int = Query(390, ge=1, le=500),
    indicators: bool = False,
    adjustment: Adjustment | None = None,
):
    try:
        return await load_series(symbol, market, timeframe, count, indicators, **({"adjustment": adjustment} if adjustment else {}))
    except MarketUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "The market data provider is unavailable.") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
