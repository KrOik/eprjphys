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


def test_pcb_phase_interpolation_via_sign_and_contours() -> None:
    if not (node := shutil.which("node")):
        pytest.skip("node executable not available on PATH")
    script = r'''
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
assert.deepEqual(Engine.isoSegments([0,2,0,2],2,2,1),[0.5,0,0.5,1]);
assert.deepEqual(Engine.isoSegments([0,null,0,2],2,2,1),[]);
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
const mid = read('Mid','after').vias[0];
assert.equal(mid.re,-0.25);
assert.equal(mid.im,-0.25);
assert.equal(read('Top','after').vias[0].re,0.5);
assert.equal(read('Bot','after').vias[0].re,-0.25);
'''
    subprocess.run(
        [node, "-e", script, str(PCB_ENGINE_JS), str(PCB_ENGINE_JS.with_name("gnd_field.js"))],
        check=True,
    )


def test_pcb_pages_keep_separate_controls_and_share_viewport() -> None:
    src = PCB_ENGINE_JS.parent.parent
    physics = (src / "html/ws_physics.html").read_text(encoding="utf-8")
    workbench = (src / "html/gnd_workbench.html").read_text(encoding="utf-8")
    assert 'id="heatmapCanvas"' in physics and 'id="heatmapCanvas"' not in workbench
    assert 'data-mode="gnd_return"' not in physics
    for control in (
        "gndFieldCanvas",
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
