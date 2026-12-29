"""Unit tests for AST runtime dependency guard, git-index layout guard, and hygiene .mjs support."""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_script(script_name: str) -> Any:
    script_path = REPO_ROOT / "scripts" / script_name
    spec = importlib.util.spec_from_file_location(script_path.stem, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_files(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. check_runtime_dependencies.py
# ---------------------------------------------------------------------------


def test_runtime_dep_guard_clean_dag_and_ignores_type_checking(tmp_path: Path, capsys: Any) -> None:
    dep_mod = _load_script("check_runtime_dependencies.py")
    _write_files(
        tmp_path,
        {
            "src/eprjphys/__init__.py": "from eprjphys.core.ir import Board\n",
            "src/eprjphys/core/__init__.py": "",
            "src/eprjphys/core/ir.py": (
                "from __future__ import annotations\n"
                "import typing\n"
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n"
                "    from eprjphys.cli.main import CliApp\n"
                "if typing.TYPE_CHECKING:\n"
                "    from eprjphys.server.bridge import Server\n"
                "class Board: pass\n"
            ),
            "src/eprjphys/solvers/__init__.py": "",
            "src/eprjphys/solvers/dc.py": "from eprjphys.core.ir import Board\n",
            "src/eprjphys/adapters/__init__.py": (
                "from eprjphys.adapters.base import Adapter\n"
                "from eprjphys.adapters.cli_adapter import CliAdapter\n"
            ),
            "src/eprjphys/adapters/base.py": (
                "from typing import TYPE_CHECKING\n"
                "from eprjphys.core.ir import Board\n"
                "if TYPE_CHECKING:\n"
                "    from eprjphys.patching.models import Patch\n"
                "class Adapter: pass\n"
            ),
            "src/eprjphys/adapters/jlc.py": (
                "from eprjphys.core.ir import Board\ndef load(): pass\n"
            ),
            "src/eprjphys/adapters/cli_adapter.py": (
                "from eprjphys.adapters.base import Adapter\n"
                "from eprjphys.patching.models import Patch\n"
                "class CliAdapter(Adapter):\n"
                "    def run(self):\n"
                "        from eprjphys.adapters.jlc import load\n"
                "        return load()\n"
            ),
            "src/eprjphys/patching/__init__.py": "",
            "src/eprjphys/patching/models.py": "class Patch: pass\n",
            "src/eprjphys/patching/gate.py": (
                "from eprjphys.adapters.base import Adapter\n"
                "from eprjphys.patching.models import Patch\n"
            ),
            "src/eprjphys/report/__init__.py": "",
            "src/eprjphys/report/html.py": "from eprjphys.patching.models import Patch\n",
            "src/eprjphys/server/__init__.py": "",
            "src/eprjphys/server/bridge.py": (
                "from eprjphys.solvers.dc import Board\nclass Server: pass\n"
            ),
            "src/eprjphys/mcp/__init__.py": "",
            "src/eprjphys/mcp/tools.py": "from eprjphys.server.bridge import Server\n",
            "src/eprjphys/cli/__init__.py": "",
            "src/eprjphys/cli/main.py": (
                "from eprjphys.server.bridge import Server\nclass CliApp: pass\n"
            ),
        },
    )

    rc = dep_mod.main(["--root", str(tmp_path)])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["scope"] == "src/eprjphys"
    assert report["files"] == 20
    assert report["edges"] > 0
    assert report["cycles"] == []
    assert report["reverseLayerImports"] == []


def test_runtime_dep_guard_detects_cycles_and_intrapackage_cycle(
    tmp_path: Path, capsys: Any
) -> None:
    dep_mod = _load_script("check_runtime_dependencies.py")
    _write_files(
        tmp_path,
        {
            "src/eprjphys/__init__.py": "",
            "src/eprjphys/core/__init__.py": "",
            "src/eprjphys/core/a.py": "from .b import B\nclass A: pass\n",
            "src/eprjphys/core/b.py": "from eprjphys.core.c import C\nclass B: pass\n",
            "src/eprjphys/core/c.py": "from eprjphys.core.a import A\nclass C: pass\n",
            "src/eprjphys/adapters/__init__.py": (
                "from eprjphys.adapters.lceda import run\nfrom eprjphys.adapters.jlc import load\n"
            ),
            "src/eprjphys/adapters/jlc.py": "def load(): pass\n",
            "src/eprjphys/adapters/lceda.py": (
                "def run():\n    from eprjphys.adapters import jlc\n    return jlc.load()\n"
            ),
        },
    )

    rc = dep_mod.main(["--root", str(tmp_path)])
    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    assert [
        "src/eprjphys/core/a.py",
        "src/eprjphys/core/b.py",
        "src/eprjphys/core/c.py",
        "src/eprjphys/core/a.py",
    ] in report["cycles"]
    assert [
        "src/eprjphys/adapters/__init__.py",
        "src/eprjphys/adapters/lceda.py",
        "src/eprjphys/adapters/__init__.py",
    ] in report["cycles"]


def test_runtime_dep_guard_catches_reverse_layer_and_not_type_checking(
    tmp_path: Path, capsys: Any
) -> None:
    dep_mod = _load_script("check_runtime_dependencies.py")
    _write_files(
        tmp_path,
        {
            "src/eprjphys/__init__.py": "",
            "src/eprjphys/core/__init__.py": "",
            "src/eprjphys/core/ir.py": (
                "from typing import TYPE_CHECKING\n"
                "if not TYPE_CHECKING:\n"
                "    from eprjphys.adapters.a import X\n"
            ),
            "src/eprjphys/adapters/__init__.py": "",
            "src/eprjphys/adapters/a.py": ("from eprjphys.solvers.s import Y\nX = 1\n"),
            "src/eprjphys/solvers/__init__.py": "",
            "src/eprjphys/solvers/s.py": (
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n"
                "    pass\n"
                "else:\n"
                "    from eprjphys.report.r import R\n"
                "Y = 2\n"
            ),
            "src/eprjphys/patching/__init__.py": "",
            "src/eprjphys/patching/p.py": "from eprjphys.report.r import R\n",
            "src/eprjphys/report/__init__.py": "",
            "src/eprjphys/report/r.py": "from eprjphys.server.srv import S\nR = 3\n",
            "src/eprjphys/server/__init__.py": "",
            "src/eprjphys/server/srv.py": ("from eprjphys.mcp.m import M\nS = 4\n"),
            "src/eprjphys/mcp/__init__.py": "",
            "src/eprjphys/mcp/m.py": "from eprjphys.cli.c import C\nM = 5\n",
            "src/eprjphys/cli/__init__.py": "",
            "src/eprjphys/cli/c.py": "C = 6\n",
        },
    )

    rc = dep_mod.main(["--root", str(tmp_path)])
    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    pairs = {(item["fromLayer"], item["toLayer"]) for item in report["reverseLayerImports"]}
    assert pairs == {
        ("core", "adapters"),
        ("adapters", "solvers"),
        ("solvers", "report"),
        ("patching", "report"),
        ("report", "server"),
        ("server", "mcp"),
        ("mcp", "cli"),
    }


def test_runtime_dep_guard_catches_services_and_cli_boundary_violations(
    tmp_path: Path, capsys: Any
) -> None:
    dep_mod = _load_script("check_runtime_dependencies.py")
    _write_files(
        tmp_path,
        {
            "src/eprjphys/__init__.py": "",
            "src/eprjphys/services/__init__.py": "",
            "src/eprjphys/services/svc_mcp.py": "from eprjphys.mcp.m import M\n",
            "src/eprjphys/services/svc_srv.py": "from eprjphys.server.srv import S\n",
            "src/eprjphys/server/__init__.py": "",
            "src/eprjphys/server/srv.py": "S = 1\n",
            "src/eprjphys/mcp/__init__.py": "",
            "src/eprjphys/mcp/m.py": "M = 2\n",
            "src/eprjphys/cli/__init__.py": "",
            "src/eprjphys/cli/c.py": "from eprjphys.mcp.m import M\n",
        },
    )

    rc = dep_mod.main(["--root", str(tmp_path)])
    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    pairs = {(item["fromLayer"], item["toLayer"]) for item in report["reverseLayerImports"]}
    assert pairs == {
        ("services", "mcp"),
        ("services", "server"),
        ("cli", "mcp"),
    }


def test_runtime_dep_guard_live_repo_has_no_adapters_cycle() -> None:
    dep_mod = _load_script("check_runtime_dependencies.py")
    report = dep_mod.analyze_runtime_dependencies(REPO_ROOT)
    assert report["scope"] == "src/eprjphys"
    assert report["files"] >= 25
    assert report["edges"] > 0
    assert report["cycles"] == [], f"Unexpected runtime import cycles: {report['cycles']}"
    assert report["reverseLayerImports"] == [], (
        f"Unexpected reverse-layer imports: {report['reverseLayerImports']}"
    )
    for cycle in report["cycles"]:
        assert "src/eprjphys/adapters/__init__.py" not in cycle
        assert "src/eprjphys/adapters/lceda_cli.py" not in cycle


def _collect_all_imported_modules(py_path: Path) -> set[str]:
    import ast

    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    return imported


def test_http_bridge_never_imports_cli() -> None:
    bridge_path = REPO_ROOT / "src" / "eprjphys" / "server" / "http_bridge.py"
    imported = _collect_all_imported_modules(bridge_path)
    bad = [m for m in imported if m == "eprjphys.cli" or m.startswith("eprjphys.cli.")]
    assert bad == [], f"http_bridge.py must NEVER import eprjphys.cli: found {bad}"


def test_pipeline_never_imports_upper_layers() -> None:
    pipeline_path = REPO_ROOT / "src" / "eprjphys" / "pipeline.py"
    assert pipeline_path.is_file()
    imported = _collect_all_imported_modules(pipeline_path)
    forbidden_prefixes = ("eprjphys.server", "eprjphys.mcp", "eprjphys.cli")
    bad = [
        m
        for m in imported
        if any(m == pref or m.startswith(pref + ".") for pref in forbidden_prefixes)
    ]
    assert bad == [], f"pipeline.py must NEVER import server/mcp/cli: found {bad}"


# ---------------------------------------------------------------------------
# 2. check_layout.py
# ---------------------------------------------------------------------------


def test_layout_guard_root_allowlist_and_snake_case_naming(tmp_path: Path) -> None:
    layout_mod = _load_script("check_layout.py")
    _write_files(
        tmp_path,
        {
            "README.md": "# ok\n",
            "notes.txt": "bad root file\n",
            "outputs/dump.json": "{}\n",
            "src/eprjphys/__init__.py": "",
            "src/eprjphys/__main__.py": "",
            "src/eprjphys/core/valid_mod_2.py": "X = 1\n",
            "src/eprjphys/core/BadCamel.py": "X = 2\n",
            "src/eprjphys/BadPkg/ok.py": "X = 3\n",
            "tests/test-kebab.py": "def test_x(): pass\n",
            "scripts/Good_Bad.py": "pass\n",
        },
    )

    report = layout_mod.check_layout_paths(
        tmp_path,
        [
            "README.md",
            "notes.txt",
            "outputs/dump.json",
            "src/eprjphys/__init__.py",
            "src/eprjphys/__main__.py",
            "src/eprjphys/core/valid_mod_2.py",
            "src/eprjphys/core/BadCamel.py",
            "src/eprjphys/BadPkg/ok.py",
            "tests/test-kebab.py",
            "scripts/Good_Bad.py",
        ],
    )
    assert report["ok"] is False
    codes_by_path = {(v["code"], v["path"]) for v in report["violations"]}
    assert ("UNEXPECTED_ROOT_FILE", "notes.txt") in codes_by_path
    assert ("UNEXPECTED_ROOT_DIR", "outputs/") in codes_by_path
    assert ("INVALID_PYTHON_FILENAME", "src/eprjphys/core/BadCamel.py") in codes_by_path
    assert ("INVALID_PACKAGE_DIRNAME", "src/eprjphys/BadPkg/ok.py") in codes_by_path
    assert ("INVALID_PYTHON_FILENAME", "tests/test-kebab.py") in codes_by_path
    assert ("INVALID_PYTHON_FILENAME", "scripts/Good_Bad.py") in codes_by_path
    assert all(v["path"] != "src/eprjphys/core/valid_mod_2.py" for v in report["violations"])


def test_layout_guard_anti_pollution_ast_and_allow_comment(tmp_path: Path) -> None:
    layout_mod = _load_script("check_layout.py")
    _write_files(
        tmp_path,
        {
            "src/eprjphys/core/clean_mod.py": (
                '"""Docstring mentioning outputs/ and .local/ is documentation only."""\n'
                "SAFE_DEFAULT = '.local/runs/state.json'  # layout: allow-local-path\n"
                "PUBLIC = 'tests/fixtures/public/mini_2layer.epro2'\n"
            ),
            "tests/test_polluted_sample.py": (
                "import scratch.helper\n"
                "from outputs.run1 import DATA\n"
                "from references import ref_board\n"
                "BAD_A = 'outputs/result.json'\n"
                "BAD_B = r'references\\board.eprj3'\n"
                "BAD_C = f'.local/secret_{1}.txt'\n"
            ),
        },
    )

    report = layout_mod.check_layout_paths(
        tmp_path,
        ["src/eprjphys/core/clean_mod.py", "tests/test_polluted_sample.py"],
    )
    assert report["ok"] is False
    assert all(v["path"] != "src/eprjphys/core/clean_mod.py" for v in report["violations"])
    polluted_codes = [v["code"] for v in report["violations"]]
    assert polluted_codes.count("POLLUTED_IMPORT") == 3
    assert polluted_codes.count("POLLUTED_PATH_LITERAL") == 3


def test_layout_guard_git_index_ignored_and_untracked_modes(tmp_path: Path, capsys: Any) -> None:
    layout_mod = _load_script("check_layout.py")

    def _git(*args: str) -> None:
        proc = subprocess.run(
            ["git", *args],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

    _git("init")
    _write_files(
        tmp_path,
        {
            ".gitignore": "*.log\nscratch/\n",
            "README.md": "# demo\n",
            "src/eprjphys/__init__.py": "",
            "scratch/local_only.txt": "untracked ignored\n",
            "untracked_extra.txt": "untracked non-ignored\n",
        },
    )
    _git("add", ".gitignore", "README.md", "src/eprjphys/__init__.py")

    # Default git-index mode ignores both untracked ignored and untracked non-ignored files
    assert layout_mod.main(["--root", str(tmp_path)]) == 0
    out_default = json.loads(capsys.readouterr().out)
    assert out_default["ok"] is True
    assert out_default["scope"] == "git-index"

    # --include-untracked catches untracked non-ignored unexpected root file
    assert layout_mod.main(["--root", str(tmp_path), "--include-untracked"]) == 1
    out_untracked = json.loads(capsys.readouterr().out)
    assert out_untracked["ok"] is False
    assert any(
        v["code"] == "UNEXPECTED_ROOT_FILE" and v["path"] == "untracked_extra.txt"
        for v in out_untracked["violations"]
    )

    # Force-tracking a gitignored file fails even in default git-index mode
    (tmp_path / "debug.log").write_text("leaked log\n", encoding="utf-8")
    _git("add", "-f", "debug.log")
    assert layout_mod.main(["--root", str(tmp_path)]) == 1
    out_ignored = json.loads(capsys.readouterr().out)
    assert out_ignored["ok"] is False
    assert "debug.log" in out_ignored["ignoredTrackedFiles"]
    assert any(v["code"] == "IGNORED_TRACKED_FILE" for v in out_ignored["violations"])


def test_layout_guard_live_git_index_passes(capsys: Any) -> None:
    layout_mod = _load_script("check_layout.py")
    rc = layout_mod.main(["--root", str(REPO_ROOT)])
    report = json.loads(capsys.readouterr().out)
    assert rc == 0, report
    assert report["ok"] is True
    assert report["ignoredTrackedFiles"] == []
    assert report["violations"] == []


# ---------------------------------------------------------------------------
# 3. check_repo_hygiene.py (.mjs scanning)
# ---------------------------------------------------------------------------


def test_repo_hygiene_scans_mjs_files(tmp_path: Path) -> None:
    hygiene_mod = _load_script("check_repo_hygiene.py")
    assert ".mjs" in hygiene_mod.TEXT_EXTENSIONS

    _write_files(
        tmp_path,
        {
            "jlc-extension/precheck_clean.mjs": "export const ok = true;\n",
            "jlc-extension/precheck_leak.mjs": ("// " + "C:" + "/Users/" + "alice/project\n"),
        },
    )
    violations = hygiene_mod.check_paths(
        tmp_path,
        ["jlc-extension/precheck_clean.mjs", "jlc-extension/precheck_leak.mjs"],
    )
    assert len(violations) >= 1
    assert all("[SENSITIVE_CONTENT]" in v and "precheck_leak.mjs" in v for v in violations)
    assert all("precheck_clean.mjs" not in v for v in violations)


# ---------------------------------------------------------------------------
# 4. check_test_tiers.py
# ---------------------------------------------------------------------------


def test_tier_guard_detects_unmarked_playwright_node_private_and_mcp(
    tmp_path: Path, capsys: Any
) -> None:
    tier_mod = _load_script("check_test_tiers.py")
    _write_files(
        tmp_path,
        {
            "tests/test_unmarked_browser.py": (
                "import pytest\n"
                "def test_ui():\n"
                '    pw = pytest.importorskip("playwright.sync_api")\n'  # tier-guard: ignore
                "    assert pw\n"
            ),
            "tests/test_unmarked_node.py": (
                "import subprocess\n"
                "def test_js():\n"
                '    subprocess.run(["node", "-e", "1"], check=True)\n'
            ),
            "tests/test_unmarked_private.py": (
                "from pathlib import Path\n"
                "def test_board():\n"
                '    p = Path(".local/private_boards/public_eval")\n'  # tier-guard: ignore
                "    assert p\n"
            ),
            "tests/test_unmarked_mcp.py": (
                "from conftest import McpSyncTestClient\n"
                "def test_mcp():\n"
                "    client = McpSyncTestClient()\n"
                "    assert client\n"
            ),
            "tests/test_clean_unit.py": (
                '"""Docstring mentioning playwright.sync_api '  # tier-guard: ignore
                'and private_boards is ignored."""\n'  # tier-guard: ignore
                "def test_math():\n"
                "    assert 2 + 2 == 4\n"
            ),
            "tests/test_marked_ok.py": (
                "import pytest\n"
                "import shutil\n"
                "@pytest.mark.node\n"
                "def test_node_marked():\n"
                '    assert shutil.which("node") is not None\n'
                "@pytest.mark.browser\n"
                "def test_browser_marked():\n"
                '    pw = pytest.importorskip("playwright.sync_api")\n'  # tier-guard: ignore
                "    assert pw\n"
            ),
        },
    )

    rc = tier_mod.main(["--root", str(tmp_path)])
    assert rc == 1
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False
    flagged = {(v["path"], v["item"], v["required_tier"]) for v in report["violations"]}
    assert ("tests/test_unmarked_browser.py", "test_ui", "browser") in flagged
    assert ("tests/test_unmarked_node.py", "test_js", "node") in flagged
    assert ("tests/test_unmarked_private.py", "test_board", "private_corpus") in flagged
    assert ("tests/test_unmarked_mcp.py", "test_mcp", "integration") in flagged
    assert not any(v["path"] == "tests/test_clean_unit.py" for v in report["violations"])
    assert not any(v["path"] == "tests/test_marked_ok.py" for v in report["violations"])


def test_tier_guard_live_repo_passes(capsys: Any) -> None:
    tier_mod = _load_script("check_test_tiers.py")
    rc = tier_mod.main(["--root", str(REPO_ROOT)])
    report = json.loads(capsys.readouterr().out)
    assert rc == 0, report
    assert report["ok"] is True
    assert report["violations"] == []

