// @vitest-environment node
import assert from 'node:assert/strict';
import { test, vi } from 'vitest';
import { boardZip } from './board_zip.mjs';

async function loadSyncHarness(overrides = {}) {
  vi.resetModules();
  const noop = () => {};
  let sessionSaved = null;
  const docObj = overrides.document || {
    addEventListener: noop,
    removeEventListener: noop,
    createElement: () => ({}),
  };
  const winObj = overrides.window || {
    addEventListener: noop,
    sessionStorage: {
      setItem: (_k, v) => { sessionSaved = v; },
      getItem: () => sessionSaved,
    },
    localStorage: {
      getItem: () => null,
      setItem: noop,
      removeItem: noop,
    },
  };
  vi.stubGlobal('document', docObj);
  vi.stubGlobal('window', winObj);
  const { state, ...utils } = await import('panel:sync-utils');
  for (const key of Object.keys(state)) delete state[key];
  Object.assign(state, {
    boardReadVersion: 0,
    canvasRevision: 0,
    requestGen: 0,
    railSelectionVersion: 0,
    activeBusyTasks: 0,
    connected: true,
    rails: [],
    boardDirty: false,
    txRunning: false,
    requireManualBoardRead: false,
    workspaceError: '',
    lastUpload: null,
    lastVerifiedCanvasExport: null,
    vcs: {
      repoRoot: 'repo',
      boardPath: 'main.epro2',
      ciTarget: 'pr-fast',
      revisionBusy: false,
      commitBusy: false,
      editorPending: false,
    },
    ...(overrides.state || {}),
  });

  const counters = {
    getDocumentFile: 0,
    fileOrBlobToBase64: 0,
    inspectRequests: 0,
    sealUpload: 0,
    clearHighlights: 0,
    ciRunRequests: 0,
  };

  let currentBoardBytes = boardZip({
    'PCB/main.epcb': '{"doc":"board-v1"}',
    'project.json': JSON.stringify({ name: 'MainBoard', updateTime: 1700000000 }),
    'THUMBNAIL/preview.png': 'thumb-1',
  });
  let currentIdentity = {
    projectUuid: 'proj-1',
    documentUuid: 'pcb-1',
    boardName: 'MainBoard',
    projectName: 'ProjA',
    hasOpenPcb: true,
  };

  const origFileOrBlobToBase64 = utils.fileOrBlobToBase64;
  const wrappedFileOrBlobToBase64 = async (input) => {
    counters.fileOrBlobToBase64++;
    return origFileOrBlobToBase64(input);
  };

  let inspectSeq = 0;
  const stubs = {
    ...utils,
    fileOrBlobToBase64: wrappedFileOrBlobToBase64,
    state,
    BUILD_STAMP: 'test',
    CLIENT_ID: 'test',
    btoa,
    window: winObj,
    document: docObj,
    eda: {
      sys_FileManager: {
        getDocumentFile: async () => {
          counters.getDocumentFile++;
          return {
            name: 'MainBoard.epro2',
            arrayBuffer: async () => currentBoardBytes,
          };
        },
      },
      pcb_Drc: {
        checkDetailed: async () => [],
      },
    },
    readEdaProjectContext: async () => ({ ...currentIdentity }),
    hasEda: () => true,
    getValidatedBridgeBase: () => 'http://127.0.0.1:49620',
    isLoopbackEndpointUrl: () => true,
    VaultSecurity: {
      sealUpload: async (_payload, valid) => {
        counters.sealUpload++;
        return valid();
      },
      clearUpload: () => { state.lastUpload = null; },
    },
    bridgeRequest: async (path, _method, body) => {
      if (path === '/api/v1/inspect') {
        counters.inspectRequests++;
        return {
          board_token: 'tok-' + (++inspectSeq),
          filename: body.filename || 'MainBoard.epro2',
          rails: [],
        };
      }
      if (path === '/api/v1/ci/run') {
        counters.ciRunRequests++;
        return {
          status: 'done',
          report: { status: 'pass', board_token: body.board_token },
          emitters: { pr_comment_md: 'ok' },
        };
      }
      return { ok: true };
    },
    $: () => ({ appendChild: noop, value: '' }),
    showBanner: noop,
    showErrorBanner: (e) => { throw e; },
    TopologyWorkbench: { invalidate: noop, markStale: noop },
    AppStore: { refresh: noop, clearSelection: noop },
    Router: { updateBadges: noop, updateToolbar: noop },
    Bus: { emit: noop },
    PerformanceGuard: {
      confirmBeforeSolve: async () => ({ allowed: true }),
      beginPerfTask: () => noop,
      applyPayload: (p) => p,
      mergeRequestOptions: (o) => o,
    },
    checkTargetLabel: () => '快速检查',
    setInterval,
    clearInterval,
    updateDirtyUi: noop,
    hideCanvasTooltip: noop,
    renderParseWarningsBar: noop,
    updateCachePill: noop,
    updateRailsTabBadge: noop,
    renderHeatmap: noop,
    renderRightPane: noop,
    renderLayerTabs: noop,
    renderKpis: noop,
    clearEdaHighlights: async () => { counters.clearHighlights++; },
    setParseWarnings: noop,
    ...(overrides.stubs || {}),
  };

  for (const [key, value] of Object.entries(stubs)) vi.stubGlobal(key, value);
  const { mocks, ...api } = await import('panel:sync');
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
  ctx.renderRailQuickBar = noop;
  ctx.updateRailsTabBadge = noop;
  ctx.notifyVcsUpdated = noop;
  ctx.vcsShowErrorBanner = noop;

  return {
    ctx,
    state,
    counters,
    resetCounters() {
      for (const key of Object.keys(counters)) counters[key] = 0;
    },
    setBoardBytes(bytes) {
      currentBoardBytes = bytes;
    },
    setIdentity(id) {
      currentIdentity = { ...currentIdentity, ...id };
    },
    getSessionSaved: () => sessionSaved,
    setSessionSaved: (val) => { sessionSaved = val; },
  };
}

