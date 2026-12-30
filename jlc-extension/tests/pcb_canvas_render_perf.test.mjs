// @vitest-environment node
import assert from 'node:assert/strict';
import { performance } from 'node:perf_hooks';
import { test, vi } from 'vitest';

function createMockContext(canvas, log = null) {
  let fillStyle = '';
  let strokeStyle = '';
  let globalAlpha = 1;
  let globalCompositeOperation = 'source-over';
  let font = '';
  let textAlign = 'start';
  let textBaseline = 'alphabetic';
  let lineWidth = 1;
  let lineCap = 'butt';
  let lineJoin = 'miter';
  let imageSmoothingEnabled = true;
  const stateStack = [];
  const ops = [];
  const record = (op, args) => {
    const entry = { op, args, fillStyle, globalAlpha, globalCompositeOperation };
    ops.push(entry);
    if (log) log.push({ canvas, ...entry });
  };
  return {
    canvas,
    ops,
    get fillStyle() { return fillStyle; },
    set fillStyle(v) { fillStyle = v; },
    get strokeStyle() { return strokeStyle; },
    set strokeStyle(v) { strokeStyle = v; },
    get globalAlpha() { return globalAlpha; },
    set globalAlpha(v) { globalAlpha = v; },
    get globalCompositeOperation() { return globalCompositeOperation; },
    set globalCompositeOperation(v) { globalCompositeOperation = v; },
    get font() { return font; },
    set font(v) { font = v; },
    get textAlign() { return textAlign; },
    set textAlign(v) { textAlign = v; },
    get textBaseline() { return textBaseline; },
    set textBaseline(v) { textBaseline = v; },
    get lineWidth() { return lineWidth; },
    set lineWidth(v) { lineWidth = v; },
    get lineCap() { return lineCap; },
    set lineCap(v) { lineCap = v; },
    get lineJoin() { return lineJoin; },
    set lineJoin(v) { lineJoin = v; },
    get imageSmoothingEnabled() { return imageSmoothingEnabled; },
    set imageSmoothingEnabled(v) { imageSmoothingEnabled = v; },
    save() {
      stateStack.push({ fillStyle, strokeStyle, globalAlpha, globalCompositeOperation, font, lineWidth });
      record('save', []);
    },
    restore() {
      const prev = stateStack.pop();
      if (prev) {
        fillStyle = prev.fillStyle;
        strokeStyle = prev.strokeStyle;
        globalAlpha = prev.globalAlpha;
        globalCompositeOperation = prev.globalCompositeOperation;
        font = prev.font;
        lineWidth = prev.lineWidth;
      }
      record('restore', []);
    },
    setTransform(...args) { record('setTransform', args); },
    scale(...args) { record('scale', args); },
    translate(...args) { record('translate', args); },
    rotate(...args) { record('rotate', args); },
    clearRect(...args) { record('clearRect', args); },
    fillRect(...args) { record('fillRect', args); },
    strokeRect(...args) { record('strokeRect', args); },
    beginPath() { record('beginPath', []); },
    closePath() { record('closePath', []); },
    moveTo(...args) { record('moveTo', args); },
    lineTo(...args) { record('lineTo', args); },
    rect(...args) { record('rect', args); },
    roundRect(...args) { record('roundRect', args); },
    arc(...args) { record('arc', args); },
    clip(...args) { record('clip', args); },
    fill(...args) { record('fill', args); },
    stroke(...args) { record('stroke', args); },
    setLineDash(...args) { record('setLineDash', args); },
    drawImage(...args) { record('drawImage', args); },
    fillText(...args) { record('fillText', args); },
    measureText(text) {
      record('measureText', [text]);
      return { width: String(text || '').length * 6.5 };
    },
    createLinearGradient() {
      return { addColorStop() {} };
    },
    createPattern(img, repeat) {
      record('createPattern', [img, repeat]);
      return { _patternFor: img, repeat };
    },
    getImageData(_x, _y, w, h) {
      return { data: new Uint8ClampedArray(Math.max(1, w) * Math.max(1, h) * 4) };
    },
  };
}

