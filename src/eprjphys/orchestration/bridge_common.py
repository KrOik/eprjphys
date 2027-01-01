"""Shared constants, validation errors, origin checks, and bridge helpers."""

from __future__ import annotations

import contextlib
import gzip
import importlib.util
import json
import math
import os
import tempfile
import threading
import time
from collections.abc import Mapping
from functools import lru_cache
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from eprjphys import __version__
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.payload import (
    PREC_MIL,
    PREC_MM,
    dumps_canonical,
    quantize_float,
    sanitize_error_text,
)
from eprjphys.core.performance_mode import (
    PERFORMANCE_MODE_RATIO,
    PerformanceBudget,
    assess_large_project,
    compute_performance_budget,
)
from eprjphys.core.progressive import current_progressive_tracker
from eprjphys.core.units import MIL_TO_MM
from eprjphys.core.vault_crypto import EphemeralSecretBox
from eprjphys.naming import PCB_MCP_PATH
from eprjphys.patching.models import PatchKind
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.worker_runner import current_cancel, current_deadline

PROTECTED_METADATA_DIRS: frozenset[str] = frozenset({".git", ".eprjphys"})

DEFAULT_HOST: str = "127.0.0.1"


DEFAULT_PORT: int = 49620


MAX_BODY_BYTES: int = 256 * 1024 * 1024  # 256 MiB


ALLOWED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".epro2",
        ".eprj3",
        ".epcb2",
        ".epru",
        ".kicad_pcb",
        ".xml",
        ".cvg",
        ".tgz",
        ".tar.gz",
        ".zip",
    }
)

KICAD_SIDECAR_EXTENSIONS: frozenset[str] = frozenset({".kicad_pro", ".kicad_sch"})

MAX_SIDECAR_COUNT: int = 64

MAX_SIDECAR_TOTAL_BYTES: int = 64 * 1024 * 1024  # 64 MiB


MM_TO_MIL: float = 1.0 / MIL_TO_MM  # 39.37007874015748


DEFAULT_ZOOM_HALF_SPAN_MIL: float = 120.0


MAX_HEATMAP_DIM: int = 128


MAX_RECENT_TIMINGS: int = 64


OTA_ROOT_ENV: str = "EPRJPHYS_OTA_ROOT"


WORKSPACES_DIR_ENV: str = "EPRJPHYS_WORKSPACES_DIR"


ALLOWED_REPO_ROOTS_ENV: str = "EPRJPHYS_ALLOWED_REPO_ROOTS"


ALLOWED_ORIGINS_ENV: str = "EPRJPHYS_ALLOWED_ORIGINS"


BRIDGE_TOKEN_HEADER: str = "X-EprjPhys-Bridge-Token"


# Browser origins that may call the bridge. Requests without an ``Origin`` header (CLI, MCP
# proxy, curl, same-origin) are always allowed; any other web page is refused so a site the
# user happens to visit cannot drive the engine or write files through it.
_ALLOWED_ORIGIN_HOST_SUFFIXES: tuple[str, ...] = ("lceda.cn", "easyeda.com", "jlceda.cn")


_LOOPBACK_ORIGIN_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})


_FORBIDDEN_NON_HTTP_SCHEMES: frozenset[str] = frozenset(
    {"blob", "data", "javascript", "about", "ws", "wss", "ftp", "mailto", "tel"}
)


_NULL_ORIGIN_FORBIDDEN_ROUTES: frozenset[str] = frozenset(
    {
        "/control/stop",
        "/control/drain",
        "/control/upgrade",
        "/api/v1/ota/apply",
        "/api/v1/ota/rollback",
        "/api/v1/ota/status",
        "/api/v1/telemetry/summary",
    }
)


def _extra_allowed_origins() -> frozenset[str]:
    raw = os.environ.get(ALLOWED_ORIGINS_ENV, "")
    return frozenset(item.strip().rstrip("/").lower() for item in raw.split(",") if item.strip())


def is_opaque_null_origin(origin: str | None) -> bool:
    """Return True if ``origin`` is the serialized opaque browser origin ``'null'``."""
    return isinstance(origin, str) and origin.strip().rstrip("/").lower() == "null"


