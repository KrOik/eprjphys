import assert from 'node:assert/strict';
import fs from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { expect, test } from 'vitest';

const extDir = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const extPath = rel => resolve(extDir, rel);

test('assembled panel has no forbidden host DOM dependencies', () => {
  for (const file of ['iframe/index.html', 'dist/index.js', 'task_module.js']) {
    const source = fs.readFileSync(extPath(file), 'utf8');
    for (const token of [
      'window.parent', 'window.top', 'frameElement', 'lc_modal_dialog__',
      'data-dialog-tagitem', 'eprjphys.panel.reveal', 'bindNativeFoldEscape',
      'sys_Environment.getTheme', 'sys_Window.getTheme', 'sys_PanelControl.getTheme',
    ]) {
      expect(source, `${file} must not depend on ${token}`).not.toContain(token);
    }
  }
});

test('test_host_entry_releases_focus_to_canvas_on_minimize_and_close', async () => {
const code = fs.readFileSync(extPath('dist/index.js'), 'utf8');

const storage = new Map();
let hostFocused = 0;
let canvasFocused = 0;
let minBtnBlurred = 0;
let iframeActiveBlurred = 0;
let iframeWinBlurred = 0;
let capturedOpenOpts = null;

const pcbCanvas = {
  tagName: 'CANVAS',
  tabIndex: 0,
  hasAttribute: (name) => name === 'tabindex',
  getBoundingClientRect: () => ({ width: 1280, height: 800 }),
  closest: () => null,
  focus: () => { canvasFocused += 1; hostDoc.activeElement = pcbCanvas; },
};

const minBtn = {
  tagName: 'BUTTON',
  blur: () => { minBtnBlurred += 1; hostDoc.activeElement = hostDoc.body; },
};

let iframeRect = { width: 1080, height: 720 };
let iframeDisplay = 'block';

const panelIframe = {
  id: 'eprjphys_main_panel',
  tagName: 'IFRAME',
  src: '/iframe/index.html',
  getAttribute: (name) => name === 'src' ? '/iframe/index.html' : null,
  getBoundingClientRect: () => iframeRect,
  closest: () => dialogWrapper,
  parentElement: null,
  contentWindow: {
    document: {
      activeElement: { blur: () => { iframeActiveBlurred += 1; } },
    },
    blur: () => { iframeWinBlurred += 1; },
  },
};

const dialogWrapper = {
  tagName: 'DIV',
  contains: (el) => el === panelIframe || el === minBtn || el === dialogWrapper,
  getBoundingClientRect: () => iframeRect,
  parentElement: null,
};
panelIframe.parentElement = dialogWrapper;

const hostDoc = {
  body: { tagName: 'BODY' },
  documentElement: { tagName: 'HTML' },
  activeElement: minBtn,
  getElementById: (id) => (id === 'eprjphys_main_panel' ? panelIframe : null),
  querySelectorAll: (sel) => {
    if (sel === 'canvas') return [pcbCanvas];
    if (sel === 'iframe') return [panelIframe];
    return [];
  },
};

const hostWin = {
  document: hostDoc,
  localStorage: {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  },
  getComputedStyle: () => ({ display: iframeDisplay, visibility: 'visible', opacity: '1' }),
  focus: () => { hostFocused += 1; },
};

const eda = {
  sys_IFrame: {
    openIFrame: async (_path, _w, _h, _id, opts) => {
      capturedOpenOpts = opts;
      return true;
    },
  },
};

const ctx = vm.createContext({
  window: hostWin,
  document: hostDoc,
  eda,
  console,
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout: () => {},
  URL,
});

vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

(async () => {
  await api.eprjphysWorkbenchReveal();
  assert.equal(typeof capturedOpenOpts.buttonCallbackFn, 'function');
  assert.equal(
    capturedOpenOpts.minimizeStyle,
    'constricted',
    'Keep the compact EDA title bar with the native window controls',
  );

  // 1. If panel is still expanded (e.g. restore click), minimize callback must NOT steal focus.
  iframeRect = { width: 1080, height: 720 };
  iframeDisplay = 'block';
  hostDoc.activeElement = minBtn;
  capturedOpenOpts.buttonCallbackFn('minimize');
  assert.equal(canvasFocused, 0, 'Expanded panel should not lose focus');

  // 2. When panel collapses (height < 80px), minimize callback releases focus to PCB canvas.
  iframeRect = { width: 1080, height: 36 };
  hostDoc.activeElement = minBtn;
  capturedOpenOpts.buttonCallbackFn('minimize');
  assert.ok(iframeActiveBlurred >= 1, 'Iframe active element should be blurred');
  assert.ok(iframeWinBlurred >= 1, 'Iframe window should be blurred');
  assert.ok(minBtnBlurred >= 1, 'Host minimize button should be blurred');
  assert.ok(canvasFocused >= 1, 'Host PCB canvas should receive focus');
  assert.ok(hostFocused >= 1, 'Host window should receive focus');
  assert.equal(hostDoc.activeElement, pcbCanvas);

  // 3. Close callback clears folded flag and restores focus to canvas.
  storage.set('eprjphys_panel_folded', '1');
  hostDoc.activeElement = minBtn;
  const prevCanvasFocus = canvasFocused;
  const pending = [];
  ctx.setTimeout = (fn) => pending.push(fn);
  capturedOpenOpts.buttonCallbackFn('close');
  assert.equal(storage.has('eprjphys_panel_folded'), false);
  assert.equal(canvasFocused, prevCanvasFocus + 1);
  let stolen = 0;
  const input = { tagName: 'INPUT', blur: () => stolen++ };
  hostDoc.activeElement = input;
  for (const fn of pending.splice(0)) fn();
  assert.equal(stolen, 0, 'Close timers must leave the next host interaction alone');
  assert.equal(hostDoc.activeElement, input);

  await api.eprjphysWorkbenchReveal();
  storage.set('eprjphys_panel_folded', '1');
  let expanded = 0;
  panelIframe.contentWindow.EprjPhysShell = { markPanelExpanded: () => expanded++ };
  eda.sys_IFrame.showIFrame = async () => true;
  await api.eprjphysWorkbenchReveal();
  assert.equal(expanded, 1, 'A reused iframe must leave folded mode');
})();
});

test('test_worker_reuses_hidden_frame_without_window_or_local_storage', async () => {
const calls = [];
let button;
const eda = { sys_IFrame: {
  openIFrame: async (path, w, h, id, opts) => {
    calls.push('open');
    button = opts.buttonCallbackFn;
    return true;
  },
  showIFrame: async id => { calls.push('show'); return true; },
} };
const ctx = vm.createContext({ eda, console, URL, setTimeout, clearTimeout });
vm.runInContext(fs.readFileSync(extPath('dist/index.js'), 'utf8'), ctx);
(async () => {
  const reveal = ctx.edaEsbuildExportName.eprjphysWorkbenchReveal;
  await reveal();
  await reveal();
  button('close');
  await reveal();
  assert.deepEqual(calls, ['open', 'show', 'open']);
})().catch(err => { console.error(err); process.exit(1); });
});

