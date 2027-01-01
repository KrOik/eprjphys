"""Replay and isolation contracts for local keys and solver results."""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from eprjphys.core import vault_crypto as vault
from eprjphys.core import watermark as wm
from eprjphys.orchestration import solver_disk_cache as disk
from eprjphys.orchestration.solver_disk_cache import SolverDiskCache, resolve_cache_ttl_seconds

A, B = bytes(range(32)), bytes(reversed(range(32)))
MISS = (None, "computed")


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "keys" / "test.key"))
    monkeypatch.delenv("EPRJPHYS_CACHE_TTL_HOURS", raising=False)


def test_default_path_and_atomic_key_under_contention(tmp_path, monkeypatch):
    path = tmp_path / "keys" / "test.key"
    assert vault.default_local_vault_key_path() == path
    with monkeypatch.context() as env:
        env.delenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH")
        env.setenv("LOCALAPPDATA", str(tmp_path))
        base = tmp_path if os.name == "nt" else Path.home() / ".config"
        assert vault.default_local_vault_key_path() == base / "eprjphys" / "local_vault.key"

    initial = vault.process_vault_key()
    with ThreadPoolExecutor(max_workers=12) as pool:
        keys = list(pool.map(lambda _: vault.load_or_create_local_vault_key(), range(64)))
    assert len(set(keys)) == 1 and len(keys[0]) == 32
    assert path.read_bytes() == keys[0] != initial
    assert not list(path.parent.glob("*.tmp"))
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        path.chmod(0o644)
    with vault.vault_key_scope(A):
        assert vault.load_or_create_local_vault_key(str(path)) == keys[0]
        assert vault.current_vault_key() == A
        assert vault.process_vault_key() == initial
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_key_is_stable_across_interpreters(tmp_path):
    # Concurrent first launch of independent clients, not just threads of one bridge.
    code = """
import hashlib, sys
from eprjphys.core.vault_crypto import load_or_create_local_vault_key, vault_key_scope
from eprjphys.orchestration.solver_disk_cache import SolverDiskCache
key = load_or_create_local_vault_key()
print(hashlib.sha256(key).hexdigest())
with vault_key_scope(key):
    cache = SolverDiskCache("restart", cache_dir=sys.argv[1])
    cache.put(sys.argv[2], {"client": sys.argv[2]})
# No flush: normal interpreter exit must drain the writer.
"""

    def load_digest(i):
        return subprocess.check_output(
            [sys.executable, "-c", code, str(tmp_path), str(i)],
            text=True,
            timeout=45,
            env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
        ).strip()

    with ThreadPoolExecutor(max_workers=3) as pool:
        hashes = list(pool.map(load_digest, range(3)))
    expected = hashlib.sha256(vault.load_or_create_local_vault_key()).hexdigest()
    assert hashes == [expected] * 3
    with vault.vault_key_scope(vault.load_or_create_local_vault_key()):
        reader = SolverDiskCache("restart", cache_dir=tmp_path)
        for i in range(3):
            assert reader.get(str(i)) == ({"client": str(i)}, "disk")
    assert not list(tmp_path.rglob("*.tmp"))


@pytest.mark.parametrize("size", [0, 31, 33])
def test_malformed_key_fails_closed_without_rotation(tmp_path, size):
    path = tmp_path / "fixture.key"
    path.write_bytes(b"x" * size)
    with pytest.raises(ValueError, match="256-bit"):
        vault.load_or_create_local_vault_key(path)
    assert path.read_bytes() == b"x" * size


def test_local_key_rejects_non_regular_files(tmp_path):
    with pytest.raises(ValueError, match="regular file"):
        vault.load_or_create_local_vault_key(tmp_path)
    source = tmp_path / "source"
    source.write_bytes(A)
    alias = tmp_path / "alias"
    alias.hardlink_to(source)
    with pytest.raises(ValueError, match="private regular file"):
        vault.load_or_create_local_vault_key(alias)
    assert source.read_bytes() == A


