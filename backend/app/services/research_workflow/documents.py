"""Private research document locations with reproducible keyword search."""
import asyncio
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
import json
import os
import re
import subprocess
import sys
from uuid import UUID, uuid4

from app.core.config import settings
from app.core.database import ensure_storage, get_db
from app.services import knowledge_store, research_center_finance as finance
from app.services.research_workflow import document_vectors, store

PARSER = Path(__file__).resolve().parents[3] / "scripts" / "research_document_parser.py"
MAX_BYTES = 8_000_000


def owned(owner, item):
    with get_db() as conn:
        row = conn.execute("SELECT id,name,file_path FROM library_items WHERE owner_id=? AND id=? AND kind='file'",
                           (owner, item)).fetchone()
    if not row or not row["file_path"]:
        raise LookupError
    return row


def read_blob(row):
    _, uploads = ensure_storage()
    candidate = Path(row["file_path"])
    try:
        file = candidate.resolve(strict=True)
    except OSError as exc:
        raise LookupError from exc
    root = uploads.resolve()
    if candidate.is_symlink() or file.parent != root or file.stem != row["id"] or not file.is_file():
        raise LookupError
    descriptor = os.open(file, os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as stream:
        data = stream.read(MAX_BYTES+1)
    if len(data) > MAX_BYTES:
        raise ValueError("document_too_large_to_index")
    return data, file.suffix.lower()


def ocr_enabled():
    binary = Path(settings.research_document_ocr_executable)
    return ("research_library_ocr" in finance.features() and binary.is_absolute() and binary.is_file()
            and bool(re.fullmatch(r"[a-z][a-z_]{1,15}(?:\+[a-z][a-z_]{1,15}){0,2}", settings.research_document_ocr_languages))
            and find_spec("pypdfium2") is not None and find_spec("PIL") is not None)


def parse_blob(content, extension, mode):
    args = [sys.executable, "-I", str(PARSER), extension]
    if mode == "ocr":
        if extension != ".pdf" or not ocr_enabled():
            raise ValueError("document_ocr_unavailable")
        args.extend([settings.research_document_ocr_executable, settings.research_document_ocr_languages])
    # Retain only OS startup variables; the parser has no need for service configuration.
    environment = {key: value for key, value in os.environ.items() if key.upper() in
                   {"SYSTEMROOT", "WINDIR", "TMP", "TEMP", "TMPDIR", "LANG", "LC_ALL"}}
    try:
        result = subprocess.run(args, input=content, capture_output=True, timeout=70 if mode == "ocr" else 18,
                                check=True, env=environment)
        parsed = json.loads(result.stdout)
    except (subprocess.SubprocessError, ValueError) as exc:
        raise ValueError("document_parse_failed") from exc
    if mode == "ocr" and parsed["extraction"] != "ocr":
        raise ValueError("document_ocr_no_text")
    return parsed


def lock_item(conn, owner, item):
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 151719))", (f"{owner}:{item}",))


def read_status(conn, owner, item, version):
    current = conn.execute("""SELECT version,status,indexed_at,extraction,embedding_model FROM research_workflow.library_versions
        WHERE owner_id=%s AND item_id=%s AND version=%s""", (owner, item, version)).fetchone()
    job = conn.execute("""SELECT r.state,r.error,r.mode,q.generation FROM research_workflow.document_index_requests r
        LEFT JOIN research_workflow.document_index_queue q USING(owner_id,item_id,attempt_id)
        WHERE r.owner_id=%s AND r.item_id=%s AND r.content_sha256=%s""", (owner, item, version)).fetchone()
    output = current or {"status": "not_indexed"}
    key = output.pop("embedding_model", None)
    output["embedding_present"] = key is not None
    output["embedding_ready"] = key is not None and key == document_vectors.identity(document_vectors.model())
    if job:
        state = ("processing" if job["generation"] else "queued") if job["state"] == "pending" else job["state"]
        output = {**output, "index_state": state, "index_mode": job["mode"], "index_error": job["error"]}
    return output


