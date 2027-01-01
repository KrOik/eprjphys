// @vitest-environment node
import { readFileSync } from 'node:fs';
import { performance } from 'node:perf_hooks';
import { transformSync } from 'esbuild';
import { JSDOM } from 'jsdom';
import { describe, expect, test, vi } from 'vitest';
import { boardZip } from './board_zip.mjs';

const readIframe = (name) => readFileSync(new URL('../iframe/src/' + name, import.meta.url), 'utf8');

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makeMockWorkerEnv({ blocked = false, errorOnStart = false } = {}) {
  const urls = {
    createObjectURL: vi.fn((blob) => blob),
    revokeObjectURL: vi.fn(),
  };
  const terminate = vi.fn();
  const spawned = [];
  class MockWorker {
    constructor(blob) {
      if (blocked) throw new Error('CSP worker-src blocked');
      this.terminate = terminate;
      this.port = {
        postMessage: (data) => {
          globalThis.queueMicrotask(() => {
            this.onmessage?.({ data: structuredClone(data) });
          });
        },
      };
      spawned.push(this);
      if (errorOnStart) {
        globalThis.queueMicrotask(() => {
          this.onerror?.({ preventDefault: vi.fn() });
        });
        return;
      }
      blob.text().then((source) => {
        new Function('self', source)(this.port);
      });
    }
    postMessage(data) {
      globalThis.queueMicrotask(() => {
        this.port.onmessage?.({ data: structuredClone(data) });
      });
    }
  }
  return { MockWorker, urls, terminate, spawned };
}

async function loadSyncHarness(stubs) {
  vi.resetModules();
  vi.stubGlobal('document', stubs.document);
  vi.stubGlobal('window', stubs.window);
  const { state, ...utils } = await import('panel:sync-utils');
  for (const key of Object.keys(state)) delete state[key];
  Object.assign(state, stubs.state);
  for (const [key, value] of Object.entries({ ...utils, ...stubs, state })) {
    vi.stubGlobal(key, value);
  }
  const { mocks, ...api } = await import('panel:sync');
  return new Proxy(api, {
    get(target, key) {
      if (Object.hasOwn(mocks, key)) return mocks[key];
      return Object.hasOwn(target, key) ? target[key] : globalThis[key];
    },
    set(target, key, value) {
      if (Object.hasOwn(mocks, key)) mocks[key] = value;
      else vi.stubGlobal(key, value);
      return true;
    },
  });
}

function makeLargeReorderedJsonl(targetBytes) {
  const header = '{"type":"DOCHEAD","id":"doc-head","ticket":1}||{"docType":"PCB","uuid":"pcb-big","version":"1.0"}|';
  const headerAfter = '{"type":"DOCHEAD","id":"doc-head","ticket":2}||{"docType":"PCB","uuid":"pcb-big","version":"2.0"}|';
  const pad = 'x'.repeat(256);
  const records = [];
  let size = header.length + 1;
  let idx = 0;
  while (size < targetBytes) {
    const line = `{"type":"TRACK","id":"trk-${idx}","ticket":${idx + 1}}||{"net":"VDD","pad":"${pad}","pts":[${idx},0,${idx + 1},1]}|`;
    records.push(line);
    size += line.length + 1;
    idx += 1;
  }
  const before = [header, ...records].join('\n');
  // Reverse the track lines and bump ticket numbers to simulate reordered native source.
  const reordered = records.slice().reverse();
  const after = [headerAfter, ...reordered].join('\n');
  return { before, after, recordCount: records.length };
}

