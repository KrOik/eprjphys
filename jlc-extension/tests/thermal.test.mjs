import { expect, test, vi } from 'vitest';
import { ThermalStudy, state } from 'panel:thermal';
import panel from '../iframe/src/html/physics_thermal.html?raw';

const find = selector => document.querySelector(selector);
const fullResistance = {theta_ja_self_c_per_w:24,theta_ja_effective_c_per_w:25,cross_heating_rise_c:0};
const edit = async (key, value) => {
  const input = find('[data-spec="' + key + '"]');
  input.value = value;
  vi.useFakeTimers();
  try {
    input.dispatchEvent(new Event('change', { bubbles: true }));
    await vi.advanceTimersByTimeAsync(400);
    expect(find('#thSolve').disabled).toBe(false);
  } finally {
    vi.useRealTimers();
  }
};

async function setupThermalHarness(boardToken) {
  document.body.innerHTML = panel + '<div id="edsApp"></div><input id="railSelect" value="VCC">' +
    '<input id="inputCurrent" value="5"><input id="inputVoltage" value="5">' +
    '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
  Object.assign(state, { boardToken, boardDirty: false, devicePowers: [{refdes:'U4',dissipation_w:'0.1'}] });
  vi.stubGlobal('Bus', {on: vi.fn()});
  vi.stubGlobal('Router', { current: () => 'physics' });
  vi.stubGlobal('boardSceneKey', v => v);
  const component = {ref:'U4', value:'LDO', role:'ldo', vin_v:5, vout_v:3.3, iq_a:0.001, family:'SOT23'};
  vi.stubGlobal('ensureBoardScene', async () => ({components:[component], layers:[{name:'Top'}], pads:[]}));
  const ctx = { hooks: null, request: null, device: null, calls: [] };
  vi.stubGlobal('createThermalCanvas', (_, cb) => {
    ctx.hooks = cb;
    return {fit:vi.fn(),update:vi.fn()};
  });
  const base = {ok:true,board_token:boardToken};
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
    ctx.request = data;
    ctx.calls.push(data);
    ctx.device = {...limits,...fullResistance,refdes:'U4',junction_temp_c:55,margin_c:70,power_w:data.devices[0].dissipation_w,
      thermal_model_source:data.devices[0].thermal_model_source};
    if (data.devices[0].pad_heat_only) Object.assign(ctx.device, {pad_heat_only:true, thermal_source:'pad_flux',
      board_temp_c:33, mesh_reference_temp_c:34, junction_temp_c:null, margin_c:null, tj_max_c:null, model_kind:'surface'});
    const mesh = data.mesh_check ? {} : {mesh_converged:null,mesh_reference_mm:null,mesh_delta_c:null,
      mesh_history:response.mesh_history.slice(0,1)};
    if (!data.mesh_check) delete ctx.device.mesh_reference_temp_c;
    return {...base,...response,...mesh,total_thermal_power_w:ctx.device.power_w,devices:[ctx.device],fields:[{}]};
  });
  ThermalStudy.init();
  find('#btnThermal').click();
  await vi.waitFor(() => expect(ctx.calls).toHaveLength(1));
  return { ctx, response, limits };
}

test('thermal study initial load and ambient temperature debounce', async () => {
  const { ctx } = await setupThermalHarness('test-debounce');
  expect(ctx.request).toMatchObject({mesh_check:false,edge_cooling:true,connector_cooling:false,joule:false,
    radiation:true,copper:true,vias:true,dx_mm:0.5});
  expect(find('#thMeshReport summary').textContent).toContain('网格未复核');
  expect(find('#thTable .th-good')).toBeNull();
  vi.useFakeTimers();
  try {
    for (const value of ['26','27','25']) {
      find('#thAmbient').value = value;
      find('#thAmbient').dispatchEvent(new Event('change', { bubbles: true }));
      await vi.advanceTimersByTimeAsync(80);
    }
    expect(ctx.calls).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(400);
    expect(ctx.calls).toHaveLength(2);
    expect(ctx.request.ambient_temp_c).toBe(25);
  } finally {
    vi.useRealTimers();
  }
});

