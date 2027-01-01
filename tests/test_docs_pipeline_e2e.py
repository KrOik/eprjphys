"""End-to-end acceptance tests for the EprjPhys docs automation pipeline (Phase 2d)."""

from __future__ import annotations

import contextlib
import hashlib
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from check_layout import check_layout_paths  # noqa: E402
from docs_pipeline import (  # noqa: E402
    PipelinePaths,
    cli,
    doctor,
    inventory,
    privacy,
    quality,
    runner,
    schema,
    verifier,
)

_EXPECTED_VIDEOS_AND_POSTERS: tuple[tuple[str, str, str], ...] = (
    (
        "physics_quickstart_flow",
        "docs/guide/assets/physics/physics-quickstart-flow.webm",
        "docs/guide/assets/physics/physics-flow-poster.png",
    ),
    (
        "gnd_sweep_and_via_trial",
        "docs/guide/assets/gnd-return/gnd-sweep-and-via-trial.webm",
        "docs/guide/assets/gnd-return/gnd-sweep-and-via-trial-poster.png",
    ),
    (
        "filter_design_and_e24",
        "docs/guide/assets/filter-esd/filter-design-and-e24.webm",
        "docs/guide/assets/filter-esd/filter-design-and-e24-poster.png",
    ),
)

_VUE_SHIM_JS = r"""
let currentInstance = null;

function toAttrName(key) {
  if (key === 'className') return 'class';
  return key;
}

function renderNode(vnode) {
  if (vnode === null || vnode === undefined || vnode === false || vnode === true) {
    return document.createTextNode('');
  }
  if (typeof vnode === 'string' || typeof vnode === 'number') {
    return document.createTextNode(String(vnode));
  }
  if (Array.isArray(vnode)) {
    const frag = document.createDocumentFragment();
    for (const item of vnode) frag.appendChild(renderNode(item));
    return frag;
  }
  const el = document.createElement(vnode.tag);
  const props = vnode.props || {};
  for (const [key, val] of Object.entries(props)) {
    if (val === undefined || val === null || val === false) continue;
    if (key === 'ref' && typeof val === 'object') {
      val._val = el;
      continue;
    }
    if (key.startsWith('on') && typeof val === 'function') {
      const evt = key.slice(2).toLowerCase();
      el.addEventListener(evt, val);
      continue;
    }
    if (val === true) {
      el.setAttribute(toAttrName(key), '');
      if (key in el) el[key] = true;
      continue;
    }
    el.setAttribute(toAttrName(key), String(val));
  }
  const children = vnode.children || [];
  for (const child of children) {
    el.appendChild(renderNode(child));
  }
  return el;
}

export function ref(initialValue) {
  const owner = currentInstance;
  return {
    _val: initialValue,
    get value() {
      return this._val;
    },
    set value(next) {
      if (Object.is(this._val, next)) return;
      this._val = next;
      if (owner && !owner._mounting) {
        owner._scheduleUpdate();
      }
    },
  };
}

export function onMounted(cb) {
  if (currentInstance) currentInstance._mounted.push(cb);
}

export function onBeforeUnmount(cb) {
  if (currentInstance) currentInstance._unmount.push(cb);
}

export function defineComponent(options) {
  return options;
}

export function h(tag, propsOrChildren, maybeChildren) {
  let props = {};
  let children = [];
  if (Array.isArray(propsOrChildren) || typeof propsOrChildren === 'string') {
    children = Array.isArray(propsOrChildren) ? propsOrChildren : [propsOrChildren];
  } else if (propsOrChildren && typeof propsOrChildren === 'object') {
    props = propsOrChildren;
    if (Array.isArray(maybeChildren)) {
      children = maybeChildren;
    } else if (maybeChildren !== undefined && maybeChildren !== null) {
      children = [maybeChildren];
    }
  }
  return { tag, props, children };
}

export function mountComponent(comp, rawProps, container) {
  const inst = {
    _mounted: [],
    _unmount: [],
    _mounting: true,
    _queued: false,
    _renderFn: null,
    _scheduleUpdate() {
      if (this._queued) return;
      this._queued = true;
      Promise.resolve().then(() => {
        this._queued = false;
        this._rerender();
      });
    },
    _rerender() {
      const prev = currentInstance;
      currentInstance = this;
      const vnode = this._renderFn();
      currentInstance = prev;
      container.replaceChildren(renderNode(vnode));
    },
  };

  const resolvedProps = {};
  for (const [k, spec] of Object.entries(comp.props || {})) {
    if (k in rawProps) {
      resolvedProps[k] = rawProps[k];
    } else if (spec && typeof spec === 'object' && 'default' in spec) {
      resolvedProps[k] = typeof spec.default === 'function' ? spec.default() : spec.default;
    }
  }

  currentInstance = inst;
  inst._renderFn = comp.setup(resolvedProps);
  inst._rerender();
  currentInstance = null;
  inst._mounting = false;

  for (const cb of inst._mounted) cb();
  return () => {
    for (const cb of inst._unmount) cb();
  };
}
"""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _snapshot_tree_hashes(root: Path) -> dict[str, tuple[int, str]]:
    """Capture {rel_path: (mtime_ns, sha256)} for all files under *root*."""
    snap: dict[str, tuple[int, str]] = {}
    if not root.is_dir():
        return snap
    for p in sorted(root.rglob("*")):
        if not p.is_file() or "node_modules" in p.parts:
            continue
        rel = p.relative_to(root).as_posix()
        snap[rel] = (p.stat().st_mtime_ns, _sha256_file(p))
    return snap


