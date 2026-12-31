"""Three-tier scene execution engine with session reuse, quality gates, and atomic commit."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import html
import http.server
import json
import os
import platform
import shutil
import socketserver
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import PipelinePaths, diagnostics, doctor, inventory, privacy, quality, staging
from .actions import ActionContext, execute_step
from .media_capture import build_scene_init_script
from .schema import (
    ManifestEntry,
    ManifestFile,
    SceneSpec,
    load_manifest_file,
    load_non_automatable,
    save_manifest_file,
)
from .video_pipeline import (
    CdpScreencastRecorder,
    has_playwright_ffmpeg,
    process_recorded_video,
)

try:
    from . import incremental as _incremental_mod
except ImportError:  # pragma: no cover - optional when M4 absent
    _incremental_mod = None


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class _IframeStaticServer:
    """Ephemeral localhost HTTP server serving compiled ``jlc-extension/iframe/index.html``."""

    def __init__(self, iframe_html_path: Path) -> None:
        if not iframe_html_path.is_file():
            raise FileNotFoundError(
                f"Missing compiled iframe bundle {iframe_html_path}; run `docs_media.py init`."
            )
        html_bytes = iframe_html_path.read_bytes()

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:
                path_only = self.path.split("?", 1)[0]
                if path_only in ("/", "/index.html", "/iframe/index.html"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(html_bytes)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(html_bytes)
                    return
                if path_only in ("/bundle/manifest.json", "/iframe/bundle/manifest.json"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                if path_only == "/favicon.ico":
                    self.send_response(204)
                    self.end_headers()
                    return
                self.send_response(404)
                self.end_headers()

        class _Threaded(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._server = _Threaded(("127.0.0.1", 0), _Handler)
        self.port = int(self._server.server_address[1])
        self.origin = f"http://127.0.0.1:{self.port}"
        self.iframe_url = f"{self.origin}/iframe/index.html"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._server.shutdown()
            self._server.server_close()


class Tier3CdpHostAdapter:
    """Adapter contract for Tier 3 real JLC EDA Pro host automation via CDP."""

    def __init__(
        self,
        *,
        cdp_url: str | None = None,
        remote_debugging_port: int | None = None,
    ) -> None:
        env_url = os.environ.get("EPRJPHYS_EDA_CDP_URL", "").strip()
        if cdp_url:
            self.cdp_url = cdp_url.strip()
        elif remote_debugging_port:
            self.cdp_url = f"http://127.0.0.1:{int(remote_debugging_port)}"
        elif env_url:
            self.cdp_url = env_url
        else:
            self.cdp_url = None

    def probe(self) -> dict[str, Any]:
        """Check whether a live JLC EDA Pro CDP host is reachable."""
        if not self.cdp_url:
            is_linux = platform.system().lower() == "linux"
            return {
                "available": False,
                "status": (
                    "SKIPPED_UNSUPPORTED_HOST_ON_LINUX"
                    if is_linux
                    else "SKIPPED_MISSING_HOST_CDP"
                ),
                "reason": (
                    "Headless Linux environment has no JLC EDA Pro desktop client (>=4.1.0) "
                    "or authenticated pro.lceda.cn/editor CDP session."
                    if is_linux
                    else "No Tier 3 CDP URL configured "
                    "(--remote-debugging-port or EPRJPHYS_EDA_CDP_URL)."
                ),
                "remediation": (
                    "Launch JLC EDA Pro / browser host on Windows with "
                    "`--remote-debugging-port=9222`, "
                    "set `EPRJPHYS_EDA_CDP_URL=http://127.0.0.1:9222`, "
                    "and run `docs_media.py run --tier tier3-host` with a disposable demo copy."
                ),
            }
        try:
            version_url = self.cdp_url.rstrip("/") + "/json/version"
            with urllib.request.urlopen(version_url, timeout=3.0) as resp:
                info = json.loads(resp.read().decode("utf-8"))
            return {
                "available": True,
                "status": "READY",
                "cdp_url": self.cdp_url,
                "browser": info.get("Browser", "JLC EDA Pro Host"),
            }
        except Exception as exc:
            return {
                "available": False,
                "status": "SKIPPED_UNREACHABLE_HOST_CDP",
                "reason": f"Tier 3 CDP endpoint {self.cdp_url} unreachable: {exc}",
                "remediation": (
                    "Ensure JLC EDA Pro is running with `--remote-debugging-port` enabled "
                    "and reachable at EPRJPHYS_EDA_CDP_URL."
                ),
            }


def _resolve_dot_path(obj: Any, dot_path: str) -> Any:
    cur = obj
    for part in dot_path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise KeyError(f"Fixture key {dot_path!r} not found at {part!r}")
    return cur


def _load_tier1_fixtures(paths: PipelinePaths) -> dict[str, Any]:
    fix_path = paths.tutorial_demo_dir / "tier1_fixtures.json"
    if not fix_path.is_file():
        return {}
    return json.loads(fix_path.read_text(encoding="utf-8"))


def _default_tier1_payloads(fixtures: dict[str, Any]) -> dict[str, Any]:
    engine = fixtures.get("engine", {}) if isinstance(fixtures, dict) else {}
    flt = fixtures.get("filter_esd", {}) if isinstance(fixtures, dict) else {}
    rules = fixtures.get("rules", {}) if isinstance(fixtures, dict) else {}
    return {
        "/health": engine.get(
            "health_ready",
            {
                "ok": True,
                "status": "ok",
                "service": "eprjphys-daemon",
                "protocol_version": 1,
                "lifecycle_state": "READY",
                "version": "0.4.42",
                "default_owner": "demo_engineer",
            },
        ),
        "/api/v1/jobs/list": engine.get("jobs_idle", {"ok": True, "jobs": [], "items": []}),
        "/api/v1/inspect": flt.get("inspect", {"ok": True, "rails": [], "layers": ["TopLayer"]}),
        "/api/v1/ci/manifest/read": rules.get("manifest_read", {"ok": True, "exists": False}),
        "/api/v1/metrics/catalog": {"ok": True, "metrics": {}, "rules": {}},
        "/api/v1/session/restore": {"ok": True, "found": False},
        "/api/v1/intent/load": {
            "ok": True,
            "source": "draft",
            "intent": {"rails": [], "devices": []},
        },
        "/api/v1/intent": {"ok": True, "source": "draft", "intent": {"rails": [], "devices": []}},
        "/api/v1/vcs/status": {"ok": True, "initialized": False},
        "/api/v1/board/scene": {
            "ok": True,
            "bbox_mm": [0.0, 0.0, 50.8, 30.48],
            "outline": [[0, 0], [50.8, 0], [50.8, 30.48], [0, 30.48], [0, 0]],
            "layers": ["TopLayer", "Inner1_GND", "Inner2_PWR", "BottomLayer"],
            "components": [],
            "traces": [],
            "pads": [],
            "vias": [],
            "pours": [],
        },
    }


def _resolve_override_spec(raw_val: Any, fixtures: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    if isinstance(raw_val, str) and raw_val.startswith("fixture:"):
        target = _resolve_dot_path(fixtures, raw_val[len("fixture:") :])
        raw_val = target
    if isinstance(raw_val, dict) and "abort" in raw_val:
        return -1, {"abort": str(raw_val["abort"])}
    if isinstance(raw_val, dict) and "status" in raw_val and "body" in raw_val:
        return int(raw_val["status"]), dict(raw_val["body"])
    if isinstance(raw_val, dict):
        return 200, raw_val
    return 200, {"ok": True, "value": raw_val}


def _install_route_handler(
    page: Any,
    *,
    tier: str,
    bridge_origin: str,
    fixtures: dict[str, Any],
    api_overrides: dict[str, Any],
) -> None:
    """Install deterministic route interception for Tier 1 or explicit overrides for Tier 2."""
    defaults = _default_tier1_payloads(fixtures) if tier == "tier1-fixture" else {}
    resolved_overrides: dict[str, tuple[int, dict[str, Any]]] = {}
    for route_key, val in api_overrides.items():
        norm_path = route_key if route_key.startswith("/") else f"/{route_key}"
        resolved_overrides[norm_path] = _resolve_override_spec(val, fixtures)

    if tier != "tier1-fixture" and not resolved_overrides:
        return

    cors_headers = {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Headers": "*",
        "Access-Control-Allow-Methods": "GET,POST,PUT,DELETE,OPTIONS",
        "Access-Control-Allow-Private-Network": "true",
    }

    def _handle(route: Any) -> None:
        req = route.request
        url = req.url
        if not url.startswith(bridge_origin):
            route.continue_()
            return
        path_only = url[len(bridge_origin) :].split("?", 1)[0]

        if req.method == "OPTIONS":
            if tier == "tier1-fixture" or path_only in resolved_overrides:
                route.fulfill(status=204, headers=cors_headers, body="")
                return
            route.continue_()
            return

        if path_only in resolved_overrides:
            status_code, payload = resolved_overrides[path_only]
            if status_code == -1 and isinstance(payload, dict) and "abort" in payload:
                route.abort(str(payload["abort"]))
                return
            route.fulfill(
                status=status_code,
                content_type="application/json; charset=utf-8",
                headers=cors_headers,
                body=json.dumps(payload, ensure_ascii=False),
            )
            return

        if tier == "tier1-fixture":
            if path_only in defaults:
                status_code, payload = _resolve_override_spec(defaults[path_only], fixtures)
            elif path_only.startswith("/api/v1/lifecycle/"):
                status_code, payload = 200, {
                    "ok": True,
                    "instance_id": "tier1-fixture",
                    "lifecycle_state": "READY",
                    "ownership": "manual",
                    "jobs": {"running": 0, "queued": 0},
                }
            elif path_only.startswith(("/api/v1/telemetry/", "/api/v1/ota/")):
                status_code, payload = 200, {"ok": True, "enabled": False, "catalogs": {}}
            else:
                status_code, payload = 200, {"ok": True}

            route.fulfill(
                status=status_code,
                content_type="application/json; charset=utf-8",
                headers=cors_headers,
                body=json.dumps(payload, ensure_ascii=False),
            )
            return

        route.continue_()

    page.route(f"{bridge_origin}/**", _handle)


def _extract_dom_texts(page: Any) -> list[str]:
    """Extract visible DOM and SVG text nodes for privacy leak scanning."""
    with contextlib.suppress(Exception):
        texts = page.evaluate(
            """() => {
                const out = [];
                const bodyText = document.body ? (document.body.innerText || '') : '';
                if (bodyText.trim()) out.push(bodyText);
                const sel = 'svg text, svg tspan, [title], input, select';
                for (const el of document.querySelectorAll(sel)) {
                    const txt = (el.textContent || el.value || '').trim();
                    if (txt) out.push(txt);
                }
                return out;
            }"""
        )
        if isinstance(texts, list):
            return [str(t) for t in texts if t]
    return []


def _capture_state_diff(page: Any, scene: SceneSpec) -> dict[str, Any]:
    """Capture DOM visibility/text snapshot for failure diagnostics."""
    with contextlib.suppress(Exception):
        return page.evaluate(
            """(exp) => {
                const vis = (sel) => {
                    const els = Array.from(document.querySelectorAll(sel));
                    return els.some((el) => {
                        const cs = getComputedStyle(el);
                        const r = el.getBoundingClientRect();
                        return (
                            !el.hidden && cs.display !== 'none' &&
                            cs.visibility !== 'hidden' && r.width > 0 && r.height > 0
                        );
                    });
                };
                const res = { url: location.href, visible: {}, hidden: {}, text: {} };
                for (const s of (exp.visible_selectors || [])) res.visible[s] = vis(s);
                for (const s of (exp.hidden_selectors || [])) res.hidden[s] = vis(s);
                for (const s of Object.keys(exp.text_assertions || {})) {
                    const el = document.querySelector(s);
                    res.text[s] = el ? (el.innerText || el.textContent || '').slice(0, 120) : null;
                }
                return res;
            }""",
            scene.expected_ui_state.model_dump(mode="json"),
        )
    return {}


def _load_or_init_manifest(paths: PipelinePaths) -> ManifestFile:
    if paths.manifest_path.is_file():
        return load_manifest_file(paths.manifest_path)
    return ManifestFile(generated_at=datetime.now(tz=UTC).isoformat(), entries={})


def _compute_input_signature(scene: SceneSpec, module: str, paths: PipelinePaths) -> str:
    if _incremental_mod is not None and hasattr(_incremental_mod, "compute_scene_input_signature"):
        return str(_incremental_mod.compute_scene_input_signature(scene, module, paths))
    payload = json.dumps(scene.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _is_scene_unchanged(
    scene: SceneSpec,
    module: str,
    paths: PipelinePaths,
    manifest: ManifestFile,
) -> bool:
    if _incremental_mod is not None and hasattr(_incremental_mod, "is_scene_unchanged"):
        return bool(_incremental_mod.is_scene_unchanged(scene, module, paths, manifest))
    sig = _compute_input_signature(scene, module, paths)
    assets = scene.declared_assets()
    if not assets:
        return False
    for asset_rel in assets:
        entry = manifest.entries.get(asset_rel)
        dest = (paths.repo_root / asset_rel).resolve()
        if entry is None or entry.input_signature != sig or not dest.is_file():
            return False
        if _sha256_file(dest) != entry.sha256:
            return False
    return True


def _clear_scene_from_last_failed(paths: PipelinePaths, scene_id: str) -> None:
    if not paths.last_failed_path.is_file():
        return
    with contextlib.suppress(Exception):
        data = json.loads(paths.last_failed_path.read_text(encoding="utf-8"))
        ids = data.get("failed_scene_ids")
        if isinstance(ids, list) and scene_id in ids:
            data["failed_scene_ids"] = [x for x in ids if x != scene_id]
            diag = data.get("diagnostics")
            if isinstance(diag, dict):
                diag.pop(scene_id, None)
            paths.last_failed_path.write_text(
                json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
                newline="\n",
            )


def _execute_single_scene(
    *,
    scene: SceneSpec,
    module: str,
    paths: PipelinePaths,
    run_id: str,
    browser: Any,
    iframe_url: str,
    bridge_origin: str,
    fixtures: dict[str, Any],
    tx: staging.StagingTransaction,
    manifest: ManifestFile,
    check_only: bool,
    solver_version: str | None,
    scene_timeout_s: float,
) -> dict[str, Any]:
    t0 = time.monotonic()
    video_enabled = bool(scene.video and scene.video.enabled)
    video_tmp_dir = (paths.cache_dir / run_id / f"vid_raw_{scene.id}").resolve()
    trace_tmp_path = (paths.cache_dir / run_id / f"trace_{scene.id}.zip").resolve()
    scene_cache_dir = (paths.cache_dir / run_id / f"boards_{scene.id}").resolve()
    scene_cache_dir.mkdir(parents=True, exist_ok=True)

    ctx_kwargs: dict[str, Any] = {
        "viewport": {"width": scene.viewport.width, "height": scene.viewport.height},
        "device_scale_factor": float(scene.viewport.dpr),
    }
    use_pw_video = video_enabled and has_playwright_ffmpeg()
    if use_pw_video:
        video_tmp_dir.mkdir(parents=True, exist_ok=True)
        ctx_kwargs["record_video_dir"] = str(video_tmp_dir)
        ctx_kwargs["record_video_size"] = {
            "width": scene.viewport.width,
            "height": scene.viewport.height,
        }

    context = browser.new_context(**ctx_kwargs)
    context.add_init_script(
        build_scene_init_script(
            scene,
            bridge_origin=bridge_origin,
            simulated_host=scene.simulated_host,
        )
    )
    with contextlib.suppress(Exception):
        context.tracing.start(screenshots=True, snapshots=True)

    page = context.new_page()
    page.set_default_timeout(15000)

    page_errors: list[str] = []
    console_errors: list[str] = []
    http_errors: list[str] = []
    req_ids: dict[Any, int] = {}
    next_req_seq = 0

    ctx = ActionContext(
        page=page,
        scene=scene,
        paths=paths,
        run_id=run_id,
        cache_dir=scene_cache_dir,
        iframe_url=iframe_url,
        bridge_origin=bridge_origin,
        tier=scene.tier,
        staging=tx,
        simulated_host=scene.simulated_host,
        video_enabled=video_enabled,
        video_start_monotonic=time.monotonic() if video_enabled else 0.0,
    )

    def _on_request(req: Any) -> None:
        nonlocal next_req_seq
        if req.url.startswith(bridge_origin) and "/api/v1/" in req.url:
            next_req_seq += 1
            req_ids[req] = next_req_seq
            ctx.in_flight_requests.add(next_req_seq)

    def _on_request_done(req: Any) -> None:
        rid = req_ids.pop(req, None)
        if rid is not None:
            ctx.in_flight_requests.discard(rid)

    def _on_response(resp: Any) -> None:
        if resp.url.startswith(bridge_origin):
            ctx.http_responses.append({"url": resp.url, "status": resp.status})
            override_suffixes = tuple(scene.api_overrides.keys())
            if resp.status >= 400 and not (
                scene.tier == "tier1-fixture"
                and resp.url.split("?", 1)[0].endswith(override_suffixes)
            ):
                http_errors.append(f"{resp.status} {resp.url}")
        elif resp.status >= 400 and "/favicon.ico" not in resp.url:
            http_errors.append(f"{resp.status} {resp.url}")

    page.on("pageerror", lambda err: page_errors.append(str(err)))
    page.on(
        "console",
        lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
    )
    page.on("request", _on_request)
    page.on("requestfinished", _on_request_done)
    page.on("requestfailed", _on_request_done)
    page.on("response", _on_response)

    _install_route_handler(
        page,
        tier=scene.tier,
        bridge_origin=bridge_origin,
        fixtures=fixtures,
        api_overrides=scene.api_overrides,
    )

    quality_reports: list[dict[str, Any]] = []
    warnings: list[str] = []
    video_handle = page.video if use_pw_video else None
    cdp_recorder: CdpScreencastRecorder | None = None
    if video_enabled and not use_pw_video and scene.video is not None:
        cdp_recorder = CdpScreencastRecorder(
            page,
            video_tmp_dir / "cdp_frames",
            fps=scene.video.fps,
        )
        cdp_recorder.start()
    pre_close_diag_png = scene_cache_dir / "pre_close_failure.png"
    trace_saved = False

    def _finalize_trace_for_failure() -> Path | None:
        nonlocal trace_saved
        if trace_saved:
            return trace_tmp_path if trace_tmp_path.is_file() else None
        trace_saved = True
        with contextlib.suppress(Exception):
            trace_tmp_path.parent.mkdir(parents=True, exist_ok=True)
            context.tracing.stop(path=str(trace_tmp_path))
            if trace_tmp_path.is_file():
                return trace_tmp_path
        return None

    try:
        # 1. Execute all declarative steps within timeout budget
        for idx, step in enumerate(scene.steps):
            if time.monotonic() - t0 > scene_timeout_s:
                raise TimeoutError(
                    f"Scene {scene.id!r} exceeded timeout budget "
                    f"of {scene_timeout_s:.1f}s at step {idx}"
                )
            execute_step(ctx, step, idx)
            if cdp_recorder is not None:
                cdp_recorder.capture_waypoint()

        # 2. Live DOM quality gate
        dom_rep = quality.check_dom_quality(
            page,
            scene.expected_ui_state,
            console_errors=console_errors,
            page_errors=page_errors,
            http_errors=http_errors,
            zero_console_errors=scene.success_criteria.zero_console_errors,
            zero_page_errors=scene.success_criteria.zero_page_errors,
            zero_http_4xx_5xx=scene.success_criteria.zero_http_4xx_5xx,
        )
        quality_reports.append({"kind": "dom", **dom_rep.to_dict()})
        if not dom_rep.ok:
            raise AssertionError(f"DOM quality gate failed: {'; '.join(dom_rep.errors)}")

        # 3. Live DOM + SVG privacy scan
        dom_texts = _extract_dom_texts(page)
        dom_privacy = privacy.scan_dom_snapshot(dom_texts, source=f"dom:{scene.id}")
        if dom_privacy:
            raise AssertionError(
                "Privacy violation in rendered DOM/SVG: "
                + "; ".join(f"{f.rule}:{f.snippet}" for f in dom_privacy[:5])
            )

        # 4. Backend solve status check (Tier 2)
        if (
            scene.success_criteria.backend_solve_status
            and scene.tier != "tier1-fixture"
            and ctx.backend_solve_status is not None
            and ctx.backend_solve_status != scene.success_criteria.backend_solve_status
        ):
            raise AssertionError(
                f"Backend solve status {ctx.backend_solve_status!r} != expected "
                f"{scene.success_criteria.backend_solve_status!r}"
            )

        # 5. Cleanup if requested (only after screenshots/DOM checks if no video, or keep snapshot)
        raw_video_path: Path | None = None
        if video_enabled:
            with contextlib.suppress(Exception):
                page.screenshot(path=str(pre_close_diag_png))
            if cdp_recorder is not None:
                raw_video_path = cdp_recorder.stop()

        # Close page & context cleanly (required to flush Playwright video recording to disk)
        if not trace_saved:
            with contextlib.suppress(Exception):
                context.tracing.stop()
        with contextlib.suppress(Exception):
            page.close()
        with contextlib.suppress(Exception):
            context.close()
        page = None  # page is closed now

        # 6. Post-process video if enabled
        if video_enabled and scene.video is not None:
            if raw_video_path is None and video_handle is not None:
                raw_video_path = Path(video_handle.path())
            if raw_video_path is None:
                raise RuntimeError("Video recording produced no raw video file")
            staging_map: dict[str, Path] = {
                "poster": tx.stage_path(scene.video.poster_output),
            }
            for fmt in scene.video.formats:
                staging_map[fmt] = tx.stage_path(f"{scene.video.output_base}.{fmt}")

            vid_res = process_recorded_video(
                raw_video_path,
                scene.video,
                ctx.step_timings,
                staging_map,
                browser=browser,
                max_video_bytes=scene.success_criteria.max_video_bytes,
                work_dir=scene_cache_dir / "video_work",
            )
            warnings.extend(vid_res.get("warnings") or [])

            poster_path = Path(vid_res["poster"]["path"])
            ctx.staged_artifacts.append(
                {
                    "kind": "poster",
                    "name": f"{scene.video.id}_poster",
                    "output_rel": scene.video.poster_output,
                    "staged_path": str(poster_path),
                    "alt": scene.video.caption or scene.title,
                }
            )
            for fmt, meta in (vid_res.get("outputs") or {}).items():
                ctx.staged_artifacts.append(
                    {
                        "kind": "video",
                        "format": fmt,
                        "name": f"{scene.video.id}_{fmt}",
                        "output_rel": f"{scene.video.output_base}.{fmt}",
                        "staged_path": meta["path"],
                        "width": meta.get("width", 0),
                        "height": meta.get("height", 0),
                        "bytes": meta.get("bytes", 0),
                        "duration_s": meta.get("duration_s"),
                        "fps": meta.get("fps"),
                        "alt": scene.video.caption or scene.title,
                    }
                )

            if scene.video.caption:
                cap_privacy = privacy.scan_text(
                    scene.video.caption,
                    source=f"caption:{scene.id}",
                    check_forbidden_docs=False,
                )
                if cap_privacy:
                    raise AssertionError(
                        f"Privacy violation in video caption: {cap_privacy[0].to_dict()}"
                    )

        # 7. Staged image & video quality + privacy checks
        commit_pairs: list[tuple[Path, str]] = []
        visual_diffs: dict[str, Any] = {}
        for art in ctx.staged_artifacts:
            staged_p = Path(art["staged_path"])
            rel_out = art["output_rel"]
            kind = art["kind"]

            if art.get("alt"):
                alt_priv = privacy.scan_text(
                    str(art["alt"]), source=f"alt:{rel_out}", check_forbidden_docs=False
                )
                if alt_priv:
                    raise AssertionError(
                        f"Privacy violation in alt text for {rel_out}: {alt_priv[0].to_dict()}"
                    )

            if kind in ("image", "poster"):
                png_priv = privacy.scan_png(staged_p)
                if png_priv:
                    raise AssertionError(
                        f"Privacy violation in PNG metadata {rel_out}: {png_priv[0].to_dict()}"
                    )
                baseline_p = (paths.repo_root / rel_out).resolve()
                img_rep = quality.check_image_quality(
                    staged_p,
                    max_bytes=scene.success_criteria.max_image_bytes,
                    min_sharpness=scene.success_criteria.min_sharpness,
                    baseline_path=baseline_p if baseline_p.is_file() else None,
                )
                quality_reports.append({"kind": kind, "output_rel": rel_out, **img_rep.to_dict()})
                if img_rep.metrics.get("visual_diff"):
                    visual_diffs[rel_out] = img_rep.metrics["visual_diff"]
                if not img_rep.ok:
                    raise AssertionError(
                        f"Image quality gate failed for {rel_out}: {'; '.join(img_rep.errors)}"
                    )
                art["width"] = img_rep.metrics.get("width", art.get("width", 0))
                art["height"] = img_rep.metrics.get("height", art.get("height", 0))
                art["bytes"] = img_rep.metrics.get("size_bytes", staged_p.stat().st_size)

            elif kind == "video":
                assert scene.video is not None
                vid_rep = quality.check_video_quality(
                    staged_p,
                    min_duration_s=scene.video.min_duration_s,
                    max_duration_s=scene.video.max_duration_s,
                    min_fps=12.0,
                    max_fps=24.0,
                    max_bytes=scene.success_criteria.max_video_bytes,
                )
                quality_reports.append(
                    {"kind": "video", "output_rel": rel_out, **vid_rep.to_dict()}
                )
                if not vid_rep.ok:
                    raise AssertionError(
                        f"Video quality gate failed for {rel_out}: {'; '.join(vid_rep.errors)}"
                    )
                art["width"] = vid_rep.metrics.get("width", art.get("width", 0))
                art["height"] = vid_rep.metrics.get("height", art.get("height", 0))
                art["bytes"] = vid_rep.metrics.get("size_bytes", staged_p.stat().st_size)
                art["duration_s"] = vid_rep.metrics.get("duration_s", art.get("duration_s"))
                art["fps"] = vid_rep.metrics.get("fps", art.get("fps"))

            # Preserve protected assets on mixed-tier pages!
            existing_entry = manifest.entries.get(rel_out)
            if existing_entry is not None and existing_entry.protected:
                warnings.append(f"Skipped commit for protected asset {rel_out}")
                continue

            commit_pairs.append((staged_p, rel_out))

        # Check data_source privacy
        ds_priv = privacy.scan_text(scene.data_source, source=f"data_source:{scene.id}")
        if ds_priv:
            raise AssertionError(f"Privacy violation in data_source: {ds_priv[0].to_dict()}")

        input_sig = _compute_input_signature(scene, module, paths)
        timestamp = datetime.now(tz=UTC).isoformat()

        if check_only:
            commit_results = [
                {
                    "dest_rel_path": rel_out,
                    "status": "checked_only",
                    "sha256": _sha256_file(sp),
                    "bytes": sp.stat().st_size,
                }
                for sp, rel_out in commit_pairs
            ]
            status_str = "passed_check"
        else:
            commit_results = tx.commit_scene_assets(commit_pairs)
            for art in ctx.staged_artifacts:
                rel_out = art["output_rel"]
                existing_entry = manifest.entries.get(rel_out)
                if existing_entry is not None and existing_entry.protected:
                    continue
                staged_p = Path(art["staged_path"])
                dest_p = (paths.repo_root / rel_out).resolve()
                sha_hex = _sha256_file(dest_p if dest_p.is_file() else staged_p)
                manifest.entries[rel_out] = ManifestEntry(
                    asset_path=rel_out,
                    scene_id=scene.id,
                    doc_pages=list(scene.doc_pages),
                    tier=scene.tier,
                    data_source=scene.data_source,
                    simulated_host=scene.simulated_host,
                    solver_version=solver_version if scene.tier == "tier2-backend" else None,
                    board_sha256=ctx.board_sha256,
                    sha256=sha_hex,
                    input_signature=input_sig,
                    width=int(art.get("width") or 0),
                    height=int(art.get("height") or 0),
                    bytes=int(art.get("bytes") or staged_p.stat().st_size),
                    duration_s=art.get("duration_s"),
                    fps=art.get("fps"),
                    protected=False,
                    timestamp=timestamp,
                    kind=art["kind"],
                )
            _clear_scene_from_last_failed(paths, scene.id)
            status_str = "passed"

        return {
            "scene_id": scene.id,
            "module": module,
            "tier": scene.tier,
            "data_source": scene.data_source,
            "status": status_str,
            "duration_s": round(time.monotonic() - t0, 3),
            "action_log": ctx.action_log,
            "commit_results": commit_results,
            "quality_reports": quality_reports,
            "visual_diffs": visual_diffs,
            "warnings": warnings,
            "artifacts": [
                {
                    "kind": a["kind"],
                    "output_rel": a["output_rel"],
                    "staged_path": a["staged_path"],
                    "width": a.get("width", 0),
                    "height": a.get("height", 0),
                    "bytes": a.get("bytes", 0),
                    "alt": a.get("alt", ""),
                }
                for a in ctx.staged_artifacts
            ],
        }

    except Exception as exc:
        state_diff = _capture_state_diff(page, scene) if page is not None else {}
        trace_path = _finalize_trace_for_failure()
        if cdp_recorder is not None:
            with contextlib.suppress(Exception):
                cdp_recorder.stop()
        bundle_dir = diagnostics.write_failure_bundle(
            paths,
            run_id,
            scene.id,
            page=page,
            action_log=ctx.action_log,
            console_errors=console_errors,
            page_errors=page_errors,
            http_errors=http_errors,
            state_diff=state_diff,
            trace_path=trace_path,
            error_message=str(exc),
        )
        if page is None and pre_close_diag_png.is_file():
            with contextlib.suppress(OSError):
                shutil.copyfile(pre_close_diag_png, bundle_dir / "failure.png")
        with contextlib.suppress(Exception):
            if page is not None:
                page.close()
        with contextlib.suppress(Exception):
            context.close()
        return {
            "scene_id": scene.id,
            "module": module,
            "tier": scene.tier,
            "data_source": scene.data_source,
            "status": "failed",
            "duration_s": round(time.monotonic() - t0, 3),
            "error": str(exc),
            "diagnostics_dir": str(bundle_dir),
            "action_log": ctx.action_log,
            "quality_reports": quality_reports,
            "warnings": warnings,
        }
    finally:
        for tmp_dir in ctx.temp_cleanup_dirs:
            with contextlib.suppress(OSError):
                if tmp_dir.exists():
                    shutil.rmtree(tmp_dir, ignore_errors=True)


def _write_reports(paths: PipelinePaths, summary: dict[str, Any]) -> None:
    paths.reports_dir.mkdir(parents=True, exist_ok=True)
    summary_path = paths.reports_dir / "run_summary.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )

    md_lines = [
        f"# EprjPhys Tutorial Pipeline Run Report (`{summary['run_id']}`)",
        "",
        f"- **Timestamp**: `{summary['timestamp']}`",
        f"- **Mode**: "
        f"`{'check-only (staging)' if summary['check_only'] else 'execute-and-commit'}`",
        f"- **Selected**: {summary['counts']['selected']} | "
        f"**Passed**: {summary['counts']['passed']} | "
        f"**Skipped (Unchanged)**: {summary['counts']['skipped_unchanged']} | "
        f"**Skipped (Host)**: {summary['counts']['skipped_host']} | "
        f"**Failed**: {summary['counts']['failed']}",
        "",
        "## Scene Outcomes",
        "",
        "| Scene ID | Module | Tier | Status | Duration | Outputs / Notes |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for item in summary["scenes"]:
        sid = item["scene_id"]
        mod = item["module"]
        tier = item["tier"]
        st = item["status"]
        dur = f"{item.get('duration_s', 0):.2f}s"
        note = ""
        if st == "failed":
            note = f"Error: {item.get('error', '')[:100]}"
        elif st.startswith("SKIPPED_"):
            note = item.get("reason", "")[:100]
        elif item.get("commit_results"):
            statuses = [
                f"{Path(r['dest_rel_path']).name}:{r['status']}" for r in item["commit_results"]
            ]
            note = ", ".join(statuses)
        md_lines.append(f"| `{sid}` | `{mod}` | `{tier}` | `{st}` | {dur} | {note} |")

    (paths.reports_dir / "change_report.md").write_text(
        "\n".join(md_lines) + "\n", encoding="utf-8", newline="\n"
    )

    # Self-contained HTML preview gallery (no external URLs)
    cards: list[str] = []
    for item in summary["scenes"]:
        badge_color = (
            "#22c55e"
            if item["status"] in ("passed", "passed_check")
            else ("#ef4444" if item["status"] == "failed" else "#f59e0b")
        )
        media_html = ""
        for art in item.get("artifacts", []):
            rel = art["output_rel"]
            src_path = (
                Path(art["staged_path"]) if summary["check_only"] else (paths.repo_root / rel)
            )
            if art["kind"] in ("image", "poster") and src_path.is_file():
                dims_str = f"{art.get('width', 0)}×{art.get('height', 0)}, {art.get('bytes', 0)} B"
                media_html += (
                    "<div style='margin-top:8px'>"
                    "<div style='font-size:12px;color:#94a3b8'>"
                    f"{html.escape(rel)} ({dims_str})</div>"
                    f"<img src='{html.escape(src_path.resolve().as_uri())}' "
                    "style='max-width:100%;border-radius:6px;border:1px solid #334155'/></div>"
                )
        cards.append(
            "<div style='background:#0f172a;border:1px solid #1e293b;"
            "border-radius:10px;padding:14px;margin-bottom:14px'>"
            "<div style='display:flex;gap:10px;align-items:center'>"
            f"<strong style='color:#f8fafc'>{html.escape(item['scene_id'])}</strong>"
            f"<span style='background:{badge_color};color:#020617;padding:2px 8px;"
            "border-radius:999px;font-size:12px;font-weight:600'>"
            f"{html.escape(item['status'])}</span>"
            "<span style='color:#94a3b8;font-size:12px'>"
            f"{html.escape(item['tier'])} · {html.escape(item['data_source'])}</span>"
            "</div>"
            f"{media_html}</div>"
        )
    preview_html = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>EprjPhys Tutorial Pipeline Preview</title></head>"
        "<body style='background:#020617;color:#e2e8f0;font-family:system-ui,sans-serif;"
        "padding:24px;max-width:1280px;margin:0 auto'>"
        f"<h1>EprjPhys Tutorial Pipeline Preview ({html.escape(summary['run_id'])})</h1>"
        + "".join(cards)
        + "</body></html>"
    )
    (paths.reports_dir / "preview.html").write_text(preview_html, encoding="utf-8", newline="\n")


def _path_has_privacy_leak(path: Path) -> bool:
    resolved = path.resolve()
    return bool(
        privacy.scan_text(
            resolved.as_posix(),
            source="path_check",
            check_forbidden_docs=False,
        )
        or privacy.scan_text(
            str(resolved),
            source="path_check_native",
            check_forbidden_docs=False,
        )
    )


def resolve_non_pii_temp_dir(
    paths: PipelinePaths, run_id: str, purpose: str
) -> tuple[Path, Path | None]:
    """Return a clean non-PII directory for *purpose* and optional temp root to clean up."""
    candidate = (paths.cache_dir / run_id / purpose).resolve()
    if (
        not _path_has_privacy_leak(paths.repo_root)
        and not _path_has_privacy_leak(paths.cache_dir)
        and not _path_has_privacy_leak(candidate)
    ):
        return candidate, None

    candidates: list[Path] = []
    if os.name == "nt":
        prog_data = os.environ.get("PROGRAMDATA", "").strip()
        if prog_data:
            candidates.append(Path(prog_data) / "eprjphys_tmp")
        anchor = paths.repo_root.resolve().anchor
        if anchor:
            candidates.append(Path(anchor) / "eprjphys_tmp")
    else:
        candidates.extend([Path("/tmp"), Path("/var/tmp")])

    sys_tmp = Path(tempfile.gettempdir())
    if sys_tmp not in candidates:
        candidates.append(sys_tmp)

    for cand in candidates:
        if os.name != "nt":
            if not cand.is_dir() or not os.access(cand, os.W_OK | os.X_OK):
                continue
            fallback_root = (cand / f"eprjphys_{run_id}").resolve()
        else:
            if not str(cand):
                continue
            fallback_root = cand / f"eprjphys_{run_id}"
            if fallback_root.exists():
                fallback_root = fallback_root.resolve()
        target = fallback_root / purpose
        if not _path_has_privacy_leak(fallback_root) and not _path_has_privacy_leak(target):
            return target, fallback_root

    raise RuntimeError(f"Unable to resolve a non-PII temporary directory for {purpose!r}")


def seed_protected_manifest_entries(paths: PipelinePaths, manifest: ManifestFile) -> None:
    """Seed protected tier3-host and reference-static entries into *manifest*."""
    if not paths.non_automatable_path.is_file():
        return
    non_auto = load_non_automatable(paths.non_automatable_path)
    now_iso = datetime.now(tz=UTC).isoformat()

    for entry in non_auto.entries:
        if entry.category not in ("tier3-host", "reference-static"):
            continue
        if not entry.protected:
            continue
        data_source = (
            "jlc_eda_pro:host_capture:protected"
            if entry.category == "tier3-host"
            else "reference_static:external_benchmark"
        )
        doc_pages = [entry.doc_page] if entry.doc_page else []
        for asset_rel in entry.assets:
            existing = manifest.entries.get(asset_rel)
            if existing is not None and existing.protected:
                continue
            asset_path = (paths.repo_root / asset_rel).resolve()
            if not asset_path.is_file():
                continue
            width = 0
            height = 0
            suffix = asset_path.suffix.lower()
            if suffix == ".png":
                with contextlib.suppress(Exception):
                    png_info = privacy.parse_png_info(asset_path)
                    width = int(png_info.get("width") or 0)
                    height = int(png_info.get("height") or 0)
            kind = "video" if suffix in (".webm", ".mp4", ".gif") else "image"
            manifest.entries[asset_rel] = ManifestEntry(
                asset_path=asset_rel,
                scene_id=None,
                doc_pages=doc_pages,
                tier=entry.category,
                data_source=data_source,
                simulated_host=False,
                sha256=_sha256_file(asset_path),
                width=width,
                height=height,
                bytes=asset_path.stat().st_size,
                protected=True,
                timestamp=now_iso,
                kind=kind,
            )


def run_scenes(
    paths: PipelinePaths,
    scenes: Sequence[SceneSpec] | None = None,
    *,
    scene_to_module: dict[str, str] | None = None,
    check_only: bool = False,
    changed: bool = False,
    base_ref: str | None = None,
    force: bool = False,
    tier_filter: str | None = None,
    cdp_url: str | None = None,
    remote_debugging_port: int | None = None,
    write_reports: bool = True,
    update_manifest: bool = True,
    scene_timeout_s: float = 120.0,
) -> dict[str, Any]:
    """Execute selected tutorial scenes with session reuse, quality/privacy gates, and staging."""
    rep = inventory.build_inventory(paths)
    inferred_mod_map: dict[str, str] = {}
    for sf in rep.scene_files:
        for s in sf.scenes:
            inferred_mod_map[s.id] = sf.module
    mod_map = dict(inferred_mod_map)
    if scene_to_module:
        mod_map.update(scene_to_module)

    selected = list(scenes) if scenes is not None else list(rep.all_scenes)
    if tier_filter:
        selected = [s for s in selected if s.tier == tier_filter]

    if (
        changed
        and not force
        and _incremental_mod is not None
        and hasattr(_incremental_mod, "resolve_changed_scenes")
    ):
        changed_ids = set(_incremental_mod.resolve_changed_scenes(paths, base_ref=base_ref))
        selected = [s for s in selected if s.id in changed_ids]

    run_id = datetime.now(tz=UTC).strftime("run_%Y%m%d_%H%M%S_%f")
    manifest = _load_or_init_manifest(paths)
    seed_protected_manifest_entries(paths, manifest)
    tx = staging.StagingTransaction(paths, run_id)

    results: list[dict[str, Any]] = []
    to_execute: list[SceneSpec] = []

    tier3_adapter = Tier3CdpHostAdapter(
        cdp_url=cdp_url, remote_debugging_port=remote_debugging_port
    )
    tier3_probe = tier3_adapter.probe() if any(s.tier == "tier3-host" for s in selected) else None

    for scene in selected:
        module = mod_map.get(scene.id, "unknown")
        if scene.tier == "tier3-host" and tier3_probe and not tier3_probe["available"]:
            results.append(
                {
                    "scene_id": scene.id,
                    "module": module,
                    "tier": scene.tier,
                    "data_source": scene.data_source,
                    "status": tier3_probe["status"],
                    "reason": tier3_probe["reason"],
                    "remediation": tier3_probe["remediation"],
                    "duration_s": 0.0,
                }
            )
            continue
        if changed and not force and _is_scene_unchanged(scene, module, paths, manifest):
            results.append(
                {
                    "scene_id": scene.id,
                    "module": module,
                    "tier": scene.tier,
                    "data_source": scene.data_source,
                    "status": "skipped_unchanged",
                    "duration_s": 0.0,
                }
            )
            continue
        to_execute.append(scene)

    needs_bridge = any(s.tier == "tier2-backend" for s in to_execute)
    needs_browser = len(to_execute) > 0

    # Resolve FFmpeg/FFprobe before mutating any environment variables.
    ffmpeg_bin, ffprobe_bin = doctor.find_ffmpeg_binaries()
    prev_env: dict[str, str | None] = {
        "EPRJPHYS_WORKSPACES_DIR": os.environ.get("EPRJPHYS_WORKSPACES_DIR"),
        "EPRJPHYS_FFMPEG_BIN": os.environ.get("EPRJPHYS_FFMPEG_BIN"),
        "EPRJPHYS_FFPROBE_BIN": os.environ.get("EPRJPHYS_FFPROBE_BIN"),
    }
    fallback_temp_roots: list[Path] = []

    iframe_srv: _IframeStaticServer | None = None
    bridge_srv: Any | None = None
    solver_version: str | None = None

    try:
        if ffmpeg_bin and not os.environ.get("EPRJPHYS_FFMPEG_BIN", "").strip():
            os.environ["EPRJPHYS_FFMPEG_BIN"] = ffmpeg_bin
        if ffprobe_bin and not os.environ.get("EPRJPHYS_FFPROBE_BIN", "").strip():
            os.environ["EPRJPHYS_FFPROBE_BIN"] = ffprobe_bin

        if needs_browser:
            if not paths.iframe_html_path.is_file():
                doctor.run_init(paths)
            iframe_srv = _IframeStaticServer(paths.iframe_html_path)

        if needs_bridge:
            from eprjphys import __version__
            from eprjphys.server.http_bridge import create_bridge_server

            ws_dir, fallback_ws_root = resolve_non_pii_temp_dir(paths, run_id, "workspaces")
            if fallback_ws_root is not None and fallback_ws_root not in fallback_temp_roots:
                fallback_temp_roots.append(fallback_ws_root)
            ws_dir.mkdir(parents=True, exist_ok=True)
            os.environ["EPRJPHYS_WORKSPACES_DIR"] = str(ws_dir)

            bridge_cache_dir, fallback_bridge_root = resolve_non_pii_temp_dir(
                paths, run_id, "bridge_cache"
            )
            if fallback_bridge_root is not None and fallback_bridge_root not in fallback_temp_roots:
                fallback_temp_roots.append(fallback_bridge_root)
            bridge_cache_dir.mkdir(parents=True, exist_ok=True)
            bridge_srv = create_bridge_server(
                host="127.0.0.1",
                port=0,
                quiet=True,
                cache_dir=bridge_cache_dir,
            )
            bridge_srv.daemon_threads = True
            bridge_port = int(bridge_srv.server_address[1])
            bridge_origin = f"http://127.0.0.1:{bridge_port}"
            t_bridge = threading.Thread(target=bridge_srv.serve_forever, daemon=True)
            t_bridge.start()
            solver_version = str(__version__)
        else:
            bridge_origin = "http://127.0.0.1:49621"

        if needs_browser:
            from playwright.sync_api import sync_playwright

            chrome_exe = doctor._find_chrome_executable()
            launch_kwargs: dict[str, Any] = {
                "headless": True,
                "args": ["--no-sandbox", "--disable-gpu"],
            }
            if chrome_exe:
                launch_kwargs["executable_path"] = chrome_exe

            with sync_playwright() as pw:
                browser = pw.chromium.launch(**launch_kwargs)
                try:
                    assert iframe_srv is not None
                    for scene in to_execute:
                        module = mod_map.get(scene.id, "unknown")
                        res = _execute_single_scene(
                            scene=scene,
                            module=module,
                            paths=paths,
                            run_id=run_id,
                            browser=browser,
                            iframe_url=iframe_srv.iframe_url,
                            bridge_origin=bridge_origin,
                            fixtures=_load_tier1_fixtures(paths),
                            tx=tx,
                            manifest=manifest,
                            check_only=check_only,
                            solver_version=solver_version,
                            scene_timeout_s=max(
                                scene_timeout_s,
                                150.0 if (scene.video and scene.video.enabled) else scene_timeout_s,
                            ),
                        )
                        results.append(res)
                finally:
                    with contextlib.suppress(Exception):
                        browser.close()
    finally:
        if bridge_srv is not None:
            with contextlib.suppress(Exception):
                bridge_srv.shutdown()
                bridge_srv.server_close()
        if iframe_srv is not None:
            iframe_srv.close()
        for env_key, old_val in prev_env.items():
            if old_val is None:
                os.environ.pop(env_key, None)
            else:
                os.environ[env_key] = old_val
        if not check_only:
            # Clean staging after commit; keep staged assets in check-only mode for preview.
            tx.cleanup()
        with contextlib.suppress(OSError):
            run_cache = paths.cache_dir / run_id
            if run_cache.exists():
                shutil.rmtree(run_cache, ignore_errors=True)
        for fallback_root in fallback_temp_roots:
            with contextlib.suppress(OSError):
                if fallback_root.exists():
                    shutil.rmtree(fallback_root, ignore_errors=True)

    passed_count = sum(1 for r in results if r["status"] in ("passed", "passed_check"))
    failed_count = sum(1 for r in results if r["status"] == "failed")
    skipped_unchanged = sum(1 for r in results if r["status"] == "skipped_unchanged")
    skipped_host = sum(1 for r in results if str(r["status"]).startswith("SKIPPED_"))

    if not check_only and update_manifest and passed_count > 0:
        seed_protected_manifest_entries(paths, manifest)
        manifest.generated_at = datetime.now(tz=UTC).isoformat()
        save_manifest_file(paths.manifest_path, manifest)

    summary = {
        "ok": failed_count == 0,
        "run_id": run_id,
        "timestamp": datetime.now(tz=UTC).isoformat(),
        "check_only": check_only,
        "counts": {
            "selected": len(selected),
            "executed": len(to_execute),
            "passed": passed_count,
            "skipped_unchanged": skipped_unchanged,
            "skipped_host": skipped_host,
            "failed": failed_count,
        },
        "scenes": results,
    }
    if write_reports:
        _write_reports(paths, summary)
    return summary


def execute_cli_run(args: argparse.Namespace, paths: PipelinePaths) -> int:
    """CLI entrypoint called by ``scripts/docs_pipeline/cli.py`` for ``docs_media.py run``."""
    rep = inventory.build_inventory(paths)
    scenes = list(rep.all_scenes)
    scene_to_module: dict[str, str] = {}
    for sf in rep.scene_files:
        for s in sf.scenes:
            scene_to_module[s.id] = sf.module

    if getattr(args, "retry_failed", False):
        if paths.last_failed_path.is_file():
            failed_data = json.loads(paths.last_failed_path.read_text(encoding="utf-8"))
            failed_ids = set(failed_data.get("failed_scene_ids") or [])
            scenes = [s for s in scenes if s.id in failed_ids]
        else:
            scenes = []

    if getattr(args, "module", None):
        mods = set(args.module)
        scenes = [s for s in scenes if scene_to_module.get(s.id) in mods]

    if getattr(args, "doc", None):
        doc_filters = set(args.doc)
        scenes = [
            s
            for s in scenes
            if (s.chapter and s.chapter in doc_filters)
            or any(any(f in dp for f in doc_filters) for dp in s.doc_pages)
        ]

    if getattr(args, "scene", None):
        wanted = set(args.scene)
        scenes = [s for s in scenes if s.id in wanted]

    summary = run_scenes(
        paths,
        scenes,
        scene_to_module=scene_to_module,
        check_only=bool(getattr(args, "check", False)),
        changed=bool(getattr(args, "changed", False)),
        base_ref=getattr(args, "base", None),
        force=bool(getattr(args, "all", False)) and not bool(getattr(args, "changed", False)),
        tier_filter=getattr(args, "tier", None),
        cdp_url=getattr(args, "cdp_url", None),
        remote_debugging_port=getattr(args, "remote_debugging_port", None),
    )

    if getattr(args, "json", False):
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        c = summary["counts"]
        print(
            f"Pipeline Run ({'OK' if summary['ok'] else 'FAILED'}): "
            f"selected={c['selected']} passed={c['passed']} "
            f"unchanged={c['skipped_unchanged']} host_skipped={c['skipped_host']} "
            f"failed={c['failed']}"
        )
        for item in summary["scenes"]:
            dur = item.get("duration_s", 0)
            line = f"  - [{item['status']}] {item['scene_id']} ({item['tier']}, {dur:.2f}s)"
            if item.get("error"):
                line += f" :: {item['error']}"
            elif item.get("reason"):
                line += f" :: {item['reason']}"
            print(line)

    return 0 if summary["ok"] else 1
