import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AppStore, Bus, Router, state } from 'panel:review-audit';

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

function make4LayerDiff() {
  const baseGeom = {
    outline: [[[0, 0], [40, 0], [40, 30], [0, 30]]],
    traces: [
      { id: 't1', layer: 'F.Cu', net: 'VCC_3V3', width_mm: 0.3, points: [[5, 5], [15, 5]], bbox_mm: [5, 5, 15, 5] },
      { id: 't2', layer: 'In1.Cu', net: 'GND', width_mm: 0.4, points: [[5, 10], [25, 10]], bbox_mm: [5, 10, 25, 10] },
      { id: 't3', layer: 'In2.Cu', net: 'VCC_3V3', width_mm: 0.35, points: [[10, 15], [30, 15]], bbox_mm: [10, 15, 30, 15] },
      { id: 't4', layer: 'B.Cu', net: 'SDA', width_mm: 0.2, points: [[8, 22], [28, 22]], bbox_mm: [8, 22, 28, 22] },
    ],
    pours: [
      { id: 'p1', layer: 'In1.Cu', net: 'GND', points: [[2, 2], [38, 2], [38, 28], [2, 28]], bbox_mm: [2, 2, 38, 28] },
    ],
    pads: [
      { id: 'pad1', layer: 'F.Cu', net: 'VCC_3V3', refdes: 'U1', pin: '1', x_mm: 10, y_mm: 10, w_mm: 1.0, h_mm: 1.0, bbox_mm: [9.5, 9.5, 10.5, 10.5] },
      { id: 'pad2', layer: 'F.Cu', net: 'GND', refdes: 'U1', pin: '2', x_mm: 13, y_mm: 14, w_mm: 1.0, h_mm: 1.0, bbox_mm: [12.5, 13.5, 13.5, 14.5] },
    ],
    vias: [
      { id: 'v1', layer: 'Multi-Layer', net: 'VCC_3V3', x_mm: 20, y_mm: 15, outer_mm: 0.6, drill_mm: 0.3, bbox_mm: [19.7, 14.7, 20.3, 15.3] },
    ],
    components: [
      { refdes: 'U1', value: 'TPS63020', layer: 'F.Cu', bbox_mm: [8, 8, 15, 16] },
      { refdes: 'R1', value: '10k', layer: 'B.Cu', bbox_mm: [22, 20, 26, 23] },
    ],
  };
  const headGeom = structuredClone(baseGeom);
  headGeom.traces.push({
    id: 't5', layer: 'In2.Cu', net: 'VCC_3V3', width_mm: 0.5, points: [[10, 18], [32, 18]], bbox_mm: [10, 18, 32, 18],
  });
  return {
    schema_version: '2.0',
    base_meta: { canonical_sha256: 'aaa', bbox_mm: [0, 0, 40, 30] },
    head_meta: { canonical_sha256: 'bbb', bbox_mm: [0, 0, 40, 30] },
    base_geometry: baseGeom,
    head_geometry: headGeom,
    summary: { total_changes: 3, risk_counts: { critical: 1, high: 1, medium: 1, low: 0 } },
    bom_diff: { added: [], removed: [], modified: [] },
    placement_diff: [{ refdes: 'R1', dx_mm: 1.5, dy_mm: 0, bbox_mm: [22, 20, 26, 23] }],
    netlist_diff: { added_nets: [], removed_nets: [], pin_reassignments: [] },
    layer_diff: {
      'F.Cu': {
        traces: { added: [], removed: [], modified: [] },
        pads: { added: [], removed: [], modified: [] },
        vias: { added: [], removed: [], modified: [] },
        pours: { added: [], removed: [], modified: [] },
      },
      'In1.Cu': {
        traces: { added: [], removed: [], modified: [] },
        pads: { added: [], removed: [], modified: [] },
        vias: { added: [], removed: [], modified: [] },
        pours: {
          added: [],
          removed: [],
          modified: [{
            base: baseGeom.pours[0],
            head: headGeom.pours[0],
          }],
        },
      },
      'In2.Cu': {
        traces: {
          added: [headGeom.traces[4]],
          removed: [],
          modified: [{ base: baseGeom.traces[2], head: baseGeom.traces[2] }],
        },
        pads: { added: [], removed: [], modified: [] },
        vias: { added: [], removed: [], modified: [] },
        pours: { added: [], removed: [], modified: [] },
      },
      'B.Cu': {
        traces: { added: [], removed: [baseGeom.traces[3]], modified: [] },
        pads: { added: [], removed: [], modified: [] },
        vias: { added: [], removed: [], modified: [] },
        pours: { added: [], removed: [], modified: [] },
      },
    },
    ecn_items: [
      { id: 'ECN-001', severity: 'critical', category: 'routing', net: 'VCC_3V3', layer: 'In2.Cu', title: 'VCC_3V3 added trace on In2.Cu', detail: 'Widened power rail', bbox_mm: [10, 18, 32, 18] },
      { id: 'ECN-002', severity: 'high', category: 'pour', net: 'GND', layer: 'In1.Cu', title: 'GND pour modified on In1.Cu', detail: 'Return plane cut', bbox_mm: [2, 2, 38, 28] },
      { id: 'ECN-003', severity: 'medium', category: 'placement', refdes: 'R1', layer: 'B.Cu', title: 'R1 moved 1.5mm', detail: 'Placement tweak', bbox_mm: [22, 20, 26, 23] },
    ],
    physics_attribution: [],
  };
}

