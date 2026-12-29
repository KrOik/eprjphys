"""Transport-agnostic opaque cursor pagination helpers."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Sequence
from typing import TypeVar

T = TypeVar("T")


def encode_offset_cursor(offset: int, *, scope: str = "") -> str:
    """Encode a non-negative integer page offset into an opaque URL-safe cursor token."""
    if offset < 0:
        raise ValueError("Pagination offset must be >= 0")
    payload: dict[str, int | str] = {"o": int(offset)}
    if scope:
        payload["s"] = scope
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_offset_cursor(cursor: str | None, *, expected_scope: str = "") -> int:
    """Decode an opaque cursor token back into a non-negative integer offset."""
    if cursor is None or not cursor.strip():
        return 0
    token = cursor.strip()
    pad = "=" * ((4 - (len(token) % 4)) % 4)
    try:
        decoded_bytes = base64.urlsafe_b64decode((token + pad).encode("ascii"))
        obj = json.loads(decoded_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise ValueError(f"Invalid pagination cursor {cursor!r}.") from exc

    if (
        not isinstance(obj, dict)
        or not isinstance(obj.get("o"), int)
        or isinstance(obj.get("o"), bool)
    ):
        raise ValueError(f"Malformed pagination cursor {cursor!r}.")
    offset = int(obj["o"])
    if offset < 0:
        raise ValueError(f"Negative offset in pagination cursor {cursor!r}.")
    if expected_scope and obj.get("s", "") != expected_scope:
        raise ValueError(f"Pagination cursor {cursor!r} belongs to a different query scope.")
    return offset


def paginate_sequence(
    items: Sequence[T],
    *,
    cursor: str | None = None,
    limit: int = 50,
    scope: str = "",
) -> tuple[list[T], str | None]:
    """Slice `items` using opaque cursor pagination, returning `(page_items, next_cursor)`."""
    if limit < 1:
        raise ValueError("limit must be >= 1")
    offset = decode_offset_cursor(cursor, expected_scope=scope)
    total = len(items)
    if offset >= total:
        return [], None
    end = offset + limit
    page_items = list(items[offset:end])
    next_cursor = encode_offset_cursor(end, scope=scope) if end < total else None
    return page_items, next_cursor


__all__ = [
    "decode_offset_cursor",
    "encode_offset_cursor",
    "paginate_sequence",
]
