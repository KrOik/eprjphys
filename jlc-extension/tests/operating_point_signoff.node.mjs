import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';
import { JSDOM } from 'jsdom';

function setup(...files) {
  const { window } = new JSDOM('<div id="banner"><div id="bannerBody"></div><div id="bannerActions"></div></div>', {url:'http://localhost/'});
  const { document } = window;
  const env = vm.createContext({
    window, document, URL, URLSearchParams, AbortController, console,
    Bus: { emit() {}, on() {} },
    AppStore: { refresh() {}, getRuleSpec() { return null; }, select(item) { this.selection = item; } },
    Router: { current: () => '', register(id, mod) { this[id] = mod; }, refreshActive() {}, updateBadges() {}, updateToolbar() {} },
    PerformanceGuard: { confirmBeforeSolve: async () => ({allowed:true}), applyPayload:b=>b, beginPerfTask:()=>()=>{}, mergeRequestOptions:o=>o },
    scheduleHeatmapRender() {}, setTimeout: fn => fn(), setInterval: () => 1, clearInterval() {},
    showBanner() {}, showErrorBanner() {}, edsNum: n => n ?? null,
    EDS: { EmptyState: () => '', StageCard: d => d.stage_id + '=' + d.findings_count, MetricAtom: () => '', VerdictBadge: String, InspectorSection: () => '', TechDetails: () => '' },
  });
  for (const name of ['bridge_protocol', 'core_utils', 'core_state', ...files]) {
    const source = readFileSync(new URL('../iframe/src/js/' + name + '.js', import.meta.url), 'utf8');
    vm.runInContext(source, env, {filename:name});
  }
  env.state = vm.runInContext('state', env);
  return env;
}

test('IPv4 stays on IPv4, timeout/abort/busy/5xx do not imply refused connection', () => {
  const e = setup('bridge_client', 'vcs_client');
  assert.deepEqual([...e.buildLoopbackFallbackOrigins('http://127.0.0.1:49620')], []);
  assert.deepEqual([...e.buildLoopbackFallbackOrigins('http://[::1]:49620')], ['http://127.0.0.1:49620']);
  const refused = Object.assign(new Error('ECONNREFUSED'), {code:'ECONNREFUSED'});
  assert.equal(e.normalizeError(refused).code, 'CONNECTION_FAILED');
  for (const [err, code] of [
    [{name:'AbortError'},'CANCELLED'], [{name:'TimeoutError'},'TIMEOUT'],
    [{httpStatus:503},'ENGINE_BUSY'], [{httpStatus:500},'SERVER_ERROR'], [{httpStatus:504},'TIMEOUT'],
    [{},'TRANSPORT_ERROR'],
  ]) {
    assert.equal(e.normalizeError(e.vcsSanitizeError(Object.assign(new Error('Failed to fetch'), err))).code, code);
  }
  const bar = e.document.getElementById('banner');
  for (const reason of ['board-sync','editor-sync']) {
    e.showBanner('同步待恢复','warn',{recovery:reason});
    e.clearRecoveredBanner('engine');
    assert.ok(bar.classList.contains('show'));
    e.clearRecoveredBanner(reason);
    assert.ok(!bar.classList.contains('show'));
    e.showBanner('项目规则警告','warn');
    e.clearRecoveredBanner(reason);
    assert.ok(bar.classList.contains('show'));
  }
});

