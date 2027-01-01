// @vitest-environment jsdom
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

function mountContainer(html) {
  const host = document.createElement('div');
  host.innerHTML = html;
  document.body.appendChild(host);
  return host;
}

function createDragEvent(type, { files = [], types = ['Files'] } = {}) {
  const ev = new window.Event(type, { bubbles: true, cancelable: true });
  Object.defineProperty(ev, 'dataTransfer', {
    configurable: true,
    value: {
      files,
      types,
      dropEffect: 'none',
    },
  });
  return ev;
}

function stubBoardInspectGlobals(bridgeRequest) {
  const showBanner = vi.fn();
  const showErrorBanner = vi.fn();
  const exportedFileBytes = vi.fn().mockResolvedValue(new Uint8Array([0x3c, 0x3f, 0x78, 0x6d]));
  const fileOrBlobToBase64 = vi.fn().mockResolvedValue('PD94bQ==');
  vi.stubGlobal('bridgeRequest', bridgeRequest);
  vi.stubGlobal('showBanner', showBanner);
  vi.stubGlobal('showErrorBanner', showErrorBanner);
  vi.stubGlobal('exportedFileBytes', exportedFileBytes);
  vi.stubGlobal('fileOrBlobToBase64', fileOrBlobToBase64);
  vi.stubGlobal('clearBanner', vi.fn());
  vi.stubGlobal('syncRailQuickBar', vi.fn());
  vi.stubGlobal('syncBoardReadiness', vi.fn());
  vi.stubGlobal('syncBoardSummaryCard', vi.fn());
  vi.stubGlobal('resetDcBaseline', vi.fn());
  vi.stubGlobal('clearBoardPowerIntent', vi.fn());
  vi.stubGlobal('clearEdaHighlights', vi.fn().mockResolvedValue(undefined));
  vi.stubGlobal('getValidatedBridgeBase', () => 'http://127.0.0.1:49620');
  vi.stubGlobal('VaultSecurity', { sealUpload: vi.fn().mockResolvedValue(true) });
  vi.stubGlobal('TopologyWorkbench', { invalidate: vi.fn() });
  vi.stubGlobal('setParseWarnings', vi.fn());
  vi.stubGlobal('renderParseWarningsBar', vi.fn());
  vi.stubGlobal('hideCanvasTooltip', vi.fn());
  vi.stubGlobal('updateCachePill', vi.fn());
  vi.stubGlobal('updateDirtyUi', vi.fn());
  vi.stubGlobal('updateRailsTabBadge', vi.fn());
  vi.stubGlobal('updateOverviewTabBadge', vi.fn());
  vi.stubGlobal('updateImpedanceTabBadge', vi.fn());
  vi.stubGlobal('renderKpis', vi.fn());
  vi.stubGlobal('renderLayerTabs', vi.fn());
  vi.stubGlobal('renderRightPane', vi.fn());
  vi.stubGlobal('invalidateBoardClientCache', vi.fn());
  vi.stubGlobal('invalidateSignoff', vi.fn());
  vi.stubGlobal('clearAutoWorkspaceBinding', vi.fn());
  vi.stubGlobal('setControlsLocked', vi.fn());
  vi.stubGlobal('currentPcbScene', vi.fn(() => null));
  vi.stubGlobal('ensureBoardScene', vi.fn().mockResolvedValue(null));
  vi.stubGlobal('resetBoardAnalysisState', vi.fn());
  vi.stubGlobal('applyAutoWorkspaceFromInspect', vi.fn());
  vi.stubGlobal('handleAnalyze', vi.fn());
  vi.stubGlobal('renderRailOptions', vi.fn());
  vi.stubGlobal('seedRailRolesFromRails', () => ({}));
  vi.stubGlobal('syncRailInputs', vi.fn());
  vi.stubGlobal('focusRailPrimaryLayer', vi.fn());
  vi.stubGlobal('renderHeatmap', vi.fn());
  vi.stubGlobal('renderIntentDrawer', vi.fn());
  vi.stubGlobal('loadIntentFromBridge', vi.fn().mockResolvedValue(null));
  vi.stubGlobal('renderRailQuickBar', vi.fn());
  vi.stubGlobal('setConnStatus', vi.fn());
  vi.stubGlobal('renderRoleEditor', vi.fn());
  document.body.innerHTML += '<input id="inputVoltage" /><input id="inputCurrent" /><span id="boardInfo"></span><select id="railSelect"></select><span id="railHint"></span>';
  return { showBanner, showErrorBanner, exportedFileBytes, fileOrBlobToBase64 };
}

beforeEach(() => {
  document.body.innerHTML = '<input id="fileInput" type="file" />';
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.body.innerHTML = '';
});

