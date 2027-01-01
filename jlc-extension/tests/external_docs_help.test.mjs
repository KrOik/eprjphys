import { existsSync } from 'node:fs';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import shellHtml from '../iframe/src/html/shell_body.html?raw';
import externalLinksSrc from '../iframe/src/js/external_links.js?raw';
import menuButtonSrc from '../iframe/src/js/menu_button.js?raw';
import routerSrc from '../iframe/src/js/router.js?raw';
import shellChromeSrc from '../iframe/src/js/shell_chrome.js?raw';

function createExternalLinksHarness(opts = {}) {
  const EDS = {};
  const hasEda = opts.hasEda || (() => false);
  const eda = opts.eda;
  const copyTextToClipboard = opts.copyTextToClipboard || vi.fn(() => Promise.resolve(true));
  const showBanner = opts.showBanner || vi.fn();

  new Function(
    'EDS', 'hasEda', 'eda', 'copyTextToClipboard', 'showBanner',
    externalLinksSrc,
  )(EDS, hasEda, eda, copyTextToClipboard, showBanner);

  return {
    ExternalLinks: EDS.ExternalLinks,
    copyTextToClipboard,
    showBanner,
  };
}

function createChromeHelpHarness(opts = {}) {
  localStorage.clear();
  document.body.innerHTML = shellHtml.replace(/@@include [^\n]+/g, '')
    + '<dialog id="rulesModalBackdrop"></dialog>';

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
    EmptyState: () => '',
  };
  const $ = (id) => document.getElementById(id);
  const copyTextToClipboard = opts.copyTextToClipboard || vi.fn(() => Promise.resolve(true));
  const showBanner = opts.showBanner || vi.fn();
  const showPhysicsGuide = vi.fn();

  new Function(
    'EDS', 'hasEda', 'eda', 'copyTextToClipboard', 'showBanner',
    externalLinksSrc,
  )(EDS, opts.hasEda || (() => false), opts.eda, copyTextToClipboard, showBanner);

  new Function('EDS', 'Bus', menuButtonSrc)(EDS, Bus);

  const { WS_ORDER, Router } = new Function(
    '$', 'AppStore', 'EDS', 'Bus', 'EpTelemetry', 'EpConfigBus', 'state', 'hideBanner', 'scheduleHeatmapRender',
    `${routerSrc}\nreturn { WS_ORDER, Router };`
  )($, AppStore, EDS, Bus, null, { flushIfStale: vi.fn() }, state, vi.fn(), vi.fn());

  for (const ws of WS_ORDER) {
    Router.register(ws, { title: ws, mount: vi.fn(), render: vi.fn(), unmount: vi.fn() });
  }
  for (const fw of ['gnd_return', 'topology', 'silkscreen', 'filter', 'mechanical_export']) {
    Router.registerFullWidth(fw, { title: fw, activate: vi.fn(), deactivate: vi.fn() });
  }

  const { bindShellChrome } = new Function(
    '$', 'EDS', 'WS_ORDER', 'Router', 'Bus', 'AppStore', 'state',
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
    'showPhysicsGuide',
    `${shellChromeSrc}\nreturn { bindShellChrome };`
  )(
    $, EDS, WS_ORDER, Router, Bus, AppStore, state,
    opts.hasEda || (() => false), async () => null, (s) => String(s ?? ''), 'eprjphys_main_panel',
    't', 'u', 'r', 'b', 'o', 'aa', 'ahr', 'bt', 'pm', 'http://127.0.0.1:49620',
    vi.fn(), () => 'http://127.0.0.1:49620', vi.fn(),
    vi.fn(), vi.fn(), vi.fn(),
    vi.fn(), vi.fn(), vi.fn(),
    vi.fn(), showBanner, vi.fn(), vi.fn(),
    vi.fn(), vi.fn(), vi.fn(), vi.fn(),
    { flushIfStale: vi.fn() }, null, null, null, { active: () => false }, { standard: () => false },
    () => null, () => false, () => false, vi.fn(),
    showPhysicsGuide,
  );
  bindShellChrome();

  return { EDS, Router, Bus, showBanner, copyTextToClipboard, showPhysicsGuide };
}

