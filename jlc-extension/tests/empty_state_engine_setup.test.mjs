import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import engineHtml from '../iframe/src/html/engine.html?raw';
import shellHtml from '../iframe/src/html/shell_body.html?raw';

const byId = id => document.getElementById(id);
const daemonHealth = {
  ok: true, service: 'eprjphys-daemon', version: '0.4.2-dev',
  protocol_version: 1, instance_id: 'healthy-1', lifecycle_state: 'READY',
};

function mountDom() {
  document.body.innerHTML =
    shellHtml +
    engineHtml +
    '<div id="phyCanvasGuideOverlay"></div>' +
    '<div id="rightBody"></div>' +
    '<button id="btnPhysicsPrimary" type="button"></button>' +
    '<button id="btnLocalFile" type="button"></button>';
}

beforeEach(() => {
  vi.resetModules();
  vi.useFakeTimers();
  localStorage.clear();
  sessionStorage.clear();
  mountDom();
});

afterEach(() => {
  vi.useRealTimers();
});

test('Advanced canvas and pane empty states render identical disconnected readiness and auto-transition on connect', async () => {
  localStorage.setItem('eprjphys.physicsPanel', 'advanced');
  const handleDemo = vi.fn();
  const renderRightPane = vi.fn(() => {
    api.renderEmptyOnboarding(byId('rightBody'));
  });
  vi.stubGlobal('handleOpenBuiltinDemo', handleDemo);
  vi.stubGlobal('renderRightPane', renderRightPane);
  vi.stubGlobal('onEngineReady', vi.fn());
  vi.stubGlobal('bridgeRequest', vi.fn().mockRejectedValue(Error('offline')));

  const api = await import('panel:empty-engine');
  api.initBridgeUrl();
  api.state.connected = false;
  api.state.boardToken = null;
  api.state.analysis = null;

  const stdOverlay = byId('phyCanvasGuideOverlay');
  const advBody = byId('rightBody');

  api.renderPhysicsGuideIntro(stdOverlay);
  api.renderEmptyOnboarding(advBody);

  // Both Standard and Advanced surfaces show the same disconnected banner & primary setup action
  for (const root of [stdOverlay, advBody]) {
    const card = root.querySelector('.phy-empty-state');
    expect(card?.getAttribute('data-engine-ready')).toBe('false');
    expect(root.querySelector('.phy-engine-banner.is-disconnected')).not.toBeNull();
    expect(root.textContent).toContain('计算引擎未连接');
    expect(root.querySelector('[data-empty-action="setup"]')?.textContent).toBe('配置并启动引擎');
    expect(root.querySelector('[data-empty-action="remote"]')?.textContent).toBe('配置远程地址');
    expect(/** @type {HTMLButtonElement} */ (root.querySelector('[data-empty-action="sync"]')).disabled).toBe(true);
    expect(/** @type {HTMLButtonElement} */ (root.querySelector('[data-empty-action="demo"]')).disabled).toBe(true);
  }

  // Transition state.connected via setConnStatus -> both surfaces update automatically
  api.setConnStatus(true, '就绪', daemonHealth);

  for (const root of [stdOverlay, advBody]) {
    const card = root.querySelector('.phy-empty-state');
    expect(card?.getAttribute('data-engine-ready')).toBe('true');
    expect(root.querySelector('.phy-engine-banner.is-ready')).not.toBeNull();
    expect(root.textContent).toContain('本地计算引擎已就绪');
    expect(/** @type {HTMLButtonElement} */ (root.querySelector('[data-empty-action="sync"]')).disabled).toBe(false);
    expect(/** @type {HTMLButtonElement} */ (root.querySelector('[data-empty-action="demo"]')).disabled).toBe(false);
  }

  // Clicking demo button now triggers builtin demo directly
  /** @type {HTMLButtonElement} */ (stdOverlay.querySelector('#btnPhyGuideDemo')).click();
  expect(handleDemo).toHaveBeenCalledTimes(1);
});

