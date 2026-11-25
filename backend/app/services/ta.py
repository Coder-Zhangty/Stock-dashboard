"""Causal OHLCV operators. Unavailable values are NaN, including unknown signals."""
from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd
from numpy.typing import NDArray

Series = NDArray[np.float64]


def series(values) -> Series:
    data = np.asarray(values, dtype=np.float64)
    if data.ndim != 1:
        raise ValueError("Expected a one-dimensional series")
    return np.where(np.isfinite(data), data, np.nan)


def _aligned(*arrays) -> tuple[Series, ...]:
    data = tuple(series(array) for array in arrays)
    if any(len(array) != len(data[0]) for array in data):
        raise ValueError("Series lengths differ")
    return data


def _window_size(length: int) -> int:
    if isinstance(length, bool) or not isinstance(length, (int, np.integer)) or length < 1:
        raise ValueError("Window length must be a positive integer")
    return int(length)


def _rolling(src, length: int):
    size = _window_size(length)
    return pd.Series(series(src)).rolling(size, min_periods=size)


def sma(src, length: int) -> Series:
    return _rolling(src, length).mean().to_numpy()


def wma(src, length: int) -> Series:
    window = _rolling(src, length)
    weights = np.arange(1, length + 1, dtype=float)
    return window.apply(lambda values: np.dot(values, weights) / weights.sum(), raw=True).to_numpy()


def highest(src, length: int) -> Series:
    return _rolling(src, length).max().to_numpy()


def lowest(src, length: int) -> Series:
    return _rolling(src, length).min().to_numpy()


def stdev(src, length: int) -> Series:
    return _rolling(src, length).std(ddof=0).to_numpy()


def _recursive(src, length: int, alpha: float) -> Series:
    data = series(src)
    seeds = sma(data, length)
    output = np.full(len(data), np.nan)
    previous = np.nan
    for index, value in enumerate(data):
        if np.isfinite(value) and np.isfinite(previous):
            previous += alpha * (value - previous)
        else:
            previous = seeds[index]
        output[index] = previous
    return output


def ema(src, length: int) -> Series:
    return _recursive(src, length, 2 / (_window_size(length) + 1))


def rsi(src, length: int) -> Series:
    alpha = 1 / _window_size(length)
    data = series(src)
    changes = np.diff(data, prepend=np.nan)
    gains = _recursive(np.maximum(changes, 0), length, alpha)
    losses = _recursive(np.maximum(-changes, 0), length, alpha)
    output = np.full(len(data), np.nan)
    valid = np.isfinite(gains) & np.isfinite(losses)
    total = gains + losses
    np.divide(100 * gains, total, out=output, where=valid & (total != 0))
    output[valid & (total == 0)] = 50
    return output


def macd(src, fast: int, slow: int, signal: int) -> tuple[Series, Series, Series]:
    if fast >= slow:
        raise ValueError("MACD fast period must be less than its slow period")
    difference = ema(src, fast) - ema(src, slow)
    average = ema(difference, signal)
    return difference, average, difference - average


def stoch(high, low, close, k: int, d: int, smooth: int) -> tuple[Series, Series]:
    high, low, close = _aligned(high, low, close)
    upper, lower = highest(high, k), lowest(low, k)
    span = upper - lower
    raw = np.full(len(close), np.nan)
    valid = np.isfinite(span) & np.isfinite(close)
    np.divide(100 * (close - lower), span, out=raw, where=valid & (span != 0))
    raw[valid & (span == 0)] = 50
    k_values = sma(raw, smooth)
    return k_values, sma(k_values, d)


def atr(high, low, close, length: int) -> Series:
    alpha = 1 / _window_size(length)
    high, low, close = _aligned(high, low, close)
    previous = np.r_[np.nan, close][:-1]
    ranges = np.fmax(high - low, np.fmax(abs(high - previous), abs(low - previous)))
    ranges[~(np.isfinite(high) & np.isfinite(low) & np.isfinite(close))] = np.nan
    return _recursive(ranges, length, alpha)


def bollinger_bands(src, length: int, mult: float) -> tuple[Series, Series, Series]:
    basis = sma(src, length)
    spread = stdev(src, length) * mult
    return basis + spread, basis, basis - spread


def vwap(high, low, close, volume, sessions: Sequence | None = None) -> Series:
    high, low, close, volume = _aligned(high, low, close, volume)
    price = (high + low + close) / 3
    valid = np.isfinite(price) & np.isfinite(volume) & (volume >= 0)
    groups = np.zeros(len(price)) if sessions is None else np.asarray(sessions)
    if groups.shape != price.shape:
        raise ValueError("Session labels must align with prices")
    sizes = pd.Series(np.where(valid, volume, 0)).groupby(groups, sort=False).cumsum().to_numpy()
    weighted = pd.Series(np.where(valid, volume * price, 0)).groupby(groups, sort=False).cumsum().to_numpy()
    output = np.full(len(price), np.nan)
    np.divide(weighted, sizes, out=output, where=valid & (sizes > 0))
    return output


def _cross(a, b, upward: bool) -> Series:
    a, b = _aligned(a, b)
    output = np.full(len(a), np.nan)
    delta = a - b
    valid = np.isfinite(delta[1:]) & np.isfinite(delta[:-1])
    new, old = delta[1:][valid], delta[:-1][valid]
    output[1:][valid] = (new > 0) & (old <= 0) if upward else (new < 0) & (old >= 0)
    return output


def crossover(a, b) -> Series:
    return _cross(a, b, True)


def crossunder(a, b) -> Series:
    return _cross(a, b, False)
