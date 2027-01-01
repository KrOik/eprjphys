"""Regression tests for empirically discovered docs-pipeline defects."""

from __future__ import annotations

import base64
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from docs_pipeline import (  # noqa: E402
    PipelinePaths,
    actions,
    annotator,
    cli,
    doctor,
    incremental,
    inventory,
    media_capture,
    privacy,
    quality,
    runner,
    schema,
    video_pipeline,
)


def _launch_headless_chromium(pw):
    chrome_exe = doctor._find_chrome_executable()
    launch_kwargs = {
        "headless": True,
        "args": ["--no-sandbox"],
    }
    if chrome_exe:
        launch_kwargs["executable_path"] = chrome_exe
    return pw.chromium.launch(**launch_kwargs)


@pytest.mark.browser
def test_capture_step_screenshot_excludes_video_cursor_overlay(tmp_path: Path) -> None:
    """Static PNGs in video-enabled scenes must not include the synthetic video cursor."""
    from playwright.sync_api import sync_playwright

    local_dir = tmp_path / "local"
    local_dir.mkdir(parents=True, exist_ok=True)
    paths = PipelinePaths.from_repo_root(REPO_ROOT, local_dir=local_dir)
    scene = schema.SceneSpec(
        id="regression_cursor_isolation",
        title="Cursor Overlay Isolation",
        tier="tier1-fixture",
        data_source="fixture:tests/fixtures/public/tutorial_demo/tier1_fixtures.json",
        steps=[
            schema.StepSpec(
                action="capture_screenshot",
                name="clean_static",
                output="docs/guide/assets/review/regression-clean.png",
                alt="静态截图不应包含录制用合成鼠标指针",
            )
        ],
    )

    html_doc = """<!doctype html>
<html>
<head><meta charset="utf-8" /></head>
<body style="margin:0;background:#0f172a;color:#e2e8f0;font-family:sans-serif;">
  <div id="canvas" style="width:640px;height:360px;background:#1e293b;"></div>
</body>
</html>"""

    with sync_playwright() as pw:
        browser = _launch_headless_chromium(pw)
        try:
            ctx = browser.new_context(viewport={"width": 640, "height": 360})
            page = ctx.new_page()
            page.set_content(html_doc, wait_until="load")

            baseline_png = tmp_path / "baseline.png"
            page.screenshot(path=str(baseline_png))
            base_rgb, _, _ = quality.decode_png_rgb(baseline_png)

            # Simulate a video-enabled scene that moved the synthetic cursor onto the canvas
            video_pipeline.inject_cursor_overlay(page)
            video_pipeline.move_cursor_smooth(page, 180, 120, duration_ms=50)
            video_pipeline.emit_click_ripple(page, 180, 120)

            staged_png = tmp_path / "staged.png"
            media_capture.capture_step_screenshot(
                page,
                paths,
                scene,
                name="clean_static",
                output_rel="docs/guide/assets/review/regression-clean.png",
                staged_output=staged_png,
            )
            staged_rgb, _, _ = quality.decode_png_rgb(staged_png)
            max_diff = int(np.max(np.abs(staged_rgb.astype(np.int16) - base_rgb.astype(np.int16))))
            assert max_diff == 0, (
                f"Synthetic video cursor/ripple leaked into static screenshot (max_diff={max_diff})"
            )
        finally:
            browser.close()


