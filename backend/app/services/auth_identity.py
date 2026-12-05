"""Passwordless challenges and verified external identities."""
import asyncio
import base64
import hashlib
import hmac
import re
import secrets
import smtplib
import ssl
from datetime import datetime, timezone
from email.message import EmailMessage
from time import time
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

import httpx
import jwt
from fastapi import HTTPException, Request

from app.api.deps import session_account
from app.core.config import settings
from app.core.database import get_db
from app.core.security import hash_opaque_token

PROVIDERS = ("github", "google", "wechat", "apple")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
PHONE = re.compile(r"\+[1-9][0-9]{7,14}")


def email_address(value: str) -> str:
    value = value.strip().lower()
    if not EMAIL.fullmatch(value) or value.endswith(".invalid") or len(value) > 254:
        raise HTTPException(422, "Enter a valid email address.")
    return value


def phone_number(value: str) -> str:
    value = re.sub(r"[\s()-]", "", value.strip())
    if not PHONE.fullmatch(value):
        raise HTTPException(422, "Enter a phone number with its country code.")
    return value


def eligible(row):
    return bool(row and row["status"] == "active" and row["deleted_at"] is None)


def account_by_email(conn, email):
    return conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()


def register_account(conn, name, email, password="", verified=False):
    stamp = datetime.now(timezone.utc).isoformat()
    return conn.execute(
        """INSERT INTO users(id,name,email,password_hash,role,status,created_at,email_verified_at,password_changed_at)
           VALUES(?,?,?,?,'user','active',?,?,?) RETURNING *""",
        (uuid4().hex, name[:80], email, password, stamp, stamp if verified else None, stamp if password else None),
    ).fetchone()


def throttle(request: Request, action: str, limit: int, seconds: int = 900, *, target: str | None = None):
    if target:
        key, kind = hash_opaque_token(target), "identity"
    elif request.client:
        key, kind = request.client.host, "ip"
    else:
        return
    now = datetime.now(timezone.utc)
    bucket = int(now.timestamp()) // seconds
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """INSERT INTO auth_rate_limits(id,scope_type,scope_key,action_type,failure_count,created_at,updated_at)
               VALUES(?,?,?,?,1,?,?)
               ON CONFLICT(scope_type,scope_key,action_type) DO UPDATE SET
                 failure_count=CASE WHEN auth_rate_limits.updated_at=? THEN failure_count+1 ELSE 1 END,
                 updated_at=excluded.updated_at RETURNING failure_count""",
            (uuid4().hex, kind, key, action, now.isoformat(), str(bucket), str(bucket)),
        ).fetchone()
    if row["failure_count"] > limit:
        raise HTTPException(429, "Too many attempts. Try again later.")


def methods():
    return {
        "email_code": bool(settings.smtp_host and (settings.auth_email_from or settings.smtp_username)),
        "sms_code": bool(settings.auth_sms_account_sid and settings.auth_sms_token and settings.auth_sms_from),
        "oauth": [provider for provider in PROVIDERS if oauth_credentials(provider)],
    }


def _mail(target, code):
    mail = EmailMessage()
    mail["From"] = settings.auth_email_from or settings.smtp_username
    mail["To"] = target
    mail["Subject"] = "Trade Dashboard sign-in code"
    mail.set_content(f"Your Trade Dashboard sign-in code is {code}. It expires in 5 minutes.")
    context = ssl.create_default_context()
    transport = smtplib.SMTP_SSL if settings.smtp_port == 465 else smtplib.SMTP
    if transport is smtplib.SMTP_SSL:
        connection = transport(settings.smtp_host, settings.smtp_port, timeout=10, context=context)
    else:
        connection = transport(settings.smtp_host, settings.smtp_port, timeout=10)
    with connection as smtp:
        if settings.smtp_port != 465:
            smtp.starttls(context=context)
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password)
        smtp.send_message(mail)


