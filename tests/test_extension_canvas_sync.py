"""Exercise the production iframe and host DRC functions without an EDA installation."""

from __future__ import annotations

import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

EXTENSION = Path(__file__).resolve().parents[1] / "jlc-extension"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="Node required for EDA host mock")


def test_canvas_sync_and_drc(tmp_path: Path) -> None:
    for i, data in enumerate((b"board-a", b"board-a", b"board-b")):
        with zipfile.ZipFile(tmp_path / f"{i}.epro2", "w") as archive:
            entry = zipfile.ZipInfo("board.epru", (2020 + i, 1, 1, 0, 0, 0))
            archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED if i else 0)

    assert NODE
    result = subprocess.run(
        [NODE, "-", str(tmp_path)],
        cwd=EXTENSION,
        input=r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const noop = () => {};
const host = new Map();
let doc = 'pcb', file = 0, requests = 0, saved, events = {};
const identity = () => ({projectUuid: 'project', documentUuid: doc, hasOpenPcb: true});
const getFile = () => fs.readFileSync(process.argv[2] + '/' + file + '.epro2');
function register(id, type, callback, once) {
  assert.equal(type, 'all');
  assert.equal(once, false);
  host.set(id, callback);
}
const state = {boardReadVersion:0, canvasRevision:0, requestGen:0, railSelectionVersion:0,
  activeBusyTasks:0, connected:true, rails:[]};
const ctx = vm.createContext({
  state, console, TextEncoder, URLSearchParams, ArrayBuffer,
  crypto:require('node:crypto').webcrypto,
  setTimeout,clearTimeout,BUILD_STAMP:'test', CLIENT_ID:'test',
  window:{addEventListener:(k,f)=>events[k]=f, sessionStorage:{
    setItem:(k,v)=>saved=v,getItem:()=>saved}},
  document:{addEventListener:noop, removeEventListener:noop, createElement:()=>({})},
  eda:{pcb_Event:{addPrimitiveEventListener:register,addNetEventListener:register,
                  removeEventListener:id=>host.delete(id)},
       sys_FileManager:{getDocumentFile:async()=>getFile()}},
  readEdaProjectContext:async()=>identity(),hasEda:()=>true,
  getValidatedBridgeBase:()=>'',isLoopbackEndpointUrl:()=>false,
  btoa,
  VaultSecurity:{sealUpload:async(_,valid)=>valid(),clearUpload:()=>state.lastUpload=null},
  bridgeRequest:async()=>({board_token:'token-'+(++requests),rails:[]}),
  $:()=>({appendChild:noop}), showBanner:noop,showErrorBanner:e=>{throw e},
  TopologyWorkbench:{invalidate:noop,markStale:noop}, AppStore:{refresh:noop,clearSelection:noop},
  updateDirtyUi:()=>{if(state.boardDirty&&typeof ctx.markStitchStale==='function')ctx.markStitchStale()},
  hideCanvasTooltip:noop,renderParseWarningsBar:noop,updateCachePill:noop,
  updateRailsTabBadge:noop,renderHeatmap:noop,renderRightPane:noop,
  renderLayerTabs:noop,renderKpis:noop,clearEdaHighlights:noop,setParseWarnings:noop,
});
const bridge = fs.readFileSync('iframe/src/js/bridge_client.js','utf8');
const core = fs.readFileSync('iframe/src/js/core_state.js','utf8');
vm.runInContext(core.slice(core.indexOf('  function selectedCheckStages('),
  core.indexOf('  function checkTargetLabel(')),ctx);
vm.runInContext(bridge.slice(bridge.indexOf('  function arrayBufferToBase64'),
  bridge.indexOf('  async function parseHttpResponse')),ctx);
for(const name of ['task_module.js','hot_update.js','iframe/src/js/physics_board.js',
    'iframe/src/js/physics_patching.js','iframe/src/js/workbench_bridge.js',
    'iframe/src/js/vcs_client.js','iframe/src/js/physics_intent.js']) {
  vm.runInContext(fs.readFileSync(name,'utf8'),ctx,{filename:name});
}
ctx.isConfirmedPatchResult = ctx.eprjphysHotUpdate.isConfirmedPatchResult;
const wb = vm.runInContext('WorkbenchBridge',ctx);
ctx.renderRailQuickBar=noop;
ctx.updateRailsTabBadge=noop;
ctx.invalidateStitchPreview=()=>state.stitchPlan=null;
ctx.markStitchStale=noop;
const sync = () => ctx.handleReadCurrentPcb({silent:false,autoAnalyze:false});
const focus = () => ctx.autoLoadOpenPcbIfReady({onlyOnChange:true});
(async()=>{
  const item={primitiveId:'old',rule:'width',x:4,y:2,net:'GND',layerIds:[1,2]};
  const same={...item,primitiveId:'new',layerIds:[2,1]};
  const other={...item,net:'SDA'};
  const before=ctx.extractDrcInfo([item,same]);
  const after=ctx.extractDrcInfo({result:{items:[same,other]}});
  assert.equal(before.fingerprints.size,1);
  assert.equal(ctx.countNewlyIntroducedDrcErrors(before,after),1);
  assert.equal(ctx.eprjphysTaskModule.diffDrcInfo(before,after).newErrors,1);
  assert.equal(ctx.extractDrcInfo({totalCount:5,errors:[item]}).incomplete,true);
  assert.equal(ctx.countNewlyIntroducedDrcErrors(ctx.extractDrcInfo(1),ctx.extractDrcInfo(4)),3);
  Object.assign(ctx.eda, {
    pcb_Drc:{checkDetailed:async()=>[]}, pcb_PrimitivePour:{},
    pcb_Document:{beginCommandGroup:async()=>'group',rollbackCommandGroup:async()=>false},
  });
  const tx=await ctx.eprjphysTaskModule.handlers['/bridge/eprjphys/apply-patches']({
    patches:[{kind:'add_copper_strap',net:'GND'}],
  });
  assert.equal(tx.committed,false);
  assert.equal(tx.rolledBack,false);
  assert.equal(tx.error,'ROLLBACK_FAILED');
  ctx.listenForCanvasChanges();
  assert.equal(host.size,2);
  const foreign = vm.runInNewContext('new Uint8Array(bytes).buffer',{bytes:getFile()});
  assert.equal(foreign instanceof ArrayBuffer,false);
  assert.equal(await ctx.fileOrBlobToBase64(foreign),getFile().toString('base64'));
  assert.equal(await ctx.canvasSignature(foreign),await ctx.canvasSignature(getFile()));
  await assert.rejects(ctx.canvasSignature(new ArrayBuffer(0)));
  await assert.rejects(ctx.canvasSignature({byteLength:42}));
  ctx.eda.sys_FileManager.getDocumentFile=async()=>({arrayBuffer:async()=>foreign});
  assert.equal((await sync()).board_token,'token-1');
  let exportsOnFocus=0;
  ctx.eda.sys_FileManager.getDocumentFile=async()=>{exportsOnFocus++;return getFile()};
  state.analysis={net:'old'};
  file=1;
  await focus();
  ctx.scheduleCanvasCheck();
  ctx.scheduleCanvasCheck();
  await new Promise(resolve=>setTimeout(resolve,320));
  ctx.readEdaProjectContext=async()=>({...identity(),projectUuid:''});
  await focus();
  ctx.readEdaProjectContext=async()=>identity();
  assert.equal(exportsOnFocus,0,'screenshot and focus must not export the PCB');
  assert.equal(requests,1);
  assert.equal(state.boardDirty,false);
  assert.equal(state.analysis.net,'old');
  host.get('eprjphys-test-Net')('selected');
  assert.equal(state.boardDirty,false);
  file=2;
  const controller=new AbortController();
  Object.assign(state,{analysisRun:{controller},stitchPlan:{},whatIfResult:{},activeBusyTasks:1});
  ctx.scheduleCanvasCheck(true);
  ctx.scheduleCanvasCheck();
  await new Promise(resolve=>setTimeout(resolve,320));
  assert.equal(exportsOnFocus,1,'focus cannot suppress a pending edit verification');
  assert.equal(requests,1); // local verification only, even while a solver is running
  assert.equal(controller.signal.aborted,true);
  assert.equal(state.boardDirty,true);
  assert.equal(state.analysis.net,'old');
  assert.ok(state.stitchPlan);
  assert.ok(state.whatIfResult);
  state.activeBusyTasks=0;
  await sync();
  await ctx.verifyCanvasBeforeWrite();
  host.get('eprjphys-test-Primitive')('modify');
  assert.equal(state.boardDirty,true);
  await sync();
  file=1;
  await assert.rejects(ctx.verifyCanvasBeforeWrite());
  assert.equal(state.boardDirty,true);
  await sync();
  // An edit during /inspect must not be cleared by the late response.
  let resolve,started;
  const pending=new Promise(r=>started=r);
  const send=ctx.bridgeRequest;
  ctx.bridgeRequest=async()=>{started();return new Promise(r=>resolve=r)};
  const stale=sync();
  await pending;
  host.get('eprjphys-test-Net')('remove');
  resolve({board_token:'stale'});
  assert.equal(await stale,null);
  assert.equal(state.boardDirty,true);
  assert.notEqual(state.boardToken,'stale');
  ctx.bridgeRequest=send;
  // The older export finishes after the new one.
  let finish;
  const blocked=new Promise(r=>finish=r);
  let count=0;
  ctx.eda.sys_FileManager.getDocumentFile=()=>++count===1?blocked:getFile();
  const old=sync();
  await new Promise(r=>setImmediate(r));
  const latest=await sync();
  finish(getFile());
  assert.equal(await old,null);
  assert.equal(state.boardToken,latest.board_token);
  // Source text can change on export even when the PCB contents are identical.
  ctx.isLoopbackEndpointUrl=()=>true;
  const fm=ctx.eda.sys_FileManager;
  const uploaded=[];
  ctx.bridgeRequest=async(path,method,body)=>{uploaded.push(body);return send()};
  let sourceReads=0, fileReads=0;
  fm.getDocumentSource=async()=>String(++sourceReads);
  fm.getDocumentFile=async()=>{file=(fileReads++)%2;return getFile()};
  assert.ok((await sync()).board_token);
  assert.equal(uploaded.at(-1).editor_source,'2');
  assert.equal(state.boardDirty,false);
  assert.equal(fileReads,2);
  fm.getDocumentSource=async()=> 'stable';
  assert.ok((await sync()).board_token);
  assert.equal(uploaded.at(-1).editor_source,'stable');
  assert.equal(fileReads,3);
  sourceReads=0;
  fm.getDocumentSource=async()=>{if(++sourceReads===2)throw Error('unavailable');return 'a'};
  assert.ok((await sync()).board_token);
  assert.equal(uploaded.at(-1).editor_source,undefined);
  const beforeChange=uploaded.length;
  fm.getDocumentSource=async()=>String(++sourceReads);
  file=0;
  fm.getDocumentFile=async()=>{const bytes=getFile();file=2;return bytes};
  await assert.rejects(sync(),/画布已变化/);
  assert.equal(uploaded.length,beforeChange);
  assert.equal(state.boardDirty,true);
  delete fm.getDocumentSource;
  ctx.isLoopbackEndpointUrl=()=>false;
  ctx.bridgeRequest=send;
  fm.getDocumentFile=async()=>getFile();
  file=1;
  await sync();
  // Exercise production guards on each side of a slow host call.
  state.vcs={};
  const command={action:'orchestrate',document_uuid:'pcb',project_uuid:'project',
    board_token:state.boardToken,
    patches:[{kind:'add_copper_strap',net:'GND'}]};
  for (const board_token of [undefined, '', 'stale']) {
    assert.equal((await wb.execute({...command,board_token})).ok,false);
    assert.equal(state.boardDirty,false);
  }
  let writes=0;
  ctx.eda.pcb_Document.beginCommandGroup=async()=>{writes++;return 'g'};
  ctx.eda.pcb_Drc.checkDetailed=async()=>{
    assert.equal(state.txRunning,true);
    assert.equal((await wb.execute({...command,action:'equalize'})).ok,false);
    doc='other';
    return [];
  };
  state.vcs.ciReport={status:'pass'};
  state.vcs.ciEmitters={pr_comment_md:'old'};
  assert.equal((await wb.execute(command)).ok,false);
  assert.equal(state.txRunning,false);
  assert.equal(state.boardDirty,true);
  assert.equal(state.vcs.ciBinding,null);
  assert.equal(state.vcs.ciReport.status,'pass');
  assert.equal(state.vcs.ciEmitters.pr_comment_md,'old');
  assert.equal(writes,0);
  doc='pcb';
  await sync();
  ctx.eda.pcb_Drc.getAllDifferentialPairs=async()=>{doc='other';return []};
  ctx.eda.pcb_Drc.createDifferentialPair=async()=>{writes++};
  const ruleCommand={...command,board_token:state.boardToken,
    action:'equalize',diff_pairs:[{pos_net:'p',neg_net:'n'}]};
  assert.equal((await wb.execute(ruleCommand)).ok,false);
  assert.equal(writes,0);
  assert.equal(state.txRunning,false);
  doc='pcb';
  await sync();
  ctx.eda.pcb_Drc.getAllDifferentialPairs=async()=>[];
  const syncedRules={...ruleCommand,board_token:state.boardToken,patches:[]};
  assert.equal((await wb.execute(syncedRules)).ok,true);
  assert.equal(writes,1);
  assert.equal(state.boardDirty,true);
  await sync();
  // A real apply path commits only while the document still owns the transaction.
  let commits=0;
  ctx.eda.pcb_Drc.checkDetailed=async()=>[];
  ctx.eda.pcb_PrimitiveVia={create:async()=>({primitiveId:'via'})};
  ctx.eda.pcb_PrimitivePour.rebuildAllCopperRegions=async()=>true;
  ctx.eda.pcb_Document.commitCommandGroup=async()=>{commits++;return true};
  const viaCommand={...command,board_token:state.boardToken,patches:[
    {kind:'add_current_via',net:'VCC',x_mil:25,y_mil:3,hole_mil:4,diameter_mil:10}]};
  state.vcs.ciReport={status:'pass'};
  const handlers=ctx.eprjphysTaskModule.handlers;
  const applyPath='/bridge/eprjphys/apply-patches';
  const originalApply=handlers[applyPath];
  let sent;
  handlers[applyPath]=async payload=>{sent=payload;return originalApply(payload)};
  const pair={net:'USB_P',refdes:'D1',pin_a:'1',pin_b:'2'};
  const success=await wb.execute({...viaCommand,waive_esd_unrouted:false,
    esd_pin_pairs_mm:[{...pair,pad_a_mm:[0,0],pad_b_mm:[2.54,0],bbox_mm:[0,0,2.54,0]}],
    esd_pin_pairs_mil:[{...pair,pad_a_mil:[0,0],pad_b_mil:[100,0],bbox_mil:[0,0,100,0]}]});
  handlers[applyPath]=originalApply;
  assert.equal(sent.waiveEsdUnrouted,false);
  assert.equal(sent.esd_pin_pairs_mm[0].pad_b_mm[0],2.54);
  assert.equal(sent.esd_pin_pairs_mil[0].pad_b_mil[0],100);
  assert.equal(success.committed,true,JSON.stringify(success));
  assert.equal(commits,1);
  assert.equal(state.vcs.ciBinding,null);
  assert.equal(state.vcs.ciReport.status,'pass');
  await sync();
  let drcs=0;
  ctx.eda.pcb_Drc.checkDetailed=async()=>{if (++drcs===2)doc='other';return []};
  const lost=await wb.execute({...viaCommand,board_token:state.boardToken});
  assert.equal(lost.ok,false);
  assert.equal(commits,1);
  assert.equal(state.txRunning,false);
  doc='pcb';
  await sync();
  state.txRunning=true;
  const guarded=await ctx.beginCanvasWrite();
  const accepted={ok:true,committed:true,newErrors:0,appliedCount:1};
  assert.throws(()=>guarded.readResult({...accepted,eprjphysPatchJson:JSON.stringify({
    ...accepted,ok:false,rolledBack:true})}));
  guarded.release();
  state.txRunning=false;
  // Nested DRC payloads use the same normalized items as patching.
  ctx.eda.pcb_Drc.checkDetailed=async()=>({result:{items:[item]}});
  assert.equal((await ctx.collectHostDrcForSignoff()).violations[0].net,'GND');
  state.vcs.ciBinding=ctx.captureSignoffBinding();
  state.vcs.ciReport={status:'pass'};
  assert.equal(await ctx.confirmSignoffExport(),true);
  file=2;
  assert.equal(await ctx.confirmSignoffExport(),false);
  assert.equal(state.vcs.ciBinding,null);
  assert.equal(state.vcs.ciReport.status,'pass');
  file=1;
  await sync();
  const origin=ctx.getValidatedBridgeBase;
  ctx.getValidatedBridgeBase=()=> 'https://other.invalid';
  assert.equal(ctx.loadPanelSessionPointer(),null);
  assert.equal(await ctx.inspectBoardBase64('test','unused',{replayingUpload:true,origin:''}),null);
  ctx.getValidatedBridgeBase=origin;
  state.requireManualBoardRead=true;
  assert.equal(await ctx.restoreCachedSession(),false);
  assert.equal(await ctx.autoLoadOpenPcbIfReady(),false);
  state.requireManualBoardRead=false;
  // An old CI job must not repopulate the report after invalidation, even if
  // the user reimports a board with an identical token before it finishes.
  const ciErrors=[];
  Object.assign(ctx,{
    PerformanceGuard:{confirmBeforeSolve:async()=>({allowed:true}),beginPerfTask:()=>noop,
      applyPayload:p=>p,mergeRequestOptions:o=>o},
    checkTargetLabel:()=>'',setInterval,clearInterval,
    notifyVcsUpdated:noop,vcsShowErrorBanner:e=>ciErrors.push(e.message),
    ensureFreshBoardSyncedForVcs:async()=>true,
    bridgeRequest:async()=>{
      ctx.invalidateSignoff();
      return {status:'done',report:{status:'pass'},emitters:{pr_comment_md:'stale'}};
    },
  });
  assert.equal(await ctx.vcsRunCiPipeline(),null);
  assert.equal(ciErrors.length,1);
  assert.equal(state.vcs.ciReport,null);
  assert.equal(state.vcs.ciEmitters,null);
  let intentApplied=false;
  ctx.applyIntentResponseToState=()=>{intentApplied=true};
  ctx.$=()=>({value:''});
  ctx.bridgeRequest=async()=>{state.railSelectionVersion++;return {}};
  await ctx.loadIntentFromBridge({silent:true});
  assert.equal(intentApplied,false);
  // Run both UI write entry points against native command groups.
  vm.runInContext(fs.readFileSync('iframe/src/js/physics_widen.js','utf8'),ctx);
  const messages=[], status={};
  Object.assign(ctx,{
    canLocateBoardInEda:()=>true, setControlsLocked:noop, syncStitchActions:noop,
    EpTelemetry:{track:noop}, getActiveBoundaryOverrides:()=>({}),
    nativeStitchPatch:p=>p, getSelectedCandidatePatches:()=>viaCommand.patches,
    formatLinePatchSpec:noop,fmtNum:()=>'',scheduleHeatmapRender:noop,
    normalizeError:e=>e, invalidateBoardClientCache:noop,showBanner:m=>messages.push(m),
    $:id=>id==='stitchStatus'?status:{value:'',querySelectorAll:()=>[],appendChild:noop},
    runPostPatchAutoRecheck:async()=>false, bridgeRequest:send,
  });
  ctx.document.querySelectorAll=()=>[];
  ctx.eda.pcb_Drc.checkDetailed=async()=>[];
  state.vcs.ciReport={status:'pass'};
  await ctx.handleApplySelectedPatches();
  assert.equal(state.txRunning,false);
  assert.equal(state.boardDirty,true);
  assert.equal(commits,2);
  assert.equal(state.vcs.ciBinding,null);
  assert.equal(state.vcs.ciReport.status,'pass');
  assert.ok(messages.at(-1).includes('复检未能完成'));
  const reloaded=await sync();
  state.stitchPlan={patch_count:1,board_token:state.boardToken,patches:viaCommand.patches};
  ctx.eda.pcb_Drc.checkDetailed=async()=>{doc='other';return []};
  await ctx.applyStitchPlan();
  assert.equal(state.txRunning,false);
  assert.equal(commits,2);
  assert.equal(state.boardDirty,true);
  doc='pcb';
  // A session pointer matching the document UUID but not the content is stale.
  state.boardToken=null;
  file=2;
  ctx.bridgeRequest=async()=>({found:true,document_uuid:'pcb',project_uuid:'project',
    inspect:{board_token:reloaded.board_token},analysis:{net:'old'}});
  assert.equal(await ctx.restoreCachedSession(),false);
  assert.equal(state.boardToken,null);
  // A document switch while the export is in progress also rejects the read.
  ctx.eda.sys_FileManager.getDocumentFile=()=>{doc='other';return getFile()};
  assert.equal(await sync(),null);
  assert.equal(state.boardToken,null);
  events.pagehide();
  assert.equal(host.size,0);
  console.log('completed');
})().catch(e=>{console.error(e);process.exitCode=1});
""",
        text=True,
        capture_output=True,
        encoding="utf8",
        timeout=20,
    )
    assert result.returncode == 0 and "completed" in result.stdout, result.stderr


def test_real_board_sync_and_restore_retry_regressions(tmp_path: Path) -> None:
    """Cover real-board ZIP thumbnails, error surfacing, restore retry, and host mirror."""
    for idx, thumb in enumerate((b"thumb-v1", b"thumb-v2")):
        with zipfile.ZipFile(tmp_path / f"real_{idx}.epro2", "w") as archive:
            archive.writestr("PCB/main.epcb", b'{"doc":"real-board"}')
            metadata = f'{{"name":"主控板","updateTime":{1700000000 + idx}}}'
            archive.writestr("project.json", metadata.encode())
            archive.writestr("THUMBNAIL/preview.png", thumb)

    assert NODE
    result = subprocess.run(
        [NODE, "-", str(tmp_path)],
        cwd=EXTENSION,
        input=r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const noop = () => {};

const banners = [];
const vcsErrors = [];
let doc = 'pcb-1', liveSource = 'SRC_B', setSourceOk = false, saveOk = true;
let exportCount = 0, canvasEventDuringExport = false;
const state = {
  boardReadVersion: 0, canvasRevision: 0, requestGen: 0, railSelectionVersion: 0,
  activeBusyTasks: 0, connected: true, rails: [], boardDirty: false, txRunning: false,
  vcs: { repoRoot: 'repo', boardPath: '主控板.epro2',
    revisionBusy: false, commitBusy: false, editorPending: false },
};
const ctx = vm.createContext({
  state, console, TextEncoder, TextDecoder, URLSearchParams, ArrayBuffer,
  crypto: require('node:crypto').webcrypto,
  setTimeout, clearTimeout, BUILD_STAMP: 'test', CLIENT_ID: 'test', btoa,
  window: { addEventListener: noop, sessionStorage: { setItem: noop, getItem: () => null },
    localStorage: { getItem: () => null, setItem: noop, removeItem: noop } },
  document: { addEventListener: noop, removeEventListener: noop, createElement: () => ({}) },
  eda: {
    sys_FileManager: {
      getDocumentFile: async () => {
        exportCount++;
        if (canvasEventDuringExport) {
          canvasEventDuringExport = false;
          state.canvasRevision++;
        }
        return {
          name: '主控板',
          arrayBuffer: async () => fs.readFileSync(
            process.argv[2] + '/real_' + ((exportCount - 1) % 2) + '.epro2'),
        };
      },
      getDocumentSource: async () => liveSource,
      setDocumentSource: async (src) => {
        if (!setSourceOk) return false;
        liveSource = src;
        return true;
      },
    },
    pcb_Document: { save: async () => saveOk },
  },
  readEdaProjectContext: async () => ({ projectUuid: 'proj-1', documentUuid: doc,
    boardName: '主控板', projectName: '工程A', hasOpenPcb: true }),
  hasEda: () => true,
  getValidatedBridgeBase: () => 'http://127.0.0.1:49620',
  isLoopbackEndpointUrl: () => true,
  VaultSecurity: { sealUpload: async (_, valid) => valid(), clearUpload: noop },
  bridgeRequest: async (_p, _m, body) => ({ board_token: 'tok-' + body.filename + '-' + liveSource,
    filename: body.filename, rails: [] }),
  $: () => ({ appendChild: noop }),
  showBanner: (m, l) => banners.push([m, l]),
  showErrorBanner: (e, c) => vcsErrors.push([e.message || String(e), c]),
  TopologyWorkbench: { invalidate: noop },
  AppStore: { refresh: noop, clearSelection: noop },
  Router: { updateBadges: noop, updateToolbar: noop },
  Bus: { emit: noop },
  updateDirtyUi: noop, hideCanvasTooltip: noop, renderParseWarningsBar: noop,
  updateCachePill: noop, updateRailsTabBadge: noop, renderHeatmap: noop,
  renderRightPane: noop, renderLayerTabs: noop, renderKpis: noop,
  clearEdaHighlights: noop, setParseWarnings: noop,
});
const bridge = fs.readFileSync('iframe/src/js/bridge_client.js', 'utf8');
vm.runInContext(bridge.slice(bridge.indexOf('  function arrayBufferToBase64'),
  bridge.indexOf('  async function parseHttpResponse')), ctx);
for (const name of ['iframe/src/js/physics_board.js', 'iframe/src/js/workbench_bridge.js',
    'iframe/src/js/vcs_client.js']) {
  vm.runInContext(fs.readFileSync(name, 'utf8'), ctx, { filename: name });
}
ctx.renderRailQuickBar = noop;
ctx.updateRailsTabBadge = noop;
const wb = vm.runInContext('WorkbenchBridge', ctx);

(async () => {
  // 1. zipMemberIndex ignores THUMBNAIL/ changes between exports of the same real board.
  const sig0 = await ctx.canvasSignature(fs.readFileSync(process.argv[2] + '/real_0.epro2'));
  const sig1 = await ctx.canvasSignature(fs.readFileSync(process.argv[2] + '/real_1.epro2'));
  assert.equal(sig0, sig1, 'THUMBNAIL/ differences must not invalidate canvasSignature');

  // 2. Missing .epro2 extension on docFile.name is normalized.
  const synced = await ctx.handleReadCurrentPcb({ silent: true, autoAnalyze: false });
  assert.equal(synced.filename, '主控板.epro2');

  // 3. autoLoadOpenPcbIfReady skips while revisionBusy or commitBusy is active.
  state.vcs.revisionBusy = true;
  assert.equal(await ctx.autoLoadOpenPcbIfReady({ onlyOnChange: false }), null);
  state.vcs.revisionBusy = false;

  // 4. ensureFreshBoardSyncedForVcs returns false on workspace_error instead of proceeding.
  const origBridge = ctx.bridgeRequest;
  ctx.bridgeRequest = async () => ({ board_token: 'tok-err',
    workspace_error: 'EDITOR_SYNC_PENDING', rails: [] });
  assert.equal(await ctx.ensureFreshBoardSyncedForVcs(), false);
  ctx.bridgeRequest = async () => { throw new Error('HTTP 413 Payload Too Large'); };
  assert.equal(await ctx.ensureFreshBoardSyncedForVcs(), false);
  assert.ok(vcsErrors.some(([m]) => m.includes('413')), 'real sync error must be surfaced');
  ctx.bridgeRequest = origBridge;
  state.workspaceError = '';
  assert.equal(await ctx.ensureFreshBoardSyncedForVcs(), true);

  // 5. A failed write must be retryable when live === expected_source.
  const cmd = {
    action: 'restore', board_token: state.boardToken, expected_source: 'SRC_B',
    restore_source: 'SRC_A', document_uuid: 'pcb-1', project_uuid: 'proj-1',
  };
  setSourceOk = false;
  const firstAttempt = await wb.execute(cmd, false);
  assert.equal(firstAttempt.ok, false);
  assert.equal(state.boardDirty, true);
  assert.equal(liveSource, 'SRC_B');

  // Retry with a delayed pcb_Event bumping canvasRevision during export.
  // Also verify CRLF/trailing-newline normalization in sameEditorSource().
  setSourceOk = true;
  canvasEventDuringExport = true;
  const crlfCmd = { ...cmd, expected_source: 'SRC_B\r\n', restore_source: 'SRC_A\n' };
  const retryAttempt = await wb.execute(crlfCmd, true);
  assert.equal(retryAttempt.ok, true, retryAttempt.error);
  assert.equal(retryAttempt.source_verified, true);
  assert.equal(liveSource, 'SRC_A\n');
  assert.equal(state.boardDirty, false);

  // Native EasyEDA records are paired JSON, not a JSON array per line.
  const native = (width, ticket) => [
    '{"type":"DOCHEAD","ticket":' + ticket +
      '}||{"docType":"PCB","uuid":"pcb-1","client":"c' + ticket + '","version":"' +
      ticket + '","editVersion":"4.1.' + ticket + '","updateTime":' + ticket + '}|',
    '{"type":"ACTIVE_LAYER"}||{"layerId":' + ticket + '}|',
    '{"type":"LINE","ticket":' + ticket + ',"id":"l1"}||{"width":' +
      width + ',"netName":"VCC","layerId":1}|',
    '{"type":"CANVAS"}||{"zoom":' + ticket + '}|',
  ].join('\n');
  assert.equal(wb.sameEditorSource(native(4,1), native(4,2)), true);
  assert.equal(wb.sameEditorSource(native(4,1), native(5,1)), false);
  assert.equal(wb.sameEditorSource(native(4,1),
    native(4,2).replace('"layerId":1', '"layerId":16')), false);
  assert.equal(wb.sameEditorSource(native(4,1), native(4,2).replace('pcb-1', 'pcb-2')), false);
  assert.equal(wb.sameEditorSource(native(4,1),
    native(4,2).replace('"width":4', '"width":4,"version":2')), false);
  const nativeCmd = { ...cmd, board_token: state.boardToken, expected_source: native(4,1),
    restore_source: native(5,1), transaction_id: 'tx-native' };
  liveSource = native(4,2);
  state.canvasSignature = 'old-zip-crc';
  ctx.eda.sys_FileManager.setDocumentSource = async (src) => {
    assert.equal(src, nativeCmd.restore_source);
    liveSource = native(5,2);
    return true;
  };
  ctx.eda.pcb_Document.save = async () => { liveSource = native(5,3); return true; };
  ctx.bridgeRequest = async (_p, _m, body) => {
    assert.equal(body.restore_transaction_id, nativeCmd.transaction_id);
    assert.equal(body.editor_source, liveSource);
    return { board_token: 'native-a', workspace: {fence_cleared: true}, rails: [] };
  };
  const verified = await wb.execute(nativeCmd);
  assert.equal(verified.source_verified, true, verified.error);
  liveSource = native(7,3);
  const conflict = await wb.execute({ ...nativeCmd, board_token: state.boardToken });
  assert.equal(conflict.ok, false);
  assert.equal(liveSource, native(7,3));

  // The final native record can lack a terminator. Copper IDs and document
  // order change during rebuild, but losing a rule or a vertex is a real edit.
  const selector = '{"type":"RULE_SELECTOR","id":"[\\"RULE_SELECTOR\\",[\\"REGION\\",\\"r1\\"]]"}' +
    '||{"ruleKeyValue":{"SAFE":"clearance1"}}|';
  const copper = '{"type":"POURED","id":"c1"}||{"pourFill":[' +
    '{"path":[[1,2,3]],"id":"1234567812345678"}]}';
  const restored = [native(5,1), selector, copper].join('\n');
  const rebuilt = [native(5,2), copper.replace('1234567812345678', '0123456789abcdef')
    .replace('[1,2,3]', '[1,2.0000000001,3]') + '|', selector.slice(0,-1)].join('\n');
  assert.equal(wb.sameEditorSource(restored, rebuilt), true);
  assert.equal(wb.sameEditorSource(restored, rebuilt.replace('clearance1', 'x')), false);
  assert.equal(wb.sameEditorSource(restored, rebuilt.replace('[1,2.', '[4,2.')), false);
  const ops = [];
  ctx.eda.sys_FileManager.setDocumentSource = async () => {
    liveSource = native(5,2) + '\n' + selector.replace('{"SAFE":"clearance1"}','{}');
    return true;
  };
  ctx.eda.pcb_Drc = {
    getRegionRules: async () => [{name:'r1', type:'region', 'Safe Spacing':null, Track:'track1'}],
    overwriteRegionRules: async rows => {
      assert.equal(rows[0].Track,'track1');
      assert.equal(rows[0]['Safe Spacing'],'clearance1');
      ops.push('rules');
      return true;
    },
  };
  ctx.eda.pcb_PrimitivePour = {
    rebuildAllCopperRegions: async () => { ops.push('copper'); liveSource = rebuilt; return []; },
  };
  ctx.eda.pcb_Document.save = async () => { ops.push('save'); return true; };
  const forceCmd = { ...nativeCmd, force:true, restore_source:restored };
  const realRetry = await wb.execute(forceCmd, true);
  assert.equal(realRetry.source_verified, true, realRetry.error);
  assert.deepEqual(ops, ['rules','copper','save']);
  liveSource = native(7,3);
  ctx.eda.pcb_PrimitivePour.rebuildAllCopperRegions = async () => [];
  const refused = await wb.execute(forceCmd, true);
  assert.equal(refused.ok, false);
  assert.equal(ops.filter(op => op === 'save').length, 1, 'never save lost rules or missing pours');

  // An import can already have applied all edits before a host copper
  // rebuild changes the generated path. A retry must not write it again.
  const rerendered = rebuilt.replace('[1,2.', '[1,2.001');
  liveSource = rerendered;
  const resume = { ...forceCmd, board_token: state.boardToken, force:false };
  ctx.eda.sys_FileManager.setDocumentSource = async () => { throw Error('unexpected write'); };
  ctx.bridgeRequest = async (_p, _m, body) => {
    assert.equal(body.accepted_copper, 'verified');
    assert.equal(body.restore_transaction_id, nativeCmd.transaction_id);
    return { board_token: 'native-b', workspace: {fence_cleared:true}, rails:[] };
  };
  const cancel = await wb.execute(resume, true, null, async () => { throw Error('cancel'); });
  assert.equal(cancel.ok, false);
  const raced = await wb.execute(resume, true, null, async () => {
    liveSource = native(7,2);
    return 'verified';
  });
  assert.equal(raced.ok, false);
  assert.equal(ops.filter(op => op === 'save').length, 1);
  liveSource = rerendered;
  const continued = await wb.execute(resume, true, null, async source => {
    assert.equal(source, rerendered);
    return 'verified';
  });
  assert.equal(continued.source_verified, true, continued.error);
  assert.equal(ops.filter(op => op === 'save').length, 2);
  liveSource = resume.expected_source;
  ctx.eda.sys_FileManager.setDocumentSource = async () => { liveSource = rerendered; return true; };
  const initial = await wb.execute({...resume,board_token:state.boardToken}, false, null,
    async source => source === rerendered ? 'verified' : null);
  assert.equal(initial.source_verified, true, initial.error);
  assert.equal(ops.filter(op => op === 'save').length, 3);

  // 6. Check cross-realm ArrayBuffer and export filename handling.
  const hostSrc = fs.readFileSync('dist/index.js', 'utf8');
  const encStart = hostSrc.indexOf('  function sanitizeHostExportBaseName(');
  const encEnd = hostSrc.indexOf('  async function review(');
  const hostCtx = vm.createContext({ TextEncoder, ArrayBuffer, Uint8Array, btoa });
  vm.runInContext(hostSrc.slice(encStart, encEnd), hostCtx);
  const rawBuf = fs.readFileSync(process.argv[2] + '/real_0.epro2');
  const foreignBuf = vm.runInNewContext('new Uint8Array(bytes).buffer', { bytes: rawBuf });
  assert.equal(await hostCtx.encodeBoard(foreignBuf), rawBuf.toString('base64'));
  assert.equal(hostCtx.sanitizeHostExportBaseName('主控板:v2.epro2'), '主控板_v2');

  console.log('regressions-ok');
})().catch((e) => { console.error(e); process.exitCode = 1; });
""",
        text=True,
        capture_output=True,
        encoding="utf8",
        timeout=20,
    )
    assert result.returncode == 0 and "regressions-ok" in result.stdout, result.stderr


