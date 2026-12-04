"""Server-owned, time-aligned facts for the research report."""
import asyncio
import math
from statistics import mean
from time import time

import httpx

from app.schemas.indicator import BandValue, IndicatorCalculation, StructureValue
from app.schemas.research_report import DeterministicFactSheet, IndicatorFacts, NumericAnchor, PatternFact, PlotFacts, PriceSummary, SignalEvent, StructuralLevels
from app.services import indicator_studio, knowledge_patterns as patterns, ta
from app.services.indicator_catalog import frame_for
from app.services.indicator_clock import MINUTES, bar_bounds, missing_open
from app.services.indicator_engine import calculate, REGISTRY, validate_params
from app.services.indicator_structures import swing_levels
from app.services.market_gateway import MarketUnavailable, load_series, series_markets

SLOTS = asyncio.Semaphore(4)
BUCKETS = 200
AVERAGES = {"ma", "talib_sma", "talib_ema", "talib_wma", "talib_kama", "talib_dema", "talib_tema", "pta_sma", "pta_ema"}


def bar_status(bounds, stamp):
    if bounds is None or bounds[0] > stamp:
        return "UNVERIFIED"
    return "CONFIRMED_CLOSED" if bounds[1] <= stamp else "PENDING_CLOSE"


def profile_levels(bars, grid=None):
    """The same price buckets, proportional overlaps and value-area expansion as the chart."""
    if not bars:
        return None
    whole = grid if grid is not None else bars
    low, high = min(bar.low for bar in whole), max(bar.high for bar in whole)
    width = (high - low) / BUCKETS if high > low else max(abs(high) * .00001, 1e-8)
    start = low if high > low else low - width * (BUCKETS // 2 + .5)
    bins = [0.] * BUCKETS
    for bar in bars:
        if bar.volume <= 0:
            continue
        first = max(0, min(BUCKETS - 1, int((bar.low - start) // width)))
        last = max(first, min(BUCKETS - 1, int((bar.high - start) // width)))
        if first == last:
            bins[first] += bar.volume
        else:
            for index in range(first, last + 1):
                a = max(bar.low, start + index * width)
                b = min(bar.high, start + (index + 1) * width)
                bins[index] += (b - a) / (bar.high - bar.low) * bar.volume
    total, peak = sum(bins), max(bins)
    if total <= 0:
        return None
    epsilon = peak * 1e-11
    poc = next(i for i, y in enumerate(bins) if peak - y <= epsilon)
    first = next(i for i, y in enumerate(bins) if y > epsilon)
    last = max(i for i, y in enumerate(bins) if y > epsilon)
    lower = upper = poc
    represented = bins[poc]
    while represented + total * 1e-12 < total * .7 and (lower > first or upper < last):
        if upper < last and (lower == first or bins[upper + 1] + epsilon >= bins[lower - 1]):
            upper += 1
            represented += bins[upper]
        else:
            lower -= 1
            represented += bins[lower]
    return start + (poc + .5) * width, start + (upper + 1) * width, start + lower * width


def slope(values):
    if len(values) < 2 or any(value is None for value in values[-2:]):
        return "UNAVAILABLE"
    old, value = values[-2:]
    if math.isclose(value, old, rel_tol=1e-10, abs_tol=1e-10):
        return "FLAT"
    previous = values[-3] if len(values) >= 3 else None
    if value > old:
        return "TURNING_UP" if previous is not None and previous > old else "RISING"
    return "TURNING_DOWN" if previous is not None and previous < old else "FALLING"


async def _study(user, request, study, series, cutoff):
    async with SLOTS:
        async with asyncio.timeout(35):
            if study.indicator_id.startswith("ai_"):
                definition = await asyncio.to_thread(indicator_studio.get_saved, user.id, study.indicator_id)
                params = validate_params(definition.manifest, study.params)
                outputs = await indicator_studio.evaluate_definition(definition, series, params)
                return params, indicator_studio._payload(definition, series.bars, outputs)
            entry = REGISTRY.get(study.indicator_id)
            if entry is None:
                raise ValueError("Unknown indicator ID")
            config = IndicatorCalculation(indicator_id=study.indicator_id, symbol=request.symbol, market=request.market,
                                          timeframe=request.timeframe, adjustment=request.adjustment, count=500, params=study.params)
            params = validate_params(entry, study.params)
            return params, await calculate(config, base=series, as_of=cutoff)


def _build(request, series, markets, bounds, results, cutoff, excluded=0):
    bars = series.bars
    latest = bars[-1]
    statuses = {bar.timestamp: bar_status(span, cutoff) for bar, span in zip(bars, bounds, strict=True)}
    confirmed = [bar for bar in bars if statuses[bar.timestamp] == "CONFIRMED_CLOSED"]
    last_confirmed = confirmed[-1].timestamp if confirmed else None
    stamps = [bar.timestamp for bar in bars[-5:]]
    anchors = {}
    gaps = []
    if excluded:
        gaps.append("excluded_off_session_rows")
    if not confirmed:
        gaps.append("no_confirmed_bars")
    if statuses[latest.timestamp] == "UNVERIFIED":
        gaps.append("calendar_confirmation_unavailable")
    recent = [span for span in bounds[-21:] if span is not None]
    if any(missing_open(markets, series.timeframe, left[1], right[0]) for left, right in zip(recent, recent[1:])):
        gaps.append("missing_market_bars")
    if len(bars) < 21:
        gaps.append("insufficient_volume_baseline")
    if request.visible and request.visible[0] < bars[0].timestamp:
        gaps.append("visible_history_truncated")

    def anchor(id_, label, value, timestamp, source=series.source, *, group=None, trigger=None):
        anchors[id_] = NumericAnchor(id=id_, label=label, value=value, timestamp=timestamp,
                                    status=statuses[timestamp], source=source, comparison_group=group,
                                    invalidation_trigger=trigger)
        return id_

    usable_volume = series.volume_unit in {"shares", "base_asset"}
    if not usable_volume:
        gaps.append("volume_unit_unverified")
    previous_volume = mean(bar.volume for bar in bars[-21:-1]) if len(bars) >= 21 and usable_volume else None
    if previous_volume == 0:
        gaps.append("zero_volume_baseline")
    ratio = latest.volume / previous_volume if previous_volume else None
    summary = PriceSummary(open=latest.open, high=latest.high, low=latest.low, close=latest.close,
                           volume=latest.volume if usable_volume else None, average_volume_20=previous_volume, volume_ratio_20=ratio)
    for key, value in summary.model_dump().items():
        if value is not None:
            group = "volume_ratio" if key == "volume_ratio_20" else "volume" if "volume" in key else "price"
            timestamp = bars[-2].timestamp if key == "average_volume_20" else latest.timestamp
            anchor(f"price.{key}", key, value, timestamp, group=group)
    for bar in bars[-5:]:
        anchor(f"close.{bar.timestamp}", "Close", bar.close, bar.timestamp, group="price")

    structural = StructuralLevels()
    closed_history = series.model_copy(update={"bars": confirmed})
    pivot_slots = {"support": [], "resistance": []}
    if len(confirmed) >= 7:
        structs = swing_levels(frame_for(closed_history), {"width": 3})
        for key, direction in (("support", "bullish"), ("resistance", "bearish")):
            pivot_slots[key] = [i for i, hit in enumerate(structs[direction]) if hit]
            candidates = []
            for i in pivot_slots[key]:
                price = float(structs[key].iloc[i])
                if (key == "support" and price <= latest.close) or (key == "resistance" and price >= latest.close):
                    candidates.append((price, i))
            if candidates:
                price, confirmed_i = (max if key == "support" else min)(candidates, key=lambda item: item[0])
                setattr(structural, f"nearest_{key}", price)
                trigger = "CLOSE_BELOW" if key == "support" else "CLOSE_ABOVE"
                anchor(f"level.{key}", f"Confirmed swing {key}", price, confirmed[confirmed_i].timestamp,
                       "confirmed_swing_3", group="price", trigger=trigger)
    if usable_volume and confirmed:
        selected = [bar for bar in confirmed if request.visible[0] <= bar.timestamp <= request.visible[1]] if request.visible else confirmed[-120:]
        if selected and (profile := profile_levels(selected, confirmed)):
            structural.vpvr_poc, structural.vpvr_vah, structural.vpvr_val = profile
            structural.profile_method = "bar_estimate"
            structural.profile_window = (selected[0].timestamp, selected[-1].timestamp)
            for key, value in zip(("poc", "vah", "val"), profile, strict=True):
                anchor(f"level.{key}", f"VPVR {key.upper()} (OHLCV estimate)", value, selected[-1].timestamp,
                       "ohlcv_volume_overlap", group="price")
        else:
            gaps.append("no_confirmed_profile_in_visible_range")

    candles = [patterns.Candle(bar.open, bar.high, bar.low, bar.close, bar.volume) for bar in bars]
    rsi = ta.rsi(ta.series([bar.close for bar in bars]), 14)
    known_patterns = []
    for idx in range(max(20, len(bars) - 5), len(bars)):
        timestamp = bars[idx].timestamp
        phase = statuses[timestamp]
        if phase == "UNVERIFIED":
            continue
        for card, pattern, context, stop, vol in patterns.detect(candles[:idx + 1], use_volume=usable_volume,
                                                                  rsi=(rsi[idx - 1], rsi[idx])):
            prefix = f"pattern.{card}.{timestamp}"
            ids = [anchor(f"{prefix}.volume", "Pattern volume ratio", vol, timestamp, group="volume_ratio")]
            if stop is not None:
                trigger = "CLOSE_BELOW" if patterns.BY_ID[pattern].direction > 0 else "CLOSE_ABOVE"
                ids.append(anchor(f"{prefix}.stop", "Pattern invalidation boundary", stop, timestamp,
                                  "pattern_geometry", group="price", trigger=trigger))
            if card == patterns.SPECIAL_ID:
                ids.extend([anchor(f"{prefix}.previous_rsi", "Previous RSI", rsi[idx-1], bars[idx-1].timestamp, "rsi"),
                            anchor(f"{prefix}.rsi", "Trigger RSI", rsi[idx], timestamp, "rsi")])
            known_patterns.append(PatternFact(card_id=card, pattern_id=pattern, trend_context=context, status=phase,
                                              anchor_bar_timestamp=timestamp, invalidation_price=stop, anchor_ids=ids))

    indicators, events, averages = [], [], []
    for study, result in zip(request.indicators, results, strict=True):
        if isinstance(result, BaseException):
            if not isinstance(result, (ValueError, LookupError, RuntimeError, TimeoutError, httpx.HTTPError, MarketUnavailable)):
                raise result
            issue = "study_parameters_or_data_unavailable"
            indicators.append(IndicatorFacts(**study.model_dump(), name=study.indicator_id, status="UNAVAILABLE",
                                             timestamps=stamps, plots=[], issue=issue))
            continue
        params, data = result
        origin = data.source or f"{series.source}:{study.indicator_id}"
        offsets = {stamp: i for i, stamp in enumerate(data.timestamps)}
        facts = []
        scalar = {}
        scalar_refs = {}
        for p in data.plots:
            reads, values, ref_ids = [], [], []
            group = f"study.{study.instance_id}.{p.id}"
            if study.indicator_id in AVERAGES:
                group = "price"
            elif "macd" in study.indicator_id:
                group = f"study.{study.instance_id}.macd"
            if study.indicator_id == "volume":
                group = "volume"
            elif study.indicator_id in {"rsi", "talib_rsi", "pta_rsi"}:
                group = "rsi"
            for stamp in stamps:
                value = p.data[offsets[stamp]] if stamp in offsets else None
                name = f"ind.{study.instance_id}.{p.id}.{stamp}"
                if type(value) is float:
                    ref = anchor(name, f"{data.name} · {p.title}", value, stamp, origin, group=group)
                    reads.append({"value": ref})
                    values.append(value)
                    ref_ids.append(ref)
                else:
                    values.append(None)
                    ref_ids.append(None)
                    if isinstance(value, (BandValue, StructureValue)):
                        parts = ("upper", "lower") if isinstance(value, BandValue) else ("first", "second")
                        reads.append({field: anchor(f"{name}.{field}", f"{data.name} · {p.title} · {field}",
                                                    getattr(value, field), stamp, origin) for field in parts})
                    else:
                        reads.append({"signal": value} if type(value) is bool else None)
                    if value is True:
                        kind = {"up": "GOLDEN_CROSS", "down": "DEATH_CROSS"}.get(p.id, p.id.upper()) if study.indicator_id == "ma_cross" else p.id.upper()
                        events.append(SignalEvent(kind=kind, instance_id=study.instance_id, timestamp=stamp, status=statuses[stamp],
                                                  anchor_ids=[f"close.{stamp}"]))
            relation = None
            if study.indicator_id in AVERAGES and values[-1] is not None:
                gap = latest.close - values[-1]
                relation = "PRICE_ABOVE" if gap > 0 else "PRICE_BELOW" if gap < 0 else "PRICE_EQUAL"
                period = params.get("length", params.get("timeperiod"))
                selected_source = params.get("source", "close")
                if type(period) in (float, int) and p.pane == "main" and selected_source == "close":
                    averages.append((period, values[-1], ref_ids[-1]))
            scalar[p.id], scalar_refs[p.id] = values, ref_ids
            facts.append(PlotFacts(plot_id=p.id, title=p.title, plot_type=p.type, reads=reads, slope=slope(values),
                                   relation_to_price=relation))
        _events(events, study, data, offsets, scalar, scalar_refs, stamps, statuses, confirmed, pivot_slots, anchor, origin)
        valid = any(any(read is not None for read in p.reads) for p in facts)
        indicators.append(IndicatorFacts(instance_id=study.instance_id, indicator_id=study.indicator_id, params=params,
                                         name=data.name, status="READY" if valid else "UNAVAILABLE", timestamps=stamps,
                                         plots=facts, source=origin, issue=None if valid else "warmup_or_source_gap"))
    if any(study.status == "UNAVAILABLE" for study in indicators):
        gaps.append("some_active_indicators_unavailable")
    ordered = sorted(averages)
    periods = {item[0] for item in ordered}
    alignment = "UNAVAILABLE"
    representatives = {period: price for period, price, _ in ordered}
    if len(periods) >= 2 and all(math.isclose(price, representatives[period], rel_tol=1e-10)
                                 for period, price, _ in ordered):
        values = [latest.close, *representatives.values()]
        pairs = list(zip(values, values[1:]))
        if any(math.isclose(a, b, rel_tol=1e-10, abs_tol=1e-10) for a, b in pairs):
            alignment = "MIXED"
        else:
            alignment = "BULLISH" if all(a > b for a, b in pairs) else ("BEARISH" if all(a < b for a, b in pairs) else "MIXED")
    return DeterministicFactSheet(
        symbol=series.symbol, market=series.market, timeframe=series.timeframe, source=series.source, adjustment=series.adjustment,
        volume_unit=series.volume_unit, computed_at=cutoff, as_of_timestamp=latest.timestamp, latest_bar_status=statuses[latest.timestamp],
        latest_bar_close_at=bounds[-1][1] if bounds[-1] else None, last_confirmed_timestamp=last_confirmed, price_summary=summary,
        active_indicators=indicators, moving_average_alignment=alignment, moving_average_anchor_ids=[item[2] for item in ordered],
        recent_events=sorted(events, key=lambda item: -item.timestamp)[:32], structural_levels=structural, anchors=anchors,
        detected_patterns=sorted(known_patterns, key=lambda item: -item.anchor_bar_timestamp)[:32], gaps=gaps,
    )


def _events(events, study, data, offsets, scalar, refs, stamps, statuses, confirmed, pivots, anchor, origin):
    def emit(name, stamp, evidence):
        events.append(SignalEvent(kind=name, instance_id=study.instance_id, timestamp=stamp,
                                  status=statuses[stamp], anchor_ids=list(evidence)))

    if "macd" in study.indicator_id:
        macd = next((id_ for id_ in ("macd", "difference", "dif") if id_ in scalar), None)
        signal = next((id_ for id_ in ("signal", "macdsignal", "dea") if id_ in scalar), None)
        if macd and signal:
            diffs = [a - b if a is not None and b is not None else None for a, b in zip(scalar[macd], scalar[signal], strict=True)]
            for i, (old, current) in enumerate(zip(diffs, diffs[1:]), 1):
                if old is None or current is None:
                    continue
                kind = "GOLDEN_CROSS" if old <= 0 < current else "DEATH_CROSS" if old >= 0 > current else None
                if kind:
                    emit(kind, stamps[i], [refs[macd][i-1], refs[signal][i-1], refs[macd][i], refs[signal][i]])
    if study.indicator_id not in {"rsi", "talib_rsi", "pta_rsi", "macd", "talib_macd"}:
        return
    line = next((plot for plot in data.plots if plot.type == "line"), None)
    if not line:
        return
    if "rsi" in study.indicator_id:
        values = scalar[line.id]
        for i, (old, value) in enumerate(zip(values, values[1:]), 1):
            if old is not None and value is not None:
                if old < 30 <= value:
                    emit("EXITING_OVERSOLD", stamps[i], refs[line.id][i-1:i+1])
                elif old > 70 >= value:
                    emit("EXITING_OVERBOUGHT", stamps[i], refs[line.id][i-1:i+1])
    for key, sign in (("support", 1), ("resistance", -1)):
        if len(pivots[key]) < 2:
            continue
        old_i, last_i = pivots[key][-2:]
        if confirmed[last_i].timestamp not in stamps:
            continue
        left, right = confirmed[old_i - 3], confirmed[last_i - 3]
        if left.timestamp not in offsets or right.timestamp not in offsets:
            continue
        a, b = line.data[offsets[left.timestamp]], line.data[offsets[right.timestamp]]
        field = "low" if sign > 0 else "high"
        p, q = getattr(left, field), getattr(right, field)
        if type(a) is float and type(b) is float and sign * (q - p) < 0 and sign * (b - a) > 0:
            stamp = confirmed[last_i].timestamp
            ids = []
            for bar, price, value in ((left, p, a), (right, q, b)):
                prefix = f"div.{study.instance_id}.{key}.{bar.timestamp}"
                ids.extend([anchor(f"{prefix}.price", field, price, bar.timestamp),
                            anchor(f"{prefix}.indicator", line.title, value, bar.timestamp, origin)])
            emit("BULLISH_DIVERGENCE" if sign > 0 else "BEARISH_DIVERGENCE", stamp, ids)


async def extract(user, request):
    anchors = {}
    if request.research_snapshot_id:
        from app.services.research_center import fact_anchors
        anchors = await fact_anchors(request)
    markets = series_markets(request.symbol, request.market)
    series = await load_series(request.symbol, request.market, request.timeframe, 500, adjustment=request.adjustment)
    cutoff = int(time() * 1000)
    valid = [(bar, bar_bounds(markets, series.timeframe, bar.timestamp)) for bar in series.bars if bar.timestamp <= cutoff]
    valid = [(bar, span) for bar, span in valid if span is None or span[0] <= cutoff]
    excluded = 0
    if series.timeframe in MINUTES and any(span for _, span in valid):
        regular = [(bar, span) for bar, span in valid if span is not None]
        excluded = len(valid) - len(regular)
        valid = regular
    if not valid:
        raise MarketUnavailable("No market bars are available for this fact sheet.")
    series = series.model_copy(update={"bars": [bar for bar, _ in valid]})
    async with asyncio.timeout(85):
        results = await asyncio.gather(*(_study(user, request, item, series, cutoff) for item in request.indicators),
                                       return_exceptions=True)
    facts = await asyncio.to_thread(_build, request, series, markets, [span for _, span in valid], results, cutoff, excluded)
    facts.anchors.update(anchors)
    return facts
