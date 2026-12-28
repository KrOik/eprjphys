import { expect, test, vi } from 'vitest';
import {
  applyIntentResponseToState, buildIntentPayloadForSave, devicePowerOrigin,
  getActiveBoundaryOverrides, mocks, PhysicsHeatmapOverlays, renderRoleEditor,
  saveIntentToBridge, state, ThermalStudy,
} from 'panel:thermal';
import panel from '../iframe/src/html/physics_thermal.html?raw';
import physics from '../iframe/src/html/ws_physics.html?raw';

const el = selector => document.querySelector(selector);
const edit = (selector, value) => {
  const field = el(selector);
  field.value = String(value);
  field.dispatchEvent(new Event('input', { bubbles: true }));
  field.dispatchEvent(new Event('change', { bubbles: true }));
};
const spec = (key, value) => edit('[data-spec="' + key + '"]', value);
const demo = [
  { ref: 'U1', value: 'STM32F103', role: 'mcu', current_model: 'load', operating_voltage_v: 3.3,
    estimated_dissipation_w: 0.0132 },
  { ref: 'LDO1', value: 'ME6211', role: 'ldo', current_model: 'ldo', vin_v: 5, vout_v: 3.3, iq_a: 0.00004,
    estimated_dissipation_w: 0.007 },
].map(row => ({ ...row, operating_current_a: 0.004, auto_enable_heat: true, is_heat_candidate: true,
  status: { verification_status: 'unverified' }, power_source: 'assumed_scenario', power_basis: '教学示例负载 4 mA', power_confidence: 'low' }));

function setup(token, devices = []) {
  document.body.innerHTML = panel + '<div id="edsApp"></div><input id="railSelect" value="3V3">' +
    '<input id="inputCurrent" value="0.5"><input id="inputVoltage" value="3.3">' +
    '<input id="phyAdvAmbientTempC" value="25"><span id="ctxConditionsChip"></span>' +
    '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
  Object.assign(state, { boardToken: token, boardDirty: false, boardSummary: null, railRolesByNet: {},
    rails: [{ net: '3V3', max_current_a: 0.5, stress_current_a: 0.5, suggested_current_a: 0.004 }],
    devicePowers: [], intentData: null, intentDirty: false, paramsEditedSinceSolve: false });
  vi.stubGlobal('updateIntentToggleLabel', vi.fn());
  mocks.renderIntentDrawer = vi.fn();
  mocks.renderDevicePowerEditor = vi.fn();
  vi.stubGlobal('Bus', { on: vi.fn() });
  vi.stubGlobal('AppStore', { get: () => ({ conditions: {} }) });
  vi.stubGlobal('EDS', { formatConditionsChip: () => '25 °C' });
  vi.stubGlobal('Router', { current: () => 'physics' });
  vi.stubGlobal('scheduleHeatmapRender', vi.fn());
  vi.stubGlobal('boardSceneKey', key => key);
  vi.stubGlobal('createThermalCanvas', () => ({ fit: vi.fn(), update: vi.fn() }));
  applyIntentResponseToState({ intent: { devices, rails: state.rails } });
}

test('manually ignored devices have a neutral group title and remain editable', () => {
  setup('ignored-device');
  document.body.innerHTML = physics;
  el('#railSelect').innerHTML = '<option>3V3</option>';
  const rail = { net: '3V3', nominal_voltage_v: 3.3, source_refs: ['REG1'], load_refs: ['U1', 'U2'] };
  state.rails = [rail];
  vi.stubGlobal('EDS', { currents: values => values.join(', ') });
  applyIntentResponseToState({ source: 'file', intent: { rails: [rail] } }, '3V3');
  renderRoleEditor();
  el('.role-row:has(.active-sink) [data-role="ignore"]').click();
  expect(el('.role-ignored-group summary').textContent).toBe('已忽略（1）');
  expect(el('.role-ignored-group').textContent).not.toContain('不计入负载');
  el('.role-ignored-group [data-role="sink"]').click();
  expect(el('.role-ignored-group')).toBeNull();
});

