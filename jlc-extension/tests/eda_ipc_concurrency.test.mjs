import { performance } from 'node:perf_hooks';
import { beforeEach, describe, expect, test, vi } from 'vitest';
import { clearEdaHighlights, helpers, readLiveProjectPins, state } from 'panel:eda-ipc';

const { probeHostBoardStats } = helpers;

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

beforeEach(() => {
  state.sample = false;
  state.boardToken = null;
  state.loadedDocumentUuid = null;
  state.loadedBoardIdentity = null;
  state.highlightedNets.clear();
});

describe('readLiveProjectPins batching', () => {
  test('pre-filters invalid components, caps concurrency at 4, preserves component order, and speeds up IPC', async () => {
    const CALL_DELAY_MS = 35;
    let inFlight = 0;
    let maxInFlight = 0;
    const requestedIds = [];

    // Interleave invalid components (missing primId or empty designator) with 8 valid components
    const comps = [
      null,
      { primitiveId: '', designator: 'BAD1', value: 'x' },
      { primitiveId: 'p1', designator: 'U1', value: 'MCU' },
      { primitiveId: 'p2', designator: '   ', value: 'skip' },
      { primitiveId: 'p3', designator: 'U2', value: 'LDO' },
      { primitiveId: 'p4', designator: 'R1', value: '10k' },
      { primitiveId: 'p5', designator: 'C1', value: '100n' },
      { primitiveId: 'p6', designator: 'R2', value: '4.7k' },
      { primitiveId: 'p7', designator: 'C2', value: '10u' },
      { primitiveId: 'p8', designator: 'U3', value: 'FLASH' },
      { primitiveId: 'p9', designator: 'D1', value: 'LED' },
    ];

    // Give earlier items in each batch slightly longer delays so out-of-order resolution tests deterministic ordering
    const extraDelayById = { p1: 12, p3: 6, p4: 2, p5: 0, p6: 10, p7: 4, p8: 2, p9: 0 };

    vi.stubGlobal('eda', {
      sch_PrimitiveComponent: {
        getAll: vi.fn(async () => comps),
        getAllPinsByPrimitiveId: vi.fn(async (primId) => {
          requestedIds.push(primId);
          inFlight += 1;
          if (inFlight > maxInFlight) maxInFlight = inFlight;
          await delay(CALL_DELAY_MS + (extraDelayById[primId] || 0));
          inFlight -= 1;
          return [
            { pinNumber: '1', pinName: 'IN', net: 'NET_' + primId + '_1', electricalType: 'input' },
            { pinNumber: '2', pinName: 'OUT', net: 'NET_' + primId + '_2', electricalType: 'output' },
          ];
        }),
      },
    });

    const t0 = performance.now();
    const res = await readLiveProjectPins();
    const elapsedMs = performance.now() - t0;

    expect(requestedIds).toEqual(['p1', 'p3', 'p4', 'p5', 'p6', 'p7', 'p8', 'p9']);
    expect(maxInFlight).toBe(4);
    // 8 valid components in 2 batches of 4 (~95ms) vs serial (~320ms)
    expect(elapsedMs).toBeLessThan(200);
    expect(res).toEqual({
      primitive_pins: [
        { designator: 'U1', pin: '1', pin_name: 'IN', net: 'NET_p1_1', electrical_type: 'input', value: 'MCU' },
        { designator: 'U1', pin: '2', pin_name: 'OUT', net: 'NET_p1_2', electrical_type: 'output', value: 'MCU' },
        { designator: 'U2', pin: '1', pin_name: 'IN', net: 'NET_p3_1', electrical_type: 'input', value: 'LDO' },
        { designator: 'U2', pin: '2', pin_name: 'OUT', net: 'NET_p3_2', electrical_type: 'output', value: 'LDO' },
        { designator: 'R1', pin: '1', pin_name: 'IN', net: 'NET_p4_1', electrical_type: 'input', value: '10k' },
        { designator: 'R1', pin: '2', pin_name: 'OUT', net: 'NET_p4_2', electrical_type: 'output', value: '10k' },
        { designator: 'C1', pin: '1', pin_name: 'IN', net: 'NET_p5_1', electrical_type: 'input', value: '100n' },
        { designator: 'C1', pin: '2', pin_name: 'OUT', net: 'NET_p5_2', electrical_type: 'output', value: '100n' },
        { designator: 'R2', pin: '1', pin_name: 'IN', net: 'NET_p6_1', electrical_type: 'input', value: '4.7k' },
        { designator: 'R2', pin: '2', pin_name: 'OUT', net: 'NET_p6_2', electrical_type: 'output', value: '4.7k' },
        { designator: 'C2', pin: '1', pin_name: 'IN', net: 'NET_p7_1', electrical_type: 'input', value: '10u' },
        { designator: 'C2', pin: '2', pin_name: 'OUT', net: 'NET_p7_2', electrical_type: 'output', value: '10u' },
        { designator: 'U3', pin: '1', pin_name: 'IN', net: 'NET_p8_1', electrical_type: 'input', value: 'FLASH' },
        { designator: 'U3', pin: '2', pin_name: 'OUT', net: 'NET_p8_2', electrical_type: 'output', value: 'FLASH' },
        { designator: 'D1', pin: '1', pin_name: 'IN', net: 'NET_p9_1', electrical_type: 'input', value: 'LED' },
        { designator: 'D1', pin: '2', pin_name: 'OUT', net: 'NET_p9_2', electrical_type: 'output', value: 'LED' },
      ],
    });
  });
});

