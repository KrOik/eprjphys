// @vitest-environment node
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const JS_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../iframe/src/js');

function createHarness() {
  class Element {
    constructor(tag = 'div') {
      this.tagName = tag;
      this.children = [];
      this.style = {};
      this.handlers = {};
      this.nodes = {};
      this.className = '';
      this.dataset = {};
      this.value = '';
      this.hidden = false;
      this.classList = { contains: (cls) => this.className.split(' ').includes(cls) };
    }

    set innerHTML(html) {
      this.html = html;
      this.children = [];
      this.nodes = {};
      for (const m of html.matchAll(/<button\b([^>]*)>(.*?)<\/button>/g)) {
        const btn = new Element('button');
        const idM = m[1].match(/\bid="([^"]+)"/);
        const actM = m[1].match(/\bdata-empty-action="([^"]+)"/);
        if (idM) {
          btn.id = idM[1];
          this.nodes[`#${btn.id}`] = btn;
        }
        if (actM) {
          this.nodes[`[data-empty-action="${actM[1]}"]`] = btn;
        }
        btn.textContent = m[2];
        this.nodes.button ??= btn;
      }
      if (html.includes('phy-guide-card')) this.nodes['.phy-guide-card'] = new Element();
    }

    setAttribute(key, value) { this[key] = value; }

    focus() { context.document.activeElement = this; }

    scrollIntoView(opts) { this.scrolled = opts.inline; }

    appendChild(el) { this.children.push(el); el.parentElement = this; return el; }

    querySelector(key) { return this.nodes[key] || null; }

    querySelectorAll(key) { return this.nodes[key] || []; }

    addEventListener(type, fn) { this.handlers[type] = fn; }

    click() { this.handlers.click?.(); }
  }

  const host = new Element();
  const canvas = host.appendChild(new Element('canvas'));
  const calls = [];
  const actions = [];
  const select = new Element('select');
  const ui = {
    heatmapCanvas: canvas,
    railSelect: select,
    layerTabs: new Element(),
    stitchField: new Element(),
    legendMin: new Element(),
    legendMax: new Element(),
    chkFieldContours: new Element(),
    stitchDrawer: new Element(),
    banner: new Element(),
  };
  const $ = (id) => ui[id] || host.children.find((el) => el.id === id);
  const overlay = () => $('phyCanvasGuideOverlay');
  const tabs = () => ui.layerTabs.children;
  const mark = (index) => tabs()[index].children[2]?.textContent;
  const state = { rails: [], activeMode: 'drop_mv', activeLayer: null, showHeatmapOverlay: true };
  let ws;
  let blocked = false;
  let workspace = 'physics';

  const context = vm.createContext({
    $,
    state,
    DEFAULT_BRIDGE_URL: 'http://127.0.0.1:49620',
    EDS: {
      reading: (v, d = 2) => (
        v == null || v === '' || !Number.isFinite(Number(v)) ? '—' : Number(v).toFixed(d)
      ),
      currents: (vals, sep = ' / ') => (
        `${vals.map((v) => (v == null || v === '' ? '—' : Number(v).toFixed(2))).join(sep)} A`
      ),
    },
    Router: { current: () => workspace, register: (_id, mod) => { ws = mod; } },
    document: {
      createElement: (tag) => new Element(tag),
      createTextNode: (text) => ({ textContent: text }),
      querySelector: () => (blocked ? new Element() : null),
    },
    getPcbCanvasEngine: () => ({ getPatchHitboxes: () => [], viewport: { width: 90, height: 80 } }),
    getCanvasThemeTokens: () => ({}),
    renderPcbViewport: (_c, { plot }) => (plot ? { hm: plot.hm } : null),
    formatLayerDisplay: (name, label) => label || name,
    hasEda: () => false,
    handleOpenBuiltinDemo: () => actions.push('demo'),
    handleReadCurrentPcb: () => actions.push('read'),
    showBanner: (msg, level) => calls.push([msg, level]),
    scheduleHeatmapRender() {},
    syncRailInputs: () => actions.push('sync'),
    handleAnalyze: (opts) => actions.push(`analyze:${opts.forceRefresh}`),
    switchRightTab: (tab) => actions.push(`tab:${tab}`),
    escapeHtml: String,
    severityBadgeHtml: String,
    normalizeSeverity: String,
    fmtNum: String,
  });

  for (const file of ['physics_heatmap.js', 'physics_inspector.js', 'ws_physics.js']) {
    vm.runInContext(readFileSync(path.join(JS_DIR, file), 'utf8'), context);
  }
  for (const fn of [
    'buildPcbHighlightsFromState',
    'drawRefinementBoxesOverlay',
    'drawLinePatchGeometryOverlay',
    'drawLayoutFindingOverlay',
  ]) {
    context[fn] = () => {};
  }

  function enablePaint() {
    canvas.clientWidth = 90;
    canvas.clientHeight = 80;
    canvas.getContext = () => ({ fillText: () => actions.push('caption') });
  }

  function toolbarGuide() {
    const slot = new Element();
    ws.renderSecondaryActions(slot);
    return slot.children.find((el) => el.id === 'btnPhysicsGuide');
  }

  return {
    Element,
    host,
    canvas,
    calls,
    actions,
    select,
    ui,
    $,
    overlay,
    tabs,
    mark,
    state,
    context,
    getWs: () => ws,
    setBlocked: (v) => { blocked = v; },
    setWorkspace: (v) => { workspace = v; },
    enablePaint,
    toolbarGuide,
  };
}