test('CI keeps last report on timeout, retries only polling, unlocks before ledger refresh', async () => {
  const e = setup('vcs_client');
  const v = e.state.vcs;
  const old = {status:'pass'};
  Object.assign(v,{boardPath:'a.epcb2', repoRoot:'root', initialized:true, ciTarget:'tapeout-signoff', ciReport:old, ciEmitters:{old:true}});
  v.ciBinding = e.captureSignoffBinding();
  const timeout = Object.assign(new Error('请求超时'), {name:'TimeoutError'});
  const errors = [];
  e.showErrorBanner = err => errors.push(err.name);
  e.collectHostDrcForSignoff = async () => null;
  e.bridgeRequest = async () => { throw timeout; };
  await e.vcsRunCiPipeline();
  assert.deepEqual(errors,['TimeoutError']);
  assert.equal(v.ciReport, old);
  assert.equal(v.ciEmitters.old,true);
  assert.equal(await e.confirmSignoffExport(),true);
  let polls = 0, posts = 0;
  e.vcsRefreshAll = () => new Promise(()=>{});
  e.bridgeRequest = async (url,method,body,options) => {
    if (method === 'POST') {
      assert.ok(options.timeoutMs >= 900000);
      posts++;
      return {job_id:'j',status:'running'};
    }
    if (++polls === 1) throw timeout;
    return {status:'done',progress:{percent:100,state:'done'},report:{status:'pass'},emitters:{pr_comment_md:'new'}};
  };
  await e.vcsRunCiPipeline();
  assert.equal(posts,1);
  assert.equal(polls,2);
  assert.equal(v.ciBusy,false);
  assert.equal(v.ciProgress,null);
  assert.equal(v.ciJobId,null);
  assert.equal(v.ciEmitters.pr_comment_md,'new');
  assert.equal(await e.confirmSignoffExport(),true);
});

test('profile timeout preserves the old binding, S3 completion enables exports only for its own report', async () => {
  const e = setup('vcs_client','ws_signoff');
  const v = e.state.vcs, ws = e.Router.signoff;
  const tools = e.document.createElement('div');
  const old = {target:'pr-fast',status:'pass'};
  Object.assign(v,{boardPath:'a.epcb2',ciReport:old,ciEmitters:{pr_comment_md:'old'}});
  v.ciBinding = e.captureSignoffBinding();
  const choose = value => {
    ws.renderSecondaryActions(tools);
    const select = tools.querySelector('#soTargetSelect');
    select.value = value;
    select.dispatchEvent(new e.window.Event('change'));
  };
  const canExport = () => {
    ws.renderSecondaryActions(tools);
    return !tools.querySelector('#btnSoCopyPrMd').disabled;
  };
  choose('physics-full');
  assert.equal(canExport(),false);
  e.bridgeRequest = async () => { throw Object.assign(new Error('超时'),{name:'TimeoutError'}); };
  await e.vcsRunCiPipeline();
  assert.equal(v.ciReport,old);
  assert.equal(await e.confirmSignoffExport(),false);
  choose('pr-fast');
  assert.equal(canExport(),true);
  assert.equal(await e.confirmSignoffExport(),true);
  choose('physics-full');
  let submitted;
  e.bridgeRequest = async (url,method,data) => {
    if (method === 'POST') {
      submitted = data.target;
      return {job_id:'s3',status:'running',progress:{percent:100,state:'done'}};
    }
    assert.equal(canExport(),false);
    assert.match(ws.getPrimaryAction().busyLabel,/整理预检报告/);
    return {status:'done',report:{target:submitted,status:'pass'},emitters:{pr_comment_md:'new'}};
  };
  await e.vcsRunCiPipeline();
  assert.equal(submitted,'physics-full');
  assert.equal(v.ciProgress,null);
  assert.equal(v.ciEmitters.pr_comment_md,'new');
  assert.equal(canExport(),true);
  assert.equal(ws.getPrimaryAction().label,'导出预检报告');
  assert.equal(await e.confirmSignoffExport(),true);
});

test('late response and finally cannot alter the next CI run', async () => {
  const e = setup('vcs_client');
  const v = e.state.vcs;
  Object.assign(v,{boardPath:'a.epcb2',ciTarget:'physics-full'});
  const pending = [];
  e.bridgeRequest = () => new Promise(resolve => pending.push(resolve));
  const first = e.vcsRunCiPipeline();
  await new Promise(setImmediate);
  e.invalidateSignoff();
  const second = e.vcsRunCiPipeline();
  await new Promise(setImmediate);
  assert.equal(pending.length,2);
  pending[0]({report:{status:'fail'}});
  await first;
  assert.equal(v.ciBusy,true);
  assert.equal(v.ciReport,null);
  pending[1]({report:{status:'pass'}});
  await second;
  assert.equal(v.ciBusy,false);
  assert.equal(v.ciReport.status,'pass');
});

