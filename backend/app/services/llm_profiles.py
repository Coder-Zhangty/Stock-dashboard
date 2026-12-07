"""Encrypted, owner-scoped LLM settings. Routing writes serialize per owner."""
import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime
from hmac import digest
from pathlib import Path
import json
import logging
import os
from threading import Lock
from uuid import UUID, uuid4, uuid5

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from psycopg.types.json import Jsonb

from app.core.config import settings
from app.core.database import get_db
from app.schemas.llm_profiles import Choice, Preferences, ProfileInput
from app.services import knowledge_store

MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "006_llm_profiles.sql"
logger = logging.getLogger(__name__)
_listeners = {}
_listener_lock = Lock()


class Conflict(ValueError):
    pass


def available():
    return bool(settings.knowledge_database_url and len(master()) >= 32)


def master():
    return settings.config_encryption_secret or settings.jwt_secret


def owner_uuid(owner):
    try:
        return UUID(owner)
    except ValueError:
        # The original seed administrator has a named SQLite identity.
        return uuid5(UUID("6afeba9e-c0dc-4615-a1a2-b10009527c84"), owner)


def migrate():
    if available():
        with knowledge_store.connection() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('trade-llm-profiles-migration'))")
            conn.execute(MIGRATION.read_text("utf-8"), prepare=False)
        from app.services.terminal_connections import model_runtime

        with get_db() as conn:
            owners = conn.execute("""SELECT k.user_id FROM terminal_model_keys k
                JOIN users u ON u.id=k.user_id WHERE u.deleted_at IS NULL""").fetchall()
        for row in owners:
            owner = row["user_id"]
            with connection(owner) as conn:
                if preferences_for(conn, owner).revision:
                    continue
            try:
                old = model_runtime(owner)
            except (KeyError, ValueError):
                logger.warning("A legacy AI configuration could not be imported; the original was retained")
                continue
            if old:
                save(owner, ProfileInput(profileName=old.provider_id.capitalize(), baseUrl=old.base_url,
                                        models=[{"id": old.configured_model}], apiKeys=[old.api_key]), migrate_legacy=True)


@contextmanager
def connection(owner, *, write=False):
    if not available():
        raise knowledge_store.KnowledgeUnavailable("Cloud AI profiles require PostgreSQL and a configured encryption key.")
    with knowledge_store.connection() as conn:
        if not write:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        conn.execute("SELECT set_config('trade.ai_owner', %s, true)", (str(owner_uuid(owner)),))
        if write:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"llm:{owner_uuid(owner)}",))
        yield conn


def seal(owner, profile_id, purpose, value):
    aad = f"trade-llm-v1:{owner_uuid(owner)}:{profile_id}:{purpose}".encode()
    kek = digest(master().encode(), b"trade-llm-user-envelope-v1:" + owner_uuid(owner).bytes, "sha256")
    key = AESGCM.generate_key(bit_length=256)
    wrap_nonce, nonce = os.urandom(12), os.urandom(12)
    wrapped = AESGCM(kek).encrypt(wrap_nonce, key, aad)
    data = AESGCM(key).encrypt(nonce, json.dumps(value, ensure_ascii=False).encode(), aad)
    return (wrap_nonce + wrapped + nonce + data).hex()


def unseal(owner, profile_id, purpose, value):
    aad = f"trade-llm-v1:{owner_uuid(owner)}:{profile_id}:{purpose}".encode()
    kek = digest(master().encode(), b"trade-llm-user-envelope-v1:" + owner_uuid(owner).bytes, "sha256")
    parts = bytes.fromhex(value)
    key = AESGCM(kek).decrypt(parts[:12], parts[12:60], aad)
    return json.loads(AESGCM(key).decrypt(parts[60:72], parts[72:], aad))


def row_for(conn, owner, profile_id):
    return conn.execute("SELECT * FROM user_llm_profiles WHERE user_id=%s AND profile_id=%s", (owner_uuid(owner), profile_id)).fetchone()


def require_profile(conn, owner, profile_id):
    row = row_for(conn, owner, profile_id)
    if row is None:
        raise LookupError("AI profile not found")
    return row


