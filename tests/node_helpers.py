"""Shared Node.js subprocess helpers for UI and extension contract tests."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest


def run_node(
    script: str,
    *,
    cwd: Path | str | None = None,
    timeout: float = 30.0,
    use_eval: bool = False,
    script_path: Path | None = None,
    args: Sequence[str | Path] = (),
) -> subprocess.CompletedProcess[str]:
    """Execute a Node.js script, skipping cleanly if ``node`` is unavailable."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")

    str_args = [str(a) for a in args]
    if script_path is not None:
        script_path.write_text(script, encoding="utf-8")
        cmd = [node, str(script_path), *str_args]
        stdin_text: str | None = None
    elif use_eval:
        cmd = [node, "-e", script, *str_args]
        stdin_text = None
    else:
        cmd = [node, "-", *str_args]
        stdin_text = script

    proc = subprocess.run(
        cmd,
        input=stdin_text,
        cwd=str(cwd) if cwd is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Node failed (exit {proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    return proc


def run_node_json(
    script: str,
    *,
    cwd: Path | str | None = None,
    timeout: float = 30.0,
    use_eval: bool = False,
    script_path: Path | None = None,
    args: Sequence[str | Path] = (),
) -> Any:
    """Execute a Node.js script and parse its stdout as JSON."""
    proc = run_node(
        script,
        cwd=cwd,
        timeout=timeout,
        use_eval=use_eval,
        script_path=script_path,
        args=args,
    )
    return json.loads(proc.stdout.strip())
