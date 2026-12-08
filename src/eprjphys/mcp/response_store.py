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
from dataclasses import dataclass
from typing import Any

DEFAULT_MAX_ENTRIES: int = 32
DEFAULT_MAX_RESULT_CHARS: int = 2_000_000
DEFAULT_MAX_TOTAL_CHARS: int = 4_000_000
DEFAULT_TTL_SECONDS: float = 1800.0
DEFAULT_READ_LIMIT: int = 50
MAX_READ_LIMIT: int = 12_000
MAX_SEARCH_QUERY_CHARS: int = 200
MAX_SEARCH_MATCHES: int = 100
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


@dataclass(slots=True)
class _StoredResult:
    result_ref: str
    value: Any
    serialized_text: str
    char_len: int
    created_at: float
    expires_at: float
    tool_name: str | None = None
    is_json_value: bool = True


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


def _search_nested(
    node: Any,
    query_lower: str,
    *,
    prefix: str,
    out: list[dict[str, Any]],
    max_matches: int,
    truncated_flag: list[bool],
) -> None:
    if isinstance(node, dict):
        for raw_key, val in node.items():
            key_str = str(raw_key)
            child_path = _format_child_path(prefix, key_str)
            if query_lower in key_str.lower():
                if len(out) >= max_matches:
                    truncated_flag[0] = True
                    return
                out.append(
                    {
                        "path": child_path,
                        "match_in": "key",
                        "snippet": _make_snippet(key_str, query_lower),
                    }
                )
            _search_nested(
                val,
                query_lower,
                prefix=child_path,
                out=out,
                max_matches=max_matches,
                truncated_flag=truncated_flag,
            )
            if truncated_flag[0]:
                return
        return

    if isinstance(node, (list, tuple)):
        for idx, item in enumerate(node):
            child_path = f"{prefix}[{idx}]"
            _search_nested(
                item,
                query_lower,
                prefix=child_path,
                out=out,
                max_matches=max_matches,
                truncated_flag=truncated_flag,
            )
            if truncated_flag[0]:
                return
        return

    if node is None:
        return

    text = node if isinstance(node, str) else str(node)
    if query_lower in text.lower():
        if len(out) >= max_matches:
            truncated_flag[0] = True
            return
        out.append(
            {
                "path": prefix or "$",
                "match_in": "value",
                "snippet": _make_snippet(text, query_lower),
            }
        )


