import { describe, expect, test, vi } from 'vitest';
import {
  helpers,
  PhysicsHeatmapOverlays,
  samplePcbViewport,
} from 'panel:dc-vectors';

function makeMockCtx() {
  const ops = [];
  return {
    ops,
    save: vi.fn(),
    restore: vi.fn(),
    setTransform: vi.fn(),
    clearRect: vi.fn(),
    beginPath: vi.fn(),
    moveTo: vi.fn((x, y) => ops.push(['moveTo', x, y])),
    lineTo: vi.fn((x, y) => ops.push(['lineTo', x, y])),
    closePath: vi.fn(),
    stroke: vi.fn(() => ops.push(['stroke'])),
    fill: vi.fn(() => ops.push(['fill'])),
    drawImage: vi.fn((...args) => ops.push(['drawImage', args.length])),
    globalAlpha: 1,
    globalCompositeOperation: 'source-over',
    strokeStyle: '',
    fillStyle: '',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'miter',
  };
}

function makeVectorHeatmap({ nx = 20, ny = 10, jxVal = 8.0, jyVal = -4.0, omitVectors = false } = {}) {
  const count = nx * ny;
  const hm = {
    layer: 'TopLayer',
    nx,
    ny,
    origin_mm: [0, 0],
    dx_mm: 1.0,
    dy_mm: 1.0,
    drop_mv: Array.from({ length: count }, (_, i) => (i % nx) * 0.5),
    j_a_mm2: Array.from({ length: count }, () => Math.hypot(jxVal, jyVal)),
  };
  if (!omitVectors) {
    hm.jx_a_mm2 = Array.from({ length: count }, () => jxVal);
    hm.jy_a_mm2 = Array.from({ length: count }, () => jyVal);
  }
  return hm;
}

