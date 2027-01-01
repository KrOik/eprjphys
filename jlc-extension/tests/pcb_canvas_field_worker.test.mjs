// @vitest-environment node
import { readFileSync } from 'node:fs';
import { transformSync } from 'esbuild';
import { expect, test, vi } from 'vitest';

const read = name => readFileSync(new URL('../iframe/src/' + name, import.meta.url), 'utf8');
const canvasFiles = [
  'core_utils.js', 'pcb_canvas_palette.js', 'pcb_canvas_field.js', 'pcb_canvas_field_worker.js',
  'pcb_canvas_spatial.js', 'pcb_canvas_render_field.js', 'pcb_canvas_render_board.js',
  'pcb_canvas_render_copper.js', 'pcb_canvas_render_components.js', 'pcb_canvas_render_overlays.js',
  'pcb_canvas_render.js', 'pcb_canvas_engine.js',
];
const scripts = canvasFiles.map(f => read('js/' + f)).join('\n');
const { code } = transformSync(scripts, { minifyWhitespace: true, charset: 'utf8', legalComments: 'none' });

// Minimal in-memory 2D canvas + document mock so fieldTexture, putImageData, and
// PcbCanvasEngine.render() run deterministically in Node without native bindings.
function createMockDom() {
  function makeCtx(canvas) {
    let lastImageData = null;
    const strokeCalls = [];
    const pathOps = [];
    return {
      canvas,
      get _lastImageData() { return lastImageData; },
      get _strokeCalls() { return strokeCalls; },
      get _pathOps() { return pathOps; },
      globalAlpha: 1,
      globalCompositeOperation: 'source-over',
      imageSmoothingEnabled: true,
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 1,
      lineCap: 'butt',
      lineJoin: 'miter',
      font: '',
      textAlign: 'left',
      textBaseline: 'alphabetic',
      save() {},
      restore() {},
      scale() {},
      translate() {},
      rotate() {},
      setTransform() {},
      resetTransform() {},
      beginPath() { pathOps.length = 0; },
      closePath() {},
      moveTo(x, y) { pathOps.push(['M', x, y]); },
      lineTo(x, y) { pathOps.push(['L', x, y]); },
      rect() {},
      arc() {},
      clip() {},
      fill() {},
      stroke() { strokeCalls.push({ lineWidth: this.lineWidth, strokeStyle: this.strokeStyle, ops: pathOps.length }); },
      fillRect() {},
      strokeRect() {},
      clearRect() {},
      drawImage() {},
      fillText() {},
      measureText(s) { return { width: String(s || '').length * 6 }; },
      setLineDash() {},
      createLinearGradient() { return { addColorStop() {} }; },
      createImageData(w, h) {
        return { width: w, height: h, data: new Uint8ClampedArray(w * h * 4) };
      },
      putImageData(img) {
        lastImageData = {
          width: img.width,
          height: img.height,
          data: new Uint8ClampedArray(img.data),
        };
      },
      getImageData(x, y, w, h) {
        return { width: w, height: h, data: new Uint8ClampedArray(w * h * 4) };
      },
    };
  }
  function makeCanvas(w = 640, h = 420) {
    const c = {
      width: w,
      height: h,
      isConnected: true,
      style: {},
      parentElement: { getBoundingClientRect: () => ({ width: w, height: h }) },
      _ctx: null,
      getContext() {
        if (!this._ctx) this._ctx = makeCtx(this);
        return this._ctx;
      },
    };
    return c;
  }
  return {
    document: {
      createElement(tag) {
        if (tag === 'canvas') return makeCanvas(0, 0);
        return { style: {}, remove() {} };
      },
    },
    makeCanvas,
  };
}

