"""Exact DTW on a cosine shortlist of non-overlapping confirmed historical paths."""
import asyncio
import heapq
from time import time

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from app.schemas.microstructure import AnalogHorizon, AnalogMatch, ConePoint, PatternMatching
from app.services import research_store
from app.services.indicator_clock import bar_bounds, confirmed_bars
from app.services.market_gateway import Instrument, load_series, parse_expression

HORIZON = 20
REFERENCE = {"US": ["SPY", "QQQ", "IWM", "DIA"], "CN": ["600519", "000001", "300750"],
             "HK": ["00700", "09988", "03690"], "CRYPTO": ["BTC-USD", "ETH-USD", "SOL-USD"]}
SLOTS = asyncio.Semaphore(2)


def features(values):
    close, high, low, volume = (values[..., index] for index in range(4))
    prices = np.log(np.maximum(close, 1e-10))
    path = prices - prices[..., :1]
    ranges = np.log(np.maximum(high, 1e-10) / np.maximum(low, 1e-10))
    activity = np.log1p(np.maximum(volume, 0))
    activity = activity - activity.mean(axis=-1, keepdims=True)
    # Keep the direction of the price path; normalize its magnitude separately from volatility and volume.
    def scale(x, floor):
        return x / np.maximum(np.sqrt(np.mean(x * x, axis=-1, keepdims=True)), floor)
    return np.stack((scale(path, .001), scale(ranges, .001) * .45, scale(activity, .1) * .25), axis=-1)


def dtw(left, right, width):
    n = len(left)
    costs = np.sum((left[:, None] - right[None, :]) ** 2, axis=-1)
    old = np.full(n + 1, np.inf)
    old[0] = 0
    for i in range(1, n + 1):
        current = np.full(n + 1, np.inf)
        for j in range(max(1, i - width), min(n, i + width) + 1):
            current[j] = costs[i - 1, j - 1] + min(old[j], current[j - 1], old[j - 1])
        old = current
    return float(np.sqrt(old[-1] / n))


def collect_rows(history):
    return [(bar.timestamp, bounds[0], bounds[1], bar.close, bar.high, bar.low, bar.volume) for bar, bounds in history]


