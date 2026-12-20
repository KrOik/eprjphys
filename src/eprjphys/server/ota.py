"""Loopback-only OTA bundle store and HTTP artifact handler for JLC EDA extensions.

Pure Python 3.11+ stdlib module. Serves `/ota/manifest` and
`/ota/bundles/<64-hex>.js` with strict ABI, size, loopback-host, and live
SHA-256 re-verification on every read. Supports atomic publish and verified
rollback without exposing any HTTP upload or execution endpoints.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eprjphys import __version__

OTA_ABI_VERSION: int = 1
MAX_BUNDLE_BYTES: int = 8_000_000
SHA256_HEX_RE: re.Pattern[str] = re.compile(r"^[a-f0-9]{64}$")
BUNDLE_PATH_RE: re.Pattern[str] = re.compile(r"^/ota/bundles/([a-f0-9]{64})\.js$")
MANIFEST_PATH: str = "/ota/manifest"

OTA_RESPONSE_HEADERS: dict[str, str] = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}

_ALLOWED_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "::1", "localhost"})
_HOST_PORT_RE: re.Pattern[str] = re.compile(r"^([^:\[\]/\s]+)(?::([0-9]{1,5}))?$")
_IPV6_BRACKET_RE: re.Pattern[str] = re.compile(r"^\[([^\]]+)\](?::([0-9]{1,5}))?$")


class OtaError(ValueError):
    """Structured OTA validation, precheck, or storage error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class OtaHttpResponse:
    """Serialized HTTP response for `/ota/*` routes."""

    status: int
    content_type: str
    body: bytes
    headers: dict[str, str]


def is_loopback_host(host: str | None) -> bool:
    """Return True iff `host` is strictly `127.0.0.1`, `::1`, or `localhost`.

    Accepts optional `:port` suffix (e.g. from an HTTP `Host` header) and
    bracketed IPv6 (`[::1]` or `[::1]:49620`). Rejects URLs, wildcards,
    subdomains (e.g. `localhost.evil.com`), other `127.x.y.z` addresses,
    and empty values.
    """
    if not isinstance(host, str):
        return False
    raw = host.strip().lower()
    if not raw or "://" in raw or "/" in raw or "@" in raw or " " in raw:
        return False

    if raw in _ALLOWED_LOOPBACK_HOSTS:
        return True

    bracket_match = _IPV6_BRACKET_RE.match(raw)
    if bracket_match:
        addr, port_str = bracket_match.group(1), bracket_match.group(2)
        if addr != "::1":
            return False
        if port_str is not None:
            port = int(port_str)
            if not (1 <= port <= 65535):
                return False
        return True

    host_match = _HOST_PORT_RE.match(raw)
    if host_match:
        name, port_str = host_match.group(1), host_match.group(2)
        if name not in {"127.0.0.1", "localhost"}:
            return False
        if port_str is not None:
            port = int(port_str)
            if not (1 <= port <= 65535):
                return False
        return True

    return False


def _utc_iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_bytes(target_path: Path, data: bytes, *, temp_prefix: str) -> None:
    """Write bytes to a sibling temp file, fsync, and atomically rename."""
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


