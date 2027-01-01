import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { performance } from 'node:perf_hooks';
import {
  getPcbCanvasEngine,
  createThermalCanvas,
} from 'panel:thermal-canvas';
import panelHtml from '../iframe/src/html/physics_thermal.html?raw';

function makeMock2dContext() {
  return {
    save() {},
    restore() {},
    setTransform() {},
    scale() {},
    translate() {},
    rotate() {},
    clearRect() {},
    fillRect() {},
    strokeRect() {},
    beginPath() {},
    closePath() {},
    moveTo() {},
    lineTo() {},
    rect() {},
    roundRect() {},
    arc() {},
    clip() {},
    fill() {},
    stroke() {},
    setLineDash() {},
    drawImage() {},
    fillText() {},
    measureText(text) { return { width: String(text || '').length * 6.5 }; },
    createLinearGradient() { return { addColorStop() {} }; },
    createPattern() { return {}; },
    createImageData(w, h) {
      return { width: w, height: h, data: new Uint8ClampedArray(Math.max(1, w) * Math.max(1, h) * 4) };
    },
    putImageData() {},
    getImageData(_x, _y, w, h) {
      return { width: w, height: h, data: new Uint8ClampedArray(Math.max(1, w) * Math.max(1, h) * 4) };
    },
    fillStyle: '',
    strokeStyle: '',
    globalAlpha: 1,
    globalCompositeOperation: 'source-over',
    font: '',
    textAlign: 'start',
    textBaseline: 'alphabetic',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'miter',
    imageSmoothingEnabled: true,
  };
}

function makeScene(wMm = 80, hMm = 60) {
  return {
    bbox: [0, 0, wMm, hMm],
    layers: [{ name: 'TopLayer', layer_id: 1 }],
    outline: {
      exterior: [[0, 0], [wMm, 0], [wMm, hMm], [0, hMm]],
      cutouts: [],
    },
    vias: [],
    pads: [],
    traces: [],
    pours: [],
    components: [],
  };
}

function makeGridResult(nx, ny, offsetC = 0) {
  const arr = new Float32Array(nx * ny);
  for (let iy = 0; iy < ny; iy += 1) {
    for (let ix = 0; ix < nx; ix += 1) {
      const dx = (ix / nx) - 0.5;
      const dy = (iy / ny) - 0.5;
      arr[iy * nx + ix] = 25 + offsetC + 45 * Math.exp(-(dx * dx + dy * dy) * 14);
    }
  }
  return {
    nx,
    ny,
    dx_mm: 80 / nx,
    origin_mm: [0, 0],
    fields: [{ layer: 'TopLayer', temp_c: arr }],
    devices: [],
    min_temp_c: 25,
    peak_temp_c: 70 + offsetC,
    _locked_scale_min_c: 25,
    _locked_scale_max_c: 85,
    solved_ambient_c: 25,
  };
}

