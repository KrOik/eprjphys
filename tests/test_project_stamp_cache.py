"""Regression tests for the stat-validated per-file stamp cache and single-pass cold load."""

from __future__ import annotations

import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from eprjphys.core import vault_crypto
from eprjphys.core.vault_crypto import VaultDecryptionError, seal_bytes, vault_key_scope
from eprjphys.orchestration import project_cache
from eprjphys.vcs import archive as vcs_archive

FIXTURES = Path(__file__).parent / "fixtures" / "public"


@pytest.fixture(autouse=True)
def _clean_project_cache():
    project_cache.clear_projects()
    yield
    project_cache.clear_projects()


def _copy_eprj3(dst: Path) -> Path:
    shutil.copytree(FIXTURES / "mini_4layer.eprj3", dst)
    return dst


def _copy_epro2(dst: Path) -> Path:
    shutil.copy2(FIXTURES / "mini_2layer.epro2", dst)
    return dst


def _seal_epro2(dst: Path, key: bytes) -> Path:
    raw = (FIXTURES / "mini_2layer.epro2").read_bytes()
    dst.write_bytes(seal_bytes(key, raw, aad=dst.name.encode(), context=b"managed-board"))
    return dst


def test_cold_load_hashes_once_and_warm_hits_skip_hashing_and_decryption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain_epro2 = _copy_epro2(tmp_path / "plain.epro2")
    key = bytes(range(32))
    sealed_epro2 = _seal_epro2(tmp_path / "sealed.epro2", key)
    eprj3_dir = _copy_eprj3(tmp_path / "project.eprj3")

    hash_calls: list[Path] = []
    open_calls: list[int] = []
    real_hash = vcs_archive.compute_file_sha256
    real_open_bytes = vault_crypto.open_bytes

    def counting_hash(path, *, vault_key=None):
        hash_calls.append(Path(path).resolve())
        return real_hash(path, vault_key=vault_key)

    def counting_open_bytes(k, blob, *, aad=b"", context=b"default"):
        open_calls.append(len(blob))
        return real_open_bytes(k, blob, aad=aad, context=context)

    monkeypatch.setattr(vcs_archive, "compute_file_sha256", counting_hash)
    monkeypatch.setattr(vault_crypto, "open_bytes", counting_open_bytes)
    monkeypatch.setattr(project_cache, "_is_windows", lambda: False)

    # 1. Plain .epro2: cold read_project + require_single + board hashes once; warm hits hash 0 times.
    proj = project_cache.read_project(plain_epro2)
    proj.require_single()
    _ = proj.board
    assert len(hash_calls) == 1
    assert len(open_calls) == 0

    hash_calls.clear()
    for _ in range(5):
        warm = project_cache.read_project(plain_epro2)
        assert warm is proj
    assert hash_calls == []
    assert open_calls == []

    # 2. EPV1-sealed .epro2: cold load hashes/decrypts once during stamping; warm hits do 0 hashes/decrypts.
    with vault_key_scope(key):
        sealed_proj = project_cache.read_project(sealed_epro2)
        sealed_proj.require_single()
        _ = sealed_proj.board
        assert len(hash_calls) == 1

        hash_calls.clear()
        open_calls.clear()
        for _ in range(5):
            warm_sealed = project_cache.read_project(sealed_epro2)
            assert warm_sealed is sealed_proj
        assert hash_calls == []
        assert open_calls == []

    # 3. Multi-file .eprj3 directory: cold load hashes each tracked source file once; warm hits do 0 hashes.
    expected_sources = sorted(
        f.resolve()
        for f in eprj3_dir.rglob("*")
        if f.is_file()
        and (f.suffix.lower() in project_cache._PROJECT_FILES or f.name.lower() == "project.json")
    )
    assert len(expected_sources) >= 2

    dir_proj = project_cache.read_project(eprj3_dir)
    dir_proj.require_single()
    _ = dir_proj.board
    assert sorted(hash_calls) == expected_sources

    hash_calls.clear()
    for _ in range(5):
        warm_dir = project_cache.read_project(eprj3_dir)
        assert warm_dir is dir_proj
    assert hash_calls == []


