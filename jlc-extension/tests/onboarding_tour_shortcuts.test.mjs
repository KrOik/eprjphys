import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import engineHtml from '../iframe/src/html/engine.html?raw';
import physicsStandardHtml from '../iframe/src/html/physics_standard.html?raw';
import physicsThermalHtml from '../iframe/src/html/physics_thermal.html?raw';
import rulesModalHtml from '../iframe/src/html/rules_modal.html?raw';
import shellHtml from '../iframe/src/html/shell_body.html?raw';
import wsPhysicsHtml from '../iframe/src/html/ws_physics.html?raw';
import physicsStandardCss from '../iframe/src/css/physics_standard.css?raw';

const expandedPhysicsHtml = wsPhysicsHtml
  .replace('@@include html/physics_thermal.html', physicsThermalHtml)
  .replace('@@include html/physics_standard.html', physicsStandardHtml);
const fullShellHtml = shellHtml
  .replace('@@include html/ws_physics.html', expandedPhysicsHtml)
  .replace('@@include html/rules_modal.html', rulesModalHtml);

const byId = (id) => document.getElementById(id);

const trackedListeners = [];
const origDocAddListener = document.addEventListener.bind(document);
const origWinAddListener = window.addEventListener.bind(window);

function stubVisibleRect(el, rect = { left: 20, top: 20, right: 160, bottom: 52, width: 140, height: 32 }) {
  if (!el) return;
  el.getBoundingClientRect = () => ({
    x: rect.left,
    y: rect.top,
    left: rect.left,
    top: rect.top,
    right: rect.right,
    bottom: rect.bottom,
    width: rect.width,
    height: rect.height,
    toJSON: () => rect,
  });
}

function makeRectsVisibleForTour() {
  stubVisibleRect(byId('railSelect'), { left: 100, top: 44, right: 240, bottom: 72, width: 140, height: 28 });
  stubVisibleRect(byId('layerTabs'), { left: 100, top: 100, right: 320, bottom: 128, width: 220, height: 28 });
  stubVisibleRect(document.querySelector('.ws-phy-hero'), { left: 100, top: 140, right: 620, bottom: 480, width: 520, height: 340 });
}

function dispatchKey(target, key, opts = {}) {
  const ev = new KeyboardEvent('keydown', {
    key,
    bubbles: true,
    cancelable: true,
    ...opts,
  });
  target.dispatchEvent(ev);
  return ev;
}

beforeEach(() => {
  vi.resetModules();
  localStorage.clear();
  sessionStorage.clear();
  document.body.innerHTML = fullShellHtml + engineHtml;
  document.addEventListener = (type, listener, options) => {
    trackedListeners.push([document, type, listener, options]);
    return origDocAddListener(type, listener, options);
  };
  window.addEventListener = (type, listener, options) => {
    trackedListeners.push([window, type, listener, options]);
    return origWinAddListener(type, listener, options);
  };
  vi.stubGlobal('showBanner', vi.fn());
  vi.stubGlobal('showErrorBanner', vi.fn());
  vi.stubGlobal('renderRightPane', vi.fn());
  vi.stubGlobal('renderHeatmap', vi.fn());
  vi.stubGlobal('scheduleHeatmapRender', vi.fn());
  vi.stubGlobal('fitPcbCanvasView', vi.fn());
  vi.stubGlobal('syncPhysicsDrawerChrome', vi.fn());
  vi.stubGlobal('buildActiveProvenance', vi.fn(() => null));
});

afterEach(() => {
  while (trackedListeners.length) {
    const [target, type, listener, options] = trackedListeners.pop();
    target.removeEventListener(type, listener, options);
  }
  document.addEventListener = origDocAddListener;
  window.addEventListener = origWinAddListener;
  document.querySelectorAll('.eds-spotlight-ring, .eds-spotlight-card').forEach((el) => el.remove());
});

