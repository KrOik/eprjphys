import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

const read = rel => readFileSync(new URL(rel, import.meta.url), 'utf8');

function createMock2dContext() {
  return {
    save() {},
    restore() {},
    setTransform() {},
    translate() {},
    scale() {},
    rotate() {},
    beginPath() {},
    closePath() {},
    moveTo() {},
    lineTo() {},
    arc() {},
    ellipse() {},
    rect() {},
    quadraticCurveTo() {},
    bezierCurveTo() {},
    fill() {},
    stroke() {},
    clip() {},
    clearRect() {},
    fillRect() {},
    strokeRect() {},
    fillText() {},
    strokeText() {},
    measureText(text) { return { width: String(text || '').length * 6 }; },
    drawImage() {},
    setLineDash() {},
    createLinearGradient() { return { addColorStop() {} }; },
    createRadialGradient() { return { addColorStop() {} }; },
    createImageData(w, h) {
      return { width: w, height: h, data: new Uint8ClampedArray(Math.max(1, w) * Math.max(1, h) * 4) };
    },
    putImageData() {},
    getImageData(_x, _y, w, h) {
      return { width: w, height: h, data: new Uint8ClampedArray(Math.max(1, w) * Math.max(1, h) * 4) };
    },
    globalAlpha: 1,
    globalCompositeOperation: 'source-over',
    fillStyle: '#000',
    strokeStyle: '#000',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'miter',
    font: '10px sans-serif',
    textAlign: 'left',
    textBaseline: 'alphabetic',
    imageSmoothingEnabled: true,
  };
}

function makeScene(name = 'BoardA') {
  return {
    name,
    bbox: [0, 0, 40, 30],
    outline: {
      exterior: [[0, 0], [40, 0], [40, 30], [0, 30]],
      cutouts: [],
    },
    layers: [
      { name: 'TopLayer', layer_id: 1, color: '#ff4444' },
      { name: 'BottomLayer', layer_id: 2, color: '#4488ff' },
    ],
    traces: [
      { net: 'VCC', layer: 'TopLayer', x1: 2, y1: 5, x2: 35, y2: 5, w: 0.5 },
      { net: 'GND', layer: 'TopLayer', x1: 2, y1: 15, x2: 35, y2: 15, w: 0.8 },
    ],
    pours: [
      { net: 'GND', layer: 'TopLayer', ext: [[5, 10], [20, 10], [20, 20], [5, 20]], holes: [] },
    ],
    pads: [
      { net: 'VCC', layer: 'TopLayer', x: 2, y: 5, w: 1.2, h: 1.2, shape: 'rect' },
    ],
    vias: [
      { net: 'GND', x: 10, y: 15, outer_d: 0.6, drill_d: 0.3, start_layer: 'TopLayer', end_layer: 'BottomLayer' },
    ],
    components: [
      { ref: 'U1', layer: 'TopLayer', x: 12, y: 12, w: 6, h: 4, angle: 0 },
      { ref: 'R1', layer: 'TopLayer', x: 25, y: 8, w: 2, h: 1, angle: 0 },
    ],
  };
}

function makeHeatmapOverlay() {
  const nx = 8;
  const ny = 6;
  const fieldArr = new Float32Array(nx * ny);
  for (let i = 0; i < fieldArr.length; i += 1) fieldArr[i] = i * 0.5;
  return {
    hm: {
      layer: 'TopLayer',
      nx,
      ny,
      origin_mm: [0, 0],
      step_mm: 5,
      bbox_mm: [0, 0, 40, 30],
    },
    net: 'VCC',
    mode: 'drop_mv',
    maskMode: 'copper',
    fieldArr,
    vmin: 0,
    vmax: 24,
    unit: 'mV',
    visible: true,
  };
}

let origGetContext;
let origToDataURL;

beforeEach(() => {
  origGetContext = window.HTMLCanvasElement.prototype.getContext;
  origToDataURL = window.HTMLCanvasElement.prototype.toDataURL;
  window.HTMLCanvasElement.prototype.getContext = function getContext() {
    if (!this._mockCtx) this._mockCtx = createMock2dContext();
    return this._mockCtx;
  };
  window.HTMLCanvasElement.prototype.toDataURL = function toDataURL() {
    return 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==';
  };
  document.body.innerHTML = '';
});

