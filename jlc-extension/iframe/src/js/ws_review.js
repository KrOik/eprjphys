  // ===== Design Review Workspace (ws_review) — EDS v1 =====
  // Owns 2D PCB Diff canvas (Overlay/Swipe/Blink), ECN/BOM/Netlist drawer,
  // Physics Attribution MetricAtoms, Selected Change Inspector, and cross-workspace deep links.
  const WsReview = (() => {
    let activeDeps = null;

    function createFallbackStore(st) {
      const target = st && typeof st === 'object' ? st : {};
      const applyRoot = (patch) => {
        if (patch && typeof patch === 'object') Object.assign(target, patch);
        return target;
      };
      const applyVcs = (patch) => {
        if (patch && typeof patch === 'object') {
          if (!target.vcs || typeof target.vcs !== 'object') target.vcs = {};
          Object.assign(target.vcs, patch);
        }
        return target.vcs;
      };
      return {
        patchBoard: applyRoot,
        patchAnalysis: applyRoot,
        patchCanvas: applyRoot,
        patchEngine: applyRoot,
        patchVcs: applyVcs,
        patchSignoff: applyVcs,
        refresh() {},
        select() {},
        clearSelection() {},
      };
    }

    function buildDefaultDeps(overrides) {
      const o = overrides && typeof overrides === 'object' ? overrides : null;
      const st = o && o.state !== undefined ? o.state : (typeof state !== 'undefined' ? state : { vcs: {} });
      const store = (o && o.AppStore)
        || (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.patchVcs === 'function' && (!o || o.state === undefined)
          ? AppStore
          : createFallbackStore(st));
      const base = {
        state: st,
        AppStore: store,
        Router: typeof Router !== 'undefined' ? Router : { register() {}, current() { return ''; }, navigate() {}, refreshActive() {} },
        EDS: typeof EDS !== 'undefined' ? EDS : {},
        Bus: typeof Bus !== 'undefined' ? Bus : null,
        vcsCurrentDiff: typeof vcsCurrentDiff === 'function' ? vcsCurrentDiff : () => null,
        getCanvasControls: typeof getCanvasControls === 'function' ? getCanvasControls : null,
        locateTarget: typeof locateTarget === 'function' ? locateTarget : null,
      };
      return o ? Object.assign(base, o) : base;
    }

    function resolveDeps(deps) {
      if (deps && typeof deps === 'object') {
        activeDeps = buildDefaultDeps(deps);
        return activeDeps;
      }
      if (activeDeps) return activeDeps;
      return buildDefaultDeps();
    }

    function resetDeps() {
      activeDeps = null;
    }

    const revUi = {
      panel: null,
      activeTab: 'ecn', // 'ecn' | 'schematic' | 'physics' | 'bom' | 'reviews'
      drawerCollapsed: false,
      filtersCollapsed: false,
      drawerSplitter: null,
      showLabels: true,
      pinMode: false,
      pendingPin: null,
      ecnQuery: '',
      schQuery: '',
      schSheet: 'all',
      schKind: 'all', // 'all' | 'added' | 'removed' | 'modified'
      selectedSchId: null,
      schSearchTimer: null,
      bomQuery: '',
      bomDomain: 'all', // 'all' | 'bom' | 'placement' | 'netlist'
      bomKind: 'all', // 'all' | 'added' | 'removed' | 'modified'
      bomSortCol: '', // '' | 'ref' | 'kind' | 'desc' | 'delta'
      bomSortDir: 'asc', // 'asc' | 'desc'
      lastHandledOpts: null,
      pendingDeepDiff: false,
      pendingSelect: null,
      preset: null,
      project: null,
      dragging: false,
      dragMoved: false,
      panInteracting: false,
      wheelInteracting: false,
      wheelSettleTimer: null,
      swipeDragging: false,
      dragStart: { x: 0, y: 0, ox: 0, oy: 0 },
      rafId: null,
      blinkTimerId: null,
      disposeBlinkEnvListeners: null,
      tokens: null,
      themeRev: 0,
      selectedEcnId: null,
      selectedPinId: null,
      pinStatusFilter: 'all', // 'all' | 'open' | 'resolved'
      hideResolvedPins: false,
      editingPinId: null,
      editingChecklistId: null,
      inspectorFingerprint: null,
      disposeCanvasInteraction: null,
      invalidateRects: null,
      cache: {
        base: { canvas: null, diff: null, key: null, meta: null },
        head: { canvas: null, diff: null, key: null, meta: null },
        overlay: { canvas: null, diff: null, key: null, meta: null },
      },
    };

    const EMPTY_DASH = [];
    const GESTURE_PADDING = 0.4;
    const NO_PADDING = Object.freeze({ left: 0, right: 0, top: 0, bottom: 0 });
    const REPROJECT_MIN_RATIO = 0.4;
    const REPROJECT_MAX_RATIO = 2.5;
    const WHEEL_SETTLE_MS = 140;
    const MAX_OFFSCREEN_DIM = 4096;
    const MAX_OFFSCREEN_PIXELS = 4096 * 4096;
    const geomBoundsCache = new WeakMap();
    const diffOverlayBoundsCache = new WeakMap();
    const diffSpatialCache = new WeakMap();
    const diffFingerprintIds = new WeakMap();
    let nextDiffFingerprintId = 1;

    function getDiffFingerprintId(diff) {
      if (!diff || typeof diff !== 'object') return 0;
      let id = diffFingerprintIds.get(diff);
      if (!id) {
        id = nextDiffFingerprintId++;
        diffFingerprintIds.set(diff, id);
      }
      return id;
    }

    function safeJsonFingerprint(val) {
      try {
        return JSON.stringify(val);
      } catch (_e) {
        return '';
      }
    }

    function computeDiffSpatialBbox(diff) {
      let minX = Infinity;
      let minY = Infinity;
      let maxX = -Infinity;
      let maxY = -Infinity;
      const includePt = (x, y) => {
        if (!Number.isFinite(x) || !Number.isFinite(y)) return;
        if (x < minX) minX = x;
        if (x > maxX) maxX = x;
        if (y < minY) minY = y;
        if (y > maxY) maxY = y;
      };
      const includeBox = (bb) => {
        if (!bb || bb.length !== 4) return;
        includePt(bb[0], bb[1]);
        includePt(bb[2], bb[3]);
      };
      const scanGeom = (g) => {
        if (!g) return;
        const vias = g.vias || [];
        for (let i = 0; i < vias.length; i++) includePt(vias[i].x_mm || 0, vias[i].y_mm || 0);
        const pads = g.pads || [];
        for (let i = 0; i < pads.length; i++) includePt(pads[i].x_mm || 0, pads[i].y_mm || 0);
      };
      scanGeom(diff.head_geometry);
      scanGeom(diff.base_geometry);
      const ecns = diff.ecn_items || [];
      for (let i = 0; i < ecns.length; i++) includeBox(ecns[i].bbox_mm);
      const comps = (diff.head_geometry && diff.head_geometry.components) || [];
      for (let i = 0; i < comps.length; i++) includeBox(comps[i].bbox_mm);
      if (!Number.isFinite(minX) || !Number.isFinite(minY)) {
        const fallback = state.vcs && state.vcs.diffBoardBbox;
        if (Array.isArray(fallback) && fallback.length === 4) return fallback;
        return [0, 0, 1, 1];
      }
      return [minX, minY, maxX, maxY];
    }

    function spatialPointBounds(item) {
      if (!item) return null;
      const x = item.x_mm || 0;
      const y = item.y_mm || 0;
      return (Number.isFinite(x) && Number.isFinite(y)) ? [x, y, x, y] : null;
    }

    function spatialBboxBounds(item) {
      const bb = item && item.bbox_mm;
      if (!bb || bb.length !== 4) return null;
      const x0 = bb[0];
      const y0 = bb[1];
      const x1 = bb[2];
      const y1 = bb[3];
      if (!Number.isFinite(x0) || !Number.isFinite(y0) || !Number.isFinite(x1) || !Number.isFinite(y1)) return null;
      return (x0 <= x1 && y0 <= y1)
        ? [x0, y0, x1, y1]
        : [Math.min(x0, x1), Math.min(y0, y1), Math.max(x0, x1), Math.max(y0, y1)];
    }

    function buildIndexSpatialGrid(bbox, list, getItemBounds) {
      if (!Array.isArray(list) || list.length === 0) return null;
      const indices = new Array(list.length);
      for (let i = 0; i < list.length; i++) indices[i] = i;
      return PcbCanvasRender.createSpatialGrid(bbox, indices, (idx) => getItemBounds(list[idx]));
    }

    function ensureDiffSpatial(diff) {
      if (!diff || typeof diff !== 'object') return null;
      if (typeof PcbCanvasRender === 'undefined' || !PcbCanvasRender ||
          typeof PcbCanvasRender.createSpatialGrid !== 'function' ||
          typeof PcbCanvasRender.querySpatialRange !== 'function') {
        return null;
      }
      let cached = diffSpatialCache.get(diff);
      if (cached) return cached;
      const bbox = computeDiffSpatialBbox(diff);
      const head = diff.head_geometry || null;
      const base = diff.base_geometry || null;
      cached = {
        headVias: buildIndexSpatialGrid(bbox, head && head.vias, spatialPointBounds),
        headPads: buildIndexSpatialGrid(bbox, head && head.pads, spatialPointBounds),
        baseVias: buildIndexSpatialGrid(bbox, base && base.vias, spatialPointBounds),
        basePads: buildIndexSpatialGrid(bbox, base && base.pads, spatialPointBounds),
        ecnItems: buildIndexSpatialGrid(bbox, diff.ecn_items, spatialBboxBounds),
        headComps: buildIndexSpatialGrid(bbox, head && head.components, spatialBboxBounds),
      };
      diffSpatialCache.set(diff, cached);
      return cached;
    }

    function isGestureActive() {
      return Boolean(revUi.panInteracting || revUi.wheelInteracting || state.vcs.diffTargetCam);
    }

    function clearWheelSettleTimer() {
      if (revUi.wheelSettleTimer != null) {
        clearTimeout(revUi.wheelSettleTimer);
        revUi.wheelSettleTimer = null;
      }
    }

    function invalidateOffscreenCaches(releaseBacking) {
      revUi.cacheRev = (revUi.cacheRev || 0) + 1;
      const slots = ['base', 'head', 'overlay'];
      for (let i = 0; i < slots.length; i++) {
        const entry = revUi.cache[slots[i]];
        if (!entry) continue;
        entry.diff = null;
        entry.key = null;
        entry.meta = null;
        if (releaseBacking && entry.canvas) {
          entry.canvas.width = 0;
          entry.canvas.height = 0;
        }
      }
    }

    function buildStaticCacheKey(slot, diff, dpr) {
      const iso = ensureIsolationState();
      const isoActive = iso.active ? 1 : 0;
      const isoSource = iso.source || 'none';
      let isoTargetKey = '';
      if (iso.active) {
        if (isoSource === 'search') {
          isoTargetKey = revUi.ecnQuery.trim().toLowerCase();
        } else if (isoSource === 'ecn') {
          const target = getActiveIsolationTarget(diff || vcsCurrentDiff());
          const resolvedKey = target ? ((target.net || '') + ':' + (target.refdes || '')) : '';
          isoTargetKey = (revUi.selectedEcnId || '') + ':' + resolvedKey;
        }
      }
      const isoSig = isoActive + ':' + isoSource + ':' + isoTargetKey;
      const f = ensureFiltersState();
      const layerKeys = Object.keys(f.layers).sort();
      let layerSig = '';
      for (let i = 0; i < layerKeys.length; i++) {
        const k = layerKeys[i];
        layerSig += k + '=' + (f.layers[k] === false ? 0 : 1) + ',';
      }
      const kindKeys = Object.keys(f.kinds).sort();
      let kindSig = '';
      for (let i = 0; i < kindKeys.length; i++) {
        const k = kindKeys[i];
        kindSig += k + '=' + (f.kinds[k] === false ? 0 : 1) + ',';
      }
      return slot + '|' + dpr + '|' + (revUi.cacheRev || 0) + '|'
        + isoSig + '|' + layerSig + '|' + kindSig + '|'
        + (state.vcs.diffOnly ? 1 : 0) + '|'
        + (revUi.showLabels ? 1 : 0) + '|' + revUi.themeRev;
    }

    function buildExactCacheKey(staticKey, fullW, fullH, padLeft, padTop, cam) {
      return staticKey + '|' + fullW + '|' + fullH + '|' + padLeft + '|' + padTop + '|'
        + cam.scale + '|' + cam.ox + '|' + cam.oy;
    }

    function getBoardBbox(diff) {
      const bb = state.vcs && state.vcs.diffBoardBbox;
      if (Array.isArray(bb) && bb.length === 4 &&
          Number.isFinite(bb[0]) && Number.isFinite(bb[1]) &&
          Number.isFinite(bb[2]) && Number.isFinite(bb[3])) {
        return bb;
      }
      const geom = diff && (diff.head_geometry || diff.base_geometry);
      const outline = geom && geom.outline;
      if (Array.isArray(outline) && outline.length > 0) {
        let minX = Infinity;
        let minY = Infinity;
        let maxX = -Infinity;
        let maxY = -Infinity;
        for (let i = 0; i < outline.length; i++) {
          const ring = outline[i] || [];
          for (let j = 0; j < ring.length; j++) {
            const p = ring[j];
            if (!p) continue;
            if (p[0] < minX) minX = p[0];
            if (p[0] > maxX) maxX = p[0];
            if (p[1] < minY) minY = p[1];
            if (p[1] > maxY) maxY = p[1];
          }
        }
        if (Number.isFinite(minX) && Number.isFinite(maxX)) {
          return [minX, minY, maxX, maxY];
        }
      }
      return [0, 0, 100, 100];
    }

    function computeGesturePadding(diff, w, h, tw, th, dpr) {
      if (!isGestureActive()) return NO_PADDING;
      const c = state.vcs.diffCam;
      if (!c || !(c.scale > 0)) return NO_PADDING;
      const [minX, minY, maxX, maxY] = getBoardBbox(diff);
      const clip = (hidden, limit) => Math.ceil(Math.max(0, Math.min(hidden, limit)));
      let left = clip(-(minX * c.scale + c.ox), w * GESTURE_PADDING);
      let right = clip((maxX * c.scale + c.ox) - w, w * GESTURE_PADDING);
      let top = clip((maxY * c.scale + c.oy) - h, h * GESTURE_PADDING);
      let bottom = clip(-(minY * c.scale + c.oy), h * GESTURE_PADDING);
      if (left === 0 && right === 0 && top === 0 && bottom === 0) return NO_PADDING;

      const safeDpr = Math.max(dpr || 1, 1e-3);
      const maxDim = Math.max(MAX_OFFSCREEN_DIM, tw, th);
      const maxPadW = Math.max(0, Math.floor(maxDim / safeDpr - w));
      const maxPadH = Math.max(0, Math.floor(maxDim / safeDpr - h));
      if (left + right > maxPadW) {
        const s = maxPadW / (left + right);
        left = Math.floor(left * s);
        right = Math.floor(right * s);
      }
      if (top + bottom > maxPadH) {
        const s = maxPadH / (top + bottom);
        top = Math.floor(top * s);
        bottom = Math.floor(bottom * s);
      }

      const estW = Math.max(1, Math.floor((w + left + right) * safeDpr));
      const estH = Math.max(1, Math.floor((h + top + bottom) * safeDpr));
      if (estW * estH > MAX_OFFSCREEN_PIXELS) {
        if (tw * th >= MAX_OFFSCREEN_PIXELS) return NO_PADDING;
        const maxAreaCss = MAX_OFFSCREEN_PIXELS / (safeDpr * safeDpr);
        const curAreaCss = (w + left + right) * (h + top + bottom);
        const scale = Math.max(0, Math.sqrt(maxAreaCss / Math.max(curAreaCss, 1)) - 1e-3);
        const targetExtraW = Math.max(0, Math.floor((w + left + right) * scale - w));
        const targetExtraH = Math.max(0, Math.floor((h + top + bottom) * scale - h));
        if (left + right > targetExtraW && (left + right) > 0) {
          const sx = targetExtraW / (left + right);
          left = Math.floor(left * sx);
          right = Math.floor(right * sx);
        }
        if (top + bottom > targetExtraH && (top + bottom) > 0) {
          const sy = targetExtraH / (top + bottom);
          top = Math.floor(top * sy);
          bottom = Math.floor(bottom * sy);
        }
      }

      if (left === 0 && right === 0 && top === 0 && bottom === 0) return NO_PADDING;
      return { left, right, top, bottom };
    }

    function computeReprojectRect(meta, diff, w, h) {
      const c = state.vcs.diffCam;
      if (!meta || !(meta.scale > 0) || !c || !(c.scale > 0)) return null;
      const r = c.scale / meta.scale;
      if (!(r >= REPROJECT_MIN_RATIO && r <= REPROJECT_MAX_RATIO)) return null;
      const dx = c.ox - meta.ox * r;
      const dy = h - c.oy - (meta.camH - meta.oy) * r;
      const dw = meta.blitW * r;
      const dh = meta.blitH * r;
      const [minX, minY, maxX, maxY] = getBoardBbox(diff);
      const boardLeft = minX * c.scale + c.ox;
      const boardRight = maxX * c.scale + c.ox;
      const boardTop = h - (maxY * c.scale + c.oy);
      const boardBottom = h - (minY * c.scale + c.oy);
      const visLeft = Math.max(0, boardLeft);
      const visRight = Math.min(w, boardRight);
      const visTop = Math.max(0, boardTop);
      const visBottom = Math.min(h, boardBottom);
      const tol = 2;
      if (visRight > visLeft && visBottom > visTop) {
        if (dx > visLeft + tol || dx + dw < visRight - tol || dy > visTop + tol || dy + dh < visBottom - tol) {
          return null;
        }
      }
      return [dx, dy, dw, dh];
    }

    function ensureOffscreenCanvas(entry, tw, th) {
      if (!entry.canvas) {
        entry.canvas = document.createElement('canvas');
      }
      if (entry.canvas.width !== tw || entry.canvas.height !== th) {
        entry.canvas.width = tw;
        entry.canvas.height = th;
      }
      return entry.canvas;
    }

    function computePolyBoundsFlat(list, getPoints, getHalfWidth) {
      const n = list ? list.length : 0;
      const arr = new Float64Array(n * 4);
      for (let i = 0; i < n; i++) {
        const item = list[i];
        const pts = item ? getPoints(item) : null;
        const off = i * 4;
        if (!pts || pts.length === 0) {
          arr[off] = Infinity;
          arr[off + 1] = Infinity;
          arr[off + 2] = -Infinity;
          arr[off + 3] = -Infinity;
          continue;
        }
        let x0 = Infinity;
        let y0 = Infinity;
        let x1 = -Infinity;
        let y1 = -Infinity;
        for (let j = 0; j < pts.length; j++) {
          const px = pts[j][0];
          const py = pts[j][1];
          if (px < x0) x0 = px;
          if (px > x1) x1 = px;
          if (py < y0) y0 = py;
          if (py > y1) y1 = py;
        }
        const hw = getHalfWidth ? getHalfWidth(item) : 0;
        arr[off] = x0 - hw;
        arr[off + 1] = y0 - hw;
        arr[off + 2] = x1 + hw;
        arr[off + 3] = y1 + hw;
      }
      return arr;
    }

    function computePadBoundsFlat(list, getPad) {
      const n = list ? list.length : 0;
      const arr = new Float64Array(n * 4);
      for (let i = 0; i < n; i++) {
        const p = getPad ? getPad(list[i]) : list[i];
        const off = i * 4;
        if (!p) {
          arr[off] = Infinity;
          arr[off + 1] = Infinity;
          arr[off + 2] = -Infinity;
          arr[off + 3] = -Infinity;
          continue;
        }
        const hw = (p.w_mm || 0.5) * 0.5;
        const hh = (p.h_mm || 0.5) * 0.5;
        arr[off] = p.x_mm - hw;
        arr[off + 1] = p.y_mm - hh;
        arr[off + 2] = p.x_mm + hw;
        arr[off + 3] = p.y_mm + hh;
      }
      return arr;
    }

    function computeViaBoundsFlat(list, getVia) {
      const n = list ? list.length : 0;
      const arr = new Float64Array(n * 4);
      for (let i = 0; i < n; i++) {
        const v = getVia ? getVia(list[i]) : list[i];
        const off = i * 4;
        if (!v) {
          arr[off] = Infinity;
          arr[off + 1] = Infinity;
          arr[off + 2] = -Infinity;
          arr[off + 3] = -Infinity;
          continue;
        }
        const r = (v.outer_mm || 0.6) * 0.5;
        arr[off] = v.x_mm - r;
        arr[off + 1] = v.y_mm - r;
        arr[off + 2] = v.x_mm + r;
        arr[off + 3] = v.y_mm + r;
      }
      return arr;
    }

    function computeCompBoundsFlat(list) {
      const n = list ? list.length : 0;
      const arr = new Float64Array(n * 4);
      for (let i = 0; i < n; i++) {
        const bb = list[i] && list[i].bbox_mm;
        const off = i * 4;
        if (bb && bb.length === 4) {
          arr[off] = bb[0];
          arr[off + 1] = bb[1];
          arr[off + 2] = bb[2];
          arr[off + 3] = bb[3];
        } else {
          arr[off] = Infinity;
          arr[off + 1] = Infinity;
          arr[off + 2] = -Infinity;
          arr[off + 3] = -Infinity;
        }
      }
      return arr;
    }

    function ensureGeomBounds(geom) {
      if (!geom || typeof geom !== 'object') return null;
      let cached = geomBoundsCache.get(geom);
      if (cached) return cached;
      cached = {
        pours: computePolyBoundsFlat(geom.pours, (pr) => pr.points, null),
        traces: computePolyBoundsFlat(geom.traces, (tr) => tr.points, (tr) => (tr.width_mm || 0.2) * 0.5),
        pads: computePadBoundsFlat(geom.pads, null),
        vias: computeViaBoundsFlat(geom.vias, null),
        components: computeCompBoundsFlat(geom.components),
      };
      geomBoundsCache.set(geom, cached);
      return cached;
    }

    function ensureDiffOverlayBounds(diff) {
      if (!diff || typeof diff !== 'object') return null;
      let cached = diffOverlayBoundsCache.get(diff);
      if (cached) return cached;
      const layers = {};
      for (const [layer, cats] of Object.entries(diff.layer_diff || {})) {
        if (!cats || typeof cats !== 'object') continue;
        const pours = cats.pours || {};
        const traces = cats.traces || {};
        const pads = cats.pads || {};
        const vias = cats.vias || {};
        layers[layer] = {
          poursRemoved: computePolyBoundsFlat(pours.removed, (p) => p.points, null),
          poursAdded: computePolyBoundsFlat(pours.added, (p) => p.points, null),
          poursModBase: computePolyBoundsFlat(pours.modified, (m) => m.base && m.base.points, null),
          poursModHead: computePolyBoundsFlat(pours.modified, (m) => m.head && m.head.points, null),
          tracesRemoved: computePolyBoundsFlat(traces.removed, (tr) => tr.points, (tr) => (tr.width_mm || 0.2) * 0.5),
          tracesAdded: computePolyBoundsFlat(traces.added, (tr) => tr.points, (tr) => (tr.width_mm || 0.2) * 0.5),
          tracesModBase: computePolyBoundsFlat(traces.modified, (m) => m.base && m.base.points, (m) => ((m.base && m.base.width_mm) || 0.2) * 0.5),
          tracesModHead: computePolyBoundsFlat(traces.modified, (m) => m.head && m.head.points, (m) => ((m.head && m.head.width_mm) || 0.2) * 0.5),
          padsRemoved: computePadBoundsFlat(pads.removed, null),
          padsAdded: computePadBoundsFlat(pads.added, null),
          padsModHead: computePadBoundsFlat(pads.modified, (m) => m && m.head),
          viasRemoved: computeViaBoundsFlat(vias.removed, null),
          viasAdded: computeViaBoundsFlat(vias.added, null),
          viasModHead: computeViaBoundsFlat(vias.modified, (m) => m && m.head),
        };
      }
      const bd = diff.bom_diff || {};
      cached = {
        layers,
        bomRemoved: computeCompBoundsFlat(bd.removed),
        bomAdded: computeCompBoundsFlat(bd.added),
        bomModified: computeCompBoundsFlat(bd.modified),
        placement: computeCompBoundsFlat(diff.placement_diff),
      };
      diffOverlayBoundsCache.set(diff, cached);
      return cached;
    }

    function getVisibleWorldBounds(w, h) {
      const [wx0, wy1] = screenToWorld(0, 0, h);
      const [wx1, wy0] = screenToWorld(w, h, h);
      const pad = 16 / Math.max(state.vcs.diffCam.scale, 1e-6);
      return [
        Math.min(wx0, wx1) - pad,
        Math.min(wy0, wy1) - pad,
        Math.max(wx0, wx1) + pad,
        Math.max(wy0, wy1) + pad,
      ];
    }

    const ATTR_METRIC_MAP = {
      ir_drop_mv: 'max_drop_mv',
      overloaded_vias: 'overloaded_vias_count',
    };

    function readReviewTokens() {
      return {
        pcbBg: getCssToken('--pcb-bg'),
        pcbGrid: getCssToken('--pcb-grid'),
        pcbFrame: getCssToken('--pcb-frame'),
        pcbText: getCssToken('--pcb-text'),
        added: getCssToken('--change-added'),
        removed: getCssToken('--change-removed'),
        modified: getCssToken('--change-modified'),
        unchanged: getCssToken('--change-unchanged'),
        unchangedAlpha: parseFloat(getCssToken('--change-unchanged-opacity')) || 0.35,
        focus: getCssToken('--int-selected'),
        accentOn: getCssToken('--accent-on'),
        layerTop: getCssToken('--pcb-layer-top'),
        layerBottom: getCssToken('--pcb-layer-bottom'),
        layerInner: getCssToken('--pcb-layer-inner'),
        layerSilkTop: getCssToken('--pcb-layer-silk-top'),
        layerSilkBottom: getCssToken('--pcb-layer-silk-bottom'),
        layerOutline: getCssToken('--pcb-layer-outline'),
        layerMulti: getCssToken('--pcb-layer-multi'),
        fontMono: getCssToken('--font-mono'),
      };
    }

    function tok() {
      if (!revUi.tokens) revUi.tokens = readReviewTokens();
      return revUi.tokens;
    }

    function parseReviewInnerLayerIndex(layerName) {
      const raw = String(layerName == null ? '' : layerName).trim();
      if (!raw) return null;
      const innerMatch = /inner(?:[\s_-]?layer)?[\s_-]?(\d+)/i.exec(raw);
      if (innerMatch) return Number(innerMatch[1]);
      const altMatch = /^(?:in|signal|plane|mid)[\s_-]?(\d+)$/i.exec(raw);
      if (altMatch) return Number(altMatch[1]);
      return null;
    }

    function classifyReviewLayerKind(layerName) {
      const low = String(layerName == null ? '' : layerName).trim().toLowerCase();
      const compact = low.replace(/[\s_-]+/g, '');
      if (
        !compact ||
        compact === 'top' ||
        compact === 'toplayer' ||
        compact === 'f.cu' ||
        compact === 'l1' ||
        low === '顶层'
      ) {
        return 'top';
      }
      if (
        compact === 'bottom' ||
        compact === 'bottomlayer' ||
        compact === 'b.cu' ||
        low === '底层'
      ) {
        return 'bottom';
      }
      return 'inner';
    }

    function layerColor(name) {
      const t = tok();
      const raw = String(name == null ? '' : name).trim();
      const low = raw.toLowerCase();
      if (low.includes('top') && low.includes('silk')) return t.layerSilkTop;
      if (low.includes('bot') && low.includes('silk')) return t.layerSilkBottom;
      if (low.includes('top') || (raw && classifyReviewLayerKind(raw) === 'top')) return t.layerTop;
      if (low.includes('bot') || classifyReviewLayerKind(raw) === 'bottom') return t.layerBottom;
      if (low.includes('multi')) return t.layerMulti;
      if (low.includes('out')) return t.layerOutline;
      const innerIdx = parseReviewInnerLayerIndex(raw);
      if (innerIdx === 2 || /l3/.test(low)) return 'rgb(192, 132, 252)';
      if (innerIdx === 3 || /l4/.test(low)) return 'rgb(56, 189, 248)';
      if (innerIdx === 4 || /l5/.test(low)) return 'rgb(251, 146, 60)';
      return t.layerInner;
    }

    function ensureFiltersState(deps) {
      const d = resolveDeps(deps);
      const f = d.state.vcs.filters;
      if (!f || typeof f !== 'object' || !f.layers || !f.kinds) {
        d.AppStore.patchVcs({
          filters: {
            layers: {},
            kinds: {
              traces: true,
              pours: true,
              vias: true,
              pads: true,
              components: true,
              outline: true,
            },
          },
        });
      }
      return d.state.vcs.filters;
    }

    function ensureIsolationState(deps) {
      const d = resolveDeps(deps);
      if (!d.state.vcs.diffIsolation || typeof d.state.vcs.diffIsolation !== 'object') {
        d.AppStore.patchVcs({ diffIsolation: { active: false, source: 'none' } });
      }
      return d.state.vcs.diffIsolation;
    }

    function ensureRulerState(deps) {
      const d = resolveDeps(deps);
      if (!d.state.vcs.diffRuler || typeof d.state.vcs.diffRuler !== 'object') {
        d.AppStore.patchVcs({ diffRuler: { active: false, p1: null, p2: null, snapPoint: null } });
      }
      return d.state.vcs.diffRuler;
    }

    function collectLayers(diff) {
      const set = new Set(Object.keys((diff && diff.layer_diff) || {}));
      for (const g of [diff && diff.base_geometry, diff && diff.head_geometry]) {
        if (!g) continue;
        for (const k of ['traces', 'vias', 'pads', 'pours', 'keepouts', 'components']) {
          for (const it of (g[k] || [])) {
            if (it && it.layer) set.add(it.layer);
          }
        }
      }
      if (set.size === 0) set.add('TopLayer');
      return Array.from(set).sort();
    }

    function syncLayerFilters(diff) {
      const layers = collectLayers(diff);
      const f = ensureFiltersState();
      layers.forEach((lyr) => {
        if (!Object.prototype.hasOwnProperty.call(f.layers, lyr)) {
          f.layers[lyr] = true;
        }
      });
      return layers;
    }

    function countLayerDelta(diff, layerName) {
      const ld = (diff && diff.layer_diff && diff.layer_diff[layerName]) || {};
      let add = 0;
      let rem = 0;
      let mod = 0;
      for (const k of ['traces', 'vias', 'pads', 'pours', 'keepouts']) {
        if (ld[k]) {
          add += (ld[k].added || []).length;
          rem += (ld[k].removed || []).length;
          mod += (ld[k].modified || []).length;
        }
      }
      return { add, rem, mod, total: add + rem + mod };
    }

    function layerVisible(layerName) {
      if (!layerName) return true;
      const f = ensureFiltersState();
      if (Object.prototype.hasOwnProperty.call(f.layers, layerName)) {
        return Boolean(f.layers[layerName]);
      }
      return true;
    }

    function kindVisible(kind) {
      const f = ensureFiltersState();
      return f.kinds[kind] !== false;
    }

    function getActiveIsolationTarget(diff) {
      const iso = ensureIsolationState();
      if (!iso.active) return null;
      if (iso.source === 'search') {
        const raw = revUi.ecnQuery.trim();
        if (!raw) return null;
        return { mode: 'query', query: raw.toLowerCase(), label: raw };
      }
      if (iso.source === 'ecn') {
        const items = (diff && diff.ecn_items) || [];
        const ecn = items.find((e) => e.id === revUi.selectedEcnId) || null;
        if (!ecn) return null;
        const net = String(ecn.net || '').trim().toLowerCase();
        const refdes = String(ecn.refdes || '').trim().toLowerCase();
        if (!net && !refdes) return null;
        return {
          mode: 'ecn',
          net,
          refdes,
          label: [ecn.net, ecn.refdes].filter(Boolean).join(' · '),
        };
      }
      return null;
    }

    function matchesIsolation(item, target) {
      if (!target) return true;
      if (!item) return false;
      const checkOne = (obj) => {
        if (!obj || typeof obj !== 'object') return false;
        const iNet = String(obj.net || '').trim().toLowerCase();
        const iRef = String(obj.refdes || '').trim().toLowerCase();
        if (target.mode === 'query') {
          return Boolean((iNet && iNet.includes(target.query)) || (iRef && iRef.includes(target.query)));
        }
        return Boolean((target.net && iNet === target.net) || (target.refdes && iRef === target.refdes));
      };
      if (item.base || item.head) {
        return checkOne(item.base) || checkOne(item.head);
      }
      return checkOne(item);
    }

    function getFilteredEcnItems(diff) {
      const items = (diff && diff.ecn_items) || [];
      const sevFilter = state.vcs.ecnSevFilter || 'all';
      const q = revUi.ecnQuery.trim().toLowerCase();
      return items.filter((e) => {
        if (sevFilter !== 'all' && e.severity !== sevFilter) return false;
        if (!q) return true;
        return [e.id, e.title, e.detail, e.refdes, e.net, e.layer, e.category]
          .join(' ').toLowerCase().includes(q);
      });
    }

    function inferChangeKind(ecn) {
      const t = String((ecn && ecn.title) || '').toLowerCase();
      if (t.includes('added')) return 'added';
      if (t.includes('removed')) return 'removed';
      return 'modified';
    }

    function categoryZh(cat) {
      const map = {
        bom: 'BOM',
        schematic: '原理图',
        placement: '布局',
        netlist: '网表',
        routing: '布线',
        via: '过孔',
        pour: '铺铜',
        keepout: '禁布区',
        stackup: '叠层',
        outline: '板框',
      };
      return map[cat] || cat || '其他';
    }

    function riskBadge(sev) {
      const s = String(sev || 'low').toLowerCase();
      if (s === 'critical') return '<span class="badge err">高风险</span>';
      if (s === 'high') return '<span class="badge warn">高</span>';
      if (s === 'medium') return '<span class="badge info">中</span>';
      return '<span class="badge skipped">低</span>';
    }

    function currentReviewData() {
      const r = state.vcs && state.vcs.reviewData;
      return (r && typeof r === 'object') ? r : { pins: [], ecn_statuses: {}, checklist: [], signoffs: [] };
    }

    function ecnReviewStatus(ecnId) {
      const st = currentReviewData().ecn_statuses?.[ecnId]?.status;
      return (st === 'approved' || st === 'needs_fix') ? st : 'pending';
    }

    function ecnReviewStatusLabel(st) {
      if (st === 'approved') return '已通过';
      if (st === 'needs_fix') return '需修改';
      return '待审';
    }

    function ecnReviewStatusBadge(st) {
      const safeSt = (st === 'approved' || st === 'needs_fix') ? st : 'pending';
      return '<span class="ws-rev-status-badge ws-rev-st-' + safeSt + '">' + escapeHtml(ecnReviewStatusLabel(safeSt)) + '</span>';
    }

    function countPinsForEcn(ecn) {
      if (!ecn) return 0;
      const pins = currentReviewData().pins || [];
      return pins.filter((p) =>
        (p.ecn_id && p.ecn_id === ecn.id) || (ecn.refdes && p.refdes && p.refdes === ecn.refdes)
      ).length;
    }

    function renderPinCardHtml(pin, idx) {
      const replies = Array.isArray(pin.replies) ? pin.replies : [];
      const repliesHtml = replies.map((r) =>
        '<div class="ws-rev-reply-item"><strong>' + escapeHtml(r.author || 'reviewer') + ':</strong> ' +
        escapeHtml(r.body || '') + '</div>'
      ).join('');
      const st = pin.status === 'resolved' ? 'resolved' : 'open';
      const isEditing = revUi.editingPinId === pin.pin_id;
      const safeId = escapeHtml(pin.pin_id);
      if (isEditing) {
        return '<div class="ws-rev-pin-card is-editing" data-pin-card="' + safeId + '">' +
          '<div class="ws-rev-pin-meta">' +
            '<span><strong>#' + escapeHtml(String(idx)) + '</strong> ' + escapeHtml(pin.author || 'reviewer') +
            ' (' + escapeHtml(Number(pin.x_mm || 0).toFixed(2)) + ', ' + escapeHtml(Number(pin.y_mm || 0).toFixed(2)) + ' mm)</span>' +
            '<span class="ws-rev-status-badge ws-rev-st-' + st + '">' + (st === 'resolved' ? '已解决' : '待处理') + '</span>' +
          '</div>' +
          '<div class="ws-rev-inline-row" style="margin-top:4px;">' +
            '<input type="text" class="ws-rev-input" data-pin-edit-input="' + safeId + '" value="' + escapeHtml(pin.body || '') + '" style="flex:1;">' +
            '<button type="button" class="btn btn-xs btn-primary" data-pin-edit-save="' + safeId + '">保存</button>' +
            '<button type="button" class="btn btn-xs" data-pin-edit-cancel="' + safeId + '">取消</button>' +
          '</div>' +
        '</div>';
      }
      return '<div class="ws-rev-pin-card" data-pin-card="' + safeId + '">' +
        '<div class="ws-rev-pin-meta">' +
          '<span><strong>#' + escapeHtml(String(idx)) + '</strong> ' + escapeHtml(pin.author || 'reviewer') +
          ' (' + escapeHtml(Number(pin.x_mm || 0).toFixed(2)) + ', ' + escapeHtml(Number(pin.y_mm || 0).toFixed(2)) + ' mm)</span>' +
          '<span class="ws-rev-status-badge ws-rev-st-' + st + '">' + (st === 'resolved' ? '已解决' : '待处理') + '</span>' +
        '</div>' +
        '<div class="ws-rev-pin-body">' + escapeHtml(pin.body || '') + '</div>' +
        (repliesHtml ? '<div class="ws-rev-reply-list">' + repliesHtml + '</div>' : '') +
        '<div class="ws-rev-pin-actions">' +
          '<div class="ws-rev-inline-row">' +
            '<button type="button" class="btn btn-xs" data-pin-toggle="' + safeId + '" data-pin-next="' + (st === 'resolved' ? 'open' : 'resolved') + '">' +
              (st === 'resolved' ? '重新打开' : '标记已解决') +
            '</button>' +
            '<button type="button" class="btn btn-xs" data-pin-focus="' + safeId + '">定位</button>' +
            '<button type="button" class="btn btn-xs" data-pin-edit="' + safeId + '">编辑</button>' +
          '</div>' +
          '<button type="button" class="btn btn-xs ws-rev-btn-danger" data-pin-delete="' + safeId + '">删除</button>' +
        '</div>' +
        '<div class="ws-rev-inline-row" style="margin-top:4px;">' +
          '<input type="text" class="ws-rev-input" placeholder="输入回复…" data-pin-reply-input="' + safeId + '" style="flex:1;">' +
          '<button type="button" class="btn btn-xs" data-pin-reply-save="' + safeId + '">回复</button>' +
        '</div>' +
      '</div>';
    }

    function savePinEdit(pinId, nextBody) {
      const cleanBody = String(nextBody || '').trim();
      if (!pinId || !cleanBody) return;
      const pins = currentReviewData().pins || [];
      const pin = pins.find((p) => p.pin_id === pinId);
      if (!pin) return;
      revUi.editingPinId = null;
      vcsUpsertReviewPin({
        pin_id: pin.pin_id,
        x_mm: pin.x_mm,
        y_mm: pin.y_mm,
        body: cleanBody,
        author: pin.author,
        ecn_id: pin.ecn_id,
        refdes: pin.refdes,
        layer: pin.layer,
        status: pin.status || 'open',
      });
    }

    async function handleDeletePin(pinId) {
      if (!pinId) return;
      const wasSelected = revUi.selectedPinId === pinId;
      if (revUi.editingPinId === pinId) revUi.editingPinId = null;
      const resp = await vcsDeleteReviewPin(pinId);
      if (resp && resp.ok) {
        if (wasSelected) {
          revUi.selectedPinId = null;
          const sel = AppStore.selection;
          if (sel && sel.kind === 'pin' && sel.id === pinId) {
            AppStore.clearSelection('review');
          }
        }
        Router.refreshActive();
        scheduleDraw();
      }
    }

    function saveChecklistRename(itemId, nextLabel) {
      const cleanLabel = String(nextLabel || '').trim();
      if (!itemId || !cleanLabel) return;
      const cl = currentReviewData().checklist || [];
      const existing = cl.find((item) => item.item_id === itemId);
      revUi.editingChecklistId = null;
      vcsUpdateReviewChecklist([{
        item_id: itemId,
        label: cleanLabel,
        checked: Boolean(existing && existing.checked),
      }]);
    }

    function handleAddChecklistItem(label) {
      const cleanLabel = String(label || '').trim();
      if (!cleanLabel) return;
      const itemId = 'chk_custom_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6);
      vcsUpdateReviewChecklist([{ item_id: itemId, label: cleanLabel, checked: false }]);
    }

    function bindPinCardEvents(container) {
      if (!container) return;
      container.querySelectorAll('[data-pin-toggle]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const pid = btn.getAttribute('data-pin-toggle');
          const next = btn.getAttribute('data-pin-next') || 'resolved';
          if (pid) vcsSetReviewPinStatus(pid, next);
        });
      });
      container.querySelectorAll('[data-pin-focus]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const pid = btn.getAttribute('data-pin-focus');
          if (pid) selectPinById(pid, true);
        });
      });
      container.querySelectorAll('[data-pin-edit]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const pid = btn.getAttribute('data-pin-edit');
          if (!pid) return;
          revUi.editingPinId = pid;
          Router.refreshActive();
          const inp = document.querySelector('[data-pin-edit-input="' + pid + '"]');
          if (inp) { inp.focus(); inp.select(); }
        });
      });
      container.querySelectorAll('[data-pin-edit-save]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const pid = btn.getAttribute('data-pin-edit-save');
          const inp = container.querySelector('[data-pin-edit-input="' + pid + '"]');
          if (pid && inp) savePinEdit(pid, inp.value);
        });
      });
      container.querySelectorAll('[data-pin-edit-cancel]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          revUi.editingPinId = null;
          Router.refreshActive();
        });
      });
      container.querySelectorAll('[data-pin-edit-input]').forEach((inp) => {
        inp.addEventListener('keydown', (ev) => {
          const pid = inp.getAttribute('data-pin-edit-input');
          if (ev.key === 'Enter') {
            ev.preventDefault();
            if (pid) savePinEdit(pid, inp.value);
          } else if (ev.key === 'Escape') {
            ev.preventDefault();
            revUi.editingPinId = null;
            Router.refreshActive();
          }
        });
      });
      container.querySelectorAll('[data-pin-delete]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const pid = btn.getAttribute('data-pin-delete');
          if (pid) handleDeletePin(pid);
        });
      });
      container.querySelectorAll('[data-pin-reply-save]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const pid = btn.getAttribute('data-pin-reply-save');
          const inp = container.querySelector('[data-pin-reply-input="' + pid + '"]');
          const text = inp ? inp.value.trim() : '';
          if (!pid || !text) return;
          if (inp) inp.value = '';
          vcsReplyReviewPin(pid, text);
        });
      });
    }

    function shortRef(ref) {
      if (!ref) return '未选择';
      if (ref === '__WORKDIR__') return '当前设计';
      if (ref === 'HEAD') return '最近保存的快照';
      const s = String(ref);
      if (s.startsWith('refs/heads/')) return s.slice('refs/heads/'.length);
      if (s.startsWith('refs/tags/')) return s.slice('refs/tags/'.length);
      return s.length > 12 && /^[0-9a-f]{12,}$/i.test(s) ? s.slice(0, 8) : s;
    }

    function isDiffCurrent() {
      return Boolean(vcsCurrentDiff());
    }

    function countChangeSummary(diff) {
      let add = 0;
      let rem = 0;
      let mod = 0;
      if (!diff) return { add, rem, mod };
      const bd = diff.bom_diff || {};
      add += (bd.added || []).length;
      rem += (bd.removed || []).length;
      mod += (bd.modified || []).length + (diff.placement_diff || []).length;
      const nd = diff.netlist_diff || {};
      add += (nd.added_nets || []).length;
      rem += (nd.removed_nets || []).length;
      mod += (nd.pin_reassignments || []).length;
      Object.values(diff.layer_diff || {}).forEach((cats) => {
        if (!cats || typeof cats !== 'object') return;
        Object.values(cats).forEach((k) => {
          if (!k || typeof k !== 'object') return;
          add += (k.added || []).length;
          rem += (k.removed || []).length;
          mod += (k.modified || []).length;
        });
      });
      return { add, rem, mod };
    }

    function buildEcnCsv(diff) {
      const items = (diff && diff.ecn_items) || [];
      const lines = ['id,severity,category,refdes,net,layer,title,detail'];
      items.forEach((e) => {
        lines.push([
          e.id, e.severity, e.category, e.refdes || '', e.net || '',
          e.layer || '', e.title || '', e.detail || '',
        ].map(EscapeUtils.escapeCsv).join(','));
      });
      return lines.join('\n') + '\n';
    }

    function exportEcnCsv() {
      const diff = vcsCurrentDiff();
      if (!diff || state.vcs.diffBusy) {
        showBanner('请先运行当前版本的对比，再导出 ECN。', 'warn');
        return;
      }
      const bLbl = formatRefFilenameSegment(state.vcs.diffBaseRef);
      const hLbl = formatRefFilenameSegment(state.vcs.diffHeadRef);
      const fname = 'eprjphys_ecn_' + bLbl + '_vs_' + hLbl + '.csv';
      downloadTextBlob(buildEcnCsv(diff), fname, 'text/csv;charset=utf-8');
      showBanner('ECN 变更表已导出：' + fname, 'ok');
    }

    function collectBomNetlistRows(diff) {
      const rows = [];
      const bd = (diff && diff.bom_diff) || {};
      (bd.added || []).forEach((c) => {
        const ref = String(c.refdes || '');
        const value = String(c.value || '');
        const footprint = String(c.footprint || '');
        const lcscPart = String(c.lcsc_part || '');
        const layer = String(c.layer || '');
        const desc = (value || '—') + ' / ' + (footprint || '—') + (lcscPart ? ' / ' + lcscPart : '');
        const delta = layer || '—';
        rows.push({
          domain: 'bom',
          domainLabel: 'BOM',
          kind: 'added',
          ref,
          value,
          footprint,
          lcsc_part: lcscPart,
          layer,
          base_value: '',
          head_value: value,
          dx_mm: '',
          dy_mm: '',
          desc,
          delta,
          searchText: [ref, value, footprint, lcscPart, layer, desc, delta, 'bom', 'added', '新增'].join(' ').toLowerCase(),
        });
      });
      (bd.removed || []).forEach((c) => {
        const ref = String(c.refdes || '');
        const value = String(c.value || '');
        const footprint = String(c.footprint || '');
        const lcscPart = String(c.lcsc_part || '');
        const layer = String(c.layer || '');
        const desc = (value || '—') + ' / ' + (footprint || '—') + (lcscPart ? ' / ' + lcscPart : '');
        const delta = layer || '—';
        rows.push({
          domain: 'bom',
          domainLabel: 'BOM',
          kind: 'removed',
          ref,
          value,
          footprint,
          lcsc_part: lcscPart,
          layer,
          base_value: value,
          head_value: '',
          dx_mm: '',
          dy_mm: '',
          desc,
          delta,
          searchText: [ref, value, footprint, lcscPart, layer, desc, delta, 'bom', 'removed', '删除'].join(' ').toLowerCase(),
        });
      });
      (bd.modified || []).forEach((m) => {
        const ref = String(m.refdes || '');
        const fields = m.fields || {};
        const fieldEntries = Object.entries(fields);
        const headObj = m.head || {};
        const baseObj = m.base || {};
        const value = String(headObj.value ?? (fields.value && fields.value.head) ?? baseObj.value ?? '');
        const footprint = String(headObj.footprint ?? (fields.footprint && fields.footprint.head) ?? baseObj.footprint ?? '');
        const lcscPart = String(headObj.lcsc_part ?? (fields.lcsc_part && fields.lcsc_part.head) ?? baseObj.lcsc_part ?? '');
        const layer = String(headObj.layer ?? baseObj.layer ?? '');
        const baseVal = fields.value
          ? String(fields.value.base ?? '')
          : (fieldEntries.length > 0
              ? fieldEntries.map(([k, v]) => k + ':' + String(v?.base ?? '')).join('; ')
              : String(baseObj.value ?? ''));
        const headVal = fields.value
          ? String(fields.value.head ?? '')
          : (fieldEntries.length > 0
              ? fieldEntries.map(([k, v]) => k + ':' + String(v?.head ?? '')).join('; ')
              : String(headObj.value ?? ''));
        const desc = fieldEntries
          .map(([k, v]) => k + ': ' + v.base + ' → ' + v.head).join('; ');
        const delta = 'BOM 修改';
        rows.push({
          domain: 'bom',
          domainLabel: 'BOM',
          kind: 'modified',
          ref,
          value,
          footprint,
          lcsc_part: lcscPart,
          layer,
          base_value: baseVal,
          head_value: headVal,
          dx_mm: '',
          dy_mm: '',
          desc,
          delta,
          searchText: [ref, value, footprint, lcscPart, layer, baseVal, headVal, desc, delta, 'bom', 'modified', '修改'].join(' ').toLowerCase(),
        });
      });
      ((diff && diff.placement_diff) || []).forEach((mv) => {
        const ref = String(mv.refdes || '');
        const baseLayer = String(mv.base_layer || '');
        const headLayer = String(mv.head_layer || '');
        const layer = headLayer || baseLayer;
        const dx = mv.dx_mm != null ? mv.dx_mm : '';
        const dy = mv.dy_mm != null ? mv.dy_mm : '';
        const desc = mv.side_flipped ? ('翻面 ' + baseLayer + ' → ' + headLayer) : '坐标移动';
        const delta = 'dX=' + mv.dx_mm + ' dY=' + mv.dy_mm + ' mm';
        rows.push({
          domain: 'placement',
          domainLabel: '布局',
          kind: 'modified',
          ref,
          value: '',
          footprint: '',
          lcsc_part: '',
          layer,
          base_value: baseLayer,
          head_value: headLayer,
          dx_mm: dx,
          dy_mm: dy,
          desc,
          delta,
          searchText: [ref, layer, baseLayer, headLayer, desc, delta, 'placement', '布局', 'modified', '修改'].join(' ').toLowerCase(),
        });
      });
      const nd = (diff && diff.netlist_diff) || {};
      (nd.added_nets || []).forEach((n) => {
        const ref = String(n || '');
        rows.push({
          domain: 'netlist',
          domainLabel: '网表',
          kind: 'added',
          ref,
          value: '',
          footprint: '',
          lcsc_part: '',
          layer: '',
          base_value: '',
          head_value: ref,
          dx_mm: '',
          dy_mm: '',
          desc: '新增网络',
          delta: '网表',
          searchText: [ref, '新增网络', '网表', 'netlist', 'added', '新增'].join(' ').toLowerCase(),
        });
      });
      (nd.removed_nets || []).forEach((n) => {
        const ref = String(n || '');
        rows.push({
          domain: 'netlist',
          domainLabel: '网表',
          kind: 'removed',
          ref,
          value: '',
          footprint: '',
          lcsc_part: '',
          layer: '',
          base_value: ref,
          head_value: '',
          dx_mm: '',
          dy_mm: '',
          desc: '删除网络',
          delta: '网表',
          searchText: [ref, '删除网络', '网表', 'netlist', 'removed', '删除'].join(' ').toLowerCase(),
        });
      });
      (nd.pin_reassignments || []).forEach((p) => {
        const ref = String(p.pin_ref || '');
        const baseNet = String(p.base_net || 'NC');
        const headNet = String(p.head_net || 'NC');
        const desc = baseNet + ' → ' + headNet;
        rows.push({
          domain: 'netlist',
          domainLabel: '网表',
          kind: 'modified',
          ref,
          value: '',
          footprint: '',
          lcsc_part: '',
          layer: '',
          base_value: baseNet,
          head_value: headNet,
          dx_mm: '',
          dy_mm: '',
          desc,
          delta: '引脚重连',
          searchText: [ref, baseNet, headNet, desc, '引脚重连', '网表', 'netlist', 'modified', '修改'].join(' ').toLowerCase(),
        });
      });
      return rows;
    }

    function getFilteredBomRows(diff) {
      const allRows = collectBomNetlistRows(diff);
      const q = String(revUi.bomQuery || '').trim().toLowerCase();
      const dom = revUi.bomDomain || 'all';
      const kind = revUi.bomKind || 'all';
      const filtered = allRows.filter((r) => {
        if (dom !== 'all' && r.domain !== dom) return false;
        if (kind !== 'all' && r.kind !== kind) return false;
        if (q && !r.searchText.includes(q)) return false;
        return true;
      });
      if (revUi.bomSortCol) {
        const col = revUi.bomSortCol;
        const dir = revUi.bomSortDir === 'desc' ? -1 : 1;
        const kindRank = { added: 0, removed: 1, modified: 2 };
        filtered.sort((a, b) => {
          if (col === 'kind') {
            const ka = kindRank[a.kind] ?? 9;
            const kb = kindRank[b.kind] ?? 9;
            if (ka !== kb) return (ka - kb) * dir;
          }
          const va = String(a[col] || '');
          const vb = String(b[col] || '');
          const cmp = va.localeCompare(vb, undefined, { numeric: true, sensitivity: 'base' });
          if (cmp !== 0) return cmp * dir;
          return String(a.ref || '').localeCompare(String(b.ref || ''), undefined, { numeric: true, sensitivity: 'base' }) * dir;
        });
      }
      return { allRows, filtered };
    }

    function buildBomNetlistCsv(diff, opts) {
      const rows = opts && opts.all ? collectBomNetlistRows(diff) : getFilteredBomRows(diff).filtered;
      const escCsv = (v) => {
        const s = String(v == null ? '' : v);
        return /[",\r\n]/.test(s) ? ('"' + s.replace(/"/g, '""') + '"') : s;
      };
      const lines = ['domain,change_type,ref,value,footprint,lcsc_part,layer,base_value,head_value,dx_mm,dy_mm,detail'];
      rows.forEach((r) => {
        lines.push([
          r.domain, r.kind, r.ref, r.value, r.footprint, r.lcsc_part,
          r.layer, r.base_value, r.head_value, r.dx_mm, r.dy_mm, r.desc,
        ].map(escCsv).join(','));
      });
      return lines.join('\n') + '\n';
    }

    function exportBomNetlistCsv(opts) {
      const diff = vcsCurrentDiff();
      if (!diff || state.vcs.diffBusy) {
        showBanner('请先运行当前版本的对比，再导出 BOM 与网表变更。', 'warn');
        return;
      }
      const bLbl = formatRefFilenameSegment(state.vcs.diffBaseRef);
      const hLbl = formatRefFilenameSegment(state.vcs.diffHeadRef);
      const suffix = opts && opts.all ? '_all' : '';
      const fname = 'eprjphys_bom_' + bLbl + '_vs_' + hLbl + suffix + '.csv';
      downloadTextBlob(buildBomNetlistCsv(diff, opts), fname, 'text/csv;charset=utf-8');
      showBanner('BOM 与网表变更表已导出：' + fname, 'ok');
    }

    function inferPhysicsTab(metric) {
      const m = String(metric || '').toLowerCase();
      if (m.includes('via')) return 'vias';
      if (m.includes('return') || m.includes('split')) return 'splits';
      if (m.includes('impedance')) return 'impedance';
      return 'overview';
    }

    function navigateToPhysicsAttribution(attr) {
      if (!attr) return;
      const targetNet = attr.target && attr.target !== 'board' ? String(attr.target) : undefined;
      const tab = inferPhysicsTab(attr.metric);
      Router.navigate('physics', { net: targetNet, tab });
    }

    function buildAttrProvenance(attr, ctx) {
      const dp = vcsCurrentDiff()?.provenance || {};
      const cond = dp.conditions || (ctx && ctx.conditions) || {};
      const scope = attr && attr.target && attr.target !== 'board' ? 'net' : 'board';
      return {
        scope,
        net: scope === 'net' ? String(attr.target) : null,
        revision: {
          kind: state.vcs.diffHeadRef === '__WORKDIR__' ? 'working' : 'commit',
          sha: state.vcs.diffHeadRef === '__WORKDIR__'
            ? (ctx && ctx.revision && ctx.revision.sha)
            : state.vcs.diffHeadRef,
          dirty: state.vcs.diffHeadRef === '__WORKDIR__' ? Boolean(ctx && ctx.revision && ctx.revision.dirty) : false,
        },
        conditions: cond,
        source: dp.source || 'solved',
        computed_at: dp.computed_at || null,
      };
    }

    function renderAttrMetricAtom(attr, ctx, opts) {
      const o = opts || {};
      const rawKey = String(attr.metric || '');
      const catalogKey = ATTR_METRIC_MAP[rawKey] || rawKey;
      const spec = AppStore.getMetricSpec(catalogKey);
      let unit = spec ? spec.unit : (attr.unit && attr.unit !== 'count' ? String(attr.unit) : '');
      if (unit === 'C') unit = '°C';
      const digits = spec && spec.digits != null ? spec.digits : 2;
      const baseNum = edsNum(attr.base_value);
      const headNum = edsNum(attr.head_value);
      const subtext = (baseNum != null && headNum != null)
        ? ('A ' + baseNum.toFixed(digits) + (unit ? ' ' + unit : '') + ' → B ' + headNum.toFixed(digits) + (unit ? ' ' + unit : ''))
        : '';
      const atomHtml = EDS.MetricAtom({
        metricKey: catalogKey,
        label: spec ? spec.label_zh : rawKey,
        value: headNum,
        baseline: baseNum,
        unit,
        digits,
        kind: spec ? spec.kind : 'absolute',
        subtext,
        compact: Boolean(o.compact),
        provenance: buildAttrProvenance(attr, ctx),
      });
      const causes = Array.isArray(attr.suspected_causes) ? attr.suspected_causes.slice(0, 4) : [];
      const causeHtml = causes.map((c) =>
        '<button type="button" class="ws-rev-cause-btn" data-cause-ecn="' + escapeHtml(c.ecn_id) + '">' +
        escapeHtml(c.ecn_id) + '</button>'
      ).join('');
      const openBtnHtml =
        '<button type="button" class="btn btn-xs ws-rev-open-phy" data-open-physics="' + escapeHtml(String(o.attrIndex != null ? o.attrIndex : 0)) + '">' +
          '打开物理热图 →' +
        '</button>';
      const inlineItems = causeHtml + openBtnHtml;
      const chipsIdx = atomHtml.lastIndexOf('<div class="eds-ma-chips">');
      let cardInnerHtml;
      if (chipsIdx !== -1 && atomHtml.endsWith('</div></div>')) {
        cardInnerHtml = atomHtml.slice(0, -12) + inlineItems + '</div></div>';
      } else if (atomHtml.endsWith('</div>')) {
        cardInnerHtml = atomHtml.slice(0, -6) + '<div class="eds-ma-chips">' + inlineItems + '</div></div>';
      } else {
        cardInnerHtml = atomHtml + '<div class="eds-ma-chips">' + inlineItems + '</div>';
      }
      const idxAttr = o.attrIndex != null ? ' data-attr-idx="' + o.attrIndex + '"' : '';
      return '<div class="ws-rev-attr-card"' + idxAttr + '>' + cardInnerHtml + '</div>';
    }

    // ===== Canvas Camera & Rendering =====
    function getCanvasEl() {
      if (!revUi.panel) return null;
      if ((state.vcs.diffMode || 'overlay') === 'side-by-side') {
        const cvA = revUi.panel.querySelector('#wsRevCanvasA');
        if (cvA) return cvA;
      }
      return revUi.panel.querySelector('#wsRevCanvas');
    }

    function getDualCanvasEls() {
      if (!revUi.panel) return [null, null];
      return [
        revUi.panel.querySelector('#wsRevCanvasA'),
        revUi.panel.querySelector('#wsRevCanvasB'),
      ];
    }

    function fitBbox(bbox, animate) {
      const cv = getCanvasEl();
      if (!cv || !bbox || bbox.length !== 4) return;
      const rect = cv.getBoundingClientRect();
      const w = Math.max(rect.width, 160);
      const h = Math.max(rect.height, 140);
      const bw = Math.max(bbox[2] - bbox[0], 1.5);
      const bh = Math.max(bbox[3] - bbox[1], 1.5);
      const pad = 0.14;
      const scale = Math.max(0.5, Math.min((w * (1 - 2 * pad)) / bw, (h * (1 - 2 * pad)) / bh, 180));
      const cx = 0.5 * (bbox[0] + bbox[2]);
      const cy = 0.5 * (bbox[1] + bbox[3]);
      const next = { scale, ox: w * 0.5 - cx * scale, oy: h * 0.5 - cy * scale };
      const d = resolveDeps();
      if (animate) {
        d.AppStore.patchVcs({ diffTargetCam: next }, { silent: true });
      } else {
        d.AppStore.patchVcs({ diffCam: next, diffTargetCam: null }, { silent: true });
      }
    }

    function focusBbox(bbox, deps) {
      const d = resolveDeps(deps);
      if (!bbox || bbox.length !== 4) return;
      const pad = Math.max(2.0, 0.4 * Math.max(bbox[2] - bbox[0], bbox[3] - bbox[1]));
      fitBbox([bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad], true);
      d.AppStore.patchVcs({ diffFocusBox: bbox }, { silent: true });
    }

    function worldToScreen(wx, wy, h) {
      const c = state.vcs.diffCam;
      return [wx * c.scale + c.ox, h - (wy * c.scale + c.oy)];
    }

    function screenToWorld(sx, sy, h) {
      const c = state.vcs.diffCam;
      return [(sx - c.ox) / c.scale, ((h - sy) - c.oy) / c.scale];
    }

    function drawGrid(ctx, w, h) {
      const t = tok();
      const c = state.vcs.diffCam;
      let step = 1;
      if (c.scale < 2.5) step = 10;
      else if (c.scale < 7) step = 5;
      else if (c.scale > 28) step = 0.5;
      const [wx0, wy1] = screenToWorld(0, 0, h);
      const [wx1, wy0] = screenToWorld(w, h, h);
      const startX = Math.floor(wx0 / step) * step;
      const startY = Math.floor(wy0 / step) * step;
      const majorStep = step * 5;
      ctx.lineWidth = 1;

      let hasMinor = false;
      ctx.beginPath();
      for (let x = startX; x <= wx1; x += step) {
        if (Math.abs(Math.round(x / majorStep) * majorStep - x) < 1e-4) continue;
        const sx = x * c.scale + c.ox;
        ctx.moveTo(sx, 0);
        ctx.lineTo(sx, h);
        hasMinor = true;
      }
      for (let y = startY; y <= wy1; y += step) {
        if (Math.abs(Math.round(y / majorStep) * majorStep - y) < 1e-4) continue;
        const sy = h - (y * c.scale + c.oy);
        ctx.moveTo(0, sy);
        ctx.lineTo(w, sy);
        hasMinor = true;
      }
      if (hasMinor) {
        ctx.strokeStyle = t.pcbGrid;
        ctx.globalAlpha = 0.7;
        ctx.stroke();
      }

      let hasMajor = false;
      ctx.beginPath();
      for (let x = startX; x <= wx1; x += step) {
        if (Math.abs(Math.round(x / majorStep) * majorStep - x) >= 1e-4) continue;
        const sx = x * c.scale + c.ox;
        ctx.moveTo(sx, 0);
        ctx.lineTo(sx, h);
        hasMajor = true;
      }
      for (let y = startY; y <= wy1; y += step) {
        if (Math.abs(Math.round(y / majorStep) * majorStep - y) >= 1e-4) continue;
        const sy = h - (y * c.scale + c.oy);
        ctx.moveTo(0, sy);
        ctx.lineTo(w, sy);
        hasMajor = true;
      }
      if (hasMajor) {
        ctx.strokeStyle = t.pcbFrame;
        ctx.globalAlpha = 0.35;
        ctx.stroke();
      }

      ctx.globalAlpha = 1;
    }

    function drawPoly(ctx, pts, h, stroke, fillAlpha, lineW, dash) {
      if (!pts || pts.length < 2) return;
      const c = state.vcs.diffCam;
      ctx.beginPath();
      for (let idx = 0; idx < pts.length; idx++) {
        const p = pts[idx];
        const sx = p[0] * c.scale + c.ox;
        const sy = h - (p[1] * c.scale + c.oy);
        if (idx === 0) ctx.moveTo(sx, sy);
        else ctx.lineTo(sx, sy);
      }
      ctx.closePath();
      if (fillAlpha > 0 && stroke) {
        ctx.globalAlpha = fillAlpha;
        ctx.fillStyle = stroke;
        ctx.fill();
      }
      if (stroke) {
        if (dash) ctx.setLineDash(dash);
        ctx.globalAlpha = 1;
        ctx.strokeStyle = stroke;
        ctx.lineWidth = lineW || 1.5;
        ctx.stroke();
        if (dash) ctx.setLineDash(EMPTY_DASH);
      }
    }

    function drawTrace(ctx, tr, h, color, alpha, dash, outlineMode) {
      const pts = tr.points || [];
      if (pts.length < 2) return;
      const c = state.vcs.diffCam;
      const lw = Math.max(1.5, (tr.width_mm || 0.2) * c.scale);
      ctx.globalAlpha = alpha;
      ctx.strokeStyle = color;
      ctx.lineJoin = 'round';
      ctx.beginPath();
      for (let idx = 0; idx < pts.length; idx++) {
        const p = pts[idx];
        const sx = p[0] * c.scale + c.ox;
        const sy = h - (p[1] * c.scale + c.oy);
        if (idx === 0) ctx.moveTo(sx, sy);
        else ctx.lineTo(sx, sy);
      }
      if (outlineMode && lw > 5.0) {
        ctx.lineCap = dash ? 'butt' : 'round';
        ctx.lineWidth = lw;
        if (dash) ctx.setLineDash([Math.max(6, Math.round(lw * 0.55)), Math.max(4, Math.round(lw * 0.35))]);
        ctx.globalAlpha = alpha * (dash ? 0.24 : 0.16);
        ctx.stroke();
        ctx.globalAlpha = alpha;
        ctx.lineWidth = 1.8;
        if (dash) ctx.setLineDash([6, 4]);
        ctx.stroke();
        if (dash) ctx.setLineDash(EMPTY_DASH);
      } else if (dash) {
        ctx.lineCap = 'butt';
        ctx.setLineDash([Math.max(5, Math.round(lw * 0.9)), Math.max(4, Math.round(lw * 0.6))]);
        ctx.lineWidth = lw;
        ctx.stroke();
        ctx.setLineDash(EMPTY_DASH);
      } else {
        ctx.lineCap = 'round';
        ctx.lineWidth = lw;
        ctx.stroke();
      }
    }

    function drawVia(ctx, via, h, color, alpha, outlineOnly, dash) {
      const t = tok();
      const c = state.vcs.diffCam;
      const sx = via.x_mm * c.scale + c.ox;
      const sy = h - (via.y_mm * c.scale + c.oy);
      const rO = Math.max(2.8, (via.outer_mm || 0.6) * 0.5 * c.scale);
      const rD = Math.max(1.1, (via.drill_mm || 0.3) * 0.5 * c.scale);
      ctx.globalAlpha = alpha;
      if (outlineOnly) {
        if (dash) ctx.setLineDash(dash);
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.7;
        ctx.beginPath(); ctx.arc(sx, sy, rO, 0, Math.PI * 2); ctx.stroke();
        if (dash) ctx.setLineDash(EMPTY_DASH);
        ctx.strokeStyle = t.pcbText;
        ctx.lineWidth = 1.0;
        ctx.beginPath(); ctx.arc(sx, sy, rD, 0, Math.PI * 2); ctx.stroke();
      } else {
        ctx.fillStyle = color;
        ctx.beginPath(); ctx.arc(sx, sy, rO, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = t.pcbBg;
        ctx.beginPath(); ctx.arc(sx, sy, rD, 0, Math.PI * 2); ctx.fill();
      }
    }

    function drawPad(ctx, pad, h, color, alpha, outlineOnly, dash) {
      const c = state.vcs.diffCam;
      const sx = pad.x_mm * c.scale + c.ox;
      const sy = h - (pad.y_mm * c.scale + c.oy);
      const pw = Math.max(2.6, (pad.w_mm || 0.5) * c.scale);
      const ph = Math.max(2.6, (pad.h_mm || 0.5) * c.scale);
      ctx.globalAlpha = alpha;
      if (outlineOnly) {
        if (dash) ctx.setLineDash(dash);
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.5;
        ctx.strokeRect(sx - pw * 0.5, sy - ph * 0.5, pw, ph);
        if (dash) ctx.setLineDash(EMPTY_DASH);
      } else {
        ctx.fillStyle = color;
        ctx.fillRect(sx - pw * 0.5, sy - ph * 0.5, pw, ph);
      }
    }

    function drawComp(ctx, comp, h, color, alpha, dash) {
      const bb = comp.bbox_mm;
      if (!bb || bb.length !== 4) return;
      const t = tok();
      const c = state.vcs.diffCam;
      const x0 = bb[0] * c.scale + c.ox;
      const y1 = h - (bb[3] * c.scale + c.oy);
      const x1 = bb[2] * c.scale + c.ox;
      const y0 = h - (bb[1] * c.scale + c.oy);
      ctx.globalAlpha = alpha;
      if (dash) ctx.setLineDash(dash);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.4;
      ctx.strokeRect(x0, y1, Math.max(x1 - x0, 4), Math.max(y0 - y1, 4));
      if (dash) ctx.setLineDash(EMPTY_DASH);
      if (revUi.showLabels && c.scale >= 3.0 && comp.refdes) {
        ctx.fillStyle = color;
        ctx.font = '600 11px ' + t.fontMono;
        ctx.fillText(comp.refdes, x0 + 2, y1 - 3);
      }
    }

    function renderSnapshotGeom(ctx, geom, w, h, overrideColor, alphaBoost) {
      if (!geom) return;
      const t = tok();
      const diff = vcsCurrentDiff();
      const f = ensureFiltersState();
      const layersMap = f.layers;
      const kindsMap = f.kinds;
      const iso = getActiveIsolationTarget(diff);
      const dimFactor = 0.1;
      const bounds = ensureGeomBounds(geom);
      const [vx0, vy0, vx1, vy1] = getVisibleWorldBounds(w, h);

      ctx.save();
      if (kindsMap.outline !== false) {
        const outline = geom.outline || [];
        for (let i = 0; i < outline.length; i++) {
          drawPoly(ctx, outline[i], h, overrideColor || t.layerOutline, iso ? 0.01 : 0.03, 1.4);
        }
      }
      if (kindsMap.pours !== false) {
        const pours = geom.pours || [];
        const pourBounds = bounds.pours;
        for (let i = 0; i < pours.length; i++) {
          const off = i * 4;
          if (pourBounds[off + 2] < vx0 || pourBounds[off] > vx1 || pourBounds[off + 3] < vy0 || pourBounds[off + 1] > vy1) continue;
          const pr = pours[i];
          if (pr.layer && layersMap[pr.layer] === false) continue;
          const match = iso ? matchesIsolation(pr, iso) : true;
          const col = match ? (overrideColor || layerColor(pr.layer)) : (overrideColor || t.unchanged);
          const fillA = match ? (0.12 * alphaBoost) : (0.015 * alphaBoost);
          drawPoly(ctx, pr.points, h, col, fillA, match ? 1.1 : 0.8);
        }
      }
      if (kindsMap.traces !== false) {
        const traces = geom.traces || [];
        const traceBounds = bounds.traces;
        for (let i = 0; i < traces.length; i++) {
          const off = i * 4;
          if (traceBounds[off + 2] < vx0 || traceBounds[off] > vx1 || traceBounds[off + 3] < vy0 || traceBounds[off + 1] > vy1) continue;
          const tr = traces[i];
          if (tr.layer && layersMap[tr.layer] === false) continue;
          const match = iso ? matchesIsolation(tr, iso) : true;
          const col = match ? (overrideColor || layerColor(tr.layer)) : (overrideColor || t.unchanged);
          drawTrace(ctx, tr, h, col, match ? alphaBoost : (alphaBoost * dimFactor), null, false);
        }
      }
      if (kindsMap.pads !== false) {
        const pads = geom.pads || [];
        const padBounds = bounds.pads;
        for (let i = 0; i < pads.length; i++) {
          const off = i * 4;
          if (padBounds[off + 2] < vx0 || padBounds[off] > vx1 || padBounds[off + 3] < vy0 || padBounds[off + 1] > vy1) continue;
          const pd = pads[i];
          if (pd.layer && layersMap[pd.layer] === false) continue;
          const match = iso ? matchesIsolation(pd, iso) : true;
          const col = match ? (overrideColor || layerColor(pd.layer)) : (overrideColor || t.unchanged);
          drawPad(ctx, pd, h, col, match ? alphaBoost : (alphaBoost * dimFactor), false, null);
        }
      }
      if (kindsMap.vias !== false) {
        const vias = geom.vias || [];
        const viaBounds = bounds.vias;
        for (let i = 0; i < vias.length; i++) {
          const off = i * 4;
          if (viaBounds[off + 2] < vx0 || viaBounds[off] > vx1 || viaBounds[off + 3] < vy0 || viaBounds[off + 1] > vy1) continue;
          const v = vias[i];
          if (v.layer && layersMap[v.layer] === false) continue;
          const match = iso ? matchesIsolation(v, iso) : true;
          const col = match ? (overrideColor || t.layerMulti) : (overrideColor || t.unchanged);
          drawVia(ctx, v, h, col, match ? alphaBoost : (alphaBoost * dimFactor), false, null);
        }
      }
      if (kindsMap.components !== false) {
        const comps = geom.components || [];
        const compBounds = bounds.components;
        for (let i = 0; i < comps.length; i++) {
          const off = i * 4;
          if (compBounds[off + 2] < vx0 || compBounds[off] > vx1 || compBounds[off + 3] < vy0 || compBounds[off + 1] > vy1) continue;
          const c = comps[i];
          if (c.layer && layersMap[c.layer] === false) continue;
          const match = iso ? matchesIsolation(c, iso) : true;
          const col = match ? (overrideColor || t.layerSilkTop) : (overrideColor || t.unchanged);
          drawComp(ctx, c, h, col, match ? (alphaBoost * 0.85) : (alphaBoost * dimFactor), null);
        }
      }
      ctx.restore();
    }

    function renderDiffOverlay(ctx, diff, w, h) {
      const t = tok();
      const iso = getActiveIsolationTarget(diff);
      const dimA = 0.1;
      const overlayBounds = ensureDiffOverlayBounds(diff);
      const [vx0, vy0, vx1, vy1] = getVisibleWorldBounds(w, h);

      ctx.save();
      if (!state.vcs.diffOnly) {
        renderSnapshotGeom(ctx, diff.base_geometry, w, h, t.unchanged, t.unchangedAlpha);
      } else if (kindVisible('outline')) {
        for (const ring of ((diff.head_geometry || {}).outline || [])) {
          drawPoly(ctx, ring, h, t.pcbFrame, 0, 1.3);
        }
      }
      const remDash = [5, 3];
      for (const [layer, cats] of Object.entries(diff.layer_diff || {})) {
        if (!layerVisible(layer)) continue;
        const lb = overlayBounds && overlayBounds.layers[layer];
        if (kindVisible('pours')) {
          const poursRem = (cats.pours && cats.pours.removed) || [];
          for (let i = 0; i < poursRem.length; i++) {
            const off = i * 4;
            if (lb && (lb.poursRemoved[off + 2] < vx0 || lb.poursRemoved[off] > vx1 || lb.poursRemoved[off + 3] < vy0 || lb.poursRemoved[off + 1] > vy1)) continue;
            const p = poursRem[i];
            const match = matchesIsolation(p, iso);
            drawPoly(ctx, p.points, h, match ? t.removed : t.unchanged, 0, match ? 1.7 : 0.8, remDash);
          }
          const poursAdd = (cats.pours && cats.pours.added) || [];
          for (let i = 0; i < poursAdd.length; i++) {
            const off = i * 4;
            if (lb && (lb.poursAdded[off + 2] < vx0 || lb.poursAdded[off] > vx1 || lb.poursAdded[off + 3] < vy0 || lb.poursAdded[off + 1] > vy1)) continue;
            const p = poursAdd[i];
            const match = matchesIsolation(p, iso);
            drawPoly(ctx, p.points, h, match ? t.added : t.unchanged, match ? 0.08 : 0.01, match ? 1.7 : 0.8);
          }
          const poursMod = (cats.pours && cats.pours.modified) || [];
          for (let i = 0; i < poursMod.length; i++) {
            const off = i * 4;
            const m = poursMod[i];
            const match = matchesIsolation(m, iso);
            if (!lb || (lb.poursModBase[off + 2] >= vx0 && lb.poursModBase[off] <= vx1 && lb.poursModBase[off + 3] >= vy0 && lb.poursModBase[off + 1] <= vy1)) {
              drawPoly(ctx, m.base.points, h, match ? t.removed : t.unchanged, 0, match ? 1.0 : 0.7, remDash);
            }
            if (!lb || (lb.poursModHead[off + 2] >= vx0 && lb.poursModHead[off] <= vx1 && lb.poursModHead[off + 3] >= vy0 && lb.poursModHead[off + 1] <= vy1)) {
              drawPoly(ctx, m.head.points, h, match ? t.modified : t.unchanged, match ? 0.08 : 0.01, match ? 1.7 : 0.8);
            }
          }
        }
        if (kindVisible('traces')) {
          const tracesRem = (cats.traces && cats.traces.removed) || [];
          for (let i = 0; i < tracesRem.length; i++) {
            const off = i * 4;
            if (lb && (lb.tracesRemoved[off + 2] < vx0 || lb.tracesRemoved[off] > vx1 || lb.tracesRemoved[off + 3] < vy0 || lb.tracesRemoved[off + 1] > vy1)) continue;
            const tr = tracesRem[i];
            const match = matchesIsolation(tr, iso);
            drawTrace(ctx, tr, h, match ? t.removed : t.unchanged, match ? 0.95 : dimA, remDash, true);
          }
          const tracesAdd = (cats.traces && cats.traces.added) || [];
          for (let i = 0; i < tracesAdd.length; i++) {
            const off = i * 4;
            if (lb && (lb.tracesAdded[off + 2] < vx0 || lb.tracesAdded[off] > vx1 || lb.tracesAdded[off + 3] < vy0 || lb.tracesAdded[off + 1] > vy1)) continue;
            const tr = tracesAdd[i];
            const match = matchesIsolation(tr, iso);
            drawTrace(ctx, tr, h, match ? t.added : t.unchanged, match ? 0.95 : dimA, null, true);
          }
          const tracesMod = (cats.traces && cats.traces.modified) || [];
          for (let i = 0; i < tracesMod.length; i++) {
            const off = i * 4;
            const m = tracesMod[i];
            const match = matchesIsolation(m, iso);
            if (!lb || (lb.tracesModBase[off + 2] >= vx0 && lb.tracesModBase[off] <= vx1 && lb.tracesModBase[off + 3] >= vy0 && lb.tracesModBase[off + 1] <= vy1)) {
              drawTrace(ctx, m.base, h, match ? t.removed : t.unchanged, match ? 0.48 : dimA, remDash, true);
            }
            if (!lb || (lb.tracesModHead[off + 2] >= vx0 && lb.tracesModHead[off] <= vx1 && lb.tracesModHead[off + 3] >= vy0 && lb.tracesModHead[off + 1] <= vy1)) {
              drawTrace(ctx, m.head, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, null, true);
            }
          }
        }
        if (kindVisible('pads')) {
          const padsRem = (cats.pads && cats.pads.removed) || [];
          for (let i = 0; i < padsRem.length; i++) {
            const off = i * 4;
            if (lb && (lb.padsRemoved[off + 2] < vx0 || lb.padsRemoved[off] > vx1 || lb.padsRemoved[off + 3] < vy0 || lb.padsRemoved[off + 1] > vy1)) continue;
            const p = padsRem[i];
            const match = matchesIsolation(p, iso);
            drawPad(ctx, p, h, match ? t.removed : t.unchanged, match ? 0.95 : dimA, true, remDash);
          }
          const padsAdd = (cats.pads && cats.pads.added) || [];
          for (let i = 0; i < padsAdd.length; i++) {
            const off = i * 4;
            if (lb && (lb.padsAdded[off + 2] < vx0 || lb.padsAdded[off] > vx1 || lb.padsAdded[off + 3] < vy0 || lb.padsAdded[off + 1] > vy1)) continue;
            const p = padsAdd[i];
            const match = matchesIsolation(p, iso);
            drawPad(ctx, p, h, match ? t.added : t.unchanged, match ? 0.95 : dimA, true, null);
          }
          const padsMod = (cats.pads && cats.pads.modified) || [];
          for (let i = 0; i < padsMod.length; i++) {
            const off = i * 4;
            if (lb && (lb.padsModHead[off + 2] < vx0 || lb.padsModHead[off] > vx1 || lb.padsModHead[off + 3] < vy0 || lb.padsModHead[off + 1] > vy1)) continue;
            const m = padsMod[i];
            const match = matchesIsolation(m, iso);
            drawPad(ctx, m.head, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, true, null);
          }
        }
        if (kindVisible('vias')) {
          const viasRem = (cats.vias && cats.vias.removed) || [];
          for (let i = 0; i < viasRem.length; i++) {
            const off = i * 4;
            if (lb && (lb.viasRemoved[off + 2] < vx0 || lb.viasRemoved[off] > vx1 || lb.viasRemoved[off + 3] < vy0 || lb.viasRemoved[off + 1] > vy1)) continue;
            const v = viasRem[i];
            const match = matchesIsolation(v, iso);
            drawVia(ctx, v, h, match ? t.removed : t.unchanged, match ? 0.95 : dimA, true, remDash);
          }
          const viasAdd = (cats.vias && cats.vias.added) || [];
          for (let i = 0; i < viasAdd.length; i++) {
            const off = i * 4;
            if (lb && (lb.viasAdded[off + 2] < vx0 || lb.viasAdded[off] > vx1 || lb.viasAdded[off + 3] < vy0 || lb.viasAdded[off + 1] > vy1)) continue;
            const v = viasAdd[i];
            const match = matchesIsolation(v, iso);
            drawVia(ctx, v, h, match ? t.added : t.unchanged, match ? 0.95 : dimA, true, null);
          }
          const viasMod = (cats.vias && cats.vias.modified) || [];
          for (let i = 0; i < viasMod.length; i++) {
            const off = i * 4;
            if (lb && (lb.viasModHead[off + 2] < vx0 || lb.viasModHead[off] > vx1 || lb.viasModHead[off + 3] < vy0 || lb.viasModHead[off + 1] > vy1)) continue;
            const m = viasMod[i];
            const match = matchesIsolation(m, iso);
            drawVia(ctx, m.head, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, true, null);
          }
        }
      }
      if (kindVisible('components')) {
        const bd = diff.bom_diff || {};
        const bomRem = bd.removed || [];
        for (let i = 0; i < bomRem.length; i++) {
          const off = i * 4;
          if (overlayBounds && (overlayBounds.bomRemoved[off + 2] < vx0 || overlayBounds.bomRemoved[off] > vx1 || overlayBounds.bomRemoved[off + 3] < vy0 || overlayBounds.bomRemoved[off + 1] > vy1)) continue;
          const c = bomRem[i];
          if (c.layer && !layerVisible(c.layer)) continue;
          const match = matchesIsolation(c, iso);
          drawComp(ctx, c, h, match ? t.removed : t.unchanged, match ? 0.95 : dimA, remDash);
        }
        const bomAdd = bd.added || [];
        for (let i = 0; i < bomAdd.length; i++) {
          const off = i * 4;
          if (overlayBounds && (overlayBounds.bomAdded[off + 2] < vx0 || overlayBounds.bomAdded[off] > vx1 || overlayBounds.bomAdded[off + 3] < vy0 || overlayBounds.bomAdded[off + 1] > vy1)) continue;
          const c = bomAdd[i];
          if (c.layer && !layerVisible(c.layer)) continue;
          const match = matchesIsolation(c, iso);
          drawComp(ctx, c, h, match ? t.added : t.unchanged, match ? 0.95 : dimA, null);
        }
        const bomMod = bd.modified || [];
        for (let i = 0; i < bomMod.length; i++) {
          const off = i * 4;
          if (overlayBounds && (overlayBounds.bomModified[off + 2] < vx0 || overlayBounds.bomModified[off] > vx1 || overlayBounds.bomModified[off + 3] < vy0 || overlayBounds.bomModified[off + 1] > vy1)) continue;
          const m = bomMod[i];
          const match = matchesIsolation(m, iso);
          drawComp(ctx, { refdes: m.refdes, bbox_mm: m.bbox_mm }, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, null);
        }
        const placement = diff.placement_diff || [];
        for (let i = 0; i < placement.length; i++) {
          const off = i * 4;
          if (overlayBounds && (overlayBounds.placement[off + 2] < vx0 || overlayBounds.placement[off] > vx1 || overlayBounds.placement[off + 3] < vy0 || overlayBounds.placement[off + 1] > vy1)) continue;
          const mv = placement[i];
          const match = matchesIsolation(mv, iso);
          drawComp(ctx, { refdes: mv.refdes, bbox_mm: mv.bbox_mm }, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, null);
        }
      }
      ctx.restore();
    }

    function getCachedLayerDraw(slot, diff, w, h, tw, th, dpr) {
      const entry = revUi.cache[slot];
      const staticKey = buildStaticCacheKey(slot, diff, dpr);
      const cam = state.vcs.diffCam;

      // Active gesture fast-path: reproject cached bitmap in O(1) when covered & within scale ratio
      if (isGestureActive() && entry.canvas && entry.diff === diff && entry.meta && entry.meta.staticKey === staticKey) {
        const rect = computeReprojectRect(entry.meta, diff, w, h);
        if (rect) {
          return {
            canvas: entry.canvas,
            dx: rect[0],
            dy: rect[1],
            dw: rect[2],
            dh: rect[3],
            smooth: true,
          };
        }
      }

      const pad = computeGesturePadding(diff, w, h, tw, th, dpr);
      const fullW = w + pad.left + pad.right;
      const fullH = h + pad.top + pad.bottom;
      const offTw = pad === NO_PADDING ? tw : Math.max(1, Math.floor(fullW * dpr));
      const offTh = pad === NO_PADDING ? th : Math.max(1, Math.floor(fullH * dpr));
      const blitFullW = offTw / dpr;
      const blitFullH = offTh / dpr;
      const key = buildExactCacheKey(staticKey, fullW, fullH, pad.left, pad.top, cam);

      if (entry.canvas && entry.diff === diff && entry.key === key) {
        return {
          canvas: entry.canvas,
          dx: pad.left ? -pad.left : 0,
          dy: pad.top ? -pad.top : 0,
          dw: blitFullW,
          dh: blitFullH,
          smooth: false,
        };
      }

      const off = ensureOffscreenCanvas(entry, offTw, offTh);
      const octx = off.getContext('2d');
      if (!octx) return null;
      octx.setTransform(1, 0, 0, 1, 0, 0);
      octx.clearRect(0, 0, offTw, offTh);
      octx.setTransform(dpr, 0, 0, dpr, 0, 0);

      const paintSlot = (paintW, paintH) => {
        if (slot === 'base') {
          renderSnapshotGeom(octx, diff.base_geometry, paintW, paintH, null, 0.88);
        } else if (slot === 'head') {
          renderSnapshotGeom(octx, diff.head_geometry, paintW, paintH, null, 0.92);
        } else {
          renderDiffOverlay(octx, diff, paintW, paintH);
        }
      };

      const paintOx = cam.ox + pad.left;
      const paintOy = cam.oy + pad.bottom;
      if (pad === NO_PADDING) {
        paintSlot(w, h);
      } else {
        const prevCam = state.vcs.diffCam;
        resolveDeps().AppStore.patchVcs({ diffCam: { scale: prevCam.scale, ox: paintOx, oy: paintOy } }, { silent: true });
        try {
          paintSlot(fullW, fullH);
        } finally {
          resolveDeps().AppStore.patchVcs({ diffCam: prevCam }, { silent: true });
        }
      }

      entry.diff = diff;
      entry.key = key;
      entry.meta = {
        staticKey,
        scale: cam.scale,
        ox: paintOx,
        oy: paintOy,
        camH: fullH,
        blitW: blitFullW,
        blitH: blitFullH,
      };
      return {
        canvas: off,
        dx: pad.left ? -pad.left : 0,
        dy: pad.top ? -pad.top : 0,
        dw: blitFullW,
        dh: blitFullH,
        smooth: false,
      };
    }

    function blitCachedLayer(ctx, drawInfo) {
      if (drawInfo.smooth) {
        ctx.save();
        ctx.imageSmoothingEnabled = true;
        ctx.drawImage(drawInfo.canvas, drawInfo.dx, drawInfo.dy, drawInfo.dw, drawInfo.dh);
        ctx.restore();
      } else {
        ctx.drawImage(drawInfo.canvas, drawInfo.dx, drawInfo.dy, drawInfo.dw, drawInfo.dh);
      }
    }

    function drawCrosshair(ctx, w, h) {
      const cw = state.vcs.diffCursorWorld;
      if (!cw || cw.length < 2) return;
      const [sx, sy] = worldToScreen(cw[0], cw[1], h);
      const t = tok();
      ctx.save();
      ctx.strokeStyle = t.focus;
      ctx.globalAlpha = 0.65;
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(sx, 0);
      ctx.lineTo(sx, h);
      ctx.moveTo(0, sy);
      ctx.lineTo(w, sy);
      ctx.stroke();
      ctx.restore();
    }

    function findSnapPoint(diff, wx, wy) {
      if (!diff) return null;
      const tol = 10 / Math.max(state.vcs.diffCam.scale, 1);
      const spatial = ensureDiffSpatial(diff);
      const query = spatial ? PcbCanvasRender.querySpatialRange : null;
      let bestDist = tol;
      let bestPass = Infinity;
      let bestIdx = Infinity;
      let best = null;
      const qx0 = wx - tol;
      const qy0 = wy - tol;
      const qx1 = wx + tol;
      const qy1 = wy + tol;

      const checkVias = (vias, grid, pass) => {
        if (!vias || !vias.length) return;
        const indices = (grid && query) ? query(grid, qx0, qy0, qx1, qy1) : null;
        if (indices) {
          for (let k = 0; k < indices.length; k++) {
            const idx = indices[k];
            const v = vias[idx];
            if (!layerVisible(v.layer)) continue;
            const dx = (v.x_mm || 0) - wx;
            if (Math.abs(dx) > bestDist) continue;
            const dy = (v.y_mm || 0) - wy;
            if (Math.abs(dy) > bestDist) continue;
            const d = Math.hypot(dx, dy);
            if (d < bestDist || (best !== null && d === bestDist && pass === bestPass && idx < bestIdx)) {
              bestDist = d;
              bestPass = pass;
              bestIdx = idx;
              best = { x: Number(v.x_mm), y: Number(v.y_mm), label: v.net ? ('Via ' + v.net) : 'Via' };
            }
          }
          return;
        }
        for (let idx = 0; idx < vias.length; idx++) {
          const v = vias[idx];
          if (!layerVisible(v.layer)) continue;
          const dx = (v.x_mm || 0) - wx;
          if (Math.abs(dx) > bestDist) continue;
          const dy = (v.y_mm || 0) - wy;
          if (Math.abs(dy) > bestDist) continue;
          const d = Math.hypot(dx, dy);
          if (d < bestDist) {
            bestDist = d;
            bestPass = pass;
            bestIdx = idx;
            best = { x: Number(v.x_mm), y: Number(v.y_mm), label: v.net ? ('Via ' + v.net) : 'Via' };
          }
        }
      };

      const checkPads = (pads, grid, pass) => {
        if (!pads || !pads.length) return;
        const indices = (grid && query) ? query(grid, qx0, qy0, qx1, qy1) : null;
        if (indices) {
          for (let k = 0; k < indices.length; k++) {
            const idx = indices[k];
            const p = pads[idx];
            if (!layerVisible(p.layer)) continue;
            const dx = (p.x_mm || 0) - wx;
            if (Math.abs(dx) > bestDist) continue;
            const dy = (p.y_mm || 0) - wy;
            if (Math.abs(dy) > bestDist) continue;
            const d = Math.hypot(dx, dy);
            if (d < bestDist || (best !== null && d === bestDist && pass === bestPass && idx < bestIdx)) {
              bestDist = d;
              bestPass = pass;
              bestIdx = idx;
              const lbl = p.refdes && p.pin ? (p.refdes + '.' + p.pin) : (p.net || 'Pad');
              best = { x: Number(p.x_mm), y: Number(p.y_mm), label: lbl };
            }
          }
          return;
        }
        for (let idx = 0; idx < pads.length; idx++) {
          const p = pads[idx];
          if (!layerVisible(p.layer)) continue;
          const dx = (p.x_mm || 0) - wx;
          if (Math.abs(dx) > bestDist) continue;
          const dy = (p.y_mm || 0) - wy;
          if (Math.abs(dy) > bestDist) continue;
          const d = Math.hypot(dx, dy);
          if (d < bestDist) {
            bestDist = d;
            bestPass = pass;
            bestIdx = idx;
            const lbl = p.refdes && p.pin ? (p.refdes + '.' + p.pin) : (p.net || 'Pad');
            best = { x: Number(p.x_mm), y: Number(p.y_mm), label: lbl };
          }
        }
      };

      const viasOn = kindVisible('vias');
      const padsOn = kindVisible('pads');
      if (diff.head_geometry) {
        if (viasOn) checkVias(diff.head_geometry.vias, spatial && spatial.headVias, 0);
        if (padsOn) checkPads(diff.head_geometry.pads, spatial && spatial.headPads, 1);
      }
      if (diff.base_geometry) {
        if (viasOn) checkVias(diff.base_geometry.vias, spatial && spatial.baseVias, 2);
        if (padsOn) checkPads(diff.base_geometry.pads, spatial && spatial.basePads, 3);
      }
      return best;
    }

    function getRulerSegment() {
      const r = ensureRulerState();
      if (!r.p1) return null;
      const end = r.p2 || (r.active ? (r.snapPoint || (state.vcs.diffCursorWorld ? { x: state.vcs.diffCursorWorld[0], y: state.vcs.diffCursorWorld[1] } : null)) : null);
      if (!end) return { p1: r.p1, p2: null, dx: 0, dy: 0, dist: 0 };
      const dx = end.x - r.p1.x;
      const dy = end.y - r.p1.y;
      return { p1: r.p1, p2: end, dx, dy, dist: Math.hypot(dx, dy) };
    }

    function updateRulerStatus() {
      const el = revUi.panel && revUi.panel.querySelector('#wsRevMeasure');
      if (!el) return;
      const r = ensureRulerState();
      const seg = getRulerSegment();
      if (seg && seg.p2) {
        el.textContent = '测距 ' + seg.dist.toFixed(2) + ' mm (dx ' + Math.abs(seg.dx).toFixed(2) + ', dy ' + Math.abs(seg.dy).toFixed(2) + ' mm)';
      } else if (r.active && seg && seg.p1) {
        el.textContent = '起点 (' + seg.p1.x.toFixed(2) + ', ' + seg.p1.y.toFixed(2) + ') mm — 点击终点';
      } else if (r.active) {
        el.textContent = '测距模式：点击两点（自动吸附焊盘/过孔）';
      } else {
        el.textContent = '';
      }
    }

    function drawRuler(ctx, h) {
      const r = state.vcs.diffRuler;
      if (!r || (!r.active && !r.p1)) return;
      const t = tok();
      ctx.save();
      if (r.active && r.snapPoint) {
        const [sx, sy] = worldToScreen(r.snapPoint.x, r.snapPoint.y, h);
        ctx.strokeStyle = t.focus;
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.arc(sx, sy, 6, 0, Math.PI * 2);
        ctx.stroke();
      }
      const seg = getRulerSegment();
      if (!seg) {
        ctx.restore();
        return;
      }
      const [x1, y1] = worldToScreen(seg.p1.x, seg.p1.y, h);
      ctx.fillStyle = t.focus;
      ctx.beginPath();
      ctx.arc(x1, y1, 3.5, 0, Math.PI * 2);
      ctx.fill();
      if (seg.p2) {
        const [x2, y2] = worldToScreen(seg.p2.x, seg.p2.y, h);
        ctx.strokeStyle = t.focus;
        ctx.globalAlpha = 0.45;
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();

        ctx.globalAlpha = 1;
        ctx.setLineDash([]);
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(x2, y2, 3.5, 0, Math.PI * 2);
        ctx.fill();

        const label = seg.dist.toFixed(2) + ' mm (dx ' + Math.abs(seg.dx).toFixed(2) + ', dy ' + Math.abs(seg.dy).toFixed(2) + ')';
        ctx.font = '600 11px ' + t.fontMono;
        const tw = ctx.measureText(label).width;
        const mx = 0.5 * (x1 + x2);
        const my = 0.5 * (y1 + y2) - 14;
        const padX = 6;
        const boxW = tw + padX * 2;
        const boxH = 18;
        ctx.fillStyle = 'rgba(15, 23, 42, 0.88)';
        ctx.fillRect(mx - boxW * 0.5, my - boxH * 0.5, boxW, boxH);
        ctx.strokeStyle = t.focus;
        ctx.lineWidth = 1;
        ctx.strokeRect(mx - boxW * 0.5, my - boxH * 0.5, boxW, boxH);
        ctx.fillStyle = t.accentOn;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(label, mx, my);
      }
      ctx.restore();
    }

    function drawFocusRing(ctx, h) {
      const bb = state.vcs.diffFocusBox;
      if (!bb || bb.length !== 4) return;
      const t = tok();
      const [x0, y1] = worldToScreen(bb[0], bb[3], h);
      const [x1, y0] = worldToScreen(bb[2], bb[1], h);
      ctx.save();
      ctx.strokeStyle = t.focus;
      ctx.lineWidth = 2.0;
      ctx.setLineDash([6, 4]);
      ctx.strokeRect(x0 - 5, y1 - 5, Math.max(x1 - x0, 8) + 10, Math.max(y0 - y1, 8) + 10);
      ctx.restore();
    }

    function drawReviewPins(ctx, h) {
      const rd = state.vcs.reviewData;
      const pins = rd && rd.pins;
      if (!pins || !pins.length) return;
      const t = tok();
      ctx.save();
      pins.forEach((pin, idx) => {
        const isResolved = pin.status === 'resolved';
        if (revUi.hideResolvedPins && isResolved) return;
        const [sx, sy] = worldToScreen(Number(pin.x_mm || 0), Number(pin.y_mm || 0), h);
        const isSelected = revUi.selectedPinId === pin.pin_id;
        const r = isSelected ? 11 : 9;
        ctx.beginPath();
        ctx.arc(sx, sy, r, 0, Math.PI * 2);
        ctx.fillStyle = isResolved ? t.added : t.modified;
        ctx.fill();
        ctx.lineWidth = isSelected ? 2.5 : 1.5;
        ctx.strokeStyle = isSelected ? t.focus : t.accentOn;
        ctx.stroke();
        ctx.fillStyle = t.accentOn;
        ctx.font = 'bold 11px ' + (t.fontMono || 'monospace');
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(String(idx + 1), sx, sy + 0.5);
      });
      ctx.restore();
    }

    function prepCanvas(cv) {
      const dpr = window.devicePixelRatio || 1;
      const rect = cv.getBoundingClientRect();
      if (rect.width < 2 || rect.height < 2) return null;
      const tw = Math.floor(rect.width * dpr);
      const th = Math.floor(rect.height * dpr);
      if (cv.width !== tw || cv.height !== th) {
        cv.width = tw;
        cv.height = th;
      }
      const ctx = cv.getContext('2d');
      if (!ctx) return null;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      return { ctx, w: rect.width, h: rect.height };
    }

    function drawFrame() {
      revUi.rafId = null;
      if (Router.current() !== 'review') return;
      const diff = vcsCurrentDiff();
      if (!diff) {
        invalidateOffscreenCaches(true);
        return;
      }

      if (state.vcs.diffTargetCam) {
        const k = 0.25;
        const c = state.vcs.diffCam;
        const tc = state.vcs.diffTargetCam;
        c.scale += (tc.scale - c.scale) * k;
        c.ox += (tc.ox - c.ox) * k;
        c.oy += (tc.oy - c.oy) * k;
        if (Math.abs(c.scale - tc.scale) < 0.02 && Math.abs(c.ox - tc.ox) < 0.5 && Math.abs(c.oy - tc.oy) < 0.5) {
          resolveDeps().AppStore.patchVcs({ diffCam: Object.assign({}, tc), diffTargetCam: null }, { silent: true });
        }
      }

      const t = tok();
      const mode = state.vcs.diffMode || 'overlay';
      if (mode === 'side-by-side') {
        const [cvA, cvB] = getDualCanvasEls();
        if (!cvA || !cvB) return;
        const pA = prepCanvas(cvA);
        const pB = prepCanvas(cvB);
        if (!pA || !pB) {
          revUi.rafId = requestAnimationFrame(drawFrame);
          return;
        }
        const dpr = window.devicePixelRatio || 1;
        const twA = cvA.width;
        const thA = cvA.height;
        const twB = cvB.width;
        const thB = cvB.height;
        pA.ctx.fillStyle = t.pcbBg;
        pA.ctx.fillRect(0, 0, pA.w, pA.h);
        drawGrid(pA.ctx, pA.w, pA.h);
        const baseDraw = getCachedLayerDraw('base', diff, pA.w, pA.h, twA, thA, dpr);
        if (baseDraw) blitCachedLayer(pA.ctx, baseDraw);
        else renderSnapshotGeom(pA.ctx, diff.base_geometry, pA.w, pA.h, null, 0.9);
        drawFocusRing(pA.ctx, pA.h);
        drawRuler(pA.ctx, pA.h);
        drawCrosshair(pA.ctx, pA.w, pA.h);

        pB.ctx.fillStyle = t.pcbBg;
        pB.ctx.fillRect(0, 0, pB.w, pB.h);
        drawGrid(pB.ctx, pB.w, pB.h);
        const headDraw = getCachedLayerDraw('head', diff, pB.w, pB.h, twB, thB, dpr);
        if (headDraw) blitCachedLayer(pB.ctx, headDraw);
        else renderSnapshotGeom(pB.ctx, diff.head_geometry, pB.w, pB.h, null, 0.92);
        drawFocusRing(pB.ctx, pB.h);
        drawRuler(pB.ctx, pB.h);
        drawCrosshair(pB.ctx, pB.w, pB.h);
      } else {
        const panel = revUi.panel;
        if (!panel) return;
        let cv = revUi.canvasEl;
        if (!cv || revUi.canvasPanel !== panel || !cv.isConnected) {
          cv = panel.querySelector('#wsRevCanvas');
          revUi.canvasEl = cv;
          revUi.canvasPanel = panel;
          revUi.zoomEl = null;
          revUi.lastZoomText = null;
        }
        if (!cv) return;
        const p = prepCanvas(cv);
        if (!p) {
          revUi.rafId = requestAnimationFrame(drawFrame);
          return;
        }
        const { ctx, w, h } = p;
        const dpr = window.devicePixelRatio || 1;
        const tw = cv.width;
        const th = cv.height;
        ctx.fillStyle = t.pcbBg;
        ctx.fillRect(0, 0, w, h);
        drawGrid(ctx, w, h);

        if (mode === 'overlay') {
          const overlayDraw = getCachedLayerDraw('overlay', diff, w, h, tw, th, dpr);
          if (overlayDraw) {
            blitCachedLayer(ctx, overlayDraw);
          } else {
            renderDiffOverlay(ctx, diff, w, h);
          }
        } else if (mode === 'swipe') {
          const swipeFrac = state.vcs.swipeFrac || 0.5;
          const splitX = Math.round(w * swipeFrac);
          const handle = revUi.panel && revUi.panel.querySelector('#wsRevSwipeHandle');
          if (handle) {
            handle.style.left = splitX + 'px';
            const swipePct = Math.round(Math.max(5, Math.min(95, swipeFrac * 100)));
            if (revUi.swipeSlider && typeof revUi.swipeSlider.syncAria === 'function') {
              revUi.swipeSlider.syncAria(swipePct);
            } else {
              handle.setAttribute('aria-valuenow', String(swipePct));
              handle.setAttribute('aria-valuetext', 'A ' + swipePct + '% / B ' + (100 - swipePct) + '%');
            }
          }
          const baseDraw = getCachedLayerDraw('base', diff, w, h, tw, th, dpr);
          const headDraw = getCachedLayerDraw('head', diff, w, h, tw, th, dpr);
          ctx.save();
          ctx.beginPath(); ctx.rect(0, 0, splitX, h); ctx.clip();
          if (baseDraw) blitCachedLayer(ctx, baseDraw);
          else renderSnapshotGeom(ctx, diff.base_geometry, w, h, null, 0.88);
          ctx.restore();
          ctx.save();
          ctx.beginPath(); ctx.rect(splitX, 0, w - splitX, h); ctx.clip();
          if (headDraw) blitCachedLayer(ctx, headDraw);
          else renderSnapshotGeom(ctx, diff.head_geometry, w, h, null, 0.92);
          ctx.restore();
        } else if (mode === 'blink') {
          const slot = state.vcs.blinkShowHead ? 'head' : 'base';
          const blinkDraw = getCachedLayerDraw(slot, diff, w, h, tw, th, dpr);
          if (blinkDraw) {
            blitCachedLayer(ctx, blinkDraw);
          } else if (state.vcs.blinkShowHead) {
            renderSnapshotGeom(ctx, diff.head_geometry, w, h, null, 0.92);
          } else {
            renderSnapshotGeom(ctx, diff.base_geometry, w, h, null, 0.88);
          }
        }
        drawFocusRing(ctx, h);
        drawRuler(ctx, h);
        drawReviewPins(ctx, h);
      }

      const panel = revUi.panel;
      if (panel) {
        let zoomEl = revUi.zoomEl;
        if (!zoomEl || revUi.canvasPanel !== panel || !zoomEl.isConnected) {
          zoomEl = panel.querySelector('#wsRevZoom');
          revUi.zoomEl = zoomEl;
        }
        if (zoomEl) {
          const zoomText = '缩放 ' + Math.round((state.vcs.diffCam.scale / 6) * 100) + '%';
          if (zoomText !== revUi.lastZoomText) {
            revUi.lastZoomText = zoomText;
            zoomEl.textContent = zoomText;
          }
        }
      }

      if (state.vcs.diffTargetCam) {
        revUi.rafId = requestAnimationFrame(drawFrame);
      }
    }

    function scheduleDraw() {
      if (revUi.rafId == null) {
        revUi.rafId = requestAnimationFrame(drawFrame);
      }
    }

    function refitAndDrawCanvas() {
      requestAnimationFrame(() => {
        if (state.vcs.diffData && !state.vcs.diffFocusBox && state.vcs.diffBoardBbox) {
          fitBbox(state.vcs.diffBoardBbox, false);
        }
        scheduleDraw();
      });
    }

    function syncBlinkControls(panelEl) {
      const root = panelEl || revUi.panel;
      if (!root) return;
      const playing = Boolean(state.vcs.blinkPlaying);
      const toggleBtn = root.querySelector('#wsRevBlinkToggle');
      if (toggleBtn) {
        toggleBtn.textContent = playing ? '暂停' : '播放';
        toggleBtn.setAttribute('aria-pressed', playing ? 'true' : 'false');
      }
      const clampedHz = BlinkUtils.clampBlinkHz(state.vcs.blinkHz);
      const hzInput = root.querySelector('#wsRevBlinkHz');
      if (hzInput) {
        hzInput.value = BlinkUtils.formatBlinkHzValue(clampedHz);
      }
      const hzVal = root.querySelector('#wsRevBlinkHzVal');
      if (hzVal) {
        hzVal.textContent = BlinkUtils.formatBlinkHz(clampedHz);
      }
      const badge = root.querySelector('#wsRevBlinkRole');
      if (badge) {
        badge.textContent = state.vcs.blinkShowHead ? 'B' : 'A';
        badge.className = 'eds-role-badge ' + (state.vcs.blinkShowHead ? 'role-b' : 'role-a');
      }
    }

    function stopBlinkLoop() {
      if (revUi.blinkTimerId != null) {
        clearInterval(revUi.blinkTimerId);
        revUi.blinkTimerId = null;
      }
    }

    function pauseBlinkPlayback() {
      if (state.vcs.blinkPlaying) {
        resolveDeps().AppStore.patchVcs({ blinkPlaying: false }, { silent: true });
      }
      stopBlinkLoop();
      syncBlinkControls(revUi.panel);
    }

    function stepBlinkFrame() {
      const nextShowHead = !state.vcs.blinkShowHead;
      resolveDeps().AppStore.patchVcs({ blinkShowHead: nextShowHead }, { silent: true });
      syncBlinkControls(revUi.panel);
      scheduleDraw();
    }

    function bindBlinkEnvListeners() {
      revUi.disposeBlinkEnvListeners?.();
      const unsubMotion = BlinkUtils.subscribeReducedMotion((matches) => {
        if (matches) pauseBlinkPlayback();
      });
      const onVisibilityChange = () => {
        if (typeof document !== 'undefined' && document.hidden) {
          pauseBlinkPlayback();
        }
      };
      if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
        document.addEventListener('visibilitychange', onVisibilityChange);
      }
      revUi.disposeBlinkEnvListeners = () => {
        unsubMotion();
        if (typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
          document.removeEventListener('visibilitychange', onVisibilityChange);
        }
      };
    }

    function startBlinkLoop() {
      if ((state.vcs.diffMode || 'overlay') !== 'blink' || !state.vcs.blinkPlaying) {
        stopBlinkLoop();
        return;
      }
      if (typeof document !== 'undefined' && document.hidden) {
        pauseBlinkPlayback();
        return;
      }
      if (revUi.blinkTimerId != null) return;
      resolveDeps().AppStore.patchVcs({ lastBlinkTick: performance.now() }, { silent: true });
      revUi.blinkTimerId = setInterval(() => {
        if (Router.current() !== 'review' || state.vcs.diffMode !== 'blink' || !state.vcs.blinkPlaying) {
          stopBlinkLoop();
          return;
        }
        if (typeof document !== 'undefined' && document.hidden) {
          pauseBlinkPlayback();
          return;
        }
        const now = performance.now();
        const intervalMs = BlinkUtils.blinkHalfCycleMs(state.vcs.blinkHz);
        if (now - (state.vcs.lastBlinkTick || 0) >= intervalMs) {
          resolveDeps().AppStore.patchVcs({
            lastBlinkTick: now,
            blinkShowHead: !state.vcs.blinkShowHead,
          }, { silent: true });
          const badge = revUi.panel && revUi.panel.querySelector('#wsRevBlinkRole');
          if (badge) {
            badge.textContent = state.vcs.blinkShowHead ? 'B' : 'A';
            badge.className = 'eds-role-badge ' + (state.vcs.blinkShowHead ? 'role-b' : 'role-a');
          }
          scheduleDraw();
        }
      }, 60);
    }

    function hitTestCanvas(wx, wy) {
      const diff = vcsCurrentDiff();
      if (!diff) return null;
      const pinTol = 12 / Math.max(state.vcs.diffCam.scale, 1);
      const pins = currentReviewData().pins || [];
      for (let i = pins.length - 1; i >= 0; i--) {
        const p = pins[i];
        if (revUi.hideResolvedPins && p.status === 'resolved') continue;
        if (Math.hypot(wx - Number(p.x_mm || 0), wy - Number(p.y_mm || 0)) <= pinTol) {
          return { kind: 'pin', item: p, index: i + 1 };
        }
      }
      const spatial = ensureDiffSpatial(diff);
      const query = spatial ? PcbCanvasRender.querySpatialRange : null;
      const tol = 8 / Math.max(state.vcs.diffCam.scale, 1);
      const ecnItems = diff.ecn_items || [];
      if (ecnItems.length) {
        const ecnIndices = (spatial && spatial.ecnItems && query)
          ? query(spatial.ecnItems, wx - tol, wy - tol, wx + tol, wy + tol)
          : null;
        if (ecnIndices) {
          let bestIdx = Infinity;
          for (let k = 0; k < ecnIndices.length; k++) {
            const idx = ecnIndices[k];
            if (idx >= bestIdx) continue;
            const ecn = ecnItems[idx];
            const bb = ecn.bbox_mm;
            if (!bb || bb.length !== 4) continue;
            if (wx >= bb[0] - tol && wx <= bb[2] + tol && wy >= bb[1] - tol && wy <= bb[3] + tol) {
              bestIdx = idx;
            }
          }
          if (bestIdx < Infinity) return { kind: 'ecn', item: ecnItems[bestIdx] };
        } else {
          for (let i = 0; i < ecnItems.length; i++) {
            const ecn = ecnItems[i];
            const bb = ecn.bbox_mm;
            if (!bb || bb.length !== 4) continue;
            if (wx >= bb[0] - tol && wx <= bb[2] + tol && wy >= bb[1] - tol && wy <= bb[3] + tol) {
              return { kind: 'ecn', item: ecn };
            }
          }
        }
      }
      const comps = (diff.head_geometry || {}).components || [];
      if (comps.length) {
        const compIndices = (spatial && spatial.headComps && query)
          ? query(spatial.headComps, wx, wy, wx, wy)
          : null;
        if (compIndices) {
          let bestIdx = Infinity;
          for (let k = 0; k < compIndices.length; k++) {
            const idx = compIndices[k];
            if (idx >= bestIdx) continue;
            const c = comps[idx];
            const bb = c.bbox_mm;
            if (!bb || bb.length !== 4) continue;
            if (wx >= bb[0] && wx <= bb[2] && wy >= bb[1] && wy <= bb[3]) {
              bestIdx = idx;
            }
          }
          if (bestIdx < Infinity) return { kind: 'comp', item: comps[bestIdx] };
        } else {
          for (let i = 0; i < comps.length; i++) {
            const c = comps[i];
            const bb = c.bbox_mm;
            if (!bb || bb.length !== 4) continue;
            if (wx >= bb[0] && wx <= bb[2] && wy >= bb[1] && wy <= bb[3]) {
              return { kind: 'comp', item: c };
            }
          }
        }
      }
      return null;
    }

    function selectPinById(pinId, shouldFocus) {
      const pins = currentReviewData().pins || [];
      const idx = pins.findIndex((p) => p.pin_id === pinId);
      if (idx === -1) return false;
      const pin = pins[idx];
      revUi.selectedPinId = pin.pin_id;
      revUi.selectedEcnId = null;
      AppStore.select({ ws: 'review', kind: 'pin', id: pin.pin_id, item: pin, label: '图钉 #' + (idx + 1) });
      if (shouldFocus) {
        const x = Number(pin.x_mm || 0);
        const y = Number(pin.y_mm || 0);
        focusBbox([x - 2, y - 2, x + 2, y + 2]);
      }
      scheduleDraw();
      return true;
    }

    // ===== Selection & Deep Link Resolution =====
    function selectEcnById(ecnId, shouldFocus, automatic = false) {
      const diff = vcsCurrentDiff();
      const items = (diff && diff.ecn_items) || [];
      const found = items.find((e) => e.id === ecnId) || null;
      if (!found) return false;
      revUi.selectedPinId = null;
      revUi.selectedEcnId = found.id;
      const lbl = found.id + (found.refdes ? (' · ' + found.refdes) : (found.net ? (' · ' + found.net) : ''));
      AppStore.select({ ws: 'review', kind: 'ecn', id: found.id, item: found, label: lbl, automatic });
      if (shouldFocus && found.bbox_mm) {
        focusBbox(found.bbox_mm);
      } else if (found.bbox_mm) {
        resolveDeps().AppStore.patchVcs({ diffFocusBox: found.bbox_mm }, { silent: true });
      }
      updateSelectedTableRow();
      updateEcnStepperUi();
      updateIsolationUi();
      scheduleDraw();
      return true;
    }

    function updateEcnStepperUi() {
      if (!revUi.panel) return;
      const diff = vcsCurrentDiff();
      const filtered = getFilteredEcnItems(diff);
      const total = filtered.length;
      const idx = filtered.findIndex((e) => e.id === revUi.selectedEcnId);
      const text = (idx >= 0 ? (idx + 1) : 0) + ' / ' + total;
      ['#wsRevStepCount', '#wsRevDrawerStepCount'].forEach((sel) => {
        const el = revUi.panel.querySelector(sel);
        if (el) el.textContent = text;
      });
      ['#wsRevStepPrev', '#wsRevStepNext', '#wsRevDrawerStepPrev', '#wsRevDrawerStepNext'].forEach((sel) => {
        const btn = revUi.panel.querySelector(sel);
        if (btn instanceof HTMLButtonElement) btn.disabled = total === 0;
      });
    }

    function stepEcn(delta) {
      const diff = vcsCurrentDiff();
      const filtered = getFilteredEcnItems(diff);
      if (!filtered.length) return false;
      const idx = filtered.findIndex((e) => e.id === revUi.selectedEcnId);
      let nextIdx;
      if (idx === -1) {
        nextIdx = delta >= 0 ? 0 : filtered.length - 1;
      } else {
        nextIdx = (idx + delta + filtered.length) % filtered.length;
      }
      const ok = selectEcnById(filtered[nextIdx].id, true);
      if (ok && revUi.panel) {
        const row = revUi.panel.querySelector('tr[data-ecn-id].selected');
        if (row && typeof row.scrollIntoView === 'function') {
          row.scrollIntoView({ block: 'nearest' });
        }
      }
      return ok;
    }

    function updateIsolationUi() {
      if (!revUi.panel) return;
      const diff = vcsCurrentDiff();
      const iso = ensureIsolationState();
      const target = getActiveIsolationTarget(diff);
      const pill = revUi.panel.querySelector('#wsRevIsolatePill');
      const pillLabel = revUi.panel.querySelector('#wsRevIsolateLabel');
      if (pill && pillLabel) {
        if (target) {
          pillLabel.textContent = '隔离: ' + target.label;
          pill.style.display = '';
        } else {
          pill.style.display = 'none';
        }
      }
      const btnBar = revUi.panel.querySelector('#wsRevIsolateBtn');
      if (btnBar) EDS.syncToggleButton(btnBar, Boolean(iso.active && target));
      const btnSearch = revUi.panel.querySelector('#wsRevIsolateSearch');
      if (btnSearch) EDS.syncToggleButton(btnSearch, Boolean(iso.active && iso.source === 'search'));
    }

    function toggleRulerMode(forceState) {
      const r = ensureRulerState();
      r.active = typeof forceState === 'boolean' ? forceState : !r.active;
      if (!r.active) {
        r.p1 = null;
        r.p2 = null;
        r.snapPoint = null;
      }
      if (revUi.panel) {
        const btn = revUi.panel.querySelector('#wsRevRuler');
        if (btn) EDS.syncToggleButton(btn, r.active);
        const stage = revUi.panel.querySelector('#wsRevStage');
        if (stage) stage.classList.toggle('measuring', r.active);
      }
      updateRulerStatus();
      scheduleDraw();
    }

    function resolveDeepSelect(target) {
      const diff = vcsCurrentDiff();
      if (!diff || !target) return false;
      const items = diff.ecn_items || [];
      let match = null;
      if (typeof target === 'string') {
        const q = target.trim().toLowerCase();
        match = items.find((e) => String(e.id || '').toLowerCase() === q)
          || items.find((e) => String(e.refdes || '').toLowerCase() === q)
          || items.find((e) => String(e.net || '').toLowerCase() === q)
          || items.find((e) => String(e.title || '').toLowerCase().includes(q));
      } else if (typeof target === 'object') {
        const idQ = String(target.ecn_id || target.id || '').toLowerCase();
        const refQ = String(target.refdes || '').toLowerCase();
        const netQ = String(target.net || '').toLowerCase();
        const lyrQ = String(target.layer || '').toLowerCase();
        if (idQ) match = items.find((e) => String(e.id || '').toLowerCase() === idQ);
        if (!match && refQ) match = items.find((e) => String(e.refdes || '').toLowerCase() === refQ);
        if (!match && netQ && lyrQ) {
          match = items.find((e) => String(e.net || '').toLowerCase() === netQ && String(e.layer || '').toLowerCase() === lyrQ);
        }
        if (!match && netQ) match = items.find((e) => String(e.net || '').toLowerCase() === netQ);
        if (!match && edsNum(target.x_mm) != null && edsNum(target.y_mm) != null) {
          const tx = Number(target.x_mm);
          const ty = Number(target.y_mm);
          let bestDist = Infinity;
          for (const e of items) {
            if (!Array.isArray(e.bbox_mm) || e.bbox_mm.length !== 4) continue;
            const cx = 0.5 * (e.bbox_mm[0] + e.bbox_mm[2]);
            const cy = 0.5 * (e.bbox_mm[1] + e.bbox_mm[3]);
            const d = Math.hypot(cx - tx, cy - ty);
            if (d < bestDist) { bestDist = d; match = e; }
          }
        }
      }
      if (match) {
        selectEcnById(match.id, true);
        return true;
      }
      // Clear stale non-ECN selection (e.g. Signoff finding deep-link) when no ECN matched
      if (AppStore.selection && AppStore.selection.ws === 'review' &&
          AppStore.selection.kind !== 'ecn' && AppStore.selection.kind !== 'pin') {
        AppStore.selection = null;
      }
      // Fallback: if finding carries coordinates directly, highlight bbox even without ECN match
      if (typeof target === 'object') {
        if (Array.isArray(target.bbox_mm) && target.bbox_mm.length === 4) {
          focusBbox(target.bbox_mm);
          scheduleDraw();
          return true;
        }
        if (edsNum(target.x_mm) != null && edsNum(target.y_mm) != null) {
          const x = Number(target.x_mm);
          const y = Number(target.y_mm);
          focusBbox([x - 2.5, y - 2.5, x + 2.5, y + 2.5]);
          scheduleDraw();
          return true;
        }
      }
      return false;
    }

    function updateSelectedTableRow() {
      if (!revUi.panel) return;
      revUi.panel.querySelectorAll('tr[data-ecn-id]').forEach((tr) => {
        const isSelected = tr.getAttribute('data-ecn-id') === revUi.selectedEcnId;
        tr.classList.toggle('selected', isSelected);
        const trigger = tr.querySelector('button[data-ecn-trigger]');
        if (trigger) trigger.setAttribute('aria-pressed', String(isSelected));
      });
      revUi.panel.querySelectorAll('tr[data-sch-id]').forEach((tr) => {
        const isSelected = tr.getAttribute('data-sch-id') === revUi.selectedSchId;
        tr.classList.toggle('selected', isSelected);
        const trigger = tr.querySelector('button[data-sch-trigger]');
        if (trigger) trigger.setAttribute('aria-pressed', String(isSelected));
      });
    }

    function getSchematicDiffSection(diff) {
      const sd = diff && diff.schematic_diff;
      if (!sd || typeof sd !== 'object') {
        return {
          available: false,
          status: 'unavailable',
          status_reason: '当前对比版本不包含原理图（.esch2）文件。',
          sheets: [],
          items: [],
          summary: { total_changes: 0, added: 0, removed: 0, modified: 0 },
        };
      }
      return sd;
    }

    function getSchematicChangeCount(diff) {
      const sd = diff && diff.schematic_diff;
      if (!sd || typeof sd !== 'object') return 0;
      if (sd.summary && Number.isFinite(Number(sd.summary.total_changes))) {
        return Number(sd.summary.total_changes);
      }
      return Array.isArray(sd.items) ? sd.items.length : 0;
    }

    function getFilteredSchematicItems(diff) {
      const sd = getSchematicDiffSection(diff);
      const allItems = Array.isArray(sd.items) ? sd.items : [];
      const sheetFilter = revUi.schSheet || 'all';
      const kindFilter = revUi.schKind || 'all';
      const q = String(revUi.schQuery || '').trim().toLowerCase();
      const filtered = allItems.filter((item) => {
        if (sheetFilter !== 'all' && item.sheet_name !== sheetFilter) return false;
        if (kindFilter !== 'all' && item.change_kind !== kindFilter) return false;
        if (!q) return true;
        const matchLabel = item.pcb_match && item.pcb_match.label ? item.pcb_match.label : '';
        return [
          item.id,
          item.sheet_name,
          item.entity,
          item.change_type,
          item.refdes,
          item.net,
          item.base_value,
          item.head_value,
          item.detail,
          matchLabel,
        ].filter(Boolean).join(' ').toLowerCase().includes(q);
      });
      return { sd, allItems, filtered };
    }

    function schematicChangeTypeLabel(item) {
      const map = {
        value_modified: 'Value Modified',
        symbol_modified: 'Symbol Modified',
        symbol_added: 'Symbol Added',
        symbol_removed: 'Symbol Removed',
        power_flag_added: 'Power Added',
        power_flag_removed: 'Power Removed',
        pin_net_reassigned: 'Pin Net Reassigned',
        label_added: 'Label Added',
        label_removed: 'Label Removed',
        port_added: 'Port Added',
        port_removed: 'Port Removed',
        no_connect_added: 'NC Added',
        no_connect_removed: 'NC Removed',
      };
      return map[item && item.change_type] || (item && item.change_kind) || 'modified';
    }

    function selectSchematicItemById(schId, shouldFocus = true) {
      const diff = vcsCurrentDiff();
      const sd = getSchematicDiffSection(diff);
      const items = Array.isArray(sd.items) ? sd.items : [];
      const found = items.find((item) => item.id === schId) || null;
      if (!found) return false;

      revUi.selectedSchId = found.id;
      const match = found.pcb_match || {};
      const matched = Boolean(match.matched);

      let selectedEcn = false;
      if (found.ecn_id) {
        selectedEcn = selectEcnById(found.ecn_id, shouldFocus);
      }
      if (!selectedEcn && matched) {
        const target = match.refdes || match.net || found.refdes || found.net;
        if (target) {
          selectedEcn = resolveDeepSelect(target);
        }
      }
      if (matched) {
        const iso = ensureIsolationState();
        if (selectedEcn) {
          iso.active = true;
          iso.source = 'ecn';
          updateIsolationUi();
          invalidateOffscreenCaches(false);
        }
        if (shouldFocus && Array.isArray(match.bbox_mm) && match.bbox_mm.length === 4) {
          focusBbox(match.bbox_mm);
        }
      }
      updateSelectedTableRow();
      scheduleDraw();
      return true;
    }

    function locateSchematicItemInEda(schId) {
      const diff = vcsCurrentDiff();
      const sd = getSchematicDiffSection(diff);
      const items = Array.isArray(sd.items) ? sd.items : [];
      const found = items.find((item) => item.id === schId) || null;
      if (!found) return Promise.resolve(false);
      const match = found.pcb_match || {};
      if (!match.matched) return Promise.resolve(false);

      const d = resolveDeps();
      const locateFn = typeof d.locateTarget === 'function'
        ? d.locateTarget
        : (typeof locateTarget === 'function' ? locateTarget : null);
      if (!locateFn) return Promise.resolve(false);

      const bb = Array.isArray(match.bbox_mm) && match.bbox_mm.length === 4 ? match.bbox_mm : null;
      const cx = bb ? 0.5 * (Number(bb[0]) + Number(bb[2])) : null;
      const cy = bb ? 0.5 * (Number(bb[1]) + Number(bb[3])) : null;
      const refdes = match.refdes || found.refdes || '';
      const net = match.net || found.net || '';
      const payload = {
        refdes: refdes || undefined,
        component: refdes || undefined,
        net: net || undefined,
        layer: match.layer || undefined,
        bbox_mm: bb || undefined,
        x_mm: cx != null && Number.isFinite(cx) ? cx : undefined,
        y_mm: cy != null && Number.isFinite(cy) ? cy : undefined,
        label: found.entity + ' (' + found.sheet_name + ')',
      };
      const kind = match.target_kind === 'net' ? 'net' : 'component';
      return Promise.resolve(locateFn(payload, { kind, mode: 'eda', net }));
    }

    async function runReviewDiff(opts) {
      if (!opts?.retry && !state.vcs.headCommit && !state.vcs.commits?.length && !state.vcs.statusBusy) {
        Router.navigate('versions');
        return;
      }
      const data = await vcsRunDiff(opts);
      if (data && data === vcsCurrentDiff()) {
        if (opts?.swap) {
          const selected = data.ecn_items?.find(item => item.id === revUi.selectedEcnId);
          revUi.selectedEcnId = null;
          if (AppStore.selection?.ws === 'review') AppStore.selection = null;
          if (selected) selectEcnById(selected.id, false, true);
        }
        if (revUi.pendingSelect) {
          const target = revUi.pendingSelect;
          revUi.pendingSelect = null;
          resolveDeepSelect(target);
        } else if ((data.ecn_items || []).length > 0 && !revUi.selectedEcnId) {
          selectEcnById(data.ecn_items[0].id, false, true);
        }
        if (Router.current() === 'review') {
          Router.refreshActive();
          setTimeout(() => {
            if (!state.vcs.diffFocusBox) fitBbox(state.vcs.diffBoardBbox, false);
            scheduleDraw();
          }, 0);
        }
      }
      return data;
    }

    const WORK = '__WORKDIR__';
    const presets = { live: '当前修改', recent: '最近两次快照', custom: '自定义对比' };

    function reviewChoices() {
      const v = state.vcs;
      const status = v.boardStatus || {};
      const dirty = state.boardDirty || status.dirty || ['modified', 'metadata_only_change', 'untracked'].includes(status.state);
      const clean = !dirty && status.state === 'clean';
      const head = v.headCommit?.commit_id;
      const history = new Map((v.commits || []).filter(c => c?.commit_id).map(c => [c.commit_id, c]));
      if (head) history.set(head, { ...v.headCommit, ...history.get(head) });
      const parent = history.get(head)?.parent_ids?.[0];
      const items = [{
        ref: WORK, group: '当前工作', name: '当前设计', badge: '当前',
        detail: dirty ? '有未提交修改' : clean ? '与最近快照一致' : '运行时读取 PCB',
      }];
      const branchNames = new Set();
      for (const br of v.branches || []) {
        if (!br?.name || br.commit_id === null) continue;
        branchNames.add(br.name);
        items.push({
          ref: 'refs/heads/' + br.name,
          group: '分支',
          name: br.name,
          badge: [br.is_current && '当前', br.is_protected && '保护'].filter(Boolean).join(' · '),
          detail: br.commit_id ? String(br.commit_id).slice(0, 8) : '',
          hint: ['分支 ' + br.name, br.commit_id || ''].filter(Boolean).join(' · '),
        });
      }
      const time = c => Date.parse(c.timestamp_utc) || 0;
      for (const c of [...history.values()].sort((a, b) => time(b) - time(a))) {
        const first = c.parent_ids?.length === 0;
        const latest = c.commit_id === head;
        const name = String(c.message || '').replace(/^自动基线[：:]\s*/, '').trim() || '未命名快照';
        items.push({
          ref: c.commit_id, group: '已保存的快照', name,
          badge: [latest && '最新', first && '初始'].filter(Boolean).join(' · '),
          detail: [vcsFormatShortTime(c.timestamp_utc), c.commit_id.slice(0, 8)].filter(Boolean).join(' · '),
          hint: [c.branch || v.branch, name, c.commit_id].filter(Boolean).join(' · '),
        });
      }
      for (const tag of v.tags || []) {
        if (tag?.name) items.push({ ref: tag.name, group: '版本标签', name: tag.name, badge: '标签', detail: String(tag.commit_id || '').slice(0, 8) });
      }
      const resolve = ref => {
        if (ref === 'HEAD' && head) return head;
        if (ref && branchNames.has(ref)) return 'refs/heads/' + ref;
        return ref;
      };
      for (const ref of [v.diffBaseRef, v.diffHeadRef, parent]) {
        if (ref && !items.some(i => i.ref === resolve(ref))) {
          items.push({ ref, group: '其他版本', name: ref === 'HEAD' ? '尚无快照' : shortRef(ref), detail: '', badge: '' });
        }
      }
      return { items, resolve, head, parent, clean };
    }

    function setPair(a, b) {
      const v = state.vcs;
      if (a === v.diffBaseRef && b === v.diffHeadRef) return;
      v.diffBaseRef = a;
      v.diffHeadRef = b;
      vcsSyncDiffState();
      v.diffFocusBox = null;
      revUi.selectedEcnId = null;
      if (!vcsCurrentDiff()) invalidateOffscreenCaches(true);
      if (AppStore.selection?.ws === 'review') AppStore.selection = null;
    }

    function renderPair(choices) {
      const v = state.vcs;
      const { items, resolve, head, parent } = choices;
      const disabled = v.diffBusy ? ' disabled' : '';
      const active = revUi.preset === 'custom' ? 'custom' : (v.diffBaseRef === 'HEAD' && v.diffHeadRef === WORK ? 'live' :
        parent && v.diffBaseRef === parent && resolve(v.diffHeadRef) === head ? 'recent' : 'custom');
      const modes = Object.entries(presets).map(([key, label]) =>
        '<button type="button" data-preset="' + key + '" aria-pressed="' + (active === key) + '"' +
        (key === 'recent' && !parent ? ' disabled title="需要至少两次快照"' : disabled) + '>' + label + '</button>').join('');
      function picker(id, role, label, ref) {
        const selected = items.find(i => i.ref === resolve(ref));
        const rows = items.map((item, index) => {
          if (item.ref === 'HEAD') return '';
          const section = items[index - 1]?.group === item.group ? '' : '<div class="rev-section">' + item.group + '</div>';
          return section + '<button type="button" data-choice="' + index + '" aria-pressed="' + (item === selected) +
            '" title="' + escapeHtml(item.hint || item.detail) + '"><span>' + (item === selected ? '✓' : '') +
            '</span><span class="rev-caption"><strong>' + escapeHtml(item.name) + '</strong><small>' +
            escapeHtml(item.detail) + '</small></span><span class="rev-status">' + item.badge + '</span></button>';
        }).join('');
        const name = ref === 'HEAD' && head ? '最近保存的快照' : selected?.name || '选择版本';
        const detail = ref === 'HEAD' && head ? selected?.name : selected?.detail;
        return '<div class="rev-picker"><button type="button" class="ws-rev-select" id="' + id +
          '" popovertarget="' + id + 'List" title="' + escapeHtml(selected?.hint || detail || name) + '"' + disabled + '>' +
          EDS.RoleBadge(role) + '<span class="rev-caption"><small>' + label + '</small><strong>' + escapeHtml(name) +
          '</strong><small>' + escapeHtml(detail || '—') + '</small></span>▾</button>' +
          '<div popover="auto" class="rev-list" id="' + id + 'List" aria-label="' + label + '">' + rows + '</div></div>';
      }
      return '<div class="rev-comparison"><div class="rev-presets">' + modes + '</div><div class="rev-pair">' +
        picker('wsRevBaseSel', 'A', '基准版本', v.diffBaseRef) +
        '<button type="button" class="btn" id="wsRevSwap" title="交换对比方向" aria-label="交换对比方向"' + disabled + '>⇄</button>' +
        picker('wsRevHeadSel', 'B', '对比版本', v.diffHeadRef) + '</div></div>';
    }

    function bindPair(panel, choices) {
      const v = state.vcs;
      function choose(mode, a, b, focus) {
        revUi.preset = mode;
        setPair(a, b);
        AppStore.refresh();
        Router.refreshActive();
        panel.querySelector(focus)?.focus();
      }
      panel.querySelectorAll('[data-preset]').forEach(btn => btn.onclick = () => {
        const mode = btn.dataset.preset;
        const pair = mode === 'live' ? ['HEAD', WORK] : mode === 'recent' ?
          [choices.parent, choices.head] : [v.diffBaseRef, v.diffHeadRef];
        choose(mode, ...pair, '[data-preset="' + mode + '"]');
      });
      panel.querySelector('#wsRevSwap').onclick = async () => {
        const { diffBaseRef: base, diffHeadRef: head } = v;
        if (v.diffBusy || !base || !head || choices.resolve(base) === choices.resolve(head)) return;
        const scope = vcsDiffScopeKey();
        const preset = revUi.preset;
        revUi.preset = 'custom';
        // Retain the previous canvas until the reverse comparison commits.
        const data = await runReviewDiff({ baseRef: head, headRef: base, swap: true });
        if (!data && !v.diffBusy && scope === vcsDiffScopeKey() && v.diffBaseRef === base && v.diffHeadRef === head) {
          revUi.preset = preset;
          AppStore.refresh();
          Router.refreshActive();
        }
        panel.querySelector('#wsRevSwap')?.focus();
      };
      for (const id of ['wsRevBaseSel', 'wsRevHeadSel']) {
        const trigger = panel.querySelector('#' + id);
        const list = panel.querySelector('#' + id + 'List');
        let positionFrame;
        list.onbeforetoggle = e => {
          cancelAnimationFrame(positionFrame);
          if (e.newState !== 'open') return;
          // The native toggle event can arrive after the first paint.
          list.style.visibility = 'hidden';
          positionFrame = requestAnimationFrame(positionList);
        };
        function positionList() {
          if (!list.matches(':popover-open')) return;
          const rect = trigger.getBoundingClientRect();
          const { width, height } = list.getBoundingClientRect();
          list.style.left = Math.max(4, Math.min(rect.left, innerWidth - width - 4)) + 'px';
          list.style.top = Math.max(4, Math.min(rect.bottom + 4, innerHeight - height - 4)) + 'px';
          list.style.visibility = '';
          const target = list.querySelector('[aria-pressed=true]') || list.querySelector('button');
          if (target) {
            target.focus({ preventScroll: true });
            target.scrollIntoView({ block: 'nearest' });
          }
        }
        list.onkeydown = e => {
          if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
          e.preventDefault();
          const buttons = [...list.querySelectorAll('button')];
          const next = buttons.indexOf(e.target) + (e.key === 'ArrowDown' ? 1 : -1);
          buttons[e.key === 'Home' ? 0 : e.key === 'End' ? buttons.length - 1 :
            (next + buttons.length) % buttons.length].focus();
        };
        list.onclick = e => {
          const btn = e.target.closest('[data-choice]');
          if (!btn) return;
          const ref = choices.items[btn.dataset.choice].ref;
          choose('custom', id === 'wsRevBaseSel' ? ref : v.diffBaseRef, id === 'wsRevHeadSel' ? ref : v.diffHeadRef, '#' + id);
        };
      }
    }

    // ===== Drawer Content Renderers =====
    function renderEcnDrawerHtml(diff) {
      const items = (diff && diff.ecn_items) || [];
      const sevFilter = state.vcs.ecnSevFilter || 'all';
      const filtered = getFilteredEcnItems(diff);
      const iso = ensureIsolationState();
      const sevs = [
        { k: 'all', l: '全部' },
        { k: 'critical', l: '高风险' },
        { k: 'high', l: '高' },
        { k: 'medium', l: '中' },
        { k: 'low', l: '低' },
      ];
      const filterBar =
        '<div class="ws-rev-filter-row">' +
          '<div class="ws-rev-group">' +
            EDS.FormField({
              id: 'wsRevEcnSearch',
              type: 'search',
              className: 'ws-rev-search',
              label: '筛选 ECN 变更',
              srOnly: true,
              placeholder: '筛选编号、位号、网络、描述…',
              value: revUi.ecnQuery,
            }) +
            '<button type="button" class="btn btn-xs' + (iso.active && iso.source === 'search' ? ' active' : '') + '" id="wsRevIsolateSearch" title="按当前搜索词隔离画布中的匹配网络或位号">画布隔离</button>' +
          '</div>' +
          '<div class="ws-rev-chip-row" role="group" aria-label="风险级别筛选">' +
            sevs.map((s) =>
              '<button type="button" class="ws-rev-chip' + (sevFilter === s.k ? ' active' : '') + '" data-ecn-sev="' + s.k + '" aria-pressed="' + String(sevFilter === s.k) + '">' + s.l + '</button>'
            ).join('') +
          '</div>' +
        '</div>';
      if (filtered.length === 0) {
        return filterBar + EDS.EmptyState({
          title: '无匹配的 ECN 变更',
          description: items.length === 0 ? '当前两个版本之间未检测到语义变更。' : '请调整筛选条件或清空搜索关键词。',
        });
      }
      const rows = filtered.map((e) => {
        const kind = inferChangeKind(e);
        const obj = [e.refdes, e.net, e.layer].filter(Boolean).join(' · ') || categoryZh(e.category);
        const isSelected = revUi.selectedEcnId === e.id;
        const selCls = isSelected ? ' selected' : '';
        const st = ecnReviewStatus(e.id);
        const pinCnt = countPinsForEcn(e);
        const ariaLabel = '查看 ECN ' + e.id + (e.title ? ('：' + e.title) : (obj ? ('：' + obj) : ''));
        return '<tr class="clickable' + selCls + '" data-ecn-id="' + escapeHtml(e.id) + '">' +
          '<td class="ws-rev-mono">' +
            '<button type="button" class="ws-rev-row-trigger" data-ecn-trigger="' + escapeHtml(e.id) + '" aria-label="' + escapeHtml(ariaLabel) + '" aria-pressed="' + String(isSelected) + '">' +
              escapeHtml(e.id) +
            '</button>' +
          '</td>' +
          '<td>' + EDS.ChangeChip(kind) + '</td>' +
          '<td class="ws-rev-mono">' + escapeHtml(obj) + '</td>' +
          '<td>' + escapeHtml(e.title) + '</td>' +
          '<td>' + riskBadge(e.severity) + '</td>' +
          '<td>' + ecnReviewStatusBadge(st) + '</td>' +
          '<td class="ws-rev-mono">' + (pinCnt > 0 ? ('💬 ' + pinCnt) : '—') + '</td>' +
        '</tr>';
      }).join('');
      return filterBar +
        '<table class="ws-rev-table">' +
          '<thead><tr><th>编号</th><th>变更</th><th>对象</th><th>说明</th><th>风险</th><th>审查状态</th><th>批注</th></tr></thead>' +
          '<tbody>' + rows + '</tbody>' +
        '</table>';
    }

    function renderReviewsDrawerHtml() {
      const rev = currentReviewData();
      const pins = Array.isArray(rev.pins) ? rev.pins : [];
      const openPins = pins.filter((p) => p.status !== 'resolved').length;
      const pinFilter = revUi.pinStatusFilter || 'all';
      const filteredPins = pins
        .map((p, i) => ({ pin: p, idx: i + 1 }))
        .filter(({ pin }) => {
          if (pinFilter === 'open') return pin.status !== 'resolved';
          if (pinFilter === 'resolved') return pin.status === 'resolved';
          return true;
        });
      const cl = Array.isArray(rev.checklist) ? rev.checklist : [];
      const clDone = cl.filter((c) => c.checked).length;
      const sigs = Array.isArray(rev.signoffs) ? rev.signoffs : [];
      const authorDefault = String(state.vcs.owner || 'human:engineer').trim() || 'human:engineer';

      const pinFilters = [
        { k: 'all', l: '全部' },
        { k: 'open', l: '待处理' },
        { k: 'resolved', l: '已解决' },
      ];
      const pinFilterBarHtml =
        '<div class="ws-rev-pin-header">' +
          '<h4>空间图钉批注（待处理 ' + openPins + ' / 共 ' + pins.length + '）</h4>' +
          '<div class="ws-rev-chip-row" role="group" aria-label="图钉状态筛选">' +
            pinFilters.map((f) =>
              '<button type="button" class="ws-rev-chip' + (pinFilter === f.k ? ' active' : '') + '" data-pin-filter="' + f.k + '" aria-pressed="' + String(pinFilter === f.k) + '">' + f.l + '</button>'
            ).join('') +
          '</div>' +
        '</div>' +
        '<label class="ws-rev-chk ws-rev-hide-resolved-toggle">' +
          '<input type="checkbox" id="wsRevHideResolvedPins"' + (revUi.hideResolvedPins ? ' checked' : '') + '>' +
          '<span>隐藏画布已解决图钉</span>' +
        '</label>';

      const pinsHtml = pins.length === 0
        ? '<div class="ws-rev-ins-desc">尚无空间图钉批注。点击工具栏「图钉批注」并在画布任意坐标点击即可添加。</div>'
        : (filteredPins.length > 0
            ? filteredPins.map(({ pin, idx }) => renderPinCardHtml(pin, idx)).join('')
            : '<div class="ws-rev-ins-desc">当前筛选条件下无图钉批注。</div>');

      const clHtml = cl.length > 0
        ? '<div class="ws-rev-checklist-list">' + cl.map((item) => {
            const safeItemId = escapeHtml(item.item_id);
            const itemLabel = item.label || item.item_id;
            if (revUi.editingChecklistId === item.item_id) {
              return '<div class="ws-rev-checklist-row is-editing" data-chk-row="' + safeItemId + '">' +
                '<input type="text" class="ws-rev-input" data-chk-rename-input="' + safeItemId + '" value="' + escapeHtml(itemLabel) + '" style="flex:1;">' +
                '<button type="button" class="btn btn-xs btn-primary" data-chk-rename-save="' + safeItemId + '">保存</button>' +
                '<button type="button" class="btn btn-xs" data-chk-rename-cancel="' + safeItemId + '">取消</button>' +
              '</div>';
            }
            return '<div class="ws-rev-checklist-row" data-chk-row="' + safeItemId + '">' +
              '<label class="ws-rev-checklist-item' + (item.checked ? ' is-checked' : '') + '">' +
                '<input type="checkbox" data-rev-chk="' + safeItemId + '"' + (item.checked ? ' checked' : '') + '>' +
                '<span>' + escapeHtml(itemLabel) + '</span>' +
              '</label>' +
              '<div class="ws-rev-checklist-actions">' +
                '<button type="button" class="btn btn-xs ws-rev-icon-btn" data-chk-rename="' + safeItemId + '" title="重命名" aria-label="重命名">✎</button>' +
                '<button type="button" class="btn btn-xs ws-rev-icon-btn ws-rev-btn-danger" data-chk-delete="' + safeItemId + '" title="删除" aria-label="删除">×</button>' +
              '</div>' +
            '</div>';
          }).join('') + '</div>'
        : '<div class="ws-rev-ins-desc">暂无审查清单项，可在下方新增自定义检查项。</div>';

      const clAddHtml =
        '<div class="ws-rev-inline-row ws-rev-chk-add-row">' +
          '<input type="text" id="wsRevChecklistAddInput" class="ws-rev-input" placeholder="新增检查项…" style="flex:1;">' +
          '<button type="button" class="btn btn-xs" id="wsRevChecklistAddBtn">添加</button>' +
        '</div>';

      const sigsHtml = sigs.length > 0
        ? sigs.map((s) =>
            '<div class="ws-rev-pin-meta">' +
              '<span class="ws-rev-status-badge ws-rev-st-' + escapeHtml(s.decision || 'approve') + '">' +
                (s.decision === 'approve' ? '已批准' : '需修改') +
              '</span>' +
              '<span>' + escapeHtml(s.author || '') + (s.note ? (' · ' + escapeHtml(s.note)) : '') +
              ' · ' + escapeHtml(vcsFormatShortTime(s.created_at_utc)) + '</span>' +
            '</div>'
          ).join('')
        : '<div class="ws-rev-ins-desc">尚未记录版本签核结论。</div>';

      return '<div class="ws-rev-review-grid">' +
        '<div class="ws-rev-review-box">' +
          pinFilterBarHtml +
          pinsHtml +
        '</div>' +
        '<div class="ws-rev-review-box">' +
          '<h4>审查清单（' + clDone + ' / ' + cl.length + '）</h4>' +
          clHtml +
          clAddHtml +
          '<h4 style="margin-top:8px;">版本签核与审查包</h4>' +
          '<input type="text" id="wsRevSignoffAuthor" class="ws-rev-input" placeholder="签核人姓名" value="' + escapeHtml(authorDefault) + '">' +
          '<input type="text" id="wsRevSignoffNote" class="ws-rev-input" placeholder="签核意见（可选）">' +
          '<div class="ws-rev-inline-row">' +
            '<button type="button" class="btn btn-xs btn-primary" id="wsRevSignoffApprove">批准 (Approve)</button>' +
            '<button type="button" class="btn btn-xs" id="wsRevSignoffChanges">退回修改 (Request Changes)</button>' +
            '<button type="button" class="btn btn-xs" id="wsRevExportBundleBtn">导出审查包</button>' +
            '<label class="btn btn-xs" style="cursor:pointer;">导入离线审查包<input type="file" id="wsRevImportBundleInput" accept=".json,application/json" style="display:none;"></label>' +
          '</div>' +
          '<h4 style="margin-top:6px;">签核历史</h4>' +
          sigsHtml +
        '</div>' +
      '</div>';
    }

    function renderSchematicDrawerHtml(diff) {
      const { sd, allItems, filtered } = getFilteredSchematicItems(diff);
      if (sd.available === false) {
        return EDS.EmptyState({
          title: '原理图差异不可用',
          description: sd.status_reason || '当前对比的版本不包含 .esch2 原理图文件，可继续在 ECN 与 BOM 标签页查看 PCB 差异。',
        });
      }
      const sheets = Array.isArray(sd.sheets) ? sd.sheets : [];
      const activeSheet = sheets.some((s) => s.sheet_name === revUi.schSheet) ? revUi.schSheet : 'all';
      if (activeSheet !== revUi.schSheet) revUi.schSheet = activeSheet;
      const kinds = [
        { k: 'all', l: '全部' },
        { k: 'added', l: '新增' },
        { k: 'removed', l: '删除' },
        { k: 'modified', l: '修改' },
      ];
      const sheetOptions =
        '<option value="all"' + (activeSheet === 'all' ? ' selected' : '') + '>Sheet: All (' + allItems.length + ')</option>' +
        sheets.map((s) =>
          '<option value="' + escapeHtml(s.sheet_name) + '"' + (activeSheet === s.sheet_name ? ' selected' : '') + '>' +
            'Sheet: ' + escapeHtml(s.sheet_name) + ' (' + Number(s.total_changes || 0) + ')' +
          '</option>'
        ).join('');

      const filterBar =
        '<div class="ws-rev-filter-row">' +
          '<div class="ws-rev-group">' +
            '<select id="wsRevSchSheet" class="ws-rev-select ws-rev-sch-sheet" aria-label="按原理图页筛选">' +
              sheetOptions +
            '</select>' +
            '<span class="ws-rev-filter-sep" aria-hidden="true"></span>' +
            '<div class="ws-rev-chip-row" role="group" aria-label="原理图变更类型筛选">' +
              kinds.map((k) =>
                '<button type="button" class="ws-rev-chip' + (revUi.schKind === k.k ? ' active' : '') + '" data-sch-kind="' + k.k + '" aria-pressed="' + String(revUi.schKind === k.k) + '">' + k.l + '</button>'
              ).join('') +
            '</div>' +
          '</div>' +
          '<div class="ws-rev-bom-actions">' +
            EDS.FormField({
              id: 'wsRevSchSearch',
              type: 'search',
              className: 'ws-rev-search',
              label: '筛选原理图变更',
              srOnly: true,
              placeholder: '筛选图页、位号、网络、器件值…',
              value: revUi.schQuery,
            }) +
            '<span class="ws-rev-bom-count" id="wsRevSchCount" role="status" aria-live="polite">显示 <strong>' + filtered.length + ' / ' + allItems.length + '</strong> 项</span>' +
          '</div>' +
        '</div>';

      if (allItems.length === 0) {
        return filterBar + EDS.EmptyState({
          title: '无原理图变更',
          description: '当前对比的两个版本在所有原理图页上的符号、引脚连接与网络标签均一致。',
        });
      }
      if (filtered.length === 0) {
        return filterBar + EDS.EmptyState({
          title: '无匹配的原理图变更',
          description: '请调整图页筛选、变更类型或清空搜索关键词。',
        });
      }

      const rowsHtml = filtered.map((item) => {
        const isSelected = revUi.selectedSchId === item.id;
        const match = item.pcb_match || {};
        const matched = Boolean(match.matched);
        const baseStr = item.base_value != null && String(item.base_value) !== '' ? String(item.base_value) : '--';
        const headStr = item.head_value != null && String(item.head_value) !== '' ? String(item.head_value) : '--';
        const deltaStr = baseStr + ' → ' + headStr;
        const matchLabel = match.label || (matched ? 'Matched' : 'Unplaced');
        const ariaLabel = '定位原理图变更 ' + item.entity + ' (' + item.sheet_name + ')';
        return '<tr class="clickable' + (isSelected ? ' selected' : '') + '" data-sch-id="' + escapeHtml(item.id) + '">' +
          '<td>' + escapeHtml(item.sheet_name || '') + '</td>' +
          '<td class="ws-rev-mono">' +
            '<button type="button" class="ws-rev-row-trigger" data-sch-trigger="' + escapeHtml(item.id) + '" aria-label="' + escapeHtml(ariaLabel) + '" aria-pressed="' + String(isSelected) + '">' +
              '<strong>' + escapeHtml(item.entity || '') + '</strong>' +
            '</button>' +
          '</td>' +
          '<td>' + EDS.ChangeChip(item.change_kind || 'modified', schematicChangeTypeLabel(item)) + '</td>' +
          '<td class="ws-rev-mono ws-rev-sch-delta">' + escapeHtml(deltaStr) + '</td>' +
          '<td class="ws-rev-mono ' + (matched ? 'ws-rev-sch-match' : 'ws-rev-sch-unplaced') + '">' + escapeHtml(matchLabel) + '</td>' +
          '<td class="ws-rev-sch-act-cell">' +
            '<button type="button" class="btn btn-xs ws-rev-sch-locate" data-sch-locate="' + escapeHtml(item.id) + '"' + (matched ? '' : ' disabled') + '>Locate in EDA</button>' +
          '</td>' +
        '</tr>';
      }).join('');

      return filterBar +
        '<table class="ws-rev-table" data-ws-rev-sch-table>' +
          '<thead><tr>' +
            '<th>Sheet</th><th>Entity</th><th>Change</th><th>Base → Head</th><th>PCB Match</th><th class="ws-rev-sch-act-col">Action</th>' +
          '</tr></thead>' +
          '<tbody>' + rowsHtml + '</tbody>' +
        '</table>';
    }

    function renderPhysicsDrawerHtml(diff, ctx) {
      const attrs = (diff && diff.physics_attribution) || [];
      if (attrs.length === 0) {
        return EDS.EmptyState({
          title: '暂无物理归因数据',
          description: '运行包含物理求解的版本对比后，压降、温升与回流变化将自动归因到对应 ECN。',
        });
      }
      return '<div class="ws-rev-attr-grid">' +
        attrs.map((a, idx) => renderAttrMetricAtom(a, ctx, { compact: false, attrIndex: idx })).join('') +
      '</div>';
    }

    function renderBomDrawerHtml(diff) {
      const { allRows, filtered } = getFilteredBomRows(diff);
      const domains = [
        { k: 'all', l: '全部' },
        { k: 'bom', l: 'BOM' },
        { k: 'placement', l: '布局' },
        { k: 'netlist', l: '网表' },
      ];
      const kinds = [
        { k: 'all', l: '全部' },
        { k: 'added', l: '新增' },
        { k: 'removed', l: '删除' },
        { k: 'modified', l: '修改' },
      ];
      const isFiltered = filtered.length < allRows.length;
      const filterBar =
        '<div class="ws-rev-filter-row">' +
          '<div class="ws-rev-group">' +
            EDS.FormField({
              id: 'wsRevBomSearch',
              type: 'search',
              className: 'ws-rev-search',
              label: '筛选 BOM 与网表变更',
              srOnly: true,
              placeholder: '筛选位号、网络、器件值、LCSC编号…',
              value: revUi.bomQuery,
            }) +
            '<span class="ws-rev-filter-sep" aria-hidden="true"></span>' +
            '<div class="ws-rev-chip-row" role="group" aria-label="变更域筛选">' +
              domains.map((d) =>
                '<button type="button" class="ws-rev-chip' + (revUi.bomDomain === d.k ? ' active' : '') + '" data-bom-domain="' + d.k + '" aria-pressed="' + String(revUi.bomDomain === d.k) + '">' + d.l + '</button>'
              ).join('') +
            '</div>' +
            '<span class="ws-rev-filter-sep" aria-hidden="true"></span>' +
            '<div class="ws-rev-chip-row" role="group" aria-label="变更类型筛选">' +
              kinds.map((k) =>
                '<button type="button" class="ws-rev-chip' + (revUi.bomKind === k.k ? ' active' : '') + '" data-bom-kind="' + k.k + '" aria-pressed="' + String(revUi.bomKind === k.k) + '">' + k.l + '</button>'
              ).join('') +
            '</div>' +
          '</div>' +
          '<div class="ws-rev-bom-actions">' +
            '<span class="ws-rev-bom-count" id="wsRevBomCount" role="status" aria-live="polite">显示 <strong>' + filtered.length + ' / ' + allRows.length + '</strong> 项</span>' +
            '<button type="button" class="btn btn-xs" id="wsRevExportBomCsv" title="导出当前筛选后的 BOM 与网表变更 CSV"' + (allRows.length === 0 ? ' disabled' : '') + '>导出 BOM CSV</button>' +
            (isFiltered ? '<button type="button" class="btn btn-xs" id="wsRevExportBomCsvAll" title="忽略当前筛选条件，导出全部 BOM 与网表变更 CSV">导出全部</button>' : '') +
          '</div>' +
        '</div>';

      if (allRows.length === 0) {
        return EDS.EmptyState({
          title: '无 BOM、布局或网表变更',
          description: '当前对比的两个版本在元器件清单与网络拓扑上一致。',
        });
      }
      if (filtered.length === 0) {
        return filterBar + EDS.EmptyState({
          title: '无匹配的 BOM 或网表变更',
          description: '请调整域筛选、变更类型筛选或清空搜索关键词。',
        });
      }

      const bomSortColumns = [
        { key: 'ref', label: '对象', defaultDir: 'asc' },
        { key: 'kind', label: '变更', defaultDir: 'asc' },
        { key: 'desc', label: '明细', defaultDir: 'asc' },
        { key: 'delta', label: '偏移/类别', defaultDir: 'asc' },
      ];
      const bomSortState = { key: revUi.bomSortCol, dir: revUi.bomSortDir };
      const tblCtrl = typeof PhysicsTableController !== 'undefined' ? PhysicsTableController : null;
      const theadRowHtml = tblCtrl
        ? tblCtrl.renderHeaderRow(bomSortColumns, bomSortState)
        : ('<tr>' + bomSortColumns.map((h) => {
            const isAct = revUi.bomSortCol === h.key;
            const ariaSort = isAct ? (revUi.bomSortDir === 'desc' ? 'descending' : 'ascending') : 'none';
            const arrow = isAct ? (revUi.bomSortDir === 'desc' ? '▼' : '▲') : '↕';
            return '<th class="sortable' + (isAct ? ' is-sorted' : '') + '" data-sort-key="' + h.key + '" aria-sort="' + ariaSort + '">' +
              '<button type="button" class="th-sort-btn" data-sort-key="' + h.key + '" data-default-dir="asc">' +
                '<span class="th-sort-label">' + h.label + '</span>' +
                '<span class="sort-arrow ' + (isAct ? 'is-active' : 'is-idle') + '" aria-hidden="true">' + arrow + '</span>' +
              '</button></th>';
          }).join('') + '</tr>');

      return filterBar +
        '<table class="ws-rev-table" data-ws-rev-bom-table>' +
          '<thead>' + theadRowHtml + '</thead>' +
          '<tbody>' +
          filtered.map((r) => {
            const ariaLabel = '定位变更对象 ' + r.ref + (r.desc ? ('：' + r.desc) : '');
            return '<tr class="clickable" data-bom-ref="' + escapeHtml(r.ref) + '">' +
              '<td class="ws-rev-mono">' +
                '<button type="button" class="ws-rev-row-trigger" data-bom-trigger="' + escapeHtml(r.ref) + '" aria-label="' + escapeHtml(ariaLabel) + '">' +
                  '<strong>' + escapeHtml(r.ref) + '</strong>' +
                '</button>' +
              '</td>' +
              '<td>' + EDS.ChangeChip(r.kind) + '</td>' +
              '<td>' + escapeHtml(r.desc) + '</td>' +
              '<td class="ws-rev-mono">' + escapeHtml(r.delta) + '</td>' +
            '</tr>';
          }).join('') +
          '</tbody></table>';
    }

    // ===== Inspector Renderer =====
    function renderBeforeAfterHtml(ecn, diff) {
      const rows = [];
      const bv = ecn.base_value;
      const hv = ecn.head_value;
      const fmtVal = (v) => (v == null ? '—' : (typeof v === 'object' ? JSON.stringify(v) : String(v)));
      if (bv && typeof bv === 'object' && hv && typeof hv === 'object') {
        const keys = Array.from(new Set(Object.keys(bv).concat(Object.keys(hv)))).sort();
        keys.forEach((k) => rows.push([k, fmtVal(bv[k]), fmtVal(hv[k])]));
      } else if (bv != null || hv != null) {
        rows.push(['值', fmtVal(bv), fmtVal(hv)]);
      }
      if (ecn.refdes && diff && Array.isArray(diff.placement_diff)) {
        const mv = diff.placement_diff.find((p) => p.refdes === ecn.refdes);
        if (mv) {
          rows.push(['位移', '0', 'dX=' + mv.dx_mm + ' dY=' + mv.dy_mm + ' mm']);
          if (mv.drot_deg) rows.push(['旋转', '0°', mv.drot_deg + '°']);
        }
      }
      if (rows.length === 0) {
        return '<div class="ws-rev-ins-desc">' + escapeHtml(ecn.detail || '无字段级前后对照值。') + '</div>';
      }
      return '<table class="ws-rev-ab-table">' +
        '<thead><tr><th>属性</th><th>' + EDS.RoleBadge('A', 'A 基线') + '</th><th>' + EDS.RoleBadge('B', 'B 当前') + '</th></tr></thead>' +
        '<tbody>' +
        rows.map((r) => '<tr><td>' + escapeHtml(r[0]) + '</td><td>' + escapeHtml(r[1]) + '</td><td>' + escapeHtml(r[2]) + '</td></tr>').join('') +
        '</tbody></table>';
    }

    function computeReviewInspectorMeta(sel, ctx) {
      const diff = vcsCurrentDiff();
      if (!diff) {
        return { key: 'no-diff', fingerprint: 'no-diff', diff: null, pins: [], activePin: null, activePinIdx: -1, ecn: null, allAttrs: [], shownIndices: [], linkedIndices: [], linkedPins: [], curEcnSt: 'pending' };
      }
      const bm = diff.base_meta || {};
      const hm = diff.head_meta || {};
      const diffSig = getDiffFingerprintId(diff) + '|' + String(diff.schema_version || '') + '|' + String(bm.canonical_sha256 || '') + '|' + String(hm.canonical_sha256 || '');
      const pins = currentReviewData().pins || [];
      const activePinId = (sel && sel.kind === 'pin') ? sel.id : revUi.selectedPinId;
      if (activePinId) {
        const pinIdx = pins.findIndex((p) => p.pin_id === activePinId);
        if (pinIdx !== -1) {
          const pin = pins[pinIdx];
          const key = 'pin:' + String(pin.pin_id);
          const isEditingPin = revUi.editingPinId === pin.pin_id;
          const fingerprint = key + '|' + diffSig + '|' + pinIdx + '|' + (isEditingPin ? 'edit' : 'view') + '|' + safeJsonFingerprint(pin);
          return { key, fingerprint, diff, pins, activePin: pin, activePinIdx: pinIdx, ecn: null, allAttrs: [], shownIndices: [], linkedIndices: [], linkedPins: [], curEcnSt: 'pending' };
        }
      }
      const allAttrs = Array.isArray(diff.physics_attribution) ? diff.physics_attribution : [];
      const ecn = (sel && sel.item && sel.kind === 'ecn')
        ? sel.item
        : ((diff.ecn_items || []).find((e) => e.id === revUi.selectedEcnId) || null);
      const attrCtxFp = String(state.vcs.diffHeadRef || '') + '|'
        + (state.vcs.diffHeadRef === '__WORKDIR__'
          ? (String((ctx && ctx.revision && ctx.revision.sha) || '') + '|' + String(Boolean(ctx && ctx.revision && ctx.revision.dirty)))
          : '')
        + '|' + safeJsonFingerprint(diff.provenance || null)
        + '|' + (diff.provenance && diff.provenance.conditions ? '' : safeJsonFingerprint((ctx && ctx.conditions) || null));

      if (!ecn) {
        const key = 'empty';
        const fingerprint = key + '|' + diffSig + '|' + safeJsonFingerprint(allAttrs.slice(0, 4)) + '|' + (allAttrs.length > 0 ? attrCtxFp : '');
        return { key, fingerprint, diff, pins, activePin: null, activePinIdx: -1, ecn: null, allAttrs, shownIndices: [], linkedIndices: [], linkedPins: [], curEcnSt: 'pending' };
      }

      const linkedIndices = [];
      allAttrs.forEach((a, idx) => {
        const hitCause = (a.suspected_causes || []).some((c) => c.ecn_id === ecn.id);
        const hitNet = ecn.net && a.target === ecn.net;
        if (hitCause || hitNet) linkedIndices.push(idx);
      });
      const shownIndices = linkedIndices.length > 0
        ? linkedIndices
        : allAttrs.slice(0, 2).map((_a, idx) => idx);
      const curEcnSt = ecnReviewStatus(ecn.id);
      const linkedPins = pins
        .map((p, i) => ({ pin: p, idx: i + 1 }))
        .filter((x) => (x.pin.ecn_id && x.pin.ecn_id === ecn.id) || (ecn.refdes && x.pin.refdes === ecn.refdes));
      const placementEntry = (ecn.refdes && Array.isArray(diff.placement_diff))
        ? (diff.placement_diff.find((p) => p.refdes === ecn.refdes) || null)
        : null;
      const shownAttrs = shownIndices.map((idx) => ({ idx, attr: allAttrs[idx] }));
      const editingLinkedPin = linkedPins.some((x) => x.pin.pin_id === revUi.editingPinId) ? String(revUi.editingPinId) : '';
      const key = 'ecn:' + String(ecn.id);
      const fingerprint = key + '|' + diffSig + '|' + curEcnSt + '|'
        + safeJsonFingerprint(ecn) + '|'
        + safeJsonFingerprint(placementEntry) + '|'
        + editingLinkedPin + '|'
        + safeJsonFingerprint(linkedPins) + '|'
        + safeJsonFingerprint(shownAttrs) + '|'
        + (shownIndices.length > 0 ? attrCtxFp : '');
      return { key, fingerprint, diff, pins, activePin: null, activePinIdx: -1, ecn, allAttrs, shownIndices, linkedIndices, linkedPins, curEcnSt };
    }

    function renderReviewInspector(sel, ctx) {
      const clearStaleNonEcnHeader = () => {
        if (sel && sel.ws === 'review' && sel.kind !== 'ecn' && sel.kind !== 'pin') {
          if (AppStore.selection === sel) AppStore.selection = null;
          const titleEl = $('edsInspectorTitle');
          if (titleEl) titleEl.textContent = '检查器';
        }
      };
      const insMeta = computeReviewInspectorMeta(sel, ctx);
      if (!insMeta.diff || (!insMeta.activePin && !insMeta.ecn)) {
        clearStaleNonEcnHeader();
      }
      const body = (typeof $ === 'function' ? $('edsInspectorBody') : null)
        || (typeof document !== 'undefined' && typeof document.getElementById === 'function' ? document.getElementById('edsInspectorBody') : null);
      const firstChild = /** @type {HTMLElement | null} */ (body?.firstElementChild || null);
      if (firstChild && firstChild.dataset && firstChild.dataset.revInspectorKey === insMeta.key && revUi.inspectorFingerprint === insMeta.fingerprint) {
        return { __edsKeepInspector: true };
      }
      revUi.inspectorFingerprint = insMeta.fingerprint;

      const diff = insMeta.diff;
      if (!diff) {
        return EDS.EmptyState({
          title: '未运行设计对比',
          description: '选择基准版本和对比版本并点击「运行对比」后，在此检查选中变更的前后值与物理归因。',
        });
      }
      if (insMeta.activePin) {
        return EDS.InspectorSection('空间图钉批注 #' + (insMeta.activePinIdx + 1), renderPinCardHtml(insMeta.activePin, insMeta.activePinIdx + 1));
      }
      const allAttrs = insMeta.allAttrs;
      const ecn = insMeta.ecn;

      if (!ecn) {
        const overview = allAttrs.length > 0
          ? EDS.InspectorSection('物理归因概览', allAttrs.slice(0, 4).map((a, idx) =>
              renderAttrMetricAtom(a, ctx, { compact: false, attrIndex: idx })
            ).join(''))
          : '';
        return overview + EDS.EmptyState({
          title: '选择一个变更对象',
          description: '点击画布上的变更几何或下方 ECN 列表中的任意一行以查看详情。',
        });
      }

      const kind = inferChangeKind(ecn);
      const bbTxt = Array.isArray(ecn.bbox_mm) && ecn.bbox_mm.length === 4
        ? '[' + ecn.bbox_mm.map((v) => Number(v).toFixed(2)).join(', ') + '] mm'
        : '—';
      const headHtml =
        '<div class="ws-rev-ins-head">' +
          EDS.ChangeChip(kind) +
          riskBadge(ecn.severity) +
        '</div>' +
        '<div class="ws-rev-ins-title">' + escapeHtml(ecn.title) + '</div>' +
        '<div class="ws-rev-ins-desc">' + escapeHtml(ecn.detail) + '</div>' +
        '<dl class="eds-ins-kv">' +
          '<dt>编号</dt><dd class="mono">' + escapeHtml(ecn.id) + '</dd>' +
          '<dt>类别</dt><dd>' + escapeHtml(categoryZh(ecn.category)) + '</dd>' +
          (ecn.sheet_name ? '<dt>图页</dt><dd class="mono">' + escapeHtml(ecn.sheet_name) + '</dd>' : '') +
          (ecn.refdes ? '<dt>位号</dt><dd class="mono">' + escapeHtml(ecn.refdes) + '</dd>' : '') +
          (ecn.net ? '<dt>网络</dt><dd class="mono">' + escapeHtml(ecn.net) + '</dd>' : '') +
          (ecn.layer ? '<dt>铜层</dt><dd>' + escapeHtml(formatLayerDisplay(ecn.layer)) + '</dd>' : '') +
          '<dt>坐标框</dt><dd class="mono">' + escapeHtml(bbTxt) + '</dd>' +
        '</dl>' +
        ((ecn.bbox_mm || ecn.net || ecn.refdes)
          ? '<div class="eds-ins-actions">' +
              (ecn.bbox_mm ? '<button type="button" class="btn btn-xs" id="btnInsRevFocus">定位画布</button>' : '') +
              ((ecn.net || ecn.refdes) ? '<button type="button" class="btn btn-xs" id="btnInsRevIsolate">隔离此对象</button>' : '') +
            '</div>'
          : '');

      const linkedIndices = insMeta.linkedIndices;
      const shownIndices = insMeta.shownIndices;
      const physTitle = linkedIndices.length > 0 ? '关联物理归因' : '整板物理影响';
      const physBody = shownIndices.length > 0
        ? shownIndices.map((idx) => renderAttrMetricAtom(allAttrs[idx], ctx, { compact: false, attrIndex: idx })).join('')
        : '<div class="ws-rev-ins-desc">本次对比未附带物理求解归因。</div>';

      const bm = diff.base_meta || {};
      const hm = diff.head_meta || {};
      const techHtml = EDS.TechDetails('技术详情', [
        { label: 'schema', value: diff.schema_version || '' },
        { label: 'base_canonical_hash', value: bm.canonical_sha256 || '' },
        { label: 'head_canonical_hash', value: hm.canonical_sha256 || '' },
        { label: 'raw_bbox_mm', value: ecn.bbox_mm ? JSON.stringify(ecn.bbox_mm) : '' },
      ]);

      const curEcnSt = insMeta.curEcnSt;
      const linkedPins = insMeta.linkedPins;
      const reviewSectionHtml =
        '<div class="ws-rev-inline-row" style="margin-bottom:6px;">' +
          ecnReviewStatusBadge(curEcnSt) +
          '<button type="button" class="btn btn-xs' + (curEcnSt === 'pending' ? ' active' : '') + '" data-ins-ecn-st="pending">待审</button>' +
          '<button type="button" class="btn btn-xs' + (curEcnSt === 'approved' ? ' active' : '') + '" data-ins-ecn-st="approved">通过</button>' +
          '<button type="button" class="btn btn-xs' + (curEcnSt === 'needs_fix' ? ' active' : '') + '" data-ins-ecn-st="needs_fix">需修改</button>' +
        '</div>' +
        linkedPins.map((x) => renderPinCardHtml(x.pin, x.idx)).join('') +
        '<div class="ws-rev-inline-row" style="margin-top:6px;">' +
          '<input type="text" id="wsRevInsCommentInput" class="ws-rev-input" placeholder="为此变更添加批注…" style="flex:1;">' +
          '<button type="button" id="wsRevInsCommentSave" class="btn btn-xs btn-primary">添加批注</button>' +
        '</div>';

      return EDS.InspectorSection('变更概要', headHtml) +
        EDS.InspectorSection('审查状态与批注', reviewSectionHtml) +
        EDS.InspectorSection('变更前后对比', renderBeforeAfterHtml(ecn, diff)) +
        EDS.InspectorSection(physTitle, physBody) +
        techHtml;
    }

    function bindReviewInspector(body, sel, ctx) {
      const insMeta = computeReviewInspectorMeta(sel, ctx);
      if (body && body.firstElementChild) {
        const el = /** @type {HTMLElement} */ (body.firstElementChild);
        el.dataset.revInspectorKey = insMeta.key;
      }
      revUi.inspectorFingerprint = insMeta.fingerprint;
      const diff = insMeta.diff;
      const attrs = (diff && diff.physics_attribution) || [];
      const ecn = insMeta.ecn;
      const btnFocus = body.querySelector('#btnInsRevFocus');
      if (btnFocus && ecn && ecn.bbox_mm) {
        btnFocus.addEventListener('click', () => {
          focusBbox(ecn.bbox_mm);
          scheduleDraw();
        });
      }
      bindPinCardEvents(body);
      if (ecn) {
        body.querySelectorAll('[data-ins-ecn-st]').forEach((btn) => {
          btn.addEventListener('click', () => {
            const st = btn.getAttribute('data-ins-ecn-st');
            if (st) vcsSetEcnReviewStatus(ecn.id, st);
          });
        });
        const cmtSave = body.querySelector('#wsRevInsCommentSave');
        const cmtInp = body.querySelector('#wsRevInsCommentInput');
        if (cmtSave && cmtInp) {
          cmtSave.addEventListener('click', () => {
            const text = cmtInp.value.trim();
            if (!text) return;
            const bb = ecn.bbox_mm;
            const cx = (Array.isArray(bb) && bb.length === 4) ? 0.5 * (bb[0] + bb[2]) : 0;
            const cy = (Array.isArray(bb) && bb.length === 4) ? 0.5 * (bb[1] + bb[3]) : 0;
            cmtInp.value = '';
            vcsUpsertReviewPin({
              x_mm: cx,
              y_mm: cy,
              body: text,
              ecn_id: ecn.id,
              refdes: ecn.refdes || null,
              layer: ecn.layer || null,
            });
          });
        }
      }
      const btnIso = body.querySelector('#btnInsRevIsolate');
      if (btnIso && sel && sel.item) {
        btnIso.addEventListener('click', () => {
          const iso = ensureIsolationState();
          iso.active = true;
          iso.source = 'ecn';
          updateIsolationUi();
          invalidateOffscreenCaches(false);
          scheduleDraw();
        });
      }
      body.querySelectorAll('[data-open-physics]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const idx = Number(btn.getAttribute('data-open-physics'));
          if (attrs[idx]) navigateToPhysicsAttribution(attrs[idx]);
        });
      });
      body.querySelectorAll('[data-cause-ecn]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          selectEcnById(btn.getAttribute('data-cause-ecn'), true);
        });
      });
    }

    // ===== Workspace Main Render & Event Binding =====
    function renderReviewWorkspace(panel, ctx, opts) {
      revUi.drawerSplitter?.destroy?.();
      revUi.drawerSplitter = null;
      revUi.panel = panel;
      revUi.tokens = readReviewTokens();

      if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) {
        stopBlinkLoop();
        stopDiffProgressTick();
        invalidateOffscreenCaches(true);
        panel.innerHTML = EDS.OfflineDemoGuard({
          workspace: '设计审查',
          description: '当前处于离线演示预览模式（只读），2D 几何 Diff 与物理归因审查需要连接本地引擎并读取工程版本历史。可返回物理分析继续体验示例板，或连接本地引擎启用完整功能。',
        });
        EDS.bindOfflineDemoGuard(panel);
        return;
      }

      const v = state.vcs;
      const scope = vcsDiffScopeKey();
      if (revUi.project !== scope) {
        revUi.project = scope;
        revUi.autoPair = false;
        revUi.preset = null;
        revUi.pendingDeepDiff = false;
        revUi.selectedEcnId = null;
        revUi.selectedSchId = null;
        revUi.schQuery = '';
        revUi.schSheet = 'all';
        revUi.schKind = 'all';
        revUi.pendingSelect = null;
        revUi.bomQuery = '';
        revUi.bomDomain = 'all';
        revUi.bomKind = 'all';
        revUi.bomSortCol = '';
        revUi.bomSortDir = 'asc';
      }
      // Only the review workspace starts a diff for a deep link, once per navigation.
      if (opts && typeof opts === 'object' && opts !== revUi.lastHandledOpts) {
        revUi.lastHandledOpts = opts;
        revUi.pendingDeepDiff = false;
        revUi.pendingSelect = null;
        if (opts.baseRef || opts.headRef) {
          revUi.preset = 'custom';
          setPair(opts.baseRef || v.diffBaseRef, opts.headRef || v.diffHeadRef);
          if (!isDiffCurrent()) {
            revUi.pendingDeepDiff = true;
          }
        }
        if (opts.select) {
          if (isDiffCurrent()) {
            resolveDeepSelect(opts.select);
          } else {
            revUi.pendingSelect = opts.select;
            revUi.pendingDeepDiff = true;
            if (AppStore.selection && AppStore.selection.ws === 'review' &&
                AppStore.selection.kind !== 'ecn' && AppStore.selection.kind !== 'pin') {
              AppStore.selection = null;
            }
          }
        }
      }

      // Only replace the initial project-wide suggestion, never an explicit comparison.
      const initial = v.initialDiffPair;
      v.reviewOwnsPair = true;
      v.initialDiffPair = null;
      if (!revUi.preset && !isDiffCurrent() && !v.diffBusy && !opts?.select &&
          initial && initial[0] === v.diffBaseRef && initial[1] === v.diffHeadRef) {
        setPair('HEAD', WORK);
      }
      const choices = reviewChoices();
      if (!v.diffBusy && !opts?.select && revUi.preset !== 'custom') {
        const auto = !revUi.preset && !isDiffCurrent() && (revUi.autoPair ||
          (v.diffBaseRef === 'HEAD' && v.diffHeadRef === WORK));
        if (auto || revUi.preset === 'recent') {
          const recent = choices.parent && (choices.clean || revUi.preset === 'recent');
          setPair(recent ? choices.parent : 'HEAD', recent ? choices.head : WORK);
          revUi.autoPair = auto;
          if (!recent && revUi.preset === 'recent') revUi.preset = null;
        }
      }
      // A comparison for a previous pair may still be finishing. Its diff-end
      // refresh will pick up the new pair. Never start a second in-flight request.
      if (revUi.pendingDeepDiff && ctx.project.connected && !v.diffBusy) {
        revUi.pendingDeepDiff = false;
        const { diffBaseRef, diffHeadRef } = v;
        setTimeout(() => {
          if (Router.current() !== 'review' || revUi.lastHandledOpts !== opts ||
              scope !== vcsDiffScopeKey() || diffBaseRef !== v.diffBaseRef || diffHeadRef !== v.diffHeadRef ||
              v.diffBusy || isDiffCurrent()) return;
          runReviewDiff();
        }, 0);
      }

      const diff = vcsCurrentDiff();
      if (!diff) invalidateOffscreenCaches(true);
      const diffError = !diff && !v.diffBusy && typeof vcsCurrentDiffError === 'function'
        ? vcsCurrentDiffError()
        : null;
      const ecnCount = (diff && diff.ecn_items ? diff.ecn_items.length : 0);
      const schCount = getSchematicChangeCount(diff);
      const attrCount = (diff && diff.physics_attribution ? diff.physics_attribution.length : 0);
      const bd = (diff && diff.bom_diff) || {};
      const nd = (diff && diff.netlist_diff) || {};
      const bomCount = (bd.added || []).length + (bd.removed || []).length +
        (bd.modified || []).length + ((diff && diff.placement_diff) || []).length +
        (nd.added_nets || []).length + (nd.removed_nets || []).length +
        (nd.pin_reassignments || []).length;
      const pinCount = (currentReviewData().pins || []).length;
      const counts = countChangeSummary(diff);
      const mode = state.vcs.diffMode || 'overlay';
      const layers = syncLayerFilters(diff);
      const f = ensureFiltersState();
      const iso = ensureIsolationState();
      const isoTarget = getActiveIsolationTarget(diff);
      const ruler = ensureRulerState();
      const filteredEcns = getFilteredEcnItems(diff);
      const stepIdx = filteredEcns.findIndex((e) => e.id === revUi.selectedEcnId);
      const stepText = (stepIdx >= 0 ? (stepIdx + 1) : 0) + ' / ' + filteredEcns.length;
      const stepDisabled = filteredEcns.length === 0 ? ' disabled' : '';

      const layerStats = layers.map((lyr) => {
        const d = countLayerDelta(diff, lyr);
        return { name: lyr, vis: layerVisible(lyr), color: layerColor(lyr), delta: d };
      });
      const visibleLayerCount = layerStats.filter((l) => l.vis).length;
      const quickLayers = layerStats.slice(0, 6);
      const layerPopoverRows = layerStats.map((l) => {
        const d = l.delta;
        const deltaTxt = d.total > 0 ? ('+' + d.add + '/-' + d.rem + '/~' + d.mod) : '0';
        const disp = typeof formatLayerDisplay === 'function' ? formatLayerDisplay(l.name) : l.name;
        return '<label class="ws-rev-layer-row" title="' + escapeHtml(disp) + '">' +
          '<span class="ws-rev-layer-row-left">' +
            '<input type="checkbox" data-rev-layer="' + escapeHtml(l.name) + '"' + (l.vis ? ' checked' : '') + '>' +
            '<span class="ws-rev-swatch" style="background:' + escapeHtml(l.color) + '"></span>' +
            '<span class="ws-rev-layer-name">' + escapeHtml(l.name) + '</span>' +
          '</span>' +
          '<span class="ws-rev-layer-delta' + (d.total > 0 ? ' has-diff' : '') + '">' + escapeHtml(deltaTxt) + '</span>' +
        '</label>';
      }).join('');
      const quickChipsHtml = quickLayers.map((l) => {
        const d = l.delta;
        const cntHtml = d.total > 0 ? ('<span class="ws-rev-layer-cnt">' + d.total + '</span>') : '';
        return '<button type="button" class="ws-rev-layer-chip' + (l.vis ? ' active' : '') + '" data-rev-layer-chip="' + escapeHtml(l.name) + '" aria-pressed="' + String(l.vis) + '" title="' + escapeHtml(l.name + (d.total ? (' (+' + d.add + '/-' + d.rem + '/~' + d.mod + ')') : '')) + '">' +
          '<span class="ws-rev-swatch" style="background:' + escapeHtml(l.color) + '"></span>' +
          '<span>' + escapeHtml(l.name) + '</span>' +
          cntHtml +
        '</button>';
      }).join('');
      const kindDefs = [
        { k: 'traces', l: '走线' },
        { k: 'pours', l: '铺铜' },
        { k: 'vias', l: '过孔' },
        { k: 'pads', l: '焊盘' },
        { k: 'components', l: '器件' },
        { k: 'outline', l: '板框' },
      ];
      const kindsHtml = kindDefs.map((kd) =>
        '<label class="ws-rev-chk"><input type="checkbox" data-rev-kind="' + kd.k + '"' + (f.kinds[kd.k] !== false ? ' checked' : '') + '>' + kd.l + '</label>'
      ).join('');

      const drawerBodyHtml = renderDrawerBodyHtml(diff, ctx, diffError);

      const needsSnapshot = ctx.project.connected && !choices.head && !v.commits?.length && !v.statusBusy;
      const unchanged = choices.clean && choices.head && choices.resolve(v.diffBaseRef) === choices.head && v.diffHeadRef === WORK;
      const stageEmptyHtml = !diff
        ? (v.diffBusy
            ? '<div class="ws-rev-stage-empty"><div class="ws-rev-diff-progress prog-bar" id="wsRevDiffProgress" data-rev-diff-progress></div></div>'
            : '<div class="ws-rev-stage-empty">' + (diffError
                ? EDS.ErrorState(diffError, { className: 'ws-rev-error-card', actions: buildDiffErrorActions(diffError, 'Stage') })
                : EDS.EmptyState({
                    title: needsSnapshot ? '尚未建立快照' :
                      unchanged ? '当前设计与最近快照一致' : '尚未运行设计对比',
                    description: !ctx.project.connected ? '同步当前 PCB、打开本地工程或体验内置示例板后，面板会自动建立版本库并保存首个快照。' :
                      needsSnapshot ? '前往版本管理，提交当前设计作为首个快照。' :
                      unchanged ? '' :
                      v.commits?.length === 1 ? '已建立初始快照，可与当前设计进行对比。' :
                      '选择基准版本和对比版本，查看铜皮、过孔、元件与物理归因变化。',
                    actionHtml: ctx.project.connected
                      ? '<button type="button" class="btn btn-primary" id="wsRevEmptyRunBtn">' +
                        (needsSnapshot ? '前往版本管理' : unchanged ? '重新检查' : '运行对比') + '</button>'
                      : EDS.BoardLoadActions({ autoAnalyze: false }),
                  })) + '</div>')
        : (v.diffBusy
            ? '<div class="ws-rev-diff-progress-overlay"><div class="ws-rev-diff-progress prog-bar" id="wsRevDiffProgress" data-rev-diff-progress></div></div>'
            : '');

      panel.innerHTML =
        '<div class="ws-rev-root">' +
          '<div class="ws-rev-bar">' +
            renderPair(choices) +
            '<div class="ws-rev-group">' +
              '<div class="ws-rev-seg" role="tablist" aria-label="对比视图模式">' +
                '<button type="button" class="ws-rev-mode-btn' + (mode === 'overlay' ? ' active' : '') + '" role="tab" aria-selected="' + (mode === 'overlay' ? 'true' : 'false') + '" tabindex="' + (mode === 'overlay' ? '0' : '-1') + '" data-rev-mode="overlay">Overlay</button>' +
                '<button type="button" class="ws-rev-mode-btn' + (mode === 'swipe' ? ' active' : '') + '" role="tab" aria-selected="' + (mode === 'swipe' ? 'true' : 'false') + '" tabindex="' + (mode === 'swipe' ? '0' : '-1') + '" data-rev-mode="swipe">Swipe</button>' +
                '<button type="button" class="ws-rev-mode-btn' + (mode === 'blink' ? ' active' : '') + '" role="tab" aria-selected="' + (mode === 'blink' ? 'true' : 'false') + '" tabindex="' + (mode === 'blink' ? '0' : '-1') + '" data-rev-mode="blink">Blink</button>' +
                '<button type="button" class="ws-rev-mode-btn' + (mode === 'side-by-side' ? ' active' : '') + '" role="tab" aria-selected="' + (mode === 'side-by-side' ? 'true' : 'false') + '" tabindex="' + (mode === 'side-by-side' ? '0' : '-1') + '" data-rev-mode="side-by-side">Side-by-Side</button>' +
              '</div>' +
              '<div class="ws-rev-blink' + (mode === 'blink' ? ' show' : '') + '">' +
                '<button type="button" class="btn btn-xs" id="wsRevBlinkToggle" aria-pressed="' + (state.vcs.blinkPlaying ? 'true' : 'false') + '">' + (state.vcs.blinkPlaying ? '暂停' : '播放') + '</button>' +
                '<button type="button" class="btn btn-xs" id="wsRevBlinkStep" title="手动切换 A/B 帧" aria-label="手动切换 A/B 帧">切换 A/B</button>' +
                EDS.FormField({
                  id: 'wsRevBlinkHz',
                  type: 'range',
                  label: '闪烁频率',
                  srOnly: true,
                  min: BlinkUtils.formatBlinkHzValue(BlinkUtils.MIN_HZ),
                  max: BlinkUtils.formatBlinkHzValue(BlinkUtils.MAX_HZ),
                  step: String(BlinkUtils.STEP_HZ),
                  value: BlinkUtils.formatBlinkHzValue(state.vcs.blinkHz),
                }) +
                '<span id="wsRevBlinkHzVal" class="ws-rev-blink-hz">' + escapeHtml(BlinkUtils.formatBlinkHz(state.vcs.blinkHz)) + '</span>' +
                '<span id="wsRevBlinkRole" class="eds-role-badge ' + (state.vcs.blinkShowHead ? 'role-b' : 'role-a') + '">' + (state.vcs.blinkShowHead ? 'B' : 'A') + '</span>' +
              '</div>' +
              '<div class="ws-rev-stepper" aria-label="ECN 变更步进">' +
                '<button type="button" class="btn btn-xs" id="wsRevStepPrev" title="上一项 ECN 变更 ([)"' + stepDisabled + '>‹</button>' +
                '<span id="wsRevStepCount" class="ws-rev-step-count">' + escapeHtml(stepText) + '</span>' +
                '<button type="button" class="btn btn-xs" id="wsRevStepNext" title="下一项 ECN 变更 (])"' + stepDisabled + '>›</button>' +
              '</div>' +
            '</div>' +
            '<div class="ws-rev-group">' +
              '<label class="ws-rev-chk" title="小于此位移阈值的元件坐标微调将被忽略">' +
                '<span>容差(mm)</span>' +
                '<input type="number" id="wsRevMoveTol" class="jlc-rules-cell-input" style="width:66px;" step="0.01" min="0" max="5" value="' + escapeHtml(String(state.vcs.moveToleranceMm != null ? state.vcs.moveToleranceMm : 0.05)) + '" />' +
              '</label>' +
              '<button type="button" class="btn btn-xs" id="wsRevFit">适配视图</button>' +
              '<button type="button" class="btn btn-xs' + (state.vcs.diffOnly ? ' active' : '') + '" id="wsRevDiffOnly" aria-pressed="' + (state.vcs.diffOnly ? 'true' : 'false') + '">仅变更</button>' +
              '<button type="button" class="btn btn-xs' + (revUi.showLabels ? ' active' : '') + '" id="wsRevLabels" aria-pressed="' + (revUi.showLabels ? 'true' : 'false') + '">位号</button>' +
              '<button type="button" class="btn btn-xs' + (revUi.pinMode ? ' active' : '') + '" id="wsRevPinMode" aria-pressed="' + (revUi.pinMode ? 'true' : 'false') + '" title="开启后点击画布任意坐标添加空间批注图钉">图钉批注</button>' +
              '<button type="button" class="btn btn-xs' + (iso.active && isoTarget ? ' active' : '') + '" id="wsRevIsolateBtn" aria-pressed="' + (iso.active && isoTarget ? 'true' : 'false') + '" title="隔离当前选中 ECN 的网络/位号（Esc 清除）">隔离</button>' +
              '<button type="button" class="btn btn-xs' + (ruler.active ? ' active' : '') + '" id="wsRevRuler" aria-pressed="' + (ruler.active ? 'true' : 'false') + '" title="点对点测距 (快捷键 M)">测距</button>' +
              '<button type="button" class="btn btn-xs ws-rev-adv-only' + (!revUi.filtersCollapsed ? ' active' : '') + '" id="wsRevToggleFilters" aria-controls="wsRevFilters" aria-expanded="' + String(!revUi.filtersCollapsed) + '" title="收起或展开图层筛选条">' + (revUi.filtersCollapsed ? '展开筛选 ▾' : '收起筛选 ▴') + '</button>' +
            '</div>' +
          '</div>' +

          '<div id="wsRevFilters" class="ws-rev-filters' + (revUi.filtersCollapsed ? ' collapsed' : '') + '">' +
            '<div class="ws-rev-chk-group">' +
              '<button type="button" class="btn btn-xs" id="wsRevLayersBtn" popovertarget="wsRevLayersPopover" title="按铜层与机械层精细筛选">图层 (<span id="wsRevLayersCount">' + visibleLayerCount + '/' + layerStats.length + '</span>) ▾</button>' +
              '<div popover="auto" id="wsRevLayersPopover" class="ws-rev-layers-pop" aria-label="图层筛选">' +
                '<div class="ws-rev-layers-pop-head">' +
                  '<span>铜层与机械层 (' + layerStats.length + ')</span>' +
                  '<div class="ws-rev-layers-pop-actions">' +
                    '<button type="button" class="btn btn-xs" id="wsRevLayersAll">全选</button>' +
                    '<button type="button" class="btn btn-xs" id="wsRevLayersNone">全不选</button>' +
                  '</div>' +
                '</div>' +
                '<div class="ws-rev-layers-pop-list">' + layerPopoverRows + '</div>' +
              '</div>' +
              quickChipsHtml +
              '<span class="ws-rev-filter-sep" aria-hidden="true"></span>' +
              kindsHtml +
              '<span id="wsRevIsolatePill" class="ws-rev-isolate-pill"' + (isoTarget ? '' : ' style="display:none"') + '>' +
                '<span id="wsRevIsolateLabel">' + (isoTarget ? escapeHtml('隔离: ' + isoTarget.label) : '') + '</span>' +
                '<button type="button" id="wsRevIsolateClear" title="清除画布隔离 (Esc)" aria-label="清除画布隔离">×</button>' +
              '</span>' +
            '</div>' +
            '<div class="ws-rev-legend">' +
              EDS.ChangeChip('added', String(counts.add)) +
              EDS.ChangeChip('removed', String(counts.rem)) +
              EDS.ChangeChip('modified', String(counts.mod)) +
              '<button type="button" class="btn btn-xs btn-ghost ws-rev-adv-only" id="wsRevHideFilters" title="收起图层筛选条" aria-label="收起图层筛选条">收起 ▴</button>' +
            '</div>' +
          '</div>' +

          '<div id="wsRevStage" class="ws-rev-stage' + (revUi.pinMode ? ' pin-mode' : '') + (ruler.active ? ' measuring' : '') + '">' +
            '<canvas id="wsRevCanvas" class="ws-rev-canvas' + (mode === 'side-by-side' ? ' is-hidden' : '') + '" role="img" tabindex="0" aria-label="PCB 设计差异对比画布"></canvas>' +
            '<div id="wsRevSplit" class="ws-rev-split' + (mode === 'side-by-side' ? ' show' : '') + '">' +
              '<div class="ws-rev-pane">' +
                '<canvas id="wsRevCanvasA" class="ws-rev-canvas" role="img" tabindex="0" aria-label="基准版本 A 对比画布"></canvas>' +
                '<span class="ws-rev-pane-tag">' + EDS.RoleBadge('A') + escapeHtml(shortRef(state.vcs.diffBaseRef)) + '</span>' +
              '</div>' +
              '<div class="ws-rev-pane">' +
                '<canvas id="wsRevCanvasB" class="ws-rev-canvas" role="img" tabindex="0" aria-label="目标版本 B 对比画布"></canvas>' +
                '<span class="ws-rev-pane-tag">' + EDS.RoleBadge('B') + escapeHtml(shortRef(state.vcs.diffHeadRef)) + '</span>' +
              '</div>' +
            '</div>' +
            '<div id="wsRevSwipeTags" class="ws-rev-swipe-tags' + (mode === 'swipe' && diff ? ' show' : '') + '">' +
              '<span class="ws-rev-pane-tag">' + EDS.RoleBadge('A') + escapeHtml(shortRef(state.vcs.diffBaseRef)) + '（左）</span>' +
              '<div class="ws-rev-swipe-controls" role="group" aria-label="对比分割线单点调节">' +
                '<button type="button" class="btn btn-xs" id="wsRevSwipeLeft" title="分割线向左移动" aria-label="分割线向左移动">◀</button>' +
                '<button type="button" class="btn btn-xs" id="wsRevSwipeCenter" title="分割线居中 (50%)" aria-label="分割线居中 50%">50%</button>' +
                '<button type="button" class="btn btn-xs" id="wsRevSwipeRight" title="分割线向右移动" aria-label="分割线向右移动">▶</button>' +
              '</div>' +
              '<span class="ws-rev-pane-tag">' + EDS.RoleBadge('B') + escapeHtml(shortRef(state.vcs.diffHeadRef)) + '（右）</span>' +
            '</div>' +
            '<div id="wsRevSwipeHandle" class="ws-rev-swipe-handle' + (mode === 'swipe' && diff ? ' show' : '') + '" role="slider" tabindex="0" aria-orientation="horizontal" aria-valuemin="5" aria-valuemax="95" aria-valuenow="' + Math.round(Math.max(5, Math.min(95, (state.vcs.swipeFrac || 0.5) * 100))) + '" aria-valuetext="A ' + Math.round(Math.max(5, Math.min(95, (state.vcs.swipeFrac || 0.5) * 100))) + '% / B ' + (100 - Math.round(Math.max(5, Math.min(95, (state.vcs.swipeFrac || 0.5) * 100)))) + '%" aria-label="对比分割线位置" title="拖动或使用方向键对比 A 与 B">' +
              '<div class="ws-rev-swipe-knob" aria-hidden="true">⇄</div>' +
            '</div>' +
            '<div id="wsRevHud" class="ws-rev-hud"></div>' +
            '<div id="wsRevPinComposer" class="ws-rev-pin-composer">' +
              '<div class="ws-rev-pin-composer-hdr"><span>添加图钉批注</span><span id="wsRevPinCoord"></span></div>' +
              EDS.FormField({
                id: 'wsRevPinInput',
                tag: 'textarea',
                label: '审查意见',
                srOnly: true,
                className: 'ws-rev-textarea',
                placeholder: '输入审查意见…',
                attrs: { rows: '3' },
              }) +
              '<div class="ws-rev-inline-row">' +
                '<button type="button" class="btn btn-xs btn-primary" id="wsRevPinSave">保存图钉</button>' +
                '<button type="button" class="btn btn-xs" id="wsRevPinCancel">取消</button>' +
              '</div>' +
            '</div>' +
            stageEmptyHtml +
          '</div>' +

          '<div class="ws-rev-canvas-status">' +
            '<span id="wsRevCoord">X 0.00 mm  Y 0.00 mm</span>' +
            '<span id="wsRevMeasure" class="ws-rev-measure"></span>' +
            '<span id="wsRevModeStatus">模式 ' + escapeHtml(mode.toUpperCase()) + '</span>' +
            '<span id="wsRevZoom">缩放 100%</span>' +
          '</div>' +

          '<div id="wsRevDrawerSplitter" class="eds-splitter eds-splitter-v' + (revUi.drawerCollapsed ? ' is-hidden' : '') + '" title="拖动调整变更清单高度（双击恢复默认）" aria-label="调整变更清单高度"></div>' +
          '<section id="wsRevDrawer" class="ws-rev-drawer' + (revUi.drawerCollapsed ? ' collapsed' : '') + '">' +
            '<div class="ws-rev-drawer-bar">' +
              '<div class="ws-rev-tabs" role="tablist" aria-label="变更清单分类">' +
                '<button type="button" class="ws-rev-tab' + (revUi.activeTab === 'ecn' ? ' active' : '') + '" role="tab" aria-selected="' + (revUi.activeTab === 'ecn' ? 'true' : 'false') + '" tabindex="' + (revUi.activeTab === 'ecn' ? '0' : '-1') + '" data-rev-tab="ecn">ECN 变更 (' + ecnCount + ')</button>' +
                '<button type="button" class="ws-rev-tab' + (revUi.activeTab === 'schematic' ? ' active' : '') + '" role="tab" aria-selected="' + (revUi.activeTab === 'schematic' ? 'true' : 'false') + '" tabindex="' + (revUi.activeTab === 'schematic' ? '0' : '-1') + '" data-rev-tab="schematic">原理图 (' + schCount + ')</button>' +
                '<button type="button" class="ws-rev-tab' + (revUi.activeTab === 'physics' ? ' active' : '') + '" role="tab" aria-selected="' + (revUi.activeTab === 'physics' ? 'true' : 'false') + '" tabindex="' + (revUi.activeTab === 'physics' ? '0' : '-1') + '" data-rev-tab="physics">物理归因 (' + attrCount + ')</button>' +
                '<button type="button" class="ws-rev-tab' + (revUi.activeTab === 'bom' ? ' active' : '') + '" role="tab" aria-selected="' + (revUi.activeTab === 'bom' ? 'true' : 'false') + '" tabindex="' + (revUi.activeTab === 'bom' ? '0' : '-1') + '" data-rev-tab="bom">BOM 与网表 (' + bomCount + ')</button>' +
                '<button type="button" class="ws-rev-tab' + (revUi.activeTab === 'reviews' ? ' active' : '') + '" role="tab" aria-selected="' + (revUi.activeTab === 'reviews' ? 'true' : 'false') + '" tabindex="' + (revUi.activeTab === 'reviews' ? '0' : '-1') + '" data-rev-tab="reviews">审查与签核 (' + pinCount + ')</button>' + // eds-allow: copy
              '</div>' +
              '<div class="ws-rev-drawer-right">' +
                '<div class="ws-rev-stepper" aria-label="ECN 抽屉步进">' +
                  '<button type="button" class="btn btn-xs" id="wsRevDrawerStepPrev" title="上一项 ECN 变更 ([)"' + stepDisabled + '>‹ 上一项</button>' +
                  '<span id="wsRevDrawerStepCount" class="ws-rev-step-count">' + escapeHtml(stepText) + '</span>' +
                  '<button type="button" class="btn btn-xs" id="wsRevDrawerStepNext" title="下一项 ECN 变更 (])"' + stepDisabled + '>下一项 ›</button>' +
                '</div>' +
                '<button type="button" class="btn btn-xs" id="wsRevToggleDrawer" aria-controls="wsRevDrawerBody" aria-expanded="' + String(!revUi.drawerCollapsed) + '">' + (revUi.drawerCollapsed ? '展开 ▴' : '收起 ▾') + '</button>' +
              '</div>' +
            '</div>' +
            '<div class="ws-rev-drawer-body" id="wsRevDrawerBody">' + drawerBodyHtml + '</div>' +
          '</section>' +
        '</div>';

      bindReviewEvents(panel, ctx, choices);
      updateRulerStatus();
      if (diff) {
        setTimeout(() => {
          if (!state.vcs.diffFocusBox) fitBbox(state.vcs.diffBoardBbox, false);
          scheduleDraw();
        }, 0);
      }
      startBlinkLoop();
    }

    function buildDiffErrorActions(errObj, suffix) {
      /** @type {Array<{ id?: string, label: string, primary?: boolean, dataAction?: string }>} */
      const actions = [
        { id: 'wsRevErrorRetry' + suffix, label: '重试对比', primary: true, dataAction: 'retry' },
      ];
      if (errObj && errObj.code === 'NO_OPEN_PROJECT') {
        actions.push({ id: 'wsRevErrorConnect' + suffix, label: '连接工程', primary: false, dataAction: 'connect' });
      } else if (errObj && errObj.code === 'CONNECTION_FAILED') {
        actions.push({ id: 'wsRevErrorEngine' + suffix, label: '检查引擎状态', primary: false, dataAction: 'engine' });
      }
      return actions;
    }

    function bindDiffErrorActions(rootEl) {
      if (!rootEl) return;
      rootEl.querySelectorAll('[data-error-action="retry"]').forEach((btn) => {
        btn.addEventListener('click', () => runReviewDiff({ retry: true }));
      });
      rootEl.querySelectorAll('[data-error-action="connect"]').forEach((btn) => {
        btn.addEventListener('click', () => EDS.openConnectWizard());
      });
      rootEl.querySelectorAll('[data-error-action="engine"]').forEach((btn) => {
        btn.addEventListener('click', () => {
          if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.open === 'function') {
            EngineController.open();
          } else {
            EDS.openConnectWizard();
          }
        });
      });
    }

    function stopDiffProgressTick() {
      if (revUi.diffTickTimer != null) {
        clearInterval(revUi.diffTickTimer);
        revUi.diffTickTimer = null;
      }
    }

    function paintDiffProgress(panel) {
      const host = panel ? panel.querySelector('[data-rev-diff-progress]') : null;
      if (!state.vcs.diffBusy || !host || host.isConnected === false) {
        stopDiffProgressTick();
        if (host && typeof ProgressiveRunner !== 'undefined' && ProgressiveRunner && typeof ProgressiveRunner.paint === 'function') {
          ProgressiveRunner.paint(host, null);
        }
        return;
      }
      const startedAt = Number(state.vcs.diffStartedAt) || Date.now();
      const elapsedMs = Math.max(0, Date.now() - startedAt);
      const pct = Math.min(95, Math.max(8, Math.round(10 + 85 * (1 - Math.exp(-elapsedMs / 15000)))));
      const detail = 'A ' + shortRef(state.vcs.diffBaseRef) + ' → B ' + shortRef(state.vcs.diffHeadRef);
      if (typeof ProgressiveRunner !== 'undefined' && ProgressiveRunner && typeof ProgressiveRunner.paint === 'function') {
        ProgressiveRunner.paint(host, {
          state: 'running',
          current_label_zh: '正在对比设计',
          current_detail_zh: detail,
          percent: pct,
          elapsed_ms: elapsedMs,
          eta_ms: null,
        }, {
          onCancel: () => {
            if (typeof vcsCancelDiff === 'function') vcsCancelDiff();
          },
        });
      }
      if (revUi.diffTickTimer == null) {
        revUi.diffTickTimer = setInterval(() => {
          if (!state.vcs.diffBusy || !revUi.panel || Router.current() !== 'review') {
            stopDiffProgressTick();
            return;
          }
          paintDiffProgress(revUi.panel);
        }, 1000);
      }
    }

    function renderDrawerBodyHtml(diff, ctx, diffErrorOpt) {
      const v = state.vcs;
      if (!diff) {
        const diffError = diffErrorOpt !== undefined
          ? diffErrorOpt
          : (!v.diffBusy && typeof vcsCurrentDiffError === 'function' ? vcsCurrentDiffError() : null);
        return diffError
          ? EDS.ErrorState(diffError, { compact: true, actions: buildDiffErrorActions(diffError, 'Drawer') })
          : EDS.EmptyState({
              title: v.diffBusy ? '对比清单' : '尚无对比清单',
              description: v.diffBusy ? '' : ctx && ctx.project && ctx.project.connected
                ? '点击「运行对比」查看 ECN 变更、BOM 差异与物理归因。'
                : '读取 PCB 后会自动建立版本库并保存首个快照。',
            });
      }
      if (revUi.activeTab === 'ecn') return renderEcnDrawerHtml(diff);
      if (revUi.activeTab === 'schematic') return renderSchematicDrawerHtml(diff);
      if (revUi.activeTab === 'physics') return renderPhysicsDrawerHtml(diff, ctx);
      if (revUi.activeTab === 'reviews') return renderReviewsDrawerHtml();
      return renderBomDrawerHtml(diff);
    }

    function bindReviewEvents(panel, ctx, choices) {
      bindPair(panel, choices);
      paintDiffProgress(panel);

      const emptyRun = panel.querySelector('#wsRevEmptyRunBtn');
      if (emptyRun) emptyRun.addEventListener('click', () => runReviewDiff());
      EDS.bindBoardLoadActions(panel, { autoAnalyze: false });

      bindDiffErrorActions(panel);

      const modeTablist = panel.querySelector('.ws-rev-seg[role="tablist"]');
      const modeTabCtrl = modeTablist && typeof EDS !== 'undefined' && EDS && typeof EDS.attachTablist === 'function'
        ? EDS.attachTablist(modeTablist, {
          tabSelector: '[data-rev-mode]',
          onSelect: (tab) => {
            applyDiffMode(tab.getAttribute('data-rev-mode') || 'overlay', tab, true);
          },
        })
        : null;
      const applyDiffMode = (nextMode, activeBtn, preserveFocus) => {
        const d = resolveDeps();
        const prevMode = d.state.vcs.diffMode || 'overlay';
        const modePatch = { diffMode: nextMode };
        if (nextMode === 'blink' && BlinkUtils.prefersReducedMotion()) {
          modePatch.blinkPlaying = false;
        }
        d.AppStore.patchVcs(modePatch);
        revUi.invalidateRects?.();
        if ((prevMode === 'side-by-side') !== (nextMode === 'side-by-side')) {
          if (nextMode !== 'blink') stopBlinkLoop();
          Router.refreshActive();
          if (preserveFocus) {
            const nextBtn = revUi.panel && revUi.panel.querySelector('[data-rev-mode="' + nextMode + '"]');
            if (nextBtn && typeof nextBtn.focus === 'function') nextBtn.focus();
          }
          requestAnimationFrame(() => {
            fitBbox(state.vcs.diffFocusBox || state.vcs.diffBoardBbox, false);
            scheduleDraw();
          });
          return;
        }
        const hasDiff = Boolean(vcsCurrentDiff());
        if (modeTabCtrl && activeBtn) {
          modeTabCtrl.sync(activeBtn);
        } else {
          panel.querySelectorAll('[data-rev-mode]').forEach((b) => {
            const isAct = b.getAttribute('data-rev-mode') === nextMode;
            b.classList.toggle('active', isAct);
            b.setAttribute('aria-selected', isAct ? 'true' : 'false');
            b.setAttribute('tabindex', isAct ? '0' : '-1');
          });
        }
        const blinkBar = panel.querySelector('.ws-rev-blink');
        if (blinkBar) blinkBar.classList.toggle('show', nextMode === 'blink');
        const swipeTags = panel.querySelector('#wsRevSwipeTags');
        if (swipeTags) swipeTags.classList.toggle('show', nextMode === 'swipe' && hasDiff);
        const swipeHandle = panel.querySelector('#wsRevSwipeHandle');
        if (swipeHandle) swipeHandle.classList.toggle('show', nextMode === 'swipe' && hasDiff);
        const modeStatus = panel.querySelector('#wsRevModeStatus');
        if (modeStatus) modeStatus.textContent = '模式 ' + nextMode.toUpperCase();
        if (nextMode === 'blink') {
          syncBlinkControls(panel);
          startBlinkLoop();
        } else {
          stopBlinkLoop();
        }
        scheduleDraw();
      };
      panel.querySelectorAll('[data-rev-mode]').forEach((btn) => {
        btn.addEventListener('click', () => {
          applyDiffMode(btn.getAttribute('data-rev-mode') || 'overlay', btn, false);
        });
      });

      const stepPrevBtns = [panel.querySelector('#wsRevStepPrev'), panel.querySelector('#wsRevDrawerStepPrev')];
      const stepNextBtns = [panel.querySelector('#wsRevStepNext'), panel.querySelector('#wsRevDrawerStepNext')];
      stepPrevBtns.forEach((b) => { if (b) b.addEventListener('click', () => stepEcn(-1)); });
      stepNextBtns.forEach((b) => { if (b) b.addEventListener('click', () => stepEcn(1)); });

      const rulerBtn = panel.querySelector('#wsRevRuler');
      if (rulerBtn) {
        rulerBtn.addEventListener('click', () => toggleRulerMode());
      }

      const isoBtn = panel.querySelector('#wsRevIsolateBtn');
      if (isoBtn) {
        isoBtn.addEventListener('click', () => {
          const iso = ensureIsolationState();
          const diff = vcsCurrentDiff();
          if (iso.active && getActiveIsolationTarget(diff)) {
            iso.active = false;
            iso.source = 'none';
          } else if (revUi.ecnQuery.trim()) {
            iso.active = true;
            iso.source = 'search';
          } else {
            iso.active = true;
            iso.source = 'ecn';
          }
          updateIsolationUi();
          invalidateOffscreenCaches(false);
          scheduleDraw();
        });
      }
      const isoClear = panel.querySelector('#wsRevIsolateClear');
      if (isoClear) {
        isoClear.addEventListener('click', () => {
          const iso = ensureIsolationState();
          iso.active = false;
          iso.source = 'none';
          updateIsolationUi();
          invalidateOffscreenCaches(false);
          scheduleDraw();
        });
      }

      bindBlinkEnvListeners();

      const blinkToggle = panel.querySelector('#wsRevBlinkToggle');
      if (blinkToggle) {
        blinkToggle.addEventListener('click', () => {
          const nextPlaying = !state.vcs.blinkPlaying;
          resolveDeps().AppStore.patchVcs({ blinkPlaying: nextPlaying }, { silent: true });
          syncBlinkControls(panel);
          if (nextPlaying) startBlinkLoop();
          else stopBlinkLoop();
        });
      }
      const blinkStep = panel.querySelector('#wsRevBlinkStep');
      if (blinkStep) {
        blinkStep.addEventListener('click', () => {
          stepBlinkFrame();
        });
      }
      const blinkHz = panel.querySelector('#wsRevBlinkHz');
      if (blinkHz) {
        blinkHz.addEventListener('input', () => {
          const clampedHz = BlinkUtils.clampBlinkHz(blinkHz.value);
          resolveDeps().AppStore.patchVcs({ blinkHz: clampedHz }, { silent: true });
          syncBlinkControls(panel);
        });
      }

      const moveTolInp = panel.querySelector('#wsRevMoveTol');
      if (moveTolInp) {
        moveTolInp.addEventListener('change', () => {
          const v = parseFloat(moveTolInp.value);
          if (Number.isFinite(v) && v >= 0) {
            resolveDeps().AppStore.patchVcs({ moveToleranceMm: v });
            if (state.vcs.diffData && !state.vcs.diffBusy) {
              runReviewDiff();
            }
          }
        });
      }
      const fitBtn = panel.querySelector('#wsRevFit');
      if (fitBtn) {
        fitBtn.addEventListener('click', () => {
          resolveDeps().AppStore.patchVcs({ diffFocusBox: null }, { silent: true });
          fitBbox(state.vcs.diffBoardBbox, true);
          scheduleDraw();
        });
      }
      const diffOnlyBtn = panel.querySelector('#wsRevDiffOnly');
      if (diffOnlyBtn) {
        EDS.syncToggleButton(diffOnlyBtn, Boolean(state.vcs.diffOnly));
        diffOnlyBtn.addEventListener('click', () => {
          const nextDiffOnly = !state.vcs.diffOnly;
          resolveDeps().AppStore.patchVcs({ diffOnly: nextDiffOnly });
          EDS.syncToggleButton(diffOnlyBtn, nextDiffOnly);
          invalidateOffscreenCaches(false);
          scheduleDraw();
        });
      }
      const labelsBtn = panel.querySelector('#wsRevLabels');
      if (labelsBtn) {
        EDS.syncToggleButton(labelsBtn, Boolean(revUi.showLabels));
        labelsBtn.addEventListener('click', () => {
          revUi.showLabels = !revUi.showLabels;
          EDS.syncToggleButton(labelsBtn, revUi.showLabels);
          invalidateOffscreenCaches(false);
          scheduleDraw();
        });
      }
      const pinModeBtn = panel.querySelector('#wsRevPinMode');
      if (pinModeBtn) {
        EDS.syncToggleButton(pinModeBtn, Boolean(revUi.pinMode));
        pinModeBtn.addEventListener('click', () => {
          revUi.pinMode = !revUi.pinMode;
          EDS.syncToggleButton(pinModeBtn, revUi.pinMode);
          const stageEl = panel.querySelector('#wsRevStage');
          if (stageEl) stageEl.classList.toggle('pin-mode', revUi.pinMode);
          if (!revUi.pinMode) {
            revUi.pendingPin = null;
            const comp = panel.querySelector('#wsRevPinComposer');
            if (comp) comp.classList.remove('show');
          }
        });
      }
      const pinCancelBtn = panel.querySelector('#wsRevPinCancel');
      if (pinCancelBtn) {
        pinCancelBtn.addEventListener('click', () => {
          revUi.pendingPin = null;
          const comp = panel.querySelector('#wsRevPinComposer');
          if (comp) comp.classList.remove('show');
        });
      }
      const pinSaveBtn = panel.querySelector('#wsRevPinSave');
      if (pinSaveBtn) {
        pinSaveBtn.addEventListener('click', async () => {
          const inp = panel.querySelector('#wsRevPinInput');
          const text = inp ? inp.value.trim() : '';
          if (!revUi.pendingPin || !text) return;
          const req = Object.assign({}, revUi.pendingPin, { body: text });
          revUi.pendingPin = null;
          const comp = panel.querySelector('#wsRevPinComposer');
          if (comp) comp.classList.remove('show');
          if (inp) inp.value = '';
          const resp = await vcsUpsertReviewPin(req);
          if (resp && resp.pin && resp.pin.pin_id) {
            selectPinById(resp.pin.pin_id, false);
          }
        });
      }

      const syncLayerFilterDom = () => {
        const f = ensureFiltersState();
        const inputs = panel.querySelectorAll('[data-rev-layer]');
        let vis = 0;
        inputs.forEach((inp) => {
          if (!(inp instanceof HTMLInputElement)) return;
          const lyr = inp.getAttribute('data-rev-layer') || '';
          const on = f.layers[lyr] !== false;
          inp.checked = on;
          if (on) vis++;
        });
        panel.querySelectorAll('[data-rev-layer-chip]').forEach((chip) => {
          const lyr = chip.getAttribute('data-rev-layer-chip') || '';
          const on = f.layers[lyr] !== false;
          chip.classList.toggle('active', on);
          chip.setAttribute('aria-pressed', String(on));
        });
        const cntEl = panel.querySelector('#wsRevLayersCount');
        if (cntEl) cntEl.textContent = vis + '/' + inputs.length;
      };

      const layersTrigger = panel.querySelector('#wsRevLayersBtn');
      const layersPop = panel.querySelector('#wsRevLayersPopover');
      if (layersTrigger && layersPop) {
        let popFrame = 0;
        layersPop.addEventListener('beforetoggle', (ev) => {
          cancelAnimationFrame(popFrame);
          if (ev.newState !== 'open') return;
          layersPop.style.visibility = 'hidden';
          popFrame = requestAnimationFrame(() => {
            if (!layersPop.matches(':popover-open')) return;
            const rect = layersTrigger.getBoundingClientRect();
            const popRect = layersPop.getBoundingClientRect();
            layersPop.style.left = Math.max(4, Math.min(rect.left, window.innerWidth - popRect.width - 4)) + 'px';
            layersPop.style.top = Math.max(4, Math.min(rect.bottom + 4, window.innerHeight - popRect.height - 4)) + 'px';
            layersPop.style.visibility = '';
          });
        });
      }

      panel.querySelectorAll('[data-rev-layer]').forEach((inp) => {
        inp.addEventListener('change', () => {
          if (!(inp instanceof HTMLInputElement)) return;
          const lyr = inp.getAttribute('data-rev-layer');
          if (!lyr) return;
          const f = ensureFiltersState();
          f.layers[lyr] = Boolean(inp.checked);
          syncLayerFilterDom();
          invalidateOffscreenCaches(false);
          scheduleDraw();
        });
      });

      panel.querySelectorAll('[data-rev-layer-chip]').forEach((chip) => {
        chip.addEventListener('click', () => {
          const lyr = chip.getAttribute('data-rev-layer-chip');
          if (!lyr) return;
          const f = ensureFiltersState();
          f.layers[lyr] = !(f.layers[lyr] !== false);
          syncLayerFilterDom();
          invalidateOffscreenCaches(false);
          scheduleDraw();
        });
      });

      const layersAllBtn = panel.querySelector('#wsRevLayersAll');
      if (layersAllBtn) {
        layersAllBtn.addEventListener('click', () => {
          const f = ensureFiltersState();
          panel.querySelectorAll('[data-rev-layer]').forEach((inp) => {
            const lyr = inp.getAttribute('data-rev-layer');
            if (lyr) f.layers[lyr] = true;
          });
          syncLayerFilterDom();
          invalidateOffscreenCaches(false);
          scheduleDraw();
        });
      }

      const layersNoneBtn = panel.querySelector('#wsRevLayersNone');
      if (layersNoneBtn) {
        layersNoneBtn.addEventListener('click', () => {
          const f = ensureFiltersState();
          panel.querySelectorAll('[data-rev-layer]').forEach((inp) => {
            const lyr = inp.getAttribute('data-rev-layer');
            if (lyr) f.layers[lyr] = false;
          });
          syncLayerFilterDom();
          invalidateOffscreenCaches(false);
          scheduleDraw();
        });
      }

      panel.querySelectorAll('[data-rev-kind]').forEach((inp) => {
        inp.addEventListener('change', () => {
          if (!(inp instanceof HTMLInputElement)) return;
          const k = inp.getAttribute('data-rev-kind');
          if (!k) return;
          const f = ensureFiltersState();
          f.kinds[k] = Boolean(inp.checked);
          invalidateOffscreenCaches(false);
          scheduleDraw();
        });
      });

      // Filters collapse (Advanced mode) & Standard mode options toggle canvas refit
      const setFiltersCollapsed = (collapsed) => {
        revUi.filtersCollapsed = Boolean(collapsed);
        const fBar = panel.querySelector('#wsRevFilters');
        if (fBar) fBar.classList.toggle('collapsed', revUi.filtersCollapsed);
        const fBtn = panel.querySelector('#wsRevToggleFilters');
        if (fBtn) {
          fBtn.classList.toggle('active', !revUi.filtersCollapsed);
          fBtn.setAttribute('aria-expanded', String(!revUi.filtersCollapsed));
          fBtn.textContent = revUi.filtersCollapsed ? '展开筛选 ▾' : '收起筛选 ▴';
        }
        refitAndDrawCanvas();
      };
      const toggleFiltersBtn = panel.querySelector('#wsRevToggleFilters');
      if (toggleFiltersBtn) {
        toggleFiltersBtn.addEventListener('click', () => setFiltersCollapsed(!revUi.filtersCollapsed));
      }
      const hideFiltersBtn = panel.querySelector('#wsRevHideFilters');
      if (hideFiltersBtn) {
        hideFiltersBtn.addEventListener('click', () => setFiltersCollapsed(true));
      }
      const rootEl = panel.querySelector('.ws-rev-root');
      if (rootEl) {
        rootEl.addEventListener('click', (ev) => {
          if (ev.target && ev.target.closest('#wbReviewOptions')) {
            refitAndDrawCanvas();
          }
        });
      }

      // Drawer tabs, vertical splitter & collapse
      const drawerSplitterEl = panel.querySelector('#wsRevDrawerSplitter');
      const drawerBodyEl = panel.querySelector('#wsRevDrawerBody');
      const toggleDrawer = panel.querySelector('#wsRevToggleDrawer');
      const drawerTablist = panel.querySelector('.ws-rev-tabs[role="tablist"]');
      const drawerTabCtrl = drawerTablist && typeof EDS !== 'undefined' && EDS && typeof EDS.attachTablist === 'function'
        ? EDS.attachTablist(drawerTablist, {
          tabSelector: '[data-rev-tab]',
          onSelect: (tab) => {
            applyDrawerTab(tab.getAttribute('data-rev-tab') || 'ecn', tab);
          },
        })
        : null;
      const applyDrawerTab = (nextTab, activeBtn) => {
        const wasCollapsed = revUi.drawerCollapsed;
        revUi.activeTab = nextTab;
        revUi.drawerCollapsed = false;
        if (drawerTabCtrl && activeBtn) {
          drawerTabCtrl.sync(activeBtn);
        } else {
          panel.querySelectorAll('[data-rev-tab]').forEach((b) => {
            const isAct = b.getAttribute('data-rev-tab') === nextTab;
            b.classList.toggle('active', isAct);
            b.setAttribute('aria-selected', isAct ? 'true' : 'false');
            b.setAttribute('tabindex', isAct ? '0' : '-1');
          });
        }
        if (wasCollapsed) {
          const dr = panel.querySelector('#wsRevDrawer');
          if (dr) dr.classList.remove('collapsed');
          if (drawerSplitterEl) drawerSplitterEl.classList.remove('is-hidden');
          if (toggleDrawer) {
            toggleDrawer.setAttribute('aria-expanded', 'true');
            toggleDrawer.textContent = '收起 ▾';
          }
          refitAndDrawCanvas();
        }
        if (drawerBodyEl) {
          const curCtx = typeof AppStore !== 'undefined' && AppStore && typeof AppStore.get === 'function'
            ? AppStore.get()
            : ctx;
          drawerBodyEl.innerHTML = renderDrawerBodyHtml(vcsCurrentDiff(), curCtx);
          bindDiffErrorActions(drawerBodyEl);
          bindBomSortHeaders(drawerBodyEl);
        }
      };
      panel.querySelectorAll('[data-rev-tab]').forEach((btn) => {
        btn.addEventListener('click', () => {
          applyDrawerTab(btn.getAttribute('data-rev-tab') || 'ecn', btn);
        });
      });
      if (drawerSplitterEl && drawerBodyEl && typeof EDS !== 'undefined' && EDS && typeof EDS.attachSplitter === 'function') {
        revUi.drawerSplitter = EDS.attachSplitter(drawerSplitterEl, {
          direction: 'vertical',
          targetEl: drawerBodyEl,
          sizeEl: drawerBodyEl,
          cssVar: '--ws-rev-drawer-h',
          label: '调整变更清单高度',
          invert: true,
          min: 96,
          max: () => Math.max(200, Math.floor(((rootEl && rootEl.clientHeight) || 600) * 0.55)),
          storageKey: 'eds.split.reviewDrawer',
          onResize: () => scheduleDraw(),
        });
      }
      if (toggleDrawer) {
        toggleDrawer.addEventListener('click', () => {
          revUi.drawerCollapsed = !revUi.drawerCollapsed;
          const dr = panel.querySelector('#wsRevDrawer');
          if (dr) dr.classList.toggle('collapsed', revUi.drawerCollapsed);
          if (drawerSplitterEl) drawerSplitterEl.classList.toggle('is-hidden', revUi.drawerCollapsed);
          toggleDrawer.setAttribute('aria-expanded', String(!revUi.drawerCollapsed));
          toggleDrawer.textContent = revUi.drawerCollapsed ? '展开 ▴' : '收起 ▾';
          refitAndDrawCanvas();
        });
      }

      bindDrawerBodyEvents(panel);
      bindCanvasInteraction(panel);
    }

    function bindBomSortHeaders(body) {
      if (!body || typeof PhysicsTableController === 'undefined' || !PhysicsTableController) return;
      const bomTable = body.querySelector('table[data-ws-rev-bom-table]');
      if (!bomTable) return;
      const tabState = { sort: { key: revUi.bomSortCol, dir: revUi.bomSortDir } };
      PhysicsTableController.bindSortHeaders(bomTable, tabState, (nextSort) => {
        clearTimeout(revUi.bomSearchTimer);
        revUi.bomSortCol = nextSort.key;
        revUi.bomSortDir = nextSort.dir;
        const diff = vcsCurrentDiff();
        if (diff) {
          body.innerHTML = renderBomDrawerHtml(diff);
          bindBomSortHeaders(body);
        }
      }, { focusRoot: body });
    }

    const boundDrawers = new WeakSet();
    function bindDrawerBodyEvents(panel) {
      const body = panel.querySelector('#wsRevDrawerBody');
      if (!body) return;
      bindBomSortHeaders(body);
      if (boundDrawers.has(body)) return;
      boundDrawers.add(body);
      let timer;
      body.addEventListener('input', ev => {
        const input = ev.target;
        if (input.id === 'wsRevEcnSearch') {
          revUi.ecnQuery = input.value;
          clearTimeout(timer);
          const diff = vcsCurrentDiff();
          timer = setTimeout(() => {
            if (!diff || diff !== state.vcs.diffData || !input.isConnected || !body.contains(input)) return;
            const focus = document.activeElement === input;
            const start = input.selectionStart, end = input.selectionEnd;
            body.innerHTML = renderEcnDrawerHtml(diff);
            updateEcnStepperUi();
            updateIsolationUi();
            if (ensureIsolationState().active && ensureIsolationState().source === 'search') {
              invalidateOffscreenCaches(false);
              scheduleDraw();
            }
            const next = body.querySelector('#wsRevEcnSearch');
            if (focus && next) { next.focus(); next.setSelectionRange(start, end); }
          }, 120);
          return;
        }
        if (input.id === 'wsRevSchSearch') {
          revUi.schQuery = input.value;
          clearTimeout(revUi.schSearchTimer);
          const diff = vcsCurrentDiff();
          revUi.schSearchTimer = setTimeout(() => {
            if (!diff || diff !== state.vcs.diffData || !input.isConnected || !body.contains(input)) return;
            const focus = document.activeElement === input;
            const start = input.selectionStart, end = input.selectionEnd;
            body.innerHTML = renderSchematicDrawerHtml(diff);
            const next = body.querySelector('#wsRevSchSearch');
            if (focus && next) { next.focus(); next.setSelectionRange(start, end); }
          }, 100);
          return;
        }
        if (input.id === 'wsRevBomSearch') {
          revUi.bomQuery = input.value;
          clearTimeout(revUi.bomSearchTimer);
          const diff = vcsCurrentDiff();
          revUi.bomSearchTimer = setTimeout(() => {
            if (!diff || diff !== state.vcs.diffData || !input.isConnected || !body.contains(input)) return;
            const focus = document.activeElement === input;
            const start = input.selectionStart, end = input.selectionEnd;
            body.innerHTML = renderBomDrawerHtml(diff);
            bindBomSortHeaders(body);
            const next = body.querySelector('#wsRevBomSearch');
            if (focus && next) { next.focus(); next.setSelectionRange(start, end); }
          }, 100);
        }
      });
      body.addEventListener('change', (ev) => {
        const target = ev.target;
        if (target && target.id === 'wsRevSchSheet') {
          clearTimeout(revUi.schSearchTimer);
          revUi.schSheet = target.value || 'all';
          const diff = vcsCurrentDiff();
          if (diff) body.innerHTML = renderSchematicDrawerHtml(diff);
          const nextSel = body.querySelector('#wsRevSchSheet');
          if (nextSel && typeof nextSel.focus === 'function') nextSel.focus();
        }
        if (target && target.id === 'wsRevHideResolvedPins') {
          revUi.hideResolvedPins = Boolean(target.checked);
          scheduleDraw();
          return;
        }
        if (target && target.hasAttribute && target.hasAttribute('data-rev-chk')) {
          const itemId = target.getAttribute('data-rev-chk');
          if (itemId) {
            vcsUpdateReviewChecklist([{ item_id: itemId, checked: Boolean(target.checked) }]);
          }
          return;
        }
        if (target && target.id === 'wsRevImportBundleInput' && target.files && target.files[0]) {
          const file = target.files[0];
          const reader = new FileReader();
          reader.onload = () => {
            try {
              const parsed = JSON.parse(String(reader.result || '{}'));
              vcsImportReviewBundle(parsed);
            } catch (_e) {
              showBanner('无法解析所选 JSON 审查包，请确认文件格式有效。', 'warn');
            }
          };
          reader.readAsText(file, 'utf-8');
          target.value = '';
        }
      });
      body.addEventListener('keydown', (ev) => {
        const target = ev.target;
        if (!target || !target.hasAttribute) return;
        if (target.hasAttribute('data-pin-edit-input')) {
          const pid = target.getAttribute('data-pin-edit-input');
          if (ev.key === 'Enter') {
            ev.preventDefault();
            if (pid) savePinEdit(pid, target.value);
          } else if (ev.key === 'Escape') {
            ev.preventDefault();
            revUi.editingPinId = null;
            body.innerHTML = renderReviewsDrawerHtml();
          }
          return;
        }
        if (target.hasAttribute('data-chk-rename-input')) {
          const itemId = target.getAttribute('data-chk-rename-input');
          if (ev.key === 'Enter') {
            ev.preventDefault();
            if (itemId) saveChecklistRename(itemId, target.value);
          } else if (ev.key === 'Escape') {
            ev.preventDefault();
            revUi.editingChecklistId = null;
            body.innerHTML = renderReviewsDrawerHtml();
          }
          return;
        }
        if (target.id === 'wsRevChecklistAddInput' && ev.key === 'Enter') {
          ev.preventDefault();
          const text = target.value.trim();
          if (text) {
            target.value = '';
            handleAddChecklistItem(text);
          }
        }
      });
      body.addEventListener('click', ev => {
        const pinBtn = ev.target.closest(
          '[data-pin-filter],[data-pin-toggle],[data-pin-focus],[data-pin-edit],[data-pin-edit-save],[data-pin-edit-cancel],[data-pin-delete],[data-pin-reply-save],' +
          '[data-chk-rename],[data-chk-rename-save],[data-chk-rename-cancel],[data-chk-delete],#wsRevChecklistAddBtn,' +
          '#wsRevExportBundleBtn,#wsRevSignoffApprove,#wsRevSignoffChanges'
        );
        if (pinBtn && body.contains(pinBtn)) {
          ev.stopPropagation();
          if (pinBtn.hasAttribute('data-pin-filter')) {
            revUi.pinStatusFilter = pinBtn.getAttribute('data-pin-filter') || 'all';
            body.innerHTML = renderReviewsDrawerHtml();
          } else if (pinBtn.hasAttribute('data-pin-toggle')) {
            vcsSetReviewPinStatus(pinBtn.getAttribute('data-pin-toggle'), pinBtn.getAttribute('data-pin-next') || 'resolved');
          } else if (pinBtn.hasAttribute('data-pin-focus')) {
            selectPinById(pinBtn.getAttribute('data-pin-focus'), true);
          } else if (pinBtn.hasAttribute('data-pin-edit')) {
            const pid = pinBtn.getAttribute('data-pin-edit');
            if (pid) {
              revUi.editingPinId = pid;
              body.innerHTML = renderReviewsDrawerHtml();
              const inp = body.querySelector('[data-pin-edit-input="' + pid + '"]');
              if (inp) { inp.focus(); inp.select(); }
            }
          } else if (pinBtn.hasAttribute('data-pin-edit-save')) {
            const pid = pinBtn.getAttribute('data-pin-edit-save');
            const inp = body.querySelector('[data-pin-edit-input="' + pid + '"]');
            if (pid && inp) savePinEdit(pid, inp.value);
          } else if (pinBtn.hasAttribute('data-pin-edit-cancel')) {
            revUi.editingPinId = null;
            body.innerHTML = renderReviewsDrawerHtml();
          } else if (pinBtn.hasAttribute('data-pin-delete')) {
            const pid = pinBtn.getAttribute('data-pin-delete');
            if (pid) handleDeletePin(pid);
          } else if (pinBtn.hasAttribute('data-pin-reply-save')) {
            const pid = pinBtn.getAttribute('data-pin-reply-save');
            const inp = body.querySelector('[data-pin-reply-input="' + pid + '"]');
            const text = inp ? inp.value.trim() : '';
            if (pid && text) {
              if (inp) inp.value = '';
              vcsReplyReviewPin(pid, text);
            }
          } else if (pinBtn.hasAttribute('data-chk-rename')) {
            const itemId = pinBtn.getAttribute('data-chk-rename');
            if (itemId) {
              revUi.editingChecklistId = itemId;
              body.innerHTML = renderReviewsDrawerHtml();
              const inp = body.querySelector('[data-chk-rename-input="' + itemId + '"]');
              if (inp) { inp.focus(); inp.select(); }
            }
          } else if (pinBtn.hasAttribute('data-chk-rename-save')) {
            const itemId = pinBtn.getAttribute('data-chk-rename-save');
            const inp = body.querySelector('[data-chk-rename-input="' + itemId + '"]');
            if (itemId && inp) saveChecklistRename(itemId, inp.value);
          } else if (pinBtn.hasAttribute('data-chk-rename-cancel')) {
            revUi.editingChecklistId = null;
            body.innerHTML = renderReviewsDrawerHtml();
          } else if (pinBtn.hasAttribute('data-chk-delete')) {
            const itemId = pinBtn.getAttribute('data-chk-delete');
            if (itemId) {
              if (revUi.editingChecklistId === itemId) revUi.editingChecklistId = null;
              vcsDeleteReviewChecklistItem(itemId);
            }
          } else if (pinBtn.id === 'wsRevChecklistAddBtn') {
            const inp = body.querySelector('#wsRevChecklistAddInput');
            const text = inp ? inp.value.trim() : '';
            if (text) {
              if (inp) inp.value = '';
              handleAddChecklistItem(text);
            }
          } else if (pinBtn.id === 'wsRevExportBundleBtn') {
            vcsExportReviewBundle({
              baseLabel: shortRef(state.vcs.diffBaseRef),
              headLabel: shortRef(state.vcs.diffHeadRef),
            });
          } else if (pinBtn.id === 'wsRevSignoffApprove' || pinBtn.id === 'wsRevSignoffChanges') {
            const authorEl = body.querySelector('#wsRevSignoffAuthor');
            const noteEl = body.querySelector('#wsRevSignoffNote');
            const decision = pinBtn.id === 'wsRevSignoffApprove' ? 'approve' : 'request_changes';
            vcsRecordReviewSignoff(decision, noteEl ? noteEl.value.trim() : '', authorEl ? authorEl.value.trim() : '');
          }
          return;
        }
        const el = ev.target.closest('#wsRevIsolateSearch,[data-ecn-sev],[data-sch-kind],[data-sch-locate],[data-bom-domain],[data-bom-kind],#wsRevExportBomCsv,#wsRevExportBomCsvAll,[data-open-physics],[data-cause-ecn],tr[data-ecn-id],tr[data-sch-id],tr[data-bom-ref]');
        if (!el || !body.contains(el)) return;
        const diff = vcsCurrentDiff();
        const tblCtrl = typeof PhysicsTableController !== 'undefined' ? PhysicsTableController : null;
        if (el.hasAttribute('data-sch-locate')) {
          ev.stopPropagation();
          locateSchematicItemInEda(el.getAttribute('data-sch-locate'));
        } else if (el.hasAttribute('data-sch-kind')) {
          clearTimeout(revUi.schSearchTimer);
          const kind = el.getAttribute('data-sch-kind') || 'all';
          revUi.schKind = kind;
          const rerender = () => {
            if (diff) body.innerHTML = renderSchematicDrawerHtml(diff);
          };
          if (tblCtrl && typeof tblCtrl.preserveFocus === 'function') {
            tblCtrl.preserveFocus(body, '[data-sch-kind="' + kind + '"]', rerender);
          } else {
            rerender();
          }
        } else if (el.hasAttribute('data-sch-id')) {
          selectSchematicItemById(el.getAttribute('data-sch-id'), true);
        } else if (el.id === 'wsRevIsolateSearch') {
          const iso = ensureIsolationState();
          if (iso.active && iso.source === 'search') {
            iso.active = false;
            iso.source = 'none';
          } else {
            iso.active = true;
            iso.source = revUi.ecnQuery.trim() ? 'search' : 'ecn';
          }
          updateIsolationUi();
          invalidateOffscreenCaches(false);
          scheduleDraw();
        } else if (el.hasAttribute('data-ecn-sev')) {
          clearTimeout(timer);
          const sev = el.getAttribute('data-ecn-sev') || 'all';
          resolveDeps().AppStore.patchVcs({ ecnSevFilter: sev });
          const rerender = () => {
            if (diff) body.innerHTML = renderEcnDrawerHtml(diff);
            updateEcnStepperUi();
          };
          if (tblCtrl && typeof tblCtrl.preserveFocus === 'function') {
            tblCtrl.preserveFocus(body, '[data-ecn-sev="' + sev + '"]', rerender);
          } else {
            rerender();
          }
        } else if (el.hasAttribute('data-bom-domain')) {
          clearTimeout(revUi.bomSearchTimer);
          const domain = el.getAttribute('data-bom-domain') || 'all';
          revUi.bomDomain = domain;
          const rerender = () => {
            if (diff) {
              body.innerHTML = renderBomDrawerHtml(diff);
              bindBomSortHeaders(body);
            }
          };
          if (tblCtrl && typeof tblCtrl.preserveFocus === 'function') {
            tblCtrl.preserveFocus(body, '[data-bom-domain="' + domain + '"]', rerender);
          } else {
            rerender();
          }
        } else if (el.hasAttribute('data-bom-kind')) {
          clearTimeout(revUi.bomSearchTimer);
          const kind = el.getAttribute('data-bom-kind') || 'all';
          revUi.bomKind = kind;
          const rerender = () => {
            if (diff) {
              body.innerHTML = renderBomDrawerHtml(diff);
              bindBomSortHeaders(body);
            }
          };
          if (tblCtrl && typeof tblCtrl.preserveFocus === 'function') {
            tblCtrl.preserveFocus(body, '[data-bom-kind="' + kind + '"]', rerender);
          } else {
            rerender();
          }
        } else if (el.id === 'wsRevExportBomCsv') {
          exportBomNetlistCsv({ all: false });
        } else if (el.id === 'wsRevExportBomCsvAll') {
          exportBomNetlistCsv({ all: true });
        } else if (el.hasAttribute('data-open-physics')) {
          ev.stopPropagation();
          const attr = diff?.physics_attribution?.[Number(el.getAttribute('data-open-physics'))];
          if (attr) navigateToPhysicsAttribution(attr);
        } else if (el.hasAttribute('data-cause-ecn')) {
          ev.stopPropagation();
          selectEcnById(el.getAttribute('data-cause-ecn'), true);
        } else if (el.hasAttribute('data-ecn-id')) {
          selectEcnById(el.getAttribute('data-ecn-id'), true);
        } else resolveDeepSelect(el.getAttribute('data-bom-ref'));
      });
    }

    function bindCanvasInteraction(panel) {
      revUi.disposeCanvasInteraction?.();
      revUi.disposeCanvasInteraction = null;
      revUi.invalidateRects = null;
      const cv = panel.querySelector('#wsRevCanvas');
      const stage = panel.querySelector('#wsRevStage');
      const hud = panel.querySelector('#wsRevHud');
      const coordEl = panel.querySelector('#wsRevCoord');
      const swipeHandle = panel.querySelector('#wsRevSwipeHandle');
      revUi.stageObserver?.disconnect();
      if (!cv || !stage) return;

      const cvA = panel.querySelector('#wsRevCanvasA');
      const cvB = panel.querySelector('#wsRevCanvasB');
      if (typeof EDS !== 'undefined' && EDS && typeof EDS.attachCanvasSemantics === 'function') {
        EDS.attachCanvasSemantics(cv, { label: 'PCB 设计差异对比画布', focusable: true });
        if (cvA) EDS.attachCanvasSemantics(cvA, { label: '基准版本 A 对比画布', focusable: true });
        if (cvB) EDS.attachCanvasSemantics(cvB, { label: '目标版本 B 对比画布', focusable: true });
      }
      const boundCanvases = [cv, cvA, cvB].filter(Boolean);
      let cachedStageRect = null;
      const cachedCanvasRects = new WeakMap();
      const cancelPendingMoves = [];

      const invalidateRects = () => {
        cachedStageRect = null;
        for (let i = 0; i < boundCanvases.length; i++) {
          cachedCanvasRects.delete(boundCanvases[i]);
        }
      };
      const getStageRect = () => {
        if (!cachedStageRect) cachedStageRect = stage.getBoundingClientRect();
        return cachedStageRect;
      };
      const getCanvasRect = (targetCv) => {
        let r = cachedCanvasRects.get(targetCv);
        if (!r) {
          r = targetCv.getBoundingClientRect();
          cachedCanvasRects.set(targetCv, r);
        }
        return r;
      };

      revUi.invalidateRects = invalidateRects;
      if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
        window.addEventListener('resize', invalidateRects, { passive: true });
        window.addEventListener('scroll', invalidateRects, { passive: true, capture: true });
      }
      revUi.disposeCanvasInteraction = () => {
        if (revUi.swipeSlider && typeof revUi.swipeSlider.destroy === 'function') {
          revUi.swipeSlider.destroy();
        }
        revUi.swipeSlider = null;
        for (let i = 0; i < cancelPendingMoves.length; i++) {
          cancelPendingMoves[i]();
        }
        invalidateRects();
        if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
          window.removeEventListener('resize', invalidateRects);
          window.removeEventListener('scroll', invalidateRects, true);
        }
      };

      // Opening the inspector or the comparison settings resizes the drawing
      // without resizing the window. Keep the pixel grid and hit testing aligned.
      if (typeof ResizeObserver !== 'undefined') {
        revUi.stageObserver = new ResizeObserver(() => {
          invalidateRects();
          invalidateOffscreenCaches(false);
          scheduleDraw();
        });
        revUi.stageObserver.observe(stage);
      }

      const reviewControls = () => (
        typeof getCanvasControls === 'function'
          ? getCanvasControls()
          : { leftDrag: 'pan', middleDrag: 'pan', middleClick: 'fit_view', rightDrag: 'pan', rightClick: 'clear_selection', sideBackClick: 'view_back', sideForwardClick: 'view_forward' }
      );
      const revHistory = [];
      let revHistIdx = -1;
      const pushRevHist = () => {
        const c = state.vcs && state.vcs.diffCam;
        if (!c || !Number.isFinite(c.scale)) return;
        const snap = { ox: c.ox, oy: c.oy, scale: c.scale };
        const cur = revHistory[revHistIdx];
        if (cur && Math.abs(cur.ox - snap.ox) < 0.5 && Math.abs(cur.oy - snap.oy) < 0.5 && Math.abs(cur.scale - snap.scale) / Math.max(cur.scale, 1e-6) < 0.01) return;
        if (revHistIdx < revHistory.length - 1) revHistory.splice(revHistIdx + 1);
        revHistory.push(snap);
        if (revHistory.length > 32) revHistory.shift();
        revHistIdx = revHistory.length - 1;
      };
      const navRevHist = (delta) => {
        const next = revHistIdx + (delta < 0 ? -1 : 1);
        if (next < 0 || next >= revHistory.length) return;
        revHistIdx = next;
        const snap = revHistory[next];
        resolveDeps().AppStore.patchVcs({
          diffTargetCam: null,
          diffCam: Object.assign({}, state.vcs.diffCam, { ox: snap.ox, oy: snap.oy, scale: snap.scale }),
        }, { silent: true });
        scheduleDraw();
      };
      const runRevAuxAction = (action) => {
        if (!action || action === 'none') return;
        if (action === 'fit_view') {
          pushRevHist();
          resolveDeps().AppStore.patchVcs({ diffFocusBox: null }, { silent: true });
          fitBbox(state.vcs.diffBoardBbox, true);
          scheduleDraw();
          pushRevHist();
        } else if (action === 'view_back') {
          navRevHist(-1);
        } else if (action === 'view_forward') {
          navRevHist(1);
        } else if (action === 'clear_selection') {
          resolveDeps().AppStore.clearSelection?.('review');
          scheduleDraw();
        }
      };

      let revActiveBtn = -1;
      const bindSingleCanvas = (targetCv) => {
        let lastHudKey = null;
        let lastHudItem = null;
        let moveFrame = 0;
        let pendingMove = null;
        const cancelPendingMove = () => {
          if (moveFrame) {
            cancelAnimationFrame(moveFrame);
            moveFrame = 0;
          }
          pendingMove = null;
        };
        cancelPendingMoves.push(cancelPendingMove);

        const processMouseMove = (ev) => {
          const diff = vcsCurrentDiff();
          if (!diff) return;
          const rect = getCanvasRect(targetCv);
          const stageRect = getStageRect();
          const sx = ev.clientX - rect.left;
          const sy = ev.clientY - rect.top;
          if (revUi.dragging) {
            const dx = ev.clientX - revUi.dragStart.x;
            const dy = ev.clientY - revUi.dragStart.y;
            if (Math.abs(dx) > 3 || Math.abs(dy) > 3) revUi.dragMoved = true;
            revUi.panInteracting = true;
            resolveDeps().AppStore.patchVcs({
              diffCam: Object.assign({}, state.vcs.diffCam, {
                ox: revUi.dragStart.ox + dx,
                oy: revUi.dragStart.oy - dy,
              }),
            }, { silent: true });
            scheduleDraw();
          }
          const [wx, wy] = screenToWorld(sx, sy, rect.height);
          resolveDeps().AppStore.patchVcs({ diffCursorWorld: [wx, wy] }, { silent: true });
          if (coordEl) coordEl.textContent = 'X ' + wx.toFixed(2) + ' mm  Y ' + wy.toFixed(2) + ' mm';

          const ruler = ensureRulerState();
          if (ruler.active) {
            ruler.snapPoint = findSnapPoint(diff, wx, wy);
            updateRulerStatus();
            scheduleDraw();
          } else if ((state.vcs.diffMode || 'overlay') === 'side-by-side') {
            scheduleDraw();
          }

          if (hud) {
            const hit = (!revUi.dragging && !ruler.active) ? hitTestCanvas(wx, wy) : null;
            if (hit) {
              const hitKey = hit.kind === 'pin'
                ? ('pin:' + (hit.item.pin_id || hit.index))
                : hit.kind === 'ecn'
                  ? ('ecn:' + hit.item.id)
                  : ('comp:' + hit.item.refdes);
              if (hitKey !== lastHudKey || hit.item !== lastHudItem) {
                lastHudKey = hitKey;
                lastHudItem = hit.item;
                if (hit.kind === 'pin') {
                  hud.innerHTML = '<strong>#' + escapeHtml(String(hit.index)) + ' · ' + escapeHtml(hit.item.author || 'reviewer') + '</strong>' +
                    '<div class="ws-rev-hud-sub">' + escapeHtml(hit.item.body || '') + '</div>';
                } else if (hit.kind === 'ecn') {
                  hud.innerHTML = '<strong>' + escapeHtml(hit.item.id + ' · ' + hit.item.title) + '</strong>' +
                    '<div class="ws-rev-hud-sub">' + escapeHtml(hit.item.detail) + '</div>';
                } else {
                  hud.innerHTML = '<strong>' + escapeHtml(hit.item.refdes + ' (' + (hit.item.value || '—') + ')') + '</strong>' +
                    '<div class="ws-rev-hud-sub">' + escapeHtml(hit.item.layer || '') + '</div>';
                }
              }
              const stageX = ev.clientX - stageRect.left;
              const stageY = ev.clientY - stageRect.top;
              hud.style.left = Math.min(Math.max(8, stageRect.width - 268), stageX + 12) + 'px';
              hud.style.top = Math.max(8, stageY - 8) + 'px';
              hud.classList.add('show');
            } else {
              lastHudKey = null;
              lastHudItem = null;
              hud.classList.remove('show');
            }
          }
        };

        targetCv.addEventListener('mouseenter', invalidateRects);
        targetCv.addEventListener('mousedown', (ev) => {
          if (!state.vcs.diffData) return;
          if (ev.button === 1 || ev.button === 3 || ev.button === 4) ev.preventDefault();
          const ctrl = reviewControls();
          revActiveBtn = ev.button;
          revUi.dragMoved = false;
          const isPanBtn = (ev.button === 0 && ctrl.leftDrag === 'pan')
            || (ev.button === 1 && ctrl.middleDrag === 'pan')
            || (ev.button === 2 && ctrl.rightDrag === 'pan');
          if (!isPanBtn) return;
          pushRevHist();
          revUi.dragging = true;
          resolveDeps().AppStore.patchVcs({ diffTargetCam: null }, { silent: true });
          stage.classList.add('dragging');
          revUi.dragStart = {
            x: ev.clientX,
            y: ev.clientY,
            ox: state.vcs.diffCam.ox,
            oy: state.vcs.diffCam.oy,
          };
        });
        targetCv.addEventListener('mouseup', (ev) => {
          if (ev.button === 3 || ev.button === 4) ev.preventDefault();
          if (revUi.dragging && pendingMove) {
            const next = pendingMove;
            cancelPendingMove();
            processMouseMove(next);
          }
          const btn = revActiveBtn;
          revActiveBtn = -1;
          if (revUi.dragMoved) {
            pushRevHist();
            return;
          }
          if (btn >= 1 && ev.button === btn) {
            const ctrl = reviewControls();
            const act = btn === 1 ? ctrl.middleClick
              : btn === 2 ? ctrl.rightClick
              : btn === 3 ? ctrl.sideBackClick
              : btn === 4 ? ctrl.sideForwardClick : 'none';
            runRevAuxAction(act);
          }
        });
        targetCv.addEventListener('auxclick', (ev) => {
          if (ev.button === 1 || ev.button === 3 || ev.button === 4) ev.preventDefault();
        });
        targetCv.addEventListener('contextmenu', (ev) => {
          const ctrl = reviewControls();
          if (ctrl.rightDrag !== 'none' || ctrl.rightClick !== 'none') ev.preventDefault();
        });

        targetCv.addEventListener('mousemove', (ev) => {
          if (!vcsCurrentDiff()) return;
          pendingMove = { clientX: ev.clientX, clientY: ev.clientY };
          if (!moveFrame) {
            moveFrame = requestAnimationFrame(() => {
              moveFrame = 0;
              const next = pendingMove;
              pendingMove = null;
              if (next) processMouseMove(next);
            });
          }
        });

        targetCv.addEventListener('mouseleave', () => {
          cancelPendingMove();
          lastHudKey = null;
          lastHudItem = null;
          resolveDeps().AppStore.patchVcs({ diffCursorWorld: null }, { silent: true });
          if (hud) hud.classList.remove('show');
          const ruler = ensureRulerState();
          if (ruler.active) {
            ruler.snapPoint = null;
            updateRulerStatus();
          }
          if ((state.vcs.diffMode || 'overlay') === 'side-by-side' || ruler.active) {
            scheduleDraw();
          }
        });

        targetCv.addEventListener('click', (ev) => {
          const diff = vcsCurrentDiff();
          if (revUi.dragMoved || !diff) return;
          const rect = targetCv.getBoundingClientRect();
          const sx = ev.clientX - rect.left;
          const sy = ev.clientY - rect.top;
          const [wx, wy] = screenToWorld(sx, sy, rect.height);
          const ruler = ensureRulerState();
          if (ruler.active) {
            const snapped = findSnapPoint(diff, wx, wy);
            const pt = snapped || { x: wx, y: wy };
            if (!ruler.p1 || (ruler.p1 && ruler.p2)) {
              ruler.p1 = pt;
              ruler.p2 = null;
            } else {
              ruler.p2 = pt;
            }
            updateRulerStatus();
            scheduleDraw();
            return;
          }
          const hit = hitTestCanvas(wx, wy);
          if (hit && hit.kind === 'pin') {
            selectPinById(hit.item.pin_id, false);
            return;
          }
          if (revUi.pinMode) {
            revUi.pendingPin = {
              x_mm: Number(wx.toFixed(4)),
              y_mm: Number(wy.toFixed(4)),
              ecn_id: (hit && hit.kind === 'ecn') ? hit.item.id : (revUi.selectedEcnId || null),
              refdes: (hit && hit.kind === 'comp') ? hit.item.refdes : ((hit && hit.kind === 'ecn') ? (hit.item.refdes || null) : null),
              layer: (hit && hit.item && hit.item.layer) ? hit.item.layer : null,
            };
            const comp = panel.querySelector('#wsRevPinComposer');
            const coordLbl = panel.querySelector('#wsRevPinCoord');
            const pinInp = panel.querySelector('#wsRevPinInput');
            if (comp) {
              const stageRect = stage.getBoundingClientRect();
              const stageX = ev.clientX - stageRect.left;
              const stageY = ev.clientY - stageRect.top;
              comp.style.left = Math.max(8, Math.min(stageRect.width - 264, stageX + 10)) + 'px';
              comp.style.top = Math.max(8, Math.min(stageRect.height - 148, stageY + 10)) + 'px';
              if (coordLbl) coordLbl.textContent = 'X ' + wx.toFixed(2) + ', Y ' + wy.toFixed(2) + ' mm';
              if (pinInp) pinInp.value = '';
              comp.classList.add('show');
              if (pinInp) pinInp.focus();
            }
            return;
          }
          if (hit && hit.kind === 'ecn') {
            selectEcnById(hit.item.id, false);
          } else if (hit && hit.kind === 'comp') {
            resolveDeepSelect(hit.item.refdes);
          }
        });

        targetCv.addEventListener('wheel', (ev) => {
          if (!state.vcs.diffData) return;
          ev.preventDefault();
          resolveDeps().AppStore.patchVcs({ diffTargetCam: null }, { silent: true });
          revUi.wheelInteracting = true;
          clearWheelSettleTimer();
          revUi.wheelSettleTimer = setTimeout(() => {
            revUi.wheelSettleTimer = null;
            revUi.wheelInteracting = false;
            if (Router.current() === 'review' && !revUi.panInteracting && !state.vcs.diffTargetCam) {
              scheduleDraw();
            }
          }, WHEEL_SETTLE_MS);
          const rect = targetCv.getBoundingClientRect();
          const sx = ev.clientX - rect.left;
          const sy = ev.clientY - rect.top;
          const [wx, wy] = screenToWorld(sx, sy, rect.height);
          const factor = ev.deltaY < 0 ? 1.16 : 1 / 1.16;
          const nextScale = Math.max(0.4, Math.min(240, state.vcs.diffCam.scale * factor));
          resolveDeps().AppStore.patchVcs({
            diffTargetCam: null,
            diffCam: Object.assign({}, state.vcs.diffCam, {
              scale: nextScale,
              ox: sx - wx * nextScale,
              oy: (rect.height - sy) - wy * nextScale,
            }),
          }, { silent: true });
          if (coordEl) coordEl.textContent = 'X ' + wx.toFixed(2) + ' mm  Y ' + wy.toFixed(2) + ' mm';
          scheduleDraw();
        }, { passive: false });

        targetCv.addEventListener('keydown', (ev) => {
          if (!state.vcs.diffData) return;
          if (ev.defaultPrevented || ev.isComposing || ev.ctrlKey || ev.metaKey || ev.altKey) return;
          const shortcutsApi = (typeof EDS !== 'undefined' && EDS && EDS.Shortcuts)
            || (typeof globalThis !== 'undefined' && globalThis.__EDS_SHORTCUTS__)
            || null;
          if (shortcutsApi && typeof shortcutsApi.isEditableTarget === 'function') {
            if (shortcutsApi.isEditableTarget(ev.target)) return;
          }
          if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight' || ev.key === 'ArrowUp' || ev.key === 'ArrowDown') {
            ev.preventDefault();
            const panStep = ev.shiftKey ? 120 : 40;
            const dx = ev.key === 'ArrowLeft' ? panStep : (ev.key === 'ArrowRight' ? -panStep : 0);
            const dy = ev.key === 'ArrowUp' ? -panStep : (ev.key === 'ArrowDown' ? panStep : 0);
            pushRevHist();
            resolveDeps().AppStore.patchVcs({
              diffTargetCam: null,
              diffCam: Object.assign({}, state.vcs.diffCam, {
                ox: (state.vcs.diffCam.ox || 0) + dx,
                oy: (state.vcs.diffCam.oy || 0) + dy,
              }),
            });
            pushRevHist();
            scheduleDraw();
            return;
          }
          if (ev.key === '+' || ev.key === '=' || ev.code === 'NumpadAdd' || ev.key === '-' || ev.code === 'NumpadSubtract') {
            ev.preventDefault();
            const zoomIn = ev.key === '+' || ev.key === '=' || ev.code === 'NumpadAdd';
            const rect = targetCv.getBoundingClientRect();
            const cw = rect.width || targetCv.clientWidth || targetCv.width || 400;
            const ch = rect.height || targetCv.clientHeight || targetCv.height || 300;
            const sx = cw * 0.5;
            const sy = ch * 0.5;
            const [wx, wy] = screenToWorld(sx, sy, ch);
            const factor = zoomIn ? 1.25 : 1 / 1.25;
            const nextScale = Math.max(0.4, Math.min(240, (state.vcs.diffCam.scale || 1) * factor));
            pushRevHist();
            resolveDeps().AppStore.patchVcs({
              diffTargetCam: null,
              diffCam: Object.assign({}, state.vcs.diffCam, {
                scale: nextScale,
                ox: sx - wx * nextScale,
                oy: (ch - sy) - wy * nextScale,
              }),
            });
            pushRevHist();
            scheduleDraw();
            return;
          }
          if (ev.key === '0' || ev.code === 'Digit0' || ev.code === 'Numpad0') {
            ev.preventDefault();
            pushRevHist();
            resolveDeps().AppStore.patchVcs({ diffFocusBox: null }, { silent: true });
            fitBbox(state.vcs.diffBoardBbox, true);
            pushRevHist();
            scheduleDraw();
          }
        });
      };

      boundCanvases.forEach(bindSingleCanvas);

      if (swipeHandle) {
        if (typeof EDS !== 'undefined' && EDS && typeof EDS.attachSwipeSlider === 'function') {
          revUi.swipeSlider = EDS.attachSwipeSlider(swipeHandle, {
            trackEl: stage,
            min: 5,
            max: 95,
            defaultValue: 50,
            value: Math.round(Math.max(5, Math.min(95, (state.vcs.swipeFrac || 0.5) * 100))),
            label: '对比分割线位置',
            stepLeftBtn: panel.querySelector('#wsRevSwipeLeft'),
            centerBtn: panel.querySelector('#wsRevSwipeCenter'),
            stepRightBtn: panel.querySelector('#wsRevSwipeRight'),
            onChange: (_pct, frac) => {
              resolveDeps().AppStore.patchVcs({ swipeFrac: frac }, { silent: true });
              scheduleDraw();
            },
          });
        }
      }
    }

    // Global mouseup/mousemove & theme/vcs bus hooks (registered once)
    if (typeof window !== 'undefined') {
      window.addEventListener('mouseup', () => {
        const wasPanInteracting = revUi.panInteracting;
        revUi.dragging = false;
        revUi.panInteracting = false;
        revUi.swipeDragging = false;
        const stage = revUi.panel && revUi.panel.querySelector('#wsRevStage');
        if (stage) stage.classList.remove('dragging');
        if (wasPanInteracting && !revUi.wheelInteracting && !state.vcs.diffTargetCam && Router.current() === 'review') {
          scheduleDraw();
        }
      });
      window.addEventListener('mousemove', (ev) => {
        if (!revUi.swipeDragging || !revUi.panel) return;
        const stage = revUi.panel.querySelector('#wsRevStage');
        if (!stage) return;
        const rect = stage.getBoundingClientRect();
        resolveDeps().AppStore.patchVcs({
          swipeFrac: Math.max(0.05, Math.min(0.95, (ev.clientX - rect.left) / Math.max(rect.width, 1))),
        }, { silent: true });
        scheduleDraw();
      });
    }

    // Review-scoped keyboard shortcuts (ECN step, ruler, Escape clear ruler/isolation)
    if (typeof document !== 'undefined') {
      document.addEventListener('keydown', (ev) => {
      if (Router.current() !== 'review') return;
      if (ev.defaultPrevented || ev.isComposing) return;
      const shortcutsApi = (typeof EDS !== 'undefined' && EDS && EDS.Shortcuts)
        || (typeof globalThis !== 'undefined' && globalThis.__EDS_SHORTCUTS__)
        || null;
      if (shortcutsApi && typeof shortcutsApi.isEditableTarget === 'function') {
        if (shortcutsApi.isEditableTarget(ev.target)) return;
      } else if ((ev.target instanceof HTMLElement && ev.target.isContentEditable) ||
          (ev.target instanceof Element && ev.target.closest('input, textarea, select, [role="textbox"]'))) {
        return;
      }
      if (ev.key === 'Escape' && !ev.altKey && !ev.ctrlKey && !ev.metaKey) {
        const confirmBd = $('edsConfirmBackdrop');
        const connectBd = $('edsConnectBackdrop');
        const settingsBd = $('edsSettingsBackdrop');
        if ((confirmBd && confirmBd.classList.contains('open')) ||
            (connectBd && connectBd.classList.contains('open')) ||
            (settingsBd && settingsBd.classList.contains('open'))) {
          return;
        }
        try {
          if (document.querySelector(':popover-open')) return;
        } catch (_e) {
          // Ignore environments without :popover-open selector support
        }
        const ruler = ensureRulerState();
        if (ruler.active || ruler.p1 || ruler.p2) {
          ev.preventDefault();
          toggleRulerMode(false);
          return;
        }
        const iso = ensureIsolationState();
        if (iso.active) {
          ev.preventDefault();
          iso.active = false;
          iso.source = 'none';
          updateIsolationUi();
          invalidateOffscreenCaches(false);
          scheduleDraw();
        }
        return;
      }
      const cc = typeof getCanvasControls === 'function'
        ? getCanvasControls()
        : {
            singleCharShortcutsEnabled: true,
            reviewPrevEcnKey: '[',
            reviewNextEcnKey: ']',
            reviewRulerKey: 'm',
          };
      const matchOpts = { singleCharEnabled: cc.singleCharShortcutsEnabled !== false };
      if (shortcutsApi && typeof shortcutsApi.matchesEvent === 'function') {
        if (shortcutsApi.matchesEvent(ev, cc.reviewPrevEcnKey, matchOpts)) {
          ev.preventDefault();
          stepEcn(-1);
        } else if (shortcutsApi.matchesEvent(ev, cc.reviewNextEcnKey, matchOpts)) {
          ev.preventDefault();
          stepEcn(1);
        } else if (shortcutsApi.matchesEvent(ev, cc.reviewRulerKey, matchOpts)) {
          ev.preventDefault();
          toggleRulerMode();
        }
        return;
      }
      if (ev.altKey || ev.ctrlKey || ev.metaKey || cc.singleCharShortcutsEnabled === false) return;
      if (cc.reviewPrevEcnKey && ev.key === cc.reviewPrevEcnKey) {
        ev.preventDefault();
        stepEcn(-1);
      } else if (cc.reviewNextEcnKey && ev.key === cc.reviewNextEcnKey) {
        ev.preventDefault();
        stepEcn(1);
      } else if (cc.reviewRulerKey && String(ev.key || '').toLowerCase() === String(cc.reviewRulerKey).toLowerCase()) {
        ev.preventDefault();
        toggleRulerMode();
      }
      });
    }

    Bus.on('theme', () => {
      revUi.tokens = readReviewTokens();
      revUi.themeRev += 1;
      invalidateOffscreenCaches(false);
      if (Router.current() === 'review') scheduleDraw();
    });

    Bus.on('vcs:updated', (ev) => {
      const reason = ev && ev.reason;
      const invalidated = ev?.diffChanged || reason === 'diff-invalidated';
      if (invalidated || reason === 'diff-end' || reason === 'diff-start') {
        invalidateOffscreenCaches(!vcsCurrentDiff());
      }
      if (Router.current() !== 'review') return;
      if (invalidated) {
        revUi.selectedEcnId = null;
        revUi.selectedPinId = null;
        revUi.editingPinId = null;
        revUi.editingChecklistId = null;
      } else if (reason === 'review-updated' && revUi.selectedPinId) {
        const pins = currentReviewData().pins || [];
        if (!pins.some((p) => p.pin_id === revUi.selectedPinId)) {
          const prevPinId = revUi.selectedPinId;
          revUi.selectedPinId = null;
          const sel = AppStore.selection;
          if (sel && sel.kind === 'pin' && sel.id === prevPinId) {
            AppStore.clearSelection('review');
          }
        }
      }
      if (invalidated || reason === 'refresh-end' || reason === 'diff-end' ||
          reason === 'diff-start' || reason === 'review-updated' || reason === 'diff-cancelled') {
        if (reason === 'diff-end' || reason === 'diff-cancelled') stopDiffProgressTick();
        Router.refreshActive();
      } else {
        Router.updateToolbar();
        Router.updateBadges();
      }
    });

    if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
      EpConfigBus.registerHandler('review', ['design_rules', 'layout_limits', 'power_intent', 'vcs_diff'], () => {
        if (state.vcs.diffData && !state.vcs.diffBusy) {
          runReviewDiff();
        }
      });
    }

    Router.register('review', {
      title: '设计审查',
      getSubtitle(ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return '离线演示模式（只读）';
        if (!ctx.project.connected) return '连接工程后进行 2D 几何 Diff 与物理归因审查';
        const diff = vcsCurrentDiff();
        if (diff) {
          const sum = diff.summary || {};
          return 'A ' + shortRef(state.vcs.diffBaseRef) + ' → B ' + shortRef(state.vcs.diffHeadRef) +
            ' · ' + (sum.total_changes || 0) + ' 项变更';
        }
        return '查看 PCB 设计变更';
      },
      getPrimaryAction(ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return null;
        if (!ctx.project.connected) {
          return {
            label: '选择对比基线',
            title: '请先连接工程并选择对比基线',
            onClick: () => EDS.openConnectWizard(),
          };
        }
        if (state.vcs.diffBusy) {
          return { label: '运行对比', busy: true };
        }
        if (!state.vcs.headCommit && !state.vcs.commits?.length && !state.vcs.statusBusy) {
          return { label: '前往版本管理', onClick: () => Router.navigate('versions') };
        }
        if (!state.vcs.diffBaseRef || !state.vcs.diffHeadRef) {
          return {
            label: '选择对比基线',
            title: '在上方下拉框中选择基线 A 与目标版本 B',
            onClick: () => {
              const sel = revUi.panel && revUi.panel.querySelector('#wsRevBaseSel');
              if (sel) sel.focus();
            },
          };
        }
        if (!isDiffCurrent()) {
          return {
            label: '运行对比',
            title: '运行 2D 几何、BOM、网表与物理归因对比',
            onClick: () => runReviewDiff(),
          };
        }
        return {
          label: '导出 ECN',
          title: '导出 ECN 变更表 CSV',
          onClick: () => exportEcnCsv(),
        };
      },
      renderSecondaryActions(slot, ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return;
        if (!ctx.project.connected) return;
        if (isDiffCurrent() && !state.vcs.diffBusy) {
          const btnRerun = document.createElement('button');
          btnRerun.type = 'button';
          btnRerun.className = 'btn btn-xs';
          btnRerun.textContent = '重新对比';
          btnRerun.disabled = Boolean(state.vcs.diffBusy);
          btnRerun.addEventListener('click', () => runReviewDiff());
          slot.appendChild(btnRerun);

          const btnHtml = document.createElement('button');
          btnHtml.type = 'button';
          btnHtml.className = 'btn btn-xs';
          btnHtml.textContent = state.vcs.diffExportBusy ? '导出中…' : '导出离线报告';
          btnHtml.disabled = Boolean(state.vcs.diffExportBusy);
          btnHtml.addEventListener('click', () => vcsExportVisualDiffHtml());
          slot.appendChild(btnHtml);
        } else {
          const btnRef = document.createElement('button');
          btnRef.type = 'button';
          btnRef.className = 'btn btn-xs';
          btnRef.textContent = '刷新版本';
          btnRef.disabled = Boolean(state.vcs.statusBusy);
          btnRef.addEventListener('click', () => vcsRefreshAll());
          slot.appendChild(btnRef);
        }
      },
      getBadge() {
        const diff = vcsCurrentDiff();
        if (!diff) return null;
        const sum = diff.summary || {};
        const rc = sum.risk_counts || {};
        if ((rc.critical || 0) > 0) return { text: String(rc.critical), level: 'fail' };
        if ((sum.total_changes || 0) > 0) {
          return { text: String(sum.total_changes), level: (rc.high || 0) > 0 ? 'warn' : 'info' };
        }
        return { text: '✓', level: 'pass', symbolic: true, ariaLabel: '通过' };
      },
      render: renderReviewWorkspace,
      renderInspector: renderReviewInspector,
      bindInspector: bindReviewInspector,
      unmount() {
        stopBlinkLoop();
        revUi.disposeBlinkEnvListeners?.();
        revUi.disposeBlinkEnvListeners = null;
        stopDiffProgressTick();
        clearWheelSettleTimer();
        revUi.dragging = false;
        revUi.panInteracting = false;
        revUi.wheelInteracting = false;
        revUi.swipeDragging = false;
        revUi.inspectorFingerprint = null;
        revUi.disposeCanvasInteraction?.();
        revUi.disposeCanvasInteraction = null;
        revUi.invalidateRects = null;
        revUi.drawerSplitter?.destroy?.();
        revUi.drawerSplitter = null;
        revUi.stageObserver?.disconnect();
        if (revUi.rafId != null) {
          cancelAnimationFrame(revUi.rafId);
          revUi.rafId = null;
        }
        invalidateOffscreenCaches(true);
      },
    });

    return {
      resolveDeps,
      resetDeps,
      ensureFiltersState,
      ensureIsolationState,
      ensureRulerState,
      focusBbox,
    };
  })();