test('test_iframe_shell_releases_focus_on_fold_and_forwards_escape_when_collapsed', async () => {
const entry = fs.readFileSync(extPath('dist/index.js'), 'utf8');
const shared = entry.split('// BEGIN shared panel focus')[1].split('// END shared panel focus')[0];
const shellCode = shared + fs.readFileSync(extPath('iframe/src/js/shell_chrome.js'), 'utf8');

const storage = new Map();
const docListeners = [];
const winListeners = [];
const dispatchedHostEvents = [];
let hostFocused = 0;
let canvasFocused = 0;
let iframeWinBlurred = 0;
let selfBtnBlurred = 0;
let hostFrameBlurred = 0;
let hideCalls = 0;
let connectDrawerClosed = false;

class FakeKeyboardEvent {
  constructor(type, init = {}) {
    this.type = type;
    this.key = init.key || '';
    this.code = init.code || '';
    this.keyCode = init.keyCode || 0;
    this.which = init.which || 0;
    this.bubbles = Boolean(init.bubbles);
    this.cancelable = Boolean(init.cancelable);
    this.composed = Boolean(init.composed);
  }
}

const pcbCanvas = {
  tagName: 'CANVAS',
  tabIndex: 0,
  hasAttribute: (name) => name === 'tabindex',
  getBoundingClientRect: () => ({ width: 1400, height: 900 }),
  closest: () => null,
  focus: () => { canvasFocused += 1; parentDoc.activeElement = pcbCanvas; },
  dispatchEvent: (ev) => { dispatchedHostEvents.push(ev); return true; },
};

let frameRect = { width: 1080, height: 720 };
const frameEl = {
  tagName: 'IFRAME',
  getBoundingClientRect: () => frameRect,
  closest: () => dialogRoot,
  parentElement: null,
  blur: () => { hostFrameBlurred += 1; parentDoc.activeElement = parentDoc.body; },
};
const dialogRoot = {
  tagName: 'DIV',
  getBoundingClientRect: () => frameRect,
  contains: (el) => el === frameEl || el === dialogRoot,
  parentElement: null,
};
frameEl.parentElement = dialogRoot;

const parentDoc = {
  body: { tagName: 'BODY' },
  documentElement: { tagName: 'HTML' },
  activeElement: frameEl,
  querySelectorAll: (sel) => (sel === 'canvas' ? [pcbCanvas] : []),
};

const parentWin = {
  document: parentDoc,
  KeyboardEvent: FakeKeyboardEvent,
  getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
  focus: () => { hostFocused += 1; },
};

const selfBtn = {
  tagName: 'BUTTON',
  blur: () => { selfBtnBlurred += 1; iframeDoc.activeElement = iframeDoc.body; },
};

const connectBackdrop = {
  addEventListener: () => {},
  classList: {
    _open: false,
    contains: (c) => c === 'open' && connectBackdrop.classList._open,
    remove: (c) => {
      if (c === 'open') {
        connectBackdrop.classList._open = false;
        connectDrawerClosed = true;
      }
    },
  },
};

const settingsBackdrop = {
  addEventListener: () => {},
  classList: {
    _open: false,
    contains: (c) => c === 'open' && settingsBackdrop.classList._open,
    remove: (c) => {
      if (c === 'open') {
        settingsBackdrop.classList._open = false;
        settingsDrawerClosed = true;
      }
    },
  },
};
let settingsDrawerClosed = false;

const elements = new Map([
  ['edsConnectBackdrop', connectBackdrop],
  ['edsSettingsBackdrop', settingsBackdrop],
  ['edsApp', { dataset: {}, style: {}, addEventListener: () => {} }],
  ['edsMainCol', { addEventListener: () => {} }],
  ['btnClearVault', { addEventListener: () => {} }],
]);

const iframeDoc = {
  hidden: false,
  body: { tagName: 'BODY' },
  activeElement: selfBtn,
  addEventListener: (type, fn, capture) =>
    docListeners.push({ type, fn, capture: Boolean(capture) }),
};

const iframeWin = {
  parent: parentWin,
  frameElement: frameEl,
  innerWidth: 1080,
  innerHeight: 720,
  localStorage: {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  },
  blur: () => { iframeWinBlurred += 1; },
  addEventListener: (type, fn) => winListeners.push({ type, fn }),
  EprjPhysShell: {},
};

const ctx = vm.createContext({
  window: iframeWin,
  document: iframeDoc,
  localStorage: iframeWin.localStorage,
  KeyboardEvent: FakeKeyboardEvent,
  $: (id) => elements.get(id) || null,
  hasEda: () => true,
  eda: {
    sys_IFrame: {
      hideIFrame: async () => { hideCalls += 1; return true; },
    },
    sys_Message: {
      showToastMessage: () => {},
    },
  },
  Bus: { on: () => {} },
  Router: { updateToolbar: () => {}, updateBadges: () => {}, renderInspector: () => {} },
  AppStore: { get: () => ({ project: {}, board: {} }) },
  state: { vcs: {} },
  WS_ORDER: [],
  scheduleHeatmapRender: () => {},
  syncWatermarkSettingsUi: () => {},
  setupMaskedPathControl: () => {},
  setPathEditUnlocked: () => {},
  closeConnectDrawer: () => { connectBackdrop.classList.remove('open'); },
  showBanner: () => {},
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout: () => {},
  requestAnimationFrame: (fn) => { fn(); return 1; },
  console,
});

vm.runInContext(shellCode + '\nbindShellChrome();', ctx);

function fireDocKeydown(key) {
  let prevented = false;
  let stopped = false;
  const ev = {
    key,
    code: key,
    altKey: false,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    preventDefault: () => { prevented = true; },
    stopPropagation: () => { stopped = true; },
  };
  for (const l of docListeners.filter((x) => x.type === 'keydown' && x.capture)) {
    l.fn(ev);
    if (stopped) return { prevented, stopped };
  }
  for (const l of docListeners.filter((x) => x.type === 'keydown' && !x.capture)) {
    l.fn(ev);
  }
  return { prevented, stopped };
}

(async () => {
  const shell = iframeWin.EprjPhysShell;

  // 1. Expanded panel: Escape closes connect/settings drawers without forwarding to host.
  assert.equal(shell.isPanelCollapsed(), false);
  connectBackdrop.classList._open = true;
  const expRes = fireDocKeydown('Escape');
  assert.equal(expRes.prevented, true);
  assert.equal(connectDrawerClosed, true);
  assert.equal(dispatchedHostEvents.length, 0);

  settingsBackdrop.classList._open = true;
  const expSettingsRes = fireDocKeydown('Escape');
  assert.equal(expSettingsRes.prevented, true);
  assert.equal(settingsDrawerClosed, true);
  assert.equal(dispatchedHostEvents.length, 0);

  // 2. Programmatic foldWorkbenchToPcb blurs iframe and focuses host PCB canvas.
  iframeDoc.activeElement = selfBtn;
  parentDoc.activeElement = frameEl;
  const folded = await shell.foldWorkbenchToPcb('folded');
  assert.equal(folded, true);
  assert.equal(hideCalls, 1);
  assert.equal(shell.isPanelCollapsed(), true);
  assert.ok(selfBtnBlurred >= 1);
  assert.ok(iframeWinBlurred >= 1);
  assert.ok(hostFrameBlurred >= 1);
  assert.ok(canvasFocused >= 1);
  assert.ok(hostFocused >= 1);
  assert.equal(parentDoc.activeElement, pcbCanvas);

  // 3. While collapsed, pressing Escape inside iframe forwards keydown+keyup Escape to host canvas.
  parentDoc.activeElement = frameEl;
  const colRes = fireDocKeydown('Escape');
  assert.equal(colRes.prevented, true);
  assert.equal(colRes.stopped, true);
  assert.equal(dispatchedHostEvents.length, 2);
  assert.equal(dispatchedHostEvents[0].type, 'keydown');
  assert.equal(dispatchedHostEvents[0].key, 'Escape');
  assert.equal(dispatchedHostEvents[0].keyCode, 27);
  assert.equal(dispatchedHostEvents[1].type, 'keyup');
  assert.equal(dispatchedHostEvents[1].key, 'Escape');
  assert.equal(parentDoc.activeElement, pcbCanvas);

  // 4. A worker can show the iframe without access to its JS or storage.
  // The first click in the visible workbench must keep the caret in the panel.
  parentDoc.activeElement = frameEl;
  iframeDoc.activeElement = selfBtn;
  const beforeShow = canvasFocused;
  for (const l of winListeners.filter((x) => x.type === 'focus')) l.fn({ type: 'focus' });
  assert.equal(canvasFocused, beforeShow, 'Revealing the panel must not steal its first click');
  assert.equal(storage.has('eprjphys_panel_folded'), false);
  assert.equal(shell.isPanelCollapsed(), false);
  // Native resize collapse releases focus again.
  const prevFocus = canvasFocused;
  iframeWin.innerHeight = 0;
  frameRect = { width: 220, height: 0 };
  parentDoc.activeElement = frameEl;
  for (const l of winListeners.filter((x) => x.type === 'resize')) l.fn();
  assert.equal(shell.isPanelCollapsed(), true);
  assert.ok(canvasFocused > prevFocus);
  assert.equal(parentDoc.activeElement, pcbCanvas);

  let stolen = 0;
  const input = { tagName: 'INPUT', blur: () => stolen++ };
  parentDoc.activeElement = input;
  for (const l of winListeners.filter((x) => x.type === 'pagehide')) l.fn();
  assert.equal(stolen, 0);
  assert.equal(parentDoc.activeElement, input);
  assert.equal(dispatchedHostEvents.length, 2, 'No automatic Escape on teardown');

  iframeWin.innerHeight = 720;
  frameRect = { width: 1080, height: 720 };
  shell.markPanelExpanded();
  parentDoc.activeElement = frameEl;
  iframeDoc.activeElement = selfBtn;
  iframeDoc.hidden = true;
  const beforeBackground = canvasFocused;
  for (const l of docListeners.filter((x) => x.type === 'visibilitychange')) l.fn();
  assert.equal(canvasFocused, beforeBackground, 'Switching apps must preserve panel focus');
  iframeDoc.hidden = false;
  const calls = [];
  for (const name of ['hideIFrame', 'closeIFrame']) {
    ctx.eda.sys_IFrame[name] = async (id) => { calls.push([name, id]); return false; };
  }
  const beforeFailure = selfBtnBlurred;
  assert.equal(await shell.foldWorkbenchToPcb(), false);
  assert.deepEqual(calls, [
    ['hideIFrame', 'eprjphys_main_panel'],
    ['closeIFrame', 'eprjphys_main_panel'],
  ]);
  assert.equal(selfBtnBlurred, beforeFailure, 'Failed hide must leave the focused input alone');
  let resolveHide;
  ctx.eda.sys_IFrame.hideIFrame = () => new Promise(resolve => { resolveHide = resolve; });
  const pending = shell.foldWorkbenchToPcb();
  assert.equal(shell.foldWorkbenchToPcb(), pending);
  shell.markPanelExpanded();
  resolveHide(true);
  assert.equal(await pending, false);
  assert.equal(
    shell.isPanelCollapsed(),
    false,
    'A late hide result must not override a newer reveal',
  );
  assert.equal(parentDoc.activeElement, frameEl);
})();
});

