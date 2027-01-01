"""Exercise the non-modal Spotlight component with the real EDS partials in Node."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from eprjphys.report.design_tokens import EDS_TOKEN_NAMES

SRC = Path(__file__).resolve().parents[1] / "jlc-extension/iframe/src"


def test_spotlight_registered_after_components_and_uses_eds_tokens() -> None:
    template = (SRC / "index.tpl.html").read_text(encoding="utf-8")
    include = "@@include js/spotlight_guide.js"
    assert template.count(include) == 1
    assert template.index("@@include js/components.js") < template.index(include)
    css = (SRC / "css/components.css").read_text(encoding="utf-8")
    rules = dict(re.findall(r"\.eds-spotlight-([\w-]+)\s*\{([^{}]+)\}", css))
    assert "pointer-events: none" in rules["ring"]
    assert "solid var(--accent)" in rules["ring"]
    assert "background: var(--bg-dialog)" in rules["card"]
    assert "solid var(--border-control-hi)" in rules["card"]
    assert "overflow: auto" in rules["card"]
    assert set(re.findall(r"var\((--[\w-]+)", " ".join(rules.values()))) <= EDS_TOKEN_NAMES


_DOM = r"""
const assert = require('node:assert/strict');
const listeners = new Set(), nodes = new Map(), storage = new Map(), frames = new Map();
let serial = 0, observer, resize;
class Events {
  addEventListener(type, fn, capture) { listeners.add({host: this, type, fn, capture}); }
  removeEventListener(type, fn, capture) {
    for (const item of listeners) {
      if (item.host === this && item.type === type && item.fn === fn && item.capture === capture)
        listeners.delete(item);
    }
  }
  emit(type, ev = {}) {
    for (const item of [...listeners]) if (item.host === this && item.type === type) item.fn(ev);
  }
}
const box = (left, top, width, height) =>
  ({ left, top, width, height, right: left + width, bottom: top + height });
class Element extends Events {
  children = []; style = {}; attrs = {}; className = ''; isConnected = true;
  appendChild(node) { node.parent = this; this.children.push(node); }
  setAttribute(k, v) { this.attrs[k] = v; }
  remove() { this.parent.children = this.parent.children.filter(c => c !== this); }
  contains(node) { return this === node || this.children.some(c => c.contains(node)); }
  find(cls) {
    if (this.className.split(' ').includes('eds-spotlight-' + cls)) return this;
    for (const child of this.children) { const hit = child.find(cls); if (hit) return hit; }
  }
  getBoundingClientRect() {
    return this.rect || box(0, 0, Math.min(288, parseFloat(this.style.maxWidth)),
                            Math.min(120, parseFloat(this.style.maxHeight)));
  }
  click() {
    const ev = { target: this };
    document.emit('click', ev); // capture; fail if the guide tries to cancel the host event
    this.emit('click', ev);
  }
}
const document = Object.assign(new Events(), {
  body: new Element(), readyState: 'complete', getElementById: () => null,
  createElement: () => new Element(),
  querySelector(selector) {
    if (selector === '[') throw new SyntaxError();
    for (const part of String(selector).split(',')) {
      const hit = nodes.get(part.trim());
      if (hit) return hit;
    }
    return undefined;
  },
});
const window = Object.assign(new Events(), {
  innerWidth: 800, innerHeight: 500, visualViewport: new Events(),
  localStorage: { getItem: k => storage.get(k), setItem: (k,v) => storage.set(k,v),
                  removeItem: k => storage.delete(k) },
  requestAnimationFrame(fn) { frames.set(++serial, fn); return serial; },
  cancelAnimationFrame(id) { frames.delete(id); },
  ResizeObserver: class {
    observed = new Set();
    constructor(fn) { resize = this; this.notify = fn; }
    observe(el) { this.observed.add(el); }
    unobserve(el) { this.observed.delete(el); }
    disconnect() { this.observed.clear(); }
  },
  MutationObserver: class {
    constructor(fn) { observer = this; this.notify = fn; }
    observe() { this.watching = true; }
    disconnect() { this.watching = false; }
  },
});
function flush() { for (const fn of frames.values()) fn(); frames.clear(); }
const first = new Element(), child = new Element(), second = new Element();
first.appendChild(child);
first.rect = box(60, 10, 350, 30);
second.rect = box(680, 445, 104, 32);
nodes.set('#railQuickBar', first);
nodes.set('#layerTabs', second);
const find = cls => document.body.find(cls);
const steps = [
  { target: '#railQuickBar', title: '<b>电源</b>', body: '选择网络', advanceOnClick: true },
  { target: '#layerTabs', title: '铜层', body: '<img onerror="bad">', advanceOnClick: true },
];
const id = 'physics_v1', key = 'eprjphys_spotlight_' + id;
let baselineListeners = new Set();
function assertClean() {
  assert(!guide.isActive());
  assert.equal(document.body.children.length, 0);
  assert.equal(frames.size, 0);
  assert.equal(resize.observed.size, 0);
  assert(!observer.watching);
  for (const item of listeners) {
    if (baselineListeners.has(item)) continue;
    assert(![document, window, window.visualViewport].includes(item.host));
  }
}
"""


def _exercise(scenario: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node unavailable")
    sources = [
        (SRC / "js" / name).read_text(encoding="utf-8")
        for name in ("components.js", "spotlight_guide.js")
    ]
    script = "\n".join(
        [_DOM, *sources, "baselineListeners = new Set(listeners);", "const guide = EDS.SpotlightGuide;", scenario]
    )
    result = subprocess.run(
        [node, "-"], input=script, text=True, encoding="utf-8", capture_output=True, timeout=15
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.node
def test_target_click_also_runs_host_action_and_marks_only_this_guide() -> None:
    _exercise(r"""
