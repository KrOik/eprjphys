  // ===== Standalone About & Board Utilities Workbench (方案 C) =====
  const AboutWorkbench = (() => {
    const panel = $('aboutWorkbenchPanel');
    const aState = {
      opened: false,
      refreshSeq: 0,
      refreshing: false,
      lastStats: null,
    };

    function getExport3dController() {
      if (typeof AboutExport3D !== 'undefined' && AboutExport3D) return AboutExport3D;
      if (typeof window !== 'undefined' && window.__EPRJ_EXPORT_3D__) return window.__EPRJ_EXPORT_3D__;
      return null;
    }

    function getPanelDrawingController() {
      if (typeof AboutPanelDrawing !== 'undefined' && AboutPanelDrawing) return AboutPanelDrawing;
      if (typeof window !== 'undefined' && window.__EPRJ_PANEL_DRAWING__) return window.__EPRJ_PANEL_DRAWING__;
      return null;
    }

    function getScalePreviewController() {
      if (typeof AboutScalePreview !== 'undefined' && AboutScalePreview) return AboutScalePreview;
      if (typeof window !== 'undefined' && window.__EPRJ_SCALE_PREVIEW__) return window.__EPRJ_SCALE_PREVIEW__;
      return null;
    }

    function isIgnoredNetName(rawNet) {
      const n = String(rawNet || '').trim();
      if (!n) return true;
      if (globalThis.isUnassignedNetName?.(n)) return true;
      return /^(?:nc|no[_-\s]?connect|no[_-\s]?net|unassigned|none|\$)$/i.test(n);
    }

    function countMstEdgesFromPads(padItems) {
      if (!Array.isArray(padItems) || padItems.length === 0) return null;
      const byNet = new Map();
      let sawNetField = false;
      for (let i = 0; i < padItems.length; i += 1) {
        const p = padItems[i];
        if (!p) continue;
        let net = '';
        if (typeof p.getState_Net === 'function') {
          sawNetField = true;
          try { net = String(p.getState_Net() || '').trim(); } catch (_e) { net = ''; }
        } else if ('net' in p || 'netName' in p) {
          sawNetField = true;
          net = String(p.net != null ? p.net : (p.netName || '')).trim();
        }
        if (!net || isIgnoredNetName(net)) continue;
        byNet.set(net, (byNet.get(net) || 0) + 1);
      }
      if (!sawNetField && byNet.size === 0) return null;
      let total = 0;
      for (const cnt of byNet.values()) {
        if (cnt >= 2) total += cnt - 1;
      }
      return total;
    }

    function shouldQueryHostEda() {
      if (typeof hasEda !== 'function' || !hasEda()) return false;
      if (state && state.sample) return false;
      if (state && state.boardToken) {
        return typeof canLocateBoardInEda === 'function' ? Boolean(canLocateBoardInEda()) : Boolean(state.loadedBoardIdentity);
      }
      return true;
    }

    async function probeHostRatlines() {
      if (!shouldQueryHostEda()) return null;
      if (!eda || !eda.pcb_Document || typeof eda.pcb_Document.getRatlines !== 'function') {
        return null;
      }
      try {
        let cursor;
        let pages = 0;
        let reportedTotal = null;
        let itemCount = 0;
        let sawValidPayload = false;
        const seenCursors = new Set();
        while (pages < 50) {
          pages += 1;
          const arg = cursor !== undefined ? { limit: 200, cursor } : { limit: 200 };
          let res;
          try {
            res = await eda.pcb_Document.getRatlines(arg);
          } catch (_eArg) {
            if (pages === 1) res = await eda.pcb_Document.getRatlines();
            else break;
          }
          if (res == null) break;
          if (Array.isArray(res)) {
            sawValidPayload = true;
            itemCount += res.length;
            break;
          }
          if (typeof res === 'number' && Number.isFinite(res)) {
            sawValidPayload = true;
            reportedTotal = Math.max(0, Math.trunc(res));
            break;
          }
          if (typeof res === 'object') {
            if (typeof res.total === 'number' && Number.isFinite(res.total)) {
              sawValidPayload = true;
              reportedTotal = Math.max(0, Math.trunc(res.total));
            }
            const arr = Array.isArray(res.items) ? res.items
              : (Array.isArray(res.data) ? res.data
              : (Array.isArray(res.ratlines) ? res.ratlines
              : (Array.isArray(res.list) ? res.list : null)));
            if (arr) {
              sawValidPayload = true;
              itemCount += arr.length;
            }
            const next = res.nextCursor != null ? res.nextCursor
              : (res.next_cursor != null ? res.next_cursor
              : (res.cursor != null ? res.cursor : null));
            const hasMore = Boolean(
              res.hasMore != null ? res.hasMore
                : (res.has_more != null ? res.has_more : (next != null && next !== '' && next !== cursor))
            );
            if (!hasMore || next == null || next === '' || seenCursors.has(String(next)) || (arr && arr.length === 0)) {
              break;
            }
            seenCursors.add(String(next));
            cursor = next;
            continue;
          }
          break;
        }
        if (!sawValidPayload) return null;
        const unrouted = reportedTotal != null ? Math.max(reportedTotal, itemCount) : itemCount;
        return Math.max(0, Math.trunc(unrouted));
      } catch (_err) {
        return null;
      }
    }

    async function probeHostBoardStats() {
      if (!shouldQueryHostEda()) return null;
      let ctx = null;
      if (typeof readEdaProjectContext === 'function') {
        try {
          ctx = await readEdaProjectContext();
        } catch (_e) {
          ctx = null;
        }
      }
      if (ctx && ctx.probedPcb && !ctx.hasOpenPcb) {
        return null;
      }
      if (state && state.loadedDocumentUuid && ctx && ctx.documentUuid && ctx.documentUuid !== state.loadedDocumentUuid) {
        return null;
      }

      const [padsRes, compsRes, ratlinesRes] = await Promise.allSettled([
        eda.pcb_PrimitivePad && typeof eda.pcb_PrimitivePad.getAll === 'function'
          ? (async () => eda.pcb_PrimitivePad.getAll())()
          : Promise.resolve(null),
        eda.pcb_PrimitiveComponent && typeof eda.pcb_PrimitiveComponent.getAll === 'function'
          ? (async () => eda.pcb_PrimitiveComponent.getAll())()
          : Promise.resolve(null),
        probeHostRatlines(),
      ]);

      const hostPads = padsRes.status === 'fulfilled' && Array.isArray(padsRes.value)
        ? padsRes.value
        : null;
      const hostComps = compsRes.status === 'fulfilled' && Array.isArray(compsRes.value)
        ? compsRes.value
        : null;
      const hostUnrouted = ratlinesRes.status === 'fulfilled' ? ratlinesRes.value : null;
      const hasOpenHostDoc = Boolean(
        (ctx && (ctx.hasOpenPcb || ctx.documentUuid)) ||
        (hostPads && hostPads.length > 0) ||
        (hostComps && hostComps.length > 0) ||
        hostUnrouted != null
      );
      if (!hasOpenHostDoc) return null;

      return {
        boardName: String((ctx && (ctx.boardName || ctx.projectName)) || '').trim(),
        padsCount: hostPads ? hostPads.length : null,
        componentsCount: hostComps ? hostComps.length : null,
        ratlinesTotalFromPads: hostPads ? countMstEdgesFromPads(hostPads) : null,
        ratlinesUnrouted: hostUnrouted,
      };
    }

    function pickDisplayBoardName(scene, summary, hostStats) {
      const cleanName = (raw) => {
        const s = String(raw || '').trim();
        if (!s) return '';
        return typeof edsBaseName === 'function' ? edsBaseName(s) : s;
      };
      const isGeneric = (s) => /^(?:pcb\d*|board\d*|untitled|current_board(?:\.[a-z0-9]+)?)$/i.test(s);

      const candidates = [
        hostStats && hostStats.boardName,
        scene && scene.board_name,
        summary && (summary.board_name || summary.name),
        state && state.filename,
        state && state.vcs && state.vcs.boardPath,
        state && state.projectName,
      ].map(cleanName).filter(Boolean);

      for (let i = 0; i < candidates.length; i += 1) {
        if (!isGeneric(candidates[i])) return candidates[i];
      }
      return candidates[0] || '未加载板卡';
    }

    function computeMergedBoardStats(hostStats) {
      const scene = typeof currentPcbScene === 'function'
        ? currentPcbScene()
        : ((state && state.pcbScene) || null);
      const summary = (state && state.boardSummary) || null;
      const hasBackendBoard = Boolean((state && state.boardToken) || scene || summary);
      const loaded = Boolean(hasBackendBoard || hostStats);

      if (!loaded) {
        return {
          loaded: false,
          title: '未加载板卡',
          metaText: '',
          pads: null,
          ratlinesTotal: null,
          ratlinesUnrouted: null,
        };
      }

      const title = pickDisplayBoardName(scene, summary, hostStats);

      // Dimensions from bbox_mm ([minX, minY, maxX, maxY])
      const bbox = (scene && Array.isArray(scene.bbox_mm) && scene.bbox_mm.length >= 4)
        ? scene.bbox_mm
        : ((summary && Array.isArray(summary.bbox_mm) && summary.bbox_mm.length >= 4) ? summary.bbox_mm : null);
      let dimPart = '';
      if (bbox) {
        const wMm = Math.abs(Number(bbox[2]) - Number(bbox[0]));
        const hMm = Math.abs(Number(bbox[3]) - Number(bbox[1]));
        if (Number.isFinite(wMm) && Number.isFinite(hMm) && wMm > 0 && hMm > 0) {
          dimPart = wMm.toFixed(1) + ' × ' + hMm.toFixed(1) + ' mm';
        }
      }

      // Layer count
      let layersCount = 0;
      if (scene && Array.isArray(scene.layers) && scene.layers.length > 0) {
        layersCount = scene.layers.length;
      } else if (summary && Array.isArray(summary.layers) && summary.layers.length > 0) {
        layersCount = summary.layers.length;
      } else if (summary && summary.counts && Number(summary.counts.copper_layers) > 0) {
        layersCount = Number(summary.counts.copper_layers);
      }

      // Component count
      let compCount = null;
      if (hostStats && typeof hostStats.componentsCount === 'number') {
        compCount = hostStats.componentsCount;
      } else if (scene && scene.counts && typeof scene.counts.components === 'number') {
        compCount = scene.counts.components;
      } else if (scene && Array.isArray(scene.components)) {
        compCount = scene.components.length;
      } else if (summary && Array.isArray(summary.component_refs)) {
        compCount = summary.component_refs.length;
      }

      const metaParts = [];
      if (dimPart) metaParts.push(dimPart);
      if (layersCount > 0) metaParts.push(layersCount + ' 层板');
      if (compCount != null && Number.isFinite(compCount)) metaParts.push(Math.max(0, Math.trunc(compCount)) + ' 器件');

      // Pads count
      let pads = null;
      if (hostStats && typeof hostStats.padsCount === 'number') {
        pads = hostStats.padsCount;
      } else if (scene && scene.counts && typeof scene.counts.pads === 'number') {
        pads = scene.counts.pads;
      } else if (scene && Array.isArray(scene.pads)) {
        pads = scene.pads.length;
      } else if (summary && summary.counts && typeof summary.counts.pads === 'number') {
        pads = summary.counts.pads;
      }
      if (pads != null) pads = Math.max(0, Math.trunc(pads));

      // Ratlines total & unconnected
      let ratlinesTotal = null;
      if (scene && scene.counts && typeof scene.counts.ratlines_total === 'number' && Number.isFinite(scene.counts.ratlines_total)) {
        ratlinesTotal = Math.max(0, Math.trunc(scene.counts.ratlines_total));
      } else if (scene && Array.isArray(scene.pads)) {
        ratlinesTotal = countMstEdgesFromPads(scene.pads);
      } else if (hostStats && typeof hostStats.ratlinesTotalFromPads === 'number') {
        ratlinesTotal = Math.max(0, Math.trunc(hostStats.ratlinesTotalFromPads));
      }

      let ratlinesUnrouted = null;
      if (hostStats && typeof hostStats.ratlinesUnrouted === 'number' && Number.isFinite(hostStats.ratlinesUnrouted)) {
        ratlinesUnrouted = Math.max(0, Math.trunc(hostStats.ratlinesUnrouted));
      } else if (
        scene &&
        scene.counts &&
        typeof scene.counts.ratlines_unconnected === 'number' &&
        Number.isFinite(scene.counts.ratlines_unconnected)
      ) {
        ratlinesUnrouted = Math.max(0, Math.trunc(scene.counts.ratlines_unconnected));
      }

      // Enforce invariant 0 <= unrouted <= total
      if (ratlinesUnrouted != null) {
        ratlinesUnrouted = Math.max(0, Math.trunc(ratlinesUnrouted));
        if (ratlinesTotal != null) {
          ratlinesTotal = Math.max(ratlinesUnrouted, Math.max(0, Math.trunc(ratlinesTotal)));
        }
      } else if (ratlinesTotal != null) {
        ratlinesTotal = Math.max(0, Math.trunc(ratlinesTotal));
      }

      return {
        loaded: true,
        title,
        metaText: metaParts.join(' / '),
        pads,
        ratlinesTotal,
        ratlinesUnrouted,
      };
    }

    function renderStats(stats) {
      const s = stats || {
        loaded: false,
        title: '未加载板卡',
        metaText: '',
        pads: null,
        ratlinesTotal: null,
        ratlinesUnrouted: null,
      };
      aState.lastStats = s;

      const titleEl = $('aboutBoardTitle');
      const metaEl = $('aboutBoardMeta');
      const padsEl = $('aboutMetricPads');
      const ratEl = $('aboutMetricRatlines');
      const unrEl = $('aboutMetricUnrouted');

      if (titleEl) {
        titleEl.textContent = s.title || '未加载板卡';
        titleEl.title = s.title || '未加载板卡';
      }
      if (metaEl) {
        metaEl.textContent = s.metaText || '';
        metaEl.title = s.metaText || '';
      }
      if (padsEl) {
        const hasPads = s.loaded && typeof s.pads === 'number';
        padsEl.textContent = hasPads ? String(s.pads) : '--';
        padsEl.classList.toggle('is-empty', !hasPads);
      }
      if (ratEl) {
        const hasRat = s.loaded && typeof s.ratlinesTotal === 'number';
        ratEl.textContent = hasRat ? String(s.ratlinesTotal) : '--';
        ratEl.classList.toggle('is-empty', !hasRat);
      }
      if (unrEl) {
        unrEl.classList.remove('is-pass', 'is-warn', 'is-empty');
        if (!s.loaded || typeof s.ratlinesUnrouted !== 'number') {
          unrEl.textContent = '--';
          unrEl.classList.add('is-empty');
        } else if (s.ratlinesUnrouted === 0) {
          unrEl.textContent = '0';
          unrEl.classList.add('is-pass');
        } else {
          unrEl.textContent = String(s.ratlinesUnrouted);
          unrEl.classList.add('is-warn');
        }
      }

      if (!s.loaded && $('aboutBindCountText')) {
        $('aboutBindCountText').textContent = '--';
      }
    }

    function syncSubmodules() {
      const exp3d = getExport3dController();
      if (exp3d) {
        try {
          if (typeof exp3d.refreshFromScene === 'function') exp3d.refreshFromScene();
          else if (typeof exp3d.syncAboutPageSummary === 'function') exp3d.syncAboutPageSummary();
        } catch (_e) { /* ignore */ }
      }
      const panelDraw = getPanelDrawingController();
      if (panelDraw && typeof panelDraw.refreshFromScene === 'function') {
        try { panelDraw.refreshFromScene(); } catch (_e) { /* ignore */ }
      }
    }

    async function refresh(opts) {
      const o = opts || {};
      const seq = ++aState.refreshSeq;

      if (state && state.boardToken && typeof ensureBoardScene === 'function') {
        const hasScene = typeof currentPcbScene === 'function' ? Boolean(currentPcbScene()) : Boolean(state.pcbScene);
        if (!hasScene || o.forceScene) {
          ensureBoardScene(state.boardToken, { force: Boolean(o.forceScene) }).catch(() => {});
        }
      }

      // Render synchronous snapshot immediately so switching feels zero-latency
      renderStats(computeMergedBoardStats(null));
      syncSubmodules();

      if (!shouldQueryHostEda()) {
        return aState.lastStats;
      }

      const btn = $('btnAboutRefresh');
      if (o.manual && btn) btn.disabled = true;
      aState.refreshing = true;
      try {
        const hostStats = await probeHostBoardStats();
        if (seq !== aState.refreshSeq) return aState.lastStats;
        renderStats(computeMergedBoardStats(hostStats));
        syncSubmodules();
        return aState.lastStats;
      } finally {
        if (seq === aState.refreshSeq) {
          aState.refreshing = false;
        }
        if (o.manual && btn) btn.disabled = false;
      }
    }

    function toggle(openFlag) {
      aState.opened = Boolean(openFlag);
      const body = document.querySelector('.eds-body');
      if (body) body.classList.toggle('about-standalone-active', aState.opened);
      if (panel) panel.hidden = !aState.opened;
      const btn = $('btnRailAbout');
      if (btn) {
        btn.classList.toggle('active', aState.opened);
        btn.setAttribute('aria-pressed', String(aState.opened));
      }
    }

    function close() {
      if (!aState.opened) return;
      if (typeof hideBanner === 'function') hideBanner();
      const exp3d = getExport3dController();
      if (exp3d && typeof exp3d.isOpen === 'function' && exp3d.isOpen() && typeof exp3d.close === 'function') {
        try { exp3d.close(); } catch (_e) { /* ignore */ }
      }
      const panelDraw = getPanelDrawingController();
      if (panelDraw && typeof panelDraw.isOpen === 'function' && panelDraw.isOpen() && typeof panelDraw.close === 'function') {
        try { panelDraw.close(); } catch (_e) { /* ignore */ }
      }
      const scalePrev = getScalePreviewController();
      if (scalePrev && typeof scalePrev.close === 'function') {
        try { scalePrev.close(); } catch (_e) { /* ignore */ }
      }
      toggle(false);
    }

    function open(trigger = 'rail') {
      if (aState.opened) {
        refresh({ trigger: 'reopen' });
        return;
      }
      if (typeof hideBanner === 'function') hideBanner();
      const prev = (typeof GndWorkbench !== 'undefined' && GndWorkbench && GndWorkbench.isOpen())
        ? 'gnd_return'
        : ((typeof TopologyWorkbench !== 'undefined' && TopologyWorkbench && TopologyWorkbench.isOpen())
            ? 'topology'
            : ((typeof SilkscreenWorkbench !== 'undefined' && SilkscreenWorkbench && SilkscreenWorkbench.isOpen())
                ? 'silkscreen'
                : ((typeof FilterWorkbench !== 'undefined' && FilterWorkbench && FilterWorkbench.isOpen())
                    ? 'filter'
                    : (typeof Router !== 'undefined' && Router ? Router.current() : 'physics'))));
      if (typeof GndWorkbench !== 'undefined' && GndWorkbench && GndWorkbench.isOpen()) GndWorkbench.close();
      if (typeof TopologyWorkbench !== 'undefined' && TopologyWorkbench && TopologyWorkbench.isOpen()) TopologyWorkbench.close();
      if (typeof SilkscreenWorkbench !== 'undefined' && SilkscreenWorkbench && SilkscreenWorkbench.isOpen()) SilkscreenWorkbench.close();
      if (typeof FilterWorkbench !== 'undefined' && FilterWorkbench && FilterWorkbench.isOpen()) FilterWorkbench.close();

      toggle(true);
      const rail = $('edsRail');
      if (rail) {
        rail.querySelectorAll('[data-ws]').forEach((b) => {
          b.classList.remove('active');
          b.setAttribute('aria-selected', 'false');
        });
      }
      refresh({ trigger });
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.trackWorkspaceSwitch === 'function') {
        EpTelemetry.trackWorkspaceSwitch(prev, 'about', trigger);
      }
    }

    function initSubmodules() {
      const exp3d = getExport3dController();
      if (exp3d) {
        try {
          if (typeof exp3d.bind === 'function') exp3d.bind();
          else if (typeof exp3d.init === 'function') exp3d.init();
        } catch (_e) { /* ignore */ }
      }
      const panelDraw = getPanelDrawingController();
      if (panelDraw) {
        try {
          if (typeof panelDraw.bind === 'function') panelDraw.bind();
          else if (typeof panelDraw.init === 'function') panelDraw.init();
        } catch (_e) { /* ignore */ }
      }
      const scalePrev = getScalePreviewController();
      if (scalePrev) {
        try {
          if (typeof scalePrev.bind === 'function') scalePrev.bind();
          else if (typeof scalePrev.mount === 'function') scalePrev.mount();
          else if (typeof scalePrev.init === 'function') scalePrev.init();
        } catch (_e) { /* ignore */ }
      }
    }

    function bind() {
      if (!panel) return;
      initSubmodules();
      renderStats(computeMergedBoardStats(null));
      syncSubmodules();

      const btnAbout = $('btnRailAbout');
      if (btnAbout) {
        btnAbout.addEventListener('click', () => open('rail'));
      }

      const btnRefresh = $('btnAboutRefresh');
      if (btnRefresh) {
        btnRefresh.addEventListener('click', () => {
          refresh({ manual: true, forceScene: Boolean(state && state.boardDirty) });
        });
      }

      if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
        Bus.on('navigate', close);
        Bus.on('context', () => {
          refresh({ trigger: 'context' });
        });
        Bus.on('pcb-scene-ready', () => {
          refresh({ trigger: 'scene-ready' });
        });
      }
    }

    return {
      open,
      close,
      bind,
      refresh,
      isOpen: () => aState.opened,
      getLastStats: () => aState.lastStats,
    };
  })();
