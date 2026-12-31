"""Deterministic screenshot capture, readiness barriers, and zero-Pillow PNG optimization."""

from __future__ import annotations

import contextlib
import shutil
import struct
import subprocess
import time
import zlib
from pathlib import Path
from typing import Any

from . import PipelinePaths
from .doctor import find_ffmpeg_binaries
from .privacy import PNG_SIGNATURE, parse_png_info
from .schema import AnnotationSpec, SceneSpec

_CAPTURE_STYLE_ID = "__docs_pipeline_capture_style__"


def build_scene_init_script(
    scene: SceneSpec,
    *,
    bridge_origin: str | None = None,
    simulated_host: bool = False,
) -> str:
    """Build deterministic localStorage/theme/zoom/edition init script for a scene."""
    import json

    theme = scene.theme
    zoom_pct = int(scene.zoom_pct)
    edition = scene.edition
    lines = [
        "(() => {",
        "  try {",
        f"    window.localStorage.setItem('eprjphys_ui_theme_mode', {json.dumps(theme)});",
        f"    window.localStorage.setItem('eprjphys_ui_theme', {json.dumps(theme)});",
        f"    window.localStorage.setItem('eprjphys.uiScale', {json.dumps(str(zoom_pct))});",
        f"    window.localStorage.setItem('eprjphys.physicsPanel', {json.dumps(edition)});",
        "    window.localStorage.setItem('eprjphys.vcs.owner', 'demo-hw-eng');",
        "    window.localStorage.setItem('eprjphys_spotlight_physics_v1', '1');",
    ]
    if bridge_origin:
        lines.append(
            f"    window.localStorage.setItem('eprjphys_bridge_url', {json.dumps(bridge_origin)});"
        )
    if scene.initial_state.get("coupled") is not None:
        coupled_str = "true" if bool(scene.initial_state["coupled"]) else "false"
        lines.append(
            f"    window.localStorage.setItem('eprjphys.coupled', {json.dumps(coupled_str)});"
        )
    lines.append("  } catch (_e) {}")

    if simulated_host:
        lines.append(build_simulated_eda_stub_js(scene))

    lines.append("})();")
    return "\n".join(lines)


