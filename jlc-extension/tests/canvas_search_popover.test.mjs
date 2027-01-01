import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import {
  EDS,
  PcbCanvasEngine,
  getPcbCanvasEngine,
  getPhysicsSearchController,
  clearPhysicsSearchHighlight,
  state,
} from 'panel:canvas-search';

function makeMultiLayerScene() {
  return {
    bbox_mm: [0, 0, 100, 80],
    layers: [
      { name: 'TopLayer', layer_id: 1 },
      { name: 'Inner2', layer_id: 2 },
      { name: 'BottomLayer', layer_id: 3 },
    ],
    outline: {
      exterior: [[0, 0], [100, 0], [100, 80], [0, 80]],
      cutouts: [],
    },
    components: [
      { ref: 'U12', layer: 'TopLayer', x: 50, y: 40, w: 8, h: 6, angle: 0 },
      { ref: 'U120', layer: 'TopLayer', x: 80, y: 20, w: 4, h: 4, angle: 0 },
      { ref: 'C12', layer: 'BottomLayer', x: 42, y: 40, w: 2, h: 1.2, angle: 0 },
      { ref: 'R1', layer: 'TopLayer', x: 10, y: 10, w: 1.6, h: 0.8, angle: 0 },
    ],
    pads: [
      { ref: 'U12', net: 'U12_VIN', layer: 'TopLayer', x: 47, y: 42, w: 1, h: 1 },
      { ref: 'U12', net: 'U12_SW', layer: 'TopLayer', x: 53, y: 38, w: 1, h: 1 },
      { ref: 'C12', net: 'U12_VIN', layer: 'BottomLayer', x: 42, y: 40, w: 0.8, h: 0.8 },
      { ref: 'R1', net: 'GND', layer: 'TopLayer', x: 2, y: 2, w: 0.8, h: 0.8 },
      { ref: 'U120', net: 'GND', layer: 'BottomLayer', x: 98, y: 78, w: 0.8, h: 0.8 },
    ],
    traces: [
      { net: 'U12_VIN', layer: 'Inner2', x1: 42, y1: 40, x2: 52, y2: 44, w: 0.5 },
    ],
    pours: [
      { net: 'GND', layer: 'Inner2', bbox: [0, 0, 100, 80] },
    ],
    vias: [
      { net: 'U12_VIN', x: 45, y: 41, r: 0.3, start_layer: 'TopLayer', end_layer: 'BottomLayer' },
    ],
  };
}

