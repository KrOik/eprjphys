"""Static AST guard enforcing pytest execution-tier markers across ``tests/``.

Verifies that every test using Playwright/Chromium (``browser``), Node.js
subprocesses (``node``), optional private board corpora (``private_corpus``),
or MCP/bridge/daemon servers (``integration``) declares the required tier
marker via module-level ``pytestmark``, class/function ``@pytest.mark.<tier>``,
or ``pytest.param(..., marks=pytest.mark.<tier>)``.

Also exposes lightweight AST helpers reused by ``tests/conftest.py`` so
unmarked tests are auto-tagged as ``unit`` only when statically verified to
have no heavy or external-runtime dependencies.
"""

from __future__ import annotations

import argparse
import ast
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

TIER_MARKERS: frozenset[str] = frozenset(
    {"unit", "integration", "node", "browser", "private_corpus"}
)
HEAVY_TIERS: tuple[str, ...] = ("browser", "private_corpus", "node", "integration")
IGNORE_COMMENT_MARKER = "tier-guard: ignore"

BROWSER_CALL_NAMES: frozenset[str] = frozenset(
    {
        "sync_playwright",
        "async_playwright",
        "_run_playwright",
        "_find_playwright_module",
    }
)

BROWSER_STRING_TOKENS: tuple[str, ...] = (
    "EPRJPHYS_PLAYWRIGHT_CHANNEL",
    "EPRJPHYS_PLAYWRIGHT_MODULE",
    "require.resolve('playwright')",
    'require.resolve("playwright")',
    "playwright.sync_api",
    "playwright.async_api",
)

PRIVATE_CORPUS_STRING_TOKENS: tuple[str, ...] = (
    "private_boards",
    "calibration-study",
    "deeppcb-tasks-100",
    "EPRJPHYS_PUBLIC_EVAL_DIR",
    "EPRJPHYS_EVAL_MANIFEST",
    "sample_40.json",
)

NODE_EXECUTABLES: frozenset[str] = frozenset({"node", "npm", "npx"})

NODE_SYMBOLS: frozenset[str] = frozenset({"run_node_json", "run_node"})

NODE_MODULES: tuple[str, ...] = ("node_helpers",)

INTEGRATION_SYMBOLS: frozenset[str] = frozenset(
    {
        "McpSyncTestClient",
        "open_mcp_session",
        "create_mcp_server",
        "EprjPhysMcpServer",
        "mcp_test_client",
        "mcp_unsafe_test_client",
        "mcp_client_session",
        "BridgeServer",
        "create_bridge_server",
        "_running_bridge",
        "running_bridge",
        "running_bridge_server",
        "_serve",
        "shared_bridge_url",
        "http_json",
        "http_json_with_headers",
        "post_bridge_json",
        "ClientSession",
        "stdio_client",
        "streamable_http_client",
        "McpAsgiHost",
        "run_stdio_tunnel_async",
        "ThreadingHTTPServer",
        "HTTPServer",
        "TestClient",
    }
)

INTEGRATION_STRING_TOKENS: tuple[str, ...] = ("EPRJPHYS_LIVE_EDA",)

INTEGRATION_MODULES: tuple[str, ...] = (
    "bridge_helpers",
    "eprjphys.server.daemon",
    "eprjphys.server.http_bridge",
    "eprjphys.mcp.asgi_host",
    "eprjphys.mcp.stdio_tunnel",
)

BRIDGE_HELPERS_DATA_ONLY_EXPORTS: frozenset[str] = frozenset({"KICAD_V03_BOARD"})


class TestItemInfo:
    """Static tier classification for a single test function or method."""

    def __init__(
        self,
        qualname: str,
        line: int,
        explicit_markers: set[str] | None = None,
        param_markers: set[str] | None = None,
        required_tiers: set[str] | None = None,
    ) -> None:
        self.qualname = qualname
        self.line = line
        self.explicit_markers: set[str] = (
            explicit_markers if explicit_markers is not None else set()
        )
        self.param_markers: set[str] = param_markers if param_markers is not None else set()
        self.required_tiers: set[str] = required_tiers if required_tiers is not None else set()


