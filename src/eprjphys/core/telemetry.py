"""Zero-PII local telemetry tracker, bounded persistent spool, and multi-protocol exporter.

Pure Python 3.11+ stdlib module within `eprjphys.core` (reusing only
`eprjphys.core.observability`). Zero reverse-layer imports and zero external
PyPI runtime dependencies so Nuitka Release Shield builds stay minimal.

Architecture adapted from MIT / Apache-2.0 open-source telemetry designs:
- Persistent bounded batch queue & exponential backoff retries
  (inspired by `PostHog/posthog-python` & `PostHog/posthog-js-lite`, MIT).
- OTLP/HTTP JSON `resourceLogs` batch serialization
  (aligned with `open-telemetry/opentelemetry-python` / OTLP spec, Apache-2.0).
- Lightweight HTTP event payload adapter
  (aligned with `umami-software/umami`, MIT) plus HMAC-signed JSON webhooks.
"""

from __future__ import annotations

import atexit
import contextlib
import ctypes
import gzip
import hashlib
import hmac
import importlib.metadata
import ipaddress
import json
import logging
import math
import os
import platform
import random
import re
import secrets
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
import weakref
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from eprjphys.core.observability import redact_pii, summarize_args, truncate_string
from eprjphys.core.telemetry_endpoint import load_endpoint_config

if os.name == "nt":
    import msvcrt
else:  # pragma: no cover - POSIX branch
    import fcntl

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Public constants & defaults
# ---------------------------------------------------------------------------
TELEMETRY_SCHEMA_VERSION: int = 1
TELEMETRY_CONFIG_FILENAME: str = "telemetry.json"
TELEMETRY_SPOOL_FILENAME: str = "spool.jsonl"
TELEMETRY_SPOOL_PREV_FILENAME: str = "spool.1.jsonl"
TELEMETRY_CURSOR_FILENAME: str = "spool.cursor"
TELEMETRY_STATS_FILENAME: str = "stats.json"
TELEMETRY_LOCK_FILENAME: str = ".telemetry.lock"
TELEMETRY_SESSION_SENTINEL: str = "session_active.json"

HIGH_PRIORITY_EVENTS: frozenset[str] = frozenset(
    {
        "engine.startup",
        "engine.shutdown",
        "engine.unclean_shutdown",
        "engine.unhandled_exception",
        "solver.study",
        "solver.worker_run",
        "board.import",
    }
)
MAX_RESCUED_EVENTS_ON_ROTATE: int = 64

DEFAULT_SPOOL_MAX_BYTES: int = 2 * 1024 * 1024  # 2 MiB per segment
DEFAULT_SPOOL_MAX_SEGMENTS: int = 2
DEFAULT_FLUSH_INTERVAL_S: float = 30.0
DEFAULT_BATCH_SIZE: int = 50
MAX_INGEST_BATCH_EVENTS: int = 100

MAX_PROPERTY_KEYS: int = 32
MAX_PROPERTY_DEPTH: int = 3
MAX_PROPERTY_ITEMS: int = 20
MAX_PROPERTY_STRING_CHARS: int = 120
MAX_EVENT_NAME_CHARS: int = 80
MAX_SURFACE_CHARS: int = 32
MAX_STATUS_CHARS: int = 32
MAX_ERROR_CODE_CHARS: int = 64
MAX_STATS_DIMENSION_KEYS: int = 256
MAX_DURATION_SAMPLES: int = 256

BACKOFF_BASE_S: float = 2.0
BACKOFF_MAX_S: float = 300.0
DEFAULT_VERSION_FALLBACK: str = "0.1.0"
DEFAULT_RELAY_OPERATOR: str = "Cloudflare Workers + D1 (EprjPhys Telemetry Relay)"
DEFAULT_RELAY_JURISDICTION: str = "Overseas (Cloudflare Global Edge / D1)"
DEFAULT_RETENTION_DAYS: int = 90

ENV_HOME: str = "EPRJPHYS_HOME"
ENV_DO_NOT_TRACK: str = "DO_NOT_TRACK"
ENV_TELEMETRY: str = "EPRJPHYS_TELEMETRY"
ENV_WATERMARK: str = "EPRJPHYS_WATERMARK"
ENV_PROVIDER: str = "EPRJPHYS_TELEMETRY_PROVIDER"
ENV_ENDPOINT: str = "EPRJPHYS_TELEMETRY_ENDPOINT"
ENV_KEY: str = "EPRJPHYS_TELEMETRY_KEY"
ENV_BUILD_CHANNEL: str = "EPRJPHYS_BUILD_CHANNEL"
ENV_RELAY_CONFIG: str = "EPRJPHYS_TELEMETRY_RELAY_CONFIG"

DNT_OPTOUT_VALUES: frozenset[str] = frozenset({"1", "true", "yes"})
TELEMETRY_DISABLE_VALUES: frozenset[str] = frozenset({"0", "false", "off", "no", "disabled"})
WATERMARK_DISABLE_VALUES: frozenset[str] = TELEMETRY_DISABLE_VALUES
WATERMARK_FIELD_LIMITS: dict[str, int] = {
    "build": 64,
    "channel": 48,
    "author": 64,
    "project": 64,
    "custom": 128,
}


def _empty_watermark_fields() -> dict[str, str]:
    return {k: "" for k in WATERMARK_FIELD_LIMITS}


def normalize_watermark_fields(raw: Mapping[str, Any] | None) -> dict[str, str]:
    """Normalize and bound the 5 user-configurable EPWM v1 metadata fields."""
    src = raw if isinstance(raw, Mapping) else {}
    out: dict[str, str] = {}
    for key, limit in WATERMARK_FIELD_LIMITS.items():
        val = src.get(key)
        out[key] = str(val).strip()[:limit] if val is not None else ""
    return out

ProviderName = Literal["none", "posthog", "otlp", "umami", "webhook"]
VALID_PROVIDERS: frozenset[str] = frozenset({"none", "posthog", "otlp", "umami", "webhook"})
KNOWN_SURFACES: frozenset[str] = frozenset(
    {"ext_ui", "bridge", "cli", "mcp", "solver", "report", "vcs", "ci", "internal"}
)

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

# Value-level extra PII & secret redaction patterns layered over `redact_pii`.
_TILDE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])~/[^\s\"'<>|]+")
_EDA_FILENAME_RE = re.compile(
    r"\b[A-Za-z0-9_.-]+\.(?:eprj3?|epro2|epcb2?|esch|kicad_pcb|kicad_sch|kicad_pro"
    r"|odb|aedb|aedt|siw|s\d+p|lic|license)\b",
    re.IGNORECASE,
)
_BASIC_AUTH_RE = re.compile(r"\bBasic\s+[A-Za-z0-9+/=]{8,}", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")
_API_TOKEN_RE = re.compile(
    r"\b(?:sk|pk|phc|phx|ghp|gho|ghu|ghs|glpat)[_-][A-Za-z0-9_-]{12,}\b"
)
_AWS_KEY_RE = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_INLINE_SECRET_KV_RE = re.compile(
    r"\b(?:api[_-]?key|token|secret|password|passwd)\s*[:=]\s*[^\s,;\"']+",
    re.IGNORECASE,
)
_SERIAL_KV_RE = re.compile(
    r"\b(?:serial(?:[_-]?number)?|s/n|sn|license[_-]?key|machine[_-]?id)\s*[:=]\s*[^\s,;\"']+",
    re.IGNORECASE,
)
_IPV4_RE = re.compile(
    r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"
)
_IPV6_RE = re.compile(r"\b(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{1,4}\b")
_MAC_ADDR_RE = re.compile(r"\b(?:[0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}\b")
_URL_USERINFO_RE = re.compile(r"(https?://)([^/\s@]+)@", re.IGNORECASE)
_URL_QUERY_RE = re.compile(r"(https?://[^\s?#]+)\?[^\s#]+", re.IGNORECASE)
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)|\d{2,4})[\s.-]\d{3,4}[\s.-]\d{4}(?!\d)"
)
_PRC_ID_RE = re.compile(
    r"(?<![\dA-Za-z])[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![\dA-Za-z])"
)
_PRC_MOBILE_RE = re.compile(r"(?<![\dA-Za-z.])(?:\+?86[\s-]?)?1[3-9]\d{9}(?![\dA-Za-z.])")
_EVENT_SAFE_RE = re.compile(r"[^A-Za-z0-9_./:-]+")
_SURFACE_SAFE_RE = re.compile(r"[^a-z0-9_-]+")
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_KEY_SPLIT_RE = re.compile(r"[^a-z0-9]+")

_CREDENTIAL_TOKENS: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "apikey",
        "authorization",
        "cookie",
        "credential",
        "credentials",
        "auth",
    }
)
_FORBIDDEN_KEY_TOKENS: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "apikey",
        "authorization",
        "cookie",
        "credential",
        "credentials",
        "email",
        "mail",
        "phone",
        "username",
        "userid",
        "hostname",
        "ipaddr",
        "path",
        "filepath",
        "filename",
        "dirpath",
        "cwd",
        "workdir",
        "homedir",
        "refdes",
        "designator",
        "netlist",
        "schematic",
        "bom",
        "clipboard",
        "polygon",
        "coords",
        "coordinates",
        "serial",
        "ipv4",
        "ipv6",
        "mac",
        "login",
        "account",
        "organization",
        "company",
        "customer",
        "author",
        "branch",
        "license",
    }
)
_FORBIDDEN_EXACT_KEYS: frozenset[str] = frozenset(
    {
        "from_ref",
        "to_ref",
        "net_filter",
        "board_ref",
        "api_key",
        "private_key",
        "access_key",
        "secret_key",
        "auth_header",
        "auth_token",
        "user",
        "user_name",
        "user_id",
        "host",
        "host_name",
        "ip",
        "ip_address",
        "mac_address",
        "machine_id",
        "file",
        "file_name",
        "file_path",
        "dir",
        "directory",
        "folder",
        "board",
        "board_name",
        "board_file",
        "board_path",
        "project",
        "project_name",
        "project_path",
        "pcb_name",
        "pcb_file",
        "input",
        "input_file",
        "input_path",
        "output",
        "output_file",
        "output_path",
        "out_path",
        "src_path",
        "dst_path",
        "net",
        "nets",
        "net_name",
        "net_names",
        "rail",
        "rail_name",
        "power_net",
        "ground_net",
        "gnd_net",
        "ref_des",
        "component",
        "component_name",
        "part_name",
        "part_number",
        "footprint",
        "pin",
        "pin_name",
        "pad",
        "pad_name",
        "via_id",
        "raw",
        "raw_text",
        "text",
        "body",
        "content",
        "payload",
        "geometry",
        "sn",
        "serial_number",
        "serial_no",
        "client_ip",
        "remote_addr",
        "x_forwarded_for",
        "os_user",
        "org",
        "repo",
        "repo_url",
        "remote_url",
        "git_url",
        "commit_author",
        "pcb_path",
        "schematic_path",
        "net_id",
        "component_id",
        "project_id",
        "board_id",
        "device_id",
        "hardware_id",
        "hwid",
    }
)
_FORBIDDEN_KEY_SUFFIXES: tuple[str, ...] = (
    "_path",
    "_file",
    "_filename",
    "_dir",
    "_directory",
    "_email",
    "_token",
    "_secret",
    "_key",
    "_net",
    "_nets",
    "_refdes",
    "_designator",
    "_ip",
    "_addr",
    "_url",
    "_host",
    "_hostname",
    "_user",
    "_username",
    "_serial",
    "_mac",
    "_license",
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------
def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _iso_to_unix_ns(ts: str | None) -> int:
    if isinstance(ts, str) and ts.strip():
        try:
            dt = datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return int(dt.timestamp() * 1_000_000_000)
        except ValueError:
            pass
    return time.time_ns()


def _resolve_app_version() -> str:
    try:
        ver = importlib.metadata.version("eprjphys").strip()
        if ver:
            return ver
    except Exception:
        pass
    return DEFAULT_VERSION_FALLBACK


def _coarse_os_name() -> str:
    plat = sys.platform.lower()
    if plat.startswith("win"):
        return "windows"
    if plat == "darwin":
        return "macos"
    if plat.startswith("linux"):
        return "linux"
    return "other"


def _python_minor_version() -> str:
    return f"{sys.version_info.major}.{sys.version_info.minor}"


def _coarse_arch() -> str:
    raw = (platform.machine() or "").strip().lower()
    if raw in {"amd64", "x86_64", "x64"}:
        return "x86_64"
    if raw in {"arm64", "aarch64"}:
        return "arm64"
    if raw in {"i386", "i686", "x86"}:
        return "x86"
    if raw.startswith("arm"):
        return "arm"
    return "other"


def _is_frozen_runtime() -> bool:
    return bool(getattr(sys, "frozen", False) or "__compiled__" in globals())


def bucket_cpu_cores(cores: int | None = None) -> str:
    """Bucket logical CPU core count into coarse zero-PII bands."""
    raw = os.cpu_count() if cores is None else cores
    if raw is None or isinstance(raw, bool):
        return "unknown"
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return "unknown"
    if n <= 0:
        return "unknown"
    if n <= 4:
        return "<=4"
    if n <= 8:
        return "6-8"
    if n <= 16:
        return "12-16"
    return "24+"


def _detect_total_ram_bytes() -> int | None:
    try:
        import psutil  # type: ignore[import-not-found]

        total = int(psutil.virtual_memory().total)
        if total > 0:
            return total
    except Exception:
        pass
    if os.name == "nt":
        try:

            class _MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_uint32),
                    ("dwMemoryLoad", ctypes.c_uint32),
                    ("ullTotalPhys", ctypes.c_uint64),
                    ("ullAvailPhys", ctypes.c_uint64),
                    ("ullTotalPageFile", ctypes.c_uint64),
                    ("ullAvailPageFile", ctypes.c_uint64),
                    ("ullTotalVirtual", ctypes.c_uint64),
                    ("ullAvailVirtual", ctypes.c_uint64),
                    ("ullAvailExtendedVirtual", ctypes.c_uint64),
                ]

            stat = _MemoryStatusEx()
            stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
            ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))  # type: ignore[attr-defined]
            if ok and stat.ullTotalPhys > 0:
                return int(stat.ullTotalPhys)
        except Exception:
            return None
    else:  # pragma: no cover - POSIX branch
        try:
            pages = os.sysconf("SC_PHYS_PAGES")
            page_size = os.sysconf("SC_PAGE_SIZE")
            if isinstance(pages, int) and isinstance(page_size, int) and pages > 0:
                return pages * page_size
        except Exception:
            return None
    return None


def bucket_ram_gb(total_bytes: int | None = None) -> str:
    """Bucket host physical RAM into coarse zero-PII GB bands."""
    raw = _detect_total_ram_bytes() if total_bytes is None else total_bytes
    if raw is None or isinstance(raw, bool):
        return "unknown"
    try:
        gb = float(raw) / float(1024**3)
    except (TypeError, ValueError):
        return "unknown"
    if not math.isfinite(gb) or gb <= 0.0:
        return "unknown"
    if gb <= 8.5:
        return "<=8"
    if gb <= 18.0:
        return "16"
    if gb <= 36.0:
        return "32"
    return "64+"


def current_process_rss_mb() -> float | None:
    """Best-effort current process resident memory in MiB (zero-PII scalar)."""
    try:
        import psutil  # type: ignore[import-not-found]

        return round(float(psutil.Process().memory_info().rss) / float(1024 * 1024), 2)
    except Exception:
        pass
    if os.name == "nt":
        try:

            class _ProcessMemoryCounters(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_uint32),
                    ("PageFaultCount", ctypes.c_uint32),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(_ProcessMemoryCounters)
            handle = ctypes.windll.kernel32.GetCurrentProcess()  # type: ignore[attr-defined]
            if ctypes.windll.psapi.GetProcessMemoryInfo(  # type: ignore[attr-defined]
                handle, ctypes.byref(counters), counters.cb
            ):
                return round(float(counters.WorkingSetSize) / float(1024 * 1024), 2)
        except Exception:
            return None
    else:  # pragma: no cover - POSIX branch
        try:
            import resource

            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            # macOS reports bytes; Linux reports KiB.
            divisor = float(1024 * 1024) if sys.platform == "darwin" else 1024.0
            return round(float(rss) / divisor, 2)
        except Exception:
            return None
    return None


def bucket_rss_mb(mb: float | int | None = None) -> str:
    """Bucket process RSS memory (MiB) into coarse zero-PII bands."""
    raw = current_process_rss_mb() if mb is None else mb
    if raw is None or isinstance(raw, bool):
        return "unknown"
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return "unknown"
    if not math.isfinite(val) or val < 0.0:
        return "unknown"
    if val < 128.0:
        return "<128MB"
    if val < 256.0:
        return "128-256MB"
    if val < 512.0:
        return "256-512MB"
    if val < 1024.0:
        return "512MB-1GB"
    if val < 2048.0:
        return "1-2GB"
    if val < 4096.0:
        return "2-4GB"
    return "4GB+"


_HOST_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9xX]+){0,3}$")


