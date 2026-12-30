"""Vault-aware result cache pool for solver services.

Resolve the optional bridge backend only after application initialization:
importing the server package eagerly would load http_bridge during pipeline
import. The synchronous fallback shares its storage format and can be retired
when the shared cache ships in every distribution.
"""

from __future__ import annotations

import json
import math
import os
import re
import stat
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from contextlib import suppress
from functools import cache
from pathlib import Path
from typing import Any

from eprjphys.core import vault_crypto
from eprjphys.core.payload import dumps_canonical
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.core.vault_crypto import (
    blind_cache_id,
    current_vault_key,
    open_bytes,
    process_vault_key,
    seal_bytes,
    vault_key_fingerprint,
    vault_key_scope,
)

DEFAULT_CACHE_DIR = Path("~/.cache/eprjphys/bridge_cache")
_CONTEXT = b"solver-disk-cache/v1"


def _resolve_cache_ttl_seconds(is_loopback: bool, env_name="EPRJPHYS_CACHE_TTL_HOURS"):
    default = (720.0 if is_loopback else 24.0) * 3600
    try:
        seconds = float(os.environ[env_name]) * 3600
    except (KeyError, ValueError, OverflowError):
        return default
    return seconds if math.isfinite(seconds) and seconds >= 0 else default


class _FallbackSolverDiskCache:
    """Small synchronous EPV1 backend for installations without the shared module."""

    def __init__(
        self,
        namespace,
        *,
        max_entries=32,
        cache_dir=None,
        max_disk_entries=64,
        ttl_seconds=None,
        schema_version=1,
    ):
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", namespace) or namespace.endswith("."):
            raise ValueError("Expected a single safe namespace component")
        if min(max_entries, max_disk_entries) < 1:
            raise ValueError("Cache capacities must be positive")
        self._dir = None
        if cache_dir is not None:
            with suppress(OSError, RuntimeError):
                folder = Path(cache_dir).expanduser().resolve() / namespace
                if folder.resolve() == folder:
                    self._dir = folder
        self._domain = json.dumps([namespace, schema_version], separators=(",", ":"))
        self._schema = schema_version
        self._ttl = _resolve_cache_ttl_seconds(True) if ttl_seconds is None else float(ttl_seconds)
        if not math.isfinite(self._ttl) or self._ttl < 0:
            raise ValueError("Cache TTL must be finite and nonnegative")
        self._limit = max_entries
        self._disk_limit = max_disk_entries
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[str, str], tuple[float, bytes]] = OrderedDict()
        self._counts = dict(memory_hits=0, disk_hits=0, misses=0)

    def _prefix(self):
        return blind_cache_id(current_vault_key(), "solver-cache:" + self._domain)[:24]

    def _stem(self, key):
        return self._prefix() + blind_cache_id(current_vault_key(), self._domain + ":" + key)[:40]

    def _remember(self, scoped, stamp, raw):
        self._entries[scoped] = stamp, raw
        self._entries.move_to_end(scoped)
        while len(self._entries) > self._limit:
            self._entries.popitem(last=False)

    def _files(self):
        with suppress(OSError):
            for path in self._dir.glob(self._prefix() + "*.enc"):
                if re.fullmatch(r"[0-9a-f]{64}", path.stem):
                    with suppress(OSError):
                        info = path.lstat()
                        if stat.S_ISREG(info.st_mode):
                            yield info.st_mtime_ns, path

    def _read(self, path):
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("Invalid cache file")
        raw = open_bytes(
            current_vault_key(), path.read_bytes(), aad=path.stem.encode(), context=_CONTEXT
        )
        doc = json.loads(raw)
        if (
            not isinstance(doc, dict)
            or doc.get("schema_version") != self._schema
            or not isinstance(doc.get("entry"), dict)
            or not isinstance(doc.get("cache_key"), str)
            or self._stem(doc["cache_key"]) != path.stem
        ):
            raise ValueError("Unexpected cache record")
        return doc, raw

    def get(self, cache_key, *, record_miss=True):
        scoped = vault_key_fingerprint(), cache_key
        with self._lock:
            hit = self._entries.pop(scoped, None)
            now = time.time()
            if hit and 0 <= now - hit[0] < self._ttl:
                self._entries[scoped] = hit
                self._counts["memory_hits"] += 1
                return json.loads(hit[1])["entry"], "memory"
            if self._dir is not None and self._ttl > 0:
                path = self._dir / (self._stem(cache_key) + ".enc")
                try:
                    modified = path.stat().st_mtime
                    doc, raw = self._read(path)
                    stamp = min(modified, float(doc["created_at"]))
                    if doc["cache_key"] == cache_key and 0 <= now - stamp < self._ttl:
                        self._remember(scoped, stamp, raw)
                        self._counts["disk_hits"] += 1
                        return doc["entry"], "disk"
                    path.unlink(missing_ok=True)
                except (OSError, ValueError, KeyError, TypeError):
                    pass  # A damaged record is replaced only after a successful solve.
            if record_miss:
                self._counts["misses"] += 1
            return None, "computed"

    def put(self, cache_key, entry, *, geometry_hash=None, board_token=None):
        if self._ttl <= 0:
            return
        with self._lock:
            stamp = time.time()
            doc = dict(
                cache_key=cache_key,
                schema_version=self._schema,
                created_at=stamp,
                entry=entry,
                geometry_hash=geometry_hash or entry.get("geometry_hash"),
                board_token=board_token or entry.get("board_token"),
            )
            try:
                raw = json.dumps(
                    doc, separators=(",", ":"), ensure_ascii=False, sort_keys=True, allow_nan=False
                ).encode()
            except (TypeError, ValueError):
                raw = dumps_canonical(doc).encode()
            self._remember((vault_key_fingerprint(), cache_key), stamp, raw)
            if self._dir is None:
                return
            stem = self._stem(cache_key)
            data = seal_bytes(current_vault_key(), raw, aad=stem.encode(), context=_CONTEXT)
            temp = None
            try:
                self._dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=self._dir, suffix=".tmp", delete=False) as f:
                    temp = Path(f.name)
                    f.write(data)
                temp.replace(self._dir / (stem + ".enc"))
                for _, path in sorted(self._files())[: -self._disk_limit]:
                    path.unlink(missing_ok=True)
            except OSError:
                pass  # A read-only or full disk leaves the in-memory LRU usable.
            finally:
                if temp is not None:
                    with suppress(OSError):
                        temp.unlink(missing_ok=True)

    def clear(self, *, geometry_hash=None, board_token=None):
        def matches(doc):
            return (
                (geometry_hash is None and board_token is None)
                or (geometry_hash is not None and doc.get("geometry_hash") == geometry_hash)
                or (board_token is not None and doc.get("board_token") == board_token)
            )

        owner = vault_key_fingerprint()
        removed = set()
        with self._lock:
            for key, (_, raw) in list(self._entries.items()):
                if key[0] == owner and matches(json.loads(raw)):
                    removed.add(key[1])
                    del self._entries[key]
            if self._dir is not None:
                for _, path in self._files():
                    with suppress(OSError, ValueError, KeyError, TypeError):
                        doc, _ = self._read(path)
                        if matches(doc):
                            path.unlink(missing_ok=True)
                            removed.add(doc["cache_key"])
        return len(removed)

    def stats(self):
        with self._lock:
            return dict(
                self._counts,
                hits=self._counts["memory_hits"] + self._counts["disk_hits"],
                entries=len(self._entries),
                disk_enabled=self._dir is not None,
            )

    def __len__(self) -> int:
        owner = vault_key_fingerprint()
        with self._lock:
            now = time.time()
            for key, (stamp, _) in list(self._entries.items()):
                if not (0 <= now - stamp < self._ttl):
                    del self._entries[key]
            return sum(1 for key in self._entries if key[0] == owner)

    def flush(self, timeout=10.0):
        with self._lock:
            return True


