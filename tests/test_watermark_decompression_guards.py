"""Regression tests for zip_guard and PNG decompression limits in watermark tools."""

from __future__ import annotations

import binascii
import io
import struct
import tracemalloc
import zipfile
import zlib
from pathlib import Path

import numpy as np
import pytest

from eprjphys.cli.main import main as cli_main
from eprjphys.core import watermark as wm
from eprjphys.core.zip_guard import (
    ZIP_RATIO_MIN_BYTES,
    ZipByteBudget,
    read_guarded_zip_member,
)
from eprjphys.mcp.routers.watermark import handle_watermark_extract
from eprjphys.mcp.schemas.vcs import WatermarkExtractRequest
from eprjphys.services import vcs_service
from eprjphys.services.vcs_service import run_watermark_embed, run_watermark_extract


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = binascii.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _make_raw_png(ihdr_data: bytes, idat_chunks: list[bytes]) -> bytes:
    parts = [wm.PNG_SIGNATURE, _png_chunk(b"IHDR", ihdr_data)]
    for chunk in idat_chunks:
        parts.append(_png_chunk(b"IDAT", chunk))
    parts.append(_png_chunk(b"IEND", b""))
    return b"".join(parts)


def _spoof_single_member_zip_file_size(zip_bytes: bytes, declared_size: int) -> bytes:
    """Patch uncompressed size (file_size) in local and central headers of a 1-member ZIP."""
    buf = bytearray(zip_bytes)
    lhf_pos = buf.find(b"PK\x03\x04")
    assert lhf_pos != -1
    # Local file header: offset 22..26 is uncompressed size (uint32 LE)
    struct.pack_into("<I", buf, lhf_pos + 22, declared_size)

    cdfh_pos = buf.find(b"PK\x01\x02")
    assert cdfh_pos != -1
    # Central directory file header: offset 24..28 is uncompressed size (uint32 LE)
    struct.pack_into("<I", buf, cdfh_pos + 24, declared_size)
    return bytes(buf)


# ---------------------------------------------------------------------------
# 1. read_guarded_zip_member unit tests
# ---------------------------------------------------------------------------


def test_read_guarded_zip_member_allows_small_compressible_member() -> None:
    """Members under ZIP_RATIO_MIN_BYTES (64 KiB) must remain allowed."""
    buf = io.BytesIO()
    payload = b"\x00" * (ZIP_RATIO_MIN_BYTES - 1024)
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.writestr("tiny.txt", payload)

    budget = ZipByteBudget()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zf:
        info = zf.getinfo("tiny.txt")
        data = read_guarded_zip_member(zf, info, budget)
    assert data == payload
    assert budget.total == len(payload)


def test_read_guarded_zip_member_enforces_member_and_total_caps() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("a.bin", b"A" * 4096)
        zf.writestr("b.bin", b"B" * 4096)

    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zf:
        info_a = zf.getinfo("a.bin")
        info_b = zf.getinfo("b.bin")

        with pytest.raises(ValueError, match="size cap"):
            read_guarded_zip_member(zf, info_a, ZipByteBudget(), max_member_bytes=2048)

        budget = ZipByteBudget()
        assert len(read_guarded_zip_member(zf, info_a, budget, max_total_bytes=6000)) == 4096
        with pytest.raises(ValueError, match="total decompressed size cap"):
            read_guarded_zip_member(zf, info_b, budget, max_total_bytes=6000)


def test_read_guarded_zip_member_rejects_spoofed_file_size_while_streaming() -> None:
    """Streaming loop must enforce member, total, and ratio caps even if info.file_size is spoofed."""

    class _SpoofedStreamZip:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        def open(self, info: zipfile.ZipInfo, mode: str = "r") -> io.BytesIO:
            assert mode == "r"
            return io.BytesIO(self._payload)

    info = zipfile.ZipInfo("spoofed.txt")
    info.compress_type = zipfile.ZIP_DEFLATED
    info.compress_size = 1024
    info.file_size = 64  # Spoofed tiny metadata passes check_zip_member_metadata

    # 1) Exceeds max_member_bytes on actual streamed bytes
    fake_zf = _SpoofedStreamZip(b"x" * (600 * 1024))
    with pytest.raises(ValueError, match="size cap while streaming"):
        read_guarded_zip_member(
            fake_zf,  # type: ignore[arg-type]
            info,
            ZipByteBudget(),
            max_member_bytes=512 * 1024,
            max_compression_ratio=10_000.0,
        )

    # 2) Exceeds compression ratio on actual streamed bytes (600 KiB / 1 KiB = 600x > 100x)
    with pytest.raises(ValueError, match="compression ratio"):
        read_guarded_zip_member(
            fake_zf,  # type: ignore[arg-type]
            info,
            ZipByteBudget(),
            max_member_bytes=2 * 1024 * 1024,
        )

    # 3) Exceeds max_total_bytes on actual streamed bytes
    budget = ZipByteBudget()
    budget.total = 400 * 1024
    with pytest.raises(ValueError, match="total decompressed size cap while streaming"):
        read_guarded_zip_member(
            fake_zf,  # type: ignore[arg-type]
            info,
            budget,
            max_member_bytes=2 * 1024 * 1024,
            max_total_bytes=512 * 1024,
            max_compression_ratio=10_000.0,
        )