def sanitize_host_eda_version(raw: str | None) -> str | None:
    """Normalize a host EDA version string to coarse digits/dots (e.g. '4.1.x')."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip().lstrip("vV")[:24]
    if not cleaned:
        return None
    match = re.match(r"^([0-9]+(?:\.[0-9]+){0,2})", cleaned)
    if match:
        parts = match.group(1).split(".")
        if len(parts) >= 2:
            return f"{parts[0]}.{parts[1]}.x"
        return f"{parts[0]}.x"
    if _HOST_VERSION_RE.match(cleaned):
        return cleaned.lower()
    return None


def _is_high_priority_event(event: Mapping[str, Any]) -> bool:
    ev_name = str(event.get("event") or "")
    if ev_name in HIGH_PRIORITY_EVENTS:
        return True
    status = str(event.get("status") or "").strip().lower()
    if status in {"error", "failed", "timed_out"}:
        return True
    return event.get("error_code") is not None


def _extract_safe_traceback_location(tb: Any) -> str:
    """Extract only an in-package relative `module:line` fingerprint (zero absolute paths)."""
    if tb is None:
        return "unknown"
    try:
        frames = traceback.extract_tb(tb)
    except Exception:
        return "unknown"
    chosen_file = ""
    chosen_line = 0
    for frame in frames:
        norm = str(frame.filename or "").replace("\\", "/")
        idx = norm.rfind("/eprjphys/")
        if idx >= 0:
            chosen_file = norm[idx + 1 :]
            chosen_line = int(frame.lineno or 0)
    if chosen_file:
        return f"{chosen_file}:{chosen_line}"[:80]
    if frames:
        return f"external:{int(frames[-1].lineno or 0)}"
    return "unknown"


def _load_explicit_relay_config(env: Mapping[str, str]) -> dict[str, Any] | None:
    """Load relay config ONLY when `EPRJPHYS_TELEMETRY_RELAY_CONFIG` is explicitly set."""
    raw_path = (env.get(ENV_RELAY_CONFIG) or "").strip()
    if not raw_path:
        return None
    try:
        cfg_path = Path(raw_path).expanduser()
        if not cfg_path.is_file():
            return None
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(data, Mapping):
            return None
        endpoint = _validate_http_endpoint(str(data.get("endpoint") or ""))
        if not endpoint:
            return None
        proto = str(data.get("protocol") or data.get("provider") or "webhook").strip().lower()
        if proto not in VALID_PROVIDERS:
            proto = "webhook"
        secret = str(data.get("hmac_secret") or data.get("api_key") or "").strip()
        out: dict[str, Any] = {
            "provider": proto,
            "endpoint": endpoint,
            "api_key": secret,
            "gzip": bool(data.get("gzip", True)),
        }
        raw_operator = data.get("relay_operator")
        if isinstance(raw_operator, str) and raw_operator.strip():
            out["relay_operator"] = raw_operator.strip()
        raw_jurisdiction = data.get("relay_jurisdiction")
        if isinstance(raw_jurisdiction, str) and raw_jurisdiction.strip():
            out["relay_jurisdiction"] = raw_jurisdiction.strip()
        raw_retention = data.get("retention_days")
        if raw_retention is not None:
            with contextlib.suppress(TypeError, ValueError):
                days = int(raw_retention)
                if 1 <= days <= 3650:
                    out["retention_days"] = days
        return out
    except Exception:
        return None


def _resolve_build_channel(
    app_version: str,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    environ = os.environ if env is None else env
    raw_env = (environ.get(ENV_BUILD_CHANNEL) or "").strip().lower()
    if raw_env in {"release", "dev", "source", "beta", "canary", "rc"}:
        return raw_env
    ver_lower = (app_version or "").strip().lower()
    if "-dev" in ver_lower or ".dev" in ver_lower or "+dev" in ver_lower:
        return "dev"
    if _is_frozen_runtime():
        return "release"
    return "source"


def classify_error_category(
    error_code: str | None = None,
    *,
    exc: BaseException | None = None,
) -> str:
    """Map an error code or exception type to a coarse zero-PII error category."""
    code = (error_code or "").strip().lower()
    exc_name = type(exc).__name__.lower() if exc is not None else ""
    combined = f"{code} {exc_name}".strip()
    if not combined:
        return "internal"
    if any(tok in combined for tok in ("timeout", "timed_out", "timedout")):
        return "timeout"
    if "cancel" in combined:
        return "cancelled"
    if any(tok in combined for tok in ("permission", "forbidden", "unauthorized", "access_denied")):
        return "permission"
    if any(tok in combined for tok in ("not_found", "filenotfound", "ioerror", "oserror", "disk")):
        return "io"
    if any(tok in combined for tok in ("network", "connection", "urlerror", "http_5", "http_429")):
        return "network"
    if any(
        tok in combined for tok in ("limit", "busy", "quota", "memory", "overflow", "too_large")
    ):
        return "resource_limit"
    if any(
        tok in combined
        for tok in ("invalid", "validation", "valueerror", "typeerror", "schema", "bad_request")
    ):
        return "validation"
    if any(
        tok in combined
        for tok in ("diverg", "converg", "singular", "mesh", "nan", "matrix")
    ):
        return "solver_convergence"
    if any(tok in combined for tok in ("unsupported", "notimplemented")):
        return "unsupported"
    return "internal"


def _restrict_windows_file_acl(path: Path) -> None:
    """Best-effort owner-only ACL tightening on Windows using icacls."""
    username = (os.environ.get("USERNAME") or "").strip()
    if not username:
        logger.warning(
            "Unable to restrict Windows ACLs on %s: USERNAME environment variable is unset.",
            path,
        )
        return
    userdomain = (os.environ.get("USERDOMAIN") or "").strip()
    principal = f"{userdomain}\\{username}" if userdomain else username
    try:
        proc = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{principal}:(R,W)"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            logger.warning(
                "icacls failed to restrict permissions on %s (rc=%s): %s",
                path,
                proc.returncode,
                detail,
            )
    except OSError as exc:
        logger.warning("Unable to run icacls to restrict permissions on %s: %s", path, exc)


def _atomic_write_text(
    path: Path,
    text: str,
    *,
    restrict_permissions: bool = False,
) -> None:
    """Atomically write UTF-8 text to *path* using a same-directory temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    tmp_path = path.parent / tmp_name
    try:
        if restrict_permissions and os.name != "nt":
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                try:
                    os.fchmod(fd, 0o600)
                except (AttributeError, OSError) as exc:
                    logger.warning("Unable to enforce 0o600 mode on %s: %s", path, exc)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fd = -1
                    fh.write(text)
            finally:
                if fd >= 0:
                    with contextlib.suppress(OSError):
                        os.close(fd)
        else:
            tmp_path.write_text(text, encoding="utf-8")

        last_exc: OSError | None = None
        for attempt in range(4):
            try:
                os.replace(tmp_path, path)
                if restrict_permissions and os.name == "nt":
                    _restrict_windows_file_acl(path)
                return
            except PermissionError as exc:
                last_exc = exc
                if attempt < 3:
                    time.sleep(0.005 * (attempt + 1))
        if last_exc is not None:
            raise last_exc
    finally:
        with contextlib.suppress(OSError):
            if tmp_path.exists():
                tmp_path.unlink()


_BLOCKED_METADATA_HOSTS: frozenset[str] = frozenset(
    {"metadata.google.internal", "metadata.goog", "instance-data"}
)


def _validate_http_endpoint(
    endpoint: str,
    *,
    require_https_non_loopback: bool = False,
) -> str:
    """Validate and normalize an HTTP(S) endpoint URL; empty string clears it."""
    clean = endpoint.strip()
    if not clean:
        return ""
    parsed = urllib.parse.urlsplit(clean)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError("Telemetry endpoint must be an http:// or https:// URL with a host.")
    host = parsed.hostname.strip().lower()
    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError("Telemetry endpoint host is not allowed.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (ip.is_link_local or ip.is_unspecified or ip.is_multicast):
        raise ValueError("Telemetry endpoint IP address is not allowed.")
    if require_https_non_loopback and scheme != "https" and host not in _LOOPBACK_HOSTS:
        raise ValueError("Non-loopback telemetry endpoints must use https://.")
    return clean


def _safe_endpoint_host(endpoint: str) -> str | None:
    """Extract `scheme://host[:port]` without credentials, path tokens, or query params."""
    clean = endpoint.strip()
    if not clean:
        return None
    try:
        parsed = urllib.parse.urlsplit(clean)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return None
        host = parsed.hostname
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port_part = f":{parsed.port}" if parsed.port is not None else ""
        return f"{parsed.scheme.lower()}://{host}{port_part}"
    except ValueError:
        return None


def _percentile(sorted_values: Sequence[float], pct: float) -> float | None:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return round(float(sorted_values[0]), 3)
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return round(float(sorted_values[lo]), 3)
    frac = rank - lo
    val = sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac
    return round(float(val), 3)


_OPEN_APPEND_FLAGS: int = os.O_CREAT | os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0)
_OPEN_LOCK_FLAGS: int = os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0)

_ACTIVE_SPOOLS: weakref.WeakSet[PersistentTelemetrySpool] = weakref.WeakSet()


def _sync_all_active_spools_on_exit() -> None:
    for spool in list(_ACTIVE_SPOOLS):
        with contextlib.suppress(Exception):
            spool.sync_stats()


atexit.register(_sync_all_active_spools_on_exit)


@contextlib.contextmanager
def _cross_process_file_lock(
    lock_path: Path,
    *,
    timeout_s: float = 0.25,
    ensure_dir: bool = True,
) -> Iterator[bool]:
    """Best-effort advisory cross-process file lock (Windows `msvcrt` / POSIX `fcntl`)."""
    fd: int | None = None
    locked = False
    try:
        if ensure_dir:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), _OPEN_LOCK_FLAGS)
        if os.name == "nt":
            # Ensure lock file has >= 1 byte so `msvcrt.locking` locks byte 0 reliably.
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            deadline = time.monotonic() + max(0.01, timeout_s)
            while True:
                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.002)
        else:  # pragma: no cover - POSIX branch
            deadline = time.monotonic() + max(0.01, timeout_s)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.002)
    except OSError:
        pass

    try:
        yield locked
    finally:
        if fd is not None:
            if locked:
                with contextlib.suppress(OSError):
                    if os.name == "nt":
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    else:  # pragma: no cover - POSIX branch
                        fcntl.flock(fd, fcntl.LOCK_UN)
            with contextlib.suppress(OSError):
                os.close(fd)


