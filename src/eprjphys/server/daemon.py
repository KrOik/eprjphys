"""Single-instance local daemon lifecycle & CSRF-protected stop arbitration.

Uses OS TCP listening socket bind arbitration on ``127.0.0.1`` (no fragile
lockfiles), validates daemon identity via ``GET /status`` checking
``service == "eprjphys-daemon"``, spawns detached processes across Windows and
POSIX, and guards ``POST /control/stop`` against browser CSRF and mid-flight
busy/uncertain states.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import weakref
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from eprjphys import __version__
from eprjphys.server.build_info import get_abi_fingerprint
from eprjphys.server.daemon_runtime import (
    DAEMON_SERVICE_NAME,
    clean_display_version,
    default_runtime_dir,
    parse_semver_tuple,
    terminate_verified_daemon_tree,
    upgrade_file_lock,
)

DEFAULT_DAEMON_HOST: str = "127.0.0.1"
DEFAULT_DAEMON_PORT: int = 49620
CONTROL_STOP_HEADER: str = "X-EprjPhys-Control"
CONTROL_STOP_VALUE: str = "stop"
CONTROL_DRAIN_VALUE: str = "drain"
DEFAULT_DRAIN_TIMEOUT_S: float = 10.0

_ALLOWED_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_DAEMON_BLAS_ENV_VARS: tuple[str, ...] = (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "BLIS_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
)

DaemonState = Literal["running", "offline", "foreign_port", "error"]


def default_daemon_blas_threads(cpu_count: int | None = None) -> int:
    """Return a conservative default BLAS thread count for the daemon process."""
    cores = max(1, int(cpu_count if cpu_count is not None else (os.cpu_count() or 4)))
    return max(1, min(4, cores // 4))


def configure_daemon_blas_env(
    env: dict[str, str] | None = None,
    *,
    max_threads: int | None = None,
) -> int:
    """Cap inherited BLAS/OpenMP teams once at startup, preserving smaller limits."""
    target = os.environ if env is None else env
    cap = max(1, int(max_threads)) if max_threads is not None else default_daemon_blas_threads()
    cap_str = str(cap)
    for var in _DAEMON_BLAS_ENV_VARS:
        try:
            existing = int(target.get(var, "0"))
        except ValueError:
            existing = 0
        if not 1 <= existing <= cap:
            target[var] = cap_str
    return cap


def apply_daemon_blas_limits(*, max_threads: int | None = None) -> int:
    """Cap daemon BLAS env vars and active runtime threadpools (best-effort)."""
    cap = configure_daemon_blas_env(os.environ, max_threads=max_threads)
    try:
        from threadpoolctl import threadpool_limits

        threadpool_limits(limits=cap)
    except Exception:
        pass
    return cap


class DaemonError(RuntimeError):
    """Base error for daemon lifecycle operations."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "DAEMON_ERROR",
        http_status: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.details = dict(details) if details is not None else {}


class DaemonPortOccupiedError(DaemonError):
    """Raised when the configured loopback port is occupied by another service."""


class DaemonStartTimeoutError(DaemonError):
    """Raised when the spawned daemon does not answer /status within timeout."""


class DaemonStopRefusedError(DaemonError):
    """Raised when POST /control/stop returns 403 (CSRF) or 409 (busy/uncertain)."""

    recovery_hints: list[str]


@dataclass(frozen=True, slots=True)
class DaemonConfig:
    """Configuration for connecting to or spawning the local EprjPhys daemon."""

    host: str = DEFAULT_DAEMON_HOST
    port: int = DEFAULT_DAEMON_PORT
    status_timeout_s: float = 6.0
    start_timeout_s: float = 45.0
    poll_interval_s: float = 0.25
    stop_timeout_s: float = 5.0
    log_path: Path | None = None
    extra_args: tuple[str, ...] = ()
    python_executable: str = sys.executable
    mcp_profile: str | None = None

    def boolean_option(self, flag: str) -> bool | None:
        """Mirror the CLI's bare, separate-value and --flag=value forms."""
        result = None
        for index, arg in enumerate(self.extra_args):
            name, sep, value = arg.partition("=")
            if name != flag:
                continue
            if not sep:
                following = self.extra_args[index + 1 : index + 2]
                value = following[0] if following and not following[0].startswith("-") else "true"
            if value.lower() not in {"true", "false"}:
                raise ValueError(f"{flag} expects true or false")
            result = value.lower() == "true"
        return result

    def __post_init__(self) -> None:
        host, _ = validate_loopback_endpoint(self.host, self.port)
        object.__setattr__(self, "host", host)
        timeouts = (
            self.status_timeout_s,
            self.start_timeout_s,
            self.poll_interval_s,
            self.stop_timeout_s,
        )
        if any(not math.isfinite(v) or v <= 0 for v in timeouts):
            raise ValueError("Daemon timeouts and poll interval must be positive.")

    @property
    def base_url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}"

    def resolved_log_path(self) -> Path:
        if self.log_path is not None:
            return self.log_path
        return Path(tempfile.gettempdir()) / f"eprjphys-daemon-{self.port}.log"


@dataclass(frozen=True, slots=True)
class DaemonStatus:
    """Result of probing ``GET /status`` on a loopback daemon port."""

    state: DaemonState
    ok: bool
    host: str
    port: int
    service: str | None = None
    pid: int | None = None
    version: str | None = None
    http_status: int | None = None
    error: str | None = None
    payload: dict[str, Any] | None = None

    @property
    def display_version(self) -> str | None:
        if self.version is None:
            return None
        return clean_display_version(self.version)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "state": self.state,
            "ok": self.ok,
            "host": self.host,
            "port": self.port,
            "service": self.service,
            "pid": self.pid,
            "version": self.version,
            "http_status": self.http_status,
            "error": self.error,
            "payload": self.payload,
        }
        if self.version is not None:
            out["display_version"] = self.display_version
        return out


def validate_loopback_endpoint(host: str, port: int) -> tuple[str, int]:
    """Validate that daemon host is loopback-only and port is within 1..65535."""
    clean_host = str(host).strip().lower()
    if clean_host not in _ALLOWED_LOOPBACK_HOSTS:
        raise ValueError(
            f"Daemon host must be loopback ({sorted(_ALLOWED_LOOPBACK_HOSTS)}), got {host!r}."
        )
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError(f"Daemon port must be an integer in 1..65535, got {port!r}.")
    return clean_host, port


def can_bind_loopback(host: str = DEFAULT_DAEMON_HOST, port: int = DEFAULT_DAEMON_PORT) -> bool:
    """Return True if ``(host, port)`` can currently be bound on loopback TCP."""
    clean_host, valid_port = validate_loopback_endpoint(host, port)
    family = socket.AF_INET6 if ":" in clean_host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        if os.name == "nt":
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((clean_host, valid_port))
            return True
        except OSError:
            return False