test('Standard-mode auto-start tour runs once per user via eprjphys_spotlight_physics_v1 and targets #railSelect', async () => {
  const mod = await import('panel:onboarding');
  const { state, Router, EDS, PhysicsPanel, showPhysicsGuide } = mod;

  expect(PhysicsPanel.standard()).toBe(true);
  Router.navigate('physics', { trigger: 'test' });
  state.boardToken = 'board-token-1';
  state.analysis = { summary: { net: 'VDD_3V3' } };
  makeRectsVisibleForTour();

  // First automatic attempt starts the spotlight tour targeting #railSelect.
  showPhysicsGuide();
  expect(EDS.SpotlightGuide.isActive()).toBe(true);
  const ring = document.querySelector('.eds-spotlight-ring');
  const card = document.querySelector('.eds-spotlight-card');
  expect(ring).toBeTruthy();
  expect(card?.textContent).toContain('选电源网络');
  expect(ring?.style.left).toBe('100px');
  expect(ring?.style.top).toBe('44px');

  // Dismissing the tour marks completion in localStorage.
  const skipBtn = card?.querySelector('.eds-spotlight-skip');
  expect(skipBtn).toBeTruthy();
  skipBtn.click();
  expect(EDS.SpotlightGuide.isActive()).toBe(false);
  expect(localStorage.getItem('eprjphys_spotlight_physics_v1')).toBe('1');

  // Subsequent automatic attempt with a new analysis must not re-open the tour.
  state.analysis = { summary: { net: 'VDD_5V' } };
  showPhysicsGuide();
  expect(EDS.SpotlightGuide.isActive()).toBe(false);

  // Manual replay still works even after completion.
  showPhysicsGuide(true);
  expect(EDS.SpotlightGuide.isActive()).toBe(true);
  EDS.SpotlightGuide.dismiss(false);
});

test('automatic tour startup is skipped while #edsShortcutsDialog or any dialog/drawer is open', async () => {
  const mod = await import('panel:onboarding');
  const { state, Router, EDS, bindShellChrome, openShortcutsDialog, closeShortcutsDialog, showPhysicsGuide } = mod;

  bindShellChrome();
  Router.navigate('physics', { trigger: 'test' });
  state.boardToken = 'board-token-2';
  state.analysis = { summary: { net: 'VDD_CORE' } };
  makeRectsVisibleForTour();

  // Open shortcuts dialog -> automatic tour must be skipped.
  openShortcutsDialog();
  const dlg = byId('edsShortcutsDialog');
  expect(dlg?.hasAttribute('open')).toBe(true);

  showPhysicsGuide();
  expect(EDS.SpotlightGuide.isActive()).toBe(false);
  expect(localStorage.getItem('eprjphys_spotlight_physics_v1')).toBeNull();

  // Close shortcuts dialog, open a physics drawer -> still skipped.
  closeShortcutsDialog();
  const advBar = byId('advBar');
  advBar?.classList.add('show');
  showPhysicsGuide();
  expect(EDS.SpotlightGuide.isActive()).toBe(false);

  // Close drawer -> now automatic tour starts cleanly.
  advBar?.classList.remove('show');
  showPhysicsGuide();
  expect(EDS.SpotlightGuide.isActive()).toBe(true);
  EDS.SpotlightGuide.dismiss(false);
});

