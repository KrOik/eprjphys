import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import engineHtml from '../iframe/src/html/engine.html?raw';
import rulesModalHtml from '../iframe/src/html/rules_modal.html?raw';
import shellHtml from '../iframe/src/html/shell_body.html?raw';

const byId = id => document.getElementById(id);
const local = 'http://127.0.0.1:49620';
const saved = 'eprjphys_bridge_url';
const checkStatus = () => byId('engineBridgeCheckStatus');
const daemonHealth = {
  ok: true, service: 'eprjphys-daemon', version: '0.4.2-dev',
  protocol_version: 1, instance_id: 'healthy', lifecycle_state: 'READY',
};

const trackedListeners = [];
const origDocAddListener = document.addEventListener.bind(document);
const origWinAddListener = window.addEventListener.bind(window);

let settingsMod = null;
let rulesModalMod = null;
let initialSettingsState = null;

function snapshotSettingsState(st) {
  return {
    connected: st.connected,
    txRunning: st.txRunning,
    boardToken: st.boardToken,
    engineInstanceId: st.engineInstanceId,
    bridgeGeneration: st.bridgeGeneration,
    autoAnalyzeOnLoad: st.autoAnalyzeOnLoad,
    autoHotReloadOnConfigChange: st.autoHotReloadOnConfigChange,
    bridgeTimeoutSec: st.bridgeTimeoutSec,
    perfModeEnabled: st.perfModeEnabled,
    vcs: { ...st.vcs },
  };
}

function resetSettingsModuleState() {
  if (!settingsMod || !initialSettingsState) return;
  Object.assign(settingsMod.state, {
    ...initialSettingsState,
    vcs: { ...initialSettingsState.vcs },
  });
  settingsMod.closeSettingsConfirmModal(false);
  settingsMod.closeConnectDrawer();
  settingsMod.closeSettingsDrawer();
  settingsMod.resetBridgeEndpointCheck('engine');
  settingsMod.setPathEditUnlocked(false);
  settingsMod.markPanelExpanded();
  settingsMod.initBridgeUrl();
}

function resetRulesModalModuleState() {
  if (!rulesModalMod) return;
  rulesModalMod.closeSettingsConfirmModal(false);
  rulesModalMod.closeDesignRulesModal();
  rulesModalMod.EpConfigBus.emitChange(['ota_catalogs'], { source: 'test_reset' });
}

async function ensureSettingsLoaded() {
  if (!settingsMod) {
    settingsMod = await import('panel:settings');
    initialSettingsState = snapshotSettingsState(settingsMod.state);
  }
  return settingsMod;
}

async function ensureRulesModalLoaded() {
  if (!rulesModalMod) {
    rulesModalMod = await import('panel:rules-modal');
  }
  return rulesModalMod;
}

function resetEngineModuleRegistry() {
  vi.resetModules();
  settingsMod = null;
  rulesModalMod = null;
}

beforeEach(async () => {
  vi.useFakeTimers();
  localStorage.clear();
  sessionStorage.clear();
  document.body.innerHTML = '';
  resetSettingsModuleState();
  resetRulesModalModuleState();
  document.body.innerHTML = shellHtml + rulesModalHtml + engineHtml;
  await ensureSettingsLoaded();
  await ensureRulesModalLoaded();
  settingsMod.initBridgeUrl();
  document.addEventListener = (type, listener, options) => {
    trackedListeners.push([document, type, listener, options]);
    return origDocAddListener(type, listener, options);
  };
  window.addEventListener = (type, listener, options) => {
    trackedListeners.push([window, type, listener, options]);
    return origWinAddListener(type, listener, options);
  };
});
afterEach(() => {
  resetSettingsModuleState();
  resetRulesModalModuleState();
  while (trackedListeners.length) {
    const [target, type, listener, options] = trackedListeners.pop();
    target.removeEventListener(type, listener, options);
  }
  document.addEventListener = origDocAddListener;
  window.addEventListener = origWinAddListener;
  vi.useRealTimers();
});

test('path visibility and edit locks are independent for both inputs', async () => {
  const settings = await import('panel:settings');
  const repo = byId('cfgRepoRoot');
  const board = byId('cfgBoardPath');
  const eye = byId('btnToggleRepoMask');
  for (const field of [repo, board]) {
    expect(field.readOnly).toBe(true);
    expect(field.classList.contains('eds-path-masked')).toBe(true);
    expect(field.style.filter).toBe('');
  }
  settings.setupMaskedPathControl(repo, eye);
  settings.setupMaskedPathControl(board, byId('btnToggleBoardMask'));
  settings.setPathEditUnlocked(false);
  expect(repo.dataset.masked).toBe('1');
  eye.click();
  settings.setPathEditUnlocked(true);
  expect(repo.readOnly).toBe(false);
  expect(repo.classList.contains('eds-path-masked')).toBe(false);
  expect(board.dataset.masked).toBe('1');
  settings.setPathEditUnlocked(false);
  expect(repo.dataset.masked).toBe('0');
  eye.click();
  expect(repo.dataset.masked).toBe('1');
  expect(repo.readOnly).toBe(true);
});

test('daemon log hints live in #engineDiagnosticsDetails, reflect the actual port, and hide local paths on a remote', async () => {
  const { syncDaemonLogHint } = await import('panel:settings');
  const diag = byId('engineDiagnosticsDetails');
  expect(diag.contains(byId('cfgDaemonLog'))).toBe(true);
  expect(diag.contains(byId('cfgLauncherLog'))).toBe(true);
  expect(byId('edsConnectBackdrop').contains(byId('cfgDaemonLog'))).toBe(false);
  expect(byId('edsConnectBackdrop').contains(byId('cfgLauncherLog'))).toBe(false);
  for (const [url, port] of [['', 49620], ['http://localhost:51234', 51234], ['https://[::1]', 443]]) {
    syncDaemonLogHint(url);
    expect(byId('cfgDaemonLog').textContent.endsWith('%TEMP%\\eprjphys-daemon-' + port + '.log')).toBe(true);
    expect(byId('cfgLauncherLog').hidden).toBe(false);
  }
  syncDaemonLogHint('https://remote.example:51234');
  expect(byId('cfgDaemonLog').textContent).toContain('服务端');
  expect(byId('cfgDaemonLog').textContent).not.toContain('%TEMP%');
  expect(byId('cfgLauncherLog').hidden).toBe(true);

  // When #engineDrawer is open and no URL arg is passed, syncDaemonLogHint uses the #engineBridgeUrl draft
  byId('engineDrawer').setAttribute('open', '');
  byId('engineBridgeUrl').value = 'http://127.0.0.1:52345';
  syncDaemonLogHint();
  expect(byId('cfgDaemonLog').textContent.endsWith('%TEMP%\\eprjphys-daemon-52345.log')).toBe(true);
  expect(byId('cfgLauncherLog').hidden).toBe(false);
});