def build_simulated_eda_stub_js(scene: SceneSpec) -> str:
    """Return deterministic `window.eda` contract mock for `simulated_host=True` scenes."""
    import json

    theme = json.dumps(scene.theme)
    project_name = json.dumps(str(scene.initial_state.get("project_name") or "DAPLINK_DEMO"))
    return f"""
  if (!window.eda) {{
    const _rec = window.__docsPipelineEdaCalls = [];
    const _log = (api, args) => {{
      _rec.push({{ api, args: Array.from(args || []) }});
    }};
    window.eda = {{
      sys_Window: {{
        getCurrentTheme: async () => {theme},
      }},
      sys_Environment: {{
        getUserInfo: async () => ({{ userName: 'demo_engineer' }}),
      }},
      dmt_Project: {{
        getCurrentProjectInfo: async () => ({{
          uuid: 'proj_tutorial_demo',
          name: {project_name},
          friendlyName: {project_name},
        }}),
      }},
      dmt_Pcb: {{
        getCurrentPcbInfo: async () => ({{
          uuid: 'pcb_tutorial_demo',
          name: {project_name},
          parentProjectUuid: 'proj_tutorial_demo',
        }}),
      }},
      pcb_ManufactureData: {{
        get3DFile: async () => null,
      }},
      pcb_PrimitiveComponent: {{
        getAll: async () => [
          {{
            getState_Designator: () => 'M1',
            getState_FootprintName: () => 'M3_MOUNT_HOLE',
            getState_Layer: () => 1,
            getState_Model3D: () => null,
          }},
          {{
            getState_Designator: () => 'M2',
            getState_FootprintName: () => 'M3_MOUNT_HOLE',
            getState_Layer: () => 1,
            getState_Model3D: () => null,
          }},
          {{
            getState_Designator: () => 'U1',
            getState_FootprintName: () => 'LQFP-48_7x7mm',
            getState_Layer: () => 1,
            getState_Model3D: () => null,
          }},
          {{
            getState_Designator: () => 'H2',
            getState_FootprintName: () => 'HDR_2x10_2.54mm',
            getState_Layer: () => 2,
            getState_Model3D: () => null,
          }},
          {{
            getState_Designator: () => 'H3',
            getState_FootprintName: () => 'HDR_1x4_2.54mm',
            getState_Layer: () => 2,
            getState_Model3D: () => null,
          }},
          {{
            getState_Designator: () => 'C1',
            getState_FootprintName: () => 'C0603',
            getState_Layer: () => 1,
            getState_Model3D: () => ({{ uuid: 'm3d_c0603_demo', name: 'C0603_100nF' }}),
          }},
          {{
            getState_Designator: () => 'C2',
            getState_FootprintName: () => 'C0603',
            getState_Layer: () => 1,
            getState_Model3D: () => ({{ uuid: 'm3d_c0603_demo_2', name: 'C0603_10uF' }}),
          }},
          {{
            getState_Designator: () => 'J1',
            getState_FootprintName: () => 'USB-C-16P',
            getState_Layer: () => 1,
            getState_Model3D: () => ({{ uuid: 'm3d_usbc_demo', name: 'TYPE-C-16P' }}),
          }},
        ],
      }},
      pcb_Net: {{
        highlightNet: async (net) => {{ _log('pcb_Net.highlightNet', [net]); return true; }},
        unhighlightNet: async (net) => {{ _log('pcb_Net.unhighlightNet', [net]); return true; }},
        unhighlightAllNets: async () => {{ _log('pcb_Net.unhighlightAllNets', []); return true; }},
        unselectAllNets: async () => {{ _log('pcb_Net.unselectAllNets', []); return true; }},
      }},
      pcb_SelectControl: {{
        clearSelected: async () => {{ _log('pcb_SelectControl.clearSelected', []); return true; }},
      }},
      dmt_EditorControl: {{
        zoomToRegion: async (...args) => {{
          _log('dmt_EditorControl.zoomToRegion', args);
          return true;
        }},
        removeIndicatorMarkers: async () => {{
          _log('dmt_EditorControl.removeIndicatorMarkers', []);
          return true;
        }},
      }},
      pcb_PrimitiveImage: {{
        create: async (...args) => {{
          _log('pcb_PrimitiveImage.create', args);
          return {{ getState_PrimitiveId: () => 'prim_demo_silk_001' }};
        }},
      }},
      sys_Message: {{
        showToastMessage: async (...args) => {{
          _log('sys_Message.showToastMessage', args);
          return true;
        }},
      }},
    }};
  }}"""


def inject_capture_stability_css(page: Any) -> None:
    """Hide blinking text carets and enforce crisp scrollbar-free capture presentation."""
    with contextlib.suppress(Exception):
        page.evaluate(
            """(styleId) => {
                if (document.getElementById(styleId)) return;
                const st = document.createElement('style');
                st.id = styleId;
                st.textContent = `
                  * { caret-color: transparent !important; }
                  ::-webkit-scrollbar { width: 6px; height: 6px; }
                `;
                document.head.appendChild(st);
            }""",
            _CAPTURE_STYLE_ID,
        )


def wait_for_canvas_settled(
    page: Any,
    *,
    timeout_ms: int = 8000,
    quiet_ms: int = 130,
) -> None:
    """Wait until visible canvases and SVGs produce two identical snapshots."""
    deadline = time.monotonic() + max(0.5, timeout_ms / 1000.0)
    prev_sig: str | None = None
    stable_count = 0

    while time.monotonic() < deadline:
        sig = page.evaluate(
            """() => {
                const isVis = (el) => {
                    if (!el || el.hidden) return false;
                    const cs = window.getComputedStyle(el);
                    if (!cs || cs.display === 'none' || cs.visibility === 'hidden') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };
                const parts = [];
                for (const c of document.querySelectorAll('canvas')) {
                    if (!isVis(c)) continue;
                    try {
                        const url = c.toDataURL();
                        const tail = url.slice(-48);
                        const dims = c.width + 'x' + c.height;
                        parts.push('C:' + c.id + ':' + dims + ':' + url.length + ':' + tail);
                    } catch (_e) {
                        parts.push('C:' + c.id + ':' + c.width + 'x' + c.height);
                    }
                }
                for (const s of document.querySelectorAll('svg')) {
                    if (!isVis(s)) continue;
                    const html = s.innerHTML || '';
                    parts.push('S:' + (s.id || '') + ':' + html.length + ':' + html.slice(0, 64));
                }
                return parts.join('|');
            }"""
        )
        if sig == prev_sig:
            stable_count += 1
            if stable_count >= 2:
                return
        else:
            prev_sig = sig
            stable_count = 0
        page.wait_for_timeout(quiet_ms)