assert.equal(EDS.SpotlightGuide, guide);
let handled = 0;
child.addEventListener('click', () => handled++);
assert(guide.maybeAutoStart(id, steps));
assert.equal(document.body.children.length, 2); // outline and card only
assert.equal(find('count').textContent, '1/2');
assert.equal(find('title').textContent, '<b>电源</b>');
assert.equal(find('next').textContent, '下一步');
assert.equal(find('skip').textContent, '跳过 ✕');
assert.equal(find('ring').attrs['aria-hidden'], 'true');
assert.equal(find('copy').attrs['aria-live'], 'polite');
assert(!guide.maybeAutoStart('other', steps));
second.click(); // unrelated control remains usable
assert.equal(find('count').textContent, '1/2');
child.click();
assert.equal(handled, 1);
assert.equal(find('count').textContent, '2/2');
assert.equal(find('body').textContent, '<img onerror="bad">');
assert.equal(find('next').textContent, '完成');
assert(!storage.has(key));
second.click();
assertClean();
assert.deepEqual([...storage], [[key, '1']]);
assert(!guide.maybeAutoStart(id, steps));
assert(guide.maybeAutoStart('other', steps));
guide.dismiss(false);
assertClean();
""")


@pytest.mark.node
def test_target_click_requires_opt_in_advance_on_click() -> None:
    _exercise(r"""
let handled = 0;
child.addEventListener('click', () => handled++);
const passiveSteps = [
  { target: '#railQuickBar', title: '连接计算引擎', body: '查看引擎状态' },
  { target: '#layerTabs', title: '体验示例板', body: '离线预览', advanceOnClick: false },
];
assert(guide.start('physics_empty_v1', passiveSteps));
assert.equal(find('count').textContent, '1/2');
child.click();
assert.equal(handled, 1);
assert.equal(find('count').textContent, '1/2');
assert(guide.isActive());
assert(!storage.has('eprjphys_spotlight_physics_empty_v1'));
find('next').click();
assert.equal(find('count').textContent, '2/2');
second.click();
assert.equal(find('count').textContent, '2/2');
assert(guide.isActive());
find('next').click();
assertClean();
assert.equal(storage.get('eprjphys_spotlight_physics_empty_v1'), '1');
assert(!storage.has(key));
""")


@pytest.mark.node
def test_manual_replay_buttons_escape_reset_and_nonpersistent_dismiss() -> None:
    _exercise(r"""