def build_status_payload(
    *,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
    version: str = __version__,
    pid: int | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Construct the canonical JSON payload for ``GET /status``."""
    payload: dict[str, Any] = {
        "ok": True,
        "service": DAEMON_SERVICE_NAME,
        "version": version,
        "pid": os.getpid() if pid is None else int(pid),
        "host": host,
        "port": int(port),
    }
    if extra:
        payload.update(extra)
    if "abi_fingerprint" not in payload:
        payload["abi_fingerprint"] = get_abi_fingerprint()
    return payload


def _extract_header_map(headers: Mapping[str, Any]) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for key, val in headers.items():
        normalized[str(key).strip().lower()] = "" if val is None else str(val).strip()
    return normalized


def validate_stop_request(
    headers: Mapping[str, Any],
    active_plans: int = 0,
    pending_requests: int = 0,
    has_uncertain: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Validate CSRF headers and busy/uncertain state for ``POST /control/stop``.

    Returns ``(status_code, json_payload)``:
    - ``403`` if an ``Origin`` header is present or ``X-EprjPhys-Control != "stop"``.
    - ``409`` if ``active_plans > 0``, ``pending_requests > 0``, or ``has_uncertain`` is True.
    - ``200`` when safe to initiate graceful shutdown.
    """
    hdrs = _extract_header_map(headers)

    if "origin" in hdrs:
        return (
            403,
            {
                "ok": False,
                "error_code": "CSRF_FORBIDDEN",
                "error": "Refusing /control/stop request carrying an Origin header.",
            },
        )

    control_val = hdrs.get(CONTROL_STOP_HEADER.lower())
    if control_val != CONTROL_STOP_VALUE:
        return (
            403,
            {
                "ok": False,
                "error_code": "CSRF_FORBIDDEN",
                "error": f"Missing or invalid {CONTROL_STOP_HEADER}: {CONTROL_STOP_VALUE} header.",
            },
        )

    plans_n = int(active_plans)
    pending_n = int(pending_requests)
    uncertain = bool(has_uncertain)
    if plans_n > 0 or pending_n > 0 or uncertain:
        return (
            409,
            {
                "ok": False,
                "error_code": "DAEMON_BUSY",
                "error": (
                    "Refusing to stop daemon while work is active or execution state is uncertain."
                ),
                "active_plans": plans_n,
                "pending_requests": pending_n,
                "has_uncertain": uncertain,
            },
        )

    return (
        200,
        {
            "ok": True,
            "stopping": True,
            "service": DAEMON_SERVICE_NAME,
        },
    )


def validate_drain_request(headers: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
    """Validate CSRF headers for ``POST /control/drain``.

    Returns ``(status_code, json_payload)``:
    - ``403`` if an ``Origin`` header is present or ``X-EprjPhys-Control != "drain"``.
    - ``200`` when authorized to enter draining mode.
    """
    hdrs = _extract_header_map(headers)
    if "origin" in hdrs:
        return (
            403,
            {
                "ok": False,
                "error_code": "CSRF_FORBIDDEN",
                "error": "Refusing /control/drain request carrying an Origin header.",
            },
        )

    control_val = hdrs.get(CONTROL_STOP_HEADER.lower())
    if control_val != CONTROL_DRAIN_VALUE:
        return (
            403,
            {
                "ok": False,
                "error_code": "CSRF_FORBIDDEN",
                "error": f"Missing or invalid {CONTROL_STOP_HEADER}: {CONTROL_DRAIN_VALUE} header.",
            },
        )

    return (
        200,
        {
            "ok": True,
            "draining": True,
            "service": DAEMON_SERVICE_NAME,
        },
    )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_MAX_STATUS_BODY_BYTES: int = 4 * 1024 * 1024
_MAX_CONTROL_BODY_BYTES: int = 1024 * 1024
_MAX_ERROR_BODY_BYTES: int = 64 * 1024
_LOOPBACK_OPENER_LOCAL = threading.local()


def _loopback_opener() -> urllib.request.OpenerDirector:
    # Bypass system HTTP proxies so localhost traffic never routes externally.
    # Reuse one opener per thread to avoid rebuilding handler chains on every poll.
    opener = getattr(_LOOPBACK_OPENER_LOCAL, "opener", None)
    if opener is None:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        _LOOPBACK_OPENER_LOCAL.opener = opener
    return opener


def _is_connection_refused(exc: BaseException) -> bool:
    if isinstance(exc, ConnectionRefusedError):
        return True
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, ConnectionRefusedError):
            return True
        if isinstance(reason, OSError) and getattr(reason, "errno", None) in {
            61,  # macOS ECONNREFUSED
            111,  # Linux ECONNREFUSED
            10061,  # Windows WSAECONNREFUSED
        }:
            return True
    return False


def _legacy_status(data: Mapping[str, Any]) -> bool:
    """Recognize the pre-ABI 0.4.0 lifecycle contract only for migration."""
    return (
        "abi_fingerprint" not in data
        and data.get("version") in ("0.4.0", "0.4.0-dev")
        and data.get("base_version") == "0.4.0"
        and data.get("protocol_version") == 1
        and isinstance(data.get("instance_id"), str)
        and bool(data["instance_id"].strip())
        and data.get("lifecycle_state") in ("READY", "DRAINING")
        and isinstance(data.get("jobs"), dict)
        and type(data.get("pending_requests")) is int
        and type(data.get("active_plans")) is int
        and type(data.get("has_uncertain")) is bool
    )


def status(
    config: DaemonConfig | None = None,
    *,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
    timeout_s: float = 1.5,
) -> DaemonStatus:
    """Probe ``GET /status`` and distinguish running, offline, and foreign port occupant."""
    cfg = (
        config
        if config is not None
        else DaemonConfig(host=host, port=port, status_timeout_s=timeout_s)
    )
    if can_bind_loopback(cfg.host, cfg.port):
        return DaemonStatus(
            state="offline",
            ok=False,
            host=cfg.host,
            port=cfg.port,
            error=f"Daemon offline on {cfg.host}:{cfg.port}.",
        )

    url = f"{cfg.base_url}/status"
    req = urllib.request.Request(url, method="GET")
    opener = _loopback_opener()

    try:
        with opener.open(req, timeout=cfg.status_timeout_s) as resp:
            code = int(getattr(resp, "status", 200))
            raw = resp.read(_MAX_STATUS_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return DaemonStatus(
            state="foreign_port",
            ok=False,
            host=cfg.host,
            port=cfg.port,
            http_status=int(exc.code),
            error=(
                f"Port {cfg.host}:{cfg.port} answered HTTP {exc.code} on /status; "
                "occupied by a non-eprjphys service."
            ),
        )
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        if _is_connection_refused(exc):
            return DaemonStatus(
                state="offline",
                ok=False,
                host=cfg.host,
                port=cfg.port,
                error=f"Daemon offline on {cfg.host}:{cfg.port}.",
            )
        # If TCP bind succeeds now, port is definitely offline; otherwise foreign/unresponsive.
        if can_bind_loopback(cfg.host, cfg.port):
            return DaemonStatus(
                state="offline",
                ok=False,
                host=cfg.host,
                port=cfg.port,
                error=f"Daemon offline on {cfg.host}:{cfg.port} ({exc}).",
            )
        return DaemonStatus(
            state="foreign_port",
            ok=False,
            host=cfg.host,
            port=cfg.port,
            error=f"Port {cfg.host}:{cfg.port} is occupied and failed /status probe: {exc}",
        )

    if code != 200:
        return DaemonStatus(
            state="foreign_port",
            ok=False,
            host=cfg.host,
            port=cfg.port,
            http_status=code,
            error=f"Unexpected HTTP {code} from {url}.",
        )

    if len(raw) > _MAX_STATUS_BODY_BYTES:
        return DaemonStatus(
            state="foreign_port",
            ok=False,
            host=cfg.host,
            port=cfg.port,
            http_status=code,
            error=f"Port {cfg.host}:{cfg.port} returned oversized /status payload.",
        )

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return DaemonStatus(
            state="foreign_port",
            ok=False,
            host=cfg.host,
            port=cfg.port,
            http_status=code,
            error=f"Port {cfg.host}:{cfg.port} returned non-JSON /status payload.",
        )

    if not isinstance(payload, dict) or payload.get("service") != DAEMON_SERVICE_NAME:
        found_service = payload.get("service") if isinstance(payload, dict) else None
        return DaemonStatus(
            state="foreign_port",
            ok=False,
            host=cfg.host,
            port=cfg.port,
            service=str(found_service) if found_service is not None else None,
            http_status=code,
            error=(
                f"Port {cfg.host}:{cfg.port} is occupied by foreign service "
                f"{found_service!r} (expected {DAEMON_SERVICE_NAME!r})."
            ),
            payload=payload if isinstance(payload, dict) else None,
        )

    expected_host = "127.0.0.1" if cfg.host == "localhost" else cfg.host
    pid_raw = payload.get("pid")
    pid = int(pid_raw) if isinstance(pid_raw, int) and not isinstance(pid_raw, bool) else None
    if (
        payload.get("ok") is not True
        or not pid
        or pid < 1
        or payload.get("host") not in (cfg.host, expected_host)
        or type(payload.get("port")) is not int
        or payload["port"] != cfg.port
        or (
            not _legacy_status(payload)
            and (
                not isinstance(payload.get("abi_fingerprint"), str)
                or not payload["abi_fingerprint"].strip()
            )
        )
    ):
        return DaemonStatus(
            state="foreign_port",
            ok=False,
            host=cfg.host,
            port=cfg.port,
            http_status=code,
            service=DAEMON_SERVICE_NAME,
            error=f"Invalid /status identity (ok, pid, host, port or ABI) at {cfg.base_url}.",
        )
    version_raw = payload.get("version")
    version = str(version_raw) if version_raw is not None else None

    return DaemonStatus(
        state="running",
        ok=True,
        host=cfg.host,
        port=cfg.port,
        service=DAEMON_SERVICE_NAME,
        pid=pid,
        version=version,
        http_status=code,
        payload=payload,
    )


def verify_listener(st: DaemonStatus) -> None:
    """Verify the process advertising /status actually owns this user's loopback socket."""
    import psutil

    expected_host = "127.0.0.1" if st.host == "localhost" else st.host
    try:
        if st.pid and st.pid > 0:
            proc = psutil.Process(st.pid)
            if (
                proc.username() == psutil.Process().username()
                and any(
                    conn.status == psutil.CONN_LISTEN
                    and conn.laddr.ip == expected_host
                    and conn.laddr.port == st.port
                    for conn in proc.net_connections(kind="tcp")
                )
                and proc.is_running()
            ):
                return
    except (psutil.Error, OSError) as exc:
        raise DaemonError(
            f"Cannot verify daemon PID {st.pid} on {st.host}:{st.port}: {exc}",
            code="DAEMON_IDENTITY_UNVERIFIED",
        ) from exc
    raise DaemonError(
        f"Daemon PID {st.pid} does not own a same-user listener on {st.host}:{st.port}.",
        code="DAEMON_IDENTITY_UNVERIFIED",
    )


def require_compatible(
    st: DaemonStatus,
    cfg: DaemonConfig,
    *,
    expected_abi: str | None = None,
    expected_version: str | None = None,
    check_mcp: bool = True,
    for_rollover: bool = False,
) -> None:
    """Reject a missing, replaced, draining or incompatible daemon before handing it work."""
    data = st.payload or {}
    if st.state != "running" or not st.ok:
        raise DaemonError(
            st.error or f"Daemon unavailable at {cfg.base_url}.",
            code="PORT_OCCUPIED" if st.state == "foreign_port" else "DAEMON_OFFLINE",
        )
    if (
        st.service != DAEMON_SERVICE_NAME
        or data.get("service") != DAEMON_SERVICE_NAME
        or (st.host, st.port) != (cfg.host, cfg.port)
        or data.get("pid") != st.pid
        or data.get("port") != cfg.port
        or data.get("protocol_version") != 1
        or not isinstance(data.get("instance_id"), str)
        or not data["instance_id"].strip()
    ):
        raise DaemonError(
            f"Invalid daemon instance identity or lifecycle protocol at {cfg.base_url}.",
            code="DAEMON_IDENTITY_UNVERIFIED",
        )
    verify_listener(st)
    if _legacy_status(data):
        if for_rollover and cfg.mcp_profile is None:
            # No MCP configuration flags or drain endpoint on this generation.
            return
        raise DaemonError(
            "Legacy daemon requires an upgrade. Run eprjphys daemon start.",
            code="DAEMON_ABI_MISMATCH",
        )
    if not _abi_matches(st, expected_abi, expected_version=expected_version):
        raise DaemonError(
            f"Daemon ABI mismatch at {cfg.base_url}. Expected {expected_abi!r}, "
            f"received {data.get('abi_fingerprint')!r}. "
            "Use an unused --port or restart your own daemon when idle.",
            code="DAEMON_ABI_MISMATCH",
        )
    if (data.get("draining") or data.get("lifecycle_state") != "READY") and not (
        for_rollover and data.get("lifecycle_state") == "DRAINING" and data.get("draining")
    ):
        raise DaemonError(
            f"Daemon at {cfg.base_url} is draining or not ready. Retry after restart.",
            code="DAEMON_DRAINING",
        )
    if check_mcp:
        dynamic = cfg.boolean_option("--dynamic-toolsets") is not False
        expected = {"mcp_enabled": True}
        if cfg.mcp_profile == "pcb-probes":
            expected["pcb_probes_available"] = True
        else:
            expected["enable_unsafe"] = cfg.boolean_option("--enable-unsafe") is True
            key = "dynamic_toolsets_available" if dynamic else "static_toolsets_available"
            # Tunnels can use a fixed endpoint. On older daemons /mcp must match.
            if cfg.mcp_profile != "standard" or data.get(key) is not True:
                expected["dynamic_toolsets"] = dynamic
        for name, value in expected.items():
            if data.get(name) is not value:
                raise DaemonError(
                    f"Daemon configuration mismatch at {cfg.base_url}: {name} expected "
                    f"{value}, received {data.get(name)!r}. Use an unused --port or "
                    "run eprjphys mcp standalone for offline tools. Only restart a daemon "
                    "you own when idle with matching --enable-unsafe and --dynamic-toolsets.",
                    code="DAEMON_CONFIG_MISMATCH",
                )


def build_daemon_command(config: DaemonConfig) -> list[str]:
    """Build the canonical ``python -m eprjphys daemon run ...`` command line."""
    return [
        config.python_executable,
        *(
            []
            if getattr(sys, "frozen", False) or "__compiled__" in globals()
            else ["-P", "-X", "utf8", "-m", "eprjphys"]
        ),
        "daemon",
        "run",
        "--host",
        config.host,
        "--port",
        str(config.port),
        *config.extra_args,
    ]


def _spawn_detached_process(
    cmd: Sequence[str],
    *,
    log_path: Path,
    env: Mapping[str, str] | None = None,
) -> subprocess.Popen[bytes]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    child_env = dict(os.environ if env is None else env)
    configure_daemon_blas_env(child_env)
    kwargs["env"] = child_env

    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "CREATE_NO_WINDOW", 0
        )
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True

    with log_path.open("ab") as log_file:
        kwargs["stdout"] = log_file
        kwargs["stderr"] = subprocess.STDOUT
        return subprocess.Popen(list(cmd), **kwargs)


def start(
    config: DaemonConfig | None = None,
    *,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
    command: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    spawner: Callable[[Sequence[str], Path, Mapping[str, str] | None], Any] | None = None,
    expected_abi: str | None = None,
    expected_version: str | None = None,
) -> DaemonStatus:
    from .lifecycle import startup_lock

    with startup_lock(config.port if config else port):
        return _start_locked(
            config,
            host=host,
            port=port,
            command=command,
            env=env,
            spawner=spawner,
            expected_abi=expected_abi,
            expected_version=expected_version,
        )


def _abi_matches(
    st: DaemonStatus,
    expected_abi: str | None,
    *,
    expected_version: str | None = None,
) -> bool:
    if expected_abi is None:
        return True
    payload = st.payload or {}
    found = payload.get("abi_fingerprint")
    target_ver = clean_display_version(
        __version__ if expected_version is None else expected_version
    ).removesuffix("-dev")
    found_ver = clean_display_version(st.version).removesuffix("-dev") if st.version else ""
    return (
        isinstance(found, str)
        and found == expected_abi
        and (not st.version or found_ver == target_ver)
    )


def _needs_rollover(
    st: DaemonStatus,
    target_abi: str | None,
    *,
    expected_version: str | None = None,
) -> bool:
    if target_abi is None:
        return False
    data = st.payload or {}
    return not _abi_matches(st, target_abi, expected_version=expected_version) or bool(
        data.get("draining")
    )


def _start_locked(
    config: DaemonConfig | None = None,
    *,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
    command: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    spawner: Callable[[Sequence[str], Path, Mapping[str, str] | None], Any] | None = None,
    expected_abi: str | None = None,
    expected_version: str | None = None,
) -> DaemonStatus:
    """Start the detached daemon (idempotent via OS TCP bind arbitration) and wait until ready."""
    cfg = config if config is not None else DaemonConfig(host=host, port=port)

    initial = status(cfg)
    if initial.state == "running":
        if cfg.extra_args or "mcp_enabled" in (initial.payload or {}) or expected_abi is not None:
            require_compatible(
                initial,
                cfg,
                expected_abi=expected_abi,
                expected_version=expected_version,
            )
        return initial
    if initial.state == "foreign_port":
        raise DaemonPortOccupiedError(
            initial.error or f"Port {cfg.host}:{cfg.port} is occupied by another service.",
            code="PORT_OCCUPIED",
            http_status=initial.http_status,
            details=initial.to_dict(),
        )

    cmd = list(command) if command is not None else build_daemon_command(cfg)
    log_path = cfg.resolved_log_path()
    if spawner is not None:
        spawner(cmd, log_path, env)
        child = None
    else:
        child = _spawn_detached_process(cmd, log_path=log_path, env=env)

    deadline = time.monotonic() + cfg.start_timeout_s
    last_status = initial
    poll_attempt = 0
    while True:
        last_status = status(cfg)
        if last_status.state == "running":
            if (
                expected_abi is not None
                or cfg.extra_args
                or "mcp_enabled" in (last_status.payload or {})
            ):
                require_compatible(
                    last_status,
                    cfg,
                    expected_abi=expected_abi,
                    expected_version=expected_version,
                )
            return last_status
        if last_status.state == "foreign_port" and (
            last_status.http_status is not None or last_status.service is not None
        ):
            raise DaemonPortOccupiedError(
                last_status.error or f"Port {cfg.host}:{cfg.port} occupied by foreign service.",
                code="PORT_OCCUPIED",
                http_status=last_status.http_status,
                details=last_status.to_dict(),
            )
        if child is not None and child.poll() is not None:
            raise DaemonError(
                f"Daemon exited with code {child.returncode} before becoming ready "
                f"at {cfg.base_url} (log: {log_path}).",
                code="DAEMON_START_FAILED",
            )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DaemonStartTimeoutError(
                (
                    f"Timed out after {cfg.start_timeout_s:.1f}s waiting for "
                    f"{DAEMON_SERVICE_NAME} on {cfg.host}:{cfg.port} "
                    f"(log: {log_path})."
                ),
                code="DAEMON_START_TIMEOUT",
                details={
                    "last_status": last_status.to_dict(),
                    "expected_abi": expected_abi,
                    "log_path": str(log_path),
                },
            )
        step = (
            min(cfg.poll_interval_s, 0.05)
            if poll_attempt < 3
            else min(cfg.poll_interval_s, 0.1)
            if poll_attempt < 6
            else cfg.poll_interval_s
        )
        poll_attempt += 1
        time.sleep(min(step, remaining))


def _control_ack(body: bytes, action: str, field: str) -> dict[str, Any]:
    try:
        ack = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        ack = None
    if (
        not isinstance(ack, dict)
        or ack.get("ok") is not True
        or ack.get(field) is not True
        or ack.get("service") != DAEMON_SERVICE_NAME
    ):
        raise DaemonError(
            f"Invalid daemon acknowledgement for /control/{action}.", code="DAEMON_INVALID_ACK"
        )
    return ack


def _require_instance(st: DaemonStatus, expected: str | None) -> None:
    """Never issue a control operation to an instance that replaced the target."""
    if expected is None or st.state == "offline":
        return
    if st.state != "running" or (st.payload or {}).get("instance_id") != expected:
        raise DaemonError(
            f"Daemon instance changed on {st.host}:{st.port}. Recheck status before retrying.",
            code="DAEMON_INSTANCE_CHANGED",
        )


def stop(
    config: DaemonConfig | None = None,
    *,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
    wait_offline: bool = True,
    expected_instance: str | None = None,
) -> dict[str, Any]:
    """Send CSRF-protected ``POST /control/stop`` to a running daemon."""
    cfg = config if config is not None else DaemonConfig(host=host, port=port)

    current = status(cfg)
    if current.state == "offline":
        return {
            "ok": True,
            "stopped": False,
            "already_offline": True,
            "host": cfg.host,
            "port": cfg.port,
        }
    if current.state == "foreign_port":
        raise DaemonPortOccupiedError(
            current.error or f"Port {cfg.host}:{cfg.port} is occupied by a foreign service.",
            code="PORT_OCCUPIED",
            http_status=current.http_status,
            details=current.to_dict(),
        )

    _require_instance(current, expected_instance)
    verify_listener(current)
    url = f"{cfg.base_url}/control/stop"
    req = urllib.request.Request(
        url,
        data=b"{}",
        method="POST",
        headers={
            "Content-Type": "application/json",
            **(
                {"X-EprjPhys-Instance-Id": current.payload["instance_id"]}
                if current.payload and current.payload.get("instance_id")
                else {}
            ),
            CONTROL_STOP_HEADER: CONTROL_STOP_VALUE,
        },
    )
    opener = _loopback_opener()

    try:
        with opener.open(req, timeout=cfg.status_timeout_s) as resp:
            code = int(getattr(resp, "status", 200))
            body = resp.read(_MAX_CONTROL_BODY_BYTES)
    except urllib.error.HTTPError as exc:
        err_body = exc.read(_MAX_ERROR_BODY_BYTES)
        try:
            err_json = json.loads(err_body.decode("utf-8")) if err_body else {}
        except (ValueError, RecursionError):
            err_json = {}
        if not isinstance(err_json, dict):
            err_json = {}
        fallback_code = (
            "CSRF_FORBIDDEN"
            if exc.code == 403
            else "DAEMON_BUSY"
            if exc.code == 409
            else "STOP_FAILED"
        )
        err_code = str(err_json.get("error_code") or fallback_code)
        err_msg = str(err_json.get("error") or f"/control/stop rejected with HTTP {exc.code}.")
        raise DaemonStopRefusedError(
            err_msg,
            code=err_code,
            http_status=int(exc.code),
            details=err_json if isinstance(err_json, dict) else {},
        ) from exc
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        if _is_connection_refused(exc):
            return {
                "ok": True,
                "stopped": True,
                "already_offline": False,
                "host": cfg.host,
                "port": cfg.port,
            }
        raise DaemonError(
            f"Failed to send /control/stop to {url}: {exc}",
            code="STOP_TRANSPORT_ERROR",
        ) from exc

    ack = _control_ack(body, "stop", "stopping")

    offline_confirmed = False
    if wait_offline:
        deadline = time.monotonic() + cfg.stop_timeout_s
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            probe = status(
                replace(
                    cfg,
                    status_timeout_s=min(cfg.status_timeout_s, max(0.01, remaining)),
                )
            )
            if probe.state == "offline":
                offline_confirmed = True
                break
            if (
                probe.state == "foreign_port"
                and probe.http_status is None
                and probe.service is None
                and time.monotonic() >= deadline
            ):
                # Remaining stop budget expired mid-probe; report stop timeout, not replacement.
                break
            _require_instance(probe, (current.payload or {}).get("instance_id"))
            sleep_for = min(cfg.poll_interval_s, deadline - time.monotonic())
            if sleep_for > 0:
                time.sleep(sleep_for)

    if wait_offline and not offline_confirmed:
        return {
            "ok": False,
            "stopped": False,
            "offline_confirmed": False,
            "error_code": "DAEMON_STOP_TIMEOUT",
            "error": f"Daemon at {cfg.base_url} still online after {cfg.stop_timeout_s:g}s.",
            "host": cfg.host,
            "port": cfg.port,
            "response": ack,
        }
    return {
        "ok": True,
        "stopped": True,
        "already_offline": False,
        "offline_confirmed": offline_confirmed,
        "http_status": code,
        "host": cfg.host,
        "port": cfg.port,
        "response": ack,
    }


class _EndpointLock:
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
        return self.lock.acquire()

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.lock.release()


_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT_ENSURE: weakref.WeakValueDictionary[tuple[str, int], _EndpointLock] = (
    weakref.WeakValueDictionary()
)


def drain(
    config: DaemonConfig | None = None,
    *,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
    expected_instance: str | None = None,
) -> dict[str, Any]:
    """Send CSRF-protected ``POST /control/drain`` to prepare a running daemon for rollover."""
    cfg = config if config is not None else DaemonConfig(host=host, port=port)
    current = status(cfg)
    if current.state == "offline":
        return {"ok": True, "draining": False, "already_offline": True}
    if current.state != "running":
        raise DaemonPortOccupiedError(current.error or "Foreign daemon port.", code="PORT_OCCUPIED")
    _require_instance(current, expected_instance)
    verify_listener(current)
    url = f"{cfg.base_url}/control/drain"
    req = urllib.request.Request(
        url,
        data=b"{}",
        method="POST",
        headers={
            "Content-Type": "application/json",
            **(
                {"X-EprjPhys-Instance-Id": current.payload["instance_id"]}
                if current.payload and current.payload.get("instance_id")
                else {}
            ),
            CONTROL_STOP_HEADER: CONTROL_DRAIN_VALUE,
        },
    )
    opener = _loopback_opener()

    try:
        with opener.open(req, timeout=cfg.status_timeout_s) as resp:
            code = int(getattr(resp, "status", 200))
            body = resp.read(_MAX_CONTROL_BODY_BYTES)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            # No drain support. Do not claim a successful drain.
            return {"ok": False, "draining": False, "unsupported": True, "http_status": 404}
        err_body = exc.read(_MAX_ERROR_BODY_BYTES)
        try:
            err_json = json.loads(err_body.decode("utf-8")) if err_body else {}
        except (ValueError, RecursionError):
            err_json = {}
        if not isinstance(err_json, dict):
            err_json = {}
        default_code = "CSRF_FORBIDDEN" if exc.code == 403 else "DRAIN_FAILED"
        err_code = str(err_json.get("error_code") or default_code)
        err_msg = str(err_json.get("error") or f"/control/drain rejected with HTTP {exc.code}.")
        raise DaemonStopRefusedError(
            err_msg,
            code=err_code,
            http_status=int(exc.code),
            details=err_json if isinstance(err_json, dict) else {},
        ) from exc
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        if _is_connection_refused(exc):
            return {"ok": True, "draining": False, "already_offline": True}
        raise DaemonError(
            f"Failed to send /control/drain to {url}: {exc}",
            code="DRAIN_TRANSPORT_ERROR",
        ) from exc

    ack = _control_ack(body, "drain", "draining")

    return {"ok": True, "draining": True, "http_status": code, "response": ack}


def _is_daemon_quiescent(probe: DaemonStatus) -> bool:
    if probe.state == "offline":
        return True
    payload = probe.payload or {}
    active_req = int(payload.get("active_requests", 0) or 0)
    pending_req = int(payload.get("pending_requests", 0) or 0)
    active_plans = int(payload.get("active_plans", 0) or 0)
    has_uncertain = bool(payload.get("has_uncertain", False))
    jobs = payload.get("jobs") or {}
    return not (
        active_req
        or pending_req
        or active_plans
        or has_uncertain
        or jobs.get("running")
        or jobs.get("queued")
    )


def _orphaned_reads(probe: DaemonStatus) -> list[str]:
    """Only consider isolated computations after their clients have detached."""
    data = probe.payload or {}
    jobs = data.get("jobs")
    if not isinstance(jobs, dict):
        return []
    items = jobs.get("items")
    clients = data.get("clients")
    if (
        not isinstance(items, list)
        or not items
        or not isinstance(clients, dict)
        or any(clients.get(kind) for kind in ("eda", "cli", "mcp"))
        or data.get("active_plans") != 0
        or data.get("has_uncertain") is not False
        or data.get("peer_count") != 0
        or data.get("pending_requests") not in range(len(items) + 1)
        or type(jobs.get("running")) is not int
        or type(jobs.get("queued")) is not int
        or jobs["running"] + jobs["queued"] != len(items)
    ):
        return []
    ids = []
    for item in items:
        if (
            not isinstance(item, dict)
            or item.get("lane") not in ("interactive", "normal")
            or item.get("subscribers") not in (0, 1)
            or not isinstance(item.get("id"), str)
            or not item["id"]
        ):
            return []
        ids.append(item["id"])
    return ids


def _reclaimable_reads(probe: DaemonStatus) -> bool:
    """Queue age alone cannot establish that an active client abandoned a solve."""
    if not _orphaned_reads(probe):
        return False
    jobs = (probe.payload or {})["jobs"]
    return not jobs["queued"] and all(
        item.get("is_stuck") or item.get("cancelling") or item.get("subscribers") == 0
        for item in jobs["items"]
    )


def _cancel_orphaned_reads(cfg: DaemonConfig, probe: DaemonStatus, instance: str) -> None:
    ids = _orphaned_reads(probe)
    if not ids or _legacy_status(probe.payload or {}):
        # The pre-ABI scheduler only accepts cancellation from the original client.
        return
    verify_listener(probe)
    opener = _loopback_opener()
    deadline = time.monotonic() + cfg.stop_timeout_s
    for jid in ids:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        request = urllib.request.Request(
            f"{cfg.base_url}/api/v1/jobs/cancel",
            data=json.dumps({"id": jid}).encode(),
            headers={
                "Content-Type": "application/json",
                "X-EprjPhys-Client-Id": "daemon-rollover",
                "X-EprjPhys-Instance-Id": instance,
            },
        )
        try:
            with opener.open(request, timeout=min(cfg.status_timeout_s, remaining)) as resp:
                resp.read(4096)
        except (urllib.error.URLError, OSError, http.client.HTTPException):
            # The instance-bound stop below is authoritative, including a lost cancel reply.
            return


def _engine_process(st: DaemonStatus):
    """Identify a dedicated Python engine, excluding embedded servers and test hosts."""
    import psutil

    if not st.pid or st.pid == os.getpid():
        return None
    try:
        proc = psutil.Process(st.pid)
        argv = proc.cmdline()
    except (psutil.Error, OSError):
        return None
    if "-m" not in argv:
        return None
    start = argv.index("-m") + 1
    if argv[start:start + 3] not in (
        ["eprjphys", "daemon", "run"],
        ["eprjphys", "engine", "foreground"],
    ):
        return None
    return proc


def _wait_for_exit(proc: Any, timeout: float) -> None:
    import psutil

    try:
        proc.wait(timeout=timeout)
    except psutil.TimeoutExpired as exc:
        raise DaemonError("Engine did not exit.", code="DAEMON_STOP_TIMEOUT") from exc


def recover_stuck(cfg: DaemonConfig, instance: str) -> dict[str, Any]:
    """Explicit last resort for an old daemon whose abandoned solver ignores cancellation."""
    from .lifecycle import startup_lock

    with startup_lock(cfg.port):
        before = status(cfg)
        _require_instance(before, instance)
        if before.state == "offline":
            return {"ok": True, "already_offline": True}
        require_compatible(before, cfg, check_mcp=False, for_rollover=True)
        ids = _orphaned_reads(before)
        if not ids or not _needs_rollover(before, get_abi_fingerprint()):
            raise DaemonStopRefusedError(
                "Recovery requires an outdated or draining daemon with only detached reads.",
                code="DAEMON_BUSY",
            )
        proc = _engine_process(before)
        if proc is None:
            raise DaemonError("Not a standalone engine process.", code="DAEMON_IDENTITY_UNVERIFIED")
        _cancel_orphaned_reads(cfg, before, instance)
        time.sleep(min(1.0, cfg.stop_timeout_s))
        try:
            return stop(cfg, expected_instance=instance)
        except DaemonStopRefusedError as exc:
            if (
                exc.code != "DAEMON_BUSY"
                or exc.details.get("has_uncertain") is not False
                or exc.details.get("active_plans") != 0
            ):
                raise
        current = status(cfg)
        _require_instance(current, instance)
        if current.pid != before.pid or ids != _orphaned_reads(current):
            raise DaemonError("Daemon work changed. Check status again.", code="DAEMON_BUSY")
        verify_listener(current)
        proc.terminate()
        _wait_for_exit(proc, cfg.stop_timeout_s)
        if status(cfg).state != "offline":
            raise DaemonError("Endpoint is still occupied.", code="PORT_OCCUPIED")
        return {"ok": True, "stopped": True, "offline_confirmed": True, "pid": proc.pid}


def is_running_daemon_newer(st: DaemonStatus, caller_version: str = __version__) -> bool:
    """Return True if the running daemon has a strictly higher semver than `caller_version`."""
    payload = st.payload or {}
    running_raw = str(payload.get("base_version") or st.version or "").strip()
    run_sv = parse_semver_tuple(running_raw)
    call_sv = parse_semver_tuple(caller_version)
    if run_sv is None or call_sv is None:
        return False
    return run_sv > call_sv


def config_preserving_running_flags(cfg: DaemonConfig, st: DaemonStatus) -> DaemonConfig:
    """Preserve compatible `--enable-unsafe` / `--dynamic-toolsets` flags across auto-rollover."""
    data = st.payload or {}
    extra = list(cfg.extra_args)
    if cfg.boolean_option("--enable-unsafe") is None and data.get("enable_unsafe") is True:
        extra.append("--enable-unsafe")
    if cfg.boolean_option("--dynamic-toolsets") is None and "dynamic_toolsets" in data:
        if data.get("dynamic_toolsets") is False:
            extra.extend(["--dynamic-toolsets", "false"])
        else:
            extra.append("--dynamic-toolsets")
    return replace(cfg, extra_args=tuple(extra))


def _has_active_write_or_uncertain(probe: DaemonStatus) -> bool:
    data = probe.payload or {}
    if bool(data.get("has_uncertain")) or int(data.get("active_plans", 0) or 0) > 0:
        return True
    jobs = data.get("jobs")
    if isinstance(jobs, Mapping):
        items = jobs.get("items")
        if isinstance(items, list):
            for item in items:
                if isinstance(item, Mapping) and item.get("lane") == "write":
                    return True
    return False


def _drain_and_rollover_locked(
    cfg: DaemonConfig,
    *,
    expected_abi: str,
    expected_instance: str,
    drain_timeout_s: float,
    expected_version: str | None = None,
    command: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    spawner: Callable[[Sequence[str], Path, Mapping[str, str] | None], Any] | None = None,
    defer_if_busy: bool = False,
    force_reclaim_stuck: bool = False,
    runtime_dir: Path | None = None,
) -> DaemonStatus:
    """Gracefully drain an older-ABI daemon, wait for port release, and spawn updated ABI."""
    with upgrade_file_lock(cfg.port, runtime_dir=runtime_dir, timeout_s=30.0):
        current = status(cfg)
        if current.state == "running" and not _needs_rollover(
            current, expected_abi, expected_version=expected_version
        ):
            require_compatible(
                current,
                cfg,
                expected_abi=expected_abi,
                expected_version=expected_version,
            )
            return current
        if current.state == "foreign_port":
            raise DaemonPortOccupiedError(
                current.error or f"Port {cfg.host}:{cfg.port} is occupied by another service.",
                code="PORT_OCCUPIED",
                http_status=current.http_status,
                details=current.to_dict(),
            )

        if current.state == "running":
            _require_instance(current, expected_instance)
            require_compatible(current, cfg, for_rollover=True)
            # Drain is irreversible on older engines. Leave them available while
            # an automatic upgrade waits for requests outside the job queue.
            if defer_if_busy and not _is_daemon_quiescent(current):
                raise DaemonStopRefusedError(
                    "Engine is busy. Deferring upgrade before drain.", code="DAEMON_BUSY"
                )
            if (
                force_reclaim_stuck
                and not _is_daemon_quiescent(current)
                and not _reclaimable_reads(current)
            ):
                raise DaemonStopRefusedError("Detached tasks changed.", code="DAEMON_BUSY")
            previous_process = _engine_process(current)
            prev_create_time: float | None = None
            if previous_process is not None:
                try:
                    prev_create_time = previous_process.create_time()
                except Exception:
                    prev_create_time = None
            data = current.payload or {}
            # Automatic handoff uses /control/stop as an atomic idle check.
            # Another request can arrive after status() and before stop().
            if not defer_if_busy and not data.get("draining") and not _legacy_status(data):
                result = drain(cfg, expected_instance=expected_instance)
                if not result["ok"] and not result.get("unsupported"):
                    raise DaemonError(
                        "Daemon did not accept drain. Stop it manually when idle.",
                        code="DRAIN_FAILED",
                    )
            drain_deadline = time.monotonic() + max(0.1, float(drain_timeout_s))
            while not defer_if_busy:
                probe = status(cfg)
                _require_instance(probe, expected_instance)
                if _is_daemon_quiescent(probe):
                    break
                remaining = drain_deadline - time.monotonic()
                if remaining <= 0:
                    _cancel_orphaned_reads(cfg, probe, expected_instance)
                    break
                time.sleep(min(cfg.poll_interval_s, max(0.01, remaining)))

            # Retry stop briefly if a finalizing request is releasing its active counter right now.
            stop_retry_deadline = max(drain_deadline, time.monotonic() + 1.0)
            used_pid_fallback = False
            while True:
                try:
                    stopped = stop(cfg, wait_offline=True, expected_instance=expected_instance)
                    if not stopped["ok"]:
                        raise DaemonStopRefusedError(stopped["error"], code=stopped["error_code"])
                    break
                except (DaemonStopRefusedError, DaemonError) as exc:
                    err_code = getattr(exc, "code", "STOP_FAILED")
                    if defer_if_busy and err_code == "DAEMON_BUSY":
                        raise
                    if err_code == "DAEMON_BUSY" and time.monotonic() < stop_retry_deadline:
                        time.sleep(min(cfg.poll_interval_s, 0.1))
                        continue

                    # Safe verified PID fallback for legacy daemons lacking /control/stop,
                    # hung shutdowns (DAEMON_STOP_TIMEOUT / transport), or stuck detached reads.
                    latest = status(cfg)
                    _require_instance(latest, expected_instance)
                    if latest.state == "offline":
                        break
                    can_fallback_kill = (
                        previous_process is not None
                        and latest.pid == previous_process.pid
                        and not _has_active_write_or_uncertain(latest)
                        and (not defer_if_busy or _is_daemon_quiescent(latest))
                        and (
                            err_code
                            in {
                                "DAEMON_STOP_TIMEOUT",
                                "STOP_FAILED",
                                "STOP_TRANSPORT_ERROR",
                                "DAEMON_INVALID_ACK",
                            }
                            or (
                                err_code == "DAEMON_BUSY"
                                and (
                                    bool(_orphaned_reads(latest))
                                    or _is_daemon_quiescent(latest)
                                )
                            )
                        )
                    )
                    if can_fallback_kill and previous_process is not None:
                        verify_listener(latest)
                        if terminate_verified_daemon_tree(
                            previous_process.pid,
                            recorded_create_time=prev_create_time,
                            timeout_s=cfg.stop_timeout_s,
                        ):
                            used_pid_fallback = True
                            break

                    if isinstance(exc, DaemonStopRefusedError) and err_code == "DAEMON_BUSY":
                        exc.recovery_hints = [
                            "Wait for active work or cancel it in the panel, "
                            "then retry daemon start."
                        ]
                        if _orphaned_reads(latest) and len(expected_instance) == 32 and all(
                            char in "0123456789abcdef" for char in expected_instance
                        ):
                            exc.recovery_hints.append(
                                "If detached reads are stuck, explicitly terminate "
                                "this engine with "
                                f"eprjphys daemon stop --host {cfg.host} --port {cfg.port} "
                                f"--recover-stuck {expected_instance}"
                            )
                    raise

            if previous_process is not None and not used_pid_fallback:
                try:
                    _wait_for_exit(previous_process, cfg.stop_timeout_s)
                except DaemonError:
                    terminate_verified_daemon_tree(
                        previous_process.pid,
                        recorded_create_time=prev_create_time,
                        timeout_s=cfg.stop_timeout_s,
                    )
            port_deadline = time.monotonic() + cfg.stop_timeout_s
            while not can_bind_loopback(cfg.host, cfg.port):
                remaining = port_deadline - time.monotonic()
                if remaining <= 0:
                    raise DaemonStopRefusedError(
                        f"Old daemon on {cfg.host}:{cfg.port} did not release TCP port within "
                        f"{cfg.stop_timeout_s:.1f}s during ABI rollover.",
                        code="ROLLOVER_PORT_STUCK",
                    )
                time.sleep(min(cfg.poll_interval_s, max(0.01, remaining)))

        spawn_cfg = replace(cfg, mcp_profile=None) if cfg.mcp_profile is not None else cfg
        started = _start_locked(
            spawn_cfg,
            command=command,
            env=env,
            spawner=spawner,
            expected_abi=expected_abi,
            expected_version=expected_version,
        )
        if cfg.mcp_profile is not None:
            require_compatible(
                started,
                cfg,
                expected_abi=expected_abi,
                expected_version=expected_version,
            )
        return started


def _run_deferred_rollover_loop(
    cfg: DaemonConfig,
    *,
    target_abi: str,
    expected_instance: str | None,
    poll_interval_s: float = 0.25,
    max_wait_s: float = 600.0,
    stuck_timeout_s: float = 45.0,
    runtime_dir: Path | None = None,
    spawner: Callable[[Sequence[str], Path, Mapping[str, str] | None], Any] | None = None,
    command: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Wait until an active daemon becomes quiescent (or wedged past timeout), then switch."""
    rdir = runtime_dir if runtime_dir is not None else default_runtime_dir()
    # Use a distinct lock namespace from the immediate install lock.
    watcher_port_key = int(cfg.port) + 100000
    try:
        with upgrade_file_lock(
            watcher_port_key,
            runtime_dir=rdir,
            timeout_s=0.15,
            stale_after_s=max(30.0, max_wait_s + 15.0),
        ):
            start_mono = time.monotonic()
            deadline = start_mono + max(0.5, float(max_wait_s))
            last_job_sig: tuple[str, ...] | None = None
            unchanged_since = start_mono

            while time.monotonic() < deadline:
                probe = status(cfg)
                if probe.state == "offline":
                    started = ensure_daemon(
                        replace(cfg, mcp_profile=None),
                        expected_abi=target_abi,
                        defer_if_busy=True,
                        _watching_instance=expected_instance,
                        runtime_dir=rdir,
                        spawner=spawner,
                        command=command,
                        env=env,
                    )
                    return {"ok": True, "switched": True, "version": started.version}
                if probe.state != "running":
                    return {"ok": False, "switched": False, "reason": probe.state}
                if not _needs_rollover(probe, target_abi):
                    return {"ok": True, "switched": False, "reason": "already_updated"}
                instance = (probe.payload or {}).get("instance_id")
                if expected_instance is not None and instance != expected_instance:
                    return {"ok": False, "switched": False, "reason": "instance_changed"}

                if _is_daemon_quiescent(probe):
                    try:
                        started = ensure_daemon(
                            replace(cfg, mcp_profile=None),
                            expected_abi=target_abi,
                            drain_timeout_s=2.0,
                            defer_if_busy=True,
                            _watching_instance=instance,
                            runtime_dir=rdir,
                            spawner=spawner,
                            command=command,
                            env=env,
                        )
                    except DaemonStopRefusedError as exc:
                        if exc.code != "DAEMON_BUSY":
                            raise
                        time.sleep(poll_interval_s)
                        continue
                    return {"ok": True, "switched": True, "version": started.version}

                # Track stuck/wedged non-write jobs so updates never deadlock forever.
                jobs = (probe.payload or {}).get("jobs") or {}
                items = jobs.get("items") if isinstance(jobs, Mapping) else None
                cur_sig = tuple(
                    f"{it.get('id')}:{it.get('state')}"
                    for it in (items or ())
                    if isinstance(it, Mapping)
                )
                now = time.monotonic()
                if cur_sig != last_job_sig:
                    last_job_sig = cur_sig
                    unchanged_since = now
                any_marked_stuck = any(
                    isinstance(it, Mapping) and it.get("is_stuck") is True
                    for it in (items or ())
                )
                stuck_elapsed = (now - unchanged_since) >= max(0.2, float(stuck_timeout_s))
                # An empty scheduler does not identify an outstanding HTTP request
                # as a stuck computation. Never force a switch on that basis.
                # Job IDs stay constant throughout normal solves and queueing.
                # Only detached reads without other work qualify for recovery.
                if (any_marked_stuck or stuck_elapsed) and _reclaimable_reads(probe):
                    if expected_instance:
                        _cancel_orphaned_reads(cfg, probe, expected_instance)
                    started = ensure_daemon(
                        replace(cfg, mcp_profile=None),
                        expected_abi=target_abi,
                        drain_timeout_s=0.5,
                        _watching_instance=instance,
                        force_reclaim_stuck=True,
                        runtime_dir=rdir,
                        spawner=spawner,
                        command=command,
                        env=env,
                    )
                    return {
                        "ok": True,
                        "switched": True,
                        "reclaimed_stuck": True,
                        "version": started.version,
                    }
                time.sleep(min(poll_interval_s, max(0.02, deadline - time.monotonic())))
            return {"ok": False, "switched": False, "reason": "timeout"}
    except Exception as exc:
        if getattr(exc, "code", "") == "UPGRADE_LOCK_BUSY":
            return {"ok": True, "switched": False, "already_scheduled": True}
        return {"ok": False, "switched": False, "error": str(exc)}


def schedule_deferred_rollover(
    config: DaemonConfig | None = None,
    *,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
    expected_abi: str | None = None,
    expected_instance: str | None = None,
    poll_interval_s: float = 0.25,
    max_wait_s: float = 600.0,
    stuck_timeout_s: float = 45.0,
    runtime_dir: Path | None = None,
    spawner: Callable[[Sequence[str], Path, Mapping[str, str] | None], Any] | None = None,
    command: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    in_thread: bool = False,
) -> dict[str, Any]:
    """Queue a single-flight background daemon switch that triggers as soon as active tasks end."""
    cfg = config if config is not None else DaemonConfig(host=host, port=port)
    target_abi = expected_abi if expected_abi is not None else get_abi_fingerprint()
    rdir = runtime_dir if runtime_dir is not None else default_runtime_dir()

    if in_thread or spawner is not None:
        result_box: dict[str, Any] = {}
        done_event = threading.Event()

        def _worker() -> None:
            try:
                res = _run_deferred_rollover_loop(
                    cfg,
                    target_abi=target_abi,
                    expected_instance=expected_instance,
                    poll_interval_s=poll_interval_s,
                    max_wait_s=max_wait_s,
                    stuck_timeout_s=stuck_timeout_s,
                    runtime_dir=rdir,
                    spawner=spawner,
                    command=command,
                    env=env,
                )
                result_box.update(res)
            finally:
                done_event.set()

        thr = threading.Thread(
            target=_worker,
            name=f"eprjphys-deferred-rollover-{cfg.port}",
            daemon=True,
        )
        thr.start()
        return {
            "ok": True,
            "state": "DEFERRED",
            "host": cfg.host,
            "port": cfg.port,
            "target_abi": target_abi,
            "_done_event": done_event,
            "_result_box": result_box,
        }

    code = (
        "import json, pathlib, sys; "
        "p = json.loads(sys.argv[1]); "
        "from eprjphys.server.daemon import DaemonConfig, _run_deferred_rollover_loop; "
        "cfg = DaemonConfig(host=p['host'], port=p['port'], "
        "python_executable=p['python_executable'], extra_args=tuple(p['extra_args'])); "
        "_run_deferred_rollover_loop(cfg, target_abi=p['target_abi'], "
        "expected_instance=p['expected_instance'], poll_interval_s=p['poll_interval_s'], "
        "max_wait_s=p['max_wait_s'], stuck_timeout_s=p['stuck_timeout_s'], "
        "runtime_dir=pathlib.Path(p['runtime_dir']))"
    )
    payload = json.dumps(
        {
            "host": cfg.host,
            "port": cfg.port,
            "python_executable": cfg.python_executable,
            "extra_args": list(cfg.extra_args),
            "target_abi": target_abi,
            "expected_instance": expected_instance,
            "poll_interval_s": poll_interval_s,
            "max_wait_s": max_wait_s,
            "stuck_timeout_s": stuck_timeout_s,
            "runtime_dir": str(rdir),
        },
        separators=(",", ":"),
    )
    log_path = Path(tempfile.gettempdir()) / f"eprjphys-deferred-rollover-{cfg.port}.log"
    _spawn_detached_process(
        [cfg.python_executable, "-P", "-X", "utf8", "-c", code, payload],
        log_path=log_path,
        env=env,
    )
    return {
        "ok": True,
        "state": "DEFERRED",
        "host": cfg.host,
        "port": cfg.port,
        "target_abi": target_abi,
    }


def ensure_daemon(
    config: DaemonConfig | None = None,
    *,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
    command: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    spawner: Callable[[Sequence[str], Path, Mapping[str, str] | None], Any] | None = None,
    expected_abi: str | None = None,
    expected_version: str | None = None,
    check_abi: bool = True,
    drain_timeout_s: float = DEFAULT_DRAIN_TIMEOUT_S,
    defer_if_busy: bool = False,
    _watching_instance: str | None = None,
    force_reclaim_stuck: bool = False,
    runtime_dir: Path | None = None,
) -> DaemonStatus:
    """Ensure the single-instance daemon is running and matches `expected_abi`."""
    from .lifecycle import startup_lock

    cfg = config if config is not None else DaemonConfig(host=host, port=port)
    target_abi = (
        expected_abi if expected_abi is not None else (get_abi_fingerprint() if check_abi else None)
    )
    key = (cfg.host, cfg.port)

    with _INFLIGHT_LOCK:
        endpoint_lock = _INFLIGHT_ENSURE.get(key)
        if endpoint_lock is None:
            endpoint_lock = _EndpointLock()
            _INFLIGHT_ENSURE[key] = endpoint_lock

    with endpoint_lock:
        current = status(cfg)
        _require_instance(current, _watching_instance)
        if current.state == "running":
            can_rollover = True
            if cfg.mcp_profile is not None and spawner is None and _engine_process(current) is None:
                # Embedded in-process test hosts cannot terminate and replace themselves.
                can_rollover = False
            implicit_caller_abi = expected_version is None and (
                expected_abi is None or expected_abi == get_abi_fingerprint()
            )
            if implicit_caller_abi and is_running_daemon_newer(current):
                # Never auto-downgrade a strictly newer running daemon from an older global CLI/MCP.
                can_rollover = False

            if not can_rollover or not _needs_rollover(
                current, target_abi, expected_version=expected_version
            ):
                if (
                    target_abi is not None
                    or cfg.extra_args
                    or "mcp_enabled" in (current.payload or {})
                ):
                    require_compatible(
                        current,
                        cfg,
                        expected_abi=target_abi,
                        expected_version=expected_version,
                    )
                return current
            assert target_abi is not None
            rollover_cfg = (
                config_preserving_running_flags(cfg, current)
                if cfg.mcp_profile is not None
                else cfg
            )
            # A prior attempt may have drained the daemon and timed out on a busy job.
            require_compatible(current, rollover_cfg, for_rollover=True)
            assert current.payload is not None
            instance_id = str(current.payload["instance_id"])
            try:
                with startup_lock(cfg.port):
                    return _drain_and_rollover_locked(
                        rollover_cfg,
                        expected_abi=target_abi,
                        expected_version=expected_version,
                        expected_instance=instance_id,
                        drain_timeout_s=drain_timeout_s,
                        command=command,
                        env=env,
                        spawner=spawner,
                        defer_if_busy=defer_if_busy,
                        force_reclaim_stuck=force_reclaim_stuck,
                        runtime_dir=runtime_dir,
                    )
            except DaemonStopRefusedError as exc:
                if defer_if_busy and not _watching_instance and exc.code == "DAEMON_BUSY":
                    schedule_deferred_rollover(
                        replace(rollover_cfg, mcp_profile=None),
                        expected_abi=target_abi,
                        expected_instance=instance_id,
                        runtime_dir=runtime_dir,
                        spawner=spawner,
                        command=command,
                        env=env,
                    )
                    exc.details["deferred_rollover_scheduled"] = True
                raise
        spawn_cfg = replace(cfg, mcp_profile=None) if cfg.mcp_profile is not None else cfg
        started = start(
            spawn_cfg,
            command=command,
            env=env,
            spawner=spawner,
            expected_abi=target_abi,
            expected_version=expected_version,
        )
        if cfg.mcp_profile is not None:
            require_compatible(
                started,
                cfg,
                expected_abi=target_abi,
                expected_version=expected_version,
            )
        return started


__all__ = [
    "CONTROL_DRAIN_VALUE",
    "CONTROL_STOP_HEADER",
    "CONTROL_STOP_VALUE",
    "DAEMON_SERVICE_NAME",
    "DEFAULT_DAEMON_HOST",
    "DEFAULT_DAEMON_PORT",
    "DEFAULT_DRAIN_TIMEOUT_S",
    "DaemonConfig",
    "DaemonError",
    "DaemonPortOccupiedError",
    "DaemonStartTimeoutError",
    "DaemonState",
    "DaemonStatus",
    "DaemonStopRefusedError",
    "apply_daemon_blas_limits",
    "build_daemon_command",
    "build_status_payload",
    "can_bind_loopback",
    "config_preserving_running_flags",
    "configure_daemon_blas_env",
    "default_daemon_blas_threads",
    "drain",
    "ensure_daemon",
    "is_running_daemon_newer",
    "recover_stuck",
    "require_compatible",
    "schedule_deferred_rollover",
    "start",
    "status",
    "stop",
    "validate_drain_request",
    "validate_loopback_endpoint",
    "validate_stop_request",
    "verify_listener",
]
