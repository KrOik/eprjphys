'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const source = name => fs.readFileSync(path.join(__dirname, '../jlc-extension/iframe/src/js', name + '.js'), 'utf8');

function mount(ids) {
  const elements = {};
  for (const id of ids) elements[id] = {
    value: '', querySelectorAll: () => [], addEventListener(type, fn) { this[type] = fn; },
    setAttribute(name, value) { this[name] = value; }, removeAttribute(name) { delete this[name]; },
  };
  return id => elements[id] || null;
}

function gnd(reply) {
  const $ = mount(['gndPortListHost', 'gndChartsHost', 'btnGndAddPreviewVia', 'gndPrevViaBatch',
    'gndPrevViaX', 'gndPrevViaY', 'gndPrevViaDrill', 'gndMapModeSelect', 'gndReturnPreviewStrip',
    'btnGndJumpRes', 'gndKpiResonance']);
  const messages = [], requests = [], titles = [];
  const deps = {
    $, window: {}, state: { boardToken: 'board' }, escapeHtml: String,
    EDS: { EmptyState: () => '', TermText: (_, s) => s, frequency: String, MetricAtom: o => o },
    showBanner: (msg, kind, options) => { messages.push(msg); titles.push(options?.title); },
    showErrorBanner: err => { throw err; },
    PerformanceGuard: {
      confirmBeforeSolve: async () => ({ allowed: true }), beginPerfTask: () => () => {},
      applyPayload: body => body, mergeRequestOptions: o => o,
    },
    bridgeRequest: async (url, method, body) => {
      assert.equal(url, '/api/v1/study/return/preview');
      assert.equal(method, 'POST');
      assert.ok(body.include_fields && body.full_sweep);
      requests.push(structuredClone(body));
      if (reply) return reply(body);
      return { ok: true, field_snapshots: { grid: { via_segments: [] } } };
    },
  };
  const main = source('gnd_workbench').replace('isOpen: () => gndState.open,',
    'gndState, toggleViaPlacement, renderPortList, renderCurveCards, renderKpis, runReturnStudyPreview,');
  const wb = Function(...Object.keys(deps), source('gnd_workbench_ports') + source('gnd_workbench_curves') +
    main + '\nreturn GndWorkbench;')(...Object.values(deps));
  // Nonzero origin, rectangular cells, increasing Y. The point at (21.91, 9.86)
  // falls on a blocked site. The nearest legal centre is one column to the right.
  const sites = Array.from({length: 11}, (_, i) => [2 * 32 + 2 + i * 2, 800, 800, 800]);
  sites.unshift([65, 800, 100, 800]);
  const grid = {nx: 32, ny: 6, dx_mm: 1, dy_mm: 0.5, origin_mm: [20, 8.6], cells: { Top: [65] }};
  const scan = {
    curves: {}, frequencies_hz: [0, 1e6],
    local_returns: [{net: 'CLK', layer: 'Top', suggested_stitching_via_mm: [21.9104, 9.864]}],
    field_snapshots: { grid, trial_vias: { rules: {}, sites, outline_mm: {
      exterior: [[20, 8.6], [52, 8.6], [52, 11.6], [20, 11.6]],
      cutouts: [[[48, 9], [49, 9], [49, 10], [48, 10]]],
    } } },
  };
  Object.assign(wb.gndState, { identifiedToken: 'board', consoleTab: 'decaps', viewMode: 'matrix', scanResult: scan });
  wb.renderPortList();
  $('gndPrevViaDrill').value = '0.3';
  return { wb, $, requests, messages, titles, scan, add: text => {
    $('gndPrevViaBatch').value = text;
    return $('btnGndAddPreviewVia').click();
  } };
}

test('cap-only failures identify the attempted parameters in both the banner and strip', async () => {
  for (const field of ['capOverridesNf', 'capEsrOverridesMohm', 'capEslOverridesNh']) {
    const { wb, $, requests, messages, titles } = gnd(() => ({
      ok: false, rebuild_required: true, error: '1e6 Hz: Branch solve failed residual verification.',
    }));
    wb.gndState[field].C1 = 22;
    await wb.runReturnStudyPreview();
    assert.equal(requests.length, 1);
    assert.equal(titles.at(-1), '去耦电容试算失败');
    assert.match(messages.at(-1), /去耦电容.*寄生参数/);
    const strip = $('gndReturnPreviewStrip');
    assert.equal(strip.role, 'alert');
    assert.match(strip.innerHTML, /去耦电容试算失败/);
    assert.doesNotMatch(strip.innerHTML, /地孔|过孔|落点/);
  }
});

