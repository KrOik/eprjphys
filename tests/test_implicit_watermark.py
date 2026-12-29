"""Comprehensive test suite for EprjPhys EPWM v1 implicit blind watermarking (`core/watermark.py`).

Covers:
- 128-bit authenticated `EPWM v1` frame, keyed HMAC-SHA256, and Hamming(12,8) ECC recovery.
- Pure stdlib `zlib`+`struct` PNG codec across all 5 RFC 2083 scanline filters and color types.
- Screenshot-resilient `128x128` periodic blind watermark under arbitrary crops, DPI scaling
  (`1.0x`, `1.25x`, `1.5x`, `1.75x`, `2.0x`), brightness/contrast/noise perturbations,
  dense PCB/text canvases, and CSS `source-over` alpha overlay compositing.
- Frontend JS spec parity (`build_frontend_watermark_spec`, zero external URLs, exact nibble delta).
- Image 1-level Haar DWT + 4x4 DCT-II + SVD QIM blind watermark (PSNR > 42 dB, real `logo.png`).
- Zero-width Unicode Variation Selectors text, Markdown, CSV, and clipboard substring extraction.
- Structured JSON, SARIF 2.1.0, JUnit XML, offline HTML, and dual-layer ZIP/`.eext` archives.
- Unified `extract_watermark` / `weave_file_watermark` auto-detection and zero false positives.
"""

from __future__ import annotations

import ast
import base64
import binascii
import csv
import io
import json
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from eprjphys.core import watermark as wm

REPO_ROOT = Path(__file__).resolve().parents[1]
LOGO_PNG_PATH = REPO_ROOT / "jlc-extension" / "images" / "logo.png"
WATERMARK_SRC_PATH = REPO_ROOT / "src" / "eprjphys" / "core" / "watermark.py"


# ---------------------------------------------------------------------------
# Test image & PNG helpers (pure stdlib + NumPy, zero PIL/cv2/scipy)
# ---------------------------------------------------------------------------


def _resize_rgba_bilinear(rgba: np.ndarray, scale: float) -> np.ndarray:
    h, w, _ = rgba.shape
    new_h = max(1, int(round(h * scale)))
    new_w = max(1, int(round(w * scale)))
    ys = np.clip(np.arange(new_h, dtype=np.float32) / float(scale), 0.0, h - 1.0)
    xs = np.clip(np.arange(new_w, dtype=np.float32) / float(scale), 0.0, w - 1.0)
    y0 = np.floor(ys).astype(np.int32)
    x0 = np.floor(xs).astype(np.int32)
    y1 = np.minimum(y0 + 1, h - 1)
    x1 = np.minimum(x0 + 1, w - 1)
    wy = (ys - y0)[:, None, None]
    wx = (xs - x0)[None, :, None]
    f = rgba.astype(np.float32)
    top = f[y0[:, None], x0[None, :]] * (1.0 - wx) + f[y0[:, None], x1[None, :]] * wx
    bot = f[y1[:, None], x0[None, :]] * (1.0 - wx) + f[y1[:, None], x1[None, :]] * wx
    return np.clip(np.rint(top * (1.0 - wy) + bot * wy), 0, 255).astype(np.uint8)


def _make_heatmap_ui_rgba(height: int = 440, width: int = 560) -> np.ndarray:
    yy, xx = np.mgrid[0:height, 0:width]
    img = np.zeros((height, width, 4), dtype=np.uint8)
    r = (
        42.0
        + 175.0 * np.exp(-((xx - 230) ** 2 + (yy - 170) ** 2) / (2.0 * 85.0**2))
        + 28.0 * (xx / width)
    )
    g = (
        52.0
        + 135.0 * np.exp(-((xx - 380) ** 2 + (yy - 290) ** 2) / (2.0 * 100.0**2))
        + 20.0 * (yy / height)
    )
    b = 72.0 + 108.0 * (1.0 - xx / width)
    img[:, :, 0] = np.clip(r, 0, 255).astype(np.uint8)
    img[:, :, 1] = np.clip(g, 0, 255).astype(np.uint8)
    img[:, :, 2] = np.clip(b, 0, 255).astype(np.uint8)
    img[:, :, 3] = 255
    # Synthetic UI chrome: dark header, sidebar, divider lines, subtle grid
    img[:40, :, :3] = [28, 32, 38]
    img[40, :, :3] = [92, 98, 112]
    img[:, :120, :3] = [34, 38, 46]
    img[:, 120, :3] = [102, 110, 124]
    for gy in range(80, height, 44):
        img[gy, 121:, :3] = np.clip(img[gy, 121:, :3].astype(np.int16) + 28, 0, 255).astype(
            np.uint8
        )
    return img


