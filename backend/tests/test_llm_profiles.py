import asyncio
import json
import os
from time import monotonic
from uuid import UUID, uuid4

import httpx
import pytest

from app.core import database
from app.core.config import settings
from app.schemas.llm_profiles import Choice, Preferences, ProfileInput
from app.services import llm_profiles, llm_router, terminal_connections


def profile(**fields):
    return {"profileName": "Relay", "protocol": "openai_compatible", "baseUrl": "https://models.example.org",
            "model": "relay/model", "routeMode": "SERVER_PROXY", "apiKeys": ["first", "second"], **fields}


@pytest.mark.parametrize(("protocol", "path", "text_event", "tool_response"), [
    ("openai_compatible", "/v1/chat/completions", {"choices": [{"delta": {"content": "OK"}}]},
     {"choices": [{"message": {"tool_calls": [llm_router.call_item("canvas_probe", {"supported": True})]}}]}),
    ("anthropic_messages", "/v1/messages", {"type": "content_block_delta", "delta": {"text": "OK"}},
     {"content": [{"type": "tool_use", "id": "one", "name": "canvas_probe", "input": {"supported": True}}]}),
    ("gemini_native", "/v1beta/models/relay%2Fmodel:streamGenerateContent",
     {"candidates": [{"content": {"parts": [{"text": "OK"}]}}]},
     {"candidates": [{"content": {"parts": [{"functionCall": {"name": "canvas_probe", "args": {"supported": True}}}]}}]}),
    ("openai_responses", "/v1/responses", {"type": "response.output_text.delta", "delta": "OK"},
     {"output": [{"type": "function_call", "name": "canvas_probe", "arguments": '{"supported":true}'}]}),
])
def test_real_stream_and_structured_probe_with_protocol_specific_auth(monkeypatch, protocol, path, text_event, tool_response):
    seen = []
    header = {"anthropic_messages": "x-api-key", "gemini_native": "x-goog-api-key"}.get(protocol, "authorization")
    client = httpx.AsyncClient

    async def public(url):
        assert url.host == "models.example.org"
        return ["93.184.216.34"]

    async def respond(request):
        assert request.url.host == "93.184.216.34"
        assert request.headers["Host"] == "models.example.org"
        assert request.extensions["sni_hostname"] == "models.example.org"
        seen.append(request.headers[header])
        if seen[-1].endswith("first"):
            return httpx.Response(429)
        body = json.loads(request.content)
        if len(seen) == 2:
            assert request.url.raw_path.decode().split("?")[0] == path
            assert "tools" not in body
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=f"data: {json.dumps(text_event)}\n\n")
        assert "canvas_probe" in json.dumps(body["tools"])
        return httpx.Response(200, json=tool_response)

    monkeypatch.setattr(llm_router, "approved_addresses", public)
    monkeypatch.setattr(llm_router.httpx, "AsyncClient",
                        lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))
    result = asyncio.run(llm_router.UniversalLLMRouter(profile(protocol=protocol)).probe("relay/model"))
    assert result["ok"] and result["supportsToolCalling"] and result["latencyMs"] >= 0
    assert len(seen) == 4


def test_exact_endpoint_and_failover_after_two_errors(monkeypatch):
    assert llm_router.endpoint("https://api.example.org/custom/#", "openai_compatible") == "https://api.example.org/custom/"
    assert llm_router.endpoint("https://api.example.org/v1/", "openai_compatible") == "https://api.example.org/v1/chat/completions"
    times = []

    async def exchange(self, target, verb, url, data, *, stream):
        times.append((target["profileName"], data["model"], monotonic()))
        if target is self.primary:
            raise llm_router.ProviderFailure(504 if len(times) == 1 else 502, "fixture")
        yield "answer", 3, 200

    monkeypatch.setattr(llm_router.UniversalLLMRouter, "_exchange", exchange)
    routing = llm_router.UniversalLLMRouter(profile(), profile(profileName="Backup", model="backup-model"))

    async def run():
        return [chunk async for chunk in routing.dispatch({"model": "ignored", "messages": []}, stream=True)]

    assert asyncio.run(run()) == ["answer"]
    assert routing.switched == "Backup"
    assert [(name, model) for name, model, _ in times] == [
        ("Relay", "relay/model"), ("Relay", "relay/model"), ("Backup", "backup-model")]
    assert times[2][2] - times[1][2] <= .2


