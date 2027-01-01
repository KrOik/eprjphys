import { beforeEach, describe, expect, it, vi } from 'vitest';
import thermalPanelHtml from '../iframe/src/html/physics_thermal.html?raw';
import {
  state,
  downloadTextBlob,
  PhysicsExport,
  exportPhysicsHeatmapPng,
  exportPhysicsHtmlReport,
  syncPhysicsCanvasExportButton,
  renderRightPane,
  ThermalStudy,
  mocks,
} from 'panel:physics-export';

const realDownloadTextBlob = downloadTextBlob;

function createMockCanvasContext() {
  const ops = [];
  const gradStops = [];
  return {
    ops,
    gradStops,
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    font: '',
    textAlign: 'left',
    textBaseline: 'alphabetic',
    fillRect: vi.fn((...a) => ops.push(['fillRect', ...a])),
    strokeRect: vi.fn((...a) => ops.push(['strokeRect', ...a])),
    drawImage: vi.fn((...a) => ops.push(['drawImage', ...a])),
    beginPath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    stroke: vi.fn(),
    fillText: vi.fn((text, x, y) => ops.push(['fillText', String(text), x, y])),
    createLinearGradient: vi.fn(() => ({
      addColorStop: vi.fn((t, c) => gradStops.push([t, c])),
    })),
  };
}

function setupPhysicsDom() {
  document.body.innerHTML = `
    <select id="railSelect"><option value="+3V3" selected>+3V3</option></select>
    <input id="chkHidePassed" type="checkbox" />
    <div id="rightBody"></div>
    <canvas id="heatmapCanvas" width="320" height="200"></canvas>
    <button id="btnCanvasExportPng" type="button" disabled>导出 PNG</button>
    <span id="legendMin">0.00 mV</span>
    <span id="legendMax">42.80 mV</span>
  `;
}

