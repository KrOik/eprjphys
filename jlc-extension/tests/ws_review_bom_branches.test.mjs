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

function makeRichBomNetlistDiff() {
  const geom = {
    outline: [[[0, 0], [40, 0], [40, 30], [0, 30]]],
    traces: [],
    pours: [],
    pads: [],
    vias: [],
    components: [
      { refdes: 'C15', value: '220nF', layer: 'F.Cu', bbox_mm: [10, 10, 12, 12] },
      { refdes: 'C16', value: '4.7uF', layer: 'F.Cu', bbox_mm: [14, 10, 16, 12] },
      { refdes: 'R2', value: '10k', layer: 'B.Cu', bbox_mm: [20, 12, 22, 14] },
      { refdes: 'R22', value: '4.7k', layer: 'F.Cu', bbox_mm: [24, 16, 26, 18] },
    ],
  };
  return {
    schema_version: '2.0',
    base_meta: { canonical_sha256: 'aaa', bbox_mm: [0, 0, 40, 30] },
    head_meta: { canonical_sha256: 'bbb', bbox_mm: [0, 0, 40, 30] },
    base_geometry: geom,
    head_geometry: geom,
    summary: { total_changes: 7, risk_counts: { critical: 0, high: 2, medium: 3, low: 2 } },
    bom_diff: {
      added: [
        { refdes: 'C16', value: '4.7uF', footprint: '0603', lcsc_part: 'C19666', layer: 'F.Cu' },
      ],
      removed: [
        { refdes: 'R2', value: '10k, "1%"', footprint: '0402', lcsc_part: 'C25744', layer: 'B.Cu' },
      ],
      modified: [
        {
          refdes: 'C15',
          fields: {
            value: { base: '100nF', head: '220nF' },
            lcsc_part: { base: 'C1525', head: 'C1554' },
          },
          base: { refdes: 'C15', value: '100nF', footprint: '0402', lcsc_part: 'C1525', layer: 'F.Cu' },
          head: { refdes: 'C15', value: '220nF', footprint: '0402', lcsc_part: 'C1554', layer: 'F.Cu' },
        },
      ],
    },
    placement_diff: [
      { refdes: 'R22', dx_mm: 0.25, dy_mm: -0.12, side_flipped: false, base_layer: 'F.Cu', head_layer: 'F.Cu', bbox_mm: [24, 16, 26, 18] },
    ],
    netlist_diff: {
      added_nets: ['PWR_EN_3V3'],
      removed_nets: ['OLD_CLK'],
      pin_reassignments: [
        { pin_ref: 'U1.14', base_net: 'NC', head_net: 'PWR_EN_3V3', risk: 'high' },
      ],
    },
    layer_diff: {},
    ecn_items: [
      { id: 'ECN-001', severity: 'medium', category: 'bom', refdes: 'C15', title: 'C15 updated', bbox_mm: [10, 10, 12, 12] },
    ],
    physics_attribution: [],
  };
}

