import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';

const read = rel => readFileSync(new URL(rel, import.meta.url), 'utf8');
const stylesSource = read('../iframe/src/js/topology_styles.js');
const layoutSource = read('../iframe/src/js/topology_layout.js');
const blocksSource = read('../iframe/src/js/topology_blocks.js');
const graphSource = read('../iframe/src/js/topology_graph.js');

const LIGHT_TOKENS = {
  '--bg-canvas': '#ffffff',
  '--bg-header': '#f3f4f6',
  '--bg-recessed': '#f8fafc',
  '--border-seam': '#e2e8f0',
  '--border-control-hi': '#94a3b8',
  '--text-primary': '#111827',
  '--text-secondary': '#4b5563',
  '--text-muted': '#9ca3af',
  '--accent-fg': '#2563eb',
  '--accent-subtle': 'rgba(37,99,235,0.12)',
  '--int-selected-bg': '#dbeafe',
  '--series-1': '#2563eb',
  '--series-2': '#0d9488',
  '--series-3': '#d97706',
  '--series-4': '#dc2626',
  '--series-5': '#7c3aed',
  '--series-6': '#059669',
  '--fs-meta': '10px',
  '--font-ui': 'sans-serif',
};

const DARK_TOKENS = {
  ...LIGHT_TOKENS,
  '--bg-canvas': '#0f172a',
  '--bg-header': '#1e293b',
  '--bg-recessed': '#111827',
  '--border-seam': '#334155',
  '--border-control-hi': '#64748b',
  '--text-primary': '#f8fafc',
  '--text-secondary': '#cbd5e1',
  '--text-muted': '#64748b',
  '--accent-fg': '#60a5fa',
  '--font-ui': 'monospace',
};

function createMockContext(canvas, charWidth = 7) {
  const ops = [];
  const state = {
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    globalAlpha: 1,
    font: '10px sans-serif',
    textAlign: 'left',
    textBaseline: 'alphabetic',
    translateX: 0,
    translateY: 0,
  };
  const stack = [];
  const counts = {
    fillRect: 0,
    strokeRect: 0,
    stroke: 0,
    fillText: 0,
    measureText: 0,
    createPattern: 0,
    drawImage: 0,
  };
  const ctx = {
    canvas,
    get fillStyle() { return state.fillStyle; },
    set fillStyle(v) { state.fillStyle = v; },
    get strokeStyle() { return state.strokeStyle; },
    set strokeStyle(v) { state.strokeStyle = v; },
    get lineWidth() { return state.lineWidth; },
    set lineWidth(v) { state.lineWidth = v; },
    get globalAlpha() { return state.globalAlpha; },
    set globalAlpha(v) { state.globalAlpha = v; },
    get font() { return state.font; },
    set font(v) { state.font = v; },
    get textAlign() { return state.textAlign; },
    set textAlign(v) { state.textAlign = v; },
    get textBaseline() { return state.textBaseline; },
    set textBaseline(v) { state.textBaseline = v; },
    setTransform: vi.fn(),
    clearRect: vi.fn(),
    save() { stack.push({ ...state }); },
    restore() { Object.assign(state, stack.pop() || {}); },
    translate(x, y) {
      state.translateX += x;
      state.translateY += y;
      ops.push({ op: 'translate', x, y });
    },
    scale: vi.fn(),
    setLineDash: vi.fn(),
    beginPath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    closePath: vi.fn(),
    arc: vi.fn(),
    fill: vi.fn(),
    stroke() {
      counts.stroke++;
      ops.push({ op: 'stroke', strokeStyle: state.strokeStyle });
    },
    fillRect(x, y, w, h) {
      counts.fillRect++;
      ops.push({
        op: 'fillRect',
        x,
        y,
        w,
        h,
        fillStyle: state.fillStyle,
        tx: state.translateX,
        ty: state.translateY,
      });
    },
    strokeRect(x, y, w, h) {
      counts.strokeRect++;
      ops.push({ op: 'strokeRect', x, y, w, h, strokeStyle: state.strokeStyle });
    },
    fillText(text, x, y, maxWidth) {
      counts.fillText++;
      ops.push({ op: 'fillText', text, x, y, maxWidth, font: state.font, fillStyle: state.fillStyle, align: state.textAlign });
    },
    measureText(text) {
      counts.measureText++;
      // Deterministic width: CJK characters slightly wider than ASCII.
      let width = 0;
      for (const ch of String(text)) {
        width += ch.charCodeAt(0) > 255 ? charWidth * 1.4 : charWidth;
      }
      return { width };
    },
    createPattern(tile, repetition) {
      counts.createPattern++;
      const pat = { __pattern: true, width: tile.width, height: tile.height, repetition, tile };
      ops.push({ op: 'createPattern', width: tile.width, height: tile.height, repetition });
      return pat;
    },
    drawImage(source, x, y, w, h) {
      counts.drawImage++;
      ops.push({ op: 'drawImage', source, x, y, w, h });
    },
    __ops: ops,
    __counts: counts,
    __reset() {
      ops.length = 0;
      for (const k of Object.keys(counts)) counts[k] = 0;
    },
  };
  return ctx;
}

