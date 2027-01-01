"""Unit tests for zip_guard binary streaming helpers and all four guarded ZIP readers."""

from __future__ import annotations

import hashlib
import io
import json
import struct
import tracemalloc
import zipfile
from pathlib import Path

import pytest

from eprjphys.core.result_archive import open_result, save_result
from eprjphys.core.zip_guard import (
    ZipBombError,
    ZipByteBudget,
    iter_guarded_zip_chunks,
    iter_guarded_zip_lines,
    read_guarded_zip_member,
)
from eprjphys.orchestration.bridge_workspace import _canonical_upload_digest
from eprjphys.vcs.lifecycle import extract_pcb_document_source
from eprjphys.vcs.store_io import _unpack_directory_zip_bytes

_FIFTY_MIB = 50 * 1024 * 1024
_TEN_MIB = 10 * 1024 * 1024


def _make_deflate_bomb_zip(member_name: str, uncompressed_size: int = _FIFTY_MIB) -> bytes:
    """Create a highly compressible all-zero DEFLATE ZIP archive (~51 KB for 50 MiB)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.writestr(member_name, b"\x00" * uncompressed_size)
    return buf.getvalue()


def _forge_zip_file_size(zip_bytes: bytes, forged_size: int = 16) -> bytes:
    """Patch local file header (+22) and central directory header (+24) uncompressed size."""
    data = bytearray(zip_bytes)
    local_sig = b"PK\x03\x04"
    cd_sig = b"PK\x01\x02"
    pos = 0
    local_patched = 0
    while True:
        idx = data.find(local_sig, pos)
        if idx < 0:
            break
        struct.pack_into("<I", data, idx + 22, forged_size)
        local_patched += 1
        pos = idx + 4
    pos = 0
    cd_patched = 0
    while True:
        idx = data.find(cd_sig, pos)
        if idx < 0:
            break
        struct.pack_into("<I", data, idx + 24, forged_size)
        cd_patched += 1
        pos = idx + 4
    assert local_patched >= 1 and cd_patched >= 1
    return bytes(data)


def _measure_peak_memory(fn) -> tuple[BaseException, int]:
    """Run *fn* expecting a ZipBombError and return (exc, peak_bytes)."""
    tracemalloc.start()
    try:
        with pytest.raises(ZipBombError) as exc_info:
            fn()
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return exc_info.value, peak


def test_zip_bomb_error_subclasses_value_error() -> None:
    assert issubclass(ZipBombError, ValueError)


def test_iter_guarded_zip_chunks_and_read_member_enforce_all_caps() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("a.bin", b"a" * 512)
        zf.writestr("b.bin", b"b" * 512)
        zf.writestr("c.bin", b"c" * 512)
    raw = buf.getvalue()

    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
        budget = ZipByteBudget()
        chunks = list(iter_guarded_zip_chunks(zf, "a.bin", budget, chunk_size=128))
        assert len(chunks) == 4
        assert b"".join(chunks) == b"a" * 512
        assert budget.total == 512
        assert budget.members == 1

        # max_member_bytes enforced on actual streamed bytes
        with pytest.raises(ZipBombError, match="size cap"):
            read_guarded_zip_member(zf, "b.bin", ZipByteBudget(), max_member_bytes=256)

        # max_total_bytes enforced across shared budget
        with pytest.raises(ZipBombError, match="total"):
            read_guarded_zip_member(zf, "b.bin", budget, max_total_bytes=700)

        # max_members enforced across shared budget
        member_budget = ZipByteBudget()
        assert read_guarded_zip_member(zf, "a.bin", member_budget, max_members=2) == b"a" * 512
        assert read_guarded_zip_member(zf, "b.bin", member_budget, max_members=2) == b"b" * 512
        with pytest.raises(ZipBombError, match="member cap"):
            read_guarded_zip_member(zf, "c.bin", member_budget, max_members=2)

        # invalid chunk_size rejected
        with pytest.raises(ValueError, match="chunk_size"):
            list(iter_guarded_zip_chunks(zf, "a.bin", ZipByteBudget(), chunk_size=0))


def test_iter_guarded_zip_lines_remains_backwards_compatible() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("lines.txt", b"first\nsecond\nthird")
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zf:
        budget = ZipByteBudget()
        lines = list(iter_guarded_zip_lines(zf, zf.getinfo("lines.txt"), budget, chunk_size=4))
        assert lines == [b"first", b"second", b"third"]
        assert budget.total == len(b"first\nsecond\nthird")


def test_canonical_upload_digest_rejects_high_ratio_and_forged_bombs() -> None:
    normal_zip = _make_deflate_bomb_zip("PCB/board.epcb2")
    assert len(normal_zip) < 100 * 1024
    forged_zip = _forge_zip_file_size(normal_zip, forged_size=16)

    _, peak_normal = _measure_peak_memory(lambda: _canonical_upload_digest(normal_zip))
    assert peak_normal < _TEN_MIB

    _, peak_forged = _measure_peak_memory(lambda: _canonical_upload_digest(forged_zip))
    assert peak_forged < _TEN_MIB

    # Also verify normalized members (project.json) reject forged bombs
    forged_proj = _forge_zip_file_size(_make_deflate_bomb_zip("project.json"), forged_size=16)
    _, peak_proj = _measure_peak_memory(lambda: _canonical_upload_digest(forged_proj))
    assert peak_proj < _TEN_MIB


def test_canonical_upload_digest_preserves_deterministic_hash() -> None:
    project_json_1 = json.dumps({"name": "demo", "updateTime": 100}).encode("utf-8")
    project_json_2 = json.dumps({"name": "demo", "updateTime": 999}).encode("utf-8")
    pcb_payload = b'{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"pcb1"}|\n'

    def _build(proj_bytes: bytes) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("project.json", proj_bytes)
            zf.writestr("PCB/pcb1.epcb2", pcb_payload)
            zf.writestr("thumbnail/preview.png", b"ignored-thumb")
        return buf.getvalue()

    d1 = _canonical_upload_digest(_build(project_json_1))
    d2 = _canonical_upload_digest(_build(project_json_2))
    assert d1 == d2

    # Verify bit-for-bit compatibility with zip-v1 digest format
    norm_proj = json.dumps({"name": "demo"}, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    expected = hashlib.sha256(b"zip-v1\0")
    for name, payload in [("PCB/pcb1.epcb2", pcb_payload), ("project.json", norm_proj)]:
        name_b = name.encode("utf-8")
        expected.update(len(name_b).to_bytes(4, "big"))
        expected.update(name_b)
        expected.update(len(payload).to_bytes(8, "big"))
        expected.update(payload)
    assert d1 == expected.digest()


def test_unpack_directory_zip_bytes_rejects_bombs_and_cleans_temp_files(tmp_path: Path) -> None:
    normal_zip = _make_deflate_bomb_zip("nested/bomb.bin")
    forged_zip = _forge_zip_file_size(normal_zip, forged_size=16)

    unpack_normal = tmp_path / "normal"
    _, peak_normal = _measure_peak_memory(lambda: _unpack_directory_zip_bytes(normal_zip, unpack_normal))
    assert peak_normal < _TEN_MIB
    assert list(unpack_normal.rglob("*")) == []

    unpack_forged = tmp_path / "forged"
    _, peak_forged = _measure_peak_memory(lambda: _unpack_directory_zip_bytes(forged_zip, unpack_forged))
    assert peak_forged < _TEN_MIB
    # Temp file must be unlinked on failure; zero leftover files on disk
    leftover_files = [p for p in unpack_forged.rglob("*") if p.is_file()]
    assert leftover_files == []

    # Valid archive still unpacks atomically
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("a/hello.txt", b"hello world")
    unpack_ok = tmp_path / "ok"
    written = _unpack_directory_zip_bytes(buf.getvalue(), unpack_ok)
    assert written == len(b"hello world")
    assert (unpack_ok / "a" / "hello.txt").read_bytes() == b"hello world"


def test_open_result_rejects_high_ratio_and_forged_bombs(tmp_path: Path) -> None:
    normal_manifest_path = tmp_path / "normal_manifest.zip"
    normal_manifest_bytes = _make_deflate_bomb_zip("manifest.json")
    normal_manifest_path.write_bytes(normal_manifest_bytes)
    _, peak_normal = _measure_peak_memory(lambda: open_result(normal_manifest_path))
    assert peak_normal < _TEN_MIB

    forged_manifest_path = tmp_path / "forged_manifest.zip"
    forged_manifest_path.write_bytes(_forge_zip_file_size(normal_manifest_bytes, forged_size=16))
    _, peak_forged = _measure_peak_memory(lambda: open_result(forged_manifest_path))
    assert peak_forged < _TEN_MIB

    # Valid result archive still round-trips
    ok_path = tmp_path / "valid_result.zip"
    payload = {"metric": 3.5, "series": [float(i) for i in range(32)]}
    save_result(ok_path, payload)
    assert open_result(ok_path) == payload


def test_extract_pcb_document_source_rejects_high_ratio_and_forged_bombs() -> None:
    normal_epcb = _make_deflate_bomb_zip("PCB/board.epcb2")
    forged_epcb = _forge_zip_file_size(normal_epcb, forged_size=16)

    _, peak_normal = _measure_peak_memory(lambda: extract_pcb_document_source(normal_epcb))
    assert peak_normal < _TEN_MIB

    _, peak_forged = _measure_peak_memory(lambda: extract_pcb_document_source(forged_epcb))
    assert peak_forged < _TEN_MIB

    forged_epru = _forge_zip_file_size(_make_deflate_bomb_zip("board.epru"), forged_size=16)
    _, peak_epru = _measure_peak_memory(lambda: extract_pcb_document_source(forged_epru))
    assert peak_epru < _TEN_MIB

    # Valid .epcb2 archive still extracts cleanly
    valid_text = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"u1"}|\n'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("PCB/u1.epcb2", valid_text)
    assert extract_pcb_document_source(buf.getvalue(), document_uuid="u1") == valid_text