test('manual retry handles offline, permission and protocol errors without opening a dialog', async () => {
  resetEngineModuleRegistry();
  vi.stubGlobal('eda', {});
  vi.stubGlobal('getValidatedBridgeBase', () => 'http://localhost:51234');
  const request = vi.fn().mockRejectedValue(Error('offline'));
  vi.stubGlobal('bridgeRequest', request);
  const { EngineController: engine } = await import('panel:engine');
  const drawer = byId('engineDrawer');
  await engine.retryNow();
  await vi.advanceTimersByTimeAsync(3000);
  expect(engine.phase).toBe('UNAVAILABLE');
  expect(drawer.open).toBe(false);
  request.mockRejectedValue(Error('permission denied'));
  await engine.retryNow();
  expect(engine.phase).toBe('PERMISSION_REQUIRED');
  expect(byId('engineMessage').textContent).toContain('高级 → 扩展管理器 → EprjPhys → 允许外部交互');
  expect(drawer.open).toBe(false);
  request.mockResolvedValue({ok: true, service: 'eprjphys-daemon', protocol_version: 2});
  await engine.retryNow();
  expect(engine.phase).toBe('INCOMPATIBLE');
  expect(drawer.open).toBe(false);
  engine.open();
  expect(drawer.open).toBe(true);
});

test('a failed local HTTPS probe can adopt a healthy IPv4 listener', async () => {
  resetEngineModuleRegistry();
  let active = 'https://localhost:49620';
  vi.stubGlobal('getValidatedBridgeBase', () => active);
  const adopt = vi.fn(origin => (active = origin));
  vi.stubGlobal('adoptLoopbackOrigin', adopt);
  vi.stubGlobal('onEngineReady', vi.fn());
  const { EngineController: engine, state } = await import('panel:engine');
  vi.stubGlobal('setConnStatus', ready => { state.connected = ready; });
  const request = vi.fn(async (path, method, body, opts) => {
    const origin = opts?.baseUrl || active;
    if (origin !== local) throw Error('Failed to fetch');
    if (path === '/health') return {
      ok: true, service: 'eprjphys-daemon', protocol_version: 1,
      instance_id: 'inst-1', version: '0.4.1-dev',
    };
    if (path === '/api/v1/lifecycle/register') return {
      ok: true, instance_id: 'inst-1', lifecycle_state: 'READY',
      jobs: { running: 0, queued: 0, items: [], recent: [] }, clients: {},
    };
    throw Error('Unexpected path ' + path);
  });
  vi.stubGlobal('bridgeRequest', request);
  await engine.retryNow();
  expect(engine.phase).toBe('READY');
  expect(adopt.mock.calls).toEqual([[local]]);
  expect(active).toBe(local);
  expect(request.mock.calls[0][3].timeoutMs).toBeGreaterThanOrEqual(5000);
});

test('settings probes only the draft and reports fresh failures while the current engine is busy', async () => {
  const api = await import('panel:settings');
  const fetch = vi.fn().mockResolvedValueOnce({ data: daemonHealth })
    .mockRejectedValueOnce(new TypeError('Failed to fetch'));
  vi.stubGlobal('fetch', fetch);
  localStorage.setItem(saved, local);
  api.initBridgeUrl();
  Object.assign(api.state, {
    connected: true, txRunning: true, boardToken: 'active-board', engineInstanceId: 'current',
  });
  const generation = api.state.bridgeGeneration;
  byId('engineBridgeUrl').value = '51234';
  await api.checkBridgeEndpointDraft();
  expect(checkStatus().dataset.tone).toBe('ok');
  expect(checkStatus().textContent).toContain('v0.4.2-dev');
  expect(fetch).toHaveBeenCalledExactlyOnceWith('http://127.0.0.1:51234/health', expect.objectContaining({
    method: 'GET', headers: {}, credentials: 'omit', cache: 'no-store', redirect: 'error',
  }));
  expect(byId('engineBridgeUrl').value).toBe('51234');
  expect(api.getValidatedBridgeBase()).toBe(local);
  expect(localStorage.getItem(saved)).toBe(local);

  await api.checkBridgeEndpointDraft();
  expect(checkStatus().dataset.tone).toBe('err');
  expect(checkStatus().textContent).toContain('--port 51234');
  expect(api.state).toMatchObject({
    connected: true, txRunning: true, boardToken: 'active-board', engineInstanceId: 'current',
    bridgeGeneration: generation,
  });
  api.resetBridgeEndpointCheck('engine');
  api.initBridgeUrl();
  expect(byId('engineBridgeUrl').value).toBe(local);
});

test.each([
  [{ service: 'other' }, 'err', '未返回 EprjPhys'],
  [{ protocol_version: 2 }, 'err', '协议不兼容'],
  [{ instance_id: '' }, 'err', '协议不兼容'],
  [{ version: '0.3.9' }, 'err', '需要 v0.4.0'],
  [{ version: '' }, 'err', '未收到有效的引擎版本'],
  [{ update_state: 'SWITCHING' }, 'info', '引擎正在更新'],
  [{ lifecycle_state: 'DRAINING' }, 'info', '正在等待当前任务结束'],
])('engine endpoint check validates probe payload %j', async (fields, tone, message) => {
  const api = await import('panel:settings');
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ data: { ...daemonHealth, ...fields } }));
  await api.checkBridgeEndpointDraft();
  expect(checkStatus().dataset.tone).toBe(tone);
  expect(checkStatus().textContent).toContain(message);
});

test('legacy health validates status at the same draft origin', async () => {
  const api = await import('panel:settings');
  const fetch = vi.fn().mockResolvedValueOnce({
    data: { ...daemonHealth, service: 'eprjphys', version: '0.4.0' },
  }).mockResolvedValueOnce({
    data: { ...daemonHealth, version: '0.4.0' },
  });
  vi.stubGlobal('fetch', fetch);
  byId('engineBridgeUrl').value = '51234';
  await api.checkBridgeEndpointDraft();
  expect(checkStatus().dataset.tone).toBe('ok');
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    'http://127.0.0.1:51234/health', 'http://127.0.0.1:51234/status',
  ]);
  expect(api.getValidatedBridgeBase()).toBe(local);
  expect(localStorage.getItem(saved)).toBeNull();
});