test('#btnPhysicsGuide stays visible in Standard mode after board load and More menu includes shortcuts entry', async () => {
  // CSS must not hide #btnPhysicsGuide in Standard mode or restrict it to .std-empty.
  expect(physicsStandardCss).not.toMatch(/\.std-physics\s+#btnPhysicsGuide\b/);
  expect(physicsStandardCss).not.toMatch(/\.std-physics\.std-empty\s+#btnPhysicsGuide\b/);

  const mod = await import('panel:onboarding');
  const { state, Router, PhysicsPanel, bindShellChrome } = mod;

  bindShellChrome();
  PhysicsPanel.init();
  Router.navigate('physics', { trigger: 'test' });
  state.boardToken = 'board-token-3';
  PhysicsPanel.sync();

  // App is in Standard mode and no longer empty; #btnPhysicsGuide is mounted in secondary actions.
  expect(byId('edsApp')?.classList.contains('std-physics')).toBe(true);
  expect(byId('edsApp')?.classList.contains('std-empty')).toBe(false);
  const guideBtn = byId('btnPhysicsGuide');
  expect(guideBtn).toBeTruthy();
  expect(guideBtn?.hidden).toBe(false);
  expect(guideBtn?.textContent).toBe('快速引导');

  // Status bar button exists beside #btnOpenSettings.
  const shortcutsBtn = byId('btnOpenShortcuts');
  expect(shortcutsBtn).toBeTruthy();
  expect(shortcutsBtn?.textContent).toContain('快捷键 (?)');

  // More menu contains 快捷键速查 wired to #btnOpenShortcuts.
  const moreBtn = document.querySelector('[data-std-menu="more"]');
  expect(moreBtn).toBeTruthy();
  moreBtn.click();
  const menuItem = byId('stdMenu')?.querySelector('[data-choice="btnOpenShortcuts"]');
  expect(menuItem).toBeTruthy();
  expect(menuItem?.textContent).toBe('快捷键速查');
  menuItem.click();
  expect(byId('edsShortcutsDialog')?.hasAttribute('open')).toBe(true);
});

test('? and Ctrl+/ toggle #edsShortcutsDialog only outside editable inputs and Escape closes it cleanly', async () => {
  const mod = await import('panel:onboarding');
  const { bindShellChrome, isShortcutsDialogOpen, openSettingsDrawer } = mod;

  bindShellChrome();
  const dlg = byId('edsShortcutsDialog');
  expect(dlg).toBeTruthy();
  expect(isShortcutsDialogOpen()).toBe(false);

  // '?' opens the dialog (falling back to the open attribute when showModal is absent).
  dispatchKey(document.body, '?', { shiftKey: true });
  expect(isShortcutsDialogOpen()).toBe(true);
  expect(dlg?.hasAttribute('open')).toBe(true);

  // '?' again closes it.
  dispatchKey(dlg, '?', { shiftKey: true });
  expect(isShortcutsDialogOpen()).toBe(false);
  expect(dlg?.hasAttribute('open')).toBe(false);

  // Ctrl+/ toggles open, Cmd+/ toggles closed.
  dispatchKey(document.body, '/', { ctrlKey: true, code: 'Slash' });
  expect(isShortcutsDialogOpen()).toBe(true);
  dispatchKey(dlg, '/', { metaKey: true, code: 'Slash' });
  expect(isShortcutsDialogOpen()).toBe(false);

  // Escape closes the shortcuts dialog without closing an underlying drawer opened separately.
  openSettingsDrawer();
  expect(byId('edsSettingsBackdrop')?.classList.contains('open')).toBe(true);
  dispatchKey(document.body, '/', { ctrlKey: true, code: 'Slash' });
  expect(isShortcutsDialogOpen()).toBe(true);
  dispatchKey(document.body, 'Escape');
  expect(isShortcutsDialogOpen()).toBe(false);
  expect(byId('edsSettingsBackdrop')?.classList.contains('open')).toBe(true);
  dispatchKey(document.body, 'Escape');
  expect(byId('edsSettingsBackdrop')?.classList.contains('open')).toBe(false);

  // Ignored during IME composition.
  dispatchKey(document.body, '?', { isComposing: true });
  expect(isShortcutsDialogOpen()).toBe(false);

  // Ignored inside input, textarea, select, and contenteditable elements.
  const input = document.createElement('input');
  const textarea = document.createElement('textarea');
  const select = document.createElement('select');
  const editable = document.createElement('div');
  editable.setAttribute('contenteditable', 'true');
  Object.defineProperty(editable, 'isContentEditable', { value: true });
  document.body.append(input, textarea, select, editable);

  for (const field of [input, textarea, select, editable]) {
    field.focus?.();
    dispatchKey(field, '?', { shiftKey: true });
    expect(isShortcutsDialogOpen()).toBe(false);
    dispatchKey(field, '/', { ctrlKey: true, code: 'Slash' });
    expect(isShortcutsDialogOpen()).toBe(false);
  }
});

test('Settings displays probeKey (m) and #edsShortcutsDialog reflects custom canvas key bindings', async () => {
  const mod = await import('panel:onboarding');
  const { bindShellChrome, openSettingsDrawer, openShortcutsDialog, getCanvasControls } = mod;

  bindShellChrome();
  openSettingsDrawer();

  const probeInput = document.querySelector('#cfgCanvasControlsBody [data-ckey="probeKey"]');
  expect(probeInput).toBeTruthy();
  expect(probeInput.value).toBe('m');

  // Updating probeKey in Settings stages a draft until Save commits it to canvas controls.
  probeInput.value = 'p';
  probeInput.dispatchEvent(new Event('change', { bubbles: true }));
  expect(getCanvasControls().probeKey).toBe('m');
  document.getElementById('btnSaveSettingsDrawer')?.click();
  expect(getCanvasControls().probeKey).toBe('p');

  openShortcutsDialog();
  const probeBadge = document.querySelector('#edsShortcutsDialog [data-shortcut-key="probeKey"]');
  expect(probeBadge?.textContent).toBe('p');
});

test('EDS.SpotlightGuide cancels Escape propagation, preserves underlying listeners, and restores prior focus only when focus is inside card or body', async () => {
  const mod = await import('panel:onboarding');
  const { EDS } = mod;

  const opener = byId('btnPhysicsGuide') || document.createElement('button');
  if (!opener.isConnected) {
    opener.id = 'btnPhysicsGuide';
    document.body.appendChild(opener);
  }
  const target = byId('railSelect');
  target.disabled = false;
  stubVisibleRect(target, { left: 100, top: 44, right: 240, bottom: 72, width: 140, height: 28 });
  opener.getClientRects = () => [{ left: 10, top: 10, width: 80, height: 24 }];
  target.getClientRects = () => [{ left: 100, top: 44, width: 140, height: 28 }];

  // Track if Escape leaks to a bubble listener on document.body
  const leakedEscape = vi.fn();
  document.body.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape') leakedEscape();
  });

  // 1. Focus inside spotlight card -> Escape dismisses, prevents default & stops propagation, restores focus to opener
  opener.focus();
  expect(document.activeElement).toBe(opener);
  const started = EDS.SpotlightGuide.start('a11y_esc_test', [{ target, title: 'Step 1', body: 'Hint' }]);
  expect(started).toBe(true);
  const skipBtn = document.querySelector('.eds-spotlight-card .eds-spotlight-skip');
  skipBtn.focus();
  expect(document.activeElement).toBe(skipBtn);

  const escEv = dispatchKey(skipBtn, 'Escape');
  expect(escEv.defaultPrevented).toBe(true);
  expect(leakedEscape).not.toHaveBeenCalled();
  expect(EDS.SpotlightGuide.isActive()).toBe(false);
  expect(document.activeElement).toBe(opener);

  // 2. Focus moved to another control outside the card -> dismiss does not steal focus back to opener
  EDS.SpotlightGuide.reset('a11y_esc_test');
  opener.focus();
  expect(EDS.SpotlightGuide.start('a11y_esc_test', [{ target, title: 'Step 1', body: 'Hint' }])).toBe(true);
  target.focus();
  expect(document.activeElement).toBe(target);
  dispatchKey(target, 'Escape');
  expect(EDS.SpotlightGuide.isActive()).toBe(false);
  expect(document.activeElement).toBe(target);

  // 3. Disconnected opener is never focused on dismiss
  EDS.SpotlightGuide.reset('a11y_esc_test');
  const tempBtn = document.createElement('button');
  tempBtn.type = 'button';
  tempBtn.getClientRects = () => [{ left: 0, top: 0, width: 40, height: 20 }];
  document.body.appendChild(tempBtn);
  tempBtn.focus();
  expect(EDS.SpotlightGuide.start('a11y_esc_test', [{ target, title: 'Step 1', body: 'Hint' }])).toBe(true);
  const skipBtn2 = document.querySelector('.eds-spotlight-card .eds-spotlight-skip');
  skipBtn2.focus();
  tempBtn.remove();
  EDS.SpotlightGuide.dismiss(true);
  expect(document.activeElement).not.toBe(tempBtn);
});
