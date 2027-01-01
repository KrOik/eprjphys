  // ===== Large Project Secondary Confirmation & Performance Mode Guard =====
  const PerformanceGuard = (() => {
    const LARGE_GRID_CELLS_THRESHOLD = 500000;
    const LARGE_COPPER_LAYERS_THRESHOLD = 6;
    const LARGE_PRIMITIVES_THRESHOLD = 15000;
    const LARGE_NETS_THRESHOLD = 300;
    const PERF_BUDGET_RATIO = 0.75;
    // A synchronous response may include both admission and worker execution.
    const PERF_MIN_TIMEOUT_MS = 2 * 900000 + 30000;

    const PROJECT_PREFS = 'eprjphys_perf_projects_v1';
    const MAX_PROJECTS = 32;
    let sessionPrefs = null;
    let pendingDialog = null;

    function projectKey() {
      // inspect can fall back to the transient board token. Never remember that token,
      // a filename, or an unrelated editor tab when a local file is loaded.
      const geom = state.geometryHash;
      if (geom && geom !== state.boardToken) return 'geom:' + geom;
      const doc = state.loadedDocumentUuid || state.loadedBoardIdentity?.documentUuid ||
        (state.loadedBoardIdentity === undefined && state.documentUuid);
      return doc ? 'doc:' + doc : '';
    }

    function readProjectPrefs() {
      if (sessionPrefs) return sessionPrefs;
      try {
        const ids = JSON.parse(window.localStorage.getItem(PROJECT_PREFS) || '[]');
        if (Array.isArray(ids)) return ids.filter(id => typeof id === 'string').slice(-MAX_PROJECTS);
      } catch (_) { /* Storage can be blocked in a sandboxed WebView. */ }
      return [];
    }

    function setProjectPreference(key, enabled) {
      if (!key) return;
      const ids = readProjectPrefs().filter(id => id !== key);
      if (enabled) ids.push(key);
      const recent = ids.slice(-MAX_PROJECTS);
      try {
        window.localStorage.setItem(PROJECT_PREFS, JSON.stringify(recent));
        sessionPrefs = null;
      } catch (_) {
        sessionPrefs = recent;
      }
    }

    function prefersPerformance(assessment) {
      if (state.perfModeEnabled) return true;
      const key = assessment.isLarge && projectKey();
      return Boolean(key && readProjectPrefs().includes(key));
    }

    function finitePos(val) {
      const n = Number(val);
      return Number.isFinite(n) && n > 0 ? n : null;
    }

    function finiteNonNeg(val) {
      // Missing assessment fields are not zero; allow the local count fallback.
      if (val == null || val === '') return null;
      const n = Number(val);
      return Number.isFinite(n) && n >= 0 ? n : null;
    }

    function extractSpanMm(summary, backendLarge) {
      const readPair = (obj) => {
        if (!obj) return null;
        if (Array.isArray(obj) && obj.length >= 2) {
          const x = finitePos(obj[0]);
          const y = finitePos(obj[1]);
          if (x && y) return { x, y };
        } else if (typeof obj === 'object') {
          const x = finitePos(obj.x_mm != null ? obj.x_mm : (obj.width_mm != null ? obj.width_mm : obj.x));
          const y = finitePos(obj.y_mm != null ? obj.y_mm : (obj.height_mm != null ? obj.height_mm : obj.y));
          if (x && y) return { x, y };
        }
        return null;
      };
      const fromLarge = readPair(backendLarge && backendLarge.span_mm);
      if (fromLarge) return fromLarge;
      const fromSummary = readPair(summary && (summary.span_mm || summary.board_size_mm));
      if (fromSummary) return fromSummary;
      const bbox = summary && summary.bbox_mm;
      if (Array.isArray(bbox) && bbox.length >= 4) {
        const sx = Number(bbox[2]) - Number(bbox[0]);
        const sy = Number(bbox[3]) - Number(bbox[1]);
        if (Number.isFinite(sx) && Number.isFinite(sy) && sx > 0 && sy > 0) {
          return { x: sx, y: sy };
        }
      }
      return null;
    }

    function getCurrentDxMm(dxMm) {
      const explicit = finitePos(dxMm);
      if (explicit != null) return explicit;
      const el = $('dxSelect');
      const fromUi = el ? finitePos(el.value) : null;
      return fromUi != null ? fromUi : 0.5;
    }

    function assessLargeProject(dxMm) {
      const summary = state.boardSummary && typeof state.boardSummary === 'object' ? state.boardSummary : null;
      const effectiveDx = getCurrentDxMm(dxMm);
      if (!summary) {
        return {
          isLarge: false,
          reasons: [],
          dxMm: effectiveDx,
          boardName: state.filename || '当前工程',
          copperLayers: 0,
          totalPrimitives: 0,
          nets: 0,
          estimatedGridCells: 0,
          spanMm: null,
          hostPerfProfile: null,
        };
      }

      const backendLarge = summary.large_project && typeof summary.large_project === 'object'
        ? summary.large_project
        : null;
      const counts = summary.counts && typeof summary.counts === 'object' ? summary.counts : {};

      const copperLayers =
        finitePos(backendLarge && backendLarge.copper_layers) ||
        finitePos(counts.copper_layers) ||
        finitePos(summary.copper_layer_count) ||
        (Array.isArray(summary.layers) ? summary.layers.length : 0);

      const traces = finiteNonNeg(counts.traces != null ? counts.traces : summary.traces) || 0;
      const pads = finiteNonNeg(counts.pads != null ? counts.pads : summary.pads) || 0;
      const vias = finiteNonNeg(counts.vias != null ? counts.vias : summary.vias) || 0;
      const polygons = finiteNonNeg(counts.polygons != null ? counts.polygons : summary.polygons) || 0;
      const sumPrimitives = traces + pads + vias + polygons;
      const totalPrimitives = finiteNonNeg(backendLarge && backendLarge.total_primitives) != null
        ? Math.max(finiteNonNeg(backendLarge.total_primitives), sumPrimitives)
        : sumPrimitives;

      const nets =
        finiteNonNeg(backendLarge && backendLarge.nets) ??
        finiteNonNeg(counts.nets) ??
        finiteNonNeg(summary.nets_count) ??
        finiteNonNeg(summary.nets) ??
        0;

      const spanMm = extractSpanMm(summary, backendLarge);
      let estimatedGridCells = 0;
      if (spanMm && copperLayers > 0 && effectiveDx > 0) {
        estimatedGridCells = copperLayers * Math.ceil(spanMm.x / effectiveDx) * Math.ceil(spanMm.y / effectiveDx);
      } else if (backendLarge && finitePos(backendLarge.estimated_grid_cells_0p5mm)) {
        const baseCells = Number(backendLarge.estimated_grid_cells_0p5mm);
        const scale = (0.5 / effectiveDx) * (0.5 / effectiveDx);
        estimatedGridCells = Math.round(baseCells * scale);
      }

      const reasons = [];
      if (estimatedGridCells > LARGE_GRID_CELLS_THRESHOLD) {
        reasons.push(
          '当前精度 (' + effectiveDx.toFixed(2) + ' mm) 估算网格约 ' +
          estimatedGridCells.toLocaleString('zh-CN') + ' 格（阈值 ' +
          LARGE_GRID_CELLS_THRESHOLD.toLocaleString('zh-CN') + ' 格）'
        );
      }
      if (copperLayers >= LARGE_COPPER_LAYERS_THRESHOLD) {
        reasons.push('铜层数 ' + copperLayers + ' 层（≥ ' + LARGE_COPPER_LAYERS_THRESHOLD + ' 层复杂多层板）');
      }
      if (totalPrimitives >= LARGE_PRIMITIVES_THRESHOLD) {
        reasons.push(
          '图元总数 ' + totalPrimitives.toLocaleString('zh-CN') + '（≥ ' +
          LARGE_PRIMITIVES_THRESHOLD.toLocaleString('zh-CN') + '）'
        );
      }
      if (nets >= LARGE_NETS_THRESHOLD) {
        reasons.push(
          '网络总数 ' + nets.toLocaleString('zh-CN') + '（≥ ' +
          LARGE_NETS_THRESHOLD.toLocaleString('zh-CN') + '）'
        );
      }
      const backendFlag = Boolean(backendLarge && backendLarge.is_large === true);
      if (backendFlag && reasons.length === 0) {
        const backendReasons = Array.isArray(backendLarge.reasons_zh)
          ? backendLarge.reasons_zh.map((r) => String(r || '').trim()).filter(Boolean)
          : [];
        if (backendReasons.length > 0) {
          reasons.push(...backendReasons);
        } else {
          reasons.push('工程规模超出常规求解阈值');
        }
      }

      const hostPerfProfile = summary.host_perf_profile && typeof summary.host_perf_profile === 'object'
        ? summary.host_perf_profile
        : null;

      return {
        isLarge: reasons.length > 0 || backendFlag,
        reasons,
        dxMm: effectiveDx,
        boardName: state.filename || summary.filename || '当前工程',
        copperLayers,
        totalPrimitives,
        nets,
        estimatedGridCells,
        spanMm,
        hostPerfProfile,
      };
    }

    function syncStatusPill() {
      const pill = $('perfModeStatusPill');
      if (!pill) return;
      const activeCount = Number(state.activePerfModeTasks) || 0;
      if (activeCount > 0) {
        pill.style.display = 'inline-flex';
        pill.className = 'pill eds-perf-status-pill is-perf-active';
        pill.textContent = '性能模式';
        pill.title = '当前正在以性能模式执行全量求解（' + activeCount + ' 项任务）';
        pill.disabled = true;
        pill.onclick = null;
        return;
      }
      if (state.deferredSolve) {
        const label = state.deferredSolve.taskLabel || '物理求解';
        pill.style.display = 'inline-flex';
        pill.className = 'pill eds-perf-status-pill warn is-deferred';
        pill.textContent = '已暂缓求解';
        pill.title = '已暂缓「' + label + '」· 点击重新发起求解';
        pill.disabled = false;
        pill.onclick = () => {
          const cur = state.deferredSolve;
          if (cur && typeof cur.onResume === 'function') {
            cur.onResume();
          }
        };
        return;
      }
      if (state.perfModeEnabled) {
        pill.style.display = 'inline-flex';
        pill.className = 'pill eds-perf-status-pill is-perf-active';
        pill.textContent = '性能模式';
        pill.title = '性能模式已在设置中开启 · 点击前往设置调整';
        pill.disabled = false;
        pill.onclick = () => {
          if (typeof openSettingsDrawer === 'function') {
            openSettingsDrawer();
          }
        };
        return;
      }
      if (prefersPerformance(assessLargeProject())) {
        const key = projectKey();
        pill.style.display = 'inline-flex';
        pill.className = 'pill eds-perf-status-pill is-perf-active';
        pill.textContent = '性能模式 · 已记住';
        pill.title = '点击取消此工程的性能模式偏好，下次求解时重新询问';
        pill.disabled = false;
        pill.onclick = () => {
          if (key !== projectKey()) return;
          setProjectPreference(key, false);
          syncStatusPill();
          showBanner('已取消此工程的性能模式偏好，下次求解时会重新询问。', 'info');
        };
        return;
      }
      pill.style.display = 'none';
      pill.className = 'pill eds-perf-status-pill';
      pill.textContent = '';
      pill.onclick = null;
    }

    function clearDeferred() {
      AppStore.patchUi({ deferredSolve: null }, { silent: true });
      syncStatusPill();
    }

    function formatHostProfileText(profile) {
      if (profile && typeof profile === 'object') {
        const perfThreads = finitePos(profile.perf_cpu_threads);
        const totalThreads = finitePos(profile.cpu_total_threads);
        const memMb = finitePos(profile.perf_memory_limit_mb);
        const parts = [];
        if (perfThreads && totalThreads) {
          parts.push(perfThreads + '/' + totalThreads + ' 线程');
        } else if (perfThreads) {
          parts.push(perfThreads + ' 线程');
        }
        if (memMb) {
          parts.push('约 ' + (memMb / 1024).toFixed(1) + ' GB 内存配额');
        }
        if (parts.length > 0) {
          return '开启后将调动本机 ' + parts.join('、') + ' 执行全量求解（上限 75%，为 EasyEDA 保留系统余量）。';
        }
      }
      return '开启后将调动多核与内存执行全量求解（上限 75%，为 EasyEDA 保留系统余量）。';
    }

    function computeCoarsePreviewDxMm(assessment) {
      const curDx = finitePos(assessment && assessment.dxMm) || 0.5;
      const targetCells = Math.floor(LARGE_GRID_CELLS_THRESHOLD * 0.75);
      let candidate = Math.max(curDx * 1.5, 0.5);
      const span = assessment && assessment.spanMm;
      const layers = finitePos(assessment && assessment.copperLayers) || 0;
      if (span && layers > 0) {
        const area = span.x * span.y;
        const required = Math.sqrt((layers * area) / targetCells);
        if (Number.isFinite(required) && required > candidate) {
          candidate = required;
        }
      } else if (assessment && finitePos(assessment.estimatedGridCells) && assessment.estimatedGridCells > targetCells) {
        const scale = Math.sqrt(assessment.estimatedGridCells / targetCells);
        if (Number.isFinite(scale) && scale > 1) {
          candidate = Math.max(candidate, curDx * scale);
        }
      }
      // Round up to a clean 0.1 mm step and clamp to solver max (5.0 mm).
      const stepped = Math.ceil(candidate * 10) / 10;
      const clamped = Math.min(5.0, Math.max(stepped, Math.ceil((curDx + 0.1) * 10) / 10));
      return Number(clamped.toFixed(2));
    }

    function renderDialogContent(taskLabel, assessment, coarseDxMm) {
      const descEl = $('edsPerfConfirmDesc');
      if (descEl) {
        descEl.textContent = '即将执行「' + taskLabel + '」。检测到大型工程，可选择粗网格预览、开启性能模式或暂缓本次求解。' +
          (projectKey() ? '开启性能模式后将记住此工程的选择，可点击状态栏的性能模式取消记忆。' : '');
      }
      const btnCoarse = $('btnPerfCoarsePreview');
      if (btnCoarse && finitePos(coarseDxMm)) {
        btnCoarse.textContent = '粗网格预览 (' + coarseDxMm.toFixed(1) + ' mm)';
        btnCoarse.title = '使用更粗的网格步长 (' + coarseDxMm.toFixed(2) + ' mm) 快速预览结果，不开启全量性能模式';
      }
      const gridEl = $('edsPerfMetricsGrid');
      if (gridEl) {
        const items = [
          { label: '当前板卡', val: assessment.boardName || '当前工程' },
          { label: '铜层数', val: assessment.copperLayers ? (assessment.copperLayers + ' 层') : '--' },
          { label: '图元总数', val: assessment.totalPrimitives ? assessment.totalPrimitives.toLocaleString('zh-CN') : '--' },
          { label: '网络总数', val: assessment.nets ? assessment.nets.toLocaleString('zh-CN') : '--' },
          {
            label: '估算网格 (' + assessment.dxMm.toFixed(2) + ' mm)',
            val: assessment.estimatedGridCells ? (assessment.estimatedGridCells.toLocaleString('zh-CN') + ' 格') : '--',
          },
        ];
        gridEl.innerHTML = items.map((it) => (
          '<div class="eds-perf-metric">' +
            '<div class="eds-perf-metric-label">' + escapeHtml(it.label) + '</div>' +
            '<div class="eds-perf-metric-val mono" title="' + escapeHtml(it.val) + '">' + escapeHtml(it.val) + '</div>' +
          '</div>'
        )).join('');
      }
      const reasonsEl = $('edsPerfReasonsList');
      if (reasonsEl) {
        reasonsEl.innerHTML = (assessment.reasons || []).map((r) => (
          '<li>' + escapeHtml(r) + '</li>'
        )).join('');
      }
      const hostEl = $('edsPerfHostProfileText');
      if (hostEl) {
        hostEl.textContent = formatHostProfileText(assessment.hostPerfProfile);
      }
    }

    function recordDefer(taskLabel, onResume) {
      AppStore.patchUi({
        deferredSolve: {
          taskLabel,
          onResume: typeof onResume === 'function' ? onResume : null,
          at: Date.now(),
        },
      }, { silent: true });
      syncStatusPill();
      const bannerOpts = typeof onResume === 'function'
        ? {
            actionLabel: '重新发起求解',
            onAction: () => {
              onResume();
            },
          }
        : {};
      showBanner(
        '已暂缓「' + taskLabel + '」：大型工程未启动求解，板卡视图可正常浏览；准备好后可点击右侧按钮重新发起。',
        'warn',
        bannerOpts
      );
    }

    function confirmBeforeSolve(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const taskLabel = String(o.taskLabel || '物理求解').trim() || '物理求解';
      const triggerSource = o.triggerSource === 'auto' ? 'auto' : 'manual';
      const onResume = typeof o.onResume === 'function' ? o.onResume : null;
      const assessment = assessLargeProject(o.dxMm);
      const key = projectKey();
      const boardToken = state.boardToken;
      const isCurrent = () => boardToken === state.boardToken && key === projectKey();
      if (pendingDialog && !pendingDialog.isCurrent()) pendingDialog.supersede();

      if (prefersPerformance(assessment)) {
        clearDeferred();
        return Promise.resolve({
          allowed: true,
          deferred: false,
          performanceMode: true,
          budgetRatio: PERF_BUDGET_RATIO,
          timeoutMs: PERF_MIN_TIMEOUT_MS,
          assessment,
        });
      }

      if (!assessment.isLarge) {
        return Promise.resolve({
          allowed: true,
          deferred: false,
          performanceMode: false,
          budgetRatio: null,
          timeoutMs: null,
          assessment,
        });
      }

      if (pendingDialog) {
        if (triggerSource === 'auto') {
          return Promise.resolve({
            allowed: false,
            deferred: true,
            coalesced: true,
            performanceMode: false,
            assessment,
          });
        }
        // User explicitly triggered a new solve while an existing confirmation modal was open.
        pendingDialog.supersede();
      }

      const dlg = $('edsPerfConfirmDialog');
      const btnConfirm = $('btnPerfConfirm95');
      const btnCoarse = $('btnPerfCoarsePreview');
      const btnDefer = $('btnPerfDeferSolve');
      const btnClose = $('btnPerfDialogClose');
      if (!dlg || !btnConfirm || !btnDefer) {
        return Promise.resolve({
          allowed: true,
          deferred: false,
          performanceMode: true,
          budgetRatio: PERF_BUDGET_RATIO,
          timeoutMs: PERF_MIN_TIMEOUT_MS,
          assessment,
        });
      }

      const coarseDxMm = computeCoarsePreviewDxMm(assessment);
      renderDialogContent(taskLabel, assessment, coarseDxMm);

      return new Promise((resolve) => {
        let settled = false;
        const finish = (decision) => {
          if (settled) return;
          settled = true;
          cleanup();
          pendingDialog = null;
          if (!isCurrent() || decision.superseded) {
            resolve({ allowed: false, deferred: true, superseded: true, performanceMode: false, assessment });
            return;
          }
          if (decision.allowed) {
            if (decision.performanceMode) {
              setProjectPreference(key, true);
            }
            clearDeferred();
          } else {
            recordDefer(taskLabel, onResume);
          }
          resolve(decision);
        };

        const onConfirmClick = () => {
          finish({
            allowed: true,
            deferred: false,
            performanceMode: true,
            coarsePreview: false,
            coarseDxMm: null,
            budgetRatio: PERF_BUDGET_RATIO,
            timeoutMs: PERF_MIN_TIMEOUT_MS,
            assessment,
          });
        };

        const onCoarseClick = () => {
          finish({
            allowed: true,
            deferred: false,
            performanceMode: false,
            coarsePreview: true,
            coarseDxMm,
            budgetRatio: null,
            timeoutMs: null,
            assessment,
          });
        };

        const onDeferClick = () => {
          finish({
            allowed: false,
            deferred: true,
            performanceMode: false,
            coarsePreview: false,
            coarseDxMm: null,
            budgetRatio: null,
            timeoutMs: null,
            assessment,
          });
        };

        const onCancel = (ev) => {
          ev.preventDefault();
          onDeferClick();
        };

        const cleanup = () => {
          btnConfirm.removeEventListener('click', onConfirmClick);
          if (btnCoarse) btnCoarse.removeEventListener('click', onCoarseClick);
          btnDefer.removeEventListener('click', onDeferClick);
          if (btnClose) btnClose.removeEventListener('click', onDeferClick);
          dlg.removeEventListener('cancel', onCancel);
          if (dlg.open) {
            try { dlg.close(); } catch (_e) {}
          }
        };

        pendingDialog = { isCurrent, supersede: () => finish({ superseded: true }) };
        btnConfirm.addEventListener('click', onConfirmClick);
        if (btnCoarse) btnCoarse.addEventListener('click', onCoarseClick);
        btnDefer.addEventListener('click', onDeferClick);
        if (btnClose) btnClose.addEventListener('click', onDeferClick);
        dlg.addEventListener('cancel', onCancel);

        try {
          if (!dlg.open) dlg.showModal();
        } catch (_eModal) {
          // Fallback if showModal throws in a constrained environment
          dlg.setAttribute('open', 'open');
        }
        try {
          btnConfirm.focus();
        } catch (_eFocus) {}
      });
    }

    function beginPerfTask(guardResult) {
      const active = Boolean(guardResult && guardResult.performanceMode);
      if (!active) {
        return () => {};
      }
      AppStore.patchUi({ activePerfModeTasks: (Number(state.activePerfModeTasks) || 0) + 1 }, { silent: true });
      syncStatusPill();
      if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.observeTask === 'function') {
        EngineController.observeTask();
      }
      let released = false;
      return () => {
        if (released) return;
        released = true;
        AppStore.patchUi({ activePerfModeTasks: Math.max(0, (Number(state.activePerfModeTasks) || 0) - 1) }, { silent: true });
        syncStatusPill();
        if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.syncComputeHud === 'function') {
          EngineController.syncComputeHud();
        }
      };
    }

    function applyPayload(payload, guardResult) {
      if (payload && typeof payload === 'object' && guardResult) {
        if (guardResult.coarsePreview && finitePos(guardResult.coarseDxMm)) {
          payload.dx_mm = guardResult.coarseDxMm;
        }
        if (guardResult.performanceMode) {
          payload.performance_mode = true;
          const requested = Number(guardResult.budgetRatio);
          payload.resource_budget_ratio = Number.isFinite(requested) && requested > 0
            ? Math.min(PERF_BUDGET_RATIO, requested)
            : PERF_BUDGET_RATIO;
        }
      }
      return payload;
    }

    function mergeRequestOptions(opts, guardResult) {
      const out = Object.assign({}, opts || {});
      if (guardResult && guardResult.performanceMode) {
        const cur = Number(out.timeoutMs) || 0;
        out.timeoutMs = Math.max(cur, guardResult.timeoutMs || PERF_MIN_TIMEOUT_MS);
      }
      return out;
    }

    function isBusy() {
      return Boolean(
        pendingDialog ||
        (typeof state !== 'undefined' && state && (
          Number(state.activeBusyTasks) > 0 ||
          Number(state.activePerfModeTasks) > 0
        ))
      );
    }

    return {
      LARGE_GRID_CELLS_THRESHOLD,
      LARGE_COPPER_LAYERS_THRESHOLD,
      LARGE_PRIMITIVES_THRESHOLD,
      LARGE_NETS_THRESHOLD,
      PERF_BUDGET_RATIO,
      PERF_MIN_TIMEOUT_MS,
      assessLargeProject,
      computeCoarsePreviewDxMm,
      prefersPerformance,
      confirmBeforeSolve,
      beginPerfTask,
      applyPayload,
      mergeRequestOptions,
      syncStatusPill,
      clearDeferred,
      isBusy,
    };
  })();
