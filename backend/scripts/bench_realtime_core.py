"""Compare the native ABI with TA-Lib after every provisional or closed update."""
import argparse
import ctypes as ct
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter_ns

import numpy as np
import talib

START = 1_800_000_000_000
CASES = [
    *((0, 0, length, 1, 1, 1.) for length in (5, 20, 50, 120)),
    *((0, 0, length, 1, 1, 2.) for length in (5, 25)),
    *((1, 0, length, 1, 1, 1.) for length in (7, 14, 28)),
    *((2, 0, length, 1, 1, 0.) for length in (10, 50)),
    *((5, 0, length, 1, 1, 1.) for length in (14, 21)),
    (3, 0, 12, 26, 9, 1.),
    (4, 0, 20, 1, 1, 2.),
]


def bind(path):
    native = ct.CDLL(str(Path(path).resolve()))
    native.rt_new.argtypes, native.rt_new.restype = [ct.c_uint], ct.c_void_p
    native.rt_add.argtypes = [ct.c_void_p, *([ct.c_uint] * 5), ct.c_double]
    native.rt_apply.argtypes = [ct.c_void_p, *([ct.c_double] * 6), ct.c_uint]
    native.rt_values.argtypes, native.rt_values.restype = [ct.c_void_p], ct.POINTER(ct.c_double)
    native.rt_free.argtypes, native.rt_free.restype = [ct.c_void_p], None
    return native


def reference(kind, length, other, signal, option, high, low, close):
    if kind == 0:
        return [(talib.EMA if option == 1 else talib.WMA)(close, length)[-1]]
    if kind == 1:
        return [talib.RSI(close, length)[-1]]
    if kind == 2:
        return [talib.MAX(high, length)[-1], talib.MIN(low, length)[-1]]
    if kind == 3:
        return [line[-1] for line in talib.MACD(close, fastperiod=length, slowperiod=other, signalperiod=signal)]
    if kind == 4:
        upper, center, lower = talib.BBANDS(close, timeperiod=length, nbdevup=option, nbdevdn=option)
        return [upper[-1], lower[-1], center[-1]]
    return [talib.ATR(high, low, close, length)[-1]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library")
    path = parser.parse_args().library
    kernel = bind(path)
    engine = kernel.rt_new(1)
    timings, maximum = [], 0.
    tape = np.empty((500, 3), dtype=np.float64)
    try:
        for case in CASES:
            assert kernel.rt_add(engine, *case) >= 0
        readout = np.ctypeslib.as_array(kernel.rt_values(engine), shape=(len(CASES), 3))
        for index in range(500):
            opening = 120 + 5 * np.sin(index * .17) + index * .01
            for tick in range(11):
                stamp = START + 300_000 * index
                close = opening + np.sin(tick * .33 + index * .14)
                high, low = max(opening, close) + 1.15, min(opening, close) - 1.30
                start = perf_counter_ns()
                assert kernel.rt_apply(engine, stamp, opening, high, low, close, tick + 1, int(tick == 10)) == 0
                timings.append(perf_counter_ns() - start)
                tape[index] = (high, low, close)
                columns = [np.ascontiguousarray(col) for col in tape[:index + 1].T]
                for slot, (kind, _, length, other, signal, option) in enumerate(CASES):
                    expected = np.asarray(reference(kind, length, other, signal, option, *columns))
                    actual = readout[slot, :len(expected)]
                    assert np.array_equal(np.isnan(actual), np.isnan(expected))
                    both = np.isfinite(expected)
                    if np.any(both):
                        maximum = max(maximum, float(np.max(np.abs(expected[both] - actual[both]))))
        assert maximum < 1e-9, maximum
        assert kernel.rt_apply(engine, stamp, opening, high, low, close, 1, 0) == -2
        p95 = quantiles(timings, n=100)[94] / 1e6
        print(f"15 indicators, 5000 updates / 500 closes, max TA-Lib deviation {maximum:.3g}; "
              f"native median {median(timings) / 1e6:.4f} ms, P95 {p95:.4f} ms")
        assert p95 < 1
    finally:
        kernel.rt_free(engine)


if __name__ == "__main__":
    main()