test('fileInput and BoardLoadActions expose grouped Native EDA and Neutral Manufacturing (IPC-2581 & ODB++) chips and export tip', async () => {
  const wsPhysicsHtml = readFileSync(resolve(process.cwd(), 'iframe/src/html/ws_physics.html'), 'utf8');
  const match = wsPhysicsHtml.match(/id="fileInput"[^>]*accept="([^"]+)"/);
  expect(match).toBeTruthy();
  const accepted = match[1].split(',').map((s) => s.trim());
  expect(accepted).toEqual(
    expect.arrayContaining(['.epro2', '.epcb2', '.epru', '.eprj3', '.kicad_pcb', '.xml', '.cvg', '.tgz', '.tar.gz', '.zip']),
  );

  const { state, EDS } = await import('panel:empty-ctas');
  state.connected = true;
  state.txRunning = false;
  state.activeBusyTasks = 0;

  const host = mountContainer(EDS.BoardLoadActions({ autoAnalyze: false }));
  const dropZone = host.querySelector('[data-board-action="file-drop"]');
  expect(dropZone).toBeTruthy();
  expect(dropZone.textContent).toContain('IPC-2581 (.xml, .cvg)');
  expect(dropZone.textContent).toContain('ODB++ (.tgz, .tar.gz, .zip)');
  expect(dropZone.querySelectorAll('.eds-board-format-row').length).toBe(2);

  const tip = host.querySelector('.eds-board-export-tip');
  expect(tip).toBeTruthy();
  expect(tip.textContent).toContain('Altium Designer');
  expect(tip.textContent).toContain('IPC-2581');
  expect(tip.textContent).toContain('ODB++');
});

test('drag-and-drop imports IPC-2581 (.xml, .cvg) and ODB++ (.tgz, .tar.gz, .zip) via /api/v1/inspect', async () => {
  const bridgeRequest = vi.fn().mockResolvedValue({
    board_token: 'neutral_tok_1',
    filename: 'board.tar.gz',
    rails: [{ net: '+3V3', analyzable: true }],
    default_rail: '+3V3',
  });
  const { showBanner, showErrorBanner } = stubBoardInspectGlobals(bridgeRequest);
  const { state, bindWorkspaceBoardDrop } = await import('panel:empty-ctas');
  state.connected = true;
  state.txRunning = false;
  state.activeBusyTasks = 0;
  state.autoAnalyzeOnLoad = false;

  const host = mountContainer('<div id="edsWsHost"><section class="eds-ws-panel active"></section></div>').firstElementChild;
  bindWorkspaceBoardDrop(host);

  for (const name of ['main.xml', 'main.cvg', 'fab.tgz', 'fab.tar.gz', 'fab.zip']) {
    bridgeRequest.mockClear();
    host.dispatchEvent(createDragEvent('drop', { files: [{ name }] }));
    await vi.waitFor(() => {
      expect(bridgeRequest).toHaveBeenCalledWith(
        '/api/v1/inspect',
        'POST',
        expect.objectContaining({ filename: name }),
        expect.anything(),
      );
    });
  }
  expect(showBanner.mock.calls.filter((c) => c[1] === 'warn' || c[1] === 'err')).toEqual([]);
  expect(showErrorBanner).not.toHaveBeenCalled();
});

test('dropping .PcbDoc or .brd shows actionable IPC-2581/ODB++ export guidance with one-click retry', async () => {
  const bridgeRequest = vi.fn();
  const { showBanner } = stubBoardInspectGlobals(bridgeRequest);
  const { state, bindWorkspaceBoardDrop } = await import('panel:empty-ctas');
  state.connected = true;
  state.txRunning = false;
  state.activeBusyTasks = 0;

  const host = mountContainer('<div id="edsWsHost"><section class="eds-ws-panel active"></section></div>').firstElementChild;
  bindWorkspaceBoardDrop(host);

  host.dispatchEvent(createDragEvent('drop', { files: [{ name: 'controller.PcbDoc' }] }));
  expect(bridgeRequest).not.toHaveBeenCalled();
  expect(showBanner).toHaveBeenCalledTimes(1);
  const [msg, level, opts] = showBanner.mock.calls[0];
  expect(level).toBe('warn');
  expect(msg).toContain('IPC-2581');
  expect(msg).toContain('ODB++');
  expect(opts.title).toContain('.PcbDoc');
  expect(Array.isArray(opts.hints)).toBe(true);
  expect(opts.hints.length).toBeGreaterThanOrEqual(2);
  expect(typeof opts.onRetry).toBe('function');

  // Clicking retry opens the file picker
  const fileInput = document.getElementById('fileInput');
  const fileClick = vi.spyOn(fileInput, 'click');
  opts.onRetry();
  expect(fileClick).toHaveBeenCalledTimes(1);

  // Allegro .brd also displays actionable guidance
  showBanner.mockClear();
  host.dispatchEvent(createDragEvent('drop', { files: [{ name: 'carrier.brd' }] }));
  expect(showBanner).toHaveBeenCalledTimes(1);
  expect(showBanner.mock.calls[0][2].title).toContain('.brd');
});