test('ensureFreshBoardSyncedForVcs short-circuits unchanged board and re-uploads on single-byte change', async () => {
  const h = await loadSyncHarness();
  const { ctx, state, counters } = h;

  // Initial sync populates boardToken and canvasSignature.
  const initial = await ctx.handleReadCurrentPcb({ auto: true, silent: true, autoAnalyze: false });
  assert.equal(initial.board_token, 'tok-1');
  assert.equal(counters.getDocumentFile, 1);
  assert.equal(counters.fileOrBlobToBase64, 1);
  assert.equal(counters.inspectRequests, 1);
  assert.equal(counters.sealUpload, 1);

  // Set analysis and signoff state that must not be invalidated on short-circuit.
  state.analysis = { summary: { net: 'VCC' } };
  state.vcs.ciBinding = ctx.captureSignoffBinding();
  state.vcs.ciReport = { status: 'pass' };

  // Unchanged board (even with a regenerated thumbnail) must short-circuit.
  h.setBoardBytes(boardZip({
    'PCB/main.epcb': '{"doc":"board-v1"}',
    'project.json': JSON.stringify({ name: 'MainBoard', updateTime: 1700000999 }),
    'THUMBNAIL/preview.png': 'thumb-2',
  }));
  h.resetCounters();

  assert.equal(await ctx.ensureFreshBoardSyncedForVcs(), true);
  assert.equal(counters.getDocumentFile, 1, 'must still export once to verify canvasSignature');
  assert.equal(counters.fileOrBlobToBase64, 0, 'must skip base64 encoding when signature matches');
  assert.equal(counters.inspectRequests, 0, 'must skip /api/v1/inspect when signature matches');
  assert.equal(counters.sealUpload, 0, 'must skip VaultSecurity.sealUpload when signature matches');
  assert.equal(counters.clearHighlights, 0, 'must not clear EDA highlights on short-circuit');
  assert.equal(state.boardToken, 'tok-1');
  assert.equal(state.analysis.summary.net, 'VCC');
  assert.equal(state.vcs.ciReport.status, 'pass');
  assert.ok(state.vcs.ciBinding);

  // Direct handleReadCurrentPcb returns { board_token, reused: true }.
  h.resetCounters();
  const direct = await ctx.handleReadCurrentPcb({
    auto: true, silent: true, keepAnalysis: true, keepGen: true, autoAnalyze: false,
  });
  assert.equal(direct.board_token, 'tok-1');
  assert.equal(direct.reused, true);
  assert.equal(counters.inspectRequests, 0);

  // Modifying a single byte in the PCB member must mismatch canvasSignature and run full upload.
  h.setBoardBytes(boardZip({
    'PCB/main.epcb': '{"doc":"board-v2"}',
    'project.json': JSON.stringify({ name: 'MainBoard', updateTime: 1700000999 }),
    'THUMBNAIL/preview.png': 'thumb-2',
  }));
  h.resetCounters();

  assert.equal(await ctx.ensureFreshBoardSyncedForVcs(), true);
  assert.equal(counters.getDocumentFile, 1);
  assert.equal(counters.fileOrBlobToBase64, 1, 'single-byte edit must trigger base64 encoding');
  assert.equal(counters.inspectRequests, 1, 'single-byte edit must trigger /api/v1/inspect');
  assert.equal(counters.sealUpload, 1, 'single-byte edit must trigger VaultSecurity.sealUpload');
  assert.equal(state.boardToken, 'tok-2');
});

