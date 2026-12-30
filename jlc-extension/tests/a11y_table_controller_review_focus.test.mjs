import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  state as tableState,
  PhysicsTableController,
  renderRightPane,
  renderRailsScanTab,
  renderImpedanceTab,
} from 'panel:tables';
import {
  AppStore,
  Router,
  mocks as reviewMocks,
  state as reviewState,
} from 'panel:review-bom-branches';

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

function makeReviewDiff() {
  const geom = {
    outline: [[[0, 0], [40, 0], [40, 30], [0, 30]]],
    traces: [],
    pours: [],
    pads: [],
    vias: [],
    components: [
      { refdes: 'C15', value: '220nF', layer: 'F.Cu', bbox_mm: [10, 10, 12, 12] },
      { refdes: 'R2', value: '10k', layer: 'B.Cu', bbox_mm: [20, 12, 22, 14] },
    ],
  };
  return {
    schema_version: '2.0',
    base_meta: { canonical_sha256: 'aaa', bbox_mm: [0, 0, 40, 30] },
    head_meta: { canonical_sha256: 'bbb', bbox_mm: [0, 0, 40, 30] },
    base_geometry: geom,
    head_geometry: geom,
    summary: { total_changes: 4, risk_counts: { critical: 0, high: 1, medium: 2, low: 1 } },
    bom_diff: {
      added: [{ refdes: 'C16', value: '4.7uF', footprint: '0603', lcsc_part: 'C19666', layer: 'F.Cu' }],
      removed: [{ refdes: 'R2', value: '10k', footprint: '0402', lcsc_part: 'C25744', layer: 'B.Cu' }],
      modified: [
        {
          refdes: 'C15',
          fields: { value: { base: '100nF', head: '220nF' } },
          base: { refdes: 'C15', value: '100nF', footprint: '0402', lcsc_part: 'C1525', layer: 'F.Cu' },
          head: { refdes: 'C15', value: '220nF', footprint: '0402', lcsc_part: 'C1554', layer: 'F.Cu' },
        },
      ],
    },
    placement_diff: [],
    netlist_diff: { added_nets: ['PWR_EN'], removed_nets: [], pin_reassignments: [] },
    layer_diff: {},
    ecn_items: [
      { id: 'ECN-001', severity: 'high', category: 'bom', refdes: 'C15', title: 'C15 value changed', bbox_mm: [10, 10, 12, 12] },
      { id: 'ECN-002', severity: 'medium', category: 'bom', refdes: 'R2', title: 'R2 removed', bbox_mm: [20, 12, 22, 14] },
    ],
    physics_attribution: [],
  };
}