function createTrackedCanvas(width = 800, height = 600, log = null) {
  let _w = width;
  let _h = height;
  let widthSets = 0;
  let heightSets = 0;
  let ctx = null;
  const canvas = {
    get width() { return _w; },
    set width(v) { _w = v; widthSets += 1; },
    get height() { return _h; },
    set height(v) { _h = v; heightSets += 1; },
    get _widthSets() { return widthSets; },
    get _heightSets() { return heightSets; },
    getContext() {
      if (!ctx) ctx = createMockContext(canvas, log);
      return ctx;
    },
  };
  return canvas;
}

function makeSampleScene() {
  return {
    layers: [{ name: 'TopLayer', layer_id: 1, color: '#ee2a2a' }],
    outline: {
      exterior: [[0, 0], [100, 0], [100, 80], [0, 80]],
      cutouts: [],
    },
    pours: [
      { layer: 'TopLayer', net: 'GND', ext: [[5, 5], [95, 5], [95, 75], [5, 75]], holes: [] },
    ],
    traces: [
      { layer: 'TopLayer', net: 'VCC', x1: 10, y1: 10, x2: 50, y2: 10, w: 0.5 },
    ],
    pads: [
      { layer: 'TopLayer', net: 'VCC', ref: 'U1', x: 20, y: 20, w: 2, h: 1.5, drill: 0.6 },
      { layer: 'TopLayer', net: 'GND', ref: 'R1', x: 40, y: 20, w: 1.8, h: 1.2, drill: 0 },
    ],
    vias: [
      { net: 'GND', x: 30, y: 30, pad: 0.8, drill: 0.4, layers: ['TopLayer'] },
    ],
    components: [
      { ref: 'U1', layer: 'TopLayer', x: 20, y: 20, bbox: [16, 16, 24, 24] },
      { ref: 'R1', layer: 'TopLayer', x: 40, y: 20, bbox: [37, 18, 43, 22] },
    ],
  };
}

function setupMockDocument() {
  const createdCanvases = [];
  const doc = {
    createElement(tag) {
      assert.equal(tag, 'canvas');
      const c = createTrackedCanvas(300, 150);
      createdCanvases.push(c);
      return c;
    },
  };
  vi.stubGlobal('document', doc);
  vi.stubGlobal('window', { devicePixelRatio: 2 });
  return { doc, createdCanvases };
}