test('a reset endpoint check discards even a late uncancellable host response', async () => {
  const api = await import('panel:settings');
  const response = Promise.withResolvers();
  const request = vi.fn().mockReturnValueOnce(response.promise)
    .mockRejectedValueOnce(Error('permission denied'));
  vi.stubGlobal('eda', { sys_ClientUrl: { request } });
  vi.stubGlobal('fetch', undefined);
  byId('engineBridgeUrl').value = '51234';
  const oldCheck = api.checkBridgeEndpointDraft();
  api.resetBridgeEndpointCheck('engine');
  byId('engineBridgeUrl').value = '51235';
  await api.checkBridgeEndpointDraft();
  expect(checkStatus().dataset.tone).toBe('err');
  expect(checkStatus().textContent).toContain('允许外部交互');
  response.resolve({ data: daemonHealth });
  await oldCheck;
  expect(checkStatus().dataset.tone).toBe('err');
  expect(byId('engineBtnCheck').disabled).toBe(false);
});

test('remote probe consent is separate from saving, sends public health only, and blocks plaintext remote HTTP', async () => {
  const api = await import('panel:settings');
  const request = vi.fn().mockResolvedValue({ data: daemonHealth });
  vi.stubGlobal('eda', { sys_ClientUrl: { request } });

  // Plaintext remote HTTP is rejected before any modal or network probe
  byId('engineBridgeUrl').value = 'http://solver.example.test:51234';
  await api.checkBridgeEndpointDraft();
  expect(request).not.toHaveBeenCalled();
  expect(checkStatus().dataset.tone).toBe('err');
  expect(checkStatus().textContent).toContain('HTTPS');
  expect(localStorage.length).toBe(0);

  // Remote HTTPS endpoint uses probe consent modal separate from saving
  const remote = 'https://solver.example.test:51234';
  byId('engineBridgeUrl').value = remote;
  let pending = api.checkBridgeEndpointDraft();
  expect(byId('edsConfirmBody').textContent).toContain('健康检测');
  expect(byId('edsConfirmCheckboxRow').hidden).toBe(true);
  api.closeSettingsConfirmModal(false);
  await pending;
  expect(request).not.toHaveBeenCalled();
  pending = api.checkBridgeEndpointDraft();
  api.closeSettingsConfirmModal(true);
  await pending;
  expect(request).toHaveBeenCalledExactlyOnceWith(remote + '/health', 'GET', undefined, { headers: {} });
  expect(checkStatus().dataset.tone).toBe('ok');
  expect(localStorage.length).toBe(0);
  expect(api.getValidatedBridgeBase()).toBe(local);

  const save = api.confirmAndApplyBridgeUrl(remote);
  expect(byId('edsConfirmBody').textContent).toContain('完整 PCB 工程文件');
  expect(byId('edsConfirmCheckboxRow').hidden).toBe(false);
  api.closeSettingsConfirmModal(false);
  expect(await save).toMatchObject({ accepted: false });
  expect(api.getValidatedBridgeBase()).toBe(local);
});

test('an in-flight fold is shared and cannot hide a panel reopened during the request', async () => {
  const gate = Promise.withResolvers();
  const hideIFrame = vi.fn(() => gate.promise);
  vi.stubGlobal('eda', { sys_IFrame: { hideIFrame } });
  const { foldWorkbenchToPcb, markPanelExpanded } = await import('panel:settings');
  const pending = foldWorkbenchToPcb();
  expect(foldWorkbenchToPcb()).toBe(pending);
  markPanelExpanded();
  gate.resolve(true);
  expect(await pending).toBe(false);
  expect(hideIFrame.mock.calls).toEqual([['eprjphys_main_panel']]);
});

test('Escape forwarding dispatches one key pair to the PCB target', async () => {
  const { dispatchEscapeToHost } = await import('panel:settings');
  const canvas = document.createElement('canvas');
  const keys = [];
  for (const key of ['keydown', 'keyup']) {
    canvas.addEventListener(key, event => keys.push([event.type, event.key, event.code]));
  }
  dispatchEscapeToHost(window, document, canvas);
  expect(keys).toEqual([['keydown', 'Escape', 'Escape'], ['keyup', 'Escape', 'Escape']]);
});

test('connect and settings dialogs separate project/engine controls from workspace preferences', () => {
  const connect = byId('edsConnectBackdrop');
  const settings = byId('edsSettingsBackdrop');
  expect(connect).toBeTruthy();
  expect(settings).toBeTruthy();
  expect(connect.tagName).toBe('DIALOG');
  expect(settings.tagName).toBe('DIALOG');
  expect(connect.classList.contains('eds-drawer-dialog')).toBe(true);
  expect(settings.classList.contains('eds-drawer-dialog')).toBe(true);

  for (const id of ['cfgBuildTrustRow', 'cfgConnectEndpointSummary', 'btnEditEngineEndpoint', 'btnOpenEngineDrawer', 'cfgWorkspaceModeHint', 'cfgRepoRoot', 'cfgBoardPath', 'cfgOwner', 'btnDrawerInitRepo']) {
    expect(connect.querySelector('#' + id), 'connect should contain #' + id).toBeTruthy();
    expect(settings.querySelector('#' + id), 'settings should not contain #' + id).toBeNull();
  }
  for (const removedId of ['bridgeUrl', 'btnCheck', 'cfgBridgeCheckStatus', 'cfgDaemonLog', 'cfgLauncherLog']) {
    expect(connect.querySelector('#' + removedId), 'connect should not contain #' + removedId).toBeNull();
  }
  const engineInput = byId('engineBridgeUrl');
  expect(engineInput).toBeTruthy();
  expect(engineInput.placeholder).toBe('http://127.0.0.1:49620 或 https://host:port');
  expect(engineInput.placeholder).not.toContain('http(s)://');
  expect(engineInput.title).toBe('本机使用 http://127.0.0.1:49620，远程地址必须使用 https://host:port');
  expect(engineInput.title).not.toContain('http(s)://');
  const endpointHint = byId('engineEndpointDetails').querySelector('.engineEndpointHint');
  expect(endpointHint?.textContent).toContain('本机使用 http://127.0.0.1:49620，远程地址必须使用 https://host:port');
  expect(endpointHint?.textContent).not.toContain('http(s)://');
  expect(connect.querySelector('#cfgPhysicsPanel')).toBeNull();
  expect(settings.querySelector('#cfgPhysicsPanel')).toBeTruthy();
  for (const id of ['cfgThemeMode', 'cfgAutoAnalyze', 'cfgAutoHotReload', 'cfgBridgeTimeoutSec', 'cfgPerfModeEnabled', 'cfgWatermarkSection', 'btnClearVault']) {
    expect(settings.querySelector('#' + id), 'settings should contain #' + id).toBeTruthy();
    expect(connect.querySelector('#' + id), 'connect should not contain #' + id).toBeNull();
  }
});

