"""Integration and unit tests for 2D PCB Canvas renderer and UI Chores 2–9."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from eprjphys.demo import demo_board_bytes
from eprjphys.server.http_bridge import create_bridge_server

if TYPE_CHECKING:
    from collections.abc import Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent
IFRAME_HTML = REPO_ROOT / "jlc-extension" / "iframe" / "index.html"
PCB_ENGINE_JS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js" / "pcb_canvas_engine.js"


@contextmanager
def _running_bridge() -> Iterator[str]:
    server = create_bridge_server(host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def _http_json(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=15.0) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


@pytest.mark.integration
def test_http_bridge_board_scene_returns_full_geometry() -> None:
    """GET /api/v1/board/scene returns outline/pours/traces/pads/vias/components."""
    raw = demo_board_bytes()
    with _running_bridge() as base_url:
        status, inspected = _http_json(
            f"{base_url}/api/v1/inspect?filename=demo.epro2",
            method="POST",
            body=raw,
            headers={"Content-Type": "application/octet-stream"},
        )
        assert status == 200
        assert inspected["ok"] is True
        board_token = inspected["board_token"]

        sc_status, sc_payload = _http_json(
            f"{base_url}/api/v1/board/scene?board_token={board_token}"
        )
        assert sc_status == 200
        assert sc_payload["ok"] is True
        assert sc_payload["board_token"] == board_token

        scene = sc_payload["scene"]
        assert isinstance(scene, dict)
        for key in ("outline", "pours", "traces", "pads", "vias", "components"):
            assert key in scene, f"Missing scene key: {key}"

        assert isinstance(scene["bbox_mm"], list) and len(scene["bbox_mm"]) == 4
        assert isinstance(scene["outline"], dict)
        assert "exterior" in scene["outline"]
        assert isinstance(scene["pours"], list)
        assert isinstance(scene["traces"], list)
        assert isinstance(scene["pads"], list)
        assert isinstance(scene["vias"], list)
        assert isinstance(scene["components"], list)


@pytest.mark.node
def test_iframe_index_html_chores_and_node_syntax() -> None:
    """Assembled iframe/index.html passes Node syntax check and satisfies UI Chores 2–9."""
    assert IFRAME_HTML.exists(), f"Missing built iframe HTML: {IFRAME_HTML}"
    html = IFRAME_HTML.read_text(encoding="utf-8")

    # Required new renderer, pinout, and signoff polling symbols
    assert "PcbCanvasEngine" in html
    assert "exportProjectPinout" in html
    assert "/api/v1/ci/progress" in html
    assert "fitPcbCanvasView" in html
    assert "setPcbOverlayVisible" in html
    assert "setPcbHighlightCategory" in html

    # Chore 4: autoAnalyzeOnLoad defaults to true (!== '0')
    assert re.search(
        r"localStorage\.getItem\(AUTO_ANALYZE_STORAGE_KEY\)\s*!==\s*'0'",
        html,
    ), "autoAnalyzeOnLoad must default to true (opt-out only when '0')"

    # Removed UI elements & meta-narrative tokens (Chores 2, 5, 6, 7, 9)
    forbidden_tokens = [
        "eds-rail-brand",
        "otaPill",
        "btnOtaCheck",
        "btnOtaRollback",
        "ctxFreshnessChip",
        "btnReadPcb",
        "btnForceRefresh",
        "railPart",
        "· 6轨",
    ]
    for token in forbidden_tokens:
        assert token not in html, f"Forbidden leftover token in iframe/index.html: {token}"

    # Extract inline <script> blocks and run Node syntax check (`node --check`)
    scripts = re.findall(r"<script\b[^>]*>(.*?)</script>", html, flags=re.DOTALL | re.IGNORECASE)
    assert scripts, "No <script> block found in iframe/index.html"

    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available on PATH")

    with tempfile.TemporaryDirectory() as tmpdir:
        for idx, script_body in enumerate(scripts):
            if not script_body.strip():
                continue
            js_path = Path(tmpdir) / f"iframe_script_{idx}.js"
            js_path.write_text(script_body, encoding="utf-8")
            proc = subprocess.run(
                [node_bin, "--check", str(js_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, (
                f"Node syntax check failed for script #{idx}:\n{proc.stderr}\n{proc.stdout}"
            )


@pytest.mark.node
def test_pcb_canvas_engine_node_unit_check() -> None:
    """Node unit test for PcbCanvasEngine highlight state, camera transforms, and mock 2D render."""
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available on PATH")
    assert PCB_ENGINE_JS.exists(), f"Missing {PCB_ENGINE_JS}"

    test_script = r"""
const assert = require('assert');
const mod = require(process.argv[1]);
const PcbCanvasEngine = typeof mod === 'function' ? mod : globalThis.PcbCanvasEngine;

const engine = new PcbCanvasEngine();
const scene = {
  bbox_mm: [0, 0, 100, 80],
  layers: [{ name: 'TopLayer' }, { name: 'VCC' }, { name: 'BottomLayer' }],
  outline: {
    exterior: [[0, 0], [100, 0], [100, 80], [0, 80]],
    cutouts: [[[45, 35], [55, 35], [55, 45], [45, 45]]],
  },
  pours: [
    {
      layer: 'TopLayer',
      net: 'GND',
      ext: [[2, 2], [98, 2], [98, 78], [2, 78]],
      holes: [[[20, 20], [30, 20], [30, 30], [20, 30]]],
    },
  ],
  traces: [
    { layer: 'TopLayer', net: '3V3', w: 0.1, x1: 10, y1: 10, x2: 40, y2: 10 },
    { layer: 'BottomLayer', net: '3V3', w: 0.2, x1: 15, y1: 20, x2: 45, y2: 20 },
  ],
  pads: [
    { layer: 'TopLayer', net: '3V3', ref: 'U1', x: 10, y: 10, w: 1.2, h: 0.8 },
    {
      layer: 'Multi', net: 'GND', ref: 'J1',
      x: 80, y: 20, w: 2.0, h: 2.0, drill: 1.0,
    },
  ],
  vias: [
    { net: '3V3', x: 40, y: 40, pad: 0.8, drill: 0.3, start_layer: 'TopLayer', end_layer: 'VCC' },
  ],
  components: [
    {
      ref: 'U1',
      layer: 'TopLayer',
      x: 12,
      y: 12,
      w: 8,
      h: 8,
      graphics: [
        { layer: 'TopLayer', fill: false, w: 0.15, paths: [[[8, 8], [16, 8], [16, 16]]] },
      ],
    },
    {
      ref: 'J2',
      layer: 'TopLayer',
      x: 50,
      y: 50,
      w: 10,
      h: 6,
      graphics: [
        { layer: 'TopLayer', fill: false, w: 0.15, paths: [[[45, 47], [55, 47], [55, 53]]] },
      ],
    },
    {
      ref: 'R1',
      layer: 'TopLayer',
      x: 30,
      y: 30,
      w: 1.6,
      h: 0.8,
      graphics: [
        { layer: 'TopLayer', fill: false, w: 0.12, paths: [[[29.2, 29.6], [30.8, 29.6]]] },
      ],
    },
  ],
};

engine.setScene(scene, { fit: false });
engine.fitToBoard(640, 480, 20);

// 1. Coordinate transform round-trip
const [sx, sy] = engine.worldToScreen(50, 40);
const [wx, wy] = engine.screenToWorld(sx, sy);
assert(Math.abs(wx - 50) < 1e-6, `worldToScreen/screenToWorld X mismatch: ${wx}`);
assert(Math.abs(wy - 40) < 1e-6, `worldToScreen/screenToWorld Y mismatch: ${wy}`);

// 2. Cursor-anchored zoomAt keeps world point under cursor invariant
const [anchorBeforeX, anchorBeforeY] = engine.screenToWorld(200, 150);
engine.zoomAt(200, 150, 2.0);
const [anchorAfterX, anchorAfterY] = engine.screenToWorld(200, 150);
assert(Math.abs(anchorAfterX - anchorBeforeX) < 1e-6, 'zoomAt shifted world X under cursor');
assert(Math.abs(anchorAfterY - anchorBeforeY) < 1e-6, 'zoomAt shifted world Y under cursor');

// 3. panBy shifts screen coordinates by exact pixel delta
const [p0x, p0y] = engine.worldToScreen(25, 25);
engine.panBy(30, -15);
const [p1x, p1y] = engine.worldToScreen(25, 25);
assert(Math.abs((p1x - p0x) - 30) < 1e-6, 'panBy X delta mismatch');
assert(Math.abs((p1y - p0y) - (-15)) < 1e-6, 'panBy Y delta mismatch');

// 4. Four highlight categories state management
engine.setHighlights({
  modifiedPoints: [{ id: 'p1', x_mm: 40, y_mm: 40, kind: 'patch_via', status: 'checked' }],
  components: ['U1'],
  copperNets: ['3V3', '3V3'],
  copperSegments: [{ layer: 'TopLayer', net: '3V3', x1_mm: 10, y1_mm: 10, x2_mm: 40, y2_mm: 10 }],
  vias: [{ x_mm: 40, y_mm: 40, severity: 'error' }],
});
const hi = engine.getHighlights();
assert.strictEqual(hi.modifiedPoints.length, 1);
assert.strictEqual(hi.components.length, 1);
assert.strictEqual(hi.components[0].ref, 'U1');
assert.deepStrictEqual(hi.copperNets, ['3V3']);
assert.strictEqual(hi.copperSegments.length, 1);
assert.strictEqual(hi.vias.length, 1);

engine.setHighlightEnabled('vias', false);
assert.strictEqual(engine.getHighlightEnabled().vias, false);
engine.setHighlightEnabled('vias', true);
assert.strictEqual(engine.getHighlightEnabled().vias, true);

// 5. Render with mock 2D canvas context
engine.fitToBoard(640, 480, 20);
const calls = { fillRect: 0, fill: 0, stroke: 0, strokeRect: 0, arc: 0, fillText: 0 };
const textLabels = [];
const mockCtx = {
  fillStyle: '',
  strokeStyle: '',
  lineWidth: 1,
  lineCap: 'butt',
  lineJoin: 'miter',
  font: '',
  textAlign: 'left',
  textBaseline: 'alphabetic',
  globalAlpha: 1,
  save() {},
  restore() {},
  beginPath() {},
  closePath() {},
  moveTo() {},
  lineTo() {},
  rect() {},
  roundRect() {},
  ellipse() {},
  translate() {},
  rotate() {},
  scale() {},
  setLineDash() {},
  drawImage() {},
  measureText(t) { return { width: String(t || '').length * 6 }; },
  clearRect() {},
  strokeRect() { calls.stroke += 1; calls.strokeRect += 1; },
  strokeText() {},
  fillRect() { calls.fillRect += 1; },
  fill() { calls.fill += 1; },
  stroke() { calls.stroke += 1; },
  arc() { calls.arc += 1; },
  fillText(t) { calls.fillText += 1; textLabels.push(String(t)); },
};