describe('branch pickers, filterable/sortable BOM drawer, CSV export, and netlist badge', () => {
  let reviewPanel;
  let versionsPanel;
  let inspectorBody;
  let origVcsCurrentDiff;
  let origDownloadTextBlob;
  let downloadSpy;
  let bannerSpy;
  let testSeq = 0;

  beforeEach(() => {
    testSeq += 1;
    vi.useFakeTimers();
    document.body.innerHTML =
      '<div id="wsPanelReview" class="active"></div>' +
      '<div id="wsPanelVersions"></div>' +
      '<div id="edsInspectorTitle"></div>' +
      '<div id="edsInspectorBody"></div>';
    reviewPanel = document.getElementById('wsPanelReview');
    versionsPanel = document.getElementById('wsPanelVersions');
    inspectorBody = document.getElementById('edsInspectorBody');

    vi.spyOn(window.HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => /** @type {any} */ (createMockCtx()));
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => (
      /** @type {any} */ ({ left: 0, top: 0, width: 960, height: 360, right: 960, bottom: 360, x: 0, y: 0, toJSON: () => ({}) })
    ));

    bannerSpy = vi.fn();
    vi.stubGlobal('showBanner', bannerSpy);
    vi.stubGlobal('vcsRunDiff', vi.fn(async () => state.vcs.diffData));

    origVcsCurrentDiff = mocks.vcsCurrentDiff;
    origDownloadTextBlob = mocks.downloadTextBlob;
    downloadSpy = vi.fn();
    mocks.downloadTextBlob = downloadSpy;

    const diff = makeRichBomNetlistDiff();
    mocks.vcsCurrentDiff = () => state.vcs.diffData;

    state.boardToken = 'tok-bom-' + testSeq;
    state.filename = 'demo_power.epro2';
    state.vcs.repoRoot = '/repo/demo-' + testSeq;
    state.vcs.boardPath = 'demo_power.epro2';
    state.vcs.initialized = true;
    state.vcs.branch = 'main';
    state.vcs.headCommit = { commit_id: '01efe04a9999', message: '电源树优化', parent_ids: ['a4c91e021111'], timestamp_utc: '2026-02-02T09:30Z' };
    state.vcs.commits = [
      state.vcs.headCommit,
      { commit_id: 'a4c91e021111', message: '初始基线', parent_ids: [], timestamp_utc: '2026-02-01T09:30Z' },
    ];
    state.vcs.branches = [
      { name: 'main', commit_id: '01efe04a9999', is_current: true, is_protected: true },
      { name: 'feat/power-rev2', commit_id: '5858bb9c2222', is_current: false, is_protected: false },
      { name: 'unborn-empty', commit_id: null, is_current: false, is_protected: false },
    ];
    state.vcs.tags = [{ name: 'v1.2.0-rc1', commit_id: '88b21f093333' }];
    state.vcs.diffBaseRef = 'refs/heads/main';
    state.vcs.diffHeadRef = 'refs/heads/feat/power-rev2';
    state.vcs.diffMode = 'overlay';
    state.vcs.diffData = diff;
    state.vcs.diffBusy = false;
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

  afterEach(() => {
    mocks.vcsCurrentDiff = origVcsCurrentDiff;
    mocks.downloadTextBlob = origDownloadTextBlob;
    vi.useRealTimers();
  });

  it('lists branches with short SHA and current/protected badges in #wsRevBaseSel and #wsRevHeadSel and sets branch pair', () => {
    Router.navigate('review');
    const baseList = reviewPanel.querySelector('#wsRevBaseSelList');
    const headList = reviewPanel.querySelector('#wsRevHeadSelList');
    expect(baseList).toBeTruthy();
    expect(headList).toBeTruthy();

    const sections = [...baseList.querySelectorAll('.rev-section')].map((el) => el.textContent);
    expect(sections).toContain('分支');
    expect(sections.indexOf('分支')).toBe(1);

    const buttons = [...baseList.querySelectorAll('button[data-choice]')];
    const mainBtn = buttons.find((b) => b.querySelector('strong')?.textContent === 'main');
    const featBtn = buttons.find((b) => b.querySelector('strong')?.textContent === 'feat/power-rev2');
    const unbornBtn = buttons.find((b) => b.querySelector('strong')?.textContent === 'unborn-empty');
    expect(mainBtn).toBeTruthy();
    expect(mainBtn.querySelector('small')?.textContent).toBe('01efe04a');
    expect(mainBtn.querySelector('.rev-status')?.textContent).toContain('当前');
    expect(mainBtn.querySelector('.rev-status')?.textContent).toContain('保护');
    expect(featBtn).toBeTruthy();
    expect(featBtn.querySelector('small')?.textContent).toBe('5858bb9c');
    expect(unbornBtn).toBeFalsy();

    // Select feat/power-rev2 in base and main in head
    featBtn.click();
    expect(state.vcs.diffBaseRef).toBe('refs/heads/feat/power-rev2');

    const headButtons = [...reviewPanel.querySelectorAll('#wsRevHeadSelList button[data-choice]')];
    const headMainBtn = headButtons.find((b) => b.querySelector('strong')?.textContent === 'main');
    headMainBtn.click();
    expect(state.vcs.diffHeadRef).toBe('refs/heads/main');
  });

  it('lists repository branches in #wsvCompareSelect and navigates to Review with that branch pair', () => {
    Router.navigate('versions');
    AppStore.select({
      ws: 'versions',
      kind: 'commit',
      id: '01efe04a9999',
      item: state.vcs.headCommit,
    });
    Router.renderInspector();

    const cmpSel = inspectorBody.querySelector('#wsvCompareSelect');
    expect(cmpSel).toBeTruthy();
    const branchGroup = cmpSel.querySelector('optgroup[label="分支"]');
    expect(branchGroup).toBeTruthy();
    const optVals = [...branchGroup.querySelectorAll('option')].map((o) => o.value);
    expect(optVals).toEqual(['refs/heads/main', 'refs/heads/feat/power-rev2']);

    cmpSel.value = 'refs/heads/feat/power-rev2';
    cmpSel.dispatchEvent(new Event('change'));

    const navSpy = vi.spyOn(Router, 'navigate');
    inspectorBody.querySelector('#btnWsvCompareReview').click();
    expect(navSpy).toHaveBeenCalledWith('review', {
      baseRef: 'refs/heads/feat/power-rev2',
      headRef: '01efe04a9999',
    });
  });

  it('counts netlist_diff entries in the BOM and netlist tab badge including pure netlist diffs', () => {
    Router.navigate('review');
    const bomTab = reviewPanel.querySelector('[data-rev-tab="bom"]');
    // 3 bom + 1 placement + 3 netlist = 7
    expect(bomTab.textContent).toContain('(7)');

    // Pure netlist diff with zero BOM and zero placement changes
    state.vcs.diffData = {
      ...makeRichBomNetlistDiff(),
      bom_diff: { added: [], removed: [], modified: [] },
      placement_diff: [],
      netlist_diff: {
        added_nets: ['NET_A', 'NET_B'],
        removed_nets: ['NET_OLD'],
        pin_reassignments: [{ pin_ref: 'U2.5', base_net: 'GND', head_net: 'NET_A' }],
      },
    };
    Router.refreshActive();
    expect(reviewPanel.querySelector('[data-rev-tab="bom"]').textContent).toContain('(4)');
  });

  it('filters BOM drawer by text (preserving focus & cursor), domain chips, and change-type chips, and sorts columns while keeping row click focus', () => {
    Router.navigate('review');
    reviewPanel.querySelector('[data-rev-tab="bom"]').click();

    const body = reviewPanel.querySelector('#wsRevDrawerBody');
    expect(body.querySelector('#wsRevBomCount').textContent).toContain('7 / 7');
    expect(body.querySelectorAll('tbody tr[data-bom-ref]').length).toBe(7);

    // Filter by domain = BOM (3 rows)
    body.querySelector('[data-bom-domain="bom"]').click();
    expect(body.querySelector('#wsRevBomCount').textContent).toContain('3 / 7');
    expect(body.querySelectorAll('tbody tr[data-bom-ref]').length).toBe(3);

    // Combine with change-type = modified (1 row: C15)
    body.querySelector('[data-bom-kind="modified"]').click();
    expect(body.querySelector('#wsRevBomCount').textContent).toContain('1 / 7');
    expect([...body.querySelectorAll('tbody tr[data-bom-ref]')].map((tr) => tr.getAttribute('data-bom-ref'))).toEqual(['C15']);

    // Reset chips to All, then test debounced text search by LCSC part number and focus/cursor stability
    body.querySelector('[data-bom-domain="all"]').click();
    body.querySelector('[data-bom-kind="all"]').click();

    const search = body.querySelector('#wsRevBomSearch');
    expect(search).toBeInstanceOf(window.HTMLInputElement);
    search.focus();
    search.value = 'C19666';
    search.setSelectionRange(3, 6);
    search.dispatchEvent(new Event('input', { bubbles: true }));

    vi.advanceTimersByTime(120);
    const nextSearch = body.querySelector('#wsRevBomSearch');
    expect(document.activeElement).toBe(nextSearch);
    expect(nextSearch.selectionStart).toBe(3);
    expect(nextSearch.selectionEnd).toBe(6);
    expect(body.querySelector('#wsRevBomCount').textContent).toContain('1 / 7');
    expect([...body.querySelectorAll('tbody tr[data-bom-ref]')].map((tr) => tr.getAttribute('data-bom-ref'))).toEqual(['C16']);

    // Clear search and test ascending / descending sort on Object column
    nextSearch.value = '';
    nextSearch.dispatchEvent(new Event('input', { bubbles: true }));
    vi.advanceTimersByTime(120);

    body.querySelector('button[data-sort-key="ref"]').click();
    const ascRefs = [...body.querySelectorAll('tbody tr[data-bom-ref]')].map((tr) => tr.getAttribute('data-bom-ref'));
    expect(ascRefs[0]).toBe('C15');
    expect(body.querySelector('th[aria-sort="ascending"]')).toBeTruthy();

    body.querySelector('button[data-sort-key="ref"]').click();
    const descRefs = [...body.querySelectorAll('tbody tr[data-bom-ref]')].map((tr) => tr.getAttribute('data-bom-ref'));
    expect(descRefs[0]).toBe(ascRefs[ascRefs.length - 1]);
    expect(body.querySelector('th[aria-sort="descending"]')).toBeTruthy();

    // Clicking a filtered & sorted row triggers focus/selection on canvas
    const c15Row = body.querySelector('tr[data-bom-ref="C15"]');
    c15Row.click();
    expect(AppStore.selection?.id).toBe('ECN-001');
  });

  it('exports RFC 4180 escaped structured BOM/netlist CSV for filtered rows and all rows', () => {
    Router.navigate('review');
    reviewPanel.querySelector('[data-rev-tab="bom"]').click();
    const body = reviewPanel.querySelector('#wsRevDrawerBody');

    // Filter to Netlist domain only (3 rows)
    body.querySelector('[data-bom-domain="netlist"]').click();
    body.querySelector('#wsRevExportBomCsv').click();

    expect(downloadSpy).toHaveBeenCalledTimes(1);
    const [filteredCsv, filteredFname, filteredMime] = downloadSpy.mock.calls[0];
    expect(filteredMime).toBe('text/csv;charset=utf-8');
    expect(filteredFname).toBe('eprjphys_bom_main_vs_feat_power-rev2.csv');
    const filteredLines = filteredCsv.trim().split('\n');
    expect(filteredLines[0]).toBe('domain,change_type,ref,value,footprint,lcsc_part,layer,base_value,head_value,dx_mm,dy_mm,detail');
    expect(filteredLines.length).toBe(4); // header + 3 netlist rows

    // Click "导出全部" to export all 7 rows and verify RFC 4180 escaping of comma & quotes in R2's value (`10k, "1%"`)
    body.querySelector('#wsRevExportBomCsvAll').click();
    expect(downloadSpy).toHaveBeenCalledTimes(2);
    const [allCsv, allFname] = downloadSpy.mock.calls[1];
    expect(allFname).toBe('eprjphys_bom_main_vs_feat_power-rev2_all.csv');
    const allLines = allCsv.trim().split('\n');
    expect(allLines.length).toBe(8); // header + 7 rows
    expect(allCsv).toContain('"10k, ""1%"""');
    expect(allCsv).toContain('placement,modified,R22,,,,F.Cu,F.Cu,F.Cu,0.25,-0.12,坐标移动');
  });
});
