import { readFileSync } from 'node:fs';
import { beforeEach, expect, test, vi } from 'vitest';

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8');

function loadEds() {
  const src = read('../iframe/src/js/components.js');
  const factory = new Function(src + '\nreturn EDS;');
  return factory();
}

beforeEach(() => {
  document.body.innerHTML = '';
});

test('EDS.attachTablist manages aria-selected, roving tabindex, and Arrow/Home/End navigation', () => {
  const EDS = loadEds();
  document.body.innerHTML = `
    <div id="tabs" role="tablist" aria-label="Demo tabs">
      <button type="button" id="t1" role="tab" class="active" aria-selected="true">One</button>
      <button type="button" id="t2" role="tab" disabled>Disabled</button>
      <button type="button" id="t3" role="tab">Three</button>
      <button type="button" id="t4" role="tab">Four</button>
    </div>
  `;
  const tablist = document.getElementById('tabs');
  const selected = [];
  const ctrl = EDS.attachTablist(tablist, {
    onSelect: (tab) => selected.push(tab.id),
  });

  const t1 = document.getElementById('t1');
  const t2 = document.getElementById('t2');
  const t3 = document.getElementById('t3');
  const t4 = document.getElementById('t4');

  expect(t1?.getAttribute('aria-selected')).toBe('true');
  expect(t1?.getAttribute('tabindex')).toBe('0');
  expect(t2?.getAttribute('tabindex')).toBe('-1');
  expect(t3?.getAttribute('aria-selected')).toBe('false');
  expect(t3?.getAttribute('tabindex')).toBe('-1');

  // ArrowRight skips disabled tab t2 and moves to t3
  t1?.focus();
  t1?.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
  expect(document.activeElement).toBe(t3);
  expect(t3?.getAttribute('aria-selected')).toBe('true');
  expect(t3?.getAttribute('tabindex')).toBe('0');
  expect(t1?.getAttribute('aria-selected')).toBe('false');
  expect(t1?.getAttribute('tabindex')).toBe('-1');
  expect(selected).toEqual(['t3']);

  // End jumps to last enabled tab t4
  t3?.dispatchEvent(new KeyboardEvent('keydown', { key: 'End', bubbles: true }));
  expect(document.activeElement).toBe(t4);
  expect(t4?.getAttribute('aria-selected')).toBe('true');

  // ArrowRight wraps around to t1
  t4?.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
  expect(document.activeElement).toBe(t1);
  expect(t1?.getAttribute('aria-selected')).toBe('true');

  // ArrowLeft wraps back to t4
  t1?.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }));
  expect(document.activeElement).toBe(t4);

  // Home jumps to first enabled tab t1
  t4?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true }));
  expect(document.activeElement).toBe(t1);

  // Re-attaching is idempotent and does not duplicate handlers
  EDS.attachTablist(tablist, { onSelect: (tab) => selected.push('re:' + tab.id) });
  selected.length = 0;
  t1?.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
  expect(selected).toEqual(['re:t3']);

  ctrl.destroy();
});

test('rules_modal.html keeps #wbRuleSearch outside #rulesTopTabs and sets initial tab semantics', () => {
  document.body.innerHTML = read('../iframe/src/html/rules_modal.html');
  const topTabs = document.getElementById('rulesTopTabs');
  const search = document.getElementById('wbRuleSearch');

  expect(topTabs?.getAttribute('role')).toBe('tablist');
  expect(search).not.toBeNull();
  expect(topTabs?.contains(search)).toBe(false);

  const children = Array.from(topTabs?.children || []);
  expect(children.length).toBe(6);
  for (const child of children) {
    expect(child.getAttribute('role')).toBe('tab');
  }
  const activeTabs = children.filter((c) => c.getAttribute('aria-selected') === 'true');
  expect(activeTabs.length).toBe(1);
  expect(activeTabs[0].getAttribute('tabindex')).toBe('0');
  const inactiveTabs = children.filter((c) => c.getAttribute('aria-selected') === 'false');
  expect(inactiveTabs.length).toBe(5);
  for (const tab of inactiveTabs) {
    expect(tab.getAttribute('tabindex')).toBe('-1');
  }
});

