import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppStore, Bus, Router, mocks, state } from 'panel:review-audit';

function createMockCtx() {
  return {
    save: vi.fn(),
    restore: vi.fn(),
    setTransform: vi.fn(),
    clearRect: vi.fn(),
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
    drawImage: vi.fn(),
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

function makeReviewDiff(tag = 'v1') {
  const baseGeom = {
    outline: [[[0, 0], [40, 0], [40, 30], [0, 30]]],
    traces: [
      { id: 't1', layer: 'F.Cu', net: 'VCC_3V3', width_mm: 0.3, points: [[5, 5], [15, 5]], bbox_mm: [5, 5, 15, 5] },
    ],
    pours: [],
    pads: [
      { id: 'pad1', layer: 'F.Cu', net: 'VCC_3V3', refdes: 'U1', pin: '1', x_mm: 10, y_mm: 10, w_mm: 1.0, h_mm: 1.0, bbox_mm: [9.5, 9.5, 10.5, 10.5] },
    ],
    vias: [],
    components: [
      { refdes: 'U1', value: 'TPS63020', layer: 'F.Cu', bbox_mm: [8, 8, 15, 16] },
      { refdes: 'R1', value: '10k', layer: 'B.Cu', bbox_mm: [22, 20, 26, 23] },
    ],
  };
  const headGeom = structuredClone(baseGeom);
  return {
    schema_version: '2.0',
    base_meta: { canonical_sha256: 'base-' + tag, bbox_mm: [0, 0, 40, 30] },
    head_meta: { canonical_sha256: 'head-' + tag, bbox_mm: [0, 0, 40, 30] },
    base_geometry: baseGeom,
    head_geometry: headGeom,
    summary: { total_changes: 2, risk_counts: { critical: 1, high: 0, medium: 1, low: 0 } },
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
    },
    ecn_items: [
      {
        id: 'ECN-001',
        severity: 'critical',
        category: 'routing',
        net: 'VCC_3V3',
        layer: 'F.Cu',
        title: 'VCC_3V3 trace widened (' + tag + ')',
        detail: 'Widened power rail',
        bbox_mm: [10, 10, 20, 15],
      },
      {
        id: 'ECN-002',
        severity: 'medium',
        category: 'placement',
        refdes: 'R1',
        layer: 'B.Cu',
        title: 'R1 moved 1.5mm (' + tag + ')',
        detail: 'Placement tweak',
        bbox_mm: [22, 20, 26, 23],
      },
    ],
    physics_attribution: [],
  };
}

describe('ws_review silent viewport patches & inspector input preservation', () => {
  let panel;
  let inspectorBody;
  let rafQueue;
  let nextRafId;

  function flushRafs(maxPasses = 8) {
    for (let pass = 0; pass < maxPasses && rafQueue.length > 0; pass++) {
      const batch = rafQueue.splice(0, rafQueue.length);
      for (const item of batch) {
        if (!item.cancelled) item.cb(16 * (pass + 1));
      }
    }
  }

  beforeEach(() => {
    rafQueue = [];
    nextRafId = 1;
    vi.spyOn(globalThis, 'requestAnimationFrame').mockImplementation((cb) => {
      const id = nextRafId++;
      rafQueue.push({ id, cb, cancelled: false });
      return id;
    });
    vi.spyOn(globalThis, 'cancelAnimationFrame').mockImplementation((id) => {
      const found = rafQueue.find((x) => x.id === id);
      if (found) found.cancelled = true;
    });

    document.body.innerHTML =
      '<div id="edsInspectorTitle">检查器</div>' +
      '<div id="edsInspectorBody"></div>' +
      '<div id="wsPanelReview" class="active"></div>';
    panel = document.getElementById('wsPanelReview');
    inspectorBody = document.getElementById('edsInspectorBody');

    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => /** @type {any} */ (createMockCtx()));
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function () {
      return /** @type {DOMRect} */ ({
        left: 0,
        top: 0,
        width: 800,
        height: 400,
        right: 800,
        bottom: 400,
        x: 0,
        y: 0,
        toJSON: () => ({}),
      });
    });

    const diff = makeReviewDiff('v1');
    mocks.vcsCurrentDiff = () => state.vcs.diffData;
    state.boardToken = 'tok-review-vp';
    state.filename = 'board.epro2';
    state.vcs.repoRoot = '/repo';
    state.vcs.boardPath = 'board.epro2';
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
    state.vcs.diffCam = { scale: 10, ox: 20, oy: 20 };
    state.vcs.diffFocusBox = [10, 10, 20, 15];
    state.vcs.diffTargetCam = null;
    state.vcs.diffCursorWorld = null;
    state.vcs.ecnSevFilter = 'all';
    state.vcs.reviewData = {
      pins: [
        {
          pin_id: 'pin-1',
          author: 'alice',
          x_mm: 12,
          y_mm: 12,
          body: 'Initial note',
          status: 'open',
          ecn_id: 'ECN-001',
          replies: [],
        },
      ],
      ecn_statuses: { 'ECN-001': { status: 'pending' } },
      checklist: [],
      signoffs: [],
    };
    state.vcs.filters = {
      layers: {},
      kinds: { traces: true, pours: true, vias: true, pads: true, components: true, outline: true },
    };
    state.vcs.diffIsolation = { active: false, source: 'none' };
    state.vcs.diffRuler = { active: false, p1: null, p2: null, snapPoint: null };
    AppStore.selection = null;
    AppStore._refreshQueued = false;

    Router.navigate('review');
    flushRafs();
  });

  afterEach(() => {
    try {
      Router.navigate('physics');
    } catch (_e) {
      // ignore teardown errors
    }
    vi.restoreAllMocks();
  });

  it('emits zero global context events during mousemove, pan, wheel, mouseleave, fit_view, and view history while updating readouts', () => {
    const cv = panel.querySelector('#wsRevCanvas');
    const coordEl = panel.querySelector('#wsRevCoord');
    expect(cv).toBeTruthy();
    expect(coordEl).toBeTruthy();

    const contextSpy = vi.fn();
    const unsub = Bus.on('context', contextSpy);
    const renderInspectorSpy = vi.spyOn(Router, 'renderInspector');

    try {
      // 1. Pointer move
      cv.dispatchEvent(new window.MouseEvent('mousemove', { clientX: 120, clientY: 280, bubbles: true }));
      flushRafs();
      expect(state.vcs.diffCursorWorld).toEqual([10, 10]);
      expect(coordEl.textContent).toBe('X 10.00 mm  Y 10.00 mm');

      // 2. Drag pan (left button mousedown -> mousemove -> mouseup)
      cv.dispatchEvent(new window.MouseEvent('mousedown', { button: 0, clientX: 120, clientY: 280, bubbles: true }));
      cv.dispatchEvent(new window.MouseEvent('mousemove', { clientX: 170, clientY: 250, bubbles: true }));
      flushRafs();
      expect(state.vcs.diffCam.ox).toBe(70);
      expect(state.vcs.diffCam.oy).toBe(50);
      cv.dispatchEvent(new window.MouseEvent('mouseup', { button: 0, clientX: 170, clientY: 250, bubbles: true }));
      window.dispatchEvent(new window.MouseEvent('mouseup', { button: 0, clientX: 170, clientY: 250 }));
      flushRafs();

      // 3. Wheel zoom
      const prevScale = state.vcs.diffCam.scale;
      cv.dispatchEvent(new window.WheelEvent('wheel', { clientX: 200, clientY: 200, deltaY: -120, bubbles: true, cancelable: true }));
      flushRafs();
      expect(state.vcs.diffCam.scale).toBeGreaterThan(prevScale);
      expect(state.vcs.diffTargetCam).toBeNull();

      // 4. Middle-click fit_view
      cv.dispatchEvent(new window.MouseEvent('mousedown', { button: 1, clientX: 200, clientY: 200, bubbles: true }));
      cv.dispatchEvent(new window.MouseEvent('mouseup', { button: 1, clientX: 200, clientY: 200, bubbles: true }));
      window.dispatchEvent(new window.MouseEvent('mouseup', { button: 1, clientX: 200, clientY: 200 }));
      expect(state.vcs.diffFocusBox).toBeNull();
      expect(state.vcs.diffTargetCam).toBeTruthy();

      // 5. Side-button view history back & forward
      cv.dispatchEvent(new window.MouseEvent('mousedown', { button: 3, clientX: 200, clientY: 200, bubbles: true }));
      cv.dispatchEvent(new window.MouseEvent('mouseup', { button: 3, clientX: 200, clientY: 200, bubbles: true }));
      window.dispatchEvent(new window.MouseEvent('mouseup', { button: 3, clientX: 200, clientY: 200 }));
      cv.dispatchEvent(new window.MouseEvent('mousedown', { button: 4, clientX: 200, clientY: 200, bubbles: true }));
      cv.dispatchEvent(new window.MouseEvent('mouseup', { button: 4, clientX: 200, clientY: 200, bubbles: true }));
      window.dispatchEvent(new window.MouseEvent('mouseup', { button: 4, clientX: 200, clientY: 200 }));

      // 6. Mouse leave (with ruler active to verify direct ruler status update)
      state.vcs.diffRuler = { active: true, p1: { x: 0, y: 0 }, p2: null, snapPoint: { x: 10, y: 10 } };
      cv.dispatchEvent(new window.MouseEvent('mouseleave', { bubbles: true }));
      flushRafs();
      expect(state.vcs.diffCursorWorld).toBeNull();
      expect(state.vcs.diffRuler.snapPoint).toBeNull();
      expect(panel.querySelector('#wsRevMeasure').textContent).toContain('起点 (0.00, 0.00) mm');

      expect(contextSpy).toHaveBeenCalledTimes(0);
      expect(renderInspectorSpy).toHaveBeenCalledTimes(0);
    } finally {
      unsub();
    }
  });

  it('preserves #wsRevInsCommentInput value, focus, and scrollTop across viewport actions and unchanged context refreshes', () => {
    const contextSpy = vi.fn();
    const unsubContext = Bus.on('context', contextSpy);
    const unsubSelect = Bus.on('select', () => Router.renderInspector());

    try {
      // Select ECN-001 via ECN row button -> renders inspector once, no queued context event
      const rowBtn = panel.querySelector('tr[data-ecn-id="ECN-001"] button');
      expect(rowBtn).toBeTruthy();
      rowBtn.click();
      flushRafs();
      expect(contextSpy).toHaveBeenCalledTimes(0);
      expect(state.vcs.diffFocusBox).toEqual([10, 10, 20, 15]);

      const inputBefore = /** @type {HTMLInputElement | null} */ (inspectorBody.querySelector('#wsRevInsCommentInput'));
      expect(inputBefore).toBeTruthy();
      inputBefore.value = 'Draft comment: check thermal via';
      inputBefore.focus();
      inspectorBody.scrollTop = 64;

      // Hover, pan, zoom, and click btnInsRevFocus
      const cv = panel.querySelector('#wsRevCanvas');
      cv.dispatchEvent(new window.MouseEvent('mousemove', { clientX: 150, clientY: 220, bubbles: true }));
      cv.dispatchEvent(new window.WheelEvent('wheel', { clientX: 150, clientY: 220, deltaY: -100, bubbles: true, cancelable: true }));
      const btnFocus = inspectorBody.querySelector('#btnInsRevFocus');
      expect(btnFocus).toBeTruthy();
      btnFocus.click();
      flushRafs();

      expect(contextSpy).toHaveBeenCalledTimes(0);
      expect(inspectorBody.querySelector('#wsRevInsCommentInput')).toBe(inputBefore);
      expect(inputBefore.value).toBe('Draft comment: check thermal via');
      expect(document.activeElement).toBe(inputBefore);
      expect(inspectorBody.scrollTop).toBe(64);

      // Simulate a background global context refresh while nothing in the review inspector changed
      Router.renderInspector();
      expect(inspectorBody.querySelector('#wsRevInsCommentInput')).toBe(inputBefore);
      expect(inputBefore.value).toBe('Draft comment: check thermal via');
      expect(document.activeElement).toBe(inputBefore);
      expect(inspectorBody.scrollTop).toBe(64);
    } finally {
      unsubContext();
      unsubSelect();
    }
  });

  it('rebuilds the review inspector when selection, review status, comments/pins, or diff data change', () => {
    const unsubSelect = Bus.on('select', () => Router.renderInspector());

    try {
      // Select ECN-001
      panel.querySelector('tr[data-ecn-id="ECN-001"] button').click();
      const firstInput = inspectorBody.querySelector('#wsRevInsCommentInput');
      expect(firstInput).toBeTruthy();
      expect(inspectorBody.textContent).toContain('ECN-001');
      expect(inspectorBody.textContent).toContain('待审');

      // 1. Change ECN review status -> must rebuild immediately
      state.vcs.reviewData.ecn_statuses['ECN-001'] = { status: 'approved' };
      Router.renderInspector();
      const afterStatusInput = inspectorBody.querySelector('#wsRevInsCommentInput');
      expect(afterStatusInput).not.toBe(firstInput);
      expect(inspectorBody.textContent).toContain('已通过');

      // 2. Add a new comment/pin linked to ECN-001 -> must rebuild immediately
      state.vcs.reviewData.pins.push({
        pin_id: 'pin-2',
        author: 'bob',
        x_mm: 15,
        y_mm: 12,
        body: 'Looks good after widening',
        status: 'open',
        ecn_id: 'ECN-001',
        replies: [],
      });
      Router.renderInspector();
      expect(inspectorBody.querySelector('#wsRevInsCommentInput')).not.toBe(afterStatusInput);
      expect(inspectorBody.textContent).toContain('Looks good after widening');

      // 3. Switch to ECN-002 -> must rebuild immediately
      panel.querySelector('tr[data-ecn-id="ECN-002"] button').click();
      expect(inspectorBody.textContent).toContain('ECN-002');
      expect(inspectorBody.textContent).not.toContain('Looks good after widening');

      // 4. Switch to a pin selection -> must rebuild immediately
      AppStore.select({
        ws: 'review',
        kind: 'pin',
        id: 'pin-1',
        item: state.vcs.reviewData.pins[0],
        label: '图钉 #1',
      });
      expect(inspectorBody.textContent).toContain('空间图钉批注 #1');
      const replyInput = /** @type {HTMLInputElement | null} */ (inspectorBody.querySelector('[data-pin-reply-input="pin-1"]'));
      expect(replyInput).toBeTruthy();
      replyInput.value = 'Draft reply';
      Router.renderInspector();
      expect(inspectorBody.querySelector('[data-pin-reply-input="pin-1"]')).toBe(replyInput);
      expect(replyInput.value).toBe('Draft reply');

      // 5. Load new diff data while selecting ECN-002 -> must rebuild immediately
      const diffV2 = makeReviewDiff('v2');
      state.vcs.diffData = diffV2;
      AppStore.select({
        ws: 'review',
        kind: 'ecn',
        id: 'ECN-002',
        item: diffV2.ecn_items[1],
        label: 'ECN-002 · R1',
      });
      expect(inspectorBody.textContent).toContain('R1 moved 1.5mm (v2)');
    } finally {
      unsubSelect();
    }
  });
});
