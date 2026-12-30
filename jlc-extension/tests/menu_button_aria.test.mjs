import { readFileSync } from 'node:fs';
import { beforeEach, describe, expect, test, vi } from 'vitest';

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8');

function buildFullPanelDom() {
  const shellHtml = read('../iframe/src/html/shell_body.html');
  const physicsHtml = read('../iframe/src/html/ws_physics.html');
  const stdMenuHtml = read('../iframe/src/html/physics_standard.html');
  const engineHtml = read('../iframe/src/html/engine.html');
  const html = shellHtml
    .replace('@@include html/ws_physics.html', physicsHtml)
    .replace('@@include html/physics_standard.html', stdMenuHtml)
    .replace(/@@include [^\n]+/g, '') + '\n' + engineHtml;
  document.body.innerHTML = html;
}

function dispatchKey(target, key, opts = {}) {
  const ev = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...opts });
  target.dispatchEvent(ev);
  return ev;
}

function assertValidAriaMenuChildren(menuEl) {
  expect(menuEl.getAttribute('role')).toBe('menu');
  const label = menuEl.getAttribute('aria-label') || menuEl.getAttribute('aria-labelledby');
  expect(Boolean(label && label.trim())).toBe(true);
  // Direct children of role="menu" must only be menuitem, menuitemcheckbox, menuitemradio, group, or separator.
  const validDirectRoles = new Set(['menuitem', 'menuitemcheckbox', 'menuitemradio', 'group', 'separator']);
  for (const child of Array.from(menuEl.children)) {
    const role = child.getAttribute('role');
    expect(validDirectRoles.has(role)).toBe(true);
  }
  // No native checkbox inputs should live inside role="menu".
  expect(menuEl.querySelectorAll('input[type="checkbox"]').length).toBe(0);
}

