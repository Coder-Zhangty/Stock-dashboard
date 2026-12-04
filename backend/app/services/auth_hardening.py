"""Server-side controls for public account creation and verification delivery."""
import asyncio
import hmac
import re
import secrets
from functools import lru_cache
from hashlib import sha1, sha256
from time import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import HTTPException, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import settings

INSTALLATION_COOKIE = "trade_auth_device"
WINDOWS = """
local limit = tonumber(ARGV[1])
local now = redis.call('TIME')
local stamp = now[1] * 1000 + math.floor(now[2] / 1000)
for i, key in ipairs(KEYS) do
    redis.call('ZREMRANGEBYSCORE', key, '-inf', stamp - 86400000)
    if redis.call('ZCOUNT', key, stamp - 59999, '+inf') > 0 or redis.call('ZCARD', key) >= limit then
        return 0
    end
end
for i, key in ipairs(KEYS) do
    redis.call('ZADD', key, stamp, ARGV[2])
    redis.call('PEXPIRE', key, 86400000)
end
return 1
"""
DISPOSABLE_DOMAINS = {
    "10minutemail.com", "dropmail.me", "getnada.com", "guerrillamail.com", "maildrop.cc",
    "mailinator.com", "sharklasers.com", "temp-mail.org", "tempmail.com", "yopmail.com",
}
_password_ranges: dict[str, tuple[float, str]] = {}
_range_lock = asyncio.Lock()


def require_configuration():
    hostname = urlsplit(settings.auth_public_url).hostname
    if not (settings.auth_redis_url and settings.turnstile_secret_key and settings.turnstile_site_key and hostname):
        raise HTTPException(503, "Secure account verification is not configured.")
    return hostname


@lru_cache(maxsize=1)
def redis_client(url: str):
    return Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)


def reject_disposable(email: str):
    try:
        domain = email.rsplit("@", 1)[1].encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError as exc:
        raise HTTPException(422, "Enter a valid email address.") from exc
    blocked = DISPOSABLE_DOMAINS | {
        item.strip().lower().rstrip(".") for item in settings.auth_disposable_email_domains.split(",") if item.strip()
    }
    labels = domain.split(".")
    if any(".".join(labels[index:]) in blocked for index in range(len(labels) - 1)):
        raise HTTPException(422, "Use a permanent email address.")


async def verify_human(request: Request, token: str, action: str):
    hostname = require_configuration()
    if not token:
        raise HTTPException(422, "Complete the human verification.")
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            reply = await client.post("https://challenges.cloudflare.com/turnstile/v0/siteverify", data={
                "secret": settings.turnstile_secret_key, "response": token,
                "remoteip": request.client.host if request.client else "",
            })
            reply.raise_for_status()
            result = reply.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "Human verification is temporarily unavailable.") from exc
    if not isinstance(result, dict) or result.get("success") is not True or (
        result.get("hostname"), result.get("action")
    ) != (hostname, action):
        raise HTTPException(422, "Human verification expired or failed. Try again.")


async def rate_limit(request: Request, action: str, identity: str, installation: str):
    addresses = (("ip", request.client.host if request.client else "unknown"),
                 ("device", installation), ("identity", identity))
    keys = [
        f"trade:auth:{{limits:{action}}}:{scope}:{sha256(value.encode()).hexdigest()}"
        for scope, value in addresses if value
    ]
    try:
        accepted = await redis_client(settings.auth_redis_url).eval(WINDOWS, len(keys), *keys, 10, uuid4().hex)
    except RedisError as exc:
        raise HTTPException(503, "Account verification is temporarily unavailable.") from exc
    if not accepted:
        raise HTTPException(429, "Too many requests. Try again later.", headers={"Retry-After": "60"})