def index(owner, item, mode="text", expected_version=None):
    blob, extension = read_blob(owned(owner, item))
    version = sha256(blob).hexdigest()
    if mode == "ocr" and (extension != ".pdf" or not ocr_enabled()):
        raise ValueError("document_ocr_unavailable")
    embedding_model = None
    if mode == "embedding":
        embedding_model = document_vectors.identity(document_vectors.model())
        if not embedding_model or version != expected_version:
            raise store.Conflict
    with store.connection() as conn:
        store.set_owner(conn, owner)
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 151720))", (owner,))
        lock_item(conn, owner, item)
        if sha256(read_blob(owned(owner, item))[0]).hexdigest() != version:
            raise store.Conflict
        existing = read_status(conn, owner, item, version)
        if existing.get("index_state") in {"queued", "processing"}:
            return existing
        if mode == "embedding":
            if existing["status"] not in {"ready", "partial"}:
                raise store.Conflict
            if existing["embedding_ready"]:
                return existing
        elif existing.get("version") and (mode == "text" or existing["extraction"] == "ocr"):
            return existing
        if conn.execute("SELECT count(*) AS count FROM research_workflow.document_index_queue WHERE owner_id=%s",
                        (owner,)).fetchone()["count"] >= 2:
            raise store.QuotaExceeded
        conn.execute("DELETE FROM research_workflow.document_index_requests WHERE owner_id=%s AND item_id=%s", (owner, item))
        attempt = uuid4()
        conn.execute("""INSERT INTO research_workflow.document_index_requests
            (owner_id,item_id,attempt_id,content_sha256,mode,embedding_model)
            VALUES(%s,%s,%s,%s,%s,%s)""", (owner, item, attempt, version, mode, embedding_model))
        conn.execute("""INSERT INTO research_workflow.document_index_queue(owner_id,item_id,attempt_id)
            VALUES(%s,%s,%s)""", (owner, item, attempt))
        return read_status(conn, owner, item, version)


def claim_index():
    with store.connection() as conn:
        return conn.execute("""WITH due AS (
            SELECT attempt_id FROM research_workflow.document_index_queue WHERE available_at<=now()
            ORDER BY available_at,attempt_id LIMIT 1 FOR UPDATE SKIP LOCKED
        ) UPDATE research_workflow.document_index_queue q SET generation=generation+1,available_at=now()+interval '120 seconds'
          FROM due WHERE q.attempt_id=due.attempt_id RETURNING q.*""").fetchone()


def request_details(job):
    with store.connection() as conn:
        store.set_owner(conn, job["owner_id"])
        return conn.execute("""SELECT mode,content_sha256,embedding_model FROM research_workflow.document_index_requests
            WHERE owner_id=%s AND attempt_id=%s""", (job["owner_id"], job["attempt_id"])).fetchone()


def embedding_payload(owner, item, version, key):
    config = document_vectors.model()
    if key != document_vectors.identity(config):
        raise ValueError("document_embedding_model_changed")
    with store.connection() as conn:
        store.set_owner(conn, owner)
        rows = conn.execute("""SELECT locator_id,body FROM research_workflow.library_chunks
            WHERE owner_id=%s AND item_id=%s AND version=%s ORDER BY locator_id LIMIT %s""",
                            (owner, item, version, document_vectors.MAX_CHUNKS + 1)).fetchall()
    vectors = document_vectors.encode(config, [row["body"] for row in rows])
    return [(row["locator_id"], vector) for row, vector in zip(rows, vectors, strict=True)]