engine.render({ ctx: mockCtx, width: 640, height: 480 });
assert(calls.fillRect > 0, 'Expected fillRect calls during render');
assert(calls.fill > 0, 'Expected fill calls during render');
assert(calls.stroke > 0, 'Expected stroke calls during render');
assert(calls.arc > 0, 'Expected arc calls during render');
assert(calls.fillText > 0, 'Expected fillText calls during render');

// Edge rulers use board coordinates and follow the camera only along the top and left edges.
assert(textLabels.includes('mm'));
assert(!textLabels.some(t => t.endsWith(' mm')));
const ruler = new PcbCanvasEngine();
ruler.setScene({ ...scene, bbox_mm: [-20, -15, 20, 15] });
ruler.fitToBoard(440, 340, 20);
function checkRulers(step, unit = 'mm') {
  const labels = [];
  let vertical = false;
  const bands = [];
  ruler._drawRulers({
    ...mockCtx,
    fillRect(...rect) { bands.push(rect); },
    moveTo(x, y) { assert.strictEqual(y, 18); },
    lineTo(x, y) { assert(y >= 0 && y < 18); },
    rotate(angle) { vertical = angle === -Math.PI / 2; },
    fillText(text, x, y) { labels.push({ text, x, y, vertical }); },
  }, 440, 340);
  assert.deepStrictEqual(bands, [[0, 0, 440, 18], [0, 18, 18, 322]]);
  assert(labels.every(l => l.y < 18));
  assert(labels.some(l => l.text === unit));
  for (const value of [-step, 0, step]) {
    const mm = unit === 'mil' ? value * 0.0254 : value;
    const [x, y] = ruler.worldToScreen(mm, mm);
    for (const axis of [false, true]) {
      const matches = labels.filter(l => l.vertical === axis && l.text === String(value));
      assert.strictEqual(matches.length, 1);
      assert(Math.abs(matches[0].x - 3 - (axis ? 340 - y : x)) <= 0.51);
    }
  }
}
checkRulers(10);
ruler.panBy(17, -13);
checkRulers(10);
ruler.zoomAt(...ruler.worldToScreen(0, 0), 2);
checkRulers(5);
globalThis.getActiveDesignRules = () => ({ rulerUnit: 'mil' });
checkRulers(200, 'mil');
delete globalThis.getActiveDesignRules;
checkRulers(5);

// 6. Visible traces and picking must follow the selected copper layer, and
//    setActiveLayer(null) MUST fall back to first copper layer (never all layers!).
const traceWidths = [];
const traceStyles = [];
mockCtx.stroke = function () {
  calls.stroke += 1;
  traceWidths.push(this.lineWidth);
  traceStyles.push({ strokeStyle: this.strokeStyle, alpha: this.globalAlpha });
};
engine._drawTraces(mockCtx, new Set(), false);
assert.deepStrictEqual(traceWidths, [scene.traces[0].w * engine.cam.scale]);
const [viaX, viaY] = engine.worldToScreen(40, 40);
assert.strictEqual(engine.hitTestFeature(viaX, viaY).kind, 'via');
engine.setActiveLayer('BottomLayer');
assert.strictEqual(engine.hitTestFeature(viaX, viaY), null);
traceWidths.length = 0;
engine._drawTraces(mockCtx, new Set(), false);
assert.deepStrictEqual(traceWidths, [scene.traces[1].w * engine.cam.scale]);

// Passing null or '' must fall back to first copper layer ('TopLayer'), never drawing both layers!
engine.setActiveLayer(null);
assert.strictEqual(engine._effectiveLayer(), 'TopLayer');
traceWidths.length = 0;
engine._drawTraces(mockCtx, new Set(), false);
assert.deepStrictEqual(
  traceWidths,
  [scene.traces[0].w * engine.cam.scale],
  'setActiveLayer(null) must draw only first copper layer, never multi-layer soup',
);

engine.clearHighlights();
assert.strictEqual(engine.getHighlights().modifiedPoints.length, 0);
assert.strictEqual(engine.getHighlights().components.length, 0);

// 7. Reference-Plane Focus Profile ('gnd_field'):
//    - By default hides 3V3 traces, 3V3 pads, and all c.graphics silkscreen strokes
//    - Draws focusComponentRefs ('U1') minimal outline + refdes badge
//    - Suppresses base vias when suppressBaseVias: true
engine.setActiveLayer('TopLayer');
engine.setViewOptions({
  profile: 'gnd_field',
  focusNet: 'GND',
  focusComponentRefs: ['U1'],
  showReferenceTraces: false,
  showComponentOutlines: false,
  suppressBaseVias: true,
});

traceWidths.length = 0;
engine._drawTraces(mockCtx, new Set(), false);
assert.strictEqual(traceWidths.length, 0, 'gnd_field must hide non-GND traces by default');

let padFillCount = 0;
const origFill = mockCtx.fill;
mockCtx.fill = function () { calls.fill += 1; padFillCount += 1; };
engine._drawPads(mockCtx, new Set(), new Set(), false);
assert.strictEqual(padFillCount, 1, 'gnd_field must draw only the 1 GND pad and hide 3V3 SMD pad');
mockCtx.fill = origFill;

const prevArc = calls.arc;
engine._drawVias(mockCtx, new Set(), false);
assert.strictEqual(calls.arc, prevArc, 'suppressBaseVias: true must skip base via drawing');

let graphicPathStrokes = 0;
mockCtx.stroke = function () { calls.stroke += 1; graphicPathStrokes += 1; };
calls.strokeRect = 0;
textLabels.length = 0;
engine._drawComponents(mockCtx, new Map());
assert.strictEqual(
  graphicPathStrokes, 0, 'gnd_field must never stroke c.graphics silkscreen paths',
);
assert(calls.strokeRect >= 2, 'Expected focus component U1 outline + badge strokeRect');
assert.deepStrictEqual(textLabels, ['U1'], 'Only focusComponentRefs badge U1 should be labeled');

// Enabling showReferenceTraces draws 3V3 traces in subtle ghost pass (alpha 0.14)
engine.setViewOptions({
  profile: 'gnd_field',
  focusNet: 'GND',
  focusComponentRefs: ['U1'],
  showReferenceTraces: true,
  showComponentOutlines: true,
  suppressBaseVias: false,
});
traceWidths.length = 0;
traceStyles.length = 0;
mockCtx.stroke = function () {
  calls.stroke += 1;
  traceWidths.push(this.lineWidth);
  traceStyles.push({ strokeStyle: this.strokeStyle, alpha: this.globalAlpha });
};
engine._drawTraces(mockCtx, new Set(), false);
assert.strictEqual(
  traceWidths.length, 1, 'showReferenceTraces: true should draw active-layer 3V3 ghost trace',
);
assert.strictEqual(traceStyles[0].strokeStyle, 'rgba(148, 163, 184, 1)');
assert(
  Math.abs(traceStyles[0].alpha - 0.14) < 1e-6,
  `Expected ghost alpha 0.14, got ${traceStyles[0].alpha}`,
);

// Enabling showComponentOutlines draws LOD-qualified J2 (10x6 mm -> 55x33 px >= 36x18)
// without c.graphics, while culling tiny passive R1 (1.6x0.8 mm -> 8.8x4.4 px < 18x12).
let silkscreenStrokes2 = 0;
mockCtx.stroke = function () { calls.stroke += 1; silkscreenStrokes2 += 1; };
textLabels.length = 0;
engine._drawComponents(mockCtx, new Map());
assert.strictEqual(silkscreenStrokes2, 0, 'showComponentOutlines: true must still skip c.graphics');
assert(
  textLabels.includes('U1') && textLabels.includes('J2'),
  'Expected U1 and LOD-visible J2 labels',
);
assert(!textLabels.includes('R1'), 'Tiny passive R1 must be LOD-culled in gnd_field');

// 8. Deep-zoom frustum culling skips offscreen traces
engine.setViewOptions(null);
assert.strictEqual(engine.getViewOptions().profile, 'standard');
// Zoom tightly into top-right corner away from TopLayer trace at (10..40, 10)
engine.focusPoint(95, 75, 4);
traceWidths.length = 0;
mockCtx.stroke = function () { traceWidths.push(this.lineWidth); };
engine._drawTraces(mockCtx, new Set(), false);
assert.strictEqual(
  traceWidths.length, 0, 'Deep zoom away from trace must frustum-cull offscreen trace',
);

