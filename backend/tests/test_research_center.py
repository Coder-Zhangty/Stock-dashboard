from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.research_center import router
from app.core.config import settings
from app.core.database import init_db
from app.schemas.research_center import Company, Coverage, Observation, ScreenRequest
from app.schemas.research_report import FactRequest
from app.services import research_center as center, research_center_calendar as calendar
from app.services import research_center_finance as finance, research_center_screen as screen, research_center_store as store


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_url", str(tmp_path / "app.db"))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "research_center_features", "f10,calendar,screen,macro")
    monkeypatch.setattr(settings, "research_center_sources", "sec,eastmoney")
    monkeypatch.setattr(settings, "research_center_model_sources", "sec")
    init_db()


def reading(value, end, known, accession, start=None, metric="revenue"):
    return Observation(metric_id=metric, value=value, period_start=start, period_end=end, published_date=known.date(),
                       available_at=known, source=finance.SEC_SOURCE, currency="USD", standard="US GAAP",
                       revision=accession, method="reported")


@pytest.mark.parametrize(("environment", "features", "sources", "enabled"), [
    ("development", None, None, True),
    ("development", "", "", False),
    ("staging", None, None, False),
    ("production", None, None, False),
    ("production", "f10", "eastmoney", True),
])
def test_f10_capability_defaults_and_explicit_override(monkeypatch, environment, features, sources, enabled):
    monkeypatch.setattr(settings, "app_env", environment)
    monkeypatch.setattr(settings, "research_center_features", features)
    monkeypatch.setattr(settings, "research_center_sources", sources)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        capabilities = client.get("/api/v1/research-center/capabilities").json()
    assert capabilities["features"]["f10"] is enabled
    assert capabilities["markets"]["CN"]["financials"] is enabled


def test_cumulative_statements_and_time_point_revisions():
    jan = date(2024, 1, 1)
    q1, q2 = date(2024, 3, 31), date(2024, 6, 30)
    may, aug, nov = (datetime(2024, month, 2, tzinfo=UTC) for month in (5, 8, 11))
    rows = [
        reading(100, q1, may, "first", jan),
        reading(240, q2, aug, "second", jan),
        reading(250, q2, nov, "amended", jan),
        reading(Decimal("0"), q1, may, "first", jan, "diluted_eps"),
        reading(Decimal("2"), q2, aug, "second", jan, "diluted_eps"),
    ]
    assert ("revenue", q2) not in finance.statement_rows(rows, "quarter", may)
    published = finance.statement_rows(rows, "quarter", aug)
    assert published["revenue", q2].value == 140
    assert published["diluted_eps", q1].value == 0
    assert ("diluted_eps", q2) not in published
    revised = finance.statement_rows(rows, "quarter", nov)
    assert revised["revenue", q2].value == 150
    assert revised["revenue", q2].available_at == nov


def test_date_precision_respects_exchange_holiday():
    stamp = finance.date_available("US", date(2024, 7, 3))
    assert stamp == datetime(2024, 7, 5, 13, 30, tzinfo=UTC)


def test_ttm_requires_four_consecutive_fiscal_quarters_and_keeps_balance_snapshots():
    cutoff = datetime(2025, 12, 1, tzinfo=UTC)
    periods = [(date(2024, 9, 29), date(2024, 12, 28)), (date(2024, 12, 29), date(2025, 3, 29)),
               (date(2025, 3, 30), date(2025, 6, 28)), (date(2025, 6, 29), date(2025, 9, 27))]
    rows = [reading(i * 10, end, cutoff, str(i), start) for i, (start, end) in enumerate(periods, 1)]
    assets = reading(500, periods[-1][1], cutoff, "balance", metric="total_assets")
    ttm = finance.financial_statement_rows([*rows, assets], "ttm", cutoff)
    assert ttm["revenue", periods[-1][1]].value == 100
    assert ttm["revenue", periods[-1][1]].period_start == periods[0][0]
    assert ttm["total_assets", periods[-1][1]] == assets
    assert ("revenue", periods[-1][1]) not in finance.financial_statement_rows([rows[0], *rows[2:]], "ttm", cutoff)