describe('EDS.ExternalLinks allowlist and fallback launcher', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  test('validates HTTPS allowlist strictly for eprjphys.netlify.app and github.com/KrOik/eprjphys', () => {
    const { ExternalLinks } = createExternalLinksHarness();

    expect(ExternalLinks.validateExternalUrl('https://eprjphys.netlify.app/guide/').ok).toBe(true);
    expect(ExternalLinks.validateExternalUrl('https://eprjphys.netlify.app/physics/heatmap-and-layers.html').ok).toBe(true);
    expect(ExternalLinks.validateExternalUrl('https://github.com/KrOik/eprjphys').ok).toBe(true);
    expect(ExternalLinks.validateExternalUrl('https://github.com/KrOik/eprjphys/issues/new/choose').ok).toBe(true);

    expect(ExternalLinks.validateExternalUrl('http://eprjphys.netlify.app/guide/').ok).toBe(false);
    expect(ExternalLinks.validateExternalUrl('javascript:alert(1)').ok).toBe(false);
    expect(ExternalLinks.validateExternalUrl('https://evil.example.com/guide/').ok).toBe(false);
    expect(ExternalLinks.validateExternalUrl('https://github.com/other/repo/issues').ok).toBe(false);
    expect(ExternalLinks.validateExternalUrl('https://user:pass@eprjphys.netlify.app/guide/').ok).toBe(false);
    expect(ExternalLinks.validateExternalUrl('https://eprjphys.netlify.app:8443/guide/').ok).toBe(false);
  });

  test('prefers eda.sys_Window.open when host EDA API is available', async () => {
    const edaOpen = vi.fn(() => true);
    const windowOpen = vi.spyOn(window, 'open').mockImplementation(() => null);
    const { ExternalLinks } = createExternalLinksHarness({
      hasEda: () => true,
      eda: { sys_Window: { open: edaOpen } },
    });

    const res = await ExternalLinks.openExternalUrl('https://eprjphys.netlify.app/guide/');
    expect(res).toEqual({
      ok: true,
      opened: true,
      copied: false,
      href: 'https://eprjphys.netlify.app/guide/',
    });
    expect(edaOpen).toHaveBeenCalledWith('https://eprjphys.netlify.app/guide/', '_blank');
    expect(windowOpen).not.toHaveBeenCalled();
  });

  test('falls back to window.open with noopener,noreferrer when eda.sys_Window.open is unavailable', async () => {
    const fakeWin = /** @type {any} */ ({ closed: false });
    const windowOpen = vi.spyOn(window, 'open').mockReturnValue(fakeWin);
    const { ExternalLinks, copyTextToClipboard } = createExternalLinksHarness();

    const res = await ExternalLinks.openExternalUrl('https://github.com/KrOik/eprjphys/issues/new/choose');
    expect(res.opened).toBe(true);
    expect(res.copied).toBe(false);
    expect(windowOpen).toHaveBeenCalledWith(
      'https://github.com/KrOik/eprjphys/issues/new/choose',
      '_blank',
      'noopener,noreferrer',
    );
    expect(copyTextToClipboard).not.toHaveBeenCalled();
  });

  test('copies URL without watermark and notifies user when popup opening is blocked', async () => {
    vi.spyOn(window, 'open').mockReturnValue(null);
    const { ExternalLinks, copyTextToClipboard, showBanner } = createExternalLinksHarness();

    const res = await ExternalLinks.openExternalUrl('https://eprjphys.netlify.app/guide/');
    expect(res).toEqual({
      ok: true,
      opened: false,
      copied: true,
      href: 'https://eprjphys.netlify.app/guide/',
    });
    expect(copyTextToClipboard).toHaveBeenCalledWith('https://eprjphys.netlify.app/guide/', { skipWatermark: true });
    expect(showBanner).toHaveBeenCalledWith(
      expect.stringContaining('已复制链接到剪贴板'),
      'info',
    );
  });

  test('blocks non-allowlisted URLs without calling window.open or clipboard', async () => {
    const windowOpen = vi.spyOn(window, 'open').mockReturnValue(/** @type {any} */ ({}));
    const { ExternalLinks, copyTextToClipboard, showBanner } = createExternalLinksHarness();

    const res = await ExternalLinks.openExternalUrl('https://example.com/phish');
    expect(res.ok).toBe(false);
    expect(res.opened).toBe(false);
    expect(windowOpen).not.toHaveBeenCalled();
    expect(copyTextToClipboard).not.toHaveBeenCalled();
    expect(showBanner).toHaveBeenCalledWith(expect.stringContaining('已拦截'), 'warn');
  });

  test('maps all 9 workspaces plus rules to existing VitePress guide markdown files', () => {
    const { ExternalLinks } = createExternalLinksHarness();
    const expectedIds = [
      'physics', 'review', 'signoff', 'versions', 'analytics',
      'gnd_return', 'topology', 'silkscreen', 'filter', 'rules',
    ];
    for (const id of expectedIds) {
      const guide = ExternalLinks.getWorkspaceGuide(id);
      expect(guide.id).toBe(id);
      expect(guide.url).toMatch(/^https:\/\/eprjphys\.netlify\.app\/.+\.html$/);
      const mdPath = new URL('../../docs/guide' + guide.path.replace(/\.html$/, '.md'), import.meta.url);
      expect(existsSync(mdPath), `Missing docs file for ${id}: ${mdPath.pathname}`).toBe(true);
    }
  });
});

