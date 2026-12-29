"""Loopback-only OTA bundle store and HTTP artifact handler for JLC EDA extensions.

Pure Python 3.11+ stdlib module. Serves `/ota/manifest` and
`/ota/bundles/<64-hex>.js` with strict ABI, size, loopback-host, and live
SHA-256 re-verification on every read. Supports atomic publish and verified
rollback without exposing any HTTP upload or execution endpoints.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import subprocess
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eprjphys import __version__
from eprjphys.server.release_trust import (
    OFFICIAL_RELEASE_KEY_ID,
    OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64,
    compute_key_id,
    ed25519_public_from_seed,
    ed25519_sign,
    ed25519_verify,
)

OTA_ABI_VERSION: int = 1
MAX_BUNDLE_BYTES: int = 8_000_000
SHA256_HEX_RE: re.Pattern[str] = re.compile(r"^[a-f0-9]{64}$")
BUNDLE_PATH_RE: re.Pattern[str] = re.compile(r"^/ota/bundles/([a-f0-9]{64})\.js$")
CATALOG_PACK_PATH_RE: re.Pattern[str] = re.compile(r"^/ota/catalogs/([a-f0-9]{64})\.json$")
MANIFEST_PATH: str = "/ota/manifest"
OTA_SIGNATURE_ALG: str = "Ed25519"
_SIGNATURE_ENVELOPE_KEYS: frozenset[str] = frozenset({"signature", "signature_alg", "key_id"})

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

    try:
        proc = subprocess.run(
            [
                node_bin,
                "--permission",
                f"--allow-fs-read={script_path}",
                "--allow-child-process",
                str(script_path),
                "--stdin",
                "--timeout",
                str(int(timeout_ms)),
                "--json",
            ],
            input=raw,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            capture_output=True,
            timeout=max(5.0, (timeout_ms / 1000.0) + 5.0),
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise OtaError("OTA_PRECHECK_FAILED", f"Failed to execute Node precheck: {exc}") from exc

    stdout_text = proc.stdout.decode("utf-8", errors="replace") if proc.stdout else ""
    stderr_text = proc.stderr.decode("utf-8", errors="replace") if proc.stderr else ""
    combined = (stdout_text or stderr_text).strip()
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


def _format_js_float(value: float) -> str:
    """Format a finite Python float identically to ES6 JSON.stringify(number)."""
    if not math.isfinite(value):
        raise ValueError("Non-finite float is not valid in canonical JSON.")
    if value == 0.0:
        return "0"
    if value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    raw = repr(value)
    # Python uses e-07 / e+21; JS uses e-7 / e+21 (no leading zero in exponent)
    if "e" in raw or "E" in raw:
        mantissa, exp = raw.lower().split("e", 1)
        sign = exp[0] if exp and exp[0] in "+-" else "+"
        digits = exp[1:] if exp and exp[0] in "+-" else exp
        digits = digits.lstrip("0") or "0"
        return f"{mantissa}e{sign}{digits}"
    return raw


def _canonical_json_str(value: Any) -> str:
    """Serialize *value* deterministically matching JS canonicalJsonStringify."""
    if value is None or isinstance(value, bool):
        return json.dumps(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _format_js_float(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_canonical_json_str(item) for item in value) + "]"
    if isinstance(value, Mapping):
        parts: list[str] = []
        for k in sorted(value.keys(), key=str):
            key_json = json.dumps(str(k), ensure_ascii=False)
            parts.append(key_json + ":" + _canonical_json_str(value[k]))
        return "{" + ",".join(parts) + "}"
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def canonical_manifest_bytes(manifest: Mapping[str, Any]) -> bytes:
    """Serialize an OTA manifest (excluding signature envelope fields) deterministically."""
    unsigned = {k: v for k, v in manifest.items() if k not in _SIGNATURE_ENVELOPE_KEYS}
    return _canonical_json_str(unsigned).encode("utf-8")


def sign_ota_manifest(manifest: Mapping[str, Any], private_seed: bytes) -> dict[str, Any]:
    """Return a copy of *manifest* signed with RFC 8032 Ed25519."""
    pub_raw = ed25519_public_from_seed(private_seed)
    key_id = compute_key_id(pub_raw)
    signed = {k: v for k, v in manifest.items() if k not in _SIGNATURE_ENVELOPE_KEYS}
    payload = canonical_manifest_bytes(signed)
    sig_b64 = base64.b64encode(ed25519_sign(private_seed, payload)).decode("ascii")
    signed["signature_alg"] = OTA_SIGNATURE_ALG
    signed["key_id"] = key_id
    signed["signature"] = sig_b64
    return signed


def verify_ota_manifest_signature(
    manifest: Mapping[str, Any],
    *,
    public_key_raw_b64: str = OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64,
) -> bool:
    """Verify the Ed25519 signature on an OTA manifest (fail-closed)."""
    if not isinstance(manifest, Mapping):
        return False
    sig_b64 = manifest.get("signature")
    if not isinstance(sig_b64, str) or not sig_b64.strip():
        return False
    alg = manifest.get("signature_alg")
    if alg is not None and alg != OTA_SIGNATURE_ALG:
        return False
    try:
        pub_bytes = base64.b64decode(public_key_raw_b64.strip(), validate=True)
        sig_bytes = base64.b64decode(sig_b64.strip(), validate=True)
        payload = canonical_manifest_bytes(manifest)
    except Exception:
        return False
    return ed25519_verify(pub_bytes, payload, sig_bytes)


class OtaBundleStore:
    """Loopback-only, live-verified OTA store with Ed25519-signed JSON catalog manifests.

    Serving executable `.js` bundles is disabled by default (`allow_js_bundles=False`).
    """

    def __init__(
        self,
        root_dir: Path | str,
        *,
        allowed_abi: int = OTA_ABI_VERSION,
        max_bytes: int = MAX_BUNDLE_BYTES,
        allow_js_bundles: bool = False,
        public_key_raw_b64: str = OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64,
    ) -> None:
        if type(allowed_abi) is not int or allowed_abi <= 0:
            raise ValueError("allowed_abi must be a positive integer.")
        if type(max_bytes) is not int or not (1 <= max_bytes <= MAX_BUNDLE_BYTES):
            raise ValueError(f"max_bytes must be within 1..{MAX_BUNDLE_BYTES}.")
        self._root_dir = Path(root_dir).resolve()
        self._bundles_dir = self._root_dir / "bundles"
        self._catalogs_dir = self._root_dir / "catalogs"
        self._manifest_path = self._root_dir / "manifest.json"
        self._allowed_abi = allowed_abi
        self._max_bytes = max_bytes
        self._allow_js_bundles = bool(allow_js_bundles)
        self._public_key_raw_b64 = public_key_raw_b64
        self._lock = threading.RLock()

    @property
    def allow_js_bundles(self) -> bool:
        return self._allow_js_bundles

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

    def _catalog_pack_path(self, sha256: str) -> Path | None:
        if not isinstance(sha256, str) or not SHA256_HEX_RE.match(sha256):
            return None
        candidate = (self._catalogs_dir / f"{sha256}.json").resolve()
        try:
            candidate.relative_to(self._catalogs_dir.resolve())
        except ValueError:
            return None
        return candidate

    def _read_verified_catalog_pack(
        self,
        sha256: str,
        *,
        expected_bytes: int | None = None,
    ) -> bytes | None:
        path = self._catalog_pack_path(sha256)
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
        if hashlib.sha256(raw).hexdigest() != sha256:
            return None
        return raw

    def get_catalog_pack(self, sha256: str) -> bytes | None:
        """Read and live-verify a JSON knowledge pack by 64-hex SHA-256."""
        with self._lock:
            return self._read_verified_catalog_pack(sha256)

    def publish_catalog_manifest(
        self,
        pack: Mapping[str, Any],
        *,
        private_seed: bytes,
        abi: int = OTA_ABI_VERSION,
        version: str = __version__,
        build_stamp: str | None = None,
    ) -> dict[str, Any]:
        """Publish a JSON knowledge pack and atomically write its Ed25519-signed manifest."""
        if not isinstance(pack, Mapping):
            raise OtaError("OTA_INVALID_PACK", "JSON knowledge pack must be a JSON object.")
        if type(abi) is not int or abi != self._allowed_abi:
            raise OtaError(
                "OTA_ABI_MISMATCH",
                f"Expected ABI {self._allowed_abi}, got {abi!r}.",
            )
        raw = json.dumps(
            dict(pack),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        if not (1 <= len(raw) <= self._max_bytes):
            raise OtaError(
                "INVALID_TASK_MODULE_SIZE",
                f"Pack size {len(raw)} bytes must be within 1..{self._max_bytes}.",
            )

        sha256 = hashlib.sha256(raw).hexdigest()
        manifest: dict[str, Any] = {
            "kind": "catalog_pack",
            "abi": abi,
            "sha256": sha256,
            "bytes": len(raw),
            "version": str(version).strip() or __version__,
            "url": f"/ota/catalogs/{sha256}.json",
            "published_at": _utc_iso_now(),
        }
        if isinstance(pack.get("revision"), str) and pack["revision"].strip():
            manifest["revision"] = pack["revision"].strip()
        if isinstance(pack.get("pack_id"), str) and pack["pack_id"].strip():
            manifest["pack_id"] = pack["pack_id"].strip()
        if build_stamp is not None and str(build_stamp).strip():
            manifest["build_stamp"] = str(build_stamp).strip()

        signed_manifest = sign_ota_manifest(manifest, private_seed)
        manifest_bytes = (
            json.dumps(signed_manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
        ).encode("utf-8")

        with self._lock:
            pack_path = self._catalogs_dir / f"{sha256}.json"
            _atomic_write_bytes(pack_path, raw, temp_prefix=f"catalog-{sha256[:12]}")
            _atomic_write_bytes(self._manifest_path, manifest_bytes, temp_prefix="manifest")

        return signed_manifest

    def get_manifest(self) -> dict[str, Any] | None:
        """Read and live-verify the active OTA manifest and its referenced artifact."""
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

            if manifest.get("kind") == "catalog_pack":
                if not verify_ota_manifest_signature(
                    manifest, public_key_raw_b64=self._public_key_raw_b64
                ):
                    return None
                verified_pack = self._read_verified_catalog_pack(
                    manifest["sha256"],
                    expected_bytes=manifest["bytes"],
                )
                if verified_pack is None:
                    return None
                return dict(manifest)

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
        private_seed: bytes | None = None,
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
        if private_seed is not None:
            manifest = sign_ota_manifest(manifest, private_seed)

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
            if manifest.get("kind") != "catalog_pack" and not self._allow_js_bundles:
                return _json_response(
                    403,
                    {
                        "ok": False,
                        "error": "Serving executable JS OTA manifests is disabled by default.",
                        "error_type": "OtaJsBundlesDisabledError",
                    },
                    base_headers,
                )
            return _json_response(200, manifest, base_headers)

        catalog_match = CATALOG_PACK_PATH_RE.match(clean_path)
        if catalog_match:
            sha256 = catalog_match.group(1)
            raw = self.get_catalog_pack(sha256)
            if raw is None:
                return _json_response(
                    404,
                    {
                        "ok": False,
                        "error": (
                            "Requested OTA knowledge pack was not found "
                            "or failed verification."
                        ),
                        "error_type": "OtaNotFoundError",
                    },
                    base_headers,
                )
            return OtaHttpResponse(
                status=200,
                content_type="application/json; charset=utf-8",
                body=raw,
                headers=base_headers,
            )

        bundle_match = BUNDLE_PATH_RE.match(clean_path)
        if bundle_match:
            if not self._allow_js_bundles:
                return _json_response(
                    403,
                    {
                        "ok": False,
                        "error": "Serving executable JS OTA bundles is disabled by default.",
                        "error_type": "OtaJsBundlesDisabledError",
                    },
                    base_headers,
                )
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
    "CATALOG_PACK_PATH_RE",
    "MANIFEST_PATH",
    "MAX_BUNDLE_BYTES",
    "OFFICIAL_RELEASE_KEY_ID",
    "OFFICIAL_RELEASE_PUBLIC_KEY_RAW_B64",
    "OTA_ABI_VERSION",
    "OTA_RESPONSE_HEADERS",
    "OTA_SIGNATURE_ALG",
    "SHA256_HEX_RE",
    "OtaBundleStore",
    "OtaError",
    "OtaHttpResponse",
    "canonical_manifest_bytes",
    "is_loopback_host",
    "run_node_precheck",
    "sign_ota_manifest",
    "verify_ota_manifest_signature",
]