test('thermal study mesh check, rating limits, and review reasons share verdicts with canvas', async () => {
  const { ctx, response, limits } = await setupThermalHarness('test-limits');
  ctx.calls.length = 0;
  find('#thMeshCheck').click();
  expect(find('#thAutoSolve').checked).toBe(false);
  expect(ctx.calls).toHaveLength(0);
  find('#thSolve').click();
  await vi.waitFor(() => expect(find('#thTable .th-good')).toBeTruthy());
  expect(ctx.calls).toHaveLength(1);
  find('#thAutoSolve').click();
  expect(ctx.request).toMatchObject({mesh_check:true,edge_cooling:true,connector_cooling:false,joule:false});
  expect(ctx.request.devices[0]).not.toHaveProperty('output_current_a');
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
  expect(ctx.request.devices[0]).toMatchObject({output_current_a:0.5,dissipation_w:0.855});
  expect(find('#thStatus').textContent).toContain('耗散功率超限');
  expect(ctx.hooks.severity(ctx.device)).toBe('fail');
  await edit('dissipation_w', '0.1');
  expect(ctx.request.devices[0]).not.toHaveProperty('output_current_a');
  expect(ctx.hooks.severity(ctx.device)).toBe('ok');
  expect(ctx.request.devices[0]).not.toHaveProperty('use_package_model');
  find('[data-spec="use_package_model"]').click();
  await vi.waitFor(() => expect(ctx.request.devices[0].use_package_model).toBe(true));
  limits.rating_violations = ['超过额定输出电流'];
  await edit('theta_jb_c_per_w', '15');
  expect(ctx.request.devices[0].theta_jb_c_per_w).toBe(15);
  expect(find('#thTable .th-error')).toBeTruthy();
  limits.rating_violations = [];
  response.boundary_converged = false;
  await edit('theta_jc_c_per_w', '30');
  expect(find('#thermalStudy .th-good')).toBeNull();
  expect(ctx.hooks.severity(ctx.device)).toBe('warn');
  response.boundary_converged = true;
  limits.thermal_source = 'user';
  const ratingSource = limits.rating_source;
  limits.rating_source = '';
  limits.review_reasons = ['手动热阻缺少标定依据'];
  await edit('dissipation_w','0.16');
  expect(find('#thDevice').textContent.match(/缺少标定依据/g)).toHaveLength(1);
  expect(find('#thDevice').textContent.match(/额定值(?:来源)?待核对/g)).toEqual(['额定值来源待核对']);
  limits.rating_source = ratingSource;
  limits.review_reasons = [];
  expect(find('#thermalStudy .th-good')).toBeNull();
  await edit('thermal_model_source',' Lab 14 ');
  expect(ctx.request.devices[0].thermal_model_source).toBe('Lab 14');
  expect(find('#thTable .th-good')).toBeTruthy();
});

test('thermal study toggles pad-heat-only mode and restores heatsink and model source', async () => {
  const { ctx, limits } = await setupThermalHarness('test-pad-only');
  find('#thMeshCheck').click();
  find('#thSolve').click();
  await vi.waitFor(() => expect(find('#thTable .th-good')).toBeTruthy());
  find('#thAutoSolve').click();
  limits.thermal_source = 'user';
  find('[data-spec="use_package_model"]').click();
  await vi.waitFor(() => expect(ctx.request.devices[0].use_package_model).toBe(true));
  await edit('theta_jb_c_per_w', '15');
  await edit('theta_jc_c_per_w', '30');
  await edit('dissipation_w', '0.16');
  await edit('thermal_model_source', ' Lab 14 ');
  expect(find('[data-spec="pad_heat_only"]').checked).toBe(false);
  await edit('heatsink_rth_c_per_w', '12');
  const callsBeforeOn = ctx.calls.length;
  find('[data-spec="pad_heat_only"]').click();
  await vi.waitFor(() => expect(ctx.calls.length).toBeGreaterThan(callsBeforeOn));
  await vi.waitFor(() => expect(find('#thSolve').disabled).toBe(false));
  expect(ctx.request.devices[0]).toEqual({refdes:'U4',dissipation_w:0.16,pad_heat_only:true,
    power_source:'user_manual',power_basis:'用户填写器件耗散功率'});
  for (const key of ['tj_max_c','theta_jb_c_per_w','theta_jc_c_per_w','thermal_model_source','heatsink_rth_c_per_w']) {
    expect(find('[data-spec="'+key+'"]').disabled).toBe(true);
  }
  expect(find('[data-trial="sink"]').disabled).toBe(true);
  expect(find('#thApply').disabled).toBe(true);
  expect(find('#thDevice').textContent.match(/不能验证实际结温/g)).toHaveLength(1);
  expect(find('#thTable').textContent).toContain('34.0 °C');
  expect(find('#thTable').textContent).toContain('仅板温');
  expect(find('#thermalStudy .th-good')).toBeNull();
  const callsBeforeOff = ctx.calls.length;
  find('[data-spec="pad_heat_only"]').click();
  await vi.waitFor(() => expect(ctx.calls.length).toBeGreaterThan(callsBeforeOff));
  await vi.waitFor(() => expect(find('#thSolve').disabled).toBe(false));
  expect(ctx.request.devices[0]).toMatchObject({heatsink_rth_c_per_w:12,thermal_model_source:'Lab 14'});
  expect(ctx.request.devices[0]).not.toHaveProperty('pad_heat_only');
  await edit('theta_jb_c_per_w', '16');
  expect(ctx.request.devices[0]).not.toHaveProperty('thermal_model_source');
});