describe('physics layer navigation and three-step guide', () => {
  it('uses selected network for layer tabs and respects manual selection', () => {
    const h = createHarness();
    h.select.value = 'VDD';
    h.state.boardToken = 'loaded';
    h.state.analysis = { summary: { net: 'OLD', primary_layer: 'A' } };
    h.state.pcbScene = { layers: ['A', 'B', 'C', 'D'].map((name) => ({ name })) };
    h.context.getNetLayerProfile = (net) => {
      expect(net).toBe('VDD');
      return {
        primary_layer: 'B',
        layer_stats: [
          { layer: 'A', pour_area_mm2: 1.25, trace_area_mm2: 0.25, trace_count: 2 },
          { layer: 'B', pour_area_mm2: 5, trace_count: 1 },
          { layer: 'C', pad_count: 1, pad_area_mm2: 0.5 },
        ],
      };
    };

    h.context.renderLayerTabs();
    expect(h.state.activeLayer).toBe('B');
    expect(h.mark(1)).toBe('主');
    expect(h.tabs()[1]['aria-pressed']).toBe('true');
    expect(h.tabs()[3]['aria-label']).toMatch(/无铜/);
    expect(h.tabs()[1].children[2].className).toBe('layer-role-pill');
    expect(h.mark(0)).toBe('●');
    expect(h.tabs()[0].title).toMatch(/1\.50 mm².*2 段/);
    expect(h.mark(2)).toBe('●');
    expect(h.tabs()[3].classList.contains('is-net-empty')).toBe(true);

    h.ui.stitchField.value = '0';
    h.state.stitchReport = {
      maps: [{ layer: 'B', net: 'GND', kind: 'via' }, { layer: 'D', net: 'GND', kind: 'via' }],
    };
    h.tabs()[3].click();
    expect(h.ui.stitchField.value).toBe('1');
    expect(h.state.activeLayer).toBe('D');
    expect(h.state.userPickedLayerNet).toBe('VDD');
    expect(h.overlay().html).toMatch(/当前网络在此层无铜皮·切回主铜层/);

    h.state.analysis.summary = { net: 'VDD', primary_layer: 'A' };
    h.context.renderLayerTabs();
    expect(h.state.activeLayer).toBe('D');
    expect(h.mark(0)).toBe('主');

    h.overlay().querySelector('button').click();
    expect(h.state.activeLayer).toBe('A');
    expect(h.ui.stitchField.value).toBe('');
    expect(h.overlay().hidden).toBe(true);
    expect(h.state.userPickedLayerNet).toBeNull();
    expect(h.host.children).toHaveLength(2);
  });

  it('handles legacy scene and grid-only fallbacks', () => {
    const h = createHarness();
    h.select.value = 'P';
    h.state.boardToken = 'loaded';
    h.state.pcbScene = {
      layers: ['A', 'B', 'C'].map((name) => ({ name })),
      pours: [{
        net: 'P',
        layer: 'A',
        ext: [[0, 0], [3, 0], [3, 2], [0, 2]],
        holes: [[[0.1, 0.1], [2.9, 0.1], [2.9, 1.9], [0.1, 1.9]]],
      }],
      traces: [
        { net: 'P', layer: 'B', w: 1, x1: 0, y1: 0, x2: 1, y2: 0 },
        { net: 'P', layer: 'C', w: 1, x1: 0, y1: 0, x2: 0, y2: 0 },
        { net: 'OTHER', layer: 'C', w: 1, x1: 0, y1: 0, x2: 100, y2: 0 },
      ],
    };
    h.context.renderLayerTabs();
    expect(h.mark(1)).toBe('主');
    expect(h.tabs()[0].title).toMatch(/0\.96 mm²/);
    expect(h.tabs()[2].classList.contains('is-net-empty')).toBe(true);

    h.state.rails = [{ net: 'P', primary_layer: 'A', layer_stats: [{ layer: 'A', trace_count: 1 }] }];
    h.context.renderLayerTabs();
    expect(h.mark(0)).toBe('主');
    expect(h.tabs()[1].classList.contains('is-net-empty')).toBe(true);

    h.state.pcbScene = null;
    h.state.rails = [];
    h.state.analysis = {
      summary: { net: 'P' },
      heatmaps: [
        { layer: 'A', drop_mv: [0, null], dx_mm: 0.25 },
        { layer: 'B', drop_mv: [null, null] },
        { layer: 'C', active_cells: 2, dx_mm: 0.5 },
      ],
    };
    h.context.renderLayerTabs();
    expect(h.mark(0)).toBe('●');
    expect(h.tabs()[1].classList.contains('is-net-empty')).toBe(true);
    expect(h.mark(2)).toBe('主');

    h.state.analysis.summary.net = 'OLD';
    h.context.renderLayerTabs();
    expect(h.tabs().every((t) => !t.classList.contains('is-net-empty'))).toBe(true);
    expect(h.mark(2)).toBeUndefined();
  });

  it('keeps through pads and empty layers for scene and analysis-only boards', () => {
    const h = createHarness();
    h.select.value = 'P';
    h.state.boardToken = 'loaded';
    h.state.analysis = { summary: { net: 'P' }, layers: ['F', 'I', 'B'], heatmaps: [{ layer: 'F', drop_mv: [0] }] };
    h.state.rails = [{
      net: 'P',
      primary_layer: 'B',
      layer_stats: [
        { layer: 'B', trace_count: 1, trace_area_mm2: 2 },
        { layer: 'F', trace_count: 1, trace_area_mm2: 0.1 },
      ],
    }];
    h.context.renderLayerTabs();
    expect(h.tabs()).toHaveLength(3);
    expect(h.mark(2)).toBe('主');
    expect(h.tabs()[1].classList.contains('is-net-empty')).toBe(true);

    h.state.pcbScene = {
      layers: ['F', 'I', 'B'],
      pads: [
        { net: 'P', layer: 'Through', w: 1, h: 1 },
        { net: 'P', layer: 'Multi-Layer', w: 1, h: 2 },
        { net: 'P', layer: 'B', w: 2, h: 2 },
        { net: 'OLD', layer: 'I', w: 100, h: 100 },
      ],
    };
    h.state.rails = [{ net: 'P', layer_stats: [] }];
    h.context.renderLayerTabs();
    expect(h.mark(2)).toBe('主');
    expect(h.mark(0)).toBe('●');
    expect(h.tabs()[0].title).toMatch(/焊盘 2 个/);
    expect(h.tabs()[2].title).toMatch(/焊盘 3 个/);
    expect(h.tabs()[1].classList.contains('is-net-empty')).toBe(true);

    h.state.pcbScene.pads.push({
      net: 'P',
      layer: 'I',
      drill: 1,
      w: 1,
      h: 1,
      copper: [{ ext: [[0, 0], [4, 0], [4, 3], [0, 3]], holes: [[[0, 0], [1, 0], [1, 1], [0, 1]]] }],
    });
    h.context.renderLayerTabs();
    expect(h.mark(1)).toBe('主');
    expect(h.tabs()[1].title).toMatch(/焊盘 1 个/);
    expect(h.tabs()[0].title).toMatch(/焊盘 2 个/);
    expect(h.tabs().every((t) => !t.classList.contains('is-net-empty'))).toBe(true);
  });

  it('calls existing actions from canvas intro without duplicate mounts', () => {
    const h = createHarness();
    h.enablePaint();
    h.context.renderHeatmap();
    const sync = h.overlay().querySelector('#btnPhyGuideSync');
    const demo = h.overlay().querySelector('#btnPhyGuideDemo');
    expect(h.overlay().html).toMatch(/data-engine-ready="false".*计算引擎未连接/);
    h.context.renderHeatmap();
    expect(h.overlay().querySelector('#btnPhyGuideSync')).toBe(sync);
    expect(h.host.children).toHaveLength(2);
    expect(h.actions).toEqual([]);
    demo.click();
    expect(h.actions).toEqual([]);

    h.state.connected = true;
    h.ui.btnPhysicsPrimary = { click: () => h.actions.push('primary') };
    sync.click();
    demo.click();
    expect(h.actions).toEqual(['primary', 'demo']);

    h.state.boardToken = 'loaded';
    h.context.renderLayerTabs();
    expect(h.overlay().hidden).toBe(true);
  });

  it('starts tour on first real plot, supports manual replay, and falls back to banner', () => {
    const h = createHarness();
    h.enablePaint();
    h.state.boardToken = 'loaded';
    h.state.activeLayer = 'Top';
    const hm = { layer: 'Top', drop_mv: [null, null] };
    h.state.analysis = { summary: { net: 'P' }, heatmaps: [hm] };
    const tour = [];
    h.context.EDS.SpotlightGuide = {
      maybeAutoStart(id, steps) {
        tour.push(['auto', id, ...steps.map((x) => x.target)]);
        return true;
      },
      start(id, steps) {
        tour.push(['manual', id, steps.length]);
        return true;
      },
    };
    h.context.renderHeatmap();
    hm.drop_mv[0] = 0;
    h.setWorkspace('review');
    h.context.renderHeatmap();
    h.setWorkspace('physics');
    h.setBlocked(true);
    h.context.renderHeatmap();
    expect(tour).toHaveLength(0);

    h.setBlocked(false);
    h.context.renderHeatmap();
    h.context.renderHeatmap();
    h.state.analysis = { ...h.state.analysis };
    h.context.renderHeatmap();
    expect(tour).toEqual([['auto', 'physics_v1', '#railQuickBar', '#layerTabs', '.ws-phy-hero']]);

    const guide = h.toolbarGuide();
    expect(guide.textContent).toBe('快速引导');
    guide.click();
    expect(tour[1]).toEqual(['manual', 'physics_v1', 3]);

    delete h.context.EDS.SpotlightGuide;
    guide.click();
    expect(h.calls[0][0]).toMatch(/选电源网络.*主铜层.*双击热点/);
  });

  it('does not replace a solver warning with standalone guide banner', () => {
    const h = createHarness();
    h.enablePaint();
    delete h.context.EDS.SpotlightGuide;
    h.state.boardToken = 'loaded';
    h.state.activeLayer = 'Top';
    h.state.analysis = { summary: { net: 'P' }, heatmaps: [{ layer: 'Top', drop_mv: [0] }] };
    h.ui.banner.className = 'banner show warn';
    h.context.renderHeatmap();
    expect(h.calls).toHaveLength(0);

    h.ui.banner.className = 'banner';
    h.state.analysis = { ...h.state.analysis };
    h.context.renderHeatmap();
    h.context.renderHeatmap();
    expect(h.calls).toHaveLength(1);
    expect(h.calls[0][1]).toBe('info');

    h.toolbarGuide().click();
    expect(h.calls).toHaveLength(2);
  });

  it('shares selection between rail rows and deep links without double-solving', () => {
    const h = createHarness();
    const ws = h.getWs();
    h.select.value = 'A';
    h.select.options = [{ value: 'A' }, { value: 'B' }];
    h.state.railScanSort = { key: 'rank', dir: 'asc' };
    h.state.railScanReport = { rails: [{ net: 'B', rank: 1, health_level: 'ok' }] };
    const row = new h.Element('tr');
    row.getAttribute = (name) => (name === 'data-rail-net' ? 'B' : null);
    const body = new h.Element();
    body.querySelectorAll = (key) => (key === 'tr[data-rail-net]' ? [row] : []);
    h.context.selectPhysicsRail = (net) => h.actions.push(`select:${net}`);
    h.context.renderRailsScanTab(body);
    row.click();
    const link = { net: 'B' };
    ws.render(null, {}, link);
    ws.render(null, {}, link);
    ws.render(null, {}, { net: 'missing' });
    expect(h.actions).toEqual(['tab:overview', 'select:B', 'select:B']);

    delete h.context.selectPhysicsRail;
    h.actions.length = 0;
    ws.render(null, {}, { net: 'B' });
    expect(h.select.value).toBe('B');
    row.click();
    expect(h.actions).toEqual(['sync', 'analyze:false', 'tab:overview', 'sync', 'analyze:false']);
  });

  it('scrolls overflowing layer tabs to follow selection and preserves keyboard focus', () => {
    const h = createHarness();
    h.select.value = 'P';
    h.state.boardToken = 'loaded';
    h.state.boardSummary = { layers: Array.from({ length: 16 }, (_, i) => `L${i + 1}`) };
    h.state.rails = [{ net: 'P', primary_layer: 'L16', layer_stats: [{ layer: 'L16', trace_count: 1 }] }];
    h.ui.layerTabs.clientWidth = 300;
    h.ui.layerTabs.scrollWidth = 1400;
    h.context.renderLayerTabs();
    expect(h.tabs()[15].scrolled).toBe('nearest');
    expect(h.context.document.activeElement).toBeUndefined();

    h.context.document.activeElement = { closest: () => h.ui.layerTabs };
    h.tabs()[14].click();
    expect(h.tabs()[14].scrolled).toBe('nearest');
    expect(h.context.document.activeElement).toBe(h.tabs()[14]);
    expect(h.tabs()[14]['aria-pressed']).toBe('true');

    h.context.document.activeElement = { closest: () => h.overlay() };
    h.overlay().querySelector('button').click();
    expect(h.context.document.activeElement).toBe(h.tabs()[15]);
    expect(h.tabs()[15].scrolled).toBe('nearest');
  });
});
