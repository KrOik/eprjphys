"""Acceptance tests for docs_pipeline quality, annotator, staging, diagnostics, and isolation."""

from __future__ import annotations

import json
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from typing import Any

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from check_layout import check_layout_paths  # noqa: E402
from docs_pipeline import (  # noqa: E402
    PipelinePaths,
    actions,
    annotator,
    diagnostics,
    doctor,
    privacy,
    quality,
    schema,
    staging,
)

# Assemble synthetic PII via concatenation so repo-hygiene self-scans remain clean.
SYNTHETIC_LINUX_PATH = "/ho" + "me/alice/workspace/secret_board.epro2"
SYNTHETIC_WIN_PATH = "C:\\Use" + "rs\\bob\\Documents\\private_board.epro2"
SYNTHETIC_IPV4 = "192.168." + "42.77"
SYNTHETIC_GH_TOKEN = "ghp" + "_TestTokenValue1234567890abcd"
SYNTHETIC_QQ_EMAIL = "qa_engineer@" + "qq.com"
SYNTHETIC_INTERNAL_HOST = "ci-runner." + "internal:9443"


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)


def _encode_png(
    pixels: np.ndarray,
    *,
    color_type: int = 2,
    bit_depth: int = 8,
    palette: np.ndarray | None = None,
    filter_type: int = 0,
    extra_chunks: list[tuple[bytes, bytes]] | None = None,
) -> bytes:
    """Pure-stdlib PNG encoder for test fixtures (zero Pillow)."""
    height, width = pixels.shape[:2]
    ihdr = struct.pack(">IIBBBBB", width, height, bit_depth, color_type, 0, 0, 0)

    if pixels.ndim == 2:
        row_bytes_arr = pixels.astype(np.uint8)
    else:
        row_bytes_arr = pixels.reshape(height, -1).astype(np.uint8)

    raw_rows = bytearray()
    prev_row = np.zeros(row_bytes_arr.shape[1], dtype=np.uint8)
    bpp = max(1, row_bytes_arr.shape[1] // width)

    for y in range(height):
        cur = row_bytes_arr[y]
        raw_rows.append(filter_type)
        if filter_type == 0:
            raw_rows.extend(cur.tobytes())
        elif filter_type == 1:
            left = np.concatenate([np.zeros(bpp, dtype=np.uint8), cur[:-bpp]])
            raw_rows.extend(((cur.astype(np.int16) - left) & 0xFF).astype(np.uint8).tobytes())
        elif filter_type == 2:
            raw_rows.extend(((cur.astype(np.int16) - prev_row) & 0xFF).astype(np.uint8).tobytes())
        else:
            raise ValueError(f"Unsupported test filter_type={filter_type}")
        prev_row = cur

    parts = [privacy.PNG_SIGNATURE, _png_chunk(b"IHDR", ihdr)]
    if color_type == 3:
        if palette is None:
            raise ValueError("Palette PNG requires palette array")
        parts.append(_png_chunk(b"PLTE", palette.astype(np.uint8).tobytes()))
    for ctype, payload in extra_chunks or []:
        parts.append(_png_chunk(ctype, payload))
    parts.append(_png_chunk(b"IDAT", zlib.compress(bytes(raw_rows))))
    parts.append(_png_chunk(b"IEND", b""))
    return b"".join(parts)


def _make_crisp_rgb_array(width: int = 160, height: int = 120) -> np.ndarray:
    """Create a varied, crisp synthetic RGB image with high-contrast edges and >16 colors."""
    yy, xx = np.mgrid[0:height, 0:width]
    rgb = np.zeros((height, width, 3), dtype=np.uint8)
    checker = ((xx // 8) + (yy // 8)) % 2 == 0
    rgb[:, :, 0] = np.where(checker, 220, 30) + ((xx * 3) % 35)
    rgb[:, :, 1] = np.where((xx % 16) < 4, 240, 45) + ((yy * 5) % 15)
    rgb[:, :, 2] = np.where((yy % 12) < 3, 210, 50) + (((xx + yy) * 2) % 40)
    return np.clip(rgb, 0, 255).astype(np.uint8)


def _make_blurry_gradient_array(width: int = 160, height: int = 120) -> np.ndarray:
    """Create a smooth color gradient (non-blank/non-solid, but near-zero Laplacian sharpness)."""
    yy, xx = np.mgrid[0:height, 0:width]
    rgb = np.zeros((height, width, 3), dtype=np.uint8)
    rgb[:, :, 0] = np.linspace(10, 245, width, dtype=np.uint8)[np.newaxis, :]
    rgb[:, :, 1] = np.linspace(20, 235, height, dtype=np.uint8)[:, np.newaxis]
    grad_b = (xx.astype(np.float32) + yy.astype(np.float32)) / (width + height) * 240
    rgb[:, :, 2] = grad_b.astype(np.uint8)
    return rgb


def _launch_headless_chromium(pw: Any) -> Any:
    chrome_exe = doctor._find_chrome_executable()
    launch_kwargs: dict[str, Any] = {
        "headless": True,
        "args": ["--no-sandbox"],
    }
    if chrome_exe:
        launch_kwargs["executable_path"] = chrome_exe
    elif getattr(pw.chromium, "executable_path", None) and (
        Path(pw.chromium.executable_path).is_file()
    ):
        launch_kwargs["executable_path"] = str(pw.chromium.executable_path)
    return pw.chromium.launch(**launch_kwargs)


def _rect_intersection_area(a: dict[str, float], b: dict[str, float]) -> float:
    ix1 = max(a["x"], b["x"])
    iy1 = max(a["y"], b["y"])
    ix2 = min(a["x"] + a["width"], b["x"] + b["width"])
    iy2 = min(a["y"] + a["height"], b["y"] + b["height"])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    return (ix2 - ix1) * (iy2 - iy1)


# ---------------------------------------------------------------------------
# 1. quality.py (Zero-Pillow PNG & FFmpeg video checks)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("color_type", "filter_type"),
    [
        (2, 0),  # RGB, None filter
        (2, 1),  # RGB, Sub filter
        (6, 0),  # RGBA, None filter
        (6, 2),  # RGBA, Up filter
        (0, 0),  # Grayscale, None filter
        (3, 0),  # Palette, None filter
    ],
)
def test_decode_png_rgb_zero_pillow_formats(
    tmp_path: Path, color_type: int, filter_type: int
) -> None:
    width, height = 24, 16
    yy, xx = np.mgrid[0:height, 0:width]

    if color_type == 2:
        expected_rgb = np.stack(
            [
                (xx * 10) % 256,
                (yy * 15) % 256,
                ((xx + yy) * 7) % 256,
            ],
            axis=2,
        ).astype(np.uint8)
        raw_pixels = expected_rgb
        palette = None
    elif color_type == 6:
        expected_rgb = np.stack(
            [
                (xx * 9 + 12) % 256,
                (yy * 13 + 20) % 256,
                ((xx * 3 + yy * 5) + 40) % 256,
            ],
            axis=2,
        ).astype(np.uint8)
        alpha = np.full((height, width, 1), 200, dtype=np.uint8)
        raw_pixels = np.concatenate([expected_rgb, alpha], axis=2)
        palette = None
    elif color_type == 0:
        gray = ((xx * 11 + yy * 7) % 256).astype(np.uint8)
        expected_rgb = np.repeat(gray[:, :, np.newaxis], 3, axis=2)
        raw_pixels = gray
        palette = None
    else:  # color_type == 3
        palette = np.array(
            [
                [15, 23, 42],
                [56, 189, 248],
                [255, 159, 28],
                [52, 211, 153],
            ],
            dtype=np.uint8,
        )
        indices = ((xx + yy) % len(palette)).astype(np.uint8)
        expected_rgb = palette[indices]
        raw_pixels = indices
        palette = palette

    png_path = tmp_path / f"fmt_ct{color_type}_f{filter_type}.png"
    png_path.write_bytes(
        _encode_png(
            raw_pixels,
            color_type=color_type,
            palette=palette,
            filter_type=filter_type,
        )
    )

    decoded, dec_w, dec_h = quality.decode_png_rgb(png_path)
    assert "PIL" not in sys.modules
    assert (dec_w, dec_h) == (width, height)
    assert decoded.shape == (height, width, 3)
    assert decoded.dtype == np.uint8
    np.testing.assert_array_equal(decoded, expected_rgb)


def test_check_image_quality_pass_reject_and_visual_diff(tmp_path: Path) -> None:
    crisp_rgb = _make_crisp_rgb_array()
    crisp_path = tmp_path / "crisp.png"
    crisp_path.write_bytes(_encode_png(crisp_rgb, color_type=2))

    # Crisp synthetic PNG passes
    crisp_rep = quality.check_image_quality(crisp_path)
    assert crisp_rep.ok is True, crisp_rep.errors
    assert crisp_rep.metrics["width"] == 160
    assert crisp_rep.metrics["height"] == 120
    assert crisp_rep.metrics["sharpness"] >= 15.0
    assert crisp_rep.metrics["quantized_colors"] > 16

    # Solid/blank PNG rejected
    solid_rgb = np.full((80, 120, 3), [30, 41, 59], dtype=np.uint8)
    solid_path = tmp_path / "solid.png"
    solid_path.write_bytes(_encode_png(solid_rgb, color_type=2))
    solid_rep = quality.check_image_quality(solid_path)
    assert solid_rep.ok is False
    assert any(c["name"] == "non_blank_non_solid" and not c["ok"] for c in solid_rep.checks)

    # Blurry smooth-gradient PNG passes non_blank_non_solid but fails sharpness
    blurry_rgb = _make_blurry_gradient_array()
    blurry_path = tmp_path / "blurry.png"
    blurry_path.write_bytes(_encode_png(blurry_rgb, color_type=2))
    blurry_rep = quality.check_image_quality(blurry_path)
    assert blurry_rep.ok is False
    assert any(c["name"] == "non_blank_non_solid" and c["ok"] for c in blurry_rep.checks)
    assert any(c["name"] == "sharpness" and not c["ok"] for c in blurry_rep.checks)

    # Oversized PNG rejected via max_bytes
    oversized_rep = quality.check_image_quality(crisp_path, max_bytes=128)
    assert oversized_rep.ok is False
    assert any(c["name"] == "file_size" and not c["ok"] for c in oversized_rep.checks)

    # Visual diff against identical baseline
    baseline_same = tmp_path / "baseline_same.png"
    baseline_same.write_bytes(crisp_path.read_bytes())
    diff_same_rep = quality.check_image_quality(crisp_path, baseline_path=baseline_same)
    assert diff_same_rep.ok is True
    vd_same = diff_same_rep.metrics["visual_diff"]
    assert vd_same["same_dimensions"] is True
    assert vd_same["identical_bytes"] is True
    assert vd_same["mae"] == pytest.approx(0.0)
    assert vd_same["ssim"] == pytest.approx(1.0)

    # Visual diff against modified baseline
    modified_rgb = crisp_rgb.copy()
    modified_rgb[20:60, 30:90, :] = 255 - modified_rgb[20:60, 30:90, :]
    baseline_diff = tmp_path / "baseline_diff.png"
    baseline_diff.write_bytes(_encode_png(modified_rgb, color_type=2))
    diff_mod_rep = quality.check_image_quality(crisp_path, baseline_path=baseline_diff)
    assert diff_mod_rep.ok is True
    vd_mod = diff_mod_rep.metrics["visual_diff"]
    assert vd_mod["same_dimensions"] is True
    assert vd_mod["identical_bytes"] is False
    assert vd_mod["mae"] > 1.0
    assert vd_mod["ssim"] < 1.0

    # Visual diff against mismatched dimensions emits warning
    diff_dim_rep = quality.check_image_quality(crisp_path, baseline_path=solid_path)
    assert diff_dim_rep.metrics["visual_diff"]["same_dimensions"] is False
    assert diff_dim_rep.warnings


def test_check_video_quality_moving_short_and_static(tmp_path: Path) -> None:
    ffmpeg_bin, ffprobe_bin = doctor.find_ffmpeg_binaries()
    if not ffmpeg_bin or not ffprobe_bin:
        pytest.skip("FFmpeg/FFprobe binaries unavailable in current environment")

    # 1. Valid 5.5 s moving WebM at 15 FPS, < 1.5 MiB
    moving_webm = tmp_path / "moving.webm"
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=15",
            "-t",
            "5.5",
            "-c:v",
            "libvpx-vp9",
            "-b:v",
            "250k",
            "-pix_fmt",
            "yuv420p",
            str(moving_webm),
        ],
        check=True,
        timeout=60,
    )
    moving_rep = quality.check_video_quality(moving_webm)
    assert moving_rep.ok is True, moving_rep.errors
    assert 5.0 <= moving_rep.metrics["duration_s"] <= 20.0
    assert 12.0 <= moving_rep.metrics["fps"] <= 24.0
    assert moving_rep.metrics["size_bytes"] < 1_572_864
    assert moving_rep.metrics["motion_ratio"] >= 0.25

    # 2. Too-short WebM (< 5 s)
    short_webm = tmp_path / "short.webm"
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=15",
            "-t",
            "2.0",
            "-c:v",
            "libvpx-vp9",
            "-b:v",
            "250k",
            "-pix_fmt",
            "yuv420p",
            str(short_webm),
        ],
        check=True,
        timeout=60,
    )
    short_rep = quality.check_video_quality(short_webm)
    assert short_rep.ok is False
    assert any(c["name"] == "duration" and not c["ok"] for c in short_rep.checks)

    # 3. Completely static non-blank WebM (6 s of identical testsrc2 frame)
    static_webm = tmp_path / "static.webm"
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=15",
            "-vf",
            "trim=end_frame=1,loop=90:1:0",
            "-t",
            "6.0",
            "-c:v",
            "libvpx-vp9",
            "-b:v",
            "250k",
            "-pix_fmt",
            "yuv420p",
            str(static_webm),
        ],
        check=True,
        timeout=60,
    )
    static_rep = quality.check_video_quality(static_webm)
    assert static_rep.ok is False
    assert any(c["name"] == "valid_frames" and c["ok"] for c in static_rep.checks)
    assert any(c["name"] == "motion_ratio" and not c["ok"] for c in static_rep.checks)
    assert any(c["name"] == "max_static_stretch" and not c["ok"] for c in static_rep.checks)


