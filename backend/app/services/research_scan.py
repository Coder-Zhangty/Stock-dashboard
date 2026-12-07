"""Bounded streaming collection and causal factor evaluation."""
import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from io import StringIO
from time import time

import httpx
import numpy as np
import pandas as pd

from app.core.database import get_db
from app.schemas.research import ScanMatch, ScanRequest, ScanUpdate
from app.services import indicator_studio, market_service, research_store
from app.services.indicator_clock import MINUTES, bar_bounds, confirmed_bars, session
from app.services.indicator_engine import REGISTRY, compute_builtin, validate_params
from app.services.market_gateway import ADAPTERS, Instrument, load_series, parse_expression
from app.services.market_tensor import factors_on_tensor, tensor_factor

ACTIVE_SCANS = asyncio.Semaphore(4)
UNIVERSES: dict = {}


async def universe(request: ScanRequest) -> list[tuple[str, str, str]]:
    if request.pool == "custom":
        symbols = {}
        for item in request.symbols:
            instrument = parse_expression(item.symbol, item.market)
            if not isinstance(instrument, Instrument):
                raise ValueError("The scan universe accepts individual instruments")
            symbols[instrument.market, instrument.symbol] = instrument.symbol
        return [(market, symbol, name) for (market, symbol), name in symbols.items()]
    if request.pool == "cn_all":
        with get_db() as conn:
            rows = conn.execute("SELECT code, name FROM stock_list WHERE length(code)=6 ORDER BY code").fetchall()
        return [("CN", row["code"], row["name"]) for row in rows]
    cached = UNIVERSES.get(request.pool)
    if cached and time() - cached[0] < 86_400:
        return cached[1]
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": "Mozilla/5.0 TradeDashboard Research research@example.org"}) as client:
        if request.pool == "crypto_usd":
            reply = await client.get("https://api.exchange.coinbase.com/products")
            reply.raise_for_status()
            result = [("CRYPTO", row["id"], row["display_name"]) for row in reply.json()
                      if row["quote_currency"] == "USD" and row["status"] == "online" and not row.get("trading_disabled")]
        elif request.pool == "nasdaq100":
            reply = await client.get("https://finance.yahoo.com/quote/%5ENDX/components/", follow_redirects=True)
            reply.raise_for_status()
            text = unescape(reply.text).replace(r'\"', '"')
            components = re.search(r'"components":(\[\s*"[^]]+\])', text)
            symbols = json.loads(components[1]) if components else []
            if len(symbols) < 90:
                raise ValueError("Could not read the current Nasdaq-100 constituents")
            result = [("US", symbol.replace("-", "."), symbol) for symbol in dict.fromkeys(symbols)]
        else:
            reply = await client.get("https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", follow_redirects=True)
            reply.raise_for_status()
            frames = await asyncio.to_thread(pd.read_html, StringIO(reply.text))
            result = []
            for frame in frames:
                columns = {str(column).lower(): column for column in frame.columns}
                ticker = columns.get("symbol") or columns.get("ticker")
                name = columns.get("security") or columns.get("company")
                if ticker and name and len(frame) >= 90:
                    result = [("US", str(symbol).replace("-", "."), str(label)) for symbol, label in zip(frame[ticker], frame[name])]
                    break
            if not result:
                raise ValueError("Could not read the current index constituents")
    UNIVERSES[request.pool] = (time(), result)
    return result


def resolve_factors(request: ScanRequest, user_id: str | None):
    factors = []
    for factor in request.factors:
        custom = None
        if factor.indicator_id.startswith("ai_"):
            if not user_id:
                raise PermissionError("Sign in to scan with a saved indicator")
            custom = indicator_studio.get_saved(user_id, factor.indicator_id)
        manifest = custom.manifest if custom else REGISTRY.get(factor.indicator_id)
        if not manifest or manifest.indicator_id in {"confirmed_mtf", "intrabar_mtf"} or manifest.category not in {"Technicals", "My Scripts"}:
            raise ValueError("Choose an indicator using the scan timeframe")
        plot = next((plot for plot in manifest.plots if plot.id == factor.plot_id), None)
        strategy_signal = custom and custom.has_strategy and factor.plot_id in {"entry", "exit"}
        if not strategy_signal and (plot is None or plot.type in {"band", "segments", "zones"}):
            raise ValueError("Choose a numeric or Boolean output")
        marker = bool(strategy_signal or plot.type == "marker")
        if marker != (factor.operator in {"true", "false"}):
            raise ValueError("The comparison must match the selected output type")
        factors.append((factor, manifest, custom, validate_params(manifest, factor.params), marker))
    return factors