def _launch_headless_chromium(pw: Any) -> Any:
    chrome_exe = doctor._find_chrome_executable()
    launch_kwargs: dict[str, Any] = {
        "headless": True,
        "args": ["--no-sandbox", "--disable-gpu"],
    }
    if chrome_exe:
        launch_kwargs["executable_path"] = chrome_exe
    elif getattr(pw.chromium, "executable_path", None) and (
        Path(pw.chromium.executable_path).is_file()
    ):
        launch_kwargs["executable_path"] = str(pw.chromium.executable_path)
    return pw.chromium.launch(**launch_kwargs)


class _StaticDirectoryServer:
    """Ephemeral localhost static HTTP server for testing VitePress ESM components."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = root_dir.resolve()
        root = self.root_dir

        class _Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, directory=str(root), **kwargs)

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def guess_type(self, path: str) -> str:
                if path.endswith((".js", ".mjs")):
                    return "application/javascript; charset=utf-8"
                if path.endswith(".css"):
                    return "text/css; charset=utf-8"
                if path.endswith(".webm"):
                    return "video/webm"
                return super().guess_type(path)

        class _Threaded(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._server = _Threaded(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self.origin = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self._thread.start()

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._server.shutdown()
            self._server.server_close()


def _prepare_doc_demo_video_harness(tmp_path: Path) -> Path:
    """Bundle real doc_demo_video.mts + style.css + real video/poster into *tmp_path*."""
    esbuild_bin = REPO_ROOT / "jlc-extension" / "node_modules" / ".bin" / "esbuild"
    if not esbuild_bin.is_file():
        pytest.skip("jlc-extension/node_modules/.bin/esbuild unavailable")

    site_dir = tmp_path / "video_harness"
    site_dir.mkdir(parents=True, exist_ok=True)
    (site_dir / "vue_shim.js").write_text(_VUE_SHIM_JS, encoding="utf-8")

    mts_src = (
        REPO_ROOT
        / "docs"
        / "guide"
        / ".vitepress"
        / "theme"
        / "components"
        / "doc_demo_video.mts"
    )
    js_src = site_dir / "doc_demo_video.js"
    subprocess.run(
        [
            str(esbuild_bin),
            str(mts_src),
            "--format=esm",
            f"--outfile={js_src}",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )
    # Rewrite bare 'vue' import to the local browser-loadable shim module
    bundled = js_src.read_text(encoding="utf-8").replace('from "vue"', 'from "./vue_shim.js"')
    js_src.write_text(bundled, encoding="utf-8")

    style_src = REPO_ROOT / "docs" / "guide" / ".vitepress" / "theme" / "style.css"
    (site_dir / "style.css").write_text(style_src.read_text(encoding="utf-8"), encoding="utf-8")

    # Copy one real generated WebM + poster so browser renders real media dimensions
    shutil.copy2(
        REPO_ROOT / "docs" / "guide" / "assets" / "physics" / "physics-quickstart-flow.webm",
        site_dir / "demo.webm",
    )
    shutil.copy2(
        REPO_ROOT / "docs" / "guide" / "assets" / "physics" / "physics-flow-poster.png",
        site_dir / "poster.png",
    )

    (site_dir / "index.html").write_text(
        """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>DocDemoVideo E2E Harness</title>
  <style>
    :root {
      --vp-c-divider: #334155;
      --vp-c-bg: #0f172a;
      --vp-c-bg-soft: #1e293b;
      --vp-c-text-1: #f8fafc;
      --vp-c-text-2: #cbd5e1;
      --vp-c-brand-1: #2563eb;
      --vp-c-brand-2: #3b82f6;
    }
    html, body {
      margin: 0;
      padding: 0;
      background: var(--vp-c-bg);
      color: var(--vp-c-text-1);
      font-family: system-ui, sans-serif;
    }
    .vp-doc {
      max-width: 720px;
      margin: 0 auto;
      padding: 12px;
      box-sizing: border-box;
    }
  </style>
  <link rel="stylesheet" href="./style.css" />
