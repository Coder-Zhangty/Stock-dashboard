from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import json
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.institutional import router
from app.core.config import settings
from app.schemas.institutional import Edge, EDBPoint, Record, Report
from app.schemas.research_center import Observation
from app.services import institutional_finance, institutional_flows, institutional_indicators, institutional_research, institutional_store, market_sentiment
from app.services import indicator_engine, research_center_finance as finance


def test_financial_audit_retains_evidence_and_financial_cutoff():
    end = date(2025, 3, 31)
    previous = date(2024, 3, 31)
    now = datetime(2025, 6, 1, tzinfo=UTC)
    def row(key, value, period):
        return Observation(metric_id=key, value=value, currency="USD", standard="US GAAP", period_end=period,
                           period_start=date(period.year, 1, 1) if key == "revenue" else None,
                           available_at=now - timedelta(days=1), source="SEC EDGAR")
    rows = [row("revenue", 125, end), row("revenue", 100, previous), row("receivables", 185, end),
            row("receivables", 100, previous), row("goodwill", 40, end), row("equity_attributable", 100, end)]
    flags = {flag["id"]: flag for flag in institutional_finance.audit(rows, now)}
    assert flags["receivables_vs_revenue"]["status"] == "flag"
    assert flags["receivables_vs_revenue"]["value"] == 60
    assert len(flags["receivables_vs_revenue"]["evidence"]) == 4
    assert flags["goodwill_to_equity"]["status"] == "flag"
    assert flags["inventory_days"]["status"] == "unavailable"
    assert all(flag["status"] == "unavailable" for flag in institutional_finance.audit(rows, now-timedelta(days=3)))


def test_consensus_never_uses_post_release_revision_or_mixed_currency():
    published = datetime(2026, 11, 1, tzinfo=UTC)
    actual = Observation(metric_id="diluted_eps", value="2", currency="USD", source="SEC",
                         period_start=date(2026, 7, 1), period_end=date(2026, 9, 30), available_at=published)
    amendment = actual.model_copy(update={"available_at": published + timedelta(days=2), "value": Decimal("3")})
    assert institutional_research.first_release_eps([amendment, actual], published + timedelta(days=3)) == actual
    def estimate(firm, price, currency="USD", offset=-1):
        return {"period": "2026-09-30", "available_at": (published + timedelta(days=offset)).isoformat(), "currency": currency,
                "numbers": {"eps": price}, "labels": {"firm": firm, "period_kind": "quarter", "eps_basis": "diluted"}}
    result = institutional_research.consensus([estimate("A", "7", offset=1), estimate("A", "1"),
                                               estimate("B", "1.5"), estimate("C", "8", currency="HKD")],
                                              [], published + timedelta(days=2), actual)
    assert result["surprise"]["firms"] == 2
    assert result["surprise"]["estimate"] == Decimal("1.25")
    assert result["surprise"]["result"] == "BEAT"


def test_valuation_percentile_requires_coverage_for_each_window():
    day = date(2026, 12, 2)
    current = Observation(metric_id="pe_ttm", value="20", source="SEC", valuation_date=day)
    stored = []
    for i in range(1, 157):
        when = day - timedelta(days=7*i)
        timestamp = datetime.combine(when, datetime.min.time(), UTC)
        stored.append((finance.millis(timestamp), {"pe_ttm": current.model_copy(update={"value": Decimal(15 if i % 2 else 25)})}))
    result = institutional_finance.ranks(list(reversed(stored)), {"pe_ttm": current}, datetime(2026, 12, 2, tzinfo=UTC))
    assert result["pe_ttm"]["percentiles"]["3"]["rank"] == Decimal("0.5")
    assert result["pe_ttm"]["percentiles"]["5"]["rank"] is None
    assert result["pe_ttm"]["percentiles"]["10"]["rank"] is None


def test_sentiment_requires_every_sleeve_and_uses_prior_baseline():
    start = datetime(2025, 1, 1, tzinfo=UTC)
    names = {name for _, factors in market_sentiment.MARKETS["US"] for name, _ in factors}
    def sample(factors):
        return [(stamp, stamp.date().isoformat(), key, float(index % 9), "fixture")
                for index in range(62) for key in factors if (stamp := start + timedelta(days=index))]
    missing = market_sentiment.composite("US", sample(names - {"put_call"}))
    assert missing[-1]["score"] is None and missing[-1]["coverage"] == .75
    full = market_sentiment.composite("US", sample(names))
    assert full[-1]["score"] is not None and full[-1]["coverage"] == 1
    assert all(row["score"] is None for row in full[:60])
    assert full[-1]["percentile_3y"] is None


