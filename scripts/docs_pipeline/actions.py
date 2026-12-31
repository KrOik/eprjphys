"""Reusable high-level Playwright action registry for declarative tutorial scenes."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shutil
import struct
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import PipelinePaths
from .media_capture import (
    capture_step_screenshot,
    inject_capture_stability_css,
    wait_for_capture_ready,
)
from .schema import SceneSpec, StepSpec, WaitSpec
from .video_pipeline import emit_click_ripple, inject_cursor_overlay, move_cursor_smooth

_WORKSPACE_RAIL_SELECTORS: dict[str, str] = {
    "physics": "[data-testid='rail-ws-physics'], .eds-rail-item[data-ws='physics']",
    "review": "[data-testid='rail-ws-review'], .eds-rail-item[data-ws='review']",
    "signoff": "[data-testid='rail-ws-signoff'], .eds-rail-item[data-ws='signoff']",
    "versions": "[data-testid='rail-ws-versions'], .eds-rail-item[data-ws='versions']",
    "analytics": "[data-testid='rail-ws-analytics'], .eds-rail-item[data-ws='analytics']",
    "gnd": "[data-testid='rail-wb-gnd'], #btnRailGndReturn",
    "gnd-return": "[data-testid='rail-wb-gnd'], #btnRailGndReturn",
    "topology": "[data-testid='rail-wb-topology'], #btnRailTopology",
    "silkscreen": "[data-testid='rail-wb-silkscreen'], #btnRailSilkscreen",
    "filter": "[data-testid='rail-wb-filter'], #btnRailFilter",
    "filter-esd": "[data-testid='rail-wb-filter'], #btnRailFilter",
    "rules": "[data-testid='rail-wb-rules'], #btnRailRules",
    "about": "[data-testid='rail-wb-about'], #btnRailAbout",
}

_WORKSPACE_PANEL_SELECTORS: dict[str, str] = {
    "physics": "#wsPanelPhysics.active",
    "review": "#wsPanelReview.active",
    "signoff": "#wsPanelSignoff.active",
    "versions": "#wsPanelVersions.active",
    "analytics": "#wsPanelAnalytics.active",
    "gnd": "#gndWorkbenchPanel:not([hidden])",
    "gnd-return": "#gndWorkbenchPanel:not([hidden])",
    "topology": "#topologyWorkbenchPanel:not([hidden])",
    "silkscreen": "#silkscreenWorkbenchPanel:not([hidden])",
    "filter": "#filterWorkbenchPanel:not([hidden])",
    "filter-esd": "#filterWorkbenchPanel:not([hidden])",
    "rules": "#rulesModalBackdrop.open",
    "about": "#aboutWorkbenchPanel:not([hidden])",
}

_LOGICAL_FIELD_SELECTORS: dict[str, str] = {
    "voltage_v": "#inputVoltage",
    "current_a": "#inputCurrent",
    "dx_mm": "#dxSelect",
    "ambient_c": "#phyAdvAmbientTempC",
    "gnd_net": "#gndNetSelect",
    "gnd_fmax": "#gndFmaxSelect",
    "gnd_dx": "#gndDxSelect",
    "flt_topology": "#fltTopology",
    "flt_target_freq": "#fltTargetFreqVal",
    "flt_target_unit": "#fltTargetFreqUnit",
    "flt_r1": "#fltR1Val",
    "flt_c1": "#fltC1Val",
    "flt_esd_voltage": "#fltEsdVoltage",
    "flt_esd_cap": "#fltEsdCap",
    "th_ambient": "#thAmbient",
    "th_convection": "#thConvection",
    "th_pitch": "#thPitch",
    "topo_search": "#topoSearchInput",
    "silk_height": "#silkHeightInput",
}

_LOGICAL_CHECKBOX_SELECTORS: dict[str, str] = {
    "coupled": "#chkCoupled",
    "loop_gnd": "#chkLoopGnd",
    "roi_zoom": "#chkRoiZoom",
    "calibrate_vias": "#chkCalibrateVias",
    "hide_passed": "#chkHidePassed",
    "show_patch_overlay": "#chkShowPatchOverlay",
    "show_heatmap_overlay": "#chkShowHeatmapOverlay",
    "field_contours": "#chkFieldContours",
    "gnd_plane_cap": "#chkGndPlaneCap",
    "gnd_decaps": "#chkGndDecaps",
    "gnd_trace_mutual": "#chkGndTraceMutual",
    "topo_pass_series": "#chkTopoPassSeries",
}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


@dataclass(slots=True)
class ActionContext:
    """Mutable per-scene execution context shared across steps."""

    page: Any
    scene: SceneSpec
    paths: PipelinePaths
    run_id: str
    cache_dir: Path
    iframe_url: str
    bridge_origin: str | None = None
    tier: str = "tier2-backend"
    staging: Any | None = None
    simulated_host: bool = False
    video_enabled: bool = False
    host_adapter: Any | None = None
    staged_artifacts: list[dict[str, Any]] = field(default_factory=list)
    action_log: list[dict[str, Any]] = field(default_factory=list)
    step_timings: list[dict[str, Any]] = field(default_factory=list)
    board_copies: dict[str, str] = field(default_factory=dict)
    board_sha256: str | None = None
    backend_solve_status: str | None = None
    http_responses: list[dict[str, Any]] = field(default_factory=list)
    in_flight_requests: set[int] = field(default_factory=set)
    video_start_monotonic: float = 0.0
    keep_hover_next_capture: bool = False
    temp_cleanup_dirs: list[Path] = field(default_factory=list)

    def resolve_board_source(self, source_key: str) -> Path | None:
        """Resolve a named demo board or repo-relative fixture path."""
        key = source_key.strip()
        demo_dir = self.paths.tutorial_demo_dir
        public_dir = self.paths.repo_root / "tests" / "fixtures" / "public"
        mapping = {
            "tutorial_daplink": demo_dir / "daplink_sanitized.epro2",
            "tutorial_daplink_v2": demo_dir / "daplink_sanitized_v2.epro2",
            "mini_2layer": public_dir / "mini_2layer.epro2",
            "mini_4layer": public_dir / "mini_4layer.eprj3",
            "builtin_demo_file": (
                self.paths.repo_root / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
            ),
        }
        if key in mapping:
            cand = mapping[key]
            return cand if cand.exists() else None
        cand = (self.paths.repo_root / key).resolve()
        if cand.exists() and cand.is_relative_to(self.paths.repo_root.resolve()):
            return cand
        return None

    def copy_board_to_cache(self, source_path: Path, alias: str | None = None) -> Path:
        """Copy source board file or directory into disposable scene cache."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        dest_name = alias or source_path.name
        dest = (self.cache_dir / dest_name).resolve()
        if not dest.is_relative_to(self.cache_dir.resolve()):
            raise ValueError(f"Invalid cache copy alias: {dest_name!r}")
        if source_path.is_dir():
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(source_path, dest)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_path, dest)
            self.board_sha256 = _sha256_file(dest)
        self.board_copies[str(source_path)] = str(dest)
        return dest


