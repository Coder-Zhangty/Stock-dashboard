import asyncio
import hashlib
import hmac
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import SessionUser, get_current_user, get_optional_user
from app.api.routes import drawings, replay, workspace_alerts
from app.core import database
from app.schemas.drawings import DrawingObject
from app.schemas.indicator import IndicatorManifest
from app.schemas.indicator_studio import GeneratedIndicator
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.schemas.workspace_alert import DrawingRule, PriceRule
from app.services import alert_webhook, indicator_studio
from app.services import replay_service as playback
from app.services import workspace_alerts as alerts

DAY = 86_400_000
BASE = 1_577_836_800_000
HEADERS = {"X-Workspace-Request": "1"}
CONTEXT = {"symbol": "BTC-USD", "market": "CRYPTO", "timeframe": "1D"}


def market_series():
    return StandardOHLCV(
        symbol="BTC-USD", market="CRYPTO", timeframe="1D", adjustment="unadjusted", source="fixture", volume_unit="base_asset",
        bars=[OHLCVBar(timestamp=BASE + i * DAY, open=opening, close=close,
                      high=max(opening, close) + 1, low=min(opening, close) - 1, volume=500)
              for i, (opening, close) in enumerate([(99, 100), (94, 90), (92, 95), (99, 111), (95, 85), (100, 115), (110, 80)])],
    )


def test_replay_reveals_one_bar_and_models_open_fill_and_target(monkeypatch):
    history = market_series()

    async def load(*args, **kwargs):
        assert kwargs == {"fresh": True}
        return history

    monkeypatch.setattr(playback, "load_series", load)
    monkeypatch.setattr(playback, "time", lambda: (BASE + 6.5 * DAY) / 1000)
    app = FastAPI()
    app.include_router(replay.router)
    owner = "first"
    app.dependency_overrides[get_optional_user] = lambda: SessionUser(owner, owner, "", "user")
    client = TestClient(app)
    response = client.post("/api/replay/start", headers=HEADERS, json=CONTEXT | {
        "cutoff": BASE + 2 * DAY, "initial_cash": 1000, "fee_bps": 0, "slippage_bps": 0,
    })
    assert response.status_code == 200, response.text
    result = response.json()
    assert [bar["timestamp"] for bar in result["bars"]] == [BASE, BASE + DAY, BASE + 2 * DAY]
    assert result["report"] is None and result["fills"] == []
    replay_id = result["replay_id"]

    def perform(revision, action, **params):
        return client.post("/api/replay/action", headers=HEADERS,
                           json={"replay_id": replay_id, "revision": revision, "action": action, **params})

    owner = "other"
    assert perform(0, "step").status_code == 404
    owner = "first"
    queued = perform(0, "buy_open").json()
    assert queued["pending"] == "buy" and not queued["fills"] and not queued["bars"]
    assert perform(1, "risk", stop=94, target=106).status_code == 200
    assert perform(1, "step").status_code == 409
    reply = perform(2, "step").json()
    assert len(reply["bars"]) == 1 and reply["bars"][0]["timestamp"] == BASE + 3 * DAY
    assert [(fill["reason"], fill["price"]) for fill in reply["fills"]] == [("open", 99), ("target", 106)]
    assert reply == perform(2, "step").json()
    assert perform(3, "step").json()["can_step"]
    final = perform(4, "step").json()
    assert not final["can_step"] and final["cutoff"] == BASE + 5 * DAY
    assert final["report"]["win_rate"] == 1


def test_replay_stop_priority_and_reset(monkeypatch):
    history = market_series()
    history.bars[3] = OHLCVBar(timestamp=BASE + 3 * DAY, open=99, close=111, high=112, low=90, volume=500)

    async def load(*args, **kwargs):
        return history

    monkeypatch.setattr(playback, "load_series", load)
    monkeypatch.setattr(playback, "time", lambda: (BASE + 6.5 * DAY) / 1000)
    app = FastAPI()
    app.include_router(replay.router)
    client = TestClient(app)
    start = client.post("/api/replay/start", headers=HEADERS, json=CONTEXT | {
        "cutoff": BASE + 2 * DAY, "initial_cash": 1000, "fee_bps": 0, "slippage_bps": 0,
    }).json()
    request = {"replay_id": start["replay_id"]}
    for revision, action, options in [
        (0, "buy_close", {}), (1, "risk", {"stop": 94, "target": 106}), (2, "step", {}), (3, "finish", {}),
    ]:
        result = client.post("/api/replay/action", headers=HEADERS,
                             json=request | {"revision": revision, "action": action, **options})
        assert result.status_code == 200, result.text
    report = result.json()["report"]
    assert [fill["reason"] for fill in report["fills"]] == ["close", "stop"]
    assert [fill["price"] for fill in report["fills"]] == [95, 94]
    assert report["win_rate"] == 0 and report["closed_trades"] == 1
    assert [point["timestamp"] for point in report["points"]] == [BASE + 2 * DAY, BASE + 3 * DAY]
    reset = client.post("/api/replay/action", headers=HEADERS, json=request | {"revision": 4, "action": "reset"}).json()
    assert reset["bars"] == start["bars"] and reset["cash"] == 1000 and reset["fills"] == []


