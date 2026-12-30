// @vitest-environment jsdom
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { afterEach, test, vi } from 'vitest';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

async function loadSyncCtx(stubs = {}) {
  vi.resetModules();
  const { state, ...utils } = await import('panel:sync-utils');
  const defaults = {
    hasEda: () => false,
    Bus: { emit: () => {} },
    AppStore: { selection: null, select() {} },
    showBanner: () => {},
    showErrorBanner: () => {},
    vcsShowErrorBanner: () => {},
    notifyVcsUpdated: () => {},
    ensureFreshBoardSyncedForVcs: async () => true,
    verifyCanvasBeforeWrite: async () => true,
    checkTargetLabel: (t) => String(t || 'pr-fast'),
    PerformanceGuard: {
      confirmBeforeSolve: async () => ({ allowed: true, timeoutMs: 60000 }),
      evaluateRequest: async () => ({ allowed: true, timeoutMs: 60000 }),
      beginPerfTask: () => () => {},
      applyPayload: (p) => p,
      mergeRequestOptions: (o) => o,
    },
    bridgeRequest: async () => ({ ok: true }),
    selectedCheckStages: () => ['integrity', 'physics'],
  };
  const merged = { ...defaults, ...stubs };
  for (const [key, value] of Object.entries({ ...utils, ...merged, state })) {
    vi.stubGlobal(key, value);
  }
  const { mocks, ...api } = await import('panel:sync');
  for (const key of Object.keys(mocks)) {
    if (Object.hasOwn(merged, key)) mocks[key] = merged[key];
  }
  return { ...api, state, mocks };
}

test('bridgeRequest attaches X-Request-Id and posts /api/v1/jobs/cancel on abort for collision and diff', async () => {
  for (const endpoint of ['/api/v1/gate/collision', '/api/v1/vcs/diff']) {
    vi.resetModules();
    const calls = [];
    const fetchMock = (url, init = {}) => {
      calls.push({ url: String(url), method: init.method, headers: init.headers || {}, body: init.body });
      if (String(url).endsWith('/api/v1/jobs/cancel')) {
        return Promise.resolve({
          ok: true,
          status: 200,
          headers: { get: () => 'application/json' },
          text: () => Promise.resolve(JSON.stringify({ ok: true, matched: true })),
        });
      }
      return new Promise((_resolve, reject) => {
        if (init.signal) {
          init.signal.addEventListener('abort', () => {
            reject(Object.assign(new Error('Aborted'), { name: 'AbortError' }));
          }, { once: true });
        }
      });
    };
    vi.stubGlobal('fetch', fetchMock);
    window.fetch = fetchMock;
    vi.stubGlobal('eda', undefined);
    const bridge = await import('panel:bridge');
    bridge.state.bridgeUrl = 'http://127.0.0.1:18181';
    bridge.state.connected = true;

    const controller = new AbortController();
    const pending = bridge.bridgeRequest(endpoint, 'POST', { test: true }, { signal: controller.signal });
    await new Promise((r) => setTimeout(r, 15));
    controller.abort();
    await assert.rejects(pending, (err) => err && (err.cancelled === true || err.name === 'AbortError'));
    await new Promise((r) => setTimeout(r, 15));

    const req = calls.find((c) => c.url.endsWith(endpoint));
    assert.ok(req, `expected request to ${endpoint}`);
    assert.match(String(req.headers['X-Request-Id'] || ''), /^solve-/);

    const cancelCall = calls.find((c) => c.url.endsWith('/api/v1/jobs/cancel'));
    assert.ok(cancelCall, `expected /api/v1/jobs/cancel for ${endpoint}`);
    assert.deepEqual(JSON.parse(cancelCall.body), { request_id: req.headers['X-Request-Id'] });
  }
});

