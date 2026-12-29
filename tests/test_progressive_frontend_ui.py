"""Offline protocol and interaction contracts for progressive physics views."""

from __future__ import annotations

import runpy
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.node

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "jlc-extension"
SRC = EXT / "iframe" / "src"
NODE = shutil.which("node")

_PRELUDE = r"""
'use strict';
const assert = require('node:assert/strict');
const state = { boardToken: 'board', rails: [], activeBusyTasks: 0, requestGen: 0 };
const elements = {};
function $(id) { return elements[id] || null; }
function mount(...ids) {
  for (const id of ids) elements[id] = {
    style: {}, value: '', innerHTML: '', textContent: '', scrollTop: 0, scrollLeft: 0,
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
  };
}
const window = { addEventListener() {}, removeEventListener() {} };
const cancelAnimationFrame = () => {};
const PcbCanvasEngine = {create: () => ({})};
const document = {querySelector: () => null, readyState: 'loading', addEventListener() {}};
const escapeHtml = s => String(s)
    .replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
const fmtNum = (x,d) => Number(x ?? 0).toFixed(d);
const normalizeSeverity = s => s;
const showErrorBanner = (err) => { throw err; };
let bannerOptions;
const messages = [], showBanner = (message, level, opts) => {
  bannerOptions = opts;
  messages.push(message);
};
const hideBanner = () => { bannerOptions = undefined; };
const AppStore = {refresh() {}, get: () => ({revision: {}, freshness: {}, conditions: {}})};
const otaController = {confirmTask() {}};
const EDS = {
  ...(() => {
    /* EDS components */
    const { reading, currentScale, currents, frequency, scaleSeries } = EDS;
    return { reading, currentScale, currents, frequency, scaleSeries };
  })(),
  MetricAtom: o => JSON.stringify(o), EmptyState: o => o.description || o.title,
  TermText: (_key, label) => label,
};
const PerformanceGuard = {
  confirmBeforeSolve: async () => ({allowed: true, performanceMode: true}),
  beginPerfTask: () => () => {},
  applyPayload(body, guard) { body.performance_mode = guard.performanceMode; return body; },
  mergeRequestOptions: options => options,
};
const nextPoll = (fn, ms) => {
  assert.ok(ms === 0 || (ms >= 320 && ms <= 750), 'unexpected poll/yield delay ' + ms);
  queueMicrotask(fn);
};
global.setTimeout = nextPoll;
const frame = (seq, item_key, patch) => ({seq, item_key, patch, at_ms: seq});
"""


def _node(test: str, *names: str) -> None:
    if not NODE:
        pytest.skip("node is required for the iframe sandbox")
    files = ("progressive_runner", "engine_controller", *names)
    source = "\n".join((SRC / "js" / f"{name}.js").read_text(encoding="utf-8") for name in files)
    result = subprocess.run(
        [NODE, "--input-type=commonjs", "-"],
        cwd=ROOT,
        input=(
            _PRELUDE.replace(
                "/* EDS components */", (SRC / "js/components.js").read_text(encoding="utf-8")
            )
            + source
            + "\n(async () => {\n"
            + test
            + "\n})().then(() => console.log('done'))"
            + ".catch(e => { console.error(e); process.exit(1); });"
        ),
        capture_output=True,
        encoding="utf-8",
        timeout=15,
    )
    assert result.returncode == 0 and "done" in result.stdout, result.stderr


def test_progressive_direct_and_legacy_responses() -> None:
    _node(r"""
    for (const answer of [{ok:true, status:'done', cache:{hit:true}}, {ok:true, summary:{}}]) {
      const original = {net:'A'};
      const calls = [];
      const result = await ProgressiveRunner.run({
        endpoint:'/api/v1/analyze', payload:original, guard:{performanceMode:true},
        requestFn: async (path,method,body) => {
          calls.push(path);
          assert.equal(method,'POST');
          assert.deepEqual(body, {net:'A', progressive:true, performance_mode:true});
          return answer;
        },
        onDelta: () => assert.fail('direct response must not poll'),
        onDone: (value,meta) => {
          assert.equal(value,answer);
          assert.deepEqual(meta,{fromDirect:true});
          calls.push('done');
        },
      });
      assert.equal(result, answer);
      assert.deepEqual(calls,['/api/v1/analyze','done']);
      assert.deepEqual(original,{net:'A'});
      assert.equal(ProgressiveRunner.getActiveHudSummary(),null);
    }
    """)