test('shell_body.html uses navigation buttons with aria-current and a Tools launcher menu instead of tablist', () => {
  document.body.innerHTML = read('../iframe/src/html/shell_body.html');
  const nav = document.querySelector('.eds-rail-nav');
  expect(nav).not.toBeNull();
  expect(nav?.getAttribute('role')).toBeNull();

  const wsButtons = Array.from(nav?.querySelectorAll('.eds-rail-item[data-ws]') || []);
  expect(wsButtons.length).toBe(5);
  for (const btn of wsButtons) {
    expect(btn.getAttribute('role')).toBeNull();
    expect(btn.getAttribute('aria-selected')).toBeNull();
  }
  expect(wsButtons[0].getAttribute('aria-current')).toBe('page');
  for (const btn of wsButtons.slice(1)) {
    expect(btn.getAttribute('aria-current')).toBeNull();
  }

  const toolsBtn = document.getElementById('btnRailTools');
  expect(toolsBtn?.getAttribute('aria-haspopup')).toBe('menu');
  expect(toolsBtn?.getAttribute('aria-expanded')).toBe('false');
  expect(toolsBtn?.getAttribute('aria-controls')).toBe('edsToolsPopover');

  const popover = document.getElementById('edsToolsPopover');
  expect(popover?.getAttribute('role')).toBe('menu');
  const toolItems = Array.from(popover?.querySelectorAll('[data-tool-view]') || []);
  expect(toolItems.length).toBe(5);
  for (const item of toolItems) {
    expect(item.getAttribute('role')).toBe('menuitem');
  }
});

test('filter_workbench.html exposes role="group" on preset grids and silkscreen_workbench.html exposes role="region" on #silkPreviewHost', () => {
  document.body.innerHTML = read('../iframe/src/html/filter_workbench.html');
  expect(document.getElementById('fltPresetGrid')?.getAttribute('role')).toBe('group');
  expect(document.getElementById('fltPortPresetGrid')?.getAttribute('role')).toBe('group');

  document.body.innerHTML = read('../iframe/src/html/silkscreen_workbench.html');
  const preview = document.getElementById('silkPreviewHost');
  expect(preview?.getAttribute('role')).toBe('region');
  expect(preview?.getAttribute('aria-label')).toBe('丝印矢量预览');
});

test('shell_body.html renders #connPill as a native button and engine.html/ws_physics.html expose valid roving tabindex and tabpanel semantics', () => {
  document.body.innerHTML = read('../iframe/src/html/shell_body.html');
  const connPill = document.getElementById('connPill');
  expect(connPill?.tagName).toBe('BUTTON');
  expect(connPill?.getAttribute('type')).toBe('button');

  document.body.innerHTML = read('../iframe/src/html/engine.html');
  const engineTablist = document.querySelector('#engineDrawer .engineTabs[role="tablist"]');
  expect(engineTablist?.getAttribute('aria-label')).toBeTruthy();
  const engineTabs = Array.from(engineTablist?.querySelectorAll('[role="tab"]') || []);
  expect(engineTabs.length).toBe(2);
  expect(engineTabs[0].getAttribute('aria-selected')).toBe('true');
  expect(engineTabs[0].getAttribute('tabindex')).toBe('0');
  expect(engineTabs[0].getAttribute('aria-controls')).toBe('enginePanelSetup');
  expect(engineTabs[1].getAttribute('aria-selected')).toBe('false');
  expect(engineTabs[1].getAttribute('tabindex')).toBe('-1');
  expect(engineTabs[1].getAttribute('aria-controls')).toBe('enginePanelAdvanced');

  document.body.innerHTML = read('../iframe/src/html/ws_physics.html');
  const intentTabsEl = document.getElementById('intentFullTabs');
  expect(intentTabsEl?.getAttribute('role')).toBe('tablist');
  expect(intentTabsEl?.getAttribute('aria-label')).toBeTruthy();
  const intentTabs = Array.from(intentTabsEl?.querySelectorAll('[role="tab"]') || []);
  expect(intentTabs.length).toBe(9);
  expect(intentTabs[0].getAttribute('aria-selected')).toBe('true');
  expect(intentTabs[0].getAttribute('tabindex')).toBe('0');
  expect(intentTabs[0].getAttribute('aria-controls')).toBe('intentFullSheetBody');
  for (const tab of intentTabs.slice(1)) {
    expect(tab.getAttribute('aria-selected')).toBe('false');
    expect(tab.getAttribute('tabindex')).toBe('-1');
    expect(tab.getAttribute('aria-controls')).toBe('intentFullSheetBody');
  }
  expect(document.getElementById('intentFullSheetBody')?.getAttribute('role')).toBe('tabpanel');
});