def test_key_creation_failure_does_not_leave_partial_secret(tmp_path, monkeypatch):
    target = tmp_path / "fixture.key"

    def fail_replace(source, destination):
        path = Path(source)
        assert path.parent == target.parent and path.suffix == ".tmp"
        assert not target.exists() and destination == target
        assert len(path.read_bytes()) == 32
        raise PermissionError("read-only target")

    with monkeypatch.context() as env:
        env.setattr(vault.os, "replace", fail_replace)
        with pytest.raises(PermissionError):
            vault.load_or_create_local_vault_key(target)
    assert not target.exists() and not list(tmp_path.glob("*.tmp"))
    assert len(vault.load_or_create_local_vault_key(target)) == 32


def test_ttl_policy_and_overrides(monkeypatch):
    assert disk.DEFAULT_LOOPBACK_CACHE_TTL_HOURS == 720
    assert disk.DEFAULT_REMOTE_CACHE_TTL_HOURS == 24
    for raw in (None, "", "invalid", "-1", "nan", "inf", "1e308"):
        if raw is not None:
            monkeypatch.setenv("EPRJPHYS_CACHE_TTL_HOURS", raw)
        assert resolve_cache_ttl_seconds(True) == 30 * 86400
        assert resolve_cache_ttl_seconds(False) == 86400
    monkeypatch.setenv("EPRJPHYS_CACHE_TTL_HOURS", " 1.25 ")
    monkeypatch.setenv("STUDY_TTL", "0")
    assert resolve_cache_ttl_seconds(False) == resolve_cache_ttl_seconds(True) == 4500
    assert resolve_cache_ttl_seconds(True, "STUDY_TTL") == 0
    assert SolverDiskCache("x").stats()["ttl_seconds"] == 4500
    assert SolverDiskCache("x", ttl_seconds=123).stats()["ttl_seconds"] == 123


def test_encrypted_snapshots_survive_reopen_and_preserve_watermark(tmp_path):
    key = vault.load_or_create_local_vault_key()
    logical = "../sensitive-name:net-3"
    payload = wm.seal_structured_dict({"trace": [1, 2.5]}, wm.build_payload(surface="cli"))
    original = wm.extract_watermark(payload)
    assert original is not None
    cache = SolverDiskCache("gnd_return", cache_dir=tmp_path)
    with vault.vault_key_scope(key):
        assert cache.get(logical, record_miss=False) == MISS
        assert cache.stats()["misses"] == 0
        cache.put(logical, payload, geometry_hash="private-board", board_token="private-token")
        payload["trace"].append(42)
        data, source = cache.get(logical)
        assert source == "memory" and data["trace"] == [1, 2.5]
        data["trace"].clear()
        assert cache.flush()
    (path,) = (tmp_path / "gnd_return").iterdir()
    assert path.suffix == ".enc" and len(path.stem) == 64
    assert "net-3" not in path.name and path.stem != hashlib.sha256(logical.encode()).hexdigest()
    blob = path.read_bytes()
    assert vault.is_sealed_bytes(blob)
    for secret in (logical.encode(), b"private-board", b"private-token", b"integrity_seal"):
        assert secret not in blob

    with vault.vault_key_scope(vault.load_or_create_local_vault_key()):
        reopened = SolverDiskCache("gnd_return", cache_dir=tmp_path)
        data, source = reopened.get(logical)
        assert source == "disk" and data["trace"] == [1, 2.5]
        assert wm.extract_watermark(data) == original
        assert reopened.get(logical) == (data, "memory")
        stats = reopened.stats()
        assert stats["hits"] == 2 and stats["disk_hits"] == stats["memory_hits"] == 1


