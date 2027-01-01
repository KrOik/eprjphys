import { beforeEach, describe, expect, test, vi } from 'vitest';
import {
  Bus,
  PcbCanvasEngine,
  getPcbCanvasEngine,
  createThermalCanvas,
} from 'panel:thermal-canvas';
import panelHtml from '../iframe/src/html/physics_thermal.html?raw';

function make4LayerScene() {
  return {
    bbox: [0, 0, 40, 30],
    layers: [
      { name: 'TopLayer', layer_id: 1 },
      { name: 'Inner1', layer_id: 3 },
      { name: 'Inner2', layer_id: 4 },
      { name: 'BottomLayer', layer_id: 2 },
    ],
    outline: {
      exterior: [[0, 0], [40, 0], [40, 30], [0, 30]],
      cutouts: [],
    },
    vias: [],
    pads: [],
    traces: [],
    pours: [],
    components: [],
  };
}

function make4LayerThermalResult(tempOffset = 0) {
  const nx = 40;
  const ny = 30;
  const dx = 1.0;
  const origin = [0, 0];
  const layerNames = ['TopLayer', 'Inner1', 'Inner2', 'BottomLayer'];
  const layerZ = [0.0175, 0.5, 1.1, 1.5825];
  const fields = layerNames.map((name, li) => {
    const z = layerZ[li];
    const arr = new Array(nx * ny);
    for (let iy = 0; iy < ny; iy += 1) {
      for (let ix = 0; ix < nx; ix += 1) {
        const x = origin[0] + (ix + 0.5) * dx;
        const y = origin[1] + (iy + 0.5) * dx;
        // Linear T(x, y, z) = 40 + 0.5*x + 0.2*y - 6*z + tempOffset
        arr[iy * nx + ix] = Number((40 + 0.5 * x + 0.2 * y - 6 * z + tempOffset).toFixed(4));
      }
    }
    return { layer: name, z_mm: z, temp_c: arr };
  });
  return {
    nx,
    ny,
    dx_mm: dx,
    origin_mm: origin,
    layer_names: layerNames,
    layer_z_mm: layerZ,
    fields,
    devices: [],
    min_temp_c: 30 + tempOffset,
    peak_temp_c: 70 + tempOffset,
    solved_ambient_c: 25,
  };
}

