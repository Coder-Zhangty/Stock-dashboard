"""Independent, versioned storage for research data and short-lived query snapshots."""
import asyncio
from collections import OrderedDict
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
import json
import logging
from pathlib import Path
import sqlite3
from threading import Lock
from time import time
from uuid import uuid4
import zlib

import httpx

from app.core.database import _db_path
from app.schemas.research_center import Coverage

logger = logging.getLogger(__name__)
DAY = 86400
INIT_LOCK = Lock()
FUNDAMENTALS_LOCK = Lock()
FUNDAMENTALS = OrderedDict()


class ExpiredSnapshot(LookupError):
    pass


class NoDataset(LookupError):
    pass


@dataclass(frozen=True)
class Batch:
    data: dict | list | None
    coverage: Coverage
    id: str | None = None


def connect(path):
    conn = sqlite3.connect(path, timeout=3)
    conn.row_factory = sqlite3.Row
    return conn


@lru_cache(maxsize=8)
def storage(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(connect(path)) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS research_snapshots (
                id TEXT PRIMARY KEY, dataset TEXT NOT NULL, scope TEXT NOT NULL,
                fetched REAL NOT NULL, expires REAL NOT NULL, payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS research_snapshot_expiry ON research_snapshots(expires);
            CREATE TABLE IF NOT EXISTS dataset_refresh (
                dataset TEXT NOT NULL, scope TEXT NOT NULL, current_id TEXT, lease TEXT, locked_until REAL NOT NULL DEFAULT 0,
                retry_at REAL NOT NULL DEFAULT 0, issue TEXT, PRIMARY KEY(dataset, scope)
            );
            CREATE TABLE IF NOT EXISTS research_fundamentals (
                market TEXT NOT NULL, code TEXT NOT NULL, source_scope TEXT NOT NULL,
                as_of REAL NOT NULL, payload TEXT NOT NULL, PRIMARY KEY (market, code, source_scope)
            );
        """)
    return path


def db_path():
    with INIT_LOCK:
        return storage(Path(_db_path()).with_name("research-center.sqlite3"))


def read(dataset, scope):
    with closing(connect(db_path())) as conn:
        return conn.execute("""
            SELECT r.retry_at, r.issue, s.id, s.fetched, s.payload
            FROM dataset_refresh r LEFT JOIN research_snapshots s ON s.id=r.current_id AND s.expires>?
            WHERE r.dataset=? AND r.scope=?
        """, (time(), dataset, scope)).fetchone()


def claim(dataset, scope, seconds):
    token = uuid4().hex
    stamp = time()
    with closing(connect(db_path())) as conn, conn:
        row = conn.execute("""
            INSERT INTO dataset_refresh(dataset, scope, lease, locked_until)
            VALUES(?, ?, ?, ?)
            ON CONFLICT(dataset, scope) DO UPDATE SET lease=excluded.lease, locked_until=excluded.locked_until
              WHERE dataset_refresh.locked_until <= ? AND dataset_refresh.retry_at <= ?
            RETURNING lease
        """, (dataset, scope, token, stamp + seconds, stamp, stamp)).fetchone()
    return token if row else None


def finish(dataset, scope, token, payload, keep, issue=None):
    stamp = time()
    with closing(connect(db_path())) as conn, conn:
        row = conn.execute("""
            UPDATE dataset_refresh SET lease=NULL, locked_until=0, retry_at=?, issue=?
            WHERE dataset=? AND scope=? AND lease=? AND locked_until>?
            RETURNING current_id
        """, (stamp + 60 if issue else 0, issue, dataset, scope, token, stamp)).fetchone()
        if row is None:
            return
        if issue is None:
            key = uuid4().hex
            conn.execute("INSERT INTO research_snapshots VALUES (?, ?, ?, ?, ?, ?)",
                         (key, dataset, scope, stamp, stamp + keep, json.dumps(payload, ensure_ascii=False, allow_nan=False)))
            conn.execute("UPDATE dataset_refresh SET current_id=? WHERE dataset=? AND scope=?", (key, dataset, scope))
            conn.execute("DELETE FROM research_snapshots WHERE expires <= ?", (stamp,))


def save_snapshot(dataset, scope, payload, keep=900):
    stamp = time()
    key = uuid4().hex
    content = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    if dataset == "screen":
        content = zlib.compress(content.encode(), 1)
    with closing(connect(db_path())) as conn, conn:
        conn.execute("DELETE FROM research_snapshots WHERE expires <= ?", (stamp,))
        conn.execute("INSERT INTO research_snapshots VALUES (?, ?, ?, ?, ?, ?)",
                     (key, dataset, scope, stamp, stamp + keep, content))
    return key


def snapshot(key, dataset, scope):
    with closing(connect(db_path())) as conn:
        row = conn.execute(
            "SELECT * FROM research_snapshots WHERE id=? AND dataset=? AND scope=? AND expires>?",
            (key, dataset, scope, time()),
        ).fetchone()
    if row is None:
        raise ExpiredSnapshot("Refresh the research snapshot.")
    payload = row["payload"]
    return json.loads(zlib.decompress(payload) if isinstance(payload, bytes) else payload)


def has_snapshot(key, dataset, scope):
    with closing(connect(db_path())) as conn:
        return conn.execute(
            "SELECT 1 FROM research_snapshots WHERE id=? AND dataset=? AND scope=? AND expires>?",
            (key, dataset, scope, time()),
        ).fetchone() is not None


def save_fundamentals(market, code, source_scope, as_of, payload):
    with closing(connect(db_path())) as conn, conn:
        conn.execute("""
            INSERT INTO research_fundamentals VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(market, code, source_scope) DO UPDATE SET as_of=excluded.as_of, payload=excluded.payload
            WHERE excluded.as_of>=research_fundamentals.as_of
        """, (market, code, source_scope, as_of, json.dumps(payload, ensure_ascii=False, allow_nan=False)))


def fundamentals(source_scope, cutoff):
    path = db_path()
    key = (path, source_scope, int(cutoff) // 5)
    with FUNDAMENTALS_LOCK:
        if (cache := FUNDAMENTALS.get(key)) and cache[0] <= cutoff:
            return cache[1]
        with closing(connect(path)) as conn:
            data = {(row["market"], row["code"]): json.loads(row["payload"]) for row in conn.execute("""
                SELECT market, code, payload FROM research_fundamentals
                WHERE source_scope=? AND as_of BETWEEN ? AND ?
            """, (source_scope, cutoff - 3 * DAY, cutoff))}
        FUNDAMENTALS[key] = (cutoff, data)
        while len(FUNDAMENTALS) > 4:
            FUNDAMENTALS.popitem(last=False)
        return data


def missing(source, state="unsupported", reason="dataset_not_verified"):
    return Batch(None, Coverage(state=state, source=source, reason=reason))


def from_row(row, source, age):
    if row and row["id"]:
        fresh = time() - row["fetched"] < age
        payload = json.loads(row["payload"])
        state = ("ready" if payload else "no_data") if fresh else "stale"
        return Batch(payload, Coverage(state=state, source=source, reason=None if fresh else (row["issue"] or "refresh_pending"),
                                       data_as_of=datetime.fromtimestamp(row["fetched"], UTC)), row["id"])
    return missing(source, "unavailable", (row["issue"] if row else None) or "refresh_pending")


async def refresh(dataset, scope, source, age, loader, *, keep=2 * DAY, timeout=5):
    row = await asyncio.to_thread(read, dataset, scope)
    if row and (row["id"] and time() - row["fetched"] < age or row["retry_at"] > time()):
        return from_row(row, source, age)
    token = await asyncio.to_thread(claim, dataset, scope, timeout + 5)
    if token:
        try:
            async with asyncio.timeout(timeout):
                payload = await loader()
            await asyncio.to_thread(finish, dataset, scope, token, payload, keep)
        except NoDataset:
            await asyncio.to_thread(finish, dataset, scope, token, [], keep)
        except (TimeoutError, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            logger.info("Research source failed dataset=%s source=%s error=%s", dataset, source, type(exc).__name__)
            await asyncio.to_thread(finish, dataset, scope, token, None, keep, "source_unavailable")
        row = await asyncio.to_thread(read, dataset, scope)
    elif row is None or row["id"] is None:
        # Another process owns this initial fetch. Wait for its transaction, never start a duplicate.
        for _ in range(16):
            await asyncio.sleep(.2)
            row = await asyncio.to_thread(read, dataset, scope)
            if row and (row["id"] or row["issue"]):
                break
    return from_row(row, source, age)