describe('readEdaProjectContext concurrency and precedence', () => {
  async function loadBridgeContext(edaMock) {
    vi.resetModules();
    const dom = new JSDOM('<!doctype html><input id="bridgeUrl"><span id="cfgTechSummary"></span>', {
      url: 'http://127.0.0.1/',
    });
    vi.stubGlobal('window', dom.window);
    vi.stubGlobal('document', dom.window.document);
    vi.stubGlobal('localStorage', dom.window.localStorage);
    vi.stubGlobal('eda', edaMock);
    const mod = await import('panel:bridge');
    return { ...mod, cleanup: () => dom.window.close() };
  }

  test('invokes getCurrentProjectInfo and getCurrentPcbInfo concurrently and preserves precedence', async () => {
    const projDef = deferred();
    const pcbDef = deferred();
    const docSpy = vi.fn();
    let projStarted = false;
    let pcbStarted = false;
    let bothInFlight = false;

    const { readEdaProjectContext, cleanup } = await loadBridgeContext({
      dmt_Project: {
        getCurrentProjectInfo: vi.fn(() => {
          projStarted = true;
          if (pcbStarted) bothInFlight = true;
          return projDef.promise;
        }),
      },
      dmt_Pcb: {
        getCurrentPcbInfo: vi.fn(() => {
          pcbStarted = true;
          if (projStarted) bothInFlight = true;
          return pcbDef.promise;
        }),
      },
      dmt_SelectControl: {
        getCurrentDocumentInfo: docSpy,
      },
    });

    try {
      const pending = readEdaProjectContext();
      // Both calls must be initiated before either resolves.
      await Promise.resolve();
      expect(projStarted).toBe(true);
      expect(pcbStarted).toBe(true);
      expect(bothInFlight).toBe(true);

      // Resolve PCB first, then Project — PCB's parentProjectUuid must still win over proj.uuid.
      pcbDef.resolve({ uuid: 'pcb-1', parentProjectUuid: 'proj-from-pcb', name: 'MainBoard' });
      projDef.resolve({ uuid: 'proj-from-proj', friendlyName: 'FriendlyProj' });

      const ctx = await pending;
      expect(ctx.projectUuid).toBe('proj-from-pcb');
      expect(ctx.projectName).toBe('FriendlyProj');
      expect(ctx.documentUuid).toBe('pcb-1');
      expect(ctx.boardName).toBe('MainBoard');
      expect(ctx.hasOpenProject).toBe(true);
      expect(ctx.hasOpenPcb).toBe(true);
      expect(ctx.probedProject).toBe(true);
      expect(ctx.probedPcb).toBe(true);
      expect(docSpy).not.toHaveBeenCalled();
    } finally {
      cleanup();
    }
  });

  test('preserves fields and falls back to getCurrentDocumentInfo when either call rejects', async () => {
    const docSpy = vi.fn().mockResolvedValue({
      uuid: 'doc-fallback',
      parentProjectUuid: 'proj-fallback',
      title: 'FallbackPCB',
      documentType: 3,
    });
    const { readEdaProjectContext, cleanup } = await loadBridgeContext({
      dmt_Project: {
        getCurrentProjectInfo: vi.fn().mockRejectedValue(new Error('no project')),
      },
      dmt_Pcb: {
        getCurrentPcbInfo: vi.fn().mockResolvedValue({ uuid: 'pcb-only', name: 'BoardOnly' }),
      },
      dmt_SelectControl: {
        getCurrentDocumentInfo: docSpy,
      },
    });
    try {
      const ctx = await readEdaProjectContext();
      expect(ctx.documentUuid).toBe('pcb-only');
      expect(ctx.boardName).toBe('BoardOnly');
      expect(ctx.hasOpenPcb).toBe(true);
      // Missing projectUuid triggers getCurrentDocumentInfo fallback.
      expect(docSpy).toHaveBeenCalledOnce();
    } finally {
      cleanup();
    }
  });
});

describe('clearEdaHighlights concurrency and fallback', () => {
  async function loadEdaModule(edaMock, initialHighlighted = []) {
    vi.resetModules();
    vi.stubGlobal('hasEda', () => true);
    vi.stubGlobal('eda', edaMock);
    const mod = await import('panel:eda');
    mod.state.highlightedNets = new Set(initialHighlighted);
    return mod;
  }

  test('runs independent clear APIs concurrently and skips per-net unhighlightNet when unhighlightAllNets succeeds', async () => {
    const d1 = deferred();
    const d2 = deferred();
    const d3 = deferred();
    const d4 = deferred();
    const started = [];
    const unhighlightNet = vi.fn();

    const { clearEdaHighlights, state } = await loadEdaModule({
      pcb_Net: {
        unhighlightAllNets: vi.fn(() => { started.push('all'); return d1.promise; }),
        unhighlightNet,
        unselectAllNets: vi.fn(() => { started.push('unselect'); return d3.promise; }),
      },
      pcb_SelectControl: {
        clearSelected: vi.fn(() => { started.push('clearSelected'); return d2.promise; }),
      },
      dmt_EditorControl: {
        removeIndicatorMarkers: vi.fn(() => { started.push('markers'); return d4.promise; }),
      },
    }, ['VDD', '3V3', 'GND']);

    const promise = clearEdaHighlights();
    await Promise.resolve();
    expect(state.highlightedNets.size).toBe(0);
    // All four independent clear APIs must start before any resolves.
    expect(started).toEqual(['all', 'clearSelected', 'unselect', 'markers']);

    d1.resolve();
    d2.resolve();
    d3.resolve();
    d4.resolve();
    await promise;
    expect(unhighlightNet).not.toHaveBeenCalled();
  });

  test('falls back to per-net unhighlightNet when unhighlightAllNets rejects', async () => {
    const unhighlightNet = vi.fn().mockResolvedValue(undefined);
    const { clearEdaHighlights } = await loadEdaModule({
      pcb_Net: {
        unhighlightAllNets: vi.fn().mockRejectedValue(new Error('unsupported')),
        unhighlightNet,
      },
    }, ['VDD', '5V']);

    await clearEdaHighlights();
    expect(unhighlightNet).toHaveBeenCalledTimes(2);
    expect(unhighlightNet).toHaveBeenCalledWith('VDD');
    expect(unhighlightNet).toHaveBeenCalledWith('5V');
  });
});