test('opening either dialog closes the other and watermark section is unlocked and unchecked by default', async () => {
  const api = await import('panel:settings');
  const { EpWatermark } = await import('panel:telemetry');
  vi.stubGlobal('EpWatermark', EpWatermark);

  expect(EpWatermark.getSettingsLockMode()).toBe('unlocked');
  await api.openSettingsDrawer();
  expect(byId('edsSettingsBackdrop').classList.contains('open')).toBe(true);
  expect(byId('edsConnectBackdrop').classList.contains('open')).toBe(false);
  expect(byId('cfgWatermarkSection').style.display).toBe('');
  expect(byId('cfgWatermarkDetails').open).toBe(false);
  expect(byId('cfgWatermarkImageEnabled').disabled).toBe(false);
  expect(byId('cfgWatermarkImageEnabled').checked).toBe(false);
  expect(byId('cfgWatermarkZeroWidthEnabled').disabled).toBe(false);
  expect(byId('cfgWatermarkZeroWidthEnabled').checked).toBe(false);

  await api.openConnectDrawer();
  expect(byId('edsConnectBackdrop').classList.contains('open')).toBe(true);
  expect(byId('edsSettingsBackdrop').classList.contains('open')).toBe(false);

  vi.stubGlobal('EpWatermark', {
    getSettingsLockMode: () => 'readonly',
    getSettingsState: () => ({ enabled: false, imageEnabled: false, zeroWidthEnabled: false, clipboardWatermarkEnabled: false, lockMode: 'readonly', fields: {} }),
  });
  await api.openSettingsDrawer();
  expect(byId('edsSettingsBackdrop').classList.contains('open')).toBe(true);
  expect(byId('edsConnectBackdrop').classList.contains('open')).toBe(false);
  expect(byId('cfgWatermarkSection').style.display).toBe('');
  expect(byId('cfgWatermarkImageEnabled').disabled).toBe(true);
  expect(byId('cfgWatermarkZeroWidthEnabled').disabled).toBe(true);
});

test('saving Settings dialog persists preferences without engine URL checks or project path reload prompts', async () => {
  const applyTheme = vi.fn();
  const setMode = vi.fn();
  const setAutoReload = vi.fn();
  const syncStatusPill = vi.fn();
  vi.stubGlobal('applyTheme', applyTheme);
  vi.stubGlobal('detectSystemTheme', () => 'dark');
  vi.stubGlobal('PhysicsPanel', { mode: () => 'standard', setMode });
  vi.stubGlobal('EpConfigBus', { setAutoReload });
  vi.stubGlobal('PerformanceGuard', { syncStatusPill });

  const api = await import('panel:settings');
  const appRefresh = vi.spyOn(api.AppStore, 'refresh');
  api.state.vcs.repoRoot = '/repo/a';
  api.state.vcs.boardPath = 'a.eprj3';
  api.state.vcs.owner = 'alice';
  byId('engineBridgeUrl').value = 'javascript:invalid';
  byId('cfgRepoRoot').value = '/repo/changed';

  api.openSettingsDrawer();
  byId('cfgThemeMode').value = 'dark';
  byId('cfgAutoAnalyze').checked = false;
  byId('cfgAutoHotReload').checked = false;
  byId('cfgBridgeTimeoutSec').value = '180';
  byId('cfgPerfModeEnabled').checked = false;

  await api.saveSettingsDrawer();

  expect(byId('edsSettingsBackdrop').classList.contains('open')).toBe(false);
  expect(byId('edsConfirmBackdrop').classList.contains('open')).toBe(false);
  expect(applyTheme).toHaveBeenCalledWith('dark', 'manual');
  expect(setMode).toHaveBeenCalledWith('standard');
  expect(setAutoReload).toHaveBeenCalledWith(false);
  expect(syncStatusPill).toHaveBeenCalled();
  expect(api.state.autoAnalyzeOnLoad).toBe(false);
  expect(api.state.bridgeTimeoutSec).toBe(180);
  expect(api.state.perfModeEnabled).toBe(false);
  expect(api.state.vcs.repoRoot).toBe('/repo/a');
  expect(api.state.vcs.boardPath).toBe('a.eprj3');
  expect(api.state.vcs.owner).toBe('alice');
  expect(appRefresh).toHaveBeenCalled();
});

test('saving Connect dialog updates project/engine fields without modifying workspace preferences', async () => {
  const applyTheme = vi.fn();
  const setMode = vi.fn();
  const persistVcsInputs = vi.fn();
  const appRefresh = vi.fn();
  vi.stubGlobal('applyTheme', applyTheme);
  vi.stubGlobal('PhysicsPanel', { mode: () => 'standard', setMode });
  vi.stubGlobal('persistVcsInputs', persistVcsInputs);
  vi.stubGlobal('AppStore', { refresh: appRefresh });

  const api = await import('panel:settings');
  api.initBridgeUrl();
  api.state.vcs.repoRoot = '/repo/a';
  api.state.vcs.boardPath = 'a.eprj3';
  api.state.vcs.owner = 'alice';
  api.state.autoAnalyzeOnLoad = true;
  api.state.bridgeTimeoutSec = 120;
  api.state.perfModeEnabled = false;

  byId('cfgThemeMode').value = 'dark';
  byId('cfgAutoAnalyze').checked = false;
  byId('cfgBridgeTimeoutSec').value = '300';
  byId('cfgPerfModeEnabled').checked = true;

  api.openConnectDrawer();
  byId('cfgOwner').value = 'bob';

  await api.saveConnectDrawerAndRefresh();

  expect(byId('edsConnectBackdrop').classList.contains('open')).toBe(false);
  expect(api.state.vcs.owner).toBe('bob');
  expect(persistVcsInputs).toHaveBeenCalled();
  expect(applyTheme).not.toHaveBeenCalled();
  expect(setMode).not.toHaveBeenCalled();
  expect(api.state.autoAnalyzeOnLoad).toBe(true);
  expect(api.state.bridgeTimeoutSec).toBe(120);
  expect(api.state.perfModeEnabled).toBe(false);
});

