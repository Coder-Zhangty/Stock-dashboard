"""Align observed aggressor trades or labelled one-minute estimates to confirmed chart bars."""
import asyncio
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from time import time

import httpx
import numpy as np

from app.core.config import settings
from app.schemas.microstructure import FlowBar, FlowPoint, OrderFlow
from app.services import us_market_service
from app.services.indicator_clock import confirmed_bars
from app.services.market_gateway import Instrument, binance_bars, load_series, parse_expression

CACHE = {}


async def coinbase_trades(symbol):
    rows = []
    after = None
    async with httpx.AsyncClient(timeout=8) as client:
        for _ in range(18):
            params = {"limit": 1000} | ({"after": after} if after else {})
            response = await client.get(f"https://api.exchange.coinbase.com/products/{symbol}/trades", params=params)
            response.raise_for_status()
            rows.extend(response.json())
            next_after = response.headers.get("cb-after")
            if not next_after or next_after == after:
                break
            after = next_after
    grouped = {}
    for trade in {row["trade_id"]: row for row in rows}.values():
        stamp = int(datetime.fromisoformat(trade["time"].replace("Z", "+00:00")).timestamp() * 1_000)
        price, size = float(trade["price"]), float(trade["size"])
        key = (stamp // 15_000 * 15_000, price)
        sides = grouped.setdefault(key, [0, 0])
        sides[trade["side"] == "buy"] += size  # The endpoint reports the maker's side.
    return [FlowPoint(timestamp=stamp, price=price, buy_vol=sides[0], sell_vol=sides[1])
            for (stamp, price), sides in sorted(grouped.items())]


async def binance_trades(symbol):
    async with httpx.AsyncClient(timeout=9) as client:
        response = await client.get("https://data-api.binance.vision/api/v3/aggTrades",
                                    params={"symbol": symbol.replace("-", ""), "limit": 1000})
        response.raise_for_status()
    return [FlowPoint(timestamp=row["T"], price=float(row["p"]), buy_vol=0 if row["m"] else float(row["q"]),
                      sell_vol=float(row["q"]) if row["m"] else 0) for row in response.json()]


async def alpaca_trades(symbol, end):
    headers = {"APCA-API-KEY-ID": settings.alpaca_data_key, "APCA-API-SECRET-KEY": settings.alpaca_data_secret}
    end_time = datetime.fromtimestamp(end / 1000, timezone.utc)
    start = end_time - timedelta(hours=8)
    async with httpx.AsyncClient(timeout=12, headers=headers) as client:
        async def fetch(kind):
            rows = []
            token = None
            for _ in range(4):
                params = {"symbols": symbol, "feed": "iex", "start": start.isoformat(), "end": end_time.isoformat(),
                          "limit": 10_000, "sort": "desc"} | ({"page_token": token} if token else {})
                response = await client.get(f"https://data.alpaca.markets/v2/stocks/{kind}", params=params)
                response.raise_for_status()
                value = response.json()
                rows.extend((value.get(kind) or {}).get(symbol, []))
                token = value.get("next_page_token")
                if not token:
                    break
            return sorted(rows, key=lambda record: record["t"])

        trades, quotes = await asyncio.gather(fetch("trades"), fetch("quotes"))
    points = []
    quote_times = [row["t"] for row in quotes]
    last_price = None
    for trade in trades:
        idx = bisect_right(quote_times, trade["t"]) - 1
        price, size = trade["p"], trade["s"]
        if idx < 0:
            continue
        quote = quotes[idx]
        bid, ask = quote["bp"], quote["ap"]
        if not 0 < bid < ask:
            continue
        middle = (bid + ask) / 2
        direction = 1 if price > middle else 0 if price < middle else .5
        if direction == .5 and last_price is not None and price != last_price:
            direction = 1 if price > last_price else 0
        last_price = price
        stamp = int(datetime.fromisoformat(trade["t"].replace("Z", "+00:00")).timestamp() * 1000)
        points.append(FlowPoint(timestamp=stamp, price=price, buy_vol=size * direction, sell_vol=size * (1 - direction)))
    return points[-10_000:]


async def minute_points(market, symbol):
    if market == "CRYPTO" and symbol.endswith("-USDT"):
        candles = await binance_bars(symbol, "1m", 1000)
        return [FlowPoint(timestamp=bar["timestamp"], price=bar["close"], buy_vol=bar["taker_buy_volume"],
                          sell_vol=max(0, float(bar["volume"]) - float(bar["taker_buy_volume"])))
                for bar in candles if float(bar["volume"]) > 0 and float(bar["close"]) > 0]
    elif market == "CRYPTO":
        end = int(time()) // 60 * 60
        candles = []
        async with httpx.AsyncClient(timeout=12) as client:
            for _ in range(3):
                start = end - 299 * 60
                result = await client.get(f"https://api.exchange.coinbase.com/products/{symbol}/candles", params={
                    "granularity": 60, "start": datetime.fromtimestamp(start, timezone.utc).isoformat(),
                    "end": datetime.fromtimestamp(end, timezone.utc).isoformat(),
                })
                result.raise_for_status()
                candles.extend({"timestamp": ts * 1000, "open": op, "high": hi, "low": lo, "close": close, "volume": volume}
                               for ts, lo, hi, op, close, volume in result.json() if start <= ts < end)
                end = start
    else:
        ticker = symbol.replace(".", "-") if market == "US" else symbol
        if market == "HK":
            ticker = f"{int(symbol):04d}.HK"
        elif market == "CN":
            ticker = f"{symbol}.{'SS' if symbol.startswith('6') else 'SZ'}"
        candles = await us_market_service.get_us_kline(ticker, "1min", 1950)
    result = []
    for bar in sorted(candles, key=lambda item: item["timestamp"]):
        if bar["close"] <= 0 or bar["volume"] <= 0:
            continue
        spread = bar["high"] - bar["low"]
        fraction = float(np.clip((bar["close"] - bar["low"]) / spread, 0, 1)) if spread > 0 else .5
        result.append(FlowPoint(timestamp=bar["timestamp"], price=bar["close"], buy_vol=bar["volume"] * fraction,
                                sell_vol=bar["volume"] * (1 - fraction)))
    return result


def align_flow(history, observations, as_of, lookback=12):
    windows = confirmed_bars(history, (history.market,), as_of)
    openings = [bounds[0] for _, bounds in windows]
    sums = {}
    points = []
    for point in observations:
        idx = bisect_right(openings, point.timestamp) - 1
        if idx >= 0 and point.timestamp < windows[idx][1][1]:
            total = sums.setdefault(idx, [0, 0])
            total[0] += point.buy_vol
            total[1] += point.sell_vol
            points.append(point.model_copy(update={"bar_timestamp": windows[idx][0].timestamp}))
    result = []
    cumulative = 0.0
    previous = []
    last = -2
    for idx, sides in sorted(sums.items()):
        if idx != last + 1:
            previous = []
        last = idx
        bar = windows[idx][0]
        delta = sides[0] - sides[1]
        cumulative += delta
        divergence = None
        if len(previous) >= lookback:
            window = previous[-lookback:]
            highest = max(window, key=lambda row: row[0].high)
            lowest = min(window, key=lambda row: row[0].low)
            if bar.high > highest[0].high and cumulative < highest[1]:
                divergence = "bearish"
            elif bar.low < lowest[0].low and cumulative > lowest[1]:
                divergence = "bullish"
        previous.append((bar, cumulative))
        result.append(FlowBar(timestamp=bar.timestamp, buy_vol=sides[0], sell_vol=sides[1], delta=delta,
                              cvd=cumulative, divergence=divergence))
    return result, points, len(windows)


async def flow(market, symbol, timeframe, prefer_ticks, as_of=None):
    parsed = parse_expression(symbol, market)
    if not isinstance(parsed, Instrument):
        raise ValueError("Order flow requires a single instrument")
    market, symbol = parsed.market, parsed.symbol
    now = int(time() * 1000)
    cutoff = now - (2_000 if market == "CRYPTO" else 60_000)
    if as_of is not None:
        cutoff = min(cutoff, as_of)
    key = market, symbol, timeframe, prefer_ticks, as_of
    hit = CACHE.get(key)
    if hit and now - hit[0] < 45_000:
        return hit[1]
    ticks = prefer_ticks and market == "CRYPTO"
    iex = prefer_ticks and market == "US" and settings.alpaca_data_key and settings.alpaca_data_secret
    binance = symbol.endswith("-USDT") and market == "CRYPTO"
    points_task = ((binance_trades(symbol) if binance else coinbase_trades(symbol)) if ticks else
                   alpaca_trades(symbol, cutoff) if iex else minute_points(market, symbol))
    history, points = await asyncio.gather(load_series(symbol, market, timeframe, 390), points_task)
    rows, selected, total = align_flow(history, points, cutoff)
    source = ("Binance trades" if binance else "Coinbase trades") if ticks else (
        "Alpaca IEX quotes + trades" if iex else "Binance 1m" if binance else "Coinbase 1m" if market == "CRYPTO" else "Yahoo Finance 1m")
    method = "aggressor" if ticks else "quote_estimate" if iex else "minute_taker" if binance else "minute_estimate"
    answer = OrderFlow(market=market, symbol=symbol, timeframe=timeframe, source=source,
                       method=method, partial=len(rows) < total or bool(ticks or iex), bars=rows,
                       points=selected[-10_000:])
    if len(CACHE) >= 48:
        CACHE.pop(next(iter(CACHE)))
    CACHE[key] = now, answer
    return answer