afterEach(() => {
  window.HTMLCanvasElement.prototype.getContext = origGetContext;
  window.HTMLCanvasElement.prototype.toDataURL = origToDataURL;
  vi.restoreAllMocks();
});

async function loadEngine() {
  vi.resetModules();
  const { PcbCanvasEngine } = await import('panel:canvas-engine');
  return PcbCanvasEngine;
}

function populateAllEngineBuffers(engine, mainCanvas) {
  engine.setScene(makeScene('BoardA'));
  engine.setHeatmapOverlay(makeHeatmapOverlay());
  engine.render(mainCanvas, { width: 320, height: 240 });
  // Populate copper mask, readback canvas, _maskSampleCache, and _maskPixels
  engine.copperPixels();
  // Populate _wideMask.canvas via gesture mask path
  engine._interacting = true;
  engine._maskKey = null;
  engine.getCopperMask();
  engine._interacting = false;
  // Populate _motion overlay attached to DOM
  engine.paintMotion((ctx) => { ctx.clearRect(0, 0, 10, 10); }, mainCanvas);
}

test('releaseBuffers zeroes and nulls all 8 offscreen canvases and allows clean re-render', async () => {
  const PcbCanvasEngine = await loadEngine();
  const host = document.createElement('div');
  const mainCanvas = document.createElement('canvas');
  host.appendChild(mainCanvas);
  document.body.appendChild(host);

  const engine = PcbCanvasEngine.create({ width: 320, height: 240 });
  populateAllEngineBuffers(engine, mainCanvas);

  const canvases = {
    boardBase: engine._boardBase,
    fieldSurface: engine._fieldSurface,
    traceLayerCanvas: engine._traceLayerCanvas,
    hmMaskCanvas: engine._hmMaskCanvas,
    wideMaskCanvas: engine._wideMask && engine._wideMask.canvas,
    maskReadbackCanvas: engine._maskReadbackCanvas,
    motion: engine._motion,
    texture: engine._texture,
    overlayOffscreen: engine.overlay.offscreen,
  };

  for (const [name, c] of Object.entries(canvases)) {
    expect(c, `${name} should be allocated`).toBeTruthy();
    expect(c.width, `${name}.width should be > 0`).toBeGreaterThan(0);
    expect(c.height, `${name}.height should be > 0`).toBeGreaterThan(0);
  }
  expect(canvases.motion.isConnected).toBe(true);
  expect(engine._maskSampleCache.size).toBeGreaterThan(0);

  engine.releaseBuffers();

  for (const [name, c] of Object.entries(canvases)) {
    expect(c.width, `${name}.width should be 0`).toBe(0);
    expect(c.height, `${name}.height should be 0`).toBe(0);
  }
  expect(canvases.motion.isConnected).toBe(false);
  expect(engine._boardBase).toBeNull();
  expect(engine._fieldSurface).toBeNull();
  expect(engine._traceLayerCanvas).toBeNull();
  expect(engine._hmMaskCanvas).toBeNull();
  expect(engine._wideMask).toBeNull();
  expect(engine._maskReadbackCanvas).toBeNull();
  expect(engine._motion).toBeNull();
  expect(engine._texture).toBeNull();
  expect(engine.overlay.offscreen).toBeNull();
  expect(engine._maskSampleCache.size).toBe(0);
  expect(engine._maskSample).toBeNull();
  expect(engine._maskPixels).toBeNull();
  expect(engine._maskPixelsKey).toBeNull();
  expect(engine._boardBaseKey).toBeNull();
  expect(engine._boardBaseMeta).toBeNull();
  expect(engine._fieldSurfaceKey).toBeNull();
  expect(engine._fieldSurfaceMeta).toBeNull();
  expect(engine._maskKey).toBeNull();
  expect(engine._overlayTexCap).toBe(0);

  // Idempotent on second call
  expect(() => engine.releaseBuffers()).not.toThrow();

  // Subsequent render repaints cleanly
  engine.render(mainCanvas, { width: 320, height: 240 });
  expect(engine._boardBase).toBeTruthy();
  expect(engine._boardBase.width).toBeGreaterThan(0);
  expect(engine._fieldSurface).toBeTruthy();
  expect(engine._fieldSurface.width).toBeGreaterThan(0);
});

