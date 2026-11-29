"""Contiguous scan inputs and shared compiled kernels for common OHLCV factors."""
from dataclasses import dataclass

import numpy as np
from numba import njit, prange

from app.schemas.market_series import OHLCVBar, StandardOHLCV

FIELDS = ("open", "high", "low", "close", "volume")
SOURCE = {name: i for i, name in enumerate((*FIELDS, "hl2", "hlc3"))}
MA = {"SMA": 0, "EMA": 1, "WMA": 2}
OPERATIONS = {"ma": 0, "volume": 1, "rsi": 2, "atr": 3, "macd": 4, "boll": 5, "ma_cross": 6}


@dataclass
class MarketTensor:
    values: np.ndarray
    timestamps: np.ndarray
    lengths: np.ndarray
    indexes: dict[tuple[str, str], int]

    @classmethod
    def from_histories(cls, histories: list[StandardOHLCV]):
        size = max((len(history.bars) for history in histories), default=0)
        values = np.empty((len(histories), size, len(FIELDS)), dtype=np.float64)
        timestamps = np.empty((len(histories), size), dtype=np.int64)
        lengths = np.empty(len(histories), dtype=np.int32)
        for row, history in enumerate(histories):
            bars = history.bars
            lengths[row] = len(bars)
            values[row, :len(bars)] = [(bar.open, bar.high, bar.low, bar.close, bar.volume) for bar in bars]
            timestamps[row, :len(bars)] = [bar.timestamp for bar in bars]
        return cls(values, timestamps, lengths, {(item.market, item.symbol): i for i, item in enumerate(histories)})

    def update(self, market: str, symbol: str, bar: OHLCVBar):
        row = self.indexes[market, symbol]
        length = int(self.lengths[row])
        tail = self.timestamps[row, length - 1] if length else -1
        if bar.timestamp < tail:
            raise ValueError("Historical corrections require a new tensor snapshot")
        if bar.timestamp == tail:
            index = length - 1
        elif length == self.values.shape[1]:
            if not length:
                raise ValueError("Cannot append to an empty tensor")
            self.values[row, :-1] = self.values[row, 1:]
            self.timestamps[row, :-1] = self.timestamps[row, 1:]
            index = length - 1
        else:
            index = length
            self.lengths[row] += 1
        self.timestamps[row, index] = bar.timestamp
        self.values[row, index] = (bar.open, bar.high, bar.low, bar.close, bar.volume)


@njit(cache=True, inline="always")
def source(bar, column):
    if column < 5:
        return bar[column]
    if column == 5:
        return (bar[1] + bar[2]) / 2
    return (bar[1] + bar[2] + bar[3]) / 3


@njit(cache=True, inline="always")
def average(row, end, period, column, method):
    if end < period:
        return np.nan
    origin = 0 if method == 1 else end - period
    total = 0.0
    for i in range(period):
        total += (i + 1 if method == 2 else 1) * source(row[origin + i], column)
    if method == 2:
        return total / (period * (period + 1) / 2)
    value = total / period
    if method == 1:
        alpha = 2 / (period + 1)
        for i in range(period, end):
            value += (source(row[i], column) - value) * alpha
    return value


@njit(cache=True, inline="always")
def macd_value(row, end, fast, slow, signal, column):
    if end < slow:
        return np.nan, np.nan, np.nan
    short = average(row, slow, fast, column, 1)
    long = average(row, slow, slow, column, 1)
    delta = short - long
    total, value = delta, np.nan
    for i in range(slow, end):
        close = source(row[i], column)
        short += (close - short) * (2 / (fast + 1))
        long += (close - long) * (2 / (slow + 1))
        delta = short - long
        count = i - slow + 2
        if count <= signal:
            total += delta
        if count == signal:
            value = total / signal
        elif count > signal and signal > 1:
            value += (delta - value) * (2 / (signal + 1))
    if signal == 1:
        value = delta
    return delta, value, delta - value


@njit(cache=True, inline="always")
def momentum(row, end, length, column, rsi):
    first = int(rsi)
    if end - first < length:
        return np.nan
    positive = negative = 0.0
    for i in range(first, end):
        if rsi:
            change = source(row[i], column) - source(row[i - 1], column)
            up, down = max(change, 0), max(-change, 0)
        else:
            high, low = row[i, 1], row[i, 2]
            up = high - low if i == 0 else max(high - low, abs(high - row[i - 1, 3]), abs(low - row[i - 1, 3]))
            down = 0.0
        if i - first < length:
            positive += up / length
            negative += down / length
        else:
            positive += (up - positive) / length
            negative += (down - negative) / length
    if rsi:
        return 50.0 if positive + negative == 0 else 100 * positive / (positive + negative)
    return positive


def _kernel(values, lengths, specs):
    results = np.full((len(specs), len(lengths), 3), np.nan)
    for row_index in prange(len(lengths)):
        end = lengths[row_index]
        if not end:
            continue
        row = values[row_index]
        for index in range(len(specs)):
            op, column, n, mode, slow, signal = specs[index]
            if op == 0 or op == 5:
                results[index, row_index, 0] = average(row, end, n, column, mode)
            elif op == 1:
                results[index, row_index, 0] = row[end - 1, 4]
            elif op == 2 or op == 3:
                results[index, row_index, 0] = momentum(row, end, n, column, op == 2)
            elif op == 4:
                delta, signal_line, hist = macd_value(row, end, n, slow, signal, column)
                results[index, row_index, 0] = delta
                results[index, row_index, 1] = signal_line
                results[index, row_index, 2] = hist
            elif op == 6 and end > slow:
                current = average(row, end, n, column, 0) - average(row, end, slow, column, 0)
                previous = average(row, end - 1, n, column, 0) - average(row, end - 1, slow, column, 0)
                results[index, row_index, 0] = current > 0 and previous <= 0
                results[index, row_index, 1] = current < 0 and previous >= 0
    return results


scan_parallel = njit(cache=True, parallel=True, nogil=True)(_kernel)
scan_serial = njit(nogil=True)(_kernel)


PLOTS = {"ma": ("average",), "volume": ("volume",), "rsi": ("rsi",), "atr": ("atr",),
         "macd": ("difference", "signal", "histogram"), "boll": ("basis",), "ma_cross": ("up", "down")}


def tensor_factor(factor):
    clause, manifest, custom, params, _ = factor
    return (not custom and clause.plot_id in PLOTS.get(manifest.indicator_id, ())
            and (manifest.indicator_id != "boll" or params["show_basis"]))


def factors_on_tensor(factors, histories=None, *, tensor=None, lengths=None):
    specs = {}
    for factor in factors:
        _, manifest, _, params, _ = factor
        id_ = manifest.indicator_id
        key = (id_, tuple(sorted(params.items())))
        if key in specs or not tensor_factor(factor):
            continue
        specs[key] = (OPERATIONS[id_], SOURCE[params.get("source", "close")], params.get("length", params.get("fast", 1)),
                      MA[params.get("method", "SMA")], params.get("slow", 0), params.get("signal", 0))
    if not specs or tensor is None and not histories:
        return {}
    if tensor is None:
        tensor = MarketTensor.from_histories(histories)
    evaluate = scan_parallel if len(tensor.lengths) >= 256 else scan_serial
    result = evaluate(tensor.values, tensor.lengths if lengths is None else lengths, np.asarray(list(specs.values()), dtype=np.int64))
    return {key: {name: result[i, :, plot] for plot, name in enumerate(PLOTS[key[0]])} for i, key in enumerate(specs)}
