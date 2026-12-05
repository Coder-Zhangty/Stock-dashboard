"""Transactional producers and Redis Streams delivery for Autopilot."""
import asyncio
from hashlib import sha256
import logging
from sqlite3 import OperationalError
from time import time
from uuid import uuid4

from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError, ResponseError

from app.core.config import settings
from app.core.database import get_db
from app.schemas.autopilot_daemon import DaemonEvent

STREAM = "trade:autopilot:events:v1"
GROUP = "autopilot-daemon"
LOG = logging.getLogger(__name__)


def now_ms():
    return int(time() * 1000)


def enqueue(conn, kind, key, stamp, data, *, market=None, symbol=None, owner=None):
    if not settings.autopilot_enabled:
        return
    identity = sha256(f"{kind}:{owner or ''}:{market or ''}:{symbol or ''}:{key}".encode()).hexdigest()
    event = DaemonEvent(id=identity, kind=kind, market=market, symbol=symbol, owner=owner, occurred_at=stamp, data=data)
    conn.execute("INSERT OR IGNORE INTO autopilot_event_outbox(id,payload,occurred_at) VALUES(?,?,?)",
                 (event.id, event.model_dump_json(), stamp))


def emit(kind, key, stamp, data, **scope):
    if settings.autopilot_enabled:
        with get_db() as conn:
            enqueue(conn, kind, key, stamp, data, **scope)


def pending():
    with get_db() as conn:
        return conn.execute("SELECT id,payload FROM autopilot_event_outbox WHERE sent_at IS NULL ORDER BY occurred_at,id LIMIT 80").fetchall()


def sent(ids):
    with get_db() as conn:
        conn.executemany("UPDATE autopilot_event_outbox SET sent_at=? WHERE id=?", [(now_ms(), key) for key in ids])


def was_processed(key):
    with get_db() as conn:
        return conn.execute("SELECT 1 FROM autopilot_event_receipts WHERE event_id=?", (key,)).fetchone() is not None


def record_receipt(key):
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO autopilot_event_receipts VALUES(?,?)", (key, now_ms()))


async def relay(client):
    rows = await asyncio.to_thread(pending)
    if rows:
        pipe = client.pipeline(transaction=False)
        for row in rows:
            pipe.xadd(STREAM, {"payload": row["payload"]})
        await pipe.execute()
        await asyncio.to_thread(sent, [row["id"] for row in rows])


async def consume(client, member, dispatch):
    _, reclaimed, *_ = await client.xautoclaim(STREAM, GROUP, member, 180_000, "0-0", count=16)
    batches = [] if reclaimed else await client.xreadgroup(GROUP, member, {STREAM: ">"}, count=16, block=500)
    items = reclaimed or [item for _, batch in batches for item in batch]

    async def handle(stream_id, value):
        try:
            event = DaemonEvent.model_validate_json(value["payload"])
        except (ValueError, KeyError, TypeError):
            LOG.warning("Discarding malformed Autopilot event %s", stream_id)
        else:
            try:
                if not await asyncio.to_thread(was_processed, event.id):
                    async with asyncio.timeout(90):
                        await dispatch(event)
                    await asyncio.to_thread(record_receipt, event.id)
            except (RuntimeError, TimeoutError, OSError, ValueError, OperationalError, HTTPException) as exc:
                LOG.warning("Autopilot event %s will retry: %s", event.id, type(exc).__name__)
                return
        async with client.pipeline(transaction=True) as pipe:
            pipe.xack(STREAM, GROUP, stream_id)
            pipe.xdel(STREAM, stream_id)
            await pipe.execute()

    await asyncio.gather(*(handle(*item) for item in items))


async def run(dispatch):
    if not settings.autopilot_events_redis_url:
        return
    member = f"daemon-{uuid4().hex}"
    async def loop_relay(client):
        while True:
            try:
                await relay(client)
                await asyncio.sleep(.25)
            except (RedisError, OperationalError):
                await asyncio.sleep(2)

    async with Redis.from_url(settings.autopilot_events_redis_url, decode_responses=True, socket_connect_timeout=2,
                              socket_timeout=5) as client:
        pump = asyncio.create_task(loop_relay(client))
        try:
            while True:
                try:
                    await client.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
                except ResponseError as exc:
                    if "BUSYGROUP" not in str(exc):
                        LOG.warning("Autopilot stream consumer initialization failed: %s", type(exc).__name__)
                        await asyncio.sleep(2)
                        continue
                except RedisError:
                    await asyncio.sleep(2)
                    continue
                try:
                    while True:
                        await consume(client, member, dispatch)
                except RedisError:
                    await asyncio.sleep(2)
        finally:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