def test_canvas_dirty_preserves_results_and_shows_warnings() -> None:
    """When markCanvasDirty fires, Physics/Thermal/Signoff/Topology/Stitch keep prior results and warn."""
    assert NODE
    result = subprocess.run(
        [NODE, "-"],
        cwd=EXTENSION,
        input=r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const noop = () => {};

function makeEl(id = '') {
  const classes = new Set();
  const attrs = new Map();
  const el = {
    id, value: '', textContent: '', innerHTML: '', title: '',
    hidden: false, disabled: false, checked: false, style: {}, dataset: {},
    classList: {
      add: (...cs) => cs.forEach((c) => classes.add(c)),
      remove: (...cs) => cs.forEach((c) => classes.delete(c)),
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        const on = force === undefined ? !classes.has(c) : Boolean(force);
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: (k) => attrs.get(k) ?? null,
    removeAttribute: (k) => attrs.delete(k),
    addEventListener: noop,
    appendChild: noop,
    insertBefore: noop,
    before: noop,
    after: noop,
    remove: noop,
    insertAdjacentHTML: noop,
    replaceChildren: noop,
    parentElement: null,
    children: [],
    options: [],
    querySelector: (sel) => (sel === '[data-stitch-step="power"]' || sel === '[data-std-click]' ? makeEl(sel) : null),
    querySelectorAll: () => [],
    closest: () => null,
  };
  return el;
}

const els = new Map();
const getEl = (id) => {
  if (!els.has(id)) els.set(id, makeEl(id));
  return els.get(id);
};

const busHandlers = new Map();
const Bus = {
  on: (evt, fn) => {
    if (!busHandlers.has(evt)) busHandlers.set(evt, new Set());
    busHandlers.get(evt).add(fn);
    return () => busHandlers.get(evt).delete(fn);
  },
  emit: (evt, payload) => {
    const s = busHandlers.get(evt);
    if (!s) return;
    for (const fn of s) fn(payload);
  },
};

const state = {
  boardToken: 'tok-1',
  geometryHash: 'geom-1',
  loadedDocumentUuid: 'doc-1',
  loadedBoardIdentity: { documentUuid: 'doc-1', projectUuid: 'proj-1' },
  boardReadVersion: 1,
  canvasRevision: 1,
  requestGen: 1,
  railSelectionVersion: 1,
  boardDirty: false,
  txRunning: false,
  activeBusyTasks: 0,
  connected: true,
  activeRightTab: 'overview',
  stitchVersion: 1,
  stitchPlan: { board_token: 'tok-1', patch_count: 2, patches: [{ net: 'GND' }], steps: { return: 2 }, blocked: [] },
  stitchReport: { board_token: 'tok-1', maps: [] },
  whatIfResult: { net: '+3V3', applied_patches_count: 1 },
  railScanReport: { rails: [{ net: '+3V3', max_drop_mv: 25 }] },
  railPeakJByNet: { 'geom-1|+3V3': 10 },
  analysis: {
    summary: { net: '+3V3', max_drop_mv: 25, peak_j_a_per_mm2: 18, peak_temp_c: 42, peak_temp_rise_c: 17, ambient_temp_c: 25, health_level: 'ok', overall_summary: 'OK' },
    findings: [],
    patches: [{ patch_id: 'p1', kind: 'add_current_via', net: '+3V3', native_supported: true }],
    downgraded: [],
  },
  analysisProgress: { percent: 40, current_label_zh: '求解中' },
  patchApplyConfirmPending: true,
  selectedPatchIds: new Set(['p1']),
  appliedPatchIds: new Set(),
  vcs: {
    ciTarget: 'pr-fast',
    ciBusy: false,
    ciGeneration: 1,
    ciBinding: { token: 'tok-1' },
    ciReport: { target: 'pr-fast', status: 'pass', stages: [{ id: 'S0:integrity', status: 'pass', executed: true }], metrics: {}, signoff: { level: 'full' } },
    ciEmitters: { pr_comment_md: '# ok' },
    boardPath: 'board.epro2',
  },
  rails: [{ net: '+3V3', nominal_voltage_v: 3.3, analyzable: true }],
};

getEl('railSelect').value = '+3V3';
getEl('inputVoltage').value = '3.3';
getEl('inputCurrent').value = '1.0';
getEl('dxSelect').value = '0.5';
getEl('paramStaleTag').hidden = true;
getEl('thermalStudy').hidden = false;

const banners = [];
const painted = [];
const ctx = vm.createContext({
  state, Bus, console, TextEncoder, TextDecoder, ArrayBuffer, URLSearchParams, Set, Map,
  setTimeout, clearTimeout, requestAnimationFrame: (fn) => fn(),
  CLIENT_ID: 't', BUILD_STAMP: 't', MIL_PER_MM: 39.3700787,
  escapeHtml: (s) => String(s ?? ''),
  fmtNum: (n, d = 1) => Number.isFinite(Number(n)) ? Number(n).toFixed(d) : '—',
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  $: getEl,
  document: {
    readyState: 'complete',
    hidden: false,
    activeElement: null,
    addEventListener: noop,
    removeEventListener: noop,
    createElement: (tag) => makeEl(tag),
    createComment: () => ({}),
    querySelector: (sel) => (sel === '[data-stitch-step="power"]' ? makeEl('stitchPower') : (sel === '.ws-phy-params' ? getEl('wsPhyParams') : null)),
    querySelectorAll: () => [],
  },
  window: { addEventListener: noop, localStorage: { getItem: () => null, setItem: noop }, sessionStorage: { getItem: () => null, setItem: noop } },
  hasEda: () => false,
  canLocateBoardInEda: () => true,
  isPatchSelectable: () => true,
  isPatchPreviewable: () => true,
  isWidenPatch: () => false,
  getSelectedCandidatePatches: () => state.analysis.patches,
  getActiveDesignRules: () => ({}),
  getActiveHeatmap: () => null,
  boardSceneKey: (t) => 'scene:' + t,
  checkTargetLabel: (t) => t || 'pr-fast',
  normalizeSeverity: (s) => s || 'ok',
  severityBadgeHtml: (lvl, label) => `<span class="badge">${label || lvl}</span>`,
  EDS: {
    MetricAtom: (o) => `<div id="${o.id || ''}" data-stale="${o.stale || ''}">${o.label}:${o.value ?? ''}</div>`,
    VerdictBadge: (l, o) => `<span class="verdict-${l}">${o?.label || l}</span>`,
    InspectorSection: (t, h) => `<section><h3>${t}</h3>${h}</section>`,
    StageCard: (d) => `<div class="eds-stage-card">${d?.id || ''}</div>`,
    EmptyState: (o) => `<div>${o.title || ''}:${o.description || ''}</div>`,
    TechDetails: () => '',
    reading: (v, d = 1) => Number(v).toFixed(d),
    currents: (a) => a.join('/'),
    annotateTerms: noop,
    bindResultHover: noop,
  },
  AppStore: {
    selection: null,
    get: () => ({
      board: { loaded: true, displayName: 'board.epro2' },
      revision: { kind: 'working', sha: null, dirty: state.boardDirty },
      conditions: { voltage_v: 3.3, current_a: 1.0, ambient_c: 25 },
      freshness: { hasResult: Boolean(state.analysis), source: 'solved', stale: state.boardDirty ? '画布已修改，结果已过期' : null, net: '+3V3', scope: 'net' },
      provenance: null,
    }),
    refresh: noop,
    clearSelection: noop,
    getRuleSpec: () => null,
    getMetricSpec: () => null,
  },
  Router: {
    _current: 'physics',
    _ws: {},
    current() { return this._current; },
    register(name, def) { this._ws[name] = def; },
    refreshActive: noop,
    updateBadges: noop,
    updateToolbar: noop,
    renderInspector: noop,
  },
  ProgressiveRunner: {
    paint: (el, p) => painted.push([el?.id, p]),
  },
  VaultSecurity: { clearUpload: noop },
  showBanner: (m, l) => banners.push([m, l]),
  hideBanner: noop,
  hideCanvasTooltip: noop,
  renderParseWarningsBar: noop,
  updateCachePill: noop,
  updateRailsTabBadge: noop,
  updateOverviewTabBadge: noop,
  updateImpedanceTabBadge: noop,
  renderLayerTabs: noop,
  scheduleHeatmapRender: noop,
  renderHeatmap: noop,
  syncStitchActions: noop,
  updateAdvButtonLabel: noop,
  updateIntentToggleLabel: noop,
  syncPhysicsDrawerChrome: noop,
  syncInspectorCollapseState: noop,
  renderPcbViewport: () => null,
  getCanvasThemeTokens: () => ({ text: '#000' }),
  getPcbCanvasEngine: () => ({ viewport: { width: 100, height: 100, dpr: 1 }, getPatchHitboxes: () => [] }),
  sampleImportHtml: () => '',
  bindSampleImport: noop,
  buildPcbHighlightsFromState: () => ({}),
  formatLayerDisplay: (l) => l,
  translateSplitKind: (k) => k,
  translatePatchKind: (k) => k,
  findingSummary: (f) => ({ title: f.title || '' }),
  findingPatches: () => [],
  findingGuidanceHtml: () => '',
  findingActionsHtml: () => '',
  getActiveBoundaryOverrides: () => ({}),
  renderRailScanProgress: noop,
  renderRailQuickBar: noop,
  syncRailInputs: noop,
  focusRailPrimaryLayer: noop,
  syncModeTabs: noop,
  renderEmptyOnboarding: noop,
  renderComparisonCardHtml: () => '',
  traceWideningEnabled: () => false,
  isCopperStrapPatch: () => false,
  isLinePatch: () => false,
  formatLinePatchSpec: () => '',
  resolveWidenGeometry: () => ({}),
  hasTraceApi: () => false,
  blockedWidening: () => false,
  getImpedanceChecks: () => null,
  getPhysicsAdvSolverOptions: () => ({}),
  buildRuleOverridesPayload: () => ({}),
  envelopeSummaryText: (e) => e?.summary_zh || '',
  splitTargetId: (s) => s?.id || 'split',
  buildFallbackFindings: () => [],
  GLOSSARY: { preview: '' },
  CHECK_TARGET_LABELS: { 'pr-fast': '快速检查' },
  PROGRESS_STAGES: [],
  selectedCheckStages: () => [],
  checkTargetLabel: (t) => t || 'pr-fast',
  currentPcbScene: () => null,
  ThermalStudy: { sync: noop },
  WorkspaceLayout: { syncEdition: noop },
  EpWatermark: { applyToCanvas: noop, stampCanvasTile: noop },
  EpTelemetry: { track: noop, trackPrimaryAction: noop },
  TopologyWorkbench: { markStale() { this._stale = true; }, invalidate() { this._inv = true; } },
});

// Provide minimal renderKpis/updateDirtyUi stubs overridden by real scripts below
for (const name of [
  'iframe/src/js/physics_board.js',
  'iframe/src/js/physics_patching.js',
  'iframe/src/js/physics_heatmap.js',
  'iframe/src/js/physics_inspector.js',
  'iframe/src/js/physics_standard.js',
  'iframe/src/js/physics_tabs.js',
  'iframe/src/js/ws_physics.js',
  'iframe/src/js/vcs_client.js',
  'iframe/src/js/ws_signoff.js',
]) {
  vm.runInContext(fs.readFileSync(name, 'utf8'), ctx, { filename: name });
}
const physicsPanel = vm.runInContext('PhysicsPanel', ctx);
physicsPanel.init();
ctx.updateDirtyUi = () => {
  if (state.boardDirty && !state.txRunning) ctx.markStitchStale('⚠ 画布已变更，当前显示上次规划/覆盖结果；请先同步 PCB 后再重新规划或应用。');
  getEl('dirtyTag').classList.toggle('show', Boolean(state.boardDirty));
  ctx.renderKpis();
};

const analysisAbort = new AbortController();
const scanAbort = new AbortController();
const stitchAbort = new AbortController();
state.analysisRun = { controller: analysisAbort };
state.railScanRun = { controller: scanAbort };
state.stitchRun = { controller: stitchAbort };
let topoStaleCalled = false;
ctx.TopologyWorkbench.markStale = () => { topoStaleCalled = true; };
ctx.TopologyWorkbench.invalidate = () => { throw new Error('TopologyWorkbench.invalidate must not run on markCanvasDirty'); };

// Fire markCanvasDirty
ctx.markCanvasDirty();

// 1. Safety guards active
assert.equal(state.boardDirty, true);
assert.equal(analysisAbort.signal.aborted, true);
assert.equal(scanAbort.signal.aborted, true);
assert.equal(stitchAbort.signal.aborted, true);
assert.equal(state.analysisProgress, null);
assert.equal(state.patchApplyConfirmPending, false);
assert.equal(state.vcs.ciBinding, null);
assert.equal(topoStaleCalled, true);

// 2. Prior results preserved
assert.ok(state.analysis, 'state.analysis must be preserved');
assert.equal(state.analysis.summary.net, '+3V3');
assert.ok(state.railScanReport, 'state.railScanReport must be preserved');
assert.ok(state.railPeakJByNet['geom-1|+3V3'], 'state.railPeakJByNet must be preserved');
assert.ok(state.whatIfResult, 'state.whatIfResult must be preserved');
assert.ok(state.stitchPlan, 'state.stitchPlan must be preserved');
assert.ok(state.stitchReport, 'state.stitchReport must be preserved');
assert.ok(state.vcs.ciReport, 'state.vcs.ciReport must be preserved');
assert.ok(state.vcs.ciEmitters, 'state.vcs.ciEmitters must be preserved');
assert.ok(getEl('stitchStatus').textContent.includes('画布已变更'));
assert.equal(getEl('dirtyTag').classList.contains('show'), true);
assert.equal(getEl('paramStaleTag').hidden, true, 'paramStaleTag must remain strictly for param edits');
assert.equal(getEl('phyKpiStrip').classList.contains('is-param-stale'), true);
assert.ok(getEl('phyKpiCompactSummary').innerHTML.includes('画布已变更（上次结果）'));

// 3. Re-selecting same rail keeps analysis
ctx.selectPhysicsRail('+3V3');
assert.ok(state.analysis);

// 4. Preview actions are blocked while boardDirty
banners.length = 0;
ctx.handleWhatIfPrecheck();
ctx.handleDcViaStudyPreview();
ctx.handleJointSynthesisPreview();
assert.equal(banners.length, 3);
assert.ok(banners.every(([m, l]) => m.includes('画布已变更') && l === 'warn'));

// 5. Physics Overview (Standard verdict + Advanced Overview banner) & Patches & Inspector & Subtitle
ctx.renderRightPane();
assert.ok(getEl('stdVerdict').innerHTML.includes('画布已变更 · 上次结果'), 'Standard verdict must show stale chip');
physicsPanel.setMode('advanced');
ctx.renderRightPane();
assert.ok(getEl('rightBody').innerHTML.includes('画布已变更'), 'Advanced Overview must show stale warning');
assert.ok(getEl('rightBody').innerHTML.includes('当前显示上次计算结果'));
state.activeRightTab = 'patches';
ctx.renderRightPane();
assert.ok(getEl('rightBody').innerHTML.includes('id="btnApplyTransaction" class="btn btn-amber" type="button" disabled'), 'apply button must be disabled when dirty');
ctx.updatePatchSelectionToolbarInPlace();
assert.equal(getEl('btnApplyTransaction').disabled, true);
assert.ok(ctx.Router._ws.physics.getSubtitle(ctx.AppStore.get()).includes('画布已变更（显示上次结果）'));
const insHtml = ctx.Router._ws.physics.renderInspector(null, ctx.AppStore.get());
assert.ok(insHtml.includes('画布已变更（上次结果）'));

// 6. Standard mode verdict keeps verdict and displays stale chip
physicsPanel.setMode('standard');
physicsPanel.beforeResults(getEl('rightBody'));
assert.ok(getEl('stdVerdict').innerHTML.includes('画布已变更 · 上次结果'));

// 7. Signoff keeps report, shows stale strip, switches PrimaryAction, disables export buttons
const soCtx = ctx.AppStore.get();
assert.ok(ctx.Router._ws.signoff.getSubtitle(soCtx).includes('画布已变更（上次结果）'));
assert.equal(ctx.Router._ws.signoff.getPrimaryAction(soCtx).label, '同步并重新签核');
const soPanel = makeEl('wsPanelSignoff');
ctx.Router._ws.signoff.render(soPanel, soCtx);
assert.ok(soPanel.innerHTML.includes('so-stale-strip'));
assert.ok(soPanel.innerHTML.includes('当前显示上次签核结果'));
const slotEl = makeEl('edsWsSecondary');
ctx.Router._ws.signoff.renderSecondaryActions(slotEl);
assert.ok(slotEl.innerHTML.includes('id="btnSoCopyPrMd" role="menuitem" disabled'));
assert.ok(slotEl.innerHTML.includes('id="btnSoDlSarif" role="menuitem" disabled'));
assert.ok(slotEl.innerHTML.includes('id="btnSoDlJunit" role="menuitem" disabled'));

// 8. ThermalStudy stays open with previous result and shows warning when boardDirty becomes true
const thRoot = getEl('thermalStudy');
thRoot.hidden = false;
getEl('railSelect').value = '+3V3';
getEl('edsApp').classList.toggle = noop;
const thCtx = vm.createContext({
  state, $: getEl, console, escapeHtml: (s) => String(s ?? ''),
  boardSceneKey: (t) => 'scene:' + t,
  Router: { current: () => 'physics' },
  scheduleHeatmapRender: noop,
  ThermalCanvas: { create: () => ({ update: noop, setHoverTemp: noop }) },
  ThermalView: () => ({ update: noop, setHoverTemp: noop }),
  createThermalCanvas: () => ({ update: noop, setHoverTemp: noop }),
  ensureBoardScene: async () => ({ layers: [{ name: 'Top' }], outline: [], traces: [] }),
  bridgeRequest: async (_p, _m, body) => body?.catalog
    ? ({ ok: true, board_token: 'tok-1', devices: [{ refdes: 'U1', name: 'MCU', layer: 'Top', power_w: 0.2 }] })
    : ({ ok: true, board_token: 'tok-1', fields: [{}], devices: [{ refdes: 'U1', power_w: 0.2, board_temp_c: 55, junction_temp_c: 60 }] }),
  getActiveBoundaryOverrides: () => ({}),
  getActiveDesignRules: () => ({}),
  EDS: { reading: (v) => String(v), currents: (a) => a.join('/'), frequency: (f) => String(f) },
  showBanner: (m, l) => banners.push([m, l]),
  Bus,
  document: { createElement: (tag) => makeEl(tag), querySelector: () => null, querySelectorAll: () => [], addEventListener: noop },
  AbortController, structuredClone, Map, Set, Number, JSON, Math, Object, Array, Promise,
});
// Save dirty=false to load thermal result cleanly first
state.boardDirty = false;
thRoot.hidden = true;
thRoot.querySelector = (sel) => makeEl(sel);
getEl('thDevice').querySelector = (sel) => makeEl(sel);
getEl('thJoule').checked = false;
getEl('thConvection').value = 'natural';
getEl('thAmbient').value = '25';
getEl('thPitch').value = '0.5';
vm.runInContext(fs.readFileSync('iframe/src/js/physics_thermal.js', 'utf8'), thCtx, { filename: 'physics_thermal.js' });
const thermalApi = vm.runInContext('ThermalStudy', thCtx);
(async () => {
  thermalApi.init();
  await getEl('btnThermal').onclick();
  assert.equal(thRoot.hidden, false);
  state.boardDirty = true;
  Bus.emit('context');
  assert.equal(thRoot.hidden, false, 'ThermalStudy must stay open when boardDirty becomes true');
  assert.ok(getEl('thStatus').textContent.includes('画布已变更'));
  assert.equal(getEl('thSolve').disabled, true);
  // Explicit invalidateSignoff() without keepReport still clears ciReport
  ctx.invalidateSignoff();
  assert.equal(state.vcs.ciReport, null);
  assert.equal(state.vcs.ciEmitters, null);
  console.log('preserve-ok');
})().catch((e) => { console.error(e); process.exitCode = 1; });
""",
        text=True,
        capture_output=True,
        encoding="utf8",
        timeout=20,
    )
    assert result.returncode == 0 and "preserve-ok" in result.stdout, result.stderr

