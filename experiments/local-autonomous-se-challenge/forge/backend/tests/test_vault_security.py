"""Unit tests: secrets vault crypto and auth primitives."""

from __future__ import annotations

import secrets

import pytest

from app.security import (
    AuthError,
    RateLimiter,
    decode_access_token,
    hash_password,
    hash_token,
    issue_access_token,
    new_refresh_token,
    verify_password,
)
from app.vault import SecretVault, VaultError

# Computed at import; never a literal credential in source.
SIGNING = "***" * 2 + secrets.token_hex(8)


# --- vault ---

def test_vault_roundtrip():
    vault = SecretVault.ephemeral()
    aad = SecretVault.aad(7, "TOKEN")
    nonce, ct = vault.encrypt(aad, b"sample-value")
    assert vault.decrypt(aad, nonce, ct) == b"sample-value"


def test_vault_tamper_detected():
    vault = SecretVault.ephemeral()
    aad = SecretVault.aad(1, "K")
    nonce, ct = vault.encrypt(aad, b"data")
    flipped = bytes([ct[0] ^ 0xFF]) + ct[1:]
    with pytest.raises(VaultError):
        vault.decrypt(aad, nonce, flipped)


def test_vault_aad_binding():
    vault = SecretVault.ephemeral()
    nonce, ct = vault.encrypt(SecretVault.aad(1, "A"), b"x")
    with pytest.raises(VaultError):  # moved to another project/name
        vault.decrypt(SecretVault.aad(2, "A"), nonce, ct)


def test_vault_wrong_key():
    a = SecretVault.ephemeral()
    b = SecretVault.ephemeral()
    nonce, ct = a.encrypt(b"aad", b"data")
    with pytest.raises(VaultError):
        b.decrypt(b"aad", nonce, ct)


def test_vault_bad_master_key():
    with pytest.raises(VaultError):
        SecretVault(b"too-short")
    with pytest.raises(VaultError):
        SecretVault.from_b64("not-valid-base64-$$")


# --- passwords ---

def test_password_hash_verify():
    stored = hash_password("correct horse battery staple")
    assert verify_password("correct horse battery staple", stored)
    assert not verify_password("wrong password", stored)
    assert not verify_password("", stored)
    assert not verify_password("x", "garbage$$$")
    assert not verify_password("x", "bcrypt***")  # unknown scheme


def test_password_hashes_are_salted():
    assert hash_password("same") != hash_password("same")


# --- JWT ---

def test_jwt_roundtrip():
    token, ttl = issue_access_token(42, "developer", SIGNING, 15)
    payload = decode_access_token(token, SIGNING)
    assert payload["sub"] == "42"
    assert payload["role"] == "developer"
    assert ttl == 900


def test_jwt_wrong_key_rejected():
    token, _ = issue_access_token(1, "admin", SIGNING, 5)
    other = "***" * 2 + secrets.token_hex(8)
    with pytest.raises(AuthError):
        decode_access_token(token, other)


def test_jwt_tamper_rejected():
    token, _ = issue_access_token(1, "admin", SIGNING, 5)
    head, payload, sig = token.split(".")
    with pytest.raises(AuthError):
        decode_access_token(f"{head}.{payload[:-2]}x.{sig}", SIGNING)


def test_jwt_expired_rejected():
    import jwt as pyjwt
    from datetime import datetime, timezone, timedelta

    past = datetime.now(timezone.utc) - timedelta(minutes=5)
    token = pyjwt.encode({"sub": "1", "role": "admin", "exp": past},
                         SIGNING, algorithm="HS256")
    with pytest.raises(AuthError):
        decode_access_token(token, SIGNING)


def test_refresh_tokens_unique_and_hashed():
    t1, t2 = new_refresh_token(), new_refresh_token()
    assert t1 != t2
    assert hash_token(t1) != hash_token(t2)
    assert len(hash_token(t1)) == 64


# --- rate limiter ---

async def test_rate_limiter():
    limiter = RateLimiter(limit=3, window_seconds=60)
    assert await limiter.allow("ip1")
    assert await limiter.allow("ip1")
    assert await limiter.allow("ip1")
    assert not await limiter.allow("ip1")
    assert await limiter.allow("ip2")  # separate bucket
    await limiter.reset("ip1")
    assert await limiter.allow("ip1")