test('short-circuit guardrails: forceRefresh, boardDirty, binding, requireManualBoardRead, and switched canvas never short-circuit', async () => {
  const h = await loadSyncHarness();
  const { ctx, state, counters } = h;

  await ctx.handleReadCurrentPcb({ auto: true, silent: true, autoAnalyze: false });
  assert.equal(state.boardToken, 'tok-1');

  // 1. forceRefresh: true
  h.resetCounters();
  const forced = await ctx.handleReadCurrentPcb({
    auto: true, silent: true, keepAnalysis: true, forceRefresh: true, autoAnalyze: false,
  });
  assert.equal(forced.reused, undefined);
  assert.equal(counters.inspectRequests, 1);

  // 2. state.boardDirty: true
  h.resetCounters();
  state.boardDirty = true;
  assert.equal(await ctx.ensureFreshBoardSyncedForVcs(), true);
  assert.equal(counters.inspectRequests, 1);
  assert.equal(state.boardDirty, false);

  // 3. o.binding set (restore transaction)
  h.resetCounters();
  const bound = await ctx.handleReadCurrentPcb({
    auto: true,
    silent: true,
    keepAnalysis: true,
    autoAnalyze: false,
    binding: { document_uuid: 'pcb-1', project_uuid: 'proj-1', transaction_id: 'tx-1' },
  });
  assert.equal(bound.reused, undefined);
  assert.equal(counters.inspectRequests, 1);

  // 4. state.requireManualBoardRead: true
  h.resetCounters();
  state.requireManualBoardRead = true;
  assert.equal(await ctx.ensureFreshBoardSyncedForVcs(), false);
  assert.equal(counters.getDocumentFile, 0);
  const manual = await ctx.handleReadCurrentPcb({ silent: true, keepAnalysis: true, autoAnalyze: false });
  assert.equal(manual.reused, undefined);
  assert.equal(counters.inspectRequests, 1);
  assert.equal(state.requireManualBoardRead, false);

  // 5. sameCanvas === false (switched documentUuid)
  h.resetCounters();
  h.setIdentity({ documentUuid: 'pcb-2' });
  assert.equal(await ctx.ensureFreshBoardSyncedForVcs(), true);
  assert.equal(counters.inspectRequests, 1);
});