describe('PhysicsTableController native sort buttons and focus preservation', () => {
  beforeEach(() => {
    document.body.innerHTML =
      '<input id="railSelect" value="VDD_3V3" />' +
      '<input id="inputCurrent" value="2.5" />' +
      '<input id="inputVoltage" value="3.3" />' +
      '<div id="rightBody"></div>';
    Object.assign(tableState, {
      boardToken: 'board-a11y-1',
      geometryHash: 'geo-a11y-1',
      boardDirty: false,
      hidePassed: false,
      hideWaived: false,
      tableStates: {},
      issueFilter: { overview: 'all', hotspots: 'all', vias: 'all', splits: 'all' },
      activeRightTab: 'hotspots',
      selectedRail: 'VDD_3V3',
      rails: [{ net: 'VDD_3V3', estimated_current_a: 2.5 }],
      manifestConfig: { waivers: [], design_rules: {} },
      railScanReport: null,
      railScanSort: null,
      analysis: null,
      devicePowers: [],
      activeInspectId: null,
      activeInspectTab: null,
      pinnedInspectId: null,
      pinnedInspectTab: null,
      inspectItemsByTab: {},
    });
    vi.stubGlobal('bridgeRequest', vi.fn(async () => ({ ok: true })));
    vi.stubGlobal('renderWorkspaceHeader', vi.fn());
    vi.stubGlobal('drawHeatmap', vi.fn());
    vi.stubGlobal('clearEdaHighlights', vi.fn());
    vi.stubGlobal('edaSelectObjects', vi.fn(async () => ({ ok: true })));
    vi.stubGlobal('edaSelectNet', vi.fn(async () => ({ ok: true })));
    vi.stubGlobal('edaSelectAt', vi.fn(async () => ({ ok: true })));
    vi.stubGlobal('switchLayerByName', vi.fn());
    vi.stubGlobal('selectRail', vi.fn());
    vi.stubGlobal('runAllRailsScan', vi.fn());
    vi.stubGlobal('handleScanAllRails', vi.fn());
    vi.stubGlobal('collectParseWarnings', vi.fn(() => []));
    vi.stubGlobal('isNetlistWarning', vi.fn(() => false));
    vi.stubGlobal('updateRailsTabBadge', vi.fn());
    vi.stubGlobal('showBanner', vi.fn());
    vi.stubGlobal('showErrorBanner', vi.fn());
    vi.stubGlobal('renderIntentDrawer', vi.fn());
    vi.stubGlobal('renderDevicePowerEditor', vi.fn());
    vi.stubGlobal('renderRoleEditor', vi.fn());
    vi.stubGlobal('renderConditionsChip', vi.fn());
    vi.stubGlobal('renderRailQuickBar', vi.fn());
    vi.stubGlobal('renderOverviewSummaryCard', vi.fn(() => ''));
    vi.stubGlobal('updateTabCounts', vi.fn());
    vi.stubGlobal('PhysicsReadiness', {
      syncBanner: vi.fn(),
      getStackupPresets: vi.fn(async () => []),
      populateStackupSelect: vi.fn(),
    });
    vi.stubGlobal('markPanelExpanded', vi.fn());
    vi.stubGlobal('scheduleHeatmapRender', vi.fn());
  });

  it('renderHeaderRow renders native button inside th[aria-sort] and omits tabindex from th', () => {
    const html = PhysicsTableController.renderHeaderRow(
      [
        { key: 'name', label: '名称', type: 'string' },
        { key: 'val', label: '数值', type: 'number' },
        { key: 'act', label: '操作', sortable: false },
      ],
      { key: 'val', dir: 'desc' }
    );
    const tbl = document.createElement('table');
    tbl.innerHTML = '<thead>' + html + '</thead>';
    const ths = tbl.querySelectorAll('th');
    expect(ths).toHaveLength(3);

    expect(ths[0].hasAttribute('tabindex')).toBe(false);
    expect(ths[0].getAttribute('aria-sort')).toBe('none');
    const nameBtn = ths[0].querySelector('button[type="button"][data-sort-key="name"]');
    expect(nameBtn).toBeInstanceOf(window.HTMLButtonElement);
    expect(nameBtn.getAttribute('data-default-dir')).toBe('asc');

    expect(ths[1].hasAttribute('tabindex')).toBe(false);
    expect(ths[1].getAttribute('aria-sort')).toBe('descending');
    const valBtn = ths[1].querySelector('button[type="button"][data-sort-key="val"]');
    expect(valBtn).toBeInstanceOf(window.HTMLButtonElement);
    expect(valBtn.getAttribute('data-default-dir')).toBe('desc');

    expect(ths[2].hasAttribute('tabindex')).toBe(false);
    expect(ths[2].hasAttribute('aria-sort')).toBe(false);
    expect(ths[2].querySelector('button')).toBeNull();
  });

  it('preserveFocus falls back safely when focus({ preventScroll }) throws', () => {
    const root = document.createElement('div');
    root.innerHTML = '<button type="button" data-chip="a">A</button>';
    document.body.appendChild(root);

    const origBtn = root.querySelector('[data-chip="a"]');
    origBtn.focus();

    let fallbackCalled = false;
    PhysicsTableController.preserveFocus(root, '[data-chip="a"]', () => {
      root.innerHTML = '<button type="button" data-chip="a">A</button>';
      const nextBtn = root.querySelector('[data-chip="a"]');
      const nativeFocus = nextBtn.focus.bind(nextBtn);
      nextBtn.focus = (arg) => {
        if (arg && typeof arg === 'object') throw new Error('preventScroll unsupported');
        fallbackCalled = true;
        nativeFocus();
      };
    });

    expect(fallbackCalled).toBe(true);
    expect(document.activeElement).toBe(root.querySelector('[data-chip="a"]'));
  });

  it('bindToolbar restores focus across re-renders for search, filter select, hide-waived checkbox, and reset', () => {
    const host = document.createElement('div');
    document.body.appendChild(host);
    const st = PhysicsTableController.getState('a11y-toolbar', { defaultSort: { key: 'name', dir: 'asc' } });

    const render = () => {
      host.innerHTML = PhysicsTableController.renderToolbar({
        tabKey: 'a11y-toolbar',
        state: st,
        facets: [{ key: 'severity', placeholder: '全部级别', options: [['error', '严重'], ['warn', '警告']] }],
        showHideWaived: true,
        counterText: '显示 2 / 共 2',
      });
      PhysicsTableController.bindToolbar(host, 'a11y-toolbar', st, render, { debounceMs: 0 });
    };
    render();

    // 1. Search input keeps focus and caret
    const search = host.querySelector('[data-tbl-search="a11y-toolbar"]');
    search.focus();
    search.value = 'VDD';
    search.setSelectionRange(1, 3);
    search.dispatchEvent(new window.Event('input', { bubbles: true }));
    const nextSearch = host.querySelector('[data-tbl-search="a11y-toolbar"]');
    expect(document.activeElement).toBe(nextSearch);
    expect(nextSearch.selectionStart).toBe(1);
    expect(nextSearch.selectionEnd).toBe(3);

    // 2. Filter select keeps focus
    const sel = host.querySelector('[data-tbl-filter="severity"]');
    sel.focus();
    sel.value = 'error';
    sel.dispatchEvent(new window.Event('change', { bubbles: true }));
    expect(document.activeElement).toBe(host.querySelector('[data-tbl-filter="severity"]'));

    // 3. Hide-waived checkbox keeps focus
    const chk = host.querySelector('[data-tbl-hide-waived]');
    chk.focus();
    chk.checked = true;
    chk.dispatchEvent(new window.Event('change', { bubbles: true }));
    expect(document.activeElement).toBe(host.querySelector('[data-tbl-hide-waived]'));

    // 4. Reset button keeps focus
    const resetBtn = host.querySelector('[data-tbl-reset="a11y-toolbar"]');
    resetBtn.focus();
    resetBtn.click();
    expect(document.activeElement).toBe(host.querySelector('[data-tbl-reset="a11y-toolbar"]'));
  });

  it('bindSortHeaders restores focus across re-renders in Overview, Hotspots, Rails, and multi-table Impedance views', () => {
    const host = document.getElementById('rightBody');

    // Overview (detached overviewTable -> persistent focusRoot: body)
    tableState.activeRightTab = 'overview';
    tableState.analysis = {
      overview: {
        verdict: 'warn',
        summary: '2 findings',
        findings: [
          { id: 'f-1', severity: 'warn', rule: 'PHY_IR_DROP', category: 'voltage', target: 'VDD_3V3', message: 'A', x_mm: 1, y_mm: 2 },
          { id: 'f-2', severity: 'error', rule: 'PHY_VIA_OVERLOAD', category: 'via', target: 'V1', message: 'B', x_mm: 3, y_mm: 4 },
        ],
      },
      hotspots: [
        { id: 'hs-1', severity_level: 'warn', layer: 'Top', current_density_a_mm2: 50, x_mm: 1, y_mm: 2, title: 'H1' },
        { id: 'hs-2', severity_level: 'error', layer: 'Bottom', current_density_a_mm2: 120, x_mm: 3, y_mm: 4, title: 'H2' },
      ],
      impedance: {
        single_ended_checks: [
          { net: 'USB_D', layer: 'Top', width_mm: 0.2, z0_ohm: 62, target_z0_ohm: 50, error_pct: 24, length_mm: 40, passed: false },
          { net: 'SPI_CLK', layer: 'Bottom', width_mm: 0.25, z0_ohm: 52, target_z0_ohm: 50, error_pct: 4, length_mm: 20, passed: true },
        ],
        diff_pair_checks: [
          { pair_name: 'USB_DP/DM', layer: 'Top', zdiff_ohm: 105, target_zdiff_ohm: 90, error_pct: 16, skew_ps: 15, passed: false },
          { pair_name: 'ETH_TX', layer: 'Bottom', zdiff_ohm: 98, target_zdiff_ohm: 100, error_pct: -2, skew_ps: 2, passed: true },
        ],
      },
    };
    renderRightPane();
    const ovBtn = host.querySelector('.phy-table-overview button[data-sort-key="rule"]');
    expect(ovBtn).toBeInstanceOf(window.HTMLButtonElement);
    ovBtn.focus();
    ovBtn.click();
    expect(document.activeElement).toBe(host.querySelector('.phy-table-overview button[data-sort-key="rule"]'));

    // Hotspots
    tableState.activeRightTab = 'hotspots';
    renderRightPane();
    const hsBtn = host.querySelector('button[data-sort-key="metric"]');
    hsBtn.focus();
    hsBtn.click();
    expect(document.activeElement).toBe(host.querySelector('button[data-sort-key="metric"]'));

    // All-Rails Scan
    tableState.activeRightTab = 'rails';
    tableState.railScanReport = {
      rails: [
        { rank: 1, net: 'VDD_1V8', max_drop_mv: 200, voltage_drop_pct: 11, peak_temp_c: 60, via_max_utilization: 1.1, status: 'error' },
        { rank: 2, net: 'VDD_3V3', max_drop_mv: 50, voltage_drop_pct: 1.5, peak_temp_c: 40, via_max_utilization: 0.4, status: 'ok' },
      ],
    };
    renderRailsScanTab(host);
    const railBtn = host.querySelector('button[data-sort-key="max_drop_mv"]');
    railBtn.focus();
    railBtn.click();
    expect(document.activeElement).toBe(host.querySelector('button[data-sort-key="max_drop_mv"]'));

    // Impedance: shared column key "result" in DP table restores focus to DP table, not SE table
    tableState.activeRightTab = 'impedance';
    renderImpedanceTab(host);
    const dpResultBtn = host.querySelector('[data-imp-table="dp"] button[data-sort-key="result"]');
    expect(dpResultBtn).toBeInstanceOf(window.HTMLButtonElement);
    dpResultBtn.focus();
    dpResultBtn.click();
    expect(document.activeElement).toBe(host.querySelector('[data-imp-table="dp"] button[data-sort-key="result"]'));
  });
});

