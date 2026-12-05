"""Account-owned market-data and alert defaults. Secret values are write-only."""
import re

import httpx

from app.core.config import settings
from app.core.database import get_db
from app.core.secrets import SecretsManager
from app.services import alert_webhook
from app.services.managed_config_service import ProviderRuntimeState

MODELS = {
    "openai": ("https://api.openai.com/v1", ("gpt-4o-mini", "gpt-4.1-mini")),
    "deepseek": ("https://api.deepseek.com/v1", ("deepseek-chat",)),
}


def read(conn, owner):
    return conn.execute("SELECT finnhub_enc,webhook_enc FROM terminal_connections WHERE user_id=?", (owner,)).fetchone()


def overview(owner):
    with get_db() as conn:
        row = read(conn, owner)
    webhook = row["webhook_enc"] if row else None
    host = alert_webhook.endpoint(SecretsManager(settings).decrypt(webhook)).host if webhook else None
    return {"finnhub_configured": bool(row and row["finnhub_enc"]), "webhook_host": host}


def write(owner, values):
    token_value, webhook_value = values.get("finnhub_token"), values.get("webhook_url")
    if token_value is not None and not re.fullmatch(r"[A-Za-z0-9_-]{8,256}", token_value):
        raise ValueError("Enter a valid Finnhub token")
    if webhook_value is not None and not 1 <= len(webhook_value) <= 1800:
        raise ValueError("Enter a valid HTTPS webhook URL")
    secrets = SecretsManager(settings)
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = read(conn, owner)
        token = existing["finnhub_enc"] if existing else None
        webhook = existing["webhook_enc"] if existing else None
        if "finnhub_token" in values:
            token = secrets.encrypt(values["finnhub_token"]) if values["finnhub_token"] else None
        if "webhook_url" in values:
            webhook = secrets.encrypt(str(alert_webhook.endpoint(values["webhook_url"]))) if values["webhook_url"] else None
        conn.execute("""INSERT INTO terminal_connections VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET
                     finnhub_enc=excluded.finnhub_enc,webhook_enc=excluded.webhook_enc""", (owner, token, webhook))
    return overview(owner)


def webhook_default(conn, owner):
    row = read(conn, owner)
    if not row or not row["webhook_enc"]:
        raise ValueError("Configure an account webhook first")
    return alert_webhook.endpoint(SecretsManager(settings).decrypt(row["webhook_enc"]))


async def quote(owner, symbol):
    with get_db() as conn:
        row = read(conn, owner)
    if not row or not row["finnhub_enc"]:
        raise LookupError("Configure a Finnhub token first")
    token = SecretsManager(settings).decrypt(row["finnhub_enc"])
    async with httpx.AsyncClient(timeout=6, trust_env=False) as client:
        response = await client.get("https://finnhub.io/api/v1/quote", params={"symbol": symbol},
                                    headers={"X-Finnhub-Token": token})
        response.raise_for_status()
        body = response.json()
    price, stamp = body.get("c"), body.get("t")
    if not isinstance(price, (float, int)) or not 0 < price < 1e12 or not isinstance(stamp, int) or stamp <= 0:
        raise LookupError("Finnhub did not return a current quote for this symbol")
    return {"source": "Finnhub", "symbol": symbol, "price": price, "timestamp": stamp}


def model_config(owner):
    with get_db() as conn:
        row = conn.execute("SELECT provider,model FROM terminal_model_keys WHERE user_id=?", (owner,)).fetchone()
    return {"configured": dict(row) if row else None, "models": {provider: types for provider, (_, types) in MODELS.items()}}


def set_model(owner, provider, model, key):
    with get_db() as conn:
        if provider is None and model is None and key is None:
            conn.execute("DELETE FROM terminal_model_keys WHERE user_id=?", (owner,))
        else:
            if provider not in MODELS or model not in MODELS[provider][1]:
                raise ValueError("Select a supported model")
            if key is None or not re.fullmatch(r"[A-Za-z0-9_-]{8,256}", key):
                raise ValueError("Enter a valid model API key")
            conn.execute("""INSERT INTO terminal_model_keys VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET
                provider=excluded.provider,model=excluded.model,key_enc=excluded.key_enc""",
                (owner, provider, model, SecretsManager(settings).encrypt(key)))
    return model_config(owner)


def model_runtime(owner):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM terminal_model_keys WHERE user_id=?", (owner,)).fetchone()
    if row is None:
        return None
    url, supported = MODELS[row["provider"]]
    if row["model"] not in supported:
        raise ValueError("The configured model is unavailable")
    key = SecretsManager(settings).decrypt(row["key_enc"])
    return ProviderRuntimeState(row["provider"], url, row["model"], key, True, None, "")