def test_filing_reaction_date_uses_the_exchange_close_and_trading_days():
    filing = {"published_date": "2024-07-03", "published_at": "2024-07-03T16:30:00Z"}
    assert finance.filing_session("US", filing) == "2024-07-03"
    filing["published_at"] = "2024-07-03T17:00:00Z"
    assert finance.filing_session("US", filing) == "2024-07-05"
    filing["published_at"] = None
    assert finance.filing_session("US", filing) == "2024-07-05"


def test_f10_median_uses_only_comparable_confirmed_industry_members(monkeypatch):
    day = date(2025, 9, 30)
    cutoff = datetime(2025, 10, 2, tzinfo=UTC)
    def company(code, industry="sector"):
        return Company(market="CN", code=code, name=code, currency="CNY", industry_id=industry, industry_system="fixture")

    def snapshot(code, value, *, industry="sector", method="same"):
        observation = Observation(metric_id="pe_ttm", value=value, unit="multiple", source="fixture", valuation_date=day, method=method)
        return {"instrument": company(code, industry).model_dump(), "metrics": {"pe_ttm": observation.model_dump()}}

    fixtures = {("CN", code): snapshot(code, value, industry=industry, method=method)
                for code, value, industry, method in [("1", 12, "sector", "same"), ("2", 15, "sector", "same"),
                ("3", 20, "sector", "same"), ("4", 80, "different", "same"), ("5", 90, "sector", "different")]}
    monkeypatch.setattr(store, "fundamentals", lambda *_: fixtures)
    target = snapshot("0", 30)
    target["instrument"] = company("0")
    target["metrics"]["pe_ttm"] = Observation.model_validate(target["metrics"]["pe_ttm"])
    assert center.industry_reference([target], ["pe_ttm"], cutoff)["pe_ttm"]["value"] == "15"
    assert center.industry_reference([target], ["pe_ttm"], cutoff)["pe_ttm"]["count"] == 3


def test_cn_distributions_require_completed_issuer_matched_plans():
    base = {"SECURITY_CODE": "600519", "ASSIGN_PROGRESS": "实施分配", "EX_DIVIDEND_DATE": "2024-06-19",
            "NOTICE_DATE": "2024-06-13", "PRETAX_BONUS_RMB": "20", "BONUS_IT_RATIO": "3"}
    splits, cash = finance.cn_distributions([base, base | {"SECURITY_CODE": "OTHER", "BONUS_IT_RATIO": "6"},
                                            base | {"ASSIGN_PROGRESS": "董事会预案", "PRETAX_BONUS_RMB": "100"}],
                                            "600519", date(2024, 1, 1))
    assert [value for _, value in splits] == ["1.3"]
    assert [value for _, value in cash] == ["2"]


def test_competing_refresh_and_expired_or_changed_scope_snapshots(database):
    first = store.claim("finance", "US:AAPL", 10)
    assert first is not None
    assert store.claim("finance", "US:AAPL", 10) is None
    store.finish("finance", "US:AAPL", "wrong", [1], 10)
    assert store.read("finance", "US:AAPL")["payload"] is None
    store.finish("finance", "US:AAPL", first, [2], 10)
    assert store.read("finance", "US:AAPL")["payload"] == "[2]"
    key = store.save_snapshot("screen", "owner", {"value": 3})
    assert store.snapshot(key, "screen", "owner") == {"value": 3}
    with pytest.raises(store.ExpiredSnapshot):
        store.snapshot(key, "screen", "other")
    key = store.save_snapshot("screen", "owner", {}, keep=-1)
    with pytest.raises(store.ExpiredSnapshot):
        store.snapshot(key, "screen", "owner")