describe('DC current vector arrows overlay', () => {
  test('computeCurrentVectorPitch adapts to zoom and caps viewport count at 960', () => {
    const hm = makeVectorHeatmap();
    const { minPitch, maxPitch, maxCount } = PhysicsHeatmapOverlays.CURRENT_VECTOR_LIMITS;
    expect(maxCount).toBe(960);

    const lowZoom = PhysicsHeatmapOverlays.computeCurrentVectorPitch(800, 600, hm, 10);
    const midZoom = PhysicsHeatmapOverlays.computeCurrentVectorPitch(800, 600, hm, 80);
    const highZoom = PhysicsHeatmapOverlays.computeCurrentVectorPitch(800, 600, hm, 300);

    expect(lowZoom).toBeGreaterThanOrEqual(minPitch);
    expect(midZoom).toBeGreaterThan(lowZoom);
    expect(highZoom).toBeLessThanOrEqual(maxPitch);

    // Oversized viewport enforces the 960-arrow cap even above maxPitch.
    const hugePitch = PhysicsHeatmapOverlays.computeCurrentVectorPitch(4000, 3000, hm, 5);
    const approxCount = Math.floor(4000 / hugePitch) * Math.floor(3000 / hugePitch);
    expect(approxCount).toBeLessThanOrEqual(maxCount);
  });

  test('legacy payload without jx_a_mm2/jy_a_mm2 disables toggle with tooltip and draws no arrows', () => {
    document.body.innerHTML = `
      <label id="lblCurrentVectors" title="">
        <input id="chkCurrentVectors" type="checkbox" checked />
        <span>电流矢量</span>
      </label>
      <canvas id="heatmapCanvas" width="400" height="200"></canvas>
    `;
    const legacyHm = makeVectorHeatmap({ omitVectors: true });
    const available = PhysicsHeatmapOverlays.syncCurrentVectorsToggle(legacyHm);
    const chk = /** @type {HTMLInputElement} */ (document.getElementById('chkCurrentVectors'));
    const lbl = document.getElementById('lblCurrentVectors');

    expect(available).toBe(false);
    expect(chk.disabled).toBe(true);
    expect(lbl.title).toContain('不含电流矢量');
    expect(lbl.classList.contains('is-disabled')).toBe(true);

    const canvas = /** @type {HTMLCanvasElement} */ (document.getElementById('heatmapCanvas'));
    const ctx = makeMockCtx();
    vi.spyOn(canvas, 'getContext').mockReturnValue(/** @type {any} */ (ctx));
    const engine = {
      viewport: { width: 400, height: 200, dpr: 1 },
      cam: { scale: 20 },
      worldToScreen: (wx, wy) => [wx * 20, 200 - wy * 20],
      getCopperMask: () => null,
    };
    expect(PhysicsHeatmapOverlays.drawCurrentVectorsOverlay(canvas, engine, legacyHm, {})).toBe(0);
    expect(ctx.stroke).not.toHaveBeenCalled();
  });

  test('renders masked arrows on copper sites and skips masked-out substrate voids', () => {
    document.body.innerHTML = `
      <label id="lblCurrentVectors" title="">
        <input id="chkCurrentVectors" type="checkbox" checked />
        <span>电流矢量</span>
      </label>
      <canvas id="heatmapCanvas" width="400" height="200"></canvas>
    `;
    const hm = makeVectorHeatmap({ nx: 20, ny: 10, jxVal: 10.0, jyVal: 0.0 });
    expect(PhysicsHeatmapOverlays.syncCurrentVectorsToggle(hm)).toBe(true);
    const chk = /** @type {HTMLInputElement} */ (document.getElementById('chkCurrentVectors'));
    expect(chk.disabled).toBe(false);

    const canvas = /** @type {HTMLCanvasElement} */ (document.getElementById('heatmapCanvas'));
    const mainCtx = makeMockCtx();
    const scratchCtx = makeMockCtx();
    const origCreate = document.createElement.bind(document);
    vi.spyOn(document, 'createElement').mockImplementation((tag) => {
      const el = origCreate(tag);
      if (tag === 'canvas') {
        vi.spyOn(el, 'getContext').mockReturnValue(/** @type {any} */ (scratchCtx));
      }
      return el;
    });
    vi.spyOn(canvas, 'getContext').mockReturnValue(/** @type {any} */ (mainCtx));

    // Only left half (x < 200) is copper; right half is masked out (alpha = 0).
    const maskSample = {
      width: 40,
      height: 20,
      data: new Uint8ClampedArray(40 * 20 * 4),
    };
    for (let y = 0; y < 20; y += 1) {
      for (let x = 0; x < 20; x += 1) {
        maskSample.data[((y * 40 + x) << 2) + 3] = 255;
      }
    }
    const fakeMask = { width: 400, height: 200 };
    const engine = {
      viewport: { width: 400, height: 200, dpr: 1 },
      cam: { scale: 20 },
      worldToScreen: (wx, wy) => [wx * 20, 200 - wy * 20],
      getCopperMask: () => fakeMask,
      copperMaskSample: () => maskSample,
    };

    const count = PhysicsHeatmapOverlays.drawCurrentVectorsOverlay(canvas, engine, hm, {});
    expect(count).toBeGreaterThan(0);
    expect(count).toBeLessThanOrEqual(960);
    // Scratch canvas had destination-in applied with the copper mask, then composited to mainCtx.
    expect(scratchCtx.drawImage).toHaveBeenCalledWith(fakeMask, 0, 0, 400, 200);
    expect(mainCtx.drawImage).toHaveBeenCalled();

    // Every moveTo/lineTo on scratchCtx should be near the copper left half (x < 220).
    const xs = scratchCtx.ops
      .filter(([op]) => op === 'moveTo' || op === 'lineTo')
      .map(([, x]) => x);
    expect(xs.length).toBeGreaterThan(0);
    expect(Math.max(...xs)).toBeLessThan(220);

    vi.restoreAllMocks();
  });

  test('samplePcbViewport reports flowAngleDeg on active copper and null on legacy snapshots', () => {
    const hm = makeVectorHeatmap({ nx: 10, ny: 10, jxVal: 1.0, jyVal: -1.0 });
    const engine = {
      viewport: { width: 200, height: 200, dpr: 1 },
      screenToWorld: (px, py) => [px / 20, (200 - py) / 20],
      copperMaskSample: () => null,
      getCopperMask: () => null,
      hitTestFeature: () => null,
    };
    const pr = {
      engine,
      canvas: { getBoundingClientRect: () => ({ left: 0, top: 0 }) },
      hm,
      fieldArr: hm.j_a_mm2,
      unit: 'A/mm²',
    };

    const pt = samplePcbViewport(pr, { clientX: 100, clientY: 100 }, { hitTest: false });
    expect(pt.flowAngleDeg).toBeCloseTo(-45, 5);

    const legacyPr = { ...pr, hm: makeVectorHeatmap({ nx: 10, ny: 10, omitVectors: true }) };
    const legacyPt = samplePcbViewport(legacyPr, { clientX: 100, clientY: 100 }, { hitTest: false });
    expect(legacyPt.flowAngleDeg).toBeNull();
  });

  test('standard display menu includes 电流矢量 and respects disabled state', () => {
    document.body.innerHTML = `
      <div id="edsApp"></div>
      <label id="lblCurrentVectors" title="当前热图快照不含电流矢量数据">
        <input id="chkCurrentVectors" type="checkbox" disabled />
      </label>
      <input id="chkShowHeatmapOverlay" type="checkbox" checked />
      <input id="chkFieldContours" type="checkbox" checked />
      <input id="chkRefinementOverlay" type="checkbox" />
      <input id="chkHlCopper" type="checkbox" checked />
      <input id="chkHlVias" type="checkbox" checked />
      <input id="chkHlComponents" type="checkbox" checked />
      <input id="chkHlModified" type="checkbox" checked />
      <button id="btnDisplay" data-std-menu="display" type="button">显示设置</button>
      <div id="stdMenu" hidden></div>
    `;
    const btn = document.getElementById('btnDisplay');
    const menuEl = document.getElementById('stdMenu');
    vi.spyOn(btn, 'getBoundingClientRect').mockReturnValue({
      left: 0, top: 0, right: 100, bottom: 24, width: 100, height: 24, x: 0, y: 0, toJSON() {},
    });
    vi.spyOn(menuEl, 'getBoundingClientRect').mockReturnValue({
      left: 0, top: 0, right: 180, bottom: 200, width: 180, height: 200, x: 0, y: 0, toJSON() {},
    });
    Object.defineProperty(menuEl, 'offsetWidth', { configurable: true, get: () => 180 });
    Object.defineProperty(menuEl, 'offsetHeight', { configurable: true, get: () => 200 });

    helpers.populateMenu(btn, menuEl);
    const vecBtn = /** @type {HTMLButtonElement|null} */ (
      menuEl.querySelector('[data-filter="chkCurrentVectors"]')
    );
    expect(vecBtn).not.toBeNull();
    expect(vecBtn.textContent).toContain('电流矢量');
    expect(vecBtn.disabled).toBe(true);
    expect(vecBtn.title).toContain('不含电流矢量');
  });
});
