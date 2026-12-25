"""Readable errors for incomplete, damaged or newer board formats."""

from __future__ import annotations

import json
import re
import zipfile

_MAX_REASON_CHARS = 240


class BoardFormatError(ValueError):
    """A board could not be read; the message names the file, record and field."""


class DamagedArchiveError(BoardFormatError, zipfile.BadZipFile):
    """The archive container itself is unreadable; still caught as `BadZipFile`."""


def describe_error(exc: BaseException, *, max_chars: int = _MAX_REASON_CHARS) -> str:
    """One-line reason that stays meaningful outside a traceback."""
    if isinstance(exc, KeyError):
        field = str(exc.args[0]) if exc.args else "?"
        # Lookup helpers raise KeyError with a full sentence; keep that sentence.
        text = field if " " in field else f"missing field {field!r}"
    elif isinstance(exc, json.JSONDecodeError):
        text = f"invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}"
    elif isinstance(exc, UnicodeDecodeError):
        text = f"text is not valid {exc.encoding} at byte {exc.start}"
    elif isinstance(exc, zipfile.BadZipFile) and not isinstance(exc, BoardFormatError):
        text = f"damaged or incomplete ZIP archive ({exc})"
    elif isinstance(exc, RecursionError):
        text = "nesting is too deep"
    else:
        text = str(exc) or type(exc).__name__
        if isinstance(exc, (TypeError, AttributeError, IndexError)):
            text = f"unexpected data shape ({text})"
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 1] + "…"
    return text


__all__ = ["BoardFormatError", "DamagedArchiveError", "describe_error"]