def wait_for_capture_ready(
    page: Any,
    *,
    timeout_ms: int = 12000,
    keep_hover: bool = False,
    check_canvas: bool = True,
) -> None:
    """Enforce determinism barriers before taking a screenshot."""
    deadline = time.monotonic() + max(1.0, timeout_ms / 1000.0)

    # 1. Fonts ready + 2x requestAnimationFrame
    with contextlib.suppress(Exception):
        page.evaluate(
            """async () => {
                if (document.fonts && document.fonts.ready) {
                    await document.fonts.ready;
                }
                await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
            }"""
        )

    # 2. Wait for #edsComputeHud, spinners, and progressive bars to hide
    remaining_ms = max(500, int((deadline - time.monotonic()) * 1000))
    with contextlib.suppress(Exception):
        page.wait_for_function(
            """() => {
                const isVis = (el) => {
                    if (!el || el.hidden) return false;
                    const cs = window.getComputedStyle(el);
                    if (!cs || cs.display === 'none' || cs.visibility === 'hidden') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };
                const hud = document.getElementById('edsComputeHud');
                if (hud && isVis(hud)) return false;
                const sels = [
                    '.spinner', '#phyProgressiveBar', '#gndProgressiveBar', '#railProgressiveBar'
                ];
                for (const sel of sels) {
                    for (const el of document.querySelectorAll(sel)) {
                        if (isVis(el)) return false;
                    }
                }
                for (const img of document.querySelectorAll('img')) {
                    if (isVis(img) && !img.complete) return false;
                }
                return true;
            }""",
            timeout=min(remaining_ms, 10000),
        )

    # 3. Finite CSS animations settled on visible elements
    with contextlib.suppress(Exception):
        page.evaluate(
            """async () => {
                if (!document.getAnimations) return;
                const isVis = (el) => {
                    if (!el || el.hidden) return false;
                    const cs = window.getComputedStyle(el);
                    return cs && cs.display !== 'none' && cs.visibility !== 'hidden';
                };
                const pending = document.getAnimations().filter((a) => {
                    if (a.playState !== 'running') return false;
                    const timing = a.effect && a.effect.getTiming ? a.effect.getTiming() : null;
                    if (timing && timing.iterations === Infinity) return false;
                    const target = a.effect && a.effect.target;
                    return !target || isVis(target);
                });
                if (pending.length > 0) {
                    await Promise.race([
                        Promise.all(pending.map((a) => a.finished.catch(() => {}))),
                        new Promise((r) => setTimeout(r, 1200)),
                    ]);
                }
            }"""
        )

    # 4. Park cursor away unless explicitly testing hover state
    if not keep_hover:
        with contextlib.suppress(Exception):
            page.mouse.move(0, 0)

    # 5. Canvas / SVG stability check
    if check_canvas:
        rem = max(400, int((deadline - time.monotonic()) * 1000))
        wait_for_canvas_settled(page, timeout_ms=min(rem, 4000))

    # 6. Final 2x rAF flush
    with contextlib.suppress(Exception):
        page.evaluate(
            "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
        )


