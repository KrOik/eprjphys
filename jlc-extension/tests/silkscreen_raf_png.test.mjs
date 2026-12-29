import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8');

function createPixelCanvasFactory(sourcePixelsByImg) {
  const stats = {
    drawImage: 0,
    drawSourceImage: 0,
    getImageData: 0,
    createImageData: 0,
    putImageData: 0,
    toDataURL: 0,
  };
  const lastPutByCanvas = new WeakMap();
  const realCreateElement = document.createElement.bind(document);

  function make2dContext(canvas) {
    let buffer = new Uint8ClampedArray(Math.max(1, canvas.width || 1) * Math.max(1, canvas.height || 1) * 4);
    const ensureSize = () => {
      const len = Math.max(1, canvas.width || 1) * Math.max(1, canvas.height || 1) * 4;
      if (buffer.length !== len) buffer = new Uint8ClampedArray(len);
    };
    return {
      fillStyle: '#fff',
      strokeStyle: '#000',
      lineWidth: 1,
      font: '12px sans-serif',
      save() {},
      restore() {},
      setTransform() {},
      translate() {},
      rotate() {},
      scale() {},
      setLineDash() {},
      beginPath() {},
      moveTo() {},
      lineTo() {},
      arc() {},
      fill() {},
      stroke() {},
      strokeRect() {},
      fillText() {},
      measureText(txt) { return { width: String(txt).length * 6 }; },
      clearRect() {},
      fillRect() {
        ensureSize();
        buffer.fill(255);
      },
      drawImage(img, _dx, _dy, dw, dh) {
        stats.drawImage += 1;
        ensureSize();
        const src = sourcePixelsByImg.get(img);
        if (src) {
          stats.drawSourceImage += 1;
          const w = dw || canvas.width;
          const h = dh || canvas.height;
          if (src.length === w * h * 4) {
            buffer = new Uint8ClampedArray(src);
          } else {
            for (let i = 0; i < buffer.length; i++) buffer[i] = src[i % src.length];
          }
        }
      },
      getImageData(_x, _y, w, h) {
        stats.getImageData += 1;
        ensureSize();
        return { data: new Uint8ClampedArray(buffer), width: w, height: h };
      },
      createImageData(w, h) {
        stats.createImageData += 1;
        return { data: new Uint8ClampedArray(w * h * 4), width: w, height: h };
      },
      putImageData(imgData) {
        stats.putImageData += 1;
        buffer = new Uint8ClampedArray(imgData.data);
        lastPutByCanvas.set(canvas, new Uint8ClampedArray(imgData.data));
      },
    };
  }

  function install() {
    vi.spyOn(document, 'createElement').mockImplementation((tag, opts) => {
      const el = realCreateElement(tag, opts);
      if (String(tag).toLowerCase() === 'canvas') {
        const ctx = make2dContext(el);
        Object.defineProperty(el, 'getContext', {
          configurable: true,
          value: () => ctx,
        });
        Object.defineProperty(el, 'toDataURL', {
          configurable: true,
          value: (mime = 'image/png') => {
            stats.toDataURL += 1;
            const px = lastPutByCanvas.get(el) || new Uint8ClampedArray(0);
            let hash = 2166136261;
            for (let i = 0; i < px.length; i++) {
              hash ^= px[i];
              hash = Math.imul(hash, 16777619) >>> 0;
            }
            const b64 = Buffer.from(`png:${el.width}x${el.height}:${hash}`).toString('base64');
            return `data:${mime};base64,${b64}`;
          },
        });
      }
      return el;
    });
  }

  return { stats, lastPutByCanvas, make2dContext, install };
}

function makeGradientPixels(width, height) {
  const data = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const idx = (y * width + x) * 4;
      data[idx] = (x * 17 + y * 31) % 256;
      data[idx + 1] = (x * 29 + y * 13 + 40) % 256;
      data[idx + 2] = (x * 7 + y * 53 + 90) % 256;
      data[idx + 3] = 255;
    }
  }
  return data;
}

