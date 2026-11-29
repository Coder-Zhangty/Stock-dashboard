import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import SessionUser, get_current_user
from app.api.routes import canvas_agent as route, drawings
from app.core import database
from app.schemas.canvas_agent import CanvasAgentRequest
from app.services import canvas_agent as agent, indicator_studio as studio

HEADERS = {"X-Workspace-Request": "1"}
API = "/api/canvas-agent"
DAY = 86_400_000
FIRST = int(datetime(2025, 1, 2, tzinfo=timezone.utc).timestamp() * 1000)


def snapshot():
    bars = [{"timestamp": FIRST + index * DAY, "open": 100, "high": 102 + index / 20,
             "low": 99, "close": 101 + index / 20, "volume": 100 + index} for index in range(85)]
    return {"pane": 1, "symbol": "NVDA", "market": "US", "timeframe": "1D", "source": "fixture",
            "adjustment": "unadjusted", "volume_unit": "shares", "visible": [bars[4]["timestamp"], bars[-1]["timestamp"]],
            "bars": bars, "indicators": [], "drawings": []}


def tool(id_, name, arguments):
    return {"id": id_, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database.settings, "database_url", str(tmp_path / "canvas.db"))
    monkeypatch.setattr(database.settings, "upload_dir", str(tmp_path / "uploads"))
    database.init_db()
    with database.get_db() as conn:
        conn.executemany("INSERT INTO users(id,name,email,password_hash,role,created_at) VALUES(?,?,?,?,?,?)",
                         [(key, key, f"{key}@example.org", "fixture", "user", "2025-01-01") for key in ("owner", "other")])
    app = FastAPI()
    app.include_router(route.router)
    app.include_router(drawings.router)
    return TestClient(app), app


def authenticated(app, user="owner"):
    app.dependency_overrides[get_current_user] = lambda: SessionUser(user, user, "", "user", tier="PRO")


def test_analyze_tools_stage_all_changes_then_commit_undo_and_redo(client, monkeypatch):
    http, app = client
    chart = snapshot()
    latest = chart["bars"][-1]["timestamp"]
    prompt = {"chart": chart, "prompt": "Add EMA(20), draw a resistance line, and compile the specified trend.",
              "locale": "en-US"}
    assert http.post(f"{API}/analyze", headers=HEADERS, json=prompt).status_code == 401
    authenticated(app)
    assert http.post(f"{API}/analyze", json=prompt).status_code == 403
    monkeypatch.setattr(agent, "_model", lambda *_: ("provider", "fixture", "fixture", SimpleNamespace(base_url="fixture", api_key="fixture")))

    async def compile_draft(user, request, prior, repair=None):
        assert user.id == "owner" and "EMA trend" in request.prompt
        return studio.EXAMPLE, "fixture"

    rounds = []

    async def model(runtime, body):
        rounds.append(body.get("tool_choice"))
        initial = json.loads(body["messages"][1]["content"])["chart"]
        assert initial["pane"] == 1 and len(initial["bars"]) == 85
        if len(rounds) == 1:
            return {"tool_calls": [tool("scan", "lookup_indicators", {"query": "EMA"})]}
        if len(rounds) == 2:
            assert any(match["id"] == "talib_ema" for match in json.loads(body["messages"][-1]["content"]))
            return {"tool_calls": [
                tool("add", "toggle_indicator", {"action": "add", "indicator_id": "talib_ema", "params": {"timeperiod": 20}}),
                tool("drawing", "draw_chart_shapes", {"shapes": [
                    {"tool_type": "horizontal_line", "points": [{"timestamp": latest, "price": 105}], "label": "Resistance"},
                    {"tool_type": "signal_marker", "points": [{"timestamp": latest, "price": 101}], "label": "Marker"},
                ]}),
                tool("script", "compile_and_apply_custom_indicator", {"natural_language_spec": "Use the EMA trend rule."}),
            ]}
        assert body["tool_choice"] == "none"
        assert json.loads(body["messages"][-1]["content"]) == {"status": "staged", "executed": False}
        receipt = json.loads(body["messages"][-3]["content"])
        assert receipt["actions"][0]["instance_id"].startswith("inst_")
        return {"content": "EMA(20) with a resistance line at 105 and a compiled trend study."}

    monkeypatch.setattr(studio, "_compile", compile_draft)
    monkeypatch.setattr(agent, "completion", model)
    response = http.post(f"{API}/analyze", json=prompt, headers=HEADERS)
    assert response.is_success, response.text
    result = response.json()
    assert result["undoable"] and result["analysis_markdown"].startswith("EMA(20)")
    assert [action["action_type"] for action in result["canvas_actions"]] == ["ADD_INDICATOR", "DRAW_SHAPE", "DRAW_SHAPE", "ADD_INDICATOR"]
    assert result["evidence"]["last_confirmed_close"] and result["evidence"]["data_cutoff"] == latest
    assert studio.list_saved("owner") == []
    drawing_url = "/api/drawings?market=US&symbol=NVDA"
    assert http.get(drawing_url).json() == []
    path = f"{API}/transactions/{result['transaction_id']}"
    authenticated(app, "other")
    assert http.put(path, headers=HEADERS, json={"active": True}).status_code == 404
    authenticated(app)
    assert http.put(path, headers=HEADERS, json={"active": True}).status_code == 204
    assert http.put(path, headers=HEADERS, json={"active": True}).status_code == 204
    assert [item["label"] for item in http.get(drawing_url).json()] == ["Resistance", "Marker"]
    assert len(studio.list_saved("owner")) == 1
    assert http.put(path, headers=HEADERS, json={"active": False}).status_code == 204
    assert http.get(drawing_url).json() == []
    assert http.put(path, headers=HEADERS, json={"active": True}).status_code == 204
    items = http.get(drawing_url).json()
    items[-1]["label"] = "Edited separately"
    assert http.put("/api/drawings", headers=HEADERS, json=items[-1]).status_code == 204
    assert http.put(path, headers=HEADERS, json={"active": False}).status_code == 409
    assert len(http.get(drawing_url).json()) == 2  # The first delete was rolled back with the conflict.


