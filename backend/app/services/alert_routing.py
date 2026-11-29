"""Presence heartbeats and a durable mobile notification outbox."""
import asyncio
import json
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

import httpx
import jwt
from fastapi import HTTPException

from app.core.config import settings
from app.core.database import get_db
from app.core.secrets import SecretsManager
from app.services.device_sessions import now
from app.services.mobile_push import MobilePush
from app.services.sync_journal import now_ms

PRESENCE_TTL_MS = 35_000
FOREGROUND_GRACE_MS = 10_000
ALERT_WINDOW_MS = 15 * 60_000


def heartbeat(user, connection_id, foreground, ip_address):
    stamp = now_ms()
    iso_now = now().isoformat()
    with get_db() as conn:
        row = conn.execute(
            """UPDATE user_sessions SET last_seen_at=?,ip_address=COALESCE(?,ip_address)
               WHERE id=? AND user_id=? AND revoked_at IS NULL AND expires_at>? RETURNING platform""",
            (iso_now, ip_address, user.session_id, user.id, iso_now),
        ).fetchone()
        if row is None:
            return None
        foreground = foreground and row["platform"] in {"WEB", "DESKTOP"}
        conn.execute("DELETE FROM device_presence WHERE expires_at<=?", (stamp,))
        conn.execute(
            """INSERT INTO device_presence VALUES(?,?,?,?) ON CONFLICT(connection_id)
               DO UPDATE SET foreground=excluded.foreground,expires_at=excluded.expires_at""",
            (connection_id, user.session_id, foreground, stamp + PRESENCE_TTL_MS),
        )
    return foreground


def close(connection_id):
    with get_db() as conn:
        conn.execute("DELETE FROM device_presence WHERE connection_id=?", (connection_id,))


def register_push(user, channel, token):
    with get_db() as conn:
        row = conn.execute("SELECT platform FROM user_sessions WHERE id=? AND user_id=? AND revoked_at IS NULL",
                           (user.session_id, user.id)).fetchone()
        if not row:
            raise HTTPException(401, "Device session is unavailable.")
        if channel and channel not in {"IOS": {"APNS"}, "ANDROID": {"FCM", "ANDROID_VENDOR"}}.get(row["platform"], set()):
            raise HTTPException(422, "Push channel does not match the device platform.")
        encrypted = SecretsManager(settings).encrypt(token) if token else None
        conn.execute("UPDATE user_sessions SET push_channel=?,push_token_enc=? WHERE id=?", (channel, encrypted, user.session_id))


def _foreground(conn, owner, stamp):
    return conn.execute(
        """SELECT 1 FROM device_presence p JOIN user_sessions s ON s.id=p.session_id
           WHERE s.user_id=? AND s.revoked_at IS NULL AND s.expires_at>? AND p.foreground=1 AND p.expires_at>? LIMIT 1""",
        (owner, now().isoformat(), stamp),
    ).fetchone() is not None


def enqueue(conn, owner, event_id):
    stamp = now_ms()
    delay = FOREGROUND_GRACE_MS if _foreground(conn, owner, stamp) else 0
    conn.execute("INSERT OR IGNORE INTO alert_notifications(event_id,user_id,next_at) VALUES(?,?,?)",
                 (event_id, owner, stamp + delay))


def notification(raw):
    data = json.loads(raw)
    query = {key: data[key] for key in ("symbol", "market", "timeframe", "alert_id", "bar_timestamp", "event_id")}
    return {"type": "ALERT_TRIGGERED", "title": data["condition_name"],
            "message": data["custom_message"], "deep_link": f"app://chart?{urlencode(query)}", **query}


def waiting(owner):
    with get_db() as conn:
        rows = conn.execute(
            """SELECT e.payload_json FROM alert_notifications n JOIN workspace_alert_events e ON e.id=n.event_id
               JOIN workspace_alerts a ON a.id=e.alert_id AND a.enabled=1
               WHERE n.user_id=? AND n.state='waiting' AND n.next_at>? ORDER BY n.next_at LIMIT 50""",
            (owner, now_ms()),
        ).fetchall()
    return [notification(row[0]) for row in rows]


def acknowledge(user, connection_id, event_id):
    with get_db() as conn:
        conn.execute(
            """UPDATE alert_notifications SET state='foreground',lease=NULL
               WHERE user_id=? AND event_id=? AND state='waiting'
                 AND EXISTS (SELECT 1 FROM device_presence WHERE connection_id=? AND session_id=? AND foreground=1 AND expires_at>?)""",
            (user.id, event_id, connection_id, user.session_id, now_ms()),
        )