@pytest.fixture
def alert_database(tmp_path, monkeypatch):
    monkeypatch.setattr(database.settings, "database_url", str(tmp_path / "alerts.db"))
    monkeypatch.setattr(database.settings, "upload_dir", str(tmp_path / "uploads"))
    database.init_db()
    with database.get_db() as connection:
        connection.executemany(
            "INSERT INTO users (id,name,email,password_hash,role,created_at) VALUES (?,?,?,?,?,?)",
            [(name, name, f"{name}@example.org", "test", "user", "2026-11-01") for name in ("one", "two")],
        )


def test_alerts_evaluate_confirmed_bars_once_for_all_condition_types(alert_database, monkeypatch):
    history = market_series()
    clock = BASE + 2 * DAY + DAY // 2
    monkeypatch.setattr(alerts, "now_ms", lambda: clock)
    calls = []

    async def load(symbol, market, timeframe, count, *, fresh):
        calls.append((symbol, market, timeframe, fresh))
        return history

    monkeypatch.setattr(alerts, "load_series", load)
    app = FastAPI()
    app.include_router(workspace_alerts.router)
    app.include_router(drawings.router)
    owner = "one"
    app.dependency_overrides[get_current_user] = lambda: SessionUser(owner, owner, "", "user")
    client = TestClient(app)
    api = "/api/workspace-alerts"
    shape = {key: value for key, value in CONTEXT.items() if key != "timeframe"}
    assert client.put("/api/drawings", headers=HEADERS, json=shape | {
        "drawing_id": "level", "tool_type": "horizontal_line", "points": [{"timestamp": BASE, "price": 105}],
    }).status_code == 204
    custom_id = "ai_" + "a" * 32
    indicator_studio._save("one", GeneratedIndicator(
        manifest=IndicatorManifest(
            indicator_id=custom_id, name="Trend", name_en="Trend", overlay=True, inputs=[], execution="server",
            plots=[{"type": "line", "id": "line", "title": "Close", "pane": "main", "color": "#334455"}],
        ), description="Rising and falling closes", provider_model="fixture", has_strategy=True,
        code="""def calculate(bars, params):
    close = bars["close"]
    previous = ta.lag(close, 1)
    return {"line": close, "entry": close > previous, "exit": close < previous}
""",
    ))
    conditions = {
        "Price": {"kind": "price", "operator": "cross_up", "level": 100},
        "Drawing": {"kind": "drawing", "operator": "touch", "drawing_id": "level"},
        "Built-in": {"kind": "indicator", "indicator_id": "ma_cross", "signal": "up", "params": {"fast": 2, "slow": 3}},
        "Custom": {"kind": "indicator", "indicator_id": custom_id, "signal": "entry"},
    }
    ids = {}
    for name, condition in conditions.items():
        response = client.post(api, headers=HEADERS, json=CONTEXT | {
            "name": name, "condition": condition, "message": "{condition_name}: {close}",
        })
        assert response.status_code == 201, response.text
        ids[name] = response.json()["id"]
    assert client.get("/api/drawings", params=shape).json()[0]["alert_enabled"]
    owner = "two"
    assert client.patch(f"{api}/{ids['Price']}", headers=HEADERS, json={"enabled": False}).status_code == 404
    assert client.get(api).json() == []
    owner = "one"
    clock = BASE + 6 * DAY + DAY // 2
    asyncio.run(alerts.poll_alerts())
    events = client.get(f"{api}/events").json()
    assert {row["condition_name"] for row in events} == set(conditions)
    assert all(row["timestamp"] <= clock and row["status"] == "local" for row in events)
    assert [row["price"] for row in events if row["condition_name"] == "Price"] == [115, 111]
    assert calls == [("BTC-USD", "CRYPTO", "1D", True)]
    asyncio.run(alerts.poll_alerts())
    assert client.get(f"{api}/events").json() == events
    assert client.patch(f"{api}/{ids['Drawing']}", headers=HEADERS, json={"enabled": False}).status_code == 200
    assert not client.get("/api/drawings", params=shape).json()[0]["alert_enabled"]