describe('ThermalCanvasView scrubbing tier and transient scrub performance', () => {
  let origGetContext;
  let origCreateElement;
  let createdView;

  beforeEach(() => {
    document.body.innerHTML = panelHtml;
    const thCanvas = document.getElementById('thCanvas');
    Object.defineProperty(thCanvas, 'offsetParent', { configurable: true, get: () => document.body });
    const rect = () => ({ left: 0, top: 0, width: 640, height: 480, right: 640, bottom: 480 });
    thCanvas.getBoundingClientRect = rect;
    if (thCanvas.parentElement) thCanvas.parentElement.getBoundingClientRect = rect;

    origGetContext = window.HTMLCanvasElement.prototype.getContext;
    window.HTMLCanvasElement.prototype.getContext = function getContext() {
      if (!this._mockCtx) this._mockCtx = makeMock2dContext();
      return this._mockCtx;
    };
    origCreateElement = document.createElement.bind(document);
    createdView = null;
  });

  afterEach(() => {
    if (createdView && typeof createdView.dispose === 'function') {
      createdView.dispose();
      createdView = null;
    }
    window.HTMLCanvasElement.prototype.getContext = origGetContext;
    if (origCreateElement) {
      document.createElement = origCreateElement;
    }
    vi.restoreAllMocks();
  });

  test('update(..., { scrubbing: true }) selects 320px interactive tier and settling restores full 768px cap', () => {
    const engine = getPcbCanvasEngine();
    engine._syncOverlayOnly = true;
    const view = createThermalCanvas(() => {}, {});
    createdView = view;

    const scene = makeScene();
    const resA = makeGridResult(64, 64, 0);
    const resB = makeGridResult(64, 64, 8);

    // Zoomed-in (medium/detail LOD) exercises the full 768px settled cap
    view.update(scene, resA, 0, [], null);
    const overviewCap = engine._overlayTexCap;
    expect(overviewCap).toBe(512);
    engine.cam.isFitted = false;
    engine.cam.scale = engine._getFitScale(640, 480) * 2.0;

    // Default call without opts stays backwards-compatible (scrubbing = false -> 768px cap)
    view.update(scene, resA, 0, [], null);
    expect(engine.overlay.hm.scrubbing).toBe(false);
    expect(engine._overlayTexCap).toBe(768);

    // Active drag passes { scrubbing: true } -> 320px cap and interactive LOD tier
    view.update(scene, resB, 0, [], null, { scrubbing: true });
    expect(engine.overlay.hm.scrubbing).toBe(true);
    expect(engine._overlayTexCap).toBe(320);
    expect(engine._activeLod.tier).toBe('interactive');

    // Settled pass on the same snapshot clears scrubbing and upgrades texture back to 768px
    view.update(scene, resB, 0, [], null, { scrubbing: false });
    expect(engine.overlay.hm.scrubbing).toBe(false);
    expect(engine._overlayTexCap).toBe(768);
    expect(engine._activeLod.tier).not.toBe('interactive');
  });

  test('320px scrubbing texture synthesis stays under 10 ms/frame and beats 768px across 64x64 to 160x120 grids', () => {
    const engine = getPcbCanvasEngine();
    engine._syncOverlayOnly = true;
    const view = createThermalCanvas(() => {}, {});
    createdView = view;
    const scene = makeScene();

    const grids = [
      [64, 64],
      [100, 80],
      [160, 120],
    ];

    for (const [nx, ny] of grids) {
      const snaps = Array.from({ length: 6 }, (_, i) => makeGridResult(nx, ny, i * 2));
      // Warm up JIT and enter medium/detail LOD so settled cap is 768px
      view.update(scene, snaps[0], 0, [], null, { scrubbing: true });
      engine.cam.isFitted = false;
      engine.cam.scale = engine._getFitScale(640, 480) * 2.0;
      view.update(scene, snaps[1], 0, [], null, { scrubbing: true });
      expect(engine._overlayTexCap).toBe(320);
      expect(Math.max(engine.overlay.offscreen.width, engine.overlay.offscreen.height)).toBeLessThanOrEqual(320);

      // Measure 320px scrubbing texture synthesis per frame (median filters GC/scheduler spikes)
      const iters = 12;
      const scrubSamples = [];
      for (let i = 0; i < iters; i += 1) {
        const snap = snaps[i % snaps.length];
        engine.overlay.fieldArr = snap.fields[0].temp_c;
        engine.overlay.offscreen = null;
        engine._overlayTexCap = 0;
        const t0 = performance.now();
        engine._buildOverlayOffscreen();
        scrubSamples.push(performance.now() - t0);
      }
      scrubSamples.sort((a, b) => a - b);
      const medianScrubMs = scrubSamples[Math.floor(scrubSamples.length / 2)];
      const scrubPixels = engine.overlay.offscreen.width * engine.overlay.offscreen.height;

      expect(engine.overlay.hm.scrubbing).toBe(true);
      expect(engine._overlayTexCap).toBe(320);
      expect(medianScrubMs).toBeLessThan(10);

      // Verify settling restores 768px cap and full texture dimensions
      view.update(scene, snaps[0], 0, [], null, { scrubbing: false });
      expect(engine.overlay.hm.scrubbing).toBe(false);
      expect(engine._overlayTexCap).toBe(768);
      const fullPixels = engine.overlay.offscreen.width * engine.overlay.offscreen.height;
      expect(Math.max(engine.overlay.offscreen.width, engine.overlay.offscreen.height)).toBeGreaterThan(320);
      expect(scrubPixels / fullPixels).toBeLessThan(0.35);

      const fullSamples = [];
      for (let i = 0; i < 5; i += 1) {
        const snap = snaps[i % snaps.length];
        engine.overlay.fieldArr = snap.fields[0].temp_c;
        engine.overlay.offscreen = null;
        engine._overlayTexCap = 0;
        const t0 = performance.now();
        engine._buildOverlayOffscreen();
        fullSamples.push(performance.now() - t0);
      }
      fullSamples.sort((a, b) => a - b);
      const medianFullMs = fullSamples[Math.floor(fullSamples.length / 2)];
      expect(engine._overlayTexCap).toBe(768);
      expect(medianScrubMs).toBeLessThan(medianFullMs);
    }
  });
});
