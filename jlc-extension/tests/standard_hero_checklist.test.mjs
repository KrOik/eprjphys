import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import engineHtml from '../iframe/src/html/engine.html?raw';
import shellHtml from '../iframe/src/html/shell_body.html?raw';

const LOCAL_ORIGIN = 'http://127.0.0.1:49620';
const REMOTE_HTTPS_ORIGIN = 'https://solver.example.com';

async function flushMicrotasks(rounds = 8) {
  for (let i = 0; i < rounds; i += 1) {
    await Promise.resolve();
  }
}

function makeHealthyPayload(version = '0.4.3') {
  return {
    ok: true,
    service: 'eprjphys-daemon',
    protocol_version: 1,
    instance_id: 'inst-hero-1',
    version,
    display_version: version,
    base_version: version,
    install_kind: 'uv-tool',
    ownership: 'manual',
    jobs: { running: 0, queued: 0, items: [], recent: [] },
    clients: { eda: 1, mcp: 0, cli: 0 },
  };
}

beforeEach(() => {
  vi.resetModules();
  vi.useFakeTimers();
  localStorage.clear();
  sessionStorage.clear();
  document.body.innerHTML = shellHtml + engineHtml +
    '<div class="canvas-wrap"><canvas id="heatmapCanvas"></canvas></div>';
  vi.stubGlobal('renderRightPane', vi.fn());
  vi.stubGlobal('onEngineReady', vi.fn());
});

afterEach(() => {
  vi.useRealTimers();
});

test('stopped daemon in Standard mode renders 3-step checklist with inline copy actions, retry CTA, and disabled sync/demo', async () => {
  const mod = await import('panel:standard-hero');
  const { EngineController, renderPhysicsCanvasGuide, engineSetupCommands, mocks } = mod;

  const copySpy = vi.fn(async () => true);
  const demoSpy = vi.fn();
  const bannerSpy = vi.fn();
  mocks.getValidatedBridgeBase = () => LOCAL_ORIGIN;
  mocks.copyTextToClipboard = copySpy;
  mocks.handleOpenBuiltinDemo = demoSpy;
  mocks.showBanner = bannerSpy;
  mocks.bridgeRequest = vi.fn(async () => {
    throw new Error('Failed to fetch');
  });

  renderPhysicsCanvasGuide('intro');
  EngineController.init();
  await flushMicrotasks();

  const overlay = document.getElementById('phyCanvasGuideOverlay');
  expect(overlay).toBeTruthy();
  expect(overlay.hidden).toBe(false);

  const steps = overlay.querySelectorAll('.phy-guide-step');
  expect(steps.length).toBe(3);
  expect(steps[0].classList.contains('is-blocked')).toBe(true);
  expect(steps[0].classList.contains('is-done')).toBe(false);

  const snap = EngineController.getReadinessSnapshot();
  expect(snap.phase).toBe('UNAVAILABLE');
  expect(snap.ready).toBe(false);
  expect(snap.isLoopback).toBe(true);
  expect(snap.commands).toEqual(engineSetupCommands(LOCAL_ORIGIN));

  // Inline start/install/uv copy actions are visible and copy the exact commands.
  const startBtn = overlay.querySelector('#btnPhyGuideCopyStart');
  const installBtn = overlay.querySelector('#btnPhyGuideCopyInstall');
  const uvBtn = overlay.querySelector('#btnPhyGuideCopyUv');
  expect(startBtn).toBeTruthy();
  expect(installBtn).toBeTruthy();
  expect(uvBtn).toBeTruthy();

  startBtn.click();
  await flushMicrotasks(2);
  expect(copySpy).toHaveBeenCalledWith(snap.commands.start, { skipWatermark: true, source: 'setup' });
  expect(overlay.querySelector('#phyGuideCopyStatus')?.textContent).toContain('已复制启动命令');

  installBtn.click();
  await flushMicrotasks(2);
  expect(copySpy).toHaveBeenCalledWith(snap.commands.install, { skipWatermark: true, source: 'setup' });

  uvBtn.click();
  await flushMicrotasks(2);
  expect(copySpy).toHaveBeenCalledWith(snap.commands.uv, { skipWatermark: true, source: 'setup' });

  // Retry button is primary CTA; sync stays disabled while offline demo preview stays enabled (PR #174).
  const retryBtn = overlay.querySelector('#btnPhyGuideRetry');
  const syncBtn = overlay.querySelector('#btnPhyGuideSync');
  const demoBtn = overlay.querySelector('#btnPhyGuideDemo');
  expect(retryBtn?.classList.contains('btn-primary')).toBe(true);
  expect(syncBtn?.disabled).toBe(true);
  expect(syncBtn?.hasAttribute('data-std-click')).toBe(false);
  expect(demoBtn?.disabled).toBe(false);

  syncBtn.click();
  await flushMicrotasks(2);
  expect(demoSpy).not.toHaveBeenCalled();
  expect(bannerSpy).not.toHaveBeenCalled();

  demoBtn.click();
  await flushMicrotasks(2);
  expect(demoSpy).toHaveBeenCalledTimes(1);
});

