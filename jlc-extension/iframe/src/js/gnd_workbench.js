  // ===== Independent Full-Width Copper GND Return & Noise Scan Workbench =====
  const GndWorkbench = (() => {
    let cachedPortsMod = null;
    let cachedCurvesMod = null;

    function resolveGndSubmodule(globalRef, globalName, relPath) {
      if (globalRef) return globalRef;
      if (typeof globalThis !== 'undefined' && globalThis[globalName]) return globalThis[globalName];
      if (typeof require === 'function') {
        for (const p of ['./' + relPath, './jlc-extension/iframe/src/js/' + relPath]) {
          try {
            const loadModule = require;
            const mod = loadModule(p);
            if (mod && typeof mod === 'object' && Object.keys(mod).length > 0) return mod;
            if (typeof globalThis !== 'undefined' && globalThis[globalName]) return globalThis[globalName];
          } catch (_e) { /* ignore */ }
        }
      }
      return null;
    }

    function portsMod() {
      if (typeof GndWorkbenchPorts !== 'undefined' && GndWorkbenchPorts) return GndWorkbenchPorts;
      if (!cachedPortsMod) cachedPortsMod = resolveGndSubmodule(null, 'GndWorkbenchPorts', 'gnd_workbench_ports.js');
      return cachedPortsMod;
    }

    function curvesMod() {
      if (typeof GndWorkbenchCurves !== 'undefined' && GndWorkbenchCurves) return GndWorkbenchCurves;
      if (!cachedCurvesMod) cachedCurvesMod = resolveGndSubmodule(null, 'GndWorkbenchCurves', 'gnd_workbench_curves.js');
      return cachedCurvesMod;
    }

    function localizeLocalReturnReason(reason) {
      const mod = portsMod();
      if (mod && typeof mod.localizeLocalReturnReason === 'function') {
        return mod.localizeLocalReturnReason(reason);
      }
      return String(reason || '').trim();
    }

    function formatReturnPreviewError(rs, context = portsMod().previewContext(gndState)) {
      return portsMod().formatReturnPreviewError(rs, context.viaCount > 0, context.capCount > 0);
    }

    function isReturnPreviewDomainError(err) {
      const mod = portsMod();
      if (mod && typeof mod.isReturnPreviewDomainError === 'function') {
        return mod.isReturnPreviewDomainError(err);
      }
      if (!err || typeof err !== 'object') return false;
      const code = String(err.error_code || err.code || '').trim().toUpperCase();
      return Boolean(err.rebuild_required || code === 'REBUILD_REQUIRED');
    }

    function buildGndDeps() {
      return {
        $,
        state,
        gndState,
        EDS,
        document: typeof document !== 'undefined' ? document : null,
        GndCharts: typeof GndCharts !== 'undefined' ? GndCharts : null,
        EpProvenance: typeof EpProvenance !== 'undefined' ? EpProvenance : null,
        escapeHtml: typeof escapeHtml === 'function' ? escapeHtml : String,
        fmtNum: typeof fmtNum === 'function' ? fmtNum : (v, d = 2) => Number(v ?? 0).toFixed(d),
        formatLayerDisplay: typeof formatLayerDisplay === 'function' ? formatLayerDisplay : String,
        severityBadgeHtml: typeof severityBadgeHtml === 'function' ? severityBadgeHtml : String,
        stripStandardCitations: typeof stripStandardCitations === 'function' ? stripStandardCitations : null,
        showBanner: typeof showBanner === 'function' ? showBanner : () => {},
        downloadTextBlob: typeof downloadTextBlob === 'function' ? downloadTextBlob : null,
        getDefaultTrialViaSpec,
        trialGrid,
        viaPlacementBlocker,
        addTrialPoints,
        suggestedPoint,
        describeTrialVia,
        hasViaData,
        updateText,
        scheduleField,
        markScanChanged,
        runReturnStudyPreview,
        resetReturnStudyPreview,
        scanFrequencyRange,
        formatFreqFull,
        fmtNoiseMv,
        localizeLocalReturnReason,
        updateCursorBadge,
        setCursorIndex,
        setViewMode,
        populateGndNetAndCatalog,
        renderPortSummary,
        renderPortList,
        renderCurveCards,
        peakTarget: portsMod().peakTarget,
      };
    }

    const gndState = {
      open: false,
      consoleCollapsed: false,
      consoleTab: 'aggressors', // 'aggressors' | 'victims' | 'decaps'
      viewMode: 'grid', // 'grid' | 'group1' | 'group2' | 'group3' | 'group4' | 'matrix'
      group1Sub: 'dual', // 'dual' | 'layers' | 'components'
      group3Sub: 'time',
      waveIndex: 0,
      group4Sub: 'voltage', // 'voltage' | 'current'
      group4Scale: 'log', // 'linear' | 'log' | 'norm'
      busy: false,
      identifiedToken: null,
      ident: null,
      aggressors: [],
      victims: [],
      decaps: [],
      scanResult: null,
      scanRun: null,
      cursorIndex: 0,
      mapLayer: '',
      userPickedLayer: false,
      layerBoardToken: null,
      _lastScanLayerRes: null,
      _lastLayerSelectKey: '',
      mapMode: 'j_a_mm2', // 'j_a_mm2' | 'v_mv'
      fieldView: 'before',
      portsDirty: false,
      capOverridesNf: {}, // { [refdes]: number }
      capEsrOverridesMohm: {}, // { [refdes]: number }
      capEslOverridesNh: {}, // { [refdes]: number }
      previewVias: [], // [{ x_mm, y_mm, drill_mm, pad_mm, start_layer, end_layer }]
      returnStudyResult: null,
      returnStudyBusy: false,
      previewController: null,
    };

    function getDefaultTrialViaSpec(requestedDrill) {
      const rules = typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : {};
      const board = gndState.scanResult?.field_snapshots?.trial_vias?.rules || {};
      const positive = value => Number.isFinite(Number(value)) && Number(value) > 0 ? Number(value) : 0;
      const drill = positive(requestedDrill) || Math.max(
        positive(rules.stitchViaDrillMm) || 0.3,
        positive(board.default_via_drill_mm), positive(board.min_via_drill_mm)
      );
      const pad = Math.max(
        positive(rules.stitchViaPadMm), positive(board.default_via_pad_mm), positive(board.min_via_pad_mm),
        drill + 2 * (positive(board.min_annular_ring_mm) || 0.1)
      );
      return { drill_mm: drill, pad_mm: pad };
    }

    function insideRing(x, y, ring) {
      let inside = false;
      for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
        const [ax, ay] = ring[i], [bx, by] = ring[j];
        if ((ay > y) !== (by > y) && x < ax + (bx - ax) * (y - ay) / (by - ay)) inside = !inside;
      }
      return inside;
    }

    // Use the baseline lattice for both rendering and hit testing, even in Δ view.
    let trialCache = null;
    function trialGrid(spec, existing = gndState.previewVias) {
      const fs = gndState.scanResult?.field_snapshots;
      if (!hasViaData() || gndState.scanResult.partial || gndState.identifiedToken !== state.boardToken) return null;
      const { sites, rules = {}, outline_mm: outline } = fs.trial_vias;
      const { nx, dx_mm: dx, dy_mm: dy, origin_mm: [ox, oy] } = fs.grid;
      const local = typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : {};
      const gap = Math.max(local.clearanceMm ?? 0.15, rules.min_clearance_mm || 0);
      const hole = Math.max(local.holeClearanceMm ?? 0.2, rules.hole_clearance_mm || 0);
      const edge = Math.max(local.boardEdgeClearanceMm ?? 0.25, rules.edge_clearance_mm || 0);
      const radius = spec.pad_mm / 2;
      const free = Math.max(radius + gap, spec.drill_mm / 2 + hole);
      const key = JSON.stringify([spec.drill_mm, spec.pad_mm, gap, hole, edge, existing]);
      if (trialCache?.gridSource === fs.grid && trialCache.sites === sites && trialCache.key === key) return trialCache.grid;
      // Older cache entries omit ny. Sparse IDs still give a safe upper row.
      const ny = fs.grid.ny ?? sites.reduce((n, [id]) => Math.max(n, Math.floor(id / nx) + 1), 0);
      const allowed = new Map();
      const clears = (x, y, vias) => !vias.some(v => Math.hypot(x - v.x_mm, y - v.y_mm) + 1e-10 <
        Math.max(radius + v.pad_mm / 2 + gap, (spec.drill_mm + v.drill_mm) / 2 + hole));
      if (spec.drill_mm >= (rules.min_via_drill_mm || 0) && spec.pad_mm >= (rules.min_via_pad_mm || 0)
          && spec.pad_mm + 1e-10 >= spec.drill_mm + 2 * (rules.min_annular_ring_mm || 0)) {
        for (const [id, copper, obstacle, border] of sites) {
          if (!Number.isInteger(id) || id < 0 || id >= nx * ny) continue;
          if (copper + 1e-7 < radius * 1000 || obstacle + 1e-7 < free * 1000 || border + 1e-7 < (radius + edge) * 1000) continue;
          const x_mm = ox + (id % nx + 0.5) * dx;
          const y_mm = oy + (Math.floor(id / nx) + 0.5) * dy;
          if (!clears(x_mm, y_mm, existing)) continue;
          allowed.set(id, { x_mm, y_mm, drill_mm: spec.drill_mm, pad_mm: spec.pad_mm });
        }
      }
      const grid = {
        allowed, dx, dy, clears,
        contains(x, y) {
          if (!Number.isFinite(x) || !Number.isFinite(y) || x < ox - 1e-9 || y < oy - 1e-9 ||
              x > ox + nx * dx + 1e-9 || y > oy + ny * dy + 1e-9) return false;
          return !outline || (insideRing(x, y, outline.exterior) &&
            !(outline.cutouts || []).some(ring => insideRing(x, y, ring)));
        },
        // Canvas clicks and preview revalidation require the exact selected cell.
        at(x, y) {
          const col = Math.floor((x - ox) / dx), row = Math.floor((y - oy) / dy);
          return col >= 0 && col < nx && row >= 0 && row < ny ? allowed.get(row * nx + col) : null;
        },
        nearest(x, y, pending = []) {
          if (!grid.contains(x, y)) return null;
          const direct = grid.at(x, y);
          if (direct && clears(direct.x_mm, direct.y_mm, pending)) return direct;
          let best = null, distance = Infinity;
          for (const site of allowed.values()) {
            const d = (site.x_mm - x) ** 2 + (site.y_mm - y) ** 2;
            if (d < distance && clears(site.x_mm, site.y_mm, pending)) {
              best = site;
              distance = d;
            }
          }
          return best;
        },
      };
      trialCache = { gridSource: fs.grid, sites, key, grid };
      return grid;
    }

    // Local probes use continuous mm coordinates. Use the same decimal values
    // for the table and automatic trial, including near a cell boundary.
    function suggestedPoint(row) {
      const xy = row.suggested_stitching_via_mm;
      if (!Array.isArray(xy) || xy.length !== 2 || !xy.every(Number.isFinite)) return null;
      const rounded = xy.map(v => Number(v.toFixed(2)));
      const grid = trialGrid(getDefaultTrialViaSpec());
      return grid && !grid.contains(...rounded) ? xy : rounded;
    }

    // Keep requested positions out of the solver payload and cache key.
    const trialRequests = new WeakMap();
    function describeTrialVia(via) {
      const xy = trialRequests.get(via);
      const center = '(' + via.x_mm.toFixed(3) + ', ' + via.y_mm.toFixed(3) + ') mm';
      if (!xy) return center;
      const offset = Math.hypot(via.x_mm - xy[0], via.y_mm - xy[1]);
      return center + (offset >= 0.005 ? ' · 吸附偏移 ' + offset.toFixed(2) + ' mm' : '');
    }

    function addTrialPoints(points, spec) {
      const reason = viaPlacementBlocker();
      if (reason) return showBanner(reason, 'warn');
      const minimum = gndState.scanResult.field_snapshots?.trial_vias?.rules?.min_via_drill_mm;
      if (minimum && spec.drill_mm < minimum) return showBanner('孔径小于当前板最小孔径 ' + minimum + ' mm。', 'warn');
      const grid = trialGrid(spec);
      if (!grid) return showBanner('扫描缺少候选孔位网格，请重新扫描。', 'warn');
      const pending = [];
      for (const [i, [x, y]] of points.entries()) {
        const label = '第 ' + (i + 1) + ' 组 (' + x + ', ' + y + ') mm';
        if (!grid.contains(x, y)) return showBanner(label + ' 位于板框或扫描网格之外。', 'warn');
        const via = grid.nearest(x, y, pending);
        if (!via) return showBanner(label + ' 没有满足孔径、地铜和间距规则的可放孔网格。', 'warn');
        const draft = { ...via };
        trialRequests.set(draft, [x, y]);
        pending.push(draft);
      }
      gndState.previewVias.push(...pending);
      renderPortList();
      syncTrialBar();
      return runReturnStudyPreview({ rollbackVias: pending });
    }

    function drawTrialSites(ctx) {
      const grid = trialGrid(getDefaultTrialViaSpec());
      if (!grid?.allowed.size) return;
      ctx.save();
      ctx.fillStyle = 'rgba(15, 235, 126, 0.52)';
      for (const { x_mm: x, y_mm: y } of grid.allowed.values()) {
        const [a, b] = engine.worldToScreen(x - grid.dx / 2, y - grid.dy / 2);
        const [c, d] = engine.worldToScreen(x + grid.dx / 2, y + grid.dy / 2);
        ctx.fillRect(a, b, c - a, d - b);
      }
      ctx.restore();
    }

    function formatFreqFull(hz) {
      return EDS.frequency(hz);
    }

    function updateRailState() {
      const badge = $('toolsBadgeGndReturn');
      if (badge) {
        const res = gndState.scanResult;
        const cnt = res && res.summary ? Number(res.summary.findings_count || 0) : 0;
        if (cnt > 0) {
          const lvl = res.summary.health_level === 'error' ? 'fail' : 'warn';
          badge.textContent = String(cnt);
          badge.className = 'eds-tools-item-badge show ' + lvl;
        } else if (res && !res.partial) {
          badge.textContent = '✓';
          badge.className = 'eds-tools-item-badge show pass';
        } else {
          badge.textContent = '';
          badge.className = 'eds-tools-item-badge';
        }
      }
    }

    function viaPlacementBlocker() {
      if (!state.boardToken) return '请先在「物理」工作空间读取当前 PCB。';
      if (gndState.returnStudyBusy) return '正在计算回流对比，请完成后再选择过孔。';
      if (gndState.busy) return '正在准备地回流数据，请完成后再选择过孔。';
      const res = gndState.scanResult;
      if (!res || res.partial || gndState.identifiedToken !== state.boardToken) {
        return '请先完成地回流扫描。';
      }
      return '';
    }

    function hasViaData() {
      const fs = gndState.scanResult?.field_snapshots;
      const grid = fs?.grid;
      return Number.isInteger(grid?.nx) && grid.nx > 0 && (grid.ny == null || (Number.isInteger(grid.ny) && grid.ny > 0)) &&
        [grid.dx_mm, grid.dy_mm].every(pitch => Number.isFinite(pitch) && pitch > 0) &&
        Array.isArray(grid.origin_mm) && grid.origin_mm.length === 2 && grid.origin_mm.every(Number.isFinite) &&
        Array.isArray(fs.trial_vias?.sites);
    }

    function syncViaButton() {
      const btn = $('btnGndPlaceVia');
      btn.title = placing ? '退出地回流过孔选点模式' : viaPlacementBlocker() ||
        (!hasViaData() ? '缺少候选孔位，点击查看原因和重新扫描选项'
          : '自动选择建议孔位并试算，可继续点击绿色网格添加地孔，不修改 PCB');
    }

    async function toggleViaPlacement(refresh = false) {
      if (!placing) {
        const reason = viaPlacementBlocker();
        if (reason) return showBanner(reason, 'info');
        if (!hasViaData()) {
          if (!refresh) {
            return showBanner('当前扫描结果缺少候选孔位数据，重新扫描后才能选择地回流过孔。', 'info', {
              actionLabel: '重新扫描',
              onAction: () => {
                hideBanner();
                if (!placing) return toggleViaPlacement(true);
              },
            });
          }
          const fresh = await runScan({ forceRefresh: true, keepTrial: true });
          if (!fresh || fresh !== gndState.scanResult) return;
          const blocker = viaPlacementBlocker();
          if (blocker) return showBanner(blocker, 'info');
          if (!hasViaData()) {
            return showBanner('重新扫描后仍缺少候选孔位数据，请更新后端引擎并重启后再试。', 'warn');
          }
        }
        const spec = getDefaultTrialViaSpec();
        const grid = trialGrid(spec);
        if (!grid?.allowed.size) {
          return showBanner('没有符合当前规则的候选孔位。', 'info');
        }
        if (!gndState.previewVias.length) {
          const rows = [...(gndState.scanResult.local_returns || [])]
            .sort((a, b) => (b.saved_loop_nh || 0) - (a.saved_loop_nh || 0));
          const point = rows.map(suggestedPoint).find(xy => xy && grid.contains(...xy));
          const scan = gndState.scanResult;
          const source = [...(scan.aggressors || []), ...gndState.aggressors, scan.reference_anchor]
            .find(a => a && a.enabled !== false && grid.contains(a.x_mm, a.y_mm));
          if (point || source) {
            placing = true;
            return addTrialPoints([point || [source.x_mm, source.y_mm]], spec);
          }
        }
      }
      placing = !placing;
      syncTrialBar();
      scheduleField();
    }

    function syncEmptyState() {
      const panel = $('gndWorkbenchPanel');
      const host = $('gndEmptyState');
      const empty = !state.boardToken;
      if (panel) panel.classList.toggle('is-board-empty', empty);
      if (!host) return;
      host.hidden = !empty;
      if (!empty) return;
      if (!host.querySelector('[data-eds-board-actions]')) {
        host.innerHTML = EDS.EmptyState({
          title: '尚未加载 PCB 工程',
          description: '同步当前 PCB、打开本地工程或体验内置示例板后，即可识别噪声注入源并运行 2.5D 铜层 GND 回流与噪声扫描。',
          actionHtml: EDS.BoardLoadActions({ autoAnalyze: false }),
        });
        EDS.bindBoardLoadActions(host, { autoAnalyze: false });
      } else {
        EDS.syncBoardLoadActions(host);
      }
    }

    function setBusy(isBusy, label) {
      gndState.busy = Boolean(isBusy);
      gndState.busyLabel = isBusy ? (label || gndState.busyLabel) : '';
      if (gndState.busy) stopAnimation();
      const btnRun = $('btnGndRunScan');
      if (btnRun) {
        btnRun.disabled = gndState.busy || !state.boardToken;
        btnRun.textContent = gndState.busy ? (gndState.busyLabel || '求解扫频中…') : '运行频域与噪声扫描';
      }
      const btnExp = $('btnGndExportCsv');
      const usable = gndState.scanResult && !gndState.scanResult.partial;
      if (btnExp) btnExp.disabled = gndState.busy || !usable || gndState.portsDirty;
      const btnReset = $('btnGndResetPorts');
      if (btnReset) btnReset.disabled = gndState.busy || !state.boardToken;
      syncViaButton();
      if ($('gndNetSelect')) $('gndNetSelect').disabled = gndState.busy || !state.boardToken;
      syncEmptyState();
      scheduleField();
    }

    function populateGndNetAndCatalog() {
      const mod = portsMod();
      if (mod && typeof mod.populateGndNetAndCatalog === 'function') {
        mod.populateGndNetAndCatalog(buildGndDeps());
      }
    }

    function renderPortSummary() {
      const mod = portsMod();
      if (mod && typeof mod.renderPortSummary === 'function') {
        mod.renderPortSummary(buildGndDeps());
      }
    }

    function renderKpis() {
      const mod = portsMod();
      if (mod && typeof mod.renderKpis === 'function') {
        mod.renderKpis(buildGndDeps());
      }
    }

    function renderPortList() {
      const mod = portsMod();
      if (mod && typeof mod.renderPortList === 'function') {
        mod.renderPortList(buildGndDeps());
        updateScanNotice();
      }
    }

    function renderReturnPreviewStrip() {
      const mod = portsMod();
      if (mod && typeof mod.renderReturnPreviewStrip === 'function') {
        mod.renderReturnPreviewStrip(buildGndDeps());
      }
    }

    function abortReturnStudyPreview() {
      gndState.previewVersion = (gndState.previewVersion || 0) + 1;
      gndState.previewPending = false;
      if (gndState.previewController) {
        try { gndState.previewController.abort(); } catch (_e) { /* ignore */ }
        gndState.previewController = null;
      }
      gndState.returnStudyBusy = false;
    }

    function resetReturnStudyPreview() {
      abortReturnStudyPreview();
      selectedVia = null;
      placing = false;
      sweep = null;
      position = null;
      gndState.fieldView = 'before';
      scheduleField();
      gndState.capOverridesNf = {};
      gndState.capEsrOverridesMohm = {};
      gndState.capEslOverridesNh = {};
      gndState.previewVias = [];
      gndState.returnStudyResult = null;
      renderPortList();
      renderReturnPreviewStrip();
      renderCurveCards();
    }

    function scanFrequencyRange() {
      const start = $('gndAdvFminHz')?.value;
      const end = $('gndAdvFmaxHz')?.value;
      const fminHz = start ? Number(start) : 10000;
      const fmaxHz = end ? Number(end) : Number($('gndFmaxSelect')?.value || 300) * 1e6;
      return { fminHz, fmaxHz, fmaxMhz: fmaxHz / 1e6 };
    }

    let scanSettingsRevision = 0;
    function markScanChanged() {
      scanSettingsRevision++;
      gndState.portsDirty = true;
      return updateScanNotice();
    }
    function updateScanNotice() {
      const end = /** @type {HTMLInputElement | null} */ ($('gndAdvFmaxHz'));
      const { fminHz, fmaxHz } = scanFrequencyRange();
      const rangeError = fmaxHz <= fminHz ? '终止频率必须大于起始频率。' : '';
      end?.setCustomValidity?.(rangeError);
      const invalid = /** @type {HTMLInputElement[]} */ ([
        ...($('gndAdvSolverDrawer')?.querySelectorAll?.('input[type="number"]:invalid') || []),
        ...($('gndPortListHost')?.querySelectorAll?.('.gnd-mini-field input[type="number"]:invalid') || []),
      ]);
      const errors = invalid.map(input => {
        if (input.id === 'gndAdvFmaxHz' && input.validity.rangeOverflow) return '终止频率不能超过 1 GHz。';
        if (input.id === 'gndAdvDxMm' && (input.validity.rangeOverflow || input.validity.rangeUnderflow)) {
          return '自定义网格须在 0.1–5 mm 范围内。';
        }
        if (input === end && rangeError) return rangeError;
        const label = input.closest('label')?.querySelector('span')?.textContent || '参数';
        return label + '：' + input.validationMessage;
      });
      const error = errors.join(' ');
      const stale = Boolean(gndState.scanResult && gndState.portsDirty);
      const notice = $('gndScanNotice');
      if (notice) {
        notice.textContent = [error, stale ? '参数已修改，当前显示上次扫描结果，请重新扫描。' : ''].filter(Boolean).join(' ');
        notice.hidden = !notice.textContent;
      }
      if ($('btnGndExportCsv')) $('btnGndExportCsv').disabled = Boolean(error || stale || gndState.busy || !gndState.scanResult || gndState.scanResult.partial);
      return error;
    }

    function scanParams() {
      const rules = typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : {};
      const { fminHz, fmaxHz } = scanFrequencyRange();
      const dxMm = Number($('gndAdvDxMm')?.value || $('gndDxSelect')?.value || 1.5);
      const nPtsCustom = $('gndAdvNPoints') && $('gndAdvNPoints').value.trim() ? Math.round(Number($('gndAdvNPoints').value)) : null;
      const nPts = (nPtsCustom != null && Number.isFinite(nPtsCustom) && nPtsCustom > 0)
        ? Math.max(7, Math.min(81, nPtsCustom))
        : (fmaxHz >= 5e8 ? 41 : 33);
      const ambCustom = $('gndAdvAmbientTempC') && $('gndAdvAmbientTempC').value.trim() ? Number($('gndAdvAmbientTempC').value) : null;
      const ambTemp = (ambCustom != null && Number.isFinite(ambCustom))
        ? ambCustom
        : (Number.isFinite(Number(rules.ambientTempC)) ? Number(rules.ambientTempC) : 25.0);
      const antiCustom = $('gndAdvAntipadClearanceMm') && $('gndAdvAntipadClearanceMm').value.trim() ? Number($('gndAdvAntipadClearanceMm').value) : null;
      const antipadClearance = (antiCustom != null && Number.isFinite(antiCustom) && antiCustom >= 0)
        ? antiCustom
        : (Number.isFinite(Number(rules.antipadClearanceMm)) ? Number(rules.antipadClearanceMm) : 0.2);
      const sweepSolver = ($('gndAdvSweepSolver') && $('gndAdvSweepSolver').value) || 'auto';
      return {
        board_token: state.boardToken,
        gnd_net: ($('gndNetSelect') && $('gndNetSelect').value) || undefined,
        f_min_hz: fminHz,
        f_min_khz: fminHz / 1000.0,
        f_max_hz: fmaxHz,
        f_max_mhz: fmaxHz / 1e6,
        n_points: nPts,
        dx_mm: dxMm,
        ambient_temp_c: ambTemp,
        include_dc: Boolean(!$('chkGndAdvIncludeDc') || $('chkGndAdvIncludeDc').checked),
        include_skin_effect: Boolean(!$('chkGndAdvSkinEffect') || $('chkGndAdvSkinEffect').checked),
        include_inductance: Boolean(!$('chkGndAdvInductance') || $('chkGndAdvInductance').checked),
        subtract_foreign_via_antipads: Boolean(!$('chkGndAdvSubtractAntipads') || $('chkGndAdvSubtractAntipads').checked),
        antipad_clearance_mm: antipadClearance,
        sweep_solver: sweepSolver,
        include_plane_capacitance: Boolean(!$('chkGndPlaneCap') || $('chkGndPlaneCap').checked),
        include_decaps: Boolean(!$('chkGndDecaps') || $('chkGndDecaps').checked),
        include_trace_mutual: Boolean(!$('chkGndTraceMutual') || $('chkGndTraceMutual').checked),
        aggressors: gndState.aggressors.length ? gndState.aggressors : undefined,
        victims: gndState.victims.length ? gndState.victims : undefined,
      };
    }

    async function runReturnStudyPreview(opts) {
      const rollbackVias = opts?.rollbackVias || [];
      const rollbackDraftVia = () => {
        const before = gndState.previewVias.length;
        gndState.previewVias = gndState.previewVias.filter(v => !rollbackVias.includes(v));
        return before !== gndState.previewVias.length;
      };
      if (!state.boardToken || updateScanNotice()) return null;
      if (gndState.returnStudyBusy) {
        gndState.previewPending = true;
        return null;
      }
      const reqBoardToken = state.boardToken;
      const version = gndState.previewVersion = (gndState.previewVersion || 0) + 1;
      // Keep the attempted edit type even when we roll back a rejected draft via.
      const context = portsMod().previewContext(gndState);
      if (!context.capCount && !context.viaCount) {
        resetReturnStudyPreview();
        if (!opts?.afterEdit) showBanner('请先修改电容参数或添加候选地孔。', 'warn');
        return null;
      }
      let guard = null;
      try {
        guard = await PerformanceGuard.confirmBeforeSolve({
          taskLabel: '地回流阻抗预览',
          dxMm: scanParams().dx_mm,
          triggerSource: 'manual',
          onResume: () => runReturnStudyPreview(),
        });
      } catch (_guardErr) {
        return null;
      }
      if (!guard || !guard.allowed || version !== gndState.previewVersion || reqBoardToken !== state.boardToken) {
        return null;
      }
      const endPerfTask = PerformanceGuard.beginPerfTask(guard);
      const controller = typeof AbortController === 'function' ? new AbortController() : null;
      gndState.previewController = controller;
      const isCurrent = () => (
        version === gndState.previewVersion
        && reqBoardToken === state.boardToken
        && (!controller || !controller.signal.aborted)
      );
      gndState.returnStudyBusy = true;
      stopAnimation();
      gndState.returnStudyResult = null;
      renderReturnPreviewStrip();
      scheduleField();
      renderPortList();
      try {
        if (!gndState.scanResult || gndState.scanResult.partial || gndState.portsDirty) {
          const scan = await runScan({ keepTrial: true, perfGuard: guard });
          if (!isCurrent()) return null;
          if (!scan) {
            rollbackDraftVia();
            return null;
          }
        }
        for (const [i, via] of gndState.previewVias.entries()) {
          const grid = trialGrid(via, []);
          const site = grid?.at(via.x_mm, via.y_mm);
          if (!site || Math.hypot(site.x_mm - via.x_mm, site.y_mm - via.y_mm) > 1e-7 ||
              !grid.clears(via.x_mm, via.y_mm, gndState.previewVias.slice(0, i))) {
            rollbackDraftVia();
            showBanner('网格或间距已改变，请清空后在绿色区域重新选孔。', 'warn');
            return null;
          }
        }
        const body = PerformanceGuard.applyPayload({
          ...scanParams(), full_sweep: true, include_fields: true,
          capacitance_nf: gndState.capOverridesNf,
          esr_mohm: Object.keys(gndState.capEsrOverridesMohm).length ? gndState.capEsrOverridesMohm : undefined,
          esl_nh: Object.keys(gndState.capEslOverridesNh).length ? gndState.capEslOverridesNh : undefined,
          candidate_vias: gndState.previewVias,
          reference_point: gndState.scanResult.reference_anchor,
          frequencies_hz: gndState.scanResult.frequencies_hz,
        }, guard);
        const reqOpts = PerformanceGuard.mergeRequestOptions({
          timeoutMs: 60000,
          allowSoftErrorCodes: ['REBUILD_REQUIRED'],
          signal: controller ? controller.signal : undefined,
        }, guard);
        const data = await bridgeRequest('/api/v1/study/return/preview', 'POST', body, reqOpts);
        if (!isCurrent() || gndState.previewPending || body.board_token !== state.boardToken) return null;
        gndState.returnStudyResult = data;
        gndState.fieldView = data.ok && data.field_snapshots ? 'delta' : 'before';
        if (data.ok === false || data.rebuild_required) {
          if (rollbackDraftVia()) {
            gndState.returnStudyResult = null;
          }
          const friendlyMsg = formatReturnPreviewError(data, context);
          showBanner(friendlyMsg, 'warn', {
            title: context.title,
            detail: [data.error_code, data.error].filter(Boolean).join(': '),
          });
        } else if (data.ok && data.field_snapshots && body.candidate_vias.length) {
          $('gndMapModeSelect').value = gndState.mapMode = 'j_a_mm2';
          const segments = data.field_snapshots.grid.via_segments || [];
          const last = segments[segments.length - 1];
          if (last && last.candidate) selectedVia = last.id;
        }
        syncTrialBar();
        scheduleField();
        renderReturnPreviewStrip();
        renderCurveCards();
        return data;
      } catch (err) {
        if (!isCurrent() || gndState.previewPending || (err && (err.cancelled || err.name === 'AbortError'))) return null;
        rollbackDraftVia();
        gndState.returnStudyResult = null;
        syncTrialBar();
        scheduleField();
        renderReturnPreviewStrip();
        renderCurveCards();
        if (isReturnPreviewDomainError(err)) {
          showBanner(formatReturnPreviewError(err, context), 'warn', {
            title: context.title,
            detail: [err.error_code, err.message || err.technical_detail].filter(Boolean).join(': '),
          });
        } else {
          showErrorBanner(err, context.title, { onRetry: () => runReturnStudyPreview(opts) });
        }
        return null;
      } finally {
        endPerfTask();
        if (gndState.previewController === controller) {
          gndState.previewController = null;
        }
        if (version === gndState.previewVersion) {
          gndState.returnStudyBusy = false;
          syncTrialBar();
          scheduleField();
          if (!gndState.returnStudyResult) renderReturnPreviewStrip();
          if (gndState.previewPending && reqBoardToken === state.boardToken && (!controller || !controller.signal.aborted)) {
            gndState.previewPending = false;
            Promise.resolve(runReturnStudyPreview({ afterEdit: true })).catch(() => null);
          } else {
            gndState.previewPending = false;
          }
          renderPortList();
        }
      }
    }

    function extractLayerNames(rawLayers) {
      if (!Array.isArray(rawLayers)) return [];
      const out = [];
      for (let i = 0; i < rawLayers.length; i += 1) {
        const item = rawLayers[i];
        const name = typeof item === 'string'
          ? item.trim()
          : (item && typeof item === 'object' ? String(item.name || item.layer || '').trim() : '');
        if (name && !out.includes(name)) out.push(name);
      }
      return out;
    }

    function resolveAvailableBoardLayers() {
      const summaryLayers = extractLayerNames(state.boardSummary && state.boardSummary.layers);
      if (summaryLayers.length > 0) return summaryLayers;
      const sc = typeof currentPcbScene === 'function' ? currentPcbScene() : null;
      return extractLayerNames(sc && sc.layers);
    }

    function syncMapLayerSelect() {
      const curToken = state.boardToken || null;
      if (gndState.layerBoardToken !== curToken) {
        gndState.layerBoardToken = curToken;
        gndState.userPickedLayer = false;
        gndState._lastScanLayerRes = null;
        gndState.mapLayer = '';
      }
      const sel = $('gndMapLayerSelect');
      const res = (gndState.scanResult && gndState.identifiedToken === state.boardToken)
        ? gndState.scanResult
        : null;
      const scanLayers = (res && Array.isArray(res.layer_names)) ? extractLayerNames(res.layer_names) : [];
      const layers = scanLayers.length > 0 ? scanLayers : resolveAvailableBoardLayers();
      if (layers.length === 0) {
        if (sel && gndState._lastLayerSelectKey !== '__empty__') {
          sel.innerHTML = '<option value="">无铜层</option>';
          gndState._lastLayerSelectKey = '__empty__';
        }
        return;
      }
      if (res && scanLayers.length > 0) {
        const needScanAutoPick = (!gndState.mapLayer || !layers.includes(gndState.mapLayer))
          || (!gndState.userPickedLayer && gndState._lastScanLayerRes !== res);
        if (needScanAutoPick) {
          // Default to the layer carrying the highest DC/mid-freq share.
          const ls = res.curves && res.curves.layer_share && res.curves.layer_share.layer_series;
          let pick = layers.find((ln) => /gnd/i.test(ln)) || layers[0];
          if (Array.isArray(ls) && ls.length > 0) {
            let bestShare = -1;
            for (let i = 0; i < ls.length; i += 1) {
              const vals = ls[i].values || [];
              const avg = vals.length ? vals.reduce((a, b) => a + Number(b || 0), 0) / vals.length : 0;
              if (avg > bestShare && ls[i].layer && layers.includes(ls[i].layer)) {
                bestShare = avg;
                pick = ls[i].layer;
              }
            }
          }
          gndState.mapLayer = pick;
        }
        gndState._lastScanLayerRes = res;
      } else if (!gndState.mapLayer || !layers.includes(gndState.mapLayer)) {
        gndState.mapLayer = layers.find((ln) => /gnd/i.test(ln)) || layers[0];
      }

      if (!sel) return;
      const selectKey = layers.join('\0');
      if (gndState._lastLayerSelectKey !== selectKey) {
        sel.innerHTML = layers.map((ln) => {
          const disp = formatLayerDisplay(ln);
          return '<option value="' + escapeHtml(ln) + '" title="' + escapeHtml(disp) + '"' + (ln === gndState.mapLayer ? ' selected' : '') + '>' + escapeHtml(disp) + '</option>';
        }).join('');
        gndState._lastLayerSelectKey = selectKey;
      } else if (sel.value !== gndState.mapLayer) {
        sel.value = gndState.mapLayer;
      }
      sel.title = gndState.mapLayer ? formatLayerDisplay(gndState.mapLayer) : '选择 GND 铜层';
    }

    let engine = null;
    let flow = null;
    let animationId = 0, lastTime = 0;
    let cachedField = null;
    let currentSource = null;
    let expanded = false, placing = false, selectedVia = null;
    let fieldViewport = null, paintId = 0;
    let position = null;
    let playing = !window.matchMedia || !window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    const MAX_LAZY_CACHED_FRAMES = 16;
    const lazyFrameLru = new WeakMap();
    const lazyFrameLoad = {
      gen: 0,
      controller: null,
      fs: null,
      key: '',
      indices: [],
      loading: false,
      errorKey: '',
      errorMessage: '',
      errorPermanent: false,
      promise: null,
    };

    function activeFieldSnapshots() {
      const res = gndState.scanResult;
      const preview = gndState.returnStudyResult;
      const pair = preview && preview.ok && preview.field_snapshots;
      return pair || (res && res.field_snapshots) || null;
    }

    function isLazyFrame(frame, fs) {
      if (frame && typeof frame === 'object' && frame.lazy === true) return true;
      if (!fs || !fs.lazy_frames || !fs.scan_id) return false;
      if (!frame || typeof frame !== 'object') return true;
      if (frame.lazy === false && frame.layers && typeof frame.layers === 'object') return false;
      const hasLayers = Boolean(frame.layers && typeof frame.layers === 'object');
      const hasFlat = frame.v_mv !== undefined || frame.jx_re !== undefined;
      return !hasLayers && !hasFlat;
    }

    function getMissingLazyIndices(fs, pos) {
      if (!fs || !fs.lazy_frames || !fs.scan_id) return [];
      const frames = fs.before || fs.frames;
      if (!Array.isArray(frames) || frames.length === 0) return [];
      const clamped = Math.max(0, Math.min(frames.length - 1, Number(pos) || 0));
      const lo = Math.floor(clamped);
      const hi = Math.ceil(clamped);
      const out = [];
      if (isLazyFrame(frames[lo], fs)) out.push(lo);
      if (hi !== lo && isLazyFrame(frames[hi], fs)) out.push(hi);
      return out;
    }

    function touchLazyFrameCache(fs, idx, originalStub, protectedIndices) {
      let lru = lazyFrameLru.get(fs);
      if (!lru) {
        lru = new Map();
        lazyFrameLru.set(fs, lru);
      }
      const stub = lru.has(idx) ? lru.get(idx) : originalStub;
      lru.delete(idx);
      lru.set(idx, stub);
      if (lru.size <= MAX_LAZY_CACHED_FRAMES) return;
      const frames = fs.before || fs.frames;
      const keep = new Set(protectedIndices || []);
      for (const [evictIdx, evictStub] of lru.entries()) {
        if (lru.size <= MAX_LAZY_CACHED_FRAMES) break;
        if (keep.has(evictIdx)) continue;
        if (Array.isArray(frames) && evictStub) {
          frames[evictIdx] = Object.assign({}, evictStub, { lazy: true });
        }
        lru.delete(evictIdx);
      }
    }

    function syncLazyLoadingUi(loading, errMsg) {
      const pane = $('gndMapPane');
      if (pane && pane.dataset) {
        if (loading) pane.dataset.lazyLoading = 'true';
        else delete pane.dataset.lazyLoading;
      }
      const readout = $('gndMapReadout');
      if (readout && readout.dataset) {
        if (loading) readout.dataset.lazyLoading = 'true';
        else delete readout.dataset.lazyLoading;
      }
      if (loading) {
        updateText('gndMapLegend', '正在按需加载该频点场图…');
      } else if (errMsg) {
        updateText('gndMapLegend', errMsg);
      }
    }

    function abortLazyFrameLoad() {
      lazyFrameLoad.gen += 1;
      if (lazyFrameLoad.controller) {
        try { lazyFrameLoad.controller.abort(); } catch (_e) { /* ignore */ }
        lazyFrameLoad.controller = null;
      }
      lazyFrameLoad.fs = null;
      lazyFrameLoad.key = '';
      lazyFrameLoad.indices = [];
      lazyFrameLoad.loading = false;
      lazyFrameLoad.errorKey = '';
      lazyFrameLoad.errorMessage = '';
      lazyFrameLoad.errorPermanent = false;
      lazyFrameLoad.promise = null;
      syncLazyLoadingUi(false);
    }

    function ensureLazyFramesForPos(fs, pos, opts) {
      if (!fs || !fs.lazy_frames || !fs.scan_id) return null;
      const frames = fs.before || fs.frames;
      if (!Array.isArray(frames) || frames.length === 0) return null;
      const forceRetry = Boolean(opts && opts.forceRetry);
      const clamped = Math.max(0, Math.min(frames.length - 1, Number(pos) || 0));
      const lo = Math.floor(clamped);
      const hi = Math.ceil(clamped);
      const protectedIndices = lo === hi ? [lo] : [lo, hi];
      const lru = lazyFrameLru.get(fs);
      if (lru) {
        if (lru.has(lo)) touchLazyFrameCache(fs, lo, lru.get(lo), protectedIndices);
        if (hi !== lo && lru.has(hi)) touchLazyFrameCache(fs, hi, lru.get(hi), protectedIndices);
      }
      const missing = getMissingLazyIndices(fs, pos);
      if (missing.length === 0) {
        if (lazyFrameLoad.loading) abortLazyFrameLoad();
        return null;
      }
      const reqKey = String(fs.scan_id) + ':' + missing.join(',');
      if (forceRetry && lazyFrameLoad.errorKey === reqKey && !lazyFrameLoad.errorPermanent) {
        lazyFrameLoad.errorKey = '';
        lazyFrameLoad.errorMessage = '';
      }
      if (lazyFrameLoad.errorKey === reqKey && lazyFrameLoad.fs === fs) {
        if (sweep) {
          sweep = null;
          position = null;
          stopAnimation();
          scheduleField();
        }
        syncLazyLoadingUi(false, lazyFrameLoad.errorMessage || '该频点场图缓存已过期，请重新扫描');
        return null;
      }
      if (lazyFrameLoad.loading && lazyFrameLoad.fs === fs && lazyFrameLoad.key === reqKey) {
        syncLazyLoadingUi(true);
        return lazyFrameLoad.promise;
      }
      if (lazyFrameLoad.controller) {
        try { lazyFrameLoad.controller.abort(); } catch (_e) { /* ignore */ }
      }
      const gen = ++lazyFrameLoad.gen;
      const controller = new AbortController();
      lazyFrameLoad.controller = controller;
      lazyFrameLoad.fs = fs;
      lazyFrameLoad.key = reqKey;
      lazyFrameLoad.indices = missing.slice();
      lazyFrameLoad.loading = true;
      lazyFrameLoad.errorKey = '';
      lazyFrameLoad.errorMessage = '';
      lazyFrameLoad.errorPermanent = false;
      syncLazyLoadingUi(true);

      const endpoint = (fs.frame_endpoint && typeof fs.frame_endpoint === 'string')
        ? fs.frame_endpoint
        : '/api/v1/gnd-return/frame';
      const scanId = String(fs.scan_id);

      const promise = (async () => {
        try {
          for (let k = 0; k < missing.length; k += 1) {
            const idx = missing[k];
            if (gen !== lazyFrameLoad.gen || controller.signal.aborted) return false;
            if (!isLazyFrame(frames[idx], fs)) continue;
            const prevStub = frames[idx] && typeof frames[idx] === 'object'
              ? Object.assign({}, frames[idx])
              : { freq_index: idx, lazy: true };
            const url = endpoint
              + '?scan_id=' + encodeURIComponent(scanId)
              + '&freq_index=' + encodeURIComponent(String(idx));
            const resp = await bridgeRequest(url, 'GET', null, {
              signal: controller.signal,
              timeoutMs: 15000,
            });
            if (gen !== lazyFrameLoad.gen || controller.signal.aborted) return false;
            const frameData = resp && resp.frame && typeof resp.frame === 'object' ? resp.frame : null;
            if (!frameData) throw new Error('未收到该频点的场图数据');
            const hydrated = Object.assign({}, prevStub, frameData);
            delete hydrated.lazy;
            frames[idx] = hydrated;
            touchLazyFrameCache(fs, idx, prevStub, protectedIndices);
          }
          if (gen !== lazyFrameLoad.gen || controller.signal.aborted) return false;
          lazyFrameLoad.loading = false;
          lazyFrameLoad.controller = null;
          lazyFrameLoad.key = '';
          lazyFrameLoad.indices = [];
          lazyFrameLoad.promise = null;
          cachedField = null;
          if (sweep && sweep.cache) sweep.cache = {};
          syncLazyLoadingUi(false);
          scheduleField();
          return true;
        } catch (err) {
          if (gen !== lazyFrameLoad.gen || controller.signal.aborted
              || (err && (err.cancelled || err.name === 'AbortError'))) {
            return false;
          }
          lazyFrameLoad.loading = false;
          lazyFrameLoad.controller = null;
          lazyFrameLoad.key = '';
          lazyFrameLoad.indices = [];
          lazyFrameLoad.promise = null;
          lazyFrameLoad.errorKey = reqKey;
          lazyFrameLoad.errorPermanent = Boolean(err && err.httpStatus === 404);
          lazyFrameLoad.errorMessage = lazyFrameLoad.errorPermanent
            ? '该频点场图缓存已过期，请重新扫描'
            : '按需加载频点场图失败，请重试';
          if (sweep) {
            sweep = null;
            position = null;
            stopAnimation();
          }
          syncLazyLoadingUi(false, lazyFrameLoad.errorMessage);
          scheduleField();
          return false;
        }
      })().catch(() => false);
      lazyFrameLoad.promise = promise;
      return promise;
    }

    function isSolverJobRunning() {
      if (gndState.busy || gndState.scanRun || gndState.returnStudyBusy) return true;
      if (typeof state !== 'undefined' && state) {
        if (Number(state.activeBusyTasks) > 0 || state.analysisRun || state.railScanRunning) return true;
      }
      if (
        typeof ProgressiveRunner !== 'undefined' && ProgressiveRunner
        && typeof ProgressiveRunner.getActiveHudSummary === 'function'
        && ProgressiveRunner.getActiveHudSummary()
      ) {
        return true;
      }
      return false;
    }

    function cancelScheduledPaint() {
      if (paintId) {
        if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(paintId);
        paintId = 0;
      }
    }

    function stopAnimation() {
      if (animationId && typeof cancelAnimationFrame === 'function') {
        cancelAnimationFrame(animationId);
      }
      animationId = 0;
      lastTime = 0;
    }

    // An async performance confirmation can outlive a route or configuration.
    // A cancelled confirmation must never start a scan on a hidden workbench.
    let scanGeneration = 0;
    function abortAllInFlight() {
      scanGeneration++;
      cancelScheduledPaint();
      stopAnimation();
      abortLazyFrameLoad();
      abortReturnStudyPreview();
      if (gndState.identifyRun) {
        const idRun = gndState.identifyRun;
        gndState.identifyRun = null;
        try { idRun.controller.abort(); } catch (_e) { /* ignore */ }
      }
      if (gndState.scanRun) {
        const sRun = gndState.scanRun;
        gndState.scanRun = null;
        cancelPendingDeltaRender(sRun);
        try { sRun.controller.abort(); } catch (_e) { /* ignore */ }
      }
      if (typeof ProgressiveRunner !== 'undefined' && ProgressiveRunner && typeof ProgressiveRunner.paint === 'function') {
        ProgressiveRunner.paint($('gndProgressiveBar'), null);
      }
      if (gndState.busy) {
        setBusy(false);
      }
    }

    function isFieldActive() {
      return gndState.open && (expanded || !gndState.consoleCollapsed) && !document.hidden;
    }

    function scheduleField() {
      if (!isFieldActive()) { stopAnimation(); return; }
      if (sweep) sweep.nextReadout = 0;
      if (paintId) return;
      paintId = requestAnimationFrame(() => {
        paintId = 0;
        renderFieldCanvas();
      });
    }

    let sweep = null, frequencyAxis = null;
    let scaleMode = '', logScale = true, lockedRange = null, shownRange = null;
    let legendKey = '';
    const scalePrefs = new Map();

    function showPhase() {
      const deg = flow && flow.ac ? Math.round(flow.phase * 180 / Math.PI) : 0;
      const label = flow && flow.ac ? deg + '°' : 'DC';
      if ($('gndPhase').textContent !== label) {
        $('gndPhase').textContent = label;
        $('gndPhaseAngle').value = String(deg);
      }
      if (flow?.selectedVia) updateText('gndViaDirection', flow.viaDirection());
    }

    function updateText(id, value) {
      const element = $(id);
      if (!element) return;
      if (element.textContent !== value) element.textContent = value;
      if (element.title !== value) element.title = value;
    }

    function syncFrequencyList(freqs, pos) {
      if (frequencyAxis !== freqs) {
        frequencyAxis = freqs;
        const options = freqs.map((f, i) => {
          const lbl = formatFreqFull(f);
          return '<option value="' + i + '" title="' + escapeHtml(lbl) + '">' + escapeHtml(lbl) + '</option>';
        }).join('');
        for (const id of ['gndFrequencyList', 'gndSweepStart', 'gndSweepEnd']) $(id).innerHTML = options;
        $('gndSweepEnd').selectedIndex = freqs.length - 1;
      }
      const list = $('gndFrequencyList');
      if (freqs.length && list.selectedIndex !== Math.round(pos)) list.selectedIndex = Math.round(pos);
      $('btnGndSweep').disabled = freqs.length < 2 || $('gndSweepStart').value === $('gndSweepEnd').value;
      updateText('btnGndSweep', sweep ? '停止扫频' : '播放扫频');
      $('gndSweepStart').disabled = $('gndSweepEnd').disabled = Boolean(sweep);
    }

    function animate(time) {
      animationId = 0;
      if (!flow || !isFieldActive() || isSolverJobRunning()) {
        lastTime = 0;
        return;
      }
      const dt = lastTime ? Math.min(0.08, (time - lastTime) / 1000) : 1 / 60;
      lastTime = time;
      if (sweep) {
        const fs = activeFieldSnapshots();
        const curPos = position == null ? sweep.start : position;
        if (fs && getMissingLazyIndices(fs, curPos).length > 0) {
          ensureLazyFramesForPos(fs, curPos);
          return;
        }
        // Hold phase constant so the frequency response is directly comparable.
        sweep.elapsed += dt;
        const t = sweep.elapsed / sweep.duration;
        if (t >= 1) setCursorIndex(sweep.end);
        else {
          position = sweep.start + (sweep.end - sweep.start) * t;
          // A camera or settings change already queued a full redraw this frame.
          if (paintId) {
            cancelAnimationFrame(paintId);
            paintId = 0;
          }
          renderFieldCanvas(dt);
        }
        return;
      }
      flow.advancePhase(dt);
      if (flow.mode !== 'none') engine.paintMotion(ctx => flow.draw(ctx, dt));
      showPhase();
      if (playing) animationId = requestAnimationFrame(animate);
    }

    function positionConsoleToggle() {
      const button = $('btnGndToggleConsole');
      if (!button) return;
      // The standard layout can hide the entire field settings dock.
      const title = expanded && !document.body?.classList?.contains('wb-standard')
        ? $('gndMapPane')?.querySelector?.('.gnd-result-title') : null;
      if (title) {
        if (button.parentElement !== title) title.append(button);
      } else {
        const anchor = expanded ? $('gndResultName') : $('gndViewTabs');
        if (button.nextElementSibling !== anchor) anchor?.before?.(button);
      }
    }

    function setConsoleCollapsed(collapsed) {
      gndState.consoleCollapsed = collapsed;
      const wbBody = $('gndWbBody');
      if (wbBody && wbBody.classList) wbBody.classList.toggle('left-collapsed', collapsed);
      const btnToggle = $('btnGndToggleConsole');
      if (btnToggle) {
        positionConsoleToggle();
        btnToggle.textContent = collapsed ? '展开控制台' : '收起控制台';
        btnToggle.setAttribute('aria-expanded', String(!collapsed));
      }
    }

    function setKpiCollapsed(collapsed) {
      const panel = $('gndWorkbenchPanel');
      if (panel) panel.classList.toggle('kpi-collapsed', Boolean(collapsed));
      const btn = $('btnGndToggleKpi');
      if (btn) {
        btn.textContent = collapsed ? '展开指标' : '收起指标';
        btn.setAttribute('aria-expanded', String(!collapsed));
      }
      scheduleField();
    }

    function setPortsPaneCollapsed(collapsed) {
      const pane = $('gndConsolePane');
      if (!pane) return;
      const isCollapsed = Boolean(collapsed);
      pane.classList.toggle('is-collapsed', isCollapsed);
      const btn = $('btnGndTogglePorts');
      if (btn) {
        btn.textContent = isCollapsed ? '展开' : '收起';
        btn.setAttribute('aria-expanded', String(!isCollapsed));
      }
      if (isCollapsed && $('gndMapPane')?.classList.contains('is-collapsed')) {
        setMiniMapCollapsed(false);
      }
      scheduleField();
    }

    function setMiniMapCollapsed(collapsed) {
      const map = $('gndMapPane');
      if (!map || expanded) return;
      const isCollapsed = Boolean(collapsed);
      map.classList.toggle('is-collapsed', isCollapsed);
      const btn = $('btnGndToggleMiniMap');
      if (btn) {
        btn.textContent = isCollapsed ? '展开' : '收起';
        btn.setAttribute('aria-expanded', String(!isCollapsed));
      }
      if (isCollapsed && $('gndConsolePane')?.classList.contains('is-collapsed')) {
        setPortsPaneCollapsed(false);
      }
      scheduleField();
    }

    function leaveField() {
      cancelScheduledPaint();
      stopAnimation();
      sweep = null;
      position = null;
      placing = false;
    }

    function expandField(value) {
      expanded = value;
      const pane = $('gndMapPane');
      const wbBody = $('gndWbBody');
      if (wbBody && wbBody.classList) wbBody.classList.toggle('field-expanded', expanded);
      const btnExpand = $('btnGndExpand');
      if (btnExpand) {
        btnExpand.textContent = expanded ? '返回曲线' : '展开场图';
        if (typeof btnExpand.setAttribute === 'function') {
          btnExpand.setAttribute('aria-expanded', String(expanded));
        }
      }
      setConsoleCollapsed(expanded);
      if (expanded) {
        if (pane) pane.classList.remove('is-collapsed');
        const btnMini = $('btnGndToggleMiniMap');
        if (btnMini) {
          btnMini.textContent = '收起';
          btnMini.setAttribute('aria-expanded', 'true');
        }
        const host = $('gndChartsHost');
        if (pane && host && host.parentElement && typeof host.parentElement.insertBefore === 'function') {
          host.parentElement.insertBefore(pane, host);
        }
        const freqList = $('gndFrequencyList');
        if (freqList) freqList.selectedIndex = -1;
      } else {
        const wbLeft = $('gndWbLeft');
        if (pane && wbLeft && typeof wbLeft.appendChild === 'function') {
          wbLeft.appendChild(pane);
        }
        if (sweep) setCursorIndex(Math.round(position));
        renderCurveCards();
      }
      scheduleField();
    }

    function resetScale(mode) {
      if (!mode) scalePrefs.clear();
      scaleMode = mode;
      logScale = mode === 'j_a_mm2';
      lockedRange = null;
      const scaleErr = $('gndScaleError');
      if (scaleErr) scaleErr.hidden = true;
    }

    function syncScale(field, mode, refreshUi) {
      const key = (field.delta ? 'delta-' : '') + mode;
      const changed = scaleMode !== key;
      if (scaleMode !== key) {
        if (scaleMode) scalePrefs.set(scaleMode, { logScale, lockedRange });
        resetScale(key);
        if (scalePrefs.has(key)) {
          ({ logScale, lockedRange } = scalePrefs.get(key));
        }
      }
      const range = shownRange = GndField.plotRange(field, logScale, lockedRange);
      field.hm.logScale = range.logScale;
      if (!refreshUi && !changed) return range;
      $('gndAuto').checked = !lockedRange;
      $('gndLog').checked = range.logScale;
      $('gndLog').disabled = field.delta;
      $('gndLinear').checked = !range.logScale;
      $('btnGndScaleApply').disabled = $('gndMax').disabled = !lockedRange;
      $('gndMin').disabled = !lockedRange || field.delta;
      for (const [id, value, label] of [['gndMax', range.max, '上限'], ['gndMin', range.min, '下限']]) {
        const input = $(id);
        const kind = range.logScale ? 'log' : 'linear';
        if (!lockedRange || changed || input.dataset.scale !== kind) {
          input.dataset.scale = kind;
          input.step = 'any';
          input.title = range.logScale ? '输入以 10 为底的指数，例如 -3 表示 10⁻³' : '色标' + label;
          document.querySelector('label[for="' + id + '"]').textContent = label + (range.logScale ? ' 10^' : '');
          input.value = Number((range.logScale ? Math.log10(value) : value).toPrecision(7));
        }
      }
      return range;
    }

    function applyScale() {
      const read = id => logScale ? 10 ** $(id).valueAsNumber : $(id).valueAsNumber;
      const min = read('gndMin'), max = read('gndMax');
      const delta = cachedField && cachedField.delta;
      const error = $('gndScaleError');
      error.hidden = delta ? max > 0 && Number.isFinite(2 * max)
        : max > min && (logScale ? min > 0 && Number.isFinite(max / min) : min >= 0);
      if (!error.hidden) {
        error.textContent = delta ? '差分上限须大于 0' : logScale ? '请输入有效指数，下限指数须小于上限指数' : '须满足 0 ≤ 下限 < 上限';
        return;
      }
      lockedRange = { min: delta ? -max : min, max };
      if (delta) $('gndMin').value = String(-max);
      scheduleField();
    }

    function fmtNoiseMv(value) {
      return value == null || !Number.isFinite(Number(value)) ? '—' : EDS.reading(value, 2) + ' mV';
    }

    function resolveFieldDisplayUnit(maxAbs, voltage) {
      const a = Math.abs(Number(maxAbs) || 0);
      if (voltage) {
        if (a >= 1000) return { scale: 1e-3, unit: 'V' };
        if (a > 0 && a < 0.01) return { scale: 1e3, unit: 'µV' };
        return { scale: 1, unit: 'mV' };
      }
      if (a >= 1000) return { scale: 1e-3, unit: 'kA/mm²' };
      if (a > 0 && a < 0.01) return { scale: 1e3, unit: 'mA/mm²' };
      return { scale: 1, unit: 'A/mm²' };
    }

    function formatColorbarTick(scaledVal) {
      const n = Number(scaledVal);
      if (!Number.isFinite(n)) return '—';
      const a = Math.abs(n);
      if (a < 1e-12) return '0';
      let digits;
      if (a >= 100) digits = 0;
      else if (a >= 10) digits = 1;
      else if (a >= 1) digits = 2;
      else if (a >= 0.01) digits = 3;
      else digits = 4;
      const fixed = n.toFixed(digits);
      if (digits === 0) return fixed === '-0' ? '0' : fixed;
      const trimmed = fixed.replace(/(\.\d*?[1-9])0+$/, '$1').replace(/\.0+$/, '');
      return trimmed === '-0' ? '0' : trimmed;
    }

    function drawLegend(field, range, voltage) {
      const { min, max, logScale } = range;
      const maxAbs = Math.max(Math.abs(min), Math.abs(max), Math.abs(field.peak || 0));
      const { scale, unit } = resolveFieldDisplayUnit(maxAbs, voltage);
      const name = (field.delta ? 'Δ' : '') + (voltage ? '|V|' : '|J|');
      $('gndColorKey').hidden = false;
      const peakText = (field.delta ? '最大绝对差 ' : '峰值 ') + formatColorbarTick((field.peak || 0) * scale) + ' ' + unit;
      updateText('gndPlotPeak', peakText);
      const key = [name, min, max, logScale, !!lockedRange, unit].join('/');
      if (key === legendKey) return;
      legendKey = key;
      updateText('gndMapScale', name + ' [' + unit + ']');
      updateText('gndScaleType', (logScale ? '对数' : '线性') + (lockedRange ? ' · 固定' : ' · 自动'));
      const bar = $('gndScaleBar');
      const tickIntervals = 6;
      while (bar.children.length > tickIntervals + 1) bar.lastElementChild.remove();
      for (let i = 0; i <= tickIntervals; i++) {
        const t = 1 - i / tickIntervals;
        const value = PcbCanvasEngine.levelAt(min, max, logScale, t);
        if (!bar.children[i]) {
          const tick = document.createElement('span');
          bar.appendChild(tick);
        }
        const tickEl = /** @type {HTMLSpanElement} */ (bar.children[i]);
        tickEl.style.top = (100 * i / tickIntervals) + '%';
        const text = formatColorbarTick(value * scale);
        if (tickEl.textContent !== text) tickEl.textContent = text;
        tickEl.title = text + ' ' + unit;
      }
      const stops = [];
      for (let i = 0; i <= 16; i++) {
        const t = 1 - i / 16;
        stops.push('rgb(' + field.ramp(t).join(',') + ')');
      }
      bar.style.background = 'linear-gradient(to bottom,' + stops.join(',') + ')';
    }

    function drawDimensions(ctx) {
      if (!engine.cam.isFitted || engine.viewport.width < 400 || engine.viewport.height < 260) return;
      const [x0, y0, x1, y1] = engine.getBoardBbox();
      const [left, bottom] = engine.worldToScreen(x0, y0);
      const [right, top] = engine.worldToScreen(x1, y1);
      ctx.save();
      ctx.lineWidth = 1;
      ctx.fillStyle = ctx.strokeStyle = getCssToken('--field-warning');
      ctx.font = '12px Consolas, monospace';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      const dimension = (length, mm) => {
        const label = Number(mm.toFixed(3)) + ' mm';
        const gap = ctx.measureText(label).width / 2 + 6;
        if (length < 2 * gap + 20) return;
        ctx.beginPath();
        for (const x of [0, length]) {
          const dir = x ? -1 : 1;
          ctx.moveTo(x, 4);
          ctx.lineTo(x, 31);
          ctx.moveTo(x, 25);
          ctx.lineTo(length / 2 - dir * gap, 25);
          ctx.moveTo(x + dir * 6, 22);
          ctx.lineTo(x, 25);
          ctx.lineTo(x + dir * 6, 28);
        }
        ctx.stroke();
        ctx.fillText(label, length / 2, 25);
      };
      ctx.translate(left, bottom);
      dimension(right - left, x1 - x0);
      ctx.translate(0, top - bottom);
      ctx.rotate(Math.PI / 2);
      dimension(bottom - top, y1 - y0);
      ctx.restore();
    }

    function drawAnnotations(ctx, res, theme, screenVias) {
      const labels = [];
      if (placing) drawTrialSites(ctx);
      drawDimensions(ctx);
      const showPins = $('chkGndPins').checked && engine.viewport.height >= 160;
      if (!showPins && !gndState.previewVias.length) return labels;
      const path = res.curves && res.curves.spatial_profile && res.curves.spatial_profile.path_points_mm;
      ctx.save();
      if (showPins && Array.isArray(path) && path.length >= 2) {
        ctx.strokeStyle = 'rgba(23,40,56,0.58)';
        ctx.lineWidth = 1.2;
        ctx.setLineDash([5, 3]);
        ctx.beginPath();
        path.forEach(([x, y], i) => {
          const [px, py] = engine.worldToScreen(x, y);
          if (i) ctx.lineTo(px, py);
          else ctx.moveTo(px, py);
        });
        ctx.stroke();
        ctx.setLineDash([]);
      }
      const pin = (p, color, label) => {
        const [x, y] = engine.worldToScreen(p.x_mm, p.y_mm);
        const w = ctx.measureText(label).width + 14;
        const h = 18;
        const pos = GndField.placePortLabel(x, y, w, h, engine.viewport, labels, screenVias);
        const ox = x + (pos ? pos[0] : 0);
        const oy = y + (pos ? pos[1] : 0);
        ctx.strokeStyle = color;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, y);
        if (pos) ctx.lineTo(ox + w * 0.5, oy + h * 0.5);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(x, y, 4, 0, 2 * Math.PI);
        ctx.fillStyle = color;
        ctx.fill();
        ctx.strokeStyle = getCssToken('--field-white');
        ctx.lineWidth = 1.7;
        ctx.stroke();
        if (!pos) return;
        labels.push([ox, oy, w, h]);
        ctx.beginPath();
        ctx.rect(ox, oy, w, h);
        ctx.fillStyle = getCssToken('--field-overlay');
        ctx.fill();
        ctx.strokeStyle = color;
        ctx.lineWidth = 0.9;
        ctx.stroke();
        ctx.fillStyle = color;
        ctx.fillText(label, ox + 7, oy + 13);
      };
      ctx.font = 'bold 11px sans-serif';
      ctx.textAlign = 'left';
      if (showPins) {
        if (res.reference_anchor) pin(res.reference_anchor, theme.cool, '0 V');
        (res.aggressors || []).forEach((a, i) => { if (a.enabled) pin(a, theme.warm, '源 ' + (i + 1)); });
        (res.victims || []).forEach((v, i) => { if (v.enabled) pin(v, theme.ink, '敏 ' + (i + 1)); });
      }
      if (Array.isArray(gndState.previewVias) && gndState.previewVias.length > 0) {
        gndState.previewVias.forEach((pv, i) => {
          const [vx, vy] = engine.worldToScreen(pv.x_mm, pv.y_mm);
          ctx.save();
          ctx.beginPath();
          ctx.arc(vx, vy, 7, 0, 2 * Math.PI);
          ctx.setLineDash([3, 2]);
          ctx.strokeStyle = getCssToken('--field-warning');
          ctx.lineWidth = 1.6;
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillStyle = getCssToken('--field-overlay');
          ctx.fillRect(vx + 9, vy - 9, 32, 16);
          ctx.strokeStyle = getCssToken('--field-warning');
          ctx.lineWidth = 1;
          ctx.strokeRect(vx + 9, vy - 9, 32, 16);
          ctx.fillStyle = getCssToken('--field-warning');
          ctx.font = 'bold 11px Consolas, monospace';
          ctx.fillText('V+' + (i + 1), vx + 13, vy + 3);
          labels.push([vx + 9, vy - 9, 32, 16]);
          ctx.restore();
        });
      }
      ctx.restore();
      return labels;
    }

    function syncTrialBar() {
      const bar = $('gndTrialBar');
      const canvas = $('gndFieldCanvas');
      if (canvas) canvas.classList.toggle('is-placing', Boolean(placing));
      if (!bar) return;
      const { viaCount: viaCnt, capCount: capCnt } = portsMod().previewContext(gndState);
      const rs = gndState.returnStudyResult;
      const hasFailedPreview = Boolean(rs && (rs.ok === false || rs.rebuild_required));
      const showBar = Boolean(placing || viaCnt > 0 || capCnt > 0 || hasFailedPreview);
      bar.hidden = !showBar;
      bar.classList.toggle('is-error', hasFailedPreview);
      const hint = $('gndTrialHint');
      if (hint) {
        if (hasFailedPreview && !placing) {
          hint.textContent = '试算失败：' + formatReturnPreviewError(rs);
        } else {
          const edits = [viaCnt && viaCnt + ' 颗地孔', capCnt && capCnt + ' 颗去耦电容'].filter(Boolean).join('、');
          hint.textContent = placing && !gndState.returnStudyBusy && !rs?.field_snapshots
            ? (trialGrid(getDefaultTrialViaSpec())?.allowed.size
              ? '点击绿色网格选择地回流过孔 · 已选 ' + viaCnt + ' 颗'
              : '没有可用孔位，请检查两端地铜、间距和孔径')
            : gndState.returnStudyBusy ? '正在计算补偿前后的回流场…'
            : rs?.field_snapshots ? '已试算 ' + edits + ' · 可切换改前、改后或差分并播放对比'
            : '已选择 ' + edits + '，请运行补偿对比';
        }
      }
      if (hint && viaCnt) {
        hint.textContent += ' · V+' + viaCnt + ' ' + describeTrialVia(gndState.previewVias[viaCnt - 1]);
      }
      const btnRun = $('btnGndTrialRun');
      if (btnRun) {
        btnRun.disabled = Boolean(gndState.returnStudyBusy || gndState.busy || (viaCnt === 0 && capCnt === 0));
        btnRun.textContent = gndState.returnStudyBusy ? '对比计算中…' : '运行补偿对比';
      }
      const btnUndo = $('btnGndTrialUndo');
      if (btnUndo) btnUndo.disabled = Boolean(gndState.returnStudyBusy || viaCnt === 0);
      const btnClear = $('btnGndTrialClear');
      if (btnClear) btnClear.disabled = Boolean(gndState.returnStudyBusy || (viaCnt === 0 && capCnt === 0 && !gndState.returnStudyResult));
    }

    function showViaInfo() {
      syncTrialBar();
      const info = $('gndViaInfo');
      const v = flow && flow.selectedVia;
      info.hidden = !v;
      info.classList.toggle('is-trial', Boolean(v && v.candidate));
      if (v) {
        const dispAbs = v.barrelAbs != null ? v.barrelAbs : v.abs;
        const dispBase = v.barrelBase != null ? v.barrelBase : v.baseline;
        const pRe = v.abs > 1e-6 ? v.re : (v.barrelRe != null ? v.barrelRe : v.re);
        const pIm = v.abs > 1e-6 ? v.im : (v.barrelIm != null ? v.barrelIm : v.im);
        const phase = Math.atan2(pIm, pRe) * 180 / Math.PI;
        const currents = gndState.fieldView === 'before' ? [dispAbs] : [dispBase, dispAbs];
        const sharePct = v.barrelSharePct != null ? v.barrelSharePct : (dispAbs * 100);
        const tapNote = (v.barrelAbs != null && Math.abs(v.barrelAbs - v.abs) > 1e-4)
          ? (' · 本层净汇流 ' + EDS.currents([v.abs]))
          : '';
        $('gndViaDetails').textContent = (v.candidate ? '候选孔' : '地孔') + ' (' + v.x_mm.toFixed(2) + ', ' + v.y_mm.toFixed(2)
          + ') mm · ' + v.other.map(formatLayerDisplay).join(' / ') + ' · 孔筒分流 '
          + EDS.currents(currents, ' → ') + ' · 过孔分担 ' + fmtNum(sharePct, 2) + '%' + tapNote
          + (dispAbs > 1e-10 ? ' ∠' + phase.toFixed(1) + '°' : '');
      } else {
        $('gndViaDetails').textContent = $('gndViaDirection').textContent = '';
      }
    }

    function resolveFocusGndNet(res) {
      return (res && res.gnd_net)
        || ($('gndNetSelect') && $('gndNetSelect').value)
        || (gndState.ident && gndState.ident.primary_gnd_net)
        || 'GND';
    }

    function collectFocusComponentRefs(res) {
      const refs = new Set();
      const pushRef = (r) => {
        const s = String(r || '').trim();
        if (s) refs.add(s);
      };
      (gndState.aggressors || []).forEach((a) => { if (a && a.enabled) pushRef(a.refdes); });
      (gndState.victims || []).forEach((v) => { if (v && v.enabled) pushRef(v.refdes); });
      if (res) {
        (res.aggressors || []).forEach((a) => { if (a && a.enabled) pushRef(a.refdes); });
        (res.victims || []).forEach((v) => { if (v && v.enabled) pushRef(v.refdes); });
        if (res.reference_anchor) pushRef(res.reference_anchor.refdes);
      }
      if (gndState.ident && gndState.ident.reference_anchor) {
        pushRef(gndState.ident.reference_anchor.refdes);
      }
      for (const map of [gndState.capOverridesNf, gndState.capEsrOverridesMohm, gndState.capEslOverridesNh]) {
        if (map && typeof map === 'object') {
          Object.keys(map).forEach(pushRef);
        }
      }
      return Array.from(refs).sort();
    }

    // Only the workbench owns frequency, phase, annotations and trial selection.
    function renderFieldCanvas(frameDt = 0) {
      if (!isFieldActive()) { stopAnimation(); return; }
      const canvas = $('gndFieldCanvas');
      $('gndProbe').hidden = true;
      const scene = currentPcbScene();
      const dt = sweep && Number.isFinite(frameDt) ? frameDt : 0;
      // Keep the slider and physical fields at display cadence. Text, tick labels
      // and via readouts need not cause a full layout on every animation frame.
      const refreshUi = !dt || sweep.elapsed >= sweep.nextReadout;
      if (sweep && refreshUi) sweep.nextReadout = sweep.elapsed + 1 / 15;
      const plot = prepareField(scene, refreshUi);
      const activeRes = (gndState.scanResult && gndState.identifiedToken === state.boardToken)
        ? gndState.scanResult
        : null;
      const focusNet = resolveFocusGndNet(activeRes);
      const viewOptions = {
        profile: 'gnd_field',
        focusNet,
        showReferenceTraces: Boolean($('chkGndRefTraces') && $('chkGndRefTraces').checked),
        showComponentOutlines: Boolean($('chkGndCompOutlines') && $('chkGndCompOutlines').checked),
        focusComponentRefs: collectFocusComponentRefs(activeRes),
        suppressBaseVias: !$('chkGndVias').checked,
      };
      const palette = GndField.getFieldPalette();
      fieldViewport = renderPcbViewport(canvas, {
        layer: gndState.mapLayer,
        theme: palette,
        plot: plot && { ...plot, visible: true, contours: $('chkGndContours').checked },
        highlights: buildGndSearchHighlights(),
        viewOptions,
      });
      if (fieldViewport && plot) paintField(canvas, plot, palette, dt, refreshUi);
      else stopAnimation();
    }

    function prepareField(scene, refreshUi) {
      if (refreshUi) syncMapLayerSelect();
      const res = gndState.scanResult;
      const activeRes = (res && gndState.identifiedToken === state.boardToken) ? res : null;
      const focusNet = resolveFocusGndNet(activeRes);
      const preview = gndState.returnStudyResult;
      const pair = preview && preview.ok && preview.field_snapshots;
      const fs = pair || (res && res.field_snapshots);
      const layer = gndState.mapLayer, mode = gndState.mapMode;
      const pos = position == null ? gndState.cursorIndex : position;
      const freqs = (res && res.frequencies_hz) || [];
      if (refreshUi) syncFrequencyList(freqs, pos);
      const slider = $('gndFrequency');
      slider.disabled = !freqs.length;
      slider.max = String(Math.max(0, freqs.length - 1));
      slider.value = pos;
      const view = gndState.fieldView = pair ? gndState.fieldView : 'before';
      $('btnGndCompareSweep').hidden = !pair;
      $('btnGndCompareSweep').disabled = $('btnGndSweep').disabled;
      updateText('btnGndCompareSweep', sweep ? '停止对比' : '播放对比');
      const delta = view === 'delta';
      const voltage = mode === 'v_mv';
      $('gndMapModeSelect').dataset.term = voltage ? 'v_bounce' : 'j_mag';
      if ($('gndMapLayerSelect').value !== layer) $('gndMapLayerSelect').value = layer || '';
      /** @type {NodeListOf<HTMLButtonElement>} */ ($('gndCompare').querySelectorAll('[data-field-view]')).forEach(btn => {
        const key = btn.dataset.fieldView;
        btn.disabled = key !== 'before' && !pair;
        btn.classList.toggle('active', key === view);
        btn.setAttribute('aria-pressed', String(key === view));
        if (key === 'delta') {
          btn.dataset.term = voltage ? 'delta_v' : 'delta_j';
          const label = voltage ? 'Δ|V|' : 'Δ|J|';
          if (btn.textContent !== label) btn.textContent = label;
        }
      });
      const overlayMode = $('gndVectorMode').value;
      $('chkGndVias').disabled = !scene;
      $('btnGndPlaceVia').setAttribute('aria-pressed', String(placing));
      const layerReady = fs && fs.grid && fs.grid.cells[layer] && fs.grid.cells[layer].length;
      $('gndVectorMode').disabled = !layerReady;
      syncViaButton();
      const missingLazy = fs && fs.grid && layerReady ? getMissingLazyIndices(fs, pos) : [];
      if (missingLazy.length > 0) {
        ensureLazyFramesForPos(fs, pos);
        const f0 = freqs[Math.floor(pos)];
        const f1 = freqs[Math.ceil(pos)];
        const frac = pos - Math.floor(pos);
        const hz = f0 > 0 ? f0 * Math.pow((f1 || f0) / f0, frac) : (f1 || 0) * frac;
        const isStillLoading = Boolean(lazyFrameLoad.loading);
        const statusShort = isStillLoading
          ? '加载场图中…'
          : (lazyFrameLoad.errorPermanent ? '缓存已过期' : '加载失败');
        const statusLong = isStillLoading
          ? '正在按需加载该频点场图…'
          : (lazyFrameLoad.errorMessage || '该频点场图加载失败');
        if (refreshUi) {
          const readoutLabel = (freqs.length ? formatFreqFull(hz) + ' · ' : '') + statusShort;
          slider.setAttribute('aria-valuetext', readoutLabel);
          updateText('gndMapReadout', readoutLabel);
          syncLazyLoadingUi(isStillLoading, lazyFrameLoad.errorMessage);
        }
        if (cachedField && currentSource === fs && cachedField.layer === layer
            && cachedField.mode === mode && cachedField.view === view) {
          const prevRange = syncScale(cachedField, mode, false);
          return {
            hm: cachedField.hm, net: res.gnd_net, fieldArr: cachedField.values, mode, opacity: 1,
            vmin: prevRange.min, vmax: prevRange.max, colorRamp: cachedField.ramp,
            unit: voltage ? 'mV' : 'A/mm²',
            field: cachedField, hz, overlayMode,
          };
        }
        if (refreshUi) {
          updateText(
            'gndResultName',
            [focusNet, gndState.mapLayer ? formatLayerDisplay(gndState.mapLayer) : '', statusLong]
              .filter(Boolean)
              .join('  /  '),
          );
        }
        return null;
      }
      if (fs && fs.lazy_frames && fs.scan_id) {
        ensureLazyFramesForPos(fs, pos);
      }
      const key = [pos, layer, mode, view, position != null].join('|');
      if (fs !== currentSource || !cachedField || cachedField.key !== key) {
        const field = fs && fs.grid
          ? (layerReady ? GndField.read(fs, layer, pos, mode, view, sweep?.cache) : null)
          : GndField.legacy(fs, layer, pos, mode);
        if (field) {
          field.hm.scrubbing = position != null;
          field.hm.streaming = Boolean(gndState.scanRun || res?.partial);
        }
        cachedField = field && { ...field, key, layer, mode, view };
        currentSource = fs;
      }
      const field = cachedField;
      if (!res || !field || !freqs.length || gndState.identifiedToken !== state.boardToken) {
        leaveField();
        flow = null;
        $('gndPhase').textContent = '—';
        $('gndMapReadout').textContent = '—';
        if (scene && state.boardToken) {
          const previewStatus = gndState.scanRun
            ? '正在求解地回流场…'
            : gndState.busy
              ? '正在自动识别端口…'
              : (activeRes ? '本层没有回流场数据' : '地平面铜皮预览 · 扫描后显示回流场');
          updateText(
            'gndResultName',
            [focusNet, gndState.mapLayer ? formatLayerDisplay(gndState.mapLayer) : '', previewStatus]
              .filter(Boolean)
              .join('  /  '),
          );
        } else {
          updateText('gndResultName', !state.boardToken ? '回流场' : gndState.scanRun
            ? '正在求解地回流场…' : gndState.busy ? '正在自动识别端口…' : res ? '本层没有回流场数据' : '扫描后显示回流场');
        }
        $('gndColorKey').hidden = true;
        $('gndMapLegend').textContent = $('gndPlotPeak').textContent = '';
        $('btnGndSweep').disabled = $('gndPhaseAngle').disabled = $('btnGndMotion').disabled = true;
        $('gndViaInfo').hidden = true;
        return null;
      }
      const { hm } = field;
      const range = syncScale(field, mode, refreshUi);
      if (refreshUi) drawLegend(field, range, voltage);
      const f0 = freqs[Math.floor(pos)], f1 = freqs[Math.ceil(pos)];
      const frac = pos - Math.floor(pos);
      const hz = f0 > 0 ? f0 * Math.pow(f1 / f0, frac) : f1 * frac;
      if (refreshUi) {
        const label = field.legacy ? '旧快照 ' + field.legacy : (frac ? '插值 ' : '') + formatFreqFull(hz);
        slider.setAttribute('aria-valuetext', label);
        updateText('gndMapReadout', label);
        const warning = fs.diagnostic_only ? '仅诊断 · ' : !scene ? '网格预览 · ' : '';
        const source = (res.aggressors || []).find(a => a.enabled);
        // Both field frames and profiles are solved with unit current, independent of I_pk.
        const name = (source ? (source.label || source.id) + ' · ' : '') + '1 A 注入';
        const resultName = [res.gnd_net, formatLayerDisplay(layer), voltage ? '地电位幅值' : '电流密度', name];
        updateText('gndResultName', resultName.filter(Boolean).join('  /  '));
        const legend = [];
        if (delta) legend.push('青色下降，橙色上升');
        if (field.legacy) legend.push('旧快照无相位');
        else {
          if (overlayMode !== 'none') legend.push((delta ? '改后' : '') + (hz ? '瞬时电流 Re[J exp(jφ)]' : '直流电流'));
          if (field.vias.length) legend.push('单击地孔查看分流和方向');
          if (hm.dx_mm) legend.push('网格 ' + Number(hm.dx_mm.toPrecision(4)) + ' mm');
        }
        updateText('gndMapLegend', warning + legend.join('　│　'));
      }
      return {
        hm, net: res.gnd_net, fieldArr: field.values, mode, opacity: 1,
        vmin: range.min, vmax: range.max, colorRamp: field.ramp,
        unit: voltage ? 'mV' : 'A/mm²',
        field, hz, overlayMode,
      };
    }

    function paintField(canvas, plot, palette, dt, refreshUi) {
      if (!plot || document.hidden || !isFieldActive()) {
        stopAnimation();
        $('gndViaInfo').hidden = true;
        return;
      }
      const { field, hz, overlayMode } = plot;
      if (!flow) flow = new GndField.Flow();
      flow.setField(engine, field, hz > 0, overlayMode, selectedVia, palette);
      const ctx = canvas.getContext('2d');
      const probe = flow.selectedVia;
      flow.labels = drawAnnotations(ctx, gndState.scanResult, palette, probe ? [probe] : []);
      if (probe) {
        flow.drawViaSelection(ctx);
        flow.labels.push([probe.x - 10, probe.y - 10, 20, 20]);
      }
      const dynamic = !field.legacy && (overlayMode !== 'none' || probe?.abs > 1e-10);
      const phaseEnabled = dynamic && hz > 0;
      const canPlay = phaseEnabled || (dynamic && overlayMode === 'stream');
      if (refreshUi) {
        $('gndPhaseAngle').disabled = !phaseEnabled || Boolean(sweep);
        $('btnGndMotion').disabled = !canPlay || Boolean(sweep);
        updateText('btnGndMotion', (canPlay && playing && !sweep ? '暂停' : '播放')
          + (hz || overlayMode !== 'stream' ? '相位' : '流线'));
        showPhase();
        showViaInfo();
      }
      const solverBusy = isSolverJobRunning();
      const run = !sweep && playing && canPlay && !solverBusy;
      // Keep the reference phase fixed during frequency playback, but advect
      // existing arrows through the interpolated current instead of reseeding.
      engine.paintMotion(overlayMode === 'none' ? null : ctx => flow.draw(ctx, dt), canvas);
      if ((sweep || run) && !solverBusy) {
        if (!animationId) animationId = requestAnimationFrame(animate);
      } else stopAnimation();
    }

    function pickVia(x, y) {
      if (!flow || !isFieldActive()) return false;
      if (engine.wasRecentDrag()) return true;
      if (placing) {
        const via = trialGrid(getDefaultTrialViaSpec())?.at(...engine.screenToWorld(x, y));
        if (!via || gndState.returnStudyBusy) {
          showBanner('请选择绿色高亮区域，孔位将吸附到网格中心。', 'warn');
          return true;
        }
        selectedVia = null;
        gndState.returnStudyResult = null;
        renderReturnPreviewStrip();
        gndState.previewVias.push(via);
        renderPortList();
        syncTrialBar();
      } else {
        const old = selectedVia;
        selectedVia = flow.nearestVia(x, y)?.id ?? null;
        if (old === null && selectedVia === null) return false;
      }
      scheduleField();
      return true;
    }

    let fieldBound = false;
    let fieldFit = null;
    let disposeFieldViewport = null;
    let fieldVisibilityHandler = null;
    let frequencyListObserver = null;
    let fieldCanvasObserver = null;
    let fieldObserversAttached = false;
    let gndSearchCtrl = null;
    /** @type {{ kind: string, name: string, boardToken: string } | null} */
    let gndSearchHighlight = null;

    function buildGndSearchHighlights() {
      if (!gndSearchHighlight || gndSearchHighlight.boardToken !== (state.boardToken || '')) {
        return {};
      }
      if (gndSearchHighlight.kind === 'net') {
        return { copperNets: [gndSearchHighlight.name] };
      }
      return {
        components: [{ ref: gndSearchHighlight.name, label: gndSearchHighlight.name, active: true, priority: 10 }],
      };
    }

    function handleFieldAction(action) {
      if (action === 'open_search') {
        if (gndSearchCtrl) gndSearchCtrl.open();
        return;
      }
      if (action === 'clear_selection') {
        if (gndSearchHighlight) {
          gndSearchHighlight = null;
          scheduleField();
        }
      }
    }

    function attachFieldObservers() {
      if (!fieldBound || fieldObserversAttached) return;
      fieldObserversAttached = true;
      const canvas = $('gndFieldCanvas');
      if (canvas && fieldFit) {
        disposeFieldViewport = bindPcbViewport(canvas, scheduleField, fieldFit, handleFieldAction);
      }
      if (typeof document !== 'undefined' && fieldVisibilityHandler) {
        document.addEventListener('visibilitychange', fieldVisibilityHandler);
      }
      if (frequencyListObserver) {
        const list = $('gndFrequencyList');
        if (list) frequencyListObserver.observe(list);
      }
      if (fieldCanvasObserver) {
        const canvasInner = $('gndFieldCanvas')?.parentElement;
        if (canvasInner) fieldCanvasObserver.observe(canvasInner);
      }
    }

    function detachFieldObservers() {
      if (!fieldObserversAttached) return;
      fieldObserversAttached = false;
      if (typeof disposeFieldViewport === 'function') {
        disposeFieldViewport();
        disposeFieldViewport = null;
      }
      if (gndSearchCtrl && typeof gndSearchCtrl.close === 'function') {
        gndSearchCtrl.close(false);
      }
      if (typeof document !== 'undefined' && fieldVisibilityHandler) {
        document.removeEventListener('visibilitychange', fieldVisibilityHandler);
      }
      if (frequencyListObserver) frequencyListObserver.disconnect();
      if (fieldCanvasObserver) fieldCanvasObserver.disconnect();
    }

    function bindField() {
      engine = getPcbCanvasEngine();
      const canvas = $('gndFieldCanvas');
      fieldFit = () => { engine.resetView(); scheduleField(); };
      $('btnGndFit').addEventListener('click', fieldFit);
      const gndSearchApi = (typeof EDS !== 'undefined' && EDS && EDS.CanvasSearch)
        || (typeof globalThis !== 'undefined' && globalThis.__EDS_CANVAS_SEARCH__)
        || null;
      if (gndSearchApi && typeof gndSearchApi.create === 'function') {
        gndSearchCtrl = gndSearchApi.create({
          id: 'gndCanvasSearch',
          getTrigger: () => $('btnGndSearch'),
          getEngine: () => engine,
          onSelect: (item) => {
            if (!item || !engine) return;
            gndSearchHighlight = {
              kind: item.kind,
              name: item.name,
              boardToken: state.boardToken || '',
            };
            if (typeof engine.focusPoint === 'function') {
              engine.focusPoint(item.xMm, item.yMm, item.spanMm);
            }
            if (typeof engine.setHighlights === 'function') {
              engine.setHighlights(buildGndSearchHighlights());
            }
            scheduleField();
          },
        });
      }
      if ($('btnGndSearch')) {
        $('btnGndSearch').addEventListener('click', () => {
          if (gndSearchCtrl) gndSearchCtrl.toggle();
        });
      }
      $('btnGndCompareSweep').addEventListener('click', () => $('btnGndSweep').click());
      $('btnGndNoise').addEventListener('click', () => {
        gndState.group3Sub = 'spectrum';
        expandField(false);
        setViewMode('group3');
      });
      $('btnGndExpand').addEventListener('click', () => expandField(!expanded));
      const findHoveredVia = (px, py) => {
        const res = gndState.scanResult;
        const gndNet = (res && res.gnd_net) || 'GND';
        const via = flow?.nearestVia(px, py);
        if (via) {
          const kindLabel = via.candidate ? '候选地回流过孔' : 'GND 回流过孔';
          const dispI = via.barrelAbs != null ? via.barrelAbs : via.abs;
          const shareTxt = via.barrelSharePct != null ? (' (' + fmtNum(via.barrelSharePct, 1) + '%)') : '';
          return kindLabel + ' (' + gndNet + ') · ' + EDS.currents([dispI]) + shareTxt + ' · ('
            + Number(via.x_mm).toFixed(2) + ', ' + Number(via.y_mm).toFixed(2) + ') mm'
            + (via.id === selectedVia ? '' : ' · 单击查看方向');
        }
        const scene = typeof currentPcbScene === 'function' ? currentPcbScene() : null;
        if (scene && Array.isArray(scene.vias) && engine && typeof engine.worldToScreen === 'function' && typeof engine.screenToWorld === 'function') {
          const [wx, wy] = engine.screenToWorld(px, py);
          const scale = Math.max(1e-6, (engine.cam && engine.cam.scale) || 1);
          const tolMm = 6 / scale;
          const activeVias = typeof engine.getActiveLayerVias === 'function'
            ? engine.getActiveLayerVias()
            : scene.vias;
          let best = null;
          let bestDist = 6;
          for (let i = 0; i < activeVias.length; i += 1) {
            const sv = activeVias[i];
            if (sv == null || sv.x == null || sv.y == null) continue;
            const vx = Number(sv.x);
            const vy = Number(sv.y);
            if (Math.abs(vx - wx) > tolMm || Math.abs(vy - wy) > tolMm) continue;
            if (typeof engine._viaOnActiveLayer === 'function' && !engine._viaOnActiveLayer(sv)) continue;
            const [sx, sy] = engine.worldToScreen(vx, vy);
            const d = Math.hypot(sx - px, sy - py);
            if (d < bestDist) { bestDist = d; best = sv; }
          }
          if (best) {
            const netName = String(best.net || '').trim();
            const isGnd = netName && gndNet && netName.toUpperCase() === String(gndNet).toUpperCase();
            const kindLabel = isGnd ? 'GND 回流过孔' : '异网/信号过孔';
            return kindLabel + (netName ? ' (' + netName + ')' : '') + ' · ('
              + Number(best.x).toFixed(2) + ', ' + Number(best.y).toFixed(2) + ') mm';
          }
        }
        return '';
      };

      const probe = $('gndProbe');
      canvas.addEventListener('mouseleave', () => { probe.hidden = true; });
      canvas.addEventListener('mousemove', ev => {
        const pt = !ev.buttons && samplePcbViewport(fieldViewport, ev, { hitTest: false });
        if (!pt) { probe.hidden = true; return; }
        const viaTip = findHoveredVia(pt.px, pt.py);
        if (viaTip) {
          probe.hidden = false;
          probe.textContent = viaTip;
          return;
        }
        if (!Number.isFinite(pt.val)) {
          probe.hidden = true;
          return;
        }
        probe.hidden = false;
        const coords = expanded ? '(' + pt.xMm.toFixed(2) + ', ' + pt.yMm.toFixed(2) + ') mm    ' : '';
        const delta = gndState.fieldView === 'delta';
        const voltage = gndState.mapMode === 'v_mv';
        const refMax = shownRange ? Math.max(Math.abs(shownRange.min), Math.abs(shownRange.max)) : Math.abs(pt.val);
        const { scale, unit } = resolveFieldDisplayUnit(refMax, voltage);
        const isHot = !placing && !delta && shownRange && Math.abs(shownRange.max) > 0
          && Math.abs(pt.val) >= Math.abs(shownRange.max) * 0.65;
        const hotTip = isHot ? ' · 点击「尝试补偿地回流过孔」评估此处的分流效果' : '';
        probe.textContent = coords + (delta ? 'Δ ' : '') + (delta && pt.val > 0 ? '+' : '')
          + formatColorbarTick(pt.val * scale) + ' ' + unit + hotTip;
      });
      canvas.addEventListener('click', ev => {
        const pt = samplePcbViewport(fieldViewport, ev, { hitTest: false });
        if (pt) pickVia(pt.px, pt.py);
      });
      for (const id of [
        'chkGndContours', 'chkGndVias', 'chkGndPins',
        'chkGndRefTraces', 'chkGndCompOutlines',
        'gndVectorMode', 'gndSweepStart', 'gndSweepEnd',
      ]) {
        if ($(id)) $(id).addEventListener('change', scheduleField);
      }
      $('gndFrequencyList').addEventListener('change', ev => setCursorIndex(/** @type {HTMLSelectElement} */ (ev.target).selectedIndex));
      $('btnGndSweep').addEventListener('click', () => {
        if (sweep) {
          setCursorIndex(Math.round(position));
          return;
        }
        const start = $('gndSweepStart').selectedIndex, end = $('gndSweepEnd').selectedIndex;
        if (!flow || start === end) return;
        if (!lazyFrameLoad.errorPermanent) {
          lazyFrameLoad.errorKey = '';
          lazyFrameLoad.errorMessage = '';
        }
        sweep = { start, end, cache: {}, elapsed: 0, nextReadout: 0, duration: Math.max(2, Math.abs(end - start) * 0.3) };
        if (!flow.ac) flow.phase = 0;
        position = start;
        scheduleField();
      });
      $('gndPhaseAngle').addEventListener('input', ev => {
        if (!flow || sweep) return;
        playing = false;
        stopAnimation();
        flow.phase = Number(/** @type {HTMLInputElement} */ (ev.target).value) * Math.PI / 180;
        flow.fresh = true;
        if (flow.mode !== 'none') engine.paintMotion(ctx => flow.draw(ctx, 0));
        showPhase();
        updateText('btnGndMotion', '播放相位');
      });
      for (const id of ['gndLog', 'gndLinear']) {
        $(id).addEventListener('change', () => {
          logScale = $('gndLog').checked;
          if (lockedRange && logScale && lockedRange.min <= 0) {
            lockedRange.min = lockedRange.max / 1000;
          }
          $('gndScaleError').hidden = true;
          scheduleField();
        });
      }
      $('gndAuto').addEventListener('change', ev => {
        lockedRange = /** @type {HTMLInputElement} */ (ev.target).checked || !shownRange ? null : { min: shownRange.min, max: shownRange.max };
        $('gndScaleError').hidden = true;
        scheduleField();
      });
      $('btnGndScaleApply').addEventListener('click', applyScale);
      for (const id of ['gndMax', 'gndMin']) {
        $(id).addEventListener('keydown', ev => { if (ev.key === 'Enter') applyScale(); });
      }
      $('btnGndScaleReset').addEventListener('click', () => {
        resetScale(scaleMode);
        scheduleField();
      });
      $('btnGndMotion').addEventListener('click', () => {
        playing = !playing;
        if (!playing) stopAnimation();
        scheduleField();
      });
      $('btnGndPlaceVia').addEventListener('click', () => toggleViaPlacement());
      if ($('btnGndTrialRun')) {
        $('btnGndTrialRun').addEventListener('click', () => {
          placing = false;
          syncTrialBar();
          runReturnStudyPreview();
        });
      }
      if ($('btnGndTrialUndo')) {
        $('btnGndTrialUndo').addEventListener('click', () => {
          if (gndState.previewVias.length > 0) {
            gndState.previewVias.pop();
            gndState.returnStudyResult = null;
            selectedVia = null;
            renderReturnPreviewStrip();
            renderPortList();
            syncTrialBar();
            scheduleField();
          }
        });
      }
      if ($('btnGndTrialClear')) {
        $('btnGndTrialClear').addEventListener('click', () => {
          const keepPlacing = placing;
          resetReturnStudyPreview();
          placing = keepPlacing;
          syncTrialBar();
          scheduleField();
        });
      }
      if ($('btnGndTrialExit')) {
        $('btnGndTrialExit').addEventListener('click', () => {
          placing = false;
          syncTrialBar();
          scheduleField();
        });
      }
      $('gndCompare').addEventListener('click', ev => {
        if (!(ev.target instanceof HTMLButtonElement)) return;
        if (!ev.target.dataset.fieldView || ev.target.disabled) return;
        gndState.fieldView = ev.target.dataset.fieldView;
        scheduleField();
      });
      $('gndFrequency').addEventListener('keydown', ev => {
        const steps = { ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1 };
        if (!steps[ev.key]) return;
        ev.preventDefault();
        setCursorIndex(gndState.cursorIndex + steps[ev.key]);
      });
      $('gndFrequency').addEventListener('input', ev => {
        sweep = null;
        position = Number(/** @type {HTMLInputElement} */ (ev.target).value);
        if (isFieldActive()) {
          ensureLazyFramesForPos(activeFieldSnapshots(), position, { forceRetry: true });
        }
        scheduleField();
      });
      $('gndFrequency').addEventListener('change', ev => setCursorIndex(Math.round(Number(/** @type {HTMLInputElement} */ (ev.target).value))));
      fieldVisibilityHandler = () => (document.hidden ? stopAnimation() : scheduleField());
      if (typeof ResizeObserver !== 'undefined') {
        const list = $('gndFrequencyList');
        frequencyListObserver = new ResizeObserver(() => {
          const row = list.options[list.selectedIndex];
          if (!row || !list.clientHeight) return;
          // Do not scroll the outer dock when revealing the current solve point.
          const offset = row.getBoundingClientRect().top - list.getBoundingClientRect().top;
          if (offset < 0 || offset + row.offsetHeight > list.clientHeight) {
            list.scrollTop += offset - (list.clientHeight - row.offsetHeight) / 2;
          }
        });
        fieldCanvasObserver = new ResizeObserver(() => {
          if (isFieldActive()) scheduleField();
        });
      }
      fieldBound = true;
      if (gndState.open) attachFieldObservers();
      if (typeof window !== 'undefined') {
        window.addEventListener('pagehide', detachFieldObservers);
      }
    }

    function updateCursorBadge() {
      const badge = $('gndCursorBadge');
      const res = gndState.scanResult;
      if (!badge) return;
      if (!res || !Array.isArray(res.frequencies_hz) || res.frequencies_hz.length === 0) {
        badge.textContent = '游标: --';
        badge.title = '当前同步游标频率';
        return;
      }
      const f = res.frequencies_hz[Math.max(0, Math.min(res.frequencies_hz.length - 1, gndState.cursorIndex))];
      badge.textContent = '游标 f0 = ' + formatFreqFull(f);
      badge.title = badge.textContent;
    }

    function renderCurveCards() {
      const mod = curvesMod();
      if (mod && typeof mod.renderCurveCards === 'function') {
        mod.renderCurveCards(buildGndDeps());
      }
    }

    function setCursorIndex(idx) {
      const res = gndState.scanResult;
      if (!res || !Array.isArray(res.frequencies_hz) || res.frequencies_hz.length === 0) return;
      sweep = null;
      position = null;
      gndState.cursorIndex = Math.max(0, Math.min(res.frequencies_hz.length - 1, Number(idx) || 0));
      if (gndState.scanRun) gndState.scanRun.pinnedHz = res.frequencies_hz[gndState.cursorIndex];
      if (isFieldActive()) {
        ensureLazyFramesForPos(activeFieldSnapshots(), gndState.cursorIndex, { forceRetry: true });
      }
      renderReturnPreviewStrip();
      renderCurveCards();
      scheduleField();
    }

    let gndConsoleTablist = null;
    let gndViewTablist = null;

    function syncGndConsoleTabs() {
      const cTabs = $('gndConsoleTabs');
      if (!cTabs) return;
      if (gndConsoleTablist) {
        gndConsoleTablist.sync((x) => x.getAttribute('data-gtab') === gndState.consoleTab);
        return;
      }
      cTabs.querySelectorAll('[data-gtab]').forEach((x) => {
        const act = x.getAttribute('data-gtab') === gndState.consoleTab;
        x.classList.toggle('active', act);
        x.setAttribute('aria-selected', act ? 'true' : 'false');
        x.setAttribute('tabindex', act ? '0' : '-1');
      });
    }

    function setViewMode(mode) {
      gndState.viewMode = mode || 'grid';
      const tabs = $('gndViewTabs');
      if (tabs) {
        if (gndViewTablist) {
          gndViewTablist.sync((b) => b.getAttribute('data-gview') === gndState.viewMode);
        } else {
          tabs.querySelectorAll('[data-gview]').forEach((b) => {
            const act = b.getAttribute('data-gview') === gndState.viewMode;
            b.classList.toggle('active', act);
            b.setAttribute('aria-selected', act ? 'true' : 'false');
            b.setAttribute('tabindex', act ? '0' : '-1');
          });
        }
      }
      renderCurveCards();
    }

    function renderAll() {
      populateGndNetAndCatalog();
      renderKpis();
      renderPortList();
      renderReturnPreviewStrip();
      syncMapLayerSelect();
      renderCurveCards();
      scheduleField();
      updateRailState();
      setBusy(gndState.busy);
    }

    function runAutoIdentify(opts) {
      if (!state.boardToken) { renderAll(); return Promise.resolve(null); }
      const net = opts?.resetNet ? '' : $('gndNetSelect')?.value || '';
      const pending = gndState.identifyRun;
      if (pending?.board === state.boardToken && pending.net === net) return pending.promise;
      pending?.controller.abort();
      const run = { board: state.boardToken, net, controller: new AbortController() };
      gndState.identifyRun = run;
      run.promise = identifyPorts(run, opts);
      return run.promise;
    }

    async function identifyPorts(run, opts) {
      const o = opts || {};
      const current = () => gndState.identifyRun === run && run.board === state.boardToken;
      const start = Date.now();
      const paint = () => ProgressiveRunner.paint($('gndProgressiveBar'), { elapsed_ms: Date.now() - start }, {
        label: '识别地网络、噪声注入源、敏感端和去耦电容', indeterminate: true,
        onCancel: () => run.controller.abort(),
      });
      setBusy(true, '正在自动识别端口…');
      if ($('gndMeshInfo')) $('gndMeshInfo').textContent = '正在读取端口…';
      if (!gndState.ident) populateGndNetAndCatalog();
      paint();
      const timer = setInterval(paint, 1000);
      let identifiedData = null;
      try {
        const payload = { board_token: run.board, preview: true };
        if (run.net) payload.gnd_net = run.net;
        const data = await bridgeRequest('/api/v1/gnd-return/identify', 'POST', payload,
          { signal: run.controller.signal, timeoutMs: 120000 });
        if (!current() || run.controller.signal.aborted) return null;
        gndState.scanResult = null;
        if (typeof GndCharts !== 'undefined' && GndCharts && typeof GndCharts.resetAll === 'function') {
          GndCharts.resetAll();
        }
        resetScale('');
        resetReturnStudyPreview();
        gndState.identifiedToken = state.boardToken;
        gndState.ident = data;
        const preserveManual = Boolean(o.preserveManual) && gndState.identifiedToken === run.board;
        const prevUserAggs = preserveManual ? new Map(gndState.aggressors.filter(a => a && a.waveform_source === 'user').map(a => [a.port_id, a])) : new Map();
        const prevManualAggs = preserveManual ? gndState.aggressors.filter(a => a && String(a.port_id || '').startsWith('agg_manual_')) : [];
        const prevUserVics = preserveManual ? new Map(gndState.victims.filter(v => v && v.victim_source === 'user').map(v => [v.port_id, v])) : new Map();
        const prevManualVics = preserveManual ? gndState.victims.filter(v => v && String(v.port_id || '').startsWith('vic_manual_')) : [];
        const aggMeta = (data && typeof data.aggressor_meta === 'object' && data.aggressor_meta) || {};
        const vicMeta = (data && typeof data.victim_meta === 'object' && data.victim_meta) || {};
        gndState.aggressors = Array.isArray(data.aggressors)
          ? data.aggressors.map((a) => {
              const merged = Object.assign({}, (a && a.port_id && aggMeta[a.port_id]) || {}, a);
              const prev = a && a.port_id ? prevUserAggs.get(a.port_id) : null;
              if (prev) {
                merged.waveform = prev.waveform;
                merged.current_peak_a = prev.current_peak_a;
                merged.fundamental_mhz = prev.fundamental_mhz;
                merged.rise_time_ns = prev.rise_time_ns;
                merged.enabled = prev.enabled;
                merged.waveform_assumed = false;
                merged.waveform_source = 'user';
                merged.waveform_basis = prev.waveform_basis || '用户手动编辑波形参数';
              }
              return merged;
            })
          : [];
        for (const ma of prevManualAggs) {
          if (!gndState.aggressors.some(x => x.port_id === ma.port_id)) gndState.aggressors.push(ma);
        }
        gndState.victims = Array.isArray(data.victims)
          ? data.victims.map((v) => {
              const merged = Object.assign({}, (v && v.port_id && vicMeta[v.port_id]) || {}, v);
              const prev = v && v.port_id ? prevUserVics.get(v.port_id) : null;
              if (prev) {
                merged.noise_budget_mv = prev.noise_budget_mv;
                merged.enabled = prev.enabled;
                merged.victim_source = 'user';
                merged.victim_basis = prev.victim_basis || '用户手动设定噪声预算';
              }
              return merged;
            })
          : [];
        for (const mv of prevManualVics) {
          if (!gndState.victims.some(x => x.port_id === mv.port_id)) gndState.victims.push(mv);
        }
        gndState.decaps = Array.isArray(data.decaps) ? data.decaps.map((d) => Object.assign({}, d)) : [];
        // Older bridges can return only disabled candidates. Apply defaults
        // once on identification, preserving subsequent manual edits.
        for (const ports of [gndState.aggressors, gndState.victims]) {
          if (ports.length && !ports.some(p => p.enabled)) {
            const best = ports.reduce((a, b) => Number(b.confidence || 0) > Number(a.confidence || 0) ? b : a);
            best.enabled = true;
          }
        }
        gndState.portsDirty = false;
        if ($('gndMeshInfo')) {
          $('gndMeshInfo').textContent =
            '主地 ' + data.primary_gnd_net + ' · 噪声注入源 ' + gndState.aggressors.length +
            ' · 敏感端 ' + gndState.victims.length + ' · 去耦 ' + gndState.decaps.length;
        }
        identifiedData = data;
      } catch (err) {
        if (!current()) return null;
        if ($('gndMeshInfo')) $('gndMeshInfo').textContent = run.controller.signal.aborted ? '已取消端口识别' : '端口识别失败，请重试';
        if (run.controller.signal.aborted) return null;
        showErrorBanner(err, '自动识别地回流噪声端口失败', { onRetry: () => runAutoIdentify(opts) });
        return null;
      } finally {
        clearInterval(timer);
        if (gndState.identifyRun === run) {
          gndState.identifyRun = null;
          ProgressiveRunner.paint($('gndProgressiveBar'), null);
          setBusy(false);
          renderAll();
        }
      }
      if (identifiedData && o.autoScan) {
        await runScan({ forceRefresh: false, triggerSource: 'auto' });
      }
      return identifiedData;
    }

    function renderMeshInfo(grid, cacheHit, requestedDxMm = grid?.dx_mm) {
      if (!$('gndMeshInfo') || !grid) return;
      // The result rounds mesh pitch to four decimals. Show real solver adjustments only.
      const gridAdjusted = Math.abs(grid.dx_mm - requestedDxMm) > 0.00005;
      $('gndMeshInfo').textContent =
        '网格 dx=' + grid.dx_mm + ' mm' + (gridAdjusted ? '（输入 ' + requestedDxMm + ' mm，网格已调整）' : '') +
        ' · GND ' + grid.active_gnd_cells +
        ' 格 · 腔体 ' + grid.active_cavity_cells + ' 格' + (cacheHit ? ' (缓存)' : '');
    }

    // Adaptive anchors and parallel bands may arrive in any order. Accumulate
    // numeric frequency rows cheaply during burst deltas, and build sorted
    // columns once per batch before coalescing DOM/SVG rebuilds into a single rAF.
    const FREQ_BATCH_FIELDS = ['z_self_loop_mohm', 'r_eff_mohm', 'xl_mohm', 'xc_mohm', 'peak_transfer_mohm'];

    function accumulateFrequencyBatch(run, batch) {
      (batch.frequencies_hz || []).forEach((hz, i) => {
        if (!Number.isFinite(hz) || hz < 0) return;
        const row = run.points.get(hz) || {};
        for (const key of FREQ_BATCH_FIELDS) {
          if (Array.isArray(batch[key])) row[key] = batch[key][i];
        }
        run.points.set(hz, row);
      });
      run.done = Math.max(run.done, batch.completed_freqs || run.points.size);
      run.total = Math.max(run.done, batch.total_freqs || run.total);
    }

    function buildPartialScanResult(run) {
      const hz = Array.from(run.points.keys()).sort((a, b) => a - b);
      const column = (key) => hz.map((f) => run.points.get(f)[key]);
      const zSelf = column('z_self_loop_mohm');
      const transfer = column('peak_transfer_mohm');
      const peak = (values) => values.reduce((best, n) =>
        Number.isFinite(n) && (best == null || n > best) ? n : best, null);
      return {
        partial: true, grid: run.grid, gnd_net: run.net, frequencies_hz: hz,
        summary: {
          z_dc_self_mohm: run.points.get(0)?.z_self_loop_mohm,
          z_peak_self_mohm: peak(zSelf), peak_gnd_transfer_z_mohm: peak(transfer),
        },
        curves: {
          impedance_components: { series: [
            { id: 'r_eff', label: 'R(f)', values: column('r_eff_mohm') },
            { id: 'xl', label: 'ωL', values: column('xl_mohm') },
            { id: 'xc', label: '1/(ωC)', values: column('xc_mohm') },
          ] },
          transfer_z: { series: [
            { id: 'self_loop', label: '|Z_loop|', values_mohm: zSelf },
            { id: 'peak_transfer', label: '最大 |Z21|', values_mohm: transfer },
          ] },
        },
      };
    }

    function cancelPendingDeltaRender(run) {
      if (run && run.deltaRafId) {
        if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(run.deltaRafId);
        run.deltaRafId = 0;
      }
    }

    function flushScanDeltaUi(run) {
      if (!run || gndState.scanRun !== run || state.boardToken !== run.boardToken) return;
      run.deltaRafId = 0;
      if (run.meshInfoDirty) {
        run.meshInfoDirty = false;
        renderMeshInfo(run.grid, false, run.requestedDxMm);
      }
      if (run.previewStripDirty) {
        run.previewStripDirty = false;
        renderReturnPreviewStrip();
      }
      if (run.latestProgress) showScanProgress(run, run.latestProgress);
      renderKpis();
      renderCurveCards();
      updateRailState();
      scheduleField();
    }

    function scheduleScanDeltaUi(run) {
      if (typeof requestAnimationFrame !== 'function') {
        flushScanDeltaUi(run);
        return;
      }
      if (run.deltaRafId) return;
      run.deltaRafId = requestAnimationFrame(() => {
        flushScanDeltaUi(run);
      });
    }

    function showScanProgress(run, progress) {
      if (!run.grid && $('gndMeshInfo')) {
        $('gndMeshInfo').textContent = progress.current_detail_zh || progress.current_label_zh || '正在准备网格…';
      }
      ProgressiveRunner.paint($('gndProgressiveBar'), progress, {
        label: run.done ? '扫描中 · 已算 ' + run.done + ' / ' + run.total + ' 个频点' :
          (progress.current_label_zh || '准备地回流网格与端口'), count: '',
        onCancel: () => run.controller.abort(),
      });
    }

    function applyScanDelta(run, delta, progress, batchMeta) {
      const patch = delta.patch || {};
      const meta = batchMeta || progress || {};
      const isLastInBatch = meta.isLastInBatch !== false;
      if (delta.item_key === 'gnd_scan_full') {
        cancelPendingDeltaRender(run);
        run.result = patch;
        return;
      }
      if (delta.item_key === 'mesh_ports') {
        run.grid = patch.grid || patch;
        run.net = patch.gnd_net || run.net;
        run.total = patch.frequencies_hz?.length || run.total;
        run.meshInfoDirty = true;
      } else if (delta.item_key !== 'freq_batch') return;
      if (!run.previewStarted) {
        run.previewStarted = true;
        sweep = position = null;
        gndState.returnStudyResult = null;
        run.previewStripDirty = true;
      }
      if (delta.item_key === 'freq_batch') {
        accumulateFrequencyBatch(run, patch);
      }
      run.latestProgress = progress;
      // Coalesce burst freq_batch deltas: skip DOM/SVG rebuilds until the last delta in the batch.
      if (!isLastInBatch) return;
      const partial = buildPartialScanResult(run);
      gndState.scanResult = partial;
      gndState.cursorIndex = Math.max(0, partial.frequencies_hz.indexOf(run.pinnedHz));
      scheduleScanDeltaUi(run);
    }

    async function runScan(opts) {
      if (gndState.scanRun) return null;
      if (updateScanNotice()) return null;
      const o = opts || {};
      if (!state.boardToken) {
        showBanner('请先在「物理」工作空间读取当前 PCB。', 'warn');
        return null;
      }
      const board = state.boardToken;
      const generation = scanGeneration;
      const needIdentify = Boolean(o.reidentify) || !gndState.ident || gndState.identifiedToken !== board;
      if (needIdentify) {
        const identified = await runAutoIdentify({
          resetNet: !gndState.ident || gndState.identifiedToken !== board,
          autoScan: false,
          preserveManual: o.reidentify ? Boolean(o.preserveManual) : false,
        });
        if (!identified || generation !== scanGeneration || board !== state.boardToken) return null;
      }
      const hasIdentifiedAggs = Array.isArray(gndState.aggressors) && gndState.aggressors.length > 0;
      const hasEnabledAgg = !hasIdentifiedAggs || gndState.aggressors.some((a) => a && a.enabled);
      if (!hasEnabledAgg) {
        expandField(false);
        setConsoleCollapsed(false);
        gndState.consoleTab = 'aggressors';
        syncGndConsoleTabs();
        renderPortList();
        if (o.triggerSource !== 'auto') {
          showBanner('请至少启用一个噪声注入源。', 'warn', {
            actionLabel: '重置识别并扫描',
            onAction: () => {
              hideBanner();
              runScan({ reidentify: true, preserveManual: false, forceRefresh: true });
            },
          });
        }
        return null;
      }
      const guard = o.perfGuard || await PerformanceGuard.confirmBeforeSolve({
        taskLabel: '铜层 GND 频域与噪声扫描',
        dxMm: scanParams().dx_mm,
        triggerSource: o.triggerSource || 'manual',
        onResume: () => generation === scanGeneration && board === state.boardToken
          ? runScan(Object.assign({}, o, { triggerSource: 'manual', perfGuard: undefined })) : null,
      });
      if (!guard.allowed || generation !== scanGeneration || gndState.scanRun || board !== state.boardToken) return null;
      if (updateScanNotice()) return null;
      const settingsRevision = scanSettingsRevision;
      const endPerfTask = o.perfGuard ? () => {} : PerformanceGuard.beginPerfTask(guard);
      abortLazyFrameLoad();
      const body = { ...scanParams(), force_refresh: Boolean(o.forceRefresh) };
      const run = {
        controller: new AbortController(), boardToken: body.board_token, net: body.gnd_net,
        requestedDxMm: body.dx_mm,
        points: new Map(), total: body.n_points, done: 0, result: null,
        deltaRafId: 0, meshInfoDirty: false, previewStripDirty: false, latestProgress: null,
      };
      gndState.scanRun = run;
      const current = () => gndState.scanRun === run && state.boardToken === run.boardToken;
      setBusy(true, guard.performanceMode ? '性能模式 · 2.5D 频域扫描中…' : '2.5D 频域扫描中…');
      try {
        showScanProgress(run, { percent: 0 });
        await ProgressiveRunner.run({
          endpoint: '/api/v1/gnd-return/scan', payload: body, guard, timeoutMs: 60000,
          signal: run.controller.signal,
          onProgress(progress) {
            if (current()) showScanProgress(run, progress);
          },
          onDelta(delta, progress, meta) {
            if (current()) applyScanDelta(run, delta, progress, meta);
          },
          onDone(result, { fromDirect }) {
            if (current()) {
              cancelPendingDeltaRender(run);
              run.result = fromDirect ? result : { ...run.result, ...result };
            }
          },
        });
        if (!current()) return null;
        const data = run.result;
        if (!data?.curves || !Array.isArray(data.frequencies_hz)) throw new Error('未收到完整的频率响应');
        if (!o.keepTrial) resetReturnStudyPreview();
        sweep = null;
        position = null;
        gndState.scanResult = data;
        if (Array.isArray(data.decaps) && body.include_decaps) {
          // The sweep returns only contacts that landed on its grid. Keep
          // unbound parts in the identified inventory when changing pitch.
          const bound = new Map(data.decaps.map(c => [c.refdes, c]));
          const inventory = gndState.ident?.decaps || data.decaps;
          gndState.decaps = inventory.map(c => bound.has(c.refdes)
            ? { ...bound.get(c.refdes) } : { ...c, unbound: true });
          if (gndState.ident) gndState.ident.mounting_deferred = false;
        }
        const waves = (data.time_domain && data.time_domain.waveforms) || [];
        gndState.waveIndex = waves.reduce((best, w, i) => w.peak_abs_mv > waves[best].peak_abs_mv ? i : best, 0);
        gndState.portsDirty = settingsRevision !== scanSettingsRevision;
        updateScanNotice();
        const pinned = data.frequencies_hz.indexOf(run.pinnedHz);
        const defaultIdx = Number(data.markers?.default_cursor_index ?? data.field_snapshots?.default_frame_index ?? 0);
        gndState.cursorIndex = pinned >= 0 ? pinned : defaultIdx;
        renderMeshInfo(data.grid, data.cache_hit, body.dx_mm);
        renderAll();
        return data;
      } catch (err) {
        if (!current()) return null;
        cancelPendingDeltaRender(run);
        if (gndState.scanResult?.partial) {
          gndState.scanResult.stopped = true;
          renderKpis();
          renderCurveCards();
        }
        if (err.cancelled || run.controller.signal.aborted) {
          if ($('gndMeshInfo')) $('gndMeshInfo').textContent = '扫描已停止 · 已算 ' + run.done + ' 个频点';
          showBanner(run.points.size ? '已停止扫描，已完成频点的曲线仍可查看。' : '已停止频域扫描。', 'info');
        } else {
          if ($('gndMeshInfo')) $('gndMeshInfo').textContent = '扫描失败 · 请查看错误信息';
          showErrorBanner(err, '铜层 GND 频域与噪声扫描失败', {
            onRetry: () => runScan(Object.assign({}, opts || {}, { triggerSource: 'manual' })),
          });
        }
        return null;
      } finally {
        endPerfTask();
        cancelPendingDeltaRender(run);
        if (gndState.scanRun === run) {
          gndState.scanRun = null;
          ProgressiveRunner.paint($('gndProgressiveBar'), null);
          setBusy(false);
        }
      }
    }

    function exportCsv() {
      if (updateScanNotice() || gndState.portsDirty || gndState.busy) return;
      const mod = curvesMod();
      if (mod && typeof mod.exportCsv === 'function') {
        mod.exportCsv(buildGndDeps());
      }
    }

    function handleAddPortFromPad() {
      const sel = $('gndAddPadSelect');
      const ident = gndState.ident;
      if (!sel || !ident || !Array.isArray(ident.gnd_pads_catalog)) return;
      const rawVal = String(sel.value || '').trim();
      const idx = rawVal === '' ? NaN : Number(rawVal);
      if (!Number.isInteger(idx) || idx < 0 || idx >= ident.gnd_pads_catalog.length) {
        showBanner('请先在下拉框中选择一个 GND 焊盘。', 'warn');
        return;
      }
      const pad = ident.gnd_pads_catalog[idx];
      if (gndState.consoleTab === 'aggressors') {
        gndState.aggressors.push({
          port_id: 'agg_manual_' + pad.refdes + '_' + pad.pin + '_' + Date.now(),
          label: pad.label + ' 手动注入源',
          kind: 'custom',
          layer: pad.layer,
          x_mm: pad.x_mm,
          y_mm: pad.y_mm,
          refdes: pad.refdes,
          pin: pad.pin,
          associated_net: ident.primary_gnd_net,
          enabled: true,
          waveform: 'trapezoid',
          current_peak_a: 0.5,
          fundamental_mhz: 1.0,
          rise_time_ns: 5.0,
          duty_cycle: 0.5,
          confidence: 1.0,
          confidence_level: 'high',
          waveform_assumed: true,
          waveform_source: 'heuristic_default',
          reason: '手动注入',
        });
      } else if (gndState.consoleTab === 'victims') {
        gndState.victims.push({
          port_id: 'vic_manual_' + pad.refdes + '_' + pad.pin + '_' + Date.now(),
          label: pad.label + ' 手动观测端',
          kind: 'custom',
          layer: pad.layer,
          x_mm: pad.x_mm,
          y_mm: pad.y_mm,
          refdes: pad.refdes,
          pin: pad.pin,
          associated_net: ident.primary_gnd_net,
          enabled: true,
          noise_budget_mv: 15.0,
          confidence: 1.0,
          reason: '手动添加的敏感观测端',
        });
      }
      markScanChanged();
      populateGndNetAndCatalog();
      renderPortList();
    }

    function activate(opts) {
      const o = opts || {};
      const wasOpen = gndState.open;
      gndState.open = true;
      attachFieldObservers();
      if (!wasOpen || o.expandField != null || o.focusSplitNet) expandField(Boolean(o.expandField && !o.focusSplitNet));
      if (state.boardToken) ensureBoardScene(state.boardToken);
      updateRailState();
      syncEmptyState();
      renderAll();
      ensureScan(o);
    }

    function deactivate() {
      if (!gndState.open) return;
      if (typeof hideBanner === 'function') hideBanner();
      gndState.open = false;
      detachFieldObservers();
      abortAllInFlight();
      leaveField();
      fieldViewport = null;
      updateRailState();
      if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
    }

    function open(opts) {
      const o = opts && typeof opts === 'object' ? Object.assign({}, opts) : {};
      if (!o.trigger) o.trigger = o.focusSplitNet ? 'split_link' : 'tools';
      if (typeof Router !== 'undefined' && Router && typeof Router.navigate === 'function') {
        Router.navigate('gnd_return', o);
        return;
      }
      activate(o);
    }

    function ensureScan(o = {}) {
      if (gndState.busy) return;
      const allowAutoScan = Boolean(state.autoAnalyzeOnLoad);
      if (state.boardToken && (!gndState.ident || gndState.identifiedToken !== state.boardToken)) {
        runAutoIdentify({ resetNet: true, autoScan: allowAutoScan });
      } else if (state.boardToken && !gndState.scanResult && !gndState.busy && allowAutoScan) {
        runScan({ forceRefresh: false, triggerSource: 'auto' });
      } else if (o.focusSplitNet && gndState.scanResult) {
        showBanner('已切换至地回流独立面板，可查看 ' + o.focusSplitNet + ' 所在铜层的频域回流收拢曲线。', 'info');
      }
    }

    function close() {
      if (!gndState.open) return;
      if (typeof Router !== 'undefined' && Router && Router.current() === 'gnd_return') {
        Router.navigate(Router.lastWorkspace(), { trigger: 'close' });
        return;
      }
      deactivate();
    }

    function bind() {
      EDS.annotateTerms?.($('gndWorkbenchPanel'));
      bindField();
      const wbBody = $('gndWbBody');
      const wbLeft = $('gndWbLeft');
      if (wbBody && wbLeft && !$('gndSplitHandle') && typeof EDS !== 'undefined' && EDS && typeof EDS.attachSplitter === 'function') {
        const handle = document.createElement('div');
        handle.id = 'gndSplitHandle';
        handle.className = 'eds-splitter eds-splitter-h';
        handle.title = '拖动调整控制台与曲线区宽度（双击恢复默认）';
        handle.setAttribute('aria-label', '调整控制台与曲线区宽度');
        wbLeft.insertAdjacentElement('afterend', handle);
        EDS.attachSplitter(handle, {
          direction: 'horizontal',
          targetEl: wbLeft,
          cssVar: '--gnd-left-w',
          label: '调整控制台与曲线区宽度',
          min: 240,
          max: () => Math.max(320, Math.floor((wbBody.clientWidth || 960) * 0.58)),
          storageKey: 'eds.split.gndLeft',
          onResize: () => {
            scheduleField();
          },
        });
      }
      const consolePane = $('gndConsolePane');
      if (wbLeft && consolePane && !$('gndLeftSplitHandle') && typeof EDS !== 'undefined' && EDS && typeof EDS.attachSplitter === 'function') {
        const vHandle = document.createElement('div');
        vHandle.id = 'gndLeftSplitHandle';
        vHandle.className = 'eds-splitter eds-splitter-v';
        vHandle.title = '拖动调整端口列表与回流场预览高度（双击恢复默认）';
        vHandle.setAttribute('aria-label', '调整端口列表与回流场预览高度');
        consolePane.insertAdjacentElement('afterend', vHandle);
        EDS.attachSplitter(vHandle, {
          direction: 'vertical',
          targetEl: consolePane,
          cssVar: '--gnd-console-h',
          label: '调整端口列表与回流场预览高度',
          min: 96,
          max: () => Math.max(160, Math.floor((wbLeft.clientHeight || 480) - 148)),
          storageKey: 'eds.split.gndConsoleH',
          onResize: () => {
            scheduleField();
          },
        });
      }
      if ($('btnGndToggleKpi')) {
        $('btnGndToggleKpi').addEventListener('click', () => {
          const panel = $('gndWorkbenchPanel');
          setKpiCollapsed(!panel?.classList.contains('kpi-collapsed'));
        });
      }
      if ($('btnGndCloseAdv')) {
        $('btnGndCloseAdv').addEventListener('click', () => {
          const drawer = $('gndAdvSolverDrawer');
          if (drawer) drawer.open = false;
          scheduleField();
        });
      }
      if ($('gndAdvSolverDrawer')) {
        $('gndAdvSolverDrawer').addEventListener('toggle', () => {
          scheduleField();
        });
      }
      if ($('btnGndTogglePorts')) {
        $('btnGndTogglePorts').addEventListener('click', () => {
          const pane = $('gndConsolePane');
          setPortsPaneCollapsed(!pane?.classList.contains('is-collapsed'));
        });
      }
      if ($('btnGndToggleMiniMap')) {
        $('btnGndToggleMiniMap').addEventListener('click', () => {
          const map = $('gndMapPane');
          setMiniMapCollapsed(!map?.classList.contains('is-collapsed'));
        });
      }
      $('btnGndStitch')?.addEventListener('click', () => {
        close();
        Router.navigate('physics');
        toggleStitchDrawer(true);
      });
      for (const id of [
        'gndDxSelect', 'gndFmaxSelect', 'chkGndPlaneCap', 'chkGndDecaps', 'chkGndTraceMutual',
        'gndAdvFminHz', 'gndAdvFmaxHz', 'gndAdvNPoints', 'gndAdvDxMm', 'gndAdvAmbientTempC',
        'gndAdvAntipadClearanceMm', 'gndAdvSweepSolver', 'chkGndAdvIncludeDc', 'chkGndAdvSkinEffect',
        'chkGndAdvInductance', 'chkGndAdvSubtractAntipads',
      ]) {
        const el = $(id);
        if (!el) continue;
        const markChanged = () => {
          const error = markScanChanged();
          if (id === 'chkGndDecaps') renderPortSummary();
          if (!error && !gndState.scanResult && (id === 'gndFmaxSelect' || id === 'gndAdvFmaxHz')) renderCurveCards();
        };
        el.addEventListener('type' in el && el.type === 'number' ? 'input' : 'change', markChanged);
      }
      if (typeof Router !== 'undefined' && Router && typeof Router.registerFullWidth === 'function') {
        Router.registerFullWidth('gnd_return', {
          title: '地回流分析',
          bodyClass: 'gnd-standalone-active',
          activate,
          deactivate,
          isOpen: () => gndState.open,
        });
      }
      if ($('btnGndRunScan')) {
        // The bridge fingerprints the full port and mesh configuration. A change
        // back to a previous configuration can reuse its completed field.
        $('btnGndRunScan').addEventListener('click', () => runScan());
      }
      if ($('btnGndResetPorts')) {
        $('btnGndResetPorts').addEventListener('click', () => {
          return runAutoIdentify({ resetNet: false, autoScan: Boolean(state.autoAnalyzeOnLoad), preserveManual: false });
        });
      }
      if ($('btnGndExportCsv')) {
        $('btnGndExportCsv').addEventListener('click', exportCsv);
      }
      if ($('btnGndToggleConsole')) {
        $('btnGndToggleConsole').addEventListener('click', () => {
          setConsoleCollapsed(!gndState.consoleCollapsed);
          scheduleField();
          if (!expanded) renderCurveCards();
        });
      }
      if ($('gndNetSelect')) {
        $('gndNetSelect').addEventListener('change', () => runAutoIdentify({ resetNet: false, autoScan: Boolean(state.autoAnalyzeOnLoad) }));
      }
      if ($('btnGndAddPort')) {
        $('btnGndAddPort').addEventListener('click', handleAddPortFromPad);
      }
      const cTabs = $('gndConsoleTabs');
      if (cTabs) {
        gndConsoleTablist = typeof EDS !== 'undefined' && EDS && typeof EDS.attachTablist === 'function'
          ? EDS.attachTablist(cTabs, {
            tabSelector: '[data-gtab]',
            isSelected: (x) => x.getAttribute('data-gtab') === gndState.consoleTab,
          })
          : null;
        cTabs.querySelectorAll('[data-gtab]').forEach((b) => {
          b.addEventListener('click', () => {
            gndState.consoleTab = b.getAttribute('data-gtab') || 'aggressors';
            syncGndConsoleTabs();
            renderPortList();
          });
        });
        syncGndConsoleTabs();
      }
      /** @type {NodeListOf<HTMLButtonElement>} */ ($('gndPortSummary')?.querySelectorAll('[data-port-tab]'))?.forEach(btn => {
        btn.addEventListener('click', () => {
          if (expanded) expandField(false);
          setConsoleCollapsed(false);
          /** @type {HTMLButtonElement} */ (cTabs?.querySelector('[data-gtab="' + btn.dataset.portTab + '"]'))?.click();
          const host = $('gndPortListHost');
          if (host) host.scrollTop = btn.id === 'gndActiveCaps' ? /** @type {HTMLElement} */ (host.querySelector('.gnd-via-preview-box'))?.offsetHeight || 0 : 0;
          scheduleField();
        });
      });
      const vTabs = $('gndViewTabs');
      if (vTabs) {
        gndViewTablist = typeof EDS !== 'undefined' && EDS && typeof EDS.attachTablist === 'function'
          ? EDS.attachTablist(vTabs, {
            tabSelector: '[data-gview]',
            isSelected: (b) => b.getAttribute('data-gview') === gndState.viewMode,
          })
          : null;
        vTabs.querySelectorAll('[data-gview]').forEach((b) => {
          b.addEventListener('click', () => setViewMode(b.getAttribute('data-gview') || 'grid'));
        });
      }
      if ($('gndMapLayerSelect')) {
        $('gndMapLayerSelect').addEventListener('change', () => {
          gndState.mapLayer = $('gndMapLayerSelect').value;
          gndState.userPickedLayer = Boolean(gndState.mapLayer);
          $('gndMapLayerSelect').title = gndState.mapLayer ? formatLayerDisplay(gndState.mapLayer) : '选择 GND 铜层';
          scheduleField();
        });
      }
      if ($('gndMapModeSelect')) {
        $('gndMapModeSelect').addEventListener('change', () => {
          gndState.mapMode = $('gndMapModeSelect').value;
          scheduleField();
        });
      }
      if ($('btnGndJumpDc')) {
        $('btnGndJumpDc').addEventListener('click', () => setCursorIndex(0));
      }
      if ($('btnGndJumpRl')) {
        $('btnGndJumpRl').addEventListener('click', () => {
          const mk = gndState.scanResult && gndState.scanResult.markers;
          if (mk && mk.rl_crossover_index != null) setCursorIndex(mk.rl_crossover_index);
        });
      }
      if ($('btnGndJumpRes')) {
        $('btnGndJumpRes').addEventListener('click', () => {
          const peak = portsMod().peakTarget(gndState.scanResult);
          if (peak) setCursorIndex(peak.index);
        });
      }

      Bus.on('theme', scheduleField);
      Bus.on('progressive-job-state', (ev) => {
        if (ev && ev.active) stopAnimation();
        else if (isFieldActive()) scheduleField();
      });

      // Keep in sync when a new board is loaded.
      Bus.on('context', () => {
        if (gndState.identifyRun && gndState.identifyRun.board !== state.boardToken) {
          gndState.identifyRun.controller.abort();
          gndState.identifyRun = null;
          ProgressiveRunner.paint($('gndProgressiveBar'), null);
          setBusy(false);
        }
        if (gndState.scanRun && gndState.scanRun.boardToken !== state.boardToken) {
          cancelPendingDeltaRender(gndState.scanRun);
          gndState.scanRun.controller.abort();
          gndState.scanRun = null;
          ProgressiveRunner.paint($('gndProgressiveBar'), null);
          setBusy(false);
        }
        if (!state.boardToken && $('gndMeshInfo')) $('gndMeshInfo').textContent = '';
        if (gndState.identifiedToken !== state.boardToken) {
          abortLazyFrameLoad();
          abortReturnStudyPreview();
          gndState.ident = null;
          gndState.aggressors = [];
          gndState.victims = [];
          gndState.decaps = [];
          renderPortSummary();
        }
        if (gndState.layerBoardToken !== (state.boardToken || null)) {
          gndState.layerBoardToken = state.boardToken || null;
          gndState.userPickedLayer = false;
          gndState._lastScanLayerRes = null;
          gndState.mapLayer = '';
        }
        if (gndState.identifiedToken !== state.boardToken && gndState.scanResult) {
          gndState.scanResult = null;
          resetReturnStudyPreview();
          cachedField = currentSource = flow = null;
          stopAnimation();
        }
        if (gndState.open && state.boardToken && gndState.identifiedToken !== state.boardToken && !gndState.busy) {
          syncEmptyState();
          setBusy(gndState.busy);
          ensureBoardScene(state.boardToken);
          syncMapLayerSelect();
          scheduleField();
          runAutoIdentify({ resetNet: true, autoScan: Boolean(state.autoAnalyzeOnLoad) });
        } else if (gndState.open) {
          syncEmptyState();
          syncMapLayerSelect();
          setBusy(gndState.busy);
        } else {
          syncEmptyState();
        }
      });

      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
        EpConfigBus.registerHandler('gnd', {
          domains: ['design_rules', 'power_intent', 'gnd_config'],
          isActive: () => gndState.open,
          onInvalidate: markScanChanged,
          onReload: () => {
            if (!gndState.open || !state.boardToken || gndState.busy) return;
            runScan({ forceRefresh: true });
          },
        });
      }
    }

    function invalidate() {
      abortAllInFlight();
      gndState.portsDirty = true;
      gndState.scanResult = null;
      updateScanNotice();
      cachedField = currentSource = flow = null;
      resetReturnStudyPreview();
    }

    return {
      bind,
      open,
      close,
      invalidate,
      positionConsoleToggle,
      isOpen: () => gndState.open,
      redraw: () => {
        if (isFieldActive()) scheduleField();
      },
      renderFieldCanvas,
      runAutoIdentify,
      runScan,
      setCursorIndex,
    };
  })();