def is_null_origin_explicitly_allowed() -> bool:
    """Return True only when ``null`` was explicitly opted in via ``EPRJPHYS_ALLOWED_ORIGINS``."""
    return "null" in _extra_allowed_origins()


def has_non_simple_bridge_headers(headers: Mapping[str, Any]) -> bool:
    """Return True if headers carry non-CORS-safelisted proof (JSON Content-Type or X-EprjPhys-*).

    Sandboxed ``<iframe sandbox="allow-scripts">`` pages on arbitrary websites send
    ``Origin: null``. Requiring non-safelisted headers on state-mutating ``Origin: null``
    requests ensures browsers cannot send preflight-free simple CSRF requests (such as
    HTML ``<form>``, ``navigator.sendBeacon``, or ``fetch(..., {mode: 'no-cors'})``).
    """
    raw_ctype = headers.get("Content-Type")
    if isinstance(raw_ctype, str):
        media_type = raw_ctype.split(";", 1)[0].strip().lower()
        if media_type == "application/json" or media_type.endswith("+json"):
            return True
    for key in headers:
        key_lower = str(key).strip().lower()
        if key_lower.startswith("x-eprjphys-"):
            val = headers.get(key)
            if isinstance(val, str) and val.strip():
                return True
    return False


def preflight_requests_header(headers: Mapping[str, Any], header_name: str) -> bool:
    """Return True if CORS preflight ``Access-Control-Request-Headers`` lists ``header_name``."""
    target = header_name.strip().lower()
    if not target:
        return False
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        raw_values = get_all("Access-Control-Request-Headers") or []
    else:
        raw_val = headers.get("Access-Control-Request-Headers")
        raw_values = [raw_val] if isinstance(raw_val, str) else []
    for raw in raw_values:
        if not isinstance(raw, str):
            continue
        for token in raw.split(","):
            if token.strip().lower() == target:
                return True
    return False


def is_origin_allowed(origin: str | None, *, allow_null: bool = True) -> bool:
    """Return True if a request carrying ``Origin: <origin>`` may use the bridge.

    Sandboxed / file-backed JLC EDA host iframes send ``Origin: null``; pass
    ``allow_null=False`` on privileged/admin routes where opaque sandboxed origins
    must be rejected unless explicitly whitelisted in ``EPRJPHYS_ALLOWED_ORIGINS``.
    """
    if origin is None:
        return True
    value = origin.strip()
    if not value:
        return True
    lowered = value.rstrip("/").lower()
    extra = _extra_allowed_origins()
    if lowered == "null":
        return bool(allow_null) or ("null" in extra)
    if lowered in extra:
        return True
    try:
        parsed = urlparse(lowered)
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        # Non-web desktop-app custom protocols cannot be forged by an ordinary web page,
        # whereas browser pseudo-schemes (blob:, data:, javascript:, about:) must be refused.
        return bool(parsed.scheme) and parsed.scheme not in _FORBIDDEN_NON_HTTP_SCHEMES
    if (
        not parsed.hostname or parsed.username is not None or parsed.password is not None
        or parsed.path or parsed.params or parsed.query or parsed.fragment
    ):
        return False
    host = parsed.hostname
    if host in _LOOPBACK_ORIGIN_HOSTS:
        return True
    if parsed.scheme != "https":
        return False
    return any(host == sfx or host.endswith("." + sfx) for sfx in _ALLOWED_ORIGIN_HOST_SUFFIXES)


_CORS_ALLOW_HEADERS: str = (
    "Content-Type, X-Filename, X-Force-Refresh, X-EprjPhys-Client-Id, X-EprjPhys-Build-Stamp, "
    "X-EprjPhys-Document-Uuid, X-EprjPhys-Expose-Raw, X-EprjPhys-Envelope, "
    "X-EprjPhys-Target-Client-Id, X-EprjPhys-Target-Document-Uuid, X-Request-Id, "
    "X-EprjPhys-Vault-Key, X-EprjPhys-Host-Eda-Version, X-EprjPhys-Instance-Id, "
    "X-EprjPhys-Bridge-Token, sentry-trace, baggage"
)


_CORS_EXPOSE_HEADERS: str = (
    "X-EprjPhys-Elapsed-Ms, X-EprjPhys-Compute-Ms, X-EprjPhys-Cache-Age-S, X-EprjPhys-Computed-At"
)


