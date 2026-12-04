import asyncio

import httpx
from fastapi import APIRouter, HTTPException, Query, Request

from app.schemas.market_series import Adjustment, Market, StandardOHLCV, Timeframe
from app.services.futu_quotes import HISTORY_LIMIT, PERIODS
from app.services.market_gateway import MarketUnavailable, load_series, parse_instrument
from app.services.realtime_market import FeedKey

router = APIRouter(prefix="/api/market", tags=["market-series"])


@router.get("/series", response_model=StandardOHLCV, response_model_exclude_none=True)
async def series(
    request: Request,
    symbol: str = Query(min_length=1, max_length=160),
    market: Market = "US",
    timeframe: Timeframe = "1D",
    count: int = Query(390, ge=1, le=500),
    indicators: bool = False,
    adjustment: Adjustment | None = None,
    workspace: bool = False,
):
    gateway = getattr(request.app.state, "market_stream", None)

    async def futu_series():
        if gateway is None or indicators or timeframe not in PERIODS:
            return None
        try:
            instrument = parse_instrument(symbol.upper().strip(), market)
            if instrument.market == market:
                if adjustment != "forward":
                    feed = gateway.feeds.get(FeedKey(instrument.symbol, timeframe, "futu", market))
                    if feed and feed.ready:
                        snapshot = feed.snapshot()
                        if len(snapshot.bars) >= min(count, HISTORY_LIMIT):
                            return snapshot.model_copy(update={"bars": snapshot.bars[-count:]})
                async with asyncio.timeout(5):
                    return await gateway.futu_quotes.chart_series(
                        market, instrument.symbol, timeframe, count, forward=adjustment == "forward",
                    )
        except (httpx.HTTPError, RuntimeError, OSError, ValueError, TypeError, KeyError, TimeoutError):
            return None

    if workspace and market in {"CN", "HK", "US"} and (adjustment is None or timeframe == "1D"):
        if snapshot := await futu_series():
            return snapshot
    try:
        return await load_series(symbol, market, timeframe, count, indicators, **({"adjustment": adjustment} if adjustment else {}))
    except MarketUnavailable as exc:
        if not workspace and timeframe == "1D" and adjustment == "forward":
            if snapshot := await futu_series():
                return snapshot
        raise HTTPException(503, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "The market data provider is unavailable.") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
