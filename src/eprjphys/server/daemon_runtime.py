"""Version, filesystem lock and verified process helpers shared by startup and upgrades."""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import psutil

DAEMON_SERVICE_NAME: str = "eprjphys-daemon"
_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")


class EngineUpgradeError(RuntimeError):
    """Base error for engine upgrade validation, locking, or staging."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "UPGRADE_FAILED",
        user_message: str = "引擎后台更新未能完成，已保留当前可用版本。",
        http_status: int = 400,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.user_message = user_message
        self.http_status = http_status


class EngineUpgradeLockBusyError(EngineUpgradeError):
    """Raised when another process holds an active non-stale upgrade lock past timeout."""

    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            code="UPGRADE_LOCK_BUSY",
            user_message="另一个本地引擎更新任务正在执行，请稍候自动完成。",
            http_status=409,
        )


def default_runtime_dir() -> Path:
    """Return per-user runtime state directory (`%LOCALAPPDATA%/eprjphys/runtime` or `~/.cache`)."""
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or str(Path.home()))
        return base / "eprjphys" / "runtime"
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else (Path.home() / ".cache")
    return base / "eprjphys" / "runtime"


def parse_semver_tuple(version: str | None) -> tuple[int, int, int] | None:
    """Parse `(major, minor, patch)` from a version string like `'0.4.2-dev+abc'`."""
    if not isinstance(version, str):
        return None
    match = _SEMVER_RE.match(version.strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def clean_display_version(version: str | None, base_version: str | None = None) -> str:
    """Return a clean user-facing version (`0.4.2` or `0.4.2-dev`) without build stamps."""
    raw = (version or base_version or "").strip()
    if not raw:
        return "0.0.0"
    no_stamp = raw.split("+", 1)[0].strip()
    if no_stamp.startswith(("v", "V")) and len(no_stamp) > 1 and no_stamp[1].isdigit():
        no_stamp = no_stamp[1:]
    return no_stamp or "0.0.0"


def _is_lock_owner_alive(
    meta: Mapping[str, Any],
    *,
    now_epoch: float,
    stale_after_s: float,
) -> bool:
    acquired_at = meta.get("acquired_at")
    if isinstance(acquired_at, (int, float)) and (now_epoch - float(acquired_at)) > stale_after_s:
        return False
    pid = meta.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        proc = psutil.Process(pid)
        if not proc.is_running():
            return False
        recorded_ct = meta.get("create_time")
        ct_drift = (
            isinstance(recorded_ct, (int, float))
            and abs(proc.create_time() - float(recorded_ct)) > 1.0
        )
        return not ct_drift
    except (psutil.Error, OSError):
        return False


@contextlib.contextmanager
def upgrade_file_lock(
    port: int,
    *,
    runtime_dir: Path | None = None,
    timeout_s: float = 30.0,
    stale_after_s: float = 120.0,
    poll_interval_s: float = 0.05,
):
    """Cross-process single-flight lockfile with PID + create_time + age stale-lock recovery."""
    rdir = runtime_dir if runtime_dir is not None else default_runtime_dir()
    rdir.mkdir(parents=True, exist_ok=True)
    lock_path = rdir / f"upgrade-{int(port)}.lock"
    token = secrets.token_hex(8)
    me_ct = 0.0
    with contextlib.suppress(psutil.Error, OSError):
        me_ct = psutil.Process(os.getpid()).create_time()
    payload = json.dumps(
        {
            "pid": os.getpid(),
            "create_time": me_ct,
            "acquired_at": round(time.time(), 3),
            "port": int(port),
            "token": token,
        },
        separators=(",", ":"),
    ).encode("utf-8")

    deadline = time.monotonic() + max(0.05, float(timeout_s))
    acquired = False
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            acquired = True
            break
        except FileExistsError:
            now_epoch = time.time()
            stale = False
            try:
                stat = lock_path.stat()
                raw_text = lock_path.read_text(encoding="utf-8")
                meta = json.loads(raw_text) if raw_text.strip() else None
                if isinstance(meta, dict):
                    stale = not _is_lock_owner_alive(
                        meta, now_epoch=now_epoch, stale_after_s=stale_after_s
                    )
                else:
                    stale = (now_epoch - stat.st_mtime) >= 1.5
            except (OSError, ValueError):
                with contextlib.suppress(OSError):
                    stale = (now_epoch - lock_path.stat().st_mtime) >= 1.5
            if stale:
                with contextlib.suppress(OSError):
                    lock_path.unlink(missing_ok=True)
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise EngineUpgradeLockBusyError(
                    f"Timed out after {timeout_s:.1f}s waiting for engine upgrade lock {lock_path}."
                ) from None
            time.sleep(min(poll_interval_s, max(0.01, remaining)))

    try:
        yield lock_path
    finally:
        if acquired:
            with contextlib.suppress(OSError, ValueError):
                current = json.loads(lock_path.read_text(encoding="utf-8"))
                if isinstance(current, dict) and current.get("token") == token:
                    lock_path.unlink(missing_ok=True)


def terminate_verified_daemon_tree(
    pid: int,
    *,
    recorded_create_time: float | None = None,
    timeout_s: float = 5.0,
) -> bool:
    """Safely terminate a verified standalone `eprjphys` daemon PID (+ Windows venv shim parent)."""
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        proc = psutil.Process(pid)
        if not proc.is_running():
            return True
        if (
            recorded_create_time is not None
            and abs(proc.create_time() - recorded_create_time) > 1.0
        ):
            return False
        if proc.username() != psutil.Process().username():
            return False
        argv = proc.cmdline()
    except (psutil.Error, OSError):
        return True

    if "-m" not in argv:
        return False
    idx = argv.index("-m") + 1
    if argv[idx : idx + 3] not in (
        ["eprjphys", "daemon", "run"],
        ["eprjphys", "engine", "foreground"],
    ):
        return False

    shim_parent: psutil.Process | None = None
    with contextlib.suppress(psutil.Error, OSError):
        parent = proc.parent()
        if (
            parent is not None
            and parent.pid != os.getpid()
            and parent.username() == psutil.Process().username()
        ):
            p_argv = parent.cmdline()
            if "-m" in p_argv:
                p_idx = p_argv.index("-m") + 1
                if p_argv[p_idx : p_idx + 3] == argv[idx : idx + 3]:
                    shim_parent = parent

    children: list[psutil.Process] = []
    with contextlib.suppress(psutil.Error, OSError):
        children = [c for c in proc.children(recursive=True) if c.pid != os.getpid()]

    for target in (*children, proc):
        with contextlib.suppress(psutil.Error, OSError):
            target.terminate()

    half_wait = max(0.2, min(3.0, float(timeout_s) * 0.6))
    _, alive = psutil.wait_procs([*children, proc], timeout=half_wait)
    for target in alive:
        with contextlib.suppress(psutil.Error, OSError):
            target.kill()
    if alive:
        psutil.wait_procs(alive, timeout=max(0.2, float(timeout_s) - half_wait))

    if shim_parent is not None:
        with contextlib.suppress(psutil.Error, OSError):
            if shim_parent.is_running():
                shim_parent.wait(timeout=0.5)
        with contextlib.suppress(psutil.Error, OSError):
            if shim_parent.is_running():
                shim_parent.terminate()
                shim_parent.wait(timeout=1.0)
    return True


def has_uri_launcher_registered() -> bool:
    """Return True if Windows `eprjphys://` per-user URI protocol points to an existing exe."""
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Classes\eprjphys\shell\open\command",
        ) as key:
            raw_cmd, _ = winreg.QueryValueEx(key, "")
        if not isinstance(raw_cmd, str) or not raw_cmd.strip():
            return False
        cmd = raw_cmd.strip()
        exe_str = cmd[1:].split('"', 1)[0] if cmd.startswith('"') else cmd.split(None, 1)[0]
        return bool(exe_str) and Path(exe_str).is_file()
    except OSError:
        return False
