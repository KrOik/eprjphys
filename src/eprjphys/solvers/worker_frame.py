"""Bounded worker transport. The payload remains strict JSON, never pickle.

A parent-issued command flag selects the private EPF1 frame; a request cannot
inject a shared-memory name via a JSON property. Only the producer unlinks.
"""

from __future__ import annotations

import contextlib
import json
import re
import struct
import sys
from multiprocessing.shared_memory import SharedMemory

_PREFIX = struct.Struct("!4sQ")
_FRAME_HDR = struct.Struct("!4sQB")
_FRAME_MAGIC = b"EPW1"
_THRESHOLD = 1024 * 1024
# Older POSIX subprocesses have independent resource trackers that could
# unlink another process's mapping. Retain the ordinary isolated pipe there.
_SUPPORTED = sys.platform == "win32" or sys.version_info >= (3, 13)


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode(
        "utf-8"
    )


class PreparedBoard:
    """Encode one private board snapshot once for several isolated actions."""

    __slots__ = ("_encoded",)

    def __init__(self, board):
        self._encoded = _encode(board)


def request_parts(request):
    """Avoid copying/serializing the large board again for every action."""
    payload = request["payload"]
    board = payload.get("board")
    if not isinstance(board, PreparedBoard):
        return (_encode(request),)
    other = {k: v for k, v in payload.items() if k != "board"}
    return (
        _encode({k: v for k, v in request.items() if k != "payload"})[:-1],
        b',"payload":{"board":',
        board._encoded,
        b"," if other else b"",
        _encode(other)[1:],
        b"}",
    )


@contextlib.contextmanager
def worker_input(parts, size, *, allow_shared):
    """Keep the segment alive until the child exits, even on a hard kill."""
    block = None
    if allow_shared and _SUPPORTED and size >= _THRESHOLD:
        with contextlib.suppress(OSError):
            block = SharedMemory(create=True, size=size)
    if block is None:
        yield b"".join(parts), []
        return
    try:
        pos = 0
        for part in parts:
            block.buf[pos : pos + len(part)] = part
            pos += len(part)
        yield _PREFIX.pack(b"EPF1", size) + block.name.encode("ascii"), ["--shared-input"]
    finally:
        try:
            block.unlink()
        finally:
            block.close()


def _read_exact(stream, nbytes: int) -> bytes:
    buf = bytearray()
    while len(buf) < nbytes:
        chunk = stream.read(nbytes - len(buf))
        if not chunk:
            return bytes(buf)
        buf.extend(chunk)
    return bytes(buf)


def write_persistent_frame(stream, payload: bytes, *, shared: bool = False) -> None:
    """Write one length-prefixed request or response frame over a persistent pipe."""
    header = _FRAME_HDR.pack(_FRAME_MAGIC, len(payload), 1 if shared else 0)
    stream.write(header)
    if payload:
        stream.write(payload)
    stream.flush()


@contextlib.contextmanager
def read_persistent_input(stream, limit: int):
    """Read one persistent request frame (inline JSON bytes or EPF1 shared-memory token).

    Yields `(raw_view_or_bytes | None, eof_bool)`. If `size > limit` on inline
    payload, drains the pipe cleanly and yields oversized metadata length via a
    `ValueError` or oversized sentinel bytes so the loop can reply with an error
    envelope without losing frame sync.
    """
    hdr = _read_exact(stream, _FRAME_HDR.size)
    if not hdr:
        yield None
        return
    if len(hdr) < _FRAME_HDR.size:
        raise EOFError("Truncated persistent worker frame header")
    magic, size, flags = _FRAME_HDR.unpack(hdr)
    if magic != _FRAME_MAGIC:
        raise ValueError("Invalid persistent worker frame magic")
    is_shared = bool(flags & 1)
    if is_shared:
        if size <= _PREFIX.size or size > 128:
            raise ValueError("Invalid persistent shared worker frame length")
        frame = _read_exact(stream, size)
        if len(frame) < size:
            raise EOFError("Truncated persistent shared worker frame")
        sm_magic, sm_size = _PREFIX.unpack_from(frame)
        name = frame[_PREFIX.size :].decode("ascii")
        if sm_magic != b"EPF1" or sm_size <= 0 or not re.fullmatch(r"[\w-]+", name):
            raise ValueError("Invalid worker frame")
        if sm_size > limit:
            yield _OversizedInput(sm_size)
            return
        options = {"track": False} if sys.version_info >= (3, 13) else {}
        block = SharedMemory(name=name, **options)
        try:
            if sm_size > block.size:
                raise ValueError("Truncated worker frame")
            with block.buf[:sm_size].toreadonly() as view:
                yield view
        finally:
            block.close()
        return

    if size > limit:
        # Drain oversized inline payload so the persistent stream stays synchronized,
        # then yield a zero-allocation marker carrying `len() == size`.
        remaining = size
        while remaining > 0:
            chunk = stream.read(min(65536, remaining))
            if not chunk:
                raise EOFError("Truncated oversized persistent worker frame")
            remaining -= len(chunk)
        yield _OversizedInput(size)
        return

    payload = _read_exact(stream, size)
    if len(payload) < size:
        raise EOFError("Truncated persistent worker frame payload")
    yield payload


class _OversizedInput:
    """Zero-allocation sentinel representing a drained oversized request of `size` bytes."""

    __slots__ = ("_size",)

    def __init__(self, size: int) -> None:
        self._size = int(size)

    def __len__(self) -> int:
        return self._size


def read_persistent_response(stream, max_bytes: int) -> bytes:
    """Read one persistent response frame from worker stdout pipe."""
    hdr = _read_exact(stream, _FRAME_HDR.size)
    if len(hdr) < _FRAME_HDR.size:
        raise EOFError("Solver worker closed persistent response pipe")
    magic, size, _flags = _FRAME_HDR.unpack(hdr)
    if magic != _FRAME_MAGIC:
        raise ValueError("Solver worker returned invalid persistent frame magic")
    if size > max_bytes + 65536:
        raise OverflowError(f"Solver worker persistent frame size {size} exceeds cap {max_bytes}")
    payload = _read_exact(stream, size)
    if len(payload) < size:
        raise EOFError("Truncated persistent response from solver worker")
    return payload


@contextlib.contextmanager
def read_worker_input(stream, limit, *, shared):
    if not shared:
        yield stream.read(limit + 1)
        return
    frame = stream.read(129)
    if len(frame) <= _PREFIX.size or len(frame) > 128:
        raise ValueError("Invalid worker frame length")
    magic, size = _PREFIX.unpack_from(frame)
    name = frame[_PREFIX.size :].decode("ascii")
    if magic != b"EPF1" or not 0 < size <= limit or not re.fullmatch(r"[\w-]+", name):
        raise ValueError("Invalid worker frame")
    options = {"track": False} if sys.version_info >= (3, 13) else {}
    block = SharedMemory(name=name, **options)
    try:
        if size > block.size:
            raise ValueError("Truncated worker frame")
        with block.buf[:size].toreadonly() as view:
            yield view
    finally:
        block.close()