test('invalid branch current survives a rail switch without replacing the saved fixed current', async () => {
  setup('branch-current');
  document.body.innerHTML = physics;
  el('#railSelect').innerHTML = '<option>3V3</option><option>5V</option>';
  const original = { net: '3V3', nominal_voltage_v: 3.3, source_refs: ['REG1'],
    load_refs: ['U1'], sink_currents: { U1: 0.234 } };
  const second = { net: '5V', nominal_voltage_v: 5, source_refs: ['J1'], load_refs: ['U2'] };
  Object.assign(state, { rails: [original, second], boardReadVersion: 4, railSelectionVersion: 0 });
  vi.stubGlobal('EDS', { currents: values => values.join(', ') });
  const report = vi.fn();
  vi.stubGlobal('showBanner', report);
  vi.stubGlobal('invalidateBoardClientCache', vi.fn());
  const request = vi.fn(async (_path, _method, body) => ({ intent: body.intent }));
  vi.stubGlobal('bridgeRequest', request);
  applyIntentResponseToState({ source: 'file', intent: { rails: [original, second] } }, '3V3');
  renderRoleEditor();

  edit('.role-curr', -0.1);
  expect(el('.role-curr').getAttribute('aria-invalid')).toBe('true');
  expect(buildIntentPayloadForSave().rails[0].sink_currents).toEqual({ U1: 0.234 });
  el('#railSelect').value = '5V';
  state.railSelectionVersion++;
  renderRoleEditor();
  await saveIntentToBridge();
  expect(request).not.toHaveBeenCalled();
  expect(report).toHaveBeenLastCalledWith(expect.stringContaining('「3V3」的 U1'), 'warn');

  el('#railSelect').value = '3V3';
  state.railSelectionVersion++;
  renderRoleEditor();
  expect(el('.role-curr').value).toBe('-0.1');
  edit('.role-curr', '');
  await saveIntentToBridge();
  expect(request).toHaveBeenCalledOnce();
  expect(request.mock.calls[0][2].intent.rails[0]).not.toHaveProperty('sink_currents');
});

async function open(token, components, { layers = 2, devices = [] } = {}) {
  setup(token, devices);
  const calls = [];
  vi.stubGlobal('ensureBoardScene', async () => ({ components, pads: [],
    layers: Array.from({ length: layers }, (_, i) => ({ name: i ? 'Inner' + i : 'Top' })) }));
  vi.stubGlobal('bridgeRequest', async (_, method, body, options) => {
    const base = { ok: true, board_token: token };
    if (body.catalog) return { ...base, components, packages: [] };
    calls.push({ body, options });
    if (body.stage === 'resistance') return new Promise(() => {});
    const forced = body.convection === 'forced';
    const peak = body.ambient_temp_c + (forced ? 0.8 : 1.3);
    return { ...base, fields: [{}], ambient_temp_c: body.ambient_temp_c, peak_temp_c: peak,
      device_power_w: body.devices.reduce((w, d) => w + d.dissipation_w, 0) - (forced ? 1e-12 : 0),
      feedback_converged: true, boundary_converged: true, heat_balance_ok: true, heat_balance_error_w: 0,
      dx_mm: body.dx_mm, solver_nodes: layers === 12 ? 644000 : 5000, estimated_workspace_mib: 450,
      devices: body.devices.map(row => ({
        ...row, power_w: row.dissipation_w, board_temp_c: peak - 0.1, temperature_kind: 'board_only',
        heat_source_kind: 'component_area', tj_max_c: 85, margin_c: 75, junction_temp_c: null,
        rating_violations: [], review_reasons: [],
        ...layers === 12 ? {} : { theta_ja_self_c_per_w: 60, theta_ja_effective_c_per_w: 70, cross_heating_rise_c: 0 },
      })) };
  });
  ThermalStudy.init();
  el('#btnThermal').click();
  await vi.waitFor(() => expect(el('[data-spec="dissipation_w"]')).toBeTruthy());
  if (el('#thAutoSolve').checked) el('#thAutoSolve').click();
  return calls;
}

const solve = async () => {
  el('#thSolve').click();
  await vi.waitFor(() => expect(el('#thSolve').disabled).toBe(false));
};