def run_node_precheck(
    code: str | bytes,
    *,
    script_path: Path | None = None,
    timeout_ms: int = 5000,
    node_bin: str = "node",
) -> dict[str, Any]:
    """Run the Node 22 isolated sandbox precheck on a candidate task module."""
    raw = code.encode("utf-8") if isinstance(code, str) else bytes(code)
    if not (1 <= len(raw) <= MAX_BUNDLE_BYTES):
        raise OtaError(
            "INVALID_TASK_MODULE_SIZE",
            f"Bundle byte length {len(raw)} must be within 1..{MAX_BUNDLE_BYTES}.",
        )

    if script_path is None:
        repo_root = Path(__file__).resolve().parents[3]
        script_path = repo_root / "jlc-extension" / "precheck_task_module.mjs"
    script_path = Path(script_path).resolve()
    if not script_path.is_file():
        raise OtaError("OTA_PRECHECK_MISSING", f"Precheck script not found: {script_path}")

    with tempfile.NamedTemporaryFile(
        prefix="eprjphys_precheck_", suffix=".js", delete=False
    ) as tmp:
        tmp.write(raw)
        tmp_file = Path(tmp.name)

    try:
        proc = subprocess.run(
            [
                node_bin,
                str(script_path),
                str(tmp_file),
                "--timeout",
                str(int(timeout_ms)),
                "--json",
            ],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            capture_output=True,
            text=True,
            timeout=max(5.0, (timeout_ms / 1000.0) + 5.0),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise OtaError("OTA_PRECHECK_FAILED", f"Failed to execute Node precheck: {exc}") from exc
    finally:
        with contextlib.suppress(OSError):
            tmp_file.unlink(missing_ok=True)

    combined = (proc.stdout or proc.stderr or "").strip()
    parsed: dict[str, Any] = {}
    if combined:
        try:
            parsed = json.loads(combined.splitlines()[-1])
        except json.JSONDecodeError:
            parsed = {"ok": False, "error": combined[:300]}

    if proc.returncode != 0 or parsed.get("ok") is not True:
        code_name = str(parsed.get("code") or "OTA_PRECHECK_FAILED")
        err_msg = str(parsed.get("error") or f"Node precheck exited with code {proc.returncode}")
        raise OtaError(code_name, err_msg)

    return parsed


class OtaBundleStore:
    """Loopback-only, live-verified OTA bundle store with atomic manifest flips."""

    def __init__(
        self,
        root_dir: Path | str,
        *,
        allowed_abi: int = OTA_ABI_VERSION,
        max_bytes: int = MAX_BUNDLE_BYTES,
    ) -> None:
        if type(allowed_abi) is not int or allowed_abi <= 0:
            raise ValueError("allowed_abi must be a positive integer.")
        if type(max_bytes) is not int or not (1 <= max_bytes <= MAX_BUNDLE_BYTES):
            raise ValueError(f"max_bytes must be within 1..{MAX_BUNDLE_BYTES}.")
        self._root_dir = Path(root_dir).resolve()
        self._bundles_dir = self._root_dir / "bundles"
        self._manifest_path = self._root_dir / "manifest.json"
        self._allowed_abi = allowed_abi
        self._max_bytes = max_bytes
        self._lock = threading.RLock()

    @property
    def root_dir(self) -> Path:
        return self._root_dir

    @property
    def bundles_dir(self) -> Path:
        return self._bundles_dir

    @property
    def manifest_path(self) -> Path:
        return self._manifest_path

    def _bundle_path(self, sha256: str) -> Path | None:
        if not isinstance(sha256, str) or not SHA256_HEX_RE.match(sha256):
            return None
        candidate = (self._bundles_dir / f"{sha256}.js").resolve()
        try:
            candidate.relative_to(self._bundles_dir.resolve())
        except ValueError:
            return None
        return candidate

    def _validate_manifest_schema(self, data: Any) -> dict[str, Any] | None:
        if not isinstance(data, dict):
            return None
        abi = data.get("abi")
        sha256 = data.get("sha256")
        byte_len = data.get("bytes")
        if type(abi) is not int or abi != self._allowed_abi:
            return None
        if not isinstance(sha256, str) or not SHA256_HEX_RE.match(sha256):
            return None
        if type(byte_len) is not int or not (1 <= byte_len <= self._max_bytes):
            return None
        return data

    def _read_verified_bundle(
        self,
        sha256: str,
        *,
        expected_bytes: int | None = None,
    ) -> bytes | None:
        path = self._bundle_path(sha256)
        if path is None or not path.is_file():
            return None
        try:
            raw = path.read_bytes()
        except OSError:
            return None
        if not (1 <= len(raw) <= self._max_bytes):
            return None
        if expected_bytes is not None and len(raw) != expected_bytes:
            return None
        actual_sha = hashlib.sha256(raw).hexdigest()
        if actual_sha != sha256:
            return None
        return raw

    def _invoke_precheck(
        self,
        precheck: Callable[[bytes], Any] | None,
        raw: bytes,
    ) -> None:
        if precheck is None:
            return
        try:
            outcome = precheck(raw)
        except OtaError:
            raise
        except Exception as exc:
            raise OtaError("OTA_PRECHECK_FAILED", f"Bundle precheck failed: {exc}") from exc

        if outcome is False:
            raise OtaError("OTA_PRECHECK_FAILED", "Bundle precheck returned False.")
        if isinstance(outcome, dict) and outcome.get("ok") is False:
            err_code = str(outcome.get("code") or "OTA_PRECHECK_FAILED")
            err_msg = str(outcome.get("error") or "Bundle precheck rejected candidate.")
            raise OtaError(err_code, err_msg)

    def get_manifest(self) -> dict[str, Any] | None:
        """Read and live-verify the active OTA manifest and its referenced bundle."""
        with self._lock:
            if not self._manifest_path.is_file():
                return None
            try:
                parsed = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return None

            manifest = self._validate_manifest_schema(parsed)
            if manifest is None:
                return None

            verified = self._read_verified_bundle(
                manifest["sha256"],
                expected_bytes=manifest["bytes"],
            )
            if verified is None:
                return None
            return dict(manifest)

    def get_bundle(self, sha256: str) -> bytes | None:
        """Read and live-verify a bundle by 64-hex SHA-256; return None on mismatch."""
        with self._lock:
            return self._read_verified_bundle(sha256)

    def publish_bundle(
        self,
        code: str | bytes,
        *,
        abi: int = OTA_ABI_VERSION,
        version: str = __version__,
        build_stamp: str | None = None,
        precheck: Callable[[bytes], Any] | None = None,
    ) -> dict[str, Any]:
        """Validate, optionally precheck, write `<sha256>.js`, and atomically flip manifest."""
        if type(abi) is not int or abi != self._allowed_abi:
            raise OtaError(
                "OTA_ABI_MISMATCH",
                f"Expected ABI {self._allowed_abi}, got {abi!r}.",
            )

        raw = code.encode("utf-8") if isinstance(code, str) else bytes(code)
        if not (1 <= len(raw) <= self._max_bytes):
            raise OtaError(
                "INVALID_TASK_MODULE_SIZE",
                f"Bundle size {len(raw)} bytes must be within 1..{self._max_bytes}.",
            )

        self._invoke_precheck(precheck, raw)

        sha256 = hashlib.sha256(raw).hexdigest()
        manifest: dict[str, Any] = {
            "abi": abi,
            "sha256": sha256,
            "bytes": len(raw),
            "version": str(version).strip() or __version__,
            "url": f"/ota/bundles/{sha256}.js",
            "published_at": _utc_iso_now(),
        }
        if build_stamp is not None and str(build_stamp).strip():
            manifest["build_stamp"] = str(build_stamp).strip()

        manifest_bytes = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8")

        with self._lock:
            bundle_path = self._bundles_dir / f"{sha256}.js"
            _atomic_write_bytes(bundle_path, raw, temp_prefix=f"bundle-{sha256[:12]}")
            _atomic_write_bytes(self._manifest_path, manifest_bytes, temp_prefix="manifest")

        return manifest

    def rollback_bundle(
        self,
        target_sha256: str,
        *,
        version: str | None = None,
        build_stamp: str | None = None,
        precheck: Callable[[bytes], Any] | None = None,
    ) -> dict[str, Any]:
        """Re-hash and re-precheck a historical bundle before atomically flipping manifest."""
        if not isinstance(target_sha256, str) or not SHA256_HEX_RE.match(target_sha256):
            raise OtaError(
                "OTA_INVALID_HASH",
                f"target_sha256 must be 64 lowercase hex characters, got {target_sha256!r}.",
            )

        with self._lock:
            path = self._bundle_path(target_sha256)
            if path is None or not path.is_file():
                raise OtaError(
                    "OTA_BUNDLE_NOT_FOUND",
                    f"Historical bundle {target_sha256} does not exist.",
                )
            raw = path.read_bytes()
            if not (1 <= len(raw) <= self._max_bytes):
                raise OtaError(
                    "INVALID_TASK_MODULE_SIZE",
                    f"Bundle size {len(raw)} bytes is outside 1..{self._max_bytes}.",
                )
            actual_sha = hashlib.sha256(raw).hexdigest()
            if actual_sha != target_sha256:
                raise OtaError(
                    "OTA_HASH_MISMATCH",
                    f"Bundle {target_sha256} failed live SHA-256 verification.",
                )

            self._invoke_precheck(precheck, raw)

            resolved_version = version
            if not resolved_version and self._manifest_path.is_file():
                try:
                    prev = json.loads(self._manifest_path.read_text(encoding="utf-8"))
                    if isinstance(prev, dict) and isinstance(prev.get("version"), str):
                        resolved_version = prev["version"]
                except (OSError, json.JSONDecodeError):
                    pass

            manifest: dict[str, Any] = {
                "abi": self._allowed_abi,
                "sha256": target_sha256,
                "bytes": len(raw),
                "version": str(resolved_version or __version__),
                "url": f"/ota/bundles/{target_sha256}.js",
                "published_at": _utc_iso_now(),
                "rolled_back": True,
            }
            if build_stamp is not None and str(build_stamp).strip():
                manifest["build_stamp"] = str(build_stamp).strip()

            manifest_bytes = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8")
            _atomic_write_bytes(self._manifest_path, manifest_bytes, temp_prefix="manifest")
            return manifest

    def handle_http_request(
        self,
        method: str,
        path: str,
        *,
        client_host: str | None = None,
        host_header: str | None = None,
    ) -> OtaHttpResponse:
        """Handle `/ota/manifest` and `/ota/bundles/<64-hex>.js` HTTP requests."""
        base_headers = dict(OTA_RESPONSE_HEADERS)

        if client_host is not None and not is_loopback_host(client_host):
            return _json_response(
                403,
                {
                    "ok": False,
                    "error": "OTA endpoints are restricted to loopback clients.",
                    "error_type": "OtaLoopbackRequiredError",
                },
                base_headers,
            )

        if host_header is not None and not is_loopback_host(host_header):
            return _json_response(
                403,
                {
                    "ok": False,
                    "error": "OTA endpoints require a loopback Host header.",
                    "error_type": "OtaLoopbackRequiredError",
                },
                base_headers,
            )

        if method.upper() != "GET":
            headers = dict(base_headers)
            headers["Allow"] = "GET"
            return _json_response(
                405,
                {
                    "ok": False,
                    "error": "Method not allowed; OTA endpoints accept GET only.",
                    "error_type": "MethodNotAllowedError",
                },
                headers,
            )

        clean_path = path.split("?", 1)[0]
        if clean_path == MANIFEST_PATH:
            manifest = self.get_manifest()
            if manifest is None:
                return _json_response(
                    404,
                    {
                        "ok": False,
                        "error": "No valid OTA manifest available.",
                        "error_type": "OtaNotFoundError",
                    },
                    base_headers,
                )
            return _json_response(200, manifest, base_headers)

        bundle_match = BUNDLE_PATH_RE.match(clean_path)
        if bundle_match:
            sha256 = bundle_match.group(1)
            raw = self.get_bundle(sha256)
            if raw is None:
                return _json_response(
                    404,
                    {
                        "ok": False,
                        "error": "Requested OTA bundle was not found or failed verification.",
                        "error_type": "OtaNotFoundError",
                    },
                    base_headers,
                )
            return OtaHttpResponse(
                status=200,
                content_type="application/javascript; charset=utf-8",
                body=raw,
                headers=base_headers,
            )

        return _json_response(
            404,
            {
                "ok": False,
                "error": f"Unknown OTA route: {clean_path}",
                "error_type": "OtaNotFoundError",
            },
            base_headers,
        )


def _json_response(
    status: int,
    payload: dict[str, Any],
    headers: dict[str, str],
) -> OtaHttpResponse:
    return OtaHttpResponse(
        status=status,
        content_type="application/json; charset=utf-8",
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=dict(headers),
    )


__all__ = [
    "BUNDLE_PATH_RE",
    "MANIFEST_PATH",
    "MAX_BUNDLE_BYTES",
    "OTA_ABI_VERSION",
    "OTA_RESPONSE_HEADERS",
    "SHA256_HEX_RE",
    "OtaBundleStore",
    "OtaError",
    "OtaHttpResponse",
    "is_loopback_host",
    "run_node_precheck",
]