def test_namespace_schema_and_vault_scoped_clear(tmp_path):
    def create(namespace, version):
        return SolverDiskCache(namespace, cache_dir=tmp_path, schema_version=version)

    configs = [("gnd_return", 1), ("board_study", 1), ("board_study", "v2")]
    for vault_id, key in enumerate((A, B)):
        with vault.vault_key_scope(key):
            for index, spec in enumerate(configs):
                cache = create(*spec)
                assert cache.get("same-key") == MISS
                cache.put("same-key", {"id": [vault_id, index]})
                assert cache.flush()
    assert len(list(tmp_path.rglob("*.enc"))) == 6
    with vault.vault_key_scope(A):
        assert create("board_study", 1).clear() == 1
    for vault_id, key in enumerate((A, B)):
        with vault.vault_key_scope(key):
            for index, spec in enumerate(configs):
                hit = create(*spec).get("same-key")
                expected = ({"id": [vault_id, index]}, "disk")
                assert hit == (MISS if (vault_id, index) == (0, 1) else expected)


def test_clear_removes_union_across_live_lrus_and_disk(tmp_path):
    first = SolverDiskCache("audit", max_entries=1, cache_dir=tmp_path)
    other = SolverDiskCache("audit", cache_dir=tmp_path)
    for i in range(4):
        first.put(
            str(i),
            {"geometry_hash": "keep" if i == 3 else "g" + str(i % 2), "board_token": str(i)},
        )
    assert len(first) == 1
    assert other.get("0")[1] == "disk"  # No explicit flush, reader waits for that file.
    assert other.get("3")[1] == "disk"
    assert first.clear(geometry_hash="g0", board_token="1") == 3
    for i in range(3):
        assert first.get(str(i)) == other.get(str(i)) == MISS
    assert other.clear(board_token="3") == 1
    assert len(first) == len(other) == first.clear() == 0
    assert not list(tmp_path.rglob("*.enc"))


def test_expiration_not_renewed_by_touch_or_memory_promotion(tmp_path, monkeypatch):
    now = time.time()
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(disk, "time", clock)
    first = SolverDiskCache("audit", cache_dir=tmp_path, ttl_seconds=60)
    first.put("item", {"ok": True})
    assert first.flush()
    (path,) = tmp_path.rglob("*.enc")
    now += 50
    os.utime(path, (now, now))
    second = SolverDiskCache("audit", cache_dir=tmp_path, ttl_seconds=60)
    assert second.get("item") == ({"ok": True}, "disk")
    now += 10
    assert second.get("item") == MISS and not path.exists()
    assert first.get("item") == MISS
    first.put("aged", {"ok": True})
    assert first.flush()
    (path,) = tmp_path.rglob("*.enc")
    os.utime(path, (1, 1))
    assert SolverDiskCache("audit", cache_dir=tmp_path, ttl_seconds=60).get("aged") == MISS
    assert not path.exists()
    disabled = SolverDiskCache("off", cache_dir=tmp_path, ttl_seconds=0)
    disabled.put("x", {})
    assert disabled.get("x") == MISS and not list(tmp_path.rglob("*.enc"))


def test_lru_quota_and_remote_expiry_do_not_remove_another_vault(tmp_path):
    cache = SolverDiskCache("impedance", cache_dir=tmp_path, max_entries=2, max_disk_entries=2)
    with vault.vault_key_scope(A):
        for i in (0, 1):
            cache.put(str(i), {"id": i})
            assert cache.flush()
            if i == 0:
                # Also deterministic on filesystems with coarse mtime resolution.
                oldest = next(tmp_path.rglob("*.enc"))
                then = time.time() - 60
                os.utime(oldest, (then, then))
        assert cache.get("0")[1] == "memory"
        cache.put("2", {"id": 2})
        assert cache.flush() and len(cache) == 2
        assert cache.get("0")[1] == "memory"  # Recently used, despite disk eviction.
        assert cache.get("1")[1] == "disk"
        files = list(tmp_path.rglob("*.enc"))
        assert len(files) == 2
        for path in files:
            then = time.time() - 2 * 86400
            os.utime(path, (then, then))

    with vault.vault_key_scope(B):
        remote = SolverDiskCache("impedance", cache_dir=tmp_path, ttl_seconds=86400)
        assert cache.get("2") == MISS
        remote.put("2", {"id": "remote"})
        assert remote.clear() == 1
    assert all(path.is_file() for path in files)
    with vault.vault_key_scope(A):
        assert SolverDiskCache("impedance", cache_dir=tmp_path).get("2") == ({"id": 2}, "disk")