function installManualRaf() {
  let nextId = 1;
  const pending = new Map();
  const cancelled = [];

  const raf = vi.fn((cb) => {
    const id = nextId++;
    pending.set(id, cb);
    return id;
  });
  const caf = vi.fn((id) => {
    cancelled.push(id);
    pending.delete(id);
  });

  vi.stubGlobal('requestAnimationFrame', raf);
  vi.stubGlobal('cancelAnimationFrame', caf);

  return {
    raf,
    caf,
    cancelled,
    pendingCount: () => pending.size,
    flushAll() {
      const entries = [...pending.entries()];
      pending.clear();
      for (const [, cb] of entries) cb(window.performance.now());
    },
  };
}

function makeFakeBoardEngine() {
  let scene = null;
  const cam = { scale: 4, offsetX: 100, offsetY: 100 };
  const viewport = { width: 400, height: 300 };
  return {
    cam,
    viewport,
    render: vi.fn(),
    zoomAt: vi.fn((_sx, _sy, factor) => { cam.scale *= factor; }),
    panBy: vi.fn((dx, dy) => { cam.offsetX += dx; cam.offsetY += dy; }),
    getScene: vi.fn(() => scene),
    setScene: vi.fn((s) => { scene = s; }),
    setSide: vi.fn(),
    setActiveLayer: vi.fn(),
    setLayerColors: vi.fn(),
    worldToScreen: vi.fn((wx, wy) => [cam.offsetX + wx * cam.scale, cam.offsetY - wy * cam.scale]),
    screenToWorld: vi.fn((sx, sy) => [(sx - cam.offsetX) / cam.scale, (cam.offsetY - sy) / cam.scale]),
  };
}

