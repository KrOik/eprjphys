"""Idle-aware scheduled automatic OTA catalog update checker for the Python engine.

Pure Python 3.11+ stdlib module. Design invariants:
1. Never runs OTA immediately at startup (enforces a configurable startup grace
   period, default 180s).
2. Strictly opt-in: only runs automatically when a remote OTA catalog URL is
   configured (or explicitly enabled).
3. Host-process & engine load aware: samples host CPU (Windows ``GetSystemTimes``
   via ``ctypes.windll.kernel32``, Linux ``/proc/stat``, POSIX ``getloadavg``
   fallback), checks active engine jobs/solvers, and enforces a post-solve
   cooldown window. Defers with bounded exponential backoff whenever busy.
4. Uses conditional ``If-None-Match`` / ETag & manifest revision checks before
   downloading full packs.
5. Clean daemon background thread with instant wakeup on ``stop()``.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import random
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eprjphys.server.ota_catalogs import OtaCatalogStoreError, OtaRemoteSyncClient

OTA_AUTO_UPDATE_ENV: str = "EPRJPHYS_OTA_AUTO_UPDATE"
OTA_STARTUP_DELAY_ENV: str = "EPRJPHYS_OTA_STARTUP_DELAY_S"
OTA_CHECK_INTERVAL_ENV: str = "EPRJPHYS_OTA_CHECK_INTERVAL_S"
OTA_MAX_HOST_CPU_ENV: str = "EPRJPHYS_OTA_MAX_HOST_CPU_PCT"
OTA_SOLVE_COOLDOWN_ENV: str = "EPRJPHYS_OTA_SOLVE_COOLDOWN_S"

DEFAULT_STARTUP_DELAY_S: float = 180.0
DEFAULT_CHECK_INTERVAL_S: float = 21600.0  # 6 hours
DEFAULT_MAX_HOST_CPU_PCT: float = 45.0
DEFAULT_SOLVE_COOLDOWN_S: float = 30.0
DEFAULT_DEFER_BACKOFF_BASE_S: float = 60.0
DEFAULT_DEFER_BACKOFF_MAX_S: float = 1800.0
DEFAULT_JITTER_RATIO: float = 0.1


def _utc_iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_env_float(name: str, default: float, *, min_val: float = 0.0) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
    except ValueError:
        return default
    return val if val >= min_val else default


def _parse_env_bool(name: str) -> bool | None:
    raw = os.environ.get(name, "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return None


@dataclass(frozen=True, slots=True)
class OtaAutoUpdateConfig:
    """Configuration for the idle-aware OTA auto-update scheduler."""

    enabled: bool = False
    startup_delay_s: float = DEFAULT_STARTUP_DELAY_S
    check_interval_s: float = DEFAULT_CHECK_INTERVAL_S
    jitter_ratio: float = DEFAULT_JITTER_RATIO
    max_host_cpu_pct: float = DEFAULT_MAX_HOST_CPU_PCT
    solve_cooldown_s: float = DEFAULT_SOLVE_COOLDOWN_S
    defer_backoff_base_s: float = DEFAULT_DEFER_BACKOFF_BASE_S
    defer_backoff_max_s: float = DEFAULT_DEFER_BACKOFF_MAX_S
    cpu_sample_interval_s: float = 0.15

    @classmethod
    def from_env(cls, *, has_remote_url: bool) -> OtaAutoUpdateConfig:
        explicit = _parse_env_bool(OTA_AUTO_UPDATE_ENV)
        enabled = bool(has_remote_url) if explicit is None else (explicit and has_remote_url)
        return cls(
            enabled=enabled,
            startup_delay_s=_parse_env_float(
                OTA_STARTUP_DELAY_ENV, DEFAULT_STARTUP_DELAY_S, min_val=0.0
            ),
            check_interval_s=_parse_env_float(
                OTA_CHECK_INTERVAL_ENV, DEFAULT_CHECK_INTERVAL_S, min_val=1.0
            ),
            max_host_cpu_pct=_parse_env_float(
                OTA_MAX_HOST_CPU_ENV, DEFAULT_MAX_HOST_CPU_PCT, min_val=1.0
            ),
            solve_cooldown_s=_parse_env_float(
                OTA_SOLVE_COOLDOWN_ENV, DEFAULT_SOLVE_COOLDOWN_S, min_val=0.0
            ),
        )


@dataclass(frozen=True, slots=True)
class HostLoadSample:
    """Point-in-time host CPU and engine activity assessment."""

    host_cpu_pct: float | None
    process_cpu_pct: float | None
    active_work: int
    seconds_since_last_work: float | None
    is_idle: bool
    reason: str | None
    platform: str = sys.platform

    def to_dict(self) -> dict[str, Any]:
        return {
            "host_cpu_pct": (
                round(self.host_cpu_pct, 1) if self.host_cpu_pct is not None else None
            ),
            "process_cpu_pct": (
                round(self.process_cpu_pct, 1) if self.process_cpu_pct is not None else None
            ),
            "active_work": self.active_work,
            "seconds_since_last_work": (
                round(self.seconds_since_last_work, 2)
                if self.seconds_since_last_work is not None
                else None
            ),
            "is_idle": self.is_idle,
            "reason": self.reason,
            "platform": self.platform,
        }


# ---------------------------------------------------------------------------
# Cross-platform stdlib host CPU sampling
# ---------------------------------------------------------------------------


class _FileTime(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

    def to_int(self) -> int:
        return (int(self.dwHighDateTime) << 32) | int(self.dwLowDateTime)


def _read_windows_system_times() -> tuple[int, int, int] | None:
    if sys.platform != "win32":
        return None
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        idle = _FileTime()
        kernel = _FileTime()
        user = _FileTime()
        ok = kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
        )
        if not ok:
            return None
        return idle.to_int(), kernel.to_int(), user.to_int()
    except Exception:
        return None


def _read_linux_proc_stat() -> tuple[int, int] | None:
    proc_stat = Path("/proc/stat")
    if not proc_stat.is_file():
        return None
    try:
        first = proc_stat.read_text(encoding="ascii").splitlines()[0]
        parts = first.split()
        if len(parts) < 5 or parts[0] != "cpu":
            return None
        nums = [int(x) for x in parts[1:]]
        idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        total = sum(nums)
        return idle, total
    except Exception:
        return None


def sample_host_cpu_pct(
    interval_s: float = 0.15,
    *,
    stop_event: threading.Event | None = None,
) -> tuple[float | None, float | None]:
    """Sample ``(host_cpu_pct, process_cpu_pct)`` using stdlib OS APIs."""
    wait_s = max(0.02, min(float(interval_s), 1.0))

    def _sleep(dur: float) -> bool:
        if stop_event is not None:
            return stop_event.wait(dur)
        time.sleep(dur)
        return False

    t0 = time.monotonic()
    p0 = time.process_time()

    if sys.platform == "win32":
        s0 = _read_windows_system_times()
        if s0 is not None:
            if _sleep(wait_s):
                return None, None
            s1 = _read_windows_system_times()
            dt = max(time.monotonic() - t0, 1e-6)
            dp = max(time.process_time() - p0, 0.0)
            proc_pct = min(100.0, (dp / dt) * 100.0 / max(os.cpu_count() or 1, 1))
            if s1 is None:
                return None, proc_pct
            d_idle = s1[0] - s0[0]
            d_total = (s1[1] - s0[1]) + (s1[2] - s0[2])
            if d_total <= 0:
                return 0.0, proc_pct
            busy_pct = max(0.0, min(100.0, (1.0 - (d_idle / d_total)) * 100.0))
            return busy_pct, proc_pct

    if sys.platform.startswith("linux"):
        l0 = _read_linux_proc_stat()
        if l0 is not None:
            if _sleep(wait_s):
                return None, None
            l1 = _read_linux_proc_stat()
            dt = max(time.monotonic() - t0, 1e-6)
            dp = max(time.process_time() - p0, 0.0)
            proc_pct = min(100.0, (dp / dt) * 100.0 / max(os.cpu_count() or 1, 1))
            if l1 is None:
                return None, proc_pct
            d_idle = l1[0] - l0[0]
            d_total = l1[1] - l0[1]
            if d_total <= 0:
                return 0.0, proc_pct
            busy_pct = max(0.0, min(100.0, (1.0 - (d_idle / d_total)) * 100.0))
            return busy_pct, proc_pct

    # POSIX / macOS fallback via 1-minute load average normalized by CPU count
    if hasattr(os, "getloadavg"):
        try:
            load1 = os.getloadavg()[0]
            cpus = max(os.cpu_count() or 1, 1)
            est_pct = max(0.0, min(100.0, (load1 / cpus) * 100.0))
            return est_pct, None
        except OSError:
            pass
    return None, None


class HostLoadProbe:
    """Evaluates whether host CPU and engine solve activity are idle enough for OTA."""

    def __init__(
        self,
        *,
        active_work_fn: Callable[[], int] | None = None,
        last_work_monotonic_fn: Callable[[], float] | None = None,
        cpu_sampler: Callable[[], float | None] | None = None,
        monotonic_fn: Callable[[], float] = time.monotonic,
        cpu_sample_interval_s: float = 0.15,
    ) -> None:
        self._active_work_fn = active_work_fn or (lambda: 0)
        self._last_work_monotonic_fn = last_work_monotonic_fn or (lambda: 0.0)
        self._cpu_sampler = cpu_sampler
        self._monotonic = monotonic_fn
        self._cpu_sample_interval_s = cpu_sample_interval_s

    def evaluate(
        self,
        *,
        max_host_cpu_pct: float = DEFAULT_MAX_HOST_CPU_PCT,
        solve_cooldown_s: float = DEFAULT_SOLVE_COOLDOWN_S,
        stop_event: threading.Event | None = None,
    ) -> HostLoadSample:
        active = max(0, int(self._active_work_fn()))
        now = self._monotonic()
        last_work = float(self._last_work_monotonic_fn())
        since_last = max(0.0, now - last_work) if last_work > 0.0 else None

        if active > 0:
            return HostLoadSample(
                host_cpu_pct=None,
                process_cpu_pct=None,
                active_work=active,
                seconds_since_last_work=since_last,
                is_idle=False,
                reason="engine_busy",
            )

        if since_last is not None and solve_cooldown_s > 0.0 and since_last < solve_cooldown_s:
            return HostLoadSample(
                host_cpu_pct=None,
                process_cpu_pct=None,
                active_work=0,
                seconds_since_last_work=since_last,
                is_idle=False,
                reason="solve_cooldown",
            )

        if self._cpu_sampler is not None:
            host_cpu = self._cpu_sampler()
            proc_cpu = None
        else:
            host_cpu, proc_cpu = sample_host_cpu_pct(
                self._cpu_sample_interval_s, stop_event=stop_event
            )

        if host_cpu is not None and host_cpu > max_host_cpu_pct:
            return HostLoadSample(
                host_cpu_pct=host_cpu,
                process_cpu_pct=proc_cpu,
                active_work=0,
                seconds_since_last_work=since_last,
                is_idle=False,
                reason=f"high_host_cpu:{host_cpu:.1f}%",
            )

        return HostLoadSample(
            host_cpu_pct=host_cpu,
            process_cpu_pct=proc_cpu,
            active_work=0,
            seconds_since_last_work=since_last,
            is_idle=True,
            reason=None,
        )


# ---------------------------------------------------------------------------
# Idle-aware Auto-Update Scheduler
# ---------------------------------------------------------------------------


class OtaAutoUpdateScheduler:
    """Background daemon thread that checks for OTA catalog updates only when idle."""

    def __init__(
        self,
        sync_client: OtaRemoteSyncClient,
        config: OtaAutoUpdateConfig | None = None,
        *,
        load_probe: HostLoadProbe | None = None,
        on_applied: Callable[[dict[str, Any]], None] | None = None,
        monotonic_fn: Callable[[], float] = time.monotonic,
        jitter_fn: Callable[[float, float], float] | None = None,
    ) -> None:
        self._sync_client = sync_client
        self._config = config or OtaAutoUpdateConfig.from_env(
            has_remote_url=bool(sync_client.config.manifest_url)
        )
        self._load_probe = load_probe or HostLoadProbe(
            cpu_sample_interval_s=self._config.cpu_sample_interval_s,
            monotonic_fn=monotonic_fn,
        )
        self._on_applied = on_applied
        self._monotonic = monotonic_fn
        self._jitter_fn = jitter_fn or random.uniform

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._started_monotonic: float = self._monotonic()
        self._startup_grace_until: float = self._started_monotonic + self._config.startup_delay_s
        self._next_check_monotonic: float = self._startup_grace_until

        self._checks_completed: int = 0
        self._deferred_count: int = 0
        self._consecutive_defers: int = 0
        self._last_check_at: str = ""
        self._last_result_status: str = ""
        self._last_deferred_reason: str | None = None
        self._last_error: str | None = None
        self._last_load_sample: HostLoadSample | None = None

    @property
    def enabled(self) -> bool:
        return self._config.enabled and bool(self._sync_client.config.manifest_url)

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        """Start the background daemon thread if enabled. Returns True if started."""
        if not self.enabled:
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop_event.clear()
            now = self._monotonic()
            self._started_monotonic = now
            self._startup_grace_until = now + self._config.startup_delay_s
            self._next_check_monotonic = self._startup_grace_until
            self._thread = threading.Thread(
                target=self._run_loop,
                name="eprjphys-ota-scheduler",
                daemon=True,
            )
            self._thread.start()
            return True

    def stop(self, *, timeout_s: float = 2.0) -> None:
        """Signal the background thread to exit cleanly and join it."""
        self._stop_event.set()
        with self._lock:
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout_s)
        with self._lock:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None

    def _compute_next_interval(self) -> float:
        base = max(0.01, self._config.check_interval_s)
        jr = max(0.0, min(self._config.jitter_ratio, 0.5))
        if jr <= 0.0:
            return base
        return max(0.01, base * (1.0 + self._jitter_fn(-jr, jr)))

    def _compute_defer_backoff(self, consecutive: int) -> float:
        base = max(0.01, self._config.defer_backoff_base_s)
        cap = max(base, self._config.defer_backoff_max_s)
        exp = min(consecutive - 1, 10)
        return min(cap, base * (2.0 ** max(0, exp)))

    def run_once_if_idle(self, *, ignore_startup_grace: bool = False) -> dict[str, Any]:
        """Run a single idle-gated OTA check cycle (safe for both thread and unit tests)."""
        now = self._monotonic()
        if not ignore_startup_grace and now < self._startup_grace_until:
            remaining = max(0.0, self._startup_grace_until - now)
            with self._lock:
                self._deferred_count += 1
                self._last_deferred_reason = "startup_grace"
            return {
                "ok": True,
                "action": "deferred",
                "reason": "startup_grace",
                "retry_in_s": remaining,
            }

        sample = self._load_probe.evaluate(
            max_host_cpu_pct=self._config.max_host_cpu_pct,
            solve_cooldown_s=self._config.solve_cooldown_s,
            stop_event=self._stop_event,
        )
        if not sample.is_idle:
            with self._lock:
                self._last_load_sample = sample
                self._deferred_count += 1
                self._consecutive_defers += 1
                self._last_deferred_reason = sample.reason or "host_busy"
                backoff = self._compute_defer_backoff(self._consecutive_defers)
                self._next_check_monotonic = self._monotonic() + backoff
            return {
                "ok": True,
                "action": "deferred",
                "reason": sample.reason or "host_busy",
                "retry_in_s": backoff,
                "load": sample.to_dict(),
            }

        try:
            result = self._sync_client.sync(skip_if_unchanged=True)
            err_msg: str | None = None
            res_status = str(result.get("status") or ("ok" if result.get("ok") else "failed"))
        except OtaCatalogStoreError as exc:
            result = {"ok": False, "status": "error", "error_code": exc.code, "error": str(exc)}
            err_msg = f"{exc.code}: {exc}"
            res_status = "error"
        except Exception as exc:
            result = {
                "ok": False,
                "status": "error",
                "error_code": "OTA_SYNC_ERROR",
                "error": str(exc),
            }
            err_msg = str(exc)
            res_status = "error"

        next_interval = self._compute_next_interval()
        with self._lock:
            self._last_load_sample = sample
            self._checks_completed += 1
            self._consecutive_defers = 0
            self._last_check_at = _utc_iso_now()
            self._last_result_status = res_status
            self._last_error = err_msg
            self._next_check_monotonic = self._monotonic() + next_interval

        if result.get("ok") and result.get("status") == "applied" and self._on_applied is not None:
            with contextlib.suppress(Exception):
                self._on_applied(result)

        return {
            "ok": bool(result.get("ok")),
            "action": "checked",
            "result": result,
            "next_check_in_s": next_interval,
            "load": sample.to_dict(),
        }

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                target = self._next_check_monotonic
            wait_s = max(0.0, target - self._monotonic())
            if wait_s > 0.0 and self._stop_event.wait(wait_s):
                break
            if self._stop_event.is_set():
                break
            self.run_once_if_idle(ignore_startup_grace=False)

    def status(self) -> dict[str, Any]:
        now = self._monotonic()
        with self._lock:
            running = self._thread is not None and self._thread.is_alive()
            in_grace = now < self._startup_grace_until
            next_in = max(0.0, self._next_check_monotonic - now) if running else None
            return {
                "enabled": self.enabled,
                "running": running,
                "startup_delay_s": self._config.startup_delay_s,
                "check_interval_s": self._config.check_interval_s,
                "max_host_cpu_pct": self._config.max_host_cpu_pct,
                "solve_cooldown_s": self._config.solve_cooldown_s,
                "in_startup_grace": in_grace,
                "checks_completed": self._checks_completed,
                "deferred_count": self._deferred_count,
                "consecutive_defers": self._consecutive_defers,
                "last_check_at": self._last_check_at,
                "last_result_status": self._last_result_status,
                "last_deferred_reason": self._last_deferred_reason,
                "last_error": self._last_error,
                "next_check_in_s": round(next_in, 1) if next_in is not None else None,
                "last_load_sample": (
                    self._last_load_sample.to_dict() if self._last_load_sample is not None else None
                ),
            }


__all__ = [
    "DEFAULT_CHECK_INTERVAL_S",
    "DEFAULT_DEFER_BACKOFF_BASE_S",
    "DEFAULT_DEFER_BACKOFF_MAX_S",
    "DEFAULT_JITTER_RATIO",
    "DEFAULT_MAX_HOST_CPU_PCT",
    "DEFAULT_SOLVE_COOLDOWN_S",
    "DEFAULT_STARTUP_DELAY_S",
    "OTA_AUTO_UPDATE_ENV",
    "OTA_CHECK_INTERVAL_ENV",
    "OTA_MAX_HOST_CPU_ENV",
    "OTA_SOLVE_COOLDOWN_ENV",
    "OTA_STARTUP_DELAY_ENV",
    "HostLoadProbe",
    "HostLoadSample",
    "OtaAutoUpdateConfig",
    "OtaAutoUpdateScheduler",
    "sample_host_cpu_pct",
]