function makeVisibleCanvas() {
  const canvas = document.createElement('canvas');
  canvas.width = 640;
  canvas.height = 480;
  canvas.getBoundingClientRect = () => ({
    left: 0, top: 0, right: 640, bottom: 480, width: 640, height: 480, x: 0, y: 0, toJSON: () => ({}),
  });
  Object.defineProperty(canvas, 'offsetParent', {
    value: document.body,
    configurable: true,
  });
  document.body.appendChild(canvas);
  return canvas;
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

describe('PcbCanvasEngine.searchTargets', () => {
  test('ranks exact > prefix > word-boundary > substring for refdes and nets', () => {
    const engine = PcbCanvasEngine.create();
    engine.setScene(makeMultiLayerScene());

    const matches = engine.searchTargets('u12');
    expect(matches.map((m) => `${m.kind}:${m.name}`)).toEqual([
      'component:U12',
      'component:U120',
      'net:U12_SW',
      'net:U12_VIN',
    ]);

    const subMatches = engine.searchTargets('12');
    expect(subMatches.map((m) => m.name)).toContain('C12');
    expect(subMatches.map((m) => m.name)).toContain('U12');

    const netMatches = engine.searchTargets('vin');
    expect(netMatches).toHaveLength(1);
    expect(netMatches[0].kind).toBe('net');
    expect(netMatches[0].name).toBe('U12_VIN');
  });

  test('computes multi-layer bbox center, layers, pad count, and clamps whole-board net span', () => {
    const engine = PcbCanvasEngine.create();
    engine.setScene(makeMultiLayerScene());

    const vin = engine.searchTargets('U12_VIN')[0];
    expect(vin.kind).toBe('net');
    expect(vin.layers).toEqual(['TopLayer', 'Inner2', 'BottomLayer']);
    expect(vin.padCount).toBe(2);
    expect(vin.xMm).toBeGreaterThan(40);
    expect(vin.xMm).toBeLessThan(55);
    expect(vin.spanMm).toBeGreaterThanOrEqual(8);

    const gnd = engine.searchTargets('GND')[0];
    expect(gnd.kind).toBe('net');
    // Board is 100x80mm -> boardSpan=100, maxFrameSpan=115mm so board-wide nets frame cleanly
    expect(gnd.spanMm).toBeCloseTo(115, 2);
    expect(gnd.xMm).toBeCloseTo(50, 1);
    expect(gnd.yMm).toBeCloseTo(40, 1);
  });

  test('returns empty list for unloaded or gridOnly scenes', () => {
    const engine = PcbCanvasEngine.create();
    expect(engine.searchTargets('U12')).toEqual([]);

    engine.setScene({ gridOnly: true, key: 'grid-1' });
    expect(engine.searchTargets('U12')).toEqual([]);
  });
});

describe('EDS.CanvasSearch popover widget', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
    EDS.CanvasSearch.closeAll();
  });

  afterEach(() => {
    EDS.CanvasSearch.closeAll();
    clearPhysicsSearchHighlight();
    document.body.innerHTML = '';
    vi.restoreAllMocks();
  });

  test('filters results, supports arrow navigation, Enter zoom, and Escape close', () => {
    const engine = PcbCanvasEngine.create();
    engine.setScene(makeMultiLayerScene());
    const trigger = document.createElement('button');
    trigger.id = 'btnTestSearch';
    trigger.textContent = '查找';
    document.body.appendChild(trigger);

    const onSelect = vi.fn();
    const ctrl = EDS.CanvasSearch.create({
      id: 'unitTestSearch',
      getTrigger: () => trigger,
      getEngine: () => engine,
      onSelect,
    });

    ctrl.open();
    expect(ctrl.isOpen()).toBe(true);
    expect(trigger.classList.contains('is-active')).toBe(true);
    expect(trigger.getAttribute('aria-expanded')).toBe('true');

    const pop = document.getElementById('unitTestSearchPopover');
    expect(pop).not.toBeNull();
    expect(pop.hidden).toBe(false);

    const input = /** @type {HTMLInputElement} */ (pop.querySelector('.canvas-search-input'));
    input.value = 'U12';
    input.dispatchEvent(new window.Event('input', { bubbles: true }));

    const rows = pop.querySelectorAll('.canvas-search-row');
    expect(rows.length).toBe(4);
    expect(rows[0].classList.contains('is-active')).toBe(true);

    // Move down to U120, then U12_SW, then press Enter
    dispatchKey(input, 'ArrowDown');
    expect(pop.querySelectorAll('.canvas-search-row')[1].classList.contains('is-active')).toBe(true);
    dispatchKey(input, 'ArrowDown');
    expect(pop.querySelectorAll('.canvas-search-row')[2].classList.contains('is-active')).toBe(true);
    dispatchKey(input, 'Enter');

    expect(onSelect).toHaveBeenCalledTimes(1);
    expect(onSelect.mock.calls[0][0].name).toBe('U12_SW');
    expect(ctrl.isOpen()).toBe(false);
    expect(pop.hidden).toBe(true);

    // Reopen and close with Escape
    ctrl.open();
    expect(ctrl.isOpen()).toBe(true);
    dispatchKey(input, 'Escape');
    expect(ctrl.isOpen()).toBe(false);
    expect(trigger.getAttribute('aria-expanded')).toBe('false');

    ctrl.destroy();
  });

  test('shows clear empty states for unloaded scene and zero matches without moving camera', () => {
    const engine = PcbCanvasEngine.create();
    const initialCam = { ...engine.cam };
    const onSelect = vi.fn();

    const ctrl = EDS.CanvasSearch.create({
      id: 'emptyTestSearch',
      getEngine: () => engine,
      onSelect,
    });

    ctrl.open();
    const pop = document.getElementById('emptyTestSearchPopover');
    expect(pop.querySelector('.canvas-search-empty')?.textContent).toContain('尚未加载板卡几何数据');

    const input = /** @type {HTMLInputElement} */ (pop.querySelector('.canvas-search-input'));
    dispatchKey(input, 'Enter');
    expect(onSelect).not.toHaveBeenCalled();
    expect(engine.cam.offsetX).toBe(initialCam.offsetX);

    // Now load a scene and query a non-existent designator
    engine.setScene(makeMultiLayerScene());
    const afterLoadCam = { ...engine.cam };
    input.value = 'NONEXISTENT_999';
    input.dispatchEvent(new window.Event('input', { bubbles: true }));
    expect(pop.querySelector('.canvas-search-empty')?.textContent).toContain('NONEXISTENT_999');

    dispatchKey(input, 'Enter');
    expect(onSelect).not.toHaveBeenCalled();
    expect(engine.cam.offsetX).toBe(afterLoadCam.offsetX);
    expect(engine.cam.scale).toBe(afterLoadCam.scale);

    ctrl.destroy();
  });

  test('DC IR physics search controller zooms and highlights selected component', () => {
    const scheduleSpy = vi.fn();
    vi.stubGlobal('scheduleHeatmapRender', scheduleSpy);
    const engine = getPcbCanvasEngine();
    engine.setScene(makeMultiLayerScene());
    state.boardToken = 'tok-search-1';

    const btn = document.createElement('button');
    btn.id = 'btnCanvasSearch';
    document.body.appendChild(btn);

    const focusSpy = vi.spyOn(engine, 'focusPoint');
    const hlSpy = vi.spyOn(engine, 'setHighlights');

    const ctrl = getPhysicsSearchController();
    expect(ctrl).not.toBeNull();
    ctrl.open();

    const pop = document.getElementById('phyCanvasSearchPopover');
    const input = /** @type {HTMLInputElement} */ (pop.querySelector('.canvas-search-input'));
    input.value = 'U12';
    input.dispatchEvent(new window.Event('input', { bubbles: true }));
    dispatchKey(input, 'Enter');

    expect(focusSpy).toHaveBeenCalledTimes(1);
    expect(hlSpy).toHaveBeenCalled();
    expect(scheduleSpy).toHaveBeenCalledTimes(1);
    const hl = engine.getHighlights();
    expect(hl.components.some((c) => c.ref === 'U12')).toBe(true);
  });
});

