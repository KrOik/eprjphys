"""Regression tests for Workstream 1: dependency declarations, Playwright decoupling,
`kit doctor` browser diagnostics, and `board_sanity` render error surfacing.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from eprjphys.cli.main import main as cli_main
from eprjphys.mcp import board_image
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.routers import board_router, kit_router
from eprjphys.mcp.toolsets import McpAppBuilder
from eprjphys.orchestration import commands as orch_commands
from eprjphys.report import browser_runtime
from eprjphys.services import kit_service

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src" / "eprjphys"
DEMO_BOARD = SRC_ROOT / "demo" / "eprjphys_demo.epro2"

_IMPORT_TO_DIST: dict[str, str] = {
    "anyio": "anyio",
    "httpx2": "httpx2",
    "mcp": "mcp",
    "mcp_types": "mcp-types",
    "numpy": "numpy",
    "playwright": "playwright",
    "psutil": "psutil",
    "pyamg": "pyamg",
    "pyclipper": "pyclipper",
    "pydantic": "pydantic",
    "pydantic_core": "pydantic-core",
    "pypardiso": "pypardiso",
    "scipy": "scipy",
    "shapely": "shapely",
    "skfem": "scikit-fem",
    "starlette": "starlette",
    "threadpoolctl": "threadpoolctl",
    "yaml": "pyyaml",
}


def _norm_dist(spec: str) -> str:
    head = re.split(r"[<>=!~;\[\s]", spec.strip(), maxsplit=1)[0]
    return re.sub(r"[-_.]+", "-", head).lower()


def _is_type_checking_guard(expr: ast.expr) -> bool:
    if isinstance(expr, ast.Name) and expr.id == "TYPE_CHECKING":
        return True
    if isinstance(expr, ast.Attribute) and expr.attr == "TYPE_CHECKING":
        return True
    if isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.And):
        return any(_is_type_checking_guard(v) for v in expr.values)
    return False


class _ImportScanner(ast.NodeVisitor):
    def __init__(self) -> None:
        self.depth: int = 0
        self.eager: set[str] = set()
        self.all_imports: set[str] = set()

    def _record(self, root_mod: str) -> None:
        self.all_imports.add(root_mod)
        if self.depth == 0:
            self.eager.add(root_mod)

    def visit_If(self, node: ast.If) -> None:
        if _is_type_checking_guard(node.test):
            for stmt in node.orelse:
                self.visit(stmt)
            return
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.depth += 1
        self.generic_visit(node)
        self.depth -= 1

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.depth += 1
        self.generic_visit(node)
        self.depth -= 1

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._record(alias.name.split(".")[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level == 0 and node.module:
            self._record(node.module.split(".")[0])


def test_pyproject_declares_all_direct_production_imports_and_optional_playwright() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    core_deps = {_norm_dist(spec) for spec in project["dependencies"]}
    optional_groups = {
        group: {_norm_dist(spec) for spec in specs}
        for group, specs in project.get("optional-dependencies", {}).items()
    }
    all_optional = set().union(*optional_groups.values())

    # Required direct production dependencies explicitly declared in core dependencies.
    for required_pkg in (
        "anyio",
        "httpx2",
        "mcp",
        "mcp-types",
        "pydantic",
        "pydantic-core",
        "starlette",
    ):
        assert required_pkg in core_deps, (
            f"{required_pkg} must be declared in [project].dependencies"
        )

    assert "anyio" not in optional_groups.get("dev", set())

    # Playwright moved out of core dependencies into optional render (+ dev for test suites).
    assert "playwright" not in core_deps
    assert "playwright" in optional_groups.get("render", set())
    assert "playwright" in optional_groups.get("dev", set())

    # Cross-check every third-party import across src/eprjphys/**/*.py.
    stdlib = sys.stdlib_module_names | {"eprjphys", "__future__"}
    eager_third_party: dict[str, list[str]] = {}
    all_third_party: dict[str, list[str]] = {}

    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        rel = py_file.relative_to(REPO_ROOT).as_posix()
        scanner = _ImportScanner()
        scanner.visit(ast.parse(py_file.read_text(encoding="utf-8"), filename=rel))
        for mod in scanner.all_imports - stdlib:
            all_third_party.setdefault(mod, []).append(rel)
        for mod in scanner.eager - stdlib:
            eager_third_party.setdefault(mod, []).append(rel)

    assert "playwright" not in eager_third_party, (
        f"Eager top-level playwright import forbidden: {eager_third_party.get('playwright')}"
    )

    for mod, files in sorted(eager_third_party.items()):
        dist = _norm_dist(_IMPORT_TO_DIST.get(mod, mod))
        assert dist in core_deps, (
            f"Eager production import {mod!r} (dist {dist!r}) in {files[:3]} "
            "is missing from [project].dependencies"
        )

    for mod, files in sorted(all_third_party.items()):
        dist = _norm_dist(_IMPORT_TO_DIST.get(mod, mod))
        assert dist in (core_deps | all_optional), (
            f"Production import {mod!r} (dist {dist!r}) in {files[:3]} "
            "is missing from pyproject.toml"
        )

    # Verify uv.lock root metadata matches pyproject.toml extras & core dependencies.
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    root_entry = next(pkg for pkg in lock["package"] if pkg["name"] == "eprjphys")
    locked_core = {_norm_dist(dep["name"]) for dep in root_entry.get("dependencies", [])}
    assert "playwright" not in locked_core
    for pkg in ("anyio", "httpx2", "mcp", "mcp-types", "pydantic", "pydantic-core", "starlette"):
        assert pkg in locked_core
    assert "render" in root_entry.get("optional-dependencies", {})

    # Verify all split PCB canvas JS assets required by board_image are packaged in wheel.
    force_include = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    for script_path in board_image.engine_script_paths():
        assert script_path.is_file(), f"Missing canvas script: {script_path}"
        assert f"eprjphys/mcp/{script_path.name}" in force_include.values()


def test_importing_and_running_doctor_when_playwright_uninstalled() -> None:
    code = r"""
