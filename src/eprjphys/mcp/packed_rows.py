"""Indexed JSON blocks for oversized evidence. No temporary project files."""

from __future__ import annotations

import json
import threading
import zlib
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

_ROWS = 256
_BYTES = 256 * 1024


@dataclass(slots=True)
class _DecodedBlock:
    """All tables of a nested report share one decoded block."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    cached_data: bytes | None = None
    cached_rows: list = field(default_factory=list)

    def read(self, data: bytes) -> list:
        with self.lock:
            if data is not self.cached_data:
                self.cached_rows = json.loads(zlib.decompress(data))
                self.cached_data = data
            return self.cached_rows


@dataclass(slots=True)
class _Blocks:
    data: list[bytes] = field(default_factory=list)
    ends: list[int] = field(default_factory=list)
    cache: _DecodedBlock = field(default_factory=_DecodedBlock)
    peak: int = 0

    def read(self, index: int) -> list:
        return self.cache.read(self.data[index])


@dataclass(frozen=True, slots=True)
class PackedRows(Sequence):
    """Immutable JSON list view, with lazy slicing and indexed random reads."""

    blocks: _Blocks
    span: range
    storage_size: int
    raw_size: int

    @classmethod
    def pack(cls, rows: list, *, limit: int, minimum: int = 0) -> PackedRows | None:
        blocks = _Blocks()
        used, peak, start, raw_size = 0, 0, 0, 0
        while start < len(rows):
            stop = min(start + _ROWS, len(rows))
            while True:
                raw = json.dumps(
                    rows[start:stop], ensure_ascii=False, separators=(",", ":")
                ).encode()
                if len(raw) <= _BYTES:
                    break
                if stop == start + 1:
                    return None
                stop = (start + stop) // 2
            if start == 0 and stop == len(rows) and len(raw) < minimum:
                return None
            block = zlib.compress(raw)
            raw_size += len(raw) - int(start > 0)
            peak = max(peak, len(raw))
            # Count compressed bytes, per-block index space and one hot block
            # against the same capacity as plain JSON. Bound the index even
            # when the input consists of highly repetitive small records.
            used += len(block) + 128
            if used + peak > limit:
                return None
            blocks.data.append(block)
            blocks.ends.append(stop)
            start = stop
        blocks.peak = peak
        return cls(blocks, range(len(rows)), used + peak, raw_size)

    def __len__(self):
        return len(self.span)

    def __getitem__(self, key):
        pos = self.span[key]
        if isinstance(pos, range):
            return PackedRows(self.blocks, pos, self.storage_size, self.raw_size)
        index = bisect_right(self.blocks.ends, pos)
        start = self.blocks.ends[index - 1] if index else 0
        return self.blocks.read(index)[pos - start]

    def __iter__(self) -> Iterator[Any]:
        start = stop = 0
        for pos in self.span:
            if not start <= pos < stop:
                index = bisect_right(self.blocks.ends, pos)
                start = self.blocks.ends[index - 1] if index else 0
                stop = self.blocks.ends[index]
                rows = self.blocks.read(index)
            yield rows[pos - start]


class _Branch(dict):
    """A mapping whose full value contains one or more indexed tables."""


class _BranchList(list):
    """A list with nested indexed tables in some of its rows."""


INDEXED = (PackedRows, _Branch, _BranchList)


def pack_nested(text: str, *, limit: int, table_keys: tuple[str, ...]):
    """Pack large arrays within a measurement while preserving safe key/index lookup.

    Keep small scalar fields and grouping nodes directly navigable. Mark only
    ancestors of packed tables, so a directory can be returned without opening
    even the first block of a different component.
    """
    cache = _DecodedBlock()
    raw_size = len(text.encode())
    size, peak = raw_size, 0

    def visit(value, name=None):
        nonlocal size, peak
        if isinstance(value, list):
            if name in table_keys and len(value) >= 8:
                rows = PackedRows.pack(value, limit=limit, minimum=4097)
                if rows is not None:
                    rows.blocks.cache = cache
                    peak = max(peak, rows.blocks.peak)
                    size += rows.storage_size - rows.blocks.peak + 256 - rows.raw_size
                    return rows
            children = enumerate(value)
        elif isinstance(value, dict):
            children = value.items()
        else:
            return value
        indexed = False
        for key, child in children:
            if isinstance(child, (dict, list)):
                value[key] = visit(child, key)
                indexed |= isinstance(value[key], INDEXED)
        if indexed:
            size += 64
            return _Branch(value) if isinstance(value, dict) else _BranchList(value)
        return value

    snapshot = visit(json.loads(text))
    if not isinstance(snapshot, INDEXED) or size + peak > limit:
        return None
    return snapshot, size + peak, raw_size