console.log(JSON.stringify({ ok: true, calls }));
"""
    proc = subprocess.run(
        [node_bin, "-e", test_script, str(PCB_ENGINE_JS)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"PcbCanvasEngine Node unit check failed:\n{proc.stderr}\n{proc.stdout}"
    )
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["ok"] is True


@pytest.mark.node
def test_pcb_phase_interpolation_via_sign_and_contours() -> None:
    if not (node := shutil.which("node")):
        pytest.skip("node executable not available on PATH")
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
require(process.argv[1]);
const Engine = globalThis.PcbCanvasEngine;
let theme = 'light';
const fields = new Function('getCssToken',
  fs.readFileSync(process.argv[2], 'utf8') + ';return GndField;')(
  name => theme + name
);
assert.equal(fields.getFieldPalette().paper[0], 'light--field-paper-top');
theme = 'dark';
assert.equal(fields.getFieldPalette().paper[0], 'dark--field-paper-top');
assert.equal(Engine.sampleScalar([0,1,2,3],2,2,0.25,0.75),1.75);
assert.equal(Engine.sampleScalar([0,null,2,4],2,2,0.5,0.5),2);
assert(Number.isNaN(Engine.sampleScalar([null,NaN,null,null],2,2,0,0)));
assert.deepEqual(Array.from(Engine.isoSegments([0,2,0,2],2,2,1)),[0.5,0,0.5,1]);
assert.deepEqual(Array.from(Engine.isoSegments([0,null,0,2],2,2,1)),[]);
assert.equal(Engine.isoSegments([2,-1,-1,2],2,2,0).length,8);
const pack = data => Buffer.from(Float32Array.from(data).buffer).toString('base64');
const frame = (v,x,y) => ({
  layers:{Top:pack([v,x,0,0,y]),Mid:'',Bot:''}, via_a:pack([0.5,0,0.25,-0.25]),
});
const grid = {nx:2,ny:1,cells:{Top:[0],Mid:[],Bot:[]},via_segments:[
  {id:1,from_layer:'Top',to_layer:'Mid'}, {id:1,from_layer:'Mid',to_layer:'Bot'},
]};
const pair = {grid,before:[frame(4,3,4),frame(2,1,2)],after:[frame(2,0,6),frame(1,0,3)]};
const read = (layer,view,pos=0,mode='j_a_mm2') => fields.read(pair,layer,pos,mode,view);
const origin = read('Top','before');
assert.equal(origin.values[0],5);
assert.deepEqual(fields.plotRange(origin, true), {min:0.006, max:6, logScale:true});
assert.deepEqual(fields.plotRange(origin, false, {min:1, max:8}), {min:1, max:8, logScale:false});
const diff = read('Top','delta');
assert.deepEqual(fields.plotRange(diff, true, {min:0.5, max:2}), {min:-2, max:2, logScale:false});
assert.equal(Engine.levelAt(0.1, 10, true, 0.5), 1);
assert.equal(Engine.levelAt(-2, 2, false, 0.5), 0);
// Geometric mid-scale is the midpoint of the ramp. Non-positive samples
// saturate at the lowest colour without turning transparent or NaN.
const surface = {getContext:()=>({
  createImageData:(w,h)=>({data:new Uint8ClampedArray(w*h*4)}),
  putImageData:image=>surface.image=image,
})};
Engine.fieldTexture({nx:3,ny:1,logScale:true}, [0,1,10], 0.1,10,t=>[255*t,0,0],false,surface);
const red = x => surface.image.data[4*x];
assert.equal(red(0),0);
assert.equal(surface.image.data[3],255);
assert(red(17)<128 && red(18)>128);
assert.equal(red(35),255);
assert(Number.isNaN(origin.values[1]));
assert.equal(read('Top','delta').values[0],1);
assert.equal(read('Top','delta',0,'v_mv').values[0],-2);
assert.equal(read('Top','delta',0,'v_mv').max,2);
const vx=[], vy=[];
const between = read('Top','before',0.5);
fields.project(between,0,vx,vy);
assert.equal(vx[0],2);
assert.equal(vy[0],0);
fields.project(between,Math.PI/2,vx,vy);
assert(Math.abs(vx[0]) < 1e-8);
assert.equal(vy[0],-3);
// Continuous playback must never mutate an endpoint, including reverse playback.
const playback = {};
const decode = globalThis.atob;
let decoded = 0;
globalThis.atob = text => { decoded++; return decode(text); };
const play = pos => fields.read(pair,'Top',pos,'j_a_mm2','delta',playback);
const firstMix = play(0.25);
const firstValue = firstMix.values[0];
const initialDecodes = decoded;
assert.equal(play(0.75).values, firstMix.values);
assert.equal(play(0).values[0],1);
assert.equal(play(0.25).values[0],firstValue);
assert.equal(decoded,initialDecodes);
globalThis.atob = decode;
for (const pos of [1,0.95,0.5,0.2,0,0.1,0.9,1]) {
  const expected = read('Top','delta',pos);
  const actual = play(pos);
  assert.deepEqual(actual.values,expected.values);
  assert.deepEqual(actual.components,expected.components);
  assert.deepEqual(actual.vias,expected.vias);
}
const mid = read('Mid','after').vias[0];
assert.equal(mid.re,-0.25);
assert.equal(mid.im,-0.25);
assert.equal(read('Top','after').vias[0].re,0.5);
assert.equal(read('Bot','after').vias[0].re,-0.25);
"""
    subprocess.run(
        [node, "-e", script, str(PCB_ENGINE_JS), str(PCB_ENGINE_JS.with_name("gnd_field.js"))],
        check=True,
    )


@pytest.mark.node
def test_gnd_field_bounds_arrow_density_and_moving_trails() -> None:
    if not (node := shutil.which("node")):
        pytest.skip("node executable not available on PATH")
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
require(process.argv[1]);
const {Flow} = new Function(fs.readFileSync(process.argv[2], 'utf8') + ';return GndField;')();
const flow = new Flow();
const n = 128, cells = Array.from({length:n*n}, (_, i) => i);
const field = {
  hm: {origin_mm:[0,0], dx_mm:1.5, dy_mm:1.5, nx:n, ny:n, cells:{Top:cells}},
  cells, values:new Float32Array(n*n).fill(1), jMax:1, vias:[],
  components:[1,0,0,0].map(v => new Float32Array(n*n).fill(v)),
};
function show(mode, scale, width=800, height=480, offset=0, dpr=1) {
  const engine = {
    viewport:{width,height,dpr}, cam:{scale}, getCopperMask:()=>null,
    worldToScreen:()=>[-offset, n*field.hm.dy_mm*scale-offset],
  };
  flow.setField(engine,field,false,mode);
  return flow.points.length;
}
for (const [mode, minPitch, maxPitch, cap] of [['stream',32,80,640], ['vectors',26,64,960]]) {
  const overview = show(mode,10);
  assert.equal(flow.pitch,minPitch);
  const zoomed = show(mode,140);
  assert.equal(flow.pitch,maxPitch);
  assert(zoomed < overview && zoomed >= Math.floor(800/maxPitch)*Math.floor(480/maxPitch));
  assert.equal(show(mode,140,800,480,0,2),zoomed,'DPR must not multiply the samples');
  for (const [w,h] of [[3840,2160],[1280,4096],[8192,240]]) {
    for (const offset of [0,13.5,71]) {
      const count = show(mode,50,w,h,offset);
      assert(count > 0 && count <= cap);
      const xs = flow.points.map(p => p.homeX ?? p.x), ys = flow.points.map(p => p.homeY ?? p.y);
      assert(Math.max(...xs) >= w-flow.pitch && Math.max(...ys) >= h-flow.pitch,
        'the budget must cover the full viewport, including the last row and column');
    }
  }
}
assert.equal(show('none',140),0);
assert.equal(show('stream',0.1),1,'keep a sample on a board smaller than the spacing');
assert.equal(show('stream',140,0,0),0);

// Measure the actual painted paths, including the warm frame and subsequent motion.
const count = show('stream',140);
let heads, length, last, arrowSegs;
const ctx = {
  clearRect(){}, save(){}, restore(){}, stroke(){},
  beginPath(){ last=null; length=0; arrowSegs=0; },
  moveTo(x,y) {
    if (!last && !arrowSegs) { heads.push([x,y]); last=[x,y]; length=0; }
    else { assert(length <= 40.001); last=null; arrowSegs=1; } // Start of the arrowhead.
  },
  lineTo(x,y) {
    if (last) { length += Math.hypot(x-last[0],y-last[1]); last=[x,y]; }
    else if (arrowSegs > 0 && ++arrowSegs >= 3) { arrowSegs=0; length=0; }
  },
};
for (let frame=0; frame<120; frame++) {
  heads=[];
  flow.draw(ctx,1/60);
  assert.equal(flow.points.length,count);
  assert(heads.length > 0 && heads.length <= count);
  for (let i=0; i<heads.length; i++) {
    for (let j=0; j<i; j++) {
      assert(Math.hypot(heads[i][0]-heads[j][0], heads[i][1]-heads[j][1]) >= 24,
        'moving arrowheads must keep their separation even across bin boundaries');
    }
  }
}
"""
    subprocess.run(
        [node, "-e", script, str(PCB_ENGINE_JS), str(PCB_ENGINE_JS.with_name("gnd_field.js"))],
        check=True,
    )


@pytest.mark.node
def test_gnd_field_probes_one_via_without_animating_the_board() -> None:
    if not (node := shutil.which("node")):
        pytest.skip("node executable not available on PATH")
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {Flow} = new Function(fs.readFileSync(process.argv[1], 'utf8') + ';return GndField;')();
const flow = new Flow();
let projections = 0, readbacks = 0, offset = 0;
const engine = {
  viewport: {width: 1000, height: 600, dpr: 1}, cam: {scale: 10},
  worldToScreen(x, y) { projections++; return [x * 10 + offset, 600 - y * 10]; },
  screenToWorld(x, y) { return [(x - offset) / 10, (600 - y) / 10]; },
  getCopperMask() { return {width: 1000}; },
  copperPixels() { readbacks++; return new Uint8Array(4 * 1000 * 600); },
};
const field = {
  hm: {origin_mm: [0, 0], dx_mm: 1, dy_mm: 1, nx: 100, ny: 60, cells: {}},
  values: new Float32Array(6000), jMax: 0,
  vias: Array.from({length: 1500}, (_, id) => ({
    id, x_mm: 1 + (id % 50) * 2, y_mm: 1 + Math.floor(id / 50) * 2, re: 1, im: 0, abs: 1,
  })),
};
flow.setField(engine, field, true);
assert.equal(projections, 1, 'only project the grid origin on the overview');
assert.equal(readbacks, 0);
assert.equal(flow.selectedVia, null);
assert.equal(flow.nearestVia(11, 589).id, 0);
assert.equal(flow.nearestVia(20, 590), null);
flow.drawViaSelection({}); // No drawing at all without a selection.
flow.setField(engine, field, true, 'none', 0);
assert.equal(flow.selectedVia.id, 0);
assert.equal(flow.viaDirection(), '入孔');
flow.advancePhase(1.5);
assert.equal(flow.viaDirection(), '近零');
flow.advancePhase(1.5);
assert.equal(flow.viaDirection(), '出孔');
assert.equal(readbacks, 0);
assert.equal(projections, 3);
let segments = 0;
const ctx = {save(){}, restore(){}, beginPath(){}, moveTo(){}, lineTo(){segments++;}, stroke(){}};
flow.drawViaSelection(ctx);
assert.equal(segments, 8, 'four open corners, with no fill or circular markers');
assert.equal(flow.valid(10, 590), false, 'trial placement still checks copper in magnitude mode');
assert.equal(readbacks, 1);
offset = -30;
flow.setField(engine, field, true, 'none', 0);
assert.equal(flow.selectedVia, null, 'panning the probe off screen hides the readout');
assert.equal(flow.nearestVia(20, 590).id, 2);
offset = 0;
flow.setField(engine, field, false, 'vectors', 0);
assert.equal(flow.viaDirection(), '入孔', 'DC ignores the AC phase');
flow.draw({clearRect(){}}, 1/60); // No per-via drawing on the motion canvas.
flow.setField(engine, {...field, vias: []}, true, 'none', 0);
assert.equal(flow.selectedVia, null, 'changing layers clears an unavailable probe');
"""
    subprocess.run(
        [node, "-e", script, str(PCB_ENGINE_JS.with_name("gnd_field.js"))],
        check=True,
    )