test('thermal study surfaces review warnings and outdated engine fallback notice', async () => {
  const { ctx, limits } = await setupThermalHarness('test-fallback');
  find('#thMeshCheck').click();
  find('#thSolve').click();
  await vi.waitFor(() => expect(find('#thTable .th-good')).toBeTruthy());
  find('#thAutoSolve').click();
  limits.review_reasons = ['封装待核对'];
  await edit('dissipation_w', '0.15');
  expect(find('#thDevice').textContent).toContain('封装待核对');
  expect(ctx.hooks.severity(ctx.device)).toBe('warn');
  delete limits.review_reasons;
  delete limits.rating_violations;
  await edit('dissipation_w', '0.12');
  expect(find('#thStatus').textContent).toContain('请更新配套引擎');
  expect(find('#thermalStudy .th-good')).toBeNull();
});

test('thermal study preserves manual heatsink Rth, respects autoSolve on rail switch, and recovers from load failure', async () => {
  document.body.innerHTML = panel + '<div id="edsApp"></div><select id="railSelect"><option value="VCC" selected>VCC</option><option value="V3V3">V3V3</option></select>' +
    '<input id="inputCurrent" value="2.5"><input id="inputVoltage" value="5">' +
    '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
  Object.assign(state, {
    boardToken: 'b-retry',
    boardDirty: false,
    rails: [{net:'VCC',stress_current_a:2.5,suggested_current_a:0.033}, {net:'V3V3',operating_current_a:0.04,max_current_a:1.2}],
    devicePowers: [{ refdes: 'U1', dissipation_w: '0.5', heatsink_rth_c_per_w: 8.5 }],
  });
  vi.stubGlobal('Bus', { on: vi.fn() });
  vi.stubGlobal('boardSceneKey', v => v);
  vi.stubGlobal('Router', { current: () => 'physics' });
  vi.stubGlobal('getActiveBoundaryOverrides', () => ({ source_refs: [], sink_refs: [], sink_currents: {}, sink_weights: {} }));
  const comp = { ref: 'U1', value: 'BUCK', role: 'dcdc', family: 'QFN-16', layer: 'Top' };
  let failCatalog = true;
  vi.stubGlobal('ensureBoardScene', async () => ({ components: [comp], layers: [{ name: 'Top' }, { name: 'Bottom' }], pads: [] }));
  vi.stubGlobal('createThermalCanvas', () => ({ fit: vi.fn(), update: vi.fn(), setHoverTemp: vi.fn() }));
  const solveReqs = [];
  vi.stubGlobal('bridgeRequest', async (_, _method, data) => {
    if (data.catalog) {
      if (failCatalog) throw new Error('bridge busy');
      return { ok: true, board_token: 'b-retry', components: [comp], packages: [{ family: 'QFN-16', jb: 15, jc: 10, limit: 125 }] };
    }
    solveReqs.push(data);
    return {
      ok: true,
      board_token: 'b-retry',
      boundary_converged: true,
      feedback_converged: true,
      mesh_converged: true,
      mesh_delta_c: 0.1,
      mesh_tolerance_c: 0.5,
      dx_mm: 0.5,
      mesh_reference_mm: 0.25,
      heat_balance_error_w: 0,
      total_thermal_power_w: 0.5,
      fields: [{ layer: 'Top', temp_c: [35] }],
      devices: [{
        ...fullResistance,
        refdes: 'U1',
        board_temp_c: 40,
        junction_temp_c: 55,
        margin_c: 70,
        tj_max_c: 125,
        power_w: 0.5,
        rating_violations: [],
        review_reasons: [],
        derating_curve: [
          { ambient_c: 25, max_power_w: 1.5, load_ratio_pct: 100 },
          { ambient_c: 50, max_power_w: Number.NaN, load_ratio_pct: null },
          { ambient_c: 85, max_power_w: 0.6, load_ratio_pct: 40 },
        ],
      }],
    };
  });

  ThermalStudy.init();
  find('#btnThermal').click();
  await vi.waitFor(() => expect(find('#thSolve').textContent).toBe('重新识别'));
  // High #3: sync() after open() failure must NOT re-disable the retry button
  ThermalStudy.sync();
  expect(find('#thSolve').disabled).toBe(false);
  expect(find('#thSolve').textContent).toBe('重新识别');

  // Retry succeeds and preserves manual heatsink_rth_c_per_w = 8.5 (High #1)
  failCatalog = false;
  find('#thSolve').click();
  await vi.waitFor(() => expect(solveReqs.length).toBe(1));
  expect(solveReqs[0].devices[0].heatsink_rth_c_per_w).toBe(8.5);

  // Medium #3: Derating SVG filters non-finite points cleanly (no NaN in SVG paths)
  find('[data-table="derating"]').click();
  const svgHtml = find('#thTable').innerHTML;
  expect(svgHtml).toContain('<svg');
  expect(svgHtml).not.toContain('NaN');

  // High #2: Switching rail with thJoule enabled + thAutoSolve unchecked refreshes current without auto-solving
  find('#thAutoSolve').checked = false;
  find('#thAutoSolve').dispatchEvent(new Event('change', { bubbles: true }));
  find('#thJoule').checked = true;
  find('#thJoule').dispatchEvent(new Event('change', { bubbles: true }));
  expect(find('[data-rail-net="VCC"] .th-rail-name').title).toContain('自动识别供电端和负载端');
  expect(find('[data-rail-current="VCC"]').value).toBe('');
  expect(find('[data-rail-net="VCC"] .th-rail-name').title).toContain('压力测试 2.5 A（未代入）');
  expect(find('#thUseSuggested').hidden).toBe(false);
  find('#thUseSuggested').click();
  expect(find('[data-rail-current="VCC"]').value).toBe('0.033');
  const countBeforeSwitch = solveReqs.length;
  find('#railSelect').value = 'V3V3';
  find('#inputCurrent').value = '1.2';
  ThermalStudy.sync();
  expect(solveReqs.length).toBe(countBeforeSwitch);
  expect(find('[data-rail-current="V3V3"]').value).toBe('0.04');

  // Low #2 & Round 2 #1/#2: Forced convection with manual h_conv override allows wind = 0 and empty wind -> null,
  // and sends explicit null for cleared optional overrides so backend intent thermal_env is not re-injected.
  expect(find('#thWind').getAttribute('min')).toBe('0');
  find('#thConvection').value = 'forced';
  find('#thConvection').dispatchEvent(new Event('change', { bubbles: true }));
  find('#thWind').value = '0';
  find('#thHTop').value = '25';
  find('#thHTop').dispatchEvent(new Event('change', { bubbles: true }));
  find('#thConnectorCooling').checked = true;
  find('#thConnectorCooling').dispatchEvent(new Event('change', { bubbles: true }));
  find('#thSolve').click();
  await vi.waitFor(() => expect(solveReqs.length).toBe(countBeforeSwitch + 1));
  await vi.waitFor(() => expect(find('#thSolve').disabled).toBe(false));
  expect(solveReqs.at(-1).h_conv_top_w_per_m2k).toBe(25);
  expect(solveReqs.at(-1)).toMatchObject({current_a:0.04,net:'V3V3'});
  expect(solveReqs.at(-1).joule_rails).toHaveLength(1);
  expect(solveReqs.at(-1).joule_rails[0]).toMatchObject({current_a:0.04,net:'V3V3'});
  expect(solveReqs.at(-1).h_conv_bottom_w_per_m2k).toBeNull();
  expect(solveReqs.at(-1).airflow_char_length_mm).toBeNull();
  expect(solveReqs.at(-1).connector_conductance_w_per_k).toBeNull();
  expect(solveReqs.at(-1).airflow).toBe(0);

  // Empty wind with manual h_conv sends airflow: null (not 0)
  find('#thWind').value = '';
  find('#thSolve').click();
  await vi.waitFor(() => expect(solveReqs.length).toBe(countBeforeSwitch + 2));
  await vi.waitFor(() => expect(find('#thSolve').disabled).toBe(false));
  expect(solveReqs.at(-1).airflow).toBeNull();

  // DC stress edits are independent of thermal currents, including while Joule heat is off.
  find('[data-rail-current="V3V3"]').value = '9.9';
  find('[data-rail-current="V3V3"]').dispatchEvent(new Event('change', { bubbles: true }));
  find('#thJoule').checked = false;
  find('#thJoule').dispatchEvent(new Event('change', { bubbles: true }));
  find('#inputCurrent').value = '3.3';
  find('#inputCurrent').dispatchEvent(new Event('change', { bubbles: true }));
  find('#thJoule').checked = true;
  find('#thJoule').dispatchEvent(new Event('change', { bubbles: true }));
  expect(find('[data-rail-current="V3V3"]').value).toBe('9.9');
  find('#railSelect').value = 'VCC';
  find('#inputCurrent').value = '4.4';
  ThermalStudy.sync();
  expect(find('[data-rail-current="VCC"]').value).toBe('0.033');
});