function makeNode(refdes, overrides = {}) {
  return {
    refdes,
    kind: 'mcu_soc',
    category_zh: '微控制器',
    model: 'STM32H743',
    footprint: 'LQFP100',
    input_ports: [],
    output_ports: [],
    bidir_ports: [],
    power_ports: [],
    ...overrides,
  };
}

function makeEdge(id, sourceRef, targetRef, overrides = {}) {
  return {
    edge_id: id,
    source_ref: sourceRef,
    target_ref: targetRef,
    domain: 'data',
    direction: 'forward',
    label: 'SPI_' + id,
    nets: ['NET_' + id],
    pin_pairs: [],
    component_counts: { series: 0, shunt: 0 },
    ...overrides,
  };
}

function buildHarness({ width = 960, height = 640, mapWidth = 180, mapHeight = 120, charWidth = 7 } = {}) {
  document.documentElement.setAttribute('data-theme', 'light');
  document.body.innerHTML = `
    <div id="topoTools"></div>
    <canvas id="topoGraphCanvas"></canvas>
    <canvas id="topoMap"></canvas>
    <div id="topoHover" hidden></div>
    <span id="topoZoom"></span>
    <div id="topoDisplayMenu">
      <input id="topoGrid" type="checkbox" checked>
      <input id="topoNames" type="checkbox" checked>
      <input id="topoPassives" type="checkbox" checked>
      <input id="topoPorts" type="checkbox" checked>
      <input id="topoVertical" type="checkbox">
      <input id="topoHorizontal" type="checkbox" checked>
      <input id="topoGroup" type="checkbox">
      <input id="topoBlocks" type="checkbox">
    </div>
    <button id="btnTopoSelect" type="button"></button>
    <button id="btnTopoPan" type="button"></button>
    <button id="btnTopoBox" type="button"></button>
    <button id="btnTopoMinus" type="button"></button>
    <button id="btnTopoPlus" type="button"></button>
    <button id="btnTopoReset" type="button"></button>
  `;

  const mainCanvas = document.getElementById('topoGraphCanvas');
  const mapCanvas = document.getElementById('topoMap');
  const tools = document.getElementById('topoTools');
  Object.defineProperty(tools, 'offsetHeight', { configurable: true, get: () => 32 });

  const sizeState = { width, height, mapWidth, mapHeight };
  Object.defineProperty(mainCanvas, 'clientWidth', { configurable: true, get: () => sizeState.width });
  Object.defineProperty(mainCanvas, 'clientHeight', { configurable: true, get: () => sizeState.height });
  Object.defineProperty(mapCanvas, 'clientWidth', { configurable: true, get: () => sizeState.mapWidth });
  Object.defineProperty(mapCanvas, 'clientHeight', { configurable: true, get: () => sizeState.mapHeight });
  Object.defineProperty(mapCanvas, 'offsetLeft', { configurable: true, get: () => sizeState.width - sizeState.mapWidth - 12 });
  Object.defineProperty(mapCanvas, 'offsetTop', { configurable: true, get: () => sizeState.height - sizeState.mapHeight - 12 });
  mainCanvas.setPointerCapture = vi.fn();
  mapCanvas.setPointerCapture = vi.fn();

  const ctxMap = new WeakMap();
  const offscreenContexts = [];
  const mainCtx = createMockContext(mainCanvas, charWidth);
  const miniCtx = createMockContext(mapCanvas, charWidth);
  ctxMap.set(mainCanvas, mainCtx);
  ctxMap.set(mapCanvas, miniCtx);

  const origGetContext = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function getContext(type) {
    if (type !== '2d') return origGetContext?.call(this, type) ?? null;
    if (!ctxMap.has(this)) {
      const offCtx = createMockContext(this, charWidth);
      ctxMap.set(this, offCtx);
      offscreenContexts.push(offCtx);
    }
    return ctxMap.get(this);
  };

  let rafQueue = [];
  let rafId = 1;
  const origRaf = globalThis.requestAnimationFrame;
  globalThis.requestAnimationFrame = cb => {
    const id = rafId++;
    rafQueue.push(cb);
    return id;
  };
  const flushFrames = () => {
    let guard = 0;
    while (rafQueue.length && guard++ < 20) {
      const batch = rafQueue;
      rafQueue = [];
      for (const cb of batch) cb(performance.now());
    }
  };

  const origResizeObserver = globalThis.ResizeObserver;
  globalThis.ResizeObserver = class {
    observe() {}
    disconnect() {}
  };

  let computedStyleCalls = 0;
  const getComputedStyleSpy = vi.fn(() => {
    computedStyleCalls++;
    const tokens = document.documentElement.getAttribute('data-theme') === 'dark' ? DARK_TOKENS : LIGHT_TOKENS;
    return {
      getPropertyValue(prop) {
        return tokens[prop] || '';
      },
    };
  });

  const busListeners = new Map();
  const Bus = {
    on(evt, fn) {
      if (!busListeners.has(evt)) busListeners.set(evt, []);
      busListeners.get(evt).push(fn);
    },
    emit(evt, payload) {
      for (const fn of busListeners.get(evt) || []) fn(payload);
    },
  };
  const EpTelemetry = { recordCanvasInteraction: vi.fn() };
  const EpWatermark = { stampCanvasTile: vi.fn() };
  const $ = id => document.getElementById(id);
  const onSelect = vi.fn();
  const onExpand = vi.fn();

  const bundle = [
    stylesSource,
    layoutSource,
    blocksSource,
    graphSource,
    'return { TopologyStyles, TopologyGraph, topologyLayout };',
  ].join('\n');

  const env = {
    $,
    Bus,
    EpTelemetry,
    EpWatermark,
    getComputedStyle: getComputedStyleSpy,
    window,
    document,
    MutationObserver,
    ResizeObserver: globalThis.ResizeObserver,
    requestAnimationFrame: globalThis.requestAnimationFrame,
  };
  const exported = new Function(...Object.keys(env), bundle)(...Object.values(env));
  const graph = exported.TopologyGraph(mainCanvas, onSelect, onExpand);

  const panBy = (dxDelta, dyDelta) => {
    mainCanvas.dispatchEvent(Object.assign(new Event('pointerdown'), { button: 0, pointerId: 1, offsetX: 100, offsetY: 100 }));
    mainCanvas.dispatchEvent(Object.assign(new Event('pointermove'), { pointerId: 1, offsetX: 100 + dxDelta, offsetY: 100 + dyDelta }));
    mainCanvas.dispatchEvent(Object.assign(new Event('pointerup'), { button: 0, pointerId: 1, offsetX: 100 + dxDelta, offsetY: 100 + dyDelta }));
    flushFrames();
  };

  const cleanup = () => {
    HTMLCanvasElement.prototype.getContext = origGetContext;
    globalThis.requestAnimationFrame = origRaf;
    globalThis.ResizeObserver = origResizeObserver;
  };

  return {
    graph,
    TopologyStyles: exported.TopologyStyles,
    mainCanvas,
    mapCanvas,
    mainCtx,
    miniCtx,
    offscreenContexts,
    sizeState,
    onSelect,
    onExpand,
    flushFrames,
    panBy,
    getComputedStyleSpy,
    getComputedStyleCalls: () => computedStyleCalls,
    resetComputedStyleCalls: () => { computedStyleCalls = 0; },
    cleanup,
  };
}

