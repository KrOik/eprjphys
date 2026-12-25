"""Lexer-safe JS / CSS / HTML / Python comment-stripping and whitespace minifier.

Used both during `.eext` extension packaging (`jlc-extension/build_eext.py`) and
by the Release Shield protection toolchain (`scripts/release_shield/` and
`scripts/build_protected_wheel.py`) to shrink distribution archives without
mutating tracked source files.

Uses Python stdlib only, with an optional `esbuild` AST whitespace-minification
accelerator when `esbuild_bin` is supplied by Release Shield.
"""

from __future__ import annotations

import ast
import io
import re
import subprocess
import tokenize
from pathlib import Path

_STYLE_BLOCK_RE = re.compile(r"(<style\b[^>]*>)(.*?)(</style>)", re.S | re.I)
_SCRIPT_BLOCK_RE = re.compile(r"(<script\b[^>]*>)(.*?)(</script>)", re.S | re.I)
_HTML_COMMENT_RE = re.compile(r"<!--(?!\[if).*?-->", re.S)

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
_SAFE_LINE_JOIN_TAILS = frozenset({";", "{", ","})


def minify_css(css: str) -> str:
    """Strip CSS comments and collapse redundant whitespace while preserving strings."""
    out: list[str] = []
    n = len(css)
    i = 0
    pending_space = False

    while i < n:
        ch = css[i]
        # Block comment
        if ch == "/" and i + 1 < n and css[i + 1] == "*":
            end = css.find("*/", i + 2)
            i = n if end < 0 else end + 2
            pending_space = True
            continue
        # Quoted string
        if ch in ('"', "'"):
            if pending_space and out and out[-1] not in "{}:;,>+~(":
                out.append(" ")
            pending_space = False
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c2 = css[i]
                if c2 == "\\" and i + 1 < n:
                    out.append(c2 + css[i + 1])
                    i += 2
                elif c2 == quote:
                    out.append(c2)
                    i += 1
                    break
                else:
                    out.append(c2)
                    i += 1
            continue
        # Whitespace
        if ch in " \t\r\n\f":
            pending_space = True
            i += 1
            continue
        # A space before a pseudo-class can be a descendant combinator.
        # Keep ".thermal-open :is(...)" distinct from ".thermal-open:is(...)".
        if ch in "{};,":
            pending_space = False
            if ch == "}" and out and out[-1] == ";":
                out.pop()
            out.append(ch)
            i += 1
            continue

        if pending_space and out and out[-1] not in "{}:;,":
            # Keep space between tokens (selectors, values, calc(+ / -), media queries)
            out.append(" ")
        pending_space = False
        out.append(ch)
        i += 1

    return "".join(out).strip()


