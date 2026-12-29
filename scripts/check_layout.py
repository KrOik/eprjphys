"""Git-index repository layout, naming, and anti-pollution AST guard for EprjPhys.

Inspired by JLCEDA-MCP `tool/check-layout.mjs`:
- Inspects the Git index by default (`git ls-files --full-name -z --cached -- :/`)
  so untracked local scratch work never breaks CI; `--include-untracked` adds
  untracked non-ignored files for local audits.
- Rejects force-tracked `.gitignore` files via
  `git ls-files --full-name -z --cached --ignored --exclude-per-directory=.gitignore -- :/`.
- Enforces explicit `ROOT_FILES` and `ROOT_DIRECTORIES` allowlists.
- Enforces `snake_case.py` naming under `src/eprjphys/`, `tests/`, and `scripts/`.
- Runs an AST anti-pollution check across `src/` and `tests/` banning static imports
  or string path literals referencing `outputs/`, `scratch/`, `references/`, or `.local/`
  (unless exempted as a designated hygiene/layout test or marked with
  `# layout: allow-local-path`).
- Emits a structured JSON report and exits 1 on any violation.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT_FILES: frozenset[str] = frozenset(
    {
        ".gitattributes",
        ".gitignore",
        "AGENTS.md",
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "LICENSE",
        "README.md",
        "THIRD_PARTY_NOTICES.md",
        "netlify.toml",
        "pyproject.toml",
        "server.json",
        "uv.lock",
    }
)

ROOT_DIRECTORIES: frozenset[str] = frozenset(
    {
        ".github",
        "docs",
        "jlc-extension",
        "scene",
        "scripts",
        "skills",
        "src",
        "tests",
    }
)

SNAKE_CASE_PY_RE = re.compile(r"^[a-z][a-z0-9_]*\.py$")
SNAKE_CASE_DIR_RE = re.compile(r"^[a-z][a-z0-9_]*$")
ALLOWED_DUNDER_PY_FILES: frozenset[str] = frozenset({"__init__.py", "__main__.py"})

NAMED_PY_PREFIXES: tuple[str, ...] = ("src/eprjphys/", "tests/", "scripts/")

FORBIDDEN_IMPORT_SEGMENTS: frozenset[str] = frozenset({"outputs", "scratch", "references"})
POLLUTED_PATH_RE = re.compile(r"(?:^|[/\\])(?:outputs|scratch|references|\.local)[/\\]")
ALLOW_COMMENT_MARKER = "layout: allow-local-path"

ANTI_POLLUTION_EXEMPT_FILES: frozenset[str] = frozenset(
    {
        "tests/test_cli_and_hygiene.py",
        "tests/test_architecture_guards.py",
    }
)


def _run_git_z(repo_root: Path, args: list[str]) -> list[str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args)} failed: {stderr}")
    raw = proc.stdout.decode("utf-8", errors="replace")
    paths: list[str] = []
    for entry in raw.split("\0"):
        if not entry:
            continue
        norm = entry.replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        paths.append(norm)
    return sorted(set(paths))


def _line_has_allow_comment(lines: list[str], node: ast.AST) -> bool:
    start = getattr(node, "lineno", None)
    end = getattr(node, "end_lineno", start)
    if start is None:
        return False
    end_idx = end if end is not None else start
    for lineno in range(max(1, start), min(len(lines), end_idx) + 1):
        if ALLOW_COMMENT_MARKER in lines[lineno - 1]:
            return True
    return False


def _collect_docstring_nodes(tree: ast.AST) -> set[int]:
    """Return `id(node)` for all module/class/function docstring Constant nodes."""
    doc_ids: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(
                node,
                (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef),
            )
            and node.body
        ):
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                doc_ids.add(id(first.value))
    return doc_ids


def _check_anti_pollution_ast(file_path: Path, rel_path: str) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    try:
        source = file_path.read_text(encoding="utf-8")
    except OSError:
        return violations

    try:
        tree = ast.parse(source, filename=rel_path)
    except SyntaxError as exc:
        violations.append(
            {
                "code": "SYNTAX_ERROR",
                "path": rel_path,
                "line": exc.lineno or 1,
                "message": f"Failed to parse Python AST: {exc.msg}",
            }
        )
        return violations

    lines = source.splitlines()
    docstring_ids = _collect_docstring_nodes(tree)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if _line_has_allow_comment(lines, node):
                continue
            for alias in node.names:
                parts = alias.name.split(".")
                if any(part in FORBIDDEN_IMPORT_SEGMENTS for part in parts):
                    violations.append(
                        {
                            "code": "POLLUTED_IMPORT",
                            "path": rel_path,
                            "line": node.lineno,
                            "message": (
                                f"Forbidden import '{alias.name}'; "
                                "use reviewed tests/fixtures/public/ inputs instead"
                            ),
                        }
                    )
        elif isinstance(node, ast.ImportFrom):
            if _line_has_allow_comment(lines, node):
                continue
            mod_parts = (node.module or "").split(".") if node.module else []
            matched = any(part in FORBIDDEN_IMPORT_SEGMENTS for part in mod_parts)
            if not matched and node.level == 0:
                matched = any(alias.name in FORBIDDEN_IMPORT_SEGMENTS for alias in node.names)
            if matched:
                target = node.module or ", ".join(a.name for a in node.names)
                violations.append(
                    {
                        "code": "POLLUTED_IMPORT",
                        "path": rel_path,
                        "line": node.lineno,
                        "message": (
                            f"Forbidden import from '{target}'; "
                            "use reviewed tests/fixtures/public/ inputs instead"
                        ),
                    }
                )
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstring_ids
        ):
            if _line_has_allow_comment(lines, node):
                continue
            match = POLLUTED_PATH_RE.search(node.value)
            if match:
                violations.append(
                    {
                        "code": "POLLUTED_PATH_LITERAL",
                        "path": rel_path,
                        "line": getattr(node, "lineno", 1),
                        "message": (
                            f"Forbidden local/ephemeral path reference {match.group(0)!r}; "
                            "use reproducible sanitized fixtures or mark intentional runtime "
                            f"paths with `# {ALLOW_COMMENT_MARKER}`"
                        ),
                    }
                )

    return violations


def check_layout_paths(
    repo_root: Path,
    rel_paths: list[str],
    *,
    ignored_tracked: list[str] | None = None,
    scope: str = "git-index",
) -> dict[str, Any]:
    """Validate layout, naming, and anti-pollution rules for *rel_paths*."""
    repo_root = repo_root.resolve()
    violations: list[dict[str, Any]] = []
    ignored_list = sorted(set(ignored_tracked or []))

    for ignored_path in ignored_list:
        violations.append(
            {
                "code": "IGNORED_TRACKED_FILE",
                "path": ignored_path,
                "message": "File matches .gitignore but is force-tracked in the Git index",
            }
        )

    seen_bad_root_dirs: set[str] = set()

    for rel in sorted(set(rel_paths)):
        norm = rel.replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        if not norm:
            continue

        parts = norm.split("/")
        if len(parts) == 1:
            if parts[0] not in ROOT_FILES:
                violations.append(
                    {
                        "code": "UNEXPECTED_ROOT_FILE",
                        "path": norm,
                        "message": f"Root file '{parts[0]}' is not in ROOT_FILES allowlist",
                    }
                )
        else:
            top_dir = parts[0]
            if top_dir not in ROOT_DIRECTORIES and top_dir not in seen_bad_root_dirs:
                seen_bad_root_dirs.add(top_dir)
                violations.append(
                    {
                        "code": "UNEXPECTED_ROOT_DIR",
                        "path": f"{top_dir}/",
                        "message": (
                            f"Root directory '{top_dir}/' is not in ROOT_DIRECTORIES allowlist"
                        ),
                    }
                )

        # Python filename snake_case check under src/eprjphys/, tests/, scripts/
        if norm.endswith(".py") and norm.startswith(NAMED_PY_PREFIXES):
            filename = parts[-1]
            if filename not in ALLOWED_DUNDER_PY_FILES and not SNAKE_CASE_PY_RE.match(filename):
                violations.append(
                    {
                        "code": "INVALID_PYTHON_FILENAME",
                        "path": norm,
                        "message": (
                            f"Python file '{filename}' must be snake_case.py "
                            "(or __init__.py / __main__.py)"
                        ),
                    }
                )

        # Package directory snake_case check under src/eprjphys/
        if norm.startswith("src/eprjphys/") and len(parts) > 3:
            for pkg_dir in parts[2:-1]:
                if not SNAKE_CASE_DIR_RE.match(pkg_dir):
                    violations.append(
                        {
                            "code": "INVALID_PACKAGE_DIRNAME",
                            "path": norm,
                            "message": (
                                f"Package directory '{pkg_dir}' under src/eprjphys/ "
                                "must be snake_case"
                            ),
                        }
                    )
                    break

        # Anti-pollution AST check across src/ and tests/
        if (
            norm.endswith(".py")
            and norm.startswith(("src/", "tests/"))
            and norm not in ANTI_POLLUTION_EXEMPT_FILES
        ):
            abs_path = repo_root / norm
            if abs_path.is_file():
                violations.extend(_check_anti_pollution_ast(abs_path, norm))

    return {
        "ok": len(violations) == 0,
        "scope": scope,
        "filesScanned": len(set(rel_paths)),
        "ignoredTrackedFiles": ignored_list,
        "violations": violations,
    }


def check_layout(repo_root: Path, *, include_untracked: bool = False) -> dict[str, Any]:
    """Run the full Git-index layout guard on *repo_root*."""
    repo_root = repo_root.resolve()
    files = _run_git_z(repo_root, ["ls-files", "--full-name", "-z", "--cached", "--", ":/"])
    scope = "git-index"
    if include_untracked:
        untracked = _run_git_z(
            repo_root,
            ["ls-files", "--full-name", "-z", "--others", "--exclude-standard", "--", ":/"],
        )
        files = sorted(set(files) | set(untracked))
        scope = "git-index+untracked"

    ignored_tracked = _run_git_z(
        repo_root,
        [
            "ls-files",
            "--full-name",
            "-z",
            "--cached",
            "--ignored",
            "--exclude-per-directory=.gitignore",
            "--",
            ":/",
        ],
    )
    return check_layout_paths(
        repo_root,
        files,
        ignored_tracked=ignored_tracked,
        scope=scope,
    )


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(
        description="Verify EprjPhys repository layout, naming, and anti-pollution rules."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=default_root,
        help="Repository root path (default: repo root).",
    )
    parser.add_argument(
        "--include-untracked",
        action="store_true",
        help="Also inspect untracked non-ignored files (local audit mode).",
    )
    args = parser.parse_args(argv)

    try:
        report = check_layout(args.root, include_untracked=args.include_untracked)
    except (RuntimeError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2), file=sys.stderr)
        return 1

    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
