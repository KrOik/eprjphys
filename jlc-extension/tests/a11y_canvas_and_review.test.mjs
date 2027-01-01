import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { PcbCanvasEngine } from 'panel:canvas-engine';
import {
  AppStore,
  Router,
  mocks as reviewMocks,
  state as reviewState,
} from 'panel:review-bom-branches';

const __dirname = dirname(fileURLToPath(import.meta.url));
const readSrc = (rel) => readFileSync(resolve(__dirname, '..', rel), 'utf8');

function loadEds() {
  const source = readSrc('iframe/src/js/components.js');
  const factory = new Function(source + '\nreturn EDS;');
  return factory();
}

function createMockCtx() {
  const noop = () => {};
  return {
    save: noop,
    restore: noop,
    setTransform: noop,
    fillRect: noop,
    strokeRect: noop,
    clearRect: noop,
    drawImage: noop,
    beginPath: noop,
    moveTo: noop,
    lineTo: noop,
    closePath: noop,
    stroke: noop,
    fill: noop,
    arc: noop,
    clip: noop,
    rect: noop,
    setLineDash: noop,
    fillText: noop,
    measureText: () => ({ width: 60 }),
    createLinearGradient: () => ({ addColorStop: noop }),
    translate: noop,
    rotate: noop,
    scale: noop,
    globalAlpha: 1,
    strokeStyle: '',
    fillStyle: '',
    lineWidth: 1,
    lineCap: 'butt',
    lineJoin: 'miter',
    font: '',
    textAlign: 'left',
    textBaseline: 'alphabetic',
  };
}

function makeBoardScene() {
  return {
    bbox: [0, 0, 50, 40],
    layers: [{ name: 'TopLayer', layer_id: 1 }],
    outline: {
      exterior: [[0, 0], [50, 0], [50, 40], [0, 40]],
      cutouts: [],
    },
    vias: [],
    pads: [],
    traces: [],
    pours: [],
    components: [],
  };
}

function makeReviewDiff() {
  const geom = {
    outline: [[[0, 0], [40, 0], [40, 30], [0, 30]]],
    traces: [],
    pours: [],
    pads: [],
    vias: [],
    components: [
      { refdes: 'C15', value: '220nF', layer: 'F.Cu', bbox_mm: [10, 10, 12, 12] },
    ],
  };
  return {
    schema_version: '2.0',
    base_meta: { canonical_sha256: 'aaa', bbox_mm: [0, 0, 40, 30] },
    head_meta: { canonical_sha256: 'bbb', bbox_mm: [0, 0, 40, 30] },
    base_geometry: geom,
    head_geometry: geom,
    summary: { total_changes: 1, risk_counts: { critical: 0, high: 1, medium: 0, low: 0 } },
    bom_diff: { added: [], removed: [], modified: [] },
    placement_diff: [],
    netlist_diff: { added_nets: [], removed_nets: [], pin_reassignments: [] },
    layer_diff: {},
    ecn_items: [
      { id: 'ECN-001', severity: 'high', category: 'bom', refdes: 'C15', title: 'C15 value changed', bbox_mm: [10, 10, 12, 12] },
    ],
    physics_attribution: [],
  };
}

function dispatchKey(target, key, opts = {}) {
  const ev = new window.KeyboardEvent('keydown', {
    key,
    bubbles: true,
    cancelable: true,
    ...opts,
  });
  target.dispatchEvent(ev);
  return ev;
}