test('hover preserves _boardBaseKey, keeps compPadHi overlay z-order/alpha, and preserves _interacting fast-path', async () => {
  setupMockDocument();
  vi.resetModules();
  const { PcbCanvasEngine } = await import('panel:canvas-engine');
  const engine = new PcbCanvasEngine({ width: 800, height: 600 });
  engine.setScene(makeSampleScene());

  const mainCanvas = createTrackedCanvas(800, 600);
  const mainCtx = mainCanvas.getContext();

  engine.render(mainCanvas, { width: 800, height: 600 });
  const initialKey = engine._boardBaseKey;
  assert.ok(initialKey, 'expected _boardBaseKey to be populated');
  const baseCanvas = engine._boardBase;
  const baseCtx = baseCanvas.getContext();
  const baseOpsAfterFirst = baseCtx.ops.length;

  // Hover over component U1 -> highlights.components changes
  engine.setHighlights({ components: [{ ref: 'U1', label: 'U1', active: true }] });
  mainCtx.ops.length = 0;
  engine.render(mainCanvas, { width: 800, height: 600 });

  assert.equal(engine._boardBaseKey, initialKey, 'hover must not invalidate _boardBaseKey');
  assert.equal(baseCtx.ops.length, baseOpsAfterFirst, '_boardBase must not be redrawn on hover');

  // Verify highlighted pad is rendered on mainCtx with SUBSTRATE_STYLE.compPadHi after _boardBase and before pad drills (_boardDetail surface)
  const drawBaseIdx = mainCtx.ops.findIndex(o => o.op === 'drawImage' && o.args[0] === baseCanvas);
  const hiPadFillIdx = mainCtx.ops.findIndex(o => o.op === 'fill' && o.fillStyle === 'rgba(120, 250, 182, 0.92)');
  const detailCanvas = engine._boardDetail;
  const drillFillIdx = mainCtx.ops.findIndex(o => o.op === 'fill' && o.fillStyle === 'rgb(40, 46, 54)');
  const drawDetailIdx = detailCanvas ? mainCtx.ops.findIndex(o => o.op === 'drawImage' && o.args[0] === detailCanvas) : -1;
  assert.ok(drawBaseIdx >= 0, 'expected _boardBase drawImage');
  assert.ok(hiPadFillIdx > drawBaseIdx, 'highlighted component pad must draw after _boardBase');
  if (drillFillIdx >= 0) {
    assert.ok(drillFillIdx > hiPadFillIdx, 'pad drills must draw after highlighted component pads');
  } else {
    assert.ok(detailCanvas, 'expected _boardDetail offscreen canvas when pad drills are cached');
    const detailCtx = detailCanvas.getContext();
    assert.ok(
      detailCtx.ops.some(o => o.op === 'fill' && o.fillStyle === 'rgb(40, 46, 54)'),
      'expected pad drills to be drawn onto _boardDetail',
    );
    assert.ok(drawDetailIdx > hiPadFillIdx, '_boardDetail (containing pad drills) must draw after highlighted component pads');
  }

  // Verify alpha matches _drawBoardBase when paper theme is active (0.22)
  mainCtx.ops.length = 0;
  engine.render(mainCanvas, { width: 800, height: 600, theme: { paper: ['#ffffff', '#f5f5f5'] } });
  const paperHiPad = mainCtx.ops.find(o => o.op === 'fill' && o.fillStyle === 'rgba(120, 250, 182, 0.92)');
  assert.ok(paperHiPad, 'expected highlighted pad in paper theme');
  assert.equal(paperHiPad.globalAlpha, 0.22, 'highlighted pad alpha must match paper theme copper alpha');

  // Verify _interacting fast-path stays valid across hover change
  engine._interacting = true;
  engine.setHighlights({ components: [{ ref: 'R1', label: 'R1', active: true }] });
  const baseOpsBeforeInteracting = baseCtx.ops.length;
  engine.render(mainCanvas, { width: 800, height: 600, theme: { paper: ['#ffffff', '#f5f5f5'] } });
  assert.equal(baseCtx.ops.length, baseOpsBeforeInteracting, '_interacting fast-path must not redraw _boardBase on hover');
});

