import { describe, expect, test, vi } from 'vitest';
import {
  PcbCanvasEngine,
  getPcbCanvasEngine,
  setViewportScene,
  renderProbeFooter,
  formatProbeCopyText,
  syncProbeUiState,
  MIL_PER_MM,
  state,
} from 'panel:canvas-probe';

function makeBoardScene() {
  return {
    bbox: [0, 0, 50, 40],
    layers: [
      { name: 'TopLayer', layer_id: 1 },
      { name: 'BottomLayer', layer_id: 2 },
    ],
    outline: {
      exterior: [[0, 0], [50, 0], [50, 40], [0, 40]],
      cutouts: [],
    },
    vias: [
      { x: 10, y: 15, pad: 0.8, drill: 0.4, net: '+3V3', layers: ['TopLayer', 'BottomLayer'] },
    ],
    pads: [
      { x: 30, y: 25, w: 1.6, h: 1.2, drill: 0, layer: 'TopLayer', net: '+3V3', ref: 'U1', pin: '1' },
    ],
    traces: [],
    pours: [],
    components: [
      { x: 30, y: 25, w: 6, h: 6, layer: 'TopLayer', ref: 'U1', angle: 0 },
    ],
  };
}

function makeLinearField(nx, ny, origin, dx, fn) {
  const arr = new Float64Array(nx * ny);
  for (let iy = 0; iy < ny; iy += 1) {
    for (let ix = 0; ix < nx; ix += 1) {
      const xMm = origin[0] + (ix + 0.5) * dx;
      const yMm = origin[1] + (iy + 0.5) * dx;
      arr[iy * nx + ix] = fn(xMm, yMm);
    }
  }
  return arr;
}

function makeMockCtx() {
  const calls = [];
  const noop = () => {};
  return {
    calls,
    save: noop,
    restore: noop,
    beginPath: noop,
    closePath: noop,
    moveTo: noop,
    lineTo: noop,
    arc: noop,
    rect: noop,
    fill: noop,
    stroke: noop,
    fillRect: noop,
    strokeRect: noop,
    clearRect: noop,
    translate: noop,
    rotate: noop,
    scale: noop,
    setTransform: noop,
    setLineDash: noop,
    drawImage: noop,
    createLinearGradient: () => ({ addColorStop: noop }),
    measureText: (t) => ({ width: String(t).length * 6.5 }),
    fillText: (text, x, y) => { calls.push({ op: 'fillText', text: String(text), x, y }); },
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'miter',
    globalAlpha: 1,
    font: '',
    textAlign: 'left',
    textBaseline: 'alphabetic',
  };
}

