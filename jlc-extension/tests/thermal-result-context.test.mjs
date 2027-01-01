import { expect, test, vi } from 'vitest';
import { state, ThermalStudy } from 'panel:thermal';
import panel from '../iframe/src/html/physics_thermal.html?raw';

const el = selector => document.querySelector(selector);
const edit = (selector, value) => {
  el(selector).value = value;
  el(selector).dispatchEvent(new Event('change', { bubbles: true }));
};
const feedback = () => [...el('#thBalance').querySelectorAll('.th-line')]
  .find(row => row.firstElementChild.textContent === '电热反馈').lastElementChild.textContent;
const waitForResult = () => vi.waitFor(() => expect(el('#thCompareAir').disabled).toBe(false));
const drain = () => new Promise(resolve => setTimeout(resolve, 0));

async function openThermal(token) {
  document.body.innerHTML = panel + '<div id="edsApp"></div>' +
    '<select id="railSelect"><option>+5V</option><option>3V3</option></select>' +
    '<input id="inputVoltage" type="number" value="5"><input id="inputCurrent" type="number" value="0.5">' +
    '<button id="btnThermal"></button><button id="btnVoltageDrop"></button><button id="btnIntentToggle"></button>';
  const components = [{ ref: 'U1', value: 'LDO', role: 'ldo' }];
  Object.assign(state, { boardToken: token, boardDirty: false, analysis: null, thermalUnavailableReason: '',
    rails: [{ net: '+5V', operating_current_a: 0.3 }, { net: '3V3', operating_current_a: 0.1 }],
    railRolesByNet: {}, devicePowers: [{ refdes: 'U1', dissipation_w: 0.3 }] });
  vi.stubGlobal('Bus', { on: vi.fn() });
  vi.stubGlobal('Router', { current: () => 'physics' });
  vi.stubGlobal('boardSceneKey', value => value);
  vi.stubGlobal('scheduleHeatmapRender', vi.fn());
  vi.stubGlobal('ensureBoardScene', async () => ({ components, layers: [{ name: 'Top' }], pads: [] }));
  vi.stubGlobal('createThermalCanvas', () => ({ fit: vi.fn(), update: vi.fn() }));
  const calls = [];
  vi.stubGlobal('bridgeRequest', (_, _method, body, { signal }) => {
    if (body.catalog) return Promise.resolve({ ok: true, board_token: token, components, packages: [] });
    return new Promise((resolve, reject) => calls.push({ body, signal, resolve, reject }));
  });
  function answer(call, peak, extra = {}) {
    const electrical = call.body.joule && { drop_mv: peak / 20, joule_power_w: 0.0004,
      feedback_iterations: 2, ...(call.body.include_loop_gnd && { return_net: 'GND',
        supply_joule_power_w: 0.0003, ground_joule_power_w: 0.0001 }) };
    call.resolve({ ok: true, board_token: token, fields: [{}], devices: [{ refdes: 'U1',
      power_w: 0.3, board_temp_c: peak, theta_ja_self_c_per_w: 30, cross_heating_rise_c: 0 }],
      peak_temp_c: peak, ambient_temp_c: call.body.ambient_temp_c, boundary_converged: true,
      feedback_converged: true, device_power_w: 0.3, dx_mm: call.body.dx_mm,
      heat_balance_error_w: 0, total_thermal_power_w: 0.3,
      ...electrical, ...extra });
  }
  ThermalStudy.init();
  el('#btnThermal').click();
  await vi.waitFor(() => expect(calls).toHaveLength(1));
  answer(calls[0], 41);
  await waitForResult();
  el('#thAutoSolve').click();
  return { calls, answer };
}

function selectRail(net) {
  el('#railSelect').value = net;
  ThermalStudy.sync();
}

