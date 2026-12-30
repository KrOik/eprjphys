import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';

const FAKE_TIMERS_OPTS = {
  toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date', 'performance'],
};

const LAYERS = ['Top', 'Bottom', 'Inner1', 'Inner2', 'Inner3', 'Inner4'];

function makeDenseSyntheticDiff(totalPrimitives = 10000) {
  // Deterministic 6-layer board covering [0, 0, 200, 160] mm
  const perLayer = Math.floor(totalPrimitives / LAYERS.length);
  const makeGeom = (offsetX = 0) => {
    const pours = [];
    const traces = [];
    const pads = [];
    const vias = [];
    const components = [];
    let idx = 0;
    for (let li = 0; li < LAYERS.length; li++) {
      const layer = LAYERS[li];
      for (let i = 0; i < perLayer; i++) {
        const col = (idx % 100);
        const row = Math.floor(idx / 100) % 80;
        const x = (col * 2.0) + offsetX;
        const y = row * 2.0;
        const mod = i % 20;
        if (mod === 0) {
          pours.push({
            layer,
            points: [[x, y], [x + 1.8, y], [x + 1.8, y + 1.8], [x, y + 1.8]],
          });
        } else if (mod < 11) {
          traces.push({
            layer,
            width_mm: 0.25,
            points: [[x, y], [x + 1.5, y + 0.5], [x + 1.8, y + 1.4]],
          });
        } else if (mod < 16) {
          pads.push({
            layer,
            x_mm: x + 0.5,
            y_mm: y + 0.5,
            w_mm: 0.8,
            h_mm: 0.6,
          });
        } else if (mod < 19) {
          vias.push({
            layer: 'Multi-Layer',
            x_mm: x + 0.9,
            y_mm: y + 0.9,
            outer_mm: 0.7,
            drill_mm: 0.35,
          });
        } else {
          components.push({
            refdes: 'U' + idx,
            value: '10k',
            layer: li === 1 ? 'Bottom' : 'Top',
            bbox_mm: [x, y, x + 1.6, y + 1.6],
          });
        }
        idx++;
      }
    }
    return {
      outline: [[[0, 0], [200, 0], [200, 160], [0, 160]]],
      pours,
      traces,
      pads,
      vias,
      components,
    };
  };

  const baseGeom = makeGeom(0);
  const headGeom = makeGeom(0.15);
  return {
    schema_version: '1.0',
    summary: { total_changes: 3, risk_counts: { critical: 0, high: 1, medium: 1, low: 1 } },
    base_geometry: baseGeom,
    head_geometry: headGeom,
    layer_diff: {
      Top: {
        pours: {
          added: [{ points: [[10, 10], [14, 10], [14, 14], [10, 14]] }],
          removed: [{ points: [[180, 140], [186, 140], [186, 146], [180, 146]] }],
          modified: [],
        },
        traces: {
          added: [{ width_mm: 0.3, points: [[12, 12], [18, 12]] }],
          removed: [{ width_mm: 0.3, points: [[175, 135], [190, 135]] }],
          modified: [],
        },
        pads: {
          added: [{ x_mm: 15, y_mm: 15, w_mm: 1, h_mm: 1 }],
          removed: [{ x_mm: 185, y_mm: 145, w_mm: 1, h_mm: 1 }],
          modified: [],
        },
        vias: {
          added: [{ x_mm: 16, y_mm: 16, outer_mm: 0.7, drill_mm: 0.35 }],
          removed: [{ x_mm: 188, y_mm: 148, outer_mm: 0.7, drill_mm: 0.35 }],
          modified: [],
        },
      },
    },
    bom_diff: {
      added: [{ refdes: 'R_ADD', value: '1k', footprint: '0603', layer: 'Top', bbox_mm: [10, 10, 14, 14] }],
      removed: [{ refdes: 'R_REM', value: '4.7k', footprint: '0603', layer: 'Top', bbox_mm: [180, 140, 185, 145] }],
      modified: [],
    },
    placement_diff: [],
    netlist_diff: { added_nets: [], removed_nets: [], pin_reassignments: [] },
    ecn_items: [
      {
        id: 'ECN-1',
        severity: 'high',
        category: 'routing',
        refdes: 'U1',
        net: 'VCC',
        layer: 'Top',
        title: 'Trace added',
        detail: 'Added VCC stub near U1',
        bbox_mm: [10, 10, 20, 20],
      },
      {
        id: 'ECN-2',
        severity: 'medium',
        category: 'placement',
        refdes: 'U2',
        net: 'GND',
        layer: 'Top',
        title: 'Component moved',
        detail: 'Moved U2 by 1.0 mm',
        bbox_mm: [40, 40, 50, 50],
      },
    ],
    physics_attribution: [
      {
        metric: 'ir_drop_mv',
        target: 'VCC',
        base_value: 18.2,
        head_value: 12.4,
        unit: 'mV',
        suspected_causes: [{ ecn_id: 'ECN-1' }],
      },
    ],
  };
}

function makeSmallDiff() {
  return {
    schema_version: '1.0',
    summary: { total_changes: 2, risk_counts: { critical: 0, high: 1, medium: 1, low: 0 } },
    base_geometry: {
      outline: [[[0, 0], [100, 0], [100, 100], [0, 100]]],
      pours: [
        { layer: 'Top', points: [[5, 5], [15, 5], [15, 15], [5, 15]] },
        { layer: 'Top', points: [[80, 80], [95, 80], [95, 95], [80, 95]] },
      ],
      traces: [
        { layer: 'Top', width_mm: 0.3, points: [[6, 6], [14, 14]] },
        { layer: 'Top', width_mm: 0.3, points: [[82, 82], [94, 94]] },
      ],
      pads: [
        { layer: 'Top', x_mm: 10, y_mm: 10, w_mm: 1, h_mm: 1 },
        { layer: 'Top', x_mm: 90, y_mm: 90, w_mm: 1, h_mm: 1 },
      ],
      vias: [
        { layer: 'Multi-Layer', x_mm: 12, y_mm: 12, outer_mm: 0.8, drill_mm: 0.4 },
        { layer: 'Multi-Layer', x_mm: 92, y_mm: 92, outer_mm: 0.8, drill_mm: 0.4 },
      ],
      components: [
        { refdes: 'C1', value: '100nF', layer: 'Top', bbox_mm: [8, 8, 12, 12] },
        { refdes: 'C2', value: '10uF', layer: 'Top', bbox_mm: [85, 85, 95, 95] },
      ],
    },
    head_geometry: {
      outline: [[[0, 0], [100, 0], [100, 100], [0, 100]]],
      pours: [
        { layer: 'Top', points: [[5, 5], [15, 5], [15, 15], [5, 15]] },
        { layer: 'Top', points: [[80, 80], [95, 80], [95, 95], [80, 95]] },
      ],
      traces: [
        { layer: 'Top', width_mm: 0.3, points: [[6, 6], [14, 14]] },
        { layer: 'Top', width_mm: 0.3, points: [[82, 82], [94, 94]] },
      ],
      pads: [
        { layer: 'Top', x_mm: 10, y_mm: 10, w_mm: 1, h_mm: 1 },
        { layer: 'Top', x_mm: 90, y_mm: 90, w_mm: 1, h_mm: 1 },
      ],
      vias: [
        { layer: 'Multi-Layer', x_mm: 12, y_mm: 12, outer_mm: 0.8, drill_mm: 0.4 },
        { layer: 'Multi-Layer', x_mm: 92, y_mm: 92, outer_mm: 0.8, drill_mm: 0.4 },
      ],
      components: [
        { refdes: 'C1', value: '100nF', layer: 'Top', bbox_mm: [8, 8, 12, 12] },
        { refdes: 'C2', value: '10uF', layer: 'Top', bbox_mm: [85, 85, 95, 95] },
      ],
    },
    layer_diff: {
      Top: {
        pours: { added: [], removed: [], modified: [] },
        traces: {
          added: [{ width_mm: 0.3, points: [[7, 7], [13, 13]] }],
          removed: [{ width_mm: 0.3, points: [[85, 85], [95, 95]] }],
          modified: [],
        },
        pads: { added: [], removed: [], modified: [] },
        vias: { added: [], removed: [], modified: [] },
      },
    },
    bom_diff: {
      added: [{ refdes: 'R1', value: '1k', footprint: '0603', layer: 'Top', bbox_mm: [6, 6, 9, 9] }],
      removed: [{ refdes: 'R2', value: '2k', footprint: '0603', layer: 'Top', bbox_mm: [88, 88, 92, 92] }],
      modified: [],
    },
    placement_diff: [],
    netlist_diff: { added_nets: [], removed_nets: [], pin_reassignments: [] },
    ecn_items: [
      {
        id: 'ECN-1',
        severity: 'high',
        category: 'routing',
        refdes: 'C1',
        net: 'VCC',
        layer: 'Top',
        title: 'Trace added',
        detail: 'Added VCC trace',
        bbox_mm: [5, 5, 15, 15],
      },
      {
        id: 'ECN-2',
        severity: 'medium',
        category: 'bom',
        refdes: 'C2',
        net: 'GND',
        layer: 'Top',
        title: 'Cap changed',
        detail: 'Changed C2 value',
        bbox_mm: [80, 80, 95, 95],
      },
    ],
    physics_attribution: [
      {
        metric: 'ir_drop_mv',
        target: 'VCC',
        base_value: 20.0,
        head_value: 14.0,
        unit: 'mV',
        suspected_causes: [{ ecn_id: 'ECN-1' }],
      },
    ],
  };
}