async function stagedPanel(token, powerBasis='') {
  document.body.innerHTML = panel + '<div id="edsApp"></div><input id="railSelect" value="VCC">' +
    '<input id="inputCurrent" value="2"><input id="inputVoltage" value="5">' +
    '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
  const components = ['U1','U2'].map(ref => ({ref,value:'BUCK',role:'dcdc',family:'QFN',layer:'Top'}));
  Object.assign(state, {boardToken:token,boardDirty:false,
    devicePowers:components.map(c => ({refdes:c.ref,dissipation_w:'0.5',power_basis:powerBasis}))});
  const canvas = {fit:vi.fn(),update:vi.fn()};
  vi.stubGlobal('Bus',{on:vi.fn()});
  vi.stubGlobal('Router',{current:()=>'physics'});
  vi.stubGlobal('scheduleHeatmapRender',vi.fn());
  vi.stubGlobal('boardSceneKey',v=>v);
  vi.stubGlobal('ensureBoardScene',async()=>({components,layers:[{name:'Top'}],pads:[]}));
  vi.stubGlobal('createThermalCanvas',()=>canvas);
  const base = {ok:true,board_token:token};
  const calls = [];
  // Deliberately ignore cancellation so a stale promise can still settle.
  vi.stubGlobal('bridgeRequest',async (path,method,body,{signal})=>{
    if (body.catalog) return {...base,components,packages:[]};
    return new Promise((resolve,reject)=>calls.push({path,method,body,signal,reject,
      answer:payload=>resolve({...base,...payload})}));
  });
  ThermalStudy.init();
  find('#btnThermal').click();
  expect(find('#thAmbient').disabled).toBe(true);
  expect(find('#thAutoSolve').disabled).toBe(true);
  await vi.waitFor(()=>expect(calls).toHaveLength(1));
  expect(find('#thAmbient').disabled).toBe(false);
  expect(find('#thAutoSolve').disabled).toBe(false);
  return {calls,canvas};
}