describe('Ctrl+F shortcut integration & editable-target guard', () => {
  afterEach(() => {
    document.body.innerHTML = '';
    vi.restoreAllMocks();
  });

  test('registers Ctrl+F in WORKBENCH_FIXED_CHORDS without self-conflict on searchKey', () => {
    expect(EDS.Shortcuts.WORKBENCH_FIXED_CHORDS.has('Ctrl+F')).toBe(true);
    const defaultConflicts = EDS.Shortcuts.findConflicts({
      fitKey: 'k',
      probeKey: 'm',
      searchKey: 'Ctrl+F',
      clearKey: 'Escape',
      helpToggleKey: '?',
      reviewPrevEcnKey: '[',
      reviewNextEcnKey: ']',
      reviewRulerKey: 'm',
    });
    expect(defaultConflicts).toEqual([]);

    const clash = EDS.Shortcuts.findConflicts({ fitKey: 'Ctrl+F' });
    expect(clash.some((w) => w.kind === 'builtin' && w.chord === 'Ctrl+F')).toBe(true);
  });

  test('Ctrl+F dispatches open_search and prevents default on visible canvas, but yields inside editable inputs and modals', () => {
    const engine = PcbCanvasEngine.create();
    const canvas = makeVisibleCanvas();
    const onAction = vi.fn();
    const unbind = engine.bindInteractions(canvas, { onAction });

    // Even before a scene is loaded, Ctrl+F on a visible physics canvas opens search (for empty state)
    const ev1 = dispatchKey(window, 'f', { ctrlKey: true });
    expect(ev1.defaultPrevented).toBe(true);
    expect(onAction).toHaveBeenCalledWith('open_search', expect.any(Object));

    onAction.mockClear();

    // Inside an editable input, Ctrl+F must NOT be intercepted
    const input = document.createElement('input');
    document.body.appendChild(input);
    input.focus();
    const ev2 = dispatchKey(input, 'f', { ctrlKey: true });
    expect(ev2.defaultPrevented).toBe(false);
    expect(onAction).not.toHaveBeenCalled();

    // Blur input, open a rules modal backdrop -> Ctrl+F must NOT be intercepted
    input.blur();
    const modal = document.createElement('div');
    modal.className = 'jlc-rules-backdrop open';
    document.body.appendChild(modal);
    const ev3 = dispatchKey(window, 'f', { ctrlKey: true });
    expect(ev3.defaultPrevented).toBe(false);
    expect(onAction).not.toHaveBeenCalled();

    unbind();
  });
});