describe('EDS canvas semantics, swipe slider, and toggle helpers', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
  });

  test('EDS.attachCanvasSemantics enforces role, label, and optional tabindex without clobbering existing labels', () => {
    const EDS = loadEds();
    const cv = document.createElement('canvas');
    EDS.attachCanvasSemantics(cv, { label: 'PCB 热图', focusable: true });
    expect(cv.getAttribute('role')).toBe('img');
    expect(cv.getAttribute('aria-label')).toBe('PCB 热图');
    expect(cv.getAttribute('tabindex')).toBe('0');

    // Preserves existing aria-label unless forceLabel is true
    EDS.attachCanvasSemantics(cv, { label: '覆盖标签' });
    expect(cv.getAttribute('aria-label')).toBe('PCB 热图');

    // Non-interactive canvas omits tabindex when focusable: false
    const staticCv = document.createElement('canvas');
    EDS.attachCanvasSemantics(staticCv, { label: '近场切片图', focusable: false });
    expect(staticCv.getAttribute('role')).toBe('img');
    expect(staticCv.getAttribute('aria-label')).toBe('近场切片图');
    expect(staticCv.hasAttribute('tabindex')).toBe(false);
  });

  test('EDS.syncToggleButton updates both .active and aria-pressed atomically', () => {
    const EDS = loadEds();
    const btn = document.createElement('button');
    expect(EDS.syncToggleButton(btn, true)).toBe(true);
    expect(btn.classList.contains('active')).toBe(true);
    expect(btn.getAttribute('aria-pressed')).toBe('true');

    expect(EDS.syncToggleButton(btn, false)).toBe(false);
    expect(btn.classList.contains('active')).toBe(false);
    expect(btn.getAttribute('aria-pressed')).toBe('false');
  });

  test('EDS.attachSwipeSlider sets ARIA slider attributes and handles keyboard and single-pointer buttons', () => {
    const EDS = loadEds();
    const stage = document.createElement('div');
    const handle = document.createElement('div');
    const leftBtn = document.createElement('button');
    const centerBtn = document.createElement('button');
    const rightBtn = document.createElement('button');
    stage.append(handle, leftBtn, centerBtn, rightBtn);
    document.body.appendChild(stage);

    const changes = [];
    const ctrl = EDS.attachSwipeSlider(handle, {
      trackEl: stage,
      min: 5,
      max: 95,
      defaultValue: 50,
      value: 50,
      label: '对比分割线位置',
      stepLeftBtn: leftBtn,
      centerBtn,
      stepRightBtn: rightBtn,
      onChange: (pct, frac) => changes.push({ pct, frac }),
    });

    expect(handle.getAttribute('role')).toBe('slider');
    expect(handle.getAttribute('tabindex')).toBe('0');
    expect(handle.getAttribute('aria-orientation')).toBe('horizontal');
    expect(handle.getAttribute('aria-valuemin')).toBe('5');
    expect(handle.getAttribute('aria-valuemax')).toBe('95');
    expect(handle.getAttribute('aria-valuenow')).toBe('50');
    expect(handle.getAttribute('aria-valuetext')).toContain('50%');
    expect(handle.getAttribute('aria-label')).toBe('对比分割线位置');

    dispatchKey(handle, 'ArrowRight');
    expect(handle.getAttribute('aria-valuenow')).toBe('52');
    dispatchKey(handle, 'ArrowLeft', { shiftKey: true });
    expect(handle.getAttribute('aria-valuenow')).toBe('42');
    dispatchKey(handle, 'PageUp');
    expect(handle.getAttribute('aria-valuenow')).toBe('52');
    dispatchKey(handle, 'PageDown');
    expect(handle.getAttribute('aria-valuenow')).toBe('42');
    dispatchKey(handle, 'Home');
    expect(handle.getAttribute('aria-valuenow')).toBe('5');
    dispatchKey(handle, 'End');
    expect(handle.getAttribute('aria-valuenow')).toBe('95');

    // Single-pointer buttons operate without dragging
    centerBtn.click();
    expect(handle.getAttribute('aria-valuenow')).toBe('50');
    leftBtn.click();
    expect(handle.getAttribute('aria-valuenow')).toBe('40');
    rightBtn.click();
    expect(handle.getAttribute('aria-valuenow')).toBe('50');
    expect(changes.at(-1)).toEqual({ pct: 50, frac: 0.5 });

    ctrl.destroy();
  });
});

