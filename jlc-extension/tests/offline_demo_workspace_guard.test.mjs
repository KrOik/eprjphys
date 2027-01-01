import { beforeEach, expect, test, vi } from 'vitest';

function setupShellDom() {
  document.body.innerHTML = `
    <div id="ctxOfflineDemoBadge" hidden>
      <button type="button" id="btnOfflineDemoConnect">连接引擎</button>
    </div>
    <span id="edsWsTitle"></span>
    <span id="edsWsSubtitle"></span>
    <div id="edsWsSecondary"></div>
    <div id="edsWsPrimarySlot"></div>
    <div id="edsInspectorTitle"></div>
    <div id="edsInspectorBody"></div>
    <div id="wsPanelPhysics"></div>
    <div id="wsPanelReview"></div>
    <div id="wsPanelSignoff"></div>
    <div id="wsPanelVersions"></div>
    <div id="wsPanelAnalytics"></div>
    <span id="boardInfo"></span>
    <select id="railSelect"></select>
    <span id="railHint"></span>
    <input id="inputCurrent" value="1" />
    <input id="inputVoltage" value="3.3" />
    <button id="btnAnalyze" type="button"></button>
    <button id="btnScanRails" type="button"></button>
    <input id="fileInput" type="file" />
  `;
}

function makeFakeOfflineSnapshot() {
  return {
    default_rail: '3V3',
    inspect: {
      board_token: 'offline-demo-reference-2layer',
      geometry_hash: 'offline-demo-hash',
      filename: 'eprjphys_reference_2layer.epro2',
      sample: { kind: 'builtin', offline_snapshot: true },
      rails: [{ net: '3V3', analyzable: true }],
      board_summary: { layers: ['TopLayer', 'BottomLayer'] },
    },
    scene: {
      layers: ['TopLayer', 'BottomLayer'],
      bbox: { min_x: 0, min_y: 0, max_x: 50, max_y: 40 },
    },
    analyses: {
      '3V3': {
        net: '3V3',
        summary: { max_temp_c: 42.5 },
      },
    },
  };
}

function stubPhysicsBoardGlobals() {
  const showBanner = vi.fn();
  const hideBanner = vi.fn();
  const engineOpen = vi.fn();
  vi.stubGlobal('showBanner', showBanner);
  vi.stubGlobal('hideBanner', hideBanner);
  vi.stubGlobal('showErrorBanner', vi.fn());
  vi.stubGlobal('EngineController', { open: engineOpen });
  vi.stubGlobal('setParseWarnings', vi.fn());
  vi.stubGlobal('renderParseWarningsBar', vi.fn());
  vi.stubGlobal('hideCanvasTooltip', vi.fn());
  vi.stubGlobal('updateCachePill', vi.fn());
  vi.stubGlobal('updateDirtyUi', vi.fn());
  vi.stubGlobal('updateRailsTabBadge', vi.fn());
  vi.stubGlobal('updateOverviewTabBadge', vi.fn());
  vi.stubGlobal('updateImpedanceTabBadge', vi.fn());
  vi.stubGlobal('invalidateBoardClientCache', vi.fn());
  vi.stubGlobal('invalidateSignoff', vi.fn());
  vi.stubGlobal('clearBoardPowerIntent', vi.fn());
  vi.stubGlobal('boardSceneKey', (tok) => 'scene:' + tok);
  vi.stubGlobal('currentPcbScene', vi.fn(() => null));
  vi.stubGlobal('renderRailOptions', (sel, val) => {
    const opt = document.createElement('option');
    opt.value = val;
    sel.appendChild(opt);
    sel.value = val;
  });
  vi.stubGlobal('seedRailRolesFromRails', () => ({}));
  vi.stubGlobal('syncRailInputs', vi.fn());
  vi.stubGlobal('focusRailPrimaryLayer', vi.fn());
  vi.stubGlobal('renderRailQuickBar', vi.fn());
  vi.stubGlobal('renderRoleEditor', vi.fn());
  vi.stubGlobal('renderLayerTabs', vi.fn());
  vi.stubGlobal('applyAnalysisResult', vi.fn());
  vi.stubGlobal('renderKpis', vi.fn());
  vi.stubGlobal('renderLayerTabs', vi.fn());
  vi.stubGlobal('renderHeatmap', vi.fn());
  vi.stubGlobal('renderRightPane', vi.fn());
  vi.stubGlobal('scheduleHeatmapRender', vi.fn());
  vi.stubGlobal('openConnectDrawer', vi.fn());
  return { showBanner, hideBanner, engineOpen };
}

beforeEach(() => {
  vi.resetModules();
  setupShellDom();
});

