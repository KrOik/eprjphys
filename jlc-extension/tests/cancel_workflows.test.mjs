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
