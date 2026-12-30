# ruff: noqa: E501
# Functions in this file are SHA-256 hash-locked by tests/test_panel_contract_lock.py.
"""Locked EDA panel collapse, inert focus, and host Escape forwarding contract tests."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _run_node(script: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    proc = subprocess.run(
        [node, "-"],
        input=script,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"Node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip())


pytestmark = pytest.mark.node


def test_collapsed_panel_inert_focus_and_host_escape_forwarding() -> None:
    """Minimized plugin window must mark iframe inert, release focusin back to PCB canvas,
    and forward Escape trapped inside the collapsed dialog to the PCB canvas."""
    dist_index_path = json.dumps(str(REPO_ROOT / "jlc-extension" / "dist" / "index.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const code = fs.readFileSync({dist_index_path}, 'utf8');
const dialogListeners = {{}};
const docListeners = {{}};
const winListeners = {{}};
const canvasEvents = [];
let canvasFocused = 0;

class FakeKeyEvent {{
  constructor(type, init) {{
    this.type = type;
    Object.assign(this, init || {{}});
  }}
}}

const pcbCanvas = {{
  tagName: 'CANVAS',
  tabIndex: 0,
  hasAttribute: (n) => n === 'tabindex',
  getBoundingClientRect: () => ({{ left: 0, top: 0, right: 1280, bottom: 800, width: 1280, height: 800 }}),
  closest: () => null,
  focus: () => {{ canvasFocused += 1; hostDoc.activeElement = pcbCanvas; }},
  dispatchEvent: (ev) => {{ canvasEvents.push({{ type: ev.type, key: ev.key, forwarded: Boolean(ev.__eprjphysForwarded) }}); return true; }},
}};

const attrs = new Map();
const makeEl = (tag, extra) => Object.assign({{
  nodeType: 1,
  tagName: tag,
  style: {{ setProperty() {{}}, removeProperty() {{}}, getPropertyValue: () => '' }},
  children: [],
  dataset: {{}},
  isConnected: true,
  getAttribute: (k) => attrs.get(extra && extra.id ? extra.id + ':' + k : k) ?? null,
  setAttribute: (k, v) => attrs.set(extra && extra.id ? extra.id + ':' + k : k, String(v)),
  removeAttribute: (k) => attrs.delete(extra && extra.id ? extra.id + ':' + k : k),
  contains: () => false,
  closest: () => null,
  querySelector: () => null,
  querySelectorAll: () => [],
  getBoundingClientRect: () => ({{ left: 100, top: 20, right: 260, bottom: 56, width: 160, height: 36 }}),
  addEventListener() {{}},
  removeEventListener() {{}},
  blur: () => {{ hostDoc.activeElement = hostDoc.body; }},
}}, extra || {{}});

const collapseBtn = makeEl('I', {{ id: 'btnFold', dataset: {{ test: 'fold-down' }}, getBoundingClientRect: () => ({{ left: 220, top: 24, right: 240, bottom: 44, width: 20, height: 20 }}) }});
const titleEl = makeEl('SPAN', {{ id: 'title', textContent: 'EprjPhys', matches: (s) => s === '.dialog-title' }});
const header = makeEl('DIV', {{
  id: 'header',
  children: [titleEl, collapseBtn],
  querySelector: (s) => (s.includes('fold-up') ? collapseBtn : null),
  contains: (el) => el === header || el === titleEl || el === collapseBtn,
}});
collapseBtn.parentElement = header;
titleEl.parentElement = header;
const iframe = makeEl('IFRAME', {{
  id: 'eprjphys_main_panel',
  src: '/iframe/index.html',
  inert: false,
  getAttribute: (k) => (k === 'src' ? '/iframe/index.html' : (attrs.get('eprjphys_main_panel:' + k) ?? null)),
  getBoundingClientRect: () => ({{ left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }}),
  contentWindow: {{ document: {{ activeElement: {{ blur() {{}} }} }}, blur() {{}} }},
}});
const body = makeEl('DIV', {{
  id: 'body',
  contains: (el) => el === body || el === iframe,
  getBoundingClientRect: () => ({{ left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 }}),
}});
iframe.parentElement = body;
const nativeDialog = makeEl('DIV', {{ id: 'nativeDialog', children: [header, body] }});
body.parentElement = nativeDialog;
header.parentElement = nativeDialog;
const dialog = makeEl('DIV', {{
  id: 'eprjphys_main_panel_dialog_box',
  children: [nativeDialog],
  contains: (el) => el === dialog || el === nativeDialog || el === header || el === body || el === iframe || el === collapseBtn || el === titleEl,
  querySelector: (s) => {{
    if (s.includes('lc_modal_dialog__body')) return body;
    if (s.includes('lc_modal_dialog__header')) return header;
    return null;
  }},
  addEventListener: (ev, fn) => {{ (dialogListeners[ev] ||= []).push(fn); }},
  removeEventListener: (ev, fn) => {{ dialogListeners[ev] = (dialogListeners[ev] || []).filter((f) => f !== fn); }},
}});
nativeDialog.parentElement = dialog;
iframe.closest = (s) => (s.includes('dialog_box') ? dialog : null);

const hostDoc = {{
  body: {{ tagName: 'BODY', clientWidth: 1280, clientHeight: 800 }},
  documentElement: {{ tagName: 'HTML', clientWidth: 1280, clientHeight: 800 }},
  head: {{ appendChild() {{}} }},
  hidden: false,
  hasFocus: () => true,
  activeElement: collapseBtn,
  getElementById: (id) => (id === 'eprjphys_main_panel_dialog_box' ? dialog : (id === 'eprjphys_main_panel' ? iframe : null)),
  querySelector: () => null,
  querySelectorAll: (s) => (s === 'canvas' ? [pcbCanvas] : (s === 'iframe' ? [iframe] : [])),
  createElement: () => makeEl('STYLE'),
  addEventListener: (ev, fn) => {{ (docListeners[ev] ||= []).push(fn); }},
  removeEventListener: (ev, fn) => {{ docListeners[ev] = (docListeners[ev] || []).filter((f) => f !== fn); }},
}};
const hostWin = {{
  document: hostDoc,
  innerWidth: 1280,
  innerHeight: 800,
  KeyboardEvent: FakeKeyEvent,
  getComputedStyle: (el) => ({{
    display: (el === iframe || el === body) ? 'none' : 'block',
    visibility: 'visible',
    opacity: '1',
    position: 'fixed',
  }}),
  focus() {{}},
  addEventListener(ev, fn, capture) {{
    if (ev === 'keydown' && capture) (winListeners[ev] ||= []).push(fn);
  }},
  removeEventListener(ev, fn, capture) {{
    if (ev === 'keydown' && capture) winListeners[ev] = winListeners[ev].filter(f => f !== fn);
  }},
}};
hostDoc.defaultView = hostWin;
hostWin.window = hostWin;
hostWin.parent = hostWin;
hostWin.top = hostWin;

const ctx = vm.createContext({{
  window: hostWin,
  document: hostDoc,
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout() {{}},
  URL,
}});
vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

const syncRes = api.syncCollapsedPanelLayout('eprjphys_main_panel', {{ requestFold: true }});
const inertWhenCollapsed = iframe.inert;
const activeAfterCollapse = hostDoc.activeElement === pcbCanvas;

// Focus may return to a title button, but an EDA editor must keep its own focus.
const assert = require('node:assert/strict');
assert.equal(dialogListeners.focusin.length, 1);
assert.equal(winListeners.keydown.length, 1);
hostDoc.activeElement = collapseBtn;
dialogListeners.focusin[0]();
assert.equal(hostDoc.activeElement, pcbCanvas);
const editor = {{ tagName: 'INPUT' }};
hostDoc.activeElement = editor;
dialogListeners.focusin[0]();
winListeners.keydown[0]({{ key: 'Escape', target: editor }});
assert.equal(hostDoc.activeElement, editor);
assert.equal(canvasEvents.length, 0);
assert.equal((docListeners.keydown || []).length, 0);

// Simulate focus returning to collapseBtn inside collapsed dialog, then Escape pressed during PCB routing
hostDoc.activeElement = collapseBtn;
let escPrevented = false;
let escStopped = false;
for (const fn of (winListeners.keydown || [])) {{
  fn({{
    key: 'Escape',
    target: collapseBtn,
    preventDefault() {{ escPrevented = true; }},
    stopImmediatePropagation() {{ escStopped = true; }},
  }});
}}
const activeAfterEsc = hostDoc.activeElement === pcbCanvas;

// Expand restores iframe.inert = false and detaches collapsed keydown/focusin watchers
api.restoreExpandedPanelLayout('eprjphys_main_panel');
const inertAfterExpand = iframe.inert;
const keyListenersAfterExpand = (winListeners.keydown || []).length;
assert.equal(dialogListeners.focusin.length, 0);

console.log(JSON.stringify({{
  collapsed: syncRes.collapsed,
  inertWhenCollapsed,
  activeAfterCollapse,
  escPrevented,
  escStopped,
  activeAfterEsc,
  canvasEvents,
  inertAfterExpand,
  keyListenersAfterExpand,
}}));
"""
    res = _run_node(script)
    assert res["collapsed"] is True
    assert res["inertWhenCollapsed"] is True
    assert res["activeAfterCollapse"] is True
    assert res["escPrevented"] is True
    assert res["escStopped"] is True
    assert res["activeAfterEsc"] is True
    assert any(ev["type"] == "keydown" and ev["key"] == "Escape" and ev["forwarded"] for ev in res["canvasEvents"])
    assert res["inertAfterExpand"] is False
    assert res["keyListenersAfterExpand"] == 0