test('demo and direct import select identical board sources without promoting old 0.5 A DC drafts', async () => {
  const old = { refdes: 'LDO1', power_source: 'power_tree_derived', estimated_dissipation_w: 0.85,
    dissipation_w: 0.85, confirmed: true, theta_jb_c_per_w: 20, theta_jc_c_per_w: 40, thermal_source: 'package_template' };
  const example = await open('demo', demo, { devices: [old] });
  expect(example[0].body.devices.map(d => d.dissipation_w)).toEqual([0.0132, 0.007]);
  expect(example[0].body).not.toHaveProperty('current_a');
  expect(getActiveBoundaryOverrides('3V3')).not.toHaveProperty('device_powers_w');
  expect(getActiveBoundaryOverrides('3V3')).not.toHaveProperty('device_thermal_overrides');
  expect(buildIntentPayloadForSave().devices[0].confirmed).toBe(false);
  const direct = await open('file', demo);
  expect(direct[0].body.devices).toEqual(example[0].body.devices);
  for (const item of direct[0].body.devices) {
    expect(item).toMatchObject({ power_source: 'assumed_scenario', power_confidence: 'low' });
    expect(item).not.toHaveProperty('pad_heat_only');
    expect(item).not.toHaveProperty('use_package_model');
    expect(item).not.toHaveProperty('theta_jb_c_per_w');
  }
  expect(el('#thDevice').textContent).toContain('示例负载 4 mA');
  expect(el('#thDevice').textContent.match(/假设工况/g)).toHaveLength(1);
  expect(el('#thDevice').textContent).not.toMatch(/自动估算|验证[:：]未验证/);
  expect(el('#thDevice').textContent).toContain('未验证');
  expect(el('#thList').textContent.match(/待确认/g)).toHaveLength(2);
  expect(el('#thMetrics').textContent).toContain('2 项估算未确认');
  expect(el('#thDevice').textContent).not.toContain('用户手动');
  expect(el('#thDevice').textContent).toContain('不可用');
  expect(el('#thTable').textContent).not.toContain('75.0 °C');
  expect(el('#thMetrics').textContent).toContain('0.0202');
  edit('#thAmbient', 35);
  expect(el('#ctxConditionsChip').textContent).toContain('热检环境 35 °C');
  expect(el('#phyAdvAmbientTempC').value).toBe('25');
  expect(state.paramsEditedSinceSolve).toBe(false);
  expect(el('#thMetrics').textContent).toContain('上次环境 25.0 °C');
  await solve();
  expect(el('#thMetrics').textContent).toContain('环境 35.0 °C');
  expect(el('#thMetrics').textContent).toContain('相对环境温升+1.3');
  expect(el('#thStatus').textContent).not.toContain('网格复核未完成');
  el('#thCompareAir').click();
  await vi.waitFor(() => expect(el('#thSolve').disabled).toBe(false));
  expect(el('#thMetrics').textContent).toContain('较基准 ΔP 0.000 W');
  expect(direct.at(-1).body).toMatchObject({ convection: 'forced', airflow: 1.5, ambient_temp_c: 35 });
  expect(el('#thMetrics').textContent).toContain('较基准 ΔTb -0.5 °C');
  expect(el('#thMetrics').textContent).toContain('相对环境温升+0.8');
  el('#btnVoltageDrop').click();
  expect(el('#ctxConditionsChip').textContent).toContain('工况 25 °C');
  el('#btnThermal').click();
  expect(el('#ctxConditionsChip').textContent).toContain('热检环境 35 °C');
});