describe('PcbCanvasEngine ARIA defaults and focus-scoped keyboard navigation', () => {
  let unbind = null;

  beforeEach(() => {
    document.body.innerHTML = '';
  });

  afterEach(() => {
    if (typeof unbind === 'function') unbind();
    unbind = null;
  });

  test('bindInteractions enforces role, tabindex, and fallback aria-label and supports focus-scoped pan/zoom/fit', () => {
    const engine = PcbCanvasEngine.create({ width: 400, height: 300 });
    engine.setScene(makeBoardScene(), { fit: true });

    const canvas = document.createElement('canvas');
    canvas.getBoundingClientRect = () => ({
      x: 0, y: 0, left: 0, top: 0, right: 400, bottom: 300, width: 400, height: 300, toJSON() {},
    });
    document.body.appendChild(canvas);

    const onCameraChange = vi.fn();
    unbind = engine.bindInteractions(canvas, { onCameraChange });

    expect(canvas.getAttribute('role')).toBe('img');
    expect(canvas.getAttribute('tabindex')).toBe('0');
    expect((canvas.getAttribute('aria-label') || '').trim().length).toBeGreaterThan(0);

    const startOx = engine.cam.offsetX;
    const startOy = engine.cam.offsetY;
    const startScale = engine.cam.scale;

    // Unfocused canvas ignores Arrow pan
    dispatchKey(window, 'ArrowLeft');
    expect(engine.cam.offsetX).toBe(startOx);

    // Focus canvas: Arrow pan (40 px) and Shift+Arrow coarse pan (120 px)
    canvas.focus();
    dispatchKey(canvas, 'ArrowLeft');
    expect(engine.cam.offsetX).toBeCloseTo(startOx + 40, 3);

    dispatchKey(canvas, 'ArrowRight', { shiftKey: true });
    expect(engine.cam.offsetX).toBeCloseTo(startOx + 40 - 120, 3);

    dispatchKey(canvas, 'ArrowUp');
    expect(engine.cam.offsetY).toBeCloseTo(startOy + 40, 3);

    dispatchKey(canvas, 'ArrowDown', { shiftKey: true });
    expect(engine.cam.offsetY).toBeCloseTo(startOy + 40 - 120, 3);

    // Zoom in (+), zoom out (-), fit (0)
    dispatchKey(canvas, '+');
    expect(engine.cam.scale).toBeGreaterThan(startScale);
    const zoomedScale = engine.cam.scale;

    dispatchKey(canvas, '-');
    expect(engine.cam.scale).toBeLessThan(zoomedScale);

    dispatchKey(canvas, '0');
    expect(engine.cam.scale).toBeCloseTo(startScale, 3);
    expect(engine.cam.offsetX).toBeCloseTo(startOx, 3);
    expect(engine.cam.offsetY).toBeCloseTo(startOy, 3);
    expect(onCameraChange).toHaveBeenCalled();
  });

  test('guards editable targets and open modal backdrops', () => {
    const engine = PcbCanvasEngine.create({ width: 400, height: 300 });
    engine.setScene(makeBoardScene(), { fit: true });

    const canvas = document.createElement('canvas');
    canvas.setAttribute('aria-label', '自定义画布');
    canvas.getBoundingClientRect = () => ({
      x: 0, y: 0, left: 0, top: 0, right: 400, bottom: 300, width: 400, height: 300, toJSON() {},
    });
    const input = document.createElement('input');
    const backdrop = document.createElement('div');
    backdrop.id = 'edsSettingsBackdrop';
    document.body.append(canvas, input, backdrop);

    unbind = engine.bindInteractions(canvas, {});
    expect(canvas.getAttribute('aria-label')).toBe('自定义画布');

    const ox0 = engine.cam.offsetX;
    input.focus();
    dispatchKey(input, 'ArrowLeft');
    expect(engine.cam.offsetX).toBe(ox0);

    canvas.focus();
    backdrop.classList.add('open');
    dispatchKey(canvas, 'ArrowLeft');
    expect(engine.cam.offsetX).toBe(ox0);
  });
});