def finish_index(job, parsed=None, *, embeddings=None, code=None):
    owner, item = job["owner_id"], job["item_id"]
    with store.connection() as conn:
        store.set_owner(conn, owner)
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 151720))", (owner,))
        lock_item(conn, owner, item)
        request = conn.execute("""SELECT r.content_sha256,r.embedding_model FROM research_workflow.document_index_queue q
            JOIN research_workflow.document_index_requests r USING(owner_id,item_id,attempt_id)
            WHERE q.owner_id=%s AND q.attempt_id=%s AND q.generation=%s AND q.available_at>now() FOR UPDATE OF q""",
                               (owner, job["attempt_id"], job["generation"])).fetchone()
        if not request:
            return
        version = request["content_sha256"]
        if parsed is not None or embeddings is not None:
            try:
                original = owned(owner, item)
                if sha256(read_blob(original)[0]).hexdigest() != version:
                    code = "original_changed"
            except (LookupError, OSError, ValueError):
                code = "original_changed"
        if embeddings is not None and code is None:
            key = request["embedding_model"]
            if not key or key != document_vectors.identity(document_vectors.model()):
                code = "document_embedding_model_changed"
            else:
                with conn.cursor() as cursor:
                    cursor.executemany("""UPDATE research_workflow.library_chunks SET embedding=%s
                        WHERE owner_id=%s AND item_id=%s AND version=%s AND locator_id=%s""",
                        [(vector, owner, item, version, locator) for locator, vector in embeddings])
                    if cursor.rowcount != len(embeddings):
                        raise store.Conflict
                conn.execute("""UPDATE research_workflow.library_versions SET embedding_model=%s
                    WHERE owner_id=%s AND item_id=%s AND version=%s""", (key, owner, item, version))
        if parsed is not None and code is None:
            conn.execute("DELETE FROM research_workflow.library_versions WHERE owner_id=%s AND item_id=%s", (owner, item))
            count = conn.execute("""SELECT count(*) AS count FROM research_workflow.library_versions WHERE owner_id=%s""",
                                 (owner,)).fetchone()["count"]
            if count >= 100:
                code = "document_index_limit"
            else:
                conn.execute("""INSERT INTO research_workflow.library_versions(owner_id,item_id,version,status,name,extraction)
                    VALUES(%s,%s,%s,%s,%s,%s)""", (owner, item, version, parsed["status"], original["name"], parsed["extraction"]))
                with conn.cursor() as cursor:
                    cursor.executemany("""INSERT INTO research_workflow.library_chunks
                        (owner_id,item_id,version,locator_id,label,body,terms,extraction,confidence,start_offset,end_offset)
                        VALUES(%s,%s,%s,%s,%s,%s,to_tsvector('simple',%s),%s,%s,%s,%s)""",
                        [(owner, item, version, uuid4(), entry["label"], entry["body"],
                          " ".join(knowledge_store.words(entry["body"])), entry["extraction"], entry["confidence"],
                          entry["start_offset"], entry["end_offset"]) for entry in parsed["chunks"]])
        conn.execute("""UPDATE research_workflow.document_index_requests SET state=%s,error=%s
            WHERE owner_id=%s AND attempt_id=%s""", ("failed" if code else "complete", code, owner, job["attempt_id"]))
        conn.execute("DELETE FROM research_workflow.document_index_queue WHERE attempt_id=%s", (job["attempt_id"],))


def process_index(job, active_account):
    details = request_details(job)
    if not details:
        return
    owner, item = job["owner_id"], job["item_id"]
    if job["generation"] > 2 or not active_account(owner):
        finish_index(job, code="document_index_interrupted")
        return
    try:
        content, extension = read_blob(owned(owner, item))
        if sha256(content).hexdigest() != details["content_sha256"]:
            raise ValueError("original_changed")
        is_embedding = details["mode"] == "embedding"
        if is_embedding:
            result = embedding_payload(owner, item, details["content_sha256"], details["embedding_model"])
        else:
            result = parse_blob(content, extension, details["mode"])
    except (LookupError, OSError, ValueError):
        finish_index(job, code="document_index_failed")
        return
    if active_account(owner):
        if is_embedding:
            finish_index(job, embeddings=result)
        else:
            finish_index(job, result)
    else:
        finish_index(job, code="document_index_interrupted")


async def work_index(active_account):
    while True:
        try:
            job = await asyncio.to_thread(claim_index)
            if job:
                await asyncio.to_thread(process_index, job, active_account)
                continue
        except (store.Unavailable, store.Conflict):
            pass
        await asyncio.sleep(1)


def status(owner, item):
    blob, _ = read_blob(owned(owner, item))
    with store.connection() as conn:
        store.set_owner(conn, owner)
        return read_status(conn, owner, item, sha256(blob).hexdigest())