def _make_dense_pcb_rgba(height: int = 380, width: int = 480) -> np.ndarray:
    rng = np.random.default_rng(123)
    pcb = np.full((height, width, 4), (18, 24, 32, 255), dtype=np.uint8)
    for y in range(10, height, 12):
        pcb[y : y + 2, 20 : width - 20, :3] = [180, 95, 45]
    for x in range(15, width, 18):
        pcb[20 : height - 20, x : x + 2, :3] = [60, 145, 205]
    for r in range(30, height - 30, 22):
        for c in range(30, width - 30, 8):
            if rng.random() < 0.45:
                pcb[r : r + 7, c : c + 4, :3] = [225, 230, 238]
    return pcb


def _encode_png_with_filter(
    samples: np.ndarray,
    *,
    color_type: int,
    filter_type: int,
    palette: bytes | None = None,
    trns: bytes | None = None,
) -> bytes:
    """Build a raw PNG byte stream with a specific RFC 2083 filter type (0..4) for testing."""
    height, width = samples.shape[:2]
    channels = 1 if samples.ndim == 2 else samples.shape[2]
    bpp = channels
    rows = samples.reshape(height, width * channels)

    def _paeth(a: int, b: int, c: int) -> int:
        p = a + b - c
        pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
        if pa <= pb and pa <= pc:
            return a
        if pb <= pc:
            return b
        return c

    raw = bytearray()
    prev = bytes(width * bpp)
    for y in range(height):
        cur = rows[y].tobytes()
        raw.append(filter_type)
        if filter_type == 0:
            raw.extend(cur)
        elif filter_type == 1:
            for i in range(len(cur)):
                left = cur[i - bpp] if i >= bpp else 0
                raw.append((cur[i] - left) & 0xFF)
        elif filter_type == 2:
            for i in range(len(cur)):
                raw.append((cur[i] - prev[i]) & 0xFF)
        elif filter_type == 3:
            for i in range(len(cur)):
                left = cur[i - bpp] if i >= bpp else 0
                raw.append((cur[i] - ((left + prev[i]) >> 1)) & 0xFF)
        elif filter_type == 4:
            for i in range(len(cur)):
                left = cur[i - bpp] if i >= bpp else 0
                up = prev[i]
                up_left = prev[i - bpp] if i >= bpp else 0
                raw.append((cur[i] - _paeth(left, up, up_left)) & 0xFF)
        else:
            raise ValueError(filter_type)
        prev = cur

    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = binascii.crc32(payload, binascii.crc32(ctype)) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    chunks = [
        wm.PNG_SIGNATURE,
        _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)),
    ]
    if palette is not None:
        chunks.append(_chunk(b"PLTE", palette))
    if trns is not None:
        chunks.append(_chunk(b"tRNS", trns))
    chunks.append(_chunk(b"IDAT", zlib.compress(bytes(raw))))
    chunks.append(_chunk(b"IEND", b""))
    return b"".join(chunks)


# ---------------------------------------------------------------------------
# 1. Payload frame, HMAC authentication & Hamming(12,8) ECC tests
# ---------------------------------------------------------------------------


