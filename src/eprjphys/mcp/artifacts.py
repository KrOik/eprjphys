"""Thread-safe and async-safe bounded TTL + LRU artifact and board resource store.

Backs MCP `eprjphys://artifacts/...` and `eprjphys://boards/...` resources without
relying on module-level mutable singletons.
"""

import copy
import json
import secrets
import threading
import time
import urllib.parse
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

DEFAULT_MAX_ARTIFACTS: int = 256
DEFAULT_MAX_TOTAL_BYTES: int = 64 * 1024 * 1024
DEFAULT_TTL_SECONDS: float = 1800.0
DEFAULT_MAX_BOARDS: int = 64
MAX_POINTER_LENGTH: int = 1024
MAX_POINTER_DEPTH: int = 32

FORBIDDEN_POINTER_TOKENS: frozenset[str] = frozenset(
    {
        "__proto__",
        "prototype",
        "constructor",
    }
)


class ArtifactStoreError(KeyError):
    """Base structured error raised by `ArtifactResourceStore`."""

    def __init__(self, message: str, *, error_code: str) -> None:
        super().__init__(message)
        self.message = message
        self.error_code = error_code

    def __str__(self) -> str:
        return self.message


class ArtifactNotFoundError(ArtifactStoreError):
    """Raised when an `artifact_id` or `board_ref` is missing or expired."""

    def __init__(self, message: str, *, error_code: str = "ARTIFACT_NOT_FOUND") -> None:
        super().__init__(message, error_code=error_code)


class ArtifactSliceError(ArtifactStoreError):
    """Raised when a JSON Pointer expression is malformed or cannot be resolved."""

    def __init__(self, message: str, *, error_code: str = "INVALID_JSON_POINTER") -> None:
        super().__init__(message, error_code=error_code)


@dataclass(slots=True)
class ArtifactRecord:
    """Stored artifact entry with metadata and serialized byte size estimate."""

    artifact_id: str
    payload: Any
    size_bytes: int
    created_at: float
    expires_at: float
    tool_name: str = ""
    board_ref: str | None = None
    summary: dict[str, Any] = field(default_factory=dict)

    @property
    def resource_uri(self) -> str:
        return f"eprjphys://artifacts/{self.artifact_id}"

    def to_meta_dict(self) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "artifact_id": self.artifact_id,
            "resource_uri": self.resource_uri,
            "tool_name": self.tool_name,
            "size_bytes": self.size_bytes,
        }
        if self.board_ref:
            meta["board_ref"] = self.board_ref
        if self.summary:
            meta["summary"] = copy.deepcopy(self.summary)
        return meta


@dataclass(slots=True)
class BoardSnapshotRecord:
    """Cached board summary and per-net geometry slices for `eprjphys://boards/...`."""

    board_ref: str
    summary: dict[str, Any]
    nets: dict[str, dict[str, Any]]
    created_at: float
    expires_at: float


def parse_json_pointer(pointer: str) -> list[str]:
    """Parse an RFC 6901 JSON Pointer (or URI path tail) into unescaped path tokens.

    Accepts:
    - `""` or `"/"` -> `[]` (root value)
    - `"/hotspots/0/net"` -> `["hotspots", "0", "net"]`
    - `"hotspots/0/net"` (relative tail from URI template) -> `["hotspots", "0", "net"]`
    - URL-percent encoded pointers such as `"%2Fhotspots%2F0"`
    """
    if len(pointer) > MAX_POINTER_LENGTH:
        raise ArtifactSliceError(
            f"JSON pointer exceeds maximum length of {MAX_POINTER_LENGTH} characters.",
            error_code="INVALID_JSON_POINTER",
        )

    decoded = urllib.parse.unquote(pointer).strip()
    if decoded in ("", "/"):
        return []

    normalized = decoded if decoded.startswith("/") else f"/{decoded}"
    raw_tokens = normalized.split("/")[1:]
    if len(raw_tokens) > MAX_POINTER_DEPTH:
        raise ArtifactSliceError(
            f"JSON pointer exceeds maximum depth of {MAX_POINTER_DEPTH} segments.",
            error_code="INVALID_JSON_POINTER",
        )

    tokens: list[str] = []
    for raw in raw_tokens:
        if "~" in raw:
            # RFC 6901: only ~0 (~) and ~1 (/) are valid escape sequences.
            idx = 0
            while idx < len(raw):
                tilde = raw.find("~", idx)
                if tilde == -1:
                    break
                if tilde + 1 >= len(raw) or raw[tilde + 1] not in ("0", "1"):
                    raise ArtifactSliceError(
                        f"Malformed RFC 6901 escape in JSON pointer segment {raw!r}.",
                        error_code="INVALID_JSON_POINTER",
                    )
                idx = tilde + 2
            token = raw.replace("~1", "/").replace("~0", "~")
        else:
            token = raw

        if token in FORBIDDEN_POINTER_TOKENS or (token.startswith("__") and token.endswith("__")):
            raise ArtifactSliceError(
                f"Forbidden JSON pointer segment {token!r}.",
                error_code="FORBIDDEN_JSON_POINTER",
            )
        tokens.append(token)
    return tokens