// Execute the actual blob worker source in an isolated scope with structuredClone
// transfer boundaries, optional manual flush for cancellation tests, and CSP simulation.
function createCanvasEnv({ blocked = false, startupError = false, deferMessages = false } = {}) {
  const { document, makeCanvas } = createMockDom();
  const urls = { createObjectURL: vi.fn(blob => blob), revokeObjectURL: vi.fn() };
  const terminate = vi.fn();
  const postedMessages = [];
  const pendingReplies = [];
  let workerInstances = 0;

  class MockWorker {
    constructor(blob) {
      if (blocked) throw new Error('SecurityError: worker-src blocked');
      workerInstances += 1;
      this.terminate = terminate;
      this._terminated = false;
      this.port = {
        postMessage: (data, transfer) => {
          const cloned = structuredClone(data, { transfer });
          const deliver = () => {
            if (!this._terminated && typeof this.onmessage === 'function') {
              this.onmessage({ data: cloned });
            }
          };
          if (cloned.ready || !deferMessages) {
            globalThis.queueMicrotask(deliver);
          } else {
            pendingReplies.push({ requestId: cloned.requestId, deliver });
          }
        },
      };
      if (startupError) {
        globalThis.queueMicrotask(() => {
          if (typeof this.onerror === 'function') {
            this.onerror({ preventDefault() {} });
          }
        });
        return;
      }
      blob.text().then(source => {
        if (!this._terminated) new Function('self', source)(this.port);
      });
    }
    postMessage(data, transfer = []) {
      postedMessages.push({ requestId: data.requestId, transferCount: transfer.length });
      const cloned = structuredClone(data, { transfer });
      this.port.onmessage({ data: cloned });
    }
  }

  const rafQueue = [];
  const requestAnimationFrame = fn => {
    const id = rafQueue.length + 1;
    rafQueue.push({ id, fn, cancelled: false });
    return id;
  };
  const cancelAnimationFrame = id => {
    const entry = rafQueue.find(e => e.id === id);
    if (entry) entry.cancelled = true;
  };
  const flushRaf = () => {
    while (rafQueue.length) {
      const entry = rafQueue.shift();
      if (!entry.cancelled) entry.fn();
    }
  };
  const flushMicrotasks = async (ticks = 6) => {
    for (let i = 0; i < ticks; i += 1) {
      await new Promise(resolve => setTimeout(resolve, 0));
    }
  };

  const mod = new Function(
    'Worker', 'URL', 'document', 'window', 'requestAnimationFrame', 'cancelAnimationFrame',
    code + '\nreturn { PcbCanvasPalette, PcbCanvasField, PcbCanvasFieldWorker, PcbCanvasEngine };',
  )(MockWorker, urls, document, { devicePixelRatio: 1 }, requestAnimationFrame, cancelAnimationFrame);

  return {
    ...mod,
    document,
    makeCanvas,
    urls,
    terminate,
    postedMessages,
    pendingReplies,
    getWorkerCount: () => workerInstances,
    flushRaf,
    flushMicrotasks,
  };
}

function makeTestGrid(nx, ny, { logScale = false, withMissing = false, asPlainArray = false, seed = 0 } = {}) {
  const arr = asPlainArray ? new Array(nx * ny) : new Float32Array(nx * ny);
  for (let y = 0; y < ny; y += 1) {
    for (let x = 0; x < nx; x += 1) {
      const i = y * nx + x;
      if (withMissing && (x < 3 || y < 3 || ((x - nx * 0.5) ** 2 + (y - ny * 0.5) ** 2 < 9))) {
        arr[i] = asPlainArray ? (i % 2 === 0 ? null : NaN) : NaN;
        continue;
      }
      const u = x / Math.max(1, nx - 1);
      const v = y / Math.max(1, ny - 1);
      const base = Math.sin(u * Math.PI * 2 + seed) * Math.cos(v * Math.PI * 1.5) * 0.4 + 0.5 + 0.5 * u;
      arr[i] = logScale ? Math.pow(10, -2 + base * 3) : base * 50;
    }
  }
  return arr;
}

function makeScene() {
  return {
    bbox_mm: [0, 0, 40, 30],
    layers: [{ name: 'TopLayer' }],
    outline: { exterior: [[0, 0], [40, 0], [40, 30], [0, 30]], cutouts: [] },
    pours: [],
    traces: [],
    pads: [],
    vias: [],
    components: [],
  };
}

