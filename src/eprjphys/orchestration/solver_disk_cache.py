"""Vault-scoped cache for JSON solver results; no report or board data in filenames."""

from __future__ import annotations

import json
import marshal
import math
import os
import re
import stat
import tempfile
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from typing import Any, NamedTuple

from eprjphys.core.payload import dumps_canonical
from eprjphys.core.vault_crypto import blind_cache_id, current_vault_key, open_bytes, seal_bytes

DEFAULT_LOOPBACK_CACHE_TTL_HOURS = 720.0
DEFAULT_REMOTE_CACHE_TTL_HOURS = 24.0
_CONTEXT = b"solver-disk-cache/v1"
_PREFIX_LEN = 24
_MAX_PENDING = 64


def resolve_cache_ttl_seconds(
    is_loopback: bool, env_name: str = "EPRJPHYS_CACHE_TTL_HOURS"
) -> float:
    """Use finite nonnegative overrides. Zero explicitly disables cache reuse."""
    try:
        seconds = float(os.environ[env_name]) * 3600
        if seconds >= 0 and math.isfinite(seconds):
            return seconds
    except (KeyError, ValueError):
        pass
    hours = DEFAULT_LOOPBACK_CACHE_TTL_HOURS if is_loopback else DEFAULT_REMOTE_CACHE_TTL_HOURS
    return hours * 3600


_CONTAINERS = (dict, list)
_PRIMITIVES = (str, int, float, bool, type(None))
_dict_copy = dict.copy
_list_copy = list.copy
_MARSHAL_CONTAINER_THRESHOLD = 256


class _LeafDict(dict):
    """Internal snapshot dict whose values are all immutable JSON primitives."""

    __slots__ = ()


class _LeafList(list):
    """Internal snapshot list whose elements are all immutable JSON primitives."""

    __slots__ = ()


class _NeedsJsonRoundTripError(Exception):
    """Raised when a value requires json.loads(raw) normalization."""


def _freeze_json(value: Any, *, validate: bool) -> tuple[Any, int]:
    """Normalize/copy a JSON container tree, tagging primitive-only leaf containers.

    Returns ``(snapshot, nested_container_count)``.
    """
    t = type(value)
    if t is dict:
        out: dict[str, Any] = {}
        has_container = False
        nested = 0
        for k, v in value.items():
            if validate and type(k) is not str:
                raise _NeedsJsonRoundTripError
            vt = type(v)
            if vt in _PRIMITIVES:
                if validate and vt is float and not math.isfinite(v):
                    raise _NeedsJsonRoundTripError
                out[k] = v
            elif vt is dict or vt is list or (validate and vt is tuple):
                child, child_nested = _freeze_json(v, validate=validate)
                out[k] = child
                has_container = True
                nested += child_nested
            else:
                raise _NeedsJsonRoundTripError
        if has_container:
            return out, nested + 1
        return _LeafDict(out), 0
    if t is list or (validate and t is tuple):
        items: list[Any] = []
        has_container = False
        nested = 0
        for v in value:
            vt = type(v)
            if vt in _PRIMITIVES:
                if validate and vt is float and not math.isfinite(v):
                    raise _NeedsJsonRoundTripError
                items.append(v)
            elif vt is dict or vt is list or (validate and vt is tuple):
                child, child_nested = _freeze_json(v, validate=validate)
                items.append(child)
                has_container = True
                nested += child_nested
            else:
                raise _NeedsJsonRoundTripError
        if has_container:
            return items, nested + 1
        return _LeafList(items), 0
    if t in _PRIMITIVES:
        if validate and t is float and not math.isfinite(value):
            raise _NeedsJsonRoundTripError
        return value, 0
    raise _NeedsJsonRoundTripError


def _thaw_json(value: Any) -> Any:
    """Return a fresh plain dict/list copy of a frozen JSON snapshot."""
    t = type(value)
    if t is _LeafDict:
        return _dict_copy(value)
    if t is _LeafList:
        return _list_copy(value)
    if t is dict:
        return {
            k: (
                _dict_copy(x)
                if type(x) is _LeafDict
                else _list_copy(x)
                if type(x) is _LeafList
                else _thaw_json(x)
                if type(x) in _CONTAINERS
                else x
            )
            for k, x in value.items()
        }
    if t is list:
        return [
            (
                _dict_copy(x)
                if type(x) is _LeafDict
                else _list_copy(x)
                if type(x) is _LeafList
                else _thaw_json(x)
                if type(x) in _CONTAINERS
                else x
            )
            for x in value
        ]
    return value