def test_bls_uses_authoritative_timezone_and_stable_release_id():
    text = """BEGIN:VCALENDAR
BEGIN:VEVENT
DTSTART;TZID=US-Eastern:20240308T083000
SUMMARY:Employment Situation
UID:employment-pre-dst
END:VEVENT
BEGIN:VEVENT
DTSTART;TZID=US-Eastern:20240312T083000
SUMMARY:Consumer Price Index
UID:cpi-post-dst
STATUS:CANCELLED
END:VEVENT
END:VCALENDAR"""
    first, second = calendar.bls_calendar(text)
    assert first.status == "confirmed" and first.occurred_at is None
    assert first.scheduled_at == datetime(2024, 3, 8, 13, 30, tzinfo=UTC)
    assert second.scheduled_at == datetime(2024, 3, 12, 12, 30, tzinfo=UTC)
    assert second.event_id == "bls:cpi-post-dst" and second.status == "cancelled"


def test_screener_counts_missing_and_sorts_numeric_precision():
    request = ScreenRequest(universes=["custom"], sort="pe_ttm", fundamental_filters=[
        {"metric_id": "pe_ttm", "operator": "gt", "value": "2"},
    ])
    members = {(market, key): key for market, key in (("HK", "00700"), ("US", "AAPL"), ("US", "NVDA"), ("US", "MSFT"))}
    cached = {("US", symbol): {"metrics": {"pe_ttm": {"value": value}}}
              for symbol, value in (("AAPL", "100.0"), ("NVDA", "9.999"), ("MSFT", "1.0"))}
    result, unavailable, excluded, missing = screen.fundamentals_for(members, cached, request, finance.utcnow())
    assert unavailable == excluded == 1 and missing == {"pe_ttm": 1}
    assert [row["code"] for row in screen.ordered(result.values(), request)] == ["NVDA", "AAPL"]


@pytest.mark.asyncio
async def test_snapshots_cannot_cross_markets_or_permission_revisions(database, monkeypatch):
    company = Company(market="US", code="AAPL", name="Apple", currency="USD")
    row = reading(123, date(2024, 3, 31), datetime(2024, 5, 2, tzinfo=UTC), "a")
    key = store.save_snapshot("f10", center.scope_of(company), {"research_facts": center.packed([row])})
    query = FactRequest(symbol="AAPL", market="US", timeframe="1D", research_snapshot_id=key)
    anchors = await center.fact_anchors(query)
    assert anchors["fundamental.revenue"].period_end == row.period_end
    assert anchors["fundamental.revenue"].currency == "USD"
    with pytest.raises(store.ExpiredSnapshot):
        await center.fact_anchors(query.model_copy(update={"symbol": "NVDA"}))
    monkeypatch.setattr(settings, "research_center_model_sources", "")
    with pytest.raises(PermissionError):
        await center.fact_anchors(query)
    monkeypatch.setattr(settings, "research_center_sources", "eastmoney")
    with pytest.raises(store.ExpiredSnapshot):
        await center.fact_anchors(query)


def test_public_api_snapshot_and_auth_boundary(database, monkeypatch):
    now = finance.utcnow()
    company = Company(market="US", code="AAPL", name="Apple", currency="USD")
    dated = reading(200, date(2024, 3, 31), datetime(2024, 5, 2, tzinfo=UTC), "report", date(2024, 1, 1))
    key = store.save_snapshot("finance.sec", "AAPL", {"observations": center.packed([dated])})
    financial = store.Batch({"observations": center.packed([dated])}, Coverage(state="ready", source="SEC EDGAR"), key)

    async def stocks(*args, **kwargs):
        return company, financial, store.missing("Market gateway"), [dated], [], {}, now

    monkeypatch.setattr(center, "gather", stocks)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        api = "/api/v1/research-center"
        response = client.get(f"{api}/instruments/US/AAPL/summary")
        assert response.status_code == 200 and response.json()["financials"][0]["value"] == "200"
        summary_key = response.json()["snapshot_id"]
        rows = client.get(f"{api}/instruments/US/AAPL/financials?snapshot_id={summary_key}")
        assert rows.status_code == 200 and rows.json()["periods"][0]["observations"][0]["value"] == "200"
        assert client.get(f"{api}/instruments/US/MSFT/financials?snapshot_id={summary_key}").status_code == 409
        assert client.get(f"{api}/events?watchlist_only=true").status_code == 401
        monkeypatch.setattr(settings, "research_center_features", "")
        assert client.get(f"{api}/instruments/US/AAPL/summary").status_code == 404