async def _deliver(channel, target, code):
    if channel == "email":
        await asyncio.to_thread(_mail, target, code)
    else:
        sid = settings.auth_sms_account_sid
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json",
                                         auth=(sid, settings.auth_sms_token),
                                         data={"From": settings.auth_sms_from, "To": target,
                                               "Body": f"Trade Dashboard sign-in code: {code}. Valid for 5 minutes."})
            response.raise_for_status()


def _code_digest(identity, code):
    return hmac.new(settings.jwt_secret.encode(), f"otp:{identity}:{code}".encode(), hashlib.sha256).hexdigest()


async def send_code(channel, value, request: Request, *, purpose="login"):
    dest = email_address(value) if channel == "email" else phone_number(value)
    if not methods()["email_code" if channel == "email" else "sms_code"]:
        raise HTTPException(503, "This sign-in method is not configured.")
    throttle(request, "send_code", 10)
    throttle(request, "send_code", 5, target=dest)
    identity = challenge_identity(channel, dest, purpose)
    stamp = int(time())
    code = f"{secrets.randbelow(1_000_000):06d}"
    digest = _code_digest(identity, code)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM auth_login_codes WHERE expires<?", (stamp,))
        changed = conn.execute(
            """INSERT INTO auth_login_codes(target,digest,expires,sent_at) VALUES(?,?,?,?)
               ON CONFLICT(target) DO UPDATE SET digest=excluded.digest,expires=excluded.expires,sent_at=excluded.sent_at,attempts=0
               WHERE auth_login_codes.sent_at<=?""", (identity, digest, stamp + 300, stamp, stamp - 60),
        ).rowcount
    if not changed:
        raise HTTPException(429, "Wait a minute before requesting another code.")
    try:
        await _deliver(channel, dest, code)
    except (httpx.HTTPError, smtplib.SMTPException, OSError, ValueError) as exc:
        with get_db() as conn:
            conn.execute("DELETE FROM auth_login_codes WHERE target=? AND digest=?", (identity, digest))
        raise HTTPException(503, "The verification message could not be delivered.") from exc


def challenge_identity(channel, destination, purpose):
    scope = f"{channel}:{destination}" if purpose == "login" else f"{purpose}:{channel}:{destination}"
    return hash_opaque_token(scope)


def consume_code(conn, identity, code):
    row = conn.execute("SELECT * FROM auth_login_codes WHERE target=? AND expires>? AND attempts<5",
                       (identity, int(time()))).fetchone()
    if row and hmac.compare_digest(row["digest"], _code_digest(identity, code)):
        conn.execute("DELETE FROM auth_login_codes WHERE target=?", (identity,))
        return True
    if row:
        conn.execute("UPDATE auth_login_codes SET attempts=attempts+1 WHERE target=?", (identity,))
    return False


def _verified_email(conn, email, name, owner=None):
    row = account_by_email(conn, email)
    if not row:
        if settings.auth_hardening_enabled:
            raise HTTPException(401, "Create an account before signing in with this method.")
        return register_account(conn, name, email, verified=True)
    if not eligible(row):
        raise HTTPException(401, "This account is unavailable.")
    if row["email_verified_at"] is None:
        if owner != row["id"]:
            raise HTTPException(409, "Sign in with your password once, then verify or link this address from Account & devices.")
        stamp = datetime.now(timezone.utc).isoformat()
        row = conn.execute("UPDATE users SET email_verified_at=? WHERE id=? RETURNING *",
                           (stamp, row["id"])).fetchone()
    return row


def _external_account(conn, provider, subject, name, email=None, owner=None):
    linked = conn.execute(
        """SELECT u.* FROM auth_external_identities e JOIN users u ON u.id=e.user_id
           WHERE e.provider=? AND e.subject=?""", (provider, subject),
    ).fetchone()
    if linked:
        if not eligible(linked) or owner and linked["id"] != owner:
            raise HTTPException(409, "This identity belongs to another account or is unavailable.")
        return linked
    if owner:
        row = conn.execute("SELECT * FROM users WHERE id=?", (owner,)).fetchone()
        if not eligible(row):
            raise HTTPException(401, "This account is unavailable.")
        if email and row["email"] == email:
            row = _verified_email(conn, email, name, owner)
    elif email:
        row = _verified_email(conn, email, name)
    else:
        if settings.auth_hardening_enabled:
            raise HTTPException(401, "Link this sign-in method from your account settings first.")
        row = register_account(conn, name, f"{uuid4().hex}@identity.invalid")
    conn.execute("INSERT INTO auth_external_identities VALUES(?,?,?)", (provider, subject, row["id"]))
    return row


