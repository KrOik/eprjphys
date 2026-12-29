"""Browser regressions for topology canvas interaction and dialog focus."""

import os
import runpy
from pathlib import Path

import pytest


def test_topology_canvas_gestures():
    pw = pytest.importorskip("playwright.sync_api")
    src = Path(__file__).resolve().parents[1] / "jlc-extension/iframe/src"
    with pw.sync_playwright() as driver:
        exe = os.getenv("CHROMIUM_PATH") or driver.chromium.executable_path
        if not Path(exe).exists():
            pytest.skip("Chromium unavailable")
        browser = driver.chromium.launch(executable_path=exe)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_content((src / "html/topology_workbench.html").read_text(encoding="utf8"))
        page.add_style_tag(path=src / "css/topology_workbench.css")
        page.add_style_tag(
            content="""
          .topo-panel { display:block; --fs-meta:12px; --font-ui:sans-serif }
          .topo-viewport { position:fixed; inset:0; width:800px; height:500px }
          #topoTools, #topoMessage { display:none }
        """
        )
        page.add_script_tag(
            content="""
          const $ = id => document.getElementById(id);
          const EpTelemetry = {recordCanvasInteraction(){}}, EpWatermark = {stampCanvasTile(){}};
          const events = [], canvas = $('topoGraphCanvas');
          let leftDrag = 'pan';
          const getCanvasControls = () => ({leftDrag});
        """
        )
        for name in ("styles", "blocks", "layout", "graph"):
            page.add_script_tag(path=src / f"js/topology_{name}.js")
        page.evaluate("""() => {
          const graph = TopologyGraph(canvas, hit => {
            events.push(hit?.box.n.refdes || 'clear');
            canvas.parentElement.style.width = '500px';
            graph.fit();
          }, hit => events.push('expand '+hit.box.n.refdes));
          $('topoHorizontal').checked = true;
          graph.layout([{refdes:'U1', kind:'mcu_soc', category_zh:'MCU', input_ports:[],
            output_ports:[], bidir_ports:[], power_ports:[]}], []);
        }""")
        page.wait_for_function("() => canvas.width===800", timeout=2000)
        mouse = page.mouse
        mouse.move(400, 250)
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => resolve()))")
        assert not errors
        assert page.is_visible("#topoHover")
        assert "U1" in page.inner_text("#topoHover")
        mouse.down()
        mouse.move(402, 251)
        assert page.evaluate("canvas.dataset.drag") is None
        mouse.up()
        assert page.evaluate("events") == ["U1"]
        # Allow the inspector resize to move U1 away from the original point.
        page.wait_for_function("() => canvas.width===500")
        mouse.down(click_count=2)
        mouse.up(click_count=2)
        assert page.evaluate("events") == ["U1", "expand U1"]
        for mode in ("pan", "none"):
            page.evaluate("mode => leftDrag = mode", mode)
            mouse.move(250, 250)
            mouse.down()
            mouse.move(300, 250)
            assert page.evaluate("canvas.dataset.drag") == ("pan" if mode == "pan" else "select")
            mouse.move(250, 250)
            mouse.up()
        assert page.evaluate("events") == ["U1", "expand U1"]
        mouse.click(250, 250)
        mouse.click(50, 200)
        assert page.evaluate("events.slice(-2)") == ["U1", "clear"]
        assert not page.is_visible("#topoHover")
        assert not errors
        browser.close()


@pytest.mark.parametrize("size", [(640, 480), (1280, 720)])
def test_topology_color_picker_contains_focus_and_restores_openers(size):
    pw = pytest.importorskip("playwright.sync_api")
    root = Path(__file__).resolve().parents[1]
    html = runpy.run_path(str(root / "jlc-extension/build_iframe.py"))["assemble"]()
    url = "http://eprjphys-topology.test/iframe/index.html"
    width, height = size

    def serve_panel(route):
        if route.request.url == url:
            route.fulfill(content_type="text/html; charset=utf-8", body=html)
        else:
            route.fulfill(json={}, status=200, headers={"Access-Control-Allow-Origin": "*"})

    with pw.sync_playwright() as driver:
        exe = os.getenv("CHROMIUM_PATH") or driver.chromium.executable_path
        if not Path(exe).exists():
            pytest.skip("Chromium unavailable")
        browser = driver.chromium.launch(executable_path=exe)
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            page.route("**/*", serve_panel)
            page.goto(url, wait_until="domcontentloaded")
            page.locator("#btnRailTopology").click()
            display = page.locator("#btnTopoDisplay")
            display.press("Enter")
            page.locator("#btnTopoStyles").press("Enter")
            page.locator('[data-rule-node="topo_lines"]').click()
            swatch = page.get_by_role("button", name="数据线条颜色")
            swatch.press("Enter")
            picker = page.get_by_role("dialog", name="选择颜色")
            literal = picker.get_by_role("textbox", name="十六进制颜色")
            pw.expect(literal).to_be_focused()

            stops = picker.locator("button:visible, input:visible")
            for key, start, end in (("Tab", -1, 0), ("Shift+Tab", 0, -1)):
                stops.nth(start).focus()
                page.keyboard.press(key)
                pw.expect(stops.nth(end)).to_be_focused()
                for _ in range(stops.count()):
                    page.keyboard.press(key)
                    assert picker.evaluate("el => el.contains(document.activeElement)")

            page.keyboard.press("Escape")
            pw.expect(picker).to_be_hidden()
            pw.expect(swatch).to_be_focused()
            pw.expect(swatch).to_have_attribute("aria-expanded", "false")
            page.keyboard.press("Escape")
            pw.expect(page.locator("#rulesModalBackdrop")).to_be_hidden()
            pw.expect(display).to_be_focused()
        finally:
            browser.close()
