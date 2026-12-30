import { expect, test, vi } from 'vitest';
import { ThermalStudy, state } from 'panel:thermal';
import panel from '../iframe/src/html/physics_thermal.html?raw';

const find = selector => document.querySelector(selector);

async function setupHarness(boardToken) {
  document.body.innerHTML = panel + '<div id="edsApp"></div><input id="railSelect" value="VCC">' +
    '<input id="inputCurrent" value="5"><input id="inputVoltage" value="5">' +
    '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
  Object.assign(state, {
    boardToken,
    boardDirty: false,
    intentData: null,
    devicePowers: [{ refdes: 'U4', dissipation_w: '1.0' }],
  });
  vi.stubGlobal('Bus', { on: vi.fn() });
  vi.stubGlobal('Router', { current: () => 'physics' });
  vi.stubGlobal('boardSceneKey', v => v);
  const component = { ref: 'U4', value: 'LDO', role: 'ldo', vin_v: 5, vout_v: 3.3, iq_a: 0.001, family: 'SOT23' };
  vi.stubGlobal('ensureBoardScene', async () => ({ components: [component], layers: [{ name: 'TopLayer' }, { name: 'BottomLayer' }], pads: [] }));
  const ctx = { calls: [], request: null };
  vi.stubGlobal('createThermalCanvas', () => ({ fit: vi.fn(), update: vi.fn() }));
  vi.stubGlobal('bridgeRequest', async (_, _method, data) => {
    if (data.catalog) return { ok: true, board_token: boardToken, components: [component], packages: [] };
    ctx.request = data;
    ctx.calls.push(data);
    return {
      ok: true,
      board_token: boardToken,
      boundary_converged: true,
      feedback_converged: true,
      dx_mm: 0.5,
      total_thermal_power_w: 1.0,
      ambient_heat_w: 0.4,
      face_heat_w: 0.4,
      face_convection_heat_w: 0.0,
      face_radiation_heat_w: 0.4,
      top_package_heat_w: 0.0,
      edge_heat_w: 0.0,
      board_sink_heat_w: 0.0,
      chassis_heat_w: 0.35,
      clamp_heat_w: [0.25],
      heat_balance_error_w: 0.0,
      h_conv_top_w_per_m2k: 0.0,
      h_conv_bottom_w_per_m2k: 0.0,
      devices: [{ refdes: 'U4', power_w: 1.0, board_temp_c: 65, junction_temp_c: 75, margin_c: 50, rating_violations: [], review_reasons: [] }],
      fields: [{}],
    };
  });
  ThermalStudy.init();
  find('#btnThermal').click();
  await vi.waitFor(() => expect(ctx.calls.length).toBeGreaterThanOrEqual(1));
  return ctx;
}

test('vacuum mode, radiation_sink_temp_c, chassis_contacts, edge_clamps, and balance readouts', async () => {
  const ctx = await setupHarness('vac-chassis-ui');

  // Switch to vacuum mode and set radiation_sink_temp_c = -150
  const convEl = find('#thConvection');
  expect([...convEl.options].map(o => o.value)).toEqual(
    expect.arrayContaining(['horizontal', 'vertical', 'forced', 'constant', 'vacuum']),
  );
  convEl.value = 'vacuum';
  convEl.dispatchEvent(new Event('change', { bubbles: true }));

  const radSinkEl = find('#thRadSink');
  radSinkEl.value = '-150';
  radSinkEl.dispatchEvent(new Event('change', { bubbles: true }));

  // Add a chassis contact and an edge clamp via UI buttons
  find('#thAddChassis').click();
  find('#thAddClamp').click();

  // Trigger solve
  const before = ctx.calls.length;
  find('#thSolve').click();
  await vi.waitFor(() => expect(ctx.calls.length).toBeGreaterThan(before));

  const req = ctx.request;
  expect(req.convection).toBe('vacuum');
  expect(req.radiation_sink_temp_c).toBe(-150);
  expect(Array.isArray(req.chassis_contacts)).toBe(true);
  expect(req.chassis_contacts).toHaveLength(1);
  expect(Array.isArray(req.edge_clamps)).toBe(true);
  expect(req.edge_clamps).toHaveLength(1);

  // Balance panel must display chassis_heat_w and clamp_heat_w
  const balText = find('#thBalance').textContent;
  expect(balText).toContain('机壳/冷板');
  expect(balText).toContain('0.3500 W');
  expect(balText).toContain('板边夹持');
  expect(balText).toContain('0.2500 W');
});

test('constant convection mode allows h_conv = 0 without validation error', async () => {
  const ctx = await setupHarness('const-zero-h');
  const convEl = find('#thConvection');
  convEl.value = 'constant';
  convEl.dispatchEvent(new Event('change', { bubbles: true }));

  expect(find('#thForcedBar').hidden).toBe(false);
  find('#thHTop').value = '0';
  find('#thHBot').value = '0';

  const before = ctx.calls.length;
  find('#thSolve').click();
  await vi.waitFor(() => expect(ctx.calls.length).toBeGreaterThan(before));

  expect(ctx.request.convection).toBe('constant');
  expect(ctx.request.h_conv_top_w_per_m2k).toBe(0);
  expect(ctx.request.h_conv_bottom_w_per_m2k).toBe(0);
});