describe('VaultSecurity.sealUpload raw byte encryption', () => {
  async function loadVault() {
    vi.resetModules();
    const dom = new JSDOM('<!doctype html><input id="bridgeUrl"><span id="cfgTechSummary"></span>', {
      url: 'http://127.0.0.1/',
    });
    vi.stubGlobal('window', dom.window);
    vi.stubGlobal('document', dom.window.document);
    vi.stubGlobal('localStorage', dom.window.localStorage);
    const mod = await import('panel:bridge');
    mod.initBridgeUrl();
    return { ...mod, cleanup: () => dom.window.close() };
  }

  test('encrypts raw Uint8Array without invoking atob, preserves caller buffer, zeroes internal copy, and supports base64', async () => {
    const { VaultSecurity, cleanup } = await loadVault();
    const atobSpy = vi.spyOn(globalThis, 'atob');
    const fillSpy = vi.spyOn(Uint8Array.prototype, 'fill');

    try {
      const original = new Uint8Array([0x50, 0x4b, 0x03, 0x04, 1, 2, 3, 4, 5, 6, 7, 8]);
      const snapshot = original.slice();

      const ok = await VaultSecurity.sealUpload({
        filename: 'raw_board.epro2',
        bytes: original,
        identity: { documentUuid: 'pcb-1', projectUuid: 'proj-1' },
      });
      expect(ok).toBe(true);
      expect(atobSpy).not.toHaveBeenCalled();
      // Caller's live Uint8Array must remain intact and un-zeroed.
      expect(Array.from(original)).toEqual(Array.from(snapshot));
      // Internal plaintext copy must have been zeroed via fill(0).
      expect(fillSpy).toHaveBeenCalledWith(0);

      const opened = await VaultSecurity.openUpload();
      expect(opened).not.toBeNull();
      expect(opened.filename).toBe('raw_board.epro2');
      expect(Buffer.from(opened.base64, 'base64')).toEqual(Buffer.from(snapshot));

      // Also supports raw ArrayBuffer without invoking atob.
      const ab = snapshot.buffer.slice(0);
      const okAb = await VaultSecurity.sealUpload({
        filename: 'ab_board.epro2',
        bytes: ab,
      });
      expect(okAb).toBe(true);
      expect(atobSpy).not.toHaveBeenCalled();
      expect(Array.from(new Uint8Array(ab))).toEqual(Array.from(snapshot));

      // Existing base64-only callers remain supported.
      const b64 = Buffer.from(snapshot).toString('base64');
      const okB64 = await VaultSecurity.sealUpload({
        filename: 'b64_board.epro2',
        base64: b64,
      });
      expect(okB64).toBe(true);
      expect(atobSpy).toHaveBeenCalled();
      const openedB64 = await VaultSecurity.openUpload();
      expect(openedB64.base64).toBe(b64);
    } finally {
      cleanup();
    }
  });
});

