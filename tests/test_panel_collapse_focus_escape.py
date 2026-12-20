"""Regression tests for releasing focus and forwarding Escape when the plugin panel collapses."""

from __future__ import annotations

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
    'collapsed',
    'Minimize should collapse in-place as a title bar rather than constricting into a tiny float',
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
  const prevCanvasFocus = canvasFocused;
  capturedOpenOpts.buttonCallbackFn('close');
  assert.equal(storage.has('eprjphys_panel_folded'), false);
  assert.ok(canvasFocused > prevCanvasFocus);
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
    _run_node(script)


def test_iframe_shell_releases_focus_on_fold_and_forwards_escape_when_collapsed() -> None:
    script = f"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const shellCode = fs.readFileSync({str(SHELL_CHROME_JS)!r}, 'utf8');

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

const elements = new Map([
  ['edsConnectBackdrop', connectBackdrop],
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

  // 1. Expanded panel: Escape closes in-panel drawer and does NOT forward to host canvas.
  assert.equal(shell.isPanelCollapsed(), false);
  connectBackdrop.classList._open = true;
  const expRes = fireDocKeydown('Escape');
  assert.equal(expRes.prevented, true);
  assert.equal(connectDrawerClosed, true);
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

  // 4. Re-expanding clears collapsed state, then native resize collapse releases focus again.
  shell.markPanelExpanded();
  assert.equal(shell.isPanelCollapsed(), false);
  const prevFocus = canvasFocused;
  iframeWin.innerHeight = 0;
  frameRect = {{ width: 220, height: 0 }};
  parentDoc.activeElement = frameEl;
  for (const l of winListeners.filter((x) => x.type === 'resize')) l.fn();
  assert.equal(shell.isPanelCollapsed(), true);
  assert.ok(canvasFocused > prevFocus);
  assert.equal(parentDoc.activeElement, pcbCanvas);
}})().catch((err) => {{
  console.error(err);
  process.exit(1);
}});
"""
    _run_node(script)
