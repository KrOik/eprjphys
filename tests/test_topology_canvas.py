"""Browser regressions for topology canvas interaction and dialog focus."""

import os
import runpy
import statistics
from pathlib import Path

import pytest


def _launch_topology_harness(page, src, *, width=1000, height=640, extra_css=""):
    page.set_content((src / "html/topology_workbench.html").read_text(encoding="utf8"))
    page.add_style_tag(path=src / "css/topology_workbench.css")
    page.add_style_tag(
        content=f"""
          :root {{
            --bg-canvas:#f8fafc; --bg-header:#e2e8f0; --bg-recessed:#ffffff;
            --border-control-hi:#94a3b8; --border-seam:#cbd5e1;
            --text-primary:#0f172a; --text-secondary:#475569; --text-muted:#64748b;
            --accent-fg:#2563eb; --accent-subtle:rgba(37,99,235,0.16);
            --int-selected-bg:#dbeafe;
            --series-1:#2563eb; --series-2:#ea580c; --series-3:#16a34a;
            --series-4:#d97706; --series-5:#9333ea; --series-6:#0891b2;
            --fs-meta:11px; --font-ui:sans-serif;
          }}
          :root[data-theme="dark"] {{
            --bg-canvas:#0f172a; --bg-header:#1e293b; --bg-recessed:#111827;
            --border-control-hi:#475569; --border-seam:#1e293b;
            --text-primary:#f1f5f9; --text-secondary:#94a3b8; --text-muted:#64748b;
            --accent-fg:#38bdf8; --accent-subtle:rgba(56,189,248,0.18);
            --int-selected-bg:#1e3a5f;
          }}
          .topo-panel {{ display:block; }}
          .topo-viewport {{ position:fixed; inset:0; width:{width}px; height:{height}px }}
          #topoTools, #topoMessage {{ display:none }}
          #topoMap {{ position:absolute; right:12px; bottom:12px; width:200px; height:130px }}
          {extra_css}
        """
    )
    page.add_script_tag(
        content="""
          const $ = id => document.getElementById(id);
          const EpTelemetry = {recordCanvasInteraction(){}}, EpWatermark = {stampCanvasTile(){}};
          const canvas = $('topoGraphCanvas');
          const getCanvasControls = () => ({leftDrag:'pan'});
        """
    )
    for name in ("styles", "blocks", "layout", "graph"):
        page.add_script_tag(path=src / f"js/topology_{name}.js")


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
        page.add_style_tag(content="""
          .topo-panel { display:block; --fs-meta:12px; --font-ui:sans-serif }
          .topo-viewport { position:fixed; inset:0; width:800px; height:500px }
          #topoTools, #topoMessage { display:none }
        """)
        page.add_script_tag(content="""
          const $ = id => document.getElementById(id);
          const EpTelemetry = {recordCanvasInteraction(){}}, EpWatermark = {stampCanvasTile(){}};
          const events = [], canvas = $('topoGraphCanvas');
          let leftDrag = 'pan';
          const getCanvasControls = () => ({leftDrag});
        """)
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


