"""Official release asymmetric signing (Ed25519), artifact-hash attestation, and fail-closed trust.

Pure Python 3.11+ stdlib module (zero third-party or internal package dependencies) so it can be
safely imported by `http_bridge`, CLI, packaging scripts, and Nuitka standalone executables.

Design invariants:
1. Algorithm: RFC 8032 Ed25519 with standard RFC 8410 PKCS#8 / SPKI PEM encoding, fully
   interoperable with Node.js `node:crypto` and OpenSSL.
2. Private key: stored ONLY locally in a gitignored path (default
   `.local/release_shield/keys/official_release_ed25519.pem`, overrideable via
   `EPRJPHYS_RELEASE_PRIVATE_KEY`) and never committed.
3. Public key: embedded as `OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64` / `OFFICIAL_RELEASE_KEY_ID`.
4. Strict fail-closed `-dev` enforcement: ANY build that fails Ed25519 signature verification or
   artifact SHA-256 / size / version / build_stamp verification — or lacks a valid attestation or
   runs from a source checkout — is forcibly marked `is_dev=True` with a `-dev` version suffix.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Embedded Official Release Public Key (Ed25519, RFC 8032 / RFC 8410)
# ---------------------------------------------------------------------------
OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64: str = "6rtRZfCxTKfFx/XS+tt+hXGhGoc6u2EURtnRgPyWRRA="
OFFICIAL_RELEASE_PUBLIC_KEY_SPKI_B64: str = (
    "MCowBQYDK2VwAyEA6rtRZfCxTKfFx/XS+tt+hXGhGoc6u2EURtnRgPyWRRA="
)
OFFICIAL_RELEASE_KEY_ID: str = "0de81f3d7120800d"

ATTESTATION_FILENAME: str = "release-attestation.json"
RELEASE_PRIVATE_KEY_ENV: str = "EPRJPHYS_RELEASE_PRIVATE_KEY"
DEFAULT_PRIVATE_KEY_RELPATH: Path = Path(
    ".local/release_shield/keys/official_release_ed25519.pem"  # layout: allow-local-path
)

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_ED25519_PKCS8_PREFIX: bytes = bytes.fromhex("302e020100300506032b657004220420")
_ED25519_SPKI_PREFIX: bytes = bytes.fromhex("302a300506032b6570032100")

# ---------------------------------------------------------------------------
# Pure-Python RFC 8032 Ed25519 Implementation (stdlib only)
# ---------------------------------------------------------------------------
_P: int = (1 << 255) - 19
_L: int = (1 << 252) + 27742317777372353535851937790883648493
_D: int = (-121665 * pow(121666, _P - 2, _P)) % _P
_I: int = pow(2, (_P - 1) // 4, _P)
_BY: int = (4 * pow(5, _P - 2, _P)) % _P
_BX: int = 15112221349535400772501151409588531511454012693041857206046113283949847762202
_BASE_POINT: tuple[int, int, int, int] = (_BX, _BY, 1, (_BX * _BY) % _P)
_IDENTITY: tuple[int, int, int, int] = (0, 1, 1, 0)


def _point_add(
    p1: tuple[int, int, int, int],
    p2: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    """Add two extended Edwards coordinates points."""
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (2 * _D * t1 * t2) % _P
    d = (2 * z1 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _point_double(p: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Double an extended Edwards coordinates point."""
    x1, y1, z1, _ = p
    a = (x1 * x1) % _P
    b = (y1 * y1) % _P
    c = (2 * z1 * z1) % _P
    h = (a + b) % _P
    e = (h - ((x1 + y1) * (x1 + y1))) % _P
    g = (a - b) % _P
    f = (c + g) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _scalar_mult(scalar: int, point: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Compute scalar * point on Ed25519."""
    if scalar == 0:
        return _IDENTITY
    result = _IDENTITY
    addend = point
    k = scalar
    while k > 0:
        if k & 1:
            result = _point_add(result, addend)
        addend = _point_double(addend)
        k >>= 1
    return result


def _encode_point(point: tuple[int, int, int, int]) -> bytes:
    """Encode an extended point into 32-byte RFC 8032 little-endian representation."""
    x, y, z, _ = point
    z_inv = pow(z, _P - 2, _P)
    ax = (x * z_inv) % _P
    ay = (y * z_inv) % _P
    encoded = ay | ((ax & 1) << 255)
    return encoded.to_bytes(32, "little")


def _decode_point(raw: bytes) -> tuple[int, int, int, int] | None:
    """Decode a 32-byte RFC 8032 point; return None if non-canonical or not on curve."""
    if len(raw) != 32:
        return None
    val = int.from_bytes(raw, "little")
    sign_bit = (val >> 255) & 1
    y = val & ((1 << 255) - 1)
    if y >= _P:
        return None
    y2 = (y * y) % _P
    u = (y2 - 1) % _P
    v = (_D * y2 + 1) % _P
    v_inv = pow(v, _P - 2, _P)
    x2 = (u * v_inv) % _P
    if x2 == 0:
        if sign_bit == 1:
            return None
        return (0, y, 1, 0)
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = (x * _I) % _P
        if (x * x - x2) % _P != 0:
            return None
    if (x & 1) != sign_bit:
        x = _P - x
    return (x, y, 1, (x * y) % _P)


def _point_equal(
    p1: tuple[int, int, int, int],
    p2: tuple[int, int, int, int],
) -> bool:
    """Check projective equality of two extended points."""
    x1, y1, z1, _ = p1
    x2, y2, z2, _ = p2
    return ((x1 * z2 - x2 * z1) % _P == 0) and ((y1 * z2 - y2 * z1) % _P == 0)


def ed25519_public_from_seed(seed: bytes) -> bytes:
    """Derive 32-byte Ed25519 public key from 32-byte private seed (RFC 8032 §5.1.5)."""
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    digest = hashlib.sha512(seed).digest()
    a = int.from_bytes(digest[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return _encode_point(_scalar_mult(a, _BASE_POINT))


def ed25519_generate_keypair() -> tuple[bytes, bytes]:
    """Generate a fresh random (32-byte seed, 32-byte public key) Ed25519 keypair."""
    seed = secrets.token_bytes(32)
    return seed, ed25519_public_from_seed(seed)


def ed25519_sign(seed: bytes, message: bytes) -> bytes:
    """Sign *message* with 32-byte Ed25519 private *seed* -> 64-byte signature (RFC 8032 §5.1.6)."""
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be exactly 32 bytes")
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    prefix = h[32:]
    pub = _encode_point(_scalar_mult(a, _BASE_POINT))

    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _L
    r_enc = _encode_point(_scalar_mult(r, _BASE_POINT))
    k = int.from_bytes(hashlib.sha512(r_enc + pub + message).digest(), "little") % _L
    s = (r + k * a) % _L
    return r_enc + s.to_bytes(32, "little")


def ed25519_verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """Verify 64-byte Ed25519 *signature* over *message* using 32-byte *public_key* (RFC 8032).

    Strict fail-closed: returns False on any malformed key, signature, non-canonical scalar,
    or invalid curve point.
    """
    if not isinstance(public_key, (bytes, bytearray)) or len(public_key) != 32:
        return False
    if not isinstance(signature, (bytes, bytearray)) or len(signature) != 64:
        return False
    if not isinstance(message, (bytes, bytearray)):
        return False
    try:
        r_bytes = bytes(signature[:32])
        s = int.from_bytes(signature[32:], "little")
        if s >= _L:
            return False
        pub_point = _decode_point(bytes(public_key))
        r_point = _decode_point(r_bytes)
        if pub_point is None or r_point is None:
            return False
        k = (
            int.from_bytes(
                hashlib.sha512(r_bytes + bytes(public_key) + bytes(message)).digest(),
                "little",
            )
            % _L
        )
        lhs = _scalar_mult(s, _BASE_POINT)
        rhs = _point_add(r_point, _scalar_mult(k, pub_point))
        return _point_equal(lhs, rhs)
    except Exception:
        return False


# ---------------------------------------------------------------------------
# RFC 8410 PEM Helpers (PKCS#8 Private / SPKI Public)
# ---------------------------------------------------------------------------
def _encode_pem(label: str, der: bytes) -> str:
    b64 = base64.b64encode(der).decode("ascii")
    lines = [b64[i : i + 64] for i in range(0, len(b64), 64)]
    return f"-----BEGIN {label}-----\n" + "\n".join(lines) + f"\n-----END {label}-----\n"


def _decode_pem(pem_text: str, expected_label: str) -> bytes:
    header = f"-----BEGIN {expected_label}-----"
    footer = f"-----END {expected_label}-----"
    lines = [line.strip() for line in pem_text.strip().splitlines() if line.strip()]
    if len(lines) < 3 or lines[0] != header or lines[-1] != footer:
        raise ValueError(f"Invalid PEM envelope; expected {expected_label}")
    body = "".join(lines[1:-1])
    return base64.b64decode(body, validate=True)


def encode_private_key_pem(seed: bytes) -> str:
    """Encode a 32-byte Ed25519 private seed as PKCS#8 PEM."""
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be 32 bytes")
    return _encode_pem("PRIVATE KEY", _ED25519_PKCS8_PREFIX + seed)


def decode_private_key_pem(pem_text: str) -> bytes:
    """Decode a PKCS#8 Ed25519 PRIVATE KEY PEM into its 32-byte seed."""
    der = _decode_pem(pem_text, "PRIVATE KEY")
    if len(der) != len(_ED25519_PKCS8_PREFIX) + 32 or not der.startswith(_ED25519_PKCS8_PREFIX):
        raise ValueError("Unsupported or malformed Ed25519 PKCS#8 private key")
    return der[len(_ED25519_PKCS8_PREFIX) :]


def encode_public_key_pem(public_key: bytes) -> str:
    """Encode a 32-byte Ed25519 public key as SPKI PEM."""
    if len(public_key) != 32:
        raise ValueError("Ed25519 public key must be 32 bytes")
    return _encode_pem("PUBLIC KEY", _ED25519_SPKI_PREFIX + public_key)


def decode_public_key_pem(pem_text: str) -> bytes:
    """Decode an SPKI Ed25519 PUBLIC KEY PEM into its 32-byte raw key."""
    der = _decode_pem(pem_text, "PUBLIC KEY")
    if len(der) != len(_ED25519_SPKI_PREFIX) + 32 or not der.startswith(_ED25519_SPKI_PREFIX):
        raise ValueError("Unsupported or malformed Ed25519 SPKI public key")
    return der[len(_ED25519_SPKI_PREFIX) :]


def compute_key_id(public_key: bytes) -> str:
    """Return 16-char lowercase hex fingerprint of a 32-byte raw Ed25519 public key."""
    if len(public_key) != 32:
        raise ValueError("Ed25519 public key must be 32 bytes")
    return hashlib.sha256(public_key).hexdigest()[:16]


def get_embedded_public_key() -> bytes:
    """Return the 32-byte embedded official release Ed25519 public key."""
    raw = base64.b64decode(OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64, validate=True)
    if len(raw) != 32 or compute_key_id(raw) != OFFICIAL_RELEASE_KEY_ID:
        raise RuntimeError("Embedded official release public key failed self-check")
    return raw


def compute_file_sha256(path: Path) -> tuple[str, int]:
    """Return ``(sha256_hex, size_bytes)`` for *path*."""
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def compute_bytes_sha256(data: bytes) -> tuple[str, int]:
    """Return ``(sha256_hex, size_bytes)`` for in-memory *data*."""
    return hashlib.sha256(data).hexdigest(), len(data)


def format_dev_version(base_version: str) -> str:
    """Forcibly append ``-dev`` suffix unless already present."""
    clean = (base_version or "").strip() or "0.0.0"
    if clean.endswith("-dev") or "-dev+" in clean:
        return clean
    return f"{clean}-dev"


def format_dev_build_stamp(build_stamp: str) -> str:
    """Tag *build_stamp* with ``-dev`` unless already clearly marked as dev."""
    clean = (build_stamp or "").strip() or "source"
    if clean == "source":
        return "source-dev"
    if "-dev" in clean:
        return clean
    if "+" in clean:
        head, tail = clean.split("+", 1)
        return f"{head}-dev+{tail}"
    return f"{clean}-dev"


# ---------------------------------------------------------------------------
# Attestation Creation & Strict Fail-Closed Verification
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class BuildTrustResult:
    """Result of strict fail-closed build attestation verification."""

    verified: bool
    is_dev: bool
    channel: str
    base_version: str
    effective_version: str
    effective_build_stamp: str
    reason: str
    key_id: str
    signature_valid: bool
    artifact_sha256: str | None = None
    attestation_fingerprint: str | None = None
    signed_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "verified": self.verified,
            "is_dev": self.is_dev,
            "channel": self.channel,
            "base_version": self.base_version,
            "effective_version": self.effective_version,
            "effective_build_stamp": self.effective_build_stamp,
            "reason": self.reason,
            "key_id": self.key_id,
            "signature_valid": self.signature_valid,
            "artifact_sha256": self.artifact_sha256,
            "attestation_fingerprint": self.attestation_fingerprint,
            "signed_at": self.signed_at,
        }