describe('VaultSecurity.openUpload worker offload and invalidation', () => {
  async function loadVaultWithDom() {
    vi.resetModules();
    const dom = new JSDOM('<!doctype html><input id="bridgeUrl"><span id="cfgTechSummary"></span>', {
      url: 'http://127.0.0.1/',
    });
    vi.stubGlobal('window', dom.window);
    vi.stubGlobal('document', dom.window.document);
    vi.stubGlobal('localStorage', dom.window.localStorage);
    const mod = await import('panel:bridge');
    mod.initBridgeUrl();
    return { ...mod, cleanup: () => dom.window.close() };
  }

  function makePayload(size) {
    const bytes = new Uint8Array(size);
    for (let i = 0; i < bytes.length; i += 1) bytes[i] = ((i * 29 + 11) & 0xff) || 1;
    return bytes;
  }

  test('offloads payloads above 64 KiB to BoardLoadWorker.encodeBase64 and matches BridgeProtocol output', async () => {
    const workerEnv = makeMockWorkerEnv();
    vi.stubGlobal('Worker', workerEnv.MockWorker);
    const createUrlSpy = vi.spyOn(URL, 'createObjectURL').mockImplementation((blob) => /** @type {any} */ (blob));
    const revokeUrlSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

    const { BoardLoadWorker } = await import('panel:board-worker');
    const encodeSpy = vi.spyOn(BoardLoadWorker, 'encodeBase64');
    vi.stubGlobal('BoardLoadWorker', BoardLoadWorker);

    const { VaultSecurity, BridgeProtocol, cleanup } = await loadVaultWithDom();
    try {
      const payload = makePayload(128 * 1024 + 7);
      const expectedB64 = BridgeProtocol.arrayBufferToBase64(payload);
      expect(await VaultSecurity.sealUpload({ filename: 'large.epro2', bytes: payload })).toBe(true);

      const opened = await VaultSecurity.openUpload();
      expect(opened).not.toBeNull();
      expect(opened.filename).toBe('large.epro2');
      expect(opened.base64).toBe(expectedB64);
      expect(encodeSpy).toHaveBeenCalledTimes(1);
      expect(encodeSpy.mock.calls[0][0]).toBeInstanceOf(Uint8Array);
      expect(encodeSpy.mock.calls[0][0].byteLength).toBe(payload.byteLength);
      expect(workerEnv.spawned.length).toBe(1);
      expect(workerEnv.terminate).toHaveBeenCalledTimes(1);
      expect(createUrlSpy).toHaveBeenCalledTimes(1);
      expect(revokeUrlSpy).toHaveBeenCalledTimes(1);
    } finally {
      cleanup();
    }
  });

  test('zeroes decrypted plaintext bytes only after awaiting BoardLoadWorker.encodeBase64 on resolve and reject', async () => {
    let capturedBytes = null;
    let gate = deferred();
    let started = deferred();
    vi.stubGlobal('BoardLoadWorker', {
      encodeBase64: vi.fn((bytes) => {
        capturedBytes = bytes;
        started.resolve();
        return gate.promise;
      }),
    });

    const { VaultSecurity, BridgeProtocol, cleanup } = await loadVaultWithDom();
    try {
      const payload = makePayload(70 * 1024);
      const expectedB64 = BridgeProtocol.arrayBufferToBase64(payload);
      expect(await VaultSecurity.sealUpload({ filename: 'zero_order.epro2', bytes: payload })).toBe(true);

      const pending = VaultSecurity.openUpload();
      await started.promise;
      // Plaintext buffer must remain intact while async worker encoding is in flight.
      expect(capturedBytes).toBeInstanceOf(Uint8Array);
      expect(Array.from(capturedBytes.subarray(0, 64))).toEqual(Array.from(payload.subarray(0, 64)));

      gate.resolve(expectedB64);
      const opened = await pending;
      expect(opened?.base64).toBe(expectedB64);
      expect(capturedBytes.every((b) => b === 0)).toBe(true);

      // Plaintext buffer must also be zeroed when encodeBase64 rejects.
      capturedBytes = null;
      gate = deferred();
      started = deferred();
      const pendingErr = VaultSecurity.openUpload();
      await started.promise;
      expect(capturedBytes.some((b) => b !== 0)).toBe(true);
      gate.reject(new Error('worker encode failed'));
      await expect(pendingErr).rejects.toThrow('worker encode failed');
      expect(capturedBytes.every((b) => b === 0)).toBe(true);
    } finally {
      cleanup();
    }
  });

  test('returns null if vault state or origin changes while BoardLoadWorker.encodeBase64 is in flight', async () => {
    const cases = [
      {
        name: 'clearUpload',
        invalidate: async ({ VaultSecurity }) => { VaultSecurity.clearUpload(); },
      },
      {
        name: 'rotateVaultKey',
        invalidate: async ({ VaultSecurity }) => { VaultSecurity.rotateVaultKey(); },
      },
      {
        name: 'newer sealUpload',
        invalidate: async ({ VaultSecurity }) => {
          await VaultSecurity.sealUpload({ filename: 'newer.epro2', bytes: makePayload(1024) });
        },
      },
    ];

    for (const tc of cases) {
      let capturedBytes = null;
      const gate = deferred();
      const started = deferred();
      vi.stubGlobal('BoardLoadWorker', {
        encodeBase64: vi.fn((bytes) => {
          capturedBytes = bytes;
          started.resolve();
          return gate.promise;
        }),
      });

      const env = await loadVaultWithDom();
      try {
        const payload = makePayload(72 * 1024);
        expect(await env.VaultSecurity.sealUpload({ filename: `${tc.name}.epro2`, bytes: payload })).toBe(true);

        const pending = env.VaultSecurity.openUpload();
        await started.promise;
        await tc.invalidate(env);
        gate.resolve('STALE_BASE64');

        expect(await pending).toBeNull();
        expect(capturedBytes.every((b) => b === 0)).toBe(true);
      } finally {
        env.cleanup();
      }
    }

    // Verify pure origin switch (record === upload, but getValidatedBridgeBase() changed) returns null.
    let currentOrigin = 'http://127.0.0.1:49620';
    let capturedOriginBytes = null;
    const originGate = deferred();
    const originStarted = deferred();
    const vaultSrc = [
      readIframe('js/bridge_protocol.js'),
      readIframe('js/sha256_fallback.js'),
      readIframe('js/vault_security.js'),
      'return VaultSecurity;',
    ].join('\n');
    const isolatedState = { lastUpload: null };
    const isolatedVault = new Function(
      'state',
      'AppStore',
      'getValidatedBridgeBase',
      'arrayBufferToBase64',
      'BoardLoadWorker',
      'localStorage',
      vaultSrc,
    )(
      isolatedState,
      { patchBoard: (patch) => Object.assign(isolatedState, patch) },
      () => currentOrigin,
      (buf) => Buffer.from(buf).toString('base64'),
      {
        encodeBase64: (bytes) => {
          capturedOriginBytes = bytes;
          originStarted.resolve();
          return originGate.promise;
        },
      },
      { getItem: () => null, setItem: () => {}, removeItem: () => {} },
    );

    const payload = makePayload(72 * 1024);
    expect(await isolatedVault.sealUpload({ filename: 'origin_switch.epro2', bytes: payload })).toBe(true);
    const pendingOrigin = isolatedVault.openUpload();
    await originStarted.promise;
    currentOrigin = 'http://127.0.0.1:49621';
    originGate.resolve('STALE_ORIGIN_BASE64');
    expect(await pendingOrigin).toBeNull();
    expect(capturedOriginBytes.every((b) => b === 0)).toBe(true);
  });

  test('falls back to arrayBufferToBase64 when BoardLoadWorker is absent', async () => {
    vi.stubGlobal('BoardLoadWorker', undefined);
    const { VaultSecurity, BridgeProtocol, cleanup } = await loadVaultWithDom();
    const fillSpy = vi.spyOn(Uint8Array.prototype, 'fill');
    try {
      const payload = makePayload(128 * 1024 + 5);
      const expectedB64 = BridgeProtocol.arrayBufferToBase64(payload);
      expect(await VaultSecurity.sealUpload({ filename: 'fallback.epro2', bytes: payload })).toBe(true);

      fillSpy.mockClear();
      const opened = await VaultSecurity.openUpload();
      expect(opened).not.toBeNull();
      expect(opened.filename).toBe('fallback.epro2');
      expect(opened.base64).toBe(expectedB64);
      expect(fillSpy).toHaveBeenCalledWith(0);
    } finally {
      cleanup();
    }
  });
});

