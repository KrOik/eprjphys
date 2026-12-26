"""No-terminal "double-click" launcher for the compiled Windows engine.

When the Nuitka-compiled ``eprjphys.exe`` is started with **no arguments** (a
double-click in Explorer, the desktop shortcut, or the bundled launcher
``.cmd``), it behaves like ``eprjphys daemon start`` on the default loopback
endpoint: it starts the detached single-instance daemon (idempotent), prints a
short Chinese status line, keeps the console open for a few seconds and exits
``0``. On failure it prints a Chinese reason plus the daemon log path and waits
for Enter so the window does not vanish before the user can read it.

Non-frozen installs (``uv run eprjphys`` / pip console script) never reach this
module with an empty argv, so their argparse usage error stays unchanged.
"""

from __future__ import annotations

import contextlib
import io
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from eprjphys.server import daemon as daemon_mod

DOUBLE_CLICK_CLOSE_DELAY_S: float = 5.0
# A cold first start of the standalone bundle (antivirus scanning ~100 DLLs,
# numpy/scipy import) can take far longer than the CLI default of 10 s.
DOUBLE_CLICK_START_TIMEOUT_S: float = 60.0
STOP_SCRIPT_LABEL: str = "停止 EprjPhys 引擎.cmd"

StatusProbe = Callable[[daemon_mod.DaemonConfig], daemon_mod.DaemonStatus]
DaemonStarter = Callable[[daemon_mod.DaemonConfig], daemon_mod.DaemonStatus]
Spawner = Callable[[Sequence[str], Path, Mapping[str, str] | None], Any]


def is_frozen_build(entry_globals: Mapping[str, Any] | None = None) -> bool:
    """Return True inside a Nuitka-compiled or otherwise frozen executable.

    Nuitka defines ``__compiled__`` in the globals of every compiled module (it
    does not set ``sys.frozen``); PyInstaller-style freezers set ``sys.frozen``.
    *entry_globals* lets the entry script pass its own globals explicitly.
    """
    if entry_globals is not None and "__compiled__" in entry_globals:
        return True
    if "__compiled__" in globals():
        return True
    return bool(getattr(sys, "frozen", False))


def configure_utf8_console(streams: Sequence[Any] | None = None) -> None:
    """Switch stdout/stderr to UTF-8 with ``errors="replace"`` (best effort).

    Chinese Windows consoles default to code page 936; when output is
    redirected the locale encoding would otherwise raise or mangle text.
    """
    targets = streams if streams is not None else (sys.stdout, sys.stderr)
    for stream in targets:
        reconfigure = getattr(stream, "reconfigure", None)
        if not callable(reconfigure):
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            continue


def _endpoint(cfg: daemon_mod.DaemonConfig) -> str:
    return f"{cfg.host}:{cfg.port}"


def _seconds(value: float) -> str:
    return f"{value:g}"


def format_started_message(cfg: daemon_mod.DaemonConfig, close_delay_s: float) -> str:
    return (
        f"EprjPhys 本地引擎已在后台启动（{_endpoint(cfg)}）。"
        "现在可以回到嘉立创 EDA 打开面板，"
        f"本窗口将在 {_seconds(close_delay_s)} 秒后自动关闭。"
    )


def format_running_message(cfg: daemon_mod.DaemonConfig, close_delay_s: float) -> str:
    return (
        f"EprjPhys 本地引擎已在运行（{_endpoint(cfg)}），无需重复启动。"
        "现在可以回到嘉立创 EDA 打开面板，"
        f"本窗口将在 {_seconds(close_delay_s)} 秒后自动关闭。"
    )


def _failure_reason(exc: BaseException, cfg: daemon_mod.DaemonConfig) -> str:
    if isinstance(exc, daemon_mod.DaemonPortOccupiedError):
        return (
            f"端口 {_endpoint(cfg)} 已被其他程序占用（不是 EprjPhys 引擎）。"
            "请关闭占用该端口的程序后再双击重试。"
        )
    if isinstance(exc, daemon_mod.DaemonStartTimeoutError):
        return (
            f"EprjPhys 引擎在 {_seconds(cfg.start_timeout_s)} 秒内没有就绪，"
            "可能被安全软件拦截或首次启动较慢，请稍后再双击重试。"
        )
    detail = str(exc).strip() or type(exc).__name__
    return f"后台引擎没有成功启动：{detail}"


def _emit(stream: TextIO, text: str, *, end: str = "\n") -> None:
    try:
        stream.write(text + end)
        stream.flush()
    except (OSError, ValueError):
        pass


def _default_wait_for_enter() -> object:
    try:
        return input()
    except (EOFError, KeyboardInterrupt, OSError, RuntimeError):
        return None


