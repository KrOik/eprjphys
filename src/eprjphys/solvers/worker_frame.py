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