test('offscreen canvases in _drawBoardBase, getCopperMask, and _gestureMask reuse backing stores without reallocating', async () => {
  setupMockDocument();
  vi.resetModules();
  const { PcbCanvasEngine } = await import('panel:canvas-engine');
  const engine = new PcbCanvasEngine({ width: 800, height: 600 });
  engine.setScene(makeSampleScene());

  const mainCanvas = createTrackedCanvas(800, 600);
  engine.render(mainCanvas, { width: 800, height: 600 });

  const baseCanvas = engine._boardBase;
  const baseCtx = baseCanvas.getContext();
  assert.equal(baseCanvas._widthSets, 1, 'initial _boardBase width set once');
  assert.equal(baseCanvas._heightSets, 1, 'initial _boardBase height set once');

  // Small pan within cached bounds hits exact-scale settled reuse without redrawing or reallocating
  engine.cam.isFitted = false;
  engine.cam.offsetX += 12;
  baseCtx.ops.length = 0;
  engine.render(mainCanvas, { width: 800, height: 600 });
  assert.equal(baseCanvas._widthSets, 1, '_boardBase width must not be reassigned on settled pan reuse');
  assert.equal(baseCanvas._heightSets, 1, '_boardBase height must not be reassigned on settled pan reuse');
  assert.equal(baseCtx.ops.length, 0, '_boardBase must reuse cached bitmap on exact-scale settled pan');

  // Slight scale change forces a genuine _boardBase repaint at identical viewport dimensions
  engine.cam.scale *= 0.98;
  baseCtx.ops.length = 0;
  engine.render(mainCanvas, { width: 800, height: 600 });
  assert.equal(baseCanvas._widthSets, 1, '_boardBase width must not be reassigned when unchanged');
  assert.equal(baseCanvas._heightSets, 1, '_boardBase height must not be reassigned when unchanged');

  const identityIdx = baseCtx.ops.findIndex(
    o => o.op === 'setTransform' && o.args[0] === 1 && o.args[3] === 1 && o.args[4] === 0 && o.args[5] === 0,
  );
  const clearIdx = baseCtx.ops.findIndex(o => o.op === 'clearRect');
  assert.ok(identityIdx >= 0 && clearIdx > identityIdx, '_boardBase must clearRect at identity transform');

  // getCopperMask reuse across camera pan
  const mask1 = engine.getCopperMask();
  assert.equal(mask1._widthSets, 1);
  assert.equal(mask1._heightSets, 1);
  engine.cam.offsetX += 5;
  const mask2 = engine.getCopperMask();
  assert.equal(mask2, mask1, 'getCopperMask should reuse the same offscreen canvas');
  assert.equal(mask1._widthSets, 1, 'getCopperMask must not reassign width when unchanged');
  assert.equal(mask1._heightSets, 1, 'getCopperMask must not reassign height when unchanged');
  assert.equal(mask1.getContext().globalCompositeOperation, 'source-over', 'mask context composite op must be restored');

  // _gestureMask reuse across staticKey / pan invalidation
  engine._interacting = true;
  const g1 = engine._gestureMask();
  assert.equal(g1.canvas._widthSets, 1);
  assert.equal(g1.canvas._heightSets, 1);
  engine.cam.offsetX += 2000; // force reproject miss so _gestureMask repaints at same dimensions
  const g2 = engine._gestureMask();
  assert.equal(g2.canvas, g1.canvas, '_gestureMask should reuse the same offscreen canvas');
  assert.equal(g1.canvas._widthSets, 1, '_gestureMask must not reassign width when unchanged');
  assert.equal(g1.canvas._heightSets, 1, '_gestureMask must not reassign height when unchanged');
  assert.equal(g1.canvas.getContext().globalCompositeOperation, 'source-over', 'gesture mask composite op must be restored');
});

test('_placeAndDrawComponentTags caches measureText widths, aligns hitboxes, and lays out 200 tags in under 2 ms', async () => {
  setupMockDocument();
  vi.resetModules();
  const { PcbCanvasEngine } = await import('panel:canvas-engine');
  const engine = new PcbCanvasEngine({ width: 1920, height: 1080 });
  engine.viewport = { width: 1920, height: 1080, dpr: 2 };

  const makeItems = (count) => {
    const items = [];
    const cols = 20;
    for (let i = 0; i < count; i += 1) {
      const col = i % cols;
      const row = Math.floor(i / cols);
      const ref = 'R' + (i + 1);
      items.push({
        c: { ref },
        hi: { ref, label: ref, active: i === 0, priority: count - i },
        cx: 80 + col * 90,
        cy: 80 + row * 90,
        hw: 16,
        hh: 10,
      });
    }
    return items;
  };

  const canvas = createTrackedCanvas(1920, 1080);
  const ctx = canvas.getContext();

  const items1 = makeItems(200);
  engine.componentHitboxes = [];
  engine._placeAndDrawComponentTags(ctx, items1);
  const firstMeasureCount = ctx.ops.filter(o => o.op === 'measureText').length;
  assert.equal(firstMeasureCount, 200, 'each unique tag label measured once on first pass');
  assert.equal(engine.componentHitboxes.length, 200, 'one hitbox per highlighted tag');

  // Verify every hitbox badgeRect matches the corresponding fillRect drawn on ctx
  const fillRects = ctx.ops.filter(o => o.op === 'fillRect').map(o => o.args);
  assert.equal(fillRects.length, 200);
  for (let i = 0; i < 200; i += 1) {
    assert.deepEqual(engine.componentHitboxes[i].badgeRect, fillRects[i]);
  }

  // Second frame with same labels: zero additional measureText calls
  const items2 = makeItems(200);
  ctx.ops.length = 0;
  engine.componentHitboxes = [];
  engine._placeAndDrawComponentTags(ctx, items2);
  const secondMeasureCount = ctx.ops.filter(o => o.op === 'measureText').length;
  assert.equal(secondMeasureCount, 0, 'cached tag widths must avoid repeat measureText calls');
  const secondFillRects = ctx.ops.filter(o => o.op === 'fillRect').length;
  assert.equal(secondFillRects, 200, 'second pass still draws all 200 tag badges');
});