MIN_DX_MM: float = 0.05


MAX_DX_MM: float = 5.0


MIN_TOP_N: int = 1


MAX_TOP_N: int = 200


MAX_VOLTAGE_V: float = 1000.0


MAX_CURRENT_A: float = 1000.0


MIN_AMBIENT_TEMP_C: float = -50.0


MAX_AMBIENT_TEMP_C: float = 200.0


CACHE_ITEM_CAP: int = 200


# Earlier audits and analysis payloads could place thermal vias outside the
# board outline or off same-net copper before board-edge and landing checks.
CACHE_SCHEMA_VERSION: str = f"{__version__}:bridge_v12"


DEFAULT_IMPEDANCE_ER: float = 4.2


DEFAULT_SE_TARGET_OHM: float = 50.0


DEFAULT_IMPEDANCE_TOL_PCT: float = 10.0


DEFAULT_MAX_SKEW_PS: float = 15.0


DEFAULT_IMPEDANCE_TOP_N: int = 20


_IMPEDANCE_PREC_OHM: int = 3


_IMPEDANCE_PREC_PS: int = 3


_NATIVE_VIA_PATCH_KINDS: frozenset[PatchKind] = frozenset(
    {
        PatchKind.ADD_CURRENT_VIA,
        PatchKind.ADD_THERMAL_VIA,
        PatchKind.ADD_STITCHING_VIA,
    }
)


_GATE_CHECK_ROUTES: frozenset[str] = frozenset(
    {
        "/api/v1/gate/padcheck",
        "/api/v1/gate/dfm",
        "/api/v1/gate/collision",
        "/api/v1/gate/assertions",
        "/api/v1/gate/electrical",
    }
)


_VCS_CI_ROUTES: frozenset[str] = frozenset(
    {
        "/api/v1/vcs/init",
        "/api/v1/vcs/status",
        "/api/v1/vcs/log",
        "/api/v1/vcs/commit",
        "/api/v1/vcs/branches",
        "/api/v1/vcs/tags",
        "/api/v1/vcs/checkout",
        "/api/v1/vcs/revision",
        "/api/v1/vcs/locks",
        "/api/v1/vcs/diff",
        "/api/v1/vcs/visual-diff",
        "/api/v1/vcs/ledger",
        "/api/v1/vcs/reviews",
        "/api/v1/ci/run",
        "/api/v1/ci/templates",
        "/api/v1/ci/manifest/read",
        "/api/v1/ci/manifest/save",
    }
)


class BoardTokenNotFoundError(KeyError):
    """Raised when an unknown or LRU-evicted board_token is requested."""


class LargeProjectConfirmRequiredError(Exception):
    """Raised when a large-project solve requires explicit user confirmation."""

    def __init__(
        self,
        large_project: dict[str, Any],
        host_perf_profile: dict[str, Any],
    ) -> None:
        super().__init__("Large project requires explicit performance-mode confirmation.")
        self.large_project = large_project
        self.host_perf_profile = host_perf_profile


def _project_readonly(path: str, data: Mapping[str, Any]) -> bool:
    if path == "/api/v1/ci/run":
        return not (data.get("out_dir") or data.get("write_visual_diff"))
    if path == "/api/v1/vcs/visual-diff":
        return not data.get("out_path")
    if path in {"/api/v1/vcs/branches", "/api/v1/vcs/tags", "/api/v1/vcs/locks"}:
        return data.get("action", "list") == "list"
    if path == "/api/v1/vcs/ledger":
        return data.get("action", "ledger") in ("ledger", "experiments")
    if path == "/api/v1/vcs/reviews":
        return data.get("action", "get") == "get"
    return path in {
        "/api/v1/vcs/status", "/api/v1/vcs/log", "/api/v1/vcs/diff", "/api/v1/ci/manifest/read"
    }


def _parse_performance_mode_params(data: Mapping[str, Any]) -> tuple[bool, float]:
    perf_enabled = bool(data.get("performance_mode", False))
    raw_ratio = data.get("resource_budget_ratio", PERFORMANCE_MODE_RATIO)
    try:
        ratio = float(raw_ratio)
        if not math.isfinite(ratio):
            ratio = PERFORMANCE_MODE_RATIO
    except (TypeError, ValueError):
        ratio = PERFORMANCE_MODE_RATIO
    ratio = min(PERFORMANCE_MODE_RATIO, max(0.5, ratio))
    return perf_enabled, ratio


