"""Video capture overlay, FFmpeg post-processing, speedup badges, and poster export."""

from __future__ import annotations

import base64
import contextlib
import html
import json
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from .doctor import find_ffmpeg_binaries
from .media_capture import optimize_png_lossless
from .schema import VideoSpec

HARD_MAX_BYTES = 2 * 1024 * 1024

# Injected ONLY during video recording sessions (non-persistent; never used for static PNGs).
CURSOR_OVERLAY_JS = r"""
(() => {
  if (window.__docsPipelineVideo) return;
  const ROOT_ID = '__docsPipelineVideoOverlay';
  const root = document.createElement('div');
  root.id = ROOT_ID;
  root.style.cssText = [
    'position: fixed',
    'inset: 0',
    'pointer-events: none',
    'z-index: 2147483647',
    'overflow: hidden',
  ].join(';');

  const cursor = document.createElement('div');
  cursor.id = '__docsPipelineCursor';
  cursor.style.cssText = [
    'position: fixed',
    'left: 0',
    'top: 0',
    'width: 22px',
    'height: 22px',
    'transform: translate3d(-40px, -40px, 0)',
    'transition: transform 220ms cubic-bezier(0.22, 1, 0.36, 1)',
    'filter: drop-shadow(0 2px 4px rgba(0,0,0,0.45))',
    'pointer-events: none',
  ].join(';');
  cursor.innerHTML = `<svg viewBox="0 0 24 24" width="22" height="22" xmlns="http://www.w3.org/2000/svg">
    <path d="M4 2 L4 19 L8.5 14.8 L12 21.5 L14.5 20.2 L11 13.5 L17.5 13.5 Z"
      fill="#ffffff" stroke="#0f172a" stroke-width="1.6" stroke-linejoin="round"/>
  </svg>`;

  const ripples = document.createElement('div');
  ripples.style.cssText = 'position:fixed;inset:0;pointer-events:none;';

  const style = document.createElement('style');
  style.textContent = `
    @keyframes __dpRippleAnim {
      0% { transform: translate(-50%, -50%) scale(0.25); opacity: 0.95; }
      100% { transform: translate(-50%, -50%) scale(1.75); opacity: 0; }
    }
  `;

  root.appendChild(style);
  root.appendChild(ripples);
  root.appendChild(cursor);
  (document.body || document.documentElement).appendChild(root);

  let curX = 24;
  let curY = 24;
  cursor.style.transform = `translate3d(${curX}px, ${curY}px, 0)`;

  window.__docsPipelineVideo = {
    moveTo(x, y, durationMs = 220) {
      curX = Number(x) || 0;
      curY = Number(y) || 0;
      const ms = Math.max(40, Number(durationMs) || 220);
      cursor.style.transition = `transform ${ms}ms cubic-bezier(0.22, 1, 0.36, 1)`;
      cursor.style.transform = `translate3d(${curX}px, ${curY}px, 0)`;
    },
    clickAt(x, y) {
      this.moveTo(x, y, 140);
      const ring = document.createElement('div');
      ring.style.cssText = [
        'position: fixed',
        `left: ${Number(x) || 0}px`,
        `top: ${Number(y) || 0}px`,
        'width: 24px',
        'height: 24px',
        'border-radius: 9999px',
        'border: 2.5px solid #38bdf8',
        'background: rgba(56, 189, 248, 0.16)',
        'animation: __dpRippleAnim 420ms ease-out forwards',
        'pointer-events: none',
      ].join(';');
      ripples.appendChild(ring);
      setTimeout(() => ring.remove(), 480);
    },
    cleanup() {
      root.remove();
      delete window.__docsPipelineVideo;
    },
  };
})();
"""


def has_playwright_ffmpeg() -> bool:
    """Return True if Playwright's bundled ffmpeg executable is present locally."""
    try:
        import playwright

        pw_root = Path(playwright.__file__).resolve().parent
        # Check standard ms-playwright cache locations
        for base in (
            Path.home() / ".cache" / "ms-playwright",
            Path.home() / "AppData" / "Local" / "ms-playwright",
            pw_root / "driver" / "package" / ".local-browsers",
        ):
            if not base.is_dir():
                continue
            for cand in base.glob("ffmpeg-*/*ffmpeg*"):
                if cand.is_file():
                    return True
    except Exception:
        return False
    return False


