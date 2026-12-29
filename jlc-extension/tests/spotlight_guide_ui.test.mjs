import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), '../iframe/src');

function createSpotlightHarness() {
  const listeners = new Set();
  const nodes = new Map();
  const storage = new Map();
  const frames = new Map();
  let serial = 0;
  let observer;
  let resize;

  class Events {
    addEventListener(type, fn, capture) { listeners.add({ host: this, type, fn, capture }); }
    removeEventListener(type, fn, capture) {
      for (const item of listeners) {
        if (item.host === this && item.type === type && item.fn === fn && item.capture === capture) {
          listeners.delete(item);
        }
      }
    }
    emit(type, ev = {}) {
      for (const item of [...listeners]) {
        if (item.host === this && item.type === type) item.fn(ev);
      }
    }
  }

  const box = (left, top, width, height) => ({
    left, top, width, height, right: left + width, bottom: top + height,
  });

  class Element extends Events {
    children = [];
    style = {};
    attrs = {};
    className = '';
    isConnected = true;
    appendChild(node) { node.parent = this; this.children.push(node); }
    setAttribute(k, v) { this.attrs[k] = v; }
    remove() { this.parent.children = this.parent.children.filter(c => c !== this); }
    contains(node) { return this === node || this.children.some(c => c.contains(node)); }
    find(cls) {
      if (this.className.split(' ').includes(`eds-spotlight-${cls}`)) return this;
      for (const child of this.children) {
        const hit = child.find(cls);
        if (hit) return hit;
      }
      return undefined;
    }
    getBoundingClientRect() {
      return this.rect || box(0, 0, Math.min(288, parseFloat(this.style.maxWidth)), Math.min(120, parseFloat(this.style.maxHeight)));
    }
    click() {
      const ev = { target: this };
      doc.emit('click', ev);
      this.emit('click', ev);
    }
  }

  const doc = Object.assign(new Events(), {
    body: new Element(),
    readyState: 'complete',
    getElementById: () => null,
    createElement: () => new Element(),
    querySelector(selector) {
      if (selector === '[') throw new SyntaxError();
      return nodes.get(selector);
    },
  });

  const win = Object.assign(new Events(), {
    innerWidth: 800,
    innerHeight: 500,
    visualViewport: new Events(),
    localStorage: {
      getItem: k => storage.get(k),
      setItem: (k, v) => storage.set(k, v),
      removeItem: k => storage.delete(k),
    },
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

  const ctx = vm.createContext({
    window: win,
    document: doc,
    console,
    Math,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Set,
    Map,
    RegExp,
    Error,
    SyntaxError,
    parseFloat,
    isFinite,
  });
  vm.runInContext(
    `${readFileSync(resolve(SRC, 'js/components.js'), 'utf8')}\n`
    + `${readFileSync(resolve(SRC, 'js/spotlight_guide.js'), 'utf8')}\n`
    + 'globalThis.__guide = EDS.SpotlightGuide;',
    ctx,
  );

  const first = new Element();
  const child = new Element();
  const second = new Element();
  first.appendChild(child);
  first.rect = box(60, 10, 350, 30);
  second.rect = box(680, 445, 104, 32);
  nodes.set('#railQuickBar', first);
  nodes.set('#layerTabs', second);

  const guide = ctx.__guide;
  const find = cls => doc.body.find(cls);
  const flush = () => { for (const fn of frames.values()) fn(); frames.clear(); };
  const steps = [
    { target: '#railQuickBar', title: '<b>电源</b>', body: '选择网络' },
    { target: '#layerTabs', title: '铜层', body: '<img onerror="bad">' },
  ];
  const id = 'physics_v1';
  const key = `eprjphys_spotlight_${id}`;

  const assertClean = () => {
    expect(guide.isActive()).toBe(false);
    expect(doc.body.children).toHaveLength(0);
    expect(frames.size).toBe(0);
    expect(resize.observed.size).toBe(0);
    expect(observer.watching).toBe(false);
    for (const { host } of listeners) {
      expect([doc, win, win.visualViewport].includes(host)).toBe(false);
    }
  };

  return {
    guide, win, doc, first, child, second, nodes, storage, frames,
    getObserver: () => observer, getResize: () => resize,
    Element, box, find, flush, steps, id, key, assertClean,
  };
}

describe('non-modal SpotlightGuide component', () => {
  it('registers after components.js and styles ring/card with valid EDS tokens', () => {
    const template = readFileSync(resolve(SRC, 'index.tpl.html'), 'utf8');
    const include = '@@include js/spotlight_guide.js';
    expect(template.split(include).length - 1).toBe(1);
    expect(template.indexOf('@@include js/components.js')).toBeLessThan(template.indexOf(include));

    const css = readFileSync(resolve(SRC, 'css/components.css'), 'utf8');
    const rules = Object.fromEntries(
      Array.from(css.matchAll(/\.eds-spotlight-([\w-]+)\s*\{([^{}]+)\}/g), m => [m[1], m[2]]),
    );
    expect(rules.ring).toContain('pointer-events: none');
    expect(rules.ring).toContain('solid var(--accent)');
    expect(rules.card).toContain('background: var(--bg-dialog)');
    expect(rules.card).toContain('solid var(--border-control-hi)');
    expect(rules.card).toContain('overflow: auto');
  });

  it('runs host action on target click and persists completion per guide id', () => {
    const h = createSpotlightHarness();
    expect(h.win.EpSpotlightGuide).toBe(h.guide);
    let handled = 0;
    h.child.addEventListener('click', () => { handled += 1; });
    expect(h.guide.maybeAutoStart(h.id, h.steps)).toBe(true);
    expect(h.doc.body.children).toHaveLength(2);
    expect(h.find('count').textContent).toBe('1/2');
    expect(h.find('title').textContent).toBe('<b>电源</b>');
    expect(h.find('next').textContent).toBe('下一步');
    expect(h.find('skip').textContent).toBe('跳过 ✕');
    expect(h.find('ring').attrs['aria-hidden']).toBe('true');
    expect(h.find('copy').attrs['aria-live']).toBe('polite');
    expect(h.guide.maybeAutoStart('other', h.steps)).toBe(false);

    h.second.click();
    expect(h.find('count').textContent).toBe('1/2');
    h.child.click();
    expect(handled).toBe(1);
    expect(h.find('count').textContent).toBe('2/2');
    expect(h.find('body').textContent).toBe('<img onerror="bad">');
    expect(h.find('next').textContent).toBe('完成');
    expect(h.storage.has(h.key)).toBe(false);

    h.second.click();
    h.assertClean();
    expect([...h.storage]).toEqual([[h.key, '1']]);
    expect(h.guide.maybeAutoStart(h.id, h.steps)).toBe(false);
    expect(h.guide.maybeAutoStart('other', h.steps)).toBe(true);
    h.guide.dismiss(false);
    h.assertClean();
  });

  it('supports manual replay, next/skip buttons, Escape handling, reset, and non-persistent dismiss', () => {
    const h = createSpotlightHarness();
    h.storage.set(h.key, '1');
    expect(h.guide.maybeAutoStart(h.id, h.steps)).toBe(false);
    expect(h.guide.start(h.id, h.steps)).toBe(true);
    h.find('next').click();
    expect(h.find('count').textContent).toBe('2/2');
    h.find('next').click();
    h.assertClean();

    h.guide.reset(h.id);
    expect(h.storage.has(h.key)).toBe(false);
    const calls = [];
    expect(h.guide.maybeAutoStart(h.id, h.steps, { onDismiss: done => calls.push(done) })).toBe(true);
    h.guide.dismiss(false);
    h.assertClean();
    expect(h.storage.has(h.key)).toBe(false);

    expect(h.guide.maybeAutoStart(h.id, h.steps, { onDismiss: done => calls.push(done) })).toBe(true);
    h.find('skip').click();
    h.assertClean();
    expect(calls).toEqual([false, true]);
    expect(h.guide.maybeAutoStart(h.id, h.steps)).toBe(false);

    h.guide.reset(h.id);
    expect(h.guide.maybeAutoStart(h.id, h.steps)).toBe(true);
    h.doc.emit('keydown', { key: 'Escape', isComposing: true });
    expect(h.guide.isActive()).toBe(true);
    h.doc.emit('keydown', { key: 'Escape' });
    h.assertClean();
    expect(h.guide.maybeAutoStart(h.id, h.steps)).toBe(false);
  });

  it('avoids open dialogs and handles missing, replaced, or hidden targets', () => {
    const h = createSpotlightHarness();
    for (const sel of ['dialog[open]', '.eds-drawer-backdrop.show', '.eds-drawer-backdrop.open']) {
      h.nodes.set(sel, new h.Element());
      expect(h.guide.maybeAutoStart(h.id, h.steps)).toBe(false);
      h.nodes.delete(sel);
    }
    expect(h.guide.start(h.id, [{ target: '[' }, { target: '#missing' }])).toBe(false);
    expect(h.doc.body.children).toHaveLength(0);

    expect(h.guide.maybeAutoStart(h.id, h.steps)).toBe(true);
    const replacement = new h.Element();
    replacement.rect = h.box(10, 10, 100, 32);
    h.nodes.set('#railQuickBar', replacement);
    h.getObserver().notify([{ target: h.doc.body }]);
    h.flush();
    expect(h.getResize().observed.has(replacement)).toBe(true);
    expect(h.getResize().observed.has(h.first)).toBe(false);
    replacement.click();
    expect(h.find('count').textContent).toBe('2/2');

    h.nodes.set('dialog[open]', new h.Element());
    h.getObserver().notify([{ target: h.doc.body }]);
    h.flush();
    h.assertClean();
    expect(h.storage.has(h.key)).toBe(false);

    h.nodes.clear();
    expect(h.guide.start(h.id, [{ target: h.first }])).toBe(true);
    h.first.rect = h.box(0, 0, 0, 0);
    h.getResize().notify();
    h.flush();
    h.assertClean();
    expect(h.storage.has(h.key)).toBe(false);
  });

  it('clamps card inside viewport on resize, scroll, and visualViewport scale', () => {
    const h = createSpotlightHarness();
    expect(h.guide.start(h.id, h.steps)).toBe(true);
    const ring = h.find('ring').style;
    const card = h.find('card').style;
    expect(ring.left).toBe('60px');
    expect(parseFloat(card.top)).toBeGreaterThan(h.first.rect.bottom);

    h.find('next').click();
    expect(parseFloat(card.top) + 120).toBeLessThan(h.second.rect.top);
    expect(parseFloat(card.left) + 288).toBeLessThanOrEqual(h.win.innerWidth);

    h.second.rect = h.box(160, 130, 75, 40);
    Object.assign(h.win.visualViewport, { width: 200, height: 154, offsetLeft: 52, offsetTop: 30 });
    h.win.visualViewport.emit('resize');
    h.doc.emit('scroll');
    h.win.emit('resize');
    expect(h.frames.size).toBe(1);
    h.flush();
    expect(ring.left).toBe('160px');
    expect(ring.width).toBe('75px');
    expect(parseFloat(card.left)).toBeGreaterThanOrEqual(52);
    expect(parseFloat(card.left) + parseFloat(card.maxWidth)).toBeLessThanOrEqual(252);
    expect(parseFloat(card.top)).toBeGreaterThanOrEqual(30);
    expect(parseFloat(card.top) + 120).toBeLessThanOrEqual(184);

    h.getObserver().notify([{ target: h.find('ring') }, { target: h.find('card') }]);
    expect(h.frames.size).toBe(0);
    h.win.emit('resize');
    h.guide.dismiss(true);
    h.assertClean();
  });

  it('does not cover edge target with long copy in a small window', () => {
    const h = createSpotlightHarness();
    h.win.innerWidth = 260;
    h.win.innerHeight = 160;
    h.first.rect = h.box(200, 12, 40, 25);
    expect(h.guide.start(h.id, [{ target: h.first, title: '窄窗', body: '长说明'.repeat(50) }])).toBe(true);
    const card = h.find('card');
    expect(parseFloat(card.style.top)).toBeGreaterThan(h.first.rect.bottom);
    expect(parseFloat(card.style.top) + card.getBoundingClientRect().height).toBeLessThanOrEqual(h.win.innerHeight);
    h.first.click();
    h.assertClean();
  });

  it('falls back to session memory when localStorage throws', () => {
    const h = createSpotlightHarness();
    Object.defineProperty(h.win, 'localStorage', { get() { throw new Error('denied'); } });
    expect(h.guide.maybeAutoStart(h.id, h.steps)).toBe(true);
    h.guide.dismiss(true);
    expect(h.guide.maybeAutoStart(h.id, h.steps)).toBe(false);
    expect(h.guide.start(h.id, h.steps)).toBe(true);
    expect(h.guide.start('replacement', h.steps)).toBe(true);
    expect(h.doc.body.children).toHaveLength(2);
    h.guide.dismiss(false);
    h.guide.reset(h.id);
    expect(h.guide.maybeAutoStart(h.id, h.steps)).toBe(true);
    h.guide.dismiss(false);
    h.assertClean();
  });
});