describe('BoardLoadWorker parity, >2 MiB reordered JSONL, and fallback', () => {
  const workerBundle = [
    readIframe('js/bridge_protocol.js'),
    readIframe('js/board_load_worker.js'),
  ].join('\n');
  const { code: minifiedBundle } = transformSync(workerBundle, {
    minifyWhitespace: true,
    charset: 'utf8',
    legalComments: 'none',
  });

  function loadWorkerModule(workerOpts = {}) {
    const env = makeMockWorkerEnv(workerOpts);
    const mod = new Function('Worker', 'URL', 'Blob', minifiedBundle +
      '\nreturn { BridgeProtocol, BoardLoadWorker };')(env.MockWorker, env.urls, Blob);
    return { ...mod, ...env };
  }

  test('produces base64 and sameEditorSource results identical to BridgeProtocol and cleans up disposable workers', async () => {
    const { BridgeProtocol, BoardLoadWorker, terminate, urls, spawned } = loadWorkerModule();

    const payload = new Uint8Array(128 * 1024 + 7);
    for (let i = 0; i < payload.length; i += 1) payload[i] = (i * 31 + 17) & 0xff;
    const expectedB64 = BridgeProtocol.arrayBufferToBase64(payload);
    const workerB64 = await BoardLoadWorker.encodeBase64(payload);

    expect(workerB64).toBe(expectedB64);
    expect(payload.byteLength).toBe(128 * 1024 + 7); // caller buffer not detached
    expect(spawned.length).toBe(1);
    expect(terminate).toHaveBeenCalledTimes(1);
    expect(urls.revokeObjectURL).toHaveBeenCalledTimes(1);

    // Reordered JSONL > 2 MiB: synchronous BridgeProtocol returns false due to 2 MiB cap,
    // while BoardLoadWorker canonicalizes off the main thread and returns true.
    const { before, after } = makeLargeReorderedJsonl(2.2 * 1024 * 1024);
    expect(before.length).toBeGreaterThan(2 * 1024 * 1024);
    expect(BridgeProtocol.sameEditorSource(before, after)).toBe(false);
    expect(await BoardLoadWorker.sameEditorSource(before, after)).toBe(true);
    expect(await BoardLoadWorker.sameEditorSource(before, after.replace('"net":"VDD"', '"net":"GND"'))).toBe(false);
    expect(terminate).toHaveBeenCalledTimes(3);
    expect(urls.revokeObjectURL).toHaveBeenCalledTimes(3);
  });

  test('falls back cleanly to chunked async main-thread execution when Worker throws or errors on startup', async () => {
    const blockedEnv = loadWorkerModule({ blocked: true });
    const payload = new Uint8Array(12288 * 140 + 5); // > 1.5 MiB to exercise multi-slice chunked fallback
    for (let i = 0; i < payload.length; i += 1) payload[i] = (i * 13 + 7) & 0xff;

    const expected = blockedEnv.BridgeProtocol.arrayBufferToBase64(payload);
    const actual = await blockedEnv.BoardLoadWorker.encodeBase64(payload);
    expect(actual).toBe(expected);
    expect(blockedEnv.urls.revokeObjectURL).toHaveBeenCalledTimes(1);

    const errorEnv = loadWorkerModule({ errorOnStart: true });
    const actualOnErr = await errorEnv.BoardLoadWorker.encodeBase64(payload);
    expect(actualOnErr).toBe(expected);
    expect(errorEnv.terminate).toHaveBeenCalledTimes(1);
    expect(errorEnv.urls.revokeObjectURL).toHaveBeenCalledTimes(1);

    const smallA = '{"type":"DOCHEAD","id":"h","ticket":1}||{"docType":"PCB","uuid":"u1"}|\n{"type":"TRACK","id":"t1"}||{"net":"3V3"}|';
    const smallB = '{"type":"DOCHEAD","id":"h","ticket":2}||{"docType":"PCB","uuid":"u1"}|\n{"type":"TRACK","id":"t1"}||{"net":"3V3"}|';
    expect(await blockedEnv.BoardLoadWorker.sameEditorSource(smallA, smallB, { thresholdChars: 1 })).toBe(true);
  });
});