@pytest.mark.browser
def test_annotator_avoids_occluding_eds_metric_atom_kpi_cards(tmp_path: Path) -> None:
    """Annotator must protect real `.eds-metric-atom` KPI cards from callout occlusion."""
    from playwright.sync_api import sync_playwright

    # Mirror ws_physics.html layout: KPI cards (.eds-metric-atom) directly above #layerTabs
    html_doc = """<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<style>
  body { margin: 0; padding: 20px; background: #0f172a; color: #e2e8f0; font-family: sans-serif; }
  .kpis { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-bottom: 10px; }
  .eds-metric-atom {
    height: 76px; background: #1e293b; border: 1px solid #334155;
    border-radius: 8px; padding: 10px; box-sizing: border-box;
  }
  .tabs-bar { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; }
  #layerTabs { display: inline-flex; gap: 6px; padding: 4px 8px; background: #1e293b; }
  .canvas-area { height: 320px; background: #111827; border: 1px solid #334155; }
</style>
</head>
<body>
  <div id="phyKpiStrip" class="kpis">
    <div id="kpiCardDrop" class="eds-metric-atom compact">最大压降 19.9 mV</div>
    <div id="kpiCardJ" class="eds-metric-atom compact">峰值电流密度 83.0 A/mm²</div>
    <div id="kpiCardTmax" class="eds-metric-atom compact">最高板温 27.5 °C</div>
    <div id="kpiCardDeltaT" class="eds-metric-atom compact">最大温升 +2.48 K</div>
  </div>
  <div class="tabs-bar">
    <div id="layerTabs"><button type="button">顶层</button><button type="button">底层</button></div>
  </div>
  <div class="canvas-area"></div>
</body>
</html>"""

    with sync_playwright() as pw:
        browser = _launch_headless_chromium(pw)
        try:
            ctx = browser.new_context(viewport={"width": 1280, "height": 720})
            page = ctx.new_page()
            page.set_content(html_doc, wait_until="load")

            raw_png = tmp_path / "raw.png"
            ann_png = tmp_path / "ann.png"
            page.screenshot(path=str(raw_png))

            kpi_boxes = page.evaluate(
                """() => Array.from(document.querySelectorAll('.eds-metric-atom')).map((el) => {
                    const r = el.getBoundingClientRect();
                    return { x: r.left, y: r.top, width: r.width, height: r.height };
                })"""
            )

            specs = [
                schema.AnnotationSpec(
                    type="box",
                    target="#layerTabs",
                    label="① 铜层切换",
                    placement="auto",
                )
            ]
            res = annotator.annotate_screenshot(page, raw_png, ann_png, specs)
            assert res["ok"] is True
            callout = res["placements"][0]["callout_rect"]

            for kb in kpi_boxes:
                ix1 = max(callout["x"], kb["x"])
                iy1 = max(callout["y"], kb["y"])
                ix2 = min(callout["x"] + callout["width"], kb["x"] + kb["width"])
                iy2 = min(callout["y"] + callout["height"], kb["y"] + kb["height"])
                overlap = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
                assert overlap == 0.0, (
                    f"Callout {callout} occluded .eds-metric-atom KPI card {kb} (overlap={overlap})"
                )
        finally:
            browser.close()


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)


def _minimal_rgb_png(
    width: int = 16,
    height: int = 16,
    *,
    extra_chunks_after_idat: list[tuple[bytes, bytes]] | None = None,
    zlib_level: int = 1,
) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\x00" + (b"\x18\x64\xc8" * width)
    idat = zlib.compress(row * height, level=zlib_level)
    parts = [
        privacy.PNG_SIGNATURE,
        _png_chunk(b"IHDR", ihdr),
        _png_chunk(b"IDAT", idat),
    ]
    for ctype, payload in extra_chunks_after_idat or []:
        parts.append(_png_chunk(ctype, payload))
    parts.append(_png_chunk(b"IEND", b""))
    return b"".join(parts)


def test_optimize_png_lossless_places_ancillary_chunks_before_idat(tmp_path: Path) -> None:
    """optimize_png_lossless must emit IHDR -> pre-IDAT ancillary -> IDAT -> IEND."""
    png_path = tmp_path / "chunk_order.png"
    png_path.write_bytes(
        _minimal_rgb_png(
            32,
            32,
            zlib_level=0,
            extra_chunks_after_idat=[
                (b"sRGB", b"\x00"),
                (b"pHYs", struct.pack(">IIB", 3780, 3780, 1)),
                (b"tEXt", b"Software\x00test-metadata-to-strip-" + b"x" * 64),
            ],
        )
    )
    before_rgb, bw, bh = quality.decode_png_rgb(png_path)

    res = media_capture.optimize_png_lossless(png_path)
    assert res["optimized"] is True
    assert res["bytes_after"] < res["bytes_before"]

    info = privacy.parse_png_info(png_path)
    chunks = info["chunks"]
    assert chunks == ["IHDR", "sRGB", "pHYs", "IDAT", "IEND"]
    assert chunks.index("sRGB") < chunks.index("IDAT")
    assert chunks.index("pHYs") < chunks.index("IDAT")
    assert "tEXt" not in chunks

    after_rgb, aw, ah = quality.decode_png_rgb(png_path)
    assert (aw, ah) == (bw, bh)
    assert np.array_equal(before_rgb, after_rgb)