def preferences_for(conn, owner):
    row = conn.execute("SELECT * FROM user_ai_preferences WHERE user_id=%s", (owner_uuid(owner),)).fetchone()
    if row is None:
        return Preferences()
    return Preferences(routingMode=row["routing_mode"],
                       primary=Choice(profileId=row["default_profile_id"], model=row["default_model_id"]) if row["default_profile_id"] else None,
                       fallback=Choice(profileId=row["fallback_profile_id"], model=row["fallback_model_id"]) if row["fallback_profile_id"] else None,
                       roles=row["role_routing_map"], debateDepth=row["debate_depth"], reportStructure=row["report_structure"],
                       autoApplyDrawings=row["auto_apply_drawings"], injectPersonalPlaybook=row["inject_personal_playbook"],
                       analysisConfigured=row["analysis_configured"], revision=row["revision"])


def summary(row, prefs):
    profile = row["profile_id"]
    return {"profileId": str(profile), "profileName": row["profile_name"], "color": row["color"], "protocol": row["protocol"],
            "baseUrl": row["base_url"], "routeMode": row["route_mode"], "models": row["available_models"],
            "timeoutSeconds": row["timeout_seconds"],
            "apiKeyMask": row["api_key_mask"], "keyCount": row["key_count"], "isLocalOnly": False, "revision": row["revision"],
            "isActivePrimary": bool(prefs.primary and prefs.primary.profileId == profile),
            "isFallbackSecondary": bool(prefs.fallback and prefs.fallback.profileId == profile),
            "healthStatus": row["health_status"]}


def list_profiles(owner):
    if not available():
        return {"cloudAvailable": False, "profiles": [], "preferences": Preferences()}
    with connection(owner) as conn:
        rows = conn.execute("SELECT * FROM user_llm_profiles WHERE user_id=%s ORDER BY updated_at DESC,profile_id", (owner_uuid(owner),)).fetchall()
        prefs = preferences_for(conn, owner)
        return {"cloudAvailable": True, "profiles": [summary(row, prefs) for row in rows], "preferences": prefs}


def secrets_for(owner, row):
    return {"apiKeys": unseal(owner, row["profile_id"], "keys", row["encrypted_api_keys"]),
            "customHeaders": unseal(owner, row["profile_id"], "headers", row["custom_headers_encrypted"])}


def read(owner, profile_id):
    with connection(owner) as conn:
        row = require_profile(conn, owner, profile_id)
    return summary(row, Preferences()) | secrets_for(owner, row)


def publish(owner):
    from app.services.cloud_workspace import publish as cloud_publish
    from app.services import sync_journal

    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = {item["profileId"]: item for item in list_profiles(owner)["profiles"]}
        cloud_publish(conn, owner, "ai_profiles")
        previous = {row[0] for row in conn.execute(
            "SELECT entity_id FROM sync_entities WHERE user_id=? AND entity_type='AI_PROFILE' AND payload_json IS NOT NULL",
            (owner,))}
        for key, profile in current.items():
            sync_journal.record(conn, owner, "AI_PROFILE", key, profile)
        for key in previous - current.keys():
            sync_journal.record(conn, owner, "AI_PROFILE", key, None)
    with _listener_lock:
        listeners = tuple(_listeners.get(owner, ()))
    for loop, event in listeners:
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            continue


@contextmanager
def subscribe(owner):
    event = asyncio.Event()
    listener = (asyncio.get_running_loop(), event)
    with _listener_lock:
        _listeners.setdefault(owner, set()).add(listener)
    try:
        yield event
    finally:
        with _listener_lock:
            listeners = _listeners[owner]
            listeners.remove(listener)
            if not listeners:
                del _listeners[owner]