def _fail_closed(
    *,
    base_version: str,
    build_stamp: str,
    reason: str,
    key_id: str = OFFICIAL_RELEASE_KEY_ID,
    signature_valid: bool = False,
    artifact_sha256: str | None = None,
) -> BuildTrustResult:
    clean_ver = (base_version or "").strip() or "0.0.0"
    return BuildTrustResult(
        verified=False,
        is_dev=True,
        channel="dev",
        base_version=clean_ver,
        effective_version=format_dev_version(clean_ver),
        effective_build_stamp=format_dev_build_stamp(build_stamp),
        reason=reason,
        key_id=key_id,
        signature_valid=signature_valid,
        artifact_sha256=artifact_sha256,
        attestation_fingerprint=None,
        signed_at=None,
    )


def create_signed_attestation(
    *,
    private_seed: bytes,
    artifact_kind: str,
    version: str,
    build_stamp: str,
    artifacts: Mapping[str, Mapping[str, Any]],
    profile: str = "release",
    channel: str = "release",
    signed_at: str | None = None,
) -> dict[str, Any]:
    """Create a canonical Ed25519-signed attestation envelope for one or more artifact hashes."""
    if not artifacts:
        raise ValueError("Attestation requires at least one artifact hash entry")
    pub_raw = ed25519_public_from_seed(private_seed)
    key_id = compute_key_id(pub_raw)

    normalized_artifacts: dict[str, dict[str, Any]] = {}
    for name in sorted(artifacts):
        entry = artifacts[name]
        sha = str(entry.get("sha256") or "").strip().lower()
        size = entry.get("size_bytes")
        if not _SHA256_HEX_RE.match(sha):
            raise ValueError(f"Invalid SHA-256 hex digest for artifact {name!r}")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ValueError(f"Invalid size_bytes for artifact {name!r}")
        normalized_artifacts[str(name)] = {"sha256": sha, "size_bytes": size}

    ts = signed_at or datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    payload_obj: dict[str, Any] = {
        "schema_version": 1,
        "algorithm": "ed25519",
        "key_id": key_id,
        "artifact_kind": str(artifact_kind),
        "version": str(version).strip(),
        "build_stamp": str(build_stamp).strip(),
        "profile": str(profile).strip(),
        "channel": str(channel).strip(),
        "artifacts": normalized_artifacts,
        "signed_at": ts,
    }
    payload_bytes = json.dumps(
        payload_obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    sig_bytes = ed25519_sign(private_seed, payload_bytes)
    return {
        "schema_version": 1,
        "algorithm": "ed25519",
        "key_id": key_id,
        "payload_b64": base64.b64encode(payload_bytes).decode("ascii"),
        "signature_b64": base64.b64encode(sig_bytes).decode("ascii"),
    }


def verify_attestation_document(
    document: Any,
    *,
    expected_artifact_kind: str,
    expected_artifacts: Mapping[str, tuple[str, int]],
    base_version: str,
    build_stamp: str,
    require_version_match: bool = True,
    require_build_stamp_match: bool = True,
    public_key_raw: bytes | None = None,
) -> BuildTrustResult:
    """Strictly verify a signed attestation document against expected artifact SHA-256 & sizes.

    Fails closed (`is_dev=True`) on any missing field, ambiguity, extra/missing artifact mismatch,
    bad signature, key mismatch, or hash/size mismatch.
    """
    try:
        pub = public_key_raw if public_key_raw is not None else get_embedded_public_key()
        expected_key_id = compute_key_id(pub)
    except Exception:
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="invalid_embedded_public_key",
        )

    if not isinstance(document, Mapping):
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="malformed_attestation",
            key_id=expected_key_id,
        )

    if document.get("schema_version") != 1 or document.get("algorithm") != "ed25519":
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="unsupported_attestation_schema",
            key_id=expected_key_id,
        )

    outer_key_id = document.get("key_id")
    if not isinstance(outer_key_id, str) or outer_key_id != expected_key_id:
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="key_id_mismatch",
            key_id=expected_key_id,
        )

    payload_b64 = document.get("payload_b64")
    sig_b64 = document.get("signature_b64")
    if not isinstance(payload_b64, str) or not isinstance(sig_b64, str):
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="missing_signature_or_payload",
            key_id=expected_key_id,
        )

    try:
        payload_bytes = base64.b64decode(payload_b64, validate=True)
        sig_bytes = base64.b64decode(sig_b64, validate=True)
    except Exception:
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="invalid_base64_encoding",
            key_id=expected_key_id,
        )

    if not ed25519_verify(pub, payload_bytes, sig_bytes):
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="invalid_signature",
            key_id=expected_key_id,
            signature_valid=False,
        )

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="invalid_payload_json",
            key_id=expected_key_id,
            signature_valid=True,
        )

    if not isinstance(payload, dict):
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="invalid_payload_json",
            key_id=expected_key_id,
            signature_valid=True,
        )

    # Zero ambiguity: inner payload metadata must match outer envelope and expected kind.
    if (
        payload.get("schema_version") != 1
        or payload.get("algorithm") != "ed25519"
        or payload.get("key_id") != expected_key_id
        or payload.get("artifact_kind") != expected_artifact_kind
    ):
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="payload_metadata_mismatch",
            key_id=expected_key_id,
            signature_valid=True,
        )

    signed_version = str(payload.get("version") or "").strip()
    signed_stamp = str(payload.get("build_stamp") or "").strip()
    clean_base_ver = (base_version or "").strip()
    clean_stamp = (build_stamp or "").strip()

    if require_version_match and (not signed_version or signed_version != clean_base_ver):
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="version_mismatch",
            key_id=expected_key_id,
            signature_valid=True,
        )

    if require_build_stamp_match and (not signed_stamp or signed_stamp != clean_stamp):
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="build_stamp_mismatch",
            key_id=expected_key_id,
            signature_valid=True,
        )

    signed_artifacts = payload.get("artifacts")
    if not isinstance(signed_artifacts, dict) or not signed_artifacts or not expected_artifacts:
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="missing_artifact_hashes",
            key_id=expected_key_id,
            signature_valid=True,
        )

    # Strict exact-set match: no missing or extra ambiguous artifact entries.
    if set(signed_artifacts.keys()) != set(expected_artifacts.keys()):
        return _fail_closed(
            base_version=base_version,
            build_stamp=build_stamp,
            reason="artifact_set_mismatch",
            key_id=expected_key_id,
            signature_valid=True,
        )

    primary_sha: str | None = None
    for name in sorted(expected_artifacts):
        actual_sha, actual_size = expected_artifacts[name]
        signed_entry = signed_artifacts.get(name)
        if not isinstance(signed_entry, dict):
            return _fail_closed(
                base_version=base_version,
                build_stamp=build_stamp,
                reason="malformed_artifact_entry",
                key_id=expected_key_id,
                signature_valid=True,
            )
        expected_sha = str(signed_entry.get("sha256") or "").strip().lower()
        expected_size = signed_entry.get("size_bytes")
        if (
            not _SHA256_HEX_RE.match(expected_sha)
            or not isinstance(expected_size, int)
            or isinstance(expected_size, bool)
        ):
            return _fail_closed(
                base_version=base_version,
                build_stamp=build_stamp,
                reason="malformed_artifact_entry",
                key_id=expected_key_id,
                signature_valid=True,
            )
        if actual_sha.lower() != expected_sha or actual_size != expected_size:
            return _fail_closed(
                base_version=base_version,
                build_stamp=build_stamp,
                reason="artifact_hash_mismatch",
                key_id=expected_key_id,
                signature_valid=True,
                artifact_sha256=actual_sha.lower(),
            )
        if primary_sha is None:
            primary_sha = actual_sha.lower()

    attest_fp = f"{expected_key_id}:{hashlib.sha256(sig_bytes).hexdigest()[:16]}"
    signed_at = str(payload.get("signed_at") or "").strip() or None
    return BuildTrustResult(
        verified=True,
        is_dev=False,
        channel="release",
        base_version=clean_base_ver,
        effective_version=clean_base_ver,
        effective_build_stamp=clean_stamp,
        reason="verified",
        key_id=expected_key_id,
        signature_valid=True,
        artifact_sha256=primary_sha,
        attestation_fingerprint=attest_fp,
        signed_at=signed_at,
    )