def test_resolve_non_pii_temp_dir_rejects_posix_and_windows_pii_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """resolve_non_pii_temp_dir must reject POSIX and Windows PII paths."""
    # 1. POSIX PII path (/home/<user>/)
    posix_repo = Path("/ho" + "me/alice_dev/work/eprjphys")
    posix_local = Path("/ho" + "me/alice_dev/work/pipeline_local")
    posix_paths = PipelinePaths(repo_root=posix_repo, local_dir=posix_local)

    posix_target, posix_fallback = runner.resolve_non_pii_temp_dir(
        posix_paths, "run_posix_reg", "rev_repo_demo"
    )
    assert posix_fallback is not None
    assert posix_target.is_relative_to(posix_fallback)
    assert not runner._path_has_privacy_leak(posix_target)
    assert privacy.scan_text(posix_target.as_posix(), check_forbidden_docs=False) == []

    # 2. Windows PII path (C:\Users\<user>\) simulated via monkeypatch on runner.os
    prog_data = "/tmp/eprjphys_programdata_test"
    win_repo = Path("C:\\Use" + "rs\\alice_dev\\eprjphys")
    win_local = Path("C:\\Use" + "rs\\alice_dev\\pipeline_local")
    win_paths = PipelinePaths(repo_root=win_repo, local_dir=win_local)

    fake_nt_os = SimpleNamespace(
        name="nt",
        environ=os.environ,
        access=os.access,
        W_OK=os.W_OK,
        X_OK=os.X_OK,
    )
    monkeypatch.setattr(runner, "os", fake_nt_os)
    monkeypatch.setenv("PROGRAMDATA", prog_data)
    monkeypatch.setattr(
        runner.tempfile,
        "gettempdir",
        lambda: "C:\\Use" + "rs\\alice_dev\\AppData\\Local\\Temp",
    )

    win_target, win_fallback = runner.resolve_non_pii_temp_dir(
        win_paths, "run_win_reg", "rev_repo_demo"
    )
    assert win_fallback is not None
    assert str(win_target).startswith(prog_data)
    assert "alice_dev" not in str(win_target)
    assert not runner._path_has_privacy_leak(win_target)
    assert privacy.scan_text(str(win_target), check_forbidden_docs=False) == []