describe('PhysicsExport shared utilities', () => {
  let showBannerSpy;
  beforeEach(() => {
    document.body.innerHTML = '';
    showBannerSpy = vi.fn();
    vi.stubGlobal('showBanner', showBannerSpy);
    mocks.downloadTextBlob = vi.fn();
  });

  it('escapes RFC 4180 CSV cells, prepends UTF-8 BOM, and neutralizes formula prefixes while keeping numbers numeric', () => {
    expect(PhysicsExport.neutralizeFormulaCell(-12.5)).toBe('-12.5');
    expect(PhysicsExport.neutralizeFormulaCell('-12.5')).toBe('-12.5');
    expect(PhysicsExport.neutralizeFormulaCell('=SUM(A1:A2)')).toBe("'=SUM(A1:A2)");
    expect(PhysicsExport.neutralizeFormulaCell('+3V3')).toBe("'+3V3");
    expect(PhysicsExport.neutralizeFormulaCell('@cmd')).toBe("'@cmd");
    expect(PhysicsExport.neutralizeFormulaCell('-1+1')).toBe("'-1+1");
    expect(PhysicsExport.neutralizeFormulaCell('\t=1+1')).toBe("'\t=1+1");

    const csv = PhysicsExport.buildCsvString(
      ['net', 'drop_mv', 'note'],
      [
        ['+3V3', 42.8, 'Widen "trace", check\nvia'],
        ['GND', -3.25, '=HYPERLINK("http://evil")'],
      ]
    );
    expect(csv.startsWith('\uFEFF')).toBe(true);
    expect(csv).toContain("'+3V3,42.8,\"Widen \"\"trace\"\", check\nvia\"\r\n");
    expect(csv).toContain("GND,-3.25,\"'=HYPERLINK(\"\"http://evil\"\")\"\r\n");
  });

  it('routes CSV downloads through downloadTextBlob and preserves watermark injection', () => {
    const capturedBlobs = [];
    const origCreateObjectURL = globalThis.URL.createObjectURL;
    const origRevokeObjectURL = globalThis.URL.revokeObjectURL;
    const origClick = HTMLAnchorElement.prototype.click;
    globalThis.URL.createObjectURL = vi.fn((blob) => {
      capturedBlobs.push(blob);
      return 'blob:mock-csv';
    });
    globalThis.URL.revokeObjectURL = vi.fn();
    HTMLAnchorElement.prototype.click = vi.fn();
    const wmSpy = vi.fn((content) => content + '#wm');
    const prevDownload = mocks.downloadTextBlob;
    mocks.downloadTextBlob = realDownloadTextBlob;
    vi.stubGlobal('prepareWatermarkedDownload', wmSpy);

    try {
      const res = PhysicsExport.exportCsv({
        headers: ['col1', 'col2'],
        rows: [['U1', 12.3]],
        filename: 'test_wm.csv',
      });
      expect(res.rowCount).toBe(1);
      expect(wmSpy).toHaveBeenCalledTimes(1);
      expect(wmSpy.mock.calls[0][1]).toBe('test_wm.csv');
      expect(capturedBlobs).toHaveLength(1);
      expect(showBannerSpy).toHaveBeenCalledWith(expect.stringContaining('test_wm.csv'), 'ok');
      expect(showBannerSpy).toHaveBeenCalledWith(expect.stringContaining('1 行'), 'ok');
    } finally {
      mocks.downloadTextBlob = prevDownload;
      globalThis.URL.createObjectURL = origCreateObjectURL;
      globalThis.URL.revokeObjectURL = origRevokeObjectURL;
      HTMLAnchorElement.prototype.click = origClick;
    }
  });

  it('composites heatmap canvas with color scale legend and metadata footer into PNG snapshot', async () => {
    setupPhysicsDom();
    const srcCanvas = document.getElementById('heatmapCanvas');
    const mockCtx = createMockCanvasContext();
    const origCreateElement = document.createElement.bind(document);
    const createdCanvases = [];
    vi.spyOn(document, 'createElement').mockImplementation((tag) => {
      const el = origCreateElement(tag);
      if (String(tag).toLowerCase() === 'canvas') {
        el.getContext = vi.fn(() => mockCtx);
        el.toBlob = vi.fn((cb) => cb(new Blob(['png'], { type: 'image/png' })));
        el.toDataURL = vi.fn(() => 'data:image/png;base64,AAAA');
        createdCanvases.push(el);
      }
      return el;
    });
    const origCreateObjectURL = globalThis.URL.createObjectURL;
    const origRevokeObjectURL = globalThis.URL.revokeObjectURL;
    const origClick = HTMLAnchorElement.prototype.click;
    globalThis.URL.createObjectURL = vi.fn(() => 'blob:mock-png');
    globalThis.URL.revokeObjectURL = vi.fn();
    HTMLAnchorElement.prototype.click = vi.fn();

    try {
      const out = await PhysicsExport.exportCanvasPngSnapshot({
        canvas: srcCanvas,
        filename: 'eprjphys_3V3_top_drop_mv.png',
        dpr: 1,
        legend: {
          visible: true,
          minLabel: '0.00 mV',
          maxLabel: '42.80 mV',
          unit: 'mV',
          colorRamp: (t) => [Math.round(t * 255), 100, 200],
        },
        metadata: ['网络: +3V3', '铜层: 顶层', '模式: 压降 (mV)', '范围: 0.00 mV ~ 42.80 mV'],
      });
      expect(out).not.toBeNull();
      expect(out.width).toBeGreaterThan(srcCanvas.width);
      expect(out.height).toBeGreaterThan(srcCanvas.height);
      expect(mockCtx.drawImage).toHaveBeenCalledWith(srcCanvas, 0, 0, 320, 200);
      expect(mockCtx.gradStops.length).toBeGreaterThanOrEqual(16);
      const texts = mockCtx.ops.filter((op) => op[0] === 'fillText').map((op) => op[1]);
      expect(texts).toContain('42.80 mV');
      expect(texts).toContain('0.00 mV');
      expect(texts.some((t) => t.includes('网络: +3V3') && t.includes('铜层: 顶层'))).toBe(true);
      expect(showBannerSpy).toHaveBeenCalledWith(
        expect.stringContaining(`${out.width}×${out.height} px`),
        'ok'
      );
    } finally {
      globalThis.URL.createObjectURL = origCreateObjectURL;
      globalThis.URL.revokeObjectURL = origRevokeObjectURL;
      HTMLAnchorElement.prototype.click = origClick;
    }
  });

  it('serializes derating SVG with xmlns, background rect, and resolved CSS variables', () => {
    document.body.innerHTML = `
      <svg id="derateSvg" viewBox="0 0 460 132">
        <line x1="42" y1="14" x2="42" y2="108" stroke="currentColor" />
        <path d="M42,20 L400,108" stroke="var(--verdict-warn)" fill="none" />
      </svg>
    `;
    const svg = document.getElementById('derateSvg');
    const res = PhysicsExport.exportSvgAsSvg(svg, 'eprjphys_derating_U1.svg');
    expect(res).not.toBeNull();
    expect(res.svg).toContain('xmlns="http://www.w3.org/2000/svg"');
    expect(res.svg).toContain('<rect');
    expect(res.svg).not.toContain('var(--verdict-warn)');
    expect(mocks.downloadTextBlob).toHaveBeenCalledWith(
      expect.stringContaining('<?xml version="1.0"'),
      'eprjphys_derating_U1.svg',
      'image/svg+xml;charset=utf-8'
    );
  });
});

