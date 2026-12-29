// @vitest-environment node
import assert from 'node:assert/strict';
import { JSDOM } from 'jsdom';
import { test, vi } from 'vitest';
import { boardZip } from './board_zip.mjs';

function foreignBuffer(bytes) {
  const { window } = new JSDOM('', { runScripts: 'outside-only' });
  try {
    return new window.Uint8Array(bytes).buffer;
  } finally {
    window.close();
  }
}

async function loadCanvas(stubs) {
  vi.resetModules();
  vi.stubGlobal('document', stubs.document);
  vi.stubGlobal('window', stubs.window);
  const { state, ...utils } = await import('panel:sync-utils');
  // selectedCheckStages closes over core_state's original object.
  for (const key of Object.keys(state)) delete state[key];
  Object.assign(state, stubs.state);
  for (const [key, value] of Object.entries({ ...utils, ...stubs, state })) vi.stubGlobal(key, value);
  const { mocks, ...api } = await import('panel:sync');
  // Classic scripts share mutable functions. Route overrides targeting the
  // imported group to its lexical bindings and all other stubs to Vitest.
  const ctx = new Proxy(api, {
    get(target, key) {
      if (Object.hasOwn(mocks, key)) return mocks[key];
      return Object.hasOwn(target, key) ? target[key] : globalThis[key];
    },
    set(target, key, value) {
      if (Object.hasOwn(mocks, key)) mocks[key] = value;
      else vi.stubGlobal(key, value);
      return true;
    },
  });
  return ctx;
}

