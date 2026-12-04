from time import sleep, time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient

from app.api.deps import session_account
from app.api.routes import delta_sync
from app.core import database
from app.core.config import settings
from app.schemas.market_series import OHLCVBar
from app.schemas.workspace_alert import AlertCreate
from app.services import alert_routing, auth_identity, indicator_studio, mobile_push, workspace_alerts
from tests.test_phase8_cloud import HEADERS, PASSWORD, _layout, cloud_app, sign_up


@pytest.fixture
def app(cloud_app):
    cloud_app.include_router(delta_sync.router)
    return cloud_app


def operation(kind, key, revision, fields=None):
    return {"operation_id": uuid4().hex, "entity_type": kind, "entity_id": key, "base_revision": revision,
            "changes": fields or {}, "delete": fields is None}


def push(client, *ops, headers=HEADERS):
    response = client.post("/api/v1/sync/push", headers=headers, json={"operations": ops})
    assert response.is_success, response.text
    return response.json()["results"]


def find(client, kind, key):
    response = client.get("/api/v1/sync/pull")
    assert response.is_success, response.text
    return next(item for item in response.json()["entities"] if (item["entity_type"], item["entity_id"]) == (kind, key))


def test_delta_merges_independent_fields_keeps_history_and_replays_receipts(app):
    a, b, other = (TestClient(app) for _ in range(3))
    owner = sign_up(a, "sync-a")
    assert b.post("/api/auth/login", json={"email": "sync-a@example.org", "password": PASSWORD}).is_success
    sign_up(other, "sync-other")
    legacy = "/api/cloud-workspace/layouts/default"
    assert a.put(legacy, json=_layout(), headers=HEADERS).is_success
    baseline = find(b, "WORKSPACE", "default")
    op = operation("WORKSPACE", "default", baseline["revision"], {"workspace_name": "Desktop"})
    applied, = push(a, op)
    assert applied["entity"]["updated_by_device"] == owner["session_id"]
    assert push(a, op) == [applied]
    changed_id = op | {"changes": {"workspace_name": "Different"}}
    assert push(a, changed_id)[0]["status"] == "rejected"
    independent, overlap = push(b, operation("WORKSPACE", "default", baseline["revision"], {"red_up": True}),
                               operation("WORKSPACE", "default", baseline["revision"], {"workspace_name": "Other name"}))
    assert independent["status"] == "applied"
    assert independent["entity"]["payload"]["workspace_name"] == "Desktop"
    assert overlap["conflicting_fields"] == ["workspace_name"]
    assert a.get(legacy).json()["red_up"] is True
    assert [row["version"] for row in a.get(legacy + "/history").json()] == [3, 2, 1]
    assert other.get(legacy).status_code == 404
    assert all(item["entity_type"] != "WORKSPACE" for item in other.get("/api/v1/sync/pull").json()["entities"])
    assert a.get("/api/v1/sync/pull?after=10000").status_code == 409
    cursor, keys = 0, []
    while True:
        page = a.get(f"/api/v1/sync/pull?after={cursor}&limit=1").json()
        assert page["cursor"] >= cursor
        cursor = page["cursor"]
        keys.extend(item["entity_id"] for item in page["entities"])
        if not page["has_more"]:
            break
    assert keys.count("workspace") == 1 and keys.count("default") == 2  # layout and default watch group