function makeMock2dContext() {
  const ops = [];
  const noop = () => {};
  return {
    ops,
    save: noop,
    restore: noop,
    scale: noop,
    beginPath: noop,
    closePath: noop,
    moveTo: noop,
    lineTo: noop,
    arc: noop,
    rect: noop,
    fill: noop,
    clip: noop,
    stroke: () => { ops.push('stroke'); },
    fillRect: () => { ops.push('fillRect'); },
    strokeRect: noop,
    clearRect: noop,
    translate: noop,
    rotate: noop,
    setTransform: noop,
    setLineDash: noop,
    drawImage: () => { ops.push('drawImage'); },
    createImageData: (w, h) => ({ width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }),
    putImageData: noop,
    getImageData: (x, y, w, h) => ({ width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }),
    createLinearGradient: () => {
      ops.push('createLinearGradient');
      return { addColorStop: noop };
    },
    measureText: (t) => ({ width: String(t).length * 6.5 }),
    fillText: (text) => { ops.push('fillText:' + String(text)); },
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

describe('Thermal multilayer Z-stack hover, cross-layer probes, persistent pins, and 2D cross-section drawer', () => {
  beforeEach(() => {
    document.body.innerHTML = panelHtml;
    const study = document.getElementById('thermalStudy');
    if (study) study.hidden = false;
    vi.spyOn(window.HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => makeMock2dContext());
    const canvas = document.getElementById('thCanvas');
    if (canvas) {
      Object.defineProperty(canvas, 'offsetParent', { value: document.body, configurable: true });
      Object.defineProperty(canvas, 'clientWidth', { value: 400, configurable: true });
      Object.defineProperty(canvas, 'clientHeight', { value: 300, configurable: true });
      const rect = {
        left: 0, top: 0, right: 400, bottom: 300, width: 400, height: 300, x: 0, y: 0, toJSON() {},
      };
      canvas.getBoundingClientRect = () => rect;
      if (canvas.parentElement) canvas.parentElement.getBoundingClientRect = () => rect;
    }
    const secCanvas = document.getElementById('thSectionCanvas');
    if (secCanvas) {
      Object.defineProperty(secCanvas, 'clientWidth', { value: 520, configurable: true });
      Object.defineProperty(secCanvas, 'clientHeight', { value: 148, configurable: true });
    }
    vi.stubGlobal('requestAnimationFrame', (fn) => { fn(0); return 1; });
    vi.stubGlobal('cancelAnimationFrame', () => {});
  });

  test('multilayer hover displays per-layer Z-stack temperatures, top-to-bottom delta, and gradient', () => {
    const view = createThermalCanvas(() => {}, {});
    const scene = make4LayerScene();
    const res = make4LayerThermalResult(0);
    const engine = getPcbCanvasEngine();
    view.update(scene, res, 0, [], null);

    const stack = view.sampleBoardStack(20, 15);
    expect(stack.layers).toHaveLength(4);
    expect(stack.layers[0].layer).toBe('TopLayer');
    expect(stack.layers[3].layer).toBe('BottomLayer');
    expect(stack.deltaZ).toBeCloseTo(6 * (1.5825 - 0.0175), 2);
    expect(stack.gradZ).toBeCloseTo(6.0, 2);

    const [sx, sy] = engine.worldToScreen(20, 15);
    const canvas = document.getElementById('thCanvas');
    canvas.dispatchEvent(new window.MouseEvent('mousemove', { clientX: sx, clientY: sy, buttons: 0 }));

    const readoutText = document.getElementById('thReadout').textContent || '';
    expect(readoutText).toContain('L1');
    expect(readoutText).toContain('L4');
    expect(readoutText).toContain('ΔZ');
    expect(readoutText).toContain('°C/mm');
  });

  test('cross-layer A and B pins preserve their own layers and compute cross-layer delta', () => {
    const view = createThermalCanvas(() => {}, {});
    const scene = make4LayerScene();
    const res = make4LayerThermalResult(0);
    view.update(scene, res, 0, [], null);

    const engine = getPcbCanvasEngine();
    engine.setInteractionMode('probe');

    // Click A on TopLayer at (20, 15)
    engine.setProbePoint(20, 15, { layer: 'TopLayer', layerIndex: 0 });
    // Switch to BottomLayer (index 3) and click B at the exact same (20, 15)
    view.update(scene, res, 3, [], null);
    engine.setProbePoint(20, 15, { layer: 'BottomLayer', layerIndex: 3 });

    const meas = engine.getProbeMeasurement({
      unit: '°C',
      sampleFn: (x, y, pt) => ({
        value: view.sampleBoardTemp(x, y, pt),
        unit: '°C',
        onCopper: true,
      }),
    });
    expect(meas.isCrossLayer).toBe(true);
    expect(meas.a.layer).toBe('TopLayer');
    expect(meas.a.layerIndex).toBe(0);
    expect(meas.b.layer).toBe('BottomLayer');
    expect(meas.b.layerIndex).toBe(3);
    // B (BottomLayer) is cooler than A (TopLayer) by ~6 * 1.565 = 9.39 °C
    expect(meas.delta).toBeCloseTo(-6 * (1.5825 - 0.0175), 1);

    // Refresh readout and verify cross-layer tags appear in footer
    view.update(scene, res, 3, [], null);
    const probeText = document.getElementById('thProbeMetrics').textContent || '';
    expect(probeText).toContain('TopLayer');
    expect(probeText).toContain('BottomLayer');
  });

  test('named persistent pins survive layer switches and thermal re-solves', () => {
    const view = createThermalCanvas(() => {}, {});
    const scene = make4LayerScene();
    const res1 = make4LayerThermalResult(0);
    const engine = getPcbCanvasEngine();
    view.update(scene, res1, 0, [], null);
    const pinTop = engine.addProbePin(10, 10, { name: 'MOSFET_Top', layer: 'TopLayer', layerIndex: 0 });
    const pinBot = engine.addProbePin(10, 10, { name: 'Pour_Bot', layer: 'BottomLayer', layerIndex: 3 });
    expect(pinTop.name).toBe('MOSFET_Top');
    expect(pinBot.name).toBe('Pour_Bot');

    // Switch layers and clear ephemeral A/B probe -> persistent pins must remain
    engine.clearProbe();
    view.update(scene, res1, 2, [], null);
    expect(engine.getProbePins()).toHaveLength(2);
    expect(document.getElementById('thSectionPins').textContent).toContain('MOSFET_Top');
    expect(document.getElementById('thSectionPins').textContent).toContain('Pour_Bot');

    // Re-solve with +10 °C hotter board on same scene -> pins persist and temperatures update
    const res2 = make4LayerThermalResult(10);
    view.update(scene, res2, 2, [], null);
    expect(engine.getProbePins()).toHaveLength(2);
    const topExpected = view.sampleBoardTemp(10, 10, { layer: 'TopLayer' });
    expect(document.getElementById('thSectionPins').textContent).toContain(topExpected.toFixed(1) + ' °C');

    // Remove one pin
    expect(engine.removeProbePin(pinTop.id)).toBe(true);
    expect(engine.getProbePins()).toHaveLength(1);
  });

  test('cross-section drawer toggles 1D/2D modes, renders via 2D Canvas, and exports CSV', () => {
    const mockCtx = makeMock2dContext();
    const secCanvas = document.getElementById('thSectionCanvas');
    secCanvas.getContext = vi.fn(() => mockCtx);

    const downloads = [];
    vi.stubGlobal('downloadTextBlob', (text, filename) => {
      downloads.push({ text, filename });
    });

    const view = createThermalCanvas(() => {}, {});
    const scene = make4LayerScene();
    const res = make4LayerThermalResult(0);
    view.update(scene, res, 0, [], null);

    const engine = getPcbCanvasEngine();
    engine.setProbePoint(5, 10, { layer: 'TopLayer', layerIndex: 0 });
    engine.setProbePoint(35, 10, { layer: 'TopLayer', layerIndex: 0 });
    view.update(scene, res, 0, [], null);

    // Drawer starts collapsed
    const drawer = document.getElementById('thSectionDrawer');
    const toggleBtn = document.getElementById('thSectionToggle');
    expect(drawer.hidden).toBe(true);
    expect(toggleBtn.getAttribute('aria-expanded')).toBe('false');

    // Toggle open (2D mode by default)
    toggleBtn.click();
    expect(drawer.hidden).toBe(false);
    expect(toggleBtn.getAttribute('aria-expanded')).toBe('true');
    expect(secCanvas.getContext).toHaveBeenCalledWith('2d');
    expect(mockCtx.ops).toContain('fillRect');

    // Export 2D CSV
    const exportBtn = document.getElementById('thSectionExportCsv');
    expect(exportBtn.disabled).toBe(false);
    exportBtn.click();
    expect(downloads).toHaveLength(1);
    expect(downloads[0].filename).toBe('thermal_cross_section.csv');
    expect(downloads[0].text).toContain('TopLayer_z0.0175mm_C');
    expect(downloads[0].text).toContain('BottomLayer_z1.5825mm_C');

    // Switch to 1D mode and export 1D CSV
    document.getElementById('thSectionMode1d').click();
    expect(view.sectionDrawer.getMode()).toBe('1d');
    expect(mockCtx.ops).toContain('stroke');
    exportBtn.click();
    expect(downloads).toHaveLength(2);
    expect(downloads[1].filename).toBe('thermal_profile.csv');
    expect(downloads[1].text.split('\n')[0]).toBe('s_mm,x_mm,y_mm,TopLayer_z0.0175mm_C');
  });

  test('unchanged pan/zoom redraws trigger 0 sampleScalar, 0 replaceChildren, and 0 section canvas draws while closed or open', () => {
    const mockCtx = makeMock2dContext();
    const secCanvas = document.getElementById('thSectionCanvas');
    secCanvas.getContext = vi.fn(() => mockCtx);

    const view = createThermalCanvas(() => {}, {});
    const scene = make4LayerScene();
    const res = make4LayerThermalResult(0);
    view.update(scene, res, 0, [], null);

    const engine = getPcbCanvasEngine();
    engine.setProbePoint(5, 10, { layer: 'TopLayer', layerIndex: 0 });
    engine.setProbePoint(35, 10, { layer: 'TopLayer', layerIndex: 0 });
    engine.addProbePin(10, 10, { name: 'P1', layer: 'TopLayer', layerIndex: 0 });
    engine.addProbePin(25, 20, { name: 'P2', layer: 'BottomLayer', layerIndex: 3 });
    view.update(scene, res, 0, [], null);

    const pinsBar = document.getElementById('thSectionPins');
    const replaceSpy = vi.spyOn(pinsBar, 'replaceChildren');
    const sampleSpy = vi.spyOn(PcbCanvasEngine, 'sampleScalar');
    const canvas = document.getElementById('thCanvas');

    // Closed state: pan/zoom wheel events and fit() redraws do no slice sampling, pin DOM churn, or canvas draws
    mockCtx.ops.length = 0;
    for (let i = 0; i < 5; i += 1) {
      canvas.dispatchEvent(new window.WheelEvent('wheel', { deltaY: -60, clientX: 200, clientY: 150, bubbles: true, cancelable: true }));
    }
    view.fit();
    expect(sampleSpy).not.toHaveBeenCalled();
    expect(replaceSpy).not.toHaveBeenCalled();
    expect(mockCtx.ops.filter(op => op === 'fillRect' || op === 'drawImage')).toHaveLength(0);

    // Lazy CSV export and getLastSlice() still work while closed
    const downloads = [];
    vi.stubGlobal('downloadTextBlob', (text, filename) => { downloads.push({ text, filename }); });
    const csvWhileClosed = view.sectionDrawer.exportCsv();
    expect(csvWhileClosed).toContain('TopLayer_z0.0175mm_C');
    expect(downloads).toHaveLength(1);
    expect(view.sectionDrawer.getLastSlice()).not.toBeNull();

    // Open the drawer (2D mode): should paint once using batched drawImage + gradient colorbar
    sampleSpy.mockClear();
    replaceSpy.mockClear();
    mockCtx.ops.length = 0;
    document.getElementById('thSectionToggle').click();
    expect(mockCtx.ops.filter(op => op === 'drawImage')).toHaveLength(1);
    expect(mockCtx.ops.filter(op => op === 'createLinearGradient')).toHaveLength(1);
    expect(mockCtx.ops.filter(op => op === 'fillRect')).toHaveLength(2);

    // Open state: unchanged pan/zoom redraws and identical update() calls trigger 0 sampling, 0 DOM churn, 0 canvas draws
    sampleSpy.mockClear();
    replaceSpy.mockClear();
    mockCtx.ops.length = 0;
    for (let i = 0; i < 5; i += 1) {
      canvas.dispatchEvent(new window.WheelEvent('wheel', { deltaY: 60, clientX: 200, clientY: 150, bubbles: true, cancelable: true }));
    }
    view.fit();
    expect(sampleSpy).not.toHaveBeenCalled();
    expect(replaceSpy).not.toHaveBeenCalled();
    expect(mockCtx.ops.filter(op => op === 'fillRect' || op === 'drawImage')).toHaveLength(0);

    // Redundant sectionDrawer.draw() with unchanged state also skips all work
    view.sectionDrawer.draw();
    expect(sampleSpy).not.toHaveBeenCalled();
    expect(replaceSpy).not.toHaveBeenCalled();
    expect(mockCtx.ops.filter(op => op === 'fillRect' || op === 'drawImage')).toHaveLength(0);
    view.dispose();
  });

  test('changed layer, scale, resize, theme, and btnThPinProbe invalidate caches and paint once per change', () => {
    const mockCtx = makeMock2dContext();
    const secCanvas = document.getElementById('thSectionCanvas');
    secCanvas.getContext = vi.fn(() => mockCtx);

    const view = createThermalCanvas(() => {}, {});
    const scene = make4LayerScene();
    const res = make4LayerThermalResult(0);
    view.update(scene, res, 0, [], null);

    const engine = getPcbCanvasEngine();
    engine.setProbePoint(5, 10, { layer: 'TopLayer', layerIndex: 0 });
    engine.setProbePoint(35, 10, { layer: 'TopLayer', layerIndex: 0 });

    // Clicking btnThPinProbe adds pins, opens drawer, and paints once (not 3x)
    const pinsBar = document.getElementById('thSectionPins');
    const replaceSpy = vi.spyOn(pinsBar, 'replaceChildren');
    const csSpy = vi.spyOn(window, 'getComputedStyle');
    mockCtx.ops.length = 0;
    document.getElementById('btnThPinProbe').click();
    expect(view.sectionDrawer.isOpen()).toBe(true);
    expect(replaceSpy).toHaveBeenCalledTimes(1);
    expect(mockCtx.ops.filter(op => op === 'drawImage')).toHaveLength(1);
    expect(mockCtx.ops.filter(op => op === 'fillRect')).toHaveLength(2);
    expect(csSpy).toHaveBeenCalledTimes(1);

    // Active layer switch repaints once and reuses cached theme colors
    mockCtx.ops.length = 0;
    csSpy.mockClear();
    view.update(scene, res, 3, [], null);
    expect(mockCtx.ops.filter(op => op === 'drawImage')).toHaveLength(1);
    expect(csSpy).not.toHaveBeenCalled();

    // Scale bounds change repaints once
    mockCtx.ops.length = 0;
    view.sectionDrawer.update({ scaleLow: 20, scaleHigh: 95 });
    expect(mockCtx.ops.filter(op => op === 'drawImage')).toHaveLength(1);
    expect(csSpy).not.toHaveBeenCalled();

    // Panel resize invalidates paint key and repaints once
    mockCtx.ops.length = 0;
    Object.defineProperty(secCanvas, 'clientWidth', { value: 640, configurable: true });
    window.dispatchEvent(new window.Event('resize'));
    expect(mockCtx.ops.filter(op => op === 'drawImage')).toHaveLength(1);
    expect(csSpy).not.toHaveBeenCalled();

    // Theme change invalidates theme cache, re-reads getComputedStyle, and repaints once
    mockCtx.ops.length = 0;
    csSpy.mockClear();
    Bus.emit('theme', 'light');
    expect(csSpy).toHaveBeenCalled();
    expect(mockCtx.ops.filter(op => op === 'drawImage')).toHaveLength(1);

    // Subsequent layer switch reuses the newly cached theme colors (0 getComputedStyle calls)
    mockCtx.ops.length = 0;
    csSpy.mockClear();
    view.update(scene, res, 0, [], null);
    expect(csSpy).not.toHaveBeenCalled();
    expect(mockCtx.ops.filter(op => op === 'drawImage')).toHaveLength(1);

    // Direct invalidateTheme() invalidates sectionDrawer cache so next draw() re-reads getComputedStyle once
    mockCtx.ops.length = 0;
    csSpy.mockClear();
    view.sectionDrawer.invalidateTheme();
    view.sectionDrawer.draw();
    expect(csSpy).toHaveBeenCalledTimes(1);
    expect(mockCtx.ops.filter(op => op === 'drawImage')).toHaveLength(1);

    view.dispose();
  });
});