describe('Core Physics six tables CSV export', () => {
  let showBannerSpy;
  beforeEach(() => {
    setupPhysicsDom();
    showBannerSpy = vi.fn();
    vi.stubGlobal('showBanner', showBannerSpy);
    vi.stubGlobal('updateRailsTabBadge', vi.fn());
    vi.stubGlobal('handleExportComparisonHtml', vi.fn());
    vi.stubGlobal('handleScanAllRails', vi.fn());
    vi.stubGlobal('handleRescanImpedance', vi.fn());
    mocks.downloadTextBlob = vi.fn();
    state.filename = 'demo_board.kicad_pcb';
    state.boardToken = '';
    state.hidePassed = false;
    state.overviewFindingFilter = 'all';
    state.activeTarget = null;
    state.analysisProgress = null;
    state.comparisonResult = null;
    state.lowSpeedNetFilter = '';
    state.railScanSort = { key: 'rank', dir: 'asc' };
    state.analysis = {
      summary: { net: '+3V3', health_level: 'error', overloaded_vias_count: 1, split_crossings_count: 2 },
      findings: [
        { id: 'f1', severity_level: 'error', category: 'ir_drop', rule: '压降超标', net: '+3V3', layer: 'F.Cu', title: 'U3 压降过高', explanation: '42.8 mV', x_mm: 64.2, y_mm: 38.1, fix_suggestion: '加宽走线' },
        { id: 'f2', severity_level: 'ok', category: 'via', rule: '过孔通过', net: '+3V3', layer: 'F.Cu', title: 'V2 正常', explanation: '通过', x_mm: 10.0, y_mm: 12.0 },
      ],
      hotspots: [
        { rank: 1, severity_level: 'error', layer: 'F.Cu', drop_mv: 42.8, current_density_a_mm2: 38.4, temp_c: 68.5, x_mm: 64.2, y_mm: 38.1, title: 'U3 pin 14 瓶颈', fix_suggestion: '加宽至 0.45mm' },
        { rank: 2, severity_level: 'ok', layer: 'B.Cu', drop_mv: 4.1, current_density_a_mm2: 8.2, temp_c: 32.0, x_mm: 20.0, y_mm: 15.0, title: '正常区' },
      ],
      overloaded_vias: [
        { via_id: 'V1', status: 'OVERLOAD', severity_level: 'error', current_a: 1.4, max_current_a: 0.9, utilization: 1.555, drill_mm: 0.3, pad_mm: 0.6, estimated_temp_rise_c: 18.4, x_mm: 41.0, y_mm: 22.0, recommended_additional_vias: 2 },
        { via_id: 'V2', status: 'OK', severity_level: 'ok', current_a: 0.2, max_current_a: 0.9, utilization: 0.222, drill_mm: 0.3, pad_mm: 0.6, estimated_temp_rise_c: 1.2, x_mm: 11.0, y_mm: 12.0, recommended_additional_vias: 0 },
      ],
      return_path_violations: [
        { severity_level: 'error', net: 'USB_DP', layer: 'F.Cu', ref_layer: 'In1.Cu', kind: 'split_crossing', length_mm: 3.45, x_mm: 50.1, y_mm: 30.2, explanation: '跨地平面分割缝', fix_suggestion: '添加缝合电容' },
        { severity_level: 'warn', net: 'CLK_24M', layer: 'F.Cu', ref_layer: 'In1.Cu', kind: 'antipad_void', length_mm: 1.25, x_mm: 18.0, y_mm: 24.0, explanation: '经过过孔挖空区' },
      ],
      impedance: {
        single_ended_checks: [
          { net: 'CLK_24M', layer: 'F.Cu', topology: 'microstrip', width_mm: 0.15, z0_ohm: 61.2, target_z0_ohm: 50.0, deviation_pct: 22.4, length_mm: 32.5, delay_ps: 215.0, passed: false, fix_suggestion: '加宽至 0.22mm' },
          { net: 'SPI_SCK', layer: 'F.Cu', topology: 'microstrip', width_mm: 0.22, z0_ohm: 50.4, target_z0_ohm: 50.0, deviation_pct: 0.8, length_mm: 18.0, delay_ps: 118.0, passed: true },
        ],
        diff_pair_checks: [
          { pair_name: 'USB_D', pos_net: 'USB_DP', neg_net: 'USB_DM', layer: 'F.Cu', width_mm: 0.18, gap_mm: 0.15, z_diff_ohm: 98.5, target_z_diff_ohm: 90.0, deviation_pct: 9.4, length_skew_mm: 0.45, delay_skew_ps: 3.0, max_skew_ps: 2.0, passed: false, fix_suggestion: '调整等长绕线' },
        ],
      },
    };
    state.railScanReport = {
      rails: [
        { rank: 1, net: '+3V3', nominal_voltage_v: 3.3, current_a: 2.5, max_drop_mv: 42.8, voltage_drop_pct: 1.3, max_drop_limit_mv: 99.0, peak_j_a_per_mm2: 38.4, peak_temp_c: 68.5, peak_temp_rise_c: 43.5, via_max_utilization: 1.55, overloaded_vias_count: 1, severity_level: 'error' },
        { rank: 2, net: '+5V0', nominal_voltage_v: 5.0, current_a: 1.0, max_drop_mv: 12.1, voltage_drop_pct: 0.24, max_drop_limit_mv: 150.0, peak_j_a_per_mm2: 14.0, peak_temp_c: 39.2, peak_temp_rise_c: 14.2, via_max_utilization: 0.4, overloaded_vias_count: 0, severity_level: 'ok' },
      ],
    };
  });

  it('exports Overview, Hotspots, Overloaded Vias, Return-Path Splits, All-Rails Scan, and Impedance CSVs while respecting hidePassed', () => {
    // 1. Overview (hidePassed = true -> only 1 error row)
    state.hidePassed = true;
    state.activeRightTab = 'overview';
    renderRightPane();
    document.getElementById('btnExportOverviewCsv').click();
    expect(mocks.downloadTextBlob).toHaveBeenLastCalledWith(
      expect.stringContaining('severity,category,object,layer,title,summary,x_mm,y_mm,fix_suggestion'),
      'eprjphys_3V3_overview.csv',
      'text/csv;charset=utf-8'
    );
    const ovCsv = mocks.downloadTextBlob.mock.calls.at(-1)[0];
    expect(ovCsv).toContain('U3 压降过高');
    expect(ovCsv).not.toContain('V2 正常');

    // 2. Hotspots (hidePassed = true -> only rank 1)
    state.activeRightTab = 'hotspots';
    renderRightPane();
    document.getElementById('btnExportHotspotsCsv').click();
    const hsCsv = mocks.downloadTextBlob.mock.calls.at(-1)[0];
    expect(hsCsv).toContain('rank,severity,layer,drop_mv,current_density_a_mm2,temp_c');
    expect(hsCsv).toContain('42.8,38.4,68.5');
    expect(hsCsv).not.toContain('正常区');

    // 3. Overloaded Vias (hidePassed = true -> only V1)
    state.activeRightTab = 'vias';
    renderRightPane();
    document.getElementById('btnExportViasCsv').click();
    const viaCsv = mocks.downloadTextBlob.mock.calls.at(-1)[0];
    expect(viaCsv).toContain('via_id,status,current_a,max_current_a,utilization_pct');
    expect(viaCsv).toContain('V1,OVERLOAD,1.4,0.9,155.5,0.3,0.6,18.4');
    expect(viaCsv).not.toContain('V2,');

    // 4. Return-Path Splits (all 2 rows)
    state.activeRightTab = 'splits';
    renderRightPane();
    document.getElementById('btnExportSplitsCsv').click();
    const spCsv = mocks.downloadTextBlob.mock.calls.at(-1)[0];
    expect(spCsv).toContain('severity,net,layer,ref_layer,kind,length_mm,x_mm,y_mm');
    expect(spCsv).toContain('USB_DP');
    expect(spCsv).toContain('3.45');

    // 5. All-Rails Scan
    state.activeRightTab = 'rails';
    renderRightPane();
    document.getElementById('btnExportRailsCsv').click();
    const railsCsv = mocks.downloadTextBlob.mock.calls.at(-1)[0];
    expect(railsCsv).toContain('rank,status,net,nominal_voltage_v,current_a,max_drop_mv');
    expect(railsCsv).toContain("'+3V3,3.3,2.5,42.8");
    expect(railsCsv).toContain("'+5V0,5,1,12.1");

    // 6. Single-Ended & Differential Impedance (hidePassed = true -> excludes passing SPI_SCK)
    state.activeRightTab = 'impedance';
    renderRightPane();
    document.getElementById('btnExportSeImpedanceCsv').click();
    const seCsv = mocks.downloadTextBlob.mock.calls.at(-1)[0];
    expect(seCsv).toContain('result,net,layer,topology,width_mm,z0_ohm,target_z0_ohm,deviation_pct');
    expect(seCsv).toContain('CLK_24M');
    expect(seCsv).not.toContain('SPI_SCK');

    document.getElementById('btnExportDpImpedanceCsv').click();
    const dpCsv = mocks.downloadTextBlob.mock.calls.at(-1)[0];
    expect(dpCsv).toContain('result,pair_name,pos_net,neg_net,layer,width_mm,gap_mm,z_diff_ohm');
    expect(dpCsv).toContain('USB_D,USB_DP,USB_DM');
  });

  it('notes in the status banner when Return-Path Splits exports only loaded rows of a paginated list', async () => {
    state.boardToken = 'tok_paginated';
    state.analysis.summary.counts = { splits: { total: 120 } };
    vi.stubGlobal('bridgeRequest', vi.fn().mockResolvedValue({
      items: [
        { severity_level: 'error', net: 'USB_DP', layer: 'F.Cu', ref_layer: 'In1.Cu', kind: 'split_crossing', length_mm: 2.1, x_mm: 10, y_mm: 20 },
      ],
      total: 120,
      available: 120,
      has_more: true,
      kinds: { split_crossing: '跨分割' },
      nets: ['USB_DP'],
    }));
    state.activeRightTab = 'splits';
    renderRightPane();
    await new Promise((r) => setTimeout(r, 0));
    document.getElementById('btnExportSplitsCsv').click();
    expect(showBannerSpy).toHaveBeenLastCalledWith(
      expect.stringContaining('仅导出当前已加载的 1 / 120 条分页结果'),
      'ok'
    );
  });

  it('warns instead of exporting when no analysis or plot exists for heatmap PNG', async () => {
    state.analysis = null;
    state.plotRect = null;
    const res = await exportPhysicsHeatmapPng();
    expect(res).toBeNull();
    expect(showBannerSpy).toHaveBeenCalledWith(expect.stringContaining('热图快照'), 'warn');
  });
});

