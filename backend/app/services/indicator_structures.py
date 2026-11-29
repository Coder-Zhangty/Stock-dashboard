"""Causal chart geometry. Events carry historical coordinates and a separate confirmation bar."""
from dataclasses import dataclass
from functools import partial

import numpy as np
import pandas as pd

from app.services.indicator_catalog import Study, curve, definition, integer, real, signal_pair


def _stamp(frame, index):
    return frame.index[index].value // 1_000_000


def _geometry(frame, first, last, low, high):
    return {"start": _stamp(frame, first), "end": _stamp(frame, last), "first": float(low), "second": float(high)}


def fair_value_gaps(frame, params):
    high, low, close, opening = [frame[key].to_numpy() for key in ("high", "low", "close", "open")]
    max_age = params["max_age"]
    outputs = {key: [None] * len(frame) for key in ("demand", "supply")}
    active = {}
    for i in range(2, len(frame)):
        for kind, (first, lower, upper) in tuple(active.items()):
            crossed = low[i] <= lower if kind == "demand" else high[i] >= upper
            if crossed or i - first > max_age:
                del active[kind]
        if low[i] > high[i - 2] and close[i - 1] > opening[i - 1]:
            active["demand"] = i - 2, high[i - 2], low[i]
        if high[i] < low[i - 2] and close[i - 1] < opening[i - 1]:
            active["supply"] = i - 2, high[i], low[i - 2]
        for kind, (first, lower, upper) in active.items():
            outputs[kind][i] = _geometry(frame, first, i, lower, upper)
    return outputs


def order_blocks(frame, params):
    high, low, close, opening = [frame[key].to_numpy() for key in ("high", "low", "close", "open")]
    length = params["length"]
    resistance = frame.high.shift().rolling(length).max().to_numpy()
    support = frame.low.shift().rolling(length).min().to_numpy()
    outputs = {key: [None] * len(frame) for key in ("demand", "supply")}
    active = {}
    for i in range(length, len(frame)):
        for kind, (first, lower, upper) in tuple(active.items()):
            invalid = close[i] < lower if kind == "demand" else close[i] > upper
            if invalid or i - first > params["max_age"]:
                del active[kind]
        direction = 1 if close[i] > resistance[i] and close[i - 1] <= resistance[i - 1] else (
            -1 if close[i] < support[i] and close[i - 1] >= support[i - 1] else 0
        )
        if direction:
            opposite = next((j for j in range(i - 1, i - length - 1, -1) if direction * (close[j] - opening[j]) < 0), None)
            if opposite is not None:
                active["demand" if direction > 0 else "supply"] = opposite, low[opposite], high[opposite]
        for kind, (first, lower, upper) in active.items():
            outputs[kind][i] = _geometry(frame, first, i, lower, upper)
    return outputs


@dataclass
class ChanBar:
    start: int
    end: int
    high: float
    low: float


@dataclass(frozen=True)
class Pivot:
    index: int
    price: float
    side: int


def chan_structure(frame, params):
    size = len(frame)
    bars = []
    direction = 0
    prior = candidate = segment_origin = None
    strokes = []
    segment = None
    active_zone = None
    up = np.full(size, np.nan)
    down = np.full(size, np.nan)
    output = {key: [None] * size for key in ("stroke", "segment", "center")}
    for i, row in enumerate(frame.itertuples()):
        bar = ChanBar(i, i, row.high, row.low)
        if bars:
            old = bars[-1]
            contained = old.high >= bar.high and old.low <= bar.low or old.high <= bar.high and old.low >= bar.low
            if contained:
                choose = max if direction >= 0 else min
                bars[-1] = ChanBar(old.start, i, choose(old.high, bar.high), choose(old.low, bar.low))
                if active_zone and active_zone[2] <= row.close <= active_zone[3]:
                    output["center"][i] = _geometry(frame, active_zone[0], i, active_zone[2], active_zone[3])
                continue
            direction = 1 if bar.high > old.high else -1
        bars.append(bar)
        # The right merged candle must itself be finalized by a new non-inclusive candle.
        if len(bars) < 4:
            continue
        a, b, c = bars[-4:-1]
        top = b.high > max(a.high, c.high) and b.low > max(a.low, c.low)
        bottom = b.low < min(a.low, c.low) and b.high < min(a.high, c.high)
        up[i], down[i] = bottom, top
        if top or bottom:
            pivot = Pivot(b.end, b.high if top else b.low, 1 if top else -1)
            if candidate is None:
                candidate = pivot
            elif pivot.side == candidate.side:
                if pivot.side * (pivot.price - candidate.price) > 0:
                    candidate = pivot
            elif pivot.index - candidate.index >= params["min_bi_bars"] and pivot.side * (pivot.price - candidate.price) > 0:
                if prior is not None:
                    output["stroke"][i] = _geometry(frame, prior.index, candidate.index, prior.price, candidate.price)
                    strokes.append((prior, candidate))
                    if len(strokes) >= 3:
                        first, middle, last = strokes[-3:]
                        low = max(min(left.price, right.price) for left, right in (first, middle, last))
                        high = min(max(left.price, right.price) for left, right in (first, middle, last))
                        if low < high and (active_zone is None or not active_zone[2] <= candidate.price <= active_zone[3]):
                            active_zone = (first[0].index, candidate.index, low, high)
                        if segment_origin is None:
                            segment_origin = first[0]
                        if first[1].side == last[1].side and last[1].side * (last[1].price - first[1].price) > 0:
                            if segment is None or segment[1].side != last[1].side:
                                if segment is not None:
                                    output["segment"][i] = _geometry(frame, segment[0].index, segment[1].index,
                                                                      segment[0].price, segment[1].price)
                                    segment_origin = segment[1]
                                segment = (segment_origin, last[1])
                            elif last[1].side * (last[1].price - segment[1].price) > 0:
                                segment = (segment[0], last[1])
                prior, candidate = candidate, pivot
        if active_zone:
            start, formation, low, high = active_zone
            if low <= row.close <= high or output["stroke"][i] is not None and formation == strokes[-1][1].index:
                output["center"][i] = _geometry(frame, start, i, low, high)
            else:
                active_zone = None
    return output | {"bullish": up, "bearish": down}