test('saving Connect dialog preserves an active remote HTTPS endpoint and handoff button opens Engine Drawer endpoint editor', async () => {
  stubShellChromeDeps();
  const engineOpen = vi.fn();
  const persistVcsInputs = vi.fn();
  vi.stubGlobal('EngineController', { open: engineOpen });
  vi.stubGlobal('persistVcsInputs', persistVcsInputs);

  const api = await import('panel:settings');
  api.bindShellChrome();
  api.initBridgeUrl();

  const remote = 'https://team-solver.example:49620';
  const applyPending = api.confirmAndApplyBridgeUrl(remote);
  api.closeSettingsConfirmModal({ accepted: true, checked: false });
  expect(await applyPending).toMatchObject({ accepted: true, origin: remote });

  api.openConnectDrawer();
  expect(byId('cfgConnectEndpointSummary').textContent).toContain(remote);
  expect(byId('cfgConnectEndpointSummary').textContent).toContain('远程 HTTPS');

  byId('cfgOwner').value = 'carol';
  await api.saveConnectDrawerAndRefresh();
  expect(api.getValidatedBridgeBase()).toBe(remote);
  expect(api.state.vcs.owner).toBe('carol');

  // One-click handoff closes Connect and opens Engine Drawer focused on endpoint input
  api.openConnectDrawer();
  expect(byId('edsConnectBackdrop').classList.contains('open')).toBe(true);
  byId('btnEditEngineEndpoint').click();
  expect(byId('edsConnectBackdrop').classList.contains('open')).toBe(false);
  expect(engineOpen).toHaveBeenCalledExactlyOnceWith({ focusEndpoint: true });
});

function stubShellChromeDeps() {
  vi.stubGlobal('Bus', { on: vi.fn(), emit: vi.fn() });
  vi.stubGlobal('currentThemeMode', 'auto');
  vi.stubGlobal('PhysicsPanel', { mode: () => 'standard', setMode: vi.fn() });
  vi.stubGlobal('Router', {
    current: () => 'physics',
    navigate: vi.fn(),
    updateToolbar: vi.fn(),
    updateBadges: vi.fn(),
    renderInspector: vi.fn(),
  });
  vi.stubGlobal('AppStore', { refresh: vi.fn() });
  vi.stubGlobal('renderContextBar', vi.fn());
  vi.stubGlobal('scheduleHeatmapRender', vi.fn());
  vi.stubGlobal('syncPanelCollapsedFocusState', vi.fn());
  vi.stubGlobal('releaseFocusToHostCanvas', vi.fn());
}

async function flushMicrotasks() {
  await Promise.resolve();
  await Promise.resolve();
}

test('design rules modal closes immediately when clean across all four dismiss triggers', async () => {
  stubShellChromeDeps();
  const api = await import('panel:rules-modal');
  api.bindShellChrome();
  api.bindDesignRulesModal();

  const rulesBd = byId('rulesModalBackdrop');
  const confirmBd = byId('edsConfirmBackdrop');
  const triggers = [
    () => byId('btnRulesCloseX').click(),
    () => byId('btnRulesCancel').click(),
    () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })),
    () => rulesBd.dispatchEvent(new window.MouseEvent('click', { bubbles: true })),
    () => rulesBd.dispatchEvent(new Event('cancel', { cancelable: true })),
  ];

  for (const trigger of triggers) {
    api.openDesignRulesModal('drop');
    expect(rulesBd.classList.contains('open')).toBe(true);
    expect(api.hasUnsavedDesignRuleChanges()).toBe(false);
    trigger();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(false);
    expect(rulesBd.classList.contains('open')).toBe(false);
  }
});

test('design rules modal prompts before discarding dirty rule edits across all dismiss triggers and resets manifest dirty state', async () => {
  stubShellChromeDeps();
  const api = await import('panel:rules-modal');
  api.bindShellChrome();
  api.bindDesignRulesModal();

  const rulesBd = byId('rulesModalBackdrop');
  const confirmBd = byId('edsConfirmBackdrop');
  const triggers = [
    () => byId('btnRulesCloseX').click(),
    () => byId('btnRulesCancel').click(),
    () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })),
    () => rulesBd.dispatchEvent(new window.MouseEvent('click', { bubbles: true })),
    () => rulesBd.dispatchEvent(new Event('cancel', { cancelable: true })),
  ];

  for (const trigger of triggers) {
    api.openDesignRulesModal('drop');
    const dropInput = /** @type {HTMLInputElement} */ (byId('rulesEditorPane').querySelector('[data-rkey="dropWarnPct"]'));
    expect(dropInput).not.toBeNull();
    dropInput.value = '4.2';
    dropInput.dispatchEvent(new Event('input', { bubbles: true }));
    expect(api.hasUnsavedDesignRuleChanges()).toBe(true);

    // Dismissing opens confirm modal; canceling keeps modal open and preserves edit
    trigger();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(true);
    expect(rulesBd.classList.contains('open')).toBe(true);
    byId('btnConfirmCancel').click();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(false);
    expect(rulesBd.classList.contains('open')).toBe(true);
    expect(api.hasUnsavedDesignRuleChanges()).toBe(true);

    // Dismissing again and confirming closes modal and discards changes
    trigger();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(true);
    byId('btnConfirmOk').click();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(false);
    expect(rulesBd.classList.contains('open')).toBe(false);
    expect(api.hasUnsavedDesignRuleChanges()).toBe(false);
  }

  // Dirty rulerUnit, canvasControls, and ManifestRulesEditor changes are also guarded and reset on discard
  api.openDesignRulesModal('drop');
  const rulerSel = /** @type {HTMLSelectElement} */ (byId('rulesRulerUnitSelect'));
  expect(rulerSel).not.toBeNull();
  rulerSel.value = 'mil';
  rulerSel.dispatchEvent(new Event('change', { bubbles: true }));
  expect(api.hasUnsavedDesignRuleChanges()).toBe(true);
  byId('btnRulesCancel').click();
  await flushMicrotasks();
  expect(confirmBd.classList.contains('open')).toBe(true);
  byId('btnConfirmOk').click();
  await flushMicrotasks();
  expect(rulesBd.classList.contains('open')).toBe(false);

  api.openDesignRulesModal('power');
  const widthInput = /** @type {HTMLInputElement | null} */ (byId('rulesEditorPane').querySelector('[data-rdim="maxTraceWidthMm"]'));
  expect(widthInput).not.toBeNull();
  widthInput.value = String((Number(widthInput.value) || 0) + 0.5);
  widthInput.dispatchEvent(new Event('input', { bubbles: true }));
  widthInput.dispatchEvent(new Event('change', { bubbles: true }));
  expect(api.hasUnsavedDesignRuleChanges()).toBe(true);
  byId('btnRulesCancel').click();
  await flushMicrotasks();
  expect(confirmBd.classList.contains('open')).toBe(true);
  byId('btnConfirmOk').click();
  await flushMicrotasks();
  expect(rulesBd.classList.contains('open')).toBe(false);

  api.openDesignRulesModal('mf_yaml');
  const yamlArea = /** @type {HTMLTextAreaElement | null} */ (byId('rulesEditorPane').querySelector('textarea'));
  expect(yamlArea).not.toBeNull();
  yamlArea.value = 'version: 2\n';
  yamlArea.dispatchEvent(new Event('input', { bubbles: true }));
  expect(api.ManifestRulesEditor.hasDirtyChanges()).toBe(true);
  expect(api.hasUnsavedDesignRuleChanges()).toBe(true);

  byId('btnRulesCancel').click();
  await flushMicrotasks();
  expect(confirmBd.classList.contains('open')).toBe(true);
  byId('btnConfirmOk').click();
  await flushMicrotasks();
  expect(rulesBd.classList.contains('open')).toBe(false);
  expect(api.ManifestRulesEditor.hasDirtyChanges()).toBe(false);

  // Reopening starts clean and closes immediately without prompting
  api.openDesignRulesModal('mf_yaml');
  expect(api.hasUnsavedDesignRuleChanges()).toBe(false);
  byId('btnRulesCancel').click();
  await flushMicrotasks();
  expect(confirmBd.classList.contains('open')).toBe(false);
  expect(rulesBd.classList.contains('open')).toBe(false);
});