describe('Thermal Study PNG, CSV, and Derating exports', () => {
  it('disables export controls before solve and exports Thermal PNG, Ranking CSV, Cooling CSV, and Derating SVG after solve', async () => {
    document.body.innerHTML = thermalPanelHtml +
      '<div id="edsApp"></div><input id="railSelect" value="+3V3">' +
      '<input id="inputCurrent" value="2.5"><input id="inputVoltage" value="3.3">' +
      '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
    const showBannerSpy = vi.fn();
    vi.stubGlobal('showBanner', showBannerSpy);
    mocks.downloadTextBlob = vi.fn();
    Object.assign(state, {
      filename: 'thermal_demo.kicad_pcb',
      boardToken: 'tok_th_export',
      boardDirty: false,
      devicePowers: [{ refdes: 'U4', dissipation_w: '1.2' }],
    });
    vi.stubGlobal('Bus', { on: vi.fn() });
    vi.stubGlobal('Router', { current: () => 'physics' });
    vi.stubGlobal('boardSceneKey', (v) => v);
    const component = { ref: 'U4', value: 'LDO', role: 'ldo', vin_v: 5, vout_v: 3.3, iq_a: 0.001, family: 'SOT23' };
    vi.stubGlobal('ensureBoardScene', async () => ({ components: [component], layers: [{ name: 'F.Cu', display_name: '顶层' }], pads: [] }));

    let solvedField = false;
    const thCanvas = document.getElementById('thCanvas');
    thCanvas.width = 300;
    thCanvas.height = 180;
    vi.stubGlobal('createThermalCanvas', () => ({
      fit: vi.fn(),
      update: vi.fn((_b, data) => {
        solvedField = Boolean(data && Array.isArray(data.fields) && data.fields.length);
      }),
      getExportContext: () => ({
        canvas: thCanvas,
        hasField: solvedField,
        scaleLow: 25.0,
        scaleHigh: 78.4,
        scaleLog: false,
        colorRamp: (t) => [Math.round(t * 255), 80, 120],
        layerName: 'F.Cu',
      }),
    }));

    const calls = [];
    vi.stubGlobal('bridgeRequest', async (_url, _method, data) => {
      if (data.catalog) return { ok: true, board_token: 'tok_th_export', components: [component], packages: [] };
      calls.push(data);
      return {
        ok: true,
        board_token: 'tok_th_export',
        solved_ambient_c: 25.0,
        min_temp_c: 25.0,
        peak_temp_c: 78.4,
        total_thermal_power_w: 1.2,
        devices: [
          {
            refdes: 'U4',
            power_w: 1.2,
            board_temp_c: 64.5,
            junction_temp_c: 92.3,
            margin_c: 32.7,
            tj_max_c: 125,
            theta_ja_self_c_per_w: 56.1,
            cross_heating_rise_c: 3.4,
            max_power_at_ambient_w: 1.78,
            max_ambient_at_power_c: 57.7,
            derating_mode: 'load',
            derating_curve: [
              { ambient_c: 25, max_power_w: 1.78, load_ratio_pct: 100 },
              { ambient_c: 85, max_power_w: 0.71, load_ratio_pct: 59 },
              { ambient_c: 125, max_power_w: 0.0, load_ratio_pct: 0 },
            ],
          },
        ],
        fields: [{ layer: 'F.Cu', temp_c: [25.0, 78.4] }],
      };
    });

    // Before solve: export buttons are disabled
    expect(document.getElementById('thExportPng').disabled).toBe(true);
    expect(document.getElementById('thExportReport').disabled).toBe(true);
    expect(document.getElementById('thExportTable').disabled).toBe(true);

    ThermalStudy.init();
    document.getElementById('btnThermal').click();
    await vi.waitFor(() => expect(calls).toHaveLength(1));

    // After solve: PNG, Report, and Ranking CSV buttons are enabled
    expect(document.getElementById('thExportPng').disabled).toBe(false);
    expect(document.getElementById('thExportReport').disabled).toBe(false);
    expect(document.getElementById('thExportTable').disabled).toBe(false);
    expect(document.getElementById('thExportTable').textContent).toBe('导出 CSV');

    // 1. Export Temperature Ranking CSV
    document.getElementById('thExportTable').click();
    const rankCsv = mocks.downloadTextBlob.mock.calls.at(-1)[0];
    expect(mocks.downloadTextBlob.mock.calls.at(-1)[1]).toBe('eprjphys_thermal_demo.kicad_pcb_thermal_ranking.csv');
    expect(rankCsv).toContain('rank,refdes,name,side,package_family,power_w,board_temp_c,board_temp_rise_c,junction_temp_c,margin_c');
    expect(rankCsv).toContain('1,U4');
    expect(rankCsv).toContain('64.5');
    expect(rankCsv).toContain('92.3');

    // 2. Switch to Cooling tab (forced air) and export Cooling CSV
    document.getElementById('thAutoSolve').checked = false;
    document.getElementById('thConvection').value = 'forced';
    document.getElementById('thConvection').dispatchEvent(new Event('change', { bubbles: true }));
    document.querySelector('#thRank button[data-table="cooling"]').click();
    expect(document.getElementById('thExportTable').disabled).toBe(false);
    document.getElementById('thExportTable').click();
    const coolCsv = mocks.downloadTextBlob.mock.calls.at(-1)[0];
    expect(mocks.downloadTextBlob.mock.calls.at(-1)[1]).toBe('eprjphys_thermal_demo.kicad_pcb_thermal_cooling.csv');
    expect(coolCsv).toContain('scope,measure,parameters');
    expect(coolCsv).toContain('强制风冷');

    // 3. Switch to Derating tab and export SVG
    document.querySelector('#thRank button[data-table="derating"]').click();
    expect(document.getElementById('thExportTable').textContent).toBe('导出 PNG');
    expect(document.getElementById('thExportDeratingSvg').hidden).toBe(false);
    expect(document.getElementById('thExportDeratingSvg').disabled).toBe(false);
    document.getElementById('thExportDeratingSvg').click();
    const svgOut = mocks.downloadTextBlob.mock.calls.at(-1)[0];
    expect(mocks.downloadTextBlob.mock.calls.at(-1)[1]).toContain('_derating_');
    expect(svgOut).toContain('xmlns="http://www.w3.org/2000/svg"');

    // 4. Export Thermal Heatmap PNG with temperature legend and ambient/convection metadata
    const mockCtx = createMockCanvasContext();
    const origCreateElement = document.createElement.bind(document);
    vi.spyOn(document, 'createElement').mockImplementation((tag) => {
      const el = origCreateElement(tag);
      if (String(tag).toLowerCase() === 'canvas') {
        el.getContext = vi.fn(() => mockCtx);
        el.toBlob = vi.fn((cb) => cb(new Blob(['png'], { type: 'image/png' })));
      }
      return el;
    });
    const origCreateObjectURL = globalThis.URL.createObjectURL;
    const origRevokeObjectURL = globalThis.URL.revokeObjectURL;
    const origClick = HTMLAnchorElement.prototype.click;
    globalThis.URL.createObjectURL = vi.fn(() => 'blob:mock-th-png');
    globalThis.URL.revokeObjectURL = vi.fn();
    HTMLAnchorElement.prototype.click = vi.fn();
    try {
      document.getElementById('thExportPng').click();
      await vi.waitFor(() => expect(showBannerSpy).toHaveBeenCalledWith(expect.stringContaining('_thermal_F.Cu.png'), 'ok'));
      const texts = mockCtx.ops.filter((op) => op[0] === 'fillText').map((op) => op[1]);
      expect(texts.some((t) => t.includes('环境: 25.0 °C') && t.includes('对流:'))).toBe(true);
    } finally {
      globalThis.URL.createObjectURL = origCreateObjectURL;
      globalThis.URL.revokeObjectURL = origRevokeObjectURL;
      HTMLAnchorElement.prototype.click = origClick;
    }

    // 5. Export unified HTML report from Thermal Study toolbar menu (coupled=true)
    const prevBridge = globalThis.bridgeRequest;
    const reportReqs = [];
    vi.stubGlobal('bridgeRequest', async (path, method, body) => {
      reportReqs.push({ path, method, body });
      if (path === '/api/v1/report/physics') {
        return {
          ok: true,
          filename: 'eprjphys_report_thermal_demo_VCC_3V3.html',
          html: '<!doctype html><html><body><button id="btn-print-report">打印 / PDF</button></body></html>',
        };
      }
      return prevBridge(path, method, body);
    });
    document.getElementById('thExportReport').click();
    expect(document.getElementById('thReportExportMenu').hidden).toBe(false);
    document.getElementById('thExportReportHtml').click();
    await vi.waitFor(() => expect(reportReqs).toHaveLength(1));
    expect(reportReqs[0].path).toBe('/api/v1/report/physics');
    expect(reportReqs[0].method).toBe('POST');
    expect(reportReqs[0].body.board_token).toBe('tok_th_export');
    expect(reportReqs[0].body.coupled).toBe(true);
    expect(reportReqs[0].body.format).toBe('json');
    expect(document.getElementById('thReportExportMenu').hidden).toBe(true);
    expect(mocks.downloadTextBlob).toHaveBeenLastCalledWith(
      expect.stringContaining('btn-print-report'),
      'eprjphys_report_thermal_demo_VCC_3V3.html',
      'text/html;charset=utf-8'
    );
    expect(document.getElementById('thExportReport').disabled).toBe(false);
  });
});

