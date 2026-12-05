"""Cookie-based JWT access and opaque, one-use refresh credentials."""
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
from typing import Literal
from uuid import uuid4

from fastapi import Request, Response
import maxminddb
from pydantic import BaseModel, Field

from app.api.deps import SessionUser, user_from_row
from app.core.config import settings
from app.core.database import get_db
from app.core.security import create_access_token, create_session_token, hash_opaque_token

AUTH_PATH = "/api/auth"
NativePlatform = Literal["DESKTOP", "IOS", "ANDROID"]


class NativeDevice(BaseModel):
    platform: NativePlatform
    installation_id: str = Field(pattern=r"^[A-Za-z0-9_-]{16,90}$")
    device_name: str = Field(min_length=1, max_length=80, pattern=r"\S")


class TokenPair(BaseModel):
    token_type: Literal["Bearer"] = "Bearer"
    access_token: str
    refresh_token: str
    expires_in: int


def now():
    return datetime.now(timezone.utc)


def geo_regions(addresses):
    def find(address, reader):
        try:
            ip = ip_address(address)
        except ValueError:
            return None
        if ip.is_loopback:
            return "Loopback"
        if not ip.is_global:
            return "Local network"
        geo = reader.get(ip) if reader else None
        if geo:
            names = [geo.get("country", {}), *geo.get("subdivisions", [])]
            return " / ".join(item.get("names", {}).get("en") for item in names if item.get("names", {}).get("en")) or None
        return None

    if settings.auth_geoip_database:
        try:
            with maxminddb.open_database(settings.auth_geoip_database) as reader:
                return {address: find(address, reader) for address in addresses}
        except (OSError, ValueError, maxminddb.InvalidDatabaseError):
            pass
    return {address: find(address, None) for address in addresses}


def _cookie_options():
    return {"httponly": True, "secure": settings.session_cookie_secure, "samesite": settings.session_cookie_samesite}


def _issue(response: Response, user: SessionUser, secret: str, remaining: int, *, native=False):
    token = create_access_token(settings=settings, user_id=user.id, role=user.role, email=user.email, session_id=user.session_id)
    response.headers["Cache-Control"] = "no-store"
    access_seconds = min(remaining, settings.access_token_expire_minutes * 60)
    if native:
        return TokenPair(access_token=token, refresh_token=secret, expires_in=access_seconds)
    if settings.auth_web_memory_enabled:
        response.delete_cookie(settings.session_cookie_name, path="/", **_cookie_options())
    else:
        response.set_cookie(settings.session_cookie_name, token, path="/", max_age=access_seconds, **_cookie_options())
    response.set_cookie(settings.refresh_cookie_name, secret, path=AUTH_PATH, max_age=remaining, **_cookie_options())
    return token if settings.auth_web_memory_enabled else None


def sign_in(request: Request, response: Response, row, native: NativeDevice | None = None):
    session_id, token = uuid4().hex, create_session_token()
    stamp = now()
    expires = stamp + timedelta(days=settings.session_ttl_days)
    installation = native.installation_id if native else request.cookies.get("trade_installation", "")
    if not installation or len(installation) != 32 and native is None:
        installation = uuid4().hex
    platform = native.platform if native else "WEB"
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = conn.execute("SELECT status,deleted_at,security_revision FROM users WHERE id=?", (row["id"],)).fetchone()
        if (not current or current["status"] != "active" or current["deleted_at"] is not None
                or current["security_revision"] != row["security_revision"]):
            raise HTTPException(401, "Account security changed. Sign in again.")
        conn.execute("UPDATE user_sessions SET revoked_at=? WHERE user_id=? AND platform=? AND installation_id=? AND revoked_at IS NULL",
                     (stamp.isoformat(), row["id"], platform, installation))
        conn.execute(
            """INSERT INTO user_sessions(id,user_id,refresh_token_hash,user_agent,ip_address,expires_at,created_at,last_seen_at,rotation,
               platform,installation_id,device_name) VALUES(?,?,?,?,?,?,?,?,1,?,?,?)""",
            (session_id, row["id"], hash_opaque_token(token), request.headers.get("user-agent", "")[:600],
             request.client.host if request.client else None, expires.isoformat(), stamp.isoformat(), stamp.isoformat(),
             platform, installation, native.device_name.strip() if native else None),
        )
    user = user_from_row(row, session_id)
    if not native:
        response.set_cookie("trade_installation", installation, path="/api/auth", max_age=365 * 86_400, **_cookie_options())
    return user, _issue(response, user, token, int((expires - stamp).total_seconds()), native=native is not None)


