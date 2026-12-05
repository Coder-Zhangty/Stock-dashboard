"""RFC 6238 authenticator enrollment and one-time sign-in challenges."""
import base64
import hmac
from secrets import token_bytes, token_urlsafe
from time import time
from urllib.parse import quote, urlencode

from fastapi import HTTPException

from app.core.config import settings
from app.core.database import get_db
from app.core.secrets import SecretsManager
from app.core.security import hash_opaque_token
from app.services import device_sessions

COOKIE = "trade_totp_login"


def step_for(secret, code, last_step=-1):
    key = base64.b32decode(secret)
    current = int(time()) // 30
    for step in range(current - 1, current + 2):
        digest = hmac.digest(key, step.to_bytes(8, "big"), "sha1")
        offset = digest[-1] & 15
        number = (int.from_bytes(digest[offset:offset + 4], "big") & 0x7fffffff) % 1_000_000
        if step > last_step and hmac.compare_digest(f"{number:06}", code):
            return step
    raise HTTPException(422, "Invalid or already used authenticator code.")


def active(conn, owner):
    return conn.execute("SELECT * FROM auth_totp WHERE user_id=?", (owner,)).fetchone()


def check(conn, owner, row, code):
    if row is not None:
        step = step_for(SecretsManager(settings).decrypt(row["secret_enc"]), code, row["last_step"])
        conn.execute("UPDATE auth_totp SET last_step=? WHERE user_id=?", (step, owner))


def begin_setup(user):
    secret = base64.b32encode(token_bytes(20)).decode()
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if active(conn, user.id):
            raise HTTPException(409, "An authenticator is already enabled.")
        conn.execute("INSERT OR REPLACE INTO auth_totp_setup VALUES(?,?,?)",
                     (user.session_id, SecretsManager(settings).encrypt(secret), int(time()) + 300))
    uri = f"otpauth://totp/{quote('Trade Dashboard:' + user.email, safe='')}?"
    return {"secret": secret, "uri": uri + urlencode({"secret": secret, "issuer": "Trade Dashboard"})}


def configure(user, code, enable):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = active(conn, user.id)
        if enable:
            setup = conn.execute("SELECT * FROM auth_totp_setup WHERE session_id=? AND expires>?",
                                 (user.session_id, int(time()))).fetchone()
            if current or not setup:
                raise HTTPException(409, "Start authenticator setup again.")
            step = step_for(SecretsManager(settings).decrypt(setup["secret_enc"]), code)
            conn.execute("INSERT INTO auth_totp VALUES(?,?,?)", (user.id, setup["secret_enc"], step))
            conn.execute("DELETE FROM auth_totp_setup WHERE session_id=?", (user.session_id,))
        else:
            if not current:
                return
            check(conn, user.id, current, code)
            conn.execute("DELETE FROM auth_totp WHERE user_id=?", (user.id,))
        revoke_others(conn, user)


def revoke_others(conn, user):
    conn.execute("UPDATE users SET security_revision=security_revision+1 WHERE id=?", (user.id,))
    conn.execute("UPDATE user_sessions SET revoked_at=? WHERE user_id=? AND id<>? AND revoked_at IS NULL",
                 (device_sessions.now().isoformat(), user.id, user.session_id))
    conn.execute("DELETE FROM auth_totp_login WHERE user_id=?", (user.id,))
    conn.execute("DELETE FROM auth_device_codes WHERE user_id=?", (user.id,))
    conn.execute("DELETE FROM auth_desktop_grants WHERE session_id IN (SELECT id FROM user_sessions WHERE user_id=?)", (user.id,))


def require_login_factor(response, row, code="", native=False):
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        factor = active(conn, row["id"])
        if factor is None:
            return False
        if code:
            check(conn, row["id"], factor, code)
            return False
        if native:
            raise HTTPException(403, "Use the system browser or supply an authenticator code.")
        stamp = int(time())
        token = token_urlsafe(32)
        conn.execute("DELETE FROM auth_totp_login WHERE expires<=?", (stamp,))
        conn.execute("INSERT INTO auth_totp_login VALUES(?,?,?,?)",
                     (hash_opaque_token(token), row["id"], stamp + 300, row["password_hash"]))
    response.set_cookie(COOKIE, token, path=device_sessions.AUTH_PATH, httponly=True, secure=settings.session_cookie_secure,
                        samesite="lax", max_age=300)
    return True


def complete_login(token, code):
    digest = hash_opaque_token(token)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("""SELECT u.* FROM auth_totp_login c JOIN users u ON u.id=c.user_id
            WHERE c.digest=? AND c.expires>? AND u.password_hash IS c.password_hash""", (digest, int(time()))).fetchone()
        factor = active(conn, row["id"]) if row is not None else None
        if factor is None:
            raise HTTPException(422, "The sign-in attempt expired. Sign in again.")
        check(conn, row["id"], factor, code)
        conn.execute("DELETE FROM auth_totp_login WHERE digest=?", (digest,))
        return row