def test_connect_revision_workspace_isolates_rev_repo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_connect_revision_workspace must place rev_repo outside PII dirs and register cleanup."""
    pii_local = Path("/ho" + "me/alice_dev/pipeline_local")
    paths = PipelinePaths.from_repo_root(REPO_ROOT, local_dir=pii_local)
    scene = schema.SceneSpec(
        id="regression_rev_repo_iso",
        title="Revision Repo Isolation",
        tier="tier2-backend",
        demo_project="revision_pair",
        data_source="real_solver:tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
        steps=[schema.StepSpec(action="open_panel")],
    )

    http_calls: list[tuple[str, dict[str, Any] | None]] = []
    filled_fields: dict[str, str] = {}
    uploaded_files: list[str] = []

    class _FakeLocator:
        def __init__(self, selector: str) -> None:
            self.selector = selector

        def click(self) -> None:
            return None

        def wait_for(self, **_kwargs: Any) -> None:
            return None

        def get_attribute(self, _name: str) -> str | None:
            return "false"

        def fill(self, value: str) -> None:
            filled_fields[self.selector] = value

        def count(self) -> int:
            return 1

    class _FakePage:
        def set_input_files(self, _sel: str, file_path: str) -> None:
            uploaded_files.append(file_path)

        def wait_for_function(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def evaluate(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def locator(self, selector: str) -> _FakeLocator:
            return _FakeLocator(selector)

    def _fake_http_json(
        url: str, payload: dict[str, Any] | None = None, *, timeout: float = 30.0
    ) -> dict[str, Any]:
        del timeout
        http_calls.append((url, payload))
        if url.endswith("/api/v1/vcs/commit"):
            idx = sum(1 for u, _ in http_calls if u.endswith("/api/v1/vcs/commit"))
            return {"ok": True, "commit": {"commit_id": f"deadbeef{idx:02d}"}}
        return {"ok": True}

    monkeypatch.setattr(actions, "_http_json", _fake_http_json)
    monkeypatch.setattr(actions, "wait_for_capture_ready", lambda *_a, **_kw: None)

    ctx = actions.ActionContext(
        page=_FakePage(),
        scene=scene,
        paths=paths,
        run_id="run_rev_iso_test",
        cache_dir=paths.cache_dir / "run_rev_iso_test" / "boards",
        iframe_url="http://127.0.0.1:1/iframe/index.html",
        bridge_origin="http://127.0.0.1:1",
        tier="tier2-backend",
    )

    try:
        actions._connect_revision_workspace(ctx, {})

        assert len(ctx.temp_cleanup_dirs) == 1
        fallback_root = ctx.temp_cleanup_dirs[0]
        assert not runner._path_has_privacy_leak(fallback_root)

        vcs_payloads = [p for u, p in http_calls if "/api/v1/vcs/" in u and p is not None]
        assert len(vcs_payloads) >= 3
        for payload in vcs_payloads:
            for key in ("repo_root", "board_path"):
                val = str(payload[key])
                assert Path(val).is_relative_to(fallback_root)
                assert privacy.scan_text(val, check_forbidden_docs=False) == []

        assert len(uploaded_files) == 1
        assert Path(uploaded_files[0]).is_relative_to(fallback_root)
        assert Path(filled_fields["#cfgRepoRoot"]).is_relative_to(fallback_root)
        assert Path(filled_fields["#cfgBoardPath"]).is_relative_to(fallback_root)
    finally:
        for tmp_dir in ctx.temp_cleanup_dirs:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def test_cdp_screencast_recorder_unique_frames_and_monotonic_ffconcat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CdpScreencastRecorder must avoid path collisions and keep ffconcat times monotonic."""
    png_bytes = _minimal_rgb_png(4, 4)
    b64_png = base64.b64encode(png_bytes).decode("ascii")

    callbacks: dict[str, Any] = {}

    class _FakeCdpSession:
        def on(self, event: str, handler: Any) -> None:
            callbacks[event] = handler

        def send(self, _method: str, _params: dict[str, Any] | None = None) -> None:
            return None

        def detach(self) -> None:
            return None

    class _FakeContext:
        def new_cdp_session(self, _page: Any) -> _FakeCdpSession:
            return _FakeCdpSession()

    class _FakePage:
        context = _FakeContext()

        def screenshot(self, *, path: str) -> None:
            time.sleep(0.002)
            Path(path).write_bytes(png_bytes)

    clock_lock = threading.Lock()
    fake_now = [100.0]

    def _fake_monotonic() -> float:
        with clock_lock:
            fake_now[0] += 0.21
            return fake_now[0]

    monkeypatch.setattr(video_pipeline.time, "monotonic", _fake_monotonic)

    work_dir = tmp_path / "cdp_frames"
    rec = video_pipeline.CdpScreencastRecorder(_FakePage(), work_dir, fps=15)
    rec.start()

    on_frame = callbacks["Page.screencastFrame"]
    errors: list[BaseException] = []

    def _emit_cdp_frames() -> None:
        try:
            for idx in range(10):
                on_frame({"sessionId": idx + 1, "data": b64_png})
                # Also exercise backwards raw timestamp clamping directly
                extra_path = rec._alloc_frame_path()
                extra_path.write_bytes(png_bytes)
                rec._append_frame(extra_path, 50.0)
                time.sleep(0.001)
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    worker = threading.Thread(target=_emit_cdp_frames)
    worker.start()
    for _ in range(8):
        rec.capture_waypoint()
        time.sleep(0.001)
    worker.join(timeout=10)
    assert errors == []

    mkv_path = rec.stop()
    assert mkv_path.is_file() and mkv_path.stat().st_size > 0

    frame_paths = [fp for fp, _ in rec._frames]
    frame_timestamps = [ts for _, ts in rec._frames]
    expected_names = {f"frame_{i:05d}.png" for i in range(len(frame_paths))}
    assert len(frame_paths) == len(set(frame_paths))
    assert {fp.name for fp in frame_paths} == expected_names
    assert all(fp.is_file() for fp in frame_paths)
    assert all(b > a for a, b in zip(frame_timestamps, frame_timestamps[1:], strict=False))

    ffconcat_lines = (work_dir / "frames.ffconcat").read_text(encoding="utf-8").splitlines()
    assert ffconcat_lines[0] == "ffconcat version 1.0"
    file_entries = [
        ln.removeprefix("file '").removesuffix("'")
        for ln in ffconcat_lines
        if ln.startswith("file '")
    ]
    durations = [float(ln.split()[1]) for ln in ffconcat_lines if ln.startswith("duration ")]
    # Last frame is repeated once at tail per ffconcat demuxer spec
    assert file_entries[:-1] == [fp.name for fp in frame_paths]
    assert file_entries[-1] == frame_paths[-1].name
    assert len(durations) == len(frame_paths)
    assert all(d >= 0.03 for d in durations)

    cumulative = [0.0]
    for dur in durations:
        cumulative.append(cumulative[-1] + dur)
    assert all(b >= a for a, b in zip(cumulative, cumulative[1:], strict=False))