def test_pcb_pages_keep_separate_controls_and_share_viewport() -> None:
    src = PCB_ENGINE_JS.parent.parent
    physics = (src / "html/ws_physics.html").read_text(encoding="utf-8")
    workbench = (src / "html/gnd_workbench.html").read_text(encoding="utf-8")
    assert 'id="heatmapCanvas"' in physics and 'id="heatmapCanvas"' not in workbench
    assert 'data-mode="gnd_return"' not in physics
    assert re.search(r'id="gndVectorMode"[^>]*>\s*<option value="stream" selected', workbench)
    assert re.search(r'<input type="checkbox" id="chkGndVias"\s*/>', workbench)
    for control in (
        "gndFieldCanvas",
        "gndViaDirection",
        "gndPhaseAngle",
        "gndFrequency",
        "gndCompare",
        "chkGndRefTraces",
        "chkGndCompOutlines",
    ):
        assert f'id="{control}"' in workbench
        assert f'id="{control}"' not in physics
    for name in ("physics_heatmap.js", "gnd_workbench.js"):
        controller = (src / "js" / name).read_text(encoding="utf-8")
        assert "renderPcbViewport(" in controller
        assert "samplePcbViewport(" in controller
        assert "engine.render(" not in controller
    gnd_js = (src / "js" / "gnd_workbench.js").read_text(encoding="utf-8")
    assert "hitTest: false" in gnd_js
    assert "profile: 'gnd_field'" in gnd_js


