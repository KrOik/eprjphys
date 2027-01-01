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
  vi.stubGlobal('requestAnimationFrame', vi.fn(() => 0));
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

test('showErrorBanner renders Export Bundle and Report Issue buttons beside Copy Diagnostics with redaction and URL truncation', async () => {
  const api = await import('panel:bridge');
  api.state.engineDisplayVersion = '0.4.6';
  const downloads = [];
  vi.stubGlobal('downloadTextBlob', vi.fn((content, filename, mime) => {
    downloads.push({ content, filename, mime });
  }));
  const openedUrls = [];
  const winOpen = vi.fn((url, target, features) => {
    openedUrls.push({ via: 'window', url, target, features });
    return null;
  });
  vi.spyOn(window, 'open').mockImplementation(winOpen);

  // Modal dialog should mirror export-diagnostics and report-issue buttons too
  const dlg = document.createElement('dialog');
  dlg.setAttribute('open', '');
  dlg.matches = (sel) => sel === ':modal';
  document.body.appendChild(dlg);

  const vaultHex = 'a'.repeat(64);
  const rawDetail = [
    'X-EprjPhys-Vault-Key: ' + vaultHex,
    'Authorization: Bearer secret_bearer_token_abc123',
    'file=C:\\Users\\alice\\secret_project.epro2',
    '"eda_netlist": {"nets": ["NET_SECRET"]}',
    'LONG_TRACE_LINE_'.repeat(160),
  ].join('\n');

  const err = Object.assign(new Error('Solver crashed'), {
    httpStatus: 500,
    technical_detail: rawDetail.slice(0, 800),
    raw_technical_detail: rawDetail,
  });

  api.showErrorBanner(err, '物理求解失败');

  const exportBtn = /** @type {HTMLButtonElement | null} */ (
    document.querySelector('#bannerActions [data-banner-action="export-diagnostics"]')
  );
  const issueBtn = /** @type {HTMLButtonElement | null} */ (
    document.querySelector('#bannerActions [data-banner-action="report-issue"]')
  );
  const mirrorExportBtn = dlg.querySelector('.eds-dialog-banner [data-banner-action="export-diagnostics"]');
  const mirrorIssueBtn = dlg.querySelector('.eds-dialog-banner [data-banner-action="report-issue"]');

  expect(exportBtn).not.toBeNull();
  expect(exportBtn.textContent).toBe('导出诊断包');
  expect(issueBtn).not.toBeNull();
  expect(issueBtn.textContent).toBe('提交反馈');
  expect(mirrorExportBtn).not.toBeNull();
  expect(mirrorIssueBtn).not.toBeNull();

  exportBtn.click();
  expect(exportBtn.textContent).toBe('已导出');
  expect(downloads).toHaveLength(1);
  expect(downloads[0].filename).toMatch(/^eprjphys-diagnostics-server_error-.*\.json$/);
  expect(downloads[0].mime).toBe('application/json;charset=utf-8');
  const parsed = JSON.parse(downloads[0].content);
  expect(parsed.schema).toBe('eprjphys.diagnostics.v1');
  expect(parsed.error_code).toBe('SERVER_ERROR');
  expect(parsed.http_status).toBe('500');
  expect(downloads[0].content).not.toContain(vaultHex);
  expect(downloads[0].content).not.toContain('secret_bearer_token_abc123');
  expect(downloads[0].content).not.toContain('secret_project.epro2');
  expect(downloads[0].content).not.toContain('C:\\Users\\alice');
  expect(downloads[0].content).not.toContain('NET_SECRET');

  issueBtn.click();
  expect(openedUrls).toHaveLength(1);
  const issueUrl = openedUrls[0].url;
  expect(issueUrl.startsWith('https://github.com/KrOik/eprjphys/issues/new?')).toBe(true);
  expect(issueUrl.length).toBeLessThanOrEqual(api.MAX_ISSUE_URL_CHARS);
  const decodedUrl = decodeURIComponent(issueUrl);
  expect(decodedUrl).not.toContain(vaultHex);
  expect(decodedUrl).not.toContain('secret_bearer_token_abc123');
  expect(decodedUrl).not.toContain('secret_project.epro2');
  expect(decodedUrl).not.toContain('NET_SECRET');
  expect(decodedUrl).toContain('导出诊断包');
});

