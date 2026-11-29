from collections import OrderedDict

import numpy as np
from talib import abstract

from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.schemas.research import Factor
from app.services.indicator_catalog import probe_frame
from app.services.indicator_engine import REGISTRY, STUDIES, compute_builtin, validate_params
from app.services.indicator_native_window import native_tail, native_window, stream_native
from app.services.market_tensor import MarketTensor, PLOTS, factors_on_tensor


def test_tensor_matches_classic_kernels_and_updates_only_its_last_slot():
    frame = probe_frame(100)
    bars = [OHLCVBar(timestamp=day.value // 1_000_000, **row) for day, row in zip(frame.index, frame.to_dict("records"), strict=True)]
    histories = [StandardOHLCV(symbol=symbol, market="US", timeframe="1D", bars=bars[offset:],
                               source="fixture", adjustment="unadjusted", volume_unit="shares")
                 for symbol, offset in [("NVDA", 0), ("MSFT", 40), ("AMZN", 90)]]
    cases = {"ma": {"method": "WMA", "source": "hlc3"}, "volume": {}, "rsi": {}, "atr": {},
             "macd": {}, "boll": {}, "ma_cross": {}}
    factors = [(Factor(indicator_id=id_, plot_id=PLOTS[id_][0], operator="gt"),
                REGISTRY[id_], None, validate_params(REGISTRY[id_], options), False) for id_, options in cases.items()]
    output = factors_on_tensor(factors, histories)
    for _, manifest, _, parameters, _ in factors:
        id_ = manifest.indicator_id
        matrix = output[id_, tuple(sorted(parameters.items()))]
        for row, history in enumerate(histories):
            canonical = compute_builtin(id_, history, parameters)
            for key, vector in matrix.items():
                np.testing.assert_allclose(vector[row], canonical[key][-1], atol=1e-9, rtol=0, equal_nan=True)
    tensor = MarketTensor.from_histories(histories)
    assert tensor.values.flags.c_contiguous and np.shares_memory(tensor.values, tensor.values[1, :, 3])
    prior = tensor.values[1].copy()
    tensor.update("US", "MSFT", bars[-1].model_copy(update={"volume": 17}))
    assert tensor.values[1, 59, 4] == 17
    np.testing.assert_array_equal(tensor.values[1, :59], prior[:59])


def test_reflected_numeric_studies_against_talib_reference():
    frame = probe_frame()
    expected = OrderedDict()
    for id_, study in STUDIES.items():
        if not id_.startswith("talib_") or study.manifest.has_signals:
            continue
        name = id_[6:].upper()
        if name in {"ACOS", "ASIN", "EXP", "MAXINDEX", "MININDEX", "MINMAXINDEX", "MAVP"}:
            continue
        kernel = abstract.Function(name)
        params = validate_params(study.manifest, {})
        reference = kernel(frame, **{key: value for key, value in params.items() if key != "source"})
        actual = study.compute(frame, params)
        if getattr(reference, "ndim", None) == 1:
            reference = [reference]
        else:
            reference = [reference.iloc[:, index] for index in range(reference.shape[1])]
        for value, baseline in zip(actual.values(), reference, strict=True):
            assert len(value) == len(frame)
            np.testing.assert_allclose(value, baseline, atol=1e-9, rtol=0, equal_nan=True, err_msg=name)
        expected[id_] = True
        if len(expected) >= 50:
            break
    assert len(expected) >= 50


def test_windowed_native_ticks_match_full_talib_series_on_fifty_studies():
    frame = probe_frame(155)
    bars = [OHLCVBar(timestamp=day.value // 1_000_000, **row) for day, row in zip(frame.index, frame.to_dict("records"), strict=True)]
    history = StandardOHLCV(symbol="V4FIX", market="US", timeframe="1D", bars=bars, adjustment="provider",
                           volume_unit="shares", source="chart")
    tested = 0
    for id_, study in STUDIES.items():
        if not id_.startswith("talib_"):
            continue
        params = validate_params(study.manifest, {})
        window = native_window(id_, params)
        if window is None:
            continue
        reference = study.compute(frame, params)
        ticks = {key: [] for key in reference}
        for index in range(1, len(bars) + 1):
            local = history.model_copy(update={"bars": bars[max(0, index - window):index]})
            for key, value in native_tail(study, local, params).items():
                ticks[key].append(value)
        for key, values in ticks.items():
            assert len(values) == len(bars)
            np.testing.assert_allclose(values, reference[key], atol=1e-9, rtol=0, equal_nan=True, err_msg=id_)
        tested += 1
        if tested >= 56:
            break
    assert tested >= 50

    id_ = "talib_sma"
    study = STUDIES[id_]
    params = validate_params(study.manifest, {"timeperiod": 15})
    before = history.model_copy(update={"bars": bars[:-1]})
    stream_native(study, before, params)
    modified = bars[-2].model_copy(update={"close": bars[-2].open})
    updated = history.model_copy(update={"bars": [*bars[:-2], modified, bars[-1]]})
    compared = compute_builtin(id_, updated, params)
    np.testing.assert_allclose(stream_native(study, updated, params)["real"], compared["real"], atol=1e-9, rtol=0, equal_nan=True)