@pytest.mark.node
def test_pcb_canvas_engine_adaptive_ppi_lod_and_batching() -> None:
    """Verify zoom-adaptive PPI/DPR, LOD culling, draw-call batching, and reprojection math."""
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available on PATH")
    assert PCB_ENGINE_JS.exists(), f"Missing {PCB_ENGINE_JS}"

    test_script = r"""
const assert = require('node:assert/strict');
const mod = require(process.argv[1]);
const PcbCanvasEngine = typeof mod === 'function' ? mod : globalThis.PcbCanvasEngine;

// Build a dense 6,000+ primitive board (simulating a multi-BGA PCB)
const traces = [];
const widths = [0.1, 0.15, 0.2, 0.3];
for (let i = 0; i < 2000; i += 1) {
  const x = 5 + (i % 100) * 1.4;
  const y = 5 + Math.floor(i / 100) * 4.0;
  // Mix of longer traces and tiny sub-pixel stubs (0.1mm)
  const len = i % 2 === 0 ? 1.2 : 0.08;
  traces.push({
    layer: 'TopLayer',
    net: 'SIG',
    w: widths[i % widths.length],
    x1: x,
    y1: y,
    x2: x + len,
    y2: y,
  });
}
const pads = [];
for (let i = 0; i < 2000; i += 1) {
  const x = 5 + (i % 80) * 1.8;
  const y = 5 + Math.floor(i / 80) * 3.5;
  pads.push({ layer: 'TopLayer', net: 'SIG', ref: 'U1', x, y, w: 0.35, h: 0.35 });
}
const vias = [];
for (let i = 0; i < 1500; i += 1) {
  const x = 6 + (i % 75) * 1.9;
  const y = 6 + Math.floor(i / 75) * 4.2;
  vias.push({
    net: 'GND',
    x,
    y,
    pad: 0.45,
    drill: 0.2,
    start_layer: 'TopLayer',
    end_layer: 'BottomLayer',
  });
}
const components = [];
for (let i = 0; i < 600; i += 1) {
  const x = 8 + (i % 40) * 3.2;
  const y = 8 + Math.floor(i / 40) * 5.0;
  components.push({
    ref: 'R' + i,
    layer: 'TopLayer',
    x,
    y,
    w: 1.0,
    h: 0.5,
    graphics: [{
      layer: 'TopLayer',
      fill: false,
      w: 0.12,
      paths: [[[x - 0.5, y - 0.25], [x + 0.5, y - 0.25], [x + 0.5, y + 0.25]]],
    }],
  });
}

const denseScene = {
  bbox_mm: [0, 0, 160, 100],
  layers: [{ name: 'TopLayer' }, { name: 'BottomLayer' }],
  outline: { exterior: [[0, 0], [160, 0], [160, 100], [0, 100]], cutouts: [] },
  pours: [{
    layer: 'TopLayer',
    net: 'GND',
    ext: [[2, 2], [158, 2], [158, 98], [2, 98]],
    holes: Array.from({ length: 20 }, (_, i) => {
      const hx = 10 + i * 5;
      return [[hx, 10], [hx + 0.15, 10], [hx + 0.15, 10.15], [hx, 10.15]];
    }),
  }],
  traces,
  pads,
  vias,
  components,
};

function makeMockCtx() {
  const counts = {
    fill: 0, stroke: 0, rect: 0, roundRect: 0, arc: 0, fillRect: 0, strokeRect: 0, lineTo: 0,
  };
  const ctx = {
    fillStyle: '', strokeStyle: '', lineWidth: 1, lineCap: 'butt', lineJoin: 'miter',
    font: '', textAlign: 'left', textBaseline: 'alphabetic', globalAlpha: 1,
    save() {}, restore() {}, beginPath() {}, closePath() {}, moveTo() {},
    lineTo() { counts.lineTo += 1; },
    rect() { counts.rect += 1; },
    roundRect() { counts.roundRect += 1; },
    arc() { counts.arc += 1; },
    translate() {}, rotate() {}, scale() {}, setTransform() {}, setLineDash() {}, drawImage() {},
    measureText(t) { return { width: String(t || '').length * 6 }; },
    clearRect() {}, fillText() {}, strokeText() {},
    fillRect() { counts.fillRect += 1; },
    strokeRect() { counts.strokeRect += 1; },
    fill() { counts.fill += 1; },
    stroke() { counts.stroke += 1; },
  };
  return { ctx, counts };
}

const engine = new PcbCanvasEngine();
engine.setScene(denseScene, { fit: false });
engine.fitToBoard(800, 500, 22);

// 1. Global overview on HiDPI (dpr=2): lowers backing PPI & enables aggressive LOD + batching
const mOverview = makeMockCtx();
engine.render({ ctx: mOverview.ctx, width: 800, height: 500, dpr: 2 });
const qOverview = engine.getRenderQuality();
assert.equal(qOverview.tier, 'overview');
assert.equal(qOverview.isHeavy, true);
assert(qOverview.dpr < 1.0, `Expected overview dpr < 1.0 on heavy board, got ${qOverview.dpr}`);
assert(
  qOverview.baseDpr < qOverview.dpr,
  `Expected baseDpr < dpr in overview, got ${qOverview.baseDpr} vs ${qOverview.dpr}`,
);
assert.equal(qOverview.heatmapCap, 512);
assert(qOverview.compGraphicMinPx >= 12);
assert(qOverview.minTraceLenPx > 0);
// Batching check: 2000 traces + 2000 pads + 1500 vias + 600 components < 30 fill+stroke calls!
assert(
  mOverview.counts.stroke < 25,
  `Expected batched stroke calls < 25 in overview, got ${mOverview.counts.stroke}`,
);
assert(
  mOverview.counts.fill < 25,
  `Expected batched fill calls < 25 in overview, got ${mOverview.counts.fill}`,
);
// Tiny 0.35mm pads (~1.6px) must be drawn as fast rects, not roundRects
assert.equal(mOverview.counts.roundRect, 0, 'Expected tiny overview pads to skip roundRect');

// 2. Interactive drag/zoom tier drops PPI & heatmap cap even further
engine._interacting = true;
const mInter = makeMockCtx();
engine.render({ ctx: mInter.ctx, width: 800, height: 500, dpr: 2 });
const qInter = engine.getRenderQuality();
assert.equal(qInter.tier, 'interactive');
assert(qInter.dpr <= 0.65, `Expected interactive dpr <= 0.65, got ${qInter.dpr}`);
assert(qInter.baseDpr <= 0.55, `Expected interactive baseDpr <= 0.55, got ${qInter.baseDpr}`);
assert.equal(qInter.heatmapCap, 320);
engine._interacting = false;

// 3. Moderate zoom (2x) upgrades to 'medium' tier with higher PPI & heatmapCap
engine.zoomAt(400, 250, 2.0);
const mMed = makeMockCtx();
engine.render({ ctx: mMed.ctx, width: 800, height: 500, dpr: 2 });
const qMed = engine.getRenderQuality();
assert.equal(qMed.tier, 'medium');
assert(
  qMed.dpr > qOverview.dpr,
  `Expected medium dpr (${qMed.dpr}) > overview dpr (${qOverview.dpr})`,
);
assert.equal(qMed.heatmapCap, 768);

// 4. Deep zoom (focusPoint span 10mm) upgrades to 'detail' tier at full native HiDPI (dpr=2)
engine.focusPoint(40, 30, 10);
const mDetail = makeMockCtx();
engine.render({ ctx: mDetail.ctx, width: 800, height: 500, dpr: 2 });
const qDetail = engine.getRenderQuality();
assert.equal(qDetail.tier, 'detail');
assert.equal(qDetail.dpr, 2);
assert.equal(qDetail.baseDpr, 2);
assert.equal(qDetail.heatmapCap, 1536);
assert.equal(qDetail.compGraphicMinPx, 0);
assert.equal(qDetail.minTraceLenPx, 0);
assert(mDetail.counts.roundRect > 0, 'Expected zoomed-in pads to restore roundRect detail');

// 5. Reprojection rect math preserves world-to-screen alignment during zoom-in from overview
engine.fitToBoard(800, 500, 22);
const meta = {
  scale: engine.cam.scale,
  offsetX: engine.cam.offsetX,
  offsetY: engine.cam.offsetY,
  width: 800,
  height: 500,
};
const [sx0, sy0] = engine.worldToScreen(80, 50);
engine.zoomAt(400, 250, 1.5);
const rect = engine._computeReprojectRect(meta);
assert(
  Array.isArray(rect) && rect.length === 4,
  'Expected valid reprojection rect on 1.5x zoom from overview',
);
const [dx, dy, dw, dh] = rect;
const mappedX = dx + (sx0 / meta.width) * dw;
const mappedY = dy + (sy0 / meta.height) * dh;
const [sx1, sy1] = engine.worldToScreen(80, 50);
assert(Math.abs(mappedX - sx1) < 1e-6, `Reprojected X mismatch: ${mappedX} vs ${sx1}`);
assert(Math.abs(mappedY - sy1) < 1e-6, `Reprojected Y mismatch: ${mappedY} vs ${sy1}`);

console.log(JSON.stringify({ ok: true, qOverview, qInter, qMed, qDetail }));
"""
    proc = subprocess.run(
        [node_bin, "-e", test_script, str(PCB_ENGINE_JS)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Adaptive PPI/LOD unit check failed:\n{proc.stderr}\n{proc.stdout}"
    )
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["ok"] is True


@pytest.mark.node
def test_pcb_canvas_engine_board_detail_cache_and_spatial_index() -> None:
    """Verify _boardDetail O(1) pan reprojection and components/drillPads spatial grids."""
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available on PATH")
    assert PCB_ENGINE_JS.exists(), f"Missing {PCB_ENGINE_JS}"

    test_script = r"""
const assert = require('node:assert/strict');
const mod = require(process.argv[1]);
const PcbCanvasEngine = typeof mod === 'function' ? mod : globalThis.PcbCanvasEngine;
const RenderMod = globalThis.PcbCanvasRender;

// Build a dense scene with >= 150 components, drillPads, and vias so all spatial grids build
const pads = [];
for (let i = 0; i < 160; i += 1) {
  const x = 6 + (i % 16) * 9.0;
  const y = 6 + Math.floor(i / 16) * 8.5;
  const slotOutline = i === 0
    ? [[x - 0.8, y - 0.4], [x + 0.8, y - 0.4], [x + 0.8, y + 0.4], [x - 0.8, y + 0.4]]
    : undefined;
  pads.push({
    layer: 'Multi',
    net: i % 2 === 0 ? 'GND' : '3V3',
    ref: 'J' + i,
    x,
    y,
    w: 1.6,
    h: 1.6,
    drill: i === 0 ? 0 : 0.8,
    drill_outline: slotOutline,
  });
}
const vias = [];
for (let i = 0; i < 160; i += 1) {
  vias.push({
    net: '3V3',
    x: 8 + (i % 16) * 8.8,
    y: 8 + Math.floor(i / 16) * 8.2,
    pad: 0.7,
    drill: 0.3,
    start_layer: 'TopLayer',
    end_layer: 'BottomLayer',
  });
}
const components = [];
for (let i = 0; i < 160; i += 1) {
  const x = 8 + (i % 16) * 9.0;
  const y = 8 + Math.floor(i / 16) * 8.5;
  const isSpecialGraphic = i === 159;
  components.push({
    ref: 'U' + i,
    layer: 'TopLayer',
    x,
    y,
    w: 4.0,
    h: 2.0,
    angle: i % 2 === 0 ? 45 : 0,
    graphics: [{
      layer: 'TopLayer',
      fill: false,
      w: 0.15,
      paths: isSpecialGraphic
        ? [[[x - 2, y - 1], [x + 2, y - 1], [x + 5.5, y + 4.5]]]
        : [[[x - 2, y - 1], [x + 2, y - 1], [x + 2, y + 1], [x - 2, y + 1]]],
    }],
  });
}
const scene = {
  bbox_mm: [0, 0, 160, 100],
  layers: [{ name: 'TopLayer' }, { name: 'BottomLayer' }],
  outline: { exterior: [[0, 0], [160, 0], [160, 100], [0, 100]], cutouts: [] },
  pours: [{
    layer: 'TopLayer', net: 'GND', ext: [[2, 2], [158, 2], [158, 98], [2, 98]], holes: [],
  }],
  traces: Array.from({ length: 140 }, (_, i) => ({
    layer: 'TopLayer', net: '3V3', w: 0.2,
    x1: 5 + (i % 20) * 7, y1: 10, x2: 7 + (i % 20) * 7, y2: 12,
  })),
  pads,
  vias,
  components,
};

const engine = new PcbCanvasEngine({ width: 800, height: 500 });
engine.setScene(scene, { fit: false });
engine.fitToBoard(800, 500, 20);

// 1. Spatial index builds grids for components and drillPads alongside existing keys
const bucket = engine._getLayerBucket('TopLayer');
const spatial = RenderMod.ensureBucketSpatial(bucket, engine.getBoardBbox());
for (const key of ['vias', 'pads', 'traces', 'activeComponents', 'components', 'drillPads']) {
  assert(spatial[key] !== null && spatial[key] !== undefined, `Expected spatial grid for ${key}`);
}

// 2. querySpatialRange culls components and drillPads, covering c.graphics & drill_outline
const cornerComps = RenderMod.querySpatialRange(spatial.components, 0, 0, 25, 25);
assert(Array.isArray(cornerComps) && cornerComps.length > 0 && cornerComps.length < 30,
  `Expected spatially culled corner components, got ${cornerComps && cornerComps.length}`);
const specialComp = components[159];
const graphicTipHit = RenderMod.querySpatialRange(
  spatial.components,
  specialComp.x + 5.0,
  specialComp.y + 4.0,
  specialComp.x + 6.0,
  specialComp.y + 5.0,
);
assert(Array.isArray(graphicTipHit) && graphicTipHit.some((c) => c.ref === 'U159'),
  'Expected spatial grid for components to include c.graphics path extents');

const cornerDrills = RenderMod.querySpatialRange(spatial.drillPads, 0, 0, 20, 20);
assert(Array.isArray(cornerDrills) && cornerDrills.length > 0 && cornerDrills.length < 25,
  `Expected spatially culled corner drillPads, got ${cornerDrills && cornerDrills.length}`);
assert(cornerDrills.some((p) => p.ref === 'J0'), 'Expected drill_outline pad J0 in spatial query');

// 3. Verify _drawComponentsStatic and _drawPadDrills query spatial grids when zoomed in
// Zoom deeply into corner so cellCount < 45%
engine.focusPoint(15, 15, 20);
const compCalls = { moveTo: 0, arc: 0, fill: 0 };
const makeMockCtx = () => {
  const drawImages = [];
  const ctx = {
    fillStyle: '', strokeStyle: '', lineWidth: 1, lineCap: 'butt', lineJoin: 'miter',
    font: '', textAlign: 'left', textBaseline: 'alphabetic', globalAlpha: 1,
    imageSmoothingEnabled: true,
    save() {}, restore() {}, beginPath() {}, closePath() {},
    moveTo() { compCalls.moveTo += 1; },
    lineTo() {}, rect() {}, roundRect() {},
    arc() { compCalls.arc += 1; },
    translate() {}, rotate() {}, scale() {}, setTransform() {}, setLineDash() {},
    drawImage(img, ...args) { drawImages.push({ img, args }); },
    measureText(t) { return { width: String(t || '').length * 6 }; },
    clearRect() {}, fillText() {}, strokeText() {}, fillRect() {}, strokeRect() {},
    fill() { compCalls.fill += 1; },
    stroke() {},
  };
  return { ctx, drawImages };
};

const zoomProbe = makeMockCtx();
engine._drawPadDrills(zoomProbe.ctx);
assert(compCalls.arc > 0 && compCalls.arc < 30,
  `Expected spatially culled _drawPadDrills arcs < 30, got ${compCalls.arc}`);

// 4. Verify _boardDetail offscreen caching & O(1) interactive reprojection with mock document
const createdCanvases = [];
globalThis.document = {
  createElement(tag) {
    assert.equal(tag, 'canvas');
    const mock = makeMockCtx();
    const c = {
      width: 0,
      height: 0,
      getContext() { return mock.ctx; },
      _drawImages: mock.drawImages,
    };
    createdCanvases.push(c);
    return c;
  },
};

try {
  engine.fitToBoard(800, 500, 20);
  engine.zoomAt(400, 250, 2.2);
  engine.setHighlights({ components: [{ ref: 'U40', label: 'U40 75C', active: true }] });

  const passCounts = { drills: 0, vias: 0, staticComps: 0, hiComps: 0 };
  const origDrills = engine._drawPadDrills.bind(engine);
  const origVias = engine._drawVias.bind(engine);
  const origStatic = engine._drawComponentsStatic.bind(engine);
  const origHi = engine._drawComponentHighlights.bind(engine);
  engine._drawPadDrills = (...a) => { passCounts.drills += 1; return origDrills(...a); };
  engine._drawVias = (...a) => { passCounts.vias += 1; return origVias(...a); };
  engine._drawComponentsStatic = (...a) => {
    passCounts.staticComps += 1;
    return origStatic(...a);
  };
  engine._drawComponentHighlights = (...a) => {
    passCounts.hiComps += 1;
    return origHi(...a);
  };

  // Initial settled render builds _boardDetail once
  const main = makeMockCtx();
  engine.render({ ctx: main.ctx, width: 800, height: 500 });
  assert(engine._boardDetail !== null, 'Expected _boardDetail offscreen canvas to be allocated');
  assert.equal(passCounts.drills, 1);
  assert.equal(passCounts.vias, 1);
  assert.equal(passCounts.staticComps, 1);
  assert.equal(passCounts.hiComps, 1);
  assert.equal(engine.componentHitboxes.length, 1);
  const initialHitboxX = engine.componentHitboxes[0].cx;

  // Enter interactive pan: 1st pan > tol builds gesture-padded _boardDetail
  engine._interacting = true;
  engine.panBy(10, 6);
  engine.render({ ctx: main.ctx, width: 800, height: 500 });
  const countsAfterPrime = Object.assign({}, passCounts);

  // Subsequent small pans inside padded bounds MUST reproject without re-running static passes
  main.drawImages.length = 0;
  for (let step = 0; step < 5; step += 1) {
    engine.panBy(6, 4);
    engine.render({ ctx: main.ctx, width: 800, height: 500 });
  }
  assert.equal(
    passCounts.drills, countsAfterPrime.drills,
    '_drawPadDrills must not re-run during padded interactive pan',
  );
  assert.equal(
    passCounts.vias, countsAfterPrime.vias,
    '_drawVias must not re-run during padded interactive pan',
  );
  assert.equal(
    passCounts.staticComps, countsAfterPrime.staticComps,
    '_drawComponentsStatic must not re-run during padded interactive pan',
  );
  assert.equal(
    passCounts.hiComps, countsAfterPrime.hiComps + 5,
    '_drawComponentHighlights must run on every interactive frame',
  );
  const detailBlits = main.drawImages.filter((d) => d.img === engine._boardDetail);
  assert.equal(
    detailBlits.length, 5,
    'Expected _boardDetail to be reprojected via drawImage on all 5 interactive frames',
  );

  // Verify componentHitboxes stayed accurate across the 10 + 5*6 = +40px X pan
  assert.equal(engine.componentHitboxes.length, 1);
  const dxHitbox = engine.componentHitboxes[0].cx - initialHitboxX;
  assert(
    Math.abs(dxHitbox - 40) < 1e-6,
    `Expected componentHitboxes cx to shift by +40px, got ${dxHitbox}`,
  );

  engine._interacting = false;

  // 5. Verify cache invalidation on setActiveLayer, setViewOptions, setLayerColors, and setScene
  assert(engine._boardDetailKey !== null && engine._boardDetailMeta !== null);
  engine.setActiveLayer('BottomLayer');
  assert.equal(engine._boardDetailKey, null);
  assert.equal(engine._boardDetailMeta, null);

  engine.render({ ctx: main.ctx, width: 800, height: 500 });
  assert(engine._boardDetailKey !== null && engine._boardDetailMeta !== null);
  engine.setViewOptions({ hideCopper: true });
  assert.equal(engine._boardDetailKey, null);
  assert.equal(engine._boardDetailMeta, null);

  // hideCopper skips static passes but still draws highlighted components & hitboxes
  const beforeHide = Object.assign({}, passCounts);
  engine.render({ ctx: main.ctx, width: 800, height: 500 });
  assert.equal(passCounts.drills, beforeHide.drills);
  assert.equal(passCounts.vias, beforeHide.vias);
  assert.equal(passCounts.staticComps, beforeHide.staticComps);
  assert.equal(passCounts.hiComps, beforeHide.hiComps + 1);
  assert.equal(engine.componentHitboxes.length, 1);

  engine.setViewOptions(null);
  engine.render({ ctx: main.ctx, width: 800, height: 500 });
  assert(engine._boardDetailKey !== null && engine._boardDetailMeta !== null);
  engine.setScene(scene, { fit: false });
  assert.equal(engine._boardDetailKey, null);
  assert.equal(engine._boardDetailMeta, null);
} finally {
  delete globalThis.document;
}

const spatialKeys = Object.keys(spatial).filter((k) => spatial[k] != null);
console.log(JSON.stringify({ ok: true, spatialKeys }));
"""
    proc = subprocess.run(
        [node_bin, "-e", test_script, str(PCB_ENGINE_JS)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Board detail cache & spatial index test failed:\n{proc.stderr}\n{proc.stdout}"
    )
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["ok"] is True
    assert set(result["spatialKeys"]) >= {
        "vias",
        "pads",
        "traces",
        "activeComponents",
        "components",
        "drillPads",
    }


@pytest.mark.node
def test_pcb_copper_mask_scalar_cache_and_invalidation() -> None:
    """Verify zero JSON.stringify on copper mask lookups, scalar invalidation, LRU reuse,
    and single-sample reuse in GndField.Flow and samplePcbViewport."""
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available on PATH")
    assert PCB_ENGINE_JS.exists(), f"Missing {PCB_ENGINE_JS}"

    test_script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const mod = require(process.argv[1]);
const PcbCanvasEngine = typeof mod === 'function' ? mod : globalThis.PcbCanvasEngine;
const gndFieldSrc = fs.readFileSync(process.argv[2], 'utf8');
const viewportSrc = fs.readFileSync(process.argv[3], 'utf8');

let getImageDataCalls = 0;
function makeMockCanvas() {
  const ctx = {
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'miter',
    globalAlpha: 1,
    globalCompositeOperation: 'source-over',
    imageSmoothingEnabled: true,
    save() {},
    restore() {},
    beginPath() {},
    closePath() {},
    moveTo() {},
    lineTo() {},
    rect() {},
    roundRect() {},
    ellipse() {},
    arc() {},
    clip() {},
    translate() {},
    rotate() {},
    scale() {},
    setTransform() {},
    clearRect() {},
    fillRect() {},
    fill() {},
    stroke() {},
    drawImage() {},
    getImageData(x, y, w, h) {
      getImageDataCalls += 1;
      const data = new Uint8ClampedArray(w * h * 4);
      // Mark left half as copper (alpha=255), right half empty (alpha=0)
      for (let py = 0; py < h; py += 1) {
        for (let px = 0; px < Math.floor(w / 2); px += 1) {
          data[((py * w + px) << 2) + 3] = 255;
        }
      }
      return { data, width: w, height: h };
    },
  };
  return {
    width: 0,
    height: 0,
    getContext() { return ctx; },
  };
}

globalThis.document = {
  createElement(tag) {
    assert.equal(tag, 'canvas');
    return makeMockCanvas();
  },
};

const origStringify = JSON.stringify;
let stringifyCalls = 0;
JSON.stringify = function (...args) {
  stringifyCalls += 1;
  return origStringify.apply(this, args);
};

try {
  const sceneA = {
    bbox_mm: [0, 0, 100, 80],
    layers: [{ name: 'TopLayer' }, { name: 'BottomLayer' }],
    outline: { exterior: [[0, 0], [100, 0], [100, 80], [0, 80]], cutouts: [] },
    pours: [{
      layer: 'TopLayer', net: 'GND', ext: [[2, 2], [98, 2], [98, 78], [2, 78]], holes: [],
    }],
    traces: [],
    pads: [],
    vias: [],
    components: [],
  };
  const sceneB = { ...sceneA, pours: [...sceneA.pours] };

  const engine = new PcbCanvasEngine({ width: 640, height: 400 });
  engine.viewport.dpr = 1;
  engine.setScene(sceneA, { fit: false });
  engine.fitToBoard(640, 400, 20);

  let paintCalls = 0;
  const origPaint = engine._paintCopperMask.bind(engine);
  engine._paintCopperMask = function (ctx) {
    paintCalls += 1;
    return origPaint(ctx);
  };

  // Initial miss + hot hits: zero JSON.stringify calls
  stringifyCalls = 0;
  const mask1 = engine.getCopperMask();
  assert(mask1, 'Expected mask canvas');
  assert.equal(paintCalls, 1);
  assert.equal(stringifyCalls, 0, 'getCopperMask miss must not call JSON.stringify');

  const sample1 = engine.copperMaskSample();
  assert(sample1, 'Expected mask sample');
  assert.equal(getImageDataCalls, 1);
  assert.equal(engine.isCopperAt(100, 200), true);
  assert.equal(engine.isCopperAt(500, 200), false);

  for (let i = 0; i < 200; i += 1) {
    assert.equal(engine.getCopperMask(), mask1);
    assert.equal(engine.copperMaskSample(), sample1);
    assert.equal(engine.isCopperAt(100, 200), true);
  }
  assert.equal(paintCalls, 1, 'Hot hits must not repaint copper mask');
  assert.equal(getImageDataCalls, 1, 'Hot hits must not re-read pixels');
  assert.equal(stringifyCalls, 0, 'Hot hits must perform zero JSON.stringify calls');

  // Verify invalidation on each scalar field
  const expectInvalidates = (label, mutate) => {
    const before = paintCalls;
    mutate();
    engine.getCopperMask();
    assert.equal(paintCalls, before + 1, `Expected cache invalidation when ${label} changes`);
    // Subsequent call must hit cache without repainting
    engine.getCopperMask();
    assert.equal(paintCalls, before + 1, `Expected cache hit after ${label} settles`);
  };

  expectInvalidates('cam.scale', () => { engine.cam.scale += 0.5; });
  expectInvalidates('cam.offsetX', () => { engine.cam.offsetX += 10; });
  expectInvalidates('cam.offsetY', () => { engine.cam.offsetY -= 5; });
  expectInvalidates('viewport.width', () => { engine.viewport.width = 600; });
  expectInvalidates('viewport.height', () => { engine.viewport.height = 380; });
  expectInvalidates('viewport.dpr', () => { engine.viewport.dpr = 2; });
  expectInvalidates('activeLayer', () => { engine.setActiveLayer('BottomLayer'); });
  expectInvalidates('overlay.net', () => { engine.overlay.net = 'GND'; });
  expectInvalidates('clearance', () => { engine.overlay.hm = { antipad_mm: 0.25 }; });
  expectInvalidates('lodTier', () => { engine._activeLod.tier = 'detail'; });

  // Edge case: NaN clearance must invalidate once and not thrash on subsequent hits
  expectInvalidates('NaN clearance', () => { engine.overlay.hm = { antipad_mm: NaN }; });
  // Edge case: null/undefined/'' net normalization must not thrash
  expectInvalidates('cleared net', () => { engine.overlay.net = ''; });
  const paintsBeforeUndefinedNet = paintCalls;
  engine.overlay.net = undefined;
  engine.getCopperMask();
  assert.equal(
    paintCalls,
    paintsBeforeUndefinedNet,
    'undefined net should normalize to empty string',
  );

  // Edge case: setScene must always invalidate even with identical camera/viewport
  expectInvalidates('setScene', () => { engine.setScene(sceneB, { fit: false }); });

  // LRU reuse via _maskSampleCache when switching back to a previously sampled view
  engine.overlay.hm = { antipad_mm: 0.1 };
  engine.overlay.net = '';
  engine.setActiveLayer('TopLayer');
  const readbacksBeforeLru = getImageDataCalls;
  const topSample = engine.copperMaskSample();
  assert.equal(getImageDataCalls, readbacksBeforeLru + 1);
  engine.setActiveLayer('BottomLayer');
  const botSample = engine.copperMaskSample();
  assert.equal(getImageDataCalls, readbacksBeforeLru + 2);
  assert.notEqual(topSample, botSample);
  engine.setActiveLayer('TopLayer');
  const topSampleAgain = engine.copperMaskSample();
  assert.equal(
    topSampleAgain,
    topSample,
    'Expected _maskSampleCache LRU hit when returning to TopLayer',
  );
  assert.equal(
    getImageDataCalls,
    readbacksBeforeLru + 2,
    'LRU hit must not call getImageData again',
  );
  assert.equal(
    stringifyCalls,
    0,
    'Zero JSON.stringify calls across all invalidation and LRU paths',
  );

  // Verify GndField.Flow reuses one copperMaskSample per frame in stream mode
  const { Flow } = new Function(gndFieldSrc + ';return GndField;')();
  const flow = new Flow();
  let flowSampleCalls = 0;
  let flowIsCopperCalls = 0;
  const sampleBuf = new Uint8ClampedArray(64 * 40 * 4);
  for (let i = 0; i < 64 * 40; i += 1) sampleBuf[(i << 2) + 3] = 255;
  const mockFlowEngine = {
    viewport: { width: 640, height: 400, dpr: 1 },
    cam: { scale: 10 },
    worldToScreen: () => [0, 400],
    getCopperMask: () => ({ width: 640, height: 400 }),
    copperMaskSample() {
      flowSampleCalls += 1;
      return { data: sampleBuf, width: 64, height: 40 };
    },
    isCopperAt() {
      flowIsCopperCalls += 1;
      return true;
    },
  };
  const n = 32;
  const cells = Array.from({ length: n * n }, (_, i) => i);
  const field = {
    hm: { origin_mm: [0, 0], dx_mm: 2, dy_mm: 2, nx: n, ny: n, cells: { Top: cells } },
    cells,
    values: new Float32Array(n * n).fill(1),
    jMax: 1,
    vias: [],
    components: [1, 0, 0, 0].map((v) => new Float32Array(n * n).fill(v)),
  };
  flow.setField(mockFlowEngine, field, false, 'stream');
  assert(flow.points.length > 20, 'Expected stream particles to be seeded');
  assert.equal(
    flowSampleCalls,
    1,
    'setField should fetch copperMaskSample once for all seed points',
  );
  assert.equal(
    flowIsCopperCalls,
    0,
    'setField should not call isCopperAt when copperMaskSample is available',
  );

  const noopCtx = {
    clearRect() {}, save() {}, restore() {}, beginPath() {}, moveTo() {}, lineTo() {},
    stroke() {}, drawImage() {},
  };
  flowSampleCalls = 0;
  flow.draw(noopCtx, 1 / 60);
  flow.draw(noopCtx, 1 / 60);
  assert.equal(flowSampleCalls, 2, 'draw() should fetch copperMaskSample once per frame');
  assert.equal(flowIsCopperCalls, 0, 'draw() must not call isCopperAt per particle substep');

  // Verify samplePcbViewport calls copperMaskSample once without duplicate getCopperMask/isCopperAt
  const { samplePcbViewport } = new Function(
    'PcbCanvasEngine', 'Bus', 'state', 'hasEda', 'eda', 'bridgeRequest', 'MIL_PER_MM',
    viewportSrc + ';return { samplePcbViewport };',
  )(PcbCanvasEngine, { on() {}, emit() {} }, {}, () => false, {}, () => {}, 39.3701);

  let vpMaskCalls = 0;
  let vpSampleCalls = 0;
  let vpIsCopperCalls = 0;
  const vpSampleData = new Uint8ClampedArray(10 * 10 * 4);
  for (let i = 0; i < 50; i += 1) vpSampleData[(i << 2) + 3] = 255; // top half copper
  const vpEngine = {
    viewport: { width: 100, height: 100, dpr: 1 },
    screenToWorld: (x, y) => [x / 10, y / 10],
    hitTestFeature: () => null,
    getCopperMask() { vpMaskCalls += 1; return { width: 100, height: 100 }; },
    copperMaskSample() {
      vpSampleCalls += 1;
      return { data: vpSampleData, width: 10, height: 10 };
    },
    isCopperAt() { vpIsCopperCalls += 1; return true; },
  };
  const pr = {
    engine: vpEngine,
    canvas: { getBoundingClientRect: () => ({ left: 0, top: 0 }) },
    hm: { origin_mm: [0, 0], dx_mm: 1, dy_mm: 1, nx: 10, ny: 10 },
    fieldArr: new Float32Array(100).fill(42),
    unit: 'mV',
  };
  const hitRes = samplePcbViewport(pr, { clientX: 25, clientY: 25 }, { hitTest: false });
  assert.equal(hitRes.val, 42);
  const missRes = samplePcbViewport(pr, { clientX: 25, clientY: 75 }, { hitTest: false });
  assert.equal(missRes.val, null);
  assert.equal(vpSampleCalls, 2, 'Expected exactly one copperMaskSample call per pointer event');
  assert.equal(vpMaskCalls, 0, 'samplePcbViewport must not call getCopperMask separately');
  assert.equal(vpIsCopperCalls, 0, 'samplePcbViewport must not call isCopperAt separately');

  // Fallback path for mock engines implementing only getCopperMask + copperPixels
  const legacyPixels = new Uint8ClampedArray(100 * 100 * 4);
  legacyPixels[4 * (25 * 100 + 25) + 3] = 255;
  const legacyPr = {
    ...pr,
    engine: {
      viewport: { width: 100, height: 100, dpr: 1 },
      screenToWorld: (x, y) => [x / 10, y / 10],
      hitTestFeature: () => null,
      getCopperMask: () => ({ width: 100, height: 100 }),
      copperPixels: () => legacyPixels,
    },
  };
  assert.equal(
    samplePcbViewport(legacyPr, { clientX: 25, clientY: 25 }, { hitTest: false }).val,
    42,
  );
  assert.equal(
    samplePcbViewport(legacyPr, { clientX: 25, clientY: 75 }, { hitTest: false }).val,
    null,
  );
} finally {
  JSON.stringify = origStringify;
  delete globalThis.document;
}

console.log(JSON.stringify({ ok: true }));
"""
    proc = subprocess.run(
        [
            node_bin,
            "-e",
            test_script,
            str(PCB_ENGINE_JS),
            str(PCB_ENGINE_JS.with_name("gnd_field.js")),
            str(PCB_ENGINE_JS.with_name("pcb_viewport.js")),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Copper mask scalar cache unit check failed:\n{proc.stderr}\n{proc.stdout}"
    )
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["ok"] is True


@pytest.mark.node
def test_board_base_lru_cache_and_indexed_highlight_pass() -> None:
    """Verify per-layer LRU cache reuse, eviction cleanup, invalidation, and indexed highlights."""
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available on PATH")
    assert PCB_ENGINE_JS.exists(), f"Missing {PCB_ENGINE_JS}"

    test_script = r"""
const assert = require('assert');

// Lightweight mock DOM canvas factory to exercise _boardBaseCache in Node
const createdCanvases = [];
function makeMockCtx() {
  return {
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'miter',
    font: '',
    textAlign: 'left',
    textBaseline: 'alphabetic',
    globalAlpha: 1,
    imageSmoothingEnabled: true,
    save() {},
    restore() {},
    setTransform() {},
    beginPath() {},
    closePath() {},
    moveTo() {},
    lineTo() {},
    rect() {},
    roundRect() {},
    arc() {},
    ellipse() {},
    translate() {},
    rotate() {},
    scale() {},
    setLineDash() {},
    drawImage() {},
    measureText(t) { return { width: String(t || '').length * 6 }; },
    clearRect() {},
    fillRect() {},
    strokeRect() {},
    fill() {},
    stroke() {},
    fillText() {},
    strokeText() {},
    clip() {},
    createLinearGradient() { return { addColorStop() {} }; },
  };
}
globalThis.document = {
  createElement(tag) {
    assert.strictEqual(tag, 'canvas');
    const c = {
      width: 0,
      height: 0,
      _ctx: makeMockCtx(),
      getContext() { return this._ctx; },
    };
    createdCanvases.push(c);
    return c;
  },
};

const mod = require(process.argv[1]);
const PcbCanvasEngine = typeof mod === 'function' ? mod : globalThis.PcbCanvasEngine;

const scene = {
  bbox_mm: [0, 0, 100, 80],
  layers: [
    { name: 'TopLayer' },
    { name: 'In1.Cu' },
    { name: 'In2.Cu' },
    { name: 'In3.Cu' },
    { name: 'BottomLayer' },
  ],
  outline: { exterior: [[0, 0], [100, 0], [100, 80], [0, 80]], cutouts: [] },
  pours: [
    { layer: 'TopLayer', net: 'GND', ext: [[2, 2], [98, 2], [98, 78], [2, 78]], holes: [] },
    { layer: 'BottomLayer', net: '3V3', ext: [[2, 2], [98, 2], [98, 78], [2, 78]], holes: [] },
  ],
  traces: [
    { layer: 'TopLayer', net: '3V3', w: 0.2, x1: 10, y1: 10, x2: 40, y2: 10 },
    { layer: 'TopLayer', net: '5V', w: 0.2, x1: 10, y1: 20, x2: 40, y2: 20 },
    { layer: 'BottomLayer', net: '3V3', w: 0.2, x1: 15, y1: 30, x2: 45, y2: 30 },
  ],
  pads: [
    { layer: 'TopLayer', net: '3V3', ref: 'U1', x: 10, y: 10, w: 1.2, h: 0.8 },
    { layer: 'TopLayer', net: '5V', ref: 'U2', x: 25, y: 20, w: 1.2, h: 0.8 },
    { layer: 'BottomLayer', net: '3V3', ref: 'U3', x: 15, y: 30, w: 1.2, h: 0.8 },
  ],
  vias: [],
  components: [
    { ref: 'U1', layer: 'TopLayer', x: 10, y: 10, w: 4, h: 4 },
    { ref: 'U2', layer: 'TopLayer', x: 25, y: 20, w: 4, h: 4 },
    { ref: 'U3', layer: 'BottomLayer', x: 15, y: 30, w: 4, h: 4 },
  ],
};

const engine = new PcbCanvasEngine({ width: 640, height: 480 });
engine.setScene(scene, { fit: false });
engine.fitToBoard(640, 480, 20);

// Verify indexed layer buckets
const topBucket = engine._getLayerBucket('TopLayer');
assert.strictEqual(topBucket.poursByNet.get('GND').length, 1);
assert.strictEqual(topBucket.tracesByNet.get('3V3').length, 1);
assert.strictEqual(topBucket.tracesByNet.get('5V').length, 1);
assert.strictEqual(topBucket.padsByNet.get('3V3').length, 1);
assert.strictEqual(topBucket.padsByRef.get('U1').length, 1);

const counts = { substrate: 0, pours: 0, traces: 0, pads: 0, highlights: 0 };
for (const [k, m] of [
  ['substrate', '_drawSubstrate'],
  ['pours', '_drawPours'],
  ['traces', '_drawTraces'],
  ['pads', '_drawPads'],
  ['highlights', '_drawBoardBaseHighlights'],
]) {
  const orig = engine[m].bind(engine);
  engine[m] = function (...args) {
    counts[k] += 1;
    return orig(...args);
  };
}
const resetCounts = () => {
  counts.substrate = counts.pours = counts.traces = counts.pads = counts.highlights = 0;
};
const mainCtx = makeMockCtx();

// 1. TopLayer -> BottomLayer -> TopLayer reuses cached TopLayer bitmap
engine.setActiveLayer('TopLayer');
engine.render({ ctx: mainCtx, width: 640, height: 480 });
assert.strictEqual(counts.substrate, 1);
assert.strictEqual(counts.pours, 1);
assert.strictEqual(counts.traces, 1);
assert.strictEqual(counts.pads, 1);

resetCounts();
engine.setActiveLayer('BottomLayer');
engine.render({ ctx: mainCtx, width: 640, height: 480 });
assert.strictEqual(counts.substrate, 1);
assert.strictEqual(engine._boardBaseCache.size, 2);

resetCounts();
engine.setActiveLayer('TopLayer');
engine.render({ ctx: mainCtx, width: 640, height: 480 });
assert.strictEqual(counts.substrate, 0, 'Return switch to TopLayer must reuse cached bitmap');
assert.strictEqual(counts.pours, 0, 'Return switch to TopLayer must not redraw pours');
assert.strictEqual(counts.traces, 0, 'Return switch to TopLayer must not redraw traces');
assert.strictEqual(counts.pads, 0, 'Return switch to TopLayer must not redraw pads');

// 2. Changing hovered component keeps cached base intact and runs only _drawBoardBaseHighlights
resetCounts();
engine.setHighlights({ components: ['U1'] });
engine.render({ ctx: mainCtx, width: 640, height: 480 });
assert.strictEqual(counts.substrate, 0, 'Component hover must reuse cached board base');
assert.strictEqual(counts.highlights, 1, 'Component hover must invoke _drawBoardBaseHighlights');

resetCounts();
engine.setHighlights({ components: ['U2'] });
engine.render({ ctx: mainCtx, width: 640, height: 480 });
assert.strictEqual(counts.substrate, 0, 'Switching hovered component must reuse cached board base');
assert.strictEqual(counts.highlights, 1);

// 3. Switching between two highlighted copper nets (both hasCopperDim=true) reuses dimmed base
engine.setHighlights({ copperNets: ['3V3'] });
engine.render({ ctx: mainCtx, width: 640, height: 480 });
resetCounts();
engine.setHighlights({ copperNets: ['5V'] });
engine.render({ ctx: mainCtx, width: 640, height: 480 });
assert.strictEqual(counts.substrate, 0, 'Switching highlighted net must reuse dimmed board base');
assert.strictEqual(counts.pours, 0);
assert.strictEqual(counts.traces, 0);
assert.strictEqual(counts.pads, 0);
assert.strictEqual(counts.highlights, 1);

// 4. Interactive pan/zoom fast-path reprojection uses per-entry meta without rebuilding
resetCounts();
engine._interacting = true;
engine.panBy(10, 5);
engine.render({ ctx: mainCtx, width: 640, height: 480 });
assert.strictEqual(counts.substrate, 0, 'Interactive pan must reproject cached layer bitmap');
engine._interacting = false;
engine.fitToBoard(640, 480, 20);

// 5. LRU eviction stays bounded and zeroes evicted offscreen canvases
const limit = engine._boardBaseCacheLimit();
assert.strictEqual(limit, 5);
engine.setHighlights({});
for (const ly of ['TopLayer', 'In1.Cu', 'In2.Cu', 'In3.Cu', 'BottomLayer']) {
  engine.setActiveLayer(ly);
  engine.render({ ctx: mainCtx, width: 640, height: 480 });
}
// Render additional dimmed variants to exceed limit=5 and trigger LRU eviction
const evictedCandidates = Array.from(engine._boardBaseCache.values()).map(e => e.canvas);
engine.setHighlights({ copperNets: ['3V3'] });
for (const ly of ['TopLayer', 'In1.Cu', 'In2.Cu']) {
  engine.setActiveLayer(ly);
  engine.render({ ctx: mainCtx, width: 640, height: 480 });
}
assert(
  engine._boardBaseCache.size <= limit,
  `Cache size ${engine._boardBaseCache.size} exceeded limit ${limit}`,
);
assert(
  evictedCandidates.some(c => c.width === 0 && c.height === 0),
  'Evicted offscreen canvases must be released with width=0 and height=0',
);

// 6. Global invalidations clear cache and release canvases
const beforeClear = Array.from(engine._boardBaseCache.values()).map(e => e.canvas);
engine.setLayerColors({ byName: { toplayer: '#ff5555' }, byId: {} });
assert.strictEqual(engine._boardBaseCache.size, 0);
assert(beforeClear.every(c => c.width === 0 && c.height === 0));

engine.render({ ctx: mainCtx, width: 640, height: 480 });
assert.strictEqual(engine._boardBaseCache.size, 1);
engine.setViewOptions({ profile: 'gnd_field', focusNet: 'GND' });
assert.strictEqual(engine._boardBaseCache.size, 0);

engine.render({ ctx: mainCtx, width: 640, height: 480 });
assert.strictEqual(engine._boardBaseCache.size, 1);
engine.setScene(scene, { fit: false });
assert.strictEqual(engine._boardBaseCache.size, 0);

console.log(JSON.stringify({ ok: true }));
"""
    proc = subprocess.run(
        [node_bin, "-e", test_script, str(PCB_ENGINE_JS)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Board-base LRU cache unit check failed:\n{proc.stderr}\n{proc.stdout}"
    )
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["ok"] is True


@pytest.mark.node
def test_thermal_canvas_tooltip_coalescing_and_no_reflow_on_unchanged_text() -> None:
    """Moving pointer without changing tooltip text causes 0 innerHTML writes and 0 offset reads."""
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available on PATH")
    thermal_js = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js" / "thermal_canvas.js"
    assert thermal_js.exists(), f"Missing {thermal_js}"

    test_script = r"""
const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const rafQueue = [];
let rafId = 0;
const listeners = {};
let innerHtmlWrites = 0;
let offsetWidthReads = 0;
let offsetHeightReads = 0;
let rectReads = 0;

function makeEl(id) {
  let _innerHTML = '';
  const el = {
    id,
    hidden: true,
    textContent: '',
    style: { setProperty() {} },
    dataset: {},
    classList: { add() {}, remove() {}, toggle() {} },
    children: [],
    firstChild: null,
    replaceChildren(...kids) { this.children = kids; this.firstChild = kids[0] || null; },
    offsetParent: {},
    clientWidth: 640,
    clientHeight: 420,
    parentElement: { getBoundingClientRect: () => ({ left: 0, top: 0, width: 640, height: 420 }) },
    getBoundingClientRect() {
      rectReads += 1;
      return { left: 0, top: 0, width: 640, height: 420 };
    },
    addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
  };
  Object.defineProperty(el, 'innerHTML', {
    get() { return _innerHTML; },
    set(v) { innerHtmlWrites += 1; _innerHTML = String(v); },
  });
  Object.defineProperty(el, 'offsetWidth', {
    get() { offsetWidthReads += 1; return 160; },
  });
  Object.defineProperty(el, 'offsetHeight', {
    get() { offsetHeightReads += 1; return 28; },
  });
  return el;
}

const dom = {
  thCanvas: makeEl('thCanvas'),
  thTip: makeEl('thTip'),
  thReadout: makeEl('thReadout'),
  thScale: makeEl('thScale'),
  thScaleMin: makeEl('thScaleMin'),
  thScaleMax: makeEl('thScaleMax'),
  thPointer: makeEl('thPointer'),
};

const fakeEngine = {
  viewport: { width: 640, height: 420 },
  cam: { isFitted: true },
  _matchLayer: () => true,
  getComponentHitboxes: () => [],
  screenToWorld: (px, py) => [px / 6.4, 80 - py / 5.25],
  isPointOnBoard: () => true,
  setViewOptions() {},
  resetView() {},
};

const sandbox = {
  $: (id) => dom[id] || null,
  document: { createElement: () => ({ textContent: '' }) },
  window: { addEventListener() {} },
  requestAnimationFrame: (fn) => { const id = ++rafId; rafQueue.push({ id, fn }); return id; },
  cancelAnimationFrame: (id) => {
    const idx = rafQueue.findIndex(r => r.id === id);
    if (idx >= 0) rafQueue.splice(idx, 1);
  },
  escapeHtml: (s) => String(s),
  getPcbCanvasEngine: () => fakeEngine,
  PcbCanvasEngine: {
    SUBSTRATE_STYLE: {},
    sampleScalar: () => 42.5,
  },
  bindPcbViewport: () => {},
  renderPcbViewport: () => ({ engine: fakeEngine }),
  MIL_PER_MM: 39.37007874,
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), sandbox);

const tc = sandbox.createThermalCanvas(() => {}, {});
const scene = { layers: [{ name: 'TopLayer' }] };
const result = {
  nx: 10, ny: 10, dx_mm: 5, origin_mm: [0, 0],
  min_temp_c: 25, peak_temp_c: 60, solved_ambient_c: 25,
  fields: [{ layer: 'TopLayer', temp_c: new Array(100).fill(42.5) }],
  devices: [],
};
tc.update(scene, result, 0, [], null);

const flushRaf = () => {
  while (rafQueue.length) {
    const item = rafQueue.shift();
    item.fn();
  }
};
const fireMove = (x, y) => {
  for (const fn of listeners.mousemove || []) fn({ clientX: x, clientY: y, buttons: 0 });
};

// First move populates tooltip once
fireMove(120, 120);
assert.strictEqual(
  rafQueue.length,
  1,
  'mousemove must schedule rAF instead of running synchronously',
);
flushRaf();
assert.strictEqual(dom.thTip.hidden, false);
assert.strictEqual(innerHtmlWrites, 1);
assert.strictEqual(offsetWidthReads, 1);
assert.strictEqual(offsetHeightReads, 1);
assert.strictEqual(rectReads, 1);

// Reset counters and fire 10 moves with unchanged tooltip text (including multi-event bursts)
innerHtmlWrites = offsetWidthReads = offsetHeightReads = rectReads = 0;
for (let i = 1; i <= 5; i += 1) {
  fireMove(120 + i * 3, 120 + i);
  fireMove(121 + i * 3, 121 + i);
  assert.strictEqual(
    rafQueue.length,
    1,
    'Multiple mousemoves in one frame must coalesce to one rAF',
  );
  flushRaf();
}
assert.strictEqual(innerHtmlWrites, 0, 'Unchanged tooltip text must cause 0 tip.innerHTML writes');
assert.strictEqual(offsetWidthReads, 0, 'Unchanged tooltip text must cause 0 offsetWidth reads');
assert.strictEqual(offsetHeightReads, 0, 'Unchanged tooltip text must cause 0 offsetHeight reads');
assert.strictEqual(
  rectReads,
  0,
  'Cached canvas bounding rect must cause 0 getBoundingClientRect calls',
);

console.log(JSON.stringify({ ok: true }));
"""
    proc = subprocess.run(
        [node_bin, "-e", test_script, str(thermal_js)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Thermal tooltip coalescing unit check failed:\n{proc.stderr}\n{proc.stdout}"
    )
    result = json.loads(proc.stdout.strip().splitlines()[-1])
    assert result["ok"] is True