def verify_code(channel, value, code, request: Request, owner=None):
    dest = email_address(value) if channel == "email" else phone_number(value)
    throttle(request, "verify_code", 30)
    identity = challenge_identity(channel, dest, "login")
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if consume_code(conn, identity, code):
            if channel == "email":
                if owner and not conn.execute("SELECT 1 FROM users WHERE id=? AND email=?", (owner, dest)).fetchone():
                    raise HTTPException(422, "Use the email address on the current account.")
                return _verified_email(conn, dest, dest.split("@")[0], owner)
            row = _external_account(conn, "phone", identity, f"用户 {dest[-4:]}", owner=owner)
            conn.execute("UPDATE users SET phone_hint=? WHERE id=?", (f"•••• {dest[-4:]}", row["id"]))
            return row
    raise HTTPException(401, "Invalid or expired verification code.")


def oauth_credentials(provider):
    key, secret = getattr(settings, f"oauth_{provider}_id"), getattr(settings, f"oauth_{provider}_secret")
    public = urlsplit(settings.auth_public_url)
    public_ok = (public.scheme == "https" or public.scheme == "http" and public.hostname in {"localhost", "127.0.0.1"}) and \
        public.hostname and not (public.path.strip("/") or public.query or public.fragment or public.username)
    if provider == "apple" and (public.scheme != "https" or not settings.session_cookie_secure):
        return None
    return (key, secret) if key and secret and public_ok else None


def _redirect(provider):
    return f"{settings.auth_public_url.rstrip('/')}/api/auth/oauth/{provider}/callback"


def _nonce(verifier):
    return hashlib.sha256(f"oidc:{verifier}".encode()).hexdigest()


def oauth_start(provider, user=None):
    credentials = oauth_credentials(provider)
    if not credentials:
        raise HTTPException(503, "This sign-in provider is not configured.")
    client_id, _ = credentials
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    stamp = int(time())
    with get_db() as conn:
        conn.execute("DELETE FROM auth_oauth_states WHERE expires<?", (stamp,))
        conn.execute("INSERT INTO auth_oauth_states(digest,provider,verifier,user_id,expires,session_id) VALUES(?,?,?,?,?,?)",
                     (hash_opaque_token(state), provider, verifier, user.id if user else None, stamp + 600,
                      user.session_id if user else None))
    args = {"redirect_uri": _redirect(provider), "response_type": "code", "state": state}
    if provider == "wechat":
        return state, "https://open.weixin.qq.com/connect/qrconnect?" + urlencode(
            args | {"appid": client_id, "scope": "snsapi_login"}) + "#wechat_redirect"
    if provider == "apple":
        return state, "https://appleid.apple.com/auth/authorize?" + urlencode(
            args | {"client_id": client_id, "scope": "email", "response_mode": "form_post", "nonce": _nonce(verifier)})
    if provider == "google":
        args["nonce"] = _nonce(verifier)
    endpoint, scope = {"google": ("https://accounts.google.com/o/oauth2/v2/auth", "openid email profile"),
                       "github": ("https://github.com/login/oauth/authorize", "read:user user:email")}[provider]
    return state, endpoint + "?" + urlencode(args | {"client_id": client_id, "scope": scope,
        "code_challenge": challenge, "code_challenge_method": "S256"})