def test_edb_revisions_only_appear_after_availability_and_do_not_drop_latest_observation():
    day = date(2026, 1, 1)
    start = datetime(2026, 1, 10, tzinfo=UTC)
    after = start + timedelta(days=1)
    values = [(start, day, 10), (after, day, 12), (after, day + timedelta(days=3), 13),
              (after + timedelta(hours=1), day, 14)]
    assert institutional_indicators.aligned(values, [start-timedelta(seconds=1), start, after, after+timedelta(days=1), None]) == [
        None, 10, 13, 13, None,
    ]


def test_sentiment_plot_confirms_both_segments_without_backdating():
    start = datetime(2026, 11, 1, tzinfo=UTC)
    ends = [start + timedelta(days=i) for i in range(8)]
    bars = [SimpleNamespace(timestamp=finance.millis(stamp), high=high, low=1)
            for stamp, high in zip(ends, [5, 6, 15, 8, 8, 16, 9, 8], strict=True)]
    series = SimpleNamespace(bars=bars)
    plots = institutional_indicators.overlays(SimpleNamespace(indicator_id="sent_divergence"), series,
                                             [0, 0, .8, 0, 0, .5, 0, 0], ends)
    assert plots["confirmed"] == [False] * 7 + [True]
    assert plots["value"][-1]["start"] == bars[2].timestamp
    assert plots["value"][-1]["end"] == bars[5].timestamp
    assert plots["divergence"][-1]["second"] == .5
    ribbons = institutional_indicators.overlays(SimpleNamespace(indicator_id="sent_regimes"), series, [50] * 7 + [15], ends)
    assert all(plot is None for plot in ribbons["fear"][:-1])
    assert ribbons["fear"][-1]["start"] == ribbons["fear"][-1]["end"] == bars[-1].timestamp


def test_features_do_not_change_existing_catalog(monkeypatch):
    monkeypatch.setattr(settings, "research_center_features", "")
    assert len(indicator_engine.catalog()) == 521
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        assert client.get("/api/v1/institutional/sentiment/US").status_code == 404
    monkeypatch.setattr(settings, "research_center_features", "institutional,sentiment")
    ids = {entry.indicator_id for entry in indicator_engine.catalog()}
    assert {"edb_us_treasury_10y", "sent_regimes", "sent_divergence", "sent_social_buzz"} <= ids


def test_derived_flow_values_preserve_source_and_confirmed_dates():
    today = datetime(2026, 12, 3, tzinfo=UTC)
    bond = {"source": "source", "available_at": today.isoformat(), "event_date": "2026-12-10",
            "labels": {"event": "tentative"}, "numbers": {"price": "102", "conversion_premium_pct": "8"}}
    row, = institutional_flows.enrich("convertibles", [bond], today)
    assert row["source"] == "source" and row["numbers"]["double_low"] == "110"
    assert "days_to_redemption" not in row["numbers"]
    bond["labels"]["event"] = "confirmed_redemption"
    assert institutional_flows.enrich("convertibles", [bond], today)[0]["numbers"]["days_to_redemption"] == "7"


@pytest.mark.asyncio
async def test_external_indicators_use_price_bar_closes_and_a_separate_scale(monkeypatch):
    from app.schemas.indicator import IndicatorCalculation
    from app.schemas.market_series import OHLCVBar, StandardOHLCV

    monday = date(2026, 11, 23)
    weekend = datetime(2026, 11, 25, tzinfo=UTC)
    monkeypatch.setattr(settings, "research_center_features", "institutional")
    monkeypatch.setattr(settings, "knowledge_database_url", "")
    async def vintages(code):
        assert code == "US.TREASURY.10Y"
        return [{"available_at": datetime(2026, 11, 23, 22, tzinfo=UTC), "obs_date": monday, "value": Decimal("3.92")}]
    monkeypatch.setattr(institutional_indicators.macro, "fred_vintages", vintages)
    bars = [OHLCVBar(timestamp=finance.millis(datetime(2026, 11, day, tzinfo=UTC)), open=100, close=102, high=105, low=98, volume=100)
            for day in (23, 24)]
    base = StandardOHLCV(symbol="AAPL", market="US", timeframe="1D", adjustment="unadjusted", source="fixture", volume_unit="shares", bars=bars)
    body = IndicatorCalculation(indicator_id="edb_us_treasury_10y", symbol="AAPL", market="US", timeframe="1D", params={"pane": "main"})
    result = await indicator_engine.calculate(body, base=base, as_of=finance.millis(weekend))
    assert result.plots[0].data == [None, 3.92]
    assert result.plots[0].separate_scale is True