test('inline empty-state actions open #engineDrawer on Connection & Setup view and hide developer sections by default', async () => {
  localStorage.setItem('eprjphys.physicsPanel', 'advanced');
  vi.stubGlobal('renderRightPane', vi.fn());
  vi.stubGlobal('onEngineReady', vi.fn());
  vi.stubGlobal('bridgeRequest', vi.fn().mockRejectedValue(Error('offline')));

  const api = await import('panel:empty-engine');
  api.initBridgeUrl();
  api.EngineController.init();
  api.state.connected = false;

  const overlay = byId('phyCanvasGuideOverlay');
  api.renderPhysicsGuideIntro(overlay);

  /** @type {HTMLButtonElement} */ (overlay.querySelector('[data-empty-action="setup"]')).click();

  const drawer = /** @type {HTMLDialogElement} */ (byId('engineDrawer'));
  expect(drawer.hasAttribute('open')).toBe(true);
  expect(byId('enginePanelSetup').hidden).toBe(false);
  expect(byId('enginePanelAdvanced').hidden).toBe(true);
  expect(byId('engineTabSetup').getAttribute('aria-selected')).toBe('true');
  expect(byId('engineTabAdvanced').getAttribute('aria-selected')).toBe('false');
  expect(byId('edsConnectBackdrop').classList.contains('open')).toBe(false);

  // Developer/diagnostic sections live inside the hidden secondary panel
  for (const id of ['engineAgentSetup', 'engineJobsDetails', 'engineUpdates', 'engineTechnical']) {
    expect(byId('enginePanelAdvanced').contains(byId(id))).toBe(true);
  }

  // Switching to Advanced & Developer tab reveals those sections
  byId('engineTabAdvanced').click();
  expect(byId('enginePanelSetup').hidden).toBe(true);
  expect(byId('enginePanelAdvanced').hidden).toBe(false);
  expect(byId('engineTabAdvanced').getAttribute('aria-selected')).toBe('true');

  // Clicking secondary remote URL link opens setup tab with endpoint details expanded
  byId('engineClose').click();
  /** @type {HTMLButtonElement} */ (overlay.querySelector('[data-empty-action="remote"]')).click();
  expect(drawer.hasAttribute('open')).toBe(true);
  expect(byId('enginePanelSetup').hidden).toBe(false);
  expect(/** @type {HTMLDetailsElement} */ (byId('engineEndpointDetails')).open).toBe(true);
});

test('inline endpoint check and apply in #engineDrawer shares validation and remote confirmation without opening #edsConnectBackdrop', async () => {
  vi.stubGlobal('renderRightPane', vi.fn());
  vi.stubGlobal('onEngineReady', vi.fn());
  const fetchMock = vi.fn().mockResolvedValue({ data: daemonHealth });
  vi.stubGlobal('fetch', fetchMock);

  const api = await import('panel:empty-engine');
  api.initBridgeUrl();
  api.EngineController.init();
  api.EngineController.open({ focusEndpoint: true });

  const drawer = /** @type {HTMLDialogElement} */ (byId('engineDrawer'));
  const urlInput = /** @type {HTMLInputElement} */ (byId('engineBridgeUrl'));
  const statusEl = byId('engineBridgeCheckStatus');

  // 1. Loopback port shorthand check passes inline without leaving #engineDrawer
  urlInput.value = '51234';
  byId('engineBtnCheck').click();
  await vi.advanceTimersByTimeAsync(10);
  expect(statusEl.hidden).toBe(false);
  expect(statusEl.dataset.tone).toBe('ok');
  expect(statusEl.textContent).toContain('v0.4.2-dev');
  expect(drawer.hasAttribute('open')).toBe(true);
  expect(byId('edsConnectBackdrop').classList.contains('open')).toBe(false);

  // 2. Applying loopback port updates active endpoint and stays in #engineDrawer
  byId('engineBtnApplyUrl').click();
  await vi.advanceTimersByTimeAsync(10);
  expect(api.getValidatedBridgeBase()).toBe('http://127.0.0.1:51234');
  expect(/** @type {HTMLInputElement} */ (byId('bridgeUrl')).value).toBe('http://127.0.0.1:51234');
  expect(drawer.hasAttribute('open')).toBe(true);
  expect(byId('edsConnectBackdrop').classList.contains('open')).toBe(false);

  // 3. Remote plain-HTTP endpoint triggers the shared security confirmation modal
  const remote = 'http://solver.example.test:51234';
  urlInput.value = remote;
  byId('engineBtnApplyUrl').click();
  await vi.advanceTimersByTimeAsync(10);
  expect(byId('edsConfirmBackdrop').classList.contains('open')).toBe(true);
  expect(byId('edsConfirmBody').textContent).toContain('明文 HTTP');
  expect(drawer.hasAttribute('open')).toBe(true);

  // Accepting confirmation updates active endpoint without opening #edsConnectBackdrop
  api.closeSettingsConfirmModal(true);
  await vi.advanceTimersByTimeAsync(10);
  expect(api.getValidatedBridgeBase()).toBe(remote);
  expect(drawer.hasAttribute('open')).toBe(true);
  expect(byId('edsConnectBackdrop').classList.contains('open')).toBe(false);
});
