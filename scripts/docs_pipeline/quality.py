"""Zero-Pillow quality gates for PNG screenshots, FFmpeg videos, and live DOM state."""

from __future__ import annotations

import json
import re
import struct
import subprocess
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from .doctor import find_ffmpeg_binaries
from .schema import ExpectedUiState

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
HARD_MAX_BYTES = 2 * 1024 * 1024  # Strictly < 2 MiB per repo hygiene guard

_COLOR_TYPE_CHANNELS: dict[int, int] = {
    0: 1,  # Grayscale
    2: 3,  # RGB
    3: 1,  # Indexed palette
    4: 2,  # Grayscale + Alpha
    6: 4,  # RGBA
}

_ADAM7_PASSES: tuple[tuple[int, int, int, int], ...] = (
    (0, 0, 8, 8),
    (0, 4, 8, 8),
    (4, 0, 8, 4),
    (0, 2, 4, 4),
    (2, 0, 4, 2),
    (0, 1, 2, 2),
    (1, 0, 2, 1),
)


@dataclass(slots=True)
class QualityReport:
    ok: bool
    checks: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _unfilter_scanlines(
    raw: bytes,
    width: int,
    height: int,
    channels: int,
    bit_depth: int,
) -> np.ndarray:
    """Unfilter PNG scanlines (filter types 0-4) and return packed byte array per row."""
    bits_per_pixel = channels * bit_depth
    row_bytes = (width * bits_per_pixel + 7) // 8
    bpp = max(1, (bits_per_pixel + 7) // 8)
    expected_len = height * (1 + row_bytes)
    if len(raw) < expected_len:
        raise ValueError(
            f"Truncated PNG IDAT stream: expected >= {expected_len} bytes, got {len(raw)}"
        )

    out = bytearray(height * row_bytes)
    prior = memoryview(bytearray(row_bytes))
    mv_raw = memoryview(raw)
    mv_out = memoryview(out)

    for y in range(height):
        src_start = y * (1 + row_bytes)
        ftype = raw[src_start]
        row_in = mv_raw[src_start + 1 : src_start + 1 + row_bytes]
        dst_start = y * row_bytes
        row_out = mv_out[dst_start : dst_start + row_bytes]

        if ftype == 0:  # None
            row_out[:] = row_in
        elif ftype == 1:  # Sub
            # Exact vectorized Sub unfiltering per byte lane
            if row_bytes % bpp == 0:
                arr = np.frombuffer(row_in, dtype=np.uint8).reshape(-1, bpp)
                recon = np.cumsum(arr, axis=0, dtype=np.uint16) & 0xFF
                row_out[:] = recon.astype(np.uint8).tobytes()
            else:
                for x in range(row_bytes):
                    left = row_out[x - bpp] if x >= bpp else 0
                    row_out[x] = (row_in[x] + left) & 0xFF
        elif ftype == 2:  # Up
            arr_in = np.frombuffer(row_in, dtype=np.uint8)
            arr_up = np.frombuffer(prior, dtype=np.uint8)
            row_out[:] = ((arr_in.astype(np.uint16) + arr_up) & 0xFF).astype(np.uint8).tobytes()
        elif ftype == 3:  # Average
            for x in range(bpp):
                row_out[x] = (row_in[x] + (prior[x] >> 1)) & 0xFF
            for x in range(bpp, row_bytes):
                row_out[x] = (row_in[x] + ((row_out[x - bpp] + prior[x]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for x in range(bpp):
                row_out[x] = (row_in[x] + prior[x]) & 0xFF
            for x in range(bpp, row_bytes):
                a = row_out[x - bpp]
                b = prior[x]
                c = prior[x - bpp]
                p = a + b - c
                pa = p - a if p >= a else a - p
                pb = p - b if p >= b else b - p
                pc = p - c if p >= c else c - p
                if pa <= pb and pa <= pc:
                    pr = a
                elif pb <= pc:
                    pr = b
                else:
                    pr = c
                row_out[x] = (row_in[x] + pr) & 0xFF
        else:
            raise ValueError(f"Unsupported PNG scanline filter type: {ftype}")

        prior = row_out

    return np.frombuffer(out, dtype=np.uint8).reshape(height, row_bytes)


def _unpack_pass_pixels(
    scan_bytes: np.ndarray,
    width: int,
    height: int,
    color_type: int,
    bit_depth: int,
    palette: np.ndarray | None,
) -> np.ndarray:
    """Convert unfiltered scanline bytes into an (height, width, 3) uint8 RGB array."""
    channels = _COLOR_TYPE_CHANNELS[color_type]

    if bit_depth < 8:
        # Unpack 1/2/4-bit samples (MSB first)
        samples_per_byte = 8 // bit_depth
        mask = (1 << bit_depth) - 1
        shifts = [8 - bit_depth * (k + 1) for k in range(samples_per_byte)]
        expanded = np.empty((height, scan_bytes.shape[1] * samples_per_byte), dtype=np.uint8)
        for idx, shift in enumerate(shifts):
            expanded[:, idx::samples_per_byte] = (scan_bytes >> shift) & mask
        samples = expanded[:, : width * channels].reshape(height, width, channels)
        if color_type == 0:
            scale = 255 // mask
            gray = (samples[:, :, 0].astype(np.uint16) * scale).astype(np.uint8)
            return np.repeat(gray[:, :, np.newaxis], 3, axis=2)
        if color_type == 3:
            if palette is None:
                raise ValueError("PNG color_type=3 missing PLTE chunk")
            indices = np.clip(samples[:, :, 0], 0, len(palette) - 1)
            return palette[indices]
        raise ValueError(f"Unsupported sub-byte color_type={color_type} bit_depth={bit_depth}")

    if bit_depth == 8:
        pixels = scan_bytes[:, : width * channels].reshape(height, width, channels)
    elif bit_depth == 16:
        # Big-endian 16-bit: take high byte for 8-bit RGB normalization
        hi = scan_bytes[:, 0 : width * channels * 2 : 2]
        pixels = hi.reshape(height, width, channels)
    else:
        raise ValueError(f"Unsupported PNG bit_depth={bit_depth}")

    if color_type == 0:
        return np.repeat(pixels[:, :, :1], 3, axis=2)
    if color_type == 2:
        return pixels[:, :, :3].copy()
    if color_type == 3:
        if palette is None:
            raise ValueError("PNG color_type=3 missing PLTE chunk")
        indices = np.clip(pixels[:, :, 0], 0, len(palette) - 1)
        return palette[indices]
    if color_type == 4:
        return np.repeat(pixels[:, :, :1], 3, axis=2)
    if color_type == 6:
        return pixels[:, :, :3].copy()

    raise ValueError(f"Unsupported PNG color_type={color_type}")


def decode_png_rgb(png_path: Path) -> tuple[np.ndarray, int, int]:
    """Decode a PNG file using pure Python stdlib + NumPy (zero Pillow).

    Supports color types 0, 2, 3, 4, 6; bit depths 1, 2, 4, 8, 16;
    scanline filters 0-4 (None, Sub, Up, Average, Paeth); and non-interlaced
    as well as Adam7-interlaced images.

    Returns ``(rgb_array, width, height)`` where ``rgb_array`` has shape
    ``(height, width, 3)`` and dtype ``np.uint8``.
    """
    raw = png_path.read_bytes()
    if len(raw) < 8 or raw[:8] != PNG_SIGNATURE:
        raise ValueError(f"Invalid PNG signature: {png_path}")

    pos = 8
    width = 0
    height = 0
    bit_depth = 0
    color_type = -1
    compression = 0
    filter_method = 0
    interlace = 0
    saw_ihdr = False
    palette: np.ndarray | None = None
    idat_chunks: list[bytes] = []

    while pos + 12 <= len(raw):
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8]
        chunk_end = pos + 8 + length
        if chunk_end + 4 > len(raw):
            raise ValueError(f"Truncated PNG chunk in {png_path}")
        chunk_data = raw[pos + 8 : chunk_end]

        if ctype == b"IHDR":
            if len(chunk_data) < 13:
                raise ValueError(f"Invalid IHDR chunk in {png_path}")
            (
                width,
                height,
                bit_depth,
                color_type,
                compression,
                filter_method,
                interlace,
            ) = struct.unpack(">IIBBBBB", chunk_data[:13])
            saw_ihdr = True
        elif ctype == b"PLTE":
            if len(chunk_data) % 3 != 0 or not chunk_data:
                raise ValueError(f"Invalid PLTE chunk in {png_path}")
            palette = np.frombuffer(chunk_data, dtype=np.uint8).reshape(-1, 3).copy()
        elif ctype == b"IDAT":
            idat_chunks.append(chunk_data)
        elif ctype == b"IEND":
            break

        pos = chunk_end + 4

    if not saw_ihdr or width <= 0 or height <= 0:
        raise ValueError(f"Invalid or missing PNG IHDR in {png_path}")
    if color_type not in _COLOR_TYPE_CHANNELS:
        raise ValueError(f"Unsupported PNG color type {color_type} in {png_path}")
    if bit_depth not in (1, 2, 4, 8, 16):
        raise ValueError(f"Unsupported PNG bit depth {bit_depth} in {png_path}")
    if compression != 0 or filter_method != 0:
        raise ValueError(
            f"Unsupported PNG compression/filter method ({compression}/{filter_method})"
        )
    if not idat_chunks:
        raise ValueError(f"PNG contains no IDAT chunks: {png_path}")

    decompressed = zlib.decompress(b"".join(idat_chunks))
    channels = _COLOR_TYPE_CHANNELS[color_type]

    if interlace == 0:
        scan_bytes = _unfilter_scanlines(decompressed, width, height, channels, bit_depth)
        rgb = _unpack_pass_pixels(scan_bytes, width, height, color_type, bit_depth, palette)
        return rgb, width, height

    if interlace == 1:
        rgb = np.zeros((height, width, 3), dtype=np.uint8)
        offset = 0
        for row_start, col_start, row_step, col_step in _ADAM7_PASSES:
            pw = (width - col_start + col_step - 1) // col_step
            ph = (height - row_start + row_step - 1) // row_step
            if pw <= 0 or ph <= 0:
                continue
            row_bytes = (pw * channels * bit_depth + 7) // 8
            pass_len = ph * (1 + row_bytes)
            pass_raw = decompressed[offset : offset + pass_len]
            offset += pass_len
            scan_bytes = _unfilter_scanlines(pass_raw, pw, ph, channels, bit_depth)
            pass_rgb = _unpack_pass_pixels(scan_bytes, pw, ph, color_type, bit_depth, palette)
            rgb[row_start::row_step, col_start::col_step] = pass_rgb
        return rgb, width, height

    raise ValueError(f"Unsupported PNG interlace method {interlace} in {png_path}")


def _compute_luminance(rgb: np.ndarray) -> np.ndarray:
    return (
        0.299 * rgb[:, :, 0].astype(np.float32)
        + 0.587 * rgb[:, :, 1].astype(np.float32)
        + 0.114 * rgb[:, :, 2].astype(np.float32)
    )


def _compute_ssim_luminance(lum_a: np.ndarray, lum_b: np.ndarray) -> float:
    """Compute mean block-wise SSIM (8x8 blocks) using pure NumPy."""
    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2
    h, w = lum_a.shape
    bh = (h // 8) * 8
    bw = (w // 8) * 8
    if bh >= 8 and bw >= 8:
        a = lum_a[:bh, :bw].reshape(bh // 8, 8, bw // 8, 8).transpose(0, 2, 1, 3).reshape(-1, 64)
        b = lum_b[:bh, :bw].reshape(bh // 8, 8, bw // 8, 8).transpose(0, 2, 1, 3).reshape(-1, 64)
        mu_a = np.mean(a, axis=1)
        mu_b = np.mean(b, axis=1)
        da = a - mu_a[:, np.newaxis]
        db = b - mu_b[:, np.newaxis]
        var_a = np.mean(da * da, axis=1)
        var_b = np.mean(db * db, axis=1)
        cov = np.mean(da * db, axis=1)
        num = (2.0 * mu_a * mu_b + c1) * (2.0 * cov + c2)
        den = (mu_a * mu_a + mu_b * mu_b + c1) * (var_a + var_b + c2)
        return float(np.mean(num / np.maximum(den, 1e-12)))

    mu_a = float(np.mean(lum_a))
    mu_b = float(np.mean(lum_b))
    da = lum_a - mu_a
    db = lum_b - mu_b
    var_a = float(np.mean(da * da))
    var_b = float(np.mean(db * db))
    cov = float(np.mean(da * db))
    num = (2.0 * mu_a * mu_b + c1) * (2.0 * cov + c2)
    den = (mu_a * mu_a + mu_b * mu_b + c1) * (var_a + var_b + c2)
    return float(num / max(den, 1e-12))


def check_image_quality(
    png_path: Path,
    *,
    max_bytes: int = 716800,
    min_sharpness: float = 15.0,
    baseline_path: Path | None = None,
) -> QualityReport:
    """Validate screenshot file size, non-blank/non-solid content, sharpness, and optional diff."""
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    metrics: dict[str, Any] = {"path": str(png_path)}

    if not png_path.is_file():
        errors.append(f"Image file does not exist: {png_path}")
        checks.append({"name": "file_exists", "ok": False, "detail": str(png_path)})
        return QualityReport(
            ok=False, checks=checks, errors=errors, warnings=warnings, metrics=metrics
        )

    size_bytes = png_path.stat().st_size
    metrics["size_bytes"] = size_bytes
    size_ok = 0 < size_bytes <= max_bytes and size_bytes < HARD_MAX_BYTES
    checks.append(
        {
            "name": "file_size",
            "ok": size_ok,
            "size_bytes": size_bytes,
            "max_bytes": max_bytes,
            "hard_max_bytes": HARD_MAX_BYTES,
        }
    )
    if not size_ok:
        errors.append(
            f"Image size {size_bytes} bytes violates limits "
            f"(<= {max_bytes} and < {HARD_MAX_BYTES})"
        )

    try:
        rgb, width, height = decode_png_rgb(png_path)
    except Exception as exc:
        errors.append(f"Failed to decode PNG {png_path}: {exc}")
        checks.append({"name": "png_decode", "ok": False, "detail": str(exc)})
        return QualityReport(
            ok=False, checks=checks, errors=errors, warnings=warnings, metrics=metrics
        )

    metrics["width"] = width
    metrics["height"] = height
    checks.append({"name": "png_decode", "ok": True, "width": width, "height": height})

    # Blank / solid detection
    channel_stds = [float(v) for v in np.std(rgb.astype(np.float32), axis=(0, 1))]
    max_channel_std = max(channel_stds)
    mean_channel_std = float(sum(channel_stds) / 3.0)

    packed = (
        ((rgb[:, :, 0].astype(np.uint32) >> 3) << 10)
        | ((rgb[:, :, 1].astype(np.uint32) >> 3) << 5)
        | (rgb[:, :, 2].astype(np.uint32) >> 3)
    )
    quantized_colors = int(np.unique(packed).size)
    metrics["channel_std"] = mean_channel_std
    metrics["max_channel_std"] = max_channel_std
    metrics["channel_stds"] = channel_stds
    metrics["quantized_colors"] = quantized_colors

    non_blank_ok = max_channel_std > 5.0 and quantized_colors > 16
    checks.append(
        {
            "name": "non_blank_non_solid",
            "ok": non_blank_ok,
            "max_channel_std": max_channel_std,
            "mean_channel_std": mean_channel_std,
            "quantized_colors": quantized_colors,
        }
    )
    if not non_blank_ok:
        errors.append(
            f"Image appears blank or solid (max_channel_std={max_channel_std:.2f}, "
            f"quantized_colors={quantized_colors})"
        )

    # Sharpness via 3x3 Laplacian variance on luminance
    lum = _compute_luminance(rgb)
    if height >= 3 and width >= 3:
        lap = (
            lum[:-2, 1:-1]
            + lum[2:, 1:-1]
            + lum[1:-1, :-2]
            + lum[1:-1, 2:]
            - 4.0 * lum[1:-1, 1:-1]
        )
        sharpness = float(np.var(lap))
    else:
        sharpness = 0.0
    metrics["sharpness"] = sharpness
    sharpness_ok = sharpness >= min_sharpness
    checks.append(
        {
            "name": "sharpness",
            "ok": sharpness_ok,
            "sharpness": sharpness,
            "min_sharpness": min_sharpness,
        }
    )
    if not sharpness_ok:
        errors.append(
            f"Image sharpness {sharpness:.2f} is below minimum {min_sharpness:.2f}"
        )

    # Optional visual diff against baseline
    if baseline_path is not None:
        if not baseline_path.is_file():
            metrics["visual_diff"] = {"baseline_path": str(baseline_path), "exists": False}
        else:
            try:
                base_rgb, bw, bh = decode_png_rgb(baseline_path)
                if base_rgb.shape != rgb.shape:
                    metrics["visual_diff"] = {
                        "baseline_path": str(baseline_path),
                        "exists": True,
                        "same_dimensions": False,
                        "baseline_dims": [bw, bh],
                        "candidate_dims": [width, height],
                    }
                    warnings.append(
                        f"Baseline dimensions {[bw, bh]} differ from candidate {[width, height]}"
                    )
                else:
                    mae = float(
                        np.mean(
                            np.abs(rgb.astype(np.float32) - base_rgb.astype(np.float32))
                        )
                    )
                    ssim = _compute_ssim_luminance(lum, _compute_luminance(base_rgb))
                    identical_bytes = png_path.read_bytes() == baseline_path.read_bytes()
                    metrics["visual_diff"] = {
                        "baseline_path": str(baseline_path),
                        "exists": True,
                        "same_dimensions": True,
                        "mae": mae,
                        "ssim": ssim,
                        "identical_bytes": identical_bytes,
                    }
                    checks.append(
                        {
                            "name": "visual_diff",
                            "ok": True,
                            "mae": mae,
                            "ssim": ssim,
                            "identical_bytes": identical_bytes,
                        }
                    )
            except Exception as exc:
                warnings.append(f"Visual diff against {baseline_path} skipped: {exc}")

    return QualityReport(
        ok=len(errors) == 0,
        checks=checks,
        errors=errors,
        warnings=warnings,
        metrics=metrics,
    )


def _parse_fps(rate_text: str | None) -> float:
    if not rate_text:
        return 0.0
    if "/" in rate_text:
        num_s, den_s = rate_text.split("/", 1)
        try:
            num = float(num_s)
            den = float(den_s)
            return num / den if den > 0 else 0.0
        except ValueError:
            return 0.0
    try:
        return float(rate_text)
    except ValueError:
        return 0.0


def check_video_quality(
    video_path: Path,
    *,
    min_duration_s: float = 5.0,
    max_duration_s: float = 20.0,
    min_fps: float = 12.0,
    max_fps: float = 24.0,
    max_bytes: int = 1572864,
    max_static_stretch_s: float = 3.5,
) -> QualityReport:
    """Validate video duration, FPS, file size, valid frames, motion, and static stretch."""
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    metrics: dict[str, Any] = {"path": str(video_path)}

    if not video_path.is_file():
        errors.append(f"Video file does not exist: {video_path}")
        checks.append({"name": "file_exists", "ok": False})
        return QualityReport(
            ok=False, checks=checks, errors=errors, warnings=warnings, metrics=metrics
        )

    size_bytes = video_path.stat().st_size
    metrics["size_bytes"] = size_bytes
    size_ok = 0 < size_bytes <= max_bytes and size_bytes < HARD_MAX_BYTES
    checks.append(
        {
            "name": "file_size",
            "ok": size_ok,
            "size_bytes": size_bytes,
            "max_bytes": max_bytes,
            "hard_max_bytes": HARD_MAX_BYTES,
        }
    )
    if not size_ok:
        errors.append(
            f"Video size {size_bytes} bytes violates limits "
            f"(<= {max_bytes} and < {HARD_MAX_BYTES})"
        )

    ffmpeg_bin, ffprobe_bin = find_ffmpeg_binaries()
    if not ffmpeg_bin or not ffprobe_bin:
        errors.append(
            f"Missing FFmpeg/FFprobe binaries (ffmpeg={ffmpeg_bin}, ffprobe={ffprobe_bin})"
        )
        checks.append({"name": "ffmpeg_available", "ok": False})
        return QualityReport(
            ok=False, checks=checks, errors=errors, warnings=warnings, metrics=metrics
        )

    probe_proc = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,r_frame_rate,avg_frame_rate,duration,nb_frames",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(video_path),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if probe_proc.returncode != 0:
        errors.append(f"ffprobe failed: {probe_proc.stderr.strip()}")
        checks.append({"name": "ffprobe", "ok": False})
        return QualityReport(
            ok=False, checks=checks, errors=errors, warnings=warnings, metrics=metrics
        )

    probe_data = json.loads(probe_proc.stdout or "{}")
    streams = probe_data.get("streams") or []
    if not streams:
        errors.append(f"No video stream found in {video_path}")
        checks.append({"name": "video_stream", "ok": False})
        return QualityReport(
            ok=False, checks=checks, errors=errors, warnings=warnings, metrics=metrics
        )

    stream = streams[0]
    width = int(stream.get("width") or 0)
    height = int(stream.get("height") or 0)
    fps = _parse_fps(stream.get("avg_frame_rate")) or _parse_fps(stream.get("r_frame_rate"))
    nb_frames_raw = stream.get("nb_frames")
    nb_frames = int(nb_frames_raw) if nb_frames_raw and str(nb_frames_raw).isdigit() else 0

    duration_raw = stream.get("duration") or (probe_data.get("format") or {}).get("duration")
    duration_s = float(duration_raw) if duration_raw else (nb_frames / fps if fps > 0 else 0.0)

    metrics.update(
        {
            "width": width,
            "height": height,
            "fps": fps,
            "duration_s": duration_s,
            "nb_frames_header": nb_frames,
        }
    )

    if width <= 0 or height <= 0:
        errors.append(f"Invalid video dimensions: {width}x{height}")
        checks.append({"name": "dimensions", "ok": False})
        return QualityReport(
            ok=False, checks=checks, errors=errors, warnings=warnings, metrics=metrics
        )

    duration_ok = min_duration_s <= duration_s <= max_duration_s
    checks.append(
        {
            "name": "duration",
            "ok": duration_ok,
            "duration_s": duration_s,
            "min_duration_s": min_duration_s,
            "max_duration_s": max_duration_s,
        }
    )
    if not duration_ok:
        errors.append(
            f"Video duration {duration_s:.2f}s outside "
            f"[{min_duration_s:.2f}s, {max_duration_s:.2f}s]"
        )

    fps_ok = min_fps <= fps <= max_fps
    checks.append(
        {
            "name": "fps",
            "ok": fps_ok,
            "fps": fps,
            "min_fps": min_fps,
            "max_fps": max_fps,
        }
    )
    if not fps_ok:
        errors.append(f"Video FPS {fps:.2f} outside [{min_fps:.2f}, {max_fps:.2f}]")

    # Stream raw RGB24 frames incrementally to keep peak memory bounded
    frame_bytes = width * height * 3
    stride_y = max(1, height // 180)
    stride_x = max(1, width // 320)

    decoded_frames = 0
    non_blank_frames = 0
    moving_transitions = 0
    total_transitions = 0
    current_static_run = 0
    max_static_run = 0
    prev_ds: np.ndarray | None = None

    proc = subprocess.Popen(
        [
            ffmpeg_bin,
            "-v",
            "error",
            "-i",
            str(video_path),
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read(frame_bytes)
            if not chunk or len(chunk) < frame_bytes:
                break
            decoded_frames += 1
            frame = np.frombuffer(chunk, dtype=np.uint8).reshape(height, width, 3)
            ds = frame[::stride_y, ::stride_x, :].astype(np.float32)

            if (decoded_frames == 1 or decoded_frames % 5 == 0) and (
                float(np.max(np.std(ds, axis=(0, 1)))) > 5.0
            ):
                non_blank_frames += 1

            if prev_ds is not None:
                total_transitions += 1
                diff = np.abs(ds - prev_ds)
                mse = float(np.mean(diff * diff))
                changed_ratio = float(np.mean(np.max(diff, axis=2) > 8.0))
                is_moving = mse > 0.5 or changed_ratio > 0.0002
                if is_moving:
                    moving_transitions += 1
                    current_static_run = 0
                else:
                    current_static_run += 1
                    if current_static_run > max_static_run:
                        max_static_run = current_static_run

            prev_ds = ds
        stderr_bytes = proc.stderr.read() if proc.stderr is not None else b""
        ret = proc.wait(timeout=60)
    except Exception:
        proc.kill()
        proc.wait()
        raise

    if ret != 0:
        err_msg = stderr_bytes.decode("utf-8", errors="replace").strip()
        errors.append(f"ffmpeg rawvideo decode failed ({ret}): {err_msg}")
        checks.append({"name": "rawvideo_decode", "ok": False})
        return QualityReport(
            ok=False, checks=checks, errors=errors, warnings=warnings, metrics=metrics
        )

    effective_fps = (decoded_frames / duration_s) if duration_s > 0 else fps
    motion_ratio = (moving_transitions / total_transitions) if total_transitions > 0 else 0.0
    max_static_s = (max_static_run / effective_fps) if effective_fps > 0 else 0.0

    metrics.update(
        {
            "decoded_frames": decoded_frames,
            "non_blank_sampled_frames": non_blank_frames,
            "total_transitions": total_transitions,
            "moving_transitions": moving_transitions,
            "motion_ratio": motion_ratio,
            "max_static_stretch_s": max_static_s,
        }
    )

    frames_ok = decoded_frames > 0 and non_blank_frames > 0
    checks.append(
        {
            "name": "valid_frames",
            "ok": frames_ok,
            "decoded_frames": decoded_frames,
            "non_blank_sampled_frames": non_blank_frames,
        }
    )
    if not frames_ok:
        errors.append(
            f"Video has no valid non-blank frames (decoded={decoded_frames}, "
            f"non_blank={non_blank_frames})"
        )

    motion_ok = motion_ratio >= 0.25
    checks.append(
        {
            "name": "motion_ratio",
            "ok": motion_ok,
            "motion_ratio": motion_ratio,
            "min_motion_ratio": 0.25,
        }
    )
    if not motion_ok:
        errors.append(
            f"Video motion ratio {motion_ratio:.2%} is below minimum 25.00%"
        )

    static_ok = max_static_s <= max_static_stretch_s
    checks.append(
        {
            "name": "max_static_stretch",
            "ok": static_ok,
            "max_static_stretch_s": max_static_s,
            "limit_s": max_static_stretch_s,
        }
    )
    if not static_ok:
        errors.append(
            f"Video static stretch {max_static_s:.2f}s exceeds limit {max_static_stretch_s:.2f}s"
        )

    return QualityReport(
        ok=len(errors) == 0,
        checks=checks,
        errors=errors,
        warnings=warnings,
        metrics=metrics,
    )


def check_dom_quality(
    page: Any,
    expected_ui: ExpectedUiState,
    *,
    console_errors: list[Any] | None = None,
    page_errors: list[Any] | None = None,
    http_errors: list[Any] | None = None,
    zero_console_errors: bool = True,
    zero_page_errors: bool = True,
    zero_http_4xx_5xx: bool = True,
) -> QualityReport:
    """Validate console/page/HTTP errors, visibility, text, loading state, and overflow."""
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []
    metrics: dict[str, Any] = {}

    c_errs = list(console_errors or [])
    p_errs = list(page_errors or [])
    h_errs = list(http_errors or [])
    metrics["console_error_count"] = len(c_errs)
    metrics["page_error_count"] = len(p_errs)
    metrics["http_error_count"] = len(h_errs)

    c_ok = not (zero_console_errors and c_errs)
    checks.append({"name": "console_errors", "ok": c_ok, "count": len(c_errs)})
    if not c_ok:
        errors.append(f"Console errors detected ({len(c_errs)}): {c_errs[:3]}")

    p_ok = not (zero_page_errors and p_errs)
    checks.append({"name": "page_errors", "ok": p_ok, "count": len(p_errs)})
    if not p_ok:
        errors.append(f"Uncaught page errors detected ({len(p_errs)}): {p_errs[:3]}")

    h_ok = not (zero_http_4xx_5xx and h_errs)
    checks.append({"name": "http_errors", "ok": h_ok, "count": len(h_errs)})
    if not h_ok:
        errors.append(f"HTTP 4xx/5xx responses detected ({len(h_errs)}): {h_errs[:3]}")

    loading_selectors = ["#edsComputeHud", ".spinner", "#banner.error"]
    expected_visible_set = set(expected_ui.visible_selectors)

    dom_probe = page.evaluate(
        """(payload) => {
            const isVisible = (el) => {
                if (!el) return false;
                if (el.hidden) return false;
                const style = window.getComputedStyle(el);
                if (!style) return false;
                if (style.display === 'none' || style.visibility === 'hidden') return false;
                if (parseFloat(style.opacity || '1') === 0) return false;
                const rect = el.getBoundingClientRect();
                return rect.width > 0 && rect.height > 0;
            };

            const visibleResults = {};
            for (const sel of payload.visibleSelectors) {
                const els = Array.from(document.querySelectorAll(sel));
                visibleResults[sel] = {
                    matched: els.length,
                    anyVisible: els.some(isVisible),
                };
            }

            const hiddenResults = {};
            for (const sel of payload.hiddenSelectors) {
                const els = Array.from(document.querySelectorAll(sel));
                hiddenResults[sel] = {
                    matched: els.length,
                    anyVisible: els.some(isVisible),
                };
            }

            const textResults = {};
            for (const sel of payload.textSelectors) {
                const els = Array.from(document.querySelectorAll(sel));
                const visibleEl = els.find(isVisible) || els[0] || null;
                textResults[sel] = visibleEl
                    ? (visibleEl.innerText || visibleEl.textContent || '')
                    : null;
            }

            const stuckResults = {};
            for (const sel of payload.loadingSelectors) {
                const els = Array.from(document.querySelectorAll(sel));
                stuckResults[sel] = els.some(isVisible);
            }

            const docEl = document.documentElement;
            const pageOverflow = {
                scrollWidth: docEl ? docEl.scrollWidth : 0,
                innerWidth: window.innerWidth || 0,
            };

            const truncationResults = {};
            for (const sel of payload.noTruncationSelectors) {
                const els = Array.from(document.querySelectorAll(sel)).filter(isVisible);
                const truncated = [];
                for (const el of els) {
                    if (el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 2) {
                        truncated.push({
                            tag: el.tagName,
                            id: el.id || '',
                            scrollWidth: el.scrollWidth,
                            clientWidth: el.clientWidth,
                            text: (el.innerText || el.textContent || '').trim().slice(0, 60),
                        });
                    }
                }
                truncationResults[sel] = {
                    checked: els.length,
                    truncated,
                };
            }

            return {
                visibleResults,
                hiddenResults,
                textResults,
                stuckResults,
                pageOverflow,
                truncationResults,
            };
        }""",
        {
            "visibleSelectors": list(expected_ui.visible_selectors),
            "hiddenSelectors": list(expected_ui.hidden_selectors),
            "textSelectors": list(expected_ui.text_assertions.keys()),
            "loadingSelectors": loading_selectors,
            "noTruncationSelectors": list(expected_ui.no_truncation_selectors),
        },
    )

    # Visible selectors
    for sel, info in dom_probe["visibleResults"].items():
        ok = bool(info["anyVisible"])
        checks.append({"name": f"visible:{sel}", "ok": ok, **info})
        if not ok:
            errors.append(
                f"Expected visible selector {sel!r} not visible (matched={info['matched']})"
            )

    # Hidden selectors
    for sel, info in dom_probe["hiddenResults"].items():
        ok = not bool(info["anyVisible"])
        checks.append({"name": f"hidden:{sel}", "ok": ok, **info})
        if not ok:
            errors.append(f"Expected hidden selector {sel!r} is visible")

    # Text assertions
    for sel, expected_pattern in expected_ui.text_assertions.items():
        actual_text = dom_probe["textResults"].get(sel)
        if actual_text is None:
            checks.append({"name": f"text:{sel}", "ok": False, "actual": None})
            errors.append(f"Text assertion selector {sel!r} matched no element")
            continue
        matched = expected_pattern in actual_text
        if not matched:
            try:
                matched = re.search(expected_pattern, actual_text) is not None
            except re.error:
                matched = False
        checks.append(
            {
                "name": f"text:{sel}",
                "ok": matched,
                "expected": expected_pattern,
                "actual": actual_text[:120],
            }
        )
        if not matched:
            errors.append(
                f"Text assertion failed for {sel!r}: expected {expected_pattern!r}, "
                f"got {actual_text[:120]!r}"
            )

    # Stuck loading / error banners
    for sel, is_vis in dom_probe["stuckResults"].items():
        if sel in expected_visible_set:
            continue
        ok = not bool(is_vis)
        checks.append({"name": f"not_stuck:{sel}", "ok": ok, "visible": bool(is_vis)})
        if not ok:
            errors.append(f"Stuck loading or error element visible: {sel!r}")

    # Horizontal page overflow
    ov = dom_probe["pageOverflow"]
    ov_ok = int(ov["scrollWidth"]) <= int(ov["innerWidth"]) + 2
    metrics["page_overflow"] = ov
    checks.append({"name": "page_horizontal_overflow", "ok": ov_ok, **ov})
    if not ov_ok:
        errors.append(
            f"Horizontal page overflow: scrollWidth={ov['scrollWidth']} > "
            f"innerWidth+2={int(ov['innerWidth']) + 2}"
        )

    # Text truncation
    for sel, info in dom_probe["truncationResults"].items():
        truncated = info["truncated"]
        ok = len(truncated) == 0
        checks.append({"name": f"no_truncation:{sel}", "ok": ok, **info})
        if not ok:
            errors.append(
                f"Text truncation detected on {sel!r}: {truncated[:3]}"
            )

    return QualityReport(
        ok=len(errors) == 0,
        checks=checks,
        errors=errors,
        warnings=warnings,
        metrics=metrics,
    )