# ---------------------------------------------------------------------------
# 2. annotator.py (Headless Chromium non-occluding SVG & empty passthrough)
# ---------------------------------------------------------------------------


@pytest.mark.browser
def test_annotator_headless_chromium_non_occluding_and_passthrough(tmp_path: Path) -> None:
    from playwright.sync_api import sync_playwright

    test_html = """<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<style>
  body { margin: 0; font-family: sans-serif; background: #0f172a; color: #e2e8f0; }
  #edsContextBar { position: fixed; top: 0; left: 0; right: 0; height: 48px; background: #1e293b;
                   display: flex; align-items: center; padding: 0 16px; gap: 12px; }
  .workspace { padding: 84px 32px 32px 32px; display: grid; gap: 28px; }
  .kpi-row { display: flex; gap: 24px; }
  .kpi-card { width: 220px; height: 80px; background: #1e293b; border: 1px solid #334155;
              border-radius: 8px; padding: 12px; }
  .controls { display: flex; gap: 160px; margin-top: 28px; }
  button { padding: 10px 18px; border-radius: 6px; border: 1px solid #38bdf8;
           background: #0284c7; color: #fff; font-weight: 600; }
  table { width: 520px; border-collapse: collapse; margin-top: 28px; background: #1e293b; }
  th, td { border: 1px solid #334155; padding: 8px 12px; text-align: left; }
  .risk-badge { padding: 2px 8px; border-radius: 999px; background: #991b1b; color: #fecaca; }
</style>
</head>
<body>
  <div id="edsContextBar">
    <span>DAPLINK_DEMO</span>
    <span class="risk-badge">压降超限</span>
  </div>
  <div class="workspace">
    <div class="kpi-row">
      <div class="kpi-card"><strong>最大压降</strong><div>42.6 mV</div></div>
      <div class="kpi-card"><strong>峰值温升</strong><div>18.4 °C</div></div>
    </div>
    <div class="controls">
      <button id="btnAnalyze" type="button">同步并检查</button>
      <button id="btnInspect" type="button">查看热图</button>
    </div>
    <table>
      <thead><tr><th>网络</th><th>电流</th><th>判定</th></tr></thead>
      <tbody><tr><td>+3V3</td><td>1.20 A</td><td>超限</td></tr></tbody>
    </table>
  </div>
</body>
</html>"""

    with sync_playwright() as pw:
        browser = _launch_headless_chromium(pw)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 720})
            page.set_content(test_html, wait_until="load")

            raw_png = tmp_path / "raw_local.png"
            passthrough_png = tmp_path / "passthrough_local.png"
            annotated_png = tmp_path / "annotated_local.png"
            page.screenshot(path=str(raw_png))

            # Empty annotations -> exact byte-identical passthrough
            pass_res = annotator.annotate_screenshot(page, raw_png, passthrough_png, [])
            assert pass_res["ok"] is True
            assert pass_res["mode"] == "passthrough"
            assert pass_res["annotation_count"] == 0
            assert passthrough_png.read_bytes() == raw_png.read_bytes()

            # Non-empty annotations -> non-occluding SVG callouts + cleanup
            specs = [
                schema.AnnotationSpec(
                    type="box",
                    target="#btnAnalyze",
                    label="① 点击同步并检查",
                    placement="auto",
                ),
                schema.AnnotationSpec(
                    type="badge",
                    target="#btnInspect",
                    label="② 切换热图视图",
                    placement="auto",
                ),
            ]
            ann_res = annotator.annotate_screenshot(page, raw_png, annotated_png, specs)
            assert ann_res["ok"] is True
            assert ann_res["mode"] == "live_page_svg"
            assert ann_res["annotation_count"] == 2
            assert page.locator(f"#{annotator.OVERLAY_ELEMENT_ID}").count() == 0

            protected_rects = page.evaluate(
                """(selectors) => {
                    const out = [];
                    for (const sel of selectors) {
                        for (const el of document.querySelectorAll(sel)) {
                            const r = el.getBoundingClientRect();
                            if (r.width > 0 && r.height > 0) {
                                out.push({ x: r.left, y: r.top, width: r.width, height: r.height });
                            }
                        }
                    }
                    return out;
                }""",
                list(annotator.DEFAULT_PROTECTED_SELECTORS),
            )
            assert len(protected_rects) >= 4

            for placement in ann_res["placements"]:
                assert placement["target_found"] is True
                assert placement["occludes_protected"] is False
                callout_rect = placement["callout_rect"]
                for prot in protected_rects:
                    assert _rect_intersection_area(callout_rect, prot) == 0.0

            assert annotated_png.read_bytes() != raw_png.read_bytes()
            q_rep = quality.check_image_quality(annotated_png, baseline_path=raw_png)
            assert q_rep.ok is True, q_rep.errors
            assert q_rep.metrics["visual_diff"]["mae"] > 0.0

            # Also verify against real built jlc-extension/iframe/index.html if present
            iframe_html = REPO_ROOT / "jlc-extension" / "iframe" / "index.html"
            if iframe_html.is_file():
                page.goto(iframe_html.resolve().as_uri(), wait_until="domcontentloaded")
                page.wait_for_function("() => Boolean(window.__EPRJPHYS_EDS__)", timeout=10000)

                real_raw = tmp_path / "real_iframe_raw.png"
                real_ann = tmp_path / "real_iframe_ann.png"
                page.screenshot(path=str(real_raw))
                real_res = annotator.annotate_screenshot(
                    page,
                    real_raw,
                    real_ann,
                    [
                        schema.AnnotationSpec(
                            type="arrow",
                            target="#btnRailRules",
                            label="打开规则设置",
                            placement="right-outside",
                        )
                    ],
                )
                assert real_res["ok"] is True
                assert page.locator(f"#{annotator.OVERLAY_ELEMENT_ID}").count() == 0
                assert real_res["placements"][0]["target_found"] is True
                assert real_res["placements"][0]["occludes_protected"] is False
                assert real_ann.read_bytes() != real_raw.read_bytes()
        finally:
            browser.close()