def test_progress_poll_order_cursor_eta_countdown_and_hud() -> None:
    _node(r"""
    mount('edsComputeHud','edsComputeHudText');
    let now = 0, ticker;
    Date.now = () => now;
    global.setInterval = (fn,ms) => { assert.equal(ms,1000); ticker=fn; return 9; };
    global.clearInterval = id => { assert.equal(id,9); ticker=null; };
    state.activePerfModeTasks=1;
    const seen=[], etas=[], cursors=[];
    const {run,formatEta,renderBarHtml} = ProgressiveRunner;
    assert.equal(formatEta(12000),'预计剩余 ~12 秒');
    assert.equal(formatEta(75000),'预计剩余 ~1 分 15 秒');
    assert.equal(formatEta(null),'正在估算剩余时间…');
    assert.equal(formatEta(0),'即将完成…');
    assert.match(renderBarHtml({state:'running',percent:0,elapsed_ms:50,eta_ms:630}),/正在估算剩余时间/);
    const overrun = renderBarHtml({state:'running',percent:28,elapsed_ms:52400,eta_ms:0});
    assert.match(overrun,/已用时 52 秒/);
    assert.doesNotMatch(overrun,/即将完成/);
    assert.match(renderBarHtml({state:'running',percent:99.9,elapsed_ms:92000,eta_ms:1}),/99%/);
    const html = renderBarHtml({
      current_label_zh:'<img>',current_detail_zh:'第 3 轮',completed_items:1,total_items:3,
      stages:['done','running','pending'].map(state => ({state,label_zh:'<label>'})),
      percent:55,eta_ms:12000,
    }, {cancelable:true});
    for (const s of ['✓','◉','○','取消','55%','1 / 3','第 3 轮','预计剩余 ~12 秒']) {
      assert.ok(html.includes(s));
    }
    assert.doesNotMatch(html,/<img>|<label>/);
    await run({
      endpoint:'/api/v1/analyze',
      requestFn: async (path,method) => {
        if (method==='POST') return {
          progressive_job:true,job_id:'xy/1',seq:0,progress:{percent:62,eta_ms:12000}};
        const url = new URL(path,'http://localhost');
        assert.equal(url.searchParams.get('job_id'),'xy/1');
        cursors.push(url.searchParams.get('since_seq'));
        if (cursors.length===1) {
          assert.match($('edsComputeHudText').textContent,/性能模式.*62%.*12s/);
          now=1000; ticker(); // delayed response: advance the local clock independently
          return {status:'running',seq:8,progress:{percent:72,eta_ms:3000},
            deltas:[{seq:2},{seq:1},{seq:2}]};
        }
        return {status:'done',seq:3,deltas:[{seq:2},{seq:3}],
          progress:{state:'done',percent:100,eta_ms:0},final_meta:{stamp:5}};
      },
      onProgress:p=>etas.push(p.eta_ms),
      onDelta:async d=>{seen.push(d.seq);},
      onDone:(data,meta)=>{
        assert.equal(meta.fromDirect,false); assert.equal(data.stamp,5);seen.push('done');
      },
    });
    assert.deepEqual(seen,[1,2,3,'done']);
    assert.deepEqual(cursors,['0','2']);
    assert.deepEqual(etas,[12000,11000,9000,0]);
    assert.equal(ticker,null);
    assert.equal(ProgressiveRunner.getActiveHudSummary(),null);
    """)


def test_failed_progress_poll_releases_job_and_hud() -> None:
    _node(r"""
    const cancelled = [];
    await assert.rejects(ProgressiveRunner.run({
      endpoint:'/api/v1/analyze',
      requestFn:async (path, method, body) => {
        if (path.endsWith('/cancel')) { cancelled.push(body.job_id); return {ok:true}; }
        if (method==='POST') return {progressive_job:true, job_id:'stale'};
        throw Object.assign(new Error('old engine'), {httpStatus:404});
      }
    }), {httpStatus:404});
    assert.deepEqual(cancelled,['stale']);
    assert.equal(ProgressiveRunner.getActiveHudSummary(),null);
    """)


def test_abort_stops_inflight_poll_and_discards_late_frames() -> None:
    _node(r"""
    const controller = new AbortController(), cancelled=[];
    let finish;
    const job = ProgressiveRunner.run({
      endpoint:'/api/v1/scan-rails',signal:controller.signal,
      requestFn:async(path,method,body,opts) => {
        if (path.endsWith('cancel')) {
          assert.equal(method,'POST');
          assert.ok(!opts.signal);
          cancelled.push(body);
          return {ok:true};
        }
        if (method==='POST') return {progressive_job:true,job_id:'job'};
        const response = new Promise(resolve => {finish=resolve;});
        controller.abort();
        return response;
      },
      onDelta:()=>assert.fail('late delta'), onDone:()=>assert.fail('late result'),
    });
    await assert.rejects(job,{name:'AbortError'});
    assert.deepEqual(cancelled,[{job_id:'job'}]);
    finish({status:'done',deltas:[{seq:1}]});
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(ProgressiveRunner.getActiveHudSummary(),null);
    await assert.rejects(ProgressiveRunner.run({
      endpoint:'/api/v1/analyze',
      requestFn:async (_path,method)=>method==='POST'?{progressive_job:true,job_id:'err'}:
        {status:'error',error:{message:'无有效网格',code:'NO_GRID'}},
    }), {message:'无有效网格',error_code:'NO_GRID'});
    """)