</head>
<body>
  <main class="vp-doc">
    <div id="mount"></div>
  </main>
  <script type="module">
    import DocDemoVideo from './doc_demo_video.js';
    import { mountComponent } from './vue_shim.js';

    window.__mountReady = false;
    mountComponent(
      DocDemoVideo,
      {
        src: './demo.webm',
        poster: './poster.png',
        caption: '物理场热图与铜层切换多步骤实算演示',
        mp4Src: './demo.mp4',
        badge: 'Tier 2 实算录屏',
      },
      document.getElementById('mount')
    );
    window.__mountReady = true;
  </script>
</body>
</html>
""",
        encoding="utf-8",
    )
    return site_dir


# ---------------------------------------------------------------------------
# 1. CLI Commands: doctor, init, run --plan, run --doc, run --check
# ---------------------------------------------------------------------------


def test_cli_doctor_init_plan_and_check_without_mutating_repo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    local_dir = tmp_path / "e2e_local"
    guide_before = _snapshot_tree_hashes(REPO_ROOT / "docs" / "guide" / "physics")
    manifest_path = REPO_ROOT / "docs" / "pipeline" / "manifest.json"
    manifest_before = (manifest_path.stat().st_mtime_ns, _sha256_file(manifest_path))

    # 1. doctor --json
    rc_doc = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--local-dir",
            str(local_dir),
            "doctor",
            "--no-probe-browser",
            "--json",
        ]
    )
    doc_payload = json.loads(capsys.readouterr().out)
    assert rc_doc == 0
    assert doc_payload["ok"] is True
    assert doc_payload["local_dir"] == str(local_dir.resolve())
    checks = {item["name"]: item["status"] for item in doc_payload["checks"]}
    for required_check in (
        "python",
        "python_packages",
        "playwright_chrome",
        "ffmpeg",
        "iframe_build",
    ):
        assert checks[required_check] == "ok"

    # 2. init --json
    rc_init = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--local-dir",
            str(local_dir),
            "init",
            "--json",
        ]
    )
    init_payload = json.loads(capsys.readouterr().out)
    assert rc_init == 0
    assert init_payload["ok"] is True
    assert Path(init_payload["iframe_html"]).is_file()
    for subdir in ("staging", "diagnostics", "reports", "cache", "raw"):
        assert (local_dir / subdir).is_dir()

    # 3. run --plan --module physics --json
    rc_plan_mod = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--local-dir",
            str(local_dir),
            "run",
            "--plan",
            "--module",
            "physics",
            "--json",
        ]
    )
    mod_plan = json.loads(capsys.readouterr().out)
    assert rc_plan_mod == 0
    assert mod_plan["mode"] == "plan"
    assert len(mod_plan["selected_scenes"]) >= 10
    assert {s["module"] for s in mod_plan["selected_scenes"]} == {"physics"}
    selected_ids = {s["id"] for s in mod_plan["selected_scenes"]}
    assert {
        "physics_rail_condition_bar",
        "physics_heatmap_layers",
        "physics_quickstart_flow",
    } <= selected_ids

    # 4. run --plan --doc 13.3 --json
    rc_plan_doc = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--local-dir",
            str(local_dir),
            "run",
            "--plan",
            "--doc",
            "13.3",
            "--json",
        ]
    )
    doc_plan = json.loads(capsys.readouterr().out)
    assert rc_plan_doc == 0
    assert {s["id"] for s in doc_plan["selected_scenes"]} == {
        "physics_heatmap_layers",
        "physics_quickstart_flow",
    }

    # 5. run --doc 24.1 --check --json (fast topology Tier 2 check-only run)
    rc_run_check = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--local-dir",
            str(local_dir),
            "run",
            "--doc",
            "24.1",
            "--check",
            "--json",
        ]
    )
    run_payload = json.loads(capsys.readouterr().out)
    assert rc_run_check == 0
    assert run_payload["ok"] is True
    assert run_payload["check_only"] is True
    assert run_payload["counts"]["passed"] == 1
    assert run_payload["counts"]["failed"] == 0
    assert run_payload["scenes"][0]["scene_id"] == "topology_overview_and_canvas"
    assert run_payload["scenes"][0]["status"] == "passed_check"
    assert (local_dir / "reports" / "run_summary.json").is_file()
    assert (local_dir / "reports" / "preview.html").is_file()

    # Tracked guide and manifest.json remained byte-identical and untouched
    assert _snapshot_tree_hashes(REPO_ROOT / "docs" / "guide" / "physics") == guide_before
    assert (manifest_path.stat().st_mtime_ns, _sha256_file(manifest_path)) == manifest_before


# ---------------------------------------------------------------------------
# 2. Real Multi-Module Tier 2 + Video Session Reuse (check_only=True)
# ---------------------------------------------------------------------------


@pytest.mark.browser
@pytest.mark.integration
def test_runner_check_only_reuses_browser_and_bridge_across_four_real_modules_and_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local_dir = tmp_path / "runner_local"
    paths = PipelinePaths.from_repo_root(REPO_ROOT, local_dir=local_dir)
    rep = inventory.build_inventory(paths)

    scene_to_module = {s.id: sf.module for sf in rep.scene_files for s in sf.scenes}
    by_id = {s.id: s for s in rep.all_scenes}

    # Include representative Tier 2 scenes from ALL 4 real modules:
    # - physics (uses tutorial_daplink -> daplink_sanitized.epro2)
    # - gnd-return
    # - filter-esd (static + real multi-step video recording scene)
    # - topology
    selected_scenes = [
        by_id["physics_rail_condition_bar"],
        by_id["gnd_controls_and_sweep"],
        by_id["filter_calculator_presets"],
        by_id["filter_design_and_e24"],
        by_id["topology_overview_and_canvas"],
    ]

    # Spy on browser launch and bridge creation to prove single-session reuse
    from playwright.sync_api import sync_playwright as real_sync_playwright

    import eprjphys.server.http_bridge as http_bridge_mod

    bridge_calls = 0
    orig_create_bridge = http_bridge_mod.create_bridge_server

    def _counting_create_bridge(*args: Any, **kwargs: Any) -> Any:
        nonlocal bridge_calls
        bridge_calls += 1
        assert kwargs.get("port") == 0
        return orig_create_bridge(*args, **kwargs)

    monkeypatch.setattr(http_bridge_mod, "create_bridge_server", _counting_create_bridge)

    browser_launch_calls = 0

    @contextlib.contextmanager
    def _counting_sync_playwright() -> Any:
        with real_sync_playwright() as pw:
            orig_launch = pw.chromium.launch

            def _counting_launch(*args: Any, **kwargs: Any) -> Any:
                nonlocal browser_launch_calls
                browser_launch_calls += 1
                return orig_launch(*args, **kwargs)

            pw.chromium.launch = _counting_launch  # type: ignore[method-assign]
            yield pw

    import playwright.sync_api as pw_sync_api

    monkeypatch.setattr(pw_sync_api, "sync_playwright", _counting_sync_playwright)

    staging_mod = runner.staging
    save_manifest_calls = 0
    commit_calls = 0

    def _forbid_save_manifest(*_args: Any, **_kwargs: Any) -> None:
        nonlocal save_manifest_calls
        save_manifest_calls += 1

    def _forbid_commit(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        nonlocal commit_calls
        commit_calls += 1
        return []

    monkeypatch.setattr(runner, "save_manifest_file", _forbid_save_manifest)
    monkeypatch.setattr(staging_mod.StagingTransaction, "commit_scene_assets", _forbid_commit)

    daplink_path = (
        REPO_ROOT
        / "tests"
        / "fixtures"
        / "public"
        / "tutorial_demo"
        / "daplink_sanitized.epro2"
    )
    daplink_before = (daplink_path.stat().st_mtime_ns, _sha256_file(daplink_path))

    selected_assets_before = {
        asset_rel: (
            (REPO_ROOT / asset_rel).stat().st_mtime_ns,
            _sha256_file(REPO_ROOT / asset_rel),
        )
        for scene in selected_scenes
        for asset_rel in scene.declared_assets()
        if (REPO_ROOT / asset_rel).is_file()
    }

    summary = runner.run_scenes(
        paths,
        selected_scenes,
        scene_to_module=scene_to_module,
        check_only=True,
        write_reports=True,
    )

    assert summary["ok"] is True, summary
    assert summary["check_only"] is True
    assert summary["counts"]["selected"] == 5
    assert summary["counts"]["executed"] == 5
    assert summary["counts"]["passed"] == 5
    assert summary["counts"]["failed"] == 0
    assert bridge_calls == 1, f"Expected 1 reused bridge server, got {bridge_calls}"
    assert browser_launch_calls == 1, f"Expected 1 reused Chromium, got {browser_launch_calls}"
    assert save_manifest_calls == 0
    assert commit_calls == 0

    # All 4 modules executed and passed quality + DOM + privacy gates
    executed_modules = {item["module"] for item in summary["scenes"]}
    assert executed_modules == {"physics", "gnd-return", "filter-esd", "topology"}

    for item in summary["scenes"]:
        assert item["status"] == "passed_check", item
        assert all(
            cr["status"] == "checked_only" for cr in item.get("commit_results", [])
        ), item
        assert item["quality_reports"], f"Missing quality reports for {item['scene_id']}"
        assert all(qr["ok"] for qr in item["quality_reports"]), item["quality_reports"]
        assert any(qr["kind"] == "dom" for qr in item["quality_reports"])

        # Staged artifacts exist under tmp_path local_dir and are clean of privacy leaks
        for art in item["artifacts"]:
            staged_p = Path(art["staged_path"])
            assert staged_p.is_file()
            assert staged_p.is_relative_to(local_dir.resolve())
            assert 0 < staged_p.stat().st_size < 2 * 1024 * 1024
            if art["kind"] in ("image", "poster"):
                assert privacy.scan_png(staged_p) == []

        if item["scene_id"] == "physics_rail_condition_bar":
            assert (daplink_path.stat().st_mtime_ns, _sha256_file(daplink_path)) == daplink_before

        if item["scene_id"] == "filter_design_and_e24":
            kinds = {a["kind"] for a in item["artifacts"]}
            assert kinds == {"poster", "video"}
            vid_qr = next(qr for qr in item["quality_reports"] if qr["kind"] == "video")
            assert 5.0 <= vid_qr["metrics"]["duration_s"] <= 20.0
            assert 12.0 <= vid_qr["metrics"]["fps"] <= 24.0
            assert vid_qr["metrics"]["motion_ratio"] >= 0.25

    # Tracked outputs for executed scenes were NOT mutated
    for asset_rel, snap_before in selected_assets_before.items():
        asset_file = REPO_ROOT / asset_rel
        assert (asset_file.stat().st_mtime_ns, _sha256_file(asset_file)) == snap_before


# ---------------------------------------------------------------------------
# 3. Generated Multi-Step Videos + <DocDemoVideo> Component Verification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("scene_id", "video_rel", "poster_rel"),
    _EXPECTED_VIDEOS_AND_POSTERS,
)
def test_generated_multistep_videos_and_posters_meet_quality_gates(
    scene_id: str, video_rel: str, poster_rel: str
) -> None:
    video_path = REPO_ROOT / video_rel
    poster_path = REPO_ROOT / poster_rel
    assert video_path.is_file(), f"Missing generated video for {scene_id}: {video_rel}"
    assert poster_path.is_file(), f"Missing generated poster for {scene_id}: {poster_rel}"

    vid_rep = quality.check_video_quality(
        video_path,
        min_duration_s=5.0,
        max_duration_s=20.0,
        min_fps=12.0,
        max_fps=24.0,
        max_bytes=1_572_864,
    )
    assert vid_rep.ok is True, f"{video_rel} failed quality: {vid_rep.errors}"
    assert 5.0 <= vid_rep.metrics["duration_s"] <= 20.0
    assert 12.0 <= vid_rep.metrics["fps"] <= 24.0
    assert vid_rep.metrics["decoded_frames"] >= int(
        vid_rep.metrics["fps"] * vid_rep.metrics["duration_s"] * 0.9
    )
    assert vid_rep.metrics["non_blank_sampled_frames"] > 0
    assert vid_rep.metrics["motion_ratio"] >= 0.25
    assert vid_rep.metrics["size_bytes"] < 2 * 1024 * 1024

    poster_rep = quality.check_image_quality(poster_path, max_bytes=716_800, min_sharpness=15.0)
    assert poster_rep.ok is True, f"{poster_rel} failed quality: {poster_rep.errors}"
    assert poster_rep.metrics["size_bytes"] < 716_800
    assert privacy.scan_png(poster_path) == []


@pytest.mark.browser
def test_doc_demo_video_component_gates_reduced_motion_and_mobile_layout(
    tmp_path: Path,
) -> None:
    from playwright.sync_api import sync_playwright

    site_dir = _prepare_doc_demo_video_harness(tmp_path)
    srv = _StaticDirectoryServer(site_dir)
    try:
        with sync_playwright() as pw:
            browser = _launch_headless_chromium(pw)
            try:
                # Case A: Normal network + normal motion -> direct <video preload="metadata">
                ctx_norm = browser.new_context(viewport={"width": 1280, "height": 800})
                page_norm = ctx_norm.new_page()
                page_norm.add_init_script(
                    "Object.defineProperty(navigator, 'connection', {"
                    "  configurable: true,"
                    "  value: { saveData: false, effectiveType: '4g' }"
                    "});"
                )
                page_norm.goto(f"{srv.origin}/index.html", wait_until="load")
                page_norm.wait_for_function("() => window.__mountReady === true", timeout=8000)

                fig_norm = page_norm.locator("figure.eprj-demo-video")
                assert fig_norm.get_attribute("data-gated") == "false"
                assert fig_norm.get_attribute("data-preload") == "metadata"
                video_el = page_norm.locator("video.eprj-demo-video-el")
                assert video_el.count() == 1
                assert video_el.get_attribute("preload") == "metadata"
                assert video_el.get_attribute("poster") == "./poster.png"
                assert page_norm.locator("video.eprj-demo-video-el source").count() == 2
                ctx_norm.close()

                # Case B: Save-Data / slow network -> poster gate (preload="none") + click-to-load
                ctx_save = browser.new_context(viewport={"width": 1280, "height": 800})
                page_save = ctx_save.new_page()
                page_save.add_init_script(
                    "Object.defineProperty(navigator, 'connection', {"
                    "  configurable: true,"
                    "  value: { saveData: true, effectiveType: '3g' }"
                    "});"
                )
                page_save.goto(f"{srv.origin}/index.html", wait_until="load")
                page_save.wait_for_function("() => window.__mountReady === true", timeout=8000)
                page_save.wait_for_selector(
                    'figure.eprj-demo-video[data-gated="true"]', timeout=5000
                )

                fig_save = page_save.locator("figure.eprj-demo-video")
                assert fig_save.get_attribute("data-gated") == "true"
                assert fig_save.get_attribute("data-preload") == "none"
                assert page_save.locator(".eprj-demo-video-poster-gate").count() == 1
                assert page_save.locator("video.eprj-demo-video-el").count() == 0
                assert "省流" in page_save.locator(".eprj-demo-video-gate-badge").inner_text()

                gate_btn = page_save.locator(".eprj-demo-video-btn-primary")
                assert "点击加载" in gate_btn.inner_text()
                gate_btn.click()
                page_save.wait_for_selector("video.eprj-demo-video-el", timeout=5000)
                assert fig_save.get_attribute("data-gated") == "false"
                assert (
                    page_save.locator("video.eprj-demo-video-el").get_attribute("preload")
                    == "none"
                )
                ctx_save.close()

                # Case C: prefers-reduced-motion: reduce -> poster fallback
                ctx_rm = browser.new_context(viewport={"width": 1280, "height": 800})
                page_rm = ctx_rm.new_page()
                page_rm.emulate_media(reduced_motion="reduce")
                page_rm.goto(f"{srv.origin}/index.html", wait_until="load")
                page_rm.wait_for_function("() => window.__mountReady === true", timeout=8000)
                page_rm.wait_for_selector(
                    'figure.eprj-demo-video[data-gated="true"]', timeout=5000
                )

                fig_rm = page_rm.locator("figure.eprj-demo-video")
                assert fig_rm.get_attribute("data-gated") == "true"
                assert fig_rm.get_attribute("data-preload") == "none"
                assert "减弱动态" in page_rm.locator(".eprj-demo-video-gate-badge").inner_text()
                assert page_rm.locator("video.eprj-demo-video-el").count() == 0
                ctx_rm.close()

                # Case D: Mobile 390x844 layout (gated + ungated) -> no overflow & >= 44x44 controls
                ctx_mob = browser.new_context(viewport={"width": 390, "height": 844})
                page_mob = ctx_mob.new_page()
                page_mob.add_init_script(
                    "Object.defineProperty(navigator, 'connection', {"
                    "  configurable: true,"
                    "  value: { saveData: false, effectiveType: '3g' }"
                    "});"
                )
                page_mob.goto(f"{srv.origin}/index.html", wait_until="load")
                page_mob.wait_for_function("() => window.__mountReady === true", timeout=8000)
                page_mob.wait_for_selector(
                    'figure.eprj-demo-video[data-gated="true"]', timeout=5000
                )

                for phase in ("gated", "ungated"):
                    dims = page_mob.evaluate(
                        """() => ({
                            scrollWidth: document.documentElement.scrollWidth,
                            innerWidth: window.innerWidth,
                            figRight: document
                                .querySelector('figure.eprj-demo-video')
                                .getBoundingClientRect().right,
                            btnBoxes: Array.from(
                                document.querySelectorAll('.eprj-demo-video-btn')
                            ).map((el) => {
                                const r = el.getBoundingClientRect();
                                return {
                                    text: (el.innerText || '').trim(),
                                    width: r.width,
                                    height: r.height,
                                };
                            }),
                        })"""
                    )
                    assert dims["scrollWidth"] <= dims["innerWidth"] + 2, (phase, dims)
                    assert dims["figRight"] <= 390.5, (phase, dims)
                    assert len(dims["btnBoxes"]) >= 2, (phase, dims)
                    for box in dims["btnBoxes"]:
                        assert box["width"] >= 44.0, (phase, box)
                        assert box["height"] >= 44.0, (phase, box)

                    if phase == "gated":
                        page_mob.locator(".eprj-demo-video-btn-primary").click()
                        page_mob.wait_for_selector("video.eprj-demo-video-el", timeout=5000)
                ctx_mob.close()
            finally:
                browser.close()
    finally:
        srv.close()


# ---------------------------------------------------------------------------
# 4. Manifest Provenance & Anti-Misrepresentation
# ---------------------------------------------------------------------------


def test_real_manifest_provenance_and_file_integrity() -> None:
    manifest_path = REPO_ROOT / "docs" / "pipeline" / "manifest.json"
    manifest = schema.load_manifest_file(manifest_path)

    assert len(manifest.entries) >= 134
    valid_tiers = {"tier1-fixture", "tier2-backend", "tier3-host", "reference-static"}

    for asset_rel, entry in manifest.entries.items():
        asset_file = REPO_ROOT / asset_rel
        assert asset_file.is_file(), f"Manifest entry missing on disk: {asset_rel}"
        assert entry.tier in valid_tiers
        assert entry.data_source.strip()
        assert len(entry.sha256) == 64
        assert entry.sha256 == _sha256_file(asset_file), f"SHA mismatch for {asset_rel}"
        assert entry.width > 0 and entry.height > 0, f"Invalid dims for {asset_rel}"
        assert 0 < entry.bytes < 2 * 1024 * 1024
        assert entry.bytes == asset_file.stat().st_size
        datetime.fromisoformat(entry.timestamp.replace("Z", "+00:00"))

        if entry.kind == "video":
            assert entry.duration_s is not None and 5.0 <= entry.duration_s <= 20.0
            assert entry.fps is not None and 12.0 <= entry.fps <= 24.0

    for scene_id, video_rel, poster_rel in _EXPECTED_VIDEOS_AND_POSTERS:
        assert manifest.entries[video_rel].kind == "video"
        assert manifest.entries[video_rel].scene_id == scene_id
        assert manifest.entries[poster_rel].kind == "poster"
        assert manifest.entries[poster_rel].scene_id == scene_id


@pytest.mark.parametrize(
    ("bad_mode", "bad_text"),
    [
        (
            "manifest_data_source",
            "real_solver:tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2",
        ),
        ("manifest_data_source", "真实求解:demo"),
        ("md_image_alt", "基于实算结果的热图界面"),
        ("video_caption", "真实 EDA 实时录制演示"),
    ],
)
def test_verifier_rejects_tier1_fixture_claiming_real_solve_or_eda(
    tmp_path: Path, bad_mode: str, bad_text: str
) -> None:
    repo = tmp_path / "iso_repo"
    guide = repo / "docs" / "guide"
    pipeline_dir = repo / "docs" / "pipeline"
    (guide / "demo").mkdir(parents=True)
    (guide / "assets" / "demo").mkdir(parents=True)
    (guide / ".vitepress").mkdir(parents=True)
    (pipeline_dir / "scenes").mkdir(parents=True)
    (repo / "scripts").mkdir(parents=True)
    (repo / "src" / "eprjphys").mkdir(parents=True)

    (repo / "pyproject.toml").write_text(
        '[project]\nname="eprjphys"\nversion="0.4.42"\n',
        encoding="utf-8",
    )
    (repo / "scripts" / "check_versions.py").write_text('print("ok")\n', encoding="utf-8")
    (guide / "README.md").write_text(
        "## 板块导航\n\n### 第一章 示例\n- [1.1 示例](/demo/page)\n",
        encoding="utf-8",
    )
    (guide / "WRITING_GUIDE.md").write_text("# Writing Guide\n", encoding="utf-8")
    (guide / "_template.md").write_text("# Template\n", encoding="utf-8")
    (guide / ".vitepress" / "config.mts").write_text(
        "const t = readTutorials()\n"
        "export default { srcExclude: ['WRITING_GUIDE.md', '_template.md'] }\n",
        encoding="utf-8",
    )
    (pipeline_dir / "dependency_map.json").write_text(
        json.dumps({"schema_version": 1, "global_trigger_groups": [], "modules": {}}, indent=2),
        encoding="utf-8",
    )
    (pipeline_dir / "non_automatable.json").write_text(
        json.dumps({"schema_version": 1, "entries": []}, indent=2),
        encoding="utf-8",
    )

    shutil.copy2(
        REPO_ROOT / "docs" / "guide" / "assets" / "physics" / "physics-flow-poster.png",
        guide / "assets" / "demo" / "shot.png",
    )
    (guide / "assets" / "demo" / "clip.webm").write_bytes(b"WEBM_DATA")

    scene_payload = {
        "schema_version": 1,
        "module": "demo",
        "scenes": [
            {
                "id": "demo_tier1_scene",
                "title": "Tier 1 夹具示例",
                "chapter": "1.1",
                "doc_pages": ["docs/guide/demo/page.md"],
                "tier": "tier1-fixture",
                "data_source": "fixture:tests/fixtures/public/tutorial_demo/tier1_fixtures.json",
                "steps": [
                    {"action": "open_panel"},
                    {
                        "action": "capture_screenshot",
                        "name": "overview",
                        "output": "docs/guide/assets/demo/shot.png",
                        "alt": "夹具示例界面截图",
                    },
                ],
                "video": {
                    "id": "demo_tier1_video",
                    "enabled": True,
                    "formats": ["webm"],
                    "poster_output": "docs/guide/assets/demo/shot.png",
                    "output_base": "docs/guide/assets/demo/clip",
                    "caption": "夹具示例流程演示",
                },
            }
        ],
    }
    (pipeline_dir / "scenes" / "demo.yaml").write_text(
        yaml.safe_dump(scene_payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    alt_text = bad_text if bad_mode == "md_image_alt" else "夹具示例界面截图"
    vid_caption = bad_text if bad_mode == "video_caption" else "夹具示例流程演示"
    (guide / "demo" / "page.md").write_text(
        "# 示例页\n\n"
        f"![{alt_text}](../assets/demo/shot.png)\n\n"
        '<DocDemoVideo src="../assets/demo/clip.webm" '
        f'poster="../assets/demo/shot.png" caption="{vid_caption}" />\n',
        encoding="utf-8",
    )

    manifest_ds = (
        bad_text
        if bad_mode == "manifest_data_source"
        else "fixture:tests/fixtures/public/tutorial_demo/tier1_fixtures.json"
    )
    # Write manifest directly so invalid tier1 provenance reaches verifier.verify_all
    manifest_raw = {
        "schema_version": 1,
        "generated_at": "2026-12-30T00:00:00Z",
        "entries": {
            "docs/guide/assets/demo/shot.png": {
                "asset_path": "docs/guide/assets/demo/shot.png",
                "scene_id": "demo_tier1_scene",
                "doc_pages": ["docs/guide/demo/page.md"],
                "tier": "tier1-fixture",
                "data_source": manifest_ds,
                "sha256": _sha256_file(guide / "assets" / "demo" / "shot.png"),
                "width": 1440,
                "height": 900,
                "bytes": (guide / "assets" / "demo" / "shot.png").stat().st_size,
                "timestamp": "2026-12-30T00:00:00Z",
                "kind": "image",
            }
        },
    }
    (pipeline_dir / "manifest.json").write_text(
        json.dumps(manifest_raw, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    paths = PipelinePaths.from_repo_root(repo, local_dir=tmp_path / "ver_local")
    res = verifier.verify_all(paths, strict_build=False)

    assert res["ok"] is False
    if bad_mode == "manifest_data_source":
        assert res["manifest_error"] is not None
        assert "tier1-fixture" in res["manifest_error"]
    else:
        assert res["links_and_media"]["ok"] is False
        assert res["links_and_media"]["provenance_errors"]
        assert any("Tier 1" in e["reason"] for e in res["links_and_media"]["provenance_errors"])


def test_e2e_test_file_passes_layout_guard() -> None:
    report = check_layout_paths(REPO_ROOT, ["tests/test_docs_pipeline_e2e.py"])
    assert report["ok"] is True, report
    assert report["violations"] == []
    assert os.environ.get("EPRJPHYS_DOCS_PIPELINE_LOCAL_DIR") is None
