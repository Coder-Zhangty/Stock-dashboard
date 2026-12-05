import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.api.routes import grounded_report as report_api, knowledge
from app.core.config import settings
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.schemas.research_report import ModelReport, NumericAnchor
from app.services import grounded_report, knowledge_catalog, knowledge_patterns, knowledge_store, research_facts
from tests.test_phase8_cloud import HEADERS, cloud_app, sign_up


@pytest.fixture
def m23_app(cloud_app, monkeypatch):
    monkeypatch.setattr(settings, "knowledge_database_url", "")
    monkeypatch.setattr(settings, "knowledge_embedding_local_model", "")
    monkeypatch.setattr(settings, "knowledge_embedding_base_url", "")
    cloud_app.include_router(knowledge.router)
    cloud_app.include_router(report_api.router)
    return cloud_app


def test_all_production_seed_cards_have_two_distinct_scenarios_and_match_registry():
    from app.services.indicator_engine import REGISTRY

    cards = knowledge_catalog.built_in()
    assert {card.card_id for card in cards.values() if card.card_type == "INDICATOR"} == set(REGISTRY)
    assert sum(card.card_type == "PATTERN" for card in cards.values()) >= 500
    for card in cards.values():
        examples = card.intuitive_guide.animation_script.scenarios
        success, trap = examples["bullish_success"], examples["false_breakout_trap"]
        assert success.bars != trap.bars
        if card.card_type == "PATTERN" and card.card_id != knowledge_patterns.SPECIAL_ID:
            # Represent the omitted historical volume baseline, which the player frames do not need to draw.
            shown = [knowledge_patterns.Candle(b.o, b.h, b.l, b.c, b.v) for b in success.bars[:-1]]
            prefix = [knowledge_patterns.stick(shown[0].c)] * 20
            assert card.card_id in [item[0] for item in knowledge_patterns.detect(prefix + shown)], card.card_id
            direction = knowledge_patterns.BY_ID[card.pattern_id].direction
            stop = next(level.price for level in trap.key_levels if level.type == "stop_loss")
            assert (trap.bars[-1].c - stop) * (direction or 1) < 0
            if direction == 0:
                entry = next(level.price for level in success.key_levels if level.type == "entry")
                assert success.bars[-2].c <= entry < success.bars[-1].c
    bear_flag = knowledge_patterns.BY_ID["bear_flag"]
    assert bear_flag.examples == tuple(bar.mirror() for bar in knowledge_patterns.BULL_FLAG.examples)
    special = cards[knowledge_patterns.SPECIAL_ID].intuitive_guide.animation_script.scenarios
    assert special["bullish_success"].bars[-3].rsi < 30 < special["bullish_success"].bars[-2].rsi
    assert not special["false_breakout_trap"].key_levels


def test_knowledge_api_lists_full_catalog_and_both_layers(m23_app):
    client = TestClient(m23_app)
    res = client.get("/api/v1/knowledge/cards?kind=PATTERN&pattern_id=bull_engulfing&trend_context=downtrend_support")
    assert res.status_code == 200, res.text
    assert res.json()["source"] == "built_in" and res.json()["total"] == 4
    assert "intuitive_guide" not in res.json()["items"][0]
    card = client.get(f"/api/v1/knowledge/cards/{knowledge_patterns.SPECIAL_ID}").json()
    assert card["intuitive_guide"]["animation_script"]["scenarios"]["bullish_success"]["bars"][-2]["rsi"] > 30
    assert card["quant_rag_spec"]["geometric_rules"] and card["provenance"]


@pytest.fixture
def snapshot(monkeypatch):
    epoch = int(datetime(2026, 11, 30, tzinfo=timezone.utc).timestamp() * 1000)
    stamp = epoch + 31 * 300_000
    bars = [OHLCVBar(timestamp=epoch + i * 300_000, open=100 + i, high=103 + i, low=98 + i,
                     close=101 + i, volume=100 if i < 31 else 175) for i in range(33)]
    series = StandardOHLCV(symbol="BTC-USD", market="CRYPTO", timeframe="5m", source="market_fixture",
                          adjustment="unadjusted", volume_unit="base_asset", bars=bars[:17] + bars[18:])

    async def load(*args, **kwargs):
        return series

    monkeypatch.setattr(research_facts, "load_series", load)
    monkeypatch.setattr(research_facts, "time", lambda: (stamp + 120_000) / 1000)
    return stamp


