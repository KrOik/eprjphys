import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AppStore, Router, mocks, state } from 'panel:review-bom-branches';

function createMockCtx() {
  return {
    save: vi.fn(),
    restore: vi.fn(),
    setTransform: vi.fn(),
    fillRect: vi.fn(),
    clearRect: vi.fn(),
    drawImage: vi.fn(),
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

function makeDiffWithSchematic() {
  const geom = {
    outline: [[[0, 0], [80, 0], [80, 50], [0, 50]]],
    traces: [],
    pours: [],
    pads: [],
    vias: [],
    components: [
      { refdes: 'R14', value: '4.7k', layer: 'TopLayer', bbox_mm: [41.5, 17.5, 43.7, 19.3] },
      { refdes: 'U1', value: 'TPS54302', layer: 'TopLayer', bbox_mm: [28.0, 18.0, 32.0, 22.0] },
      { refdes: 'C18', value: '10uF', layer: 'TopLayer', bbox_mm: [44.8, 17.4, 47.2, 19.4] },
    ],
  };
  const schItems = [
    {
      id: 'SCH-001',
      ecn_id: 'ECN-001',
      sheet_name: 'Power_Supply',
      entity: 'R14',
      entity_kind: 'symbol',
      change_kind: 'modified',
      change_type: 'value_modified',
      refdes: 'R14',
      net: null,
      base_value: '10k',
      head_value: '4.7k',
      detail: "Symbol 'R14' on sheet 'Power_Supply' value changed: 10k -> 4.7k.",
      severity: 'medium',
      pcb_match: {
        matched: true,
        target_kind: 'component',
        refdes: 'R14',
        net: '+3V3_BUCK',
        layer: 'TopLayer',
        bbox_mm: [41.5, 17.5, 43.7, 19.3],
        label: 'Matched (R14, Top)',
      },
    },
    {
      id: 'SCH-002',
      ecn_id: 'ECN-002',
      sheet_name: 'Power_Supply',
      entity: 'U1.Pin4',
      entity_kind: 'pin',
      change_kind: 'modified',
      change_type: 'pin_net_reassigned',
      refdes: 'U1',
      pin_number: '4',
      net: '+3V3_BUCK',
      base_value: 'FB_OLD',
      head_value: '+3V3_BUCK',
      detail: "Pin 'U1.Pin4' on sheet 'Power_Supply' net reassigned: FB_OLD -> +3V3_BUCK.",
      severity: 'critical',
      pcb_match: {
        matched: true,
        target_kind: 'component',
        refdes: 'U1',
        net: '+3V3_BUCK',
        layer: 'TopLayer',
        bbox_mm: [30.5, 20.0, 31.5, 21.0],
        label: 'Matched (U1)',
      },
    },
    {
      id: 'SCH-003',
      ecn_id: 'ECN-003',
      sheet_name: 'Power_Supply',
      entity: 'C18',
      entity_kind: 'symbol',
      change_kind: 'added',
      change_type: 'symbol_added',
      refdes: 'C18',
      net: null,
      base_value: null,
      head_value: '10uF 0805',
      detail: "Symbol 'C18' added on sheet 'Power_Supply'.",
      severity: 'medium',
      pcb_match: {
        matched: true,
        target_kind: 'component',
        refdes: 'C18',
        net: null,
        layer: 'TopLayer',
        bbox_mm: [44.8, 17.4, 47.2, 19.4],
        label: 'Matched (C18, Top)',
      },
    },
    {
      id: 'SCH-004',
      ecn_id: 'ECN-004',
      sheet_name: 'MCU_Core',
      entity: 'NET_LABEL',
      entity_kind: 'label',
      change_kind: 'removed',
      change_type: 'label_removed',
      refdes: null,
      net: 'DEBUG_TX',
      base_value: 'DEBUG_TX',
      head_value: null,
      detail: "Net label 'DEBUG_TX' removed from sheet 'MCU_Core'.",
      severity: 'medium',
      pcb_match: {
        matched: false,
        target_kind: null,
        refdes: null,
        net: 'DEBUG_TX',
        layer: null,
        bbox_mm: null,
        label: 'Unplaced',
      },
    },
  ];
  return {
    schema_version: 'eprjphys/vcs-diff/v1',
    base_meta: { canonical_sha256: 'aaa', bbox_mm: [0, 0, 80, 50] },
    head_meta: { canonical_sha256: 'bbb', bbox_mm: [0, 0, 80, 50] },
    base_geometry: geom,
    head_geometry: geom,
    summary: {
      total_changes: 4,
      schematic_changes: 4,
      schematic_added: 1,
      schematic_removed: 1,
      schematic_modified: 2,
      risk_counts: { critical: 1, high: 0, medium: 3, low: 0 },
    },
    bom_diff: { added: [], removed: [], modified: [] },
    placement_diff: [],
    netlist_diff: { added_nets: [], removed_nets: [], pin_reassignments: [] },
    layer_diff: {},
    schematic_diff: {
      available: true,
      status: 'available',
      status_reason: '',
      base_available: true,
      head_available: true,
      sheets: [
        { sheet_name: 'MCU_Core', total_changes: 1, added: 0, removed: 1, modified: 0, items: [schItems[3]] },
        { sheet_name: 'Power_Supply', total_changes: 3, added: 1, removed: 0, modified: 2, items: schItems.slice(0, 3) },
      ],
      items: schItems,
      summary: { total_changes: 4, added: 1, removed: 1, modified: 2, sheet_count: 2 },
    },
    ecn_items: [
      {
        id: 'ECN-001',
        severity: 'medium',
        category: 'schematic',
        sheet_name: 'Power_Supply',
        refdes: 'R14',
        net: '+3V3_BUCK',
        layer: 'TopLayer',
        title: 'Schematic modified: R14 (Power_Supply)',
        detail: schItems[0].detail,
        bbox_mm: [41.5, 17.5, 43.7, 19.3],
      },
      {
        id: 'ECN-002',
        severity: 'critical',
        category: 'schematic',
        sheet_name: 'Power_Supply',
        refdes: 'U1',
        net: '+3V3_BUCK',
        layer: 'TopLayer',
        title: 'Schematic modified: U1.Pin4 (Power_Supply)',
        detail: schItems[1].detail,
        bbox_mm: [30.5, 20.0, 31.5, 21.0],
      },
      {
        id: 'ECN-003',
        severity: 'medium',
        category: 'schematic',
        sheet_name: 'Power_Supply',
        refdes: 'C18',
        net: null,
        layer: 'TopLayer',
        title: 'Schematic added: C18 (Power_Supply)',
        detail: schItems[2].detail,
        bbox_mm: [44.8, 17.4, 47.2, 19.4],
      },
      {
        id: 'ECN-004',
        severity: 'medium',
        category: 'schematic',
        sheet_name: 'MCU_Core',
        refdes: null,
        net: 'DEBUG_TX',
        layer: null,
        title: 'Schematic removed: NET_LABEL (MCU_Core)',
        detail: schItems[3].detail,
        bbox_mm: null,
      },
    ],
    physics_attribution: [],
  };
}

describe('Design Review Schematic diff tab and PCB cross-probing', () => {
  let reviewPanel;
  let origVcsCurrentDiff;
  let origLocateTarget;
  let locateSpy;
  let testSeq = 0;

  beforeEach(() => {
    testSeq += 1;
    vi.useFakeTimers();
    document.body.innerHTML =
      '<div id="wsPanelReview" class="active"></div>' +
      '<div id="edsInspectorTitle"></div>' +
      '<div id="edsInspectorBody"></div>';
    reviewPanel = document.getElementById('wsPanelReview');

    vi.spyOn(window.HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => /** @type {any} */ (createMockCtx()));
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => (
      /** @type {any} */ ({ left: 0, top: 0, width: 960, height: 360, right: 960, bottom: 360, x: 0, y: 0, toJSON: () => ({}) })
    ));

    origVcsCurrentDiff = mocks.vcsCurrentDiff;
    origLocateTarget = window.locateTarget;
    locateSpy = vi.fn(() => Promise.resolve(true));
    window.locateTarget = locateSpy;

    state.vcs.repoRoot = '/tmp/sch-review-test-' + testSeq;
    state.vcs.diffBaseRef = 'v1.2';
    state.vcs.diffHeadRef = 'v1.3';
    state.vcs.diffKey = state.vcs.repoRoot + '::v1.2::v1.3::0.05';
    state.vcs.diffFocusBox = null;
    state.vcs.diffIsolation = { active: false, source: 'none' };
    AppStore.selection = null;
  });

  afterEach(() => {
    mocks.vcsCurrentDiff = origVcsCurrentDiff;
    window.locateTarget = origLocateTarget;
    vi.runOnlyPendingTimers();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  function mountReview(diff) {
    state.vcs.diffData = diff;
    mocks.vcsCurrentDiff = () => diff;
    Router.navigate('review');
    vi.runOnlyPendingTimers();
  }

  it('renders the Schematic tab badge, filters by sheet/kind/search, and displays delta rows', () => {
    mountReview(makeDiffWithSchematic());

    const schTab = reviewPanel.querySelector('[data-rev-tab="schematic"]');
    expect(schTab).not.toBeNull();
    expect(schTab.textContent).toContain('(4)');

    schTab.click();
    const rows = reviewPanel.querySelectorAll('table[data-ws-rev-sch-table] tbody tr');
    expect(rows.length).toBe(4);
    expect(reviewPanel.textContent).toContain('10k → 4.7k');
    expect(reviewPanel.textContent).toContain('FB_OLD → +3V3_BUCK');
    expect(reviewPanel.textContent).toContain('Matched (R14, Top)');
    expect(reviewPanel.textContent).toContain('Unplaced');

    // Filter by sheet
    const sheetSel = /** @type {HTMLSelectElement} */ (reviewPanel.querySelector('#wsRevSchSheet'));
    expect(sheetSel).not.toBeNull();
    sheetSel.value = 'MCU_Core';
    sheetSel.dispatchEvent(new window.Event('change', { bubbles: true }));
    expect(reviewPanel.querySelectorAll('table[data-ws-rev-sch-table] tbody tr').length).toBe(1);
    expect(reviewPanel.textContent).toContain('DEBUG_TX');

    // Reset sheet and filter by change kind = added
    const sheetSel2 = /** @type {HTMLSelectElement} */ (reviewPanel.querySelector('#wsRevSchSheet'));
    sheetSel2.value = 'all';
    sheetSel2.dispatchEvent(new window.Event('change', { bubbles: true }));
    reviewPanel.querySelector('[data-sch-kind="added"]').click();
    expect(reviewPanel.querySelectorAll('table[data-ws-rev-sch-table] tbody tr').length).toBe(1);
    expect(reviewPanel.textContent).toContain('C18');

    // Reset kind and filter by search query
    reviewPanel.querySelector('[data-sch-kind="all"]').click();
    const search = /** @type {HTMLInputElement} */ (reviewPanel.querySelector('#wsRevSchSearch'));
    search.value = 'u1.pin4';
    search.dispatchEvent(new window.Event('input', { bubbles: true }));
    vi.advanceTimersByTime(120);
    expect(reviewPanel.querySelectorAll('table[data-ws-rev-sch-table] tbody tr').length).toBe(1);
    expect(reviewPanel.textContent).toContain('U1.Pin4');
  });

  it('focuses and isolates the matched PCB component on row click and invokes locateTarget on Locate in EDA', () => {
    mountReview(makeDiffWithSchematic());
    reviewPanel.querySelector('[data-rev-tab="schematic"]').click();

    // Click matched R14 row
    const r14Row = reviewPanel.querySelector('tr[data-sch-id="SCH-001"]');
    expect(r14Row).not.toBeNull();
    r14Row.click();

    expect(r14Row.classList.contains('selected')).toBe(true);
    expect(state.vcs.diffFocusBox).toEqual([41.5, 17.5, 43.7, 19.3]);
    expect(state.vcs.diffIsolation.active).toBe(true);
    expect(AppStore.selection?.id).toBe('ECN-001');

    // Click Locate in EDA on matched U1.Pin4 row
    const locateBtn = reviewPanel.querySelector('button[data-sch-locate="SCH-002"]');
    expect(locateBtn).not.toBeNull();
    expect(locateBtn.disabled).toBe(false);
    locateBtn.click();

    expect(locateSpy).toHaveBeenCalledTimes(1);
    expect(locateSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        refdes: 'U1',
        net: '+3V3_BUCK',
        bbox_mm: [30.5, 20.0, 31.5, 21.0],
      }),
      expect.objectContaining({ kind: 'component', mode: 'eda', net: '+3V3_BUCK' }),
    );

    // Unplaced row has disabled Locate in EDA button
    const unplacedBtn = /** @type {HTMLButtonElement} */ (reviewPanel.querySelector('button[data-sch-locate="SCH-004"]'));
    expect(unplacedBtn).not.toBeNull();
    expect(unplacedBtn.disabled).toBe(true);
  });

  it('renders an informative unavailable empty state for PCB-only diffs without breaking PCB tabs', () => {
    const pcbOnlyDiff = makeDiffWithSchematic();
    pcbOnlyDiff.schematic_diff = {
      available: false,
      status: 'unavailable',
      status_reason: 'No schematic (.esch2) sheets found in either revision.',
      base_available: false,
      head_available: false,
      sheets: [],
      items: [],
      summary: { total_changes: 0, added: 0, removed: 0, modified: 0, sheet_count: 0 },
    };
    mountReview(pcbOnlyDiff);

    const schTab = reviewPanel.querySelector('[data-rev-tab="schematic"]');
    expect(schTab.textContent).toContain('(0)');
    schTab.click();

    expect(reviewPanel.querySelector('table[data-ws-rev-sch-table]')).toBeNull();
    expect(reviewPanel.textContent).toContain('原理图差异不可用');
    expect(reviewPanel.textContent).toContain('.esch2');

    // ECN tab still works cleanly
    reviewPanel.querySelector('[data-rev-tab="ecn"]').click();
    expect(reviewPanel.querySelectorAll('tr[data-ecn-id]').length).toBe(4);
  });
});