test('vcsCancelCiPipeline posts job_id to /api/v1/jobs/cancel, unlocks state, keeps prior report, and emits no error', async () => {
  const calls = [];
  const banners = [];
  const errorBanners = [];
  const busEvents = [];
  const priorReport = { target: 'pr-fast', status: 'pass', stages: [], findings: [] };

  const ctx = await loadSyncCtx({
    Bus: { emit: (name, payload) => busEvents.push({ name, payload }) },
    showBanner: (msg, level) => banners.push({ msg, level }),
    vcsShowErrorBanner: (err, msg) => errorBanners.push({ err, msg }),
    bridgeRequest: (path, method, body, opts) => {
      calls.push({ path, method, body, hasSignal: Boolean(opts && opts.signal) });
      if (path === '/api/v1/ci/run') {
        return Promise.resolve({
          ok: true,
          job_id: 'ci_cancel_test_1',
          status: 'running',
          progress: { state: 'running', percent: 10, stages: [] },
        });
      }
      if (path.startsWith('/api/v1/ci/progress')) {
        return new Promise((_resolve, reject) => {
          opts?.signal?.addEventListener('abort', () => {
            reject(Object.assign(new Error('已取消'), { name: 'AbortError', cancelled: true }));
          }, { once: true });
        });
      }
      if (path === '/api/v1/jobs/cancel') {
        return Promise.resolve({ ok: true, id: body.job_id });
      }
      return Promise.resolve({ ok: true });
    },
  });

  ctx.state.boardToken = 'tok-1';
  ctx.state.boardDirty = false;
  ctx.state.vcs.ciTarget = 'pr-fast';
  ctx.state.vcs.boardPath = '/tmp/board.epro2';
  ctx.state.vcs.ciReport = priorReport;

  const runPromise = ctx.vcsRunCiPipeline({ target: 'pr-fast' });
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(ctx.state.vcs.ciBusy, true);
  assert.equal(ctx.state.vcs.ciJobId, 'ci_cancel_test_1');

  const didCancel = await ctx.vcsCancelCiPipeline();
  assert.equal(didCancel, true);
  assert.equal(ctx.state.vcs.ciBusy, false);
  assert.equal(ctx.state.vcs.ciJobId, null);
  assert.strictEqual(ctx.state.vcs.ciReport, priorReport);

  const result = await runPromise;
  assert.equal(result, null);
  assert.equal(errorBanners.length, 0);
  assert.ok(calls.some((c) => c.path === '/api/v1/jobs/cancel' && c.body?.job_id === 'ci_cancel_test_1'));
  assert.ok(banners.some((b) => b.level === 'info' && b.msg.includes('取消')));
  assert.ok(busEvents.some((e) => e.name === 'vcs:updated'));
});

test('vcsRunCiPipeline handles status === cancelled from poll loop cleanly without error banner', async () => {
  const errorBanners = [];
  const banners = [];
  const priorReport = { target: 'pr-fast', status: 'pass', stages: [], findings: [] };

  const ctx = await loadSyncCtx({
    showBanner: (msg, level) => banners.push({ msg, level }),
    vcsShowErrorBanner: (err, msg) => errorBanners.push({ err, msg }),
    selectedCheckStages: () => ['integrity'],
    bridgeRequest: (path) => {
      if (path === '/api/v1/ci/run') {
        return Promise.resolve({
          ok: true,
          job_id: 'ci_server_cancelled',
          status: 'running',
          progress: { state: 'running', percent: 25, stages: [] },
        });
      }
      if (path.startsWith('/api/v1/ci/progress')) {
        return Promise.resolve({
          ok: true,
          job_id: 'ci_server_cancelled',
          status: 'cancelled',
          progress: { state: 'cancelled', percent: 25, stages: [] },
        });
      }
      return Promise.resolve({ ok: true });
    },
  });

  ctx.state.boardToken = 'tok-1';
  ctx.state.vcs.ciTarget = 'pr-fast';
  ctx.state.vcs.boardPath = '/tmp/board.epro2';
  ctx.state.vcs.ciReport = priorReport;

  const result = await ctx.vcsRunCiPipeline({ target: 'pr-fast' });
  assert.equal(result, null);
  assert.equal(ctx.state.vcs.ciBusy, false);
  assert.strictEqual(ctx.state.vcs.ciReport, priorReport);
  assert.equal(errorBanners.length, 0);
  assert.ok(banners.some((b) => b.level === 'info' && b.msg.includes('取消')));
});

