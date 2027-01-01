import { beforeEach, describe, expect, test, vi } from 'vitest';
import { EDS, GndWorkbench, helpers as gndHelpers, state as gndModuleState } from 'panel:teardown-gnd';
import {
  FilterEsdCalc, FilterWorkbench, helpers as filterHelpers, state as filterModuleState,
} from 'panel:teardown-filter';

const flush = () => new Promise(resolve => setTimeout(resolve, 0));

const initialGndState = structuredClone(gndHelpers.gndState);

function resetGndState() {
  GndWorkbench.invalidate();
  for (const key of Object.keys(gndHelpers.gndState)) delete gndHelpers.gndState[key];
  Object.assign(gndHelpers.gndState, structuredClone(initialGndState));
}

function setupGnd(reply) {
  resetGndState();
  document.body.innerHTML =
    '<div id="gndPortListHost"></div>' +
    '<div id="gndChartsHost"></div>' +
    '<select id="gndMapModeSelect"></select>' +
    '<div id="gndReturnPreviewStrip"></div>' +
    '<button id="btnGndJumpRes" type="button"></button>' +
    '<div id="gndKpiResonance"></div>';

  const $ = id => document.getElementById(id);
  const messages = [];
  const requests = [];
  const titles = [];

  Object.assign(gndModuleState, { boardToken: 'board' });
  vi.stubGlobal('showBanner', (msg, _kind, options) => {
    messages.push(msg);
    titles.push(options?.title);
  });
  vi.stubGlobal('showErrorBanner', err => { throw err; });
  vi.stubGlobal('PerformanceGuard', {
    confirmBeforeSolve: async () => ({ allowed: true }),
    beginPerfTask: () => () => {},
    applyPayload: body => body,
    mergeRequestOptions: o => o,
  });
  vi.stubGlobal('bridgeRequest', async (url, method, body) => {
    expect(url).toBe('/api/v1/study/return/preview');
    expect(method).toBe('POST');
    expect(body.include_fields && body.full_sweep).toBeTruthy();
    requests.push(structuredClone(body));
    if (reply) return reply(body);
    return { ok: true, field_snapshots: { grid: { via_segments: [] } } };
  });

  // Nonzero origin, rectangular cells, increasing Y. The point at (21.91, 9.86)
  // falls on a blocked site. The nearest legal centre is one column to the right.
  const sites = Array.from({ length: 11 }, (_, i) => [2 * 32 + 2 + i * 2, 800, 800, 800]);
  sites.unshift([65, 800, 100, 800]);
  const grid = { nx: 32, ny: 6, dx_mm: 1, dy_mm: 0.5, origin_mm: [20, 8.6], cells: { Top: [65] } };
  const scan = {
    curves: {},
    frequencies_hz: [0, 1e6],
    local_returns: [{ net: 'CLK', layer: 'Top', suggested_stitching_via_mm: [21.9104, 9.864] }],
    field_snapshots: {
      grid,
      trial_vias: {
        rules: {},
        sites,
        outline_mm: {
          exterior: [[20, 8.6], [52, 8.6], [52, 11.6], [20, 11.6]],
          cutouts: [[[48, 9], [49, 9], [49, 10], [48, 10]]],
        },
      },
    },
  };
  Object.assign(gndHelpers.gndState, {
    identifiedToken: 'board',
    consoleTab: 'decaps',
    viewMode: 'matrix',
    scanResult: scan,
  });
  gndHelpers.renderPortList();
  $('gndPrevViaDrill').value = '0.3';
  return {
    wb: gndHelpers,
    $,
    requests,
    messages,
    titles,
    scan,
    add: async text => {
      $('gndPrevViaBatch').value = text;
      $('btnGndAddPreviewVia').click();
      await flush();
    },
  };
}

beforeEach(() => {
  document.body.innerHTML = '';
  resetGndState();
});