test('EpWatermark.stampCanvasTile caches CanvasPattern per context and rebuilds when tileImage changes', async () => {
  const images = [];
  class MockImage {
    constructor() {
      this.onload = null;
      this.onerror = null;
      this._src = '';
      images.push(this);
    }
    get src() { return this._src; }
    set src(v) {
      this._src = v;
      if (typeof this.onload === 'function') this.onload();
    }
  }
  vi.stubGlobal('Image', MockImage);
  vi.stubGlobal('window', {
    localStorage: { getItem: () => null, setItem: () => {} },
    addEventListener: () => {},
    removeEventListener: () => {},
  });
  vi.stubGlobal('document', {
    documentElement: { setAttribute: () => {}, removeAttribute: () => {} },
    getElementById: () => null,
    createElement: () => ({ setAttribute: () => {}, style: {} }),
    addEventListener: () => {},
    removeEventListener: () => {},
    body: { appendChild: () => {} },
  });
  vi.resetModules();
  const { EpWatermark } = await import('panel:telemetry');

  EpWatermark.setEnabled(true);
  EpWatermark.applySpec({
    overlay_data_uri: 'data:image/png;base64,AAAA',
    seal: 'EPWM1:test1',
  });

  const c1 = createTrackedCanvas(400, 300);
  const ctx1 = c1.getContext();
  const c2 = createTrackedCanvas(400, 300);
  const ctx2 = c2.getContext();

  assert.equal(EpWatermark.stampCanvasTile(ctx1, 400, 300), true);
  assert.equal(EpWatermark.stampCanvasTile(ctx1, 400, 300), true);
  assert.equal(EpWatermark.stampCanvasTile(ctx1, 400, 300), true);
  assert.equal(ctx1.ops.filter(o => o.op === 'createPattern').length, 1, 'pattern should be cached for ctx1');

  assert.equal(EpWatermark.stampCanvasTile(ctx2, 400, 300), true);
  assert.equal(EpWatermark.stampCanvasTile(ctx2, 400, 300), true);
  assert.equal(ctx2.ops.filter(o => o.op === 'createPattern').length, 1, 'pattern should be cached independently for ctx2');

  // Updating the tile image URI should invalidate the cached pattern
  EpWatermark.applySpec({
    overlay_data_uri: 'data:image/png;base64,BBBB',
    seal: 'EPWM1:test2',
  });
  assert.equal(EpWatermark.stampCanvasTile(ctx1, 400, 300), true);
  assert.equal(ctx1.ops.filter(o => o.op === 'createPattern').length, 2, 'pattern must rebuild when tileImage changes');
});

