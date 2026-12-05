"""Password, verification-code, and OAuth sign-in with per-device sessions."""
import hmac
from base64 import urlsafe_b64encode
from hashlib import sha256
from secrets import choice, token_urlsafe
from time import time
from typing import Literal
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.api.deps import SessionUser, get_current_user, get_optional_user
from app.api.routes.drawings import require_workspace_header
from app.core.config import settings
from app.core.database import get_db
from app.core.security import hash_opaque_token, hash_password, verify_password
from app.services import auth_identity as identity
from app.services import device_sessions as devices
from app.services import alert_routing
from app.services import auth_passkeys
from app.services import auth_hardening, auth_totp, workspace_quota

router = APIRouter(prefix="/auth")
Provider = Literal["github", "google", "wechat", "apple"]
OAUTH_COOKIE = "trade_oauth_state"


class LoginRequest(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=256)
    device: devices.NativeDevice | None = None
    totp: str = Field(default="", pattern=r"^(?:[0-9]{6})?$")


class RegisterRequest(LoginRequest):
    name: str = Field(min_length=1, max_length=80, pattern=r"\S")
    password: str = Field(min_length=8, max_length=256)
    captcha_token: str = Field(default="", max_length=2048)
    code: str = Field(default="", pattern=r"^(?:[0-9]{6})?$")


class CodeTarget(BaseModel):
    channel: Literal["email", "sms"]
    target: str = Field(min_length=3, max_length=254)


class CodeSend(CodeTarget):
    purpose: Literal["login", "register"] = "login"
    captcha_token: str = Field(default="", max_length=2048)


class CodeVerify(CodeTarget):
    code: str = Field(pattern=r"^[0-9]{6}$")
    link: bool = False
    device: devices.NativeDevice | None = None
    totp: str = Field(default="", pattern=r"^(?:[0-9]{6})?$")


class AuthResponse(BaseModel):
    user: SessionUser | None = None
    tokens: devices.TokenPair | None = None
    access_token: str | None = None
    totp_required: bool = False


class AuthenticatorCode(BaseModel):
    code: str = Field(pattern=r"^[0-9]{6}$")


class AuthenticatorSetup(BaseModel):
    password: str = Field(default="", max_length=256)
    challenge: str = Field(default="", max_length=80)
    credential: dict | None = Field(default=None, max_length=12)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)
    totp: str = Field(default="", pattern=r"^(?:[0-9]{6})?$")


class RefreshRequest(BaseModel):
    refresh_token: str = Field(pattern=r"^[a-f0-9]{64}$")


class DeviceApproval(BaseModel):
    user_code: str = Field(pattern=r"^[A-Z0-9]{8}$")


class DevicePoll(BaseModel):
    device_code: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class DesktopAuthorize(BaseModel):
    challenge: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    state: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    port: int = Field(ge=1024, le=65535)
    device: devices.NativeDevice


class DesktopApproval(BaseModel):
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class DesktopToken(BaseModel):
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    verifier: str = Field(pattern=r"^[A-Za-z0-9_-]{43,128}$")
    port: int = Field(ge=1024, le=65535)


class ClientAuthorize(BaseModel):
    challenge: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    state: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    device: devices.NativeDevice


class ClientToken(BaseModel):
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    verifier: str = Field(pattern=r"^[A-Za-z0-9_-]{43,128}$")
    state: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class DevicePush(BaseModel):
    channel: Literal["APNS", "FCM", "ANDROID_VENDOR"]
    token: str = Field(min_length=8, max_length=2048, pattern=r"^\S+$")


class PasskeyResponse(BaseModel):
    credential: dict


class AuthStatusResponse(BaseModel):
    authenticated: bool
    user: SessionUser | None = None
    can_refresh: bool = False


class DeviceSession(BaseModel):
    id: str
    platform: Literal["WEB", "DESKTOP", "IOS", "ANDROID"]
    device_name: str | None
    ip_address: str | None
    ip_region: str | None
    user_agent: str | None
    created_at: str
    expires_at: str
    last_seen_at: str | None
    current: bool