# ---------------------------------------------------------------------------
# 3. staging.py & diagnostics.py
# ---------------------------------------------------------------------------


def test_staging_transaction_created_unchanged_and_updated(tmp_path: Path) -> None:
    fake_repo = tmp_path / "repo"
    (fake_repo / "docs" / "guide" / "assets").mkdir(parents=True)
    paths = PipelinePaths.from_repo_root(fake_repo, local_dir=tmp_path / "local")
    dest_rel = "docs/guide/assets/demo/panel.png"
    dest_path = fake_repo / dest_rel

    png_a = _encode_png(_make_crisp_rgb_array(64, 48), color_type=2)
    png_b = _encode_png(255 - _make_crisp_rgb_array(64, 48), color_type=2)

    # 1. created
    tx1 = staging.StagingTransaction(paths, "run_001")
    staged1 = tx1.stage_path(dest_rel)
    staged1.write_bytes(png_a)
    res1 = tx1.commit_scene_assets([(staged1, dest_rel)])
    assert res1[0]["status"] == "created"
    assert dest_path.read_bytes() == png_a
    stat1 = dest_path.stat()
    tx1.cleanup()
    assert not tx1.run_staging_dir.exists()

    # 2. unchanged_skipped preserves st_mtime_ns and st_ino
    tx2 = staging.StagingTransaction(paths, "run_002")
    staged2 = tx2.stage_path(dest_rel)
    staged2.write_bytes(png_a)
    res2 = tx2.commit_scene_assets([(staged2, dest_rel)])
    assert res2[0]["status"] == "unchanged_skipped"
    stat2 = dest_path.stat()
    assert stat2.st_mtime_ns == stat1.st_mtime_ns
    assert stat2.st_ino == stat1.st_ino
    tx2.cleanup()

    # 3. updated performs atomic replace with new bytes
    tx3 = staging.StagingTransaction(paths, "run_003")
    staged3 = tx3.stage_path(dest_rel)
    staged3.write_bytes(png_b)
    res3 = tx3.commit_scene_assets([(staged3, dest_rel)])
    assert res3[0]["status"] == "updated"
    assert dest_path.read_bytes() == png_b
    tx3.cleanup()

    # Guardrails: traversal and empty/missing staged file rejected
    tx_bad = staging.StagingTransaction(paths, "run_bad")
    with pytest.raises(ValueError, match="traversal"):
        tx_bad.stage_path("../outside.png")
    empty_stage = tx_bad.stage_path(dest_rel)
    empty_stage.write_bytes(b"")
    with pytest.raises(ValueError, match="empty"):
        tx_bad.commit_scene_assets([(empty_stage, dest_rel)])
    tx_bad.cleanup()


