"""Registry and execution for built-in indicators. Plot definitions contain no rendering code."""
from __future__ import annotations

import asyncio
import math
from datetime import datetime, timezone

import numpy as np

from app.schemas.indicator import IndicatorCalculation, IndicatorCatalogItem, IndicatorInput, IndicatorManifest, IndicatorPayload, PlotPayload, PlotSpec
from app.schemas.market_series import StandardOHLCV
from app.services import indicator_financials, indicator_libraries, indicator_structures, indicator_tradingview, institutional_indicators, ta
from app.services.indicator_catalog import frame_for
from app.services.indicator_clock import DAY_MS, MINUTES, TIMEFRAME_ORDER, align_confirmed, bar_bounds, confirmed_bars, containing_bar, missing_open
from app.services.market_gateway import load_series, series_markets

SOURCES = ["open", "high", "low", "close", "hl2", "hlc3"]
BLUE, ORANGE, TEAL, RED, PURPLE = "#819cf5", "#f0ae68", "#3db69f", "#df7181", "#b19bea"


def number(id, label, default=20, maximum=200, *, minimum=1, step=1, en="Length"):
    return IndicatorInput(id=id, label=label, label_en=en, type="int" if isinstance(default, int) else "float",
                          default=default, min=minimum, max=maximum, step=step)


def select(id, label, en, default, options, type="select"):
    return IndicatorInput(id=id, label=label, label_en=en, type=type, default=default, options=list(options))


SOURCE = select("source", "数据来源", "Source", "close", SOURCES, "source")


def plot(id, title, color=BLUE, *, type="line", pane="main", **options):
    return PlotSpec(id=id, title=title, type=type, pane=pane, color=color, **options)


def manifest(id, name, name_en, inputs, plots, *, overlay=True, execution="worker", needs_volume=False):
    return IndicatorManifest(indicator_id=id, name=name, name_en=name_en, overlay=overlay, inputs=inputs, plots=plots,
                             execution=execution, needs_volume=needs_volume)