@pytest.mark.asyncio
async def test_real_pgvector_migration_and_queries(monkeypatch):
    dsn = os.getenv("INSTITUTIONAL_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set INSTITUTIONAL_TEST_DATABASE_URL to a dedicated PostgreSQL test database")
    monkeypatch.setattr(settings, "knowledge_database_url", dsn)
    monkeypatch.setattr(settings, "research_center_sources", "fixture")
    institutional_store.migrate()
    institutional_store.migrate()
    name = uuid4().hex[:8].upper()
    origin, middle, destination = f"US:{name}", f"CN:{name}", f"HK:{name}"
    base = datetime(2026, 3, 10, tzinfo=UTC)
    shared = {"source": "fixture", "url": "https://example.org/disclosure", "available_at": base}
    institutional_store.insert_edges([
        Edge(**shared, source_symbol=origin, target_symbol=middle, relation="CUSTOMER", segment="chips", evidence="An authorized customer disclosure"),
        Edge(**shared, source_symbol=middle, target_symbol=destination, relation="SUPPLIER", segment="chips", evidence="An authorized supplier disclosure"),
        Edge(**shared, source_symbol=destination, target_symbol=origin, relation="SUBSTITUTE", segment="chips", evidence="An authorized substitute disclosure"),
    ])
    assert len(institutional_store.graph(origin, 2, base + timedelta(days=1))) == 3
    assert institutional_store.graph(origin, 2, base - timedelta(seconds=1)) == []
    institutional_store.insert_records([Record(**shared, dataset="classifications", scope=scope, record_id=name,
        name=scope, labels={"industry_id": name, "system": "GICS"}) for scope in [origin, middle]])
    classified, peers = institutional_store.classified_peers(origin, base)
    assert classified["labels"]["system"] == "GICS" and peers[0]["scope"] == middle
    institutional_store.insert_records([
        Record(**shared, dataset="lockups", scope=origin, record_id="forecast", name="Unlock",
               event_date=base.date() + timedelta(days=4)),
        Record(**(shared | {"available_at": base + timedelta(hours=3)}), dataset="lockups", scope=origin,
               record_id="past", name="Older unlock", event_date=base.date() - timedelta(days=1)),
    ])
    future = institutional_store.upcoming_unlocks(origin, base + timedelta(hours=4), base.date() + timedelta(days=30), 1)
    assert [row["record_id"] for row in future] == ["forecast"]
    code = "QA." + name
    institutional_store.insert_edb([EDBPoint(**shared, indicator_code=code, obs_date=base.date(), revision="initial", value="10")],
                                  [(code, "QA", "QA", "fixture", "unit", "monthly", "fixture")])
    assert institutional_store.vintage(code, base)[0]["value"] == 10
    async def embeddings(client, texts):
        return [[1.0] + [0.0] * 1535 for _ in texts]
    monkeypatch.setattr(institutional_store.knowledge_store, "embeddings", embeddings)
    monkeypatch.setattr(settings, "research_center_model_sources", "fixture")
    await institutional_store.insert_reports([Report(**shared, symbol=origin, document_id=name, firm="Fixture Firm",
        body="A semiconductor report documents the operating margin and supply chain.")], embed=True)
    result = institutional_store.search_reports(origin, "semiconductor", base-timedelta(days=2), base, None, ["fixture"])
    assert result[0]["firm"] == "Fixture Firm" and result[0]["published_at"] == base
    result = institutional_store.search_reports(origin, "nonmatching-text", base-timedelta(days=2), base,
                                                 [1.0] + [0.0]*1535, ["fixture"])
    assert result[0]["firm"] == "Fixture Firm"
    monkeypatch.setattr(settings, "research_center_sources", "")
    assert institutional_store.graph(origin, 2, base) == []
    assert institutional_store.vintage(code, base) == []


@pytest.mark.asyncio
async def test_report_answer_never_accepts_invented_citations(monkeypatch):
    user = SimpleNamespace(id="fixture", role="user")
    runtime = SimpleNamespace(api_key="fixture")
    monkeypatch.setattr(institutional_research.canvas_agent, "_model", lambda *_: ("fixture","model","model",runtime))

    async def completion(*_):
        return {"content": json.dumps({"text": "The result lacks confirmation.", "citations": ["bogus"]})}

    monkeypatch.setattr(institutional_research.canvas_agent, "completion", completion)
    answer = await institutional_research.answer(user, "risk", [{"id": "source", "value": 1}], "risk")
    assert answer["status"] == "deterministic" and answer["citations"] == ["source"]