def _resolve_performance_mode(
    data: Mapping[str, Any],
    board: BoardGeometry | None = None,
    *,
    dx_mm: float = 0.5,
) -> tuple[bool, float]:
    perf_enabled, perf_ratio = _parse_performance_mode_params(data)
    if (
        bool(data.get("require_large_project_confirm", False))
        and not perf_enabled
        and board is not None
    ):
        bbox_list = _board_bbox_list(board)
        assessment = assess_large_project(board, bbox_mm=bbox_list, dx_mm=dx_mm)
        if assessment.is_large:
            profile = compute_performance_budget(
                PERFORMANCE_MODE_RATIO, enabled=True
            ).to_public_dict()
            raise LargeProjectConfirmRequiredError(assessment.to_dict(), profile)
    return perf_enabled, perf_ratio


def _stamp_performance_metadata(
    payload: dict[str, Any],
    perf_budget: PerformanceBudget | None,
) -> None:
    if perf_budget is None or not perf_budget.enabled:
        return
    budget_dict = perf_budget.to_public_dict()
    payload["performance_mode"] = True
    payload["performance_budget"] = budget_dict
    summary = payload.get("summary")
    if isinstance(summary, dict):
        payload["summary"] = {**summary, "performance_mode": True}


class BridgeValidationError(ValueError):
    """Client input validation error with optional friendly Chinese metadata."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "INVALID_PARAM",
        user_title: str | None = None,
        user_message: str | None = None,
        hints: list[str] | None = None,
        recoverable: bool = True,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.user_title = user_title
        self.user_message = user_message
        self.hints = hints
        self.recoverable = recoverable


class SolveSemaphore(threading.Semaphore):
    """Abort a blocked solve immediately on cancellation or deadline expiry."""

    def acquire(self, blocking=True, timeout=None):
        if not blocking or timeout is not None:
            return super().acquire(blocking, timeout)
        check_solver_cancelled()
        cancel_ev = current_cancel.get()
        tracker = current_progressive_tracker()
        local_ev = tracker.cancel_event if tracker is not None else None
        deadline = current_deadline.get()
        while True:
            wait_s = 0.05
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.0:
                    check_solver_cancelled()
                wait_s = min(wait_s, max(0.005, rem))
            if (cancel_ev is not None and cancel_ev.is_set()) or (
                local_ev is not None and local_ev.is_set()
            ):
                check_solver_cancelled()
            if super().acquire(timeout=wait_s):
                break
        try:
            check_solver_cancelled()
        except BaseException:
            self.release()
            raise
        return True

    __enter__ = acquire


class _KeyLock:
    """Weak-referenceable lock wrapper for per-cache-key single-flight deduplication."""

    __slots__ = ("lock", "__weakref__")

    def __init__(self) -> None:
        self.lock = threading.Lock()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        return self.lock.acquire(blocking, timeout)

    def release(self) -> None:
        self.lock.release()

    def locked(self) -> bool:
        return self.lock.locked()

    def __enter__(self) -> bool:
        check_solver_cancelled()
        cancel_ev = current_cancel.get()
        tracker = current_progressive_tracker()
        local_ev = tracker.cancel_event if tracker is not None else None
        deadline = current_deadline.get()
        while True:
            wait_s = 0.05
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0.0:
                    check_solver_cancelled()
                wait_s = min(wait_s, max(0.005, rem))
            if (cancel_ev is not None and cancel_ev.is_set()) or (
                local_ev is not None and local_ev.is_set()
            ):
                check_solver_cancelled()
            if self.lock.acquire(timeout=wait_s):
                break
        try:
            check_solver_cancelled()
        except BaseException:
            self.lock.release()
            raise
        return True

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.lock.release()


_BOARD_BOX = EphemeralSecretBox()


VAULT_ACCESS_HINT = (
    "Vault access denied. Use the same X-EprjPhys-Vault-Key as the original request "
    "(omit it for the local vault), or inspect the board again in the current vault."
)


class VaultAccessDeniedError(PermissionError):
    def __init__(self) -> None:
        super().__init__(VAULT_ACCESS_HINT)


def _q0(val: float, decimals: int) -> float:
    q = quantize_float(val, decimals)
    return 0.0 if q is None else q


def _round_pt(pt: tuple[float, float]) -> list[float]:
    return [_q0(pt[0], 5), _q0(pt[1], 5)]


def _fast_dumps_canonical(payload: Any) -> str:
    """Fast C-path equivalent to `dumps_canonical` with exact fallback on non-standard values."""
    try:
        raw = json.dumps(
            payload,
            separators=(",", ":"),
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
        if "-0.0" not in raw:
            return raw
    except (TypeError, ValueError):
        pass
    return dumps_canonical(payload)


_GZIP_MIN_BYTES: int = 1024
_GZIP_COMPRESS_LEVEL: int = 6


def _gzip_compress(data: bytes) -> bytes:
    """Compress UTF-8 response bytes deterministically with stdlib gzip."""
    return gzip.compress(data, compresslevel=_GZIP_COMPRESS_LEVEL, mtime=0)


def _accepts_gzip(headers: Any) -> bool:
    """Return True if the request's Accept-Encoding header(s) allow gzip."""
    if headers is None:
        return False
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        raw_values = get_all("Accept-Encoding") or []
    else:
        single = headers.get("Accept-Encoding")
        raw_values = [single] if single else []
    if not raw_values:
        return False

    gzip_q: float | None = None
    wildcard_q: float | None = None
    for header_val in raw_values:
        if not isinstance(header_val, str):
            continue
        for item in header_val.split(","):
            parts = item.split(";")
            coding = parts[0].strip().lower()
            if not coding:
                continue
            q = 1.0
            for param in parts[1:]:
                key, sep, val = param.partition("=")
                if sep and key.strip().lower() == "q":
                    try:
                        parsed = float(val.strip())
                        q = parsed if (math.isfinite(parsed) and parsed >= 0.0) else 0.0
                    except ValueError:
                        q = 0.0
                    break
            if coding in ("gzip", "x-gzip"):
                gzip_q = q if gzip_q is None else max(gzip_q, q)
            elif coding == "*":
                wildcard_q = q if wildcard_q is None else max(wildcard_q, q)

    if gzip_q is not None:
        return gzip_q > 0.0
    if wildcard_q is not None:
        return wildcard_q > 0.0
    return False