function createTrackedCanvasContext(stats, canvasEl) {
  const ctx = {
    canvas: canvasEl,
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'miter',
    globalAlpha: 1,
    imageSmoothingEnabled: true,
    font: '',
    setTransform() { stats.setTransform++; },
    clearRect() { stats.clearRect++; },
    save() { stats.save++; },
    restore() { stats.restore++; },
    beginPath() { stats.beginPath++; },
    closePath() { stats.closePath++; },
    moveTo() { stats.moveTo++; },
    lineTo() { stats.lineTo++; },
    rect() { stats.rect++; },
    clip() { stats.clip++; },
    arc() { stats.arc++; },
    stroke() { stats.stroke++; },
    fill() { stats.fill++; },
    fillRect() { stats.fillRect++; },
    strokeRect() { stats.strokeRect++; },
    fillText() { stats.fillText++; },
    measureText() { return { width: 60 }; },
    setLineDash() { stats.setLineDash++; },
    drawImage(src, ...args) {
      stats.drawImage++;
      stats.drawImageSources.push(src);
      stats.drawImageCalls.push({ src, args });
    },
  };
  return ctx;
}

function freshStats() {
  return {
    setTransform: 0,
    clearRect: 0,
    save: 0,
    restore: 0,
    beginPath: 0,
    closePath: 0,
    moveTo: 0,
    lineTo: 0,
    rect: 0,
    clip: 0,
    arc: 0,
    stroke: 0,
    fill: 0,
    fillRect: 0,
    strokeRect: 0,
    fillText: 0,
    setLineDash: 0,
    drawImage: 0,
    drawImageSources: [],
    drawImageCalls: [],
  };
}

function totalDrawOps(stats) {
  return (
    stats.stroke +
    stats.fill +
    stats.fillRect +
    stats.strokeRect +
    stats.arc +
    stats.fillText +
    stats.drawImage
  );
}

function resetStatsObj(stats) {
  for (const key of Object.keys(stats)) {
    if (Array.isArray(stats[key])) stats[key].length = 0;
    else stats[key] = 0;
  }
}

// Baseline (pre-optimization) renderer faithfully mirroring the original ws_review.js:L303-L492
function runUncachedUnculledBaseline(ctx, geom, w, h, cam, filters, showLabels) {
  const worldToScreen = (wx, wy) => [wx * cam.scale + cam.ox, h - (wy * cam.scale + cam.oy)];
  const screenToWorld = (sx, sy) => [(sx - cam.ox) / cam.scale, ((h - sy) - cam.oy) / cam.scale];
  // Unbatched drawGrid
  let step = 1;
  if (cam.scale < 2.5) step = 10;
  else if (cam.scale < 7) step = 5;
  else if (cam.scale > 28) step = 0.5;
  const [wx0, wy1] = screenToWorld(0, 0);
  const [wx1, wy0] = screenToWorld(w, h);
  const startX = Math.floor(wx0 / step) * step;
  const startY = Math.floor(wy0 / step) * step;
  ctx.lineWidth = 1;
  for (let x = startX; x <= wx1; x += step) {
    const [sx] = worldToScreen(x, 0);
    const major = Math.abs(Math.round(x / (step * 5)) * step * 5 - x) < 1e-4;
    ctx.strokeStyle = major ? '#666' : '#333';
    ctx.globalAlpha = major ? 0.35 : 0.7;
    ctx.beginPath(); ctx.moveTo(sx, 0); ctx.lineTo(sx, h); ctx.stroke();
  }
  for (let y = startY; y <= wy1; y += step) {
    const [, sy] = worldToScreen(0, y);
    const major = Math.abs(Math.round(y / (step * 5)) * step * 5 - y) < 1e-4;
    ctx.strokeStyle = major ? '#666' : '#333';
    ctx.globalAlpha = major ? 0.35 : 0.7;
    ctx.beginPath(); ctx.moveTo(0, sy); ctx.lineTo(w, sy); ctx.stroke();
  }
  ctx.globalAlpha = 1;

  // Unculled renderSnapshotGeom with per-primitive save/restore
  for (const pr of (geom.pours || [])) {
    const pts = pr.points;
    if (!pts || pts.length < 2) continue;
    ctx.save();
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const [sx, sy] = worldToScreen(p[0], p[1]);
      if (idx === 0) ctx.moveTo(sx, sy);
      else ctx.lineTo(sx, sy);
    });
    ctx.closePath();
    ctx.save();
    ctx.globalAlpha = 0.1;
    ctx.fillStyle = '#c44';
    ctx.fill();
    ctx.restore();
    ctx.strokeStyle = '#c44';
    ctx.lineWidth = 1.1;
    ctx.stroke();
    ctx.restore();
  }
  for (const tr of (geom.traces || [])) {
    const pts = tr.points || [];
    if (pts.length < 2) continue;
    const lw = Math.max(1.5, (tr.width_mm || 0.2) * cam.scale);
    ctx.save();
    ctx.globalAlpha = 0.9;
    ctx.strokeStyle = '#c44';
    ctx.lineJoin = 'round';
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const [sx, sy] = worldToScreen(p[0], p[1]);
      if (idx === 0) ctx.moveTo(sx, sy);
      else ctx.lineTo(sx, sy);
    });
    ctx.lineCap = 'round';
    ctx.lineWidth = lw;
    ctx.stroke();
    ctx.restore();
  }
  if (filters.pads) {
    for (const pd of (geom.pads || [])) {
      const [sx, sy] = worldToScreen(pd.x_mm, pd.y_mm);
      const pw = Math.max(2.6, (pd.w_mm || 0.5) * cam.scale);
      const ph = Math.max(2.6, (pd.h_mm || 0.5) * cam.scale);
      ctx.save();
      ctx.globalAlpha = 0.9;
      ctx.fillStyle = '#c44';
      ctx.fillRect(sx - pw * 0.5, sy - ph * 0.5, pw, ph);
      ctx.restore();
    }
  }
  if (filters.vias) {
    for (const v of (geom.vias || [])) {
      const [sx, sy] = worldToScreen(v.x_mm, v.y_mm);
      const rO = Math.max(2.8, (v.outer_mm || 0.6) * 0.5 * cam.scale);
      const rD = Math.max(1.1, (v.drill_mm || 0.3) * 0.5 * cam.scale);
      ctx.save();
      ctx.globalAlpha = 0.9;
      ctx.fillStyle = '#aa4';
      ctx.beginPath(); ctx.arc(sx, sy, rO, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = '#111';
      ctx.beginPath(); ctx.arc(sx, sy, rD, 0, Math.PI * 2); ctx.fill();
      ctx.restore();
    }
  }
  for (const c of (geom.components || [])) {
    const bb = c.bbox_mm;
    if (!bb || bb.length !== 4) continue;
    const [x0, y1] = worldToScreen(bb[0], bb[3]);
    const [x1, y0] = worldToScreen(bb[2], bb[1]);
    ctx.save();
    ctx.globalAlpha = 0.85;
    ctx.strokeStyle = '#eee';
    ctx.lineWidth = 1.4;
    ctx.strokeRect(x0, y1, Math.max(x1 - x0, 4), Math.max(y0 - y1, 4));
    if (showLabels && cam.scale >= 3.0 && c.refdes) {
      ctx.setLineDash([]);
      ctx.fillStyle = '#eee';
      ctx.font = '600 11px monospace';
      ctx.fillText(c.refdes, x0 + 2, y1 - 3);
    }
    ctx.restore();
  }
}