def latest_expected_close(market, timeframe, cutoff):
    day = datetime.fromtimestamp(cutoff / 1_000, timezone.utc).date()
    for offset in range(8):
        segments = session(market, day - timedelta(days=offset))
        if timeframe == "1D":
            if segments and segments[-1][1] <= cutoff:
                return segments[-1][1]
        else:
            step = MINUTES[timeframe] * 60_000
            for start, end in reversed(segments):
                if end <= cutoff:
                    return end
                if start + step <= cutoff:
                    return start + (cutoff - start) // step * step
    return None


def builtin_matrix(factors, histories):
    return factors_on_tensor(factors, histories)


def match_tensor(snapshot, members, timeframe, factors, cutoff, as_of, freshness, oldest_bar, expected=None):
    sizes = np.count_nonzero(snapshot.closes <= cutoff, axis=1).astype(np.int32)
    if not np.any(sizes):
        return [], len(members)
    rows = np.arange(len(members))
    confirmed_at = snapshot.closes[rows, np.maximum(0, sizes - 1)]
    age_sensitive = np.asarray([timeframe == "1D" or market == "CRYPTO" for market, _, _ in members])
    eligible = ((sizes > 0) & (snapshot.fetched_at >= as_of - freshness) & (snapshot.fetched_at <= as_of)
                 & (~age_sensitive | (confirmed_at >= as_of - oldest_bar)))
    if expected is not None:
        eligible &= confirmed_at >= np.asarray([expected[market] or 0 for market, _, _ in members])
    unavailable = len(members) - int(eligible.sum())
    sizes[~eligible] = 0
    matrix = factors_on_tensor(factors, tensor=snapshot.tensor, lengths=sizes)
    readings = []
    comparisons = {"gt": np.greater, "gte": np.greater_equal, "lt": np.less, "lte": np.less_equal,
                   "true": np.not_equal, "false": np.equal}
    for factor, manifest, _, params, marker in factors:
        values = matrix[manifest.indicator_id, tuple(sorted(params.items()))][factor.plot_id]
        known = np.isfinite(values)
        if manifest.needs_volume:
            known &= snapshot.traded_volume
        unavailable += int((eligible & ~known).sum())
        eligible &= known & comparisons[factor.operator](values, 0 if marker else factor.threshold)
        readings.append((values, bool if marker else float))
    return [
        ScanMatch(market=members[row][0], symbol=members[row][1], name=members[row][2], confirmed_at=int(confirmed_at[row]),
                  values=[convert(series[row]) for series, convert in readings])
        for row in np.flatnonzero(eligible)
    ], unavailable


def scan_resident_tensor(members, timeframe, factors, cutoff, as_of, freshness, oldest_bar, expected=None):
    # A provider snapshot may update a row in place; keep it stable for the compiled scan.
    with research_store.LOCK:
        snapshot = research_store.get_tensor([(market, symbol) for market, symbol, _ in members], timeframe)
        return match_tensor(snapshot, members, timeframe, factors, cutoff, as_of, freshness, oldest_bar, expected)


async def factor_readings(history, factors, matrix, index):
    computed = {}
    for factor, manifest, custom, params, marker in factors:
        if manifest.needs_volume and history.volume_unit not in {"shares", "base_asset"}:
            yield None, None
            continue
        key = (manifest.indicator_id, tuple(sorted(params.items())))
        if key in matrix:
            value = matrix[key][factor.plot_id][index]
        else:
            if key not in computed:
                computed[key] = (await indicator_studio.evaluate_definition(custom, history, params) if custom
                                 else await asyncio.to_thread(compute_builtin, manifest.indicator_id, history, params))
            plot = computed[key].get(factor.plot_id)
            value = plot[-1] if plot is not None and len(plot) else None
        if value is None or not np.isfinite(value):
            yield None, None
            continue
        if marker:
            value = bool(value)
        else:
            value = float(value)
        op, target = factor.operator, factor.threshold
        matched = {"gt": value > target, "gte": value >= target, "lt": value < target, "lte": value <= target,
                   "true": value is True, "false": value is False}[op]
        yield value, matched


async def factor_match(history, factors, matrix, index):
    values = []
    async for value, matched in factor_readings(history, factors, matrix, index):
        if matched is None:
            return None
        if not matched:
            return False
        values.append(value)
    return values


