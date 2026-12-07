import asyncio
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from io import BytesIO
import json
import os
import sqlite3
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import SessionUser, get_current_user
from app.api.routes import research_workflow
from app.api.routes import research_library
from app.api.routes.research_workflow import backtest_router, router
from app.core.config import settings
from app.core.database import get_db, init_db
from app.schemas.market_series import OHLCVBar
from app.schemas.portfolio_ledger import Entry, ImportCommit, LedgerCorrection, PortfolioInput
from app.schemas.research_center import Company, Coverage, ScreenRequest
from app.schemas.research_workflow import BacktestSpec, Calculation, CriterionInput, CriterionReview, CriterionUpdate, RunRequest
from app.services import indicator_clock, research_center_finance as finance, research_center_screen as screen
from app.services.research_center_store import Batch
from app.services.research_workflow import backtest, criteria, daily, delivery, document_vectors, documents, events, evidence, industry, narrative, policy, portfolios, store, worker
from scripts import migrate_legacy_portfolio
from scripts import research_document_parser
from scripts import verify_research_audit


def sample():
    cutoff = datetime(2026, 4, 16, 22, tzinfo=UTC)
    company = Company(market="US", code="AAPL", name="Example", currency="USD")
    rows = []
    for start, end, published, values in (
        (date(2025, 1, 1), date(2025, 12, 31), cutoff - timedelta(days=40), (100, 20, 25, 5)),
        (date(2026, 1, 1), date(2026, 3, 31), cutoff + timedelta(days=3), (999, 999, 999, 999)),
    ):
        for metric, value in zip((*evidence.FLOW, "diluted_eps"), values, strict=True):
            rows.append(finance.pack_observation(metric, value, finance.SEC_SOURCE, currency="USD", period_start=start,
                        period_end=end, available_at=published, standard="US GAAP", method="reported").model_dump(mode="json"))
    quotes = {"source": "yahoo", "quotes": [[finance.millis(cutoff), finance.millis(cutoff), "100"]], "splits": []}
    status = Coverage(state="ready", source="fixture", data_as_of=cutoff)
    snapshot = evidence.build(company, Batch({"observations": rows}, status), Batch(quotes, status), [], cutoff,
                              {"sec", "yahoo"}, cutoff, verified_per_share=True)
    return snapshot


def test_formulas_freeze_versions_and_reject_wrong_input_roles():
    result = sample()
    assert all(row.value != 999 for row in result.evidence)
    assert {row.metric_id: row.value for row in result.calculations} == {"pe_ttm": Decimal("20"), "cash_to_profit": Decimal("125")}
    findings = evidence.verify(result)
    broken = next(item for item in result.calculations if item.metric_id == "pe_ttm")
    price = broken.input_ids[0]
    revenue = next(key for key, item in findings.items() if item.metric_id == "revenue")
    replacement = Calculation.model_validate(broken.model_dump() | {"input_ids": [price, revenue], "value": "1"})
    with pytest.raises(evidence.InvalidEvidence):
        evidence.verify(result.model_copy(update={"calculations": [replacement]}))
    assert [stage.stage for stage in evidence.sections(result)] == ["profile", "financials", "estimates", "valuation", "risk", "report"]
    assert any(gap.stage == "estimates" for gap in result.gaps)


def test_issuer_valuation_gold_sample_fx_direction_and_conflicts(monkeypatch):
    cutoff = datetime(2026, 4, 16, 22, tzinfo=UTC)
    issuer = "hkex:42"
    info = Company(market="HK", code="00700", name="Synthetic issuer", currency="HKD", issuer_id=issuer)
    basis = {"issuer": issuer, "basis": "issuer_total"}
    cap = {"scope": "HK:00700", "source": "hkex", "event_date": "2026-04-16", "currency": "HKD",
           "available_at": "2026-04-16T10:00:00+00:00", "record_id": "cap", "numbers": {"value": "250"},
           "labels": {"kind": "market_cap", **basis}}
    earnings = {"scope": "HK:00700", "source": "hkex", "period": "2025-12-31", "currency": "CNY",
                "available_at": "2026-03-01T10:00:00+00:00", "record_id": "profit", "numbers": {"value": "20"},
                "labels": {"kind": "net_income_ttm", "period_start": "2025-01-01", **basis}}
    fx = {"scope": "HK", "source": "fixture", "event_date": "2026-04-16", "record_id": "fx",
          "available_at": "2026-04-16T09:00:00+00:00", "numbers": {"value": "0.92"},
          "labels": {"kind": "fx", "base": "HKD", "quote": "CNY"}}
    allowed = {"hkex", "fixture"}
    monkeypatch.setattr(settings, "research_center_sources", "hkex,fixture")
    monkeypatch.setattr(settings, "research_workflow_retained_sources", "hkex,fixture")
    monkeypatch.setattr(settings, "research_workflow_source_rules", json.dumps([
        {"market": "HK", "source": "hkex", "dataset": "identity", "retain_days": 30},
        *({"market": "HK", "source": source, "dataset": "valuation_inputs", "retain_days": 30} for source in sorted(allowed)),
    ]))
    empty = Batch(None, Coverage(state="no_data", source="fixture"))
    snapshot = evidence.build(info, empty, empty, [], cutoff, allowed, cutoff, valuation_records=[cap, earnings, fx])
    assert {row.metric_id: row.value for row in snapshot.calculations} == {
        "verified_cap_in_profit_currency": Decimal("230.00"), "pe_issuer_cap_ttm": Decimal("11.50")}
    evidence.qualified(snapshot)
    wrong_pair = fx | {"labels": {"kind": "fx", "base": "USD", "quote": "CNY"}}
    wrong_scope = earnings | {"labels": {**earnings["labels"], "issuer": "hkex:99"}}
    future = earnings | {"available_at": "2026-04-17T10:00:00+00:00"}
    for records in ([cap, earnings, wrong_pair], [cap, wrong_scope, fx], [cap, future, fx]):
        assert not evidence.build(info, empty, empty, [], cutoff, allowed, cutoff, valuation_records=records).calculations
    conflicting = cap | {"source": "fixture", "record_id": "cap-other", "numbers": {"value": "310"}}
    disagreed = evidence.build(info, empty, empty, [], cutoff, allowed, cutoff, valuation_records=[cap, conflicting, earnings, fx])
    assert not disagreed.calculations
    assert {row.value for row in disagreed.evidence} == {Decimal("250"), Decimal("310")}
    assert any(gap.code == "issuer_valuation_source_conflict" for gap in disagreed.gaps)
    loss = earnings | {"available_at": "2026-03-03T10:00:00+00:00", "numbers": {"value": "-1"}}
    no_multiple = evidence.build(info, empty, empty, [], cutoff, allowed, cutoff, valuation_records=[cap, earnings, loss, fx])
    assert not no_multiple.calculations and any(gap.code == "issuer_valuation_nonpositive_profit" for gap in no_multiple.gaps)

    rules = json.loads(settings.research_workflow_source_rules)
    rules.append({"market": "HK", "source": "fixture", "dataset": "valuation_history", "retain_days": 12})
    monkeypatch.setattr(settings, "research_workflow_source_rules", json.dumps(rules))
    history = []
    for offset in range(1, 31):
        year, month = divmod(2026 * 12 + 3 - offset, 12)
        month += 1
        day = date(year, month, monthrange(year, month)[1])
        while not indicator_clock.session("HK", day):
            day -= timedelta(days=1)
        history.append({"source": "fixture", "scope": "HK:00700", "event_date": day.isoformat(),
                        "available_at": datetime.combine(day+timedelta(days=1), datetime.min.time(), UTC).isoformat(),
                        "record_id": f"month-{offset}", "url": "https://example.test/report",
                        "labels": {"issuer": issuer, "basis": "issuer_total", "method": evidence.ISSUER_PE_METHOD, "timing": "as_published"},
                        "numbers": {"value": "10" if offset <= 15 else "11.5" if offset == 16 else "20"}})
    report = evidence.build(info, empty, empty, [], cutoff, allowed, cutoff, valuation_records=[cap, earnings, fx],
                            valuation_history=history)
    rank = next(row for row in report.calculations if row.metric_id == "pe_issuer_percentile_3y")
    assert rank.value == Decimal(155) / 3 and len(rank.input_ids) == 31
    assert evidence.verify(report)[rank.input_ids[-1]].record_sha256 == store.digest(history[0])
    assert policy.lifetime("HK", policy.archive_requirements(report.model_dump(mode="json"), "HK")) == timedelta(days=12)
    history[-1]["available_at"] = "2026-04-17T10:00:00+00:00"
    gap = evidence.build(info, empty, empty, [], cutoff, allowed, cutoff, valuation_records=[cap, earnings, fx],
                         valuation_history=history)
    assert not any(row.metric_id == rank.metric_id for row in gap.calculations)


