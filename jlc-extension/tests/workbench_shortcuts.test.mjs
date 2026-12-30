import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import shellHtml from '../iframe/src/html/shell_body.html?raw';

const byId = (id) => document.getElementById(id);

const trackedListeners = [];
const origDocAddListener = document.addEventListener.bind(document);
const origWinAddListener = window.addEventListener.bind(window);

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

function createMockCtx() {
  const noop = () => {};
  return {
    save: noop,
    restore: noop,
    setTransform: noop,
    fillRect: noop,
    strokeRect: noop,
    clearRect: noop,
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
    measureText: () => ({ width: 40 }),
    createLinearGradient: () => ({ addColorStop: noop }),
    drawImage: noop,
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

function makeReviewDiff() {
  const geom = {
    outline: [[[0, 0], [40, 0], [40, 30], [0, 30]]],
    traces: [],
    pours: [],
    pads: [],
    vias: [],
    components: [],
  };
  return {
    schema_version: '2.0',
    base_meta: { canonical_sha256: 'aaa', bbox_mm: [0, 0, 40, 30] },
    head_meta: { canonical_sha256: 'bbb', bbox_mm: [0, 0, 40, 30] },
    base_geometry: geom,
    head_geometry: geom,
    summary: { total_changes: 2, risk_counts: { critical: 1, high: 1, medium: 0, low: 0 } },
    bom_diff: { added: [], removed: [], modified: [] },
    placement_diff: [],
    netlist_diff: { added_nets: [], removed_nets: [], pin_reassignments: [] },
    layer_diff: {},
    ecn_items: [
      { id: 'ECN-001', severity: 'critical', category: 'routing', net: 'VCC', layer: 'F.Cu', title: 'Item 1', detail: '', bbox_mm: [5, 5, 10, 10] },
      { id: 'ECN-002', severity: 'high', category: 'pour', net: 'GND', layer: 'F.Cu', title: 'Item 2', detail: '', bbox_mm: [15, 15, 20, 20] },
    ],
    physics_attribution: [],
  };
}

function setupReviewDiffState(mod, diff) {
  mod.state.boardToken = 'tok-1';
  mod.state.filename = 'board.epro2';
  mod.state.vcs.repoRoot = '/repo';
  mod.state.vcs.boardPath = 'board.epro2';
  mod.state.vcs.initialized = true;
  mod.state.vcs.headCommit = { commit_id: 'c2', message: 'rev2', parent_ids: ['c1'], timestamp_utc: '2026-01-02T00:00Z' };
  mod.state.vcs.commits = [
    { commit_id: 'c1', message: 'rev1', parent_ids: [], timestamp_utc: '2026-01-01T00:00Z' },
    mod.state.vcs.headCommit,
  ];
  mod.state.vcs.diffBaseRef = 'c1';
  mod.state.vcs.diffHeadRef = 'c2';
  mod.state.vcs.diffMode = 'overlay';
  mod.state.vcs.diffData = diff;
  mod.state.vcs.diffBoardBbox = [0, 0, 40, 30];
  mod.state.vcs.diffCam = { scale: 10, ox: 0, oy: 0 };
  mod.state.vcs.diffFocusBox = null;
  mod.mocks.vcsCurrentDiff = () => diff;
  mod.Router.navigate('review', { trigger: 'test' });
  mod.AppStore.refresh();
}

function makeBoardScene() {
  return {
    bbox: [0, 0, 50, 40],
    layers: [{ name: 'TopLayer', layer_id: 1 }],
    outline: { exterior: [[0, 0], [50, 0], [50, 40], [0, 40]], cutouts: [] },
    vias: [],
    pads: [],
    traces: [],
    pours: [],
    components: [],
  };
}

function setupVisibleCanvas() {
  const canvas = document.createElement('canvas');
  canvas.width = 400;
  canvas.height = 300;
  document.body.appendChild(canvas);
  Object.defineProperty(canvas, 'offsetParent', {
    value: document.body,
    configurable: true,
  });
  return canvas;
}

describe('Centralized workbench shortcuts (WCAG 2.2 SC 2.1.4 / G217)', () => {
  beforeEach(() => {
    vi.resetModules();
    localStorage.clear();
    sessionStorage.clear();
    document.body.innerHTML = shellHtml;
    document.addEventListener = (type, listener, options) => {
      trackedListeners.push([document, type, listener, options]);
      return origDocAddListener(type, listener, options);
    };
    window.addEventListener = (type, listener, options) => {
      trackedListeners.push([window, type, listener, options]);
      return origWinAddListener(type, listener, options);
    };
    vi.spyOn(window.HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => /** @type {any} */ (createMockCtx()));
    vi.stubGlobal('showBanner', vi.fn());
    vi.stubGlobal('showErrorBanner', vi.fn());
    vi.stubGlobal('applyTheme', vi.fn());
    vi.stubGlobal('detectSystemTheme', () => 'light');
    vi.stubGlobal('PerformanceGuard', { syncStatusPill: vi.fn() });
    vi.stubGlobal('renderHeatmap', vi.fn());
    vi.stubGlobal('scheduleHeatmapRender', vi.fn());
    vi.stubGlobal('renderRightPane', vi.fn());
    vi.stubGlobal('getValidatedBridgeBase', () => 'http://127.0.0.1:49620');
  });

  afterEach(() => {
    while (trackedListeners.length) {
      const [target, type, listener, options] = trackedListeners.pop();
      target.removeEventListener(type, listener, options);
    }
    document.addEventListener = origDocAddListener;
    window.addEventListener = origWinAddListener;
  });

  test('EDS.Shortcuts normalizes chords, Meta/Ctrl parity, single-char classification, IME guards, and conflict detection', async () => {
    const mod = await import('panel:shortcuts');
    const sc = mod.EDS.Shortcuts;

    expect(sc.normalizeChord('alt+k')).toBe('Alt+K');
    expect(sc.normalizeChord('cmd+shift+m')).toBe('Ctrl+Shift+M');
    expect(sc.normalizeChord('Meta+r')).toBe('Ctrl+R');
    expect(sc.normalizeChord('k')).toBe('k');
    expect(sc.normalizeChord('')).toBe('');
    expect(sc.formatLabel('Escape')).toBe('Esc');

    // Single-character classification (WCAG 2.1.4)
    expect(sc.isSingleCharBinding('?')).toBe(true);
    expect(sc.isSingleCharBinding('[')).toBe(true);
    expect(sc.isSingleCharBinding(']')).toBe(true);
    expect(sc.isSingleCharBinding('k')).toBe(true);
    expect(sc.isSingleCharBinding('m')).toBe(true);
    expect(sc.isSingleCharBinding('Shift+m')).toBe(true);
    expect(sc.isSingleCharBinding('')).toBe(false);
    expect(sc.isSingleCharBinding('Escape')).toBe(false);
    expect(sc.isSingleCharBinding('Alt+K')).toBe(false);
    expect(sc.isSingleCharBinding('Ctrl+Shift+M')).toBe(false);
    expect(sc.isSingleCharBinding('Ctrl+/')).toBe(false);

    // IME composition and dead keys ignored
    expect(sc.eventToChord({ key: 'k', altKey: true, isComposing: true })).toBe('');
    expect(sc.eventToChord({ key: 'Dead', altKey: true })).toBe('');
    expect(sc.eventToChord({ key: 'Process', keyCode: 229 })).toBe('');
    expect(sc.eventToChord({ key: 'Control', ctrlKey: true })).toBe('');
    expect(sc.eventToChord({ key: 'Tab' })).toBe('');

    // macOS Option+K (non-ASCII key) falls back to ev.code
    expect(sc.eventToChord({ key: '˚', altKey: true, code: 'KeyK' })).toBe('Alt+K');
    expect(sc.matchesEvent(new window.KeyboardEvent('keydown', { key: '˚', altKey: true, code: 'KeyK' }), 'Alt+K')).toBe(true);

    // Reserved chords and conflicts
    expect(sc.isReservedChord('Ctrl+W')).toBe(true);
    expect(sc.isReservedChord('Cmd+T')).toBe(true);
    expect(sc.isReservedChord('Ctrl+R')).toBe(true);
    expect(sc.isReservedChord('Alt+K')).toBe(false);

    // Default bindings have zero conflicts (probeKey 'm' is canvas-scoped, reviewRulerKey 'm' is review-scoped)
    expect(sc.findConflicts(mod.DEFAULT_CANVAS_CONTROLS)).toEqual([]);
    // Same-scope collision is flagged
    const dup = sc.findConflicts({ ...mod.DEFAULT_CANVAS_CONTROLS, fitKey: 'm', probeKey: 'm' });
    expect(dup.some((w) => w.kind === 'duplicate')).toBe(true);
    // Global collision with view-scoped key is flagged
    const globalDup = sc.findConflicts({ ...mod.DEFAULT_CANVAS_CONTROLS, helpToggleKey: 'k' });
    expect(globalDup.some((w) => w.kind === 'duplicate')).toBe(true);
  });

  test('disabling single-character shortcuts suppresses ?, [, ], Review m/M, canvas k, and canvas m while keeping Ctrl+/, Alt+1..9, and Escape active', async () => {
    const mod = await import('panel:shortcuts');
    mod.bindShellChrome();

    // Set up canvas engine
    const canvas = setupVisibleCanvas();
    const engine = mod.PcbCanvasEngine.create({ width: 400, height: 300 });
    engine.setScene(makeBoardScene(), { fit: true });
    const fitSpy = vi.spyOn(engine, 'fitToBoard');
    const actions = [];
    const unbindCanvas = engine.bindInteractions(canvas, {
      onAction: (action) => actions.push(action),
    });

    // Set up review view
    const diff = makeReviewDiff();
    setupReviewDiffState(mod, diff);

    // Turn off single-character shortcuts via #edsShortcutsDialog quick toggle
    mod.openShortcutsDialog();
    const quickToggle = /** @type {HTMLInputElement} */ (byId('edsShortcutsSingleCharToggle'));
    expect(quickToggle).toBeTruthy();
    expect(quickToggle.checked).toBe(true);
    quickToggle.checked = false;
    quickToggle.dispatchEvent(new window.Event('change', { bubbles: true }));
    expect(mod.getCanvasControls().singleCharShortcutsEnabled).toBe(false);

    // All 6 single-character badges in #edsShortcutsDialog should show disabled state
    for (const key of ['fitKey', 'probeKey', 'helpToggleKey', 'reviewPrevEcnKey', 'reviewNextEcnKey', 'reviewRulerKey']) {
      const badge = document.querySelector(`#edsShortcutsDialog [data-shortcut-key="${key}"]`);
      expect(badge?.getAttribute('data-shortcut-disabled')).toBe('true');
      expect(badge?.textContent).toBe('已禁用');
    }

    // Escape closes the shortcuts dialog even with single-char shortcuts disabled
    dispatchKey(document.body, 'Escape');
    expect(mod.isShortcutsDialogOpen()).toBe(false);

    // Unmodified '?' does NOT open shortcuts dialog
    dispatchKey(document.body, '?', { shiftKey: true });
    expect(mod.isShortcutsDialogOpen()).toBe(false);

    // Ctrl+/ STILL toggles shortcuts dialog
    dispatchKey(document.body, '/', { ctrlKey: true, code: 'Slash' });
    expect(mod.isShortcutsDialogOpen()).toBe(true);
    dispatchKey(document.body, 'Escape');
    expect(mod.isShortcutsDialogOpen()).toBe(false);

    // Canvas 'k' and 'm' do NOT fire
    dispatchKey(document.body, 'k');
    dispatchKey(document.body, 'm');
    expect(fitSpy).not.toHaveBeenCalled();
    expect(actions).toEqual([]);
    expect(engine.isProbeMode()).toBe(false);

    // Canvas Escape (clearKey) STILL fires
    dispatchKey(document.body, 'Escape');
    expect(actions).toEqual(['clear_selection']);

    // Review '[', ']', 'm', 'M' do NOT fire
    const rulerBtn = /** @type {HTMLButtonElement | null} */ (document.querySelector('#wsRevRuler'));
    expect(rulerBtn).toBeTruthy();
    expect(rulerBtn?.classList.contains('active')).toBe(false);
    dispatchKey(document.body, '[');
    dispatchKey(document.body, ']');
    dispatchKey(document.body, 'm');
    dispatchKey(document.body, 'M', { shiftKey: true });
    expect(rulerBtn?.classList.contains('active')).toBe(false);
    expect(document.querySelector('tr[data-ecn-id].selected')).toBeNull();

    // Alt+1 STILL navigates workspace
    dispatchKey(document.body, '1', { altKey: true, code: 'Digit1' });
    expect(mod.Router.current()).toBe('physics');

    unbindCanvas();
  });

  test('clearing any of the six shortcuts persists "" in localStorage across reload and stops that shortcut from firing', async () => {
    const mod1 = await import('panel:shortcuts');
    mod1.bindShellChrome();
    await mod1.openSettingsDrawer();

    const sixKeys = ['fitKey', 'probeKey', 'helpToggleKey', 'reviewPrevEcnKey', 'reviewNextEcnKey', 'reviewRulerKey'];
    for (const key of sixKeys) {
      const clearBtn = /** @type {HTMLButtonElement | null} */ (
        document.querySelector(`#cfgCanvasControlsBody [data-clear-ckey="${key}"]`)
      );
      expect(clearBtn).toBeTruthy();
      clearBtn.click();
      const inp = /** @type {HTMLInputElement | null} */ (
        document.querySelector(`#cfgCanvasControlsBody [data-ckey="${key}"]`)
      );
      expect(inp?.value).toBe('');
    }
    await mod1.saveSettingsDrawer();

    // Verify localStorage persists explicit empty strings
    const stored = JSON.parse(localStorage.getItem('eprjphys_design_rules_v1') || '{}');
    for (const key of sixKeys) {
      expect(stored.canvasControls[key]).toBe('');
    }

    // Reload module cleanly from localStorage
    vi.resetModules();
    document.body.innerHTML = shellHtml;
    const mod2 = await import('panel:shortcuts');
    mod2.bindShellChrome();
    const cc = mod2.getCanvasControls();
    for (const key of sixKeys) {
      expect(cc[key]).toBe('');
    }

    // Shortcuts dialog shows disabled badges for all 6 cleared bindings
    mod2.openShortcutsDialog();
    for (const key of sixKeys) {
      const badge = document.querySelector(`#edsShortcutsDialog [data-shortcut-key="${key}"]`);
      expect(badge?.getAttribute('data-shortcut-disabled')).toBe('true');
      expect(badge?.textContent).toBe('已禁用');
    }
    mod2.closeShortcutsDialog();

    // Cleared shortcuts do not fire
    dispatchKey(document.body, '?', { shiftKey: true });
    expect(mod2.isShortcutsDialogOpen()).toBe(false);

    const canvas = setupVisibleCanvas();
    const engine = mod2.PcbCanvasEngine.create({ width: 400, height: 300 });
    engine.setScene(makeBoardScene(), { fit: true });
    const actions = [];
    const unbindCanvas = engine.bindInteractions(canvas, { onAction: (a) => actions.push(a) });
    dispatchKey(document.body, 'k');
    dispatchKey(document.body, 'm');
    expect(actions).toEqual([]);
    unbindCanvas();
  });

  test('remapping all six shortcuts to modifier chords triggers new chords, suppresses old unmodified keys, blocks reserved chords, and respects editable targets', async () => {
    const mod = await import('panel:shortcuts');
    mod.bindShellChrome();

    await mod.openSettingsDrawer();

    // Browser-reserved chord Ctrl+W is blocked with warning
    const fitInput = /** @type {HTMLInputElement} */ (document.querySelector('#cfgCanvasControlsBody [data-ckey="fitKey"]'));
    dispatchKey(fitInput, 'w', { ctrlKey: true, code: 'KeyW' });
    expect(fitInput.value).toBe('k');
    const warnEl = byId('cfgShortcutWarning');
    expect(warnEl?.hidden).toBe(false);
    expect(warnEl?.textContent).toContain('Ctrl+W');

    // Remap all 6 shortcuts via chord capture & text input, and disable single-char shortcuts
    const singleChk = /** @type {HTMLInputElement} */ (byId('cfgSingleCharShortcuts'));
    singleChk.checked = false;
    singleChk.dispatchEvent(new window.Event('change', { bubbles: true }));

    dispatchKey(fitInput, 'k', { altKey: true, code: 'KeyK' });
    expect(fitInput.value).toBe('Alt+K');

    const probeInput = /** @type {HTMLInputElement} */ (document.querySelector('#cfgCanvasControlsBody [data-ckey="probeKey"]'));
    dispatchKey(probeInput, 'M', { ctrlKey: true, shiftKey: true, code: 'KeyM' });
    expect(probeInput.value).toBe('Ctrl+Shift+M');

    const helpInput = /** @type {HTMLInputElement} */ (document.querySelector('#cfgCanvasControlsBody [data-ckey="helpToggleKey"]'));
    dispatchKey(helpInput, 'h', { altKey: true, code: 'KeyH' });
    expect(helpInput.value).toBe('Alt+H');

    const prevEcnInput = /** @type {HTMLInputElement} */ (document.querySelector('#cfgCanvasControlsBody [data-ckey="reviewPrevEcnKey"]'));
    dispatchKey(prevEcnInput, '[', { altKey: true, code: 'BracketLeft' });
    expect(prevEcnInput.value).toBe('Alt+[');

    const nextEcnInput = /** @type {HTMLInputElement} */ (document.querySelector('#cfgCanvasControlsBody [data-ckey="reviewNextEcnKey"]'));
    dispatchKey(nextEcnInput, ']', { altKey: true, code: 'BracketRight' });
    expect(nextEcnInput.value).toBe('Alt+]');

    const rulerInput = /** @type {HTMLInputElement} */ (document.querySelector('#cfgCanvasControlsBody [data-ckey="reviewRulerKey"]'));
    dispatchKey(rulerInput, 'm', { altKey: true, code: 'KeyM' });
    expect(rulerInput.value).toBe('Alt+M');

    await mod.saveSettingsDrawer();

    // #edsShortcutsDialog reflects all remapped modifier chords immediately after save (not disabled even though single-char is off)
    expect(document.querySelector('#edsShortcutsDialog [data-shortcut-key="fitKey"]')?.textContent).toBe('Alt+K');
    expect(document.querySelector('#edsShortcutsDialog [data-shortcut-key="probeKey"]')?.textContent).toBe('Ctrl+Shift+M');
    expect(document.querySelector('#edsShortcutsDialog [data-shortcut-key="helpToggleKey"]')?.textContent).toBe('Alt+H');
    expect(document.querySelector('#edsShortcutsDialog [data-shortcut-key="reviewPrevEcnKey"]')?.textContent).toBe('Alt+[');
    expect(document.querySelector('#edsShortcutsDialog [data-shortcut-key="reviewNextEcnKey"]')?.textContent).toBe('Alt+]');
    expect(document.querySelector('#edsShortcutsDialog [data-shortcut-key="reviewRulerKey"]')?.textContent).toBe('Alt+M');

    // Help toggle: Alt+H opens/closes, unmodified '?' does nothing
    dispatchKey(document.body, '?', { shiftKey: true });
    expect(mod.isShortcutsDialogOpen()).toBe(false);
    dispatchKey(document.body, 'h', { altKey: true, code: 'KeyH' });
    expect(mod.isShortcutsDialogOpen()).toBe(true);
    dispatchKey(byId('edsShortcutsDialog'), 'h', { altKey: true, code: 'KeyH' });
    expect(mod.isShortcutsDialogOpen()).toBe(false);

    // Canvas: Alt+K triggers fit_view, Ctrl+Shift+M triggers toggle_probe, old 'k'/'m' do nothing
    const canvas = setupVisibleCanvas();
    const engine = mod.PcbCanvasEngine.create({ width: 400, height: 300 });
    engine.setScene(makeBoardScene(), { fit: true });
    const fitSpy = vi.spyOn(engine, 'fitToBoard');
    const actions = [];
    const unbindCanvas = engine.bindInteractions(canvas, { onAction: (a) => actions.push(a) });

    dispatchKey(document.body, 'k');
    dispatchKey(document.body, 'm');
    expect(fitSpy).not.toHaveBeenCalled();
    expect(actions).toEqual([]);

    dispatchKey(document.body, 'k', { altKey: true, code: 'KeyK' });
    dispatchKey(document.body, 'M', { ctrlKey: true, shiftKey: true, code: 'KeyM' });
    expect(fitSpy).toHaveBeenCalledTimes(1);
    expect(actions).toEqual(['toggle_probe']);
    expect(engine.isProbeMode()).toBe(true);

    // Review: Alt+M toggles ruler, Alt+] / Alt+[ step ECN, old 'm'/'['/']' do nothing
    const diff = makeReviewDiff();
    setupReviewDiffState(mod, diff);

    const rulerBtn = /** @type {HTMLButtonElement | null} */ (document.querySelector('#wsRevRuler'));
    expect(rulerBtn).toBeTruthy();
    dispatchKey(document.body, 'm');
    expect(rulerBtn?.classList.contains('active')).toBe(false);
    dispatchKey(document.body, 'm', { altKey: true, code: 'KeyM' });
    expect(rulerBtn?.classList.contains('active')).toBe(true);
    dispatchKey(document.body, 'm', { altKey: true, code: 'KeyM' });
    expect(rulerBtn?.classList.contains('active')).toBe(false);

    // ECN stepping with Alt+] and Alt+[
    dispatchKey(document.body, ']', { altKey: true, code: 'BracketRight' });
    const selectedAfterNext = document.querySelector('tr[data-ecn-id].selected');
    expect(selectedAfterNext?.getAttribute('data-ecn-id')).toBe('ECN-001');
    dispatchKey(document.body, ']', { altKey: true, code: 'BracketRight' });
    expect(document.querySelector('tr[data-ecn-id].selected')?.getAttribute('data-ecn-id')).toBe('ECN-002');
    dispatchKey(document.body, '[', { altKey: true, code: 'BracketLeft' });
    expect(document.querySelector('tr[data-ecn-id].selected')?.getAttribute('data-ecn-id')).toBe('ECN-001');

    // Editable elements suppress remapped shortcuts completely (zero duplicate/spurious firing)
    fitSpy.mockClear();
    actions.length = 0;
    const input = document.createElement('input');
    const textarea = document.createElement('textarea');
    const select = document.createElement('select');
    const editable = document.createElement('div');
    editable.setAttribute('contenteditable', 'true');
    Object.defineProperty(editable, 'isContentEditable', { value: true });
    document.body.append(input, textarea, select, editable);

    for (const field of [input, textarea, select, editable]) {
      field.focus?.();
      dispatchKey(field, 'k', { altKey: true, code: 'KeyK' });
      dispatchKey(field, 'M', { ctrlKey: true, shiftKey: true, code: 'KeyM' });
      dispatchKey(field, 'h', { altKey: true, code: 'KeyH' });
      dispatchKey(field, 'm', { altKey: true, code: 'KeyM' });
      expect(fitSpy).not.toHaveBeenCalled();
      expect(actions).toEqual([]);
      expect(mod.isShortcutsDialogOpen()).toBe(false);
      expect(rulerBtn?.classList.contains('active')).toBe(false);
    }

    unbindCanvas();
  });
});
