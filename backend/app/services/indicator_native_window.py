"""Incremental adapter for TA-Lib studies whose output depends on a finite window."""
from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock

from talib import abstract

from app.services.indicator_catalog import frame_for

# Recursive studies remain on their full-series kernels. A lookback alone is not a memory bound for them.
WINDOWED = {
    "SMA", "WMA", "TRIMA", "MIDPOINT", "MIDPRICE", "MAX", "MIN", "MINMAX", "SUM",
    "LINEARREG", "LINEARREG_ANGLE", "LINEARREG_INTERCEPT", "LINEARREG_SLOPE", "TSF", "STDDEV", "VAR", "CORREL",
    "AVGPRICE", "MEDPRICE", "TYPPRICE", "WCLPRICE", "TRANGE", "MOM", "ROC", "ROCP", "ROCR", "ROCR100", "CCI",
    "ADD", "SUB", "MULT", "DIV", "CEIL", "FLOOR", "LN", "LOG10", "SQRT", "COS", "COSH", "SIN", "SINH", "TAN",
    "TANH", "ATAN", "APO", "PPO", "AROON", "AROONOSC", "WILLR", "BOP",
}

CACHE_SIZE = 128
LOCK = Lock()
CACHE: OrderedDict = OrderedDict()


def native_window(indicator_id, params):
    if not indicator_id.startswith("talib_"):
        return None
    name = indicator_id[6:].upper()
    if name not in WINDOWED and not name.startswith("CDL"):
        return None
    if params.get("matype", 0) != 0:
        return None
    kernel = abstract.Function(name)
    kernel.set_parameters({key: value for key, value in params.items() if key != "source"})
    return kernel.lookback + 1


def native_tail(study, tail, params):
    return {key: values[-1] for key, values in study.compute(frame_for(tail), params).items()}


@dataclass(frozen=True)
class Calculation:
    bars: tuple
    plots: dict


def stream_native(study, history, params):
    size = native_window(study.manifest.indicator_id, params)
    if size is None or not history.bars:
        return study.compute(frame_for(history), params)
    bars = tuple(history.bars)
    key = (history.market, history.symbol, history.timeframe, history.adjustment, history.source,
           study.manifest.indicator_id, tuple(sorted(params.items())), bars[0].timestamp)
    with LOCK:
        previous = CACHE.get(key)
        if previous:
            CACHE.move_to_end(key)
    if previous and previous.bars == bars:
        return dict(previous.plots)
    if previous and len(bars) >= len(previous.bars) and len(bars) <= len(previous.bars) + 8:
        prefix = len(previous.bars) - 1
        if bars[:prefix] == previous.bars[:prefix] and bars[prefix].timestamp == previous.bars[prefix].timestamp:
            plots = {name: list(values[:prefix]) for name, values in previous.plots.items()}
            for index in range(prefix + 1, len(bars) + 1):
                tail = history.model_copy(update={"bars": list(bars[max(0, index - size):index])})
                for name, value in native_tail(study, tail, params).items():
                    plots[name].append(value)
        else:
            plots = study.compute(frame_for(history), params)
    else:
        plots = study.compute(frame_for(history), params)
    with LOCK:
        CACHE[key] = Calculation(bars, plots)
        CACHE.move_to_end(key)
        if len(CACHE) > CACHE_SIZE:
            CACHE.popitem(last=False)
    return dict(plots)
