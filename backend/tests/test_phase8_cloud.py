import base64
import hmac
import json
from hashlib import sha256
from secrets import token_urlsafe
from time import time
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.api.routes import auth, canvas_agent, cloud_workspace, drawings, trading, watchlist, workspace_alerts
from app.core import database
from app.core.config import settings
from app.core.security import decode_access_token, hash_opaque_token
from app.core.secrets import SecretsManager, _derive_fernet_key
from app.services import auth_hardening, auth_identity, auth_totp, terminal_connections, workspace_quota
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
    for module in (canvas_agent, cloud_workspace, drawings, trading, watchlist, workspace_alerts):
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
    assert b.post("/api/auth/login", json={"email": "anna@example.org", "password": PASSWORD}).is_success
    assert len(a.get("/api/auth/devices").json()) == 2
    assert b.delete(f"/api/auth/devices/{user['session_id']}", headers=HEADERS).status_code == 204
    assert a.get("/api/auth/me").status_code == 401
    assert a.post("/api/auth/refresh", headers=HEADERS).status_code == 401


def test_settings_password_totp_and_device_sessions(cloud_app, monkeypatch):
    first, second, login = (TestClient(cloud_app) for _ in range(3))
    user = sign_up(first, "settings-2fa")
    password = {"email": user["email"], "password": PASSWORD}
    assert second.post("/api/auth/login", json=password).is_success
    overview = first.get("/api/auth/security-settings").json()
    assert overview["password_changed_at"] and not overview["totp_enabled"]
    assert overview["usage"] == {"alerts": [0, 5], "analysis": [0, 3], "layouts": [0, 30]}
    setup = first.post("/api/auth/totp/setup", headers=HEADERS, json={"password": PASSWORD}).json()
    time_mock = int(time())
    monkeypatch.setattr(auth_totp, "time", lambda: time_mock)

    def code():
        key = base64.b32decode(setup["secret"])
        digest = hmac.digest(key, (time_mock // 30).to_bytes(8, "big"), "sha1")
        offset = digest[-1] & 15
        return f"{(int.from_bytes(digest[offset:offset + 4], 'big') & 0x7fffffff) % 1_000_000:06}"

    assert first.put("/api/auth/totp", headers=HEADERS, json={"code": code()}).status_code == 204
    assert second.get("/api/auth/me").status_code == 401
    pending = login.post("/api/auth/login", json=password)
    assert pending.json()["totp_required"] and pending.json()["user"] is None
    assert login.get("/api/auth/me").status_code == 401
    assert login.post("/api/auth/totp/login", headers=HEADERS, json={"code": code()}).status_code == 422
    time_mock += 30
    assert login.post("/api/auth/totp/login", headers=HEADERS, json={"code": code()}).is_success
    assert login.get("/api/auth/me").json()["id"] == user["id"]
    assert login.post("/api/auth/totp/login", headers=HEADERS, json={"code": code()}).status_code == 422
    update = {"current_password": PASSWORD, "new_password": "a second cloud passphrase"}
    assert first.put("/api/auth/password", headers=HEADERS, json=update).status_code == 422
    time_mock += 30
    assert first.put("/api/auth/password", headers=HEADERS, json=update | {"totp": code()}).status_code == 204
    assert login.get("/api/auth/me").status_code == 401
    assert login.post("/api/auth/login", json=password).status_code == 401
    with database.get_db() as conn:
        encrypted = conn.execute("SELECT secret_enc FROM auth_totp WHERE user_id=?", (user["id"],)).fetchone()[0]
    assert setup["secret"] not in encrypted


def test_connection_secrets_are_write_only_and_owner_scoped(cloud_app):
    first, second = TestClient(cloud_app), TestClient(cloud_app)
    user = sign_up(first, "settings-connections")
    sign_up(second, "settings-other")
    path = "/api/trading/connections"
    fixture = {"finnhub_token": "unit_test_market_token", "webhook_url": "https://hooks.example.org/secret-path"}
    saved = first.put(path, headers=HEADERS, json=fixture)
    assert saved.json() == {"finnhub_configured": True, "webhook_host": "hooks.example.org"}
    assert second.get(path).json() == {"finnhub_configured": False, "webhook_host": None}
    with database.get_db() as conn:
        stored = conn.execute("SELECT finnhub_enc,webhook_enc FROM terminal_connections WHERE user_id=?", (user["id"],)).fetchone()
    assert all(value not in encrypted for value, encrypted in zip(fixture.values(), stored))
    assert first.put(path, headers=HEADERS, json={"webhook_url": "http://hooks.example.org/"}).status_code == 422
    assert first.put(path, headers=HEADERS, json={"finnhub_token": None}).json() == {
        "finnhub_configured": False, "webhook_host": "hooks.example.org",
    }
    model_path = "/api/canvas-agent/model-settings"
    config = {"provider": "openai", "model": "gpt-4o-mini", "api_key": "unit_test_ai_key"}
    result = first.put(model_path, headers=HEADERS, json=config)
    assert result.json()["configured"] == {"provider": "openai", "model": "gpt-4o-mini"}
    assert config["api_key"] not in result.text
    assert second.get(model_path, headers=HEADERS).json()["configured"] is None
    runtime = terminal_connections.model_runtime(user["id"])
    assert runtime.base_url == "https://api.openai.com/v1" and runtime.api_key == config["api_key"]
    assert first.put(model_path, headers=HEADERS, json=config | {"model": "unsupported"}).status_code == 422
    assert first.put(model_path, headers=HEADERS, json={"provider": None, "model": None, "api_key": None}).json()["configured"] is None


def test_spent_refresh_revokes_only_its_own_device_and_socket(cloud_app):
    a, b, replay = (TestClient(cloud_app) for _ in range(3))
    user = sign_up(a, "rotation")
    old_refresh = a.cookies[settings.refresh_cookie_name]
    assert a.post("/api/auth/refresh", headers=HEADERS).is_success
    assert b.post("/api/auth/login", json={"email": "rotation@example.org", "password": PASSWORD}).is_success
    with a.websocket_connect(f"/api/cloud-workspace/socket?owner={user['id']}") as socket:
        replay.cookies.set(settings.refresh_cookie_name, old_refresh, path="/api/auth")
        assert replay.post("/api/auth/refresh", headers=HEADERS).status_code == 401
        assert socket.receive()["code"] == 4401
    assert a.get("/api/auth/me").status_code == 401
    assert b.get("/api/auth/me").is_success


def test_envelope_encryption_rejects_tampering_and_reads_legacy_values():
    manager = SecretsManager(settings)
    plaintext = "https://example.org/webhook/fixture"
    encrypted = manager.encrypt(plaintext)
    assert encrypted.startswith("v2:") and manager.encrypt(plaintext) != encrypted
    assert manager.decrypt(encrypted) == plaintext
    changed = bytearray(base64.urlsafe_b64decode(encrypted[3:]))
    changed[-1] ^= 1
    with pytest.raises(ValueError):
        manager.decrypt("v2:" + base64.urlsafe_b64encode(changed).decode())
    old_cipher = Fernet(_derive_fernet_key(settings.config_encryption_secret or settings.jwt_secret))
    assert manager.decrypt(old_cipher.encrypt(plaintext.encode()).decode()) == plaintext


def test_web_memory_and_desktop_pkce_have_separate_credentials(cloud_app, monkeypatch):
    monkeypatch.setattr(settings, "auth_public_url", "https://testserver")
    monkeypatch.setattr(settings, "auth_web_memory_enabled", True)
    monkeypatch.setattr(settings, "auth_desktop_pkce_enabled", True)
    monkeypatch.setattr(settings, "session_cookie_secure", True)
    web, desktop = (TestClient(cloud_app, base_url="https://testserver") for _ in range(2))
    origin = HEADERS | {"Origin": "https://testserver"}
    register = web.post("/api/auth/register", json={"name": "PKCE", "email": "pkce@example.org", "password": PASSWORD})
    web_access = origin | {"X-Trade-Access-Token": register.json()["access_token"]}
    assert settings.session_cookie_name not in web.cookies
    assert settings.refresh_cookie_name in web.cookies
    assert web.get("/api/auth/me").status_code == 401
    assert web.get("/api/auth/me", headers=web_access).is_success

    verifier, state = token_urlsafe(32), token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    start = desktop.post("/api/auth/desktop/start", json={
        "challenge": challenge, "state": state, "port": 55555,
        "device": {"platform": "DESKTOP", "installation_id": "fake-installation-abc", "device_name": "Test Windows"},
    }, headers=origin)
    request = {"request_id": start.json()["url"].split("=")[-1]}
    assert desktop.post("/api/auth/desktop/approve", headers=origin, json=request).status_code == 401
    approved = web.post("/api/auth/desktop/approve", headers=web_access, json=request).json()["callback"]
    assert approved.startswith("http://127.0.0.1:55555/callback?code=")
    assert approved.endswith(f"&state={state}")
    code = approved.split("code=")[1].split("&")[0]
    args = {"port": 55555, "code": code, "verifier": verifier}
    assert desktop.post("/api/auth/desktop/token", headers=origin, json=args | {"verifier": token_urlsafe(32)}).status_code == 400
    token = desktop.post("/api/auth/desktop/token", headers=origin, json=args)
    assert token.is_success and desktop.post("/api/auth/desktop/token", headers=origin, json=args).status_code == 400
    session = token.json()["user"]
    assert session["session_id"] != register.json()["user"]["session_id"]
    assert desktop.get("/api/auth/me", headers={"X-Trade-Access-Token": token.json()["tokens"]["access_token"]}).json()["id"] == session["id"]
    with web.websocket_connect("/api/cloud-workspace/socket?delta=true", headers=origin) as socket:
        socket.send_bytes(json.dumps({"type": "AUTH", "token": register.json()["access_token"]}).encode())
        assert socket.receive_json()["type"] == "SYNC_DELTA_AVAILABLE"
    assert web.delete(f"/api/auth/devices/{session['session_id']}", headers=web_access).status_code == 204
    assert web.get("/api/auth/me", headers=web_access).is_success


def test_hardened_register_checks_proof_and_mail_before_issuing_session(cloud_app, monkeypatch):
    for key, value in {"auth_hardening_enabled": True, "turnstile_secret_key": "fixture-secret",
                       "turnstile_site_key": "fixture-public-key", "auth_redis_url": "redis://fixture",
                       "auth_public_url": "https://testserver", "smtp_host": "smtp.testserver",
                       "auth_email_from": "test@example.org"}.items():
        monkeypatch.setattr(settings, key, value)
    checks, sent, keys = [], [], {}

    class FixtureRedis:
        async def set(self, key, value, *, ex, nx=False):
            if nx and key in keys:
                return False
            keys[key] = value.encode()
            return True

        async def get(self, key):
            return keys.get(key)

        async def eval(self, script, numkeys, *args):
            assert numkeys == 3 and all("alice@example.org" not in key for key in args[:numkeys])
            return 1

    async def verify_human(request, token, action):
        assert token == f"valid-{action}"
        checks.append(action)

    async def deliver(channel, target, code):
        sent.append(code)

    async def reject_leaked(password):
        assert password == PASSWORD

    monkeypatch.setattr(auth_hardening, "redis_client", lambda _: FixtureRedis())
    monkeypatch.setattr(auth_hardening, "verify_human", verify_human)
    monkeypatch.setattr(auth_hardening, "reject_leaked_password", reject_leaked)
    monkeypatch.setattr(auth_identity, "_deliver", deliver)
    client = TestClient(cloud_app, base_url="https://testserver")
    proof = client.post("/api/auth/request-proof", headers=HEADERS).json()

    def signed(path, payload):
        body = json.dumps(payload)
        stamp, nonce = str(int(time())), uuid4().hex
        message = "\n".join(("POST", path, stamp, nonce, sha256(body.encode()).hexdigest()))
        signature = hmac.new(bytes.fromhex(proof["key"]), message.encode(), sha256).hexdigest()
        return dict(content=body, headers=HEADERS | {"Content-Type": "application/json",
                    "X-Auth-Proof": proof["id"], "X-Timestamp": stamp, "X-Nonce": nonce, "X-Signature": signature})

    address = "alice@example.org"
    send = "/api/auth/code/send"
    register = "/api/auth/register"
    args = {"name": "Alice", "email": address, "password": PASSWORD, "captcha_token": "valid-register"}
    assert client.post(register, json=args).status_code == 403
    assert client.post(register, **signed(register, args)).status_code == 422
    assert not client.get("/api/auth/session").json()["authenticated"]
    signed_send = signed(send, {"channel": "email", "target": address, "purpose": "register",
                                "captcha_token": "valid-send-code"})
    assert client.post(send, **signed_send).status_code == 204
    assert client.post(send, **signed_send).status_code == 409
    assert len(sent) == 1
    assert client.post(register, **signed(register, args | {"code": sent[0]})).is_success
    assert client.post(register, **signed(register, args | {"code": sent[0]})).status_code == 422
    assert checks == ["register", "send-code", "register", "register"]
    with database.get_db() as conn:
        assert auth_identity.account_by_email(conn, address)["email_verified_at"]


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