def test_invalid_ciphertext_and_swapped_entries_fail_closed(tmp_path):
    cache = SolverDiskCache("audit", cache_dir=tmp_path)
    cache.put("a", {"id": 1})
    cache.put("b", {"id": 2})
    assert cache.flush()
    left, right = (tmp_path / "audit").glob("*.enc")
    left.write_bytes(right.read_bytes())
    corrupt = bytearray(right.read_bytes())
    corrupt[-1] ^= 1
    right.write_bytes(corrupt)
    unrelated = tmp_path / "audit" / "other.enc"
    unrelated.write_bytes(b"unrelated")
    restarted = SolverDiskCache("audit", cache_dir=tmp_path)
    assert restarted.get("a") == restarted.get("b") == MISS
    assert not left.exists() and not right.exists()
    restarted.clear()
    assert unrelated.read_bytes() == b"unrelated"


def test_async_writes_coalesce_and_cannot_resurrect_cleared_entries(tmp_path, monkeypatch):
    cache = SolverDiskCache("study", cache_dir=tmp_path)
    other = SolverDiskCache("study", cache_dir=tmp_path)
    entered, release = threading.Event(), threading.Event()
    seal = disk.seal_bytes

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=10)
        return seal(*args, **kwargs)

    monkeypatch.setattr(disk, "seal_bytes", delayed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            cache.put("x", {"rev": 0})
            assert entered.wait(timeout=5)
            assert not cache.flush(timeout=0)
            for rev in range(1, 16):
                cache.put("x", {"rev": rev})
            assert cache.get("x") == ({"rev": 15}, "memory")
            peer_read = pool.submit(other.get, "x")
        finally:
            release.set()
        assert peer_read.result(timeout=5) == ({"rev": 15}, "disk")
        entered.clear()
        release.clear()
        try:
            other.put("x", {"rev": 16}, board_token="token")
            assert entered.wait(timeout=5)
            clear = pool.submit(cache.clear, board_token="token")
        finally:
            release.set()
        assert clear.result(timeout=5) == 1
    assert cache.flush() and other.flush()
    assert other.get("x") == cache.get("x") == MISS
    assert not list((tmp_path / "study").iterdir())


def test_concurrent_scopes_capture_callers_key_in_worker(tmp_path):
    cache = SolverDiskCache("study", max_entries=4, cache_dir=tmp_path)

    def write(i):
        with vault.vault_key_scope((A, B)[i % 2]):
            cache.put(str(i // 2), {"n": i})

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(40)))
    assert cache.flush()
    for suffix, key in enumerate((A, B)):
        with vault.vault_key_scope(key):
            restarted = SolverDiskCache("study", cache_dir=tmp_path)
            for i in range(20):
                assert restarted.get(str(i)) == ({"n": 2 * i + suffix}, "disk")


def test_disk_failure_degrades_to_memory_and_recovers(tmp_path, monkeypatch):
    bad_root = tmp_path / "file"
    bad_root.write_text("not a directory")
    memory = SolverDiskCache("study", cache_dir=bad_root)
    assert not memory.stats()["disk_enabled"]
    memory.put("x", {"z": np.asarray([1.5, 2.5])})
    assert memory.get("x") == ({"z": [1.5, 2.5]}, "memory")

    cache = SolverDiskCache("study", cache_dir=tmp_path)

    def fail(*args):
        raise PermissionError("write denied")

    with monkeypatch.context() as env:
        env.setattr(disk.os, "replace", fail)
        cache.put("x", {"n": 1})
        assert cache.flush() and cache.stats()["write_errors"] == 1
    assert cache.get("x") == ({"n": 1}, "memory")
    assert not list((tmp_path / "study").iterdir())
    cache.put("x", {"n": 2})
    assert cache.flush()
    assert SolverDiskCache("study", cache_dir=tmp_path).get("x") == ({"n": 2}, "disk")


def test_validates_configuration_before_touching_files(tmp_path):
    for namespace in ("", ".", "..", "../outside", "/absolute", "a/b", "a\\b", "C:tmp"):
        with pytest.raises(ValueError):
            SolverDiskCache(namespace, cache_dir=tmp_path)
    for kwargs in ({"ttl_seconds": -1}, {"max_entries": 0}, {"max_disk_entries": 0}):
        with pytest.raises(ValueError):
            SolverDiskCache("study", cache_dir=tmp_path, **kwargs)
    assert not list(tmp_path.iterdir())


def test_warm_memory_hit_skips_json_loads_and_preserves_copy_isolation(tmp_path, monkeypatch):
    cache = SolverDiskCache("fast_hit", cache_dir=tmp_path)
    small = {"vals": [1, 2, 3], "nested": {"k": "v"}}
    deep = {"items": [{"idx": i, "pts": [float(i), float(i + 1)]} for i in range(300)]}

    cache.put("small", small)
    cache.put("deep", deep)
    small["vals"].append(999)
    small["nested"]["k"] = "mutated"
    deep["items"][0]["pts"].append(999.0)

    def fail_json_loads(*args, **kwargs):
        raise AssertionError("SolverDiskCache.get must not call json.loads on warm memory hits")

    monkeypatch.setattr(disk.json, "loads", fail_json_loads)

    got_small, src_small = cache.get("small")
    assert src_small == "memory"
    assert type(got_small) is dict and type(got_small["vals"]) is list
    assert got_small == {"vals": [1, 2, 3], "nested": {"k": "v"}}
    got_small["vals"].clear()
    got_small["nested"]["k"] = "tampered"
    assert cache.get("small") == ({"vals": [1, 2, 3], "nested": {"k": "v"}}, "memory")

    got_deep, src_deep = cache.get("deep")
    assert src_deep == "memory"
    assert type(got_deep) is dict and type(got_deep["items"][0]["pts"]) is list
    assert got_deep["items"][0]["pts"] == [0.0, 1.0]
    got_deep["items"][0]["pts"].append(-1.0)
    got_deep2, src_deep2 = cache.get("deep")
    assert src_deep2 == "memory" and got_deep2["items"][0]["pts"] == [0.0, 1.0]
    assert cache.flush()


def test_has_probe_checks_memory_and_disk_without_decoding_or_renewing_ttl(tmp_path, monkeypatch):
    now = time.time()
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(disk, "time", clock)

    cache = SolverDiskCache("probe", cache_dir=tmp_path, ttl_seconds=60)
    assert cache.has("missing") is False
    cache.put("k1", {"a": [1, 2]})
    assert cache.has("k1") is True
    assert cache.flush()

    reopened = SolverDiskCache("probe", cache_dir=tmp_path, ttl_seconds=60)

    def fail_decode(*args, **kwargs):
        raise AssertionError("has() must not decode payloads or call _read")

    monkeypatch.setattr(disk.json, "loads", fail_decode)
    monkeypatch.setattr(reopened, "_read", fail_decode)

    assert reopened.has("k1") is True
    assert reopened.has("missing") is False
    assert reopened.stats()["hits"] == 0 and reopened.stats()["misses"] == 0

    # Advancing past TTL expires the entry without has() renewing created_at.
    now += 61
    assert cache.has("k1") is False
    assert reopened.has("k1") is False

    disabled = SolverDiskCache("probe_off", cache_dir=tmp_path, ttl_seconds=0)
    assert disabled.has("k1") is False


def test_clear_releases_group_condition_and_uses_disk_index(tmp_path, monkeypatch):
    cache = SolverDiskCache("lock_free_clear", cache_dir=tmp_path)
    with vault.vault_key_scope(A):
        for i in range(4):
            cache.put(f"k-{i}", {"i": i}, geometry_hash=f"g-{i % 2}")
        assert cache.flush()
    with vault.vault_key_scope(B):
        cache.put("hot-b", {"ok": True}, geometry_hash="gb")
        assert cache.flush()

    # 1. Indexed selective clear must not call _read at all.
    orig_read = cache._read
    read_calls = 0

    def counting_read(path, key, *, copy_entry=True):
        nonlocal read_calls
        read_calls += 1
        return orig_read(path, key, copy_entry=copy_entry)

    monkeypatch.setattr(cache, "_read", counting_read)
    with vault.vault_key_scope(A):
        assert cache.clear(geometry_hash="g-0") == 2
    assert read_calls == 0

    # 2. Cold clear (empty disk_index) calls _read WITHOUT holding group.condition.
    with cache._group.condition:
        cache._group.disk_index.clear()

    entered, release = threading.Event(), threading.Event()

    def blocking_read(path, key, *, copy_entry=True):
        entered.set()
        assert release.wait(timeout=5.0)
        return orig_read(path, key, copy_entry=copy_entry)

    monkeypatch.setattr(cache, "_read", blocking_read)
    clear_result: list[int] = []

    def do_clear():
        with vault.vault_key_scope(A):
            clear_result.append(cache.clear(geometry_hash="g-1"))

    t = threading.Thread(target=do_clear, daemon=True)
    t.start()
    try:
        assert entered.wait(timeout=5.0)
        # Concurrent memory hit on vault B must complete immediately while clear is in _read.
        with vault.vault_key_scope(B):
            assert cache.get("hot-b") == ({"ok": True}, "memory")
    finally:
        release.set()
        t.join(timeout=5.0)
    assert not t.is_alive()
    assert clear_result == [2]


def test_concurrent_multi_vault_put_get_clear_never_resurrects_or_corrupts(tmp_path):
    c1 = SolverDiskCache("stress", cache_dir=tmp_path, max_entries=8, max_disk_entries=32)
    c2 = SolverDiskCache("stress", cache_dir=tmp_path, max_entries=8, max_disk_entries=32)
    errors: list[BaseException] = []

    def worker(tid: int) -> None:
        key = A if tid % 2 == 0 else B
        vault_name = "A" if tid % 2 == 0 else "B"
        cache = c1 if tid < 3 else c2
        try:
            with vault.vault_key_scope(key):
                for step in range(25):
                    k = f"k-{step % 6}"
                    cache.put(
                        k,
                        {"vault": vault_name, "step": step, "vals": [step, step + 1]},
                        geometry_hash=f"g-{step % 3}",
                    )
                    got, _ = cache.get(k)
                    if got is not None:
                        assert got["vault"] == vault_name
                        assert got["vals"][1] == got["vals"][0] + 1
                    if step % 7 == 0:
                        cache.clear(geometry_hash=f"g-{step % 3}")
        except BaseException as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(worker, range(6)))
    assert not errors
    assert c1.flush() and c2.flush()

    # Final unconditional clear on vault A must not touch vault B and must leave no A entries.
    with vault.vault_key_scope(B):
        c1.put("keep-b", {"vault": "B"})
        assert c1.flush()
    with vault.vault_key_scope(A):
        c1.clear()
        assert c1.flush()
        for i in range(6):
            assert c1.get(f"k-{i}") == MISS
            assert c2.get(f"k-{i}") == MISS
    with vault.vault_key_scope(B):
        assert c2.get("keep-b") == ({"vault": "B"}, "disk")