test('worker RGBA pixels and contour Float32Array match synchronous baseline across linear, log-scale, and NaN/null-masked grids', async () => {
  const env = createCanvasEnv();
  const { PcbCanvasField, PcbCanvasFieldWorker, PcbCanvasPalette } = env;
  const ramp = PcbCanvasPalette.samplePhysicsHeatRamp;
  const cases = [
    { name: 'linear', nx: 32, ny: 24, logScale: false, withMissing: false, asPlainArray: false, vectorMask: true },
    { name: 'log-scale', nx: 32, ny: 24, logScale: true, withMissing: false, asPlainArray: false, vectorMask: true },
    { name: 'nan-masked-typed', nx: 28, ny: 28, logScale: false, withMissing: true, asPlainArray: false, vectorMask: false },
    { name: 'null-masked-array', nx: 28, ny: 28, logScale: false, withMissing: true, asPlainArray: true, vectorMask: false },
  ];

  let latestResult = null;
  const client = PcbCanvasFieldWorker.createClient({
    onResult: res => { latestResult = res; },
  });

  for (const tc of cases) {
    const values = makeTestGrid(tc.nx, tc.ny, tc);
    const hm = { nx: tc.nx, ny: tc.ny, logScale: tc.logScale };
    const min = tc.logScale ? 0.01 : 0;
    const max = tc.logScale ? 100 : 75;
    const dims = PcbCanvasField.computeTextureDimensions(hm, 256);

    // Baseline synchronous texture + contours
    const syncCanvas = PcbCanvasField.fieldTexture(hm, values, min, max, ramp, tc.vectorMask, null, 256);
    const syncPixels = syncCanvas._ctx._lastImageData.data;
    const syncContours = PcbCanvasField.extractAllContours(
      values, tc.nx, tc.ny, min, max, tc.logScale, PcbCanvasField.levelAt, PcbCanvasField.isoSegments,
    );

    latestResult = null;
    const copied = PcbCanvasFieldWorker.copyScalarGrid(values, tc.nx * tc.ny);
    const sub = client.submit({
      values: copied,
      nx: tc.nx,
      ny: tc.ny,
      outW: dims.outW,
      outH: dims.outH,
      min,
      max,
      logScale: tc.logScale,
      vectorMask: tc.vectorMask,
      lut: PcbCanvasField.buildColorLut(ramp),
      wantTexture: true,
      wantContours: true,
      meta: { name: tc.name },
    });
    expect(sub.fallback).toBe(false);
    await env.flushMicrotasks();

    expect(latestResult).not.toBeNull();
    expect(latestResult.pixels).toBeInstanceOf(Uint8ClampedArray);
    expect(latestResult.contours).toBeInstanceOf(Float32Array);
    expect(latestResult.pixels.length).toBe(syncPixels.length);

    let maxChannelDiff = 0;
    for (let i = 0; i < syncPixels.length; i += 1) {
      const diff = Math.abs(latestResult.pixels[i] - syncPixels[i]);
      if (diff > maxChannelDiff) maxChannelDiff = diff;
    }
    expect(maxChannelDiff).toBeLessThanOrEqual(1);

    // Verify contour parity
    expect(latestResult.contours.length).toBe(syncContours.length);
    for (let i = 0; i < syncContours.length; i += 1) {
      expect(Math.abs(latestResult.contours[i] - syncContours[i])).toBeLessThanOrEqual(1e-5);
    }

    // Verify caller's live buffer was NOT detached or mutated
    if (values instanceof Float32Array) {
      expect(values.buffer.byteLength).toBe(tc.nx * tc.ny * 4);
    }
    // Verify missing cells stayed transparent (alpha === 0), never injected 0 V
    if (tc.withMissing && !tc.vectorMask) {
      const cornerIdx = (dims.outH - 1) * dims.outW * 4;
      expect(latestResult.pixels[cornerIdx + 3]).toBe(0);
    }
  }

  client.dispose();
  expect(env.terminate).toHaveBeenCalledOnce();
  expect(env.urls.revokeObjectURL).toHaveBeenCalledOnce();
});