let activeHarness = null;

beforeEach(() => {
  document.body.replaceChildren();
});

afterEach(() => {
  if (activeHarness) {
    activeHarness.cleanup();
    activeHarness = null;
  }
});

test('caches theme CSS tokens across pan/zoom frames and invalidates on data-theme change', async () => {
  const h = (activeHarness = buildHarness());
  const nodes = [makeNode('U1'), makeNode('U2', { kind: 'connector', category_zh: '连接器' })];
  const edges = [makeEdge('E1', 'U1', 'U2')];
  h.graph.layout(nodes, edges, []);
  h.flushFrames();

  expect(h.getComputedStyleCalls()).toBe(1);
  const lightFill = h.mainCtx.__ops.find(o => o.op === 'fillRect' && o.x === 0 && o.y === 0)?.fillStyle;
  expect(lightFill).toBe(LIGHT_TOKENS['--bg-canvas']);

  // Multiple pan/zoom frames must not call getComputedStyle again.
  h.panBy(-45, -30);
  h.panBy(60, 25);
  document.getElementById('btnTopoPlus').click();
  h.flushFrames();
  expect(h.getComputedStyleCalls()).toBe(1);

  // Switching data-theme triggers MutationObserver -> invalidates cache and re-reads tokens.
  h.mainCtx.__reset();
  document.documentElement.setAttribute('data-theme', 'dark');
  await Promise.resolve();
  h.flushFrames();

  expect(h.getComputedStyleCalls()).toBe(2);
  const darkFill = h.mainCtx.__ops.find(o => o.op === 'fillRect' && o.x === 0 && o.y === 0)?.fillStyle;
  expect(darkFill).toBe(DARK_TOKENS['--bg-canvas']);
});