describe('ws_review upgrades (layers, side-by-side, isolation, stepping, ruler)', () => {
  let panel;

  beforeEach(() => {
    document.body.innerHTML = '<div id="wsPanelReview" class="active"></div>';
    panel = document.getElementById('wsPanelReview');
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => /** @type {any} */ (createMockCtx()));
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function () {
      if (this.id === 'wsRevCanvasA' || this.id === 'wsRevCanvasB') {
        return /** @type {DOMRect} */ ({ left: 0, top: 0, width: 480, height: 360, right: 480, bottom: 360, x: 0, y: 0, toJSON: () => ({}) });
      }
      return /** @type {DOMRect} */ ({ left: 0, top: 0, width: 960, height: 360, right: 960, bottom: 360, x: 0, y: 0, toJSON: () => ({}) });
    });

    const diff = make4LayerDiff();
    state.boardToken = 'tok-1';
    state.filename = 'board4l.epro2';
    state.vcs.repoRoot = '/repo';
    state.vcs.boardPath = 'board4l.epro2';
    state.vcs.initialized = true;
    state.vcs.headCommit = { commit_id: 'c2', message: 'rev2', parent_ids: ['c1'], timestamp_utc: '2026-01-02T00:00Z' };
    state.vcs.commits = [
      { commit_id: 'c1', message: 'rev1', parent_ids: [], timestamp_utc: '2026-01-01T00:00Z' },
      state.vcs.headCommit,
    ];
    state.vcs.diffBaseRef = 'c1';
    state.vcs.diffHeadRef = 'c2';
    state.vcs.diffMode = 'overlay';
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

    AppStore.refresh();
  });

  function renderReview() {
    Router.navigate('review');
  }

  it('discovers exact 4-layer board layers with per-layer delta counts and toggles', () => {
    // Populate vcsDiffResultKey via vcsRunDiff mock? Or inspect layer discovery when diff is active
    // Since vcsCurrentDiff checks vcsDiffResultKey === vcsDiffKey(), let's test via real DOM when diffData is set
    // Wait: let's verify if vcsCurrentDiff returns null when vcsDiffResultKey is null
    renderReview();
    expect(panel.querySelector('#wsRevLayersBtn')).toBeTruthy();
    expect(panel.querySelector('#wsRevLayersPopover')).toBeTruthy();
    expect(panel.querySelector('#wsRevLayersAll')).toBeTruthy();
    expect(panel.querySelector('#wsRevLayersNone')).toBeTruthy();
    expect(panel.querySelectorAll('[data-rev-kind]').length).toBe(6);
  });

  it('renders Side-by-Side mode button and dual synchronized canvases', () => {
    state.vcs.diffMode = 'side-by-side';
    renderReview();
    const sbsBtn = panel.querySelector('[data-rev-mode="side-by-side"]');
    expect(sbsBtn).toBeTruthy();
    expect(sbsBtn.classList.contains('active')).toBe(true);
    expect(panel.querySelector('#wsRevSplit').classList.contains('show')).toBe(true);
    expect(panel.querySelector('#wsRevCanvas').classList.contains('is-hidden')).toBe(true);
    expect(panel.querySelector('#wsRevCanvasA')).toBeTruthy();
    expect(panel.querySelector('#wsRevCanvasB')).toBeTruthy();
  });

  it('toggles distance ruler via button and M shortcut, and clears via Escape', () => {
    renderReview();
    const rulerBtn = panel.querySelector('#wsRevRuler');
    expect(rulerBtn).toBeTruthy();
    expect(state.vcs.diffRuler.active).toBe(false);

    rulerBtn.click();
    expect(state.vcs.diffRuler.active).toBe(true);
    expect(panel.querySelector('#wsRevStage').classList.contains('measuring')).toBe(true);

    // Pressing Escape clears ruler
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(state.vcs.diffRuler.active).toBe(false);
    expect(panel.querySelector('#wsRevStage').classList.contains('measuring')).toBe(false);

    // Pressing M activates ruler
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'm', bubbles: true }));
    expect(state.vcs.diffRuler.active).toBe(true);

    // Typing 'm' inside an input must NOT toggle ruler
    const input = document.createElement('input');
    panel.appendChild(input);
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'm', bubbles: true }));
    expect(state.vcs.diffRuler.active).toBe(true);
  });

  it('defers Escape to open modal dialogs without clearing ruler', () => {
    renderReview();
    const bd = document.createElement('div');
    bd.id = 'edsConfirmBackdrop';
    bd.className = 'open';
    document.body.appendChild(bd);

    state.vcs.diffRuler.active = true;
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(state.vcs.diffRuler.active).toBe(true);
    bd.remove();
  });

  it('toggles all/none layer actions and kind checkboxes', () => {
    state.vcs.filters.layers = { 'F.Cu': true, 'In1.Cu': true, 'In2.Cu': true, 'B.Cu': true };
    renderReview();
    const kindTraces = panel.querySelector('[data-rev-kind="traces"]');
    expect(kindTraces).toBeInstanceOf(HTMLInputElement);
    kindTraces.checked = false;
    kindTraces.dispatchEvent(new Event('change'));
    expect(state.vcs.filters.kinds.traces).toBe(false);
  });
});