test('rapid setHeatmapOverlay updates keep at most one queued job and only commit the newest request ID', async () => {
  const env = createCanvasEnv({ deferMessages: true });
  const { PcbCanvasEngine, PcbCanvasField } = env;
  const engine = PcbCanvasEngine.create({ width: 640, height: 420 });
  const canvas = env.makeCanvas(640, 420);
  engine.setScene(makeScene());

  const frames = [0, 1, 2, 3, 4].map(seed => ({
    hm: { nx: 24, ny: 24, dx_mm: 1, dy_mm: 1, origin_mm: [0, 0], layer: 'TopLayer', scrubbing: true },
    fieldArr: makeTestGrid(24, 24, { seed }),
  }));

  // First render starts the worker and queues frame 0 until ready
  engine.setHeatmapOverlay({
    hm: frames[0].hm, fieldArr: frames[0].fieldArr, vmin: 0, vmax: 60, mode: 'drop_mv', contours: true,
  });
  engine.render(canvas);
  // Wait for worker { ready: true } so frame 0 becomes in-flight
  await env.flushMicrotasks();
  expect(env.postedMessages.length).toBe(1);
  expect(env.pendingReplies.length).toBe(1);
  expect(engine.overlay.offscreen).toBeNull();

  // Rapidly scrub through frames 1, 2, 3, 4 while frame 0 is still in-flight
  for (let idx = 1; idx < frames.length; idx += 1) {
    engine.setHeatmapOverlay({
      hm: frames[idx].hm, fieldArr: frames[idx].fieldArr, vmin: 0, vmax: 60, mode: 'drop_mv', contours: true,
    });
    engine.render(canvas);
  }

  // Worker must still have only 1 posted message (frame 0 in-flight, frame 4 overwriting queuedJob)
  expect(env.postedMessages.length).toBe(1);
  expect(engine.overlay.offscreen).toBeNull();

  // Deliver stale reply for frame 0 -> must be discarded and must NOT commit to offscreen or contour cache
  const staleReply = env.pendingReplies.shift();
  staleReply.deliver();
  await env.flushMicrotasks();

  expect(engine.overlay.offscreen).toBeNull();
  expect(PcbCanvasField.getCachedContourSegmentsIfPresent(frames[0].hm, frames[0].fieldArr, 0, 60)).toBeNull();

  // Frame 4 (newest) should now have been dispatched (only 2 total worker posts for 5 scrub updates!)
  expect(env.postedMessages.length).toBe(2);
  expect(env.pendingReplies.length).toBe(1);

  // Deliver reply for frame 4 -> must commit to ov.offscreen, contour cache, and schedule repaint
  const latestReply = env.pendingReplies.shift();
  latestReply.deliver();
  await env.flushMicrotasks();

  expect(engine.overlay.offscreen).not.toBeNull();
  const cachedLatest = PcbCanvasField.getCachedContourSegmentsIfPresent(frames[4].hm, frames[4].fieldArr, 0, 60);
  expect(cachedLatest).toBeInstanceOf(Float32Array);
  expect(cachedLatest.length).toBeGreaterThan(0);

  // Flush scheduled repaint RAF
  env.flushRaf();
  expect(engine.overlay.offscreen).not.toBeNull();

  // Clearing overlay permanently terminates worker and revokes blob URL
  engine.setHeatmapOverlay(null);
  expect(env.terminate).toHaveBeenCalledOnce();
  expect(env.urls.revokeObjectURL).toHaveBeenCalledOnce();
});

test('blocked Worker constructor falls back cleanly to main-thread rendering and revokes blob URL', async () => {
  const env = createCanvasEnv({ blocked: true });
  const { PcbCanvasEngine, PcbCanvasField } = env;
  const engine = PcbCanvasEngine.create({ width: 640, height: 420 });
  const canvas = env.makeCanvas(640, 420);
  engine.setScene(makeScene());

  const hm = { nx: 24, ny: 24, dx_mm: 1, dy_mm: 1, origin_mm: [0, 0], layer: 'TopLayer' };
  const fieldArr = makeTestGrid(24, 24, { seed: 2 });
  engine.setHeatmapOverlay({ hm, fieldArr, vmin: 0, vmax: 60, mode: 'drop_mv', contours: true });
  engine.render(canvas);

  // Synchronous fallback immediately produces offscreen texture and caches contours
  expect(engine.overlay.offscreen).not.toBeNull();
  expect(engine.overlay.offscreen._ctx._lastImageData).not.toBeNull();
  expect(env.urls.revokeObjectURL).toHaveBeenCalledOnce();
  const contours = PcbCanvasField.getCachedContourSegmentsIfPresent(hm, fieldArr, 0, 60);
  expect(contours).toBeInstanceOf(Float32Array);
  expect(contours.length).toBeGreaterThan(0);
  engine.dispose();
});