def test_single_job_board_recovery_non_destructive_merge_and_final_cache() -> None:
    _node(
        r"""
    mount('railSelect','inputVoltage','inputCurrent','dxSelect','chkCoupled',
          'phyProgressiveBar','btnPhysicsPrimary','rightBody');
    $('railSelect').value='VCC'; $('inputVoltage').value='3.3'; $('dxSelect').value='0.5';
    $('chkCoupled').checked=true;
    const target={id:'via-1'};
    Object.assign(state,{activeLayer:'B', activeMode:'temp_c', activeRightTab:'overview',
      activeTarget:target, selectedPatchIds:new Set(['P']),lastUpload:{sealed:true,origin:'http://127.0.0.1:49620'},
      analysisCache:new Map(),analysis:{summary:{obsolete:true}}});
    $('rightBody').scrollTop=180;
    const calls=[], modes=[];
    Object.assign(globalThis,{
      DEFAULT_TOP_N:20,ANALYSIS_CACHE_MAX:4,getActiveBoundaryOverrides:()=>({}),
      getValidatedBridgeBase:()=> 'http://127.0.0.1:49620',
      VaultSecurity:{openUpload:async()=>({filename:'board',base64:'data',
        origin:'http://127.0.0.1:49620'})},
      inspectBoardBase64:async (_file,_content,opts)=>{
        assert.ok(opts.keepGen);state.boardToken='fresh';
        assert.equal(opts.origin,'http://127.0.0.1:49620');
        return {board_token:'fresh'};
      },
      renderKpis(){},renderLayerTabs(){},syncModeTabs(){},setParseWarnings(){}, updateCachePill(){},
      renderRightPane(){$('rightBody').scrollTop=0;},computeDropPct:()=>null,
      renderHeatmap(){modes.push(state.activeMode);},
      bridgeRequest: async (path,method,payload) => {
        calls.push(path);
        if (method==='POST') {
          assert.equal(payload.progressive,true);
          assert.equal(payload.performance_mode,true);
          if (payload.board_token==='board') throw {error_code:'BOARD_TOKEN_NOT_FOUND'};
          assert.equal(payload.board_token,'fresh');
          return {progressive_job:true, job_id:'p',progress:{pending_items:['thermal_coupled']}};
        }
        if (path.endsWith('since_seq=0')) return {status:'running', progress:{
          percent:48,eta_ms:6500,pending_items:['thermal_coupled','layout_audit']},
          deltas:[frame(1,'grid_roles',{layers:['T','B']}),
            frame(2,'dc_ir_vias',{summary:{net:'VCC',max_drop_mv:1},heatmaps:[{layer:'B',drop_mv:[1]}]}),
            frame(3,'rail_patches',{patches:[{patch_id:'P'}]})]};
        assert.equal(state.activeMode,'drop_mv');
        assert.equal(state.activeLayer,'B');
        assert.ok(state.selectedPatchIds.has('P'));
        assert.equal(state.activeTarget,target);
        assert.equal($('rightBody').scrollTop,180);
        assert.match($('btnPhysicsPrimary').textContent,/48%/);
        assert.equal(state.analysisCache.size,0);
        return {status:'done',progress:{percent:100},deltas:[
          frame(4,'thermal_coupled',{summary:{peak_temp_c:30},heatmaps:[{layer:'B',temp_c:[30]}]}),
          frame(5,'layout_audit',{layout_audit:{findings:[]}})],
          final_meta:{summary:{elapsed_ms:123},cache:{hit:false}}};
      },
    });
    await handleAnalyze();
    assert.equal(calls.length,4);
    assert.deepEqual(state.analysis.summary,{net:'VCC',max_drop_mv:1,peak_temp_c:30,elapsed_ms:123});
    assert.ok(state.analysis.layout_audit);
    assert.equal(state.analysisCache.size,1);
    assert.equal(state.analysisRun,null);
    assert.equal(state.activeBusyTasks,0);
    assert.equal(state.activeMode,'temp_c');
    assert.ok(modes.includes('drop_mv'));
    assert.equal(state.activeTarget,target);
    assert.equal(state.activeLayer,'B');
    assert.ok(state.selectedPatchIds.has('P'));
    assert.equal($('rightBody').scrollTop,180);
    assert.equal($('phyProgressiveBar').style.display,'none');
    await handleAnalyze();
    assert.equal(calls.length,4);  // no second analysis on client cache hit
    let opens=0, replays=0;
    globalThis.handleReadCurrentPcb = () => {};
    globalThis.inspectBoardBase64 = async () => {replays++;};
    globalThis.VaultSecurity.openUpload = async () => {opens++;};
    for (const failure of [{httpStatus:404},{error_code:'BOARD_TOKEN_NOT_FOUND'}]) {
      globalThis.bridgeRequest = async () => {throw failure;};
      globalThis.getValidatedBridgeBase = () => failure.httpStatus
        ? 'http://127.0.0.1:49620' : 'https://other.example';
      await assert.rejects(handleAnalyze({forceRefresh:true}), err => err===failure);
    }
    assert.equal(opens,0);
    assert.equal(replays,0);
    """,
        "physics_analysis",
    )


def test_pending_tabs_and_thermal_metrics_cannot_report_pass_or_false_absence() -> None:
    _node(
        r"""
    mount('rightBody','inputVoltage','kpiCardDrop','kpiCardJ','kpiCardTmax','kpiCardDeltaT');
    Object.assign(globalThis,{
      updateOverviewTabBadge(){},updateRailsTabBadge(){},updateImpedanceTabBadge(){},
    });
    state.analysis={summary:{max_drop_mv:2,voltage_v:3.3},heatmaps:[]};
    state.analysisProgress={
      pendingItems:new Set(['thermal_coupled','rail_patches','return_path','impedance']),
      current_detail_zh:'电热耦合迭代第 3 轮',eta_ms:6000,percent:54,
    };
    renderKpis();
    for (const id of ['kpiCardTmax','kpiCardDeltaT']) {
      assert.match($(id).outerHTML,/计算中…/);
      assert.match($(id).outerHTML,/第 3 轮/);
      assert.doesNotMatch($(id).outerHTML,/未生成|通过/);
    }
    for (const tab of ['splits','patches','impedance']) {
      state.activeRightTab=tab;
      renderRightPane();
      assert.match($('rightBody').innerHTML,/计算中….*54%.*剩余 ~6 秒/);
      assert.doesNotMatch($('rightBody').innerHTML,/未检测到|通过/);
    }
    state.analysisProgress.stopped=true;
    renderRightPane(); renderKpis();
    assert.match($('rightBody').innerHTML,/未完成/);
    assert.match($('kpiCardDeltaT').outerHTML,/未完成/);
    """,
        "physics_analysis",
        "physics_heatmap",
        "physics_tabs",
    )