def test_explain_distinguishes_zero_from_missing_and_preserves_all_checks():
    query = ScreenRequest(universes=["custom"], symbols=[{"market": "CN", "code": "600519"}],
                          fundamental_filters=[{"metric_id": "pe_ttm", "operator": "gte", "value": "1"},
                                               {"metric_id": "pb", "operator": "lte", "value": "5"}], explain=True)
    key = ("CN", "600519")
    rows = screen.fundamental_checks(query, {key: key[1]}, {key: {"metrics": {"pe_ttm": {"value": "0", "source": "fixture"}}}})
    assert [item["state"] for item in rows[0]["checks"]] == ["fail", "unknown"]
    assert rows[0]["checks"][0]["value"] == "0"
    assert rows[0]["checks"][1]["value"] is None


def test_event_calendar_never_bridges_suspension_or_averages_small_samples():
    first = date(2026, 1, 1)
    sessions = [first + timedelta(days=i) for i in range(40)]
    prices = {day: Decimal(100 + i) for i, day in enumerate(sessions)}
    baseline = {day: Decimal(100) for day in sessions}
    prices.pop(sessions[13])
    rows, windows = events.study(sessions, prices, baseline, [{"session": sessions[11].isoformat()}])
    assert rows[0]["windows"][1]["value"] is not None
    assert rows[0]["windows"][2]["reason"] == "missing_or_suspended_session"
    assert windows[1]["count"] == 1 and windows[1]["mean"] is None


def test_cn_event_types_keep_disclosed_results_and_deduplicate_fiscal_periods():
    cutoff = datetime(2026, 4, 20, 18, tzinfo=UTC)
    rows = [{"id": key, "published_date": day, "title": title, "kind": kind, "source": "EastMoney", "amended": False}
            for key, day, title, kind in [
                ("forecast", "2026-02-20", "2025年度业绩预告", "earnings"),
                ("early", "2026-02-28", "2025年度业绩快报", "earnings"),
                ("later", "2026-04-02", "2025年度报告", "periodic"),
                ("plan", "2026-04-03", "关于拟回购股份方案的公告", "other"),
                ("finish", "2026-04-07", "关于回购股份实施完成的公告", "other"),
            ]]
    assert [row["event_id"] for row in events.filing_events("CN", rows, cutoff)] == ["early"]
    assert [row["event_id"] for row in events.filing_events("CN", rows, cutoff, "repurchase")] == ["finish"]


def test_model_only_sees_permitted_facts_and_cannot_insert_numeric_text():
    snapshot = sample()
    allowed = narrative.scoped_values(snapshot, {"sec"})
    assert not any(record["metric_id"] == "pe_ttm" for record in allowed.values())
    key = next(iter(allowed))
    good = f'{{"claims":[{{"kind":"uncertainty","text":"仍需核实财务口径","references":["{key}"]}}]}}'
    assert narrative.validate(good, allowed).claims[0].references == [key]
    with pytest.raises(ValueError):
        narrative.validate(good.replace("财务口径", "财务增速42%"), allowed)
    with pytest.raises(ValueError):
        narrative.validate(good.replace(key, "e:bad"), allowed)


def test_debate_roles_receive_the_same_approved_evidence(monkeypatch):
    snapshot = sample()
    seen = []
    route = {"model": "fixture", "protocol": "openai_compatible", "revision": 1}
    monkeypatch.setattr(settings, "research_center_features", "workflow_model,workflow_debate")
    monkeypatch.setattr(narrative.policy, "model_sources", lambda *_: {"sec"})
    monkeypatch.setattr(store, "begin_model", lambda _job: True)
    monkeypatch.setattr(store, "renew", lambda _job: True)

    class Runtime:
        async def completion(self, body):
            request = json.loads(body["messages"][1]["content"])
            seen.append(request)
            return {"content": json.dumps({"claims": [{"kind": "uncertainty", "text": "The disclosure requires review.",
                                                       "references": [request["evidence"][0]["id"]]}]})}

    monkeypatch.setattr(narrative, "route", lambda _owner: (route, Runtime()))
    job = {"owner_id": "fixture", "plan": {"analysis": {"version": narrative.DEBATE_VERSION, "route": route,
                                                       "locale": "en", "allowed_sources": ["sec"]}}}
    result, gap = asyncio.run(narrative.run(job, snapshot))
    assert gap is None and {claim["role"] for claim in result["claims"]} == {"supportive", "skeptical", "review"}
    assert len(seen) == 3 and all(item["evidence"] == seen[0]["evidence"] for item in seen)
    assert all("independent_views" not in item for item in seen[:2]) and len(seen[2]["independent_views"]) == 2
    comparison = narrative.compare_quality(result, {**result, "model": "second-fixture"}, same_snapshot=True)
    assert comparison["state"] == "comparable"
    assert comparison["current"]["validated_first_pass"] == comparison["current"]["expected_roles"] == 3
    assert comparison["previous"]["cited_claims"] == 3 and comparison["previous"]["inputs_referenced"] == 1
    assert narrative.compare_quality(result, result, same_snapshot=False)["state"] == "different_inputs"
    assert narrative.compare_quality(result, {**result, "locale": "zh"}, same_snapshot=True)["state"] == "different_inputs"
    assert narrative.compare_quality(result, None, same_snapshot=True)["state"] == "missing_analysis"