test('vcsRunCiPipeline skips second getDocumentFile when unchanged, and re-exports or rejects when canvas changes', async () => {
  const h = await loadSyncHarness();
  const { ctx, state, counters } = h;

  // Sync board once first.
  await ctx.handleReadCurrentPcb({ auto: true, silent: true, autoAnalyze: false });
  assert.equal(state.boardToken, 'tok-1');

  // Case A: canvasRevision unchanged between ensureFreshBoardSyncedForVcs and verifyCanvasBeforeWrite.
  h.resetCounters();
  const report1 = await ctx.vcsRunCiPipeline();
  assert.equal(report1.report.status, 'pass');
  assert.equal(counters.getDocumentFile, 1, 'signoff should export only once when canvasRevision is unchanged');
  assert.equal(counters.inspectRequests, 0, 'unchanged board should also short-circuit /api/v1/inspect');
  assert.equal(counters.ciRunRequests, 1);

  // Case B: canvasRevision increments during collectHostDrcForSignoff -> triggers second getDocumentFile export.
  h.resetCounters();
  ctx.eda.pcb_Drc.checkDetailed = async () => {
    state.canvasRevision += 1;
    return [];
  };
  const report2 = await ctx.vcsRunCiPipeline();
  assert.equal(report2.report.status, 'pass');
  assert.equal(counters.getDocumentFile, 2, 'canvasRevision change must force verifyCanvasBeforeWrite to re-export');
  assert.equal(counters.ciRunRequests, 1);

  // Case C: boardDirty flips to true during collectHostDrcForSignoff -> rejects without submitting CI job.
  h.resetCounters();
  ctx.eda.pcb_Drc.checkDetailed = async () => {
    state.boardDirty = true;
    return [];
  };
  const report3 = await ctx.vcsRunCiPipeline();
  assert.equal(report3, null);
  assert.equal(counters.ciRunRequests, 0, 'dirty board must not submit /api/v1/ci/run');
});

test('cold startup restore miss hands off exported buffer once and discards handoff on concurrent edit', async () => {
  const h = await loadSyncHarness();
  const { ctx, state, counters } = h;

  const oldBytes = boardZip({
    'PCB/main.epcb': '{"doc":"old-session"}',
    'project.json': JSON.stringify({ name: 'MainBoard', updateTime: 1700000000 }),
  });
  const newBytes = boardZip({
    'PCB/main.epcb': '{"doc":"edited-while-closed"}',
    'project.json': JSON.stringify({ name: 'MainBoard', updateTime: 1700000100 }),
  });
  const oldSig = await ctx.canvasSignature(oldBytes);

  const uploadedBodies = [];
  ctx.bridgeRequest = async (path, _method, body) => {
    if (path.startsWith('/api/v1/session/restore')) {
      return {
        found: true,
        document_uuid: 'pcb-1',
        project_uuid: 'proj-1',
        inspect: { board_token: 'tok-cached', filename: 'MainBoard.epro2', rails: [] },
      };
    }
    if (path === '/api/v1/inspect') {
      counters.inspectRequests++;
      uploadedBodies.push(body);
      return { board_token: 'tok-fresh-' + counters.inspectRequests, filename: body.filename, rails: [] };
    }
    return { ok: true };
  };

  h.setSessionSaved(JSON.stringify({
    boardToken: 'tok-cached',
    canvasSignature: oldSig,
    origin: 'http://127.0.0.1:49620',
    documentUuid: 'pcb-1',
    projectUuid: 'proj-1',
  }));
  h.setBoardBytes(newBytes);

  // Case A: Cold startup restore miss hands off preExported buffer -> exactly 1 getDocumentFile export.
  h.resetCounters();
  const restoreCtx = {};
  assert.equal(await ctx.restoreCachedSession(restoreCtx), false);
  assert.ok(restoreCtx.preExported, 'restoreCachedSession must provide preExported snapshot on mismatch');
  assert.equal(counters.getDocumentFile, 1);

  const loaded = await ctx.autoLoadOpenPcbIfReady({
    auto: true,
    silent: true,
    autoAnalyze: false,
    preExported: restoreCtx.preExported,
  });
  assert.equal(loaded.board_token, 'tok-fresh-1');
  assert.equal(counters.getDocumentFile, 1, 'restore miss + autoLoad must call getDocumentFile only once');
  assert.equal(counters.inspectRequests, 1);
  assert.equal(uploadedBodies[0].content_base64, newBytes.toString('base64'));

  // Case B: Concurrent canvas edit between restoreCachedSession and autoLoadOpenPcbIfReady invalidates handoff.
  state.boardToken = null;
  state.canvasSignature = null;
  h.setSessionSaved(JSON.stringify({
    boardToken: 'tok-cached',
    canvasSignature: oldSig,
    origin: 'http://127.0.0.1:49620',
    documentUuid: 'pcb-1',
    projectUuid: 'proj-1',
  }));
  h.resetCounters();
  const restoreCtx2 = {};
  assert.equal(await ctx.restoreCachedSession(restoreCtx2), false);
  assert.equal(counters.getDocumentFile, 1);
  assert.ok(restoreCtx2.preExported);

  // Simulate concurrent canvas edit before consumption.
  state.canvasRevision += 1;
  const newerBytes = boardZip({
    'PCB/main.epcb': '{"doc":"edited-during-startup"}',
    'project.json': JSON.stringify({ name: 'MainBoard', updateTime: 1700000200 }),
  });
  h.setBoardBytes(newerBytes);

  const reloaded = await ctx.autoLoadOpenPcbIfReady({
    auto: true,
    silent: true,
    autoAnalyze: false,
    preExported: restoreCtx2.preExported,
  });
  assert.equal(reloaded.board_token, 'tok-fresh-1');
  assert.equal(counters.getDocumentFile, 2, 'concurrent canvasRevision edit must discard handoff and re-export');
  assert.equal(uploadedBodies.at(-1).content_base64, newerBytes.toString('base64'));
});