describe('Unified HTML / Print PDF report export', () => {
  let showBannerSpy;
  let showErrorBannerSpy;

  beforeEach(() => {
    document.body.innerHTML = `
      <select id="railSelect"><option value="VDD_3V3" selected>VDD_3V3</option></select>
      <input id="inputVoltage" value="3.3" />
      <input id="inputCurrent" value="2.5" />
      <select id="dxSelect"><option value="0.5" selected>0.5</option></select>
      <button id="btnCanvasExportPng" type="button" disabled>导出 PNG</button>
      <button id="btnCanvasExportReport" type="button" disabled>导出报告 ▾</button>
      <div id="phyReportExportMenu" hidden>
        <button id="btnCanvasExportReportHtml" type="button" data-report-action="html">导出 HTML 报告</button>
        <button id="btnCanvasExportReportPdf" type="button" data-report-action="print">打印 / 另存 PDF</button>
      </div>
    `;
    showBannerSpy = vi.fn();
    showErrorBannerSpy = vi.fn();
    vi.stubGlobal('showBanner', showBannerSpy);
    vi.stubGlobal('showErrorBanner', showErrorBannerSpy);
    mocks.downloadTextBlob = vi.fn();
    state.boardToken = 'tok_phy_rep';
    state.filename = 'demo_board.eprj3';
    state.analysis = {
      summary: { net: 'VDD_3V3', max_ir_drop_mv: 42.6 },
    };
  });

  it('enables #btnCanvasExportReport only when analysis exists and downloads HTML report from DC IR toolbar', async () => {
    state.analysis = null;
    syncPhysicsCanvasExportButton(false);
    expect(document.getElementById('btnCanvasExportReport').disabled).toBe(true);

    state.analysis = { summary: { net: 'VDD_3V3' } };
    syncPhysicsCanvasExportButton(true);
    expect(document.getElementById('btnCanvasExportReport').disabled).toBe(false);

    let resolveReq;
    const reqPromise = new Promise((r) => { resolveReq = r; });
    const bridgeSpy = vi.fn(() => reqPromise);
    vi.stubGlobal('bridgeRequest', bridgeSpy);

    const pending = exportPhysicsHtmlReport('html');
    expect(document.getElementById('btnCanvasExportReport').disabled).toBe(true);

    resolveReq({
      ok: true,
      filename: 'eprjphys_report_demo_board_VDD_3V3.html',
      html: '<!doctype html><html><body><button id="btn-print-report">打印 / PDF</button></body></html>',
    });
    const res = await pending;
    expect(res?.filename).toBe('eprjphys_report_demo_board_VDD_3V3.html');
    expect(bridgeSpy).toHaveBeenCalledWith(
      '/api/v1/report/physics',
      'POST',
      expect.objectContaining({
        board_token: 'tok_phy_rep',
        net: 'VDD_3V3',
        voltage_v: 3.3,
        current_a: 2.5,
        format: 'json',
      })
    );
    expect(mocks.downloadTextBlob).toHaveBeenCalledWith(
      expect.stringContaining('btn-print-report'),
      'eprjphys_report_demo_board_VDD_3V3.html',
      'text/html;charset=utf-8'
    );
    expect(document.getElementById('btnCanvasExportReport').disabled).toBe(false);
    expect(showBannerSpy).toHaveBeenCalledWith(expect.stringContaining('eprjphys_report_demo_board_VDD_3V3.html'), 'ok');
  });

  it('opens print preview tab in print mode and re-enables button with error banner on bridge failure', async () => {
    const fakeDoc = { open: vi.fn(), write: vi.fn(), close: vi.fn(), title: '' };
    const fakeWin = {
      document: fakeDoc,
      focus: vi.fn(),
      print: vi.fn(),
      addEventListener: vi.fn((ev, cb) => { if (ev === 'load') cb(); }),
    };
    const origOpen = window.open;
    window.open = vi.fn(() => fakeWin);
    try {
      vi.stubGlobal('bridgeRequest', vi.fn(async () => ({
        ok: true,
        filename: 'eprjphys_report_demo_board_VDD_3V3.html',
        html: '<!doctype html><html><body><button id="btn-print-report">打印 / PDF</button></body></html>',
      })));
      const res = await exportPhysicsHtmlReport('print');
      expect(res?.opened).toBe(true);
      expect(fakeDoc.write).toHaveBeenCalledWith(expect.stringContaining('btn-print-report'));
      await vi.waitFor(() => expect(fakeWin.print).toHaveBeenCalled());
    } finally {
      window.open = origOpen;
    }

    vi.stubGlobal('bridgeRequest', vi.fn(async () => {
      throw new Error('bridge offline');
    }));
    const failed = await exportPhysicsHtmlReport('html');
    expect(failed).toBeNull();
    expect(document.getElementById('btnCanvasExportReport').disabled).toBe(false);
    expect(showErrorBannerSpy).toHaveBeenCalledWith(expect.any(Error), '导出离线 HTML 报告失败');
  });
});
