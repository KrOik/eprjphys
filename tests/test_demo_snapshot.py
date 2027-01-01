"""Tests for precomputed offline demo snapshots, extension preview mode, and web showcase modal."""

from __future__ import annotations

import functools
import http.server
import json
import os
import re
import socketserver
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT_PATH = REPO_ROOT / "src" / "eprjphys" / "demo" / "demo_snapshot.json"
BUILD_SNAPSHOT_SCRIPT = REPO_ROOT / "scripts" / "build_demo_snapshot.py"
IFRAME_HTML = REPO_ROOT / "jlc-extension" / "iframe" / "index.html"
BUILD_IFRAME_SCRIPT = REPO_ROOT / "jlc-extension" / "build_iframe.py"


def _ensure_iframe_built() -> None:
    if not IFRAME_HTML.exists():
        subprocess.run(
            [sys.executable, str(BUILD_IFRAME_SCRIPT)],
            cwd=str(REPO_ROOT),
            check=True,
        )


def test_demo_snapshot_schema_and_compactness() -> None:
    assert SNAPSHOT_PATH.exists(), "Precomputed demo_snapshot.json must exist"
    raw = SNAPSHOT_PATH.read_bytes()
    assert len(raw) < 1_500_000, f"Snapshot too large: {len(raw)} bytes"

    data = json.loads(raw.decode("utf-8"))
    assert data["schema_version"] == 1
    assert data["default_rail"] == "3V3"
    assert set(data["rails"]) == {"3V3", "+5V"}

    inspect_data = data["inspect"]
    assert inspect_data.get("filename")
    assert isinstance(inspect_data.get("rails"), list) and len(inspect_data["rails"]) >= 2
    assert isinstance(inspect_data.get("board_summary"), dict)
    assert "host_perf_profile" not in (inspect_data.get("board_summary") or {})

    scene = data["scene"]
    assert isinstance(scene.get("bbox_mm"), list) and len(scene["bbox_mm"]) == 4
    assert isinstance(scene.get("layers"), list) and len(scene["layers"]) >= 2
    assert isinstance(scene.get("counts"), dict) and scene["counts"].get("pads", 0) > 0

    analyses = data["analyses"]
    for rail in ("3V3", "+5V"):
        analysis = analyses[rail]
        assert analysis.get("summary"), f"Missing summary for {rail}"
        assert isinstance(analysis.get("hotspots"), list) and len(analysis["hotspots"]) > 0
        heatmaps = analysis.get("heatmaps")
        assert isinstance(heatmaps, list) and len(heatmaps) >= 2
        for hm in heatmaps:
            assert isinstance(hm.get("drop_mv"), list) and len(hm["drop_mv"]) > 0
            assert isinstance(hm.get("j_a_mm2"), list) and len(hm["j_a_mm2"]) > 0
            assert isinstance(hm.get("temp_c"), list) and len(hm["temp_c"]) > 0


