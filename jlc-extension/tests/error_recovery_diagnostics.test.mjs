import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

const engineHtml = readFileSync(resolve(process.cwd(), 'iframe/src/html/engine.html'), 'utf8');
const shellHtml = readFileSync(resolve(process.cwd(), 'iframe/src/html/shell_body.html'), 'utf8');

function setupBannerDom() {
  document.body.innerHTML = `
    <div id="banner" class="banner" role="status">
      <div id="bannerBody" class="banner-body"><div class="banner-line"><span id="bannerText"></span></div></div>
      <div id="bannerActions" class="banner-actions"></div>
    </div>
    <input id="bridgeUrl" value="http://127.0.0.1:49620">
    <span id="cfgTechSummary"></span>
    <span id="connPill"></span>
    <span id="serverCacheInfo"></span>
  `;
}

beforeEach(() => {
  vi.resetModules();
  localStorage.clear();
  setupBannerDom();
  vi.stubGlobal('$', (id) => document.getElementById(id));
  vi.stubGlobal('escapeHtml', (s) =>
    String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'));
  vi.stubGlobal('scheduleHeatmapRender', vi.fn());
  vi.stubGlobal('renderHeatmap', vi.fn());
  vi.stubGlobal('Router', { current: () => 'physics' });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test.each([
  ['TIMEOUT', Object.assign(new Error('Request timed out'), { name: 'TimeoutError', timedOut: true, httpStatus: 504 })],
  ['ENGINE_BUSY', Object.assign(new Error('Solver busy'), { error_code: 'ENGINE_BUSY', httpStatus: 503 })],
  ['SERVER_ERROR', Object.assign(new Error('Internal error'), { httpStatus: 500 })],
  ['TRANSPORT_ERROR', new Error('Failed to fetch')],
])('showErrorBanner renders retry, copy diagnostics, and guidance for transient %s', async (expectedCode, err) => {
  const api = await import('panel:bridge');
  const openEngine = vi.fn();
  vi.stubGlobal('EngineController', { open: openEngine });
  const onRetry = vi.fn();

  api.showErrorBanner(err, '检查未能完成', { onRetry });

  const actions = document.getElementById('bannerActions');
  const retryBtn = actions.querySelector('[data-banner-action="retry"]');
  const diagBtn = actions.querySelector('[data-banner-action="copy-diagnostics"]');
  const actionBtn = actions.querySelector('[data-banner-action="action"]');

  expect(retryBtn).not.toBeNull();
  expect(retryBtn.textContent).toBe('重试');
  expect(diagBtn).not.toBeNull();
  expect(diagBtn.textContent).toBe('复制诊断');
  if (expectedCode !== 'TRANSPORT_ERROR') {
    expect(actionBtn).not.toBeNull();
    expect(actionBtn.textContent).toBe('引擎管理');
    actionBtn.click();
    expect(openEngine).toHaveBeenCalledTimes(1);
  }
});

test('showErrorBanner omits retry button for non-transient errors even if onRetry is passed', async () => {
  const api = await import('panel:bridge');
  const onRetry = vi.fn();
  const err = Object.assign(new Error('No open project'), { error_code: 'NO_OPEN_PROJECT' });

  api.showErrorBanner(err, '读取当前 PCB 失败', { onRetry });

  const retryBtn = document.querySelector('#bannerActions [data-banner-action="retry"]');
  expect(retryBtn).toBeNull();
});

test('inline retry button disables itself while in-flight to prevent duplicate submissions', async () => {
  const api = await import('panel:bridge');
  const deferred = Promise.withResolvers();
  const onRetry = vi.fn(() => deferred.promise);

  api.showErrorBanner(
    Object.assign(new Error('Solver timed out'), { name: 'TimeoutError', timedOut: true }),
    '检查未能完成',
    { onRetry }
  );

  const retryBtn = /** @type {HTMLButtonElement} */ (
    document.querySelector('#bannerActions [data-banner-action="retry"]')
  );
  expect(retryBtn.disabled).toBe(false);

  retryBtn.click();
  retryBtn.click();
  expect(onRetry).toHaveBeenCalledTimes(1);
  expect(retryBtn.disabled).toBe(true);
  expect(retryBtn.textContent).toBe('重试中…');

  deferred.resolve();
  await Promise.resolve();
  await Promise.resolve();

  expect(retryBtn.disabled).toBe(false);
  expect(retryBtn.textContent).toBe('重试');
});

test('copy diagnostics works in #bannerActions and mirrored .eds-dialog-banner, keeps 4096 chars detail while preview stays at 800 chars, and redacts secrets', async () => {
  const api = await import('panel:bridge');
  api.state.engineDisplayVersion = '0.4.3';
  const copied = [];
  vi.stubGlobal('navigator', {
    clipboard: {
      writeText: vi.fn(async (txt) => {
        copied.push(txt);
      }),
    },
  });

  // Add an open modal dialog so showBanner mirrors into .eds-dialog-banner
  const dlg = document.createElement('dialog');
  dlg.setAttribute('open', '');
  dlg.matches = (sel) => sel === ':modal';
  document.body.appendChild(dlg);

  const vaultHex = 'f'.repeat(64);
  const longPadding = 'DETAIL_CHUNK_'.repeat(180); // ~2340 chars (> 800, < 4096)
  const rawDetail = [
    'X-EprjPhys-Vault-Key: ' + vaultHex,
    'X-EprjPhys-Session-Id: sess-secret-42',
    'Authorization: Bearer top_secret_bearer_token_999',
    'local_file=' + '/' + 'Users/engineer/designs/confidential_board.epro2',
    'win_file=C:\\Users\\engineer\\board.epcb2',
    '"eda_netlist": {"nets": ["VCC_CORE", "GND"], "pins": [1, 2, 3]}',
    '"board_base64": "UEsDBBQAAAAIA..."',
    longPadding,
  ].join('\n');

  const err = Object.assign(new Error('Backend failure'), {
    httpStatus: 500,
    technical_detail: rawDetail.slice(0, 800),
    raw_technical_detail: rawDetail,
  });

  api.showErrorBanner(err, '检查未能完成');

  // Preview in collapsed <details><pre> stays bounded at ~800 chars
  const pre = document.querySelector('#bannerBody .banner-tech pre');
  expect(pre).not.toBeNull();
  expect(pre.textContent.length).toBeLessThanOrEqual(860);

  // Both main banner and modal mirror have copy-diagnostics buttons
  const mainBtn = /** @type {HTMLButtonElement} */ (
    document.querySelector('#bannerActions [data-banner-action="copy-diagnostics"]')
  );
  const mirrorBtn = /** @type {HTMLButtonElement} */ (
    dlg.querySelector('.eds-dialog-banner .banner-actions [data-banner-action="copy-diagnostics"]')
  );
  expect(mainBtn).not.toBeNull();
  expect(mirrorBtn).not.toBeNull();

  mainBtn.click();
  await Promise.resolve();
  await Promise.resolve();

  expect(mainBtn.textContent).toBe('已复制');
  expect(copied.length).toBe(1);
  const report = copied[0];

  // Metadata fields
  expect(report).toContain('error_code: SERVER_ERROR');
  expect(report).toContain('http_status: 500');
  expect(report).toContain('engine_version: 0.4.3');
  expect(report).toContain('workspace: physics');
  expect(report).toContain('host_class: loopback');
  expect(report).toMatch(/timestamp: \d{4}-\d{2}-\d{2}T/);

  // Untruncated detail beyond 800 chars preserved up to 4096 chars
  expect(report.length).toBeGreaterThan(1500);
  expect(report).toContain('DETAIL_CHUNK_');

  // Strict redaction checks
  expect(report).not.toContain(vaultHex);
  expect(report).not.toContain('X-EprjPhys-Vault-Key');
  expect(report).not.toContain('sess-secret-42');
  expect(report).not.toContain('top_secret_bearer_token_999');
  expect(report).not.toContain('confidential_board.epro2');
  expect(report).not.toContain('board.epcb2');
  expect(report).not.toContain('/' + 'Users/engineer');
  expect(report).not.toContain('C:\\Users\\engineer');
  expect(report).not.toContain('VCC_CORE');
  expect(report).not.toContain('UEsDBBQAAAAIA');
  expect(report).toContain('[REDACTED]');
  expect(report).toContain('[REDACTED_PCB_DATA]');
});

test('EngineController renderJobsList shows failure reasons, copy diagnostics, and retry only for owned session jobs', async () => {
  document.body.innerHTML = shellHtml + engineHtml;
  vi.stubGlobal('onEngineReady', vi.fn());
  const copied = [];
  vi.stubGlobal('copyTextToClipboard', vi.fn(async (text) => {
    copied.push(text);
    return true;
  }));
  vi.stubGlobal('buildSanitizedDiagnosticReport', (meta) =>
    `EprjPhys Diagnostics\nerror_code: ${meta.errorCode}\ndetail:\n${meta.detail}`);
  const healthResponse = {
    ok: true,
    service: 'eprjphys-daemon',
    protocol_version: 1,
    version: '0.4.3',
    display_version: '0.4.3',
    instance_id: 'inst-1',
    lifecycle_state: 'READY',
    clients: { eda: 1 },
    jobs: {
      running: 0,
      queued: 0,
      items: [],
      recent: [
        {
          id: 'job-mine-1',
          label: '物理分析',
          state: 'TIMED_OUT',
          elapsed_s: 90.2,
          mine: true,
          error_code: 'TIMED_OUT',
          error_summary: '计算超时，已自动终止',
        },
        {
          id: 'job-cli-2',
          label: '扫描电源轨',
          state: 'FAILED',
          elapsed_s: 4.5,
          mine: false,
          error_code: 'MESH_FAILED',
          error_summary: '网格奇异，无法收敛',
        },
      ],
    },
  };
  vi.stubGlobal('probeBridgeHealth', vi.fn(async () => ({
    ok: true,
    origin: 'http://127.0.0.1:49620',
    data: healthResponse,
    latencyMs: 5,
  })));
  vi.stubGlobal('bridgeRequest', vi.fn(async () => healthResponse));
  vi.stubGlobal('getValidatedBridgeBase', () => 'http://127.0.0.1:49620');
  vi.stubGlobal('classifyEngineEndpoint', () => ({ isLoopback: true, isHttps: false, port: '49620', origin: 'http://127.0.0.1:49620' }));
  vi.stubGlobal('engineSetupCommands', () => ({ start: 'eprjphys daemon start' }));
  vi.stubGlobal('hasEda', () => false);
  vi.stubGlobal('setConnStatus', vi.fn());
  vi.stubGlobal('clearEngineBoardState', vi.fn());

  const { EngineController } = await import('panel:engine');
  const retryDeferred = Promise.withResolvers();
  const retryAnalyze = vi.fn(() => retryDeferred.promise);
  EngineController.registerJobRetry('物理分析', retryAnalyze);

  // Trigger a refresh so EngineController has an active `current` snapshot
  await EngineController.retryNow();

  const rows = Array.from(document.querySelectorAll('#engineJobs .engineJob'));
  expect(rows.length).toBe(2);

  // Row 1: owned timed-out job -> shows reason, retry button, and copy diagnostics button
  expect(rows[0].querySelector('.engineJobReason')?.textContent).toContain('计算超时，已自动终止');
  const retryBtn = /** @type {HTMLButtonElement | null} */ (rows[0].querySelector('[data-job-action="retry"]'));
  const diagBtn = /** @type {HTMLButtonElement | null} */ (rows[0].querySelector('[data-job-action="copy-diagnostics"]'));
  expect(retryBtn).not.toBeNull();
  expect(diagBtn).not.toBeNull();

  // Clicking retry disables button while in flight
  retryBtn.click();
  retryBtn.click();
  expect(retryAnalyze).toHaveBeenCalledTimes(1);
  expect(retryBtn.disabled).toBe(true);
  retryDeferred.resolve();
  await Promise.resolve();
  await Promise.resolve();
  expect(retryBtn.disabled).toBe(false);

  // Clicking copy diagnostics copies sanitized report and updates label
  diagBtn.click();
  await Promise.resolve();
  await Promise.resolve();
  expect(diagBtn.textContent).toBe('已复制');
  expect(copied.length).toBe(1);
  expect(copied[0]).toContain('error_code: TIMED_OUT');

  // Row 2: CLI/MCP job (mine: false) -> shows reason and copy diagnostics, NO retry button
  expect(rows[1].querySelector('.engineJobReason')?.textContent).toContain('网格奇异，无法收敛');
  expect(rows[1].querySelector('[data-job-action="retry"]')).toBeNull();
  expect(rows[1].querySelector('[data-job-action="copy-diagnostics"]')).not.toBeNull();
});

test('showBanner renders optional secondary action button alongside primary action in banner and modal mirror', async () => {
  const api = await import('panel:bridge');
  const onPrimary = vi.fn();
  const onSecondary = vi.fn();

  const dlg = document.createElement('dialog');
  dlg.setAttribute('open', '');
  dlg.matches = (sel) => sel === ':modal';
  document.body.appendChild(dlg);

  api.showBanner('导入本地 PCB 文件需先连接本地计算引擎。', 'warn', {
    recovery: 'engine',
    actionLabel: '打开引擎状态',
    onAction: onPrimary,
    secondaryActionLabel: '体验示例板',
    onSecondaryAction: onSecondary,
  });

  const primaryBtn = document.querySelector('#bannerActions [data-banner-action="action"]');
  const secondaryBtn = document.querySelector('#bannerActions [data-banner-action="secondary-action"]');
  expect(primaryBtn).not.toBeNull();
  expect(primaryBtn.textContent).toBe('打开引擎状态');
  expect(primaryBtn.classList.contains('btn-primary')).toBe(true);
  expect(secondaryBtn).not.toBeNull();
  expect(secondaryBtn.textContent).toBe('体验示例板');
  expect(secondaryBtn.classList.contains('btn-primary')).toBe(false);

  primaryBtn.click();
  secondaryBtn.click();
  expect(onPrimary).toHaveBeenCalledTimes(1);
  expect(onSecondary).toHaveBeenCalledTimes(1);

  const mirrorSecondary = dlg.querySelector('.eds-dialog-banner [data-banner-action="secondary-action"]');
  expect(mirrorSecondary).not.toBeNull();
  expect(mirrorSecondary.textContent).toBe('体验示例板');
  mirrorSecondary.click();
  expect(onSecondary).toHaveBeenCalledTimes(2);
});