def _build_snapshot(
    value: Any, *, validate: bool
) -> tuple[dict[str, Any], bytes | None]:
    """Build a parsed JSON snapshot plus optional C-marshal buffer for deeply nested trees."""
    snapshot, nested = _freeze_json(value, validate=validate)
    marshaled: bytes | None = None
    if nested > _MARSHAL_CONTAINER_THRESHOLD:
        with suppress(ValueError, TypeError):
            marshaled = marshal.dumps(_thaw_json(snapshot))
    return snapshot, marshaled


class _Record(NamedTuple):
    created_at: float
    geometry_hash: str | None
    board_token: str | None
    entry: dict[str, Any]  # Normalized JSON container snapshot, never caller-owned.
    marshaled: bytes | None = None  # Optional in-memory C-marshal buffer for deeply nested dicts.


class _DiskMeta(NamedTuple):
    created_at: float
    geometry_hash: str | None
    board_token: str | None
    mtime_ns: int


class _Directory:
    """One synchronization boundary for all live instances using the same directory."""

    def __init__(self) -> None:
        self.condition = threading.Condition()
        self.caches: weakref.WeakSet[SolverDiskCache] = weakref.WeakSet()
        self.pending: dict[str, tuple[SolverDiskCache, bytes, _Record, bytes]] = {}
        self.disk_index: dict[str, _DiskMeta] = {}
        self.stem_generations: dict[str, int] = {}
        self._stem_locks_guard = threading.Lock()
        self._stem_locks: weakref.WeakValueDictionary[str, threading.Lock] = (
            weakref.WeakValueDictionary()
        )
        self.generation: int = 0

    def stem_lock(self, stem: str) -> threading.Lock:
        with self._stem_locks_guard:
            lock = self._stem_locks.get(stem)
            if lock is None:
                lock = threading.Lock()
                self._stem_locks[stem] = lock
            return lock


_DIRECTORIES: weakref.WeakValueDictionary[Path, _Directory] = weakref.WeakValueDictionary()
_DIRECTORY_LOCK = threading.Lock()
# Lazily started; unlike a daemon writer these tasks drain on normal interpreter exit.
_WRITERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="eprjphys-solver-cache")


def _directory(path: Path | None) -> _Directory:
    if path is None:
        return _Directory()
    with _DIRECTORY_LOCK:
        return _DIRECTORIES.setdefault(path, _Directory())


def _publish(group: _Directory, stem: str) -> None:
    """One job per file. Coalesce updates, and never publish an older queued revision."""
    while True:
        with group.condition:
            request = group.pending[stem]
        cache, key, record, raw = request
        folder = cache._cache_dir
        assert folder is not None
        tmp = None
        replaced_target: Path | None = None
        try:
            blob = seal_bytes(key, raw, aad=stem.encode(), context=_CONTEXT)
            with tempfile.NamedTemporaryFile(dir=folder, suffix=".tmp", delete=False) as out:
                tmp = out.name
                out.write(blob)
            stem_lock = group.stem_lock(stem)
            with stem_lock:
                with group.condition:
                    should_replace = group.pending.get(stem) is request
                if should_replace:
                    target = folder / (stem + ".enc")
                    os.replace(tmp, target)
                    tmp = None
                    replaced_target = target
                    mtime_ns = 0
                    with suppress(OSError):
                        mtime_ns = target.lstat().st_mtime_ns
                    with group.condition:
                        if group.pending.get(stem) is request:
                            group.disk_index[stem] = _DiskMeta(
                                record.created_at,
                                record.geometry_hash,
                                record.board_token,
                                mtime_ns,
                            )
            if replaced_target is not None:
                cache._prune(stem[:_PREFIX_LEN], newest=replaced_target)
        except (OSError, ValueError, TypeError):
            # A read-only/full disk must not take down the solver or leak plaintext.
            with group.condition:
                cache._write_errors += 1
        finally:
            if tmp is not None:
                with suppress(OSError):
                    os.unlink(tmp)
            with group.condition:
                done = group.pending[stem] is request
                if done:
                    del group.pending[stem]
                    group.condition.notify_all()
        if done:
            return