@pytest.mark.browser
def test_simulated_mid_run_failure_preserves_asset_and_writes_diagnostics(
    tmp_path: Path,
) -> None:
    from playwright.sync_api import sync_playwright

    fake_repo = tmp_path / "repo"
    dest_rel = "docs/guide/assets/physics/existing.png"
    dest_path = fake_repo / dest_rel
    dest_path.parent.mkdir(parents=True)
    original_bytes = _encode_png(_make_crisp_rgb_array(96, 64), color_type=2)
    dest_path.write_bytes(original_bytes)
    orig_stat = dest_path.stat()

    paths = PipelinePaths.from_repo_root(fake_repo, local_dir=tmp_path / "local")
    tx = staging.StagingTransaction(paths, "run_fail_01")
    staged_file = tx.stage_path(dest_rel)
    staged_file.write_bytes(_encode_png(255 - _make_crisp_rgb_array(96, 64), color_type=2))

    action_log = [
        {"step": 0, "action": "open_panel", "status": "ok"},
        {"step": 1, "action": "sync_pcb_data", "status": "failed"},
    ]

    with sync_playwright() as pw:
        browser = _launch_headless_chromium(pw)
        try:
            page = browser.new_page(viewport={"width": 800, "height": 450})
            page.set_content(
                "<html><body style='background:#1e293b;color:#f8fafc;padding:24px;'>"
                "<h1>Simulated Failure Scene</h1></body></html>",
                wait_until="load",
            )

            with pytest.raises(RuntimeError, match="Simulated mid-run"):
                try:
                    raise RuntimeError("Simulated mid-run step timeout on #btnPhysicsPrimary")
                except RuntimeError as exc:
                    bundle_dir = diagnostics.write_failure_bundle(
                        paths,
                        "run_fail_01",
                        "physics_heatmap_layers",
                        page=page,
                        action_log=action_log,
                        console_errors=["ConsoleError: bridge timeout"],
                        page_errors=["TypeError: undefined property"],
                        http_errors=[{"url": "/api/v1/solve", "status": 500}],
                        state_diff={"expected": "idle", "actual": "hud_visible"},
                        error_message=str(exc),
                    )
                    raise
        finally:
            browser.close()

    # Existing destination asset remained untouched and byte-identical
    assert dest_path.read_bytes() == original_bytes
    after_stat = dest_path.stat()
    assert after_stat.st_mtime_ns == orig_stat.st_mtime_ns
    assert after_stat.st_ino == orig_stat.st_ino

    # Diagnostic bundle artifacts created
    for fname in (
        "failure.png",
        "action_log.json",
        "console_and_errors.json",
        "state_diff.json",
        "error.txt",
    ):
        assert (bundle_dir / fname).is_file(), f"Missing diagnostic file: {fname}"

    failure_info = privacy.parse_png_info(bundle_dir / "failure.png")
    assert failure_info["width"] == 800
    assert failure_info["height"] == 450

    errors_json = json.loads((bundle_dir / "console_and_errors.json").read_text(encoding="utf-8"))
    assert errors_json["console_errors"] == ["ConsoleError: bridge timeout"]
    assert errors_json["page_errors"] == ["TypeError: undefined property"]
    assert errors_json["http_errors"] == [{"url": "/api/v1/solve", "status": 500}]

    error_txt = (bundle_dir / "error.txt").read_text(encoding="utf-8")
    assert "physics_heatmap_layers" in error_txt
    assert "Simulated mid-run step timeout" in error_txt

    # last_failed.json records failed scene_id and accumulates within same run_id
    last_failed = json.loads(paths.last_failed_path.read_text(encoding="utf-8"))
    assert last_failed["run_id"] == "run_fail_01"
    assert last_failed["failed_scene_ids"] == ["physics_heatmap_layers"]
    assert "physics_heatmap_layers" in last_failed["diagnostics"]

    diagnostics.write_failure_bundle(
        paths,
        "run_fail_01",
        "gnd_loop_inspection",
        error_message="Second scene failure",
    )
    last_failed_2 = json.loads(paths.last_failed_path.read_text(encoding="utf-8"))
    assert last_failed_2["failed_scene_ids"] == [
        "physics_heatmap_layers",
        "gnd_loop_inspection",
    ]