test('destroy releases buffers, unbinds interaction listeners, clears scene refs, and is idempotent', async () => {
  const PcbCanvasEngine = await loadEngine();
  const host = document.createElement('div');
  const mainCanvas = document.createElement('canvas');
  host.appendChild(mainCanvas);
  document.body.appendChild(host);

  const canvasRemoveSpy = vi.spyOn(mainCanvas, 'removeEventListener');
  const windowRemoveSpy = vi.spyOn(window, 'removeEventListener');

  const engine = PcbCanvasEngine.create({ width: 320, height: 240 });
  populateAllEngineBuffers(engine, mainCanvas);
  engine.patchHitboxes = [{ idx: 0 }];
  engine.componentHitboxes = [{ ref: 'U1' }];
  const unbind = engine.bindInteractions(mainCanvas, { onCameraChange: () => {} });

  const boardBase = engine._boardBase;
  const texture = engine._texture;

  engine.destroy();

  expect(boardBase.width).toBe(0);
  expect(boardBase.height).toBe(0);
  expect(texture.width).toBe(0);
  expect(texture.height).toBe(0);
  expect(engine._boardBase).toBeNull();
  expect(engine._texture).toBeNull();

  const removedCanvasEvents = canvasRemoveSpy.mock.calls.map(c => c[0]);
  const removedWindowEvents = windowRemoveSpy.mock.calls.map(c => c[0]);
  expect(removedCanvasEvents).toEqual(expect.arrayContaining(['wheel', 'mousedown', 'auxclick', 'contextmenu', 'dblclick']));
  expect(removedWindowEvents).toEqual(expect.arrayContaining(['mousemove', 'mouseup', 'keydown']));

  expect(engine.scene).toBeNull();
  expect(engine._layerPaletteCache.size).toBe(0);
  expect(engine._layerBuckets).toBeNull();
  expect(engine._compByRef.size).toBe(0);
  expect(engine.patchHitboxes).toEqual([]);
  expect(engine.componentHitboxes).toEqual([]);
  expect(engine.overlay.hm).toBeNull();
  expect(engine.overlay.fieldArr).toBeNull();
  expect(engine.overlay.offscreen).toBeNull();

  // Safe when called twice and when caller invokes returned unbind afterwards
  expect(() => engine.destroy()).not.toThrow();
  expect(() => unbind()).not.toThrow();
});

test('setScene(null) and switching boards release previous backing stores and _texture', async () => {
  const PcbCanvasEngine = await loadEngine();
  const host = document.createElement('div');
  const mainCanvas = document.createElement('canvas');
  host.appendChild(mainCanvas);
  document.body.appendChild(host);

  const engine = PcbCanvasEngine.create({ width: 320, height: 240 });
  populateAllEngineBuffers(engine, mainCanvas);

  const prevBoardBase = engine._boardBase;
  const prevTexture = engine._texture;
  const prevFieldSurface = engine._fieldSurface;

  // Switching boards
  engine.setScene(makeScene('BoardB'));
  expect(prevBoardBase.width).toBe(0);
  expect(prevBoardBase.height).toBe(0);
  expect(prevTexture.width).toBe(0);
  expect(prevTexture.height).toBe(0);
  expect(prevFieldSurface.width).toBe(0);
  expect(engine._texture).toBeNull();
  expect(engine._boardBase).toBeNull();

  // Re-render on BoardB then clear scene to null
  engine.setHeatmapOverlay(makeHeatmapOverlay());
  engine.render(mainCanvas, { width: 320, height: 240 });
  const boardBBase = engine._boardBase;
  const boardBTexture = engine._texture;
  expect(boardBBase.width).toBeGreaterThan(0);
  expect(boardBTexture.width).toBeGreaterThan(0);

  engine.setScene(null);
  expect(boardBBase.width).toBe(0);
  expect(boardBBase.height).toBe(0);
  expect(boardBTexture.width).toBe(0);
  expect(boardBTexture.height).toBe(0);
  expect(engine._texture).toBeNull();
  expect(engine._boardBase).toBeNull();
});