def test_drawing_and_script_lifecycle_and_failed_operation_isolation(app):
    a = TestClient(app)
    sign_up(a, "geometry")
    shape = {"drawing_id": "mine", "market": "US", "symbol": "NVDA", "tool_type": "horizontal_line",
             "points": [{"timestamp": 1760000000000, "price": 100}]}
    key = "US:NVDA:mine"
    drawing, = push(a, operation("DRAWING", key, 0, shape))
    revision = drawing["entity"]["revision"]
    invalid, good = push(a, operation("DRAWING", key, revision, {"drawing_id": "elsewhere"}),
                         operation("DRAWING", key, revision, {"label": "Updated"}))
    assert invalid["status"] == "rejected" and good["status"] == "applied"
    assert push(a, operation("DRAWING", key, revision))[0]["status"] == "conflict"
    deleted, = push(a, operation("DRAWING", key, good["entity"]["revision"]))
    assert deleted["entity"]["is_deleted"]
    assert push(a, operation("DRAWING", key, revision, shape))[0]["status"] == "conflict"
    assert a.get("/api/drawings?market=US&symbol=NVDA").json() == []
    assert push(a, operation("DRAWING", key, deleted["entity"]["revision"], shape))[0]["status"] == "applied"

    script_id = f"ai_{uuid4().hex}"
    draft = indicator_studio.EXAMPLE
    value = {"manifest": draft.model_dump(include={"name", "name_en", "overlay", "inputs", "plots"}) |
             {"indicator_id": script_id}, "code": draft.code, "description": draft.description,
             "has_strategy": True, "provider_model": "manual"}
    invalid, saved = push(a, operation("SCRIPT", script_id, 0, value | {"code": "return 1"}),
                          operation("SCRIPT", script_id, 0, value))
    assert invalid["status"] == "rejected"
    assert saved["entity"]["payload"]["manifest"]["execution"] == "server"
    assert push(a, operation("SCRIPT", script_id, saved["entity"]["revision"]))[0]["entity"]["is_deleted"]


def test_freehand_round_trips_between_drawings_and_delta_sync(app):
    client = TestClient(app)
    sign_up(client, "freehand")
    points = [{"timestamp": 1760000000000 + index * 60_000, "price": 100 + index / 10} for index in range(96)]
    shape = {"drawing_id": "ink", "market": "US", "symbol": "NVDA", "tool_type": "brush",
             "points": points, "visible_timeframes": ["2m", "3M"]}
    key = "US:NVDA:ink"
    applied, = push(client, operation("DRAWING", key, 0, shape))
    assert applied["status"] == "applied"
    stored, = client.get("/api/drawings?market=US&symbol=NVDA").json()
    assert stored["points"] == points and stored["visible_timeframes"] == ["2m", "3M"]

    response = client.put("/api/drawings", headers=HEADERS, json=shape | {"points": points[::-1]})
    assert response.is_success, response.text
    latest = find(client, "DRAWING", key)
    assert latest["payload"]["points"] == points[::-1]
    assert push(client, operation("DRAWING", key, latest["revision"], {"points": points + points[:1]}))[0]["status"] == "rejected"


def test_legacy_watchlist_changes_merge_with_other_devices_and_broadcast(app):
    a, b = TestClient(app), TestClient(app)
    owner = sign_up(a, "watch")
    assert b.post("/api/auth/login", json={"email": "watch@example.org", "password": PASSWORD}).is_success
    pref = find(a, "PREFERENCES", "workspace")
    with b.websocket_connect(f"/api/cloud-workspace/socket?owner={owner['id']}&delta=true") as socket:
        assert socket.receive_json()["type"] == "SYNC_DELTA_AVAILABLE"
        assert a.post("/api/watchlist", json={"code": "NVDA", "market": "US", "name": "Nvidia"}, headers=HEADERS).is_success
        assert socket.receive_json()["type"] == "SYNC_DELTA_AVAILABLE"
        assert socket.receive_json()["kind"] == "assets"
        item = {"group_id": "default", "code": "MSFT", "market": "US", "name": "Microsoft"}
        ops = [operation("WATCHLIST", "default:US:MSFT", 0, item),
               operation("PREFERENCES", "workspace", pref["revision"], {"risk_percent": 1.25}),
               operation("PREFERENCES", "workspace", pref["revision"], {"trading_broker": "IBKR"})]
        assert all(result["status"] == "applied" for result in push(b, *ops))
    assert {row["code"] for row in a.get("/api/watchlist").json()} == {"NVDA", "MSFT"}
    assert a.get("/api/cloud-workspace").json()["assets"]["trading"] == {"broker": "IBKR", "risk_percent": 1.25}