describe('PcbCanvasEngine two-point delta probe and ruler', () => {
  test('supports two-point pinning cycle (click 1 = A, click 2 = B, click 3 resets A)', () => {
    const engine = PcbCanvasEngine.create({ width: 400, height: 300 });
    engine.setScene(makeBoardScene(), { fit: true });
    expect(engine.getInteractionMode()).toBe('select');
    expect(engine.hasProbe()).toBe(false);

    expect(engine.toggleProbeMode()).toBe(true);
    expect(engine.isProbeMode()).toBe(true);

    expect(engine.setProbePoint(10, 15, { snapKind: 'via', snapLabel: 'Via +3V3' })).toBe('a');
    expect(engine.hasProbe()).toBe(true);
    expect(engine.getProbeState().a).toMatchObject({ xMm: 10, yMm: 15, snapKind: 'via' });
    expect(engine.getProbeState().b).toBeNull();

    expect(engine.setProbePoint(30, 25, { snapKind: 'pad', snapLabel: 'U1.1' })).toBe('b');
    expect(engine.getProbeState().b).toMatchObject({ xMm: 30, yMm: 25, snapKind: 'pad' });

    // Click 3 resets Probe A and clears Probe B
    expect(engine.setProbePoint(20, 20)).toBe('a');
    expect(engine.getProbeState().a).toMatchObject({ xMm: 20, yMm: 20, snapKind: null });
    expect(engine.getProbeState().b).toBeNull();

    expect(engine.clearProbe()).toBe(true);
    expect(engine.hasProbe()).toBe(false);
  });

  test('snaps to nearby via and pad centers while allowing arbitrary coordinates elsewhere', () => {
    const engine = PcbCanvasEngine.create({ width: 500, height: 400 });
    engine.setScene(makeBoardScene(), { fit: true });
    engine.setActiveLayer('TopLayer');

    const [vx, vy] = engine.worldToScreen(10, 15);
    const viaSnap = engine.resolveProbePoint(vx + 1, vy - 1);
    expect(viaSnap.snapped).toBe(true);
    expect(viaSnap.snapKind).toBe('via');
    expect(viaSnap.xMm).toBeCloseTo(10, 4);
    expect(viaSnap.yMm).toBeCloseTo(15, 4);

    const [px, py] = engine.worldToScreen(30, 25);
    const padSnap = engine.resolveProbePoint(px + 1, py + 1);
    expect(padSnap.snapped).toBe(true);
    expect(padSnap.snapKind).toBe('pad');
    expect(padSnap.snapLabel).toBe('U1.1');
    expect(padSnap.xMm).toBeCloseTo(30, 4);
    expect(padSnap.yMm).toBeCloseTo(25, 4);

    // Arbitrary copper/board point away from vias & pads (even inside a component courtyard)
    const [ax, ay] = engine.worldToScreen(22.3, 18.7);
    const freePt = engine.resolveProbePoint(ax, ay);
    expect(freePt.snapped).toBe(false);
    expect(freePt.snapKind).toBeNull();
    expect(freePt.xMm).toBeCloseTo(22.3, 2);
    expect(freePt.yMm).toBeCloseTo(18.7, 2);
  });

  test('computes Delta = B - A, dx, dy, d in mm and mil, and keeps world coordinates anchored across pan/zoom', () => {
    const engine = PcbCanvasEngine.create({ width: 500, height: 400 });
    engine.setScene(makeBoardScene(), { fit: true });
    engine.setActiveLayer('TopLayer');
    const hm = { layer: 'TopLayer', nx: 50, ny: 40, dx_mm: 1, dy_mm: 1, origin_mm: [0, 0] };
    // Value(x, y) = 2 * x + 0.5 * y
    const dropField = makeLinearField(50, 40, [0, 0], 1, (x, y) => 2 * x + 0.5 * y);
    engine.setHeatmapOverlay({
      hm, fieldArr: dropField, mode: 'drop_mv', maskMode: 'copper', unit: 'mV', vmin: 0, vmax: 120, visible: true,
    });

    engine.setInteractionMode('probe');
    engine.setProbePoint(10, 10);
    // Live rubber-band before B is pinned
    engine.setProbeCursor(13, 14);
    const liveMeas = engine.getProbeMeasurement();
    expect(liveMeas.isLive).toBe(true);
    expect(liveMeas.a.value).toBeCloseTo(25, 3);
    expect(liveMeas.b.value).toBeCloseTo(33, 3);
    expect(liveMeas.delta).toBeCloseTo(8, 3);
    expect(liveMeas.dxMm).toBeCloseTo(3, 5);
    expect(liveMeas.dyMm).toBeCloseTo(4, 5);
    expect(liveMeas.dMm).toBeCloseTo(5, 5);
    expect(liveMeas.dMil).toBeCloseTo(5 * MIL_PER_MM, 3);

    // Pin B
    engine.setProbePoint(13, 14);
    const locked = engine.getProbeMeasurement();
    expect(locked.isLive).toBe(false);

    // Pan and zoom must keep A and B anchored in world mm coordinates
    engine.panBy(60, -40);
    engine.zoomAt(250, 200, 1.8);
    const afterCam = engine.getProbeMeasurement();
    expect(afterCam.a.xMm).toBe(10);
    expect(afterCam.a.yMm).toBe(10);
    expect(afterCam.b.xMm).toBe(13);
    expect(afterCam.b.yMm).toBe(14);
    expect(afterCam.dMm).toBeCloseTo(5, 5);

    // Switching field mode re-samples pinned coordinates immediately
    const jField = makeLinearField(50, 40, [0, 0], 1, (x) => x * 1.5);
    engine.setHeatmapOverlay({
      hm, fieldArr: jField, mode: 'j_a_mm2', maskMode: 'copper', unit: 'A/mm²', vmin: 0, vmax: 75, visible: true,
    });
    const jMeas = engine.getProbeMeasurement();
    expect(jMeas.unit).toBe('A/mm²');
    expect(jMeas.a.value).toBeCloseTo(15, 3);
    expect(jMeas.b.value).toBeCloseTo(19.5, 3);
    expect(jMeas.delta).toBeCloseTo(4.5, 3);
  });

  test('displays N/A and omits Delta when a pinned point lands outside copper', () => {
    const engine = PcbCanvasEngine.create({ width: 500, height: 400 });
    engine.setScene(makeBoardScene(), { fit: true });
    const hm = { layer: 'TopLayer', nx: 50, ny: 40, dx_mm: 1, dy_mm: 1, origin_mm: [0, 0] };
    // Only x < 20 has copper (finite), x >= 20 is NaN (off copper)
    const field = makeLinearField(50, 40, [0, 0], 1, (x) => (x < 20 ? 10 + x : NaN));
    engine.setHeatmapOverlay({
      hm, fieldArr: field, mode: 'drop_mv', maskMode: 'copper', unit: 'mV', vmin: 0, vmax: 40, visible: true,
    });
    engine.setProbePoint(10, 10);
    engine.setProbePoint(30, 10);
    const meas = engine.getProbeMeasurement();
    expect(meas.a.value).toBeCloseTo(20, 2);
    expect(meas.b.value).toBeNull();
    expect(meas.delta).toBeNull();
    expect(meas.dMm).toBeCloseTo(20, 5);

    document.body.innerHTML = `
      <div id="dropFoot">
        <span id="hoverReadout">idle</span>
        <div id="dropProbeReadout" hidden>
          <span id="dropProbeMetrics"></span>
        </div>
      </div>
    `;
    const container = document.getElementById('dropProbeReadout');
    const metricsEl = document.getElementById('dropProbeMetrics');
    const hoverEl = document.getElementById('hoverReadout');
    renderProbeFooter({ container, metricsEl, hoverEl, measurement: meas, variant: 'physics' });

    expect(container.hidden).toBe(false);
    expect(hoverEl.hidden).toBe(true);
    expect(metricsEl.textContent).toContain('N/A');
    expect(metricsEl.textContent).not.toContain('Δ');
    expect(metricsEl.textContent).toContain('d 20.00 mm');
    expect(metricsEl.textContent).toContain('mil');

    const copy = formatProbeCopyText(meas, { variant: 'physics' });
    expect(copy).toContain('N/A');
    expect(copy).not.toContain('Delta:');
    expect(copy).toContain('d: 20.00 mm');
  });

  test('formats thermal footer with Tb(A), Tb(B), Delta Tb, and restores hover readout when cleared', () => {
    const engine = PcbCanvasEngine.create({ width: 500, height: 400 });
    engine.setScene(makeBoardScene(), { fit: true });
    const hm = { layer: 'TopLayer', nx: 50, ny: 40, dx_mm: 1, dy_mm: 1, origin_mm: [0, 0] };
    const tempField = makeLinearField(50, 40, [0, 0], 1, (x) => 80 - x);
    engine.setHeatmapOverlay({
      hm, fieldArr: tempField, mode: 'temp_c', maskMode: 'outline', unit: '°C', vmin: 25, vmax: 85, visible: true,
    });
    engine.setProbePoint(10, 10);
    engine.setProbePoint(20, 10);
    const meas = engine.getProbeMeasurement();
    expect(meas.a.value).toBeCloseTo(70, 2);
    expect(meas.b.value).toBeCloseTo(60, 2);
    expect(meas.delta).toBeCloseTo(-10, 2);

    document.body.innerHTML = `
      <div id="thFoot">
        <span id="thReadout">idle</span>
        <div id="thProbeReadout" hidden><span id="thProbeMetrics"></span></div>
      </div>
    `;
    const container = document.getElementById('thProbeReadout');
    const metricsEl = document.getElementById('thProbeMetrics');
    const hoverEl = document.getElementById('thReadout');
    renderProbeFooter({ container, metricsEl, hoverEl, measurement: meas, variant: 'thermal' });

    expect(container.hidden).toBe(false);
    expect(hoverEl.hidden).toBe(true);
    expect(metricsEl.textContent).toContain('Tb(A) 70.0 °C');
    expect(metricsEl.textContent).toContain('Tb(B) 60.0 °C');
    expect(metricsEl.textContent).toContain('ΔTb -10.0 °C');
    expect(metricsEl.textContent).toContain('d 10.00 mm');

    // Clear restores default hover readout
    engine.clearProbe();
    renderProbeFooter({ container, metricsEl, hoverEl, measurement: engine.getProbeMeasurement(), variant: 'thermal' });
    expect(container.hidden).toBe(true);
    expect(hoverEl.hidden).toBe(false);
  });

  test('renders _drawProbeOverlay strictly after _drawActiveTarget and before _drawRulers', () => {
    const engine = PcbCanvasEngine.create({ width: 400, height: 300 });
    engine.setScene(makeBoardScene(), { fit: true });
    engine.setProbePoint(10, 15);
    engine.setProbePoint(30, 25);

    const order = [];
    const origTarget = engine._drawActiveTarget.bind(engine);
    const origProbe = engine._drawProbeOverlay.bind(engine);
    const origRulers = engine._drawRulers.bind(engine);
    engine._drawBoardBase = () => {};
    engine._drawActiveTarget = (...args) => { order.push('activeTarget'); return origTarget(...args); };
    engine._drawProbeOverlay = (...args) => { order.push('probeOverlay'); return origProbe(...args); };
    engine._drawRulers = (...args) => { order.push('rulers'); return origRulers(...args); };

    const ctx = makeMockCtx();
    engine.render({ ctx, width: 400, height: 300, dpr: 1 }, { theme: {} });

    expect(order).toEqual(['activeTarget', 'probeOverlay', 'rulers']);
    const drawnTexts = ctx.calls.filter((c) => c.op === 'fillText').map((c) => c.text);
    expect(drawnTexts).toContain('A');
    expect(drawnTexts).toContain('B');
    expect(drawnTexts.some((t) => t.includes('mm'))).toBe(true);
  });

  test('M shortcut toggles probe mode via bindInteractions and respects input/modal focus guards', () => {
    document.body.innerHTML = `
      <div id="wrap">
        <button id="btnCanvasProbe" aria-pressed="false"></button>
        <button id="thProbe" aria-pressed="false"></button>
        <canvas id="heatmapCanvas"></canvas>
        <input id="textInput" type="text" />
        <div class="jlc-rules-backdrop" id="modal"></div>
      </div>
    `;
    const canvas = document.getElementById('heatmapCanvas');
    Object.defineProperty(canvas, 'offsetParent', { configurable: true, get: () => document.body });

    const engine = PcbCanvasEngine.create({ width: 400, height: 300 });
    engine.setScene(makeBoardScene(), { fit: true });
    const actions = [];
    const unbind = engine.bindInteractions(canvas, {
      onAction: (action) => actions.push(action),
    });

    // Pressing M on document toggles probe mode on
    window.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'm', bubbles: true }));
    expect(engine.isProbeMode()).toBe(true);
    expect(actions).toContain('toggle_probe');
    syncProbeUiState(engine);
    expect(document.getElementById('btnCanvasProbe').getAttribute('aria-pressed')).toBe('true');
    expect(document.getElementById('thProbe').getAttribute('aria-pressed')).toBe('true');

    // Pressing M while focus is inside <input> must NOT toggle probe mode
    const input = document.getElementById('textInput');
    input.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'm', bubbles: true }));
    expect(engine.isProbeMode()).toBe(true);

    // Pressing M while modal is open must NOT toggle probe mode
    document.getElementById('modal').classList.add('open');
    window.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'm', bubbles: true }));
    expect(engine.isProbeMode()).toBe(true);

    // Closing modal allows M and Escape again
    document.getElementById('modal').classList.remove('open');
    window.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(actions).toContain('clear_selection');

    window.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'M', bubbles: true }));
    expect(engine.isProbeMode()).toBe(false);

    unbind();
  });

  test('setScene clears probe and resets interactionMode unless preserveProbe is true for a non-null scene', () => {
    const engine = PcbCanvasEngine.create({ width: 400, height: 300 });
    const sceneA = makeBoardScene();
    const sceneB = makeBoardScene();

    engine.setScene(sceneA, { fit: true });
    engine.setInteractionMode('probe');
    engine.setProbePoint(10, 15);
    engine.setProbePoint(30, 25);
    expect(engine.hasProbe()).toBe(true);
    expect(engine.getInteractionMode()).toBe('probe');

    // Direct scene change without preserveProbe clears probe and resets interactionMode
    engine.setScene(sceneB, { fit: true });
    expect(engine.hasProbe()).toBe(false);
    expect(engine.getProbeState().a).toBeNull();
    expect(engine.getProbeState().b).toBeNull();
    expect(engine.getInteractionMode()).toBe('select');

    // Late scene upgrade with preserveProbe: true retains probe and interactionMode
    engine.setInteractionMode('probe');
    engine.setProbePoint(10, 15);
    engine.setProbePoint(30, 25);
    const upgradedSceneB = makeBoardScene();
    engine.setScene(upgradedSceneB, { fit: false, preserveProbe: true });
    expect(engine.hasProbe()).toBe(true);
    expect(engine.getProbeState().a).toMatchObject({ xMm: 10, yMm: 15 });
    expect(engine.getProbeState().b).toMatchObject({ xMm: 30, yMm: 25 });
    expect(engine.getInteractionMode()).toBe('probe');

    // Setting scene to null always clears probe and resets interactionMode
    engine.setScene(null, { preserveProbe: true });
    expect(engine.hasProbe()).toBe(false);
    expect(engine.getInteractionMode()).toBe('select');
  });

  test('setViewportScene preserves probes when a vector scene replaces a grid fallback for the same board, and clears on board change', () => {
    const engine = getPcbCanvasEngine();
    const prevHash = state.geometryHash;
    const prevToken = state.boardToken;
    try {
      state.geometryHash = 'board-hash-A';
      state.boardToken = 'tok-A';
      const gridFallback = { gridOnly: true, key: 'tok-A:board-hash-A' };
      setViewportScene(engine, gridFallback);

      engine.setInteractionMode('probe');
      engine.setProbePoint(10, 15);
      engine.setProbePoint(30, 25);
      expect(engine.hasProbe()).toBe(true);

      // Late vector scene arrives for the same board: probe & mode stay intact
      setViewportScene(engine, makeBoardScene());
      expect(engine.hasProbe()).toBe(true);
      expect(engine.getProbeState().a).toMatchObject({ xMm: 10, yMm: 15 });
      expect(engine.getProbeState().b).toMatchObject({ xMm: 30, yMm: 25 });
      expect(engine.getInteractionMode()).toBe('probe');

      // Switch to a different board: probe is cleared and interactionMode resets to select
      state.geometryHash = 'board-hash-B';
      state.boardToken = 'tok-B';
      setViewportScene(engine, makeBoardScene());
      expect(engine.hasProbe()).toBe(false);
      expect(engine.getInteractionMode()).toBe('select');
    } finally {
      engine.setScene(null);
      state.geometryHash = prevHash;
      state.boardToken = prevToken;
    }
  });
});