test('setHeatmapOverlay(null) clears overlay buffers and _texture while preserving _boardBase', async () => {
  const PcbCanvasEngine = await loadEngine();
  const host = document.createElement('div');
  const mainCanvas = document.createElement('canvas');
  host.appendChild(mainCanvas);
  document.body.appendChild(host);

  const engine = PcbCanvasEngine.create({ width: 320, height: 240 });
  populateAllEngineBuffers(engine, mainCanvas);

  const boardBase = engine._boardBase;
  const boardBaseW = boardBase.width;
  const boardBaseH = boardBase.height;
  const texture = engine._texture;
  const fieldSurface = engine._fieldSurface;
  const hmMaskCanvas = engine._hmMaskCanvas;
  const wideMaskCanvas = engine._wideMask.canvas;
  const readbackCanvas = engine._maskReadbackCanvas;
  const motionCanvas = engine._motion;

  engine.setHeatmapOverlay(null);

  // Overlay buffers zeroed and nulled
  for (const c of [texture, fieldSurface, hmMaskCanvas, wideMaskCanvas, readbackCanvas, motionCanvas]) {
    expect(c.width).toBe(0);
    expect(c.height).toBe(0);
  }
  expect(motionCanvas.isConnected).toBe(false);
  expect(engine._texture).toBeNull();
  expect(engine.overlay.offscreen).toBeNull();
  expect(engine._fieldSurface).toBeNull();
  expect(engine._hmMaskCanvas).toBeNull();
  expect(engine._wideMask).toBeNull();
  expect(engine._maskReadbackCanvas).toBeNull();
  expect(engine._motion).toBeNull();
  expect(engine._maskSampleCache.size).toBe(0);
  expect(engine._fieldSurfaceKey).toBeNull();
  expect(engine._maskKey).toBeNull();
  expect(engine._overlayTexCap).toBe(0);

  // _boardBase stays intact
  expect(engine._boardBase).toBe(boardBase);
  expect(boardBase.width).toBe(boardBaseW);
  expect(boardBase.height).toBe(boardBaseH);
});

test('paintMotion(null, canvas) detaches, zeroes, and nulls _motion', async () => {
  const PcbCanvasEngine = await loadEngine();
  const host = document.createElement('div');
  const mainCanvas = document.createElement('canvas');
  mainCanvas.width = 200;
  mainCanvas.height = 150;
  host.appendChild(mainCanvas);
  document.body.appendChild(host);

  const engine = PcbCanvasEngine.create({ width: 200, height: 150 });
  engine.paintMotion((ctx) => { ctx.clearRect(0, 0, 10, 10); }, mainCanvas);
  const motion = engine._motion;
  expect(motion).toBeTruthy();
  expect(motion.isConnected).toBe(true);
  expect(motion.width).toBe(200);
  expect(motion.height).toBe(150);

  engine.paintMotion(null, mainCanvas);
  expect(motion.isConnected).toBe(false);
  expect(motion.width).toBe(0);
  expect(motion.height).toBe(0);
  expect(engine._motion).toBeNull();
});

test('Engine.snapshot destroys temporary engine and zeroes output canvas on success and error', async () => {
  const PcbCanvasEngine = await loadEngine();
  const createdEngines = [];
  const origCreate = PcbCanvasEngine.create;
  vi.spyOn(PcbCanvasEngine, 'create').mockImplementation((opts) => {
    const inst = origCreate(opts);
    vi.spyOn(inst, 'destroy');
    createdEngines.push(inst);
    return inst;
  });

  const createdCanvases = [];
  const origCreateElement = document.createElement.bind(document);
  vi.spyOn(document, 'createElement').mockImplementation((tag, options) => {
    const el = origCreateElement(tag, options);
    if (String(tag).toLowerCase() === 'canvas') createdCanvases.push(el);
    return el;
  });

  const scene = makeScene('SnapBoard');
  const res = PcbCanvasEngine.snapshot({ scene, layer: 'TopLayer' });
  expect(res.layer).toBe('TopLayer');
  expect(res.size_px[0]).toBeGreaterThan(0);
  expect(res.size_px[1]).toBeGreaterThan(0);
  expect(res.png.length).toBeGreaterThan(0);

  expect(createdEngines.length).toBe(1);
  expect(createdEngines[0].destroy).toHaveBeenCalledTimes(1);
  // Every canvas created during snapshot (including output canvas) must be zeroed
  expect(createdCanvases.length).toBeGreaterThan(0);
  for (const c of createdCanvases) {
    expect(c.width).toBe(0);
    expect(c.height).toBe(0);
  }

  // Error path: invalid layer throws, but temporary engine is still destroyed
  expect(() => PcbCanvasEngine.snapshot({ scene, layer: 'NoSuchLayer' })).toThrow(/Unknown layer/);
  expect(createdEngines.length).toBe(2);
  expect(createdEngines[1].destroy).toHaveBeenCalledTimes(1);
});