@pytest.mark.asyncio
async def test_committee_red_team_uses_authorized_first_round_views(monkeypatch):
    report = institutional_research
    now = datetime(2026, 12, 3, tzinfo=UTC)
    monkeypatch.setattr(settings, "research_center_features", "institutional,sentiment")
    monkeypatch.setattr(settings, "research_center_sources", "sec,fixture,private")
    monkeypatch.setattr(settings, "research_center_model_sources", "fixture")
    monkeypatch.setattr(settings, "knowledge_database_url", "")
    monkeypatch.setattr(report, "use_deep_agent", lambda _: None)
    runtime = SimpleNamespace(api_key="fixture")
    monkeypatch.setattr(report.canvas_agent, "_model", lambda *_: ("fixture", "model", "model", runtime))

    async def facts(*_):
        return SimpleNamespace(computed_at=finance.millis(now), anchors={
            "price.close": SimpleNamespace(value=1, status="CONFIRMED_CLOSED", source="fixture", timestamp=4),
        }, model_dump=dict, price_summary=SimpleNamespace(close=1, volume_ratio_20=None),
            detected_patterns=[], structural_levels=SimpleNamespace(vpvr_poc=None))

    async def forecast(*_):
        actual = Observation(metric_id="diluted_eps", value=7, source=finance.SEC_SOURCE, available_at=now)
        return {"sources": ["fixture"], "surprise": {"actual": actual}}

    async def review(*_):
        return {"coverage": {"financials": {"state": "ready"}}, "valuation": {}, "fundamentals": {},
                "flags": [{"id": "undisplayable_for_model", "status": "flag", "evidence": [{"source": finance.SEC_SOURCE}]}]}

    async def behavior(*_):
        return {"market_fear_greed": {"score": 17, "factors": {"vix": {"source": "private"}}},
                "positioning_flow": {"source": "fixture", "status": "ready"}}

    monkeypatch.setattr(report.research_facts, "extract", facts)
    monkeypatch.setattr(report, "consensus_for", forecast)
    monkeypatch.setattr(report.institutional_finance, "financial_review", review)
    monkeypatch.setattr(report.market_sentiment, "dashboard", behavior)
    calls = []

    async def completion(_, body):
        payload = json.loads(body["messages"][1]["content"])
        calls.append(payload)
        return {"content": json.dumps({"text": "Follow the available evidence.", "citations": [payload["evidence"][0]["id"]]})}

    monkeypatch.setattr(report.canvas_agent, "completion", completion)
    request = SimpleNamespace(market="US", symbol="FIXTURE", timeframe="1D", question="Assess the evidence", model=None)
    result = await report.committee(SimpleNamespace(id="fixture", role="user"), request)
    assert [item["role"] for item in result["reviews"]] == ["technical", "fundamental", "behavioral", "risk"]
    assert len(calls[-1]["first_round_views"]) == 3
    sent = json.dumps(calls, ensure_ascii=False)
    assert "undisplayable_for_model" not in sent and "SEC EDGAR" not in sent and '"private"' not in sent


@pytest.mark.asyncio
async def test_scheduled_filing_commentary_is_reused_for_the_same_evidence(monkeypatch, tmp_path):
    report = institutional_research
    monkeypatch.setattr(settings, "research_center_auto_audit", True)
    monkeypatch.setattr(settings, "research_center_sources", "sec")
    monkeypatch.setattr(settings, "research_center_model_sources", "sec")
    monkeypatch.setattr(settings, "mock_mode", False)
    monkeypatch.setattr(settings, "ai_api_key", "fixture")
    monkeypatch.setattr(settings, "ai_base_url", "https://example.org/v1")
    path = report.cache.storage(tmp_path / "audit.sqlite3")
    monkeypatch.setattr(report.cache, "db_path", lambda: path)
    review = {"flags": [{"id": "audit_rule", "status": "flag", "evidence": [{"source": finance.SEC_SOURCE, "value": "1"}]}]}
    calls = []

    async def completion(_, body):
        calls.append(body)
        return {"content": '{"text":"Review the reported change.", "citations":["audit_rule"]}'}

    monkeypatch.setattr(report.canvas_agent, "completion", completion)
    assert (await report.audit_commentary("US", "FIXTURE", review))["status"] == "pending"
    assert not calls
    assert (await report.audit_commentary("US", "FIXTURE", review, refresh=True))["status"] == "model"
    assert (await report.audit_commentary("US", "FIXTURE", review, refresh=True))["status"] == "model"
    assert (await report.audit_commentary("US", "FIXTURE", review))["status"] == "model"
    assert len(calls) == 1
    monkeypatch.setattr(settings, "research_center_model_sources", "")
    assert (await report.audit_commentary("US", "FIXTURE", review))["status"] == "disabled"
