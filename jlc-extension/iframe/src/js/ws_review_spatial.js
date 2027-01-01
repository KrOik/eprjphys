  // ===== Review Spatial Index, Geometry Bounds & Offscreen Tile Cache =====
  const WsReviewSpatial = (() => {
    function create(rt) {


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
      return Boolean(rt.revUi.panInteracting || rt.revUi.wheelInteracting || state.vcs.diffTargetCam);
    }


    function clearWheelSettleTimer() {
      if (rt.revUi.wheelSettleTimer != null) {
        clearTimeout(rt.revUi.wheelSettleTimer);
        rt.revUi.wheelSettleTimer = null;
      }
    }


    function invalidateOffscreenCaches(releaseBacking) {
      rt.revUi.cacheRev = (rt.revUi.cacheRev || 0) + 1;
      const slots = ['base', 'head', 'overlay'];
      for (let i = 0; i < slots.length; i++) {
        const entry = rt.revUi.cache[slots[i]];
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
      const iso = rt.ensureIsolationState();
      const isoActive = iso.active ? 1 : 0;
      const isoSource = iso.source || 'none';
      let isoTargetKey = '';
      if (iso.active) {
        if (isoSource === 'search') {
          isoTargetKey = rt.revUi.ecnQuery.trim().toLowerCase();
        } else if (isoSource === 'ecn') {
          const target = rt.getActiveIsolationTarget(diff || vcsCurrentDiff());
          const resolvedKey = target ? ((target.net || '') + ':' + (target.refdes || '')) : '';
          isoTargetKey = (rt.revUi.selectedEcnId || '') + ':' + resolvedKey;
        }
      }
      const isoSig = isoActive + ':' + isoSource + ':' + isoTargetKey;
      const f = rt.ensureFiltersState();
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
      return slot + '|' + dpr + '|' + (rt.revUi.cacheRev || 0) + '|'
        + isoSig + '|' + layerSig + '|' + kindSig + '|'
        + (state.vcs.diffOnly ? 1 : 0) + '|'
        + (rt.revUi.showLabels ? 1 : 0) + '|' + rt.revUi.themeRev;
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
      const [wx0, wy1] = rt.screenToWorld(0, 0, h);
      const [wx1, wy0] = rt.screenToWorld(w, h, h);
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

      return {
        EMPTY_DASH,
        GESTURE_PADDING,
        NO_PADDING,
        REPROJECT_MIN_RATIO,
        REPROJECT_MAX_RATIO,
        WHEEL_SETTLE_MS,
        MAX_OFFSCREEN_DIM,
        MAX_OFFSCREEN_PIXELS,
        geomBoundsCache,
        diffOverlayBoundsCache,
        diffSpatialCache,
        computeDiffSpatialBbox,
        spatialPointBounds,
        spatialBboxBounds,
        buildIndexSpatialGrid,
        ensureDiffSpatial,
        isGestureActive,
        clearWheelSettleTimer,
        invalidateOffscreenCaches,
        buildStaticCacheKey,
        buildExactCacheKey,
        getBoardBbox,
        computeGesturePadding,
        computeReprojectRect,
        ensureOffscreenCanvas,
        computePolyBoundsFlat,
        computePadBoundsFlat,
        computeViaBoundsFlat,
        computeCompBoundsFlat,
        ensureGeomBounds,
        ensureDiffOverlayBounds,
        getVisibleWorldBounds,
        ATTR_METRIC_MAP,
      };
    }

    return { create };
  })();
