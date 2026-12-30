import { describe, expect, test, vi } from 'vitest';
import { performance } from 'node:perf_hooks';
import { PcbCanvasEngine, GndField } from 'panel:gnd-field';

function makeMockCanvas(pixelAlphaFn) {
  let width = 100;
  let height = 100;
  let drawCount = 0;
  const ctx = {
    imageSmoothingEnabled: false,
    setTransform() {},
    clearRect() {},
    drawImage() {
      drawCount += 1;
    },
    save() {},
    restore() {},
    beginPath() {},
    moveTo() {},
    lineTo() {},
    closePath() {},
    arc() {},
    rect() {},
    fill() {},
    stroke() {},
    clip() {},
    fillRect() {},
    getImageData(_x, _y, w, h) {
      const data = new Uint8ClampedArray(w * h * 4);
      for (let py = 0; py < h; py += 1) {
        for (let px = 0; px < w; px += 1) {
          const alpha = pixelAlphaFn(px, py, w, h);
          data[((py * w + px) << 2) + 3] = alpha;
        }
      }
      return { data, width: w, height: h };
    },
  };
  const canvas = {
    get width() { return width; },
    set width(v) { width = v; },
    get height() { return height; },
    set height(v) { height = v; },
    getContext() { return ctx; },
    get _drawCount() { return drawCount; },
  };
  return canvas;
}

function makeEngineWithMockMask(pixelAlphaFn) {
  const origCreateElement = document.createElement.bind(document);
  const canvases = [];
  const createSpy = vi.spyOn(document, 'createElement').mockImplementation((tag, opts) => {
    if (String(tag).toLowerCase() === 'canvas') {
      const c = makeMockCanvas(pixelAlphaFn);
      canvases.push(c);
      return /** @type {any} */ (c);
    }
    return origCreateElement(tag, opts);
  });

  const engine = PcbCanvasEngine.create({ width: 640, height: 420 });
  engine.viewport.dpr = 1;
  engine.scene = {
    gridOnly: false,
    layers: [{ name: 'TopLayer' }, { name: 'BottomLayer' }],
    pours: [],
    traces: [],
    pads: [],
    vias: [],
    bbox_mm: [0, 0, 100, 100],
  };
  engine.activeLayer = 'TopLayer';
  engine.overlay.net = 'GND';
  engine.overlay.hm = { antipad_mm: 0.2 };
  engine._activeLod = { ...engine._activeLod, tier: 'detail' };
  const paintSpy = vi.spyOn(engine, '_paintCopperMask').mockImplementation(() => {});
  return { engine, paintSpy, createSpy, canvases };
}

function makeUniformField(nx = 32, ny = 24, xrVal = 1.0, xiVal = 0.5, yrVal = 0.25, yiVal = -0.35) {
  const n = nx * ny;
  const values = new Float32Array(n).fill(1.0);
  const xr = new Float32Array(n).fill(xrVal);
  const xi = new Float32Array(n).fill(xiVal);
  const yr = new Float32Array(n).fill(yrVal);
  const yi = new Float32Array(n).fill(yiVal);
  const cells = new Int32Array(n);
  for (let i = 0; i < n; i += 1) cells[i] = i;
  const hm = {
    nx,
    ny,
    layer: 'TopLayer',
    origin_mm: [0, 0],
    dx_mm: 1,
    dy_mm: 1,
    cells,
  };
  return {
    hm,
    values,
    components: [xr, xi, yr, yi],
    cells,
    jMax: 1.5,
    peak: 1.5,
    max: 1.5,
    min: 0,
    vias: [],
  };
}