storage.set(key, '1');
assert(!guide.maybeAutoStart(id, steps));
assert(guide.start(id, steps));
find('next').click();
assert.equal(find('count').textContent, '2/2');
find('next').click();
assertClean();
guide.reset(id);
assert(!storage.has(key));
const calls = [];
assert(guide.maybeAutoStart(id, steps, {onDismiss: done => calls.push(done)}));
guide.dismiss(false);
assertClean();
assert(!storage.has(key));
assert(guide.maybeAutoStart(id, steps, {onDismiss: done => calls.push(done)}));
find('skip').click();
assertClean();
assert.deepEqual(calls, [false, true]);
assert(!guide.maybeAutoStart(id, steps));
guide.reset(id);
assert(guide.maybeAutoStart(id, steps));
document.emit('keydown', {key: 'Escape', isComposing: true, preventDefault() {}, stopPropagation() {}});
assert(guide.isActive());
document.emit('keydown', {key: 'Escape', preventDefault() {}, stopPropagation() {}});
assertClean();
assert(!guide.maybeAutoStart(id, steps));
""")


@pytest.mark.node
def test_dialog_avoidance_and_missing_or_replaced_targets() -> None:
    _exercise(r"""
for (const sel of ['dialog[open]', '.eds-drawer-backdrop.show', '.eds-drawer-backdrop.open']) {
  nodes.set(sel, new Element());
  assert(!guide.maybeAutoStart(id, steps));
  nodes.delete(sel);
}
assert(!guide.start(id, [{target: '['}, {target: '#missing'}]));
assert.equal(document.body.children.length, 0);
assert(guide.maybeAutoStart(id, steps));
const replacement = new Element();
replacement.rect = box(10, 10, 100, 32);
nodes.set('#railQuickBar', replacement);
observer.notify([{target: document.body}]);
flush();
assert(resize.observed.has(replacement) && !resize.observed.has(first));
replacement.click();
assert.equal(find('count').textContent, '2/2');
nodes.set('dialog[open]', new Element());
observer.notify([{target: document.body}]);
flush();
assertClean();
assert(!storage.has(key));
nodes.clear();
assert(guide.start(id, [{target: first}]));
first.rect = box(0, 0, 0, 0); // workspace hidden
resize.notify();
flush();
assertClean();
assert(!storage.has(key));
""")


@pytest.mark.node
def test_viewport_clamp_on_resize_scroll_scale_and_teardown() -> None:
    _exercise(r"""
assert(guide.start(id, steps));
const ring = find('ring').style, card = find('card').style;
assert.equal(ring.left, '60px');
assert(parseFloat(card.top) > first.rect.bottom);
find('next').click();
assert(parseFloat(card.top) + 120 < second.rect.top);
assert(parseFloat(card.left) + 288 <= window.innerWidth);
second.rect = box(160, 130, 75, 40);
Object.assign(window.visualViewport, {width: 200, height: 154, offsetLeft: 52, offsetTop: 30});
window.visualViewport.emit('resize');
document.emit('scroll');
window.emit('resize');
assert.equal(frames.size, 1);
flush();
assert.equal(ring.left, '160px');
assert.equal(ring.width, '75px');
assert(parseFloat(card.left) >= 52 && parseFloat(card.left) + parseFloat(card.maxWidth) <= 252);
assert(parseFloat(card.top) >= 30 && parseFloat(card.top) + 120 <= 184);
observer.notify([{target: find('ring')}, {target: find('card')}]);
assert.equal(frames.size, 0);
window.emit('resize');
guide.dismiss(true);
assertClean();
""")


@pytest.mark.node
def test_long_copy_does_not_cover_a_target_near_the_edge_of_a_small_window() -> None:
    _exercise(r"""
window.innerWidth = 260;
window.innerHeight = 160;
first.rect = box(200, 12, 40, 25);
assert(guide.start(id, [{target: first, title: '窄窗', body: '长说明'.repeat(50), advanceOnClick: true}]));
const card = find('card');
assert(parseFloat(card.style.top) > first.rect.bottom);
assert(parseFloat(card.style.top) + card.getBoundingClientRect().height <= window.innerHeight);
first.click();
assertClean();
""")


@pytest.mark.node
def test_restricted_storage_uses_session_memory_without_blocking_manual_start() -> None:
    _exercise(r"""
Object.defineProperty(window, 'localStorage', {get() { throw new Error('denied'); }});
assert(guide.maybeAutoStart(id, steps));
guide.dismiss(true);
assert(!guide.maybeAutoStart(id, steps));
assert(guide.start(id, steps));
assert(guide.start('replacement', steps));
assert.equal(document.body.children.length, 2);
guide.dismiss(false);
guide.reset(id);
assert(guide.maybeAutoStart(id, steps));
guide.dismiss(false);
assertClean();
""")