def save(owner, body, profile_id=None, *, source=None, migrate_legacy=False):
    from app.services.llm_router import endpoint, secret_values

    endpoint(body.baseUrl, body.protocol)
    supplied = secret_values(body.apiKeys, body.customHeaders)
    name = body.profileName.strip()
    if not name:
        raise ValueError("Enter a profile name")
    id_ = profile_id or uuid4()
    with connection(owner, write=True) as conn:
        prefs = preferences_for(conn, owner)
        if migrate_legacy and prefs.revision:
            return
        old = require_profile(conn, owner, profile_id) if profile_id else None
        if old and body.revision != old["revision"]:
            raise Conflict("This profile changed on another device")
        original = require_profile(conn, owner, source) if source else old
        if source and body.revision != original["revision"]:
            raise Conflict("This profile changed on another device")
        previous = secrets_for(owner, original) if original else {}
        if old and old["base_url"] != body.baseUrl.strip() and (
                body.apiKeys is None and previous["apiKeys"] or body.customHeaders is None and previous["customHeaders"]):
            raise ValueError("Confirm or replace saved secrets before changing the destination URL")
        values = previous | supplied
        keys, headers = values.get("apiKeys", []), values.get("customHeaders", {})
        if not old and conn.execute("SELECT count(*) AS count FROM user_llm_profiles WHERE user_id=%s", (owner_uuid(owner),)).fetchone()["count"] >= 40:
            raise ValueError("Profile limit reached (40)")
        mask = f"••••••••{keys[0][-4:]}" if keys and len(keys[0]) >= 8 else "••••••••" if keys else ""
        row = conn.execute("""INSERT INTO user_llm_profiles
            (profile_id,user_id,profile_name,color,protocol,base_url,encrypted_api_keys,api_key_mask,key_count,
             custom_headers_encrypted,available_models,route_mode,timeout_seconds) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
             ON CONFLICT(profile_id) DO UPDATE SET profile_name=excluded.profile_name,color=excluded.color,protocol=excluded.protocol,
             base_url=excluded.base_url,encrypted_api_keys=excluded.encrypted_api_keys,api_key_mask=excluded.api_key_mask,
             key_count=excluded.key_count,custom_headers_encrypted=excluded.custom_headers_encrypted,
             available_models=excluded.available_models,route_mode=excluded.route_mode,timeout_seconds=excluded.timeout_seconds,health_status=NULL,last_latency_ms=NULL,
             supports_tool_calling=NULL,revision=user_llm_profiles.revision+1,updated_at=now()
             RETURNING *""",
            (id_, owner_uuid(owner), name, body.color, body.protocol, body.baseUrl.strip(), seal(owner, id_, "keys", keys), mask,
             len(keys), seal(owner, id_, "headers", headers), Jsonb([model.model_dump() for model in body.models]), body.routeMode, body.timeoutSeconds)).fetchone()
        cleaned = without_invalid(prefs, id_, {model.id for model in body.models})
        if migrate_legacy:
            cleaned = prefs.model_copy(update={"primary": Choice(profileId=id_, model=body.models[0].id)})
        if cleaned != prefs:
            prefs = write_preferences(conn, owner, cleaned)
    publish(owner)
    return summary(row, prefs)


def without_invalid(prefs, profile, models):
    def valid(choice):
        return choice is not None and (choice.profileId != profile or choice.model in models)
    return prefs.model_copy(update={"primary": prefs.primary if valid(prefs.primary) else None,
                                    "fallback": prefs.fallback if valid(prefs.fallback) else None,
                                    "roles": {role: choice for role, choice in prefs.roles.items() if valid(choice)}})


def delete(owner, id_, revision):
    with connection(owner, write=True) as conn:
        row = require_profile(conn, owner, id_)
        if row["revision"] != revision:
            raise Conflict("This profile changed on another device")
        prefs = preferences_for(conn, owner)
        cleaned = without_invalid(prefs, id_, set())
        if cleaned != prefs:
            write_preferences(conn, owner, cleaned)
        conn.execute("DELETE FROM user_llm_profiles WHERE user_id=%s AND profile_id=%s", (owner_uuid(owner), id_))
    publish(owner)


