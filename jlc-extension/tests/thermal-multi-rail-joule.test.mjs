import { expect, test, vi } from 'vitest';
import { state, ThermalStudy } from 'panel:thermal';
import panel from '../iframe/src/html/physics_thermal.html?raw';

const el = selector => document.querySelector(selector);

async function openMultiRailThermal(boardToken) {
  document.body.innerHTML = panel + '<div id="edsApp"></div><input id="railSelect" value="+12V_IN">' +
    '<input id="inputCurrent" value="5"><input id="inputVoltage" value="12">' +
    '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
  Object.assign(state, {
    boardToken,
    boardDirty: false,
    boardSummary: null,
    railRolesByNet: {
      '+12V_IN': [{ refdes: 'J1', role: 'source' }, { refdes: 'U1', role: 'sink' }],
      '+5V_SYS': [{ refdes: 'U1', role: 'source' }, { refdes: 'Q1', role: 'sink' }],
      '+3V3_IO': [{ refdes: 'U2', role: 'source' }, { refdes: 'U3', role: 'sink' }],
    },
    rails: [
      { net: '+12V_IN', nominal_voltage_v: 12, operating_current_a: 4.5, suggested_current_a: 4.2, stress_current_a: 8 },
      { net: '+5V_SYS', nominal_voltage_v: 5, operating_current_a: 3.2, suggested_current_a: 3.0 },
      { net: '+3V3_IO', nominal_voltage_v: 3.3, operating_current_a: 1.8, suggested_current_a: 1.5 },
      { net: '+1V8_AUX', nominal_voltage_v: 1.8, suggested_current_a: 0.4 },
    ],
    devicePowers: [{ refdes: 'U1', dissipation_w: '2.4' }],
    intentData: null,
    intentDirty: false,
    paramsEditedSinceSolve: false,
  });

  vi.stubGlobal('Bus', { on: vi.fn() });
  vi.stubGlobal('Router', { current: () => 'physics' });
  vi.stubGlobal('boardSceneKey', v => v);
  const components = [{ ref: 'U1', value: 'Buck IC', role: 'dcdc', family: 'QFN', layer: 'Top' }];
  vi.stubGlobal('ensureBoardScene', async () => ({ components, layers: [{ name: 'Top' }, { name: 'Bottom' }], pads: [] }));
  vi.stubGlobal('createThermalCanvas', () => ({ fit: vi.fn(), update: vi.fn() }));

  const calls = [];
  vi.stubGlobal('bridgeRequest', async (_path, _method, body) => {
    const base = { ok: true, board_token: boardToken };
    if (body.catalog) return { ...base, components, packages: [] };
    calls.push(body);
    const rails = Array.isArray(body.joule_rails) ? body.joule_rails : [];
    const railLosses = rails.map((r, i) => ({
      net: r.net,
      current_a: r.current_a,
      supply_joule_power_w: 0.3 + i * 0.1,
      ground_joule_power_w: r.include_loop_gnd ? 0.14 : 0,
      joule_power_w: 0.3 + i * 0.1 + (r.include_loop_gnd ? 0.14 : 0),
      drop_mv: 12.5 + i,
      include_loop_gnd: Boolean(r.include_loop_gnd),
      return_net: r.include_loop_gnd ? 'GND' : null,
    }));
    const supplyW = railLosses.reduce((s, r) => s + r.supply_joule_power_w, 0);
    const groundW = railLosses.reduce((s, r) => s + r.ground_joule_power_w, 0);
    const totalJouleW = supplyW + groundW;
    return {
      ...base,
      boundary_converged: true,
      feedback_converged: true,
      feedback_iterations: 3,
      heat_balance_ok: true,
      heat_balance_error_w: 0,
      dx_mm: body.dx_mm,
      peak_temp_c: 89.4,
      device_power_w: 2.4,
      joule_power_w: totalJouleW,
      supply_joule_power_w: supplyW,
      ground_joule_power_w: groundW,
      joule_rails: railLosses,
      return_net: groundW > 0 ? 'GND' : null,
      drop_mv: railLosses.length ? Math.max(...railLosses.map(r => r.drop_mv)) : null,
      total_thermal_power_w: 2.4 + totalJouleW,
      devices: [{
        refdes: 'U1',
        power_w: 2.4,
        board_temp_c: 89.4,
        junction_temp_c: 104.2,
        margin_c: 20.8,
        tj_max_c: 125,
        rating_violations: [],
        review_reasons: [],
      }],
      fields: [{}],
    };
  });

  ThermalStudy.init();
  el('#btnThermal').click();
  await vi.waitFor(() => expect(calls.length).toBeGreaterThanOrEqual(1));
  if (el('#thAutoSolve').checked) el('#thAutoSolve').click();
  return calls;
}