class FileTierAnalysis:
    """Static tier analysis result for a single test module."""

    def __init__(self, rel_path: str) -> None:
        self.rel_path = rel_path
        self.module_markers: set[str] = set()
        self.items: dict[str, TestItemInfo] = {}
        self.violations: list[dict[str, Any]] = []

    def required_tiers_for(self, qualname: str) -> set[str]:
        info = self.items.get(qualname)
        if info is None:
            return set()
        return set(info.required_tiers)


def _line_has_ignore(lines: list[str], node: ast.AST) -> bool:
    start = getattr(node, "lineno", None)
    end = getattr(node, "end_lineno", start)
    if start is None:
        return False
    end_idx = end if end is not None else start
    for lineno in range(max(1, start), min(len(lines), end_idx) + 1):
        if IGNORE_COMMENT_MARKER in lines[lineno - 1]:
            return True
    return False


def _collect_docstring_nodes(tree: ast.AST) -> set[int]:
    doc_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node,
            (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef),
        ) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                doc_ids.add(id(first.value))
    return doc_ids


def _extract_mark_name(node: ast.AST) -> str | None:
    """Extract ``<name>`` from ``pytest.mark.<name>`` or ``pytest.mark.<name>(...)``."""
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Attribute):
        owner = target.value
        if (
            isinstance(owner, ast.Attribute)
            and owner.attr == "mark"
            and isinstance(owner.value, ast.Name)
            and owner.value.id == "pytest"
        ):
            return target.attr
    return None


def _extract_markers_from_expr(expr: ast.AST) -> set[str]:
    markers: set[str] = set()
    single = _extract_mark_name(expr)
    if single:
        markers.add(single)
    elif isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        for elt in expr.elts:
            markers.update(_extract_markers_from_expr(elt))
    return markers


def _extract_decorator_markers(
    decorators: list[ast.expr],
) -> tuple[set[str], set[str]]:
    """Return ``(direct_markers, param_markers)`` from a decorator list."""
    direct: set[str] = set()
    param_marks: set[str] = set()
    for dec in decorators:
        name = _extract_mark_name(dec)
        if name:
            direct.add(name)
        if name == "parametrize" and isinstance(dec, ast.Call):
            for sub in ast.walk(dec):
                if isinstance(sub, ast.Call):
                    fn = sub.func
                    is_param = (isinstance(fn, ast.Attribute) and fn.attr == "param") or (
                        isinstance(fn, ast.Name) and fn.id == "param"
                    )
                    if is_param:
                        for kw in sub.keywords:
                            if kw.arg == "marks":
                                param_marks.update(_extract_markers_from_expr(kw.value))
    return direct, param_marks