test('Escape closes #edsConfirmBackdrop before #rulesModalBackdrop and prevents concurrent discard prompts', async () => {
  stubShellChromeDeps();
  const api = await import('panel:rules-modal');
  api.bindShellChrome();
  api.bindDesignRulesModal();

  const rulesBd = byId('rulesModalBackdrop');
  const confirmBd = byId('edsConfirmBackdrop');

  api.openDesignRulesModal('drop');
  const dropInput = /** @type {HTMLInputElement} */ (byId('rulesEditorPane').querySelector('[data-rkey="dropWarnPct"]'));
  dropInput.value = '4.5';
  dropInput.dispatchEvent(new Event('input', { bubbles: true }));

  // First Escape opens confirm modal
  document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
  await flushMicrotasks();
  expect(confirmBd.classList.contains('open')).toBe(true);
  expect(rulesBd.classList.contains('open')).toBe(true);

  // Clicking Cancel again while confirm modal is open does not replace/close the confirm modal
  byId('btnRulesCancel').click();
  await flushMicrotasks();
  expect(confirmBd.classList.contains('open')).toBe(true);
  expect(rulesBd.classList.contains('open')).toBe(true);

  // Second Escape closes #edsConfirmBackdrop (canceling discard) while keeping #rulesModalBackdrop open
  document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
  await flushMicrotasks();
  expect(confirmBd.classList.contains('open')).toBe(false);
  expect(rulesBd.classList.contains('open')).toBe(true);
  expect(api.hasUnsavedDesignRuleChanges()).toBe(true);
});

test('rules_config_ota_sync refreshes active rules but preserves open dirty draft', async () => {
  stubShellChromeDeps();
  const api = await import('panel:rules-modal');
  api.bindShellChrome();
  api.bindDesignRulesModal();

  // Open modal and edit draft
  api.openDesignRulesModal('drop');
  const dropInput = /** @type {HTMLInputElement} */ (byId('rulesEditorPane').querySelector('[data-rkey="dropWarnPct"]'));
  dropInput.value = '4.8';
  dropInput.dispatchEvent(new Event('input', { bubbles: true }));
  expect(api.hasUnsavedDesignRuleChanges()).toBe(true);

  // Simulate updated stored/OTA design rules arriving in background
  localStorage.setItem('eprjphys_design_rules_v1', JSON.stringify({ dropWarnPct: 2.5, dropErrorPct: 5.0 }));
  api.EpConfigBus.emitChange(['ota_catalogs'], { source: 'test_ota' });

  // Active rules updated, but open dirty draft is preserved
  expect(api.getActiveDesignRules().dropWarnPct).toBe(2.5);
  expect(api.hasUnsavedDesignRuleChanges()).toBe(true);

  // When modal is closed, OTA sync updates both active and draft cleanly
  api.closeDesignRulesModal();
  localStorage.setItem('eprjphys_design_rules_v1', JSON.stringify({ dropWarnPct: 1.8, dropErrorPct: 4.5 }));
  api.EpConfigBus.emitChange(['ota_catalogs'], { source: 'test_ota' });
  expect(api.getActiveDesignRules().dropWarnPct).toBe(1.8);
  expect(api.hasUnsavedDesignRuleChanges()).toBe(false);
});

test('connect drawer closes immediately when clean and prompts before discarding dirty edits', async () => {
  stubShellChromeDeps();
  const api = await import('panel:settings');
  api.bindShellChrome();

  const connectBd = byId('edsConnectBackdrop');
  const confirmBd = byId('edsConfirmBackdrop');
  const triggers = [
    () => byId('btnCloseConnectDrawer').click(),
    () => byId('btnCancelConnectDrawer').click(),
    () => connectBd.dispatchEvent(new window.MouseEvent('click', { bubbles: true })),
    () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })),
    () => connectBd.dispatchEvent(new Event('cancel', { cancelable: true })),
  ];

  // Clean close across all 4 triggers
  for (const trigger of triggers) {
    api.openConnectDrawer();
    expect(connectBd.classList.contains('open')).toBe(true);
    expect(api.hasUnsavedConnectDrawerChanges()).toBe(false);
    trigger();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(false);
    expect(connectBd.classList.contains('open')).toBe(false);
  }

  // Dirty close across all 4 triggers
  for (const trigger of triggers) {
    api.openConnectDrawer();
    const ownerInp = /** @type {HTMLInputElement} */ (byId('cfgOwner'));
    ownerInp.value = 'human:modified-owner';
    expect(api.hasUnsavedConnectDrawerChanges()).toBe(true);

    trigger();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(true);
    expect(connectBd.classList.contains('open')).toBe(true);
    expect(byId('edsConfirmBody').textContent).toContain('连接设置');
    expect(byId('edsConfirmBody').textContent).not.toContain('工作台');

    // Concurrent click while confirm modal is open is ignored
    byId('btnCancelConnectDrawer').click();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(true);

    // Escape closes confirm modal first, keeping drawer open
    document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(false);
    expect(connectBd.classList.contains('open')).toBe(true);
    expect(ownerInp.value).toBe('human:modified-owner');

    // Confirm discard closes drawer
    trigger();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(true);
    byId('btnConfirmOk').click();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(false);
    expect(connectBd.classList.contains('open')).toBe(false);
  }
});