import importlib.abc
import json
import sys

class _BlockPlaywright(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "playwright" or fullname.startswith("playwright."):
            raise ModuleNotFoundError("No module named 'playwright'")
        return None

sys.meta_path.insert(0, _BlockPlaywright())
for key in list(sys.modules):
    if key == "playwright" or key.startswith("playwright."):
        del sys.modules[key]

import eprjphys
import eprjphys.mcp.board_image
import eprjphys.orchestration.commands
import eprjphys.services.kit_service
from eprjphys.cli.main import main

assert main(["kit", "doctor"]) == 0
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src")
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=True,
    )
    payload = json.loads(proc.stdout)
    assert payload["packages"]["playwright"] is False
    render = payload["browser_render"]
    assert render["optional"] is True
    assert render["available"] is False
    assert render["package_installed"] is False
    assert render["browser_available"] is False
    assert render["status"] == "playwright_missing"
    assert 'eprjphys[render]' in render["install_hint"]
    assert "playwright install chromium" in render["install_hint"]


def test_kit_doctor_browser_diagnostics_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Playwright installed, but neither managed Chromium nor system browsers exist.
    empty_cache = tmp_path / "empty_pw_cache"
    empty_cache.mkdir()
    isolated_env = {
        "PLAYWRIGHT_BROWSERS_PATH": str(empty_cache),
        "EPRJPHYS_DISABLE_SYSTEM_BROWSERS": "1",
    }
    missing_browser = browser_runtime.inspect_browser_runtime(
        env=isolated_env,
        platform="linux",
        which_fn=lambda _cmd: None,
    )
    assert missing_browser.package_installed is True
    assert missing_browser.browser_available is False
    assert missing_browser.available is False
    assert missing_browser.status == "browser_missing"
    assert missing_browser.install_hint == "playwright install chromium"

    monkeypatch.setattr(orch_commands, "inspect_browser_runtime", lambda **_: missing_browser)
    monkeypatch.setattr(kit_service, "inspect_browser_runtime", lambda **_: missing_browser)
    doc_missing = orch_commands.run_doctor()
    assert doc_missing["packages"]["playwright"] is True
    assert doc_missing["browser_render"]["status"] == "browser_missing"
    assert doc_missing["browser_render"]["install_hint"] == "playwright install chromium"

    # Verify fallback kit_service.run_doctor() when pipeline is unavailable matches pipeline output.
    monkeypatch.setattr(kit_service, "_get_pipeline", lambda: None)
    fallback_doc = kit_service.run_doctor()
    assert fallback_doc["packages"]["playwright"] is True
    assert fallback_doc["browser_render"] == doc_missing["browser_render"]

    # 2. Playwright installed + managed Chromium executable present for the active revision.
    fake_pkg_dir = tmp_path / "fake_playwright"
    browsers_meta = fake_pkg_dir / "driver" / "package"
    browsers_meta.mkdir(parents=True)
    (browsers_meta / "browsers.json").write_text(
        json.dumps(
            {
                "browsers": [
                    {"name": "chromium-headless-shell", "revision": "9999"},
                    {"name": "chromium", "revision": "9999"},
                ]
            }
        ),
        encoding="utf-8",
    )
    fake_exe = (
        empty_cache
        / "chromium_headless_shell-9999"
        / "chrome-headless-shell-win64"
        / "chrome-headless-shell.exe"
    )
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_bytes(b"MZ")
    monkeypatch.setattr(
        browser_runtime,
        "_load_playwright_package",
        lambda: (SimpleNamespace(__file__=str(fake_pkg_dir / "__init__.py")), "1.66.1"),
    )
    ready = browser_runtime.inspect_browser_runtime(
        env=isolated_env,
        platform="win32",
        which_fn=lambda _cmd: None,
    )
    assert ready.available is True
    assert ready.package_installed is True
    assert ready.browser_available is True
    assert ready.browser_source == "playwright_chromium"
    assert ready.executable == "chrome-headless-shell.exe"
    assert str(tmp_path) not in json.dumps(ready.to_doctor_dict())
    assert "install_hint" not in ready.to_doctor_dict()

    # 3. verify_launch=True surfaces headless launch failure cleanly.
    monkeypatch.setattr(
        browser_runtime,
        "_run_headless_launch_probe",
        lambda _cands: (False, "Host is missing shared library libnss3.so"),
    )
    launch_failed = browser_runtime.inspect_browser_runtime(
        verify_launch=True,
        env=isolated_env,
        platform="win32",
        which_fn=lambda _cmd: None,
    )
    assert launch_failed.available is False
    assert launch_failed.browser_available is False
    assert launch_failed.status == "browser_launch_failed"
    assert "libnss3.so" in (launch_failed.error or "")
    assert launch_failed.install_hint == "playwright install chromium"


