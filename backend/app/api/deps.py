"""Resolve access tokens to a live account and device session."""
import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

import jwt
from fastapi import HTTPException, Request, WebSocketDisconnect
from starlette.requests import HTTPConnection

from app.core.config import settings
from app.core.database import get_db
from app.core.security import decode_access_token

Tier = Literal["FREE", "PRO", "ELITE"]


@dataclass(frozen=True)
class SessionUser:
    id: str
    name: str
    email: str
    role: str
    tier: Tier = "FREE"
    session_id: str | None = None


def user_from_row(row, session_id=None):
    tier = "ELITE" if row["role"] == "admin" else row["workspace_tier"]
    return SessionUser(row["id"], row["name"], row["email"], row["role"], tier, session_id)


def session_account(session_id: str, user_id: str | None = None) -> SessionUser | None:
    with get_db() as conn:
        row = conn.execute(
            """SELECT u.* FROM user_sessions s JOIN users u ON u.id=s.user_id
               WHERE s.id=? AND s.revoked_at IS NULL AND s.expires_at>?
                 AND u.status='active' AND u.deleted_at IS NULL""",
            (session_id, datetime.now(timezone.utc).isoformat()),
        ).fetchone()
    return user_from_row(row, session_id) if row and (user_id is None or row["id"] == user_id) else None


def access_user(connection: HTTPConnection, first_frame_token: str = "") -> SessionUser | None:
    authorization = connection.headers.get("authorization", "")
    scheme, _, bearer = authorization.partition(" ")
    header_access = connection.headers.get("x-trade-access-token", "") if (
        settings.auth_desktop_pkce_enabled or settings.auth_web_memory_enabled or settings.auth_native_pkce_enabled
    ) else ""
    if first_frame_token or header_access:
        token = first_frame_token or header_access
    elif not authorization:
        if settings.auth_desktop_pkce_enabled and connection.headers.get("x-trade-client") == "desktop":
            return None
        if settings.auth_web_memory_enabled:
            return None
        token = connection.cookies.get(settings.session_cookie_name)
    elif scheme.lower() == "bearer":
        token = bearer
    else:
        return None
    if not token or len(token) > 4096:
        return None
    try:
        claims = decode_access_token(settings, token)
    except jwt.InvalidTokenError:
        return None
    if claims.get("typ") != "access" or not all(isinstance(claims.get(key), str) for key in ("sid", "sub")):
        return None
    return session_account(claims["sid"], claims["sub"])


async def authenticate_socket(socket):
    """Called after accept; browser memory sessions authenticate in the first frame."""
    existing = await asyncio.to_thread(access_user, socket)
    if existing or not (settings.auth_web_memory_enabled or settings.auth_native_pkce_enabled):
        return existing, ""
    try:
        frame = await asyncio.wait_for(socket.receive(), timeout=5)
        if frame["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(frame["code"])
        raw = frame.get("bytes")
        if not raw or len(raw) > 8192:
            return None, ""
        payload = json.loads(raw)
        token = payload.get("token") if isinstance(payload, dict) and payload.get("type") == "AUTH" else None
        if not isinstance(token, str):
            return None, ""
    except (TimeoutError, ValueError):
        return None, ""
    return await asyncio.to_thread(access_user, socket, token), token


def get_optional_user(request: Request) -> SessionUser | None:
    return access_user(request)


def get_current_user(request: Request) -> SessionUser:
    user = access_user(request)
    if user is None:
        raise HTTPException(401, "Authentication required.")
    return user
