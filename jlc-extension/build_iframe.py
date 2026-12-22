"""Deterministically assemble ``jlc-extension/iframe/index.html`` from ``iframe/src/``.

The JLC EDA sandbox loads a single self-contained ``iframe/index.html`` (zero
external URLs), but the UI source lives in ``iframe/src/`` as small CSS / HTML /
JS partials so that several people can work on different workspaces at once.

Template language (``iframe/src/index.tpl.html``), one directive per line, the
directive must start at column 0 and occupy the whole line:

* ``@@include <relative/path>`` -- replaced by the referenced partial (resolved
  relative to ``iframe/src/``). Partials may include further partials.
* ``@@eds-tokens`` -- replaced by ``EDS_TOKENS_CSS`` from
  ``eprjphys.report.design_tokens`` (the single design-token source shared with
  the standalone visual-diff report).

Line endings are normalised to LF while assembling. ``--check`` compares the
assembled text with the committed ``index.html`` after the same normalisation,
i.e. it enforces byte equality of the git blob regardless of the local
``core.autocrlf`` checkout conversion. Writing preserves the EOL style of the
existing output file to avoid spurious working-tree churn.

Uses the Python standard library only.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

EXT_DIR = Path(__file__).resolve().parent
SRC_DIR = EXT_DIR / "iframe" / "src"
TEMPLATE_NAME = "index.tpl.html"
OUTPUT_PATH = EXT_DIR / "iframe" / "index.html"

INCLUDE_RE = re.compile(r"^@@include ([A-Za-z0-9_./-]+)$")
TOKENS_DIRECTIVE = "@@eds-tokens"
MAX_DEPTH = 8
_TOKENS_BEGIN_MARKER = "/* EDS:TOKENS:BEGIN"
_TOKENS_END_MARKER = "/* EDS:TOKENS:END */"
_STYLE_BLOCK_RE = re.compile(r"(<style>\n)(.*?)(\n</style>)", re.S)
_SCRIPT_BLOCK_RE = re.compile(r"(<script>\n)(.*?)(\n</script>)", re.S)
_JS_EXPR_END_SKIP_KW = frozenset(
    {
        "return",
        "case",
        "throw",
        "delete",
        "void",
        "typeof",
        "in",
        "instanceof",
        "of",
        "new",
        "do",
        "else",
        "yield",
        "await",
        "export",
        "default",
    }
)
_JS_CTRL_PAREN_KW = frozenset({"if", "while", "for", "with"})


class IframeBuildError(ValueError):
    """Raised when the iframe sources cannot be assembled."""


def _read_text_lf(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def load_eds_tokens_css(repo_root: Path | None = None) -> str:
    """Import ``EDS_TOKENS_CSS`` from the in-repo package source."""
    root = repo_root or EXT_DIR.parent
    src_dir = root / "src"
    if src_dir.is_dir() and str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))
    try:
        from eprjphys.report.design_tokens import EDS_TOKENS_CSS
    except ImportError as exc:  # pragma: no cover - only without package source
        raise IframeBuildError(f"Cannot import EDS_TOKENS_CSS: {exc}") from exc
    return str(EDS_TOKENS_CSS).replace("\r\n", "\n")


def _expand(path: Path, src_dir: Path, depth: int, seen: tuple[Path, ...]) -> list[str]:
    if depth > MAX_DEPTH:
        raise IframeBuildError(f"Include depth exceeded at {path}")
    if path in seen:
        raise IframeBuildError(f"Include cycle: {' -> '.join(p.name for p in (*seen, path))}")
    if not path.is_file():
        raise IframeBuildError(f"Missing iframe partial: {path}")
    text = _read_text_lf(path)
    out: list[str] = []
    for line in text.split("\n"):
        m = INCLUDE_RE.match(line)
        if m:
            rel = m.group(1)
            if ".." in Path(rel).parts:
                raise IframeBuildError(f"Include path must stay inside src/: {rel}")
            child = (src_dir / rel).resolve()
            child_text = "\n".join(_expand(child, src_dir, depth + 1, (*seen, path)))
            # A partial ends with a newline; drop it because the directive line's
            # own newline is re-added by the join below.
            if child_text.endswith("\n"):
                child_text = child_text[:-1]
            out.append(child_text)
        elif line == "@@hot-update":
            out.append(_read_text_lf(EXT_DIR / "hot_update.js").rstrip())
        elif line == "@@task-module":
            out.append(_read_text_lf(EXT_DIR / "task_module.js").rstrip())
        elif line == "@@stitch-canvas":
            from eprjphys.report.stitch_canvas import STITCH_CANVAS_JS

            out.append(STITCH_CANVAS_JS.strip())
        elif line == TOKENS_DIRECTIVE:
            css = load_eds_tokens_css()
            out.append(css[:-1] if css.endswith("\n") else css)
        else:
            out.append(line)
    return out


def _compact_css_lines(text: str) -> str:
    """Strip indentation, blank lines, and standalone non-directive comments in CSS."""
    out: list[str] = []
    for line in text.split("\n"):
        st = line.strip()
        if not st:
            continue
        if (
            st.startswith("/*")
            and st.endswith("*/")
            and "/*" not in st[2:-2]
            and "*/" not in st[2:-2]
            and "eds-allow" not in st
            and "EDS:TOKENS" not in st
        ):
            continue
        out.append(st)
    return "\n".join(out)


def _compact_style_block(css: str) -> str:
    """Compact CSS while keeping any embedded EDS_TOKENS_CSS block byte-identical."""
    tb_start = css.find(_TOKENS_BEGIN_MARKER)
    if tb_start < 0:
        return _compact_css_lines(css)
    tb_end = css.find(_TOKENS_END_MARKER, tb_start)
    if tb_end < 0:
        return css
    tb_stop = tb_end + len(_TOKENS_END_MARKER)
    before = _compact_css_lines(css[:tb_start])
    token_block = css[tb_start:tb_stop]
    after = _compact_css_lines(css[tb_stop:])
    parts = [part for part in (before, token_block, after) if part]
    return "\n".join(parts)


def _compact_html_fragment(text: str) -> str:
    """Strip indentation, blank lines, and standalone comments outside <pre>/<textarea>."""
    out: list[str] = []
    in_pre = False
    for line in text.split("\n"):
        low = line.lower()
        if "<pre" in low or "<textarea" in low:
            in_pre = True
        if in_pre:
            out.append(line)
            if "</pre>" in low or "</textarea>" in low:
                in_pre = False
            continue
        st = line.strip()
        if not st:
            continue
        if st.startswith("<!--") and st.endswith("-->") and "eds-allow" not in st:
            continue
        out.append(st)
    return "\n".join(out)


def _compact_js_block(code: str) -> str:
    """Lexer-aware JS compaction: strips code-line indentation, blank lines, and comment lines.

    Preserves all string literals, multiline template literals (including nested ``${...}``),
    regex literals, multi-line block comments, intra-line spacing, and ``eds-allow`` directives.
    """
    n = len(code)
    i = 0
    prev_can_end_expr = False
    last_word = ""
    paren_ctrl_stack: list[bool] = []
    tpl_brace_stack: list[int] = []
    brace_depth = 0
    in_tpl = False
    in_bcom = False

    out: list[str] = []
    at_line_start = True
    line_buf: list[str] = []
    line_started_in_code = True

    def flush_line() -> None:
        nonlocal line_buf
        s = "".join(line_buf)
        line_buf = []
        if not line_started_in_code:
            out.append(s)
            return
        st = s.lstrip(" \t")
        if not st:
            return
        if (
            st.startswith("//")
            and "eds-allow" not in st
            and "Same-origin fallback" not in st
            and "End same-origin fallback" not in st
        ):
            return
        if (
            st.startswith("/*")
            and st.endswith("*/")
            and "/*" not in st[2:-2]
            and "*/" not in st[2:-2]
            and "eds-allow" not in st
        ):
            return
        out.append(st)

    while i < n:
        ch = code[i]
        if at_line_start:
            line_started_in_code = (not in_tpl) and (not in_bcom)
            at_line_start = False

        if in_bcom:
            if ch == "*" and i + 1 < n and code[i + 1] == "/":
                line_buf.append("*/")
                i += 2
                in_bcom = False
            elif ch == "\n":
                flush_line()
                i += 1
                at_line_start = True
            else:
                line_buf.append(ch)
                i += 1
            continue

        if in_tpl:
            if ch == "\\" and i + 1 < n:
                nxt = code[i + 1]
                if nxt == "\n":
                    line_buf.append("\\")
                    flush_line()
                    i += 2
                    at_line_start = True
                else:
                    line_buf.append(ch + nxt)
                    i += 2
            elif ch == "`":
                line_buf.append(ch)
                i += 1
                in_tpl = False
                prev_can_end_expr = True
                last_word = ""
            elif ch == "$" and i + 1 < n and code[i + 1] == "{":
                line_buf.append("${")
                i += 2
                tpl_brace_stack.append(brace_depth)
                brace_depth += 1
                in_tpl = False
                prev_can_end_expr = False
                last_word = ""
            elif ch == "\n":
                flush_line()
                i += 1
                at_line_start = True
            else:
                line_buf.append(ch)
                i += 1
            continue

        if ch == "\n":
            flush_line()
            i += 1
            at_line_start = True
            continue

        if ch in " \t":
            line_buf.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < n and code[i + 1] == "/":
            j = code.find("\n", i)
            if j == -1:
                j = n
            line_buf.append(code[i:j])
            i = j
            continue

        if ch == "/" and i + 1 < n and code[i + 1] == "*":
            line_buf.append("/*")
            i += 2
            in_bcom = True
            continue

        if ch in ('"', "'"):
            quote = ch
            line_buf.append(ch)
            i += 1
            while i < n:
                c2 = code[i]
                if c2 == "\\" and i + 1 < n:
                    nxt = code[i + 1]
                    if nxt == "\n":
                        line_buf.append("\\")
                        flush_line()
                        i += 2
                        line_started_in_code = False
                        at_line_start = False
                    else:
                        line_buf.append(c2 + nxt)
                        i += 2
                elif c2 == quote:
                    line_buf.append(c2)
                    i += 1
                    break
                elif c2 == "\n":
                    flush_line()
                    i += 1
                    at_line_start = True
                    break
                else:
                    line_buf.append(c2)
                    i += 1
            prev_can_end_expr = True
            last_word = ""
            continue

        if ch == "`":
            line_buf.append(ch)
            i += 1
            in_tpl = True
            last_word = ""
            continue

        if ch == "/" and not prev_can_end_expr:
            line_buf.append(ch)
            i += 1
            in_class = False
            while i < n:
                c2 = code[i]
                if c2 == "\\" and i + 1 < n and code[i + 1] != "\n":
                    line_buf.append(c2 + code[i + 1])
                    i += 2
                elif c2 == "[":
                    in_class = True
                    line_buf.append(c2)
                    i += 1
                elif c2 == "]":
                    in_class = False
                    line_buf.append(c2)
                    i += 1
                elif c2 == "/" and not in_class:
                    line_buf.append(c2)
                    i += 1
                    while i < n and code[i].isalpha():
                        line_buf.append(code[i])
                        i += 1
                    break
                elif c2 == "\n":
                    break
                else:
                    line_buf.append(c2)
                    i += 1
            prev_can_end_expr = True
            last_word = ""
            continue

        if ch == "{":
            brace_depth += 1
            line_buf.append(ch)
            i += 1
            prev_can_end_expr = False
            last_word = ""
            continue
        if ch == "}":
            brace_depth -= 1
            line_buf.append(ch)
            i += 1
            if tpl_brace_stack and brace_depth == tpl_brace_stack[-1]:
                tpl_brace_stack.pop()
                in_tpl = True
            else:
                prev_can_end_expr = False
            last_word = ""
            continue

        if ch == "(":
            paren_ctrl_stack.append(last_word in _JS_CTRL_PAREN_KW)
            line_buf.append(ch)
            i += 1
            prev_can_end_expr = False
            last_word = ""
            continue
        if ch == ")":
            is_ctrl = paren_ctrl_stack.pop() if paren_ctrl_stack else False
            line_buf.append(ch)
            i += 1
            prev_can_end_expr = not is_ctrl
            last_word = ""
            continue

        if ch.isalpha() or ch in "_$":
            j = i + 1
            while j < n and (code[j].isalnum() or code[j] in "_$"):
                j += 1
            word = code[i:j]
            line_buf.append(word)
            prev_can_end_expr = word not in _JS_EXPR_END_SKIP_KW
            last_word = word
            i = j
            continue

        if ch.isdigit():
            j = i + 1
            while j < n and (code[j].isalnum() or code[j] in "._"):
                j += 1
            line_buf.append(code[i:j])
            prev_can_end_expr = True
            last_word = ""
            i = j
            continue

        if ch == "]":
            prev_can_end_expr = True
            last_word = ""
        elif ch in "+-" and i + 1 < n and code[i + 1] == ch:
            line_buf.append(ch + ch)
            i += 2
            last_word = ""
            continue
        else:
            prev_can_end_expr = False
            last_word = ""
        line_buf.append(ch)
        i += 1

    if line_buf:
        flush_line()
    if in_tpl or in_bcom:
        raise IframeBuildError("Unclosed template literal or block comment while compacting JS")
    return "\n".join(out)


def _compact_assembled_html(page: str) -> str:
    """Deterministically strip indentation, blank lines, and standalone comments."""
    trailing_nl = page.endswith("\n")
    tokens: list[tuple[int, int, str]] = []
    for m in _STYLE_BLOCK_RE.finditer(page):
        compacted_style = m.group(1) + _compact_style_block(m.group(2)) + m.group(3)
        tokens.append((m.start(), m.end(), compacted_style))
    for m in _SCRIPT_BLOCK_RE.finditer(page):
        compacted_script = m.group(1) + _compact_js_block(m.group(2)) + m.group(3)
        tokens.append((m.start(), m.end(), compacted_script))
    tokens.sort(key=lambda item: item[0])

    parts: list[str] = []
    cursor = 0
    for start, end, replacement in tokens:
        if start < cursor:
            continue
        seg = _compact_html_fragment(page[cursor:start])
        if seg:
            parts.append(seg)
        parts.append(replacement)
        cursor = end
    tail = _compact_html_fragment(page[cursor:])
    if tail:
        parts.append(tail)
    result = "\n".join(parts)
    if trailing_nl and not result.endswith("\n"):
        result += "\n"
    return result


def assemble(src_dir: Path = SRC_DIR) -> str:
    """Return the assembled ``index.html`` text with LF line endings."""
    src_dir = src_dir.resolve()
    template = src_dir / TEMPLATE_NAME
    page = "\n".join(_expand(template, src_dir, 0, ()))
    if "__EPRJPHYS_VERSION__" in page:
        manifest = json.loads((src_dir.parent.parent / "extension.json").read_text("utf-8"))
        version = str(manifest.get("version") or "").strip()
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}(?:[-+][0-9A-Za-z.-]+)?", version):
            raise ValueError("extension.json must declare a valid version")
        page = page.replace("__EPRJPHYS_VERSION__", version)
    return _compact_assembled_html(page)


def list_partials(src_dir: Path = SRC_DIR) -> list[str]:
    """Return every partial referenced (transitively) by the template, in order."""
    src_dir = src_dir.resolve()
    found: list[str] = []

    def walk(path: Path) -> None:
        for line in _read_text_lf(path).split("\n"):
            m = INCLUDE_RE.match(line)
            if m:
                found.append(m.group(1))
                walk((src_dir / m.group(1)).resolve())

    walk(src_dir / TEMPLATE_NAME)
    return found


def check(output_path: Path = OUTPUT_PATH, src_dir: Path = SRC_DIR) -> list[str]:
    """Return a list of human-readable problems (empty when up to date)."""
    if not output_path.is_file():
        return [f"Missing generated file: {output_path}"]
    expected = assemble(src_dir)
    actual = _read_text_lf(output_path)
    if expected == actual:
        return []
    diff = list(
        difflib.unified_diff(
            actual.split("\n"),
            expected.split("\n"),
            fromfile="iframe/index.html (committed)",
            tofile="iframe/index.html (assembled from src/)",
            lineterm="",
            n=1,
        )
    )
    preview = "\n".join(diff[:40])
    return [
        "iframe/index.html is stale: run `python jlc-extension/build_iframe.py` and commit it.\n"
        + preview
    ]


def write(output_path: Path = OUTPUT_PATH, src_dir: Path = SRC_DIR) -> bool:
    """Write the assembled file. Returns True when the content changed."""
    text = assemble(src_dir)
    eol = "\n"
    if output_path.is_file():
        raw = output_path.read_bytes()
        if b"\r\n" in raw:
            eol = "\r\n"
        if raw.decode("utf-8").replace("\r\n", "\n") == text:
            return False
    output_path.write_bytes(text.replace("\n", eol).encode("utf-8"))
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Assemble jlc-extension/iframe/index.html.")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail if the committed index.html differs from the assembled sources.",
    )
    parser.add_argument("--list", action="store_true", help="List partials in assembly order.")
    args = parser.parse_args(argv)
    try:
        if args.list:
            for rel in list_partials():
                print(rel)
            return 0
        if args.check:
            problems = check()
            if problems:
                print("ERROR: " + "\n".join(problems), file=sys.stderr)
                return 1
            print(f"iframe/index.html is up to date ({len(list_partials())} partials).")
            return 0
        changed = write()
        print(("Wrote " if changed else "Unchanged ") + str(OUTPUT_PATH.name))
        return 0
    except IframeBuildError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