describe('SilkscreenRenderer grayscale caching & lazy PNG encoding', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  test('caches downscaled grayscale buffer per image and maxWidth with bit-identical output across modes', async () => {
    const pixels = makeGradientPixels(32, 24);
    const imgA = { naturalWidth: 32, naturalHeight: 24, src: 'data:image/png;base64,AAA' };
    const imgFresh1 = { naturalWidth: 32, naturalHeight: 24, src: 'data:image/png;base64,BBB' };
    const imgFresh2 = { naturalWidth: 32, naturalHeight: 24, src: 'data:image/png;base64,CCC' };
    const imgFresh3 = { naturalWidth: 32, naturalHeight: 24, src: 'data:image/png;base64,DDD' };
    const imgFresh4 = { naturalWidth: 32, naturalHeight: 24, src: 'data:image/png;base64,EEE' };

    const sourceMap = new WeakMap([
      [imgA, pixels],
      [imgFresh1, pixels],
      [imgFresh2, pixels],
      [imgFresh3, pixels],
      [imgFresh4, pixels],
    ]);
    const factory = createPixelCanvasFactory(sourceMap);
    factory.install();

    vi.resetModules();
    const { SilkscreenRenderer } = await import('panel:silkscreen-audit');

    // First call populates grayscale cache for (imgA, maxWidth=640)
    const rThresh1 = SilkscreenRenderer.processCustomImage(imgA, { mode: 'threshold', threshold: 120, invert: false, maxWidth: 640 });
    expect(factory.stats.drawImage).toBe(1);
    expect(factory.stats.getImageData).toBe(1);
    expect(factory.stats.toDataURL).toBe(0);

    // Subsequent threshold, floyd, atkinson, and invert calls on imgA reuse the cache
    const rFloyd = SilkscreenRenderer.processCustomImage(imgA, { mode: 'floyd', threshold: 128, invert: false, maxWidth: 640 });
    const rAtkinson = SilkscreenRenderer.processCustomImage(imgA, { mode: 'atkinson', threshold: 140, invert: true, maxWidth: 640 });
    const rThresh2 = SilkscreenRenderer.processCustomImage(imgA, { mode: 'threshold', threshold: 120, invert: false, maxWidth: 640 });

    expect(factory.stats.drawImage).toBe(1);
    expect(factory.stats.getImageData).toBe(1);
    expect(factory.stats.toDataURL).toBe(0);

    // Verify floyd/atkinson did NOT mutate cached grayscale buffer
    expect(factory.lastPutByCanvas.get(rThresh2.canvas)).toEqual(factory.lastPutByCanvas.get(rThresh1.canvas));

    // Verify bit-identical pixel output vs fresh uncached images
    const uncachedThresh = SilkscreenRenderer.processCustomImage(imgFresh1, { mode: 'threshold', threshold: 120, invert: false, maxWidth: 640 });
    const uncachedFloyd = SilkscreenRenderer.processCustomImage(imgFresh2, { mode: 'floyd', threshold: 128, invert: false, maxWidth: 640 });
    const uncachedAtkinson = SilkscreenRenderer.processCustomImage(imgFresh3, { mode: 'atkinson', threshold: 140, invert: true, maxWidth: 640 });

    expect(factory.lastPutByCanvas.get(rThresh1.canvas)).toEqual(factory.lastPutByCanvas.get(uncachedThresh.canvas));
    expect(factory.lastPutByCanvas.get(rFloyd.canvas)).toEqual(factory.lastPutByCanvas.get(uncachedFloyd.canvas));
    expect(factory.lastPutByCanvas.get(rAtkinson.canvas)).toEqual(factory.lastPutByCanvas.get(uncachedAtkinson.canvas));

    // Changing maxWidth misses cache and re-samples
    const prevDraws = factory.stats.drawImage;
    const rSmaller = SilkscreenRenderer.processCustomImage(imgA, { mode: 'threshold', threshold: 120, maxWidth: 32 });
    expect(rSmaller.width).toBe(32);
    expect(factory.stats.drawImage).toBe(prevDraws + 1);
    expect(factory.stats.toDataURL).toBe(0);

    // Suppress unused variable warning
    expect(imgFresh4.naturalWidth).toBe(32);
  });

  test('defers canvas.toDataURL until dataUrl or base64 is read and caches encoded strings', async () => {
    const pixels = makeGradientPixels(16, 16);
    const img = { naturalWidth: 16, naturalHeight: 16, src: 'data:image/png;base64,LAZY' };
    const factory = createPixelCanvasFactory(new WeakMap([[img, pixels]]));
    factory.install();

    vi.resetModules();
    const { SilkscreenRenderer } = await import('panel:silkscreen-audit');

    const res1 = SilkscreenRenderer.processCustomImage(img, { mode: 'threshold', threshold: 128 });
    expect(factory.stats.toDataURL).toBe(0);

    const url1 = res1.dataUrl;
    expect(factory.stats.toDataURL).toBe(1);
    expect(url1.startsWith('data:image/png;base64,')).toBe(true);

    // Second read of dataUrl and base64 must reuse cached result
    expect(res1.dataUrl).toBe(url1);
    expect(res1.base64).toBe(url1.split(',')[1]);
    expect(factory.stats.toDataURL).toBe(1);

    // Reading base64 first also encodes once and caches dataUrl
    const res2 = SilkscreenRenderer.processCustomImage(img, { mode: 'floyd', threshold: 110 });
    expect(factory.stats.toDataURL).toBe(1);
    const b64 = res2.base64;
    expect(b64.length).toBeGreaterThan(0);
    expect(factory.stats.toDataURL).toBe(2);
    expect(res2.dataUrl).toBe(`data:image/png;base64,${b64}`);
    expect(factory.stats.toDataURL).toBe(2);
  });
});