test('async Worker startup error falls back cleanly to main-thread rendering and triggers repaint', async () => {
  const env = createCanvasEnv({ startupError: true });
  const { PcbCanvasEngine } = env;
  const engine = PcbCanvasEngine.create({ width: 640, height: 420 });
  const canvas = env.makeCanvas(640, 420);
  engine.setScene(makeScene());

  const hm = { nx: 20, ny: 20, dx_mm: 1, dy_mm: 1, origin_mm: [0, 0], layer: 'TopLayer' };
  const fieldArr = makeTestGrid(20, 20, { seed: 3 });
  engine.setHeatmapOverlay({ hm, fieldArr, vmin: 0, vmax: 60, mode: 'drop_mv', contours: true });
  engine.render(canvas);
  expect(engine.overlay.offscreen).toBeNull();

  await env.flushMicrotasks();
  expect(engine.overlay.offscreen).not.toBeNull();
  expect(env.terminate).toHaveBeenCalledOnce();
  expect(env.urls.revokeObjectURL).toHaveBeenCalledOnce();
  env.flushRaf();
  engine.dispose();
});

test('regression: isoSegments uses no string coordinate keys and getCachedContourSegments caches during scrubbing with bounded LRU', () => {
  const fieldSrc = read('js/pcb_canvas_field.js');
  const isoStart = fieldSrc.indexOf('function isoSegments(');
  const isoEnd = fieldSrc.indexOf('function extractAllContours(');
  expect(isoStart).toBeGreaterThan(-1);
  expect(isoEnd).toBeGreaterThan(isoStart);
  const isoBody = fieldSrc.slice(isoStart, isoEnd);
  // Must not construct string coordinate keys like `Math.round(px * 512) + ',' + Math.round(py * 512)`
  expect(isoBody).not.toMatch(/['"],['"]/);
  expect(isoBody).toContain('Float32Array');

  const env = createCanvasEnv();
  const { PcbCanvasField } = env;

  // Verify caching works while scrubbing and streaming are true
  const hmScrub = { nx: 20, ny: 20, scrubbing: true, streaming: true, logScale: false };
  const grid = makeTestGrid(20, 20, { seed: 1 });
  const first = PcbCanvasField.getCachedContourSegments(hmScrub, grid, 0, 60);
  const second = PcbCanvasField.getCachedContourSegments(hmScrub, grid, 0, 60);
  expect(first).toBeInstanceOf(Float32Array);
  expect(second).toBe(first); // Exact same cached Float32Array instance

  // Verify bounded LRU evicts oldest entries beyond 32
  const firstHm = { nx: 16, ny: 16, scrubbing: true, logScale: false };
  const firstGrid = makeTestGrid(16, 16, { seed: 100 });
  const firstSegs = PcbCanvasField.getCachedContourSegments(firstHm, firstGrid, 0, 60);
  expect(PcbCanvasField.getCachedContourSegmentsIfPresent(firstHm, firstGrid, 0, 60)).toBe(firstSegs);

  for (let i = 1; i <= 40; i += 1) {
    const g = makeTestGrid(16, 16, { seed: 100 + i });
    PcbCanvasField.getCachedContourSegments(firstHm, g, 0, 60);
  }
  expect(PcbCanvasField.getCachedContourSegmentsIfPresent(firstHm, firstGrid, 0, 60)).toBeNull();
});

test('regression: _overlayTexCap stays monotonic across pan/zoom cycles with zero redundant copyScalarGrid or worker jobs', async () => {
  const env = createCanvasEnv();
  const { PcbCanvasEngine, PcbCanvasFieldWorker } = env;
  const engine = PcbCanvasEngine.create({ width: 640, height: 420 });
  const canvas = env.makeCanvas(640, 420);
  engine.setScene(makeScene());

  const hm = { nx: 32, ny: 24, dx_mm: 1.25, dy_mm: 1.25, origin_mm: [0, 0], layer: 'TopLayer' };
  const fieldArr = makeTestGrid(32, 24, { seed: 7 });
  engine.setHeatmapOverlay({ hm, fieldArr, vmin: 0, vmax: 60, mode: 'drop_mv', maskMode: 'copper' });

  // Zoom into medium tier so settled targetCap is 768
  engine.fitToBoard(640, 420);
  engine.zoomAt(320, 210, 2.2);
  engine.render(canvas);
  await env.flushMicrotasks();
  env.flushRaf();

  expect(engine._overlayTexCap).toBe(768);
  const initialWorkerPosts = env.postedMessages.length;
  const initialTexVersion = engine._overlayTexVersion;
  const copySpy = vi.spyOn(PcbCanvasFieldWorker, 'copyScalarGrid');
  const paintFieldSpy = vi.spyOn(engine, '_paintField');

  // Run 10 interactive pan + settle cycles within padded bounds
  for (let i = 0; i < 10; i += 1) {
    engine.setInteracting(true);
    engine.panBy(i % 2 === 0 ? 14 : -14, i % 2 === 0 ? 10 : -10);
    engine.render(canvas);
    engine.setInteracting(false);
    engine.render(canvas);
    await env.flushMicrotasks();
    env.flushRaf();
  }

  expect(engine._overlayTexCap).toBe(768);
  expect(engine._overlayTexVersion).toBe(initialTexVersion);
  expect(env.postedMessages.length).toBe(initialWorkerPosts);
  expect(copySpy).not.toHaveBeenCalled();
  expect(paintFieldSpy).not.toHaveBeenCalled();

  // Even a long pan that misses _fieldSurface during interaction must not downgrade _overlayTexCap
  engine.setInteracting(true);
  engine.panBy(1200, 0);
  engine.render(canvas);
  await env.flushMicrotasks();
  expect(engine._overlayTexCap).toBe(768);
  expect(env.postedMessages.length).toBe(initialWorkerPosts);
  expect(copySpy).not.toHaveBeenCalled();

  engine.dispose();
});

test('regression: settled exact-scale reuse preserves padded surfaces and skips base, detail, mask, and field repaints', async () => {
  const env = createCanvasEnv({ blocked: true });
  const { PcbCanvasEngine } = env;
  const engine = PcbCanvasEngine.create({ width: 640, height: 420 });
  const canvas = env.makeCanvas(640, 420);
  const scene = makeScene();
  scene.pours = [{ layer: 'TopLayer', net: 'GND', ext: [[2, 2], [38, 2], [38, 28], [2, 28]], holes: [] }];
  scene.pads = [{ layer: 'TopLayer', net: 'GND', ref: 'U1', x: 20, y: 15, w: 2, h: 2, drill: 0.6 }];
  scene.vias = [{ net: 'GND', x: 15, y: 15, pad: 0.8, drill: 0.4, layers: ['TopLayer'] }];
  engine.setScene(scene);

  const hm = { nx: 24, ny: 24, dx_mm: 1.5, dy_mm: 1.2, origin_mm: [0, 0], layer: 'TopLayer' };
  const fieldArr = makeTestGrid(24, 24, { seed: 4 });
  engine.setHeatmapOverlay({ hm, fieldArr, vmin: 0, vmax: 60, mode: 'drop_mv', maskMode: 'copper' });

  // Zoom in so board extends beyond viewport and settled surfaces retain padding
  engine.fitToBoard(640, 420);
  engine.zoomAt(320, 210, 2.4);
  engine.render(canvas);

  expect(engine._boardBaseMeta.lodTier).toBe('medium');
  expect(engine._boardBaseMeta.dpr).toBeGreaterThan(0);
  expect(engine._boardDetailMeta.lodTier).toBe('medium');
  expect(engine._fieldSurfaceMeta.lodTier).toBe('medium');
  expect(engine._fieldSurfaceMeta.overlayTexVersion).toBe(engine._overlayTexVersion);
  expect(engine._wideMask.meta.lodTier).toBe('medium');
  // Padded surfaces are larger than viewport
  expect(engine._boardBaseMeta.width).toBeGreaterThan(640);
  expect(engine._fieldSurfaceMeta.width).toBeGreaterThan(640);

  const baseW = engine._boardBase.width;
  const fieldW = engine._fieldSurface.width;
  const detailW = engine._boardDetail.width;
  const paintMaskSpy = vi.spyOn(engine, '_paintCopperMask');
  const paintFieldSpy = vi.spyOn(engine, '_paintField');
  const drawPoursSpy = vi.spyOn(engine, '_drawPours');
  const drawViasSpy = vi.spyOn(engine, '_drawVias');

  // Pan within padding: both interactive and settled frames reuse cached surfaces
  engine.setInteracting(true);
  engine.panBy(24, -18);
  engine.render(canvas);
  engine.setInteracting(false);
  engine.render(canvas);
  const mask = engine.getCopperMask();

  expect(mask).toBeTruthy();
  expect(mask.width).toBe(Math.floor(640 * engine.viewport.dpr));
  expect(paintMaskSpy).not.toHaveBeenCalled();
  expect(paintFieldSpy).not.toHaveBeenCalled();
  expect(drawPoursSpy).not.toHaveBeenCalled();
  expect(drawViasSpy).not.toHaveBeenCalled();
  expect(engine._boardBase.width).toBe(baseW);
  expect(engine._fieldSurface.width).toBe(fieldW);
  expect(engine._boardDetail.width).toBe(detailW);
  expect(engine._refineRaf).toBe(0);

  engine.dispose();
});

test('regression: post-zoom staged refinement rebuilds base, field+mask, and detail one per rAF and cancels on new interaction', async () => {
  const env = createCanvasEnv({ blocked: true });
  const { PcbCanvasEngine } = env;
  const engine = PcbCanvasEngine.create({ width: 640, height: 420 });
  const canvas = env.makeCanvas(640, 420);
  const scene = makeScene();
  scene.pours = [{ layer: 'TopLayer', net: 'GND', ext: [[2, 2], [38, 2], [38, 28], [2, 28]], holes: [] }];
  scene.vias = [{ net: 'GND', x: 20, y: 15, pad: 0.8, drill: 0.4, layers: ['TopLayer'] }];
  engine.setScene(scene);

  const hm = { nx: 24, ny: 24, dx_mm: 1.5, dy_mm: 1.2, origin_mm: [0, 0], layer: 'TopLayer' };
  const fieldArr = makeTestGrid(24, 24, { seed: 9 });
  engine.setHeatmapOverlay({ hm, fieldArr, vmin: 0, vmax: 60, mode: 'drop_mv', maskMode: 'copper' });

  engine.fitToBoard(640, 420);
  engine.zoomAt(320, 210, 1.8);
  engine.render(canvas);

  const order = [];
  const origPours = engine._drawPours.bind(engine);
  const origField = engine._paintField.bind(engine);
  const origVias = engine._drawVias.bind(engine);
  engine._drawPours = (...a) => { order.push('base'); return origPours(...a); };
  engine._paintField = (...a) => { order.push('field'); return origField(...a); };
  engine._drawVias = (...a) => { order.push('detail'); return origVias(...a); };

  // Zoom in (scale changes within covering bitmap) and settle
  engine.setInteracting(true);
  engine.zoomAt(320, 210, 1.25);
  engine.render(canvas);
  expect(order).toEqual([]);

  engine.setInteracting(false);
  engine.render(canvas);
  // Settle frame itself blits covering bitmaps without rebuilding any heavy surface
  expect(order).toEqual([]);
  expect(engine._refineRaf).toBeGreaterThan(0);

  // Step 1: flush one rAF -> only _boardBase rebuilds
  // Run one rAF at a time by spying on requestAnimationFrame behavior via flushRaf after checking
  const rafs = [];
  const origRender = engine.render.bind(engine);
  let renders = 0;
  engine.render = (...a) => {
    renders += 1;
    const before = order.length;
    const res = origRender(...a);
    rafs.push(order.slice(before));
    return res;
  };
  env.flushRaf();

  expect(renders).toBe(3);
  expect(rafs).toEqual([['base'], ['field'], ['detail']]);
  expect(order).toEqual(['base', 'field', 'detail']);
  expect(engine._refineRaf).toBe(0);

  // Test cancellation when a new pan starts before staged refinement runs
  order.length = 0;
  engine.render = origRender;
  engine.setInteracting(true);
  engine.zoomAt(320, 210, 1.2);
  engine.render(canvas);
  engine.setInteracting(false);
  engine.render(canvas);
  expect(engine._refineRaf).toBeGreaterThan(0);

  engine.panBy(10, 0);
  expect(engine._refineRaf).toBe(0);
  env.flushRaf();
  expect(order).toEqual([]);

  // Test synchronous override { sync: true } rebuilds all surfaces immediately without scheduling rAF
  engine.render(canvas, { sync: true });
  expect(order).toEqual(['base', 'field', 'detail']);
  expect(engine._refineRaf).toBe(0);

  engine.dispose();
});