def test_topology_render_caches_and_pan_zoom_benchmark():
    """Pan/zoom across 20 frames avoids getComputedStyle, minimap redraws, and port recompute."""
    pw = pytest.importorskip("playwright.sync_api")
    src = Path(__file__).resolve().parents[1] / "jlc-extension/iframe/src"
    with pw.sync_playwright() as driver:
        exe = os.getenv("CHROMIUM_PATH") or driver.chromium.executable_path
        if not Path(exe).exists():
            pytest.skip("Chromium unavailable")
        browser = driver.chromium.launch(executable_path=exe)
        try:
            page = browser.new_page(viewport={"width": 1200, "height": 760})
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            _launch_topology_harness(page, src, width=1200, height=760)
            result = page.evaluate(
                """async () => {
                  $('topoMap').hidden = false;
                  $('topoHorizontal').checked = true;
                  $('topoBlocks').checked = false;
                  const nodes = [];
                  for (let i = 0; i < 150; i++) {
                    nodes.push({
                      refdes: 'U' + (i + 1),
                      kind: i % 5 === 0 ? 'mcu_soc'
                        : i % 3 === 0 ? 'power_converter' : 'transceiver_ic',
                      category_zh: i % 5 === 0 ? '微控制器' : '接口芯片',
                      model: 'PART_LONG_MODEL_NAME_SERIES_' + (i + 1000),
                      input_ports: [{
                        pin_number: '1', pin_name: 'IN1', net: 'NET_IN_' + i, direction: 'input',
                      }],
                      output_ports: [{
                        pin_number: '2', pin_name: 'OUT1', net: 'NET_OUT_' + i, direction: 'output',
                      }],
                      bidir_ports: [{
                        pin_number: '3', pin_name: 'IO1', net: 'NET_IO_' + i, direction: 'bidir',
                      }],
                      power_ports: [{
                        pin_number: '4', pin_name: 'VDD', net: '+3V3', direction: 'power_in',
                      }],
                    });
                  }
                  const edges = [];
                  for (let i = 0; i < 300; i++) {
                    const s = i % 149;
                    const t = (s + 1 + (i % 7)) % 150;
                    if (s === t) continue;
                    edges.push({
                      edge_id: 'E' + i,
                      source_ref: nodes[s].refdes,
                      target_ref: nodes[t].refdes,
                      domain: i % 3 === 0 ? 'power' : i % 3 === 1 ? 'data' : 'clock',
                      label: 'LONG_SIGNAL_BUS_LABEL_CH_' + i,
                      nets: ['NET_SIG_' + i],
                      pin_pairs: [{
                        source_pin: '2', source_net: 'NET_OUT_' + s,
                        target_pin: '1', target_net: 'NET_IN_' + t,
                      }],
                      component_counts: {series: i % 2, shunt: i % 3},
                    });
                  }
                  const graph = TopologyGraph(canvas, () => {}, () => {});
                  graph.setTopology({nodes, edges, net_directory: {}});
                  graph.layout(nodes, edges);
                  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                  // Zoom to 100% so visible boxes render ports and warm the port column cache.
                  $('btnTopoReset').click();
                  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));

                  let gcsCalls = 0, miniStrokes = 0, offscreenStrokes = 0;
                  let miniDrawImages = 0, portColumnCalls = 0;
                  const portColumnBoxes = new Set();
                  const origGcs = window.getComputedStyle;
                  window.getComputedStyle = function(...args) {
                    gcsCalls++;
                    return origGcs.apply(this, args);
                  };
                  const mini = $('topoMap').getContext('2d');
                  const mainCtx = canvas.getContext('2d');
                  const origProtoStroke = CanvasRenderingContext2D.prototype.stroke;
                  CanvasRenderingContext2D.prototype.stroke = function(...args) {
                    if (this === mini) miniStrokes++;
                    else if (this !== mainCtx) offscreenStrokes++;
                    return origProtoStroke.apply(this, args);
                  };
                  const origDrawImage = mini.drawImage;
                  mini.drawImage = function(...args) {
                    miniDrawImages++;
                    return origDrawImage.apply(this, args);
                  };
                  const origPortCols = window.topologyPortColumns;
                  window.topologyPortColumns = function(box, ...rest) {
                    portColumnCalls++;
                    portColumnBoxes.add(box);
                    return origPortCols.call(this, box, ...rest);
                  };

                  const origRaf = window.requestAnimationFrame;
                  const durations = [];
                  window.requestAnimationFrame = function(cb) {
                    return origRaf(ts => {
                      const t0 = performance.now();
                      cb(ts);
                      durations.push(performance.now() - t0);
                    });
                  };

                  // 10 consecutive pan frames (same zoom -> warm text & port caches)
                  // followed by 10 consecutive wheel zoom frames.
                  canvas.dispatchEvent(new PointerEvent('pointerdown', {
                    button: 0, pointerId: 1, clientX: 600, clientY: 380, bubbles: true,
                  }));
                  for (let i = 1; i <= 10; i++) {
                    canvas.dispatchEvent(new PointerEvent('pointermove', {
                      button: 0, pointerId: 1, clientX: 600 + i * 8, clientY: 380 + i * 3,
                      bubbles: true,
                    }));
                    await new Promise(r => origRaf(() => origRaf(r)));
                  }
                  canvas.dispatchEvent(new PointerEvent('pointerup', {
                    button: 0, pointerId: 1, clientX: 680, clientY: 410, bubbles: true,
                  }));

                  for (let i = 0; i < 10; i++) {
                    canvas.dispatchEvent(new WheelEvent('wheel', {
                      deltaY: i % 2 ? 18 : -18, clientX: 600, clientY: 380,
                      bubbles: true, cancelable: true,
                    }));
                    await new Promise(r => origRaf(() => origRaf(r)));
                  }
                  return {
                    frames: durations.length,
                    durations,
                    gcsCalls,
                    miniStrokes,
                    offscreenStrokes,
                    miniDrawImages,
                    portColumnCalls,
                    uniquePortColumnBoxes: portColumnBoxes.size,
                  };
                }"""
            )
            assert not errors
            assert result["frames"] == 20
            assert result["gcsCalls"] == 0
            assert result["miniStrokes"] == 0
            assert result["offscreenStrokes"] == 0
            assert result["miniDrawImages"] == 20
            # Every newly-visible box is computed at most once and never recomputed across frames.
            assert result["portColumnCalls"] == result["uniquePortColumnBoxes"]
            assert statistics.median(result["durations"]) < 50.0
        finally:
            browser.close()