def test_demo_snapshot_generator_check_is_deterministic() -> None:
    proc = subprocess.run(
        [sys.executable, str(BUILD_SNAPSHOT_SCRIPT), "--check"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"Snapshot --check failed:\n{proc.stdout}\n{proc.stderr}"


def test_built_iframe_embeds_snapshot_without_external_urls() -> None:
    _ensure_iframe_built()
    html = IFRAME_HTML.read_text(encoding="utf-8")
    assert "const BUILT_IN_DEMO_SNAPSHOT =" in html
    assert '"default_rail":"3V3"' in html
    assert "offline-demo-stm32f103" not in html
    assert "立创地阔星" not in html
    assert "GPL-3.0" not in html
    assert not re.search(
        r"""<(?:script|link)\b[^>]*(?:src|href)=["']https?://""",
        html,
        re.IGNORECASE,
    ), "Built iframe must remain self-contained with zero external script/link URLs"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        # Plain HTTP server shim for Vite's `?worker` import in scene/main.js.
        if self.path.startswith("/scene/stage.js?worker"):
            body = (
                b"export default class StubWorker {"
                b" postMessage() {} terminate() {} addEventListener() {} }\n"
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


class _ReusableTCPServer(socketserver.TCPServer):
    allow_reuse_address = True


def _start_static_server(root: Path) -> tuple[_ReusableTCPServer, int]:
    handler = functools.partial(_QuietHandler, directory=str(root))
    server = _ReusableTCPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    return server, port


def _launch_chromium(pw):
    chrome_path = Path("/usr/bin/google-chrome")
    kwargs = {"headless": True, "args": ["--no-sandbox", "--disable-gpu"]}
    if chrome_path.exists():
        kwargs["executable_path"] = str(chrome_path)
    return pw.chromium.launch(**kwargs)


@pytest.mark.browser
def test_extension_offline_demo_e2e_and_upgrade() -> None:
    playwright = pytest.importorskip("playwright.sync_api")
    _ensure_iframe_built()
    server, port = _start_static_server(REPO_ROOT)
    snapshot = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    capture = os.environ.get("EPRJPHYS_CAPTURE_SCREENSHOTS") == "1"

    try:
        with playwright.sync_playwright() as pw:
            browser = _launch_chromium(pw)
            context = browser.new_context(viewport={"width": 1280, "height": 820})
            page = context.new_page()
            page_errors: list[str] = []
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))

            bridge_requests: list[str] = []
            live_bridge_online = {"enabled": False}

            def handle_bridge(route) -> None:
                url = route.request.url
                cors = {
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Headers": "*",
                    "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
                }
                if route.request.method == "OPTIONS":
                    route.fulfill(status=204, headers=cors)
                    return
                bridge_requests.append(url)
                if not live_bridge_online["enabled"]:
                    route.abort("connectionrefused")
                    return
                if "/health" in url or "/api/v1/lifecycle/" in url:
                    route.fulfill(
                        status=200,
                        headers=cors,
                        content_type="application/json",
                        body=json.dumps({
                            "ok": True,
                            "status": "ok",
                            "service": "eprjphys-daemon",
                            "protocol_version": 1,
                            "version": "9.9.9",
                            "api_version": 1,
                            "instance_id": "test-daemon-1",
                            "jobs": {"running": 0, "queued": 0},
                        }),
                    )
                elif (
                    "/api/v1/board/load-demo" in url
                    or "/api/v1/inspect" in url
                    or "/api/v1/demo" in url
                ):
                    route.fulfill(
                        status=200,
                        headers=cors,
                        content_type="application/json",
                        body=json.dumps(snapshot["inspect"]),
                    )
                elif "/api/v1/board/scene" in url or "/api/v1/scene" in url:
                    route.fulfill(
                        status=200,
                        headers=cors,
                        content_type="application/json",
                        body=json.dumps(snapshot["scene"]),
                    )
                elif "/api/v1/analyze" in url:
                    payload = {}
                    try:
                        payload = json.loads(route.request.post_data or "{}")
                    except Exception:
                        payload = {}
                    net = payload.get("net") or "3V3"
                    resp = snapshot["analyses"].get(net) or snapshot["analyses"]["3V3"]
                    route.fulfill(
                        status=200,
                        headers=cors,
                        content_type="application/json",
                        body=json.dumps(resp),
                    )
                else:
                    route.fulfill(
                        status=200,
                        headers=cors,
                        content_type="application/json",
                        body=json.dumps({"ok": True}),
                    )

            page.route("http://127.0.0.1:49620/**", handle_bridge)
            page.goto(
                f"http://127.0.0.1:{port}/jlc-extension/iframe/index.html",
                wait_until="domcontentloaded",
            )
            page.wait_for_selector("#btnPhyGuideDemo", timeout=10000)

            # Confirm demo button stays enabled even while disconnected.
            page.wait_for_function(
                "() => { const b = document.getElementById('btnPhyGuideDemo');"
                " return Boolean(b && !b.disabled); }",
                timeout=10000,
            )

            before_clicks = len(bridge_requests)
            page.click("#btnPhyGuideDemo")
            page.wait_for_selector("#ctxOfflineDemoBadge:not([hidden])", timeout=10000)
            badge_text = page.locator("#ctxOfflineDemoBadge").inner_text()
            assert "演示预览模式" in badge_text
            assert "离线快照" in badge_text

            # Verify canvas rendered non-empty pixels.
            non_zero_pixels = page.evaluate(
                """() => {
                    const c = document.getElementById('heatmapCanvas');
                    if (!c || c.width === 0 || c.height === 0) return 0;
                    const ctx = c.getContext('2d');
                    const data = ctx.getImageData(0, 0, c.width, c.height).data;
                    let nonBg = 0;
                    for (let i = 0; i < data.length; i += 4) {
                        if (data[i] !== data[0] || data[i+1] !== data[1] || data[i+2] !== data[2]) {
                            nonBg++;
                        }
                    }
                    return nonBg;
                }"""
            )
            assert non_zero_pixels > 500, f"Expected rendered PCB pixels, got {non_zero_pixels}"

            # Verify locked parameter card is rendered in offline preview mode.
            page.wait_for_selector("#phyOfflineLockCard", timeout=5000)

            # Dismiss first-run spotlight guide if it overlaps layer controls.
            skip_btn = page.locator(".eds-spotlight-card button:has-text('跳过')")
            if skip_btn.count() > 0 and skip_btn.first.is_visible():
                skip_btn.first.click()
                page.wait_for_timeout(100)

            if capture:
                page.screenshot(path="/tmp/extension_offline_demo.png")

            # Switch rails, layer, and mode via real DOM controls with zero bridge calls.
            rail_sel = page.locator("#railSelect")
            if rail_sel.count() > 0 and rail_sel.is_visible():
                rail_sel.select_option("+5V")
                page.wait_for_timeout(120)
                assert rail_sel.input_value() == "+5V"
                rail_sel.select_option("3V3")
                page.wait_for_timeout(120)
                assert rail_sel.input_value() == "3V3"

            layer_btns = page.locator("#layerTabs button")
            assert layer_btns.count() >= 2
            layer_btns.nth(1).click()
            page.wait_for_timeout(150)

            mode_btns = page.locator("[data-mode]")
            if mode_btns.count() >= 2:
                mode_btns.nth(0).click()
                page.wait_for_timeout(100)
                mode_btns.nth(1).click()
                page.wait_for_timeout(100)

            # Verify zero solver/board API calls were triggered by offline demo interactions.
            api_calls = [u for u in bridge_requests[before_clicks:] if "/api/v1/" in u]
            assert not api_calls, f"Offline demo should make zero /api/v1/ calls, got {api_calls}"

            # Clicking Connect Local Engine CTA opens EngineController drawer (#engineDrawer[open]).
            page.click("#btnOfflineDemoConnect")
            page.wait_for_selector("dialog#engineDrawer[open]", timeout=5000)

            # Bring local engine online and click Retry -> seamless live upgrade.
            live_bridge_online["enabled"] = True
            page.click("#engineRetry")
            page.wait_for_function(
                "() => document.getElementById('ctxOfflineDemoBadge')?.hidden === true",
                timeout=10000,
            )

            assert not page_errors, f"Unexpected page errors: {page_errors}"
            browser.close()
    finally:
        server.shutdown()


@pytest.mark.browser
def test_showcase_interactive_demo_modal_e2e() -> None:
    playwright = pytest.importorskip("playwright.sync_api")
    server, port = _start_static_server(REPO_ROOT)
    capture = os.environ.get("EPRJPHYS_CAPTURE_SCREENSHOTS") == "1"

    try:
        with playwright.sync_playwright() as pw:
            browser = _launch_chromium(pw)
            context = browser.new_context(viewport={"width": 1280, "height": 820})
            page = context.new_page()
            page_errors: list[str] = []
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))

            page.goto(f"http://127.0.0.1:{port}/scene/index.html", wait_until="domcontentloaded")
            # Confirm existing 5-slide carousel and screenshot viewer dialog remain intact.
            assert page.locator(".slide").count() == 5
            assert page.locator("dialog#viewer").count() == 1
            page.wait_for_selector("#btnInteractiveDemo", timeout=10000)

            page.click("#btnInteractiveDemo")
            page.wait_for_selector("dialog#demoViewer[open]", timeout=10000)
            page.wait_for_selector("#demoRailTabs button", timeout=10000)
            page.wait_for_selector("#demoHotspotList .demo-hotspot-item", timeout=10000)

            # Verify canvas rendered non-empty pixels.
            non_zero_pixels = page.evaluate(
                """() => {
                    const c = document.getElementById('demoPcbCanvas');
                    if (!c || c.width === 0 || c.height === 0) return 0;
                    const ctx = c.getContext('2d');
                    const data = ctx.getImageData(0, 0, c.width, c.height).data;
                    let nonBg = 0;
                    for (let i = 0; i < data.length; i += 4) {
                        if (data[i] !== data[0] || data[i+1] !== data[1] || data[i+2] !== data[2]) {
                            nonBg++;
                        }
                    }
                    return nonBg;
                }"""
            )
            assert non_zero_pixels > 500, (
                f"Expected rendered showcase PCB pixels, got {non_zero_pixels}"
            )

            if capture:
                page.screenshot(path="/tmp/showcase_interactive_demo.png")

            # Switch rail, layer, mode (temp_c -> drop_mv), hover canvas, click hotspot.
            rail_5v = page.locator('#demoRailTabs button[data-demo-rail="+5V"]')
            rail_5v.click()
            page.wait_for_timeout(120)
            assert rail_5v.get_attribute("aria-pressed") == "true"

            page.locator('#demoLayerTabs button').nth(1).click()
            page.wait_for_timeout(120)

            page.locator('#demoModeTabs button[data-demo-mode="drop_mv"]').click()
            page.wait_for_timeout(120)
            assert "mV" in page.locator("#demoLegendMax").inner_text()

            canvas_box = page.locator("#demoPcbCanvas").bounding_box()
            assert canvas_box is not None
            page.mouse.move(
                canvas_box["x"] + canvas_box["width"] * 0.5,
                canvas_box["y"] + canvas_box["height"] * 0.5,
            )
            page.wait_for_timeout(100)
            assert "X:" in page.locator("#demoCoordReadout").inner_text()

            page.locator("#demoHotspotList .demo-hotspot-item").first.click()
            page.wait_for_timeout(100)

            assert not page_errors, f"Unexpected page errors: {page_errors}"
            browser.close()
    finally:
        server.shutdown()