test('multi-rail Joule selector renders all rails, serializes joule_rails, and shows summed copper loss', async () => {
  const calls = await openMultiRailThermal('multi-rail-ui');

  // Enable Joule heating -> displays all 4 configured rails, pre-selecting focused +12V_IN
  el('#thJoule').click();
  expect(el('#thDC').hidden).toBe(false);
  expect(document.querySelectorAll('.th-rail-row')).toHaveLength(4);
  expect(el('#thRailsCount').textContent).toBe('(1/4)');
  expect(el('[data-rail-enable="+12V_IN"]').checked).toBe(true);
  expect(el('[data-rail-enable="+5V_SYS"]').checked).toBe(false);
  expect(el('[data-rail-current="+12V_IN"]').value).toBe('4.5');

  // Single-rail request preserves legacy top-level fields alongside joule_rails
  el('#thSolve').click();
  await vi.waitFor(() => expect(el('#thSolve').disabled).toBe(false));
  const singleReq = calls.at(-1);
  expect(singleReq).toMatchObject({ joule: true, net: '+12V_IN', current_a: 4.5, include_loop_gnd: true });
  expect(singleReq.joule_rails).toHaveLength(1);
  expect(singleReq.joule_rails[0]).toMatchObject({ net: '+12V_IN', current_a: 4.5, include_loop_gnd: true });

  // Enable +5V_SYS and +3V3_IO, disable ground return on +3V3_IO, and edit +5V_SYS current
  el('[data-rail-enable="+5V_SYS"]').click();
  el('[data-rail-enable="+3V3_IO"]').click();
  el('[data-rail-gnd="+3V3_IO"]').click();
  const cur5v = el('[data-rail-current="+5V_SYS"]');
  cur5v.value = '3.6';
  cur5v.dispatchEvent(new Event('change', { bubbles: true }));
  expect(el('#thRailsCount').textContent).toBe('(3/4)');

  // Editing currents in Thermal Study remains trial-local (never mutates state.rails)
  expect(state.rails.find(r => r.net === '+5V_SYS').operating_current_a).toBe(3.2);

  // Multi-rail solve serializes ordered joule_rails without misleading single-rail top-level net
  el('#thSolve').click();
  await vi.waitFor(() => expect(calls.at(-1).joule_rails?.length).toBe(3));
  await vi.waitFor(() => expect(el('#thSolve').disabled).toBe(false));
  const multiReq = calls.at(-1);
  expect(multiReq.joule).toBe(true);
  expect(multiReq.net).toBeUndefined();
  expect(multiReq.joule_rails.map(r => [r.net, r.current_a, r.include_loop_gnd])).toEqual([
    ['+12V_IN', 4.5, true],
    ['+5V_SYS', 3.6, true],
    ['+3V3_IO', 1.8, false],
  ]);

  // Summed copper loss readout and per-rail breakdown appear in inspector
  expect(el('#thJouleSummary').textContent).toContain('累计铜损:');
  expect(el('#thJouleSummary').textContent).toContain('各网络铜损独立求解后叠加至热场');
  expect(el('#thBalance').textContent).toContain('+12V_IN 铜损');
  expect(el('#thBalance').textContent).toContain('+5V_SYS 铜损');
  expect(el('#thBalance').textContent).toContain('+3V3_IO 铜损');
  expect(el('#thDrop').textContent).toContain('3 路供电');

  // Select-all toggles all 4 rails and Apply Suggested populates suggested currents
  el('#thRailsSelectAll').click();
  expect(el('#thRailsCount').textContent).toBe('(4/4)');
  expect(el('[data-rail-current="+1V8_AUX"]').value).toBe('');
  expect(el('#thUseSuggested').hidden).toBe(false);
  el('#thUseSuggested').click();
  expect(el('[data-rail-current="+1V8_AUX"]').value).toBe('0.4');
});
