import { afterEach, describe, expect, test, vi } from 'vitest';
import topologyHtml from '../iframe/src/html/topology_workbench.html?raw';
import gndHtml from '../iframe/src/html/gnd_workbench.html?raw';
import silkscreenHtml from '../iframe/src/html/silkscreen_workbench.html?raw';
import thermalHtml from '../iframe/src/html/physics_thermal.html?raw';
import filterHtml from '../iframe/src/html/filter_workbench.html?raw';

function createMockResizeObserverClass() {
  const instances = [];
  class MockResizeObserver {
    constructor(cb) {
      this.cb = cb;
      this.targets = new Set();
      this.observeCalls = 0;
      this.disconnectCalls = 0;
      instances.push(this);
    }

    observe(target) {
      this.observeCalls += 1;
      this.targets.add(target);
    }

    unobserve(target) {
      this.targets.delete(target);
    }

    disconnect() {
      this.disconnectCalls += 1;
      this.targets.clear();
    }

    trigger() {
      if (this.targets.size > 0) this.cb([], this);
    }
  }
  return { MockResizeObserver, instances };
}

function createMockMutationObserverClass() {
  const instances = [];
  class MockMutationObserver {
    constructor(cb) {
      this.cb = cb;
      this.targets = new Set();
      this.observeCalls = 0;
      this.disconnectCalls = 0;
      instances.push(this);
    }

    observe(target) {
      this.observeCalls += 1;
      this.targets.add(target);
    }

    disconnect() {
      this.disconnectCalls += 1;
      this.targets.clear();
    }

    trigger() {
      if (this.targets.size > 0) this.cb([], this);
    }
  }
  return { MockMutationObserver, instances };
}

function stubCanvas2dContext() {
  const ctx = new Proxy(
    {
      canvas: { width: 320, height: 240 },
      measureText: () => ({ width: 20 }),
      getImageData: () => ({ data: new Uint8ClampedArray(4), width: 1, height: 1 }),
      createImageData: () => ({ data: new Uint8ClampedArray(4), width: 1, height: 1 }),
      createLinearGradient: () => ({ addColorStop: () => {} }),
    },
    {
      get(target, prop) {
        if (prop in target) return target[prop];
        return () => {};
      },
    },
  );
  vi.spyOn(window.HTMLCanvasElement.prototype, 'getContext').mockReturnValue(ctx);
}

afterEach(() => {
  vi.useRealTimers();
  document.body.innerHTML = '';
});