def test_same_board_camera_and_explicit_mode_selection_survive_new_heatmaps() -> None:
    _node(
        r"""
    mount('rightBody');
    const cam={scale:3,x:14,y:26};
    const engine={setScene(s,opts){ if(opts.fit) cam.scale=1; }};
    state.geometryHash='board-a';
    setViewportScene(engine, {gridOnly:true});
    cam.scale=5;
    state.boardToken='refreshed';
    setViewportScene(engine, {layers:[]});
    assert.deepEqual(cam,{scale:5,x:14,y:26});
    state.geometryHash='board-b';
    setViewportScene(engine, {});
    assert.equal(cam.scale,1);
    Object.assign(globalThis,{renderHeatmap(){},renderKpis(){},syncModeTabs(){},renderLayerTabs(){},
      renderRightPane(){},updateOverviewTabBadge(){},updateImpedanceTabBadge(){}});
    state.activeMode='temp_c';
    state.analysisRun={received:new Set(),coupled:true};
    applyAnalysisDelta(frame(1,'dc_ir_vias',{heatmaps:[{drop_mv:[2]}]}), {});
    assert.equal(state.activeMode,'drop_mv');
    selectAnalysisMode('drop_mv');
    applyAnalysisDelta(frame(2,'thermal_coupled',{heatmaps:[{temp_c:[33]}]}), {});
    assert.equal(state.activeMode,'drop_mv');
    """,
        "physics_analysis",
        "pcb_viewport",
    )


def test_rail_batches_render_immediately_rank_and_do_not_steal_tab() -> None:
    _node(
        r"""
    mount('railSelect','dxSelect','chkCoupled','rightBody','railProgressiveBar');
    Object.assign(state,{rails:[{net:'A'},{net:'B'},{net:'C'}],railScanSort:{key:'rank',dir:'asc'}});
    const body=$('rightBody');
    let polls=0;
    const railA={net:'A',health_level:'ok',severity_score:0};
    const railB={net:'B',health_level:'error',severity_score:3};
    const final={rails:[{...railB,rank:1},{...railA,rank:2}],ok:true};
    Object.assign(globalThis,{
      DEFAULT_TOP_N:10, livePhysicsIntent:()=>null,
      severityBadgeHtml:s=>s,
      updateRailsTabBadge(){},
      switchRightTab(tab){state.activeRightTab=tab;renderRightPane();},
      renderRightPane(){renderRailScanProgress();renderRailsScanTab(body);body.scrollTop=0;},
      bridgeRequest:async(path,method,payload)=>{
        if(method==='POST'){
          assert.equal(payload.progressive,true);
          assert.equal(state.activeRightTab,'rails');
          assert.match(body.innerHTML,/<thead>/);
          assert.doesNotMatch(body.innerHTML,/未检测到|通过/);
          body.scrollTop=72;
          return {progressive_job:true,job_id:'r'};
        }
        if(++polls===1) return {status:'running',deltas:[
          frame(1,'rails_init',{total_rails:3}), frame(2,'rail_item',{rail:railA})]};
        assert.equal(body.scrollTop,72);
        assert.match(body.innerHTML,/data-rail-net="A"/);
        if(polls===2)return {status:'running',deltas:[
          frame(3,'rail_item',{rail:railB}),frame(4,'rail_skipped',{skipped_envelope:{net:'C'}})]};
        assert.deepEqual(state.railScanReport.rails.map(r=>[r.net,r.rank]),[['B',1],['A',2]]);
        assert.match($('railProgressiveBar').innerHTML,/已完成 3 \/ 3 路/);
        assert.equal(state.railScanReport.skipped_envelopes.length,1);
        state.activeRightTab='overview';
        return {status:'done',deltas:[frame(5,'rails_full',final)]};
      },
    });
    await handleScanAllRails();
    assert.deepEqual(state.railScanReport,final);
    assert.equal(state.activeRightTab,'overview');
    assert.equal(state.railScanRunning,false);
    """,
        "physics_analysis",
        "feature_flags",
        "physics_widen",
        "physics_inspector",
    )