def test_seed_protected_manifest_entries_seeds_and_preserves_existing(tmp_path: Path) -> None:
    """seed_protected_manifest_entries must seed protected entries and never overwrite them."""
    paths = PipelinePaths.from_repo_root(REPO_ROOT, local_dir=tmp_path / "local")
    non_auto = schema.load_non_automatable(paths.non_automatable_path)

    expected_assets: dict[str, str] = {}
    for entry in non_auto.entries:
        if entry.category in ("tier3-host", "reference-static") and entry.protected:
            for asset_rel in entry.assets:
                expected_assets[asset_rel] = entry.category

    assert any(cat == "tier3-host" for cat in expected_assets.values())
    assert any(cat == "reference-static" for cat in expected_assets.values())

    manifest = schema.ManifestFile(generated_at="2026-01-01T00:00:00+00:00", entries={})
    runner.seed_protected_manifest_entries(paths, manifest)

    for asset_rel, expected_cat in expected_assets.items():
        assert asset_rel in manifest.entries
        seeded = manifest.entries[asset_rel]
        assert seeded.protected is True
        assert seeded.tier == expected_cat
        assert len(seeded.sha256) == 64
        assert seeded.bytes > 0

    tier3_sample = next(k for k, v in expected_assets.items() if v == "tier3-host")
    ref_sample = next(k for k, v in expected_assets.items() if v == "reference-static")
    sentinel_ts = "1999-12-31T23:59:59+00:00"
    sentinel_sha = "0" * 64
    for key in (tier3_sample, ref_sample):
        manifest.entries[key] = manifest.entries[key].model_copy(
            update={"timestamp": sentinel_ts, "sha256": sentinel_sha, "protected": True}
        )

    runner.seed_protected_manifest_entries(paths, manifest)
    assert manifest.entries[tier3_sample].timestamp == sentinel_ts
    assert manifest.entries[tier3_sample].sha256 == sentinel_sha
    assert manifest.entries[ref_sample].timestamp == sentinel_ts
    assert manifest.entries[ref_sample].sha256 == sentinel_sha


