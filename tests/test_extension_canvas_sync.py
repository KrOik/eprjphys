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
  TopologyWorkbench:{invalidate:noop}, AppStore:{refresh:noop,clearSelection:noop},
  updateDirtyUi:()=>{if(state.boardDirty)state.stitchPlan=null},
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
  assert.equal(state.analysis,null);
  assert.equal(state.stitchPlan,null);
  assert.equal(state.whatIfResult,null);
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
  assert.equal(state.vcs.ciReport,null);
  assert.equal(state.vcs.ciEmitters,null);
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
  assert.equal(state.vcs.ciReport,null);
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
  assert.equal(state.vcs.ciReport,null);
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
  assert.equal(state.vcs.ciReport,null);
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
