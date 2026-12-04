from __future__ import annotations

import base64
import hashlib
import os

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import Settings


def _derive_fernet_key(secret: str) -> bytes:
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


class SecretsManager:
    def __init__(self, settings: Settings):
        secret = settings.config_encryption_secret or settings.jwt_secret
        self._fernet = Fernet(_derive_fernet_key(secret))
        self._wrapping_cipher = AESGCM(hashlib.sha256(b"trade-dashboard:secrets:v2:" + secret.encode()).digest())

    def encrypt(self, value: str) -> str:
        key = AESGCM.generate_key(bit_length=256)
        wrap_nonce, data_nonce = os.urandom(12), os.urandom(12)
        wrapped_key = self._wrapping_cipher.encrypt(wrap_nonce, key, b"trade-dashboard:wrapped-key:v2")
        data = AESGCM(key).encrypt(data_nonce, value.encode(), b"trade-dashboard:secret:v2")
        return "v2:" + base64.urlsafe_b64encode(wrap_nonce + wrapped_key + data_nonce + data).decode("ascii")

    def decrypt(self, value: str) -> str:
        try:
            if value.startswith("v2:"):
                blob = base64.b64decode(value[3:], altchars=b"-_", validate=True)
                if len(blob) < 88:
                    raise ValueError("Invalid encrypted envelope.")
                key = self._wrapping_cipher.decrypt(blob[:12], blob[12:60], b"trade-dashboard:wrapped-key:v2")
                return AESGCM(key).decrypt(blob[60:72], blob[72:], b"trade-dashboard:secret:v2").decode("utf-8")
            return self._fernet.decrypt(value.encode("utf-8")).decode("utf-8")
        except (InvalidToken, InvalidTag, ValueError) as exc:
            raise ValueError("Stored secret could not be decrypted.") from exc

    @staticmethod
    def mask(value: str | None) -> str | None:
        if not value:
            return None
        if len(value) <= 8:
            return "*" * len(value)
        return f"{value[:4]}****{value[-4:]}"