test('DAEMON_ABI_MISMATCH surfaces warning guidance, ABI fingerprints, and Engine Drawer shortcut while DAEMON_DRAINING stays info', async () => {
  const api = await import('panel:bridge');
  const openEngine = vi.fn();
  vi.stubGlobal('EngineController', { open: openEngine });

  const abiErr = Object.assign(
    new Error(
      "Daemon ABI mismatch at http://127.0.0.1:49620. Expected 'abi1-ade5cc2d88f104a2', " +
      "received 'abi1-94b0edc611c890b4'. Use an unused --port or restart your own daemon when idle."
    ),
    { error_code: 'DAEMON_ABI_MISMATCH', httpStatus: 409 }
  );

  const normAbi = api.normalizeError(abiErr, '引擎连接异常');
  expect(normAbi.code).toBe('DAEMON_ABI_MISMATCH');
  expect(normAbi.level).toBe('warn');
  expect(normAbi.title).toContain('ABI');
  expect(normAbi.detail).toContain('abi1-ade5cc2d88f104a2');
  expect(normAbi.detail).toContain('abi1-94b0edc611c890b4');
  expect(normAbi.hints.join(' ')).toContain('--port');
  expect(normAbi.hints.join(' ')).toContain('重启');

  api.showErrorBanner(abiErr, '引擎连接异常');
  const banner = document.getElementById('banner');
  expect(banner.className).toContain('warn');
  const pre = document.querySelector('#bannerBody .banner-tech pre');
  expect(pre).not.toBeNull();
  expect(pre.textContent).toContain('abi1-ade5cc2d88f104a2');
  expect(pre.textContent).toContain('abi1-94b0edc611c890b4');

  const engineBtn = /** @type {HTMLButtonElement | null} */ (
    document.querySelector('#bannerActions [data-banner-action="action"]')
  );
  expect(engineBtn).not.toBeNull();
  expect(engineBtn.textContent).toBe('引擎管理');
  engineBtn.click();
  expect(openEngine).toHaveBeenCalledTimes(1);
  expect(document.querySelector('#bannerActions [data-banner-action="export-diagnostics"]')).not.toBeNull();
  expect(document.querySelector('#bannerActions [data-banner-action="report-issue"]')).not.toBeNull();

  // Transient rollover codes stay info with empty hints and empty detail
  for (const code of ['DAEMON_DRAINING', 'DAEMON_INSTANCE_CHANGED']) {
    const normRollover = api.normalizeError(
      Object.assign(new Error('Daemon draining'), { error_code: code })
    );
    expect(normRollover.code).toBe(code);
    expect(normRollover.level).toBe('info');
    expect(normRollover.title).toBe('引擎更新中');
    expect(normRollover.message).toBe('请稍后重试。');
    expect(normRollover.hints).toEqual([]);
    expect(normRollover.detail).toBe('');
  }
});

