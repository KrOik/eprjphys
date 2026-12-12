"""EPV1 authenticated storage and request-local vault keys."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from contextlib import contextmanager
from contextvars import ContextVar

import numpy as np

MAGIC_EPV1 = b"EPV1"
NONCE_LEN = 24
TAG_LEN = 32
_PROCESS_KEY = secrets.token_bytes(32)
_scope = ContextVar("vault_key", default=_PROCESS_KEY)


class VaultDecryptionError(ValueError):
    """Missing key, invalid envelope or failed authentication."""


def process_vault_key() -> bytes:
    return _PROCESS_KEY


def current_vault_key() -> bytes:
    return _scope.get()


@contextmanager
def vault_key_scope(key: bytes):
    if len(key) != 32:
        raise ValueError("Expected a 256-bit vault key")
    token = _scope.set(key)
    try:
        yield
    finally:
        _scope.reset(token)


def hkdf_sha256(master_key: bytes, *, salt: bytes, info: bytes) -> bytes:
    """RFC 5869 extract and expand to two SHA-256 blocks."""
    prk = hmac.digest(salt, master_key, "sha256")
    first = hmac.digest(prk, info + b"\x01", "sha256")
    return first + hmac.digest(prk, first + info + b"\x02", "sha256")


def _xor(key: bytes, nonce: bytes, data: bytes) -> bytes:
    stream = hashlib.shake_256(b"eprjphys/shake256-ctr/v1\x00" + key + nonce).digest(len(data))
    return np.bitwise_xor(np.frombuffer(stream, np.uint8), np.frombuffer(data, np.uint8)).tobytes()


def _tag(key: bytes, nonce: bytes, aad: bytes, data: bytes) -> bytes:
    mac = hmac.new(key, MAGIC_EPV1 + nonce + len(aad).to_bytes(8, "big"), "sha256")
    mac.update(aad)
    mac.update(len(data).to_bytes(8, "big"))
    mac.update(data)
    return mac.digest()


def is_sealed_bytes(data: bytes) -> bool:
    return len(data) >= 4 + NONCE_LEN + TAG_LEN and data.startswith(MAGIC_EPV1)


def seal_bytes(
    key: bytes, plaintext: bytes, *, aad: bytes = b"", context: bytes = b"default"
) -> bytes:
    if len(key) != 32:
        raise ValueError("Expected a 256-bit vault key")
    nonce = secrets.token_bytes(NONCE_LEN)
    keys = hkdf_sha256(key, salt=nonce, info=context)
    data = _xor(keys[:32], nonce, plaintext)
    return MAGIC_EPV1 + nonce + _tag(keys[32:], nonce, aad, data) + data


def open_bytes(key: bytes, blob: bytes, *, aad: bytes = b"", context: bytes = b"default") -> bytes:
    if len(key) != 32 or not is_sealed_bytes(blob):
        raise VaultDecryptionError("Invalid EPV1 envelope")
    nonce, tag, data = blob[4:28], blob[28:60], blob[60:]
    keys = hkdf_sha256(key, salt=nonce, info=context)
    if not hmac.compare_digest(tag, _tag(keys[32:], nonce, aad, data)):
        raise VaultDecryptionError("Vault authentication failed")
    return _xor(keys[:32], nonce, data)


def blind_cache_id(vault_key: bytes, logical_key: str) -> str:
    return hmac.digest(vault_key, logical_key.encode(), "sha256").hex()


def vault_key_fingerprint(vault_key: bytes | None = None) -> str:
    return blind_cache_id(vault_key or current_vault_key(), "eprjphys/fingerprint/v1")


class EphemeralSecretBox:
    def __init__(self):
        self._key = secrets.token_bytes(32)

    def seal(self, data: bytes, *, aad: bytes) -> bytes:
        return seal_bytes(self._key, data, aad=aad, context=b"board-memory")

    def open(self, data: bytes, *, aad: bytes) -> bytes:
        return open_bytes(self._key, data, aad=aad, context=b"board-memory")
