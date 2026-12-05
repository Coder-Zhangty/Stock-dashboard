"""Provider-specific delivery for APNs and FCM HTTP v1."""
import asyncio
import json
import re
from functools import lru_cache
from pathlib import Path
from time import time
from uuid import UUID

import httpx
import jwt

from app.core.config import settings

FCM_AUTH_URL = "https://oauth2.googleapis.com/token"
FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"


def _outcome(response):
    if response.is_success:
        return "delivered"
    if response.status_code in {408, 429} or response.status_code >= 500:
        return "retry"
    return "unavailable"


def _response_json(response):
    try:
        body = response.json()
        return body if isinstance(body, dict) else {}
    except ValueError:
        return {}


@lru_cache(maxsize=4)
def _apns_token(key_path, key_id, team_id, issued_at):
    return jwt.encode({"iss": team_id, "iat": issued_at}, Path(key_path).read_bytes(), algorithm="ES256", headers={"kid": key_id})


class MobilePush:
    """Share provider authentication across all notifications in one dispatch pass."""

    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self.fcm_auth = None
        self.credentials = asyncio.Lock()

    async def apns(self, token, notice):
        if not all((settings.alert_apns_team_id, settings.alert_apns_key_id, settings.alert_apns_key_file, settings.alert_apns_topic)):
            return "unavailable"
        if not re.fullmatch(r"[a-fA-F0-9]{16,256}", token):
            return "invalid"
        issued = int(time()) // 1800 * 1800
        authorization = await asyncio.to_thread(_apns_token, settings.alert_apns_key_file, settings.alert_apns_key_id,
                                                 settings.alert_apns_team_id, issued)
        host = "api.sandbox.push.apple.com" if settings.alert_apns_sandbox else "api.push.apple.com"
        response = await self.client.post(f"https://{host}/3/device/{token}", headers={
            "authorization": f"bearer {authorization}", "apns-topic": settings.alert_apns_topic,
            "apns-push-type": "alert", "apns-priority": "10", "apns-id": str(UUID(notice["event_id"])),
        }, json={"aps": {"alert": {"title": notice["title"], "body": notice["message"][:500]}, "sound": "default"},
                 "deep_link": notice["deep_link"], "event_id": notice["event_id"]})
        if response.status_code == 410 or response.status_code == 400 and _response_json(response).get("reason") == "BadDeviceToken":
            return "invalid"
        return _outcome(response)

    async def fcm(self, token, notice):
        path = settings.alert_fcm_service_account_file
        if not path:
            return "unavailable"
        async with self.credentials:
            if self.fcm_auth is None:
                account = json.loads(await asyncio.to_thread(Path(path).read_bytes))
                project = account["project_id"]
                if not isinstance(project, str) or not re.fullmatch(r"[a-z0-9-]{3,63}", project):
                    return "unavailable"
                stamp = int(time())
                message = jwt.encode(
                    {"iss": account["client_email"], "scope": FCM_SCOPE, "aud": FCM_AUTH_URL, "iat": stamp, "exp": stamp + 900},
                    account["private_key"], algorithm="RS256",
                )
                grant = await self.client.post(FCM_AUTH_URL, data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": message,
                })
                if not grant.is_success:
                    return _outcome(grant)
                access = _response_json(grant).get("access_token")
                if not isinstance(access, str) or not access:
                    return "unavailable"
                self.fcm_auth = (project, access)
            project, access = self.fcm_auth
        response = await self.client.post(f"https://fcm.googleapis.com/v1/projects/{project}/messages:send",
            headers={"authorization": f"Bearer {access}"}, json={"message": {
                "token": token, "notification": {"title": notice["title"], "body": notice["message"][:500]},
                "android": {"priority": "high", "notification": {
                    "sound": "default", "tag": notice["event_id"], "channel_id": "trade_alerts"}},
                "data": {"deep_link": notice["deep_link"], "event_id": notice["event_id"]},
            }})
        error = _response_json(response).get("error", {})
        if response.status_code == 404 and isinstance(error, dict) and any(
            item.get("errorCode") == "UNREGISTERED" for item in (error.get("details") or []) if isinstance(item, dict)
        ):
            return "invalid"
        return _outcome(response)
