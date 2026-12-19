"""Dual-format JSON-RPC 2.0 stdio framing (NDJSON and LSP/MCP Content-Length).

Supports both transport framings transparently over binary or text streams:
- Newline-delimited JSON (NDJSON): single compact UTF-8 JSON line terminated by ``\\n``.
- ``Content-Length`` header framing: ``Content-Length: <bytes>\\r\\n\\r\\n<utf-8 json>``.

When ``mode="auto"`` (default), each incoming frame's transport style is detected
automatically and responses mirror the same framing.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import IO, Any, Literal

FramingMode = Literal["auto", "ndjson", "content-length"]
ConcreteFraming = Literal["ndjson", "content-length"]


@dataclass(frozen=True, slots=True)
class FramedMessage:
    """One raw JSON-RPC message read from a stdio stream."""

    raw_text: str | None
    framing: ConcreteFraming
    error_message: str | None = None


def is_binary_stream(stream: IO[Any]) -> bool:
    """Return True if *stream* reads/writes ``bytes`` rather than ``str``."""
    mode = getattr(stream, "mode", None)
    if isinstance(mode, str) and "b" in mode:
        return True
    if hasattr(stream, "encoding") and getattr(stream, "encoding", None) is not None:
        return False
    # io.BytesIO has no .encoding attribute and no .mode; io.StringIO has .encoding=None
    # in Python 3, so check isinstance against io.TextIOBase.
    import io

    if isinstance(stream, io.TextIOBase):
        return False
    return isinstance(stream, (io.RawIOBase, io.BufferedIOBase))


def default_stdin_stream() -> IO[bytes] | IO[str]:
    """Return binary ``sys.stdin.buffer`` when available (UTF-8 safe on Windows)."""
    buf = getattr(sys.stdin, "buffer", None)
    return buf if buf is not None else sys.stdin


def default_stdout_stream() -> IO[bytes] | IO[str]:
    """Return binary ``sys.stdout.buffer`` when available (UTF-8 safe on Windows)."""
    buf = getattr(sys.stdout, "buffer", None)
    return buf if buf is not None else sys.stdout


def _decode_chunk(chunk: bytes | str) -> str:
    if isinstance(chunk, bytes):
        return chunk.decode("utf-8")
    return chunk


def _read_exact_bytes(stream: IO[Any], length: int, *, binary: bool) -> str | None:
    """Read exactly *length* UTF-8 bytes from a binary or text stream (None on early EOF)."""
    if length == 0:
        return ""
    if binary:
        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            part = stream.read(remaining)
            if not part:
                return None
            if isinstance(part, str):
                part = part.encode("utf-8")
            chunks.append(part)
            remaining -= len(part)
        return b"".join(chunks).decode("utf-8")

    # Text stream fallback (e.g. io.StringIO in unit tests): read characters until
    # accumulated UTF-8 byte length reaches *length*.
    chars: list[str] = []
    collected_bytes = 0
    while collected_bytes < length:
        remaining = length - collected_bytes
        # Read 1 char at a time only when close or multibyte; fast path reads up to remaining
        # if ASCII, but reading 1 char when remaining is small avoids over-reading the next frame.
        ch = stream.read(1)
        if not ch:
            return None
        chars.append(ch)
        collected_bytes += len(ch.encode("utf-8"))
        if collected_bytes > length:
            return None
    return "".join(chars)


def _looks_like_header_line(stripped: str) -> bool:
    if not stripped or stripped[0] in "{[":
        return False
    if ":" not in stripped:
        return False
    key = stripped.split(":", 1)[0].strip().lower()
    return key in {"content-length", "content-type"}


def read_stdio_frame(
    stream: IO[bytes] | IO[str],
    *,
    mode: FramingMode = "auto",
) -> FramedMessage | None:
    """Read the next NDJSON or Content-Length framed message from *stream*.

    Returns ``None`` on clean EOF. Returns a ``FramedMessage`` with
    ``error_message`` set if a Content-Length header or body is malformed.
    """
    binary = is_binary_stream(stream)

    while True:
        raw_line = stream.readline()
        if not raw_line:
            return None
        try:
            line = _decode_chunk(raw_line)
        except UnicodeDecodeError as exc:
            return FramedMessage(
                raw_text=None,
                framing="content-length" if mode == "content-length" else "ndjson",
                error_message=f"Invalid UTF-8 input frame: {exc}",
            )
        stripped = line.strip()
        if not stripped:
            continue

        use_headers = (mode == "content-length") or (
            mode == "auto" and _looks_like_header_line(stripped)
        )
        if not use_headers:
            return FramedMessage(raw_text=stripped, framing="ndjson")

        # Parse Content-Length / Content-Type header block until empty separator line.
        headers: dict[str, str] = {}
        first_header = stripped
        while True:
            if ":" not in first_header:
                return FramedMessage(
                    raw_text=None,
                    framing="content-length",
                    error_message=f"Malformed Content-Length header line: {first_header!r}",
                )
            hdr_key, hdr_val = first_header.split(":", 1)
            headers[hdr_key.strip().lower()] = hdr_val.strip()

            next_raw = stream.readline()
            if not next_raw:
                return FramedMessage(
                    raw_text=None,
                    framing="content-length",
                    error_message="Unexpected EOF while reading Content-Length headers.",
                )
            try:
                next_line = _decode_chunk(next_raw)
            except UnicodeDecodeError as exc:
                return FramedMessage(
                    raw_text=None,
                    framing="content-length",
                    error_message=f"Invalid UTF-8 in header block: {exc}",
                )
            first_header = next_line.strip()
            if not first_header:
                break

        raw_len = headers.get("content-length")
        if raw_len is None:
            return FramedMessage(
                raw_text=None,
                framing="content-length",
                error_message="Missing Content-Length header in framed MCP message.",
            )
        try:
            content_length = int(raw_len)
        except ValueError:
            return FramedMessage(
                raw_text=None,
                framing="content-length",
                error_message=f"Invalid Content-Length header value: {raw_len!r}",
            )
        if content_length < 0:
            return FramedMessage(
                raw_text=None,
                framing="content-length",
                error_message=f"Negative Content-Length header value: {content_length}",
            )

        try:
            body = _read_exact_bytes(stream, content_length, binary=binary)
        except UnicodeDecodeError as exc:
            return FramedMessage(
                raw_text=None,
                framing="content-length",
                error_message=f"Invalid UTF-8 in Content-Length body: {exc}",
            )
        if body is None:
            return FramedMessage(
                raw_text=None,
                framing="content-length",
                error_message=(
                    f"Unexpected EOF while reading Content-Length body ({content_length} bytes)."
                ),
            )
        return FramedMessage(raw_text=body, framing="content-length")


def encode_content_length_frame(payload: dict[str, Any]) -> bytes:
    """Encode a JSON-RPC payload as a Content-Length framed UTF-8 byte sequence."""
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    return header + body


def dispatch_stdio_frames(
    stream: IO[bytes] | IO[str],
    handler: Callable[[FramedMessage], None],
    *,
    framing: FramingMode,
    max_workers: int,
    thread_name_prefix: str,
) -> None:
    """Bound queued work and retire completed requests throughout a long stdio session."""
    workers = max(1, int(max_workers))
    pending: set[Future[None]] = set()
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=thread_name_prefix) as pool:
        while (frame := read_stdio_frame(stream, mode=framing)) is not None:
            pending.add(pool.submit(handler, frame))
            if len(pending) >= 4 * workers:
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                for task in done:
                    task.result()
        for task in pending:
            task.result()


def write_stdio_frame(
    stream: IO[bytes] | IO[str],
    payload: dict[str, Any],
    *,
    framing: ConcreteFraming = "ndjson",
) -> None:
    """Write a JSON-RPC payload to *stream* using NDJSON or Content-Length framing."""
    body_str = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    binary = is_binary_stream(stream)
    if framing == "content-length":
        body_bytes = body_str.encode("utf-8")
        frame_bytes = f"Content-Length: {len(body_bytes)}\r\n\r\n".encode("ascii") + body_bytes
        if binary:
            stream.write(frame_bytes)  # type: ignore[arg-type]
        else:
            stream.write(frame_bytes.decode("utf-8"))  # type: ignore[arg-type]
    else:
        line_str = body_str + "\n"
        if binary:
            stream.write(line_str.encode("utf-8"))  # type: ignore[arg-type]
        else:
            stream.write(line_str)  # type: ignore[arg-type]
    stream.flush()


__all__ = [
    "ConcreteFraming",
    "FramedMessage",
    "FramingMode",
    "default_stdin_stream",
    "default_stdout_stream",
    "dispatch_stdio_frames",
    "encode_content_length_frame",
    "is_binary_stream",
    "read_stdio_frame",
    "write_stdio_frame",
]