describe('All thirteen audited canvases expose static/dynamic ARIA semantics', () => {
  test('static HTML templates and dynamic view templates declare role="img", aria-label, and tabindex="0" on interactive canvases', () => {
    const parseHtml = (html) => {
      const wrap = document.createElement('div');
      wrap.innerHTML = html;
      return wrap;
    };

    // 1. #heatmapCanvas
    const physDom = parseHtml(readSrc('iframe/src/html/ws_physics.html'));
    const heatmap = physDom.querySelector('#heatmapCanvas');
    expect(heatmap?.getAttribute('role')).toBe('img');
    expect(heatmap?.getAttribute('tabindex')).toBe('0');
    expect((heatmap?.getAttribute('aria-label') || '').trim().length).toBeGreaterThan(0);

    // 2 & 3. #thCanvas, #thSectionCanvas
    const thermalDom = parseHtml(readSrc('iframe/src/html/physics_thermal.html'));
    for (const id of ['#thCanvas', '#thSectionCanvas']) {
      const el = thermalDom.querySelector(id);
      expect(el?.getAttribute('role')).toBe('img');
      expect(el?.getAttribute('tabindex')).toBe('0');
      expect((el?.getAttribute('aria-label') || '').trim().length).toBeGreaterThan(0);
    }

    // 4. #gndFieldCanvas
    const gndDom = parseHtml(readSrc('iframe/src/html/gnd_workbench.html'));
    const gndCv = gndDom.querySelector('#gndFieldCanvas');
    expect(gndCv?.getAttribute('role')).toBe('img');
    expect(gndCv?.getAttribute('tabindex')).toBe('0');
    expect((gndCv?.getAttribute('aria-label') || '').trim().length).toBeGreaterThan(0);

    // 5. #silkBoardCanvas
    const silkDom = parseHtml(readSrc('iframe/src/html/silkscreen_workbench.html'));
    const silkCv = silkDom.querySelector('#silkBoardCanvas');
    expect(silkCv?.getAttribute('role')).toBe('img');
    expect(silkCv?.getAttribute('tabindex')).toBe('0');
    expect((silkCv?.getAttribute('aria-label') || '').trim().length).toBeGreaterThan(0);

    // 6 & 7. .pi-path, .pi-field in integrity.js
    const integritySrc = readSrc('iframe/src/js/integrity.js');
    expect(integritySrc).toMatch(/<canvas class="pi-path"[^>]*role="img"[^>]*aria-label="[^"]+"/);
    expect(integritySrc).toMatch(/<canvas class="pi-field"[^>]*role="img"[^>]*aria-label="[^"]+"/);

    // 8, 9, 10. #topRulerCanvas, #leftRulerCanvas, #previewCanvas in about_scale_preview_view.js
    const scaleSrc = readSrc('iframe/src/js/about_scale_preview_view.js');
    expect(scaleSrc).toMatch(/id="topRulerCanvas"[^>]*role="img"[^>]*aria-label="[^"]+"/);
    expect(scaleSrc).toMatch(/id="leftRulerCanvas"[^>]*role="img"[^>]*aria-label="[^"]+"/);
    expect(scaleSrc).toMatch(/id="previewCanvas"[^>]*role="img"[^>]*tabindex="0"[^>]*aria-label="[^"]+"/);
  });
});