describe('probeHostBoardStats concurrency', () => {
  test('queries pads, components, and ratlines in parallel', async () => {
    const CALL_DELAY_MS = 50;
    let inFlight = 0;
    let maxInFlight = 0;

    const track = (fn) => vi.fn(async (...args) => {
      inFlight += 1;
      if (inFlight > maxInFlight) maxInFlight = inFlight;
      await delay(CALL_DELAY_MS);
      inFlight -= 1;
      return fn(...args);
    });

    vi.stubGlobal('eda', {
      pcb_PrimitivePad: {
        getAll: track(() => [{ net: 'VCC' }, { net: 'VCC' }, { net: 'GND' }, { net: 'GND' }]),
      },
      pcb_PrimitiveComponent: {
        getAll: track(() => [{ id: 'c1' }, { id: 'c2' }, { id: 'c3' }]),
      },
      pcb_Document: {
        getRatlines: track(() => ({ total: 5, items: [] })),
      },
    });

    const t0 = performance.now();
    const stats = await probeHostBoardStats();
    const elapsedMs = performance.now() - t0;

    expect(maxInFlight).toBe(3);
    // 3 parallel calls (~50ms) vs serial (~150ms)
    expect(elapsedMs).toBeLessThan(120);
    expect(stats).toEqual({
      boardName: '',
      padsCount: 4,
      componentsCount: 3,
      ratlinesTotalFromPads: 2,
      ratlinesUnrouted: 5,
    });
  });

  test('handles partial rejections and preserves available metrics', async () => {
    vi.stubGlobal('eda', {
      pcb_PrimitivePad: {
        getAll: vi.fn(async () => {
          await delay(20);
          throw new Error('pad ipc timeout');
        }),
      },
      pcb_PrimitiveComponent: {
        getAll: vi.fn(async () => {
          await delay(20);
          return [{ id: 'c1' }, { id: 'c2' }];
        }),
      },
      pcb_Document: {
        getRatlines: vi.fn(async () => {
          await delay(20);
          return [{ id: 'r1' }];
        }),
      },
    });

    const stats = await probeHostBoardStats();
    expect(stats).toEqual({
      boardName: '',
      padsCount: null,
      componentsCount: 2,
      ratlinesTotalFromPads: null,
      ratlinesUnrouted: 1,
    });
  });

  test('returns null when all host queries fail or return empty and no context doc is open', async () => {
    vi.stubGlobal('eda', {
      pcb_PrimitivePad: { getAll: vi.fn(async () => { throw new Error('fail'); }) },
      pcb_PrimitiveComponent: { getAll: vi.fn(async () => 'not-an-array') },
      pcb_Document: { getRatlines: vi.fn(async () => { throw new Error('fail'); }) },
    });

    expect(await probeHostBoardStats()).toBeNull();
  });
});

