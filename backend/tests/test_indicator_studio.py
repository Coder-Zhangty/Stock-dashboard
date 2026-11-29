import asyncio
from datetime import datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps import SessionUser, get_current_user
from app.api.routes.indicator_studio import router
from app.core import database
from app.schemas.indicator_studio import BacktestRequest
from app.schemas.market_series import OHLCVBar, StandardOHLCV
from app.services import indicator_studio as studio
from app.services.indicator_backtest import simulate
from app.services.indicator_process import POOLS, SandboxTimeout, indicator_workers, run_indicator
from app.services.indicator_sandbox import SandboxError, evaluate, validate_program
from app.services.provider_catalog_service import ProviderCatalogService


def ms(stamp):
    return int(datetime.fromisoformat(stamp).timestamp() * 1000)


def history(stamps, opens, closes, timeframe="15m"):
    return StandardOHLCV(
        symbol="NVDA", market="US", timeframe=timeframe, adjustment="unadjusted", source="fixture", volume_unit="shares",
        bars=[OHLCVBar(timestamp=stamp, open=opening, close=close, high=max(opening, close) + 1,
                       low=min(opening, close) - 1, volume=100 + index)
              for index, (stamp, opening, close) in enumerate(zip(stamps, opens, closes, strict=True))],
    )


@pytest.mark.parametrize("source", [
    "import pandas\ndef calculate(bars, params):\n    return {'line': bars['close']}",
    "import ta\ndef calculate(bars, params):\n    return {'line': bars['close']}",
    "def calculate(bars, params):\n    return {'line': bars['close'][1:]}",
    "def calculate(bars, params):\n    return {'line': np.mean(bars['close'])}",
    "def calculate(bars, params):\n    return {'line': [x for x in bars['close']]}",
    "def calculate(bars, params):\n    return {'line': bars['close'], 'other': 1}",
])
def test_static_validation_enforces_supported_language(source):
    with pytest.raises(SandboxError):
        validate_program(source, set(), {"line"})


def test_sandbox_is_causal_and_validates_signal_types():
    code = """
def calculate(bars, params):
    close = params["source"]
    prev = ta.lag(close, 1)
    up = close > prev
    upper, basis, lower = ta.bollinger_bands(close, 2, 2)
    return {"up": up, "line": ta.where(up, close, prev), "band": (upper, lower)}
"""
    outputs = {"up": "marker", "line": "line", "band": "band"}
    keys = ("open", "high", "low", "close", "volume")
    params = {"source": "close"}
    short = evaluate(code, dict.fromkeys(keys, [3, 6, 2, 5]), params, outputs, None)
    long = evaluate(code, dict.fromkeys(keys, [3, 6, 2, 5, 2000]), params, outputs, None)
    assert short["up"] == long["up"][:4] == [None, 1, 0, 1]
    assert short["line"] == long["line"][:4] == [None, 6, 6, 5]
    assert short["band"] == [side[:4] for side in long["band"]]
    with pytest.raises(SandboxError, match="Signals must contain"):
        evaluate(code.replace('"up": up', '"up": close'), dict.fromkeys(keys, [3, 6]), params, outputs, None)
    with pytest.raises(SandboxError, match="scalar integers"):
        evaluate(code.replace("ta.lag(close, 1)", "ta.lag(close, -1)"), dict.fromkeys(keys, [3, 6]), params, outputs, None)


def test_worker_kills_timeout_and_releases_slot():
    async def work():
        code = 'def calculate(bars, params):\n    return {"line": bars["close"]}'
        rows = dict.fromkeys(("open", "high", "low", "close", "volume"), [1, 2, 3])
        async with indicator_workers():
            pool = POOLS[asyncio.get_running_loop()]
            with pytest.raises(SandboxTimeout, match="execution timed out"):
                await run_indicator(code, rows, {}, {"line": "line"}, None, timeout=0.001)
            assert not pool.idle
            assert await run_indicator(code, rows, {}, {"line": "line"}, None) == {"line": [1, 2, 3]}
            pid = pool.idle[0].process.pid
            assert await run_indicator(code, rows, {}, {"line": "line"}, None) == {"line": [1, 2, 3]}
            assert pool.idle[0].process.pid == pid

    asyncio.run(work())


def test_trusted_worker_installs_os_memory_ceiling():
    import subprocess
    import sys

    result = subprocess.run([sys.executable, "-c", """
from app.services.indicator_limits import MEMORY_LIMIT, restrict_worker
restrict_worker()
try:
    bytearray(MEMORY_LIMIT + 4096)
except MemoryError:
    print('limited')
"""], capture_output=True, text=True, timeout=5, check=True)
    assert result.stdout.strip() == "limited"


def test_environment_provider_is_not_aliased_to_a_different_vendor(tmp_path, monkeypatch):
    for key, value in {
        "database_url": str(tmp_path / "providers.db"),
        "upload_dir": str(tmp_path / "uploads"),
        "mock_mode": False,
        "ai_provider": "deepseek",
        "ai_model": "deepseek-v4-pro",
        "ai_base_url": "https://api.deepseek.com/v1",
        "ai_api_key": "studio-test-key",
    }.items():
        monkeypatch.setattr(database.settings, key, value)
    database.init_db()
    catalog = ProviderCatalogService(database.settings)
    assert catalog.resolve_model(None) == ("deepseek", "deepseek-v4-pro")
    assert catalog.get_provider_runtime("deepseek").has_api_key
    qwen = catalog.get_provider_runtime("aliyun-bailian")
    assert not qwen.has_api_key
    assert qwen.base_url.startswith("https://dashscope.aliyuncs.com/")


