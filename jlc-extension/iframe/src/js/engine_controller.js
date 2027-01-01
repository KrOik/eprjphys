  // Loaded only inside the workbench, never on EDA activation.
  const EngineController = (() => {
    const drawer = $('engineDrawer');
    const labels = {
      PROBING: '正在检测计算环境',
      PERMISSION_REQUIRED: '请开启外部交互权限',
      UNAVAILABLE: '引擎未连接',
      NOT_INSTALLED: '尚未安装',
      DOWNLOADING: '正在获取引擎',
      INSTALLING: '请完成部署',
      STARTING: '正在启动',
      UPDATING: '正在更新引擎',
      READY: '求解器引擎就绪',
      BUSY: '正在计算',
      DRAINING: '引擎暂停接收任务',
      RECOVERING: '正在恢复连接',
      INCOMPATIBLE: '引擎不兼容',
      FAILED: '引擎连接失败',
    };
    const SWITCH_LOCK_STORAGE_KEY = 'eprjphys_engine_switch_lock';
    const SWITCH_LOCK_TTL_MS = 45000;
    const ROLLOVER_WAIT_MS = 30000;
    let phase = 'PROBING',
      lastMessage = '',
      current = null,
      probe = null,
      retry = 0,
      wakeTried = false;
    /** @type {number | ReturnType<typeof setTimeout>} */
    let timer = 0;
    let lastAddress = '';
    let lastGeneration;
    let lastInstance = '',
      closed = false,
      bundle = null,
      wheelBundle = null,
      skillsBundle = null,
      solidPackBundle = null,
      bundleManifestLoaded = false,
      verifiedWheelCache = null,
      corruptBundleBlocked = false;
    let upgradeExecutionPromise = null,
      rolloverOldInstanceId = '',
      rolloverUntilMs = 0,
      rolloverTargetVersion = '',
      forceAbiRecoveryInstanceId = '',
      forceHealthProbe = false,
      localDeferredUpgrade = null,
      stuckTimeoutOverrideMs = 0;
    /** @type {number | ReturnType<typeof setTimeout>} */
    let stuckWatchdogTimer = 0;
    /** @type {number | ReturnType<typeof setTimeout>} */
    let idleTriggerTimer = 0;
    const instanceUpgradeMemory = new Map();
    /** @type {Set<{ resolve: (v: boolean) => void, reject: (e: Error) => void, timer: ReturnType<typeof setTimeout>, onAbort?: () => void, signal?: AbortSignal }>} */
    const readyWaiters = new Set();
    // A cold daemon start can take up to 45 seconds after the old listener exits.
    const later = [400, 900, 1800, 3500, 7000, 8000, 10000, 10000, 10000];
    function text(id, value) {
      const el = $(id);
      if (el && el.textContent !== value) el.textContent = value;
    }
    let setupOrigin = '';
    function syncSetup(force = false) {
      const origin = getValidatedBridgeBase();
      if (!force && origin === setupOrigin) return;
      setupOrigin = origin;
      const commands = engineSetupCommands(origin, wheelBundle ? wheelBundle.filename : undefined);
      $('engineSetupNotice').hidden = Boolean(commands);
      $('engineUpdates').hidden = !commands || !hasBootstrapper;
      $('engineSetup').hidden = $('engineAgentSetup').hidden = !commands;
      text('engineAgentHint', '');
      text('engineHint', '');
      if (!commands) return;
      text('engineUvText', commands.uv);
      text('engineWheelText', commands.install);
      text('engineWheelStep', wheelBundle
        ? '下载内置引擎包，在下载目录打开 PowerShell 运行安装命令。已有兼容版本可跳过。'
        : (EXT_IS_DEV_BUILD
            ? '请先在配套 Wheel 所在文件夹打开 PowerShell，再执行安装命令。'
            : '已有兼容引擎可直接启动，无需重装。'));
      text('engineCommandText', commands.start);
      text('engineConfigText', commands.config);
      text('engineCodexText', commands.codex);
    }
    async function copySetup(key, message, target = 'engineHint') {
      const origin = getValidatedBridgeBase();
      const bName = typeof wheelBundle !== 'undefined' && wheelBundle ? wheelBundle.filename : undefined;
      const value = engineSetupCommands(origin, bName)?.[key];
      if (!value) return;
      const ok = await copyTextToClipboard(value, { skipWatermark: true, source: 'setup' });
      if (origin === getValidatedBridgeBase()) text(target, ok ? message : '请手动复制 ' + value);
    }
    const requests = new Set();
    const StatusDotField = (() => {
      const GAP = 6;
      const MIN_FRAME_MS = 50; // <= 20 fps cap to spare EasyEDA's shared main thread
      let active = false,
        known = false,
        doneFade = false,
        frac = 0,
        shown = 0,
        rafId = 0,
        frame = 0,
        lastPaintMs = -Infinity;
      /** @type {number | ReturnType<typeof setTimeout>} */
      let doneTimer = 0;
      let W = 0,
        H = 0,
        cachedW = 0,
        cachedH = 0,
        measuredThisRun = false,
        resizeObserver = null,
        observedCanvas = null,
        visibilityBound = false,
        dpr = 1,
        dots = [];
      let ink = 'rgb(38, 38, 38)',
        accent = 'rgb(24, 144, 255)';

      function isReducedMotion() {
        return typeof window !== 'undefined' &&
          typeof window.matchMedia === 'function' &&
          window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      }

      function isDocumentHidden() {
        return typeof document !== 'undefined' && Boolean(document.hidden);
      }

      function scheduleNextFrame() {
        if (rafId || (!active && !doneFade) || isDocumentHidden() || isReducedMotion()) return;
        if (typeof requestAnimationFrame === 'function') {
          rafId = requestAnimationFrame(tick);
        }
      }

      function ensureVisibilityListener() {
        if (visibilityBound || typeof document === 'undefined' || typeof document.addEventListener !== 'function') {
          return;
        }
        visibilityBound = true;
        document.addEventListener('visibilitychange', () => {
          if (isDocumentHidden()) {
            if (rafId && typeof cancelAnimationFrame === 'function') {
              cancelAnimationFrame(rafId);
            }
            rafId = 0;
            return;
          }
          if (active || doneFade) {
            lastPaintMs = -Infinity;
            if (isReducedMotion()) paint(0);
            else scheduleNextFrame();
          }
        });
      }

      function ensureResizeObserver(cv) {
        if (!cv || typeof ResizeObserver !== 'function') return;
        if (resizeObserver && observedCanvas === cv) return;
        try {
          if (resizeObserver) resizeObserver.disconnect();
          observedCanvas = cv;
          resizeObserver = new ResizeObserver((entries) => {
            const entry = entries && entries[entries.length - 1];
            if (!entry || !entry.contentRect) return;
            const nw = Number(entry.contentRect.width) || 0;
            const nh = Number(entry.contentRect.height) || 0;
            cachedW = nw;
            cachedH = nh;
            measuredThisRun = true;
            if (nw >= 36 && nh >= 12 && (active || doneFade) && !isDocumentHidden()) {
              if (isReducedMotion()) paint(0);
              else scheduleNextFrame();
            }
          });
          resizeObserver.observe(cv);
        } catch (_) {
          resizeObserver = null;
          observedCanvas = null;
        }
      }

      function colorWithAlpha(colorStr, alpha) {
        const s = String(colorStr || '').trim();
        const hex = /^#?([0-9a-f]{6})$/i.exec(s);
        if (hex) {
          const n = parseInt(hex[1], 16);
          return 'rgba(' + (n >> 16) + ',' + ((n >> 8) & 255) + ',' + (n & 255) + ',' + alpha + ')';
        }
        const shortHex = /^#?([0-9a-f]{3})$/i.exec(s);
        if (shortHex) {
          const h = shortHex[1];
          return 'rgba(' + parseInt(h[0] + h[0], 16) + ',' + parseInt(h[1] + h[1], 16) + ',' +
            parseInt(h[2] + h[2], 16) + ',' + alpha + ')';
        }
        const rgb = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i.exec(s);
        if (rgb) return 'rgba(' + rgb[1] + ',' + rgb[2] + ',' + rgb[3] + ',' + alpha + ')';
        return 'rgba(24,144,255,' + alpha + ')';
      }

      function readColors(fieldEl) {
        if (typeof window === 'undefined' || typeof window.getComputedStyle !== 'function') return;
        const cs = window.getComputedStyle(fieldEl);
        ink = cs.getPropertyValue('--text-primary').trim() || ink;
        accent = cs.getPropertyValue('--accent').trim() || accent;
      }

      function ensureSize(cv) {
        dpr = (typeof window !== 'undefined' && window.devicePixelRatio) || 1;
        ensureResizeObserver(cv);
        // Never force synchronous layout on every rAF tick: rely on ResizeObserver
        // and measure once per activation as a safe fallback.
        if (!measuredThisRun) {
          const r = typeof cv.getBoundingClientRect === 'function' ? cv.getBoundingClientRect() : null;
          cachedW = r ? (Number(r.width) || 0) : 0;
          cachedH = r ? (Number(r.height) || 0) : 0;
          measuredThisRun = true;
        }
        if (cachedW < 36 || cachedH < 12) return false;
        if (cachedW !== W || cachedH !== H) {
          W = cachedW;
          H = cachedH;
          cv.width = Math.round(W * dpr);
          cv.height = Math.round(H * dpr);
          const cols = Math.max(1, Math.floor((W - 4) / GAP));
          const rows = Math.max(1, Math.min(3, Math.floor((H - 4) / GAP)));
          const ox = (W - (cols - 1) * GAP) / 2;
          const oy = (H - (rows - 1) * GAP) / 2;
          dots = [];
          for (let j = 0; j < rows; j++) {
            for (let i = 0; i < cols; i++) {
              const seed = Math.random();
              const nx = cols > 1 ? i / (cols - 1) : 0;
              const ny = rows > 1 ? j / (rows - 1) : 0.5;
              dots.push({
                x: ox + i * GAP,
                y: oy + j * GAP,
                nx,
                ny,
                seed,
                turn: nx * 0.88 + seed * 0.12,
              });
            }
          }
        }
        return true;
      }

      function paint(now) {
        if (isDocumentHidden()) return false;
        const field = $('edsStatusDotField');
        const cv = $('edsStatusDotCanvas');
        if (!field || !cv || typeof cv.getContext !== 'function') return false;
        if (!ensureSize(cv)) return false;
        const ctx = cv.getContext('2d');
        if (!ctx) return false;
        if (frame === 0) readColors(field);
        frame += 1;
        const reduced = isReducedMotion();
        const T = now / 1000;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, W, H);
        shown += (frac - shown) * (reduced ? 1 : 0.24);
        const scan = ((T * 0.34) % 1.4) - 0.2;
        const gx = (known ? shown * 0.88 + 0.06 : scan) * W;
        const glowRadius = Math.max(28, H * 1.6);
        const glow = ctx.createRadialGradient(gx, H / 2, 0, gx, H / 2, glowRadius);
        glow.addColorStop(0, colorWithAlpha(accent, reduced ? 0.08 : 0.14));
        glow.addColorStop(1, colorWithAlpha(accent, 0));
        ctx.fillStyle = glow;
        ctx.fillRect(0, 0, W, H);
        for (const d of dots) {
          const wave = reduced ? 0.5 : 0.5 + 0.5 * Math.sin(d.nx * 7 + d.ny * 2.4 - T * 1.5 + d.seed * 0.8);
          let a = 0.10 + 0.06 * wave;
          let r = 0.75 + 0.15 * wave;
          let c = ink;
          if (known) {
            const since = shown - d.turn;
            if (since >= 0) {
              const fresh = Math.max(0, 1 - since / 0.07);
              c = accent;
              a = 0.42 + 0.32 * wave * (0.3 + d.seed) + 0.48 * fresh;
              r = 0.90 + 0.18 * wave + 0.75 * fresh * fresh;
            } else if (since > -0.035 && !reduced) {
              const near = 1 + since / 0.035;
              if (Math.sin(T * 9 + d.seed * 40) > 0.3) {
                c = accent;
                a = 0.12 + 0.35 * near;
              }
            }
          } else if (!reduced) {
            const g = Math.exp(-(((d.nx - scan) / 0.075) ** 2));
            if (g > 0.02) {
              c = accent;
              a = Math.max(a, 0.90 * g * (0.55 + 0.45 * d.seed));
              r += 0.65 * g;
            }
          }
          ctx.globalAlpha = Math.min(1, a);
          ctx.fillStyle = c;
          ctx.beginPath();
          ctx.arc(d.x, d.y, r, 0, Math.PI * 2);
          ctx.fill();
        }
        ctx.globalAlpha = 1;
        return true;
      }

      function tick(now) {
        rafId = 0;
        if ((!active && !doneFade) || isDocumentHidden()) return;
        const ts = Number.isFinite(now) ? now : 0;
        if (ts < lastPaintMs) lastPaintMs = -Infinity;
        let ok = true;
        if (ts - lastPaintMs >= MIN_FRAME_MS) {
          lastPaintMs = ts;
          ok = paint(ts);
        }
        if (ok && (active || doneFade) && !isDocumentHidden() && !isReducedMotion()) {
          scheduleNextFrame();
        }
      }

      function stop() {
        clearTimeout(doneTimer);
        doneTimer = 0;
        if (rafId && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(rafId);
        rafId = 0;
        active = false;
        known = false;
        doneFade = false;
        frac = 0;
        shown = 0;
        lastPaintMs = -Infinity;
        if (!resizeObserver) measuredThisRun = false;
        const field = $('edsStatusDotField');
        if (field && field.classList) {
          field.classList.remove('is-active');
          field.classList.remove('is-done');
        }
        const cv = $('edsStatusDotCanvas');
        if (cv && typeof cv.getContext === 'function' && W > 0 && H > 0) {
          const ctx = cv.getContext('2d');
          if (ctx) {
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            ctx.clearRect(0, 0, W, H);
          }
        }
      }

      function sync(isActive, isKnown, nextFrac) {
        const field = $('edsStatusDotField');
        const cv = $('edsStatusDotCanvas');
        if (!field || !cv || typeof cv.getContext !== 'function') return;
        ensureVisibilityListener();
        ensureResizeObserver(cv);
        if (isActive) {
          clearTimeout(doneTimer);
          doneTimer = 0;
          if (!active) {
            shown = 0;
            frac = 0;
            frame = 0;
            lastPaintMs = -Infinity;
            if (!resizeObserver) measuredThisRun = false;
          }
          active = true;
          doneFade = false;
          known = Boolean(isKnown);
          frac = known ? Math.max(0, Math.min(1, Number(nextFrac) || 0)) : 0;
          if (field.classList) {
            field.classList.add('is-active');
            field.classList.remove('is-done');
          }
          if (isDocumentHidden()) return;
          if (isReducedMotion()) {
            paint(0);
          } else {
            scheduleNextFrame();
          }
          return;
        }
        if (active && known) {
          active = false;
          doneFade = true;
          frac = 1;
          if (field.classList) {
            field.classList.remove('is-active');
            field.classList.add('is-done');
          }
          if (!isDocumentHidden()) {
            if (isReducedMotion()) {
              paint(0);
            } else {
              scheduleNextFrame();
            }
          }
          clearTimeout(doneTimer);
          doneTimer = setTimeout(stop, 380);
        } else if (active || doneFade) {
          stop();
        }
      }

      function dispose() {
        stop();
        if (resizeObserver) {
          try { resizeObserver.disconnect(); } catch (_) {}
          resizeObserver = null;
          observedCanvas = null;
        }
      }

      return { sync, stop, dispose };
    })();
    function trackRequest(label, performanceMode) {
      const now = Date.now();
      const task = { label, performanceMode, started: now };
      requests.add(task);
      observeTask();
      return () => {
        requests.delete(task);
        syncComputeHud();
        if (!requests.size) {
          notifyTaskIdle();
        }
        if (current && !probe) schedule(300);
      };
    }
    function syncComputeHud(activePhase, jobsObj) {
      const hud = $('edsComputeHud');
      const sep = $('edsComputeHudSep');
      if (!hud) return;
      const p = activePhase || phase;
      const j = jobsObj || (current && current.jobs) || {};
      const busyClient = typeof state !== 'undefined' && state && Number(state.activeBusyTasks) > 0;
      const pending = [...requests];
      const perfActive = pending.some(task => task.performanceMode) ||
        (typeof state !== 'undefined' && state && Number(state.activePerfModeTasks) > 0);
      const progressive = typeof ProgressiveRunner !== 'undefined' && ProgressiveRunner.getActiveHudSummary();
      const isComputing = requests.size || progressive || p === 'BUSY' || busyClient || perfActive;
      hud.classList?.toggle('is-computing', Boolean(isComputing));
      const pill = $('connPill');
      if (pill && pill.dataset) {
        if (isComputing && (phase === 'READY' || phase === 'BUSY')) {
          if (!pill.dataset.restLabel) pill.dataset.restLabel = pill.textContent;
          pill.textContent = state?.enginePendingUpdate ? '处理中 · 完成后更新' : '处理中';
          pill.classList.toggle('is-busy', true);
        } else if (pill.dataset.restLabel) {
          pill.textContent = pill.dataset.restLabel;
          delete pill.dataset.restLabel;
          pill.classList.toggle('is-busy', false);
        }
      }
      if (!isComputing) {
        hud.style.display = 'none';
        if (sep) sep.style.display = 'none';
        StatusDotField.sync(false, false, 0);
        return;
      }
      const dotKnown = Boolean(progressive && progressive.known);
      const dotFrac = dotKnown ? Math.max(0, Math.min(1, Number(progressive.percent) / 100)) : 0;
      StatusDotField.sync(true, dotKnown, dotFrac);
      const local = [...(progressive?.details || []),
        ...pending.map(t => t.label)];
      const items = Array.isArray(j.items) ? j.items : [];
      const counts = j.running || j.queued
        ? (j.running || 0) + ' 运行 / ' + (j.queued || 0) + ' 等待'
        : local.length > 1 ? local.length + ' 项处理中' : '';
      const title = local.at(-1) || progressive?.text || items[0]?.label || '正在计算…';
      const label = [perfActive && '性能模式', counts, title].filter(Boolean).join(' · ');
      hud.title = [...local, ...items.map(item => (item.position ? '排队 ' + item.position : '运行中') +
        ' · ' + item.label)].join('\n');
      const txtEl = $('edsComputeHudText');
      if (txtEl) txtEl.textContent = label;
      hud.style.display = 'inline-flex';
      if (sep) sep.style.display = '';
    }
    const BUSY_HEARTBEAT_MS = 6000;
    function observeTask() {
      syncComputeHud('BUSY');
      if (current && !probe) schedule(BUSY_HEARTBEAT_MS);
    }
    async function fetchAndRenderJobs() {
      if (!current) return;
      const snapshot = current;
      try {
        const res = await bridgeRequest('/api/v1/jobs/list', 'GET', null, { timeoutMs: 3000 });
        if (current !== snapshot) return;
        if (res && typeof res === 'object') {
          const items = Array.isArray(res.jobs) ? res.jobs : (Array.isArray(res.items) ? res.items : []);
          const recent = Array.isArray(res.recent) ? res.recent : [];
          renderJobsList(items, recent);
        }
      } catch (_e) {
        // Fallback to heartbeat snapshot already rendered
      }
    }

    const jobRetryHandlers = new Map();

    function registerJobRetry(key, handler) {
      const k = String(key || '').trim();
      if (!k) return;
      if (typeof handler === 'function') {
        jobRetryHandlers.set(k, handler);
        jobRetryHandlers.set(k.toLowerCase(), handler);
      } else {
        jobRetryHandlers.delete(k);
        jobRetryHandlers.delete(k.toLowerCase());
      }
    }

    function resolveJobRetryHandler(item) {
      if (!item || typeof item !== 'object') return null;
      const id = String(item.id || '').trim();
      if (id && jobRetryHandlers.has(id)) return jobRetryHandlers.get(id);
      const rawLabel = String(item.label || item.kind || '').trim();
      if (rawLabel) {
        if (jobRetryHandlers.has(rawLabel)) return jobRetryHandlers.get(rawLabel);
        const low = rawLabel.toLowerCase();
        if (jobRetryHandlers.has(low)) return jobRetryHandlers.get(low);
        if ((low === '物理分析' || low === 'analyze') && typeof handleAnalyze === 'function') {
          return () => handleAnalyze({ triggerSource: 'manual' });
        }
        if ((low === '扫描电源轨' || low === 'scan-rails' || low === 'scan_rails') && typeof handleScanAllRails === 'function') {
          return () => handleScanAllRails();
        }
        if ((low === 'impedance' || low === '阻抗') && typeof handleRescanImpedance === 'function') {
          return () => handleRescanImpedance();
        }
        if (
          (low === '扫描地回流' || low === 'gnd_return_scan' || low === 'gnd-return/scan') &&
          typeof GndWorkbench !== 'undefined' &&
          GndWorkbench &&
          typeof GndWorkbench.runScan === 'function'
        ) {
          return () => GndWorkbench.runScan({ triggerSource: 'manual' });
        }
        if ((low === 'what_if' || low === 'what-if' || low === '试算') && typeof handleWhatIfPrecheck === 'function') {
          return () => handleWhatIfPrecheck();
        }
      }
      return null;
    }

    function buildJobDiagnosticText(item, stKey) {
      const label = String(item?.label || item?.kind || '计算任务');
      const errorCode = String(item?.error_code || stKey || 'JOB_FAILED');
      const summary = String(item?.error_summary || '').trim();
      const detailParts = [
        'job_label: ' + label,
        'job_state: ' + stKey,
      ];
      if (Number.isFinite(item?.elapsed_s)) detailParts.push('elapsed_s: ' + item.elapsed_s);
      if (summary) detailParts.push('error_summary: ' + summary);
      const detail = detailParts.join('\n');
      if (typeof buildSanitizedDiagnosticReport === 'function') {
        return buildSanitizedDiagnosticReport({
          errorCode,
          httpStatus: null,
          engineVersion: current?.display_version || current?.version || state?.engineDisplayVersion || state?.engineVersion || 'unknown',
          title: label,
          message: summary || stKey,
          detail,
        });
      }
      return [
        'EprjPhys Diagnostics',
        'timestamp: ' + new Date().toISOString(),
        'error_code: ' + errorCode,
        'http_status: none',
        'engine_version: ' + String(current?.display_version || current?.version || state?.engineVersion || 'unknown'),
        'workspace: unknown',
        'host_class: loopback',
        'detail:',
        detail,
      ].join('\n');
    }

    function renderJobsList(activeItems, recentItems) {
      const jobs = $('engineJobs');
      if (!jobs) return;
      jobs.replaceChildren();
      const statusMap = {
        RUNNING: '执行中',
        QUEUED: '排队中',
        SUCCEEDED: '完成',
        FAILED: '失败',
        CANCELLED: '已取消',
        TIMED_OUT: '超时',
      };
      const active = Array.isArray(activeItems) ? activeItems : [];
      const recent = Array.isArray(recentItems) ? recentItems.slice(0, 4) : [];
      text('engineJobsSummary', active.length ? '计算任务（' + active.length + ' 项未完成）' : '计算任务');
      if ($('engineJobsRefresh')) $('engineJobsRefresh').disabled = !current;
      if (!current) {
        jobs.textContent = '连接引擎后可查看任务。';
        return;
      }
      if (!active.length) jobs.textContent = '暂无运行或排队的任务';
      for (const [index, item] of [...active, ...recent].entries()) {
        const finished = index >= active.length;
        if (index === active.length) {
          const heading = document.createElement('strong');
          heading.textContent = '最近结束的任务（最多 4 条）';
          jobs.append(heading);
        }
        if (!item || typeof item !== 'object') continue;
        const row = document.createElement('div');
        row.className = 'engineJob';
        const stKey = String(item.state || item.status || '').toUpperCase();
        const isFailure = finished && (stKey === 'FAILED' || stKey === 'TIMED_OUT');
        if (isFailure) row.classList.add('is-error');
        const status = finished ? (statusMap[stKey] || '已结束')
          : item.cancelling ? '正在取消' : item.position ? '排队第 ' + item.position + ' 位' : statusMap[stKey] || '处理中';

        const meta = document.createElement('div');
        meta.className = 'engineJobMeta';
        let headText = (item.label || item.kind || '计算任务') + ' · ' + status;
        if (finished && Number.isFinite(item.elapsed_s)) headText += ' · 用时 ' + item.elapsed_s + ' 秒';
        const head = document.createElement('div');
        head.className = 'engineJobHead';
        head.textContent = headText;
        meta.append(head);

        if (isFailure) {
          const reasonParts = [];
          if (item.error_summary) reasonParts.push(String(item.error_summary));
          if (item.error_code && (!item.error_summary || !String(item.error_summary).includes(String(item.error_code)))) {
            reasonParts.push('[' + String(item.error_code) + ']');
          }
          const reasonText = reasonParts.join(' ') || (stKey === 'TIMED_OUT' ? '计算超时，已自动终止' : '任务执行失败');
          const reason = document.createElement('div');
          reason.className = 'engineJobReason';
          reason.textContent = reasonText;
          meta.append(reason);
        }
        row.append(meta);

        const actions = document.createElement('div');
        actions.className = 'engineJobActions';
        if (!finished && !item.cancelling && item.id && item.lane !== 'write' && item.mine !== false) {
          const button = document.createElement('button');
          button.className = 'btn btn-xs';
          button.type = 'button';
          button.textContent = '取消任务';
          button.onclick = () =>
            bridgeRequest('/api/v1/jobs/cancel', 'POST', { id: item.id, job_id: item.id })
              .then(() => { fetchAndRenderJobs(); return refresh(); })
              .catch(failure);
          actions.append(button);
        }
        if (isFailure) {
          const retryHandler = item.mine === true ? resolveJobRetryHandler(item) : null;
          if (typeof retryHandler === 'function') {
            const btnRetry = document.createElement('button');
            btnRetry.className = 'btn btn-xs btn-primary';
            btnRetry.type = 'button';
            if (btnRetry.dataset) btnRetry.dataset.jobAction = 'retry';
            btnRetry.textContent = '重试';
            let running = false;
            btnRetry.onclick = async () => {
              if (running) return;
              running = true;
              btnRetry.disabled = true;
              btnRetry.textContent = '重试中…';
              try {
                await Promise.resolve(retryHandler());
              } finally {
                running = false;
                btnRetry.disabled = false;
                btnRetry.textContent = '重试';
              }
            };
            actions.append(btnRetry);
          }
          const btnDiag = document.createElement('button');
          btnDiag.className = 'btn btn-xs';
          btnDiag.type = 'button';
          if (btnDiag.dataset) btnDiag.dataset.jobAction = 'copy-diagnostics';
          btnDiag.textContent = '复制诊断';
          btnDiag.onclick = async () => {
            const report = buildJobDiagnosticText(item, stKey);
            const ok = typeof copyTextToClipboard === 'function'
              ? await copyTextToClipboard(report, { skipWatermark: true, source: 'diagnostics' })
              : false;
            btnDiag.textContent = ok ? '已复制' : '请手动复制';
            setTimeout(() => { btnDiag.textContent = '复制诊断'; }, 1800);
          };
          actions.append(btnDiag);
        }
        if (actions.childNodes.length) row.append(actions);
        jobs.append(row);
      }
    }

    async function stopEngine(restartAfter) {
      const epInfo = typeof classifyEngineEndpoint === 'function'
        ? classifyEngineEndpoint(getValidatedBridgeBase())
        : null;
      if (!epInfo?.isLoopback || epInfo.isHttps || !current?.instance_id ||
          lastGeneration !== state.bridgeGeneration || lastAddress !== epInfo.origin) {
        text('engineHint', '仅支持对本机回环引擎执行停止或重启操作。');
        return;
      }
      const instance = current.instance_id;
      const generation = state.bridgeGeneration;
      const commands = engineSetupCommands(epInfo.origin);
      const manual = restartAfter ? commands.start : commands.start.replace('daemon start', 'daemon stop');
      text('engineHint', restartAfter ? '正在重启本地引擎…' : '正在停止本地引擎…');
      try {
        const ack = await bridgeRequest('/control/stop', 'POST', {}, {
          timeoutMs: 4000,
          headers: { 'X-EprjPhys-Control': 'stop', 'X-EprjPhys-Instance-Id': instance },
        });
        if (ack?.service !== 'eprjphys-daemon' || !ack.stopping) throw Error('停止请求未获确认');
      } catch (err) {
        if (generation !== state.bridgeGeneration) return;
        const busy = err?.error_code === 'DAEMON_BUSY';
        await retryNow();
        if (generation !== state.bridgeGeneration || current?.instance_id !== instance) return;
        text('engineHint', busy
          ? '仍有请求未结束，重启已取消。请先检查计算任务和其他客户端，确认写入结束后再试。'
          : '未能确认引擎停止。请检查连接或在终端执行 ' + manual);
        return;
      }
      if (generation !== state.bridgeGeneration || current?.instance_id !== instance) return;
      clearTimeout(timer);
      wakeTried = true;
      current = null;
      AppStore.patchEngine({ engineBlockReason: '引擎正在停止，请稍后重试。' });
      render('DRAINING', state.engineBlockReason);
      for (let i = 0; i < 10; ++i) {
        await new Promise(resolve => setTimeout(resolve, 400));
        if (generation !== state.bridgeGeneration) return;
        try {
          const live = await bridgeRequest('/status', 'GET', null, { timeoutMs: 1500 });
          if (live.instance_id !== instance) return retryNow();
        } catch (err) {
          if (generation !== state.bridgeGeneration) return;
          if (err?.httpStatus || err?.name === 'TimeoutError') break;
          AppStore.patchEngine({ engineBlockReason: '本地引擎已停止，请重新启动。' });
          render('UNAVAILABLE', '本地引擎已停止。');
          text('engineHint', '');
          if (restartAfter) await launch('start');
          return;
        }
      }
      text('engineHint', '引擎已收到停止请求，尚未确认退出。请稍后重新连接。');
      await retryNow();
    }

    function isBackdropOpen(id) {
      const el = $(id);
      return Boolean(el && el.classList.contains('open'));
    }

    function hasOpenOverlayBackdrop() {
      return isBackdropOpen('edsConnectBackdrop')
        || isBackdropOpen('edsSettingsBackdrop')
        || isBackdropOpen('rulesModalBackdrop');
    }

    async function closeOverlayBackdrops() {
      if (isBackdropOpen('edsConnectBackdrop')) {
        if (typeof requestCloseConnectDrawer === 'function') {
          const closed = await requestCloseConnectDrawer();
          if (!closed) return false;
        } else if (typeof closeConnectDrawer === 'function') {
          closeConnectDrawer();
        } else {
          $('edsConnectBackdrop').classList.remove('open');
        }
      }
      if (isBackdropOpen('edsSettingsBackdrop')) {
        if (typeof requestCloseSettingsDrawer === 'function') {
          const closed = await requestCloseSettingsDrawer();
          if (!closed) return false;
        } else if (typeof closeSettingsDrawer === 'function') {
          closeSettingsDrawer();
        } else {
          $('edsSettingsBackdrop').classList.remove('open');
        }
      }
      if (isBackdropOpen('rulesModalBackdrop')) {
        if (typeof requestCloseDesignRulesModal === 'function') {
          const closed = await requestCloseDesignRulesModal();
          if (!closed) return false;
        } else if (typeof closeDesignRulesModal === 'function') {
          closeDesignRulesModal();
        } else {
          $('rulesModalBackdrop').classList.remove('open');
        }
      }
      return true;
    }

    let engineTabsCtrl = null;

    function setActiveTab(tab) {
      const next = tab === 'advanced' ? 'advanced' : 'setup';
      const setupTab = $('engineTabSetup');
      const advTab = $('engineTabAdvanced');
      const setupPanel = $('enginePanelSetup');
      const advPanel = $('enginePanelAdvanced');
      if (setupTab) {
        setupTab.classList.toggle('active', next === 'setup');
        setupTab.setAttribute('aria-selected', next === 'setup' ? 'true' : 'false');
        setupTab.setAttribute('tabindex', next === 'setup' ? '0' : '-1');
      }
      if (advTab) {
        advTab.classList.toggle('active', next === 'advanced');
        advTab.setAttribute('aria-selected', next === 'advanced' ? 'true' : 'false');
        advTab.setAttribute('tabindex', next === 'advanced' ? '0' : '-1');
      }
      if (engineTabsCtrl) {
        engineTabsCtrl.sync(next === 'advanced' ? advTab : setupTab);
      }
      if (setupPanel) setupPanel.hidden = next !== 'setup';
      if (advPanel) advPanel.hidden = next !== 'advanced';
    }

    function setEngineEndpointStatus(msg, tone) {
      const el = $('engineBridgeCheckStatus');
      if (!el) return;
      if (!msg) {
        el.textContent = '';
        el.hidden = true;
        el.style.color = '';
        el.removeAttribute('data-tone');
        return;
      }
      el.textContent = msg;
      el.hidden = false;
      el.setAttribute('data-tone', tone || 'info');
      if (tone === 'ok') el.style.color = 'var(--verdict-pass-fg)';
      else if (tone === 'err') el.style.color = 'var(--verdict-fail-fg)';
      else el.style.color = 'var(--text-secondary)';
    }

    async function handleEngineEndpointCheck() {
      if (typeof checkBridgeEndpointDraft === 'function') {
        return checkBridgeEndpointDraft({
          key: 'engine',
          inputId: 'engineBridgeUrl',
          buttonId: 'engineBtnCheck',
          statusId: 'engineBridgeCheckStatus',
        });
      }
    }

    async function handleEngineEndpointApply() {
      const inputEl = $('engineBridgeUrl');
      if (!inputEl || typeof confirmAndApplyBridgeUrl !== 'function') return;
      if (typeof resetBridgeEndpointCheck === 'function') {
        resetBridgeEndpointCheck('engine', { buttonId: 'engineBtnCheck', statusId: 'engineBridgeCheckStatus' });
      }
      let res;
      try {
        res = await confirmAndApplyBridgeUrl(inputEl.value);
      } catch (err) {
        const info = typeof normalizeError === 'function' ? normalizeError(err, '引擎地址校验失败') : null;
        setEngineEndpointStatus((info && info.message) || String(err?.message || err), 'err');
        return;
      }
      if (!res || !res.accepted) {
        setEngineEndpointStatus('已取消修改引擎地址。', 'info');
        return;
      }
      syncSetup(true);
      setEngineEndpointStatus(
        res.changed ? '✓ 已应用新地址，正在连接引擎…' : '当前已使用该地址，正在重新连接…',
        'ok',
      );
      await retryNow();
    }

    function closeDrawer() {
      if (!drawer) return;
      if (typeof resetBridgeEndpointCheck === 'function') {
        resetBridgeEndpointCheck('engine', { buttonId: 'engineBtnCheck', statusId: 'engineBridgeCheckStatus' });
      }
      if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
        EDS.DialogFocus.close(drawer);
        return;
      }
      try {
        if (typeof drawer.close === 'function' && drawer.open) {
          drawer.close();
        }
      } catch (_e) {
        // Fallback below handles WebViews where dialog.close() throws or no-ops
      }
      // The stylesheet hides the drawer without [open]. A queued close event
      // can arrive after a subsequent showModal(), so never hide it inline.
      drawer.removeAttribute('open');
    }

    async function open(opts) {
      const o = (opts && typeof opts === 'object') ? opts : {};
      const opener = typeof document !== 'undefined' ? document.activeElement : null;
      if (hasOpenOverlayBackdrop()) {
        const closed = await closeOverlayBackdrops();
        if (!closed) return false;
      }
      setActiveTab(o.tab === 'advanced' ? 'advanced' : 'setup');
      const origin = getValidatedBridgeBase();
      const epInfo = typeof classifyEngineEndpoint === 'function' ? classifyEngineEndpoint(origin) : null;
      const endpointInput = $('engineBridgeUrl');
      if (endpointInput) endpointInput.value = origin;
      if (typeof syncDaemonLogHint === 'function') syncDaemonLogHint(origin);
      if (typeof resetBridgeEndpointCheck === 'function') {
        resetBridgeEndpointCheck('engine', { buttonId: 'engineBtnCheck', statusId: 'engineBridgeCheckStatus' });
      } else {
        setEngineEndpointStatus('', '');
      }
      const endpointDetails = $('engineEndpointDetails');
      if (endpointDetails) {
        endpointDetails.open = Boolean(o.focusEndpoint || (epInfo && !epInfo.isLoopback));
      }
      if (setupOrigin) syncSetup();
      if (o.expandSetup === true) {
        const setupEl = $('engineSetup');
        if (setupEl && !setupEl.hidden) setupEl.open = true;
      }
      if (current && !probe) schedule(150);
      if (drawer) {
        if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
          EDS.DialogFocus.open(drawer, opener);
        } else if (!drawer.open) {
          if (typeof drawer.showModal === 'function') drawer.showModal();
          else drawer.setAttribute('open', '');
        }
      }
      if (o.focusEndpoint && endpointInput) {
        endpointInput.focus();
        endpointInput.select();
      }
      if (current) fetchAndRenderJobs();
      return true;
    }
    function getReadinessSnapshot() {
      const origin = typeof getValidatedBridgeBase === 'function'
        ? getValidatedBridgeBase()
        : DEFAULT_BRIDGE_URL;
      const epInfo = typeof classifyEngineEndpoint === 'function'
        ? classifyEngineEndpoint(origin)
        : null;
      const bundledWheelName = wheelBundle ? wheelBundle.filename : '';
      const commands = typeof engineSetupCommands === 'function'
        ? engineSetupCommands(origin, bundledWheelName || undefined)
        : null;
      const ready = phase === 'READY' || phase === 'BUSY';
      const reason = String(state.engineBlockReason || lastMessage || '').trim();
      return Object.freeze({
        phase,
        label: labels[phase] || phase,
        ready,
        reason,
        origin,
        isLoopback: Boolean(commands),
        isRemote: Boolean(epInfo && !epInfo.isLoopback),
        isHttps: Boolean(epInfo && epInfo.isHttps),
        commands,
        hasBootstrapper: Boolean(hasBootstrapper),
        hasBundledWheel: Boolean(wheelBundle),
        bundledWheelName,
        engineVersion: state.engineDisplayVersion || state.engineVersion || '',
      });
    }
    function render(next, msg = '') {
      phase = next;
      lastMessage = msg || '';
      const d = current || {},
        j = d.jobs || {},
        c = d.clients || {};
      const ready = phase === 'READY' || phase === 'BUSY';
      const isUpdating = phase === 'UPDATING';
      const isBusy = phase === 'BUSY' || phase === 'PROBING' || phase === 'STARTING' || isUpdating;
      const update = d.update_state === 'UPDATE_READY';
      const cleanVer = (typeof formatRunningEngineVersion === 'function'
        ? formatRunningEngineVersion(d)
        : '') || (typeof formatRunningEngineVersion === 'function'
          ? formatRunningEngineVersion(state.engineDisplayVersion || state.engineVersion)
          : String(state.engineDisplayVersion || state.engineVersion || '').trim());
      const verPatch = {};
      if (d && typeof d.version === 'string' && d.version.trim()) {
        verPatch.engineVersion = d.version.trim();
        verPatch.engineDisplayVersion = cleanVer || d.version.trim();
      }
      if (d && typeof d.install_kind === 'string') {
        verPatch.engineInstallKind = d.install_kind.trim();
      }
      if (Object.keys(verPatch).length) AppStore.patchEngine(verPatch, { silent: true });
      const pendingUpdate = state.enginePendingUpdate && typeof state.enginePendingUpdate === 'object'
        ? state.enginePendingUpdate
        : null;
      const pendingTargetClean = pendingUpdate?.targetVersion
        ? ((typeof formatRunningEngineVersion === 'function'
            ? formatRunningEngineVersion(pendingUpdate.targetVersion)
            : '') || String(pendingUpdate.targetVersion))
        : '';
      const epInfo = typeof classifyEngineEndpoint === 'function'
        ? classifyEngineEndpoint(getValidatedBridgeBase())
        : null;
      const isRemote = Boolean(epInfo && !epInfo.isLoopback);
      if (setupOrigin) syncSetup();
      const isPlainHttpRemote = Boolean(epInfo && epInfo.isRemotePlainHttp);
      const remotePrefix = isRemote
        ? (isPlainHttpRemote ? '远程(明文) · ' : '远程 · ')
        : '';
      if ($('engineTitle')) {
        $('engineTitle').textContent = isRemote ? '远程计算引擎' : '本地计算引擎';
      }
      const fullTooltip =
        remotePrefix +
        labels[phase] +
        (isRemote && epInfo && isPlainHttpRemote ? '（未加密明文 HTTP）' : '') +
        (ready && cleanVer ? ' · 当前引擎 v' + cleanVer : '') +
        (ready ? ' · ' + (j.running || 0) + ' 运行 / ' + (j.queued || 0) + ' 等待' : '') +
        (pendingUpdate ? ' · 当前任务完成后自动更新' : (update ? ' · 可更新' : d.update_state === 'DOWNLOADING' ? ' · 正在下载' : '')) +
        ' · 点击查看引擎状态';
      const mismatch = phase === 'INCOMPATIBLE';
      const conciseLabel = mismatch
        ? '版本不匹配'
        : isUpdating
          ? '正在更新引擎'
          : phase === 'READY'
            ? (isRemote
                ? (isPlainHttpRemote
                    ? ('远程(明文)' + (cleanVer ? ' · v' + cleanVer : ''))
                    : ('远程' + (cleanVer ? ' · v' + cleanVer : '就绪')))
                : (pendingUpdate
                    ? ((cleanVer ? '引擎 v' + cleanVer : '就绪') + ' · 空闲后更新')
                    : update
                      ? ((cleanVer ? '引擎 v' + cleanVer : '就绪') + ' · 可更新')
                      : (cleanVer ? '引擎 v' + cleanVer : '就绪')))
            : phase === 'BUSY'
              ? ((isRemote ? '远程计算中' : '计算中') +
                  ((j.running || 0) > 0 ? ' · ' + j.running : '') +
                  (pendingUpdate ? ' · 完成后更新' : ''))
              : phase === 'PROBING'
                ? '检测中'
                : phase === 'STARTING'
                  ? '启动中'
                  : labels[phase];
      if (state.connected !== ready) setConnStatus(ready, conciseLabel, d);
      else if (ready && typeof updateServerCacheInfo === 'function') updateServerCacheInfo(d);
      if (typeof renderBuildTrustUi === 'function') renderBuildTrustUi();
      const pillEl = $('connPill');
      if (pillEl) {
        if (pillEl.dataset) delete pillEl.dataset.restLabel;
        const showPillBars = phase === 'PROBING' || phase === 'STARTING' || isUpdating;
        pillEl.classList.toggle('is-busy', isBusy);
        pillEl.classList.toggle('warn', mismatch || (ready && isRemote));
        pillEl.classList.toggle('ok', (ready && !isRemote && !mismatch) || isUpdating);
        pillEl.classList.toggle('err', !ready && !isBusy && !mismatch);
        pillEl.title = fullTooltip;
        if (showPillBars) {
          pillEl.innerHTML =
            '<span class="eds-loader-bars" aria-hidden="true"><i></i><i></i><i></i><i></i></span>' +
            '<span>' + escapeHtml(conciseLabel) + '</span>';
        } else {
          pillEl.textContent = conciseLabel;
        }
      }
      text('enginePhase', remotePrefix + labels[phase]);
      syncComputeHud(phase, j);
      const waitReason = d.has_uncertain || d.active_plans || state.txRunning
        ? '请先确认写入结果。'
        : j.running || j.queued
          ? '正在计算 ' + (j.running || 0) + ' 项，排队 ' + (j.queued || 0) + ' 项。'
          : d.pending_requests || d.active_requests
            ? '仍有请求尚未结束，请检查其他客户端。'
            : '正在等待引擎空闲。';
      const defaultMsg = isUpdating
        ? '正在后台自动切换至新版计算引擎，完成后将自动恢复连接。'
        : ready
          ? (isRemote && epInfo
              ? '注意：当前已连接远程求解器，PCB 工程数据将发送至该外部服务处理。' +
                  (isPlainHttpRemote ? '当前为未加密明文 HTTP 连接，存在窃听与篡改风险。' : '')
              : (pendingUpdate
                  ? (waitReason + '空闲后自动更新，当前引擎可继续使用。')
                  : ''))
          : '需要计算的操作暂不可用，已有结果可能过期。';
      text('engineMessage', msg || defaultMsg);
      text(
        'engineStats',
        current
          ? '当前引擎 ' +
              (cleanVer ? 'v' + cleanVer : '未知') +
              (pendingUpdate && pendingTargetClean ? '（待空闲更新至 v' + pendingTargetClean + '）' : '')
          : (isUpdating && rolloverTargetVersion ? '正在切换至引擎 v' + rolloverTargetVersion : ''),
      );
      if (current) {
        text('engineTechnical', [
          d.ownership === 'manual' ? '手动启动' : '按需托管',
          '已连接的客户端：面板 ' + (c.eda || 0) + ' 个，AI 助手（MCP）' + (c.mcp || 0) + ' 个，命令行 ' + (c.cli || 0) + ' 个',
          d.pending_requests > 0 && '未结束的请求：' + d.pending_requests,
          d.last_update_error?.message_zh && '上次更新：' + d.last_update_error.message_zh,
          d.pid && '进程号：' + d.pid,
          d.instance_id && '引擎实例：' + d.instance_id,
        ].filter(Boolean).join('\n'));
      } else {
        text('engineTechnical', '尚未连接引擎。请确认引擎已启动，再点「重新连接」。');
      }
      const canBootstrap = !isRemote && !epInfo?.isHttps && hasBootstrapper;
      $('engineWake').hidden =
        !canBootstrap || !hasEda() || !eda.sys_Window?.open || ready || phase === 'DRAINING' || isUpdating;
      $('engineRepair').hidden = !hasBootstrapper || !hasEda() || !eda.sys_Window?.open;
      $('engineApply').hidden = isRemote || epInfo?.isHttps || !update || phase === 'DRAINING' || isUpdating;
      const canStop = epInfo?.isLoopback && !epInfo.isHttps && d.instance_id && d.protocol_version === 1 && !isUpdating;
      if ($('engineRestart')) $('engineRestart').hidden = !canStop;
      if ($('engineStop')) $('engineStop').hidden = !canStop;
      renderJobsList(j.items || [], j.recent || []);
      if (typeof refreshPhysicsCanvasGuide === 'function') refreshPhysicsCanvasGuide();
    }
    function resolveEngineHostClass() {
      try {
        const origin = typeof getValidatedBridgeBase === 'function' ? getValidatedBridgeBase() : DEFAULT_BRIDGE_URL;
        const ep = typeof classifyEngineEndpoint === 'function' ? classifyEngineEndpoint(origin) : null;
        if (ep) {
          if (ep.isLoopback) return ep.port ? ('loopback:' + ep.port) : 'loopback';
          if (ep.isRemotePlainHttp) return 'remote-http';
          if (ep.isHttps) return 'remote-https';
        }
      } catch (_) {}
      return 'unknown';
    }
    function collectEngineDiagnosticsMeta() {
      const d = current || {};
      const c = d.clients || {};
      const j = d.jobs || {};
      const extVer = typeof EXT_EFFECTIVE_VERSION !== 'undefined' && EXT_EFFECTIVE_VERSION
        ? EXT_EFFECTIVE_VERSION
        : (typeof EXTENSION_BASE_VERSION !== 'undefined' && EXTENSION_BASE_VERSION ? EXTENSION_BASE_VERSION : 'unknown');
      const engineVer = current
        ? (formatRunningEngineVersion(current) || d.display_version || d.version || 'unknown')
        : 'disconnected';
      const hostClass = resolveEngineHostClass();
      const daemonLogText = ($('cfgDaemonLog')?.textContent || '').trim() ||
        (typeof daemonLogHint === 'function' && typeof getValidatedBridgeBase === 'function'
          ? daemonLogHint(getValidatedBridgeBase())
          : '');
      const launcherLogEl = $('cfgLauncherLog');
      const launcherLogText = launcherLogEl && !launcherLogEl.hidden
        ? (launcherLogEl.textContent || '').trim()
        : '';
      const techText = ($('engineTechnical')?.textContent || '').trim();
      const recentJobs = Array.isArray(j.recent)
        ? j.recent.slice(0, 10).map((job) => ({
            label: job?.label || '',
            state: job?.state || '',
            error_code: job?.error_code || '',
            error_summary: job?.error_summary || '',
          }))
        : [];
      const detailLines = [
        'extension_version: ' + extVer,
        'engine_package_version: ' + (typeof ENGINE_PACKAGE_VERSION !== 'undefined' ? ENGINE_PACKAGE_VERSION : 'unknown'),
        'phase: ' + phase,
        'host_class: ' + hostClass,
      ];
      if (d.abi_fingerprint) detailLines.push('abi_fingerprint: ' + d.abi_fingerprint);
      if (techText) detailLines.push(techText);
      if (lastMessage) detailLines.push('last_message: ' + lastMessage);
      if (daemonLogText) detailLines.push('daemon_log: ' + daemonLogText);
      if (launcherLogText) detailLines.push('launcher_log: ' + launcherLogText);
      return {
        errorCode: phase === 'READY' || phase === 'BUSY' ? 'ENGINE_DIAGNOSTICS' : ('ENGINE_' + phase),
        extensionVersion: extVer,
        engineVersion: engineVer,
        hostClass,
        title: '本地计算引擎连接排查 (' + (labels[phase] || phase) + ')',
        message: lastMessage || ($('engineMessage')?.textContent || '').trim(),
        detail: detailLines.join('\n'),
        engine: {
          phase,
          ownership: d.ownership || (current ? 'managed' : 'disconnected'),
          instance_id: d.instance_id || '',
          pid: d.pid ?? null,
          protocol_version: d.protocol_version ?? null,
          abi_fingerprint: d.abi_fingerprint || '',
          clients: current ? { eda: c.eda || 0, mcp: c.mcp || 0, cli: c.cli || 0 } : null,
          recent_jobs: recentJobs,
          log_hints: {
            daemon: daemonLogText,
            launcher: launcherLogText,
          },
        },
      };
    }
    function buildEngineDiagnosticText(meta) {
      if (typeof buildSanitizedDiagnosticReport === 'function') {
        return buildSanitizedDiagnosticReport(meta);
      }
      return [
        'EprjPhys Diagnostics',
        'timestamp: ' + new Date().toISOString(),
        'error_code: ' + (meta.errorCode || 'ENGINE_DIAGNOSTICS'),
        'engine_version: ' + (meta.engineVersion || 'unknown'),
        'host_class: ' + (meta.hostClass || 'unknown'),
        meta.detail ? ('detail:\n' + meta.detail) : '',
      ].filter(Boolean).join('\n');
    }
    async function copyEngineDiagnostics() {
      const meta = collectEngineDiagnosticsMeta();
      const report = buildEngineDiagnosticText(meta);
      const ok = typeof copyTextToClipboard === 'function'
        ? await copyTextToClipboard(report, { skipWatermark: true, source: 'diagnostics' })
        : false;
      text('engineDiagnosticsHint', ok ? '已复制脱敏诊断信息。' : '复制失败，请手动复制下方技术信息。');
    }
    function exportEngineDiagnostics() {
      const meta = collectEngineDiagnosticsMeta();
      if (typeof exportDiagnosticBundle === 'function') {
        const res = exportDiagnosticBundle(meta);
        text('engineDiagnosticsHint', '已导出脱敏诊断包（' + res.filename + '）。');
        return;
      }
      const report = buildEngineDiagnosticText(meta);
      const jsonText = typeof buildSanitizedDiagnosticBundle === 'function'
        ? buildSanitizedDiagnosticBundle(Object.assign({}, meta, { reportText: report }))
        : JSON.stringify({
            schema: 'eprjphys.diagnostics.v1',
            timestamp: new Date().toISOString(),
            extension_version: meta.extensionVersion,
            engine_version: meta.engineVersion,
            error_code: meta.errorCode,
            host_class: meta.hostClass,
            report,
            engine: meta.engine,
          }, null, 2);
      const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
      const filename = 'eprjphys-diagnostics-' + stamp + '.json';
      if (typeof downloadTextBlob === 'function') {
        downloadTextBlob(jsonText, filename, 'application/json;charset=utf-8');
      }
      text('engineDiagnosticsHint', '已导出脱敏诊断包（' + filename + '）。');
    }
    function reportEngineIssue() {
      const meta = collectEngineDiagnosticsMeta();
      const report = buildEngineDiagnosticText(meta);
      let url = '';
      if (typeof buildDiagnosticIssueUrl === 'function') {
        url = buildDiagnosticIssueUrl(Object.assign({}, meta, { reportText: report }));
      } else {
        const base = 'https://github.com/KrOik/eprjphys/issues/new';
        const title = '[Diagnostics] ' + (meta.errorCode || 'ENGINE_DIAGNOSTICS');
        const note = '\n\n> 如诊断详情较长，请点击「导出诊断包」并将 JSON 文件附在 Issue 中。';
        const candidate = base + '?title=' + encodeURIComponent(title) + '&body=' + encodeURIComponent(report);
        url = candidate.length <= 1800
          ? candidate
          : (base + '?title=' + encodeURIComponent(title) + '&body=' + encodeURIComponent(report.slice(0, 400) + '…' + note)).slice(0, 1800);
      }
      let opened = false;
      if (typeof openExternalIssueUrl === 'function') {
        opened = openExternalIssueUrl(url);
      } else {
        try {
          if (hasEda() && typeof eda !== 'undefined' && eda?.sys_Window && typeof eda.sys_Window.open === 'function') {
            eda.sys_Window.open(url, '_blank');
            opened = true;
          } else if (typeof window !== 'undefined' && typeof window.open === 'function') {
            window.open(url, '_blank', 'noopener,noreferrer');
            opened = true;
          }
        } catch (_) {
          opened = false;
        }
      }
      text(
        'engineDiagnosticsHint',
        opened
          ? '已打开问题反馈页面；如诊断详情较长，请附带导出的诊断包。'
          : '无法打开外部链接，请先复制或导出诊断包后手动提交。'
      );
    }
    function failure(err) {
      const info = typeof normalizeError === 'function' ? normalizeError(err, '引擎操作失败') : null;
      text('engineHint', (info && info.message) || truncateErrorText(err, 180));
    }
    let hasBootstrapper = false;
    async function readBundledExtensionAsset(relPath) {
      if (hasEda() && typeof eda.sys_FileSystem?.getExtensionFile === 'function') {
        try {
          const f = await eda.sys_FileSystem.getExtensionFile(relPath);
          if (f) return f;
        } catch (_) {}
      }
      if (
        !hasEda() &&
        typeof fetch === 'function' &&
        typeof window !== 'undefined' &&
        window.location &&
        String(window.location.pathname || '').includes('/iframe/')
      ) {
        try {
          const resp = await fetch('../' + relPath, { cache: 'no-store' });
          if (resp && resp.ok) return await resp.blob();
        } catch (_) {}
      }
      return null;
    }
    async function readBundledManifest() {
      if (bundleManifestLoaded) return { wheel: wheelBundle, skills: skillsBundle };
      const metaBlob = await readBundledExtensionAsset('bundle/manifest.json');
      if (!metaBlob || typeof metaBlob.text !== 'function') return { wheel: null, skills: null };
      let meta;
      try {
        meta = JSON.parse(await metaBlob.text());
      } catch (_) {
        bundleManifestLoaded = true;
        return { wheel: null, skills: null };
      }
      bundleManifestLoaded = true;
      const sp = meta && meta.solid_pack;
      if (
        sp &&
        sp.format === 'eprjphys-solid-lzma1-v1' &&
        typeof sp.filename === 'string' &&
        /^eprjphys-[0-9A-Za-z._+-]+\.bundle\.lzma$/.test(sp.filename) &&
        typeof sp.sha256 === 'string' &&
        /^[0-9a-f]{64}$/i.test(sp.sha256) &&
        typeof sp.solid_sha256 === 'string' &&
        /^[0-9a-f]{64}$/i.test(sp.solid_sha256)
      ) {
        solidPackBundle = {
          format: sp.format,
          filename: sp.filename,
          sha256: sp.sha256.toLowerCase(),
          size_bytes: Number(sp.size_bytes) || 0,
          solid_sha256: sp.solid_sha256.toLowerCase(),
          solid_size_bytes: Number(sp.solid_size_bytes) || 0,
          stored_wheel_sha256:
            typeof sp.stored_wheel_sha256 === 'string' && /^[0-9a-f]{64}$/i.test(sp.stored_wheel_sha256)
              ? sp.stored_wheel_sha256.toLowerCase()
              : '',
        };
      }
      if (
        meta &&
        typeof meta.filename === 'string' &&
        meta.filename === 'eprjphys-' + ENGINE_PACKAGE_VERSION + '-py3-none-any.whl' &&
        meta.engine_version === ENGINE_PACKAGE_VERSION &&
        typeof meta.sha256 === 'string' &&
        /^[0-9a-f]{64}$/i.test(meta.sha256)
      ) {
        wheelBundle = {
          filename: meta.filename,
          version: String(meta.engine_version || meta.filename.split('-')[1]),
          sha256: meta.sha256.toLowerCase(),
          stored_sha256: solidPackBundle ? solidPackBundle.stored_wheel_sha256 : '',
          size_bytes: Number(meta.size_bytes) || 0,
          solid: Boolean(meta.solid && solidPackBundle),
        };
      }
      const sm = meta && meta.skills_mcp;
      if (
        sm &&
        typeof sm.filename === 'string' &&
        sm.filename === 'eprjphys-skills-mcp-' + EXTENSION_BASE_VERSION + '.zip' &&
        typeof sm.sha256 === 'string' &&
        /^[0-9a-f]{64}$/i.test(sm.sha256)
      ) {
        skillsBundle = {
          filename: sm.filename,
          version: String(meta.version || EXTENSION_BASE_VERSION),
          sha256: sm.sha256.toLowerCase(),
          size_bytes: Number(sm.size_bytes) || 0,
          solid: Boolean(sm.solid && solidPackBundle),
        };
      }
      return { wheel: wheelBundle, skills: skillsBundle };
    }
    function encodeBytesToBase64(bytes) {
      if (typeof arrayBufferToBase64 === 'function') {
        return arrayBufferToBase64(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength));
      }
      let bin = '';
      const chunk = 0x8000;
      for (let i = 0; i < bytes.length; i += chunk) {
        bin += String.fromCharCode(...bytes.subarray(i, i + chunk));
      }
      return btoa(bin);
    }
    async function saveVerifiedBytesToDisk(outBlob, filename, hintTarget, successSuffix) {
      if (hasEda() && typeof eda.sys_FileSystem?.saveFile === 'function') {
        await eda.sys_FileSystem.saveFile(outBlob, filename);
      } else {
        downloadBlob(outBlob, filename, { revokeDelayMs: 5000 });
      }
      text(hintTarget, '已保存 ' + filename + '（完整性校验通过）。' + successSuffix);
    }
    async function exportVerifiedBundleItem(info, kind, hintTarget, successSuffix) {
      if (info.solid && solidPackBundle) {
        const packFile = await readBundledExtensionAsset('bundle/' + solidPackBundle.filename);
        if (!packFile || typeof packFile.arrayBuffer !== 'function') {
          throw Error('无法读取内置固实包 bundle/' + solidPackBundle.filename);
        }
        const packBuf = await packFile.arrayBuffer();
        const built = kind === 'skills'
          ? await reconstructBundledSkillsZipBytes(packBuf, solidPackBundle, { preferDeflate: true })
          : await reconstructBundledWheelBytes(packBuf, solidPackBundle, { preferDeflate: true });
        if (kind === 'wheel' && wheelBundle) {
          wheelBundle.reconstructed_sha256 = built.sha256;
        }
        const outBlob = new Blob([built.bytes], { type: 'application/octet-stream' });
        await saveVerifiedBytesToDisk(outBlob, info.filename, hintTarget, successSuffix);
        return;
      }
      const assetFile = await readBundledExtensionAsset('bundle/' + info.filename);
      if (!assetFile || typeof assetFile.arrayBuffer !== 'function') {
        throw Error('无法读取内置资源文件 bundle/' + info.filename);
      }
      const buf = await assetFile.arrayBuffer();
      if (typeof verifyBundledArchiveBuffer === 'function') {
        await verifyBundledArchiveBuffer(buf, info);
      } else if (window.crypto?.subtle) {
        const digest = await crypto.subtle.digest('SHA-256', buf);
        const hash = Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
        if (hash !== info.sha256) {
          throw Error('内置包完整性校验失败，已中止保存。');
        }
      }
      const outBlob = (hasEda() && assetFile instanceof Blob)
        ? assetFile
        : new Blob([buf], { type: 'application/octet-stream' });
      await saveVerifiedBytesToDisk(outBlob, info.filename, hintTarget, successSuffix);
    }
    async function loadVerifiedWheelPayload() {
      if (corruptBundleBlocked) return { corrupt: true, payload: null };
      const { wheel } = await readBundledManifest();
      if (!wheel) return { corrupt: false, payload: null };
      const expectedCacheKey = (wheel.solid && solidPackBundle) ? solidPackBundle.sha256 : wheel.sha256;
      if (verifiedWheelCache && verifiedWheelCache.bundleKey === expectedCacheKey) {
        return { corrupt: false, payload: verifiedWheelCache };
      }
      const targetRel = (wheel.solid && solidPackBundle)
        ? ('bundle/' + solidPackBundle.filename)
        : ('bundle/' + wheel.filename);
      const assetFile = await readBundledExtensionAsset(targetRel);
      if (!assetFile || typeof assetFile.arrayBuffer !== 'function') {
        corruptBundleBlocked = true;
        text('engineHint', '内置引擎包读取失败，已跳过自动覆盖安装。');
        return { corrupt: true, payload: null };
      }
      try {
        const buf = await assetFile.arrayBuffer();
        if (wheel.solid && solidPackBundle) {
          const built = await reconstructBundledWheelBytes(buf, solidPackBundle, { preferDeflate: false });
          wheel.reconstructed_sha256 = built.sha256;
          verifiedWheelCache = {
            bundleKey: expectedCacheKey,
            filename: wheel.filename,
            version: wheel.version,
            sha256: built.sha256,
            size_bytes: built.sizeBytes,
            wheel_base64: encodeBytesToBase64(built.bytes),
          };
          return { corrupt: false, payload: verifiedWheelCache };
        }
        if (typeof verifyBundledArchiveBuffer === 'function') {
          await verifyBundledArchiveBuffer(buf, wheel);
        }
        const bytes = new Uint8Array(buf);
        verifiedWheelCache = {
          bundleKey: expectedCacheKey,
          filename: wheel.filename,
          version: wheel.version,
          sha256: wheel.sha256,
          size_bytes: bytes.byteLength,
          wheel_base64: encodeBytesToBase64(bytes),
        };
        return { corrupt: false, payload: verifiedWheelCache };
      } catch (verifyErr) {
        corruptBundleBlocked = true;
        text('engineHint', String((verifyErr && verifyErr.message) || '内置引擎包校验未通过，已跳过自动安装。'));
        return { corrupt: true, payload: null };
      }
    }
    async function downloadBundledWheel() {
      const btn = $('engineDownloadWheel');
      if (!btn || btn.disabled) return;
      btn.disabled = true;
      text('engineHint', '正在校验并导出内置引擎包…');
      try {
        const { wheel } = await readBundledManifest();
        if (!wheel) throw Error('当前插件包未内嵌引擎 Wheel，请使用安装命令或前往发布页下载。');
        await exportVerifiedBundleItem(
          wheel,
          'wheel',
          'engineHint',
          '请在该目录打开 PowerShell，依次复制执行安装与启动命令。',
        );
      } finally {
        btn.disabled = false;
      }
    }
    async function downloadBundledSkills() {
      const btn = $('engineDownloadSkills');
      if (!btn || btn.disabled) return;
      btn.disabled = true;
      text('engineAgentHint', '正在校验并导出内置 Skill 与 MCP 包…');
      try {
        const { skills } = await readBundledManifest();
        if (!skills) throw Error('当前插件包未内嵌 Skill 与 MCP 压缩包。');
        await exportVerifiedBundleItem(
          skills,
          'skills',
          'engineAgentHint',
          '解压后包含完整 AGENT-SETUP.md、skills/eprjphys/ 与 MCP 配置模板。',
        );
      } finally {
        btn.disabled = false;
      }
    }
    async function readPackage() {
      if (bundle) return bundle;
      const file = hasEda() && await eda.sys_FileSystem?.getExtensionFile?.('engine/package.json');
      if (!file) return null;
      bundle = JSON.parse(await file.text());
      text(
        'enginePackage',
        'Windows x64 · ' +
          bundle.version +
          ' · ' +
          (bundle.offline ? '已内置' : '授权后下载') +
          ' ' +
          Math.ceil(bundle.size / 1048576) +
          ' MB · 当前用户目录',
      );
      return bundle;
    }
    async function verifyRelease(info) {
      const fs = eda.sys_FileSystem;
      const [manifest, publicKey] = await Promise.all([
        fs.getExtensionFile('engine/release.json'), fs.getExtensionFile('engine/key.xml')
      ]);
      if (!manifest || !publicKey || !window.crypto?.subtle) throw Error('缺少引擎签名或验证环境。');
      const signed = JSON.parse(await manifest.text());
      const doc = new DOMParser().parseFromString(await publicKey.text(), 'application/xml');
      const field = name => doc.querySelector(name).textContent.trim()
        .replaceAll('+','-').replaceAll('/','_').replace(/=+$/, '');
      const alg = { name:'RSASSA-PKCS1-v1_5', hash:'SHA-256' };
      const key = await crypto.subtle.importKey('jwk',
        { kty:'RSA', n:field('Modulus'), e:field('Exponent') },alg,false,['verify']);
      const bytes = str => Uint8Array.from(atob(str), c=>c.charCodeAt(0));
      const payload = bytes(signed.payload);
      if (!(await crypto.subtle.verify(alg, key, bytes(signed.signature), payload)))
        throw Error('发布清单签名无效，已停止部署。');
      const m = JSON.parse(new TextDecoder().decode(payload));
      if (m.platform!=='win-x64' || m.protocol!==1 || m.version!==info.version || m.size!==info.size)
        throw Error('部署清单与当前插件不兼容。');
    }
    async function install(offline) {
      if (!engineSetupCommands(getValidatedBridgeBase()) || !hasBootstrapper || $('engineInstall').disabled) return;
      $('engineInstall').disabled = $('engineOffline').disabled = true;
      text('engineHint', '正在核验发布清单与引导程序…');
      try { await exportBootstrap(offline); }
      finally { $('engineInstall').disabled = $('engineOffline').disabled = false; }
    }
    async function exportBootstrap(offline) {
      const info = await readPackage();
      await verifyRelease(info);
      if (
        !info.offline &&
        (info.dev || (eda.sys_Environment?.isOfflineMode && (await eda.sys_Environment.isOfflineMode())))
      )
        offline = true;
      const file = await eda.sys_FileSystem.getExtensionFile('engine/Bootstrap.exe');
      if (!file || !window.crypto?.subtle) throw Error('无法验证引导程序，请检查插件完整性。');
      const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
      const hash = Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
      if (hash !== info.bootstrap_sha256) throw Error('引导程序校验失败，已停止部署。');
      const name = offline ? 'EprjPhys-Offline.exe' : 'EprjPhys-Bootstrap.exe';
      await eda.sys_FileSystem.saveFile(file, name);
      text(
        'engineHint',
        '请运行保存的 ' +
          name +
          (offline && !info.offline ? '，并选择签名离线包。' : '，按提示确认。') +
          '完成后返回此面板即可连接。',
      );
      if (!current) {
        render('INSTALLING');
        retry = 0;
        schedule(1500);
      }
    }
    async function launch(action) {
      if (!engineSetupCommands(getValidatedBridgeBase())) return;
      if (!hasBootstrapper) {
        await copySetup('start', '已复制启动命令，请在终端运行。');
        retry = 0;
        schedule(500);
        return;
      }
      if (!hasEda() || !eda.sys_Window?.open) throw Error('请运行已保存的引导程序。');
      if (action === 'deploy' && current?.update_state === 'OFFLINE') {
        text('engineHint', '当前是离线模式。请使用新版离线插件或签名离线包更新。');
        return;
      }
      eda.sys_Window.open('eprjphys://' + action, '_blank');
      text('engineHint', '若系统未响应，请运行已保存的引导程序或重新导出。');
      if (!current) render('STARTING');
      retry = 0;
      schedule(500);
    }
    function schedule(ms) {
      clearTimeout(timer);
      if (!closed) timer = setTimeout(refresh, ms);
    }

    function getStuckTimeoutMs() {
      if (stuckTimeoutOverrideMs > 0) return stuckTimeoutOverrideMs;
      const baseSec = Number(state && state.bridgeTimeoutSec) || 120;
      return Math.max(45000, (baseSec + 15) * 1000);
    }

    function isRolloverActive() {
      return Boolean(upgradeExecutionPromise || (rolloverUntilMs > Date.now()));
    }

    function isSwitching() {
      return phase === 'UPDATING' || isRolloverActive();
    }

    function readSwitchLock(origin) {
      try {
        const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(SWITCH_LOCK_STORAGE_KEY) : null;
        if (!raw) return null;
        const parsed = JSON.parse(raw);
        if (!parsed || typeof parsed !== 'object') return null;
        if (parsed.origin !== origin) return null;
        if (!(Number(parsed.expiresAt) > Date.now())) {
          localStorage.removeItem(SWITCH_LOCK_STORAGE_KEY);
          return null;
        }
        return parsed;
      } catch (_) {
        return null;
      }
    }

    function acquireSwitchLock(origin, targetKey, instanceId) {
      const now = Date.now();
      const existing = readSwitchLock(origin);
      if (existing && existing.ownerId && existing.ownerId !== CLIENT_ID) {
        return { acquired: false, foreign: existing };
      }
      const next = {
        origin,
        ownerId: CLIENT_ID,
        targetKey,
        instanceId: instanceId || '',
        startedAt: existing?.startedAt || now,
        expiresAt: now + SWITCH_LOCK_TTL_MS,
      };
      try {
        if (typeof localStorage !== 'undefined') {
          localStorage.setItem(SWITCH_LOCK_STORAGE_KEY, JSON.stringify(next));
          const verify = readSwitchLock(origin);
          if (verify && verify.ownerId && verify.ownerId !== CLIENT_ID) {
            return { acquired: false, foreign: verify };
          }
        }
      } catch (_) {}
      return { acquired: true, foreign: null };
    }

    function releaseSwitchLock(origin) {
      try {
        if (typeof localStorage === 'undefined') return;
        const existing = readSwitchLock(origin);
        if (!existing || existing.ownerId === CLIENT_ID) {
          localStorage.removeItem(SWITCH_LOCK_STORAGE_KEY);
        }
      } catch (_) {}
    }

    function isClientBusy() {
      if (requests.size > 0 || (typeof hasPendingBridgeWork === 'function' && hasPendingBridgeWork())) return true;
      if (typeof state !== 'undefined' && state) {
        if (
          state.txRunning ||
          state.busy ||
          Number(state.activeBusyTasks) > 0 ||
          Number(state.activePerfModeTasks) > 0 ||
          state.analysisRun ||
          state.railScanRunning ||
          state.vcs?.ciBusy
        ) {
          return true;
        }
      }
      if (
        typeof ProgressiveRunner !== 'undefined' &&
        ProgressiveRunner &&
        ((typeof ProgressiveRunner.hasActiveJobs === 'function' && ProgressiveRunner.hasActiveJobs()) ||
          (typeof ProgressiveRunner.getActiveHudSummary === 'function' && ProgressiveRunner.getActiveHudSummary()))
      ) {
        return true;
      }
      return false;
    }

    function isDaemonBusy(d) {
      if (!d || typeof d !== 'object') return false;
      const jobs = d.jobs || {};
      return Boolean(
        (Number(jobs.running) || 0) > 0 ||
        (Number(jobs.queued) || 0) > 0 ||
        (Number(d.active_plans) || 0) > 0 ||
        (Number(d.pending_requests) || 0) > 0 ||
        d.has_uncertain
      );
    }

    function setPendingUpdateState(nextPending) {
      const prev = state.enginePendingUpdate;
      const same = Boolean(
        (!prev && !nextPending) ||
        (prev && nextPending &&
          prev.targetVersion === nextPending.targetVersion &&
          prev.state === nextPending.state &&
          prev.reason === nextPending.reason)
      );
      AppStore.patchEngine({ enginePendingUpdate: nextPending }, { silent: true });
      if (!same && typeof renderBuildTrustUi === 'function') {
        renderBuildTrustUi();
      }
    }

    function stopStuckWatchdog() {
      if (stuckWatchdogTimer) {
        clearTimeout(stuckWatchdogTimer);
        stuckWatchdogTimer = 0;
      }
    }

    function scheduleStuckWatchdog() {
      if (closed || stuckWatchdogTimer) return;
      const limitMs = getStuckTimeoutMs();
      const intervalMs = Math.min(2000, Math.max(40, Math.floor(limitMs / 3)));
      stuckWatchdogTimer = setTimeout(() => {
        stuckWatchdogTimer = 0;
        if (closed) return;
        if (!localDeferredUpgrade && !state.enginePendingUpdate) return;
        reclaimStuckTasksIfNeeded();
        if (localDeferredUpgrade || state.enginePendingUpdate) {
          scheduleStuckWatchdog();
        }
      }, intervalMs);
    }

    function reclaimStuckTasksIfNeeded() {
      const now = Date.now();
      const limitMs = getStuckTimeoutMs();
      // A long solve or queue wait is not a cancellation signal. Respect the
      // bridge timeout, progressive runner and write transaction independently.
      if (state.txRunning) return;
      const items = Array.isArray(current?.jobs?.items) ? current.jobs.items : [];
      for (const item of items) {
        if (!item?.id || item.mine !== true || item.lane === 'write' || item.cancelling ||
            item.is_stuck !== true || item.state !== 'RUNNING' || item.subscribers > 1) continue;
        bridgeRequest('/api/v1/jobs/cancel', 'POST', { id: item.id, job_id: item.id }, { timeoutMs: 3000 })
          .catch(() => {});
      }
      if ((typeof hasPendingBridgeWork === 'function' && hasPendingBridgeWork()) ||
          (typeof ProgressiveRunner !== 'undefined' && ProgressiveRunner?.hasActiveJobs?.()) ||
          items.some(item => item && !item.is_stuck && item.mine !== false)) return;

      // Only stale local bookkeeping is eligible after all transports settle.
      let reclaimedClient = false;
      for (const task of requests) {
        if (now - task.started >= limitMs) {
          requests.delete(task);
          reclaimedClient = true;
        }
      }
      const queuedAt = localDeferredUpgrade?.queuedAt || 0;
      if (queuedAt > 0 && now - queuedAt >= limitMs && requests.size === 0 &&
          (state.busy || state.activeBusyTasks || state.activePerfModeTasks ||
           state.analysisRun || state.railScanRunning)) {
        AppStore.patchAnalysis({
          busy: false,
          activeBusyTasks: 0,
          activePerfModeTasks: 0,
          analysisRun: null,
          railScanRunning: false,
        });
        reclaimedClient = true;
      }
      if (reclaimedClient) {
        syncComputeHud();
      }
      if (!isClientBusy() && localDeferredUpgrade) {
        notifyTaskIdle();
      }
    }

    function resolveReadyWaiters(ok, err) {
      if (!readyWaiters.size) return;
      const items = [...readyWaiters];
      readyWaiters.clear();
      for (const item of items) {
        clearTimeout(item.timer);
        if (item.signal && item.onAbort) {
          item.signal.removeEventListener('abort', item.onAbort);
        }
        if (ok) item.resolve(true);
        else item.reject(err || new Error('求解器引擎更新未能完成，请稍后重试。'));
      }
    }

    function waitForReady(opts = {}) {
      const signal = opts.signal;
      if (signal?.aborted) {
        return Promise.reject(Object.assign(new Error('已取消'), { name: 'AbortError', cancelled: true }));
      }
      if ((phase === 'READY' || phase === 'BUSY') && state.connected && !isRolloverActive()) {
        return Promise.resolve(true);
      }
      const timeoutMs = Math.max(1000, Number(opts.timeoutMs) || 25000);
      return new Promise((resolve, reject) => {
        /** @type {{ resolve: (v: boolean) => void, reject: (e: Error) => void, timer: ReturnType<typeof setTimeout>, onAbort?: () => void, signal?: AbortSignal }} */
        const entry = {
          resolve,
          reject,
          signal,
          timer: setTimeout(() => {
            readyWaiters.delete(entry);
            if (signal && entry.onAbort) signal.removeEventListener('abort', entry.onAbort);
            reject(Object.assign(new Error('等待引擎更新就绪超时'), {
              name: 'TimeoutError',
              code: 'TIMEOUT',
              timedOut: true,
            }));
          }, timeoutMs),
        };
        if (signal && typeof signal.addEventListener === 'function') {
          entry.onAbort = () => {
            clearTimeout(entry.timer);
            readyWaiters.delete(entry);
            reject(Object.assign(new Error('已取消'), { name: 'AbortError', cancelled: true }));
          };
          signal.addEventListener('abort', entry.onAbort, { once: true });
        }
        readyWaiters.add(entry);
      });
    }

    // A drain can be requested independently of an upgrade. A refused stop
    // leaves the same daemon draining indefinitely, even with an empty queue.
    let drainingInstance = '';
    function showDraining(d) {
      current = d;
      const local = classifyEngineEndpoint(lastAddress);
      if (local?.isLoopback && !local.isHttps && !isClientBusy() && drainingInstance !== d.instance_id) {
        drainingInstance = d.instance_id;
        bridgeRequest('/api/v1/lifecycle/release', 'POST', { kind: 'eda' }, { timeoutMs: 2000 })
          .catch(() => { if (drainingInstance === d.instance_id) drainingInstance = ''; });
      }
      setPendingUpdateState(null);
      AppStore.patchEngine({
        engineBlockReason: local?.isLoopback && !local.isHttps
          ? '引擎正在等待已有请求结束。若长时间未恢复，请确认没有写入操作，再点「重启引擎」。'
          : '远程引擎已暂停接收任务，请联系服务管理员。',
      });
      render('DRAINING', state.engineBlockReason);
      schedule(2500);
    }

    function beginRolloverWindow(oldInstanceId, targetVer, durationMs = ROLLOVER_WAIT_MS) {
      rolloverOldInstanceId = oldInstanceId || '';
      rolloverTargetVersion = targetVer || ENGINE_PACKAGE_VERSION;
      rolloverUntilMs = Math.max(rolloverUntilMs, Date.now() + durationMs);
      AppStore.patchEngine({ engineBlockReason: '' });
      current = null;
      render('UPDATING');
    }

    function finishRolloverWindow(origin) {
      rolloverOldInstanceId = '';
      rolloverTargetVersion = '';
      rolloverUntilMs = 0;
      if (origin) releaseSwitchLock(origin);
    }

    function recordInstanceUpgradeOutcome(memKey, outcome) {
      const prev = instanceUpgradeMemory.get(memKey);
      if (outcome === 'FAILED') {
        const fails = (prev?.fails || 0) + 1;
        const backoffMs = Math.min(60000, 15000 * Math.pow(2, fails - 1));
        instanceUpgradeMemory.set(memKey, { outcome: 'FAILED', fails, nextRetryAt: Date.now() + backoffMs });
      } else {
        instanceUpgradeMemory.set(memKey, { outcome, fails: 0, nextRetryAt: Infinity });
      }
    }

    function notifyTaskIdle() {
      if (closed || isClientBusy()) return;
      if (!localDeferredUpgrade && !state.enginePendingUpdate && !(current && current.draining)) return;
      clearTimeout(idleTriggerTimer);
      idleTriggerTimer = setTimeout(() => {
        idleTriggerTimer = 0;
        if (closed || isClientBusy()) return;
        if (current && current.draining) forceHealthProbe = true;
        if (!probe) {
          retry = 0;
          refresh();
        }
      }, 60);
    }

    async function executeSilentUpgrade(d, origin, plan, memKey, generation) {
      if (upgradeExecutionPromise) return upgradeExecutionPromise;
      upgradeExecutionPromise = (async () => {
        const instanceId = d.instance_id || '';
        const lock = acquireSwitchLock(origin, memKey, instanceId);
        if (!lock.acquired) {
          // Another panel tab owns the switch; wait calmly for the replacement daemon.
          localDeferredUpgrade = null;
          stopStuckWatchdog();
          setPendingUpdateState({ targetVersion: plan.targetVersion, state: 'SWITCHING', reason: plan.reason });
          beginRolloverWindow(instanceId, plan.targetVersion);
          return true;
        }
        if (plan.canControlUpgrade) {
          const wheelCheck = await loadVerifiedWheelPayload();
          if (generation !== state.bridgeGeneration) {
            releaseSwitchLock(origin);
            return false;
          }
          if (wheelCheck.corrupt) {
            releaseSwitchLock(origin);
            recordInstanceUpgradeOutcome(memKey, 'FAILED');
            localDeferredUpgrade = null;
            stopStuckWatchdog();
            setPendingUpdateState(null);
            return false;
          }
          const reqBody = {
            target_version: plan.targetVersion,
            defer_if_busy: true,
            reason: plan.reason === 'abi_mismatch' ? 'abi_mismatch' : 'version_drift',
          };
          if (wheelCheck.payload) {
            reqBody.filename = wheelCheck.payload.filename;
            reqBody.sha256 = wheelCheck.payload.sha256;
            reqBody.wheel_base64 = wheelCheck.payload.wheel_base64;
          }
          try {
            const headers = { 'X-EprjPhys-Control': 'upgrade' };
            if (instanceId) headers['X-EprjPhys-Instance-Id'] = instanceId;
            const ack = await bridgeRequest('/control/upgrade', 'POST', reqBody, {
              timeoutMs: 12000,
              headers,
            });
            if (generation !== state.bridgeGeneration) {
              releaseSwitchLock(origin);
              return false;
            }
            const ackState = String(ack?.state || '').toUpperCase();
            if (ackState === 'NOOP') {
              releaseSwitchLock(origin);
              recordInstanceUpgradeOutcome(memKey, 'NOOP');
              if (forceAbiRecoveryInstanceId === instanceId) forceAbiRecoveryInstanceId = '';
              localDeferredUpgrade = null;
              stopStuckWatchdog();
              setPendingUpdateState(null);
              return false;
            }
            if (ackState === 'DEFERRED' || ackState === 'STAGING') {
              // Daemon accepted and queued the deferred upgrade until external jobs finish.
              releaseSwitchLock(origin);
              localDeferredUpgrade = null;
              setPendingUpdateState({
                targetVersion: String(ack?.target_version || plan.targetVersion),
                state: 'DEFERRED',
                reason: plan.reason,
              });
              scheduleStuckWatchdog();
              return false;
            }
            if (ackState === 'SWITCHING') {
              localDeferredUpgrade = null;
              stopStuckWatchdog();
              if (forceAbiRecoveryInstanceId === instanceId) forceAbiRecoveryInstanceId = '';
              setPendingUpdateState({
                targetVersion: String(ack?.target_version || plan.targetVersion),
                state: 'SWITCHING',
                reason: plan.reason,
              });
              bridgeRequest('/api/v1/lifecycle/release', 'POST', { kind: 'eda' }, { timeoutMs: 2000 })
                .catch(() => {});
              beginRolloverWindow(instanceId, String(ack?.target_version || plan.targetVersion));
              return true;
            }
          } catch (upErr) {
            if (generation !== state.bridgeGeneration) {
              releaseSwitchLock(origin);
              return false;
            }
            if (upErr?.error_code === 'DAEMON_INSTANCE_CHANGED') {
              beginRolloverWindow(instanceId, plan.targetVersion, 15000);
              return true;
            }
            const notFound = upErr?.httpStatus === 404 || upErr?.error_code === 'NOT_FOUND';
            if (!notFound || !plan.canUriLaunch) {
              releaseSwitchLock(origin);
              recordInstanceUpgradeOutcome(memKey, notFound ? 'LEGACY_MANUAL' : 'FAILED');
              localDeferredUpgrade = null;
              stopStuckWatchdog();
              setPendingUpdateState(null);
              return false;
            }
            // Fall through to legacy URI launcher rollover if /control/upgrade returned 404.
          }
        }

        if (plan.canUriLaunch) {
          if (isDaemonBusy(d)) {
            releaseSwitchLock(origin);
            setPendingUpdateState({ targetVersion: plan.targetVersion, state: 'DEFERRED', reason: plan.reason });
            scheduleStuckWatchdog();
            return false;
          }
          if (!hasEda() || typeof eda.sys_Window?.open !== 'function') {
            releaseSwitchLock(origin);
            recordInstanceUpgradeOutcome(memKey, 'LEGACY_MANUAL');
            return false;
          }
          try {
            await bridgeRequest('/api/v1/lifecycle/release', 'POST', { kind: 'eda' }, { timeoutMs: 2000 })
              .catch(() => {});
            if (instanceId) {
              await bridgeRequest('/control/stop', 'POST', {}, {
                timeoutMs: 4000,
                headers: { 'X-EprjPhys-Control': 'stop', 'X-EprjPhys-Instance-Id': instanceId },
              });
            }
            localDeferredUpgrade = null;
            stopStuckWatchdog();
            if (forceAbiRecoveryInstanceId === instanceId) forceAbiRecoveryInstanceId = '';
            setPendingUpdateState({ targetVersion: plan.targetVersion, state: 'SWITCHING', reason: plan.reason });
            beginRolloverWindow(instanceId, plan.targetVersion);
            const action = hasBootstrapper ? 'deploy' : 'start';
            (async () => {
              for (let i = 0; i < 8; i += 1) {
                await new Promise((r) => setTimeout(r, 300));
                if (closed || generation !== state.bridgeGeneration) return;
                try {
                  const live = await bridgeRequest('/status', 'GET', null, { timeoutMs: 1200 });
                  if (live?.instance_id && live.instance_id !== instanceId) return;
                } catch (_) {
                  break;
                }
              }
              if (!closed && generation === state.bridgeGeneration) {
                try { eda.sys_Window.open('eprjphys://' + action, '_blank'); } catch (_) {}
              }
            })();
            return true;
          } catch (legacyErr) {
            releaseSwitchLock(origin);
            if (legacyErr?.error_code === 'DAEMON_BUSY') {
              setPendingUpdateState({ targetVersion: plan.targetVersion, state: 'DEFERRED', reason: plan.reason });
              scheduleStuckWatchdog();
              return false;
            }
            recordInstanceUpgradeOutcome(memKey, 'FAILED');
            return false;
          }
        }

        releaseSwitchLock(origin);
        recordInstanceUpgradeOutcome(memKey, 'LEGACY_MANUAL');
        return false;
      })().finally(() => {
        upgradeExecutionPromise = null;
      });
      return upgradeExecutionPromise;
    }

    async function evaluateAndHandleAutoUpgrade(d, origin, generation) {
      const epInfo = typeof classifyEngineEndpoint === 'function' ? classifyEngineEndpoint(origin) : null;
      if (!epInfo || !epInfo.isLoopback || epInfo.isHttps) return false;

      if (!bundleManifestLoaded && hasEda() && typeof eda.sys_FileSystem?.getExtensionFile === 'function') {
        await readBundledManifest().catch(() => ({ wheel: null, skills: null }));
        if (generation !== state.bridgeGeneration) return false;
      }

      const foreignLock = readSwitchLock(origin);
      if (foreignLock && foreignLock.ownerId && foreignLock.ownerId !== CLIENT_ID) {
        if (d.instance_id === foreignLock.instanceId) {
          setPendingUpdateState({ targetVersion: ENGINE_PACKAGE_VERSION, state: 'SWITCHING', reason: 'peer_tab_switch' });
          beginRolloverWindow(d.instance_id, ENGINE_PACKAGE_VERSION);
          return true;
        }
      }

      if (typeof evaluateEngineUpgradeNeed !== 'function') return false;
      const forceAbi = Boolean(
        forceAbiRecoveryInstanceId &&
        (!d.instance_id || forceAbiRecoveryInstanceId === d.instance_id || forceAbiRecoveryInstanceId === '*')
      );
      const plan = evaluateEngineUpgradeNeed(d, {
        targetBaseVersion: ENGINE_PACKAGE_VERSION,
        extIsRelease: EXT_IS_VERIFIED_RELEASE,
        wheelBundle,
        forceAbiRecovery: forceAbi,
        hasBootstrapper,
      });

      if (plan.alreadyPending) {
        setPendingUpdateState({
          targetVersion: plan.targetVersion,
          state: /** @type {'DEFERRED' | 'STAGING' | 'SWITCHING'} */ (plan.pendingState || 'DEFERRED'),
          reason: plan.reason,
        });
        if (plan.pendingState === 'SWITCHING') {
          if (!isClientBusy()) {
            bridgeRequest('/api/v1/lifecycle/release', 'POST', { kind: 'eda' }, { timeoutMs: 2000 }).catch(() => {});
          }
          beginRolloverWindow(d.instance_id, plan.targetVersion);
          return true;
        }
        scheduleStuckWatchdog();
        return false;
      }

      if (!plan.needed) {
        if (localDeferredUpgrade && localDeferredUpgrade.instanceId !== d.instance_id) {
          localDeferredUpgrade = null;
        }
        if (!localDeferredUpgrade) {
          stopStuckWatchdog();
          setPendingUpdateState(null);
        }
        return false;
      }

      // Unmodified legacy manual daemon with neither control-upgrade nor URI launcher:
      // keep working without killing it from the browser, and cooperate on external rollover.
      if (!plan.canControlUpgrade && !plan.canUriLaunch) {
        return false;
      }

      const memKey = (d.instance_id || 'no-inst') + '|' + (wheelBundle?.sha256 || plan.targetVersion) + '|' + plan.reason;
      const mem = instanceUpgradeMemory.get(memKey);
      if (mem) {
        if (mem.outcome === 'NOOP' || mem.outcome === 'LEGACY_MANUAL') return false;
        if (mem.outcome === 'FAILED' && (mem.fails >= 2 || Date.now() < mem.nextRetryAt)) return false;
      }
      if (corruptBundleBlocked && wheelBundle && !forceAbi) {
        return false;
      }

      if (isClientBusy()) {
        localDeferredUpgrade = {
          targetVersion: plan.targetVersion,
          reason: plan.reason,
          forceAbi,
          instanceId: d.instance_id || '',
          queuedAt: localDeferredUpgrade?.queuedAt || Date.now(),
        };
        setPendingUpdateState({
          targetVersion: plan.targetVersion,
          state: 'DEFERRED',
          reason: plan.reason,
        });
        scheduleStuckWatchdog();
        return false;
      }

      return executeSilentUpgrade(d, origin, plan, memKey, generation);
    }

    async function recoverAndWaitForReady(opts = {}) {
      const code = String(opts.errorCode || '');
      const origin = getValidatedBridgeBase();
      const epInfo = typeof classifyEngineEndpoint === 'function' ? classifyEngineEndpoint(origin) : null;
      if (!epInfo?.isLoopback || epInfo.isHttps) {
        throw opts.error || new Error('当前远程引擎暂不可用');
      }
      if (code === 'DAEMON_ABI_MISMATCH') {
        forceAbiRecoveryInstanceId = current?.instance_id || '*';
      } else if (code === 'DAEMON_DRAINING') {
        forceHealthProbe = true;
      } else if (code === 'DAEMON_INSTANCE_CHANGED') {
        beginRolloverWindow(current?.instance_id || '', ENGINE_PACKAGE_VERSION, 25000);
      }
      retry = 0;
      refresh();
      return waitForReady({ timeoutMs: opts.timeoutMs || 25000, signal: opts.signal });
    }

    async function refresh() {
      if (probe || closed) return probe;
      clearTimeout(timer);
      const generation = state.bridgeGeneration;
      probe = (async () => {
        const addr = getValidatedBridgeBase();
        if (lastAddress !== addr || lastGeneration !== generation) {
          current = null;
          lastInstance = '';
          drainingInstance = '';
          lastGeneration = generation;
          localDeferredUpgrade = null;
          stopStuckWatchdog();
          finishRolloverWindow(lastAddress);
        }
        lastAddress = addr;
        const rolloverActive = isRolloverActive();
        const forcedHealth = forceHealthProbe;
        forceHealthProbe = false;
        const first =
          forcedHealth ||
          !current ||
          phase === 'INCOMPATIBLE' ||
          phase === 'DRAINING' ||
          phase === 'UPDATING' ||
          rolloverActive ||
          Boolean(localDeferredUpgrade) ||
          Boolean(state.enginePendingUpdate);
        let d;
        if (first) {
          if (!state.engineBlockReason && !rolloverActive && phase !== 'READY' && phase !== 'BUSY') {
            AppStore.patchEngine({ engineBlockReason: '正在检查引擎版本，请稍后重试。' }, { silent: true });
          }
          try {
            d = await bridgeRequest('/health', 'GET', null, { timeoutMs: 5000 });
          } catch (primaryErr) {
            if (generation !== state.bridgeGeneration) return;
            const pInfo = typeof normalizeError === 'function' ? normalizeError(primaryErr, '引擎连接异常') : null;
            const pRaw = String((primaryErr && primaryErr.message) || primaryErr || '');
            const nonFallbackable =
              ['TIMEOUT', 'CANCELLED', 'ENGINE_BUSY'].includes(pInfo?.code) ||
              primaryErr?.httpStatus >= 500 ||
              pInfo?.code === 'PERMISSION_DENIED' ||
              pInfo?.code === 'ORIGIN_FORBIDDEN' ||
              (!primaryErr?.httpStatus && /permission|权限/i.test(pRaw)) ||
              /端口已被/.test(pRaw);
            const fallbacks = !nonFallbackable && typeof buildLoopbackFallbackOrigins === 'function'
              ? buildLoopbackFallbackOrigins(addr)
              : [];
            let recovered = null;
            let recoveredOrigin = null;
            for (const candidate of fallbacks) {
              if (generation !== state.bridgeGeneration) return;
              try {
                const candResp = await bridgeRequest('/health', 'GET', null, { timeoutMs: 3000, baseUrl: candidate });
                if (candResp && candResp.ok && candResp.service === 'eprjphys-daemon') {
                  recovered = candResp;
                  recoveredOrigin = candidate;
                  break;
                }
              } catch (_candErr) {
                // Try next loopback candidate
              }
            }
            if (!recovered) throw primaryErr;
            if (typeof adoptLoopbackOrigin === 'function') adoptLoopbackOrigin(recoveredOrigin);
            lastAddress = recoveredOrigin;
            d = recovered;
          }
        } else {
          d = current;
        }
        if (generation !== state.bridgeGeneration) return;
        // 0.4.0 used a different health service name. Confirm the daemon via /status.
        if (d?.service === 'eprjphys' && d.instance_id) {
          const legacy = await bridgeRequest('/status', 'GET', null, { timeoutMs: 4000 });
          if (generation !== state.bridgeGeneration) return;
          if (legacy.instance_id !== d.instance_id) throw Error('引擎已切换，请重新连接。');
          d = legacy;
        }
        if (!d.ok || d.service !== 'eprjphys-daemon') throw Error('端口已被其他服务占用，未连接。');

        const isDraining = Boolean(d.draining || d.lifecycle_state === 'DRAINING');
        if (!isDraining) drainingInstance = '';
        if (rolloverOldInstanceId && d.instance_id === rolloverOldInstanceId) {
          if (rolloverActive) {
            AppStore.patchEngine({ engineBlockReason: '' });
            render('UPDATING');
            schedule(400);
            return;
          }
          // Do not start another wait window for the same stalled switch.
          finishRolloverWindow(lastAddress);
          setPendingUpdateState(null);
        }

        if (d.protocol_version !== 1 || !d.instance_id) {
          const epLocal = typeof classifyEngineEndpoint === 'function' ? classifyEngineEndpoint(lastAddress) : null;
          if (epLocal?.isLoopback && !epLocal.isHttps && hasBootstrapper && hasEda() && eda.sys_Window?.open && !rolloverActive) {
            beginRolloverWindow(d.instance_id || 'legacy-proto', ENGINE_PACKAGE_VERSION);
            eda.sys_Window.open('eprjphys://deploy', '_blank');
            schedule(600);
            return;
          }
          current = null;
          AppStore.patchEngine({ engineBlockReason: '当前引擎与插件协议不匹配，请更新计算引擎。' });
          render('INCOMPATIBLE', state.engineBlockReason);
          schedule(3000);
          return;
        }

        if (isDraining) {
          showDraining(d);
          return;
        }

        const switchingTriggered = await evaluateAndHandleAutoUpgrade(d, lastAddress, generation);
        if (generation !== state.bridgeGeneration) return;
        if (switchingTriggered) {
          schedule(450);
          return;
        }

        const mismatch = typeof engineVersionMismatch === 'function' && engineVersionMismatch(d.version);
        if (mismatch) {
          const release = current?.instance_id !== d.instance_id &&
            typeof isLoopbackEndpointUrl === 'function' && isLoopbackEndpointUrl(lastAddress);
          current = d;
          const nextDisplayVer = typeof formatRunningEngineVersion === 'function'
            ? formatRunningEngineVersion(d)
            : (d.version || '');
          AppStore.patchEngine({
            engineVersion: d.version || '',
            engineDisplayVersion: nextDisplayVer,
            engineBlockReason:
              '当前引擎版本较低（' + (nextDisplayVer ? 'v' + nextDisplayVer : '未知') +
              '），需要 v' + MIN_ENGINE_VERSION + ' 或更高版本。',
          });
          render('INCOMPATIBLE', state.engineBlockReason);
          if (release) {
            bridgeRequest('/api/v1/lifecycle/release', 'POST', { kind: 'eda' }, { timeoutMs: 3000 })
              .catch(() => {});
          }
          schedule(2500);
          return;
        }

        const wasDisconnectedOrUpdating = !state.connected || phase === 'UPDATING' || phase === 'DRAINING';
        const snap = await bridgeRequest(
          '/api/v1/lifecycle/' + ((!lastInstance || lastInstance !== d.instance_id || wasDisconnectedOrUpdating) ? 'register' : 'heartbeat'),
          'POST',
          { kind: 'eda' },
          { timeoutMs: 5000 },
        );
        if (generation !== state.bridgeGeneration) return;
        if (snap.instance_id !== d.instance_id) {
          current = null;
          AppStore.patchEngine({ engineBlockReason: '' });
          render('UPDATING');
          schedule(150);
          return;
        }
        const switched = lastInstance && lastInstance !== snap.instance_id;
        if (switched) {
          // Keep the last token for offline recovery. A fresh engine will
          // report BOARD_TOKEN_NOT_FOUND and requests can replay the sealed upload.
          if (!state.lastUpload?.sealed || state.lastUpload.origin !== addr) AppStore.patchBoard({ boardToken: null });
          if (typeof invalidateSignoff === 'function') invalidateSignoff();
          state.analysisCache.clear();
          AppStore.patchAnalysis({ analysis: null });
        }
        if (rolloverActive && (!rolloverOldInstanceId || snap.instance_id !== rolloverOldInstanceId)) {
          finishRolloverWindow(lastAddress);
          if (forceAbiRecoveryInstanceId) forceAbiRecoveryInstanceId = '';
          localDeferredUpgrade = null;
          stopStuckWatchdog();
          if (!snap.pending_update && snap.update_state !== 'DEFERRED') {
            setPendingUpdateState(null);
          }
        }
        current = Object.assign({}, d, snap);
        lastInstance = snap.instance_id;
        retry = 0;
        if (
          snap &&
          typeof snap.ota_catalog_revision === 'string' &&
          snap.ota_catalog_revision.trim() &&
          typeof EpOtaCatalogs !== 'undefined' &&
          EpOtaCatalogs &&
          typeof EpOtaCatalogs.notifyHealthRevision === 'function'
        ) {
          EpOtaCatalogs.notifyHealthRevision(snap.ota_catalog_revision.trim());
        }
        try {
          localStorage.setItem('eprjphys.wasManaged', String(current.ownership === 'managed'));
        } catch (_) {}
        if (snap.lifecycle_state === 'DRAINING' || snap.draining) {
          showDraining(current);
          return;
        } else {
          AppStore.patchEngine({
            engineBlockReason: '',
            thermalUnavailableReason: typeof engineVersionMismatch === 'function' &&
              engineVersionMismatch(current.version, MIN_THERMAL_VERSION)
              ? '板卡发热仿真需要引擎 v' + MIN_THERMAL_VERSION + ' 或更高版本。其他分析可继续使用。' : '',
            engineInstanceId: current.instance_binding ? current.instance_id : '',
          });
          render(snap.jobs.running ? 'BUSY' : 'READY');
          resolveReadyWaiters(true);
          if (typeof syncTaskOta === 'function') {
            syncTaskOta(current).catch((err) => showErrorBanner(err, '任务模块更新失败'));
          }
          if (wasDisconnectedOrUpdating || switched) {
            $('engineSetup').open = false;
            text('engineHint', '');
            onEngineReady(current);
          }
        }
        const hasPendingUpdate = Boolean(localDeferredUpgrade || state.enginePendingUpdate);
        const activeSolve = Boolean(
          snap.jobs.running ||
          isClientBusy()
        );
        // Back off lifecycle heartbeats during active solves (>= 5000 ms) instead of accelerating them.
        const nextDelay = activeSolve
          ? BUSY_HEARTBEAT_MS
          : (hasPendingUpdate ? 2000 : (phase === 'DRAINING' ? 2500 : (drawer && drawer.open ? 4000 : 15000)));
        schedule(nextDelay);
      })()
        .catch((err) => {
          if (generation !== state.bridgeGeneration) return;
          if (isRolloverActive()) {
            // Transient connection refused while the old daemon exits and the replacement binds.
            current = null;
            AppStore.patchEngine({ engineBlockReason: '' });
            render('UPDATING');
            schedule(450);
            return;
          }
          const info = typeof normalizeError === 'function' ? normalizeError(err, '引擎连接异常') : null;
          const transient = ['TIMEOUT', 'CANCELLED', 'ENGINE_BUSY'].includes(info?.code) ||
            ['TimeoutError', 'AbortError'].includes(err?.name) || err?.httpStatus >= 500 ||
            (info?.code === 'TRANSPORT_ERROR' && current && retry < 2);
          if (transient) {
            // Heartbeat latency during a solve does not invalidate the daemon or its board token.
            if (info?.code === 'TRANSPORT_ERROR') retry += 1;
            if (!current || !state.connected) {
              AppStore.patchEngine({ engineBlockReason: info?.message || '引擎暂未响应，正在重试。' });
              render('PROBING', state.engineBlockReason);
            }
            forceHealthProbe = true;
            schedule(3000);
            return;
          }
          finishRolloverWindow(lastAddress);
          resolveReadyWaiters(false, err);
          const wasOnline = !!current;
          current = null;
          AppStore.patchEngine({ engineBlockReason: '引擎未连接，请启动服务或检查引擎地址。' });
          const rawReason = typeof truncateErrorText === 'function'
            ? truncateErrorText((err && err.message) || err, 400)
            : String((err && err.message) || err).slice(0, 400);
          const permission = info?.code === 'PERMISSION_DENIED' || (!err?.httpStatus && info?.code !== 'ORIGIN_FORBIDDEN' && /permission|权限/i.test(rawReason));
          if (permission || info?.code === 'ORIGIN_FORBIDDEN' || /端口已被/.test(rawReason)) {
            AppStore.patchEngine({ engineBlockReason: permission ? EDA_PERMISSION_HINT : (info && info.message) || rawReason });
            render(
              permission ? 'PERMISSION_REQUIRED' : 'FAILED',
              state.engineBlockReason,
            );
          } else {
            let managed = false;
            try {
              managed = localStorage.getItem('eprjphys.wasManaged') === 'true';
            } catch (_) {}
            if (
              hasBootstrapper &&
              managed &&
              lastAddress === DEFAULT_BRIDGE_URL &&
              !wakeTried &&
              hasEda() &&
              phase !== 'DRAINING'
            ) {
              wakeTried = true;
              try {
                launch('start');
                return;
              } catch (_) {}
            }
            render(
              wasOnline ? 'RECOVERING' : 'UNAVAILABLE',
              wasOnline
                ? '连接中断，正在尝试恢复。请勿重复提交写操作。'
                : '请启动服务，或在下方检查引擎地址。',
            );
            if (retry < later.length) schedule(later[retry++]);
          }
          text('engineTechnical', '连接失败，请检查引擎是否已启动及连接地址是否正确。\n错误信息：' + ((info && info.detail) || rawReason));
          if (!drawer.open) $('engineSetup').open = true;
        })
        .finally(() => {
          probe = null;
          if (generation !== state.bridgeGeneration) schedule(0);
        });
      return probe;
    }
    function retryNow() {
      retry = 0;
      forceHealthProbe = true;
      if (probe && lastGeneration !== state.bridgeGeneration) return probe.then(refresh);
      return refresh();
    }
    function init() {
      syncSetup();
      const pill = $('connPill');
      if (pill) {
        if (pill.tagName !== 'BUTTON') {
          pill.tabIndex = 0;
          pill.setAttribute('role', 'button');
        }
        pill.onclick = () => { void open(); };
        pill.onkeydown = (e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            open();
          }
        };
      }
      if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
        EDS.DialogFocus.configure(drawer, 'engineClose', 'connPill', closeDrawer, { visibility: 'class' });
      } else {
        drawer.addEventListener('cancel', (ev) => {
          ev.preventDefault();
          if (isBackdropOpen('edsConfirmBackdrop') && typeof closeSettingsConfirmModal === 'function') {
            closeSettingsConfirmModal(false);
            return;
          }
          closeDrawer();
        });
      }
      drawer.addEventListener('click', (ev) => {
        if (ev.target === drawer) closeDrawer();
      });
      const engineTabsEl = drawer.querySelector('.engineTabs[role="tablist"]');
      if (engineTabsEl && typeof EDS !== 'undefined' && EDS && typeof EDS.attachTablist === 'function') {
        engineTabsCtrl = EDS.attachTablist(engineTabsEl, {
          onSelect: (tabEl) => setActiveTab(tabEl.getAttribute('data-engine-tab') || 'setup'),
        });
      }
      for (const [tabId, tabName] of /** @type {const} */ ([
        ['engineTabSetup', 'setup'],
        ['engineTabAdvanced', 'advanced'],
      ])) {
        const el = $(tabId);
        if (el) {
          el.addEventListener('click', () => setActiveTab(tabName));
        }
      }
      if ($('engineBtnCheck')) {
        $('engineBtnCheck').addEventListener('click', () => {
          Promise.resolve().then(handleEngineEndpointCheck).catch(failure);
        });
      }
      if ($('engineBtnApplyUrl')) {
        $('engineBtnApplyUrl').addEventListener('click', () => {
          Promise.resolve().then(handleEngineEndpointApply).catch(failure);
        });
      }
      if ($('engineBridgeUrl')) {
        $('engineBridgeUrl').addEventListener('input', () => {
          if (typeof resetBridgeEndpointCheck === 'function') {
            resetBridgeEndpointCheck('engine', { buttonId: 'engineBtnCheck', statusId: 'engineBridgeCheckStatus' });
          } else {
            setEngineEndpointStatus('', '');
          }
          if (typeof syncDaemonLogHint === 'function') {
            syncDaemonLogHint($('engineBridgeUrl').value);
          }
        });
        $('engineBridgeUrl').addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter') {
            ev.preventDefault();
            Promise.resolve().then(handleEngineEndpointCheck).catch(failure);
          }
        });
      }
      const closeDrawerIfOpen = () => {
        if (drawer && (drawer.open || drawer.hasAttribute('open'))) closeDrawer();
      };
      for (const closeBtnId of ['engineClose', 'engineLater']) {
        const closeBtn = $(closeBtnId);
        if (closeBtn) {
          closeBtn.addEventListener('click', (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
            closeDrawer();
          });
        }
      }
      for (const triggerId of ['btnOpenSettings', 'ctxProjectBtn', 'btnRailRules', 'perfModeStatusPill']) {
        const triggerEl = $(triggerId);
        if (triggerEl) triggerEl.addEventListener('click', closeDrawerIfOpen, true);
      }
      if (typeof MutationObserver === 'function') {
        const backdropObserver = new MutationObserver((records) => {
          for (const rec of records) {
            const backdrop = /** @type {Element} */ (rec.target);
            if (backdrop?.classList?.contains('open')) {
              closeDrawerIfOpen();
              break;
            }
          }
        });
        for (const backdropId of ['edsConnectBackdrop', 'edsSettingsBackdrop', 'rulesModalBackdrop']) {
          const bd = $(backdropId);
          if (bd) backdropObserver.observe(bd, { attributes: true, attributeFilter: ['class'] });
        }
      }
      for (const [id, fn] of Object.entries({
        CopyUv: () => copySetup('uv', '已复制 uv 安装命令，安装后请重开终端。'),
        DownloadWheel: downloadBundledWheel,
        CopyWheel: () => copySetup('install', '已复制引擎安装命令。'),
        CopyPip: () => copySetup('pip', '已复制 pip 安装命令，需要本机 Python 3.11+。'),
        CopyCommand: () => copySetup('start', '已复制启动命令。'),
        DownloadSkills: downloadBundledSkills,
        CopyAgent: () => copySetup('prompt', '已复制安装说明，可粘贴到 AI 对话中。', 'engineAgentHint'),
        CopyConfig: () => copySetup('config', '已复制 JSON 配置生成命令，请在终端运行。', 'engineAgentHint'),
        CopyCodex: () => copySetup('codex', '已复制 Codex 配置生成命令，请在终端运行。', 'engineAgentHint'),
        Wake: () => launch('start'),
        Retry: retryNow,
        Restart: () => stopEngine(true),
        Stop: () => stopEngine(false),
        JobsRefresh: () => fetchAndRenderJobs(),
        CopyDiagnostics: copyEngineDiagnostics,
        ExportDiagnostics: exportEngineDiagnostics,
        ReportIssue: reportEngineIssue,
        Install: () => install(false),
        Offline: () => install(true),
        Repair: () => launch('repair'),
        Check: () => launch('deploy'),
        Apply: () => launch('deploy'),
      })) {
        const btn = $('engine' + id);
        if (btn) btn.onclick = () => Promise.resolve().then(fn).catch(failure);
      }
      $('engineRepair').hidden = !hasBootstrapper || !hasEda() || !eda.sys_Window?.open;
      readPackage().then((info) => {
        hasBootstrapper = Boolean(info);
        if (info?.dev && !info.offline) {
          text('enginePackage', 'Windows x64 · ' + info.version + ' · 测试版，请选择配套的 .epengine 离线包。');
        }
      }).catch(failure).finally(() => {
        for (const id of ['engineInstallGuide', 'engineInstall', 'engineOffline']) {
          $(id).hidden = !hasBootstrapper;
        }
        $('engineUpdates').hidden = !hasBootstrapper || !engineSetupCommands(getValidatedBridgeBase());
        for (const id of ['engineWheelGuide', 'engineCopyWheel', 'engineCopyCommand', 'engineCopyUv', 'engineCopyPip']) {
          $(id).hidden = hasBootstrapper;
        }
        $('engineRepair').hidden = !hasBootstrapper || !hasEda() || !eda.sys_Window?.open;
        const ready = phase === 'READY' || phase === 'BUSY';
        $('engineWake').hidden =
          !engineSetupCommands(getValidatedBridgeBase()) || !hasBootstrapper || !hasEda() ||
          !eda.sys_Window?.open || ready || phase === 'DRAINING';
        if (!hasBootstrapper) {
          text('enginePackage', 'Python 3.11+ · EprjPhys 引擎 ' + ENGINE_PACKAGE_VERSION);
        }
        readBundledManifest().then(({ wheel: wInfo, skills: sInfo }) => {
          if (!hasBootstrapper && wInfo) {
            const dlBtn = $('engineDownloadWheel');
            const mb = wInfo.size_bytes > 0 ? (wInfo.size_bytes / 1048576).toFixed(1) + ' MB' : '.whl';
            if (dlBtn) {
              dlBtn.textContent = '下载内置引擎包 (' + mb + ')';
              dlBtn.hidden = false;
            }
            const copyBtn = $('engineCopyWheel');
            if (copyBtn) copyBtn.classList.remove('btn-primary');
            text('enginePackage', '内置引擎包 (' + mb + ') · EprjPhys ' + wInfo.version);
            syncSetup(true);
          }
          if (sInfo) {
            const skBtn = $('engineDownloadSkills');
            const kb = sInfo.size_bytes > 0 ? Math.max(1, Math.round(sInfo.size_bytes / 1024)) + ' KB' : '.zip';
            if (skBtn) {
              skBtn.textContent = '下载内置 Skill 与 MCP 包 (' + kb + ')';
              skBtn.hidden = false;
            }
            const copyAgBtn = $('engineCopyAgent');
            if (copyAgBtn) copyAgBtn.classList.remove('btn-primary');
          }
          if (typeof refreshPhysicsCanvasGuide === 'function') refreshPhysicsCanvasGuide();
        }).catch(() => {});
        if (typeof refreshPhysicsCanvasGuide === 'function') refreshPhysicsCanvasGuide();
      });
      window.addEventListener('pagehide', () => {
        closed = true;
        clearTimeout(timer);
        clearTimeout(idleTriggerTimer);
        stopStuckWatchdog();
        finishRolloverWindow(lastAddress);
        resolveReadyWaiters(false, new Error('页面已关闭'));
        StatusDotField.dispose();
        if (current) bridgeRequest('/api/v1/lifecycle/release', 'POST', { kind: 'eda' }).catch(() => {});
      });
      render('PROBING');
      refresh();
    }
    function _setStuckTimeoutMsForTest(ms) {
      stuckTimeoutOverrideMs = Math.max(0, Number(ms) || 0);
    }
    return {
      init,
      retryNow,
      open,
      getReadinessSnapshot,
      observeTask,
      trackRequest,
      syncComputeHud,
      notifyTaskIdle,
      isSwitching,
      waitForReady,
      recoverAndWaitForReady,
      registerJobRetry,
      renderJobsList,
      _setStuckTimeoutMsForTest,
      get phase() {
        return phase;
      },
    };
  })();
