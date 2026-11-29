from __future__ import annotations

import asyncio
import math
import re
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from time import monotonic

import httpx
from pydantic import ValidationError

from app.schemas.market_series import Adjustment, Market, OHLCVBar, StandardOHLCV, Timeframe
from app.services import hk_market_service, market_service, us_market_service
from app.services.indicators import attach_all_indicators

UTC = timezone.utc
PERIODS = {"5m": "5min", "15m": "15min", "30m": "30min", "1H": "60min",
           "1D": "daily", "1W": "weekly", "1M": "monthly"}
CALENDAR = {"1D", "1W", "1M"}
CN_END_LABELED = {"5m": 5, "15m": 15, "30m": 30, "1H": 60}
COINBASE_STEPS = {"5m": 300, "15m": 900, "1H": 3600, "1D": 86400}
INDICATOR_WARMUP = {
    "ma5": 4, "ma10": 9, "ma20": 19, "ma60": 59, "dif": 25, "dea": 33, "macd": 33,
    "kdj_k": 8, "kdj_d": 8, "kdj_j": 8, "rsi6": 6, "rsi12": 12, "rsi24": 24,
    "boll_mid": 19, "boll_up": 19, "boll_low": 19,
}
SYMBOL_PATTERNS = {
    "CN": r"\d{6}",
    "HK": r"\d{1,5}",
    "US": r"\^?[A-Z][A-Z0-9]{0,11}(?:\.[A-Z0-9]{1,5})?",
    "CRYPTO": r"[A-Z0-9]{2,12}-(?:USD|USDC|USDT|EUR|GBP|BTC)",
}
TOKEN = re.compile(r"\s*(?:(CRYPTO:[A-Z0-9]+-[A-Z0-9]+)|((?:CN:|HK:|US:)?[\^A-Z0-9.]+)|([()+*/-]))")


class MarketUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Instrument:
    market: Market
    symbol: str


@dataclass(frozen=True)
class Operation:
    operator: str
    left: Expression
    right: Expression


Expression = Instrument | Operation


def parse_instrument(token: str, default_market: Market) -> Instrument:
    market, separator, symbol = token.partition(":")
    if not separator:
        market, symbol = default_market, token
    if market not in SYMBOL_PATTERNS or not re.fullmatch(SYMBOL_PATTERNS[market], symbol):
        raise ValueError(f"Invalid symbol: {token}")
    return Instrument(market, symbol.zfill(5) if market == "HK" else symbol)


def parse_expression(text: str, market: Market) -> Expression:
    text = text.strip().upper()
    if re.fullmatch(SYMBOL_PATTERNS[market], text):
        return parse_instrument(text, market)
    tokens: list[str] = []
    offset = 0
    while offset < len(text):
        match = TOKEN.match(text, offset)
        if not match:
            raise ValueError("Use symbols, parentheses and + - * /; prefix other markets, e.g. CRYPTO:BTC-USD")
        tokens.append(next(value for value in match.groups() if value))
        offset = match.end()
        if len(tokens) > 31:
            raise ValueError("Expression is too long")

    def parse(index: int, precedence: int = 0) -> tuple[Expression, int]:
        if index == len(tokens):
            raise ValueError("Expected a symbol")
        token = tokens[index]
        if token == "(":
            result, index = parse(index + 1)
            if index == len(tokens) or tokens[index] != ")":
                raise ValueError("Missing closing parenthesis")
        else:
            result = parse_instrument(token, market)
        index += 1
        priorities = {"+": 1, "-": 1, "*": 2, "/": 2}
        while index < len(tokens) and priorities.get(tokens[index], 0) > precedence:
            operator = tokens[index]
            right, index = parse(index + 1, priorities[operator])
            result = Operation(operator, result, right)
        return result, index

    result, offset = parse(0)
    if offset != len(tokens):
        raise ValueError("Unexpected symbol or operator")
    return result