@cache
def _backend():
    try:
        from eprjphys.orchestration.solver_disk_cache import (
            SolverDiskCache,
            resolve_cache_ttl_seconds,
        )
    except ModuleNotFoundError as exc:
        if exc.name != "eprjphys.orchestration.solver_disk_cache":
            raise
        return _FallbackSolverDiskCache, _resolve_cache_ttl_seconds
    return SolverDiskCache, resolve_cache_ttl_seconds


def _root(cache_dir):
    if cache_dir is None:
        return None
    try:
        return Path(cache_dir).expanduser().resolve()
    except (OSError, RuntimeError):
        return None


def _location(cache_dir):
    # A bridge always supplies the request scope and an explicit directory (or
    # None for memory only). Only unscoped local CLI/MCP defaults may opt into
    # the OS-user key; never replace a caller's explicit vault.
    key = current_vault_key()
    root = _root(cache_dir)
    load = getattr(vault_crypto, "load_or_create_local_vault_key", None)
    if root and cache_dir is DEFAULT_CACHE_DIR and key == process_vault_key() and load:
        try:
            key = load()
        except (OSError, ValueError):
            root = None
    return root, key


class ResultCachePool:
    """One bounded LRU per cache root, with no lock held during a solver call."""

    def __init__(self, namespace, *, schema_version=1, max_entries=32):
        self.namespace = namespace
        self.schema_version = schema_version
        self._limit = max_entries
        self._stores: OrderedDict[Path | None, tuple[float, Any]] = OrderedDict()
        self._lock = threading.RLock()
        self._generation = 0

    def _store(self, root, ttl):
        backend, resolve_ttl = _backend()
        if ttl is None:
            ttl = resolve_ttl(True)
        current = self._stores.get(root)
        if current and current[0] == ttl:
            self._stores.move_to_end(root)
            return current[1]
        if current:
            current[1].flush()
        store = backend(
            self.namespace,
            max_entries=self._limit,
            cache_dir=root,
            ttl_seconds=ttl,
            schema_version=self.schema_version,
        )
        self._stores[root] = ttl, store
        self._stores.move_to_end(root)
        if len(self._stores) > 4:
            self._stores.popitem(last=False)[1][1].flush()
        return store

    def __len__(self) -> int:
        default_root, default_vault = _location(DEFAULT_CACHE_DIR)
        with self._lock:
            total = 0
            for root, (_, store) in self._stores.items():
                if root == default_root:
                    with vault_key_scope(default_vault):
                        total += len(store)
                else:
                    total += len(store)
            return total

    def peek(
        self,
        key: str,
        *,
        cache_dir=DEFAULT_CACHE_DIR,
        ttl_seconds=None,
    ) -> tuple[dict[str, Any] | None, str]:
        """Probe the active memory/disk store without triggering a compute or miss count."""
        root, vault = _location(cache_dir)
        with self._lock, vault_key_scope(vault):
            store = self._store(root, ttl_seconds)
            return store.get(key, record_miss=False)

    def get_or_compute(
        self,
        key: str,
        geometry_hash: str,
        compute: Callable[[], dict[str, Any]],
        *,
        force_refresh=False,
        cache_dir=DEFAULT_CACHE_DIR,
        ttl_seconds=None,
    ) -> tuple[dict[str, Any], str]:
        root, vault = _location(cache_dir)
        data, source = None, "computed"
        with self._lock, vault_key_scope(vault):
            store = self._store(root, ttl_seconds)
            generation = self._generation
            if not force_refresh:
                data, source = store.get(key)
        if data is None:
            data = compute()
            # A clear during the solve must not resurrect old snapshots.
            with self._lock, vault_key_scope(vault):
                current = self._stores.get(root)
                if current and current[1] is store and generation == self._generation:
                    store.put(key, data, geometry_hash=geometry_hash)
        get_telemetry_tracker().track(
            "solver.result_cache",
            surface="solver",
            status="ok",
            properties={"study": self.namespace, "cache_source": source},
        )
        return data, source

    def clear(self):
        """Release in-process stores only (e.g. graceful engine restart)."""
        with self._lock:
            for _, store in self._stores.values():
                store.flush()
            self._stores.clear()
            self._generation += 1

    def invalidate(self, geometry_hash=None, *, cache_dir=DEFAULT_CACHE_DIR):
        """Synchronously clear the active vault, including cold disk-only entries."""
        with self._lock:
            self._generation += 1
            # Omission clears the default and known stores; an explicit None
            # is a bridge configured for memory only, not permission to touch disk.
            locations = {_location(cache_dir)}
            if cache_dir is DEFAULT_CACHE_DIR:
                locations.update((root, current_vault_key()) for root in self._stores)
            count = 0
            for root, vault in locations:
                with vault_key_scope(vault):
                    found = self._stores.get(root)
                    store = found[1] if found else self._store(root, None)
                    count += store.clear(geometry_hash=geometry_hash)
            return count
