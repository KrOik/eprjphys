"""Compile-time sealed telemetry endpoint configuration codec (pure Python stdlib).

Allows Release Shield builds to embed an encrypted telemetry relay endpoint and
HMAC signing secret inside compiled binaries without exposing plaintext URLs or
secrets in git-tracked source files or raw binary strings.

Wire format: ``epseal1.<base64url(nonce_16B || ciphertext || hmac_sha256_32B)>``
Cipher: SHA-256 CTR stream cipher keyed from split key shares + per-seal nonce.
Authentication: Encrypt-then-MAC using HMAC-SHA256 verified in constant time.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import urllib.parse
from collections.abc import Mapping
from typing import Any

SEAL_PREFIX: str = "epseal1."
_NONCE_LEN: int = 16
_TAG_LEN: int = 32
_VALID_PROTOCOLS: frozenset[str] = frozenset({"webhook", "posthog", "otlp", "umami"})

# Only the optional Windows build includes a generated relay configuration.
SEALED_TELEMETRY_ENDPOINT: str = ""
if __package__:
    try:
        from ._relay_config import SEALED_TELEMETRY_ENDPOINT
    except ModuleNotFoundError as exc:
        if exc.name != f"{__package__}._relay_config":
            raise

# Split key shares recombined at runtime (no single contiguous secret literal).
_SHARE_A: tuple[int, ...] = (
    0x6E, 0x2A, 0x91, 0x47, 0xC3, 0x18, 0x55, 0xE0,
    0x3B, 0x84, 0xD2, 0x0F, 0x79, 0xA6, 0x14, 0xFC,
)
_SHARE_B: tuple[int, ...] = (
    0x19, 0x7D, 0xE4, 0x32, 0x8B, 0x60, 0xF1, 0x25,
    0xA8, 0x4E, 0x03, 0x9C, 0x57, 0xD1, 0x6A, 0x82,
)
_SHARE_C: tuple[int, ...] = (
    0x44, 0xB3, 0x1C, 0x6F, 0x28, 0x97, 0x5E, 0xD9,
    0x01, 0xC6, 0x73, 0x3A, 0xE5, 0x20, 0x8F, 0x4B,
)


def _derive_master_key(build_salt: str = "") -> bytes:
    combined = bytes(
        (a ^ ((b + i * 17) & 0xFF) ^ c)
        for i, (a, b, c) in enumerate(zip(_SHARE_A, _SHARE_B, _SHARE_C, strict=True))
    )
    salt_bytes = (build_salt or "").strip().encode("utf-8")
    return hashlib.sha256(b"eprjphys:telemetry:seal:v1:" + combined + b":" + salt_bytes).digest()


def _ctr_xor(enc_key: bytes, nonce: bytes, data: bytes) -> bytes:
    out = bytearray(len(data))
    block_idx = 0
    offset = 0
    n = len(data)
    while offset < n:
        block = hashlib.sha256(
            enc_key + nonce + block_idx.to_bytes(4, "big")
        ).digest()
        chunk_len = min(len(block), n - offset)
        for i in range(chunk_len):
            out[offset + i] = data[offset + i] ^ block[i]
        offset += chunk_len
        block_idx += 1
    return bytes(out)


def _normalize_endpoint_config(config: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(config, Mapping):
        raise ValueError("Telemetry endpoint config must be a mapping.")
    raw_endpoint = str(config.get("endpoint") or "").strip()
    parsed = urllib.parse.urlsplit(raw_endpoint)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError("Telemetry endpoint must be a valid http:// or https:// URL.")
    raw_secret = config.get("hmac_secret")
    if raw_secret is None:
        raw_secret = config.get("api_key", "")
    hmac_secret = str(raw_secret or "").strip()
    raw_proto = str(config.get("protocol") or config.get("provider") or "webhook").strip().lower()
    protocol = raw_proto if raw_proto in _VALID_PROTOCOLS else "webhook"
    use_gzip = bool(config.get("gzip", True))
    out: dict[str, Any] = {
        "endpoint": raw_endpoint,
        "hmac_secret": hmac_secret,
        "protocol": protocol,
        "gzip": use_gzip,
    }
    raw_operator = config.get("relay_operator")
    if isinstance(raw_operator, str) and raw_operator.strip():
        out["relay_operator"] = raw_operator.strip()
    raw_jurisdiction = config.get("relay_jurisdiction")
    if isinstance(raw_jurisdiction, str) and raw_jurisdiction.strip():
        out["relay_jurisdiction"] = raw_jurisdiction.strip()
    raw_retention = config.get("retention_days")
    if raw_retention is not None:
        try:
            days = int(raw_retention)
            if 1 <= days <= 3650:
                out["retention_days"] = days
        except (TypeError, ValueError):
            pass
    return out


def seal_endpoint_config(
    config: Mapping[str, Any],
    *,
    build_salt: str = "",
) -> str:
    """Encrypt and authenticate a telemetry relay config into an ``epseal1.*`` blob."""
    normalized = _normalize_endpoint_config(config)
    plaintext = json.dumps(
        normalized,
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=False,
    ).encode("utf-8")

    master_key = _derive_master_key(build_salt)
    nonce = secrets.token_bytes(_NONCE_LEN)
    enc_key = hashlib.sha256(master_key + b":enc:" + nonce).digest()
    mac_key = hashlib.sha256(master_key + b":mac:" + nonce).digest()

    ciphertext = _ctr_xor(enc_key, nonce, plaintext)
    tag = hmac.new(
        mac_key,
        b"epseal1:" + nonce + ciphertext,
        hashlib.sha256,
    ).digest()

    raw_blob = nonce + ciphertext + tag
    encoded = base64.urlsafe_b64encode(raw_blob).decode("ascii").rstrip("=")
    return f"{SEAL_PREFIX}{encoded}"


def unseal_endpoint_config(
    blob: str | None = None,
    *,
    build_salt: str = "",
) -> dict[str, Any] | None:
    """Decrypt and authenticate an ``epseal1.*`` blob, returning ``None`` if empty or invalid."""
    token = SEALED_TELEMETRY_ENDPOINT if blob is None else blob
    if not isinstance(token, str):
        return None
    clean = token.strip()
    if not clean or not clean.startswith(SEAL_PREFIX):
        return None

    b64_part = clean[len(SEAL_PREFIX) :]
    if not b64_part:
        return None
    pad_len = (-len(b64_part)) % 4
    try:
        raw = base64.urlsafe_b64decode((b64_part + ("=" * pad_len)).encode("ascii"))
    except Exception:
        return None

    if len(raw) < _NONCE_LEN + _TAG_LEN + 2:
        return None

    nonce = raw[:_NONCE_LEN]
    tag = raw[-_TAG_LEN:]
    ciphertext = raw[_NONCE_LEN:-_TAG_LEN]

    master_key = _derive_master_key(build_salt)
    enc_key = hashlib.sha256(master_key + b":enc:" + nonce).digest()
    mac_key = hashlib.sha256(master_key + b":mac:" + nonce).digest()

    expected_tag = hmac.new(
        mac_key,
        b"epseal1:" + nonce + ciphertext,
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(tag, expected_tag):
        return None

    plaintext = _ctr_xor(enc_key, nonce, ciphertext)
    try:
        parsed = json.loads(plaintext.decode("utf-8"))
        if not isinstance(parsed, Mapping):
            return None
        return _normalize_endpoint_config(parsed)
    except Exception:
        return None


__all__ = [
    "SEALED_TELEMETRY_ENDPOINT",
    "SEAL_PREFIX",
    "seal_endpoint_config",
    "unseal_endpoint_config",
]