test('vcsCancelDiff aborts in-flight vcsRunDiff AbortController, clears diffBusy, and ignores AbortError', async () => {
  const banners = [];
  const errorBanners = [];
  const vcsEvents = [];
  let capturedSignal = null;

  const ctx = await loadSyncCtx({
    showBanner: (msg, level) => banners.push({ msg, level }),
    vcsShowErrorBanner: (err, msg) => errorBanners.push({ err, msg }),
    notifyVcsUpdated: (reason) => vcsEvents.push(reason),
    bridgeRequest: (path, _method, _body, opts) => {
      if (path === '/api/v1/vcs/diff') {
        capturedSignal = opts?.signal || null;
        return new Promise((_resolve, reject) => {
          capturedSignal?.addEventListener('abort', () => {
            reject(Object.assign(new Error('已取消'), { name: 'AbortError', cancelled: true }));
          }, { once: true });
        });
      }
      return Promise.resolve({ ok: true });
    },
  });

  ctx.state.vcs.repoRoot = '/tmp/repo';
  ctx.state.vcs.diffBaseRef = 'rev-a';
  ctx.state.vcs.diffHeadRef = 'rev-b';

  const diffPromise = ctx.vcsRunDiff({ baseRef: 'rev-a', headRef: 'rev-b' });
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(ctx.state.vcs.diffBusy, true);
  assert.ok(capturedSignal, 'expected AbortSignal passed to /api/v1/vcs/diff');
  assert.equal(capturedSignal.aborted, false);

  const cancelled = ctx.vcsCancelDiff();
  assert.equal(cancelled, true);
  assert.equal(capturedSignal.aborted, true);
  assert.equal(ctx.state.vcs.diffBusy, false);

  const result = await diffPromise;
  assert.equal(result, null);
  assert.equal(errorBanners.length, 0);
  assert.ok(vcsEvents.includes('diff-cancelled'));
  assert.ok(banners.some((b) => b.level === 'info' && b.msg.includes('取消')));
});

test('WsSignoff3d renders ProgressiveRunner progress bar with Cancel button and aborts cleanly without error', async () => {
  const progSrc = readFileSync(path.resolve(process.cwd(), 'iframe/src/js/progressive_runner.js'), 'utf8');
  const mod3dSrc = readFileSync(path.resolve(process.cwd(), 'iframe/src/js/ws_signoff_3d.js'), 'utf8');
  const escapeHtml = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const ProgressiveRunner = new Function('escapeHtml', `${progSrc}\nreturn ProgressiveRunner;`)(escapeHtml);
  const WsSignoff3d = new Function(`${mod3dSrc}\nreturn WsSignoff3d;`)();

  const banners = [];
  const errorBanners = [];
  const telemetry = [];
  let capturedSignal = null;
  const host = document.createElement('div');
  document.body.appendChild(host);

  const ui = {
    collision3dBusy: false,
    collision3dResult: null,
    collision3dError: null,
    collision3dStrict: false,
    collision3dFilter: 'all',
    collision3dCollapsed: false,
  };
  const deps = {
    state: { boardToken: 'tok-3d', vcs: {} },
    ui,
    AppStore: { selection: null, select() {} },
    EDS: { VerdictBadge: () => '' },
    Router: {
      updateToolbar() {},
      refreshActive() {
        host.innerHTML = WsSignoff3d.renderCollision3DSection(deps);
        WsSignoff3d.bindCollision3DEvents(host, deps);
      },
    },
    ProgressiveRunner,
    EpTelemetry: { track: (name, props, meta) => telemetry.push({ name, props, meta }) },
    showBanner: (msg, level) => banners.push({ msg, level }),
    showErrorBanner: (err, msg) => errorBanners.push({ err, msg }),
    hasEda: () => false,
    escapeHtml,
    edsNum: (v) => (v != null && Number.isFinite(Number(v)) ? Number(v) : null),
    bridgeRequest: (_path, _method, _body, opts) => {
      capturedSignal = opts?.signal || null;
      return new Promise((_resolve, reject) => {
        capturedSignal?.addEventListener('abort', () => {
          reject(Object.assign(new Error('已取消'), { name: 'AbortError', cancelled: true }));
        }, { once: true });
      });
    },
  };

  const runPromise = WsSignoff3d.runCollision3DCheck(deps);
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(ui.collision3dBusy, true);
  assert.ok(capturedSignal);

  const cancelBtn = host.querySelector('[data-prog-cancel]');
  assert.ok(cancelBtn, 'expected ProgressiveRunner cancel button in 3D collision section');
  cancelBtn.focus();
  assert.equal(document.activeElement, cancelBtn);

  cancelBtn.click();
  await runPromise;

  assert.equal(capturedSignal.aborted, true);
  assert.equal(ui.collision3dBusy, false);
  assert.equal(ui.collision3dError, null);
  assert.equal(errorBanners.length, 0);
  assert.ok(!telemetry.some((t) => t.meta?.status === 'error'));
  assert.ok(banners.some((b) => b.level === 'info' && b.msg.includes('取消')));
  host.remove();
});

