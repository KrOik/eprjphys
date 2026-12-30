import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import shellHtml from '../iframe/src/html/shell_body.html?raw';
import componentsSrc from '../iframe/src/js/components.js?raw';
import shellChromeSrc from '../iframe/src/js/shell_chrome.js?raw';

const shellCss = readFileSync(resolve(process.cwd(), 'iframe/src/css/shell.css'), 'utf8');
const gndWorkbenchCss = readFileSync(resolve(process.cwd(), 'iframe/src/css/gnd_workbench.css'), 'utf8');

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

function mockRect(el, rect) {
  el.getBoundingClientRect = () => ({
    left: rect.left,
    right: rect.right,
    top: rect.top,
    bottom: rect.bottom,
    width: rect.right - rect.left,
    height: rect.bottom - rect.top,
    x: rect.left,
    y: rect.top,
    toJSON: () => ({}),
  });
}

describe('Hover portal, scaled inspector breakpoint, and popover bounds', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
    document.documentElement.style.removeProperty('--eds-ui-scale');
    localStorage.clear();
    setViewportSize(1100, 720);
  });

  afterEach(() => {
    vi.useRealTimers();
    document.querySelectorAll('.eds-result-hover').forEach((el) => el.remove());
  });

  test('EDS.bindResultHover anchors tooltips to item rects outside #edsApp and cleans up on pointerdown, scroll, Escape, and scale change', () => {
    vi.useFakeTimers();
    const Bus = createBus();
    const EDS = createComponentsHarness(Bus);
    createShellHarness({ Bus, EDS });

    const root = document.getElementById('edsMainCol');
    root.innerHTML = `
      <table>
        <thead><tr><th>网络</th><th>压降</th></tr></thead>
        <tbody><tr id="row1" tabindex="0"><td>VCC_3V3</td><td>18.4 mV</td></tr></tbody>
      </table>
      <div class="si-mixed-item" id="mixed1">PCIe_TX0 85Ω</div>
      <div class="eds-metric-atom" id="metric1">Peak 62.5 °C</div>
      <span class="si-tap-chip" id="chip1">Tap 1</span>
    `;
    mockRect(document.getElementById('row1'), { left: 100, right: 420, top: 120, bottom: 148 });
    mockRect(document.getElementById('mixed1'), { left: 120, right: 320, top: 200, bottom: 230 });
    mockRect(document.getElementById('metric1'), { left: 160, right: 360, top: 260, bottom: 300 });
    mockRect(document.getElementById('chip1'), { left: 200, right: 280, top: 320, bottom: 344 });
    EDS.bindResultHover(root);

    const expected = {
      row1: { left: '260px', top: '156px' },
      mixed1: { left: '220px', top: '238px' },
      metric1: { left: '260px', top: '308px' },
      chip1: { left: '240px', top: '352px' },
    };

    for (const id of ['row1', 'mixed1', 'metric1', 'chip1']) {
      const el = document.getElementById(id);
      dispatchPointer(el, 'pointermove', { clientX: 320, clientY: 240 });
      const tips = document.querySelectorAll('.eds-mc-tooltip.eds-result-hover');
      expect(tips).toHaveLength(1);
      const tip = tips[0];
      expect(tip.parentElement).toBe(document.body);
      expect(document.getElementById('edsApp').contains(tip)).toBe(false);
      expect(tip.getAttribute('role')).toBe('tooltip');
      expect(tip.id).toBe('edsResultHoverTip');
      expect(el.getAttribute('aria-describedby')).toBe('edsResultHoverTip');
      expect(tip.style.left).toBe(expected[id].left);
      expect(tip.style.top).toBe(expected[id].top);

      // Moving the pointer within the same item must not chase the cursor
      dispatchPointer(el, 'pointermove', { clientX: 500, clientY: 410 });
      expect(tip.style.left).toBe(expected[id].left);
      expect(tip.style.top).toBe(expected[id].top);
    }

    // Pointer out hides after 200 ms grace period and clears aria-describedby
    const chip1 = document.getElementById('chip1');
    dispatchPointer(chip1, 'pointerout', { relatedTarget: document.body });
    vi.advanceTimersByTime(100);
    expect(document.querySelector('.eds-result-hover')).not.toBeNull();
    vi.advanceTimersByTime(100);
    expect(document.querySelector('.eds-result-hover')).toBeNull();
    expect(chip1.hasAttribute('aria-describedby')).toBe(false);

    // Pointer down removes tooltip immediately
    dispatchPointer(document.getElementById('row1'), 'pointermove', { clientX: 300, clientY: 200 });
    expect(document.querySelector('.eds-result-hover')).not.toBeNull();
    dispatchPointer(root, 'pointerdown');
    expect(document.querySelector('.eds-result-hover')).toBeNull();

    // Scroll removes tooltip immediately
    dispatchPointer(document.getElementById('row1'), 'pointermove', { clientX: 300, clientY: 200 });
    expect(document.querySelector('.eds-result-hover')).not.toBeNull();
    root.dispatchEvent(new Event('scroll', { bubbles: false }));
    expect(document.querySelector('.eds-result-hover')).toBeNull();

    // Non-Escape keydown does not dismiss; Escape dismisses even when focus is on document.body
    dispatchPointer(document.getElementById('row1'), 'pointermove', { clientX: 300, clientY: 200 });
    expect(document.querySelector('.eds-result-hover')).not.toBeNull();
    document.body.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Shift', bubbles: true }));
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

  test('EDS.bindResultHover keeps tooltip open across the 200 ms hover bridge onto the tooltip and back', () => {
    vi.useFakeTimers();
    const Bus = createBus();
    const EDS = createComponentsHarness(Bus);
    createShellHarness({ Bus, EDS });

    const root = document.getElementById('edsMainCol');
    root.innerHTML = '<div class="si-mixed-item" id="mixed1">PCIe_TX0 85Ω</div>';
    const item = document.getElementById('mixed1');
    mockRect(item, { left: 100, right: 260, top: 120, bottom: 148 });
    EDS.bindResultHover(root);

    dispatchPointer(item, 'pointerover');
    const tip = document.querySelector('.eds-result-hover');
    expect(tip).not.toBeNull();

    // Leave trigger and root: stays open during the 200 ms grace window
    dispatchPointer(item, 'pointerout', { relatedTarget: root });
    dispatchPointer(root, 'pointerleave');
    vi.advanceTimersByTime(100);
    expect(document.querySelector('.eds-result-hover')).toBe(tip);

    // Enter tooltip before timer expires: cancels hide
    tip.dispatchEvent(new Event('pointerenter'));
    vi.advanceTimersByTime(300);
    expect(document.querySelector('.eds-result-hover')).toBe(tip);

    // Leave tooltip and re-enter trigger within 200 ms: stays open
    tip.dispatchEvent(new Event('pointerleave'));
    vi.advanceTimersByTime(100);
    expect(document.querySelector('.eds-result-hover')).toBe(tip);
    dispatchPointer(item, 'pointerover');
    vi.advanceTimersByTime(300);
    expect(document.querySelector('.eds-result-hover')).toBe(tip);

    // Leave trigger without entering tooltip: closes after 200 ms
    dispatchPointer(item, 'pointerout', { relatedTarget: document.body });
    vi.advanceTimersByTime(200);
    expect(document.querySelector('.eds-result-hover')).toBeNull();
    expect(item.hasAttribute('aria-describedby')).toBe(false);
  });

  test('EDS.bindResultHover supports keyboard focusin/focusout, aria-describedby, Escape without focus loss, and exclusions', () => {
    vi.useFakeTimers();
    const Bus = createBus();
    const EDS = createComponentsHarness(Bus);
    createShellHarness({ Bus, EDS });

    const root = document.getElementById('edsMainCol');
    root.innerHTML = `
      <table>
        <thead><tr><th>网络</th><th>压降</th><th>操作</th></tr></thead>
        <tbody>
          <tr id="row1" tabindex="0" data-params="板级参数 · vdd_v">
            <td>VCC_3V3</td>
            <td><span id="term1" data-term="ir_drop" tabindex="0">18.4 mV</span></td>
            <td><button id="btnLocate" type="button">定位</button></td>
          </tr>
        </tbody>
      </table>
    `;
    const row = document.getElementById('row1');
    const term = document.getElementById('term1');
    const btn = document.getElementById('btnLocate');
    mockRect(row, { left: 40, right: 440, top: 684, bottom: 708 });
    EDS.bindResultHover(root);

    // Focus opens tooltip, sets aria-describedby, and flips above when near bottom edge
    row.focus();
    row.dispatchEvent(new FocusEvent('focusin', { bubbles: true }));
    const tip = document.querySelector('.eds-result-hover');
    expect(tip).not.toBeNull();
    expect(tip.textContent).toContain('板级参数 · vdd_v');
    expect(row.getAttribute('aria-describedby')).toBe('edsResultHoverTip');
    expect(document.activeElement).toBe(row);
    // Above anchor: 684 - 0 - 8 = 676px (since 708 + 8 + 8 = 724 > 720)
    expect(tip.style.top).toBe('676px');

    // Pointer leaving while trigger remains focused must not hide the tooltip
    dispatchPointer(row, 'pointerout', { relatedTarget: document.body });
    vi.advanceTimersByTime(300);
    expect(document.querySelector('.eds-result-hover')).toBe(tip);

    // Non-Escape key on focused row keeps tooltip open
    row.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    expect(document.querySelector('.eds-result-hover')).toBe(tip);

    // Escape dismisses tooltip while keeping keyboard focus on the row
    row.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(document.querySelector('.eds-result-hover')).toBeNull();
    expect(row.hasAttribute('aria-describedby')).toBe(false);
    expect(document.activeElement).toBe(row);

    // Focus out hides tooltip
    row.dispatchEvent(new FocusEvent('focusin', { bubbles: true }));
    expect(document.querySelector('.eds-result-hover')).not.toBeNull();
    row.blur();
    row.dispatchEvent(new FocusEvent('focusout', { bubbles: true, relatedTarget: document.body }));
    expect(document.querySelector('.eds-result-hover')).toBeNull();
    expect(row.hasAttribute('aria-describedby')).toBe(false);

    // Excluded controls ([data-term] and button) must not open result hover tooltip on focus or pointer
    term.focus();
    term.dispatchEvent(new FocusEvent('focusin', { bubbles: true }));
    expect(document.querySelector('.eds-result-hover')).toBeNull();
    dispatchPointer(term, 'pointerover');
    expect(document.querySelector('.eds-result-hover')).toBeNull();

    btn.focus();
    btn.dispatchEvent(new FocusEvent('focusin', { bubbles: true }));
    expect(document.querySelector('.eds-result-hover')).toBeNull();
    dispatchPointer(btn, 'pointerover');
    expect(document.querySelector('.eds-result-hover')).toBeNull();
  });

  test('gnd_workbench.css enables pointer-events: auto on .eds-mc-tooltip.eds-result-hover while keeping pointer-events: none on base .eds-mc-tooltip', () => {
    const baseMatch = gndWorkbenchCss.match(/\.eds-mc-tooltip\s*\{[\s\S]*?\}/);
    const resultMatch = gndWorkbenchCss.match(/\.eds-mc-tooltip\.eds-result-hover\s*\{[\s\S]*?\}/);
    expect(baseMatch).not.toBeNull();
    expect(resultMatch).not.toBeNull();
    expect(baseMatch[0]).toContain('pointer-events: none;');
    expect(resultMatch[0]).toContain('pointer-events: auto;');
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
