"""AST-based runtime dependency & architecture layer guard for EprjPhys.

Scans `src/eprjphys/**/*.py` using Python stdlib `ast` only:
- Ignores imports guarded by `if TYPE_CHECKING:` (including `typing.TYPE_CHECKING`).
- Resolves real runtime imports (`Import` / `ImportFrom`, both absolute `eprjphys.*`
  and relative imports) including lazy imports inside functions/methods.
- Resolves dynamic runtime imports (`importlib.import_module`, `__import__`) with
  safe AST constant string folding (literals, `+` concatenation, constant f-strings,
  and constant `str.join`) as well as module-level `_LAZY_ATTRS` lookup tables.
- Assigns top-level modules under `src/eprjphys/` to explicit layer policies.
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

# Top-level entrypoints directly under `src/eprjphys/` that bootstrap the CLI.
TOP_LEVEL_CLI_ENTRYPOINTS: frozenset[str] = frozenset({"__main__.py", "silent.py"})

# Explicit reverse-layer bans matching EprjPhys clean architecture:
# core/formats -> solvers/adapters -> patching -> report/vcs -> orchestration
# -> services -> server -> mcp <- composition <- cli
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
            "composition",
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
            "composition",
            "cli",
        }
    ),
    "solvers": frozenset(
        {
            "adapters",
            "patching",
            "report",
            "orchestration",
            "services",
            "server",
            "mcp",
            "composition",
            "cli",
        }
    ),
    "adapters": frozenset(
        {
            "solvers",
            "report",
            "vcs",
            "orchestration",
            "services",
            "server",
            "mcp",
            "composition",
            "cli",
        }
    ),
    "patching": frozenset(
        {"report", "vcs", "orchestration", "services", "server", "mcp", "composition", "cli"}
    ),
    "report": frozenset({"orchestration", "services", "server", "mcp", "composition", "cli"}),
    "vcs": frozenset({"orchestration", "services", "server", "mcp", "composition", "cli"}),
    "orchestration": frozenset({"services", "server", "mcp", "composition", "cli"}),
    "root": frozenset({"services", "server", "mcp", "composition", "cli"}),
    "demo": frozenset({"services", "server", "mcp", "composition", "cli"}),
    "services": frozenset({"server", "mcp", "composition", "cli"}),
    "server": frozenset({"mcp", "composition", "cli"}),
    "mcp": frozenset({"composition", "cli"}),
    "composition": frozenset({"cli"}),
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


def _fold_const_str(expr: ast.expr) -> str | None:
    """Safely fold pure-AST constant string expressions without executing code."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left = _fold_const_str(expr.left)
        right = _fold_const_str(expr.right)
        if left is not None and right is not None:
            return left + right
        return None
    if isinstance(expr, ast.JoinedStr):
        parts: list[str] = []
        for value in expr.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif (
                isinstance(value, ast.FormattedValue)
                and value.conversion == -1
                and value.format_spec is None
            ):
                folded = _fold_const_str(value.value)
                if folded is None:
                    return None
                parts.append(folded)
            else:
                return None
        return "".join(parts)
    if (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Attribute)
        and expr.func.attr == "join"
        and len(expr.args) == 1
        and not expr.keywords
        and isinstance(expr.args[0], (ast.List, ast.Tuple))
    ):
        sep = _fold_const_str(expr.func.value)
        if sep is None:
            return None
        items: list[str] = []
        for elt in expr.args[0].elts:
            folded = _fold_const_str(elt)
            if folded is None:
                return None
            items.append(folded)
        return sep.join(items)
    return None


def _get_call_arg(node: ast.Call, pos: int, kw_name: str) -> ast.expr | None:
    if pos < len(node.args):
        return node.args[pos]
    for kw in node.keywords:
        if kw.arg == kw_name:
            return kw.value
    return None


