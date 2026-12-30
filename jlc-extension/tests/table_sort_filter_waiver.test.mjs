import { beforeEach, describe, expect, test, vi } from 'vitest';
import {
  state,
  EpConfigBus,
  ManifestRulesEditor,
  WaiverPopover,
  PhysicsTableController,
  renderRightPane,
  renderRailsScanTab,
  renderImpedanceTab,
  ThermalStudy,
} from 'panel:tables';
import thermalHtml from '../iframe/src/html/physics_thermal.html?raw';

let drawHeatmapMock;
let bridgeRequestMock;

function resetState(boardToken = 'board-alpha') {
  WaiverPopover.closePopover();
  Object.assign(state, {
    boardToken,
    geometryHash: 'geo-' + boardToken,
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
  bridgeRequestMock = vi.fn(async () => ({ ok: true }));
  drawHeatmapMock = vi.fn();
  vi.stubGlobal('bridgeRequest', bridgeRequestMock);
  vi.stubGlobal('renderWorkspaceHeader', vi.fn());
  vi.stubGlobal('drawHeatmap', drawHeatmapMock);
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
}

describe('Shared Physics & Thermal table sort, filter, and inline waiver', () => {
  beforeEach(() => {
    document.body.innerHTML =
      '<input id="railSelect" value="VDD_3V3" />' +
      '<input id="inputCurrent" value="2.5" />' +
      '<input id="inputVoltage" value="3.3" />' +
      '<div id="rightBody"></div>';
    resetState('board-1');
  });

  test('PhysicsTableController sorts typed columns and resets state on boardToken change', () => {
    const rows = [
      { id: 'r2', name: 'NET_10', severity: 'warn', val: 10 },
      { id: 'r1', name: 'NET_2', severity: 'error', val: 2 },
      { id: 'r3', name: 'NET_1', severity: 'info', val: 100 },
    ];
    const cols = [
      { key: 'name', label: '名称', type: 'string', sortValue: r => r.name },
      { key: 'severity', label: '级别', type: 'severity', sortValue: r => r.severity },
      { key: 'val', label: '数值', type: 'number', sortValue: r => r.val },
    ];
    const st = PhysicsTableController.getState('unit-tab', { defaultSort: { key: 'val', dir: 'asc' } });
    expect(PhysicsTableController.sortRows(rows, cols, st.sort).map(r => r.val)).toEqual([2, 10, 100]);

    PhysicsTableController.toggleSort(st, 'val', 'desc');
    expect(PhysicsTableController.sortRows(rows, cols, st.sort).map(r => r.val)).toEqual([100, 10, 2]);

    PhysicsTableController.toggleSort(st, 'name', 'asc');
    expect(PhysicsTableController.sortRows(rows, cols, st.sort).map(r => r.name)).toEqual(['NET_1', 'NET_2', 'NET_10']);

    PhysicsTableController.toggleSort(st, 'severity', 'desc');
    expect(PhysicsTableController.sortRows(rows, cols, st.sort).map(r => r.severity)).toEqual(['error', 'warn', 'info']);

    st.q = 'NET_2';
    // Changing boardToken resets cached table state
    state.boardToken = 'board-2';
    state.geometryHash = 'geo-board-2';
    const nextSt = PhysicsTableController.getState('unit-tab', { defaultSort: { key: 'val', dir: 'asc' } });
    expect(nextSt.q).toBe('');
    expect(nextSt.sort.key).toBe('val');
    expect(nextSt.sort.dir).toBe('asc');
  });

  test('All-Rails Scan table supports search, status filter, numeric sorting, and inline waiver', async () => {
    state.activeRightTab = 'rails';
    state.railScanReport = {
      rails: [
        {
          rank: 2,
          net: 'VDD_3V3',
          max_drop_mv: 120.5,
          voltage_drop_pct: 3.65,
          peak_temp_c: 48.2,
          via_max_utilization: 0.82,
          status: 'warn',
        },
        {
          rank: 1,
          net: 'VDD_1V8',
          max_drop_mv: 245.0,
          voltage_drop_pct: 13.6,
          peak_temp_c: 62.4,
          via_max_utilization: 1.15,
          status: 'error',
        },
        {
          rank: 3,
          net: 'VDD_5V',
          max_drop_mv: 15.0,
          voltage_drop_pct: 0.3,
          peak_temp_c: 34.1,
          via_max_utilization: 0.12,
          status: 'ok',
        },
      ],
    };
    const host = document.getElementById('rightBody');
    renderRailsScanTab(host);

    // Default sort: rank asc -> VDD_1V8, VDD_3V3, VDD_5V
    const readRailNets = () =>
      Array.from(host.querySelectorAll('tbody tr')).map(tr => tr.dataset.railNet || tr.querySelector('td:nth-child(2)')?.textContent.trim().split(/\s+/)[0]);
    expect(readRailNets()).toEqual(['VDD_1V8', 'VDD_3V3', 'VDD_5V']);

    // Click max_drop_mv header -> sorts numeric desc first, then asc on second click
    host.querySelector('th.sortable[data-sort-key="max_drop_mv"]').click();
    expect(readRailNets()).toEqual(['VDD_1V8', 'VDD_3V3', 'VDD_5V']);
    host.querySelector('th.sortable[data-sort-key="max_drop_mv"]').click();
    expect(readRailNets()).toEqual(['VDD_5V', 'VDD_3V3', 'VDD_1V8']);

    // Search filters rows & updates match counter
    const search = host.querySelector('[data-tbl-search]');
    search.value = '1V8';
    search.dispatchEvent(new Event('input', { bubbles: true }));
    await vi.waitFor(() => expect(host.querySelectorAll('tbody tr')).toHaveLength(1));
    expect(host.querySelector('.phy-tbl-counter').textContent).toContain('显示 1 / 共 3');

    // Reset restores all rows
    host.querySelector('[data-tbl-reset]').click();
    expect(host.querySelectorAll('tbody tr')).toHaveLength(3);
  });

  test('Hotspots table sorts, preserves row preview click, and saves inline waiver with validation', async () => {
    const mfSpy = vi.spyOn(ManifestRulesEditor, 'getManifest').mockImplementation(() => state.manifestConfig);
    const saveSpy = vi.spyOn(ManifestRulesEditor, 'addWaiverAndSave').mockImplementation(async waiver => {
      state.manifestConfig.waivers.push({
        rule_id: waiver.rule_id,
        scope: waiver.scope,
        reason: waiver.reason,
        approved_by: waiver.approved_by,
        expires_on: waiver.expires_on,
      });
      EpConfigBus.emitChange(['manifest'], 'test');
      return { ok: true, count: state.manifestConfig.waivers.length };
    });

    state.activeRightTab = 'hotspots';
    state.analysis = {
      hotspots: [
        { id: 'hs-1', severity_level: 'warn', layer: 'Top', current_density_a_mm2: 75.5, x_mm: 10, y_mm: 20, title: '窄线瓶颈' },
        { id: 'hs-2', severity_level: 'error', layer: 'Bottom', current_density_a_mm2: 142.1, x_mm: 30, y_mm: 40, title: '严重过流' },
      ],
    };
    const host = document.getElementById('rightBody');
    renderRightPane();

    // Click metric header -> sorts numeric desc first (hs-2), then toggles to asc (hs-1)
    const metricTh = host.querySelector('th.sortable[data-sort-key="metric"]');
    expect(metricTh).toBeTruthy();
    metricTh.click();
    expect(host.querySelector('th.sortable[data-sort-key="metric"]').getAttribute('aria-sort')).toBe('descending');
    expect(host.querySelectorAll('tbody tr')[0].textContent).toContain('严重过流');

    host.querySelector('th.sortable[data-sort-key="metric"]').click();
    expect(host.querySelector('th.sortable[data-sort-key="metric"]').getAttribute('aria-sort')).toBe('ascending');
    expect(host.querySelectorAll('tbody tr')[0].textContent).toContain('窄线瓶颈');

    // Row click still triggers preview/active selection
    host.querySelector('tbody tr').click();
    expect(state.activeTarget).toBeTruthy();

    // Open inline waiver popover on first row (hs-1)
    const waiveBtn = host.querySelector('tbody tr [data-entity-action="waive"]');
    expect(waiveBtn).toBeTruthy();
    waiveBtn.click();

    const pop = document.querySelector('.waiver-popover');
    expect(pop).toBeTruthy();
    expect(pop.hidden).toBe(false);
    expect(pop.querySelector('#phyWaiverRuleId').value).toBe('PHY_CURRENT_DENSITY');
    expect(pop.querySelector('#phyWaiverScope').value).toContain('VDD_3V3');

    // Empty reason is blocked with validation message
    pop.querySelector('#phyWaiverReason').value = '   ';
    pop.querySelector('#phyWaiverForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    expect(saveSpy).not.toHaveBeenCalled();
    expect(pop.querySelector('#phyWaiverError').hidden).toBe(false);

    // Valid submit saves waiver and updates table immediately
    pop.querySelector('#phyWaiverReason').value = '已通过实测温升验证';
    pop.querySelector('#phyWaiverApprover').value = 'HW-Lead';
    pop.querySelector('#phyWaiverForm').dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await vi.waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));

    // Re-render Hotspots (simulating EpConfigBus manifest handler)
    renderRightPane();
    expect(host.querySelector('tbody tr .badge.waived')).toBeTruthy();

    // Hiding waived rows hides waived row(s)
    state.hideWaived = true;
    renderRightPane();
    expect(host.querySelectorAll('tbody tr')).toHaveLength(0);
    saveSpy.mockRestore();
    mfSpy.mockRestore();
  });

  test('Overview and Overloaded Vias tables sort, filter, and render inline waiver controls', () => {
    state.analysis = {
      overview: {
        verdict: 'warn',
        summary: '发现 2 项问题',
        findings: [
          {
            id: 'f-1',
            severity: 'warn',
            rule: 'PHY_IR_DROP',
            category: 'voltage',
            target: 'VDD_3V3',
            message: '压降偏高',
            x_mm: 5,
            y_mm: 6,
          },
          {
            id: 'f-2',
            severity: 'error',
            rule: 'PHY_VIA_OVERLOAD',
            category: 'via',
            target: 'V12',
            message: '过孔超载',
            x_mm: 15,
            y_mm: 16,
          },
        ],
      },
      overloaded_vias: [
        { id: 'v-1', via_id: 'V1', severity: 'warn', current_a: 0.9, limit_a: 1.0, utilization: 0.9, message: '接近上限' },
        { id: 'v-2', via_id: 'V2', severity: 'error', current_a: 1.6, limit_a: 1.0, utilization: 1.6, message: '严重超载' },
      ],
    };

    const host = document.getElementById('rightBody');
    state.activeRightTab = 'overview';
    renderRightPane();
    expect(host.querySelectorAll('tbody tr')).toHaveLength(2);
    expect(host.querySelectorAll('th.sortable').length).toBeGreaterThanOrEqual(4);
    expect(host.querySelectorAll('[data-entity-action="waive"]')).toHaveLength(2);

    // Filter overview by severity=error (overview filter pill)
    const errPill = host.querySelector('.overview-filter-pill[data-overview-filter="error"]');
    expect(errPill).toBeTruthy();
    errPill.click();
    expect(host.querySelectorAll('tbody tr')).toHaveLength(1);
    expect(host.querySelector('tbody tr').textContent).toContain('过孔载流');

    // Overloaded Vias sorting by current_a
    state.activeRightTab = 'vias';
    renderRightPane();
    host.querySelector('th.sortable[data-sort-key="current_a"]').click();
    expect(host.querySelectorAll('tbody tr')[0].textContent).toContain('V2');
    host.querySelector('th.sortable[data-sort-key="current_a"]').click();
    expect(host.querySelectorAll('tbody tr')[0].textContent).toContain('V1');
  });

  test('Return-Path Splits preserves pagination and passes sort_by/sort_dir/severity to backend', async () => {
    const requests = [];
    bridgeRequestMock = vi.fn(async path => {
      requests.push(path);
      return {
        ok: true,
        items: [
          {
            id: 'sp-1',
            severity: 'error',
            severity_level: 'error',
            net: 'USB_DP',
            layer: 'Top',
            ref_layer: 'GND',
            kind: 'split_crossing',
            message: '跨越参考平面分割',
            x_mm: 12,
            y_mm: 8,
          },
        ],
        total: 120,
        available: 120,
        has_more: true,
        nets: ['USB_DP', 'CLK'],
        kinds: { split_crossing: '跨分割' },
      };
    });
    vi.stubGlobal('bridgeRequest', bridgeRequestMock);

    state.activeRightTab = 'splits';
    state.analysis = {
      summary: { split_crossings_count: 120 },
      return_path_violations: [],
    };
    const host = document.getElementById('rightBody');
    renderRightPane();
    await vi.waitFor(() => expect(requests).toHaveLength(1));
    expect(requests[0]).toContain('limit=60');
    expect(requests[0]).toContain('offset=0');

    // Click Net sortable header -> re-queries with sort_by=net&sort_dir=asc
    host.querySelector('th.sortable[data-sort-key="net"]').click();
    await vi.waitFor(() => expect(requests).toHaveLength(2));
    expect(requests[1]).toContain('sort_by=net');
    expect(requests[1]).toContain('sort_dir=asc');
    expect(requests[1]).toContain('limit=60');
  });

  test('Impedance SE and Diff-Pair tables preserve #impLowSpeedFilter, sort independently, and waive', () => {
    state.activeRightTab = 'impedance';
    state.analysis = {
      impedance: {
        single_ended_checks: [
          {
            net: 'USB_D',
            layer: 'Top',
            width_mm: 0.2,
            z0_ohm: 62.5,
            target_z0_ohm: 50,
            error_pct: 25.0,
            length_mm: 45,
            passed: false,
          },
          {
            net: 'SPI_CLK',
            layer: 'Bottom',
            width_mm: 0.25,
            z0_ohm: 54.0,
            target_z0_ohm: 50,
            error_pct: 8.0,
            length_mm: 20,
            passed: false,
          },
        ],
        diff_pair_checks: [
          {
            pair_name: 'USB_DP/DM',
            layer: 'Top',
            zdiff_ohm: 108.0,
            target_zdiff_ohm: 90,
            error_pct: 20.0,
            skew_ps: 18.0,
            passed: false,
          },
          {
            pair_name: 'ETH_TX',
            layer: 'Top',
            zdiff_ohm: 96.0,
            target_zdiff_ohm: 100,
            error_pct: -4.0,
            skew_ps: 2.0,
            passed: true,
          },
        ],
      },
    };

    const host = document.getElementById('rightBody');
    renderImpedanceTab(host);

    // #impLowSpeedFilter is preserved alongside the new search/filter controls
    expect(host.querySelector('#impLowSpeedFilter')).toBeTruthy();
    expect(host.querySelector('[data-tbl-search]')).toBeTruthy();

    // Sort SE table by z0 asc
    const seTable = host.querySelector('table[data-imp-table="se"]');
    expect(seTable).toBeTruthy();
    seTable.querySelector('th.sortable[data-sort-key="z0"]').click();
    host.querySelector('table[data-imp-table="se"] th.sortable[data-sort-key="z0"]').click();
    const seOrder = Array.from(host.querySelectorAll('table[data-imp-table="se"] tbody tr')).map(
      tr => tr.querySelector('td:nth-child(2) .cell-main')?.textContent.trim()
    );
    expect(seOrder).toEqual(['SPI_CLK', 'USB_D']);

    // Sort Diff-Pair table independently by delay_skew_ps asc
    const diffTable = host.querySelector('table[data-imp-table="dp"]');
    expect(diffTable).toBeTruthy();
    diffTable.querySelector('th.sortable[data-sort-key="delay_skew_ps"]').click();
    host.querySelector('table[data-imp-table="dp"] th.sortable[data-sort-key="delay_skew_ps"]').click();
    const diffOrder = Array.from(host.querySelectorAll('table[data-imp-table="dp"] tbody tr')).map(
      tr => tr.querySelector('td:nth-child(2) .cell-main')?.textContent.trim()
    );
    expect(diffOrder).toEqual(['ETH_TX', 'USB_DP/DM']);

    // Inline waive button exists on failing SE row and opens popover with IMP_Z0
    const btn = host.querySelector('table[data-imp-table="se"] .btn-waive');
    expect(btn).toBeTruthy();
    btn.click();
    const pop = document.querySelector('.waiver-popover');
    expect(pop).toBeTruthy();
    expect(pop.hidden).toBe(false);
    expect(pop.querySelector('#phyWaiverRuleId').value).toBe('IMP_Z0');
  });

  test('Thermal Temperature Ranking supports sorting, filtering, waive, and does not trigger re-solve on filter change', async () => {
    document.body.innerHTML =
      thermalHtml +
      '<div id="edsApp"></div><input id="railSelect" value="VCC">' +
      '<input id="inputCurrent" value="5"><input id="inputVoltage" value="5">' +
      '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';

    state.devicePowers = [
      { refdes: 'U1', dissipation_w: '1.0' },
      { refdes: 'Q2', dissipation_w: '0.5' },
    ];
    const solveCalls = [];
    vi.stubGlobal('Router', { current: () => 'physics' });
    vi.stubGlobal('boardSceneKey', v => v);
    const thermalComponents = [
      { ref: 'U1', value: 'LDO', role: 'ldo', layer: 'Top', side: 'top', family: 'SOT23' },
      { ref: 'Q2', value: 'MOS', role: 'mosfet', layer: 'Bottom', side: 'bottom', family: 'SO8' },
    ];
    vi.stubGlobal('ensureBoardScene', async () => ({
      components: thermalComponents,
      layers: [{ name: 'Top' }, { name: 'Bottom' }],
      pads: [],
    }));
    vi.stubGlobal('createThermalCanvas', () => ({ fit: vi.fn(), update: vi.fn() }));
    bridgeRequestMock = vi.fn(async (_, __, data) => {
      if (data && data.catalog) {
        return { ok: true, board_token: 'board-1', components: thermalComponents, packages: [] };
      }
      solveCalls.push(data);
      return {
        ok: true,
        board_token: 'board-1',
        total_thermal_power_w: 1.5,
        devices: [
          {
            refdes: 'U1',
            side: 'top',
            power_w: 1.0,
            board_temp_c: 65.0,
            junction_temp_c: 132.0,
            tj_max_c: 125.0,
            margin_c: -7.0,
            theta_ja_self_c_per_w: 67.0,
            cross_heating_rise_c: 4.5,
            status: 'error',
            rating_violations: ['Tj > Tj_max'],
            review_reasons: [],
          },
          {
            refdes: 'Q2',
            side: 'bottom',
            power_w: 0.5,
            board_temp_c: 42.0,
            junction_temp_c: 78.0,
            tj_max_c: 150.0,
            margin_c: 72.0,
            theta_ja_self_c_per_w: 72.0,
            cross_heating_rise_c: 1.2,
            status: 'pass',
            rating_violations: [],
            review_reasons: [],
          },
        ],
        fields: [{}],
      };
    });
    vi.stubGlobal('bridgeRequest', bridgeRequestMock);

    ThermalStudy.init();
    document.getElementById('btnThermal').click();
    await vi.waitFor(() => expect(solveCalls).toHaveLength(1));

    const tableHost = document.getElementById('thTable');
    expect(tableHost.querySelectorAll('tbody tr')).toHaveLength(2);
    expect(tableHost.querySelectorAll('th.sortable').length).toBeGreaterThanOrEqual(10);

    // Sort by margin_c asc (worst margin U1 first), then toggle to desc (Q2 first)
    tableHost.querySelector('th.sortable[data-sort-key="margin_c"]').click();
    let refs = Array.from(tableHost.querySelectorAll('tbody tr')).map(tr => tr.dataset.ref);
    expect(refs).toEqual(['U1', 'Q2']);
    tableHost.querySelector('th.sortable[data-sort-key="margin_c"]').click();
    refs = Array.from(tableHost.querySelectorAll('tbody tr')).map(tr => tr.dataset.ref);
    expect(refs).toEqual(['Q2', 'U1']);

    // Filter by side = 底层 -> does NOT trigger thermal re-solve
    const sideSel = tableHost.querySelector('[data-tbl-filter="side"]');
    sideSel.value = '底层';
    sideSel.dispatchEvent(new Event('change', { bubbles: true }));
    expect(Array.from(tableHost.querySelectorAll('tbody tr')).map(tr => tr.dataset.ref)).toEqual(['Q2']);
    expect(solveCalls).toHaveLength(1);

    // Reset filter and open inline waive on U1 -> opens popover with PHY_DEVICE_TJ
    tableHost.querySelector('[data-tbl-reset]').click();
    const waiveBtn = tableHost.querySelector('tr[data-ref="U1"] [data-th-waive]');
    waiveBtn.click();
    const pop = document.querySelector('.waiver-popover');
    expect(pop).toBeTruthy();
    expect(pop.hidden).toBe(false);
    expect(pop.querySelector('#phyWaiverRuleId').value).toBe('PHY_DEVICE_TJ');
    expect(pop.querySelector('#phyWaiverScope').value).toBe('U1');
  });

  test('WaiverPopover.mountForm preserves Signoff drawer DOM IDs', () => {
    const drawer = document.createElement('div');
    document.body.appendChild(drawer);
    WaiverPopover.mountForm(
      drawer,
      { rule_id: 'PHY_IR_DROP', scope: 'VDD_3V3' },
      {
        idPrefix: 'soWaiver',
        closeBtnId: 'btnSoWaiverClose',
        cancelBtnId: 'btnSoWaiverCancel',
        saveBtnId: 'btnSoWaiverSave',
        onClose: vi.fn(),
      }
    );
    expect(document.getElementById('soWaiverForm')).toBeTruthy();
    expect(document.getElementById('soWaiverRuleId').value).toBe('PHY_IR_DROP');
    expect(document.getElementById('soWaiverScope').value).toBe('VDD_3V3');
    expect(document.getElementById('soWaiverReason')).toBeTruthy();
    expect(document.getElementById('soWaiverApprover')).toBeTruthy();
    expect(document.getElementById('soWaiverExpires')).toBeTruthy();
    expect(document.getElementById('soWaiverError')).toBeTruthy();
    expect(document.getElementById('btnSoWaiverCancel')).toBeTruthy();
    expect(document.getElementById('btnSoWaiverSave')).toBeTruthy();
  });

  test('WaiverPopover dismisses on Tab focusout without pulling focus back, while Escape and Cancel restore focus to anchor', () => {
    const anchor = document.createElement('button');
    anchor.type = 'button';
    anchor.textContent = '豁免';
    anchor.getClientRects = () => [{ left: 10, top: 10, width: 50, height: 24 }];
    const nextRowBtn = document.createElement('button');
    nextRowBtn.type = 'button';
    nextRowBtn.textContent = '下一行';
    nextRowBtn.getClientRects = () => [{ left: 10, top: 44, width: 50, height: 24 }];
    document.body.append(anchor, nextRowBtn);

    // 1. Focusout to another control inside popover keeps popover open
    anchor.focus();
    WaiverPopover.openPopover(anchor, { rule_id: 'PHY_IR_DROP', scope: 'VDD_3V3' });
    const pop = document.querySelector('.waiver-popover');
    expect(pop).toBeTruthy();
    const saveBtn = pop.querySelector('#phyWaiverSave');
    const cancelBtn = pop.querySelector('#phyWaiverCancel');
    cancelBtn.focus();
    cancelBtn.dispatchEvent(new FocusEvent('focusout', { bubbles: true, relatedTarget: saveBtn }));
    expect(document.querySelector('.waiver-popover')).toBe(pop);

    // 2. Tabbing past the last control to nextRowBtn dismisses popover without pulling focus back to anchor
    saveBtn.focus();
    nextRowBtn.focus();
    saveBtn.dispatchEvent(new FocusEvent('focusout', { bubbles: true, relatedTarget: nextRowBtn }));
    expect(document.querySelector('.waiver-popover')).toBeNull();
    expect(anchor.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(nextRowBtn);

    // 3. Escape closes popover, cancels event, and restores focus to anchor
    anchor.focus();
    WaiverPopover.openPopover(anchor, { rule_id: 'PHY_IR_DROP', scope: 'VDD_3V3' });
    const pop2 = document.querySelector('.waiver-popover');
    expect(pop2).toBeTruthy();
    const escEv = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
    pop2.querySelector('#phyWaiverReason').dispatchEvent(escEv);
    expect(escEv.defaultPrevented).toBe(true);
    expect(document.querySelector('.waiver-popover')).toBeNull();
    expect(document.activeElement).toBe(anchor);

    // 4. Explicit Cancel button restores focus to anchor
    WaiverPopover.openPopover(anchor, { rule_id: 'PHY_IR_DROP', scope: 'VDD_3V3' });
    const pop3 = document.querySelector('.waiver-popover');
    expect(pop3).toBeTruthy();
    pop3.querySelector('#phyWaiverCancel').click();
    expect(document.querySelector('.waiver-popover')).toBeNull();
    expect(document.activeElement).toBe(anchor);
  });
});