test('thermal results keep their solved network, current, return path and feedback across draft changes', async () => {
  const { calls, answer } = await openThermal('thermal-context-labels');
  el('#thJoule').click();
  edit('#thAmbient', '35');
  edit('#thConvection', 'forced');
  expect(feedback()).toBe('关闭');
  expect(el('#thMetrics').textContent).toContain('上次环境 25.0 °C');
  expect(el('#thForcedH').textContent).toBe('');
  el('#thSolve').click();
  const fiveVolts = calls.at(-1);
  expect(fiveVolts.body).toMatchObject({ net: '+5V', current_a: 0.3, include_loop_gnd: true,
    joule: true, ambient_temp_c: 35, convection: 'forced', airflow: 1.5 });
  answer(fiveVolts, 44, { h_conv_top_w_per_m2k: 30, h_conv_bottom_w_per_m2k: 20 });
  await waitForResult();
  expect(feedback()).toBe('2 次 · 收敛');
  expect(el('#thDrop').textContent).toBe('+5V · 压降 2.200 mV · 焦耳热 0.400 mW');
  expect(el('#thForcedH').textContent).toContain('30.0');
  el('#thBaseline').click();

  el('[data-rail-gnd="+5V"]').click();
  edit('[data-rail-current="+5V"]', '0.6');
  el('#thJoule').click();
  selectRail('3V3');
  el('#thJoule').click();
  el('[data-rail-gnd="3V3"]').click();
  expect(calls).toHaveLength(2);
  expect(el('[data-rail-enable="3V3"]').checked).toBe(true);
  expect(el('[data-rail-current="3V3"]').value).toBe('0.1');
  expect(el('#thMetrics').textContent).toContain('上次结果 · 待重算');
  expect(el('#thDrop').textContent).toBe('上次结果 · +5V · 压降 2.200 mV · 焦耳热 0.400 mW');
  expect(el('#thBalance').textContent).toContain('+5V · 0.3 A · 含地回流');
  expect(el('#thBalance').textContent).toContain('回流铜损 · GND');
  expect(feedback()).toBe('2 次 · 收敛');
  expect(el('#thForcedH').textContent).toBe('');

  el('#thSolve').click();
  const threeVolts = calls.at(-1);
  expect(threeVolts.body).toMatchObject({ net: '3V3', current_a: 0.1, include_loop_gnd: false });
  answer(threeVolts, 40, { feedback_iterations: 5, feedback_converged: false });
  await waitForResult();
  expect(feedback()).toBe('5 次 · 未收敛');
  expect(el('#thDrop').textContent).toBe('3V3 · 压降 2.000 mV · 焦耳热 0.400 mW');
  expect(el('#thBalance').textContent).toContain('3V3 · 0.1 A · 仅供电铜损');
  expect(el('#thBalance').textContent).not.toContain('回流铜损 · GND');
  expect(el('#thMetrics').textContent).toContain('较基准 ΔTb -4.0 °C');
  expect(el('#thMetrics .th-vs-base').title).toContain('+5V · 0.3 A · 含地回流');
});

test('switching rails or electrical ports cancels the prior temperature and resistance responses', async () => {
  const { calls, answer } = await openThermal('thermal-context-race');
  el('#thJoule').click();
  el('#thSolve').click();
  const oldTemperature = calls.at(-1);
  selectRail('3V3');
  expect(oldTemperature.signal.aborted).toBe(true);
  el('#thSolve').click();
  answer(calls.at(-1), 52, { thermal_stage: 'temperature',
    devices: [{ refdes: 'U1', power_w: 0.3, board_temp_c: 52 }] });
  await vi.waitFor(() => expect(calls.at(-1).body.stage).toBe('resistance'));
  const oldResistance = calls.at(-1);
  expect(oldResistance.body.net).toBe('3V3');
  answer(oldTemperature, 98);
  await drain();
  expect(el('#thMetrics').textContent).toContain('52.0');
  expect(el('#thDrop').textContent).toContain('3V3 · 压降 2.600 mV');

  state.railRolesByNet['3V3'] = [{ refdes: 'J1', role: 'source' }, { refdes: 'U1', role: 'sink' }];
  ThermalStudy.sync();
  expect(oldResistance.signal.aborted).toBe(true);
  expect(el('#thMetrics').textContent).toContain('待重算');
  el('#thSolve').click();
  expect(calls.at(-1).body.source_refs).toEqual(['J1']);
  answer(calls.at(-1), 49);
  await waitForResult();
  answer(oldResistance, 70, { devices: [{ refdes: 'U1', theta_ja_self_c_per_w: 99, cross_heating_rise_c: 0 }] });
  await drain();
  expect(el('#thMetrics').textContent).toContain('49.0');
  expect(el('#thTable .th-self').textContent).toBe('30.00');
});