def search(owner, item, query, *, use_vectors=False):
    state = status(owner, item)
    version = state.get("version")
    terms = knowledge_store.query_terms(query)
    if not version:
        return []
    config = document_vectors.model() if use_vectors and state["embedding_ready"] else None
    if config:
        vector = document_vectors.encode(config, [query], query=True)[0]
        if status(owner, item).get("version") != version:
            raise store.Conflict
    else:
        vector = None
    with store.connection() as conn:
        store.set_owner(conn, owner)
        keywords = conn.execute("""WITH query AS (SELECT to_tsquery('simple',%s) AS words)
             SELECT locator_id,label,version,extraction,confidence,left(body,420) AS preview
            FROM research_workflow.library_chunks CROSS JOIN query
            WHERE owner_id=%s AND item_id=%s AND version=%s AND terms@@words ORDER BY ts_rank_cd(terms,words) DESC,locator_id LIMIT 40
        """, (" | ".join(terms), owner, item, version)).fetchall() if terms else []
        if vector is None or config != document_vectors.model():
            return keywords
        candidates = conn.execute("""SELECT locator_id,label,version,c.extraction,confidence,left(body,420) AS preview,embedding
            FROM research_workflow.library_chunks c JOIN research_workflow.library_versions v USING(owner_id,item_id,version)
            WHERE owner_id=%s AND item_id=%s AND version=%s AND v.embedding_model=%s AND c.embedding IS NOT NULL
            ORDER BY locator_id LIMIT %s""",
            (owner, item, version, document_vectors.identity(config), document_vectors.MAX_CHUNKS)).fetchall()
        return document_vectors.hybrid(keywords, candidates, vector)


def locate(owner, item, locator: UUID):
    version = status(owner, item).get("version")
    with store.connection() as conn:
        store.set_owner(conn, owner)
        row = conn.execute("""SELECT locator_id,label,body,version,extraction,confidence,start_offset,end_offset
            FROM research_workflow.library_chunks
            WHERE owner_id=%s AND item_id=%s AND version=%s AND locator_id=%s""", (owner, item, version, locator)).fetchone()
        if not row:
            raise LookupError
        return row


def unindex(owner, item):
    owned(owner, item)
    with store.connection() as conn:
        store.set_owner(conn, owner)
        lock_item(conn, owner, item)
        conn.execute("DELETE FROM research_workflow.document_index_requests WHERE owner_id=%s AND item_id=%s", (owner, item))
        conn.execute("DELETE FROM research_workflow.library_versions WHERE owner_id=%s AND item_id=%s", (owner, item))


def remove_embeddings(owner, item):
    owned(owner, item)
    with store.connection() as conn:
        store.set_owner(conn, owner)
        lock_item(conn, owner, item)
        conn.execute("""DELETE FROM research_workflow.document_index_requests
            WHERE owner_id=%s AND item_id=%s AND mode='embedding'""", (owner, item))
        conn.execute("""UPDATE research_workflow.library_versions SET embedding_model=NULL
            WHERE owner_id=%s AND item_id=%s AND embedding_model IS NOT NULL""", (owner, item))
        conn.execute("""UPDATE research_workflow.library_chunks SET embedding=NULL
            WHERE owner_id=%s AND item_id=%s AND embedding IS NOT NULL""", (owner, item))


def selected_chunks(owner, item, version, locators):
    if status(owner, item).get("version") != version:
        raise store.Conflict
    with store.connection() as conn:
        store.set_owner(conn, owner)
        rows = conn.execute("""SELECT locator_id,label,body FROM research_workflow.library_chunks
            WHERE owner_id=%s AND item_id=%s AND version=%s AND locator_id=ANY(%s)""",
                            (owner, item, version, locators)).fetchall()
    if len(rows) != len(locators):
        raise LookupError
    index = {row["locator_id"]: row for row in rows}
    return [index[key] for key in locators]


def reserve_answer(owner, item, version, attempt):
    with store.connection() as conn:
        store.set_owner(conn, owner)
        current = conn.execute("""SELECT 1 FROM research_workflow.library_versions
            WHERE owner_id=%s AND item_id=%s AND version=%s FOR KEY SHARE""", (owner, item, version)).fetchone()
        if not current:
            raise store.Conflict
        row = conn.execute("""INSERT INTO research_workflow.document_answer_attempts(owner_id,item_id,version,attempt_id)
            VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING attempt_id""", (owner, item, version, attempt)).fetchone()
        if not row:
            raise store.Conflict