def test_gnd_via_button_recovers_cached_field_without_trial_sites() -> None:
    _node(
        r"""
    mount('gndScaleError','btnGndPlaceVia','gndMeshInfo','gndProgressiveBar','gndFieldCanvas',
      'btnGndFit','btnGndCompareSweep','btnGndNoise','btnGndExpand','gndFrequencyList','btnGndSweep',
      'gndPhaseAngle','gndLog','gndLinear','gndAuto','btnGndScaleApply','gndMax','gndMin',
      'btnGndScaleReset','btnGndMotion','gndCompare','gndFrequency','gndTrialBar','gndTrialHint');
    global.getPcbCanvasEngine = () => ({});
    global.bindPcbViewport = () => {};
    global.Bus = {on() {}};
    $('gndFieldCanvas').classList = $('gndTrialBar').classList = {toggle() {}};
    const btn = $('btnGndPlaceVia');
    btn.disabled = false;
    let click;
    btn.addEventListener = (event,fn) => { if (event === 'click') click = fn; };
    GndWorkbench.bind();
    await click();
    assert.match(messages.at(-1),/请先完成地回流扫描/);
    const calls = [];
    let sites = [[0,800,800,800]];
    global.bridgeRequest = async (path,method,payload) => {
      if (path.endsWith('identify')) return {primary_gnd_net:'GND'};
      assert.equal(btn.disabled,false);
      await click();
      assert.match(messages.at(-1),/正在准备地回流数据/);
      calls.push(payload.force_refresh);
      const fields = {grid:{nx:1,dx_mm:1,dy_mm:1,origin_mm:[0,0],cells:{GND:[0]}}};
      if (payload.force_refresh) fields.trial_vias = {rules:{},sites};
      return {ok:true,status:'done',cache_hit:!payload.force_refresh,layer_names:['GND'],
        frequencies_hz:[0],curves:{},field_snapshots:fields};
    };
    await GndWorkbench.runScan();
    assert.equal(btn.disabled,false);
    assert.match(btn.title,/重新扫描/);
    await click();
    assert.match(messages.at(-1),/缺少候选孔位数据/);
    assert.deepEqual(calls,[false]);
    assert.equal(bannerOptions.actionLabel,'重新扫描');
    await bannerOptions.onAction();
    assert.deepEqual(calls,[false,true]);
    assert.equal($('gndTrialBar').hidden,false);
    assert.match($('gndTrialHint').textContent,/绿色网格/);
    await click();
    assert.equal($('gndTrialBar').hidden,true);
    await click();
    assert.deepEqual(calls,[false,true]);
    await click();
    sites = [];
    await GndWorkbench.runScan({forceRefresh:true});
    assert.equal(btn.disabled,false);
    await click();
    assert.match(messages.at(-1),/没有符合当前规则的候选孔位/);
    assert.equal($('gndTrialBar').hidden,true);
    """,
        "gnd_workbench",
    )


def test_gnd_unified_scan_button_and_export_label() -> None:
    html = (ROOT / "jlc-extension/iframe/src/html/gnd_workbench.html").read_text(encoding="utf-8")
    assert 'id="btnGndAutoIdentify"' not in html
    assert 'id="btnGndResetPorts"' in html
    assert ">导出曲线</button>" in html
    assert ">导出曲线 CSV</button>" not in html

    _node(
        r"""
    mount('gndScaleError','btnGndPlaceVia','btnGndRunScan','btnGndResetPorts','btnGndExportCsv','gndMeshInfo','gndProgressiveBar',
      'gndFieldCanvas','btnGndFit','btnGndCompareSweep','btnGndNoise','btnGndExpand','gndFrequencyList','btnGndSweep',
      'gndPhaseAngle','gndLog','gndLinear','gndAuto','btnGndScaleApply','gndMax','gndMin',
      'btnGndScaleReset','btnGndMotion','gndCompare','gndFrequency','gndTrialBar','gndTrialHint');
    global.getPcbCanvasEngine = () => ({});
    global.bindPcbViewport = () => {};
    global.Bus = {on() {}};
    $('gndFieldCanvas').classList = $('gndTrialBar').classList = {toggle() {}};
    let clickRun, clickReset;
    $('btnGndRunScan').addEventListener = (event, fn) => { if (event === 'click') clickRun = fn; };
    $('btnGndResetPorts').addEventListener = (event, fn) => { if (event === 'click') clickReset = fn; };
    GndWorkbench.bind();
    const trace = [];
    global.bridgeRequest = async (path, method, payload) => {
      if (path.endsWith('identify')) {
        trace.push('identify');
        return {primary_gnd_net:'GND', aggressors:[{port_id:'a1', enabled:true, label:'U1'}], victims:[]};
      }
      trace.push('scan:' + Boolean(payload.force_refresh));
      return {ok:true, status:'done', layer_names:['GND'], frequencies_hz:[0], curves:{},
        field_snapshots:{grid:{nx:1,dx_mm:1,dy_mm:1,origin_mm:[0,0],cells:{GND:[0]}}}};
    };
    await clickRun();
    assert.deepEqual(trace, ['identify', 'scan:false']);
    await clickRun();
    assert.deepEqual(trace, ['identify', 'scan:false', 'scan:false']);
    await clickReset();
    assert.deepEqual(trace, ['identify', 'scan:false', 'scan:false', 'identify']);
    """,
        "gnd_workbench",
    )


