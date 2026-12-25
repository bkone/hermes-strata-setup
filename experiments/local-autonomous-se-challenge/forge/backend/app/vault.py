"""Secrets vault: AES-256-GCM envelope encryption at rest.

Plaintext never touches the database. Each secret is encrypted with a random
nonce and bound to (project_id, name) via GCM additional authenticated data,
so a row moved to another project or renamed is detected on decrypt.
"""

from __future__ import annotations

import base64
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MASTER_KEY_LEN = 32
NONCE_LEN = 12


class VaultError(Exception):
    """Decrypt failure: wrong key, tampered ciphertext, or bad AAD binding."""


class SecretVault:
    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != MASTER_KEY_LEN:
            raise VaultError(f"master key must be {MASTER_KEY_LEN} bytes")
        self._aes = AESGCM(master_key)

    @classmethod
    def from_b64(cls, encoded: str) -> SecretVault:
        try:
            raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        except Exception as exc:
            raise VaultError("FORGE_MASTER_KEY is not valid base64") from exc
        return cls(raw)

    @classmethod
    def ephemeral(cls) -> SecretVault:
        """Dev/test helper: random key. Production must supply a stable key."""
        return cls(secrets.token_bytes(MASTER_KEY_LEN))

    @staticmethod
    def aad(project_id: int, name: str) -> bytes:
        return f"{project_id}:{name}".encode("utf-8")

    def encrypt(self, aad: bytes, plaintext: bytes) -> tuple[bytes, bytes]:
        """Returns (nonce, ciphertext)."""
        nonce = secrets.token_bytes(NONCE_LEN)
        ct = self._aes.encrypt(nonce, plaintext, aad)
        return nonce, ct

    def decrypt(self, aad: bytes, nonce: bytes, ciphertext: bytes) -> bytes:
        try:
            return self._aes.decrypt(nonce, ciphertext, aad)
        except Exception as exc:
            raise VaultError("secret could not be decrypted (tampered or wrong key)") from exc