def run_double_click_launcher(
    config: daemon_mod.DaemonConfig | None = None,
    *,
    probe: StatusProbe | None = None,
    starter: DaemonStarter | None = None,
    spawner: Spawner | None = None,
    out: TextIO | None = None,
    sleep: Callable[[float], None] = time.sleep,
    wait_for_enter: Callable[[], object] | None = None,
    close_delay_s: float = DOUBLE_CLICK_CLOSE_DELAY_S,
) -> int:
    """Start (or confirm) the detached daemon like ``daemon start``; return an exit code.

    ``probe`` defaults to :func:`daemon.status`; ``starter`` defaults to
    :func:`daemon.ensure_daemon` (with the optional ``spawner``). Returns ``0``
    once the daemon answers ``/status`` and ``1`` on any failure (after showing
    the Chinese reason, the log path, and waiting for Enter).
    """
    cfg = (
        config
        if config is not None
        else daemon_mod.DaemonConfig(start_timeout_s=DOUBLE_CLICK_START_TIMEOUT_S)
    )
    if out is None:
        configure_utf8_console()
        stream: TextIO = sys.stdout if sys.stdout is not None else io.StringIO()
    else:
        stream = out
    probe_fn = probe if probe is not None else daemon_mod.status
    log_path = cfg.resolved_log_path()

    _emit(stream, f"EprjPhys 本地引擎启动器：正在检查 {_endpoint(cfg)} ……")
    try:
        current = probe_fn(cfg)
        needs_upgrade = (
            current.state == "running"
            and isinstance(current.payload, Mapping)
            and daemon_mod._needs_rollover(current, daemon_mod.get_abi_fingerprint())
            and not daemon_mod.is_running_daemon_newer(current)
        )
        if current.state == "running" and not needs_upgrade:
            message = format_running_message(cfg, close_delay_s)
        else:
            if current.state == "foreign_port":
                raise daemon_mod.DaemonPortOccupiedError(
                    current.error or f"Port {_endpoint(cfg)} is occupied by another service.",
                    code="PORT_OCCUPIED",
                    http_status=current.http_status,
                    details=current.to_dict(),
                )
            _emit(
                stream,
                "检测到旧版后台引擎，正在自动切换到当前版本，请稍候……"
                if needs_upgrade
                else "正在后台启动 EprjPhys 本地引擎，首次启动可能需要几十秒，请稍候……",
            )
            if starter is not None:
                started = starter(cfg)
            else:
                started = daemon_mod.ensure_daemon(cfg, spawner=spawner, defer_if_busy=True)
            if started.state != "running":
                raise daemon_mod.DaemonError(
                    started.error or f"daemon state is {started.state!r} after start",
                    code="DAEMON_NOT_RUNNING",
                )
            message = format_started_message(cfg, close_delay_s)
    except Exception as exc:  # noqa: BLE001 - top-level UX boundary for a double-click
        _emit(stream, "")
        _emit(stream, f"启动失败：{_failure_reason(exc, cfg)}")
        _emit(stream, f"日志文件：{log_path}")
        _emit(stream, "按 Enter 键关闭本窗口……", end="")
        (wait_for_enter or _default_wait_for_enter)()
        return 1

    _emit(stream, message)
    _emit(
        stream,
        f"需要停止引擎时，双击同目录下的「{STOP_SCRIPT_LABEL}」"
        "（或在命令行运行 eprjphys.exe daemon stop）。",
    )
    with contextlib.suppress(KeyboardInterrupt):
        sleep(close_delay_s)
    return 0


def maybe_run_double_click_launcher(
    argv: Sequence[str],
    *,
    frozen: bool | None = None,
    entry_globals: Mapping[str, Any] | None = None,
    **launcher_kwargs: Any,
) -> int | None:
    """Run the double-click launcher only for a frozen build started without arguments.

    Returns ``None`` (caller falls through to the normal CLI) when *argv* is
    non-empty or the process is not a frozen/compiled build.
    """
    if len(argv) != 0:
        return None
    is_frozen = is_frozen_build(entry_globals) if frozen is None else bool(frozen)
    if not is_frozen:
        return None
    return run_double_click_launcher(**launcher_kwargs)


__all__ = [
    "DOUBLE_CLICK_CLOSE_DELAY_S",
    "DOUBLE_CLICK_START_TIMEOUT_S",
    "STOP_SCRIPT_LABEL",
    "configure_utf8_console",
    "format_running_message",
    "format_started_message",
    "is_frozen_build",
    "maybe_run_double_click_launcher",
    "run_double_click_launcher",
]