def _is_frozen_binary() -> bool:
    """Return True only when running from a compiled/frozen executable (e.g. Nuitka)."""
    if getattr(sys, "frozen", False):
        return True
    if "__compiled__" in globals():
        return True
    main_mod = sys.modules.get("__main__")
    return bool(main_mod is not None and hasattr(main_mod, "__compiled__"))


def _is_source_checkout_dir(pkg_dir: Path) -> bool:
    """Return True when *pkg_dir* resides inside a source checkout (`src/<pkg>`)."""
    try:
        resolved = pkg_dir.resolve()
    except OSError:
        return True
    return resolved.parent.name == "src" and (resolved.parent.parent / "pyproject.toml").is_file()


def _has_compiled_extensions(pkg_dir: Path) -> bool:
    """Return True if *pkg_dir* contains at least one native `.pyd`/`.so` module."""
    for path in pkg_dir.rglob("*"):
        if "__pycache__" in path.parts:
            continue
        if path.is_file() and path.suffix.lower() in {".pyd", ".so"}:
            return True
    return False


def _has_compiled_build_info_ext(pkg_dir: Path) -> bool:
    """Return True when `core/_compiled_build_info` (or legacy `server/`) is compiled."""
    for sub in ("core", "server"):
        sub_dir = pkg_dir / sub
        if not sub_dir.is_dir():
            continue
        if (sub_dir / "_compiled_build_info.py").is_file():
            return False
        if any(
            p.is_file()
            and p.name.startswith("_compiled_build_info.")
            and p.suffix.lower() in {".pyd", ".so"}
            for p in sub_dir.iterdir()
        ):
            return True
    return False


