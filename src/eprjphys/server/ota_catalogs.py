"""Persistent OTA Knowledge-Pack store and reserved remote pull client.

Pure Python 3.11+ stdlib module. Manages signed/hashed JSON OTA knowledge packs
under ``<ota_root>/catalogs/`` with atomic temp+fsync+``os.replace`` writes,
live SHA-256 re-verification, Ed25519 signature verification (reusing
``eprjphys.server.release_trust``), persisted rollback history, and automatic
hydration into ``eprjphys.core.ota_registry``.

Also provides the reserved ``OtaRemoteSyncClient`` pull interface which is
strictly opt-in (never auto-connects), enforces HTTPS + byte limits + SHA-256 +
Ed25519 verification, and fails closed on any mismatch.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eprjphys.core.ota_registry import (
    OtaCatalogRegistry,
    OtaPackSnapshot,
    OtaValidationError,
    get_ota_registry,
    validate_ota_pack,
)
from eprjphys.server.release_trust import (
    OFFICIAL_RELEASE_KEY_ID,
    OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64,
    ed25519_sign,
    ed25519_verify,
)

MAX_OTA_CATALOG_BYTES: int = 4 * 1024 * 1024  # 4 MiB
MAX_PERSISTED_HISTORY: int = 16
MAX_OTA_REDIRECTS: int = 5
SHA256_HEX_RE: re.Pattern[str] = re.compile(r"^[a-f0-9]{64}$")
OTA_SYNC_URL_ENV: str = "EPRJPHYS_OTA_CATALOG_URL"
_BLOCKED_METADATA_HOSTS: frozenset[str] = frozenset(
    {"metadata.google.internal", "metadata.goog", "instance-data"}
)


class OtaCatalogStoreError(ValueError):
    """Structured error raised by OTA catalog store or remote sync operations."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _utc_iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_bytes(target_path: Path, data: bytes, *, temp_prefix: str) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.parent / f"{temp_prefix}-{uuid.uuid4().hex}.tmp"
    try:
        with tmp_path.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def canonical_pack_bytes(pack: Mapping[str, Any]) -> bytes:
    """Serialize normalized OTA pack content (excluding signature envelope) deterministically."""
    normalized = validate_ota_pack(pack)
    return json.dumps(
        normalized,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def sign_ota_pack(pack: Mapping[str, Any], private_seed: bytes) -> str:
    """Return base64-encoded RFC 8032 Ed25519 signature over canonical OTA pack bytes."""
    payload = canonical_pack_bytes(pack)
    sig = ed25519_sign(private_seed, payload)
    return base64.b64encode(sig).decode("ascii")


def verify_ota_pack_signature(
    pack: Mapping[str, Any],
    signature_b64: str | None,
    *,
    public_key_raw_b64: str = OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64,
) -> bool:
    """Verify base64 Ed25519 signature over canonical OTA pack bytes (fail-closed)."""
    if not isinstance(signature_b64, str) or not signature_b64.strip():
        return False
    try:
        pub_bytes = base64.b64decode(public_key_raw_b64.strip(), validate=True)
        sig_bytes = base64.b64decode(signature_b64.strip(), validate=True)
        payload = canonical_pack_bytes(pack)
    except Exception:
        return False
    return ed25519_verify(pub_bytes, payload, sig_bytes)


class OtaCatalogStore:
    """Persistent, live-SHA-256-verified JSON OTA knowledge-pack store."""

    def __init__(
        self,
        root_dir: Path | str,
        *,
        registry: OtaCatalogRegistry | None = None,
        max_bytes: int = MAX_OTA_CATALOG_BYTES,
        require_signature: bool = True,
        public_key_raw_b64: str = OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64,
        auto_load: bool = True,
    ) -> None:
        if not (1 <= max_bytes <= MAX_OTA_CATALOG_BYTES):
            raise ValueError(f"max_bytes must be within 1..{MAX_OTA_CATALOG_BYTES}")
        self._root_dir = Path(root_dir).resolve()
        self._catalogs_dir = self._root_dir / "catalogs"
        self._packs_dir = self._catalogs_dir / "packs"
        self._active_path = self._catalogs_dir / "active.json"
        self._history_path = self._catalogs_dir / "history.json"
        self._registry = registry if registry is not None else get_ota_registry()
        self._max_bytes = max_bytes
        self._require_signature = bool(require_signature)
        self._public_key_raw_b64 = public_key_raw_b64
        self._lock = threading.RLock()
        self._last_load_error: str | None = None

        if auto_load:
            self.load_active_into_registry()

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    @property
    def catalogs_dir(self) -> Path:
        return self._catalogs_dir

    @property
    def registry(self) -> OtaCatalogRegistry:
        return self._registry

    @property
    def require_signature(self) -> bool:
        return self._require_signature

    def _pack_path(self, sha256: str) -> Path | None:
        if not isinstance(sha256, str) or not SHA256_HEX_RE.match(sha256):
            return None
        candidate = (self._packs_dir / f"{sha256}.json").resolve()
        try:
            candidate.relative_to(self._packs_dir.resolve())
        except ValueError:
            return None
        return candidate

    def _read_verified_pack(self, sha256: str) -> tuple[dict[str, Any], bytes] | None:
        path = self._pack_path(sha256)
        if path is None or not path.is_file():
            return None
        try:
            raw = path.read_bytes()
        except OSError:
            return None
        if not (1 <= len(raw) <= self._max_bytes):
            return None
        if hashlib.sha256(raw).hexdigest() != sha256:
            return None
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        if not isinstance(parsed, dict):
            return None
        return parsed, raw

    def _read_history(self) -> list[dict[str, Any]]:
        if not self._history_path.is_file():
            return []
        try:
            parsed = json.loads(self._history_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(parsed, list):
            return []
        return [item for item in parsed if isinstance(item, dict)]

    def _write_history(self, history: list[dict[str, Any]]) -> None:
        trimmed = history[-MAX_PERSISTED_HISTORY:]
        data = (json.dumps(trimmed, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode(
            "utf-8"
        )
        _atomic_write_bytes(self._history_path, data, temp_prefix="history")

    def _read_active_pointer(self) -> dict[str, Any] | None:
        if not self._active_path.is_file():
            return None
        try:
            parsed = json.loads(self._active_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(parsed, dict):
            return None
        return parsed

    def _write_active_pointer(self, pointer: dict[str, Any]) -> None:
        data = (json.dumps(pointer, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode(
            "utf-8"
        )
        _atomic_write_bytes(self._active_path, data, temp_prefix="active")

    def load_active_into_registry(self) -> OtaPackSnapshot | None:
        """Load and live-verify the persisted active pack into ``core.ota_registry``."""
        with self._lock:
            self._last_load_error = None
            ptr = self._read_active_pointer()
            if ptr is None:
                return None
            if ptr.get("active") is False:
                self._registry.reset()
                return self._registry.get_active_snapshot()

            sha256 = str(ptr.get("sha256") or "").strip().lower()
            verified = self._read_verified_pack(sha256)
            if verified is None:
                self._last_load_error = (
                    f"Persisted active OTA pack {sha256!r} missing or failed SHA-256 verification."
                )
                return None
            pack_data, _ = verified

            sig = ptr.get("signature")
            if (self._require_signature or sig) and not verify_ota_pack_signature(
                pack_data,
                sig if isinstance(sig, str) else None,
                public_key_raw_b64=self._public_key_raw_b64,
            ):
                self._last_load_error = (
                    "Persisted active OTA pack failed Ed25519 signature verification."
                )
                return None

            try:
                return self._registry.apply(
                    pack_data,
                    source=str(ptr.get("source") or "persisted"),
                    sha256=sha256,
                )
            except OtaValidationError as exc:
                self._last_load_error = f"Persisted active OTA pack failed validation: {exc}"
                return None

    def apply_pack(
        self,
        pack: Mapping[str, Any],
        *,
        signature: str | None = None,
        key_id: str | None = None,
        source: str = "api",
        require_signature: bool | None = None,
    ) -> OtaPackSnapshot:
        """Validate, optionally verify Ed25519 signature, persist, and activate an OTA pack."""
        if not isinstance(pack, Mapping):
            raise OtaCatalogStoreError("OTA_INVALID_PACK", "OTA pack must be a JSON object.")

        eff_sig = signature if signature is not None else pack.get("signature")
        eff_key_id = key_id if key_id is not None else pack.get("key_id")
        if self._require_signature and require_signature is False:
            raise OtaCatalogStoreError(
                "OTA_SIGNATURE_REQUIRED",
                "OTA catalog store requires Ed25519 signature verification; "
                "per-call downgrade is forbidden.",
            )
        must_verify = self._require_signature or (
            False if require_signature is None else bool(require_signature)
        )

        try:
            normalized = validate_ota_pack(pack)
        except OtaValidationError as exc:
            raise OtaCatalogStoreError("OTA_VALIDATION_FAILED", str(exc)) from exc

        if (
            must_verify or (isinstance(eff_sig, str) and eff_sig.strip())
        ) and not verify_ota_pack_signature(
            normalized,
            eff_sig if isinstance(eff_sig, str) else None,
            public_key_raw_b64=self._public_key_raw_b64,
        ):
            raise OtaCatalogStoreError(
                "OTA_SIGNATURE_INVALID",
                "OTA knowledge pack failed Ed25519 signature verification.",
            )

        raw_bytes = json.dumps(
            normalized,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        if not (1 <= len(raw_bytes) <= self._max_bytes):
            raise OtaCatalogStoreError(
                "OTA_PACK_TOO_LARGE",
                f"OTA pack size {len(raw_bytes)} exceeds limit {self._max_bytes}.",
            )
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

        with self._lock:
            prev_ptr = self._read_active_pointer()
            pack_path = self._packs_dir / f"{sha256}.json"
            _atomic_write_bytes(pack_path, raw_bytes, temp_prefix=f"pack-{sha256[:12]}")

            snap = self._registry.apply(normalized, source=source, sha256=sha256)

            history = self._read_history()
            if prev_ptr is not None:
                history.append(prev_ptr)
            else:
                history.append({"active": False, "revision": "0", "sha256": ""})
            self._write_history(history)

            new_ptr: dict[str, Any] = {
                "active": True,
                "sha256": sha256,
                "bytes": len(raw_bytes),
                "pack_id": snap.manifest.pack_id,
                "revision": snap.manifest.revision,
                "source": source,
                "applied_at": snap.applied_at,
                "signed": bool(isinstance(eff_sig, str) and eff_sig.strip()),
            }
            if isinstance(eff_sig, str) and eff_sig.strip():
                new_ptr["signature"] = eff_sig.strip()
            if isinstance(eff_key_id, str) and eff_key_id.strip():
                new_ptr["key_id"] = eff_key_id.strip()
            self._write_active_pointer(new_ptr)
            self._last_load_error = None
            return snap

    def rollback(self) -> OtaPackSnapshot | None:
        """Roll back to the previous persisted pack (or built-in defaults) and update registry."""
        with self._lock:
            history = self._read_history()
            if not history:
                return self._registry.rollback()

            prev_ptr = history.pop()
            if prev_ptr.get("active") is False or not prev_ptr.get("sha256"):
                self._write_history(history)
                self._write_active_pointer(
                    {
                        "active": False,
                        "sha256": "",
                        "revision": "0",
                        "rolled_back_at": _utc_iso_now(),
                    }
                )
                return self._registry.reset()

            target_sha = str(prev_ptr.get("sha256") or "").strip().lower()
            verified = self._read_verified_pack(target_sha)
            if verified is None:
                raise OtaCatalogStoreError(
                    "OTA_ROLLBACK_CORRUPT",
                    f"Historical OTA pack {target_sha} is missing or failed SHA-256 verification.",
                )
            pack_data, _ = verified
            sig = prev_ptr.get("signature")
            if (self._require_signature or sig) and not verify_ota_pack_signature(
                pack_data,
                sig if isinstance(sig, str) else None,
                public_key_raw_b64=self._public_key_raw_b64,
            ):
                raise OtaCatalogStoreError(
                    "OTA_SIGNATURE_INVALID",
                    f"Historical OTA pack {target_sha} failed Ed25519 signature verification.",
                )

            snap = self._registry.apply(
                pack_data,
                source="rollback",
                sha256=target_sha,
            )
            self._write_history(history)
            restored_ptr = dict(prev_ptr)
            restored_ptr["rolled_back_at"] = _utc_iso_now()
            self._write_active_pointer(restored_ptr)
            return snap

    def status(self) -> dict[str, Any]:
        with self._lock:
            reg_status = self._registry.status()
            history = self._read_history()
            ptr = self._read_active_pointer()
            return {
                "store_enabled": True,
                "store_dir": str(self._catalogs_dir),
                "require_signature": self._require_signature,
                "official_key_id": OFFICIAL_RELEASE_KEY_ID,
                "persisted_history_depth": len(history),
                "rollback_available": bool(history) or reg_status.get("history_depth", 0) > 0,
                "signed": bool(ptr.get("signed")) if isinstance(ptr, dict) else False,
                "last_load_error": self._last_load_error,
                **reg_status,
            }


# ---------------------------------------------------------------------------
# Reserved Remote Pull Interface (strictly opt-in, fail-closed)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OtaRemoteSyncConfig:
    """Configuration for the reserved remote OTA knowledge-pack pull client."""

    manifest_url: str | None = None
    require_https: bool = True
    require_signature: bool = True
    max_bytes: int = MAX_OTA_CATALOG_BYTES
    timeout_s: float = 10.0
    public_key_raw_b64: str = OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64
    allow_insecure_http_for_tests: bool = False

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "configured": bool(self.manifest_url and self.manifest_url.strip()),
            "manifest_url": self.manifest_url or "",
            "require_https": self.require_https,
            "require_signature": self.require_signature,
            "max_bytes": self.max_bytes,
            "timeout_s": self.timeout_s,
        }


def _is_disallowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if *ip* is loopback, private, link-local, metadata, or otherwise non-public."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_disallowed_ip(ip.ipv4_mapped)
        if ip.sixtofour is not None and _is_disallowed_ip(ip.sixtofour):
            return True
    return (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_multicast
        or ip.is_reserved
        or not ip.is_global
    )


def _url_origin(url: str) -> tuple[str, str, int]:
    """Return normalized ``(scheme, host, port)`` origin tuple for an HTTP(S) URL."""
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    port = parsed.port if parsed.port is not None else (443 if scheme == "https" else 80)
    return (scheme, host, port)


def _has_valid_ed25519_signature_envelope(signature_b64: str | None) -> bool:
    """Return True if *signature_b64* is a structurally valid 64-byte base64 Ed25519 signature."""
    if not isinstance(signature_b64, str) or not signature_b64.strip():
        return False
    try:
        raw = base64.b64decode(signature_b64.strip(), validate=True)
    except Exception:
        return False
    return len(raw) == 64


def _validate_remote_url(
    url: str,
    *,
    require_https: bool,
    allow_http_tests: bool,
    resolve_dns: bool = True,
) -> str:
    clean = url.strip()
    if not clean:
        raise OtaCatalogStoreError(
            "OTA_SYNC_UNCONFIGURED", "Remote OTA manifest URL is not configured."
        )
    parsed = urllib.parse.urlsplit(clean)
    scheme = parsed.scheme.lower()
    if scheme == "http" and require_https and not allow_http_tests:
        raise OtaCatalogStoreError(
            "OTA_SYNC_HTTPS_REQUIRED",
            f"Remote OTA sync requires HTTPS (got scheme {scheme!r}).",
        )
    if scheme not in {"https", "http"}:
        raise OtaCatalogStoreError(
            "OTA_SYNC_HTTPS_REQUIRED",
            f"Remote OTA sync requires HTTPS (got scheme {scheme!r}).",
        )
    if parsed.username is not None or parsed.password is not None:
        raise OtaCatalogStoreError(
            "OTA_SYNC_INVALID_URL",
            "Remote OTA URL must not contain embedded credentials.",
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise OtaCatalogStoreError(
            "OTA_SYNC_INVALID_URL",
            f"Invalid port in remote OTA URL: {clean!r}",
        ) from exc
    if not parsed.netloc or not parsed.hostname:
        raise OtaCatalogStoreError("OTA_SYNC_INVALID_URL", f"Invalid remote OTA URL: {clean!r}")

    host = parsed.hostname.strip().lower().rstrip(".")
    if not host or "%" in host:
        raise OtaCatalogStoreError("OTA_SYNC_INVALID_URL", f"Invalid remote OTA host: {clean!r}")
    if host in _BLOCKED_METADATA_HOSTS:
        raise OtaCatalogStoreError(
            "OTA_SYNC_INVALID_URL",
            "Remote OTA URL targets a blocked metadata host.",
        )

    if not allow_http_tests:
        if host == "localhost" or host.endswith(".localhost"):
            raise OtaCatalogStoreError(
                "OTA_SYNC_INVALID_URL",
                "Remote OTA URL targets a loopback host.",
            )
        try:
            literal_ip = ipaddress.ip_address(host)
        except ValueError:
            literal_ip = None

        if literal_ip is not None:
            if _is_disallowed_ip(literal_ip):
                raise OtaCatalogStoreError(
                    "OTA_SYNC_INVALID_URL",
                    "Remote OTA URL targets a non-public IP address.",
                )
        elif resolve_dns:
            effective_port = port if port is not None else (443 if scheme == "https" else 80)
            try:
                addr_infos = socket.getaddrinfo(host, effective_port, type=socket.SOCK_STREAM)
            except OSError as exc:
                raise OtaCatalogStoreError(
                    "OTA_SYNC_NETWORK_ERROR",
                    "Remote OTA host could not be resolved.",
                ) from exc
            if not addr_infos:
                raise OtaCatalogStoreError(
                    "OTA_SYNC_NETWORK_ERROR",
                    "Remote OTA host resolved to no addresses.",
                )
            for _family, _socktype, _proto, _canonname, sockaddr in addr_infos:
                addr_str = str(sockaddr[0]).split("%", 1)[0]
                try:
                    resolved_ip = ipaddress.ip_address(addr_str)
                except ValueError as exc:
                    raise OtaCatalogStoreError(
                        "OTA_SYNC_INVALID_URL",
                        "Remote OTA host resolved to an invalid IP address.",
                    ) from exc
                if _is_disallowed_ip(resolved_ip):
                    raise OtaCatalogStoreError(
                        "OTA_SYNC_INVALID_URL",
                        "Remote OTA URL resolves to a non-public IP address.",
                    )

    return clean


class _ValidatedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Strict redirect handler that re-validates every hop and forbids HTTPS downgrades."""

    def __init__(
        self,
        *,
        require_https: bool,
        allow_http_tests: bool,
        max_redirects: int = MAX_OTA_REDIRECTS,
    ) -> None:
        self._require_https = require_https
        self._allow_http_tests = allow_http_tests
        self._max_redirects = max_redirects
        self._redirect_count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self._redirect_count += 1
        if self._redirect_count > self._max_redirects:
            raise OtaCatalogStoreError(
                "OTA_SYNC_INVALID_URL",
                f"Remote OTA fetch exceeded maximum redirects ({self._max_redirects}).",
            )
        resolved_url = urllib.parse.urljoin(req.full_url, newurl)
        orig_scheme = urllib.parse.urlsplit(req.full_url).scheme.lower()
        target_scheme = urllib.parse.urlsplit(resolved_url).scheme.lower()
        if orig_scheme == "https" and target_scheme != "https":
            raise OtaCatalogStoreError(
                "OTA_SYNC_HTTPS_REQUIRED",
                f"Remote OTA sync forbids HTTPS redirect downgrade to scheme {target_scheme!r}.",
            )
        validated = _validate_remote_url(
            resolved_url,
            require_https=self._require_https or (orig_scheme == "https"),
            allow_http_tests=self._allow_http_tests,
            resolve_dns=True,
        )
        return super().redirect_request(req, fp, code, msg, headers, validated)


@dataclass(frozen=True, slots=True)
class HttpFetchResult:
    """Result of a conditional HTTP GET for OTA manifest/pack polling."""

    status: int
    body: bytes
    etag: str | None = None


def _default_http_fetch_conditional(
    url: str,
    timeout_s: float,
    max_bytes: int,
    if_none_match: str | None = None,
    *,
    require_https: bool = True,
    allow_http_tests: bool = False,
) -> HttpFetchResult:
    validated_url = _validate_remote_url(
        url,
        require_https=require_https,
        allow_http_tests=allow_http_tests,
        resolve_dns=True,
    )
    headers = {
        "Accept": "application/json",
        "Cache-Control": "no-store",
        "User-Agent": "EprjPhys-OTA-CatalogSync/1",
    }
    if if_none_match:
        headers["If-None-Match"] = if_none_match
    req = urllib.request.Request(validated_url, method="GET", headers=headers)
    opener = urllib.request.build_opener(
        _ValidatedRedirectHandler(
            require_https=require_https,
            allow_http_tests=allow_http_tests,
        )
    )
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            status = getattr(resp, "status", 200)
            resp_etag = resp.headers.get("ETag") if hasattr(resp, "headers") else None
            if status == 304:
                return HttpFetchResult(status=304, body=b"", etag=resp_etag or if_none_match)
            if status != 200:
                raise OtaCatalogStoreError(
                    "OTA_SYNC_HTTP_ERROR",
                    f"Remote OTA endpoint returned HTTP {status}.",
                )
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise OtaCatalogStoreError(
                        "OTA_SYNC_TOO_LARGE",
                        f"Remote OTA response exceeded max_bytes={max_bytes}.",
                    )
                chunks.append(chunk)
            return HttpFetchResult(status=200, body=b"".join(chunks), etag=resp_etag)
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            resp_etag = exc.headers.get("ETag") if exc.headers else None
            return HttpFetchResult(status=304, body=b"", etag=resp_etag or if_none_match)
        raise OtaCatalogStoreError(
            "OTA_SYNC_HTTP_ERROR",
            f"Remote OTA endpoint returned HTTP {exc.code}.",
        ) from exc
    except OtaCatalogStoreError:
        raise
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise OtaCatalogStoreError(
            "OTA_SYNC_NETWORK_ERROR", f"Remote OTA fetch failed: {exc}"
        ) from exc


def _default_http_fetch(
    url: str,
    timeout_s: float,
    max_bytes: int,
    *,
    require_https: bool = True,
    allow_http_tests: bool = False,
) -> bytes:
    return _default_http_fetch_conditional(
        url,
        timeout_s,
        max_bytes,
        require_https=require_https,
        allow_http_tests=allow_http_tests,
    ).body


class OtaRemoteSyncClient:
    """Reserved remote pull client for signed OTA knowledge packs.

    Never connects automatically; callers must explicitly invoke ``sync()``.
    Supports either:
    1. A remote manifest JSON ``{"pack_url": "...", "sha256": "...", "signature": "..."}``, or
    2. A direct signed OTA pack JSON ``{"schema_version": 1, "domains": {...}}``.
    """

    def __init__(
        self,
        config: OtaRemoteSyncConfig | None = None,
        *,
        store: OtaCatalogStore | None = None,
        registry: OtaCatalogRegistry | None = None,
        fetcher: Callable[[str, float, int], bytes] | None = None,
        conditional_fetcher: Callable[[str, float, int, str | None], HttpFetchResult] | None = None,
    ) -> None:
        self._config = config or OtaRemoteSyncConfig()
        self._store = store
        self._registry = (
            registry
            if registry is not None
            else (store.registry if store is not None else get_ota_registry())
        )
        self._fetcher = fetcher
        self._conditional_fetcher = conditional_fetcher
        self._last_etag: str | None = None

    @property
    def config(self) -> OtaRemoteSyncConfig:
        return self._config

    @property
    def last_etag(self) -> str | None:
        return self._last_etag

    def _uses_default_transport(self) -> bool:
        return self._fetcher is None and self._conditional_fetcher is None

    def _fetch_manifest(self, url: str, if_none_match: str | None) -> HttpFetchResult:
        if self._conditional_fetcher is not None:
            return self._conditional_fetcher(
                url, self._config.timeout_s, self._config.max_bytes, if_none_match
            )
        if self._fetcher is not None:
            raw = self._fetcher(url, self._config.timeout_s, self._config.max_bytes)
            return HttpFetchResult(status=200, body=raw, etag=None)
        return _default_http_fetch_conditional(
            url,
            self._config.timeout_s,
            self._config.max_bytes,
            if_none_match,
            require_https=self._config.require_https,
            allow_http_tests=self._config.allow_insecure_http_for_tests,
        )

    def _fetch_bytes(self, url: str) -> bytes:
        if self._fetcher is not None:
            return self._fetcher(url, self._config.timeout_s, self._config.max_bytes)
        if self._conditional_fetcher is not None:
            return self._conditional_fetcher(
                url, self._config.timeout_s, self._config.max_bytes, None
            ).body
        return _default_http_fetch(
            url,
            self._config.timeout_s,
            self._config.max_bytes,
            require_https=self._config.require_https,
            allow_http_tests=self._config.allow_insecure_http_for_tests,
        )

    def sync(
        self,
        *,
        url_override: str | None = None,
        dry_run: bool = False,
        if_none_match: str | None = None,
        skip_if_unchanged: bool = False,
    ) -> dict[str, Any]:
        """Pull, verify (HTTPS + size + SHA-256 + Ed25519), and optionally apply a remote pack."""
        raw_url = url_override if url_override is not None else self._config.manifest_url
        if not raw_url or not raw_url.strip():
            return {
                "ok": False,
                "status": "unconfigured",
                "error_code": "OTA_SYNC_UNCONFIGURED",
                "error": "Remote OTA catalog URL is not configured.",
            }

        resolve_dns = self._uses_default_transport()
        target_url = _validate_remote_url(
            raw_url,
            require_https=self._config.require_https,
            allow_http_tests=self._config.allow_insecure_http_for_tests,
            resolve_dns=resolve_dns,
        )
        eff_etag = (
            if_none_match
            if if_none_match is not None
            else (self._last_etag if skip_if_unchanged else None)
        )
        fetch_res = self._fetch_manifest(target_url, eff_etag)
        if fetch_res.status == 304:
            if fetch_res.etag:
                self._last_etag = fetch_res.etag
            active = self._registry.get_active_snapshot()
            return {
                "ok": True,
                "status": "not_modified",
                "revision": active.manifest.revision,
                "sha256": active.sha256,
                "etag": self._last_etag or "",
            }
        raw_manifest = fetch_res.body
        if fetch_res.etag:
            self._last_etag = fetch_res.etag
        if len(raw_manifest) > self._config.max_bytes:
            raise OtaCatalogStoreError(
                "OTA_SYNC_TOO_LARGE",
                f"Remote OTA payload exceeded max_bytes={self._config.max_bytes}.",
            )
        try:
            top = json.loads(raw_manifest.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OtaCatalogStoreError(
                "OTA_SYNC_INVALID_JSON", f"Malformed remote JSON: {exc}"
            ) from exc
        if not isinstance(top, dict):
            raise OtaCatalogStoreError(
                "OTA_SYNC_INVALID_JSON", "Remote OTA JSON must be an object."
            )

        signature: str | None = (
            top.get("signature") if isinstance(top.get("signature"), str) else None
        )
        key_id: str | None = top.get("key_id") if isinstance(top.get("key_id"), str) else None
        expected_sha: str | None = (
            top.get("sha256").strip().lower() if isinstance(top.get("sha256"), str) else None
        )

        if "pack_url" in top:
            if skip_if_unchanged:
                active = self._registry.get_active_snapshot()
                manifest_rev = str(top.get("revision") or "").strip()
                if active.is_active and (
                    (expected_sha and active.sha256 == expected_sha)
                    or (manifest_rev and active.manifest.revision == manifest_rev)
                ):
                    return {
                        "ok": True,
                        "status": "up_to_date",
                        "revision": active.manifest.revision,
                        "sha256": active.sha256,
                        "etag": self._last_etag or "",
                    }
            if self._config.require_signature and not _has_valid_ed25519_signature_envelope(
                signature
            ):
                raise OtaCatalogStoreError(
                    "OTA_SIGNATURE_INVALID",
                    "Remote OTA manifest is missing a valid Ed25519 signature.",
                )
            pack_url_raw = str(top.get("pack_url") or "").strip()
            if not pack_url_raw:
                raise OtaCatalogStoreError(
                    "OTA_SYNC_INVALID_URL",
                    "Remote OTA manifest pack_url is empty.",
                )
            pack_url = _validate_remote_url(
                urllib.parse.urljoin(target_url, pack_url_raw),
                require_https=self._config.require_https,
                allow_http_tests=self._config.allow_insecure_http_for_tests,
                resolve_dns=resolve_dns,
            )
            if _url_origin(pack_url) != _url_origin(target_url):
                raise OtaCatalogStoreError(
                    "OTA_SYNC_INVALID_URL",
                    "Remote OTA pack_url must match the manifest origin.",
                )
            raw_pack = self._fetch_bytes(pack_url)
            if len(raw_pack) > self._config.max_bytes:
                raise OtaCatalogStoreError(
                    "OTA_SYNC_TOO_LARGE",
                    f"Remote OTA pack exceeded max_bytes={self._config.max_bytes}.",
                )
            actual_raw_sha = hashlib.sha256(raw_pack).hexdigest()
            if expected_sha and actual_raw_sha != expected_sha:
                raise OtaCatalogStoreError(
                    "OTA_SYNC_HASH_MISMATCH",
                    f"Remote OTA pack SHA-256 mismatch: expected {expected_sha}, "
                    f"got {actual_raw_sha}.",
                )
            try:
                pack_obj = json.loads(raw_pack.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise OtaCatalogStoreError(
                    "OTA_SYNC_INVALID_JSON", f"Malformed remote pack JSON: {exc}"
                ) from exc
            if not isinstance(pack_obj, dict):
                raise OtaCatalogStoreError(
                    "OTA_SYNC_INVALID_JSON", "Remote OTA pack must be an object."
                )
            if not signature and isinstance(pack_obj.get("signature"), str):
                signature = pack_obj["signature"]
            if not key_id and isinstance(pack_obj.get("key_id"), str):
                key_id = pack_obj["key_id"]
        else:
            pack_obj = top
            if expected_sha:
                canon_sha = hashlib.sha256(canonical_pack_bytes(pack_obj)).hexdigest()
                if canon_sha != expected_sha:
                    raise OtaCatalogStoreError(
                        "OTA_SYNC_HASH_MISMATCH",
                        f"Remote OTA pack SHA-256 mismatch: expected {expected_sha}, "
                        f"got {canon_sha}.",
                    )

        try:
            normalized = validate_ota_pack(pack_obj)
        except OtaValidationError as exc:
            raise OtaCatalogStoreError("OTA_VALIDATION_FAILED", str(exc)) from exc

        if (self._config.require_signature or signature) and not verify_ota_pack_signature(
            normalized,
            signature,
            public_key_raw_b64=self._config.public_key_raw_b64,
        ):
            raise OtaCatalogStoreError(
                "OTA_SIGNATURE_INVALID",
                "Remote OTA knowledge pack failed Ed25519 signature verification.",
            )

        digest = hashlib.sha256(canonical_pack_bytes(normalized)).hexdigest()
        if dry_run:
            return {
                "ok": True,
                "status": "dry_run_verified",
                "revision": normalized["revision"],
                "pack_id": normalized["pack_id"],
                "sha256": digest,
                "signed": bool(signature),
            }

        if self._store is not None:
            snap = self._store.apply_pack(
                normalized,
                signature=signature,
                key_id=key_id,
                source="remote_sync",
                require_signature=self._config.require_signature,
            )
        else:
            snap = self._registry.apply(normalized, source="remote_sync", sha256=digest)

        return {
            "ok": True,
            "status": "applied",
            "revision": snap.manifest.revision,
            "pack_id": snap.manifest.pack_id,
            "sha256": snap.sha256,
            "signed": bool(signature),
            "manifest": snap.manifest.to_dict(),
        }


__all__ = [
    "MAX_OTA_CATALOG_BYTES",
    "MAX_PERSISTED_HISTORY",
    "OTA_SYNC_URL_ENV",
    "SHA256_HEX_RE",
    "HttpFetchResult",
    "OtaCatalogStore",
    "OtaCatalogStoreError",
    "OtaRemoteSyncClient",
    "OtaRemoteSyncConfig",
    "canonical_pack_bytes",
    "sign_ota_pack",
    "verify_ota_pack_signature",
]