@pytest.mark.skipif(
    os.name == "nt",
    reason="POSIX st_ctime_ns invalidates preserved-mtime writes; Windows disables plain-file caching",
)
def test_single_file_edit_in_eprj3_rehashes_only_modified_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(project_cache, "_is_windows", lambda: False)
    eprj3_dir = _copy_eprj3(tmp_path / "edit.eprj3")
    first = project_cache.read_project(eprj3_dir)
    _ = first.board

    hash_calls: list[Path] = []
    real_hash = vcs_archive.compute_file_sha256

    def counting_hash(path, *, vault_key=None):
        hash_calls.append(Path(path).resolve())
        return real_hash(path, vault_key=vault_key)

    monkeypatch.setattr(vcs_archive, "compute_file_sha256", counting_hash)

    pcb = eprj3_dir / "PCB" / "board.epcb2"
    old_stat = pcb.stat()
    raw = pcb.read_bytes()
    updated = raw.replace(b"mini_4layer", b"edit_4layer")
    assert updated != raw and len(updated) == len(raw)
    pcb.write_bytes(updated)
    os.utime(pcb, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))

    second = project_cache.read_project(eprj3_dir)
    assert second is not first
    assert second.stamp != first.stamp
    assert hash_calls == [pcb.resolve()]


def test_mid_read_modification_raises_value_error_in_documents_and_confirm_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Mid-read modification during pcb_documents()
    eprj3_docs = _copy_eprj3(tmp_path / "toctou_docs.eprj3")
    pcb_docs = eprj3_docs / "PCB" / "board.epcb2"
    real_pcb_documents = project_cache.pcb_documents
    mutated_docs = False

    def mutating_pcb_documents(path):
        nonlocal mutated_docs
        docs = real_pcb_documents(path)
        if not mutated_docs:
            mutated_docs = True
            pcb_docs.write_bytes(pcb_docs.read_bytes() + b"\n")
        return docs

    monkeypatch.setattr(project_cache, "pcb_documents", mutating_pcb_documents)
    proj_docs = project_cache.read_project(eprj3_docs)
    with pytest.raises(ValueError, match="Project changed during board discovery"):
        _ = proj_docs.documents

    # 2. Mid-read modification during load_board()
    monkeypatch.setattr(project_cache, "pcb_documents", real_pcb_documents)
    eprj3_board = _copy_eprj3(tmp_path / "toctou_board.eprj3")
    pcb_board = eprj3_board / "PCB" / "board.epcb2"
    real_load_board = project_cache.load_board
    mutated_board = False

    def mutating_load_board(path):
        nonlocal mutated_board
        board = real_load_board(path)
        if not mutated_board:
            mutated_board = True
            pcb_board.write_bytes(pcb_board.read_bytes() + b"\n")
        return board

    monkeypatch.setattr(project_cache, "load_board", mutating_load_board)
    proj_board = project_cache.read_project(eprj3_board)
    with pytest.raises(ValueError, match="Project changed while reading"):
        _ = proj_board.board


def test_clear_projects_empties_file_stamp_cache_and_preserves_cache_info_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected_keys = {
        "snapshots",
        "directories",
        "measurement_hits",
        "measurement_misses",
        "measurement_evictions",
        "measurement_compressed",
        "measurement_oversize",
        "dc_port_hits",
        "dc_port_misses",
        "dc_port_evictions",
    }
    assert set(project_cache.cache_info().keys()) == expected_keys

    plain_epro2 = _copy_epro2(tmp_path / "clear.epro2")
    hash_calls: list[Path] = []
    real_hash = vcs_archive.compute_file_sha256

    def counting_hash(path, *, vault_key=None):
        hash_calls.append(Path(path).resolve())
        return real_hash(path, vault_key=vault_key)

    monkeypatch.setattr(vcs_archive, "compute_file_sha256", counting_hash)
    monkeypatch.setattr(project_cache, "_is_windows", lambda: False)

    project_cache.read_project(plain_epro2)
    assert len(hash_calls) == 1
    assert len(project_cache._FILE_STAMPS) == 1

    project_cache.clear_projects()
    assert len(project_cache._FILE_STAMPS) == 0
    assert set(project_cache.cache_info().keys()) == expected_keys

    project_cache.read_project(plain_epro2)
    assert len(hash_calls) == 2


