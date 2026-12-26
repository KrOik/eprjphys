import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import engineHtml from '../iframe/src/html/engine.html?raw';
import shellHtml from '../iframe/src/html/shell_body.html?raw';

const byId = id => document.getElementById(id);
const local = 'http://127.0.0.1:49620';

beforeEach(() => {
  vi.resetModules();
  vi.useFakeTimers();
  localStorage.clear();
  sessionStorage.clear();
  document.body.innerHTML = shellHtml + engineHtml;
});
afterEach(() => vi.useRealTimers());

test('path visibility and edit locks are independent for both inputs', async () => {
  const settings = await import('panel:settings');
  const repo = byId('cfgRepoRoot');
  const board = byId('cfgBoardPath');
  const eye = byId('btnToggleRepoMask');
  for (const field of [repo, board]) {
    expect(field.readOnly).toBe(true);
    expect(field.classList.contains('eds-path-masked')).toBe(false);
    expect(field.style.filter).toBe('');
  }
  settings.setupMaskedPathControl(repo, eye);
  settings.setupMaskedPathControl(board, byId('btnToggleBoardMask'));
  settings.setPathEditUnlocked(false);
  expect(repo.dataset.masked).toBe('0');
  eye.click();
  settings.setPathEditUnlocked(true);
  expect(repo.readOnly).toBe(false);
  expect(repo.classList.contains('eds-path-masked')).toBe(true);
  expect(board.dataset.masked).toBe('0');
  settings.setPathEditUnlocked(false);
  expect(repo.dataset.masked).toBe('1');
  eye.click();
  expect(repo.dataset.masked).toBe('0');
  expect(repo.readOnly).toBe(true);
});

test('daemon log hints reflect the actual port and hide local paths on a remote', async () => {
  const { syncDaemonLogHint } = await import('panel:settings');
  for (const [url, port] of [['', 49620], ['http://localhost:51234', 51234], ['https://[::1]', 443]]) {
    syncDaemonLogHint(url);
    expect(byId('cfgDaemonLog').textContent.endsWith('%TEMP%\\eprjphys-daemon-' + port + '.log')).toBe(true);
    expect(byId('cfgLauncherLog').hidden).toBe(false);
  }
  syncDaemonLogHint('https://remote.example:51234');
  expect(byId('cfgDaemonLog').textContent).toContain('服务端');
  expect(byId('cfgDaemonLog').textContent).not.toContain('%TEMP%');
  expect(byId('cfgLauncherLog').hidden).toBe(true);
});

test('manual retry handles offline, permission and protocol errors without opening a dialog', async () => {
  vi.stubGlobal('eda', {});
  vi.stubGlobal('getValidatedBridgeBase', () => 'http://localhost:51234');
  const request = vi.fn().mockRejectedValue(Error('offline'));
  vi.stubGlobal('bridgeRequest', request);
  const { EngineController: engine, handleCheckBridge } = await import('panel:engine');
  const drawer = byId('engineDrawer');
  await handleCheckBridge();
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
