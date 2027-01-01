// @vitest-environment node
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, expect, test, vi } from 'vitest';
import { boardZip } from './board_zip.mjs';

const distHostSrc = readFileSync(new URL('../dist/index.js', import.meta.url), 'utf8');

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function loadHostBundle({ WorkerImpl, urls, setTimeoutImpl, clearTimeoutImpl, edaImpl } = {}) {
  const realSetTimeout = globalThis.setTimeout;
  const realClearTimeout = globalThis.clearTimeout;
  const fn = new Function(
    'Worker',
    'URL',
    'Blob',
    'setTimeout',
    'clearTimeout',
    'eda',
    distHostSrc + '\nreturn edaEsbuildExportName;',
  );
  return fn(
    WorkerImpl,
    urls || URL,
    Blob,
    setTimeoutImpl || realSetTimeout,
    clearTimeoutImpl || realClearTimeout,
    edaImpl,
  );
}

function makeMockWorkerEnv({ blocked = false, onPostMessage = null } = {}) {
  const blobUrls = new Map();
  let nextId = 0;
  const urls = {
    createObjectURL: vi.fn((blob) => {
      const id = 'blob:mock-' + (++nextId);
      blobUrls.set(id, blob);
      return id;
    }),
    revokeObjectURL: vi.fn((id) => {
      blobUrls.delete(id);
    }),
  };
  const terminate = vi.fn();
  const spawned = [];
  const ops = [];

  class MockWorker {
    constructor(url) {
      if (blocked) throw new Error('CSP worker-src blocked');
      const blob = blobUrls.get(url);
      this.terminate = terminate;
      this.port = {
        postMessage: (data) => {
          globalThis.queueMicrotask(() => {
            this.onmessage?.({ data: structuredClone(data) });
          });
        },
      };
      spawned.push(this);
      blob.text().then((source) => {
        new Function('self', source)(this.port);
      });
    }
    postMessage(data) {
      ops.push(data?.op);
      const run = () => {
        globalThis.queueMicrotask(() => {
          this.port.onmessage?.({ data: structuredClone(data) });
        });
      };
      if (typeof onPostMessage === 'function') {
        onPostMessage(data, run);
      } else {
        run();
      }
    }
  }

  return { MockWorker, urls, terminate, spawned, ops };
}

function buildLargeNativePcb({ targetBytes, ticket = 1, width = 10, crlf = false, trailingPipe = true }) {
  const sep = crlf ? '\r\n' : '\n';
  const head = [
    `{"type":"DOCHEAD","id":"doc-head","ticket":${ticket}}||{"docType":"PCB","uuid":"pcb_1","client":"cli_${ticket}","version":"${ticket}","editVersion":"4.1.${ticket}","updateTime":${1700000000 + ticket}}|`,
    `{"type":"ACTIVE_LAYER"}||{"layerId":${ticket % 2 === 0 ? 2 : 1}}|`,
    `{"type":"CANVAS"}||{"zoom":${1 + ticket * 0.1},"x":${ticket}}|`,
  ];
  const line = `{"type":"LINE","ticket":1,"id":"l1"}||{"width":${width},"netName":"VDD_3V3","layerId":1,"pts":[10,20,30,40,50,60,70,80]}|`;
  const count = Math.max(1, Math.ceil(targetBytes / (line.length + 1)));
  const lines = [...head];
  for (let i = 0; i < count; i += 1) {
    lines.push(line);
  }
  const last = `{"type":"LINE","ticket":1,"id":"l_end"}||{"width":${width},"netName":"GND","layerId":1}` + (trailingPipe ? '|' : '');
  lines.push(last);
  return lines.join(sep) + (crlf ? '\r\n' : '');
}

function makeLargeBytes(size) {
  const out = new Uint8Array(size);
  for (let i = 0; i < out.length; i += 1) {
    out[i] = (i * 37 + 13) & 0xff;
  }
  return out;
}