describe('SilkscreenWorkbench RAF coalescing & deferred PNG export', () => {
  let rafCtrl;
  let boardEngine;
  let resizeCallbacks;
  let markDrawCount;
  let pixelFactory;
  let sourcePixelsMap;
  let downloadedBlobs;

  beforeEach(() => {
    document.body.innerHTML = read('../iframe/src/html/silkscreen_workbench.html');
    rafCtrl = installManualRaf();
    boardEngine = makeFakeBoardEngine();
    resizeCallbacks = [];
    markDrawCount = 0;
    downloadedBlobs = [];
    sourcePixelsMap = new WeakMap();
    pixelFactory = createPixelCanvasFactory(sourcePixelsMap);

    // Provide 2D contexts for existing canvases in the DOM
    for (const id of ['silkBoardCanvas', 'silkMarkCanvas', 'silkCustomCanvas', 'silkCompareOrig', 'silkCompareBin']) {
      const c = document.getElementById(id);
      if (c) {
        const ctx = pixelFactory.make2dContext(c);
        if (id === 'silkMarkCanvas') {
          const origClear = ctx.clearRect.bind(ctx);
          ctx.clearRect = (...args) => {
            markDrawCount += 1;
            return origClear(...args);
          };
        }
        Object.defineProperty(c, 'getContext', { configurable: true, value: () => ctx });
        if (id === 'silkBoardCanvas') {
          c.setPointerCapture = vi.fn();
          c.getBoundingClientRect = () => ({ left: 0, top: 0, width: 400, height: 300, right: 400, bottom: 300 });
        }
      }
    }
    const previewWrap = document.getElementById('silkBoardPreviewWrap');
    if (previewWrap) {
      previewWrap.getBoundingClientRect = () => ({ left: 0, top: 0, width: 400, height: 300, right: 400, bottom: 300 });
    }

    pixelFactory.install();

    // Stub globals expected by silkscreen_workbench.js
    vi.stubGlobal('$', (id) => document.getElementById(id));
    vi.stubGlobal('escapeHtml', (s) => String(s ?? '')
      .replaceAll('&', '&amp;')
      .replaceAll('<', '&lt;')
      .replaceAll('>', '&gt;')
      .replaceAll('"', '&quot;'));
    vi.stubGlobal('Bus', { on: vi.fn(), emit: vi.fn() });
    vi.stubGlobal('PcbCanvasEngine', { create: vi.fn(() => boardEngine) });
    vi.stubGlobal('ResizeObserver', class {
      constructor(cb) { resizeCallbacks.push(cb); }
      observe() {}
      disconnect() {}
    });
    vi.stubGlobal('URL', Object.assign(globalThis.URL, {
      createObjectURL: vi.fn(() => 'blob:mock-url'),
      revokeObjectURL: vi.fn(),
    }));
    vi.stubGlobal('downloadTextBlob', vi.fn());
    // Capture anchor downloads triggered by downloadBinaryBlob
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () {
      downloadedBlobs.push({ href: this.href, download: this.download });
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  function makePointerEvent(type, { pointerId = 1, button = 0, clientX = 0, clientY = 0, shiftKey = false } = {}) {
    const ev = new window.MouseEvent(type, { bubbles: true, cancelable: true, button, clientX, clientY, shiftKey });
    Object.defineProperty(ev, 'pointerId', { value: pointerId });
    return ev;
  }

  async function mountWorkbench() {
    vi.resetModules();
    const mod = await import('panel:silkscreen-audit');
    mod.state.pcbScene = {
      bbox_mm: [0, 0, 100, 80],
      outline_mm: [[0, 0], [100, 0], [100, 80], [0, 80]],
      layers: [],
    };
    mod.SilkscreenWorkbench.bind();
    mod.SilkscreenWorkbench.open();
    return mod;
  }

  test('coalesces burst of wheel, pointermove pan, and ResizeObserver into one renderBoardPreview per frame', async () => {
    await mountWorkbench();
    const canvas = document.getElementById('silkBoardCanvas');

    boardEngine.render.mockClear();
    boardEngine.zoomAt.mockClear();

    // Burst of 10 wheel events within one frame
    for (let i = 0; i < 10; i++) {
      canvas.dispatchEvent(new window.WheelEvent('wheel', { deltaY: -100, clientX: 200, clientY: 150, cancelable: true }));
    }
    expect(boardEngine.zoomAt).toHaveBeenCalledTimes(10);
    expect(boardEngine.render).toHaveBeenCalledTimes(0);
    expect(rafCtrl.pendingCount()).toBe(1);

    rafCtrl.flushAll();
    expect(boardEngine.render).toHaveBeenCalledTimes(1);

    // Burst of 20 pointermove pan events within one frame
    boardEngine.render.mockClear();
    boardEngine.panBy.mockClear();
    canvas.dispatchEvent(makePointerEvent('pointerdown', { pointerId: 1, button: 2, clientX: 10, clientY: 10 }));
    for (let i = 1; i <= 20; i++) {
      canvas.dispatchEvent(makePointerEvent('pointermove', { pointerId: 1, clientX: 10 + i * 2, clientY: 10 + i }));
    }
    expect(boardEngine.panBy).toHaveBeenCalledTimes(20);
    expect(boardEngine.render).toHaveBeenCalledTimes(0);
    expect(rafCtrl.pendingCount()).toBe(1);

    rafCtrl.flushAll();
    expect(boardEngine.render).toHaveBeenCalledTimes(1);
    canvas.dispatchEvent(makePointerEvent('pointerup', { pointerId: 1 }));

    // Burst of 5 ResizeObserver callbacks within one frame
    boardEngine.render.mockClear();
    expect(resizeCallbacks.length).toBeGreaterThan(0);
    for (let i = 0; i < 5; i++) {
      resizeCallbacks[0]();
    }
    expect(boardEngine.render).toHaveBeenCalledTimes(0);
    expect(rafCtrl.pendingCount()).toBe(1);

    rafCtrl.flushAll();
    expect(boardEngine.render).toHaveBeenCalledTimes(1);
  });

  test('coalesces mark, resize, and rotate pointermove events and flushes synchronously on endDrag with no stray repaint', async () => {
    const { SilkscreenRenderer, SilkscreenWorkbench } = await mountWorkbench();
    const canvas = document.getElementById('silkBoardCanvas');
    const dfmSpy = vi.spyOn(SilkscreenRenderer, 'evaluateDfm');

    // Compute current mark screen center (anchor='center' => (50, 40) mm)
    const [cx, cy] = boardEngine.worldToScreen(50, 40);

    // 1. Mark body drag: 15 pointermove events => at most 1 drawMark per frame
    markDrawCount = 0;
    canvas.dispatchEvent(makePointerEvent('pointerdown', { pointerId: 2, button: 0, clientX: cx, clientY: cy }));
    for (let i = 1; i <= 15; i++) {
      canvas.dispatchEvent(makePointerEvent('pointermove', { pointerId: 2, clientX: cx + i, clientY: cy + i }));
    }
    expect(markDrawCount).toBe(0);
    expect(rafCtrl.pendingCount()).toBe(1);
    rafCtrl.flushAll();
    expect(markDrawCount).toBe(1);
    canvas.dispatchEvent(makePointerEvent('pointerup', { pointerId: 2 }));

    // 2. Resize drag: 15 pointermove events => at most 1 drawMark and 1 evaluateDfm per frame
    const [cx2, cy2] = boardEngine.worldToScreen(
      Number(document.getElementById('silkPosX').value),
      Number(document.getElementById('silkPosY').value),
    );
    // Read actual rendered dimensions from readout
    const dimText = document.getElementById('silkDimReadout').textContent;
    const match = /([\d.]+)\s*×\s*([\d.]+)/.exec(dimText);
    const wPx = Math.max(8, Number(match[1]) * boardEngine.cam.scale);
    const hPx = Math.max(8, Number(match[2]) * boardEngine.cam.scale);
    const seX = cx2 + wPx / 2;
    const seY = cy2 + hPx / 2;

    const heightBeforeResize = document.getElementById('silkHeightInput').value;
    markDrawCount = 0;
    dfmSpy.mockClear();
    canvas.dispatchEvent(makePointerEvent('pointerdown', { pointerId: 3, button: 0, clientX: seX, clientY: seY }));
    for (let i = 1; i <= 15; i++) {
      canvas.dispatchEvent(makePointerEvent('pointermove', { pointerId: 3, clientX: seX + i * 2, clientY: seY + i * 2 }));
    }
    expect(markDrawCount).toBe(0);
    expect(dfmSpy).toHaveBeenCalledTimes(0);
    expect(rafCtrl.pendingCount()).toBe(1);

    rafCtrl.flushAll();
    expect(markDrawCount).toBe(1);
    expect(dfmSpy).toHaveBeenCalledTimes(1);

    // Trigger another resize move and endDrag BEFORE RAF runs -> must cancel RAF, flush synchronously, no stray repaint
    markDrawCount = 0;
    dfmSpy.mockClear();
    rafCtrl.caf.mockClear();
    canvas.dispatchEvent(makePointerEvent('pointermove', { pointerId: 3, clientX: seX + 40, clientY: seY + 40 }));
    expect(rafCtrl.pendingCount()).toBe(1);

    canvas.dispatchEvent(makePointerEvent('pointerup', { pointerId: 3 }));
    expect(rafCtrl.caf).toHaveBeenCalledTimes(1);
    expect(rafCtrl.pendingCount()).toBe(0);
    expect(markDrawCount).toBe(1);
    expect(dfmSpy).toHaveBeenCalledTimes(1);

    const heightAfterResize = document.getElementById('silkHeightInput').value;
    expect(heightAfterResize).not.toBe(heightBeforeResize);

    // Verify undo snapshot was committed with exact pre/post resize state
    SilkscreenWorkbench.undo();
    expect(document.getElementById('silkHeightInput').value).toBe(heightBeforeResize);
    SilkscreenWorkbench.redo();
    expect(document.getElementById('silkHeightInput').value).toBe(heightAfterResize);

    // Flushing RAF afterward must NOT trigger any stray repaint
    markDrawCount = 0;
    rafCtrl.flushAll();
    expect(markDrawCount).toBe(0);

    // 3. Rotate drag: coalesce pointermove and cancel + flush synchronously on endDrag
    const [cx3, cy3] = boardEngine.worldToScreen(
      Number(document.getElementById('silkPosX').value),
      Number(document.getElementById('silkPosY').value),
    );
    const dimText3 = document.getElementById('silkDimReadout').textContent;
    const match3 = /([\d.]+)\s*×\s*([\d.]+)/.exec(dimText3);
    const hPx3 = Math.max(8, Number(match3[2]) * boardEngine.cam.scale);
    const rotX = cx3;
    const rotY = cy3 - hPx3 / 2 - 22;

    canvas.dispatchEvent(makePointerEvent('pointerdown', { pointerId: 4, button: 0, clientX: rotX, clientY: rotY }));
    markDrawCount = 0;
    for (let i = 1; i <= 10; i++) {
      canvas.dispatchEvent(makePointerEvent('pointermove', { pointerId: 4, clientX: rotX + i * 5, clientY: rotY + i * 2 }));
    }
    expect(markDrawCount).toBe(0);
    expect(rafCtrl.pendingCount()).toBe(1);

    rafCtrl.caf.mockClear();
    canvas.dispatchEvent(makePointerEvent('pointerup', { pointerId: 4 }));
    expect(rafCtrl.caf).toHaveBeenCalledTimes(1);
    expect(rafCtrl.pendingCount()).toBe(0);
    expect(markDrawCount).toBe(1);

    // No stray repaint after rotate endDrag
    markDrawCount = 0;
    rafCtrl.flushAll();
    expect(markDrawCount).toBe(0);
  });

  test('coalesces silkCustomThreshold/silkCustomMode with RAF, skips toDataURL during previews, and exports exact PNG', async () => {
    const { SilkscreenRenderer, eprjphysTaskModule } = await mountWorkbench();
    const processSpy = vi.spyOn(SilkscreenRenderer, 'processCustomImage');

    // Switch to custom mode
    const customBtn = document.querySelector('#silkModes [data-mode="custom"]');
    customBtn.click();

    // Mock FileReader and Image to load a 64x48 custom image
    const pixels = makeGradientPixels(64, 48);
    vi.stubGlobal('FileReader', class {
      readAsDataURL() {
        this.result = 'data:image/png;base64,MOCKIMG';
        this.onload?.();
      }
    });
    vi.stubGlobal('Image', class {
      constructor() {
        this.naturalWidth = 64;
        this.naturalHeight = 48;
        sourcePixelsMap.set(this, pixels);
      }
      set src(val) {
        this._src = val;
        this.onload?.();
      }
      get src() {
        return this._src || '';
      }
    });

    const fileInput = document.getElementById('silkCustomFile');
    Object.defineProperty(fileInput, 'files', {
      configurable: true,
      value: [new window.File(['x'], 'logo.png', { type: 'image/png' })],
    });
    fileInput.dispatchEvent(new Event('change'));

    expect(processSpy).toHaveBeenCalledTimes(1);
    expect(pixelFactory.stats.toDataURL).toBe(0);

    // Drag threshold slider 10 times within a single animation frame
    processSpy.mockClear();
    const slider = document.getElementById('silkCustomThreshold');
    const readout = document.getElementById('silkCustomThresholdVal');
    for (let i = 1; i <= 10; i++) {
      slider.value = String(80 + i * 10);
      slider.dispatchEvent(new Event('input'));
      // Numeric label updates immediately on every input
      expect(readout.textContent).toBe(String(80 + i * 10));
    }
    expect(processSpy).toHaveBeenCalledTimes(0);
    expect(pixelFactory.stats.toDataURL).toBe(0);
    expect(rafCtrl.pendingCount()).toBe(1);

    // Flush RAF -> processCustomImage runs once, still zero toDataURL, zero extra source drawImage/getImageData
    const drawsBefore = pixelFactory.stats.drawSourceImage;
    const readsBefore = pixelFactory.stats.getImageData;
    rafCtrl.flushAll();
    expect(processSpy).toHaveBeenCalledTimes(1);
    expect(pixelFactory.stats.drawSourceImage).toBe(drawsBefore);
    expect(pixelFactory.stats.getImageData).toBe(readsBefore);
    expect(pixelFactory.stats.toDataURL).toBe(0);

    // Switching dithering mode also coalesces with RAF and skips toDataURL
    processSpy.mockClear();
    const modeSel = document.getElementById('silkCustomMode');
    modeSel.value = 'floyd';
    modeSel.dispatchEvent(new Event('change'));
    modeSel.value = 'atkinson';
    modeSel.dispatchEvent(new Event('change'));
    expect(processSpy).toHaveBeenCalledTimes(0);
    expect(rafCtrl.pendingCount()).toBe(1);

    // Clicking Export PNG before RAF flushes synchronously encodes the latest mode ('atkinson') once
    downloadedBlobs.length = 0;
    document.getElementById('btnSilkExportPng').click();
    expect(processSpy).toHaveBeenCalledTimes(1);
    expect(processSpy.mock.calls[0][1].mode).toBe('atkinson');
    expect(pixelFactory.stats.toDataURL).toBe(1);
    expect(downloadedBlobs.length).toBe(1);
    expect(downloadedBlobs[0].href.startsWith('data:image/png;base64,')).toBe(true);

    // A second Export PNG click reuses the cached dataUrl without calling toDataURL again
    document.getElementById('btnSilkExportPng').click();
    expect(pixelFactory.stats.toDataURL).toBe(1);
    expect(downloadedBlobs[1].href).toBe(downloadedBlobs[0].href);

    // Place to PCB reuses the same cached base64 PNG bytes without re-encoding
    const placePayloads = [];
    const origPlaceHandler = eprjphysTaskModule.handlers['/bridge/eprjphys/silkscreen/place'];
    eprjphysTaskModule.handlers['/bridge/eprjphys/silkscreen/place'] = vi.fn(async (payload) => {
      placePayloads.push(payload);
      return { ok: true, primitiveId: 'prim-1' };
    });
    vi.stubGlobal('eda', {
      pcb_Document: {
        getCurrentDocumentInfo: vi.fn(async () => ({ uuid: 'doc-1', name: 'board-1' })),
      },
      dmt_Project: {
        getCurrentProjectInfo: vi.fn(async () => ({ uuid: 'proj-1', friendlyName: 'proj-1' })),
      },
    });
    vi.stubGlobal('readEdaProjectContext', vi.fn(async () => ({
      hasOpenPcb: true,
      documentUuid: 'doc-1',
      projectUuid: 'proj-1',
      boardName: 'board-1',
    })));
    try {
      const placeBtn = document.getElementById('btnSilkPlace');
      placeBtn.disabled = false;
      placeBtn.click();
      await vi.waitFor(() => expect(placePayloads.length).toBe(1));
      expect(placePayloads[0].pngBase64).toBe(downloadedBlobs[0].href.split(',')[1]);
      expect(pixelFactory.stats.toDataURL).toBe(1);
    } finally {
      eprjphysTaskModule.handlers['/bridge/eprjphys/silkscreen/place'] = origPlaceHandler;
    }
  });
});
