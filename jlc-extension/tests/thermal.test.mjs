import { expect, test, vi } from 'vitest';
import { ThermalStudy, state } from 'panel:thermal';
import panel from '../iframe/src/html/physics_thermal.html?raw';

const find = selector => document.querySelector(selector);
const edit = async (key, value) => {
  const input = find('[data-spec="' + key + '"]');
  input.value = value;
  input.dispatchEvent(new Event('change', { bubbles: true }));
  await vi.waitFor(() => expect(find('#thSolve').disabled).toBe(false));
};

test('thermal study separates device loads, verifies limits and shares verdicts with the canvas', async () => {
  document.body.innerHTML = panel + '<div id="edsApp"></div><input id="railSelect" value="VCC">' +
    '<input id="inputCurrent" value="5"><input id="inputVoltage" value="5">' +
    '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
  Object.assign(state, { boardToken: 'test', boardDirty: false, devicePowers: [{refdes:'U4',dissipation_w:'0.1'}] });
  vi.stubGlobal('Bus', {on: vi.fn()});
  vi.stubGlobal('boardSceneKey', v => v);
  const component = {ref:'U4', value:'LDO', role:'ldo', vin_v:5, vout_v:3.3, iq_a:0.001, family:'SOT23'};
  vi.stubGlobal('ensureBoardScene', async () => ({components:[component], layers:[{name:'Top'}], pads:[]}));
  let hooks, request, device;
  vi.stubGlobal('createThermalCanvas', (_, cb) => {
    hooks = cb;
    return {fit:vi.fn(),update:vi.fn()};
  });
  const base = {ok:true,board_token:'test'};
  const response = {boundary_converged:true,feedback_converged:true,mesh_delta_c:0.2,heat_balance_error_w:0,
    mesh_converged:true,mesh_tolerance_c:0.5,dx_mm:0.5,mesh_reference_mm:0.125,
    mesh_history:[{dx_mm:0.5,peak_temp_c:31,max_junction_temp_c:55,step_delta_c:null},
      {dx_mm:0.25,peak_temp_c:32,max_junction_temp_c:60,step_delta_c:5},
      {dx_mm:0.125,peak_temp_c:32,max_junction_temp_c:60.2,step_delta_c:0.2}]};
  const limits = {rating_violations:[],review_reasons:[],rating_source:'<img src=bad>',thermal_source:'datasheet_catalog',
    mesh_reference_temp_c:60.2,mesh_delta_c:0.2,
    pd_max_w:0.6,iout_max_a:0.5,tj_max_c:125};
  vi.stubGlobal('bridgeRequest', async (_, method, data) => {
    if (data.catalog) return {...base, components:[component], packages:[]};
    request = data;
    device = {...limits,refdes:'U4',junction_temp_c:55,margin_c:70,power_w:data.devices[0].dissipation_w,
      thermal_model_source:data.devices[0].thermal_model_source};
    if (data.devices[0].pad_heat_only) Object.assign(device, {pad_heat_only:true, thermal_source:'pad_flux',
      board_temp_c:33, mesh_reference_temp_c:34, junction_temp_c:null, margin_c:null, tj_max_c:null, model_kind:'surface'});
    return {...base,...response,total_thermal_power_w:device.power_w,devices:[device],fields:[{}]};
  });
  ThermalStudy.init();
  find('#btnThermal').click();
  await vi.waitFor(() => expect(find('#thTable .th-good')).toBeTruthy());
  expect(request).toMatchObject({mesh_check:true,edge_cooling:true,connector_cooling:false,joule:false});
  expect(request.devices[0]).not.toHaveProperty('output_current_a');
  expect(find('#thDevice img')).toBeNull();
  expect(find('#thBalance').textContent).toContain('热平衡误差');
  expect(find('#thMeshReport tbody').rows.length).toBe(3);
  expect(find('#thMetrics').textContent).toContain('64.8');
  expect(find('#thDevice').textContent).toContain('+5.200 °C');
  limits.mesh_reference_temp_c = 127;
  await edit('dissipation_w','0.2');
  expect(find('#thTable .th-error')).toBeTruthy();
  expect(find('#thMetrics').textContent).toContain('-2.0');
  limits.mesh_reference_temp_c = 60.2;
  response.mesh_converged = false;
  response.mesh_stop_reason = '达到上限';
  await edit('dissipation_w','0.11');
  expect(find('#thMeshReport summary').textContent).toContain('达到上限');
  expect(find('#thermalStudy .th-good')).toBeNull();
  response.mesh_converged = true;
  await edit('output_current_a', '0.5');
  expect(request.devices[0]).toMatchObject({output_current_a:0.5,dissipation_w:0.855});
  expect(find('#thStatus').textContent).toContain('耗散功率超限');
  expect(hooks.severity(device)).toBe('fail');
  await edit('dissipation_w', '0.1');
  expect(request.devices[0]).not.toHaveProperty('output_current_a');
  expect(hooks.severity(device)).toBe('ok');
  limits.rating_violations = ['超过额定输出电流'];
  await edit('theta_jb_c_per_w', '15');
  expect(request.devices[0].theta_jb_c_per_w).toBe(15);
  expect(find('#thTable .th-error')).toBeTruthy();
  limits.rating_violations = [];
  response.boundary_converged = false;
  await edit('theta_jc_c_per_w', '30');
  expect(find('#thermalStudy .th-good')).toBeNull();
  expect(hooks.severity(device)).toBe('warn');
  response.boundary_converged = true;
  limits.thermal_source = 'user';
  await edit('dissipation_w','0.16');
  expect(find('#thDevice').textContent).toContain('缺少标定依据');
  expect(find('#thermalStudy .th-good')).toBeNull();
  await edit('thermal_model_source',' Lab 14 ');
  expect(request.devices[0].thermal_model_source).toBe('Lab 14');
  expect(find('#thTable .th-good')).toBeTruthy();
  expect(find('[data-spec="pad_heat_only"]').checked).toBe(false);
  await edit('heatsink_rth_c_per_w','12');
  find('[data-spec="pad_heat_only"]').click();
  await vi.waitFor(() => expect(find('#thSolve').disabled).toBe(false));
  expect(request.devices[0]).toEqual({refdes:'U4',dissipation_w:0.16,pad_heat_only:true});
  for (const key of ['tj_max_c','theta_jb_c_per_w','theta_jc_c_per_w','thermal_model_source','heatsink_rth_c_per_w']) {
    expect(find('[data-spec="'+key+'"]').disabled).toBe(true);
  }
  expect(find('[data-trial="sink"]').disabled).toBe(true);
  expect(find('#thApply').disabled).toBe(true);
  expect(find('#thDevice').textContent).toContain('不能验证实际结温');
  expect(find('#thTable').textContent).toContain('34.0 °C');
  expect(find('#thTable').textContent).toContain('仅板温');
  expect(find('#thermalStudy .th-good')).toBeNull();
  find('[data-spec="pad_heat_only"]').click();
  await vi.waitFor(() => expect(find('#thSolve').disabled).toBe(false));
  expect(request.devices[0]).toMatchObject({heatsink_rth_c_per_w:12,thermal_model_source:'Lab 14'});
  expect(request.devices[0]).not.toHaveProperty('pad_heat_only');
  await edit('theta_jb_c_per_w','16');
  expect(request.devices[0]).not.toHaveProperty('thermal_model_source');
  limits.review_reasons = ['封装待核对'];
  await edit('dissipation_w', '0.15');
  expect(find('#thDevice').textContent).toContain('封装待核对');
  expect(hooks.severity(device)).toBe('warn');
  delete limits.review_reasons;
  delete limits.rating_violations;
  await edit('dissipation_w', '0.12');
  expect(find('#thStatus').textContent).toContain('请更新配套引擎');
  expect(find('#thermalStudy .th-good')).toBeNull();
});