test('toolbar total scales loads, applies to scan and review, and separates current and ambient cache keys', async () => {
  const e = setup('physics_board','physics_intent','physics_analysis','physics_widen');
  e.document.body.innerHTML += '<input id="inputCurrent"><input id="inputVoltage" value="3.3"><input id="phyAdvAmbientTempC" value="55"><input id="railSelect" value="$2N3742"><input id="dxSelect" value="0.5"><input type="checkbox" checked id="chkCoupled"><div id="railHint"></div>';
  const net = '$2N3742';
  const rail = {net,source_refs:['R20'],load_refs:['Q1'],max_current_a:1,sink_currents:{Q1:1.5}};
  Object.assign(e.state,{boardToken:'b',rails:[rail],intentData:{rails:[rail],ambient_temp_c:25},railRolesByNet:{},intentSource:'memory'});
  e.syncRailProvenanceChips = () => {};
  const current = e.document.getElementById('inputCurrent');
  e.syncDeclaredRailTotal(net,rail);
  assert.equal(current.value,'1.5');
  current.value = '2.0';
  current.dataset.userEdited = 'true';
  e.syncDeclaredRailTotal(net,rail);
  e.buildRuleOverridesPayload = () => ({ambient_temp_c:25});
  const payloads = [];
  e.ProgressiveRunner = {
    async run({payload,onDone}) {
      payloads.push(payload);
      onDone({summary:{net,current_a:payload.current_a},rails:[]},{fromDirect:true});
    }, paint() {},
  };
  for (const name of ['showAnalysisProgress','switchRightTab','renderRailScanProgress','updateRailsTabBadge','renderRightPane','withInspectorScroll','renderKpis']) e[name] = () => {};
  e.EngineController = {syncComputeHud() {}};
  const origins = [];
  e.applyAnalysisResult = (data,origin) => origins.push(origin);
  await e.handleAnalyze();
  await e.handleAnalyze();
  assert.deepEqual(origins,['computed','client']);
  assert.equal(current.value,'2.0');
  assert.equal(payloads[0].current_a,2);
  assert.equal(payloads[0].sink_currents.Q1,2);
  await e.handleScanAllRails();
  const review = {};
  e.applyPhysicsOperatingPoint(review);
  for (const req of [payloads[1],review]) {
    assert.equal(req.ambient_temp_c,55);
    assert.equal(req.intent.rails[0].sink_currents.Q1,2);
    assert.equal(req.intent.rails[0].max_current_a,2);
    assert.equal(req.intent.ambient_temp_c,55);
  }
  assert.equal(rail.sink_currents.Q1,1.5);
  const scan = e.state.railScanReport;
  const runner = e.ProgressiveRunner.run;
  e.ProgressiveRunner.run = async () => { throw Object.assign(new Error('超时'),{name:'TimeoutError'}); };
  await e.handleScanAllRails();
  assert.equal(e.state.railScanReport,scan);
  assert.equal(e.state.railScanRunning,false);
  e.ProgressiveRunner.run = runner;
  e.state.railRolesByNet[net] = [{refdes:'R20',role:'source'}, {refdes:'Q1',role:'sink',current_a:'1.5'}];
  const saved = e.buildIntentPayloadForSave().rails[0];
  assert.equal(saved.sink_currents.Q1,2);
  assert.equal(saved.max_current_a,2);
  assert.equal(rail.sink_currents.Q1,1.5);
  current.value = '1.5';
  await e.handleAnalyze();
  e.document.getElementById('phyAdvAmbientTempC').value = '25';
  await e.handleAnalyze();
  assert.deepEqual(origins,['computed','client','computed','computed']);
});