def _timestamp(row: dict, market: Market, timeframe: Timeframe) -> int:
    if timeframe in CALENDAR:
        session = date.fromisoformat(row["trade_date"][:10])
        if timeframe == "1W":
            session -= timedelta(days=session.weekday())
        elif timeframe == "1M":
            session = session.replace(day=1)
        return int(datetime.combine(session, time(), UTC).timestamp()) * 1000
    if "timestamp" in row:
        return int(row["timestamp"])
    local = datetime.fromisoformat(row["trade_date"])
    if local.tzinfo is None:
        local = local.replace(tzinfo=timezone(timedelta(hours=8)))
    if market == "CN":
        local -= timedelta(minutes=CN_END_LABELED[timeframe])
    return int(local.timestamp()) * 1000


def normalize(rows: list[dict], market: Market, timeframe: Timeframe) -> list[OHLCVBar]:
    bars: dict[int, OHLCVBar] = {}
    for row in sorted(rows, key=lambda item: str(item.get("trade_date", ""))):
        try:
            stamp = _timestamp(row, market, timeframe)
            values = {key: float(row[key]) for key in ("open", "high", "low", "close", "volume")}
            if min(values[key] for key in ("open", "high", "low", "close")) <= 0:
                continue  # A halted or unavailable candle must not become a fictitious zero-price trade.
            bars[stamp] = OHLCVBar(timestamp=stamp, **values)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
    return [bars[stamp] for stamp in sorted(bars)]


class BaseMarketAdapter(ABC):
    timeframes: set[str]

    @abstractmethod
    async def fetch(self, symbol: str, timeframe: Timeframe, count: int) -> tuple[list[dict], str, str]:
        """Return provider rows, the price adjustment and the source name."""


class ChinaAdapter(BaseMarketAdapter):
    timeframes = set(PERIODS)

    async def fetch(self, symbol, timeframe, count):
        period = PERIODS[timeframe]
        if timeframe in CALENDAR:
            ticker = market_service._sina_symbol(symbol)
            rows = await hk_market_service.get_tencent_calendar_kline(ticker, period, count)
            if rows:
                return [{**row, "volume": row["volume"] * 100} for row in rows], rows[-1]["adjustment"], "tencent"
        try:
            rows = await market_service._eastmoney_kline(symbol, period, count)
            if rows:
                normalized = [{**row, "trade_date": row["day"], "volume": float(row["volume"]) * 100} for row in rows]
                return normalized, "forward", "eastmoney"
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            pass
        return await market_service.get_kline(symbol, period, count), "provider", "legacy_cache"


class HongKongAdapter(BaseMarketAdapter):
    timeframes = set(PERIODS)

    async def fetch(self, symbol, timeframe, count):
        period = PERIODS[timeframe]
        if timeframe in CALENDAR:
            rows = await hk_market_service.get_hk_kline(symbol, period, count)
            if rows:
                return rows, rows[-1].get("adjustment", "provider"), "tencent"
        return await us_market_service.get_us_kline(f"{int(symbol):04d}.HK", period, count), "unadjusted", "yahoo"


class USAdapter(BaseMarketAdapter):
    timeframes = set(PERIODS)

    async def fetch(self, symbol, timeframe, count):
        return await us_market_service.get_us_kline(symbol, PERIODS[timeframe], count), "unadjusted", "yahoo"


class CryptoAdapter(BaseMarketAdapter):
    timeframes = set(COINBASE_STEPS)

    async def fetch(self, symbol, timeframe, count):
        if symbol.endswith("-USDT"):
            return await binance_bars(symbol, timeframe, count), "unadjusted", "binance"
        try:
            rows = await self._coinbase(symbol, timeframe, count)
        except httpx.HTTPError:
            rows = []
        if rows:
            return rows, "unadjusted", "coinbase"
        return await us_market_service.get_us_kline(symbol, PERIODS[timeframe], count), "unadjusted", "yahoo"

    async def _coinbase(self, symbol: str, timeframe: Timeframe, count: int) -> list[dict]:
        step = COINBASE_STEPS[timeframe]
        end = int(datetime.now(UTC).timestamp()) // step * step
        rows = []
        async with httpx.AsyncClient(timeout=12) as client:
            while count:
                size = min(299, count)
                start = end - size * step
                response = await client.get(
                    f"https://api.exchange.coinbase.com/products/{symbol}/candles",
                    params={"granularity": step, "start": datetime.fromtimestamp(start, UTC).isoformat(),
                            "end": datetime.fromtimestamp(end, UTC).isoformat()},
                )
                if response.status_code == 404:
                    raise ValueError(f"Unknown Coinbase product: {symbol}")
                response.raise_for_status()
                rows.extend(
                    {"timestamp": stamp * 1000, "trade_date": datetime.fromtimestamp(stamp, UTC).date().isoformat(),
                     "low": low, "high": high, "open": opening, "close": close, "volume": volume}
                    for stamp, low, high, opening, close, volume in response.json() if start <= stamp < end
                )
                end, count = start, count - size
        return rows