def test_research_probe_checks_a_synthetic_citation_and_then_its_correction(monkeypatch):
    prompts = []

    async def completion(self, body):
        prompts.append(body["messages"])
        assert self.primary["model"] == "relay/model" and self.fallback is None
        answer = "amber" if len(prompts) == 1 else "violet"
        return {"content": json.dumps({"answer": answer, "citation": "probe-fact"})}

    monkeypatch.setattr(llm_router.UniversalLLMRouter, "completion", completion)
    result = asyncio.run(llm_router.UniversalLLMRouter(profile()).research_probe("relay/model"))
    assert result["checks"] == {"structured": True, "correction": True}
    assert len(prompts[0]) == 2 and len(prompts[1]) == 4
    assert prompts[1][-1]["content"].startswith("Correction to probe-fact")


def test_switch_to_device_does_not_send_backup_keys_from_server(monkeypatch):
    attempted = []

    async def exchange(self, target, verb, url, data, *, stream):
        attempted.append(target["profileName"])
        if target is self.primary:
            raise llm_router.ProviderFailure(429, "fixture")
        yield "should not be sent", 0, 200

    monkeypatch.setattr(llm_router.UniversalLLMRouter, "_exchange", exchange)
    router = llm_router.UniversalLLMRouter(profile(), profile(profileName="Device", routeMode="CLIENT_DIRECT"))
    with pytest.raises(llm_router.DeviceBackup):
        asyncio.run(router.completion({"model": "primary", "messages": []}))
    assert attempted == ["Relay", "Relay"]


def test_postgres_owner_migration_and_secret_lifecycle(tmp_path, monkeypatch):
    dsn = os.getenv("LLM_PROFILES_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set LLM_PROFILES_TEST_DATABASE_URL to a dedicated PostgreSQL database")
    for name, value in {"database_url": str(tmp_path / "llm.sqlite"), "upload_dir": str(tmp_path / "uploads"),
                        "knowledge_database_url": dsn, "config_encryption_secret": "fixture" * 8}.items():
        monkeypatch.setattr(settings, name, value)
    database.init_db()
    owner, stranger = uuid4().hex, uuid4().hex
    with database.get_db() as conn:
        conn.execute("INSERT INTO users (id,name,email,password_hash,role,created_at) VALUES (?,?,?,?,?,?)",
                     (owner, "AI owner", f"{owner}@example.org", "test", "user", "2026-12-01"))
    terminal_connections.set_model(owner, "openai", "gpt-4o-mini", "some-migrated-private-key")
    llm_profiles.migrate()
    llm_profiles.migrate()
    state = llm_profiles.list_profiles(owner)
    assert len(state["profiles"]) == 1
    route = state["preferences"].primary
    assert route and route.model == "gpt-4o-mini"
    row = state["profiles"][0]
    assert row["apiKeyMask"] == "••••••••-key" and "private" not in str(row)
    assert llm_profiles.list_profiles(stranger)["profiles"] == []
    with pytest.raises(LookupError):
        llm_profiles.read(stranger, route.profileId)
    with llm_profiles.connection(owner) as conn:
        raw = llm_profiles.row_for(conn, owner, route.profileId)
        assert "private" not in raw["encrypted_api_keys"]
        assert llm_profiles.secrets_for(owner, raw)["apiKeys"] == ["some-migrated-private-key"]
    research = llm_profiles.research_health(owner, route.profileId, row["revision"], {"model": route.model, "method": "fixture"})
    llm_profiles.health(owner, route.profileId, row["revision"], {"ok": True, "latencyMs": 5, "model": route.model})
    refreshed = llm_profiles.list_profiles(owner)["profiles"][0]["healthStatus"]
    assert refreshed["research"] == research and refreshed["ok"]
    data = ProfileInput(profileName="Backup", baseUrl="https://backup.example.org", apiKeys=["example-token"],
                        models=[{"id": "arbitrary/provider/model", "capabilities": ["tools"]}])
    backup = llm_profiles.save(owner, data)
    bid = UUID(backup["profileId"])
    prefs = llm_profiles.update_preferences(owner, Preferences(revision=state["preferences"].revision, primary=route,
        fallback=Choice(profileId=bid, model="arbitrary/provider/model")))
    _, only_backup, alternate = llm_profiles.routing(owner, "chart_agent", backup_only=True)
    assert only_backup["profileId"] == str(bid) and alternate is None
    with pytest.raises(llm_profiles.Conflict):
        llm_profiles.update_preferences(owner, prefs.model_copy(update={"revision": prefs.revision - 1}))
    with pytest.raises(ValueError):
        llm_profiles.save(owner, data.model_copy(update={"baseUrl": "https://other.example.org", "apiKeys": None, "revision": 1}), bid)
    llm_profiles.delete(owner, route.profileId, row["revision"])
    llm_profiles.delete(owner, bid, backup["revision"])
    assert llm_profiles.routing(owner, "chart_agent")[1:] == (None, None)
