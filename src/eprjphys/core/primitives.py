"""Small stdlib-only primitive helpers shared across EprjPhys layers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


def utc_iso_now() -> str:
    """Return the current UTC timestamp formatted as ISO-8601 ``YYYY-MM-DDTHH:MM:SSZ``."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_optional_str(value: Any) -> str | None:
    """Strip ``value`` as a string, returning ``None`` for ``None`` or blank text."""
    if value is None:
        return None
    text = str(value).strip()
    return text if text else None


__all__ = [
    "normalize_optional_str",
    "utc_iso_now",
]
