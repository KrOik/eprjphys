import { readFileSync } from 'node:fs';
import { describe, expect, test, vi } from 'vitest';

const readJs = (name) => readFileSync(new URL('../iframe/src/js/' + name, import.meta.url), 'utf8');

function escapeHtml(s) {
  return String(s ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function loadComponents() {
  const src = readJs('components.js');
  const fn = new Function(
    'escapeHtml', 'document', 'window', 'localStorage', 'requestAnimationFrame', 'cancelAnimationFrame',
    src + '\nreturn EDS;'
  );
  return fn(escapeHtml, document, window, localStorage, (cb) => setTimeout(cb, 0), clearTimeout);
}

function loadSignoff3d() {
  const src = readJs('ws_signoff_3d.js');
  return new Function(src + '\nreturn WsSignoff3d;')();
}

function loadSignoffDfm() {
  const src = readJs('ws_signoff_dfm.js');
  return new Function(src + '\nreturn WsSignoffDfm;')();
}

describe('EDS.ErrorState component', () => {
  test('renders normalized Chinese title, message, hints, collapsed tech details, escaped HTML, and recovery actions', () => {
    const EDS = loadComponents();
    const html = EDS.ErrorState(
      {
        title: '引擎未连接 <script>alert(1)</script>',
        message: '请启动服务，或在设置中检查引擎地址。',
        hints: ['启动命令：eprjphys serve', '检查 <b>防火墙</b>'],
        detail: 'TypeError: Failed to fetch <img onerror=1>',
        code: 'CONNECTION_FAILED',
        level: 'warn',
      },
      {
        compact: true,
        actions: [
          { id: 'btnRetry', label: '重试', primary: true, dataAction: 'retry' },
          { label: '检查引擎状态', dataAction: 'engine' },
        ],
      },
    );
    const wrap = document.createElement('div');
    wrap.innerHTML = html;
    const card = wrap.querySelector('.eds-error-state');
    expect(card).not.toBeNull();
    expect(card.classList.contains('lvl-warn')).toBe(true);
    expect(card.classList.contains('is-compact')).toBe(true);
    expect(card.getAttribute('role')).toBe('alert');
    expect(card.querySelector('script')).toBeNull();
    expect(card.querySelector('.eds-error-title').textContent).toContain('引擎未连接 <script>alert(1)</script>');
    expect(card.querySelector('.eds-error-msg').textContent).toBe('请启动服务，或在设置中检查引擎地址。');
    expect(card.querySelectorAll('.eds-error-hints li')).toHaveLength(2);
    const details = card.querySelector('details.eds-tech-details');
    expect(details).not.toBeNull();
    expect(details.open).toBe(false);
    expect(details.textContent).toContain('CONNECTION_FAILED');
    expect(details.textContent).toContain('TypeError: Failed to fetch');
    const btns = card.querySelectorAll('.eds-error-actions button');
    expect(btns).toHaveLength(2);
    expect(btns[0].id).toBe('btnRetry');
    expect(btns[0].classList.contains('btn-primary')).toBe(true);
    expect(btns[0].dataset.errorAction).toBe('retry');
    expect(btns[1].dataset.errorAction).toBe('engine');
  });
});

describe('ws_signoff_3d normalized error and inline retry', () => {
  test('stores normalized error, renders EDS.ErrorState with retry button, and re-runs check on click', async () => {
    const EDS = loadComponents();
    const mod = loadSignoff3d();
    const normalizeError = vi.fn((err, ctx) => ({
      title: ctx,
      message: '请求未收到有效响应，请重试。',
      hints: ['确认求解器引擎正在运行'],
      detail: String(err.message || err),
      code: 'CONNECTION_FAILED',
      level: 'warn',
    }));
    const bridgeRequest = vi.fn()
      .mockRejectedValueOnce(new Error('ECONNREFUSED 127.0.0.1:49620'))
      .mockResolvedValueOnce({ ok: true, face_count: 12, solids_count: 2, covered_components: 2, findings: [], verdict_status: 'pass' });

    const deps = {
      state: { boardToken: 'tok-1', vcs: {} },
      ui: {},
      EDS,
      Router: { updateToolbar: vi.fn(), refreshActive: vi.fn() },
      escapeHtml,
      edsNum: (v) => (v != null && v !== '' && typeof v !== 'boolean' && Number.isFinite(Number(v)) ? Number(v) : null),
      normalizeError,
      bridgeRequest,
      showBanner: vi.fn(),
      showErrorBanner: vi.fn(),
      hasEda: () => false,
    };

    await mod.runCollision3DCheck(deps);
    expect(normalizeError).toHaveBeenCalledTimes(1);
    expect(deps.ui.collision3dError).toMatchObject({
      title: '3D 实体干涉核验失败',
      code: 'CONNECTION_FAILED',
      detail: 'ECONNREFUSED 127.0.0.1:49620',
    });

    const panel = document.createElement('div');
    panel.innerHTML = mod.renderCollision3DSection(deps);
    expect(panel.querySelector('.eds-error-state')).not.toBeNull();
    expect(panel.querySelector('details.eds-tech-details')?.open).toBe(false);
    expect(panel.querySelector('.eds-error-msg')?.textContent).toBe('请求未收到有效响应，请重试。');
    expect(panel.querySelector('[data-error-action="engine"]')).not.toBeNull();

    mod.bindCollision3DEvents(panel, deps);
    const retryBtn = panel.querySelector('#btnSoCollision3dRetry');
    expect(retryBtn).not.toBeNull();
    retryBtn.click();
    await vi.waitFor(() => expect(bridgeRequest).toHaveBeenCalledTimes(2));
    expect(deps.ui.collision3dError).toBeNull();
    expect(deps.ui.collision3dResult).not.toBeNull();
  });

  test('aborted 3D collision check leaves no stale error card', async () => {
    const EDS = loadComponents();
    const mod = loadSignoff3d();
    const abortErr = Object.assign(new Error('Aborted'), { name: 'AbortError' });
    const deps = {
      state: { boardToken: 'tok-abort', vcs: {} },
      ui: {},
      EDS,
      Router: { updateToolbar: vi.fn(), refreshActive: vi.fn() },
      escapeHtml,
      normalizeError: vi.fn(),
      bridgeRequest: vi.fn().mockRejectedValueOnce(abortErr),
      showBanner: vi.fn(),
      showErrorBanner: vi.fn(),
      hasEda: () => false,
    };

    await mod.runCollision3DCheck(deps);
    expect(deps.ui.collision3dError).toBeNull();
    expect(mod.renderCollision3DSection(deps)).toBe('');
  });
});

describe('ws_signoff_dfm normalized errors and contextual retry', () => {
  test('renders EDS.ErrorState on runGeometryGate failure and retries the failed gate', async () => {
    const EDS = loadComponents();
    const mod = loadSignoffDfm();
    const normalizeError = vi.fn((err, ctx) => ({
      title: ctx,
      message: '后端计算异常，请重试。',
      hints: [],
      detail: String(err.message || err),
      code: 'SERVER_ERROR',
      level: 'err',
    }));
    const run = vi.fn()
      .mockRejectedValueOnce(new Error('HTTP 500 internal traceback'))
      .mockResolvedValueOnce({
        passed: true,
        findings: [{ code: 'D001', severity: 'warning', message: 'test' }],
        page_id: 'pg-1',
        page_size: 1,
        findings_slice: { total: 2, offset: 0, limit: 1, returned: 1, truncated: true },
      });
    const bridgeRequest = vi.fn()
      .mockRejectedValueOnce(new Error('page timeout'))
      .mockResolvedValueOnce({ page_id: 'pg-1', index: 1, items: [{ code: 'D002', severity: 'warning', message: 'page2' }] })
      .mockRejectedValueOnce(new Error('expand timeout'))
      .mockResolvedValueOnce({ findings: [{ code: 'D001', severity: 'warning' }, { code: 'D002', severity: 'warning' }] });

    const deps = {
      state: { boardToken: 'tok-dfm', vcs: {} },
      ui: { gateResultsCollapsed: false },
      AppStore: { getRuleSpec: () => null, select: vi.fn() },
      EDS,
      ProgressiveRunner: { run, paint: vi.fn() },
      bridgeRequest,
      normalizeError,
      escapeHtml,
      edsNum: (v) => (Number.isFinite(Number(v)) ? Number(v) : null),
      formatLayerDisplay: String,
    };

    const panel = document.createElement('div');
    document.body.appendChild(panel);
    panel.innerHTML = mod.renderGeometryGates(deps);
    mod.bindGeometryGates(panel, deps);

    // 1. Trigger DFM gate -> fails with normalized ErrorState
    panel.querySelector('[data-gate-run="dfm"]').click();
    await vi.waitFor(() => expect(panel.querySelector('[data-gate-status] .eds-error-state')).not.toBeNull());
    expect(panel.querySelector('[data-gate-status] .eds-error-msg').textContent).toBe('后端计算异常，请重试。');
    expect(panel.querySelector('[data-gate-status] details.eds-tech-details').open).toBe(false);

    // Click retry -> succeeds
    panel.querySelector('[data-gate-status] [data-error-action="gate-retry"]').click();
    await vi.waitFor(() => expect(run).toHaveBeenCalledTimes(2));
    expect(panel.querySelector('[data-gate-status] .eds-error-state')).toBeNull();

    // 2. Trigger loadGatePage -> fails -> retry succeeds
    panel.querySelector('[data-gate-next]').click();
    await vi.waitFor(() => expect(panel.querySelector('[data-gate-status] .eds-error-state')).not.toBeNull());
    expect(panel.querySelector('[data-gate-status] [data-error-action="gate-retry"]').textContent).toContain('第 2 页');
    panel.querySelector('[data-gate-status] [data-error-action="gate-retry"]').click();
    await vi.waitFor(() => expect(bridgeRequest).toHaveBeenCalledTimes(2));
    expect(panel.querySelector('[data-gate-status] .eds-error-state')).toBeNull();

    // 3. Trigger expandAllGateRows -> fails -> retry succeeds
    panel.querySelector('[data-gate-expand-all]').click();
    await vi.waitFor(() => expect(panel.querySelector('[data-gate-status] .eds-error-state')).not.toBeNull());
    expect(panel.querySelector('[data-gate-status] [data-error-action="gate-retry"]').textContent).toContain('展开全部');
    panel.querySelector('[data-gate-status] [data-error-action="gate-retry"]').click();
    await vi.waitFor(() => expect(bridgeRequest).toHaveBeenCalledTimes(4));
    expect(panel.querySelector('[data-gate-status] .eds-error-state')).toBeNull();
    panel.remove();
  });

  test('cancelled geometry gate leaves no error card', async () => {
    const EDS = loadComponents();
    const mod = loadSignoffDfm();
    const deps = {
      state: { boardToken: 'tok-dfm-cancel', vcs: {} },
      ui: {},
      AppStore: { getRuleSpec: () => null, select: vi.fn() },
      EDS,
      ProgressiveRunner: {
        run: vi.fn().mockRejectedValueOnce(Object.assign(new Error('cancelled'), { cancelled: true })),
        paint: vi.fn(),
      },
      bridgeRequest: vi.fn(),
      normalizeError: vi.fn(),
      escapeHtml,
      edsNum: Number,
      formatLayerDisplay: String,
    };
    const panel = document.createElement('div');
    document.body.appendChild(panel);
    panel.innerHTML = mod.renderGeometryGates(deps);
    mod.bindGeometryGates(panel, deps);
    panel.querySelector('[data-gate-run="padcheck"]').click();
    await vi.waitFor(() => expect(panel.querySelector('[data-gate-status]').textContent).toContain('已取消'));
    expect(panel.querySelector('[data-gate-status] .eds-error-state')).toBeNull();
    panel.remove();
  });
});

describe('Review diffError persistence and invalidation', () => {
  test('vcsRunDiff persists normalized diffError and vcsSyncDiffState clears stale error on pair/board change', async () => {
    const vcsSrc = readJs('vcs_client.js');
    const state = {
      bridgeGeneration: 1,
      boardToken: 'tok-a',
      boardDirty: false,
      workspaceError: null,
      loadedBoardIdentity: { projectUuid: 'proj-1' },
      loadedDocumentUuid: 'doc-1',
      vcs: {
        repoRoot: '/tmp/repo',
        boardPath: '/tmp/repo/board.epcb2',
        projectKey: 'proj-1',
        branch: 'main',
        headCommit: { commit_id: 'c1' },
        branches: [{ name: 'main', commit_id: 'c1' }],
        tags: [],
        diffBaseRef: 'HEAD',
        diffHeadRef: '__WORKDIR__',
        diffData: null,
        diffError: null,
        diffErrorKey: null,
        diffBusy: false,
        diffExportBusy: false,
        moveToleranceMm: 0.05,
        boardStatus: { source_sha256: 'sha-1' },
      },
    };
    const bridgeRequest = vi.fn().mockRejectedValueOnce(Object.assign(new Error('ECONNREFUSED'), { code: 'CONNECTION_FAILED' }));
    const normalizeError = vi.fn((err, ctx) => ({
      title: '引擎未连接',
      message: '请启动服务，或在设置中检查引擎地址。',
      hints: ['确认引擎正在运行'],
      detail: String(err.message || err),
      code: 'CONNECTION_FAILED',
      level: 'warn',
    }));
    const vcs = new Function(
      'state', 'AppStore', 'Bus', 'bridgeRequest', 'normalizeError', 'showBanner', 'showErrorBanner',
      'ensureFreshBoardSyncedForVcs', 'vcsRequireRepoRoot', 'vcsDiffAnalysisOptions', 'vcsBuildDiffRequestBody',
      'Router', 'window', 'VCS_OVERRIDE_STORAGE_PREFIX',
      vcsSrc + '\nreturn { vcsRunDiff, vcsCurrentDiffError, vcsSyncDiffState, vcsDiffKey };'
    )(
      state,
      { selection: null, refresh: vi.fn() },
      { emit: vi.fn() },
      bridgeRequest,
      normalizeError,
      vi.fn(),
      vi.fn(),
      vi.fn().mockResolvedValue(true),
      vi.fn().mockReturnValue(true),
      vi.fn().mockReturnValue({}),
      vi.fn().mockReturnValue({}),
      { current: () => 'review', refreshActive: vi.fn(), updateToolbar: vi.fn(), updateBadges: vi.fn() },
      window,
      'eprjphys_vcs_ovr_',
    );

    const res = await vcs.vcsRunDiff();
    expect(res).toBeNull();
    expect(state.vcs.diffError).toMatchObject({ title: '引擎未连接', code: 'CONNECTION_FAILED' });
    expect(vcs.vcsCurrentDiffError()).toMatchObject({ code: 'CONNECTION_FAILED' });

    // Switching revision pair clears stale diffError cleanly
    state.vcs.diffBaseRef = 'HEAD~1';
    expect(vcs.vcsCurrentDiffError()).toBeNull();
    expect(vcs.vcsSyncDiffState()).toBe(true);
    expect(state.vcs.diffError).toBeNull();
    expect(state.vcs.diffErrorKey).toBeNull();
  });
});

describe('Audited workspaces contain no raw err.message writes to user-visible DOM', () => {
  test('ws_signoff_3d, ws_signoff_dfm, integrity_panel, and physics_impedance use normalizeError and EDS.ErrorState', () => {
    const signoff3d = readJs('ws_signoff_3d.js');
    const signoffDfm = readJs('ws_signoff_dfm.js');
    const integrity = readJs('integrity_panel.js');
    const impedance = readJs('physics_impedance.js');
    const review = readJs('ws_review.js');
    const signoff = readJs('ws_signoff.js');

    expect(signoff).toContain('normalizeError:');
    expect(review).toContain('EDS.ErrorState(');
    expect(signoff3d).toContain('EDS.ErrorState(');
    expect(signoffDfm).toContain('EDS.ErrorState(');
    expect(integrity).toContain('EDS.ErrorState(');
    expect(impedance).toContain('EDS.ErrorState(');

    // None of the audited raw DOM error writes remain
    expect(integrity).not.toMatch(/status\.textContent\s*=\s*(?:err|e)\.message/);
    expect(impedance).not.toMatch(/main\.textContent\s*=\s*error\.message/);
    expect(impedance).not.toMatch(/detail\.textContent\s*=\s*\(err\.message/);
    expect(signoffDfm).not.toMatch(/run\.message\s*=\s*\(err\s*&&\s*err\.message\)/);
  });
});
