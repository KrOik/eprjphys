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
    devicePowers: [{ refdes: 'U1', dissipation_w: '2.0' }],
  });
  vi.stubGlobal('Bus', { on: vi.fn() });
  vi.stubGlobal('Router', { current: () => 'physics' });
  vi.stubGlobal('boardSceneKey', v => v);
  const component = { ref: 'U1', value: 'BUCK', role: 'buck', vin_v: 12, vout_v: 3.3, iq_a: 0.002, family: 'QFN' };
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
      dx_mm: 1.0,
      total_thermal_power_w: 2.0,
      ambient_heat_w: 2.0,
      face_heat_w: 1.4,
      face_convection_heat_w: 1.2,
      face_radiation_heat_w: 0.2,
      top_package_heat_w: 0.6,
      edge_heat_w: 0.0,
      board_sink_heat_w: 0.0,
      heat_balance_error_w: 0.0,
      h_conv_top_w_per_m2k: 10.0,
      h_conv_bottom_w_per_m2k: 5.0,
      devices: [{ refdes: 'U1', power_w: 2.0, board_temp_c: 55, junction_temp_c: 68, margin_c: 57, rating_violations: [], review_reasons: [] }],
      solid_3d_results: [
        {
          refdes: 'U1',
          solid_names: ['U1_epoxy_body'],
          voxel_count: 24,
          peak_temp_c: 68.0,
          mean_temp_c: 64.2,
          die_peak_temp_c: 68.0,
          pcb_contact_temp_c: 55.0,
          pcb_contact_area_mm2: 16.0,
          heat_to_board_w: 1.1,
          heat_to_ambient_w: 0.3,
          warnings: [],
        },
        {
          refdes: 'SOLID3D_UNMAPPED_1',
          solid_names: ['aluminum_heatsink_fin'],
          voxel_count: 180,
          peak_temp_c: 46.8,
          mean_temp_c: 44.5,
          die_peak_temp_c: 46.8,
          pcb_contact_temp_c: 42.9,
          pcb_contact_area_mm2: 16.0,
          heat_to_board_w: 0.0,
          heat_to_ambient_w: 0.6,
          warnings: [],
        },
      ],
      solid_3d_warnings: ['U2: missing 3D model file "missing.step"'],
      fields: [{}],
    };
  });
  ThermalStudy.init();
  find('#btnThermal').click();
  await vi.waitFor(() => expect(ctx.calls.length).toBeGreaterThanOrEqual(1));
  return ctx;
}

test('3D conduction bar toggles, forwards STEP/OBJ/KiCad/TIM fields, and renders solid_3d_results and warnings', async () => {
  const ctx = await setupHarness('solid-3d-ui');

  const toggleBtn = find('#th3dToggle');
  const bar = find('#th3dBar');
  expect(bar.hidden).toBe(true);
  toggleBtn.click();
  expect(bar.hidden).toBe(false);
  expect(toggleBtn.getAttribute('aria-expanded')).toBe('true');

  find('#thStepPath').value = 'mech/assembly.step';
  find('#thObjPath').value = 'mech/enclosure.obj';
  find('#thDiscoverKicad').checked = true;
  find('#thKicad3dDirs').value = '3dmodels, /opt/kicad/3d';
  find('#thTimThickMm').value = '0.25';
  find('#thTimK').value = '3.5';

  const before = ctx.calls.length;
  find('#thSolve').click();
  await vi.waitFor(() => expect(ctx.calls.length).toBeGreaterThan(before));

  const req = ctx.request;
  expect(req.step_path).toBe('mech/assembly.step');
  expect(req.obj_path).toBe('mech/enclosure.obj');
  expect(req.discover_kicad_models).toBe(true);
  expect(req.kicad_3dmodel_dirs).toEqual(['3dmodels', '/opt/kicad/3d']);
  expect(req.solid_3d_tim).toEqual({ thickness_mm: 0.25, k_w_per_mk: 3.5 });

  // Switch to the 3D 实体 tab and verify solid_3d_results + solid_3d_warnings render
  const solidTab = find('#thTabSolid3d');
  expect(solidTab.hidden).toBe(false);
  solidTab.click();

  const bodyText = find('#thTable').textContent;
  expect(bodyText).toContain('U1');
  expect(bodyText).toContain('SOLID3D_UNMAPPED_1');
  expect(bodyText).toContain('aluminum_heatsink_fin');
  expect(bodyText).toContain('46.80 °C');
  expect(bodyText).toContain('missing.step');
});