def test_backtest_uses_previous_signal_and_partitions_costs():
    start = date(2025, 1, 2)
    days = [start + timedelta(days=i) for i in range(100)
            if indicator_clock.session("US", start + timedelta(days=i))]
    bars = [OHLCVBar(timestamp=0, open=100+i, high=105+i, low=99+i, close=104+i, volume=1000)
            for i in range(len(days))]
    spec = BacktestSpec(instrument={"market": "US", "code": "AAPL"}, start=days[2], end=days[-1], strategy="buy_hold")
    reference = {day: Decimal(200+i) for i, day in enumerate(days)}
    run = backtest.evaluate(bars, days, spec, reference)
    assert run["fills"][0]["signal_date"] == days[1] and run["fills"][0]["date"] == days[2]
    assert Decimal(run["net_cost_drag"]) > 0
    assert run["open_position"] is True
    assert run["robustness"]["bootstrap"] == backtest.evaluate(bars, days, spec, reference)["robustness"]["bootstrap"]
    assert Decimal(run["points"][-1]["drawdown"]) == 0
    reference.pop(days[-2])
    with pytest.raises(ValueError, match="benchmark"):
        backtest.evaluate(bars, days, spec, reference)


def test_daily_pool_requires_verified_date_for_zero_and_unknown_continuity():
    day = date(2026, 2, 26)
    with pytest.raises(ValueError):
        daily.normalize_pool({"rc": 0, "data": {"qdate": "20260225", "pool": []}}, day)
    assert daily.normalize_pool({"rc": 0, "data": {"qdate": "20260226", "pool": []}}, day) == []
    pool = [{"code": str(n), "streak": 1, "seal": None, "industry": "Example"} for n in range(3)]
    assert daily.tiers(pool, [pool, None])[0]["tier"] == "unknown"
    assert daily.tiers(pool, [pool, pool])[0]["tier"] == "persistent"


def test_daily_turnover_uses_only_same_method_complete_previous_sessions():
    day = date(2026, 4, 10)
    cutoff = datetime(2026, 4, 11, 12, tzinfo=UTC)
    old = daily.previous_days(day, 20)
    def reading(stamp, amount, version="official", source="fixture"):
        return {"event_date": stamp.isoformat(), "available_at": datetime.combine(stamp, datetime.min.time(), UTC)
                .replace(hour=10).isoformat(), "source": source, "currency": "CNY",
                "labels": {"universe": "sh_sz_a_shares", "method_version": version},
                "numbers": {"turnover_cny": amount, "up": "1", "down": "2", "flat": "0", "unknown": "1", "universe_count": "4"},
                "url": "https://example.test"}
    prior = [reading(stamp, "100") for stamp in old]
    output = daily.session_metrics([reading(day, "150"), *prior, reading(day, "9999", source="unapproved")],
                                   day, cutoff, {"fixture"})[0]
    assert output["turnover_vs_prior"]["20"] == {"count": 20, "mean": "100", "ratio": "1.5"}
    assert output["turnover_vs_prior"]["60"]["ratio"] is None and output["breadth"]["count"] == 4
    broken = daily.session_metrics([reading(day, "150"), *prior[1:], reading(old[0], "100", "different")],
                                   day, cutoff, {"fixture"})[0]
    assert broken["turnover_vs_prior"]["20"]["ratio"] is None


def test_unlock_study_does_not_treat_schedule_or_non_trading_date_as_effective():
    cutoff = datetime(2026, 4, 11, 9, tzinfo=UTC)
    valid = {"source": "approved", "record_id": "first", "name": "Effective unlock", "url": "https://example.test",
             "event_date": "2026-04-10", "available_at": "2026-04-10T09:00:00+00:00", "labels": {"status": "effective"}}
    rows = [valid | {"source": "other"}, valid | {"labels": {"status": "scheduled"}},
            valid | {"available_at": "2026-04-08T09:00:00+00:00"},
            valid | {"event_date": "2026-04-11", "available_at": "2026-04-11T08:00:00+00:00"},
            valid, valid | {"record_id": "same-session"}]
    result = events.unlock_events(rows, date(2026, 3, 1), cutoff, {"approved"})
    assert len(result) == 1 and result[0]["event_id"] == "approved:first" and result[0]["precision"] == "effective_date"


def test_ledger_cash_is_decimal_and_rejects_unfunded_or_oversold_positions():
    symbol = {"market": "US", "code": "AAPL"}
    day = date(2025, 2, 12)
    deposit = Entry(trade_date=day, action="deposit", currency="USD", amount="100")
    buy = Entry(trade_date=day, action="buy", currency="USD", instrument=symbol, quantity="2", price="30", fee="0.40")
    sell = Entry(trade_date=day, action="sell", currency="USD", instrument=symbol, quantity="1", price="35", fee="0.10")
    actual = portfolios.replay([deposit, buy, sell], "fifo")
    assert actual["cash"] == {"USD": "74.50"}
    assert actual["positions"][0]["basis"] == "30.20"
    assert actual["realized"] == {"USD": "4.70"}
    with pytest.raises(ValueError, match="negative_cash"):
        portfolios.replay([buy], "fifo")
    with pytest.raises(ValueError, match="sell_exceeds"):
        portfolios.replay([deposit, sell], "average")


