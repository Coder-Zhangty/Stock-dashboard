import asyncio
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.market_series import router
from app.services import market_gateway as gateway


def row(day, price, **overrides):
    return dict(trade_date=day, open=price, close=price, high=price + 1, low=price - 1, volume=100) | overrides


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
    response = TestClient(app).get("/api/market/series", params={"symbol": "BTC-USD", "market": "CRYPTO", "timeframe": "1W"})
    assert response.status_code == 422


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