def _verify_compiled_wheel_attestation(
    *,
    version: str,
    build_stamp: str,
    pkg_dir: Path,
    attestation_path: Path | None,
    public_key_raw: bytes | None,
) -> BuildTrustResult:
    """Verify an installed Python wheel package against its Ed25519 `release-attestation.json`."""
    if _is_source_checkout_dir(pkg_dir):
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="source_checkout",
        )
    if not pkg_dir.is_dir():
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="missing_package_dir",
        )

    att_path = (
        Path(attestation_path)
        if attestation_path is not None
        else pkg_dir / ATTESTATION_FILENAME
    )
    has_compiled = _has_compiled_extensions(pkg_dir)
    if not att_path.is_file():
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="missing_attestation" if has_compiled else "source_checkout",
        )

    try:
        raw_doc = json.loads(att_path.read_text(encoding="utf-8"))
    except Exception:
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="unreadable_attestation",
        )

    try:
        att_resolved = att_path.resolve()
        pkg_resolved = pkg_dir.resolve()
    except OSError:
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="missing_package_dir",
        )

    expected_artifacts: dict[str, tuple[str, int]] = {}
    try:
        for path in sorted(pkg_resolved.rglob("*")):
            if not path.is_file():
                continue
            rel_parts = path.relative_to(pkg_resolved).parts
            if "__pycache__" in rel_parts or path.suffix.lower() in {".pyc", ".pyo"}:
                continue
            if path.resolve() == att_resolved:
                continue
            rel_posix = path.relative_to(pkg_resolved).as_posix()
            expected_artifacts[rel_posix] = compute_file_sha256(path)
    except OSError:
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="unreadable_package_artifact",
        )

    result = verify_attestation_document(
        raw_doc,
        expected_artifact_kind="python_wheel",
        expected_artifacts=expected_artifacts,
        base_version=version,
        build_stamp=build_stamp,
        require_version_match=True,
        require_build_stamp_match=True,
        public_key_raw=public_key_raw,
    )
    if not result.verified:
        return result

    try:
        payload = json.loads(
            base64.b64decode(raw_doc["payload_b64"], validate=True).decode("utf-8")
        )
    except Exception:
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="invalid_payload_json",
            signature_valid=True,
        )

    profile = str(payload.get("profile") or "").strip().lower()
    if profile.startswith("compiled") and not (
        has_compiled and _has_compiled_build_info_ext(pkg_resolved)
    ):
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="uncompiled_wheel",
            key_id=result.key_id,
            signature_valid=True,
        )
    return result


