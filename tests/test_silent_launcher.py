"""Windows launcher and lifecycle regressions. Never contact the default endpoint."""

import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from eprjphys.server.daemon import _spawn_detached_process
from eprjphys.server.lifecycle import Lifecycle


def test_idle_exit_preserves_manual_ownership_and_waits_for_work(monkeypatch):
    monkeypatch.setenv("EPRJPHYS_IDLE_EXIT", "1")
    now = [0]
    life = Lifecycle(False, lambda: now[0])
    assert life.snapshot()["ownership"] == "manual"
    now[0] = 65
    life.touch("test", "mcp")
    assert not life.retire(False)
    life.touch("test", "mcp", release=True)
    assert not life.retire(True)
    now[0] += 20
    assert not life.retire(False)
    now[0] += 11
    assert life.retire(False)


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="Windows process creation")
def test_hidden_daemon_has_no_console_window(tmp_path):
    log = tmp_path / "daemon.log"
    child = _spawn_detached_process(
        [sys.executable, "-c", "import ctypes; print(ctypes.windll.kernel32.GetConsoleWindow())"],
        log_path=log,
    )
    assert child.wait(timeout=30) == 0
    assert log.read_text().strip() == "0"


@pytest.mark.skipif(os.name != "nt", reason="Windows GUI launcher")
def test_installed_gui_entry_preserves_pipes():
    launcher = Path(sys.executable).with_name("eprjphys-silent.exe")
    if not launcher.exists():
        pytest.skip("Install the wheel to test the generated GUI launcher")
    image = launcher.read_bytes()
    pe_offset = struct.unpack_from("<I", image, 60)[0]
    assert struct.unpack_from("<H", image, pe_offset + 24 + 68)[0] == 2
    proc = subprocess.run(
        [launcher, "mcp", "stdio", "--help"],
        input=b"",
        capture_output=True,
        timeout=90,
        check=True,
    )
    assert b"--port" in proc.stdout


@pytest.mark.integration
@pytest.mark.skipif(os.name != "nt", reason="Windows process creation")
def test_large_board_worker_uses_hidden_pipes(monkeypatch):
    from eprjphys.server.http_bridge import _LargeBoardWorker

    captured = {}

    def launch(command, **options):
        captured.update(options)
        return object()

    monkeypatch.setattr(subprocess, "Popen", launch)
    _LargeBoardWorker()._ensure_proc_locked()
    assert captured["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert captured["stdin"] == captured["stdout"] == subprocess.PIPE


def test_git_timeout_retries_without_a_console(monkeypatch, tmp_path):
    from eprjphys.server.build_info import get_git_short_hash

    calls = []

    def run(cmd, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(cmd, 2)
        return subprocess.CompletedProcess(cmd, 0, stdout="a1b2c3d\n")

    monkeypatch.delenv("EPRJPHYS_GIT_COMMIT", raising=False)
    monkeypatch.setattr(subprocess, "run", run)
    assert get_git_short_hash(tmp_path) == "a1b2c3d"
    assert len(calls) == 2
    for options in calls:
        assert options["stdin"] == subprocess.DEVNULL
        assert options["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