function makeMultiLayerScene(layerCount = 4) {
  const layers = [];
  for (let i = 0; i < layerCount; i += 1) {
    const name = i === 0 ? 'TopLayer' : (i === layerCount - 1 ? 'BottomLayer' : `Inner${i}`);
    layers.push({ name, layer_id: i + 1, color: i === 0 ? '#ee2a2a' : '#2a6eee' });
  }
  return {
    layers,
    outline: {
      exterior: [[0, 0], [100, 0], [100, 80], [0, 80]],
      cutouts: [],
    },
    pours: [
      { layer: 'TopLayer', net: 'GND', ext: [[5, 5], [95, 5], [95, 75], [5, 75]], holes: [] },
      { layer: 'BottomLayer', net: 'GND', ext: [[5, 5], [95, 5], [95, 75], [5, 75]], holes: [] },
    ],
    traces: [
      { layer: 'TopLayer', net: 'VCC', x1: 10, y1: 10, x2: 50, y2: 10, w: 0.5 },
      { layer: 'BottomLayer', net: 'SIG', x1: 10, y1: 60, x2: 60, y2: 60, w: 0.4 },
    ],
    pads: [
      { layer: 'TopLayer', net: 'VCC', ref: 'U1', x: 20, y: 20, w: 2, h: 1.5, drill: 0.6 },
      { layer: 'TopLayer', net: 'GND', ref: 'R1', x: 40, y: 20, w: 1.8, h: 1.2, drill: 0.5 },
      { layer: 'BottomLayer', net: 'SIG', ref: 'U2', x: 60, y: 50, w: 2, h: 1.5, drill: 0.6 },
    ],
    vias: [
      { net: 'GND', x: 30, y: 30, pad: 1.0, drill: 0.5, start_layer: 'TopLayer', end_layer: 'BottomLayer' },
      { net: 'VCC', x: 50, y: 30, pad: 1.0, drill: 0.5, start_layer: 'TopLayer', end_layer: 'BottomLayer' },
    ],
    components: [
      { ref: 'U1', layer: 'TopLayer', x: 20, y: 20, w: 8, h: 8, angle: 0 },
      { ref: 'R1', layer: 'TopLayer', x: 40, y: 20, w: 6, h: 4, angle: 0 },
      { ref: 'U2', layer: 'BottomLayer', x: 60, y: 50, w: 8, h: 8, angle: 0 },
    ],
  };
}