def test_diagnose_without_model_is_read_only_and_checks_snapshot_alignment(client, monkeypatch):
    http, app = client
    authenticated(app)
    monkeypatch.setattr(agent, "_model", lambda *_: ("mock", "mock", "mock", None))
    context = snapshot()
    body = {"chart": context, "prompt": "Diagnose current levels", "diagnose_only": True, "locale": "en-US"}
    response = http.post(f"{API}/analyze", headers=HEADERS, json=body)
    assert response.is_success, response.text
    result = response.json()
    assert result["offline"] and not result["undoable"] and not result["canvas_actions"]
    assert "105.2" in result["analysis_markdown"]
    context["indicators"] = [{"instance_id": "rsi", "indicator_id": "rsi", "status": "ready", "timestamps": [1]}]
    assert http.post(f"{API}/analyze", headers=HEADERS, json=body).status_code == 422


@pytest.mark.asyncio
async def test_exact_instance_is_required_and_view_switch_validates_timeframe():
    chart = snapshot()
    chart["indicators"] = [{"instance_id": id_, "indicator_id": "talib_ema", "status": "pending",
                            "params": {"timeperiod": period}} for id_, period in [("fast", 7), ("slow", 55)]]
    request = CanvasAgentRequest(chart=chart, prompt="Retune slow line")
    history, _ = agent.evidence(request)
    user = SessionUser("owner", "owner", "", "user")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(studio, "list_saved", lambda _: [])
        with pytest.raises(ValueError, match="instance ID"):
            await agent.plan(user, request, history, [("toggle_indicator", agent.schema.ToggleIndicator(action="remove", indicator_id="talib_ema"))])
        actions, _ = await agent.plan(user, request, history, [
            ("update_indicator_params", agent.schema.UpdateIndicator(instance_id="slow", new_params={"timeperiod": 50}, colors={"real": "#335577"})),
            ("toggle_indicator", agent.schema.ToggleIndicator(action="remove", indicator_id="talib_ema", instance_id="fast")),
        ])
        assert actions[0].instance_id == "slow" and actions[0].params["timeperiod"] == 50
        assert actions[1].instance_id == "fast"
        with pytest.raises(ValueError, match="timeframe"):
            await agent.plan(user, request, history, [("switch_chart_view", agent.schema.CanvasView(symbol="BTC-USD", market="CRYPTO", timeframe="1M"))])


def test_canvas_wick_anchors_use_only_three_bars_on_either_side():
    chart = CanvasAgentRequest(chart=snapshot(), prompt="Draw support").chart
    bars = chart.bars
    point = agent.schema.ShapePoint(timestamp=bars[4].timestamp, price=100, snap="high")
    actual = agent.resolve_anchor(point, bars, [])
    expected = max(bars[1:8], key=lambda bar: (bar.high, -abs(bar.timestamp - point.timestamp)))
    assert actual == {"timestamp": expected.timestamp, "price": expected.high}
    with pytest.raises(ValueError, match="outside"):
        agent.resolve_anchor(point.model_copy(update={"timestamp": bars[-1].timestamp + 1}), bars, [])


def test_agent_omits_swings_confirmed_only_by_the_open_bar(client, monkeypatch):
    http, app = client
    authenticated(app)
    context = snapshot()
    bars = context["bars"]
    context["semantic"] = {"swings": [
        {"timestamp": bars[-11]["timestamp"], "price": bars[-11]["high"], "kind": "high",
         "confirmed_at": bars[-8]["timestamp"]},
        {"timestamp": bars[-5]["timestamp"], "price": bars[-5]["low"], "kind": "low",
         "confirmed_at": bars[-1]["timestamp"]},
    ], "indicators": []}
    original = agent.evidence

    def facts(request):
        history, evidence = original(request)
        return history, evidence.model_copy(update={"latest_is_confirmed": False, "last_confirmed_open": bars[-2]["timestamp"]})

    async def completion(_, body):
        chart = json.loads(body["messages"][1]["content"])["chart"]
        assert len(chart["bars"]) == 8
        assert [turn["timestamp"] for turn in chart["semantic"]["swings"]] == [bars[-11]["timestamp"]]
        return {"content": "Only the confirmed swing is available."}

    monkeypatch.setattr(agent, "evidence", facts)
    monkeypatch.setattr(agent, "_model", lambda *_: (
        "provider", "fixture", "fixture", SimpleNamespace(base_url="fixture", api_key="fixture")))
    monkeypatch.setattr(agent, "completion", completion)
    reply = http.post(f"{API}/analyze", headers=HEADERS, json={"chart": context, "prompt": "Identify confirmed swings", "diagnose_only": True})
    assert reply.is_success, reply.text
