"""Windowless Windows launcher. Preserve inherited MCP pipes and foreground CLI."""

import io
import os
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path


def main() -> int:
    with ExitStack() as streams:
        return _launch(streams)


def _launch(streams: ExitStack) -> int:
    if sys.stderr is None:
        log = Path(tempfile.gettempdir()) / "eprjphys-launcher.log"
        sys.stderr = streams.enter_context(log.open("a", encoding="utf-8", buffering=1))
    if sys.argv[1:3] == ["mcp", "stdio"]:
        if sys.stdin is None or sys.stdout is None:
            print("MCP stdio requires client pipes", file=sys.stderr)
            return 2
        os.environ.setdefault("EPRJPHYS_IDLE_EXIT", "1")
    if sys.stdout is None:
        sys.stdout = sys.stderr
    if sys.stdin is None:
        sys.stdin = io.StringIO()
    # Reuse the console interpreter for detached children with redirected streams.
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").is_file():
        sys.executable = str(exe.with_name("python.exe"))
    from eprjphys.cli.main import main as cli_main

    return cli_main(sys.argv[1:] or ["daemon", "start"])
