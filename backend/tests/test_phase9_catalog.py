from collections import Counter, defaultdict
from datetime import date

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import indicator
from app.core import database
from app.schemas.market_series import OHLCVBar
from app.services import indicator_engine as engine, indicator_financials as fundamentals
from app.services.indicator_catalog import probe_frame


@pytest.fixture(scope="module")
def frame():
    data = probe_frame()
    data["hl2"] = (data.high + data.low) / 2
    data["hlc3"] = (data.high + data.low + data.close) / 3
    data["ohlc4"] = (data.open + data.high + data.low + data.close) / 4
    return data


def stamps(data):
    return [stamp.value // 1_000_000 for stamp in data.index]


def test_catalog_is_typed_and_every_ohlcv_study_has_real_output(frame):
    assert len(engine.REGISTRY) >= 500
    catalog = engine.catalog()
    assert len({item.indicator_id for item in catalog}) == len(catalog)
    counts = Counter(item.provider for item in catalog)
    assert counts["TA-Lib"] >= 150 and counts["pandas-ta"] >= 130
    assert counts["Trading Studies"] >= 90 and counts["Statements"] >= 50
    assert sum(item.provider == "TA-Lib" and item.subcategory == "Candlesticks" for item in catalog) >= 60
    assert "bl" in engine.REGISTRY["boll"].aliases
    for entry in catalog:
        assert entry.name == entry.name_zh and entry.inputs == entry.inputs_schema and entry.description
    for id_, study in engine.STUDIES.items():
        params = engine.validate_params(study.manifest, {})
        result = engine.serialize_payload(study.manifest, stamps(frame), study.compute(frame, params), params)
        assert result.plots and any(any(point is not None for point in plot.data) for plot in result.plots), id_


def test_catalog_studies_do_not_repaint_when_future_prices_arrive(frame):
    cutoff = 285
    for study_id, study in engine.STUDIES.items():
        params = engine.validate_params(study.manifest, {})
        full = study.compute(frame, params)
        prefix = study.compute(frame.iloc[:cutoff], params)
        for plot in study.manifest.plots:
            values = full[plot.id]
            reference = prefix[plot.id]
            if plot.type in {"zones", "segments"}:
                assert values[:cutoff] == reference, study_id
            elif plot.type == "band":
                assert all(np.allclose(np.asarray(output)[:cutoff], earlier, equal_nan=True)
                           for output, earlier in zip(values, reference, strict=True)), study_id
            else:
                assert np.allclose(np.asarray(values, dtype=float)[:cutoff], np.asarray(reference, dtype=float), equal_nan=True), study_id


def test_financial_restated_statement_becomes_visible_after_disclosure_date():
    releases = defaultdict(list)
    quarter_ends = (date(2024, 3, 31), date(2024, 6, 30), date(2024, 9, 30), date(2024, 12, 31))
    for start, end, release in zip(
        (date(2024, 1, 1), date(2024, 4, 1), date(2024, 7, 1), date(2024, 10, 1)),
        quarter_ends, (date(2024, 5, 1), date(2024, 8, 1), date(2024, 11, 1), date(2025, 2, 1)),
        strict=True,
    ):
        releases[release] += [("revenue", end, start, 100), ("income", end, start, 25), ("ocf", end, start, 26), ("capex", end, start, 10)]
    releases[date(2025, 2, 1)].append(("shares", quarter_ends[-1], None, 200))
    releases[date(2025, 2, 4)].append(("income", quarter_ends[-1], date(2024, 10, 1), 10))

    def bar(day):
        return OHLCVBar(timestamp=(day - date(1970, 1, 1)).days * 86_400_000, open=50, high=51, low=49, close=50, volume=100)

    bars = [bar(date(2025, 2, i)) for i in (1, 2, 4, 5)]
    value = fundamentals.point_in_time_series(releases, bars)
    assert value["pe_ttm"] == [None, 100, 100, pytest.approx(10_000 / 85)]
    assert value["fcf"] == [None, 64, 64, 64]


def test_china_ttm_uses_only_visible_annual_and_comparative_filings():
    def row(period, notice, value, revision=None):
        return {"REPORT_DATE": period, "NOTICE_DATE": notice, "UPDATE_DATE": revision, "TOTALOPERATEREVE": value,
                "PARENTNETPROFIT": value / 10, "TOTAL_SHARE": 20}

    reports = {fundamentals.CN_SUMMARY: [
        row("2025-12-31", "2026-04-12", 400),
        row("2025-06-30", "2025-08-05", 200, "2026-08-12"),
        row("2026-06-30", "2026-08-12", 230),
    ]}
    bars = [OHLCVBar(timestamp=(date(2026, 8, day) - date(1970, 1, 1)).days * 86_400_000,
                     open=50, high=51, low=49, close=50, volume=100) for day in (11, 12, 13)]
    values = fundamentals.china_point_in_time(reports, bars)
    assert values["ps_ttm"] == [2.5, 2.5, pytest.approx(1000 / 430)]
    assert values["market_cap"] == [1000, 1000, 1000]


def test_yahoo_split_normalized_prices_match_point_in_time_share_counts():
    reported = date(2024, 6, 1)
    split = date(2024, 6, 10)
    releases = {reported: [("revenue", reported, date(2024, 3, 1), 100), ("shares", reported, None, 20)]}
    bars = [OHLCVBar(timestamp=(date(2024, 6, day) - date(1970, 1, 1)).days * 86_400_000,
                     open=50, high=51, low=49, close=50, volume=100) for day in (7, 10, 11)]
    assert fundamentals.point_in_time_series(releases, bars, [(split, 10)])["market_cap"] == [10_000] * 3


def test_batch_keeps_two_instances_and_popularity_counts_visit_once(frame, tmp_path, monkeypatch):
    monkeypatch.setattr(database.settings, "database_url", str(tmp_path / "catalog.db"))
    monkeypatch.setattr(database.settings, "upload_dir", str(tmp_path / "uploads"))
    database.init_db()
    app = FastAPI()
    app.include_router(indicator.router)
    client = TestClient(app)
    bars = [
        {"timestamp": ts, "open": row.open, "high": row.high, "low": row.low, "close": row.close, "volume": row.volume}
        for ts, row in zip(stamps(frame), frame.itertuples(), strict=True)
    ]
    response = client.post("/api/indicators/evaluate", json={
        "market": "US", "symbol": "NVDA", "timeframe": "1D", "volume_unit": "shares", "bars": bars, "studies": [
            {"instance_id": "fast", "indicator_id": "talib_ema", "params": {"timeperiod": 7}},
            {"instance_id": "slow", "indicator_id": "talib_ema", "params": {"timeperiod": 35}},
        ],
    })
    assert response.is_success, response.text
    fast, slow = response.json()
    assert (fast["instance_id"], slow["instance_id"]) == ("fast", "slow")
    assert fast["payload"]["plots"][0]["data"][-1] != slow["payload"]["plots"][0]["data"][-1]
    for _ in range(2):
        assert client.post("/api/indicators/usage", headers={"X-Workspace-Request": "1"},
                           json={"indicator_id": "talib_ema"}).status_code == 204
    assert client.get("/api/indicators/popular").json() == ["talib_ema"]
    with database.get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM indicator_popularity").fetchone()[0] == 1