test('test_collapsed_bar_geometry_width_and_button_centered_clamping', () => {
const code = fs.readFileSync(extPath('dist/index.js'), 'utf8');
const ctx = vm.createContext({ console, URL, setTimeout, clearTimeout });
vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

// 1. Compact width derived from measured header slots (tightly fits name + 3 buttons).
const normalW = api.computeCollapsedBarWidth({ titleWidth: 62, controlsWidth: 92 });
assert.equal(normalW, 178);
assert.ok(normalW >= 144 && normalW <= 184);

const minClampedW = api.computeCollapsedBarWidth({ titleWidth: 20, controlsWidth: 40 });
assert.equal(minClampedW, 144);

const maxClampedW = api.computeCollapsedBarWidth({ titleWidth: 320, controlsWidth: 100 });
assert.equal(maxClampedW, 256);

const fallbackW = api.computeCollapsedBarWidth({});
assert.equal(fallbackW, 160);

// 2. Centered directly on the collapse button's center when inside viewport.
const centered = api.computeCollapsedBarRect({
  width: 194,
  height: 36,
  buttonRect: { left: 1384, top: 184, width: 28, height: 28 },
  viewportWidth: 1920,
  viewportHeight: 1080,
});
assert.equal(centered.width, 194);
assert.equal(centered.height, 36);
assert.equal(centered.left + centered.width / 2, 1398);
assert.equal(centered.top + centered.height / 2, 198);

// 3. Right-edge viewport clamping prevents off-screen clipping.
const rightEdge = api.computeCollapsedBarRect({
  width: 220,
  height: 36,
  buttonRect: { left: 1240, top: 24, width: 28, height: 28 },
  viewportWidth: 1280,
  viewportHeight: 800,
});
assert.equal(rightEdge.left, 1280 - 220 - 8);
assert.ok(rightEdge.left + rightEdge.width <= 1280 - 8);

// 4. Left-edge and top-edge clamping.
const topLeft = api.computeCollapsedBarRect({
  width: 220,
  height: 36,
  buttonRect: { left: 12, top: 2, width: 24, height: 24 },
  viewportWidth: 1280,
  viewportHeight: 800,
});
assert.equal(topLeft.left, 8);
assert.equal(topLeft.top, 8);

// 5. Bottom-edge clamping.
const bottomEdge = api.computeCollapsedBarRect({
  width: 220,
  height: 36,
  buttonRect: { left: 600, top: 778, width: 28, height: 28 },
  viewportWidth: 1280,
  viewportHeight: 800,
});
assert.equal(bottomEdge.top, 800 - 36 - 8);

// 6. Very narrow viewport clamps width cleanly inside margins.
const narrow = api.computeCollapsedBarRect({
  width: 220,
  height: 36,
  buttonRect: { left: 90, top: 40, width: 24, height: 24 },
  viewportWidth: 200,
  viewportHeight: 400,
});
assert.equal(narrow.width, 184);
assert.equal(narrow.left, 8);
});

