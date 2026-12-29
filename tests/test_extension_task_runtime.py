"""Run the real iframe task binding and bridge transports against a mock EDA host."""

import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.node


@pytest.mark.skipif(shutil.which("node") is None, reason="Node required")
def test_iframe_task_ota_and_bridge_diagnostics() -> None:
    extension = Path(__file__).resolve().parents[1] / "jlc-extension"
    script = r"""
const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const fs = require('node:fs');
const vm = require('node:vm');
const read = path => fs.readFileSync(path, 'utf8');
const js = name => read('iframe/src/js/' + name + '.js');
const template = read('iframe/src/index.tpl.html');
const bindings = template.replaceAll('\r','').split('\n').filter(line =>
  ['@@task-module', '@@hot-update', '@@include js/task_runtime.js'].includes(line));
assert.deepEqual(bindings, ['@@task-module', '@@hot-update', '@@include js/task_runtime.js']);
const nodes = {};
const eda = {sys_ClientUrl: {},
  sch_ManufactureData: {getNetlistFile: async () => ({tag: 'fallback'})}};
const ctx = vm.createContext({
  eda, crypto: require('node:crypto').webcrypto, URL, AbortController, DOMException, TextEncoder,
  console, setTimeout, clearTimeout, window: {}, atob, btoa,
  document: {addEventListener() {}, getElementById(id) {return nodes[id] ||= {style:{}};}},
});
const bundle = read('task_module.js');
vm.runInContext([
  js('bridge_protocol'),
  js('core_state'), js('vault_security'),
  js('bridge_client'), js('physics_pinout'), js('feature_flags'), js('physics_widen'),
  js('canvas_write'),
  bundle, read('hot_update.js'),
  js('task_runtime'), js('engine_version'), js('build_trust'),
  'state.connected = true; globalThis.testState = state;',
].join('\n'),ctx);

let requests = 0;
let currentBundle;
function publish(suffix) {
  currentBundle = bundle + '\n' + suffix;
  const sha256 = createHash('sha256').update(currentBundle).digest('hex');
  const manifest = {abi: 1, bytes: Buffer.byteLength(currentBundle), sha256};
  eda.sys_ClientUrl.request = async (url, method, payload, options) => {
    assert.equal(options.redirect, 'error');
    assert.equal(method, 'GET');
    requests++;
    if (url.endsWith('/ota/manifest')) return {data: manifest};
    assert.ok(url.endsWith('/ota/bundles/' + sha256 + '.js'));
    return {data: currentBundle};
  };
  return sha256;
}
async function main() {
  const status = () => vm.runInContext('otaController.getStatus()', ctx);
  const state = ctx.testState;
  state.engineVersion = '0.3.9';
  ctx.renderBuildTrustUi();
  assert.match(nodes.cfgBuildTrustDetail.textContent, /当前引擎版本较低/);
  assert.match(nodes.cfgBuildVersionText.textContent, /0\.3\.9/);
  assert.equal(nodes.cfgBuildChannelBadge.className,'pill warn');
  state.engineVersion = '0.4.1-dev';
  ctx.renderBuildTrustUi();
  assert.match(nodes.cfgBuildTrustDetail.textContent, /当前引擎运行正常/);
  const rev = publish(`
    eprjphysTaskModule.handlers['/bridge/eprjphys/read-project-pinout'] = async () =>
      eda.pinout ? {ok:true, eda_netlist:{tag:'updated'}} : {ok:false};
    eprjphysTaskModule.handlers['/bridge/eprjphys/apply-patches'] = async () => {
      eda.writes++;
      return eda.res || {ok:false, committed:false, rolledBack:false, error:'ROLLBACK_FAILED'};
    };
  `);
  await ctx.syncTaskOta({ota_enabled:true});
  assert.equal(status().revision, rev);
  assert.equal(status().activeState, 'probation');
  assert.equal((await ctx.readLiveProjectPins()).tag, 'fallback');
  assert.equal(status().confirmedTasks, 0);
  const task = ctx.eprjphysTaskModule;
  await task.handlers['/bridge/eprjphys/ping']();
  eda.writes = 0;
  Object.assign(eda, {pcb_Drc:{}, pcb_Document:{}, pcb_PrimitiveVia:{}, pcb_PrimitivePour:{}});
  Object.assign(ctx, {
    canLocateBoardInEda: () => true, readEdaProjectContext: async () => ({documentUuid:'pcb'}),
    sameCanvas: (a,b) => a.documentUuid === b.documentUuid,
    verifyCanvasBeforeWrite: async () => { eda.checked = true; },
    markCanvasDirty: () => { state.boardDirty = true; },
    showErrorBanner: err => { eda.failure = err.message; },
    getSelectedCandidatePatches: () => [{kind:'add_current_via'}],
    getActiveBoundaryOverrides: () => ({}), buildNativeApplyPatchPayload: p => p,
    setControlsLocked() {}, renderRightPane() {}, scheduleHeatmapRender() {}, showBanner() {},
  });
  state.boardToken = 'board';
  state.loadedBoardIdentity = {documentUuid:'pcb'};
  ctx.document.querySelectorAll = () => [];
  await ctx.handleApplySelectedPatches();
  assert.equal(eda.checked,true);
  assert.match(state.lastDrcReport.message,/ROLLBACK_FAILED/);
  assert.doesNotMatch(state.lastDrcReport.message,/已撤销|已完整恢复/);
  assert.equal(eda.writes,1);
  assert.equal(status().activeState, 'probation');
  const good = {ok:true,committed:true,appliedCount:1,newErrors:0};
  assert.equal(ctx.eprjphysHotUpdate.isConfirmedPatchResult(good),true);
  for (const invalid of [{appliedCount:0,drcIncomplete:true,newErrors:2},
      {appliedCount:0},{drcIncomplete:true},{newErrors:1},{rolledBack:true},{results:[]}]) {
    state.boardDirty = false;
    eda.res = {...good,...invalid};
    await ctx.handleApplySelectedPatches();
    assert.equal(state.lastDrcReport.passed,false);
    assert.equal(state.boardDirty,true);
    assert.equal(status().activeState,'probation');
  }
  state.boardDirty = false;
  eda.res = {...good,eprjphysPatchJson:JSON.stringify({...good,appliedCount:2})};
  await ctx.handleApplySelectedPatches();
  assert.match(eda.failure,/改板状态不一致/);
  assert.equal(status().activeState,'probation');
  assert.equal(eda.writes,8);
  task.setExecutionGuard(async () => true);
  assert.throws(() => vm.runInContext('otaController.rollback()',ctx), /busy/);
  assert.equal(ctx.resetTaskOta(),false);
  task.setExecutionGuard(null);
  eda.pinout = true;
  assert.equal((await ctx.readLiveProjectPins()).tag,'updated');
  assert.equal(status().activeState, 'confirmed');
  assert.equal(status().confirmedTasks, 1);
  assert.match(nodes.cfgTaskOtaStatus.textContent, /业务已验证/);
  task.setOwnershipGuard(() => true);
  assert.throws(() => vm.runInContext('otaController.rollback()',ctx), /busy/);
  task.setOwnershipGuard(null);
  nodes.cfgTaskRollback.onclick();
  assert.equal(status().state, 'rolled-back');
  assert.equal((await ctx.readLiveProjectPins()).tag, 'fallback');
  assert.equal((await vm.runInContext('otaController.check()',ctx)).reason,'REVISION_REJECTED');
  await ctx.syncTaskOta({ota_enabled:false});
  await ctx.syncTaskOta({ota_enabled:true});
  assert.equal(status().rejected[0],rev);
  assert.equal(status().revision,null);
  assert.equal((await ctx.readLiveProjectPins()).tag,'fallback');
  const badRev = publish(
    'delete eprjphysTaskModule.handlers["/bridge/eprjphys/silkscreen/place"];');
  await ctx.syncTaskOta({ota_enabled:true,ota_revision:badRev});
  assert.match(status().lastError, /SUPERSET_VIOLATION/);
  assert.equal(status().activeState, 'bundled');
  const before = requests;
  const vault = vm.runInContext('VaultSecurity',ctx);
  const payload = {filename:'board',base64:btoa('private PCB')};
  await vault.sealUpload(payload);
  assert.equal((await vault.openUpload()).base64,payload.base64);
  state.boardToken = 'private';
  state.vcs.activeLockToken = 'private-lock';
  state.intentData = {private: true};
  state.analysisCache.set('old','secret');
  const read = state.boardReadVersion;
  const request = state.requestGen;
  eda.sys_ClientUrl.request = () => new Promise(() => {});
  const stale = ctx.sendBridgeRequest('/health','GET',null,{timeoutMs:5000});
  const sealing = vault.sealUpload(payload);
  ctx.openSettingsConfirmModal = async () => ({accepted:true});
  await ctx.confirmAndApplyBridgeUrl('https://remote.example.org:49620');
  await assert.rejects(stale,e => e.cancelled);
  assert.equal(await sealing,false);
  assert.equal(await vault.openUpload(),null);
  assert.equal(state.boardToken,null);
  assert.equal(state.vcs.activeLockToken,'');
  assert.equal(state.intentData,null);
  assert.equal(state.lastUpload,null);
  assert.equal(state.analysisCache.size,0);
  assert.equal(state.requireManualBoardRead,true);
  assert.equal(state.connected,false);
  assert.ok(state.requestGen > request && state.boardReadVersion > read);
  await ctx.syncTaskOta({ota_enabled:true});
  assert.equal(requests,before);
  assert.equal(vm.runInContext('otaController',ctx),null);
  await ctx.confirmAndApplyBridgeUrl('http://127.0.0.1:49620');
  assert.equal(await vault.openUpload(),null);
  assert.equal(ctx.normalizeError(new Error('Board is locked')).message, 'Board is locked');
  assert.equal(ctx.normalizeError({message:'Board is locked',hints:[]}).message, 'Board is locked');
  assert.equal(ctx.normalizeError({
    user_message:'Board is locked',error_type:'ValueError'}).message,'Board is locked');
  assert.equal(ctx.normalizeError({cancelled:true}).code,'CANCELLED');
  assert.equal(ctx.normalizeError({name:'AbortError',message:'aborted'}).code,'CANCELLED');
  assert.equal(ctx.normalizeError({cancelled:true,message:'超时或已取消'}).code,'CANCELLED');
  assert.match(ctx.normalizeError({
    message:'Board is locked',technical_detail:'E_LOCK'}).detail,/E_LOCK/);
  ctx.refreshDocumentUuid = async () => null;
  const seen = [];
  ctx.window.fetch = (url, opts) => {
    seen.push([url, opts]);
    if (url.endsWith('/jobs/cancel')) return Promise.resolve({ok:true,status:200,data:{ok:true}});
    return new Promise(() => {});
  };
  await assert.rejects(ctx.sendBridgeRequest('/api/v1/integrity','POST',{}, {timeoutMs:20}),
    e => ctx.normalizeError(e).code === 'TIMEOUT');
  assert.equal(seen.length, 2);
  const id = seen[0][1].headers['X-Request-Id'];
  assert.match(id, /^solve-/);
  assert.ok(seen[1][0].endsWith('/api/v1/jobs/cancel'));
  assert.equal(JSON.parse(seen[1][1].body).request_id, id);
  assert.ok(!seen[1][1].signal.aborted);
  for (const host of [true,false]) {
    ctx.eda = host ? eda : null;
    eda.sys_ClientUrl.request = ctx.window.fetch = () => new Promise(() => {});
    const controller = new AbortController();
    const waiting = ctx.sendBridgeRequest('/health','GET',null,{signal:controller.signal});
    controller.abort('stop requested');
    await assert.rejects(waiting, e => ctx.normalizeError(e).code === 'CANCELLED' &&
      ctx.normalizeError(e).detail.includes('stop requested'));
    await assert.rejects(ctx.sendBridgeRequest('/health','GET',null,{timeoutMs:10}),
      e => ctx.normalizeError(e).code === 'TIMEOUT');
  }
}
main().catch(e => { console.error(e); process.exitCode = 1; });
"""
    result = subprocess.run(
        ["node", "-"],
        cwd=extension,
        input=script,
        capture_output=True,
        encoding="utf-8",
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