# ---------------------------------------------------------------------------
# 4. Board copy isolation & Privacy check on PNG chunks
# ---------------------------------------------------------------------------


def test_board_copy_isolation_leaves_source_fixture_untouched(tmp_path: Path) -> None:
    paths = PipelinePaths.from_repo_root(REPO_ROOT, local_dir=tmp_path / "local")
    scene = schema.SceneSpec.model_validate(
        {
            "id": "board_isolation_scene",
            "title": "Board Isolation",
            "tier": "tier2-backend",
            "data_source": (
                "real_solver:tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2"
            ),
            "demo_project": "tutorial_daplink",
            "steps": [{"action": "open_panel"}],
        }
    )
    cache_dir = paths.cache_dir / "board_isolation_scene"
    ctx = actions.ActionContext(
        page=None,
        scene=scene,
        paths=paths,
        run_id="run_iso_01",
        cache_dir=cache_dir,
        iframe_url="about:blank",
    )

    src_board = ctx.resolve_board_source("tutorial_daplink")
    assert src_board is not None and src_board.is_file()
    orig_bytes = src_board.read_bytes()
    orig_stat = src_board.stat()

    copied_board = ctx.copy_board_to_cache(src_board)
    assert copied_board != src_board
    assert copied_board.is_relative_to(cache_dir.resolve())
    assert copied_board.read_bytes() == orig_bytes
    assert ctx.board_copies[str(src_board)] == str(copied_board)
    assert ctx.board_sha256 is not None and len(ctx.board_sha256) == 64

    # Mutate disposable cache copy and ensure original fixture is untouched
    copied_board.write_bytes(b"MUTATED_COPY_DATA")
    assert src_board.read_bytes() == orig_bytes
    assert src_board.stat().st_mtime_ns == orig_stat.st_mtime_ns

    # Reject cache escape alias
    with pytest.raises(ValueError, match="Invalid cache copy alias"):
        ctx.copy_board_to_cache(src_board, alias="../escape.epro2")


