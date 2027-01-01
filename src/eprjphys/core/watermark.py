"""Unified implicit blind watermarking engine (EPWM v1) for EprjPhys.

Pure Python 3.11+ stdlib + NumPy implementation within `eprjphys.core`
(zero `PIL`, `cv2`, `scipy`, or upper-layer EprjPhys imports; Nuitka-safe).

Algorithms & open-source foundations (MIT):
- 128-bit authenticated `EPWM v1` payload frame + Hamming(12,8) ECC +
  32-bit keyed HMAC-SHA256 verification.
- Pure stdlib `zlib` + `struct` lossless PNG RGBA/RGB/Grayscale/Palette codec
  supporting all 5 RFC 2083 scanline filters (None, Sub, Up, Average, Paeth).
- Screenshot-resilient `128x128` periodic blind watermark combining orthogonal
  8x8 mid-frequency DCT sync pilot + spread-spectrum data modulation with
  `np.fft.rfft2` 2D phase correlation, multi-scale DPI search, sub-pixel FFT
  alignment, and coherent tile folding (inspired by `watermark-js-plus` and
  `blind_watermark`).
- Image 1-level 2D Haar DWT + 4x4 orthonormal DCT-II + SVD QIM blind watermark
  (inspired by `guofei9987/blind_watermark` and `ShieldMnt/invisible-watermark`).
- Keyed-whitened Unicode Variation Selectors Supplement (`U+E0100`..`U+E010F`)
  zero-width text/Markdown/CSV/HTML/clipboard watermarking (inspired by
  `guofei9987/text_blind_watermark` and `KuroLabs/stegcloak`).
- Structured JSON/SARIF/JUnit XML/HTML seals and ZIP/`.eext` dual-layer
  watermarks (custom ZIP extra field `0x4550` + embedded PNG blind watermark).
"""

from __future__ import annotations

import base64
import binascii
import csv
import hashlib
import hmac
import html as html_lib
import io
import json
import math
import os
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from .zip_guard import (
    ZipByteBudget,
    check_zip_archive_metadata,
    read_guarded_zip_member,
)

# ---------------------------------------------------------------------------
# Protocol constants & enumerations
# ---------------------------------------------------------------------------

EPWM_MAGIC: int = 0xE
EPWM_VERSION: int = 1
EPWM_HEADER_BYTE: int = (EPWM_MAGIC << 4) | EPWM_VERSION  # 0xE1
EPWM_FRAME_BYTES: int = 16
EPWM_ECC_BITS: int = EPWM_FRAME_BYTES * 12  # 192 bits via Hamming(12,8)
EPWM_EPOCH_ORIGIN: datetime = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
EPWM_MAX_EPOCH_MINUTE: int = (1 << 24) - 1

EPWM_ZIP_EXTRA_ID: int = 0x4550  # "EP" little-endian
EPWM_SEAL_PREFIX: str = "epwm1."
EPWM_DIST_SEAL_PLACEHOLDER: str = "__EPRJPHYS_DIST_SEAL__"

DEFAULT_WATERMARK_KEY_ENV: str = "EPRJPHYS_WATERMARK_KEY"
_DEFAULT_WATERMARK_SECRET: bytes = b"eprjphys-epwm-v1-default-hmac-key-2026"

SCREEN_TILE_SIZE: int = 128
SCREEN_BLOCK_SIZE: int = 8
SCREEN_BLOCKS_PER_SIDE: int = SCREEN_TILE_SIZE // SCREEN_BLOCK_SIZE  # 16
SCREEN_TOTAL_BLOCKS: int = SCREEN_BLOCKS_PER_SIDE * SCREEN_BLOCKS_PER_SIDE  # 256
SCREEN_PILOT_COEFFS: tuple[tuple[int, int], ...] = (
    (1, 2),
    (2, 1),
    (2, 3),
    (3, 2),
)
SCREEN_DATA_COEFFS: tuple[tuple[int, int], ...] = (
    (1, 3),
    (3, 1),
    (2, 2),
    (3, 3),
    (1, 4),
    (4, 1),
)
SCREEN_DATA_SLOTS_PER_BIT: int = (SCREEN_TOTAL_BLOCKS * len(SCREEN_DATA_COEFFS)) // EPWM_ECC_BITS

PNG_SIGNATURE: bytes = b"\x89PNG\r\n\x1a\n"
ZIP_SIGNATURES: tuple[bytes, ...] = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")

# Decompression safety limits for untrusted PNG and ZIP text inputs.
MAX_PNG_DIMENSION: int = 16384
MAX_PNG_PIXELS: int = 64_000_000
MAX_PNG_DECOMPRESSED_BYTES: int = 256 * 1024 * 1024
MAX_ZIP_TEXT_MEMBER_BYTES: int = 8 * 1024 * 1024


class _PngDecompressionGuardError(ValueError):
    """Internal ValueError subclass for PNG dimension/inflation guard rejections."""

_ZW_DELIM: str = "\u2060"
_ZW_BASE_CP: int = 0xE0100
_ZW_ALPHABET: tuple[str, ...] = tuple(chr(_ZW_BASE_CP + i) for i in range(16))
_ZW_CHAR_TO_NIBBLE: dict[str, int] = {ch: i for i, ch in enumerate(_ZW_ALPHABET)}
_ZW_FRAMED_RE = re.compile(r"\u2060([\U000e0100-\U000e010f]{32})\u2060")
_ZW_BARE_RE = re.compile(r"([\U000e0100-\U000e010f]{32})")
_SEAL_TOKEN_RE = re.compile(r"\bepwm1\.([A-Za-z0-9_-]{22})\b")
_NUMERIC_CELL_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
_HTML_TAG_OPEN_RE = re.compile(r"<html\b([^>]*)>", re.IGNORECASE)
_HTML_SEAL_ATTR_RE = re.compile(r'\bdata-ep-seal\s*=\s*"([^"]+)"', re.IGNORECASE)
_HTML_WM_SCRIPT_RE = re.compile(
    r'\n?<script\s+data-ep-wm="1">.*?</script>',
    re.IGNORECASE | re.DOTALL,
)
_HTML_TEXT_ANCHOR_RE = re.compile(
    r"(<(?:title|h1|h2|h3|p|figcaption|caption)\b[^>]*>)([^<>]{4,}?)(</(?:title|h1|h2|h3|p|figcaption|caption)>)",
    re.IGNORECASE | re.DOTALL,
)

SURFACE_CODES: dict[str, int] = {
    "ext_ui": 0,
    "html_report": 1,
    "visual_diff": 2,
    "cli": 3,
    "mcp": 4,
    "ci": 5,
    "release_dist": 6,
    "unknown": 7,
}
SURFACE_NAMES: dict[int, str] = {v: k for k, v in SURFACE_CODES.items()}

CARRIER_CODES: dict[str, int] = {
    "screen_tile": 0,
    "dwt_dct_svd": 1,
    "unicode_zw": 2,
    "struct_seal": 3,
    "dist_archive": 4,
}
CARRIER_NAMES: dict[int, str] = {v: k for k, v in CARRIER_CODES.items()}

_HEX8_RE = re.compile(r"^[0-9a-fA-F]{8}$")
_HEX6_RE = re.compile(r"^[0-9a-fA-F]{6}$")


# ---------------------------------------------------------------------------
# Payload model, key management, and Hamming(12,8) ECC
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WatermarkPayload:
    """Unified 128-bit authenticated `EPWM v1` watermark payload."""

    version: int = EPWM_VERSION
    surface: str = "cli"
    carrier: str = "struct_seal"
    install_fp: str = "00000000"
    build_fp: str = "000000"
    epoch_minute: int = 0
    mac_valid: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "surface": self.surface,
            "carrier": self.carrier,
            "install_fp": self.install_fp,
            "build_fp": self.build_fp,
            "epoch_minute": self.epoch_minute,
            "mac_valid": self.mac_valid,
        }

    def with_carrier(self, carrier: str) -> WatermarkPayload:
        if carrier not in CARRIER_CODES:
            raise ValueError(f"Unsupported watermark carrier: {carrier!r}")
        if self.carrier == carrier:
            return self
        return WatermarkPayload(
            version=self.version,
            surface=self.surface,
            carrier=carrier,
            install_fp=self.install_fp,
            build_fp=self.build_fp,
            epoch_minute=self.epoch_minute,
            mac_valid=self.mac_valid,
        )

    def with_surface(self, surface: str) -> WatermarkPayload:
        if surface not in SURFACE_CODES:
            raise ValueError(f"Unsupported watermark surface: {surface!r}")
        if self.surface == surface:
            return self
        return WatermarkPayload(
            version=self.version,
            surface=surface,
            carrier=self.carrier,
            install_fp=self.install_fp,
            build_fp=self.build_fp,
            epoch_minute=self.epoch_minute,
            mac_valid=self.mac_valid,
        )


def resolve_watermark_key(key: str | bytes | None = None) -> bytes:
    """Resolve HMAC signing key from explicit argument, env var, or default secret."""
    if isinstance(key, bytes):
        return key if key else _DEFAULT_WATERMARK_SECRET
    if isinstance(key, str):
        stripped = key.strip()
        return stripped.encode("utf-8") if stripped else _DEFAULT_WATERMARK_SECRET
    env_val = os.environ.get(DEFAULT_WATERMARK_KEY_ENV, "").strip()
    if env_val:
        return env_val.encode("utf-8")
    return _DEFAULT_WATERMARK_SECRET