test('thermal checks use active boundary inputs and enforce the backend airflow minimum', async () => {
  const {calls} = await stagedPanel('thermal-boundary-inputs');
  find('#thAutoSolve').click();
  find('#thConvection').value = 'forced';
  find('#thConvection').dispatchEvent(new Event('change', {bubbles:true}));
  find('#thEmissivity').value = '';
  find('#thRadiation').click();
  expect(find('#thEmissivity').disabled).toBe(true);
  find('#thWind').value = '0.005';
  find('#thSolve').click();
  expect(find('#thStatus').textContent).toContain('0.01 ~ 50');
  expect(calls).toHaveLength(1);
  find('#thWind').value = '0.01';
  find('#thSolve').click();
  await vi.waitFor(() => expect(calls).toHaveLength(2));
  expect(calls[1].body).toMatchObject({radiation:false,emissivity:0.85,airflow:0.01});
});

const temperature = (peak=48) => ({
  stage:'temperature',thermal_stage:'temperature',resistance_pending:true,thermal_resistance_included:false,
  fields:[{layer:'Top',temp_c:[peak]}],peak_temp_c:peak,
  devices:['U1','U2'].map((refdes,i)=>({refdes,board_temp_c:peak-i,junction_temp_c:peak+5-i,
    power_w:0.5,theta_ja_self_c_per_w:null,cross_heating_rise_c:null,rating_violations:[],review_reasons:[]})),
});
const resistancePatch = (self=31) => ({
  stage:'full',thermal_stage:'full',thermal_resistance_included:true,resistance_pending:false,
  devices:[{refdes:'U2',...fullResistance},{refdes:'U1',...fullResistance,
    theta_ja_self_c_per_w:self,cross_heating_rise_c:2.25,
    derating_curve:[{ambient_c:25,max_power_w:1},{ambient_c:60,max_power_w:0.5}]}],
});
const setPower = value => {
  const input=find('[data-spec="dissipation_w"]');
  input.value=String(value);
  input.dispatchEvent(new Event('change',{bubbles:true}));
};