class SolverDiskCache:
    """Memory LRU plus optional cache_dir / namespace / <blinded id>.enc.

    JSON dictionaries are copied by value on both tiers. The caller's current
    vault is captured at put time, not looked up in the executor's context.
    Disk TTL, quota and clear operate only on that vault and schema.
    """

    def __init__(
        self,
        namespace: str,
        *,
        max_entries: int = 32,
        cache_dir: Path | str | None = None,
        max_disk_entries: int = 64,
        ttl_seconds: float | None = None,
        schema_version: int | str = 1,
    ) -> None:
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", namespace) or namespace.endswith("."):
            raise ValueError("Expected a single safe namespace component.")
        self._max_entries = int(max_entries)
        self._max_disk_entries = int(max_disk_entries)
        if min(self._max_entries, self._max_disk_entries) < 1:
            raise ValueError("Cache capacities must be positive.")
        self._ttl = resolve_cache_ttl_seconds(True) if ttl_seconds is None else float(ttl_seconds)
        if not math.isfinite(self._ttl) or self._ttl < 0:
            raise ValueError("Cache TTL must be finite and nonnegative.")
        self._schema = schema_version
        self._domain = json.dumps([namespace, schema_version], separators=(",", ":"))
        self._entries: OrderedDict[str, _Record] = OrderedDict()
        self._memory_hits = self._disk_hits = self._misses = self._write_errors = 0
        self._cache_dir: Path | None = None
        if cache_dir is not None:
            with suppress(OSError):
                root = Path(cache_dir).expanduser().resolve()
                folder = root / namespace
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                if folder.resolve() == folder:
                    self._cache_dir = folder
        self._group = _directory(self._cache_dir)
        with self._group.condition:
            self._group.caches.add(self)
        self._prune(self._prefix(current_vault_key()))

    def _prefix(self, key: bytes) -> str:
        # A blinded namespace/schema prefix allows maintenance without opening
        # other tenants' files or applying a 24 h remote TTL to local results.
        return blind_cache_id(key, "solver-cache:" + self._domain)[:_PREFIX_LEN]

    def _stem(self, key: bytes, cache_key: str) -> str:
        digest = blind_cache_id(key, self._domain + ":" + cache_key)
        return self._prefix(key) + digest[: 64 - _PREFIX_LEN]

    def _files(self, prefix: str) -> Iterator[tuple[Path, os.stat_result]]:
        if self._cache_dir is None:
            return
        with suppress(OSError):
            for path in self._cache_dir.glob(prefix + "*.enc"):
                if re.fullmatch(r"[0-9a-f]{64}", path.stem):
                    with suppress(OSError):
                        info = path.lstat()
                        if stat.S_ISREG(info.st_mode):
                            yield path, info

    def _prune(self, prefix: str, *, newest: Path | None = None) -> None:
        now = time.time()
        active = []
        unlinked: list[str] = []
        for path, info in self._files(prefix):
            if now - info.st_mtime >= self._ttl:
                with suppress(OSError):
                    path.unlink()
                    unlinked.append(path.stem)
            else:
                active.append((info.st_mtime_ns, path == newest, path))
        for _, _, path in sorted(active)[: -self._max_disk_entries]:
            with suppress(OSError):
                path.unlink()
                unlinked.append(path.stem)
        if unlinked:
            with self._group.condition:
                for stem in unlinked:
                    if stem not in self._group.pending:
                        self._group.disk_index.pop(stem, None)

    def _read(
        self, path: Path, key: bytes, *, copy_entry: bool = True
    ) -> tuple[_Record, dict[str, Any], int] | None:
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                return None
            raw = open_bytes(key, path.read_bytes(), aad=path.stem.encode(), context=_CONTEXT)
            data = json.loads(raw)
            # Neither touching a file nor promoting it to the LRU renews its TTL.
            created = min(float(data["created_at"]), info.st_mtime)
            if (
                not math.isfinite(created)
                or time.time() - created >= self._ttl
                or data["schema_version"] != self._schema
                or self._stem(key, data["cache_key"]) != path.stem
                or not isinstance(data["entry"], dict)
            ):
                raise ValueError("Stale or invalid cache entry")
            if copy_entry:
                snapshot, marshaled = _build_snapshot(data["entry"], validate=False)
                record = _Record(
                    created, data.get("geometry_hash"), data.get("board_token"), snapshot, marshaled
                )
                return record, data["entry"], info.st_mtime_ns
            record = _Record(
                created, data.get("geometry_hash"), data.get("board_token"), data["entry"]
            )
            return record, data["entry"], info.st_mtime_ns
        except OSError:
            return None
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            with suppress(OSError):
                path.unlink()
            with self._group.condition:
                if path.stem not in self._group.pending:
                    self._group.disk_index.pop(path.stem, None)
            return None

    def _remember(self, stem: str, record: _Record) -> None:
        self._entries[stem] = record
        self._entries.move_to_end(stem)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)

    def has(self, cache_key: str) -> bool:
        """Check TTL-valid memory or disk presence without decoding payloads or renewing TTL."""
        if not self._ttl:
            return False
        key = current_vault_key()
        stem = self._stem(key, cache_key)
        disk_path: Path | None = None
        disk_meta: _DiskMeta | None = None
        with self._group.condition:
            record = self._entries.get(stem)
            if record is not None:
                if time.time() - record.created_at < self._ttl:
                    return True
                self._entries.pop(stem, None)
            pending = self._group.pending.get(stem)
            if pending is not None and time.time() - pending[2].created_at < self._ttl:
                return True
            if self._cache_dir is None:
                return False
            disk_meta = self._group.disk_index.get(stem)
            disk_path = self._cache_dir / (stem + ".enc")

        try:
            info = disk_path.lstat()
        except OSError:
            return False
        if not stat.S_ISREG(info.st_mode):
            return False
        now = time.time()
        if now - info.st_mtime >= self._ttl:
            return False
        return not (
            disk_meta is not None
            and disk_meta.mtime_ns == info.st_mtime_ns
            and now - min(disk_meta.created_at, info.st_mtime) >= self._ttl
        )

    def get(self, cache_key: str, *, record_miss: bool = True) -> tuple[dict[str, Any] | None, str]:
        if not self._ttl:
            if record_miss:
                with self._group.condition:
                    self._misses += 1
            return None, "computed"
        key = current_vault_key()
        stem = self._stem(key, cache_key)
        disk_path: Path | None = None
        read_gen = 0
        mem_record: _Record | None = None
        with self._group.condition:
            # A second instance opened immediately after put must see the new
            # file, but unrelated misses never wait for the entire write queue.
            self._group.condition.wait_for(
                lambda: stem in self._entries or stem not in self._group.pending
            )
            record = self._entries.get(stem)
            if record is not None and time.time() - record.created_at < self._ttl:
                self._entries.move_to_end(stem)
                self._memory_hits += 1
                mem_record = record
            else:
                self._entries.pop(stem, None)
                if self._cache_dir is not None:
                    disk_path = self._cache_dir / (stem + ".enc")
                    read_gen = self._group.generation
                else:
                    if record_miss:
                        self._misses += 1
                    return None, "computed"

        if mem_record is not None:
            if mem_record.marshaled is not None:
                return marshal.loads(mem_record.marshaled), "memory"
            return _thaw_json(mem_record.entry), "memory"

        assert disk_path is not None
        # Decrypt and parse disk cache outside the directory lock so concurrent
        # hits and writes are not stalled by filesystem I/O or JSON decoding.
        loaded = self._read(disk_path, key)
        with self._group.condition:
            if loaded is not None:
                rec, entry_copy, mtime_ns = loaded
                if self._group.generation == read_gen:
                    self._remember(stem, rec)
                    self._group.disk_index[stem] = _DiskMeta(
                        rec.created_at, rec.geometry_hash, rec.board_token, mtime_ns
                    )
                self._disk_hits += 1
                return entry_copy, "disk"
            if record_miss:
                self._misses += 1
            return None, "computed"

    def put(
        self,
        cache_key: str,
        entry: dict[str, Any],
        *,
        geometry_hash: str | None = None,
        board_token: str | None = None,
    ) -> None:
        if not self._ttl:
            return
        key = current_vault_key()
        stem = self._stem(key, cache_key)
        if geometry_hash is None:
            geometry_hash = entry.get("geometry_hash")
        if board_token is None:
            board_token = entry.get("board_token")
        created = time.time()
        envelope = {
            "cache_key": cache_key,
            "schema_version": self._schema,
            "geometry_hash": geometry_hash,
            "board_token": board_token,
            "created_at": created,
            "entry": entry,
        }
        try:
            raw = json.dumps(
                envelope, separators=(",", ":"), ensure_ascii=False, sort_keys=True, allow_nan=False
            ).encode()
        except (ValueError, TypeError):
            raw = dumps_canonical(envelope).encode()
        try:
            snapshot, marshaled = _build_snapshot(entry, validate=True)
        except _NeedsJsonRoundTripError:
            snapshot, marshaled = _build_snapshot(json.loads(raw)["entry"], validate=False)
        record = _Record(created, geometry_hash, board_token, snapshot, marshaled)
        group = self._group
        with group.condition:
            group.condition.wait_for(
                lambda: stem in group.pending or len(group.pending) < _MAX_PENDING
            )
            group.generation += 1
            group.stem_generations[stem] = group.generation
            for peer in group.caches:
                peer._entries.pop(stem, None)
            self._remember(stem, record)
            if self._cache_dir is not None:
                queued = stem in group.pending
                group.pending[stem] = (self, key, record, raw)
                if not queued:
                    try:
                        _WRITERS.submit(_publish, group, stem)
                    except RuntimeError:  # Late interpreter shutdown.
                        del group.pending[stem]
                        self._write_errors += 1
                        group.condition.notify_all()

    def flush(self, timeout: float | None = 10.0) -> bool:
        """Wait until this directory's writes drain; False means a timeout."""
        with self._group.condition:
            return self._group.condition.wait_for(lambda: not self._group.pending, timeout)

    def clear(self, *, geometry_hash: str | None = None, board_token: str | None = None) -> int:
        """Remove matching logical entries once, even when resident in both tiers."""
        key = current_vault_key()
        prefix = self._prefix(key)

        def matches(item: _Record | _DiskMeta) -> bool:
            return (
                (geometry_hash is None and board_token is None)
                or (geometry_hash is not None and item.geometry_hash == geometry_hash)
                or (board_token is not None and item.board_token == board_token)
            )

        removed: set[str] = set()
        group = self._group
        with group.condition:
            # Wait for previously queued writes for this vault/schema so they
            # cannot repopulate disk after clear has returned.
            group.condition.wait_for(lambda: not any(k.startswith(prefix) for k in group.pending))
            group.generation += 1
            clear_gen = group.generation
            for peer in group.caches:
                for stem, record in list(peer._entries.items()):
                    if stem.startswith(prefix) and matches(record):
                        del peer._entries[stem]
                        removed.add(stem)
            indexed_snapshot = {
                s: m for s, m in group.disk_index.items() if s.startswith(prefix)
            }

        # Perform disk scans, cold-file decryption, and unlinks outside group.condition
        # so concurrent memory hits, stats, and unrelated writes are never stalled.
        discovered_meta: dict[str, _DiskMeta] = {}
        now = time.time()
        for path, info in self._files(prefix):
            stem = path.stem
            meta = indexed_snapshot.get(stem)
            should_unlink = False
            count_removed = False
            if meta is not None and meta.mtime_ns == info.st_mtime_ns:
                created = min(meta.created_at, info.st_mtime)
                if now - created >= self._ttl:
                    should_unlink = True
                elif matches(meta):
                    should_unlink = True
                    count_removed = True
            else:
                loaded = self._read(path, key, copy_entry=False)
                if loaded is not None:
                    rec, _, mtime_ns = loaded
                    fresh_meta = _DiskMeta(
                        rec.created_at, rec.geometry_hash, rec.board_token, mtime_ns
                    )
                    if matches(rec):
                        should_unlink = True
                        count_removed = True
                    else:
                        discovered_meta[stem] = fresh_meta

            if should_unlink:
                with group.stem_lock(stem):
                    with group.condition:
                        superseded = group.stem_generations.get(stem, 0) > clear_gen
                    if not superseded:
                        with suppress(OSError):
                            path.unlink()
                            if count_removed:
                                removed.add(stem)
                        with group.condition:
                            if group.stem_generations.get(stem, 0) <= clear_gen:
                                group.disk_index.pop(stem, None)

        if discovered_meta:
            with group.condition:
                for stem, fresh_meta in discovered_meta.items():
                    if group.stem_generations.get(stem, 0) <= clear_gen:
                        group.disk_index[stem] = fresh_meta

        return len(removed)

    def stats(self) -> dict[str, Any]:
        with self._group.condition:
            return {
                "hits": self._memory_hits + self._disk_hits,
                "misses": self._misses,
                "memory_hits": self._memory_hits,
                "disk_hits": self._disk_hits,
                "entries": len(self),
                "disk_enabled": self._cache_dir is not None,
                "ttl_seconds": self._ttl,
                "write_errors": self._write_errors,
            }

    def __len__(self) -> int:
        prefix = self._prefix(current_vault_key())
        with self._group.condition:
            now = time.time()
            for stem, record in list(self._entries.items()):
                if now - record.created_at >= self._ttl:
                    del self._entries[stem]
            return sum(stem.startswith(prefix) for stem in self._entries)
