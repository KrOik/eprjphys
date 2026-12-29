"""Thread-safe and async-safe bounded TTL + LRU artifact and board resource store.

Backs MCP `eprjphys://artifacts/...` and `eprjphys://boards/...` resources without
relying on module-level mutable singletons.
"""

import contextlib
import copy
import json
import re
import secrets
import threading
import time
import urllib.parse
from collections import Counter, OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.orchestration.session_scope import current_session_id

_OwnerKey = tuple[str, str]


def _current_owner() -> _OwnerKey:
    return (vault_key_fingerprint(), current_session_id())

DEFAULT_MAX_ARTIFACTS: int = 256
DEFAULT_MAX_TOTAL_BYTES: int = 64 * 1024 * 1024
DEFAULT_TTL_SECONDS: float = 1800.0
DEFAULT_MAX_BOARDS: int = 64
MAX_SUMMARY_CACHED_NETS: int = 128
MAX_POINTER_LENGTH: int = 1024
MAX_POINTER_DEPTH: int = 32
ARTIFACT_ID_PATTERN = r"^a_[A-Za-z0-9_-]{1,62}$"
DEFAULT_CHUNK_CHARS = 4096
MAX_CHUNK_CHARS = 8192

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

    serialized_text: str = field(default="", repr=False)
    last_used_seq: int = field(default=0, repr=False)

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
    summary_bytes: int = 0
    net_bytes: dict[str, int] = field(default_factory=dict)
    size_bytes: int = 0
    last_used_seq: int = field(default=0, repr=False)
    net_loader: Callable[[str], Mapping[str, Any] | None] | None = field(
        default=None, repr=False
    )


def _serialized_size_bytes(payload: Any) -> int:
    """Return compact UTF-8 JSON byte size for budget accounting."""
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    return len(text.encode("utf-8"))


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
    return copy.deepcopy(_pointer_value(document, pointer))