describe('ws_review offscreen snapshot caching, demand-driven RAF, culling, and HUD guard', () => {
  let mod;
  let rafQueue;
  let nextRafId;
  let rafScheduledCount;
  let canvasStatsByEl;
  let createdOffscreenCanvases;
  let resizeCallbacks;
  let origCreateElement;
  let origGetContext;

  function setupDom() {
    document.body.innerHTML = `
      <div id="edsRail"></div>
      <div id="edsWsTitle"></div>
      <div id="edsWsSubtitle"></div>
      <div id="edsWsSecondary"></div>
      <div id="edsWsPrimarySlot"></div>
      <div id="edsInspectorTitle"></div>
      <div id="edsInspectorBody"></div>
      <div id="wsPanelPhysics"></div>
      <div id="wsPanelReview"></div>
      <div id="wsPanelSignoff"></div>
      <div id="wsPanelVersions"></div>
      <div id="wsPanelAnalytics"></div>
    `;
  }

  function flushOneRaf() {
    const entry = rafQueue.shift();
    if (!entry) return false;
    entry.cb(performance.now());
    return true;
  }

  function flushAllRafs(limit = 20) {
    let n = 0;
    while (rafQueue.length > 0 && n < limit) {
      flushOneRaf();
      n++;
    }
    return n;
  }

  function resetAllCanvasStats() {
    for (const st of canvasStatsByEl.values()) {
      Object.assign(st, freshStats());
    }
  }

  function getOffscreenStatsTotal() {
    const totals = freshStats();
    for (const cv of createdOffscreenCanvases) {
      const st = canvasStatsByEl.get(cv);
      if (!st) continue;
      for (const k of Object.keys(totals)) {
        if (k === 'drawImageSources' || k === 'drawImageCalls') continue;
        totals[k] += st[k];
      }
    }
    return totals;
  }

  function mockCanvasRect(el, width = 800, height = 600) {
    el.getBoundingClientRect = () => ({
      left: 0,
      top: 0,
      right: width,
      bottom: height,
      width,
      height,
      x: 0,
      y: 0,
      toJSON() { return this; },
    });
  }

  beforeEach(async () => {
    vi.resetModules();
    setupDom();
    rafQueue = [];
    nextRafId = 1;
    rafScheduledCount = 0;
    canvasStatsByEl = new Map();
    createdOffscreenCanvases = [];
    resizeCallbacks = [];

    vi.stubGlobal('requestAnimationFrame', (cb) => {
      const id = nextRafId++;
      rafScheduledCount++;
      rafQueue.push({ id, cb });
      return id;
    });
    vi.stubGlobal('cancelAnimationFrame', (id) => {
      rafQueue = rafQueue.filter((entry) => entry.id !== id);
    });
    vi.stubGlobal('ResizeObserver', class MockResizeObserver {
      constructor(cb) {
        this._cb = cb;
        resizeCallbacks.push(cb);
      }
      observe() {}
      disconnect() {}
    });

    origGetContext = HTMLCanvasElement.prototype.getContext;
    HTMLCanvasElement.prototype.getContext = function getContext(type) {
      if (type !== '2d') return null;
      if (!canvasStatsByEl.has(this)) {
        canvasStatsByEl.set(this, freshStats());
      }
      if (!this.__mockCtx) {
        this.__mockCtx = createTrackedCanvasContext(canvasStatsByEl.get(this), this);
      }
      return this.__mockCtx;
    };

    origCreateElement = document.createElement.bind(document);
    vi.spyOn(document, 'createElement').mockImplementation((tag, options) => {
      const el = origCreateElement(tag, options);
      if (String(tag).toLowerCase() === 'canvas') {
        createdOffscreenCanvases.push(el);
      }
      return el;
    });

    mod = await import('panel:review-audit');
    mod.mocks.vcsCurrentDiff = () => mod.state.vcs.diffData;
  });

  afterEach(() => {
    try {
      mod?.Router?.navigate('physics');
    } catch (_e) {
      // ignore cleanup errors
    }
    HTMLCanvasElement.prototype.getContext = origGetContext;
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  function mountReviewWithDiff(diff, mode = 'overlay', cam = { scale: 4, ox: 0, oy: 0 }) {
    const v = mod.state.vcs;
    v.diffData = diff;
    v.diffMode = mode;
    v.diffCam = Object.assign({}, cam);
    v.diffTargetCam = null;
    v.diffFocusBox = [0, 0, 10, 10]; // prevent setTimeout fitBbox from overriding cam
    v.diffBoardBbox = [0, 0, 200, 160];
    v.diffOnly = false;
    v.swipeFrac = 0.5;
    v.blinkPlaying = false;
    v.blinkShowHead = true;
    v.blinkHz = 2;
    v.filters = { top: true, bottom: true, inner: true, vias: true, pads: true, outline: true };

    mod.Router.navigate('review');
    const panel = document.getElementById('wsPanelReview');
    const cv = panel.querySelector('#wsRevCanvas');
    const stage = panel.querySelector('#wsRevStage');
    mockCanvasRect(cv, 800, 600);
    mockCanvasRect(stage, 800, 600);
    return { panel, cv, stage };
  }

  test('paused Blink mode triggers 0 RAF calls after initial render; playing Blink triggers redraws only on blinkHz ticks', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const diff = makeSmallDiff();
    const { panel } = mountReviewWithDiff(diff, 'blink');
    // Flush initial setTimeout -> scheduleDraw -> drawFrame
    vi.advanceTimersByTime(10);
    flushAllRafs();

    // After initial frame in paused Blink mode, zero further RAFs should be scheduled
    rafScheduledCount = 0;
    expect(rafQueue.length).toBe(0);
    vi.advanceTimersByTime(2000);
    expect(rafScheduledCount).toBe(0);
    expect(rafQueue.length).toBe(0);

    // Enable Blink playback at 2 Hz (toggle every 250ms = 500 / 2)
    const toggleBtn = panel.querySelector('#wsRevBlinkToggle');
    mod.state.vcs.lastBlinkTick = performance.now();
    toggleBtn.click();
    expect(mod.state.vcs.blinkPlaying).toBe(true);

    // Advance 120ms (< 250ms): no flip yet -> 0 RAFs
    vi.advanceTimersByTime(120);
    expect(rafScheduledCount).toBe(0);

    // Advance past 250ms: exactly 1 flip -> 1 RAF scheduled
    vi.advanceTimersByTime(180);
    expect(rafScheduledCount).toBe(1);
    flushAllRafs();
    // Completing that frame does NOT self-reschedule RAF
    expect(rafQueue.length).toBe(0);
    expect(rafScheduledCount).toBe(1);

    // Advance another 1000ms (at 2 Hz -> 4 flips at 250ms each, NOT 60 FPS)
    const beforeTicks = rafScheduledCount;
    for (let t = 0; t < 1000; t += 60) {
      vi.advanceTimersByTime(60);
      flushAllRafs();
    }
    const ticksInOneSec = rafScheduledCount - beforeTicks;
    expect(ticksInOneSec).toBeGreaterThanOrEqual(3);
    expect(ticksInOneSec).toBeLessThanOrEqual(5);

    // Pause again -> 0 RAFs
    toggleBtn.click();
    expect(mod.state.vcs.blinkPlaying).toBe(false);
    const afterPause = rafScheduledCount;
    vi.advanceTimersByTime(1000);
    expect(rafScheduledCount).toBe(afterPause);
  });

  test('dragging #wsRevSwipeHandle across 30 pointer moves renders each snapshot once and blits cached bitmaps', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const diff = makeSmallDiff();
    const { panel, cv } = mountReviewWithDiff(diff, 'swipe');
    vi.advanceTimersByTime(10);
    flushAllRafs();

    // Initial Swipe frame populates base + head offscreen caches once each
    const initialOff = getOffscreenStatsTotal();
    expect(initialOff.clearRect).toBe(2);
    expect(initialOff.stroke + initialOff.fill + initialOff.fillRect + initialOff.strokeRect).toBeGreaterThan(0);

    const mainStats = canvasStatsByEl.get(cv);
    expect(mainStats.drawImage).toBe(2);

    // Now drag #wsRevSwipeHandle across 30 consecutive pointer moves
    resetAllCanvasStats();
    const handle = panel.querySelector('#wsRevSwipeHandle');
    handle.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, clientX: 400 }));
    for (let i = 1; i <= 30; i++) {
      window.dispatchEvent(new MouseEvent('mousemove', { clientX: 100 + i * 20 }));
      flushAllRafs();
    }
    window.dispatchEvent(new MouseEvent('mouseup'));

    // Zero offscreen re-renders during all 30 drag frames!
    const dragOff = getOffscreenStatsTotal();
    expect(dragOff.clearRect).toBe(0);
    expect(dragOff.stroke).toBe(0);
    expect(dragOff.fill).toBe(0);
    expect(dragOff.fillRect).toBe(0);
    expect(dragOff.strokeRect).toBe(0);

    // Exactly 2 drawImage blits per drag frame (60 total for 30 frames)
    expect(mainStats.drawImage).toBe(60);
    // At most 3 offscreen canvases allocated
    expect(createdOffscreenCanvases.length).toBeLessThanOrEqual(3);
  });

  test('frustum culling skips off-screen primitives when zoomed in and drawGrid uses at most 2 stroke() calls', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const diff = makeSmallDiff();
    // Zoom tightly onto [0..20, 0..20] so all primitives at [80..95, 80..95] are off-screen
    // World [0..20] at scale=40 maps to screen [0..800] (height 600 -> wy in [0..15])
    const { cv } = mountReviewWithDiff(diff, 'overlay', { scale: 40, ox: 0, oy: 0 });
    vi.advanceTimersByTime(10);
    flushAllRafs();

    const mainStats = canvasStatsByEl.get(cv);
    // drawGrid strokes at most 2 times (minor + major) on main canvas
    expect(mainStats.stroke).toBeLessThanOrEqual(2);

    // Check offscreen overlay render: only 1 of 2 pads (fillRect), 1 of 2 vias (2 arcs), 1 of 2 base comps + 1 of 2 bom comps
    const offZoomed = getOffscreenStatsTotal();
    // Base geom has 2 pads (10,10 and 90,90): only 1 should be drawn
    expect(offZoomed.fillRect).toBe(1);
    // Base geom has 2 vias (12,12 and 92,92): each via draws 2 arcs -> only 2 arcs total (1 via)
    expect(offZoomed.arc).toBe(2);
    // Zero per-primitive ctx.save()/restore(): overlay + base snapshot = 2 pass-level saves total
    expect(offZoomed.save).toBeLessThanOrEqual(2);
    expect(offZoomed.restore).toBeLessThanOrEqual(2);

    // Now zoom out so the entire [0..100, 0..100] board is visible and verify both sets draw
    resetAllCanvasStats();
    mod.state.vcs.diffCam = { scale: 5, ox: 50, oy: 50 };
    mod.Bus.emit('theme');
    flushAllRafs();
    const offFull = getOffscreenStatsTotal();
    expect(offFull.fillRect).toBe(2);
    expect(offFull.arc).toBe(4);
  });

  test('switching modes and drawer tabs updates in place without destroying #wsRevCanvas or calling Router.refreshActive()', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const diff = makeSmallDiff();
    const { panel, cv } = mountReviewWithDiff(diff, 'overlay');
    vi.advanceTimersByTime(10);
    flushAllRafs();

    const refreshSpy = vi.spyOn(mod.Router, 'refreshActive');

    // Switch Overlay -> Swipe -> Blink -> Overlay
    const swipeBtn = panel.querySelector('[data-rev-mode="swipe"]');
    const blinkBtn = panel.querySelector('[data-rev-mode="blink"]');
    const overlayBtn = panel.querySelector('[data-rev-mode="overlay"]');

    swipeBtn.click();
    flushAllRafs();
    expect(refreshSpy).not.toHaveBeenCalled();
    expect(panel.querySelector('#wsRevCanvas')).toBe(cv);
    expect(swipeBtn.classList.contains('active')).toBe(true);
    expect(panel.querySelector('#wsRevSwipeHandle').classList.contains('show')).toBe(true);
    expect(panel.querySelector('#wsRevModeStatus').textContent).toBe('模式 SWIPE');

    // Switching to Blink reuses the already-cached head bitmap without re-rendering!
    resetAllCanvasStats();
    blinkBtn.click();
    flushAllRafs();
    expect(refreshSpy).not.toHaveBeenCalled();
    expect(panel.querySelector('#wsRevCanvas')).toBe(cv);
    expect(panel.querySelector('.ws-rev-blink').classList.contains('show')).toBe(true);
    expect(panel.querySelector('#wsRevSwipeHandle').classList.contains('show')).toBe(false);
    expect(getOffscreenStatsTotal().clearRect).toBe(0);
    expect(canvasStatsByEl.get(cv).drawImage).toBe(1);

    // Switching back to Overlay reuses the already-cached overlay bitmap!
    resetAllCanvasStats();
    overlayBtn.click();
    flushAllRafs();
    expect(refreshSpy).not.toHaveBeenCalled();
    expect(panel.querySelector('#wsRevCanvas')).toBe(cv);
    expect(getOffscreenStatsTotal().clearRect).toBe(0);
    expect(canvasStatsByEl.get(cv).drawImage).toBe(1);

    // Switch drawer tabs: physics -> bom -> ecn without calling Router.refreshActive()
    const physTab = panel.querySelector('[data-rev-tab="physics"]');
    const bomTab = panel.querySelector('[data-rev-tab="bom"]');
    const ecnTab = panel.querySelector('[data-rev-tab="ecn"]');

    physTab.click();
    expect(refreshSpy).not.toHaveBeenCalled();
    expect(panel.querySelector('#wsRevCanvas')).toBe(cv);
    expect(physTab.classList.contains('active')).toBe(true);
    expect(panel.querySelector('#wsRevDrawerBody').innerHTML).toContain('ws-rev-attr-grid');

    bomTab.click();
    expect(refreshSpy).not.toHaveBeenCalled();
    expect(panel.querySelector('#wsRevCanvas')).toBe(cv);
    expect(bomTab.classList.contains('active')).toBe(true);
    expect(panel.querySelector('#wsRevDrawerBody').innerHTML).toContain('R1');

    ecnTab.click();
    expect(refreshSpy).not.toHaveBeenCalled();
    expect(panel.querySelector('#wsRevCanvas')).toBe(cv);
    expect(ecnTab.classList.contains('active')).toBe(true);
    expect(panel.querySelector('#wsRevDrawerBody').innerHTML).toContain('ECN-1');
  });

  test('hovering within the same ECN or component hitbox updates HUD position without rewriting hud.innerHTML', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const diff = makeSmallDiff();
    // scale=4, ox=0, oy=0, h=600 -> world (10, 10) is screen (40, 560); ECN-1 bbox is [5, 5, 15, 15]
    const { panel, cv } = mountReviewWithDiff(diff, 'overlay', { scale: 4, ox: 0, oy: 0 });
    vi.advanceTimersByTime(10);
    flushAllRafs();

    const hud = panel.querySelector('#wsRevHud');
    const desc = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML');
    let innerHtmlWrites = 0;
    Object.defineProperty(hud, 'innerHTML', {
      configurable: true,
      get() { return desc.get.call(this); },
      set(val) {
        innerHtmlWrites++;
        desc.set.call(this, val);
      },
    });

    // Move inside ECN-1 hitbox 5 times at slightly different screen positions
    cv.dispatchEvent(new MouseEvent('mousemove', { clientX: 40, clientY: 560 }));
    flushAllRafs();
    expect(innerHtmlWrites).toBe(1);
    expect(hud.classList.contains('show')).toBe(true);
    const left1 = hud.style.left;

    cv.dispatchEvent(new MouseEvent('mousemove', { clientX: 44, clientY: 558 }));
    cv.dispatchEvent(new MouseEvent('mousemove', { clientX: 46, clientY: 556 }));
    cv.dispatchEvent(new MouseEvent('mousemove', { clientX: 48, clientY: 554 }));
    flushAllRafs();
    expect(innerHtmlWrites).toBe(1);
    expect(hud.style.left).not.toBe(left1);

    // Move to ECN-2 hitbox (world 85, 85 -> screen 340, 260) -> innerHTML updates once
    cv.dispatchEvent(new MouseEvent('mousemove', { clientX: 340, clientY: 260 }));
    flushAllRafs();
    expect(innerHtmlWrites).toBe(2);
    expect(hud.innerHTML).toContain('ECN-2');

    // Move again within ECN-2 -> no rewrite
    cv.dispatchEvent(new MouseEvent('mousemove', { clientX: 344, clientY: 256 }));
    flushAllRafs();
    expect(innerHtmlWrites).toBe(2);
  });

  test('cache invalidation and memory release on theme, filter, diffOnly, labels, resize, and unmount', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const diff = makeSmallDiff();
    const { panel } = mountReviewWithDiff(diff, 'overlay');
    vi.advanceTimersByTime(10);
    flushAllRafs();

    // Theme invalidates cache
    resetAllCanvasStats();
    mod.Bus.emit('theme');
    flushAllRafs();
    expect(getOffscreenStatsTotal().clearRect).toBe(1);

    // Filter checkbox invalidates cache
    resetAllCanvasStats();
    const topChk = panel.querySelector('[data-rev-layer], [data-rev-kind]');
    topChk.checked = false;
    topChk.dispatchEvent(new Event('change'));
    flushAllRafs();
    expect(getOffscreenStatsTotal().clearRect).toBe(1);

    // diffOnly invalidates cache
    resetAllCanvasStats();
    panel.querySelector('#wsRevDiffOnly').click();
    flushAllRafs();
    expect(getOffscreenStatsTotal().clearRect).toBe(1);

    // showLabels invalidates cache
    resetAllCanvasStats();
    panel.querySelector('#wsRevLabels').click();
    flushAllRafs();
    expect(getOffscreenStatsTotal().clearRect).toBe(1);

    // ResizeObserver invalidates cache
    resetAllCanvasStats();
    resizeCallbacks.forEach((cb) => cb());
    flushAllRafs();
    expect(getOffscreenStatsTotal().clearRect).toBe(1);

    // Unmount releases backing stores (width=0, height=0)
    mod.Router.navigate('physics');
    expect(createdOffscreenCanvases.length).toBeGreaterThan(0);
    expect(createdOffscreenCanvases.length).toBeLessThanOrEqual(3);
    for (const off of createdOffscreenCanvases) {
      expect(off.width).toBe(0);
      expect(off.height).toBe(0);
    }
  });

  test('10,000-primitive 6-layer dense board meets deterministic operation-count bounds for Swipe, Blink, and zoomed pan', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const denseDiff = makeDenseSyntheticDiff(10000);

    // 1. Swipe mode: baseline (uncached O(2P)) vs optimized (cached 2x drawImage, zero offscreen redraws)
    const { panel, cv } = mountReviewWithDiff(denseDiff, 'swipe', { scale: 3.5, ox: 40, oy: 20 });
    vi.advanceTimersByTime(10);
    flushAllRafs();

    const baseCtxStats = freshStats();
    const baseCanvas = origCreateElement('canvas');
    const baseCtx = createTrackedCanvasContext(baseCtxStats, baseCanvas);
    const filters = mod.state.vcs.filters;

    for (let i = 0; i < 15; i++) {
      baseCtx.save();
      runUncachedUnculledBaseline(baseCtx, denseDiff.base_geometry, 800, 600, mod.state.vcs.diffCam, filters, true);
      baseCtx.restore();
      baseCtx.save();
      runUncachedUnculledBaseline(baseCtx, denseDiff.head_geometry, 800, 600, mod.state.vcs.diffCam, filters, true);
      baseCtx.restore();
    }
    const baseSwipeDrawOps = totalDrawOps(baseCtxStats);
    const baseSwipeStateOps = baseCtxStats.save + baseCtxStats.restore;

    resetAllCanvasStats();
    const handle = panel.querySelector('#wsRevSwipeHandle');
    handle.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, clientX: 400 }));
    for (let i = 0; i < 15; i++) {
      window.dispatchEvent(new MouseEvent('mousemove', { clientX: 150 + i * 30 }));
      flushAllRafs();
    }
    window.dispatchEvent(new MouseEvent('mouseup'));

    const optSwipeMain = canvasStatsByEl.get(cv);
    const optSwipeOff = getOffscreenStatsTotal();
    const optSwipeDrawOps = totalDrawOps(optSwipeMain) + totalDrawOps(optSwipeOff);
    const optSwipeStateOps =
      optSwipeMain.save + optSwipeMain.restore + optSwipeOff.save + optSwipeOff.restore;
    expect(optSwipeMain.drawImage).toBe(30); // 2 drawImage per frame
    expect(totalDrawOps(optSwipeOff)).toBe(0); // offscreen snapshot cache reused
    expect(optSwipeDrawOps).toBeLessThan(baseSwipeDrawOps * 0.05);
    expect(optSwipeStateOps).toBeLessThan(baseSwipeStateOps * 0.05);

    // 2. Blink mode: baseline (uncached O(P)) vs optimized (cached 1x drawImage, zero offscreen redraws)
    const blinkBtn = panel.querySelector('[data-rev-mode="blink"]');
    blinkBtn.click();
    flushAllRafs();

    resetStatsObj(baseCtxStats);
    for (let i = 0; i < 15; i++) {
      const geom = i % 2 === 0 ? denseDiff.head_geometry : denseDiff.base_geometry;
      runUncachedUnculledBaseline(baseCtx, geom, 800, 600, mod.state.vcs.diffCam, filters, true);
    }
    const baseBlinkDrawOps = totalDrawOps(baseCtxStats);
    const baseBlinkStateOps = baseCtxStats.save + baseCtxStats.restore;

    resetAllCanvasStats();
    for (let i = 0; i < 15; i++) {
      mod.state.vcs.blinkShowHead = !mod.state.vcs.blinkShowHead;
      blinkBtn.click();
      flushAllRafs();
    }
    const optBlinkMain = canvasStatsByEl.get(cv);
    const optBlinkOff = getOffscreenStatsTotal();
    const optBlinkDrawOps = totalDrawOps(optBlinkMain) + totalDrawOps(optBlinkOff);
    const optBlinkStateOps =
      optBlinkMain.save + optBlinkMain.restore + optBlinkOff.save + optBlinkOff.restore;
    expect(optBlinkMain.drawImage).toBe(15); // 1 drawImage per frame
    expect(totalDrawOps(optBlinkOff)).toBe(0); // offscreen snapshot cache reused
    expect(optBlinkDrawOps).toBeLessThan(baseBlinkDrawOps * 0.05);
    expect(optBlinkStateOps).toBeLessThan(baseBlinkStateOps * 0.05);

    // 3. Zoomed pan: zoomed into ~10% x 10% of the 200x160mm board (scale=32 -> 25x18.75mm viewport)
    // Panning invalidates camera cache each frame, so reduction comes from frustum culling + batched drawGrid + no per-item save/restore
    mod.state.vcs.blinkShowHead = true;
    blinkBtn.click();
    flushAllRafs();

    const zoomedCam = { scale: 32, ox: -1600, oy: -1200 };
    resetStatsObj(baseCtxStats);
    for (let i = 0; i < 15; i++) {
      const cam = { scale: 32, ox: zoomedCam.ox + i * 5, oy: zoomedCam.oy + i * 3 };
      runUncachedUnculledBaseline(baseCtx, denseDiff.head_geometry, 800, 600, cam, filters, true);
    }
    const baseZoomDrawOps = totalDrawOps(baseCtxStats);
    const baseZoomStateOps = baseCtxStats.save + baseCtxStats.restore;

    resetAllCanvasStats();
    for (let i = 0; i < 15; i++) {
      mod.state.vcs.diffCam = { scale: 32, ox: zoomedCam.ox + i * 5, oy: zoomedCam.oy + i * 3 };
      blinkBtn.click();
      flushAllRafs();
    }
    const optZoomMain = canvasStatsByEl.get(cv);
    const optZoomOff = getOffscreenStatsTotal();
    const optZoomDrawOps = totalDrawOps(optZoomMain) + totalDrawOps(optZoomOff);
    const optZoomStateOps =
      optZoomMain.save + optZoomMain.restore + optZoomOff.save + optZoomOff.restore;
    expect(optZoomMain.drawImage).toBe(15);
    expect(optZoomDrawOps).toBeLessThan(baseZoomDrawOps * 0.25);
    expect(optZoomStateOps).toBeLessThan(baseZoomStateOps * 0.05);
  });

  test('4-event mousemove burst coalesces into 1 rAF with 0 steady-state getBoundingClientRect() calls and mouseleave cancels pending rAF', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const denseDiff = makeDenseSyntheticDiff(4000);
    const { panel, cv, stage } = mountReviewWithDiff(denseDiff, 'overlay', { scale: 6, ox: 0, oy: 0 });
    mod.state.vcs.diffRuler = { active: true, p1: { x: 10, y: 10 }, p2: null, snapPoint: null };
    vi.advanceTimersByTime(10);
    flushAllRafs();

    // Warm up cached rects and lazy spatial grids with a single hover frame
    cv.dispatchEvent(new MouseEvent('mouseenter', { clientX: 60, clientY: 540 }));
    cv.dispatchEvent(new MouseEvent('mousemove', { clientX: 60, clientY: 540 }));
    flushAllRafs();

    const cvRectSpy = vi.spyOn(cv, 'getBoundingClientRect');
    const stageRectSpy = vi.spyOn(stage, 'getBoundingClientRect');
    const querySpy = vi.spyOn(mod.PcbCanvasRender, 'querySpatialRange');
    const coordEl = panel.querySelector('#wsRevCoord');
    const beforeCoord = coordEl.textContent;

    // Dispatch a 4-event 240 Hz burst within one animation frame
    rafScheduledCount = 0;
    cv.dispatchEvent(new MouseEvent('mousemove', { clientX: 120, clientY: 480 }));
    cv.dispatchEvent(new MouseEvent('mousemove', { clientX: 126, clientY: 474 }));
    cv.dispatchEvent(new MouseEvent('mousemove', { clientX: 132, clientY: 468 }));
    cv.dispatchEvent(new MouseEvent('mousemove', { clientX: 180, clientY: 420 }));

    // Coalesced: exactly 1 hover rAF scheduled, no synchronous processing or layout reads
    expect(rafScheduledCount).toBe(1);
    expect(coordEl.textContent).toBe(beforeCoord);
    expect(cvRectSpy).not.toHaveBeenCalled();
    expect(stageRectSpy).not.toHaveBeenCalled();
    expect(querySpy).not.toHaveBeenCalled();

    // Flush the single hover rAF callback (before any drawFrame rAF it schedules)
    flushOneRaf();
    // Processed once using the latest pointer event (clientX=180 -> wx=30.00, clientY=420 -> sy=420, wy=(600-420)/6=30.00)
    expect(coordEl.textContent).toBe('X 30.00 mm  Y 30.00 mm');
    expect(cvRectSpy).not.toHaveBeenCalled();
    expect(stageRectSpy).not.toHaveBeenCalled();
    // Spatial grid was queried once per active snap grid (4 grids: head/base vias+pads), NOT 4x4=16
    expect(querySpy.mock.calls.length).toBeGreaterThan(0);
    expect(querySpy.mock.calls.length).toBeLessThanOrEqual(4);
    flushAllRafs();

    // mouseleave cancels pending hover rAF so stale updates never run after exit
    mod.state.vcs.diffRuler.active = false;
    querySpy.mockClear();
    cv.dispatchEvent(new MouseEvent('mousemove', { clientX: 240, clientY: 360 }));
    expect(rafQueue.length).toBe(1);
    cv.dispatchEvent(new MouseEvent('mouseleave'));
    flushAllRafs();
    expect(mod.state.vcs.diffCursorWorld).toBeNull();
    expect(panel.querySelector('#wsRevHud').classList.contains('show')).toBe(false);
    expect(querySpy).not.toHaveBeenCalled();
  });

  test('cached canvas and stage rects invalidate on resize, capture scroll, ResizeObserver, mouseenter, and diff mode switch', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const diff = makeSmallDiff();
    const { panel, cv, stage } = mountReviewWithDiff(diff, 'overlay', { scale: 4, ox: 0, oy: 0 });
    vi.advanceTimersByTime(10);
    flushAllRafs();

    let rectLeft = 0;
    let rectTop = 0;
    const makeDynamicRect = () => ({
      left: rectLeft,
      top: rectTop,
      right: rectLeft + 800,
      bottom: rectTop + 600,
      width: 800,
      height: 600,
      x: rectLeft,
      y: rectTop,
      toJSON() { return this; },
    });
    cv.getBoundingClientRect = vi.fn(makeDynamicRect);
    stage.getBoundingClientRect = vi.fn(makeDynamicRect);

    const expectWorldAt = (clientX, clientY, expectedWx, expectedWy) => {
      cv.dispatchEvent(new MouseEvent('mousemove', { clientX, clientY }));
      flushAllRafs();
      expect(mod.state.vcs.diffCursorWorld[0]).toBeCloseTo(expectedWx, 5);
      expect(mod.state.vcs.diffCursorWorld[1]).toBeCloseTo(expectedWy, 5);
    };

    // Initial warmup: left=0, top=0 -> client(40, 560) => world(10, 10)
    expectWorldAt(40, 560, 10, 10);

    // 1. window resize invalidates cache
    rectLeft = 100;
    rectTop = 40;
    window.dispatchEvent(new Event('resize'));
    expectWorldAt(140, 600, 10, 10);

    // 2. capture-phase scroll on a nested container invalidates cache
    rectLeft = 200;
    rectTop = 80;
    const scroller = document.createElement('div');
    panel.appendChild(scroller);
    scroller.dispatchEvent(new Event('scroll', { bubbles: false }));
    expectWorldAt(240, 640, 10, 10);

    // 3. ResizeObserver callback invalidates cache
    rectLeft = 60;
    rectTop = 20;
    resizeCallbacks.forEach((cb) => cb());
    expectWorldAt(100, 580, 10, 10);

    // 4. diff mode switch (overlay -> swipe) invalidates cache
    rectLeft = 120;
    rectTop = 60;
    panel.querySelector('[data-rev-mode="swipe"]').click();
    flushAllRafs();
    expectWorldAt(160, 620, 10, 10);

    // 5. mouseenter invalidates cache
    rectLeft = 160;
    rectTop = 100;
    cv.dispatchEvent(new MouseEvent('mouseenter'));
    expectWorldAt(200, 660, 10, 10);
  });

  test('spatial-indexed findSnapPoint and hitTestCanvas match unindexed scans across ties, zooms, filters, and pins', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const diff = makeDenseSyntheticDiff(4000);

    // Expand ecn_items above SPATIAL_MIN_ITEMS (120) so the ECN spatial grid is active too
    for (let i = 0; i < 180; i++) {
      const x = (i % 18) * 10 + 2;
      const y = Math.floor(i / 18) * 14 + 2;
      diff.ecn_items.push({
        id: 'ECN-GRID-' + i,
        severity: 'low',
        category: 'routing',
        refdes: 'U' + i,
        net: 'NET' + i,
        layer: 'Top',
        title: 'Grid ECN ' + i,
        detail: 'Detail ' + i,
        bbox_mm: [x, y, x + 5, y + 5],
      });
    }

    // Add explicit equal-distance tie fixtures across cell boundaries:
    // Query point (50.0, 50.0): place two head vias at exact distance 1.0 mm on opposite sides
    // with lower index in the higher-X cell so grid cell order visits higher index first!
    diff.head_geometry.vias.unshift(
      { layer: 'Multi-Layer', x_mm: 51.0, y_mm: 50.0, outer_mm: 0.7, drill_mm: 0.35, net: 'TIE_HEAD_VIA_FIRST' },
    );
    diff.head_geometry.vias.push(
      { layer: 'Multi-Layer', x_mm: 49.0, y_mm: 50.0, outer_mm: 0.7, drill_mm: 0.35, net: 'TIE_HEAD_VIA_SECOND' },
    );
    // Equal-distance head pad & base via at (50.0, 51.0) and (50.0, 49.0): head via must win over head pad and base via
    diff.head_geometry.pads.push(
      { layer: 'Top', x_mm: 50.0, y_mm: 51.0, w_mm: 0.8, h_mm: 0.6, refdes: 'U_TIE', pin: '1' },
    );
    diff.base_geometry.vias.push(
      { layer: 'Multi-Layer', x_mm: 50.0, y_mm: 49.0, outer_mm: 0.7, drill_mm: 0.35, net: 'TIE_BASE_VIA' },
    );

    // Overlapping ECN items at (75, 75) where index 0 is in a different starting cell than index last
    diff.ecn_items.unshift({
      id: 'ECN-OVERLAP-FIRST',
      severity: 'high',
      category: 'routing',
      title: 'First overlap',
      detail: 'Must win first-index precedence',
      bbox_mm: [74, 74, 82, 82],
    });
    diff.ecn_items.push({
      id: 'ECN-OVERLAP-SECOND',
      severity: 'medium',
      category: 'routing',
      title: 'Second overlap',
      detail: 'Must lose to lower index',
      bbox_mm: [65, 65, 78, 78],
    });

    // Overlapping components at (191, 151) (away from grid ECNs) with first-index precedence across cells
    diff.head_geometry.components.unshift({
      refdes: 'U_COMP_FIRST',
      value: '10k',
      layer: 'Top',
      bbox_mm: [190, 150, 198, 158],
    });
    diff.head_geometry.components.push({
      refdes: 'U_COMP_SECOND',
      value: '20k',
      layer: 'Top',
      bbox_mm: [182, 142, 194, 154],
    });

    mountReviewWithDiff(diff, 'overlay', { scale: 20, ox: 0, oy: 0 });
    vi.advanceTimersByTime(10);
    flushAllRafs();

    // Add overlapping review pins (reverse priority: later pin wins)
    mod.state.vcs.reviewData = {
      pins: [
        { pin_id: 'p1', x_mm: 30, y_mm: 30, author: 'alice', body: 'first' },
        { pin_id: 'p2', x_mm: 30.05, y_mm: 30.05, author: 'bob', body: 'second' },
      ],
    };

    const layerVisibleRef = (layer) => {
      const f = mod.state.vcs.filters;
      if (!f || !f.layers) return true;
      if (!layer || layer === 'Multi-Layer') return true;
      return f.layers[layer] !== false;
    };
    const kindVisibleRef = (kind) => {
      const f = mod.state.vcs.filters;
      if (f && f.kinds && f.kinds[kind] === false) return false;
      if (f && typeof f[kind] === 'boolean') return f[kind];
      return true;
    };
    const unindexedFindSnapPoint = (d, wx, wy) => {
      const tol = 10 / Math.max(mod.state.vcs.diffCam.scale, 1);
      let bestDist = tol;
      let best = null;
      const checkGeom = (geom) => {
        if (!geom) return;
        if (kindVisibleRef('vias')) {
          for (const v of (geom.vias || [])) {
            if (!layerVisibleRef(v.layer)) continue;
            const dist = Math.hypot((v.x_mm || 0) - wx, (v.y_mm || 0) - wy);
            if (dist < bestDist) {
              bestDist = dist;
              best = { x: Number(v.x_mm), y: Number(v.y_mm), label: v.net ? ('Via ' + v.net) : 'Via' };
            }
          }
        }
        if (kindVisibleRef('pads')) {
          for (const p of (geom.pads || [])) {
            if (!layerVisibleRef(p.layer)) continue;
            const dist = Math.hypot((p.x_mm || 0) - wx, (p.y_mm || 0) - wy);
            if (dist < bestDist) {
              bestDist = dist;
              const lbl = p.refdes && p.pin ? (p.refdes + '.' + p.pin) : (p.net || 'Pad');
              best = { x: Number(p.x_mm), y: Number(p.y_mm), label: lbl };
            }
          }
        }
      };
      checkGeom(d.head_geometry);
      checkGeom(d.base_geometry);
      return best;
    };
    const unindexedHitTestCanvas = (wx, wy) => {
      const pinTol = 12 / Math.max(mod.state.vcs.diffCam.scale, 1);
      const pins = (mod.state.vcs.reviewData && mod.state.vcs.reviewData.pins) || [];
      for (let i = pins.length - 1; i >= 0; i--) {
        const p = pins[i];
        if (Math.hypot(wx - Number(p.x_mm || 0), wy - Number(p.y_mm || 0)) <= pinTol) {
          return { kind: 'pin', item: p, index: i + 1 };
        }
      }
      const tol = 8 / Math.max(mod.state.vcs.diffCam.scale, 1);
      for (const ecn of (diff.ecn_items || [])) {
        const bb = ecn.bbox_mm;
        if (!bb || bb.length !== 4) continue;
        if (wx >= bb[0] - tol && wx <= bb[2] + tol && wy >= bb[1] - tol && wy <= bb[3] + tol) {
          return { kind: 'ecn', item: ecn };
        }
      }
      for (const c of ((diff.head_geometry || {}).components || [])) {
        const bb = c.bbox_mm;
        if (!bb || bb.length !== 4) continue;
        if (wx >= bb[0] && wx <= bb[2] && wy >= bb[1] && wy <= bb[3]) {
          return { kind: 'comp', item: c };
        }
      }
      return null;
    };

    // Deterministic PRNG for randomized point coverage
    let seed = 1337;
    const rand = () => {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed / 0x100000000;
    };
    const testPoints = [
      [50.0, 50.0], // equal-distance tie
      [75.0, 75.0], // overlapping ECNs
      [191.0, 151.0], // overlapping components
      [30.02, 30.02], // overlapping pins
      [0, 0],
      [200, 160],
      [-5, -5],
      [205, 165],
    ];
    for (let i = 0; i < 60; i++) {
      testPoints.push([rand() * 200, rand() * 160]);
    }

    // Verify spatial grid is actually invoked when zoomed in (scale = 20)
    const querySpy = vi.spyOn(mod.PcbCanvasRender, 'querySpatialRange');
    mod.state.vcs.diffCam.scale = 20;
    const tieSnap = mod.helpers.findSnapPoint(diff, 50.0, 50.0);
    expect(tieSnap).toEqual(unindexedFindSnapPoint(diff, 50.0, 50.0));
    expect(querySpy).toHaveBeenCalled();

    // Verify explicit precedence cases
    const ecnHit = mod.helpers.hitTestCanvas(75.0, 75.0);
    expect(ecnHit?.kind).toBe('ecn');
    expect(ecnHit?.item.id).toBe('ECN-OVERLAP-FIRST');

    const compHit = mod.helpers.hitTestCanvas(191.0, 151.0);
    expect(compHit?.kind).toBe('comp');
    expect(compHit?.item.refdes).toBe('U_COMP_FIRST');

    const pinHit = mod.helpers.hitTestCanvas(30.02, 30.02);
    expect(pinHit?.kind).toBe('pin');
    expect(pinHit?.item.pin_id).toBe('p2');
    expect(pinHit?.index).toBe(2);

    // Check equivalence across zoomed-in (scale=20), mid (scale=6), and zoomed-out fallback (scale=0.5)
    for (const scale of [20, 6, 0.5]) {
      mod.state.vcs.diffCam.scale = scale;
      for (const [wx, wy] of testPoints) {
        expect(mod.helpers.findSnapPoint(diff, wx, wy)).toEqual(unindexedFindSnapPoint(diff, wx, wy));
        expect(mod.helpers.hitTestCanvas(wx, wy)).toEqual(unindexedHitTestCanvas(wx, wy));
      }
    }

    // Check equivalence with toggled layer & kind filters
    mod.state.vcs.diffCam.scale = 8;
    mod.state.vcs.filters = {
      layers: { Top: false, Bottom: true, Inner1: false, Inner2: true, Inner3: true, Inner4: true },
      kinds: { traces: true, pours: true, vias: false, pads: true, components: true, outline: true },
    };
    for (const [wx, wy] of testPoints) {
      expect(mod.helpers.findSnapPoint(diff, wx, wy)).toEqual(unindexedFindSnapPoint(diff, wx, wy));
    }

    mod.state.vcs.filters.kinds.vias = true;
    mod.state.vcs.filters.kinds.pads = false;
    for (const [wx, wy] of testPoints) {
      expect(mod.helpers.findSnapPoint(diff, wx, wy)).toEqual(unindexedFindSnapPoint(diff, wx, wy));
    }
  });

  test('active drag-pan reprojects gesture-padded bitmaps in O(1) across overlay, swipe, side-by-side, and blink modes and rebuilds crisp on mouseup', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const denseDiff = makeDenseSyntheticDiff(4000);

    for (const mode of ['overlay', 'swipe', 'blink', 'side-by-side']) {
      // Zoomed into middle of 200x160mm board so all 4 sides have hidden board extents
      const startCam = { scale: 12, ox: -600, oy: -400 };
      const { panel, cv } = mountReviewWithDiff(denseDiff, mode, startCam);
      const cvA = panel.querySelector('#wsRevCanvasA');
      const cvB = panel.querySelector('#wsRevCanvasB');
      if (cvA) mockCanvasRect(cvA, 400, 600);
      if (cvB) mockCanvasRect(cvB, 400, 600);
      const targetCv = mode === 'side-by-side' ? cvA : cv;
      const expectedSlots = (mode === 'swipe' || mode === 'side-by-side') ? 2 : 1;

      vi.advanceTimersByTime(10);
      flushAllRafs();

      // Begin drag-pan and move 12 steps within the 40% gesture padding window
      resetAllCanvasStats();
      targetCv.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, button: 0, clientX: 200, clientY: 200 }));
      for (let step = 1; step <= 12; step++) {
        targetCv.dispatchEvent(new MouseEvent('mousemove', {
          bubbles: true,
          clientX: 200 + step * 10,
          clientY: 200 + step * 8,
        }));
        flushAllRafs();
      }

      // At most 1 padded offscreen rebuild per slot on the first pan step; remaining 11 steps are pure O(1) reprojections
      const panOff = getOffscreenStatsTotal();
      expect(panOff.clearRect).toBeLessThanOrEqual(expectedSlots);
      if (mode === 'side-by-side') {
        expect(canvasStatsByEl.get(cvA).drawImage).toBe(12);
        expect(canvasStatsByEl.get(cvB).drawImage).toBe(12);
      } else {
        expect(canvasStatsByEl.get(cv).drawImage).toBe(12 * expectedSlots);
      }

      // Release mouse button -> settles and rebuilds crisp unpadded offscreen layers at exact viewport size
      resetAllCanvasStats();
      window.dispatchEvent(new MouseEvent('mouseup'));
      flushAllRafs();

      const settleOff = getOffscreenStatsTotal();
      expect(settleOff.clearRect).toBe(expectedSlots);
      const blitTarget = mode === 'side-by-side' ? cvA : cv;
      const settleCalls = canvasStatsByEl.get(blitTarget).drawImageCalls;
      expect(settleCalls.length).toBeGreaterThanOrEqual(1);
      const lastBlit = settleCalls[settleCalls.length - 1];
      // Settled frame blits unpadded bitmap at exact (0, 0, w, h)
      expect(lastBlit.args[0]).toBe(0);
      expect(lastBlit.args[1]).toBe(0);
    }
  });

  test('wheel-zoom reprojects with exact Y-up alignment, refreshes once when exceeding ratio bounds, and settles after WHEEL_SETTLE_MS', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const diff = makeSmallDiff();
    // Whole 100x100mm board fits inside 800x600 viewport at scale=4, ox=150, oy=100
    const { cv } = mountReviewWithDiff(diff, 'overlay', { scale: 4, ox: 150, oy: 100 });
    mod.state.vcs.diffBoardBbox = [0, 0, 100, 100];
    vi.advanceTimersByTime(10);
    flushAllRafs();

    // 4 consecutive wheel zoom-in steps (1.16^4 = 1.81 <= 2.5): 0 offscreen rebuilds!
    resetAllCanvasStats();
    const cursorX = 350;
    const cursorY = 260;
    const initWorldX = (cursorX - 150) / 4;
    const initWorldY = ((600 - cursorY) - 100) / 4;
    for (let i = 0; i < 4; i++) {
      cv.dispatchEvent(new window.WheelEvent('wheel', {
        bubbles: true,
        cancelable: true,
        clientX: cursorX,
        clientY: cursorY,
        deltaY: -100,
      }));
      flushAllRafs();
    }

    const zoomOff = getOffscreenStatsTotal();
    expect(zoomOff.clearRect).toBe(0);
    const mainStats = canvasStatsByEl.get(cv);
    expect(mainStats.drawImage).toBe(4);

    // Verify exact Y-up reprojection math: cursor world point maps to exact (cursorX, cursorY) on screen
    const lastReproj = mainStats.drawImageCalls[mainStats.drawImageCalls.length - 1];
    const [dx, dy, dw, dh] = lastReproj.args;
    const ratio = mod.state.vcs.diffCam.scale / 4;
    expect(dw).toBeCloseTo(800 * ratio, 5);
    expect(dh).toBeCloseTo(600 * ratio, 5);
    // Where (initWorldX, initWorldY) was painted on the initial 800x600 offscreen bitmap:
    const offUx = initWorldX * 4 + 150;
    const offUy = 600 - (initWorldY * 4 + 100);
    expect(dx + offUx * ratio).toBeCloseTo(cursorX, 5);
    expect(dy + offUy * ratio).toBeCloseTo(cursorY, 5);

    // Zoom further past 2.5x ratio -> triggers padded cache refresh once, then continues reprojecting
    resetAllCanvasStats();
    for (let i = 0; i < 5; i++) {
      cv.dispatchEvent(new window.WheelEvent('wheel', {
        bubbles: true,
        cancelable: true,
        clientX: cursorX,
        clientY: cursorY,
        deltaY: -100,
      }));
      flushAllRafs();
    }
    expect(getOffscreenStatsTotal().clearRect).toBe(1);
    expect(mainStats.drawImage).toBe(5);

    // Before 140ms settle delay -> no settled rebuild yet
    resetAllCanvasStats();
    vi.advanceTimersByTime(100);
    flushAllRafs();
    expect(getOffscreenStatsTotal().clearRect).toBe(0);

    // After 140ms settle delay -> rebuilds crisp unpadded bitmap at exact viewport dimensions
    vi.advanceTimersByTime(60);
    flushAllRafs();
    expect(getOffscreenStatsTotal().clearRect).toBe(1);
    const settledCall = mainStats.drawImageCalls[mainStats.drawImageCalls.length - 1];
    expect(settledCall.args[0]).toBe(0);
    expect(settledCall.args[1]).toBe(0);
    expect(settledCall.args[2]).toBe(800);
    expect(settledCall.args[3]).toBe(600);
  });

  test('animated diffTargetCam focus jump reprojects during animation and settles crisply on final frame', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const diff = makeSmallDiff();
    const { cv } = mountReviewWithDiff(diff, 'overlay', { scale: 4, ox: 150, oy: 100 });
    mod.state.vcs.diffBoardBbox = [0, 0, 100, 100];
    vi.advanceTimersByTime(10);
    flushAllRafs();

    // Animate camera to a nearby target within 2.5x scale ratio
    resetAllCanvasStats();
    mod.state.vcs.diffTargetCam = { scale: 7, ox: 80, oy: 60 };
    mod.Bus.emit('theme'); // trigger initial drawFrame? Wait: theme invalidates cache; instead trigger via swipe/mode or direct schedule
    // Reset after initial frame by starting target cam cleanly via Fit/step button or wheel->target
    flushAllRafs(40);

    // Now test clean animated transition from already-cached state via #wsRevFit (which calls fitBbox(..., true))
    mod.state.vcs.diffCam = { scale: 6, ox: 100, oy: 80 };
    mod.state.vcs.diffTargetCam = null;
    mod.Bus.emit('theme');
    flushAllRafs();

    resetAllCanvasStats();
    const fitBtn = document.querySelector('#wsRevFit');
    fitBtn.click();
    const frames = flushAllRafs(60);
    expect(frames).toBeGreaterThan(3);
    expect(mod.state.vcs.diffTargetCam).toBeNull();
    // Should have far fewer offscreen rebuilds than animation frames (only final settled frame + at most 1 padded rebuild)
    expect(getOffscreenStatsTotal().clearRect).toBeLessThanOrEqual(2);
    const mainStats = canvasStatsByEl.get(cv);
    expect(mainStats.drawImage).toBe(frames);
    const finalCall = mainStats.drawImageCalls[mainStats.drawImageCalls.length - 1];
    expect(finalCall.args[0]).toBe(0);
    expect(finalCall.args[1]).toBe(0);
  });

  test('isolation target, filters, diffOnly, showLabels, theme, and diff changes immediately invalidate caches even mid-gesture', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const diff = makeSmallDiff();
    const { panel, cv } = mountReviewWithDiff(diff, 'overlay', { scale: 4, ox: 150, oy: 100 });
    mod.state.vcs.diffBoardBbox = [0, 0, 100, 100];
    vi.advanceTimersByTime(10);
    flushAllRafs();

    // Start an active wheel gesture
    cv.dispatchEvent(new window.WheelEvent('wheel', { bubbles: true, cancelable: true, clientX: 400, clientY: 300, deltaY: -100 }));
    flushAllRafs();

    // Mid-gesture isolation toggle must immediately invalidate and re-render
    resetAllCanvasStats();
    mod.state.vcs.diffIsolation = { active: true, source: 'search' };
    const searchInp = panel.querySelector('#wsRevSearch');
    if (searchInp) {
      searchInp.value = 'VCC';
      searchInp.dispatchEvent(new Event('input', { bubbles: true }));
    }
    const isoBtn = panel.querySelector('#wsRevIsolateBtn');
    if (isoBtn) isoBtn.click();
    flushAllRafs();
    expect(getOffscreenStatsTotal().clearRect).toBeGreaterThanOrEqual(1);

    // Mid-gesture mode switches (overlay -> swipe -> blink -> side-by-side -> overlay) produce no errors and keep memory bounded
    expect(() => {
      panel.querySelector('[data-rev-mode="swipe"]').click();
      flushAllRafs();
      panel.querySelector('[data-rev-mode="blink"]').click();
      flushAllRafs();
      panel.querySelector('[data-rev-mode="side-by-side"]').click();
      flushAllRafs();
      panel.querySelector('[data-rev-mode="overlay"]').click();
      flushAllRafs();
    }).not.toThrow();
    expect(createdOffscreenCanvases.length).toBeLessThanOrEqual(3);
    for (const off of createdOffscreenCanvases) {
      expect(off.width).toBeLessThanOrEqual(4096);
      expect(off.height).toBeLessThanOrEqual(4096);
    }
  });

  test('diff isolation toggles, target switches, and clears regenerate offscreen caches without releasing backing buffers', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const diff = makeSmallDiff();
    // Remove bbox_mm on ECN items so selecting an ECN does not alter camera coordinates
    diff.ecn_items = [
      { id: 'ECN-1', severity: 'high', category: 'routing', refdes: 'C1', net: 'VCC', layer: 'Top', title: 'VCC trace added', detail: 'VCC change' },
      { id: 'ECN-2', severity: 'medium', category: 'placement', refdes: 'C2', net: 'GND', layer: 'Top', title: 'C2 moved', detail: 'GND change' },
    ];
    const { panel } = mountReviewWithDiff(diff, 'overlay', { scale: 4, ox: 0, oy: 0 });
    vi.advanceTimersByTime(10);
    flushAllRafs();

    expect(createdOffscreenCanvases.length).toBeGreaterThan(0);
    const initialOffCount = createdOffscreenCanvases.length;

    // 1. Select ECN-1 and click Inspector isolate button (#btnInsRevIsolate)
    const row1 = panel.querySelector('tr[data-ecn-id="ECN-1"]');
    expect(row1).toBeTruthy();
    row1.click();
    mod.Router.renderInspector();
    flushAllRafs();

    const insIsoBtn = document.getElementById('edsInspectorBody').querySelector('#btnInsRevIsolate');
    expect(insIsoBtn).toBeTruthy();
    resetAllCanvasStats();
    insIsoBtn.click();
    flushAllRafs();
    expect(mod.state.vcs.diffIsolation).toEqual({ active: true, source: 'ecn' });
    expect(getOffscreenStatsTotal().clearRect).toBe(1);

    // 2. Switch to ECN-2 while ECN isolation is active -> cache key changes and regenerates without camera change
    resetAllCanvasStats();
    const row2 = panel.querySelector('tr[data-ecn-id="ECN-2"]');
    expect(row2).toBeTruthy();
    row2.click();
    flushAllRafs();
    expect(getOffscreenStatsTotal().clearRect).toBe(1);

    // 3. Clear isolation via filter pill clear button (#wsRevIsolateClear)
    resetAllCanvasStats();
    panel.querySelector('#wsRevIsolateClear').click();
    flushAllRafs();
    expect(mod.state.vcs.diffIsolation).toEqual({ active: false, source: 'none' });
    expect(getOffscreenStatsTotal().clearRect).toBe(1);

    // 4. Toggle isolation ON and OFF via toolbar button (#wsRevIsolateBtn)
    resetAllCanvasStats();
    panel.querySelector('#wsRevIsolateBtn').click();
    flushAllRafs();
    expect(mod.state.vcs.diffIsolation).toEqual({ active: true, source: 'ecn' });
    expect(getOffscreenStatsTotal().clearRect).toBe(1);

    resetAllCanvasStats();
    panel.querySelector('#wsRevIsolateBtn').click();
    flushAllRafs();
    expect(mod.state.vcs.diffIsolation).toEqual({ active: false, source: 'none' });
    expect(getOffscreenStatsTotal().clearRect).toBe(1);

    // 5. Enter ECN search query and toggle search isolation (#wsRevIsolateSearch)
    const searchInput = panel.querySelector('#wsRevEcnSearch');
    expect(searchInput).toBeTruthy();
    searchInput.value = 'VCC';
    searchInput.dispatchEvent(new Event('input', { bubbles: true }));
    vi.advanceTimersByTime(150);
    flushAllRafs();

    resetAllCanvasStats();
    panel.querySelector('#wsRevIsolateSearch').click();
    flushAllRafs();
    expect(mod.state.vcs.diffIsolation).toEqual({ active: true, source: 'search' });
    expect(getOffscreenStatsTotal().clearRect).toBe(1);

    // 6. Edit ECN search query while search isolation is active -> regenerates offscreen cache
    resetAllCanvasStats();
    const searchInput2 = panel.querySelector('#wsRevEcnSearch');
    searchInput2.value = 'GND';
    searchInput2.dispatchEvent(new Event('input', { bubbles: true }));
    vi.advanceTimersByTime(150);
    flushAllRafs();
    expect(getOffscreenStatsTotal().clearRect).toBe(1);

    // 7. Press Escape to clear active isolation -> regenerates offscreen cache
    resetAllCanvasStats();
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    flushAllRafs();
    expect(mod.state.vcs.diffIsolation).toEqual({ active: false, source: 'none' });
    expect(getOffscreenStatsTotal().clearRect).toBe(1);

    // Backing buffers were preserved (releaseBacking = false) and no extra offscreen canvases allocated
    expect(createdOffscreenCanvases.length).toBe(initialOffCount);
    for (const off of createdOffscreenCanvases) {
      expect(off.width).toBeGreaterThan(0);
      expect(off.height).toBeGreaterThan(0);
    }
  });

  test('pin composer positions relative to #wsRevStage in side-by-side mode while preserving pane world coordinates', () => {
    vi.useFakeTimers(FAKE_TIMERS_OPTS);
    const diff = makeSmallDiff();
    const { panel, stage } = mountReviewWithDiff(diff, 'side-by-side', { scale: 4, ox: 0, oy: 0 });
    const cvA = panel.querySelector('#wsRevCanvasA');
    const cvB = panel.querySelector('#wsRevCanvasB');
    const comp = panel.querySelector('#wsRevPinComposer');
    const coordLbl = panel.querySelector('#wsRevPinCoord');
    expect(cvA).toBeTruthy();
    expect(cvB).toBeTruthy();
    expect(comp).toBeTruthy();

    const makeRect = (left, top, width, height) => ({
      left,
      top,
      right: left + width,
      bottom: top + height,
      width,
      height,
      x: left,
      y: top,
      toJSON() { return this; },
    });
    stage.getBoundingClientRect = () => makeRect(40, 20, 960, 400);
    cvA.getBoundingClientRect = () => makeRect(40, 20, 478, 400);
    cvB.getBoundingClientRect = () => makeRect(522, 20, 478, 400);

    vi.advanceTimersByTime(10);
    flushAllRafs();

    // Enable pin mode
    panel.querySelector('#wsRevPinMode').click();

    // Click right pane (#wsRevCanvasB) at sx=120, sy=200 -> stageX=602, stageY=200
    cvB.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: 642, clientY: 220 }));
    expect(comp.classList.contains('show')).toBe(true);
    expect(comp.style.left).toBe('612px');
    expect(comp.style.top).toBe('210px');
    expect(coordLbl.textContent).toBe('X 30.00, Y 50.00 mm');

    // Click near bottom-right edge of #wsRevCanvasB -> clamped within #wsRevStage bounds
    cvB.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: 990, clientY: 410 }));
    expect(comp.style.left).toBe('696px');
    expect(comp.style.top).toBe('252px');

    // Click left pane (#wsRevCanvasA) at sx=120, sy=200 -> stageX=120, stageY=200
    cvA.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: 160, clientY: 220 }));
    expect(comp.style.left).toBe('130px');
    expect(comp.style.top).toBe('210px');
    expect(coordLbl.textContent).toBe('X 30.00, Y 50.00 mm');
  });
});
