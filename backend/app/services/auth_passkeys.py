"""WebAuthn with discoverable credentials and mandatory local user verification."""
import json
from secrets import token_urlsafe
from time import time
from urllib.parse import urlsplit

from fastapi import HTTPException
from webauthn import (
    generate_authentication_options, generate_registration_options, options_to_json,
    verify_authentication_response, verify_registration_response,
)
from webauthn.helpers import parse_authentication_credential_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement, UserVerificationRequirement

from app.core.config import settings
from app.core.database import get_db


def origin():
    url = urlsplit(settings.auth_public_url)
    if not settings.auth_passkeys_enabled or not url.hostname or url.path not in {"", "/"} or url.query or url.fragment or url.username:
        return None
    if url.scheme == "https" or (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1"}):
        return f"{url.scheme}://{url.netloc}", url.hostname
    return None


def _relying_party(request):
    site = origin()
    if not site:
        raise HTTPException(503, "Passkeys are not configured.")
    if request.headers.get("origin", site[0]) != site[0] or request.url.netloc != urlsplit(site[0]).netloc:
        raise HTTPException(403, "Open the configured website to use passkeys.")
    return site


def begin(request, user=None):
    _, rp_id = _relying_party(request)
    with get_db() as conn:
        if user:
            registered = conn.execute("SELECT credential_id FROM auth_passkeys WHERE user_id=?", (user.id,)).fetchall()
            if len(registered) >= 20:
                raise HTTPException(429, "Passkey limit reached.")
            options = generate_registration_options(
                rp_id=rp_id, rp_name="Trade Dashboard", user_id=user.id.encode(), user_name=user.email,
                user_display_name=user.name, exclude_credentials=[PublicKeyCredentialDescriptor(id=row[0]) for row in registered],
                authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED,
                                                                        user_verification=UserVerificationRequirement.REQUIRED),
            )
        else:
            options = generate_authentication_options(rp_id=rp_id, user_verification=UserVerificationRequirement.REQUIRED)
        stamp, key = int(time()), token_urlsafe(32)
        conn.execute("DELETE FROM auth_passkey_challenges WHERE expires<=?", (stamp,))
        conn.execute("INSERT INTO auth_passkey_challenges VALUES(?,?,?,?,?)",
                     (key, options.challenge, "register" if user else "authenticate", user.session_id if user else None, stamp + 300))
    return key, json.loads(options_to_json(options))


def finish(request, key, credential, user=None):
    expected_origin, rp_id = _relying_party(request)
    with get_db() as conn:
        row = conn.execute(
            """DELETE FROM auth_passkey_challenges WHERE id=? AND purpose=? AND session_id IS ? AND expires>? RETURNING challenge""",
            (key, "register" if user else "authenticate", user.session_id if user else None, int(time())),
        ).fetchone()
    if not row:
        raise HTTPException(400, "The passkey request expired.")
    common = {"expected_challenge": row["challenge"], "expected_origin": expected_origin, "expected_rp_id": rp_id,
              "require_user_verification": True}
    try:
        with get_db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if user:
                result = verify_registration_response(credential=credential, **common)
                if conn.execute("SELECT COUNT(*) FROM auth_passkeys WHERE user_id=?", (user.id,)).fetchone()[0] >= 20:
                    raise HTTPException(429, "Passkey limit reached.")
                if not conn.execute("INSERT OR IGNORE INTO auth_passkeys VALUES(?,?,?,?)",
                                    (result.credential_id, user.id, result.credential_public_key, result.sign_count)).rowcount:
                    raise HTTPException(409, "Passkey is already registered.")
                return None
            assertion = parse_authentication_credential_json(credential)
            account = conn.execute(
                """SELECT u.*,p.public_key,p.sign_count FROM auth_passkeys p JOIN users u ON u.id=p.user_id
                   WHERE p.credential_id=? AND u.status='active' AND u.deleted_at IS NULL""", (assertion.raw_id,),
            ).fetchone()
            if not account or assertion.response.user_handle != account["id"].encode():
                raise HTTPException(401, "Passkey verification failed.")
            result = verify_authentication_response(
                credential=assertion, credential_public_key=account["public_key"], credential_current_sign_count=account["sign_count"],
                **common,
            )
            conn.execute("UPDATE auth_passkeys SET sign_count=? WHERE credential_id=?", (result.new_sign_count, assertion.raw_id))
        return account
    except (WebAuthnException, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(401, "Passkey verification failed.") from exc


def begin_step_up(request, user, *, purpose="autopilot_stepup"):
    _, rp_id = _relying_party(request)
    if not user.session_id:
        raise HTTPException(403, "A verified device session is required.")
    with get_db() as conn:
        credentials = conn.execute("SELECT credential_id FROM auth_passkeys WHERE user_id=?", (user.id,)).fetchall()
        if not credentials:
            raise HTTPException(403, "Register a passkey before using passkey verification.")
        key = token_urlsafe(32)
        options = generate_authentication_options(rp_id=rp_id, user_verification=UserVerificationRequirement.REQUIRED,
            allow_credentials=[PublicKeyCredentialDescriptor(id=row[0]) for row in credentials])
        now = int(time())
        conn.execute("DELETE FROM auth_passkey_challenges WHERE expires<=?", (now,))
        conn.execute("INSERT INTO auth_passkey_challenges VALUES(?,?,?,?,?)",
                     (key, options.challenge, purpose, user.session_id, now + 120))
    return key, json.loads(options_to_json(options))


def finish_step_up(request, user, key, credential, *, purpose="autopilot_stepup"):
    expected_origin, rp_id = _relying_party(request)
    with get_db() as conn:
        row = conn.execute("""DELETE FROM auth_passkey_challenges
            WHERE id=? AND purpose=? AND session_id=? AND expires>? RETURNING challenge
        """, (key, purpose, user.session_id, int(time()))).fetchone()
    if not row:
        raise HTTPException(400, "Step-up challenge expired or was already used.")
    try:
        assertion = parse_authentication_credential_json(credential)
        with get_db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            account = conn.execute("SELECT public_key,sign_count FROM auth_passkeys WHERE user_id=? AND credential_id=?",
                                   (user.id, assertion.raw_id)).fetchone()
            if not account or assertion.response.user_handle not in {None, user.id.encode()}:
                raise HTTPException(403, "Passkey is not bound to this account.")
            result = verify_authentication_response(credential=assertion, credential_public_key=account["public_key"],
                credential_current_sign_count=account["sign_count"], expected_challenge=row["challenge"],
                expected_origin=expected_origin, expected_rp_id=rp_id, require_user_verification=True)
            conn.execute("UPDATE auth_passkeys SET sign_count=? WHERE user_id=? AND credential_id=?",
                         (result.new_sign_count, user.id, assertion.raw_id))
    except (WebAuthnException, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(403, "Passkey verification failed.") from exc