def test_gnd_unordered_frequency_batches_pinned_cursor_and_terminal_waveform() -> None:
    _node(
        r"""
    mount('gndScaleError','btnGndPlaceVia','btnGndExportCsv','gndChartsHost','gndMeshInfo','gndProgressiveBar',
          'gndKpiTransferZ','gndKpiVictimNoise','railBadgeGndReturn','gndCursorBadge');
    const charts = {};
    global.GndCharts = {
      resetAll() {},bindInteractions() {},
      render(o){ charts[o.chartId]=o;return '<div>curve</div>'; }
    };
    const batch = (frequencies_hz, values) => ({
      frequencies_hz, z_self_loop_mohm:values, r_eff_mohm:values, xl_mohm:values, xc_mohm:values,
      peak_transfer_mohm:values, total_freqs:4,
    });
    const result = {ok:true,frequencies_hz:[0,10,20,30],curves:{},summary:{findings_count:0},
      time_domain:{waveforms:[{label:'R',time_ns:[0,1],v_bounce_mv:[1,4],peak_abs_mv:4}]},
      field_snapshots:{grid:{cells:{}}}};
    let n=0;
    global.bridgeRequest=async (path,method,payload)=>{
      if (path.endsWith('identify')) return {primary_gnd_net:'GND'};
      if (method==='POST') {
        assert.equal(path,'/api/v1/gnd-return/scan');
        assert.equal(payload.progressive,true);
        return {progressive_job:true, job_id:'g'};
      }
      if (++n===1) return {status:'running',deltas:[
        frame(1,'mesh_ports',{gnd_net:'GND',active_gnd_cells:158,active_cavity_cells:26,
          dx_mm:1,frequencies_hz:[0,10,20,30]}),
        frame(2,'freq_batch',batch([20,30],[2,3]))]};
      if (n===2) {
        assert.match($('gndMeshInfo').textContent,/158 格/);
        assert.match($('gndProgressiveBar').innerHTML,/扫描中 · 已算 2 \/ 4 个频点/);
        assert.deepEqual(charts.gnd_transfer_z.xValues,[20,30]);
        assert.doesNotMatch($('railBadgeGndReturn').className||'',/pass/);
        assert.match($('gndKpiVictimNoise').outerHTML,/计算中/);
        GndWorkbench.setCursorIndex(1);
        return {status:'running',deltas:[frame(3,'freq_batch',batch([0,10,20],[5,1,22]))]};
      }
      assert.deepEqual(charts.gnd_transfer_z.xValues,[0,10,20,30]);
      assert.deepEqual(charts.gnd_transfer_z.series[0].values,[5,1,22,3]);
      assert.equal(charts.gnd_imp_comp.cursorIndex,3);
      assert.equal(JSON.parse($('gndKpiTransferZ').outerHTML).value,22);
      assert.equal($('btnGndExportCsv').disabled,true);
      return {status:'done',deltas:[frame(4,'gnd_scan_full',result)]};
    };
    assert.deepEqual(await GndWorkbench.runScan(),result);
    assert.deepEqual(charts.gnd_bounce_time.xValues,[0,1]);
    assert.equal(charts.gnd_transfer_z.cursorIndex,3);
    assert.equal($('btnGndExportCsv').disabled,false);
    assert.equal($('gndProgressiveBar').style.display,'none');
    """,
        "gnd_workbench",
    )


def test_late_job_acknowledgment_is_cancelled_and_terminal_pages_are_drained() -> None:
    _node(r"""
    let acknowledge;
    const controller = new AbortController(), cancelled = [];
    const running = ProgressiveRunner.run({
      endpoint:'/api/v1/analyze', signal:controller.signal,
      requestFn: (path,method,body,options) => {
        if (path.endsWith('cancel')) {
          cancelled.push(body.job_id);
          return {ok:true};
        }
        assert.equal(method,'POST');
        assert.equal(options.signal,undefined);
        return new Promise(resolve => { acknowledge=resolve; });
      },
      onDone: () => assert.fail('cancelled before acknowledgement'),
    });
    controller.abort();
    await assert.rejects(running,{name:'AbortError'});
    acknowledge({progressive_job:true,job_id:'late'});
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(cancelled,['late']);
    assert.equal(ProgressiveRunner.getActiveHudSummary(),null);

    const events = [];
    await ProgressiveRunner.run({
      endpoint:'/api/v1/analyze',
      requestFn:async (path,method) => {
        if (method==='POST') return {progressive_job:true,job_id:'two-pages',seq:2};
        const first = path.endsWith('since_seq=0');
        return {status:'done',seq:2,deltas:[{seq:first?1:2}],final_meta:{complete:!first}};
      },
      onDelta:d=>events.push(d.seq),
      onDone:result=>events.push(result.complete),
    });
    assert.deepEqual(events,[1,2,true]);
    await assert.rejects(ProgressiveRunner.run({
      endpoint:'/api/v1/analyze',
      requestFn:async (_path,method) => method==='POST'
        ? {progressive_job:true,job_id:'missing'}
        : {status:'done',seq:2,deltas:[{seq:2}]},
      onDone:()=>assert.fail('incomplete report cannot be cached'),
    }), /缺少中间结果/);
    """)


def test_concurrent_hud_returns_to_the_still_active_job() -> None:
    _node(r"""
    mount('edsComputeHud','edsComputeHudText');
    const finish = {};
    function launch(id,percent) {
      return ProgressiveRunner.run({
        endpoint:'/api/v1/' + id,
        requestFn:async (path,method) => {
          if(method==='POST') return {progressive_job:true,job_id:id,progress:{percent}};
          return new Promise(resolve=>{finish[id]=()=>resolve({status:'done',deltas:[]});});
        },
      });
    }
    const a = launch('scan-rails',12), b = launch('analyze',67);
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(ProgressiveRunner.getActiveHudSummary().percent,67);
    finish.analyze(); await b;
    assert.match($('edsComputeHudText').textContent,/12%/);
    finish['scan-rails'](); await a;
    assert.equal(ProgressiveRunner.getActiveHudSummary(),null);
    assert.equal($('edsComputeHud').style.display,'none');
    """)