test('tiles dot grid with a single fillRect per frame and normalizes negative pan offsets', () => {
  const h = (activeHarness = buildHarness({ width: 1200, height: 800 }));
  const nodes = [makeNode('U1'), makeNode('U2')];
  const edges = [makeEdge('E1', 'U1', 'U2')];
  h.graph.layout(nodes, edges, []);
  h.flushFrames();

  const initialGridDraws = h.mainCtx.__ops.filter(o => o.op === 'fillRect' && o.fillStyle?.__pattern);
  expect(initialGridDraws).toHaveLength(1);
  expect(h.mainCtx.__counts.createPattern).toBe(1);

  // Pan by a large negative offset; pattern should be reused and translation normalized into [0, step).
  h.mainCtx.__reset();
  h.panBy(-537, -419);

  expect(h.mainCtx.__counts.createPattern).toBe(0);
  const panGridDraws = h.mainCtx.__ops.filter(o => o.op === 'fillRect' && o.fillStyle?.__pattern);
  expect(panGridDraws).toHaveLength(1);
  const draw = panGridDraws[0];
  const step = draw.fillStyle.width;
  expect(draw.tx).toBeGreaterThanOrEqual(0);
  expect(draw.tx).toBeLessThan(step);
  expect(draw.ty).toBeGreaterThanOrEqual(0);
  expect(draw.ty).toBeLessThan(step);
  expect(draw.x).toBeCloseTo(-draw.tx, 6);
  expect(draw.y).toBeCloseTo(-draw.ty, 6);
  expect(draw.w).toBe(1200);
  expect(draw.h).toBe(800);

  // Zooming so step changes rebuilds the tile pattern once.
  h.mainCtx.__reset();
  document.getElementById('btnTopoPlus').click();
  h.flushFrames();
  expect(h.mainCtx.__counts.createPattern).toBe(1);
});

