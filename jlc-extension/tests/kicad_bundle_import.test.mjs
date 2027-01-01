import fs from 'node:fs';
import path from 'node:path';
import { beforeEach, expect, test, vi } from 'vitest';

function mountContainer(html) {
  const wrap = document.createElement('div');
  wrap.innerHTML = html;
  document.body.appendChild(wrap);
  return wrap;
}

beforeEach(() => {
  vi.resetModules();
  vi.unstubAllGlobals();
  document.body.innerHTML = '';
});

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

function stubBoardInspectGlobals(bridgeRequestImpl) {
  document.body.innerHTML =
    '<div id="boardInfo"></div>' +
    '<select id="railSelect"></select>' +
    '<div id="railHint"></div>' +
    '<input id="inputVoltage" />' +
    '<input id="inputCurrent" />';
  const showBanner = vi.fn();
  const showErrorBanner = vi.fn();
  const exportedFileBytes = vi.fn(async (file) => new Uint8Array([1, 2, 3, (file && file.name ? file.name.length : 4) & 0xff]));
  const fileOrBlobToBase64 = vi.fn(async (buf) => Buffer.from(buf).toString('base64'));
  vi.stubGlobal('bridgeRequest', bridgeRequestImpl);
  vi.stubGlobal('showBanner', showBanner);
  vi.stubGlobal('showErrorBanner', showErrorBanner);
  vi.stubGlobal('exportedFileBytes', exportedFileBytes);
  vi.stubGlobal('fileOrBlobToBase64', fileOrBlobToBase64);
  vi.stubGlobal('clearEdaHighlights', vi.fn().mockResolvedValue(undefined));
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
  vi.stubGlobal('setControlsLocked', vi.fn());
  vi.stubGlobal('currentPcbScene', vi.fn(() => null));
  vi.stubGlobal('ensureBoardScene', vi.fn().mockResolvedValue(null));
  vi.stubGlobal('applyAutoWorkspaceFromInspect', vi.fn());
  vi.stubGlobal('handleAnalyze', vi.fn());
  vi.stubGlobal('renderRoleEditor', vi.fn());
  vi.stubGlobal('renderRailOptions', (sel, val) => {
    const opt = document.createElement('option');
    opt.value = val;
    sel.appendChild(opt);
    sel.value = val;
  });
  vi.stubGlobal('clearBoardPowerIntent', vi.fn());
  vi.stubGlobal('clearAutoWorkspaceBinding', vi.fn());
  vi.stubGlobal('seedRailRolesFromRails', vi.fn(() => ({})));
  vi.stubGlobal('renderHeatmap', vi.fn());
  vi.stubGlobal('renderIntentDrawer', vi.fn());
  vi.stubGlobal('loadIntentFromBridge', vi.fn().mockResolvedValue(null));
  vi.stubGlobal('setConnStatus', vi.fn());
  vi.stubGlobal('getValidatedBridgeBase', () => 'http://127.0.0.1:49620');
  vi.stubGlobal('CLIENT_ID', 'test-client');
  vi.stubGlobal('BUILD_STAMP', 'test-stamp');
  return { showBanner, showErrorBanner, exportedFileBytes, fileOrBlobToBase64 };
}

test('ws_physics.html #fileInput enables multiple selection and accepts KiCad bundle formats', () => {
  const htmlPath = path.resolve(import.meta.dirname, '../iframe/src/html/ws_physics.html');
  const html = fs.readFileSync(htmlPath, 'utf8');
  const doc = mountContainer(html);
  const input = doc.querySelector('#fileInput');
  expect(input).toBeTruthy();
  expect(input.hasAttribute('multiple')).toBe(true);
  const accept = String(input.getAttribute('accept') || '');
  for (const ext of ['.kicad_pcb', '.kicad_pro', '.kicad_sch', '.zip', '.epro2', '.epcb2', '.epru', '.eprj3']) {
    expect(accept).toContain(ext);
  }
});

test('BridgeProtocol.EXPORT_EXT_RE accepts KiCad sidecars and .zip archives', async () => {
  const { BridgeProtocol } = await import('panel:bridge');
  expect(BridgeProtocol.EXPORT_EXT_RE.test('power_ctrl.kicad_pcb')).toBe(true);
  expect(BridgeProtocol.EXPORT_EXT_RE.test('power_ctrl.kicad_pro')).toBe(true);
  expect(BridgeProtocol.EXPORT_EXT_RE.test('power_ctrl.kicad_sch')).toBe(true);
  expect(BridgeProtocol.EXPORT_EXT_RE.test('power_ctrl.zip')).toBe(true);
  expect(BridgeProtocol.EXPORT_EXT_RE.test('board.epro2')).toBe(true);
  expect(BridgeProtocol.EXPORT_EXT_RE.test('logo.png')).toBe(false);
});