test('#intentFullTabs navigates all 9 tabs with ArrowRight/ArrowLeft/Home/End and updates roving tabindex via EDS.attachTablist', async () => {
  vi.stubGlobal('updateIntentToggleLabel', vi.fn());
  vi.stubGlobal('syncPhysicsDrawerChrome', vi.fn());
  vi.stubGlobal('showBanner', vi.fn());
  vi.stubGlobal('renderHeatmap', vi.fn());
  vi.stubGlobal('requestAnimationFrame', () => 0);
  document.body.innerHTML = read('../iframe/src/html/shell_body.html')
    .replace('@@include html/ws_physics.html', read('../iframe/src/html/ws_physics.html'))
    .replace('@@include html/rules_modal.html', read('../iframe/src/html/rules_modal.html'));

  const mod = await import('panel:ui-prefs');
  mod.openIntentDrawer();
  document.getElementById('btnIntentFullMode')?.click();

  const tabsEl = document.getElementById('intentFullTabs');
  const tabs = Array.from(tabsEl?.querySelectorAll('[data-pi-subtab]') || []);
  expect(tabs.length).toBe(9);
  expect(tabs[0].getAttribute('aria-selected')).toBe('true');
  expect(tabs[0].getAttribute('tabindex')).toBe('0');
  expect(tabs[1].getAttribute('tabindex')).toBe('-1');

  // ArrowRight moves to ground tab
  tabs[0].focus();
  tabs[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }));
  expect(document.activeElement).toBe(tabs[1]);
  expect(tabs[1].getAttribute('aria-selected')).toBe('true');
  expect(tabs[1].getAttribute('tabindex')).toBe('0');
  expect(tabs[0].getAttribute('aria-selected')).toBe('false');
  expect(tabs[0].getAttribute('tabindex')).toBe('-1');

  // End moves to last tab (dismissed)
  tabs[1].dispatchEvent(new KeyboardEvent('keydown', { key: 'End', bubbles: true, cancelable: true }));
  expect(document.activeElement).toBe(tabs[8]);
  expect(tabs[8].getAttribute('aria-selected')).toBe('true');
  expect(tabs[8].getAttribute('tabindex')).toBe('0');

  // ArrowLeft moves to caps tab
  tabs[8].dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true }));
  expect(document.activeElement).toBe(tabs[7]);
  expect(tabs[7].getAttribute('aria-selected')).toBe('true');
  expect(tabs[7].getAttribute('tabindex')).toBe('0');

  // Home returns to rails tab
  tabs[7].dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true, cancelable: true }));
  expect(document.activeElement).toBe(tabs[0]);
  expect(tabs[0].getAttribute('aria-selected')).toBe('true');
  expect(tabs[0].getAttribute('tabindex')).toBe('0');

  // Click updates roving tabindex via sync()
  tabs[4].click();
  expect(tabs[4].getAttribute('aria-selected')).toBe('true');
  expect(tabs[4].getAttribute('tabindex')).toBe('0');
  expect(tabs[0].getAttribute('tabindex')).toBe('-1');
});