test('profile change rerenders guide, S4 counts active findings only, locate also selects', async () => {
  const e = setup('vcs_client','inspectable_items','physics_eda','ws_signoff');
  const ws = e.Router.signoff;
  const panel = e.document.createElement('div'), tools = e.document.createElement('div');
  const ctx = {board:{},revision:{}};
  const v = e.state.vcs;
  e.Router.refreshActive = () => ws.render(panel,ctx);
  ws.renderSecondaryActions(tools);
  const sel = tools.querySelector('#soTargetSelect');
  sel.value = 'physics-full';
  sel.dispatchEvent(new e.window.Event('change'));
  assert.match(panel.textContent,/流水线说明 · 物理检查/);
  assert.match(panel.textContent,/物理求解/);
  assert.deepEqual([...e.selectedCheckStages()],['semantic_diff','physics','constraints']);
  const id = 'S4:constraints';
  const f = {stage:id, rule_id:'CLEARANCE',severity:'error',net:'VCC',x_mm:12,y_mm:3};
  v.ciReport = {target:v.ciTarget, stages:[{id,name:'constraints',executed:true,status:'fail',finding_count:384}],
    findings:Array(366).fill(f),waived_findings:Array(18).fill({...f,waived_by:{}}),status:'fail',
    signoff:{level:'fail',blocking_count:384}};
  e.canLocateBoardInEda = () => true;
  const calls = [];
  const zoom = [];
  e.eda = {dmt_EditorControl:{zoomToRegion: async (...box) => {zoom.push(box);return true;}}};
  e.readEdaProjectContext = async () => ({});
  e.clearEdaHighlights = async () => {};
  e.invokeHostLocate = async item => {calls.push(item);return {ok:true,selectedCount:1};};
  e.showErrorBanner = err => { throw err; };
  ws.render(panel,ctx);
  assert.match(panel.querySelector('.so-findings-controls').textContent,/项目规则校验（366）/);
  assert.match(panel.textContent,/已豁免（18）/);
  assert.match(panel.textContent,/S4:constraints=366/);
  assert.equal(ws.getBadge().text,'366');
  const btn = panel.querySelectorAll('.so-locate-btn')[3];
  btn.click();
  assert.equal(e.AppStore.selection.id,btn.dataset.fid);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.length,1);
  assert.equal(calls[0].kind,'signoff_finding');
  assert.equal(calls[0].x_mm,12);
  assert.equal(calls[0].y_mm,3);
  assert.equal(zoom.length,1);
  assert.ok(zoom[0][0] < zoom[0][1] && zoom[0][2] > zoom[0][3]);
});

test('swap keeps the canvas while re-running in reverse and restores refs on failure', async () => {
  const e = setup('vcs_client');
  const source = readFileSync(new URL('../iframe/src/js/ws_review.js', import.meta.url),'utf8');
  vm.runInContext(source.replace("Router.register('review', {","globalThis.bindPair = bindPair; Router.register('review', {"),e);
  const v = e.state.vcs;
  const old = {summary:{total_changes:1}};
  Object.assign(v,{repoRoot:'repo',boardPath:'board',headCommit:{commit_id:'abc'},diffBaseRef:'HEAD',diffHeadRef:'__WORKDIR__',diffData:old});
  vm.runInContext('vcsDiffResultKey = vcsDiffKey()', e);
  const panel = e.document.createElement('div');
  panel.innerHTML = '<button id="wsRevSwap"></button><div id="wsRevBaseSelList"></div><div id="wsRevHeadSelList"></div>';
  e.bindPair(panel,{resolve: x => x});
  let finish;
  e.bridgeRequest = (url,method,body) => {
    assert.equal(body.base_path,'board');
    assert.equal(body.head_ref,'HEAD');
    return new Promise(resolve=>{finish=resolve;});
  };
  const swap = panel.querySelector('button').onclick;
  const first = swap();
  await new Promise(setImmediate);
  assert.equal(v.diffData,old);
  assert.equal(v.diffBusy,true);
  const result = {summary:{total_changes:2}};
  finish(result);
  await first;
  assert.equal(v.diffData,result);
  e.bridgeRequest = async () => {throw new Error('timeout');};
  await swap();
  assert.equal(v.diffData,result);
  assert.equal(v.diffBaseRef,'__WORKDIR__');
  assert.equal(v.diffHeadRef,'HEAD');
});