test('vcsCancelCiPipeline during pending POST /api/v1/ci/run unlocks immediately and cancels late job_id', async () => {
  const calls = [];
  const banners = [];
  const errorBanners = [];
  const priorReport = { target: 'pr-fast', status: 'pass', stages: [], findings: [] };
  let resolveInit = null;

  const ctx = await loadSyncCtx({
    showBanner: (msg, level) => banners.push({ msg, level }),
    vcsShowErrorBanner: (err, msg) => errorBanners.push({ err, msg }),
    bridgeRequest: (reqPath, method, body) => {
      calls.push({ path: reqPath, method, body });
      if (reqPath === '/api/v1/ci/run') {
        return new Promise((resolve) => {
          resolveInit = resolve;
        });
      }
      if (reqPath === '/api/v1/jobs/cancel') {
        return Promise.resolve({ ok: true, id: body.job_id });
      }
      return Promise.resolve({ ok: true });
    },
  });

  ctx.state.boardToken = 'tok-startup';
  ctx.state.boardDirty = false;
  ctx.state.vcs.ciTarget = 'pr-fast';
  ctx.state.vcs.boardPath = '/tmp/board.epro2';
  ctx.state.vcs.ciReport = priorReport;

  const runPromise = ctx.vcsRunCiPipeline({ target: 'pr-fast' });
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(ctx.state.vcs.ciBusy, true);
  assert.equal(ctx.state.vcs.ciJobId, null);
  assert.equal(typeof resolveInit, 'function');

  // Cancel before POST /api/v1/ci/run resolves
  const didCancel = await ctx.vcsCancelCiPipeline();
  assert.equal(didCancel, true);
  assert.equal(ctx.state.vcs.ciBusy, false);
  assert.equal(ctx.state.vcs.ciJobId, null);
  assert.strictEqual(ctx.state.vcs.ciReport, priorReport);

  // runPromise must settle immediately without waiting for POST /api/v1/ci/run
  const result = await runPromise;
  assert.equal(result, null);
  assert.equal(errorBanners.length, 0);
  assert.ok(banners.some((b) => b.level === 'info' && b.msg.includes('取消')));

  // Now simulate the backend returning a job_id after the user already cancelled
  resolveInit({
    ok: true,
    job_id: 'ci_late_start_99',
    status: 'running',
    progress: { state: 'running', percent: 5, stages: [] },
  });
  await new Promise((r) => setTimeout(r, 20));

  const cancelCall = calls.find((c) => c.path === '/api/v1/jobs/cancel');
  assert.ok(cancelCall, 'expected late /api/v1/jobs/cancel call for orphaned job_id');
  assert.equal(cancelCall.body?.job_id, 'ci_late_start_99');
  assert.equal(ctx.state.vcs.ciBusy, false);
  assert.equal(errorBanners.length, 0);
});