def optimize_png_lossless(png_path: Path) -> dict[str, Any]:
    """Strip ancillary metadata chunks and re-compress IDAT at zlib level 9 (zero Pillow)."""
    raw = png_path.read_bytes()
    if len(raw) < 8 or raw[:8] != PNG_SIGNATURE:
        raise ValueError(f"Invalid PNG signature: {png_path}")

    pos = 8
    kept_chunks: list[tuple[bytes, bytes]] = []
    idat_parts: list[bytes] = []
    saw_iend = False

    # Keep critical chunks + safe color/transparency/palette chunks; drop tEXt/zTXt/iTXt/eXIf/tIME
    safe_ancillary = {b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"pHYs"}
    while pos + 12 <= len(raw):
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        ctype = raw[pos + 4 : pos + 8]
        chunk_end = pos + 8 + length
        if chunk_end + 4 > len(raw):
            raise ValueError(f"Truncated PNG chunk in {png_path}")
        chunk_data = raw[pos + 8 : chunk_end]

        if ctype == b"IDAT":
            idat_parts.append(chunk_data)
        elif ctype == b"IEND":
            saw_iend = True
            break
        elif ctype in (b"IHDR", b"PLTE") or ctype in safe_ancillary:
            kept_chunks.append((ctype, chunk_data))

        pos = chunk_end + 4

    if not idat_parts or not saw_iend:
        return {"optimized": False, "bytes_before": len(raw), "bytes_after": len(raw)}

    try:
        decompressed = zlib.decompress(b"".join(idat_parts))
        recompressed = zlib.compress(decompressed, level=9)
    except zlib.error:
        return {"optimized": False, "bytes_before": len(raw), "bytes_after": len(raw)}

    out = bytearray(PNG_SIGNATURE)

    def _pack_chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    # ISO/IEC 15948 §5.6: ALL pre-IDAT chunks (IHDR, cHRM, gAMA, iCCP, sRGB, pHYs, PLTE, tRNS)
    # must precede the first IDAT chunk.
    for ctype, data in kept_chunks:
        out.extend(_pack_chunk(ctype, data))
    out.extend(_pack_chunk(b"IDAT", recompressed))
    out.extend(_pack_chunk(b"IEND", b""))

    new_bytes = bytes(out)
    if len(new_bytes) <= len(raw):
        png_path.write_bytes(new_bytes)
        return {"optimized": True, "bytes_before": len(raw), "bytes_after": len(new_bytes)}
    return {"optimized": False, "bytes_before": len(raw), "bytes_after": len(raw)}


def encode_webp_from_png(png_path: Path, webp_path: Path, *, quality: int = 88) -> Path | None:
    """Optionally encode a lossless/high-quality WebP sibling via FFmpeg when available."""
    ffmpeg_bin, _ = find_ffmpeg_binaries()
    if not ffmpeg_bin:
        return None
    webp_path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-i",
            str(png_path),
            "-c:v",
            "libwebp",
            "-q:v",
            str(quality),
            str(webp_path),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode == 0 and webp_path.is_file() and webp_path.stat().st_size > 0:
        return webp_path
    return None


def _write_rgb_png(dest: Path, rgb: Any) -> None:
    """Encode an (H, W, 3) uint8 array as a valid RGB PNG using pure stdlib."""
    import numpy as np

    height, width = rgb.shape[:2]
    ihdr = struct.pack(">IIBBBBB", int(width), int(height), 8, 2, 0, 0, 0)
    pad = np.zeros((height, 1), dtype=np.uint8)
    scanlines = np.concatenate(
        [pad, rgb.reshape(height, width * 3).astype(np.uint8)],
        axis=1,
    )
    idat = zlib.compress(scanlines.tobytes(), level=9)

    def _pack_chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    dest.write_bytes(
        PNG_SIGNATURE
        + _pack_chunk(b"IHDR", ihdr)
        + _pack_chunk(b"IDAT", idat)
        + _pack_chunk(b"IEND", b"")
    )


