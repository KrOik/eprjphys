"""EDS UI lint: enforce the EprjPhys Design System rules on UI sources.

Scans ``jlc-extension/iframe/src/**`` (``.css`` / ``.js`` / ``.html``), the assembled
``jlc-extension/iframe/index.html`` and ``src/eprjphys/vcs/visual_diff.py``. Rules:

* ``FONT_SIZE_TOO_SMALL`` - any ``font-size`` / ``font`` / ``fontSize`` / SVG ``font-size``
  below 11px (``docs/design/ui-spec.md`` section 4: 11px is the floor).
* ``RAW_HEX_COLOUR`` - a hex colour literal outside the EDS token block. Use ``var(--...)``
  from ``eprjphys.report.design_tokens``. Escape hatch: ``eds-allow: hex`` on the same line.
* ``TOKEN_BLOCK_MISMATCH`` - an embedded ``/* EDS:TOKENS:BEGIN ... END */`` block that is not
  byte-identical (after LF normalisation) to ``EDS_TOKENS_CSS``.
* ``TOKEN_BLOCK_MISSING`` - ``iframe/index.html`` without the token block, or
  ``visual_diff.py`` that does not reference ``EDS_TOKENS_CSS``.
* ``FORBIDDEN_TERM`` - ``repo_root`` / ``board_path`` / ``TTL`` / ``GFM`` / ``SHA-256`` in
  *visible* text (HTML text nodes, ``title``/``placeholder``/``aria-label``/``alt`` attributes,
  and prose or markup string literals in JS / Python) outside an element carrying
  ``data-eds-tech``. Escape hatch: ``eds-allow: term`` on the same line.
* ``FORBIDDEN_COPY`` - vendor/official endorsement, regulatory/process/link-safety guarantee,
  or cryptic jargon phrases (e.g. ``嘉立创官方``, ``嘉立创推荐``, ``官方认证``, ``官方矢量源``,
  ``工艺与法规通过``, ``已验证官方参考域名``, ``台账``, ``门禁``, ``高危``, ``约束即代码``)
  in *visible* text outside ``data-eds-tech``. Escape hatch: ``eds-allow: copy`` on the same line.
* ``SELECT_THEME_STYLING_MISSING`` - ``jlc-extension/iframe/src/css/shell.css`` must declare
  ``color-scheme: dark`` under ``[data-theme="dark"]`` and explicitly style ``select option``
  and ``select optgroup`` with ``background`` and ``color`` using EDS ``var(--...)`` tokens.
* ``OPACITY_BELOW_ONE`` - CSS ``opacity`` below ``1`` on non-disabled selectors outside
  ``@keyframes``. Use semantic EDS tokens instead of opacity dimming. Escape hatch:
  ``eds-allow: opacity`` on the same line.

``--report-only`` prints the findings but always exits 0 (used while workspaces are still
being migrated). Without it the script exits 1 on any violation. Stdlib only.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import runpy
import sys
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from pathlib import Path

MIN_FONT_PX = 11.0
FORBIDDEN_TERMS: tuple[str, ...] = (
    "repo_root",
    "board_path",
    "TTL",
    "GFM",
    "SHA-256",
    "What-If",
    "ROI",
    "pr-fast",
    "physics-full",
    "tapeout-signoff",
)
FORBIDDEN_COPY_PHRASES: tuple[str, ...] = (
    "嘉立创官方",
    "嘉立创推荐",
    "官方认证",
    "官方矢量源",
    "官方示意",
    "官方指定",
    "官方声明",
    "官方支持",
    "严格担保",
    "确保通过",
    "保证通过",
    "绝对准确",
    "草料二维码",
    "ISO Official",
    "工艺与法规通过",
    "已验证官方参考域名",
    "台账",
    "门禁",
    "高危",
    "约束即代码",
    "实测",
    "投板签核",
    "硬件签核",
    "运行签核",
    "待运行签核",
    "重新签核",
    "导出签核报告",
    "审查与签核",
    "hardware signoff",
    "Hardware Signoff",
    "ansys_independent_verified",
    "Ansys独立已验",
)
PROVENANCE_COPY_PHRASES: tuple[str, ...] = (
    "实测",
    "投板签核",
    "硬件签核",
    "运行签核",
    "待运行签核",
    "重新签核",
    "导出签核报告",
    "审查与签核",
    "hardware signoff",
    "Hardware Signoff",
    "ansys_independent_verified",
    "Ansys独立已验",
)
LEGACY_GUIDE_UI_PHRASES: tuple[str, ...] = (
    "标准版",
    "高级版",
    "工作台布局",
    "全板体检",
)
ALLOWED_DISCLAIMER_PHRASES: tuple[str, ...] = (
    "不代替实测或投板签核",
    "不能替代专业仿真与实测",
)
TECH_ATTR = "data-eds-tech"
VISIBLE_ATTRS: frozenset[str] = frozenset({"title", "placeholder", "aria-label", "alt"})
ALLOW_HEX_MARKER = "eds-allow: hex"
ALLOW_TERM_MARKER = "eds-allow: term"
ALLOW_COPY_MARKER = "eds-allow: copy"
ALLOW_DIALOG_MARKER = "eds-allow: dialog"
ALLOW_OPACITY_MARKER = "eds-allow: opacity"

IFRAME_SRC_DIR = "jlc-extension/iframe/src"
IFRAME_INDEX = "jlc-extension/iframe/index.html"
SHELL_CSS = "jlc-extension/iframe/src/css/shell.css"
VISUAL_DIFF = "src/eprjphys/vcs/visual_diff.py"
HTML_ASSETS = "src/eprjphys/report/html_assets.py"
UI_SUFFIXES: frozenset[str] = frozenset({".css", ".js", ".html"})

_TOKENS_BEGIN_PREFIX = "/* EDS:TOKENS:BEGIN"
_TOKENS_END = "/* EDS:TOKENS:END */"

HEX_RE = re.compile(r"(?<![&\w#])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?![\w-])")
_NUM = r"(\d*\.?\d+)"
FONT_SIZE_RES: tuple[re.Pattern[str], ...] = (
    # CSS property or inline style: font-size: 10px
    re.compile(r"font-size\s*:\s*" + _NUM + r"px", re.I),
    # CSS / canvas shorthand: font: 600 10px/1.2 ... ; ctx.font = '10px sans-serif'
    re.compile(r"\bfont\s*[:=]\s*[`'\"]?(?:[^;{}`'\"\n]*?\s)?" + _NUM + r"px", re.I),
    # JS style property: el.style.fontSize = '10px' / {fontSize: 10}
    re.compile(r"fontSize\s*[:=]\s*[`'\"]?" + _NUM + r"(?:px)?\b"),
    # SVG / HTML attribute: font-size="10" (quotes possibly escaped inside a string)
    re.compile(r"font-size\s*=\s*\\?[\"']" + _NUM + r"(?:px)?\\?[\"']", re.I),
)
TERM_RES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (term, re.compile(r"(?<![A-Za-z0-9_])" + re.escape(term) + r"(?![A-Za-z0-9_])"))
    for term in FORBIDDEN_TERMS
)
COPY_RES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (phrase, re.compile(re.escape(phrase))) for phrase in FORBIDDEN_COPY_PHRASES
)
PROVENANCE_COPY_RES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (phrase, re.compile(re.escape(phrase))) for phrase in PROVENANCE_COPY_PHRASES
)
LEGACY_GUIDE_UI_RES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (phrase, re.compile(re.escape(phrase))) for phrase in LEGACY_GUIDE_UI_PHRASES
)
STALE_GUIDE_DRAWER_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("设置 → 检测服务", re.compile(r"设置\s*(?:→|->)\s*检测服务")),
    ("设置 → 求解器引擎端口", re.compile(r"设置\s*(?:→|->)\s*求解器引擎端口")),
    ("设置 → 保存并连接", re.compile(r"设置\s*(?:→|->)\s*保存并连接")),
    ("设置 → 连接工程", re.compile(r"设置\s*(?:→|->)\s*连接工程")),
    (
        "工作台设置 / 设置抽屉 → 保存并连接",
        re.compile(r"(?:工作台设置|设置抽屉)[^。；;\n]*?(?:→|->)\s*保存并连接"),
    ),
)
_META_DESC_RE = re.compile(r'<meta\b[^>]*\bname\s*=\s*["\']description["\'][^>]*>', re.I)
_CONTENT_ATTR_RE = re.compile(r'\bcontent\s*=\s*(?:"([^"]*)"|\'([^\']*)\')', re.I)
_MARKUP_RE = re.compile(r"<[A-Za-z/!]")
_CJK_RE = re.compile(r"[\u3000-\u303f\u4e00-\u9fff\uff00-\uffef]")
_JS_TOKEN_RE = re.compile(
    r"//[^\n]*"
    r"|/\*.*?\*/"
    r"|`(?:[^`\\]|\\.)*`"
    r"|\"(?:[^\"\\\n]|\\.)*\""
    r"|'(?:[^'\\\n]|\\.)*'",
    re.S,
)
_NATIVE_DIALOG_RE = re.compile(r"\b(?:window\s*\.\s*)?(prompt|confirm)\s*\(")
_TEMPLATE_EXPR_RE = re.compile(r"\$\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}")
_VOID_TAGS: frozenset[str] = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    }
)


@dataclass(frozen=True)
class Violation:
    rule: str
    path: str
    line: int
    message: str


# ---------------------------------------------------------------------------
# Token block helpers
# ---------------------------------------------------------------------------


def _load_tokens_css(repo_root: Path) -> str:
    path = repo_root / "src/eprjphys/report/design_tokens.py"
    if not path.is_file():
        path = Path(__file__).resolve().parents[1] / "src/eprjphys/report/design_tokens.py"
    return runpy.run_path(str(path))["EDS_TOKENS_CSS"].replace("\r\n", "\n")


def _split_token_block(text: str) -> tuple[str, str | None, int]:
    """Return (text with block blanked to newlines, block or None, block start line)."""
    start = text.find(_TOKENS_BEGIN_PREFIX)
    if start < 0:
        return text, None, 0
    end = text.find(_TOKENS_END, start)
    stop = len(text) if end < 0 else end + len(_TOKENS_END)
    block = text[start:stop]
    line = text.count("\n", 0, start) + 1
    blanked = text[:start] + "\n" * block.count("\n") + text[stop:]
    return blanked, block + ("\n" if end >= 0 else ""), line


def _check_token_block(path: str, text: str, expected: str) -> tuple[str, list[Violation]]:
    blanked, block, line = _split_token_block(text)
    out: list[Violation] = []
    if block is not None and block != expected:
        exp_lines = expected.splitlines()
        got_lines = block.splitlines()
        first = next(
            (i for i, (a, b) in enumerate(zip(exp_lines, got_lines, strict=False)) if a != b),
            min(len(exp_lines), len(got_lines)),
        )
        out.append(
            Violation(
                "TOKEN_BLOCK_MISMATCH",
                path,
                line + first,
                "EDS token block differs from eprjphys.report.design_tokens.EDS_TOKENS_CSS "
                f"(first difference at block line {first + 1}); re-inline it verbatim",
            )
        )
    return blanked, out


# ---------------------------------------------------------------------------
# Line-level rules (font size, raw hex)
# ---------------------------------------------------------------------------


def _iter_lines(text: str, first_line: int = 1) -> Iterator[tuple[int, str]]:
    for offset, line in enumerate(text.split("\n")):
        yield first_line + offset, line


def _font_violations(path: str, text: str, first_line: int = 1) -> list[Violation]:
    out: list[Violation] = []
    for lineno, line in _iter_lines(text, first_line):
        if "font" not in line.lower():
            continue
        seen: set[int] = set()
        for pattern in FONT_SIZE_RES:
            for m in pattern.finditer(line):
                if m.start(1) in seen:
                    continue
                seen.add(m.start(1))
                size = float(m.group(1))
                if size < MIN_FONT_PX:
                    out.append(
                        Violation(
                            "FONT_SIZE_TOO_SMALL",
                            path,
                            lineno,
                            f"font size {m.group(1)}px is below the {MIN_FONT_PX:g}px floor; "
                            "use var(--fs-meta) or larger",
                        )
                    )
    return out


def _hex_violations(path: str, text: str, first_line: int = 1) -> list[Violation]:
    out: list[Violation] = []
    for lineno, line in _iter_lines(text, first_line):
        if "#" not in line or ALLOW_HEX_MARKER in line:
            continue
        for m in HEX_RE.finditer(line):
            out.append(
                Violation(
                    "RAW_HEX_COLOUR",
                    path,
                    lineno,
                    f"raw hex colour {m.group(0)} outside the EDS token block; use var(--…)",
                )
            )
    return out


_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)
_CSS_RULE_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_DARK_THEME_SEL_RE = re.compile(r"""\[data-theme\s*=\s*["']dark["']\]""")
_DARK_COLOR_SCHEME_RE = re.compile(r"\bcolor-scheme\s*:\s*dark\b", re.I)
_SELECT_OPTION_SEL_RE = re.compile(r"(?:^|\s)select\s*(?:>\s*)?option\b", re.I)
_SELECT_OPTGROUP_SEL_RE = re.compile(r"(?:^|\s)select\s*(?:>\s*)?optgroup\b", re.I)
_TOKEN_BG_RE = re.compile(r"\bbackground(?:-color)?\s*:[^;]*var\(--", re.I)
_TOKEN_COLOR_RE = re.compile(r"(?<![-\w])color\s*:[^;]*var\(--", re.I)
_KEYFRAMES_RE = re.compile(r"@(?:-[a-z]+-)?keyframes\b[^{]*\{", re.I)
_OPACITY_DECL_RE = re.compile(r"(?<![-\w])opacity\s*:\s*(\d*\.?\d+)(%)?", re.I)
_CSS_NOT_RE = re.compile(r":not\([^)]*\)", re.I)


def _strip_css_keyframes(text: str) -> str:
    """Blank out @keyframes blocks while preserving newline positions."""
    out: list[str] = []
    pos = 0
    for m in _KEYFRAMES_RE.finditer(text):
        if m.start() < pos:
            continue
        out.append(text[pos : m.start()])
        depth = 1
        idx = m.end()
        while idx < len(text) and depth > 0:
            ch = text[idx]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            idx += 1
        out.append("\n" * text[m.start() : idx].count("\n"))
        pos = idx
    out.append(text[pos:])
    return "".join(out)


def _split_top_level_commas(text: str) -> list[str]:
    """Split a CSS selector list by commas outside parenthesized functional pseudos."""
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            part = text[start:idx].strip()
            if part:
                parts.append(part)
            start = idx + 1
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _is_disabled_selector(selector: str) -> bool:
    """Return True when a selector targets a disabled state (excluding :not(:disabled))."""
    cleaned = _CSS_NOT_RE.sub("", selector)
    return ":disabled" in cleaned.lower()


def _opacity_violations(path: str, text: str) -> list[Violation]:
    """Flag CSS opacity < 1 on non-disabled selectors outside @keyframes."""
    no_comments = _CSS_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    stripped = _strip_css_keyframes(no_comments)
    out: list[Violation] = []
    for m in _CSS_RULE_RE.finditer(stripped):
        raw_selector = m.group(1)
        # Strip any outer @-rule prelude (e.g., "@media (...) {") if present.
        if ";" in raw_selector:
            raw_selector = raw_selector.rsplit(";", 1)[-1]
        selectors = _split_top_level_commas(raw_selector)
        if selectors and all(_is_disabled_selector(sel) for sel in selectors):
            continue
        body = m.group(2)
        body_start = m.start(2)
        for om in _OPACITY_DECL_RE.finditer(body):
            val = float(om.group(1))
            if om.group(2) == "%":
                val /= 100.0
            if val < 1.0:
                lineno = stripped.count("\n", 0, body_start + om.start()) + 1
                out.append(
                    Violation(
                        "OPACITY_BELOW_ONE",
                        path,
                        lineno,
                        f"CSS opacity {om.group(1)}{om.group(2) or ''} below 1 on non-disabled "
                        "selector; use opaque EDS tokens instead or annotate with "
                        f"'{ALLOW_OPACITY_MARKER}'",
                    )
                )
    return out


def _select_theme_violations(path: str, text: str) -> list[Violation]:
    """Ensure shell.css styles native <select> popups for dark/light theme readability."""
    stripped = _CSS_COMMENT_RE.sub("", text)
    has_dark_scheme = False
    opt_bg = False
    opt_color = False
    grp_bg = False
    grp_color = False
    for m in _CSS_RULE_RE.finditer(stripped):
        selectors = [" ".join(s.split()) for s in m.group(1).split(",")]
        body = m.group(2)
        if any(_DARK_THEME_SEL_RE.search(s) for s in selectors) and _DARK_COLOR_SCHEME_RE.search(
            body
        ):
            has_dark_scheme = True
        has_bg = bool(_TOKEN_BG_RE.search(body))
        has_col = bool(_TOKEN_COLOR_RE.search(body))
        if has_bg or has_col:
            if any(_SELECT_OPTION_SEL_RE.search(s) for s in selectors):
                opt_bg = opt_bg or has_bg
                opt_color = opt_color or has_col
            if any(_SELECT_OPTGROUP_SEL_RE.search(s) for s in selectors):
                grp_bg = grp_bg or has_bg
                grp_color = grp_color or has_col
    missing: list[str] = []
    if not has_dark_scheme:
        missing.append('[data-theme="dark"] { color-scheme: dark; }')
    if not (opt_bg and opt_color):
        missing.append("select option { background/color: var(--...); }")
    if not (grp_bg and grp_color):
        missing.append("select optgroup { background/color: var(--...); }")
    if not missing:
        return []
    return [
        Violation(
            "SELECT_THEME_STYLING_MISSING",
            path,
            1,
            "missing dark/light theme styling for native <select> menus: "
            + ", ".join(missing)
            + " (docs/design/ui-spec.md section 16.8)",
        )
    ]


# ---------------------------------------------------------------------------
# Visible-text extraction (forbidden terms)
# ---------------------------------------------------------------------------


class _VisibleTextParser(HTMLParser):
    """Collect visible text chunks with line numbers, skipping data-eds-tech subtrees."""

    def __init__(self, *, collect_scripts: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.chunks: list[tuple[int, str]] = []
        self.scripts: list[tuple[int, str]] = []
        self._stack: list[tuple[str, bool]] = []  # (tag, is_tech_root)
        self._tech_depth = 0
        self._raw: str | None = None
        self._collect_scripts = collect_scripts

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        names = {k.lower() for k, _ in attrs}
        is_tech = TECH_ATTR in names
        if tag in ("script", "style"):
            self._raw = tag
        if self._tech_depth == 0 and not is_tech:
            line = self.getpos()[0]
            for key, value in attrs:
                if key.lower() in VISIBLE_ATTRS and value:
                    self.chunks.append((line, value))
        if tag in _VOID_TAGS:
            return
        self._stack.append((tag, is_tech))
        if is_tech:
            self._tech_depth += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._tech_depth == 0 and TECH_ATTR not in {k.lower() for k, _ in attrs}:
            line = self.getpos()[0]
            for key, value in attrs:
                if key.lower() in VISIBLE_ATTRS and value:
                    self.chunks.append((line, value))

    def handle_endtag(self, tag: str) -> None:
        if tag == self._raw:
            self._raw = None
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                for _, was_tech in self._stack[i:]:
                    if was_tech:
                        self._tech_depth -= 1
                del self._stack[i:]
                break

    def handle_data(self, data: str) -> None:
        if self._raw == "script":
            if self._collect_scripts:
                self.scripts.append((self.getpos()[0], data))
            return
        if self._raw == "style" or self._tech_depth > 0:
            return
        if data.strip():
            self.chunks.append((self.getpos()[0], data))


def _visible_hits(text: str) -> Iterator[tuple[int, str, str]]:
    """Yield (line offset within *text*, rule, matched_text) for visible-text violations."""
    for term, pattern in TERM_RES:
        for m in pattern.finditer(text):
            yield text.count("\n", 0, m.start()), "FORBIDDEN_TERM", term
    for phrase, pattern in COPY_RES:
        for m in pattern.finditer(text):
            yield text.count("\n", 0, m.start()), "FORBIDDEN_COPY", phrase


def _markup_visible_hits(fragment: str) -> Iterator[tuple[int, str, str]]:
    parser = _VisibleTextParser()
    try:
        parser.feed(fragment)
        parser.close()
    except Exception:  # pragma: no cover - HTMLParser is lenient; be defensive
        return
    for line, chunk in parser.chunks:
        for offset, rule, match in _visible_hits(chunk):
            yield line - 1 + offset, rule, match


def _literal_visible_hits(content: str) -> Iterator[tuple[int, str, str]]:
    """Forbidden terms/copy in a markup or prose literal (identifier keys are skipped)."""
    if _MARKUP_RE.search(content):
        yield from _markup_visible_hits(content)
    elif _CJK_RE.search(content) or re.search(r"\s", content.strip()):
        yield from _visible_hits(content)


def _visible_violation(path: str, lineno: int, rule: str, match: str) -> Violation:
    if rule == "FORBIDDEN_COPY":
        return Violation(
            "FORBIDDEN_COPY",
            path,
            lineno,
            f"disallowed copy '{match}' in visible text; use plain neutral engineering wording "
            "(docs/design/ui-spec.md section 16)",
        )
    return Violation(
        "FORBIDDEN_TERM",
        path,
        lineno,
        f"technical term '{match}' in visible text; use the EDS wording "
        f"(docs/design/ui-spec.md terminology table) or move it under [{TECH_ATTR}]",
    )


def _filter_allowed(
    violations: Iterable[Violation], lines: list[str], marker: str, rule: str
) -> list[Violation]:
    out = []
    for v in violations:
        idx = v.line - 1
        if v.rule == rule and 0 <= idx < len(lines) and marker in lines[idx]:
            continue
        out.append(v)
    return out


def _js_visible_violations(path: str, code: str, first_line: int = 1) -> list[Violation]:
    out: list[Violation] = []
    for m in _JS_TOKEN_RE.finditer(code):
        tok = m.group(0)
        if tok.startswith("//") or tok.startswith("/*"):
            continue
        content = tok[1:-1]
        if tok.startswith("`"):
            content = _TEMPLATE_EXPR_RE.sub("X", content)
        base = first_line + code.count("\n", 0, m.start())
        for offset, rule, match in _literal_visible_hits(content):
            out.append(_visible_violation(path, base + offset, rule, match))
    return out


def _html_visible_violations(path: str, text: str) -> list[Violation]:
    parser = _VisibleTextParser(collect_scripts=True)
    parser.feed(text)
    parser.close()
    out: list[Violation] = []
    for line, chunk in parser.chunks:
        for offset, rule, match in _visible_hits(chunk):
            out.append(_visible_violation(path, line + offset, rule, match))
    for line, script in parser.scripts:
        out.extend(_js_visible_violations(path, script, line))
    return out


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                ids.add(id(body[0].value))
    return ids


class _PythonStringCollector(ast.NodeVisitor):
    """Collect string literals, keeping each f-string (JoinedStr) reassembled as one unit."""

    def __init__(self, skip_ids: set[int]) -> None:
        self._skip_ids = skip_ids
        self.items: list[tuple[int, str]] = []

    def visit_JoinedStr(self, node: ast.JoinedStr) -> None:  # noqa: N802
        parts: list[str] = []
        for part in node.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                parts.append(part.value)
            else:
                parts.append("X")
                if isinstance(part, ast.FormattedValue):
                    self.visit(part.value)
        self.items.append((node.lineno, "".join(parts)))

    def visit_Constant(self, node: ast.Constant) -> None:  # noqa: N802
        if isinstance(node.value, str) and id(node) not in self._skip_ids:
            self.items.append((node.lineno, node.value))


def _python_string_constants(source: str) -> list[tuple[int, str]]:
    tree = ast.parse(source)
    collector = _PythonStringCollector(_docstring_ids(tree))
    collector.visit(tree)
    collector.items.sort(key=lambda item: item[0])
    return collector.items


# ---------------------------------------------------------------------------
# Per-file drivers
# ---------------------------------------------------------------------------


def _js_native_dialog_violations(path: str, code: str, first_line: int = 1) -> list[Violation]:
    """Flag raw window.prompt() / window.confirm() calls in JS code (outside comments/strings)."""
    stripped = _JS_TOKEN_RE.sub(lambda m: "\n" * m.group(0).count("\n"), code)
    out: list[Violation] = []
    for m in _NATIVE_DIALOG_RE.finditer(stripped):
        lineno = first_line + stripped.count("\n", 0, m.start())
        out.append(
            Violation(
                "NATIVE_BROWSER_DIALOG",
                path,
                lineno,
                f"raw browser dialog call '{m.group(0).rstrip('(')}()' is disallowed in iframe UI; "
                "use the shared EDS <dialog> confirm/prompt helper",
            )
        )
    return out


def lint_ui_text(path: str, text: str, kind: str, expected_tokens: str) -> list[Violation]:
    """Lint one CSS/JS/HTML source. *kind* is ``css``, ``js`` or ``html``."""
    text = text.replace("\r\n", "\n")
    lines = text.split("\n")
    blanked, out = _check_token_block(path, text, expected_tokens)
    out += _font_violations(path, blanked)
    out += _hex_violations(path, blanked)
    if kind == "css":
        out += _opacity_violations(path, blanked)
    elif kind == "html":
        out += _html_visible_violations(path, blanked)
    elif kind == "js":
        out += _js_visible_violations(path, blanked)
        out += _js_native_dialog_violations(path, blanked)
    out = _filter_allowed(out, lines, ALLOW_TERM_MARKER, "FORBIDDEN_TERM")
    out = _filter_allowed(out, lines, ALLOW_COPY_MARKER, "FORBIDDEN_COPY")
    out = _filter_allowed(out, lines, ALLOW_OPACITY_MARKER, "OPACITY_BELOW_ONE")
    return _filter_allowed(out, lines, ALLOW_DIALOG_MARKER, "NATIVE_BROWSER_DIALOG")


def lint_python_ui(path: str, source: str, expected_tokens: str) -> list[Violation]:
    """Lint string constants of a Python module that renders HTML (e.g. visual_diff.py)."""
    source = source.replace("\r\n", "\n")
    lines = source.split("\n")
    out: list[Violation] = []
    for lineno, value in _python_string_constants(source):
        blanked, block_v = _check_token_block(path, value, expected_tokens)
        out += [Violation(v.rule, v.path, lineno + v.line - 1, v.message) for v in block_v]
        out += _font_violations(path, blanked, lineno)
        out += _hex_violations(path, blanked, lineno)
        for offset, rule, match in _literal_visible_hits(blanked):
            out.append(_visible_violation(path, lineno + offset, rule, match))
    out = _filter_allowed(out, lines, ALLOW_HEX_MARKER, "RAW_HEX_COLOUR")
    out = _filter_allowed(out, lines, ALLOW_TERM_MARKER, "FORBIDDEN_TERM")
    return _filter_allowed(out, lines, ALLOW_COPY_MARKER, "FORBIDDEN_COPY")


def _strip_allowed_disclaimers(text: str) -> str:
    cleaned = text
    for phrase in ALLOWED_DISCLAIMER_PHRASES:
        if phrase in cleaned:
            cleaned = cleaned.replace(phrase, " " * len(phrase))
    return cleaned


def _provenance_copy_hits(text: str) -> Iterator[tuple[int, str]]:
    cleaned = _strip_allowed_disclaimers(text)
    for phrase, pattern in PROVENANCE_COPY_RES:
        for m in pattern.finditer(cleaned):
            yield cleaned.count("\n", 0, m.start()), phrase


def _guide_legacy_ui_hits(line: str) -> Iterator[str]:
    for phrase, pattern in LEGACY_GUIDE_UI_RES:
        for _ in pattern.finditer(line):
            yield phrase
    for label, pattern in STALE_GUIDE_DRAWER_RES:
        for _ in pattern.finditer(line):
            yield label


def lint_repo_copy(path: str, text: str, suffix: str) -> list[Violation]:
    """Lint provenance & sign-off copy in Python, HTML, JSON, or Markdown files."""
    text = text.replace("\r\n", "\n")
    lines = text.split("\n")
    out: list[Violation] = []
    if suffix == ".py":
        for lineno, value in _python_string_constants(text):
            for offset, phrase in _provenance_copy_hits(value):
                out.append(_visible_violation(path, lineno + offset, "FORBIDDEN_COPY", phrase))
    elif suffix == ".html":
        parser = _VisibleTextParser(collect_scripts=True)
        parser.feed(text)
        parser.close()
        for lineno, chunk in parser.chunks:
            for offset, phrase in _provenance_copy_hits(chunk):
                out.append(_visible_violation(path, lineno + offset, "FORBIDDEN_COPY", phrase))
        for lineno, line in _iter_lines(text):
            m_meta = _META_DESC_RE.search(line)
            if m_meta:
                m_content = _CONTENT_ATTR_RE.search(m_meta.group(0))
                content = (m_content.group(1) or m_content.group(2) or "") if m_content else ""
                for _, phrase in _provenance_copy_hits(content):
                    out.append(_visible_violation(path, lineno, "FORBIDDEN_COPY", phrase))
    elif suffix in (".json", ".md", ".mts", ".yml", ".yaml"):
        check_guide_ui = suffix == ".md" and path.startswith("docs/guide/")
        for lineno, line in _iter_lines(text):
            for _, phrase in _provenance_copy_hits(line):
                out.append(_visible_violation(path, lineno, "FORBIDDEN_COPY", phrase))
            if check_guide_ui:
                for phrase in _guide_legacy_ui_hits(line):
                    out.append(_visible_violation(path, lineno, "FORBIDDEN_COPY", phrase))
    return _filter_allowed(out, lines, ALLOW_COPY_MARKER, "FORBIDDEN_COPY")


def collect_repo_copy_targets(repo_root: Path) -> list[Path]:
    targets: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        if p.is_file() and p not in seen:
            seen.add(p)
            targets.append(p)

    for rel in (
        "README.md",
        "jlc-extension/README.md",
        "jlc-extension/extension.json",
        "docs/feature-catalog.md",
        "docs/guide/.vitepress/config.mts",
        "docs/guide/index.md",
        "docs/guide/README.md",
        "scene/index.html",
        "src/eprjphys/naming.py",
        "src/eprjphys/vcs/manifest.py",
    ):
        _add(repo_root / rel)

    guide_dir = repo_root / "docs/guide"
    if guide_dir.is_dir():
        guide_mds: list[Path] = []
        for dirpath, dirnames, filenames in os.walk(guide_dir):
            dirnames[:] = sorted(
                d for d in dirnames if d not in {"node_modules", ".vitepress"}
            )
            for name in sorted(filenames):
                if name.endswith(".md"):
                    guide_mds.append(Path(dirpath) / name)
        for p in sorted(guide_mds):
            _add(p)

    skills_dir = repo_root / "skills"
    if skills_dir.is_dir():
        for p in sorted(skills_dir.rglob("*.md")):
            _add(p)

    ci_templates_dir = repo_root / "docs/ci-templates"
    if ci_templates_dir.is_dir():
        for p in sorted(ci_templates_dir.rglob("*")):
            if p.is_file():
                _add(p)

    skip_rel = {VISUAL_DIFF, HTML_ASSETS}
    for rel_dir in (
        "src/eprjphys/report",
        "src/eprjphys/vcs/ci",
        "src/eprjphys/mcp",
    ):
        d = repo_root / rel_dir
        if d.is_dir():
            for p in sorted(d.rglob("*.py")):
                rel = p.relative_to(repo_root).as_posix()
                if rel not in skip_rel:
                    _add(p)
    return targets


def collect_targets(repo_root: Path) -> list[Path]:
    targets: list[Path] = []
    src_dir = repo_root / IFRAME_SRC_DIR
    if src_dir.is_dir():
        targets.extend(
            p for p in sorted(src_dir.rglob("*")) if p.is_file() and p.suffix in UI_SUFFIXES
        )
    for rel in (IFRAME_INDEX, VISUAL_DIFF, HTML_ASSETS):
        p = repo_root / rel
        if p.is_file():
            targets.append(p)
    return targets


def check_ui_spec(repo_root: Path) -> dict[str, object]:
    repo_root = repo_root.resolve()
    expected = _load_tokens_css(repo_root)
    violations: list[Violation] = []
    targets = collect_targets(repo_root)
    repo_copy_targets = collect_repo_copy_targets(repo_root)
    for path in targets:
        rel = path.relative_to(repo_root).as_posix()
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".py":
            if rel == HTML_ASSETS:
                if "EDS_TOKENS_CSS" not in text:
                    violations.append(
                        Violation(
                            "TOKEN_BLOCK_MISSING",
                            rel,
                            1,
                            "HTML report assets must import and inline "
                            "eprjphys.report.design_tokens.EDS_TOKENS_CSS",
                        )
                    )
                continue
            violations += lint_python_ui(rel, text, expected)
            if rel == VISUAL_DIFF and "EDS_TOKENS_CSS" not in text:
                violations.append(
                    Violation(
                        "TOKEN_BLOCK_MISSING",
                        rel,
                        1,
                        "report must inline eprjphys.report.design_tokens.EDS_TOKENS_CSS",
                    )
                )
            continue
        violations += lint_ui_text(rel, text, path.suffix.lstrip("."), expected)
        if rel == SHELL_CSS:
            violations += _select_theme_violations(rel, text)
        if rel == IFRAME_INDEX and _TOKENS_BEGIN_PREFIX not in text:
            violations.append(
                Violation(
                    "TOKEN_BLOCK_MISSING",
                    rel,
                    1,
                    "assembled iframe must embed EDS_TOKENS_CSS (see build_iframe.py)",
                )
            )
    for path in repo_copy_targets:
        rel = path.relative_to(repo_root).as_posix()
        text = path.read_text(encoding="utf-8")
        violations += lint_repo_copy(rel, text, path.suffix.lower())
    all_scanned = [*targets, *repo_copy_targets]
    by_rule: dict[str, int] = {}
    for v in violations:
        by_rule[v.rule] = by_rule.get(v.rule, 0) + 1
    return {
        "ok": not violations,
        "filesScanned": [p.relative_to(repo_root).as_posix() for p in all_scanned],
        "countsByRule": dict(sorted(by_rule.items())),
        "violations": [asdict(v) for v in violations],
    }


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="EprjPhys Design System (EDS) UI lint.")
    parser.add_argument("--root", type=Path, default=default_root, help="Repository root.")
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="Print violations but always exit 0 (migration mode).",
    )
    parser.add_argument("--json", action="store_true", help="Emit the full JSON report.")
    parser.add_argument(
        "--max-lines", type=int, default=200, help="Max violations listed in text mode."
    )
    args = parser.parse_args(argv)
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        reconfigure(encoding="utf-8", errors="replace")

    report = check_ui_spec(args.root)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        violations = report["violations"]
        assert isinstance(violations, list)
        for v in violations[: args.max_lines]:
            print(f"{v['path']}:{v['line']}: {v['rule']}: {v['message']}")
        if len(violations) > args.max_lines:
            print(f"... {len(violations) - args.max_lines} more")
        status = "PASSED" if report["ok"] else "FAILED"
        mode = " (report-only)" if args.report_only else ""
        print(
            f"EDS UI lint {status}{mode}: {len(violations)} violation(s) "
            f"in {len(report['filesScanned'])} file(s) {json.dumps(report['countsByRule'])}"
        )
    if args.report_only:
        return 0
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