def test_windows_fast_path_for_sealed_and_fallback_for_unsealed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain_epro2 = _copy_epro2(tmp_path / "win_plain.epro2")
    key = bytes(range(32))
    sealed_epro2 = _seal_epro2(tmp_path / "win_sealed.epro2", key)

    hash_calls: list[Path] = []
    open_calls: list[int] = []
    real_hash = vcs_archive.compute_file_sha256
    real_open_bytes = vault_crypto.open_bytes

    def counting_hash(path, *, vault_key=None):
        hash_calls.append(Path(path).resolve())
        return real_hash(path, vault_key=vault_key)

    def counting_open_bytes(k, blob, *, aad=b"", context=b"default"):
        open_calls.append(len(blob))
        return real_open_bytes(k, blob, aad=aad, context=context)

    monkeypatch.setattr(vcs_archive, "compute_file_sha256", counting_hash)
    monkeypatch.setattr(vault_crypto, "open_bytes", counting_open_bytes)
    monkeypatch.setattr(project_cache, "_is_windows", lambda: True)

    # Unsealed file on Windows must always fall back to full hashing.
    first_plain = project_cache._source_stamp(plain_epro2)
    second_plain = project_cache._source_stamp(plain_epro2)
    assert first_plain == second_plain
    assert len(hash_calls) == 2

    # Sealed file on Windows uses (st_size, st_mtime_ns, 60-byte EPV1 header) fast path.
    hash_calls.clear()
    open_calls.clear()
    with vault_key_scope(key):
        first_sealed = project_cache._source_stamp(sealed_epro2)
        assert len(hash_calls) == 1
        assert len(open_calls) == 1

        # Warm hit: no re-hash and no full decryption.
        assert project_cache._source_stamp(sealed_epro2) == first_sealed
        assert len(hash_calls) == 1
        assert len(open_calls) == 1

        # Re-seal identical plaintext with preserved mtime: new nonce/tag triggers re-hash, same stamp.
        old_stat = sealed_epro2.stat()
        raw = (FIXTURES / "mini_2layer.epro2").read_bytes()
        sealed_epro2.write_bytes(
            seal_bytes(key, raw, aad=sealed_epro2.name.encode(), context=b"managed-board")
        )
        os.utime(sealed_epro2, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
        assert project_cache._source_stamp(sealed_epro2) == first_sealed
        assert len(hash_calls) == 2

        # Re-seal modified plaintext of identical length with preserved mtime: invalidates stamp.
        modified = raw[:-1] + bytes([raw[-1] ^ 0xFF])
        sealed_epro2.write_bytes(
            seal_bytes(key, modified, aad=sealed_epro2.name.encode(), context=b"managed-board")
        )
        os.utime(sealed_epro2, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
        assert project_cache._source_stamp(sealed_epro2) != first_sealed
        assert len(hash_calls) == 3

        # Truncation still raises VaultDecryptionError.
        sealed_epro2.write_bytes(sealed_epro2.read_bytes()[:-1])
        with pytest.raises(VaultDecryptionError):
            project_cache._source_stamp(sealed_epro2)


def test_vault_key_fingerprint_isolates_file_stamp_cache(tmp_path: Path) -> None:
    key_a = bytes(range(32))
    key_b = bytes(reversed(range(32)))
    sealed = _seal_epro2(tmp_path / "scoped.epro2", key_a)

    with vault_key_scope(key_a):
        stamp_a = project_cache._source_stamp(sealed)
        assert len(stamp_a) == 32

    with vault_key_scope(key_b), pytest.raises(VaultDecryptionError):
        project_cache._source_stamp(sealed)


def test_file_stamp_cache_is_bounded_with_lru_eviction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(project_cache, "_is_windows", lambda: False)
    limit = project_cache._MAX_FILE_STAMPS
    files = []
    for idx in range(limit + 8):
        p = tmp_path / f"f_{idx:03d}.epcb2"
        p.write_bytes(f"payload-{idx}".encode())
        files.append(p)
        project_cache._source_stamp(p)

    assert len(project_cache._FILE_STAMPS) == limit
    cached_paths = {key[0] for key in project_cache._FILE_STAMPS}
    assert os.path.realpath(files[0]) not in cached_paths
    assert os.path.realpath(files[-1]) in cached_paths


def test_concurrent_read_project_is_thread_safe(tmp_path: Path) -> None:
    plain_epro2 = _copy_epro2(tmp_path / "concurrent.epro2")

    def worker(_):
        proj = project_cache.read_project(plain_epro2)
        proj.require_single()
        return proj.stamp

    with ThreadPoolExecutor(max_workers=8) as pool:
        stamps = list(pool.map(worker, range(32)))

    assert len(set(stamps)) == 1