def test_facts_exclude_future_and_recompute_readings(snapshot, m23_app):
    a = TestClient(m23_app)
    sign_up(a, "fact-owner")
    request = {"symbol": "BTC-USD", "market": "CRYPTO", "timeframe": "5m", "indicators": [
        {"instance_id": "fast", "indicator_id": "ma", "params": {"length": 2, "method": "SMA"}},
        {"instance_id": "slow", "indicator_id": "ma", "params": {"length": 4, "method": "SMA"}},
        {"instance_id": "missing", "indicator_id": "unknown", "params": {}},
    ]}
    path = "/api/v1/research/fact-sheet"
    assert a.post(path, headers=HEADERS, json=request | {"bars": []}).status_code == 422
    res = a.post(path, headers=HEADERS, json=request)
    assert res.status_code == 200, res.text
    facts = res.json()
    assert (facts["as_of_timestamp"], facts["last_confirmed_timestamp"]) == (snapshot, snapshot - 300_000)
    assert facts["latest_bar_status"] == "PENDING_CLOSE"
    assert facts["price_summary"]["volume_ratio_20"] == 1.75
    assert "missing_market_bars" in facts["gaps"]
    assert facts["moving_average_alignment"] == "BULLISH"
    fast = facts["active_indicators"][0]
    assert len(fast["timestamps"]) == len(fast["plots"][0]["reads"]) == 5
    assert fast["plots"][0]["slope"] == "RISING"
    assert facts["anchors"][fast["plots"][0]["reads"][-1]["value"]]["value"] == 131.5
    assert facts["active_indicators"][2]["status"] == "UNAVAILABLE"
    profile = facts["structural_levels"]
    assert profile["profile_method"] == "bar_estimate" and profile["profile_window"][1] == snapshot - 300_000


def _claims(card, text="Current observations are provisional."):
    anchors = ["price.close", "price.high"]
    return {"diagnosis": [{"text": text, "anchor_ids": anchors}],
            "confluence": [{"text": "Review the methodology alongside current observations.", "anchor_ids": anchors, "card_ids": [card]}],
            "invalidation": [{"text": "Wait for structural confirmation.", "anchor_ids": anchors}]}


def test_invalidation_uses_the_direction_of_a_confirmed_pattern_stop():
    stop_id = "pattern.bear_engulfing.stop"
    anchors = {
        key: NumericAnchor(id=key, label=key, value=price, timestamp=1000, status="CONFIRMED_CLOSED",
                           source="fixture", invalidation_trigger=trigger)
        for key, price, trigger in (("price.close", 100, None), ("price.high", 104, None), (stop_id, 105, "CLOSE_ABOVE"))
    }
    draft = _claims("pattern_card")
    draft["invalidation"] = [{"text": "Revisit the bearish setup on a close above its boundary.",
                              "anchor_ids": [stop_id], "level_id": stop_id, "trigger": "CLOSE_ABOVE"}]
    assert grounded_report.validate(ModelReport.model_validate(draft), anchors, {"pattern_card"})
    draft["invalidation"][0]["trigger"] = "CLOSE_BELOW"
    with pytest.raises(grounded_report.RejectedEvidence, match="direction"):
        grounded_report.validate(ModelReport.model_validate(draft), anchors, {"pattern_card"})


def test_research_retries_model_and_rejects_unanchored_numbers(snapshot, m23_app, monkeypatch):
    web = TestClient(m23_app)
    sign_up(web, "report-owner")
    runtime = SimpleNamespace(api_key="fixture", base_url="https://fixture.example")
    monkeypatch.setattr(grounded_report.canvas_agent, "_model", lambda u, m: ("fixture", "fixture", "fixture", runtime))
    seen = []

    async def completion(runtime, body):
        payload = json.loads(body["messages"][1]["content"])
        seen.append(payload)
        assert payload["facts"]["latest_bar_status"] == "PENDING_CLOSE"
        card = payload["knowledge"][0]["card_id"]
        claims = _claims(card, "Price closed at 500." if len(seen) == 1 else "Current observations are provisional.")
        return {"content": json.dumps(claims)}

    monkeypatch.setattr(grounded_report.canvas_agent, "completion", completion)
    request = {"symbol": "BTC-USD", "market": "CRYPTO", "timeframe": "5m", "question": "RSI and fake breakout",
               "indicators": [{"instance_id": "rsi", "indicator_id": "rsi"}]}
    response = web.post("/api/v1/research/report", headers=HEADERS, json=request)
    assert response.status_code == 200, response.text
    report = response.json()
    assert len(seen) == 2 and report["mode"] == "model"
    assert report["freshness"]["as_of_timestamp"] == snapshot
    assert all("intuitive_guide" not in row for row in seen[0]["knowledge"])

    async def incorrect(runtime, body):
        bad = _claims(seen[0]["knowledge"][0]["card_id"])
        bad["diagnosis"][0]["comparisons"] = [{"left": "price.close", "right": "price.high", "operator": "ABOVE"}]
        return {"content": json.dumps(bad)}

    monkeypatch.setattr(grounded_report.canvas_agent, "completion", incorrect)
    report = web.post("/api/v1/research/report", headers=HEADERS, json=request).json()
    assert report["mode"] == "deterministic" and "model_evidence_rejected" in report["note"]
    assert report["freshness"]["latest_bar_status"] == "PENDING_CLOSE"

    async def mixed(runtime, body):
        draft = _claims(seen[0]["knowledge"][0]["card_id"])
        draft["diagnosis"].append({"text": "口头添加三成涨幅。", "anchor_ids": ["price.close"]})
        return {"content": json.dumps(draft)}

    monkeypatch.setattr(grounded_report.canvas_agent, "completion", mixed)
    report = web.post("/api/v1/research/report", headers=HEADERS, json=request).json()
    assert report["mode"] == "model" and "model_claims_omitted" in report["note"]
    assert len(report["diagnosis"]) == 1 and "provisional" in report["diagnosis"][0]["text"]