def capture_step_screenshot(
    page: Any,
    paths: PipelinePaths,
    scene: SceneSpec,
    *,
    name: str,
    output_rel: str,
    staged_output: Path,
    annotations: list[AnnotationSpec] | None = None,
    selector: str | None = None,
    clip: dict[str, float] | None = None,
    full_page: bool = False,
    keep_hover: bool = False,
    timeout_ms: int = 12000,
) -> dict[str, Any]:
    """Capture unannotated raw PNG and staged (optionally annotated) PNG cleanly."""
    raw_path = (paths.raw_dir / scene.id / f"{name}.png").resolve()
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    staged_output.parent.mkdir(parents=True, exist_ok=True)

    prev_overlay_display: str | None = None
    overlay_hidden = False
    with contextlib.suppress(Exception):
        overlay_state = page.evaluate(
            """() => {
                const el = document.getElementById('__docsPipelineVideoOverlay');
                if (!el) return null;
                const prev = el.style.display;
                el.style.display = 'none';
                return { display: prev };
            }"""
        )
        if isinstance(overlay_state, dict):
            overlay_hidden = True
            prev_overlay_display = overlay_state.get("display")

    try:
        inject_capture_stability_css(page)
        wait_for_capture_ready(page, timeout_ms=timeout_ms, keep_hover=keep_hover)

        shot_kwargs: dict[str, Any] = {"path": str(raw_path), "animations": "disabled"}
        crop_box: dict[str, float] | None = None
        if selector:
            locator = page.locator(selector).first
            locator.wait_for(state="visible", timeout=timeout_ms)
            locator.screenshot(**shot_kwargs)
            with contextlib.suppress(Exception):
                crop_box = locator.bounding_box(timeout=timeout_ms)
        else:
            if clip:
                shot_kwargs["clip"] = clip
                crop_box = dict(clip)
            shot_kwargs["full_page"] = bool(full_page)
            page.screenshot(**shot_kwargs)

        optimize_png_lossless(raw_path)

        ann_list = list(annotations or [])
        if ann_list:
            from . import annotator, quality

            ann_result = annotator.annotate_screenshot(
                page,
                raw_path,
                staged_output,
                ann_list,
            )
            if crop_box is not None and staged_output.is_file():
                raw_info = parse_png_info(raw_path)
                raw_w = int(raw_info["width"])
                raw_h = int(raw_info["height"])
                staged_rgb, staged_w, staged_h = quality.decode_png_rgb(staged_output)
                if raw_w > 0 and raw_h > 0 and (staged_w != raw_w or staged_h != raw_h):
                    dpr = 1.0
                    with contextlib.suppress(Exception):
                        dpr = float(page.evaluate("() => window.devicePixelRatio || 1") or 1.0)
                    x0 = max(
                        0,
                        min(
                            int(round(float(crop_box["x"]) * dpr)),
                            max(0, staged_w - raw_w),
                        ),
                    )
                    y0 = max(
                        0,
                        min(
                            int(round(float(crop_box["y"]) * dpr)),
                            max(0, staged_h - raw_h),
                        ),
                    )
                    crop_w = min(raw_w, staged_w - x0)
                    crop_h = min(raw_h, staged_h - y0)
                    if crop_w > 0 and crop_h > 0:
                        cropped = staged_rgb[y0 : y0 + crop_h, x0 : x0 + crop_w]
                        _write_rgb_png(staged_output, cropped)
        else:
            shutil.copyfile(raw_path, staged_output)
            ann_result = {
                "ok": True,
                "mode": "passthrough",
                "annotation_count": 0,
                "placements": [],
            }
    finally:
        if overlay_hidden:
            with contextlib.suppress(Exception):
                page.evaluate(
                    """(prevDisplay) => {
                        const el = document.getElementById('__docsPipelineVideoOverlay');
                        if (el) el.style.display = prevDisplay == null ? '' : prevDisplay;
                    }""",
                    prev_overlay_display,
                )

    opt_info = optimize_png_lossless(staged_output)
    png_info = parse_png_info(staged_output)

    return {
        "kind": "image",
        "name": name,
        "output_rel": output_rel,
        "raw_path": str(raw_path),
        "staged_path": str(staged_output),
        "width": int(png_info["width"]),
        "height": int(png_info["height"]),
        "bytes": staged_output.stat().st_size,
        "annotation_result": ann_result,
        "optimization": opt_info,
    }