REGISTRY = {item.indicator_id: item for item in (
    manifest("ma", "移动平均线", "Moving average",
             [number("length", "周期"), SOURCE, select("method", "均线类型", "Average type", "SMA", ["SMA", "EMA", "WMA"])],
             [plot("average", "MA")]),
    manifest("boll", "布林带", "Bollinger Bands", [number("length", "周期"), SOURCE,
             number("mult", "标准差倍数", 2.0, 10, minimum=0.1, step=0.1, en="Deviation multiplier"),
             IndicatorInput(id="show_basis", label="显示中轨", label_en="Show basis", type="bool", default=True)],
             [plot("band", "BOLL", PURPLE, type="band"), plot("basis", "Basis", ORANGE, lineStyle="dashed")]),
    manifest("macd", "MACD", "MACD",
             [number("fast", "快线周期", 12, en="Fast"), number("slow", "慢线周期", 26, en="Slow"),
              number("signal", "信号周期", 9, en="Signal"), SOURCE],
             [plot("difference", "MACD", BLUE, pane="sub_1"), plot("signal", "Signal", ORANGE, pane="sub_1"),
              plot("histogram", "Histogram", TEAL, type="histogram", pane="sub_1", negative_color=RED)], overlay=False),
    manifest("rsi", "RSI", "RSI", [number("length", "周期", 14), SOURCE],
             [plot("rsi", "RSI", PURPLE, pane="sub_1")], overlay=False),
    manifest("kdj", "KDJ", "KDJ",
             [number("k", "%K 回看", 9, en="%K lookback"), number("d", "%D 平滑", 3, en="%D length"),
              number("smooth", "%K 平滑", 3, en="%K smoothing")],
             [plot("k", "%K", BLUE, pane="sub_1"), plot("d", "%D", ORANGE, pane="sub_1"),
              plot("j", "J", PURPLE, pane="sub_1")], overlay=False),
    manifest("atr", "ATR 波动率", "ATR", [number("length", "周期", 14)],
             [plot("atr", "ATR", BLUE, type="area", pane="sub_1")], overlay=False),
    manifest("vwap", "VWAP 成交量加权均价", "VWAP", [], [plot("vwap", "VWAP", ORANGE)], needs_volume=True),
    manifest("volume", "成交量柱（副图）", "Volume bars",
             [IndicatorInput(id="graduated", label="按量渐变", label_en="Shade by volume", type="bool", default=True)],
             [plot("volume", "Volume", TEAL, type="histogram", pane="sub_1")], overlay=False, needs_volume=True),
    manifest("channel", "最高 / 最低通道", "High / low channel", [number("length", "周期")],
             [plot("channel", "Channel", TEAL, type="band")]),
    manifest("ma_cross", "均线交叉信号", "MA crossover signals",
             [number("fast", "快线周期", 9, en="Fast"), number("slow", "慢线周期", 21, en="Slow"), SOURCE],
             [plot("up", "Cross up", TEAL, type="marker", position="belowBar", shape="arrowUp"),
              plot("down", "Cross down", RED, type="marker", position="aboveBar", shape="arrowDown")]),
    manifest("confirmed_mtf", "已收盘跨周期", "Confirmed higher timeframe",
             [select("timeframe", "高一级周期", "Higher timeframe", "1D", TIMEFRAME_ORDER[1:]),
              select("method", "引用值", "Value", "EMA", ["EMA", "High"]),
              number("length", "EMA 周期", 20, en="EMA length")],
              [plot("confirmed", "Confirmed HTF", ORANGE, lineStyle="dashed")], execution="server"),
    manifest("intrabar_mtf", "盘中合成跨周期", "Intrabar synthetic higher timeframe",
             [select("timeframe", "高一级周期", "Higher timeframe", "1D", TIMEFRAME_ORDER[1:]),
              select("method", "引用值", "Value", "EMA", ["EMA", "High"]), number("length", "EMA 周期", 20, en="EMA length")],
             [plot("virtual", "Virtual HTF", PURPLE, lineStyle="dotted")], execution="server"),
)}
STUDIES = {item.manifest.indicator_id: item for item in (
    *indicator_libraries.native_studies(), *indicator_libraries.pandas_studies(), *indicator_libraries.finta_studies(),
    *indicator_tradingview.studies(), *indicator_structures.studies(),
)}
CLASSIC_DETAILS = {
    "ma": ("MA", "Trend", ["均线", "sma", "ema", "wma", "yj"], "对选定价格序列进行简单、指数或加权平均。"),
    "boll": ("BOLL", "Volatility", ["bbands", "布林", "bl", "bollinger", "bulin"], "以移动平均为中轨，用标准差描绘价格区间。"),
    "macd": ("MACD", "Momentum", ["指数平滑异同均线", "dif", "dea"], "快慢均线差、信号线和差值柱显示动能变化。"),
    "rsi": ("RSI", "Momentum", ["相对强弱", "xq"], "以上下行平滑幅度计算 0–100 的相对强弱。"),
    "kdj": ("KDJ", "Momentum", ["随机指标", "stochastic"], "对区间位置做两级平滑，并显示更敏感的 J 线。"),
    "atr": ("ATR", "Volatility", ["平均真实波幅", "atr"], "真实波幅平滑曲线，包含跳空。"),
    "vwap": ("VWAP", "Volume", ["成交量加权", "均价"], "按盘中交易日累积成交量加权价格。"),
    "volume": ("VOL", "Volume", ["成交量", "量能"], "显示每根 K 线的实际成交量。"),
    "channel": ("Channel", "Trend", ["最高最低", "高低通道"], "用滚动最高价与最低价描绘交易区间。"),
    "ma_cross": ("MA Cross", "Strategies", ["均线交叉", "金叉", "死叉"], "两条均线相互穿越时在主图标记。"),
    "confirmed_mtf": ("MTF", "Trend", ["多周期", "跨周期", "htf"], "只引用当前柱开盘前已收盘的高周期指标。"),
    "intrabar_mtf": ("Virtual HTF", "Trend", ["动态跨周期", "虚拟高周期", "intrabar"], "只用当前周期已到达的低周期柱合成高周期高点或 EMA；用于观察盘中变化。"),
}
for key, entry in tuple(REGISTRY.items()):
    short, group, aliases, desc = CLASSIC_DETAILS[key]
    REGISTRY[key] = entry.model_copy(update={"short_name": short, "subcategory": group, "aliases": aliases, "description": desc,
                                            "description_en": entry.name_en, "has_signals": key == "ma_cross"})