test('downstream BOARD_TOKEN_NOT_FOUND marks board dirty and falls back to full /api/v1/inspect upload', async () => {
  vi.resetModules();
  const noop = () => {};
  vi.stubGlobal('document', { addEventListener: noop, removeEventListener: noop });
  vi.stubGlobal('window', {
    addEventListener: noop,
    sessionStorage: { getItem: () => null, setItem: noop },
    localStorage: { getItem: () => null, setItem: noop, removeItem: noop },
  });
  const api = await import('panel:bridge');
  const { state } = api;
  state.connected = true;
  state.boardToken = 'tok-reused-before-restart';
  state.boardDirty = false;
  state.requireManualBoardRead = false;
  state.lastUpload = null; // e.g., restored session without sealed upload in memory

  let dirtyCalls = 0;
  let fallbackInspectCalls = 0;
  vi.stubGlobal('hasEda', () => true);
  vi.stubGlobal('markCanvasDirty', () => {
    dirtyCalls++;
    state.boardDirty = true;
  });
  vi.stubGlobal('handleReadCurrentPcb', async (opts) => {
    fallbackInspectCalls++;
    assert.equal(opts.forceRefresh, true);
    state.boardToken = 'tok-after-restart';
    state.boardDirty = false;
    return { board_token: 'tok-after-restart' };
  });

  let diffAttempts = 0;
  vi.stubGlobal('fetch', undefined);
  vi.stubGlobal('eda', {
    sys_ClientUrl: {
      request: async (url, _method, rawBody) => {
        const parsed = rawBody ? JSON.parse(rawBody) : {};
        if (url.endsWith('/api/v1/vcs/diff')) {
          diffAttempts++;
          if (diffAttempts === 1) {
            assert.equal(parsed.board_token, 'tok-reused-before-restart');
            return {
              ok: false,
              status: 404,
              text: async () => JSON.stringify({
                ok: false,
                error_code: 'BOARD_TOKEN_NOT_FOUND',
                error: 'Expired board_token',
              }),
            };
          }
          assert.equal(parsed.board_token, 'tok-after-restart');
          return {
            ok: true,
            status: 200,
            text: async () => JSON.stringify({ ok: true, summary: { total_changes: 0 } }),
          };
        }
        throw new Error('Unexpected URL: ' + url);
      },
    },
  });

  const diffRes = await api.bridgeRequest('/api/v1/vcs/diff', 'POST', {
    repo_root: 'repo',
    board_token: 'tok-reused-before-restart',
  });
  assert.equal(diffRes.ok, true);
  assert.equal(dirtyCalls, 1, 'must mark board dirty before fallback inspect');
  assert.equal(fallbackInspectCalls, 1, 'must fall back to full /api/v1/inspect via handleReadCurrentPcb');
  assert.equal(diffAttempts, 2, 'must retry downstream request with fresh board_token');
});