def _ttl_seconds(name: str) -> float:
    try:
        hours = float(os.getenv(name, "168"))
        if 0 <= hours < float("inf"):
            return hours * 3600
    except ValueError:
        pass
    return 168 * 3600


# Standalone bridge builds may precede the core/cache modules. Keep the same
# 32-byte key and EPV1 wire format so merging them does not invalidate prior work.
try:
    from eprjphys.core.vault_crypto import load_or_create_local_vault_key
except ImportError:

    def load_or_create_local_vault_key(path: Path | str | None = None) -> bytes:
        selected = path or os.getenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", "").strip()
        if selected:
            target = Path(selected).expanduser()
        else:
            base = Path.home() / ".config"
            if os.name == "nt":
                base = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
            target = base / "eprjphys" / "local_vault.key"
        if not target.exists():
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(os.urandom(32))
                    stream.flush()
                    os.fsync(stream.fileno())
                # Atomic publication without overwriting a concurrent creator.
                with contextlib.suppress(FileExistsError):
                    os.link(tmp, target)
            finally:
                Path(tmp).unlink(missing_ok=True)
        if target.is_symlink() or not target.is_file():
            raise ValueError("Invalid local vault key path.")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(target, flags), "rb") as stream:
            key = stream.read(33)
            if len(key) != 32:
                raise ValueError("Invalid local vault key length.")
            if os.name == "posix":
                os.fchmod(stream.fileno(), 0o600)
        return key


def _default_disk_cache_dir() -> Path:
    candidate = Path.home() / ".cache" / "eprjphys" / "bridge_cache"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate
    except OSError:
        return Path(tempfile.gettempdir()) / "eprjphys_bridge_cache"


def _mm_to_mil(val_mm: float) -> float:
    return _q0(float(val_mm) * MM_TO_MIL, PREC_MIL)