def search(query, samples, lookback, top_k, *, oldest=None, history_years=None):
    observed = collect_rows(query)
    observed = observed[-lookback:]
    first_open = observed[0][1]
    last_price = observed[-1][3]
    reference = features(np.array(observed)[:, 3:])
    reference_vector = reference.ravel()
    reference_norm = max(np.linalg.norm(reference_vector), 1e-10)
    shortlist = []
    sequence = 0
    scanned = 0
    earliest = None
    for market, symbol, bars in samples:
        # Both candidate windows and their full outcome must end before the current pattern opens.
        rows = [row for row in bars if row[2] <= first_open and row[3] > 0 and (oldest is None or row[1] >= oldest)]
        if len(rows) < lookback + HORIZON:
            continue
        scanned += 1
        earliest = rows[0][1] if earliest is None else min(earliest, rows[0][1])
        raw = np.array(rows)
        batch = sliding_window_view(raw[:, 3:], lookback + HORIZON, axis=0).transpose(0, 2, 1)
        vectors = features(batch[:, :lookback]).reshape(len(batch), -1)
        cosine = np.sum(vectors * reference_vector, axis=1) / (np.maximum(np.linalg.norm(vectors, axis=1), 1e-10) * reference_norm)
        # Per-instrument shortlist prevents clusters of almost identical windows dominating the rerank.
        blocked_until = np.zeros(len(batch), dtype=bool)
        candidates = 0
        for index in np.argsort(-cosine, kind="stable"):
            if blocked_until[index]:
                continue
            blocked_until[max(0, index - lookback // 2):index + lookback // 2 + 1] = True
            candidates += 1
            if candidates > max(30, top_k * 3):
                break
            score = float(cosine[index])
            if len(shortlist) >= 480 and score <= shortlist[0][0]:
                continue
            item = (score, sequence, market, symbol, raw[index:index + lookback + HORIZON].copy())
            sequence += 1
            if len(shortlist) < 480:
                heapq.heappush(shortlist, item)
            else:
                heapq.heapreplace(shortlist, item)
    ranked = []
    for cosine, order, market, symbol, block in shortlist:
        distance = dtw(reference, features(block[:lookback, 3:]), max(2, lookback // 6))
        score = .45 * (cosine + 1) / 2 + .55 / (1 + distance)
        ranked.append((score, order, market, symbol, block))
    accepted = []
    matches, paths = [], []
    for score, _, market, symbol, block in sorted(ranked, key=lambda item: (-item[0], item[1])):
        start, end = int(block[0, 1]), int(block[-1, 2])
        if any(start < b and end > a for a, b in accepted):
            continue
        accepted.append((start, end))
        path = block[lookback:, 3] / block[lookback - 1, 3] - 1
        matches.append(AnalogMatch(market=market, symbol=symbol, start=int(block[0, 0]), end=int(block[lookback - 1, 0]),
                                  outcome_end=int(block[-1, 2]), similarity=score, forward_return=float(path[-1])))
        paths.append(path)
        if len(matches) >= top_k:
            break
    cone, horizons = [], []
    if paths:
        data = np.array(paths)
        quartiles = np.percentile(last_price * (1 + data), [25, 50, 75], axis=0)
        cone = [ConePoint(step=i + 1, p25=q[0], p50_median=q[1], p75=q[2]) for i, q in enumerate(quartiles.T)]
        horizons = [AnalogHorizon(forward_bars=i, win_rate_forward=float(np.mean(data[:, i - 1] > 0)),
                                  median_return=float(np.median(data[:, i - 1]))) for i in (5, 10, 20)]
    return PatternMatching(lookback_bars=lookback, top_matches_count=len(matches), universe_size=scanned,
                           query_end=observed[-1][0], last_price=last_price, projection_cone=cone, horizons=horizons, matches=matches,
                           earliest_sample=earliest, requested_history_years=history_years)


def cached_history(timeframe, before, omit):
    for market, symbol, rows in research_store.historical_rows(timeframe, before):
        if (market, symbol) in omit:
            continue
        # Store contains confirmed snapshots. Recheck the bar clock for older cached data and the comparison bound.
        closed = []
        for stamp, close, high, low, volume in rows:
            bounds = bar_bounds((market,), timeframe, stamp)
            if bounds and bounds[1] <= before:
                closed.append((stamp, *bounds, close, high, low, volume))
        yield market, symbol, closed


async def find_analogs(request):
    item = parse_expression(request.symbol, request.market)
    if not isinstance(item, Instrument):
        raise ValueError("Pattern search requires one instrument")
    now = int(time() * 1000) - 60_000
    cutoff = min(now, request.as_of) if request.as_of else now
    async with SLOTS:
        count = 2_500 if item.market == "US" and request.timeframe == "1D" else 500
        base = await load_series(item.symbol, item.market, request.timeframe, count, adjustment=request.adjustment)
        query = [row for row in confirmed_bars(base, (item.market,), cutoff) if row[0].close > 0]
        if len(query) < request.lookback_bars:
            raise ValueError("Not enough confirmed bars for this lookback")
        before = query[-request.lookback_bars][1][0]
        references = [symbol for symbol in REFERENCE[item.market] if symbol != item.symbol]
        extra = await asyncio.gather(*(load_series(symbol, item.market, request.timeframe, count) for symbol in references),
                                     return_exceptions=True)
        fresh = [base, *(series for series in extra if not isinstance(series, Exception))]
        omit = {(series.market, series.symbol) for series in fresh}

        def calculate():
            reference = [(series.market, series.symbol, collect_rows(confirmed_bars(series, (series.market,), before))) for series in fresh]
            def samples():
                yield from reference
                yield from cached_history(request.timeframe, before, omit)
            oldest = cutoff - request.history_years * 36525 * 864_000 if request.history_years else None
            return search(query, samples(), request.lookback_bars, request.top_k, oldest=oldest, history_years=request.history_years)

        return await asyncio.to_thread(calculate)