test('binary-search label truncation matches linear truncation exactly and memoizes across pan frames', () => {
  const h = (activeHarness = buildHarness({ charWidth: 7 }));
  const longModel = 'STM32H743VIT6_SUPER_LONG_PART_NUMBER_REV_A_2026';
  const cjkModel = '高精度同步降压稳压器模块_测试长标签_1234567890';
  const nodes = [
    makeNode('U1', { model: longModel }),
    makeNode('U2', { model: cjkModel, category_zh: '降压转换器' }),
  ];
  const edges = [makeEdge('E1', 'U1', 'U2', { label: 'QSPI_SUPER_LONG_BUS_LABEL_0123456789' })];
  h.graph.layout(nodes, edges, []);
  h.flushFrames();

  const referenceTruncate = (text, max) => {
    const measure = s => h.mainCtx.measureText(s).width;
    let s = text;
    if (measure(s) > max) {
      while (s.length && measure(s + '…') > max) s = s.slice(0, -1);
      s += '…';
    }
    return s;
  };

  // Every truncated text painted by label() must fit and match the linear reference.
  const painted = h.mainCtx.__ops.filter(o => o.op === 'fillText' && o.text.endsWith('…'));
  expect(painted.length).toBeGreaterThan(0);
  for (const op of painted) {
    const source = [longModel, cjkModel, 'QSPI_SUPER_LONG_BUS_LABEL_0123456789']
      .find(src => src.startsWith(op.text.slice(0, -1)));
    if (source) {
      const actualWidth = h.mainCtx.measureText(op.text).width;
      const nextChar = source.slice(0, op.text.length);
      const nextWidth = h.mainCtx.measureText(nextChar + '…').width;
      // The chosen prefix fits within some max < nextWidth, so referenceTruncate at actualWidth matches exactly.
      expect(referenceTruncate(source, actualWidth)).toBe(op.text);
      expect(nextWidth).toBeGreaterThan(actualWidth);
    }
  }

  // Pan frame should hit labelCache so measureText drops sharply vs initial cold frame.
  const coldMeasures = h.mainCtx.__counts.measureText;
  h.mainCtx.__reset();
  h.panBy(20, 15);
  const warmMeasures = h.mainCtx.__counts.measureText;
  expect(warmMeasures).toBeLessThan(coldMeasures);
});