def _zoom_box_mil(
    x_mm: float,
    y_mm: float,
    half_span_mil: float = DEFAULT_ZOOM_HALF_SPAN_MIL,
) -> list[float]:
    """Return `[left, right, top, bottom]` in mils around `(x_mm, y_mm)`."""
    xm = float(x_mm) * MM_TO_MIL
    ym = float(y_mm) * MM_TO_MIL
    return [
        _q0(xm - half_span_mil, PREC_MIL),
        _q0(xm + half_span_mil, PREC_MIL),
        _q0(ym + half_span_mil, PREC_MIL),
        _q0(ym - half_span_mil, PREC_MIL),
    ]


def _parse_finite_float(
    raw: Any,
    name: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    exclusive_min: bool = False,
) -> float:
    if isinstance(raw, bool) or raw is None:
        raise BridgeValidationError(f"Parameter '{name}' must be a finite number.")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise BridgeValidationError(f"Parameter '{name}' must be a valid number.") from exc
    if not math.isfinite(val):
        raise BridgeValidationError(f"Parameter '{name}' must be finite (not NaN/Infinity).")
    if min_val is not None:
        if exclusive_min and val <= min_val:
            raise BridgeValidationError(f"Parameter '{name}' must be > {min_val}.")
        if not exclusive_min and val < min_val:
            raise BridgeValidationError(f"Parameter '{name}' must be >= {min_val}.")
    if max_val is not None and val > max_val:
        raise BridgeValidationError(f"Parameter '{name}' must be <= {max_val}.")
    return val


def _parse_bounded_int(raw: Any, name: str, *, min_val: int, max_val: int) -> int:
    if isinstance(raw, bool) or raw is None:
        raise BridgeValidationError(f"Parameter '{name}' must be an integer.")
    if isinstance(raw, float) and (not math.isfinite(raw) or not raw.is_integer()):
        raise BridgeValidationError(f"Parameter '{name}' must be an integer.")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise BridgeValidationError(f"Parameter '{name}' must be an integer.") from exc
    if val < min_val or val > max_val:
        raise BridgeValidationError(f"Parameter '{name}' must be between {min_val} and {max_val}.")
    return val


def extract_upload_suffix(basename: str) -> tuple[str, str]:
    """Return `(stem, lower_suffix)` preserving compound `.tar.gz` extensions."""
    low = basename.lower()
    if low.endswith(".tar.gz"):
        return basename[:-7], ".tar.gz"
    p = Path(basename)
    return p.stem, p.suffix.lower()


def _sanitize_upload_filename(raw_name: Any) -> str:
    """Strip path components and enforce allowed PCB / manufacturing file extensions."""
    if raw_name is not None and not isinstance(raw_name, str):
        raise BridgeValidationError(
            "Uploaded filename must be a string.",
            error_code="INVALID_FILE",
        )
    candidate = (raw_name or "").strip().replace("\\", "/")
    basename = Path(candidate).name if candidate else "board.epro2"
    if basename in {"", ".", ".."}:
        raise BridgeValidationError("Uploaded filename is invalid.", error_code="INVALID_FILE")
    raw_stem, suffix = extract_upload_suffix(basename)
    if suffix not in ALLOWED_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise BridgeValidationError(
            f"Unsupported file extension '{suffix or '<none>'}'; expected {allowed}.",
            error_code="INVALID_FILE",
        )
    # Allow only safe ASCII/word/dot/dash/space characters inside temp directory.
    safe_stem = "".join(ch if (ch.isalnum() or ch in "._- ") else "_" for ch in raw_stem)
    safe_stem = safe_stem.strip(" .") or "board"
    return f"{safe_stem}{suffix}"