test('a rejected via remains a via error after rollback, including thrown bridge errors', async () => {
  for (const reject of [false, true]) {
    const { wb, add, titles, messages } = gnd(() => {
      const e = { ok: false, error_code: 'REBUILD_REQUIRED', error: 'Via needs new copper.' };
      if (reject) throw e;
      return e;
    });
    await add('22.5, 9.85');
    assert.equal(wb.gndState.previewVias.length, 0);
    assert.equal(titles.at(-1), '地回流过孔补偿试算失败');
    assert.match(messages.at(-1), /候选地孔坐标/);
  }
  const { wb, add, titles, messages } = gnd(() => ({
    ok: false, rebuild_required: true, error: 'Singular branch system.',
  }));
  wb.gndState.capEsrOverridesMohm.C1 = 85;
  await add('22.5, 9.85');
  assert.equal(titles.at(-1), '地回流过孔与去耦电容试算失败');
  assert.match(messages.at(-1), /去耦电容.*候选地孔/);
});

test('peak KPI and jump describe the same AC sample and suppress unverified resonance', () => {
  const { wb, scan, $ } = gnd();
  scan.frequencies_hz = [0, 1e6, 2e6, 5e6, 100e6];
  scan.curves.transfer_z = { series: [{ kind: 'self', values_mohm: [200, 1, 8, 3, 100] }] };
  scan.markers = { antiresonance_index: null, default_cursor_index: 1 };
  scan.summary = { balance_passed: true, gnd_peak_resonance_mhz: null, z_peak_self_mohm: 100 };
  const jump = $('btnGndJumpRes'), kpi = $('gndKpiResonance');
  wb.renderKpis();
  assert.equal(jump.textContent, '阻抗峰值');
  assert.equal(jump.disabled, false);
  assert.equal(kpi.outerHTML.metricKey, 'gnd_impedance_peak_mhz');
  assert.equal(kpi.outerHTML.value, 100);
  assert.equal(kpi.outerHTML.termKey, null);
  scan.markers.impedance_peak_index = 4;
  scan.markers.antiresonance_index = 2;
  wb.renderKpis();
  assert.equal(jump.textContent, '反谐振峰');
  assert.equal(kpi.outerHTML.value, 2);
  assert.equal(kpi.outerHTML.termKey, 'f_anti');
  assert.match(kpi.outerHTML.subtext, /8\.0 mΩ/);
  scan.markers.antiresonance_index = 4;
  wb.renderKpis();
  assert.equal(jump.textContent, '阻抗峰值');
  scan.summary.balance_passed = false;
  wb.renderKpis();
  assert.equal(jump.disabled, true);
  assert.equal(kpi.outerHTML.value, null);
});

test('table to manual and one-click preview produce the same mm centre and use baseline after redraw', async () => {
  const manual = gnd(), auto = gnd();
  manual.wb.renderCurveCards();
  const text = manual.$('gndChartsHost').innerHTML.match(/21\.91, 9\.86/)[0];
  await manual.add('(' + text + ')');
  await auto.wb.toggleViaPlacement();
  const via = manual.requests[0].candidate_vias[0];
  assert.equal(via.x_mm, 22.5);
  assert.equal(via.y_mm, 9.85);
  assert.deepEqual(auto.requests[0].candidate_vias, [via]);
  assert.equal(auto.wb.gndState.fieldView, 'delta');
  assert.match(auto.$('gndPortListHost').innerHTML, /吸附偏移 0.59 mm/);
  manual.wb.renderPortList();
  manual.$('gndPrevViaX').value = '24.45';
  manual.$('gndPrevViaY').value = '9.85';
  await manual.add('');
  assert.deepEqual(manual.requests[1].candidate_vias.map(v => v.x_mm), [22.5, 24.5]);
});

test('auto falls back to an enabled source and never bypasses drill and clearance limits', async () => {
  const { wb, scan, requests, messages, $, add } = gnd();
  scan.local_returns = [];
  scan.aggressors = [{enabled:false,x_mm:28,y_mm:9.85}, {enabled:true,x_mm:24.5,y_mm:9.85}];
  scan.field_snapshots.trial_vias.rules.min_via_drill_mm = 0.3048;
  $('gndPrevViaDrill').value = '0.30';
  await add('21.91, 9.86');
  assert.match(messages.at(-1), /最小孔径 0.3048/);
  await wb.toggleViaPlacement();
  assert.equal(requests[0].candidate_vias[0].x_mm, 24.5);
  assert.equal(requests[0].candidate_vias[0].drill_mm, 0.3048);
});

