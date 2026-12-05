"""Owner-scoped encrypted memories and local feature vectors in pgvector."""
import asyncio
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
from hmac import digest
import json
from math import sqrt
from os import urandom
from pathlib import Path
import re
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag
from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb

from app.core.config import settings
from app.core.database import get_db
from app.services import knowledge_store

MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "004_autopilot_playbook.sql"
VERSION = "private-feature-v1"


def available():
    return bool(settings.knowledge_database_url and len(settings.autopilot_playbook_key) >= 32)


def migrate():
    if settings.knowledge_database_url:
        with knowledge_store.connection() as conn:
            conn.execute(MIGRATION.read_text("utf-8"))


def owner_key(owner, use):
    if not available():
        raise RuntimeError("Private Playbook storage is not configured")
    return digest(settings.autopilot_playbook_key.encode(), f"trade-playbook:{use}:{UUID(owner).hex}".encode(), "sha256")


def seal(owner, payload):
    nonce = urandom(12)
    raw = json.dumps(jsonable_encoder(payload), ensure_ascii=False, allow_nan=False).encode()
    return (nonce + AESGCM(owner_key(owner, "content")).encrypt(nonce, raw, UUID(owner).bytes)).hex()


def unseal(owner, value):
    raw = bytes.fromhex(value)
    try:
        return json.loads(AESGCM(owner_key(owner, "content")).decrypt(raw[:12], raw[12:], UUID(owner).bytes))
    except InvalidTag as exc:
        raise RuntimeError("Private Playbook data could not be decrypted") from exc


def conditions(text):
    """Extract supported natural-language constraints without treating prose as executable code."""
    text = text.casefold()
    outputs = {}
    volume = re.search(r"(?:量比|volume\s+ratio)[^\d]{0,16}(\d{1,2}(?:\.\d+)?)", text)
    earnings = re.search(r"(?:财报|earnings)[^\d]{0,12}(\d{1,2})\s*(?:日|天|days?)", text)
    ema = re.search(r"(?:ema|指数均线)\s*(\d{1,3})", text)
    if volume:
        outputs["min_vol_ratio"] = float(volume[1])
    if earnings and int(earnings[1]) > 0:
        outputs["avoid_earnings_days"] = int(earnings[1])
    if ema and any(word in text for word in ("站稳", "above", "站上")):
        outputs["above_ema"] = int(ema[1])
    if any(word in text for word in ("底背离", "bullish divergence")):
        outputs["requires_bullish_divergence"] = True
    return outputs


