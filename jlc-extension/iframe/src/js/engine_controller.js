  // Loaded only inside the workbench, never on EDA activation.
  const EngineController = (() => {
    const drawer = $('engineDrawer');
    const labels = {
      PROBING: '正在检测计算环境',
      PERMISSION_REQUIRED: '请开启外部交互权限',
      UNAVAILABLE: '求解器引擎未连接',
      NOT_INSTALLED: '尚未安装',
      DOWNLOADING: '正在获取引擎',
      INSTALLING: '请完成部署',
      STARTING: '正在启动',
      READY: '求解器引擎就绪',
      BUSY: '正在计算',
      DRAINING: '正在等待任务完成',
      RECOVERING: '正在恢复连接',
      INCOMPATIBLE: '需要匹配版本',
      FAILED: '引擎连接失败',
    };
    let phase = 'PROBING',
      current = null,
      probe = null,
      timer = 0,
      retry = 0,
      wakeTried = false;
    let lastAddress = '';
    let lastGeneration;
    let lastInstance = '',
      closed = false,
      bundle = null,
      wheelBundle = null,
      skillsBundle = null,
      bundleManifestLoaded = false;
    // A cold daemon start can take up to 45 seconds after the old listener exits.
    const later = [400, 900, 1800, 3500, 7000, 8000, 10000, 10000, 10000];
    function text(id, value) {
      $(id).textContent = value;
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
        ? '点击下方「下载内置引擎包」保存到本地文件夹，在该目录打开 PowerShell 执行安装命令。'
        : (EXT_IS_DEV_BUILD
            ? '请先在配套 Wheel 所在文件夹打开 PowerShell，再执行安装命令。'
            : '安装与扩展版本一致的后端引擎。'));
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
    let activityTimer = null;
    const StatusDotField = (() => {
      const GAP = 6;
      const MIN_FRAME_MS = 50; // <= 20 fps cap to spare EasyEDA's shared main thread
      let active = false,
        known = false,
        doneFade = false,
        frac = 0,
        shown = 0,
        rafId = 0,
        doneTimer = 0,
        frame = 0,
        lastPaintMs = -Infinity;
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
      const task = { label, performanceMode, started: Date.now() };
      requests.add(task);
      if (!activityTimer) activityTimer = setInterval(() => syncComputeHud(), 1000);
      observeTask();
      return () => {
        requests.delete(task);
        if (!requests.size) {
          clearInterval(activityTimer);
          activityTimer = null;
        }
        syncComputeHud();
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
          pill.textContent = '处理中';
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
        ...pending.map(t => t.label + ' · 已用 ' + Math.floor((Date.now() - t.started) / 1000) + 's')];
      const items = Array.isArray(j.items) ? j.items : [];
      const counts = j.running || j.queued
        ? (j.running || 0) + ' 运行 / ' + (j.queued || 0) + ' 等待'
        : local.length > 1 ? local.length + ' 项处理中' : '';
      const title = local.at(-1) || progressive?.text || items[0]?.label || '正在计算…';
      const label = [perfActive && '性能模式', counts, title].filter(Boolean).join(' · ');
      hud.title = [...local, ...items.map(item => (item.position ? '排队 ' + item.position : '运行中') +
        ' · ' + item.label + ' · ' + item.elapsed_s + 's')].join('\n');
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
      try {
        const res = await bridgeRequest('/api/v1/jobs/list', 'GET', null, { timeoutMs: 3000 });
        if (res && typeof res === 'object') {
          const items = Array.isArray(res.jobs) ? res.jobs : (Array.isArray(res.items) ? res.items : []);
          const recent = Array.isArray(res.recent) ? res.recent : [];
          renderJobsList(items, recent);
        }
      } catch (_e) {
        // Fallback to heartbeat snapshot already rendered
      }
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
      const combined = (Array.isArray(activeItems) ? activeItems : []).concat(
        (Array.isArray(recentItems) ? recentItems : []).slice(0, 4)
      );
      for (const item of combined) {
        if (!item || typeof item !== 'object') continue;
        const row = document.createElement('div');
        row.className = 'engineJob';
        const stKey = String(item.state || item.status || '').toUpperCase();
        const elapsed = item.elapsed_s != null ? (' · ' + item.elapsed_s + ' 秒') : '';
        row.textContent =
          (item.label || item.kind || item.id || '任务') +
          ' · ' +
          (item.position ? '排队 ' + item.position : statusMap[stKey] || stKey || '未知') +
          elapsed;
        const canCancel = (stKey === 'RUNNING' || stKey === 'QUEUED' || item.position) && item.lane !== 'write';
        if (canCancel || (item.mine && item.lane !== 'write')) {
          const button = document.createElement('button');
          button.className = 'btn btn-xs';
          button.type = 'button';
          button.textContent = '取消任务';
          button.onclick = () =>
            bridgeRequest('/api/v1/jobs/cancel', 'POST', { id: item.id, job_id: item.id })
              .then(() => { fetchAndRenderJobs(); return refresh(); })
              .catch(failure);
          row.append(button);
        }
        jobs.append(row);
      }
      if (!jobs.childElementCount) jobs.textContent = '暂无运行中的任务';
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
          ? '引擎仍有任务或待确认的操作。请在下方取消卡住的计算，等待写入结束后重试。'
          : '未能确认引擎停止。请检查连接或在终端执行 ' + manual);
        return;
      }
      if (generation !== state.bridgeGeneration || current?.instance_id !== instance) return;
      clearTimeout(timer);
      wakeTried = true;
      current = null;
      state.engineBlockReason = '引擎正在停止，请稍后重试。';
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
          state.engineBlockReason = '本地引擎已停止，请重新启动。';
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

    function closeOverlayBackdrops() {
      if (isBackdropOpen('edsConnectBackdrop')) {
        if (typeof closeConnectDrawer === 'function') {
          closeConnectDrawer();
        } else {
          $('edsConnectBackdrop').classList.remove('open');
        }
      }
      if (isBackdropOpen('rulesModalBackdrop')) {
        if (typeof closeDesignRulesModal === 'function') {
          closeDesignRulesModal();
        } else {
          $('rulesModalBackdrop').classList.remove('open');
        }
      }
    }

    function closeDrawer() {
      if (!drawer) return;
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

    function open() {
      closeOverlayBackdrops();
      if (setupOrigin) syncSetup();
      if (current && !probe) schedule(150);
      if (drawer) {
        if (!drawer.open) {
          if (typeof drawer.showModal === 'function') drawer.showModal();
          else drawer.setAttribute('open', '');
        }
      }
      if (current) {
        fetchAndRenderJobs();
        bridgeRequest('/status', 'GET', null, { timeoutMs: 4000 })
          .then((d) => {
            text(
              'engineTechnical',
              getValidatedBridgeBase() +
                ' · PID ' +
                d.pid +
                ' · ' +
                d.instance_id +
                ' · ' +
                d.ownership +
                ' · ' + daemonLogHint(getValidatedBridgeBase()),
            );
          })
          .catch(() => {});
      }
    }
    function render(next, msg = '') {
      phase = next;
      const d = current || {},
        j = d.jobs || {},
        c = d.clients || {};
      const ready = phase === 'READY' || phase === 'BUSY';
      const isBusy = phase === 'BUSY' || phase === 'PROBING' || phase === 'STARTING';
      const update = d.update_state === 'UPDATE_READY';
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
        (isRemote && epInfo ? ' (' + epInfo.origin + (isPlainHttpRemote ? '，未加密明文 HTTP' : '') + ')' : '') +
        (ready ? ' · v' + d.version + ' · ' + (j.running || 0) + ' 运行 / ' + (j.queued || 0) + ' 等待' : '') +
        (update ? ' · 可更新' : d.update_state === 'DOWNLOADING' ? ' · 正在下载' : '') +
        ' · 点击查看引擎详情';
      const mismatch = phase === 'INCOMPATIBLE';
      const conciseLabel = mismatch ? '版本不匹配' : phase === 'READY'
        ? (isRemote
            ? (isPlainHttpRemote ? '远程(明文)' : '远程就绪')
            : (update ? '就绪 · 可更新' : '就绪'))
        : phase === 'BUSY'
          ? ((isRemote ? '远程计算中' : '计算中') + ((j.running || 0) > 0 ? ' · ' + j.running : ''))
          : phase === 'PROBING'
            ? '检测中'
            : phase === 'STARTING'
              ? '启动中'
              : labels[phase];
      if (state.connected !== ready) setConnStatus(ready, conciseLabel, d);
      else if (ready && typeof updateServerCacheInfo === 'function') updateServerCacheInfo(d);
      const pillEl = $('connPill');
      if (pillEl) {
        if (pillEl.dataset) delete pillEl.dataset.restLabel;
        const showPillBars = phase === 'PROBING' || phase === 'STARTING';
        pillEl.classList.toggle('is-busy', isBusy);
        pillEl.classList.toggle('warn', mismatch || (ready && isRemote));
        pillEl.classList.toggle('ok', ready && !isRemote && !mismatch);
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
      text(
        'engineMessage',
        (msg ||
          (ready
            ? (isRemote && epInfo
                ? '注意：当前已连接远程求解器（' + epInfo.origin + '），PCB 工程数据将发送至该外部地址处理。' +
                    (isPlainHttpRemote ? '当前为未加密明文 HTTP 连接，存在窃听与篡改风险。' : '')
                : '')
            : '需要计算的操作暂不可用，已有结果可能过期。')),
      );
      text(
        'engineStats',
        current
          ? 'v' +
              d.version +
              ' · ' +
              d.uptime_s +
              ' 秒 · 面板 ' +
              (c.eda || 0) +
              ' · MCP ' +
              (c.mcp || 0) +
              ' · CLI ' +
              (c.cli || 0) +
              ' · ' +
              (d.ownership === 'manual' ? '手动启动' : '按需托管')
          : '',
      );
      const canBootstrap = !isRemote && !epInfo?.isHttps && hasBootstrapper;
      $('engineWake').hidden =
        !canBootstrap || !hasEda() || !eda.sys_Window?.open || ready || phase === 'DRAINING';
      $('engineRepair').hidden = !hasBootstrapper || !hasEda() || !eda.sys_Window?.open;
      $('engineApply').hidden = isRemote || epInfo?.isHttps || !update || phase === 'DRAINING';
      const canStop = epInfo?.isLoopback && !epInfo.isHttps && d.instance_id && d.protocol_version === 1;
      if ($('engineRestart')) $('engineRestart').hidden = !canStop;
      if ($('engineStop')) $('engineStop').hidden = !canStop;
      renderJobsList(j.items || [], j.recent || []);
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
      if (typeof fetch === 'function') {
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
      const meta = JSON.parse(await metaBlob.text());
      bundleManifestLoaded = true;
      if (
        meta &&
        typeof meta.filename === 'string' &&
        /^eprjphys-[0-9A-Za-z._+-]+\.whl$/.test(meta.filename) &&
        typeof meta.sha256 === 'string' &&
        /^[0-9a-f]{64}$/i.test(meta.sha256)
      ) {
        wheelBundle = {
          filename: meta.filename,
          version: String(meta.version || EXTENSION_BASE_VERSION),
          sha256: meta.sha256.toLowerCase(),
          size_bytes: Number(meta.size_bytes) || 0,
        };
      }
      const sm = meta && meta.skills_mcp;
      if (
        sm &&
        typeof sm.filename === 'string' &&
        /^eprjphys-skills-mcp-[0-9A-Za-z._+-]+\.zip$/.test(sm.filename) &&
        typeof sm.sha256 === 'string' &&
        /^[0-9a-f]{64}$/i.test(sm.sha256)
      ) {
        skillsBundle = {
          filename: sm.filename,
          version: String(meta.version || EXTENSION_BASE_VERSION),
          sha256: sm.sha256.toLowerCase(),
          size_bytes: Number(sm.size_bytes) || 0,
        };
      }
      return { wheel: wheelBundle, skills: skillsBundle };
    }
    async function exportVerifiedBundleItem(info, hintTarget, successSuffix) {
      const assetFile = await readBundledExtensionAsset('bundle/' + info.filename);
      if (!assetFile || typeof assetFile.arrayBuffer !== 'function') {
        throw Error('无法读取内置资源文件 bundle/' + info.filename);
      }
      const buf = await assetFile.arrayBuffer();
      if (window.crypto?.subtle) {
        const digest = await crypto.subtle.digest('SHA-256', buf);
        const hash = Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
        if (hash !== info.sha256) {
          throw Error('内置包完整性校验失败，已中止保存。');
        }
      }
      if (hasEda() && typeof eda.sys_FileSystem?.saveFile === 'function') {
        const outBlob = assetFile instanceof Blob ? assetFile : new Blob([buf], { type: 'application/octet-stream' });
        await eda.sys_FileSystem.saveFile(outBlob, info.filename);
      } else {
        const blob = new Blob([buf], { type: 'application/octet-stream' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = info.filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 5000);
      }
      text(hintTarget, '已保存 ' + info.filename + '（完整性校验通过）。' + successSuffix);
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
    async function refresh() {
      if (probe || closed) return probe;
      clearTimeout(timer);
      const generation = state.bridgeGeneration;
      probe = (async () => {
        const addr = getValidatedBridgeBase();
        if (lastAddress !== addr || lastGeneration !== generation) {
          current = null;
          lastInstance = '';
          lastGeneration = generation;
        }
        lastAddress = addr;
        const first = !current || phase === 'INCOMPATIBLE' || phase === 'DRAINING';
        let d;
        if (first) {
          if (!state.engineBlockReason) state.engineBlockReason = '正在检查引擎版本，请稍后重试。';
          try {
            d = await bridgeRequest('/health', 'GET', null, { timeoutMs: 5000 });
          } catch (primaryErr) {
            if (generation !== state.bridgeGeneration) return;
            const pInfo = typeof normalizeError === 'function' ? normalizeError(primaryErr, '引擎连接异常') : null;
            const pRaw = String((primaryErr && primaryErr.message) || primaryErr || '');
            const nonFallbackable =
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
        if (d.protocol_version !== 1 || !d.instance_id) {
          current = null;
          state.engineBlockReason = '当前引擎与插件协议不匹配，请结束旧版引擎后修复。';
          render('INCOMPATIBLE', state.engineBlockReason);
          schedule(3000);
          return;
        }
        const mismatch = typeof engineVersionMismatch === 'function' && engineVersionMismatch(d.version);
        if (mismatch || d.draining || d.lifecycle_state === 'DRAINING') {
          // Keep controls and job cancellation available, but never register or auto-load a PCB.
          const release = mismatch && current?.instance_id !== d.instance_id &&
            typeof isLoopbackEndpointUrl === 'function' && isLoopbackEndpointUrl(lastAddress);
          current = d;
          state.engineVersion = d.version || '';
          state.engineBlockReason = mismatch
            ? '扩展 ' + EXT_EFFECTIVE_VERSION + ' 与引擎 ' + d.version +
              ' 版本不匹配，已暂停新任务。请安装配套引擎并重新启动。'
            : '引擎正在等待任务结束，已暂停新任务。可取消卡住的计算后重新启动。';
          render(mismatch ? 'INCOMPATIBLE' : 'DRAINING', state.engineBlockReason);
          $('engineSetup').open = true;
          if (release) {
            bridgeRequest('/api/v1/lifecycle/release', 'POST', { kind: 'eda' }, { timeoutMs: 3000 })
              .catch(() => {});
          }
          schedule(2500);
          return;
        }
        const snap = await bridgeRequest(
          '/api/v1/lifecycle/' + (first ? 'register' : 'heartbeat'),
          'POST',
          { kind: 'eda' },
          { timeoutMs: 5000 },
        );
        if (generation !== state.bridgeGeneration) return;
        if (snap.instance_id !== d.instance_id) {
          current = null;
          state.engineBlockReason = '引擎已切换，正在重新连接。';
          render('RECOVERING', state.engineBlockReason);
          schedule(100);
          return;
        }
        const switched = lastInstance && lastInstance !== snap.instance_id;
        if (switched) {
          // Keep the last token for offline recovery. A fresh engine will
          // report BOARD_TOKEN_NOT_FOUND and analysis can replay the sealed upload.
          if (!state.lastUpload?.sealed || state.lastUpload.origin !== addr) state.boardToken = null;
          if (typeof invalidateSignoff === 'function') invalidateSignoff();
          state.analysisCache.clear();
          state.analysis = null;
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
        const drained = phase === 'DRAINING';
        if (snap.lifecycle_state === 'DRAINING') {
          state.engineBlockReason = '暂停新任务，等待计算与其他客户端释放。';
          render('DRAINING', state.engineBlockReason);
        } else {
          state.engineBlockReason = '';
          state.engineInstanceId = current.instance_binding ? current.instance_id : '';
          render(snap.jobs.running ? 'BUSY' : 'READY');
          if (typeof syncTaskOta === 'function') {
            syncTaskOta(current).catch((err) => showErrorBanner(err, '任务模块更新失败'));
          }
          if (first || drained) {
            $('engineSetup').open = false;
            text('engineHint', '');
            onEngineReady(current);
          }
        }
        const activeSolve = Boolean(
          snap.jobs.running ||
          requests.size > 0 ||
          (typeof state !== 'undefined' && state && (
            state.busy || state.activeBusyTasks > 0 || state.activePerfModeTasks > 0 ||
            state.analysisRun || state.railScanRunning
          )) ||
          (typeof ProgressiveRunner !== 'undefined' && ProgressiveRunner &&
            typeof ProgressiveRunner.getActiveHudSummary === 'function' &&
            ProgressiveRunner.getActiveHudSummary())
        );
        // Back off lifecycle heartbeats during active solves (>= 5000 ms) instead of accelerating them.
        const nextDelay = activeSolve
          ? BUSY_HEARTBEAT_MS
          : (phase === 'DRAINING' ? 2500 : (drawer && drawer.open ? 4000 : 15000));
        schedule(nextDelay);
      })()
        .catch((err) => {
          if (generation !== state.bridgeGeneration) return;
          const wasOnline = !!current;
          current = null;
          state.engineBlockReason = '求解器引擎未连接，请先启动服务或检查端口。';
          const info = typeof normalizeError === 'function' ? normalizeError(err, '引擎连接异常') : null;
          const rawReason = typeof truncateErrorText === 'function'
            ? truncateErrorText((err && err.message) || err, 400)
            : String((err && err.message) || err).slice(0, 400);
          const permission = info?.code === 'PERMISSION_DENIED' || (!err?.httpStatus && info?.code !== 'ORIGIN_FORBIDDEN' && /permission|权限/i.test(rawReason));
          if (permission || info?.code === 'ORIGIN_FORBIDDEN' || /端口已被/.test(rawReason)) {
            render(
              permission ? 'PERMISSION_REQUIRED' : 'FAILED',
              permission ? EDA_PERMISSION_HINT : (info && info.message) || rawReason,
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
                : '求解器引擎未连接，请启动服务或在设置中配置求解器引擎端口。',
            );
            if (retry < later.length) schedule(later[retry++]);
          }
          text('engineTechnical', (info && info.detail) || rawReason);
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
      if (probe && lastGeneration !== state.bridgeGeneration) return probe.then(refresh);
      return refresh();
    }
    function init() {
      syncSetup();
      const pill = $('connPill');
      pill.tabIndex = 0;
      pill.setAttribute('role', 'button');
      pill.onclick = open;
      pill.onkeydown = (e) => {
        if (e.key === 'Enter' || e.key === ' ') open();
      };
      drawer.addEventListener('cancel', (ev) => {
        ev.preventDefault();
        closeDrawer();
      });
      drawer.addEventListener('click', (ev) => {
        if (ev.target === drawer) closeDrawer();
      });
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
      for (const triggerId of ['btnOpenSettings', 'ctxProjectBtn', 'btnRailRules']) {
        const triggerEl = $(triggerId);
        if (triggerEl) triggerEl.addEventListener('click', closeDrawerIfOpen, true);
      }
      if (typeof MutationObserver === 'function') {
        const backdropObserver = new MutationObserver((records) => {
          for (const rec of records) {
            if (rec.target && rec.target.classList && rec.target.classList.contains('open')) {
              closeDrawerIfOpen();
              break;
            }
          }
        });
        for (const backdropId of ['edsConnectBackdrop', 'rulesModalBackdrop']) {
          const bd = $(backdropId);
          if (bd) backdropObserver.observe(bd, { attributes: true, attributeFilter: ['class'] });
        }
      }
      for (const [id, fn] of Object.entries({
        CopyUv: () => copySetup('uv', '已复制 uv 安装命令，安装后请重开终端。'),
        DownloadWheel: downloadBundledWheel,
        CopyWheel: () => copySetup('install', '已复制引擎安装命令。'),
        CopyPip: () => copySetup('pip', '已复制 pip 安装命令，需要本机 Python 3.12。'),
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
        Install: () => install(false),
        Offline: () => install(true),
        Repair: () => launch('repair'),
        Check: () => launch('deploy'),
        Apply: () => launch('deploy'),
      }))
        $('engine' + id).onclick = () => Promise.resolve().then(fn).catch(failure);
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
          text('enginePackage', 'Windows x64 · Python 3.12 · EprjPhys ' + EXT_EFFECTIVE_VERSION);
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
            text('enginePackage', '通用后端引擎已内置 (' + mb + ') · 一键导出本地安装 · EprjPhys ' + EXT_EFFECTIVE_VERSION);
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
        }).catch(() => {});
      });
      window.addEventListener('pagehide', () => {
        closed = true;
        clearTimeout(timer);
        StatusDotField.dispose();
        if (current) bridgeRequest('/api/v1/lifecycle/release', 'POST', { kind: 'eda' }).catch(() => {});
      });
      render('PROBING');
      refresh();
    }
    return {
      init,
      retryNow,
      open,
      observeTask,
      trackRequest,
      syncComputeHud,
      get phase() {
        return phase;
      },
    };
  })();