def sanitize_kicad_sidecar_filename(raw_name: Any) -> str:
    """Validate and sanitize an uploaded KiCad sidecar filename (`.kicad_pro` or `.kicad_sch`)."""
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise BridgeValidationError(
            "Sidecar filename must be a non-empty string.",
            error_code="INVALID_FILE",
        )
    candidate = raw_name.strip()
    if (
        "\x00" in candidate
        or "/" in candidate
        or "\\" in candidate
        or ":" in candidate
        or ".." in candidate
    ):
        raise BridgeValidationError(
            f"Unsafe sidecar filename rejected: {raw_name!r}.",
            error_code="INVALID_FILE",
        )
    if candidate in {".", ".."}:
        raise BridgeValidationError(
            f"Unsafe sidecar filename rejected: {raw_name!r}.",
            error_code="INVALID_FILE",
        )
    suffix = Path(candidate).suffix.lower()
    if suffix not in KICAD_SIDECAR_EXTENSIONS:
        allowed = ", ".join(sorted(KICAD_SIDECAR_EXTENSIONS))
        raise BridgeValidationError(
            f"Unsupported sidecar extension '{suffix or '<none>'}'; expected {allowed}.",
            error_code="INVALID_FILE",
        )
    safe_stem = "".join(
        ch if (ch.isalnum() or ch in "._- ") else "_" for ch in Path(candidate).stem
    )
    safe_stem = safe_stem.strip(" .")
    if not safe_stem:
        raise BridgeValidationError(
            f"Invalid sidecar filename stem: {raw_name!r}.",
            error_code="INVALID_FILE",
        )
    return f"{safe_stem}{suffix}"


def _solver_stack_status() -> dict[str, bool]:
    return _cached_solver_stack().copy()


@lru_cache(maxsize=1)
def _cached_solver_stack():
    pkgs = ("numpy", "scipy", "shapely", "yaml", "pyamg", "skfem", "scikit_fem")
    found = {name: importlib.util.find_spec(name) is not None for name in pkgs}
    return {
        "numpy": found["numpy"],
        "scipy": found["scipy"],
        "shapely": found["shapely"],
        "pyyaml": found["yaml"],
        "pyamg": found["pyamg"],
        "scikit_fem": found["skfem"] or found["scikit_fem"],
    }


def _board_bbox_list(board: BoardGeometry) -> list[float]:
    bbox = board.bounding_box_mm()
    if bbox is None:
        return [0.0, 0.0, 0.0, 0.0]
    return [_q0(v, PREC_MM) for v in bbox]


def _lease_error_http_status(code: str) -> int:
    if code == "BRIDGE_OFFLINE":
        return int(HTTPStatus.SERVICE_UNAVAILABLE)
    if code == "TARGET_CLIENT_NOT_FOUND":
        return int(HTTPStatus.NOT_FOUND)
    return int(HTTPStatus.CONFLICT)