def _http_json(
    url: str, payload: dict[str, Any] | None = None, *, timeout: float = 30.0
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if payload is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else {"ok": True}


def _click_with_feedback(ctx: ActionContext, locator: Any, *, force: bool = False) -> None:
    if ctx.video_enabled:
        with contextlib.suppress(Exception):
            box = locator.bounding_box(timeout=3000)
            if box:
                cx = box["x"] + box["width"] * 0.5
                cy = box["y"] + box["height"] * 0.5
                move_cursor_smooth(ctx.page, cx, cy, 220)
                ctx.page.wait_for_timeout(120)
                emit_click_ripple(ctx.page, cx, cy)
                ctx.page.wait_for_timeout(140)
    locator.click(force=force)


def _apply_initial_state(ctx: ActionContext) -> None:
    init_state = ctx.scene.initial_state or {}
    ws = str(init_state.get("workspace") or "").strip()
    if ws and ws != "physics":
        _do_switch_workspace(ctx, {"ws": ws})
    if "coupled" in init_state:
        _do_set_checkbox(ctx, {"selector": "#chkCoupled", "checked": bool(init_state["coupled"])})
    if "voltage_v" in init_state:
        _do_fill_params(ctx, {"fields": {"#inputVoltage": init_state["voltage_v"]}})
    if "current_a" in init_state:
        _do_fill_params(ctx, {"fields": {"#inputCurrent": init_state["current_a"]}})


def wait_for_condition(
    ctx: ActionContext,
    wait: WaitSpec | None,
    *,
    since_response_idx: int = 0,
) -> None:
    """Apply declarative WaitSpec barriers cleanly."""
    if wait is None:
        return
    timeout_ms = int(wait.timeout_ms)
    deadline = time.monotonic() + max(0.5, timeout_ms / 1000.0)

    if wait.network_idle_api:
        needle = wait.network_idle_api
        while time.monotonic() < deadline:
            matching = [
                r
                for r in ctx.http_responses[since_response_idx:]
                if needle in r.get("url", "")
            ]
            if matching and not ctx.in_flight_requests:
                break
            ctx.page.wait_for_timeout(80)
        else:
            raise TimeoutError(
                f"Timed out waiting for API {needle!r} after {timeout_ms}ms"
            )

    if wait.selector:
        rem_ms = max(500, int((deadline - time.monotonic()) * 1000))
        loc = ctx.page.locator(wait.selector).first
        loc.wait_for(state="visible", timeout=rem_ms)
        if wait.text_regex:
            pattern = re.compile(wait.text_regex)
            while time.monotonic() < deadline:
                txt = loc.inner_text() or ""
                if pattern.search(txt):
                    break
                ctx.page.wait_for_timeout(80)
            else:
                raise TimeoutError(
                    f"Selector {wait.selector!r} did not match regex {wait.text_regex!r}"
                )

    if wait.fonts_ready:
        with contextlib.suppress(Exception):
            ctx.page.evaluate(
                "() => document.fonts && document.fonts.ready "
                "? document.fonts.ready : Promise.resolve()"
            )

    if wait.canvas_settled:
        rem_ms = max(500, int((deadline - time.monotonic()) * 1000))
        wait_for_capture_ready(ctx.page, timeout_ms=rem_ms, keep_hover=True, check_canvas=True)

    if wait.delay_ms > 0:
        ctx.page.wait_for_timeout(int(wait.delay_ms))


def _do_start_backend(ctx: ActionContext, _args: dict[str, Any]) -> None:
    if ctx.tier == "tier1-fixture":
        return
    if not ctx.bridge_origin:
        raise RuntimeError("Tier 2 requires bridge_origin, but none was started")
    health = _http_json(f"{ctx.bridge_origin}/health", timeout=10.0)
    if not health.get("ok"):
        raise RuntimeError(f"Bridge health check failed: {health}")


def _do_connect_extension(ctx: ActionContext, args: dict[str, Any]) -> None:
    page = ctx.page
    if ctx.bridge_origin:
        page.evaluate(
            "(url) => { try { localStorage.setItem('eprjphys_bridge_url', url); } catch (_e) {} }",
            ctx.bridge_origin,
        )
    if args.get("reload"):
        page.reload(wait_until="domcontentloaded")
    page.wait_for_function(
        "() => { const p = document.getElementById('connPill'); "
        "return p && (p.classList.contains('ok') "
        "|| p.classList.contains('warn') || p.classList.contains('err')); }",
        timeout=12000,
    )


def _do_open_panel(ctx: ActionContext, args: dict[str, Any]) -> None:
    page = ctx.page
    target_url = f"{ctx.iframe_url}?theme={ctx.scene.theme}"
    if not page.url.startswith(ctx.iframe_url):
        page.goto(target_url, wait_until="domcontentloaded")
    page.wait_for_function(
        "() => Boolean(window.__EPRJPHYS_EDS__) && "
        "Boolean(document.documentElement.getAttribute('data-theme'))",
        timeout=15000,
    )
    page.wait_for_function(
        "() => { const p = document.getElementById('connPill'); "
        "return p && (p.classList.contains('ok') "
        "|| p.classList.contains('warn') || p.classList.contains('err')); }",
        timeout=12000,
    )
    # Ensure spotlight onboarding does not block screenshots unless requested
    if not args.get("keep_spotlight"):
        with contextlib.suppress(Exception):
            page.evaluate(
                "() => window.EDS && window.EDS.SpotlightGuide && "
                "window.EDS.SpotlightGuide.isActive && window.EDS.SpotlightGuide.isActive() && "
                "window.EDS.SpotlightGuide.dismiss(false)"
            )
    inject_capture_stability_css(page)
    if ctx.video_enabled:
        inject_cursor_overlay(page)
    _apply_initial_state(ctx)


def _connect_revision_workspace(ctx: ActionContext, args: dict[str, Any] | None = None) -> None:
    """Create disposable two-revision workspace copy in cache and bind UI to it."""
    if not ctx.bridge_origin:
        raise RuntimeError("revision_pair requires a live bridge_origin")
    opts = args or {}
    v1_src = ctx.resolve_board_source("tutorial_daplink")
    v2_src = ctx.resolve_board_source("tutorial_daplink_v2")
    if v1_src is None:
        raise FileNotFoundError("Missing tutorial_daplink fixture for revision_pair")
    from .runner import resolve_non_pii_temp_dir

    repo_dir, fallback_rev_root = resolve_non_pii_temp_dir(
        ctx.paths, ctx.run_id, f"rev_repo_{ctx.scene.id}"
    )
    if fallback_rev_root is not None and fallback_rev_root not in ctx.temp_cleanup_dirs:
        ctx.temp_cleanup_dirs.append(fallback_rev_root)
    repo_dir = repo_dir.resolve()
    repo_dir.mkdir(parents=True, exist_ok=True)
    intent_src = ctx.paths.tutorial_demo_dir / "power-intent.yaml"
    if intent_src.is_file():
        shutil.copy2(intent_src, repo_dir / "power-intent.yaml")
    board_copy = (repo_dir / "board.epro2").resolve()
    shutil.copy2(v1_src, board_copy)
    ctx.board_sha256 = _sha256_file(board_copy)
    ctx.board_copies[str(v1_src)] = str(board_copy)

    _http_json(
        f"{ctx.bridge_origin}/api/v1/vcs/init",
        {"repo_root": str(repo_dir), "board_path": str(board_copy), "owner": "demo_engineer"},
    )
    c1_resp = _http_json(
        f"{ctx.bridge_origin}/api/v1/vcs/commit",
        {
            "repo_root": str(repo_dir),
            "board_path": str(board_copy),
            "owner": "demo_engineer",
            "message": "v1: baseline 4-layer DAPLINK layout",
        },
    )
    c1_id = str((c1_resp.get("commit") or {}).get("commit_id") or "")
    if opts.get("seed_ledger") and c1_id:
        _http_json(
            f"{ctx.bridge_origin}/api/v1/ci/run",
            {
                "repo_root": str(repo_dir),
                "board_path": str(board_copy),
                "target": "physics-full",
                "commit_id": c1_id,
            },
            timeout=60.0,
        )

    if v2_src is not None:
        shutil.copy2(v2_src, board_copy)
        ctx.board_sha256 = _sha256_file(board_copy)
        if not opts.get("leave_v2_uncommitted"):
            c2_resp = _http_json(
                f"{ctx.bridge_origin}/api/v1/vcs/commit",
                {
                    "repo_root": str(repo_dir),
                    "board_path": str(board_copy),
                    "owner": "demo_engineer",
                    "message": "v2: optimize C2 placement and widen +3V3 trace",
                },
            )
            c2_id = str((c2_resp.get("commit") or {}).get("commit_id") or "")
            if opts.get("seed_ledger") and c2_id:
                _http_json(
                    f"{ctx.bridge_origin}/api/v1/ci/run",
                    {
                        "repo_root": str(repo_dir),
                        "board_path": str(board_copy),
                        "target": "physics-full",
                        "base_ref": c1_id or None,
                        "commit_id": c2_id,
                    },
                    timeout=60.0,
                )

    # Load board into panel via #fileInput and bind revision paths in Connect Drawer
    ctx.page.set_input_files("#fileInput", str(board_copy))
    ctx.page.wait_for_function(
        "() => { const b = document.getElementById('boardInfo'); "
        "return b && b.textContent && !b.textContent.includes('未加载板卡'); }",
        timeout=20000,
    )
    ctx.page.evaluate(
        "(args) => {"
        "  try {"
        "    localStorage.setItem('eprjphys.vcs.repoRoot', args.repoRoot);"
        "    localStorage.setItem('eprjphys.vcs.boardPath', args.boardPath);"
        "    localStorage.setItem('eprjphys.vcs.owner', 'demo_engineer');"
        "  } catch (_e) {}"
        "}",
        {"repoRoot": str(repo_dir), "boardPath": str(board_copy)},
    )
    # Trigger UI Connect Drawer save so in-memory state updates and refreshes cleanly
    ctx.page.locator("#ctxProjectBtn").click()
    ctx.page.locator("#edsConnectBackdrop.open").wait_for(state="visible", timeout=5000)
    lock_btn = ctx.page.locator("#btnTogglePathLock")
    if lock_btn.get_attribute("aria-pressed") != "true":
        lock_btn.click()
    ctx.page.locator("#cfgRepoRoot").fill(str(repo_dir))
    ctx.page.locator("#cfgBoardPath").fill(str(board_copy))
    if ctx.page.locator("#cfgOwner").count() > 0:
        ctx.page.locator("#cfgOwner").fill("demo-hw-eng")
    ctx.page.locator("#btnSaveConnectDrawer").click()
    confirm_ok = ctx.page.locator("#edsConfirmBackdrop.open #btnConfirmOk")
    with contextlib.suppress(Exception):
        confirm_ok.wait_for(state="visible", timeout=1500)
        confirm_ok.click()
    ctx.page.locator("#edsConnectBackdrop.open").wait_for(state="hidden", timeout=5000)
    ctx.page.wait_for_function(
        "() => { const b = document.getElementById('ctxRevisionChip'); "
        "return Boolean(b && /@[0-9a-f]{4,}/i.test(b.textContent || '')); }",
        timeout=15000,
    )
    wait_for_capture_ready(ctx.page, timeout_ms=8000, keep_hover=True, check_canvas=False)


def _do_load_demo_board(ctx: ActionContext, args: dict[str, Any]) -> None:
    page = ctx.page
    source = str(args.get("source") or ctx.scene.demo_project or "tutorial_daplink").strip()
    start_resp_idx = len(ctx.http_responses)

    if source == "builtin_demo":
        btn = page.locator("#btnOpenBuiltinDemo, #btnPhyGuideDemo").first
        if btn.count() > 0 and btn.is_visible():
            _click_with_feedback(ctx, btn)
        else:
            page.evaluate(
                "() => {"
                "  const b = document.getElementById('btnOpenBuiltinDemo') "
                "|| document.getElementById('btnPhyGuideDemo');"
                "  if (b) b.click();"
                "}"
            )
    elif source == "revision_pair":
        _connect_revision_workspace(ctx, args)
        return
    else:
        src_path = ctx.resolve_board_source(source)
        if src_path is None:
            raise FileNotFoundError(f"Unknown demo board source {source!r}")
        if src_path.is_dir():
            # Pick inner board file inside directory bundle (e.g. mini_4layer.eprj3)
            inner = sorted(
                list(src_path.rglob("*.epro2")) + list(src_path.rglob("*.epcb2"))
            )
            if inner:
                copied_dir = ctx.copy_board_to_cache(src_path)
                rel = inner[0].relative_to(src_path)
                upload_file = copied_dir / rel
            else:
                raise FileNotFoundError(f"No uploadable board file inside directory {src_path}")
        else:
            upload_file = ctx.copy_board_to_cache(src_path)
        page.set_input_files("#fileInput", str(upload_file))

    # Wait for /api/v1/inspect completion and board loaded UI state
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        inspect_resps = [
            r
            for r in ctx.http_responses[start_resp_idx:]
            if "/api/v1/inspect" in r.get("url", "")
        ]
        board_loaded = page.evaluate(
            "() => { const b = document.getElementById('boardInfo'); "
            "const r = document.getElementById('railSelect'); "
            "const hud = document.getElementById('edsComputeHud'); "
            "const hudHidden = !hud || hud.style.display === 'none' "
            "|| window.getComputedStyle(hud).display === 'none'; "
            "return Boolean(b && !b.textContent.includes('未加载板卡') "
            "&& r && r.options.length > 0 && hudHidden); }"
        )
        if board_loaded and (inspect_resps or source == "builtin_demo"):
            break
        page.wait_for_timeout(120)
    else:
        raise TimeoutError(f"Timed out waiting for demo board {source!r} to finish loading")

    # Apply initial rail / voltage / current overrides if declared after board load
    init_state = ctx.scene.initial_state or {}
    if init_state.get("rail"):
        _do_select_rail(ctx, {"net": init_state["rail"]})
    if "voltage_v" in init_state:
        _do_fill_params(ctx, {"fields": {"#inputVoltage": init_state["voltage_v"]}})
    if "current_a" in init_state:
        _do_fill_params(ctx, {"fields": {"#inputCurrent": init_state["current_a"]}})
    wait_for_capture_ready(page, timeout_ms=8000, keep_hover=True, check_canvas=True)


def _do_sync_pcb_data(ctx: ActionContext, args: dict[str, Any]) -> None:
    selector = str(args.get("selector") or "#btnPhysicsPrimary, [data-testid='ws-primary-action']")
    btn = ctx.page.locator(selector).first
    if btn.count() > 0 and btn.is_visible() and not btn.is_disabled():
        _click_with_feedback(ctx, btn)
    else:
        _do_load_demo_board(ctx, {"source": args.get("source") or ctx.scene.demo_project})
    wait_for_capture_ready(ctx.page, timeout_ms=15000, keep_hover=True, check_canvas=True)


def _do_switch_workspace(ctx: ActionContext, args: dict[str, Any]) -> None:
    ws = str(args.get("ws") or args.get("workspace") or "").strip().lower()
    if not ws:
        raise ValueError("switch_workspace requires 'ws' argument")
    rail_sel = _WORKSPACE_RAIL_SELECTORS.get(ws)
    panel_sel = _WORKSPACE_PANEL_SELECTORS.get(ws)
    if not rail_sel or not panel_sel:
        raise ValueError(f"Unknown workspace {ws!r}")

    workbenches = ("gnd", "gnd-return", "topology", "silkscreen", "filter", "filter-esd", "about")
    if args.get("close") and ws in workbenches:
        # Clicking active workbench rail button toggles it closed
        _click_with_feedback(ctx, ctx.page.locator(rail_sel).first)
        ctx.page.wait_for_timeout(150)
        return

    _click_with_feedback(ctx, ctx.page.locator(rail_sel).first)
    ctx.page.locator(panel_sel).first.wait_for(state="visible", timeout=10000)
    wait_for_capture_ready(ctx.page, timeout_ms=8000, keep_hover=True, check_canvas=False)


def _do_switch_tab(ctx: ActionContext, args: dict[str, Any]) -> None:
    page = ctx.page
    if args.get("selector"):
        loc = page.locator(str(args["selector"])).first
    else:
        tab = str(args.get("tab") or args.get("name") or "").strip()
        group = str(args.get("group") or "").strip().lower()
        if group == "layer" or group == "layers":
            sel_str = (
                f"#layerTabs [data-testid='phy-layer-tab-{tab}'], "
                f"#layerTabs button.tab:has-text('{tab}')"
            )
            loc = page.locator(sel_str).first
        elif group == "mode":
            loc = page.locator(f"#modeTabs button[data-mode='{tab}']").first
        elif group in ("right", "rtab", "issues"):
            loc = page.locator(f"#rightTabs button[data-rtab='{tab}']").first
        elif group in ("gnd_view", "gview"):
            loc = page.locator(f"#gndViewTabs button[data-gview='{tab}']").first
        elif group in ("gnd_console", "gtab"):
            loc = page.locator(f"#gndConsoleTabs button[data-gtab='{tab}']").first
        elif group in ("topo_mode", "topo"):
            loc = page.locator(f"#topoModes button[data-mode='{tab}']").first
        elif group in ("flt_mode", "filter"):
            loc = page.locator(f"#fltModes button[data-mode='{tab}']").first
        elif group in ("silk_mode", "silk"):
            loc = page.locator(f"#silkModes button[data-mode='{tab}']").first
        elif group in ("rules", "ruletab"):
            loc = page.locator(f"#rulesTopTabs button[data-ruletab='{tab}']").first
        elif group in ("review", "rev_tab"):
            loc = page.locator(f"#wsPanelReview button[data-rev-tab='{tab}']").first
        elif group in ("rev_mode", "review_mode"):
            loc = page.locator(f"#wsPanelReview button[data-rev-mode='{tab}']").first
        elif group in ("pi", "integrity"):
            loc = page.locator(f"dialog.pi-dialog header button[data-analysis='{tab}']").first
        elif group in ("analytics", "wsa_cat"):
            loc = page.locator(f"#wsPanelAnalytics .wsa-filter-btn[data-cat='{tab}']").first
        else:
            raise ValueError(
                f"switch_tab requires 'selector' or valid 'group'+'tab' "
                f"(got group={group!r}, tab={tab!r})"
            )
    _click_with_feedback(ctx, loc)
    wait_for_capture_ready(page, timeout_ms=8000, keep_hover=True, check_canvas=True)


def _do_expand_drawer(ctx: ActionContext, args: dict[str, Any]) -> None:
    page = ctx.page
    drawer = str(args.get("drawer") or args.get("selector") or "").strip()
    want_open = bool(args.get("open", True))

    toggle_map = {
        "advBar": ("#btnAdvToggle", "#advBar.show"),
        "intentDrawer": ("#btnIntentToggle", "#intentDrawer.show"),
        "stitchDrawer": ("#btnStitchToggle", "#stitchDrawer.show"),
        "thermalStudy": ("#btnThermal", "#thermalStudy:not([hidden])"),
        "inspector": ("#btnInspectorExpand", "#edsInspector:not(.collapsed)"),
    }
    if drawer in toggle_map:
        btn_sel, open_sel = toggle_map[drawer]
        is_open = page.locator(open_sel).count() > 0 and page.locator(open_sel).first.is_visible()
        if want_open != is_open:
            if not want_open and drawer == "inspector":
                _click_with_feedback(ctx, page.locator("#btnInspectorCollapse").first)
            else:
                _click_with_feedback(ctx, page.locator(btn_sel).first)
        if want_open:
            page.locator(open_sel).first.wait_for(state="visible", timeout=6000)
        return

    # Native <details> drawer
    loc = page.locator(drawer).first
    loc.evaluate(
        "(el, open) => { if (el && 'open' in el) el.open = Boolean(open); }",
        want_open,
    )


def _do_open_modal(ctx: ActionContext, args: dict[str, Any]) -> None:
    page = ctx.page
    modal = str(args.get("modal") or args.get("selector") or "").strip()
    if modal in ("rules", "#rulesModalBackdrop"):
        _click_with_feedback(ctx, page.locator("#btnRailRules").first)
        page.locator("#rulesModalBackdrop.open").wait_for(state="visible", timeout=6000)
    elif modal in ("engine", "#engineDrawer"):
        _click_with_feedback(ctx, page.locator("#connPill").first)
        page.locator("#engineDrawer[open]").wait_for(state="visible", timeout=6000)
    elif modal in ("connect", "settings", "#edsConnectBackdrop"):
        _click_with_feedback(ctx, page.locator("#btnOpenSettings").first)
        page.locator("#edsConnectBackdrop.open").wait_for(state="visible", timeout=6000)
    elif modal in ("zprofile", "crosstalk"):
        _click_with_feedback(ctx, page.locator(f"[data-integrity-open='{modal}']").first)
        page.locator("#piModalBackdrop.open, #integrityModal[open], dialog[open]").first.wait_for(
            state="visible", timeout=6000
        )
    elif modal in ("ibis", "#ibisStudyDialog"):
        _click_with_feedback(ctx, page.locator("#ibisStudyOpen").first)
        page.locator("#ibisStudyDialog[open]").wait_for(state="visible", timeout=6000)
    elif modal in ("via3d", "#via3dStudyDialog"):
        _click_with_feedback(ctx, page.locator("#via3dStudyOpen").first)
        page.locator("#via3dStudyDialog[open]").wait_for(state="visible", timeout=6000)
    elif modal in ("thvol", "#thVolStudyDialog"):
        _click_with_feedback(ctx, page.locator("#thVolStudyOpen").first)
        page.locator("#thVolStudyDialog[open]").wait_for(state="visible", timeout=6000)
    elif modal in ("step", "#stepContactDialog"):
        _click_with_feedback(ctx, page.locator("#stepContactOpen").first)
        page.locator("#stepContactDialog[open]").wait_for(state="visible", timeout=6000)
    elif modal in ("pinout", "#pinoutPreviewDialog"):
        _click_with_feedback(ctx, page.locator("#btnExportPinout").first)
        page.locator("#pinoutPreviewDialog[open]").wait_for(state="visible", timeout=15000)
    elif modal in ("export3d", "#export3dModal"):
        _click_with_feedback(ctx, page.locator("#btnExport3d").first)
        page.locator("#export3dModal[open]").wait_for(state="visible", timeout=6000)
    elif modal in ("panel_drawing", "#panelExportModal"):
        _click_with_feedback(ctx, page.locator("#btnOpenPanelModal").first)
        page.locator("#panelExportModal[open]").wait_for(state="visible", timeout=6000)
    elif modal in ("scale_preview", "#scalePreviewBackdrop"):
        _click_with_feedback(ctx, page.locator("#btnOpenScalePreview").first)
        page.locator("#scalePreviewBackdrop[open]").wait_for(state="visible", timeout=6000)
    elif modal in ("rp", "#rpDialog"):
        _click_with_feedback(ctx, page.locator("#rpOpen").first)
        page.locator("#rpDialog[open]").wait_for(state="visible", timeout=6000)
    elif modal in ("foil", "#foilDialog"):
        _click_with_feedback(ctx, page.locator("#foilOpen").first)
        page.locator("#foilDialog[open]").wait_for(state="visible", timeout=6000)
    elif modal in ("cu_pulse", "#cuPulseDialog"):
        _click_with_feedback(ctx, page.locator("#cuPulseOpen").first)
        page.locator("#cuPulseDialog[open]").wait_for(state="visible", timeout=6000)
    elif modal in ("dc_grid", "#dcGridDialog"):
        _click_with_feedback(ctx, page.locator("#dcGridOpen").first)
        page.locator("#dcGridDialog[open]").wait_for(state="visible", timeout=6000)
    elif args.get("trigger_selector"):
        _click_with_feedback(ctx, page.locator(str(args["trigger_selector"])).first)
        if args.get("modal_selector"):
            page.locator(str(args["modal_selector"])).first.wait_for(state="visible", timeout=6000)
    else:
        raise ValueError(f"Unknown modal target: {modal!r}")


def _do_close_modal(ctx: ActionContext, args: dict[str, Any]) -> None:
    page = ctx.page
    sel = str(args.get("selector") or "").strip()
    if sel:
        _click_with_feedback(ctx, page.locator(sel).first)
        return
    for close_sel in (
        "#rulesModalBackdrop.open #btnRulesCancel",
        "#edsConnectBackdrop.open #btnCloseConnectDrawer",
        "#engineDrawer[open] #engineClose",
        "#pinoutPreviewDialog[open] #btnPinoutClose",
        "#export3dModal[open] #btnCancelExport3d",
        "#panelExportModal[open] #btnCancelPanelModal",
        "#scalePreviewBackdrop[open] #btnCloseScalePreview",
        "#ibisStudyDialog[open] #ibisStudyClose",
        "#via3dStudyDialog[open] #via3dStudyClose",
        "#thVolStudyDialog[open] #thVolStudyClose",
        "#stepContactDialog[open] #stepContactClose",
        "#fltCustomModal:not([hidden]) #btnFltCustomClose",
    ):
        loc = page.locator(close_sel).first
        if loc.count() > 0 and loc.is_visible():
            loc.click()
            page.wait_for_timeout(120)


def _do_select_rail(ctx: ActionContext, args: dict[str, Any]) -> None:
    net = str(args.get("net") or args.get("rail") or "").strip()
    if not net:
        raise ValueError("select_rail requires 'net'")
    page = ctx.page
    pill = page.locator(f"#railQuickBar [data-rail-net='{net}']").first
    if pill.count() > 0 and pill.is_visible():
        _click_with_feedback(ctx, pill)
    else:
        sel = page.locator("#railSelect")
        sel.select_option(net)
    page.wait_for_timeout(150)


def _do_fill_params(ctx: ActionContext, args: dict[str, Any]) -> None:
    fields = args.get("fields") if isinstance(args.get("fields"), dict) else args
    page = ctx.page
    for key, val in fields.items():
        if key in ("wait",):
            continue
        selector = _LOGICAL_FIELD_SELECTORS.get(str(key), str(key))
        loc = page.locator(selector).first
        tag = loc.evaluate("el => el.tagName")
        if tag == "SELECT":
            loc.select_option(str(val))
        else:
            loc.fill("" if val is None else str(val))
            loc.dispatch_event("change")
    page.wait_for_timeout(100)


def _do_set_checkbox(ctx: ActionContext, args: dict[str, Any]) -> None:
    raw_sel = str(args.get("selector") or args.get("name") or "").strip()
    selector = _LOGICAL_CHECKBOX_SELECTORS.get(raw_sel, raw_sel)
    checked = bool(args.get("checked", True))
    loc = ctx.page.locator(selector).first
    if loc.is_checked() != checked:
        _click_with_feedback(ctx, loc)


def _do_run_primary_action(ctx: ActionContext, args: dict[str, Any]) -> None:
    page = ctx.page
    target = str(args.get("selector") or "").strip()
    if not target:
        # Pick active visible primary CTA in current workspace/workbench
        for cand in (
            "#gndWorkbenchPanel:not([hidden]) #btnGndRunScan",
            "#topologyWorkbenchPanel:not([hidden]) #btnTopoExtract",
            "#filterWorkbenchPanel:not([hidden]) #btnFltSolveTarget",
            "#thermalStudy:not([hidden]) #thSolve",
            "#edsWsPrimarySlot button",
            "#btnAnalyze:not(:disabled)",
        ):
            loc = page.locator(cand).first
            if loc.count() > 0 and loc.is_visible() and not loc.is_disabled():
                target = cand
                break
    if not target:
        raise RuntimeError("No visible enabled primary action button found")

    start_idx = len(ctx.http_responses)
    _click_with_feedback(ctx, page.locator(target).first)

    # Wait for compute HUD to finish if any solve starts
    page.wait_for_timeout(150)
    page.wait_for_function(
        "() => { const hud = document.getElementById('edsComputeHud'); "
        "const prog = document.getElementById('phyProgressiveBar'); "
        "const gprog = document.getElementById('gndProgressiveBar'); "
        "const vis = (el) => el && !el.hidden && window.getComputedStyle(el).display !== 'none'; "
        "return !vis(hud) && !vis(prog) && !vis(gprog); }",
        timeout=int(args.get("timeout_ms") or 30000),
    )

    # Inspect backend solve status from recorded /api/v1 responses
    for resp in ctx.http_responses[start_idx:]:
        url = resp.get("url", "")
        if any(
            ep in url
            for ep in (
                "/api/v1/analyze",
                "/api/v1/scan-rails",
                "/api/v1/gnd-return/scan",
                "/api/v1/topology/extract",
                "/api/v1/board/thermal",
                "/api/v1/stitch/",
                "/api/v1/ci/run",
            )
        ):
            ctx.backend_solve_status = "ok" if int(resp.get("status", 0)) < 400 else "error"

    wait_for_capture_ready(page, timeout_ms=10000, keep_hover=True, check_canvas=True)


def _do_expand_result_details(ctx: ActionContext, args: dict[str, Any]) -> None:
    page = ctx.page
    selector = str(args.get("selector") or "#rightBody tr.row-clickable, [data-target-id]")
    loc = page.locator(selector).first
    if loc.count() > 0 and loc.is_visible():
        _click_with_feedback(ctx, loc)
        page.wait_for_timeout(150)
    details_sel = str(
        args.get("details_selector")
        or "details.finding-why, #edsInspectorBody details.eds-tech-details"
    )
    page.evaluate(
        "(s) => { for (const d of document.querySelectorAll(s)) "
        "{ if ('open' in d) d.open = true; } }",
        details_sel,
    )


def _do_inspect_item(ctx: ActionContext, args: dict[str, Any]) -> None:
    selector = str(args.get("selector") or "#rightBody tr.row-clickable, [data-target-id]")
    idx = int(args.get("index") or 0)
    loc = ctx.page.locator(selector).nth(idx)
    loc.wait_for(state="visible", timeout=8000)
    _click_with_feedback(ctx, loc)
    ctx.page.wait_for_timeout(180)


def _do_view_risk_info(ctx: ActionContext, args: dict[str, Any]) -> None:
    page = ctx.page
    if args.get("selector"):
        _click_with_feedback(ctx, page.locator(str(args["selector"])).first)
    else:
        row = page.locator("#rightBody tr.row-clickable, [data-target-id]").first
        if row.count() > 0 and row.is_visible():
            _click_with_feedback(ctx, row)
    page.evaluate(
        "() => { for (const d of document.querySelectorAll("
        "'details.finding-why, #edsInspectorBody details')) { d.open = true; } }"
    )


def _do_canvas_interact(ctx: ActionContext, args: dict[str, Any]) -> None:
    page = ctx.page
    selector = str(
        args.get("selector")
        or "#heatmapCanvas, #gndFieldCanvas, #topoGraphCanvas, #thCanvas"
    )
    # Pick first visible canvas matching selector
    loc = None
    candidates = page.locator(selector)
    for i in range(candidates.count()):
        cand = candidates.nth(i)
        if cand.is_visible():
            loc = cand
            break
    if loc is None:
        loc = candidates.first
    box = loc.bounding_box(timeout=6000)
    if not box:
        raise RuntimeError(f"Canvas {selector!r} has no bounding box")

    x_frac = float(args.get("x_frac", 0.5))
    y_frac = float(args.get("y_frac", 0.5))
    cx = box["x"] + box["width"] * x_frac
    cy = box["y"] + box["height"] * y_frac
    kind = str(args.get("kind") or "hover").lower()

    if ctx.video_enabled:
        move_cursor_smooth(page, cx, cy, 240)
    else:
        page.mouse.move(cx, cy, steps=5)

    if kind == "hover":
        ctx.keep_hover_next_capture = True
        page.wait_for_timeout(int(args.get("hold_ms") or 200))
    elif kind == "click":
        if ctx.video_enabled:
            emit_click_ripple(page, cx, cy)
        page.mouse.click(cx, cy)
    elif kind == "dblclick":
        if ctx.video_enabled:
            emit_click_ripple(page, cx, cy)
        page.mouse.dblclick(cx, cy)
    elif kind == "wheel_zoom":
        delta_y = float(args.get("delta_y", -180))
        steps = int(args.get("steps", 3))
        for _ in range(steps):
            page.mouse.wheel(0, delta_y)
            page.wait_for_timeout(90)
    elif kind in ("drag_pan", "orbit_3d"):
        dx = float(args.get("dx", 80))
        dy = float(args.get("dy", -40))
        steps = int(args.get("steps", 12))
        button = str(args.get("button") or ("right" if kind == "drag_pan" else "left"))
        page.mouse.down(button=button)
        for step_i in range(1, steps + 1):
            nx = cx + dx * (step_i / steps)
            ny = cy + dy * (step_i / steps)
            if ctx.video_enabled:
                move_cursor_smooth(page, nx, ny, 35)
            else:
                page.mouse.move(nx, ny)
            page.wait_for_timeout(30)
        page.mouse.up(button=button)
    else:
        raise ValueError(f"Unsupported canvas_interact kind: {kind!r}")


def _do_click(ctx: ActionContext, args: dict[str, Any]) -> None:
    selector = str(args.get("selector") or "").strip()
    if not selector:
        raise ValueError("click action requires 'selector'")
    loc = ctx.page.locator(selector).first
    loc.wait_for(state="visible", timeout=int(args.get("timeout_ms") or 10000))
    _click_with_feedback(ctx, loc, force=bool(args.get("force", False)))


def _write_synthetic_logo_png(dest: Path, size: int = 256) -> Path:
    """Create a deterministic high-contrast monochrome/gray badge PNG using pure stdlib."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    rows = bytearray()
    cx = cy = size / 2.0
    r_outer = size * 0.40
    r_inner = size * 0.28
    r_mid = size * 0.14
    for y in range(size):
        rows.append(0)  # filter type 0
        for x in range(size):
            dx = x - cx
            dy = y - cy
            d2 = dx * dx + dy * dy
            ring = (r_inner * r_inner) <= d2 <= (r_outer * r_outer)
            core = d2 <= (r_mid * r_mid)
            cross = (abs(dx) <= size * 0.04 and abs(dy) <= r_outer * 1.08) or (
                abs(dy) <= size * 0.04 and abs(dx) <= r_outer * 1.08
            )
            if ring or core or cross:
                v = 24
            elif (
                abs(dx) <= size * 0.44
                and abs(dy) <= size * 0.44
                and (abs(dx) >= size * 0.40 or abs(dy) >= size * 0.40)
            ):
                v = 110
            else:
                v = 255
            rows.extend((v, v, v, 255))

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=6)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )
    dest.write_bytes(png_bytes)
    return dest


def _do_upload_file(ctx: ActionContext, args: dict[str, Any]) -> None:
    selector = str(args.get("selector") or "").strip()
    if not selector:
        raise ValueError("upload_file requires 'selector'")
    if args.get("synthetic_png"):
        file_path = _write_synthetic_logo_png(
            ctx.cache_dir / str(args.get("filename") or "demo_logo.png"),
            size=int(args.get("size") or 256),
        )
    else:
        rel = str(args.get("path") or "").strip()
        if not rel:
            raise ValueError("upload_file requires 'path' or 'synthetic_png'")
        file_path = (ctx.paths.repo_root / rel).resolve()
        if not file_path.is_file() or not file_path.is_relative_to(ctx.paths.repo_root.resolve()):
            raise FileNotFoundError(f"Upload fixture not found inside repo: {rel!r}")
    ctx.page.set_input_files(selector, str(file_path))
    ctx.page.wait_for_timeout(int(args.get("wait_ms") or 250))


def _do_press_key(ctx: ActionContext, args: dict[str, Any]) -> None:
    key = str(args.get("key") or "").strip()
    if not key:
        raise ValueError("press_key requires 'key'")
    ctx.page.keyboard.press(key)
    ctx.page.wait_for_timeout(int(args.get("wait_ms") or 120))


def _do_wait(ctx: ActionContext, args: dict[str, Any]) -> None:
    ms = int(args.get("ms") or 200)
    ctx.page.wait_for_timeout(ms)


def _do_capture_screenshot(ctx: ActionContext, step: StepSpec, step_index: int) -> None:
    if not step.output:
        raise ValueError("capture_screenshot step requires 'output' path")
    name = step.name or f"step_{step_index}"
    if ctx.staging is not None:
        staged_output = ctx.staging.stage_path(step.output)
    else:
        staged_output = (ctx.paths.staging_dir / ctx.run_id / step.output).resolve()

    keep_hover = bool(step.args.get("keep_hover")) or ctx.keep_hover_next_capture
    ctx.keep_hover_next_capture = False

    meta = capture_step_screenshot(
        ctx.page,
        ctx.paths,
        ctx.scene,
        name=name,
        output_rel=step.output,
        staged_output=staged_output,
        annotations=step.annotations,
        selector=step.selector,
        clip=step.clip,
        full_page=step.full_page,
        keep_hover=keep_hover,
        timeout_ms=step.wait.timeout_ms if step.wait else 12000,
    )
    meta["alt"] = step.alt or ""
    meta["step_index"] = step_index
    ctx.staged_artifacts.append(meta)


def _do_restore_initial_state(ctx: ActionContext, _args: dict[str, Any]) -> None:
    page = ctx.page
    with contextlib.suppress(Exception):
        btn = page.locator("#btnClearHighlight")
        if btn.count() > 0 and btn.first.is_visible() and not btn.first.is_disabled():
            btn.first.click()
    _do_close_modal(ctx, {})
    with contextlib.suppress(Exception):
        if ctx.scene.cleanup.reset_storage:
            page.evaluate(
                "() => { try { localStorage.clear(); sessionStorage.clear(); } catch (_e) {} }"
            )


ACTION_REGISTRY: dict[str, Callable[[ActionContext, dict[str, Any]], None]] = {
    "start_backend": _do_start_backend,
    "connect_extension": _do_connect_extension,
    "open_panel": _do_open_panel,
    "open_demo_project": _do_load_demo_board,
    "load_demo_board": _do_load_demo_board,
    "sync_pcb_data": _do_sync_pcb_data,
    "switch_workspace": _do_switch_workspace,
    "switch_tab": _do_switch_tab,
    "expand_drawer": _do_expand_drawer,
    "open_modal": _do_open_modal,
    "close_modal": _do_close_modal,
    "select_rail": _do_select_rail,
    "fill_params": _do_fill_params,
    "set_checkbox": _do_set_checkbox,
    "run_primary_action": _do_run_primary_action,
    "run_solve": _do_run_primary_action,
    "expand_result_details": _do_expand_result_details,
    "inspect_item": _do_inspect_item,
    "view_risk_info": _do_view_risk_info,
    "canvas_interact": _do_canvas_interact,
    "click": _do_click,
    "upload_file": _do_upload_file,
    "press_key": _do_press_key,
    "wait": _do_wait,
    "restore_initial_state": _do_restore_initial_state,
}


def execute_step(ctx: ActionContext, step: StepSpec, step_index: int) -> dict[str, Any]:
    """Execute one declarative StepSpec, wait on its barriers, and log timing."""
    t_wall_start = time.monotonic()
    rel_start_s = (
        max(0.0, t_wall_start - ctx.video_start_monotonic)
        if ctx.video_start_monotonic
        else 0.0
    )
    since_resp_idx = len(ctx.http_responses)

    try:
        if step.action == "capture_screenshot":
            if step.wait is not None:
                wait_for_condition(ctx, step.wait, since_response_idx=since_resp_idx)
            _do_capture_screenshot(ctx, step, step_index)
        else:
            handler = ACTION_REGISTRY.get(step.action)
            if handler is None:
                raise KeyError(f"Unsupported pipeline action: {step.action!r}")
            handler(ctx, dict(step.args))
            if step.wait is not None:
                wait_for_condition(ctx, step.wait, since_response_idx=since_resp_idx)

        t_wall_end = time.monotonic()
        rel_end_s = (
            max(rel_start_s, t_wall_end - ctx.video_start_monotonic)
            if ctx.video_start_monotonic
            else 0.0
        )
        entry = {
            "step_index": step_index,
            "action": step.action,
            "name": step.name,
            "args": step.args,
            "output": step.output,
            "status": "ok",
            "duration_s": round(t_wall_end - t_wall_start, 3),
        }
        ctx.action_log.append(entry)
        ctx.step_timings.append(
            {"step_index": step_index, "start_s": rel_start_s, "end_s": rel_end_s}
        )
        return entry
    except Exception as exc:
        t_wall_end = time.monotonic()
        entry = {
            "step_index": step_index,
            "action": step.action,
            "name": step.name,
            "args": step.args,
            "output": step.output,
            "status": "error" if not step.optional else "skipped_optional",
            "error": str(exc),
            "duration_s": round(t_wall_end - t_wall_start, 3),
        }
        ctx.action_log.append(entry)
        if step.optional:
            return entry
        raise