test('physics_comparison.js dispose destroys both comparison engines and zeroes pane canvases', async () => {
  const PcbCanvasEngine = await loadEngine();
  const createdEngines = [];
  const origCreate = PcbCanvasEngine.create;
  const engineStub = {
    create(opts) {
      const inst = origCreate(opts);
      vi.spyOn(inst, 'destroy');
      createdEngines.push(inst);
      return inst;
    },
  };

  document.body.innerHTML = [
    '<div id="stdComparison" hidden></div>',
    '<div id="stdSide"></div>',
    '<button id="stdExportTrial" hidden></button>',
    '<div id="stdRightBody"></div>',
    '<div id="rightBody"></div>',
  ].join('');

  vi.stubGlobal('$', id => document.getElementById(id));
  vi.stubGlobal('escapeHtml', String);
  vi.stubGlobal('fmtNum', (v, d = 2) => Number(v).toFixed(d));
  vi.stubGlobal('PcbCanvasEngine', engineStub);
  vi.stubGlobal('getCanvasThemeTokens', () => ({}));
  vi.stubGlobal('Bus', { on: () => () => {} });
  vi.stubGlobal('EDS', { InspectorSection: (t, b) => `<div>${t}${b}</div>` });
  vi.stubGlobal('state', { whatIfRunning: false, activeRightTab: 'patches', pcbScene: makeScene('Cmp') });
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  vi.stubGlobal('syncPatchComparisonUi', () => {});

  const { PhysicsComparison } = await import('panel:comparison');
  const patch = {
    patch_id: 'p1', kind: 'widen_trace', net: 'VCC', layer: 'TopLayer',
    x_mm: 10, y_mm: 5, current_width_mm: 0.5, target_width_mm: 1.0,
    routes_mm: [{ original: [2, 5, 35, 5, 0.5], points: [[2, 5], [35, 5]], widths: [1.0] }],
  };
  const result = {
    before: { max_drop_mv: 50, peak_j_a_per_mm2: 10, peak_temp_c: 80, peak_temp_rise_c: 55, overloaded_vias_count: 0 },
    after: { max_drop_mv: 30, peak_j_a_per_mm2: 6, peak_temp_c: 65, peak_temp_rise_c: 40, overloaded_vias_count: 0 },
    applied_patch_ids: ['p1'],
    skipped_patches: [],
  };
  const scene = makeScene('Cmp');
  const pair = PhysicsComparison.geometry(result, [patch], scene);
  expect(pair).toHaveLength(2);

  PhysicsComparison.open(result, [patch], pair, () => {});
  expect(createdEngines.length).toBe(2);
  const paneCanvases = Array.from(document.querySelectorAll('#stdComparison canvas'));
  expect(paneCanvases.length).toBe(2);
  paneCanvases.forEach((c) => {
    c.width = 400;
    c.height = 300;
  });

  PhysicsComparison.close();

  expect(createdEngines[0].destroy).toHaveBeenCalledTimes(1);
  expect(createdEngines[1].destroy).toHaveBeenCalledTimes(1);
  expect(paneCanvases[0].width).toBe(0);
  expect(paneCanvases[0].height).toBe(0);
  expect(paneCanvases[1].width).toBe(0);
  expect(paneCanvases[1].height).toBe(0);
});