def test_topology_cache_invalidation_theme_style_resize_and_highlight():
    """Theme, style, viewport resize, minimap toggle, and highlight invalidate affected caches."""
    pw = pytest.importorskip("playwright.sync_api")
    src = Path(__file__).resolve().parents[1] / "jlc-extension/iframe/src"
    with pw.sync_playwright() as driver:
        exe = os.getenv("CHROMIUM_PATH") or driver.chromium.executable_path
        if not Path(exe).exists():
            pytest.skip("Chromium unavailable")
        browser = driver.chromium.launch(executable_path=exe)
        try:
            page = browser.new_page(viewport={"width": 900, "height": 560})
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            _launch_topology_harness(page, src, width=800, height=500)
            result = page.evaluate(
                """async () => {
                  $('topoMap').hidden = false;
                  $('topoHorizontal').checked = true;
                  $('topoBlocks').checked = false;
                  const nodes = [
                    {
                      refdes: 'U1', kind: 'mcu_soc', category_zh: '微控制器', model: 'MCU-A',
                      input_ports: [],
                      output_ports: [{pin_number: '1', pin_name: 'TX', net: 'UART_TX'}],
                      bidir_ports: [], power_ports: [],
                    },
                    {
                      refdes: 'U2', kind: 'transceiver_ic', category_zh: '接口芯片', model: 'PHY-B',
                      input_ports: [{pin_number: '1', pin_name: 'RX', net: 'UART_TX'}],
                      output_ports: [], bidir_ports: [], power_ports: [],
                    },
                  ];
                  const edges = [{
                    edge_id: 'E1', source_ref: 'U1', target_ref: 'U2', domain: 'data',
                    label: 'UART', nets: ['UART_TX'],
                    pin_pairs: [{
                      source_pin: '1', source_net: 'UART_TX',
                      target_pin: '1', target_net: 'UART_TX',
                    }],
                    component_counts: {series: 0, shunt: 0},
                  }];
                  const graph = TopologyGraph(canvas, () => {}, () => {});
                  graph.setTopology({nodes, edges, net_directory: {}});
                  graph.layout(nodes, edges);
                  graph.highlight(['U1'], ['E1']);
                  const nextFrames = () => new Promise(r =>
                    requestAnimationFrame(() => requestAnimationFrame(r)));
                  await nextFrames();

                  const mainCtx = canvas.getContext('2d');
                  const mini = $('topoMap').getContext('2d');
                  const bgPixel = () => Array.from(mainCtx.getImageData(2, 2, 1, 1).data);
                  const miniPixels = () => Array.from(mini.getImageData(0, 0, 200, 130).data);

                  let gcsCalls = 0, offscreenStrokes = 0, portColumnCalls = 0;
                  const origGcs = window.getComputedStyle;
                  window.getComputedStyle = function(...args) {
                    gcsCalls++;
                    return origGcs.apply(this, args);
                  };
                  const origProtoStroke = CanvasRenderingContext2D.prototype.stroke;
                  CanvasRenderingContext2D.prototype.stroke = function(...args) {
                    if (this !== mainCtx && this !== mini) offscreenStrokes++;
                    return origProtoStroke.apply(this, args);
                  };
                  const origPortCols = window.topologyPortColumns;
                  window.topologyPortColumns = function(...args) {
                    portColumnCalls++;
                    return origPortCols.apply(this, args);
                  };

                  // 1. Theme switch -> invalidates palette + minimap buffer
                  const lightBg = bgPixel();
                  document.documentElement.dataset.theme = 'dark';
                  await nextFrames();
                  const darkBg = bgPixel();
                  const afterTheme = {gcsCalls, offscreenStrokes};

                  // 2. TopologyStyles.current.selection edit -> invalidates minimap buffer
                  const miniBeforeStyle = miniPixels();
                  TopologyStyles.current.selection = '#FF00AA';
                  graph.requestDraw();
                  await nextFrames();
                  const miniAfterStyle = miniPixels();
                  const afterStyle = {offscreenStrokes};

                  // 3. highlight() -> invalidates minimap buffer and portColumns cache
                  const strokesBeforeHighlight = offscreenStrokes;
                  const portsBeforeHighlight = portColumnCalls;
                  graph.highlight(['U2'], ['E1']);
                  await nextFrames();
                  const afterHighlight = {
                    offscreenDelta: offscreenStrokes - strokesBeforeHighlight,
                    portsDelta: portColumnCalls - portsBeforeHighlight,
                  };

                  // 4. Viewport resize -> updates canvas dimensions via ResizeObserver
                  canvas.parentElement.style.width = '640px';
                  canvas.parentElement.style.height = '420px';
                  await nextFrames();
                  await nextFrames();
                  const resizedDims = {w: canvas.width, h: canvas.height};

                  // 5. Minimap hide/show -> invalidates and rebuilds minimap buffer
                  const strokesBeforeToggle = offscreenStrokes;
                  $('topoMap').hidden = true;
                  graph.requestDraw();
                  await nextFrames();
                  $('topoMap').hidden = false;
                  graph.requestDraw();
                  await nextFrames();
                  const afterMapToggle = offscreenStrokes - strokesBeforeToggle;

                  const arraysDiffer = (a, b) => a.some((v, i) => v !== b[i]);
                  return {
                    lightBg,
                    darkBg,
                    afterTheme,
                    styleChangedMini: arraysDiffer(miniBeforeStyle, miniAfterStyle),
                    afterStyle,
                    afterHighlight,
                    resizedDims,
                    afterMapToggle,
                  };
                }"""
            )
            assert not errors
            assert result["lightBg"] != result["darkBg"]
            assert result["afterTheme"]["gcsCalls"] >= 1
            assert result["afterTheme"]["offscreenStrokes"] >= 1
            assert result["styleChangedMini"] is True
            assert (
                result["afterStyle"]["offscreenStrokes"]
                > result["afterTheme"]["offscreenStrokes"]
            )
            assert result["afterHighlight"]["offscreenDelta"] >= 1
            assert result["afterHighlight"]["portsDelta"] >= 1
            assert result["resizedDims"] == {"w": 640, "h": 420}
            assert result["afterMapToggle"] >= 1
        finally:
            browser.close()


