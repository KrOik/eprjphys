import { readFileSync } from 'node:fs';
import { beforeEach, describe, expect, test } from 'vitest';

const read = rel => readFileSync(new URL(rel, import.meta.url), 'utf8');

function loadEds() {
  const source = read('../iframe/src/js/components.js');
  const factory = new Function(source + '\nreturn EDS;');
  return factory();
}

function makeSplitterDom({ width = 0, height = 0, attrs = {} } = {}) {
  const container = document.createElement('div');
  const target = document.createElement('div');
  const handle = document.createElement('div');
  for (const [k, v] of Object.entries(attrs)) {
    handle.setAttribute(k, v);
  }
  Object.defineProperty(target, 'offsetWidth', { configurable: true, get: () => width });
  Object.defineProperty(target, 'offsetHeight', { configurable: true, get: () => height });
  target.getBoundingClientRect = () => ({
    x: 0, y: 0, left: 0, top: 0, right: width, bottom: height, width, height, toJSON() {},
  });
  container.appendChild(target);
  container.appendChild(handle);
  document.body.appendChild(container);
  return { container, target, handle };
}

beforeEach(() => {
  document.body.innerHTML = '';
  window.localStorage.clear();
});

describe('EDS.attachSplitter ARIA range, label, and keyboard contract', () => {
  test('sets aria-valuemin, aria-valuemax, and initial aria-valuenow on attach without localStorage', () => {
    const EDS = loadEds();
    const { target, handle } = makeSplitterDom({ width: 280 });
    EDS.attachSplitter(handle, {
      direction: 'horizontal',
      targetEl: target,
      min: 180,
      max: 420,
      label: '调整侧栏宽度',
    });

    expect(handle.getAttribute('role')).toBe('separator');
    expect(handle.getAttribute('aria-orientation')).toBe('vertical');
    expect(handle.getAttribute('tabindex')).toBe('0');
    expect(handle.getAttribute('aria-label')).toBe('调整侧栏宽度');
    expect(handle.getAttribute('aria-valuemin')).toBe('180');
    expect(handle.getAttribute('aria-valuemax')).toBe('420');
    expect(handle.getAttribute('aria-valuenow')).toBe('280');
  });

  test('falls back to defaultSize or min when attached while hidden (offsetWidth === 0)', () => {
    const EDS = loadEds();

    const a = makeSplitterDom({ width: 0 });
    EDS.attachSplitter(a.handle, {
      direction: 'horizontal',
      targetEl: a.target,
      min: 180,
      max: 420,
      defaultSize: 268,
    });
    expect(a.handle.getAttribute('aria-valuemin')).toBe('180');
    expect(a.handle.getAttribute('aria-valuemax')).toBe('420');
    expect(a.handle.getAttribute('aria-valuenow')).toBe('268');

    const b = makeSplitterDom({ width: 0 });
    EDS.attachSplitter(b.handle, {
      direction: 'vertical',
      targetEl: b.target,
      min: 96,
      max: 360,
    });
    expect(b.handle.getAttribute('aria-valuemin')).toBe('96');
    expect(b.handle.getAttribute('aria-valuemax')).toBe('360');
    expect(b.handle.getAttribute('aria-valuenow')).toBe('96');
  });

  test('refreshes aria-valuemin, aria-valuemax, and aria-valuenow on resize and reset', () => {
    const EDS = loadEds();
    let maxVal = 500;
    const { target, handle } = makeSplitterDom({ width: 250 });
    const api = EDS.attachSplitter(handle, {
      direction: 'horizontal',
      targetEl: target,
      cssVar: '--test-pane-w',
      min: 150,
      max: () => maxVal,
      storageKey: 'test.split.aria',
    });

    expect(handle.getAttribute('aria-valuemax')).toBe('500');
    expect(handle.getAttribute('aria-valuenow')).toBe('250');

    maxVal = 620;
    api.setSize(400, true);
    expect(target.style.getPropertyValue('--test-pane-w')).toBe('400px');
    expect(handle.getAttribute('aria-valuemin')).toBe('150');
    expect(handle.getAttribute('aria-valuemax')).toBe('620');
    expect(handle.getAttribute('aria-valuenow')).toBe('400');
    expect(window.localStorage.getItem('test.split.aria')).toBe('400');

    maxVal = 540;
    api.reset();
    expect(target.style.getPropertyValue('--test-pane-w')).toBe('');
    expect(window.localStorage.getItem('test.split.aria')).toBeNull();
    expect(handle.getAttribute('aria-valuemin')).toBe('150');
    expect(handle.getAttribute('aria-valuemax')).toBe('540');
    expect(handle.getAttribute('aria-valuenow')).toBe('250');
  });

  test('supports Arrow keys, Home, End, and Enter with inverted right-side splitters', () => {
    const EDS = loadEds();
    let curW = 268;
    const container = document.createElement('div');
    const target = document.createElement('div');
    const pane = document.createElement('div');
    const handle = document.createElement('div');
    Object.defineProperty(pane, 'offsetWidth', { configurable: true, get: () => curW });
    pane.getBoundingClientRect = () => ({
      x: 0, y: 0, left: 0, top: 0, right: curW, bottom: 400, width: curW, height: 400, toJSON() {},
    });
    container.append(target, pane, handle);
    document.body.appendChild(container);

    EDS.attachSplitter(handle, {
      direction: 'horizontal',
      targetEl: target,
      sizeEl: pane,
      cssVar: '--silk-right-w',
      invert: true,
      min: 180,
      max: 420,
      defaultSize: 268,
      onResize: () => {},
    });

    const press = (key, extra = {}) => {
      const ev = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...extra });
      handle.dispatchEvent(ev);
      const px = parseInt(target.style.getPropertyValue('--silk-right-w'), 10);
      if (Number.isFinite(px)) curW = px;
      return ev;
    };

    // Inverted right splitter: ArrowLeft widens, ArrowRight narrows.
    press('ArrowLeft');
    expect(curW).toBe(284);
    expect(handle.getAttribute('aria-valuenow')).toBe('284');

    press('ArrowRight', { shiftKey: true });
    expect(curW).toBe(244);
    expect(handle.getAttribute('aria-valuenow')).toBe('244');

    // Home jumps to min, End jumps to max, Enter resets to defaultSize.
    press('Home');
    expect(curW).toBe(180);
    expect(handle.getAttribute('aria-valuenow')).toBe('180');

    press('End');
    expect(curW).toBe(420);
    expect(handle.getAttribute('aria-valuenow')).toBe('420');

    press('Enter');
    expect(curW).toBe(268);
    expect(handle.getAttribute('aria-valuenow')).toBe('268');
  });

  test('resolves aria-label from existing attribute, cfg.label, cleaned title, or fallback', () => {
    const EDS = loadEds();

    const preset = makeSplitterDom({ width: 200, attrs: { 'aria-label': '已有标签', title: '拖动调整其他' } });
    EDS.attachSplitter(preset.handle, { targetEl: preset.target, label: '覆盖标签' });
    expect(preset.handle.getAttribute('aria-label')).toBe('已有标签');

    const fromOpt = makeSplitterDom({ width: 200, attrs: { title: '拖动调整标题（双击恢复默认）' } });
    EDS.attachSplitter(fromOpt.handle, { targetEl: fromOpt.target, label: '显式标签' });
    expect(fromOpt.handle.getAttribute('aria-label')).toBe('显式标签');

    const fromTitle = makeSplitterDom({ width: 200, attrs: { title: '拖动调整热图与列表高度（双击恢复默认）' } });
    EDS.attachSplitter(fromTitle.handle, { targetEl: fromTitle.target, direction: 'vertical' });
    expect(fromTitle.handle.getAttribute('aria-label')).toBe('调整热图与列表高度');

    const fallback = makeSplitterDom({ width: 200 });
    EDS.attachSplitter(fallback.handle, { targetEl: fallback.target, direction: 'horizontal' });
    expect(fallback.handle.getAttribute('aria-label')).toBe('调整面板宽度');
  });

  test('silkscreen_workbench uses invert: isRight and no pointer-only fallback', () => {
    const src = read('../iframe/src/js/silkscreen_workbench.js');
    expect(src).toContain('invert: isRight');
    expect(src).not.toContain('reverse: isRight');
    expect(src).not.toContain("handle.addEventListener('pointerdown'");
  });
});