describe('ground return via and decoupling preview', () => {
  test('cap-only failures identify the attempted parameters in both the banner and strip', async () => {
    for (const field of ['capOverridesNf', 'capEsrOverridesMohm', 'capEslOverridesNh']) {
      const { wb, $, requests, messages, titles } = setupGnd(() => ({
        ok: false,
        rebuild_required: true,
        error: '1e6 Hz: Branch solve failed residual verification.',
      }));
      wb.gndState[field].C1 = 22;
      await wb.runReturnStudyPreview();
      expect(requests).toHaveLength(1);
      expect(titles.at(-1)).toBe('去耦电容试算失败');
      expect(messages.at(-1)).toMatch(/去耦电容.*寄生参数/);
      const strip = $('gndReturnPreviewStrip');
      expect(strip.getAttribute('role')).toBe('alert');
      expect(strip.innerHTML).toMatch(/去耦电容试算失败/);
      expect(strip.innerHTML).not.toMatch(/地孔|过孔|落点/);
    }
  });

  test('a rejected via remains a via error after rollback, including thrown bridge errors', async () => {
    for (const reject of [false, true]) {
      const { wb, add, titles, messages } = setupGnd(() => {
        const e = { ok: false, error_code: 'REBUILD_REQUIRED', error: 'Via needs new copper.' };
        if (reject) throw e;
        return e;
      });
      await add('22.5, 9.85');
      expect(wb.gndState.previewVias).toHaveLength(0);
      expect(titles.at(-1)).toBe('地回流过孔补偿试算失败');
      expect(messages.at(-1)).toMatch(/候选地孔坐标/);
    }
    const { wb, add, titles, messages } = setupGnd(() => ({
      ok: false,
      rebuild_required: true,
      error: 'Singular branch system.',
    }));
    wb.gndState.capEsrOverridesMohm.C1 = 85;
    await add('22.5, 9.85');
    expect(titles.at(-1)).toBe('地回流过孔与去耦电容试算失败');
    expect(messages.at(-1)).toMatch(/去耦电容.*候选地孔/);
  });

  test('peak KPI and jump describe the same AC sample and suppress unverified resonance', () => {
    const { wb, scan, $ } = setupGnd();
    let lastResonanceMetric = null;
    vi.spyOn(EDS, 'MetricAtom').mockImplementation(opts => {
      if (opts.id === 'gndKpiResonance') lastResonanceMetric = opts;
      return `<div id="${opts.id}"></div>`;
    });

    scan.frequencies_hz = [0, 1e6, 2e6, 5e6, 100e6];
    scan.curves.transfer_z = { series: [{ kind: 'self', values_mohm: [200, 1, 8, 3, 100] }] };
    scan.markers = { antiresonance_index: null, default_cursor_index: 1 };
    scan.summary = { balance_passed: true, gnd_peak_resonance_mhz: null, z_peak_self_mohm: 100 };
    const jump = $('btnGndJumpRes');

    wb.renderKpis();
    expect(jump.textContent).toBe('阻抗峰值');
    expect(jump.disabled).toBe(false);
    expect(lastResonanceMetric.metricKey).toBe('gnd_impedance_peak_mhz');
    expect(lastResonanceMetric.value).toBe(100);
    expect(lastResonanceMetric.termKey).toBeNull();

    scan.markers.impedance_peak_index = 4;
    scan.markers.antiresonance_index = 2;
    wb.renderKpis();
    expect(jump.textContent).toBe('反谐振峰');
    expect(lastResonanceMetric.value).toBe(2);
    expect(lastResonanceMetric.termKey).toBe('f_anti');
    expect(lastResonanceMetric.subtext).toMatch(/8\.0 mΩ/);

    scan.markers.antiresonance_index = 4;
    wb.renderKpis();
    expect(jump.textContent).toBe('阻抗峰值');

    scan.summary.balance_passed = false;
    wb.renderKpis();
    expect(jump.disabled).toBe(true);
    expect(lastResonanceMetric.value).toBeNull();
  });

  test('table to manual and one-click preview produce the same mm centre and use baseline after redraw', async () => {
    const manual = setupGnd();
    manual.wb.renderCurveCards();
    const text = manual.$('gndChartsHost').innerHTML.match(/21\.91, 9\.86/)[0];
    await manual.add('(' + text + ')');
    const via = manual.requests[0].candidate_vias[0];
    expect(via.x_mm).toBe(22.5);
    expect(via.y_mm).toBe(9.85);

    manual.wb.renderPortList();
    manual.$('gndPrevViaX').value = '24.45';
    manual.$('gndPrevViaY').value = '9.85';
    await manual.add('');
    expect(manual.requests[1].candidate_vias.map(v => v.x_mm)).toEqual([22.5, 24.5]);

    const auto = setupGnd();
    await auto.wb.toggleViaPlacement();
    expect(auto.requests[0].candidate_vias).toEqual([via]);
    expect(auto.wb.gndState.fieldView).toBe('delta');
    expect(auto.$('gndPortListHost').innerHTML).toMatch(/吸附偏移 0.59 mm/);
  });

  test('auto falls back to an enabled source and never bypasses drill and clearance limits', async () => {
    const { wb, scan, requests, messages, $, add } = setupGnd();
    scan.local_returns = [];
    scan.aggressors = [
      { enabled: false, x_mm: 28, y_mm: 9.85 },
      { enabled: true, x_mm: 24.5, y_mm: 9.85 },
    ];
    scan.field_snapshots.trial_vias.rules.min_via_drill_mm = 0.3048;
    $('gndPrevViaDrill').value = '0.30';
    await add('21.91, 9.86');
    expect(messages.at(-1)).toMatch(/最小孔径 0.3048/);
    await wb.toggleViaPlacement();
    expect(requests[0].candidate_vias[0].x_mm).toBe(24.5);
    expect(requests[0].candidate_vias[0].drill_mm).toBe(0.3048);
  });

  test('11 pasted pairs submit once, respecting existing and pending clearances', async () => {
    const { $, requests } = setupGnd();
    const text = [
      '(21.91, 9.86)', '（24.5，9.85）', '26.5 9.85', '28.5, 9.85',
      '30.5;9.85', '(32.5,9.85)', '34.5 9.85', '36.5 9.85', '38.5 9.85', '40.5 9.85', '42.5 9.85',
    ].map((v, i) => v + ['\n', '；', ', ', ' '][i % 4]).join('');
    const pasteEvent = new Event('paste', { bubbles: true, cancelable: true });
    pasteEvent.clipboardData = { getData: () => text };
    $('gndPrevViaX').dispatchEvent(pasteEvent);
    $('btnGndAddPreviewVia').click();
    await flush();
    expect(requests).toHaveLength(1);
    expect(requests[0].candidate_vias.map(v => v.x_mm)).toEqual(
      Array.from({ length: 11 }, (_, i) => 22.5 + 2 * i),
    );
  });

  test('scan, syntax, board cutout and grid errors remain distinct and atomic', async () => {
    const { wb, messages, requests, scan, add } = setupGnd();
    wb.gndState.scanResult = null;
    await add('bad');
    expect(messages.at(-1)).toMatch(/请先完成地回流扫描/);
    wb.gndState.scanResult = scan;
    for (const text of ['(21.91, 9.86', '12,3; 7', '21mm 9', '21,,9']) {
      await add(text);
      expect(messages.at(-1)).toMatch(/坐标文本格式无法解析/);
    }
    for (const point of ['48.5, 9.5', '21, 12', '-1, 9']) {
      await add('21.91,9.86; ' + point);
      expect(messages.at(-1)).toContain('第 2 组 (' + point + ')');
    }
    expect(requests).toHaveLength(0);
    expect(wb.gndState.previewVias).toHaveLength(0);
  });
});

