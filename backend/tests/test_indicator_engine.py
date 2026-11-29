from datetime import datetime

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.indicator import router
from app.schemas.indicator import IndicatorCalculation
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.services import ta
from app.services.indicator_clock import bar_bounds
from app.services.indicator_engine import REGISTRY, compute_builtin, compute_confirmed, compute_intrabar, serialize_payload, validate_params


def ms(iso):
    return int(datetime.fromisoformat(iso).timestamp() * 1000)


def market(stamps, timeframe="1D", market="US", prices=None):
    return StandardOHLCV(
        symbol="NVDA", market=market, timeframe=timeframe, adjustment="unadjusted", source="fixture", volume_unit="shares",
        bars=[
            OHLCVBar(timestamp=stamp, open=price, high=price + 1, low=price - 1, close=price, volume=100 + index)
            for index, (stamp, price) in enumerate(zip(stamps, prices or range(100, 100 + len(stamps))))
        ],
    )


def test_window_arithmetic_and_seed_after_missing():
    data = [2, 4, 8, None, 5, 9, 13]
    np.testing.assert_allclose(ta.sma(data, 2), [np.nan, 3, 6, np.nan, np.nan, 7, 11])
    np.testing.assert_allclose(ta.ema(data, 2), [np.nan, 3, 19 / 3, np.nan, np.nan, 7, 11])
    np.testing.assert_allclose(ta.wma([1, 2, 3], 3), [np.nan, np.nan, 14 / 6])
    np.testing.assert_allclose(ta.stdev([1, 3, 5], 2), [np.nan, 1, 1])
    np.testing.assert_allclose(ta.rsi([2, 2, 2, 2], 2), [np.nan, np.nan, 50, 50])
    np.testing.assert_allclose(ta.atr([3, 5, 7], [1, 3, 5], [2, 4, 6], 2), [np.nan, 2.5, 2.75])
    with pytest.raises(ValueError):
        ta.ema(data, -1)
    with pytest.raises(ValueError):
        ta.crossunder(data, [])


def test_volume_windows_and_crossings():
    np.testing.assert_allclose(
        ta.vwap([4, 8, 12, 15], [2, 6, 10, 13], [3, 7, 11, 14], [0, 2, 3, 1], [1, 1, 2, 2]),
        [np.nan, 7, 11, 11.75],
    )
    np.testing.assert_allclose(ta.crossover([2, 1, 4, 3, 1], [2] * 5), [np.nan, 0, 1, 0, 0])
    np.testing.assert_allclose(ta.crossunder([2, 1, 4, 3, 1], [2] * 5), [np.nan, 1, 0, 0, 1])


@pytest.mark.parametrize("key", [key for key, manifest in REGISTRY.items() if manifest.execution == "worker"])
def test_plots_preserve_length_and_prefix(key):
    stamps = [1_700_000_000_000 + index * 86_400_000 for index in range(80)]
    entry = REGISTRY[key]
    params = validate_params(entry, {})
    full = market(stamps)
    first = full.model_copy(update={"bars": full.bars[:35]})
    full_output = serialize_payload(entry, stamps, compute_builtin(key, full, params))
    prefix = serialize_payload(entry, stamps[:35], compute_builtin(key, first, params))
    assert all(len(plot.data) == len(stamps) for plot in full_output.plots)
    for whole, partial in zip(full_output.plots, prefix.plots, strict=True):
        for left, right in zip(whole.data[:35], partial.data, strict=True):
            assert left == pytest.approx(right) if isinstance(right, float) else left == right


def test_daily_value_releases_after_us_early_close_not_at_date_label():
    thursday = ms("2026-11-26T00:00:00+00:00")
    wednesday = ms("2026-11-25T00:00:00+00:00")
    friday = ms("2026-11-27T00:00:00+00:00")
    monday = ms("2026-11-30T00:00:00+00:00")
    base = market([
        ms("2026-11-27T14:30:00+00:00"),
        ms("2026-11-27T17:45:00+00:00"),
        ms("2026-11-27T18:00:00+00:00"),  # early close; after-hours row.
        ms("2026-11-30T14:30:00+00:00"),
    ], "15m")
    higher = market([wednesday, thursday, friday, monday], prices=[100, 200, 300, 400])
    request = IndicatorCalculation(indicator_id="confirmed_mtf", symbol="NVDA", market="US", timeframe="15m")
    params = validate_params(REGISTRY["confirmed_mtf"], {"method": "High"})
    before = compute_confirmed(request, base, higher, params, ms("2026-11-27T17:55:00+00:00"))
    np.testing.assert_allclose(before["confirmed"], [101, 101, np.nan, np.nan])
    after = compute_confirmed(request, base, higher, params, ms("2026-11-30T15:00:00+00:00"))
    np.testing.assert_allclose(after["confirmed"], [101, 101, np.nan, 301])


