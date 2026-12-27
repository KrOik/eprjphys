"""Immutable process-local JSON snapshots used by the measurement and scene caches."""

from __future__ import annotations

import json
import zlib
from dataclasses import dataclass


def encode_json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


@dataclass(frozen=True, slots=True)
class JsonSnapshot:
    """Store one byte string. Decode on access to isolate mutable consumer results."""

    data: bytes
    codec: str = "plain"

    def __post_init__(self) -> None:
        if not isinstance(self.data, bytes):
            object.__setattr__(self, "data", bytes(memoryview(self.data)))

    def __len__(self) -> int:
        return len(self.data)

    @classmethod
    def fit(cls, raw: bytes, limit: int) -> JsonSnapshot | None:
        if len(raw) <= limit:
            return cls(raw)
        # Do not spend time compressing tiny results or retain very large
        # inputs that would make a cache hit expensive to reconstruct.
        if not 64 * 1024 <= len(raw) <= 32 * limit:
            return None
        packed = zlib.compress(raw, 3)
        if len(packed) <= limit:
            return cls(packed, "zlib")
        if len(packed) > 3 * limit:
            return None
        # Dense multicomponent trials cost seconds to compute. Only attempt
        # stronger compression if the fast codec narrowly exceeded the budget.
        try:
            import lzma
        except ImportError:
            return None
        packed = lzma.compress(raw, preset=3)
        return cls(packed, "xz") if len(packed) <= limit else None

    def read(self):
        if self.codec == "zlib":
            return json.loads(zlib.decompress(self.data))
        if self.codec == "xz":
            import lzma

            return json.loads(lzma.decompress(self.data))
        return json.loads(self.data)
