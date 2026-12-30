"""Fast iterative S-expression parser and tree lookup helpers for KiCad files."""

from __future__ import annotations

import math
import re

SExpr = str | list["SExpr"]

# Match only structural tokens and atoms; skip whitespace inside the regex engine
# instead of allocating match objects for every space/newline.
TOKEN_RE = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"?|[^\s()"]+')
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}

_TOKEN_RE = TOKEN_RE
_ESCAPES = ESCAPES


def unescape(quoted: str) -> str:
    body = quoted[1:-1]
    if "\\" not in body:
        return body
    out: list[str] = []
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if ch == "\\" and i + 1 < n:
            nxt = body[i + 1]
            out.append(ESCAPES.get(nxt, nxt))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def odd_trailing(tok: str) -> bool:
    """True if the closing quote of `tok` is itself escaped (odd run of backslashes)."""
    run = 0
    for ch in reversed(tok[:-1]):
        if ch != "\\":
            break
        run += 1
    return run % 2 == 1


def _line_col(text: str, offset: int) -> tuple[int, int]:
    line = text.count("\n", 0, offset) + 1
    last_nl = text.rfind("\n", 0, offset)
    col = offset - last_nl if last_nl >= 0 else offset + 1
    return line, col


def parse_sexpr(text: str) -> list[SExpr]:
    """Parse S-expression `text` into nested lists of strings (iterative, no recursion).

    Quoted and bare atoms are both returned as `str`; numbers are converted lazily.
    Raises `ValueError` with offset and line/column on unbalanced parentheses or
    unterminated strings.
    """
    if text.startswith("\ufeff"):
        text = text[1:]
    stack: list[list[SExpr]] = [[]]
    top = stack[0]
    push = stack.append
    pop = stack.pop
    unescape_fn = unescape

    for match in TOKEN_RE.finditer(text):
        tok = match.group(0)
        if tok == "(":
            child_list: list[SExpr] = []
            top.append(child_list)
            push(child_list)
            top = child_list
        elif tok == ")":
            if len(stack) == 1:
                pos = match.start()
                line, col = _line_col(text, pos)
                raise ValueError(f"Unbalanced ')' at offset {pos} (line {line}, col {col})")
            pop()
            top = stack[-1]
        elif tok[0] == '"':
            if len(tok) < 2 or tok[-1] != '"' or odd_trailing(tok):
                pos = match.start()
                line, col = _line_col(text, pos)
                raise ValueError(f"Unterminated string at offset {pos} (line {line}, col {col})")
            top.append(tok[1:-1] if "\\" not in tok else unescape_fn(tok))
        else:
            top.append(tok)
    if len(stack) != 1:
        raise ValueError("Unbalanced '(' : S-expression ended before closing all lists")
    return stack[0]


def head(node: SExpr) -> str | None:
    if isinstance(node, list) and node and isinstance(node[0], str):
        return node[0]
    return None


def children(node: SExpr, name: str) -> list[list[SExpr]]:
    if not isinstance(node, list):
        return []
    return [c for c in node[1:] if isinstance(c, list) and c and c[0] == name]


def child(node: SExpr, name: str) -> list[SExpr] | None:
    if not isinstance(node, list):
        return None
    for c in node[1:]:
        if isinstance(c, list) and c and c[0] == name:
            return c
    return None


def index_children(node: SExpr) -> dict[str, list[list[SExpr]]]:
    """Single-pass index of direct child lists by head tag to avoid repeated scans."""
    if not isinstance(node, list):
        return {}
    indexed: dict[str, list[list[SExpr]]] = {}
    for c in node[1:]:
        if isinstance(c, list) and c and isinstance(c[0], str):
            indexed.setdefault(c[0], []).append(c)
    return indexed


def first_indexed(indexed: dict[str, list[list[SExpr]]], name: str) -> list[SExpr] | None:
    hits = indexed.get(name)
    return hits[0] if hits else None


def indexed_str(indexed: dict[str, list[list[SExpr]]], name: str) -> str | None:
    node = first_indexed(indexed, name)
    if node is None:
        return None
    for item in node[1:]:
        if isinstance(item, str):
            return item
    return None


def atoms(node: SExpr | None) -> list[str]:
    if not isinstance(node, list):
        return []
    return [a for a in node[1:] if isinstance(a, str)]


def to_float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        out = float(value)
    except ValueError:
        return None
    return out if math.isfinite(out) else None


def numbers(node: SExpr | None) -> list[float]:
    if not isinstance(node, list):
        return []
    out: list[float] = []
    for item in node[1:]:
        if isinstance(item, str):
            try:
                val = float(item)
            except ValueError:
                continue
            if math.isfinite(val):
                out.append(val)
    return out


def first_number(node: SExpr | None, default: float | None = None) -> float | None:
    if not isinstance(node, list):
        return default
    for item in node[1:]:
        if isinstance(item, str):
            try:
                val = float(item)
            except ValueError:
                continue
            if math.isfinite(val):
                return val
    return default


def child_str(node: SExpr, name: str) -> str | None:
    node_child = child(node, name)
    if node_child is None:
        return None
    for item in node_child[1:]:
        if isinstance(item, str):
            return item
    return None


def footprint_text(fp: list[SExpr], kind: str) -> str:
    """Return the Reference/Value from KiCad 8 `property` or KiCad 6/7 `fp_text`."""
    prop_key = "Reference" if kind == "reference" else "Value"
    for prop in children(fp, "property"):
        prop_atoms = atoms(prop)
        if len(prop_atoms) >= 2 and prop_atoms[0] == prop_key:
            return prop_atoms[1]
    for text in children(fp, "fp_text"):
        text_atoms = atoms(text)
        if len(text_atoms) >= 2 and text_atoms[0] == kind:
            return text_atoms[1]
    return ""


# Backward-compatible internal aliases for same-package callers and legacy tests.
_atoms = atoms
_child = child
_child_str = child_str
_children = children
_first_indexed = first_indexed
_first_number = first_number
_footprint_text = footprint_text
_head = head
_index_children = index_children
_indexed_str = indexed_str
_numbers = numbers
_odd_trailing = odd_trailing
_to_float = to_float
_unescape = unescape

__all__ = [
    "ESCAPES",
    "SExpr",
    "TOKEN_RE",
    "atoms",
    "child",
    "child_str",
    "children",
    "first_indexed",
    "first_number",
    "footprint_text",
    "head",
    "index_children",
    "indexed_str",
    "numbers",
    "odd_trailing",
    "parse_sexpr",
    "to_float",
    "unescape",
]