def test_calendar_cuts_lunch_and_uses_latest_close_of_synthetic_legs():
    hk = bar_bounds(("HK",), "1H", ms("2026-11-27T03:30:00+00:00"))
    assert hk[1] == ms("2026-11-27T04:00:00+00:00")
    assert bar_bounds(("CN",), "15m", ms("2026-11-27T04:00:00+00:00")) is None
    daily = bar_bounds(("HK", "US"), "1D", ms("2026-11-27T00:00:00+00:00"))
    assert daily == (ms("2026-11-27T14:30:00+00:00"), ms("2026-11-27T18:00:00+00:00"))
    assert bar_bounds(("US",), "1W", ms("2026-11-23T00:00:00+00:00"))[1] == daily[1]
    assert bar_bounds(("CRYPTO",), "1D", ms("2026-11-27T00:00:00+00:00"))[1] == ms("2026-11-28T00:00:00+00:00")


def test_intraday_value_only_available_to_next_lower_bar():
    base = market([ms(f"2026-11-27T14:{minute}:00+00:00") for minute in (30, 35, 40, 45, 50, 55)], "5m")
    higher = market([ms("2026-11-27T14:30:00+00:00"), ms("2026-11-27T14:45:00+00:00")], "15m", prices=[20, 80])
    request = IndicatorCalculation(indicator_id="confirmed_mtf", symbol="NVDA", market="US", timeframe="5m")
    params = validate_params(REGISTRY["confirmed_mtf"], {"method": "High", "timeframe": "15m"})
    output = compute_confirmed(request, base, higher, params, ms("2026-11-27T14:56:00+00:00"))
    np.testing.assert_allclose(output["confirmed"], [np.nan, np.nan, np.nan, 21, 21, 21])


def test_virtual_mtf_uses_only_arrived_lower_bars_and_previous_completed_seeds():
    stamps = [ms(f"2026-11-27T14:{minute}:00+00:00") for minute in (30, 35, 40, 45, 50, 55)]
    base = market(stamps, "5m", prices=[20, 17, 23, 10, 12, 9])
    higher = market(stamps[::3], "15m", prices=[90, 99])
    request = IndicatorCalculation(indicator_id="intrabar_mtf", symbol="NVDA", market="US", timeframe="5m")
    params = validate_params(REGISTRY[request.indicator_id], {"method": "High", "timeframe": "15m"})
    full = compute_intrabar(request, base, higher, params, stamps[-1] + 300_000)["virtual"]
    np.testing.assert_allclose(full, [21, 21, 24, 11, 13, 13])
    for size in range(1, len(stamps)):
        sliced = base.model_copy(update={"bars": base.bars[:size]})
        np.testing.assert_allclose(compute_intrabar(request, sliced, higher, params, stamps[size - 1])["virtual"], full[:size])
    partial = base.model_copy(update={"bars": base.bars[1:]})
    assert np.isnan(compute_intrabar(request, partial, higher, params, stamps[-1])["virtual"][:2]).all()
    ema = compute_intrabar(request, base, higher, {**params, "method": "EMA", "length": 2}, stamps[-1])["virtual"]
    np.testing.assert_allclose(ema, [np.nan] * 3 + [50, 51, 49.5])


def test_api_parameters_are_strict(monkeypatch):
    from app.services import indicator_engine

    async def fake_load(*args):
        return market([1_700_000_000_000 + i * 86_400_000 for i in range(7)])

    monkeypatch.setattr(indicator_engine, "load_series", fake_load)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    assert len(client.get("/api/indicators").json()) == len(REGISTRY)
    request = {"indicator_id": "ma", "symbol": "NVDA", "market": "US", "timeframe": "1D"}
    result = client.post("/api/indicators/calculate", json=request | {"params": {"length": 3}})
    assert result.status_code == 200
    assert result.json()["plots"][0]["data"] == [None, None, 101, 102, 103, 104, 105]
    for params in ({"length": "3"}, {"length": True}, {"length": 3.5}, {"length": 201}, {"typo": 1}):
        assert client.post("/api/indicators/calculate", json=request | {"params": params}).status_code == 422
    assert client.post("/api/indicators/calculate", json=request | {"indicator_id": "confirmed_mtf"}).status_code == 422