def test_backtest_does_not_fill_at_signal_bar_close_and_accounts_for_costs():
    request = BacktestRequest(indicator_id="test", symbol="NVDA", market="US", timeframe="15m",
                              initial_cash=1_000, fee_bps=100, slippage_bps=100)
    series = history([0, 1, 2, 3, 4, 5], [5, 10, 20, 30, 25, 10], [5, 15, 25, 20, 15, 12])
    spans = [(100, 110), (110, 120), (120, 130), (129, 140), (140, 150), (150, 160)]
    report = simulate(request, series, spans, {"entry": [1, 0, 0, 1, 1, 1], "exit": [0, 1, 0, 1, 0, 0]})
    assert [(fill.side, fill.timestamp, fill.executed_at) for fill in report.fills] == [
        ("buy", 1, 110), ("sell", 2, 120), ("buy", 5, 150),
    ]
    assert report.fills[0].price == pytest.approx(10.1)
    quantity = 1_000 / (10.1 * 1.01)
    assert report.fills[0].quantity == pytest.approx(quantity)
    assert report.points[2].equity == pytest.approx(quantity * 19.8 * 0.99)
    assert report.win_rate == 1 and report.closed_trades == 1
    assert report.has_open_position and report.total_return > 0


def test_studio_install_calculate_and_backtest_with_account_isolation(tmp_path, monkeypatch):
    monkeypatch.setattr(database.settings, "database_url", str(tmp_path / "studio.db"))
    monkeypatch.setattr(database.settings, "upload_dir", str(tmp_path / "uploads"))
    database.init_db()
    with database.get_db() as connection:
        connection.executemany(
            "INSERT INTO users (id,name,email,password_hash,role,created_at) VALUES (?,?,?,?,?,?)",
            [(name, name, f"{name}@example.org", "test", "user", "2026-11-01") for name in ("one", "two")],
        )
    start = ms("2020-03-09T13:30:00+00:00")  # First Monday after US daylight saving starts.
    stamps = [start + 900_000 * i for i in range(4)] + [ms("2190-03-12T13:30:00+00:00")]
    bars = history(stamps, [10, 12, 16, 14, 100], [11, 15, 13, 18, 105])
    calls = []

    async def load(*args, fresh=False):
        calls.append(fresh)
        return bars

    async def compile_model(user, request, prior, repair=None):
        assert user.id == "one" and request.prompt == "Create a two-bar trend strategy."
        assert prior is None
        draft = studio.GeneratedDraft(
            name="Trend", name_en="Trend", description="Up or down versus prior close.", overlay=True, has_strategy=True,
            inputs=[], plots=[{"id": "entry_marker", "title": "Buy", "type": "marker", "pane": "main", "color": "#336655"}],
            code="""def calculate(bars, params):
    close = bars["close"]
    last = ta.lag(close, 1)
    return {"entry_marker": close > last, "entry": close > last, "exit": close < last}
""",
        )
        if repair is None:
            return draft.model_copy(update={"code": draft.code.replace("ta.lag", "ta.shift")}), "fixture-model"
        assert "Unsupported function ta.shift" in repair[1]
        return draft, "fixture-model"

    monkeypatch.setattr(studio, "load_series", load)
    monkeypatch.setattr(studio, "_compile", compile_model)
    app = FastAPI()
    app.include_router(router)
    from app.api.routes.cloud_workspace import router as cloud_router

    app.include_router(cloud_router)
    client = TestClient(app)
    base = "/api/indicator-studio"
    context = {"symbol": "NVDA", "market": "US", "timeframe": "15m"}
    headers = {"X-Workspace-Request": "1"}
    assert client.get(base).status_code == 401
    user = "one"
    app.dependency_overrides[get_current_user] = lambda: SessionUser(user, user, "", "user")
    assert client.post(f"{base}/example", json=context).status_code == 403
    response = client.post(f"{base}/generate", headers=headers, json=context | {"prompt": "Create a two-bar trend strategy."})
    assert response.status_code == 201, response.text
    key = response.json()["manifest"]["indicator_id"]
    assert client.get(base).json()[0]["provider_model"] == "fixture-model"
    assert "code" not in client.get(base).json()[0]
    payload = context | {"indicator_id": key}
    result = client.post(f"{base}/calculate", headers=headers, json=payload).json()
    assert result["plots"][0]["data"] == [None, True, False, True, True]
    report = client.post(f"{base}/backtest", headers=headers, json=payload | {"fee_bps": 0, "slippage_bps": 0})
    assert report.status_code == 200, report.text
    report = report.json()
    assert [point["timestamp"] for point in report["points"]] == stamps[:4]
    assert [(fill["side"], fill["executed_at"], fill["price"]) for fill in report["fills"]] == [
        ("buy", stamps[2], 16), ("sell", stamps[3], 14),
    ]
    assert calls == [False, False, True]
    user = "two"
    assert client.get(base).json() == []
    assert client.get(f"{base}/{key}").status_code == 404
    assert client.delete(f"{base}/{key}", headers=headers).status_code == 404
    assert client.post(f"{base}/calculate", headers=headers, json=payload).status_code == 404
    user = "one"
    assert client.delete(f"{base}/{key}", headers=headers).status_code == 204
    assert client.get(base).json() == []
    history_path = "/api/cloud-workspace/objects/scripts"
    revisions = client.get(history_path + "/history").json()
    assert [(row["version"], row["deleted"]) for row in revisions] == [(2, True), (1, False)]
    assert client.post(history_path + "/restore", params={"resource": key}, headers=headers,
                       json={"version": 2, "target_version": 1}).status_code == 204
    assert client.get(f"{base}/{key}").json()["code"] == response.json()["code"]
