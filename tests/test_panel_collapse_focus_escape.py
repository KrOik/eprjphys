"""Regression tests for releasing focus and forwarding Escape when the plugin panel collapses."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DIST_INDEX_JS = REPO_ROOT / "jlc-extension" / "dist" / "index.js"
SHELL_CHROME_JS = REPO_ROOT / "jlc-extension" / "iframe" / "src" / "js" / "shell_chrome.js"


def _run_node(script: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    res = subprocess.run(
        [node, "-e", script],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if res.returncode != 0:
        raise AssertionError(
            f"Node verification failed (exit {res.returncode}):\n"
            f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        )


@pytest.mark.node
def test_host_entry_releases_focus_to_canvas_on_minimize_and_close() -> None:
    script = f"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const code = fs.readFileSync({str(DIST_INDEX_JS)!r}, 'utf8');

const storage = new Map();
let hostFocused = 0;
let canvasFocused = 0;
let minBtnBlurred = 0;
let iframeActiveBlurred = 0;
let iframeWinBlurred = 0;
let capturedOpenOpts = null;

const pcbCanvas = {{
  tagName: 'CANVAS',
  tabIndex: 0,
  hasAttribute: (name) => name === 'tabindex',
  getBoundingClientRect: () => ({{ width: 1280, height: 800 }}),
  closest: () => null,
  focus: () => {{ canvasFocused += 1; hostDoc.activeElement = pcbCanvas; }},
}};

const minBtn = {{
  tagName: 'BUTTON',
  blur: () => {{ minBtnBlurred += 1; hostDoc.activeElement = hostDoc.body; }},
}};

let iframeRect = {{ width: 1080, height: 720 }};
let iframeDisplay = 'block';

const panelIframe = {{
  id: 'eprjphys_main_panel',
  tagName: 'IFRAME',
  src: '/iframe/index.html',
  getAttribute: (name) => name === 'src' ? '/iframe/index.html' : null,
  getBoundingClientRect: () => iframeRect,
  closest: () => dialogWrapper,
  parentElement: null,
  contentWindow: {{
    document: {{
      activeElement: {{ blur: () => {{ iframeActiveBlurred += 1; }} }},
    }},
    blur: () => {{ iframeWinBlurred += 1; }},
  }},
}};

const dialogWrapper = {{
  tagName: 'DIV',
  contains: (el) => el === panelIframe || el === minBtn || el === dialogWrapper,
  getBoundingClientRect: () => iframeRect,
  parentElement: null,
}};
panelIframe.parentElement = dialogWrapper;

const hostDoc = {{
  body: {{ tagName: 'BODY' }},
  documentElement: {{ tagName: 'HTML' }},
  activeElement: minBtn,
  getElementById: (id) => (id === 'eprjphys_main_panel' ? panelIframe : null),
  querySelectorAll: (sel) => {{
    if (sel === 'canvas') return [pcbCanvas];
    if (sel === 'iframe') return [panelIframe];
    return [];
  }},
}};

const hostWin = {{
  document: hostDoc,
  localStorage: {{
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  }},
  getComputedStyle: () => ({{ display: iframeDisplay, visibility: 'visible', opacity: '1' }}),
  focus: () => {{ hostFocused += 1; }},
}};

const eda = {{
  sys_IFrame: {{
    openIFrame: async (_path, _w, _h, _id, opts) => {{
      capturedOpenOpts = opts;
      return true;
    }},
  }},
}};

const ctx = vm.createContext({{
  window: hostWin,
  document: hostDoc,
  eda,
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout: () => {{}},
  URL,
}});

vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

(async () => {{
  await api.eprjphysWorkbenchReveal();
  assert.equal(typeof capturedOpenOpts.buttonCallbackFn, 'function');
  assert.equal(
    capturedOpenOpts.minimizeStyle,
    'constricted',
    'Keep the compact EDA title bar with the native window controls',
  );

  // 1. If panel is still expanded (e.g. restore click), minimize callback must NOT steal focus.
  iframeRect = {{ width: 1080, height: 720 }};
  iframeDisplay = 'block';
  hostDoc.activeElement = minBtn;
  capturedOpenOpts.buttonCallbackFn('minimize');
  assert.equal(canvasFocused, 0, 'Expanded panel should not lose focus');

  // 2. When panel collapses (height < 80px), minimize callback releases focus to PCB canvas.
  iframeRect = {{ width: 1080, height: 36 }};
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
  const input = {{ tagName: 'INPUT', blur: () => stolen++ }};
  hostDoc.activeElement = input;
  for (const fn of pending.splice(0)) fn();
  assert.equal(stolen, 0, 'Close timers must leave the next host interaction alone');
  assert.equal(hostDoc.activeElement, input);

  await api.eprjphysWorkbenchReveal();
  storage.set('eprjphys_panel_folded', '1');
  let expanded = 0;
  panelIframe.contentWindow.EprjPhysShell = {{ markPanelExpanded: () => expanded++ }};
  eda.sys_IFrame.showIFrame = async () => true;
  await api.eprjphysWorkbenchReveal();
  assert.equal(expanded, 1, 'A reused iframe must leave folded mode');
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
    _run_node(script)


@pytest.mark.node
def test_worker_reuses_hidden_frame_without_window_or_local_storage() -> None:
    _run_node(f"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const calls = [];
let button;
const eda = {{ sys_IFrame: {{
  openIFrame: async (path, w, h, id, opts) => {{
    calls.push('open');
    button = opts.buttonCallbackFn;
    return true;
  }},
  showIFrame: async id => {{ calls.push('show'); return true; }},
}} }};
const ctx = vm.createContext({{ eda, console, URL, setTimeout, clearTimeout }});
vm.runInContext(fs.readFileSync({str(DIST_INDEX_JS)!r}, 'utf8'), ctx);
(async () => {{
  const reveal = ctx.edaEsbuildExportName.eprjphysWorkbenchReveal;
  await reveal();
  await reveal();
  button('close');
  await reveal();
  assert.deepEqual(calls, ['open', 'show', 'open']);
}})().catch(err => {{ console.error(err); process.exit(1); }});
""")


@pytest.mark.node
def test_iframe_shell_releases_focus_on_fold_and_forwards_escape_when_collapsed() -> None:
    script = f"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const entry = fs.readFileSync({str(DIST_INDEX_JS)!r}, 'utf8');
const shared = entry.split('// BEGIN shared panel focus')[1].split('// END shared panel focus')[0];
const shellCode = shared + fs.readFileSync({str(SHELL_CHROME_JS)!r}, 'utf8');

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

class FakeKeyboardEvent {{
  constructor(type, init = {{}}) {{
    this.type = type;
    this.key = init.key || '';
    this.code = init.code || '';
    this.keyCode = init.keyCode || 0;
    this.which = init.which || 0;
    this.bubbles = Boolean(init.bubbles);
    this.cancelable = Boolean(init.cancelable);
    this.composed = Boolean(init.composed);
  }}
}}

const pcbCanvas = {{
  tagName: 'CANVAS',
  tabIndex: 0,
  hasAttribute: (name) => name === 'tabindex',
  getBoundingClientRect: () => ({{ width: 1400, height: 900 }}),
  closest: () => null,
  focus: () => {{ canvasFocused += 1; parentDoc.activeElement = pcbCanvas; }},
  dispatchEvent: (ev) => {{ dispatchedHostEvents.push(ev); return true; }},
}};

let frameRect = {{ width: 1080, height: 720 }};
const frameEl = {{
  tagName: 'IFRAME',
  getBoundingClientRect: () => frameRect,
  closest: () => dialogRoot,
  parentElement: null,
  blur: () => {{ hostFrameBlurred += 1; parentDoc.activeElement = parentDoc.body; }},
}};
const dialogRoot = {{
  tagName: 'DIV',
  getBoundingClientRect: () => frameRect,
  contains: (el) => el === frameEl || el === dialogRoot,
  parentElement: null,
}};
frameEl.parentElement = dialogRoot;

const parentDoc = {{
  body: {{ tagName: 'BODY' }},
  documentElement: {{ tagName: 'HTML' }},
  activeElement: frameEl,
  querySelectorAll: (sel) => (sel === 'canvas' ? [pcbCanvas] : []),
}};

const parentWin = {{
  document: parentDoc,
  KeyboardEvent: FakeKeyboardEvent,
  getComputedStyle: () => ({{ display: 'block', visibility: 'visible', opacity: '1' }}),
  focus: () => {{ hostFocused += 1; }},
}};

