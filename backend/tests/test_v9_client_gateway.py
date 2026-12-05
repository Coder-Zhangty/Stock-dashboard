import base64
from hashlib import sha256
import os
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
import msgpack
import pytest

from app.api.routes import auth, client_gateway, cloud_workspace, delta_sync
from app.core import database
from app.core.config import settings
from app.schemas.llm_profiles import ProfileInput
from app.services import llm_profiles, personal_playbook


HEADERS = {"X-Workspace-Request": "1"}
PASSWORD = "Local-fixture-password-for-the-client-gateway!"


@pytest.fixture
def clients(tmp_path, monkeypatch):
    for key, value in {
        "database_url": str(tmp_path / "native.db"), "upload_dir": str(tmp_path / "uploads"),
        "auth_native_pkce_enabled": True, "auth_web_memory_enabled": True,
        "auth_hardening_enabled": False, "auth_public_url": "https://testserver",
    }.items():
        monkeypatch.setattr(settings, key, value)
    database.init_db()
    app = FastAPI()
    app.include_router(auth.router, prefix="/api")
    for module in (client_gateway, cloud_workspace, delta_sync):
        app.include_router(module.router)

    @app.websocket("/api/v1/market/stream")
    async def sample(socket: WebSocket, symbol: str):
        await socket.accept()
        await socket.send_bytes(symbol.encode())
        await socket.receive()

    browser = TestClient(app, base_url="https://testserver")
    original = browser.post("/api/auth/register", json={"name": "Native test", "email": "native@example.org", "password": PASSWORD})
    assert original.is_success, original.text
    data = original.json()
    browser.headers["X-Trade-Access-Token"] = data["access_token"]
    return app, browser, data["user"]["id"]


def recv(socket):
    return msgpack.unpackb(socket.receive_bytes(), raw=False)


def send(socket, **frame):
    socket.send_bytes(msgpack.packb(frame, use_bin_type=True))


def test_native_pkce_and_single_socket_logout(clients):
    app, browser, owner = clients
    native = TestClient(app, base_url="https://testserver")
    verifier, state = "v" * 43, "s" * 43
    challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    start = native.post("/api/auth/client/start", headers=HEADERS | {"Origin": "https://trade.localhost"}, json={
        "challenge": challenge, "state": state,
        "device": {"platform": "ANDROID", "installation_id": "installation-example", "device_name": "Android QA"},
    })
    assert start.is_success, start.text
    grant = parse_qs(urlsplit(start.json()["url"]).query)["desktop_auth"][0]
    approved = browser.post("/api/auth/desktop/approve", headers=HEADERS, json={"request_id": grant})
    assert approved.is_success, approved.text
    link = urlsplit(approved.json()["callback"])
    assert (link.scheme, link.netloc, link.path) == ("finapp", "auth", "/callback")
    universal = urlsplit(approved.json()["universal_callback"])
    assert (universal.netloc, universal.path, universal.query) == ("testserver", "/app/auth/callback", link.query)
    fields = {key: value[0] for key, value in parse_qs(link.query).items()} | {"verifier": verifier}
    exchange = "/api/auth/client/token"
    assert native.post(exchange, headers=HEADERS, json=fields | {"state": "x" * 43}).status_code == 400
    assert native.post(exchange, headers=HEADERS, json=fields | {"verifier": "x" * 43}).status_code == 400
    response = native.post(exchange, headers=HEADERS, json=fields)
    assert response.is_success, response.text
    assert not response.headers.get("set-cookie")
    assert native.post(exchange, headers=HEADERS, json=fields).status_code == 400
    token = response.json()["tokens"]
    assert response.json()["user"]["id"] == owner
    device = response.json()["user"]["session_id"]
    authorization = HEADERS | {"Authorization": f'Bearer {token["access_token"]}'}
    assert native.put("/api/v1/devices/register", headers=authorization, json={"channel": "FCM", "token": "test-fcm-token"}).status_code == 204

    with native.websocket_connect("/ws", headers={"Origin": "https://trade.localhost"}) as socket:
        send(socket, type="HELLO", token=token["access_token"])
        assert recv(socket) == {"type": "READY"}
        send(socket, type="SUBSCRIBE", id=1, target=f"/api/cloud-workspace/socket?after=0&owner={owner}&delta=true")
        assert recv(socket) == {"type": "OPEN", "id": 1}
        delta = recv(socket)
        assert delta["id"] == 1 and '"SYNC_DELTA"' in delta["data"]
        send(socket, type="SUBSCRIBE", id=2, target="/api/v1/market/stream?symbol=NVDA")
        assert recv(socket) == {"type": "OPEN", "id": 2}
        assert recv(socket) == {"type": "DATA", "id": 2, "data": b"NVDA"}
        send(socket, type="PING")
        assert recv(socket) == {"type": "PONG"}
        assert browser.delete(f"/api/auth/devices/{device}", headers=HEADERS).status_code == 204
        revoked = monotonic()
        frame = recv(socket)
        if frame == {"type": "CLOSE", "id": 1, "code": 4401}:
            frame = recv(socket)
        assert frame == {"type": "FORCE_LOGOUT"}
        assert monotonic() - revoked <= 2
    assert native.post("/api/auth/refresh", headers=HEADERS, json={"refresh_token": token["refresh_token"]}).status_code == 401


