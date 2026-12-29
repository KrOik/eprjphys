"""Startup regression tests for lazy MCP imports and on-demand iframe builds."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TESTS_DIR = REPO_ROOT / "tests"
IFRAME_HTML = REPO_ROOT / "jlc-extension" / "iframe" / "index.html"


def test_importing_conftest_does_not_load_mcp_stack() -> None:
    """Importing tests/conftest.py must not eagerly load anyio, mcp, or eprjphys.mcp.server."""
    probe = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(TESTS_DIR)!r})\n"
        "import conftest\n"
        "loaded = {\n"
        "    mod: (mod in sys.modules)\n"
        "    for mod in ('anyio', 'mcp', 'eprjphys.mcp.server', 'eprjphys.naming')\n"
        "}\n"
        "print(json.dumps(loaded))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    loaded = json.loads(proc.stdout.strip())
    assert loaded == {
        "anyio": False,
        "mcp": False,
        "eprjphys.mcp.server": False,
        "eprjphys.naming": False,
    }, loaded


def test_conftest_direct_imports_and_lazy_getattr_work() -> None:
    """Direct imports of MCP helpers and STANDARD_TOOL_NAMES remain fully compatible."""
    probe = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(TESTS_DIR)!r})\n"
        "import conftest\n"
        "from conftest import (\n"
        "    McpSyncTestClient,\n"
        "    STANDARD_TOOL_NAMES,\n"
        "    open_mcp_session,\n"
        "    parse_call_tool_dict,\n"
        ")\n"
        "unknown_raised = False\n"
        "try:\n"
        "    _ = conftest.__getattr__('NO_SUCH_SYMBOL_XYZ')\n"
        "except AttributeError:\n"
        "    unknown_raised = True\n"
        "print(json.dumps({\n"
        "    'is_frozenset': isinstance(STANDARD_TOOL_NAMES, frozenset),\n"
        "    'count': len(STANDARD_TOOL_NAMES),\n"
        "    'has_unsafe': any(n.startswith('eprjphys_unsafe_') for n in STANDARD_TOOL_NAMES),\n"
        "    'client_callable': callable(McpSyncTestClient),\n"
        "    'session_callable': callable(open_mcp_session),\n"
        "    'parser_callable': callable(parse_call_tool_dict),\n"
        "    'unknown_raised': unknown_raised,\n"
        "}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    res = json.loads(proc.stdout.strip())
    assert res["is_frozenset"] is True
    assert res["count"] > 0
    assert res["has_unsafe"] is False
    assert res["client_callable"] is True
    assert res["session_callable"] is True
    assert res["parser_callable"] is True
    assert res["unknown_raised"] is True


def test_collection_hook_triggers_iframe_build_only_when_needed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pytest_collection_modifyitems triggers _ensure_iframe_built only on iframe/fixture match."""
    import conftest

    calls: list[str] = []
    monkeypatch.setattr(conftest, "_ensure_iframe_built", lambda: calls.append("built"))

    plain_file = tmp_path / "test_plain_math.py"
    plain_file.write_text("def test_add():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    conftest.pytest_collection_modifyitems([SimpleNamespace(path=plain_file, fixturenames=())])
    assert calls == []

    fixture_item = SimpleNamespace(path=plain_file, fixturenames=("built_iframe",))
    conftest.pytest_collection_modifyitems([fixture_item])
    assert calls == ["built"]

    calls.clear()
    iframe_file = tmp_path / "test_panel_helper.py"
    iframe_file.write_text("from test_iframe_dialog_surfaces import load\n", encoding="utf-8")
    conftest.pytest_collection_modifyitems([SimpleNamespace(path=iframe_file, fixturenames=())])
    assert calls == ["built"]


def test_pytest_subprocess_skips_and_builds_iframe_on_demand() -> None:
    """Non-iframe pytest runs skip build_iframe.py; iframe runs build index.html on demand."""
    original_bytes = IFRAME_HTML.read_bytes() if IFRAME_HTML.is_file() else None
    try:
        if IFRAME_HTML.is_file():
            IFRAME_HTML.unlink()

        # 1. Pure-math non-iframe test must NOT build jlc-extension/iframe/index.html.
        proc_non_iframe = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/test_fab_tolerance.py", "-q"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_non_iframe.returncode == 0, proc_non_iframe.stdout + proc_non_iframe.stderr
        assert not IFRAME_HTML.exists(), "Non-iframe pytest run should not build iframe/index.html"

        # 2. Iframe test must build jlc-extension/iframe/index.html on demand and pass.
        proc_iframe = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "tests/test_build_iframe.py::test_generated_index_html_matches_assembled_sources",
                "-q",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_iframe.returncode == 0, proc_iframe.stdout + proc_iframe.stderr
        assert IFRAME_HTML.is_file(), "Iframe pytest run should build iframe/index.html"
    finally:
        if original_bytes is not None:
            IFRAME_HTML.write_bytes(original_bytes)
        elif IFRAME_HTML.is_file():
            IFRAME_HTML.unlink()