describe('bindPcbViewport and bindCanvasLegend teardown handles', () => {
  test('calling bindPcbViewport twice on the same canvas disposes previous binding and leaves one active observer and Bus listener set', async () => {
    const { MockResizeObserver, instances } = createMockResizeObserverClass();
    vi.stubGlobal('ResizeObserver', MockResizeObserver);

    const { Bus, bindPcbViewport, getPcbCanvasEngine } = await import('panel:teardown-viewport');
    const engine = getPcbCanvasEngine();
    const unbindSpies = [];
    vi.spyOn(engine, 'bindInteractions').mockImplementation(() => {
      const fn = vi.fn();
      unbindSpies.push(fn);
      return fn;
    });

    const host = document.createElement('div');
    const canvas = document.createElement('canvas');
    host.appendChild(canvas);
    document.body.appendChild(host);

    const redraw1 = vi.fn();
    const redraw2 = vi.fn();
    const dispose1 = bindPcbViewport(canvas, redraw1);
    expect(typeof dispose1).toBe('function');
    expect(instances).toHaveLength(1);
    expect(instances[0].targets.has(host)).toBe(true);

    // Rebinding on the same canvas must automatically dispose the first binding.
    const dispose2 = bindPcbViewport(canvas, redraw2);
    expect(unbindSpies[0]).toHaveBeenCalledTimes(1);
    expect(instances[0].disconnectCalls).toBe(1);
    expect(instances[0].targets.size).toBe(0);
    expect(instances).toHaveLength(2);
    expect(instances[1].targets.has(host)).toBe(true);

    // Only redraw2 should react to Bus events and active ResizeObserver.
    Bus.emit('pcb-scene-ready', 'k1');
    Bus.emit('pcb-ruler-unit', 'mm');
    instances.forEach(obs => obs.trigger());
    expect(redraw1).not.toHaveBeenCalled();
    expect(redraw2).toHaveBeenCalledTimes(3);

    // Calling the already-disposed first handle again must not affect the second binding.
    dispose1();
    expect(unbindSpies[1]).not.toHaveBeenCalled();
    expect(instances[1].disconnectCalls).toBe(0);

    // Disposing the second handle twice is idempotent and detaches everything.
    dispose2();
    dispose2();
    expect(unbindSpies[1]).toHaveBeenCalledTimes(1);
    expect(instances[1].disconnectCalls).toBe(1);
    expect(instances[1].targets.size).toBe(0);

    Bus.emit('pcb-scene-ready', 'k2');
    Bus.emit('pcb-ruler-unit', 'mil');
    instances.forEach(obs => obs.trigger());
    expect(redraw2).toHaveBeenCalledTimes(3);
  });

  test('bindCanvasLegend disposer disconnects ResizeObserver, cancels queued rAF, and deduplicates per foot element', async () => {
    const { MockResizeObserver, instances } = createMockResizeObserverClass();
    vi.stubGlobal('ResizeObserver', MockResizeObserver);
    let nextRafId = 10;
    const rafCallbacks = new Map();
    const cancelSpy = vi.fn(id => { rafCallbacks.delete(id); });
    vi.stubGlobal('requestAnimationFrame', cb => {
      const id = nextRafId++;
      rafCallbacks.set(id, cb);
      return id;
    });
    vi.stubGlobal('cancelAnimationFrame', cancelSpy);

    const { bindCanvasLegend } = await import('panel:teardown-viewport');

    document.body.innerHTML =
      '<div id="dropFoot"><span id="readout"></span><div id="scale"><span>0</span><span>10</span></div></div>'
      + '<div id="dropScaleSide"></div>';
    const foot = document.getElementById('dropFoot');
    const side = document.getElementById('dropScaleSide');

    const dispose1 = bindCanvasLegend(foot, side);
    expect(typeof dispose1).toBe('function');
    expect(instances).toHaveLength(1);
    expect(instances[0].targets.size).toBe(5);

    // Trigger ResizeObserver to queue a rAF callback.
    instances[0].trigger();
    expect(rafCallbacks.size).toBe(1);
    const queuedId = Array.from(rafCallbacks.keys())[0];

    // Calling bindCanvasLegend again on the same foot disposes the previous binding & cancels its rAF.
    const dispose2 = bindCanvasLegend(foot, side);
    expect(instances[0].disconnectCalls).toBe(1);
    expect(cancelSpy).toHaveBeenCalledWith(queuedId);
    expect(instances).toHaveLength(2);
    expect(instances[1].targets.size).toBe(5);

    // Queue a rAF on the second observer and dispose it twice (idempotent).
    instances[1].trigger();
    const queuedId2 = Array.from(rafCallbacks.keys())[0];
    dispose2();
    dispose2();
    expect(instances[1].disconnectCalls).toBe(1);
    expect(cancelSpy).toHaveBeenCalledWith(queuedId2);
    expect(cancelSpy).toHaveBeenCalledTimes(2);
  });

  test('createThermalCanvas invokes its viewport disposer on pagehide', async () => {
    const { MockResizeObserver, instances } = createMockResizeObserverClass();
    vi.stubGlobal('ResizeObserver', MockResizeObserver);
    stubCanvas2dContext();

    const { createThermalCanvas } = await import('panel:teardown-viewport');
    document.body.innerHTML = thermalHtml;

    const controller = createThermalCanvas(vi.fn(), {});
    expect(typeof controller.dispose).toBe('function');
    expect(instances.some(obs => obs.targets.size > 0)).toBe(true);

    window.dispatchEvent(new Event('pagehide'));
    const activeAfterUnload = instances.filter(obs => obs.targets.size > 0);
    expect(activeAfterUnload).toHaveLength(0);
    expect(instances.some(obs => obs.disconnectCalls === 1)).toBe(true);
  });

  test('createThermalCanvas.update clears probes and resets readout on board change (visible or hidden) and missing field', async () => {
    const { MockResizeObserver } = createMockResizeObserverClass();
    vi.stubGlobal('ResizeObserver', MockResizeObserver);
    stubCanvas2dContext();

    const { createThermalCanvas, getPcbCanvasEngine } = await import('panel:teardown-viewport');
    document.body.innerHTML = thermalHtml;

    const canvas = document.getElementById('thCanvas');
    let visible = true;
    Object.defineProperty(canvas, 'offsetParent', {
      configurable: true,
      get: () => (visible ? document.body : null),
    });

    const makeBoard = (w) => ({
      bbox: [0, 0, w, 40],
      layers: [{ name: 'TopLayer', layer_id: 1 }],
      outline: { exterior: [[0, 0], [w, 0], [w, 40], [0, 40]], cutouts: [] },
      vias: [],
      pads: [],
      traces: [],
      pours: [],
      components: [],
    });
    const makeThermalData = (temp) => ({
      nx: 4,
      ny: 4,
      dx_mm: 10,
      origin_mm: [0, 0],
      min_temp_c: 25,
      peak_temp_c: temp,
      fields: [{ layer: 'TopLayer', temp_c: new Float64Array(16).fill(temp) }],
      devices: [],
    });

    const controller = createThermalCanvas(vi.fn(), {});
    const engine = getPcbCanvasEngine();
    const boardA = makeBoard(50);
    const boardB = makeBoard(60);

    controller.update(boardA, makeThermalData(72), 0, [], null);
    engine.setScene(boardA, { fit: true });
    engine.setProbePoint(10, 10);
    engine.setProbePoint(20, 10);
    expect(engine.hasProbe()).toBe(true);

    // Populate stale readout manually as if pinned while visible
    const probeBox = document.getElementById('thProbeReadout');
    const readout = document.getElementById('thReadout');
    probeBox.hidden = false;
    probeBox.dataset.copyText = 'Tb(A): 72.0 °C';
    readout.hidden = true;
    readout.textContent = 'stale';

    // Hide the thermal panel and switch from Board A to Board B
    visible = false;
    controller.update(boardB, makeThermalData(55), 0, [], null);
    expect(engine.hasProbe()).toBe(false);
    expect(probeBox.hidden).toBe(true);
    expect(probeBox.dataset.copyText).toBeUndefined();
    expect(readout.hidden).toBe(false);
    expect(readout.textContent).toContain('滚轮缩放');

    // Pin again on Board B (visible), then clear field (null data)
    visible = true;
    engine.setProbePoint(12, 12);
    expect(engine.hasProbe()).toBe(true);
    probeBox.hidden = false;
    readout.hidden = true;
    readout.textContent = 'stale-2';

    controller.update(boardB, null, 0, [], null);
    expect(engine.hasProbe()).toBe(false);
    expect(probeBox.hidden).toBe(true);
    expect(readout.hidden).toBe(false);
    expect(readout.textContent).toContain('滚轮缩放');

    controller.dispose();
  });

  test('createThermalCanvas.dispose cancels frame & moveFrame, unsubscribes Bus theme, and removes window resize/scroll/pagehide idempotently', async () => {
    const { MockResizeObserver } = createMockResizeObserverClass();
    vi.stubGlobal('ResizeObserver', MockResizeObserver);
    stubCanvas2dContext();

    let nextRafId = 100;
    const rafCallbacks = new Map();
    const cancelSpy = vi.fn(id => { rafCallbacks.delete(id); });
    vi.stubGlobal('requestAnimationFrame', cb => {
      const id = nextRafId++;
      rafCallbacks.set(id, cb);
      return id;
    });
    vi.stubGlobal('cancelAnimationFrame', cancelSpy);

    const addWinSpy = vi.spyOn(window, 'addEventListener');
    const removeWinSpy = vi.spyOn(window, 'removeEventListener');

    const { Bus, createThermalCanvas } = await import('panel:teardown-viewport');
    document.body.innerHTML = thermalHtml;

    const canvas = document.getElementById('thCanvas');
    Object.defineProperty(canvas, 'offsetParent', { configurable: true, get: () => document.body });

    const controller = createThermalCanvas(vi.fn(), {});
    controller.update({
      bbox: [0, 0, 40, 40],
      layers: [{ name: 'TopLayer', layer_id: 1 }],
      outline: { exterior: [[0, 0], [40, 0], [40, 40], [0, 40]], cutouts: [] },
      vias: [],
      pads: [],
      traces: [],
      pours: [],
      components: [],
    }, null, 0, [], null);

    // Queue a redraw frame via Bus 'theme' and a moveFrame via canvas mousemove
    Bus.emit('theme', 'dark');
    canvas.dispatchEvent(new window.MouseEvent('mousemove', { clientX: 25, clientY: 30, buttons: 0 }));
    expect(rafCallbacks.size).toBe(2);
    const queuedIds = Array.from(rafCallbacks.keys());

    // Capture registered window handlers
    const resizeAdd = addWinSpy.mock.calls.find(([evt]) => evt === 'resize');
    const scrollAdd = addWinSpy.mock.calls.find(([evt]) => evt === 'scroll');
    const pagehideAdd = addWinSpy.mock.calls.find(([evt]) => evt === 'pagehide');
    expect(resizeAdd).toBeTruthy();
    expect(scrollAdd).toBeTruthy();
    expect(scrollAdd[2]).toMatchObject({ capture: true });
    expect(pagehideAdd).toBeTruthy();

    // Dispose twice (idempotent)
    controller.dispose();
    controller.dispose();

    for (const id of queuedIds) {
      expect(cancelSpy).toHaveBeenCalledWith(id);
    }
    expect(rafCallbacks.size).toBe(0);

    const resizeRem = removeWinSpy.mock.calls.filter(([evt, fn]) => evt === 'resize' && fn === resizeAdd[1]);
    const scrollRem = removeWinSpy.mock.calls.filter(
      ([evt, fn, opts]) => evt === 'scroll' && fn === scrollAdd[1] && Boolean(opts && opts.capture),
    );
    const pagehideRem = removeWinSpy.mock.calls.filter(([evt, fn]) => evt === 'pagehide' && fn === pagehideAdd[1]);
    expect(resizeRem).toHaveLength(1);
    expect(scrollRem).toHaveLength(1);
    expect(pagehideRem).toHaveLength(1);

    // Subsequent Bus 'theme' emission must not queue another rAF
    Bus.emit('theme', 'light');
    expect(rafCallbacks.size).toBe(0);
  });
});