describe('Board loading flow: context reuse, overlapped inspect/seal/intent, and >2 MiB reordered source', () => {
  function makeBoardEnv(overrides = {}) {
    const noop = () => {};
    let doc = 'pcb-1';
    let contextProbes = 0;
    let exportCalls = 0;
    const sealCalls = [];
    const zipBytes = boardZip({ 'board.epru': 'pcb-data-v1' }, 2025, false);

    const elements = new Map();
    const getEl = (id) => {
      if (!elements.has(id)) {
        elements.set(id, {
          value: '',
          textContent: '',
          title: '',
          innerHTML: '',
          disabled: false,
          dataset: {},
          style: {},
          classList: { toggle: noop, add: noop, remove: noop },
          appendChild: noop,
          replaceChildren: noop,
          options: [],
        });
      }
      return elements.get(id);
    };

    const baseStubs = {
      state: {
        boardReadVersion: 0,
        canvasRevision: 0,
        requestGen: 0,
        railSelectionVersion: 0,
        activeBusyTasks: 0,
        connected: true,
        rails: [],
        highlightedNets: new Set(),
      },
      BUILD_STAMP: 'test',
      CLIENT_ID: 'test-client',
      window: {
        addEventListener: noop,
        sessionStorage: { setItem: noop, getItem: () => null },
      },
      document: {
        addEventListener: noop,
        removeEventListener: noop,
        createElement: () => ({ value: '', textContent: '' }),
        querySelector: () => null,
        querySelectorAll: () => [],
      },
      eda: {
        sys_FileManager: {
          getDocumentFile: vi.fn(async () => {
            exportCalls += 1;
            return zipBytes;
          }),
        },
      },
      readEdaProjectContext: vi.fn(async () => {
        contextProbes += 1;
        return {
          hasEda: true,
          projectUuid: 'proj-1',
          projectName: 'ProjA',
          documentUuid: doc,
          boardName: 'BoardA',
          hasOpenProject: true,
          hasOpenPcb: true,
          probedProject: true,
          probedPcb: true,
        };
      }),
      hasEda: () => true,
      getValidatedBridgeBase: () => 'http://127.0.0.1:49620',
      isLoopbackEndpointUrl: () => true,
      btoa,
      VaultSecurity: {
        sealUpload: vi.fn(async (payload, valid) => {
          sealCalls.push(payload);
          return valid();
        }),
        clearUpload: noop,
      },
      bridgeRequest: vi.fn(async (path) => {
        if (path === '/api/v1/inspect') {
          return {
            board_token: 'tok-1',
            filename: 'BoardA.epro2',
            rails: [{ net: 'VDD_3V3', analyzable: true }],
            default_rail: 'VDD_3V3',
          };
        }
        if (path.startsWith('/api/v1/intent')) {
          return { source: 'auto', rails: [] };
        }
        return {};
      }),
      $: getEl,
      showBanner: noop,
      showErrorBanner: (e) => { throw e; },
      TopologyWorkbench: { invalidate: noop, markStale: noop },
      AppStore: { refresh: noop, clearSelection: noop },
      updateDirtyUi: noop,
      hideCanvasTooltip: noop,
      renderParseWarningsBar: noop,
      updateCachePill: noop,
      updateRailsTabBadge: noop,
      renderHeatmap: noop,
      renderRightPane: noop,
      renderLayerTabs: noop,
      renderKpis: noop,
      clearEdaHighlights: vi.fn(async () => {}),
      setParseWarnings: noop,
      setConnStatus: noop,
      updateIntentToggleLabel: noop,
      renderIntentDrawer: noop,
      renderDevicePowerEditor: noop,
      applyIntentResponseToState: noop,
      ...overrides,
    };

    return {
      stubs: baseStubs,
      setDoc: (next) => { doc = next; },
      getCounts: () => ({ contextProbes, exportCalls, sealCalls }),
    };
  }

  test('autoLoadOpenPcbIfReady reuses its context snapshot in handleReadCurrentPcb and aborts on mid-sync board switch', async () => {
    const env = makeBoardEnv();
    const ctx = await loadSyncHarness(env.stubs);
    ctx.renderRailQuickBar = () => {};
    ctx.updateRailsTabBadge = () => {};
    ctx.invalidateStitchPreview = () => {};
    ctx.markStitchStale = () => {};
    ctx.applyIntentResponseToState = () => {};

    const res = await ctx.autoLoadOpenPcbIfReady({ silent: false, autoAnalyze: false });
    expect(ctx.state.lastBoardSyncError).toBeNull();
    expect(res?.board_token).toBe('tok-1');
    // 1 initial probe in autoLoadOpenPcbIfReady (reused in handleReadCurrentPcb),
    // 1 post-export guard, 1 post-inspect guard = 3 total (down from 4).
    expect(env.getCounts().contextProbes).toBe(3);
    // Raw archive bytes must be passed into VaultSecurity.sealUpload.
    expect(env.getCounts().sealCalls.length).toBe(1);
    expect(env.getCounts().sealCalls[0].bytes).toBeInstanceOf(Uint8Array);
    expect(env.getCounts().sealCalls[0].bytes.byteLength).toBeGreaterThan(0);

    // Mid-sync board switch during getDocumentFile must abort cleanly without mutating boardToken.
    const prevToken = ctx.state.boardToken;
    env.stubs.eda.sys_FileManager.getDocumentFile = vi.fn(async () => {
      env.setDoc('pcb-switched');
      return boardZip({ 'board.epru': 'pcb-data-v2' }, 2026, false);
    });
    const aborted = await ctx.handleReadCurrentPcb({ silent: true, autoAnalyze: false });
    expect(aborted).toBeNull();
    expect(ctx.state.boardToken).toBe(prevToken);
  });

  test('inspectBoardBase64 overlaps clearEdaHighlights, VaultSecurity.sealUpload, and /api/v1/intent and respects staleness', async () => {
    const clearDef = deferred();
    const sealDef = deferred();
    const intentDef = deferred();
    const started = [];

    const env = makeBoardEnv({
      clearEdaHighlights: vi.fn(() => {
        started.push('clear');
        return clearDef.promise;
      }),
      VaultSecurity: {
        sealUpload: vi.fn((payload, valid) => {
          started.push('seal');
          return sealDef.promise.then(() => valid());
        }),
        clearUpload: () => {},
      },
      bridgeRequest: vi.fn((path) => {
        if (path === '/api/v1/inspect') {
          return Promise.resolve({
            board_token: 'tok-overlap',
            filename: 'BoardA.epro2',
            rails: [{ net: 'VDD_3V3', analyzable: true }],
            default_rail: 'VDD_3V3',
          });
        }
        if (path.startsWith('/api/v1/intent')) {
          started.push('intent');
          return intentDef.promise;
        }
        return Promise.resolve({});
      }),
    });

    const ctx = await loadSyncHarness(env.stubs);
    ctx.renderRailQuickBar = () => {};
    ctx.updateRailsTabBadge = () => {};
    ctx.invalidateStitchPreview = () => {};
    ctx.markStitchStale = () => {};
    ctx.applyIntentResponseToState = () => {};

    const pending = ctx.inspectBoardBase64('BoardA.epro2', 'AAAA', {
      silent: true,
      autoAnalyze: false,
      rawBytes: new Uint8Array([1, 2, 3]),
    });

    // Wait for /api/v1/inspect to resolve and trigger the overlapped tasks.
    await new Promise((r) => setTimeout(r, 10));
    expect(started).toContain('clear');
    expect(started).toContain('seal');
    expect(started).toContain('intent');
    // State must not be mutated yet while clear + seal are still pending.
    expect(ctx.state.boardToken).toBeUndefined();

    // Now test staleness: bump boardReadVersion before clear/seal settle.
    ctx.state.boardReadVersion += 1;
    clearDef.resolve();
    sealDef.resolve();
    intentDef.resolve({ source: 'auto', rails: [] });
    const staleResult = await pending;
    expect(staleResult).toBeNull();
    expect(ctx.state.boardToken).toBeUndefined();
  });

  test('reordered JSONL > 2 MiB does not trigger a duplicate getDocumentFile export when worker is available', async () => {
    const workerEnv = makeMockWorkerEnv();
    vi.stubGlobal('Worker', workerEnv.MockWorker);
    const createUrlSpy = vi.spyOn(URL, 'createObjectURL').mockImplementation((blob) => /** @type {any} */ (blob));
    const revokeUrlSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

    const { before, after } = makeLargeReorderedJsonl(2.2 * 1024 * 1024);
    let sourceReadCount = 0;
    const env = makeBoardEnv();
    env.stubs.eda.sys_FileManager.getDocumentSource = vi.fn(async () => {
      sourceReadCount += 1;
      return sourceReadCount === 1 ? before : after;
    });

    const ctx = await loadSyncHarness(env.stubs);
    ctx.renderRailQuickBar = () => {};
    ctx.updateRailsTabBadge = () => {};
    ctx.invalidateStitchPreview = () => {};
    ctx.markStitchStale = () => {};
    ctx.applyIntentResponseToState = () => {};

    const res = await ctx.handleReadCurrentPcb({ silent: false, autoAnalyze: false });
    expect(ctx.state.lastBoardSyncError).toBeNull();
    expect(res?.board_token).toBe('tok-1');
    expect(sourceReadCount).toBe(2);
    // Worker canonicalized the >2 MiB reordered source, avoiding the duplicate getDocumentFile export.
    expect(env.getCounts().exportCalls).toBe(1);
    expect(workerEnv.terminate).toHaveBeenCalled();
    expect(createUrlSpy).toHaveBeenCalled();
    expect(revokeUrlSpy).toHaveBeenCalled();
  });

  test('handleLocalFileChange passes raw bytes directly to VaultSecurity.sealUpload', async () => {
    const env = makeBoardEnv();
    const ctx = await loadSyncHarness(env.stubs);
    ctx.renderRailQuickBar = () => {};
    ctx.updateRailsTabBadge = () => {};
    ctx.invalidateStitchPreview = () => {};
    ctx.markStitchStale = () => {};
    ctx.applyIntentResponseToState = () => {};
    ctx.state.autoAnalyzeOnLoad = false;

    const rawZip = boardZip({ 'board.epru': 'local-file-content' }, 2025, false);
    const fakeFile = {
      name: 'local_board.epro2',
      arrayBuffer: async () => rawZip.buffer.slice(rawZip.byteOffset, rawZip.byteOffset + rawZip.byteLength),
    };
    await ctx.handleLocalFileChange({ target: { files: [fakeFile], value: 'local_board.epro2' } });
    expect(env.getCounts().sealCalls.length).toBe(1);
    expect(env.getCounts().sealCalls[0].bytes).toBeInstanceOf(Uint8Array);
    expect(env.getCounts().sealCalls[0].bytes.byteLength).toBe(rawZip.byteLength);
  });
});