test('silkscreen_workbench.js close releases boardEngine buffers and reopens cleanly', async () => {
  const PcbCanvasEngine = await loadEngine();
  let createdBoardEngine = null;
  const origCreate = PcbCanvasEngine.create;
  vi.stubGlobal('PcbCanvasEngine', {
    create(opts) {
      const inst = origCreate(opts);
      vi.spyOn(inst, 'releaseBuffers');
      createdBoardEngine = inst;
      return inst;
    },
  });
  vi.stubGlobal('$', id => document.getElementById(id));
  vi.stubGlobal('hideBanner', () => {});
  vi.stubGlobal('showBanner', () => {});
  vi.stubGlobal('escapeHtml', String);
  vi.stubGlobal('Bus', { on: () => () => {}, emit: () => {} });
  vi.stubGlobal('Router', { current: () => 'physics', go: () => {} });
  vi.stubGlobal('getCanvasThemeTokens', () => ({}));
  vi.stubGlobal('currentPcbScene', () => makeScene('SilkBoard'));

  const silkHtml = read('../iframe/src/html/silkscreen_workbench.html');
  document.body.innerHTML = [
    '<div class="eds-body"></div>',
    '<div id="edsRail"><button id="btnRailSilkscreen" data-ws="silkscreen"></button></div>',
    silkHtml,
  ].join('');

  const { SilkscreenWorkbench } = await import('panel:silkscreen-audit');
  expect(createdBoardEngine).toBeTruthy();

  const canvas = document.createElement('canvas');
  document.body.appendChild(canvas);
  SilkscreenWorkbench.open();
  expect(SilkscreenWorkbench.isOpen()).toBe(true);
  if (!createdBoardEngine._boardBase) {
    createdBoardEngine.setScene(makeScene('SilkBoard'));
    createdBoardEngine.render(canvas, { width: 300, height: 200 });
  }
  const savedBase = createdBoardEngine._boardBase;
  expect(savedBase.width).toBeGreaterThan(0);

  createdBoardEngine.releaseBuffers.mockClear();
  SilkscreenWorkbench.close();
  expect(SilkscreenWorkbench.isOpen()).toBe(false);
  expect(createdBoardEngine.releaseBuffers).toHaveBeenCalledTimes(1);
  expect(savedBase.width).toBe(0);
  expect(savedBase.height).toBe(0);

  // Reopen and re-render cleanly
  SilkscreenWorkbench.open();
  expect(SilkscreenWorkbench.isOpen()).toBe(true);
  expect(() => createdBoardEngine.render(canvas, { width: 300, height: 200 })).not.toThrow();
  expect(createdBoardEngine._boardBase).toBeTruthy();
  expect(createdBoardEngine._boardBase.width).toBeGreaterThan(0);
});

test('about_scale_preview.js closeScalePreview releases pcbEngine buffers while keeping overrides intact', async () => {
  const PcbCanvasEngine = await loadEngine();
  let createdPcbEngine = null;
  const origCreate = PcbCanvasEngine.create;
  vi.stubGlobal('PcbCanvasEngine', {
    create(opts) {
      const inst = origCreate(opts);
      vi.spyOn(inst, 'releaseBuffers');
      createdPcbEngine = inst;
      return inst;
    },
  });
  vi.stubGlobal('state', { pcbScene: makeScene('ScaleBoard') });

  document.body.innerHTML = '<div id="scalePreviewRoot"></div>';
  const scripts = [
    'core_utils.js',
    'about_modal.js',
    'about_geometry_utils.js',
    'about_scale_preview_scene.js',
    'about_scale_preview_view.js',
    'about_scale_preview.js',
  ].map(name => read('../iframe/src/js/' + name)).join('\n');
  const factory = new Function(scripts + '\nreturn AboutScalePreview;');
  const preview = factory();

  // Trigger engine creation and render
  preview.open();
  expect(createdPcbEngine).toBeTruthy();
  const customDrawRulers = createdPcbEngine._drawRulers;
  const customComputeLod = createdPcbEngine._computeLod;

  const canvas = document.createElement('canvas');
  document.body.appendChild(canvas);
  if (!createdPcbEngine._boardBase) {
    createdPcbEngine.setScene(makeScene('ScaleBoard'));
    createdPcbEngine.render(canvas, { width: 300, height: 200 });
  }
  const savedBase = createdPcbEngine._boardBase;
  expect(savedBase.width).toBeGreaterThan(0);

  createdPcbEngine.releaseBuffers.mockClear();
  preview.close();
  expect(createdPcbEngine.releaseBuffers).toHaveBeenCalledTimes(1);
  expect(savedBase.width).toBe(0);
  expect(savedBase.height).toBe(0);
  expect(createdPcbEngine._boardBase).toBeNull();

  // Custom overrides preserved and reopen renders cleanly
  expect(createdPcbEngine._drawRulers).toBe(customDrawRulers);
  expect(createdPcbEngine._computeLod).toBe(customComputeLod);
  expect(() => preview.open()).not.toThrow();
  expect(() => createdPcbEngine.render(canvas, { width: 300, height: 200 })).not.toThrow();
  expect(createdPcbEngine._boardBase).toBeTruthy();
  expect(createdPcbEngine._boardBase.width).toBeGreaterThan(0);
  preview.close();
});