describe('EDS.MenuButton WAI-ARIA unit behavior', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
    localStorage.clear();
  });

  test('supports Enter/Space/ArrowDown/ArrowUp opening, disabled-item skipping, Home/End, type-ahead, menuitemcheckbox toggling, Escape restoration, Tab dismissal, outside pointerdown, Bus navigate, and idempotent re-binding', async () => {
    const { EDS, Bus } = await import('panel:menu-button');

    document.body.innerHTML = `
      <button type="button" id="beforeBtn">Before</button>
      <button type="button" id="menuTrig">Actions</button>
      <div id="testMenu" hidden>
        <button type="button" id="miDisabledStart" role="menuitem" disabled>Alpha Disabled</button>
        <button type="button" id="miAlpha" role="menuitem">Alpha Action</button>
        <button type="button" id="miBeta" role="menuitemcheckbox" aria-checked="false">Beta Toggle</button>
        <button type="button" id="miDisabledMid" role="menuitem" disabled>Gamma Disabled</button>
        <button type="button" id="miGamma" role="menuitem">Gamma Action</button>
        <button type="button" id="miDelta" role="menuitem">Delta Action</button>
        <button type="button" id="miDisabledEnd" role="menuitem" disabled>Delta Disabled</button>
      </div>
      <button type="button" id="afterBtn">After</button>
    `;

    const trig = document.getElementById('menuTrig');
    const menu = document.getElementById('testMenu');
    const miAlpha = document.getElementById('miAlpha');
    const miBeta = document.getElementById('miBeta');
    const miGamma = document.getElementById('miGamma');
    const miDelta = document.getElementById('miDelta');

    const activated = [];
    miAlpha.addEventListener('click', () => activated.push('alpha'));
    miBeta.addEventListener('click', () => {
      const next = miBeta.getAttribute('aria-checked') !== 'true';
      miBeta.setAttribute('aria-checked', next ? 'true' : 'false');
      activated.push('beta:' + next);
    });
    miGamma.addEventListener('click', () => activated.push('gamma'));

    const onOpen = vi.fn();
    const onClose = vi.fn();
    EDS.MenuButton.configure(menu, { trigger: trig, visibility: 'hidden', onOpen, onClose });
    // Re-configure repeatedly to verify idempotent WeakMap binding (no duplicate listeners)
    EDS.MenuButton.configure(menu, { trigger: trig, visibility: 'hidden', onOpen, onClose });
    EDS.MenuButton.bindTrigger(menu, trig);

    expect(trig.getAttribute('aria-haspopup')).toBe('menu');
    expect(trig.getAttribute('aria-controls')).toBe('testMenu');
    expect(trig.getAttribute('aria-expanded')).toBe('false');
    expect(menu.getAttribute('role')).toBe('menu');
    expect(miAlpha.getAttribute('tabindex')).toBe('-1');
    expect(miBeta.getAttribute('tabindex')).toBe('-1');

    // ArrowDown on trigger opens and focuses first enabled item (skipping miDisabledStart)
    trig.focus();
    const evDownOpen = dispatchKey(trig, 'ArrowDown');
    expect(evDownOpen.defaultPrevented).toBe(true);
    expect(menu.hidden).toBe(false);
    expect(trig.getAttribute('aria-expanded')).toBe('true');
    expect(document.activeElement).toBe(miAlpha);
    expect(onOpen).toHaveBeenCalledTimes(1);

    // ArrowDown moves to miBeta
    dispatchKey(miAlpha, 'ArrowDown');
    expect(document.activeElement).toBe(miBeta);

    // Space on menuitemcheckbox toggles aria-checked and keeps menu open
    const evSpaceToggle = dispatchKey(miBeta, ' ');
    expect(evSpaceToggle.defaultPrevented).toBe(true);
    expect(miBeta.getAttribute('aria-checked')).toBe('true');
    expect(menu.hidden).toBe(false);
    expect(activated).toEqual(['beta:true']);

    // ArrowDown skips miDisabledMid and lands on miGamma
    dispatchKey(miBeta, 'ArrowDown');
    expect(document.activeElement).toBe(miGamma);

    // End jumps to last enabled item (miDelta, skipping miDisabledEnd)
    dispatchKey(miGamma, 'End');
    expect(document.activeElement).toBe(miDelta);

    // ArrowDown wraps around to first enabled item (miAlpha)
    dispatchKey(miDelta, 'ArrowDown');
    expect(document.activeElement).toBe(miAlpha);

    // ArrowUp wraps around to last enabled item (miDelta)
    dispatchKey(miAlpha, 'ArrowUp');
    expect(document.activeElement).toBe(miDelta);

    // Home jumps to first enabled item (miAlpha)
    dispatchKey(miDelta, 'Home');
    expect(document.activeElement).toBe(miAlpha);

    // First-character type-ahead skips disabled items and focuses matching enabled item
    dispatchKey(miAlpha, 'g');
    expect(document.activeElement).toBe(miGamma);

    // Escape closes menu, calls preventDefault(), and restores focus to trigger
    const evEsc = dispatchKey(miGamma, 'Escape');
    expect(evEsc.defaultPrevented).toBe(true);
    expect(menu.hidden).toBe(true);
    expect(trig.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(trig);
    expect(onClose).toHaveBeenCalledTimes(1);

    // ArrowUp on trigger opens and focuses last enabled item (miDelta)
    dispatchKey(trig, 'ArrowUp');
    expect(menu.hidden).toBe(false);
    expect(document.activeElement).toBe(miDelta);

    // Tab dismisses menu without calling preventDefault()
    const evTab = dispatchKey(miDelta, 'Tab');
    expect(evTab.defaultPrevented).toBe(false);
    expect(menu.hidden).toBe(true);
    expect(trig.getAttribute('aria-expanded')).toBe('false');

    // Shift+Tab also dismisses menu without calling preventDefault()
    dispatchKey(trig, 'Enter');
    expect(menu.hidden).toBe(false);
    expect(document.activeElement).toBe(miAlpha);
    const evShiftTab = dispatchKey(miAlpha, 'Tab', { shiftKey: true });
    expect(evShiftTab.defaultPrevented).toBe(false);
    expect(menu.hidden).toBe(true);

    // Space on trigger opens menu; Enter on menuitem activates and closes menu
    dispatchKey(trig, ' ');
    expect(menu.hidden).toBe(false);
    expect(document.activeElement).toBe(miAlpha);
    dispatchKey(miAlpha, 'Enter');
    expect(activated).toEqual(['beta:true', 'alpha']);
    expect(menu.hidden).toBe(true);

    // Outside pointerdown closes menu
    trig.click();
    expect(menu.hidden).toBe(false);
    document.getElementById('afterBtn').dispatchEvent(new Event('pointerdown', { bubbles: true }));
    expect(menu.hidden).toBe(true);
    expect(trig.getAttribute('aria-expanded')).toBe('false');

    // Bus navigate event closes menu
    trig.click();
    expect(menu.hidden).toBe(false);
    Bus.emit('navigate', { to: 'review' });
    expect(menu.hidden).toBe(true);
    expect(trig.getAttribute('aria-expanded')).toBe('false');
  });
});

