  // The first response may be a complete legacy/cache hit. In async mode only
  // delivered frames advance the cursor: the server's high-water mark may be ahead.
  const ProgressiveRunner = (() => {
    const active = new Map();
    const activeStoppers = new Set();
    const progressPath = '/api/v1/jobs/progress';
    const POLL_INITIAL_MS = 360;
    const POLL_ACTIVE_MS = 320;
    const POLL_MAX_MS = 750;
    const POLL_BACKOFF_FACTOR = 1.3;
    const COALESCEABLE_DELTA_KEYS = new Set([
      'mesh_ports', 'freq_batch', 'rails_init', 'rail_item', 'rail_skipped',
    ]);
    let lastActiveState = false;

    function yieldToMainThread() {
      return new Promise((resolve) => {
        let settled = false;
        let rafId = 0;
        const done = () => {
          if (settled) return;
          settled = true;
          resolve();
        };
        const hidden = typeof document !== 'undefined' && Boolean(document.hidden);
        if (!hidden && typeof requestAnimationFrame === 'function') {
          const guardTimer = setTimeout(() => {
            if (rafId && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(rafId);
            done();
          }, 32);
          rafId = requestAnimationFrame(() => {
            rafId = 0;
            clearTimeout(guardTimer);
            done();
          });
        } else {
          setTimeout(done, 0);
        }
      });
    }

    function formatEta(ms, compact = false) {
      if (ms == null || !Number.isFinite(Number(ms))) return compact ? '估算中…' : '正在估算剩余时间…';
      if (ms < 1000) return '即将完成…';
      const seconds = Math.ceil(ms / 1000);
      if (compact) return '剩余 ~' + seconds + 's';
      const minutes = Math.floor(seconds / 60);
      const rest = seconds % 60;
      return '预计剩余 ~' + (minutes ? minutes + ' 分' : '') +
        (rest ? (minutes ? ' ' : '') + rest + ' 秒' : '');
    }

    function percent(p) {
      return Math.max(0, Math.min(p.state === 'running' ? 99 : 100, Math.round(Number(p.percent) || 0)));
    }

    function progressTime(p, compact = false) {
      // Large boards can outlast the initial estimate by minutes.
      if (p.state !== 'done' && (p.eta_ms == null || p.eta_ms < 1000)) {
        if (!(p.elapsed_ms >= 1000)) return formatEta(null, compact);
        const seconds = Math.floor(p.elapsed_ms / 1000);
        return compact ? '已用 ' + seconds + 's' : '已用时 ' + seconds + ' 秒';
      }
      return formatEta(p.eta_ms, compact);
    }

    function getActiveHudSummary() {
      let latest = null;
      const details = [];
      for (const p of active.values()) {
        latest = p;
        const stage = p.current_detail_zh || p.current_label_zh || '';
        details.push([p.task, stage, p.percent != null && percent(p) + '%', progressTime(p, true)].filter(Boolean).join(' · '));
      }
      return latest && {
        percent: percent(latest),
        known: latest.percent != null && Number.isFinite(Number(latest.percent)),
        eta_ms: latest.eta_ms,
        text: details[details.length - 1], details,
      };
    }

    function syncHud() {
      const isNowActive = active.size > 0;
      if (isNowActive !== lastActiveState) {
        lastActiveState = isNowActive;
        if (typeof Bus !== 'undefined' && Bus && typeof Bus.emit === 'function') {
          Bus.emit('progressive-job-state', { active: isNowActive });
        }
      }
      if (typeof EngineController !== 'undefined' && EngineController.syncComputeHud) {
        EngineController.syncComputeHud();
      }
    }

    function renderBarHtml(p = {}, opts = {}) {
      const pct = percent(p);
      const title = [opts.label || p.current_label_zh || '正在计算', p.current_detail_zh]
        .filter(Boolean).join(' · ');
      const count = opts.count != null ? opts.count :
        (p.total_items ? (p.completed_items || 0) + ' / ' + p.total_items : '');
      const steps = (Array.isArray(p.stages) ? p.stages : []).filter(s => s && typeof s === 'object').map((s) => {
        const status = s.state || s.status;
        const done = status === 'done' || status === 'skipped';
        const running = status === 'running';
        const icon = done ? '✓' : running ? '◉' : status === 'error' ? '!' : '○';
        const label = (s.label_zh || s.label || s.id || '') + (status === 'skipped' ? '（跳过）' : '');
        return '<span class="prog-step' + (done ? ' is-done' : running ? ' is-live' : '') +
          '">' + icon + ' ' + escapeHtml(label) + '</span>';
      }).join('');
      const cancel = opts.cancelable
        ? '<button type="button" class="btn btn-xs" data-ep-track="progressive_cancel" data-prog-cancel>取消</button>'
        : '';
      if (opts.indeterminate) {
        return '<div class="prog-row"><i class="prog-pulse" aria-hidden="true"></i>' +
          '<span class="prog-label">' + escapeHtml(title) + '</span>' + cancel + '</div>';
      }
      return '<div class="prog-row"><i class="prog-pulse" aria-hidden="true"></i>' +
        '<span class="prog-label" title="' + escapeHtml(title) + '">' + escapeHtml(title) + '</span>' +
        '<strong>' + escapeHtml(String(count)) + ' ' + pct + '%</strong>' +
        '<span>' + progressTime(p) + '</span>' + cancel + '</div>' +
        '<div class="prog-row"><div class="prog-track" role="progressbar" aria-label="计算进度" aria-valuemin="0" ' +
        'aria-valuemax="100" aria-valuenow="' + pct + '"><i style="width:' + pct + '%"></i></div>' +
        (steps && !opts.compact ? '<div class="prog-steps">' + steps + '</div>' : '') + '</div>';
    }

    function paint(el, progress, opts = {}) {
      if (!el) return;
      el.style.display = progress ? '' : 'none';
      if (!progress) {
        el.innerHTML = '';
        el.onclick = null;
        return;
      }
      const html = renderBarHtml(progress, { ...opts, cancelable: !!opts.onCancel });
      // Avoid replacing a focused cancel control on every poll.
      if (el._progressHtml !== html || !el.firstChild) {
        const button = el.querySelector('[data-prog-cancel]');
        const refocus = button && button === document.activeElement;
        el.innerHTML = html;
        el._progressHtml = html;
        if (refocus && opts.onCancel) el.querySelector('[data-prog-cancel]').focus({ preventScroll: true });
      }
      el.onclick = opts.onCancel ? (ev) => {
        if (ev.target.closest('[data-prog-cancel]')) opts.onCancel();
      } : null;
    }

    async function run({ endpoint, payload, guard, signal, requestFn = bridgeRequest,
      onProgress = undefined, onDelta = undefined, onDone = undefined, timeoutMs = undefined }) {
      const key = {};
      const engineGeneration = typeof state !== 'undefined' && state.bridgeGeneration;
      /** @type {() => void} */
      let wake;
      let jobId, stopped = false, cancelSent = false, delay, timer, rejectStop;
      let snapshot = {}, stamp = 0, eta = null, seq = 0;
      const abortError = () => Object.assign(new Error('已停止计算'), { name: 'AbortError', cancelled: true });
      const stop = new Promise((_, reject) => { rejectStop = reject; });
      function cancelJob() {
        if (!jobId || cancelSent) return;
        cancelSent = true;
        // Never forward the already-aborted signal to the cancellation request.
        Promise.resolve().then(() => engineGeneration === (typeof state !== 'undefined' && state.bridgeGeneration) &&
          requestFn(progressPath + '/cancel', 'POST',
          { job_id: jobId }, { timeoutMs: 5000 })).catch(() => {});
      }
      function abort() {
        stopped = true;
        cancelJob();
        rejectStop(abortError());
      }
      const sameEngine = () => engineGeneration === (typeof state !== 'undefined' && state.bridgeGeneration);
      function ensureActive() {
        if (!sameEngine() || stopped || (signal && signal.aborted)) throw abortError();
      }
      function remaining(now) {
        return eta == null ? null : Math.max(0, eta - (now - stamp));
      }
      function interpolate() {
        const now = Date.now();
        return { ...snapshot, eta_ms: remaining(now), elapsed_ms: (snapshot.elapsed_ms || 0) + (now - stamp) };
      }
      function publish() {
        if (stopped) return;
        if (!sameEngine()) { abort(); return; }
        const p = interpolate();
        const task = typeof workspaceTasks !== 'undefined'
          ? workspaceTasks[endpoint.slice('/api/v1/'.length)] : '';
        active.set(key, { ...p, task });
        syncHud();
        if (onProgress) onProgress(p);
      }
      function sample(next) {
        if (!next) return;
        const now = Date.now();
        const predicted = remaining(now);
        const measured = next.eta_ms;
        if (measured == null || !Number.isFinite(Number(measured))) eta = null;
        else if (measured <= 0 || next.state === 'done') eta = 0;
        else if (predicted == null) eta = Number(measured);
        else if (snapshot.eta_ms === measured && snapshot.elapsed_ms === next.elapsed_ms) eta = predicted;
        else eta = 0.75 * predicted + 0.25 * measured;
        stamp = now;
        snapshot = next;
      }
      function checkResponse(resp) {
        if (resp && resp.status === 'cancelled') throw abortError();
        if (!resp || resp.ok === false || resp.status === 'error') {
          const detail = resp && resp.error;
          const message = typeof detail === 'string' ? detail : detail && (detail.user_message || detail.message);
          const err = new Error(message || (resp && resp.user_message) || '求解任务未能完成');
          Object.assign(err, { error_code: (detail && detail.code) || (resp && resp.error_code) });
          throw err;
        }
      }
      async function dispatch() {
        const body = { ...payload, progressive: true };
        // A job may have started on the server even if the user cancels
        // before the POST acknowledgement. Stop the UI immediately via stop,
        // but collect the job id so the orphan can be cancelled as well.
        let options = timeoutMs ? { timeoutMs } : {};
        if (guard && typeof PerformanceGuard !== 'undefined') {
          PerformanceGuard.applyPayload(body, guard);
          options = PerformanceGuard.mergeRequestOptions(options, guard);
        }
        const start = await requestFn(endpoint, 'POST', body, options);
        if (start && start.progressive_job) jobId = start.job_id;
        if (stopped) cancelJob();
        ensureActive();
        checkResponse(start);
        if (!start.progressive_job) {
          if (onDone) await onDone(start, { fromDirect: true });
          return start;
        }
        if (!jobId) throw new Error('未收到求解任务编号');
        sample(start.progress || {});
        publish();
        timer = setInterval(publish, 1000);
        let pollDelayMs = POLL_INITIAL_MS;
        while (true) {
          ensureActive();
          await new Promise((resolve) => { wake = () => resolve(undefined); delay = setTimeout(resolve, pollDelayMs); });
          ensureActive();
          const path = progressPath + '?job_id=' + encodeURIComponent(jobId) + '&since_seq=' + seq;
          const page = await requestFn(path, 'GET', null, { signal });
          ensureActive();
          if (page && page.job_id && page.job_id !== jobId) throw new Error('求解任务编号不匹配');
          sample(page && page.progress);
          const before = seq;
          const sortedFrames = (page && Array.isArray(page.deltas) ? page.deltas : [])
            .slice()
            .sort((a, b) => a.seq - b.seq);
          const newFrames = [];
          let expectedSeq = seq;
          for (const frame of sortedFrames) {
            if (!Number.isSafeInteger(frame.seq) || frame.seq <= expectedSeq) continue;
            if (frame.seq !== expectedSeq + 1) throw new Error('求解进度缺少中间结果，请重试');
            newFrames.push(frame);
            expectedSeq = frame.seq;
          }
          const batchLength = newFrames.length;
          let sliceStart = Date.now();
          for (let batchIndex = 0; batchIndex < batchLength; batchIndex += 1) {
            const frame = newFrames[batchIndex];
            ensureActive();
            const isLastInBatch = batchIndex === batchLength - 1;
            const batchMeta = { batchIndex, batchLength, isLastInBatch };
            if (onDelta) {
              const prog = Object.assign(interpolate(), batchMeta);
              await onDelta(frame, prog, batchMeta);
            }
            seq = frame.seq;
            if (!isLastInBatch) {
              const heavy = !COALESCEABLE_DELTA_KEYS.has(frame.item_key);
              const spent = Date.now() - sliceStart;
              if (heavy || spent >= 12) {
                await yieldToMainThread();
                ensureActive();
                sliceStart = Date.now();
              }
            }
          }
          if (batchLength > 0) {
            pollDelayMs = POLL_ACTIVE_MS;
          } else {
            pollDelayMs = Math.min(POLL_MAX_MS, Math.round(pollDelayMs * POLL_BACKOFF_FACTOR));
          }
          ensureActive();
          checkResponse(page);
          publish();
          if (page.status === 'done') {
            ensureActive();
            // Drain paginated final results before the consumer caches anything.
            if (page.seq > seq) {
              if (seq === before) throw new Error('求解已结束，但结果尚不完整');
              continue;
            }
            const result = page.final_meta || {};
            if (onDone) await onDone(result, { fromDirect: false });
            return result;
          }
        }
      }

      ensureActive();
      activeStoppers.add(abort);
      if (signal) signal.addEventListener('abort', abort, { once: true });
      try {
        return await Promise.race([dispatch(), stop]);
      } catch (err) {
        // A failed poll (including an unsupported endpoint) must release the server job.
        cancelJob();
        throw err;
      } finally {
        stopped = true;
        activeStoppers.delete(abort);
        clearTimeout(delay);
        clearInterval(timer);
        if (wake) wake();
        if (signal) signal.removeEventListener('abort', abort);
        active.delete(key);
        syncHud();
        if (!active.size && typeof EngineController !== 'undefined' &&
            EngineController && typeof EngineController.notifyTaskIdle === 'function') {
          EngineController.notifyTaskIdle();
        }
      }
    }

    function hasActiveJobs() {
      return active.size > 0;
    }

    function cancelAll() {
      for (const fn of [...activeStoppers]) {
        try { fn(); } catch (_) {}
      }
    }

    return { run, renderBarHtml, paint, formatEta, getActiveHudSummary, hasActiveJobs, cancelAll };
  })();