test('settings drawer holds watermark and canvas controls in draft, guards all dismiss triggers, and commits only on Save', async () => {
  stubShellChromeDeps();
  let persistedWm = { imageEnabled: false, zeroWidthEnabled: false, fields: { build: '', channel: '', author: 'alice', project: '', custom: '' } };
  const setImageEnabled = vi.fn((next) => {
    persistedWm = { ...persistedWm, imageEnabled: Boolean(next) };
  });
  const setZeroWidthEnabled = vi.fn((next) => {
    persistedWm = { ...persistedWm, zeroWidthEnabled: Boolean(next) };
  });
  const setEncodeFields = vi.fn((patch) => {
    persistedWm = { ...persistedWm, fields: { ...persistedWm.fields, ...patch } };
  });
  vi.stubGlobal('EpWatermark', {
    getSettingsLockMode: () => 'unlocked',
    getSettingsState: () => ({
      enabled: persistedWm.imageEnabled || persistedWm.zeroWidthEnabled,
      imageEnabled: persistedWm.imageEnabled,
      zeroWidthEnabled: persistedWm.zeroWidthEnabled,
      lockMode: 'unlocked',
      fields: { ...persistedWm.fields },
    }),
    setImageEnabled,
    setZeroWidthEnabled,
    setEncodeFields,
  });
  let persistedCc = {
    leftClick: 'select',
    leftDblClick: 'locate_eda',
    leftDrag: 'pan',
    middleDrag: 'pan',
    middleClick: 'fit_view',
    rightDrag: 'pan',
    rightClick: 'clear_selection',
    sideBackClick: 'view_back',
    sideForwardClick: 'view_forward',
    fitKey: 'k',
    clearKey: 'Escape',
    probeKey: 'm',
  };
  const updateCanvasControls = vi.fn((next) => {
    persistedCc = { ...persistedCc, ...next };
    return persistedCc;
  });
  vi.stubGlobal('getCanvasControls', () => ({ ...persistedCc }));
  vi.stubGlobal('updateCanvasControls', updateCanvasControls);
  vi.stubGlobal('applyTheme', vi.fn());
  vi.stubGlobal('detectSystemTheme', () => 'light');
  vi.stubGlobal('PerformanceGuard', { syncStatusPill: vi.fn() });

  const api = await import('panel:settings');
  api.bindShellChrome();

  const settingsBd = byId('edsSettingsBackdrop');
  const confirmBd = byId('edsConfirmBackdrop');
  const triggers = [
    () => byId('btnCloseSettingsDrawer').click(),
    () => byId('btnCancelSettingsDrawer').click(),
    () => settingsBd.dispatchEvent(new window.MouseEvent('click', { bubbles: true })),
    () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })),
    () => settingsBd.dispatchEvent(new Event('cancel', { cancelable: true })),
  ];

  // Clean close across all triggers
  for (const trigger of triggers) {
    await api.openSettingsDrawer();
    expect(settingsBd.classList.contains('open')).toBe(true);
    expect(api.hasUnsavedSettingsDrawerChanges()).toBe(false);
    trigger();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(false);
    expect(settingsBd.classList.contains('open')).toBe(false);
  }

  // Dirty close across all triggers leaves EpWatermark and canvas controls untouched
  for (const trigger of triggers) {
    await api.openSettingsDrawer();
    const wmChk = /** @type {HTMLInputElement} */ (byId('cfgWatermarkImageEnabled'));
    wmChk.checked = true;
    wmChk.dispatchEvent(new Event('change', { bubbles: true }));
    const authorInp = /** @type {HTMLInputElement} */ (byId('cfgWmAuthor'));
    authorInp.value = 'bob';
    authorInp.dispatchEvent(new Event('input', { bubbles: true }));

    expect(setImageEnabled).not.toHaveBeenCalled();
    expect(setEncodeFields).not.toHaveBeenCalled();
    expect(api.hasUnsavedSettingsDrawerChanges()).toBe(true);

    trigger();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(true);
    expect(settingsBd.classList.contains('open')).toBe(true);

    // Re-entrant cancel is ignored while confirm modal is open
    byId('btnCancelSettingsDrawer').click();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(true);

    // Continue editing keeps drawer open and draft intact
    byId('btnConfirmCancel').click();
    await flushMicrotasks();
    expect(confirmBd.classList.contains('open')).toBe(false);
    expect(settingsBd.classList.contains('open')).toBe(true);
    expect(authorInp.value).toBe('bob');

    // Confirm discard closes drawer without persisting
    trigger();
    await flushMicrotasks();
    byId('btnConfirmOk').click();
    await flushMicrotasks();
    expect(settingsBd.classList.contains('open')).toBe(false);
    expect(setImageEnabled).not.toHaveBeenCalled();
    expect(setEncodeFields).not.toHaveBeenCalled();
  }

  // Aborting perf-mode confirmation during Save does not commit canvas controls or watermark
  await api.openSettingsDrawer();
  const wmChk = /** @type {HTMLInputElement} */ (byId('cfgWatermarkImageEnabled'));
  wmChk.checked = true;
  wmChk.dispatchEvent(new Event('change', { bubbles: true }));
  const authorInp = /** @type {HTMLInputElement} */ (byId('cfgWmAuthor'));
  authorInp.value = 'charlie';
  authorInp.dispatchEvent(new Event('input', { bubbles: true }));
  const middleSel = /** @type {HTMLSelectElement} */ (byId('cfgCanvasControlsBody').querySelector('[data-ckey="middleClick"]'));
  middleSel.value = 'zoom_out';
  middleSel.dispatchEvent(new Event('change', { bubbles: true }));
  /** @type {HTMLInputElement} */ (byId('cfgPerfModeEnabled')).checked = true;

  const savePromise = api.saveSettingsDrawer();
  await flushMicrotasks();
  expect(confirmBd.classList.contains('open')).toBe(true);
  byId('btnConfirmCancel').click();
  await savePromise;
  expect(settingsBd.classList.contains('open')).toBe(true);
  expect(updateCanvasControls).not.toHaveBeenCalled();
  expect(setEncodeFields).not.toHaveBeenCalled();
  expect(setImageEnabled).not.toHaveBeenCalled();

  // Saving now (perf mode unchecked by cancel) commits both canvas controls and watermark
  await api.saveSettingsDrawer();
  expect(settingsBd.classList.contains('open')).toBe(false);
  expect(updateCanvasControls).toHaveBeenCalledWith(expect.objectContaining({ middleClick: 'zoom_out' }), { replace: true });
  expect(setEncodeFields).toHaveBeenCalledWith(expect.objectContaining({ author: 'charlie' }));
  expect(setImageEnabled).toHaveBeenCalledWith(true);
});