function makeTrackingCtx() {
  const strokes = [];
  const state = {
    globalAlpha: 1,
    strokeStyle: '',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'miter',
    globalCompositeOperation: 'source-over',
    beginPathCount: 0,
    moveToCount: 0,
    lineToCount: 0,
  };
  const ctx = {
    get globalAlpha() { return state.globalAlpha; },
    set globalAlpha(v) { state.globalAlpha = v; },
    get strokeStyle() { return state.strokeStyle; },
    set strokeStyle(v) { state.strokeStyle = v; },
    get lineWidth() { return state.lineWidth; },
    set lineWidth(v) { state.lineWidth = v; },
    get lineCap() { return state.lineCap; },
    set lineCap(v) { state.lineCap = v; },
    get lineJoin() { return state.lineJoin; },
    set lineJoin(v) { state.lineJoin = v; },
    get globalCompositeOperation() { return state.globalCompositeOperation; },
    set globalCompositeOperation(v) { state.globalCompositeOperation = v; },
    clearRect() {},
    save() {},
    restore() {},
    beginPath() { state.beginPathCount += 1; },
    moveTo() { state.moveToCount += 1; },
    lineTo() { state.lineToCount += 1; },
    closePath() {},
    stroke() {
      strokes.push({
        alpha: state.globalAlpha,
        strokeStyle: state.strokeStyle,
        lineWidth: state.lineWidth,
      });
    },
    fill() {},
    drawImage() {},
  };
  return { ctx, strokes, state };
}

describe('PcbCanvasEngine copper mask caching', () => {
  test('matches alpha > 100 boundary and avoids JSON.stringify on warm lookups', () => {
    // Left half alpha=101 (copper), exact midline alpha=100 (non-copper), right half alpha=0 (non-copper).
    const { engine, paintSpy } = makeEngineWithMockMask((px, _py, w) => {
      const mid = Math.floor(w / 2);
      if (px < mid) return 101;
      if (px === mid) return 100;
      return 0;
    });

    // Cold call builds mask + sample once.
    expect(engine.isCopperAt(100, 100)).toBe(true);
    expect(paintSpy).toHaveBeenCalledTimes(1);

    const stringifySpy = vi.spyOn(JSON, 'stringify');
    expect(engine.isCopperAt(10, 200)).toBe(true);
    expect(engine.isCopperAt(320, 200)).toBe(false); // alpha === 100 must be false
    expect(engine.isCopperAt(500, 200)).toBe(false); // alpha === 0 must be false
    expect(engine.isCopperAt(-1, 100)).toBe(false);
    expect(engine.isCopperAt(640, 100)).toBe(false);
    expect(paintSpy).toHaveBeenCalledTimes(1);
    expect(stringifySpy).toHaveBeenCalledTimes(0);
  });

  test('invalidates cached mask whenever viewport, camera, layer, net, antipad, or LOD changes', () => {
    const { engine, paintSpy } = makeEngineWithMockMask(() => 255);

    engine.getCopperMask();
    expect(paintSpy).toHaveBeenCalledTimes(1);

    // Repeating with unchanged state hits cache.
    engine.getCopperMask();
    expect(paintSpy).toHaveBeenCalledTimes(1);

    const mutations = [
      { mutate: () => { engine.viewport.width = 800; }, expectsRepaint: false },
      { mutate: () => { engine.viewport.height = 500; }, expectsRepaint: false },
      { mutate: () => { engine.viewport.dpr = 2; }, expectsRepaint: true },
      { mutate: () => { engine.cam.scale = 8; }, expectsRepaint: true },
      { mutate: () => { engine.cam.offsetX = 45; }, expectsRepaint: false },
      { mutate: () => { engine.cam.offsetY = 30; }, expectsRepaint: false },
      { mutate: () => { engine.activeLayer = 'BottomLayer'; }, expectsRepaint: true },
      { mutate: () => { engine.overlay.net = 'PGND'; }, expectsRepaint: true },
      { mutate: () => { engine.overlay.hm = { antipad_mm: 0.35 }; }, expectsRepaint: true },
      { mutate: () => { engine._activeLod = { ...engine._activeLod, tier: 'overview' }; }, expectsRepaint: true },
    ];

    let expectedPaints = 1;
    mutations.forEach(({ mutate, expectsRepaint }) => {
      mutate();
      const beforeSample = engine._maskSample;
      engine.getCopperMask();
      if (expectsRepaint) expectedPaints += 1;
      expect(paintSpy).toHaveBeenCalledTimes(expectedPaints);
      expect(engine._maskSample).toBeNull();
      // Populating sample and re-querying should hit cache without repaint.
      const sample = engine.copperMaskSample();
      expect(sample).not.toBe(beforeSample);
      expect(engine.copperMaskSample()).toBe(sample);
      expect(paintSpy).toHaveBeenCalledTimes(expectedPaints);
    });
  });

  test('57,600 warm-up isCopperAt() lookups incur zero JSON.stringify calls and zero mask repaints', () => {
    const { engine, paintSpy } = makeEngineWithMockMask((px, _py, w) => (px < w / 2 ? 255 : 0));
    engine.isCopperAt(100, 100); // warm mask & sample
    expect(paintSpy).toHaveBeenCalledTimes(1);

    const stringifySpy = vi.spyOn(JSON, 'stringify');

    let hits = 0;
    for (let i = 0; i < 57600; i += 1) {
      if (engine.isCopperAt((i * 17) % 640, (i * 13) % 420)) hits += 1;
    }

    expect(hits).toBeGreaterThan(0);
    expect(paintSpy).toHaveBeenCalledTimes(1);
    expect(stringifySpy).toHaveBeenCalledTimes(0);
  });
});