def vector(owner, title, text, context):
    # Key each feature with a per-owner secret. The database never receives text or raw embeddings.
    key = owner_key(owner, "index")
    words = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", f"{title} {title} {text}".casefold())
    tokens = []
    for word in words:
        if len(word) > 1 and "\u4e00" <= word[0] <= "\u9fff":
            tokens.extend(word[i:i + 2] for i in range(len(word) - 1))
        else:
            tokens.append(word)
    for field in ("market", "symbol", "structure", "volume_ratio", "fear_greed", "pe_percentile", "pb_percentile"):
        value = context.get(field)
        if value is None:
            continue
        if isinstance(value, (float, int)):
            value = int(value // (10 if field == "fear_greed" else .5 if field == "volume_ratio" else .2))
        tokens.extend([f"{field}={value}"] * 5)
    for pattern in context.get("patterns", []):
        tokens.extend([f"pattern={pattern}"] * 5)
    values = [0.0] * knowledge_store.DIMENSIONS
    for token, count in Counter(tokens).items():
        code = digest(key, token.encode(), "sha256")
        values[int.from_bytes(code[:4], "big") % len(values)] += sqrt(count) * (1 if code[4] & 1 else -1)
    if not any(values):
        return None
    return knowledge_store.vector_value(values)


@contextmanager
def connection(owner):
    with knowledge_store.connection() as conn:
        conn.execute("SELECT set_config('trade.playbook_owner', %s, true)", (str(UUID(owner)),))
        yield conn


def save(owner, kind, title, content, tags=None, context=None, origin=None, memory_id=None):
    context = context or {}
    payload = {"title": title, "content_markdown": content, "structured_conditions": tags or {},
               "market_context_snapshot": context}
    embedding = vector(owner, title, content, context)
    with connection(owner) as conn:
        row = conn.execute("""INSERT INTO personal_playbook_memories
            (memory_id,user_id,memory_type,sealed_payload,embedding,embedding_version,origin_id)
            VALUES(COALESCE(%s,gen_random_uuid()),%s,%s,%s,%s::vector,%s,%s)
            ON CONFLICT(user_id,memory_type,origin_id) DO UPDATE SET sealed_payload=excluded.sealed_payload,
                embedding=excluded.embedding,embedding_version=excluded.embedding_version,updated_at=now()
            RETURNING memory_id,created_at""", (memory_id, owner, kind, seal(owner, payload), embedding, VERSION, origin)).fetchone()
    return {"memory_id": str(row["memory_id"]), "memory_type": kind, "created_at": row["created_at"], **payload}


def read(owner, row):
    return {"memory_id": str(row["memory_id"]), "memory_type": row["memory_type"], "created_at": row["created_at"],
            "similarity": row.get("similarity"), **unseal(owner, row["sealed_payload"])}


def list_memories(owner, limit=60):
    owner_key(owner, "index")
    with connection(owner) as conn:
        return [read(owner, row) for row in conn.execute("""SELECT memory_id,memory_type,created_at,sealed_payload
            FROM personal_playbook_memories WHERE user_id=%s ORDER BY created_at DESC LIMIT %s""", (owner, limit))]


def delete(owner, key):
    owner_key(owner, "index")
    with connection(owner) as conn:
        return conn.execute("DELETE FROM personal_playbook_memories WHERE user_id=%s AND memory_id=%s",
                            (owner, key)).rowcount == 1


def preferences(owner):
    if not available():
        return {}
    with connection(owner) as conn:
        row = conn.execute("""SELECT sealed_payload FROM personal_playbook_memories WHERE user_id=%s
            AND memory_type='PREFERENCE' AND origin_id='interaction-feedback'""", (owner,)).fetchone()
    return unseal(owner, row["sealed_payload"])["structured_conditions"] if row else {}


def match(owner, query, context, limit=5):
    if not available() or not (embedding := vector(owner, "", query, context)):
        return []
    with connection(owner) as conn:
        # Materialize only this owner's rows so ANN recall and tenant isolation don't depend on other owners' rows.
        rows = conn.execute("""WITH own AS MATERIALIZED (
            SELECT memory_id,memory_type,sealed_payload,embedding,created_at FROM personal_playbook_memories
            WHERE user_id=%s AND embedding_version=%s AND embedding IS NOT NULL
        ) SELECT *,1-(embedding <=> %s::vector) AS similarity FROM own
          WHERE embedding <=> %s::vector < 1
          ORDER BY embedding <=> %s::vector,created_at DESC LIMIT %s""",
            (owner, VERSION, embedding, embedding, embedding, limit))
        return [read(owner, row) for row in rows]


def contextualize(memory, current):
    tags, former = memory["structured_conditions"], memory["market_context_snapshot"]
    checks = []
    for name, limit, measured, valid in (
        ("MIN_VOLUME_RATIO", tags.get("min_vol_ratio"), current.get("volume_ratio"), lambda a, b: a >= b),
        ("EARNINGS_BUFFER", tags.get("avoid_earnings_days"), current.get("days_to_earnings"), lambda a, b: a > b),
        ("ABOVE_EMA", tags.get("above_ema"), current.get("close") - current["ema20"]
         if tags.get("above_ema") == 20 and current.get("ema20") is not None and current.get("close") is not None else None,
         lambda delta, _: delta >= 0),
        ("BULLISH_DIVERGENCE", tags.get("requires_bullish_divergence"), current.get("bullish_divergence"), lambda observed, _: observed),
    ):
        if limit is not None:
            checks.append({"condition": name, "expected": limit, "observed": measured,
                           "state": "UNAVAILABLE" if measured is None else "MATCH" if valid(measured, limit) else "CONFLICT"})
    return {"memory_id": memory["memory_id"], "memory_type": memory["memory_type"], "title": memory["title"],
            "checks": checks, "similarity": memory["similarity"], "historical": former,
            "current": {key: current.get(key) for key in ("volume_ratio", "fear_greed", "days_to_earnings", "structure")}}


async def matches(owner, query, context):
    return [contextualize(row, context) for row in await asyncio.to_thread(match, owner, query, context)]


def project_guardian(row):
    if not settings.knowledge_database_url:
        return
    entry = json.loads(row["entry_json"])
    with knowledge_store.connection() as conn:
        conn.execute("""INSERT INTO in_trade_thesis_guardians
            (guardian_id,user_id,position_id,symbol,entry_price,entry_thesis_snapshot,invalidation_price,
             invalidation_rules,guardian_status,last_evaluated_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(position_id) DO UPDATE SET entry_price=excluded.entry_price,
                entry_thesis_snapshot=excluded.entry_thesis_snapshot,invalidation_price=excluded.invalidation_price,
                guardian_status=excluded.guardian_status,last_evaluated_at=excluded.last_evaluated_at
            WHERE in_trade_thesis_guardians.guardian_status!='CLOSED'
               OR excluded.guardian_status='CLOSED'""", (row["position_id"], row["user_id"], row["position_id"], row["symbol"],
            row["basis"], Jsonb(entry), entry.get("stop"), Jsonb(["STRUCTURE", "ORDER_FLOW", "CROWDING"]),
            row["status"], row["last_evaluated_at"]))


def tag_trade(owner, position, kind, comments):
    with get_db() as conn:
        row = conn.execute("""SELECT * FROM autopilot_position_lifecycle
            WHERE user_id=? AND position_id=? AND closed_at IS NOT NULL AND archive_json IS NOT NULL""", (owner, position)).fetchone()
    if not row:
        raise LookupError("Completed journal entry not found")
    archive = json.loads(row["archive_json"])
    context = archive["entry"].get("features", {}) | {
        "symbol": row["symbol"], "market": row["market"], "return_pct": archive["return_pct"],
        "opened_at": row["opened_at"], "closed_at": row["closed_at"],
    }
    return save(owner, kind, f"{row['symbol']} · {kind}", comments or archive["comment"], context=context, origin=position)