REGISTRY.update({key: item.manifest for key, item in STUDIES.items()})
REGISTRY.update({item.indicator_id: item for item in indicator_financials.manifests()})
EXTERNAL_STUDIES = {item.indicator_id: item for item in institutional_indicators.manifests()}


def manifest_for(indicator_id):
    entry = REGISTRY.get(indicator_id) or EXTERNAL_STUDIES.get(indicator_id)
    return entry if entry and institutional_indicators.enabled(entry) else None


def catalog():
    return [IndicatorCatalogItem(**entry.model_dump(), name_zh=entry.name, inputs_schema=entry.inputs)
            for entry in (*REGISTRY.values(), *EXTERNAL_STUDIES.values()) if institutional_indicators.enabled(entry)]


def validate_params(entry: IndicatorManifest, supplied: dict) -> dict:
    if supplied.keys() - {field.id for field in entry.inputs}:
        raise ValueError("Unknown indicator parameter")
    result = {}
    for field in entry.inputs:
        value = supplied.get(field.id, field.default)
        if field.type == "bool":
            valid = type(value) is bool
        elif field.type in {"select", "source"}:
            valid = value in field.options
        else:
            valid = type(value) is int if field.type == "int" else type(value) in (int, float)
            valid = valid and math.isfinite(value) and field.min <= value <= field.max
            if valid and field.step:
                steps = (value - field.min) / field.step
                valid = abs(steps - round(steps)) < 1e-7
        if not valid:
            raise ValueError(f"Invalid indicator parameter: {field.id}")
        result[field.id] = value
    if entry.indicator_id in {"macd", "ma_cross"} and result["fast"] >= result["slow"]:
        raise ValueError("Fast period must be less than slow period")
    return result


def columns(market: StandardOHLCV):
    data = {key: ta.series([getattr(bar, key) for bar in market.bars]) for key in ("open", "high", "low", "close", "volume")}
    data["hl2"] = (data["high"] + data["low"]) / 2
    data["hlc3"] = (data["high"] + data["low"] + data["close"]) / 3
    return data