def installation(request: Request, response=None):
    value, _, signature = request.cookies.get(INSTALLATION_COOKIE, "").partition(".")
    def tag(device):
        return hmac.new(settings.jwt_secret.encode(), f"auth-device:{device}".encode(), sha256).hexdigest()

    if re.fullmatch(r"[a-f0-9]{32}", value) and re.fullmatch(r"[a-f0-9]{64}", signature) and hmac.compare_digest(tag(value), signature):
        return value
    if response is None:
        raise HTTPException(403, "Reload the sign-in form before trying again.")
    value = uuid4().hex
    response.set_cookie(INSTALLATION_COOKIE, f"{value}.{tag(value)}", path="/api/auth", max_age=365 * 86400,
                        httponly=True, secure=settings.session_cookie_secure, samesite="lax")
    return value


async def reject_leaked_password(password: str):
    if len(password) < 15:
        raise HTTPException(422, "Use a password with at least 15 characters.")
    digest = sha1(password.encode("utf-8"), usedforsecurity=False).hexdigest().upper()
    matches = [line.partition(":") for line in (await password_range(digest[:5])).splitlines()]
    if any(suffix == digest[5:] and count.isdecimal() and int(count) > 0 for suffix, _, count in matches):
        raise HTTPException(422, "This password appeared in a known breach. Choose another password.")


async def password_range(prefix: str):
    async with _range_lock:
        cached = _password_ranges.get(prefix)
        if cached and cached[0] > time():
            return cached[1]
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            reply = await client.get(f"https://api.pwnedpasswords.com/range/{prefix}", headers={"Add-Padding": "true"})
            reply.raise_for_status()
        if not re.fullmatch(r"(?:[A-F0-9]{35}:[0-9]+\r?\n?)+", reply.text):
            raise ValueError("Invalid password range")
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "Password verification is temporarily unavailable.") from exc
    async with _range_lock:
        if prefix not in _password_ranges and len(_password_ranges) >= 64:
            _password_ranges.pop(next(iter(_password_ranges)))
        _password_ranges[prefix] = (time() + 900, reply.text)
    return reply.text


async def signing_key(device: str):
    identifier, key = uuid4().hex, secrets.token_hex(32)
    try:
        await redis_client(settings.auth_redis_url).set(f"trade:auth:proof:{device}:{identifier}", key, ex=600)
    except RedisError as exc:
        raise HTTPException(503, "Secure sign-in is temporarily unavailable.") from exc
    return {"id": identifier, "key": key, "expires_in": 600, "server_time": int(time())}


async def verify_signature(request: Request):
    if not settings.auth_hardening_enabled:
        return
    require_configuration()
    device = installation(request)
    identifier = request.headers.get("X-Auth-Proof", "")
    timestamp = request.headers.get("X-Timestamp", "")
    nonce = request.headers.get("X-Nonce", "")
    signature = request.headers.get("X-Signature", "")
    if not (re.fullmatch(r"[a-f0-9]{32}", identifier) and re.fullmatch(r"[a-f0-9]{32}", nonce) and
            re.fullmatch(r"[a-f0-9]{64}", signature) and re.fullmatch(r"[0-9]{10}", timestamp) and
            abs(int(time()) - int(timestamp)) <= 30):
        raise HTTPException(403, "Invalid or expired request proof.")
    redis = redis_client(settings.auth_redis_url)
    try:
        key = await redis.get(f"trade:auth:proof:{device}:{identifier}")
        if not key:
            raise HTTPException(403, "Request proof expired. Reload and try again.")
        digest = sha256(await request.body()).hexdigest()
        message = "\n".join((request.method, request.url.path, timestamp, nonce, digest))
        expected = hmac.new(bytes.fromhex(key.decode("ascii")), message.encode(), sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise HTTPException(403, "Invalid request proof.")
        # A timestamp near the future edge can be accepted for almost 60 seconds.
        if not await redis.set(f"trade:auth:nonce:{device}:{nonce}", "1", nx=True, ex=61):
            raise HTTPException(409, "Duplicate request.")
    except RedisError as exc:
        raise HTTPException(503, "Secure sign-in is temporarily unavailable.") from exc