def require_origin(request: Request):
    origin = request.headers.get("origin")
    if not origin:
        return
    allowed = {f"{request.url.scheme}://{request.url.netloc}", settings.auth_public_url.rstrip("/")}
    allowed.update(item for item in settings.client_origins() if item != "*")
    if origin not in allowed:
        raise HTTPException(403, "Untrusted request origin.")


browser_write = [Depends(require_origin), Depends(require_workspace_header)]


@router.post("/login", response_model=AuthResponse, dependencies=[Depends(require_origin), Depends(auth_hardening.verify_signature)])
def login(payload: LoginRequest, request: Request, response: Response):
    require_browser_login(request, payload.device)
    email = identity.email_address(payload.email)
    identity.throttle(request, "phase8_password", 25)
    identity.throttle(request, "phase8_password", 10, target=email)
    with get_db() as conn:
        row = identity.account_by_email(conn, email)
    if not identity.eligible(row) or not row["password_hash"] or not verify_password(payload.password, row["password_hash"]):
        raise HTTPException(401, "Invalid email or password.")
    if auth_totp.require_login_factor(response, row, payload.totp, native=payload.device is not None):
        return AuthResponse(totp_required=True)
    return signed_in(request, response, row, payload.device)


@router.post("/register", response_model=AuthResponse, dependencies=[Depends(require_origin), Depends(auth_hardening.verify_signature)])
async def register(payload: RegisterRequest, request: Request, response: Response):
    require_browser_login(request, payload.device)
    email = identity.email_address(payload.email)
    identity.throttle(request, "phase8_register", 10)
    if settings.auth_hardening_enabled:
        auth_hardening.reject_disposable(email)
        device = auth_hardening.installation(request)
        await auth_hardening.verify_human(request, payload.captcha_token, "register")
        await auth_hardening.rate_limit(request, "register", email, device)
        await auth_hardening.reject_leaked_password(payload.password)
    return await run_in_threadpool(create_account, payload, email, request, response)


def create_account(payload, email, request, response):
    password = hash_password(payload.password)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if settings.auth_hardening_enabled and not identity.consume_code(
            conn, identity.challenge_identity("email", email, "register"), payload.code
        ):
            conn.commit()
            raise HTTPException(422, "Invalid or expired verification code.")
        if identity.account_by_email(conn, email):
            raise HTTPException(409, "Email already registered.")
        row = identity.register_account(conn, payload.name.strip(), email, password,
                                         verified=settings.auth_hardening_enabled)
    return signed_in(request, response, row, payload.device)


def signed_in(request, response, row, device=None):
    user, tokens = devices.sign_in(request, response, row, device)
    return auth_result(user, tokens)


def require_browser_login(request, device=None):
    if ((settings.auth_desktop_pkce_enabled and (request.headers.get("x-trade-client") == "desktop"
                                                or device and device.platform == "DESKTOP"))
        or (settings.auth_native_pkce_enabled and (request.headers.get("x-trade-client") == "native"
                                                    or device is not None))):
        raise HTTPException(403, "Sign in using the system browser.")


def auth_result(user, tokens):
    if isinstance(tokens, str):
        return AuthResponse(user=user, access_token=tokens)
    return AuthResponse(user=user, tokens=tokens)


@router.post("/refresh", response_model=AuthResponse, dependencies=browser_write)
def refresh(request: Request, response: Response, payload: RefreshRequest | None = None):
    if settings.auth_desktop_pkce_enabled and request.headers.get("x-trade-client") == "desktop" and not payload:
        raise HTTPException(401, "Sign in using the system browser.")
    user, tokens = devices.rotate(request, response, payload.refresh_token if payload else None)
    if not user:
        raise HTTPException(401, "Session expired. Sign in again.")
    return auth_result(user, tokens)


@router.post("/logout", dependencies=browser_write)
def logout(request: Request, response: Response, payload: RefreshRequest | None = None,
           user: SessionUser | None = Depends(get_optional_user)):
    devices.sign_out(request, response, user, payload.refresh_token if payload else None)
    return {"success": True}


@router.get("/session", response_model=AuthStatusResponse)
def get_session(request: Request, response: Response, user: SessionUser | None = Depends(get_optional_user)):
    response.headers["Cache-Control"] = "no-store"
    can_refresh = bool(request.cookies.get(settings.refresh_cookie_name) or
                       len(request.cookies.get(settings.session_cookie_name, "")) == 43)
    return AuthStatusResponse(authenticated=user is not None, user=user, can_refresh=can_refresh)