test('cross-dialog transitions between Connect, Settings, Engine Drawer, and Design Rules guard unsaved edits', async () => {
  stubShellChromeDeps();
  const engineOpen = vi.fn(async () => true);
  vi.stubGlobal('EngineController', { open: engineOpen });

  const api = await import('panel:settings');
  api.bindShellChrome();

  const connectBd = byId('edsConnectBackdrop');
  const settingsBd = byId('edsSettingsBackdrop');
  const confirmBd = byId('edsConfirmBackdrop');

  // 1. Dirty Connect -> openSettingsDrawer prompts and aborts when user continues editing
  await api.openConnectDrawer();
  /** @type {HTMLInputElement} */ (byId('cfgOwner')).value = 'human:dirty-connect';
  const toSettings1 = api.openSettingsDrawer();
  await flushMicrotasks();
  expect(confirmBd.classList.contains('open')).toBe(true);
  expect(connectBd.classList.contains('open')).toBe(true);
  expect(settingsBd.classList.contains('open')).toBe(false);
  byId('btnConfirmCancel').click();
  expect(await toSettings1).toBe(false);
  expect(connectBd.classList.contains('open')).toBe(true);
  expect(settingsBd.classList.contains('open')).toBe(false);

  // Confirming discard closes Connect and opens Settings
  const toSettings2 = api.openSettingsDrawer();
  await flushMicrotasks();
  byId('btnConfirmOk').click();
  expect(await toSettings2).toBe(true);
  expect(connectBd.classList.contains('open')).toBe(false);
  expect(settingsBd.classList.contains('open')).toBe(true);

  // 2. Dirty Settings -> openConnectDrawer prompts and aborts when user continues editing
  /** @type {HTMLSelectElement} */ (byId('cfgThemeMode')).value = 'dark';
  const toConnect1 = api.openConnectDrawer();
  await flushMicrotasks();
  expect(confirmBd.classList.contains('open')).toBe(true);
  byId('btnConfirmCancel').click();
  expect(await toConnect1).toBe(false);
  expect(settingsBd.classList.contains('open')).toBe(true);
  expect(connectBd.classList.contains('open')).toBe(false);

  // Confirming discard closes Settings and opens Connect
  const toConnect2 = api.openConnectDrawer();
  await flushMicrotasks();
  byId('btnConfirmOk').click();
  expect(await toConnect2).toBe(true);
  expect(settingsBd.classList.contains('open')).toBe(false);
  expect(connectBd.classList.contains('open')).toBe(true);

  // 3. Dirty Connect -> btnOpenEngineDrawer prompts and aborts if canceled
  /** @type {HTMLInputElement} */ (byId('cfgOwner')).value = 'human:dirty-before-engine';
  byId('btnOpenEngineDrawer').click();
  await flushMicrotasks();
  expect(confirmBd.classList.contains('open')).toBe(true);
  expect(engineOpen).not.toHaveBeenCalled();
  byId('btnConfirmCancel').click();
  await flushMicrotasks();
  expect(connectBd.classList.contains('open')).toBe(true);
  expect(engineOpen).not.toHaveBeenCalled();

  byId('btnOpenEngineDrawer').click();
  await flushMicrotasks();
  byId('btnConfirmOk').click();
  await flushMicrotasks();
  expect(connectBd.classList.contains('open')).toBe(false);
  expect(engineOpen).toHaveBeenCalledTimes(1);
});

test('Design Rules handoff buttons prompt before discarding unsaved rule edits', async () => {
  stubShellChromeDeps();
  const openIntentDrawer = vi.fn();
  const openStyleEditor = vi.fn();
  vi.stubGlobal('openIntentDrawer', openIntentDrawer);
  vi.stubGlobal('TopologyWorkbench', { isOpen: () => false, open: vi.fn(), openStyleEditor });

  const api = await import('panel:rules-modal');
  api.bindShellChrome();
  api.bindDesignRulesModal();

  const rulesBd = byId('rulesModalBackdrop');
  const confirmBd = byId('edsConfirmBackdrop');

  api.openDesignRulesModal('drop');
  const dropInput = /** @type {HTMLInputElement} */ (byId('rulesEditorPane').querySelector('[data-rkey="dropWarnPct"]'));
  dropInput.value = '4.4';
  dropInput.dispatchEvent(new Event('input', { bubbles: true }));
  expect(api.hasUnsavedDesignRuleChanges()).toBe(true);

  // Handoff to Power Intent: cancel keeps Design Rules open and skips handoff
  byId('btnRulesHandoffIntent').click();
  await flushMicrotasks();
  expect(confirmBd.classList.contains('open')).toBe(true);
  byId('btnConfirmCancel').click();
  await flushMicrotasks();
  expect(rulesBd.classList.contains('open')).toBe(true);
  expect(openIntentDrawer).not.toHaveBeenCalled();

  // Handoff to Topology Style: confirm closes Design Rules and completes handoff
  byId('btnRulesHandoffTopology').click();
  await flushMicrotasks();
  expect(confirmBd.classList.contains('open')).toBe(true);
  byId('btnConfirmOk').click();
  await flushMicrotasks();
  expect(rulesBd.classList.contains('open')).toBe(false);
  expect(openStyleEditor).toHaveBeenCalledWith('topo_cards', undefined);
});