def write_preferences(conn, owner, prefs):
    primary, fallback = prefs.primary, prefs.fallback
    conn.execute("""INSERT INTO user_ai_preferences
        (user_id,routing_mode,default_profile_id,default_model_id,fallback_profile_id,fallback_model_id,role_routing_map,
         debate_depth,report_structure,auto_apply_drawings,inject_personal_playbook,analysis_configured)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(user_id) DO UPDATE SET routing_mode=excluded.routing_mode,default_profile_id=excluded.default_profile_id,
        default_model_id=excluded.default_model_id,fallback_profile_id=excluded.fallback_profile_id,
        fallback_model_id=excluded.fallback_model_id,role_routing_map=excluded.role_routing_map,debate_depth=excluded.debate_depth,
        report_structure=excluded.report_structure,auto_apply_drawings=excluded.auto_apply_drawings,
        inject_personal_playbook=excluded.inject_personal_playbook,analysis_configured=excluded.analysis_configured,
        revision=user_ai_preferences.revision+1,updated_at=now()""",
        (owner_uuid(owner), prefs.routingMode, primary.profileId if primary else None, primary.model if primary else None,
         fallback.profileId if fallback else None, fallback.model if fallback else None,
         Jsonb({role: choice.model_dump(mode="json") for role, choice in prefs.roles.items()}),
         prefs.debateDepth, prefs.reportStructure, prefs.autoApplyDrawings, prefs.injectPersonalPlaybook, prefs.analysisConfigured))
    return preferences_for(conn, owner)


def update_preferences(owner, prefs):
    with connection(owner, write=True) as conn:
        if preferences_for(conn, owner).revision != prefs.revision:
            raise Conflict("AI preferences changed on another device")
        if prefs.primary and prefs.fallback and prefs.primary.profileId == prefs.fallback.profileId:
            raise ValueError("Primary and fallback must use different profiles")
        for choice in (prefs.primary, prefs.fallback, *prefs.roles.values()):
            if choice:
                row = require_profile(conn, owner, choice.profileId)
                if choice.model not in {model["id"] for model in row["available_models"]}:
                    raise ValueError("Select a model belonging to its profile")
        result = write_preferences(conn, owner, prefs)
    publish(owner)
    return result


def routing(owner, role, *, backup_only=False):
    if not available():
        return Preferences(), None, None
    with connection(owner) as conn:
        prefs = preferences_for(conn, owner)
        choice = (prefs.roles.get(role) if prefs.routingMode == "ROLE_BASED" else None) or prefs.primary
        fallback = prefs.fallback
        if backup_only:
            choice, fallback = (fallback if choice and fallback and fallback.profileId != choice.profileId else None), None
        if not choice:
            return prefs, None, None
        first = require_profile(conn, owner, choice.profileId)
        second = require_profile(conn, owner, fallback.profileId) if fallback and fallback.profileId != choice.profileId else None
    def prepare(row, pick):
        return summary(row, prefs) | secrets_for(owner, row) | {"model": pick.model}
    return prefs, prepare(first, choice), prepare(second, fallback) if second else None


def runtime(owner, role=None, *, backup_only=False):
    from app.services.llm_router import UniversalLLMRouter

    prefs, first, second = routing(owner, role, backup_only=backup_only)
    return prefs, UniversalLLMRouter(first, second) if first else None


def health(owner, id_, revision, result):
    result = result | {"checkedAt": int(datetime.now(UTC).timestamp() * 1000)}
    with connection(owner, write=True) as conn:
        saved = conn.execute("""UPDATE user_llm_profiles
            SET health_status=%s || CASE WHEN health_status ? 'research' THEN jsonb_build_object('research',health_status->'research')
                ELSE '{}'::jsonb END,last_latency_ms=%s,supports_tool_calling=%s
            WHERE user_id=%s AND profile_id=%s AND revision=%s""",
            (Jsonb(result), result.get("latencyMs"), result.get("supportsToolCalling"), owner_uuid(owner), id_, revision)).rowcount
    if not saved:
        raise Conflict("Profile changed while the test was running")
    publish(owner)
    return result


def research_health(owner, id_, revision, result):
    checked = int(datetime.now(UTC).timestamp() * 1000)
    result = result | {"checkedAt": checked, "expiresAt": checked + 30*86_400_000, "profileRevision": revision}
    with connection(owner, write=True) as conn:
        saved = conn.execute("""UPDATE user_llm_profiles SET health_status=jsonb_set(COALESCE(health_status,'{}'),'{research}',%s)
            WHERE user_id=%s AND profile_id=%s AND revision=%s""",
            (Jsonb(result), owner_uuid(owner), id_, revision)).rowcount
    if not saved:
        raise Conflict("Profile changed while the research test was running")
    publish(owner)
    return result