async def _oauth_profile(provider, code, verifier):
    credentials = oauth_credentials(provider)
    if not credentials:
        raise HTTPException(503, "This sign-in provider is not configured.")
    key, secret = credentials
    async with httpx.AsyncClient(timeout=12, headers={"Accept": "application/json", "User-Agent": "TradeDashboard"}) as client:
        async def json_response(method, url, **kwargs):
            response = await client.request(method, url, **kwargs)
            response.raise_for_status()
            return response.json()

        if provider == "wechat":
            token = await json_response("GET", "https://api.weixin.qq.com/sns/oauth2/access_token",
                                        params={"appid": key, "secret": secret, "code": code,
                                                "grant_type": "authorization_code"})
            result = await json_response("GET", "https://api.weixin.qq.com/sns/userinfo",
                params={"access_token": token["access_token"], "openid": token["openid"], "lang": "zh_CN"})
            if result["openid"] != token["openid"]:
                raise ValueError("Provider identity mismatch.")
            return result["openid"], result.get("nickname") or "WeChat", None
        endpoint = {"google": "https://oauth2.googleapis.com/token", "apple": "https://appleid.apple.com/auth/token",
                    "github": "https://github.com/login/oauth/access_token"}[provider]
        data = {"client_id": key, "client_secret": secret, "grant_type": "authorization_code",
                "code": code, "redirect_uri": _redirect(provider)}
        if provider != "apple":
            data["code_verifier"] = verifier
        token = await json_response("POST", endpoint, data=data)
        if provider in {"google", "apple"}:
            issuer, jwks = {
                "google": (("https://accounts.google.com", "accounts.google.com"), "https://www.googleapis.com/oauth2/v3/certs"),
                "apple": ("https://appleid.apple.com", "https://appleid.apple.com/auth/keys"),
            }[provider]
            encoded = token["id_token"]
            kid = jwt.get_unverified_header(encoded)["kid"]
            keys = (await json_response("GET", jwks))["keys"]
            public_key = next((item for item in keys if item.get("kid") == kid and item.get("kty") == "RSA"), None)
            if public_key is None:
                raise ValueError("Signing key unavailable.")
            profile = jwt.decode(encoded, jwt.PyJWK.from_dict(public_key, algorithm="RS256").key, algorithms=["RS256"],
                                 audience=key, issuer=issuer, options={"require": ["sub", "iat", "exp", "nonce"]})
            if profile["nonce"] != _nonce(verifier) or ("azp" in profile and profile["azp"] != key):
                raise ValueError("Provider identity mismatch.")
            verified = profile.get("email_verified")
            email = profile.get("email") if verified is True or provider == "apple" and verified == "true" else None
            return profile["sub"], profile.get("name") or provider.title(), email
        headers = {"Authorization": f"Bearer {token['access_token']}"}
        profile = await json_response("GET", "https://api.github.com/user", headers=headers)
        emails = await json_response("GET", "https://api.github.com/user/emails", headers=headers)
        email = next((row["email"] for row in emails if row.get("primary") and row.get("verified")), None)
        return str(profile["id"]), profile.get("name") or profile.get("login") or "GitHub", email


async def oauth_finish(provider, state, code, user):
    with get_db() as conn:
        row = conn.execute(
            "DELETE FROM auth_oauth_states WHERE digest=? AND provider=? AND expires>? RETURNING *",
            (hash_opaque_token(state), provider, int(time())),
        ).fetchone()
    if not row:
        raise HTTPException(400, "This sign-in request expired. Start again.")
    if row["user_id"]:
        if provider == "apple":
            valid = row["session_id"] and await asyncio.to_thread(session_account, row["session_id"], row["user_id"])
        else:
            valid = user and user.id == row["user_id"] and user.session_id == row["session_id"]
        if not valid:
            raise HTTPException(400, "This sign-in request expired. Start again.")
    try:
        subject, name, email = await _oauth_profile(provider, code, row["verifier"])
        if not isinstance(subject, str) or not 0 < len(subject) < 256 or not isinstance(name, str):
            raise ValueError("Provider identity is incomplete.")
        if email:
            email = email_address(email)
    except (httpx.HTTPError, jwt.InvalidTokenError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(502, "The sign-in provider did not return an identity.") from exc
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        return _external_account(conn, provider, subject, name, email, row["user_id"]), bool(row["user_id"])