# ---------------------------------------------------------------------------
# 2. ZIP bomb proof checks across MCP, service, and CLI entrypoints
# ---------------------------------------------------------------------------


def test_zip_bomb_png_member_rejected_across_entrypoints(tmp_path: Path) -> None:
    """Proof check #1: 16 KiB ZIP containing 16 MiB all-zero bomb.png fails fast."""
    zip_bomb_path = tmp_path / "bomb_png.zip"
    out_zip = tmp_path / "out_bomb.zip"
    with zipfile.ZipFile(
        zip_bomb_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        zf.writestr("bomb.png", b"\x00" * (16 * 1024 * 1024))

    tracemalloc.start()
    try:
        with pytest.raises(ValueError, match="Zip-bomb guard"):
            handle_watermark_extract(WatermarkExtractRequest(src_path=str(zip_bomb_path)))
        with pytest.raises(ValueError, match="Zip-bomb guard"):
            run_watermark_embed(
                src_path=str(zip_bomb_path),
                dst_path=str(out_zip),
                surface="mcp",
                mode="auto",
                validate_dst=False,
            )
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert not out_zip.exists()
    assert peak_bytes < 4 * 1024 * 1024

    # CLI watermark extract also fails cleanly (non-zero exit, no crash/OOM)
    exit_code = cli_main(["watermark", "extract", str(zip_bomb_path)])
    assert exit_code != 0


def test_zip_bomb_txt_member_rejected_across_entrypoints(tmp_path: Path) -> None:
    """High-ratio .txt member under the 8 MiB cap fails fast with ValueError."""
    zip_bomb_path = tmp_path / "bomb_txt.zip"
    out_zip = tmp_path / "out_bomb_txt.zip"
    with zipfile.ZipFile(
        zip_bomb_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        zf.writestr("bomb.txt", b"\x00" * (7 * 1024 * 1024))

    tracemalloc.start()
    try:
        with pytest.raises(ValueError, match="Zip-bomb guard"):
            handle_watermark_extract(WatermarkExtractRequest(src_path=str(zip_bomb_path)))
        with pytest.raises(ValueError, match="Zip-bomb guard"):
            run_watermark_embed(
                src_path=str(zip_bomb_path),
                dst_path=str(out_zip),
                surface="mcp",
                mode="auto",
                validate_dst=False,
            )
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert not out_zip.exists()
    assert peak_bytes < 4 * 1024 * 1024


def test_zip_bomb_txt_member_with_spoofed_file_size_rejected(tmp_path: Path) -> None:
    """Text member with spoofed info.file_size fails fast without inflating the 10 MiB payload."""
    raw_buf = io.BytesIO()
    with zipfile.ZipFile(raw_buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.writestr("bomb.txt", b"\x00" * (10 * 1024 * 1024))
    spoofed_bytes = _spoof_single_member_zip_file_size(raw_buf.getvalue(), 128)
    zip_bomb_path = tmp_path / "spoofed_txt_bomb.zip"
    zip_bomb_path.write_bytes(spoofed_bytes)
    out_zip = tmp_path / "out_spoofed.zip"

    tracemalloc.start()
    try:
        with pytest.raises((ValueError, zipfile.BadZipFile)):
            handle_watermark_extract(WatermarkExtractRequest(src_path=str(zip_bomb_path)))
        with pytest.raises((ValueError, zipfile.BadZipFile)):
            run_watermark_embed(
                src_path=str(zip_bomb_path),
                dst_path=str(out_zip),
                surface="mcp",
                mode="auto",
                validate_dst=False,
            )
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert not out_zip.exists()
    assert peak_bytes < 4 * 1024 * 1024


# ---------------------------------------------------------------------------
# 3. PNG IHDR dimension/pixel limits and bounded IDAT zlib inflation
# ---------------------------------------------------------------------------


def test_png_ihdr_pixel_bomb_proof_check_rejected(tmp_path: Path) -> None:
    """Proof check #2: 32 KiB PNG with IHDR 10000x10000 and 32 MiB all-zero IDAT fails fast."""
    ihdr = struct.pack(">IIBBBBB", 10000, 10000, 8, 0, 0, 0, 0)
    idat = zlib.compress(b"\x00" * (32 * 1024 * 1024), level=9)
    png_bomb_path = tmp_path / "bomb_10000x10000.png"
    png_bomb_path.write_bytes(_make_raw_png(ihdr, [idat]))

    tracemalloc.start()
    try:
        with pytest.raises(ValueError, match="PNG decompression guard"):
            handle_watermark_extract(WatermarkExtractRequest(src_path=str(png_bomb_path)))
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert peak_bytes < 4 * 1024 * 1024


def test_png_ihdr_dimension_limit_rejected() -> None:
    ihdr_wide = struct.pack(">IIBBBBB", wm.MAX_PNG_DIMENSION + 1, 1, 8, 0, 0, 0, 0)
    idat = zlib.compress(b"\x00" * 16, level=1)
    with pytest.raises(ValueError, match="maximum dimension"):
        wm.read_png_rgba(_make_raw_png(ihdr_wide, [idat]))

    ihdr_tall = struct.pack(">IIBBBBB", 1, wm.MAX_PNG_DIMENSION + 1, 8, 0, 0, 0, 0)
    with pytest.raises(ValueError, match="maximum dimension"):
        wm.read_png_rgba(_make_raw_png(ihdr_tall, [idat]))


def test_png_oversized_idat_stream_stops_before_full_inflation(tmp_path: Path) -> None:
    """Small valid IHDR (16x16) with 32 MiB compressed IDAT must fail without inflating 32 MiB."""
    ihdr = struct.pack(">IIBBBBB", 16, 16, 8, 0, 0, 0, 0)
    idat = zlib.compress(b"\x00" * (32 * 1024 * 1024), level=9)
    png_path = tmp_path / "idat_bomb.png"
    png_path.write_bytes(_make_raw_png(ihdr, [idat]))

    tracemalloc.start()
    try:
        with pytest.raises(ValueError, match="PNG decompression guard"):
            handle_watermark_extract(WatermarkExtractRequest(src_path=str(png_path)))
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert peak_bytes < 4 * 1024 * 1024


def test_png_idat_trailing_bytes_rejected_and_multichunk_valid_png_works() -> None:
    # Build a valid 4x4 RGBA PNG split across 3 IDAT chunks
    arr = np.arange(4 * 4 * 4, dtype=np.uint8).reshape(4, 4, 4)
    raw_scanlines = b"".join(b"\x00" + arr[y].tobytes() for y in range(4))
    compressed = zlib.compress(raw_scanlines, level=6)
    ihdr = struct.pack(">IIBBBBB", 4, 4, 8, 6, 0, 0, 0)

    mid1 = len(compressed) // 3
    mid2 = (2 * len(compressed)) // 3
    valid_multi = _make_raw_png(ihdr, [compressed[:mid1], compressed[mid1:mid2], compressed[mid2:]])
    decoded = wm.read_png_rgba(valid_multi)
    np.testing.assert_array_equal(decoded, arr)

    # Trailing bytes inside IDAT after zlib EOF must be rejected
    trailing_in_chunk = _make_raw_png(ihdr, [compressed + b"EXTRA"])
    with pytest.raises(ValueError, match="trailing"):
        wm.read_png_rgba(trailing_in_chunk)

    # Extra non-empty IDAT chunk after zlib EOF must be rejected
    trailing_chunk = _make_raw_png(ihdr, [compressed, b"EXTRA"])
    with pytest.raises(ValueError, match="trailing"):
        wm.read_png_rgba(trailing_chunk)


def test_png_bomb_inside_zip_propagates_value_error(tmp_path: Path) -> None:
    """A PNG bomb stored inside a ZIP archive must propagate ValueError instead of being skipped."""
    ihdr = struct.pack(">IIBBBBB", 10000, 10000, 8, 0, 0, 0, 0)
    idat = zlib.compress(b"\x00" * (32 * 1024 * 1024), level=9)
    png_bomb = _make_raw_png(ihdr, [idat])

    zip_path = tmp_path / "wrapped_png_bomb.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("images/bomb.png", png_bomb)

    with pytest.raises(ValueError, match="PNG decompression guard"):
        handle_watermark_extract(WatermarkExtractRequest(src_path=str(zip_path)))


# ---------------------------------------------------------------------------
# 4. Single-pass ZIP extraction in run_watermark_extract
# ---------------------------------------------------------------------------


def test_run_watermark_extract_parses_zip_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src_zip = tmp_path / "sample.zip"
    dst_zip = tmp_path / "watermarked.zip"
    with zipfile.ZipFile(src_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", '{"name": "demo"}\n')
        zf.writestr("index.js", f'const S = "{wm.EPWM_DIST_SEAL_PLACEHOLDER}";\n')

    payload = wm.build_payload(surface="cli", install_fp="11223344", epoch_minute=12345)
    wm.embed_zip_watermark(src_zip, dst_zip, payload)

    call_count = 0
    orig = vcs_service.extract_zip_watermarks

    def _counting_extract(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return orig(*args, **kwargs)

    monkeypatch.setattr(vcs_service, "extract_zip_watermarks", _counting_extract)

    res = run_watermark_extract(path=dst_zip)
    assert res["ok"] is True
    assert res["found"] is True
    assert res["verified"] is True
    assert "zip_extra" in res["detail"]["layers"]
    assert "seal:index.js" in res["detail"]["layers"]
    assert call_count == 1