def test_native_device_tokens_pairing_revoke_and_platform_bound_push(app, monkeypatch):
    web, client = TestClient(app), TestClient(app)
    user = sign_up(web, "platform")
    monkeypatch.setattr("app.api.routes.auth.time", lambda: 10_000)
    device = {"platform": "IOS", "installation_id": uuid4().hex, "device_name": "Phone"}
    code = client.post("/api/auth/device-code", headers=HEADERS, json=device).json()
    proof = {"device_code": code["device_code"]}
    assert client.post("/api/auth/device-token", headers=HEADERS, json=proof).status_code == 429
    assert web.post("/api/auth/device-authorize", headers=HEADERS, json={"user_code": code["user_code"]}).status_code == 204
    monkeypatch.setattr("app.api.routes.auth.time", lambda: 10_006)
    issued = client.post("/api/auth/device-token", headers=HEADERS, json=proof).json()
    tokens, session_id = issued["tokens"], issued["user"]["session_id"]
    assert issued["user"]["id"] == user["id"] and not client.cookies
    assert client.post("/api/auth/device-token", headers=HEADERS, json=proof).status_code == 400
    bearer = HEADERS | {"Authorization": f'Bearer {tokens["access_token"]}'}
    assert client.get("/api/v1/sync/pull", headers=bearer).is_success
    path = "/api/auth/devices/current/push"
    assert client.put(path, headers=bearer, json={"channel": "FCM", "token": "fixture-token"}).status_code == 422
    assert client.put(path, headers=bearer, json={"channel": "APNS", "token": "fixture-token"}).status_code == 204
    assert alert_routing.heartbeat(session_account(session_id), "mobile-fixture", True, None) is False
    devices = web.get("/api/auth/devices").json()
    assert next(row for row in devices if row["id"] == session_id)["platform"] == "IOS"
    refresh = {"refresh_token": tokens["refresh_token"]}
    assert client.post("/api/auth/refresh", headers=HEADERS, json=refresh).json()["tokens"]["refresh_token"] != refresh["refresh_token"]
    assert client.post("/api/auth/refresh", headers=HEADERS, json=refresh).status_code == 401
    assert all(row["id"] != session_id for row in web.get("/api/auth/devices").json())
    assert web.get("/api/auth/me").is_success
    assert client.get("/api/v1/sync/pull", headers=bearer).status_code == 401


@pytest.mark.parametrize("provider,issuer,jwks_host", [
    ("apple", "https://appleid.apple.com", "appleid.apple.com"),
    ("google", "https://accounts.google.com", "www.googleapis.com"),
])
def test_oidc_provider_signature_audience_and_nonce_are_checked(app, monkeypatch, provider, issuer, jwks_host):
    monkeypatch.setattr(settings, "auth_public_url", "https://testserver")
    monkeypatch.setattr(settings, "session_cookie_secure", True)
    monkeypatch.setattr(settings, f"oauth_{provider}_id", "fixture-client")
    monkeypatch.setattr(settings, f"oauth_{provider}_secret", "fixture-secret")
    client = TestClient(app, base_url="https://testserver")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True) | {"kid": "fixture-key"}
    real_client = httpx.AsyncClient
    answer = {}

    def provider_exchange(request):
        if request.method == "GET":
            assert request.url.host == jwks_host
            return httpx.Response(200, json={"keys": [public_key]})
        assert request.method == "POST"
        return httpx.Response(200, json={"id_token": answer["token"]})

    monkeypatch.setattr(auth_identity.httpx, "AsyncClient",
                        lambda **options: real_client(transport=httpx.MockTransport(provider_exchange), **options))
    callback = f"/api/auth/oauth/{provider}/callback"

    for valid, audience, matches_nonce in [
        (False, "fixture-client", False), (False, "a-different-client", True), (True, "fixture-client", True),
    ]:
        start = client.post(f"/api/auth/oauth/{provider}", headers=HEADERS).json()
        query = parse_qs(urlsplit(start["url"]).query)
        stamp = int(time())
        answer["token"] = jwt.encode(
            {"iss": issuer, "aud": audience, "sub": "provider-account", "iat": stamp, "exp": stamp + 60,
             "nonce": query["nonce"][0] if matches_nonce else "another-login",
             "email": f"oidc-{provider}@example.org", "email_verified": True},
            key, algorithm="RS256", headers={"kid": "fixture-key"},
        )
        params = {"code": "assigned-by-provider", "state": query["state"][0]}
        result = (client.post(callback, data=params, follow_redirects=False) if provider == "apple"
                  else client.get(callback, params=params, follow_redirects=False))
        assert (result.headers["Location"] == "/") is valid
    assert client.get("/api/auth/me").json()["email"] == f"oidc-{provider}@example.org"