describe('Workbench menus integration (#edsToolsPopover, #stdMenu, #soMoreMenuPop)', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
    localStorage.clear();
    vi.stubGlobal('renderHeatmap', vi.fn());
  });

  test('#edsToolsPopover supports keyboard navigation, Escape focus restoration without host Escape leak, and Tab dismissal', async () => {
    buildFullPanelDom();
    const { Router, bindShellChrome } = await import('panel:menu-button');

    Router.register('physics', { title: '物理', mount: vi.fn(), render: vi.fn(), unmount: vi.fn() });
    Router.registerFullWidth('gnd_return', { title: '地回流', bodyClass: 'gnd-standalone-active', activate: vi.fn(), deactivate: vi.fn(), isOpen: () => false });
    Router.registerFullWidth('topology', { title: '拓扑', bodyClass: 'topo-standalone-active', activate: vi.fn(), deactivate: vi.fn(), isOpen: () => false });
    Router.registerFullWidth('mechanical_export', { title: '机械导出', bodyClass: 'about-standalone-active', activate: vi.fn(), deactivate: vi.fn(), isOpen: () => false });
    Router.registerFullWidth('silkscreen', { title: '丝印', bodyClass: 'silk-standalone-active', activate: vi.fn(), deactivate: vi.fn(), isOpen: () => false });
    Router.registerFullWidth('filter', { title: '滤波', bodyClass: 'flt-standalone-active', activate: vi.fn(), deactivate: vi.fn(), isOpen: () => false });

    bindShellChrome();

    const btnTools = document.getElementById('btnRailTools');
    const popover = document.getElementById('edsToolsPopover');
    expect(btnTools.getAttribute('aria-haspopup')).toBe('menu');
    expect(btnTools.getAttribute('aria-controls')).toBe('edsToolsPopover');
    expect(btnTools.getAttribute('aria-expanded')).toBe('false');
    assertValidAriaMenuChildren(popover);

    // Open via ArrowDown -> focuses first tool item (gnd_return)
    btnTools.focus();
    dispatchKey(btnTools, 'ArrowDown');
    expect(popover.hidden).toBe(false);
    expect(btnTools.getAttribute('aria-expanded')).toBe('true');
    const items = [...popover.querySelectorAll('[role="menuitem"]')];
    expect(document.activeElement).toBe(items[0]);

    // ArrowDown -> second item, End -> last item, Home -> first item
    dispatchKey(items[0], 'ArrowDown');
    expect(document.activeElement).toBe(items[1]);
    dispatchKey(items[1], 'End');
    expect(document.activeElement).toBe(items[items.length - 1]);
    dispatchKey(items[items.length - 1], 'Home');
    expect(document.activeElement).toBe(items[0]);

    // Escape closes popover, prevents default (blocking host Escape cascade), and restores focus to #btnRailTools
    const escEv = dispatchKey(items[0], 'Escape');
    expect(escEv.defaultPrevented).toBe(true);
    expect(popover.hidden).toBe(true);
    expect(btnTools.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(btnTools);

    // Tab closes popover without preventing default
    dispatchKey(btnTools, 'Enter');
    expect(popover.hidden).toBe(false);
    const tabEv = dispatchKey(items[0], 'Tab');
    expect(tabEv.defaultPrevented).toBe(false);
    expect(popover.hidden).toBe(true);
    expect(btnTools.getAttribute('aria-expanded')).toBe('false');

    // Enter on first item activates gnd_return and closes popover
    dispatchKey(btnTools, ' ');
    expect(document.activeElement).toBe(items[0]);
    dispatchKey(items[0], 'Enter');
    expect(popover.hidden).toBe(true);
    expect(Router.current()).toBe('gnd_return');
  });

  test('#stdMenu multi-trigger ARIA semantics, menuitemcheckbox display toggles, and Escape focus restoration', async () => {
    buildFullPanelDom();
    const { Router, PhysicsPanel } = await import('panel:menu-button');

    Router.register('physics', { title: '物理', mount: vi.fn(), render: vi.fn(), unmount: vi.fn() });
    PhysicsPanel.init();
    Router.navigate('physics', { trigger: 'test' });

    const stdMenu = document.getElementById('stdMenu');
    const triggers = [...document.querySelectorAll('[data-std-menu]')];
    expect(triggers.length).toBeGreaterThanOrEqual(4);
    for (const trig of triggers) {
      expect(trig.getAttribute('aria-haspopup')).toBe('menu');
      expect(trig.getAttribute('aria-controls')).toBe('stdMenu');
      expect(trig.getAttribute('aria-expanded')).toBe('false');
    }

    // Open display menu via Space -> focuses first menuitemcheckbox
    const displayTrig = document.querySelector('[data-std-menu="display"]');
    expect(displayTrig).toBeTruthy();
    displayTrig.focus();
    dispatchKey(displayTrig, ' ');
    expect(stdMenu.hidden).toBe(false);
    expect(displayTrig.getAttribute('aria-expanded')).toBe('true');
    assertValidAriaMenuChildren(stdMenu);

    const checkboxes = [...stdMenu.querySelectorAll('[role="menuitemcheckbox"]')];
    expect(checkboxes.length).toBeGreaterThan(0);
    expect(document.activeElement).toBe(checkboxes[0]);

    // Space toggles aria-checked and keeps #stdMenu open
    const initialChecked = checkboxes[0].getAttribute('aria-checked');
    dispatchKey(checkboxes[0], ' ');
    expect(checkboxes[0].getAttribute('aria-checked')).toBe(initialChecked === 'true' ? 'false' : 'true');
    expect(stdMenu.hidden).toBe(false);

    // ArrowDown moves to second menuitemcheckbox
    dispatchKey(checkboxes[0], 'ArrowDown');
    expect(document.activeElement).toBe(checkboxes[1]);

    // Escape closes #stdMenu, prevents default, and returns focus to display trigger
    const escEv = dispatchKey(checkboxes[1], 'Escape');
    expect(escEv.defaultPrevented).toBe(true);
    expect(stdMenu.hidden).toBe(true);
    expect(displayTrig.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(displayTrig);

    // Switching from signalReturn trigger to more trigger updates aria-expanded cleanly
    const sigTrig = document.getElementById('btnSignalReturnMenu');
    const moreTrig = document.querySelector('[data-std-menu="more"]');
    sigTrig.click();
    expect(stdMenu.hidden).toBe(false);
    expect(sigTrig.getAttribute('aria-expanded')).toBe('true');
    assertValidAriaMenuChildren(stdMenu);

    moreTrig.click();
    expect(stdMenu.hidden).toBe(false);
    expect(sigTrig.getAttribute('aria-expanded')).toBe('false');
    expect(moreTrig.getAttribute('aria-expanded')).toBe('true');
    assertValidAriaMenuChildren(stdMenu);

    // Tab dismisses #stdMenu without trapping focus
    const firstMoreItem = stdMenu.querySelector('[role="menuitem"]:not(:disabled)');
    expect(document.activeElement).toBe(firstMoreItem);
    const tabEv = dispatchKey(firstMoreItem, 'Tab');
    expect(tabEv.defaultPrevented).toBe(false);
    expect(stdMenu.hidden).toBe(true);
    expect(moreTrig.getAttribute('aria-expanded')).toBe('false');
  });

  test('#soMoreMenuPop skips disabled export buttons, restores focus on Escape, dismisses on Tab, and stays idempotent across toolbar re-renders', async () => {
    buildFullPanelDom();
    const { state, Router } = await import('panel:menu-button');

    // Navigate to signoff with no CI report (export items disabled, #btnSoGenTpl enabled)
    state.vcs.ciReport = null;
    state.vcs.ciEmitters = null;
    state.vcs.ciTplBusy = false;
    Router.navigate('signoff', { trigger: 'test' });
    // Trigger a second toolbar re-render to verify idempotent binding
    Router.updateToolbar();

    const btnMore = document.getElementById('btnSoMoreMenu');
    const pop = document.getElementById('soMoreMenuPop');
    expect(btnMore).toBeTruthy();
    expect(pop).toBeTruthy();
    expect(btnMore.getAttribute('aria-haspopup')).toBe('menu');
    expect(btnMore.getAttribute('aria-controls')).toBe('soMoreMenuPop');
    expect(btnMore.getAttribute('aria-expanded')).toBe('false');
    assertValidAriaMenuChildren(pop);

    // Export items are disabled; activating #btnSoMoreMenu skips them and focuses #btnSoGenTpl
    expect(document.getElementById('btnSoCopyPrMd').disabled).toBe(true);
    expect(document.getElementById('btnSoDlSarif').disabled).toBe(true);
    expect(document.getElementById('btnSoDlJunit').disabled).toBe(true);
    const genTpl = document.getElementById('btnSoGenTpl');
    expect(genTpl.disabled).toBe(false);

    btnMore.focus();
    dispatchKey(btnMore, 'Enter');
    expect(pop.classList.contains('open')).toBe(true);
    expect(btnMore.getAttribute('aria-expanded')).toBe('true');
    expect(document.activeElement).toBe(genTpl);

    // Escape closes #soMoreMenuPop, prevents default, and restores focus to #btnSoMoreMenu
    const escEv = dispatchKey(genTpl, 'Escape');
    expect(escEv.defaultPrevented).toBe(true);
    expect(pop.classList.contains('open')).toBe(false);
    expect(btnMore.getAttribute('aria-expanded')).toBe('false');
    expect(document.activeElement).toBe(btnMore);

    // Tab closes #soMoreMenuPop cleanly without preventing default
    dispatchKey(btnMore, 'ArrowDown');
    expect(pop.classList.contains('open')).toBe(true);
    const tabEv = dispatchKey(genTpl, 'Tab');
    expect(tabEv.defaultPrevented).toBe(false);
    expect(pop.classList.contains('open')).toBe(false);
    expect(btnMore.getAttribute('aria-expanded')).toBe('false');
  });
});
