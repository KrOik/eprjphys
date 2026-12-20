"""Single-instance local daemon lifecycle & CSRF-protected stop arbitration.

Uses OS TCP listening socket bind arbitration on ``127.0.0.1`` (no fragile
lockfiles), validates daemon identity via ``GET /status`` checking
``service == "eprjphys-daemon"``, spawns detached processes across Windows and
POSIX, and guards ``POST /control/stop`` against browser CSRF and mid-flight
busy/uncertain states.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from eprjphys.server.build_info import get_abi_fingerprint

DAEMON_SERVICE_NAME: str = "eprjphys-daemon"
DEFAULT_DAEMON_HOST: str = "127.0.0.1"
DEFAULT_DAEMON_PORT: int = 49620
CONTROL_STOP_HEADER: str = "X-EprjPhys-Control"
CONTROL_STOP_VALUE: str = "stop"
CONTROL_DRAIN_VALUE: str = "drain"
DEFAULT_DRAIN_TIMEOUT_S: float = 10.0

_ALLOWED_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

DaemonState = Literal["running", "offline", "foreign_port", "error"]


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

    def __post_init__(self) -> None:
        validate_loopback_endpoint(self.host, self.port)
        if self.status_timeout_s <= 0 or self.start_timeout_s <= 0 or self.poll_interval_s <= 0:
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

    def to_dict(self) -> dict[str, Any]:
        return {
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
    version: str = "0.4.0",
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
        "abi_fingerprint": get_abi_fingerprint(),
    }
    if extra:
        payload.update(extra)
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


def _loopback_opener() -> urllib.request.OpenerDirector:
    # Bypass system HTTP proxies so localhost traffic never routes externally.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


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
            raw = resp.read()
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
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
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

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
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

    pid_raw = payload.get("pid")
    pid = int(pid_raw) if isinstance(pid_raw, int) and not isinstance(pid_raw, bool) else None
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


def build_daemon_command(config: DaemonConfig) -> list[str]:
    """Build the canonical ``python -m eprjphys daemon run ...`` command line."""
    return [
        config.python_executable,
        *(
            []
            if getattr(sys, "frozen", False) or "__compiled__" in globals()
            else ["-m", "eprjphys"]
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
    if env is not None:
        kwargs["env"] = dict(env)

    if os.name == "nt":
        flags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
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
        )


def _abi_matches(st: DaemonStatus, expected_abi: str | None) -> bool:
    if expected_abi is None:
        return True
    payload = st.payload or {}
    found = payload.get("abi_fingerprint")
    return isinstance(found, str) and found == expected_abi


def _start_locked(
    config: DaemonConfig | None = None,
    *,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
    command: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    spawner: Callable[[Sequence[str], Path, Mapping[str, str] | None], Any] | None = None,
    expected_abi: str | None = None,
) -> DaemonStatus:
    """Start the detached daemon (idempotent via OS TCP bind arbitration) and wait until ready."""
    cfg = config if config is not None else DaemonConfig(host=host, port=port)

    initial = status(cfg)
    if initial.state == "running" and _abi_matches(initial, expected_abi):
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
    else:
        _spawn_detached_process(cmd, log_path=log_path, env=env)

    deadline = time.monotonic() + cfg.start_timeout_s
    last_status = initial
    while True:
        last_status = status(cfg)
        if last_status.state == "running" and _abi_matches(last_status, expected_abi):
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
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            found_abi = (last_status.payload or {}).get("abi_fingerprint")
            mismatch_hint = (
                f" (expected ABI {expected_abi!r}, got {found_abi!r})"
                if expected_abi is not None and last_status.state == "running"
                else ""
            )
            raise DaemonStartTimeoutError(
                (
                    f"Timed out after {cfg.start_timeout_s:.1f}s waiting for "
                    f"{DAEMON_SERVICE_NAME} on {cfg.host}:{cfg.port}{mismatch_hint} "
                    f"(log: {log_path})."
                ),
                code="DAEMON_START_TIMEOUT",
                details={
                    "last_status": last_status.to_dict(),
                    "expected_abi": expected_abi,
                    "log_path": str(log_path),
                },
            )
        time.sleep(min(cfg.poll_interval_s, remaining))


def stop(
    config: DaemonConfig | None = None,
    *,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
    wait_offline: bool = True,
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

    url = f"{cfg.base_url}/control/stop"
    req = urllib.request.Request(
        url,
        data=b"{}",
        method="POST",
        headers={
            "Content-Type": "application/json",
            CONTROL_STOP_HEADER: CONTROL_STOP_VALUE,
        },
    )
    opener = _loopback_opener()

    try:
        with opener.open(req, timeout=cfg.status_timeout_s) as resp:
            code = int(getattr(resp, "status", 200))
            body = resp.read()
    except urllib.error.HTTPError as exc:
        err_body = exc.read()
        try:
            err_json = json.loads(err_body.decode("utf-8")) if err_body else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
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
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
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

    try:
        ack = json.loads(body.decode("utf-8")) if body else {"ok": True}
    except (UnicodeDecodeError, json.JSONDecodeError):
        ack = {"ok": True}

    offline_confirmed = False
    if wait_offline:
        deadline = time.monotonic() + cfg.stop_timeout_s
        while time.monotonic() < deadline:
            probe = status(cfg)
            if probe.state == "offline":
                offline_confirmed = True
                break
            time.sleep(min(cfg.poll_interval_s, max(0.01, deadline - time.monotonic())))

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


_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT_ENSURE: dict[tuple[str, int], threading.Lock] = {}


def drain(
    config: DaemonConfig | None = None,
    *,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
) -> dict[str, Any]:
    """Send CSRF-protected ``POST /control/drain`` to prepare a running daemon for rollover."""
    cfg = config if config is not None else DaemonConfig(host=host, port=port)
    url = f"{cfg.base_url}/control/drain"
    req = urllib.request.Request(
        url,
        data=b"{}",
        method="POST",
        headers={
            "Content-Type": "application/json",
            CONTROL_STOP_HEADER: CONTROL_DRAIN_VALUE,
        },
    )
    opener = _loopback_opener()

    try:
        with opener.open(req, timeout=cfg.status_timeout_s) as resp:
            code = int(getattr(resp, "status", 200))
            body = resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            # Older pre-v2 daemon without /control/drain; caller can proceed to poll & stop.
            return {"ok": True, "draining": False, "unsupported": True, "http_status": 404}
        err_body = exc.read()
        try:
            err_json = json.loads(err_body.decode("utf-8")) if err_body else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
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
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        if _is_connection_refused(exc):
            return {"ok": True, "draining": False, "already_offline": True}
        raise DaemonError(
            f"Failed to send /control/drain to {url}: {exc}",
            code="DRAIN_TRANSPORT_ERROR",
        ) from exc

    try:
        ack = json.loads(body.decode("utf-8")) if body else {"ok": True, "draining": True}
    except (UnicodeDecodeError, json.JSONDecodeError):
        ack = {"ok": True, "draining": True}
    return {"ok": True, "draining": True, "http_status": code, "response": ack}


def _is_daemon_quiescent(probe: DaemonStatus) -> bool:
    if probe.state == "offline":
        return True
    payload = probe.payload or {}
    active_req = int(payload.get("active_requests", 0) or 0)
    pending_req = int(payload.get("pending_requests", 0) or 0)
    active_plans = int(payload.get("active_plans", 0) or 0)
    has_uncertain = bool(payload.get("has_uncertain", False))
    return active_req == 0 and pending_req == 0 and active_plans == 0 and not has_uncertain


def _drain_and_rollover_locked(
    cfg: DaemonConfig,
    *,
    expected_abi: str,
    drain_timeout_s: float,
    command: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    spawner: Callable[[Sequence[str], Path, Mapping[str, str] | None], Any] | None = None,
) -> DaemonStatus:
    """Gracefully drain an older-ABI daemon, wait for port release, and spawn updated ABI."""
    current = status(cfg)
    if current.state == "running" and _abi_matches(current, expected_abi):
        return current
    if current.state == "foreign_port":
        raise DaemonPortOccupiedError(
            current.error or f"Port {cfg.host}:{cfg.port} is occupied by another service.",
            code="PORT_OCCUPIED",
            http_status=current.http_status,
            details=current.to_dict(),
        )

    if current.state == "running":
        drain(cfg)
        drain_deadline = time.monotonic() + max(0.1, float(drain_timeout_s))
        while True:
            probe = status(cfg)
            if _is_daemon_quiescent(probe):
                break
            remaining = drain_deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(cfg.poll_interval_s, max(0.01, remaining)))

        # Retry stop briefly if a finalizing request is releasing its active counter right now.
        stop_retry_deadline = max(drain_deadline, time.monotonic() + 1.0)
        while True:
            try:
                stop(cfg, wait_offline=True)
                break
            except DaemonStopRefusedError as exc:
                if exc.http_status == 409 and time.monotonic() < stop_retry_deadline:
                    time.sleep(min(cfg.poll_interval_s, 0.1))
                    continue
                raise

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

    return _start_locked(
        cfg,
        command=command,
        env=env,
        spawner=spawner,
        expected_abi=expected_abi,
    )


def ensure_daemon(
    config: DaemonConfig | None = None,
    *,
    host: str = DEFAULT_DAEMON_HOST,
    port: int = DEFAULT_DAEMON_PORT,
    command: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    spawner: Callable[[Sequence[str], Path, Mapping[str, str] | None], Any] | None = None,
    expected_abi: str | None = None,
    check_abi: bool = True,
    drain_timeout_s: float = DEFAULT_DRAIN_TIMEOUT_S,
) -> DaemonStatus:
    """Ensure the single-instance daemon is running and matches `expected_abi`."""
    from .lifecycle import startup_lock

    cfg = config if config is not None else DaemonConfig(host=host, port=port)
    target_abi = (
        expected_abi
        if expected_abi is not None
        else (get_abi_fingerprint() if check_abi else None)
    )
    key = (cfg.host, cfg.port)

    with _INFLIGHT_LOCK:
        endpoint_lock = _INFLIGHT_ENSURE.setdefault(key, threading.Lock())

    with endpoint_lock:
        current = status(cfg)
        if current.state == "running":
            if _abi_matches(current, target_abi):
                return current
            assert target_abi is not None
            with startup_lock(cfg.port):
                return _drain_and_rollover_locked(
                    cfg,
                    expected_abi=target_abi,
                    drain_timeout_s=drain_timeout_s,
                    command=command,
                    env=env,
                    spawner=spawner,
                )
        return start(
            cfg,
            command=command,
            env=env,
            spawner=spawner,
            expected_abi=target_abi,
        )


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
    "build_daemon_command",
    "build_status_payload",
    "can_bind_loopback",
    "drain",
    "ensure_daemon",
    "start",
    "status",
    "stop",
    "validate_drain_request",
    "validate_loopback_endpoint",
    "validate_stop_request",
]
