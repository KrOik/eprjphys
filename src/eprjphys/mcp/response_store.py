"""Thread-safe in-memory ResponseStore with bounded capacity, TTL, safe path slicing & search.

Prevents large tool payloads from flooding LLM context windows by storing full
structured results behind short opaque ``res_<10hex>`` references and serving
paginated reads, safe dot/bracket path lookups (blocking prototype-pollution
and dunder segments), and bounded case-insensitive substring searches.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from io import StringIO
from itertools import islice
from typing import Any

from .packed_rows import INDEXED, PackedRows, pack_nested

_LISTS = (list, tuple, PackedRows)

DEFAULT_MAX_ENTRIES: int = 32
DEFAULT_MAX_RESULT_CHARS: int = 2_000_000
DEFAULT_MAX_TOTAL_CHARS: int = 4_000_000
DEFAULT_TTL_SECONDS: float = 1800.0
DEFAULT_READ_LIMIT: int = 50
MAX_READ_LIMIT: int = 12_000
MAX_SEARCH_QUERY_CHARS: int = 200
MAX_SEARCH_MATCHES: int = 100
MAX_READ_PATHS: int = 8
MAX_PATH_CHARS: int = 256
SEARCH_PREVIEW_RADIUS: int = 60

FORBIDDEN_PATH_SEGMENTS: frozenset[str] = frozenset(
    {"__proto__", "prototype", "constructor"}
)

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")
_INT_INDEX_RE = re.compile(r"^-?\d+$")
_SLICE_RE = re.compile(r"^(-?\d*):(-?\d*)$")


def is_forbidden_path_segment(segment: str) -> bool:
    """Return True if a path segment is prototype-pollution or dunder (``__*__``)."""
    if segment in FORBIDDEN_PATH_SEGMENTS:
        return True
    return len(segment) >= 4 and segment.startswith("__") and segment.endswith("__")


@dataclass(frozen=True, slots=True)
class _PathStep:
    kind: str  # "key" | "index" | "slice"
    value: Any
    raw: str


class PathParseError(ValueError):
    """Raised on malformed or forbidden path syntax."""

    def __init__(self, code: str, message: str, *, segment: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.segment = segment


def parse_safe_path(path: str) -> list[_PathStep]:
    """Parse dot/bracket path expressions while blocking forbidden/dunder segments.

    Supported forms:
    - ``layers.top``
    - ``hotspots[0].segments``
    - ``items["weird.key"][1]`` / ``items['key']``
    - ``hotspots[0:5]``
    """
    if not isinstance(path, str) or not path.strip():
        raise PathParseError("INVALID_PATH", "Path must be a non-empty string.")
    if path != path.strip():
        raise PathParseError("INVALID_PATH", "Path must not have leading or trailing whitespace.")

    steps: list[_PathStep] = []
    n = len(path)
    i = 0

    while i < n:
        ch = path[i]
        if ch == ".":
            if i == 0 or i + 1 >= n or path[i + 1] in ".[":
                raise PathParseError(
                    "INVALID_PATH", f"Malformed dot in path {path!r} at index {i}."
                )
            i += 1
            start = i
            while i < n and path[i] not in ".[":
                i += 1
            seg = path[start:i]
            if not seg or not _IDENT_RE.match(seg):
                raise PathParseError(
                    "INVALID_PATH", f"Invalid dot segment {seg!r} in path {path!r}.", segment=seg
                )
            if is_forbidden_path_segment(seg):
                raise PathParseError(
                    "FORBIDDEN_PATH_SEGMENT",
                    f"Access to forbidden path segment {seg!r} is blocked.",
                    segment=seg,
                )
            steps.append(_PathStep(kind="key", value=seg, raw=f".{seg}"))
            continue

        if ch == "[":
            i += 1
            if i >= n:
                raise PathParseError("INVALID_PATH", f"Unterminated '[' in path {path!r}.")
            if path[i] in ('"', "'"):
                quote = path[i]
                i += 1
                buf: list[str] = []
                closed = False
                while i < n:
                    cur = path[i]
                    if cur == "\\" and i + 1 < n:
                        buf.append(path[i + 1])
                        i += 2
                        continue
                    if cur == quote:
                        closed = True
                        i += 1
                        break
                    buf.append(cur)
                    i += 1
                if not closed or i >= n or path[i] != "]":
                    raise PathParseError(
                        "INVALID_PATH", f"Unterminated quoted key in path {path!r}."
                    )
                i += 1
                seg = "".join(buf)
                if is_forbidden_path_segment(seg):
                    raise PathParseError(
                        "FORBIDDEN_PATH_SEGMENT",
                        f"Access to forbidden path segment {seg!r} is blocked.",
                        segment=seg,
                    )
                steps.append(_PathStep(kind="key", value=seg, raw=f"[{quote}{seg}{quote}]"))
            else:
                end = path.find("]", i)
                if end == -1:
                    raise PathParseError("INVALID_PATH", f"Unterminated '[' in path {path!r}.")
                token = path[i:end]
                i = end + 1
                if _INT_INDEX_RE.match(token):
                    idx = int(token)
                    if idx < 0:
                        raise PathParseError(
                            "INVALID_PATH",
                            f"Negative index [{idx}] is not allowed in path {path!r}.",
                            segment=token,
                        )
                    steps.append(_PathStep(kind="index", value=idx, raw=f"[{idx}]"))
                else:
                    m_slice = _SLICE_RE.match(token)
                    if m_slice is None:
                        raise PathParseError(
                            "INVALID_PATH",
                            (
                                f"Invalid bracket token [{token}] in path {path!r}; "
                                "expected index, slice, or quoted key."
                            ),
                            segment=token,
                        )
                    s_raw, e_raw = m_slice.group(1), m_slice.group(2)
                    s_val = int(s_raw) if s_raw else None
                    e_val = int(e_raw) if e_raw else None
                    if (s_val is not None and s_val < 0) or (e_val is not None and e_val < 0):
                        raise PathParseError(
                            "INVALID_PATH",
                            f"Negative slice bounds [{token}] are not allowed.",
                            segment=token,
                        )
                    steps.append(
                        _PathStep(kind="slice", value=slice(s_val, e_val), raw=f"[{token}]")
                    )
            continue

        if steps:
            raise PathParseError(
                "INVALID_PATH", f"Expected '.' or '[' before {path[i:]!r} in path {path!r}."
            )
        start = i
        while i < n and path[i] not in ".[":
            i += 1
        seg = path[start:i]
        if not seg or not _IDENT_RE.match(seg):
            raise PathParseError(
                "INVALID_PATH", f"Invalid leading segment {seg!r} in path {path!r}.", segment=seg
            )
        if is_forbidden_path_segment(seg):
            raise PathParseError(
                "FORBIDDEN_PATH_SEGMENT",
                f"Access to forbidden path segment {seg!r} is blocked.",
                segment=seg,
            )
        steps.append(_PathStep(kind="key", value=seg, raw=seg))

    if not steps:
        raise PathParseError("INVALID_PATH", "Path must contain at least one segment.")
    return steps


_UNDECODED = object()


@dataclass(slots=True)
class _StoredResult:
    result_ref: str
    value: Any
    serialized_text: str
    char_len: int
    raw_size: int
    created_at: float
    expires_at: float
    tool_name: str | None = None
    is_json_value: bool = True
    search_cursor: _SearchCursor | None = None
    search_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    decode_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def unpack(self):
        # Most compact replies are never drilled into. Keep only the immutable
        # wire copy until a reader actually requests a path or a search.
        with self.decode_lock:
            if self.value is _UNDECODED:
                self.value = json.loads(self.serialized_text)
            return self.value


def _make_snippet(text: str, query_lower: str, radius: int = SEARCH_PREVIEW_RADIUS) -> str:
    idx = text.lower().find(query_lower)
    if idx < 0:
        return text[: radius * 2]
    start = max(0, idx - radius)
    end = min(len(text), idx + len(query_lower) + radius)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(text) else ""
    return f"{prefix}{text[start:end]}{suffix}"


def _format_child_path(parent: str, key: str) -> str:
    if _IDENT_RE.match(key) and not is_forbidden_path_segment(key):
        return f"{parent}.{key}" if parent else key
    escaped = key.replace("\\", "\\\\").replace('"', '\\"')
    return f'{parent}["{escaped}"]'


def _search_nested(node: Any, query_lower: str, prefix: str = ""):
    """Yield matching keys and leaves in document order, without allocating all matches."""
    if isinstance(node, dict):
        for raw_key, val in node.items():
            key = str(raw_key)
            path = _format_child_path(prefix, key)
            if query_lower in key.lower():
                yield path, "key", key
            yield from _search_nested(val, query_lower, path)
    elif isinstance(node, _LISTS):
        for idx, item in enumerate(node):
            yield from _search_nested(item, query_lower, f"{prefix}[{idx}]")
    elif node is not None:
        text = node if isinstance(node, str) else str(node)
        if query_lower in text.lower():
            yield prefix or "$", "value", text


class _SearchCursor:
    """Count once, then stream subsequent pages with one lookahead and bounded memory."""

    def __init__(self, needle: str):
        self.needle = needle
        self.total = None
        self.position = 0
        self.stream = None
        self.head = None

    def _advance(self):
        self.position += 1
        self.head = next(self.stream, None)

    def read(self, value, offset, limit, budget):
        if self.total is not None and offset >= self.total:
            return [], self.total
        if self.stream is None or offset < self.position:
            self.stream = _search_nested(value, self.needle)
            self.head = next(self.stream, None)
            self.position = 0
        while self.head is not None and self.position < offset:
            self._advance()

        page = []
        size = 2
        while self.head is not None and len(page) < min(limit, MAX_SEARCH_MATCHES):
            path, kind, text = self.head
            row = dict(path=path, match_in=kind, snippet=_make_snippet(text, self.needle))
            cost = _encoded_size(row) + 1
            if budget is not None and size + cost > budget:
                if page:
                    break
                # A single pathological key must neither flood the reply nor stall paging.
                row = dict(path_omitted=True, match_in=kind, snippet=row["snippet"][:32])
                while row["snippet"] and _encoded_size(row) + 3 > budget:
                    row["snippet"] = row["snippet"][:len(row["snippet"]) // 2]
                cost = _encoded_size(row) + 1
            page.append(row)
            size += cost
            self._advance()

        if self.total is None:
            # Report exact totals on page one without collecting an unbounded match list.
            # One further walk then serves an entire sequential series of follow-up pages.
            self.total = self.position + int(self.head is not None) + sum(1 for _ in self.stream)
            self.stream = self.head = None
        return page, self.total


def _encoded_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def _directory_row(parent, key, value, mapping):
    path = _format_child_path(parent, str(key)) if mapping else f"{parent}[{key}]"
    kind = type(value).__name__
    if isinstance(value, INDEXED):
        kind = "dict" if isinstance(value, dict) else "list"
    row = dict(path=path, value_type=kind)
    if isinstance(value, (dict, *_LISTS)):
        row["items"] = len(value)
    elif isinstance(value, str):
        row["chars"] = len(value)
    return row


def _paginate_value(
    value: Any, *, offset: int, limit: int, parent: str = "", budget: int | None = None,
    directory: bool = False,
) -> dict[str, Any]:
    """Page immediate children, returning paths instead of a single enormous nested item."""
    result = {"offset": offset, "limit": limit}
    if isinstance(value, (dict, *_LISTS)):
        mapping = isinstance(value, dict)
        total = len(value)
        entries = (
            islice(value.items(), min(total, offset), min(total, offset + limit))
            if mapping else enumerate(value[offset:offset + limit], offset)
        )
        page = []
        size = 2
        for key, item in entries:
            if isinstance(item, INDEXED) and not directory:
                # The enclosing report is a directory, not a request to
                # expand every row. Exact paths retain the original offsets.
                return _paginate_value(
                    value, offset=offset, limit=limit, parent=parent, budget=budget,
                    directory=True,
                )
            if directory:
                row = _directory_row(parent, key, item, mapping)
            else:
                row = (key, item) if mapping else item
            if budget is not None:
                cost = _encoded_size(row) + 1
                if size + cost > budget:
                    if page:
                        break
                    if not directory:
                        return _paginate_value(
                            value, offset=offset, limit=limit, parent=parent, budget=budget,
                            directory=True,
                        )
                    # An unrepresentable key must not trap callers on the same page forever.
                    row = dict(path_omitted=True, value_type=type(item).__name__)
                size += cost
            page.append(row)
        result.update(value_type="dict" if mapping else "list", total_items=total)
        if directory:
            result["directory"] = page
        else:
            result["value"] = copy.deepcopy(dict(page) if mapping else page)
    elif isinstance(value, str):
        total = len(value)
        page = value[offset:offset + limit]
        if budget is not None:
            while len(page) > 1 and 2 * _encoded_size(page) > budget:
                page = page[:len(page)//2]
        result.update(value=page, text=page, value_type="str", total_chars=total)
    else:
        result.update(
            value=copy.deepcopy(value), value_type=type(value).__name__,
            offset=0, done=True, next_offset=None,
        )
        return result
    end = offset + len(page)
    result.update(done=end >= total, next_offset=None if end >= total else end)
    return result


def _lookup_path(value, is_json_value, result_ref, path, budget, *, exact=False):
    """Resolve one path without copying a large subtree before applying its output budget."""
    try:
        steps = parse_safe_path(path)
    except PathParseError as exc:
        return {
            "ok": False,
            "error_code": exc.code,
            "result_ref": result_ref,
            "path": path,
            "segment": exc.segment,
            "error": exc.message,
        }

    if not is_json_value and isinstance(value, str):
        return {
            "ok": False,
            "error_code": "RESULT_NOT_JSON",
            "result_ref": result_ref,
            "path": path,
            "error": "Stored result is plain text and cannot be traversed by path.",
        }

    cur: Any = value
    traversed = ""
    for step in steps:
        if step.kind == "key":
            if not isinstance(cur, dict) or step.value not in cur:
                avail = (
                    [str(k)[:48] for k in islice(cur, 12 if budget else 50)]
                    if isinstance(cur, dict)
                    else []
                )
                return {
                    "ok": False,
                    "error_code": "RESULT_PATH_NOT_FOUND",
                    "result_ref": result_ref,
                    "path": path,
                    "missing_at": traversed or "$",
                    "segment": step.value,
                    "available_keys": avail,
                    "error": f"Path key {step.value!r} not found at {traversed or '$'}.",
                }
            cur = cur[step.value]
        elif step.kind == "index":
            if not isinstance(cur, _LISTS) or step.value >= len(cur):
                return {
                    "ok": False,
                    "error_code": "RESULT_PATH_NOT_FOUND",
                    "result_ref": result_ref,
                    "path": path,
                    "missing_at": traversed or "$",
                    "segment": step.raw,
                    "available_length": len(cur) if isinstance(cur, _LISTS) else 0,
                    "error": f"Index {step.raw} out of bounds at {traversed or '$'}.",
                }
            cur = cur[step.value]
        elif step.kind == "slice":
            if exact:
                return dict(ok=False, error_code="INVALID_PATH", field="paths",
                            error="Use a single path for slicing or pages.")
            if not isinstance(cur, _LISTS):
                return {
                    "ok": False,
                    "error_code": "RESULT_PATH_NOT_FOUND",
                    "result_ref": result_ref,
                    "path": path,
                    "missing_at": traversed or "$",
                    "segment": step.raw,
                    "error": f"Slice {step.raw} requires a list at {traversed or '$'}.",
                }
            cur = cur[step.value]
        traversed += step.raw
    return {"ok": True, "value": cur}


def _read_paths(value, is_json_value, result_ref, paths, budget):
    """Return complete values from one immutable snapshot, with explicit gaps."""
    values = {}
    missing = []
    omitted = []
    # Reserve enough for all names, flags, the short reference and recovery instructions.
    remaining = budget - 256 - _encoded_size(paths) - _encoded_size(result_ref) - len(paths)
    for path in paths:
        field = _lookup_path(value, is_json_value, result_ref, path, budget, exact=True)
        if not field["ok"]:
            if field["error_code"] != "RESULT_PATH_NOT_FOUND":
                return field
            missing.append(path)
            continue
        item = field["value"]
        # Most oversized requests are arrays of many pads or large strings.
        if isinstance(item, INDEXED) or (
            isinstance(item, (dict, list, str)) and len(item) > remaining
        ):
            omitted.append(path)
            continue
        cost = _encoded_size(item)
        if cost > remaining:
            omitted.append(path)
            continue
        values[path] = copy.deepcopy(item)
        remaining -= cost
    reply = dict(ok=True, complete=not (missing or omitted), values=values)
    if missing:
        reply["missing"] = missing
    if omitted:
        reply["omitted"] = omitted
        reply["next_action"] = "Read each omitted path separately with path and next_offset."
    reply["result_ref"] = result_ref
    return reply


def _field_paths_ok(fields, budget):
    return (
        isinstance(fields, list)
        and 1 <= len(fields) <= MAX_READ_PATHS
        and all(isinstance(p, str) and 1 <= len(p) <= MAX_PATH_CHARS for p in fields)
        and len(set(fields)) == len(fields)
        and _encoded_size(fields) <= min(2048, (budget or 4096) // 2)
    )


def _column_item(value, steps, missing):
    """Only keys and non-negative indices from parse_safe_path. Never follow attributes."""
    for step in steps:
        if (step.kind == "key" and isinstance(value, dict) and step.value in value) or (
            step.kind == "index" and isinstance(value, _LISTS) and step.value < len(value)
        ):
            value = value[step.value]
        else:
            return missing
    return value


def _read_columns(value, result_ref, path, columns, offset, limit, budget):
    """Project an array by relative paths. Missing, oversized and JSON null are distinct."""
    if not isinstance(value, _LISTS):
        return dict(ok=False, error_code="INVALID_ARGUMENT", field="columns",
                    error="Select an array with path before using columns.")
    try:
        fields = [parse_safe_path(column) for column in columns]
    except PathParseError as exc:
        return dict(ok=False, error_code=exc.code, field="columns", error=exc.message)
    if any(step.kind == "slice" for steps in fields for step in steps):
        return dict(ok=False, error_code="INVALID_PATH", field="columns",
                    error="Use exact relative column paths and offset for paging.")
    total = len(value)
    rows, missing, omitted = [], [], []
    reply = dict(
        ok=True, path=path, columns=list(columns), total_items=total, offset=offset, limit=limit,
        rows=rows, missing_cells=missing, omitted_cells=omitted,
        cell_indices="absolute row, column (zero-based)", done=False, next_offset=total,
        result_ref=result_ref,
    )
    # Reserve the response envelope and account for the added commas in each array.
    remaining = budget - _encoded_size(reply) - 4  # next_offset can become null
    if remaining < 0:
        return dict(ok=False, error_code="INVALID_ARGUMENT", field="columns",
                    error="Use fewer columns or shorter paths within the read budget.")
    absent = object()
    for i in range(offset, min(total, offset + limit)):
        row, gaps, dropped = [], [], []
        weights = []
        source = value[i]
        for j, steps in enumerate(fields):
            item = _column_item(source, steps, absent)
            if item is absent:
                gaps.append([i, j])
                item = None
            # Avoid serializing an entire polygon or long log just to omit it.
            if isinstance(item, INDEXED) or (
                isinstance(item, (dict, list, str)) and len(item) > budget
            ):
                dropped.append([i, j])
                item = None
            row.append(item)
            weights.append(_encoded_size(item))
        cost = 2 + len(row) + sum(weights)
        cost += sum(_encoded_size(pos) + 1 for pos in gaps + dropped)
        if cost > remaining and rows:
            break
        # Preserve progress, small identifiers and complete cell values, even
        # when a single item would otherwise make this page unreadable.
        if cost > remaining:
            for j in sorted(range(len(row)), key=weights.__getitem__, reverse=True):
                saving = weights[j] - 4 - _encoded_size([i, j]) - 1
                if saving <= 0:
                    continue
                row[j] = None
                dropped.append([i, j])
                cost -= saving
                if cost <= remaining:
                    break
            if cost > remaining:
                return dict(ok=False, error_code="INVALID_ARGUMENT", field="columns",
                            error="Use fewer columns or shorter paths within the read budget.")
        remaining -= cost
        rows.append(copy.deepcopy(row))
        missing.extend(gaps)
        omitted.extend(sorted(dropped))
    end = offset + len(rows)
    reply.update(done=end >= total, next_offset=None if end >= total else end)
    if not missing:
        reply.pop("missing_cells")
    if not omitted:
        reply.pop("omitted_cells")
    if not (missing or omitted):
        reply.pop("cell_indices")
    return reply


def slice_document(value: Any, *, raw_size: int, **options) -> dict[str, Any]:
    """Apply the same selectors to an already decoded, request-local CLI document."""
    entry = _StoredResult(
        result_ref="local", value=value, serialized_text="", char_len=raw_size,
        raw_size=raw_size, created_at=0.0, expires_at=0.0,
    )
    reply = _read_entry(entry, entry.result_ref, **options)
    reply.pop("result_ref", None)
    return reply


def _read_entry(
    entry: _StoredResult | None,
    result_ref: str,
    *,
    path: str | None = None,
    paths: list[str] | None = None,
    columns: list[str] | None = None,
    search: str | None = None,
    offset: int = 0,
    limit: int = DEFAULT_READ_LIMIT,
    directory: bool = False,
    budget: int | None = None,
) -> dict[str, Any]:
    if columns is not None and (
        paths is not None or directory or search is not None
        or not _field_paths_ok(columns, budget)
        or (path is not None and (not isinstance(path, str) or len(path) > MAX_PATH_CHARS))
    ):
        return dict(
            ok=False, error_code="INVALID_ARGUMENT", field="columns",
            error=f"Use 1–{MAX_READ_PATHS} distinct column paths on an array, "
                  "without paths, directory or search.",
        )
    if paths is not None:
        if (
            path is not None or directory or search is not None or offset != 0
            or limit != DEFAULT_READ_LIMIT
        ):
            return dict(
                ok=False, error_code="INVALID_ARGUMENT", field="paths",
                error="Use paths alone without path, directory, search or pagination.",
            )
        if not _field_paths_ok(paths, budget):
            return dict(
                ok=False, error_code="INVALID_ARGUMENT", field="paths",
                error=f"Use 1–{MAX_READ_PATHS} distinct short field paths (up to 2 KiB).",
            )
    if (path is not None or directory) and search is not None:
        return {
            "ok": False,
            "error_code": "INVALID_ARGUMENT",
            "field": "path",
            "error": "Cannot combine path/directory and search in the same read call.",
        }
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        return {
            "ok": False,
            "error_code": "INVALID_ARGUMENT",
            "field": "offset",
            "error": "offset must be a non-negative integer.",
        }
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or limit < 1
        or limit > MAX_READ_LIMIT
    ):
        return {
            "ok": False,
            "error_code": "INVALID_ARGUMENT",
            "field": "limit",
            "error": f"limit must be an integer between 1 and {MAX_READ_LIMIT}.",
        }

    if entry is None:
        return {
            "ok": False,
            "error_code": "RESULT_EXPIRED",
            "result_ref": result_ref,
            "error": (
                f"Stored result '{result_ref}' was not found or has expired/been evicted. "
                "Re-run the producing tool to regenerate."
            ),
        }
    # Decoding large evidence must not block reads of other results.
    value = entry.unpack()
    is_json_value = entry.is_json_value

    if paths is not None:
        return _read_paths(value, is_json_value, result_ref, paths, min(budget or 4096, 4096))

    # A byte limit applies to the entire JSON body, including continuation
    # metadata, UTF-8 paths and repeated search text. A page index cannot
    # exceed the length of the stored JSON. Reserve four digits for null.
    bound = max(entry.raw_size, 1000)
    header = dict(ok=True, result_ref=result_ref, offset=offset, limit=limit)
    if search is not None:
        if not isinstance(search, str) or not search.strip():
            return {
                "ok": False,
                "error_code": "INVALID_ARGUMENT",
                "field": "search",
                "error": "search must be a non-empty string.",
            }
        if len(search) > MAX_SEARCH_QUERY_CHARS:
            return {
                "ok": False,
                "error_code": "INVALID_ARGUMENT",
                "field": "search",
                "error": f"search query exceeds {MAX_SEARCH_QUERY_CHARS} characters.",
            }
        header["search"] = search
        if budget is not None:
            budget -= _encoded_size(dict(
                header, total_matches=bound, matches=[], matches_truncated=False,
                done=False, next_offset=bound,
            ))
            if budget < 80:
                return dict(ok=False, error_code="INVALID_ARGUMENT", field="search",
                            error="Search parameters exceed the read budget.")
        # Serialize only concurrent searches of the same immutable result. The
        # cursor is discarded with its entry or when the search term changes.
        with entry.search_lock:
            needle = search.lower()
            if entry.search_cursor is None or entry.search_cursor.needle != needle:
                entry.search_cursor = _SearchCursor(needle)
            page, total = entry.search_cursor.read(value, offset, limit, budget)
        end = offset + len(page)
        done = end >= total
        return {
            **header,
            "total_matches": total,
            "matches": page,
            "matches_truncated": not done,
            "done": done,
            "next_offset": None if done else end,
        }

    cur = value
    if path is not None:
        header["path"] = path
        if budget is not None and _encoded_size(header) + 128 > budget:
            return dict(ok=False, error_code="INVALID_ARGUMENT", field="path",
                        error="Path exceeds the read budget.")
        field = _lookup_path(value, is_json_value, result_ref, path, budget)
        if not field["ok"]:
            return field
        cur = field["value"]
    if columns is not None:
        return _read_columns(
            cur, result_ref, path, columns, offset, limit, min(budget or 4096, 4096)
        )
    if budget is not None:
        envelope = dict(header, value_type="dict", done=False, next_offset=bound)
        if isinstance(cur, str):
            envelope.update(total_chars=bound, text="", value="")
        else:
            envelope.update(total_items=bound, directory=[])
        budget -= _encoded_size(envelope)
        if budget < 64:
            return dict(ok=False, error_code="INVALID_ARGUMENT", field="path",
                        error="Page parameters exceed the read budget.")
    page = _paginate_value(
        cur, offset=offset, limit=limit, parent=path or "", budget=budget, directory=directory,
    )
    return {**header, **page}


class ResponseStore:
    """Thread-safe bounded in-memory store for large MCP tool outputs."""

    def __init__(
        self,
        *,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        max_result_chars: int = DEFAULT_MAX_RESULT_CHARS,
        max_total_chars: int = DEFAULT_MAX_TOTAL_CHARS,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be positive.")
        if max_result_chars <= 0 or max_total_chars <= 0:
            raise ValueError("Character capacity limits must be positive.")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive.")

        self._max_entries = int(max_entries)
        self._max_result_chars = int(max_result_chars)
        self._max_total_chars = int(max_total_chars)
        self._ttl_seconds = float(ttl_seconds)
        self._clock = clock
        self._salt = secrets.token_hex(16)

        self._lock = threading.RLock()
        self._entries: OrderedDict[str, _StoredResult] = OrderedDict()
        self._total_chars: int = 0

    def save(
        self, payload: Any, *, tool_name: str | None = None, row_fields: tuple[str, ...] = (),
        nested_fields: tuple[str, ...] = (),
    ) -> str | None:
        """Keep a snapshot, optionally storing large top-level tables as indexed blocks."""
        if row_fields and isinstance(payload, dict) and all(isinstance(k, str) for k in payload):
            tables = {
                k: v for k, v in payload.items()
                if k in row_fields and isinstance(v, list) and len(v) >= 256
            }
            if tables:
                return self._save_tables(payload, tables, tool_name)
        if isinstance(payload, str):
            serialized = payload
            stored_val: Any = payload
            is_json_value = False
        else:
            serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            capacity = min(self._max_result_chars, self._max_total_chars)
            if nested_fields and len(serialized) > capacity:
                identity = "\x00nested:" + hashlib.sha256(serialized.encode()).hexdigest()
                # Changing only the response view must not rebuild all the tables.
                with self._lock:
                    now = float(self._clock())
                    self._purge_expired_locked(now)
                    ref = self._allocate_ref_locked(identity, True)
                    if self._refresh_locked(ref, now):
                        return ref
                packed = pack_nested(serialized, limit=capacity, table_keys=nested_fields)
                if packed is None:
                    return None
                snapshot, weight, raw_size = packed
                return self._put_entry(
                    snapshot, identity,
                    tool_name=tool_name, is_json_value=True, storage_size=weight, raw_size=raw_size,
                )
            stored_val = _UNDECODED
            is_json_value = True
        return self._put_entry(
            stored_val,
            serialized,
            tool_name=tool_name,
            is_json_value=is_json_value,
        )

    def _save_tables(self, payload, tables, tool_name):
        capacity = min(self._max_result_chars, self._max_total_chars)
        header = json.dumps(
            {k: v for k, v in payload.items() if k not in tables},
            ensure_ascii=False, separators=(",", ":"),
        )
        if len(header) >= capacity:
            return None
        # Bind the complete ordered snapshot to its short reference internally.
        # Do not retain the producer's mutable lists or an uncompressed copy.
        digest = hashlib.sha256(json.dumps([list(payload), header]).encode())
        decoded = json.loads(header)
        size = raw_size = len(header)
        for name, rows in tables.items():
            packed = PackedRows.pack(rows, limit=capacity - size)
            if packed is None:
                # One unusually wide cell can prevent packing. Preserve plain
                # storage when it fits, without building an oversized document.
                encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))
                buffer = StringIO()
                remaining = capacity
                for part in encoder.iterencode(payload):
                    remaining -= len(part)
                    if remaining < 0:
                        return None
                    buffer.write(part)
                return self._put_entry(
                    _UNDECODED, buffer.getvalue(), tool_name=tool_name, is_json_value=True
                )
            digest.update(len(packed.blocks.data).to_bytes(8, "big"))
            for block in packed.blocks.data:
                digest.update(block)
            decoded[name] = packed
            size += packed.storage_size
            raw_size += packed.raw_size + _encoded_size(name) + 2
        return self._put_entry(
            {k: decoded[k] for k in payload},
            "\x00rows:" + digest.hexdigest(),
            tool_name=tool_name,
            is_json_value=True,
            storage_size=size,
            raw_size=raw_size,
        )

    def save_serialized(self, text: str, *, tool_name: str | None = None) -> str | None:
        """Store pre-serialized text (parsing JSON if valid) and return ``res_<10hex>``."""
        if not isinstance(text, str):
            raise TypeError("text must be a str.")
        if len(text) > min(self._max_result_chars, self._max_total_chars):
            return None
        try:
            parsed = json.loads(text)
            is_json = True
        except json.JSONDecodeError:
            parsed = text
            is_json = False
        return self._put_entry(parsed, text, tool_name=tool_name, is_json_value=is_json)

    def read(
        self,
        result_ref: str,
        *,
        path: str | None = None,
        paths: list[str] | None = None,
        columns: list[str] | None = None,
        search: str | None = None,
        offset: int = 0,
        limit: int = DEFAULT_READ_LIMIT,
        directory: bool = False,
        budget: int | None = None,
    ) -> dict[str, Any]:
        """Read a stored result with optional dot/bracket path, substring search, or pagination."""
        if not isinstance(result_ref, str) or not result_ref.strip():
            return {
                "ok": False,
                "error_code": "INVALID_ARGUMENT",
                "field": "result_ref",
                "error": "result_ref must be a non-empty string.",
            }
        with self._lock:
            now = float(self._clock())
            self._purge_expired_locked(now)
            entry = self._entries.get(result_ref)
        return _read_entry(
            entry, result_ref, path=path, paths=paths, columns=columns, search=search,
            offset=offset, limit=limit, directory=directory, budget=budget,
        )

    def delete(self, result_ref: str) -> bool:
        with self._lock:
            removed = self._entries.pop(result_ref, None)
            if removed is None:
                return False
            self._total_chars = max(0, self._total_chars - removed.char_len)
            return True

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._total_chars = 0

    def stats(self) -> dict[str, Any]:
        with self._lock:
            self._purge_expired_locked(float(self._clock()))
            return {
                "entries": len(self._entries),
                "max_entries": self._max_entries,
                "total_chars": self._total_chars,
                "max_total_chars": self._max_total_chars,
                "ttl_seconds": self._ttl_seconds,
            }

    def __len__(self) -> int:
        with self._lock:
            self._purge_expired_locked(float(self._clock()))
            return len(self._entries)

    def _refresh_locked(self, ref, now):
        existing = self._entries.get(ref)
        if existing is None:
            return False
        existing.expires_at = now + self._ttl_seconds
        self._entries.move_to_end(ref)
        return True

    def _put_entry(
        self,
        value: Any,
        serialized: str,
        *,
        tool_name: str | None,
        is_json_value: bool,
        storage_size: int | None = None,
        raw_size: int | None = None,
    ) -> str | None:
        char_len = storage_size if storage_size is not None else len(serialized)
        if char_len > min(self._max_result_chars, self._max_total_chars):
            return None

        with self._lock:
            now = float(self._clock())
            self._purge_expired_locked(now)

            ref = self._allocate_ref_locked(serialized, is_json_value)
            if self._refresh_locked(ref, now):
                return ref

            while self._entries and (
                len(self._entries) >= self._max_entries
                or self._total_chars + char_len > self._max_total_chars
            ):
                _, oldest = self._entries.popitem(last=False)
                self._total_chars = max(0, self._total_chars - oldest.char_len)

            entry = _StoredResult(
                result_ref=ref,
                value=value,
                serialized_text=serialized,
                char_len=char_len,
                raw_size=raw_size if raw_size is not None else len(serialized),
                created_at=now,
                expires_at=now + self._ttl_seconds,
                tool_name=tool_name,
                is_json_value=is_json_value,
            )
            self._entries[ref] = entry
            self._total_chars += char_len
            return ref

    def _allocate_ref_locked(self, serialized: str, is_json_value: bool) -> str:
        nonce = 0
        while True:
            digest = hashlib.sha256(f"{self._salt}:{nonce}:{is_json_value}:".encode())
            digest.update(serialized.encode())
            ref = f"res_{digest.hexdigest()[:10]}"
            existing = self._entries.get(ref)
            if existing is None or (
                existing.is_json_value == is_json_value and existing.serialized_text == serialized
            ):
                return ref
            nonce += 1

    def _purge_expired_locked(self, now: float) -> None:
        expired_keys = [k for k, entry in self._entries.items() if now >= entry.expires_at]
        for key in expired_keys:
            removed = self._entries.pop(key)
            self._total_chars = max(0, self._total_chars - removed.char_len)


__all__ = [
    "DEFAULT_MAX_ENTRIES",
    "DEFAULT_MAX_RESULT_CHARS",
    "DEFAULT_MAX_TOTAL_CHARS",
    "DEFAULT_READ_LIMIT",
    "DEFAULT_TTL_SECONDS",
    "FORBIDDEN_PATH_SEGMENTS",
    "MAX_READ_LIMIT",
    "MAX_SEARCH_MATCHES",
    "MAX_SEARCH_QUERY_CHARS",
    "PathParseError",
    "ResponseStore",
    "is_forbidden_path_segment",
    "parse_safe_path",
]
