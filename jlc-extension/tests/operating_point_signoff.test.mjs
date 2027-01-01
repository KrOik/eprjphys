import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import {
  AppStore as signoffStore,
  EDS as signoffEds,
  Router as signoffRouter,
  buildLoopbackFallbackOrigins,
  captureSignoffBinding,
  clearRecoveredBanner,
  confirmSignoffExport,
  helpers as signoffHelpers,
  invalidateSignoff,
  mocks as signoffMocks,
  normalizeError,
  selectedCheckStages,
  showBanner,
  state as signoffState,
  vcsRunCiPipeline,
  vcsSanitizeError,
} from 'panel:operating-point-signoff';
import {
  applyPhysicsOperatingPoint,
  buildIntentPayloadForSave,
  handleAnalyze,
  handleScanAllRails,
  mocks as analysisMocks,
  state as analysisState,
  syncDeclaredRailTotal,
} from 'panel:operating-point-analysis';
import {
  helpers as reviewHelpers,
  mocks as reviewMocks,
  state as reviewState,
  vcsDiffKey,
} from 'panel:review-bom-branches';

const initialSignoffVcs = structuredClone(signoffState.vcs);
const initialReviewVcs = structuredClone(reviewState.vcs);
const savedSignoffMocks = {
  bridgeRequest: signoffMocks.bridgeRequest,
  showErrorBanner: signoffMocks.showErrorBanner,
  canLocateBoardInEda: signoffMocks.canLocateBoardInEda,
  readEdaProjectContext: signoffMocks.readEdaProjectContext,
  clearEdaHighlights: signoffMocks.clearEdaHighlights,
  invokeHostLocate: signoffMocks.invokeHostLocate,
};
const savedAnalysisApply = analysisMocks.applyAnalysisResult;

function resetSignoffState() {
  for (const key of Object.keys(signoffState.vcs)) delete signoffState.vcs[key];
  Object.assign(signoffState.vcs, structuredClone(initialSignoffVcs));
  signoffStore.selection = null;
  Object.assign(signoffMocks, savedSignoffMocks);
  document.body.innerHTML = '<div id="banner"><div id="bannerBody"></div><div id="bannerActions"></div></div>';
}

function resetReviewState() {
  for (const key of Object.keys(reviewState.vcs)) delete reviewState.vcs[key];
  Object.assign(reviewState.vcs, structuredClone(initialReviewVcs));
  reviewMocks.vcsDiffResultKey = null;
}

beforeEach(() => {
  resetSignoffState();
  resetReviewState();
  analysisMocks.applyAnalysisResult = savedAnalysisApply;
  vi.stubGlobal('renderHeatmap', () => {});
  vi.stubGlobal('scheduleHeatmapRender', () => {});
  vi.stubGlobal('PerformanceGuard', {
    confirmBeforeSolve: async () => ({ allowed: true }),
    applyPayload: b => b,
    beginPerfTask: () => () => {},
    mergeRequestOptions: o => o,
  });
});

afterEach(() => {
  Object.assign(signoffMocks, savedSignoffMocks);
  analysisMocks.applyAnalysisResult = savedAnalysisApply;
  reviewMocks.vcsDiffResultKey = null;
});