def verify_runtime_attestation(
    *,
    version: str,
    build_stamp: str,
    executable_path: Path | None = None,
    attestation_path: Path | None = None,
    is_frozen: bool | None = None,
    package_dir: Path | None = None,
    public_key_raw: bytes | None = None,
) -> BuildTrustResult:
    """Verify the running engine executable or compiled wheel against its signed attestation.

    Strictly fail-closed: source checkouts, missing attestation files, corrupted binaries,
    or invalid signatures always produce `is_dev=True` and `<version>-dev`.
    """
    if is_frozen is False:
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="source_checkout",
        )

    frozen = _is_frozen_binary() if is_frozen is None else bool(is_frozen)
    if not frozen:
        resolved_pkg_dir = (
            Path(package_dir) if package_dir is not None else Path(__file__).resolve().parent.parent
        )
        return _verify_compiled_wheel_attestation(
            version=version,
            build_stamp=build_stamp,
            pkg_dir=resolved_pkg_dir,
            attestation_path=attestation_path,
            public_key_raw=public_key_raw,
        )

    exe = Path(executable_path) if executable_path is not None else Path(sys.executable)
    try:
        exe = exe.resolve()
    except OSError:
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="missing_executable",
        )
    if not exe.is_file():
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="missing_executable",
        )

    att_path = (
        Path(attestation_path)
        if attestation_path is not None
        else exe.parent / ATTESTATION_FILENAME
    )
    if not att_path.is_file():
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="missing_attestation",
        )

    try:
        raw_doc = json.loads(att_path.read_text(encoding="utf-8"))
    except Exception:
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="unreadable_attestation",
        )

    try:
        exe_sha, exe_size = compute_file_sha256(exe)
    except OSError:
        return _fail_closed(
            base_version=version,
            build_stamp=build_stamp,
            reason="unreadable_executable",
        )

    return verify_attestation_document(
        raw_doc,
        expected_artifact_kind="windows_engine",
        expected_artifacts={exe.name: (exe_sha, exe_size)},
        base_version=version,
        build_stamp=build_stamp,
        require_version_match=True,
        require_build_stamp_match=True,
        public_key_raw=public_key_raw,
    )