const selfBtn = {{
  tagName: 'BUTTON',
  blur: () => {{ selfBtnBlurred += 1; iframeDoc.activeElement = iframeDoc.body; }},
}};

const connectBackdrop = {{
  addEventListener: () => {{}},
  classList: {{
    _open: false,
    contains: (c) => c === 'open' && connectBackdrop.classList._open,
    remove: (c) => {{
      if (c === 'open') {{
        connectBackdrop.classList._open = false;
        connectDrawerClosed = true;
      }}
    }},
  }},
}};

const settingsBackdrop = {{
  addEventListener: () => {{}},
  classList: {{
    _open: false,
    contains: (c) => c === 'open' && settingsBackdrop.classList._open,
    remove: (c) => {{
      if (c === 'open') {{
        settingsBackdrop.classList._open = false;
        settingsDrawerClosed = true;
      }}
    }},
  }},
}};
let settingsDrawerClosed = false;

const elements = new Map([
  ['edsConnectBackdrop', connectBackdrop],
  ['edsSettingsBackdrop', settingsBackdrop],
  ['edsApp', {{ dataset: {{}}, style: {{}}, addEventListener: () => {{}} }}],
  ['edsMainCol', {{ addEventListener: () => {{}} }}],
  ['btnClearVault', {{ addEventListener: () => {{}} }}],
]);

const iframeDoc = {{
  hidden: false,
  body: {{ tagName: 'BODY' }},
  activeElement: selfBtn,
  addEventListener: (type, fn, capture) =>
    docListeners.push({{ type, fn, capture: Boolean(capture) }}),
}};

const iframeWin = {{
  parent: parentWin,
  frameElement: frameEl,
  innerWidth: 1080,
  innerHeight: 720,
  localStorage: {{
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  }},
  blur: () => {{ iframeWinBlurred += 1; }},
  addEventListener: (type, fn) => winListeners.push({{ type, fn }}),
  EprjPhysShell: {{}},
}};

const ctx = vm.createContext({{
  window: iframeWin,
  document: iframeDoc,
  localStorage: iframeWin.localStorage,
  KeyboardEvent: FakeKeyboardEvent,
  $: (id) => elements.get(id) || null,
  hasEda: () => true,
  eda: {{
    sys_IFrame: {{
      hideIFrame: async () => {{ hideCalls += 1; return true; }},
    }},
    sys_Message: {{
      showToastMessage: () => {{}},
    }},
  }},
  Bus: {{ on: () => {{}} }},
  Router: {{ updateToolbar: () => {{}}, updateBadges: () => {{}}, renderInspector: () => {{}} }},
  AppStore: {{ get: () => ({{ project: {{}}, board: {{}} }}) }},
  state: {{ vcs: {{}} }},
  WS_ORDER: [],
  scheduleHeatmapRender: () => {{}},
  syncWatermarkSettingsUi: () => {{}},
  setupMaskedPathControl: () => {{}},
  setPathEditUnlocked: () => {{}},
  closeConnectDrawer: () => {{ connectBackdrop.classList.remove('open'); }},
  showBanner: () => {{}},
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout: () => {{}},
  requestAnimationFrame: (fn) => {{ fn(); return 1; }},
  console,
}});

vm.runInContext(shellCode + '\\nbindShellChrome();', ctx);

function fireDocKeydown(key) {{
  let prevented = false;
  let stopped = false;
  const ev = {{
    key,
    code: key,
    altKey: false,
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    preventDefault: () => {{ prevented = true; }},
    stopPropagation: () => {{ stopped = true; }},
  }};
  for (const l of docListeners.filter((x) => x.type === 'keydown' && x.capture)) {{
    l.fn(ev);
    if (stopped) return {{ prevented, stopped }};
  }}
  for (const l of docListeners.filter((x) => x.type === 'keydown' && !x.capture)) {{
    l.fn(ev);
  }}
  return {{ prevented, stopped }};
}}