test('Engine Drawer diagnostic actions copy, export sanitized JSON bundle, and open GitHub issue via eda.sys_Window.open or window.open fallback (connected and disconnected)', async () => {
  document.body.innerHTML = shellHtml + engineHtml;
  const bridgeApi = await import('panel:bridge');
  vi.stubGlobal('onEngineReady', vi.fn());
  const copied = [];
  vi.stubGlobal('copyTextToClipboard', vi.fn(async (text) => {
    copied.push(text);
    return true;
  }));
  const downloads = [];
  vi.stubGlobal('downloadTextBlob', vi.fn((content, filename, mime) => {
    downloads.push({ content, filename, mime });
  }));
  vi.stubGlobal('buildSanitizedDiagnosticReport', bridgeApi.buildSanitizedDiagnosticReport);
  vi.stubGlobal('buildSanitizedDiagnosticBundle', bridgeApi.buildSanitizedDiagnosticBundle);
  vi.stubGlobal('buildDiagnosticIssueUrl', bridgeApi.buildDiagnosticIssueUrl);
  vi.stubGlobal('openExternalIssueUrl', bridgeApi.openExternalIssueUrl);
  vi.stubGlobal('exportDiagnosticBundle', bridgeApi.exportDiagnosticBundle);

  const edaOpen = vi.fn();
  let edaAvailable = true;
  vi.stubGlobal('hasEda', () => edaAvailable);
  vi.stubGlobal('eda', { sys_Window: { open: edaOpen } });
  const winOpen = vi.fn(() => null);
  vi.spyOn(window, 'open').mockImplementation(winOpen);

  vi.stubGlobal('getValidatedBridgeBase', () => 'http://127.0.0.1:49620');
  vi.stubGlobal('classifyEngineEndpoint', () => ({
    isLoopback: true,
    isHttps: false,
    port: '49620',
    origin: 'http://127.0.0.1:49620',
  }));
  vi.stubGlobal('engineSetupCommands', () => ({ start: 'eprjphys daemon start' }));
  vi.stubGlobal('setConnStatus', vi.fn());
  vi.stubGlobal('clearEngineBoardState', vi.fn());

  // First test disconnected state (probe fails)
  vi.stubGlobal('probeBridgeHealth', vi.fn(async () => {
    throw new Error('ECONNREFUSED');
  }));
  vi.stubGlobal('bridgeRequest', vi.fn(async () => {
    throw new Error('ECONNREFUSED');
  }));

  const { EngineController } = await import('panel:engine');
  EngineController.init();
  await Promise.resolve();
  await Promise.resolve();

  const copyBtn = /** @type {HTMLButtonElement | null} */ (document.getElementById('engineCopyDiagnostics'));
  const exportBtn = /** @type {HTMLButtonElement | null} */ (document.getElementById('engineExportDiagnostics'));
  const issueBtn = /** @type {HTMLButtonElement | null} */ (document.getElementById('engineReportIssue'));
  const hintEl = document.getElementById('engineDiagnosticsHint');
  expect(copyBtn).not.toBeNull();
  expect(exportBtn).not.toBeNull();
  expect(issueBtn).not.toBeNull();

  // Disconnected export should fall back to extension version, host class, and log hints
  exportBtn.click();
  await Promise.resolve();
  expect(downloads).toHaveLength(1);
  const disconnectedBundle = JSON.parse(downloads[0].content);
  expect(disconnectedBundle.schema).toBe('eprjphys.diagnostics.v1');
  expect(disconnectedBundle.engine_version).toBe('disconnected');
  expect(disconnectedBundle.host_class).toBe('loopback');
  expect(disconnectedBundle.extension_version).toBeTruthy();
  expect(disconnectedBundle.engine.log_hints.daemon).toContain('eprjphys-daemon-49620.log');
  expect(hintEl.textContent).toContain('已导出脱敏诊断包');

  // Disconnected copy
  copyBtn.click();
  await Promise.resolve();
  await Promise.resolve();
  expect(copied).toHaveLength(1);
  expect(copied[0]).toContain('host_class: loopback');
  expect(hintEl.textContent).toContain('已复制脱敏诊断信息');

  // Report Issue via eda.sys_Window.open when EDA host is available
  issueBtn.click();
  await Promise.resolve();
  expect(edaOpen).toHaveBeenCalledTimes(1);
  expect(edaOpen.mock.calls[0][0]).toMatch(/^https:\/\/github\.com\/KrOik\/eprjphys\/issues\/new\?/);
  expect(edaOpen.mock.calls[0][0].length).toBeLessThanOrEqual(bridgeApi.MAX_ISSUE_URL_CHARS);

  // Report Issue falls back to window.open when EDA host is absent
  edaAvailable = false;
  vi.stubGlobal('eda', undefined);
  issueBtn.click();
  await Promise.resolve();
  expect(winOpen).toHaveBeenCalledTimes(1);
  expect(winOpen.mock.calls[0][0]).toMatch(/^https:\/\/github\.com\/KrOik\/eprjphys\/issues\/new\?/);
  expect(winOpen.mock.calls[0][1]).toBe('_blank');

  // Connected state includes daemon metadata (ownership, instance_id, pid, abi_fingerprint)
  const connectedHealth = {
    ok: true,
    service: 'eprjphys-daemon',
    protocol_version: 1,
    version: '0.4.6',
    display_version: '0.4.6',
    ownership: 'manual',
    abi_fingerprint: 'abi1-94b0edc611c890b4',
    pid: 18420,
    instance_id: 'inst-7f3a',
    lifecycle_state: 'READY',
    clients: { eda: 1, mcp: 0, cli: 0 },
    jobs: { running: 0, queued: 0, items: [], recent: [] },
  };
  vi.stubGlobal('probeBridgeHealth', vi.fn(async () => ({
    ok: true,
    origin: 'http://127.0.0.1:49620',
    data: connectedHealth,
    latencyMs: 3,
  })));
  vi.stubGlobal('bridgeRequest', vi.fn(async () => connectedHealth));
  await EngineController.retryNow();

  exportBtn.click();
  await Promise.resolve();
  expect(downloads).toHaveLength(2);
  const connectedBundle = JSON.parse(downloads[1].content);
  expect(connectedBundle.engine_version).toBe('0.4.6');
  expect(connectedBundle.engine.ownership).toBe('manual');
  expect(connectedBundle.engine.instance_id).toBe('inst-7f3a');
  expect(connectedBundle.engine.pid).toBe(18420);
  expect(connectedBundle.engine.abi_fingerprint).toBe('abi1-94b0edc611c890b4');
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