def swing_levels(frame, params):
    width = params["width"]
    high = frame.high.shift(width)
    low = frame.low.shift(width)
    peak = high.eq(frame.high.rolling(2 * width + 1).max()) & high.gt(frame.high.rolling(width).max())
    trough = low.eq(frame.low.rolling(2 * width + 1).min()) & low.lt(frame.low.rolling(width).min())
    return {"resistance": high.where(peak).ffill(), "support": low.where(trough).ffill(),
            "bullish": trough, "bearish": peak}


def structure_breaks(frame, params, *, shift=False):
    swings = swing_levels(frame, params)
    resistance, support = swings["resistance"].shift(), swings["support"].shift()
    bullish = frame.close.gt(resistance) & frame.close.shift().le(resistance.shift())
    bearish = frame.close.lt(support) & frame.close.shift().ge(support.shift())
    direction = pd.Series(np.where(bullish, 1, np.where(bearish, -1, np.nan)), index=frame.index).ffill().shift()
    if shift:
        bullish &= direction.eq(-1)
        bearish &= direction.eq(1)
    return {"bullish": bullish, "bearish": bearish}


def studies():
    zones = [curve("demand", "Demand", True, 2, type="zones"), curve("supply", "Supply", True, 3, type="zones")]
    age = integer("max_age", 80, 10, 250, "Maximum zone age", "区域最长寿命")
    swings = [integer("width", 3, 2, 20, "Fractal width", "两侧确认根数")]
    specifications = [
        ("smc_fvg", "SMC 公允价值缺口", "Smart Money Fair Value Gaps", "实体方向一致且第一、三根之间存在未交易价格区间；触及远端后结束。",
         [age], zones, fair_value_gaps, ("FVG", "聪明钱", "不平衡")),
        ("smc_order_blocks", "SMC 订单块", "Smart Money Order Blocks", "收盘突破前期结构后，标记突破前最近一根反向蜡烛的价格区间。",
         [integer("length", 12, 3), age], zones, order_blocks, ("OB", "聪明钱")),
        ("chanlun_auto_structure", "缠论自动结构", "Chan Theory Structure", "实时处理包含关系、分型、交替笔和重叠中枢。图形在右侧确认后出现。",
         [integer("min_bi_bars", 5, 3, 20, "Minimum stroke bars", "最小成笔间隔")],
         [curve("stroke", "笔", True, 0, type="segments"), curve("segment", "线段", True, 1, type="segments", lineWidth=2.5),
          curve("center", "中枢", True, 4, type="zones"), *signal_pair()], chan_structure, ("缠中说禅", "chanlun", "分型", "线段", "中枢")),
        ("tv_swing_fractals", "确认分型与结构价位", "Confirmed Williams Fractals", "只有右侧确认根数完整后才显示高低点和延续价位。",
         swings, [curve("resistance", "Resistance", True, 3), curve("support", "Support", True, 2), *signal_pair()], swing_levels, ("分型", "fractals")),
        ("smc_bos", "结构突破", "Break of Structure", "收盘首次穿越已确认的结构价位时标记，回看窗口不包含当前根。",
         swings, signal_pair(), structure_breaks, ("BOS", "市场结构")),
        ("smc_choch", "趋势结构换向", "Change of Character", "只有与上一结构突破方向相反且当前收盘确认时标记。",
         swings, signal_pair(), partial(structure_breaks, shift=True), ("CHoCH", "结构反转")),
    ]
    for key, zh, en, desc, inputs, plots, kernel, aliases in specifications:
        yield Study(definition(key, zh, en, "Structure", desc, inputs, plots, provider="Trading Studies", aliases=aliases, overlay=True), kernel)