class _RuntimeImportCollector(ast.NodeVisitor):
    """Collect static and dynamic runtime imports, skipping `TYPE_CHECKING` blocks."""

    def __init__(self) -> None:
        self.imports: list[ast.Import | ast.ImportFrom] = []
        self.dynamic_calls: list[tuple[str, str | None]] = []
        self.lazy_attr_targets: list[tuple[str, str | None]] = []
        self._scope_depth: int = 0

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

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._scope_depth += 1
        try:
            self.generic_visit(node)
        finally:
            self._scope_depth -= 1

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._scope_depth += 1
        try:
            self.generic_visit(node)
        finally:
            self._scope_depth -= 1

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._scope_depth += 1
        try:
            self.generic_visit(node)
        finally:
            self._scope_depth -= 1

    def visit_Import(self, node: ast.Import) -> None:
        self.imports.append(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        self.imports.append(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        is_import_module = (isinstance(func, ast.Attribute) and func.attr == "import_module") or (
            isinstance(func, ast.Name) and func.id == "import_module"
        )
        is_dunder_import = (isinstance(func, ast.Name) and func.id == "__import__") or (
            isinstance(func, ast.Attribute) and func.attr == "__import__"
        )
        if is_import_module or is_dunder_import:
            name_expr = _get_call_arg(node, 0, "name")
            if name_expr is not None:
                mod_name = _fold_const_str(name_expr)
                if mod_name:
                    pkg_hint: str | None = None
                    if is_import_module:
                        pkg_expr = _get_call_arg(node, 1, "package")
                        if pkg_expr is not None:
                            pkg_hint = _fold_const_str(pkg_expr)
                    self.dynamic_calls.append((mod_name, pkg_hint))
        self.generic_visit(node)

    def _collect_lazy_attrs_dict(self, expr: ast.expr | None) -> None:
        if not isinstance(expr, ast.Dict):
            return
        for value in expr.values:
            if value is None:
                continue
            if isinstance(value, (ast.Tuple, ast.List)) and value.elts:
                mod_name = _fold_const_str(value.elts[0])
                attr_name = _fold_const_str(value.elts[1]) if len(value.elts) >= 2 else None
                if mod_name:
                    self.lazy_attr_targets.append((mod_name, attr_name))
            else:
                mod_name = _fold_const_str(value)
                if mod_name:
                    self.lazy_attr_targets.append((mod_name, None))

    def visit_Assign(self, node: ast.Assign) -> None:
        if self._scope_depth == 0 and any(
            isinstance(target, ast.Name) and target.id == "_LAZY_ATTRS"
            for target in node.targets
        ):
            self._collect_lazy_attrs_dict(node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if (
            self._scope_depth == 0
            and isinstance(node.target, ast.Name)
            and node.target.id == "_LAZY_ATTRS"
        ):
            self._collect_lazy_attrs_dict(node.value)
        self.generic_visit(node)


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
        if parts[0] in TOP_LEVEL_CLI_ENTRYPOINTS:
            return "cli"
        return "root"
    return parts[0]


def _resolve_module_name_to_files(
    mod_name: str,
    *,
    attr_name: str | None,
    src_mod: str,
    src_pkg: str,
    pkg_hint: str | None,
    package_name: str,
    module_to_file: dict[str, str],
) -> set[str]:
    targets: set[str] = set()
    resolved = mod_name
    if resolved.startswith("."):
        dots = len(resolved) - len(resolved.lstrip("."))
        remainder = resolved[dots:]
        base_pkg = pkg_hint or src_pkg
        pkg_parts = base_pkg.split(".")
        up = dots - 1
        if up >= len(pkg_parts):
            return targets
        anchor = pkg_parts[: len(pkg_parts) - up]
        resolved = ".".join((*anchor, remainder)) if remainder else ".".join(anchor)

    if not resolved:
        return targets

    direct = module_to_file.get(resolved)
    if direct is not None:
        targets.add(direct)
        if attr_name:
            submod_file = module_to_file.get(f"{resolved}.{attr_name}")
            if submod_file is not None:
                targets.add(submod_file)
        return targets

    if attr_name:
        submod_file = module_to_file.get(f"{resolved}.{attr_name}")
        if submod_file is not None:
            targets.add(submod_file)
            return targets

    # If the target is a generated/native submodule inside an internal package
    # (e.g. `eprjphys.server._compiled_build_info`), Python still imports the
    # enclosing internal package first. Walk up parent packages stopping before
    # the top-level package root.
    if resolved.startswith(package_name + "."):
        parent = resolved.rsplit(".", 1)[0]
        while parent and parent != package_name:
            parent_file = module_to_file.get(parent)
            if parent_file is not None and parent != src_mod:
                targets.add(parent_file)
                break
            if "." not in parent:
                break
            parent = parent.rsplit(".", 1)[0]

    return targets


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
        for dyn_mod, pkg_hint in collector.dynamic_calls:
            targets.update(
                _resolve_module_name_to_files(
                    dyn_mod,
                    attr_name=None,
                    src_mod=src_mod,
                    src_pkg=src_pkg,
                    pkg_hint=pkg_hint,
                    package_name=package_name,
                    module_to_file=module_to_file,
                )
            )
        for lazy_mod, lazy_attr in collector.lazy_attr_targets:
            targets.update(
                _resolve_module_name_to_files(
                    lazy_mod,
                    attr_name=lazy_attr,
                    src_mod=src_mod,
                    src_pkg=src_pkg,
                    pkg_hint=None,
                    package_name=package_name,
                    module_to_file=module_to_file,
                )
            )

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