test('PERMISSION_REQUIRED and INCOMPATIBLE display the specific block reason from state.engineBlockReason', async () => {
  const mod = await import('panel:standard-hero');
  const { EngineController, renderPhysicsCanvasGuide, state, EDA_PERMISSION_HINT, mocks } = mod;

  mocks.getValidatedBridgeBase = () => LOCAL_ORIGIN;
  // 1) PERMISSION_REQUIRED
  mocks.bridgeRequest = vi.fn(async () => {
    const err = new Error('External interaction permission denied');
    err.error_code = 'PERMISSION_DENIED';
    throw err;
  });

  renderPhysicsCanvasGuide('intro');
  EngineController.init();
  await flushMicrotasks();

  expect(EngineController.phase).toBe('PERMISSION_REQUIRED');
  expect(state.engineBlockReason).toBe(EDA_PERMISSION_HINT);
  const overlay = document.getElementById('phyCanvasGuideOverlay');
  expect(overlay.querySelector('[data-step="engine"] .phy-guide-reason')?.textContent).toContain(EDA_PERMISSION_HINT);
  expect(overlay.querySelector('#btnPhyGuideSync')?.disabled).toBe(true);

  // 2) INCOMPATIBLE (too-old engine version)
  mocks.bridgeRequest = vi.fn(async (path) => {
    if (path === '/health') return makeHealthyPayload('0.1.0');
    return {};
  });
  await EngineController.retryNow();
  await flushMicrotasks();

  expect(EngineController.phase).toBe('INCOMPATIBLE');
  expect(state.engineBlockReason).toContain('0.1.0');
  expect(overlay.querySelector('[data-step="engine"] .phy-guide-reason')?.textContent).toContain(state.engineBlockReason);
  expect(overlay.querySelector('#btnPhyGuideCopyInstall')).toBeTruthy();
  expect(overlay.querySelector('#btnPhyGuideSync')?.disabled).toBe(true);
});

test('auto-updates #phyCanvasGuideOverlay when daemon transitions from UNAVAILABLE to READY without reload', async () => {
  const mod = await import('panel:standard-hero');
  const { EngineController, renderPhysicsCanvasGuide, state, mocks } = mod;

  const demoSpy = vi.fn();
  mocks.getValidatedBridgeBase = () => LOCAL_ORIGIN;
  mocks.handleOpenBuiltinDemo = demoSpy;

  let online = false;
  mocks.bridgeRequest = vi.fn(async (path) => {
    if (!online) throw new Error('Connection refused');
    if (path === '/health') return makeHealthyPayload('0.4.3');
    if (path.startsWith('/api/v1/lifecycle/')) return makeHealthyPayload('0.4.3');
    if (path === '/api/v1/jobs/list') return { items: [], recent: [] };
    return {};
  });

  renderPhysicsCanvasGuide('intro');
  EngineController.init();
  await flushMicrotasks();

  const overlay = document.getElementById('phyCanvasGuideOverlay');
  expect(EngineController.phase).toBe('UNAVAILABLE');
  expect(overlay.querySelector('#btnPhyGuideSync')?.disabled).toBe(true);
  expect(overlay.querySelector('#btnPhyGuideDemo')?.disabled).toBe(false);

  // Daemon starts -> next retry connects automatically
  online = true;
  await EngineController.retryNow();
  await flushMicrotasks();

  expect(EngineController.phase).toBe('READY');
  expect(state.connected).toBe(true);
  expect(overlay.querySelector('[data-step="engine"]')?.classList.contains('is-done')).toBe(true);

  const syncBtn = overlay.querySelector('#btnPhyGuideSync');
  const demoBtn = overlay.querySelector('#btnPhyGuideDemo');
  expect(syncBtn?.disabled).toBe(false);
  expect(syncBtn?.classList.contains('btn-primary')).toBe(true);
  expect(syncBtn?.getAttribute('data-std-click')).toBe('btnPhysicsPrimary');
  expect(demoBtn?.disabled).toBe(false);

  demoBtn.click();
  expect(demoSpy).toHaveBeenCalledTimes(1);
});