test('11 pasted pairs submit once, respecting existing and pending clearances', async () => {
  const { $, requests } = gnd();
  const text = ['(21.91, 9.86)', '（24.5，9.85）', '26.5 9.85', '28.5, 9.85',
    '30.5;9.85', '(32.5,9.85)', '34.5 9.85', '36.5 9.85', '38.5 9.85', '40.5 9.85', '42.5 9.85']
    .map((v, i) => v + ['\n', '；', ', ', ' '][i % 4]).join('');
  $('gndPrevViaX').paste({ clipboardData: {getData: () => text}, preventDefault() {} });
  await $('btnGndAddPreviewVia').click();
  assert.equal(requests.length, 1);
  assert.deepEqual(requests[0].candidate_vias.map(v => v.x_mm), Array.from({length: 11}, (_, i) => 22.5 + 2*i));
});

test('scan, syntax, board cutout and grid errors remain distinct and atomic', async () => {
  const { wb, messages, requests, scan, add } = gnd();
  wb.gndState.scanResult = null;
  await add('bad');
  assert.match(messages.at(-1), /完成当前 PCB 的地回流扫描/);
  wb.gndState.scanResult = scan;
  for (const text of ['(21.91, 9.86', '12,3; 7', '21mm 9', '21,,9']) {
    await add(text);
    assert.match(messages.at(-1), /坐标文本格式无法解析/);
  }
  for (const point of ['48.5, 9.5', '21, 12', '-1, 9']) {
    await add('21.91,9.86; ' + point);
    assert.ok(messages.at(-1).includes('第 2 组 (' + point + ')'));
  }
  assert.equal(requests.length, 0);
  assert.equal(wb.gndState.previewVias.length, 0);
});

const calc = Function(source('filter_esd_calc') + '\nreturn FilterEsdCalc;')();

test('connector references own pins and protection, including shared VBUS and shield', () => {
  const nets = ['USB1_DP', 'USB1_DM', 'CC1', 'CC2', 'SBU1', 'SBU2', 'TX+', 'TX-', 'RX+', 'RX-', 'ID',
    'VBUS', 'GND', 'USB1_SHIELD'];
  const board = {
    connectors: nets.map(net => ({refdes: 'TYPEC1', nets: [net]})),
    components: [
      {ref: 'typec1', name: 'USB Type-C', pins: [{net:'usb1_dp'}]},
      {ref: 'D1', value: 'USBLC6-2SC6', nets: ['USB1_DP', 'USB1_DM', 'VBUS', 'GND']},
      {ref: 'U1', value: 'USB PHY', nets},
    ],
    nets: [...nets, 'USB1_DPAIR'], rails: [{net: 'VBUS', nominal_voltage_v: 5}],
  };
  let ports = calc.detectBoardExternalPorts(board);
  assert.equal(ports.length, 1);
  assert.equal(ports[0].profile.channelCount, 11);
  assert.equal(ports[0].protectionStatus, 'partial');
  assert.deepEqual(ports[0].protectedNets, nets.slice(0, 2));
  board.components.push({ref: 'J2', nets: ['USB2_DP', 'USB2_DM', 'VBUS', 'GND']});
  ports = calc.detectBoardExternalPorts(board);
  assert.equal(ports.length, 2);
  assert.equal(ports.find(p => p.sourceLabel === 'J2').protectionStatus, 'missing');
  const refs = ['USB1', 'USB2', 'J1', 'J2'];
  assert.deepEqual(calc.detectBoardExternalPorts({components: refs.map(ref => ({ref, nets: ['D+', 'D-', 'VBUS']}))})
    .map(p => p.sourceLabel), refs);
});

test('a separate eight-line header with a USB breakout is still a bidirectional header', () => {
  const ports = calc.detectBoardExternalPorts({
    components: [{ref:'USB1', nets:['USB_DP', 'USB_DM', 'VBUS', 'GND']},
      {ref:'P1', footprint_name:'HDR-TH', nets:['USB_DP', 'USB_DM', 'VBUS','GND','A','B','C','D','E','F']}],
    rails:[{net:'VBUS',nominal_voltage_v:5}], nets:['USB_DP','USB_DM','VBUS'],
  });
  assert.equal(ports.length, 2);
  assert.equal(ports[0].portType, 'usb2');
  assert.equal(ports[1].portType, 'gpio_header');
  assert.equal(ports[1].profile.channelCount, 8);
  assert.equal(ports[1].profile.bidirectional, true);
  assert.match(calc.recommendPortProtection(ports[1].profile).recommendations[0].channels, /4 路双向 × 2/);
});