test('EDS.DialogFocus.attachOverlay handles top-most Escape isolation, focusout dismissal, and safe focus restoration', () => {
  const src = read('../iframe/src/js/components.js') + '\n' + read('../iframe/src/js/dialog_focus.js');
  const EDS = new Function(src + '\nreturn EDS;')();

  document.body.innerHTML = `
    <button id="openerBtn" type="button">Opener</button>
    <button id="outsideBtn" type="button">Outside</button>
    <dialog id="baseModal" class="open" open>
      <button id="modalBtn" type="button">Modal Action</button>
    </dialog>
    <div id="overlayEl" role="dialog" aria-modal="false">
      <button id="overlayBtn" type="button">Overlay Action</button>
    </div>
  `;

  const makeVisible = (el) => {
    el.getClientRects = () => [{ left: 0, top: 0, width: 80, height: 24 }];
  };
  const openerBtn = document.getElementById('openerBtn');
  const outsideBtn = document.getElementById('outsideBtn');
  const baseModal = document.getElementById('baseModal');
  const overlayEl = document.getElementById('overlayEl');
  const overlayBtn = document.getElementById('overlayBtn');
  [openerBtn, outsideBtn, baseModal, overlayEl, overlayBtn].forEach(makeVisible);

  let modalClosed = false;
  EDS.DialogFocus.configure(baseModal, 'modalBtn', 'openerBtn', () => {
    modalClosed = true;
    EDS.DialogFocus.close(baseModal);
  }, { visibility: 'class' });
  baseModal.classList.remove('open');
  baseModal.removeAttribute('open');
  EDS.DialogFocus.open(baseModal, openerBtn);

  openerBtn.focus();
  let overlayClosedReason = null;
  let overlayOpen = true;
  const handle = EDS.DialogFocus.attachOverlay(overlayEl, {
    opener: openerBtn,
    anchor: openerBtn,
    dismissOnFocusOut: true,
    isOpen: () => overlayOpen,
    close: (reason) => {
      overlayClosedReason = reason;
      overlayOpen = false;
      handle.detach({ restoreFocus: reason === 'focusout' ? false : 'if-inside' });
    },
  });

  // Top-most Escape dismisses only the overlay, cancels event, and restores focus if inside overlay
  overlayBtn.focus();
  const escEv = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
  overlayBtn.dispatchEvent(escEv);
  expect(escEv.defaultPrevented).toBe(true);
  expect(overlayClosedReason).toBe('escape');
  expect(modalClosed).toBe(false);
  expect(document.activeElement).toBe(openerBtn);

  // Re-attach and verify focusout to outsideBtn dismisses without pulling focus back
  overlayOpen = true;
  overlayClosedReason = null;
  const handle2 = EDS.DialogFocus.attachOverlay(overlayEl, {
    opener: openerBtn,
    anchor: openerBtn,
    dismissOnFocusOut: true,
    isOpen: () => overlayOpen,
    close: (reason) => {
      overlayClosedReason = reason;
      overlayOpen = false;
      handle2.detach({ restoreFocus: false });
    },
  });
  overlayBtn.focus();
  outsideBtn.focus();
  overlayBtn.dispatchEvent(new FocusEvent('focusout', { bubbles: true, relatedTarget: outsideBtn }));
  expect(overlayClosedReason).toBe('focusout');
  expect(document.activeElement).toBe(outsideBtn);

  EDS.DialogFocus.close(baseModal);
});