def test_cli_cdp_flags_and_retry_failed_without_last_failed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI accepts CDP flags and selects 0 scenes when last_failed.json is absent."""
    parser = cli._build_parser()
    parsed_url = parser.parse_args(["run", "--cdp-url", "http://127.0.0.1:9222", "--plan"])
    assert parsed_url.cdp_url == "http://127.0.0.1:9222"

    parsed_port = parser.parse_args(["run", "--remote-debugging-port", "9333", "--plan"])
    assert parsed_port.remote_debugging_port == 9333

    # Verify non-plan `run` forwards both flags into runner.run_scenes
    captured_kwargs: dict[str, Any] = {}

    def _fake_run_scenes(_paths: PipelinePaths, _scenes: Any, **kwargs: Any) -> dict[str, Any]:
        captured_kwargs.update(kwargs)
        return {
            "ok": True,
            "run_id": "run_cli_stub",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "check_only": False,
            "counts": {
                "selected": 0,
                "executed": 0,
                "passed": 0,
                "skipped_unchanged": 0,
                "skipped_host": 0,
                "failed": 0,
            },
            "scenes": [],
        }

    monkeypatch.setattr(runner, "run_scenes", _fake_run_scenes)
    local_dir = tmp_path / "cli_local"
    rc_run = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--local-dir",
            str(local_dir),
            "run",
            "--tier",
            "tier3-host",
            "--cdp-url",
            "http://127.0.0.1:9222",
            "--remote-debugging-port",
            "9333",
            "--json",
        ]
    )
    assert rc_run == 0
    _ = json.loads(capsys.readouterr().out)
    assert captured_kwargs["cdp_url"] == "http://127.0.0.1:9222"
    assert captured_kwargs["remote_debugging_port"] == 9333

    # Verify --retry-failed --plan --json selects 0 scenes when last_failed.json is absent
    absent_local = tmp_path / "absent_failed_local"
    assert not (absent_local / "last_failed.json").exists()
    rc_retry = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--local-dir",
            str(absent_local),
            "run",
            "--retry-failed",
            "--plan",
            "--json",
        ]
    )
    assert rc_retry == 0
    plan_payload = json.loads(capsys.readouterr().out)
    assert plan_payload["ok"] is True
    assert plan_payload["mode"] == "plan"
    assert plan_payload["selected_scenes"] == []


@pytest.mark.node
def test_doc_demo_video_renders_preload_none_pre_hydration(tmp_path: Path) -> None:
    """DocDemoVideo must render preload='none' pre-hydration before onMounted runs."""
    esbuild_bin = REPO_ROOT / "jlc-extension" / "node_modules" / ".bin" / "esbuild"
    node_bin = shutil.which("node")
    if not esbuild_bin.is_file() or not node_bin:
        pytest.skip("esbuild or node unavailable")

    work = tmp_path / "ssr_video"
    work.mkdir(parents=True, exist_ok=True)
    mts_src = (
        REPO_ROOT
        / "docs"
        / "guide"
        / ".vitepress"
        / "theme"
        / "components"
        / "doc_demo_video.mts"
    )
    js_out = work / "doc_demo_video.mjs"
    subprocess.run(
        [str(esbuild_bin), str(mts_src), "--format=esm", f"--outfile={js_out}"],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    js_out.write_text(
        js_out.read_text(encoding="utf-8").replace('from "vue"', 'from "./vue_ssr_shim.mjs"'),
        encoding="utf-8",
    )

    (work / "vue_ssr_shim.mjs").write_text(
        """export const mountedHooks = [];
export function ref(initial) { return { value: initial }; }
export function onMounted(cb) { mountedHooks.push(cb); }
export function onBeforeUnmount(_cb) {}
export function defineComponent(opts) { return opts; }
export function h(tag, propsOrChildren, maybeChildren) {
  let props = {};
  let children = [];
  if (Array.isArray(propsOrChildren) || typeof propsOrChildren === 'string') {
    children = Array.isArray(propsOrChildren) ? propsOrChildren : [propsOrChildren];
  } else if (propsOrChildren && typeof propsOrChildren === 'object') {
    props = propsOrChildren;
    if (Array.isArray(maybeChildren)) children = maybeChildren;
    else if (maybeChildren !== undefined && maybeChildren !== null) children = [maybeChildren];
  }
  return { tag, props, children };
}
""",
        encoding="utf-8",
    )

    probe_script = work / "check_ssr.mjs"
    probe_script.write_text(
        """import DocDemoVideo from './doc_demo_video.mjs';