test.each(['rail_switch','manual'])('opening thermal while %s voltage analysis is starting',async triggerSource=>{
  const controller=new AbortController();
  state.analysisRun={triggerSource,controller,partial:null};
  try {
    const {calls}=await stagedPanel('rail-then-thermal-'+triggerSource);
    expect(controller.signal.aborted).toBe(triggerSource==='rail_switch');
    calls[0].answer({...temperature(),devices:temperature().devices.map(d=>({...d,...fullResistance}))});
    await vi.waitFor(()=>expect(find('#thSolve').disabled).toBe(false));
  } finally {
    state.analysisRun=null;
  }
});

test('supply details collapse per device and cooling settings work before advanced mode',async()=>{
  const basis='供电分摊 '+('VCC=3.3 V×1.8 mA、'.repeat(30));
  const {calls}=await stagedPanel('cooling-controls',basis);
  const data=temperature();
  data.devices.forEach(r=>Object.assign(r,fullResistance,{junction_temp_c:null}));
  calls[0].answer(data);
  await vi.waitFor(()=>expect(find('#thSolve').disabled).toBe(false));
  find('#thAutoSolve').click();
  expect(find('.th-power-basis').open).toBe(false);
  expect(find('.th-power-basis small').textContent).toBe(basis);
  find('.th-power-basis summary').click();
  find('[data-table="cooling"]').click();
  expect(find('.th-power-basis').open).toBe(true);
  find('#thList [data-ref="U2"]').click();
  expect(find('.th-power-basis').open).toBe(false);
  find('#thInspectorFold').click();
  find('#thTable [data-trial="sink"]').click();
  expect(find('.inspector-folded')).toBeNull();
  find('[data-trial="sink-apply"]').click();
  expect(find('[data-spec="use_package_model"]').checked).toBe(false);
  expect(calls).toHaveLength(1);
  find('[data-sink-param="jb"]').value='6';
  find('[data-sink-param="jc"]').value='1.4';
  find('[data-sink-param="height"]').value='9';
  find('[data-trial="sink-apply"]').click();
  expect(find('[data-spec="heatsink_fin_height_mm"]').value).toBe('9');
  expect(find('[data-spec="use_package_model"]').checked).toBe(true);
  find('#thTable [data-trial="air"]').click();
  expect(find('#thWindBox').hidden).toBe(false);
  find('#thSolve').click();
  expect(calls[1].body).toMatchObject({convection:'forced',airflow:1.5});
  const sink=calls[1].body.devices.find(d=>d.refdes==='U2');
  expect(sink).toMatchObject({use_package_model:true,theta_jb_c_per_w:6,theta_jc_c_per_w:1.4});
  expect(sink.heatsink_rth_c_per_w).toBeGreaterThan(0);
  calls[1].answer(data);
  await vi.waitFor(()=>expect(find('#thSolve').disabled).toBe(false));
  find('#thDevice [data-trial="sink"]').click();
  expect(find('[data-spec="heatsink_fin_height_mm"]')).toBeNull();
  find('#thTable [data-trial="air"]').click();
  expect(find('#thConvection').value).toBe('horizontal');
});