class CdpScreencastRecorder:
    """Record crisp PNG frames via CDP Page.startScreencast and assemble via FFmpeg."""

    def __init__(self, page: Any, work_dir: Path, *, fps: int = 15) -> None:
        self.page = page
        self.work_dir = work_dir
        self.fps = max(12, min(24, int(fps)))
        self._cdp: Any | None = None
        self._frames: list[tuple[Path, float]] = []
        self._lock = threading.Lock()
        self._seq = 0
        self._stopped = False
        self._t0 = 0.0

    def _alloc_frame_path(self) -> Path:
        with self._lock:
            seq = self._seq
            self._seq += 1
            return self.work_dir / f"frame_{seq:05d}.png"

    def _append_frame(self, fpath: Path, raw_ts: float) -> None:
        with self._lock:
            if self._stopped:
                return
            last_ts = self._frames[-1][1] if self._frames else self._t0 - 0.001
            ts = max(raw_ts, last_ts + 0.001)
            self._frames.append((fpath, ts))

    def start(self) -> None:
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self._t0 = time.monotonic()
        # Capture initial frame immediately
        init_png = self._alloc_frame_path()
        with contextlib.suppress(Exception):
            self.page.screenshot(path=str(init_png))
            if init_png.is_file():
                self._append_frame(init_png, time.monotonic())

        self._cdp = self.page.context.new_cdp_session(self.page)

        def _on_frame(params: dict[str, Any]) -> None:
            with self._lock:
                if self._stopped:
                    return
            sid = params.get("sessionId")
            data_b64 = params.get("data")
            if data_b64:
                fpath = self._alloc_frame_path()
                with contextlib.suppress(Exception):
                    fpath.write_bytes(base64.b64decode(data_b64))
                    if fpath.is_file():
                        self._append_frame(fpath, time.monotonic())
            if sid is not None and self._cdp is not None:
                with contextlib.suppress(Exception):
                    self._cdp.send("Page.screencastFrameAck", {"sessionId": sid})

        self._cdp.on("Page.screencastFrame", _on_frame)
        self._cdp.send(
            "Page.startScreencast",
            {"format": "png", "everyNthFrame": 1},
        )

    def capture_waypoint(self) -> None:
        """Capture an explicit frame if screencast has not emitted one recently."""
        with self._lock:
            if self._stopped:
                return
            recent = bool(self._frames) and (time.monotonic() - self._frames[-1][1]) < 0.18
        if recent:
            return
        fpath = self._alloc_frame_path()
        with contextlib.suppress(Exception):
            self.page.screenshot(path=str(fpath))
            if fpath.is_file():
                self._append_frame(fpath, time.monotonic())

    def stop(self) -> Path:
        with self._lock:
            if self._stopped:
                return self.work_dir / "raw_screencast.mkv"
        final_png = self._alloc_frame_path()
        with contextlib.suppress(Exception):
            self.page.screenshot(path=str(final_png))
            if final_png.is_file():
                self._append_frame(final_png, time.monotonic())

        with self._lock:
            self._stopped = True
            frames = list(self._frames)

        if self._cdp is not None:
            with contextlib.suppress(Exception):
                self._cdp.send("Page.stopScreencast")
            with contextlib.suppress(Exception):
                self._cdp.detach()
            self._cdp = None

        if len(frames) < 2:
            raise RuntimeError("CDP screencast captured fewer than 2 frames")

        ffmpeg_bin, _ = find_ffmpeg_binaries()
        if not ffmpeg_bin:
            raise RuntimeError("FFmpeg binary is required to assemble screencast frames")

        concat_path = self.work_dir / "frames.ffconcat"
        lines = ["ffconcat version 1.0"]
        for idx in range(len(frames) - 1):
            fpath, t_cur = frames[idx]
            _, t_next = frames[idx + 1]
            dur = max(0.03, min(3.0, t_next - t_cur))
            lines.append(f"file '{fpath.name}'")
            lines.append(f"duration {dur:.4f}")
        last_path, _ = frames[-1]
        lines.append(f"file '{last_path.name}'")
        lines.append("duration 0.2500")
        lines.append(f"file '{last_path.name}'")
        concat_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

        out_mkv = self.work_dir / "raw_screencast.mkv"
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-v",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_path),
                "-vf",
                f"scale=trunc(iw/2)*2:trunc(ih/2)*2,fps={self.fps},format=yuv420p",
                "-c:v",
                "ffv1",
                "-an",
                str(out_mkv),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0 or not out_mkv.is_file():
            raise RuntimeError(f"FFmpeg screencast assembly failed: {proc.stderr.strip()}")
        return out_mkv


