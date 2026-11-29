"""Password, verification-code, and OAuth sign-in with per-device sessions."""
import hmac
from secrets import choice, token_urlsafe
from time import time
from typing import Literal
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app.api.deps import SessionUser, get_current_user, get_optional_user
from app.api.routes.drawings import require_workspace_header
from app.core.config import settings
from app.core.database import get_db
from app.core.security import hash_opaque_token, hash_password, verify_password
from app.services import auth_identity as identity
from app.services import device_sessions as devices
from app.services import alert_routing
from app.services import auth_passkeys

router = APIRouter(prefix="/auth")
Provider = Literal["github", "google", "wechat", "apple"]
OAUTH_COOKIE = "trade_oauth_state"


class LoginRequest(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=256)
    device: devices.NativeDevice | None = None


class RegisterRequest(LoginRequest):
    name: str = Field(min_length=1, max_length=80, pattern=r"\S")
    password: str = Field(min_length=8, max_length=256)


class CodeTarget(BaseModel):
    channel: Literal["email", "sms"]
    target: str = Field(min_length=3, max_length=254)


class CodeVerify(CodeTarget):
    code: str = Field(pattern=r"^[0-9]{6}$")
    link: bool = False
    device: devices.NativeDevice | None = None


class AuthResponse(BaseModel):
    user: SessionUser
    tokens: devices.TokenPair | None = None


class RefreshRequest(BaseModel):
    refresh_token: str = Field(pattern=r"^[a-f0-9]{64}$")


class DeviceApproval(BaseModel):
    user_code: str = Field(pattern=r"^[A-Z0-9]{8}$")


class DevicePoll(BaseModel):
    device_code: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class DevicePush(BaseModel):
    channel: Literal["APNS", "FCM", "ANDROID_VENDOR"]
    token: str = Field(min_length=8, max_length=2048, pattern=r"^\S+$")


class PasskeyResponse(BaseModel):
    credential: dict


class AuthStatusResponse(BaseModel):
    authenticated: bool
    user: SessionUser | None = None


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
    allowed.update(item.strip() for item in settings.cors_origins.split(",") if item.strip() != "*")
    if origin not in allowed:
        raise HTTPException(403, "Untrusted request origin.")


browser_write = [Depends(require_origin), Depends(require_workspace_header)]


@router.post("/login", response_model=AuthResponse, dependencies=[Depends(require_origin)])
def login(payload: LoginRequest, request: Request, response: Response):
    email = identity.email_address(payload.email)
    identity.throttle(request, "phase8_password", 25)
    identity.throttle(request, "phase8_password", 10, target=email)
    with get_db() as conn:
        row = identity.account_by_email(conn, email)
    if not identity.eligible(row) or not row["password_hash"] or not verify_password(payload.password, row["password_hash"]):
        raise HTTPException(401, "Invalid email or password.")
    return signed_in(request, response, row, payload.device)


@router.post("/register", response_model=AuthResponse, dependencies=[Depends(require_origin)])
def register(payload: RegisterRequest, request: Request, response: Response):
    email = identity.email_address(payload.email)
    identity.throttle(request, "phase8_register", 10)
    password = hash_password(payload.password)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if identity.account_by_email(conn, email):
            raise HTTPException(409, "Email already registered.")
        row = identity.register_account(conn, payload.name.strip(), email, password)
    return signed_in(request, response, row, payload.device)


def signed_in(request, response, row, device=None):
    user, tokens = devices.sign_in(request, response, row, device)
    return AuthResponse(user=user, tokens=tokens)


@router.post("/refresh", response_model=AuthResponse, dependencies=browser_write)
def refresh(request: Request, response: Response, payload: RefreshRequest | None = None):
    user, tokens = devices.rotate(request, response, payload.refresh_token if payload else None)
    if not user:
        raise HTTPException(401, "Session expired. Sign in again.")
    return AuthResponse(user=user, tokens=tokens)