test('secondary engine setup button opens #engineDrawer with #engineSetup expanded', async () => {
  const mod = await import('panel:standard-hero');
  const { EngineController, renderPhysicsCanvasGuide, mocks } = mod;

  mocks.getValidatedBridgeBase = () => LOCAL_ORIGIN;
  mocks.bridgeRequest = vi.fn(async () => {
    throw new Error('Connection refused');
  });

  const drawer = document.getElementById('engineDrawer');
  const setupDetails = document.getElementById('engineSetup');
  setupDetails.open = false;

  renderPhysicsCanvasGuide('intro');
  EngineController.init();
  await flushMicrotasks();

  // Drawer must NOT auto-open on startup.
  expect(drawer.hasAttribute('open')).toBe(false);
  setupDetails.open = false;

  const setupBtn = document.getElementById('btnPhyGuideEngineSetup');
  expect(setupBtn).toBeTruthy();
  setupBtn.click();

  expect(drawer.hasAttribute('open') || drawer.open).toBe(true);
  expect(setupDetails.open).toBe(true);
});

test('remote or HTTPS endpoint shows remote-engine notice instead of local PowerShell commands', async () => {
  const mod = await import('panel:standard-hero');
  const { EngineController, renderPhysicsCanvasGuide, mocks } = mod;

  mocks.getValidatedBridgeBase = () => REMOTE_HTTPS_ORIGIN;
  mocks.bridgeRequest = vi.fn(async () => {
    throw new Error('Remote unreachable');
  });

  renderPhysicsCanvasGuide('intro');
  EngineController.init();
  await flushMicrotasks();

  const snap = EngineController.getReadinessSnapshot();
  expect(snap.commands).toBeNull();
  expect(snap.isRemote).toBe(true);
  expect(snap.isHttps).toBe(true);

  const overlay = document.getElementById('phyCanvasGuideOverlay');
  expect(overlay.querySelector('#phyGuideRemoteNotice')).toBeTruthy();
  expect(overlay.querySelector('#phyGuidePrimaryCmd')).toBeNull();
  expect(overlay.querySelector('#btnPhyGuideCopyStart')).toBeNull();
  expect(overlay.querySelector('#btnPhyGuideCopyInstall')).toBeNull();
});

test('PROBING phase shows non-blocking probing state without error actions', async () => {
  const mod = await import('panel:standard-hero');
  const { EngineController, renderPhysicsCanvasGuide, mocks } = mod;

  mocks.getValidatedBridgeBase = () => LOCAL_ORIGIN;
  // Keep health probe pending so EngineController stays in PROBING.
  mocks.bridgeRequest = vi.fn(() => new Promise(() => {}));

  renderPhysicsCanvasGuide('intro');
  EngineController.init();

  const overlay = document.getElementById('phyCanvasGuideOverlay');
  expect(EngineController.phase).toBe('PROBING');
  expect(overlay.querySelector('[data-step="engine"]')?.classList.contains('is-probing')).toBe(true);
  expect(overlay.querySelector('#btnPhyGuideRetry')).toBeNull();
  expect(overlay.querySelector('#btnPhyGuideSync')?.disabled).toBe(true);
  expect(overlay.querySelector('#btnPhyGuideDemo')?.disabled).toBe(false);
});