async def scan(request: ScanRequest, user_id: str | None, *, members=None, as_of=None):
    factors = resolve_factors(request, user_id)
    async with ACTIVE_SCANS:
        fixed_snapshot = as_of is not None
        members = await universe(request) if members is None else members
        total = len(members)
        if not total:
            raise ValueError("No instruments available in the selected universe")
        as_of = int(time() * 1000) if as_of is None else as_of
        cutoff = as_of - 60_000
        expected = {market: latest_expected_close(market, request.timeframe, cutoff) for market in {row[0] for row in members}}
        freshness = 90 * 60_000 if request.timeframe == "1D" else 10 * 60_000
        oldest_bar = 5 * 86_400_000 if request.timeframe == "1D" else 30 * 60_000
        processed = unavailable = 0
        yield ScanUpdate(status="running", total=total, processed=0, unavailable=0, matches=[])
        if not request.refresh_missing and not request.min_float_cap_cny and all(map(tensor_factor, factors)):
            matches, unavailable = await asyncio.to_thread(scan_resident_tensor, members, request.timeframe, factors,
                                                            cutoff, as_of, freshness, oldest_bar, expected if fixed_snapshot else None)
            for offset in range(0, len(matches), 512):
                yield ScanUpdate(status="running", total=total, processed=total, unavailable=unavailable,
                                 matches=matches[offset:offset + 512])
            yield ScanUpdate(status="done", total=total, processed=total, unavailable=unavailable, matches=[])
            return
        network = asyncio.Semaphore(6)

        async def fetch(market, symbol):
            if request.timeframe not in ADAPTERS[market].timeframes:
                return None
            async with network:
                try:
                    async with asyncio.timeout(20):
                        history = await load_series(symbol, market, request.timeframe, 500, fresh=True)
                        # Never persist the current, incomplete candle as a confirmed observation.
                        closed = confirmed_bars(history, (market,), cutoff)
                        return history.model_copy(update={"bars": [bar for bar, _ in closed]}) if closed else None
                except (ValueError, RuntimeError, httpx.HTTPError, TimeoutError):
                    return None

        # Warm cache scans use a larger contiguous batch. Network fetches stay bounded and progressive.
        chunk = 48 if request.refresh_missing or request.min_float_cap_cny else 512
        for offset in range(0, total, chunk):
            batch = members[offset:offset + chunk]
            keys = [(market, symbol) for market, symbol, _ in batch]
            stored = await asyncio.to_thread(research_store.get, keys, request.timeframe, as_of - freshness, as_of)
            if request.refresh_missing:
                missing = []
                for key in keys:
                    market, _ = key
                    series = stored.get(key)
                    bounds = bar_bounds((market,), request.timeframe, series.bars[-1].timestamp) if series else None
                    if not bounds or expected[market] and bounds[1] < expected[market]:
                        missing.append(key)
                fresh = [item for item in await asyncio.gather(*(fetch(m, s) for m, s in missing)) if item is not None]
                if fresh:
                    await asyncio.to_thread(research_store.put, fresh, as_of)
                    stored.update({(item.market, item.symbol): item for item in fresh})
            quotes = {}
            if request.min_float_cap_cny and any(market == "CN" for market, _ in keys):
                quotes = await market_service.batch_quotes([symbol for market, symbol in keys if market == "CN"])
            eligible = []
            for market, symbol, name in batch:
                series = stored.get((market, symbol))
                closed = confirmed_bars(series, (market,), cutoff) if series else []
                if not closed or (fixed_snapshot and expected[market] and closed[-1][1][1] < expected[market]) or (as_of - closed[-1][1][1] > oldest_bar
                                  and (request.timeframe == "1D" or market == "CRYPTO")):
                    unavailable += 1
                    continue
                if request.min_float_cap_cny:
                    cap = quotes.get(symbol, {}).get("circulating_market_cap", 0) if market == "CN" else 0
                    if not cap:
                        unavailable += 1
                        continue
                    if cap * 100_000_000 < request.min_float_cap_cny:
                        continue
                eligible.append((series.model_copy(update={"bars": [bar for bar, _ in closed]}), name, closed[-1][1][1]))
            matrix = await asyncio.to_thread(builtin_matrix, factors, [item[0] for item in eligible])

            workers = asyncio.Semaphore(3)

            async def compute(index, item):
                history, name, confirmed_at = item
                try:
                    async with workers:
                        result = await factor_match(history, factors, matrix, index)
                except (ValueError, RuntimeError, KeyError, IndexError, TypeError, ArithmeticError):
                    return None
                if not result:
                    return result
                return ScanMatch(market=history.market, symbol=history.symbol, name=name, confirmed_at=confirmed_at, values=result)

            outputs = await asyncio.gather(*(compute(index, item) for index, item in enumerate(eligible)))
            unavailable += sum(item is None for item in outputs)
            processed += len(batch)
            matches = [item for item in outputs if isinstance(item, ScanMatch)]
            yield ScanUpdate(status="running", total=total, processed=processed, unavailable=unavailable, matches=matches)
        yield ScanUpdate(status="done", total=total, processed=processed, unavailable=unavailable, matches=[])
