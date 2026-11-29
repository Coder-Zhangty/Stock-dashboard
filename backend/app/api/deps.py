"""Resolve access tokens to a live account and device session."""
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

import jwt
from fastapi import HTTPException, Request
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


def access_user(connection: HTTPConnection) -> SessionUser | None:
    authorization = connection.headers.get("authorization", "")
    scheme, _, bearer = authorization.partition(" ")
    if authorization and (scheme.lower() != "bearer" or not bearer or len(bearer) > 4096):
        return None
    token = bearer if authorization else connection.cookies.get(settings.session_cookie_name)
    if not token:
        return None
    try:
        claims = decode_access_token(settings, token)
    except jwt.InvalidTokenError:
        return None
    if claims.get("typ") != "access" or not all(isinstance(claims.get(key), str) for key in ("sid", "sub")):
        return None
    return session_account(claims["sid"], claims["sub"])


def get_optional_user(request: Request) -> SessionUser | None:
    return access_user(request)


def get_current_user(request: Request) -> SessionUser:
    user = access_user(request)
    if user is None:
        raise HTTPException(401, "Authentication required.")
    return user