describe('host background mirror concurrency, worker offload, and chunked fallback', () => {
  test('overlaps BoardLoadWorker.encodeBase64 with the second getDocumentSource() IPC read via a two-party barrier', async () => {
    const rawZip = makeLargeBytes(96 * 1024 + 5);
    const snapBefore = buildLargeNativePcb({ targetBytes: 80 * 1024, ticket: 1 });
    const snapAfter = buildLargeNativePcb({ targetBytes: 80 * 1024, ticket: 2, crlf: true, trailingPipe: false });

    // Deterministic two-party barrier: neither the base64 worker nor the second
    // getDocumentSource() IPC call can complete until BOTH have started.
    // Reversion to sequential execution would deadlock and fail this test.
    let workerStarted = false;
    let secondSourceStarted = false;
    let maxOverlap = 0;
    let inFlight = 0;
    const releaseBoth = [];
    const tryReleaseBarrier = () => {
      if (workerStarted && secondSourceStarted) {
        while (releaseBoth.length) releaseBoth.shift()();
      }
    };

    const workerEnv = makeMockWorkerEnv({
      onPostMessage(data, run) {
        if (data?.op === 'base64') {
          workerStarted = true;
          inFlight += 1;
          if (inFlight > maxOverlap) maxOverlap = inFlight;
          releaseBoth.push(() => {
            inFlight -= 1;
            run();
          });
          tryReleaseBarrier();
          return;
        }
        run();
      },
    });

    let pollHostFn = null;
    let sourceReads = 0;
    let pendingCommand = { id: 'cmd-overlap', action: 'mirror', document_uuid: 'pcb_1', project_uuid: 'proj_1' };
    const inspectPayloads = [];
    const realSetTimeout = globalThis.setTimeout;

    const host = loadHostBundle({
      WorkerImpl: workerEnv.MockWorker,
      urls: workerEnv.urls,
      setTimeoutImpl: (fn, ms) => {
        if (fn && fn.name === 'pollHost') {
          pollHostFn = fn;
          return 1;
        }
        return realSetTimeout(fn, ms);
      },
      edaImpl: {
        dmt_SelectControl: {
          getCurrentDocumentInfo: async () => ({ documentType: 3, uuid: 'pcb_1', parentProjectUuid: 'proj_1' }),
        },
        dmt_Pcb: {
          getCurrentPcbInfo: async () => ({ uuid: 'pcb_1', name: 'MainBoard', parentProjectUuid: 'proj_1' }),
        },
        sys_FileManager: {
          getDocumentSource: () => {
            sourceReads += 1;
            if (sourceReads === 1) return Promise.resolve(snapBefore);
            secondSourceStarted = true;
            inFlight += 1;
            if (inFlight > maxOverlap) maxOverlap = inFlight;
            return new Promise((resolve) => {
              releaseBoth.push(() => {
                inFlight -= 1;
                resolve(snapAfter);
              });
              tryReleaseBarrier();
            });
          },
          getDocumentFile: async () => ({
            name: 'MainBoard.epro2',
            arrayBuffer: async () => rawZip.buffer.slice(rawZip.byteOffset, rawZip.byteOffset + rawZip.byteLength),
          }),
        },
        sys_ClientUrl: {
          request: async (url, _method, body) => {
            const req = body ? JSON.parse(body) : {};
            if (url.endsWith('/status')) return { status: 200, data: { ok: true, service: 'eprjphys-daemon' } };
            if (url.endsWith('/inspect')) {
              inspectPayloads.push(req);
              return { status: 200, data: { ok: true, board_token: 'tok-overlap' } };
            }
            if (url.endsWith('/heartbeat')) {
              const cmd = pendingCommand;
              pendingCommand = null;
              return { status: 200, data: { ok: true, workbench_command: cmd } };
            }
            return { status: 200, data: { ok: true } };
          },
        },
      },
    });

    host.activate();
    assert.ok(pollHostFn);
    await pollHostFn();

    expect(maxOverlap).toBe(2);
    expect(sourceReads).toBe(2);
    expect(workerEnv.ops).toEqual(['base64', 'sameEditorSource']);
    expect(workerEnv.terminate).toHaveBeenCalledTimes(2);
    expect(workerEnv.urls.revokeObjectURL).toHaveBeenCalledTimes(2);
    expect(inspectPayloads).toHaveLength(1);
    expect(inspectPayloads[0].content_base64).toBe(host.BridgeProtocol.arrayBufferToBase64(rawZip));
    expect(inspectPayloads[0].editor_source).toBe(snapBefore);

    await host.deactivate();
  }, 5000);

  test('clears editor_source when second getDocumentSource() rejects, throws synchronously, or sees a real edit', async () => {
    const rawZip = boardZip({ 'PCB/board.epcb2': 'pcb-body' });
    const snapBefore = buildLargeNativePcb({ targetBytes: 72 * 1024, ticket: 1, width: 10 });
    const snapEdited = buildLargeNativePcb({ targetBytes: 72 * 1024, ticket: 2, width: 16 });

    for (const mode of ['reject', 'syncThrow', 'edited']) {
      const workerEnv = makeMockWorkerEnv();
      let pollHostFn = null;
      let sourceReads = 0;
      let pendingCommand = { id: 'cmd-' + mode, action: 'mirror', document_uuid: 'pcb_1', project_uuid: 'proj_1' };
      const inspectPayloads = [];
      const realSetTimeout = globalThis.setTimeout;

      const host = loadHostBundle({
        WorkerImpl: workerEnv.MockWorker,
        urls: workerEnv.urls,
        setTimeoutImpl: (fn, ms) => {
          if (fn && fn.name === 'pollHost') {
            pollHostFn = fn;
            return 1;
          }
          return realSetTimeout(fn, ms);
        },
        edaImpl: {
          dmt_SelectControl: {
            getCurrentDocumentInfo: async () => ({ documentType: 3, uuid: 'pcb_1', parentProjectUuid: 'proj_1' }),
          },
          dmt_Pcb: {
            getCurrentPcbInfo: async () => ({ uuid: 'pcb_1', name: 'MainBoard', parentProjectUuid: 'proj_1' }),
          },
          sys_FileManager: {
            getDocumentSource: () => {
              sourceReads += 1;
              if (sourceReads === 1) return Promise.resolve(snapBefore);
              if (mode === 'reject') return Promise.reject(new Error('ipc disconnect'));
              if (mode === 'syncThrow') throw new Error('sync host error');
              return Promise.resolve(snapEdited);
            },
            getDocumentFile: async () => ({
              name: 'MainBoard.epro2',
              arrayBuffer: async () => rawZip.buffer.slice(rawZip.byteOffset, rawZip.byteOffset + rawZip.byteLength),
            }),
          },
          sys_ClientUrl: {
            request: async (url, _method, body) => {
              const req = body ? JSON.parse(body) : {};
              if (url.endsWith('/status')) return { status: 200, data: { ok: true, service: 'eprjphys-daemon' } };
              if (url.endsWith('/inspect')) {
                inspectPayloads.push(req);
                return { status: 200, data: { ok: true, board_token: 'tok-' + mode } };
              }
              if (url.endsWith('/heartbeat')) {
                const cmd = pendingCommand;
                pendingCommand = null;
                return { status: 200, data: { ok: true, workbench_command: cmd } };
              }
              return { status: 200, data: { ok: true } };
            },
          },
        },
      });

      host.activate();
      assert.ok(pollHostFn);
      await pollHostFn();

      expect(inspectPayloads, mode).toHaveLength(1);
      expect(inspectPayloads[0].editor_source, mode).toBeUndefined();
      expect(inspectPayloads[0].content_base64, mode).toBe(host.BridgeProtocol.arrayBufferToBase64(rawZip));

      await host.deactivate();
    }
  });

  test('BoardLoadWorker.sameEditorSource chunked fallback yields across multiple chunks when Workers are unavailable', async () => {
    let yieldCount = 0;
    const realSetTimeout = globalThis.setTimeout;
    const blockedEnv = makeMockWorkerEnv({ blocked: true });

    const host = loadHostBundle({
      WorkerImpl: blockedEnv.MockWorker,
      urls: blockedEnv.urls,
      setTimeoutImpl: (fn, ms) => {
        if (ms === 0) yieldCount += 1;
        return realSetTimeout(fn, ms);
      },
    });

    // Build > 2.5 MiB sources (> 2 * FALLBACK_SOURCE_CHUNK_CHARS) differing only in volatile DOCHEAD.
    const snapA = buildLargeNativePcb({ targetBytes: 2.6 * 1024 * 1024, ticket: 1, width: 10 });
    const snapB = buildLargeNativePcb({ targetBytes: 2.6 * 1024 * 1024, ticket: 9, width: 10, crlf: true, trailingPipe: false });

    yieldCount = 0;
    const same = await host.BoardLoadWorker.sameEditorSource(snapA, snapB);
    expect(same).toBe(true);
    // Must yield multiple times (initial yield + at least 2 inter-chunk yields for 2.6 MiB @ 1 MiB chunk).
    expect(yieldCount).toBeGreaterThanOrEqual(3);

    // Real edit near the end of the file must still return false.
    const snapEdited = snapB.replace('"netName":"GND"', '"netName":"AGND"');
    yieldCount = 0;
    const diff = await host.BoardLoadWorker.sameEditorSource(snapA, snapEdited);
    expect(diff).toBe(false);
    expect(yieldCount).toBeGreaterThanOrEqual(3);

    // Also verify chunked base64 fallback yields across slices when Worker is unavailable.
    const bigBytes = makeLargeBytes(12288 * 260 + 3); // > 3 MiB -> multiple 1.5 MiB slices
    yieldCount = 0;
    const b64 = await host.BoardLoadWorker.encodeBase64(bigBytes);
    expect(b64).toBe(host.BridgeProtocol.arrayBufferToBase64(bigBytes));
    expect(yieldCount).toBeGreaterThanOrEqual(2);
  });

  test('aborts stale mirror generation while parallel encodeBase64 and second getDocumentSource() are in flight', async () => {
    const rawZip = makeLargeBytes(96 * 1024);
    const snapBefore = buildLargeNativePcb({ targetBytes: 72 * 1024, ticket: 1 });
    const secondSourceGate = deferred();
    const secondSourceStarted = deferred();
    const workerEnv = makeMockWorkerEnv();

    let pollHostFn = null;
    let sourceReads = 0;
    let pendingCommand = { id: 'cmd-stale', action: 'mirror', document_uuid: 'pcb_1', project_uuid: 'proj_1' };
    const inspectCalls = [];
    const heartbeatReplies = [];
    const realSetTimeout = globalThis.setTimeout;

    const host = loadHostBundle({
      WorkerImpl: workerEnv.MockWorker,
      urls: workerEnv.urls,
      setTimeoutImpl: (fn, ms) => {
        if (fn && fn.name === 'pollHost') {
          pollHostFn = fn;
          return 1;
        }
        return realSetTimeout(fn, ms);
      },
      edaImpl: {
        dmt_SelectControl: {
          getCurrentDocumentInfo: async () => ({ documentType: 3, uuid: 'pcb_1', parentProjectUuid: 'proj_1' }),
        },
        dmt_Pcb: {
          getCurrentPcbInfo: async () => ({ uuid: 'pcb_1', name: 'MainBoard', parentProjectUuid: 'proj_1' }),
        },
        sys_FileManager: {
          getDocumentSource: () => {
            sourceReads += 1;
            if (sourceReads === 1) return Promise.resolve(snapBefore);
            secondSourceStarted.resolve();
            return secondSourceGate.promise;
          },
          getDocumentFile: async () => ({
            name: 'MainBoard.epro2',
            arrayBuffer: async () => rawZip.buffer.slice(rawZip.byteOffset, rawZip.byteOffset + rawZip.byteLength),
          }),
        },
        sys_ClientUrl: {
          request: async (url, _method, body) => {
            const req = body ? JSON.parse(body) : {};
            if (url.endsWith('/status')) return { status: 200, data: { ok: true, service: 'eprjphys-daemon' } };
            if (url.endsWith('/inspect')) {
              inspectCalls.push(req);
              return { status: 200, data: { ok: true, board_token: 'tok-should-not-happen' } };
            }
            if (url.endsWith('/heartbeat')) {
              if (req.workbench_result) heartbeatReplies.push(req.workbench_result);
              const cmd = pendingCommand;
              pendingCommand = null;
              return { status: 200, data: { ok: true, workbench_command: cmd } };
            }
            return { status: 200, data: { ok: true } };
          },
        },
      },
    });

    host.activate();
    assert.ok(pollHostFn);
    const pendingPoll = pollHostFn();

    // Wait until the overlapped second getDocumentSource() is in flight, then deactivate host (bumping pollGen).
    await secondSourceStarted.promise;
    await host.deactivate();
    secondSourceGate.resolve(snapBefore);
    await pendingPoll;

    // Stale checkTarget(command, generation) must abort before /api/v1/inspect or reply heartbeat.
    expect(inspectCalls).toHaveLength(0);
    expect(heartbeatReplies).toHaveLength(0);
  });

  test('preserves synchronous sameEditorSource and async encodeBoard public exports and 32 MiB source cap', async () => {
    const rawZip = makeLargeBytes(1024);
    const host = loadHostBundle();

    // Synchronous sameEditorSource export returns a boolean directly (not a Promise).
    const syncResult = host.sameEditorSource('a', 'a');
    expect(syncResult).toBe(true);
    expect(typeof syncResult).toBe('boolean');

    // Async encodeBoard export matches BridgeProtocol.encodeBoard.
    const encoded = await host.encodeBoard(rawZip);
    expect(encoded).toBe(host.BridgeProtocol.arrayBufferToBase64(rawZip));

    // When first getDocumentSource() exceeds 32 MiB, second getDocumentSource() is skipped.
    let pollHostFn = null;
    let sourceReads = 0;
    let pendingCommand = { id: 'cmd-cap', action: 'mirror', document_uuid: 'pcb_1', project_uuid: 'proj_1' };
    const inspectPayloads = [];
    const realSetTimeout = globalThis.setTimeout;

    const hostWithEda = loadHostBundle({
      setTimeoutImpl: (fn, ms) => {
        if (fn && fn.name === 'pollHost') {
          pollHostFn = fn;
          return 1;
        }
        return realSetTimeout(fn, ms);
      },
      edaImpl: {
        dmt_SelectControl: {
          getCurrentDocumentInfo: async () => ({ documentType: 3, uuid: 'pcb_1', parentProjectUuid: 'proj_1' }),
        },
        dmt_Pcb: {
          getCurrentPcbInfo: async () => ({ uuid: 'pcb_1', name: 'CapBoard', parentProjectUuid: 'proj_1' }),
        },
        sys_FileManager: {
          getDocumentSource: async () => {
            sourceReads += 1;
            return 'x'.repeat(32 * 1024 * 1024 + 1);
          },
          getDocumentFile: async () => ({
            name: 'CapBoard.epro2',
            arrayBuffer: async () => rawZip.buffer.slice(rawZip.byteOffset, rawZip.byteOffset + rawZip.byteLength),
          }),
        },
        sys_ClientUrl: {
          request: async (url, _method, body) => {
            const req = body ? JSON.parse(body) : {};
            if (url.endsWith('/status')) return { status: 200, data: { ok: true, service: 'eprjphys-daemon' } };
            if (url.endsWith('/inspect')) {
              inspectPayloads.push(req);
              return { status: 200, data: { ok: true, board_token: 'tok-cap' } };
            }
            if (url.endsWith('/heartbeat')) {
              const cmd = pendingCommand;
              pendingCommand = null;
              return { status: 200, data: { ok: true, workbench_command: cmd } };
            }
            return { status: 200, data: { ok: true } };
          },
        },
      },
    });

    hostWithEda.activate();
    assert.ok(pollHostFn);
    await pollHostFn();

    expect(sourceReads).toBe(1);
    expect(inspectPayloads).toHaveLength(1);
    expect(inspectPayloads[0].editor_source).toBeUndefined();
    expect(inspectPayloads[0].content_base64).toBe(hostWithEda.BridgeProtocol.arrayBufferToBase64(rawZip));

    await hostWithEda.deactivate();
  });
});