describe('Review drawer ECN and BOM keyboard row triggers, ARIA status, and focus preservation', () => {
  let reviewPanel;
  let origVcsCurrentDiff;

  beforeEach(() => {
    vi.useFakeTimers();
    document.body.innerHTML =
      '<div id="wsPanelReview" class="active"></div>' +
      '<div id="wsPanelVersions"></div>' +
      '<div id="edsInspectorTitle"></div>' +
      '<div id="edsInspectorBody"></div>';
    reviewPanel = document.getElementById('wsPanelReview');

    vi.spyOn(window.HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => /** @type {any} */ (createMockCtx()));
    vi.spyOn(window.HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => (
      /** @type {any} */ ({ left: 0, top: 0, width: 960, height: 360, right: 960, bottom: 360, x: 0, y: 0, toJSON: () => ({}) })
    ));
    vi.stubGlobal('showBanner', vi.fn());
    vi.stubGlobal('vcsRunDiff', vi.fn(async () => reviewState.vcs.diffData));

    origVcsCurrentDiff = reviewMocks.vcsCurrentDiff;
    const diff = makeReviewDiff();
    reviewMocks.vcsCurrentDiff = () => reviewState.vcs.diffData;

    reviewState.boardToken = 'tok-a11y-rev';
    reviewState.filename = 'demo.epro2';
    reviewState.vcs.repoRoot = '/repo/a11y-rev';
    reviewState.vcs.boardPath = 'demo.epro2';
    reviewState.vcs.initialized = true;
    reviewState.vcs.branch = 'main';
    reviewState.vcs.headCommit = { commit_id: '01efe04a9999', message: 'rev2', parent_ids: ['a4c91e021111'], timestamp_utc: '2026-02-02T09:30Z' };
    reviewState.vcs.commits = [
      reviewState.vcs.headCommit,
      { commit_id: 'a4c91e021111', message: 'rev1', parent_ids: [], timestamp_utc: '2026-02-01T09:30Z' },
    ];
    reviewState.vcs.branches = [{ name: 'main', commit_id: '01efe04a9999', is_current: true, is_protected: true }];
    reviewState.vcs.tags = [];
    reviewState.vcs.diffBaseRef = 'a4c91e021111';
    reviewState.vcs.diffHeadRef = '01efe04a9999';
    reviewState.vcs.diffMode = 'overlay';
    reviewState.vcs.diffData = diff;
    reviewState.vcs.diffBusy = false;
    reviewState.vcs.diffBoardBbox = [0, 0, 40, 30];
    reviewState.vcs.diffCam = { scale: 10, ox: 0, oy: 0 };
    reviewState.vcs.diffFocusBox = null;
    reviewState.vcs.diffTargetCam = null;
    reviewState.vcs.diffCursorWorld = null;
    reviewState.vcs.ecnSevFilter = 'all';
    reviewState.vcs.filters = {
      layers: {},
      kinds: { traces: true, pours: true, vias: true, pads: true, components: true, outline: true },
    };
    reviewState.vcs.diffIsolation = { active: false, source: 'none' };
    reviewState.vcs.diffRuler = { active: false, p1: null, p2: null, snapPoint: null };
    AppStore.refresh();
  });

  afterEach(() => {
    reviewMocks.vcsCurrentDiff = origVcsCurrentDiff;
    vi.useRealTimers();
  });

  it('ECN rows expose keyboard trigger buttons with aria-pressed and ECN severity chips preserve focus and aria-pressed', () => {
    Router.navigate('review');
    reviewPanel.querySelector('[data-rev-tab="ecn"]').click();
    const body = reviewPanel.querySelector('#wsRevDrawerBody');

    // ECN severity chips expose aria-pressed
    const allChip = body.querySelector('[data-ecn-sev="all"]');
    const highChip = body.querySelector('[data-ecn-sev="high"]');
    expect(allChip.getAttribute('aria-pressed')).toBe('true');
    expect(highChip.getAttribute('aria-pressed')).toBe('false');

    // Activating severity chip updates aria-pressed and preserves focus on the refreshed chip
    highChip.focus();
    highChip.click();
    const refreshedHighChip = body.querySelector('[data-ecn-sev="high"]');
    expect(refreshedHighChip.getAttribute('aria-pressed')).toBe('true');
    expect(body.querySelector('[data-ecn-sev="all"]').getAttribute('aria-pressed')).toBe('false');
    expect(document.activeElement).toBe(refreshedHighChip);

    // Reset to all and verify ECN row trigger buttons
    body.querySelector('[data-ecn-sev="all"]').click();
    const btn1 = body.querySelector('button[data-ecn-trigger="ECN-001"]');
    const btn2 = body.querySelector('button[data-ecn-trigger="ECN-002"]');
    expect(btn1).toBeInstanceOf(window.HTMLButtonElement);
    expect(btn1.getAttribute('aria-label')).toContain('ECN-001');
    expect(btn2).toBeInstanceOf(window.HTMLButtonElement);
    expect(btn2.getAttribute('aria-label')).toContain('ECN-002');

    // Activating ECN-002 trigger selects ECN-002 and updates aria-pressed
    btn2.focus();
    btn2.click();
    expect(AppStore.selection?.id).toBe('ECN-002');
    expect(btn2.getAttribute('aria-pressed')).toBe('true');
    expect(btn1.getAttribute('aria-pressed')).toBe('false');
  });

  it('BOM table uses PhysicsTableController sort headers, role=status counter, focus preservation, and keyboard row triggers', () => {
    Router.navigate('review');
    reviewPanel.querySelector('[data-rev-tab="bom"]').click();
    const body = reviewPanel.querySelector('#wsRevDrawerBody');

    // #wsRevBomCount has role=status and aria-live=polite
    const countEl = body.querySelector('#wsRevBomCount');
    expect(countEl.getAttribute('role')).toBe('status');
    expect(countEl.getAttribute('aria-live')).toBe('polite');

    // Sort headers use PhysicsTableController (native button inside th[aria-sort], no tabindex on th)
    const refTh = body.querySelector('th.sortable[data-sort-key="ref"]');
    expect(refTh).toBeTruthy();
    expect(refTh.hasAttribute('tabindex')).toBe(false);
    expect(refTh.getAttribute('aria-sort')).toBe('none');
    const refSortBtn = refTh.querySelector('button[data-sort-key="ref"]');
    expect(refSortBtn).toBeInstanceOf(window.HTMLButtonElement);

    // Activating BOM sort button restores focus to the refreshed button and updates aria-sort
    refSortBtn.focus();
    refSortBtn.click();
    const refreshedRefBtn = body.querySelector('button[data-sort-key="ref"]');
    expect(document.activeElement).toBe(refreshedRefBtn);
    expect(refreshedRefBtn.closest('th').getAttribute('aria-sort')).toBe('ascending');

    refreshedRefBtn.click();
    const refreshedRefBtnDesc = body.querySelector('button[data-sort-key="ref"]');
    expect(document.activeElement).toBe(refreshedRefBtnDesc);
    expect(refreshedRefBtnDesc.closest('th').getAttribute('aria-sort')).toBe('descending');

    // Domain and kind chips preserve focus after re-render
    const bomDomainChip = body.querySelector('[data-bom-domain="bom"]');
    bomDomainChip.focus();
    bomDomainChip.click();
    expect(document.activeElement).toBe(body.querySelector('[data-bom-domain="bom"]'));

    const modKindChip = body.querySelector('[data-bom-kind="modified"]');
    modKindChip.focus();
    modKindChip.click();
    expect(document.activeElement).toBe(body.querySelector('[data-bom-kind="modified"]'));

    // BOM row trigger button activates selection identically to pointer click
    const c15Trigger = body.querySelector('button[data-bom-trigger="C15"]');
    expect(c15Trigger).toBeInstanceOf(window.HTMLButtonElement);
    expect(c15Trigger.getAttribute('aria-label')).toContain('C15');
    c15Trigger.focus();
    c15Trigger.click();
    expect(AppStore.selection?.id).toBe('ECN-001');
  });
});
