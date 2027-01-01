import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppStore, BlinkUtils, Router, state } from 'panel:review-audit';

function createMockCtx() {
  return {
    save: vi.fn(),
    restore: vi.fn(),
    setTransform: vi.fn(),
    fillRect: vi.fn(),
    strokeRect: vi.fn(),
    beginPath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    closePath: vi.fn(),
    stroke: vi.fn(),
    fill: vi.fn(),
    arc: vi.fn(),
    clip: vi.fn(),
    rect: vi.fn(),
    setLineDash: vi.fn(),
    fillText: vi.fn(),
    measureText: vi.fn(() => ({ width: 80 })),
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

function makeSimpleDiff() {
  const baseGeom = {
    outline: [[[0, 0], [40, 0], [40, 30], [0, 30]]],
    traces: [
      { id: 't1', layer: 'F.Cu', net: 'VCC', width_mm: 0.3, points: [[5, 5], [15, 5]], bbox_mm: [5, 5, 15, 5] },
    ],
    pours: [],
    pads: [],
    vias: [],
    components: [],
  };
  const headGeom = structuredClone(baseGeom);
  headGeom.traces.push({
    id: 't2', layer: 'F.Cu', net: 'VCC', width_mm: 0.4, points: [[5, 10], [20, 10]], bbox_mm: [5, 10, 20, 10],
  });
  return {
    schema_version: '2.0',
    base_meta: { canonical_sha256: 'aaa', bbox_mm: [0, 0, 40, 30] },
    head_meta: { canonical_sha256: 'bbb', bbox_mm: [0, 0, 40, 30] },
    base_geometry: baseGeom,
    head_geometry: headGeom,
    summary: { total_changes: 1, risk_counts: { critical: 0, high: 0, medium: 1, low: 0 } },
    bom_diff: { added: [], removed: [], modified: [] },
    placement_diff: [],
    netlist_diff: { added_nets: [], removed_nets: [], pin_reassignments: [] },
    layer_diff: {
      'F.Cu': {
        traces: { added: [headGeom.traces[1]], removed: [], modified: [] },
        pads: { added: [], removed: [], modified: [] },
        vias: { added: [], removed: [], modified: [] },
        pours: { added: [], removed: [], modified: [] },
      },
    },
    ecn_items: [],
    physics_attribution: [],
  };
}

function createMockMatchMedia(initialMatches) {
  let matches = Boolean(initialMatches);
  const listeners = new Set();
  const mql = {
    media: BlinkUtils.REDUCED_MOTION_QUERY,
    get matches() { return matches; },
    addEventListener: vi.fn((evt, fn) => {
      if (evt === 'change') listeners.add(fn);
    }),
    removeEventListener: vi.fn((evt, fn) => {
      if (evt === 'change') listeners.delete(fn);
    }),
  };
  return {
    mql,
    matchMedia: vi.fn(() => mql),
    setMatches(next) {
      matches = Boolean(next);
      listeners.forEach((fn) => fn({ matches }));
    },
  };
}

describe('ws_review blink safety (2 Hz cap, reduced motion, visibility, manual A/B step)', () => {
  let panel;
  let origMatchMedia;
  let mockHidden;

  beforeEach(() => {
    vi.useFakeTimers();
    origMatchMedia = window.matchMedia;
    mockHidden = false;
    Object.defineProperty(document, 'hidden', {
      configurable: true,
      get: () => mockHidden,
    });

    document.body.innerHTML = '<div id="wsPanelReview" class="active"></div>';
    panel = document.getElementById('wsPanelReview');
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => /** @type {any} */ (createMockCtx()));
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => (
      /** @type {DOMRect} */ ({ left: 0, top: 0, width: 800, height: 360, right: 800, bottom: 360, x: 0, y: 0, toJSON: () => ({}) })
    ));

    const diff = makeSimpleDiff();
    state.boardToken = 'tok-blink';
    state.filename = 'blink.epro2';
    state.vcs.repoRoot = '/repo';
    state.vcs.boardPath = 'blink.epro2';
    state.vcs.initialized = true;
    state.vcs.headCommit = { commit_id: 'c2', message: 'rev2', parent_ids: ['c1'], timestamp_utc: '2026-01-02T00:00Z' };
    state.vcs.commits = [
      { commit_id: 'c1', message: 'rev1', parent_ids: [], timestamp_utc: '2026-01-01T00:00Z' },
      state.vcs.headCommit,
    ];
    state.vcs.diffBaseRef = 'c1';
    state.vcs.diffHeadRef = 'c2';
    state.vcs.diffMode = 'overlay';
    state.vcs.blinkHz = BlinkUtils.DEFAULT_HZ;
    state.vcs.blinkPlaying = true;
    state.vcs.blinkShowHead = true;
    state.vcs.lastBlinkTick = 0;
    state.vcs.diffData = diff;
    state.vcs.diffBoardBbox = [0, 0, 40, 30];
    state.vcs.diffCam = { scale: 10, ox: 0, oy: 0 };
    state.vcs.diffFocusBox = null;
    state.vcs.diffTargetCam = null;
    state.vcs.diffCursorWorld = null;
    state.vcs.ecnSevFilter = 'all';
    state.vcs.filters = {
      layers: {},
      kinds: { traces: true, pours: true, vias: true, pads: true, components: true, outline: true },
    };
    state.vcs.diffIsolation = { active: false, source: 'none' };
    state.vcs.diffRuler = { active: false, p1: null, p2: null, snapPoint: null };
  });

  afterEach(() => {
    Router.navigate('physics');
    window.matchMedia = origMatchMedia;
    vi.useRealTimers();
  });

  it('renders slider with 0.5-2.0 Hz range, 0.25 step, 1.0 default, Hz readout, and clamps programmatic values above 2.0 Hz to >= 250 ms', () => {
    const mm = createMockMatchMedia(false);
    window.matchMedia = mm.matchMedia;
    Router.navigate('review');

    const slider = /** @type {HTMLInputElement} */ (panel.querySelector('#wsRevBlinkHz'));
    const hzVal = panel.querySelector('#wsRevBlinkHzVal');
    const toggleBtn = panel.querySelector('#wsRevBlinkToggle');
    const stepBtn = panel.querySelector('#wsRevBlinkStep');

    expect(slider).toBeTruthy();
    expect(slider.getAttribute('min')).toBe('0.5');
    expect(slider.getAttribute('max')).toBe('2.0');
    expect(slider.getAttribute('step')).toBe('0.25');
    expect(slider.value).toBe('1.0');
    expect(hzVal?.textContent).toBe('1.0 Hz');
    expect(toggleBtn?.getAttribute('aria-pressed')).toBe('true');
    expect(stepBtn).toBeTruthy();

    // Enter blink mode
    const blinkTab = /** @type {HTMLButtonElement} */ (panel.querySelector('[data-rev-mode="blink"]'));
    blinkTab.click();
    expect(state.vcs.diffMode).toBe('blink');
    expect(state.vcs.blinkPlaying).toBe(true);

    // Update slider to 1.25 Hz
    slider.value = '1.25';
    slider.dispatchEvent(new window.Event('input', { bubbles: true }));
    expect(state.vcs.blinkHz).toBe(1.25);
    expect(hzVal?.textContent).toBe('1.25 Hz');

    // Programmatically patch blinkHz above 2.0 Hz (e.g. 10.0 Hz)
    AppStore.patchVcs({ blinkHz: 10.0 }, { silent: true });
    const initialSide = state.vcs.blinkShowHead;

    // Advance 240 ms: must NOT flip before the 250 ms minimum half-cycle interval
    vi.advanceTimersByTime(240);
    expect(state.vcs.blinkShowHead).toBe(initialSide);

    // Advance another 60 ms (total 300 ms >= 250 ms): flips once
    vi.advanceTimersByTime(60);
    expect(state.vcs.blinkShowHead).toBe(!initialSide);

    // Advance 180 ms (< 250 ms since last flip): must NOT flip again yet
    vi.advanceTimersByTime(180);
    expect(state.vcs.blinkShowHead).toBe(!initialSide);
  });

  it('starts paused in blink mode when prefers-reduced-motion: reduce is active and supports manual A/B stepping', () => {
    const mm = createMockMatchMedia(true);
    window.matchMedia = mm.matchMedia;
    state.vcs.blinkPlaying = BlinkUtils.defaultBlinkPlaying();
    expect(state.vcs.blinkPlaying).toBe(false);

    Router.navigate('review');
    const blinkTab = /** @type {HTMLButtonElement} */ (panel.querySelector('[data-rev-mode="blink"]'));
    blinkTab.click();

    const toggleBtn = /** @type {HTMLButtonElement} */ (panel.querySelector('#wsRevBlinkToggle'));
    const stepBtn = /** @type {HTMLButtonElement} */ (panel.querySelector('#wsRevBlinkStep'));
    const roleBadge = panel.querySelector('#wsRevBlinkRole');

    expect(state.vcs.blinkPlaying).toBe(false);
    expect(toggleBtn.textContent).toBe('播放');
    expect(toggleBtn.getAttribute('aria-pressed')).toBe('false');
    expect(state.vcs.blinkShowHead).toBe(true);
    expect(roleBadge?.textContent).toBe('B');

    // Timer must not auto-flip while paused
    vi.advanceTimersByTime(2000);
    expect(state.vcs.blinkShowHead).toBe(true);

    // Clicking manual A/B flip toggles frame and badge while remaining paused
    stepBtn.click();
    expect(state.vcs.blinkPlaying).toBe(false);
    expect(state.vcs.blinkShowHead).toBe(false);
    expect(roleBadge?.textContent).toBe('A');
    expect(roleBadge?.className).toContain('role-a');

    stepBtn.click();
    expect(state.vcs.blinkPlaying).toBe(false);
    expect(state.vcs.blinkShowHead).toBe(true);
    expect(roleBadge?.textContent).toBe('B');
    expect(roleBadge?.className).toContain('role-b');
  });

  it('pauses active blink playback when prefers-reduced-motion turns on or document becomes hidden', () => {
    const mm = createMockMatchMedia(false);
    window.matchMedia = mm.matchMedia;
    Router.navigate('review');

    const blinkTab = /** @type {HTMLButtonElement} */ (panel.querySelector('[data-rev-mode="blink"]'));
    const toggleBtn = /** @type {HTMLButtonElement} */ (panel.querySelector('#wsRevBlinkToggle'));
    blinkTab.click();
    expect(state.vcs.blinkPlaying).toBe(true);
    expect(toggleBtn.textContent).toBe('暂停');
    expect(toggleBtn.getAttribute('aria-pressed')).toBe('true');

    // Runtime reduced-motion activation pauses playback
    mm.setMatches(true);
    expect(state.vcs.blinkPlaying).toBe(false);
    expect(toggleBtn.textContent).toBe('播放');
    expect(toggleBtn.getAttribute('aria-pressed')).toBe('false');

    // User resumes explicitly, then switches tab (document.hidden = true)
    mm.setMatches(false);
    toggleBtn.click();
    expect(state.vcs.blinkPlaying).toBe(true);
    expect(toggleBtn.getAttribute('aria-pressed')).toBe('true');

    mockHidden = true;
    document.dispatchEvent(new window.Event('visibilitychange'));
    expect(state.vcs.blinkPlaying).toBe(false);
    expect(toggleBtn.textContent).toBe('播放');
    expect(toggleBtn.getAttribute('aria-pressed')).toBe('false');
  });
});