describe('GndField.Flow mask hoisting, DC projection guard, and trail batching', () => {
  test('Flow.valid() matches engine.isCopperAt() and falls back when copperMaskSample() is absent', () => {
    const { engine } = makeEngineWithMockMask((px, _py, w) => (px < w / 2 ? 200 : 100));
    engine.scene.bbox_mm = [0, 0, 64, 42];
    engine.cam.scale = 10;
    engine.cam.offsetX = 0;
    engine.cam.offsetY = 0;
    const field = makeUniformField(64, 42);

    const flow = new GndField.Flow();
    const isCopperSpy = vi.spyOn(engine, 'isCopperAt');
    flow.setField(engine, field, false, 'stream', null, { ink: '#071422' });

    // Hoisted copperMaskSample() should satisfy Flow.valid() without calling engine.isCopperAt().
    isCopperSpy.mockClear();
    expect(flow.valid(100, 100)).toBe(true);
    expect(flow.valid(500, 100)).toBe(false);
    expect(isCopperSpy).toHaveBeenCalledTimes(0);

    // Verify exact parity with engine.isCopperAt() across a grid of points.
    for (let y = 5; y < 420; y += 37) {
      for (let x = 5; x < 640; x += 29) {
        expect(flow.valid(x, y)).toBe(engine.isCopperAt(x, y));
      }
    }

    // Mock engine omitting copperMaskSample() falls back to isCopperAt().
    const fallbackEngine = {
      viewport: { width: 320, height: 240, dpr: 1 },
      cam: { scale: 10, offsetX: 0, offsetY: 240 },
      worldToScreen: (wx, wy) => [wx * 10, 240 - wy * 10],
      getCopperMask: () => ({ width: 320, height: 240 }),
      isCopperAt: vi.fn((x) => x < 160),
    };
    const fallbackFlow = new GndField.Flow();
    fallbackFlow.setField(fallbackEngine, makeUniformField(32, 24), false, 'stream', null, { ink: '#071422' });
    fallbackEngine.isCopperAt.mockClear();
    expect(fallbackFlow.valid(50, 50)).toBe(true);
    expect(fallbackFlow.valid(250, 50)).toBe(false);
    expect(fallbackEngine.isCopperAt).toHaveBeenCalledTimes(2);
  });

  test('skips redundant DC projection across frames while keeping vx/vy invariant and updating AC frames', () => {
    const { engine } = makeEngineWithMockMask(() => 255);
    engine.scene.bbox_mm = [0, 0, 32, 24];
    engine.cam.scale = 10;
    engine.cam.offsetX = 0;
    engine.cam.offsetY = 0;
    const fieldA = makeUniformField(32, 24, 1.2, 0.8, -0.4, 0.6);
    const fieldB = makeUniformField(32, 24, -0.7, 0.3, 0.9, -0.2);

    const flow = new GndField.Flow();
    flow.setField(engine, fieldA, false, 'stream', null, { ink: '#071422' });
    const { ctx } = makeTrackingCtx();

    // First DC frame projects fieldA at phase=0.
    flow.draw(ctx, 1 / 60);
    const expectedVx = Float32Array.from(flow.vx);
    const expectedVy = Float32Array.from(flow.vy);
    expect(expectedVx[0]).toBeCloseTo(1.2, 5);
    expect(expectedVy[0]).toBeCloseTo(-0.4, 5);

    // Sentinel check: if project() ran again on frame 2, it would overwrite cell 0.
    const origCell0 = flow.vx[0];
    flow.vx[0] = 999;
    flow.draw(ctx, 1 / 60);
    expect(flow.vx[0]).toBe(999); // proves project() was skipped on static DC frame
    flow.vx[0] = origCell0;
    expect(flow.vx).toEqual(expectedVx);
    expect(flow.vy).toEqual(expectedVy);

    // Switching to a new DC field must re-project.
    flow.setField(engine, fieldB, false, 'stream', null, { ink: '#071422' });
    flow.draw(ctx, 1 / 60);
    expect(flow.vx[0]).toBeCloseTo(-0.7, 5);
    expect(flow.vy[0]).toBeCloseTo(0.9, 5);

    // Switching to AC mode must re-project on every phase advance.
    flow.setField(engine, fieldA, true, 'stream', null, { ink: '#071422' });
    flow.phase = 0;
    flow.draw(ctx, 1 / 60);
    expect(flow.vx[0]).toBeCloseTo(1.2, 5);
    flow.phase = Math.PI / 2;
    flow.draw(ctx, 1 / 60);
    expect(flow.vx[0]).toBeCloseTo(-0.8, 5);
    expect(flow.vy[0]).toBeCloseTo(-0.6, 5);
  });

  test('batches streamline trail strokes into <= 10 opacity buckets (<= 20 strokes total)', () => {
    const { engine } = makeEngineWithMockMask(() => 255);
    engine.viewport.width = 1280;
    engine.viewport.height = 800;
    engine.scene.bbox_mm = [0, 0, 128, 80];
    engine.cam.scale = 10;
    engine.cam.offsetX = 0;
    engine.cam.offsetY = 0;
    const field = makeUniformField(128, 80, 1.0, 0, 0.3, 0);

    const flow = new GndField.Flow();
    flow.setField(engine, field, false, 'stream', null, { ink: '#071422' });
    expect(flow.points.length).toBeGreaterThan(200);

    const { ctx, strokes, state } = makeTrackingCtx();
    flow.draw(ctx, 1 / 60);

    // Should have drawn trails via batched halo + ink pairs (at most 10 buckets * 2 = 20 strokes).
    expect(strokes.length).toBeGreaterThan(0);
    expect(strokes.length).toBeLessThanOrEqual(20);
    expect(strokes.length % 2).toBe(0);
    // Verify each bucket emits halo (lineWidth 2.4) followed by ink (lineWidth 1.15) at the same alpha.
    for (let i = 0; i < strokes.length; i += 2) {
      expect(strokes[i].lineWidth).toBe(2.4);
      expect(strokes[i].strokeStyle).toBe('rgba(255,255,255,0.7)');
      expect(strokes[i + 1].lineWidth).toBe(1.15);
      expect(strokes[i + 1].strokeStyle).toBe('#071422');
      expect(strokes[i].alpha).toBeCloseTo(strokes[i + 1].alpha, 6);
    }
    expect(state.lineToCount).toBeGreaterThan(flow.points.length);
  });
});
