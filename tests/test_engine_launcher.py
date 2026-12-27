"""Double-click engine launcher and release-zip extras (no Nuitka build required)."""

from __future__ import annotations

import io
import sys
import zipfile
from pathlib import Path

import pytest

from eprjphys.server import daemon as daemon_mod
from eprjphys.server.launcher import (
    is_frozen_build,
    maybe_run_double_click_launcher,
    run_double_click_launcher,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _status(state: str, cfg: daemon_mod.DaemonConfig) -> daemon_mod.DaemonStatus:
    return daemon_mod.DaemonStatus(
        state=state, ok=state == "running", host=cfg.host, port=cfg.port
    )


def _cfg(tmp_path: Path) -> daemon_mod.DaemonConfig:
    return daemon_mod.DaemonConfig(log_path=tmp_path / "daemon.log")


def test_launcher_starts_daemon_when_offline(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    calls: list[str] = []
    out = io.StringIO()
    rc = run_double_click_launcher(
        cfg,
        probe=lambda c: _status("offline", c),
        starter=lambda c: calls.append("start") or _status("running", c),
        out=out,
        sleep=lambda _s: None,
    )
    assert rc == 0
    assert calls == ["start"]
    text = out.getvalue()
    assert "已在后台启动" in text and "127.0.0.1:49620" in text
    assert "停止 EprjPhys 引擎" in text


def test_launcher_reports_already_running_without_starting(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    out = io.StringIO()
    rc = run_double_click_launcher(
        cfg,
        probe=lambda c: _status("running", c),
        starter=lambda c: pytest.fail("must not start a second daemon"),
        out=out,
        sleep=lambda _s: None,
    )
    assert rc == 0
    assert "已在运行" in out.getvalue()


@pytest.mark.parametrize("failure", ["foreign_port", "timeout"])
def test_launcher_failure_shows_reason_and_log_then_waits(tmp_path: Path, failure: str) -> None:
    cfg = _cfg(tmp_path)
    out = io.StringIO()
    waited: list[bool] = []

    def starter(c: daemon_mod.DaemonConfig) -> daemon_mod.DaemonStatus:
        raise daemon_mod.DaemonStartTimeoutError("timed out", code="DAEMON_START_TIMEOUT")

    probe_state = "foreign_port" if failure == "foreign_port" else "offline"
    rc = run_double_click_launcher(
        cfg,
        probe=lambda c: _status(probe_state, c),
        starter=starter,
        out=out,
        sleep=lambda _s: None,
        wait_for_enter=lambda: waited.append(True),
    )
    assert rc == 1
    assert waited == [True]
    text = out.getvalue()
    assert "启动失败" in text
    assert str(cfg.resolved_log_path()) in text
    if failure == "foreign_port":
        assert "已被其他程序占用" in text
    else:
        assert "没有就绪" in text


def test_maybe_launcher_only_for_frozen_no_arg(tmp_path: Path) -> None:
    called: list[bool] = []

    def fake_run(**_kw: object) -> int:
        called.append(True)
        return 0

    # Non-frozen or with arguments: falls through to the normal CLI.
    assert maybe_run_double_click_launcher([], frozen=False) is None
    assert maybe_run_double_click_launcher(["daemon", "status"], frozen=True) is None
    assert called == []

    rc = maybe_run_double_click_launcher(
        [],
        frozen=True,
        config=_cfg(tmp_path),
        probe=lambda c: _status("running", c),
        out=io.StringIO(),
        sleep=lambda _s: None,
    )
    assert rc == 0


def test_is_frozen_build_detects_nuitka_globals() -> None:
    assert is_frozen_build({"__compiled__": object()}) is True
    assert is_frozen_build({}) is bool(getattr(sys, "frozen", False))


def _load_adapter():
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    pytest.importorskip("release_shield", reason="Optional release tooling is not installed")
    from release_shield import windows_engine_adapter

    return windows_engine_adapter


def test_release_extras_written_with_crlf_utf8_and_demo(tmp_path: Path) -> None:
    adapter = _load_adapter()
    dist = tmp_path / "dist"
    demo = tmp_path / "demo.epro2"
    demo.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    warnings: list[str] = []
    info = adapter.write_release_extras(dist, demo_board_source=demo, warnings=warnings)
    assert warnings == []
    assert info["demo_board"] == "copied"

    start = (dist / adapter.ENGINE_START_CMD_NAME).read_bytes()
    stop = (dist / adapter.ENGINE_STOP_CMD_NAME).read_bytes()
    for raw in (start, stop):
        assert not raw.startswith(b"\xef\xbb\xbf"), "cmd files must not carry a BOM"
        assert raw.startswith(b"@echo off\r\nchcp 65001")
        assert b"\n" not in raw.replace(b"\r\n", b"")
    assert b"daemon stop" in stop
    assert (dist / adapter.DEMO_BOARD_DIR_NAME / adapter.DEMO_BOARD_FILE_NAME).is_file()
    guide = (dist / adapter.QUICK_START_TXT_NAME).read_bytes().decode("utf-8-sig")
    assert "双击" in guide and "外部交互权限" in guide and adapter.DEMO_BOARD_FILE_NAME in guide

    (dist / adapter.ENGINE_EXE_NAME).write_bytes(b"MZ")
    zip_path = tmp_path / "out.zip"
    adapter._zip_dist_dir(dist, zip_path)
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        infos = {i.filename: i for i in zf.infolist()}
    assert adapter.ENGINE_START_CMD_NAME in names
    assert f"{adapter.DEMO_BOARD_DIR_NAME}/{adapter.DEMO_BOARD_FILE_NAME}" in names
    assert infos[adapter.ENGINE_START_CMD_NAME].flag_bits & 0x800, "UTF-8 name flag"


def test_release_extras_skip_missing_demo_with_warning(tmp_path: Path) -> None:
    adapter = _load_adapter()
    warnings: list[str] = []
    info = adapter.write_release_extras(
        tmp_path / "dist", demo_board_source=tmp_path / "nope.epro2", warnings=warnings
    )
    assert info["demo_board"] == "missing"
    assert warnings and "Demo board not found" in warnings[0]
    guide = (tmp_path / "dist" / adapter.QUICK_START_TXT_NAME).read_text(encoding="utf-8-sig")
    assert adapter.DEMO_BOARD_FILE_NAME not in guide


def test_nuitka_entry_template_dispatches_launcher_on_no_args() -> None:
    adapter = _load_adapter()
    tpl = adapter._NUITKA_ENTRY_TEMPLATE
    assert "maybe_run_double_click_launcher" in tpl
    assert "len(sys.argv) == 1" in tpl
    compile(tpl, "eprjphys_entry.py", "exec")