describe('filter ESD port detection and workbench', () => {
  test('connector references own pins and protection, including shared VBUS and shield', () => {
    const nets = [
      'USB1_DP', 'USB1_DM', 'CC1', 'CC2', 'SBU1', 'SBU2', 'TX+', 'TX-', 'RX+', 'RX-', 'ID',
      'VBUS', 'GND', 'USB1_SHIELD',
    ];
    const board = {
      connectors: nets.map(net => ({ refdes: 'TYPEC1', nets: [net] })),
      components: [
        { ref: 'typec1', name: 'USB Type-C', pins: [{ net: 'usb1_dp' }] },
        { ref: 'D1', value: 'USBLC6-2SC6', nets: ['USB1_DP', 'USB1_DM', 'VBUS', 'GND'] },
        { ref: 'U1', value: 'USB PHY', nets },
      ],
      nets: [...nets, 'USB1_DPAIR'],
      rails: [{ net: 'VBUS', nominal_voltage_v: 5 }],
    };
    let ports = FilterEsdCalc.detectBoardExternalPorts(board);
    expect(ports).toHaveLength(1);
    expect(ports[0].profile.channelCount).toBe(11);
    expect(ports[0].protectionStatus).toBe('partial');
    expect(ports[0].protectedNets).toEqual(nets.slice(0, 2));

    board.components.push({ ref: 'J2', nets: ['USB2_DP', 'USB2_DM', 'VBUS', 'GND'] });
    ports = FilterEsdCalc.detectBoardExternalPorts(board);
    expect(ports).toHaveLength(2);
    expect(ports.find(p => p.sourceLabel === 'J2').protectionStatus).toBe('missing');

    const refs = ['USB1', 'USB2', 'J1', 'J2'];
    expect(
      FilterEsdCalc.detectBoardExternalPorts({
        components: refs.map(ref => ({ ref, nets: ['D+', 'D-', 'VBUS'] })),
      }).map(p => p.sourceLabel),
    ).toEqual(refs);
  });

  test('a separate eight-line header with a USB breakout is still a bidirectional header', () => {
    const ports = FilterEsdCalc.detectBoardExternalPorts({
      components: [
        { ref: 'USB1', nets: ['USB_DP', 'USB_DM', 'VBUS', 'GND'] },
        { ref: 'P1', footprint_name: 'HDR-TH', nets: ['USB_DP', 'USB_DM', 'VBUS', 'GND', 'A', 'B', 'C', 'D', 'E', 'F'] },
      ],
      rails: [{ net: 'VBUS', nominal_voltage_v: 5 }],
      nets: ['USB_DP', 'USB_DM', 'VBUS'],
    });
    expect(ports).toHaveLength(2);
    expect(ports[0].portType).toBe('usb2');
    expect(ports[1].portType).toBe('gpio_header');
    expect(ports[1].profile.channelCount).toBe(8);
    expect(ports[1].profile.bidirectional).toBe(true);
    expect(FilterEsdCalc.recommendPortProtection(ports[1].profile).recommendations[0].channels).toMatch(/4 路双向 × 2/);
  });

  test('workbench preserves PCB pad geometry and uses the matched ESD and same ground via', () => {
    document.body.innerHTML =
      '<input id="fltEsdPortTrace">' +
      '<input id="fltEsdGndViaTrace">' +
      '<div id="fltEsdTraceEstimate"></div>' +
      '<div id="fltEsdRecList"></div>' +
      '<input id="fltEsdChannels">' +
      '<input id="fltEsdVoltage">' +
      '<input id="fltEsdCap">' +
      '<input id="fltEsdBidir" type="checkbox">' +
      '<input id="fltEsdLevel">';
    Object.assign(filterModuleState, {
      boardSummary: { components: [{ refdes: 'J1', value: 'USB' }, { refdes: 'ESD1', value: 'USBLC6-2SC6' }] },
      pcbScene: {
        components: [{ ref: 'J1', x: 5, y: 5 }, { ref: 'ESD1', x: 0, y: 0 }],
        pads: [
          { ref: 'J1', net: 'D+', x: 3, y: 4 },
          { ref: 'J1', net: 'D-', x: 6, y: 4 },
          { ref: 'ESD1', net: 'D+', x: 0, y: 0 },
          { ref: 'ESD1', net: 'GND', x: 0, y: 1 },
        ],
        vias: [
          { net: 'GND', x: 0, y: 1.75 },
          { net: 'AGND', x: 0, y: 1.1 },
          { net: 'VIN', x: 0, y: 1.2 },
        ],
      },
    });
    const $ = id => document.getElementById(id);
    const [p] = FilterEsdCalc.detectBoardExternalPorts(filterHelpers.buildMergedBoardSummary());
    FilterWorkbench.applyPortPreset(p.portType, p.profile);
    expect($('fltEsdPortTrace').value).toBe('5');
    expect($('fltEsdGndViaTrace').value).toBe('0.75');
    expect($('fltEsdTraceEstimate').textContent).toMatch(/ESD1 直线估算/);

    $('fltEsdPortTrace').value = '0';
    filterHelpers.readEsdInputsToState();
    filterHelpers.renderEsdView();
    expect($('fltEsdTraceEstimate').textContent).toMatch(/0.68 nH/);
    expect($('fltEsdRecList').innerHTML).toMatch(/路径残压估算/);
  });

  test('both trace lengths change inductance, dynamic clamp estimate and placement tips', () => {
    const model = (portTraceMm, gndViaTraceMm) =>
      FilterEsdCalc.recommendPortProtection({ portType: 'usb2', portTraceMm, gndViaTraceMm });
    const base = model(1, 0);
    expect(base.parasitics.traceInductanceNh).toBe(0.9);
    expect(base.parasitics.extraClampV).toBe(33.75);
    for (const longer of [model(3, 0), model(1, 2)]) {
      expect(longer.recommendations[0].dynamicClampV - base.recommendations[0].dynamicClampV).toBe(67.5);
      expect(longer.layoutTips.join(' ')).toMatch(/请缩短|请将 GND/);
    }
  });

  test('eight bidirectional GPIOs require coverage, while USB prioritizes low capacitance', () => {
    const [p] = FilterEsdCalc.detectBoardExternalPorts({
      components: [{ ref: 'P1', nets: Array.from({ length: 8 }, (_, i) => 'IO' + i) }],
    });
    const customParts = [
      { part: 'wrong polarity', bidir: false, vrwm: 5 },
      { part: 'undervoltage', bidir: true, vrwm: 3 },
      { part: 'bad capacitance', bidir: true, vrwm: 5, cjPf: -2 },
      { part: 'fractional', bidir: true, vrwm: 5, channels: 1.5 },
      { part: 'excess capacitance', bidir: true, vrwm: 5, cjPf: 20 },
      { part: 'USB only', bidir: true, vrwm: 5, ports: ['usb2'] },
    ].map(part => ({ channels: 8, cjPf: 1, ...part }));
    const rec = FilterEsdCalc.recommendPortProtection({ ...p.profile, customParts }).recommendations;
    expect(rec[0].quantity).toBe(2);
    expect(rec[0].coveredChannels).toBe(8);
    expect(rec[0].channels).toMatch(/4 路双向/);
    expect(rec[0].part).not.toMatch(/USB/);
    expect(rec.every(r => !customParts.some(c => c.part === r.part))).toBe(true);

    customParts.push({ part: '8 channel', channels: 8, bidir: true, vrwm: 5, cjPf: 2 });
    expect(FilterEsdCalc.recommendPortProtection({ ...p.profile, customParts }).recommendations[0].quantity).toBe(1);

    const usb = FilterEsdCalc.recommendPortProtection({ portType: 'usb2' }).recommendations[0];
    expect(usb.part).toMatch(/USB 2.0/);
    expect(usb.cjPf).toMatch(/1 pF/);

    const ss = FilterEsdCalc.recommendPortProtection({ portType: 'usb3_typec' }).recommendations[0];
    expect(ss.type).toMatch(/USB3/);
    expect(ss.cjPf).toMatch(/0.42 pF/);
  });
});
