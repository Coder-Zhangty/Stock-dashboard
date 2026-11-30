import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.market_series import router
from app.services import market_gateway as gateway
from app.services.indicator_clock import bar_bounds, containing_bar


def row(day, price, **overrides):
    return dict(trade_date=day, open=price, close=price, high=price + 1, low=price - 1, volume=100) | overrides


def stamp(iso):
    return int(datetime.fromisoformat(iso).replace(tzinfo=timezone.utc).timestamp()) * 1000


class FixtureAdapter(gateway.BaseMarketAdapter):
    timeframes = {"1D"}

    async def fetch(self, symbol, timeframe, count):
        start = 1 if symbol == "NVDA" else 2
        return [row(f"2026-01-{day:02}", 20 if symbol == "NVDA" else 10)
                for day in range(start, 28)], "unadjusted", "fixture"


def test_normalization_orders_deduplicates_and_checks_prices():
    rows = [
        row("2026-01-04 09:45", 9), row("2026-01-04 09:45", 10),
        row("2026-01-04 10:00", 10, high=2), row("2026-01-04 10:15", 0),
    ]
    bars = gateway.normalize(rows, "CN", "15m")
    assert len(bars) == 1
    assert bars[0].timestamp == int(datetime(2026, 1, 4, 1, 30, tzinfo=timezone.utc).timestamp()) * 1000
    assert bars[0].close == 10


def test_weekly_date_labels_match_across_provider_sessions():
    china = gateway.normalize([row("2026-01-09", 10)], "CN", "1W")
    us = gateway.normalize([row("2026-01-05", 20)], "US", "1W")
    assert china[0].timestamp == us[0].timestamp


def test_synthetic_bounds_join_and_indicators(monkeypatch):
    monkeypatch.setitem(gateway.ADAPTERS, "US", FixtureAdapter())
    monkeypatch.setattr(gateway, "SERIES_CACHE", gateway.OrderedDict())
    result = asyncio.run(gateway.load_series("NVDA / QQQ", "US", "1D", 50, True))
    assert result.market == "SYNTHETIC"
    assert result.volume_unit == "none"
    # The fixture includes weekends and US holidays; only actual joint sessions are eligible.
    assert len(result.bars) == 17
    assert result.bars[0].close == 2
    assert result.bars[0].high == pytest.approx(21 / 9)
    assert result.bars[0].low == pytest.approx(19 / 11)
    assert all(bar.volume == 0 for bar in result.bars)
    assert all(len(series) == len(result.bars) for series in result.indicators.values())
    assert result.indicators["ma5"][:4] == [None] * 4
    assert result.breaks


def test_operator_precedence_and_invalid_denominators(monkeypatch):
    monkeypatch.setitem(gateway.ADAPTERS, "US", FixtureAdapter())
    monkeypatch.setattr(gateway, "SERIES_CACHE", gateway.OrderedDict())
    spread = asyncio.run(gateway.load_series("NVDA - QQQ * QQQ", "US", "1D", 50))
    assert spread.bars[0].close == -80
    invalid = asyncio.run(gateway.load_series("NVDA / (QQQ - QQQ)", "US", "1D", 50))
    assert invalid.bars == []


@pytest.mark.parametrize("text", ["NVDA // QQQ", "NVDA /", "NVDA( AAPL )", "NVDA / ../../host"])
def test_rejects_invalid_syntax(text):
    with pytest.raises(ValueError):
        gateway.parse_expression(text, "US")


def test_route_reports_unsupported_market_period():
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    response = client.get("/api/market/series", params={"symbol": "600519", "market": "CN", "timeframe": "1m"})
    assert response.status_code == 422
    assert response.json()["detail"] == "CN does not support 1m"
    assert client.get("/api/market/series", params={"symbol": "BTC-USD", "market": "CRYPTO", "timeframe": "1s"}).status_code == 422


def test_crypto_retries_with_a_provider_volume_unit(monkeypatch):
    async def offline(*args):
        raise httpx.ReadTimeout("fixture")

    async def fallback(*args):
        return [row("2026-01-02", 20)]

    monkeypatch.setattr(gateway.CryptoAdapter, "_coinbase", offline)
    monkeypatch.setattr(gateway.us_market_service, "get_us_kline", fallback)
    monkeypatch.setattr(gateway, "SERIES_CACHE", gateway.OrderedDict())
    result = asyncio.run(gateway.load_series("BTC-USD", "CRYPTO", "1D", 10))
    assert result.source == "yahoo"
    assert result.volume_unit == "provider"