def _trigger(owner, alert_id, offset):
    with database.get_db() as conn:
        row = conn.execute("SELECT * FROM workspace_alerts WHERE id=?", (alert_id,)).fetchone()
    bar = OHLCVBar(timestamp=row["armed_at"] + offset, open=95, high=102, low=94, close=101, volume=20)
    condition = workspace_alerts.condition_adapter.validate_json(row["condition_json"])
    event = workspace_alerts.payload_for(row, bar, bar.timestamp + 1, uuid4().hex, condition)
    workspace_alerts.commit_evaluation(row, bar.timestamp + 1, [event])
    return event


def test_foreground_alert_ack_and_exact_bar_link(app):
    a = TestClient(app)
    user = sign_up(a, "foreground")
    rule = workspace_alerts.create_rule(user["id"], AlertCreate(symbol="NVDA", market="US", timeframe="5m", name="Test",
                                                               condition={"kind": "price", "operator": "cross_up", "level": 100}))
    with a.websocket_connect("/api/cloud-workspace/socket?delta=true") as socket:
        assert socket.receive_json()["type"] == "SYNC_DELTA_AVAILABLE"
        assert socket.receive_json()["kind"] == "alerts"
        socket.send_json({"type": "PRESENCE", "foreground": True})
        for _ in range(30):
            with database.get_db() as conn:
                if alert_routing._foreground(conn, user["id"], alert_routing.now_ms()):
                    break
            sleep(.02)
        event = _trigger(user["id"], rule.id, 300_000)
        message = socket.receive_json()
        assert message["type"] == "ALERT_TRIGGERED"
        assert parse_qs(urlsplit(message["deep_link"]).query)["bar_timestamp"] == [str(event["bar_timestamp"])]
        socket.send_json({"type": "ALERT_ACK", "event_id": event["event_id"]})
        for _ in range(30):
            with database.get_db() as conn:
                state = conn.execute("SELECT state FROM alert_notifications WHERE event_id=?", (event["event_id"],)).fetchone()[0]
            if state == "foreground":
                break
            sleep(.02)
        assert state == "foreground"
        assert a.get(f"/api/workspace-alerts/events/{event['event_id']}/bar").json()["timestamp"] == event["bar_timestamp"]


