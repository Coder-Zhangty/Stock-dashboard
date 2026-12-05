import asyncio
from datetime import UTC, datetime, timedelta
import json
import os
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.asyncio import Redis

from app.api.deps import SessionUser
from app.api.routes import autopilot
from app.autopilot_risk_service import decide
from app.core import database
from app.core.secrets import SecretsManager
from app.schemas.autopilot_daemon import DaemonEvent
from app.schemas.autopilot import GuardInput, Policy
from app.schemas.market_series import OHLCVBar
from app.schemas.microstructure import FlowBar, OrderFlow
from app.schemas.trading import OrderRequest
from app.services import (
    alert_routing, autopilot_bias, autopilot_daemon, autopilot_events as events, autopilot_guardian as guardian,
    autopilot_intelligence as intel, autopilot_lifecycle as life, paper_trading as paper, personal_playbook,
)


@pytest.fixture
def owner(tmp_path, monkeypatch):
    monkeypatch.setattr(database.settings, "database_url", str(tmp_path / "autopilot-daemon.db"))
    monkeypatch.setattr(database.settings, "autopilot_enabled", True)
    database.init_db()
    user = SessionUser(uuid4().hex, "Daemon QA", "daemon@example.test", "user", "PRO", uuid4().hex)
    with database.get_db() as conn:
        conn.execute("INSERT INTO users(id,name,email,password_hash,role,created_at) VALUES(?,?,?,?,?,?)",
                     (user.id, user.name, user.email, "fixture", user.role, "2026-12-01"))
        conn.execute("""INSERT INTO user_sessions(id,user_id,refresh_token_hash,expires_at,created_at,push_channel,push_token_enc)
            VALUES(?,?,?,?,?,?,?)""", (user.session_id, user.id, uuid4().hex, "2099-01-01", "2026-12-01", "APNS",
            SecretsManager(database.settings).encrypt("device-fixture")))
    return user


def event(kind, stamp, symbol="AAPL", owner=None, data=None):
    return DaemonEvent(id=(uuid4().hex + uuid4().hex), kind=kind, market="US", symbol=symbol,
                       owner=owner, occurred_at=stamp, data=data or {})


def test_fifty_redis_events_emit_one_high_priority_mobile_card(owner, monkeypatch):
    dsn = os.getenv("AUTOPILOT_TEST_REDIS_URL")
    if not dsn:
        pytest.skip("Set AUTOPILOT_TEST_REDIS_URL to an isolated Redis test database")
    name = f"trade:daemon-test:{uuid4().hex}"
    monkeypatch.setattr(events, "STREAM", name)
    monkeypatch.setattr(database.settings, "alert_apns_gateway", "")
    now = events.now_ms()
    sent = []
    with database.get_db() as conn:
        for index in range(50):
            events.enqueue(conn, "RADAR", f"volume-{index}", now - 540_000 + index * 11_000,
                           {"kind": "volume", "close": 100 + index * .01, "return_pct": 1, "volume_ratio": 4},
                           market="US", symbol="AAPL", owner=owner.id)

    async def research(*_):
        return {"headline": "放量异动", "summary": "相关快讯不足", "symbol": "AAPL", "market": "US"}

    async def authorized(*_):
        return True

    monkeypatch.setattr(autopilot_daemon, "relevant", authorized)
    monkeypatch.setattr(autopilot_daemon.workflows, "radar", research)

    class Mobile:
        async def apns(self, token, message):
            sent.append((token, message["event_id"], message["severity"]))
            return "delivered"

    async def run():
        async with Redis.from_url(dsn, decode_responses=True) as client:
            await client.xgroup_create(name, events.GROUP, id="0", mkstream=True)
            try:
                await events.relay(client)
                for _ in range(4):
                    await events.consume(client, "fixture", autopilot_daemon.process)
                assert await client.xlen(name) == 0
                jobs = alert_routing._claim_intel()
                assert len(jobs) == 1
                async with httpx.AsyncClient() as push_client:
                    await alert_routing._deliver_intel(push_client, jobs[0], Mobile())
                assert not alert_routing._claim_intel()
            finally:
                await client.delete(name)
    asyncio.run(run())
    assert len(intel.read(owner.id)) == len(sent) == 1
    assert sent[0][2] == "HIGH"
    with database.get_db() as conn:
        assert conn.execute("SELECT count(*) FROM autopilot_event_receipts").fetchone()[0] == 50
    mild = event("RADAR", now)
    assert intel.publish(owner.id, mild, "RADAR:velocity", "US:AAPL", 2, {"headline": "普通异动"})
    assert not alert_routing._claim_intel()
    assert intel.publish(owner.id, event("RADAR", now + 1), "RADAR:volume", "US:AAPL", 3,
                         {"headline": "再次突破"}, price=104)
    assert intel.publish(owner.id, event("RADAR", now + 2), "RADAR:volume", "US:AAPL", 4,
                         {"headline": "结构升级"}, price=104)