@pytest.mark.asyncio
async def test_empty_postgres_falls_back_then_switches_to_imported_cards(monkeypatch):
    import os

    dsn = os.environ.get("KNOWLEDGE_EMPTY_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set KNOWLEDGE_EMPTY_TEST_DATABASE_URL to a fresh pgvector test database")
    monkeypatch.setattr(settings, "knowledge_database_url", dsn)
    await knowledge_store.migrate()
    with knowledge_store.connection() as conn:
        assert not conn.execute("SELECT EXISTS(SELECT 1 FROM knowledge_cards) AS populated").fetchone()["populated"]
    page = await knowledge_store.list_cards(kind="PATTERN", pattern="bull_engulfing", trend="downtrend_support")
    assert page.source == "built_in" and page.total == 4
    card = await knowledge_store.get_card(knowledge_patterns.SPECIAL_ID)
    assert card.intuitive_guide.animation_script.scenarios["bullish_success"].bars
    docs, source, dense = await knowledge_store.retrieve("", pattern_cards=[card.card_id], pattern_ids=[], indicator_ids=[], trends=[])
    assert source == "built_in" and not dense and [item["card_id"] for item in docs] == [card.card_id]
    try:
        await knowledge_store.import_cards([card])
        page = await knowledge_store.list_cards(kind="PATTERN", pattern="bull_engulfing")
        assert page.source == "postgresql" and page.total == 1
        no_matches = await knowledge_store.list_cards(kind="INDICATOR")
        assert no_matches.source == "postgresql" and no_matches.total == 0
        assert await knowledge_store.get_card("rsi") is None
    finally:
        with knowledge_store.connection() as conn:
            conn.execute("DELETE FROM knowledge_cards WHERE card_id=%s", (card.card_id,))


@pytest.mark.asyncio
async def test_hybrid_postgres_when_integration_database_is_set():
    import os

    dsn = os.environ.get("KNOWLEDGE_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("No PostgreSQL integration database configured")
    original = settings.knowledge_database_url
    settings.knowledge_database_url = dsn
    try:
        page = await knowledge_store.list_cards(kind="PATTERN", pattern="bull_engulfing", trend="downtrend_support")
        assert page.counts["INDICATOR"] >= 500 and page.counts["PATTERN"] >= 500 and page.total == 4
        card = await knowledge_store.get_card(knowledge_patterns.SPECIAL_ID)
        assert card.pattern_id == "bull_engulfing"
        matches = await knowledge_store.list_cards(kind="PATTERN", q="放量看涨吞没", limit=12)
        assert any(item.card_id == card.card_id for item in matches.items)
        if not knowledge_store.embedding_model():
            pytest.skip("No embedding provider configured for hybrid retrieval")
        import httpx
        async with httpx.AsyncClient(timeout=20) as client:
            vector, = await knowledge_store.embeddings(client, ["RSI 超卖回升，如何识别放量看涨吞没？"], query=True)
        docs, source, dense = await knowledge_store.retrieve("RSI 看涨吞没", pattern_cards=[card.card_id],
            pattern_ids=[card.pattern_id], indicator_ids=["rsi"], trends=[card.trend_context], vector=vector)
        assert source == "postgresql" and dense
        assert {lane for doc in docs for lane in doc["retrieval"]} == {"metadata", "keyword", "semantic"}
    finally:
        settings.knowledge_database_url = original
