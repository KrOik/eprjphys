  // Run the same parsers in a disposable, offline worker or in the panel if the
  // host blocks blob workers. Only bundled functions go into the worker source.
  const AboutExport3DWorker = (() => {
    // A modal owns one immutable source mesh. Never retain a conversion, an
    // audit decision or a worker. Clear invalidates even jobs still in flight.
    const caches = new WeakMap();
    function createCache() {
      const cache = { clear() { caches.set(cache, null); } };
      cache.clear();
      return cache;
    }

    async function run(job, check, io, step, mesh, progress) {
      const { entries, format, drills, allowReference, quick } = job;
      if (format !== 'step' && format !== 'stp') {
        const options = { allowReference, quick, progress, nativeBoardOnly: job.nativeBoardOnly };
        if (!job.cacheable) return mesh.inspect(entries, format, drills, check, options);
        if (job.parsed) progress('reuse');
        const parsed = job.parsed || await mesh.parseMesh(entries, check, options);
        check();
        const result = await mesh.inspectParsed(parsed, format, drills, check, options);
        return { ...result, parsed };
      }
      let quality;
      for (const item of entries) {
        if (/\.st(?:e)?p$/i.test(item.name)) quality = await step.inspect(item, drills, check);
        else await io.consume(item, null, check);
      }
      return { quality, converted: null };
    }

    function boot(port, run, geometryFactory, ioFactory, stepFactory, meshFactory) {
      const geometry = geometryFactory(), io = ioFactory(geometry);
      const step = stepFactory(io), mesh = meshFactory(io, geometry);
      port.onmessage = async ({ data }) => {
        try {
          const result = await run(data, () => {}, io, step, mesh, stage => port.postMessage({ stage }));
          // The panel compares drill objects by identity. Return indices because
          // structured cloning creates new objects in the worker.
          const hits = result.quality.matchedDrills;
          result.quality.matchedDrills = [];
          data.drills.forEach((d, i) => {
            if (hits.has(d)) result.quality.matchedDrills.push(i);
          });
          const bytes = result.converted;
          const transfer = bytes instanceof Uint8Array ? [bytes.buffer] : [];
          if (result.parsed) transfer.push(result.parsed.v.buffer, result.parsed.f.buffer);
          port.postMessage({ result }, transfer);
        } catch (err) {
          port.postMessage({ error: err?.message || String(err) });
        }
      };
      port.postMessage({ ready: true });
    }

    async function background(job, check, signal, progress) {
      let worker, url, abort, startup;
      try {
        try {
          const source = '(' + boot + ')(self,' + [run, createAboutGeometryUtils, createAboutExport3DIO,
            createAboutExport3DStep, createAboutExport3DMesh].join(',') + ');';
          url = URL.createObjectURL(new Blob([source], { type: 'text/javascript' }));
          worker = new Worker(url);
        } catch (_unavailable) {
          return null;
        }
        return await new Promise((resolve, reject) => {
          let started = false;
          abort = () => reject(new Error('已停止模型检查。'));
          signal?.addEventListener('abort', abort, { once: true });
          startup = setTimeout(() => resolve(null), 5000);
          worker.onerror = event => {
            event.preventDefault();
            // Retry only startup failures. Never repeat a failed large allocation
            // or bypass a model validation error on the UI thread.
            if (started) reject(new Error('模型检查线程意外退出，请在机械 CAD 中分件检查。'));
            else resolve(null);
          };
          worker.onmessageerror = () => reject(new Error('无法接收模型检查结果，请重新导出。'));
          worker.onmessage = ({ data }) => {
            if (data.ready) {
              clearTimeout(startup);
              try { check(); } catch (err) { reject(err); return; }
              try {
                if (job.parsed) {
                  // Move, never clone, the two large arrays. A fresh worker can
                  // repeat the format-specific checks without rereading the ZIP.
                  worker.postMessage({ ...job, entries: [] }, [job.parsed.v.buffer, job.parsed.f.buffer]);
                } else worker.postMessage(job);
                started = true;
              } catch (_notCloneable) {
                resolve(null);
              }
            } else if (data.stage) {
              try { progress(data.stage); } catch (err) { reject(err); }
            } else if (data.result) {
              const q = data.result.quality;
              q.matchedDrills = new Set(q.matchedDrills.map(i => job.drills[i]));
              resolve(data.result);
            } else reject(new Error(data.error || '模型检查失败。'));
          };
        });
      } finally {
        clearTimeout(startup);
        if (abort) signal?.removeEventListener('abort', abort);
        worker?.terminate();
        if (url) URL.revokeObjectURL(url);
      }
    }

    async function inspect(entries, format, drills, check, options = {}) {
      const { signal, allowReference = false, quick = false, cache, cacheKey = entries } = options;
      function guard() {
        check();
        if (signal?.aborted) throw new Error('已停止模型检查。');
      }
      function progress(stage) {
        guard();
        options.progress?.(stage);
      }
      guard();
      // Use object identity (File, Blob or the validated entries), never a
      // filename. Take ownership before starting so two jobs cannot send the
      // same buffers or restore a cache that a newer request has cleared.
      const cacheable = caches.has(cache) && cacheKey != null && typeof cacheKey === 'object' &&
        format !== 'step' && format !== 'stp';
      const slot = {};
      let parsed = null;
      if (caches.has(cache)) {
        const previous = caches.get(cache);
        if (cacheable && previous?.key === cacheKey) parsed = previous.parsed;
        caches.set(cache, slot);
      }
      const job = { entries, format, drills, allowReference, quick, cacheable, parsed,
        nativeBoardOnly: options.nativeBoardOnly === true };
      let result = typeof Worker === 'function' && await background(job, guard, signal, progress);
      if (!result) {
        guard();
        result = await run(job, guard, AboutExport3DIO, AboutExport3DStep, AboutExport3DMesh, progress);
      }
      guard();
      if (cacheable && caches.get(cache) === slot) caches.set(cache, { key: cacheKey, parsed: result.parsed });
      return { quality: result.quality, converted: result.converted };
    }

    return { inspect, createCache };
  })();