test('accepted estimates keep their origin and current inputs only calculate the selected device loss', async () => {
  const calls = await open('unknown', [
    { ref: 'U139', value: 'RK3588', role: 'soc', needs_power_input: true, current_model: 'load', auto_enable_heat: false },
    { ref: 'Q1', value: 'MOSFET', role: 'mosfet', needs_power_input: true, current_model: 'resistive',
      resistance_ohm: 0.015, operating_voltage_v: 5, auto_enable_heat: false },
    { ...demo[1], auto_enable_heat: false, power_source: 'power_tree_derived' },
  ]);
  expect(calls).toHaveLength(0);
  expect(el('#thDevice').textContent).toContain('U139');
  expect(el('#thMetrics').textContent).not.toContain('0.000');
  expect(el('[data-spec="dissipation_w"]').value).toBe('');
  el('#thList [data-ref="LDO1"]').click();
  el('[data-trial="estimate"]').click();
  await solve();
  expect(calls.at(-1).body.devices[0]).toMatchObject({ refdes: 'LDO1', dissipation_w: 0.007, power_source: 'power_tree_derived' });
  expect(el('#thStatus').textContent).toContain('结果仅覆盖已启用热源');
  el('#thList [data-ref="Q1"]').click();
  spec('operating_current_a', 2);
  await solve();
  expect(calls.at(-1).body.devices.find(r => r.refdes === 'Q1')).toMatchObject({
    operating_current_a: 2, resistance_ohm: 0.015, dissipation_w: 0.06, power_source: 'circuit_derived',
  });
  el('#thList [data-ref="U139"]').click();
  spec('operating_current_a', 0.7);
  expect(el('#thStatus').textContent).toContain('请补充 U139 的实际工作电压');
  spec('operating_voltage_v', 1.2);
  await solve();
  expect(calls.at(-1).body.devices.find(r => r.refdes === 'U139')).toMatchObject({
    dissipation_w: 0.84, operating_current_a: 0.7, operating_voltage_v: 1.2, power_source: 'circuit_derived',
  });
  spec('dissipation_w', 4);
  await solve();
  const soc = calls.at(-1).body.devices.find(r => r.refdes === 'U139');
  expect(soc).toMatchObject({ dissipation_w: 4, power_source: 'user_manual' });
  expect(soc).not.toHaveProperty('operating_current_a');
  expect(soc).not.toHaveProperty('operating_voltage_v');
  state.railRolesByNet['3V3'] = [{ refdes: 'U139', role: 'sink', current_a: '0.04', _autoEstimatedCurrent: true }];
  el('#inputCurrent').dataset.userEdited = 'true';
  el('#thApply').click();
  const saved = buildIntentPayloadForSave();
  expect(saved.rails[0]).not.toHaveProperty('sink_currents');
  expect(saved.rails[0]).not.toHaveProperty('confirmed');
  expect(saved.devices.find(r => r.refdes === 'Q1')).toMatchObject({ power_source: 'circuit_derived', confirmed: true });
  const ldo = saved.devices.find(r => r.refdes === 'LDO1');
  expect(ldo).not.toHaveProperty('estimated_dissipation_w');
  expect(ldo).not.toHaveProperty('_thermalTrial');
  expect(devicePowerOrigin(ldo)).toMatchObject({ source: 'power_tree_derived', selectedPoint: true });
});

test('a large board keeps its solved temperatures while a user-requested resistance pass is cancelled', async () => {
  const calls = await open('large', demo, { layers: 12 });
  expect(calls).toHaveLength(1);
  expect(calls[0].body).toMatchObject({ stage: 'temperature', all_layers: true, dx_mm: 0.5 });
  expect(calls[0].options.timeoutMs).toBe(600000);
  expect(el('#thBalance').textContent).toContain('450 MiB');
  expect(el('#thResistanceStatus').textContent).toContain('温度场已完成');
  expect(el('#thRetryResistance').textContent).toBe('补算热阻');
  el('#thRetryResistance').click();
  expect(calls[1].body.stage).toBe('resistance');
  expect(calls[1].options.timeoutMs).toBe(900000);
  expect(el('#thCancel').hidden).toBe(false);
  el('#thCancel').click();
  expect(calls[1].options.signal.aborted).toBe(true);
  expect(el('#thMetrics').textContent).toContain('26.3');
  expect(el('#thRetryResistance').hidden).toBe(false);
  expect(el('#thSolve').disabled).toBe(false);
});

test('the ROI labels and outlines default off without altering background refinement data', () => {
  document.body.innerHTML = physics;
  const roi = { bc_mode: 'schur', boxes_mm: [[2, 1, 5, 4]] };
  Object.assign(state, { analysis: { roi_refinement: roi }, showHeatmapOverlay: true, highlightFilters: {} });
  const ctx = { save: vi.fn(), restore: vi.fn(), strokeRect: vi.fn(), fillRect: vi.fn(),
    fillText: vi.fn(), setTransform: vi.fn(), setLineDash: vi.fn(), measureText: () => ({ width: 50 }) };
  const draw = () => PhysicsHeatmapOverlays.drawRefinementBoxesOverlay(
    { getContext: () => ctx }, { worldToScreen: (x, y) => [x * 10, y * 10] }, { accent: 'red', accentOn: 'white' });
  expect(el('#chkRefinementOverlay').checked).toBe(false);
  draw();
  expect(ctx.strokeRect).not.toHaveBeenCalled();
  expect(ctx.fillText).not.toHaveBeenCalled();
  el('#chkRefinementOverlay').click();
  draw();
  expect(ctx.strokeRect).toHaveBeenCalledWith(20, 10, 30, 30);
  expect(ctx.fillText.mock.calls[0][0]).toBe('双向精算 #1');
  el('#chkRefinementOverlay').click();
  draw();
  expect(ctx.strokeRect).toHaveBeenCalledTimes(1);
  expect(state.analysis.roi_refinement).toBe(roi);
});