@pytest.mark.anyio
async def test_mcp_kit_doctor_and_board_sanity_diagnostic_surfacing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from contextlib import asynccontextmanager

    import anyio
    from mcp import ClientSession
    from mcp.shared.memory import create_client_server_memory_streams

    @asynccontextmanager
    async def _open_session():
        runtime = McpRuntimeContext(dynamic_toolsets=False)
        server = McpAppBuilder().include_routers((board_router, kit_router)).build(runtime)
        async with create_client_server_memory_streams() as (client_streams, server_streams):
            client_read, client_write = client_streams
            server_read, server_write = server_streams
            init_opts = server.create_initialization_options()
            async with anyio.create_task_group() as tg:
                tg.start_soon(server.run, server_read, server_write, init_opts, True)
                try:
                    async with ClientSession(
                        client_read,
                        client_write,
                        validate_tool_results=True,
                    ) as sess:
                        await sess.initialize()
                        yield sess
                finally:
                    await client_write.aclose()
                    await server_write.aclose()

    # CLI kit doctor returns exit code 0 even when optional browser rendering is missing.
    pw_missing = browser_runtime.BrowserRenderStatus(
        optional=True,
        available=False,
        package_installed=False,
        playwright_version=None,
        browser_available=False,
        browser_source=None,
        executable=None,
        status="playwright_missing",
        install_hint=browser_runtime.INSTALL_RENDER_PACKAGE_HINT,
    )
    monkeypatch.setattr(orch_commands, "inspect_browser_runtime", lambda **_: pw_missing)
    assert cli_main(["kit", "doctor"]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["browser_render"]["status"] == "playwright_missing"

    async with _open_session() as session:
        # MCP kit doctor exposes browser_render block.
        doc_res = await session.call_tool("eprjphys_kit_doctor", {})
        assert not doc_res.is_error
        assert doc_res.structured_content is not None
        assert doc_res.structured_content["browser_render"]["status"] == "playwright_missing"

        # Case A: include_image=False -> render_skipped without layout or layout_unavailable.
        skipped = await session.call_tool(
            "eprjphys_board_validate",
            {"board_path": str(DEMO_BOARD), "include_image": False},
        )
        assert not skipped.is_error
        sc_skip = skipped.structured_content
        assert sc_skip is not None and sc_skip["valid_parse"] is True
        assert sc_skip["layout_status"] == "render_skipped"
        assert sc_skip["layout_diagnostics"]["status"] == "render_skipped"
        assert "layout" not in sc_skip
        assert "layout_unavailable" not in sc_skip

        # Case B: Playwright package missing -> clean degradation + specific reason.
        monkeypatch.setattr(board_image, "inspect_browser_runtime", lambda **_: pw_missing)
        res_no_pw = await session.call_tool(
            "eprjphys_board_validate",
            {"board_path": str(DEMO_BOARD)},
        )
        assert not res_no_pw.is_error
        sc_no_pw = res_no_pw.structured_content
        assert sc_no_pw is not None and sc_no_pw["valid_parse"] is True
        assert sc_no_pw["board_ref"].startswith("c_")
        assert sc_no_pw["layout_status"] == "playwright_missing"
        assert sc_no_pw["layout_diagnostics"]["status"] == "playwright_missing"
        assert sc_no_pw["layout_diagnostics"]["stage"] == "playwright_import"
        assert 'eprjphys[render]' in sc_no_pw["layout_diagnostics"]["install_hint"]
        assert "playwright_missing" in sc_no_pw["layout_unavailable"]
        assert "Request view=layout" not in sc_no_pw["layout_unavailable"]

        # Case C: Browser executable missing -> clean degradation + specific browser_missing reason.
        br_missing = browser_runtime.BrowserRenderStatus(
            optional=True,
            available=False,
            package_installed=True,
            playwright_version="1.66.1",
            browser_available=False,
            browser_source=None,
            executable=None,
            status="browser_missing",
            install_hint=browser_runtime.INSTALL_BROWSER_HINT,
        )
        monkeypatch.setattr(board_image, "inspect_browser_runtime", lambda **_: br_missing)
        res_no_br = await session.call_tool(
            "eprjphys_board_validate",
            {"board_path": str(DEMO_BOARD)},
        )
        assert not res_no_br.is_error
        sc_no_br = res_no_br.structured_content
        assert sc_no_br is not None and sc_no_br["valid_parse"] is True
        assert sc_no_br["layout_status"] == "browser_missing"
        assert sc_no_br["layout_diagnostics"]["status"] == "browser_missing"
        assert sc_no_br["layout_diagnostics"]["stage"] == "browser_discovery"
        assert sc_no_br["layout_diagnostics"]["install_hint"] == "playwright install chromium"
        assert "browser_missing" in sc_no_br["layout_unavailable"]

        # Case D: Scene build exception -> never silently swallowed; stage & message preserved.
        def _boom_scene(_board):
            raise RuntimeError("Synthetic polygon tessellation crash")

        monkeypatch.setattr(board_image, "build_pcb_scene", _boom_scene)
        res_scene_err = await session.call_tool(
            "eprjphys_board_validate",
            {"board_path": str(DEMO_BOARD)},
        )
        assert not res_scene_err.is_error
        sc_scene = res_scene_err.structured_content
        assert sc_scene is not None and sc_scene["valid_parse"] is True
        assert sc_scene["layout_status"] == "render_error"
        assert sc_scene["layout_diagnostics"] == {
            "status": "render_error",
            "stage": "scene_build",
            "error_type": "RuntimeError",
            "reason": "Synthetic polygon tessellation crash",
        }
        assert "Synthetic polygon tessellation crash" in sc_scene["layout_unavailable"]