def test_cancelled_cold_dc_retains_preview_but_never_caches_or_passes_pending_checks() -> None:
    _node(
        r"""
    mount('railSelect','inputVoltage','inputCurrent','dxSelect','chkCoupled','rightBody',
          'phyProgressiveBar','kpiCardTmax','kpiCardDeltaT','tabCntImpedance');
    $('railSelect').value='VCC'; $('inputVoltage').value='3.3'; $('dxSelect').value='1';
    $('chkCoupled').checked=true;
    Object.assign(state, {
      activeMode:'drop_mv', activeRightTab:'splits',analysisCache:new Map(),
      analysis:{summary:{peak_temp_c:43},impedance:{single_ended_checks:[{passed:true}]}},
    });
    const cancelled=[];
    let polls=0;
    Object.assign(globalThis,{
      DEFAULT_TOP_N:20,ANALYSIS_CACHE_MAX:4,getActiveBoundaryOverrides:()=>({}),
      updateOverviewTabBadge(){},updateRailsTabBadge(){},
      bridgeRequest:async (path,method,body)=>{
        if (path.endsWith('/cancel')) {cancelled.push(body.job_id);return {ok:true};}
        if (method==='POST') {
          assert.equal($('tabCntImpedance').style.display,'none');
          assert.match($('kpiCardTmax').outerHTML,/计算中/);
          return {progressive_job:true,job_id:'cold'};
        }
        if (++polls===1) return {status:'running',progress:{percent:32},deltas:[
          frame(1,'dc_ir_vias',{summary:{max_drop_mv:4},heatmaps:[{layer:'top',drop_mv:[4]}]})]};
        assert.match($('rightBody').innerHTML,/计算中/);
        cancelAnalysis();
        return {status:'done',deltas:[
          frame(2,'thermal_coupled',{summary:{peak_temp_c:97}})]};
      },
    });
    await handleAnalyze();
    assert.deepEqual(cancelled,['cold']);
    assert.equal(state.analysis.summary.max_drop_mv,4);
    assert.equal(state.analysis.summary.peak_temp_c,undefined);
    assert.equal(state.analysisCache.size,0);
    assert.equal(state.activeBusyTasks,0);
    assert.equal(state.analysisProgress.stopped,true);
    assert.match($('rightBody').innerHTML,/未完成/);
    assert.doesNotMatch($('rightBody').innerHTML,/未检测到|通过/);
    assert.match($('kpiCardTmax').outerHTML,/未完成/);
    """,
        "physics_analysis",
        "physics_heatmap",
        "physics_tabs",
        "physics_impedance",
    )


def test_return_path_can_extend_rail_patches_without_losing_scroll_or_selection() -> None:
    _node(
        r"""
    mount('rightBody');
    const run = {received:new Set(),scrollByTab:new Map()};
    Object.assign(state,{
      activeRightTab:'patches', analysisRun:run, selectedPatchIds:new Set(['P']),
      analysisProgress:{pendingItems:new Set(['rail_patches','return_path'])},
    });
    const views=[];
    let clamped=false,top=125;
    Object.defineProperty($('rightBody'),'scrollTop',{
      get(){ return top; }, set(t){ top=clamped ? 0 : t; },
    });
    Object.assign(globalThis,{
      renderKpis(){},updateOverviewTabBadge(){},updateImpedanceTabBadge(){},
      renderRightPane(){
        const stage=pendingAnalysisTab('patches');
        clamped=!!stage;top=0;
        views.push(stage || state.analysis.patches.map(p=>p.patch_id));
      },
    });
    applyAnalysisDelta(frame(1,'rail_patches',{patches:[]}),{pending_items:[]});
    assert.equal(top,0);
    applyAnalysisDelta(frame(2,'return_path',{patches:[{patch_id:'P'}]}),{pending_items:[]});
    assert.equal(top,125);
    applyAnalysisDelta(frame(3,'layout_audit',{findings:[]}),{pending_items:[]});
    assert.deepEqual(views,['return_path',['P']]);
    assert.ok(state.selectedPatchIds.has('P'));
    """,
        "physics_analysis",
    )


def test_live_rail_row_switches_detail_without_cancelling_the_board_scan() -> None:
    _node(
        r"""
    mount('rightBody','railSelect');
    const sel=$('railSelect');
    sel.options=[{value:'VCC',set selected(on){if(on)sel.value=this.value;}}];
    let click;
    const row={getAttribute:()=> 'VCC', addEventListener:(_,fn)=>{click=fn;}};
    $('rightBody').querySelectorAll=q=>q==='tr[data-rail-net]'?[row]:[];
    const previous=new AbortController(), boardScan=new AbortController();
    Object.assign(state,{
      analysisRun:{controller:previous,finished:Promise.resolve()},
      railScanRun:{controller:boardScan},railScanRunning:true,railScanSort:{key:'rank'},
      railScanReport:{rails:[{net:'VCC',health_level:'ok',rank:1}]},
    });
    const events=[];
    Object.assign(globalThis,{
      severityBadgeHtml:s=>s,syncRailInputs(){},switchRightTab:tab=>events.push(tab),
      handleAnalyze:()=>events.push(sel.value),
    });
    renderRailsScanTab($('rightBody'));
    await click();
    assert.ok(previous.signal.aborted);
    assert.equal(boardScan.signal.aborted,false);
    assert.deepEqual(events,['overview','VCC']);
    """,
        "physics_inspector",
    )