test('test_host_panel_collapse_compact_bar_centers_on_button_and_restores_on_expand', async () => {
const code = fs.readFileSync(extPath('dist/index.js'), 'utf8');

function makeAttrs() {
  const map = new Map();
  return {
    _attrs: map,
    setAttribute(k, v) { map.set(k, String(v)); },
    getAttribute(k) { return map.has(k) ? map.get(k) : null; },
    removeAttribute(k) { map.delete(k); },
  };
}

let capturedOpenOpts = null;
let iframeRect = { left: 420, top: 216, width: 1080, height: 684 };
let dialogRect = { left: 420, top: 180, right: 1500, bottom: 900, width: 1080, height: 720 };
let headerRect = { left: 420, top: 180, right: 1500, bottom: 216, width: 1080, height: 36 };
const minBtnRect = { left: 1384, top: 184, right: 1412, bottom: 212, width: 28, height: 28 };
const maxBtnRect = { left: 1416, top: 184, right: 1444, bottom: 212, width: 28, height: 28 };
const closeBtnRect = { left: 1448, top: 184, right: 1476, bottom: 212, width: 28, height: 28 };

const headerListeners = [];
const headChildren = [];

const minBtn = Object.assign(makeAttrs(), {
  tagName: 'BUTTON',
  className: 'eda-btn-minimize',
  title: '收起',
  getBoundingClientRect: () => minBtnRect,
  closest: () => minBtn,
  blur: () => {},
});
const maxBtn = Object.assign(makeAttrs(), {
  tagName: 'BUTTON',
  className: 'eda-btn-maximize',
  title: '最大化',
  getBoundingClientRect: () => maxBtnRect,
  closest: () => maxBtn,
});
const closeBtn = Object.assign(makeAttrs(), {
  tagName: 'BUTTON',
  className: 'eda-btn-close',
  title: '关闭',
  getBoundingClientRect: () => closeBtnRect,
  closest: () => closeBtn,
});

const controlsEl = Object.assign(makeAttrs(), {
  tagName: 'DIV',
  className: 'eda-dialog-actions',
  textContent: '',
  children: [minBtn, maxBtn, closeBtn],
  contains: (el) => el === controlsEl || el === minBtn || el === maxBtn || el === closeBtn,
  getBoundingClientRect: () => ({ left: 1384, top: 184, width: 92, height: 28 }),
});

const titleEl = Object.assign(makeAttrs(), {
  tagName: 'SPAN',
  className: 'eda-dialog-title',
  textContent: 'EprjPhys',
  firstChild: { nodeType: 3, textContent: 'EprjPhys' },
  contains: (el) => el === titleEl,
  getBoundingClientRect: () => ({ left: 432, top: 188, width: 920, height: 20 }),
});

const headerEl = Object.assign(makeAttrs(), {
  tagName: 'DIV',
  className: 'eda-dialog-header',
  children: [titleEl, controlsEl],
  contains: (el) =>
    el === headerEl || el === titleEl || controlsEl.contains(el),
  querySelectorAll: (sel) => (sel.includes('button') ? [minBtn, maxBtn, closeBtn] : []),
  getBoundingClientRect: () => headerRect,
  addEventListener: (type, fn, capture) => headerListeners.push({ type, fn, capture }),
  removeEventListener: () => {},
});

const panelIframe = Object.assign(makeAttrs(), {
  id: 'eprjphys_main_panel',
  tagName: 'IFRAME',
  src: '/iframe/index.html',
  getBoundingClientRect: () => iframeRect,
  closest: () => dialogEl,
  parentElement: null,
  contentWindow: { document: { activeElement: null }, blur: () => {} },
});

const dialogEl = Object.assign(makeAttrs(), {
  tagName: 'DIV',
  className: 'eda-dialog',
  style: {
    width: '1080px',
    minWidth: '',
    maxWidth: '',
    left: '420px',
    top: '180px',
    right: '',
    bottom: '',
    margin: '',
    marginLeft: '',
    marginTop: '',
    transform: '',
  },
  children: [headerEl, panelIframe],
  contains: (el) => el === dialogEl || el === panelIframe || headerEl.contains(el),
  querySelectorAll: (sel) => (sel.includes('header') ? [headerEl] : []),
  getBoundingClientRect: () => dialogRect,
  parentElement: null,
});
panelIframe.parentElement = dialogEl;

const hostDoc = {
  body: { tagName: 'BODY' },
  documentElement: { tagName: 'HTML', clientWidth: 1920, clientHeight: 1080 },
  head: {
    appendChild: (el) => headChildren.push(el),
  },
  activeElement: minBtn,
  createElement: (tag) => ({ tagName: tag.toUpperCase(), id: '', textContent: '' }),
  createRange: () => ({
    selectNodeContents: () => {},
    getBoundingClientRect: () => ({ left: 432, top: 188, width: 62, height: 20 }),
  }),
  getElementById: (id) => {
    if (id === 'eprjphys_main_panel') return panelIframe;
    return headChildren.find((c) => c.id === id) || null;
  },
  querySelectorAll: (sel) => (sel === 'iframe' ? [panelIframe] : []),
};

const hostWin = {
  document: hostDoc,
  innerWidth: 1920,
  innerHeight: 1080,
  localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  getComputedStyle: () => ({
    position: 'fixed', display: 'block', visibility: 'visible', opacity: '1',
  }),
  addEventListener: () => {},
  removeEventListener: () => {},
  focus: () => {},
};

const eda = {
  sys_IFrame: {
    openIFrame: async (_p, _w, _h, _id, opts) => {
      capturedOpenOpts = opts;
      return true;
    },
  },
};

const ctx = vm.createContext({
  window: hostWin,
  document: hostDoc,
  eda,
  console,
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout: () => {},
  URL,
});
vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

(async () => {
  await api.eprjphysWorkbenchReveal();

  // Simulate user pointerdown on minimize button before host collapses iframe.
  const pd = headerListeners.find((l) => l.type === 'pointerdown');
  assert.ok(pd, 'Header pointerdown tracker should be attached');
  pd.fn({ target: minBtn });

  // Host collapses iframe to 0px height and calls minimize callback.
  iframeRect = { left: 420, top: 216, width: 1080, height: 0 };
  dialogRect = { left: 420, top: 180, right: 1500, bottom: 216, width: 1080, height: 36 };
  capturedOpenOpts.buttonCallbackFn('minimize');

  // Verify scoped stylesheet injected with non-overlapping flex slots.
  const injectedStyle = headChildren.find((c) => c.id === 'eprjphys-collapsed-panel-style');
  assert.ok(injectedStyle, 'Scoped collapsed bar stylesheet must be injected');
  assert.ok(injectedStyle.textContent.includes('display: flex !important;'));
  assert.ok(injectedStyle.textContent.includes('position: static !important;'));
  assert.ok(injectedStyle.textContent.includes('transform: none !important;'));

  // Verify attributes tagged cleanly on dialog/header/title/controls.
  assert.equal(dialogEl.getAttribute('data-eprjphys-collapsed'), '1');
  assert.equal(headerEl.getAttribute('data-eprjphys-collapse-header'), '1');
  assert.equal(titleEl.getAttribute('data-eprjphys-collapse-title'), '1');
  assert.equal(controlsEl.getAttribute('data-eprjphys-collapse-controls'), '1');

  // Verify compact width (178px instead of 1080px) and centered on minimize button (1398, 198).
  assert.equal(dialogEl.style.width, '178px');
  assert.equal(dialogEl.style.left, '1309px'); // 1398 - 178/2 = 1309
  assert.equal(dialogEl.style.top, '180px');   // 198 - 36/2 = 180
  assert.equal(dialogEl.style.transform, 'none');

  // Simulate expanding back: iframe height returns to 684px.
  iframeRect = { left: 420, top: 216, width: 1080, height: 684 };
  dialogRect = { left: 420, top: 180, right: 1500, bottom: 900, width: 1080, height: 720 };
  capturedOpenOpts.buttonCallbackFn('minimize');

  // Verify expanded width & position restored cleanly and collapsed attributes removed.
  assert.equal(dialogEl.getAttribute('data-eprjphys-collapsed'), null);
  assert.equal(headerEl.getAttribute('data-eprjphys-collapse-header'), null);
  assert.equal(titleEl.getAttribute('data-eprjphys-collapse-title'), null);
  assert.equal(controlsEl.getAttribute('data-eprjphys-collapse-controls'), null);
  assert.equal(dialogEl.style.width, '1080px');
  assert.equal(dialogEl.style.left, '420px');
  assert.equal(dialogEl.style.top, '180px');

  // Collapse again, then click maximize -> must restore expanded attributes/styles cleanly.
  iframeRect = { left: 420, top: 216, width: 1080, height: 0 };
  dialogRect = { left: 420, top: 180, right: 1500, bottom: 216, width: 1080, height: 36 };
  capturedOpenOpts.buttonCallbackFn('minimize');
  assert.equal(dialogEl.getAttribute('data-eprjphys-collapsed'), '1');
  capturedOpenOpts.buttonCallbackFn('maximize');
  assert.equal(dialogEl.getAttribute('data-eprjphys-collapsed'), null);
  assert.equal(dialogEl.style.width, '1080px');
})();
});

