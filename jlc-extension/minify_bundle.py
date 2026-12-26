"""Python adapters for the locked extension toolchain and wheel source preparation."""

from __future__ import annotations

import ast
import io
import subprocess
import tokenize
from pathlib import Path

DRIVER = Path(__file__).resolve().parent / "tools" / "esbuild.mjs"


def _compact(source: str, loader: str) -> str:
    result = subprocess.run(
        ["node", str(DRIVER), loader],
        input=source.encode("utf-8"),
        capture_output=True,
        timeout=60,
        check=False,
    )
    if result.returncode:
        error = result.stderr.decode("utf-8", errors="replace")
        raise ValueError(f"esbuild failed. Run npm ci --prefix jlc-extension.\n{error}")
    return result.stdout.decode("utf-8")


def minify_css(css: str) -> str:
    return _compact(css, "css")


def minify_js(code: str) -> str:
    return _compact(code, "js")


def minify_html(html: str) -> str:
    return _compact(html, "html")


def slim_python_source(py_source: str) -> str:
    """Losslessly strip `#` comments and redundant blank lines from Python source via `tokenize`.

    Preserves AST semantics and all string literals/docstrings so runtime `__doc__` / CLI help /
    Pydantic schema descriptions remain 100% intact, and verifies `ast.parse` succeeds.
    """
    src = py_source.replace("\r\n", "\n")
    try:
        original = ast.dump(ast.parse(src))
        tokens = list(tokenize.generate_tokens(io.StringIO(src).readline))
    except (SyntaxError, tokenize.TokenError):
        return py_source

    filtered: list[tokenize.TokenInfo] = []
    for tok in tokens:
        if tok.type == tokenize.COMMENT:
            continue
        filtered.append(tok)

    try:
        rebuilt = tokenize.untokenize(filtered)
    except Exception:
        return py_source

    # Collapse consecutive blank lines while keeping string literals intact via line check
    lines = rebuilt.replace("\r\n", "\n").split("\n")
    compact_lines: list[str] = []
    prev_blank = True
    for ln in lines:
        if not ln.strip():
            if not prev_blank:
                compact_lines.append("")
                prev_blank = True
        else:
            compact_lines.append(ln.rstrip())
            prev_blank = False
    candidate = "\n".join(compact_lines).strip() + "\n"
    try:
        return candidate if ast.dump(ast.parse(candidate)) == original else py_source
    except SyntaxError:
        return py_source