(async () => {{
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
  for (const l of winListeners.filter((x) => x.type === 'focus')) l.fn({{ type: 'focus' }});
  assert.equal(canvasFocused, beforeShow, 'Revealing the panel must not steal its first click');
  assert.equal(storage.has('eprjphys_panel_folded'), false);
  assert.equal(shell.isPanelCollapsed(), false);
  // Native resize collapse releases focus again.
  const prevFocus = canvasFocused;
  iframeWin.innerHeight = 0;
  frameRect = {{ width: 220, height: 0 }};
  parentDoc.activeElement = frameEl;
  for (const l of winListeners.filter((x) => x.type === 'resize')) l.fn();
  assert.equal(shell.isPanelCollapsed(), true);
  assert.ok(canvasFocused > prevFocus);
  assert.equal(parentDoc.activeElement, pcbCanvas);

  let stolen = 0;
  const input = {{ tagName: 'INPUT', blur: () => stolen++ }};
  parentDoc.activeElement = input;
  for (const l of winListeners.filter((x) => x.type === 'pagehide')) l.fn();
  assert.equal(stolen, 0);
  assert.equal(parentDoc.activeElement, input);
  assert.equal(dispatchedHostEvents.length, 2, 'No automatic Escape on teardown');

  iframeWin.innerHeight = 720;
  frameRect = {{ width: 1080, height: 720 }};
  shell.markPanelExpanded();
  parentDoc.activeElement = frameEl;
  iframeDoc.activeElement = selfBtn;
  iframeDoc.hidden = true;
  const beforeBackground = canvasFocused;
  for (const l of docListeners.filter((x) => x.type === 'visibilitychange')) l.fn();
  assert.equal(canvasFocused, beforeBackground, 'Switching apps must preserve panel focus');
  iframeDoc.hidden = false;
  const calls = [];
  for (const name of ['hideIFrame', 'closeIFrame']) {{
    ctx.eda.sys_IFrame[name] = async (id) => {{ calls.push([name, id]); return false; }};
  }}
  const beforeFailure = selfBtnBlurred;
  assert.equal(await shell.foldWorkbenchToPcb(), false);
  assert.deepEqual(calls, [
    ['hideIFrame', 'eprjphys_main_panel'],
    ['closeIFrame', 'eprjphys_main_panel'],
  ]);
  assert.equal(selfBtnBlurred, beforeFailure, 'Failed hide must leave the focused input alone');
  let resolveHide;
  ctx.eda.sys_IFrame.hideIFrame = () => new Promise(resolve => {{ resolveHide = resolve; }});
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
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
    _run_node(script)


@pytest.mark.node
def test_collapsed_bar_geometry_width_and_button_centered_clamping() -> None:
    script = f"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const code = fs.readFileSync({str(DIST_INDEX_JS)!r}, 'utf8');
const ctx = vm.createContext({{ console, URL, setTimeout, clearTimeout }});
vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

// 1. Compact width derived from measured header slots (tightly fits name + 3 buttons).
const normalW = api.computeCollapsedBarWidth({{ titleWidth: 62, controlsWidth: 92 }});
assert.equal(normalW, 178);
assert.ok(normalW >= 144 && normalW <= 184);

const minClampedW = api.computeCollapsedBarWidth({{ titleWidth: 20, controlsWidth: 40 }});
assert.equal(minClampedW, 144);

const maxClampedW = api.computeCollapsedBarWidth({{ titleWidth: 320, controlsWidth: 100 }});
assert.equal(maxClampedW, 256);

const fallbackW = api.computeCollapsedBarWidth({{}});
assert.equal(fallbackW, 160);

// 2. Centered directly on the collapse button's center when inside viewport.
const centered = api.computeCollapsedBarRect({{
  width: 194,
  height: 36,
  buttonRect: {{ left: 1384, top: 184, width: 28, height: 28 }},
  viewportWidth: 1920,
  viewportHeight: 1080,
}});
assert.equal(centered.width, 194);
assert.equal(centered.height, 36);
assert.equal(centered.left + centered.width / 2, 1398);
assert.equal(centered.top + centered.height / 2, 198);

// 3. Right-edge viewport clamping prevents off-screen clipping.
const rightEdge = api.computeCollapsedBarRect({{
  width: 220,
  height: 36,
  buttonRect: {{ left: 1240, top: 24, width: 28, height: 28 }},
  viewportWidth: 1280,
  viewportHeight: 800,
}});
assert.equal(rightEdge.left, 1280 - 220 - 8);
assert.ok(rightEdge.left + rightEdge.width <= 1280 - 8);

// 4. Left-edge and top-edge clamping.
const topLeft = api.computeCollapsedBarRect({{
  width: 220,
  height: 36,
  buttonRect: {{ left: 12, top: 2, width: 24, height: 24 }},
  viewportWidth: 1280,
  viewportHeight: 800,
}});
assert.equal(topLeft.left, 8);
assert.equal(topLeft.top, 8);

// 5. Bottom-edge clamping.
const bottomEdge = api.computeCollapsedBarRect({{
  width: 220,
  height: 36,
  buttonRect: {{ left: 600, top: 778, width: 28, height: 28 }},
  viewportWidth: 1280,
  viewportHeight: 800,
}});
assert.equal(bottomEdge.top, 800 - 36 - 8);

// 6. Very narrow viewport clamps width cleanly inside margins.
const narrow = api.computeCollapsedBarRect({{
  width: 220,
  height: 36,
  buttonRect: {{ left: 90, top: 40, width: 24, height: 24 }},
  viewportWidth: 200,
  viewportHeight: 400,
}});
assert.equal(narrow.width, 184);
assert.equal(narrow.left, 8);
"""
    _run_node(script)


@pytest.mark.node
def test_host_panel_collapse_compact_bar_centers_on_button_and_restores_on_expand() -> None:
    script = f"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const code = fs.readFileSync({str(DIST_INDEX_JS)!r}, 'utf8');

function makeAttrs() {{
  const map = new Map();
  return {{
    _attrs: map,
    setAttribute(k, v) {{ map.set(k, String(v)); }},
    getAttribute(k) {{ return map.has(k) ? map.get(k) : null; }},
    removeAttribute(k) {{ map.delete(k); }},
  }};
}}

let capturedOpenOpts = null;
let iframeRect = {{ left: 420, top: 216, width: 1080, height: 684 }};
let dialogRect = {{ left: 420, top: 180, right: 1500, bottom: 900, width: 1080, height: 720 }};
let headerRect = {{ left: 420, top: 180, right: 1500, bottom: 216, width: 1080, height: 36 }};
const minBtnRect = {{ left: 1384, top: 184, right: 1412, bottom: 212, width: 28, height: 28 }};
const maxBtnRect = {{ left: 1416, top: 184, right: 1444, bottom: 212, width: 28, height: 28 }};
const closeBtnRect = {{ left: 1448, top: 184, right: 1476, bottom: 212, width: 28, height: 28 }};

const headerListeners = [];
const headChildren = [];

const minBtn = Object.assign(makeAttrs(), {{
  tagName: 'BUTTON',
  className: 'eda-btn-minimize',
  title: '收起',
  getBoundingClientRect: () => minBtnRect,
  closest: () => minBtn,
  blur: () => {{}},
}});
const maxBtn = Object.assign(makeAttrs(), {{
  tagName: 'BUTTON',
  className: 'eda-btn-maximize',
  title: '最大化',
  getBoundingClientRect: () => maxBtnRect,
  closest: () => maxBtn,
}});
const closeBtn = Object.assign(makeAttrs(), {{
  tagName: 'BUTTON',
  className: 'eda-btn-close',
  title: '关闭',
  getBoundingClientRect: () => closeBtnRect,
  closest: () => closeBtn,
}});

const controlsEl = Object.assign(makeAttrs(), {{
  tagName: 'DIV',
  className: 'eda-dialog-actions',
  textContent: '',
  children: [minBtn, maxBtn, closeBtn],
  contains: (el) => el === controlsEl || el === minBtn || el === maxBtn || el === closeBtn,
  getBoundingClientRect: () => ({{ left: 1384, top: 184, width: 92, height: 28 }}),
}});

const titleEl = Object.assign(makeAttrs(), {{
  tagName: 'SPAN',
  className: 'eda-dialog-title',
  textContent: 'EprjPhys',
  firstChild: {{ nodeType: 3, textContent: 'EprjPhys' }},
  contains: (el) => el === titleEl,
  getBoundingClientRect: () => ({{ left: 432, top: 188, width: 920, height: 20 }}),
}});

const headerEl = Object.assign(makeAttrs(), {{
  tagName: 'DIV',
  className: 'eda-dialog-header',
  children: [titleEl, controlsEl],
  contains: (el) =>
    el === headerEl || el === titleEl || controlsEl.contains(el),
  querySelectorAll: (sel) => (sel.includes('button') ? [minBtn, maxBtn, closeBtn] : []),
  getBoundingClientRect: () => headerRect,
  addEventListener: (type, fn, capture) => headerListeners.push({{ type, fn, capture }}),
  removeEventListener: () => {{}},
}});

const panelIframe = Object.assign(makeAttrs(), {{
  id: 'eprjphys_main_panel',
  tagName: 'IFRAME',
  src: '/iframe/index.html',
  getBoundingClientRect: () => iframeRect,
  closest: () => dialogEl,
  parentElement: null,
  contentWindow: {{ document: {{ activeElement: null }}, blur: () => {{}} }},
}});

const dialogEl = Object.assign(makeAttrs(), {{
  tagName: 'DIV',
  className: 'eda-dialog',
  style: {{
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
  }},
  children: [headerEl, panelIframe],
  contains: (el) => el === dialogEl || el === panelIframe || headerEl.contains(el),
  querySelectorAll: (sel) => (sel.includes('header') ? [headerEl] : []),
  getBoundingClientRect: () => dialogRect,
  parentElement: null,
}});
panelIframe.parentElement = dialogEl;

const hostDoc = {{
  body: {{ tagName: 'BODY' }},
  documentElement: {{ tagName: 'HTML', clientWidth: 1920, clientHeight: 1080 }},
  head: {{
    appendChild: (el) => headChildren.push(el),
  }},
  activeElement: minBtn,
  createElement: (tag) => ({{ tagName: tag.toUpperCase(), id: '', textContent: '' }}),
  createRange: () => ({{
    selectNodeContents: () => {{}},
    getBoundingClientRect: () => ({{ left: 432, top: 188, width: 62, height: 20 }}),
  }}),
  getElementById: (id) => {{
    if (id === 'eprjphys_main_panel') return panelIframe;
    return headChildren.find((c) => c.id === id) || null;
  }},
  querySelectorAll: (sel) => (sel === 'iframe' ? [panelIframe] : []),
}};

const hostWin = {{
  document: hostDoc,
  innerWidth: 1920,
  innerHeight: 1080,
  localStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
  getComputedStyle: () => ({{
    position: 'fixed', display: 'block', visibility: 'visible', opacity: '1',
  }}),
  addEventListener: () => {{}},
  removeEventListener: () => {{}},
  focus: () => {{}},
}};

const eda = {{
  sys_IFrame: {{
    openIFrame: async (_p, _w, _h, _id, opts) => {{
      capturedOpenOpts = opts;
      return true;
    }},
  }},
}};

const ctx = vm.createContext({{
  window: hostWin,
  document: hostDoc,
  eda,
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout: () => {{}},
  URL,
}});
vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

(async () => {{
  await api.eprjphysWorkbenchReveal();

  // Simulate user pointerdown on minimize button before host collapses iframe.
  const pd = headerListeners.find((l) => l.type === 'pointerdown');
  assert.ok(pd, 'Header pointerdown tracker should be attached');
  pd.fn({{ target: minBtn }});

  // Host collapses iframe to 0px height and calls minimize callback.
  iframeRect = {{ left: 420, top: 216, width: 1080, height: 0 }};
  dialogRect = {{ left: 420, top: 180, right: 1500, bottom: 216, width: 1080, height: 36 }};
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
  iframeRect = {{ left: 420, top: 216, width: 1080, height: 684 }};
  dialogRect = {{ left: 420, top: 180, right: 1500, bottom: 900, width: 1080, height: 720 }};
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
  iframeRect = {{ left: 420, top: 216, width: 1080, height: 0 }};
  dialogRect = {{ left: 420, top: 180, right: 1500, bottom: 216, width: 1080, height: 36 }};
  capturedOpenOpts.buttonCallbackFn('minimize');
  assert.equal(dialogEl.getAttribute('data-eprjphys-collapsed'), '1');
  capturedOpenOpts.buttonCallbackFn('maximize');
  assert.equal(dialogEl.getAttribute('data-eprjphys-collapsed'), null);
  assert.equal(dialogEl.style.width, '1080px');
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
    _run_node(script)


_REAL_BROWSER_COLLAPSE_PROBE = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require(process.env.PW_MODULE);

const distCode = fs.readFileSync(process.argv[2], 'utf8');

async function verifyLayout(page, layoutKind) {
  const html = layoutKind === 'abs-controls'
    ? `<!doctype html><html><head><style>
        body { margin: 0; font-family: system-ui, sans-serif; }
        .eda-dialog {
          position: fixed; left: 100px; top: 80px; width: 1080px; height: 720px;
          border: 1px solid #444; background: #222; color: #eee;
          display: flex; flex-direction: column;
        }
        .eda-dialog-header {
          position: relative; height: 36px; line-height: 36px;
          background: #2c2c2c; border-bottom: 1px solid #444;
        }
        .eda-dialog-title {
          display: block; width: 100%; text-align: center; font-size: 13px; font-weight: 600;
        }
        .eda-dialog-actions {
          position: absolute; right: 8px; top: 4px; display: flex; gap: 4px;
        }
        .eda-dialog-actions button {
          width: 28px; height: 28px; border: none; border-radius: 4px;
          background: transparent; color: #eee; cursor: pointer;
        }
        .eda-dialog-actions button:hover { background: rgba(255,255,255,0.18); }
        .eda-dialog-body { flex: 1; }
        .eda-dialog-body iframe { width: 100%; height: 100%; border: 0; display: block; }
        .eda-dialog.host-collapsed { height: 36px; }
        .eda-dialog.host-collapsed .eda-dialog-body { display: none; }
      </style></head><body>
        <div class="eda-dialog" id="dlg">
          <div class="eda-dialog-header">
            <span class="eda-dialog-title" id="title">EprjPhys</span>
            <div class="eda-dialog-actions">
              <button type="button" id="btnMin" class="btn-min" title="收起">_</button>
              <button type="button" id="btnMax" class="btn-max" title="最大化">□</button>
              <button type="button" id="btnClose" class="btn-close" title="关闭">×</button>
            </div>
          </div>
          <div class="eda-dialog-body">
            <iframe id="eprjphys_main_panel" src="about:blank"></iframe>
          </div>
        </div>
      </body></html>`
    : `<!doctype html><html><head><style>
        body { margin: 0; font-family: system-ui, sans-serif; }
        .eda-dialog {
          position: fixed; left: 100px; top: 80px; width: 1080px; height: 720px;
          border: 1px solid #444; background: #222; color: #eee;
          display: flex; flex-direction: column;
        }
        .eda-dialog-header {
          display: flex; align-items: center; height: 36px; padding: 0 8px;
          background: #2c2c2c; border-bottom: 1px solid #444;
        }
        .eda-dialog-title { flex: 1; font-size: 13px; font-weight: 600; }
        .eda-dialog-header button {
          width: 28px; height: 28px; border: none; border-radius: 4px;
          background: transparent; color: #eee; cursor: pointer;
        }
        .eda-dialog-header button:hover { background: rgba(255,255,255,0.18); }
        .eda-dialog-body { flex: 1; }
        .eda-dialog-body iframe { width: 100%; height: 100%; border: 0; display: block; }
        .eda-dialog.host-collapsed { height: 36px; }
        .eda-dialog.host-collapsed .eda-dialog-body { display: none; }
      </style></head><body>
        <div class="eda-dialog" id="dlg">
          <div class="eda-dialog-header">
            <span class="eda-dialog-title" id="title">EprjPhys</span>
            <button type="button" id="btnMin" class="btn-min" title="收起">_</button>
            <button type="button" id="btnMax" class="btn-max" title="最大化">□</button>
            <button type="button" id="btnClose" class="btn-close" title="关闭">×</button>
          </div>
          <div class="eda-dialog-body">
            <iframe id="eprjphys_main_panel" src="about:blank"></iframe>
          </div>
        </div>
      </body></html>`;

  await page.setContent(html);
  if (layoutKind === 'scaled-container') {
    await page.evaluate(() => {
      const parent = document.createElement('div');
      parent.style.cssText = 'position:absolute;top:20px;left:10px;border:5px solid;' +
        'width:1600px;height:960px;transform:scale(.85);transform-origin:0 0;' +
        'overflow:auto;pointer-events:none';
      document.body.appendChild(parent);
      const dialog = document.getElementById('dlg');
      dialog.style.cssText = 'position:absolute;pointer-events:auto';
      parent.appendChild(dialog);
      const spacer = document.createElement('div');
      spacer.style.cssText = 'width:1900px;height:1100px';
      parent.appendChild(spacer);
      parent.scrollTo(25, 10);
    });
  }
  const native = layoutKind.startsWith('eda-native');
  if (native) {
    await page.evaluate(() => {
      const dialog = document.getElementById('dlg');
      const header = dialog.firstElementChild;
      const body = header.nextElementSibling;
      const box = document.createElement('div');
      box.id = 'eprjphys_main_panel_dialog_box';
      box.style.cssText = 'position:fixed;left:100px;top:80px';
      dialog.replaceWith(box);
      box.appendChild(dialog);
      dialog.id = 'inner';
      dialog.style.cssText = 'position:relative;left:0;top:0;width:1080px;height:720px;' +
        'box-sizing:border-box';
      header.dataset.dialogTagitem = 'lc_modal_dialog__header';
      header.style.justifyContent = 'space-between';
      body.dataset.dialogTagitem = 'lc_modal_dialog__body';
      header.innerHTML = '<div><span id="title" class="dialog-title">EprjPhys</span></div>' +
        '<div style="display:flex"><i id="btnMin" data-test="fold-up"></i>' +
        '<i id="btnMax"></i><div id="btnClose" data-test="close"></div></div>';
      for (const b of header.lastElementChild.children) b.style.cssText = 'width:34px;height:26px';
      document.querySelector('iframe').id = '';
    });
    if (layoutKind === 'eda-native-centered') {
      // Before the first native drag, layout (not inline left/top) centers the box.
      await page.evaluate(() => {
        const box = document.getElementById('eprjphys_main_panel_dialog_box');
        const center = document.createElement('div');
        center.style.cssText = 'position:fixed;inset:0;display:grid;place-items:center;' +
          'pointer-events:none';
        box.replaceWith(center);
        center.appendChild(box);
        box.style.cssText = 'position:static;pointer-events:auto';
      });
    }
    if (layoutKind === 'eda-native-anchor') {
      // The positioning box can be just an anchor, with its visible child
      // outside the box. A clip on the box makes every control unreachable.
      await page.addStyleTag({content: `
        #eprjphys_main_panel_dialog_box:has([data-test="fold-down"]) {height:1px;width:180px}
        #eprjphys_main_panel_dialog_box.zero:has([data-test="fold-down"]) {height:0}
        #inner:has([data-test="fold-down"]) {position:absolute !important}
      `});
    }
    if (layoutKind === 'eda-native-shadow') {
      await page.evaluate(() => {
        const inner = document.getElementById('inner');
        const wrap = document.createElement('div');
        wrap.style.cssText = 'min-width:275px;border-radius:6px;box-shadow:0 0 14px black';
        inner.parentElement.style.width = '1080px';
        inner.replaceWith(wrap);
        wrap.append(inner);
        inner.style.maxWidth = '195px';
        const header = inner.firstElementChild;
        const close = document.getElementById('btnClose');
        header.append(close); // Some headers keep close separate from fold/max.
        close.style.cssText = 'position:absolute;left:224px;width:40px;height:26px;display:none';
        close.textContent = '×';
        close.onclick = () => window.closeClicks = (window.closeClicks || 0) + 1;
      });
    }
  }
  if (layoutKind === 'iframe-only' || native) {
    const path = require('node:path');
    const built = fs.readFileSync(path.resolve(process.argv[2], '../../iframe/index.html'), 'utf8');
    const fallback = built.slice(
      built.indexOf('// Same-origin fallback'),
      built.indexOf('// End same-origin fallback'),
    );
    await page.addStyleTag({
      content: '.eda-dialog-header button { width: 41px; } #title { font-size: 16px; }',
    });
    await page.evaluate((src) => {
      const frame = document.querySelector('iframe');
      frame.setAttribute('data-eprjphys-panel-id', 'eprjphys_main_panel');
      frame.contentWindow.eval(src);
      window.__capturedCb = () => {};
    }, fallback);
  } else await page.evaluate((src) => {
    window.__capturedCb = null;
    window.eda = {
      sys_IFrame: {
        openIFrame: async (_p, _w, _h, _id, opts) => {
          window.__capturedCb = opts.buttonCallbackFn;
          return true;
        },
      },
    };
    (0, eval)(src);
    return window.edaEsbuildExportName.eprjphysWorkbenchReveal();
  }, distCode);

  // Mount/reload can transiently hide the iframe while the host is measuring it.
  // Never let the compact width become the host's initial expanded width.
  await page.evaluate(async () => {
    const frame = document.querySelector('iframe');
    const body = frame.parentElement;
    const dialog = document.getElementById('inner') || document.getElementById('dlg');
    const width = dialog.getBoundingClientRect().width;
    body.style.display = 'none';
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    if (
      document.querySelector('[data-eprjphys-collapsed]')
      || dialog.getBoundingClientRect().width !== width
    )
      throw Error('mount applied compact geometry before any fold action');
    body.style.display = '';
  });
  // Deliberately click off center to distinguish the pointer from the button center.
  const preBtn = await page.evaluate(() => {
    const r = document.getElementById('btnMin').getBoundingClientRect();
    return { cx: r.left + 6, cy: r.top + 9 };
  });

  // Wire host minimize button click to toggle collapsed class + invoke extension callback.
  await page.evaluate(() => {
    document.getElementById('btnMin').addEventListener('click', () => {
      const box = document.getElementById('eprjphys_main_panel_dialog_box');
      if (box) {
        const inner = document.getElementById('inner');
        const body = inner.lastElementChild;
        const fold = body.style.display !== 'none';
        if (!fold) {
          // Synchronous host layout code must see the normal window constraints.
          if (getComputedStyle(box).maxWidth !== 'none' || box.style.width === '189px')
            throw Error('compact constraints leaked into native restore handler');
        }
        document.getElementById('btnMin').dataset.test = fold ? 'fold-down' : 'fold-up';
        body.style.display = fold ? 'none' : 'block';
        inner.style.height = fold ? 'auto' : '720px';
        const width = fold ? document.getElementById('title').offsetWidth + 82 : 1080;
        box.style.left = (
          parseFloat(box.style.left) + parseFloat(inner.style.width) - width
        ) + 'px';
        inner.style.width = width + 'px';
      } else document.getElementById('dlg').classList.toggle('host-collapsed');
      window.__capturedCb('minimize');
    });
  });

  await page.evaluate(() => {
    const hidden = document.createElement('canvas');
    hidden.tabIndex = 0;
    hidden.style.cssText = 'position:fixed;width:1400px;height:890px;opacity:0;pointer-events:none';
    const pcb = document.createElement('canvas');
    pcb.id = 'pcb';
    pcb.style.cssText = 'position:fixed;left:0;bottom:0;width:600px;height:300px';
    document.body.prepend(hidden, pcb);
    const frame = document.querySelector('iframe');
    const input = frame.contentDocument.createElement('input');
    frame.contentDocument.body.appendChild(input);
    input.focus();
  });
  await page.mouse.click(preBtn.cx, preBtn.cy);
  await page.waitForTimeout(100);
  if (native) {
    assert.ok(await page.evaluate(() => {
      const style = document.getElementById('eprjphys_main_panel_dialog_box').style;
      return (!style.width || style.width === '1080px') && !style.maxWidth && !style.minWidth;
    }), 'compact layout overwrote persistent host dimensions');
  }
  assert.equal(
    await page.evaluate(() => document.activeElement.id),
    'pcb',
    layoutKind + ' fold focus',
  );
  const checkHits = async () => {
    const missed = await page.evaluate(() => (
      ['title', 'btnMin', 'btnMax', 'btnClose'].filter(id => {
        const node = document.getElementById(id);
        const r = node.getBoundingClientRect();
        return !node.contains(
          document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2),
        );
      })
    ));
    assert.deepEqual(missed, [], layoutKind + ' unreachable elements: ' + missed);
  };
  await checkHits();
  await page.hover('#btnMin');
  if (layoutKind === 'eda-native-shadow') {
    const box = await page.locator('#eprjphys_main_panel_dialog_box').boundingBox();
    const pixels = await page.screenshot({ clip: { x: Math.ceil(box.x + box.width) + 1,
      y: Math.floor(box.y) - 10, width: 100, height: 60 } });
    const clean = await page.evaluate(async png => {
      const img = new Image();
      img.src = 'data:image/png;base64,' + png;
      await img.decode();
      const ctx = document.createElement('canvas').getContext('2d');
      ctx.drawImage(img, 0, 0);
      return ctx.getImageData(0, 0, img.width, img.height).data.every(v => v === 255);
    }, pixels.toString('base64'));
    assert.ok(clean, 'native window painted beyond the right edge of the collapsed bar');
    const originalWidth = box.width;
    await page.evaluate(() => {
      window.lateClose = document.getElementById('btnClose');
      window.lateClose.remove();
    });
    await page.evaluate(
      () => document.querySelector('[data-eprjphys-collapse-header]').append(window.lateClose),
    );
    assert.equal(
      (await page.locator('#eprjphys_main_panel_dialog_box').boundingBox()).width,
      originalWidth,
    );
    await page.click('#btnClose', { timeout: 2000 });
    assert.equal(await page.evaluate(() => window.closeClicks), 1);
    await page.hover('#btnMin');
  }

  const collapsedMetrics = await page.evaluate(() => {
    const dlg = (
      document.getElementById('dlg')
      || document.getElementById('eprjphys_main_panel_dialog_box')
    );
    const title = document.getElementById('title');
    const btnMin = document.getElementById('btnMin');
    const dlgRect = (document.getElementById('inner') || dlg).getBoundingClientRect();
    const range = document.createRange();
    range.selectNodeContents(title);
    const textRect = range.getBoundingClientRect();
    const btnRect = btnMin.getBoundingClientRect();
    const btnHovered = btnMin.matches(':hover');
    if (
      title.textContent !== 'EprjPhys'
      || textRect.left < dlgRect.left
      || title.scrollWidth > title.clientWidth
    )
      throw Error('Clipped EprjPhys title');
    let right = textRect.right;
    for (const id of ['btnMin', 'btnMax', 'btnClose']) {
      const box = document.getElementById(id).getBoundingClientRect();
      if (!box.width || box.left < right || box.right > dlgRect.right)
        throw Error('Misplaced control ' + id);
      right = box.right;
    }
    return {
      dlgRect: {
        left: dlgRect.left,
        top: dlgRect.top,
        width: dlgRect.width,
        height: dlgRect.height,
      },
      textRect: { left: textRect.left, right: textRect.right, width: textRect.width },
      btnRect: { left: btnRect.left, right: btnRect.right, width: btnRect.width },
      btnHovered,
    };
  });

  const checkCenter = async (x, y) => {
    const box = await page.locator('#dlg, #inner').boundingBox();
    if (Math.abs(box.x + box.width / 2 - x) > 2 || Math.abs(box.y + box.height / 2 - y) > 2)
      throw Error(JSON.stringify({ box, x, y }));
  };
  if (layoutKind === 'eda-native-centered') {
    // No viewport resize, expanded drag or second fold to prime positioning.
    await checkCenter(preBtn.cx, preBtn.cy);
    const title = await page.locator('#title').boundingBox();
    await page.mouse.move(title.x + 8, title.y + 8);
    await page.mouse.down();
    await page.mouse.move(title.x - 82, title.y + 48, { steps: 3 });
    await page.mouse.up();
    await checkCenter(preBtn.cx - 90, preBtn.cy + 40);
    await page.click('#btnMin');
    await page.waitForSelector('[data-eprjphys-collapsed]', { state: 'detached' });
    assert.equal(await page.locator('[data-eprjphys-floating]').count(), 0);
    await page.mouse.click(preBtn.cx, preBtn.cy);
    await page.waitForSelector('[data-eprjphys-collapsed]');
  }
  await page.setViewportSize({ width: 740, height: 600 });
  await page.waitForFunction(
    () => document.querySelector('#dlg, #eprjphys_main_panel_dialog_box')
      .getBoundingClientRect().right <= 740,
  );
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.evaluate(() => {
    const target = document.querySelector('#dlg, #eprjphys_main_panel_dialog_box');
    target.style.left = '0px';
    target.style.width = '1080px';
  });
  await checkCenter(preBtn.cx, preBtn.cy);
  await page.evaluate(() => {
    const pcb = document.getElementById('pcb');
    window.nativeDrags = window.boardClicks = 0;
    window.titleClicks = 0;
    pcb.onclick = () => window.boardClicks++;
    const header = document.querySelector('[data-eprjphys-collapse-header]');
    header.tabIndex = 0;
    header.addEventListener('click', e => {
      if (e.target === header || e.target.closest('#title')) window.titleClicks++;
    });
    for (const type of ['pointerdown', 'mousedown']) {
      header.addEventListener(type, e => {
        if (e.target.closest('#title')) window.nativeDrags++;
      });
    }
  });
  // Slight hand movement on a click must not move the bar or swallow the click.
  const title = await page.locator('#title').boundingBox();
  await page.mouse.move(title.x + 5, title.y + 10);
  await page.mouse.down();
  await page.mouse.move(title.x + 7, title.y + 11);
  await page.mouse.up();
  assert.equal(await page.evaluate(() => window.titleClicks), 1);
  await checkCenter(preBtn.cx, preBtn.cy);
  for (const interrupt of ['blur', 'pointercancel', 'lostpointercapture', null]) {
    if (interrupt !== 'blur') {
      await page.click('#btnMin');
      await page.waitForSelector('[data-eprjphys-collapsed]', { state: 'detached' });
      if (layoutKind === 'eda-native-anchor') {
        await page.evaluate(
          () => document.getElementById('eprjphys_main_panel_dialog_box').classList.add('zero'),
        );
      }
      await page.mouse.click(preBtn.cx, preBtn.cy);
      await page.waitForSelector('[data-eprjphys-collapsed] [data-eprjphys-collapse-header]');
    }
    await page.focus('[data-eprjphys-collapse-header]');
    const titleBox = await page.locator('#title').boundingBox();
    await page.mouse.move(titleBox.x + 10, titleBox.y + 10);
    await page.mouse.down();
    await page.mouse.move(titleBox.x - 110, titleBox.y + 70, { steps: 4 });
    if (interrupt) {
      await page.evaluate(type => {
        const header = document.querySelector('[data-eprjphys-collapse-header]');
        if (!header.hasPointerCapture(1)) throw Error('missing mouse capture');
        if (type === 'blur') window.dispatchEvent(new Event(type));
        else if (type === 'lostpointercapture') header.releasePointerCapture(1);
        else header.dispatchEvent(new PointerEvent(type, { pointerId: 1, bubbles: true }));
      }, interrupt);
      await page.mouse.move(300, 700);
    }
    await page.mouse.up();
    await checkCenter(preBtn.cx - 120, preBtn.cy + 60);
    await checkHits();
    if (!interrupt && !await page.evaluate(() => document.activeElement.id === 'pcb'))
      throw Error('drag retained focus');
    await page.mouse.click(300, 700);
    await checkCenter(preBtn.cx - 120, preBtn.cy + 60);
  }
  if (!await page.evaluate(() => window.nativeDrags === 0 && window.boardClicks === 4))
    throw Error('native drag conflict or PCB clicks blocked');
  assert.equal(await page.evaluate(() => window.titleClicks), 1, 'drag generated a title click');
  // Host frameworks may replace controls in-place when switching icons.
  await page.evaluate(() => {
    const btn = document.getElementById('btnMax');
    const next = btn.cloneNode(true);
    next.onclick = () => window.maxClicks = (window.maxClicks || 0) + 1;
    btn.replaceWith(next);
  });
  await page.click('#btnMax');
  assert.equal(await page.evaluate(() => window.maxClicks), 1, 'rebuilt control started a drag');
  if (layoutKind === 'eda-native') {
    // The host may remount the title bar while retaining the button nodes.
    await page.evaluate(() => {
      const header = document.querySelector('[data-eprjphys-collapse-header]');
      const replacement = header.cloneNode(false);
      replacement.append(...header.children);
      header.replaceWith(replacement);
    });
    const title = await page.locator('#title').boundingBox();
    await page.mouse.move(title.x + 10, title.y + 10);
    await page.mouse.down();
    await page.mouse.move(title.x - 20, title.y + 40);
    await page.mouse.up();
    await checkCenter(preBtn.cx - 150, preBtn.cy + 90);
  }

  // Expand back by clicking the expand button.
  if (layoutKind === 'scaled-container') {
    await page.evaluate(() => window.edaEsbuildExportName.eprjphysWorkbenchReveal());
  } else await page.click('#btnMin');
  await page.waitForTimeout(100);

  const expandedMetrics = await page.evaluate(() => {
    const dlg = (
      document.getElementById('dlg')
      || document.getElementById('eprjphys_main_panel_dialog_box')
    );
    const r = dlg.getBoundingClientRect();
    return {
      left: r.left,
      top: r.top,
      width: r.width,
      height: r.height,
      collapsedAttr: dlg.getAttribute('data-eprjphys-collapsed'),
    };
  });

  if (layoutKind === 'eda-native-shadow') {
    assert.ok(await page.evaluate(() => {
      const inner = document.getElementById('inner');
      return getComputedStyle(inner.parentElement).boxShadow !== 'none' &&
        getComputedStyle(inner).maxWidth === '195px' &&
        getComputedStyle(document.getElementById('btnClose')).display === 'none';
    }), 'expanded host styles not restored');
  }
  if (layoutKind === 'eda-native') {
    await page.click('#btnMin');
    await page.waitForSelector('[data-eprjphys-collapsed]');
    await page.evaluate(() => {
      const box = document.getElementById('eprjphys_main_panel_dialog_box');
      const inner = box.firstElementChild;
      inner.dataset.maximized = 'true';
      inner.lastElementChild.style.display = 'block';
      inner.style.cssText = 'position:relative;left:0;top:0;width:100vw;height:100vh';
      box.style.left = '0px';
      box.style.top = '0px';
    });
    await page.waitForSelector('[data-eprjphys-collapsed]', { state: 'detached' });
    const box = await page.locator('#eprjphys_main_panel_dialog_box').boundingBox();
    assert.ok(
      box.width >= 1440 && box.x === 0 && box.y === 0,
      'maximized window retained compact layout',
    );
  }

  return { layoutKind, preBtn, collapsedMetrics, expandedMetrics };
}

async function verifyWorkbench(page) {
  const file = require('node:path').resolve(process.argv[2], '../../iframe/index.html');
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.hostname !== 'workbench.test') return route.abort();
    if (url.pathname === '/frame') return route.fulfill({ path: file, contentType: 'text/html' });
    return route.fulfill({ contentType: 'text/html', body: `<!doctype html>
      <canvas tabindex="0" width="1400" height="850" id="pcb"></canvas>
      <input id="hostField" style="position:fixed;right:0;top:0">
      <div id="dlg" class="eda-dialog" style="position:absolute;left:90px;top:50px;width:1080px">
        <header style="display:flex;height:36px"><span id="title" style="flex:1">EprjPhys</span>
          <button id="fold" class="btn-min" onclick="panel.hidden=!panel.hidden">fold</button>
          <button>max</button><button>close</button></header>
        <div id="panel"><iframe src="/frame" width="1080" height="720"></iframe></div>
      </div>` });
  });
  page.setDefaultTimeout(5000);
  await page.goto('http://workbench.test/');
  const frame = page.frame({ url: 'http://workbench.test/frame' });
  await frame.waitForFunction(() => !!window.__EPRJPHYS_EDS__);
  await frame.evaluate(() => {
    const field = document.createElement('input');
    field.id = 'testField';
    field.style.cssText = 'position:fixed;top:80px;left:100px;z-index:999999';
    document.body.appendChild(field);
    window.eda = { sys_IFrame: { hideIFrame: async () => {
      parent.document.querySelector('#dlg').hidden = true;
      return true;
    } } };
  });
  await frame.click('#testField');
  await frame.evaluate(() => window.EprjPhysShell.foldWorkbenchToPcb());
  assert.equal(await page.evaluate(() => document.activeElement.id), 'pcb');
  await page.evaluate(() => document.querySelector('#dlg').hidden = false);
  await frame.click('#testField');
  await page.keyboard.type('abc');
  await page.keyboard.press('Alt+2');
  assert.equal(
    await frame.locator('.eds-rail-item[data-ws="physics"]').getAttribute('aria-current'),
    'page',
  );
  assert.equal(await frame.inputValue('#testField'), 'abc');
  assert.equal(await frame.evaluate(() => window.EprjPhysShell.isPanelCollapsed()), false);
  assert.equal(await page.locator('#dlg').getAttribute('data-eprjphys-collapsed'), null);
  for (let i = 0; i < 3; i++) {
    await page.click('#fold');
    await page.waitForSelector('[data-eprjphys-collapsed]');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'pcb');
    await page.click('#hostField');
    await page.keyboard.type('x');
    await page.click('#fold');
    await frame.click('#testField');
    await page.keyboard.type('y');
  }
  assert.equal(await page.inputValue('#hostField'), 'xxx');
  assert.equal(await frame.inputValue('#testField'), 'abcyyy');
  // Splitter movement uses viewport coordinates even when the UI is scaled.
  await frame.click('#btnInspectorExpand');
  assert.equal(await frame.evaluate(() => document.activeElement.id), 'btnInspectorCollapse');
  await frame.click('#btnUiZoomOut');
  await frame.click('#btnUiZoomOut');
  const handle = frame.locator('#edsInspectorSplitter');
  await handle.hover();
  const box = await handle.boundingBox();
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2 - 45, box.y + box.height / 2, { steps: 3 });
  const resized = await handle.boundingBox();
  assert.ok(Math.abs(resized.x - box.x + 45) < 2, JSON.stringify({ box, resized }));
  await frame.evaluate(() => window.dispatchEvent(new Event('blur')));
  await page.mouse.up();
  assert.equal(await frame.locator('body.eds-resizing-h').count(), 0);
  await frame.click('#btnInspectorCollapse');
  await frame.locator('#btnInspectorExpand').waitFor({ state: 'visible' });
  assert.equal(await frame.evaluate(() => document.activeElement.id), 'btnInspectorExpand');
  const nav = frame.locator('.eds-rail-item[data-ws="review"]');
  await nav.hover();
  await page.mouse.down();
  await frame.evaluate(() => window.dispatchEvent(new Event('blur')));
  await page.waitForTimeout(320);
  assert.equal(await frame.locator('.eds-rail-item.is-dragging').count(), 0);
  await page.mouse.move(1300, 820);
  await page.mouse.up();
  await nav.click();
  assert.equal(await nav.getAttribute('aria-current'), 'page');
  // A completed long press reorders without navigating on the synthetic click.
  const signoff = frame.locator('.eds-rail-item[data-ws="signoff"]');
  const first = await frame.locator('.eds-rail-item[data-ws="physics"]').boundingBox();
  await signoff.hover();
  await page.mouse.down();
  await frame.locator('.eds-rail-item.is-dragging').waitFor();
  await page.mouse.move(first.x + 8, first.y + 5);
  await page.mouse.up();
  assert.equal(
    await frame.locator('.eds-rail-nav .eds-rail-item').first().getAttribute('data-ws'),
    'signoff',
  );
  assert.equal(await nav.getAttribute('aria-current'), 'page');
  await signoff.click();
  assert.equal(await signoff.getAttribute('aria-current'), 'page');
}

(async () => {
  const channel = process.env.PW_CHANNEL;
  const browser = await chromium.launch(channel ? { channel } : {});
  const results = [];
  const kinds = [
    'abs-controls', 'direct-buttons', 'iframe-only', 'eda-native',
    'scaled-container', 'eda-native-shadow', 'eda-native-anchor', 'eda-native-centered',
  ];
  for (const kind of kinds) {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    results.push(await verifyLayout(page, kind));
    assert.deepEqual(errors, [], kind + ' browser errors: ' + errors.join(', '));
    await page.close();
  }
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await verifyWorkbench(page);
  assert.deepEqual(errors, []);
  console.log(JSON.stringify(results));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(2); });
"""


def _find_playwright_module(node_bin: str) -> str | None:
    env_mod = os.environ.get("EPRJPHYS_PLAYWRIGHT_MODULE")
    if env_mod:
        return env_mod
    proc = subprocess.run(
        [node_bin, "-e", "process.stdout.write(require.resolve('playwright'))"],
        capture_output=True,
        text=True,
        check=False,
        cwd=REPO_ROOT,
    )
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None


@pytest.mark.browser
def test_collapsed_bar_hover_no_overlap_in_real_browser(tmp_path: Path) -> None:
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node executable not available on PATH")
        return
    pw_module = _find_playwright_module(node_bin)
    if not pw_module:
        pytest.skip("playwright not resolvable (set EPRJPHYS_PLAYWRIGHT_MODULE to enable)")
        return
    probe = tmp_path / "collapse_probe.cjs"
    probe.write_text(_REAL_BROWSER_COLLAPSE_PROBE, encoding="utf-8")
    env = dict(os.environ, PW_MODULE=pw_module)
    env.setdefault("PW_CHANNEL", os.environ.get("EPRJPHYS_PLAYWRIGHT_CHANNEL") or "chrome")
    proc = subprocess.run(
        [node_bin, str(probe), str(DIST_INDEX_JS)],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=120,
    )
    if proc.returncode != 0 and "Executable doesn't exist" in (proc.stderr + proc.stdout):
        pytest.skip("no Chromium/Chrome available for Playwright")
    assert proc.returncode == 0, proc.stderr or proc.stdout
    results = json.loads(proc.stdout.strip().splitlines()[-1])
    for item in results:
        kind = item["layoutKind"]
        pre = item["preBtn"]
        col = item["collapsedMetrics"]
        exp = item["expandedMetrics"]
        # 1. Compact bar width (tightly fits name + 3 buttons, far shorter than 1080px).
        max_w = 256 if kind.startswith("eda-native") or kind == "iframe-only" else 184
        assert 144 <= col["dlgRect"]["width"] <= max_w, (kind, col)
        # 2. Centered on the actual click (within 2px rounding).
        col_cx = col["dlgRect"]["left"] + col["dlgRect"]["width"] / 2
        col_cy = col["dlgRect"]["top"] + col["dlgRect"]["height"] / 2
        assert abs(col_cx - pre["cx"]) <= 2.0, (kind, col_cx, pre["cx"])
        assert abs(col_cy - pre["cy"]) <= 2.0, (kind, col_cy, pre["cy"])
        # 3. Hovering the collapse/expand button NEVER overlaps the brand name.
        assert col["btnHovered"] is True, (kind, col)
        gap_px = col["btnRect"]["left"] - col["textRect"]["right"]
        assert gap_px >= 6.0, (
            f"{kind}: hovered toggle button overlaps or crowds title text (gap={gap_px:.1f}px)"
        )
        # 4. Expanding back restores original expanded width & position cleanly.
        assert exp["collapsedAttr"] is None, (kind, exp)
        if kind == "eda-native-centered":
            assert abs(exp["width"] - 1080) <= 2 and abs(exp["left"] - 180) <= 2, exp
            assert abs(exp["top"] - 90) <= 2, exp
            continue
        if kind == "scaled-container":
            assert abs(exp["width"] - 1082 * 0.85) <= 2.0, (kind, exp)
            assert abs(exp["left"] - (10 + (5 + 100 - 25) * 0.85)) <= 2.0, (kind, exp)
            assert abs(exp["top"] - (20 + (5 + 80 - 10) * 0.85)) <= 2.0, (kind, exp)
            continue
        assert abs(exp["width"] - 1080) <= 2.0, (kind, exp)
        assert abs(exp["left"] - 100) <= 2.0, (kind, exp)
        assert abs(exp["top"] - 80) <= 2.0, (kind, exp)


@pytest.mark.node
def test_collapsed_bar_matches_blob_iframe_nested_dialog_and_hides_extra_header_items() -> None:
    script = f"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const code = fs.readFileSync({str(DIST_INDEX_JS)!r}, 'utf8');

function makeAttrs() {{
  const map = new Map();
  return {{
    setAttribute(k, v) {{ map.set(k, String(v)); }},
    getAttribute(k) {{ return map.has(k) ? map.get(k) : null; }},
    removeAttribute(k) {{ map.delete(k); }},
  }};
}}

function makeStyle(initial = {{}}) {{
  const props = new Map(Object.entries(initial).map(([k, v]) => [k, {{ value: v, priority: '' }}]));
  const styleObj = {{
    setProperty(k, v, prio = '') {{
      props.set(k, {{ value: String(v), priority: String(prio) }});
    }},
    removeProperty(k) {{ props.delete(k); }},
    getPropertyPriority(k) {{ return props.has(k) ? props.get(k).priority : ''; }},
    getPropertyValue(k) {{ return props.has(k) ? props.get(k).value : ''; }},
  }};
  return new Proxy(styleObj, {{
    get(target, prop) {{
      if (prop in target) return target[prop];
      const cssName = String(prop).replace(/[A-Z]/g, (m) => '-' + m.toLowerCase());
      return props.has(cssName) ? props.get(cssName).value : '';
    }},
    set(target, prop, value) {{
      const cssName = String(prop).replace(/[A-Z]/g, (m) => '-' + m.toLowerCase());
      props.set(cssName, {{ value: String(value), priority: '' }});
      return true;
    }},
  }});
}}

let capturedOpenOpts = null;
let iframeRect = {{ left: 200, top: 136, width: 1080, height: 684 }};
let dialogRect = {{ left: 200, top: 100, right: 1280, bottom: 820, width: 1080, height: 720 }};
const headerRect = {{ left: 200, top: 100, right: 1280, bottom: 136, width: 1080, height: 36 }};

const pinBtn = Object.assign(makeAttrs(), {{
  tagName: 'BUTTON',
  className: 'lceda-btn-pin',
  title: '置顶',
  getBoundingClientRect: () => ({{ left: 1140, top: 104, width: 24, height: 24 }}),
  closest: () => pinBtn,
}});
const minBtn = Object.assign(makeAttrs(), {{
  tagName: 'BUTTON',
  className: 'lceda-btn-min',
  title: '收起',
  getBoundingClientRect: () => ({{ left: 1170, top: 104, width: 24, height: 24 }}),
  closest: () => minBtn,
}});
const maxBtn = Object.assign(makeAttrs(), {{
  tagName: 'BUTTON',
  className: 'lceda-btn-max',
  title: '最大化',
  getBoundingClientRect: () => ({{ left: 1196, top: 104, width: 24, height: 24 }}),
  closest: () => maxBtn,
}});
const closeBtn = Object.assign(makeAttrs(), {{
  tagName: 'BUTTON',
  className: 'lceda-btn-close',
  title: '关闭',
  getBoundingClientRect: () => ({{ left: 1222, top: 104, width: 24, height: 24 }}),
  closest: () => closeBtn,
}});

const badgeEl = Object.assign(makeAttrs(), {{
  tagName: 'SPAN',
  className: 'lceda-status-badge',
  textContent: 'LIVE',
  contains: (el) => el === badgeEl,
  getBoundingClientRect: () => ({{ left: 300, top: 108, width: 40, height: 20 }}),
}});
const titleEl = Object.assign(makeAttrs(), {{
  tagName: 'SPAN',
  className: 'lceda-title',
  textContent: 'EprjPhys',
  firstChild: {{ nodeType: 3, textContent: 'EprjPhys' }},
  contains: (el) => el === titleEl,
  getBoundingClientRect: () => ({{ left: 210, top: 108, width: 60, height: 20 }}),
}});
const controlsEl = Object.assign(makeAttrs(), {{
  tagName: 'DIV',
  className: 'lceda-actions',
  textContent: '',
  children: [pinBtn, minBtn, maxBtn, closeBtn],
  contains: (el) => el === controlsEl || [pinBtn, minBtn, maxBtn, closeBtn].includes(el),
  getBoundingClientRect: () => ({{ left: 1170, top: 104, width: 76, height: 24 }}),
}});
const headerEl = Object.assign(makeAttrs(), {{
  tagName: 'DIV',
  className: 'lceda-header',
  textContent: 'EprjPhys',
  children: [titleEl, badgeEl, controlsEl],
  contains: (el) => el === headerEl || el === titleEl || el === badgeEl || controlsEl.contains(el),
  querySelectorAll: (sel) => (sel.includes('button') ? [pinBtn, minBtn, maxBtn, closeBtn] : []),
  getBoundingClientRect: () => headerRect,
  addEventListener: () => {{}},
  removeEventListener: () => {{}},
}});

const resizeHandle = {{
  tagName: 'DIV',
  className: 'lceda-resize-handle',
  contains: (el) => el === resizeHandle,
}};
// Blob URL + random ID (no '/iframe/index.html', no id='eprjphys_main_panel')!
const panelIframe = Object.assign(makeAttrs(), {{
  id: 'lceda-random-frame-991',
  tagName: 'IFRAME',
  src: 'blob:https://pro.lceda.cn/12345678-aaaa-bbbb-cccc-1234567890ab',
  getBoundingClientRect: () => iframeRect,
  closest: () => null,
  parentElement: null,
  contentWindow: {{ EprjPhysShell: {{}}, document: {{ activeElement: null }}, blur: () => {{}} }},
}});
const bodyWrap = Object.assign(makeAttrs(), {{
  tagName: 'DIV',
  className: 'lceda-body-wrap',
  style: makeStyle(),
  children: [resizeHandle, panelIframe],
  contains: (el) => el === bodyWrap || el === resizeHandle || el === panelIframe,
  querySelectorAll: () => [],
  getBoundingClientRect: () => iframeRect,
  parentElement: null,
}});
const outerDialog = Object.assign(makeAttrs(), {{
  tagName: 'DIV',
  className: 'lceda-floating-shell',
  style: makeStyle({{ width: '1080px', left: '200px', top: '100px' }}),
  children: [headerEl, bodyWrap],
  contains: (el) => el === outerDialog || headerEl.contains(el) || bodyWrap.contains(el),
  querySelectorAll: (sel) => (sel.includes('header') ? [headerEl] : []),
  getBoundingClientRect: () => dialogRect,
  parentElement: null,
}});
panelIframe.parentElement = bodyWrap;
bodyWrap.parentElement = outerDialog;

const headChildren = [];
const hostDoc = {{
  body: {{ tagName: 'BODY' }},
  documentElement: {{ tagName: 'HTML', clientWidth: 1920, clientHeight: 1080 }},
  head: {{ appendChild: (el) => headChildren.push(el) }},
  activeElement: minBtn,
  createElement: (tag) => ({{ tagName: tag.toUpperCase(), id: '', textContent: '' }}),
  createRange: () => ({{
    selectNodeContents: () => {{}},
    getBoundingClientRect: () => ({{ left: 210, top: 108, width: 60, height: 20 }}),
  }}),
  getElementById: (id) => headChildren.find((c) => c.id === id) || null,
  querySelector: () => null,
  querySelectorAll: (sel) => (sel === 'iframe' ? [panelIframe] : []),
}};
const hostWin = {{
  document: hostDoc,
  innerWidth: 1920,
  innerHeight: 1080,
  localStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
  getComputedStyle: (el) => ({{
    position: el === outerDialog ? 'fixed' : 'static',
    display: 'block',
    visibility: 'visible',
    opacity: '1',
  }}),
  addEventListener: () => {{}},
  removeEventListener: () => {{}},
  focus: () => {{}},
}};

const eda = {{
  sys_IFrame: {{
    openIFrame: async (_p, _w, _h, _id, opts) => {{ capturedOpenOpts = opts; return true; }},
  }},
}};
const ctx = vm.createContext({{
  window: hostWin,
  document: hostDoc,
  eda,
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout: () => {{}},
  URL,
}});
vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

(async () => {{
  await api.eprjphysWorkbenchReveal();
  iframeRect = {{ left: 200, top: 136, width: 1080, height: 0 }};
  dialogRect = {{ left: 200, top: 100, right: 1280, bottom: 136, width: 1080, height: 36 }};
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
  iframeRect = {{ left: 200, top: 136, width: 1080, height: 684 }};
  dialogRect = {{ left: 200, top: 100, right: 1280, bottom: 820, width: 1080, height: 720 }};
  capturedOpenOpts.buttonCallbackFn('minimize');
  assert.equal(outerDialog.getAttribute('data-eprjphys-collapsed'), null);
  assert.equal(outerDialog.style.width, '1080px');
  assert.equal(badgeEl.getAttribute('data-eprjphys-collapse-hidden'), null);
  assert.equal(pinBtn.getAttribute('data-eprjphys-collapse-hidden'), null);
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
    _run_node(script)