test('workbench preserves PCB pad geometry and uses the matched ESD and same ground via', () => {
  const $ = mount(['fltEsdPortTrace','fltEsdGndViaTrace','fltEsdTraceEstimate','fltEsdRecList',
    'fltEsdChannels','fltEsdVoltage','fltEsdCap','fltEsdBidir','fltEsdLevel']);
  const state = { boardSummary: {components:[{refdes:'J1', value:'USB'}, {refdes:'ESD1', value:'USBLC6-2SC6'}]},
    pcbScene: {
      components: [{ref:'J1', x:5, y:5}, {ref:'ESD1', x:0, y:0}],
      pads: [{ref:'J1', net:'D+', x:3, y:4}, {ref:'J1', net:'D-', x:6, y:4},
        {ref:'ESD1', net:'D+', x:0, y:0}, {ref:'ESD1', net:'GND', x:0, y:1}],
      vias: [{net:'GND', x:0, y:1.75}, {net:'AGND', x:0, y:1.1}, {net:'VIN', x:0, y:1.2}],
    } };
  const wb = Function('$','state','escapeHtml','FilterEsdCalc', source('filter_workbench').replace(
    'getCustomPresets: () =>', 'buildMergedBoardSummary, readEsdInputsToState, renderEsdView, getCustomPresets: () =>') +
    '\nreturn FilterWorkbench;')($, state, String, calc);
  const [p] = calc.detectBoardExternalPorts(wb.buildMergedBoardSummary());
  wb.applyPortPreset(p.portType, p.profile);
  assert.equal($('fltEsdPortTrace').value, '5');
  assert.equal($('fltEsdGndViaTrace').value, '0.75');
  assert.match($('fltEsdTraceEstimate').textContent, /ESD1 直线估算/);
  $('fltEsdPortTrace').value = '0';
  wb.readEsdInputsToState();
  wb.renderEsdView();
  assert.match($('fltEsdTraceEstimate').textContent, /0.68 nH/);
  assert.match($('fltEsdRecList').innerHTML, /路径残压估算/);
});

test('both trace lengths change inductance, dynamic clamp estimate and placement tips', () => {
  const model = (portTraceMm, gndViaTraceMm) => calc.recommendPortProtection({portType:'usb2',portTraceMm,gndViaTraceMm});
  const base = model(1, 0);
  assert.equal(base.parasitics.traceInductanceNh, 0.9);
  assert.equal(base.parasitics.extraClampV, 33.75);
  for (const longer of [model(3, 0), model(1, 2)]) {
    assert.equal(longer.recommendations[0].dynamicClampV - base.recommendations[0].dynamicClampV, 67.5);
    assert.match(longer.layoutTips.join(' '), /请缩短|请将 GND/);
  }
});

test('eight bidirectional GPIOs require coverage, while USB prioritizes low capacitance', () => {
  const [p] = calc.detectBoardExternalPorts({components: [{ref:'P1',nets:Array.from({length:8}, (_, i) => 'IO'+i)}]});
  const customParts = [{part:'wrong polarity', bidir:false, vrwm:5}, {part:'undervoltage', bidir:true, vrwm:3},
    {part:'bad capacitance', bidir:true, vrwm:5, cjPf:-2}, {part:'fractional', bidir:true, vrwm:5, channels:1.5},
    {part:'excess capacitance', bidir:true, vrwm:5, cjPf:20}, {part:'USB only', bidir:true, vrwm:5, ports:['usb2']}]
    .map(part => ({channels:8, cjPf:1, ...part}));
  const rec = calc.recommendPortProtection({...p.profile, customParts}).recommendations;
  assert.equal(rec[0].quantity, 2);
  assert.equal(rec[0].coveredChannels, 8);
  assert.match(rec[0].channels, /4 路双向/);
  assert.doesNotMatch(rec[0].part, /USB/);
  assert.ok(rec.every(r => !customParts.some(c => c.part === r.part)));
  customParts.push({part:'8 channel', channels:8, bidir:true, vrwm:5, cjPf:2});
  assert.equal(calc.recommendPortProtection({...p.profile,customParts}).recommendations[0].quantity, 1);
  const usb = calc.recommendPortProtection({portType:'usb2'}).recommendations[0];
  assert.match(usb.part, /USB 2.0/);
  assert.match(usb.cjPf, /1 pF/);
  const ss = calc.recommendPortProtection({portType:'usb3_typec'}).recommendations[0];
  assert.match(ss.type, /USB3/);
  assert.match(ss.cjPf, /0.42 pF/);
});