test('OfflineDemoGuard renders read-only notice and wires physics return & engine connect actions across all 4 non-Physics workspaces', async () => {
  const { engineOpen } = stubPhysicsBoardGlobals();
  const { state, AppStore, EDS, Router, renderContextBar } = await import('panel:offline-demo-guard');
  Router.register('physics', { title: '物理分析', render() {} });

  state.connected = false;
  AppStore.patchBoard({
    offlineDemo: true,
    boardToken: 'offline-demo-reference-2layer',
    filename: 'eprjphys_reference_2layer.epro2',
  });
  renderContextBar();
  expect(document.getElementById('ctxOfflineDemoBadge').hidden).toBe(false);

  const workspaces = [
    { id: 'analytics', panelId: 'wsPanelAnalytics' },
    { id: 'versions', panelId: 'wsPanelVersions' },
    { id: 'review', panelId: 'wsPanelReview' },
    { id: 'signoff', panelId: 'wsPanelSignoff' },
  ];

  for (const ws of workspaces) {
    Router.navigate(ws.id);
    const panel = document.getElementById(ws.panelId);
    const guard = panel.querySelector('[data-eds-offline-demo-guard]');
    expect(guard, `${ws.id} should render OfflineDemoGuard`).toBeTruthy();

    // Must not render BoardLoadActions, Git commit composer, repo init, or live preflight run buttons
    expect(panel.querySelector('[data-eds-board-actions]'), `${ws.id} should not render BoardLoadActions`).toBeNull();
    expect(panel.querySelector('#wsvCommitMsgInput'), `${ws.id} should not render commit composer`).toBeNull();
    expect(panel.querySelector('#btnWsvEmptyInit'), `${ws.id} should not render init repo button`).toBeNull();
    expect(panel.querySelector('#btnSoEmptyRun'), `${ws.id} should not render preflight run button`).toBeNull();

    // Toolbar subtitle indicates offline demo mode and hides primary/secondary live actions
    expect(document.getElementById('edsWsSubtitle').textContent).toContain('离线演示');
    expect(document.getElementById('edsWsPrimarySlot').textContent.trim()).toBe('');
    expect(document.getElementById('edsWsSecondary').children.length).toBe(0);

    // Clicking "连接本地引擎" opens EngineController setup drawer
    const connectBtn = guard.querySelector('[data-offline-guard-action="connect"]');
    expect(connectBtn.textContent).toBe('连接本地引擎');
    connectBtn.click();
    expect(engineOpen).toHaveBeenLastCalledWith({ expandSetup: true });

    // Clicking "返回物理分析示例" navigates back to physics
    const backBtn = guard.querySelector('[data-offline-guard-action="physics"]');
    expect(backBtn.textContent).toBe('返回物理分析示例');
    backBtn.click();
    expect(Router.current()).toBe('physics');
    expect(state.offlineDemo).toBe(true);
    expect(state.boardToken).toBe('offline-demo-reference-2layer');
  }

  expect(EDS.isOfflineDemoMode()).toBe(true);
});

test('disconnected non-demo flows keep existing EDS.BoardLoadActions and empty states unchanged', async () => {
  stubPhysicsBoardGlobals();
  const { state, EDS, Router } = await import('panel:offline-demo-guard');
  Router.register('physics', { title: '物理分析', render() {} });

  state.connected = false;
  state.offlineDemo = false;
  state.boardToken = null;
  state.filename = '';

  expect(EDS.isOfflineDemoMode()).toBe(false);

  for (const [id, panelId] of [
    ['analytics', 'wsPanelAnalytics'],
    ['versions', 'wsPanelVersions'],
    ['review', 'wsPanelReview'],
    ['signoff', 'wsPanelSignoff'],
  ]) {
    Router.navigate(id);
    const panel = document.getElementById(panelId);
    expect(panel.querySelector('[data-eds-offline-demo-guard]'), `${id} must not render offline guard when offlineDemo=false`).toBeNull();
    expect(panel.querySelector('[data-eds-board-actions]'), `${id} should keep BoardLoadActions when disconnected non-demo`).toBeTruthy();
  }
});

test('handleOpenBuiltinDemo from a disconnected non-Physics workspace loads snapshot and navigates to physics', async () => {
  const { showBanner, hideBanner } = stubPhysicsBoardGlobals();
  vi.stubGlobal('BUILT_IN_DEMO_SNAPSHOT', makeFakeOfflineSnapshot());
  const { state, Router, handleOpenBuiltinDemo } = await import('panel:offline-demo-guard');
  Router.register('physics', { title: '物理分析', render() {} });

  state.connected = false;
  state.offlineDemo = false;
  Router.navigate('analytics');
  expect(Router.current()).toBe('analytics');

  const res = await handleOpenBuiltinDemo({ autoAnalyze: false });
  expect(res).toBeTruthy();
  expect(state.offlineDemo).toBe(true);
  expect(state.boardToken).toBe('offline-demo-reference-2layer');
  expect(Router.current()).toBe('physics');
  expect(hideBanner).toHaveBeenCalled();
  expect(showBanner).toHaveBeenCalledTimes(1);
});

test('connecting the local engine clears offlineDemo and immediately restores live empty state & toolbar actions without reload', async () => {
  stubPhysicsBoardGlobals();
  const { state, Bus, AppStore, Router, renderContextBar } = await import('panel:offline-demo-guard');
  Router.register('physics', { title: '物理分析', render() {} });

  // Enter offline demo and navigate to Signoff
  state.connected = false;
  AppStore.patchBoard({
    offlineDemo: true,
    boardToken: 'offline-demo-reference-2layer',
    filename: 'eprjphys_reference_2layer.epro2',
  });
  Router.navigate('signoff');
  const signoffPanel = document.getElementById('wsPanelSignoff');
  expect(signoffPanel.querySelector('[data-eds-offline-demo-guard]')).toBeTruthy();
  expect(document.getElementById('edsWsPrimarySlot').textContent.trim()).toBe('');

  // Simulate local engine connecting and clearing offlineDemo
  state.connected = true;
  AppStore.patchBoard({ offlineDemo: false, boardToken: 'live_tok_1', filename: 'live_board.epro2' });
  Bus.emit('conn:status', { connected: true, wasConnected: false });
  renderContextBar();

  expect(document.getElementById('ctxOfflineDemoBadge').hidden).toBe(true);
  expect(signoffPanel.querySelector('[data-eds-offline-demo-guard]')).toBeNull();
  expect(signoffPanel.querySelector('#btnSoEmptyRun')).toBeTruthy();
  expect(document.getElementById('edsWsPrimarySlot').textContent).toContain('运行预检');
  expect(document.getElementById('edsWsSecondary').children.length).toBeGreaterThan(0);
});