test('test_collapsed_bar_matches_blob_iframe_nested_dialog_and_hides_extra_header_items', async () => {
const code = fs.readFileSync(extPath('dist/index.js'), 'utf8');

function makeAttrs() {
  const map = new Map();
  return {
    setAttribute(k, v) { map.set(k, String(v)); },
    getAttribute(k) { return map.has(k) ? map.get(k) : null; },
    removeAttribute(k) { map.delete(k); },
  };
}

function makeStyle(initial = {}) {
  const props = new Map(Object.entries(initial).map(([k, v]) => [k, { value: v, priority: '' }]));
  const styleObj = {
    setProperty(k, v, prio = '') {
      props.set(k, { value: String(v), priority: String(prio) });
    },
    removeProperty(k) { props.delete(k); },
    getPropertyPriority(k) { return props.has(k) ? props.get(k).priority : ''; },
    getPropertyValue(k) { return props.has(k) ? props.get(k).value : ''; },
  };
  return new Proxy(styleObj, {
    get(target, prop) {
      if (prop in target) return target[prop];
      const cssName = String(prop).replace(/[A-Z]/g, (m) => '-' + m.toLowerCase());
      return props.has(cssName) ? props.get(cssName).value : '';
    },
    set(target, prop, value) {
      const cssName = String(prop).replace(/[A-Z]/g, (m) => '-' + m.toLowerCase());
      props.set(cssName, { value: String(value), priority: '' });
      return true;
    },
  });
}

let capturedOpenOpts = null;
let iframeRect = { left: 200, top: 136, width: 1080, height: 684 };
let dialogRect = { left: 200, top: 100, right: 1280, bottom: 820, width: 1080, height: 720 };
const headerRect = { left: 200, top: 100, right: 1280, bottom: 136, width: 1080, height: 36 };

const pinBtn = Object.assign(makeAttrs(), {
  tagName: 'BUTTON',
  className: 'lceda-btn-pin',
  title: '置顶',
  getBoundingClientRect: () => ({ left: 1140, top: 104, width: 24, height: 24 }),
  closest: () => pinBtn,
});
const minBtn = Object.assign(makeAttrs(), {
  tagName: 'BUTTON',
  className: 'lceda-btn-min',
  title: '收起',
  getBoundingClientRect: () => ({ left: 1170, top: 104, width: 24, height: 24 }),
  closest: () => minBtn,
});
const maxBtn = Object.assign(makeAttrs(), {
  tagName: 'BUTTON',
  className: 'lceda-btn-max',
  title: '最大化',
  getBoundingClientRect: () => ({ left: 1196, top: 104, width: 24, height: 24 }),
  closest: () => maxBtn,
});
const closeBtn = Object.assign(makeAttrs(), {
  tagName: 'BUTTON',
  className: 'lceda-btn-close',
  title: '关闭',
  getBoundingClientRect: () => ({ left: 1222, top: 104, width: 24, height: 24 }),
  closest: () => closeBtn,
});

const badgeEl = Object.assign(makeAttrs(), {
  tagName: 'SPAN',
  className: 'lceda-status-badge',
  textContent: 'LIVE',
  contains: (el) => el === badgeEl,
  getBoundingClientRect: () => ({ left: 300, top: 108, width: 40, height: 20 }),
});
const titleEl = Object.assign(makeAttrs(), {
  tagName: 'SPAN',
  className: 'lceda-title',
  textContent: 'EprjPhys',
  firstChild: { nodeType: 3, textContent: 'EprjPhys' },
  contains: (el) => el === titleEl,
  getBoundingClientRect: () => ({ left: 210, top: 108, width: 60, height: 20 }),
});
const controlsEl = Object.assign(makeAttrs(), {
  tagName: 'DIV',
  className: 'lceda-actions',
  textContent: '',
  children: [pinBtn, minBtn, maxBtn, closeBtn],
  contains: (el) => el === controlsEl || [pinBtn, minBtn, maxBtn, closeBtn].includes(el),
  getBoundingClientRect: () => ({ left: 1170, top: 104, width: 76, height: 24 }),
});
const headerEl = Object.assign(makeAttrs(), {
  tagName: 'DIV',
  className: 'lceda-header',
  textContent: 'EprjPhys',
  children: [titleEl, badgeEl, controlsEl],
  contains: (el) => el === headerEl || el === titleEl || el === badgeEl || controlsEl.contains(el),
  querySelectorAll: (sel) => (sel.includes('button') ? [pinBtn, minBtn, maxBtn, closeBtn] : []),
  getBoundingClientRect: () => headerRect,
  addEventListener: () => {},
  removeEventListener: () => {},
});

const resizeHandle = {
  tagName: 'DIV',
  className: 'lceda-resize-handle',
  contains: (el) => el === resizeHandle,
};
// Blob URL + random ID (no '/iframe/index.html', no id='eprjphys_main_panel')!
const panelIframe = Object.assign(makeAttrs(), {
  id: 'lceda-random-frame-991',
  tagName: 'IFRAME',
  src: 'blob:https://pro.lceda.cn/12345678-aaaa-bbbb-cccc-1234567890ab',
  getBoundingClientRect: () => iframeRect,
  closest: () => null,
  parentElement: null,
  contentWindow: { EprjPhysShell: {}, document: { activeElement: null }, blur: () => {} },
});
const bodyWrap = Object.assign(makeAttrs(), {
  tagName: 'DIV',
  className: 'lceda-body-wrap',
  style: makeStyle(),
  children: [resizeHandle, panelIframe],
  contains: (el) => el === bodyWrap || el === resizeHandle || el === panelIframe,
  querySelectorAll: () => [],
  getBoundingClientRect: () => iframeRect,
  parentElement: null,
});
const outerDialog = Object.assign(makeAttrs(), {
  tagName: 'DIV',
  className: 'lceda-floating-shell',
  style: makeStyle({ width: '1080px', left: '200px', top: '100px' }),
  children: [headerEl, bodyWrap],
  contains: (el) => el === outerDialog || headerEl.contains(el) || bodyWrap.contains(el),
  querySelectorAll: (sel) => (sel.includes('header') ? [headerEl] : []),
  getBoundingClientRect: () => dialogRect,
  parentElement: null,
});
panelIframe.parentElement = bodyWrap;
bodyWrap.parentElement = outerDialog;

const headChildren = [];
const hostDoc = {
  body: { tagName: 'BODY' },
  documentElement: { tagName: 'HTML', clientWidth: 1920, clientHeight: 1080 },
  head: { appendChild: (el) => headChildren.push(el) },
  activeElement: minBtn,
  createElement: (tag) => ({ tagName: tag.toUpperCase(), id: '', textContent: '' }),
  createRange: () => ({
    selectNodeContents: () => {},
    getBoundingClientRect: () => ({ left: 210, top: 108, width: 60, height: 20 }),
  }),
  getElementById: (id) => headChildren.find((c) => c.id === id) || null,
  querySelector: () => null,
  querySelectorAll: (sel) => (sel === 'iframe' ? [panelIframe] : []),
};
const hostWin = {
  document: hostDoc,
  innerWidth: 1920,
  innerHeight: 1080,
  localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
  getComputedStyle: (el) => ({
    position: el === outerDialog ? 'fixed' : 'static',
    display: 'block',
    visibility: 'visible',
    opacity: '1',
  }),
  addEventListener: () => {},
  removeEventListener: () => {},
  focus: () => {},
};

const eda = {
  sys_IFrame: {
    openIFrame: async (_p, _w, _h, _id, opts) => { capturedOpenOpts = opts; return true; },
  },
};
const ctx = vm.createContext({
  window: hostWin,
  document: hostDoc,
  eda,
  console,
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout: () => {},
  URL,
});
vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

(async () => {
  await api.eprjphysWorkbenchReveal();
  iframeRect = { left: 200, top: 136, width: 1080, height: 0 };
  dialogRect = { left: 200, top: 100, right: 1280, bottom: 136, width: 1080, height: 36 };
  capturedOpenOpts.buttonCallbackFn('minimize');

  // Must find outerDialog (NOT bodyWrap!), apply compact !important width,
  // and hide extra badge + pin button.
  assert.equal(outerDialog.getAttribute('data-eprjphys-collapsed'), '1');
  assert.equal(bodyWrap.getAttribute('data-eprjphys-collapsed'), null);
  assert.equal(outerDialog.style.getPropertyPriority('width'), 'important');
  assert.equal(outerDialog.style.width, '160px'); // 60 + 4 + 6 + 76 + 14 = 160
  assert.equal(outerDialog.style.getPropertyValue('--eprjphys-collapsed-w'), '160px');
  assert.equal(badgeEl.getAttribute('data-eprjphys-collapse-hidden'), '1');
  assert.equal(pinBtn.getAttribute('data-eprjphys-collapse-hidden'), '1');
  assert.equal(minBtn.getAttribute('data-eprjphys-collapse-hidden'), null);
  assert.equal(maxBtn.getAttribute('data-eprjphys-collapse-hidden'), null);
  assert.equal(closeBtn.getAttribute('data-eprjphys-collapse-hidden'), null);

  // Expanding restores width and unhides extra header elements.
  iframeRect = { left: 200, top: 136, width: 1080, height: 684 };
  dialogRect = { left: 200, top: 100, right: 1280, bottom: 820, width: 1080, height: 720 };
  capturedOpenOpts.buttonCallbackFn('minimize');
  assert.equal(outerDialog.getAttribute('data-eprjphys-collapsed'), null);
  assert.equal(outerDialog.style.width, '1080px');
  assert.equal(badgeEl.getAttribute('data-eprjphys-collapse-hidden'), null);
  assert.equal(pinBtn.getAttribute('data-eprjphys-collapse-hidden'), null);
})();
});