test('multi-file drop groups matching KiCad sidecars, ignores unrelated extras, and sends sidecar_files', async () => {
  const bridgeRequest = vi.fn().mockResolvedValue({
    board_token: 'kicad_bundle_tok_1',
    filename: 'power_ctrl.kicad_pcb',
    rails: [{ net: 'VCC_3V3', analyzable: true }],
    default_rail: 'VCC_3V3',
    kicad_bundle: {
      source_format: 'multi_file',
      pcb_file: 'power_ctrl.kicad_pcb',
      project_file: 'power_ctrl.kicad_pro',
      schematic_file: 'power_ctrl.kicad_sch',
      sidecars_loaded: ['power_ctrl.kicad_pro', 'power_ctrl.kicad_sch'],
      has_project: true,
      has_schematic: true,
      bundle_mode: 'full_project',
    },
    schematic_diag: {
      reason_code: 'kicad_project_loaded',
    },
  });
  const { showBanner, exportedFileBytes } = stubBoardInspectGlobals(bridgeRequest);
  const { state, bindWorkspaceBoardDrop } = await import('panel:empty-ctas');
  state.connected = true;
  state.txRunning = false;
  state.activeBusyTasks = 0;
  state.autoAnalyzeOnLoad = false;

  const host = mountContainer('<div id="edsWsHost"></div>').firstElementChild;
  bindWorkspaceBoardDrop(host);

  const overlay = host.querySelector('.eds-board-drop-overlay');
  expect(overlay).toBeTruthy();
  for (const chip of ['.kicad_pcb', '.kicad_pro', '.kicad_sch', '.zip', '.epro2', '.epcb2', '.epru', '.eprj3']) {
    expect(overlay.textContent).toContain(chip);
  }

  const droppedFiles = [
    { name: 'power_ctrl.kicad_pcb' },
    { name: 'power_ctrl.kicad_pro' },
    { name: 'power_ctrl.kicad_sch' },
    { name: 'other_board.kicad_pro' },
    { name: 'README.txt' },
  ];

  host.dispatchEvent(createDragEvent('dragenter', { files: droppedFiles }));
  expect(host.classList.contains('is-board-drag-over')).toBe(true);
  expect(overlay.textContent).toContain('power_ctrl.kicad_pcb');
  expect(overlay.textContent).toContain('power_ctrl.kicad_pro');
  expect(overlay.textContent).toContain('power_ctrl.kicad_sch');

  host.dispatchEvent(createDragEvent('drop', { files: droppedFiles }));
  await vi.waitFor(() => {
    expect(bridgeRequest).toHaveBeenCalledWith(
      '/api/v1/inspect',
      'POST',
      expect.objectContaining({
        filename: 'power_ctrl.kicad_pcb',
        sidecar_files: [
          expect.objectContaining({ filename: 'power_ctrl.kicad_pro' }),
          expect.objectContaining({ filename: 'power_ctrl.kicad_sch' }),
        ],
      }),
      expect.any(Object),
    );
  });

  // Only primary + 2 matching sidecars were read; unrelated README.txt and other_board.kicad_pro ignored.
  expect(exportedFileBytes).toHaveBeenCalledTimes(3);
  await vi.waitFor(() => {
    const okBanner = showBanner.mock.calls.find((call) => call[1] === 'ok');
    expect(okBanner).toBeTruthy();
    expect(okBanner[0]).toContain('power_ctrl.kicad_pro');
    expect(okBanner[0]).toContain('power_ctrl.kicad_sch');
  });
});

