import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import shellHtml from '../iframe/src/html/shell_body.html?raw';
import componentsSrc from '../iframe/src/js/components.js?raw';
import shellChromeSrc from '../iframe/src/js/shell_chrome.js?raw';

const shellCss = readFileSync(resolve(process.cwd(), 'iframe/src/css/shell.css'), 'utf8');

function createBus() {
  const listeners = new Map();
  return {
    on(event, fn) {
      if (!listeners.has(event)) listeners.set(event, new Set());
      listeners.get(event).add(fn);
    },
    emit(event, payload) {
      const set = listeners.get(event);
      if (set) for (const fn of set) fn(payload);
    },
  };
}

function createComponentsHarness(Bus) {
  const $ = (id) => document.getElementById(id);
  const { EDS } = new Function(
    '$', 'Bus', 'escapeHtml',
    `${componentsSrc}\nreturn { EDS };`
  )($, Bus, (s) => String(s ?? ''));
  return EDS;
}

function createShellHarness({
  Bus = createBus(),
  EDS = undefined,
  standardLayout = false,
  standardCollapsed = false,
  initialScale = null,
} = {}) {
  localStorage.clear();
  if (initialScale != null) {
    localStorage.setItem('eprjphys.uiScale', String(initialScale));
  }
  document.body.innerHTML = shellHtml.replace(/@@include [^\n]+/g, '');
  const $ = (id) => document.getElementById(id);
  const scheduleHeatmapRender = vi.fn();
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
  const Router = {
    current: () => 'physics',
    navigate: vi.fn(),
    updateToolbar: vi.fn(),
    updateBadges: vi.fn(),
    renderInspector: vi.fn(),
    syncToolsButton: vi.fn(),
  };
  const WS_ORDER = ['physics', 'review', 'signoff', 'versions', 'analytics'];
  const EpConfigBus = { flushIfStale: vi.fn() };
  const EpTelemetry = { track: vi.fn(), trackWorkspaceSwitch: vi.fn() };

  let stdCollapsed = standardCollapsed;
  const WorkspaceLayout = {
    standard: () => standardLayout,
    collapsed: () => stdCollapsed,
    setCollapsed: vi.fn((val) => {
      stdCollapsed = Boolean(val);
      syncInspectorCollapseState();
    }),
  };

  const { bindShellChrome, syncInspectorCollapseState } = new Function(
    '$', 'WS_ORDER', 'Router', 'Bus', 'AppStore', 'state', 'EDS',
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
    `${shellChromeSrc}\nreturn { bindShellChrome, syncInspectorCollapseState };`
  )(
    $, WS_ORDER, Router, Bus, AppStore, state, EDS,
    () => false, async () => null, (s) => String(s ?? ''), 'eprjphys_main_panel',
    't', 'u', 'r', 'b', 'o', 'aa', 'ahr', 'bt', 'pm', 'http://127.0.0.1:49620',
    vi.fn(), () => 'http://127.0.0.1:49620', vi.fn(),
    vi.fn(), vi.fn(), vi.fn(),
    vi.fn(), vi.fn(), vi.fn(),
    vi.fn(), vi.fn(), vi.fn(), vi.fn(),
    vi.fn(), vi.fn(), vi.fn(), vi.fn(),
    EpConfigBus, null, EpTelemetry, null, { active: () => false }, WorkspaceLayout,
    () => null, () => false, () => false, scheduleHeatmapRender,
  );

  bindShellChrome();
  return { Bus, WorkspaceLayout, syncInspectorCollapseState, scheduleHeatmapRender };
}

function setViewportSize(width, height = 720) {
  Object.defineProperty(window, 'innerWidth', { value: width, configurable: true, writable: true });
  Object.defineProperty(window, 'innerHeight', { value: height, configurable: true, writable: true });
}

function dispatchPointer(target, type, init = {}) {
  const ev = new Event(type, { bubbles: true, cancelable: true });
  Object.defineProperty(ev, 'clientX', { value: init.clientX ?? 200 });
  Object.defineProperty(ev, 'clientY', { value: init.clientY ?? 150 });
  if ('relatedTarget' in init) {
    Object.defineProperty(ev, 'relatedTarget', { value: init.relatedTarget });
  }
  target.dispatchEvent(ev);
}