test('test_collapsed_panel_inert_focus_and_host_escape_forwarding', () => {
const code = fs.readFileSync(extPath('dist/index.js'), 'utf8');
const dialogListeners = {};
const docListeners = {};
const winListeners = {};
const canvasEvents = [];
let canvasFocused = 0;

class FakeKeyEvent {
  constructor(type, init) {
    this.type = type;
    Object.assign(this, init || {});
  }
}

const pcbCanvas = {
  tagName: 'CANVAS',
  tabIndex: 0,
  hasAttribute: (n) => n === 'tabindex',
  getBoundingClientRect: () => ({ left: 0, top: 0, right: 1280, bottom: 800, width: 1280, height: 800 }),
  closest: () => null,
  focus: () => { canvasFocused += 1; hostDoc.activeElement = pcbCanvas; },
  dispatchEvent: (ev) => { canvasEvents.push({ type: ev.type, key: ev.key, forwarded: Boolean(ev.__eprjphysForwarded) }); return true; },
};

const attrs = new Map();
const makeEl = (tag, extra) => Object.assign({
  nodeType: 1,
  tagName: tag,
  style: { setProperty() {}, removeProperty() {}, getPropertyValue: () => '' },
  children: [],
  dataset: {},
  isConnected: true,
  getAttribute: (k) => attrs.get(extra && extra.id ? extra.id + ':' + k : k) ?? null,
  setAttribute: (k, v) => attrs.set(extra && extra.id ? extra.id + ':' + k : k, String(v)),
  removeAttribute: (k) => attrs.delete(extra && extra.id ? extra.id + ':' + k : k),
  contains: () => false,
  closest: () => null,
  querySelector: () => null,
  querySelectorAll: () => [],
  getBoundingClientRect: () => ({ left: 100, top: 20, right: 260, bottom: 56, width: 160, height: 36 }),
  addEventListener() {},
  removeEventListener() {},
  blur: () => { hostDoc.activeElement = hostDoc.body; },
}, extra || {});

const collapseBtn = makeEl('I', { id: 'btnFold', dataset: { test: 'fold-down' }, getBoundingClientRect: () => ({ left: 220, top: 24, right: 240, bottom: 44, width: 20, height: 20 }) });
const titleEl = makeEl('SPAN', { id: 'title', textContent: 'EprjPhys', matches: (s) => s === '.dialog-title' });
const header = makeEl('DIV', {
  id: 'header',
  children: [titleEl, collapseBtn],
  querySelector: (s) => (s.includes('fold-up') ? collapseBtn : null),
  contains: (el) => el === header || el === titleEl || el === collapseBtn,
});
collapseBtn.parentElement = header;
titleEl.parentElement = header;
const iframe = makeEl('IFRAME', {
  id: 'eprjphys_main_panel',
  src: '/iframe/index.html',
  inert: false,
  getAttribute: (k) => (k === 'src' ? '/iframe/index.html' : (attrs.get('eprjphys_main_panel:' + k) ?? null)),
  getBoundingClientRect: () => ({ left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }),
  contentWindow: { document: { activeElement: { blur() {} } }, blur() {} },
});
const body = makeEl('DIV', {
  id: 'body',
  contains: (el) => el === body || el === iframe,
  getBoundingClientRect: () => ({ left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }),
});
iframe.parentElement = body;
const nativeDialog = makeEl('DIV', { id: 'nativeDialog', children: [header, body] });
body.parentElement = nativeDialog;
header.parentElement = nativeDialog;
const dialog = makeEl('DIV', {
  id: 'eprjphys_main_panel_dialog_box',
  children: [nativeDialog],
  contains: (el) => el === dialog || el === nativeDialog || el === header || el === body || el === iframe || el === collapseBtn || el === titleEl,
  querySelector: (s) => {
    if (s.includes('lc_modal_dialog__body')) return body;
    if (s.includes('lc_modal_dialog__header')) return header;
    return null;
  },
  addEventListener: (ev, fn) => { (dialogListeners[ev] ||= []).push(fn); },
  removeEventListener: (ev, fn) => { dialogListeners[ev] = (dialogListeners[ev] || []).filter((f) => f !== fn); },
});
nativeDialog.parentElement = dialog;
iframe.closest = (s) => (s.includes('dialog_box') ? dialog : null);

const hostDoc = {
  body: { tagName: 'BODY', clientWidth: 1280, clientHeight: 800 },
  documentElement: { tagName: 'HTML', clientWidth: 1280, clientHeight: 800 },
  head: { appendChild() {} },
  hidden: false,
  hasFocus: () => true,
  activeElement: collapseBtn,
  getElementById: (id) => (id === 'eprjphys_main_panel_dialog_box' ? dialog : (id === 'eprjphys_main_panel' ? iframe : null)),
  querySelector: () => null,
  querySelectorAll: (s) => (s === 'canvas' ? [pcbCanvas] : (s === 'iframe' ? [iframe] : [])),
  createElement: () => makeEl('STYLE'),
  addEventListener: (ev, fn) => { (docListeners[ev] ||= []).push(fn); },
  removeEventListener: (ev, fn) => { docListeners[ev] = (docListeners[ev] || []).filter((f) => f !== fn); },
};
const hostWin = {
  document: hostDoc,
  innerWidth: 1280,
  innerHeight: 800,
  KeyboardEvent: FakeKeyEvent,
  getComputedStyle: (el) => ({
    display: (el === iframe || el === body) ? 'none' : 'block',
    visibility: 'visible',
    opacity: '1',
    position: 'fixed',
  }),
  focus() {},
  addEventListener(ev, fn, capture) {
    if (ev === 'keydown' && capture) (winListeners[ev] ||= []).push(fn);
  },
  removeEventListener(ev, fn, capture) {
    if (ev === 'keydown' && capture) winListeners[ev] = winListeners[ev].filter(f => f !== fn);
  },
};
hostDoc.defaultView = hostWin;
hostWin.window = hostWin;
hostWin.parent = hostWin;
hostWin.top = hostWin;

const ctx = vm.createContext({
  window: hostWin,
  document: hostDoc,
  console,
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout() {},
  URL,
});
vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

const syncRes = api.syncCollapsedPanelLayout('eprjphys_main_panel', { requestFold: true });
const inertWhenCollapsed = iframe.inert;
const activeAfterCollapse = hostDoc.activeElement === pcbCanvas;

// Focus may return to a title button, but an EDA editor must keep its own focus.
assert.equal(dialogListeners.focusin.length, 1);
assert.equal(winListeners.keydown.length, 1);
hostDoc.activeElement = collapseBtn;
dialogListeners.focusin[0]();
assert.equal(hostDoc.activeElement, pcbCanvas);
const editor = { tagName: 'INPUT' };
hostDoc.activeElement = editor;
dialogListeners.focusin[0]();
winListeners.keydown[0]({ key: 'Escape', target: editor });
assert.equal(hostDoc.activeElement, editor);
assert.equal(canvasEvents.length, 0);
assert.equal((docListeners.keydown || []).length, 0);

// Simulate focus returning to collapseBtn inside collapsed dialog, then Escape pressed during PCB routing
hostDoc.activeElement = collapseBtn;
let escPrevented = false;
let escStopped = false;
for (const fn of (winListeners.keydown || [])) {
  fn({
    key: 'Escape',
    target: collapseBtn,
    preventDefault() { escPrevented = true; },
    stopImmediatePropagation() { escStopped = true; },
  });
}
const activeAfterEsc = hostDoc.activeElement === pcbCanvas;

// Expand restores iframe.inert = false and detaches collapsed keydown/focusin watchers
api.restoreExpandedPanelLayout('eprjphys_main_panel');
const inertAfterExpand = iframe.inert;
const keyListenersAfterExpand = (winListeners.keydown || []).length;
assert.equal(dialogListeners.focusin.length, 0);

const __result = {
  collapsed: syncRes.collapsed,
  inertWhenCollapsed,
  activeAfterCollapse,
  escPrevented,
  escStopped,
  activeAfterEsc,
  canvasEvents,
  inertAfterExpand,
  keyListenersAfterExpand,
};
  expect(__result.collapsed).toBe(true);
  expect(__result.inertWhenCollapsed).toBe(true);
  expect(__result.activeAfterCollapse).toBe(true);
  expect(__result.escPrevented).toBe(true);
  expect(__result.escStopped).toBe(true);
  expect(__result.activeAfterEsc).toBe(true);
  expect(__result.canvasEvents.some(ev => ev.type === 'keydown' && ev.key === 'Escape' && ev.forwarded)).toBe(true);
  expect(__result.inertAfterExpand).toBe(false);
  expect(__result.keyListenersAfterExpand).toBe(0);
});

