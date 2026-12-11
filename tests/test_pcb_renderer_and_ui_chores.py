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
    { ref: 'U1', layer: 'TopLayer', x: 12, y: 12, w: 8, h: 8 },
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
const calls = { fillRect: 0, fill: 0, stroke: 0, arc: 0, fillText: 0 };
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
  strokeRect() { calls.stroke += 1; },
  strokeText() {},
  fillRect() { calls.fillRect += 1; },
  fill() { calls.fill += 1; },
  stroke() { calls.stroke += 1; },
  arc() { calls.arc += 1; },
  fillText() { calls.fillText += 1; },
};

engine.render({ ctx: mockCtx, width: 640, height: 480 });
assert(calls.fillRect > 0, 'Expected fillRect calls during render');
assert(calls.fill > 0, 'Expected fill calls during render');
assert(calls.stroke > 0, 'Expected stroke calls during render');
assert(calls.arc > 0, 'Expected arc calls during render');
assert(calls.fillText > 0, 'Expected fillText calls during render');

// 6. Visible traces and picking must follow the selected copper layer.
const traceWidths = [];
mockCtx.stroke = function () { traceWidths.push(this.lineWidth); };
engine._drawTraces(mockCtx, new Set(), false);
assert.deepStrictEqual(traceWidths, [scene.traces[0].w * engine.cam.scale]);
const [viaX, viaY] = engine.worldToScreen(40, 40);
assert.strictEqual(engine.hitTestFeature(viaX, viaY).kind, 'via');
engine.setActiveLayer('BottomLayer');
assert.strictEqual(engine.hitTestFeature(viaX, viaY), null);
traceWidths.length = 0;
engine._drawTraces(mockCtx, new Set(), false);
assert.deepStrictEqual(traceWidths, [scene.traces[1].w * engine.cam.scale]);

engine.clearHighlights();
assert.strictEqual(engine.getHighlights().modifiedPoints.length, 0);
assert.strictEqual(engine.getHighlights().components.length, 0);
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
