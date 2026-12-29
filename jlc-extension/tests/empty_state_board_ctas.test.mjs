import { beforeEach, expect, test, vi } from 'vitest';
import { readFileSync } from 'node:fs';

function mountContainer(html) {
  const div = document.createElement('div');
  div.innerHTML = html;
  document.body.appendChild(div);
  return div;
}

beforeEach(() => {
  vi.resetModules();
  document.body.innerHTML = '<input id="fileInput" type="file" />';
});

test('BoardLoadActions renders all three CTAs and settings link, yielding primary emphasis in standalone mode', async () => {
  const { state, EDS } = await import('panel:empty-ctas');
  state.connected = true;
  state.txRunning = false;
  state.activeBusyTasks = 0;

  // Standalone browser preview mode (no eda.sys_FileManager.getDocumentFile)
  const standaloneHost = mountContainer(EDS.BoardLoadActions({ autoAnalyze: false }));
  const syncStandalone = standaloneHost.querySelector('[data-board-action="sync"]');
  const fileStandalone = standaloneHost.querySelector('[data-board-action="file"]');
  const demoStandalone = standaloneHost.querySelector('[data-board-action="demo"]');
  const settingsStandalone = standaloneHost.querySelector('[data-board-action="settings"]');

  expect(syncStandalone).toBeTruthy();
  expect(fileStandalone).toBeTruthy();
  expect(demoStandalone).toBeTruthy();
  expect(settingsStandalone).toBeTruthy();
  expect(fileStandalone.classList.contains('btn-primary')).toBe(true);
  expect(syncStandalone.classList.contains('btn-primary')).toBe(false);

  // EDA host mode (eda.sys_FileManager.getDocumentFile present)
  vi.stubGlobal('eda', { sys_FileManager: { getDocumentFile: vi.fn() } });
  const edaHost = mountContainer(EDS.BoardLoadActions({ autoAnalyze: false }));
  expect(edaHost.querySelector('[data-board-action="sync"]').classList.contains('btn-primary')).toBe(true);
  expect(edaHost.querySelector('[data-board-action="file"]').classList.contains('btn-primary')).toBe(false);
});

test('bindBoardLoadActions wires fileInput, settings drawer, offline EngineController.open, and busy guards', async () => {
  const openConnectDrawer = vi.fn();
  const showBanner = vi.fn();
  const engineOpen = vi.fn();
  vi.stubGlobal('openConnectDrawer', openConnectDrawer);
  vi.stubGlobal('showBanner', showBanner);
  vi.stubGlobal('EngineController', { open: engineOpen });

  const { state, Bus, EDS } = await import('panel:empty-ctas');
  state.connected = false;
  state.txRunning = false;
  state.activeBusyTasks = 0;

  const fileInput = document.getElementById('fileInput');
  const fileClick = vi.spyOn(fileInput, 'click');

  const host = mountContainer(EDS.BoardLoadActions({ autoAnalyze: false }));
  const onSync = vi.fn();
  const onDemo = vi.fn();
  EDS.bindBoardLoadActions(host, { autoAnalyze: false, onSync, onDemo });

  // Clicking Try Demo Board while disconnected opens EngineController.open() and shows warning banner
  host.querySelector('[data-board-action="demo"]').click();
  expect(engineOpen).toHaveBeenCalledTimes(1);
  expect(showBanner).toHaveBeenCalledTimes(1);
  expect(onDemo).not.toHaveBeenCalled();

  // Clicking Open Local File triggers #fileInput.click()
  host.querySelector('[data-board-action="file"]').click();
  expect(fileClick).toHaveBeenCalledTimes(1);

  // Clicking Settings link opens connect drawer
  host.querySelector('[data-board-action="settings"]').click();
  expect(openConnectDrawer).toHaveBeenCalledTimes(1);

  // Busy guard disables all three board-load buttons and blocks duplicate invocations
  state.connected = true;
  state.activeBusyTasks = 1;
  Bus.emit('context', {});
  expect(host.querySelector('[data-board-action="sync"]').disabled).toBe(true);
  expect(host.querySelector('[data-board-action="file"]').disabled).toBe(true);
  expect(host.querySelector('[data-board-action="demo"]').disabled).toBe(true);
  host.querySelector('[data-board-action="sync"]').click();
  host.querySelector('[data-board-action="demo"]').click();
  expect(onSync).not.toHaveBeenCalled();
  expect(onDemo).not.toHaveBeenCalled();

  // Clearing busy re-enables buttons and allows demo click
  state.activeBusyTasks = 0;
  Bus.emit('context', {});
  expect(host.querySelector('[data-board-action="demo"]').disabled).toBe(false);
  host.querySelector('[data-board-action="demo"]').click();
  expect(onDemo).toHaveBeenCalledTimes(1);
});