def inject_cursor_overlay(page: Any) -> None:
    """Inject the synthetic cursor and click-ripple overlay for video recording."""
    with contextlib.suppress(Exception):
        page.evaluate(CURSOR_OVERLAY_JS)


def move_cursor_smooth(page: Any, x: float, y: float, duration_ms: int = 220) -> None:
    """Animate synthetic cursor + real Playwright mouse to *(x, y)*."""
    with contextlib.suppress(Exception):
        page.evaluate(
            "(args) => window.__docsPipelineVideo && "
            "window.__docsPipelineVideo.moveTo(args.x, args.y, args.ms)",
            {"x": float(x), "y": float(y), "ms": int(duration_ms)},
        )
    with contextlib.suppress(Exception):
        page.mouse.move(float(x), float(y), steps=max(4, int(duration_ms // 25)))


def emit_click_ripple(page: Any, x: float, y: float) -> None:
    """Show a synthetic click ripple at *(x, y)* during video recording."""
    with contextlib.suppress(Exception):
        page.evaluate(
            "(args) => window.__docsPipelineVideo && "
            "window.__docsPipelineVideo.clickAt(args.x, args.y)",
            {"x": float(x), "y": float(y)},
        )


def probe_ffmpeg_encoders(ffmpeg_bin: str) -> set[str]:
    """Return set of encoder names reported by ``ffmpeg -encoders``."""
    proc = subprocess.run(
        [ffmpeg_bin, "-hide_banner", "-encoders"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    encoders: set[str] = set()
    for line in (proc.stdout + "\n" + proc.stderr).splitlines():
        m = re.match(r"^\s*[A-Z.]{6}\s+([A-Za-z0-9_.-]+)\b", line)
        if m:
            encoders.add(m.group(1))
    return encoders


def _parse_fps_str(rate_text: str | None) -> float:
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


def probe_video_metadata(ffprobe_bin: str, video_path: Path) -> dict[str, Any]:
    """Inspect stream dimensions, FPS, duration, and byte size using ffprobe."""
    proc = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,r_frame_rate,avg_frame_rate,duration,nb_frames",
            "-show_entries",
            "format=duration,size",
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
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {video_path}: {proc.stderr.strip()}")
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams") or []
    if not streams:
        raise RuntimeError(f"No video stream in {video_path}")
    s0 = streams[0]
    fps = _parse_fps_str(s0.get("avg_frame_rate")) or _parse_fps_str(s0.get("r_frame_rate"))
    nb_raw = s0.get("nb_frames")
    nb_frames = int(nb_raw) if nb_raw and str(nb_raw).isdigit() else 0
    dur_raw = s0.get("duration") or (data.get("format") or {}).get("duration")
    duration_s = float(dur_raw) if dur_raw else (nb_frames / fps if fps > 0 else 0.0)
    return {
        "width": int(s0.get("width") or 0),
        "height": int(s0.get("height") or 0),
        "fps": round(fps, 3),
        "duration_s": round(duration_s, 3),
        "nb_frames": nb_frames,
        "bytes": video_path.stat().st_size if video_path.is_file() else 0,
    }


def render_badge_png(browser: Any | None, text: str, out_png: Path) -> Path | None:
    """Render a crisp transparent UTF-8 pill badge PNG via headless Chromium."""
    if browser is None or not text.strip():
        return None
    out_png.parent.mkdir(parents=True, exist_ok=True)
    text_px = sum(13.5 if ord(ch) > 127 else 8.0 for ch in text)
    width = int(max(120, min(520, text_px + 38)))
    height = 36
    escaped = html.escape(text.strip())
    html_doc = (
        "<!doctype html><html><body style='margin:0;padding:0;background:transparent;'>"
        f"<div style='display:inline-flex;align-items:center;gap:6px;height:{height - 4}px;"
        "padding:0 12px;border-radius:999px;background:rgba(15,23,42,0.88);"
        "border:1.5px solid #38bdf8;color:#f8fafc;font-family:Noto Sans CJK SC,"
        "Microsoft YaHei,DejaVu Sans,sans-serif;font-size:13px;font-weight:600;"
        "white-space:nowrap;box-sizing:border-box;'>"
        "<span style='color:#38bdf8;'>⚡</span>"
        f"<span>{escaped}</span></div></body></html>"
    )
    ctx = browser.new_context(viewport={"width": width, "height": height})
    try:
        p = ctx.new_page()
        p.set_content(html_doc, wait_until="load")
        p.screenshot(path=str(out_png), omit_background=True)
        return out_png if out_png.is_file() else None
    finally:
        with contextlib.suppress(Exception):
            ctx.close()


def _build_timeline_intervals(
    raw_duration_s: float,
    step_timings: list[dict[str, Any]],
    video_spec: VideoSpec,
) -> tuple[list[dict[str, Any]], float]:
    """Partition [0, raw_duration_s] into contiguous timeline segments."""
    if raw_duration_s <= 0.1:
        return [], 0.0

    timing_by_step = {
        int(t["step_index"]): t
        for t in step_timings
        if isinstance(t, dict) and "step_index" in t
    }
    seg_by_step = {int(seg.step_index): seg for seg in video_spec.segments}

    # Build raw markers for any configured segment whose step timing exists
    events: list[tuple[float, float, Any]] = []
    for step_idx, seg in sorted(seg_by_step.items()):
        t = timing_by_step.get(step_idx)
        if not t:
            continue
        s0 = max(0.0, min(raw_duration_s, float(t.get("start_s", 0.0))))
        s1 = max(s0, min(raw_duration_s, float(t.get("end_s", s0))))
        if s1 - s0 >= 0.15:
            events.append((s0, s1, seg))

    intervals: list[dict[str, Any]] = []
    cursor = 0.0
    for s0, s1, seg in sorted(events, key=lambda x: x[0]):
        if s0 > cursor + 0.12:
            intervals.append(
                {
                    "start_s": cursor,
                    "end_s": s0,
                    "mode": "realtime",
                    "factor": 1.0,
                    "badge": None,
                    "hold_s": 0.0,
                }
            )
            cursor = s0
        seg_start = max(cursor, s0)
        if s1 - seg_start >= 0.12:
            raw_dur = s1 - seg_start
            factor = 1.0
            if seg.mode == "speedup":
                if seg.speed_factor:
                    factor = float(seg.speed_factor)
                elif seg.max_wait_display_s and raw_dur > float(seg.max_wait_display_s):
                    factor = min(10.0, max(1.0, raw_dur / float(seg.max_wait_display_s)))
                else:
                    factor = 3.0 if raw_dur > 1.5 else 1.5
            intervals.append(
                {
                    "start_s": seg_start,
                    "end_s": s1,
                    "mode": seg.mode,
                    "factor": max(0.25, min(12.0, factor)),
                    "badge": seg.badge if seg.mode == "speedup" else None,
                    "hold_s": float(seg.hold_ms) / 1000.0 if seg.hold_ms else 0.0,
                }
            )
            cursor = s1

    if raw_duration_s - cursor >= 0.12 or not intervals:
        intervals.append(
            {
                "start_s": cursor,
                "end_s": raw_duration_s,
                "mode": "realtime",
                "factor": 1.0,
                "badge": None,
                "hold_s": 0.0,
            }
        )

    # Calculate projected duration and clamp cleanly within [min_duration_s, max_duration_s]
    def _proj(items: list[dict[str, Any]]) -> float:
        return sum(((it["end_s"] - it["start_s"]) / it["factor"]) + it["hold_s"] for it in items)

    total_out = _proj(intervals)
    if total_out > video_spec.max_duration_s and total_out > 0.1:
        target_max = max(float(video_spec.min_duration_s), float(video_spec.max_duration_s) - 0.5)
        scale_up = total_out / target_max
        for it in intervals:
            it["factor"] = min(12.0, it["factor"] * scale_up)
            it["hold_s"] = 0.0
        total_out = _proj(intervals)

    extra_pad_s = 0.0
    if total_out < video_spec.min_duration_s:
        deficit = float(video_spec.min_duration_s) - total_out
        # Keep static tail pad <= 2.2s (well below quality.py max_static_stretch_s=3.5s)
        # and gently slow down realtime segments if needed for very short recordings.
        if deficit > 2.2 and total_out > 0.5:
            rt_dur = sum(
                (it["end_s"] - it["start_s"]) / it["factor"]
                for it in intervals
                if it["mode"] != "speedup"
            )
            if rt_dur > 0.5:
                target_rt = rt_dur + (deficit - 2.0)
                slow_scale = max(0.35, rt_dur / target_rt)
                for it in intervals:
                    if it["mode"] != "speedup":
                        it["factor"] *= slow_scale
                total_out = _proj(intervals)
                deficit = max(0.0, float(video_spec.min_duration_s) - total_out)
        extra_pad_s = min(2.4, max(0.0, deficit + 0.15))

    # Assign output timestamps for speedup badge overlays
    t_out = 0.0
    for it in intervals:
        dur_out = ((it["end_s"] - it["start_s"]) / it["factor"]) + it["hold_s"]
        it["out_start_s"] = t_out
        it["out_end_s"] = t_out + dur_out
        t_out += dur_out

    return intervals, extra_pad_s


def _build_master_video(
    ffmpeg_bin: str,
    raw_video_path: Path,
    master_mp4_or_nut: Path,
    intervals: list[dict[str, Any]],
    extra_pad_s: float,
    fps: int,
    badge_files: list[tuple[float, float, Path]],
) -> None:
    """Apply segment speedup/trim, padding, FPS normalization, and badge overlays."""
    cmd: list[str] = [ffmpeg_bin, "-y", "-v", "error", "-i", str(raw_video_path)]
    for _, _, badge_png in badge_files:
        cmd.extend(["-loop", "1", "-i", str(badge_png)])

    filter_parts: list[str] = []
    if len(intervals) <= 1 and (not intervals or abs(intervals[0]["factor"] - 1.0) < 0.05):
        base_chain = (
            f"[0:v]scale=trunc(iw/2)*2:trunc(ih/2)*2,fps={fps},"
            "format=yuv420p"
        )
        if extra_pad_s > 0.05:
            base_chain += f",tpad=stop_mode=clone:stop_duration={extra_pad_s:.3f}"
        base_chain += "[vbase]"
        filter_parts.append(base_chain)
    else:
        seg_labels: list[str] = []
        for idx, it in enumerate(intervals):
            lbl = f"[s{idx}]"
            seg_labels.append(lbl)
            pts_factor = 1.0 / max(0.2, float(it["factor"]))
            seg_filter = (
                f"[0:v]trim=start={it['start_s']:.3f}:end={it['end_s']:.3f},"
                f"setpts={pts_factor:.4f}*(PTS-STARTPTS)"
            )
            if it["hold_s"] > 0.05:
                seg_filter += f",tpad=stop_mode=clone:stop_duration={it['hold_s']:.3f}"
            seg_filter += lbl
            filter_parts.append(seg_filter)
        concat_inputs = "".join(seg_labels)
        pad_tail = (
            f",tpad=stop_mode=clone:stop_duration={extra_pad_s:.3f}"
            if extra_pad_s > 0.05
            else ""
        )
        filter_parts.append(
            f"{concat_inputs}concat=n={len(intervals)}:v=1:a=0,"
            f"scale=trunc(iw/2)*2:trunc(ih/2)*2,fps={fps},format=yuv420p{pad_tail}[vbase]"
        )

    cur_label = "[vbase]"
    for b_idx, (t0, t1, _) in enumerate(badge_files):
        in_idx = b_idx + 1
        next_label = f"[vov{b_idx}]"
        filter_parts.append(
            f"{cur_label}[{in_idx}:v]overlay=W-w-16:16:"
            f"enable='between(t,{t0:.3f},{t1:.3f})':shortest=1{next_label}"
        )
        cur_label = next_label

    # Lossless intermediate matroska/ffv1 or high-bitrate raw y4m/mkv for crisp re-encoding
    cmd.extend(
        [
            "-filter_complex",
            ";".join(filter_parts),
            "-map",
            cur_label,
            "-c:v",
            "ffv1",
            "-an",
            str(master_mp4_or_nut),
        ]
    )
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"FFmpeg master timeline build failed ({proc.returncode}): {proc.stderr.strip()}"
        )


def process_recorded_video(
    raw_video_path: Path,
    video_spec: VideoSpec,
    step_timings: list[dict[str, Any]],
    staging_paths: dict[str, Path],
    *,
    browser: Any | None = None,
    max_video_bytes: int = 1572864,
    work_dir: Path,
) -> dict[str, Any]:
    """Post-process raw Playwright recording into WebM, optional MP4/WebP/GIF, and poster PNG."""
    ffmpeg_bin, ffprobe_bin = find_ffmpeg_binaries()
    if not ffmpeg_bin or not ffprobe_bin:
        raise RuntimeError(
            "FFmpeg/FFprobe binaries are required for video post-processing "
            "(set $EPRJPHYS_FFMPEG_BIN or add ffmpeg/ffprobe to PATH)."
        )
    if not raw_video_path.is_file():
        raise FileNotFoundError(f"Recorded raw video missing: {raw_video_path}")

    encoders = probe_ffmpeg_encoders(ffmpeg_bin)
    raw_meta = probe_video_metadata(ffprobe_bin, raw_video_path)
    raw_duration_s = float(raw_meta.get("duration_s") or 0.0)

    work_dir.mkdir(parents=True, exist_ok=True)
    intervals, extra_pad_s = _build_timeline_intervals(raw_duration_s, step_timings, video_spec)

    badge_files: list[tuple[float, float, Path]] = []
    for idx, it in enumerate(intervals):
        badge_text = it.get("badge")
        if badge_text:
            badge_png = render_badge_png(
                browser, str(badge_text), work_dir / f"badge_{idx}.png"
            )
            if badge_png is not None:
                badge_files.append((float(it["out_start_s"]), float(it["out_end_s"]), badge_png))

    master_mkv = work_dir / "master.mkv"
    _build_master_video(
        ffmpeg_bin,
        raw_video_path,
        master_mkv,
        intervals,
        extra_pad_s,
        int(video_spec.fps),
        badge_files,
    )
    master_meta = probe_video_metadata(ffprobe_bin, master_mkv)
    master_dur = float(master_meta.get("duration_s") or raw_duration_s)

    warnings: list[str] = []
    outputs: dict[str, dict[str, Any]] = {}

    # 1. Extract crisp poster PNG (near end of clip so solved UI is visible)
    poster_path = staging_paths["poster"]
    poster_path.parent.mkdir(parents=True, exist_ok=True)
    poster_ts = max(0.0, master_dur * 0.85)
    poster_proc = subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-ss",
            f"{poster_ts:.3f}",
            "-i",
            str(master_mkv),
            "-frames:v",
            "1",
            str(poster_path),
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if poster_proc.returncode != 0 or not poster_path.is_file():
        raise RuntimeError(f"Poster extraction failed: {poster_proc.stderr.strip()}")
    optimize_png_lossless(poster_path)

    # 2. Encode each requested format
    byte_limit = min(int(max_video_bytes), HARD_MAX_BYTES - 1)
    for fmt in video_spec.formats:
        out_path = staging_paths[fmt]
        out_path.parent.mkdir(parents=True, exist_ok=True)

        if fmt == "webm":
            if "libvpx-vp9" not in encoders:
                raise RuntimeError("FFmpeg lacks libvpx-vp9 encoder required for .webm output")
            encoded_ok = False
            attempts_vp9 = (
                (32, "iw:ih"),
                (38, "iw:ih"),
                (42, "trunc(iw*0.85/2)*2:trunc(ih*0.85/2)*2"),
            )
            for crf, scale_expr in attempts_vp9:
                proc = subprocess.run(
                    [
                        ffmpeg_bin,
                        "-y",
                        "-v",
                        "error",
                        "-i",
                        str(master_mkv),
                        "-vf",
                        f"scale={scale_expr}",
                        "-c:v",
                        "libvpx-vp9",
                        "-crf",
                        str(crf),
                        "-b:v",
                        "0",
                        "-row-mt",
                        "1",
                        "-pix_fmt",
                        "yuv420p",
                        "-an",
                        str(out_path),
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
                if (
                    proc.returncode == 0
                    and out_path.is_file()
                    and out_path.stat().st_size <= byte_limit
                ):
                    encoded_ok = True
                    break
            if not encoded_ok and not out_path.is_file():
                raise RuntimeError(f"VP9 webm encode failed for {out_path}")
            meta = probe_video_metadata(ffprobe_bin, out_path)
            outputs[fmt] = {"path": str(out_path), **meta}

        elif fmt == "mp4":
            h264_enc = (
                "libx264"
                if "libx264" in encoders
                else ("libopenh264" if "libopenh264" in encoders else None)
            )
            if h264_enc is None:
                warnings.append(
                    "Skipped .mp4 output: neither libx264 nor libopenh264 is available in FFmpeg."
                )
                continue
            attempts: list[list[str]]
            if h264_enc == "libx264":
                attempts = [
                    ["-c:v", "libx264", "-crf", "23", "-preset", "medium"],
                    ["-c:v", "libx264", "-crf", "28", "-preset", "medium"],
                ]
            else:
                attempts = [
                    ["-c:v", "libopenh264", "-b:v", "850k"],
                    ["-c:v", "libopenh264", "-b:v", "550k"],
                ]
            for enc_args in attempts:
                proc = subprocess.run(
                    [
                        ffmpeg_bin,
                        "-y",
                        "-v",
                        "error",
                        "-i",
                        str(master_mkv),
                        *enc_args,
                        "-pix_fmt",
                        "yuv420p",
                        "-movflags",
                        "+faststart",
                        "-an",
                        str(out_path),
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
                if (
                    proc.returncode == 0
                    and out_path.is_file()
                    and out_path.stat().st_size <= byte_limit
                ):
                    break
            if not out_path.is_file() or out_path.stat().st_size == 0:
                warnings.append(f"MP4 encode with {h264_enc} failed; relying on .webm output.")
                with contextlib.suppress(OSError):
                    out_path.unlink(missing_ok=True)
                continue
            meta = probe_video_metadata(ffprobe_bin, out_path)
            outputs[fmt] = {"path": str(out_path), **meta}

        elif fmt == "webp":
            if "libwebp_anim" not in encoders:
                warnings.append("Skipped animated .webp output: libwebp_anim encoder missing.")
                continue
            proc = subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(master_mkv),
                    "-c:v",
                    "libwebp_anim",
                    "-loop",
                    "0",
                    "-q:v",
                    "75",
                    "-an",
                    str(out_path),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if proc.returncode == 0 and out_path.is_file():
                meta = probe_video_metadata(ffprobe_bin, out_path)
                outputs[fmt] = {"path": str(out_path), **meta}

        elif fmt == "gif":
            if "gif" not in encoders:
                warnings.append("Skipped .gif output: gif encoder missing.")
                continue
            proc = subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(master_mkv),
                    "-vf",
                    "split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse",
                    str(out_path),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if proc.returncode == 0 and out_path.is_file():
                meta = probe_video_metadata(ffprobe_bin, out_path)
                outputs[fmt] = {"path": str(out_path), **meta}

    if not outputs:
        raise RuntimeError(
            f"Video post-processing produced no valid video files (warnings={warnings})"
        )

    with contextlib.suppress(OSError):
        shutil.rmtree(work_dir, ignore_errors=True)

    return {
        "ok": True,
        "outputs": outputs,
        "poster": {
            "path": str(poster_path),
            "bytes": poster_path.stat().st_size,
        },
        "warnings": warnings,
        "raw_duration_s": raw_duration_s,
    }