def _pointer_value(document: Any, pointer: str) -> Any:
    """Borrow a subtree for immediate serialization. Never expose the mutable reference."""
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

    return current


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
        self._entries: OrderedDict[tuple[_OwnerKey, str], ArtifactRecord] = OrderedDict()
        self._boards: OrderedDict[tuple[_OwnerKey, str], BoardSnapshotRecord] = OrderedDict()
        self._total_bytes: int = 0
        self._access_seq: int = 0
        # Keep a single memory/entry budget even when clients rotate vaults or open sessions.
        self._metrics: OrderedDict[_OwnerKey, Counter[str]] = OrderedDict()

    def _next_seq_locked(self) -> int:
        self._access_seq += 1
        return self._access_seq

    def _metrics_locked(self, owner: _OwnerKey) -> Counter[str]:
        counters = self._metrics.setdefault(owner, Counter())
        self._metrics.move_to_end(owner)
        if len(self._metrics) > self._max_entries:
            self._metrics.popitem(last=False)
        return counters

    def _evict_expired_locked(self, now: float) -> None:
        expired_ids = [aid for aid, rec in self._entries.items() if now >= rec.expires_at]
        for aid in expired_ids:
            rec = self._entries.pop(aid)
            self._total_bytes = max(0, self._total_bytes - rec.size_bytes)
            self._metrics_locked(aid[0])["evictions"] += 1

        expired_boards = [bref for bref, rec in self._boards.items() if now >= rec.expires_at]
        for bref in expired_boards:
            rec = self._boards.pop(bref, None)
            if rec is not None:
                self._total_bytes = max(0, self._total_bytes - rec.size_bytes)
                self._metrics_locked(bref[0])["evictions"] += 1

    def _evict_oldest_board_locked(
        self, *, protect_board_key: tuple[str, str] | None = None
    ) -> bool:
        for key in self._boards:
            if key == protect_board_key:
                continue
            evicted = self._boards.pop(key)
            self._total_bytes = max(0, self._total_bytes - evicted.size_bytes)
            self._metrics_locked(key[0])["evictions"] += 1
            return True
        return False

    def _evict_for_budget_locked(
        self,
        incoming_bytes: int,
        *,
        protect_board_key: tuple[str, str] | None = None,
    ) -> None:
        """Evict least-recently-used artifacts and board snapshots until budget fits."""
        while (self._total_bytes + incoming_bytes) > self._max_total_bytes:
            oldest_entry_key: tuple[str, str] | None = next(iter(self._entries), None)
            oldest_board_key: tuple[str, str] | None = None
            for bkey in self._boards:
                if bkey != protect_board_key:
                    oldest_board_key = bkey
                    break

            if oldest_entry_key is None and oldest_board_key is None:
                break

            evict_entry = oldest_board_key is None or (
                oldest_entry_key is not None
                and self._entries[oldest_entry_key].last_used_seq
                <= self._boards[oldest_board_key].last_used_seq
            )
            if evict_entry and oldest_entry_key is not None:
                evicted_art = self._entries.pop(oldest_entry_key)
                self._total_bytes = max(0, self._total_bytes - evicted_art.size_bytes)
                self._metrics_locked(oldest_entry_key[0])["evictions"] += 1
            elif oldest_board_key is not None:
                evicted_board = self._boards.pop(oldest_board_key)
                self._total_bytes = max(0, self._total_bytes - evicted_board.size_bytes)
                self._metrics_locked(oldest_board_key[0])["evictions"] += 1
            else:
                break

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
        if serialized_text is None:
            serialized_text = json.dumps(
                stored_payload, ensure_ascii=False, separators=(",", ":"), default=str
            )
        size_bytes = len(serialized_text.encode("utf-8"))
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
            key = (_current_owner(), aid)
            if key in self._entries:
                old = self._entries.pop(key)
                self._total_bytes = max(0, self._total_bytes - old.size_bytes)

            while len(self._entries) >= self._max_entries:
                (owner, _), evicted = self._entries.popitem(last=False)
                self._total_bytes = max(0, self._total_bytes - evicted.size_bytes)
                self._metrics_locked(owner)["evictions"] += 1

            self._evict_for_budget_locked(size_bytes)

            record = ArtifactRecord(
                artifact_id=aid,
                payload=stored_payload,
                serialized_text=serialized_text,
                size_bytes=size_bytes,
                created_at=now,
                expires_at=now + self._ttl_seconds,
                tool_name=tool_name,
                board_ref=board_ref,
                summary=stored_summary,
                last_used_seq=self._next_seq_locked(),
            )
            self._entries[key] = record
            self._total_bytes += size_bytes
            return copy.deepcopy(record)

    def _lookup(self, artifact_id: str) -> ArtifactRecord | None:
        """Look up an `ArtifactRecord` by ID, refreshing LRU recency if found and unexpired."""
        clean_id = (artifact_id or "").strip()
        if not clean_id:
            return None

        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            key = (_current_owner(), clean_id)
            rec = self._entries.get(key)
            if rec is None:
                self._metrics_locked(key[0])["misses"] += 1
                return None
            self._entries.move_to_end(key)
            rec.expires_at = now + self._ttl_seconds
            rec.last_used_seq = self._next_seq_locked()
            self._metrics_locked(key[0])["hits"] += 1
            return rec

    def get(self, artifact_id: str) -> ArtifactRecord | None:
        return copy.deepcopy(self._lookup(artifact_id))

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
        parse_json_pointer(pointer)
        rec = self._lookup(artifact_id)
        if rec is None:
            raise ArtifactNotFoundError(f"Artifact {artifact_id!r} was not found or has expired.")
        return resolve_json_pointer(rec.payload, pointer)

    def get_chunk(
        self, artifact_id: str, offset: int, limit: int, *, budget: int, pointer: str = ""
    ) -> dict[str, Any]:
        """Page immutable JSON by Unicode code point without copying the stored tree."""
        if (
            not re.fullmatch(ARTIFACT_ID_PATTERN, artifact_id)
            or type(offset) is not int
            or offset < 0
            or type(limit) is not int
            or not 1 <= limit <= MAX_CHUNK_CHARS
        ):
            raise ArtifactStoreError(
                f"Expected an a_* ID, offset >= 0 and limit 1..{MAX_CHUNK_CHARS}.",
                error_code="INVALID_ARTIFACT_CHUNK",
            )
        rec = self._lookup(artifact_id)
        if rec is None:
            raise ArtifactNotFoundError(
                "Artifact not found or expired. Obtain a fresh artifact_id from the source tool."
            )
        # A tools-only client can retrieve just one finding, pin or metric. Offsets
        # are relative to that subtree. Do not create a second artifact for it.
        selected = bool(pointer and pointer != "/")
        text = (
            json.dumps(
                _pointer_value(rec.payload, pointer),
                ensure_ascii=False,
                separators=(",", ":"),
                default=str,
            )
            if selected
            else rec.serialized_text
        )
        total = len(text)
        if offset > total:
            raise ArtifactStoreError(
                f"Offset exceeds full_char_count ({total}).", error_code="INVALID_ARTIFACT_CHUNK"
            )
        end = min(offset + limit, total)
        # Even a slice smaller than the inline limit may grow when JSON escapes its text.
        while True:
            page = {
                "ok": True,
                "artifact_id": artifact_id,
                "offset": offset,
                "limit": limit,
                "full_char_count": total,
                "text": text[offset:end],
                "next_offset": end if end < total else None,
                # The ordinary resource URI indexes the whole artifact, never a subtree.
                "next_uri": (
                    f"{rec.resource_uri}/chunk/{end}/{limit}"
                    if end < total and not selected
                    else None
                ),
            }
            if len(json.dumps(page, ensure_ascii=False, separators=(",", ":"))) <= budget:
                return page
            if end - offset <= 1:
                raise ArtifactStoreError(
                    "Inline budget too small for one character.",
                    error_code="INVALID_ARTIFACT_CHUNK",
                )
            end = (offset + end) // 2

    def put_board_snapshot(
        self,
        board_ref: str,
        summary: Mapping[str, Any],
        *,
        nets: Mapping[str, Mapping[str, Any]] | None = None,
        merge_nets: bool = True,
        net_loader: Callable[[str], Mapping[str, Any] | None] | None = None,
        overwrite_summary: bool = True,
    ) -> None:
        """Store or update cached board summary and optional per-net geometry slices."""
        clean_ref = (board_ref or "").strip()
        if not clean_ref:
            raise ValueError("board_ref must not be empty")

        summary_copy = copy.deepcopy(dict(summary))
        summary_bytes = _serialized_size_bytes(summary_copy)
        new_nets_copy: dict[str, dict[str, Any]] = (
            {str(k): copy.deepcopy(dict(v)) for k, v in nets.items()} if nets is not None else {}
        )
        new_net_bytes: dict[str, int] = {
            k: _serialized_size_bytes(v) for k, v in new_nets_copy.items()
        }

        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            key = (_current_owner(), clean_ref)
            existing = self._boards.get(key)

            if existing is not None:
                existing_is_placeholder = not existing.summary or set(existing.summary.keys()) <= {
                    "board_ref"
                }
                if not summary_copy or (not overwrite_summary and not existing_is_placeholder):
                    summary_copy = copy.deepcopy(existing.summary)
                    summary_bytes = existing.summary_bytes
            if existing is not None and merge_nets:
                merged_nets = dict(existing.nets)
                merged_nets.update(new_nets_copy)
                merged_net_bytes = dict(existing.net_bytes)
                merged_net_bytes.update(new_net_bytes)
                effective_loader = net_loader if net_loader is not None else existing.net_loader
            else:
                merged_nets = new_nets_copy
                merged_net_bytes = new_net_bytes
                effective_loader = net_loader

            size_bytes = summary_bytes + sum(merged_net_bytes.values())
            if size_bytes > self._max_total_bytes:
                raise ValueError(
                    f"Board snapshot ({size_bytes} bytes) exceeds store capacity "
                    f"({self._max_total_bytes} bytes)."
                )

            if existing is not None:
                self._boards.pop(key)
                self._total_bytes = max(0, self._total_bytes - existing.size_bytes)

            while len(self._boards) >= self._max_boards:
                self._evict_oldest_board_locked()

            self._evict_for_budget_locked(size_bytes)

            rec = BoardSnapshotRecord(
                board_ref=clean_ref,
                summary=summary_copy,
                nets=merged_nets,
                created_at=now,
                expires_at=now + self._ttl_seconds,
                summary_bytes=summary_bytes,
                net_bytes=merged_net_bytes,
                size_bytes=size_bytes,
                last_used_seq=self._next_seq_locked(),
                net_loader=effective_loader,
            )
            self._boards[key] = rec
            self._total_bytes += size_bytes

    def _attach_net_locked(
        self,
        key: tuple[str, str],
        rec: BoardSnapshotRecord,
        clean_net: str,
        payload_copy: dict[str, Any],
        new_net_bytes: int,
        now: float,
    ) -> None:
        if rec.summary_bytes + new_net_bytes > self._max_total_bytes:
            raise ValueError(
                f"Board net slice ({new_net_bytes} bytes) with summary ({rec.summary_bytes} bytes) "
                f"exceeds store capacity ({self._max_total_bytes} bytes)."
            )
        old_net_bytes = rec.net_bytes.get(clean_net, 0)
        delta_bytes = new_net_bytes - old_net_bytes
        if delta_bytes > 0:
            self._evict_for_budget_locked(delta_bytes, protect_board_key=key)
            while (self._total_bytes + delta_bytes) > self._max_total_bytes:
                evict_net_key = next((k for k in rec.nets if k != clean_net), None)
                if evict_net_key is None:
                    break
                rec.nets.pop(evict_net_key, None)
                evicted_bytes = rec.net_bytes.pop(evict_net_key, 0)
                rec.size_bytes = max(rec.summary_bytes, rec.size_bytes - evicted_bytes)
                self._total_bytes = max(0, self._total_bytes - evicted_bytes)

        rec.nets.pop(clean_net, None)
        rec.nets[clean_net] = payload_copy
        rec.net_bytes[clean_net] = new_net_bytes
        rec.size_bytes = max(0, rec.size_bytes + delta_bytes)
        self._total_bytes = max(0, self._total_bytes + delta_bytes)
        rec.expires_at = now + self._ttl_seconds
        rec.last_used_seq = self._next_seq_locked()
        self._boards.move_to_end(key)

    def put_board_net(self, board_ref: str, net_name: str, net_payload: Mapping[str, Any]) -> None:
        """Attach or update a single net geometry slice on a cached board snapshot."""
        clean_ref = (board_ref or "").strip()
        clean_net = (net_name or "").strip()
        if not clean_ref or not clean_net:
            raise ValueError("board_ref and net_name must not be empty")

        payload_copy = copy.deepcopy(dict(net_payload))
        new_net_bytes = _serialized_size_bytes(payload_copy)

        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            key = (_current_owner(), clean_ref)
            rec = self._boards.get(key)
            if rec is None:
                summary_copy = {"board_ref": clean_ref}
                summary_bytes = _serialized_size_bytes(summary_copy)
                total_rec_bytes = summary_bytes + new_net_bytes
                if total_rec_bytes > self._max_total_bytes:
                    raise ValueError(
                        f"Board net slice ({total_rec_bytes} bytes) exceeds store capacity "
                        f"({self._max_total_bytes} bytes)."
                    )
                while len(self._boards) >= self._max_boards:
                    self._evict_oldest_board_locked()
                self._evict_for_budget_locked(total_rec_bytes)
                rec = BoardSnapshotRecord(
                    board_ref=clean_ref,
                    summary=summary_copy,
                    nets={clean_net: payload_copy},
                    created_at=now,
                    expires_at=now + self._ttl_seconds,
                    summary_bytes=summary_bytes,
                    net_bytes={clean_net: new_net_bytes},
                    size_bytes=total_rec_bytes,
                    last_used_seq=self._next_seq_locked(),
                )
                self._boards[key] = rec
                self._total_bytes += total_rec_bytes
            else:
                self._attach_net_locked(key, rec, clean_net, payload_copy, new_net_bytes, now)

    def has_board_net_loader(self, board_ref: str) -> bool:
        """Return True if an unexpired board snapshot has an on-demand net loader."""
        clean_ref = (board_ref or "").strip()
        if not clean_ref:
            return False
        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            key = (_current_owner(), clean_ref)
            rec = self._boards.get(key)
            return rec is not None and rec.net_loader is not None

    def get_board_summary(self, board_ref: str) -> dict[str, Any] | None:
        """Return cached board metadata summary for `eprjphys://boards/{board_ref}/summary`."""
        clean_ref = (board_ref or "").strip()
        if not clean_ref:
            return None
        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            key = (_current_owner(), clean_ref)
            rec = self._boards.get(key)
            if rec is None:
                return None
            self._boards.move_to_end(key)
            rec.expires_at = now + self._ttl_seconds
            rec.last_used_seq = self._next_seq_locked()
            out = copy.deepcopy(rec.summary)
            out.setdefault("board_ref", clean_ref)
            if rec.nets and "cached_nets" not in out:
                sorted_cached = sorted(rec.nets.keys())
                out["cached_nets"] = sorted_cached[:MAX_SUMMARY_CACHED_NETS]
                out["cached_nets_count"] = len(sorted_cached)
                out["cached_nets_truncated"] = len(sorted_cached) > MAX_SUMMARY_CACHED_NETS
            return out

    def get_board_net(self, board_ref: str, net_name: str) -> dict[str, Any] | None:
        """Return cached (or lazily materialized) net geometry slice for `board_ref`."""
        clean_ref = (board_ref or "").strip()
        clean_net = (net_name or "").strip()
        if not clean_ref or not clean_net:
            return None

        loader: Callable[[str], Mapping[str, Any] | None] | None = None
        target_rec: BoardSnapshotRecord | None = None
        owner = _current_owner()
        key = (owner, clean_ref)

        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            rec = self._boards.get(key)
            if rec is None:
                return None
            net_data = rec.nets.get(clean_net)
            if net_data is not None:
                rec.nets[clean_net] = rec.nets.pop(clean_net)
                self._boards.move_to_end(key)
                rec.expires_at = now + self._ttl_seconds
                rec.last_used_seq = self._next_seq_locked()
                out = copy.deepcopy(net_data)
                out.setdefault("board_ref", clean_ref)
                out.setdefault("net_name", clean_net)
                return out
            loader = rec.net_loader
            target_rec = rec

        if loader is None:
            return None

        loaded = loader(clean_net)
        if loaded is None:
            return None

        payload_copy = copy.deepcopy(dict(loaded))
        payload_copy.setdefault("board_ref", clean_ref)
        payload_copy.setdefault("net_name", clean_net)
        new_net_bytes = _serialized_size_bytes(payload_copy)

        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            current = self._boards.get(key)
            if current is target_rec and current is not None:
                with contextlib.suppress(ValueError):
                    # Single net slice exceeds store capacity; return without caching.
                    self._attach_net_locked(
                        key, current, clean_net, payload_copy, new_net_bytes, now
                    )
        return copy.deepcopy(payload_copy)

    def list_artifacts(self) -> list[dict[str, Any]]:
        """Return metadata summaries of unexpired artifacts (most recent first)."""
        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            owner = _current_owner()
            return [
                rec.to_meta_dict()
                for (entry_owner, _), rec in reversed(self._entries.items())
                if entry_owner == owner
            ]

    def list_board_refs(self) -> list[str]:
        """Return unexpired cached board references (most recent first)."""
        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            owner = _current_owner()
            return [ref for entry_owner, ref in reversed(self._boards) if entry_owner == owner]

    def stats(self) -> dict[str, Any]:
        """Return current capacity and hit/miss metrics."""
        with self._lock:
            now = self._clock()
            self._evict_expired_locked(now)
            owner = _current_owner()
            artifact_sizes = [
                rec.size_bytes
                for (entry_owner, _), rec in self._entries.items()
                if entry_owner == owner
            ]
            board_records = [
                rec for (entry_owner, _), rec in self._boards.items() if entry_owner == owner
            ]
            artifact_bytes = sum(artifact_sizes)
            board_bytes = sum(rec.size_bytes for rec in board_records)
            board_cached_nets = sum(len(rec.nets) for rec in board_records)
            metrics = self._metrics.get(owner, Counter())
            return {
                "artifact_count": len(artifact_sizes),
                "max_entries": self._max_entries,
                "artifact_bytes": artifact_bytes,
                "board_bytes": board_bytes,
                "total_bytes": artifact_bytes + board_bytes,
                "max_total_bytes": self._max_total_bytes,
                "ttl_seconds": self._ttl_seconds,
                "board_count": len(board_records),
                "board_cached_nets": board_cached_nets,
                "max_boards": self._max_boards,
                "hits": metrics["hits"],
                "misses": metrics["misses"],
                "evictions": metrics["evictions"],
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
    "MAX_SUMMARY_CACHED_NETS",
    "parse_json_pointer",
    "resolve_json_pointer",
]