test('caches static minimap bitmap on pan/zoom and invalidates on selection, style, theme, and resize', async () => {
  const h = (activeHarness = buildHarness({ mapWidth: 180, mapHeight: 120 }));
  const nodes = [makeNode('U1'), makeNode('U2'), makeNode('U3')];
  const edges = [makeEdge('E1', 'U1', 'U2'), makeEdge('E2', 'U2', 'U3')];
  h.graph.layout(nodes, edges, []);
  h.flushFrames();

  // Offscreen minimap buffer is the canvas drawn with stroke + fillRect for wires/boxes.
  const findMiniBufferCtx = () => h.offscreenContexts.find(c => c.__counts.stroke > 0);
  const miniBuf = findMiniBufferCtx();
  expect(miniBuf).toBeDefined();
  expect(miniBuf.__counts.stroke).toBe(1);
  expect(miniBuf.__counts.fillRect).toBe(nodes.length);
  expect(h.miniCtx.__counts.drawImage).toBe(1);
  expect(h.miniCtx.__counts.stroke).toBe(0);

  // Panning and zooming must reuse the cached minimap bitmap (0 static redraws, 1 blit per frame).
  miniBuf.__reset();
  h.miniCtx.__reset();
  h.panBy(-40, 25);
  expect(miniBuf.__counts.stroke).toBe(0);
  expect(miniBuf.__counts.fillRect).toBe(0);
  expect(h.miniCtx.__counts.drawImage).toBe(1);

  document.getElementById('btnTopoPlus').click();
  h.flushFrames();
  expect(miniBuf.__counts.stroke).toBe(0);
  expect(miniBuf.__counts.fillRect).toBe(0);
  expect(h.miniCtx.__counts.drawImage).toBe(2);

  // Selection change must invalidate and repaint selected box in selection color.
  miniBuf.__reset();
  h.graph.highlight(['U1'], ['E1']);
  h.flushFrames();
  expect(miniBuf.__counts.stroke).toBe(1);
  expect(miniBuf.__counts.fillRect).toBe(nodes.length);
  const selColor = LIGHT_TOKENS[h.TopologyStyles.current.selection] || h.TopologyStyles.current.selection;
  expect(miniBuf.__ops.some(o => o.op === 'fillRect' && o.fillStyle === selColor)).toBe(true);

  // Updating TopologyStyles.current.selection must also invalidate minimap bitmap.
  miniBuf.__reset();
  const cfg = h.TopologyStyles.normalize();
  const draft = h.TopologyStyles.editable(cfg);
  draft.selection = '#FF00AA';
  h.TopologyStyles.preview(cfg);
  h.graph.requestDraw();
  h.flushFrames();
  expect(miniBuf.__counts.stroke).toBe(1);
  expect(miniBuf.__ops.some(o => o.op === 'fillRect' && o.fillStyle === '#FF00AA')).toBe(true);

  // Theme switch must invalidate minimap bitmap.
  miniBuf.__reset();
  document.documentElement.setAttribute('data-theme', 'dark');
  await Promise.resolve();
  h.flushFrames();
  expect(miniBuf.__counts.stroke).toBe(1);
  expect(miniBuf.__ops.some(o => o.op === 'stroke' && o.strokeStyle === DARK_TOKENS['--border-control-hi'])).toBe(true);

  // Minimap resize must invalidate minimap bitmap.
  miniBuf.__reset();
  h.sizeState.mapWidth = 220;
  h.sizeState.mapHeight = 140;
  h.graph.requestDraw();
  h.flushFrames();
  expect(miniBuf.__counts.stroke).toBe(1);
});

test('preserves wire/box hit-testing and performs fast pan draws on a 120-wire, 80-box graph', () => {
  const h = (activeHarness = buildHarness({ width: 1280, height: 800 }));
  const nodes = [];
  for (let i = 0; i < 80; i++) {
    nodes.push(makeNode('U' + (i + 1), {
      kind: i === 0 ? 'mcu_soc' : i % 5 === 0 ? 'connector' : 'transceiver_ic',
      category_zh: i === 0 ? '微控制器' : i % 5 === 0 ? '连接器' : '收发器',
      model: 'DEV_' + (i + 1),
    }));
  }
  const edges = [];
  for (let i = 0; i < 120; i++) {
    const src = 'U' + ((i % 40) + 1);
    const dst = 'U' + (41 + (i % 40));
    edges.push(makeEdge('E' + (i + 1), src, dst, {
      domain: i % 3 === 0 ? 'power' : i % 3 === 1 ? 'data' : 'clock',
      label: 'SIG_' + (i + 1),
      nets: ['NET_' + (i + 1)],
    }));
  }

  h.graph.layout(nodes, edges, []);
  h.flushFrames();

  // Warm pan benchmark: 10 consecutive pan frames.
  h.mainCtx.__reset();
  h.miniCtx.__reset();
  const miniBuf = h.offscreenContexts.find(c => c.__counts.stroke > 0);
  miniBuf.__reset();
  h.resetComputedStyleCalls();

  const t0 = performance.now();
  for (let i = 0; i < 10; i++) {
    h.panBy(i % 2 ? -18 : 18, i % 2 ? 12 : -12);
  }
  const elapsedMs = performance.now() - t0;

  expect(h.getComputedStyleCalls()).toBe(0);
  // Exactly 1 pattern fillRect for the dot grid per pan frame (10 total).
  const gridFills = h.mainCtx.__ops.filter(o => o.op === 'fillRect' && o.fillStyle?.__pattern);
  expect(gridFills).toHaveLength(10);
  // Minimap static bitmap was never redrawn during panning; only blitted 10 times.
  expect(miniBuf.__counts.stroke).toBe(0);
  expect(miniBuf.__counts.fillRect).toBe(0);
  expect(h.miniCtx.__counts.drawImage).toBe(10);
  // Sanity performance bound across 10 full frames on 120 wires + 80 boxes.
  expect(elapsedMs).toBeLessThan(1000);

  // Hit-testing on a painted box still selects the expected node.
  const boxFill = h.mainCtx.__ops.find(
    o => o.op === 'fillRect' && o.w > 5 && o.h > 5 && o.fillStyle === LIGHT_TOKENS['--bg-recessed'],
  );
  expect(boxFill).toBeDefined();
  const cx = boxFill.x + boxFill.w / 2;
  const cy = boxFill.y + boxFill.h / 2;
  h.mainCanvas.dispatchEvent(Object.assign(new Event('pointerdown'), { button: 0, pointerId: 2, offsetX: cx, offsetY: cy }));
  h.mainCanvas.dispatchEvent(Object.assign(new Event('pointerup'), { button: 0, pointerId: 2, offsetX: cx, offsetY: cy }));
  h.mainCanvas.dispatchEvent(Object.assign(new Event('click'), { button: 0, detail: 1, offsetX: cx, offsetY: cy }));
  expect(h.onSelect).toHaveBeenCalledTimes(1);
  expect(h.onSelect.mock.calls[0][0]?.box).toBeDefined();
});