def _claim():
    stamp, lease = now_ms(), uuid4().hex
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM alert_notifications WHERE next_at<? AND state IN ('waiting','sending')",
                     (stamp - ALERT_WINDOW_MS,))
        return conn.execute(
            """UPDATE alert_notifications SET state='sending',lease=?,next_at=?
               WHERE event_id IN (SELECT n.event_id FROM alert_notifications n
                 JOIN workspace_alert_events e ON e.id=n.event_id JOIN workspace_alerts a ON a.id=e.alert_id
                 WHERE n.state IN ('waiting','sending') AND n.next_at<=? AND a.enabled=1 ORDER BY n.next_at LIMIT 8)
               RETURNING *""", (lease, stamp + 60_000, stamp),
        ).fetchall()


async def _deliver(client, job, provider=None):
    with get_db() as conn:
        payload = conn.execute(
            """SELECT e.payload_json FROM workspace_alert_events e JOIN workspace_alerts a ON a.id=e.alert_id AND a.enabled=1
               JOIN alert_notifications n ON n.event_id=e.id WHERE e.id=? AND n.lease=?""",
            (job["event_id"], job["lease"]),
        ).fetchone()
        targets = conn.execute(
            """SELECT id,push_channel,push_token_enc FROM user_sessions WHERE user_id=? AND revoked_at IS NULL
               AND expires_at>? AND push_token_enc IS NOT NULL LIMIT 50""", (job["user_id"], now().isoformat()),
        ).fetchall()
    if payload is None:
        return
    delivered = set(json.loads(job["delivered_json"]))
    channels = {"APNS": settings.alert_apns_gateway, "FCM": settings.alert_fcm_gateway,
                "ANDROID_VENDOR": settings.alert_android_gateway}
    notice = notification(payload[0])
    secrets = SecretsManager(settings)
    provider = provider or MobilePush(client)

    async def send(target):
        channel = target["push_channel"]
        endpoint = channels.get(channel)
        try:
            token = secrets.decrypt(target["push_token_enc"])
            if endpoint:
                if urlsplit(endpoint).scheme != "https" or not settings.alert_push_gateway_token:
                    return target["id"], "unavailable"
                response = await client.post(endpoint, json=notice | {"token": token, "channel": channel},
                                             headers={"Authorization": f"Bearer {settings.alert_push_gateway_token}",
                                                      "Idempotency-Key": f'{job["event_id"]}:{target["id"]}'})
                if response.status_code in {404, 410}:
                    state = "invalid"
                elif response.is_success:
                    state = "delivered"
                else:
                    state = "retry" if response.status_code in {408, 429} or response.status_code >= 500 else "unavailable"
            elif channel == "APNS":
                state = await provider.apns(token, notice)
            elif channel == "FCM":
                state = await provider.fcm(token, notice)
            else:
                state = "unavailable"
            if state == "invalid":
                with get_db() as conn:
                    conn.execute("UPDATE user_sessions SET push_token_enc=NULL,push_channel=NULL WHERE id=? AND push_token_enc=?",
                                 (target["id"], target["push_token_enc"]))
            return target["id"], state
        except httpx.HTTPError:
            return target["id"], "retry"
        except (jwt.PyJWTError, OSError, KeyError, TypeError, ValueError):
            return target["id"], "unavailable"

    outcomes = await asyncio.gather(*(send(target) for target in targets if target["id"] not in delivered))
    delivered.update(device for device, state in outcomes if state == "delivered")
    attempts = job["attempts"] + 1
    retry = attempts < 5 and any(state == "retry" for _, state in outcomes)
    state = "waiting" if retry else "mobile" if delivered else "undelivered"
    with get_db() as conn:
        conn.execute("UPDATE alert_notifications SET state=?,attempts=?,next_at=?,lease=NULL,delivered_json=? WHERE event_id=? AND lease=?",
                     (state, attempts, now_ms() + 5_000 * 2 ** attempts, json.dumps(sorted(delivered)), job["event_id"], job["lease"]))


async def dispatch():
    jobs = await asyncio.to_thread(_claim)
    if jobs:
        async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False, http2=True,
                                     limits=httpx.Limits(max_connections=16)) as client:
            provider = MobilePush(client)
            await asyncio.gather(*(_deliver(client, job, provider) for job in jobs))