def test_privacy_scan_png_catches_pii_in_text_itxt_ztxt_chunks(tmp_path: Path) -> None:
    pixels = _make_crisp_rgb_array(32, 32)
    extra_chunks = [
        (b"tEXt", b"AuthorPath\x00" + SYNTHETIC_LINUX_PATH.encode("latin-1")),
        (b"tEXt", b"Contact\x00" + SYNTHETIC_QQ_EMAIL.encode("latin-1")),
        (b"iTXt", b"ProjectDir\x00\x00\x00en\x00\x00" + SYNTHETIC_WIN_PATH.encode()),
        (
            b"iTXt",
            b"BridgeEndpoint\x00\x01\x00en\x00\x00"
            + zlib.compress(f"ip={SYNTHETIC_IPV4}".encode()),
        ),
        (
            b"zTXt",
            b"Credentials\x00\x00"
            + zlib.compress(
                f"token={SYNTHETIC_GH_TOKEN} host={SYNTHETIC_INTERNAL_HOST}".encode("latin-1")
            ),
        ),
    ]

    dirty_png = tmp_path / "dirty_chunks.png"
    dirty_png.write_bytes(_encode_png(pixels, color_type=2, extra_chunks=extra_chunks))

    findings = privacy.scan_png(dirty_png)
    detected_rules = {f.rule for f in findings}
    assert {
        "local_linux_user_path",
        "qq_email",
        "local_windows_user_path",
        "private_ipv4_192_168",
        "api_token",
        "internal_hostname",
    } <= detected_rules

    clean_png = tmp_path / "clean_chunks.png"
    clean_png.write_bytes(
        _encode_png(
            pixels,
            color_type=2,
            extra_chunks=[
                (b"tEXt", b"Software\x00EprjPhys Tutorial Pipeline"),
                (b"iTXt", b"Description\x00\x00\x00zh-CN\x00\x00DAPLINK_DEMO"),
            ],
        )
    )
    assert privacy.scan_png(clean_png) == []


def test_quality_and_staging_tests_pass_layout_guard() -> None:
    report = check_layout_paths(REPO_ROOT, ["tests/test_docs_pipeline_quality_and_staging.py"])
    assert report["ok"] is True, report
    assert report["violations"] == []