def resolve_json_pointer(document: Any, pointer: str) -> Any:
    """Resolve an RFC 6901 JSON Pointer against a JSON-compatible object."""
    tokens = parse_json_pointer(pointer)
    current = document
    traversed: list[str] = []

    for token in tokens:
        traversed.append(token)
        path_so_far = "/" + "/".join(traversed)
        if isinstance(current, Mapping):
            if token not in current:
                raise ArtifactSliceError(
                    f"Key {token!r} not found at pointer {path_so_far!r}.",
                    error_code="SLICE_NOT_FOUND",
                )
            current = current[token]
        elif isinstance(current, Sequence) and not isinstance(current, (str, bytes, bytearray)):
            if not token.isdigit() or (len(token) > 1 and token.startswith("0")):
                raise ArtifactSliceError(
                    f"Expected non-negative integer array index at {path_so_far!r}, got {token!r}.",
                    error_code="INVALID_ARRAY_INDEX",
                )
            index = int(token)
            if index < 0 or index >= len(current):
                raise ArtifactSliceError(
                    f"Array index {index} out of range (len={len(current)}) at {path_so_far!r}.",
                    error_code="SLICE_NOT_FOUND",
                )
            current = current[index]
        else:
            raise ArtifactSliceError(
                f"Cannot traverse segment {token!r} into scalar value at {path_so_far!r}.",
                error_code="SLICE_NOT_FOUND",
            )

    return copy.deepcopy(current)