test('test_minimize_keeps_native_eda_window_and_workspace', async () => {
const code = fs.readFileSync(extPath('dist/index.js'), 'utf8');
const storage = new Map();
const closedIds = [];
let openCount = 0;
let capturedCb = null;
const bodyChildren = [];
let canvasFocused = 0;

const pcbCanvas = {
  tagName: 'CANVAS',
  tabIndex: 0,
  hasAttribute: (n) => n === 'tabindex',
  getBoundingClientRect: () => ({ left: 0, top: 0, right: 1280, bottom: 800, width: 1280, height: 800 }),
  closest: () => null,
  focus: () => { canvasFocused += 1; hostDoc.activeElement = pcbCanvas; },
};

function makeEl(tag) {
  const attrs = new Map();
  const listeners = {};
  const el = {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    id: '',
    textContent: '',
    style: { cssText: '', setProperty() {}, removeProperty() {}, getPropertyValue: () => '' },
    children: [],
    isConnected: true,
    parentElement: null,
    getAttribute: (k) => attrs.get(k) ?? null,
    setAttribute: (k, v) => attrs.set(k, String(v)),
    removeAttribute: (k) => attrs.delete(k),
    appendChild(child) { child.parentElement = el; el.children.push(child); return child; },
    removeChild(child) { const idx = el.children.indexOf(child); if (idx >= 0) el.children.splice(idx, 1); child.parentElement = null; },
    remove() { if (el.parentElement) el.parentElement.removeChild(el); el.isConnected = false; },
    contains: (node) => node === el || el.children.some((c) => c.contains(node)),
    addEventListener(ev, fn) { (listeners[ev] ||= []).push(fn); },
    removeEventListener(ev, fn) { listeners[ev] = (listeners[ev] || []).filter((f) => f !== fn); },
    click() { (listeners.click || []).forEach((fn) => fn({ stopPropagation() {}, preventDefault() {} })); },
    getBoundingClientRect: () => ({ left: 1000, top: 44, right: 1152, bottom: 76, width: 152, height: 32 }),
  };
  return el;
}

const iframe = makeEl('iframe');
iframe.id = 'eprjphys_main_panel';
iframe.setAttribute('src', '/iframe/index.html');
iframe.contentWindow = { Router: { current: () => 'versions' }, document: { activeElement: { blur() {} } }, blur() {} };

const hostDoc = {
  body: {
    tagName: 'BODY',
    clientWidth: 1280,
    clientHeight: 800,
    appendChild(child) { child.parentElement = hostDoc.body; bodyChildren.push(child); return child; },
    removeChild(child) { const idx = bodyChildren.indexOf(child); if (idx >= 0) bodyChildren.splice(idx, 1); child.parentElement = null; },
  },
  documentElement: { tagName: 'HTML', clientWidth: 1280, clientHeight: 800 },
  head: { appendChild() {} },
  hidden: false,
  hasFocus: () => true,
  activeElement: iframe,
  getElementById: (id) => {
    if (id === 'eprjphys_main_panel') return iframe;
    return bodyChildren.find((c) => c.id === id) || null;
  },
  querySelector: () => null,
  querySelectorAll: (s) => (s === 'canvas' ? [pcbCanvas] : (s === 'iframe' ? [iframe] : [])),
  createElement: (tag) => makeEl(tag),
  addEventListener() {},
  removeEventListener() {},
};

const hostWin = {
  document: hostDoc,
  innerWidth: 1280,
  innerHeight: 800,
  localStorage: {
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  },
  getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1', position: 'fixed' }),
  focus() {},
  addEventListener() {},
  removeEventListener() {},
};
hostDoc.defaultView = hostWin;
hostWin.window = hostWin;
hostWin.parent = hostWin;
hostWin.top = hostWin;

const eda = {
  sys_IFrame: {
    openIFrame: async (_p, _w, _h, _id, opts) => {
      openCount += 1;
      capturedCb = opts && opts.buttonCallbackFn;
      return true;
    },
    closeIFrame: async (id) => {
      closedIds.push(id);
      return true;
    },
  },
};
hostWin.eda = eda;

const ctx = vm.createContext({
  window: hostWin,
  document: hostDoc,
  eda,
  console,
  setTimeout: (fn) => { fn(); return 1; },
  clearTimeout() {},
  URL,
});
vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

  await api.eprjphysWorkbenchReveal();
  capturedCb('minimize');
  await new Promise((r) => setTimeout(r, 0));
  const __result = {
    closedIds, openCount,
    barMounted: Boolean(hostDoc.getElementById('eprjphys-floating-restore-bar')),
    savedWs: storage.has('eprjphys_restore_ws'),
  };
  expect(__result.closedIds).toEqual([]);
  expect(__result.barMounted).toBe(false);
  expect(__result.savedWs).toBe(false);
  expect(__result.openCount).toBe(1);
});