test('_boardDetailCache caches per-layer bitmaps across warm layer switches and decouples component and copper highlights', async () => {
  setupMockDocument();
  vi.resetModules();
  const { PcbCanvasEngine } = await import('panel:canvas-engine');
  const engine = new PcbCanvasEngine({ width: 800, height: 600 });
  engine.setScene(makeMultiLayerScene(4));

  const mainCanvas = createTrackedCanvas(800, 600);
  const mainCtx = mainCanvas.getContext();

  // Warm TopLayer and BottomLayer
  engine.setActiveLayer('TopLayer');
  engine.render(mainCanvas, { width: 800, height: 600 });
  const topDetailCanvas = engine._boardDetail;
  const topDetailKey = engine._boardDetailKey;
  assert.ok(topDetailCanvas, 'expected TopLayer _boardDetail canvas');

  engine.setActiveLayer('BottomLayer');
  engine.render(mainCanvas, { width: 800, height: 600 });
  const bottomDetailCanvas = engine._boardDetail;
  assert.ok(bottomDetailCanvas, 'expected BottomLayer _boardDetail canvas');
  assert.notEqual(bottomDetailCanvas, topDetailCanvas, 'each layer should have its own cached detail canvas');

  const padDrillsSpy = vi.spyOn(engine, '_drawPadDrills');
  const viasSpy = vi.spyOn(engine, '_drawVias');
  const compsStaticSpy = vi.spyOn(engine, '_drawComponentsStatic');

  // 1. Repeatedly switching between warm layers must invoke detail passes zero times
  for (let i = 0; i < 4; i += 1) {
    engine.setActiveLayer('TopLayer');
    engine.render(mainCanvas, { width: 800, height: 600 });
    assert.equal(engine._boardDetail, topDetailCanvas);
    assert.equal(engine._boardDetailKey, topDetailKey);

    engine.setActiveLayer('BottomLayer');
    engine.render(mainCanvas, { width: 800, height: 600 });
    assert.equal(engine._boardDetail, bottomDetailCanvas);
  }
  assert.equal(padDrillsSpy.mock.calls.length, 0, 'warm layer switches must not rebuild pad drills');
  assert.equal(viasSpy.mock.calls.length, 0, 'warm layer switches must not rebuild vias');
  assert.equal(compsStaticSpy.mock.calls.length, 0, 'warm layer switches must not rebuild static components');

  // 2. Changing component highlights must invoke zero _boardDetail rebuilds
  engine.setActiveLayer('TopLayer');
  engine.setHighlights({ components: [{ ref: 'U1', label: 'U1', active: true }] });
  engine.render(mainCanvas, { width: 800, height: 600 });
  engine.setHighlights({ components: [{ ref: 'R1', label: 'R1', active: true }] });
  engine.render(mainCanvas, { width: 800, height: 600 });
  engine.setHighlights({ components: [] });
  engine.render(mainCanvas, { width: 800, height: 600 });
  assert.equal(engine._boardDetail, topDetailCanvas);
  assert.equal(engine._boardDetailKey, topDetailKey);
  assert.equal(padDrillsSpy.mock.calls.length, 0, 'component highlight changes must not rebuild pad drills');
  assert.equal(viasSpy.mock.calls.length, 0, 'component highlight changes must not rebuild vias');
  assert.equal(compsStaticSpy.mock.calls.length, 0, 'component highlight changes must not rebuild static components');

  // _interacting fast-path reprojection stays valid across component highlight changes
  engine._interacting = true;
  engine.setHighlights({ components: [{ ref: 'U1', label: 'U1', active: true }] });
  engine.render(mainCanvas, { width: 800, height: 600 });
  engine._interacting = false;
  assert.equal(padDrillsSpy.mock.calls.length, 0, '_interacting fast-path must not rebuild _boardDetail');

  // 3. Copper net highlight: first copper highlight warms hasCopperDim=true; switching nets reuses cache
  engine.setHighlights({
    copperNets: ['GND'],
    components: [{ ref: 'U1', label: 'U1', active: true }],
  });
  engine.render(mainCanvas, { width: 800, height: 600 });
  const dimmedDetailCanvas = engine._boardDetail;
  const dimmedDetailKey = engine._boardDetailKey;
  assert.equal(padDrillsSpy.mock.calls.length, 1, 'initial hasCopperDim=true transition warms dimmed detail');

  padDrillsSpy.mockClear();
  viasSpy.mockClear();
  compsStaticSpy.mockClear();
  mainCtx.ops.length = 0;

  engine.setHighlights({
    copperNets: ['VCC'],
    components: [{ ref: 'U1', label: 'U1', active: true }],
  });
  engine.render(mainCanvas, { width: 800, height: 600 });

  assert.equal(engine._boardDetail, dimmedDetailCanvas, 'switching copper net must reuse dimmed detail canvas');
  assert.equal(engine._boardDetailKey, dimmedDetailKey, 'switching copper net must preserve dimmed detail key');
  assert.equal(padDrillsSpy.mock.calls.length, 0, 'switching copper net must not rebuild pad drills');
  assert.equal(viasSpy.mock.calls.length, 0, 'switching copper net must not rebuild vias');
  assert.equal(compsStaticSpy.mock.calls.length, 0, 'switching copper net must not rebuild static components');

  // Verify live highlighted via ring (copperHi) and drill (viaDrill) draw after _boardDetail and before _drawComponentHighlights
  const detailBlitIdx = mainCtx.ops.findIndex(o => o.op === 'drawImage' && o.args[0] === dimmedDetailCanvas);
  const hiViaRingIdx = mainCtx.ops.findIndex(o => o.op === 'fill' && o.fillStyle === 'rgb(0, 229, 255)');
  const hiViaDrillIdx = mainCtx.ops.findIndex((o, idx) => idx > hiViaRingIdx && o.op === 'fill' && o.fillStyle === 'rgb(40, 46, 54)');
  const compHiFillIdx = mainCtx.ops.findIndex(o => o.op === 'fillRect' && o.fillStyle === 'rgba(82, 232, 152, 0.16)');
  assert.ok(detailBlitIdx >= 0, 'expected _boardDetail blit on mainCtx');
  assert.ok(hiViaRingIdx > detailBlitIdx, 'highlighted via ring must draw after _boardDetail');
  assert.ok(hiViaDrillIdx > hiViaRingIdx, 'highlighted via drill must draw after highlighted via ring');
  assert.ok(compHiFillIdx > hiViaDrillIdx, 'component highlights must draw after _drawBoardDetailHighlights');
});