describe('TopologyGraph and TopologyWorkbench observer lifecycle', () => {
  test('TopologyWorkbench disconnects observers on close, reconnects on open without duplicates, and TopologyGraph.destroy cancels rAF', async () => {
    const { MockResizeObserver, instances: roInstances } = createMockResizeObserverClass();
    const { MockMutationObserver, instances: moInstances } = createMockMutationObserverClass();
    vi.stubGlobal('ResizeObserver', MockResizeObserver);
    vi.stubGlobal('MutationObserver', MockMutationObserver);
    stubCanvas2dContext();

    vi.stubGlobal('matchMedia', () => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    vi.stubGlobal('GndWorkbench', { isOpen: () => false, close: vi.fn() });
    vi.stubGlobal('Router', { current: () => 'physics' });
    vi.stubGlobal('EpTelemetry', {
      trackWorkspaceSwitch: vi.fn(),
      recordCanvasInteraction: vi.fn(),
    });
    vi.stubGlobal('EDS', {
      annotateTerms: vi.fn(),
      attachSplitter: vi.fn(),
      EmptyState: () => '',
      BoardLoadActions: () => '',
      bindBoardLoadActions: vi.fn(),
      syncBoardLoadActions: vi.fn(),
    });
    vi.stubGlobal('getActiveDesignRules', () => ({ topologyStyle: { active: 0, profiles: [] } }));

    document.body.innerHTML =
      '<div class="eds-body">'
      + '<div id="edsRail"><button id="btnRailTopology"><span id="railBadgeTopology"></span></button></div>'
      + topologyHtml
      + '</div>';
    vi.resetModules();
    const { TopologyGraph, TopologyWorkbench } = await import('panel:teardown-topology');

    TopologyWorkbench.bind();
    expect(roInstances).toHaveLength(1);
    expect(moInstances).toHaveLength(1);
    // Panel starts closed: observers should not be active before open().
    expect(roInstances[0].targets.size).toBe(0);
    expect(moInstances[0].targets.size).toBe(0);

    // Open -> observers attach once; second open is idempotent.
    TopologyWorkbench.open('rail');
    TopologyWorkbench.open('rail');
    expect(roInstances[0].targets.size).toBe(1);
    expect(moInstances[0].targets.size).toBe(1);
    expect(roInstances[0].observeCalls).toBe(2); // 1 in ctor + 1 in open
    expect(moInstances[0].observeCalls).toBe(2);

    // Close -> both observers disconnect; second close is idempotent.
    TopologyWorkbench.close();
    TopologyWorkbench.close();
    expect(roInstances[0].targets.size).toBe(0);
    expect(moInstances[0].targets.size).toBe(0);
    expect(roInstances[0].disconnectCalls).toBe(2); // 1 in bind (closed) + 1 in close
    expect(moInstances[0].disconnectCalls).toBe(2);

    // Reopen -> observers reconnect without creating new observer instances.
    TopologyWorkbench.open('rail');
    expect(roInstances).toHaveLength(1);
    expect(moInstances).toHaveLength(1);
    expect(roInstances[0].targets.size).toBe(1);
    expect(moInstances[0].targets.size).toBe(1);

    // Close cleanly at end.
    TopologyWorkbench.close();
    expect(roInstances[0].targets.size).toBe(0);
    expect(moInstances[0].targets.size).toBe(0);

    // Verify TopologyGraph.destroy() disconnects observers and cancels pending rAF.
    const cancelSpy = vi.fn();
    vi.stubGlobal('requestAnimationFrame', () => 77);
    vi.stubGlobal('cancelAnimationFrame', cancelSpy);
    const directGraph = TopologyGraph(document.getElementById('topoGraphCanvas'), vi.fn(), vi.fn());
    const directRo = roInstances[roInstances.length - 1];
    const directMo = moInstances[moInstances.length - 1];
    expect(directRo.targets.size).toBe(1);
    expect(directMo.targets.size).toBe(1);
    directGraph.requestDraw();
    directGraph.destroy();
    directGraph.destroy();
    expect(directRo.targets.size).toBe(0);
    expect(directMo.targets.size).toBe(0);
    expect(cancelSpy).toHaveBeenCalledWith(77);
  });
});

describe('GndWorkbench observer and visibilitychange lifecycle', () => {
  test('GndWorkbench.close detaches visibilitychange and disconnects observers; reopen restores without duplicates', async () => {
    const { MockResizeObserver, instances: roInstances } = createMockResizeObserverClass();
    vi.stubGlobal('ResizeObserver', MockResizeObserver);
    stubCanvas2dContext();

    vi.stubGlobal('TopologyWorkbench', { isOpen: () => false, close: vi.fn() });
    vi.stubGlobal('SilkscreenWorkbench', { isOpen: () => false, close: vi.fn() });
    vi.stubGlobal('Router', { current: () => 'physics' });
    vi.stubGlobal('EpTelemetry', { trackWorkspaceSwitch: vi.fn() });
    vi.stubGlobal('scheduleHeatmapRender', vi.fn());

    const addDocSpy = vi.spyOn(document, 'addEventListener');
    const removeDocSpy = vi.spyOn(document, 'removeEventListener');
    vi.stubGlobal('requestAnimationFrame', () => 1);
    vi.stubGlobal('cancelAnimationFrame', vi.fn());

    document.body.innerHTML =
      '<div class="eds-body">'
      + '<div id="edsRail"><button id="btnRailGnd"></button></div>'
      + gndHtml
      + '</div>';
    const { GndWorkbench } = await import('panel:teardown-gnd');

    const visAddBefore = addDocSpy.mock.calls.filter(([evt]) => evt === 'visibilitychange').length;
    GndWorkbench.bind();
    const visAddAfterBind = addDocSpy.mock.calls.filter(([evt]) => evt === 'visibilitychange').length;
    // Closed at startup: no visibilitychange listener or active observers yet.
    expect(visAddAfterBind - visAddBefore).toBe(0);
    expect(roInstances.filter(obs => obs.targets.size > 0)).toHaveLength(0);

    // Open -> attaches visibilitychange, both field ResizeObservers, and bindPcbViewport's ResizeObserver.
    GndWorkbench.open();
    const visAddsAfterOpen1 = addDocSpy.mock.calls.filter(([evt]) => evt === 'visibilitychange');
    expect(visAddsAfterOpen1.length - visAddBefore).toBe(1);
    const activeAfterOpen1 = roInstances.filter(obs => obs.targets.size > 0);
    expect(activeAfterOpen1.length).toBe(3);

    // Calling open() again while already open must not duplicate listeners or observers.
    GndWorkbench.open();
    expect(addDocSpy.mock.calls.filter(([evt]) => evt === 'visibilitychange').length - visAddBefore).toBe(1);
    expect(roInstances.filter(obs => obs.targets.size > 0).length).toBe(3);

    // Close -> detaches the exact visibilitychange handler and disconnects all observers.
    GndWorkbench.close();
    GndWorkbench.close();
    const visRemovesAfterClose1 = removeDocSpy.mock.calls.filter(([evt]) => evt === 'visibilitychange');
    expect(visRemovesAfterClose1.length).toBe(1);
    expect(visRemovesAfterClose1[0][1]).toBe(visAddsAfterOpen1[visAddsAfterOpen1.length - 1][1]);
    expect(roInstances.filter(obs => obs.targets.size > 0)).toHaveLength(0);

    // Reopen -> reattaches visibilitychange and all observers once.
    GndWorkbench.open();
    expect(addDocSpy.mock.calls.filter(([evt]) => evt === 'visibilitychange').length - visAddBefore).toBe(2);
    expect(roInstances.filter(obs => obs.targets.size > 0).length).toBe(3);

    GndWorkbench.close();
    expect(roInstances.filter(obs => obs.targets.size > 0)).toHaveLength(0);
  });
});

describe('SilkscreenWorkbench ResizeObserver lifecycle', () => {
  test('SilkscreenWorkbench disconnects silkPreviewStage ResizeObserver on close and reconnects on open without duplicates', async () => {
    const { MockResizeObserver, instances: roInstances } = createMockResizeObserverClass();
    vi.stubGlobal('ResizeObserver', MockResizeObserver);
    stubCanvas2dContext();

    vi.stubGlobal('GndWorkbench', { isOpen: () => false, close: vi.fn() });
    vi.stubGlobal('TopologyWorkbench', { isOpen: () => false, close: vi.fn() });
    vi.stubGlobal('Router', { current: () => 'physics' });
    vi.stubGlobal('EpTelemetry', { trackWorkspaceSwitch: vi.fn() });
    vi.stubGlobal('EDS', {
      annotateTerms: vi.fn(),
      attachSplitter: vi.fn(),
      EmptyState: () => '',
      BoardLoadActions: () => '',
      bindBoardLoadActions: vi.fn(),
      syncBoardLoadActions: vi.fn(),
    });

    document.body.innerHTML =
      '<div class="eds-body">'
      + '<div id="edsRail"><button id="btnRailSilkscreen"></button></div>'
      + silkscreenHtml
      + '</div>';
    vi.resetModules();
    const { SilkscreenWorkbench } = await import('panel:teardown-silkscreen');

    SilkscreenWorkbench.bind();
    expect(roInstances).toHaveLength(1);
    // Panel starts closed -> observer not attached yet.
    expect(roInstances[0].targets.size).toBe(0);

    // Open -> observes silkPreviewStage; second open is idempotent.
    SilkscreenWorkbench.open('rail');
    SilkscreenWorkbench.open('rail');
    expect(roInstances[0].targets.has(document.getElementById('silkPreviewStage'))).toBe(true);
    expect(roInstances[0].observeCalls).toBe(1);

    // Close -> disconnects; second close is idempotent.
    SilkscreenWorkbench.close();
    SilkscreenWorkbench.close();
    expect(roInstances[0].targets.size).toBe(0);
    expect(roInstances[0].disconnectCalls).toBe(1);

    // Reopen -> reconnects without creating a second observer.
    SilkscreenWorkbench.open('rail');
    expect(roInstances).toHaveLength(1);
    expect(roInstances[0].targets.has(document.getElementById('silkPreviewStage'))).toBe(true);
    expect(roInstances[0].observeCalls).toBe(2);

    SilkscreenWorkbench.close();
    expect(roInstances[0].targets.size).toBe(0);
    expect(roInstances[0].disconnectCalls).toBe(2);
  });
});

describe('EpTelemetry interval timer cleanup', () => {
  test('pagehide clears all three setInterval timers so no flush callbacks fire after unload', async () => {
    vi.useFakeTimers();
    vi.resetModules();

    const setIntervalSpy = vi.spyOn(globalThis, 'setInterval');
    const clearIntervalSpy = vi.spyOn(globalThis, 'clearInterval');

    const { EpTelemetry } = await import('panel:telemetry');
    expect(setIntervalSpy).toHaveBeenCalledTimes(3);
    const timerIds = setIntervalSpy.mock.results.map(r => r.value);
    expect(vi.getTimerCount()).toBeGreaterThanOrEqual(3);

    // Dispatch pagehide to trigger handlePageUnload.
    window.dispatchEvent(new Event('pagehide'));

    for (const id of timerIds) {
      expect(clearIntervalSpy).toHaveBeenCalledWith(id);
    }

    // Flush any pending 0ms boot timeout, then verify zero repeating timers remain.
    vi.advanceTimersByTime(100000);
    expect(vi.getTimerCount()).toBe(0);

    // Calling destroy() after pagehide is idempotent and does not throw.
    expect(() => EpTelemetry.destroy()).not.toThrow();
  });

  test('EpTelemetry.destroy clears all three setInterval timers idempotently', async () => {
    vi.useFakeTimers();
    vi.resetModules();

    const setIntervalSpy = vi.spyOn(globalThis, 'setInterval');
    const clearIntervalSpy = vi.spyOn(globalThis, 'clearInterval');

    const { EpTelemetry } = await import('panel:telemetry');
    expect(setIntervalSpy).toHaveBeenCalledTimes(3);
    const timerIds = setIntervalSpy.mock.results.map(r => r.value);

    EpTelemetry.destroy();
    EpTelemetry.destroy();

    for (const id of timerIds) {
      expect(clearIntervalSpy).toHaveBeenCalledWith(id);
    }
    expect(clearIntervalSpy).toHaveBeenCalledTimes(3);

    vi.advanceTimersByTime(100000);
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe('FilterWorkbench ResizeObserver, rAF, and Bus teardown lifecycle', () => {
  test('deactivate disconnects chart ResizeObserver & cancels queued rAF, activate re-observes, and dispose unsubscribes Bus & pagehide idempotently', async () => {
    const { MockResizeObserver, instances: roInstances } = createMockResizeObserverClass();
    vi.stubGlobal('ResizeObserver', MockResizeObserver);

    let nextRafId = 500;
    const rafCallbacks = new Map();
    const cancelSpy = vi.fn(id => { rafCallbacks.delete(id); });
    vi.stubGlobal('requestAnimationFrame', cb => {
      const id = nextRafId++;
      rafCallbacks.set(id, cb);
      return id;
    });
    vi.stubGlobal('cancelAnimationFrame', cancelSpy);
    vi.stubGlobal('Router', {
      current: () => 'physics',
      lastWorkspace: () => 'physics',
      registerFullWidth: vi.fn(),
      navigate: vi.fn(),
    });

    document.body.innerHTML = filterHtml;
    vi.resetModules();
    const { Bus, FilterWorkbench } = await import('panel:teardown-filter');

    const offContextSpy = vi.fn();
    const offSceneReadySpy = vi.fn();
    const origBusOn = Bus.on.bind(Bus);
    vi.spyOn(Bus, 'on').mockImplementation((event, handler) => {
      const realOff = origBusOn(event, handler);
      if (event === 'context') {
        return () => { offContextSpy(); realOff(); };
      }
      if (event === 'pcb-scene-ready') {
        return () => { offSceneReadySpy(); realOff(); };
      }
      return realOff;
    });

    const removeWinSpy = vi.spyOn(window, 'removeEventListener');

    FilterWorkbench.bind();
    expect(roInstances).toHaveLength(1);
    const chartGrid = document.querySelector('#fltViewFilter .flt-charts-grid');
    expect(chartGrid).toBeTruthy();
    // Closed at startup -> observer not active yet
    expect(roInstances[0].targets.size).toBe(0);

    // Activate -> observes chartGrid and renders filter result
    FilterWorkbench.activate();
    expect(FilterWorkbench.isOpen()).toBe(true);
    expect(roInstances[0].targets.has(chartGrid)).toBe(true);
    expect(roInstances[0].observeCalls).toBe(1);

    // Trigger ResizeObserver to queue chart rAF
    rafCallbacks.clear();
    roInstances[0].trigger();
    expect(rafCallbacks.size).toBe(1);
    const queuedRafId = Array.from(rafCallbacks.keys())[0];

    // Deactivate -> disconnects observer and cancels queued rAF
    FilterWorkbench.deactivate();
    expect(FilterWorkbench.isOpen()).toBe(false);
    expect(roInstances[0].targets.size).toBe(0);
    expect(roInstances[0].disconnectCalls).toBe(1);
    expect(cancelSpy).toHaveBeenCalledWith(queuedRafId);
    expect(rafCallbacks.size).toBe(0);

    // Re-activate -> re-observes without creating a duplicate ResizeObserver
    FilterWorkbench.activate();
    expect(roInstances).toHaveLength(1);
    expect(roInstances[0].targets.has(chartGrid)).toBe(true);
    expect(roInstances[0].observeCalls).toBe(2);

    // Dispose twice (idempotent) -> unsubscribes both Bus handlers, disconnects observer, removes pagehide
    FilterWorkbench.dispose();
    FilterWorkbench.dispose();
    expect(offContextSpy).toHaveBeenCalledTimes(1);
    expect(offSceneReadySpy).toHaveBeenCalledTimes(1);
    expect(roInstances[0].targets.size).toBe(0);
    expect(removeWinSpy.mock.calls.filter(([evt]) => evt === 'pagehide')).toHaveLength(1);
    expect(FilterWorkbench.isOpen()).toBe(false);
  });

  test('pagehide triggers FilterWorkbench.dispose() cleanly', async () => {
    const { MockResizeObserver, instances: roInstances } = createMockResizeObserverClass();
    vi.stubGlobal('ResizeObserver', MockResizeObserver);
    vi.stubGlobal('Router', {
      current: () => 'physics',
      lastWorkspace: () => 'physics',
      registerFullWidth: vi.fn(),
      navigate: vi.fn(),
    });

    document.body.innerHTML = filterHtml;
    vi.resetModules();
    const { Bus, FilterWorkbench } = await import('panel:teardown-filter');

    const unsubs = [];
    const origBusOn = Bus.on.bind(Bus);
    vi.spyOn(Bus, 'on').mockImplementation((event, handler) => {
      const realOff = origBusOn(event, handler);
      const spy = vi.fn(() => realOff());
      unsubs.push(spy);
      return spy;
    });

    FilterWorkbench.bind();
    FilterWorkbench.activate();
    expect(roInstances[0].targets.size).toBe(1);

    window.dispatchEvent(new Event('pagehide'));
    expect(roInstances[0].targets.size).toBe(0);
    expect(unsubs.length).toBeGreaterThanOrEqual(2);
    for (const fn of unsubs) {
      expect(fn).toHaveBeenCalledTimes(1);
    }
    // Subsequent manual dispose is idempotent and does not throw
    expect(() => FilterWorkbench.dispose()).not.toThrow();
  });
});