describe('Hover portal, scaled inspector breakpoint, and popover bounds', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
    document.documentElement.style.removeProperty('--eds-ui-scale');
    localStorage.clear();
    setViewportSize(1100, 720);
  });

  afterEach(() => {
    document.querySelectorAll('.eds-result-hover').forEach((el) => el.remove());
  });

  test('EDS.bindResultHover mounts tooltips on document.body outside #edsApp and cleans up on exit, scroll, keydown, pointerdown, and scale change', () => {
    const Bus = createBus();
    const EDS = createComponentsHarness(Bus);
    createShellHarness({ Bus, EDS });

    const root = document.getElementById('edsMainCol');
    root.innerHTML = `
      <table>
        <thead><tr><th>网络</th><th>压降</th></tr></thead>
        <tbody><tr id="row1"><td>VCC_3V3</td><td>18.4 mV</td></tr></tbody>
      </table>
      <div class="si-mixed-item" id="mixed1">PCIe_TX0 85Ω</div>
      <div class="eds-metric-atom" id="metric1">Peak 62.5 °C</div>
      <span class="si-tap-chip" id="chip1">Tap 1</span>
    `;
    EDS.bindResultHover(root);

    for (const id of ['row1', 'mixed1', 'metric1', 'chip1']) {
      const el = document.getElementById(id);
      dispatchPointer(el, 'pointermove', { clientX: 320, clientY: 240 });
      const tips = document.querySelectorAll('.eds-mc-tooltip.eds-result-hover');
      expect(tips).toHaveLength(1);
      const tip = tips[0];
      expect(tip.parentElement).toBe(document.body);
      expect(document.getElementById('edsApp').contains(tip)).toBe(false);
      expect(tip.getAttribute('role')).toBe('tooltip');
      expect(tip.style.left).toBe('332px');
      expect(tip.style.top).toBe('240px');
    }

    // Pointer out removes tooltip
    dispatchPointer(document.getElementById('chip1'), 'pointerout', { relatedTarget: document.body });
    expect(document.querySelector('.eds-result-hover')).toBeNull();

    // Pointer down removes tooltip
    dispatchPointer(document.getElementById('row1'), 'pointermove', { clientX: 300, clientY: 200 });
    expect(document.querySelector('.eds-result-hover')).not.toBeNull();
    dispatchPointer(root, 'pointerdown');
    expect(document.querySelector('.eds-result-hover')).toBeNull();

    // Scroll removes tooltip
    dispatchPointer(document.getElementById('row1'), 'pointermove', { clientX: 300, clientY: 200 });
    expect(document.querySelector('.eds-result-hover')).not.toBeNull();
    root.dispatchEvent(new Event('scroll', { bubbles: false }));
    expect(document.querySelector('.eds-result-hover')).toBeNull();

    // Keydown removes tooltip even when focus is on document.body
    dispatchPointer(document.getElementById('row1'), 'pointermove', { clientX: 300, clientY: 200 });
    expect(document.querySelector('.eds-result-hover')).not.toBeNull();
    document.body.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(document.querySelector('.eds-result-hover')).toBeNull();

    // UI scale change via zoom button removes tooltip and updates --eds-ui-scale
    dispatchPointer(document.getElementById('row1'), 'pointermove', { clientX: 300, clientY: 200 });
    expect(document.querySelector('.eds-result-hover')).not.toBeNull();
    document.getElementById('btnUiZoomIn').click();
    expect(document.querySelector('.eds-result-hover')).toBeNull();
    expect(document.documentElement.style.getPropertyValue('--eds-ui-scale')).toBe('1.05');
  });

  test('inspector auto-collapses at 1100px when scaled to 130% (846px effective) and stays expanded at 100%', () => {
    setViewportSize(1100, 720);
    createShellHarness({ standardLayout: false, initialScale: 100 });

    const inspector = document.getElementById('edsInspector');
    expect(document.documentElement.style.getPropertyValue('--eds-ui-scale')).toBe('1');
    expect(inspector.classList.contains('collapsed')).toBe(false);

    // Zoom up to 130% (6 steps of 5% from 100%)
    const zoomIn = document.getElementById('btnUiZoomIn');
    for (let i = 0; i < 6; i++) zoomIn.click();
    expect(document.documentElement.style.getPropertyValue('--eds-ui-scale')).toBe('1.3');
    expect(document.getElementById('edsApp').style.transform).toBe('scale(1.3)');
    expect(inspector.classList.contains('collapsed')).toBe(true);

    // Manually expand inspector, then click #edsMainCol background -> collapses again because effective width < 960
    document.getElementById('btnInspectorExpand').click();
    expect(inspector.classList.contains('collapsed')).toBe(false);
    const mainSurface = document.createElement('div');
    document.getElementById('edsMainCol').appendChild(mainSurface);
    mainSurface.click();
    expect(inspector.classList.contains('collapsed')).toBe(true);

    // Reset to 100%: manual collapse override from setInspectorCollapsed(true) is respected
    document.getElementById('btnUiZoomReset').click();
    expect(document.documentElement.style.getPropertyValue('--eds-ui-scale')).toBe('1');
    expect(inspector.classList.contains('collapsed')).toBe(true);
  });

  test('syncInspectorCollapseState respects WorkspaceLayout.standard() when active', () => {
    setViewportSize(1100, 720);
    const { WorkspaceLayout } = createShellHarness({
      standardLayout: true,
      standardCollapsed: false,
      initialScale: 130,
    });
    const inspector = document.getElementById('edsInspector');
    expect(inspector.classList.contains('collapsed')).toBe(false);

    const mainSurface = document.createElement('div');
    document.getElementById('edsMainCol').appendChild(mainSurface);
    mainSurface.click();
    expect(WorkspaceLayout.setCollapsed).toHaveBeenCalledWith(true);
    expect(inspector.classList.contains('collapsed')).toBe(true);
  });

  test('shell.css bounds .eds-tools-popover with scale-aware max-height and vertical scrolling', () => {
    const match = shellCss.match(/\.eds-tools-popover\s*\{[\s\S]*?\}/);
    expect(match).not.toBeNull();
    const block = match[0];
    expect(block).toContain('max-height: calc(100vh / var(--eds-ui-scale, 1) - var(--status-h) - 16px)');
    expect(block).toContain('overflow-y: auto');
  });
});