test('handleOpenBuiltinDemo respects autoAnalyze=false and opens EngineController when offline', async () => {
  const showBanner = vi.fn();
  const showErrorBanner = vi.fn();
  const engineOpen = vi.fn();
  const handleAnalyze = vi.fn();
  const applyAutoWorkspaceFromInspect = vi.fn();
  const clearEdaHighlights = vi.fn().mockResolvedValue(undefined);
  const bridgeRequest = vi.fn().mockResolvedValue({
    board_token: 'demo_tok_1',
    filename: 'EprjPhys示例板.epro2',
    sample: { id: 'builtin' },
    rails: [{ net: '3V3', analyzable: true }],
    default_rail: '3V3',
    workspace: { repo_root: '/tmp/demo-ws', board_path: '/tmp/demo-ws/demo.epro2' },
  });

  vi.stubGlobal('showBanner', showBanner);
  vi.stubGlobal('showErrorBanner', showErrorBanner);
  vi.stubGlobal('EngineController', { open: engineOpen });
  vi.stubGlobal('handleAnalyze', handleAnalyze);
  vi.stubGlobal('applyAutoWorkspaceFromInspect', applyAutoWorkspaceFromInspect);
  vi.stubGlobal('clearEdaHighlights', clearEdaHighlights);
  vi.stubGlobal('bridgeRequest', bridgeRequest);
  vi.stubGlobal('getValidatedBridgeBase', () => 'http://127.0.0.1:49620');
  vi.stubGlobal('VaultSecurity', { sealUpload: vi.fn().mockResolvedValue(true) });
  vi.stubGlobal('TopologyWorkbench', { invalidate: vi.fn() });
  vi.stubGlobal('setParseWarnings', vi.fn());
  vi.stubGlobal('resetBoardAnalysisState', vi.fn());
  vi.stubGlobal('renderRailOptions', (sel, val) => {
    const opt = document.createElement('option');
    opt.value = val;
    sel.appendChild(opt);
    sel.value = val;
  });
  vi.stubGlobal('seedRailRolesFromRails', () => ({}));
  vi.stubGlobal('syncRailInputs', vi.fn());
  vi.stubGlobal('focusRailPrimaryLayer', vi.fn());
  vi.stubGlobal('renderHeatmap', vi.fn());
  vi.stubGlobal('renderIntentDrawer', vi.fn());
  vi.stubGlobal('loadIntentFromBridge', vi.fn().mockResolvedValue(null));
  vi.stubGlobal('renderRailQuickBar', vi.fn());
  vi.stubGlobal('setConnStatus', vi.fn());
  vi.stubGlobal('clearBoardPowerIntent', vi.fn());

  document.body.innerHTML += '<span id="boardInfo"></span><select id="railSelect"></select><span id="railHint"></span>';

  const { state, handleOpenBuiltinDemo } = await import('panel:empty-ctas');

  // Offline opens EngineController instead of failing silently
  state.connected = false;
  await handleOpenBuiltinDemo({ autoAnalyze: false });
  expect(engineOpen).toHaveBeenCalledTimes(1);
  expect(bridgeRequest).not.toHaveBeenCalled();

  // Online with autoAnalyze=false loads demo board & managed workspace without calling handleAnalyze
  vi.useFakeTimers();
  try {
    state.connected = true;
    await handleOpenBuiltinDemo({ autoAnalyze: false });
    await vi.runAllTimersAsync();
    expect(bridgeRequest).toHaveBeenCalledWith(
      '/api/v1/inspect',
      'POST',
      expect.objectContaining({ sample: 'builtin' }),
      expect.any(Object),
    );
    expect(state.boardToken).toBe('demo_tok_1');
    expect(applyAutoWorkspaceFromInspect).toHaveBeenCalledWith(
      { repo_root: '/tmp/demo-ws', board_path: '/tmp/demo-ws/demo.epro2' },
      { silent: true },
    );
    expect(handleAnalyze).not.toHaveBeenCalled();
    expect(state.activeBusyTasks).toBe(0);
  } finally {
    vi.useRealTimers();
  }
});

test('all six non-Physics workspaces use EDS.BoardLoadActions instead of connect-drawer primary CTAs', () => {
  const files = [
    '../iframe/src/js/ws_review.js',
    '../iframe/src/js/ws_signoff.js',
    '../iframe/src/js/ws_versions.js',
    '../iframe/src/js/ws_analytics.js',
    '../iframe/src/js/gnd_workbench.js',
    '../iframe/src/js/topology_workbench.js',
  ];
  for (const rel of files) {
    const src = readFileSync(new URL(rel, import.meta.url), 'utf8');
    expect(src).toContain('EDS.BoardLoadActions(');
    expect(src).toContain('EDS.bindBoardLoadActions(');
  }
});