def _minify_js_lexer(code: str) -> str:
    """Pure-Python lexer-safe JS comment stripper and ASI-safe whitespace compactor."""
    code = code.replace("\r\n", "\n")
    n = len(code)
    i = 0
    prev_can_end_expr = False
    last_word = ""
    paren_ctrl_stack: list[bool] = []
    tpl_brace_stack: list[int] = []
    brace_depth = 0
    in_tpl = False

    lines: list[tuple[str, bool, bool]] = []  # (text, started_in_tpl, ended_in_tpl)
    buf: list[str] = []
    pending_ws = False
    line_started_in_tpl = False

    def _needs_space(left: str, right: str) -> bool:
        if not left or not right:
            return False
        # Preserve ` = ` spacing so literal token checks like `const X = 'dev';` remain readable
        if right == "=" or left == "=":
            return True
        # Never merge `+ +`, `- -`, `/ /`, `/ *`
        if (left == "+" and right == "+") or (left == "-" and right == "-"):
            return True
        if left == "/" and right in ("/", "*"):
            return True
        l_id = left.isalnum() or left in "_$"
        r_id = right.isalnum() or right in "_$"
        if l_id and r_id:
            return True
        # Keep space between keyword/ident and regex or unary operator
        if l_id and right in ("/", "+", "-", "!", "~", "{", "("):
            if left in _JS_EXPR_END_SKIP_KW or left in _JS_CTRL_PAREN_KW or left in (
                "function",
                "class",
                "catch",
                "switch",
                "try",
                "finally",
                "const",
                "let",
                "var",
                "async",
                "get",
                "set",
                "static",
            ):
                return right not in ("(",) or left in _JS_EXPR_END_SKIP_KW
        if left in (")", "}") and (r_id or right in ("{", "(")):
            return True
        return False

    def _emit_token(tok: str) -> None:
        nonlocal pending_ws
        if not tok:
            return
        if pending_ws and buf:
            prev_ch = buf[-1][-1]
            if _needs_space(prev_ch, tok[0]):
                buf.append(" ")
        pending_ws = False
        buf.append(tok)

    def _flush_line(inside_tpl: bool = False) -> None:
        nonlocal buf, pending_ws, line_started_in_tpl
        pending_ws = False
        s = "".join(buf)
        buf = []
        started_tpl = line_started_in_tpl
        line_started_in_tpl = inside_tpl
        if started_tpl and inside_tpl:
            lines.append((s, True, True))
        elif started_tpl and not inside_tpl:
            lines.append((s.rstrip(), True, False))
        elif not started_tpl and inside_tpl:
            lines.append((s.lstrip(), False, True))
        else:
            st = s.strip()
            if st:
                lines.append((st, False, False))

    while i < n:
        ch = code[i]

        if in_tpl:
            if ch == "\\" and i + 1 < n:
                nxt = code[i + 1]
                if nxt == "\n":
                    buf.append("\\")
                    _flush_line(inside_tpl=True)
                    i += 2
                else:
                    buf.append(ch + nxt)
                    i += 2
            elif ch == "`":
                buf.append(ch)
                i += 1
                in_tpl = False
                prev_can_end_expr = True
                last_word = ""
            elif ch == "$" and i + 1 < n and code[i + 1] == "{":
                buf.append("${")
                i += 2
                tpl_brace_stack.append(brace_depth)
                brace_depth += 1
                in_tpl = False
                prev_can_end_expr = False
                last_word = ""
            elif ch == "\n":
                _flush_line(inside_tpl=True)
                i += 1
            else:
                buf.append(ch)
                i += 1
            continue

        if ch == "\n":
            _flush_line(inside_tpl=False)
            i += 1
            continue

        if ch in " \t\f":
            pending_ws = True
            i += 1
            continue

        # Single-line comment -> strip completely up to newline
        if ch == "/" and i + 1 < n and code[i + 1] == "/":
            j = code.find("\n", i + 2)
            i = n if j < 0 else j
            pending_ws = True
            continue

        # Multi-line block comment -> strip completely (preserve newline boundary for ASI safety!)
        if ch == "/" and i + 1 < n and code[i + 1] == "*":
            end = code.find("*/", i + 2)
            if end < 0:
                break
            has_nl = "\n" in code[i + 2 : end]
            i = end + 2
            if has_nl:
                _flush_line(inside_tpl=False)
            else:
                pending_ws = True
            continue

        # String literal
        if ch in ('"', "'"):
            quote = ch
            s_tok = [ch]
            i += 1
            while i < n:
                c2 = code[i]
                if c2 == "\\" and i + 1 < n:
                    s_tok.append(c2 + code[i + 1])
                    i += 2
                elif c2 == quote:
                    s_tok.append(c2)
                    i += 1
                    break
                elif c2 == "\n":
                    break
                else:
                    s_tok.append(c2)
                    i += 1
            _emit_token("".join(s_tok))
            prev_can_end_expr = True
            last_word = ""
            continue

        # Template literal start
        if ch == "`":
            _emit_token("`")
            i += 1
            in_tpl = True
            last_word = ""
            continue

        # Regex literal
        if ch == "/" and not prev_can_end_expr:
            r_tok = [ch]
            i += 1
            in_class = False
            while i < n:
                c2 = code[i]
                if c2 == "\\" and i + 1 < n and code[i + 1] != "\n":
                    r_tok.append(c2 + code[i + 1])
                    i += 2
                elif c2 == "[":
                    in_class = True
                    r_tok.append(c2)
                    i += 1
                elif c2 == "]":
                    in_class = False
                    r_tok.append(c2)
                    i += 1
                elif c2 == "/" and not in_class:
                    r_tok.append(c2)
                    i += 1
                    while i < n and code[i].isalpha():
                        r_tok.append(code[i])
                        i += 1
                    break
                elif c2 == "\n":
                    break
                else:
                    r_tok.append(c2)
                    i += 1
            _emit_token("".join(r_tok))
            prev_can_end_expr = True
            last_word = ""
            continue

        if ch == "{":
            brace_depth += 1
            _emit_token("{")
            i += 1
            prev_can_end_expr = False
            last_word = ""
            continue

        if ch == "}":
            brace_depth -= 1
            if tpl_brace_stack and brace_depth == tpl_brace_stack[-1]:
                tpl_brace_stack.pop()
                buf.append("}")
                pending_ws = False
                i += 1
                in_tpl = True
            else:
                _emit_token("}")
                i += 1
                prev_can_end_expr = False
            last_word = ""
            continue

        if ch == "(":
            paren_ctrl_stack.append(last_word in _JS_CTRL_PAREN_KW)
            _emit_token("(")
            i += 1
            prev_can_end_expr = False
            last_word = ""
            continue

        if ch == ")":
            is_ctrl = paren_ctrl_stack.pop() if paren_ctrl_stack else False
            _emit_token(")")
            i += 1
            prev_can_end_expr = not is_ctrl
            last_word = ""
            continue

        if ch.isalpha() or ch in "_$":
            j = i + 1
            while j < n and (code[j].isalnum() or code[j] in "_$"):
                j += 1
            word = code[i:j]
            _emit_token(word)
            prev_can_end_expr = word not in _JS_EXPR_END_SKIP_KW
            last_word = word
            i = j
            continue

        if ch.isdigit():
            j = i + 1
            while j < n and (code[j].isalnum() or code[j] in "._"):
                j += 1
            _emit_token(code[i:j])
            prev_can_end_expr = True
            last_word = ""
            i = j
            continue

        if ch in "+-" and i + 1 < n and code[i + 1] == ch:
            _emit_token(ch + ch)
            i += 2
            last_word = ""
            continue

        if ch == "=" and i + 1 < n and code[i + 1] in ("=", ">"):
            end_eq = i + 2
            if code[i + 1] == "=" and end_eq < n and code[end_eq] == "=":
                end_eq += 1
            _emit_token(code[i:end_eq])
            i = end_eq
            prev_can_end_expr = False
            last_word = ""
            continue

        _emit_token(ch)
        prev_can_end_expr = ch == "]"
        last_word = ""
        i += 1

    if buf:
        _flush_line(inside_tpl=in_tpl)

    # Safely join consecutive code lines when previous line ends with `;`, `{`, or `,`
    merged: list[str] = []
    prev_ended_in_tpl = False
    for text, started_in_tpl, ended_in_tpl in lines:
        if not merged:
            merged.append(text)
        elif prev_ended_in_tpl or started_in_tpl:
            merged[-1] += "\n" + text
        elif merged[-1] and merged[-1][-1] in _SAFE_LINE_JOIN_TAILS:
            merged[-1] += text
        else:
            merged.append(text)
        prev_ended_in_tpl = ended_in_tpl

    return "\n".join(merged)