def test_entry_mark_partial_close_and_archival(owner, monkeypatch):
    stamp = events.now_ms() - 1_200_000
    buy = paper.make_order(OrderRequest(market="US", symbol="AAPL", quantity=10, order_type="LIMIT", side="BUY",
                                        entry_price=100, stop_loss_price=95, take_profit_price=120, client_id="journal-buy-000"))
    exit_ = paper.make_order(OrderRequest(market="US", symbol="AAPL", quantity=5, order_type="LIMIT", side="SELL",
                                        entry_price=108, reduce_only=True, client_id="journal-close-000"))
    chart_bar = OHLCVBar(timestamp=stamp, open=100, close=108, high=110, low=94, volume=550)
    with database.get_db() as conn:
        life.fill(conn, owner.id, buy, 10, 100, stamp, fee=1)
        life.mark(conn, "US", "AAPL", chart_bar, stamp + 1, stamp + 300_000, broker="PAPER")
        life.fill(conn, owner.id, exit_, 5, 108, stamp + 400_000, fee=.54)
        life.fill(conn, owner.id, exit_, 5, 109, stamp + 700_000, fee=.545)
        row = conn.execute("SELECT * FROM autopilot_position_lifecycle WHERE user_id=?", (owner.id,)).fetchone()
        assert row["status"] == "CLOSED" and row["quantity"] == 0
        assert row["realized"] == pytest.approx(82.915)
        assert row["mfe"] == pytest.approx(.1) and row["mae"] == pytest.approx(-.06)

    async def snapshot(*args):
        return {"chart": {"annotations": {"poc": 97}, "bars": []}, "features": {"fear_greed": 84, "structure": "BREAKOUT", "volume_ratio": 2.2}}

    async def review(*args):
        return "fixture review"

    monkeypatch.setattr(life, "snapshot", snapshot)
    monkeypatch.setattr(life, "review", review)
    monkeypatch.setattr(personal_playbook, "project_guardian", lambda _: None)
    closed = event("FILL", stamp + 700_000, owner=owner.id, data={"position_id": row["position_id"], "closed": True})
    asyncio.run(life.on_fill(owner, closed))
    asyncio.run(life.on_fill(owner, closed))
    stored = life.list_positions(owner.id, True)
    assert len(stored) == 1 and stored[0]["archive"]["classification"] == "UNPLANNED_GAIN"
    assert stored[0]["archive"]["entry"]["features"]["volume_ratio"] == 2.2
    assert stored[0]["archive"]["comment"] == "fixture review"


def test_guardian_structure_flow_and_crowding_are_independent():
    row = {"direction": 1, "entry_json": json.dumps({"price": 100, "stop": 95, "chart": {
        "annotations": {"poc": 97, "support": 96}}})}
    bars = [{"close": price, "timestamp": 1000+i} for i, price in enumerate((90, 94, 94, 93))]
    flow = OrderFlow(market="US", symbol="AAPL", timeframe="5m", source="verified fixture", method="aggressor", partial=False,
                     bars=[FlowBar(timestamp=1000+i, buy_vol=1, sell_vol=3, delta=-2, cvd=-2*i) for i in range(4)], points=[])
    signals, coverage = guardian.deviations(row, bars, flow, ([], {"percentiles": {"social_heat": .97, "turnover": .98}}))
    assert {row["id"] for row in signals} == {"POC", "STRUCTURE", "INITIAL_STOP", "CVD_DIVERGENCE", "CROWDING"}
    assert coverage["social_and_turnover_3y"]
    assert not any(item["id"] == "CROWDING" for item in guardian.deviations(row, bars, None, ([], {
        "percentiles": {"social_heat": .99},
    }))[0])


def test_behavior_audit_uses_samples_and_only_recommends_observed_bias():
    stamp = events.now_ms()
    sample = [{"closed_at": stamp - 1_000 * index, "opened_at": stamp - 30_000, "direction": 1,
               "archive": {"return_pct": -.005 if index < 5 else .005, "mae": -.009,
                           "entry": {"features": {"fear_greed": 85 if index < 5 else 65, "structure": "BREAKOUT"}}}}
              for index in range(10)]
    audit = autopilot_bias.compare(sample, stamp)
    assert audit["chase"]["win_rate"] == 0 and audit["chase"]["comparison_win_rate"] == 1
    assert audit["recommended_controls"][0]["kind"] == "OVERHEAT_HALF"
    assert not autopilot_bias.compare(sample[:4], stamp)["recommended_controls"]


