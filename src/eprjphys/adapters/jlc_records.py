"""Shared reader for JLC EDA Pro `{header}||{payload}|` record lines.

Every JLC adapter (PCB, schematic, document directory, VCS metadata) reads the same line
syntax. Damaged syntax raises `BoardFormatError` naming the member, line and record, so a
caller never has to interpret a bare JSON error.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from eprjphys.adapters.format_errors import BoardFormatError, describe_error

_ID_CHARS = rb'[^"\\\x00-\x1f\x80-\xff]*'
# Header layout written by every released editor. The pattern accepts only complete, valid
# JSON objects, so a match gives the record type and id without decoding the header.
_PLAIN_HEADER_RE = re.compile(
    rb'\s*\{"type":"([A-Za-z0-9_]+)"'
    rb'(?:,"ticket":(?:0|[1-9][0-9]*))?'
    rb'(?:,"id":"(' + _ID_CHARS + rb'(?:\\["\\/bfnrt]' + _ID_CHARS + rb')*)")?'
    rb'(?:,"firstTicket":(?:0|[1-9][0-9]*))?\}\|\|'
)
_DOCHEAD = b'"DOCHEAD"'
_DECODER = json.JSONDecoder()


def _plain_fields(match: re.Match[bytes]) -> tuple[str, str]:
    raw_id = match.group(2)
    if raw_id is None:
        record_id = ""
    elif b"\\" not in raw_id:
        record_id = raw_id.decode("ascii")
    elif raw_id.count(b"\\") == raw_id.count(b'\\"'):
        record_id = raw_id.replace(b'\\"', b'"').decode("ascii")
    else:
        record_id = json.loads(b'"' + raw_id + b'"')
    return match.group(1).decode("ascii"), record_id


def record_place(member: str, line_no: int = 0, rec_type: Any = None, rec_id: Any = None) -> str:
    """Human-readable position of a record, e.g. ``board.epru line 12 (VIA 'e41')``."""
    place = " ".join(part for part in (member, f"line {line_no}" if line_no else "") if part)
    if not rec_type:
        return place
    record = f"{rec_type} {str(rec_id)!r}" if rec_id else str(rec_type)
    return f"{place} ({record})" if place else record


class RecordReader:
    """Iterate `(line_no, type, id, payload)` over a record stream without decoding payloads.

    Set `skip_document` to pass over the lines of a sub-document the caller does not use;
    the next DOCHEAD is always delivered. A strict reader rejects lines that are not records,
    a lenient one ignores them.
    """

    __slots__ = ("_stream", "_strict", "member", "skip_document")

    def __init__(self, stream: Iterable[bytes], *, member: str = "", strict: bool = False) -> None:
        self._stream = stream
        self._strict = strict
        self.member = member
        self.skip_document = False

    def __iter__(self) -> Iterator[tuple[int, Any, Any, bytes]]:
        plain_header = _PLAIN_HEADER_RE.match
        for line_no, raw in enumerate(self._stream, 1):
            if line_no == 1 and raw.startswith(b"\xef\xbb\xbf"):
                raw = raw[3:]
            if self.skip_document and _DOCHEAD not in raw:
                if b"||" not in raw:
                    self._reject_foreign_line(raw, line_no)
                continue
            match = plain_header(raw)
            if match is not None:
                rec_type, rec_id = _plain_fields(match)
                payload = raw[match.end() :]
            else:
                record = self._decode_line(raw, line_no)
                if record is None:
                    continue
                rec_type, rec_id, payload = record
            if self.skip_document and rec_type != "DOCHEAD":
                continue
            yield line_no, rec_type, rec_id, payload

    def _reject_foreign_line(self, raw: bytes, line_no: int) -> None:
        if self._strict and raw.decode("utf-8-sig", errors="replace").strip():
            raise BoardFormatError(
                f"Invalid JLC record syntax on {record_place(self.member, line_no)}: "
                "missing '||' delimiter. The file may be truncated or not a JLC EDA export."
            )

    def _decode_line(self, raw: bytes, line_no: int) -> tuple[Any, Any, bytes] | None:
        """Read a header that is not in the usual layout, such as one with newer fields."""
        header, delimiter, payload = raw.partition(b"||")
        if not delimiter:
            self._reject_foreign_line(raw, line_no)
            return None
        if self.skip_document and _DOCHEAD not in header:
            return None
        try:
            head = json.loads(header.decode("utf-8-sig", errors="replace").strip())
            if not isinstance(head, dict):
                raise BoardFormatError("expected a JSON object.")
            if not isinstance(head.get("type"), str) or not head["type"]:
                raise BoardFormatError("expected a nonempty string record type.")
        except (ValueError, RecursionError) as exc:
            if not self._strict:
                return None
            raise BoardFormatError(
                f"Invalid JLC record header on {record_place(self.member, line_no)}: "
                f"{describe_error(exc)}"
            ) from exc
        return head.get("type"), head.get("id", ""), payload


def is_tombstone(payload: bytes) -> bool:
    """True for the empty payload that deletes an earlier record."""
    return payload.strip() in (b"", b"|")


def decode_payload(payload: bytes, *, place: str = "") -> tuple[bool, Any]:
    """Decode the JSON payload before the trailing `|`. Returns `(is_tombstone, value)`."""
    text = payload.decode("utf-8", errors="replace").strip()
    if not text.strip("|"):
        return True, None
    try:
        # Newer exports may append fields after the payload; only the first value is ours.
        return False, _DECODER.raw_decode(text)[0]
    except (ValueError, RecursionError) as exc:
        raise BoardFormatError(
            f"Invalid JLC record payload{f' on {place}' if place else ''}: "
            f"{describe_error(exc)}. The file may be truncated; export the project again."
        ) from exc


@dataclass(frozen=True, slots=True)
class RecordParseError:
    """Structured parse error for a malformed non-empty JLC record line."""

    code: str
    reason: str
    rec_type: str = ""
    rec_id: str = ""


def parse_record_checked(
    raw_line: bytes, wanted: Collection[str] | None = None
) -> tuple[tuple[str, str, dict[str, Any] | None] | None, RecordParseError | None]:
    """Parse one line as `((TYPE, id, body), None)`, `(None, None)` when skipped, or `(None, err)`.

    Blank lines and well-formed records whose type is not in `wanted` return `(None, None)`.
    Malformed non-empty lines return `(None, RecordParseError(...))`.
    Also accepts trailing extension fields after the JSON payload and the older `[header, body]`
    array form used by schematic documents.
    """
    if raw_line.startswith(b"\xef\xbb\xbf"):
        raw_line = raw_line[3:]
    match = _PLAIN_HEADER_RE.match(raw_line)
    if match is not None:
        rec_type, rec_id = _plain_fields(match)
        rec_type = rec_type.upper()
        if wanted is not None and rec_type not in wanted:
            return None, None
        body_text = raw_line[match.end() :]
    else:
        line = raw_line.strip()
        if not line:
            return None, None
        header, delimiter, body_text = line.partition(b"||")
        if not delimiter and not line.startswith(b"["):
            return None, RecordParseError("missing_delimiter", "missing '||' delimiter")
        try:
            head = json.loads(header.decode("utf-8-sig", errors="replace"))
        except (ValueError, RecursionError) as exc:
            return None, RecordParseError(
                "invalid_header", f"invalid record header: {describe_error(exc)}"
            )
        if not delimiter:
            if not isinstance(head, list) or len(head) < 2:
                return None, RecordParseError(
                    "invalid_header", "invalid record header: expected [header, body] array"
                )
            head, body = head[0], head[1]
        if not isinstance(head, dict):
            return None, RecordParseError(
                "invalid_header", "invalid record header: expected a JSON object"
            )
        raw_type = head.get("type")
        if not isinstance(raw_type, str) or not raw_type.strip():
            return None, RecordParseError(
                "invalid_header", "invalid record header: expected a nonempty string record type"
            )
        rec_type = raw_type.upper()
        rec_id = str(head.get("id") or "")
        if wanted is not None and rec_type not in wanted:
            return None, None
        if not delimiter:
            if body is None or isinstance(body, dict):
                return (rec_type, rec_id, body), None
            return None, RecordParseError(
                "non_object_payload",
                "invalid record payload: expected a JSON object",
                rec_type=rec_type,
                rec_id=rec_id,
            )

    text = body_text.decode("utf-8", errors="replace").strip()
    if not text.strip("|"):
        return (rec_type, rec_id, None), None
    try:
        # Newer exports may append fields after the payload; only the first value is ours.
        body = _DECODER.raw_decode(text)[0]
    except (ValueError, RecursionError) as exc:
        return None, RecordParseError(
            "invalid_payload",
            f"invalid record payload: {describe_error(exc)}",
            rec_type=rec_type,
            rec_id=rec_id,
        )
    if isinstance(body, dict):
        return (rec_type, rec_id, body), None
    return None, RecordParseError(
        "non_object_payload",
        "invalid record payload: expected a JSON object",
        rec_type=rec_type,
        rec_id=rec_id,
    )


def parse_record(
    raw_line: bytes, wanted: Collection[str] | None = None
) -> tuple[str, str, dict[str, Any] | None] | None:
    """Leniently parse one line as `(TYPE, id, body)`; `body` is None for a tombstone.

    Returns None for unusable lines and, without decoding them, for types not in `wanted`.
    Also accepts the older `[header, body]` array form used by schematic documents.
    """
    record, _ = parse_record_checked(raw_line, wanted)
    return record


__all__ = [
    "RecordParseError",
    "RecordReader",
    "decode_payload",
    "is_tombstone",
    "parse_record",
    "parse_record_checked",
    "record_place",
]