test('temperature unlocks the canvas and editor before a refdes-keyed resistance patch',async()=>{
  const {calls,canvas}=await stagedPanel('progressive');
  expect(calls[0]).toMatchObject({path:'/api/v1/board/thermal',method:'POST',body:{
    stage:'temperature',include_thermal_resistance:false,priority:'interactive',supersede_key:'thermal:progressive'}});
  calls[0].answer({...temperature(),thermal_stage:'temperature',resistance_pending:true});
  await vi.waitFor(()=>expect(calls).toHaveLength(2));
  expect(calls[1].body).toEqual({...calls[0].body,stage:'resistance',include_thermal_resistance:true,priority:'normal'});
  expect(find('#thermalStudy').hasAttribute('aria-busy')).toBe(false);
  expect(find('#thSolve').disabled).toBe(false);
  expect(find('#thMetrics').textContent).toContain('48.0');
  expect(find('#thList').textContent).toContain('53.0 °C');
  expect(find('#thResistanceStatus').textContent).toBe('热阻计算中…');
  expect(canvas.update.mock.lastCall[1].fields[0].temp_c).toEqual([48]);
  const input=find('[data-spec="dissipation_w"]');
  input.focus();
  input.value='0.72';
  canvas.update.mockClear();
  const patch=resistancePatch();
  patch.devices[1].junction_temp_c=999;
  calls[1].answer({...patch,fields:[{}],peak_temp_c:999});
  await vi.waitFor(()=>expect(find('#thTable .th-self').textContent).toBe('31.00'));
  expect(find('#thTable .th-cross').textContent).toBe('2.25');
  expect(find('#thDevice').textContent).toContain('31.0 / 25.0');
  expect(find('#thResistanceStatus').textContent).toBe('');
  expect(document.activeElement).toBe(input);
  expect(input.value).toBe('0.72');
  expect(canvas.update).not.toHaveBeenCalled();
  find('[data-table="derating"]').click();
  expect(find('#thTable svg')).toBeTruthy();
  expect(canvas.update.mock.lastCall[1].fields[0].temp_c).toEqual([48]);
  expect(find('#thList').textContent).toContain('53.0 °C');
});

test.each(['legacy','cached'])('one %s response with zero cross-heating never enters pending state',async token=>{
  const {calls}=await stagedPanel(token);
  const mutations=[];
  const observer=new MutationObserver(records=>mutations.push(...records));
  observer.observe(find('#thResistanceStatus'),{childList:true,characterData:true,subtree:true});
  const data=temperature();
  data.devices.forEach(r=>Object.assign(r,fullResistance));
  if (token==='cached') Object.assign(data,{thermal_stage:'full',resistance_pending:false});
  calls[0].answer(data);
  await vi.waitFor(()=>expect(find('#thTable .th-cross')?.textContent).toBe('0.00'));
  observer.disconnect();
  expect(mutations).toHaveLength(0);
  expect(calls).toHaveLength(1);
  expect(find('#thRetryResistance').hidden).toBe(true);
});

test('closing aborts a pending patch and reopening resumes only resistance for the same board',async()=>{
  const {calls}=await stagedPanel('resume');
  calls[0].answer({...temperature(),thermal_stage:'temperature'});
  await vi.waitFor(()=>expect(calls).toHaveLength(2));
  find('#btnVoltageDrop').click();
  expect(calls[1].signal.aborted).toBe(true);
  find('#btnThermal').click();
  await vi.waitFor(()=>expect(calls).toHaveLength(3));
  expect(calls[2].body).toEqual(calls[1].body);
  calls[2].answer(resistancePatch(34));
  await vi.waitFor(()=>expect(find('#thTable .th-self').textContent).toBe('34.00'));
  calls[1].reject(new Error('late cancellation'));
  await new Promise(resolve=>setTimeout(resolve,0));
  expect(find('#thRetryResistance').hidden).toBe(true);
  expect(find('#thResistanceStatus').textContent).toBe('');
});