def current_epoch_minute(now_utc: datetime | None = None) -> int:
    """Return 24-bit unsigned UTC minutes elapsed since `2026-01-01T00:00:00Z`."""
    dt = now_utc.astimezone(UTC) if now_utc is not None else datetime.now(UTC)
    minutes = int((dt - EPWM_EPOCH_ORIGIN).total_seconds() // 60)
    return max(0, min(EPWM_MAX_EPOCH_MINUTE, minutes))


def compute_install_fp(seed: str) -> str:
    """Derive a deterministic 8-hex-char installation fingerprint from a seed string."""
    clean = seed.strip()
    if not clean:
        return "00000000"
    if _HEX8_RE.match(clean):
        return clean.lower()
    return hashlib.sha256(f"epwm:install:{clean}".encode()).hexdigest()[:8]


def compute_build_fp(build_stamp: str = "", channel: str = "") -> str:
    """Derive a deterministic 6-hex-char build/channel fingerprint."""
    clean_stamp = build_stamp.strip()
    clean_channel = channel.strip()
    if not clean_stamp and not clean_channel:
        return "000000"
    return hashlib.sha256(f"epwm:build:{clean_stamp}|{clean_channel}".encode()).hexdigest()[:6]


def build_payload(
    *,
    surface: str = "cli",
    carrier: str = "struct_seal",
    install_fp: str = "00000000",
    build_fp: str | None = None,
    build_stamp: str = "",
    channel: str = "",
    epoch_minute: int | None = None,
) -> WatermarkPayload:
    """Construct a normalized `WatermarkPayload` ready for encoding."""
    if surface not in SURFACE_CODES:
        raise ValueError(f"Unsupported watermark surface: {surface!r}")
    if carrier not in CARRIER_CODES:
        raise ValueError(f"Unsupported watermark carrier: {carrier!r}")

    norm_install = compute_install_fp(install_fp)
    if build_fp is not None:
        clean_bfp = build_fp.strip()
        if not clean_bfp:
            norm_build = "000000"
        elif _HEX6_RE.match(clean_bfp):
            norm_build = clean_bfp.lower()
        else:
            norm_build = hashlib.sha256(f"epwm:build:{clean_bfp}".encode()).hexdigest()[:6]
    else:
        norm_build = compute_build_fp(build_stamp=build_stamp, channel=channel)

    minute_val = (
        current_epoch_minute()
        if epoch_minute is None
        else max(0, min(EPWM_MAX_EPOCH_MINUTE, int(epoch_minute)))
    )
    return WatermarkPayload(
        version=EPWM_VERSION,
        surface=surface,
        carrier=carrier,
        install_fp=norm_install,
        build_fp=norm_build,
        epoch_minute=minute_val,
        mac_valid=True,
    )


def _compute_frame_mac(body_12: bytes, key_bytes: bytes) -> bytes:
    digest = hmac.new(key_bytes, b"EPWMv1:" + body_12, hashlib.sha256).digest()
    return digest[:4]


def encode_payload_bytes(
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
) -> bytes:
    """Serialize `WatermarkPayload` into a 16-byte (128-bit) authenticated `EPWM v1` frame."""
    if payload.version != EPWM_VERSION:
        raise ValueError(f"Unsupported EPWM version: {payload.version}")
    surface_code = SURFACE_CODES.get(payload.surface)
    if surface_code is None:
        raise ValueError(f"Unsupported watermark surface: {payload.surface!r}")
    carrier_code = CARRIER_CODES.get(payload.carrier)
    if carrier_code is None:
        raise ValueError(f"Unsupported watermark carrier: {payload.carrier!r}")
    if not _HEX8_RE.match(payload.install_fp):
        raise ValueError(f"install_fp must be 8 hex chars, got {payload.install_fp!r}")
    if not _HEX6_RE.match(payload.build_fp):
        raise ValueError(f"build_fp must be 6 hex chars, got {payload.build_fp!r}")
    if not (0 <= int(payload.epoch_minute) <= EPWM_MAX_EPOCH_MINUTE):
        raise ValueError(f"epoch_minute out of 24-bit range: {payload.epoch_minute}")

    meta_byte = ((surface_code & 0x0F) << 4) | (carrier_code & 0x0F)
    install_bytes = bytes.fromhex(payload.install_fp)
    build_bytes = bytes.fromhex(payload.build_fp)
    epoch_bytes = int(payload.epoch_minute).to_bytes(3, "big")
    body = bytes([EPWM_HEADER_BYTE, meta_byte]) + install_bytes + build_bytes + epoch_bytes
    mac = _compute_frame_mac(body, resolve_watermark_key(key))
    return body + mac


def decode_payload_bytes(
    raw: bytes | bytearray | memoryview,
    *,
    key: str | bytes | None = None,
    require_valid_mac: bool = True,
) -> WatermarkPayload | None:
    """Parse and authenticate a 16-byte `EPWM v1` frame. Returns `None` if invalid."""
    data = bytes(raw)
    if len(data) != EPWM_FRAME_BYTES:
        return None
    if data[0] != EPWM_HEADER_BYTE:
        return None

    surface_name = SURFACE_NAMES.get((data[1] >> 4) & 0x0F)
    carrier_name = CARRIER_NAMES.get(data[1] & 0x0F)
    if surface_name is None or carrier_name is None:
        return None

    body = data[:12]
    tag = data[12:16]
    expected_tag = _compute_frame_mac(body, resolve_watermark_key(key))
    mac_ok = hmac.compare_digest(tag, expected_tag)
    if require_valid_mac and not mac_ok:
        return None

    return WatermarkPayload(
        version=EPWM_VERSION,
        surface=surface_name,
        carrier=carrier_name,
        install_fp=data[2:6].hex(),
        build_fp=data[6:9].hex(),
        epoch_minute=int.from_bytes(data[9:12], "big"),
        mac_valid=mac_ok,
    )


def _hamming12_8_encode_byte(byte_val: int) -> tuple[int, ...]:
    d = [(byte_val >> (7 - i)) & 1 for i in range(8)]
    p1 = d[0] ^ d[1] ^ d[3] ^ d[4] ^ d[6]
    p2 = d[0] ^ d[2] ^ d[3] ^ d[5] ^ d[6]
    p4 = d[1] ^ d[2] ^ d[3] ^ d[7]
    p8 = d[4] ^ d[5] ^ d[6] ^ d[7]
    return (p1, p2, d[0], p4, d[1], d[2], d[3], p8, d[4], d[5], d[6], d[7])


def _build_hamming_codebook() -> np.ndarray:
    table = np.empty((256, 12), dtype=np.float32)
    for b in range(256):
        bits = _hamming12_8_encode_byte(b)
        table[b] = [1.0 if bit else -1.0 for bit in bits]
    return table


_HAMMING12_8_BIPOLAR_CODEBOOK: np.ndarray = _build_hamming_codebook()


def hamming12_8_encode_bytes(data: bytes) -> list[int]:
    """Encode arbitrary bytes into Hamming(12,8) ECC bits (12 bits per byte)."""
    bits: list[int] = []
    for byte_val in data:
        bits.extend(_hamming12_8_encode_byte(byte_val))
    return bits


def hamming12_8_decode_bits(bits: Sequence[int]) -> bytes:
    """Hard-decision Hamming(12,8) decoder correcting up to 1 bit error per 12-bit word."""
    n = len(bits)
    if n == 0 or (n % 12) != 0:
        raise ValueError(f"Expected non-empty bit sequence with length multiple of 12, got {n}")
    out = bytearray()
    for offset in range(0, n, 12):
        w = [1 if int(bits[offset + i]) else 0 for i in range(12)]
        s1 = w[0] ^ w[2] ^ w[4] ^ w[6] ^ w[8] ^ w[10]
        s2 = w[1] ^ w[2] ^ w[5] ^ w[6] ^ w[9] ^ w[10]
        s4 = w[3] ^ w[4] ^ w[5] ^ w[6] ^ w[11]
        s8 = w[7] ^ w[8] ^ w[9] ^ w[10] ^ w[11]
        syndrome = s1 | (s2 << 1) | (s4 << 2) | (s8 << 3)
        if 1 <= syndrome <= 12:
            w[syndrome - 1] ^= 1
        data_bits = (w[2], w[4], w[5], w[6], w[8], w[9], w[10], w[11])
        val = 0
        for bit in data_bits:
            val = (val << 1) | bit
        out.append(val)
    return bytes(out)


def _hamming12_8_decode_soft(llrs: np.ndarray) -> bytes:
    """Maximum-likelihood soft-decision Hamming(12,8) decoder (+2-3 dB over hard bits)."""
    arr = np.asarray(llrs, dtype=np.float32).reshape(-1, 12)
    scores = arr @ _HAMMING12_8_BIPOLAR_CODEBOOK.T  # (n_bytes, 256)
    best = np.argmax(scores, axis=1)
    return bytes(int(v) for v in best)


def encode_payload_ecc_bits(
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
) -> list[int]:
    """Encode `WatermarkPayload` into a 192-bit Hamming(12,8) ECC bit vector."""
    return hamming12_8_encode_bytes(encode_payload_bytes(payload, key=key))


def decode_payload_ecc_bits(
    bits: Sequence[int] | np.ndarray,
    *,
    key: str | bytes | None = None,
    require_valid_mac: bool = True,
) -> WatermarkPayload | None:
    """Decode a 192-bit hard ECC vector into a verified `WatermarkPayload`."""
    if len(bits) != EPWM_ECC_BITS:
        return None
    raw = hamming12_8_decode_bits([int(b) for b in bits])
    return decode_payload_bytes(raw, key=key, require_valid_mac=require_valid_mac)


def encode_payload_seal(
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
) -> str:
    """Encode `WatermarkPayload` into a compact 28-char URL/JSON/XML-safe `epwm1.` seal."""
    raw = encode_payload_bytes(payload, key=key)
    token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{EPWM_SEAL_PREFIX}{token}"


def decode_payload_seal(
    seal: str,
    *,
    key: str | bytes | None = None,
    require_valid_mac: bool = True,
) -> WatermarkPayload | None:
    """Decode and verify a compact `epwm1.<token>` seal string."""
    clean = seal.strip()
    if not clean.startswith(EPWM_SEAL_PREFIX):
        return None
    b64_part = clean[len(EPWM_SEAL_PREFIX) :]
    if len(b64_part) != 22:
        return None
    try:
        raw = base64.urlsafe_b64decode(b64_part + "==")
    except (ValueError, binascii.Error):
        return None
    return decode_payload_bytes(raw, key=key, require_valid_mac=require_valid_mac)


# ---------------------------------------------------------------------------
# Pure stdlib zlib+struct PNG codec (RGB / RGBA / Grayscale / Palette, filters 0..4)
# ---------------------------------------------------------------------------


def _unfilter_scanlines(raw_bytes: bytes, width: int, height: int, bpp: int) -> np.ndarray:
    row_bytes = width * bpp
    expected = height * (1 + row_bytes)
    if len(raw_bytes) < expected:
        raise ValueError(
            f"Truncated PNG image data: expected {expected} bytes, got {len(raw_bytes)}"
        )

    out = np.empty((height, row_bytes), dtype=np.uint8)
    prev_np = np.zeros(row_bytes, dtype=np.uint8)
    prev_ba = bytearray(row_bytes)
    raw_mv = memoryview(raw_bytes)

    stride = 1 + row_bytes
    for y in range(height):
        start = y * stride
        ftype = raw_mv[start]
        row_slice = raw_mv[start + 1 : start + stride]

        if ftype == 0:
            cur_np = np.frombuffer(row_slice, dtype=np.uint8).copy()
            out[y] = cur_np
            prev_np = cur_np
            prev_ba = bytearray(cur_np.tobytes())
        elif ftype == 1:
            row_arr = np.frombuffer(row_slice, dtype=np.uint8).reshape(width, bpp)
            cur_np = (np.cumsum(row_arr, axis=0, dtype=np.uint32) & 0xFF).astype(np.uint8).reshape(
                row_bytes
            )
            out[y] = cur_np
            prev_np = cur_np
            prev_ba = bytearray(cur_np.tobytes())
        elif ftype == 2:
            row_arr = np.frombuffer(row_slice, dtype=np.uint8)
            cur_np = ((row_arr.astype(np.uint16) + prev_np) & 0xFF).astype(np.uint8)
            out[y] = cur_np
            prev_np = cur_np
            prev_ba = bytearray(cur_np.tobytes())
        elif ftype == 3:
            cur_ba = bytearray(row_bytes)
            p_ba = prev_ba
            for i in range(bpp):
                cur_ba[i] = (row_slice[i] + (p_ba[i] >> 1)) & 0xFF
            for i in range(bpp, row_bytes):
                cur_ba[i] = (row_slice[i] + ((cur_ba[i - bpp] + p_ba[i]) >> 1)) & 0xFF
            cur_np = np.frombuffer(cur_ba, dtype=np.uint8).copy()
            out[y] = cur_np
            prev_np = cur_np
            prev_ba = cur_ba
        elif ftype == 4:
            cur_ba = bytearray(row_bytes)
            p_ba = prev_ba
            for i in range(bpp):
                cur_ba[i] = (row_slice[i] + p_ba[i]) & 0xFF
            for i in range(bpp, row_bytes):
                a = cur_ba[i - bpp]
                b = p_ba[i]
                c = p_ba[i - bpp]
                p = a + b - c
                pa = abs(p - a)
                pb = abs(p - b)
                pc = abs(p - c)
                if pa <= pb and pa <= pc:
                    pr = a
                elif pb <= pc:
                    pr = b
                else:
                    pr = c
                cur_ba[i] = (row_slice[i] + pr) & 0xFF
            cur_np = np.frombuffer(cur_ba, dtype=np.uint8).copy()
            out[y] = cur_np
            prev_np = cur_np
            prev_ba = cur_ba
        else:
            raise ValueError(f"Unsupported PNG filter type {ftype} at scanline {y}")

    return out


def read_png_rgba(
    source: bytes | bytearray | memoryview | str | Path,
    *,
    max_dimension: int = MAX_PNG_DIMENSION,
    max_pixels: int = MAX_PNG_PIXELS,
    max_decompressed_bytes: int = MAX_PNG_DECOMPRESSED_BYTES,
) -> np.ndarray:
    """Decode an 8-bit (or 16-bit downshifted) PNG into an `(H, W, 4)` `uint8` RGBA array."""
    data = Path(source).read_bytes() if isinstance(source, (str, Path)) else bytes(source)

    if len(data) < 33 or data[:8] != PNG_SIGNATURE:
        raise ValueError("Invalid PNG signature.")

    width = height = bit_depth = color_type = comp = filt = interlace = -1
    palette: bytes | None = None
    trns: bytes | None = None
    idat_chunks: list[bytes] = []

    pos = 8
    total_len = len(data)
    while pos + 12 <= total_len:
        length, chunk_type = struct.unpack(">I4s", data[pos : pos + 8])
        chunk_start = pos + 8
        chunk_end = chunk_start + length
        if chunk_end + 4 > total_len:
            raise ValueError("Truncated PNG chunk.")
        chunk_data = data[chunk_start:chunk_end]
        pos = chunk_end + 4

        if chunk_type == b"IHDR":
            if length != 13:
                raise ValueError("Malformed PNG IHDR chunk.")
            width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(
                ">IIBBBBB", chunk_data
            )
        elif chunk_type == b"PLTE":
            palette = chunk_data
        elif chunk_type == b"tRNS":
            trns = chunk_data
        elif chunk_type == b"IDAT":
            idat_chunks.append(chunk_data)
        elif chunk_type == b"IEND":
            break

    if width <= 0 or height <= 0:
        raise ValueError("Missing or invalid PNG IHDR dimensions.")
    if width > max_dimension or height > max_dimension:
        raise _PngDecompressionGuardError(
            f"PNG decompression guard: dimensions {width}x{height} exceed "
            f"maximum dimension {max_dimension}."
        )
    pixels = width * height
    if pixels > max_pixels:
        raise _PngDecompressionGuardError(
            f"PNG decompression guard: pixel count {pixels} ({width}x{height}) exceeds "
            f"maximum {max_pixels}."
        )
    if comp != 0 or filt != 0:
        raise ValueError(f"Unsupported PNG compression/filter method: ({comp}, {filt})")
    if interlace != 0:
        raise ValueError("Interlaced PNG images are not supported.")
    if bit_depth not in (8, 16):
        raise ValueError(f"Unsupported PNG bit depth: {bit_depth} (expected 8 or 16)")

    channels_by_type = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    channels = channels_by_type.get(color_type)
    if channels is None:
        raise ValueError(f"Unsupported PNG color type: {color_type}")
    if color_type == 3 and bit_depth != 8:
        raise ValueError("Only 8-bit indexed PNG palettes are supported.")

    bytes_per_sample = bit_depth // 8
    bpp = channels * bytes_per_sample
    expected = height * (1 + width * bpp)
    if expected > max_decompressed_bytes:
        raise _PngDecompressionGuardError(
            f"PNG decompression guard: expected scanline bytes {expected} exceed "
            f"maximum {max_decompressed_bytes}."
        )

    decomp = zlib.decompressobj()
    parts: list[bytes] = []
    total_out = 0
    limit = min(expected, max_decompressed_bytes)
    try:
        for chunk in idat_chunks:
            if not chunk:
                continue
            if decomp.eof:
                raise _PngDecompressionGuardError(
                    "PNG decompression guard: unexpected trailing IDAT data after zlib EOF."
                )
            remaining = limit - total_out + 1
            out = decomp.decompress(chunk, remaining)
            if out:
                total_out += len(out)
                if total_out > limit:
                    raise _PngDecompressionGuardError(
                        f"PNG decompression guard: IDAT stream exceeded {limit} bytes."
                    )
                parts.append(out)
            if decomp.unconsumed_tail:
                raise _PngDecompressionGuardError(
                    f"PNG decompression guard: IDAT stream exceeded {limit} bytes."
                )
            if decomp.unused_data:
                raise _PngDecompressionGuardError(
                    "PNG decompression guard: unexpected trailing bytes after zlib EOF."
                )
        tail = decomp.flush(limit - total_out + 1)
        if tail:
            total_out += len(tail)
            if total_out > limit:
                raise _PngDecompressionGuardError(
                    f"PNG decompression guard: IDAT stream exceeded {limit} bytes."
                )
            parts.append(tail)
        if not decomp.eof:
            raise ValueError("Truncated PNG IDAT zlib stream.")
    except zlib.error as exc:
        raise ValueError(f"Corrupt PNG IDAT stream: {exc}") from exc

    decompressed = b"".join(parts)
    unfiltered = _unfilter_scanlines(decompressed, width, height, bpp)

    if bit_depth == 16:
        arr16 = unfiltered.reshape(height, width, channels, 2)
        samples = arr16[:, :, :, 0]  # high byte -> 8-bit downshift
    else:
        samples = unfiltered.reshape(height, width, channels)

    rgba = np.empty((height, width, 4), dtype=np.uint8)
    if color_type == 6:
        rgba[:, :, :] = samples
    elif color_type == 2:
        rgba[:, :, :3] = samples
        rgba[:, :, 3] = 255
        if trns is not None and len(trns) >= 6:
            tr, tg, tb = struct.unpack(">HHH", trns[:6])
            if bit_depth == 16:
                tr, tg, tb = tr >> 8, tg >> 8, tb >> 8
            mask = (
                (rgba[:, :, 0] == (tr & 0xFF))
                & (rgba[:, :, 1] == (tg & 0xFF))
                & (rgba[:, :, 2] == (tb & 0xFF))
            )
            rgba[mask, 3] = 0
    elif color_type == 0:
        gray = samples[:, :, 0]
        rgba[:, :, 0] = gray
        rgba[:, :, 1] = gray
        rgba[:, :, 2] = gray
        rgba[:, :, 3] = 255
        if trns is not None and len(trns) >= 2:
            tg = struct.unpack(">H", trns[:2])[0]
            if bit_depth == 16:
                tg >>= 8
            rgba[gray == (tg & 0xFF), 3] = 0
    elif color_type == 4:
        gray = samples[:, :, 0]
        rgba[:, :, 0] = gray
        rgba[:, :, 1] = gray
        rgba[:, :, 2] = gray
        rgba[:, :, 3] = samples[:, :, 1]
    elif color_type == 3:
        if palette is None or (len(palette) % 3) != 0:
            raise ValueError("Indexed PNG missing valid PLTE chunk.")
        n_entries = len(palette) // 3
        pal_rgb = np.frombuffer(palette, dtype=np.uint8).reshape(n_entries, 3)
        pal_rgba = np.full((256, 4), 255, dtype=np.uint8)
        pal_rgba[:n_entries, :3] = pal_rgb
        if trns is not None:
            t_len = min(len(trns), 256)
            pal_rgba[:t_len, 3] = np.frombuffer(trns[:t_len], dtype=np.uint8)
        rgba[:, :, :] = pal_rgba[samples[:, :, 0]]

    return rgba


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = binascii.crc32(chunk_type)
    crc = binascii.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _normalize_rgba_array(image: np.ndarray) -> np.ndarray:
    arr = np.asarray(image)
    if arr.ndim == 2:
        h, w = arr.shape
        out = np.empty((h, w, 4), dtype=np.uint8)
        g = np.clip(arr, 0, 255).astype(np.uint8)
        out[:, :, 0] = g
        out[:, :, 1] = g
        out[:, :, 2] = g
        out[:, :, 3] = 255
        return out
    if arr.ndim == 3 and arr.shape[2] == 3:
        h, w, _ = arr.shape
        out = np.empty((h, w, 4), dtype=np.uint8)
        out[:, :, :3] = np.clip(arr, 0, 255).astype(np.uint8)
        out[:, :, 3] = 255
        return out
    if arr.ndim == 3 and arr.shape[2] == 4:
        return np.ascontiguousarray(np.clip(arr, 0, 255).astype(np.uint8))
    raise ValueError(f"Expected 2D grayscale or 3D RGB/RGBA array, got shape {arr.shape}")


def write_png_rgba(rgba: np.ndarray, *, compress_level: int = 6) -> bytes:
    """Encode an `(H, W, 4)` RGBA (or RGB/grayscale) array into a lossless 8-bit PNG."""
    img = _normalize_rgba_array(rgba)
    height, width, _ = img.shape
    if height <= 0 or width <= 0:
        raise ValueError("PNG image dimensions must be positive.")

    flat = img.reshape(height, width * 4)
    # Vectorized Up filter (filter=2) on rows 1..H-1, None (filter=0) on row 0.
    filtered = np.empty((height, 1 + width * 4), dtype=np.uint8)
    filtered[0, 0] = 0
    filtered[0, 1:] = flat[0]
    if height > 1:
        filtered[1:, 0] = 2
        filtered[1:, 1:] = ((flat[1:].astype(np.int16) - flat[:-1].astype(np.int16)) & 0xFF).astype(
            np.uint8
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    compressed = zlib.compress(filtered.tobytes(), level=int(compress_level))
    return (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def compute_psnr(original_rgba: np.ndarray, watermarked_rgba: np.ndarray) -> float:
    """Compute RGB Peak Signal-to-Noise Ratio (dB) between two images."""
    a = _normalize_rgba_array(original_rgba)[:, :, :3].astype(np.float64)
    b = _normalize_rgba_array(watermarked_rgba)[:, :, :3].astype(np.float64)
    if a.shape != b.shape:
        raise ValueError(f"Image shape mismatch for PSNR: {a.shape} vs {b.shape}")
    mse = float(np.mean((a - b) ** 2))
    if mse <= 1e-12:
        return float("inf")
    return float(10.0 * math.log10((255.0 * 255.0) / mse))


# ---------------------------------------------------------------------------
# Pure NumPy DCT-II & deterministic tile/pilot basis precomputation
# ---------------------------------------------------------------------------


def _make_dct_matrix(n: int) -> np.ndarray:
    k = np.arange(n, dtype=np.float64)[:, None]
    x = np.arange(n, dtype=np.float64)[None, :]
    mat = np.cos(math.pi * (2.0 * x + 1.0) * k / (2.0 * n))
    mat[0, :] *= math.sqrt(1.0 / n)
    mat[1:, :] *= math.sqrt(2.0 / n)
    return mat.astype(np.float32)


_DCT4: np.ndarray = _make_dct_matrix(4)
_DCT8: np.ndarray = _make_dct_matrix(8)


def _deterministic_rng(label: bytes) -> np.random.Generator:
    seed_bytes = hashlib.sha256(label).digest()
    seed_ints = [int.from_bytes(seed_bytes[i : i + 4], "big") for i in range(0, 32, 4)]
    return np.random.default_rng(np.random.SeedSequence(seed_ints))


def _build_screen_basis() -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
]:
    """Precompute orthogonal 128x128 sync pilot template and data spreading schedule."""
    rng_pilot = _deterministic_rng(b"EPWMv1:screen_sync_pilot_v1")
    pilot_signs = rng_pilot.choice(
        np.array([-1.0, 1.0], dtype=np.float32),
        size=(SCREEN_BLOCKS_PER_SIDE, SCREEN_BLOCKS_PER_SIDE, len(SCREEN_PILOT_COEFFS)),
    )

    pilot_dct = np.zeros(
        (SCREEN_BLOCKS_PER_SIDE, SCREEN_BLOCKS_PER_SIDE, SCREEN_BLOCK_SIZE, SCREEN_BLOCK_SIZE),
        dtype=np.float32,
    )
    for idx, (u, v) in enumerate(SCREEN_PILOT_COEFFS):
        pilot_dct[:, :, u, v] = pilot_signs[:, :, idx]

    pilot_spatial = (
        np.einsum("ji,abjk,kl->abil", _DCT8, pilot_dct, _DCT8)
        .transpose(0, 2, 1, 3)
        .reshape(SCREEN_TILE_SIZE, SCREEN_TILE_SIZE)
        .astype(np.float32)
    )
    pilot_spatial -= float(np.mean(pilot_spatial))
    pilot_fft_conj = np.conj(np.fft.rfft2(pilot_spatial))

    rng_data = _deterministic_rng(b"EPWMv1:screen_data_spread_v1")
    total_slots = SCREEN_TOTAL_BLOCKS * len(SCREEN_DATA_COEFFS)
    perm = rng_data.permutation(total_slots).astype(np.int32)
    slot_signs = rng_data.choice(
        np.array([-1.0, 1.0], dtype=np.float32),
        size=total_slots,
    )
    slot_blocks = perm // len(SCREEN_DATA_COEFFS)
    slot_by = (slot_blocks // SCREEN_BLOCKS_PER_SIDE).astype(np.int32)
    slot_bx = (slot_blocks % SCREEN_BLOCKS_PER_SIDE).astype(np.int32)
    slot_cidx = perm % len(SCREEN_DATA_COEFFS)
    data_u = np.array([SCREEN_DATA_COEFFS[i][0] for i in slot_cidx], dtype=np.int32)
    data_v = np.array([SCREEN_DATA_COEFFS[i][1] for i in slot_cidx], dtype=np.int32)
    ecc_whiten = rng_data.integers(0, 2, size=EPWM_ECC_BITS, dtype=np.int8)

    return pilot_spatial, pilot_fft_conj, slot_by, slot_bx, data_u, data_v, slot_signs, ecc_whiten


(
    _SCREEN_PILOT_UNIT,
    _SCREEN_PILOT_FFT_CONJ,
    _SCREEN_DATA_BY,
    _SCREEN_DATA_BX,
    _SCREEN_DATA_U,
    _SCREEN_DATA_V,
    _SCREEN_DATA_SIGNS,
    _SCREEN_ECC_WHITEN,
) = _build_screen_basis()

_SCREEN_PILOT_AMP: float = 2.8
_SCREEN_DATA_AMP: float = 3.5


# ---------------------------------------------------------------------------
# Screenshot-resilient periodic 128x128 blind watermark
# ---------------------------------------------------------------------------


def generate_screen_tile_delta(
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
    max_delta: int = 3,
) -> np.ndarray:
    """Generate the deterministic zero-mean `128x128` signed `int8` periodic tile delta."""
    if max_delta < 1 or max_delta > 7:
        raise ValueError(f"max_delta must be in [1, 7], got {max_delta}")

    effective = payload.with_carrier("screen_tile")
    ecc_bits = np.asarray(encode_payload_ecc_bits(effective, key=key), dtype=np.int8)
    whitened_bits = ecc_bits ^ _SCREEN_ECC_WHITEN
    bipolar = np.where(whitened_bits > 0, 1.0, -1.0).astype(np.float32)

    data_dct = np.zeros(
        (SCREEN_BLOCKS_PER_SIDE, SCREEN_BLOCKS_PER_SIDE, SCREEN_BLOCK_SIZE, SCREEN_BLOCK_SIZE),
        dtype=np.float32,
    )
    repeated_bits = np.repeat(bipolar, SCREEN_DATA_SLOTS_PER_BIT)
    data_dct[_SCREEN_DATA_BY, _SCREEN_DATA_BX, _SCREEN_DATA_U, _SCREEN_DATA_V] = (
        repeated_bits * _SCREEN_DATA_SIGNS * _SCREEN_DATA_AMP
    )

    data_spatial = (
        np.einsum("ji,abjk,kl->abil", _DCT8, data_dct, _DCT8)
        .transpose(0, 2, 1, 3)
        .reshape(SCREEN_TILE_SIZE, SCREEN_TILE_SIZE)
    )
    combined = (_SCREEN_PILOT_UNIT * _SCREEN_PILOT_AMP) + data_spatial
    combined -= float(np.mean(combined))
    quantized = np.clip(np.rint(combined), -max_delta, max_delta).astype(np.int8)
    return quantized


def generate_screen_overlay_rgba(
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
    alpha_scale: int = 2,
    max_delta: int = 3,
) -> np.ndarray:
    """Build a `128x128` RGBA transparent overlay tile matching `generate_screen_tile_delta`."""
    delta = generate_screen_tile_delta(payload, key=key, max_delta=max_delta)
    overlay = np.zeros((SCREEN_TILE_SIZE, SCREEN_TILE_SIZE, 4), dtype=np.uint8)
    pos_mask = delta > 0
    neg_mask = delta < 0
    alpha = np.clip(np.abs(delta.astype(np.int16)) * int(alpha_scale), 0, 255).astype(np.uint8)

    overlay[pos_mask, 0] = 255
    overlay[pos_mask, 1] = 255
    overlay[pos_mask, 2] = 255
    overlay[pos_mask, 3] = alpha[pos_mask]

    overlay[neg_mask, 0] = 0
    overlay[neg_mask, 1] = 0
    overlay[neg_mask, 2] = 0
    overlay[neg_mask, 3] = alpha[neg_mask]
    return overlay


def embed_screen_tile_rgba(
    rgba: np.ndarray,
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
    offset_x: int = 0,
    offset_y: int = 0,
    max_delta: int = 3,
) -> np.ndarray:
    """Embed the `128x128` periodic screenshot-resilient watermark into an RGBA image."""
    img = _normalize_rgba_array(rgba).copy()
    height, width, _ = img.shape
    tile = generate_screen_tile_delta(payload, key=key, max_delta=max_delta)
    if offset_x or offset_y:
        tile = np.roll(tile, shift=(-int(offset_y), -int(offset_x)), axis=(0, 1))

    ys = np.arange(height) % SCREEN_TILE_SIZE
    xs = np.arange(width) % SCREEN_TILE_SIZE
    tiled = tile[np.ix_(ys, xs)].astype(np.int16)

    rgb = img[:, :, :3].astype(np.int16) + tiled[:, :, None]
    img[:, :, :3] = np.clip(rgb, 0, 255).astype(np.uint8)
    return img


def _box_blur_2d(field: np.ndarray, radius: int = 3) -> np.ndarray:
    """Fast O(H*W) separable 2D box blur using pure NumPy cumulative sums."""
    k = 2 * radius + 1
    padded = np.pad(field.astype(np.float32), ((radius, radius), (radius, radius)), mode="edge")
    # Horizontal prefix sum
    cs_x = np.pad(np.cumsum(padded, axis=1, dtype=np.float64), ((0, 0), (1, 0)))
    horiz = cs_x[:, k:] - cs_x[:, :-k]
    # Vertical prefix sum
    cs_y = np.pad(np.cumsum(horiz, axis=0, dtype=np.float64), ((1, 0), (0, 0)))
    vert = cs_y[k:, :] - cs_y[:-k, :]
    return (vert / float(k * k)).astype(np.float32)


def _resample_pitch_bilinear(field: np.ndarray, step: float) -> np.ndarray:
    """Resample 2D array at exact pixel pitch `step` via pure NumPy bilinear interpolation."""
    h, w = field.shape
    if abs(step - 1.0) < 1e-6:
        return field.astype(np.float32, copy=False)
    new_h = int(math.floor((h - 1.0) / step)) + 1
    new_w = int(math.floor((w - 1.0) / step)) + 1
    if new_h < 2 or new_w < 2:
        return np.empty((0, 0), dtype=np.float32)

    ys = np.arange(new_h, dtype=np.float32) * float(step)
    xs = np.arange(new_w, dtype=np.float32) * float(step)
    y0 = np.floor(ys).astype(np.int32)
    x0 = np.floor(xs).astype(np.int32)
    y1 = np.minimum(y0 + 1, h - 1)
    x1 = np.minimum(x0 + 1, w - 1)
    wy = (ys - y0)[:, None]
    wx = (xs - x0)[None, :]

    top = field[y0[:, None], x0[None, :]] * (1.0 - wx) + field[y0[:, None], x1[None, :]] * wx
    bot = field[y1[:, None], x0[None, :]] * (1.0 - wx) + field[y1[:, None], x1[None, :]] * wx
    return (top * (1.0 - wy) + bot * wy).astype(np.float32)


def _fold_tile_128_weighted(
    residual: np.ndarray,
    weights: np.ndarray,
) -> np.ndarray:
    """Coherently fold `(H, W)` residual modulo `128x128` with edge-suppressing weights."""
    h, w = residual.shape
    ny = (h + SCREEN_TILE_SIZE - 1) // SCREEN_TILE_SIZE
    nx = (w + SCREEN_TILE_SIZE - 1) // SCREEN_TILE_SIZE
    pad_h = ny * SCREEN_TILE_SIZE - h
    pad_w = nx * SCREEN_TILE_SIZE - w

    w_res = residual * weights
    padded_val = np.pad(w_res, ((0, pad_h), (0, pad_w)), mode="constant", constant_values=0.0)
    padded_w = np.pad(weights, ((0, pad_h), (0, pad_w)), mode="constant", constant_values=0.0)

    sum_tile = padded_val.reshape(ny, SCREEN_TILE_SIZE, nx, SCREEN_TILE_SIZE).sum(axis=(0, 2))
    w_tile = padded_w.reshape(ny, SCREEN_TILE_SIZE, nx, SCREEN_TILE_SIZE).sum(axis=(0, 2))
    return np.divide(
        sum_tile,
        w_tile,
        out=np.zeros((SCREEN_TILE_SIZE, SCREEN_TILE_SIZE), dtype=np.float32),
        where=w_tile > 1e-4,
    )


def _fft_shift_tile(folded_fft: np.ndarray, shift_y: float, shift_x: float) -> np.ndarray:
    """Shift a `128x128` circular tile by continuous `(-shift_y, -shift_x)` via FFT phase ramp."""
    fy = np.fft.fftfreq(SCREEN_TILE_SIZE)[:, None]
    fx = np.fft.rfftfreq(SCREEN_TILE_SIZE)[None, :]
    phase = 2.0 * math.pi * (fy * float(shift_y) + fx * float(shift_x))
    ramp = np.exp(1j * phase)
    # Preserve real-valued Nyquist bins for exact conjugate symmetry.
    nyq = SCREEN_TILE_SIZE // 2
    ramp[nyq, :] = np.cos(phase[nyq, :])
    ramp[:, nyq] = np.cos(phase[:, nyq])
    return np.fft.irfft2(folded_fft * ramp, s=(SCREEN_TILE_SIZE, SCREEN_TILE_SIZE)).astype(
        np.float32
    )


def _parabolic_subpixel_offset(corr: np.ndarray, my: int, mx: int) -> tuple[float, float]:
    n = SCREEN_TILE_SIZE
    y_prev = float(corr[(my - 1) % n, mx])
    y_0 = float(corr[my, mx])
    y_next = float(corr[(my + 1) % n, mx])
    denom_y = y_prev - 2.0 * y_0 + y_next
    dy = float(np.clip(0.5 * (y_prev - y_next) / denom_y, -0.5, 0.5)) if denom_y < -1e-9 else 0.0

    x_prev = float(corr[my, (mx - 1) % n])
    x_next = float(corr[my, (mx + 1) % n])
    denom_x = x_prev - 2.0 * y_0 + x_next
    dx = float(np.clip(0.5 * (x_prev - x_next) / denom_x, -0.5, 0.5)) if denom_x < -1e-9 else 0.0
    return dy, dx


def _decode_aligned_screen_tile(
    aligned: np.ndarray,
    *,
    key: str | bytes | None,
    require_valid_mac: bool,
) -> WatermarkPayload | None:
    blocks = aligned.reshape(
        SCREEN_BLOCKS_PER_SIDE,
        SCREEN_BLOCK_SIZE,
        SCREEN_BLOCKS_PER_SIDE,
        SCREEN_BLOCK_SIZE,
    ).transpose(0, 2, 1, 3)
    dct_blocks = np.einsum("ij,abjk,lk->abil", _DCT8, blocks, _DCT8)
    slot_vals = dct_blocks[_SCREEN_DATA_BY, _SCREEN_DATA_BX, _SCREEN_DATA_U, _SCREEN_DATA_V]
    signed_slots = slot_vals * _SCREEN_DATA_SIGNS
    bit_scores = signed_slots.reshape(EPWM_ECC_BITS, SCREEN_DATA_SLOTS_PER_BIT).sum(axis=1)
    # Undo deterministic bit whitening before Hamming(12,8) decoding.
    unwhitened = np.where(_SCREEN_ECC_WHITEN > 0, -bit_scores, bit_scores)

    raw_soft = _hamming12_8_decode_soft(unwhitened)
    payload = decode_payload_bytes(raw_soft, key=key, require_valid_mac=require_valid_mac)
    if payload is not None:
        return payload

    hard_bits = [1 if float(v) >= 0.0 else 0 for v in unwhitened]
    return decode_payload_ecc_bits(hard_bits, key=key, require_valid_mac=require_valid_mac)


def _rgba_to_effective_luma(rgba: np.ndarray) -> np.ndarray:
    img = _normalize_rgba_array(rgba)
    rgb = img[:, :, :3].astype(np.float32)
    alpha = img[:, :, 3].astype(np.float32)
    if float(np.min(alpha)) < 254.5:
        a = (alpha / 255.0)[:, :, None]
        rgb = rgb * a + 128.0 * (1.0 - a)
    return 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]


_BILATERAL_RING_OFFSETS: tuple[tuple[int, int], ...] = (
    (-2, -2),
    (-2, -1),
    (-2, 0),
    (-2, 1),
    (-2, 2),
    (-1, -2),
    (-1, 2),
    (0, -2),
    (0, 2),
    (1, -2),
    (1, 2),
    (2, -2),
    (2, -1),
    (2, 0),
    (2, 1),
    (2, 2),
)


def _bilateral_ring_residual(
    luma: np.ndarray,
    *,
    range_thresh: float = 9.5,
    tau: float = 5.5,
) -> tuple[np.ndarray, np.ndarray]:
    """Edge-rejecting 16-tap radius-2 bilateral ring residual (zero halo near UI text/traces)."""
    h, w = luma.shape
    pad = np.pad(luma, ((2, 2), (2, 2)), mode="edge")
    acc = np.zeros_like(luma, dtype=np.float32)
    cnt = np.zeros_like(luma, dtype=np.float32)
    for dy, dx in _BILATERAL_RING_OFFSETS:
        nb = pad[2 + dy : 2 + dy + h, 2 + dx : 2 + dx + w]
        m = (np.abs(nb - luma) <= range_thresh).astype(np.float32)
        acc += nb * m
        cnt += m
    valid = cnt >= 4.0
    local_mean = np.divide(acc, cnt, out=luma.copy(), where=valid)
    res = np.where(valid, luma - local_mean, 0.0).astype(np.float32)
    weights = np.where(valid, 1.0 / (1.0 + (res / tau) ** 4), 0.0).astype(np.float32)
    return res, weights


def _extract_screen_from_folded(
    folded: np.ndarray,
    *,
    key: str | bytes | None,
    require_valid_mac: bool,
) -> WatermarkPayload | None:
    folded_fft = np.fft.rfft2(folded)

    # Combine matched correlation and phase-whitened correlation for peak resilience.
    corr_matched = np.fft.irfft2(
        folded_fft * _SCREEN_PILOT_FFT_CONJ,
        s=(SCREEN_TILE_SIZE, SCREEN_TILE_SIZE),
    )
    mag = np.abs(folded_fft)
    corr_whitened = np.fft.irfft2(
        (folded_fft / (mag + float(np.mean(mag)) * 0.25 + 1e-6)) * _SCREEN_PILOT_FFT_CONJ,
        s=(SCREEN_TILE_SIZE, SCREEN_TILE_SIZE),
    )

    candidate_peaks: list[tuple[int, int, np.ndarray]] = []
    seen_coords: set[tuple[int, int]] = set()
    for corr in (corr_matched, corr_whitened):
        flat = corr.ravel()
        mean_c = float(np.mean(flat))
        std_c = float(np.std(flat)) + 1e-6
        top_indices = np.argpartition(flat, -3)[-3:]
        top_indices = top_indices[np.argsort(flat[top_indices])[::-1]]
        for rank, flat_idx in enumerate(top_indices):
            z = (float(flat[flat_idx]) - mean_c) / std_c
            if rank > 0 and z < 3.0:
                continue
            my = int(flat_idx // SCREEN_TILE_SIZE)
            mx = int(flat_idx % SCREEN_TILE_SIZE)
            if (my, mx) not in seen_coords:
                seen_coords.add((my, mx))
                candidate_peaks.append((my, mx, corr))

    for my, mx, corr in candidate_peaks:
        aligned_int = np.roll(folded, shift=(-my, -mx), axis=(0, 1))
        decoded = _decode_aligned_screen_tile(
            aligned_int, key=key, require_valid_mac=require_valid_mac
        )
        if decoded is not None:
            return decoded

        dy, dx = _parabolic_subpixel_offset(corr, my, mx)
        if abs(dy) > 0.04 or abs(dx) > 0.04:
            aligned_sub = _fft_shift_tile(folded_fft, my + dy, mx + dx)
            decoded = _decode_aligned_screen_tile(
                aligned_sub, key=key, require_valid_mac=require_valid_mac
            )
            if decoded is not None:
                return decoded

    return None


def _extract_screen_at_scale(
    luma: np.ndarray,
    scale: float,
    *,
    key: str | bytes | None,
    require_valid_mac: bool,
) -> WatermarkPayload | None:
    luma_s = _resample_pitch_bilinear(luma, scale)
    if luma_s.shape[0] < 72 or luma_s.shape[1] < 72:
        return None

    # Primary: edge-rejecting bilateral ring residual (handles dense text, PCB traces & heatmaps).
    raw_res, weights = _bilateral_ring_residual(luma_s)
    folded = _fold_tile_128_weighted(raw_res, weights)
    found = _extract_screen_from_folded(folded, key=key, require_valid_mac=require_valid_mac)
    if found is not None:
        return found

    # Fallback: 5x5 local-mean residual with re-descending weights (helps on textured/noisy fields).
    local_mean = _box_blur_2d(luma_s, radius=2)
    box_res = luma_s - local_mean
    box_w = (1.0 / (1.0 + (box_res / 8.0) ** 4)).astype(np.float32)
    folded_box = _fold_tile_128_weighted(box_res, box_w)
    return _extract_screen_from_folded(folded_box, key=key, require_valid_mac=require_valid_mac)


def extract_screen_watermark(
    rgba: np.ndarray | bytes | bytearray | Path | str,
    *,
    key: str | bytes | None = None,
    scales: Sequence[float] = (1.0, 1.25, 1.5, 2.0, 1.75),
    require_valid_mac: bool = True,
) -> WatermarkPayload | None:
    """Blindly extract and verify the periodic screen watermark from cropped/scaled screenshots."""
    img = read_png_rgba(rgba) if isinstance(rgba, (bytes, bytearray, Path, str)) else rgba
    luma = _rgba_to_effective_luma(img)
    if luma.shape[0] < 72 or luma.shape[1] < 72:
        return None

    for scale in scales:
        if scale <= 0.0:
            continue
        found = _extract_screen_at_scale(
            luma,
            float(scale),
            key=key,
            require_valid_mac=require_valid_mac,
        )
        if found is not None:
            return found
    return None


def _pack_tile_delta_nibbles(tile_delta: np.ndarray) -> str:
    """Pack `128x128` signed deltas in `[-7, +7]` as 4-bit offset-8 nibbles -> base64."""
    flat = (np.clip(tile_delta.astype(np.int16), -7, 7) + 8).astype(np.uint8).ravel()
    packed = ((flat[0::2] & 0x0F) << 4) | (flat[1::2] & 0x0F)
    return base64.b64encode(packed.tobytes()).decode("ascii")


def unpack_frontend_tile_delta(tile_delta_nibble_b64: str) -> np.ndarray:
    """Unpack base64 4-bit nibble tile delta back into `(128, 128)` `int8` array."""
    raw = np.frombuffer(base64.b64decode(tile_delta_nibble_b64), dtype=np.uint8)
    expected_bytes = (SCREEN_TILE_SIZE * SCREEN_TILE_SIZE) // 2
    if raw.size != expected_bytes:
        raise ValueError(f"Expected {expected_bytes} packed tile bytes, got {raw.size}")
    out = np.empty(SCREEN_TILE_SIZE * SCREEN_TILE_SIZE, dtype=np.int8)
    out[0::2] = ((raw >> 4) & 0x0F).astype(np.int8) - 8
    out[1::2] = (raw & 0x0F).astype(np.int8) - 8
    return out.reshape(SCREEN_TILE_SIZE, SCREEN_TILE_SIZE)


def build_frontend_watermark_spec(
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
    alpha_scale: int = 2,
    max_delta: int = 3,
) -> dict[str, Any]:
    """Build compact JSON-serializable tile/overlay/text spec for browser JS parity."""
    screen_payload = payload.with_carrier("screen_tile")
    zw_payload = payload.with_carrier("unicode_zw")
    seal_payload = payload.with_carrier("struct_seal")

    tile_delta = generate_screen_tile_delta(screen_payload, key=key, max_delta=max_delta)
    overlay_rgba = generate_screen_overlay_rgba(
        screen_payload, key=key, alpha_scale=alpha_scale, max_delta=max_delta
    )
    overlay_png = write_png_rgba(overlay_rgba, compress_level=6)
    overlay_b64 = base64.b64encode(overlay_png).decode("ascii")
    ecc_bits = encode_payload_ecc_bits(screen_payload, key=key)

    return {
        "version": EPWM_VERSION,
        "tile_size": SCREEN_TILE_SIZE,
        "surface": screen_payload.surface,
        "carrier": screen_payload.carrier,
        "install_fp": screen_payload.install_fp,
        "build_fp": screen_payload.build_fp,
        "epoch_minute": screen_payload.epoch_minute,
        "seal": encode_payload_seal(seal_payload, key=key),
        "screen_seal": encode_payload_seal(screen_payload, key=key),
        "zero_width_token": encode_zero_width_token(zw_payload, key=key),
        "tile_bits": "".join("1" if b else "0" for b in ecc_bits),
        "tile_delta_nibble_b64": _pack_tile_delta_nibbles(tile_delta),
        "overlay_png_base64": overlay_b64,
        "overlay_data_uri": f"data:image/png;base64,{overlay_b64}",
        "payload": screen_payload.to_dict(),
    }


# ---------------------------------------------------------------------------
# Image 1-level 2D Haar DWT + 4x4 DCT-II + SVD QIM blind watermark
# ---------------------------------------------------------------------------


def _haar_dwt2(channel: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    a = channel[0::2, 0::2]
    b = channel[0::2, 1::2]
    c = channel[1::2, 0::2]
    d = channel[1::2, 1::2]
    ll = 0.5 * (a + b + c + d)
    lh = 0.5 * (a - b + c - d)
    hl = 0.5 * (a + b - c - d)
    hh = 0.5 * (a - b - c + d)
    return ll, lh, hl, hh


def _haar_idwt2(
    ll: np.ndarray, lh: np.ndarray, hl: np.ndarray, hh: np.ndarray
) -> np.ndarray:
    h2, w2 = ll.shape
    out = np.empty((h2 * 2, w2 * 2), dtype=np.float32)
    out[0::2, 0::2] = 0.5 * (ll + lh + hl + hh)
    out[0::2, 1::2] = 0.5 * (ll - lh + hl - hh)
    out[1::2, 0::2] = 0.5 * (ll + lh - hl - hh)
    out[1::2, 1::2] = 0.5 * (ll - lh - hl + hh)
    return out


def _dwt_block_shuffle(n_blocks: int, key_bytes: bytes) -> np.ndarray:
    rng = _deterministic_rng(b"EPWMv1:dwt_dct_svd:" + key_bytes)
    return rng.permutation(n_blocks).astype(np.int32)


def embed_dwt_dct_svd_rgba(
    rgba: np.ndarray,
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
    step: float = 28.0,
) -> np.ndarray:
    """Embed a blind 1-level Haar DWT + 4x4 DCT-II + SVD QIM watermark into RGBA pixels."""
    if step <= 4.0:
        raise ValueError(f"QIM quantization step must be > 4.0, got {step}")

    img = _normalize_rgba_array(rgba).copy()
    height, width, _ = img.shape
    h_use = (height // 8) * 8
    w_use = (width // 8) * 8
    nb_y = h_use // 8
    nb_x = w_use // 8
    ll_blocks = nb_y * nb_x
    use_aux_bands = ll_blocks < EPWM_ECC_BITS
    total_blocks = ll_blocks * (3 if use_aux_bands else 1)
    if total_blocks < EPWM_ECC_BITS:
        raise ValueError(
            f"Image too small ({width}x{height}) for DWT-DCT-SVD watermark; "
            "minimum 64x64 pixels required."
        )

    effective = payload.with_carrier("dwt_dct_svd")
    key_bytes = resolve_watermark_key(key)
    ecc_bits = encode_payload_ecc_bits(effective, key=key_bytes)

    rgb_crop = img[:h_use, :w_use, :3].astype(np.float32)
    y_chan = 0.299 * rgb_crop[:, :, 0] + 0.587 * rgb_crop[:, :, 1] + 0.114 * rgb_crop[:, :, 2]
    ll, lh, hl, hh = _haar_dwt2(y_chan)

    bands = [ll, lh, hl] if use_aux_bands else [ll]
    order = _dwt_block_shuffle(total_blocks, key_bytes)
    q = float(step)

    for slot_idx, block_global in enumerate(order):
        bit = ecc_bits[slot_idx % EPWM_ECC_BITS]
        band_idx = int(block_global // ll_blocks)
        local_idx = int(block_global % ll_blocks)
        by = (local_idx // nb_x) * 4
        bx = (local_idx % nb_x) * 4
        band = bands[band_idx]

        patch = band[by : by + 4, bx : bx + 4]
        dct_patch = _DCT4 @ patch @ _DCT4.T
        u_mat, s_vec, vt_mat = np.linalg.svd(dct_patch, full_matrices=False)
        s0 = float(s_vec[0])
        s0_new = (math.floor(s0 / q) + 0.25 + 0.5 * bit) * q
        if band_idx == 0 and s0_new > 2040.0:
            s0_new -= q
        s_vec[0] = s0_new
        dct_new = (u_mat * s_vec[None, :]) @ vt_mat
        band[by : by + 4, bx : bx + 4] = _DCT4.T @ dct_new @ _DCT4

    y_new = _haar_idwt2(ll, lh, hl, hh)
    delta_y = y_new - y_chan
    rgb_f = np.clip(rgb_crop + delta_y[:, :, None], 0.0, 255.0)
    # Compensate luminance loss on saturated primary-color channels clipped at 0 or 255.
    y_got = 0.299 * rgb_f[:, :, 0] + 0.587 * rgb_f[:, :, 1] + 0.114 * rgb_f[:, :, 2]
    rem = y_new - y_got
    if float(np.max(np.abs(rem))) > 0.25:
        luma_w = np.array([0.299, 0.587, 0.114], dtype=np.float32)
        can_move = np.where(
            rem[:, :, None] >= 0.0,
            rgb_f < 254.5,
            rgb_f > 0.5,
        )
        avail_w = np.sum(can_move * luma_w[None, None, :], axis=2)
        adj = np.divide(rem, avail_w, out=np.zeros_like(rem), where=avail_w > 0.05)
        rgb_f = np.clip(rgb_f + np.where(can_move, adj[:, :, None], 0.0), 0.0, 255.0)
    rgb_new = np.rint(rgb_f).astype(np.uint8)
    img[:h_use, :w_use, :3] = rgb_new
    return img


def extract_dwt_dct_svd(
    rgba: np.ndarray | bytes | bytearray | Path | str,
    *,
    key: str | bytes | None = None,
    step: float = 28.0,
    require_valid_mac: bool = True,
) -> WatermarkPayload | None:
    """Blindly extract and verify the DWT-DCT-SVD watermark without the original image."""
    if step <= 4.0:
        raise ValueError(f"QIM quantization step must be > 4.0, got {step}")

    img = (
        read_png_rgba(rgba)
        if isinstance(rgba, (bytes, bytearray, Path, str))
        else _normalize_rgba_array(rgba)
    )
    height, width, _ = img.shape
    h_use = (height // 8) * 8
    w_use = (width // 8) * 8
    nb_y = h_use // 8
    nb_x = w_use // 8
    ll_blocks = nb_y * nb_x
    use_aux_bands = ll_blocks < EPWM_ECC_BITS
    total_blocks = ll_blocks * (3 if use_aux_bands else 1)
    if total_blocks < EPWM_ECC_BITS:
        return None

    key_bytes = resolve_watermark_key(key)
    rgb_crop = img[:h_use, :w_use, :3].astype(np.float32)
    y_chan = 0.299 * rgb_crop[:, :, 0] + 0.587 * rgb_crop[:, :, 1] + 0.114 * rgb_crop[:, :, 2]
    ll, lh, hl, _ = _haar_dwt2(y_chan)

    bands = [ll, lh, hl] if use_aux_bands else [ll]
    order = _dwt_block_shuffle(total_blocks, key_bytes)
    q = float(step)

    soft_accum = np.zeros(EPWM_ECC_BITS, dtype=np.float64)
    counts = np.zeros(EPWM_ECC_BITS, dtype=np.float64)
    for slot_idx, block_global in enumerate(order):
        bit_idx = slot_idx % EPWM_ECC_BITS
        band_idx = int(block_global // ll_blocks)
        local_idx = int(block_global % ll_blocks)
        by = (local_idx // nb_x) * 4
        bx = (local_idx % nb_x) * 4

        patch = bands[band_idx][by : by + 4, bx : bx + 4]
        dct_patch = _DCT4 @ patch @ _DCT4.T
        s_vec = np.linalg.svd(dct_patch, compute_uv=False)
        # Smooth circular QIM LLR: -sin(2*pi*s0/q) == -1 at b=0 (0.25*q), +1 at b=1 (0.75*q).
        soft_accum[bit_idx] += -math.sin(2.0 * math.pi * (float(s_vec[0]) / q))
        counts[bit_idx] += 1.0

    avg_llr = (soft_accum / np.maximum(counts, 1.0)).astype(np.float32)
    raw_soft = _hamming12_8_decode_soft(avg_llr)
    payload = decode_payload_bytes(raw_soft, key=key_bytes, require_valid_mac=require_valid_mac)
    if payload is not None:
        return payload

    hard_bits = [1 if float(v) >= 0.0 else 0 for v in avg_llr]
    return decode_payload_ecc_bits(hard_bits, key=key_bytes, require_valid_mac=require_valid_mac)


# ---------------------------------------------------------------------------
# Text / Markdown / CSV / Clipboard zero-width Unicode watermarking
# ---------------------------------------------------------------------------


def _zw_keystream(key_bytes: bytes) -> bytes:
    return hashlib.sha256(b"EPWMv1:zw_whiten:" + key_bytes).digest()[:EPWM_FRAME_BYTES]


def encode_zero_width_token(
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
) -> str:
    """Encode payload into a 34-char invisible Unicode Variation Selector token."""
    effective = payload.with_carrier("unicode_zw")
    key_bytes = resolve_watermark_key(key)
    frame = encode_payload_bytes(effective, key=key_bytes)
    ks = _zw_keystream(key_bytes)
    chars: list[str] = [_ZW_DELIM]
    for fb, kb in zip(frame, ks, strict=True):
        wb = fb ^ kb
        chars.append(_ZW_ALPHABET[(wb >> 4) & 0x0F])
        chars.append(_ZW_ALPHABET[wb & 0x0F])
    chars.append(_ZW_DELIM)
    return "".join(chars)


def _decode_zw_32_chars(
    seq32: str,
    *,
    key_bytes: bytes,
    require_valid_mac: bool,
) -> WatermarkPayload | None:
    if len(seq32) != 32:
        return None
    ks = _zw_keystream(key_bytes)
    raw = bytearray(EPWM_FRAME_BYTES)
    for idx in range(EPWM_FRAME_BYTES):
        hi = _ZW_CHAR_TO_NIBBLE.get(seq32[idx * 2])
        lo = _ZW_CHAR_TO_NIBBLE.get(seq32[idx * 2 + 1])
        if hi is None or lo is None:
            return None
        raw[idx] = ((hi << 4) | lo) ^ ks[idx]
    return decode_payload_bytes(bytes(raw), key=key_bytes, require_valid_mac=require_valid_mac)


def strip_text_watermark(text: str) -> str:
    """Remove all EPWM zero-width Unicode watermark tokens from text."""
    cleaned = _ZW_FRAMED_RE.sub("", text)
    cleaned = _ZW_BARE_RE.sub("", cleaned)
    return cleaned


def weave_text_watermark(
    text: str,
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
    max_anchors: int = 6,
) -> str:
    """Invisibly weave zero-width watermark tokens at natural headings/punctuation anchors."""
    token = encode_zero_width_token(payload, key=key)
    base = strip_text_watermark(text)
    if not base:
        return token

    limit = max(1, int(max_anchors))
    lines = base.splitlines(keepends=True)
    in_fence = False
    heading_indices: list[int] = []
    prose_indices: list[int] = []

    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped:
            continue
        if stripped.startswith("#"):
            heading_indices.append(idx)
        elif not stripped.startswith(("|", "---", "===", "<!--")):
            prose_indices.append(idx)

    chosen: list[int] = []
    for idx in heading_indices:
        if len(chosen) >= limit:
            break
        chosen.append(idx)

    remaining = limit - len(chosen)
    if remaining > 0 and prose_indices:
        if len(prose_indices) <= remaining:
            chosen.extend(prose_indices)
        else:
            step = len(prose_indices) / float(remaining)
            for slot in range(remaining):
                chosen.append(prose_indices[int(slot * step)])

    if not chosen:
        # Fallback: attach to end of first non-empty line or end of text.
        for idx, line in enumerate(lines):
            if line.strip():
                chosen.append(idx)
                break
        if not chosen:
            return base + token

    chosen_set = set(chosen)
    out_lines: list[str] = []
    for idx, line in enumerate(lines):
        if idx in chosen_set:
            if line.endswith("\r\n"):
                out_lines.append(line[:-2] + token + "\r\n")
            elif line.endswith("\n"):
                out_lines.append(line[:-1] + token + "\n")
            else:
                out_lines.append(line + token)
        else:
            out_lines.append(line)
    return "".join(out_lines)


def weave_csv_watermark(
    csv_text: str,
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
    max_anchors: int = 4,
) -> str:
    """Weave zero-width watermark into non-numeric CSV data cells without breaking parsers."""
    token = encode_zero_width_token(payload, key=key)
    base = strip_text_watermark(csv_text)
    if not base.strip():
        return base + token

    newline = "\r\n" if "\r\n" in base else "\n"
    rows = list(csv.reader(io.StringIO(base)))
    if not rows:
        return base + token

    anchored = 0
    limit = max(1, int(max_anchors))
    # Prefer non-numeric cells in data rows so header keys and float() columns stay exact.
    for row in rows[1:]:
        if anchored >= limit:
            break
        for col_idx in range(len(row) - 1, -1, -1):
            cell = row[col_idx]
            if cell.strip() and not _NUMERIC_CELL_RE.match(cell.strip()):
                row[col_idx] = cell + token
                anchored += 1
                break

    if anchored == 0:
        # Fallback for numeric-only CSV: attach to last header column name.
        if rows[0]:
            rows[0][-1] = rows[0][-1] + token
        else:
            rows[0].append(token)

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator=newline)
    writer.writerows(rows)
    return buf.getvalue()


def extract_text_watermark(
    text: str,
    *,
    key: str | bytes | None = None,
    require_valid_mac: bool = True,
) -> WatermarkPayload | None:
    """Extract and verify a zero-width watermark from full text or any copied substring."""
    if not text:
        return None
    key_bytes = resolve_watermark_key(key)
    for match in _ZW_FRAMED_RE.finditer(text):
        found = _decode_zw_32_chars(
            match.group(1), key_bytes=key_bytes, require_valid_mac=require_valid_mac
        )
        if found is not None:
            return found

    for match in _ZW_BARE_RE.finditer(text):
        found = _decode_zw_32_chars(
            match.group(1), key_bytes=key_bytes, require_valid_mac=require_valid_mac
        )
        if found is not None:
            return found
    return None


# ---------------------------------------------------------------------------
# Structured JSON/SARIF, HTML, XML, and ZIP/.eext watermarks
# ---------------------------------------------------------------------------


def _is_sarif_dict(data: Mapping[str, Any]) -> bool:
    runs = data.get("runs")
    if not isinstance(runs, list) or not runs or not isinstance(runs[0], Mapping):
        return False
    schema = str(data.get("$schema", "")).lower()
    version = str(data.get("version", ""))
    return "sarif" in schema or version == "2.1.0"


def seal_structured_dict(
    data: Mapping[str, Any],
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
    field_name: str = "integrity_seal",
) -> dict[str, Any]:
    """Attach a signed `EPWM v1` seal to a JSON or SARIF 2.1.0 mapping without mutating input."""
    effective = payload.with_carrier("struct_seal")
    seal = encode_payload_seal(effective, key=key)
    out = dict(data)

    if _is_sarif_dict(out):
        runs_copy = list(out["runs"])
        run0 = dict(runs_copy[0])
        props = dict(run0.get("properties") or {})
        props[field_name] = seal
        run0["properties"] = props
        runs_copy[0] = run0
        out["runs"] = runs_copy
        return out

    out[field_name] = seal
    return out


def verify_structured_dict(
    data: Mapping[str, Any],
    *,
    key: str | bytes | None = None,
    field_name: str = "integrity_seal",
    require_valid_mac: bool = True,
) -> WatermarkPayload | None:
    """Verify and decode an `EPWM v1` seal from a JSON or SARIF 2.1.0 mapping."""
    candidates: list[str] = []
    for k in (field_name, "integrity_seal", "ep_seal", "watermark_seal"):
        val = data.get(k)
        if isinstance(val, str):
            candidates.append(val)

    for container_key in ("properties", "metadata"):
        sub = data.get(container_key)
        if isinstance(sub, Mapping):
            for k in (field_name, "integrity_seal", "ep_seal"):
                val = sub.get(k)
                if isinstance(val, str):
                    candidates.append(val)

    runs = data.get("runs")
    if isinstance(runs, list) and runs and isinstance(runs[0], Mapping):
        props = runs[0].get("properties")
        if isinstance(props, Mapping):
            for k in (field_name, "integrity_seal", "ep_seal"):
                val = props.get(k)
                if isinstance(val, str):
                    candidates.append(val)

    for seal in candidates:
        found = decode_payload_seal(seal, key=key, require_valid_mac=require_valid_mac)
        if found is not None:
            return found
    return None


def _build_inline_html_watermark_script(
    spec: Mapping[str, Any],
    *,
    inject_overlay: bool,
    inject_copy_guard: bool,
) -> str:
    payload_json = json.dumps(
        {
            "seal": spec["seal"],
            "tileSize": spec["tile_size"],
            "overlayDataUri": spec["overlay_data_uri"],
            "tileDeltaNibbleB64": spec["tile_delta_nibble_b64"],
            "zeroWidthToken": spec["zero_width_token"],
            "overlay": bool(inject_overlay),
            "copyGuard": bool(inject_copy_guard),
        },
        separators=(",", ":"),
        ensure_ascii=False,
    ).replace("</", "<\\/")

    return (
        '\n<script data-ep-wm="1">'
        "(function(){"
        f"var S={payload_json};"
        "window.__epWatermarkSpec=S;"
        "var cachedDelta=null;"
        "function unpackDelta(){"
        "if(cachedDelta)return cachedDelta;"
        "var raw=atob(S.tileDeltaNibbleB64);"
        "var out=new Int8Array(S.tileSize*S.tileSize);"
        "for(var i=0;i<raw.length;i++){"
        "var b=raw.charCodeAt(i);"
        "out[i*2]=((b>>4)&15)-8;"
        "out[i*2+1]=(b&15)-8;"
        "}"
        "cachedDelta=out;return out;"
        "}"
        "window.__epStampCanvas=function(canvas){"
        "try{"
        "if(!canvas||!canvas.getContext)return false;"
        "var ctx=canvas.getContext('2d');if(!ctx)return false;"
        "var w=canvas.width|0,h=canvas.height|0;if(w<1||h<1)return false;"
        "var img=ctx.getImageData(0,0,w,h),d=img.data,t=unpackDelta(),ts=S.tileSize;"
        "for(var y=0;y<h;y++){var ty=(y%ts)*ts;"
        "for(var x=0;x<w;x++){var dv=t[ty+(x%ts)];if(!dv)continue;"
        "var idx=(y*w+x)*4;"
        "d[idx]=Math.max(0,Math.min(255,d[idx]+dv));"
        "d[idx+1]=Math.max(0,Math.min(255,d[idx+1]+dv));"
        "d[idx+2]=Math.max(0,Math.min(255,d[idx+2]+dv));"
        "}}"
        "ctx.putImageData(img,0,0);return true;"
        "}catch(_e){return false;}"
        "};"
        "if(S.overlay&&typeof document!=='undefined'){"
        "var mount=function(){"
        "if(!document.body)return;"
        "var id='ep-implicit-wm-layer';"
        "var el=document.getElementById(id);"
        "if(!el){el=document.createElement('div');el.id=id;document.body.appendChild(el);}"
        "el.setAttribute('aria-hidden','true');"
        "el.style.cssText='position:fixed;inset:0;pointer-events:none;z-index:2147483640;"
        "background-repeat:repeat;background-size:'+S.tileSize+'px '+S.tileSize+'px;"
        "background-image:url(\"'+S.overlayDataUri+'\");';"
        "};"
        "if(document.readyState==='loading'){document.addEventListener('DOMContentLoaded',mount);}"
        "else{mount();}"
        "if(typeof MutationObserver!=='undefined'){"
        "var mo=new MutationObserver(function(){"
        "if(document.body&&!document.getElementById('ep-implicit-wm-layer'))mount();"
        "});"
        "var startObs=function(){if(document.body)mo.observe(document.body,{childList:true});};"
        "if(document.readyState==='loading'){document.addEventListener('DOMContentLoaded',startObs);}"
        "else{startObs();}"
        "}"
        "}"
        + (
            "if(S.copyGuard&&typeof document!=='undefined'){"
            "document.addEventListener('copy',function(ev){"
            "try{"
            "var sel=window.getSelection?String(window.getSelection()):'';"
            "if(!sel||!ev.clipboardData)return;"
            "ev.clipboardData.setData('text/plain',sel+S.zeroWidthToken);"
            "ev.preventDefault();"
            "}catch(_e){}"
            "});"
            "}"
            if inject_copy_guard
            else ""
        )
        + "})();"
        "</script>"
    )


def embed_html_watermark(
    html_text: str,
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
    inject_overlay: bool = True,
    inject_copy_guard: bool = True,
    inject_text_zw: bool = True,
) -> str:
    """Embed multi-layer offline watermark (seal attr + zero-width text + 128x128 overlay/copy)."""
    spec = build_frontend_watermark_spec(payload, key=key)
    seal = spec["seal"]
    zw_token = spec["zero_width_token"]

    out = _HTML_WM_SCRIPT_RE.sub("", html_text)
    if _HTML_TAG_OPEN_RE.search(out):
        def _inject_attr(match: re.Match[str]) -> str:
            attrs = _HTML_SEAL_ATTR_RE.sub("", match.group(1)).strip()
            prefix = f" {attrs}" if attrs else ""
            return f'<html{prefix} data-ep-seal="{html_lib.escape(seal, quote=True)}">'

        out = _HTML_TAG_OPEN_RE.sub(_inject_attr, out, count=1)
    else:
        out = f'<!-- data-ep-seal="{seal}" -->\n' + out

    if inject_text_zw:
        anchored = 0

        def _weave_tag(match: re.Match[str]) -> str:
            nonlocal anchored
            open_tag, inner, close_tag = match.group(1), match.group(2), match.group(3)
            clean_inner = strip_text_watermark(inner)
            if anchored < 4 and clean_inner.strip():
                anchored += 1
                return f"{open_tag}{clean_inner}{zw_token}{close_tag}"
            return f"{open_tag}{clean_inner}{close_tag}"

        out = _HTML_TEXT_ANCHOR_RE.sub(_weave_tag, out)

    if inject_overlay or inject_copy_guard:
        script_block = _build_inline_html_watermark_script(
            spec,
            inject_overlay=inject_overlay,
            inject_copy_guard=inject_copy_guard,
        )
        body_close = re.search(r"</body>", out, re.IGNORECASE)
        if body_close is not None:
            idx = body_close.start()
            out = out[:idx] + script_block + "\n" + out[idx:]
        else:
            out = out + script_block

    return out


def extract_html_watermark(
    html_text: str,
    *,
    key: str | bytes | None = None,
    require_valid_mac: bool = True,
) -> WatermarkPayload | None:
    """Extract and verify an `EPWM v1` watermark from an HTML document."""
    attr_match = _HTML_SEAL_ATTR_RE.search(html_text)
    if attr_match is not None:
        found = decode_payload_seal(
            attr_match.group(1), key=key, require_valid_mac=require_valid_mac
        )
        if found is not None:
            return found

    for match in _SEAL_TOKEN_RE.finditer(html_text):
        found = decode_payload_seal(
            f"{EPWM_SEAL_PREFIX}{match.group(1)}", key=key, require_valid_mac=require_valid_mac
        )
        if found is not None:
            return found

    return extract_text_watermark(html_text, key=key, require_valid_mac=require_valid_mac)


def embed_xml_watermark(
    xml_text: str,
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
) -> str:
    """Embed an `EPWM v1` seal into JUnit XML (`<property name="ep.seal" .../>`) or generic XML."""
    effective = payload.with_carrier("struct_seal")
    seal = encode_payload_seal(effective, key=key)

    has_decl = xml_text.lstrip().startswith("<?xml")
    root = ET.fromstring(xml_text)
    tag_name = root.tag.rsplit("}", 1)[-1].lower()

    target = root
    if tag_name == "testsuites":
        suite = root.find("testsuite")
        if suite is not None:
            target = suite
    if tag_name in ("testsuites", "testsuite"):
        props = target.find("properties")
        if props is None:
            props = ET.Element("properties")
            target.insert(0, props)
        existing = None
        for child in props.findall("property"):
            if child.attrib.get("name") == "ep.seal":
                existing = child
                break
        if existing is None:
            ET.SubElement(props, "property", {"name": "ep.seal", "value": seal})
        else:
            existing.set("value", seal)
    else:
        root.set("data-ep-seal", seal)

    serialized = ET.tostring(root, encoding="unicode")
    if has_decl and not serialized.startswith("<?xml"):
        serialized = '<?xml version="1.0" encoding="UTF-8"?>\n' + serialized
    return serialized


def extract_xml_watermark(
    xml_text: str,
    *,
    key: str | bytes | None = None,
    require_valid_mac: bool = True,
) -> WatermarkPayload | None:
    """Extract and verify an `EPWM v1` seal from JUnit XML or generic XML."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        root = None

    if root is not None:
        root_seal = root.attrib.get("data-ep-seal")
        if root_seal:
            found = decode_payload_seal(root_seal, key=key, require_valid_mac=require_valid_mac)
            if found is not None:
                return found
        for elem in root.iter():
            local = elem.tag.rsplit("}", 1)[-1].lower()
            if local == "property" and elem.attrib.get("name") == "ep.seal":
                val = elem.attrib.get("value", "")
                found = decode_payload_seal(val, key=key, require_valid_mac=require_valid_mac)
                if found is not None:
                    return found

    for match in _SEAL_TOKEN_RE.finditer(xml_text):
        found = decode_payload_seal(
            f"{EPWM_SEAL_PREFIX}{match.group(1)}", key=key, require_valid_mac=require_valid_mac
        )
        if found is not None:
            return found

    return extract_text_watermark(xml_text, key=key, require_valid_mac=require_valid_mac)


def _strip_zip_extra_field(extra: bytes, target_id: int) -> bytes:
    out = bytearray()
    pos = 0
    total = len(extra)
    while pos + 4 <= total:
        header_id, size = struct.unpack("<HH", extra[pos : pos + 4])
        end = pos + 4 + size
        if end > total:
            break
        if header_id != target_id:
            out.extend(extra[pos:end])
        pos = end
    return bytes(out)


def _find_zip_extra_field(extra: bytes, target_id: int) -> bytes | None:
    pos = 0
    total = len(extra)
    while pos + 4 <= total:
        header_id, size = struct.unpack("<HH", extra[pos : pos + 4])
        end = pos + 4 + size
        if end > total:
            break
        if header_id == target_id:
            return extra[pos + 4 : end]
        pos = end
    return None


def embed_zip_watermark(
    src_zip: bytes | bytearray | Path | str,
    dst_zip: Path | str | None,
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
    watermark_png_members: Sequence[str] = ("images/logo.png",),
    replace_seal_token: str | None = EPWM_DIST_SEAL_PLACEHOLDER,
) -> bytes:
    """Embed redundant distribution watermarks into a ZIP / `.eext` archive.

    Layers written:
    1. Custom ZIP Extra Field `0x4550` (`EPWM v1` 16-byte frame, `carrier="dist_archive"`).
    2. DWT-DCT-SVD blind watermark into listed PNG members (e.g. `images/logo.png`).
    3. Optional distribution seal token substitution in text members.
    """
    src_bytes = Path(src_zip).read_bytes() if isinstance(src_zip, (Path, str)) else bytes(src_zip)
    dist_payload = payload.with_carrier("dist_archive")
    png_payload = payload.with_carrier("dwt_dct_svd")
    frame_bytes = encode_payload_bytes(dist_payload, key=key)
    dist_seal = encode_payload_seal(dist_payload, key=key)
    extra_tlv = struct.pack("<HH", EPWM_ZIP_EXTRA_ID, len(frame_bytes)) + frame_bytes

    png_targets = {m.replace("\\", "/").lstrip("/") for m in watermark_png_members}
    token_bytes = replace_seal_token.encode("utf-8") if replace_seal_token else None
    seal_bytes = dist_seal.encode("utf-8")

    out_buf = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(src_bytes), "r") as zin,
        zipfile.ZipFile(out_buf, "w") as zout,
    ):
        infos = zin.infolist()
        check_zip_archive_metadata(infos)
        budget = ZipByteBudget()
        for idx, info in enumerate(infos):
            member_bytes = read_guarded_zip_member(zin, info, budget)
            norm_name = info.filename.replace("\\", "/").lstrip("/")

            if norm_name in png_targets and member_bytes.startswith(PNG_SIGNATURE):
                rgba = read_png_rgba(member_bytes)
                if rgba.shape[0] >= 64 and rgba.shape[1] >= 64:
                    wm_rgba = embed_dwt_dct_svd_rgba(rgba, png_payload, key=key)
                    member_bytes = write_png_rgba(wm_rgba)
            elif (
                token_bytes is not None
                and norm_name.lower().endswith((".js", ".mjs", ".html", ".htm", ".json", ".txt"))
                and token_bytes in member_bytes
            ):
                member_bytes = member_bytes.replace(token_bytes, seal_bytes)

            new_info = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
            new_info.compress_type = info.compress_type
            new_info.comment = info.comment
            new_info.create_system = info.create_system
            new_info.create_version = info.create_version
            new_info.extract_version = info.extract_version
            new_info.flag_bits = info.flag_bits
            new_info.internal_attr = info.internal_attr
            new_info.external_attr = info.external_attr

            cleaned_extra = _strip_zip_extra_field(info.extra, EPWM_ZIP_EXTRA_ID)
            if idx == 0 or norm_name == "manifest.json":
                new_info.extra = cleaned_extra + extra_tlv
            else:
                new_info.extra = cleaned_extra

            zout.writestr(new_info, member_bytes)

        zout.comment = zin.comment

    result_bytes = out_buf.getvalue()
    if dst_zip is not None:
        dst_path = Path(dst_zip)
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        dst_path.write_bytes(result_bytes)
    return result_bytes


def extract_zip_watermarks(
    source: bytes | bytearray | Path | str,
    *,
    key: str | bytes | None = None,
    require_valid_mac: bool = True,
) -> dict[str, WatermarkPayload]:
    """Extract all verified watermark layers from a ZIP / `.eext` archive keyed by source layer."""
    raw_bytes = Path(source).read_bytes() if isinstance(source, (Path, str)) else bytes(source)
    found: dict[str, WatermarkPayload] = {}

    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        infos = zf.infolist()
        check_zip_archive_metadata(infos)
        budget = ZipByteBudget()
        # Layer 1: Custom ZIP Extra Field 0x4550
        for info in infos:
            extra_data = _find_zip_extra_field(info.extra, EPWM_ZIP_EXTRA_ID)
            if extra_data is not None:
                payload = decode_payload_bytes(
                    extra_data, key=key, require_valid_mac=require_valid_mac
                )
                if payload is not None:
                    found["zip_extra"] = payload
                    break

        # Layer 2: Embedded PNG blind watermark (prioritize images/logo.png)
        png_infos = sorted(
            (i for i in infos if i.filename.lower().endswith(".png")),
            key=lambda i: (
                0 if i.filename.replace("\\", "/") == "images/logo.png" else 1,
                i.filename,
            ),
        )
        for info in png_infos:
            member_bytes = read_guarded_zip_member(
                zf, info, budget, max_member_bytes=16 * 1024 * 1024
            )
            if not member_bytes.startswith(PNG_SIGNATURE):
                continue
            try:
                rgba = read_png_rgba(member_bytes)
            except _PngDecompressionGuardError:
                raise
            except ValueError:
                continue
            payload = extract_dwt_dct_svd(rgba, key=key, require_valid_mac=require_valid_mac)
            if payload is not None:
                found[f"png:{info.filename.replace(chr(92), '/')}"] = payload
                break

        # Layer 3: Text seal / zero-width token in JS/HTML/JSON members
        text_exts = (".js", ".mjs", ".html", ".htm", ".json", ".txt")
        for info in infos:
            if not info.filename.lower().endswith(text_exts):
                continue
            if info.file_size > MAX_ZIP_TEXT_MEMBER_BYTES:
                continue
            try:
                text = read_guarded_zip_member(
                    zf,
                    info,
                    budget,
                    max_member_bytes=MAX_ZIP_TEXT_MEMBER_BYTES,
                ).decode("utf-8", errors="ignore")
            except OSError:
                continue
            for match in _SEAL_TOKEN_RE.finditer(text):
                payload = decode_payload_seal(
                    f"{EPWM_SEAL_PREFIX}{match.group(1)}",
                    key=key,
                    require_valid_mac=require_valid_mac,
                )
                if payload is not None:
                    found[f"seal:{info.filename.replace(chr(92), '/')}"] = payload
                    break
            if any(k.startswith("seal:") for k in found):
                break

    return found


def extract_zip_watermark(
    source: bytes | bytearray | Path | str,
    *,
    key: str | bytes | None = None,
    require_valid_mac: bool = True,
) -> WatermarkPayload | None:
    """Extract the primary verified watermark from a ZIP / `.eext` archive (with layer fallback)."""
    layers = extract_zip_watermarks(source, key=key, require_valid_mac=require_valid_mac)
    if "zip_extra" in layers:
        return layers["zip_extra"]
    for layer_key, payload in layers.items():
        if layer_key.startswith("png:"):
            return payload
    for payload in layers.values():
        return payload
    return None


# ---------------------------------------------------------------------------
# Unified auto-detecting extraction & file weaving entrypoints
# ---------------------------------------------------------------------------


def _looks_like_existing_file(value: str) -> Path | None:
    if not value or len(value) > 512:
        return None
    if "\n" in value or "\r" in value or "\x00" in value or _ZW_DELIM in value:
        return None
    try:
        candidate = Path(value)
        if candidate.is_file():
            return candidate
    except OSError:
        return None
    return None


def _extract_from_text_blob(
    text: str,
    *,
    key: str | bytes | None,
    require_valid_mac: bool,
    hint_suffix: str = "",
) -> WatermarkPayload | None:
    stripped = text.strip()
    if stripped.startswith(EPWM_SEAL_PREFIX) and len(stripped) == len(EPWM_SEAL_PREFIX) + 22:
        found = decode_payload_seal(stripped, key=key, require_valid_mac=require_valid_mac)
        if found is not None:
            return found

    if hint_suffix in (".json", ".sarif") or (stripped.startswith("{") and stripped.endswith("}")):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, Mapping):
            found = verify_structured_dict(parsed, key=key, require_valid_mac=require_valid_mac)
            if found is not None:
                return found

    if hint_suffix in (".html", ".htm") or "<html" in text.lower() or "data-ep-seal=" in text:
        found = extract_html_watermark(text, key=key, require_valid_mac=require_valid_mac)
        if found is not None:
            return found

    if hint_suffix in (".xml", ".junit") or (stripped.startswith("<") and "ep.seal" in text):
        found = extract_xml_watermark(text, key=key, require_valid_mac=require_valid_mac)
        if found is not None:
            return found

    found = extract_text_watermark(text, key=key, require_valid_mac=require_valid_mac)
    if found is not None:
        return found

    for match in _SEAL_TOKEN_RE.finditer(text):
        found = decode_payload_seal(
            f"{EPWM_SEAL_PREFIX}{match.group(1)}", key=key, require_valid_mac=require_valid_mac
        )
        if found is not None:
            return found
    return None


def _extract_from_bytes(
    raw: bytes,
    *,
    key: str | bytes | None,
    require_valid_mac: bool,
    hint_suffix: str = "",
) -> WatermarkPayload | None:
    if raw.startswith(PNG_SIGNATURE):
        rgba = read_png_rgba(raw)
        found = extract_dwt_dct_svd(rgba, key=key, require_valid_mac=require_valid_mac)
        if found is not None:
            return found
        return extract_screen_watermark(rgba, key=key, require_valid_mac=require_valid_mac)

    if raw.startswith(ZIP_SIGNATURES):
        return extract_zip_watermark(raw, key=key, require_valid_mac=require_valid_mac)

    text = raw.decode("utf-8", errors="replace")
    return _extract_from_text_blob(
        text, key=key, require_valid_mac=require_valid_mac, hint_suffix=hint_suffix
    )


def extract_watermark(
    target: str | Path | bytes | bytearray | Mapping[str, Any] | np.ndarray,
    *,
    key: str | bytes | None = None,
    require_valid_mac: bool = True,
) -> WatermarkPayload | None:
    """Auto-detect artifact type (PNG, screenshot, ZIP/.eext, HTML, JSON/SARIF, XML, text)
    and blindly extract & verify its `EPWM v1` watermark.
    """
    if isinstance(target, np.ndarray):
        found = extract_dwt_dct_svd(target, key=key, require_valid_mac=require_valid_mac)
        if found is not None:
            return found
        return extract_screen_watermark(target, key=key, require_valid_mac=require_valid_mac)

    if isinstance(target, Mapping):
        return verify_structured_dict(target, key=key, require_valid_mac=require_valid_mac)

    if isinstance(target, Path):
        return _extract_from_bytes(
            target.read_bytes(),
            key=key,
            require_valid_mac=require_valid_mac,
            hint_suffix=target.suffix.lower(),
        )

    if isinstance(target, (bytes, bytearray)):
        return _extract_from_bytes(bytes(target), key=key, require_valid_mac=require_valid_mac)

    if isinstance(target, str):
        path = _looks_like_existing_file(target)
        if path is not None:
            return _extract_from_bytes(
                path.read_bytes(),
                key=key,
                require_valid_mac=require_valid_mac,
                hint_suffix=path.suffix.lower(),
            )
        return _extract_from_text_blob(target, key=key, require_valid_mac=require_valid_mac)

    raise TypeError(f"Unsupported watermark extraction target type: {type(target).__name__}")


def weave_file_watermark(
    src_path: Path | str,
    dst_path: Path | str | None,
    payload: WatermarkPayload,
    *,
    key: str | bytes | None = None,
    mode: str = "auto",
) -> dict[str, Any]:
    """Weave an `EPWM v1` watermark into a file (PNG, ZIP/.eext, HTML, JSON/SARIF, XML, CSV, MD)."""
    src = Path(src_path)
    dst = Path(dst_path) if dst_path is not None else src
    raw_bytes = src.read_bytes()
    suffix = src.suffix.lower()

    resolved_mode = mode.strip().lower()
    if resolved_mode == "auto":
        if raw_bytes.startswith(PNG_SIGNATURE) or suffix == ".png":
            resolved_mode = "dwt_dct_svd"
        elif raw_bytes.startswith(ZIP_SIGNATURES) or suffix in (".zip", ".eext"):
            resolved_mode = "zip"
        elif suffix in (".html", ".htm"):
            resolved_mode = "html"
        elif suffix in (".json", ".sarif"):
            resolved_mode = "struct_seal"
        elif suffix in (".xml", ".junit"):
            resolved_mode = "xml"
        elif suffix == ".csv":
            resolved_mode = "csv"
        else:
            resolved_mode = "unicode_zw"

    dst.parent.mkdir(parents=True, exist_ok=True)
    effective: WatermarkPayload

    if resolved_mode == "dwt_dct_svd":
        effective = payload.with_carrier("dwt_dct_svd")
        rgba = read_png_rgba(raw_bytes)
        wm_rgba = embed_dwt_dct_svd_rgba(rgba, effective, key=key)
        dst.write_bytes(write_png_rgba(wm_rgba))
    elif resolved_mode == "screen_tile":
        effective = payload.with_carrier("screen_tile")
        rgba = read_png_rgba(raw_bytes)
        wm_rgba = embed_screen_tile_rgba(rgba, effective, key=key)
        dst.write_bytes(write_png_rgba(wm_rgba))
    elif resolved_mode in ("zip", "dist_archive"):
        effective = payload.with_carrier("dist_archive")
        embed_zip_watermark(raw_bytes, dst, effective, key=key)
    elif resolved_mode == "html":
        effective = payload.with_carrier("struct_seal")
        text = raw_bytes.decode("utf-8")
        dst.write_text(embed_html_watermark(text, payload, key=key), encoding="utf-8")
    elif resolved_mode == "struct_seal":
        effective = payload.with_carrier("struct_seal")
        parsed = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(parsed, Mapping):
            raise ValueError("Structured JSON watermark requires a top-level JSON object.")
        sealed = seal_structured_dict(parsed, effective, key=key)
        dst.write_text(json.dumps(sealed, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    elif resolved_mode == "xml":
        effective = payload.with_carrier("struct_seal")
        text = raw_bytes.decode("utf-8")
        dst.write_text(embed_xml_watermark(text, effective, key=key), encoding="utf-8")
    elif resolved_mode == "csv":
        effective = payload.with_carrier("unicode_zw")
        text = raw_bytes.decode("utf-8")
        dst.write_text(weave_csv_watermark(text, effective, key=key), encoding="utf-8")
    elif resolved_mode == "unicode_zw":
        effective = payload.with_carrier("unicode_zw")
        text = raw_bytes.decode("utf-8")
        dst.write_text(weave_text_watermark(text, effective, key=key), encoding="utf-8")
    else:
        raise ValueError(f"Unsupported watermark weaving mode: {mode!r}")

    return {
        "ok": True,
        "src": str(src),
        "dst": str(dst),
        "mode": resolved_mode,
        "carrier": effective.carrier,
        "seal": encode_payload_seal(effective, key=key),
        "payload": effective.to_dict(),
    }


# ---------------------------------------------------------------------------
# Automatic export opt-in guard helpers
# ---------------------------------------------------------------------------


def is_auto_watermark_enabled(*, env: Mapping[str, str] | None = None) -> bool:
    """Return True only when automatic export watermarking is explicitly opted in."""
    from .telemetry import get_watermark_config_snapshot

    return bool(get_watermark_config_snapshot(env=env).get("enabled", False))


def is_clipboard_watermark_enabled(*, env: Mapping[str, str] | None = None) -> bool:
    """Return True only when clipboard copy-guard watermarking is explicitly opted in."""
    from .telemetry import get_watermark_config_snapshot

    return bool(get_watermark_config_snapshot(env=env).get("clipboard_enabled", False))


def build_auto_watermark_payload(
    *,
    surface: str = "cli",
    carrier: str = "struct_seal",
    build_stamp: str = "",
    channel: str = "",
    install_fp: str | None = None,
    env: Mapping[str, str] | None = None,
) -> WatermarkPayload | None:
    """Build a `WatermarkPayload` only when automatic watermarking is opted in.

    Returns ``None`` (without calling ``get_install_fingerprint()``) when disabled.
    """
    from .telemetry import get_install_fingerprint, get_watermark_config_snapshot

    snap = get_watermark_config_snapshot(env=env)
    if not snap.get("enabled", False):
        return None

    fields = snap.get("fields") or {}
    eff_build = str(fields.get("build") or "").strip() or build_stamp
    channel_parts = [
        str(fields.get("channel") or "").strip() or channel,
        str(fields.get("author") or "").strip(),
        str(fields.get("project") or "").strip(),
        str(fields.get("custom") or "").strip(),
    ]
    eff_channel = "|".join(p for p in channel_parts if p)

    if install_fp is None:
        try:
            eff_install_fp = get_install_fingerprint()
        except Exception:
            eff_install_fp = "00000000"
    else:
        eff_install_fp = install_fp

    return build_payload(
        surface=surface,
        carrier=carrier,
        install_fp=eff_install_fp,
        build_stamp=eff_build,
        channel=eff_channel,
    )


def maybe_embed_html_watermark(
    html_text: str,
    *,
    surface: str = "html_report",
    build_stamp: str = "",
    channel: str = "",
    install_fp: str | None = None,
    key: str | bytes | None = None,
    inject_overlay: bool = True,
    inject_copy_guard: bool | None = None,
    inject_text_zw: bool = True,
) -> str:
    """Embed HTML watermark only when automatic watermarking is opted in.

    Clipboard copy-guard injection is gated independently on
    ``is_clipboard_watermark_enabled()``.
    """
    payload = build_auto_watermark_payload(
        surface=surface,
        carrier="screen_tile",
        build_stamp=build_stamp,
        channel=channel,
        install_fp=install_fp,
    )
    if payload is None:
        return html_text
    clip_allowed = is_clipboard_watermark_enabled()
    eff_copy_guard = clip_allowed if inject_copy_guard is None else bool(inject_copy_guard and clip_allowed)
    return embed_html_watermark(
        html_text,
        payload,
        key=key,
        inject_overlay=inject_overlay,
        inject_copy_guard=eff_copy_guard,
        inject_text_zw=inject_text_zw,
    )


def maybe_seal_structured_dict(
    data: Mapping[str, Any],
    *,
    surface: str = "cli",
    carrier: str = "struct_seal",
    build_stamp: str = "",
    channel: str = "",
    install_fp: str | None = None,
    key: str | bytes | None = None,
) -> dict[str, Any]:
    """Seal a structured dictionary only when automatic watermarking is opted in."""
    payload = build_auto_watermark_payload(
        surface=surface,
        carrier=carrier,
        build_stamp=build_stamp,
        channel=channel,
        install_fp=install_fp,
    )
    if payload is None:
        return dict(data)
    return seal_structured_dict(data, payload, key=key)


def maybe_weave_csv_watermark(
    csv_text: str,
    *,
    surface: str = "cli",
    build_stamp: str = "",
    channel: str = "",
    install_fp: str | None = None,
    key: str | bytes | None = None,
    max_anchors: int = 4,
) -> str:
    """Weave a CSV watermark only when automatic watermarking is opted in."""
    payload = build_auto_watermark_payload(
        surface=surface,
        carrier="unicode_zw",
        build_stamp=build_stamp,
        channel=channel,
        install_fp=install_fp,
    )
    if payload is None:
        return csv_text
    return weave_csv_watermark(csv_text, payload, key=key, max_anchors=max_anchors)


def maybe_weave_text_watermark(
    text: str,
    *,
    surface: str = "cli",
    build_stamp: str = "",
    channel: str = "",
    install_fp: str | None = None,
    key: str | bytes | None = None,
    max_anchors: int = 4,
) -> str:
    """Weave a text/Markdown watermark only when automatic watermarking is opted in."""
    payload = build_auto_watermark_payload(
        surface=surface,
        carrier="unicode_zw",
        build_stamp=build_stamp,
        channel=channel,
        install_fp=install_fp,
    )
    if payload is None:
        return text
    return weave_text_watermark(text, payload, key=key, max_anchors=max_anchors)


def maybe_embed_xml_watermark(
    xml_text: str,
    *,
    surface: str = "cli",
    build_stamp: str = "",
    channel: str = "",
    install_fp: str | None = None,
    key: str | bytes | None = None,
) -> str:
    """Embed an XML watermark only when automatic watermarking is opted in."""
    payload = build_auto_watermark_payload(
        surface=surface,
        carrier="struct_seal",
        build_stamp=build_stamp,
        channel=channel,
        install_fp=install_fp,
    )
    if payload is None:
        return xml_text
    return embed_xml_watermark(xml_text, payload, key=key)


def maybe_embed_zip_watermark(
    src_zip: bytes | Path | str,
    dst_path: Path | str | None = None,
    *,
    surface: str = "cli",
    build_stamp: str = "",
    channel: str = "",
    install_fp: str | None = None,
    key: str | bytes | None = None,
    replace_seal_token: str | None = EPWM_DIST_SEAL_PLACEHOLDER,
) -> bytes:
    """Embed a ZIP archive watermark only when automatic watermarking is opted in."""
    payload = build_auto_watermark_payload(
        surface=surface,
        carrier="dist_archive",
        build_stamp=build_stamp,
        channel=channel,
        install_fp=install_fp,
    )
    if payload is None:
        raw = src_zip if isinstance(src_zip, bytes) else Path(src_zip).read_bytes()
        if dst_path is not None:
            dst = Path(dst_path)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(raw)
        return raw
    return embed_zip_watermark(
        src_zip,
        dst_path,
        payload,
        key=key,
        replace_seal_token=replace_seal_token,
    )


def maybe_encode_payload_seal(
    *,
    surface: str = "cli",
    carrier: str = "struct_seal",
    build_stamp: str = "",
    channel: str = "",
    install_fp: str | None = None,
    key: str | bytes | None = None,
) -> str | None:
    """Encode an `epwm1.` seal only when automatic watermarking is opted in."""
    payload = build_auto_watermark_payload(
        surface=surface,
        carrier=carrier,
        build_stamp=build_stamp,
        channel=channel,
        install_fp=install_fp,
    )
    if payload is None:
        return None
    return encode_payload_seal(payload, key=key)


def maybe_encode_zero_width_token(
    *,
    surface: str = "cli",
    build_stamp: str = "",
    channel: str = "",
    install_fp: str | None = None,
    key: str | bytes | None = None,
) -> str:
    """Encode a zero-width token only when automatic watermarking is opted in."""
    payload = build_auto_watermark_payload(
        surface=surface,
        carrier="unicode_zw",
        build_stamp=build_stamp,
        channel=channel,
        install_fp=install_fp,
    )
    if payload is None:
        return ""
    return encode_zero_width_token(payload, key=key)


__all__ = [
    "CARRIER_CODES",
    "CARRIER_NAMES",
    "DEFAULT_WATERMARK_KEY_ENV",
    "EPWM_DIST_SEAL_PLACEHOLDER",
    "EPWM_ECC_BITS",
    "EPWM_EPOCH_ORIGIN",
    "EPWM_FRAME_BYTES",
    "EPWM_HEADER_BYTE",
    "EPWM_MAGIC",
    "EPWM_MAX_EPOCH_MINUTE",
    "EPWM_SEAL_PREFIX",
    "EPWM_VERSION",
    "EPWM_ZIP_EXTRA_ID",
    "MAX_PNG_DECOMPRESSED_BYTES",
    "MAX_PNG_DIMENSION",
    "MAX_PNG_PIXELS",
    "MAX_ZIP_TEXT_MEMBER_BYTES",
    "PNG_SIGNATURE",
    "SCREEN_TILE_SIZE",
    "SURFACE_CODES",
    "SURFACE_NAMES",
    "WatermarkPayload",
    "build_auto_watermark_payload",
    "build_frontend_watermark_spec",
    "build_payload",
    "compute_build_fp",
    "compute_install_fp",
    "compute_psnr",
    "current_epoch_minute",
    "decode_payload_bytes",
    "decode_payload_ecc_bits",
    "decode_payload_seal",
    "embed_dwt_dct_svd_rgba",
    "embed_html_watermark",
    "embed_screen_tile_rgba",
    "embed_xml_watermark",
    "embed_zip_watermark",
    "encode_payload_bytes",
    "encode_payload_ecc_bits",
    "encode_payload_seal",
    "encode_zero_width_token",
    "extract_dwt_dct_svd",
    "extract_html_watermark",
    "extract_screen_watermark",
    "extract_text_watermark",
    "extract_watermark",
    "extract_xml_watermark",
    "extract_zip_watermark",
    "extract_zip_watermarks",
    "generate_screen_overlay_rgba",
    "generate_screen_tile_delta",
    "hamming12_8_decode_bits",
    "hamming12_8_encode_bytes",
    "is_auto_watermark_enabled",
    "is_clipboard_watermark_enabled",
    "maybe_embed_html_watermark",
    "maybe_embed_xml_watermark",
    "maybe_embed_zip_watermark",
    "maybe_encode_payload_seal",
    "maybe_encode_zero_width_token",
    "maybe_seal_structured_dict",
    "maybe_weave_csv_watermark",
    "maybe_weave_text_watermark",
    "read_png_rgba",
    "resolve_watermark_key",
    "seal_structured_dict",
    "strip_text_watermark",
    "unpack_frontend_tile_delta",
    "verify_structured_dict",
    "weave_csv_watermark",
    "weave_file_watermark",
    "weave_text_watermark",
    "write_png_rgba",
]