ADAPTERS: dict[Market, BaseMarketAdapter] = {
    "CN": ChinaAdapter(), "HK": HongKongAdapter(), "US": USAdapter(), "CRYPTO": CryptoAdapter(),
}
SERIES_CACHE: OrderedDict[tuple[Instrument, Timeframe, int, Adjustment | None], tuple[float, list[OHLCVBar], str, str]] = OrderedDict()


async def binance_bars(symbol, timeframe, count):
    interval = timeframe.lower()
    async with httpx.AsyncClient(timeout=10) as client:
        result = await client.get("https://data-api.binance.vision/api/v3/klines", params={
            "symbol": symbol.replace("-", ""), "interval": interval, "limit": min(1_000, count),
        })
        result.raise_for_status()
    return [{"timestamp": row[0], "trade_date": datetime.fromtimestamp(row[0] / 1000, UTC).date().isoformat(),
             "open": row[1], "high": row[2], "low": row[3], "close": row[4], "volume": row[5], "taker_buy_volume": row[9]}
            for row in result.json()]


def _join(operator: str, left: list[OHLCVBar], right: list[OHLCVBar]) -> list[OHLCVBar]:
    other = {bar.timestamp: bar for bar in right}
    result = []
    for a in left:
        b = other.get(a.timestamp)
        if b is None or (operator == "/" and b.low <= 0 <= b.high):
            continue
        if operator == "+":
            opening, close, low, high = a.open + b.open, a.close + b.close, a.low + b.low, a.high + b.high
        elif operator == "-":
            opening, close, low, high = a.open - b.open, a.close - b.close, a.low - b.high, a.high - b.low
        else:
            if operator == "*":
                opening, close = a.open * b.open, a.close * b.close
                bounds = [x * y for x in (a.low, a.high) for y in (b.low, b.high)]
            else:
                opening, close = a.open / b.open, a.close / b.close
                bounds = [x / y for x in (a.low, a.high) for y in (b.low, b.high)]
            low, high = min(bounds), max(bounds)
        try:
            result.append(OHLCVBar(timestamp=a.timestamp, open=opening, close=close,
                                   low=min(low, opening, close), high=max(high, opening, close), volume=0))
        except ValidationError:
            continue
    return result


def _instruments(expression: Expression):
    if isinstance(expression, Instrument):
        yield expression
    else:
        yield from _instruments(expression.left)
        yield from _instruments(expression.right)


def series_markets(text: str, market: Market) -> tuple[Market, ...]:
    return tuple(sorted({instrument.market for instrument in _instruments(parse_expression(text, market))}))


def _evaluate(expression: Expression, data: dict[Instrument, list[OHLCVBar]]) -> list[OHLCVBar]:
    if isinstance(expression, Instrument):
        return data[expression]
    if expression.operator in {"-", "/"} and expression.left == expression.right:
        value = 0 if expression.operator == "-" else 1
        return [OHLCVBar(timestamp=bar.timestamp, open=value, high=value, low=value, close=value, volume=0)
                for bar in _evaluate(expression.left, data)
                if expression.operator == "-" or not bar.low <= 0 <= bar.high]
    return _join(expression.operator, _evaluate(expression.left, data), _evaluate(expression.right, data))


