"""Authorize the Futu quote adapter from a trusted terminal, including over SSH."""
import base64
import getpass
import hashlib
import hmac
import secrets
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from app.core.config import settings
from app.services.futu_quotes import API_URL, FutuError, require_quote_scope, save_grant

REDIRECT_URI = "http://localhost:60355/callback"


def authorization_code(callback, state):
    target, expected = urlsplit(callback.strip()), urlsplit(REDIRECT_URI)
    if (target.scheme, target.netloc, target.path) != (expected.scheme, expected.netloc, expected.path):
        raise FutuError("Paste the full localhost callback URL from the browser address bar.")
    query = parse_qs(target.query)
    if query.get("error") or len(query.get("state", [])) != 1 or not hmac.compare_digest(
        query["state"][0].encode(), state.encode(),
    ) or len(query.get("code", [])) != 1:
        raise FutuError("Futu authorization was cancelled, incomplete, or did not match this session.")
    return query["code"][0]


def main():
    if not settings.futu_oauth_file:
        raise FutuError("Set FUTU_OAUTH_FILE to a private, persistent path and run this command there.")
    path = Path(settings.futu_oauth_file)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    with httpx.Client(timeout=12) as client:
        register = client.post(f"{API_URL}/oauth2/register", json={
            "client_name": "Trade Dashboard - Read-only Quotes",
            "redirect_uris": [REDIRECT_URI],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "scope": "quote:read",
        })
        if not register.is_success:
            raise FutuError(f"Futu OAuth client registration failed (HTTP {register.status_code}).")
        client_id = register.json()["client_id"]
        query = urlencode({"client_id": client_id, "redirect_uri": REDIRECT_URI, "response_type": "code",
                           "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
                           "scope": "quote:read"})
        print("Open this link in your own browser and approve only quote:read:")
        print(f"{API_URL}/oauth2/authorize/confirm?{query}", flush=True)
        print("The localhost page does not need to load. Copy the complete address from the browser.")
        callback = getpass.getpass("Paste the localhost callback URL here (hidden): ")
        response = client.post(f"{API_URL}/oauth2/token", data={
            "grant_type": "authorization_code", "code": authorization_code(callback, state),
            "client_id": client_id, "redirect_uri": REDIRECT_URI, "code_verifier": verifier,
        })
        if not response.is_success:
            raise FutuError(f"Futu did not accept the authorization code (HTTP {response.status_code}).")
        payload = response.json()
        require_quote_scope(payload["scope"])
        refresh = payload.get("refresh_token")
        if not isinstance(refresh, str) or not refresh:
            raise FutuError("Futu did not return a refresh token.")
        save_grant(settings, client_id, refresh)
    print("Futu read-only authorization saved. Reload Trade Dashboard to pick up the configured markets.")


if __name__ == "__main__":
    try:
        main()
    except (FutuError, httpx.HTTPError, OSError, ValueError, KeyError) as error:
        raise SystemExit(str(error) if isinstance(error, FutuError) else f"Futu authorization failed ({type(error).__name__}).")