def test_topology_spatial_grid_no_overlapping_annotations_and_binary_truncation():
    """Dense wire annotations never overlap (1px margin) and long text truncates accurately."""
    pw = pytest.importorskip("playwright.sync_api")
    src = Path(__file__).resolve().parents[1] / "jlc-extension/iframe/src"
    with pw.sync_playwright() as driver:
        exe = os.getenv("CHROMIUM_PATH") or driver.chromium.executable_path
        if not Path(exe).exists():
            pytest.skip("Chromium unavailable")
        browser = driver.chromium.launch(executable_path=exe)
        try:
            page = browser.new_page(viewport={"width": 1200, "height": 760})
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            _launch_topology_harness(page, src, width=1200, height=760)
            result = page.evaluate(
                """async () => {
                  $('topoMap').hidden = true;
                  $('topoHorizontal').checked = true;
                  $('topoBlocks').checked = false;
                  const nodes = [];
                  for (let i = 0; i < 36; i++) {
                    nodes.push({
                      refdes: 'U' + (i + 1),
                      kind: 'transceiver_ic',
                      category_zh: '接口芯片',
                      model: 'VERY_LONG_COMPONENT_PART_NUMBER_IDENTIFIER_SERIES_' + (i + 100),
                      input_ports: [{pin_number: '1', pin_name: 'IN', net: 'IN_' + i}],
                      output_ports: [{pin_number: '2', pin_name: 'OUT', net: 'OUT_' + i}],
                      bidir_ports: [],
                      power_ports: [],
                    });
                  }
                  const edges = [];
                  for (let i = 0; i < 72; i++) {
                    const s = i % 30;
                    const t = s + 1 + (i % 5);
                    edges.push({
                      edge_id: 'E' + i,
                      source_ref: nodes[s].refdes,
                      target_ref: nodes[t].refdes,
                      domain: i % 2 === 0 ? 'data' : 'clock',
                      label: 'SIG_BUS_' + i,
                      nets: ['NET_' + i],
                      pin_pairs: [{
                        source_pin: '2', source_net: 'OUT_' + s,
                        target_pin: '1', target_net: 'IN_' + t,
                      }],
                      component_counts: {series: 1, shunt: 1},
                    });
                  }
                  const mainCtx = canvas.getContext('2d');
                  const bgColor = getComputedStyle(canvas).getPropertyValue('--bg-canvas').trim();
                  const annotationRects = [];
                  const truncatedTexts = [];
                  const origFillRect = mainCtx.fillRect.bind(mainCtx);
                  const origFillText = mainCtx.fillText.bind(mainCtx);
                  let capturing = false;
                  mainCtx.fillRect = function(x, y, w, h) {
                    if (capturing && mainCtx.fillStyle === bgColor && w > 10 && w < 500 && h < 80) {
                      annotationRects.push([x, y, w, h]);
                    }
                    return origFillRect(x, y, w, h);
                  };
                  mainCtx.fillText = function(text, x, y, maxW) {
                    if (capturing && typeof text === 'string' && text.endsWith('…')) {
                      truncatedTexts.push({text, width: mainCtx.measureText(text).width});
                    }
                    return origFillText(text, x, y, maxW);
                  };

                  const graph = TopologyGraph(canvas, () => {}, () => {});
                  graph.setTopology({nodes, edges, net_directory: {}});
                  graph.layout(nodes, edges);
                  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                  capturing = true;
                  $('btnTopoReset').click();
                  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
                  capturing = false;

                  let overlaps = 0;
                  for (let i = 0; i < annotationRects.length; i++) {
                    const [x, y, bw, tall] = annotationRects[i];
                    for (let j = i + 1; j < annotationRects.length; j++) {
                      const [a, b, c, d] = annotationRects[j];
                      if (x < a + c + 1 && x + bw + 1 > a && y < b + d + 1 && y + tall + 1 > b) {
                        overlaps++;
                      }
                    }
                  }
                  return {
                    annotationCount: annotationRects.length,
                    overlaps,
                    truncatedCount: truncatedTexts.length,
                  };
                }"""
            )
            assert not errors
            assert result["annotationCount"] > 5
            assert result["overlaps"] == 0
            assert result["truncatedCount"] > 0
        finally:
            browser.close()