describe('Before-and-after benchmark on synthetic board fixture', () => {
  test('measures reduced host IPC round-trips, zero atob decode in sealUpload, and reduced main-thread blocking', async () => {
    const fullBench = process.env.EPRJPHYS_FULL_BOARD_BENCH === '1';
    const FIXTURE_SIZE = fullBench ? 20 * 1024 * 1024 : 256 * 1024;
    const boardBytes = new Uint8Array(FIXTURE_SIZE);
    for (let i = 0; i < boardBytes.length; i += 4096) {
      boardBytes[i] = (i >>> 12) & 0xff;
    }

    vi.resetModules();
    const dom = new JSDOM('<!doctype html><input id="bridgeUrl"><span id="cfgTechSummary"></span>', {
      url: 'http://127.0.0.1/',
    });
    vi.stubGlobal('window', dom.window);
    vi.stubGlobal('document', dom.window.document);
    vi.stubGlobal('localStorage', dom.window.localStorage);

    try {
      const { VaultSecurity, BridgeProtocol, initBridgeUrl } = await import('panel:bridge');
      initBridgeUrl();

      // 1. Verify baseline synchronous base64 + atob decode in sealUpload (before).
      const b64 = BridgeProtocol.arrayBufferToBase64(boardBytes);

      const atobSpy = vi.spyOn(globalThis, 'atob');
      await VaultSecurity.sealUpload({ filename: 'bench_20mb.epro2', base64: b64 });
      const beforeAtobCalls = atobSpy.mock.calls.length;

      // 2. Verify raw-bytes sealUpload (after) avoids atob decoding entirely.
      atobSpy.mockClear();
      await VaultSecurity.sealUpload({ filename: 'bench_20mb.epro2', bytes: boardBytes });
      const afterAtobCalls = atobSpy.mock.calls.length;

      expect(beforeAtobCalls).toBe(1);
      expect(afterAtobCalls).toBe(0);

      // 3. Verify readEdaProjectContext dispatches project and PCB IPC queries concurrently
      //    using a two-party deferred barrier (would deadlock if executed sequentially).
      let ipcInFlight = 0;
      let maxIpcInFlight = 0;
      const waiters = [];
      const barrierIpc = (value) => new Promise((resolve) => {
        ipcInFlight += 1;
        if (ipcInFlight > maxIpcInFlight) maxIpcInFlight = ipcInFlight;
        waiters.push(() => {
          ipcInFlight -= 1;
          resolve(value);
        });
        if (waiters.length === 2) {
          while (waiters.length) waiters.shift()();
        }
      });

      vi.stubGlobal('eda', {
        dmt_Project: { getCurrentProjectInfo: () => barrierIpc({ uuid: 'p1', name: 'P1' }) },
        dmt_Pcb: { getCurrentPcbInfo: () => barrierIpc({ uuid: 'd1', name: 'D1' }) },
      });
      const { readEdaProjectContext } = await import('panel:bridge');
      const ctx = await readEdaProjectContext();

      expect(ctx.documentUuid).toBe('d1');
      expect(maxIpcInFlight).toBe(2);

      // 4. Verify worker-offloaded encoding returns an unsettled Promise synchronously on the main thread.
      const { BoardLoadWorker } = await import('panel:board-worker');
      const workerEnv = makeMockWorkerEnv();
      vi.stubGlobal('Worker', workerEnv.MockWorker);
      vi.spyOn(URL, 'createObjectURL').mockImplementation((blob) => /** @type {any} */ (blob));
      vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

      let settledSync = false;
      const workerPromise = BoardLoadWorker.encodeBase64(boardBytes);
      workerPromise.then(() => { settledSync = true; });
      expect(settledSync).toBe(false);
      const workerB64 = await workerPromise;

      expect(workerB64.length).toBe(b64.length);
      expect(settledSync).toBe(true);
    } finally {
      dom.window.close();
    }
  });
});
