"""Registry and execution for built-in indicators. Plot definitions contain no rendering code."""
from __future__ import annotations

import asyncio
import math
from datetime import datetime, timezone

import numpy as np

from app.schemas.indicator import IndicatorCalculation, IndicatorInput, IndicatorManifest, IndicatorPayload, PlotPayload, PlotSpec
from app.schemas.market_series import StandardOHLCV
from app.services import ta
from app.services.indicator_clock import DAY_MS, MINUTES, TIMEFRAME_ORDER, align_confirmed, bar_bounds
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
)}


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


def serialize_payload(entry: IndicatorManifest, timestamps: list[int], computed: dict, params: dict | None = None) -> IndicatorPayload:
    plots = []
    for spec in entry.plots:
        if spec.id not in computed:
            continue
        values = computed[spec.id]
        if spec.type == "band":
            encoded = [{"upper": float(upper), "lower": float(lower)}
                       if np.isfinite(upper) and np.isfinite(lower) else None for upper, lower in zip(*values, strict=True)]
        elif spec.type == "marker":
            encoded = [bool(value) if np.isfinite(value) else None for value in values]
        else:
            encoded = [float(value) if np.isfinite(value) else None for value in values]
        options = spec.model_dump()
        if spec.type == "histogram" and params is not None and "graduated" in params:
            options["graduated"] = params["graduated"]
        plots.append(PlotPayload(**options, data=encoded))
    return IndicatorPayload(indicator_id=entry.indicator_id, name=entry.name, overlay=entry.overlay,
                            inputs=entry.inputs, timestamps=timestamps, plots=plots)


async def calculate(request: IndicatorCalculation) -> IndicatorPayload:
    entry = REGISTRY[request.indicator_id]
    p = validate_params(entry, request.params)
    options = {"adjustment": request.adjustment} if request.adjustment else {}
    if entry.execution == "server":
        timeframe = p["timeframe"]
        if TIMEFRAME_ORDER.index(timeframe) <= TIMEFRAME_ORDER.index(request.timeframe):
            raise ValueError("Choose a timeframe higher than the chart period")
        base, higher = await asyncio.gather(
            load_series(request.symbol, request.market, request.timeframe, request.count, **options),
            load_series(request.symbol, request.market, timeframe, 500, **options),
        )
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        computed = await asyncio.to_thread(compute_confirmed, request, base, higher, p, now_ms)
    else:
        base = await load_series(request.symbol, request.market, request.timeframe, request.count, **options)
        if entry.needs_volume and base.volume_unit in {"none", "provider"}:
            raise ValueError("This indicator requires a known volume unit")
        computed = await asyncio.to_thread(compute_builtin, request.indicator_id, base, p)
    return serialize_payload(entry, [bar.timestamp for bar in base.bars], computed, p)