describe('StatusBar Help popover and Shortcuts modal documentation links', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
    localStorage.clear();
    vi.restoreAllMocks();
  });

  test('Help button opens accessible menu with 6 actions and updates top link for all 9 workspaces + rules', () => {
    const { Router } = createChromeHelpHarness();
    const btnHelp = /** @type {HTMLButtonElement} */ (document.getElementById('btnOpenHelp'));
    const popover = /** @type {HTMLElement} */ (document.getElementById('edsHelpPopover'));
    const activeItem = /** @type {HTMLButtonElement} */ (document.getElementById('btnHelpActiveWorkspace'));

    expect(btnHelp).not.toBeNull();
    expect(popover.hidden).toBe(true);
    expect(popover.querySelectorAll('[role="menuitem"]')).toHaveLength(6);

    const workspaceExpectations = [
      ['physics', '/physics/heatmap-and-layers.html'],
      ['review', '/review/canvas-diff-modes.html'],
      ['signoff', '/signoff/pipeline-and-stages.html'],
      ['versions', '/versions/repo-branches-snapshots.html'],
      ['analytics', '/analytics/trends-and-filters.html'],
      ['gnd_return', '/gnd-return/controls-and-sweep.html'],
      ['topology', '/topology/overview-and-canvas.html'],
      ['silkscreen', '/silkscreen/library-and-single-mode.html'],
      ['filter', '/filter-esd/filter-calculator-presets.html'],
    ];

    for (const [ws, expectedPath] of workspaceExpectations) {
      Router.navigate(ws, { trigger: 'test' });
      btnHelp.click();
      expect(popover.hidden).toBe(false);
      expect(btnHelp.getAttribute('aria-expanded')).toBe('true');
      expect(activeItem.getAttribute('data-help-workspace')).toBe(ws);
      expect(activeItem.getAttribute('data-help-url')).toBe('https://eprjphys.netlify.app' + expectedPath);
      btnHelp.click();
      expect(popover.hidden).toBe(true);
    }

    // When Rules modal is open, top item reflects Rules guide
    const rulesModal = /** @type {HTMLElement} */ (document.getElementById('rulesModalBackdrop'));
    rulesModal.setAttribute('open', '');
    btnHelp.click();
    expect(activeItem.getAttribute('data-help-workspace')).toBe('rules');
    expect(activeItem.getAttribute('data-help-url')).toBe('https://eprjphys.netlify.app/rules/rule-management.html');
  });

  test('Help menu supports keyboard navigation (Enter, ArrowDown, Escape) without trapping focus', () => {
    createChromeHelpHarness();
    const btnHelp = /** @type {HTMLButtonElement} */ (document.getElementById('btnOpenHelp'));
    const popover = /** @type {HTMLElement} */ (document.getElementById('edsHelpPopover'));
    const items = Array.from(popover.querySelectorAll('[role="menuitem"]'));

    btnHelp.focus();
    btnHelp.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    expect(popover.hidden).toBe(false);
    expect(document.activeElement).toBe(items[0]);

    popover.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
    expect(document.activeElement).toBe(items[1]);

    popover.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(popover.hidden).toBe(true);
    expect(btnHelp.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(btnHelp);
  });

  test('Help menu actions open external URLs, shortcuts modal, and replay quick tour', () => {
    const windowOpen = vi.spyOn(window, 'open').mockReturnValue(/** @type {any} */ ({}));
    const { showPhysicsGuide } = createChromeHelpHarness();
    const btnHelp = /** @type {HTMLButtonElement} */ (document.getElementById('btnOpenHelp'));

    // Report issue
    btnHelp.click();
    /** @type {HTMLButtonElement} */ (document.getElementById('btnHelpReportIssue')).click();
    expect(windowOpen).toHaveBeenCalledWith(
      'https://github.com/KrOik/eprjphys/issues/new/choose',
      '_blank',
      'noopener,noreferrer',
    );

    // Shortcuts modal
    btnHelp.click();
    /** @type {HTMLButtonElement} */ (document.getElementById('btnHelpShortcuts')).click();
    const shortcutsDlg = /** @type {HTMLElement} */ (document.getElementById('edsShortcutsDialog'));
    expect(shortcutsDlg.classList.contains('open') || shortcutsDlg.hasAttribute('open')).toBe(true);

    // Replay quick tour
    btnHelp.click();
    /** @type {HTMLButtonElement} */ (document.getElementById('btnHelpReplayGuide')).click();
    expect(showPhysicsGuide).toHaveBeenCalledWith(true);
  });

  test('Shortcuts modal 引导与帮助 section exposes working docs and issue tracker links', () => {
    const windowOpen = vi.spyOn(window, 'open').mockReturnValue(/** @type {any} */ ({}));
    createChromeHelpHarness();

    const docsLink = /** @type {HTMLAnchorElement} */ (document.getElementById('lnkShortcutsDocs'));
    const issuesLink = /** @type {HTMLAnchorElement} */ (document.getElementById('lnkShortcutsIssues'));
    expect(docsLink).not.toBeNull();
    expect(issuesLink).not.toBeNull();
    expect(docsLink.getAttribute('href')).toBe('https://eprjphys.netlify.app/guide/');
    expect(issuesLink.getAttribute('href')).toBe('https://github.com/KrOik/eprjphys/issues/new/choose');

    docsLink.click();
    expect(windowOpen).toHaveBeenCalledWith(
      'https://eprjphys.netlify.app/guide/',
      '_blank',
      'noopener,noreferrer',
    );
    issuesLink.click();
    expect(windowOpen).toHaveBeenCalledWith(
      'https://github.com/KrOik/eprjphys/issues/new/choose',
      '_blank',
      'noopener,noreferrer',
    );
  });
});