def _paginate_value(
    value: Any,
    *,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    if isinstance(value, (list, tuple)):
        total = len(value)
        sliced = list(value[offset : offset + limit])
        end = offset + len(sliced)
        done = end >= total
        return {
            "value": copy.deepcopy(sliced),
            "value_type": "list",
            "total_items": total,
            "offset": offset,
            "limit": limit,
            "done": done,
            "next_offset": None if done else end,
        }

    if isinstance(value, dict):
        items = list(value.items())
        total = len(items)
        sliced_items = items[offset : offset + limit]
        end = offset + len(sliced_items)
        done = end >= total
        return {
            "value": copy.deepcopy(dict(sliced_items)),
            "value_type": "dict",
            "total_items": total,
            "offset": offset,
            "limit": limit,
            "done": done,
            "next_offset": None if done else end,
        }

    if isinstance(value, str):
        total = len(value)
        chunk = value[offset : offset + limit]
        end = offset + len(chunk)
        done = end >= total
        return {
            "value": chunk,
            "text": chunk,
            "value_type": "str",
            "total_chars": total,
            "offset": offset,
            "limit": limit,
            "done": done,
            "next_offset": None if done else end,
        }

    return {
        "value": copy.deepcopy(value),
        "value_type": type(value).__name__,
        "offset": 0,
        "limit": limit,
        "done": True,
        "next_offset": None,
    }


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

    def save(self, payload: Any, *, tool_name: str | None = None) -> str | None:
        """Store a Python payload and return ``res_<10hex>`` (or ``None`` if oversized)."""
        if isinstance(payload, str):
            serialized = payload
            stored_val: Any = payload
            is_json_value = False
        else:
            serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            stored_val = copy.deepcopy(payload)
            is_json_value = True
        return self._put_entry(
            stored_val,
            serialized,
            tool_name=tool_name,
            is_json_value=is_json_value,
        )

    def save_serialized(self, text: str, *, tool_name: str | None = None) -> str | None:
        """Store pre-serialized text (parsing JSON if valid) and return ``res_<10hex>``."""
        if not isinstance(text, str):
            raise TypeError("text must be a str.")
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
        search: str | None = None,
        offset: int = 0,
        limit: int = DEFAULT_READ_LIMIT,
    ) -> dict[str, Any]:
        """Read a stored result with optional dot/bracket path, substring search, or pagination."""
        if not isinstance(result_ref, str) or not result_ref.strip():
            return {
                "ok": False,
                "error_code": "INVALID_ARGUMENT",
                "field": "result_ref",
                "error": "result_ref must be a non-empty string.",
            }
        if path is not None and search is not None:
            return {
                "ok": False,
                "error_code": "INVALID_ARGUMENT",
                "field": "path",
                "error": "Cannot combine 'path' and 'search' in the same read call.",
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

        with self._lock:
            now = float(self._clock())
            self._purge_expired_locked(now)
            entry = self._entries.get(result_ref)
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
            value = entry.value
            is_json_value = entry.is_json_value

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
            all_matches: list[dict[str, Any]] = []
            truncated_flag = [False]
            _search_nested(
                value,
                search.lower(),
                prefix="",
                out=all_matches,
                max_matches=MAX_SEARCH_MATCHES,
                truncated_flag=truncated_flag,
            )
            page = all_matches[offset : offset + limit]
            end = offset + len(page)
            done = end >= len(all_matches)
            return {
                "ok": True,
                "result_ref": result_ref,
                "search": search,
                "total_matches": len(all_matches),
                "matches": page,
                "matches_truncated": truncated_flag[0],
                "offset": offset,
                "limit": limit,
                "done": done,
                "next_offset": None if done else end,
            }

        if path is not None:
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
                            [str(k) for k in list(cur.keys())[:50]]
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
                    if not isinstance(cur, (list, tuple)) or step.value >= len(cur):
                        return {
                            "ok": False,
                            "error_code": "RESULT_PATH_NOT_FOUND",
                            "result_ref": result_ref,
                            "path": path,
                            "missing_at": traversed or "$",
                            "segment": step.raw,
                            "available_length": len(cur) if isinstance(cur, (list, tuple)) else 0,
                            "error": f"Index {step.raw} out of bounds at {traversed or '$'}.",
                        }
                    cur = cur[step.value]
                elif step.kind == "slice":
                    if not isinstance(cur, (list, tuple)):
                        return {
                            "ok": False,
                            "error_code": "RESULT_PATH_NOT_FOUND",
                            "result_ref": result_ref,
                            "path": path,
                            "missing_at": traversed or "$",
                            "segment": step.raw,
                            "error": f"Slice {step.raw} requires a list at {traversed or '$'}.",
                        }
                    cur = list(cur[step.value])
                traversed += step.raw

            paged = _paginate_value(cur, offset=offset, limit=limit)
            return {
                "ok": True,
                "result_ref": result_ref,
                "path": path,
                **paged,
            }

        paged = _paginate_value(value, offset=offset, limit=limit)
        return {
            "ok": True,
            "result_ref": result_ref,
            **paged,
        }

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

    def _put_entry(
        self,
        value: Any,
        serialized: str,
        *,
        tool_name: str | None,
        is_json_value: bool,
    ) -> str | None:
        char_len = len(serialized)
        if char_len > self._max_result_chars:
            return None

        with self._lock:
            now = float(self._clock())
            self._purge_expired_locked(now)

            ref = self._allocate_ref_locked(serialized)
            existing = self._entries.get(ref)
            if existing is not None and existing.serialized_text == serialized:
                existing.expires_at = now + self._ttl_seconds
                self._entries.move_to_end(ref)
                return ref

            while self._entries and (
                len(self._entries) >= self._max_entries
                or self._total_chars + char_len > self._max_total_chars
            ):
                _, oldest = self._entries.popitem(last=False)
                self._total_chars = max(0, self._total_chars - oldest.char_len)

            if self._total_chars + char_len > self._max_total_chars:
                return None

            entry = _StoredResult(
                result_ref=ref,
                value=value,
                serialized_text=serialized,
                char_len=char_len,
                created_at=now,
                expires_at=now + self._ttl_seconds,
                tool_name=tool_name,
                is_json_value=is_json_value,
            )
            self._entries[ref] = entry
            self._total_chars += char_len
            return ref

    def _allocate_ref_locked(self, serialized: str) -> str:
        nonce = 0
        while True:
            material = f"{self._salt}:{nonce}:{serialized}".encode()
            digest = hashlib.sha256(material).hexdigest()[:10]
            ref = f"res_{digest}"
            existing = self._entries.get(ref)
            if existing is None or existing.serialized_text == serialized:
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