async def load_series(text: str, market: Market, timeframe: Timeframe, count: int,
                      include_indicators: bool = False, *, fresh: bool = False, adjustment: Adjustment | None = None) -> StandardOHLCV:
    expression = parse_expression(text, market)
    instruments = list(dict.fromkeys(_instruments(expression)))
    if len(instruments) > 4:
        raise ValueError("An expression can reference at most four symbols")
    for instrument in instruments:
        if timeframe not in ADAPTERS[instrument.market].timeframes:
            raise ValueError(f"{instrument.market} does not support {timeframe}")

    if adjustment and (not isinstance(expression, Instrument) or timeframe not in CALENDAR or expression.market == "CRYPTO"):
        raise ValueError("Explicit adjustment is available on stock calendar bars")

    async def fetch(instrument: Instrument):
        cache_key = (instrument, timeframe, count, adjustment)
        cached = SERIES_CACHE.get(cache_key)
        if not fresh and cached and monotonic() - cached[0] < 60:
            SERIES_CACHE.move_to_end(cache_key)
            return cached[1], cached[2], cached[3]
        if adjustment is None:
            rows, basis, source = await ADAPTERS[instrument.market].fetch(instrument.symbol, timeframe, count)
        elif instrument.market in {"CN", "HK"}:
            ticker = market_service._sina_symbol(instrument.symbol) if instrument.market == "CN" else f"hk{instrument.symbol}"
            rows = await hk_market_service.get_tencent_calendar_kline(
                ticker, PERIODS[timeframe], count, forward=adjustment == "forward")
            basis, source = rows[-1]["adjustment"] if rows else adjustment, "tencent"
            if basis != adjustment:
                raise MarketUnavailable("The selected price adjustment is unavailable")
            if instrument.market == "CN":
                rows = [{**row, "volume": row["volume"] * 100} for row in rows]
        else:
            rows = await us_market_service.get_us_kline(instrument.symbol, PERIODS[timeframe], count, forward=adjustment == "forward")
            basis, source = adjustment, "yahoo"
        bars = normalize(rows, instrument.market, timeframe)[-count:]
        if not bars:
            raise MarketUnavailable(f"No usable bars from the provider for {instrument.market}:{instrument.symbol}")
        SERIES_CACHE[cache_key] = (monotonic(), bars, basis, source)
        SERIES_CACHE.move_to_end(cache_key)
        if len(SERIES_CACHE) > 128:
            SERIES_CACHE.popitem(last=False)
        return bars, basis, source

    replies = await asyncio.gather(*(fetch(instrument) for instrument in instruments))
    bars = _evaluate(expression, {instrument: reply[0] for instrument, reply in zip(instruments, replies)})[-count:]
    breaks = []
    if not isinstance(expression, Instrument):
        from app.services.indicator_clock import bar_bounds

        markets = tuple(sorted({instrument.market for instrument in instruments}))
        aligned = [(bar, bounds) for bar in bars if (bounds := bar_bounds(markets, timeframe, bar.timestamp)) is not None]
        bars = [bar for bar, _ in aligned]
        step = 604_800_000 if timeframe == "1W" else 86_400_000
        if timeframe != "1M":
            breaks = [
                right.timestamp for (left, span), (right, _) in zip(aligned, aligned[1:])
                if right.timestamp > (left.timestamp + step if timeframe in CALENDAR else span[1])
            ]
    indicators = None
    if include_indicators and bars:
        rows = [bar.model_dump() for bar in bars]
        attach_all_indicators(rows)
        indicators = {
            key: [value if index >= start and isinstance(value := row.get(key), (float, int)) and math.isfinite(value) else None
                  for index, row in enumerate(rows)]
            for key, start in INDICATOR_WARMUP.items()
        }
    direct = isinstance(expression, Instrument)
    source = replies[0][2] if direct else "synthetic"
    if not direct:
        volume_unit = "none"
    elif source in {"coinbase", "binance"}:
        volume_unit = "base_asset"
    elif expression.market == "CRYPTO" or source == "legacy_cache":
        volume_unit = "provider"
    else:
        volume_unit = "shares"
    return StandardOHLCV(symbol=expression.symbol if direct else text.strip().upper(),
                        market=expression.market if direct else "SYNTHETIC",
                        timeframe=timeframe, bars=bars, adjustment=replies[0][1] if direct else "synthetic",
                         source=source, volume_unit=volume_unit, indicators=indicators, breaks=breaks)