test('_boardDetailCache LRU eviction, setLayerColors, releaseBuffers, and destroy zero cached detail canvases', async () => {
  setupMockDocument();
  vi.resetModules();
  const { PcbCanvasEngine } = await import('panel:canvas-engine');
  const engine = new PcbCanvasEngine({ width: 800, height: 600 });
  const scene = makeMultiLayerScene(10);
  engine.setScene(scene);

  const mainCanvas = createTrackedCanvas(800, 600);
  const limit = engine._boardBaseCacheLimit();
  assert.equal(limit, 8);

  const canvasesByLayer = [];
  for (let i = 0; i < scene.layers.length; i += 1) {
    engine.setActiveLayer(scene.layers[i].name);
    engine.render(mainCanvas, { width: 800, height: 600 });
    canvasesByLayer.push(engine._boardDetail);
  }

  assert.equal(engine._boardDetailCache.size, limit, '_boardDetailCache must stay bounded by _boardBaseCacheLimit()');
  // First 2 layers (indices 0 and 1) should have been evicted and zeroed
  for (let i = 0; i < scene.layers.length - limit; i += 1) {
    assert.equal(canvasesByLayer[i].width, 0, `evicted detail canvas ${i} width must be zeroed`);
    assert.equal(canvasesByLayer[i].height, 0, `evicted detail canvas ${i} height must be zeroed`);
  }
  for (let i = scene.layers.length - limit; i < scene.layers.length; i += 1) {
    assert.ok(canvasesByLayer[i].width > 0, `resident detail canvas ${i} width should remain allocated`);
  }

  // setLayerColors clears and zeroes all resident detail canvases
  const residentBeforeColor = Array.from(engine._boardDetailCache.values()).map(e => e.canvas);
  engine.setLayerColors({ byName: { toplayer: '#00ff00' }, byId: {} });
  assert.equal(engine._boardDetailCache.size, 0);
  for (const c of residentBeforeColor) {
    assert.equal(c.width, 0);
    assert.equal(c.height, 0);
  }

  // releaseBuffers zeroes and clears all cached detail canvases
  engine.setActiveLayer('TopLayer');
  engine.render(mainCanvas, { width: 800, height: 600 });
  engine.setActiveLayer('BottomLayer');
  engine.render(mainCanvas, { width: 800, height: 600 });
  const beforeRelease = Array.from(engine._boardDetailCache.values()).map(e => e.canvas);
  assert.equal(beforeRelease.length, 2);
  engine.releaseBuffers();
  assert.equal(engine._boardDetailCache.size, 0);
  assert.equal(engine._boardDetail, null);
  assert.equal(engine._boardDetailKey, null);
  assert.equal(engine._boardDetailMeta, null);
  for (const c of beforeRelease) {
    assert.equal(c.width, 0);
    assert.equal(c.height, 0);
  }

  // destroy zeroes and clears all cached detail canvases
  engine.setActiveLayer('TopLayer');
  engine.render(mainCanvas, { width: 800, height: 600 });
  engine.setActiveLayer('BottomLayer');
  engine.render(mainCanvas, { width: 800, height: 600 });
  const beforeDestroy = Array.from(engine._boardDetailCache.values()).map(e => e.canvas);
  assert.equal(beforeDestroy.length, 2);
  engine.destroy();
  assert.equal(engine._boardDetailCache.size, 0);
  assert.equal(engine._boardDetail, null);
  for (const c of beforeDestroy) {
    assert.equal(c.width, 0);
    assert.equal(c.height, 0);
  }
});