class ArtifactResourceStore:
    """Thread-safe and async-safe bounded TTL + LRU store for tool artifacts and board summaries."""

    def __init__(
        self,
        *,
        max_entries: int = DEFAULT_MAX_ARTIFACTS,
        max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        max_boards: int = DEFAULT_MAX_BOARDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1")
        if max_total_bytes < 1024:
            raise ValueError("max_total_bytes must be >= 1024")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be > 0")
        if max_boards < 1:
            raise ValueError("max_boards must be >= 1")

        self._max_entries = int(max_entries)
        self._max_total_bytes = int(max_total_bytes)
        self._ttl_seconds = float(ttl_seconds)
        self._max_boards = int(max_boards)
        self._clock = clock

        self._lock = threading.RLock()
        self._entries: OrderedDict[str, ArtifactRecord] = OrderedDict()
        self._boards: OrderedDict[str, BoardSnapshotRecord] = OrderedDict()
        self._total_bytes: int = 0
        self._hits: int = 0
        self._misses: int = 0
        self._evictions: int = 0

    def _evict_expired_locked(self, now: float) -> None:
        expired_ids = [aid for aid, rec in self._entries.items() if now >= rec.expires_at]
        for aid in expired_ids:
            rec = self._entries.pop(aid)
            self._total_bytes = max(0, self._total_bytes - rec.size_bytes)
            self._evictions += 1

        expired_boards = [bref for bref, rec in self._boards.items() if now >= rec.expires_at]
        for bref in expired_boards:
            self._boards.pop(bref, None)

    def _estimate_size_bytes(self, payload: Any, serialized_text: str | None) -> int:
        if serialized_text is not None:
            return len(serialized_text.encode("utf-8"))
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
        return len(encoded.encode("utf-8"))

    def put(
        self,
        payload: Any,
        *,
        tool_name: str = "",
        board_ref: str | None = None,
        summary: Mapping[str, Any] | None = None,
        serialized_text: str | None = None,
        artifact_id: str | None = None,
    ) -> ArtifactRecord:
        """Persist a deep-copied payload under an `artifact_id` with LRU + byte-budget eviction."""
        stored_payload = copy.deepcopy(payload)
        size_bytes = self._estimate_size_bytes(stored_payload, serialized_text)
        if size_bytes > self._max_total_bytes:
            raise ValueError(
                f"Artifact payload ({size_bytes} bytes) exceeds store capacity "
                f"({self._max_total_bytes} bytes)."
            )

        stored_summary = copy.deepcopy(dict(summary)) if summary is not None else {}

        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)

            aid = (artifact_id or "").strip() or f"a_{secrets.token_hex(8)}"
            if aid in self._entries:
                old = self._entries.pop(aid)
                self._total_bytes = max(0, self._total_bytes - old.size_bytes)

            while self._entries and (
                len(self._entries) >= self._max_entries
                or (self._total_bytes + size_bytes) > self._max_total_bytes
            ):
                _, evicted = self._entries.popitem(last=False)
                self._total_bytes = max(0, self._total_bytes - evicted.size_bytes)
                self._evictions += 1

            record = ArtifactRecord(
                artifact_id=aid,
                payload=stored_payload,
                size_bytes=size_bytes,
                created_at=now,
                expires_at=now + self._ttl_seconds,
                tool_name=tool_name,
                board_ref=board_ref,
                summary=stored_summary,
            )
            self._entries[aid] = record
            self._total_bytes += size_bytes
            return copy.deepcopy(record)

    def get(self, artifact_id: str) -> ArtifactRecord | None:
        """Look up an `ArtifactRecord` by ID, refreshing LRU recency if found and unexpired."""
        clean_id = (artifact_id or "").strip()
        if not clean_id:
            return None

        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            rec = self._entries.get(clean_id)
            if rec is None:
                self._misses += 1
                return None
            self._entries.move_to_end(clean_id)
            rec.expires_at = now + self._ttl_seconds
            self._hits += 1
            return copy.deepcopy(rec)

    def get_payload(self, artifact_id: str) -> Any:
        """Return a deep copy of the stored payload or raise `ArtifactNotFoundError`."""
        rec = self.get(artifact_id)
        if rec is None:
            raise ArtifactNotFoundError(
                f"Artifact {artifact_id!r} was not found or has expired. "
                "Re-run the tool to regenerate it.",
                error_code="ARTIFACT_NOT_FOUND",
            )
        return rec.payload

    def get_slice(self, artifact_id: str, pointer: str) -> Any:
        """Extract an RFC 6901 JSON Pointer slice from a stored artifact."""
        clean_id = (artifact_id or "").strip()
        if not clean_id:
            raise ArtifactNotFoundError(
                "Artifact ID must not be empty.",
                error_code="ARTIFACT_NOT_FOUND",
            )
        # Validate pointer syntax first so malformed pointers report INVALID_JSON_POINTER cleanly.
        parse_json_pointer(pointer)

        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            rec = self._entries.get(clean_id)
            if rec is None:
                self._misses += 1
                raise ArtifactNotFoundError(
                    f"Artifact {clean_id!r} was not found or has expired.",
                    error_code="ARTIFACT_NOT_FOUND",
                )
            self._entries.move_to_end(clean_id)
            rec.expires_at = now + self._ttl_seconds
            self._hits += 1
            return resolve_json_pointer(rec.payload, pointer)

    def put_board_snapshot(
        self,
        board_ref: str,
        summary: Mapping[str, Any],
        *,
        nets: Mapping[str, Mapping[str, Any]] | None = None,
        merge_nets: bool = True,
    ) -> BoardSnapshotRecord:
        """Store or update cached board summary and optional per-net geometry slices."""
        clean_ref = (board_ref or "").strip()
        if not clean_ref:
            raise ValueError("board_ref must not be empty")

        summary_copy = copy.deepcopy(dict(summary))
        nets_copy: dict[str, dict[str, Any]] = (
            {str(k): copy.deepcopy(dict(v)) for k, v in nets.items()} if nets is not None else {}
        )

        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            existing = self._boards.pop(clean_ref, None)
            if existing is not None and merge_nets:
                merged_nets = dict(existing.nets)
                merged_nets.update(nets_copy)
                nets_copy = merged_nets

            while len(self._boards) >= self._max_boards:
                self._boards.popitem(last=False)

            rec = BoardSnapshotRecord(
                board_ref=clean_ref,
                summary=summary_copy,
                nets=nets_copy,
                created_at=now,
                expires_at=now + self._ttl_seconds,
            )
            self._boards[clean_ref] = rec
            return copy.deepcopy(rec)

    def put_board_net(self, board_ref: str, net_name: str, net_payload: Mapping[str, Any]) -> None:
        """Attach or update a single net geometry slice on a cached board snapshot."""
        clean_ref = (board_ref or "").strip()
        clean_net = (net_name or "").strip()
        if not clean_ref or not clean_net:
            raise ValueError("board_ref and net_name must not be empty")

        payload_copy = copy.deepcopy(dict(net_payload))
        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            rec = self._boards.get(clean_ref)
            if rec is None:
                while len(self._boards) >= self._max_boards:
                    self._boards.popitem(last=False)
                rec = BoardSnapshotRecord(
                    board_ref=clean_ref,
                    summary={"board_ref": clean_ref},
                    nets={clean_net: payload_copy},
                    created_at=now,
                    expires_at=now + self._ttl_seconds,
                )
                self._boards[clean_ref] = rec
            else:
                rec.nets[clean_net] = payload_copy
                rec.expires_at = now + self._ttl_seconds
                self._boards.move_to_end(clean_ref)

    def get_board_summary(self, board_ref: str) -> dict[str, Any] | None:
        """Return cached board metadata summary for `eprjphys://boards/{board_ref}/summary`."""
        clean_ref = (board_ref or "").strip()
        if not clean_ref:
            return None
        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            rec = self._boards.get(clean_ref)
            if rec is None:
                return None
            self._boards.move_to_end(clean_ref)
            rec.expires_at = now + self._ttl_seconds
            out = copy.deepcopy(rec.summary)
            out.setdefault("board_ref", clean_ref)
            if rec.nets and "cached_nets" not in out:
                out["cached_nets"] = sorted(rec.nets.keys())
            return out

    def get_board_net(self, board_ref: str, net_name: str) -> dict[str, Any] | None:
        """Return cached net geometry slice for `eprjphys://boards/{board_ref}/nets/{net_name}`."""
        clean_ref = (board_ref or "").strip()
        clean_net = (net_name or "").strip()
        if not clean_ref or not clean_net:
            return None
        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            rec = self._boards.get(clean_ref)
            if rec is None:
                return None
            net_data = rec.nets.get(clean_net)
            if net_data is None:
                return None
            self._boards.move_to_end(clean_ref)
            rec.expires_at = now + self._ttl_seconds
            out = copy.deepcopy(net_data)
            out.setdefault("board_ref", clean_ref)
            out.setdefault("net_name", clean_net)
            return out

    def list_artifacts(self) -> list[dict[str, Any]]:
        """Return metadata summaries of unexpired artifacts (most recent first)."""
        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            return [rec.to_meta_dict() for rec in reversed(self._entries.values())]

    def list_board_refs(self) -> list[str]:
        """Return unexpired cached board references (most recent first)."""
        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            return list(reversed(self._boards.keys()))

    def stats(self) -> dict[str, Any]:
        """Return current capacity and hit/miss metrics."""
        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            return {
                "artifact_count": len(self._entries),
                "max_entries": self._max_entries,
                "total_bytes": self._total_bytes,
                "max_total_bytes": self._max_total_bytes,
                "ttl_seconds": self._ttl_seconds,
                "board_count": len(self._boards),
                "max_boards": self._max_boards,
                "hits": self._hits,
                "misses": self._misses,
                "evictions": self._evictions,
            }


__all__ = [
    "ArtifactNotFoundError",
    "ArtifactRecord",
    "ArtifactResourceStore",
    "ArtifactSliceError",
    "ArtifactStoreError",
    "BoardSnapshotRecord",
    "DEFAULT_MAX_ARTIFACTS",
    "DEFAULT_MAX_BOARDS",
    "DEFAULT_MAX_TOTAL_BYTES",
    "DEFAULT_TTL_SECONDS",
    "parse_json_pointer",
    "resolve_json_pointer",
]