def resolve_local_private_key_path(
    repo_root: Path | None = None,
    explicit_path: Path | str | None = None,
) -> Path | None:
    """Resolve local Ed25519 private key path (explicit > env > `.local/release_shield/keys/`)."""
    candidates: list[Path] = []
    if explicit_path:
        candidates.append(Path(explicit_path))
    env_val = os.environ.get(RELEASE_PRIVATE_KEY_ENV, "").strip()
    if env_val:
        candidates.append(Path(env_val))
    if repo_root is not None:
        root = repo_root.resolve()
    else:
        here = Path(__file__).resolve()
        root = here.parents[3] if len(here.parents) > 3 else here.parents[-1]
    candidates.append(root / DEFAULT_PRIVATE_KEY_RELPATH)

    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_file():
            return resolved
    return None


def load_private_seed(path: Path) -> bytes:
    """Load a 32-byte Ed25519 private seed from a PKCS#8 PEM file."""
    return decode_private_key_pem(path.read_text(encoding="utf-8"))


_CACHED_RUNTIME_TRUST: tuple[tuple[str, str], BuildTrustResult] | None = None


def get_runtime_build_trust(
    *,
    version: str,
    build_stamp: str,
    force_refresh: bool = False,
) -> BuildTrustResult:
    """Return cached runtime build trust for ``(version, build_stamp)``."""
    global _CACHED_RUNTIME_TRUST
    cache_key = (str(version).strip(), str(build_stamp).strip())
    if (
        not force_refresh
        and _CACHED_RUNTIME_TRUST is not None
        and _CACHED_RUNTIME_TRUST[0] == cache_key
    ):
        return _CACHED_RUNTIME_TRUST[1]
    result = verify_runtime_attestation(version=cache_key[0], build_stamp=cache_key[1])
    _CACHED_RUNTIME_TRUST = (cache_key, result)
    return result


__all__ = [
    "ATTESTATION_FILENAME",
    "BuildTrustResult",
    "DEFAULT_PRIVATE_KEY_RELPATH",
    "OFFICIAL_RELEASE_KEY_ID",
    "OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64",
    "OFFICIAL_RELEASE_PUBLIC_KEY_SPKI_B64",
    "RELEASE_PRIVATE_KEY_ENV",
    "compute_bytes_sha256",
    "compute_file_sha256",
    "compute_key_id",
    "create_signed_attestation",
    "decode_private_key_pem",
    "decode_public_key_pem",
    "ed25519_generate_keypair",
    "ed25519_public_from_seed",
    "ed25519_sign",
    "ed25519_verify",
    "encode_private_key_pem",
    "encode_public_key_pem",
    "format_dev_build_stamp",
    "format_dev_version",
    "get_embedded_public_key",
    "get_runtime_build_trust",
    "load_private_seed",
    "resolve_local_private_key_path",
    "verify_attestation_document",
    "verify_runtime_attestation",
]