describe('ws_review.js accessibility: canvases, swipe slider, toggle aria-pressed, FormField pin input, and keyboard pan/zoom', () => {
  const origGetContext = window.HTMLCanvasElement.prototype.getContext;

  beforeEach(() => {
    vi.useFakeTimers();
    document.body.innerHTML =
      '<div id="wsPanelReview" class="active"></div>' +
      '<div id="wsPanelVersions"></div>' +
      '<div id="edsInspectorTitle"></div>' +
      '<div id="edsInspectorBody"></div>';
    window.HTMLCanvasElement.prototype.getContext = vi.fn(() => createMockCtx());
    vi.spyOn(window.HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => ({
      left: 0, top: 0, width: 960, height: 360, right: 960, bottom: 360, x: 0, y: 0, toJSON: () => ({}),
    }));

    const diff = makeReviewDiff();
    reviewState.boardToken = 'tok-a11y';
    reviewState.filename = 'board.epro2';
    reviewState.vcs.repoRoot = '/repo';
    reviewState.vcs.boardPath = 'board.epro2';
    reviewState.vcs.initialized = true;
    reviewState.vcs.headCommit = { commit_id: 'c2', message: 'rev2', parent_ids: ['c1'], timestamp_utc: '2026-01-02T00:00Z' };
    reviewState.vcs.commits = [
      { commit_id: 'c1', message: 'rev1', parent_ids: [], timestamp_utc: '2026-01-01T00:00Z' },
      reviewState.vcs.headCommit,
    ];
    reviewState.vcs.diffBaseRef = 'c1';
    reviewState.vcs.diffHeadRef = 'c2';
    reviewState.vcs.diffMode = 'swipe';
    reviewState.vcs.swipeFrac = 0.5;
    reviewState.vcs.diffOnly = false;
    reviewState.vcs.diffData = diff;
    reviewState.vcs.diffBoardBbox = [0, 0, 40, 30];
    reviewState.vcs.diffCam = { scale: 10, ox: 20, oy: 20 };
    reviewState.vcs.diffFocusBox = null;
    reviewState.vcs.diffIsolation = { active: false, source: 'none' };
    reviewState.vcs.diffRuler = { active: false, p1: null, p2: null, snapPoint: null };
    reviewMocks.vcsCurrentDiff = () => diff;
    Router.navigate('review', { trigger: 'test' });
    AppStore.refresh();
  });

  afterEach(() => {
    window.HTMLCanvasElement.prototype.getContext = origGetContext;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  test('renders 11-13 review canvases with ARIA semantics, labeled #wsRevPinInput via EDS.FormField, and accurate toggle aria-pressed', () => {
    const panel = document.getElementById('wsPanelReview');
    for (const id of ['#wsRevCanvas', '#wsRevCanvasA', '#wsRevCanvasB']) {
      const cv = panel.querySelector(id);
      expect(cv).not.toBeNull();
      expect(cv.getAttribute('role')).toBe('img');
      expect(cv.getAttribute('tabindex')).toBe('0');
      expect((cv.getAttribute('aria-label') || '').trim().length).toBeGreaterThan(0);
    }

    // #wsRevPinInput rendered via EDS.FormField with explicit <label for="wsRevPinInput">
    const pinInput = panel.querySelector('#wsRevPinInput');
    const pinLabel = panel.querySelector('label[for="wsRevPinInput"]');
    expect(pinInput).toBeInstanceOf(window.HTMLTextAreaElement);
    expect(pinLabel).toBeInstanceOf(window.HTMLLabelElement);
    expect(pinLabel.textContent.trim().length).toBeGreaterThan(0);

    // Five toolbar toggle buttons expose accurate aria-pressed initially and after clicks
    const toggleIds = ['#wsRevDiffOnly', '#wsRevLabels', '#wsRevPinMode', '#wsRevIsolateBtn', '#wsRevRuler'];
    for (const id of toggleIds) {
      const btn = panel.querySelector(id);
      expect(btn).not.toBeNull();
      expect(['true', 'false']).toContain(btn.getAttribute('aria-pressed'));
    }

    const diffOnlyBtn = panel.querySelector('#wsRevDiffOnly');
    expect(diffOnlyBtn.getAttribute('aria-pressed')).toBe('false');
    diffOnlyBtn.click();
    expect(diffOnlyBtn.getAttribute('aria-pressed')).toBe('true');
    expect(diffOnlyBtn.classList.contains('active')).toBe(true);

    const labelsBtn = panel.querySelector('#wsRevLabels');
    const beforeLabels = labelsBtn.getAttribute('aria-pressed');
    labelsBtn.click();
    expect(labelsBtn.getAttribute('aria-pressed')).toBe(beforeLabels === 'true' ? 'false' : 'true');

    const pinModeBtn = panel.querySelector('#wsRevPinMode');
    expect(pinModeBtn.getAttribute('aria-pressed')).toBe('false');
    pinModeBtn.click();
    expect(pinModeBtn.getAttribute('aria-pressed')).toBe('true');

    const rulerBtn = panel.querySelector('#wsRevRuler');
    expect(rulerBtn.getAttribute('aria-pressed')).toBe('false');
    rulerBtn.click();
    expect(rulerBtn.getAttribute('aria-pressed')).toBe('true');
    dispatchKey(document, 'Escape');
    expect(rulerBtn.getAttribute('aria-pressed')).toBe('false');

    // Select an ECN item so isolation has an active target
    const ecnBtn = panel.querySelector('[data-ecn-id] button, tr[data-ecn-id]');
    if (ecnBtn) ecnBtn.click();
    const isoBtn = panel.querySelector('#wsRevIsolateBtn');
    expect(isoBtn.getAttribute('aria-pressed')).toBe('false');
    isoBtn.click();
    expect(isoBtn.getAttribute('aria-pressed')).toBe('true');
    dispatchKey(document, 'Escape');
    expect(isoBtn.getAttribute('aria-pressed')).toBe('false');
  });

  test('#wsRevSwipeHandle exposes slider semantics and updates swipeFrac via keyboard and single-pointer buttons', () => {
    const panel = document.getElementById('wsPanelReview');
    const handle = panel.querySelector('#wsRevSwipeHandle');
    const leftBtn = panel.querySelector('#wsRevSwipeLeft');
    const centerBtn = panel.querySelector('#wsRevSwipeCenter');
    const rightBtn = panel.querySelector('#wsRevSwipeRight');

    expect(handle.getAttribute('role')).toBe('slider');
    expect(handle.getAttribute('tabindex')).toBe('0');
    expect(handle.getAttribute('aria-orientation')).toBe('horizontal');
    expect(handle.getAttribute('aria-valuemin')).toBe('5');
    expect(handle.getAttribute('aria-valuemax')).toBe('95');
    expect(handle.getAttribute('aria-valuenow')).toBe('50');

    dispatchKey(handle, 'ArrowRight', { shiftKey: true });
    expect(handle.getAttribute('aria-valuenow')).toBe('60');
    expect(reviewState.vcs.swipeFrac).toBeCloseTo(0.6, 2);

    dispatchKey(handle, 'Home');
    expect(handle.getAttribute('aria-valuenow')).toBe('5');
    expect(reviewState.vcs.swipeFrac).toBeCloseTo(0.05, 2);

    dispatchKey(handle, 'End');
    expect(handle.getAttribute('aria-valuenow')).toBe('95');
    expect(reviewState.vcs.swipeFrac).toBeCloseTo(0.95, 2);

    centerBtn.click();
    expect(handle.getAttribute('aria-valuenow')).toBe('50');
    expect(reviewState.vcs.swipeFrac).toBeCloseTo(0.5, 2);

    leftBtn.click();
    expect(handle.getAttribute('aria-valuenow')).toBe('40');
    expect(reviewState.vcs.swipeFrac).toBeCloseTo(0.4, 2);

    rightBtn.click();
    expect(handle.getAttribute('aria-valuenow')).toBe('50');
    expect(reviewState.vcs.swipeFrac).toBeCloseTo(0.5, 2);
  });

  test('review canvases support focus-scoped Arrow pan and +/-/0 zoom on state.vcs.diffCam', () => {
    const panel = document.getElementById('wsPanelReview');
    const cv = panel.querySelector('#wsRevCanvas');
    cv.getBoundingClientRect = () => ({
      x: 0, y: 0, left: 0, top: 0, right: 400, bottom: 300, width: 400, height: 300, toJSON() {},
    });
    cv.focus();

    const ox0 = reviewState.vcs.diffCam.ox;
    const oy0 = reviewState.vcs.diffCam.oy;
    const scale0 = reviewState.vcs.diffCam.scale;

    dispatchKey(cv, 'ArrowLeft');
    expect(reviewState.vcs.diffCam.ox).toBeCloseTo(ox0 + 40, 3);

    dispatchKey(cv, 'ArrowRight', { shiftKey: true });
    expect(reviewState.vcs.diffCam.ox).toBeCloseTo(ox0 + 40 - 120, 3);

    dispatchKey(cv, 'ArrowDown');
    expect(reviewState.vcs.diffCam.oy).toBeCloseTo(oy0 + 40, 3);

    dispatchKey(cv, '+');
    expect(reviewState.vcs.diffCam.scale).toBeGreaterThan(scale0);
    const zoomed = reviewState.vcs.diffCam.scale;

    dispatchKey(cv, '-');
    expect(reviewState.vcs.diffCam.scale).toBeLessThan(zoomed);

    dispatchKey(cv, '0');
    expect(reviewState.vcs.diffCam.scale).not.toBeCloseTo(zoomed, 3);
  });
});