def test_signed_webhook_uses_pinned_destination_and_does_not_follow_redirect(monkeypatch):
    async def ips(url):
        assert url.host == "receiver.example.org"
        return ["8.8.8.8"]

    monkeypatch.setattr(alert_webhook, "public_ips", ips)
    payload = b'{"event":"ALERT_TRIGGERED"}'

    def receiver(request):
        assert request.url.host == "8.8.8.8"
        assert request.headers["Host"] == request.extensions["sni_hostname"] == "receiver.example.org"
        assert request.content == payload and request.headers["X-Trade-Event-ID"] == "fixed-id"
        signed = request.headers["X-Trade-Timestamp"].encode() + b"." + payload
        signature = hmac.new(b"test", signed, hashlib.sha256).hexdigest()
        assert request.headers["X-Trade-Signature"] == f"sha256={signature}"
        return httpx.Response(302, headers={"Location": "https://elsewhere.example.org"})

    async def send():
        async with httpx.AsyncClient(transport=httpx.MockTransport(receiver), follow_redirects=False) as client:
            assert await alert_webhook.deliver(client, alert_webhook.endpoint("https://receiver.example.org/alerts"), payload, "test", "fixed-id") == 302

    asyncio.run(send())
    for address in ("https://127.0.0.1/", "https://[::1]/", "http://receiver.example.org/", "https://receiver.example.org:8000/"):
        with pytest.raises(ValueError):
            alert_webhook.endpoint(address)


def test_price_channels_and_trend_use_timestamp_aligned_levels():
    bars = market_series().bars
    enter = PriceRule(kind="price", operator="enter_channel", level=84, upper=96)
    leave = PriceRule(kind="price", operator="leave_channel", level=84, upper=96)
    assert alerts.matches(enter, bars[1], bars[0], None)
    assert not alerts.matches(enter, bars[2], bars[1], None)
    assert alerts.matches(leave, bars[3], bars[2], None)
    shape = DrawingObject(
        drawing_id="trend", symbol="BTC-USD", market="CRYPTO", tool_type="trend_line",
        points=[{"timestamp": BASE + DAY, "price": 94}, {"timestamp": BASE + 2 * DAY, "price": 98}],
    )
    above = DrawingRule(kind="drawing", operator="cross_up", drawing_id="trend")
    assert alerts.drawing_level(shape, bars[0].timestamp) is None
    assert alerts.drawing_level(shape, bars[3].timestamp) == 102
    assert alerts.matches(above, bars[3], bars[2], shape)


def test_outbox_retries_once_and_preserves_event_id(alert_database, monkeypatch):
    clock = BASE
    monkeypatch.setattr(alerts, "now_ms", lambda: clock)
    definition = alerts.AlertCreate(**CONTEXT, name="Webhook", webhook_url="https://receiver.example.org/alerts",
                                    condition={"kind": "price", "operator": "cross_up", "level": 100})
    rule = alerts.create_rule("one", definition)
    with database.get_db() as connection:
        row = connection.execute("SELECT * FROM workspace_alerts WHERE id=?", (rule.id,)).fetchone()
    bar = market_series().bars[3]
    clock = bar.timestamp + DAY
    event = alerts.payload_for(row, bar, clock, "stable-id", definition.condition)
    alerts.commit_evaluation(row, clock, [event])
    ids = []

    async def send(client, url, raw, secret, event_id):
        assert raw == json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode()
        assert secret == rule.webhook_secret and event_id == "stable-id"
        ids.append(event_id)
        return 503 if len(ids) == 1 else 204

    monkeypatch.setattr(alert_webhook, "deliver", send)
    asyncio.run(alerts.dispatch_alerts())
    first = alerts.list_events("one", 10)[0]
    assert first.status == "pending" and first.attempts == 1
    asyncio.run(alerts.dispatch_alerts())
    assert len(ids) == 1
    clock += 30_000
    asyncio.run(alerts.dispatch_alerts())
    second = alerts.list_events("one", 10)[0]
    assert ids == ["stable-id", "stable-id"]
    assert second.status == "delivered" and second.attempts == 2 and not second.error