test('power debounce aborts both stages immediately and ignores late successes and failures',async()=>{
  const {calls,canvas}=await stagedPanel('race');
  vi.useFakeTimers();
  try {
    calls[0].answer(temperature());
    await vi.advanceTimersByTimeAsync(0);
    setPower(0.6);
    expect(calls[1].signal.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(150);
    setPower(0.7);
    await vi.advanceTimersByTimeAsync(349);
    expect(calls).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1);
    expect(calls[2].body.devices[0].dissipation_w).toBe(0.7);
    setPower(0.8);
    expect(calls[2].signal.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(350);
    calls[3].answer(temperature(68));
    await vi.advanceTimersByTimeAsync(0);
    expect(calls[4].body.devices[0].dissipation_w).toBe(0.8);
    expect(calls[4].body.supersede_key).toBe(calls[1].body.supersede_key);
    calls[1].answer(resistancePatch(999));
    calls[2].reject(new Error('stale failure'));
    await vi.advanceTimersByTimeAsync(0);
    expect(find('#thTable .th-self').textContent).toBe('—');
    expect(find('#thResistanceStatus').textContent).toBe('热阻计算中…');
    expect(find('#thMetrics').textContent).toContain('68.0');
    expect(find('#thList').textContent).toContain('73.0 °C');
    expect(canvas.update.mock.lastCall[1].fields[0].temp_c).toEqual([68]);
    expect(calls[4].signal.aborted).toBe(false);
    calls[4].answer(resistancePatch(42));
    await vi.advanceTimersByTimeAsync(0);
    expect(find('#thTable .th-self').textContent).toBe('42.00');
    expect(calls).toHaveLength(5);
  } finally { vi.useRealTimers(); }
});

test('incomplete rows, errors and partial retries preserve temperature and allow resistance-only retry',async()=>{
  const {calls,canvas}=await stagedPanel('retry');
  const data=temperature();
  Object.assign(data.devices[0],fullResistance);
  Object.assign(data.devices[1],fullResistance,{cross_heating_rise_c:null});
  calls[0].answer(data);
  await vi.waitFor(()=>expect(calls).toHaveLength(2));
  find('[data-table="derating"]').click();
  expect(find('#thTable').textContent).toContain('热阻计算中');
  canvas.update.mockClear();
  calls[1].reject(new Error('timeout'));
  await vi.waitFor(()=>expect(find('#thRetryResistance').hidden).toBe(false));
  expect(find('#thResistanceStatus').title).toBe('timeout');
  expect(find('#thSolve').disabled).toBe(false);
  expect(find('#thMetrics').textContent).toContain('48.0');
  find('#thRetryResistance').click();
  calls[2].answer({devices:[{refdes:'U1',...fullResistance}]});
  await vi.waitFor(()=>expect(find('#thRetryResistance').hidden).toBe(false));
  find('#thRetryResistance').click();
  expect(calls[3].body).toEqual(calls[1].body);
  calls[3].answer(resistancePatch());
  await vi.waitFor(()=>expect(find('#thTable svg')).toBeTruthy());
  expect(find('#thRetryResistance').hidden).toBe(true);
  expect(canvas.update).not.toHaveBeenCalled();
});
test('deferred mesh verification updates fine readings without replacing the editor or map',async()=>{
  const {calls,canvas}=await stagedPanel('mesh-stages');
  find('#thMeshCheck').click();
  find('#thSolve').click();
  await vi.waitFor(()=>expect(calls).toHaveLength(2));
  expect(calls[1].body.mesh_check).toBe(true);
  calls[1].answer({...temperature(),dx_mm:0.5,mesh_pending:true});
  await vi.waitFor(()=>expect(calls).toHaveLength(3));
  expect(calls[2].body.stage).toBe('resistance');
  expect(find('#thCancel').hidden).toBe(false);
  const input=find('[data-spec="dissipation_w"]');
  input.focus();
  input.value='0.81';
  canvas.update.mockClear();
  const patch=resistancePatch();
  patch.devices[1].mesh_reference_temp_c=56.4;
  patch.devices[1].mesh_delta_c=0.4;
  calls[2].answer({...patch,mesh_pending:false,mesh_reference_mm:0.125,mesh_delta_c:0.4,
    mesh_converged:true,mesh_tolerance_c:1,mesh_history:[0.5,0.25,0.125].map(dx_mm=>({dx_mm,peak_temp_c:48}))});
  await vi.waitFor(()=>expect(find('#thMeshReport summary').textContent).toContain('网格已收敛'));
  expect(find('#thMeshReport tbody').rows.length).toBe(3);
  expect(find('#thList').textContent).toContain('56.4 °C');
  expect(find('#thDevice').textContent).toContain('最细结温');
  expect(document.activeElement).toBe(input);
  expect(input.value).toBe('0.81');
  expect(canvas.update).not.toHaveBeenCalled();
  expect(find('#thCancel').hidden).toBe(true);
});