def test_payload_frame_roundtrip_and_hmac(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(wm.DEFAULT_WATERMARK_KEY_ENV, raising=False)
    for surface in wm.SURFACE_CODES:
        for carrier in wm.CARRIER_CODES:
            p = wm.build_payload(
                surface=surface,
                carrier=carrier,
                install_fp="A1B2C3D4",
                build_fp="0F1E2D",
                epoch_minute=512345,
            )
            raw = wm.encode_payload_bytes(p)
            assert len(raw) == 16
            assert raw[0] == 0xE1
            decoded = wm.decode_payload_bytes(raw)
            assert decoded == p
            assert decoded is not None and decoded.mac_valid is True

    # Key mismatch rejects when require_valid_mac=True and flags mac_valid=False otherwise.
    sample = wm.build_payload(
        surface="cli",
        carrier="struct_seal",
        install_fp="deadbeef",
        build_stamp="0.1.0+abc123+202604011200",
        channel="beta",
        epoch_minute=12345,
    )
    raw_k1 = wm.encode_payload_bytes(sample, key="secret-alpha")
    assert wm.decode_payload_bytes(raw_k1, key="secret-alpha") == sample
    assert wm.decode_payload_bytes(raw_k1, key="secret-beta") is None
    unverified = wm.decode_payload_bytes(raw_k1, key="secret-beta", require_valid_mac=False)
    assert unverified is not None
    assert unverified.mac_valid is False
    assert unverified.install_fp == "deadbeef"

    # Environment key resolution
    monkeypatch.setenv(wm.DEFAULT_WATERMARK_KEY_ENV, "env-secret-key-99")
    raw_env = wm.encode_payload_bytes(sample)
    assert wm.decode_payload_bytes(raw_env, key="env-secret-key-99") == sample
    assert wm.decode_payload_bytes(raw_env, key="wrong-key") is None

    # Single-bit tamper detection across all 128 frame bits
    for bit_idx in range(128):
        tampered = bytearray(raw_k1)
        tampered[bit_idx // 8] ^= 1 << (7 - (bit_idx % 8))
        assert wm.decode_payload_bytes(bytes(tampered), key="secret-alpha") is None


def test_hamming12_8_ecc_corrects_one_bit_error_per_byte() -> None:
    payload = wm.build_payload(
        surface="mcp",
        carrier="screen_tile",
        install_fp="1234abcd",
        build_fp="fedcba",
        epoch_minute=987654,
    )
    bits = wm.encode_payload_ecc_bits(payload)
    assert len(bits) == 192
    assert wm.decode_payload_ecc_bits(bits) == payload

    # Flip 1 bit in EVERY single 12-bit Hamming block simultaneously (16 bit flips total!).
    corrupted = list(bits)
    for byte_idx in range(16):
        flip_pos = byte_idx * 12 + (byte_idx % 12)
        corrupted[flip_pos] ^= 1
    assert wm.decode_payload_ecc_bits(corrupted) == payload

    # Epoch minute helper check
    dt = datetime(2026, 1, 2, 1, 30, tzinfo=UTC)
    assert wm.current_epoch_minute(dt) == 24 * 60 + 90


def test_compact_seal_roundtrip_and_rejection() -> None:
    payload = wm.build_payload(
        surface="ci",
        carrier="struct_seal",
        install_fp="cafebabe",
        build_fp="010203",
        epoch_minute=777,
    )
    seal = wm.encode_payload_seal(payload)
    assert seal.startswith("epwm1.")
    assert len(seal) == 28
    assert wm.decode_payload_seal(seal) == payload
    assert wm.decode_payload_seal(seal[:-1] + ("A" if seal[-1] != "A" else "B")) is None
    assert wm.decode_payload_seal("not-a-seal") is None


# ---------------------------------------------------------------------------
# 2. Pure stdlib PNG codec tests (all 5 scanline filters & color types)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("filter_type", [0, 1, 2, 3, 4])
def test_png_codec_all_five_filters_rgba_and_rgb(filter_type: int) -> None:
    rng = np.random.default_rng(100 + filter_type)
    rgba = rng.integers(0, 256, size=(29, 37, 4), dtype=np.uint8)
    png_rgba = _encode_png_with_filter(rgba, color_type=6, filter_type=filter_type)
    np.testing.assert_array_equal(wm.read_png_rgba(png_rgba), rgba)

    rgb = rgba[:, :, :3]
    png_rgb = _encode_png_with_filter(rgb, color_type=2, filter_type=filter_type)
    decoded_rgb = wm.read_png_rgba(png_rgb)
    np.testing.assert_array_equal(decoded_rgb[:, :, :3], rgb)
    assert np.all(decoded_rgb[:, :, 3] == 255)


def test_png_codec_grayscale_palette_and_roundtrip_writer() -> None:
    rng = np.random.default_rng(42)
    gray = rng.integers(0, 256, size=(16, 20), dtype=np.uint8)
    png_gray = _encode_png_with_filter(gray, color_type=0, filter_type=4)
    decoded_g = wm.read_png_rgba(png_gray)
    np.testing.assert_array_equal(decoded_g[:, :, 0], gray)
    np.testing.assert_array_equal(decoded_g[:, :, 1], gray)
    np.testing.assert_array_equal(decoded_g[:, :, 2], gray)
    assert np.all(decoded_g[:, :, 3] == 255)

    # Indexed palette with tRNS alpha
    pal = bytes([10, 20, 30, 200, 150, 100, 255, 0, 128])
    trns = bytes([0, 128, 255])
    idx = np.array([[0, 1, 2, 1], [2, 0, 1, 2]], dtype=np.uint8)
    png_pal = _encode_png_with_filter(idx, color_type=3, filter_type=0, palette=pal, trns=trns)
    dec_pal = wm.read_png_rgba(png_pal)
    assert tuple(dec_pal[0, 0]) == (10, 20, 30, 0)
    assert tuple(dec_pal[0, 1]) == (200, 150, 100, 128)
    assert tuple(dec_pal[0, 2]) == (255, 0, 128, 255)

    # Writer round-trip
    sample = rng.integers(0, 256, size=(33, 41, 4), dtype=np.uint8)
    encoded = wm.write_png_rgba(sample)
    assert encoded.startswith(wm.PNG_SIGNATURE)
    np.testing.assert_array_equal(wm.read_png_rgba(encoded), sample)

    # Real repo asset logo.png
    if LOGO_PNG_PATH.is_file():
        logo = wm.read_png_rgba(LOGO_PNG_PATH)
        assert logo.ndim == 3 and logo.shape[2] == 4
        assert logo.shape[0] == logo.shape[1] and logo.shape[0] >= 128

    with pytest.raises(ValueError):
        wm.read_png_rgba(b"not a png")


# ---------------------------------------------------------------------------
# 3. Screenshot-resilient periodic 128x128 blind watermark tests
# ---------------------------------------------------------------------------


def test_screen_watermark_psnr_and_arbitrary_cropped_scaled_screenshots() -> None:
    host = _make_heatmap_ui_rgba(440, 560)
    payload = wm.build_payload(
        surface="ext_ui",
        carrier="screen_tile",
        install_fp="89abcdef",
        build_fp="01a2b3",
        epoch_minute=314159,
    )

    tile = wm.generate_screen_tile_delta(payload)
    assert tile.shape == (128, 128)
    assert tile.dtype == np.int8
    assert int(tile.min()) >= -3 and int(tile.max()) <= 3
    assert abs(float(tile.mean())) < 0.25

    watermarked = wm.embed_screen_tile_rgba(host, payload, offset_x=17, offset_y=29)
    psnr = wm.compute_psnr(host, watermarked)
    assert psnr > 44.0, f"Expected PSNR > 44 dB, got {psnr:.2f} dB"

    # Full-frame and PNG round-trip extraction
    assert wm.extract_screen_watermark(wm.write_png_rgba(watermarked)) == payload
    assert wm.extract_watermark(wm.write_png_rgba(watermarked)) == payload

    # Arbitrary 220x180 random crops + DPI scales (1.0x, 1.25x, 1.5x, 1.75x, 2.0x)
    rng = np.random.default_rng(2026)
    for scale in (1.0, 1.25, 1.5, 1.75, 2.0):
        y0 = int(rng.integers(5, host.shape[0] - 185))
        x0 = int(rng.integers(5, host.shape[1] - 225))
        crop = watermarked[y0 : y0 + 180, x0 : x0 + 220]
        scaled_crop = _resize_rgba_bilinear(crop, scale) if scale != 1.0 else crop
        assert wm.extract_screen_watermark(scaled_crop) == payload

        # Also simulate OS DPI scaling full window FIRST, then user cropping 220x180 region
        scaled_full = _resize_rgba_bilinear(watermarked, scale) if scale != 1.0 else watermarked
        sy0 = int(rng.integers(10, scaled_full.shape[0] - 190))
        sx0 = int(rng.integers(10, scaled_full.shape[1] - 230))
        post_crop = scaled_full[sy0 : sy0 + 180, sx0 : sx0 + 220]
        assert wm.extract_screen_watermark(post_crop) == payload

    # Wrong key fails HMAC authentication
    assert wm.extract_screen_watermark(watermarked, key="different-secret") is None


def test_screen_watermark_dense_pcb_brightness_contrast_and_noise() -> None:
    pcb = _make_dense_pcb_rgba(380, 480)
    payload = wm.build_payload(
        surface="visual_diff",
        carrier="screen_tile",
        install_fp="deadbeef",
        build_fp="cafe01",
        epoch_minute=100200,
    )
    wm_pcb = wm.embed_screen_tile_rgba(pcb, payload)
    assert wm.compute_psnr(pcb, wm_pcb) > 44.0

    crop = wm_pcb[53:233, 77:297]
    assert wm.extract_screen_watermark(crop) == payload

    # Brightness + contrast shift
    shifted = np.clip(crop.astype(np.float32) * 0.92 + 12.0, 0, 255).astype(np.uint8)
    shifted[:, :, 3] = 255
    assert wm.extract_screen_watermark(shifted) == payload

    # Mild additive Gaussian noise
    rng = np.random.default_rng(77)
    noisy = np.clip(crop.astype(np.float32) + rng.normal(0.0, 1.0, crop.shape), 0, 255).astype(
        np.uint8
    )
    noisy[:, :, 3] = 255
    assert wm.extract_screen_watermark(noisy) == payload

    # Scaled dense PCB screenshot crops (1.25x, 1.5x, 1.75x, 2.0x)
    for scale in (1.25, 1.5, 1.75, 2.0):
        scaled = _resize_rgba_bilinear(wm_pcb, scale)
        sub = scaled[41:301, 59:359]
        assert wm.extract_screen_watermark(sub) == payload


def test_frontend_watermark_spec_parity_and_css_overlay_compositing() -> None:
    payload = wm.build_payload(
        surface="ext_ui",
        install_fp="feedface",
        build_fp="abcdef",
        epoch_minute=44444,
    )
    spec = wm.build_frontend_watermark_spec(payload)
    serialized = json.dumps(spec)
    assert "http://" not in serialized and "https://" not in serialized
    assert spec["tile_size"] == 128
    assert len(spec["tile_bits"]) == 192
    assert spec["overlay_data_uri"].startswith("data:image/png;base64,")

    # Packed 4-bit nibble delta matches generate_screen_tile_delta bit-for-bit
    unpacked = wm.unpack_frontend_tile_delta(spec["tile_delta_nibble_b64"])
    expected_delta = wm.generate_screen_tile_delta(payload)
    np.testing.assert_array_equal(unpacked, expected_delta)

    # Zero-width token & seal decode cleanly
    assert wm.extract_text_watermark("Report" + spec["zero_width_token"]) == payload.with_carrier(
        "unicode_zw"
    )
    assert wm.decode_payload_seal(spec["seal"]) == payload.with_carrier("struct_seal")

    # Simulate CSS `source-over` tiled overlay compositing over dark, mid, light & heatmap UIs
    overlay = wm.read_png_rgba(base64.b64decode(spec["overlay_png_base64"]))
    assert overlay.shape == (128, 128, 4)

    backgrounds = [
        np.full((280, 300, 4), (30, 34, 42, 255), dtype=np.uint8),
        np.full((280, 300, 4), (128, 128, 128, 255), dtype=np.uint8),
        np.full((280, 300, 4), (242, 244, 247, 255), dtype=np.uint8),
        _make_heatmap_ui_rgba(280, 300),
    ]
    for base in backgrounds:
        h, w = base.shape[:2]
        ov = overlay[np.ix_(np.arange(h) % 128, np.arange(w) % 128)].astype(np.float32)
        alpha = ov[:, :, 3:4] / 255.0
        comp = base.copy()
        comp[:, :, :3] = np.clip(
            np.rint(base[:, :, :3].astype(np.float32) * (1.0 - alpha) + ov[:, :, :3] * alpha),
            0,
            255,
        ).astype(np.uint8)
        cropped = comp[23:203, 31:251]
        assert wm.extract_screen_watermark(cropped) == payload.with_carrier("screen_tile")


def test_zero_false_positives_on_unwatermarked_images() -> None:
    rng = np.random.default_rng(999)
    yy, xx = np.mgrid[0:256, 0:256]
    gradient = np.stack([xx, yy, ((xx + yy) // 2), np.full_like(xx, 255)], axis=2).astype(np.uint8)
    checker = np.full((256, 256, 4), 255, dtype=np.uint8)
    checker[:, :, :3] = (((xx // 8 + yy // 8) % 2) * 200 + 20)[:, :, None].astype(np.uint8)
    random_noise = rng.integers(0, 256, size=(256, 256, 4), dtype=np.uint8)
    random_noise[:, :, 3] = 255

    samples = [
        _make_heatmap_ui_rgba(300, 320),
        _make_dense_pcb_rgba(300, 320),
        gradient,
        checker,
        random_noise,
    ]
    if LOGO_PNG_PATH.is_file():
        samples.append(wm.read_png_rgba(LOGO_PNG_PATH))

    for arr in samples:
        assert wm.extract_screen_watermark(arr) is None
        assert wm.extract_dwt_dct_svd(arr) is None
        assert wm.extract_watermark(arr) is None


# ---------------------------------------------------------------------------
# 4. Image DWT-DCT-SVD blind watermark tests
# ---------------------------------------------------------------------------


def test_dwt_dct_svd_blind_watermark_heatmap_edge_cases_and_logo() -> None:
    payload = wm.build_payload(
        surface="release_dist",
        carrier="dwt_dct_svd",
        install_fp="00112233",
        build_fp="445566",
        epoch_minute=654321,
    )

    heatmap = _make_heatmap_ui_rgba(256, 256)
    wm_hm = wm.embed_dwt_dct_svd_rgba(heatmap, payload)
    assert wm.compute_psnr(heatmap, wm_hm) > 42.0
    assert wm.extract_dwt_dct_svd(wm.write_png_rgba(wm_hm)) == payload
    assert wm.extract_dwt_dct_svd(wm_hm, key="wrong-key") is None

    # Real repo `jlc-extension/images/logo.png` (128x128 RGBA with transparent border)
    assert LOGO_PNG_PATH.is_file()
    logo = wm.read_png_rgba(LOGO_PNG_PATH)
    wm_logo = wm.embed_dwt_dct_svd_rgba(logo, payload)
    assert wm.compute_psnr(logo, wm_logo) > 42.0
    np.testing.assert_array_equal(wm_logo[:, :, 3], logo[:, :, 3])
    logo_png = wm.write_png_rgba(wm_logo)
    assert wm.extract_dwt_dct_svd(logo_png) == payload
    assert wm.extract_watermark(logo_png) == payload

    # Challenging edge-case images: odd size, pure white, pure red, tiny 64x64
    rng = np.random.default_rng(55)
    for arr in (
        rng.integers(25, 230, size=(137, 193, 4), dtype=np.uint8),
        np.full((128, 128, 4), (255, 255, 255, 255), dtype=np.uint8),
        np.full((128, 128, 4), (255, 0, 0, 255), dtype=np.uint8),
        rng.integers(30, 220, size=(64, 64, 4), dtype=np.uint8),
    ):
        arr[:, :, 3] = 255
        embedded = wm.embed_dwt_dct_svd_rgba(arr, payload)
        assert wm.extract_dwt_dct_svd(embedded) == payload

    with pytest.raises(ValueError):
        wm.embed_dwt_dct_svd_rgba(np.zeros((32, 32, 4), dtype=np.uint8), payload)


# ---------------------------------------------------------------------------
# 5. Text, Markdown, CSV & Copy-Paste zero-width watermark tests
# ---------------------------------------------------------------------------


def test_text_markdown_copy_paste_and_strip_roundtrip() -> None:
    payload = wm.build_payload(
        surface="cli",
        carrier="unicode_zw",
        install_fp="abcd1234",
        build_fp="998877",
        epoch_minute=22222,
    )
    markdown = (
        "# EprjPhys Board Diff Report\n\n"
        "Summary: IR-drop improved by 14.2 mV on rail VCC_3V3.\n\n"
        "## Hotspot Table\n"
        "| Net | Delta (mV) |\n"
        "| --- | ---: |\n"
        "| VCC_3V3 | -14.2 |\n\n"
        "```json\n"
        '{"ok": true}\n'
        "```\n\n"
        "Disclaimer: Deterministic 2.5D pre-signoff screening.\n"
    )
    woven = wm.weave_text_watermark(markdown, payload)
    assert woven != markdown
    assert wm.strip_text_watermark(woven) == markdown
    assert wm.extract_text_watermark(woven) == payload
    assert wm.extract_watermark(woven) == payload

    # Fenced code block body stays untouched
    assert '```json\n{"ok": true}\n```' in woven

    # Copy-paste of just the heading line or just the summary paragraph still extracts!
    heading_clip = woven.splitlines()[0]
    summary_clip = woven.splitlines()[2]
    assert wm.extract_text_watermark(heading_clip) == payload
    assert wm.extract_text_watermark(summary_clip) == payload

    # Idempotency: re-weaving strips prior tokens first
    re_woven = wm.weave_text_watermark(woven, payload)
    assert re_woven == woven

    # Zero false positives & wrong key rejection
    assert wm.extract_text_watermark(markdown) is None
    assert wm.extract_text_watermark(woven, key="wrong-key") is None


def test_csv_watermark_preserves_dict_reader_and_numeric_columns() -> None:
    payload = wm.build_payload(
        surface="visual_diff",
        carrier="unicode_zw",
        install_fp="11223344",
        build_fp="556677",
        epoch_minute=33333,
    )
    csv_src = (
        "net,ir_drop_mv,temp_rise_c,recommendation\n"
        "VCC_3V3,42.5,18.2,Widen feed trace to 0.8mm\n"
        "VDD_1V8,15.0,6.4,Add stitching via near U2\n"
    )
    woven_csv = wm.weave_csv_watermark(csv_src, payload)
    assert wm.extract_text_watermark(woven_csv) == payload

    # Downstream CSV DictReader & numeric float parsing stay 100% compatible
    rows = list(csv.DictReader(io.StringIO(woven_csv)))
    assert len(rows) == 2
    assert list(rows[0].keys()) == ["net", "ir_drop_mv", "temp_rise_c", "recommendation"]
    assert float(rows[0]["ir_drop_mv"]) == pytest.approx(42.5)
    assert float(rows[0]["temp_rise_c"]) == pytest.approx(18.2)
    assert float(rows[1]["ir_drop_mv"]) == pytest.approx(15.0)
    assert wm.strip_text_watermark(rows[0]["recommendation"]) == "Widen feed trace to 0.8mm"


# ---------------------------------------------------------------------------
# 6. Structured JSON/SARIF, JUnit XML, HTML & ZIP/.eext archive tests
# ---------------------------------------------------------------------------


def test_structured_json_sarif_junit_xml_and_html_watermarks() -> None:
    payload = wm.build_payload(
        surface="ci",
        install_fp="77665544",
        build_fp="332211",
        epoch_minute=88888,
    )
    expected_struct = payload.with_carrier("struct_seal")

    # Plain JSON dict (non-mutating)
    orig = {"ok": True, "summary": {"hotspots": 2}}
    sealed = wm.seal_structured_dict(orig, payload)
    assert "integrity_seal" not in orig
    assert wm.verify_structured_dict(sealed) == expected_struct
    assert wm.extract_watermark(sealed) == expected_struct
    assert wm.extract_watermark(json.dumps(sealed)) == expected_struct

    # SARIF 2.1.0
    sarif = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [{"tool": {"driver": {"name": "EprjPhys"}}, "results": []}],
    }
    sealed_sarif = wm.seal_structured_dict(sarif, payload)
    assert "integrity_seal" in sealed_sarif["runs"][0]["properties"]
    assert wm.verify_structured_dict(sealed_sarif) == expected_struct
    assert wm.extract_watermark(json.dumps(sealed_sarif)) == expected_struct

    # JUnit XML
    junit = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<testsuites name="eprjphys"><testsuite name="signoff" tests="1">'
        '<testcase name="ir_drop"/></testsuite></testsuites>'
    )
    wm_junit = wm.embed_xml_watermark(junit, payload)
    root = ET.fromstring(wm_junit)
    prop = root.find("./testsuite/properties/property[@name='ep.seal']")
    assert prop is not None and prop.attrib["value"].startswith("epwm1.")
    assert wm.extract_xml_watermark(wm_junit) == expected_struct
    assert wm.extract_watermark(wm_junit) == expected_struct

    # Offline HTML report (zero external URLs, idempotent, multi-layer fallback)
    html_doc = (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><title>EprjPhys Heatmap Report</title></head>\n'
        "<body><h1>Thermal Screening Summary</h1>"
        "<p>Modeling disclaimer for pre-signoff checks.</p></body></html>"
    )
    wm_html = wm.embed_html_watermark(html_doc, payload.with_surface("html_report"))
    assert "http://" not in wm_html and "https://" not in wm_html
    assert 'data-ep-seal="epwm1.' in wm_html
    assert wm_html.count('<script data-ep-wm="1">') == 1
    # Re-embedding is idempotent
    wm_html_2 = wm.embed_html_watermark(wm_html, payload.with_surface("html_report"))
    assert wm_html_2.count('<script data-ep-wm="1">') == 1

    expected_html_struct = payload.with_surface("html_report").with_carrier("struct_seal")
    assert wm.extract_html_watermark(wm_html) == expected_html_struct
    assert wm.extract_watermark(wm_html) == expected_html_struct

    # Simulate copying visible text from HTML (stripping data-ep-seal & inline script)
    stripped_html = re.sub(r'data-ep-seal="[^"]+"', "", wm_html)
    stripped_html = re.sub(r"<script.*?</script>", "", stripped_html, flags=re.DOTALL)
    assert wm.extract_html_watermark(stripped_html) == payload.with_surface(
        "html_report"
    ).with_carrier("unicode_zw")


def test_zip_eext_dual_layer_watermark_and_rezip_resilience(tmp_path: Path) -> None:
    payload = wm.build_payload(
        surface="release_dist",
        install_fp="aa55aa55",
        build_stamp="0.1.0+deadbee+202604010000",
        channel="partner-trial",
        epoch_minute=55555,
    )
    src_eext = tmp_path / "sample.eext"
    dst_eext = tmp_path / "watermarked.eext"

    logo_bytes = LOGO_PNG_PATH.read_bytes()
    with zipfile.ZipFile(src_eext, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"name": "eprjphys", "version": "0.1.0"}))
        zf.writestr("dist/index.js", f'const SEAL = "{wm.EPWM_DIST_SEAL_PLACEHOLDER}";\n')
        zf.writestr("images/logo.png", logo_bytes)

    wm.embed_zip_watermark(src_eext, dst_eext, payload)

    # All 3 redundant layers present & authenticated
    layers = wm.extract_zip_watermarks(dst_eext)
    assert layers["zip_extra"] == payload.with_carrier("dist_archive")
    assert layers["png:images/logo.png"] == payload.with_carrier("dwt_dct_svd")
    assert layers["seal:dist/index.js"] == payload.with_carrier("dist_archive")
    assert wm.extract_zip_watermark(dst_eext) == payload.with_carrier("dist_archive")
    assert wm.extract_watermark(dst_eext) == payload.with_carrier("dist_archive")

    # Standalone extracted logo.png retains its blind DWT-DCT-SVD watermark
    with zipfile.ZipFile(dst_eext, "r") as zf:
        extracted_logo = zf.read("images/logo.png")
        manifest_parsed = json.loads(zf.read("manifest.json").decode("utf-8"))
        js_text = zf.read("dist/index.js").decode("utf-8")
    assert manifest_parsed["name"] == "eprjphys"
    assert wm.EPWM_DIST_SEAL_PLACEHOLDER not in js_text
    assert wm.extract_watermark(extracted_logo) == payload.with_carrier("dwt_dct_svd")

    # Even if archive is re-zipped stripping 0x4550 extra fields, fallback recovers via logo.png!
    rezipped = tmp_path / "rezipped.eext"
    with zipfile.ZipFile(rezipped, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("images/logo.png", extracted_logo)
    assert wm.extract_zip_watermark(rezipped) == payload.with_carrier("dwt_dct_svd")


# ---------------------------------------------------------------------------
# 7. Unified file weaver & core layering guard tests
# ---------------------------------------------------------------------------


def test_weave_file_watermark_auto_dispatch_across_formats(tmp_path: Path) -> None:
    payload = wm.build_payload(
        surface="cli",
        install_fp="10203040",
        build_fp="506070",
        epoch_minute=123456,
    )

    # PNG (DWT-DCT-SVD default & explicit screen_tile)
    png_src = tmp_path / "board.png"
    png_src.write_bytes(wm.write_png_rgba(_make_heatmap_ui_rgba(200, 240)))

    png_dwt = tmp_path / "board_dwt.png"
    res_dwt = wm.weave_file_watermark(png_src, png_dwt, payload)
    assert res_dwt["ok"] is True and res_dwt["carrier"] == "dwt_dct_svd"
    assert wm.extract_watermark(png_dwt) == payload.with_carrier("dwt_dct_svd")

    png_scr = tmp_path / "board_screen.png"
    res_scr = wm.weave_file_watermark(png_src, png_scr, payload, mode="screen_tile")
    assert res_scr["ok"] is True and res_scr["carrier"] == "screen_tile"
    assert wm.extract_watermark(png_scr) == payload.with_carrier("screen_tile")

    # Markdown, CSV, JSON, HTML, XML
    files = {
        "report.md": "# Signoff\nAll rails passed.\n",
        "metrics.csv": "net,drop_mv,note\nVCC,12.3,nominal\n",
        "result.json": '{"ok": true, "rails": 3}\n',
        "view.html": "<!doctype html><html><body><h1>View</h1></body></html>",
        "junit.xml": '<testsuite name="s"><testcase name="t"/></testsuite>',
    }
    for name, content in files.items():
        src = tmp_path / name
        dst = tmp_path / f"wm_{name}"
        src.write_text(content, encoding="utf-8")
        info = wm.weave_file_watermark(src, dst, payload)
        assert info["ok"] is True
        extracted = wm.extract_watermark(dst)
        assert extracted is not None
        assert extracted.install_fp == payload.install_fp
        assert extracted.build_fp == payload.build_fp
        assert extracted.epoch_minute == payload.epoch_minute
        assert extracted.mac_valid is True


def test_watermark_module_respects_layering_and_nuitka_import_bans() -> None:
    tree = ast.parse(WATERMARK_SRC_PATH.read_text(encoding="utf-8"))
    banned_roots = {
        "PIL",
        "cv2",
        "scipy",
        "shapely",
        "yaml",
        "eprjphys.adapters",
        "eprjphys.solvers",
        "eprjphys.patching",
        "eprjphys.report",
        "eprjphys.vcs",
        "eprjphys.server",
        "eprjphys.mcp",
        "eprjphys.cli",
    }
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)

    for mod in imported:
        for banned in banned_roots:
            assert mod != banned and not mod.startswith(banned + "."), (
                f"Forbidden import {mod!r} in core/watermark.py"
            )