test('pre-sorted wire segments and spatial hash grid match reference occupied.some label placement and wire hits', () => {
  const h = (activeHarness = buildHarness({ width: 960, height: 640 }));
  const nodes = [
    makeNode('U1'),
    makeNode('U2', { kind: 'transceiver_ic', category_zh: '收发器' }),
    makeNode('U3', { kind: 'transceiver_ic', category_zh: '收发器' }),
    makeNode('U4', { kind: 'connector', category_zh: '连接器' }),
  ];
  const edges = [
    makeEdge('E1', 'U1', 'U2', { domain: 'data', label: 'UART_TX_RX' }),
    makeEdge('E2', 'U1', 'U3', { domain: 'clock', label: 'CLK_24M' }),
    makeEdge('E3', 'U2', 'U4', { domain: 'data', label: 'SPI_MOSI' }),
    makeEdge('E4', 'U3', 'U4', { domain: 'power', label: 'VCC_3V3' }),
  ];

  // Zoom to 100% and pan into negative coordinates so all wire labels are visible and spatial index handles negatives.
  h.graph.layout(nodes, edges, []);
  h.flushFrames();
  document.getElementById('btnTopoReset').click();
  h.flushFrames();
  h.mainCtx.__reset();
  h.panBy(-120, -45);

  const wireLabelTexts = new Set(edges.map(e => e.label));
  const placedLabels = h.mainCtx.__ops.filter(o => o.op === 'fillText' && wireLabelTexts.has(o.text));
  expect(placedLabels.length).toBeGreaterThan(0);

  // Verify every placed wire label has a corresponding wire hit region at its exact drawn coordinates.
  for (const lbl of placedLabels) {
    h.onSelect.mockClear();
    h.mainCanvas.dispatchEvent(Object.assign(new Event('pointerdown'), { button: 0, pointerId: 3, offsetX: lbl.x, offsetY: lbl.y }));
    h.mainCanvas.dispatchEvent(Object.assign(new Event('pointerup'), { button: 0, pointerId: 3, offsetX: lbl.x, offsetY: lbl.y }));
    h.mainCanvas.dispatchEvent(Object.assign(new Event('click'), { button: 0, detail: 1, offsetX: lbl.x, offsetY: lbl.y }));
    expect(h.onSelect).toHaveBeenCalledTimes(1);
    const hit = h.onSelect.mock.calls[0][0];
    expect(hit?.wire).toBeDefined();
    expect(hit?.edge?.label).toBe(lbl.text);
  }
});