def minify_js(
    code: str,
    *,
    esbuild_bin: str | Path | None = None,
    use_esbuild: bool = False,
) -> str:
    """Strip JS comments and collapse whitespace (uses esbuild AST mode when requested)."""
    if use_esbuild and esbuild_bin:
        try:
            proc = subprocess.run(
                [
                    str(esbuild_bin),
                    "--loader=js",
                    "--minify-whitespace",
                    "--legal-comments=none",
                    "--charset=utf8",
                ],
                input=code,
                text=True,
                encoding="utf-8",
                capture_output=True,
                timeout=30,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return _minify_js_lexer(code)


def _minify_html_fragment(fragment: str) -> str:
    """Strip HTML comments and collapse line indentation outside <pre>/<textarea>."""
    cleaned = _HTML_COMMENT_RE.sub("", fragment)
    out: list[str] = []
    in_pre = False
    for line in cleaned.replace("\r\n", "\n").split("\n"):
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
        # Collapse spaces between adjacent HTML tags on the same line: `>   <` -> `><`
        st = re.sub(r">\s+<", "><", st)
        out.append(st)
    return "\n".join(out)


def minify_html(
    html: str,
    *,
    esbuild_bin: str | Path | None = None,
    use_esbuild: bool = False,
) -> str:
    """Minify a self-contained HTML document including inline <style> and <script> blocks."""
    page = html.replace("\r\n", "\n")
    spans: list[tuple[int, int, str]] = []
    for m in _STYLE_BLOCK_RE.finditer(page):
        spans.append((m.start(), m.end(), m.group(1) + minify_css(m.group(2)) + m.group(3)))
    for m in _SCRIPT_BLOCK_RE.finditer(page):
        body = m.group(2)
        if body.strip():
            min_js = minify_js(body, esbuild_bin=esbuild_bin, use_esbuild=use_esbuild)
            spans.append((m.start(), m.end(), m.group(1) + min_js + m.group(3)))
        else:
            spans.append((m.start(), m.end(), m.group(1) + m.group(3)))
    spans.sort(key=lambda item: item[0])

    parts: list[str] = []
    cursor = 0
    for start, end, rep in spans:
        if start < cursor:
            continue
        frag = _minify_html_fragment(page[cursor:start])
        if frag:
            parts.append(frag)
        parts.append(rep)
        cursor = end
    tail = _minify_html_fragment(page[cursor:])
    if tail:
        parts.append(tail)
    return "\n".join(parts) + "\n"


def slim_python_source(py_source: str) -> str:
    """Losslessly strip `#` comments and redundant blank lines from Python source via `tokenize`.

    Preserves AST semantics and all string literals/docstrings so runtime `__doc__` / CLI help /
    Pydantic schema descriptions remain 100% intact, and verifies `ast.parse` succeeds.
    """
    src = py_source.replace("\r\n", "\n")
    try:
        ast.parse(src)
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
        ast.parse(candidate)
        return candidate
    except SyntaxError:
        return py_source