def test_pgvector_encrypted_owner_scoped_memories(monkeypatch):
    dsn = os.getenv("AUTOPILOT_PLAYBOOK_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set AUTOPILOT_PLAYBOOK_TEST_DATABASE_URL to an isolated pgvector PostgreSQL")
    monkeypatch.setattr(database.settings, "knowledge_database_url", dsn)
    monkeypatch.setattr(database.settings, "autopilot_playbook_key", f"test-private-key-{uuid4().hex}")
    personal_playbook.migrate()
    first, second = uuid4().hex, uuid4().hex
    rule = "突破时量比至少2.5，财报前3天不交易"
    try:
        tags = personal_playbook.conditions(rule)
        assert tags == {"min_vol_ratio": 2.5, "avoid_earnings_days": 3}
        saved = personal_playbook.save(first, "IRON_RULE", "放量突破", rule, tags=tags, context={"volume_ratio": 2.5, "symbol": "AAPL"})
        with personal_playbook.connection(first) as conn:
            row = conn.execute("SELECT sealed_payload,vector_dims(embedding) AS dims FROM personal_playbook_memories WHERE user_id=%s",
                               (first,)).fetchone()
            assert row["dims"] == 1536 and rule not in row["sealed_payload"]
        assert personal_playbook.list_memories(first)[0]["content_markdown"] == rule
        assert personal_playbook.list_memories(second) == []
        assert personal_playbook.match(second, "放量突破", {"volume_ratio": 2.5}) == []
        assert not personal_playbook.delete(second, saved["memory_id"])
        matched = asyncio.run(personal_playbook.matches(first, "放量突破", {"symbol": "AAPL", "volume_ratio": 1.3}))
        assert matched[0]["checks"][0]["state"] == "CONFLICT"
    finally:
        with personal_playbook.connection(first) as conn:
            conn.execute("DELETE FROM personal_playbook_memories WHERE user_id=%s", (first,))


def test_release_and_broker_fill_webhooks_are_authenticated_and_deduplicated(owner, monkeypatch):
    release_token, fill_token = uuid4().hex, uuid4().hex
    monkeypatch.setattr(database.settings, "autopilot_release_token", release_token)
    monkeypatch.setattr(database.settings, "autopilot_release_sources", "test-industry-feed")
    monkeypatch.setattr(database.settings, "autopilot_fill_token", fill_token)
    monkeypatch.setattr(database.settings, "autopilot_fill_brokers", "QMT")
    monkeypatch.setattr(autopilot.broker_adapters, "enabled_brokers", lambda _: ["PAPER", "QMT"])
    app = FastAPI()
    app.include_router(autopilot.router)
    stamp = datetime.now(UTC) - timedelta(seconds=1)
    release = {"event_id": "release-1", "kind": "CPI", "market": "US", "title": "CPI released", "source": "test-industry-feed",
               "occurred_at": stamp.isoformat(), "actual": 2.5, "consensus": 2.3}
    opening = {"user_id": owner.id, "broker": "QMT", "market": "CN", "symbol": "600519",
               "execution_id": "fill-1", "order_reference": "order-1", "timestamp": stamp.isoformat(),
               "side": "BUY", "quantity": 100, "price": 100, "initial_stop": 90, "fee": 1}
    with TestClient(app) as client:
        path = "/api/v1/autopilot/events/release"
        assert client.post(path, json=release).status_code == 403
        headers = {"Authorization": f"Bearer {release_token}"}
        assert client.post(path, headers=headers, json=release | {"source": "unapproved"}).status_code == 403
        assert client.post(path, headers=headers, json=release).status_code == 202
        assert client.post(path, headers=headers, json=release).status_code == 202
        path = "/api/v1/autopilot/events/fill"
        assert client.post(path, json=opening).status_code == 403
        headers = {"Authorization": f"Bearer {fill_token}"}
        assert client.post(path, headers=headers, json=opening).json() == {"recorded": True}
        assert client.post(path, headers=headers, json=opening).json() == {"recorded": False}
        assert client.post(path, headers=headers, json=opening | {"execution_id": "fill-2", "timestamp":
            (stamp-timedelta(seconds=1)).isoformat()}).status_code == 422
    with database.get_db() as conn:
        assert conn.execute("SELECT count(*) FROM autopilot_event_outbox WHERE json_extract(payload,'$.kind')='RELEASE'").fetchone()[0] == 1
        assert conn.execute("SELECT quantity FROM autopilot_position_lifecycle").fetchone()[0] == 100


def test_bias_controls_are_enforced_in_independent_sizing(owner):
    values = {"owner": owner.id, "broker": "PAPER", "account_key": "paper-USD", "currency": "USD", "entry": 100,
              "stop": 95, "target": 110, "lot": 1, "atr": 4, "equity": 100000, "buying_power": 100000, "fear_greed": 85}
    state = {"currency": "USD", "heartbeat_at": 5000, "observed_at": 5000, "last_loss_at": None}
    guarded = GuardInput.model_validate(values)
    baseline = decide(guarded, Policy(), state, False, 5000)
    heated = decide(guarded, Policy(), state, False, 5000, ["OVERHEAT_HALF"])
    assert heated["recommended_qty"] <= baseline["recommended_qty"] / 2
    assert "OVERHEAT_HALF_SIZE" in heated["warnings"]
    assert "SENTIMENT_NOT_VERIFIED" in decide(guarded.model_copy(update={"fear_greed": None}), Policy(), state, False, 5000,
                                              ["OVERHEAT_HALF"])["warnings"]
    loss = guarded.model_copy(update={"latest_large_loss_at": 3000})
    assert "POST_LARGE_LOSS_COOLDOWN" in decide(loss, Policy(), state, False, 5000, ["LARGE_LOSS_COOLDOWN"])["warnings"]