def operation(kind, key, fields, revision=0):
    return {"operation_id": uuid4().hex, "entity_type": kind, "entity_id": key,
            "base_revision": revision, "changes": fields}


def push(client, *operations):
    result = client.post("/api/v1/sync/push", headers=HEADERS, json={"operations": operations})
    assert result.is_success, result.text
    assert all(item["status"] == "applied" for item in result.json()["results"]), result.text
    return result.json()


def test_watch_order_persists_and_replays(clients):
    _, browser, _ = clients
    push(browser, *(operation("WATCHLIST", f"default:US:{symbol}", {
        "code": symbol, "name": symbol, "market": "US", "group_id": "default",
    }) for symbol in ("NVDA", "MSFT")))
    start = browser.get("/api/v1/sync/pull").json()
    group = next(item for item in start["entities"] if item["entity_type"] == "WATCH_GROUP")
    order = list(reversed(group["payload"]["watch_order"]))
    edit = operation("WATCH_GROUP", "default", {"watch_order": order}, group["revision"])
    updated = push(browser, edit)
    assert push(browser, edit) == updated
    changes = browser.get(f'/api/v1/sync/pull?since_rev={start["cursor"]}').json()["entities"]
    assert len(changes) == 1 and changes[0]["payload"]["watch_order"] == order
    saved = browser.get("/api/cloud-workspace").json()["assets"]["watch_groups"][0]["items"]
    assert [f'{item["market"]}:{item["code"]}' for item in saved] == order


def test_private_rule_and_masked_profile_deltas(clients, monkeypatch):
    dsn = os.getenv("LLM_PROFILES_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Requires a dedicated pgvector PostgreSQL test database")
    _, browser, owner = clients
    monkeypatch.setattr(settings, "knowledge_database_url", dsn)
    monkeypatch.setattr(settings, "autopilot_enabled", True)
    monkeypatch.setattr(settings, "autopilot_playbook_key", "local-v9-acceptance-key-for-test-only")
    monkeypatch.setattr(settings, "config_encryption_secret", "local-v9-encryption-key-for-tests-only")
    personal_playbook.migrate()
    llm_profiles.migrate()
    key = str(uuid4())
    content = "Require relative volume above 1.5 before taking a position."
    edit = operation("PLAYBOOK", key, {"title": "Sizing rule", "content_markdown": content})
    first = push(browser, edit)
    assert push(browser, edit) == first
    rules = [item for item in personal_playbook.list_memories(owner) if item["memory_id"] == key]
    assert len(rules) == 1 and rules[0]["content_markdown"] == content
    secret = "local-acceptance-provider-secret"
    profile = llm_profiles.save(owner, ProfileInput.model_validate({
        "profileName": "Relay", "protocol": "openai_compatible", "baseUrl": "https://models.example.org",
        "apiKeys": [secret], "customHeaders": {"X-Custom": "private-header-value"},
        "models": [{"id": "relay/model"}],
    }))
    delta = browser.get("/api/v1/sync/pull")
    assert delta.is_success, delta.text
    assert all(value not in delta.text for value in (secret, content, "private-header-value"))
    entities = {item["entity_id"]: item for item in delta.json()["entities"]}
    assert entities[key]["payload"] == {"memory_id": key}
    assert entities[profile["profileId"]]["payload"]["apiKeyMask"].endswith(secret[-4:])