@pytest.fixture
def configured(monkeypatch):
    dsn = os.environ.get("RESEARCH_WORKFLOW_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("requires an isolated migrated PostgreSQL database and its unprivileged runtime role")
    monkeypatch.setattr(settings, "research_workflow_database_url", dsn)
    monkeypatch.setattr(settings, "research_center_features", "workflow")
    monkeypatch.setattr(settings, "research_center_sources", "sec,yahoo")
    monkeypatch.setattr(settings, "research_workflow_retained_sources", "sec,yahoo")
    monkeypatch.setattr(settings, "research_workflow_markets", "US")
    assert store.ready()


def test_postgres_fencing_recovery_and_owner_boundaries(configured, monkeypatch):
    monkeypatch.setattr(worker, "active_account", lambda _owner: True)
    snapshot = sample()

    async def collect(*_args):
        return snapshot
    monkeypatch.setattr(evidence, "collect", collect)
    owner, other = str(uuid4()), str(uuid4())
    target = RunRequest(instrument={"market": "US", "code": "AAPL"}).instrument
    plan = {"policy_revision": snapshot.policy_revision, "sources": snapshot.sources}
    created = store.enqueue(owner, "retry-test-key", "fingerprint", target, snapshot.as_of, plan, 2, 1)
    run = created["run_id"]
    assert store.enqueue(owner, "retry-test-key", "fingerprint", target, snapshot.as_of, plan, 2, 1)["run_id"] == run
    with pytest.raises(store.Conflict):
        store.attempt(owner, "retry-test-key", "different")
    with pytest.raises(store.QuotaExceeded):
        store.enqueue(owner, "second-test-key", "next", target, snapshot.as_of, plan, 2, 1)
    with store.connection() as conn:
        store.set_owner(conn, other)
        assert conn.execute("SELECT run_id FROM research_workflow.runs WHERE run_id=%s", (run,)).fetchone() is None
    job = store.claim()
    assert job["run_id"] == run
    assert store.freeze(job, snapshot.model_dump(mode="json"))
    with store.connection() as conn:
        conn.execute("UPDATE research_workflow.queue SET available_at=now()-interval '1 second' WHERE run_id=%s", (run,))
    resumed = store.claim()
    assert resumed["generation"] > job["generation"]
    with pytest.raises(store.LeaseLost):
        store.finish(job, "complete", report={})
    asyncio.run(worker.run_job(resumed))
    assert store.get(owner, run)["status"] == "incomplete"
    assert store.get(owner, run)["report_available"]
    assert len(store.get(owner, run)["stages"]) == 6
    assert [event["seq"] for event in store.events(owner, run, 0, 99)] == list(range(1, 12))
    second = store.enqueue(owner, "second-test-key", "next", target, snapshot.as_of, plan, 2, 1)
    second_job = store.claim()
    assert second_job["run_id"] == second["run_id"]
    assert store.cancel(owner, second_job["run_id"])["status"] == "cancel_requested"
    store.finish(second_job, "complete", report={})
    assert store.get(owner, second_job["run_id"])["status"] == "cancelled"


def test_backtests_and_research_have_separate_worker_lanes(configured):
    owner = str(uuid4())
    snapshot = sample()
    plan = {"policy_revision": snapshot.policy_revision, "sources": snapshot.sources}
    company = store.enqueue(owner, "company", "company", snapshot.instrument, snapshot.as_of, plan, 2, 2)
    simulation = store.enqueue(owner, "strategy", "strategy", snapshot.instrument, snapshot.as_of,
                               {**plan, "kind": "backtest"}, 2, 2)
    backtest_job, research_job = store.claim(True), store.claim(False)
    assert backtest_job["run_id"] == simulation["run_id"]
    assert research_job["run_id"] == company["run_id"]
    store.finish(backtest_job, "cancelled")
    store.finish(research_job, "cancelled")


def test_api_checks_permissions_and_returns_private_results(configured, monkeypatch):
    owner = SessionUser(str(uuid4()), "QA", "qa@example.test", "user")
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: owner
    prefix = "/api/v1/research-center/runs"
    client = TestClient(app)
    headers = {"X-Workspace-Request": "1", "Idempotency-Key": str(uuid4())}
    made = client.post(prefix, headers=headers, json={"instrument": {"market": "US", "code": "aapl"}})
    assert made.status_code == 202, made.text
    assert made.headers["cache-control"] == "private, no-store"
    run = made.json()["run_id"]
    assert client.get(prefix, params={"market": "US", "code": "AAPL"}).json()["items"][0]["run_id"] == run
    assert client.get(f"{prefix}/{run}/report").status_code == 404
    other = SessionUser(str(uuid4()), "Other", "other@example.test", "user")
    app.dependency_overrides[get_current_user] = lambda: other
    assert client.get(f"{prefix}/{run}").status_code == 404
    assert client.post(f"{prefix}/{run}/cancel", headers=headers).status_code == 404
    app.dependency_overrides[get_current_user] = lambda: owner
    assert client.post(f"{prefix}/{run}/cancel", headers=headers).json()["status"] == "cancelled"
    monkeypatch.setattr(settings, "research_center_features", "")
    assert client.get(prefix).status_code == 404


def test_share_card_is_owner_scoped_and_logs_only_approved_facts(configured, monkeypatch):
    snapshot = sample()
    monkeypatch.setattr(worker, "active_account", lambda _owner: True)
    monkeypatch.setattr(settings, "research_center_features", "workflow,workflow_export")
    monkeypatch.setattr(settings, "research_workflow_export_sources", "sec")
    owner = SessionUser(str(uuid4()), "QA", "qa@example.test", "user")
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: owner
    client = TestClient(app)
    plan = {"policy_revision": snapshot.policy_revision, "sources": snapshot.sources}
    created = store.enqueue(owner.id, "publish-and-export", "fingerprint", snapshot.instrument, snapshot.as_of, plan,
                            2, 1, frozen=snapshot.model_dump(mode="json"))
    run = created["run_id"]
    job = store.claim()
    assert job["run_id"] == run
    asyncio.run(worker.run_job(job))
    path = f"/api/v1/research-center/runs/{run}"
    assert client.get(path + "/audit").json()["owner_audit_head"]["sequence"] == 1
    card = client.post(path + "/share-card", headers={"X-Workspace-Request": "1"})
    assert card.status_code == 200, card.text
    payload = card.json()
    assert {fact["source_id"] for fact in payload["card"]["facts"]} == {"sec"}
    assert "analysis" not in payload["card"] and "owner_id" not in payload["card"]
    assert payload["audit"]["sequence"] == 2
    chain = client.get("/api/v1/research-center/runs/audit-chain?limit=1").json()
    assert chain["next_after"] == 1
    tail = client.get("/api/v1/research-center/runs/audit-chain?after_seq=1").json()
    assert verify_research_audit.verify([chain, tail], payload["audit"])["verified_against_saved_head"]
    chain["entries"][0]["payload"]["operation"] = "changed"
    with pytest.raises(ValueError, match="invalid audit digest"):
        verify_research_audit.verify([chain, tail], payload["audit"])
    assert client.get("/api/v1/research-center/runs?kind=all&status=incomplete").json()["items"][0]["run_id"] == str(run)
    monkeypatch.setattr(settings, "research_workflow_export_sources", "")
    assert client.post(path + "/share-card", headers={"X-Workspace-Request": "1"}).status_code == 403
    app.dependency_overrides[get_current_user] = lambda: SessionUser(str(uuid4()), "other", "other@example.test", "user")
    assert client.get(path + "/audit").status_code == 404


def test_source_rules_block_unapproved_dataset_model_and_export(configured, monkeypatch):
    sample_data = sample()
    monkeypatch.setattr(settings, "research_center_model_sources", "sec,yahoo")
    monkeypatch.setattr(settings, "research_workflow_export_sources", "sec,yahoo")
    rules = [
        {"source": "sec", "market": "US", "dataset": "identity", "retain_days": 90},
        {"source": "sec", "market": "US", "dataset": "financials", "retain_days": 30, "model_send": True},
        {"source": "yahoo", "market": "US", "dataset": "daily_prices", "retain_days": 7, "export": True},
    ]
    monkeypatch.setattr(settings, "research_workflow_source_rules", json.dumps(rules))
    assert policy.lifetime("US", policy.archive_requirements(sample_data.model_dump(mode="json"), "US")) == timedelta(days=7)
    assert policy.export_sources("US", "financials") == set()
    values = narrative.scoped_values(sample_data, {"sec", "yahoo"}, approved_datasets=True)
    assert {"close_per_share", "pe_ttm"}.isdisjoint(row["metric_id"] for row in values.values())
    assert not backtest.permitted("US")  # No index-price permission was granted.
    monkeypatch.setattr(settings, "research_workflow_source_rules", json.dumps(rules[:-1]))
    with pytest.raises(policy.InputRevoked):
        evidence.qualified(sample_data)


def test_archive_expiry_preserves_rerun_deadline_and_removes_payload_only(configured, monkeypatch):
    owner, other = str(uuid4()), str(uuid4())
    data = sample()
    payload = data.model_dump(mode="json")
    monkeypatch.setattr(worker, "active_account", lambda _owner: True)
    plan = {"policy_revision": data.policy_revision, "sources": data.sources}
    created = store.enqueue(owner, "original", "original", data.instrument, data.as_of, plan, 3, 1, frozen=payload)
    original = created["run_id"]
    asyncio.run(worker.run_job(store.claim()))
    assert store.report(owner, original)
    until = finance.utcnow() + timedelta(hours=1)
    with store.connection() as conn:
        store.set_owner(conn, owner)
        conn.execute("UPDATE research_workflow.snapshots SET retain_until=%s WHERE run_id=%s", (until, original))
    created = store.enqueue(owner, "rerun", "rerun", data.instrument, data.as_of,
                            {**plan, "baseline_run_id": str(original)}, 3, 1, frozen=payload)
    rerun = created["run_id"]
    asyncio.run(worker.run_job(store.claim()))
    with store.connection() as conn:
        store.set_owner(conn, owner)
        assert conn.execute("SELECT retain_until FROM research_workflow.snapshots WHERE run_id=%s",
                            (rerun,)).fetchone()["retain_until"] == until
        conn.execute("UPDATE research_workflow.snapshots SET retain_until=now()-interval '1 second' WHERE run_id IN (%s,%s)",
                     (original, rerun))
    with pytest.raises(policy.ArchiveExpired):
        store.report(owner, original)
    pending = store.get(owner, original)
    assert pending["archive_removal_pending"] and not pending["report_available"] and not pending["stages"]
    with pytest.raises(LookupError):
        store.report(other, original)
    store.review_archive(owner, original)
    store.review_archive(owner, original)
    assert store.get(owner, original)["archive_removed_reason"] == "retention_expired"
    assert store.get(owner, original)["stages"] == []
    assert store.snapshot(owner, original) is None
    with pytest.raises(policy.ArchiveExpired):
        store.report(owner, original)
    assert [row["kind"] for row in store.events(owner, original, 0, 100)].count("archive_removed") == 1


def test_legacy_archive_backfill_and_revocation(configured, monkeypatch):
    owner = str(uuid4())
    snapshot = sample()
    payload = snapshot.model_dump(mode="json")
    plan = {"policy_revision": snapshot.policy_revision, "sources": snapshot.sources}
    monkeypatch.setattr(worker, "active_account", lambda _owner: True)
    parent = store.enqueue(owner, "parent", "parent", snapshot.instrument, snapshot.as_of, plan, 4, 1, frozen=payload)["run_id"]
    asyncio.run(worker.run_job(store.claim()))
    child = store.enqueue(owner, "child", "child", snapshot.instrument, snapshot.as_of,
                          {**plan, "baseline_run_id": str(parent)}, 4, 1, frozen=payload)["run_id"]
    asyncio.run(worker.run_job(store.claim()))
    origin = finance.utcnow() - timedelta(days=20)
    with store.connection() as conn:
        store.set_owner(conn, owner)
        conn.execute("UPDATE research_workflow.runs SET created_at=%s WHERE run_id=%s", (origin, parent))
        conn.execute("UPDATE research_workflow.snapshots SET retained_from=NULL,retain_until=NULL WHERE run_id=%s", (child,))
        conn.execute("DELETE FROM research_workflow.archive_review WHERE run_id=%s", (child,))
    store.schedule_existing_archives([owner])
    store.review_archive(owner, child)
    with store.connection() as conn:
        store.set_owner(conn, owner)
        row = conn.execute("SELECT retained_from,retain_until FROM research_workflow.snapshots WHERE run_id=%s", (child,)).fetchone()
        assert row["retained_from"] == origin
        assert row["retain_until"] == origin + timedelta(days=settings.research_workflow_retention_days)
    monkeypatch.setattr(settings, "research_workflow_retained_sources", "sec")
    with pytest.raises(policy.InputRevoked):
        store.report(owner, child)
    assert store.get(owner, child)["archive_removed_reason"] == "source_permission_changed"
    store.review_archive(owner, child)
    with pytest.raises(policy.InputRevoked):
        store.report(owner, child)
    assert store.snapshot(owner, child) is None


def test_unified_archive_pages_and_tags_are_owner_scoped(configured, monkeypatch):
    monkeypatch.setattr(settings, "research_center_features", "workflow,industry_workflow,research_criteria")
    owner = SessionUser(str(uuid4()), "QA", "qa@example.test", "user")
    other = SessionUser(str(uuid4()), "Other", "other@example.test", "user")
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: owner
    client = TestClient(app)
    path = "/api/v1/research-center/runs/archive"
    headers = {"X-Workspace-Request": "1"}
    snapshot = sample()
    instrument = snapshot.instrument.model_dump(mode="json")
    plan = {"policy_revision": snapshot.policy_revision, "sources": snapshot.sources}
    for kind in ("company", "event_study", "backtest", "debate"):
        run_plan = {**plan, "kind": kind if kind != "debate" else "company"}
        if kind == "debate":
            run_plan["analysis"] = {"version": narrative.DEBATE_VERSION}
        row = store.enqueue(owner.id, kind, kind, snapshot.instrument, snapshot.as_of, run_plan, 6, 1)
        store.cancel(owner.id, row["run_id"])
    note = industry.save(owner.id, "semiconductors", "QA note", "Private note content")
    criterion = criteria.create(owner.id, CriterionInput(instrument=instrument, kind="task",
        title="QA checkpoint", statement="Private statement", due_on=date(2026, 12, 8), timezone="UTC"))
    query = {"limit": 3}
    first = client.post(path, headers=headers, json=query)
    assert first.status_code == 200, first.text
    assert first.headers["cache-control"] == "private, no-store"
    assert [(row["kind"], row["title"]) for row in first.json()["items"]] == [
        ("criterion", "QA checkpoint"), ("note", "QA note"), ("debate", None)]
    assert "Private note content" not in first.text and "Private statement" not in first.text
    cursor = first.json()["cursor"]
    tail = client.post(path, headers=headers, json={**query, "cursor": cursor})
    assert [row["kind"] for row in tail.json()["items"]] == ["backtest", "event_study", "company"]
    assert client.post(path, headers=headers, json={**query, "cursor": cursor, "kind": "company"}).status_code == 409
    update = {"kind": "note", "record_id": str(note["note_id"]), "tags": [" Risk ", "risk", "半导体"]}
    assert client.put(path + "/tags", headers=headers, json=update).json() == {"tags": ["risk", "半导体"]}
    assert client.put(path + "/tags", headers=headers, json={**update, "kind": "criterion"}).status_code == 404
    results = client.post(path, headers=headers, json={"tag": "RISK"}).json()["items"]
    assert len(results) == 1 and results[0]["record_id"] == str(note["note_id"])
    results = client.post(path, headers=headers, json={"instrument": instrument, "status": "pending"}).json()["items"]
    assert len(results) == 1 and results[0]["record_id"] == str(criterion["criterion_id"])
    app.dependency_overrides[get_current_user] = lambda: other
    assert client.put(path + "/tags", headers=headers, json=update).status_code == 404
    assert client.post(path, headers=headers, json={}).json()["items"] == []
    assert client.post(path, headers=headers, json={**query, "cursor": cursor}).status_code == 409


def test_model_backtest_draft_requires_confirmation_and_never_enqueues(configured, monkeypatch):
    from types import SimpleNamespace

    user = SessionUser(str(uuid4()), "QA", "qa@example.test", "user")
    monkeypatch.setattr(settings, "research_center_features", "workflow,research_backtest,research_backtest_model")
    monkeypatch.setattr(research_workflow, "access_user", lambda _request: user)
    monkeypatch.setattr(research_workflow.workspace_quota, "acquire_scan", lambda *_: "lease")
    monkeypatch.setattr(research_workflow.workspace_quota, "release_scan", lambda _lease: None)
    used = []
    monkeypatch.setattr(research_workflow.workspace_quota, "use_deep_agent", lambda account: used.append(account.id))
    draft = {"start": "2025-01-02", "end": "2025-05-30", "strategy": "ma_cross", "fast": 10, "slow": 30, "unsupported": []}
    sent = []

    async def complete(data):
        sent.append(json.loads(data["messages"][1]["content"]))
        return {"content": json.dumps(draft)}

    route = {"profileId": str(uuid4()), "revision": 4, "protocol": "openai-chat", "model": "fixture"}
    monkeypatch.setattr(narrative, "route", lambda _owner: (route, SimpleNamespace(completion=complete)))
    app = FastAPI()
    app.include_router(backtest_router)
    app.dependency_overrides[get_current_user] = lambda: user
    client = TestClient(app)
    base = "/api/v1/research-center/backtests"
    headers = {"X-Workspace-Request": "1"}
    assert client.get(base + "/draft-route").json() == route
    body = {"instrument": {"market": "US", "code": "aapl"}, "instructions": "Daily MA crossover 10/30 from 2025-01-02 to 2025-05-30.",
            "route": route, "confirm_external": True}
    assert client.post(base + "/draft", headers=headers, json={**body, "confirm_external": False}).status_code == 422
    assert client.post(base + "/draft", headers=headers, json={**body, "route": {**route, "revision": 3}}).status_code == 409
    unsupported = client.post(base + "/draft", headers=headers, json={**body, "instructions": "Use 5 minute bars."})
    assert unsupported.json() == {"state": "unsupported", "issues": ["non_daily"]}
    assert sent == used == []
    response = client.post(base + "/draft", headers=headers, json=body)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["state"] == "review" and data["plan"]["spec"]["fast"] == 10
    assert sent == [{"instrument": {"market": "US", "code": "AAPL"}, "instructions": body["instructions"]}]
    assert used == [user.id]
    assert not store.listing(user.id, None, None, (None, None), 1, kind=None)
    draft["start"] = None
    assert client.post(base + "/draft", headers=headers, json=body).json() == {"state": "needs_input", "issues": ["start"]}
    draft["unsupported"] = ["benchmark"]
    assert client.post(base + "/draft", headers=headers, json=body).json() == {"state": "unsupported", "issues": ["benchmark"]}


def test_progress_stream_resumes_after_header_and_stays_owner_scoped(configured, monkeypatch):
    user = SessionUser(str(uuid4()), "QA", "qa@example.test", "user")
    data = sample()
    plan = {"policy_revision": data.policy_revision, "sources": data.sources}
    created = store.enqueue(user.id, "progress", "progress", data.instrument, data.as_of, plan, 3, 1)
    run = created["run_id"]
    store.cancel(user.id, run)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: user
    monkeypatch.setattr(research_workflow, "access_user", lambda _request: user)
    url = f"/api/v1/research-center/runs/{run}/events"
    headers = {"Accept": "text/event-stream", "Last-Event-ID": "1"}
    client = TestClient(app)
    response = client.get(url, headers=headers)
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    assert "id: 2\n" in response.text and "cancelled" in response.text and "id: 1\n" not in response.text
    assert client.get(url, headers={**headers, "Last-Event-ID": "12"}).status_code == 409
    assert len(client.get(url).json()["items"]) == 2
    monkeypatch.setattr(research_workflow, "access_user", lambda _request: None)
    assert client.get(url, headers=headers).content == b""
    app.dependency_overrides[get_current_user] = lambda: SessionUser(str(uuid4()), "Other", "other@example.test", "user")
    assert client.get(url, headers=headers).status_code == 404


def test_criterion_inbox_is_idempotent_and_keeps_owner_history(configured):
    owner, other = str(uuid4()), str(uuid4())
    created = criteria.create(owner, CriterionInput(instrument={"market": "US", "code": "AAPL"}, kind="falsifier",
        title="private title", statement="private thesis", due_on=date(2026, 2, 14), timezone="America/New_York"))
    key = created["criterion_id"]
    with store.connection() as conn:
        store.set_owner(conn, owner)
        row = conn.execute("SELECT sealed_content FROM research_workflow.criteria WHERE criterion_id=%s", (key,)).fetchone()
        assert "private thesis" not in row["sealed_content"]
        conn.execute("UPDATE research_workflow.criterion_schedule SET notify_at=now()-interval '1 day' WHERE criterion_id=%s", (key,))
    job = next(item for item in criteria.due() if item["criterion_id"] == key)
    criteria.make_notice(job, True)
    criteria.make_notice(job, True)
    assert len(criteria.inbox(owner)) == 1
    assert not criteria.inbox(other)
    assert criteria.mark_read(owner, key, created["revision"])["read_at"]
    command = CriterionReview(revision=created["revision"], outcome="broken", note="reviewed")
    assert criteria.mutate(owner, key, command, review=True)["status"] == "broken"
    assert not criteria.inbox(owner)
    assert criteria.history(owner, key)[0]["note"] == "reviewed"
    with pytest.raises(store.Conflict):
        criteria.mutate(owner, key, command, review=True)
    with pytest.raises(LookupError):
        criteria.history(other, key)


def test_criterion_push_respects_quiet_hours_and_cancels_older_revisions(configured, monkeypatch):
    owner = str(uuid4())
    now = finance.utcnow()
    assert delivery.outside_quiet_hours(datetime(2026, 2, 15, 23, tzinfo=UTC), "UTC") == datetime(2026, 2, 16, 8, tzinfo=UTC)
    morning = datetime(2026, 2, 15, 10, 15, tzinfo=UTC)
    assert delivery.outside_quiet_hours(morning, "UTC", "10:00", "10:30") == morning.replace(minute=30)
    assert delivery.outside_quiet_hours(morning, "UTC", "10:00", "10:00") == morning
    fold = datetime(2026, 11, 1, 5, 45, tzinfo=UTC)
    assert delivery.outside_quiet_hours(fold, "America/New_York", "22:00", "01:30") == fold.replace(hour=6, minute=30)
    monkeypatch.setattr(settings, "research_center_features", "workflow,research_criteria,research_criteria_push")
    monkeypatch.setattr(settings, "alert_fcm_service_account_file", "fixture.json")
    criterion = criteria.create(owner, CriterionInput(instrument={"market": "US", "code": "AAPL"}, kind="task",
        title="Private title", statement="Private statement", due_on=date(2026, 2, 17), timezone="UTC", notify_push=True,
        quiet_start="17:15", quiet_end="19:35"))
    assert (criterion["quiet_start"], criterion["quiet_end"]) == ("17:15", "19:35")
    key = criterion["criterion_id"]
    with store.connection() as conn:
        conn.execute("UPDATE research_workflow.criterion_schedule SET notify_at=now()-interval '5 minutes' WHERE criterion_id=%s", (key,))
    job = next(item for item in criteria.due() if item["criterion_id"] == key)
    criteria.make_notice(job, True)
    criteria.make_notice(job, True)
    assert criteria.inbox(owner)[0]["push_state"] == "waiting"
    with store.connection() as conn:
        records = conn.execute("SELECT next_at,expires_at FROM research_workflow.criterion_delivery WHERE criterion_id=%s", (key,)).fetchall()
    assert len(records) == 1 and records[0]["next_at"] >= now and records[0]["next_at"] < records[0]["expires_at"]
    criteria.mutate(owner, key, CriterionUpdate(revision=1, due_on=date(2026, 2, 18), timezone="UTC", notify_push=False), review=False)
    with store.connection() as conn:
        assert conn.execute("SELECT state FROM research_workflow.criterion_delivery WHERE criterion_id=%s", (key,)).fetchone()["state"] == "cancelled"
    assert not criteria.inbox(owner)


def test_ledger_import_is_transactional_and_replay_safe(configured):
    owner, other = str(uuid4()), str(uuid4())
    portfolio = portfolios.create(owner, PortfolioInput(name="QA ledger", cost_method="fifo"))["portfolio_id"]
    text = ("trade_date,action,currency,market,code,quantity,price,amount,external_id\n"
            "2025-01-02,deposit,HKD,,,,,100,flow\n"
            "2025-01-03,buy,HKD,HK,00700,1,20,,buy\n"
            "2025-01-06,sell,HKD,HK,00700,2,21,,invalid\n")
    prepared = portfolios.preview(owner, portfolio, text)
    assert prepared["replay_error"] == "sell_exceeds_position"
    with pytest.raises(ValueError):
        portfolios.commit(owner, portfolio, ImportCommit(plan_id=prepared["plan_id"], rows=[2, 3, 4]))
    assert portfolios.view(owner, portfolio)["total"] == 0
    selection = ImportCommit(plan_id=prepared["plan_id"], rows=[2, 3])
    first = portfolios.commit(owner, portfolio, selection)
    assert portfolios.commit(owner, portfolio, selection) == first
    assert portfolios.view(owner, portfolio)["positions"][0]["code"] == "00700"
    assert portfolios.view(owner, portfolio)["cash"]["HKD"] == "80"
    query = ScreenRequest(universes=["holdings"], portfolio_id=portfolio, explain=True)
    assert ("HK", "00700") in asyncio.run(screen.universe(query, owner))[0]
    with pytest.raises(LookupError):
        asyncio.run(screen.universe(query, other))
    original = portfolios.view(owner, portfolio)
    entry_id = original["items"][-1]["entry_id"]
    new_price = Entry(**({key: value for key, value in original["items"][-1].items() if key != "entry_id"} | {"price": "30"}))
    correction = LedgerCorrection(revision=first["revision"], correction_id=uuid4(), reason="Correct trade price", replacement=new_price)
    corrected = portfolios.correct(owner, portfolio, entry_id, correction)
    assert portfolios.correct(owner, portfolio, entry_id, correction) == corrected
    assert portfolios.view(owner, portfolio)["cash"]["HKD"] == "70"
    with pytest.raises(ValueError, match="negative_cash"):
        portfolios.correct(owner, portfolio, original["items"][0]["entry_id"],
                           LedgerCorrection(revision=corrected["revision"], correction_id=uuid4(), reason="Wrong deposit"))
    reversal = LedgerCorrection(revision=corrected["revision"], correction_id=uuid4(), reason="Cancelled fill")
    portfolios.correct(owner, portfolio, entry_id, reversal)
    assert portfolios.view(owner, portfolio)["cash"]["HKD"] == "100"
    assert portfolios.correction_history(owner, portfolio)[1]["before"]["price"] == "20"
    with pytest.raises(LookupError):
        portfolios.view(other, portfolio)


def test_document_locator_rejects_other_owner_and_changed_original(configured, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_url", str(tmp_path / "app.sqlite"))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    init_db()
    owner, other, item = str(uuid4()), str(uuid4()), uuid4().hex
    directory = tmp_path / "uploads"
    directory.mkdir(exist_ok=True)
    path = directory / f"{item}.txt"
    path.write_text("研发线索\nrevenue findings and references", encoding="utf-8")
    with get_db() as conn:
        conn.execute("INSERT INTO users(id,name,email,password_hash,role,created_at) VALUES(?,?,?,?,?,?)",
                     (owner, "QA", "qa@example.test", "test", "user", finance.utcnow().isoformat()))
        conn.execute("""INSERT INTO library_items(id,owner_id,name,type,kind,source,size_label,file_path,created_at)
            VALUES(?,?,?,'text','file','upload','1 KB',?,?)""", (item, owner, "Research", str(path), finance.utcnow().isoformat()))
    result = documents.index(owner, item)
    assert result["index_state"] == "queued"
    assert documents.index(owner, item) == result
    job = documents.claim_index()
    assert job["item_id"] == item and documents.status(owner, item)["index_state"] == "processing"
    documents.process_index(job, lambda _owner: True)
    result = documents.status(owner, item)
    assert result["status"] == "ready"
    hits = documents.search(owner, item, "revenue")
    assert len(hits) == 1
    assert "研发线索" in documents.locate(owner, item, hits[0]["locator_id"])["body"]
    with pytest.raises(LookupError):
        documents.locate(other, item, hits[0]["locator_id"])

    calls = []
    profile = {"profileId": str(uuid4()), "revision": 1, "protocol": "openai_chat_completions", "model": "fixture"}
    locator = str(hits[0]["locator_id"])

    class Runtime:
        async def completion(self, body):
            seen = json.loads(body["messages"][1]["content"])
            calls.append(seen)
            return {"content": json.dumps({"text": "Forecast text.", "citations": [locator]})}

    monkeypatch.setattr(settings, "research_center_features", "workflow,research_library,research_document_model")
    monkeypatch.setattr(narrative, "route", lambda _owner: (profile, Runtime()))
    app = FastAPI()
    app.include_router(research_library.router)
    app.dependency_overrides[get_current_user] = lambda: SessionUser(owner, "QA", "qa@example.test", "user")
    client = TestClient(app)
    request = {"confirm_external": True, "version": hits[0]["version"], "locators": [locator],
               "route": profile, "question": "What source is provided?", "attempt_id": str(uuid4())}
    endpoint = f"/api/library/{item}/research-answer"
    headers = {"X-Workspace-Request": "1"}
    assert client.post(endpoint, headers=headers, json=request | {"confirm_external": False}).status_code == 422
    assert client.post(endpoint, headers=headers, json=request | {"locators": [str(uuid4())]}).status_code == 404
    response = client.post(endpoint, headers=headers, json=request)
    assert response.status_code == 200, response.text
    assert response.json()["answer"]["citations"] == [locator]
    assert [row["locator_id"] for row in calls[0]["excerpts"]] == [locator]
    assert client.post(endpoint, headers=headers, json=request).status_code == 409
    assert len(calls) == 1

    config = ("fixture", "version-one", "private-local")
    monkeypatch.setattr(document_vectors, "model", lambda: config)
    encoded = []

    def encode(_, texts, *, query=False):
        encoded.append((query, texts))
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(document_vectors, "encode", encode)
    embedding_url = f"/api/library/{item}/research-embedding"
    search_url = f"/api/library/{item}/research-search"
    consent = {"confirm_local": True, "version": hits[0]["version"]}
    assert client.post(embedding_url, headers=headers, json=consent | {"confirm_local": False}).status_code == 422
    assert client.post(embedding_url, headers=headers, json=consent | {"version": "a"*64}).status_code == 409
    assert client.post(embedding_url, headers=headers, json=consent).status_code == 202
    documents.process_index(documents.claim_index(), lambda _owner: True)
    assert documents.status(owner, item)["embedding_ready"]
    assert encoded == [(False, [documents.locate(owner, item, hits[0]["locator_id"])["body"]])]
    query = {"query": "earnings outlook", "method": "hybrid"}
    response = client.post(search_url, headers=headers, json=query)
    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["locator_id"] == locator
    assert response.json()["items"][0]["matches"] == ["semantic"]
    assert "embedding" not in response.json()["items"][0]
    both = client.post(search_url, headers=headers, json=query | {"query": "revenue"}).json()["items"][0]
    assert both["matches"] == ["keyword", "semantic"]
    app.dependency_overrides[get_current_user] = lambda: SessionUser(other, "Other", "other@example.test", "user")
    assert client.post(search_url, headers=headers, json=query).status_code == 404
    assert client.delete(embedding_url, headers=headers).status_code == 404
    app.dependency_overrides[get_current_user] = lambda: SessionUser(owner, "QA", "qa@example.test", "user")
    monkeypatch.setattr(document_vectors, "model", lambda: (config[0], "changed-model-version", config[2]))
    assert not documents.status(owner, item)["embedding_ready"]
    assert client.post(search_url, headers=headers, json=query).json()["items"] == []
    assert client.post(embedding_url, headers=headers, json=consent).status_code == 202
    queued = documents.claim_index()
    assert client.delete(embedding_url, headers=headers).status_code == 204
    documents.process_index(queued, lambda _owner: True)
    assert not documents.status(owner, item)["embedding_present"]
    assert documents.search(owner, item, "revenue")[0]["locator_id"] == hits[0]["locator_id"]
    with store.connection() as conn:
        store.set_owner(conn, owner)
        assert conn.execute("""SELECT embedding FROM research_workflow.library_chunks WHERE owner_id=%s AND item_id=%s""",
                            (owner, item)).fetchone()["embedding"] is None

    path.write_text("Different original", encoding="utf-8")
    assert documents.search(owner, item, "revenue") == []
    with pytest.raises(LookupError):
        documents.locate(owner, item, hits[0]["locator_id"])
    assert documents.index(owner, item)["index_state"] == "queued"
    job = documents.claim_index()
    documents.unindex(owner, item)
    documents.process_index(job, lambda _owner: True)
    assert documents.status(owner, item)["status"] == "not_indexed"


def test_pdf_ocr_labels_only_recognized_pages_and_preserves_offsets(monkeypatch):
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=216, height=288)
    writer.add_blank_page(width=216, height=288)
    stream = BytesIO()
    writer.write(stream)
    original = stream.getvalue()
    assert research_document_parser.extract(original, ".pdf")["status"] == "needs_ocr"
    monkeypatch.setattr(research_document_parser, "recognize_pdf",
                        lambda *_: {"p.1": ("研" * 2000, 82), "p.2": ("", None)})
    parsed = research_document_parser.extract(original, ".pdf", "fixture")
    assert parsed["status"] == "partial"
    assert [row["confidence"] for row in parsed["chunks"]] == [82, 82]
    assert [row["start_offset"] for row in parsed["chunks"]] == [0, 1800]


def test_legacy_cutover_preserves_opening_and_detects_changed_mapping(configured, tmp_path, monkeypatch):
    source, owner, other = tmp_path / "legacy.sqlite", str(uuid4()), str(uuid4())
    monkeypatch.setattr(settings, "database_url", str(source))
    init_db()
    with sqlite3.connect(source) as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("""INSERT INTO portfolios(id,user_id,name,initial_capital,updated_at)
            VALUES(1,101,'Legacy portfolio',100,'2025-01-02 15:00:00')""")
        conn.execute("""INSERT INTO portfolio_positions(id,portfolio_id,code,market,quantity,avg_cost)
            VALUES(3,1,'00700','CN',2,25)""")
    monkeypatch.setattr(worker, "active_account", lambda _owner: True)
    monkeypatch.setattr(settings, "research_center_features", "workflow,portfolio_ledger")
    mapping = migrate_legacy_portfolio.Mapping(source_key=f"fixture-{uuid4()}", legacy_id=1, legacy_owner="101",
        target_owner=owner, opening_on=date(2025, 1, 2), currency="HKD", positions={3: {"market": "HK", "code": "00700"}})
    prepared = migrate_legacy_portfolio.preflight(source, mapping)
    assert prepared["reconciled_opening"]["positions"][0]["basis"] == "50.0"
    assert not portfolios.listing(owner)
    with pytest.raises(store.Conflict):
        migrate_legacy_portfolio.commit(source, mapping, "wrong digest")
    saved = migrate_legacy_portfolio.commit(source, mapping, prepared["digest"])
    assert migrate_legacy_portfolio.commit(source, mapping, prepared["digest"]) == saved
    assert portfolios.view(owner, saved["portfolio_id"])["cash"] == {"HKD": "100.0"}
    other_mapping = mapping.model_copy(update={"target_owner": other})
    other_plan = migrate_legacy_portfolio.preflight(source, other_mapping)
    with pytest.raises(store.Conflict):
        migrate_legacy_portfolio.commit(source, other_mapping, other_plan["digest"])
    assert not portfolios.listing(other)