test('multi-file file picker selection and single .zip drop upload correctly', async () => {
  const bridgeRequest = vi.fn().mockResolvedValue({
    board_token: 'kicad_zip_tok_1',
    filename: 'power_ctrl.kicad_pcb',
    rails: [{ net: 'VCC_3V3', analyzable: true }],
    default_rail: 'VCC_3V3',
    kicad_bundle: {
      source_format: 'zip',
      sidecars_loaded: ['power_ctrl.kicad_pro'],
      bundle_mode: 'with_project',
    },
  });
  stubBoardInspectGlobals(bridgeRequest);
  const { state, handleLocalFileChange, bindWorkspaceBoardDrop } = await import('panel:empty-ctas');
  state.connected = true;
  state.txRunning = false;
  state.activeBusyTasks = 0;
  state.autoAnalyzeOnLoad = false;

  // 1. Multi-file selection via #fileInput change event
  const fakeInput = {
    files: [{ name: 'board.kicad_pcb' }, { name: 'board.kicad_pro' }],
    value: 'C:\\fakepath\\board.kicad_pcb',
  };
  await handleLocalFileChange({ target: fakeInput });
  expect(fakeInput.value).toBe('');
  expect(bridgeRequest).toHaveBeenCalledWith(
    '/api/v1/inspect',
    'POST',
    expect.objectContaining({
      filename: 'board.kicad_pcb',
      sidecar_files: [expect.objectContaining({ filename: 'board.kicad_pro' })],
    }),
    expect.any(Object),
  );

  // 2. Single .zip drop
  bridgeRequest.mockClear();
  const host = mountContainer('<div id="edsWsHost"></div>').firstElementChild;
  bindWorkspaceBoardDrop(host);
  host.dispatchEvent(createDragEvent('drop', { files: [{ name: 'power_ctrl.zip' }] }));
  await vi.waitFor(() => {
    expect(bridgeRequest).toHaveBeenCalledWith(
      '/api/v1/inspect',
      'POST',
      expect.objectContaining({ filename: 'power_ctrl.zip' }),
      expect.any(Object),
    );
  });
});

test('standalone .kicad_pcb shows non-blocking notice and invalid combinations show warning banners', async () => {
  const bridgeRequest = vi.fn().mockResolvedValue({
    board_token: 'kicad_single_tok',
    filename: 'solo.kicad_pcb',
    rails: [{ net: 'VCC', analyzable: true }],
    default_rail: 'VCC',
    kicad_bundle: {
      source_format: 'single_pcb',
      sidecars_loaded: [],
      bundle_mode: 'pcb_only',
    },
  });
  const { showBanner, exportedFileBytes } = stubBoardInspectGlobals(bridgeRequest);
  const { state, bindWorkspaceBoardDrop } = await import('panel:empty-ctas');
  state.connected = true;
  state.txRunning = false;
  state.activeBusyTasks = 0;
  state.autoAnalyzeOnLoad = false;

  const host = mountContainer('<div id="edsWsHost"></div>').firstElementChild;
  bindWorkspaceBoardDrop(host);

  // Standalone .kicad_pcb
  host.dispatchEvent(createDragEvent('drop', { files: [{ name: 'solo.kicad_pcb' }] }));
  await vi.waitFor(() => {
    expect(bridgeRequest).toHaveBeenCalledTimes(1);
    const okBanner = showBanner.mock.calls.find((call) => call[1] === 'ok');
    expect(okBanner).toBeTruthy();
    expect(okBanner[0]).toContain('.kicad_pro');
  });
  expect(showBanner.mock.calls.some((call) => call[1] === 'warn' || call[1] === 'err')).toBe(false);

  // Multiple .kicad_pcb files rejected before reading bytes
  showBanner.mockClear();
  exportedFileBytes.mockClear();
  bridgeRequest.mockClear();
  host.dispatchEvent(createDragEvent('drop', {
    files: [{ name: 'a.kicad_pcb' }, { name: 'b.kicad_pcb' }],
  }));
  expect(showBanner).toHaveBeenCalledTimes(1);
  expect(showBanner.mock.calls[0][1]).toBe('warn');
  expect(exportedFileBytes).not.toHaveBeenCalled();
  expect(bridgeRequest).not.toHaveBeenCalled();

  // Orphan .kicad_pro without .kicad_pcb rejected before reading bytes
  showBanner.mockClear();
  host.dispatchEvent(createDragEvent('drop', {
    files: [{ name: 'orphan.kicad_pro' }],
  }));
  expect(showBanner).toHaveBeenCalledTimes(1);
  expect(showBanner.mock.calls[0][1]).toBe('warn');
  expect(showBanner.mock.calls[0][0]).toContain('orphan.kicad_pro');
  expect(exportedFileBytes).not.toHaveBeenCalled();
  expect(bridgeRequest).not.toHaveBeenCalled();
});

test('ws_signoff_s6 translates KiCad project bundle and standalone diagnostic codes', () => {
  const s6Path = path.resolve(import.meta.dirname, '../iframe/src/js/ws_signoff_s6.js');
  const s6Source = fs.readFileSync(s6Path, 'utf8');
  expect(s6Source).toContain('kicad_project_loaded');
  expect(s6Source).toContain('kicad_sch_loaded');
  expect(s6Source).toContain('kicad_project_without_sch');
  expect(s6Source).toContain('kicad_project_bundle');
});