def _analyze_node_signals(
    node: ast.AST,
    doc_ids: set[int],
    lines: list[str],
) -> set[str]:
    signals: set[str] = set()
    for sub in ast.walk(node):
        if _line_has_ignore(lines, sub):
            continue
        if isinstance(sub, ast.Import):
            for alias in sub.names:
                if alias.name == "playwright" or alias.name.startswith("playwright."):
                    signals.add("browser")
                if any(
                    alias.name == mod or alias.name.startswith(f"{mod}.")
                    for mod in NODE_MODULES
                ):
                    signals.add("node")
                if any(
                    alias.name == mod or alias.name.startswith(f"{mod}.")
                    for mod in INTEGRATION_MODULES
                ):
                    signals.add("integration")
        elif isinstance(sub, ast.ImportFrom):
            mod = sub.module or ""
            if mod == "playwright" or mod.startswith("playwright."):
                signals.add("browser")
            if any(mod == nm or mod.startswith(f"{nm}.") for nm in NODE_MODULES):
                signals.add("node")
            if any(mod == im or mod.startswith(f"{im}.") for im in INTEGRATION_MODULES):
                if mod != "bridge_helpers" or any(
                    alias.name not in BRIDGE_HELPERS_DATA_ONLY_EXPORTS for alias in sub.names
                ):
                    signals.add("integration")
            for alias in sub.names:
                if alias.name in BROWSER_CALL_NAMES:
                    signals.add("browser")
                if alias.name in NODE_SYMBOLS:
                    signals.add("node")
                if alias.name in INTEGRATION_SYMBOLS:
                    signals.add("integration")
        elif isinstance(sub, ast.Call):
            fn = sub.func
            call_name = (
                fn.id
                if isinstance(fn, ast.Name)
                else (fn.attr if isinstance(fn, ast.Attribute) else None)
            )
            if call_name in BROWSER_CALL_NAMES:
                signals.add("browser")
            if (
                call_name == "importorskip"
                and sub.args
                and isinstance(sub.args[0], ast.Constant)
                and isinstance(sub.args[0].value, str)
                and sub.args[0].value.startswith("playwright")
            ):
                signals.add("browser")
            if (
                call_name == "which"
                and sub.args
                and isinstance(sub.args[0], ast.Constant)
                and sub.args[0].value in NODE_EXECUTABLES
            ):
                signals.add("node")
            if call_name in NODE_SYMBOLS:
                signals.add("node")
            if call_name in INTEGRATION_SYMBOLS:
                signals.add("integration")
            if call_name in ("run", "Popen", "check_output", "check_call") and sub.args:
                arg0 = sub.args[0]
                if isinstance(arg0, (ast.List, ast.Tuple)) and arg0.elts:
                    first = arg0.elts[0]
                    if isinstance(first, ast.Constant) and first.value in NODE_EXECUTABLES:
                        signals.add("node")
        elif isinstance(sub, ast.Name):
            if sub.id in BROWSER_CALL_NAMES:
                signals.add("browser")
            if sub.id in NODE_SYMBOLS:
                signals.add("node")
            if sub.id in INTEGRATION_SYMBOLS:
                signals.add("integration")
        elif (
            isinstance(sub, ast.Constant)
            and isinstance(sub.value, str)
            and id(sub) not in doc_ids
        ):
            text = sub.value
            if any(tok in text for tok in PRIVATE_CORPUS_STRING_TOKENS):
                signals.add("private_corpus")
            if any(tok in text for tok in BROWSER_STRING_TOKENS):
                signals.add("browser")
            if any(tok in text for tok in INTEGRATION_STRING_TOKENS):
                signals.add("integration")
    return signals


def _normalize_required_tiers(signals: set[str]) -> set[str]:
    required: set[str] = set()
    if "browser" in signals:
        required.add("browser")
    if "private_corpus" in signals:
        required.add("private_corpus")
    # Browser tests that launch Playwright via Node belong to the heavier `browser` tier.
    if "node" in signals and "browser" not in signals:
        required.add("node")
    if "integration" in signals:
        required.add("integration")
    return required


