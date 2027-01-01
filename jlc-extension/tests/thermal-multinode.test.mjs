import { expect, test, vi } from 'vitest';
import { ThermalStudy, state } from 'panel:thermal';
import panel from '../iframe/src/html/physics_thermal.html?raw';

const find = selector => document.querySelector(selector);

function makeMultiNodeResponse(boardToken, req) {
  const devReq = req.devices[0];
  const isLegacy = devReq.interconnect_mode === 'legacy_2r';
  const voidFrac = Number(devReq.interconnect?.void_fraction || 0);
  const tj = isLegacy ? 82.0 : (74.5 + voidFrac * 20.0);
  return {
    ok: true,
    board_token: boardToken,
    mode: 'steady',
    ambient_temp_c: req.ambient_temp_c,
    dx_mm: req.dx_mm,
    nx: 2,
    ny: 2,
    origin_mm: [0, 0],
    peak_temp_c: 54.0,
    min_temp_c: 25.0,
    boundary_converged: true,
    feedback_converged: true,
    heat_balance_error_w: 1e-6,
    heat_balance_ok: true,
    total_thermal_power_w: devReq.dissipation_w,
    thermal_stage: 'full',
    resistance_pending: false,
    fields: [{ layer: 'Top', temp_c: [25.0, 40.0, 54.0, 32.0] }],
    devices: [
      {
        refdes: 'U1',
        power_w: devReq.dissipation_w,
        board_temp_c: 54.0,
        junction_temp_c: tj,
        case_top_temp_c: isLegacy ? null : 71.2,
        tj_max_c: 125.0,
        margin_c: 125.0 - tj,
        over_temp: false,
        heat_to_board_w: 1.88,
        heat_to_top_w: 0.12,
        heat_to_board_ratio: 0.94,
        heat_to_epad_w: isLegacy ? null : 1.56,
        heat_to_leads_w: isLegacy ? null : 0.32,
        psi_jt_implied_c_per_w: isLegacy ? null : 1.65,
        psi_jb_implied_c_per_w: isLegacy ? null : 10.25,
        psi_jt_spec_c_per_w: devReq.psi_jt_c_per_w ?? 2.0,
        psi_jb_spec_c_per_w: devReq.psi_jb_c_per_w ?? 12.0,
        model_kind: '2r',
        network_topology: isLegacy ? 'legacy_2r' : 'epad_leads',
        theta_jb: devReq.theta_jb_c_per_w ?? 12.0,
        theta_jc: devReq.theta_jc_c_per_w ?? 20.0,
        theta_jc_bottom: devReq.theta_jc_bottom_c_per_w ?? 3.0,
        rating_violations: [],
        review_reasons: [],
        rating_source: 'datasheet',
        thermal_source: 'user',
      },
    ],
  };
}

test('thermal panel displays multi-node readouts and submits edited interconnect overrides', async () => {
  const boardToken = 'multinode-ui-token';
  document.body.innerHTML = panel + '<div id="edsApp"></div><input id="railSelect" value="VCC">' +
    '<input id="inputCurrent" value="5"><input id="inputVoltage" value="5">' +
    '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
  Object.assign(state, {
    boardToken,
    boardDirty: false,
    devicePowers: [{
      refdes: 'U1',
      dissipation_w: '2.0',
      theta_jb_c_per_w: 12.0,
      theta_jc_c_per_w: 20.0,
      thermal_source: 'user',
    }],
  });
  vi.stubGlobal('Bus', { on: vi.fn() });
  vi.stubGlobal('Router', { current: () => 'physics' });
  vi.stubGlobal('boardSceneKey', v => v);
  const component = { ref: 'U1', value: 'BUCK', role: 'ic', family: 'QFN-16' };
  vi.stubGlobal('ensureBoardScene', async () => ({ components: [component], layers: [{ name: 'Top' }], pads: [] }));
  vi.stubGlobal('createThermalCanvas', () => ({
    fit: vi.fn(),
    update: vi.fn(),
    setHoverTemp: vi.fn(),
    setOverlay: vi.fn(),
    resize: vi.fn(),
  }));

  const submittedRequests = [];
  vi.stubGlobal('bridgeRequest', vi.fn(async (_, method, body) => {
    if (body?.catalog) {
      return {
        ok: true,
        board_token: boardToken,
        components: [{
          ref: 'U1',
          name: 'BUCK',
          footprint: 'QFN-16-EP',
          layer: 'Top',
          role: 'ic',
          family: 'QFN-16',
          auto_enable_heat: true,
          estimated_dissipation_w: 2.0,
          theta_jb: 12.0,
          theta_jc: 20.0,
          theta_jb_source: 'datasheet_catalog',
          theta_jc_source: 'datasheet_catalog',
          tj_max_c: 125.0,
        }],
        packages: [{ family: 'QFN-16', jb: 12.0, jc: 20.0, limit: 125.0 }],
      };
    }
    submittedRequests.push(structuredClone(body));
    return makeMultiNodeResponse(boardToken, body);
  }));

  ThermalStudy.init();
  find('#btnThermal').click();
  await vi.waitFor(() => expect(submittedRequests.length).toBeGreaterThanOrEqual(1));

  // Verify multi-node readouts in the thermal model drawer
  const modelText = find('.th-model')?.textContent || '';
  expect(modelText).toContain('epad_leads');
  expect(modelText).toContain('71.2');
  expect(modelText).toContain('EPAD 散热');
  expect(modelText).toContain('1.56');
  expect(modelText).toContain('引脚散热');
  expect(modelText).toContain('0.32');
  expect(modelText).toContain('等效 ΨJT');
  expect(modelText).toContain('1.65');
  expect(modelText).toContain('等效 ΨJB');
  expect(modelText).toContain('10.25');

  // Edit theta_jc_bottom_c_per_w, psi_jt_c_per_w, void_fraction, stencil_coverage, leadframe_alloy
  const setVal = (sel, val) => {
    const el = find(sel);
    expect(el).toBeTruthy();
    el.value = String(val);
    el.dispatchEvent(new Event('change', { bubbles: true }));
  };
  setVal('[data-spec="theta_jc_bottom_c_per_w"]', 3.5);
  setVal('[data-spec="psi_jt_c_per_w"]', 1.8);
  setVal('[data-spec="psi_jb_c_per_w"]', 10.5);
  setVal('[data-ic="void_fraction"]', 0.25);
  setVal('[data-ic="stencil_coverage"]', 0.65);
  setVal('[data-ic="leadframe_alloy"]', 'alloy42');

  const beforeCount = submittedRequests.length;
  find('#thSolve').click();
  await vi.waitFor(() => expect(submittedRequests.length).toBeGreaterThan(beforeCount));

  const latestDev = submittedRequests.at(-1).devices[0];
  expect(latestDev.theta_jc_bottom_c_per_w).toBe(3.5);
  expect(latestDev.psi_jt_c_per_w).toBe(1.8);
  expect(latestDev.psi_jb_c_per_w).toBe(10.5);
  expect(latestDev.interconnect).toEqual({
    void_fraction: 0.25,
    stencil_coverage: 0.65,
    leadframe_alloy: 'alloy42',
  });

  // Switch to legacy_2r opt-out and verify submission
  setVal('[data-spec="interconnect_mode"]', 'legacy_2r');
  const beforeLegacy = submittedRequests.length;
  find('#thSolve').click();
  await vi.waitFor(() => expect(submittedRequests.length).toBeGreaterThan(beforeLegacy));
  expect(submittedRequests.at(-1).devices[0].interconnect_mode).toBe('legacy_2r');
  expect(find('.th-model')?.textContent || '').toContain('legacy_2r');
});
