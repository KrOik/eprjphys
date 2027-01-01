  // Disposable Blob Web Worker helper for offloading base64 encoding and large
  // editor-source JSONL canonicalization off the EasyEDA main thread, with
  // chunked async fallback when Blob Workers are unavailable or blocked.
  // BEGIN shared board load worker
  const BoardLoadWorker = (() => {
    const BASE64_WORKER_THRESHOLD_BYTES = 64 * 1024;
    const SOURCE_WORKER_THRESHOLD_CHARS = 64 * 1024;
    // Multiple of 12288 (and therefore 3) so intermediate base64 chunks never emit '=' padding.
    const FALLBACK_BASE64_SLICE_BYTES = 12288 * 128;
    const FALLBACK_SOURCE_CHUNK_CHARS = 1024 * 1024;
    const WORKER_STARTUP_TIMEOUT_MS = 5000;

    function getProtocol() {
      if (typeof BridgeProtocol !== 'undefined' && BridgeProtocol) return BridgeProtocol;
      if (typeof globalThis !== 'undefined' && /** @type {any} */ (globalThis).BridgeProtocol) {
        return /** @type {any} */ (globalThis).BridgeProtocol;
      }
      return null;
    }

    function boot(port, createProtocol) {
      const protocol = createProtocol();
      port.onmessage = ({ data }) => {
        try {
          if (data && data.op === 'base64') {
            const result = protocol.arrayBufferToBase64(data.bytes);
            port.postMessage({ ok: true, result });
          } else if (data && data.op === 'sameEditorSource') {
            const result = protocol.sameEditorSource(data.a, data.b, { largeCanonicalLimitBytes: Infinity });
            port.postMessage({ ok: true, result });
          } else {
            port.postMessage({ ok: false, error: 'Unsupported worker operation' });
          }
        } catch (err) {
          port.postMessage({ ok: false, error: err?.message || String(err) });
        }
      };
      port.postMessage({ ready: true });
    }

    async function runInWorker(job) {
      const protocol = getProtocol();
      if (!protocol || typeof protocol.createBridgeProtocol !== 'function') return null;
      if (typeof Worker !== 'function' || typeof Blob !== 'function' ||
          typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
        return null;
      }
      let worker;
      let url;
      let startup;
      try {
        try {
          const source = '(' + boot + ')(self,' + protocol.createBridgeProtocol + ');';
          url = URL.createObjectURL(new Blob([source], { type: 'text/javascript' }));
          worker = new Worker(url);
        } catch (_unavailable) {
          return null;
        }
        return await new Promise((resolve) => {
          let settled = false;
          const finish = (value) => {
            if (settled) return;
            settled = true;
            resolve(value);
          };
          startup = setTimeout(() => finish(null), WORKER_STARTUP_TIMEOUT_MS);
          worker.onerror = (event) => {
            if (event && typeof event.preventDefault === 'function') event.preventDefault();
            finish(null);
          };
          worker.onmessageerror = () => finish(null);
          worker.onmessage = ({ data }) => {
            if (data && data.ready) {
              clearTimeout(startup);
              try {
                worker.postMessage(job);
              } catch (_notCloneable) {
                finish(null);
              }
            } else if (data && data.ok === true) {
              finish({ ok: true, result: data.result });
            } else {
              finish(null);
            }
          };
        });
      } finally {
        clearTimeout(startup);
        worker?.terminate();
        if (url) {
          try { URL.revokeObjectURL(url); } catch (_) {}
        }
      }
    }

    function toUint8Array(buffer) {
      if (ArrayBuffer.isView(buffer)) {
        return new Uint8Array(buffer.buffer, buffer.byteOffset, buffer.byteLength);
      }
      return new Uint8Array(buffer);
    }

    async function encodeBase64ChunkedFallback(bytes, protocol) {
      if (bytes.length <= FALLBACK_BASE64_SLICE_BYTES) {
        return protocol.arrayBufferToBase64(bytes);
      }
      const parts = [];
      for (let i = 0; i < bytes.length; i += FALLBACK_BASE64_SLICE_BYTES) {
        if (i > 0) await new Promise((resolve) => setTimeout(resolve, 0));
        const slice = bytes.subarray(i, Math.min(i + FALLBACK_BASE64_SLICE_BYTES, bytes.length));
        parts.push(protocol.arrayBufferToBase64(slice));
      }
      return parts.join('');
    }

    async function encodeBase64(buffer, opts) {
      const protocol = getProtocol();
      if (!protocol) throw new Error('BridgeProtocol is unavailable');
      const bytes = toUint8Array(buffer);
      const threshold = opts && typeof opts.thresholdBytes === 'number'
        ? opts.thresholdBytes
        : BASE64_WORKER_THRESHOLD_BYTES;
      if (bytes.length < threshold) {
        return protocol.arrayBufferToBase64(bytes);
      }
      const workerRes = await runInWorker({ op: 'base64', bytes });
      if (workerRes && workerRes.ok) {
        return workerRes.result;
      }
      return encodeBase64ChunkedFallback(bytes, protocol);
    }

    async function sameEditorSourceChunkedFallback(a, b, protocol, opts) {
      await new Promise((resolve) => setTimeout(resolve, 0));
      if (typeof protocol.sameEditorSourceStreamingStep !== 'function') {
        return protocol.sameEditorSource(a, b);
      }
      const na = a.trimEnd();
      const nb = b.trimEnd();
      if (na === nb) return true;
      const chunkChars = opts && typeof opts.chunkChars === 'number' && opts.chunkChars > 0
        ? opts.chunkChars
        : FALLBACK_SOURCE_CHUNK_CHARS;
      const state = { ca: 0, cb: 0, compared: 0 };
      let step = protocol.sameEditorSourceStreamingStep(na, nb, state, chunkChars);
      while (!step.done) {
        await new Promise((resolve) => setTimeout(resolve, 0));
        step = protocol.sameEditorSourceStreamingStep(na, nb, state, chunkChars);
      }
      if (step.result === true) return true;
      if (step.result === false) return false;
      const limit = typeof protocol.LARGE_CANONICAL_LIMIT_BYTES === 'number'
        ? protocol.LARGE_CANONICAL_LIMIT_BYTES
        : 2 * 1024 * 1024;
      if (Math.max(na.length, nb.length) > limit) {
        return false;
      }
      await new Promise((resolve) => setTimeout(resolve, 0));
      return protocol.sameEditorSource(a, b);
    }

    async function sameEditorSource(a, b, opts) {
      const protocol = getProtocol();
      if (!protocol) return a === b;
      if (a === b) return true;
      if (typeof a !== 'string' || typeof b !== 'string') return false;
      const threshold = opts && typeof opts.thresholdChars === 'number'
        ? opts.thresholdChars
        : SOURCE_WORKER_THRESHOLD_CHARS;
      if (Math.max(a.length, b.length) < threshold) {
        return protocol.sameEditorSource(a, b);
      }
      const workerRes = await runInWorker({ op: 'sameEditorSource', a, b });
      if (workerRes && workerRes.ok) {
        return Boolean(workerRes.result);
      }
      return sameEditorSourceChunkedFallback(a, b, protocol, opts);
    }

    return {
      BASE64_WORKER_THRESHOLD_BYTES,
      SOURCE_WORKER_THRESHOLD_CHARS,
      FALLBACK_SOURCE_CHUNK_CHARS,
      encodeBase64,
      sameEditorSource,
    };
  })();
  // END shared board load worker