@pytest.mark.asyncio
async def test_mobile_gateway_is_exercised_with_mock_transport(app, monkeypatch):
    client = TestClient(app)
    response = client.post("/api/auth/register", json={"name": "Android", "email": "android@example.org", "password": PASSWORD,
        "device": {"platform": "ANDROID", "installation_id": uuid4().hex, "device_name": "Fixture phone"}}).json()
    owner = response["user"]["id"]
    headers = HEADERS | {"Authorization": f'Bearer {response["tokens"]["access_token"]}'}
    client.put("/api/auth/devices/current/push", json={"channel": "FCM", "token": "fixture-fcm-token"}, headers=headers).raise_for_status()
    rule = workspace_alerts.create_rule(owner, AlertCreate(symbol="NVDA", market="US", timeframe="5m", name="Test",
                                                          condition={"kind": "price", "operator": "cross_up", "level": 100}))
    event = _trigger(owner, rule.id, 300_000)
    monkeypatch.setattr(settings, "alert_fcm_gateway", "https://fcm-relay.example/send")
    monkeypatch.setattr(settings, "alert_push_gateway_token", "relay-fixture")

    def fake(request):
        assert request.headers["authorization"] == "Bearer relay-fixture"
        assert request.headers["idempotency-key"].startswith(event["event_id"])
        assert b'fixture-fcm-token' in request.content and b'app://chart?' in request.content
        return httpx.Response(202)

    jobs = alert_routing._claim()
    assert len(jobs) == 1
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        await alert_routing._deliver(http, jobs[0])
    assert not alert_routing._claim()
    with database.get_db() as conn:
        assert conn.execute("SELECT state FROM alert_notifications WHERE event_id=?", (event["event_id"],)).fetchone()[0] == "mobile"


@pytest.mark.asyncio
async def test_direct_apns_and_fcm_payload_credentials_and_token_retirement(tmp_path, monkeypatch):
    import json

    def pem(key):
        return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                 serialization.NoEncryption())

    apple_key = ec.generate_private_key(ec.SECP256R1())
    apple_file = tmp_path / "apns.p8"
    apple_file.write_bytes(pem(apple_key))
    google_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    google_file = tmp_path / "fcm.json"
    google_file.write_text(json.dumps({"client_email": "fixture@example.org", "project_id": "fixture-project",
                                       "private_key": pem(google_key).decode()}), encoding="utf-8")
    config = {"alert_apns_key_file": str(apple_file), "alert_apns_key_id": "fixture-key", "alert_apns_team_id": "fixture-team",
              "alert_apns_topic": "com.trade.fixture", "alert_apns_sandbox": True, "alert_fcm_service_account_file": str(google_file)}
    for field, value in config.items():
        monkeypatch.setattr(settings, field, value)
    notice = {"event_id": uuid4().hex, "title": "NVDA", "message": "Closed bar crossed the level.",
              "deep_link": "app://chart?symbol=NVDA"}
    exchanges = []

    def fixture(request):
        if request.url.host == "api.sandbox.push.apple.com":
            assert request.url.path == "/3/device/" + "a1" * 32
            assert request.headers["apns-topic"] == "com.trade.fixture"
            assert jwt.decode(request.headers["authorization"].split()[1], key=apple_key.public_key(),
                              algorithms=["ES256"])["iss"] == "fixture-team"
            assert json.loads(request.content)["deep_link"] == notice["deep_link"]
            return httpx.Response(410, json={"reason": "Unregistered"})
        if str(request.url) == mobile_push.FCM_AUTH_URL:
            exchanges.append(request)
            assertion = parse_qs(request.content.decode())["assertion"][0]
            claims = jwt.decode(assertion, google_key.public_key(), algorithms=["RS256"], audience=mobile_push.FCM_AUTH_URL)
            assert claims["scope"] == mobile_push.FCM_SCOPE
            return httpx.Response(200, json={"access_token": "fixture-token"})
        assert request.url.path == "/v1/projects/fixture-project/messages:send"
        assert request.headers["authorization"] == "Bearer fixture-token"
        assert json.loads(request.content)["message"]["data"]["deep_link"] == notice["deep_link"]
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(fixture)) as client:
        provider = mobile_push.MobilePush(client)
        assert await provider.apns("a1" * 32, notice) == "invalid"
        assert await provider.fcm("device-one", notice) == "delivered"
        assert await provider.fcm("device-two", notice) == "delivered"
    assert len(exchanges) == 1