import { mountedHooks } from './vue_ssr_shim.mjs';

function findNode(vnode, tag) {
  if (!vnode || typeof vnode !== 'object') return null;
  if (vnode.tag === tag) return vnode;
  for (const child of (vnode.children || [])) {
    const found = findNode(child, tag);
    if (found) return found;
  }
  return null;
}

const render = DocDemoVideo.setup({
  src: './demo.webm',
  poster: './poster.png',
  caption: '演示视频',
  mp4Src: '',
  badge: '',
});

// 1. Pre-hydration (SSR / before onMounted): must emit preload="none"
const ssrTree = render();
const ssrVideo = findNode(ssrTree, 'video');
if (ssrTree.props['data-preload'] !== 'none') {
  const actual = ssrTree.props['data-preload'];
  throw new Error(`Expected figure data-preload='none' pre-hydration, got ${actual}`);
}
if (!ssrVideo || ssrVideo.props.preload !== 'none') {
  throw new Error(`Expected <video preload="none"> pre-hydration, got ${ssrVideo?.props?.preload}`);
}

// 2. Post-hydration under Save-Data: stays preload="none" and poster-gated
Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  value: { connection: { saveData: true, effectiveType: '4g' } },
});
for (const hook of mountedHooks) hook();
const saveDataTree = render();
if (saveDataTree.props['data-preload'] !== 'none' || saveDataTree.props['data-gated'] !== 'true') {
  throw new Error('Expected Save-Data client to remain gated with data-preload="none"');
}
if (findNode(saveDataTree, 'video') !== null) {
  throw new Error('Expected no <video> element under Save-Data poster gate');
}

console.log(JSON.stringify({ ok: true, ssrPreload: ssrVideo.props.preload }));
""",
        encoding="utf-8",
    )

    proc = subprocess.run(
        [node_bin, str(probe_script)],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    res = json.loads(proc.stdout)
    assert res["ok"] is True
    assert res["ssrPreload"] == "none"


def test_incremental_global_trigger_patterns_include_shared_css_and_js(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """incremental.GLOBAL_TRIGGER_PATTERNS must cover shared css/components.css and core js."""
    expected_patterns = (
        "jlc-extension/iframe/src/css/components.css",
        "jlc-extension/iframe/src/js/core_state.js",
        "jlc-extension/iframe/src/js/store.js",
        "jlc-extension/iframe/src/js/term_help.js",
        "jlc-extension/iframe/src/js/bridge_protocol.js",
        "jlc-extension/iframe/src/js/bridge_client.js",
        "jlc-extension/iframe/src/js/progressive_runner.js",
        "jlc-extension/iframe/src/js/performance_guard.js",
    )
    for pat in expected_patterns:
        assert pat in incremental.GLOBAL_TRIGGER_PATTERNS
        assert (REPO_ROOT / pat).is_file()

    paths = PipelinePaths.from_repo_root(REPO_ROOT, local_dir=tmp_path / "local")
    rep = inventory.build_inventory(paths)
    all_scene_ids = [s.id for sf in rep.scene_files for s in sf.scenes]
    assert len(all_scene_ids) > 1

    monkeypatch.setattr(incremental, "is_scene_unchanged", lambda *_a, **_kw: True)
    monkeypatch.setattr(incremental, "_git_changed_files", lambda *_a, **_kw: ["README.md"])
    assert incremental.resolve_changed_scenes(paths) == []

    for pat in expected_patterns:
        monkeypatch.setattr(incremental, "_git_changed_files", lambda *_a, _p=pat, **_kw: [_p])
        assert incremental.resolve_changed_scenes(paths) == all_scene_ids