test('canvas sync and DRC', async () => {
  const noop = () => {};
  const host = new Map();
  let doc = 'pcb', file = 0, requests = 0, saved, events = {};
  const identity = () => ({projectUuid: 'project', documentUuid: doc, hasOpenPcb: true});
  const getFile = () => boardZip({'board.epru':file === 2 ? 'board-b' : 'board-a'}, 2020 + file, Boolean(file));
  function register(id, type, callback, once) {
    assert.equal(type, 'all');
    assert.equal(once, false);
    host.set(id, callback);
  }
  const initialState = {boardReadVersion:0, canvasRevision:0, requestGen:0, railSelectionVersion:0,
    activeBusyTasks:0, connected:true, rails:[]};
  const ctx = await loadCanvas({
    state: initialState,
    BUILD_STAMP:'test', CLIENT_ID:'test',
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
  const { state, WorkbenchBridge: wb } = ctx;
  ctx.isConfirmedPatchResult = ctx.eprjphysHotUpdate.isConfirmedPatchResult;
  ctx.renderRailQuickBar=noop;
  ctx.updateRailsTabBadge=noop;
  ctx.invalidateStitchPreview=()=>state.stitchPlan=null;
  ctx.markStitchStale=noop;
  const sync = () => ctx.handleReadCurrentPcb({silent:false,autoAnalyze:false});
  const focus = () => ctx.autoLoadOpenPcbIfReady({onlyOnChange:true});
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
  const foreign = foreignBuffer(getFile());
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
}, 20000);

test('real board sync and restore retry regressions', async () => {
  function realBoard(index) {
    return boardZip({
      'PCB/main.epcb': '{"doc":"real-board"}',
      'project.json': JSON.stringify({name:'主控板',updateTime:1700000000 + index}),
      'THUMBNAIL/preview.png': 'thumb-v' + (index + 1),
    });
  }
  const noop = () => {};

  const banners = [];
  const vcsErrors = [];
  let doc = 'pcb-1', liveSource = 'SRC_B', setSourceOk = false, saveOk = true;
  let exportCount = 0, canvasEventDuringExport = false;
  const initialState = {
    boardReadVersion: 0, canvasRevision: 0, requestGen: 0, railSelectionVersion: 0,
    activeBusyTasks: 0, connected: true, rails: [], boardDirty: false, txRunning: false,
    vcs: { repoRoot: 'repo', boardPath: '主控板.epro2',
      revisionBusy: false, commitBusy: false, editorPending: false },
  };
  const ctx = await loadCanvas({
    state: initialState,
    BUILD_STAMP: 'test', CLIENT_ID: 'test', btoa,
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
            arrayBuffer: async () => realBoard((exportCount - 1) % 2),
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
  const { state, WorkbenchBridge: wb } = ctx;
  ctx.renderRailQuickBar = noop;
  ctx.updateRailsTabBadge = noop;
  // 1. zipMemberIndex ignores THUMBNAIL/ changes between exports of the same real board.
  const sig0 = await ctx.canvasSignature(realBoard(0));
  const sig1 = await ctx.canvasSignature(realBoard(1));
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
  state.boardDirty = true;
  ctx.bridgeRequest = async () => ({ board_token: 'tok-err',
    workspace_error: 'EDITOR_SYNC_PENDING', rails: [] });
  assert.equal(await ctx.ensureFreshBoardSyncedForVcs(), false);
  ctx.bridgeRequest = async () => { throw new Error('HTTP 413 Payload Too Large'); };
  assert.equal(await ctx.ensureFreshBoardSyncedForVcs(), false);
  assert.ok(vcsErrors.some(([m]) => m.includes('413')), 'real sync error must be surfaced');
  ctx.bridgeRequest = origBridge;
  state.workspaceError = '';
  state.boardDirty = false;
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
  const { default: host, helpers } = await import('panel:host-encoding');
  const rawBuf = realBoard(0);
  const foreignBuf = foreignBuffer(rawBuf);
  assert.equal(foreignBuf instanceof ArrayBuffer, false);
  assert.equal(await host.encodeBoard(foreignBuf), rawBuf.toString('base64'));
  assert.equal(helpers.sanitizeHostExportBaseName('主控板:v2.epro2'), '主控板_v2');
}, 20000);

test('handleApplySelectedPatches resolves inner layers, forwards segments, and fails fast without handler', async () => {
  const noop = () => {};
  const MIL_PER_MM = 1 / 0.0254;
  const errors = [];
  const zipBuf = boardZip({ 'board.epru': 'widen-test' }, 2026, false);
  const initialState = {
    boardReadVersion: 0, canvasRevision: 0, requestGen: 0, railSelectionVersion: 0,
    activeBusyTasks: 0, connected: true, rails: [], boardDirty: false, txRunning: false,
    boardToken: 'tok-widen',
    loadedBoardIdentity: { projectUuid: 'proj-1', documentUuid: 'pcb-1', hasOpenPcb: true },
    appliedPatchIds: new Set(), selectedPatchIds: new Set(['p_widen_in1', 'p_move_in2']),
    railRolesByNet: {},
    vcs: {},
  };
  let beginCalls = 0;
  const ctx = await loadCanvas({
    state: initialState,
    MIL_PER_MM,
    BUILD_STAMP: 'test', CLIENT_ID: 'test', btoa,
    window: { addEventListener: noop, sessionStorage: { setItem: noop, getItem: () => null } },
    document: { addEventListener: noop, removeEventListener: noop, querySelectorAll: () => [], createElement: () => ({}) },
    eda: {
      sys_FileManager: { getDocumentFile: async () => zipBuf },
      pcb_Drc: { checkDetailed: async () => [] },
      pcb_Document: { beginCommandGroup: async () => { beginCalls++; return 'g1'; } },
      pcb_PrimitivePour: { rebuildAllCopperRegions: async () => true },
      pcb_PrimitiveLine: { getAll: async () => [], modify: async () => true },
      pcb_PrimitiveVia: { getAll: async () => [] },
    },
    readEdaProjectContext: async () => ({ projectUuid: 'proj-1', documentUuid: 'pcb-1', hasOpenPcb: true }),
    hasEda: () => true,
    canLocateBoardInEda: () => true,
    getValidatedBridgeBase: () => '',
    isLoopbackEndpointUrl: () => false,
    setControlsLocked: noop,
    $: () => ({ value: 'VCC_3V3', appendChild: noop }),
    showBanner: noop,
    showErrorBanner: (e) => errors.push(e && e.message ? e.message : String(e)),
    normalizeError: (e) => ({ message: e && e.message ? e.message : String(e) }),
    getActiveBoundaryOverrides: () => ({}),
    invalidateBoardClientCache: noop,
    VaultSecurity: { clearUpload: noop },
    TopologyWorkbench: { invalidate: noop, markStale: noop },
    AppStore: { refresh: noop, clearSelection: noop },
    Router: { updateBadges: noop, updateToolbar: noop },
    Bus: { emit: noop },
    updateDirtyUi: noop,
    updateCachePill: noop,
    hideCanvasTooltip: noop,
    renderParseWarningsBar: noop,
    renderHeatmap: noop,
    renderLayerTabs: noop,
    renderKpis: noop,
    clearEdaHighlights: noop,
    setParseWarnings: noop,
    renderRightPane: noop,
    scheduleHeatmapRender: noop,
    fmtNum: (n) => String(n),
    formatLinePatchSpec: () => 'spec',
    runPostPatchAutoRecheck: async () => true,
  });
  ctx.state.canvasSignature = await ctx.canvasSignature(zipBuf);

  assert.equal(ctx.resolveLayerId({ layer: 'InnerLayer1' }), 15);
  assert.equal(ctx.resolveLayerId({ layer: 'InnerLayer2' }), 16);

  const selectedPatches = [
    {
      patch_id: 'p_widen_in1',
      kind: 'widen_trace',
      net: 'VCC_3V3',
      layer: 'InnerLayer1',
      segments_mil: [[[0, 0], [100, 0]], [[100, 0], [200, 0]]],
      segments_mm: [[[0, 0], [2.54, 0]]],
      target_width_mm: 0.5,
    },
    {
      patch_id: 'p_move_in2',
      kind: 'move_stitching_via',
      net: 'GND',
      layer: 'InnerLayer2',
      from_mil: [10, 10],
      to_mil: [20, 20],
    },
  ];
  ctx.getSelectedCandidatePatches = () => selectedPatches;

  let capturedReq = null;
  const origHandlers = ctx.eprjphysTaskModule.handlers;
  const origApply = origHandlers['/bridge/eprjphys/apply-patches'];
  origHandlers['/bridge/eprjphys/apply-patches'] = async (req) => {
    capturedReq = req;
    return ctx.eprjphysTaskModule.packEnvelope('eprjphysPatchJson', {
      ok: true,
      committed: true,
      appliedCount: 2,
      beforeErrors: 0,
      afterErrors: 0,
      newErrors: 0,
      results: [
        { index: 0, status: 'applied', kind: 'widen_trace', patchId: 'p_widen_in1' },
        { index: 1, status: 'applied', kind: 'move_stitching_via', patchId: 'p_move_in2' },
      ],
    }, false);
  };
  await ctx.handleApplySelectedPatches();
  assert.ok(capturedReq, 'expected apply-patches handler to be invoked');
  assert.equal(capturedReq.patches[0].layer_id, 15);
  assert.deepEqual(capturedReq.patches[0].segments_mil, selectedPatches[0].segments_mil);
  assert.deepEqual(capturedReq.patches[0].segments_mm, selectedPatches[0].segments_mm);
  assert.equal(capturedReq.patches[1].layer_id, 16);
  assert.equal(beginCalls, 0);

  // Missing apply-patches handler fails fast without invoking any fallback command group.
  delete origHandlers['/bridge/eprjphys/apply-patches'];
  ctx.state.boardDirty = false;
  await ctx.handleApplySelectedPatches();
  origHandlers['/bridge/eprjphys/apply-patches'] = origApply;
  assert.equal(beginCalls, 0);
  assert.ok(errors.some((m) => m.includes('/bridge/eprjphys/apply-patches')));

  // task_runtime resolveLayerId falls back to bundledTaskModule when an older OTA bundle omits it.
  vi.resetModules();
  const runtime = await import('panel:task-runtime');
  const origResolve = runtime.eprjphysTaskModule.resolveLayerId;
  runtime.eprjphysTaskModule.resolveLayerId = () => {
    throw new TypeError('current[key] is not a function');
  };
  try {
    assert.equal(runtime.resolveLayerId({ layer: 'InnerLayer1' }), 15);
    assert.equal(runtime.resolveLayerId({ layer: 'InnerLayer2' }), 16);
  } finally {
    runtime.eprjphysTaskModule.resolveLayerId = origResolve;
  }
});