@router.get("/me", response_model=SessionUser)
def me(response: Response, user: SessionUser = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    return user


@router.get("/security-settings")
def security_settings(response: Response, user: SessionUser = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    with get_db() as conn:
        row = conn.execute("SELECT password_hash,password_changed_at,phone_hint FROM users WHERE id=?", (user.id,)).fetchone()
        return {"has_password": bool(row["password_hash"]), "password_changed_at": row["password_changed_at"],
                "phone_hint": row["phone_hint"], "totp_enabled": auth_totp.active(conn, user.id) is not None,
                "passkey_count": conn.execute("SELECT count(*) FROM auth_passkeys WHERE user_id=?", (user.id,)).fetchone()[0],
                "usage": workspace_quota.settings_usage(conn, user)}


@router.put("/password", status_code=204, dependencies=browser_write)
async def change_password(body: PasswordChange, request: Request, user: SessionUser = Depends(get_current_user)):
    identity.throttle(request, "change_password", 8, target=user.id)
    with get_db() as conn:
        old = conn.execute("SELECT password_hash FROM users WHERE id=?", (user.id,)).fetchone()["password_hash"]
    if not old or not await run_in_threadpool(verify_password, body.current_password, old):
        raise HTTPException(403, "Current password verification failed.")
    if body.current_password == body.new_password:
        raise HTTPException(422, "Choose a different password.")
    if settings.auth_hardening_enabled:
        await auth_hardening.reject_leaked_password(body.new_password)
    new = await run_in_threadpool(hash_password, body.new_password)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        auth_totp.check(conn, user.id, auth_totp.active(conn, user.id), body.totp)
        if not conn.execute("UPDATE users SET password_hash=?,password_changed_at=? WHERE id=? AND password_hash=?",
                            (new, devices.now().isoformat(), user.id, old)).rowcount:
            raise HTTPException(409, "The password has already changed.")
        auth_totp.revoke_others(conn, user)


@router.post("/totp/options", dependencies=browser_write)
def totp_options(request: Request, user: SessionUser = Depends(get_current_user)):
    identity.throttle(request, "totp_setup", 10, target=user.id)
    challenge, options = auth_passkeys.begin_step_up(request, user)
    return {"challenge": challenge, "options": options}


@router.post("/totp/setup", dependencies=browser_write)
def totp_setup(body: AuthenticatorSetup, request: Request, response: Response, user: SessionUser = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    identity.throttle(request, "totp_setup", 10, target=user.id)
    if body.credential is not None:
        auth_passkeys.finish_step_up(request, user, body.challenge, body.credential)
    else:
        with get_db() as conn:
            old = conn.execute("SELECT password_hash FROM users WHERE id=?", (user.id,)).fetchone()["password_hash"]
        if not old or not verify_password(body.password, old):
            raise HTTPException(403, "Current password verification failed.")
    return auth_totp.begin_setup(user)


@router.put("/totp", status_code=204, dependencies=browser_write)
def enable_totp(body: AuthenticatorCode, request: Request, user: SessionUser = Depends(get_current_user)):
    identity.throttle(request, "totp_manage", 10, target=user.id)
    auth_totp.configure(user, body.code, True)


@router.post("/totp/disable", status_code=204, dependencies=browser_write)
def disable_totp(body: AuthenticatorCode, request: Request, user: SessionUser = Depends(get_current_user)):
    identity.throttle(request, "totp_manage", 10, target=user.id)
    auth_totp.configure(user, body.code, False)


@router.post("/totp/login", response_model=AuthResponse, dependencies=browser_write)
def totp_login(body: AuthenticatorCode, request: Request, response: Response):
    require_browser_login(request)
    challenge = request.cookies.get(auth_totp.COOKIE, "")
    identity.throttle(request, "totp_login", 15)
    identity.throttle(request, "totp_challenge", 6, target=hash_opaque_token(challenge))
    row = auth_totp.complete_login(challenge, body.code)
    if not identity.eligible(row):
        raise HTTPException(401, "This account is unavailable.")
    response.delete_cookie(auth_totp.COOKIE, path=devices.AUTH_PATH, secure=settings.session_cookie_secure)
    return signed_in(request, response, row)


@router.get("/devices", response_model=list[DeviceSession])
def list_devices(response: Response, user: SessionUser = Depends(get_current_user), offset: int = Query(0, ge=0)):
    response.headers["Cache-Control"] = "no-store"
    with get_db() as conn:
        rows = conn.execute(
            """SELECT id,platform,device_name,ip_address,user_agent,created_at,expires_at,last_seen_at FROM user_sessions WHERE user_id=?
               AND revoked_at IS NULL AND expires_at>? ORDER BY created_at DESC,id DESC LIMIT 50 OFFSET ?""",
            (user.id, devices.now().isoformat(), offset),
        ).fetchall()
    regions = devices.geo_regions({row["ip_address"] for row in rows if row["ip_address"]})
    return [DeviceSession(current=row["id"] == user.session_id, ip_region=regions.get(row["ip_address"]), **dict(row)) for row in rows]


@router.delete("/devices/{device_id}", status_code=204, dependencies=browser_write)
def revoke_device(device_id: str, user: SessionUser = Depends(get_current_user)):
    if device_id == user.session_id:
        raise HTTPException(422, "Use sign out for the current device.")
    with get_db() as conn:
        conn.execute("UPDATE user_sessions SET revoked_at=? WHERE id=? AND user_id=? AND revoked_at IS NULL",
                      (devices.now().isoformat(), device_id, user.id))


@router.put("/devices/current/push", status_code=204, dependencies=browser_write)
def register_push(payload: DevicePush, user: SessionUser = Depends(get_current_user)):
    alert_routing.register_push(user, payload.channel, payload.token)


@router.delete("/devices/current/push", status_code=204, dependencies=browser_write)
def clear_push(user: SessionUser = Depends(get_current_user)):
    alert_routing.register_push(user, None, None)


@router.get("/methods")
def sign_in_methods(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if settings.auth_hardening_enabled:
        auth_hardening.require_configuration()
        auth_hardening.installation(request, response)
    return identity.methods() | {
        "passkey": auth_passkeys.origin() is not None,
        "desktop_pkce": settings.auth_desktop_pkce_enabled,
        "turnstile_site_key": settings.turnstile_site_key if settings.auth_hardening_enabled else None,
    }


@router.post("/request-proof", dependencies=browser_write)
async def request_proof(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not settings.auth_hardening_enabled:
        return None
    auth_hardening.require_configuration()
    identity.throttle(request, "signing_key", 90)
    return await auth_hardening.signing_key(auth_hardening.installation(request, response))


@router.post("/password-range/{prefix}", dependencies=browser_write)
async def password_range(prefix: str, request: Request):
    if not settings.auth_hardening_enabled or len(prefix) != 5 or any(char not in "0123456789ABCDEF" for char in prefix):
        raise HTTPException(404, "Password range unavailable.")
    auth_hardening.installation(request)
    identity.throttle(request, "password_range", 20)
    return PlainTextResponse(await auth_hardening.password_range(prefix), headers={"Cache-Control": "no-store"})


def desktop_pkce_enabled():
    url = urlsplit(settings.auth_public_url)
    if not settings.auth_desktop_pkce_enabled or not url.hostname or url.scheme != "https":
        raise HTTPException(404, "Desktop browser sign-in is unavailable.")


@router.post("/desktop/start", dependencies=[Depends(desktop_pkce_enabled), *browser_write])
def desktop_start(payload: DesktopAuthorize, request: Request, response: Response):
    if payload.device.platform != "DESKTOP":
        raise HTTPException(422, "Expected a desktop device.")
    return authorize_client(payload, request, response, payload.port)


def authorize_client(payload, request, response, port):
    identity.throttle(request, "client_pkce_start", 20)
    request_id, stamp = token_urlsafe(32), int(time())
    with get_db() as conn:
        conn.execute("DELETE FROM auth_desktop_grants WHERE expires<=?", (stamp,))
        conn.execute("""INSERT INTO auth_desktop_grants(request_id,challenge,port,state,device_json,expires)
                        VALUES(?,?,?,?,?,?)""",
                     (request_id, payload.challenge, port, payload.state, payload.device.model_dump_json(), stamp + 300))
    response.headers["Cache-Control"] = "no-store"
    return {"url": f"{settings.auth_public_url.rstrip('/')}/?desktop_auth={request_id}"}


@router.post("/desktop/approve", dependencies=browser_write)
def desktop_approve(payload: DesktopApproval, response: Response, user: SessionUser = Depends(get_current_user)):
    if not settings.auth_native_pkce_enabled:
        desktop_pkce_enabled()
    code, stamp = token_urlsafe(32), int(time())
    with get_db() as conn:
        row = conn.execute("""UPDATE auth_desktop_grants SET code_hash=?,session_id=?,expires=?
                              WHERE request_id=? AND code_hash IS NULL AND expires>? AND (port>0 AND ? OR port=0 AND ?)
                              RETURNING port,state""",
                           (hash_opaque_token(code), user.session_id, stamp + 60, payload.request_id, stamp,
                            settings.auth_desktop_pkce_enabled, settings.auth_native_pkce_enabled)).fetchone()
        if not row:
            raise HTTPException(410, "This desktop sign-in request expired. Start again in the app.")
    response.headers["Cache-Control"] = "no-store"
    callback = f"http://127.0.0.1:{row['port']}/callback" if row["port"] else "finapp://auth/callback"
    query = urlencode({"code": code, "state": row["state"]})
    result = {"callback": f"{callback}?{query}"}
    if not row["port"]:
        result["universal_callback"] = f"{settings.auth_public_url.rstrip('/')}/app/auth/callback?{query}"
    return result


@router.post("/desktop/token", response_model=AuthResponse, dependencies=[Depends(desktop_pkce_enabled), *browser_write])
def desktop_token(payload: DesktopToken, request: Request, response: Response):
    return exchange_client(payload, request, response, payload.port)


def native_pkce_enabled():
    url = urlsplit(settings.auth_public_url)
    if not settings.auth_native_pkce_enabled or not url.hostname or url.scheme != "https":
        raise HTTPException(404, "Native browser sign-in is unavailable.")


@router.post("/client/start", dependencies=[Depends(native_pkce_enabled), *browser_write])
def native_start(payload: ClientAuthorize, request: Request, response: Response):
    return authorize_client(payload, request, response, 0)


@router.post("/client/token", response_model=AuthResponse, dependencies=[Depends(native_pkce_enabled), *browser_write])
def native_token(payload: ClientToken, request: Request, response: Response):
    return exchange_client(payload, request, response, 0)


def exchange_client(payload, request, response, port):
    identity.throttle(request, "client_pkce_token", 30)
    challenge = urlsafe_b64encode(sha256(payload.verifier.encode()).digest()).rstrip(b"=").decode()
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        grant = conn.execute(
            """SELECT g.*, s.user_id, s.expires_at, s.revoked_at FROM auth_desktop_grants g
               JOIN user_sessions s ON s.id=g.session_id WHERE g.code_hash=? AND g.expires>? AND g.port=?""",
            (hash_opaque_token(payload.code), int(time()), port),
        ).fetchone()
        if not grant or not hmac.compare_digest(grant["challenge"], challenge) or (
            port == 0 and not hmac.compare_digest(grant["state"], payload.state)
        ):
            raise HTTPException(400, "Invalid or expired desktop authorization.")
        conn.execute("DELETE FROM auth_desktop_grants WHERE request_id=?", (grant["request_id"],))
        account = conn.execute("SELECT * FROM users WHERE id=?", (grant["user_id"],)).fetchone()
    if not identity.eligible(account) or grant["revoked_at"] or grant["expires_at"] <= devices.now().isoformat():
        raise HTTPException(401, "Sign in again in the browser.")
    return signed_in(request, response, account, devices.NativeDevice.model_validate_json(grant["device_json"]))


PASSKEY_COOKIE = "trade_passkey_challenge"


def passkey_options(request, response, user=None):
    identity.throttle(request, "passkey_options", 25)
    key, options = auth_passkeys.begin(request, user)
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(PASSKEY_COOKIE, key, path=f"{devices.AUTH_PATH}/passkeys", max_age=300,
                        httponly=True, secure=settings.session_cookie_secure, samesite="strict")
    return options


@router.post("/passkeys/register/options", dependencies=browser_write)
def register_passkey_options(request: Request, response: Response, user: SessionUser = Depends(get_current_user)):
    require_browser_login(request)
    if request.headers.get("authorization"):
        raise HTTPException(403, "Register a passkey from the signed-in browser.")
    return passkey_options(request, response, user)


@router.post("/passkeys/register", status_code=204, dependencies=browser_write)
def register_passkey(payload: PasskeyResponse, request: Request, user: SessionUser = Depends(get_current_user)):
    require_browser_login(request)
    if request.headers.get("authorization"):
        raise HTTPException(403, "Register a passkey from the signed-in browser.")
    identity.throttle(request, "passkey_verify", 25)
    auth_passkeys.finish(request, request.cookies.get(PASSKEY_COOKIE, ""), payload.credential, user)


@router.post("/passkeys/login/options", dependencies=browser_write)
def login_passkey_options(request: Request, response: Response):
    require_browser_login(request)
    return passkey_options(request, response)


@router.post("/passkeys/login", response_model=AuthResponse, dependencies=browser_write)
def login_passkey(payload: PasskeyResponse, request: Request, response: Response):
    require_browser_login(request)
    identity.throttle(request, "passkey_verify", 25)
    row = auth_passkeys.finish(request, request.cookies.get(PASSKEY_COOKIE, ""), payload.credential)
    return signed_in(request, response, row)


@router.post("/code/send", status_code=204, dependencies=[*browser_write, Depends(auth_hardening.verify_signature)])
async def send_code(payload: CodeSend, request: Request):
    require_browser_login(request)
    target = identity.email_address(payload.target) if payload.channel == "email" else identity.phone_number(payload.target)
    if payload.purpose == "register":
        if not settings.auth_hardening_enabled or payload.channel != "email":
            raise HTTPException(422, "Registration verification requires an email address.")
        auth_hardening.reject_disposable(target)
    if settings.auth_hardening_enabled:
        device = auth_hardening.installation(request)
        identity.throttle(request, "turnstile_send_code", 30)
        await auth_hardening.verify_human(request, payload.captcha_token, "send-code")
        await auth_hardening.rate_limit(request, "send-code", target, device)
    await identity.send_code(payload.channel, target, request, purpose=payload.purpose)


@router.post("/code/verify", response_model=AuthResponse, dependencies=browser_write)
def verify_code(payload: CodeVerify, request: Request, response: Response, user: SessionUser | None = Depends(get_optional_user)):
    require_browser_login(request, payload.device)
    if payload.link and not user:
        raise HTTPException(401, "Sign in before linking an account.")
    row = identity.verify_code(payload.channel, payload.target, payload.code, request, user.id if user and payload.link else None)
    if user and payload.link:
        return AuthResponse(user=user)
    if auth_totp.require_login_factor(response, row, payload.totp, native=payload.device is not None):
        return AuthResponse(totp_required=True)
    return signed_in(request, response, row, payload.device)


@router.post("/device-code", dependencies=browser_write)
def create_device_code(device: devices.NativeDevice, request: Request, response: Response):
    require_browser_login(request, device)
    identity.throttle(request, "device_code", 15)
    stamp = int(time())
    secret = token_urlsafe(32)
    with get_db() as conn:
        conn.execute("DELETE FROM auth_device_codes WHERE expires<=?", (stamp,))
        while True:
            user_code = "".join(choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(8))
            if conn.execute("INSERT OR IGNORE INTO auth_device_codes VALUES(?,?,?,NULL,?,?)",
                            (hash_opaque_token(secret), user_code, device.model_dump_json(), stamp + 600, stamp + 5)).rowcount:
                break
    response.headers["Cache-Control"] = "no-store"
    return {"device_code": secret, "user_code": user_code, "verification_uri": f"{settings.auth_public_url.rstrip('/')}/?device=1",
            "expires_in": 600, "interval": 5}


@router.post("/device-authorize", status_code=204, dependencies=browser_write)
def approve_device(payload: DeviceApproval, request: Request, user: SessionUser = Depends(get_current_user)):
    identity.throttle(request, "device_authorize", 12, target=user.id)
    with get_db() as conn:
        updated = conn.execute("UPDATE auth_device_codes SET user_id=? WHERE user_code=? AND expires>? AND user_id IS NULL",
                               (user.id, payload.user_code, int(time()))).rowcount
    if not updated:
        raise HTTPException(404, "This device code is unavailable.")


@router.post("/device-token", response_model=AuthResponse, dependencies=browser_write)
def exchange_device(payload: DevicePoll, request: Request, response: Response):
    now, digest = int(time()), hash_opaque_token(payload.device_code)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM auth_device_codes WHERE digest=? AND expires>?", (digest, now)).fetchone()
        if row is None:
            raise HTTPException(400, "expired_token")
        if now < row["next_poll"]:
            raise HTTPException(429, "slow_down", headers={"Retry-After": str(row["next_poll"] - now)})
        if row["user_id"]:
            conn.execute("DELETE FROM auth_device_codes WHERE digest=?", (digest,))
            account = conn.execute("SELECT * FROM users WHERE id=?", (row["user_id"],)).fetchone()
        else:
            conn.execute("UPDATE auth_device_codes SET next_poll=? WHERE digest=?", (now + 5, digest))
            account = None
    if not row["user_id"]:
        raise HTTPException(409, "authorization_pending")
    if not identity.eligible(account):
        raise HTTPException(401, "This account is unavailable.")
    device = devices.NativeDevice.model_validate_json(row["device_json"])
    require_browser_login(request, device)
    return signed_in(request, response, account, device)


@router.post("/oauth/{provider}", dependencies=browser_write)
def begin_oauth(provider: Provider, request: Request, response: Response, link: bool = False,
                user: SessionUser | None = Depends(get_optional_user)):
    require_browser_login(request)
    if link and not user:
        raise HTTPException(401, "Sign in before linking an account.")
    if urlsplit(settings.auth_public_url).netloc != request.url.netloc:
        raise HTTPException(400, "Open the configured application URL to sign in with this provider.")
    identity.throttle(request, "phase8_oauth", 12)
    state, url = identity.oauth_start(provider, user if link else None)
    response.set_cookie(OAUTH_COOKIE, state, path=devices.AUTH_PATH, max_age=600, httponly=True,
                         samesite="none" if provider == "apple" else "lax",
                        secure=settings.session_cookie_secure)
    response.headers["Cache-Control"] = "no-store"
    return {"url": url}


@router.get("/oauth/{provider}/callback")
async def oauth_callback(provider: Provider, request: Request,
                         code: str = Query(default="", max_length=2048), state: str = Query(default="", max_length=80),
                         user: SessionUser | None = Depends(get_optional_user)):
    return await finish_oauth(provider, request, code, state, user)


@router.post("/oauth/apple/callback")
async def apple_callback(request: Request, code: str = Form(default="", max_length=2048),
                         state: str = Form(default="", max_length=80)):
    return await finish_oauth("apple", request, code, state, None)


async def finish_oauth(provider, request, code, state, user):
    response = RedirectResponse("/", status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    response.delete_cookie(OAUTH_COOKIE, path=devices.AUTH_PATH, samesite="none" if provider == "apple" else "lax", httponly=True,
                           secure=settings.session_cookie_secure)
    try:
        if not code or not state or not hmac.compare_digest(state, request.cookies.get(OAUTH_COOKIE, "")):
            raise HTTPException(400, "This sign-in request expired. Start again.")
        if settings.auth_web_memory_enabled and user is None and provider != "apple":
            user = await run_in_threadpool(devices.account_from_refresh_cookie, request)
        row, linking = await identity.oauth_finish(provider, state, code, user)
        if not linking:
            if auth_totp.require_login_factor(response, row):
                response.headers["Location"] = "/?account=1&totp=1"
            else:
                devices.sign_in(request, response, row)
    except HTTPException as exc:
        response.headers["Location"] = "/?" + urlencode({"panel": "ai", "auth_error": exc.detail})
    return response