def test_intraday_aggregation_keeps_short_session_bar_and_leaves_missing_bucket_empty(monkeypatch):
    first = datetime(2025, 11, 28, 14, 30, tzinfo=timezone.utc)  # 09:30 ET, Thanksgiving Friday.
    rows = []
    for i in range(14):
        if i == 4:  # Missing one of the three children of the 15:15 UTC candle.
            continue
        opening = first + timedelta(minutes=i * 15)
        rows.append(row(opening.isoformat(), 20 + i, timestamp=int(opening.timestamp() * 1000), close=20.5 + i))

    async def fetch(symbol, period, limit):
        assert (symbol, period, limit) == ("AAPL", "15min", 24)
        return rows

    monkeypatch.setattr(gateway.us_market_service, "get_us_kline", fetch)
    monkeypatch.setattr(gateway, "SERIES_CACHE", gateway.OrderedDict())
    result = asyncio.run(gateway.load_series("AAPL", "US", "45m", 6))
    assert result.timeframe == "45m"
    assert result.aggregated_from == "15m"
    assert result.source == "yahoo"
    assert [bar.timestamp for bar in result.bars] == [
        stamp(f"2025-11-28T{hour}") for hour in ("14:30", "16:00", "16:45", "17:30")
    ]
    assert result.bars[0].model_dump() == dict(
        timestamp=stamp("2025-11-28T14:30"), open=20, high=23, low=19, close=22.5, volume=300,
    )
    assert result.bars[-1].volume == 200  # 30-minute final candle ends at the exchange close.
    assert result.breaks == [stamp("2025-11-28T16:00")]
    assert bar_bounds(("US",), "45m", result.bars[-1].timestamp)[1] == stamp("2025-11-28T18:00")


def test_cn_intraday_aggregation_never_crosses_lunch():
    expected_hours = ("11:15", "11:30", "13:15", "13:30", "13:45")
    rows = [row(f"2025-09-02 {hour}", 20 + index) for index, hour in enumerate(expected_hours)]
    bars = gateway.normalize(rows, "CN", "15m")
    result = gateway.aggregate_bars(bars, "CN", "45m", "15m", stamp("2025-09-02T07:00"))
    assert [(bar.timestamp, bar.volume) for bar in result] == [
        (stamp("2025-09-02T03:00"), 200),
        (stamp("2025-09-02T05:00"), 300),
    ]


def test_calendar_aggregation_uses_complete_anchored_months_and_weeks(monkeypatch):
    async def fetch(_symbol, period, limit, *, forward):
        assert (period, limit, forward) == ("monthly", 15, True)
        return [
            row(f"2025-{month:02d}-15", 10 + month, adjustment="forward")
            for month in (2, 3, 4, 5, 6, 7, 9)
        ]

    monkeypatch.setattr(gateway.hk_market_service, "get_tencent_calendar_kline", fetch)
    monkeypatch.setattr(gateway, "SERIES_CACHE", gateway.OrderedDict())
    result = asyncio.run(gateway.load_series("600519", "CN", "3M", 3, adjustment="forward"))
    assert result.adjustment == "forward"
    assert result.aggregated_from == "1M"
    assert len(result.bars) == 1
    assert result.bars[0].model_dump() == dict(
        timestamp=stamp("2025-04-01"), open=14, high=17, low=13, close=16, volume=30_000,
    )
    assert containing_bar(("CN",), "3M", stamp("2025-05-15")) == bar_bounds(("CN",), "3M", stamp("2025-04-01"))

    daily = gateway.normalize([row(f"2025-11-{day:02}", day) for day in range(17, 24)], "CRYPTO", "1D")
    assert not gateway.aggregate_bars(daily, "CRYPTO", "1W", "1D", stamp("2025-11-23T23:59"))
    weekly = gateway.aggregate_bars(daily, "CRYPTO", "1W", "1D", stamp("2025-11-24T00:00"))
    assert len(weekly) == 1
    assert weekly[0].timestamp == stamp("2025-11-17")
    assert weekly[0].close == 23