def test_status_dotfield_animates_determinate_indeterminate_done_and_reduced_motion() -> None:
    _node(r"""
    mount('edsComputeHud', 'edsComputeHudText', 'edsStatusDotField', 'edsStatusDotCanvas');
    const makeClassList = () => {
      const set = new Set();
      return {
        add: (...ks) => ks.forEach(k => set.add(k)),
        remove: (...ks) => ks.forEach(k => set.delete(k)),
        toggle: (k, on) => (
          on === undefined
            ? (set.has(k) ? (set.delete(k), false) : (set.add(k), true))
            : (on ? set.add(k) : set.delete(k), Boolean(on))
        ),
        contains: k => set.has(k),
      };
    };
    const field = $('edsStatusDotField');
    field.classList = makeClassList();
    const cv = $('edsStatusDotCanvas');
    let rect = { width: 180, height: 22 };
    let arcs = 0, clears = 0, gradients = 0, accentDraws = 0;
    const ctx = {
      globalAlpha: 1,
      fillStyle: '',
      setTransform() {},
      clearRect() { clears++; },
      createRadialGradient() { gradients++; return { addColorStop() {} }; },
      fillRect() {},
      beginPath() {},
      arc() { arcs++; },
      fill() { if (this.fillStyle === '#1890FF') accentDraws++; },
    };
    cv.getBoundingClientRect = () => rect;
    cv.getContext = () => ctx;

    let reduced = false;
    window.devicePixelRatio = 2;
    window.matchMedia = () => ({ matches: reduced });
    window.getComputedStyle = () => ({
      getPropertyValue: name => (
        name === '--accent' ? '#1890FF' : name === '--text-primary' ? '#262626' : ''
      ),
    });

    const rafQueue = new Map();
    let rafSeq = 0, cancelled = 0;
    global.requestAnimationFrame = fn => { const id = ++rafSeq; rafQueue.set(id, fn); return id; };
    global.cancelAnimationFrame = id => { if (rafQueue.delete(id)) cancelled++; };
    const timers = [];
    global.setTimeout = (fn, ms) => {
      if (ms === 0 || (ms >= 320 && ms <= 750 && ms !== 380)) {
        queueMicrotask(fn);
        return 0;
      }
      const id = timers.length + 1;
      timers.push({ id, fn, ms, cleared: false });
      return id;
    };
    global.clearTimeout = id => {
      const t = timers.find(x => x.id === id);
      if (t) t.cleared = true;
    };
    global.setInterval = () => 1;
    global.clearInterval = () => {};

    // 1. Indeterminate request activates dot field and renders scanning dots
    const doneReq = EngineController.trackRequest('读取板件', false);
    assert.equal(field.classList.contains('is-active'), true);
    assert.equal(rafQueue.size, 1);
    const [rafId, rafFn] = [...rafQueue.entries()][0];
    rafQueue.delete(rafId);
    rafFn(1200);
    assert.ok(gradients >= 1 && arcs >= 60);
    assert.equal(cv.width, 360);
    assert.equal(cv.height, 44);
    doneReq();
    assert.equal(field.classList.contains('is-active'), false);
    assert.equal(field.classList.contains('is-done'), false);
    assert.ok(clears >= 2);
    const arcsAfterStop = arcs;
    for (const fn of [...rafQueue.values()]) fn(1400);
    assert.equal(arcs, arcsAfterStop);

    // 2. Determinate progressive job paints accent progress and fades out via is-done
    arcs = 0; accentDraws = 0; rafQueue.clear();
    let finishJob;
    const job = ProgressiveRunner.run({
      endpoint: '/api/v1/analyze',
      requestFn: async (_path, method) => {
        if (method === 'POST') {
          return { progressive_job: true, job_id: 'j1', progress: { percent: 65 } };
        }
        return new Promise(resolve => {
          finishJob = () => resolve({ status: 'done', deltas: [] });
        });
      },
    });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(ProgressiveRunner.getActiveHudSummary().known, true);
    assert.equal(field.classList.contains('is-active'), true);
    for (let step = 0; step < 30; step++) {
      const entry = [...rafQueue.entries()][0];
      assert.ok(entry);
      rafQueue.delete(entry[0]);
      entry[1](step * 16);
    }
    assert.ok(accentDraws > 0);
    finishJob();
    await job;
    assert.equal($('edsComputeHud').style.display, 'none');
    assert.equal(field.classList.contains('is-done'), true);
    const fadeTimer = timers.find(t => t.ms === 380 && !t.cleared);
    assert.ok(fadeTimer);
    fadeTimer.fn();
    assert.equal(field.classList.contains('is-done'), false);

    // 3. Reduced motion paints synchronously without scheduling rAF
    reduced = true;
    rafQueue.clear(); arcs = 0;
    const doneReduced = EngineController.trackRequest('索引', false);
    assert.equal(rafQueue.size, 0);
    assert.ok(arcs >= 60);
    doneReduced();

    // 4. Narrow side slot (< 36px) skips drawing cleanly
    rect = { width: 24, height: 22 };
    arcs = 0;
    const doneNarrow = EngineController.trackRequest('窄屏', false);
    assert.equal(arcs, 0);
    doneNarrow();
    """)


def test_assembled_iframe_is_valid_and_ui_spec_clean() -> None:
    """Check fresh assembly without writing or relying on the tracked generated file."""
    builder = runpy.run_path(str(EXT / "build_iframe.py"))
    checker = runpy.run_path(str(ROOT / "scripts" / "check_ui_spec.py"))
    parts = builder["list_partials"]()
    assert parts.index("js/performance_guard.js") < parts.index("js/progressive_runner.js")
    assert parts.index("js/progressive_runner.js") < parts.index("js/physics_analysis.js")
    html = builder["assemble"]()
    for bar in ("phyProgressiveBar", "railProgressiveBar", "gndProgressiveBar"):
        assert html.count(f'id="{bar}"') == 1
    assert not checker["lint_ui_text"](
        checker["IFRAME_INDEX"], html, "html", builder["load_eds_tokens_css"]()
    )
    if NODE:
        subprocess.run(
            [NODE, "--check", "-"],
            input=html.split("<script>", 1)[1].rsplit("</script>", 1)[0],
            encoding="utf-8",
            check=True,
            timeout=15,
        )