describe('clearEdaHighlights deduplication and concurrency', () => {
  test('skips per-net fallback when unhighlightAllNets succeeds and runs cleanup calls concurrently', async () => {
    const CALL_DELAY_MS = 40;
    let cleanupInFlight = 0;
    let maxCleanupInFlight = 0;

    const trackCleanup = () => vi.fn(async () => {
      cleanupInFlight += 1;
      if (cleanupInFlight > maxCleanupInFlight) maxCleanupInFlight = cleanupInFlight;
      await delay(CALL_DELAY_MS);
      cleanupInFlight -= 1;
    });

    const unhighlightAllNets = vi.fn(async () => { await delay(CALL_DELAY_MS); });
    const unhighlightNet = vi.fn(async () => { await delay(CALL_DELAY_MS); });
    const clearSelected = trackCleanup();
    const unselectAllNets = trackCleanup();
    const removeIndicatorMarkers = trackCleanup();

    vi.stubGlobal('eda', {
      pcb_Net: { unhighlightAllNets, unhighlightNet, unselectAllNets },
      pcb_SelectControl: { clearSelected },
      dmt_EditorControl: { removeIndicatorMarkers },
    });

    state.highlightedNets.add('VCC');
    state.highlightedNets.add('GND');
    state.highlightedNets.add('SDA');

    const t0 = performance.now();
    await clearEdaHighlights();
    const elapsedMs = performance.now() - t0;

    expect(unhighlightAllNets).toHaveBeenCalledTimes(1);
    expect(unhighlightNet).not.toHaveBeenCalled();
    expect(state.highlightedNets.size).toBe(0);
    expect(clearSelected).toHaveBeenCalledTimes(1);
    expect(unselectAllNets).toHaveBeenCalledTimes(1);
    expect(removeIndicatorMarkers).toHaveBeenCalledTimes(1);
    expect(maxCleanupInFlight).toBe(3);
    // 1 bulk clear (~40ms) + 3 parallel cleanups (~40ms) = ~80ms vs serial (~280ms)
    expect(elapsedMs).toBeLessThan(150);
  });

  test('runs per-net fallback concurrently when unhighlightAllNets rejects and ignores cleanup errors', async () => {
    const CALL_DELAY_MS = 35;
    let netInFlight = 0;
    let maxNetInFlight = 0;

    const unhighlightAllNets = vi.fn(async () => {
      await delay(10);
      throw new Error('unsupported bulk clear');
    });
    const unhighlightNet = vi.fn(async (net) => {
      netInFlight += 1;
      if (netInFlight > maxNetInFlight) maxNetInFlight = netInFlight;
      await delay(CALL_DELAY_MS);
      netInFlight -= 1;
      if (net === 'GND') throw new Error('net clear failed');
    });
    const clearSelected = vi.fn(async () => { throw new Error('clearSelected failed'); });
    const unselectAllNets = vi.fn(async () => { await delay(20); });
    const removeIndicatorMarkers = vi.fn(async () => { throw new Error('marker clear failed'); });

    vi.stubGlobal('eda', {
      pcb_Net: { unhighlightAllNets, unhighlightNet, unselectAllNets },
      pcb_SelectControl: { clearSelected },
      dmt_EditorControl: { removeIndicatorMarkers },
    });

    state.highlightedNets.add('VCC');
    state.highlightedNets.add('GND');
    state.highlightedNets.add('SCL');

    await expect(clearEdaHighlights()).resolves.toBeUndefined();

    expect(unhighlightAllNets).toHaveBeenCalledTimes(1);
    expect(unhighlightNet).toHaveBeenCalledTimes(3);
    expect(maxNetInFlight).toBe(3);
    expect(state.highlightedNets.size).toBe(0);
    expect(clearSelected).toHaveBeenCalledTimes(1);
    expect(unselectAllNets).toHaveBeenCalledTimes(1);
    expect(removeIndicatorMarkers).toHaveBeenCalledTimes(1);
  });

  test('runs per-net fallback concurrently when unhighlightAllNets is unavailable', async () => {
    const unhighlightNet = vi.fn(async () => { await delay(15); });
    vi.stubGlobal('eda', {
      pcb_Net: { unhighlightNet },
    });

    state.highlightedNets.add('NET_A');
    state.highlightedNets.add('NET_B');

    await clearEdaHighlights();
    expect(unhighlightNet).toHaveBeenCalledTimes(2);
    expect(state.highlightedNets.size).toBe(0);
  });
});