def test_minimize_keeps_native_eda_window_and_workspace() -> None:
    """Native minimize must preserve the live iframe even when closeIFrame is available."""
    dist_index_path = json.dumps(str(REPO_ROOT / "jlc-extension" / "dist" / "index.js"))
    script = f"""
const fs = require('fs');
const vm = require('vm');

const code = fs.readFileSync({dist_index_path}, 'utf8');
const storage = new Map();
const closedIds = [];
let openCount = 0;
let capturedCb = null;
const bodyChildren = [];
let canvasFocused = 0;

const pcbCanvas = {{
  tagName: 'CANVAS',
  tabIndex: 0,
  hasAttribute: (n) => n === 'tabindex',
  getBoundingClientRect: () => ({{ left: 0, top: 0, right: 1280, bottom: 800, width: 1280, height: 800 }}),
  closest: () => null,
  focus: () => {{ canvasFocused += 1; hostDoc.activeElement = pcbCanvas; }},
}};

function makeEl(tag) {{
  const attrs = new Map();
  const listeners = {{}};
  const el = {{
    nodeType: 1,
    tagName: tag.toUpperCase(),
    id: '',
    textContent: '',
    style: {{ cssText: '', setProperty() {{}}, removeProperty() {{}}, getPropertyValue: () => '' }},
    children: [],
    isConnected: true,
    parentElement: null,
    getAttribute: (k) => attrs.get(k) ?? null,
    setAttribute: (k, v) => attrs.set(k, String(v)),
    removeAttribute: (k) => attrs.delete(k),
    appendChild(child) {{ child.parentElement = el; el.children.push(child); return child; }},
    removeChild(child) {{ const idx = el.children.indexOf(child); if (idx >= 0) el.children.splice(idx, 1); child.parentElement = null; }},
    remove() {{ if (el.parentElement) el.parentElement.removeChild(el); el.isConnected = false; }},
    contains: (node) => node === el || el.children.some((c) => c.contains(node)),
    addEventListener(ev, fn) {{ (listeners[ev] ||= []).push(fn); }},
    removeEventListener(ev, fn) {{ listeners[ev] = (listeners[ev] || []).filter((f) => f !== fn); }},
    click() {{ (listeners.click || []).forEach((fn) => fn({{ stopPropagation() {{}}, preventDefault() {{}} }})); }},
    getBoundingClientRect: () => ({{ left: 1000, top: 44, right: 1152, bottom: 76, width: 152, height: 32 }}),
  }};
  return el;
}}

const iframe = makeEl('iframe');
iframe.id = 'eprjphys_main_panel';
iframe.setAttribute('src', '/iframe/index.html');
iframe.contentWindow = {{ Router: {{ current: () => 'versions' }}, document: {{ activeElement: {{ blur() {{}} }} }}, blur() {{}} }};

const hostDoc = {{
  body: {{
    tagName: 'BODY',
    clientWidth: 1280,
    clientHeight: 800,
    appendChild(child) {{ child.parentElement = hostDoc.body; bodyChildren.push(child); return child; }},
    removeChild(child) {{ const idx = bodyChildren.indexOf(child); if (idx >= 0) bodyChildren.splice(idx, 1); child.parentElement = null; }},
  }},
  documentElement: {{ tagName: 'HTML', clientWidth: 1280, clientHeight: 800 }},
  head: {{ appendChild() {{}} }},
  hidden: false,
  hasFocus: () => true,
  activeElement: iframe,
  getElementById: (id) => {{
    if (id === 'eprjphys_main_panel') return iframe;
    return bodyChildren.find((c) => c.id === id) || null;
  }},
  querySelector: () => null,
  querySelectorAll: (s) => (s === 'canvas' ? [pcbCanvas] : (s === 'iframe' ? [iframe] : [])),
  createElement: (tag) => makeEl(tag),
  addEventListener() {{}},
  removeEventListener() {{}},
}};

const hostWin = {{
  document: hostDoc,
  innerWidth: 1280,
  innerHeight: 800,
  localStorage: {{
    getItem: (k) => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => storage.set(k, String(v)),
    removeItem: (k) => storage.delete(k),
  }},
  getComputedStyle: () => ({{ display: 'block', visibility: 'visible', opacity: '1', position: 'fixed' }}),
  focus() {{}},
  addEventListener() {{}},
  removeEventListener() {{}},
}};
hostDoc.defaultView = hostWin;
hostWin.window = hostWin;
hostWin.parent = hostWin;
hostWin.top = hostWin;

const eda = {{
  sys_IFrame: {{
    openIFrame: async (_p, _w, _h, _id, opts) => {{
      openCount += 1;
      capturedCb = opts && opts.buttonCallbackFn;
      return true;
    }},
    closeIFrame: async (id) => {{
      closedIds.push(id);
      return true;
    }},
  }},
}};
hostWin.eda = eda;

const ctx = vm.createContext({{
  window: hostWin,
  document: hostDoc,
  eda,
  console,
  setTimeout: (fn) => {{ fn(); return 1; }},
  clearTimeout() {{}},
  URL,
}});
vm.runInContext(code, ctx);
const api = ctx.edaEsbuildExportName;

(async () => {{
  await api.eprjphysWorkbenchReveal();
  capturedCb('minimize');
  await new Promise((r) => setTimeout(r, 0));
  console.log(JSON.stringify({{
    closedIds, openCount,
    barMounted: Boolean(hostDoc.getElementById('eprjphys-floating-restore-bar')),
    savedWs: storage.has('eprjphys_restore_ws'),
  }}));
}})();
"""
    res = _run_node(script)
    assert res["closedIds"] == []
    assert res["barMounted"] is False
    assert res["savedWs"] is False
    assert res["openCount"] == 1