test('rail buttons declare data-base-label containing visible label and Router.updateBadges syncs aria-label for empty, numeric, and symbolic badges', () => {
  document.body.innerHTML = read('../iframe/src/html/shell_body.html');
  const wsButtons = Array.from(document.querySelectorAll('.eds-rail-nav .eds-rail-item[data-ws]'));
  expect(wsButtons.length).toBe(5);
  for (const btn of wsButtons) {
    const baseLabel = btn.getAttribute('data-base-label') || '';
    const visibleLabel = (btn.querySelector('.eds-rail-label')?.textContent || '').trim();
    expect(baseLabel.length).toBeGreaterThan(0);
    expect(visibleLabel.length).toBeGreaterThan(0);
    expect(baseLabel).toContain(visibleLabel);
    expect(btn.getAttribute('aria-label')).toBe(baseLabel);
  }

  const routerSrc = read('../iframe/src/js/router.js');
  const $ = (id) => document.getElementById(id);
  const AppStore = { selection: null, get: () => ({ project: {}, board: {} }) };
  const Bus = { on() {}, emit() {} };
  const EDS = { mountPrimaryAction() {} };
  const { Router } = new Function(
    '$', 'AppStore', 'EDS', 'Bus', 'EpTelemetry', 'EpConfigBus', 'state', 'hideBanner', 'scheduleHeatmapRender',
    `${routerSrc}\nreturn { Router };`
  )($, AppStore, EDS, Bus, null, null, {}, () => {}, () => {});

  const badges = {
    physics: { text: '3', level: 'fail' },
    review: { text: '✓', level: 'pass', symbolic: true, ariaLabel: '通过' },
    signoff: { text: '2', level: 'fail' },
    versions: { text: '锁', level: 'fail' },
    analytics: null,
  };
  for (const ws of ['physics', 'review', 'signoff', 'versions', 'analytics']) {
    Router.register(ws, { getBadge: () => badges[ws] });
  }
  Router.updateBadges();

  const physicsBtn = document.querySelector('.eds-rail-item[data-ws="physics"]');
  const physicsBadge = document.getElementById('railBadgePhysics');
  expect(physicsBadge?.textContent).toBe('3');
  expect(physicsBadge?.getAttribute('aria-hidden')).toBeNull();
  expect(physicsBtn?.getAttribute('aria-label')).toContain('物理 3');

  const reviewBtn = document.querySelector('.eds-rail-item[data-ws="review"]');
  const reviewBadge = document.getElementById('railBadgeReview');
  expect(reviewBadge?.textContent).toBe('✓');
  expect(reviewBadge?.getAttribute('aria-hidden')).toBe('true');
  expect(reviewBtn?.getAttribute('aria-label')).toBe('设计审查（通过）');

  const signoffBtn = document.querySelector('.eds-rail-item[data-ws="signoff"]');
  const signoffBadge = document.getElementById('railBadgeSignoff');
  expect(signoffBadge?.textContent).toBe('2');
  expect(signoffBadge?.getAttribute('aria-hidden')).toBeNull();
  expect(signoffBtn?.getAttribute('aria-label')).toBe('投板预检 2');

  const versionsBtn = document.querySelector('.eds-rail-item[data-ws="versions"]');
  const versionsBadge = document.getElementById('railBadgeVersions');
  expect(versionsBadge?.textContent).toBe('锁');
  expect(versionsBadge?.getAttribute('aria-hidden')).toBeNull();
  expect(versionsBtn?.getAttribute('aria-label')).toContain('版本 锁');

  const analyticsBtn = document.querySelector('.eds-rail-item[data-ws="analytics"]');
  const analyticsBadge = document.getElementById('railBadgeAnalytics');
  expect(analyticsBadge?.textContent).toBe('');
  expect(analyticsBadge?.getAttribute('aria-hidden')).toBeNull();
  expect(analyticsBtn?.getAttribute('aria-label')).toBe('质量趋势');

  // Clearing physics badge restores data-base-label
  badges.physics = null;
  Router.updateBadges();
  expect(physicsBtn?.getAttribute('aria-label')).toBe('物理分析');
});

