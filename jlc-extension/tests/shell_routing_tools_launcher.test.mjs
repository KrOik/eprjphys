import { beforeEach, describe, expect, test, vi } from 'vitest';
import shellHtml from '../iframe/src/html/shell_body.html?raw';
import aboutHtml from '../iframe/src/html/about_workbench.html?raw';
import routerSrc from '../iframe/src/js/router.js?raw';
import shellChromeSrc from '../iframe/src/js/shell_chrome.js?raw';
import aboutWorkbenchSrc from '../iframe/src/js/about_workbench.js?raw';
import signoffSrc from '../iframe/src/js/ws_signoff.js?raw';
import signoff3dSrc from '../iframe/src/js/ws_signoff_3d.js?raw';

function createHarness(initialRailOrder = null) {
  localStorage.clear();
  if (initialRailOrder) {
    localStorage.setItem('eprjphys.railOrder', JSON.stringify(initialRailOrder));
  }
  document.body.innerHTML = shellHtml.replace('@@include html/about_workbench.html', aboutHtml)
    .replace(/@@include [^\n]+/g, '');

  const listeners = new Map();
  const Bus = {
    on(event, fn) {
      if (!listeners.has(event)) listeners.set(event, new Set());
      listeners.get(event).add(fn);
    },
    emit(event, payload) {
      const set = listeners.get(event);
      if (set) for (const fn of set) fn(payload);
    },
  };

  const telemetrySwitches = [];
  const EpTelemetry = {
    track: vi.fn(),
    trackWorkspaceSwitch(prev, next, trigger) {
      if (prev && prev !== next) telemetrySwitches.push({ prev, next, trigger });
    },
  };

  const state = {
    boardToken: '',
    boardDirty: false,
    filename: '',
    sample: false,
    autoAnalyzeOnLoad: false,
    vcs: { commits: [], ledger: [], ciReport: null, diffData: null },
  };

  const AppStore = {
    selection: null,
    get: () => ({ project: { connected: false }, board: {} }),
  };

  const EDS = {
    mountPrimaryAction: vi.fn(),
    EmptyState: ({ title, description }) => `<div class="eds-empty"><strong>${title}</strong><p>${description}</p></div>`,
  };

  const hideBanner = vi.fn();
  const scheduleHeatmapRender = vi.fn();
  const EpConfigBus = { flushIfStale: vi.fn() };
  const $ = (id) => document.getElementById(id);

  // Evaluate router.js
  const { WS_ORDER, Router } = new Function(
    '$', 'AppStore', 'EDS', 'Bus', 'EpTelemetry', 'EpConfigBus', 'state', 'hideBanner', 'scheduleHeatmapRender',
    `${routerSrc}\nreturn { WS_ORDER, Router };`
  )($, AppStore, EDS, Bus, EpTelemetry, EpConfigBus, state, hideBanner, scheduleHeatmapRender);

  // Register 5 standard workspaces
  for (const ws of WS_ORDER) {
    Router.register(ws, {
      title: ws,
      mount: vi.fn(),
      render: vi.fn(),
      unmount: vi.fn(),
    });
  }

  // Register 4 full-width workbenches (simulating gnd, topology, silkscreen, filter)
  const fwStates = {};
  const fwDefs = [
    ['gnd_return', 'gnd-standalone-active'],
    ['topology', 'topo-standalone-active'],
    ['silkscreen', 'silk-standalone-active'],
    ['filter', 'flt-standalone-active'],
  ];
  for (const [id, bodyClass] of fwDefs) {
    fwStates[id] = { open: false, lastOpts: null };
    Router.registerFullWidth(id, {
      title: id,
      bodyClass,
      activate(opts) {
        fwStates[id].open = true;
        fwStates[id].lastOpts = opts || {};
      },
      deactivate() {
        fwStates[id].open = false;
      },
      isOpen: () => fwStates[id].open,
    });
  }

  // Evaluate about_workbench.js (MechanicalExportWorkbench) with stubbed export submodules
  const export3dStub = { bind: vi.fn(), sync: vi.fn(), isOpen: () => false, close: vi.fn() };
  const panelDrawingStub = { bind: vi.fn(), sync: vi.fn(), isOpen: () => false, close: vi.fn() };
  const scalePreviewStub = { bind: vi.fn(), sync: vi.fn(), close: vi.fn() };
  const { MechanicalExportWorkbench, AboutWorkbench } = new Function(
    '$', 'Router', 'Bus', 'state', 'hasEda', 'AboutExport3D', 'AboutPanelDrawing', 'AboutScalePreview',
    `${aboutWorkbenchSrc}\nreturn { MechanicalExportWorkbench, AboutWorkbench };`
  )($, Router, Bus, state, () => false, export3dStub, panelDrawingStub, scalePreviewStub);
  MechanicalExportWorkbench.bind();

  // Evaluate shell_chrome.js (bindShellChrome)
  const { bindShellChrome } = new Function(
    '$', 'WS_ORDER', 'Router', 'Bus', 'AppStore', 'state',
    'hasEda', 'tryHostUi', 'escapeHtml', 'WORKBENCH_PANEL_ID',
    'THEME_STORAGE_KEY', 'BRIDGE_URL_STORAGE_KEY', 'VCS_REPO_STORAGE_KEY', 'VCS_BOARD_STORAGE_KEY',
    'VCS_OWNER_STORAGE_KEY', 'AUTO_ANALYZE_STORAGE_KEY', 'AUTO_HOT_RELOAD_STORAGE_KEY',
    'BRIDGE_TIMEOUT_STORAGE_KEY', 'PERF_MODE_STORAGE_KEY', 'DEFAULT_BRIDGE_URL',
    'initBridgeUrl', 'getValidatedBridgeBase', 'confirmAndApplyBridgeUrl',
    'probeBridgeHealth', 'syncDaemonLogHint', 'syncBridgeUrlInputDisplay',
    'applyTheme', 'clearEngineBoardState', 'updateServerCacheInfo',
    'setConnStatus', 'showBanner', 'hideBanner', 'showErrorBanner',
    'openDesignRulesModal', 'vcsInitRepo', 'vcsRefreshAll', 'clearAutoWorkspaceBinding',
    'EpConfigBus', 'EpWatermark', 'EpTelemetry', 'PerformanceGuard', 'PhysicsPanel', 'WorkspaceLayout',
    'localPanelFrame', 'isElementVisuallyCollapsed', 'returnPanelFocus', 'scheduleHeatmapRender',
    `${shellChromeSrc}\nreturn { bindShellChrome };`
  )(
    $, WS_ORDER, Router, Bus, AppStore, state,
    () => false, async () => null, (s) => String(s ?? ''), 'eprjphys_main_panel',
    't', 'u', 'r', 'b', 'o', 'aa', 'ahr', 'bt', 'pm', 'http://127.0.0.1:49620',
    vi.fn(), () => 'http://127.0.0.1:49620', vi.fn(),
    vi.fn(), vi.fn(), vi.fn(),
    vi.fn(), vi.fn(), vi.fn(),
    vi.fn(), vi.fn(), hideBanner, vi.fn(),
    vi.fn(), vi.fn(), vi.fn(), vi.fn(),
    EpConfigBus, null, EpTelemetry, null, { active: () => false }, { standard: () => false },
    () => null, () => false, () => false, scheduleHeatmapRender,
  );
  bindShellChrome();

  return {
    WS_ORDER,
    Router,
    Bus,
    fwStates,
    telemetrySwitches,
    MechanicalExportWorkbench,
    AboutWorkbench,
    export3dStub,
    panelDrawingStub,
    scalePreviewStub,
  };
}