def analyze_test_file(file_path: Path, rel_path: str | None = None) -> FileTierAnalysis:
    """Analyze a single Python test file and report any tier marker violations."""
    display_path = rel_path or file_path.as_posix()
    analysis = FileTierAnalysis(rel_path=display_path)
    try:
        source = file_path.read_text(encoding="utf-8")
    except OSError:
        return analysis

    try:
        tree = ast.parse(source, filename=display_path)
    except SyntaxError as exc:
        analysis.violations.append(
            {
                "code": "SYNTAX_ERROR",
                "path": display_path,
                "line": exc.lineno or 1,
                "item": display_path,
                "required_tier": "",
                "message": f"Failed to parse Python AST: {exc.msg}",
            }
        )
        return analysis

    lines = source.splitlines()
    doc_ids = _collect_docstring_nodes(tree)

    helpers: dict[str, set[str]] = {}
    helper_refs: dict[str, set[str]] = defaultdict(set)
    var_signals: dict[str, set[str]] = defaultdict(set)
    pytestmark_signals: set[str] = set()
    imported_signals: dict[str, set[str]] = defaultdict(set)

    # First pass: collect imports, module-level vars, pytestmark, helpers, classes.
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and not _line_has_ignore(lines, stmt):
            mod = stmt.module or ""
            is_int_mod = any(mod == im or mod.startswith(f"{im}.") for im in INTEGRATION_MODULES)
            is_node_mod = any(mod == nm or mod.startswith(f"{nm}.") for nm in NODE_MODULES)
            is_pw_mod = mod == "playwright" or mod.startswith("playwright.")
            for alias in stmt.names:
                bound = alias.asname or alias.name
                if is_pw_mod or alias.name in BROWSER_CALL_NAMES:
                    imported_signals[bound].add("browser")
                if is_node_mod or alias.name in NODE_SYMBOLS:
                    imported_signals[bound].add("node")
                if (
                    is_int_mod
                    and (mod != "bridge_helpers" or alias.name not in BRIDGE_HELPERS_DATA_ONLY_EXPORTS)
                ) or alias.name in INTEGRATION_SYMBOLS:
                    imported_signals[bound].add("integration")
        elif isinstance(stmt, ast.Import) and not _line_has_ignore(lines, stmt):
            for alias in stmt.names:
                bound = alias.asname or alias.name.split(".")[0]
                if alias.name == "playwright" or alias.name.startswith("playwright."):
                    imported_signals[bound].add("browser")
                if any(
                    alias.name == nm or alias.name.startswith(f"{nm}.")
                    for nm in NODE_MODULES
                ):
                    imported_signals[bound].add("node")
                if any(
                    alias.name == im or alias.name.startswith(f"{im}.")
                    for im in INTEGRATION_MODULES
                ):
                    imported_signals[bound].add("integration")
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            val = stmt.value
            if val is None:
                continue
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            sigs = _analyze_node_signals(val, doc_ids, lines)
            for target in targets:
                if isinstance(target, ast.Name):
                    if target.id == "pytestmark":
                        analysis.module_markers.update(_extract_markers_from_expr(val))
                        pytestmark_signals.update(sigs)
                        for sub in ast.walk(val):
                            if isinstance(sub, ast.Name):
                                helper_refs["__pytestmark__"].add(sub.id)
                    else:
                        if sigs:
                            var_signals[target.id].update(sigs)
                        for sub in ast.walk(val):
                            if isinstance(sub, ast.Name):
                                helper_refs[target.id].add(sub.id)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            sigs = _analyze_node_signals(stmt, doc_ids, lines)
            for arg in stmt.args.args + stmt.args.kwonlyargs:
                if arg.arg in INTEGRATION_SYMBOLS:
                    sigs.add("integration")
                helper_refs[stmt.name].add(arg.arg)
            helpers[stmt.name] = sigs
            for sub in ast.walk(stmt):
                if isinstance(sub, ast.Name):
                    helper_refs[stmt.name].add(sub.id)
        elif isinstance(stmt, ast.ClassDef):
            for item in stmt.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    qname = f"{stmt.name}.{item.name}"
                    sigs = _analyze_node_signals(item, doc_ids, lines)
                    for arg in item.args.args + item.args.kwonlyargs:
                        if arg.arg in INTEGRATION_SYMBOLS:
                            sigs.add("integration")
                        helper_refs[qname].add(arg.arg)
                    helpers[qname] = sigs
                    for sub in ast.walk(item):
                        if isinstance(sub, ast.Name):
                            helper_refs[qname].add(sub.id)

    resolved: dict[str, set[str]] = {}
    for name, sigs in imported_signals.items():
        resolved[name] = set(sigs)
    for name, sigs in var_signals.items():
        resolved.setdefault(name, set()).update(sigs)
    for name, sigs in helpers.items():
        resolved.setdefault(name, set()).update(sigs)
    resolved["__pytestmark__"] = set(pytestmark_signals)

    changed = True
    while changed:
        changed = False
        for name, refs in helper_refs.items():
            target_set = resolved.setdefault(name, set())
            for ref in refs:
                ref_sigs = resolved.get(ref)
                if ref_sigs:
                    before = len(target_set)
                    target_set.update(ref_sigs)
                    if len(target_set) > before:
                        changed = True

    mod_forced = resolved.get("__pytestmark__", set())
    mod_tier_marks = analysis.module_markers & TIER_MARKERS

    def _record_test(
        qualname: str,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        class_markers: set[str],
    ) -> None:
        direct_marks, param_marks = _extract_decorator_markers(node.decorator_list)
        explicit = (mod_tier_marks | class_markers | direct_marks) & TIER_MARKERS
        param_tiers = param_marks & TIER_MARKERS
        required = _normalize_required_tiers(resolved.get(qualname, set()) | mod_forced)

        info = TestItemInfo(
            qualname=qualname,
            line=node.lineno,
            explicit_markers=explicit,
            param_markers=param_tiers,
            required_tiers=required,
        )
        analysis.items[qualname] = info

        if "unit" in explicit and required:
            analysis.violations.append(
                {
                    "code": "INVALID_UNIT_MARKER",
                    "path": display_path,
                    "line": node.lineno,
                    "item": qualname,
                    "required_tier": ",".join(sorted(required)),
                    "message": (
                        f"Test '{qualname}' is marked 'unit' but requires "
                        f"{sorted(required)} tier marker(s)"
                    ),
                }
            )
            return

        effective_marks = explicit | param_tiers
        for tier in HEAVY_TIERS:
            if tier in required and tier not in effective_marks:
                analysis.violations.append(
                    {
                        "code": "MISSING_TIER_MARKER",
                        "path": display_path,
                        "line": node.lineno,
                        "item": qualname,
                        "required_tier": tier,
                        "message": (
                            f"Test '{qualname}' uses {tier} dependencies but is missing "
                            f"@pytest.mark.{tier} (or module-level pytestmark)"
                        ),
                    }
                )

    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name.startswith(
            "test_"
        ):
            _record_test(stmt.name, stmt, set())
        elif isinstance(stmt, ast.ClassDef) and stmt.name.startswith("Test"):
            class_direct, _ = _extract_decorator_markers(stmt.decorator_list)
            class_tiers = class_direct & TIER_MARKERS
            for member in stmt.body:
                if isinstance(
                    member, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and member.name.startswith("test_"):
                    _record_test(f"{stmt.name}.{member.name}", member, class_tiers)

    return analysis


def check_test_tiers(repo_root: Path) -> dict[str, Any]:
    """Run the static tier marker guard across ``tests/test_*.py`` under *repo_root*."""
    repo_root = repo_root.resolve()
    tests_dir = repo_root / "tests"
    test_files = sorted(tests_dir.glob("test_*.py")) if tests_dir.is_dir() else []

    violations: list[dict[str, Any]] = []
    tests_scanned = 0
    for file_path in test_files:
        rel = file_path.relative_to(repo_root).as_posix()
        analysis = analyze_test_file(file_path, rel_path=rel)
        tests_scanned += len(analysis.items)
        violations.extend(analysis.violations)

    return {
        "ok": len(violations) == 0,
        "filesScanned": len(test_files),
        "testsScanned": tests_scanned,
        "violations": violations,
    }


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(
        description="Verify pytest execution-tier markers across tests/test_*.py."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=default_root,
        help="Repository root path (default: repo root).",
    )
    args = parser.parse_args(argv)

    report = check_test_tiers(args.root)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