def compute_builtin(id: str, market: StandardOHLCV, p: dict) -> dict:
    if id in STUDIES:
        with np.errstate(all="ignore"):
            return STUDIES[id].compute(frame_for(market), p)
    data = columns(market)
    high, low, close, volume = (data[key] for key in ("high", "low", "close", "volume"))
    src = data[p.get("source", "close")]
    if id == "ma":
        func = {"SMA": ta.sma, "EMA": ta.ema, "WMA": ta.wma}[p["method"]]
        return {"average": func(src, p["length"])}
    if id == "boll":
        upper, basis, lower = ta.bollinger_bands(src, p["length"], p["mult"])
        return {"band": (upper, lower), **({"basis": basis} if p["show_basis"] else {})}
    if id == "macd":
        difference, average, histogram = ta.macd(src, p["fast"], p["slow"], p["signal"])
        return {"difference": difference, "signal": average, "histogram": histogram}
    if id == "rsi":
        return {"rsi": ta.rsi(src, p["length"])}
    if id == "kdj":
        k, d = ta.stoch(high, low, close, p["k"], p["d"], p["smooth"])
        return {"k": k, "d": d, "j": 3 * k - 2 * d}
    if id == "atr":
        return {"atr": ta.atr(high, low, close, p["length"])}
    if id == "vwap":
        sessions = [bar.timestamp // DAY_MS for bar in market.bars] if market.timeframe in MINUTES else None
        return {"vwap": ta.vwap(high, low, close, volume, sessions)}
    if id == "volume":
        return {"volume": volume}
    if id == "channel":
        return {"channel": (ta.highest(high, p["length"]), ta.lowest(low, p["length"]))}
    if id == "ma_cross":
        fast, slow = ta.sma(src, p["fast"]), ta.sma(src, p["slow"])
        return {"up": ta.crossover(fast, slow), "down": ta.crossunder(fast, slow)}
    raise ValueError(f"Unknown built-in indicator: {id}")


def compute_confirmed(request: IndicatorCalculation, base: StandardOHLCV, higher: StandardOHLCV, p: dict,
                      now_ms: int) -> dict:
    markets = series_markets(request.symbol, request.market)
    closed = []
    for bar in higher.bars:
        bounds = bar_bounds(markets, higher.timeframe, bar.timestamp)
        if bounds is not None and bounds[1] <= now_ms:
            closed.append((bounds[1], bar))
    closed.sort(key=lambda item: item[0])
    field = "high" if p["method"] == "High" else "close"
    values = ta.series([getattr(bar, field) for _, bar in closed])
    if field == "close":
        values = ta.ema(values, p["length"])
    opens = [
        bounds[0] if (bounds := bar_bounds(markets, base.timeframe, bar.timestamp)) and bounds[0] <= now_ms else None
        for bar in base.bars
    ]
    return {"confirmed": align_confirmed(opens, [close for close, _ in closed], values)}


def compute_intrabar(request: IndicatorCalculation, base: StandardOHLCV, higher: StandardOHLCV, p: dict,
                     now_ms: int) -> dict:
    """Read completed HTF history and append a virtual close without committing it."""
    markets = series_markets(request.symbol, request.market)
    closed = sorted((span[1], bar.close) for bar, span in confirmed_bars(higher, markets, now_ms))
    closes = [value for _, value in closed]
    length = p["length"]
    seeds = ta.ema(ta.series(closes), length)
    result = np.full(len(base.bars), np.nan)
    last_group, maximum, prior, covered = None, -np.inf, 0, False
    previous_end = None
    for i, bar in enumerate(base.bars):
        lower = bar_bounds(markets, base.timeframe, bar.timestamp)
        if lower is None or lower[0] > now_ms:
            continue
        upper = containing_bar(markets, higher.timeframe, lower[0])
        if upper is None or lower[1] > upper[1]:
            continue
        if upper != last_group:
            last_group, maximum = upper, -np.inf
            covered = lower[0] == upper[0]
            while prior < len(closed) and closed[prior][0] <= upper[0]:
                prior += 1
        elif previous_end is not None and lower[0] > previous_end:
            if missing_open(markets, base.timeframe, previous_end, lower[0]):
                covered = False
        previous_end = lower[1]
        if not covered:
            continue
        maximum = max(maximum, bar.high)
        if p["method"] == "High":
            result[i] = maximum
        elif prior >= length:
            previous = seeds[prior - 1]
            result[i] = previous + 2 / (length + 1) * (bar.close - previous)
        elif prior == length - 1:
            result[i] = (sum(closes[:prior]) + bar.close) / length
    return {"virtual": result}


def serialize_payload(entry: IndicatorManifest, timestamps: list[int], computed: dict, params: dict | None = None) -> IndicatorPayload:
    plots = []
    for spec in entry.plots:
        if spec.id not in computed:
            continue
        values = computed[spec.id]
        if spec.type == "band":
            encoded = [{"upper": float(upper), "lower": float(lower)}
                       if np.isfinite(upper) and np.isfinite(lower) else None for upper, lower in zip(*values, strict=True)]
        elif spec.type in {"segments", "zones"}:
            encoded = values
        elif spec.type == "marker":
            encoded = [bool(value) if np.isfinite(value) else None for value in values]
        else:
            encoded = [float(value) if value is not None and np.isfinite(value) else None for value in values]
        options = spec.model_dump()
        if spec.type == "histogram" and params is not None and "graduated" in params:
            options["graduated"] = params["graduated"]
        plots.append(PlotPayload(**options, data=encoded))
    return IndicatorPayload(indicator_id=entry.indicator_id, name=entry.name, overlay=entry.overlay,
                            inputs=entry.inputs, timestamps=timestamps, plots=plots)


async def calculate(request: IndicatorCalculation, *, base=None, as_of=None) -> IndicatorPayload:
    entry = manifest_for(request.indicator_id)
    if entry is None:
        raise ValueError("Unknown indicator")
    p = validate_params(entry, request.params)
    options = {"adjustment": request.adjustment} if request.adjustment else {}
    if entry.category in {"Macro & EDB", "Sentiment"}:
        if base is None:
            base = await load_series(request.symbol, request.market, request.timeframe, request.count, **options)
        return await institutional_indicators.readings(entry, base, as_of, p)
    if entry.category == "Financials":
        if request.market not in entry.markets or request.timeframe not in entry.timeframes:
            raise ValueError("This financial indicator is unavailable for this market or timeframe")
        if base is None or base.adjustment != "unadjusted":
            base, financial = await asyncio.gather(
                load_series(request.symbol, request.market, request.timeframe, request.count, adjustment="unadjusted"),
                indicator_financials.source_data(request.market, request.symbol),
            )
        else:
            financial = await indicator_financials.source_data(request.market, request.symbol)
        if as_of is not None:
            base = base.model_copy(update={"bars": [bar for bar in base.bars if bar.timestamp <= as_of]})
        source, rows, actions = financial
        key = entry.indicator_id.removeprefix("fin_")
        if request.market == "CN":
            data = await asyncio.to_thread(indicator_financials.china_point_in_time, rows, base.bars,
                                           timeframe=request.timeframe, dividends=actions)
        else:
            def sec_series():
                observations = indicator_financials.sec_observations(rows)
                return indicator_financials.point_in_time_series(observations, base.bars, actions, timeframe=request.timeframe)
            data = await asyncio.to_thread(sec_series)
            if actions is None and entry.subcategory == "Valuation":
                data[key] = [None] * len(base.bars)
        result = serialize_payload(entry, [bar.timestamp for bar in base.bars], {"value": data[key]}, p)
        return result.model_copy(update={"source": source})
    if entry.indicator_id in {"confirmed_mtf", "intrabar_mtf"}:
        timeframe = p["timeframe"]
        if TIMEFRAME_ORDER.index(timeframe) <= TIMEFRAME_ORDER.index(request.timeframe):
            raise ValueError("Choose a timeframe higher than the chart period")
        if base is None:
            base, higher = await asyncio.gather(
                load_series(request.symbol, request.market, request.timeframe, request.count, **options),
                load_series(request.symbol, request.market, timeframe, 500, **options),
            )
        else:
            higher = await load_series(request.symbol, request.market, timeframe, 500, **options)
        now_ms = as_of if as_of is not None else int(datetime.now(timezone.utc).timestamp() * 1000)
        compute = compute_confirmed if entry.indicator_id == "confirmed_mtf" else compute_intrabar
        computed = await asyncio.to_thread(compute, request, base, higher, p, now_ms)
    else:
        if base is None:
            base = await load_series(request.symbol, request.market, request.timeframe, request.count, **options)
        return await asyncio.to_thread(evaluate_series, entry, base, p, as_of=as_of)
    return serialize_payload(entry, [bar.timestamp for bar in base.bars], computed, p)


def evaluate_series(entry, history, params, *, as_of=None):
    if entry.needs_volume and history.volume_unit in {"none", "provider"}:
        raise ValueError("This indicator requires a known volume unit")
    if entry.category in {"Financials", "Macro & EDB", "Sentiment"} or entry.indicator_id in {"confirmed_mtf", "intrabar_mtf"}:
        raise ValueError("This indicator requires server-fetched data")
    if not history.bars:
        return serialize_payload(entry, [], {}, params)
    if entry.indicator_id.startswith("talib_") and entry.indicator_id in STUDIES and history.source == "chart":
        from app.services.indicator_native_window import stream_native

        computed = stream_native(STUDIES[entry.indicator_id], history, params)
    else:
        computed = compute_builtin(entry.indicator_id, history, params)
    if entry.indicator_id in STUDIES and (entry.has_signals or entry.subcategory == "Structure"):
        now = as_of if as_of is not None else int(datetime.now(timezone.utc).timestamp() * 1000)
        markets = series_markets(history.symbol, history.market)
        mask = {bar.timestamp for bar, _ in confirmed_bars(history, markets, now)}
        for spec in entry.plots:
            if spec.id not in computed:
                continue
            if spec.type in {"segments", "zones"}:
                computed[spec.id] = [value if bar.timestamp in mask else None for bar, value in zip(history.bars, computed[spec.id], strict=True)]
            elif spec.type == "marker":
                computed[spec.id] = [value if bar.timestamp in mask else np.nan for bar, value in zip(history.bars, computed[spec.id], strict=True)]
    return serialize_payload(entry, [bar.timestamp for bar in history.bars], computed, params)