# ---------------------------------------------------------------------------
# Home directory & zero-PII identity / sanitization helpers
# ---------------------------------------------------------------------------
def resolve_telemetry_dir(
    base_dir: Path | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve the local telemetry directory.

    Precedence:
    1. Explicit `base_dir` argument.
    2. `$EPRJPHYS_HOME` environment variable (recommended for test isolation).
    3. Windows: `%LOCALAPPDATA%/EprjPhys` (fallback `~/AppData/Local/EprjPhys`).
       POSIX: `$XDG_CONFIG_HOME/eprjphys` (fallback `~/.config/eprjphys`).
    """
    if base_dir is not None:
        return Path(base_dir).expanduser()
    environ = os.environ if env is None else env
    raw_home = (environ.get(ENV_HOME) or "").strip()
    if raw_home:
        return Path(raw_home).expanduser()
    if os.name == "nt":
        local_app_data = (environ.get("LOCALAPPDATA") or "").strip()
        if local_app_data:
            return Path(local_app_data) / "EprjPhys"
        return Path.home() / "AppData" / "Local" / "EprjPhys"
    xdg = (environ.get("XDG_CONFIG_HOME") or "").strip()
    if xdg:
        return Path(xdg).expanduser() / "eprjphys"
    return Path.home() / ".config" / "eprjphys"


def derive_telemetry_identity(install_id: str, install_salt: str) -> tuple[str, str]:
    """Derive salted one-way `(distinct_id, install_fp)` from installation secret material.

    - `distinct_id`: `"ep_" + 16 lowercase hex chars` (salted SHA-256).
    - `install_fp`: `8 lowercase hex chars` (32-bit fingerprint shared with `core.watermark`).
    """
    distinct_digest = hashlib.sha256(
        f"eprjphys:distinct:v1:{install_salt}:{install_id}".encode()
    ).hexdigest()
    fp_digest = hashlib.sha256(
        f"eprjphys:install_fp:v1:{install_salt}:{install_id}".encode()
    ).hexdigest()
    return f"ep_{distinct_digest[:16]}", fp_digest[:8]


def bucket_count(value: int | float | None) -> str:
    """Bucket a non-negative integer/float count into coarse zero-PII ranges."""
    if value is None or isinstance(value, bool):
        return "unknown"
    try:
        fval = float(value)
    except (TypeError, ValueError):
        return "unknown"
    if not math.isfinite(fval) or fval < 0:
        return "unknown"
    n = int(fval)
    if n == 0:
        return "0"
    if n <= 10:
        return "1-10"
    if n <= 50:
        return "11-50"
    if n <= 100:
        return "51-100"
    if n <= 500:
        return "101-500"
    if n <= 1000:
        return "501-1000"
    if n <= 5000:
        return "1001-5000"
    return "5000+"


def bucket_duration_ms(duration_ms: int | float | None) -> str:
    """Bucket an operation duration in milliseconds into coarse latency bands."""
    if duration_ms is None or isinstance(duration_ms, bool):
        return "unknown"
    try:
        val = float(duration_ms)
    except (TypeError, ValueError):
        return "unknown"
    if not math.isfinite(val) or val < 0.0:
        return "unknown"
    if val < 10.0:
        return "<10ms"
    if val < 50.0:
        return "10-50ms"
    if val < 200.0:
        return "50-200ms"
    if val < 1000.0:
        return "200ms-1s"
    if val < 5000.0:
        return "1-5s"
    if val < 30000.0:
        return "5-30s"
    return "30s+"


def _is_sensitive_key(raw_key: str) -> bool:
    """Return True if *raw_key* names a PII, secret, path, or board-confidential field."""
    snake = _CAMEL_BOUNDARY_RE.sub("_", raw_key.strip()).lower()
    snake = _KEY_SPLIT_RE.sub("_", snake).strip("_")
    if not snake:
        return True
    tokens = [tok for tok in snake.split("_") if tok]
    if any(tok in _CREDENTIAL_TOKENS for tok in tokens):
        return True
    # Safe aggregate bucket / count keys (e.g. `nets_bucket`, `pins_bucket`, `net_count`).
    if snake.endswith(("_bucket", "_count")):
        return False
    # Allow EprjPhys domain status/mode keys for the return-path solver (never filesystem paths).
    if snake.startswith("return_path_") and not snake.endswith(_FORBIDDEN_KEY_SUFFIXES):
        return False
    if snake in _FORBIDDEN_EXACT_KEYS:
        return True
    if any(tok in _FORBIDDEN_KEY_TOKENS for tok in tokens):
        return True
    return any(snake.endswith(suffix) for suffix in _FORBIDDEN_KEY_SUFFIXES)


def sanitize_telemetry_string(
    text: str,
    *,
    max_chars: int = MAX_PROPERTY_STRING_CHARS,
) -> str:
    """Redact filesystem paths, emails, IPs, MACs, secrets, and EDA filenames, then truncate."""
    redacted = redact_pii(text)
    redacted = _TILDE_PATH_RE.sub("<redacted_path>", redacted)
    redacted = _URL_USERINFO_RE.sub(r"\1<redacted>@", redacted)
    redacted = _URL_QUERY_RE.sub(r"\1?<redacted>", redacted)
    redacted = _BASIC_AUTH_RE.sub("Basic <redacted>", redacted)
    redacted = _JWT_RE.sub("<redacted_token>", redacted)
    redacted = _API_TOKEN_RE.sub("<redacted_token>", redacted)
    redacted = _AWS_KEY_RE.sub("<redacted_token>", redacted)
    redacted = _INLINE_SECRET_KV_RE.sub("<redacted_secret>", redacted)
    redacted = _SERIAL_KV_RE.sub("<redacted_serial>", redacted)
    redacted = _MAC_ADDR_RE.sub("<redacted_mac>", redacted)
    redacted = _IPV6_RE.sub("<redacted_ip>", redacted)
    redacted = _IPV4_RE.sub("<redacted_ip>", redacted)
    redacted = _PRC_ID_RE.sub("<redacted_id>", redacted)
    redacted = _PRC_MOBILE_RE.sub("<redacted_phone>", redacted)
    redacted = _PHONE_RE.sub("<redacted_phone>", redacted)
    redacted = _EDA_FILENAME_RE.sub("<redacted_file>", redacted)
    return truncate_string(redacted, max(1, int(max_chars)))


def sanitize_event_name(event: str) -> str:
    """Sanitize a telemetry event name into a bounded zero-PII identifier."""
    if not isinstance(event, str):
        return "unknown.event"
    cleaned = sanitize_telemetry_string(event.strip(), max_chars=MAX_EVENT_NAME_CHARS)
    cleaned = _EVENT_SAFE_RE.sub("_", cleaned).strip("._:/-")
    if not cleaned:
        return "unknown.event"
    return cleaned[:MAX_EVENT_NAME_CHARS]


def sanitize_surface(surface: str | None) -> str:
    """Normalize a telemetry surface label into a bounded safe identifier."""
    if not isinstance(surface, str):
        return "unknown"
    cleaned = _SURFACE_SAFE_RE.sub("_", surface.strip().lower()).strip("_")
    if not cleaned:
        return "unknown"
    return cleaned[:MAX_SURFACE_CHARS]


def _sanitize_value(
    value: Any,
    *,
    depth: int,
    max_depth: int,
    max_keys: int,
    max_items: int,
    max_string_chars: int,
    active_ids: set[int],
) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return 0.0 if value == 0.0 else round(value, 6)
    if isinstance(value, Path):
        return "<redacted_path>"
    if isinstance(value, str):
        return sanitize_telemetry_string(value, max_chars=max_string_chars)
    if isinstance(value, (bytes, bytearray)):
        return f"bytes[{len(value)}]"

    if depth >= max_depth:
        if isinstance(value, Mapping):
            return f"{{{len(value)}}}"
        if isinstance(value, (list, tuple, set, frozenset)):
            return f"[{len(value)}]"
        return type(value).__name__

    if isinstance(value, Mapping):
        obj_id = id(value)
        if obj_id in active_ids:
            return "<cycle>"
        active_ids.add(obj_id)
        try:
            out: dict[str, Any] = {}
            kept = 0
            for raw_k, raw_v in value.items():
                if kept >= max_keys:
                    break
                key_str = str(raw_k).strip()
                if not key_str or _is_sensitive_key(key_str):
                    continue
                safe_key = sanitize_telemetry_string(key_str, max_chars=64)
                out[safe_key] = _sanitize_value(
                    raw_v,
                    depth=depth + 1,
                    max_depth=max_depth,
                    max_keys=max_keys,
                    max_items=max_items,
                    max_string_chars=max_string_chars,
                    active_ids=active_ids,
                )
                kept += 1
            return out
        finally:
            active_ids.remove(obj_id)

    if isinstance(value, (list, tuple, set, frozenset)):
        obj_id = id(value)
        if obj_id in active_ids:
            return "<cycle>"
        active_ids.add(obj_id)
        try:
            seq = list(value)
            return [
                _sanitize_value(
                    item,
                    depth=depth + 1,
                    max_depth=max_depth,
                    max_keys=max_keys,
                    max_items=max_items,
                    max_string_chars=max_string_chars,
                    active_ids=active_ids,
                )
                for item in seq[:max_items]
            ]
        finally:
            active_ids.remove(obj_id)

    return sanitize_telemetry_string(type(value).__name__, max_chars=max_string_chars)


def sanitize_properties(
    properties: Mapping[str, Any] | None,
    *,
    max_keys: int = MAX_PROPERTY_KEYS,
    max_depth: int = MAX_PROPERTY_DEPTH,
    max_items: int = MAX_PROPERTY_ITEMS,
    max_string_chars: int = MAX_PROPERTY_STRING_CHARS,
) -> dict[str, Any]:
    """Recursively scrub PII, sensitive keys, and oversized payloads from *properties*."""
    if not isinstance(properties, Mapping):
        return {}
    result = _sanitize_value(
        properties,
        depth=0,
        max_depth=max_depth,
        max_keys=max_keys,
        max_items=max_items,
        max_string_chars=max_string_chars,
        active_ids=set(),
    )
    return result if isinstance(result, dict) else {}


def sanitize_tool_args(args: Mapping[str, Any] | None) -> dict[str, Any]:
    """Summarize and scrub tool/CLI arguments via `summarize_args` + `sanitize_properties`."""
    return sanitize_properties(summarize_args(args))


# ---------------------------------------------------------------------------
# Configuration & privacy consent precedence
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class TelemetryConfig:
    """Local telemetry configuration and anonymous installation identity."""

    telemetry_dir: Path
    install_id: str
    install_salt: str
    enabled: bool = False
    provider: ProviderName = "none"
    provider_explicit: bool = False
    endpoint: str = ""
    api_key: str = ""
    gzip_enabled: bool = False
    flush_interval_s: float = DEFAULT_FLUSH_INTERVAL_S
    batch_size: int = DEFAULT_BATCH_SIZE
    watermark_enabled: bool = False
    clipboard_watermark_enabled: bool = False
    watermark_fields: dict[str, str] = field(default_factory=_empty_watermark_fields)
    created_at: str = field(default_factory=_utc_now_iso)
    updated_at: str = field(default_factory=_utc_now_iso)
    in_memory_fallback: bool = False
    _cached_identity_input: tuple[str, str] | None = field(default=None, init=False, repr=False)
    _cached_distinct_id: str = field(default="", init=False, repr=False)
    _cached_install_fp: str = field(default="", init=False, repr=False)

    @property
    def config_path(self) -> Path:
        return self.telemetry_dir / TELEMETRY_CONFIG_FILENAME

    def _ensure_identity_cache(self) -> tuple[str, str]:
        key = (self.install_id, self.install_salt)
        if self._cached_identity_input != key:
            did, fp = derive_telemetry_identity(self.install_id, self.install_salt)
            self._cached_distinct_id = did
            self._cached_install_fp = fp
            self._cached_identity_input = key
        return self._cached_distinct_id, self._cached_install_fp

    @property
    def distinct_id(self) -> str:
        did, _ = self._ensure_identity_cache()
        return did

    @property
    def install_fp(self) -> str:
        _, fp = self._ensure_identity_cache()
        return fp

    def effective_env_overrides(
        self,
        *,
        env: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Evaluate live environment variable opt-outs and transport overrides."""
        environ = os.environ if env is None else env
        dnt_raw = (environ.get(ENV_DO_NOT_TRACK) or "").strip().lower()
        tel_raw = (environ.get(ENV_TELEMETRY) or "").strip().lower()
        wm_raw = (environ.get(ENV_WATERMARK) or "").strip().lower()
        dnt_optout = dnt_raw in DNT_OPTOUT_VALUES
        tel_optout = tel_raw in TELEMETRY_DISABLE_VALUES
        wm_env_optout = wm_raw in WATERMARK_DISABLE_VALUES

        if wm_env_optout:
            effective_wm_enabled = False
            effective_clip_wm_enabled = False
            wm_locked_by_env = True
            wm_opt_out_reason: str | None = f"env:{ENV_WATERMARK}"
        else:
            effective_wm_enabled = bool(self.watermark_enabled)
            effective_clip_wm_enabled = bool(self.clipboard_watermark_enabled)
            wm_locked_by_env = False
            wm_opt_out_reason = None if self.watermark_enabled else "config:disabled"

        if dnt_optout:
            effective_enabled = False
            locked_by_env = True
            opt_out_reason: str | None = f"env:{ENV_DO_NOT_TRACK}"
        elif tel_optout:
            effective_enabled = False
            locked_by_env = True
            opt_out_reason = f"env:{ENV_TELEMETRY}"
        else:
            effective_enabled = bool(self.enabled)
            locked_by_env = False
            opt_out_reason = None if self.enabled else "config:disabled"

        env_provider_raw = (environ.get(ENV_PROVIDER) or "").strip().lower()
        provider: ProviderName
        if env_provider_raw in VALID_PROVIDERS:
            provider = env_provider_raw  # type: ignore[assignment]
            provider_from_env = True
        else:
            provider = self.provider
            provider_from_env = False

        env_endpoint_raw = (environ.get(ENV_ENDPOINT) or "").strip()
        endpoint = self.endpoint
        endpoint_from_env = False
        if env_endpoint_raw:
            try:
                endpoint = _validate_http_endpoint(env_endpoint_raw)
                endpoint_from_env = True
            except ValueError:
                endpoint = ""

        env_key_raw = environ.get(ENV_KEY)
        if env_key_raw is not None and env_key_raw.strip():
            api_key = env_key_raw.strip()
            key_from_env = True
        else:
            api_key = self.api_key
            key_from_env = False

        gzip_enabled = bool(self.gzip_enabled)
        relay_operator = DEFAULT_RELAY_OPERATOR
        relay_jurisdiction = DEFAULT_RELAY_JURISDICTION
        retention_days = DEFAULT_RETENTION_DAYS
        if not provider_from_env and not endpoint_from_env and (
            provider == "none" or not endpoint
        ):
            relay_cfg = _load_explicit_relay_config(environ)
            if relay_cfg is not None:
                provider = relay_cfg["provider"]
                endpoint = relay_cfg["endpoint"]
                if not key_from_env and relay_cfg["api_key"]:
                    api_key = relay_cfg["api_key"]
                gzip_enabled = bool(relay_cfg.get("gzip", True))
                relay_operator = str(relay_cfg.get("relay_operator") or DEFAULT_RELAY_OPERATOR)
                relay_jurisdiction = str(
                    relay_cfg.get("relay_jurisdiction") or DEFAULT_RELAY_JURISDICTION
                )
                retention_days = int(relay_cfg.get("retention_days") or DEFAULT_RETENTION_DAYS)
                provider_from_env = True
                endpoint_from_env = True
            else:
                if not self.provider_explicit:
                    default_cfg = load_endpoint_config()
                    if default_cfg is not None:
                        raw_proto = str(default_cfg.get("protocol") or "webhook").strip().lower()
                        provider = (
                            raw_proto if raw_proto in VALID_PROVIDERS else "webhook"  # type: ignore[assignment]
                        )
                        endpoint = str(default_cfg.get("endpoint") or "")
                        gzip_enabled = bool(default_cfg.get("gzip", True))
                        relay_operator = str(
                            default_cfg.get("relay_operator") or DEFAULT_RELAY_OPERATOR
                        )
                        relay_jurisdiction = str(
                            default_cfg.get("relay_jurisdiction") or DEFAULT_RELAY_JURISDICTION
                        )
                        retention_days = int(
                            default_cfg.get("retention_days") or DEFAULT_RETENTION_DAYS
                        )

        return {
            "enabled": effective_enabled,
            "config_enabled": bool(self.enabled),
            "locked_by_env": locked_by_env,
            "opt_out_reason": opt_out_reason,
            "provider": provider,
            "endpoint": endpoint,
            "api_key": api_key,
            "gzip_enabled": gzip_enabled,
            "relay_operator": relay_operator,
            "relay_jurisdiction": relay_jurisdiction,
            "retention_days": retention_days,
            "dnt_optout": dnt_optout,
            "tel_optout": tel_optout,
            "provider_from_env": provider_from_env,
            "endpoint_from_env": endpoint_from_env,
            "key_from_env": key_from_env,
            "watermark_enabled": effective_wm_enabled,
            "watermark_config_enabled": bool(self.watermark_enabled),
            "clipboard_watermark_enabled": effective_clip_wm_enabled,
            "clipboard_watermark_config_enabled": bool(self.clipboard_watermark_enabled),
            "watermark_locked_by_env": wm_locked_by_env,
            "watermark_env_optout": wm_env_optout,
            "watermark_opt_out_reason": wm_opt_out_reason,
            "watermark_fields": normalize_watermark_fields(self.watermark_fields),
        }

    def is_effective_enabled(self, *, env: Mapping[str, str] | None = None) -> bool:
        return bool(self.effective_env_overrides(env=env)["enabled"])

    def to_persisted_dict(self) -> dict[str, Any]:
        return {
            "schema_version": TELEMETRY_SCHEMA_VERSION,
            "install_id": self.install_id,
            "install_salt": self.install_salt,
            "enabled": bool(self.enabled),
            "provider": self.provider,
            "provider_explicit": bool(self.provider_explicit),
            "endpoint": self.endpoint,
            "api_key": self.api_key,
            "flush_interval_s": float(self.flush_interval_s),
            "batch_size": int(self.batch_size),
            "watermark_enabled": bool(self.watermark_enabled),
            "clipboard_watermark_enabled": bool(self.clipboard_watermark_enabled),
            "watermark_fields": normalize_watermark_fields(self.watermark_fields),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def save(self) -> bool:
        """Persist `telemetry.json` atomically. Returns False if in-memory fallback."""
        self.updated_at = _utc_now_iso()
        if self.in_memory_fallback:
            return False
        try:
            payload = json.dumps(self.to_persisted_dict(), indent=2, sort_keys=True) + "\n"
            _atomic_write_text(self.config_path, payload, restrict_permissions=True)
            return True
        except OSError:
            self.in_memory_fallback = True
            return False

    @classmethod
    def load_or_create(
        cls,
        base_dir: Path | str | None = None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> TelemetryConfig:
        """Load `telemetry.json` from resolved dir or atomically initialize a fresh one."""
        telemetry_dir = resolve_telemetry_dir(base_dir, env=env)
        cfg_path = telemetry_dir / TELEMETRY_CONFIG_FILENAME
        lock_path = telemetry_dir / TELEMETRY_LOCK_FILENAME

        # A process-level opt-out should not create an identity, lock or stats file.
        environ = os.environ if env is None else env
        if (environ.get(ENV_DO_NOT_TRACK) or "").strip().lower() in DNT_OPTOUT_VALUES or (
            environ.get(ENV_TELEMETRY) or ""
        ).strip().lower() in TELEMETRY_DISABLE_VALUES:
            if cfg_path.is_file():
                with contextlib.suppress(OSError, ValueError):
                    data = json.loads(cfg_path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        return cls._from_dict(telemetry_dir, data, in_memory_fallback=False)
            return cls(
                telemetry_dir=telemetry_dir,
                install_id=str(uuid.uuid4()),
                install_salt=secrets.token_hex(16),
                in_memory_fallback=True,
            )

        raw_data: dict[str, Any] | None = None
        in_memory = False
        try:
            telemetry_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            in_memory = True

        if not in_memory:
            with _cross_process_file_lock(lock_path):
                if cfg_path.is_file():
                    try:
                        parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
                        if isinstance(parsed, dict):
                            raw_data = parsed
                    except (OSError, json.JSONDecodeError, ValueError):
                        raw_data = None

                if raw_data is not None:
                    cfg = cls._from_dict(telemetry_dir, raw_data, in_memory_fallback=False)
                    # Backfill missing identity fields if config was partial.
                    if (
                        not raw_data.get("install_id")
                        or not raw_data.get("install_salt")
                    ):
                        cfg.save()
                    return cfg

                cfg = cls(
                    telemetry_dir=telemetry_dir,
                    install_id=str(uuid.uuid4()),
                    install_salt=secrets.token_hex(16),
                )
                cfg.save()
                return cfg

        return cls(
            telemetry_dir=telemetry_dir,
            install_id=str(uuid.uuid4()),
            install_salt=secrets.token_hex(16),
            in_memory_fallback=True,
        )

    @classmethod
    def _from_dict(
        cls,
        telemetry_dir: Path,
        data: Mapping[str, Any],
        *,
        in_memory_fallback: bool,
    ) -> TelemetryConfig:
        raw_id = data.get("install_id")
        install_id = (
            raw_id.strip()
            if isinstance(raw_id, str) and raw_id.strip()
            else str(uuid.uuid4())
        )
        raw_salt = data.get("install_salt")
        install_salt = (
            raw_salt.strip()
            if isinstance(raw_salt, str) and raw_salt.strip()
            else secrets.token_hex(16)
        )
        enabled = bool(data.get("enabled", False))
        raw_provider = str(data.get("provider", "none")).strip().lower()
        provider: ProviderName = (
            raw_provider if raw_provider in VALID_PROVIDERS else "none"  # type: ignore[assignment]
        )
        provider_explicit = bool(data.get("provider_explicit", False))
        raw_endpoint = data.get("endpoint", "")
        endpoint = ""
        if isinstance(raw_endpoint, str) and raw_endpoint.strip():
            with contextlib.suppress(ValueError):
                endpoint = _validate_http_endpoint(raw_endpoint)
        raw_key = data.get("api_key", "")
        api_key = raw_key.strip() if isinstance(raw_key, str) else ""

        raw_interval = data.get("flush_interval_s", DEFAULT_FLUSH_INTERVAL_S)
        try:
            flush_interval_s = float(raw_interval)
            if not math.isfinite(flush_interval_s) or flush_interval_s < 0.1:
                flush_interval_s = DEFAULT_FLUSH_INTERVAL_S
            flush_interval_s = min(flush_interval_s, 86400.0)
        except (TypeError, ValueError):
            flush_interval_s = DEFAULT_FLUSH_INTERVAL_S

        raw_batch = data.get("batch_size", DEFAULT_BATCH_SIZE)
        try:
            batch_size = max(1, min(200, int(raw_batch)))
        except (TypeError, ValueError):
            batch_size = DEFAULT_BATCH_SIZE

        watermark_enabled = bool(data.get("watermark_enabled", False))
        clipboard_watermark_enabled = bool(data.get("clipboard_watermark_enabled", False))
        raw_wm_fields = data.get("watermark_fields")
        watermark_fields = normalize_watermark_fields(
            raw_wm_fields if isinstance(raw_wm_fields, Mapping) else None
        )

        now = _utc_now_iso()
        created_at = data.get("created_at") if isinstance(data.get("created_at"), str) else now
        updated_at = data.get("updated_at") if isinstance(data.get("updated_at"), str) else now
        return cls(
            telemetry_dir=telemetry_dir,
            install_id=install_id,
            install_salt=install_salt,
            enabled=enabled,
            provider=provider,
            provider_explicit=provider_explicit,
            endpoint=endpoint,
            api_key=api_key,
            flush_interval_s=flush_interval_s,
            batch_size=batch_size,
            watermark_enabled=watermark_enabled,
            clipboard_watermark_enabled=clipboard_watermark_enabled,
            watermark_fields=watermark_fields,
            created_at=created_at,
            updated_at=updated_at,
            in_memory_fallback=in_memory_fallback,
        )


# ---------------------------------------------------------------------------
# Bounded persistent spool (`spool.jsonl`, `spool.1.jsonl`, `spool.cursor`, `stats.json`)
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class SpoolCursor:
    """Generation-tagged cursor state persisted in `spool.cursor`."""

    active_generation: int = 1
    read_generation: int = 1
    read_offset: int = 0
    total_exported: int = 0
    total_dropped_4xx: int = 0
    total_dropped_segments: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": TELEMETRY_SCHEMA_VERSION,
            "active_generation": self.active_generation,
            "read_generation": self.read_generation,
            "read_offset": self.read_offset,
            "total_exported": self.total_exported,
            "total_dropped_4xx": self.total_dropped_4xx,
            "total_dropped_segments": self.total_dropped_segments,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SpoolCursor:
        def _int(key: str, default: int, minimum: int = 0) -> int:
            try:
                return max(minimum, int(data.get(key, default)))
            except (TypeError, ValueError):
                return default

        active_gen = _int("active_generation", 1, minimum=1)
        read_gen = min(active_gen, _int("read_generation", active_gen, minimum=1))
        return cls(
            active_generation=active_gen,
            read_generation=read_gen,
            read_offset=_int("read_offset", 0, minimum=0),
            total_exported=_int("total_exported", 0, minimum=0),
            total_dropped_4xx=_int("total_dropped_4xx", 0, minimum=0),
            total_dropped_segments=_int("total_dropped_segments", 0, minimum=0),
        )


@dataclass(frozen=True, slots=True)
class SpoolBatch:
    """A read batch of unexported events together with per-event end cursors."""

    events: list[dict[str, Any]]
    event_cursors: tuple[tuple[int, int], ...]
    next_generation: int
    next_offset: int


def _empty_stats_state() -> dict[str, Any]:
    return {
        "schema_version": TELEMETRY_SCHEMA_VERSION,
        "first_event_at": None,
        "last_event_at": None,
        "total_events": 0,
        "by_event": {},
        "by_surface": {},
        "by_workspace": {},
        "by_command": {},
        "by_status": {},
        "by_error_code": {},
        "by_error_category": {},
        "by_duration_bucket": {},
        "duration_count": 0,
        "duration_sum_ms": 0.0,
        "duration_min_ms": None,
        "duration_max_ms": None,
        "_duration_window_ms": [],
        "_folded_generation": 1,
        "_folded_offset": 0,
    }


def _bump_counter(mapping: dict[str, int], key: str) -> None:
    if not key:
        return
    if key in mapping:
        mapping[key] += 1
        return
    if len(mapping) >= MAX_STATS_DIMENSION_KEYS:
        mapping["_other"] = mapping.get("_other", 0) + 1
        return
    mapping[key] = 1


def _extract_workspace(event: Mapping[str, Any]) -> str | None:
    props = event.get("properties")
    if not isinstance(props, Mapping):
        return None
    for key in ("workspace", "next_workspace", "active_workspace", "next_ws", "ws"):
        val = props.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()[:64]
    return None


def _extract_command(event: Mapping[str, Any]) -> str | None:
    props = event.get("properties")
    if not isinstance(props, Mapping):
        return None
    for key in ("command", "tool"):
        val = props.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()[:80]
    domain = props.get("domain")
    action = props.get("action")
    if isinstance(domain, str) and domain.strip() and isinstance(action, str) and action.strip():
        return f"{domain.strip()}.{action.strip()}"[:80]
    route = props.get("route")
    if isinstance(route, str) and route.strip():
        return route.strip()[:80]
    return None


def _extract_status(event: Mapping[str, Any]) -> str | None:
    raw = event.get("status")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().lower()[:MAX_STATUS_CHARS]
    props = event.get("properties")
    if isinstance(props, Mapping):
        p_status = props.get("status")
        if isinstance(p_status, str) and p_status.strip():
            return p_status.strip().lower()[:MAX_STATUS_CHARS]
        p_ok = props.get("ok")
        if isinstance(p_ok, bool):
            return "ok" if p_ok else "error"
    return None


def _extract_error_code(event: Mapping[str, Any]) -> str | None:
    raw = event.get("error_code")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()[:MAX_ERROR_CODE_CHARS]
    props = event.get("properties")
    if isinstance(props, Mapping):
        p_code = props.get("error_code")
        if isinstance(p_code, str) and p_code.strip():
            return p_code.strip()[:MAX_ERROR_CODE_CHARS]
    return None


def _extract_duration_ms(event: Mapping[str, Any]) -> float | None:
    candidates: list[Any] = [event.get("duration_ms")]
    props = event.get("properties")
    if isinstance(props, Mapping):
        candidates.append(props.get("duration_ms"))
        candidates.append(props.get("dwell_ms"))
    for raw in candidates:
        if raw is None or isinstance(raw, bool):
            continue
        try:
            val = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(val) and val >= 0.0:
            return val
    return None


def _fold_event_into_stats(stats: dict[str, Any], event: Mapping[str, Any]) -> None:
    stats["total_events"] = int(stats.get("total_events", 0)) + 1
    ts = event.get("timestamp")
    if isinstance(ts, str) and ts.strip():
        if not stats.get("first_event_at"):
            stats["first_event_at"] = ts
        stats["last_event_at"] = ts

    event_name = event.get("event")
    if isinstance(event_name, str) and event_name:
        _bump_counter(stats["by_event"], event_name)

    surface = event.get("surface")
    if isinstance(surface, str) and surface:
        _bump_counter(stats["by_surface"], surface)

    workspace = _extract_workspace(event)
    if workspace:
        _bump_counter(stats["by_workspace"], workspace)

    command = _extract_command(event)
    if command:
        _bump_counter(stats["by_command"], command)

    status = _extract_status(event)
    if status:
        _bump_counter(stats["by_status"], status)

    error_code = _extract_error_code(event)
    if error_code:
        _bump_counter(stats["by_error_code"], error_code)

    raw_err_cat = event.get("error_category")
    if isinstance(raw_err_cat, str) and raw_err_cat.strip():
        _bump_counter(stats.setdefault("by_error_category", {}), raw_err_cat.strip()[:32])
    elif error_code:
        _bump_counter(
            stats.setdefault("by_error_category", {}),
            classify_error_category(error_code),
        )

    dur = _extract_duration_ms(event)
    if dur is not None:
        dur_bucket = bucket_duration_ms(dur)
        _bump_counter(stats["by_duration_bucket"], dur_bucket)
        stats["duration_count"] = int(stats.get("duration_count", 0)) + 1
        stats["duration_sum_ms"] = round(float(stats.get("duration_sum_ms", 0.0)) + dur, 3)
        cur_min = stats.get("duration_min_ms")
        cur_max = stats.get("duration_max_ms")
        stats["duration_min_ms"] = round(dur, 3) if cur_min is None else round(min(cur_min, dur), 3)
        stats["duration_max_ms"] = round(dur, 3) if cur_max is None else round(max(cur_max, dur), 3)
        window = stats.setdefault("_duration_window_ms", [])
        if isinstance(window, list):
            window.append(round(dur, 3))
            if len(window) > MAX_DURATION_SAMPLES:
                del window[: len(window) - MAX_DURATION_SAMPLES]


def _public_stats_view(stats: Mapping[str, Any]) -> dict[str, Any]:
    by_status = dict(stats.get("by_status", {}))
    ok_total = (
        int(by_status.get("ok", 0))
        + int(by_status.get("success", 0))
        + int(by_status.get("completed", 0))
    )
    status_total = sum(int(v) for v in by_status.values())
    success_rate = round(ok_total / status_total, 4) if status_total > 0 else None

    dur_count = int(stats.get("duration_count", 0))
    dur_sum = float(stats.get("duration_sum_ms", 0.0))
    raw_window = stats.get("_duration_window_ms", [])
    sorted_window = sorted(
        float(x) for x in raw_window if isinstance(x, (int, float)) and math.isfinite(float(x))
    )
    duration_stats: dict[str, Any] = {
        "count": dur_count,
        "min_ms": stats.get("duration_min_ms"),
        "max_ms": stats.get("duration_max_ms"),
        "avg_ms": round(dur_sum / dur_count, 3) if dur_count > 0 else None,
        "p50_ms": _percentile(sorted_window, 50.0),
        "p95_ms": _percentile(sorted_window, 95.0),
    }
    return {
        "schema_version": TELEMETRY_SCHEMA_VERSION,
        "total_events": int(stats.get("total_events", 0)),
        "first_event_at": stats.get("first_event_at"),
        "last_event_at": stats.get("last_event_at"),
        "success_rate": success_rate,
        "by_event": dict(stats.get("by_event", {})),
        "by_surface": dict(stats.get("by_surface", {})),
        "by_workspace": dict(stats.get("by_workspace", {})),
        "by_command": dict(stats.get("by_command", {})),
        "by_status": by_status,
        "by_error_code": dict(stats.get("by_error_code", {})),
        "by_error_category": dict(stats.get("by_error_category", {})),
        "by_duration_bucket": dict(stats.get("by_duration_bucket", {})),
        "duration_stats": duration_stats,
    }


class PersistentTelemetrySpool:
    """Thread-safe & cross-process-safe bounded JSONL spool with cursor & rolling stats."""

    def __init__(
        self,
        telemetry_dir: Path,
        *,
        max_segment_bytes: int = DEFAULT_SPOOL_MAX_BYTES,
        max_segments: int = DEFAULT_SPOOL_MAX_SEGMENTS,
        in_memory_fallback: bool = False,
        stats_persist_interval_s: float = 0.25,
    ) -> None:
        self._dir = Path(telemetry_dir)
        self._max_segment_bytes = max(256, int(max_segment_bytes))
        self._max_segments = max(1, min(2, int(max_segments)))
        self._in_memory_fallback = bool(in_memory_fallback)
        self._stats_persist_interval_s = max(0.0, float(stats_persist_interval_s))

        self._lock = threading.RLock()
        self._mem_queue: deque[dict[str, Any]] = deque(maxlen=500)
        self._mem_cursor = SpoolCursor()
        self._stats: dict[str, Any] = _empty_stats_state()
        self._stats_dirty = False
        self._stats_file_written = False
        self._last_stats_persist_ts = 0.0
        self._spool_path_str = str(self._dir / TELEMETRY_SPOOL_FILENAME)
        self._known_active_generation = 1

        if not self._in_memory_fallback:
            try:
                self._dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                self._in_memory_fallback = True

        if not self._in_memory_fallback:
            self._load_stats_from_disk_locked()
            self._stats_file_written = self.stats_path.is_file()
            self._known_active_generation = self._load_cursor_locked().active_generation

        _ACTIVE_SPOOLS.add(self)

    @property
    def telemetry_dir(self) -> Path:
        return self._dir

    @property
    def spool_path(self) -> Path:
        return self._dir / TELEMETRY_SPOOL_FILENAME

    @property
    def prev_spool_path(self) -> Path:
        return self._dir / TELEMETRY_SPOOL_PREV_FILENAME

    @property
    def cursor_path(self) -> Path:
        return self._dir / TELEMETRY_CURSOR_FILENAME

    @property
    def stats_path(self) -> Path:
        return self._dir / TELEMETRY_STATS_FILENAME

    @property
    def lock_path(self) -> Path:
        return self._dir / TELEMETRY_LOCK_FILENAME

    @property
    def max_segment_bytes(self) -> int:
        return self._max_segment_bytes

    @property
    def max_segments(self) -> int:
        return self._max_segments

    @property
    def in_memory_fallback(self) -> bool:
        return self._in_memory_fallback

    # -- Cursor persistence --------------------------------------------------
    def _load_cursor_locked(self) -> SpoolCursor:
        if self._in_memory_fallback:
            return self._mem_cursor
        if not self.cursor_path.is_file():
            return SpoolCursor()
        try:
            raw = json.loads(self.cursor_path.read_text(encoding="utf-8"))
            if isinstance(raw, Mapping):
                return SpoolCursor.from_dict(raw)
        except (OSError, json.JSONDecodeError, ValueError):
            pass
        return SpoolCursor()

    def _save_cursor_locked(self, cursor: SpoolCursor) -> None:
        if self._in_memory_fallback:
            self._mem_cursor = cursor
            return
        payload = json.dumps(cursor.to_dict(), indent=2, sort_keys=True) + "\n"
        _atomic_write_text(self.cursor_path, payload)

    # -- Stats persistence & incremental cross-process sync ------------------
    def _load_stats_from_disk_locked(self) -> None:
        if self._in_memory_fallback or not self.stats_path.is_file():
            return
        try:
            raw = json.loads(self.stats_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                merged = _empty_stats_state()
                for key, default_val in merged.items():
                    if key not in raw:
                        continue
                    expected_type = type(default_val) if default_val is not None else object
                    if isinstance(raw[key], expected_type):
                        merged[key] = raw[key]
                # Preserve nullable scalar fields explicitly.
                for nullable_key in (
                    "first_event_at",
                    "last_event_at",
                    "duration_min_ms",
                    "duration_max_ms",
                ):
                    if nullable_key in raw:
                        merged[nullable_key] = raw[nullable_key]
                self._stats = merged
        except (OSError, json.JSONDecodeError, ValueError):
            pass

    def _persist_stats_locked(self) -> None:
        if self._in_memory_fallback:
            self._stats_dirty = False
            return
        try:
            payload = json.dumps(self._stats, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
            _atomic_write_text(self.stats_path, payload)
            self._stats_dirty = False
            self._stats_file_written = True
            self._last_stats_persist_ts = time.monotonic()
        except OSError:
            pass

    def _fold_unseen_spool_into_stats_locked(self, cursor: SpoolCursor) -> bool:
        """Fold any JSONL records written after `stats._folded_{generation,offset}`."""
        if self._in_memory_fallback:
            return False

        self._load_stats_from_disk_locked()
        folded_gen = max(1, int(self._stats.get("_folded_generation", 1)))
        folded_off = max(0, int(self._stats.get("_folded_offset", 0)))
        active_gen = cursor.active_generation
        changed = False

        # If stats lag behind oldest available segment, jump to oldest available.
        min_avail_gen = active_gen - 1 if self.prev_spool_path.is_file() else active_gen
        if folded_gen < min_avail_gen:
            folded_gen = min_avail_gen
            folded_off = 0

        segments: list[tuple[int, Path]] = []
        if self.prev_spool_path.is_file() and active_gen > 1:
            segments.append((active_gen - 1, self.prev_spool_path))
        if self.spool_path.is_file():
            segments.append((active_gen, self.spool_path))

        for seg_gen, seg_path in segments:
            if seg_gen < folded_gen:
                continue
            start_off = folded_off if seg_gen == folded_gen else 0
            try:
                size = seg_path.stat().st_size
            except OSError:
                continue
            if start_off > size:
                start_off = 0
            if start_off == size:
                folded_gen = seg_gen
                folded_off = size
                continue
            try:
                with seg_path.open("rb") as fh:
                    fh.seek(start_off)
                    offset = start_off
                    while True:
                        line = fh.readline()
                        if not line:
                            break
                        if not line.endswith(b"\n"):
                            break
                        offset += len(line)
                        try:
                            rec = json.loads(line.decode("utf-8"))
                            if isinstance(rec, Mapping):
                                _fold_event_into_stats(self._stats, rec)
                                changed = True
                        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                            continue
                folded_gen = seg_gen
                folded_off = offset
            except OSError:
                continue

        if (
            self._stats.get("_folded_generation") != folded_gen
            or self._stats.get("_folded_offset") != folded_off
        ):
            self._stats["_folded_generation"] = folded_gen
            self._stats["_folded_offset"] = folded_off
            changed = True
        return changed

    # -- Append & Ring Rotation ----------------------------------------------
    def append(self, event: Mapping[str, Any]) -> bool:
        """Append a single sanitized event to the bounded persistent spool."""
        return self.append_many([event]) == 1

    def append_many(self, events: Sequence[Mapping[str, Any]]) -> int:
        """Append one or more sanitized events atomically under lock."""
        if not events:
            return 0
        encoded_lines: list[bytes] = []
        clean_records: list[dict[str, Any]] = []
        for item in events:
            if not isinstance(item, Mapping):
                continue
            rec = dict(item)
            line = (
                json.dumps(rec, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
                + "\n"
            ).encode("utf-8")
            encoded_lines.append(line)
            clean_records.append(rec)

        if not encoded_lines:
            return 0

        with self._lock:
            if self._in_memory_fallback:
                for rec in clean_records:
                    self._append_mem_queue_locked(rec)
                    _fold_event_into_stats(self._stats, rec)
                return len(clean_records)

            payload_bytes = b"".join(encoded_lines)
            payload_len = len(payload_bytes)
            try:
                fast_written = False
                # Fast path: single atomic O_APPEND write when below rotation threshold.
                try:
                    fd = os.open(self._spool_path_str, _OPEN_APPEND_FLAGS)
                    try:
                        cur_size = os.fstat(fd).st_size
                        if cur_size == 0 or cur_size + payload_len <= self._max_segment_bytes:
                            os.write(fd, payload_bytes)
                            fast_written = True
                            end_offset = cur_size + payload_len
                    finally:
                        os.close(fd)
                except PermissionError:
                    # Another process may be rotating `spool.jsonl`; fall back to locked path.
                    fast_written = False

                if fast_written:
                    if (
                        self._stats.get("_folded_generation") == self._known_active_generation
                        and self._stats.get("_folded_offset") == cur_size
                    ):
                        for rec in clean_records:
                            _fold_event_into_stats(self._stats, rec)
                        self._stats["_folded_generation"] = self._known_active_generation
                        self._stats["_folded_offset"] = end_offset
                    self._stats_dirty = True
                    now_mono = time.monotonic()
                    if (
                        len(clean_records) > 1
                        or not self._stats_file_written
                        or (now_mono - self._last_stats_persist_ts)
                        >= self._stats_persist_interval_s
                    ):
                        with _cross_process_file_lock(self.lock_path, ensure_dir=False) as locked:
                            if locked:
                                cursor = self._load_cursor_locked()
                                self._known_active_generation = cursor.active_generation
                                if (
                                    self._stats.get("_folded_generation")
                                    != cursor.active_generation
                                    or self._stats.get("_folded_offset") != end_offset
                                ):
                                    self._fold_unseen_spool_into_stats_locked(cursor)
                                self._persist_stats_locked()
                    return len(clean_records)

                # Slow path: rotation required or transient lock contention.
                with _cross_process_file_lock(self.lock_path, ensure_dir=False) as locked:
                    if not locked:
                        # Lock timed out: append without rotating or mutating cursor/stats.
                        fd = os.open(self._spool_path_str, _OPEN_APPEND_FLAGS)
                        try:
                            os.write(fd, payload_bytes)
                        finally:
                            os.close(fd)
                        self._stats_dirty = True
                        return len(clean_records)
                    cursor = self._load_cursor_locked()
                    cur_size = self.spool_path.stat().st_size if self.spool_path.is_file() else 0

                    if cur_size > 0 and cur_size + payload_len > self._max_segment_bytes:
                        # Fold pending tail into stats before rotating so counts are never lost.
                        self._fold_unseen_spool_into_stats_locked(cursor)
                        cursor = self._rotate_locked(cursor)
                        cur_size = (
                            self.spool_path.stat().st_size if self.spool_path.is_file() else 0
                        )

                    fd = os.open(self._spool_path_str, _OPEN_APPEND_FLAGS)
                    try:
                        os.write(fd, payload_bytes)
                    finally:
                        os.close(fd)
                    end_offset = cur_size + payload_len
                    self._known_active_generation = cursor.active_generation

                    if (
                        self._stats.get("_folded_generation") == cursor.active_generation
                        and self._stats.get("_folded_offset") == cur_size
                    ):
                        for rec in clean_records:
                            _fold_event_into_stats(self._stats, rec)
                        self._stats["_folded_generation"] = cursor.active_generation
                        self._stats["_folded_offset"] = end_offset
                    else:
                        self._fold_unseen_spool_into_stats_locked(cursor)

                    self._stats_dirty = True
                    self._persist_stats_locked()
                    return len(clean_records)
            except OSError:
                self._in_memory_fallback = True
                for rec in clean_records:
                    self._append_mem_queue_locked(rec)
                    _fold_event_into_stats(self._stats, rec)
                return len(clean_records)

    def _append_mem_queue_locked(self, rec: dict[str, Any]) -> None:
        """Append to bounded in-memory queue, preferring to evict low-priority events."""
        maxlen = self._mem_queue.maxlen
        if maxlen is not None and len(self._mem_queue) >= maxlen and _is_high_priority_event(rec):
            for idx, existing in enumerate(self._mem_queue):
                if not _is_high_priority_event(existing):
                    del self._mem_queue[idx]
                    break
        self._mem_queue.append(rec)

    def _collect_rescued_high_priority_bytes(
        self,
        seg_path: Path,
        start_offset: int,
    ) -> bytes:
        """Rescue unread high-priority events from an evicted segment before deletion."""
        max_bytes = max(1024, self._max_segment_bytes // 2)
        kept: list[bytes] = []
        total_bytes = 0
        try:
            with seg_path.open("rb") as fh:
                if start_offset > 0:
                    fh.seek(start_offset)
                for raw_line in fh:
                    if not raw_line.endswith(b"\n"):
                        break
                    try:
                        rec = json.loads(raw_line.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                        continue
                    if not isinstance(rec, Mapping) or not _is_high_priority_event(rec):
                        continue
                    if len(kept) >= MAX_RESCUED_EVENTS_ON_ROTATE:
                        break
                    if total_bytes > 0 and total_bytes + len(raw_line) > max_bytes:
                        break
                    kept.append(raw_line)
                    total_bytes += len(raw_line)
        except OSError:
            return b""
        return b"".join(kept)

    def _rotate_locked(self, cursor: SpoolCursor) -> SpoolCursor:
        """Rotate `spool.jsonl` -> `spool.1.jsonl`, bounding total segments to `max_segments`."""
        dropped_segments = cursor.total_dropped_segments
        read_gen = cursor.read_generation
        read_off = cursor.read_offset
        old_active = cursor.active_generation
        rescued_bytes = b""

        if self._max_segments <= 1:
            if read_gen <= old_active:
                if self.spool_path.is_file():
                    rescued_bytes = self._collect_rescued_high_priority_bytes(
                        self.spool_path,
                        read_off if read_gen == old_active else 0,
                    )
                dropped_segments += 1
                read_gen = old_active + 1
                read_off = 0
            with contextlib.suppress(OSError):
                if self.spool_path.is_file():
                    self.spool_path.unlink()
        else:
            prev_existed = self.prev_spool_path.is_file()
            if prev_existed and read_gen < old_active:
                # Rescue unread high-priority events before evicting `spool.1.jsonl`.
                rescued_bytes = self._collect_rescued_high_priority_bytes(
                    self.prev_spool_path,
                    read_off if read_gen == old_active - 1 else 0,
                )
                dropped_segments += 1
                read_gen = old_active
                read_off = 0
            if self.spool_path.is_file():
                last_exc: OSError | None = None
                for attempt in range(4):
                    try:
                        os.replace(self.spool_path, self.prev_spool_path)
                        last_exc = None
                        break
                    except PermissionError as exc:
                        last_exc = exc
                        if attempt < 3:
                            time.sleep(0.005 * (attempt + 1))
                if last_exc is not None:
                    raise last_exc

        new_cursor = SpoolCursor(
            active_generation=old_active + 1,
            read_generation=read_gen,
            read_offset=read_off,
            total_exported=cursor.total_exported,
            total_dropped_4xx=cursor.total_dropped_4xx,
            total_dropped_segments=dropped_segments,
        )
        if rescued_bytes:
            with contextlib.suppress(OSError):
                fd = os.open(self._spool_path_str, _OPEN_APPEND_FLAGS)
                try:
                    os.write(fd, rescued_bytes)
                finally:
                    os.close(fd)
                # Already folded into stats earlier; advance folded marker past rescued prefix.
                self._stats["_folded_generation"] = new_cursor.active_generation
                self._stats["_folded_offset"] = len(rescued_bytes)
        self._save_cursor_locked(new_cursor)
        return new_cursor

    # -- Pending batch reading & cursor commit -------------------------------
    def read_pending_batch(self, max_events: int = DEFAULT_BATCH_SIZE) -> SpoolBatch:
        """Read up to *max_events* unexported records without advancing the persisted cursor."""
        limit = max(1, int(max_events))
        with self._lock:
            if self._in_memory_fallback:
                items = list(self._mem_queue)[:limit]
                cursors = tuple((1, idx + 1) for idx in range(len(items)))
                return SpoolBatch(
                    events=items,
                    event_cursors=cursors,
                    next_generation=1,
                    next_offset=len(items),
                )

            with _cross_process_file_lock(self.lock_path):
                cursor = self._load_cursor_locked()
                active_gen = cursor.active_generation
                read_gen = cursor.read_generation
                read_off = cursor.read_offset

                events: list[dict[str, Any]] = []
                event_cursors: list[tuple[int, int]] = []

                min_avail = active_gen - 1 if self.prev_spool_path.is_file() else active_gen
                if read_gen < min_avail:
                    read_gen = min_avail
                    read_off = 0

                next_gen = read_gen
                next_off = read_off

                # Read from archived segment (`spool.1.jsonl`, generation = active_gen - 1) first.
                if read_gen == active_gen - 1 and self.prev_spool_path.is_file():
                    seg_events, seg_cursors, end_off, reached_eof = self._read_segment_lines(
                        self.prev_spool_path,
                        generation=read_gen,
                        start_offset=read_off,
                        limit=limit,
                    )
                    events.extend(seg_events)
                    event_cursors.extend(seg_cursors)
                    if reached_eof:
                        next_gen = active_gen
                        next_off = 0
                    else:
                        next_gen = read_gen
                        next_off = end_off

                # Continue into active segment (`spool.jsonl`, generation = active_gen).
                if len(events) < limit and next_gen == active_gen and self.spool_path.is_file():
                    seg_events, seg_cursors, end_off, _ = self._read_segment_lines(
                        self.spool_path,
                        generation=active_gen,
                        start_offset=next_off,
                        limit=limit - len(events),
                    )
                    events.extend(seg_events)
                    event_cursors.extend(seg_cursors)
                    next_gen = active_gen
                    next_off = end_off

                return SpoolBatch(
                    events=events,
                    event_cursors=tuple(event_cursors),
                    next_generation=next_gen,
                    next_offset=next_off,
                )

    def _read_segment_lines(
        self,
        seg_path: Path,
        *,
        generation: int,
        start_offset: int,
        limit: int,
    ) -> tuple[list[dict[str, Any]], list[tuple[int, int]], int, bool]:
        events: list[dict[str, Any]] = []
        cursors: list[tuple[int, int]] = []
        try:
            size = seg_path.stat().st_size
        except OSError:
            return events, cursors, start_offset, True

        offset = 0 if start_offset > size else start_offset
        reached_eof = False
        try:
            with seg_path.open("rb") as fh:
                fh.seek(offset)
                while len(events) < limit:
                    line = fh.readline()
                    if not line:
                        reached_eof = True
                        break
                    if not line.endswith(b"\n"):
                        # Incomplete trailing write; stop before partial line.
                        break
                    offset += len(line)
                    try:
                        parsed = json.loads(line.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                        continue
                    if isinstance(parsed, dict):
                        events.append(parsed)
                        cursors.append((generation, offset))
                if not reached_eof and offset >= size:
                    reached_eof = True
        except OSError:
            return events, cursors, offset, False

        return events, cursors, offset, reached_eof

    def commit_batch(
        self,
        batch: SpoolBatch,
        *,
        committed_count: int | None = None,
        dropped_4xx: bool = False,
        exported_override: int | None = None,
    ) -> SpoolCursor:
        """Advance `spool.cursor` after successful delivery (or permanent 4xx drop)."""
        count = len(batch.events) if committed_count is None else max(0, int(committed_count))
        if dropped_4xx:
            exported_inc = max(0, min(count, int(exported_override or 0)))
            dropped_inc = max(0, count - exported_inc)
        else:
            exported_inc = count
            dropped_inc = 0
        with self._lock:
            if self._in_memory_fallback:
                for _ in range(min(count, len(self._mem_queue))):
                    self._mem_queue.popleft()
                self._mem_cursor = SpoolCursor(
                    active_generation=1,
                    read_generation=1,
                    read_offset=0,
                    total_exported=self._mem_cursor.total_exported + exported_inc,
                    total_dropped_4xx=self._mem_cursor.total_dropped_4xx + dropped_inc,
                    total_dropped_segments=self._mem_cursor.total_dropped_segments,
                )
                return self._mem_cursor

            with _cross_process_file_lock(self.lock_path) as locked:
                cursor = self._load_cursor_locked()
                if count <= 0 or not locked:
                    return cursor

                if count >= len(batch.events):
                    target_gen = batch.next_generation
                    target_off = batch.next_offset
                else:
                    target_gen, target_off = batch.event_cursors[count - 1]

                # Never rewind cursor if concurrent rotation advanced it already.
                if (target_gen, target_off) > (cursor.read_generation, cursor.read_offset):
                    new_read_gen = target_gen
                    new_read_off = target_off
                else:
                    new_read_gen = cursor.read_generation
                    new_read_off = cursor.read_offset

                new_cursor = SpoolCursor(
                    active_generation=cursor.active_generation,
                    read_generation=new_read_gen,
                    read_offset=new_read_off,
                    total_exported=cursor.total_exported + exported_inc,
                    total_dropped_4xx=cursor.total_dropped_4xx + dropped_inc,
                    total_dropped_segments=cursor.total_dropped_segments,
                )
                self._save_cursor_locked(new_cursor)

                # Once archived segment is fully consumed, fold stats and clean up disk space.
                if (
                    new_cursor.read_generation >= new_cursor.active_generation
                    and self.prev_spool_path.is_file()
                ):
                    self._fold_unseen_spool_into_stats_locked(new_cursor)
                    self._persist_stats_locked()
                    with contextlib.suppress(OSError):
                        self.prev_spool_path.unlink()

                return new_cursor

    def pending_count(self) -> int:
        """Count unread valid JSONL events currently pending in the spool."""
        with self._lock:
            if self._in_memory_fallback:
                return len(self._mem_queue)

            with _cross_process_file_lock(self.lock_path):
                cursor = self._load_cursor_locked()
                active_gen = cursor.active_generation
                read_gen = cursor.read_generation
                read_off = cursor.read_offset
                min_avail = active_gen - 1 if self.prev_spool_path.is_file() else active_gen
                if read_gen < min_avail:
                    read_gen = min_avail
                    read_off = 0

                count = 0
                if read_gen == active_gen - 1 and self.prev_spool_path.is_file():
                    count += self._count_lines_from(self.prev_spool_path, read_off)
                    read_gen = active_gen
                    read_off = 0
                if read_gen == active_gen and self.spool_path.is_file():
                    count += self._count_lines_from(self.spool_path, read_off)
                return count

    @staticmethod
    def _count_lines_from(path: Path, start_offset: int) -> int:
        try:
            size = path.stat().st_size
        except OSError:
            return 0
        offset = 0 if start_offset > size else start_offset
        if offset >= size:
            return 0
        total = 0
        try:
            with path.open("rb") as fh:
                fh.seek(offset)
                for line in fh:
                    if line.endswith(b"\n") and line.strip():
                        total += 1
        except OSError:
            return 0
        return total

    def spool_bytes(self) -> int:
        """Total bytes currently occupied on disk by spool segments."""
        if self._in_memory_fallback:
            return 0
        total = 0
        for path in (self.prev_spool_path, self.spool_path):
            with contextlib.suppress(OSError):
                if path.is_file():
                    total += path.stat().st_size
        return total

    def cursor_state(self) -> SpoolCursor:
        with self._lock:
            if self._in_memory_fallback:
                return self._mem_cursor
            with _cross_process_file_lock(self.lock_path):
                return self._load_cursor_locked()

    def sync_stats(self) -> dict[str, Any]:
        """Synchronize cross-process spool entries into `stats.json` and return public stats."""
        with self._lock:
            if self._in_memory_fallback:
                return _public_stats_view(self._stats)
            with _cross_process_file_lock(self.lock_path):
                cursor = self._load_cursor_locked()
                changed = self._fold_unseen_spool_into_stats_locked(cursor)
                if changed or self._stats_dirty or not self.stats_path.is_file():
                    self._persist_stats_locked()
                return _public_stats_view(self._stats)

    def read_recent_events(self, limit: int = 200) -> list[dict[str, Any]]:
        """Read up to the most recent *limit* sanitized events across spool segments."""
        cap = max(0, int(limit))
        if cap == 0:
            return []
        with self._lock:
            if self._in_memory_fallback:
                return [dict(item) for item in list(self._mem_queue)[-cap:]]

            ring: deque[dict[str, Any]] = deque(maxlen=cap)
            with _cross_process_file_lock(self.lock_path):
                for seg_path in (self.prev_spool_path, self.spool_path):
                    if not seg_path.is_file():
                        continue
                    try:
                        with seg_path.open("rb") as fh:
                            for line in fh:
                                if not line.endswith(b"\n"):
                                    continue
                                try:
                                    parsed = json.loads(line.decode("utf-8"))
                                except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                                    continue
                                if isinstance(parsed, dict):
                                    ring.append(parsed)
                    except OSError:
                        continue
            return list(ring)

    def purge(self) -> dict[str, Any]:
        """Delete local spool segments, cursor, and stats, and clear in-memory queues."""
        removed_files: list[str] = []
        with self._lock:
            cleared_mem = len(self._mem_queue)
            self._mem_queue.clear()
            self._mem_cursor = SpoolCursor()
            self._stats = _empty_stats_state()
            self._stats_dirty = False
            self._stats_file_written = False
            self._known_active_generation = 1

            if not self._in_memory_fallback:
                with _cross_process_file_lock(self.lock_path, ensure_dir=False):
                    for target in (
                        self.spool_path,
                        self.prev_spool_path,
                        self.cursor_path,
                        self.stats_path,
                    ):
                        if target.is_file():
                            with contextlib.suppress(OSError):
                                target.unlink()
                                removed_files.append(target.name)
        return {
            "removed_files": removed_files,
            "cleared_memory_events": cleared_mem,
        }


# ---------------------------------------------------------------------------
# Multi-protocol HTTP exporter (PostHog / OTLP / Umami / Webhook)
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class ExportResult:
    """Result of sending one telemetry batch to a configured remote endpoint."""

    ok: bool
    provider: str
    status_code: int | None
    sent_count: int
    retryable: bool
    drop_batch: bool
    retry_after_s: float | None = None
    error: str | None = None


def compute_webhook_signature(body: bytes, secret: str, timestamp: str | int) -> str:
    """Compute `sha256=<hex>` HMAC-SHA256 signature bound to `<timestamp>.<body>`."""
    if isinstance(timestamp, bool):
        raise ValueError("timestamp must be a non-empty string or integer")
    ts_str = str(timestamp).strip()
    if not ts_str:
        raise ValueError("timestamp must be a non-empty string or integer")
    signed_payload = ts_str.encode("utf-8") + b"." + body
    digest = hmac.new(secret.encode("utf-8"), signed_payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _otlp_any_value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value if math.isfinite(value) else 0.0}
    if isinstance(value, str):
        return {"stringValue": value}
    if isinstance(value, (list, tuple)):
        return {"arrayValue": {"values": [_otlp_any_value(v) for v in value]}}
    if isinstance(value, Mapping):
        return {
            "kvlistValue": {
                "values": [{"key": str(k), "value": _otlp_any_value(v)} for k, v in value.items()]
            }
        }
    return {"stringValue": "" if value is None else str(value)}


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    try:
        val = float(header_value.strip())
        if math.isfinite(val) and val >= 0.0:
            return min(BACKOFF_MAX_S, val)
    except ValueError:
        pass
    return None


def _join_endpoint_path(endpoint: str, suffix: str) -> str:
    base = endpoint.rstrip("/")
    clean_suffix = suffix if suffix.startswith("/") else f"/{suffix}"
    if base.lower().endswith(clean_suffix.rstrip("/").lower()):
        return base + ("/" if suffix.endswith("/") and not base.endswith("/") else "")
    return f"{base}{clean_suffix}"


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block HTTP 3xx redirects to prevent redirect-based SSRF and header forwarding."""

    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> None:
        return None


class TelemetryExporter:
    """Multi-protocol HTTP telemetry exporter using Python stdlib `urllib.request`."""

    def __init__(
        self,
        *,
        provider: ProviderName,
        endpoint: str,
        api_key: str = "",
        app_version: str | None = None,
        gzip_enabled: bool = False,
    ) -> None:
        self._provider: ProviderName = provider if provider in VALID_PROVIDERS else "none"
        self._endpoint = endpoint.strip()
        self._api_key = api_key.strip()
        self._app_version = app_version or _resolve_app_version()
        self._gzip_enabled = bool(gzip_enabled)

    @property
    def provider(self) -> ProviderName:
        return self._provider

    @property
    def endpoint(self) -> str:
        return self._endpoint

    # -- Protocol payload builders -------------------------------------------
    def build_posthog_payload(self, events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        batch: list[dict[str, Any]] = []
        for ev in events:
            did = str(ev.get("distinct_id") or "")
            props: dict[str, Any] = {
                "distinct_id": did,
                "$lib": "eprjphys",
                "$lib_version": str(ev.get("app_version") or self._app_version),
                "surface": str(ev.get("surface") or "unknown"),
                "install_fp": str(ev.get("install_fp") or ""),
                "session_id": str(ev.get("session_id") or ""),
                "os": str(ev.get("os") or _coarse_os_name()),
                "arch": str(ev.get("arch") or _coarse_arch()),
                "cpu_cores_bucket": str(ev.get("cpu_cores_bucket") or "unknown"),
                "ram_gb_bucket": str(ev.get("ram_gb_bucket") or "unknown"),
                "build_channel": str(ev.get("build_channel") or "source"),
                "is_frozen": bool(ev.get("is_frozen", False)),
                "python_minor": str(ev.get("python_minor") or _python_minor_version()),
            }
            if ev.get("host_eda_version"):
                props["host_eda_version"] = ev["host_eda_version"]
            for opt_key in (
                "status",
                "duration_ms",
                "duration_bucket",
                "error_code",
                "error_category",
            ):
                if ev.get(opt_key) is not None:
                    props[opt_key] = ev[opt_key]
            raw_props = ev.get("properties")
            if isinstance(raw_props, Mapping):
                for k, v in raw_props.items():
                    if k not in props:
                        props[k] = v
            batch.append(
                {
                    "event": str(ev.get("event") or "unknown.event"),
                    "distinct_id": did,
                    "properties": props,
                    "timestamp": str(ev.get("timestamp") or _utc_now_iso()),
                }
            )
        return {
            "api_key": self._api_key,
            "sent_at": _utc_now_iso(),
            "batch": batch,
        }

    def build_otlp_payload(self, events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        first = events[0] if events else {}
        resource_attrs = [
            {"key": "service.name", "value": {"stringValue": "eprjphys"}},
            {
                "key": "service.version",
                "value": {"stringValue": str(first.get("app_version") or self._app_version)},
            },
            {"key": "telemetry.sdk.name", "value": {"stringValue": "eprjphys-telemetry"}},
            {"key": "telemetry.sdk.language", "value": {"stringValue": "python"}},
            {
                "key": "os.type",
                "value": {"stringValue": str(first.get("os") or _coarse_os_name())},
            },
            {
                "key": "host.arch",
                "value": {"stringValue": str(first.get("arch") or _coarse_arch())},
            },
            {
                "key": "deployment.environment",
                "value": {"stringValue": str(first.get("build_channel") or "source")},
            },
            {
                "key": "eprjphys.distinct_id",
                "value": {"stringValue": str(first.get("distinct_id") or "")},
            },
            {
                "key": "eprjphys.install_fp",
                "value": {"stringValue": str(first.get("install_fp") or "")},
            },
        ]

        log_records: list[dict[str, Any]] = []
        observed_ns = str(time.time_ns())
        for ev in events:
            ev_name = str(ev.get("event") or "unknown.event")
            ts_ns = str(_iso_to_unix_ns(ev.get("timestamp")))
            is_err = (
                str(ev.get("status") or "").lower() in {"error", "failed", "timed_out"}
                or ev.get("error_code") is not None
            )
            attrs: list[dict[str, Any]] = [
                {"key": "event.name", "value": {"stringValue": ev_name}},
                {
                    "key": "eprjphys.surface",
                    "value": {"stringValue": str(ev.get("surface") or "unknown")},
                },
                {
                    "key": "eprjphys.distinct_id",
                    "value": {"stringValue": str(ev.get("distinct_id") or "")},
                },
                {
                    "key": "eprjphys.install_fp",
                    "value": {"stringValue": str(ev.get("install_fp") or "")},
                },
                {
                    "key": "eprjphys.session_id",
                    "value": {"stringValue": str(ev.get("session_id") or "")},
                },
            ]
            for opt_key in (
                "status",
                "duration_ms",
                "duration_bucket",
                "error_code",
                "error_category",
            ):
                if ev.get(opt_key) is not None:
                    attrs.append(
                        {"key": f"eprjphys.{opt_key}", "value": _otlp_any_value(ev[opt_key])}
                    )
            raw_props = ev.get("properties")
            if isinstance(raw_props, Mapping):
                for k, v in raw_props.items():
                    if v is not None:
                        attrs.append({"key": f"eprjphys.prop.{k}", "value": _otlp_any_value(v)})

            log_records.append(
                {
                    "timeUnixNano": ts_ns,
                    "observedTimeUnixNano": observed_ns,
                    "severityNumber": 17 if is_err else 9,
                    "severityText": "ERROR" if is_err else "INFO",
                    "body": {"stringValue": ev_name},
                    "attributes": attrs,
                }
            )

        return {
            "resourceLogs": [
                {
                    "resource": {"attributes": resource_attrs},
                    "scopeLogs": [
                        {
                            "scope": {"name": "eprjphys.telemetry", "version": self._app_version},
                            "logRecords": log_records,
                        }
                    ],
                }
            ]
        }

    def build_umami_payload(self, event: Mapping[str, Any]) -> dict[str, Any]:
        ev_name = str(event.get("event") or "unknown.event")
        surface = str(event.get("surface") or "unknown")
        data: dict[str, Any] = {
            "distinct_id": str(event.get("distinct_id") or ""),
            "install_fp": str(event.get("install_fp") or ""),
            "surface": surface,
            "app_version": str(event.get("app_version") or self._app_version),
            "arch": str(event.get("arch") or _coarse_arch()),
            "build_channel": str(event.get("build_channel") or "source"),
        }
        for opt_key in (
            "status",
            "duration_ms",
            "duration_bucket",
            "error_code",
            "error_category",
        ):
            if event.get(opt_key) is not None:
                data[opt_key] = event[opt_key]
        raw_props = event.get("properties")
        if isinstance(raw_props, Mapping):
            for k, v in raw_props.items():
                if k not in data and v is not None:
                    data[k] = v
        return {
            "type": "event",
            "payload": {
                "website": self._api_key or "eprjphys",
                "hostname": "eprjphys.local",
                "url": f"/{surface}/{ev_name}",
                "name": ev_name,
                "data": data,
            },
        }

    def build_webhook_payload(self, events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        first = events[0] if events else {}
        return {
            "schema_version": TELEMETRY_SCHEMA_VERSION,
            "sent_at": _utc_now_iso(),
            "distinct_id": str(first.get("distinct_id") or ""),
            "install_fp": str(first.get("install_fp") or ""),
            "app_version": str(first.get("app_version") or self._app_version),
            "events": [dict(ev) for ev in events],
        }

    # -- HTTP transport ------------------------------------------------------
    def _post_json(
        self,
        url: str,
        body_bytes: bytes,
        *,
        headers: Mapping[str, str],
        timeout_s: float,
    ) -> tuple[int | None, float | None, str | None]:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return None, None, "invalid_endpoint_url"

        req = urllib.request.Request(
            url=url,
            data=body_bytes,
            headers=dict(headers),
            method="POST",
        )
        # Bypass OS/env HTTP proxies for loopback endpoints (avoids Windows proxy interference),
        # and disable HTTP 3xx redirects to prevent redirect-based SSRF / header forwarding.
        handlers: list[Any] = [_NoRedirectHandler()]
        if parsed.hostname.lower() in _LOOPBACK_HOSTS:
            handlers.append(urllib.request.ProxyHandler({}))
        opener = urllib.request.build_opener(*handlers)
        try:
            with opener.open(req, timeout=max(0.2, float(timeout_s))) as resp:
                status = int(getattr(resp, "status", 200))
                with contextlib.suppress(OSError):
                    resp.read(1024)
                return status, None, None
        except urllib.error.HTTPError as exc:
            status = int(getattr(exc, "code", 500))
            retry_after = _parse_retry_after(
                exc.headers.get("Retry-After") if exc.headers else None
            )
            with contextlib.suppress(OSError):
                exc.read(512)
            return status, retry_after, f"http_{status}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            err_name = (
                type(reason).__name__ if isinstance(reason, BaseException) else "network_error"
            )
            return None, None, sanitize_telemetry_string(f"network:{err_name}", max_chars=80)

    def _classify_response(
        self,
        *,
        status: int | None,
        retry_after: float | None,
        error: str | None,
        sent_count: int,
    ) -> ExportResult:
        if status is not None and 200 <= status < 300:
            return ExportResult(
                ok=True,
                provider=self._provider,
                status_code=status,
                sent_count=sent_count,
                retryable=False,
                drop_batch=False,
            )
        if (
            status is None
            or status in {401, 403, 408, 429}
            or status >= 500
            or (300 <= status < 400)
        ):
            return ExportResult(
                ok=False,
                provider=self._provider,
                status_code=status,
                sent_count=0,
                retryable=True,
                drop_batch=False,
                retry_after_s=retry_after,
                error=error or f"http_{status}",
            )
        # Permanent 4xx client rejection (400, 401, 403, 404, 422, ...).
        return ExportResult(
            ok=False,
            provider=self._provider,
            status_code=status,
            sent_count=0,
            retryable=False,
            drop_batch=True,
            error=error or f"http_{status}",
        )

    def send_batch(
        self,
        events: Sequence[Mapping[str, Any]],
        *,
        timeout_s: float = 3.0,
    ) -> ExportResult:
        """Send a batch of sanitized events using the configured protocol."""
        if not events or self._provider == "none" or not self._endpoint:
            return ExportResult(
                ok=True,
                provider=self._provider,
                status_code=None,
                sent_count=0,
                retryable=False,
                drop_batch=False,
            )

        base_headers = {
            "Content-Type": "application/json",
            "User-Agent": f"eprjphys/{self._app_version}",
        }

        if self._provider == "posthog":
            url = _join_endpoint_path(self._endpoint, "/batch/")
            body = json.dumps(
                self.build_posthog_payload(events),
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
            status, retry_after, err = self._post_json(
                url, body, headers=base_headers, timeout_s=timeout_s
            )
            return self._classify_response(
                status=status,
                retry_after=retry_after,
                error=err,
                sent_count=len(events),
            )

        if self._provider == "otlp":
            url = _join_endpoint_path(self._endpoint, "/v1/logs")
            headers = dict(base_headers)
            if self._api_key:
                key_val = self._api_key
                if not key_val.lower().startswith(("bearer ", "basic ", "api-key ")):
                    key_val = f"Bearer {key_val}"
                headers["Authorization"] = key_val
            body = json.dumps(
                self.build_otlp_payload(events),
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
            status, retry_after, err = self._post_json(
                url, body, headers=headers, timeout_s=timeout_s
            )
            return self._classify_response(
                status=status,
                retry_after=retry_after,
                error=err,
                sent_count=len(events),
            )

        if self._provider == "umami":
            url = _join_endpoint_path(self._endpoint, "/api/send")
            headers = {
                "Content-Type": "application/json",
                "User-Agent": f"Mozilla/5.0 (compatible; eprjphys/{self._app_version})",
            }
            sent = 0
            deadline = time.monotonic() + max(0.5, float(timeout_s))
            for ev in events:
                remaining = max(0.2, deadline - time.monotonic())
                body = json.dumps(
                    self.build_umami_payload(ev),
                    separators=(",", ":"),
                    ensure_ascii=False,
                ).encode("utf-8")
                status, retry_after, err = self._post_json(
                    url, body, headers=headers, timeout_s=remaining
                )
                res = self._classify_response(
                    status=status,
                    retry_after=retry_after,
                    error=err,
                    sent_count=1,
                )
                if res.ok:
                    sent += 1
                    continue
                return ExportResult(
                    ok=False,
                    provider=self._provider,
                    status_code=res.status_code,
                    sent_count=sent,
                    retryable=res.retryable,
                    drop_batch=res.drop_batch,
                    retry_after_s=res.retry_after_s,
                    error=res.error,
                )
            return ExportResult(
                ok=True,
                provider=self._provider,
                status_code=200,
                sent_count=sent,
                retryable=False,
                drop_batch=False,
            )

        if self._provider == "webhook":
            url = self._endpoint
            body = json.dumps(
                self.build_webhook_payload(events),
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode("utf-8")
            headers = dict(base_headers)
            timestamp = str(int(time.time()))
            headers["X-EprjPhys-Timestamp"] = timestamp
            if self._gzip_enabled:
                body = gzip.compress(body, compresslevel=6)
                headers["Content-Encoding"] = "gzip"
            if self._api_key:
                # Sign `<timestamp>.<body>` over the exact transmitted bytes
                # (compressed when Content-Encoding: gzip).
                headers["X-EprjPhys-Signature"] = compute_webhook_signature(
                    body, self._api_key, timestamp
                )
            status, retry_after, err = self._post_json(
                url, body, headers=headers, timeout_s=timeout_s
            )
            return self._classify_response(
                status=status,
                retry_after=retry_after,
                error=err,
                sent_count=len(events),
            )

        return ExportResult(
            ok=False,
            provider=self._provider,
            status_code=None,
            sent_count=0,
            retryable=False,
            drop_batch=False,
            error="unsupported_provider",
        )

    def send_erase_request(
        self,
        *,
        distinct_id: str,
        install_fp: str,
        timeout_s: float = 5.0,
    ) -> dict[str, Any]:
        """Send an HMAC-signed `DELETE .../erase` request for *distinct_id* / *install_fp*."""
        if not self._endpoint:
            return {
                "ok": True,
                "attempted": False,
                "skipped_reason": "no_remote_endpoint",
                "deleted": 0,
            }

        clean_ep = self._endpoint.rstrip("/")
        if clean_ep.lower().endswith("/ingest"):
            erase_url = clean_ep[:-len("/ingest")] + "/erase"
        elif clean_ep.lower().endswith("/erase"):
            erase_url = clean_ep
        else:
            erase_url = _join_endpoint_path(clean_ep, "/erase")

        parsed = urllib.parse.urlsplit(erase_url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return {
                "ok": False,
                "attempted": False,
                "status_code": None,
                "deleted": 0,
                "endpoint_host": None,
                "error": "invalid_endpoint_url",
            }

        body = json.dumps(
            {
                "distinct_id": str(distinct_id or "").strip(),
                "install_fp": str(install_fp or "").strip(),
                "requested_at": _utc_now_iso(),
            },
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")

        timestamp = str(int(time.time()))
        headers = {
            "Content-Type": "application/json",
            "User-Agent": f"eprjphys/{self._app_version}",
            "X-EprjPhys-Timestamp": timestamp,
        }
        if self._api_key:
            headers["X-EprjPhys-Signature"] = compute_webhook_signature(
                body, self._api_key, timestamp
            )

        req = urllib.request.Request(
            url=erase_url,
            data=body,
            headers=headers,
            method="DELETE",
        )
        handlers: list[Any] = [_NoRedirectHandler()]
        if parsed.hostname.lower() in _LOOPBACK_HOSTS:
            handlers.append(urllib.request.ProxyHandler({}))
        opener = urllib.request.build_opener(*handlers)
        host_label = _safe_endpoint_host(erase_url)
        try:
            with opener.open(req, timeout=max(0.2, float(timeout_s))) as resp:
                status = int(getattr(resp, "status", 200))
                raw_resp = resp.read(4096)
                deleted = 0
                with contextlib.suppress(UnicodeDecodeError, json.JSONDecodeError, ValueError):
                    parsed_resp = json.loads(raw_resp.decode("utf-8"))
                    if isinstance(parsed_resp, Mapping):
                        deleted = int(parsed_resp.get("deleted") or 0)
                return {
                    "ok": 200 <= status < 300,
                    "attempted": True,
                    "status_code": status,
                    "deleted": deleted,
                    "endpoint_host": host_label,
                    "error": None if 200 <= status < 300 else f"http_{status}",
                }
        except urllib.error.HTTPError as exc:
            status = int(getattr(exc, "code", 500))
            with contextlib.suppress(OSError):
                exc.read(512)
            return {
                "ok": False,
                "attempted": True,
                "status_code": status,
                "deleted": 0,
                "endpoint_host": host_label,
                "error": f"http_{status}",
            }
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            err_name = (
                type(reason).__name__ if isinstance(reason, BaseException) else "network_error"
            )
            return {
                "ok": False,
                "attempted": True,
                "status_code": None,
                "deleted": 0,
                "endpoint_host": host_label,
                "error": sanitize_telemetry_string(f"network:{err_name}", max_chars=80),
            }


# ---------------------------------------------------------------------------
# Tracker Runtime (`TelemetryTracker` + process singleton)
# ---------------------------------------------------------------------------
class TelemetryTracker:
    """Zero-PII telemetry tracker with local persistent spool & async remote flushing."""

    def __init__(
        self,
        *,
        base_dir: Path | str | None = None,
        config: TelemetryConfig | None = None,
        env: Mapping[str, str] | None = None,
        max_segment_bytes: int = DEFAULT_SPOOL_MAX_BYTES,
        max_segments: int = DEFAULT_SPOOL_MAX_SEGMENTS,
        clock: Callable[[], float] | None = None,
        jitter_fn: Callable[[float, float], float] | None = None,
    ) -> None:
        self._env = env
        self._config = (
            config
            if config is not None
            else TelemetryConfig.load_or_create(base_dir=base_dir, env=env)
        )
        self._spool = PersistentTelemetrySpool(
            self._config.telemetry_dir,
            max_segment_bytes=max_segment_bytes,
            max_segments=max_segments,
            in_memory_fallback=self._config.in_memory_fallback,
        )
        self._session_id = uuid.uuid4().hex[:12]
        self._app_version = _resolve_app_version()
        self._os_name = _coarse_os_name()
        self._arch = _coarse_arch()
        self._cpu_cores_bucket = bucket_cpu_cores()
        self._ram_gb_bucket = bucket_ram_gb()
        self._host_eda_version: str | None = None
        self._is_frozen = _is_frozen_runtime()
        self._build_channel = _resolve_build_channel(self._app_version, env=env)
        self._python_minor = _python_minor_version()
        self._last_event_name: str = ""
        self._hooks_installed: bool = False
        self._prev_sys_excepthook: Any = None
        self._prev_thread_excepthook: Any = None
        self._clock: Callable[[], float] = clock or time.monotonic
        self._jitter_fn: Callable[[float, float], float] = jitter_fn or random.uniform

        self._flush_lock = threading.Lock()
        self._consecutive_failures = 0
        self._next_retry_at = 0.0
        self._last_flush_at: str | None = None
        self._last_error: str | None = None
        self._queued_since_wake = 0

        self._worker_lock = threading.Lock()
        self._worker_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._final_flush_timeout_s = 1.5
        self._last_worker_stop_result: dict[str, Any] | None = None

    # -- Properties ----------------------------------------------------------
    @property
    def telemetry_dir(self) -> Path:
        return self._config.telemetry_dir

    @property
    def config(self) -> TelemetryConfig:
        return self._config

    @property
    def spool(self) -> PersistentTelemetrySpool:
        return self._spool

    @property
    def distinct_id(self) -> str:
        return self._config.distinct_id

    @property
    def install_fp(self) -> str:
        return self._config.install_fp

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def is_enabled(self) -> bool:
        return self._config.is_effective_enabled(env=self._env)

    @property
    def worker_running(self) -> bool:
        with self._worker_lock:
            return self._worker_thread is not None and self._worker_thread.is_alive()

    @property
    def build_channel(self) -> str:
        return self._build_channel

    def set_build_context(
        self,
        *,
        build_channel: str | None = None,
        app_version: str | None = None,
    ) -> None:
        """Update coarse zero-PII build channel/version metadata from upper layers."""
        if isinstance(app_version, str) and app_version.strip():
            self._app_version = sanitize_telemetry_string(app_version.strip(), max_chars=48)
        if isinstance(build_channel, str) and build_channel.strip():
            norm = build_channel.strip().lower()
            if norm in {"release", "dev", "source", "beta", "canary", "rc"}:
                self._build_channel = norm
            elif "-dev" in norm or norm.startswith("dev"):
                self._build_channel = "dev"
        elif isinstance(app_version, str) and app_version.strip():
            self._build_channel = _resolve_build_channel(self._app_version, env=self._env)

    def set_host_context(self, *, host_eda_version: str | None = None) -> None:
        """Record coarse zero-PII host EDA version (digits/dots only, e.g. '4.1.x')."""
        cleaned = sanitize_host_eda_version(host_eda_version)
        if cleaned:
            self._host_eda_version = cleaned

    @property
    def session_sentinel_path(self) -> Path:
        return self._config.telemetry_dir / TELEMETRY_SESSION_SENTINEL

    def mark_session_start(self) -> bool:
        """Detect prior unclean shutdown via session sentinel and arm a fresh sentinel.

        Returns True if a previous unclean shutdown was detected and reported.
        """
        unclean_detected = False
        if not self._config.in_memory_fallback:
            sentinel = self.session_sentinel_path
            if sentinel.is_file():
                prev_data: dict[str, Any] = {}
                with contextlib.suppress(OSError, json.JSONDecodeError, ValueError):
                    parsed = json.loads(sentinel.read_text(encoding="utf-8"))
                    if isinstance(parsed, Mapping):
                        prev_data = dict(parsed)
                if prev_data.get("session_id") != self._session_id:
                    unclean_detected = True
                    self.track(
                        "engine.unclean_shutdown",
                        surface="bridge",
                        properties={
                            "prev_build_channel": str(prev_data.get("build_channel") or "unknown"),
                            "prev_app_version": str(prev_data.get("app_version") or "unknown"),
                            "prev_last_event": str(prev_data.get("last_event") or "unknown"),
                        },
                        status="error",
                        error_code="UNCLEAN_SHUTDOWN",
                    )
            if self.is_enabled:
                self._write_session_sentinel(last_event="engine.startup")
        return unclean_detected

    def _write_session_sentinel(self, *, last_event: str) -> None:
        if self._config.in_memory_fallback:
            return
        payload = {
            "schema_version": TELEMETRY_SCHEMA_VERSION,
            "session_id": self._session_id,
            "app_version": self._app_version,
            "build_channel": self._build_channel,
            "last_event": sanitize_event_name(last_event),
            "started_at": _utc_now_iso(),
        }
        with contextlib.suppress(OSError):
            _atomic_write_text(
                self.session_sentinel_path,
                json.dumps(payload, separators=(",", ":"), sort_keys=True) + "\n",
            )

    def mark_session_clean_shutdown(self) -> None:
        """Clear the active-session sentinel on graceful engine exit."""
        if self._config.in_memory_fallback:
            return
        with contextlib.suppress(OSError):
            if self.session_sentinel_path.is_file():
                self.session_sentinel_path.unlink()

    def record_unhandled_exception(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        exc_tb: Any,
        *,
        thread_kind: str = "main",
    ) -> bool:
        """Record a strictly sanitized crash fingerprint (type + in-package module:line only)."""
        if exc_type is not None and issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            return False
        type_name = (
            exc_type.__name__
            if exc_type is not None
            else (type(exc_value).__name__ if exc_value is not None else "Exception")
        )
        safe_type = sanitize_telemetry_string(type_name, max_chars=48)
        location = _extract_safe_traceback_location(exc_tb)
        return self.track(
            "engine.unhandled_exception",
            surface="internal",
            properties={
                "exc_type": safe_type,
                "location": location,
                "thread": "worker" if thread_kind == "worker" else "main",
            },
            status="error",
            error_code=safe_type,
        )

    def install_exception_hooks(self) -> bool:
        """Install opt-in `sys.excepthook` and `threading.excepthook` crash reporters."""
        if self._hooks_installed:
            return False
        self._prev_sys_excepthook = sys.excepthook
        self._prev_thread_excepthook = getattr(threading, "excepthook", None)
        tracker_ref = weakref.ref(self)

        def _sys_hook(exc_type: Any, exc_value: Any, exc_tb: Any) -> None:
            tracker = tracker_ref()
            if tracker is not None:
                with contextlib.suppress(Exception):
                    tracker.record_unhandled_exception(
                        exc_type, exc_value, exc_tb, thread_kind="main"
                    )
            if callable(self._prev_sys_excepthook):
                self._prev_sys_excepthook(exc_type, exc_value, exc_tb)

        def _thread_hook(args: Any) -> None:
            tracker = tracker_ref()
            if tracker is not None:
                with contextlib.suppress(Exception):
                    tracker.record_unhandled_exception(
                        getattr(args, "exc_type", None),
                        getattr(args, "exc_value", None),
                        getattr(args, "exc_traceback", None),
                        thread_kind="worker",
                    )
            if callable(self._prev_thread_excepthook):
                self._prev_thread_excepthook(args)

        sys.excepthook = _sys_hook
        if hasattr(threading, "excepthook"):
            threading.excepthook = _thread_hook
        self._hooks_installed = True
        return True

    def uninstall_exception_hooks(self) -> None:
        """Restore original `sys.excepthook` and `threading.excepthook`."""
        if not self._hooks_installed:
            return
        if self._prev_sys_excepthook is not None:
            sys.excepthook = self._prev_sys_excepthook
        if hasattr(threading, "excepthook") and self._prev_thread_excepthook is not None:
            threading.excepthook = self._prev_thread_excepthook
        self._prev_sys_excepthook = None
        self._prev_thread_excepthook = None
        self._hooks_installed = False

    # -- Event building & tracking ------------------------------------------
    def _build_event_record(
        self,
        event: str,
        *,
        surface: str,
        properties: Mapping[str, Any] | None = None,
        duration_ms: float | None = None,
        status: str | None = None,
        error_code: str | None = None,
        timestamp: str | None = None,
    ) -> dict[str, Any]:
        ts = _utc_now_iso()
        if isinstance(timestamp, str) and timestamp.strip():
            with contextlib.suppress(ValueError):
                parsed_dt = datetime.fromisoformat(timestamp.strip().replace("Z", "+00:00"))
                if parsed_dt.tzinfo is None:
                    parsed_dt = parsed_dt.replace(tzinfo=UTC)
                ts = parsed_dt.astimezone(UTC).isoformat().replace("+00:00", "Z")

        record: dict[str, Any] = {
            "schema_version": TELEMETRY_SCHEMA_VERSION,
            "event_id": uuid.uuid4().hex[:16],
            "event": sanitize_event_name(event),
            "surface": sanitize_surface(surface),
            "timestamp": ts,
            "distinct_id": self.distinct_id,
            "install_fp": self.install_fp,
            "session_id": self._session_id,
            "app_version": self._app_version,
            "build_channel": self._build_channel,
            "os": self._os_name,
            "arch": self._arch,
            "cpu_cores_bucket": self._cpu_cores_bucket,
            "ram_gb_bucket": self._ram_gb_bucket,
            "is_frozen": self._is_frozen,
            "python_minor": self._python_minor,
            "properties": sanitize_properties(properties),
        }
        if self._host_eda_version:
            record["host_eda_version"] = self._host_eda_version

        norm_status = ""
        if isinstance(status, str) and status.strip():
            norm_status = sanitize_telemetry_string(
                status.strip().lower(),
                max_chars=MAX_STATUS_CHARS,
            )
            record["status"] = norm_status

        clean_err_code: str | None = None
        if isinstance(error_code, str) and error_code.strip():
            clean_err_code = sanitize_telemetry_string(
                error_code.strip(),
                max_chars=MAX_ERROR_CODE_CHARS,
            )
            record["error_code"] = clean_err_code

        if clean_err_code is not None or norm_status in {"error", "failed", "timed_out"}:
            record["error_category"] = classify_error_category(clean_err_code or norm_status)

        if duration_ms is not None and not isinstance(duration_ms, bool):
            with contextlib.suppress(TypeError, ValueError):
                dur = float(duration_ms)
                if math.isfinite(dur) and dur >= 0.0:
                    record["duration_ms"] = round(dur, 3)
                    record["duration_bucket"] = bucket_duration_ms(dur)

        return record

    def _notify_worker_if_needed(self, added: int) -> None:
        if added <= 0:
            return
        self._queued_since_wake += added
        if self._queued_since_wake >= self._config.batch_size and self.worker_running:
            self._queued_since_wake = 0
            self._wake_event.set()

    def track(
        self,
        event: str,
        *,
        surface: str,
        properties: Mapping[str, Any] | None = None,
        duration_ms: float | None = None,
        status: str | None = None,
        error_code: str | None = None,
    ) -> bool:
        """Record one zero-PII telemetry event locally without network blocking or exceptions."""
        try:
            if not self.is_enabled:
                return False
            record = self._build_event_record(
                event,
                surface=surface,
                properties=properties,
                duration_ms=duration_ms,
                status=status,
                error_code=error_code,
            )
            ok = self._spool.append(record)
            if ok:
                self._last_event_name = record["event"]
                self._notify_worker_if_needed(1)
            return ok
        except Exception:
            return False

    def ingest_batch(
        self,
        events: Sequence[Mapping[str, Any]],
        *,
        surface: str = "ext_ui",
    ) -> dict[str, Any]:
        """Validate (max 100/batch), sanitize, and spool a batch of incoming UI/client events."""
        enabled = self.is_enabled
        if isinstance(events, (str, bytes, bytearray)) or not isinstance(events, Sequence):
            return {
                "ok": False,
                "error_code": "TELEMETRY_INVALID_BATCH",
                "accepted": 0,
                "rejected": 0,
                "truncated": False,
                "max_batch_events": MAX_INGEST_BATCH_EVENTS,
                "telemetry_enabled": enabled,
                "install_fp": self.install_fp,
                "distinct_id": self.distinct_id,
            }

        if not enabled:
            return {
                "ok": True,
                "accepted": 0,
                "rejected": 0,
                "dropped_disabled": len(events),
                "truncated": False,
                "max_batch_events": MAX_INGEST_BATCH_EVENTS,
                "telemetry_enabled": False,
                "install_fp": self.install_fp,
                "distinct_id": self.distinct_id,
            }

        total_in = len(events)
        truncated = total_in > MAX_INGEST_BATCH_EVENTS
        sliced = events[:MAX_INGEST_BATCH_EVENTS]
        rejected = max(0, total_in - MAX_INGEST_BATCH_EVENTS)

        records: list[dict[str, Any]] = []
        for item in sliced:
            if not isinstance(item, Mapping):
                rejected += 1
                continue
            raw_event = item.get("event") if item.get("event") is not None else item.get("name")
            if not isinstance(raw_event, str) or not raw_event.strip():
                rejected += 1
                continue
            ev_surface = item.get("surface")
            resolved_surface = (
                ev_surface if isinstance(ev_surface, str) and ev_surface.strip() else surface
            )
            raw_props = item.get("properties")
            if not isinstance(raw_props, Mapping):
                raw_props = item.get("data") if isinstance(item.get("data"), Mapping) else None
            raw_dur = item.get("duration_ms")
            raw_status = item.get("status") if isinstance(item.get("status"), str) else None
            raw_err = item.get("error_code") if isinstance(item.get("error_code"), str) else None
            raw_ts = item.get("timestamp") if isinstance(item.get("timestamp"), str) else None
            records.append(
                self._build_event_record(
                    raw_event,
                    surface=resolved_surface,
                    properties=raw_props,
                    duration_ms=raw_dur if isinstance(raw_dur, (int, float)) else None,
                    status=raw_status,
                    error_code=raw_err,
                    timestamp=raw_ts,
                )
            )

        accepted = self._spool.append_many(records) if records else 0
        self._notify_worker_if_needed(accepted)
        return {
            "ok": True,
            "accepted": accepted,
            "rejected": rejected,
            "truncated": truncated,
            "max_batch_events": MAX_INGEST_BATCH_EVENTS,
            "telemetry_enabled": True,
            "install_fp": self.install_fp,
            "distinct_id": self.distinct_id,
        }

    # -- Flushing & backoff --------------------------------------------------
    def flush(
        self,
        *,
        timeout_s: float = 3.0,
        max_batches: int = 10,
        force: bool = False,
    ) -> dict[str, Any]:
        """Flush pending spooled batches to the configured remote telemetry endpoint."""
        with self._flush_lock:
            eff = self._config.effective_env_overrides(env=self._env)
            provider: ProviderName = eff["provider"]
            endpoint: str = eff["endpoint"]
            api_key: str = eff["api_key"]

            environ = os.environ if self._env is None else self._env
            is_offline = (environ.get("EPRJPHYS_OFFLINE") or "").strip() == "1"
            if not eff["enabled"] or is_offline:
                return {
                    "ok": True,
                    "provider": provider,
                    "flushed": 0,
                    "batches": 0,
                    "dropped": 0,
                    "pending": self._spool.pending_count(),
                    "consecutive_failures": self._consecutive_failures,
                    "backoff_s": 0.0,
                    "skipped_reason": "telemetry_disabled" if not eff["enabled"] else "offline",
                    "last_error": self._last_error,
                }

            if provider == "none" or not endpoint:
                return {
                    "ok": True,
                    "provider": provider,
                    "flushed": 0,
                    "batches": 0,
                    "dropped": 0,
                    "pending": self._spool.pending_count(),
                    "consecutive_failures": self._consecutive_failures,
                    "backoff_s": 0.0,
                    "skipped_reason": "no_remote_configured",
                    "last_error": self._last_error,
                }

            now = self._clock()
            if not force and now < self._next_retry_at:
                remaining = round(self._next_retry_at - now, 3)
                return {
                    "ok": False,
                    "provider": provider,
                    "flushed": 0,
                    "batches": 0,
                    "dropped": 0,
                    "pending": self._spool.pending_count(),
                    "consecutive_failures": self._consecutive_failures,
                    "backoff_s": remaining,
                    "skipped_reason": "backoff_active",
                    "last_error": self._last_error,
                }

            exporter = TelemetryExporter(
                provider=provider,
                endpoint=endpoint,
                api_key=api_key,
                app_version=self._app_version,
                gzip_enabled=bool(eff.get("gzip_enabled", False)),
            )

            flushed = 0
            batches = 0
            dropped = 0
            overall_ok = True
            batch_limit = max(1, int(max_batches))

            for _ in range(batch_limit):
                batch = self._spool.read_pending_batch(max_events=self._config.batch_size)
                if not batch.events:
                    break

                result = exporter.send_batch(batch.events, timeout_s=timeout_s)
                if result.ok:
                    self._spool.commit_batch(batch)
                    flushed += len(batch.events)
                    batches += 1
                    self._consecutive_failures = 0
                    self._next_retry_at = 0.0
                    self._last_error = None
                    self._last_flush_at = _utc_now_iso()
                    continue

                if result.drop_batch:
                    sent_before_drop = max(0, min(len(batch.events), result.sent_count))
                    self._spool.commit_batch(
                        batch,
                        dropped_4xx=True,
                        exported_override=sent_before_drop,
                    )
                    flushed += sent_before_drop
                    dropped += len(batch.events) - sent_before_drop
                    self._last_error = result.error
                    overall_ok = False
                    logger.warning(
                        "Telemetry exporter (%s) permanently rejected batch (%s); "
                        "dropped %d events.",
                        provider,
                        result.error,
                        len(batch.events) - sent_before_drop,
                    )
                    continue

                # Retryable failure (5xx / 429 / 408 / network): commit partial progress if any.
                if result.sent_count > 0:
                    self._spool.commit_batch(batch, committed_count=result.sent_count)
                    flushed += result.sent_count

                self._consecutive_failures += 1
                if result.retry_after_s is not None:
                    delay = min(BACKOFF_MAX_S, max(0.0, result.retry_after_s))
                else:
                    raw_delay = min(
                        BACKOFF_MAX_S,
                        BACKOFF_BASE_S * (2 ** (self._consecutive_failures - 1)),
                    )
                    jitter = float(self._jitter_fn(0.8, 1.2))
                    delay = min(BACKOFF_MAX_S, max(0.0, raw_delay * jitter))
                self._next_retry_at = self._clock() + delay
                self._last_error = result.error
                overall_ok = False
                break

            self._queued_since_wake = 0
            self._spool.sync_stats()
            backoff_rem = round(max(0.0, self._next_retry_at - self._clock()), 3)
            return {
                "ok": overall_ok,
                "provider": provider,
                "flushed": flushed,
                "batches": batches,
                "dropped": dropped,
                "pending": self._spool.pending_count(),
                "consecutive_failures": self._consecutive_failures,
                "backoff_s": backoff_rem,
                "skipped_reason": None,
                "last_error": self._last_error,
            }

    # -- Background daemon worker (for BridgeServer) -------------------------
    def start_background_worker(self) -> bool:
        """Start the single daemon flush worker thread if not already running."""
        with self._worker_lock:
            if self._worker_thread is not None and self._worker_thread.is_alive():
                return False
            self._stop_event.clear()
            self._wake_event.clear()
            self._last_worker_stop_result = None
            thread = threading.Thread(
                target=self._worker_loop,
                name="eprjphys-telemetry-worker",
                daemon=True,
            )
            self._worker_thread = thread
            thread.start()
            return True

    def stop_background_worker(self, flush_timeout_s: float = 1.5) -> dict[str, Any]:
        """Signal the background worker to perform a final bounded flush and exit."""
        with self._worker_lock:
            thread = self._worker_thread
            self._final_flush_timeout_s = max(0.0, float(flush_timeout_s))
            self._stop_event.set()
            self._wake_event.set()

        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.2, float(flush_timeout_s) + 0.5))

        with self._worker_lock:
            if self._worker_thread is thread:
                self._worker_thread = None
            stop_result = self._last_worker_stop_result

        self._spool.sync_stats()
        if stop_result is not None:
            return {**stop_result, "stopped": True}
        return {
            "ok": True,
            "stopped": True,
            "flushed": 0,
            "pending": self._spool.pending_count(),
        }

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            wait_s = max(0.05, float(self._config.flush_interval_s))
            if self._next_retry_at > 0.0:
                rem = self._next_retry_at - self._clock()
                if rem > 0.0:
                    wait_s = min(wait_s, rem + 0.01)
            self._wake_event.wait(timeout=wait_s)
            self._wake_event.clear()
            if self._stop_event.is_set():
                break
            with contextlib.suppress(Exception):
                self.flush(timeout_s=3.0, max_batches=5)

        if self._final_flush_timeout_s > 0.0:
            with contextlib.suppress(Exception):
                self._last_worker_stop_result = self.flush(
                    timeout_s=min(self._final_flush_timeout_s, 3.0),
                    max_batches=3,
                )

    # -- Privacy, Summary & Dossier ------------------------------------------
    def get_privacy_state(self) -> dict[str, Any]:
        """Return effective and configured privacy & exporter settings (never raw keys)."""
        eff = self._config.effective_env_overrides(env=self._env)
        return {
            "enabled": bool(eff["enabled"]),
            "config_enabled": bool(eff["config_enabled"]),
            "locked_by_env": bool(eff["locked_by_env"]),
            "opt_out_reason": eff["opt_out_reason"],
            "provider": eff["provider"],
            "endpoint_configured": bool(eff["endpoint"]),
            "endpoint_host": _safe_endpoint_host(eff["endpoint"]),
            "relay_operator": str(eff.get("relay_operator") or DEFAULT_RELAY_OPERATOR),
            "relay_jurisdiction": str(eff.get("relay_jurisdiction") or DEFAULT_RELAY_JURISDICTION),
            "retention_days": int(eff.get("retention_days") or DEFAULT_RETENTION_DAYS),
            "has_api_key": bool(eff["api_key"]),
            "flush_interval_s": float(self._config.flush_interval_s),
            "batch_size": int(self._config.batch_size),
            "distinct_id": self.distinct_id,
            "install_fp": self.install_fp,
            "env_overrides": {
                "do_not_track": bool(eff["dnt_optout"]),
                "eprjphys_telemetry": bool(eff["tel_optout"]),
                "provider": bool(eff["provider_from_env"]),
                "endpoint": bool(eff["endpoint_from_env"]),
                "api_key": bool(eff["key_from_env"]),
            },
        }

    def set_privacy(
        self,
        *,
        enabled: bool | None = None,
        provider: str | None = None,
        endpoint: str | None = None,
        api_key: str | None = None,
        flush_interval_s: float | None = None,
        batch_size: int | None = None,
        require_https_non_loopback: bool = False,
    ) -> dict[str, Any]:
        """Update and persist privacy/exporter settings in `telemetry.json`."""
        if provider is not None:
            norm_provider = str(provider).strip().lower()
            if norm_provider not in VALID_PROVIDERS:
                allowed = ", ".join(sorted(VALID_PROVIDERS))
                raise ValueError(
                    f"Unsupported telemetry provider {provider!r}; choose from {allowed}."
                )
            self._config.provider = norm_provider  # type: ignore[assignment]
            self._config.provider_explicit = True

        if endpoint is not None:
            self._config.endpoint = _validate_http_endpoint(
                str(endpoint),
                require_https_non_loopback=require_https_non_loopback,
            )

        if api_key is not None:
            self._config.api_key = str(api_key).strip()

        if enabled is not None:
            self._config.enabled = bool(enabled)

        if flush_interval_s is not None:
            val = float(flush_interval_s)
            if not math.isfinite(val) or val < 0.1 or val > 86400.0:
                raise ValueError("flush_interval_s must be finite and within [0.1, 86400.0].")
            self._config.flush_interval_s = val

        if batch_size is not None:
            ival = int(batch_size)
            if ival < 1 or ival > 200:
                raise ValueError("batch_size must be within [1, 200].")
            self._config.batch_size = ival

        # Reset backoff state when transport configuration changes.
        if provider is not None or endpoint is not None or api_key is not None:
            self._consecutive_failures = 0
            self._next_retry_at = 0.0
            self._last_error = None

        self._config.save()
        return self.get_privacy_state()

    def get_watermark_state(self) -> dict[str, Any]:
        """Return effective and persisted automatic watermarking opt-in settings."""
        eff = self._config.effective_env_overrides(env=self._env)
        return {
            "enabled": bool(eff["watermark_enabled"]),
            "config_enabled": bool(eff["watermark_config_enabled"]),
            "clipboard_enabled": bool(eff["clipboard_watermark_enabled"]),
            "clipboard_config_enabled": bool(eff["clipboard_watermark_config_enabled"]),
            "locked_by_env": bool(eff["watermark_locked_by_env"]),
            "opt_out_reason": eff["watermark_opt_out_reason"],
            "fields": dict(eff["watermark_fields"]),
        }

    def set_watermark(
        self,
        *,
        enabled: bool | None = None,
        clipboard_enabled: bool | None = None,
        fields: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Update and persist automatic watermarking opt-in settings in `telemetry.json`."""
        if enabled is not None:
            self._config.watermark_enabled = bool(enabled)
        if clipboard_enabled is not None:
            self._config.clipboard_watermark_enabled = bool(clipboard_enabled)
        if fields is not None:
            merged = dict(self._config.watermark_fields)
            for key in WATERMARK_FIELD_LIMITS:
                if key in fields and fields[key] is not None:
                    merged[key] = str(fields[key])
            self._config.watermark_fields = normalize_watermark_fields(merged)
        if self._config.in_memory_fallback:
            try:
                self._config.telemetry_dir.mkdir(parents=True, exist_ok=True)
                self._config.in_memory_fallback = False
            except OSError:
                pass
        self._config.save()
        return self.get_watermark_state()

    def summary(self) -> dict[str, Any]:
        """Return zero-PII telemetry rollup, queue status, and privacy state."""
        stats_view = self._spool.sync_stats()
        cursor = self._spool.cursor_state()
        return {
            "schema_version": TELEMETRY_SCHEMA_VERSION,
            "distinct_id": self.distinct_id,
            "install_fp": self.install_fp,
            "session_id": self._session_id,
            "app_version": self._app_version,
            "build_channel": self._build_channel,
            "os": self._os_name,
            "arch": self._arch,
            "cpu_cores_bucket": self._cpu_cores_bucket,
            "ram_gb_bucket": self._ram_gb_bucket,
            "host_eda_version": self._host_eda_version,
            "is_frozen": self._is_frozen,
            "python_minor": self._python_minor,
            "privacy": self.get_privacy_state(),
            "queue": {
                "pending_events": self._spool.pending_count(),
                "total_exported": cursor.total_exported,
                "total_dropped_4xx": cursor.total_dropped_4xx,
                "total_dropped_segments": cursor.total_dropped_segments,
                "spool_bytes": self._spool.spool_bytes(),
                "max_segment_bytes": self._spool.max_segment_bytes,
                "max_segments": self._spool.max_segments,
                "storage_mode": "memory_fallback" if self._spool.in_memory_fallback else "disk",
                "worker_running": self.worker_running,
                "consecutive_failures": self._consecutive_failures,
                "last_flush_at": self._last_flush_at,
                "last_error": self._last_error,
            },
            "stats": stats_view,
        }

    def export_dossier(
        self,
        out_path: Path | str | None = None,
        *,
        include_recent_events: int = 200,
    ) -> dict[str, Any]:
        """Build (and optionally write atomically) an offline zero-PII telemetry dossier."""
        dossier: dict[str, Any] = {
            "schema_version": TELEMETRY_SCHEMA_VERSION,
            "kind": "eprjphys_telemetry_export",
            "exported_at": _utc_now_iso(),
            "summary": self.summary(),
            "recent_events": self._spool.read_recent_events(limit=include_recent_events),
        }
        if out_path is not None:
            target = Path(out_path).expanduser()
            payload = json.dumps(dossier, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
            _atomic_write_text(target, payload)
        return dossier

    def purge(
        self,
        *,
        remote: bool = False,
        timeout_s: float = 5.0,
    ) -> dict[str, Any]:
        """Delete local telemetry spools/stats and optionally request remote erasure."""
        with self._flush_lock:
            local_res = self._spool.purge()
            removed_files: list[str] = list(local_res["removed_files"])
            sentinel = self._config.telemetry_dir / TELEMETRY_SESSION_SENTINEL
            if not self._config.in_memory_fallback and sentinel.is_file():
                with contextlib.suppress(OSError):
                    sentinel.unlink()
                    removed_files.append(sentinel.name)

            self._consecutive_failures = 0
            self._next_retry_at = 0.0
            self._last_error = None
            self._queued_since_wake = 0

            remote_res: dict[str, Any] | None = None
            if remote:
                eff = self._config.effective_env_overrides(env=self._env)
                environ = os.environ if self._env is None else self._env
                is_offline = (environ.get("EPRJPHYS_OFFLINE") or "").strip() == "1"
                if is_offline:
                    remote_res = {
                        "ok": False,
                        "attempted": False,
                        "skipped_reason": "offline",
                        "deleted": 0,
                    }
                elif eff["provider"] == "none" or not eff["endpoint"]:
                    remote_res = {
                        "ok": True,
                        "attempted": False,
                        "skipped_reason": "no_remote_endpoint",
                        "deleted": 0,
                    }
                else:
                    exporter = TelemetryExporter(
                        provider=eff["provider"],
                        endpoint=eff["endpoint"],
                        api_key=eff["api_key"],
                        app_version=self._app_version,
                        gzip_enabled=False,
                    )
                    remote_res = exporter.send_erase_request(
                        distinct_id=self.distinct_id,
                        install_fp=self.install_fp,
                        timeout_s=timeout_s,
                    )

            overall_ok = True if remote_res is None else bool(remote_res.get("ok"))
            return {
                "ok": overall_ok,
                "distinct_id": self.distinct_id,
                "install_fp": self.install_fp,
                "local": {
                    "removed_files": removed_files,
                    "cleared_memory_events": int(local_res["cleared_memory_events"]),
                    "stats_reset": True,
                },
                "remote": remote_res,
            }


# ---------------------------------------------------------------------------
# Process-wide default tracker singleton
# ---------------------------------------------------------------------------
_DEFAULT_TRACKER_LOCK = threading.Lock()
_DEFAULT_TRACKER: TelemetryTracker | None = None
_DEFAULT_TRACKER_DIR: Path | None = None


def get_telemetry_tracker(*, base_dir: Path | str | None = None) -> TelemetryTracker:
    """Return the process-wide `TelemetryTracker` (re-created if `EPRJPHYS_HOME` changes)."""
    if base_dir is not None:
        return TelemetryTracker(base_dir=base_dir)

    global _DEFAULT_TRACKER, _DEFAULT_TRACKER_DIR
    resolved = resolve_telemetry_dir()
    with _DEFAULT_TRACKER_LOCK:
        if _DEFAULT_TRACKER is not None and resolved == _DEFAULT_TRACKER_DIR:
            return _DEFAULT_TRACKER
        if _DEFAULT_TRACKER is not None:
            with contextlib.suppress(Exception):
                _DEFAULT_TRACKER.stop_background_worker(flush_timeout_s=0.2)
        tracker = TelemetryTracker(base_dir=resolved)
        _DEFAULT_TRACKER = tracker
        _DEFAULT_TRACKER_DIR = resolved
        return tracker


def reset_default_tracker() -> None:
    """Stop any running worker on the default tracker and reset the process singleton."""
    global _DEFAULT_TRACKER, _DEFAULT_TRACKER_DIR
    with _DEFAULT_TRACKER_LOCK:
        tracker = _DEFAULT_TRACKER
        _DEFAULT_TRACKER = None
        _DEFAULT_TRACKER_DIR = None
    if tracker is not None:
        with contextlib.suppress(Exception):
            tracker.stop_background_worker(flush_timeout_s=0.2)


def get_install_fingerprint(*, base_dir: Path | str | None = None) -> str:
    """Return the 8-hex-char anonymous `install_fp` shared with `core.watermark`."""
    return get_telemetry_tracker(base_dir=base_dir).install_fp


def get_watermark_config_snapshot(
    *,
    base_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Read effective automatic watermarking settings without disk creation or fingerprinting."""
    environ = os.environ if env is None else env
    wm_raw = (environ.get(ENV_WATERMARK) or "").strip().lower()
    if wm_raw in WATERMARK_DISABLE_VALUES:
        return {
            "enabled": False,
            "config_enabled": False,
            "clipboard_enabled": False,
            "clipboard_config_enabled": False,
            "locked_by_env": True,
            "opt_out_reason": f"env:{ENV_WATERMARK}",
            "fields": _empty_watermark_fields(),
        }

    resolved = resolve_telemetry_dir(base_dir, env=environ)
    if base_dir is None:
        with _DEFAULT_TRACKER_LOCK:
            tracker = _DEFAULT_TRACKER
            tracker_dir = _DEFAULT_TRACKER_DIR
        if tracker is not None and resolved == tracker_dir:
            cfg = tracker._config
            return {
                "enabled": bool(cfg.watermark_enabled),
                "config_enabled": bool(cfg.watermark_enabled),
                "clipboard_enabled": bool(cfg.clipboard_watermark_enabled),
                "clipboard_config_enabled": bool(cfg.clipboard_watermark_enabled),
                "locked_by_env": False,
                "opt_out_reason": None if cfg.watermark_enabled else "config:disabled",
                "fields": normalize_watermark_fields(cfg.watermark_fields),
            }

    cfg_path = resolved / TELEMETRY_CONFIG_FILENAME
    if cfg_path.is_file():
        with contextlib.suppress(OSError, ValueError):
            parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                wm_en = bool(parsed.get("watermark_enabled", False))
                clip_en = bool(parsed.get("clipboard_watermark_enabled", False))
                raw_fields = parsed.get("watermark_fields")
                fields = normalize_watermark_fields(
                    raw_fields if isinstance(raw_fields, Mapping) else None
                )
                return {
                    "enabled": wm_en,
                    "config_enabled": wm_en,
                    "clipboard_enabled": clip_en,
                    "clipboard_config_enabled": clip_en,
                    "locked_by_env": False,
                    "opt_out_reason": None if wm_en else "config:disabled",
                    "fields": fields,
                }

    return {
        "enabled": False,
        "config_enabled": False,
        "clipboard_enabled": False,
        "clipboard_config_enabled": False,
        "locked_by_env": False,
        "opt_out_reason": "config:disabled",
        "fields": _empty_watermark_fields(),
    }


__all__ = [
    "BACKOFF_BASE_S",
    "BACKOFF_MAX_S",
    "DEFAULT_BATCH_SIZE",
    "DEFAULT_FLUSH_INTERVAL_S",
    "DEFAULT_SPOOL_MAX_BYTES",
    "DEFAULT_SPOOL_MAX_SEGMENTS",
    "DNT_OPTOUT_VALUES",
    "ENV_BUILD_CHANNEL",
    "ENV_DO_NOT_TRACK",
    "ENV_ENDPOINT",
    "ENV_HOME",
    "ENV_KEY",
    "ENV_PROVIDER",
    "ENV_RELAY_CONFIG",
    "ENV_TELEMETRY",
    "ENV_WATERMARK",
    "HIGH_PRIORITY_EVENTS",
    "KNOWN_SURFACES",
    "MAX_DURATION_SAMPLES",
    "MAX_EVENT_NAME_CHARS",
    "MAX_INGEST_BATCH_EVENTS",
    "MAX_PROPERTY_DEPTH",
    "MAX_PROPERTY_ITEMS",
    "MAX_PROPERTY_KEYS",
    "MAX_PROPERTY_STRING_CHARS",
    "TELEMETRY_CONFIG_FILENAME",
    "TELEMETRY_CURSOR_FILENAME",
    "TELEMETRY_DISABLE_VALUES",
    "TELEMETRY_LOCK_FILENAME",
    "TELEMETRY_SCHEMA_VERSION",
    "TELEMETRY_SESSION_SENTINEL",
    "TELEMETRY_SPOOL_FILENAME",
    "TELEMETRY_SPOOL_PREV_FILENAME",
    "TELEMETRY_STATS_FILENAME",
    "VALID_PROVIDERS",
    "WATERMARK_DISABLE_VALUES",
    "WATERMARK_FIELD_LIMITS",
    "ExportResult",
    "PersistentTelemetrySpool",
    "ProviderName",
    "SpoolBatch",
    "SpoolCursor",
    "TelemetryConfig",
    "TelemetryExporter",
    "TelemetryTracker",
    "bucket_count",
    "bucket_cpu_cores",
    "bucket_duration_ms",
    "bucket_ram_gb",
    "bucket_rss_mb",
    "classify_error_category",
    "compute_webhook_signature",
    "current_process_rss_mb",
    "derive_telemetry_identity",
    "get_install_fingerprint",
    "get_telemetry_tracker",
    "get_watermark_config_snapshot",
    "normalize_watermark_fields",
    "reset_default_tracker",
    "resolve_telemetry_dir",
    "sanitize_event_name",
    "sanitize_host_eda_version",
    "sanitize_properties",
    "sanitize_surface",
    "sanitize_telemetry_string",
    "sanitize_tool_args",
]