describe('Unified shell routing, 5-tab rail, and grouped Tools launcher', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
    localStorage.clear();
  });

  test('left rail renders exactly 5 core workspace tabs and 2 footer buttons (Rules and Tools)', () => {
    createHarness();
    const navButtons = Array.from(document.querySelectorAll('.eds-rail-nav > .eds-rail-item'));
    expect(navButtons.map((b) => b.getAttribute('data-ws'))).toEqual([
      'physics', 'review', 'signoff', 'versions', 'analytics',
    ]);
    expect(document.querySelector('.eds-rail-divider')).toBeNull();
    expect(document.getElementById('btnRailGndReturn')).toBeNull();
    expect(document.getElementById('btnRailTopology')).toBeNull();
    expect(document.getElementById('btnRailSilkscreen')).toBeNull();
    expect(document.getElementById('btnRailFilter')).toBeNull();
    expect(document.getElementById('btnRailAbout')).toBeNull();

    const footButtons = Array.from(document.querySelectorAll('.eds-rail-foot > .eds-rail-item'));
    expect(footButtons.map((b) => b.id)).toEqual(['btnRailRules', 'btnRailTools']);
  });

  test('Tools launcher displays 3 labeled groups, toggles cleanly, and closes on outside click and Escape', () => {
    createHarness();
    const btnTools = document.getElementById('btnRailTools');
    const popover = document.getElementById('edsToolsPopover');
    expect(popover.hidden).toBe(true);
    expect(btnTools.getAttribute('aria-expanded')).toBe('false');

    const groups = Array.from(popover.querySelectorAll('.eds-tools-group')).map((g) => ({
      label: g.querySelector('.eds-tools-group-label')?.textContent?.trim(),
      views: Array.from(g.querySelectorAll('[data-tool-view]')).map((el) => el.getAttribute('data-tool-view')),
    }));
    expect(groups).toEqual([
      { label: '分析', views: ['gnd_return', 'topology'] },
      { label: '交付物', views: ['mechanical_export'] },
      { label: '实用工具', views: ['silkscreen', 'filter'] },
    ]);

    // Open via click
    btnTools.click();
    expect(popover.hidden).toBe(false);
    expect(btnTools.getAttribute('aria-expanded')).toBe('true');

    // Close via Escape
    document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(popover.hidden).toBe(true);
    expect(btnTools.getAttribute('aria-expanded')).toBe('false');

    // Open again and close via outside pointerdown
    btnTools.click();
    expect(popover.hidden).toBe(false);
    document.getElementById('edsMainCol').dispatchEvent(new Event('pointerdown', { bubbles: true }));
    expect(popover.hidden).toBe(true);
    expect(btnTools.getAttribute('aria-expanded')).toBe('false');
  });

  test('Mechanical Export panel is renamed with export icon and preserves export buttons', () => {
    const { Router, MechanicalExportWorkbench, AboutWorkbench } = createHarness();
    expect(AboutWorkbench).toBe(MechanicalExportWorkbench);

    const btnTools = document.getElementById('btnRailTools');
    const popover = document.getElementById('edsToolsPopover');
    btnTools.click();
    popover.querySelector('[data-tool-view="mechanical_export"]').click();

    expect(Router.current()).toBe('mechanical_export');
    expect(popover.hidden).toBe(true);
    expect(btnTools.classList.contains('active')).toBe(true);
    expect(popover.querySelector('[data-tool-view="mechanical_export"]').classList.contains('active')).toBe(true);

    const panel = document.getElementById('aboutWorkbenchPanel');
    expect(panel.hidden).toBe(false);
    expect(panel.getAttribute('aria-label')).toBe('机械导出');
    expect(panel.querySelector('.eds-ws-title')?.textContent?.trim()).toBe('机械导出');
    expect(panel.querySelector('.eds-ws-title svg[data-icon="export"]')).not.toBeNull();
    expect(document.getElementById('btnExport3d')).not.toBeNull();
    expect(document.getElementById('btnOpenPanelModal')).not.toBeNull();
    expect(document.getElementById('btnOpenScalePreview')).not.toBeNull();
  });

  test('switching across all 10 views keeps exactly one active view and zero orphaned standalone classes', () => {
    const { Router, fwStates, telemetrySwitches, MechanicalExportWorkbench } = createHarness();
    const body = document.querySelector('.eds-body');
    const standaloneClasses = [
      'gnd-standalone-active',
      'topo-standalone-active',
      'silk-standalone-active',
      'flt-standalone-active',
      'about-standalone-active',
    ];
    const allViews = [
      'physics', 'gnd_return', 'review', 'topology', 'signoff',
      'mechanical_export', 'versions', 'silkscreen', 'analytics', 'filter', 'physics',
    ];

    for (const view of allViews) {
      expect(Router.navigate(view, { trigger: 'test' })).toBe(true);
      expect(Router.current()).toBe(view);

      const activeStandalone = standaloneClasses.filter((cls) => body.classList.contains(cls));
      if (Router.isFullWidth(view)) {
        expect(activeStandalone).toHaveLength(1);
        expect(document.querySelectorAll('.eds-rail-item[data-ws].active')).toHaveLength(0);
        expect(document.getElementById('btnRailTools').classList.contains('active')).toBe(true);
      } else {
        expect(activeStandalone).toHaveLength(0);
        expect(document.querySelectorAll('.eds-rail-item[data-ws].active')).toHaveLength(1);
        expect(document.getElementById('btnRailTools').classList.contains('active')).toBe(false);
      }

      const openCount = Object.values(fwStates).filter((s) => s.open).length
        + (MechanicalExportWorkbench.isOpen() ? 1 : 0);
      expect(openCount).toBe(Router.isFullWidth(view) ? 1 : 0);
    }

    // Telemetry emits consistent source -> destination transitions without duplicates
    expect(telemetrySwitches.length).toBe(allViews.length - 1);
    expect(telemetrySwitches[0]).toEqual({ prev: 'physics', next: 'gnd_return', trigger: 'test' });
    expect(telemetrySwitches[4]).toEqual({ prev: 'signoff', next: 'mechanical_export', trigger: 'test' });
    expect(telemetrySwitches[telemetrySwitches.length - 1]).toEqual({ prev: 'filter', next: 'physics', trigger: 'test' });
  });

  test('keyboard shortcuts Alt+1 through Alt+9 route cleanly through Router', () => {
    const { Router } = createHarness();
    const expected = [
      ['Digit1', 'physics'],
      ['Digit2', 'review'],
      ['Digit3', 'signoff'],
      ['Digit4', 'versions'],
      ['Digit5', 'analytics'],
      ['Digit6', 'gnd_return'],
      ['Digit7', 'topology'],
      ['Digit8', 'silkscreen'],
      ['Digit9', 'filter'],
    ];
    for (const [code, view] of expected) {
      document.dispatchEvent(new window.KeyboardEvent('keydown', { code, altKey: true, bubbles: true }));
      expect(Router.current()).toBe(view);
    }
  });

  test('drag-reorder safely ignores legacy localStorage keys for removed rail buttons', () => {
    createHarness([
      'btnRailGndReturn', 'versions', 'btnRailTopology', 'physics',
      'btnRailSilkscreen', 'analytics', 'btnRailFilter', 'review', 'signoff',
    ]);
    const navButtons = Array.from(document.querySelectorAll('.eds-rail-nav > .eds-rail-item'));
    expect(navButtons.map((b) => b.getAttribute('data-ws'))).toEqual([
      'versions', 'physics', 'analytics', 'review', 'signoff',
    ]);
  });

  test('Hardware Sign-off includes contextual Mechanical Export links next to 3D verification', () => {
    expect(signoffSrc).toContain('id="btnSoMechanicalExport"');
    expect(signoffSrc).toContain("Router.navigate('mechanical_export'");
    expect(signoff3dSrc).toContain('id="btnSo3dMechanicalExport"');
    expect(signoff3dSrc).toContain("navigate?.('mechanical_export'");
  });
});