test('WsSignoffDfm keeps ProgressiveRunner cancel bar visible during expandAllGateRows and loadGatePage and aborts cleanly', async () => {
  const progSrc = readFileSync(path.resolve(process.cwd(), 'iframe/src/js/progressive_runner.js'), 'utf8');
  const dfmSrc = readFileSync(path.resolve(process.cwd(), 'iframe/src/js/ws_signoff_dfm.js'), 'utf8');
  const escapeHtml = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const ProgressiveRunner = new Function('escapeHtml', `${progSrc}\nreturn ProgressiveRunner;`)(escapeHtml);
  const WsSignoffDfm = new Function(`${dfmSrc}\nreturn WsSignoffDfm;`)();

  const host = document.createElement('div');
  document.body.appendChild(host);

  let capturedExpandSignal = null;
  let capturedPageSignal = null;
  const pageResult = {
    ok: true,
    passed: false,
    page_id: 'pg-dfm-1',
    page_size: 2,
    summary: { errors: 1, warnings: 3 },
    findings: [
      { code: 'D002', severity: 'error', message: 'Trace width 0.1mm', net: 'VCC', x_mm: 1, y_mm: 2 },
      { code: 'D003', severity: 'warn', message: 'Edge clearance 0.2mm', net: 'GND', x_mm: 3, y_mm: 4 },
    ],
    findings_slice: { total: 4, offset: 0, limit: 2, returned: 2, truncated: true },
  };

  const deps = {
    state: { boardToken: 'tok-dfm', vcs: {} },
    ui: { gateResultsCollapsed: false },
    AppStore: { selection: null, select() {} },
    EDS: {},
    ProgressiveRunner: Object.assign({}, ProgressiveRunner, {
      run: async () => pageResult,
    }),
    PerformanceGuard: {
      confirmBeforeSolve: async () => ({ allowed: true, timeoutMs: 60000 }),
      beginPerfTask: () => () => {},
      applyPayload: (p) => p,
    },
    showBanner: () => {},
    escapeHtml,
    edsNum: (v) => (v != null && Number.isFinite(Number(v)) ? Number(v) : null),
    formatLayerDisplay: (l) => String(l || ''),
    ensureFreshBoardSyncedForVcs: async () => true,
    bridgeRequest: (reqPath, _method, _body, opts) => {
      if (reqPath === '/api/v1/gate/dfm') {
        capturedExpandSignal = opts?.signal || null;
        return new Promise((_resolve, reject) => {
          capturedExpandSignal?.addEventListener('abort', () => {
            reject(Object.assign(new Error('已取消'), { name: 'AbortError', cancelled: true }));
          }, { once: true });
        });
      }
      if (reqPath === '/api/v1/results/page') {
        capturedPageSignal = opts?.signal || null;
        return new Promise((_resolve, reject) => {
          capturedPageSignal?.addEventListener('abort', () => {
            reject(Object.assign(new Error('已取消'), { name: 'AbortError', cancelled: true }));
          }, { once: true });
        });
      }
      return Promise.resolve({ ok: true });
    },
  };

  host.innerHTML = WsSignoffDfm.renderGeometryGates(deps);
  WsSignoffDfm.bindGeometryGates(host, deps);

  // Run initial paged DFM gate
  await WsSignoffDfm.runGeometryGate('dfm', deps);
  const runButtons = () => Array.from(host.querySelectorAll('[data-gate-run]'));
  assert.ok(runButtons().length >= 2);
  assert.ok(runButtons().every((b) => !b.disabled));

  // 1. Trigger expandAllGateRows via button click and cancel via ProgressiveRunner bar
  const expandBtn = host.querySelector('[data-gate-expand-all]');
  assert.ok(expandBtn, 'expected expand-all button');
  expandBtn.click();
  await new Promise((r) => setTimeout(r, 15));

  assert.ok(capturedExpandSignal, 'expected AbortSignal for expandAllGateRows');
  assert.equal(capturedExpandSignal.aborted, false);
  assert.ok(runButtons().every((b) => b.disabled), 'expected [data-gate-run] buttons disabled while expanding');

  const bar = host.querySelector('[data-gate-bar]');
  assert.equal(bar.style.display, '');
  const cancelExpandBtn = bar.querySelector('[data-prog-cancel]');
  assert.ok(cancelExpandBtn, 'expected visible ProgressiveRunner cancel button during expandAllGateRows');
  assert.ok(bar.textContent.includes('正在加载全部检查项'));

  cancelExpandBtn.click();
  await new Promise((r) => setTimeout(r, 15));

  assert.equal(capturedExpandSignal.aborted, true);
  assert.ok(runButtons().every((b) => !b.disabled), 'expected [data-gate-run] buttons re-enabled after cancel');
  assert.equal(bar.style.display, 'none');

  // 2. Trigger loadGatePage via pagination button click and cancel via ProgressiveRunner bar
  const nextPageBtn = host.querySelector('[data-gate-next]');
  assert.ok(nextPageBtn, 'expected next-page button');
  nextPageBtn.click();
  await new Promise((r) => setTimeout(r, 15));

  assert.ok(capturedPageSignal, 'expected AbortSignal for loadGatePage');
  assert.equal(capturedPageSignal.aborted, false);
  assert.ok(runButtons().every((b) => b.disabled), 'expected [data-gate-run] buttons disabled while loading page');

  const cancelPageBtn = bar.querySelector('[data-prog-cancel]');
  assert.ok(cancelPageBtn, 'expected visible ProgressiveRunner cancel button during loadGatePage');
  assert.ok(bar.textContent.includes('正在读取结果页'));

  cancelPageBtn.click();
  await new Promise((r) => setTimeout(r, 15));

  assert.equal(capturedPageSignal.aborted, true);
  assert.ok(runButtons().every((b) => !b.disabled), 'expected [data-gate-run] buttons re-enabled after page cancel');
  assert.equal(bar.style.display, 'none');
  host.remove();
});
