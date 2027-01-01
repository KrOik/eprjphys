"""AST boundary test preventing cross-package private imports across `src/eprjphys`."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = REPO_ROOT / "src" / "eprjphys"

# Existing legacy allowlists; new occurrences under src/eprjphys are forbidden.
ALLOWED_FILE_LEVEL_NOQA_F401: frozenset[str] = frozenset(
    {
        "server/http_bridge.py",
    }
)
ALLOWED_SYS_MODULES_SHIMS: frozenset[str] = frozenset(
    {
        "mcp/compact_views.py",
        "mcp/design_plan.py",
        "mcp/project_cache.py",
        "server/board_studies.py",
        "server/bridge/cache.py",
        "server/bridge/common.py",
        "server/bridge/findings.py",
        "server/bridge/inspect.py",
        "server/bridge/studies.py",
        "server/bridge/workspace.py",
        "server/thermal_inputs.py",
        "server/thermal_study.py",
    }
)
_FILE_LEVEL_NOQA_F401_RE = re.compile(
    r"^\s*#\s*(?:ruff|flake8)\s*:\s*noqa\b(?=.*(?:^|[\s,:])F401\b)",
    re.IGNORECASE,
)


def _top_package(rel_parts: tuple[str, ...]) -> str:
    """Return the top-level package or module name under `src/eprjphys`."""
    if len(rel_parts) == 1:
        return rel_parts[0].removesuffix(".py")
    return rel_parts[0]


def _resolve_import_from(
    file_rel_parts: tuple[str, ...],
    node: ast.ImportFrom,
) -> list[str] | None:
    """Resolve an `ImportFrom` node to target parts under `eprjphys`, or `None` if external."""
    if node.level == 0:
        if not node.module:
            return None
        parts = node.module.split(".")
        if parts[0] != "eprjphys":
            return None
        return parts[1:]

    pkg_parts = list(file_rel_parts[:-1])
    up = node.level - 1
    if up > len(pkg_parts):
        return None
    base = pkg_parts[: len(pkg_parts) - up]
    if node.module:
        return base + node.module.split(".")
    return base


def _is_private_symbol(name: str) -> bool:
    """Return True for underscore-prefixed private symbols (excluding dunders)."""
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def find_cross_package_private_imports(
    package_root: Path,
    *,
    allow_pipeline_orchestration_facade: bool = True,
) -> list[str]:
    """Scan Python modules under `package_root` for cross-package private imports."""
    violations: list[str] = []
    for py_path in sorted(package_root.rglob("*.py")):
        rel_parts = py_path.relative_to(package_root).parts
        src_pkg = _top_package(rel_parts)
        rel_posix = py_path.relative_to(package_root).as_posix()
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            target_parts = _resolve_import_from(rel_parts, node)
            if target_parts is None:
                continue
            target_pkg = target_parts[0] if target_parts else ""
            if target_pkg == src_pkg:
                continue
            if (
                allow_pipeline_orchestration_facade
                and rel_posix == "pipeline.py"
                and target_pkg == "orchestration"
            ):
                continue
            private_names = [alias.name for alias in node.names if _is_private_symbol(alias.name)]
            if private_names:
                target_mod = "eprjphys." + ".".join(target_parts) if target_parts else "eprjphys"
                violations.append(
                    f"src/eprjphys/{rel_posix}:{node.lineno} imports private symbol(s) "
                    f"{', '.join(private_names)} from {target_mod}"
                )
    return violations


def test_no_cross_package_private_imports_in_live_repo() -> None:
    """All cross-package imports in `src/eprjphys` must reference public APIs."""
    violations = find_cross_package_private_imports(PACKAGE_ROOT)
    assert violations == [], (
        "Found cross-package private imports in src/eprjphys "
        "(promote shared helpers to public APIs or core modules instead):\n"
        + "\n".join(violations)
    )


def test_boundary_scanner_detects_absolute_and_relative_private_imports(tmp_path: Path) -> None:
    """Scanner catches absolute & relative cross-package private imports."""
    pkg = tmp_path / "eprjphys"
    files = {
        "__init__.py": "",
        "pipeline.py": "from eprjphys.orchestration.analysis import _internal_facade_helper\n",
        "core/__init__.py": "",
        "core/helpers.py": "def public_fn(): pass\ndef _private_fn(): pass\n",
        "core/same_pkg.py": "from .helpers import _private_fn\n",
        "solvers/__init__.py": "",
        "solvers/ok.py": (
            "from eprjphys.core.helpers import public_fn as _local_alias\n"
            "from eprjphys.core.helpers import __name__\n"
        ),
        "solvers/bad_abs.py": "from eprjphys.core.helpers import _private_fn\n",
        "solvers/bad_rel.py": "from ..core.helpers import _private_fn\n",
        "orchestration/__init__.py": "",
        "orchestration/analysis.py": "def _internal_facade_helper(): pass\n",
    }
    for rel, content in files.items():
        target = pkg / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    violations = find_cross_package_private_imports(pkg)
    assert len(violations) == 2
    assert any("solvers/bad_abs.py:1" in v and "_private_fn" in v for v in violations)
    assert any("solvers/bad_rel.py:1" in v and "_private_fn" in v for v in violations)


def find_disallowed_file_level_noqa_f401(
    package_root: Path,
    *,
    allowed: frozenset[str] = ALLOWED_FILE_LEVEL_NOQA_F401,
) -> list[str]:
    """Scan Python modules under `package_root` for disallowed file-level `# ruff: noqa: F401`."""
    violations: list[str] = []
    for py_path in sorted(package_root.rglob("*.py")):
        rel_posix = py_path.relative_to(package_root).as_posix()
        if rel_posix in allowed:
            continue
        for lineno, line in enumerate(py_path.read_text(encoding="utf-8").splitlines(), 1):
            if _FILE_LEVEL_NOQA_F401_RE.match(line):
                violations.append(f"src/eprjphys/{rel_posix}:{lineno}: {line.strip()}")
    return violations


def _is_sys_modules_name_subscript(node: ast.AST) -> bool:
    """Return True if `node` is `<sys>.modules[__name__]`."""
    return (
        isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "modules"
        and isinstance(node.slice, ast.Name)
        and node.slice.id == "__name__"
    )


def find_disallowed_sys_modules_shims(
    package_root: Path,
    *,
    allowed: frozenset[str] = ALLOWED_SYS_MODULES_SHIMS,
) -> list[str]:
    """Scan Python modules under `package_root` for disallowed `sys.modules[__name__] = ...` shims."""
    violations: list[str] = []
    for py_path in sorted(package_root.rglob("*.py")):
        rel_posix = py_path.relative_to(package_root).as_posix()
        if rel_posix in allowed:
            continue
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(
                _is_sys_modules_name_subscript(target) for target in node.targets
            ):
                violations.append(
                    f"src/eprjphys/{rel_posix}:{node.lineno} replaces sys.modules[__name__]"
                )
    return violations


def test_no_new_file_level_noqa_f401_in_live_repo() -> None:
    """No new module under `src/eprjphys` may add a file-level `# ruff: noqa: F401`."""
    violations = find_disallowed_file_level_noqa_f401(PACKAGE_ROOT)
    assert violations == [], (
        "Found disallowed file-level `# ruff: noqa: F401` directive(s) in src/eprjphys "
        "(use `__all__` or explicit `X as X` re-exports instead):\n"
        + "\n".join(violations)
    )


def test_no_new_sys_modules_shims_in_live_repo() -> None:
    """No new module under `src/eprjphys` may add a `sys.modules[__name__] = ...` shim."""
    violations = find_disallowed_sys_modules_shims(PACKAGE_ROOT)
    assert violations == [], (
        "Found disallowed `sys.modules[__name__]` replacement shim(s) in src/eprjphys:\n"
        + "\n".join(violations)
    )


def test_noqa_f401_and_sys_modules_shim_scanners_catch_new_violations(tmp_path: Path) -> None:
    """Scanners reject new file-level `# ruff: noqa: F401` and `sys.modules[__name__]` shims."""
    pkg = tmp_path / "eprjphys"
    files = {
        "__init__.py": "",
        "good_module.py": (
            "import sys\n"
            "import types\n"
            "class _M(types.ModuleType):\n"
            "    pass\n"
            "sys.modules[__name__].__class__ = _M\n"
        ),
        "bad_noqa.py": "# ruff: noqa: F401\nimport os\n",
        "bad_shim.py": "import sys as _sys\nimport types as _impl\n_sys.modules[__name__] = _impl\n",
    }
    for rel, content in files.items():
        target = pkg / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    noqa_violations = find_disallowed_file_level_noqa_f401(pkg, allowed=frozenset())
    assert len(noqa_violations) == 1
    assert "bad_noqa.py:1" in noqa_violations[0]

    shim_violations = find_disallowed_sys_modules_shims(pkg, allowed=frozenset())
    assert len(shim_violations) == 1
    assert "bad_shim.py:3" in shim_violations[0]