def _worker_error_http_status(code: str) -> int:
    if code == "CANCELLED":
        return int(HTTPStatus.CONFLICT)
    if code == "SOLVER_WORKER_TIMEOUT":
        return int(HTTPStatus.GATEWAY_TIMEOUT)
    if code == "SOLVER_WORKER_BUSY":
        return int(HTTPStatus.SERVICE_UNAVAILABLE)
    if code in {"INVALID_WORKER_TIMEOUT", "SOLVER_WORKER_INVALID_INPUT"}:
        return int(HTTPStatus.BAD_REQUEST)
    if code in {"SOLVER_INPUT_SIZE_LIMIT", "SOLVER_RESULT_SIZE_LIMIT"}:
        return int(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
    return int(HTTPStatus.INTERNAL_SERVER_ERROR)


def _coordinator_error_http_status(code: str) -> int:
    if code in {"RATE_LIMITED", "QUEUE_FULL"}:
        return int(HTTPStatus.TOO_MANY_REQUESTS)
    return int(HTTPStatus.SERVICE_UNAVAILABLE)


def _parse_point_2d_mm(raw: Any, name: str, *, scale: float = 1.0) -> tuple[float, float]:
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        x = _parse_finite_float(raw[0], f"{name}[0]") * scale
        y = _parse_finite_float(raw[1], f"{name}[1]") * scale
        return (x, y)
    if isinstance(raw, Mapping):
        rx = raw.get("x_mm") if scale == 1.0 else raw.get("x_mil")
        ry = raw.get("y_mm") if scale == 1.0 else raw.get("y_mil")
        if rx is None:
            rx = raw.get("x")
        if ry is None:
            ry = raw.get("y")
        x = _parse_finite_float(rx, f"{name}.x") * scale
        y = _parse_finite_float(ry, f"{name}.y") * scale
        return (x, y)
    raise BridgeValidationError(f"Parameter '{name}' must be a [x, y] coordinate pair.")


def _augment_peer_dict(peer_dict: dict[str, Any]) -> dict[str, Any]:
    out = dict(peer_dict)
    out.setdefault("client_version", peer_dict.get("bridge_version"))
    return out


_MCP_PATHS = frozenset(("/mcp", "/mcp/dynamic", "/mcp/static", PCB_MCP_PATH))


_GND_LAZY_FRAME_STRIP_KEYS = frozenset(
    {"layers", "via_a", "v_mv", "jx_re", "jx_im", "jy_re", "jy_im"}
)


_GND_FRAME_CACHE_MAX_SCANS = 6


def _vcs_require_str(data: Mapping[str, Any], field_name: str) -> str:
    raw = data.get(field_name)
    if not isinstance(raw, str) or not raw.strip():
        raise BridgeValidationError(f"Missing or invalid required string field '{field_name}'.")
    return raw.strip()


def _vcs_opt_str(
    data: Mapping[str, Any],
    field_name: str,
    default: str | None = None,
) -> str | None:
    raw = data.get(field_name)
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise BridgeValidationError(f"Parameter '{field_name}' must be a string.")
    cleaned = raw.strip()
    return cleaned if cleaned else default


def _vcs_opt_dict(data: Mapping[str, Any], field_name: str) -> dict[str, Any] | None:
    raw = data.get(field_name)
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise BridgeValidationError(f"Parameter '{field_name}' must be a JSON object.")
    return dict(raw)


def _vcs_opt_str_list(data: Mapping[str, Any], field_name: str) -> list[str] | None:
    raw = data.get(field_name)
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise BridgeValidationError(f"Parameter '{field_name}' must be a list of strings.")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise BridgeValidationError(f"Each item in '{field_name}' must be a string.")
        cleaned = item.strip()
        if cleaned:
            out.append(cleaned)
    return out


def _vcs_resolve_path(
    raw_path: str,
    repo_root: Path | None = None,
    *,
    field_name: str = "path",
    require_root: bool = False,
    reject_protected_metadata: bool = False,
) -> Path:
    cleaned = raw_path.strip()
    if not cleaned:
        raise BridgeValidationError(f"Parameter '{field_name}' must be a non-empty string.")
    if "\x00" in cleaned:
        raise BridgeValidationError(f"Invalid null byte in '{field_name}'.")

    candidate = Path(cleaned)
    safe_raw = sanitize_error_text(cleaned)
    if ".." in candidate.parts or ".." in Path(cleaned.replace("\\", "/")).parts:
        raise BridgeValidationError(
            f"Path traversal ('..') is forbidden in '{field_name}': {safe_raw!r}"
        )

    base: Path | None = None
    if repo_root is not None:
        base = Path(repo_root).resolve()
        raw_target = candidate if candidate.is_absolute() else (base / candidate)
        resolved = raw_target.resolve()
        if not resolved.is_relative_to(base):
            raise BridgeValidationError(
                f"Parameter '{field_name}' must stay inside 'repo_root'."
            )
    else:
        if require_root:
            raise BridgeValidationError(
                f"Parameter '{field_name}' requires 'repo_root'."
            )
        if not candidate.is_absolute():
            raise BridgeValidationError(
                f"Relative '{field_name}' requires 'repo_root'."
            )
        resolved = candidate.resolve()

    if reject_protected_metadata:
        parts_to_check = resolved.relative_to(base).parts if base is not None else resolved.parts
        if any(part.casefold() in PROTECTED_METADATA_DIRS for part in parts_to_check):
            raise BridgeValidationError(
                f"Access inside .git or .eprjphys directory is forbidden for '{field_name}'."
            )

    return resolved


def parse_pcb_index(data: Mapping[str, Any]) -> int | None:
    """Parse optional 1-based `pcb_index` from a bridge JSON request body."""
    raw = data.get("pcb_index")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise BridgeValidationError("Invalid 'pcb_index': expected a positive integer (>= 1).")
    return int(raw)


def _dc_port_radius(req: Mapping[str, Any]) -> float | None:
    value = req.get("port_radius_mm")
    if value is None:
        return None
    return _parse_finite_float(value, "port_radius_mm", min_val=0.02, max_val=5.0)