@router.post("/logout", dependencies=browser_write)
def logout(request: Request, response: Response, payload: RefreshRequest | None = None,
           user: SessionUser | None = Depends(get_optional_user)):
    devices.sign_out(request, response, user, payload.refresh_token if payload else None)
    return {"success": True}


@router.get("/session", response_model=AuthStatusResponse)
def get_session(response: Response, user: SessionUser | None = Depends(get_optional_user)):
    response.headers["Cache-Control"] = "no-store"
    return AuthStatusResponse(authenticated=user is not None, user=user)


@router.get("/me", response_model=SessionUser)
def me(response: Response, user: SessionUser = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    return user


@router.get("/devices", response_model=list[DeviceSession])
def list_devices(response: Response, user: SessionUser = Depends(get_current_user)):
    response.headers["Cache-Control"] = "no-store"
    with get_db() as conn:
        rows = conn.execute(
            """SELECT id,platform,device_name,ip_address,user_agent,created_at,expires_at,last_seen_at FROM user_sessions WHERE user_id=?
               AND revoked_at IS NULL AND expires_at>? ORDER BY created_at DESC LIMIT 50""",
            (user.id, devices.now().isoformat()),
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
def sign_in_methods():
    return identity.methods() | {"passkey": auth_passkeys.origin() is not None}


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
    if request.headers.get("authorization"):
        raise HTTPException(403, "Register a passkey from the signed-in browser.")
    return passkey_options(request, response, user)


@router.post("/passkeys/register", status_code=204, dependencies=browser_write)
def register_passkey(payload: PasskeyResponse, request: Request, user: SessionUser = Depends(get_current_user)):
    if request.headers.get("authorization"):
        raise HTTPException(403, "Register a passkey from the signed-in browser.")
    identity.throttle(request, "passkey_verify", 25)
    auth_passkeys.finish(request, request.cookies.get(PASSKEY_COOKIE, ""), payload.credential, user)


@router.post("/passkeys/login/options", dependencies=browser_write)
def login_passkey_options(request: Request, response: Response):
    return passkey_options(request, response)


@router.post("/passkeys/login", response_model=AuthResponse, dependencies=browser_write)
def login_passkey(payload: PasskeyResponse, request: Request, response: Response):
    identity.throttle(request, "passkey_verify", 25)
    row = auth_passkeys.finish(request, request.cookies.get(PASSKEY_COOKIE, ""), payload.credential)
    return signed_in(request, response, row)


@router.post("/code/send", status_code=204, dependencies=browser_write)
async def send_code(payload: CodeTarget, request: Request):
    await identity.send_code(payload.channel, payload.target, request)


@router.post("/code/verify", response_model=AuthResponse, dependencies=browser_write)
def verify_code(payload: CodeVerify, request: Request, response: Response, user: SessionUser | None = Depends(get_optional_user)):
    if payload.link and not user:
        raise HTTPException(401, "Sign in before linking an account.")
    row = identity.verify_code(payload.channel, payload.target, payload.code, request, user.id if user and payload.link else None)
    return AuthResponse(user=user) if user and payload.link else signed_in(request, response, row, payload.device)


@router.post("/device-code", dependencies=browser_write)
def create_device_code(device: devices.NativeDevice, request: Request, response: Response):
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
    return signed_in(request, response, account, devices.NativeDevice.model_validate_json(row["device_json"]))


@router.post("/oauth/{provider}", dependencies=browser_write)
def begin_oauth(provider: Provider, request: Request, response: Response, link: bool = False,
                user: SessionUser | None = Depends(get_optional_user)):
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
        row, linking = await identity.oauth_finish(provider, state, code, user)
        if not linking:
            devices.sign_in(request, response, row)
    except HTTPException as exc:
        response.headers["Location"] = "/?" + urlencode({"panel": "ai", "auth_error": exc.detail})
    return response
