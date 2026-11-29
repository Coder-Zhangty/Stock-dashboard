from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.routes import auth, cloud_workspace, drawings, watchlist, workspace_alerts
from app.core import database
from app.core.config import settings
from app.core.security import decode_access_token, hash_opaque_token
from app.services import auth_identity, workspace_quota
from app.api.deps import SessionUser

HEADERS = {"X-Workspace-Request": "1"}
PASSWORD = "cloud snapshot passphrase"


@pytest.fixture
def cloud_app(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_url", str(tmp_path / "cloud.db"))
    monkeypatch.setattr(settings, "upload_dir", str(tmp_path / "uploads"))
    monkeypatch.setattr(settings, "jwt_secret", "cloud-fixture-key-with-at-least-32-bytes")
    database.init_db()
    app = FastAPI()
    app.include_router(auth.router, prefix="/api")
    for module in (cloud_workspace, drawings, watchlist, workspace_alerts):
        app.include_router(module.router)
    return app


def sign_up(client, name):
    response = client.post("/api/auth/register", json={"name": name, "email": f"{name}@example.org", "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()["user"]


def _layout(version=0, name="Desk", grid="1x1", count=1):
    return {
        "workspace_name": name, "version": version, "layout_grid": grid,
        "panes": [
            {"pane_index": i, "market": "US", "symbol": "NVDA" if i == 0 else "SPY",
             "timeframe": "1D", "main_pane_ratio": .69,
             "active_indicators": [{"instance_id": "sma", "indicator_id": "sma", "params": {"length": 20}}]}
            for i in range(count)
        ],
    }


def test_refresh_rotates_hashed_secret_and_revoked_access_stops(cloud_app):
    a, b = TestClient(cloud_app), TestClient(cloud_app)
    user = sign_up(a, "anna")
    old_refresh = a.cookies[settings.refresh_cookie_name]
    token = a.cookies[settings.session_cookie_name]
    assert decode_access_token(settings, token)["sid"] == user["session_id"]
    with database.get_db() as conn:
        assert conn.execute("SELECT refresh_token_hash FROM user_sessions WHERE id=?", (user["session_id"],)).fetchone()[0] == hash_opaque_token(old_refresh)
    assert a.post("/api/auth/refresh").status_code == 403
    assert a.post("/api/auth/refresh", headers=HEADERS).is_success
    assert a.cookies[settings.refresh_cookie_name] != old_refresh
    b.cookies.set(settings.refresh_cookie_name, old_refresh, path="/api/auth")
    assert b.post("/api/auth/refresh", headers=HEADERS).status_code == 401
    assert b.post("/api/auth/login", json={"email": "anna@example.org", "password": PASSWORD}).is_success
    assert len(a.get("/api/auth/devices").json()) == 2
    assert b.delete(f"/api/auth/devices/{user['session_id']}", headers=HEADERS).status_code == 204
    assert a.get("/api/auth/me").status_code == 401
    assert a.post("/api/auth/refresh", headers=HEADERS).status_code == 401


def test_migrates_legacy_cookie_at_refresh_only(cloud_app):
    owner = TestClient(cloud_app)
    account = sign_up(owner, "legacy")
    legacy = "x" * 43
    with database.get_db() as conn:
        conn.execute("UPDATE user_sessions SET refresh_token_hash=?, rotation=0 WHERE id=?", (legacy, account["session_id"]))
    database.init_db()
    with database.get_db() as conn:
        assert conn.execute("SELECT refresh_token_hash FROM user_sessions WHERE id=?", (account["session_id"],)).fetchone()[0] == hash_opaque_token(legacy)
    migrated = TestClient(cloud_app)
    migrated.cookies.set(settings.session_cookie_name, legacy, path="/")
    assert not migrated.get("/api/auth/session").json()["authenticated"]
    assert migrated.post("/api/auth/refresh", headers=HEADERS).is_success
    assert migrated.get("/api/auth/me").json()["id"] == account["id"]
    other = TestClient(cloud_app)
    other.cookies.set(settings.session_cookie_name, legacy, path="/")
    assert other.post("/api/auth/refresh", headers=HEADERS).status_code == 401


def test_workspace_versions_isolation_rollback_and_socket(cloud_app):
    a, b, c = (TestClient(cloud_app) for _ in range(3))
    user = sign_up(a, "desktop")
    assert b.post("/api/auth/login", json={"email": "desktop@example.org", "password": PASSWORD}).is_success
    outsider = sign_up(c, "outsider")
    path = "/api/cloud-workspace"
    key = path + "/layouts/default"
    assert a.put(key, headers=HEADERS, json=_layout(grid="2x1", count=2)).status_code == 403
    assert a.put(f"{path}/users/{user['id']}/tier", headers=HEADERS, json={"tier": "PRO"}).status_code == 403
    with database.get_db() as conn:
        conn.execute("UPDATE users SET workspace_tier='PRO' WHERE id=?", (user["id"],))
    cursor = a.get(path).json()["cursor"]
    with b.websocket_connect(f"{path}/socket?after={cursor}&owner={user['id']}") as socket:
        draft = _layout(grid="2x1", count=2)
        draft["panes"][0]["active_indicators"] = [
            {"indicator_id": "talib_ema", "instance_id": id_, "params": {"timeperiod": period}}
            for id_, period in (("talib_ema", 7), ("inst_ema_slow", 55))
        ]
        result = a.put(key, headers=HEADERS, json=draft)
        assert result.is_success, result.text
        saved = result.json()
        assert (saved["tier"], saved["version"], saved["panes"][1]["main_pane_ratio"]) == ("PRO", 1, .69)
        assert [(item["instance_id"], item["params"]["timeperiod"]) for item in saved["panes"][0]["active_indicators"]] == [
            ("talib_ema", 7), ("inst_ema_slow", 55),
        ]
        change = socket.receive_json()
        assert change["kind"] == "layout" and change["resource"] == "default"
        assert b.get(key).json() == saved
        assert b.put(key, headers=HEADERS, json=_layout()).status_code == 409
        new = _layout(1, name="Revised")
        assert b.put(key, headers=HEADERS, json=new).json()["version"] == 2
        assert a.post(key + "/restore", headers=HEADERS, json={"version": 2, "target_version": 1}).json()["workspace_name"] == "Desk"
        assert [row["version"] for row in a.get(key + "/history").json()] == [3, 2, 1]
        assert c.get(key).status_code == 404
        found = []
        item = {"code": "NVDA", "name": "NVIDIA", "market": "US"}
        assert a.post("/api/watchlist", headers=HEADERS, json=item).is_success
        while not found or found[-1]["kind"] != "assets":
            found.append(socket.receive_json())
        assert b.get("/api/watchlist").json()[0]["code"] == "NVDA"
        assert c.get("/api/watchlist").json() == []
    with c.websocket_connect(f"{path}/socket?owner={outsider['id']}", headers={"Origin": "https://not-this-app.example"}) as rejected:
        assert rejected.receive()["code"] == 4401


def test_drawing_history_restores_deleted_geometry(cloud_app):
    a, b = TestClient(cloud_app), TestClient(cloud_app)
    user = sign_up(a, "draw")
    sign_up(b, "separate")
    shape = {"drawing_id": "cloud_line", "market": "US", "symbol": "NVDA", "tool_type": "horizontal_line",
             "points": [{"timestamp": 1760000000000, "price": 100}], "visible_timeframes": ["1D"]}
    endpoint = "/api/drawings"
    assert a.put(endpoint, json=shape, headers=HEADERS).status_code == 204
    assert a.delete(f"{endpoint}/cloud_line?market=US&symbol=NVDA", headers=HEADERS).status_code == 204
    objects = "/api/cloud-workspace/objects/drawings"
    assert b.get(objects + "/history").json() == []
    history = a.get(objects + "/history").json()
    assert [(x["version"], x["deleted"]) for x in history] == [(2, True), (1, False)]
    assert a.post(objects + "/restore?resource=US:NVDA:cloud_line", headers=HEADERS,
                  json={"version": 2, "target_version": 1}).status_code == 204
    assert a.get(endpoint + "?market=US&symbol=NVDA").json()[0]["visible_timeframes"] == ["1D"]
    assert b.get(endpoint + "?market=US&symbol=NVDA").json() == []
    owner = SessionUser(user["id"], user["name"], user["email"], "user")
    for _ in range(3):
        workspace_quota.use_deep_agent(owner)
    with pytest.raises(HTTPException, match="Daily deep-agent limit"):
        workspace_quota.use_deep_agent(owner)
    lease = workspace_quota.acquire_scan(owner.id, "FREE")
    with pytest.raises(HTTPException, match="Concurrent scan limit"):
        workspace_quota.acquire_scan(owner.id, "FREE")
    workspace_quota.release_scan(lease)
    workspace_quota.release_scan(workspace_quota.acquire_scan(owner.id, "FREE"))


def test_active_alert_reenable_checks_tier_and_disabled_alert_releases_slot(cloud_app):
    a = TestClient(cloud_app)
    sign_up(a, "alert-owner")
    endpoint = "/api/workspace-alerts"
    rule = {"market": "US", "symbol": "NVDA", "timeframe": "1D", "name": "Cross",
            "condition": {"kind": "price", "operator": "cross_up", "level": 104}}
    alerts = [a.post(endpoint, headers=HEADERS, json=rule) for _ in range(5)]
    assert all(response.status_code == 201 for response in alerts), [response.text for response in alerts]
    assert a.post(endpoint, headers=HEADERS, json=rule).status_code == 429
    first = f"{endpoint}/{alerts[0].json()['id']}"
    assert a.patch(first, headers=HEADERS, json={"enabled": False}).is_success
    assert a.post(endpoint, headers=HEADERS, json=rule).status_code == 201
    assert a.patch(first, headers=HEADERS, json={"enabled": True}).status_code == 429


def test_otp_is_delivered_once_and_consumed(cloud_app, monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.org")
    monkeypatch.setattr(settings, "auth_email_from", "signin@example.org")
    messages = []

    async def deliver(channel, target, code):
        messages.append((channel, target, code))

    monkeypatch.setattr(auth_identity, "_deliver", deliver)
    a = TestClient(cloud_app)
    payload = {"channel": "email", "target": "verified@example.org"}
    assert a.post("/api/auth/code/send", json=payload, headers=HEADERS).status_code == 204
    assert a.post("/api/auth/code/send", json=payload, headers=HEADERS).status_code == 429
    assert len(messages) == 1
    verify = payload | {"code": messages[0][2]}
    assert a.post("/api/auth/code/verify", json=verify, headers=HEADERS).json()["user"]["email"] == payload["target"]
    assert a.post("/api/auth/code/verify", json=verify, headers=HEADERS).status_code == 401


@pytest.mark.parametrize("provider", ["github", "google", "wechat"])
def test_oauth_contract_binds_provider_and_browser(cloud_app, monkeypatch, provider):
    monkeypatch.setattr(settings, "auth_public_url", "https://testserver")
    monkeypatch.setattr(settings, f"oauth_{provider}_id", "test-client-id")
    monkeypatch.setattr(settings, f"oauth_{provider}_secret", "test-client-secret")

    async def complete(chosen, code, verifier):
        assert chosen == provider and code == "fixture-code" and len(verifier) >= 43
        return uuid4().hex, "OAuth user", f"{provider}@example.org" if provider != "wechat" else None

    monkeypatch.setattr(auth_identity, "_oauth_profile", complete)
    a, other = (TestClient(cloud_app, base_url="https://testserver") for _ in range(2))
    response = a.post(f"/api/auth/oauth/{provider}", headers=HEADERS)
    assert response.is_success
    state = a.cookies["trade_oauth_state"]
    url = f"/api/auth/oauth/{provider}/callback"
    params = {"code": "fixture-code", "state": state}
    assert "auth_error" in other.get(url, params=params, follow_redirects=False).headers["Location"]
    assert a.get(url, params=params, follow_redirects=False).headers["Location"] == "/"
    assert a.get("/api/auth/me").is_success
    assert "auth_error" in a.get(url, params=params, follow_redirects=False).headers["Location"]
