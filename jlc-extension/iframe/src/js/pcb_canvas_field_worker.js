  // ===== Reusable Offline Blob Worker for 2D PCB Field Texture & Contour Synthesis =====
  // Modeled on about_export_3d_worker.js: serializes pure bundled functions into a
  // disposable blob Worker with transferable ArrayBuffers and automatic CSP fallback.
  const PcbCanvasFieldWorker = (() => {
    function _loadSibling(file, globalKey) {
      if (typeof globalThis !== 'undefined' && globalThis[globalKey]) return globalThis[globalKey];
      if (typeof require === 'function') {
        const candidates = ['./' + file, './jlc-extension/iframe/src/js/' + file, './iframe/src/js/' + file];
        for (let i = 0; i < candidates.length; i += 1) {
          try {
            const load = require;
            const loaded = load(candidates[i]);
            if (typeof globalThis !== 'undefined' && globalThis[globalKey]) return globalThis[globalKey];
            if (loaded && Object.keys(loaded).length > 0) return loaded;
          } catch (_) { /* try next */ }
        }
      }
      return null;
    }

    /** @type {typeof PcbCanvasField} */
    const _fld = (typeof PcbCanvasField !== 'undefined')
      ? PcbCanvasField
      : _loadSibling('pcb_canvas_field.js', 'PcbCanvasField');

    /**
     * Copy caller scalar grid into a fresh transferable typed array without
     * detaching the caller's live buffer or turning null/undefined into 0.
     * @param {ArrayLike<number | null | undefined>} values
     * @param {number} expectedLen
     * @returns {Float32Array | Float64Array}
     */
    function copyScalarGrid(values, expectedLen) {
      if (values instanceof Float32Array) {
        return new Float32Array(values);
      }
      if (values instanceof Float64Array) {
        return new Float64Array(values);
      }
      const len = expectedLen > 0 ? expectedLen : (values ? values.length : 0);
      const out = new Float64Array(len);
      const srcLen = values ? values.length : 0;
      for (let i = 0; i < len; i += 1) {
        const v = i < srcLen ? values[i] : NaN;
        out[i] = (typeof v === 'number' && Number.isFinite(v)) ? v : NaN;
      }
      return out;
    }

    function boot(port, sampleScalarFn, levelAtFn, renderFieldPixelsFn, isoSegmentsFn, extractAllContoursFn) {
      port.onmessage = function onMessage(ev) {
        const data = ev && ev.data;
        if (!data) return;
        try {
          const values = data.values;
          let pixels = null;
          if (data.wantTexture !== false) {
            pixels = renderFieldPixelsFn(
              values,
              data.nx,
              data.ny,
              data.outW,
              data.outH,
              data.min,
              data.max,
              data.logScale,
              data.vectorMask,
              data.lut,
              sampleScalarFn,
              null,
            );
          }
          let contours = null;
          if (data.wantContours && data.max > data.min) {
            contours = extractAllContoursFn(
              values,
              data.nx,
              data.ny,
              data.min,
              data.max,
              data.logScale,
              levelAtFn,
              isoSegmentsFn,
            );
          }
          /** @type {Transferable[]} */
          const transfer = [];
          if (pixels && pixels.buffer) transfer.push(pixels.buffer);
          if (contours && contours.buffer) transfer.push(contours.buffer);
          port.postMessage({
            requestId: data.requestId,
            outW: data.outW,
            outH: data.outH,
            pixels,
            contours,
          }, transfer);
        } catch (err) {
          port.postMessage({
            requestId: data.requestId,
            error: (err && err.message) ? err.message : String(err),
          });
        }
      };
      port.postMessage({ ready: true });
    }

    function buildWorkerSource() {
      return '(' + boot + ')(self,' + [
        _fld.sampleScalar,
        _fld.levelAt,
        _fld.renderFieldPixels,
        _fld.isoSegments,
        _fld.extractAllContours,
      ].join(',') + ');';
    }

    /**
     * Create a reusable field worker client for a single PcbCanvasEngine instance.
     * Keeps at most one job in flight and one pending job queued so rapid scrubbing
     * never accumulates a message backlog.
     * @param {{ onResult?: (res: any) => void, onFallback?: (meta: any) => void, startupTimeoutMs?: number }} [callbacks]
     */
    function createClient(callbacks) {
      const cb = callbacks || {};
      const startupTimeoutMs = (cb.startupTimeoutMs && cb.startupTimeoutMs > 0) ? cb.startupTimeoutMs : 5000;
      /** @type {Worker | null} */
      let worker = null;
      /** @type {string | null} */
      let url = null;
      /** @type {ReturnType<typeof setTimeout> | null} */
      let startupTimer = null;
      let ready = false;
      let inFlight = false;
      let unavailable = false;
      let nextRequestId = 0;
      let latestRequestId = 0;
      /** @type {any} */
      let activeJob = null;
      /** @type {any} */
      let queuedJob = null;

      function clearStartupTimer() {
        if (startupTimer !== null) {
          clearTimeout(startupTimer);
          startupTimer = null;
        }
      }

      function teardownWorker() {
        clearStartupTimer();
        if (worker) {
          try { worker.terminate(); } catch (_) { /* ignore */ }
          worker = null;
        }
        if (url) {
          try { URL.revokeObjectURL(url); } catch (_) { /* ignore */ }
          url = null;
        }
        ready = false;
        inFlight = false;
      }

      function triggerFallback(job) {
        unavailable = true;
        teardownWorker();
        const latestJob = queuedJob || job || activeJob;
        activeJob = null;
        queuedJob = null;
        if (latestJob && latestJob.requestId === latestRequestId && typeof cb.onFallback === 'function') {
          cb.onFallback(latestJob.meta);
        }
      }

      function postJob(job) {
        if (!worker || !ready) return;
        activeJob = job;
        inFlight = true;
        try {
          const payload = {
            requestId: job.requestId,
            values: job.values,
            nx: job.nx,
            ny: job.ny,
            outW: job.outW,
            outH: job.outH,
            min: job.min,
            max: job.max,
            logScale: Boolean(job.logScale),
            vectorMask: Boolean(job.vectorMask),
            lut: job.lut,
            wantTexture: job.wantTexture !== false,
            wantContours: Boolean(job.wantContours),
          };
          const transfer = (job.values && job.values.buffer) ? [job.values.buffer] : [];
          worker.postMessage(payload, transfer);
        } catch (_postErr) {
          triggerFallback(job);
        }
      }

      function ensureWorker() {
        if (unavailable) return false;
        if (worker) return true;
        if (typeof Worker !== 'function' || typeof Blob !== 'function'
            || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
          unavailable = true;
          return false;
        }
        try {
          const source = buildWorkerSource();
          url = URL.createObjectURL(new Blob([source], { type: 'text/javascript' }));
          worker = new Worker(url);
        } catch (_unavailable) {
          unavailable = true;
          teardownWorker();
          return false;
        }
        ready = false;
        inFlight = false;
        startupTimer = setTimeout(() => {
          if (!ready) triggerFallback(queuedJob);
        }, startupTimeoutMs);

        worker.onerror = (event) => {
          if (event && typeof event.preventDefault === 'function') event.preventDefault();
          triggerFallback(activeJob || queuedJob);
        };
        worker.onmessageerror = () => {
          triggerFallback(activeJob || queuedJob);
        };
        worker.onmessage = (ev) => {
          const data = ev && ev.data;
          if (!data) return;
          if (data.ready) {
            clearStartupTimer();
            ready = true;
            if (queuedJob) {
              const next = queuedJob;
              queuedJob = null;
              postJob(next);
            }
            return;
          }
          const finishedJob = activeJob;
          activeJob = null;
          inFlight = false;
          if (queuedJob && worker && ready) {
            const next = queuedJob;
            queuedJob = null;
            postJob(next);
          }
          if (data.requestId !== latestRequestId) {
            return;
          }
          if (data.error) {
            triggerFallback(finishedJob);
            return;
          }
          if (typeof cb.onResult === 'function') {
            cb.onResult({
              requestId: data.requestId,
              outW: data.outW,
              outH: data.outH,
              pixels: data.pixels || null,
              contours: data.contours || null,
              meta: finishedJob ? finishedJob.meta : null,
            });
          }
        };
        return true;
      }

      /**
       * Submit a field synthesis job. Returns `{ requestId, fallback }`.
       * When `fallback` is true, the caller should synthesize synchronously.
       * @param {any} jobSpec
       */
      function submit(jobSpec) {
        const requestId = ++nextRequestId;
        latestRequestId = requestId;
        if (!ensureWorker()) {
          return { requestId, fallback: true };
        }
        const job = Object.assign({}, jobSpec, { requestId });
        if (ready && !inFlight) {
          postJob(job);
        } else {
          // Keep at most one pending job queued during rapid scrubbing.
          queuedJob = job;
        }
        return { requestId, fallback: false };
      }

      function cancel() {
        latestRequestId = ++nextRequestId;
        queuedJob = null;
      }

      function dispose() {
        cancel();
        activeJob = null;
        teardownWorker();
      }

      function isAvailable() {
        return !unavailable;
      }

      function getLatestRequestId() {
        return latestRequestId;
      }

      return {
        submit,
        cancel,
        dispose,
        isAvailable,
        getLatestRequestId,
      };
    }

    const api = {
      copyScalarGrid,
      createClient,
    };

    if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
      Object.assign(globalThis, { PcbCanvasFieldWorker: api });
    }
    if (typeof module !== 'undefined' && module.exports) {
      Object.assign(module, { exports: api });
    }
    return api;
  })();