describe('operating point, CI signoff, and review swap', () => {
  test('IPv4 stays on IPv4, timeout/abort/busy/5xx do not imply refused connection', () => {
    expect([...buildLoopbackFallbackOrigins('http://127.0.0.1:49620')]).toEqual([]);
    expect([...buildLoopbackFallbackOrigins('http://[::1]:49620')]).toEqual(['http://127.0.0.1:49620']);

    const refused = Object.assign(new Error('ECONNREFUSED'), { code: 'ECONNREFUSED' });
    expect(normalizeError(refused).code).toBe('CONNECTION_FAILED');

    for (const [err, code] of [
      [{ name: 'AbortError' }, 'CANCELLED'],
      [{ name: 'TimeoutError' }, 'TIMEOUT'],
      [{ httpStatus: 503 }, 'ENGINE_BUSY'],
      [{ httpStatus: 500 }, 'SERVER_ERROR'],
      [{ httpStatus: 504 }, 'TIMEOUT'],
      [{}, 'TRANSPORT_ERROR'],
    ]) {
      expect(normalizeError(vcsSanitizeError(Object.assign(new Error('Failed to fetch'), err))).code).toBe(code);
    }

    const bar = document.getElementById('banner');
    for (const reason of ['board-sync', 'editor-sync']) {
      showBanner('同步待恢复', 'warn', { recovery: reason });
      clearRecoveredBanner('engine');
      expect(bar.classList.contains('show')).toBe(true);
      clearRecoveredBanner(reason);
      expect(bar.classList.contains('show')).toBe(false);
      showBanner('项目规则警告', 'warn');
      clearRecoveredBanner(reason);
      expect(bar.classList.contains('show')).toBe(true);
    }
  });

  test('CI keeps last report on timeout, retries only polling, unlocks before ledger refresh', async () => {
    vi.stubGlobal('setTimeout', fn => (fn(), 1));
    const v = signoffState.vcs;
    const old = { status: 'pass' };
    Object.assign(v, {
      boardPath: 'a.epcb2',
      repoRoot: 'root',
      initialized: true,
      ciTarget: 'tapeout-signoff',
      ciReport: old,
      ciEmitters: { old: true },
    });
    v.ciBinding = captureSignoffBinding();

    const timeout = Object.assign(new Error('请求超时'), { name: 'TimeoutError' });
    const errors = [];
    signoffMocks.showErrorBanner = err => errors.push(err.name);
    signoffMocks.bridgeRequest = async () => { throw timeout; };

    await vcsRunCiPipeline();
    expect(errors).toEqual(['TimeoutError']);
    expect(v.ciReport).toBe(old);
    expect(v.ciEmitters.old).toBe(true);
    expect(await confirmSignoffExport()).toBe(true);

    let polls = 0;
    let posts = 0;
    signoffMocks.bridgeRequest = async (url, method, _body, options) => {
      if (!String(url).includes('/ci')) return new Promise(() => {});
      if (method === 'POST') {
        expect(options.timeoutMs).toBeGreaterThanOrEqual(900000);
        posts++;
        return { job_id: 'j', status: 'running' };
      }
      if (++polls === 1) throw timeout;
      return {
        status: 'done',
        progress: { percent: 100, state: 'done' },
        report: { status: 'pass' },
        emitters: { pr_comment_md: 'new' },
      };
    };

    await vcsRunCiPipeline();
    expect(posts).toBe(1);
    expect(polls).toBe(2);
    expect(v.ciBusy).toBe(false);
    expect(v.ciProgress).toBeNull();
    expect(v.ciJobId).toBeNull();
    expect(v.ciEmitters.pr_comment_md).toBe('new');
    expect(await confirmSignoffExport()).toBe(true);
  });

  test('profile timeout preserves the old binding, S3 completion enables exports only for its own report', async () => {
    vi.stubGlobal('setTimeout', fn => (fn(), 1));
    const v = signoffState.vcs;
    const ws = signoffHelpers.registry.get('signoff');
    const tools = document.createElement('div');
    const old = { target: 'pr-fast', status: 'pass' };
    Object.assign(v, { boardPath: 'a.epcb2', ciReport: old, ciEmitters: { pr_comment_md: 'old' } });
    v.ciBinding = captureSignoffBinding();

    const choose = value => {
      ws.renderSecondaryActions(tools);
      const select = tools.querySelector('#soTargetSelect');
      select.value = value;
      select.dispatchEvent(new Event('change'));
    };
    const canExport = () => {
      ws.renderSecondaryActions(tools);
      return !tools.querySelector('#btnSoCopyPrMd').disabled;
    };

    choose('physics-full');
    expect(canExport()).toBe(false);

    signoffMocks.showErrorBanner = () => {};
    signoffMocks.bridgeRequest = async () => { throw Object.assign(new Error('超时'), { name: 'TimeoutError' }); };
    await vcsRunCiPipeline();
    expect(v.ciReport).toBe(old);
    expect(await confirmSignoffExport()).toBe(false);

    choose('pr-fast');
    expect(canExport()).toBe(true);
    expect(await confirmSignoffExport()).toBe(true);

    choose('physics-full');
    let submitted;
    signoffMocks.bridgeRequest = async (url, method, data) => {
      if (!String(url).includes('/ci')) return new Promise(() => {});
      if (method === 'POST') {
        submitted = data.target;
        return { job_id: 's3', status: 'running', progress: { percent: 100, state: 'done' } };
      }
      expect(canExport()).toBe(false);
      expect(ws.getPrimaryAction().busyLabel).toMatch(/整理预检报告/);
      return { status: 'done', report: { target: submitted, status: 'pass' }, emitters: { pr_comment_md: 'new' } };
    };

    await vcsRunCiPipeline();
    expect(submitted).toBe('physics-full');
    expect(v.ciProgress).toBeNull();
    expect(v.ciEmitters.pr_comment_md).toBe('new');
    expect(canExport()).toBe(true);
    expect(ws.getPrimaryAction().label).toBe('导出预检报告');
    expect(await confirmSignoffExport()).toBe(true);
  });

  test('late response and finally cannot alter the next CI run', async () => {
    const v = signoffState.vcs;
    Object.assign(v, { boardPath: 'a.epcb2', ciTarget: 'physics-full' });
    const pending = [];
    signoffMocks.bridgeRequest = () => new Promise(resolve => pending.push(resolve));

    const first = vcsRunCiPipeline();
    await new Promise(setImmediate);
    invalidateSignoff();
    const second = vcsRunCiPipeline();
    await new Promise(setImmediate);

    expect(pending).toHaveLength(2);
    pending[0]({ report: { status: 'fail' } });
    await first;
    expect(v.ciBusy).toBe(true);
    expect(v.ciReport).toBeNull();

    pending[1]({ report: { status: 'pass' } });
    await second;
    expect(v.ciBusy).toBe(false);
    expect(v.ciReport.status).toBe('pass');
  });

  test('toolbar total scales loads, applies to scan and review, and separates current and ambient cache keys', async () => {
    document.body.innerHTML +=
      '<input id="inputCurrent">' +
      '<input id="inputVoltage" value="3.3">' +
      '<input id="phyAdvAmbientTempC" value="55">' +
      '<input id="railSelect" value="$2N3742">' +
      '<input id="dxSelect" value="0.5">' +
      '<input type="checkbox" checked id="chkCoupled">' +
      '<div id="railHint"></div>';

    const net = '$2N3742';
    const rail = { net, source_refs: ['R20'], load_refs: ['Q1'], max_current_a: 1, sink_currents: { Q1: 1.5 } };
    Object.assign(analysisState, {
      boardToken: 'b',
      rails: [rail],
      intentData: { rails: [rail], ambient_temp_c: 25 },
      railRolesByNet: {},
      intentSource: 'memory',
      railScanReport: null,
      railScanRunning: false,
      analysisCache: new Map(),
    });

    const current = document.getElementById('inputCurrent');
    syncDeclaredRailTotal(net, rail);
    expect(current.value).toBe('1.5');
    current.value = '2.0';
    current.dataset.userEdited = 'true';
    syncDeclaredRailTotal(net, rail);

    vi.stubGlobal('AppStore', {
      refresh() {},
      getRuleSpec() { return null; },
      select(item) { this.selection = item; },
      patchAnalysis(patch) { Object.assign(analysisState, patch); },
      patchBoard(patch) { Object.assign(analysisState, patch); },
    });
    vi.stubGlobal('buildRuleOverridesPayload', () => ({ ambient_temp_c: 25 }));
    const payloads = [];
    const runner = {
      async run({ payload, onDone }) {
        payloads.push(payload);
        onDone({ summary: { net, current_a: payload.current_a }, rails: [] }, { fromDirect: true });
      },
      paint() {},
    };
    vi.stubGlobal('ProgressiveRunner', runner);
    for (const name of [
      'showAnalysisProgress', 'switchRightTab', 'renderRailScanProgress',
      'updateRailsTabBadge', 'renderRightPane', 'withInspectorScroll',
      'renderKpis', 'showBanner', 'showErrorBanner', 'scheduleHeatmapRender',
    ]) {
      vi.stubGlobal(name, () => {});
    }
    vi.stubGlobal('EngineController', { syncComputeHud() {} });

    const origins = [];
    analysisMocks.applyAnalysisResult = (_data, origin) => origins.push(origin);

    await handleAnalyze();
    await handleAnalyze();
    expect(origins).toEqual(['computed', 'client']);
    expect(current.value).toBe('2.0');
    expect(payloads[0].current_a).toBe(2);
    expect(payloads[0].sink_currents.Q1).toBe(2);

    await handleScanAllRails();
    const review = {};
    applyPhysicsOperatingPoint(review);
    for (const req of [payloads[1], review]) {
      expect(req.ambient_temp_c).toBe(55);
      expect(req.intent.rails[0].sink_currents.Q1).toBe(2);
      expect(req.intent.rails[0].max_current_a).toBe(2);
      expect(req.intent.ambient_temp_c).toBe(55);
    }
    expect(rail.sink_currents.Q1).toBe(1.5);

    const scan = analysisState.railScanReport;
    const origRun = runner.run;
    runner.run = async () => { throw Object.assign(new Error('超时'), { name: 'TimeoutError' }); };
    await handleScanAllRails();
    expect(analysisState.railScanReport).toBe(scan);
    expect(analysisState.railScanRunning).toBe(false);
    runner.run = origRun;

    analysisState.railRolesByNet[net] = [
      { refdes: 'R20', role: 'source' },
      { refdes: 'Q1', role: 'sink', current_a: '1.5' },
    ];
    const saved = buildIntentPayloadForSave().rails[0];
    expect(saved.sink_currents.Q1).toBe(2);
    expect(saved.max_current_a).toBe(2);
    expect(rail.sink_currents.Q1).toBe(1.5);

    current.value = '1.5';
    await handleAnalyze();
    document.getElementById('phyAdvAmbientTempC').value = '25';
    await handleAnalyze();
    expect(origins).toEqual(['computed', 'client', 'computed', 'computed']);
  });

  test('profile change rerenders guide, S4 counts active findings only, locate also selects', async () => {
    const ws = signoffHelpers.registry.get('signoff');
    const panel = document.createElement('div');
    const tools = document.createElement('div');
    const ctx = { board: {}, revision: {} };
    const v = signoffState.vcs;

    vi.spyOn(signoffRouter, 'refreshActive').mockImplementation(() => ws.render(panel, ctx));
    vi.spyOn(signoffEds, 'StageCard').mockImplementation(d => d.stage_id + '=' + d.findings_count);

    ws.renderSecondaryActions(tools);
    const sel = tools.querySelector('#soTargetSelect');
    sel.value = 'physics-full';
    sel.dispatchEvent(new Event('change'));
    expect(panel.textContent).toMatch(/流水线说明 · 物理检查/);
    expect(panel.textContent).toMatch(/物理求解/);
    expect([...selectedCheckStages()]).toEqual(['semantic_diff', 'physics', 'constraints']);

    const id = 'S4:constraints';
    const f = { stage: id, rule_id: 'CLEARANCE', severity: 'error', net: 'VCC', x_mm: 12, y_mm: 3 };
    v.ciReport = {
      target: v.ciTarget,
      stages: [{ id, name: 'constraints', executed: true, status: 'fail', finding_count: 384 }],
      findings: Array(366).fill(f),
      waived_findings: Array(18).fill({ ...f, waived_by: {} }),
      status: 'fail',
      signoff: { level: 'fail', blocking_count: 384 },
    };

    signoffMocks.canLocateBoardInEda = () => true;
    const calls = [];
    const zoom = [];
    vi.stubGlobal('eda', {
      dmt_EditorControl: {
        zoomToRegion: async (...box) => {
          zoom.push(box);
          return true;
        },
      },
    });
    signoffMocks.readEdaProjectContext = async () => ({});
    signoffMocks.clearEdaHighlights = async () => {};
    signoffMocks.invokeHostLocate = async item => {
      calls.push(item);
      return { ok: true, selectedCount: 1 };
    };
    signoffMocks.showErrorBanner = err => { throw err; };

    ws.render(panel, ctx);
    expect(panel.querySelector('.so-findings-controls').textContent).toMatch(/项目规则校验（366）/);
    expect(panel.textContent).toMatch(/已豁免（18）/);
    expect(panel.textContent).toMatch(/S4:constraints=366/);
    expect(ws.getBadge().text).toBe('366');

    const btn = panel.querySelectorAll('.so-locate-btn')[3];
    btn.click();
    expect(signoffStore.selection.id).toBe(btn.dataset.fid);
    await new Promise(resolve => setImmediate(resolve));
    expect(calls).toHaveLength(1);
    expect(calls[0].kind).toBe('signoff_finding');
    expect(calls[0].x_mm).toBe(12);
    expect(calls[0].y_mm).toBe(3);
    expect(zoom).toHaveLength(1);
    expect(zoom[0][0] < zoom[0][1] && zoom[0][2] > zoom[0][3]).toBe(true);
  });

  test('swap keeps the canvas while re-running in reverse and restores refs on failure', async () => {
    const v = reviewState.vcs;
    const old = { summary: { total_changes: 1 } };
    Object.assign(v, {
      repoRoot: 'repo',
      boardPath: 'board',
      headCommit: { commit_id: 'abc' },
      diffBaseRef: 'HEAD',
      diffHeadRef: '__WORKDIR__',
      diffData: old,
    });
    reviewMocks.vcsDiffResultKey = vcsDiffKey();

    const panel = document.createElement('div');
    panel.innerHTML =
      '<button id="wsRevSwap"></button><div id="wsRevBaseSelList"></div><div id="wsRevHeadSelList"></div>';
    reviewHelpers.bindPair(panel, { resolve: x => x });

    let finish;
    vi.stubGlobal('showBanner', () => {});
    vi.stubGlobal('showErrorBanner', () => {});
    vi.stubGlobal('bridgeRequest', (_url, _method, body) => {
      expect(body.base_path).toBe('board');
      expect(body.head_ref).toBe('HEAD');
      return new Promise(resolve => { finish = resolve; });
    });

    const swap = panel.querySelector('button').onclick;
    const first = swap();
    await new Promise(setImmediate);
    expect(v.diffData).toBe(old);
    expect(v.diffBusy).toBe(true);

    const result = { summary: { total_changes: 2 } };
    finish(result);
    await first;
    expect(v.diffData).toBe(result);

    vi.stubGlobal('bridgeRequest', async () => { throw new Error('timeout'); });
    await swap();
    expect(v.diffData).toBe(result);
    expect(v.diffBaseRef).toBe('__WORKDIR__');
    expect(v.diffHeadRef).toBe('HEAD');
  });
});