def _refresh_session(conn, request: Request, stamp: datetime, refresh_token=None):
    secret = refresh_token if refresh_token is not None else request.cookies.get(settings.refresh_cookie_name)
    if secret and len(secret) == 64:
        credential = hash_opaque_token(secret)
        comparison = "s.refresh_token_hash=? AND s.rotation>=1"
    elif refresh_token is None:
        # The legacy opaque cookie is upgraded only by the refresh endpoint.
        legacy = request.cookies.get(settings.session_cookie_name)
        if not legacy or len(legacy) != 43:
            return None
        credential = hash_opaque_token(legacy)
        comparison = "s.refresh_token_hash=? AND s.rotation=0"
    else:
        return None
    return conn.execute(
        f"""SELECT u.*,s.id AS device_id,s.expires_at AS device_expires FROM user_sessions s JOIN users u ON u.id=s.user_id
            WHERE {comparison} AND s.expires_at>? AND s.revoked_at IS NULL AND u.status='active' AND u.deleted_at IS NULL
              AND (s.platform='WEB')=?""",
        (credential, stamp.isoformat(), refresh_token is None),
    ).fetchone()


def account_from_refresh_cookie(request: Request):
    with get_db() as conn:
        row = _refresh_session(conn, request, now())
    return user_from_row(row, row["device_id"]) if row else None


def rotate(request: Request, response: Response, refresh_token=None):
    stamp = now()
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _refresh_session(conn, request, stamp, refresh_token)
        previous = refresh_token if refresh_token is not None else request.cookies.get(settings.refresh_cookie_name, "")
        if refresh_token is None and len(previous) != 64:
            previous = request.cookies.get(settings.session_cookie_name)
        digest = hash_opaque_token(previous) if previous and len(previous) in (43, 64) else None
        conn.execute("DELETE FROM auth_spent_refresh WHERE expires_at<=?", (stamp.isoformat(),))
        if not row:
            if digest:
                conn.execute(
                    """UPDATE user_sessions SET revoked_at=?
                       WHERE id=(SELECT session_id FROM auth_spent_refresh WHERE digest=?)
                       AND revoked_at IS NULL""", (stamp.isoformat(), digest),
                )
            return None, None
        # The session ID is the token family. Record the spent credential in the
        # same transaction as rotation so it remains detectable after restart.
        conn.execute("INSERT INTO auth_spent_refresh VALUES(?,?,?)",
                     (digest, row["device_id"], row["device_expires"]))
        token = create_session_token()
        conn.execute("UPDATE user_sessions SET refresh_token_hash=?, rotation=rotation+1,last_seen_at=?,ip_address=? WHERE id=?",
                     (hash_opaque_token(token), stamp.isoformat(), request.client.host if request.client else None, row["device_id"]))
    user = user_from_row(row, row["device_id"])
    remaining = int((datetime.fromisoformat(row["device_expires"]) - stamp).total_seconds())
    return user, _issue(response, user, token, max(1, remaining), native=refresh_token is not None)


def sign_out(request: Request, response: Response, user: SessionUser | None, refresh_token=None):
    stamp = now()
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _refresh_session(conn, request, stamp, refresh_token)
        session_id = user.session_id if user else row["device_id"] if row else None
        if session_id:
            conn.execute("UPDATE user_sessions SET revoked_at=? WHERE id=?", (stamp.isoformat(), session_id))
    response.delete_cookie(settings.session_cookie_name, path="/", **_cookie_options())
    response.delete_cookie(settings.refresh_cookie_name, path=AUTH_PATH, **_cookie_options())
