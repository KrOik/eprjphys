"""AST-based runtime dependency & architecture layer guard for EprjPhys.

Scans `src/eprjphys/**/*.py` using Python stdlib `ast` only:
- Ignores imports guarded by `if TYPE_CHECKING:` (including `typing.TYPE_CHECKING`).
- Resolves real runtime imports (`Import` / `ImportFrom`, both absolute `eprjphys.*`
  and relative imports) including lazy imports inside functions/methods.
- Detects runtime import cycles via iterative DFS.
- Enforces clean-architecture reverse-layer bans.
- Emits structured JSON `{scope, files, edges, cycles, reverseLayerImports}` and
  exits 1 on any violation.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path
from typing import Any

# Explicit reverse-layer bans matching EprjPhys clean architecture:
# core/formats -> solvers/adapters -> patching -> report/vcs -> orchestration -> server/mcp -> cli
FORBIDDEN_LAYER_IMPORTS: dict[str, frozenset[str]] = {
    "core": frozenset(
        {
            "formats",
            "adapters",
            "solvers",
            "patching",
            "report",
            "orchestration",
            "services",
            "server",
            "mcp",
            "cli",
        }
    ),
    "formats": frozenset(
        {
            "adapters",
            "solvers",
            "patching",
            "report",
            "vcs",
            "orchestration",
            "services",
            "server",
            "mcp",
            "cli",
        }
    ),
    "solvers": frozenset(
        {"adapters", "patching", "report", "orchestration", "services", "server", "mcp", "cli"}
    ),
    "adapters": frozenset(
        {"solvers", "report", "vcs", "orchestration", "services", "server", "mcp", "cli"}
    ),
    "patching": frozenset({"report", "vcs", "orchestration", "services", "server", "mcp", "cli"}),
    "report": frozenset({"orchestration", "services", "server", "mcp", "cli"}),
    "vcs": frozenset({"orchestration", "services", "server", "mcp", "cli"}),
    "orchestration": frozenset({"services", "server", "mcp", "cli"}),
    "demo": frozenset({"services", "server", "mcp", "cli"}),
    "services": frozenset({"server", "mcp", "cli"}),
    "server": frozenset({"mcp", "cli"}),
    "mcp": frozenset({"cli"}),
    "cli": frozenset({"mcp"}),
}


def _is_type_checking_expr(expr: ast.expr) -> bool:
    """Return True if *expr* evaluates to a positive `TYPE_CHECKING` guard."""
    if isinstance(expr, ast.Name) and expr.id == "TYPE_CHECKING":
        return True
    if isinstance(expr, ast.Attribute) and expr.attr == "TYPE_CHECKING":
        return True
    if isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.And):
        return any(_is_type_checking_expr(v) for v in expr.values)
    return False


def _is_not_type_checking_expr(expr: ast.expr) -> bool:
    """Return True if *expr* is `not TYPE_CHECKING` (or `not typing.TYPE_CHECKING`)."""
    return (
        isinstance(expr, ast.UnaryOp)
        and isinstance(expr.op, ast.Not)
        and _is_type_checking_expr(expr.operand)
    )


class _RuntimeImportCollector(ast.NodeVisitor):
    """Collect runtime `Import` and `ImportFrom` nodes, skipping `TYPE_CHECKING` blocks."""

    def __init__(self) -> None:
        self.imports: list[ast.Import | ast.ImportFrom] = []

    def visit_If(self, node: ast.If) -> None:
        if _is_type_checking_expr(node.test):
            for stmt in node.orelse:
                self.visit(stmt)
            return
        if _is_not_type_checking_expr(node.test):
            for stmt in node.body:
                self.visit(stmt)
            return
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        self.imports.append(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        self.imports.append(node)


def _locate_package_dir(root: Path, package_name: str = "eprjphys") -> tuple[Path, str]:
    """Locate `<root>/src/<package_name>` (or `<root>/<package_name>`) and scope string."""
    src_pkg = root / "src" / package_name
    if src_pkg.is_dir():
        return src_pkg, f"src/{package_name}"
    direct_pkg = root / package_name
    if direct_pkg.is_dir():
        return direct_pkg, package_name
    raise FileNotFoundError(
        f"Package directory not found under {root} (checked src/{package_name} and {package_name})"
    )


def _file_to_module_name(file_path: Path, pkg_dir: Path, package_name: str) -> str:
    rel_parts = file_path.relative_to(pkg_dir).parts
    if rel_parts[-1] == "__init__.py":
        parts = rel_parts[:-1]
    else:
        parts = (*rel_parts[:-1], rel_parts[-1][:-3])
    if not parts:
        return package_name
    return ".".join((package_name, *parts))


def _extract_layer(file_rel: str, scope_prefix: str) -> str | None:
    prefix = scope_prefix.rstrip("/") + "/"
    if not file_rel.startswith(prefix):
        return None
    inner = file_rel[len(prefix) :]
    parts = inner.split("/")
    if len(parts) < 2:
        return None
    return parts[0]


def _resolve_import_targets(
    node: ast.Import | ast.ImportFrom,
    src_mod: str,
    src_pkg: str,
    module_to_file: dict[str, str],
) -> set[str]:
    targets: set[str] = set()
    if isinstance(node, ast.Import):
        for alias in node.names:
            target_file = module_to_file.get(alias.name)
            if target_file is not None:
                targets.add(target_file)
        return targets

    # ast.ImportFrom
    if node.level == 0:
        base_mod = node.module or ""
    else:
        pkg_parts = src_pkg.split(".")
        up = node.level - 1
        if up >= len(pkg_parts):
            return targets
        anchor = pkg_parts[: len(pkg_parts) - up]
        base_mod = ".".join((*anchor, node.module)) if node.module else ".".join(anchor)

    if not base_mod:
        return targets

    base_file = module_to_file.get(base_mod)
    for alias in node.names:
        if alias.name == "*":
            if base_file is not None:
                targets.add(base_file)
            continue

        candidate_mod = f"{base_mod}.{alias.name}"
        candidate_file = module_to_file.get(candidate_mod)
        if candidate_file is not None:
            targets.add(candidate_file)
            # `from pkg import submod` executes `pkg/__init__.py` as well as `pkg/submod.py`.
            # Skip self-edge when `__init__.py` itself does `from . import submod`.
            if base_file is not None and base_mod != src_mod:
                targets.add(base_file)
        elif base_file is not None:
            targets.add(base_file)

    return targets


def _detect_cycles(nodes: list[str], adjacency: dict[str, list[str]]) -> list[list[str]]:
    """Iterative DFS cycle detector returning canonicalized cycle chains."""
    visited: set[str] = set()
    seen_cycles: set[tuple[str, ...]] = set()
    cycles: list[list[str]] = []

    for start in nodes:
        if start in visited:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        active: list[str] = [start]
        positions: dict[str, int] = {start: 0}

        while stack:
            node, idx = stack[-1]
            neighbors = adjacency.get(node, [])
            if idx < len(neighbors):
                stack[-1] = (node, idx + 1)
                nxt = neighbors[idx]
                if nxt in positions:
                    ring = active[positions[nxt] :]
                    min_pos = min(range(len(ring)), key=ring.__getitem__)
                    canon = tuple(ring[min_pos:] + ring[:min_pos])
                    if canon not in seen_cycles:
                        seen_cycles.add(canon)
                        cycles.append([*canon, canon[0]])
                elif nxt not in visited:
                    positions[nxt] = len(active)
                    active.append(nxt)
                    stack.append((nxt, 0))
            else:
                stack.pop()
                active.pop()
                positions.pop(node, None)
                visited.add(node)

    cycles.sort()
    return cycles


def analyze_runtime_dependencies(
    root: Path,
    package_name: str = "eprjphys",
) -> dict[str, Any]:
    """Analyze runtime internal imports under *root* and return a structured report."""
    root = root.resolve()
    pkg_dir, scope = _locate_package_dir(root, package_name=package_name)

    py_files = sorted(p for p in pkg_dir.rglob("*.py") if "__pycache__" not in p.parts)
    module_to_file: dict[str, str] = {}
    file_to_module: dict[str, tuple[Path, str, str]] = {}

    for py_path in py_files:
        rel_posix = py_path.relative_to(root).as_posix()
        mod_name = _file_to_module_name(py_path, pkg_dir, package_name)
        pkg_name = mod_name if py_path.name == "__init__.py" else mod_name.rsplit(".", 1)[0]
        module_to_file[mod_name] = rel_posix
        file_to_module[rel_posix] = (py_path, mod_name, pkg_name)

    nodes = sorted(file_to_module)
    adjacency: dict[str, list[str]] = {}
    edge_count = 0
    reverse_layer_imports: list[dict[str, str]] = []

    for src_rel in nodes:
        py_path, src_mod, src_pkg = file_to_module[src_rel]
        source = py_path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_path))
        collector = _RuntimeImportCollector()
        collector.visit(tree)

        targets: set[str] = set()
        for imp_node in collector.imports:
            targets.update(_resolve_import_targets(imp_node, src_mod, src_pkg, module_to_file))

        sorted_targets = sorted(targets)
        adjacency[src_rel] = sorted_targets
        edge_count += len(sorted_targets)

        src_layer = _extract_layer(src_rel, scope)
        forbidden = FORBIDDEN_LAYER_IMPORTS.get(src_layer or "", frozenset())
        if forbidden:
            for dst_rel in sorted_targets:
                dst_layer = _extract_layer(dst_rel, scope)
                if dst_layer in forbidden:
                    reverse_layer_imports.append(
                        {
                            "from": src_rel,
                            "to": dst_rel,
                            "fromLayer": src_layer or "",
                            "toLayer": dst_layer,
                            "reason": (
                                f"Layer '{src_layer}' must not import layer '{dst_layer}' "
                                "at runtime"
                            ),
                        }
                    )

    cycles = _detect_cycles(nodes, adjacency)

    return {
        "scope": scope,
        "files": len(nodes),
        "edges": edge_count,
        "cycles": cycles,
        "reverseLayerImports": reverse_layer_imports,
    }


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(
        description="Check Python runtime import graph for cycles and reverse-layer violations."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=default_root,
        help="Repository root containing src/eprjphys (default: repo root).",
    )
    parser.add_argument(
        "--package",
        default="eprjphys",
        help="Top-level package name (default: eprjphys).",
    )
    args = parser.parse_args(argv)

    try:
        report = analyze_runtime_dependencies(args.root, package_name=args.package)
    except (FileNotFoundError, SyntaxError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2), file=sys.stderr)
        return 1

    print(json.dumps(report, indent=2))
    if report["cycles"] or report["reverseLayerImports"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
