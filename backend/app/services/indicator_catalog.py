"""Common catalog metadata and executable study definitions."""
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd
from pypinyin import Style, lazy_pinyin

from app.schemas.indicator import IndicatorInput, IndicatorManifest, PlotSpec

PALETTE = ("#809df5", "#edb46f", "#57c3a8", "#d87b9b", "#bfa6f8", "#b1b9ce")
SOURCE_NAMES = ["close", "open", "high", "low", "hl2", "hlc3", "ohlc4"]
SOURCE = IndicatorInput(id="source", label="数据来源", label_en="Source", type="source", default="close", options=SOURCE_NAMES)


def integer(key, default, minimum=1, maximum=250, en=None, zh="周期"):
    return IndicatorInput(id=key, label=zh, label_en=en or key.replace("_", " ").title(), type="int",
                          default=default, min=minimum, max=maximum, step=1)


def real(key, default, minimum=0, maximum=20, step=.01, en=None, zh="系数"):
    return IndicatorInput(id=key, label=zh, label_en=en or key.replace("_", " ").title(), type="float",
                          default=default, min=minimum, max=maximum, step=step)


def curve(key, title, overlay=False, index=0, **options):
    attrs = dict(id=key, title=title, color=PALETTE[index % len(PALETTE)], type="line", pane="main" if overlay else "sub_1")
    return PlotSpec(**(attrs | options))


def signal_pair():
    return [
        curve("bullish", "Bullish", True, 2, type="marker", shape="arrowUp", position="belowBar", text="↑"),
        curve("bearish", "Bearish", True, 3, type="marker", shape="arrowDown", position="aboveBar", text="↓"),
    ]


def definition(key, zh, en, group, description, inputs, plots, *, provider, overlay=False, needs_volume=False, aliases=(),
               short=None, description_en="", category="Technicals", **options):
    syllables = lazy_pinyin(zh, style=Style.NORMAL)
    initials = "".join(lazy_pinyin(zh, style=Style.FIRST_LETTER))
    alternatives = [*aliases, "".join(syllables), initials]
    return IndicatorManifest(
        indicator_id=key, name=zh, name_en=en, short_name=short or en, aliases=list(dict.fromkeys(alternatives)),
        category=category, subcategory=group, tags=[group, provider], description=description,
        description_en=description_en or description, provider=provider, execution="server",
        inputs=inputs, plots=plots, overlay=overlay, needs_volume=needs_volume,
        has_signals=any(plot.type == "marker" for plot in plots), **options,
    )


def frame_for(history):
    values = pd.DataFrame(
        [(bar.open, bar.high, bar.low, bar.close, bar.volume) for bar in history.bars],
        index=pd.to_datetime([bar.timestamp for bar in history.bars], unit="ms"),
        columns=["open", "high", "low", "close", "volume"], dtype=float,
    )
    values["hl2"] = (values.high + values.low) / 2
    values["hlc3"] = (values.high + values.low + values.close) / 3
    values["ohlc4"] = (values.open + values.high + values.low + values.close) / 4
    return values


def divide(numerator, denominator):
    return numerator / denominator.where(denominator != 0) if isinstance(denominator, pd.Series) else numerator / denominator


def crossings(value, level=0):
    diff = value - level
    previous = diff.shift()
    valid = diff.notna() & previous.notna()
    return {"bullish": (diff.gt(0) & previous.le(0)).where(valid), "bearish": (diff.lt(0) & previous.ge(0)).where(valid)}


def probe_frame(count=420):
    rng = np.random.default_rng(128)
    close = 180 + np.cumsum(rng.normal(.025, 1.1, count)) + 9 * np.sin(np.arange(count) / 14)
    opening = np.r_[close[0], close[:-1]] + rng.normal(0, .8, count)
    high = np.maximum(close, opening) + rng.uniform(.03, 2, count)
    low = np.minimum(close, opening) - rng.uniform(.03, 2, count)
    return pd.DataFrame({"open": opening, "high": high, "low": low, "close": close, "volume": rng.integers(50, 5000, count).astype(float)},
                        index=pd.date_range("2019-01-01", periods=count))


@dataclass(frozen=True)
class Study:
    manifest: IndicatorManifest
    compute: Callable[[pd.DataFrame, dict], dict]
