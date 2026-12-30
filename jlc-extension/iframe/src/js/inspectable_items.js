  // ===== Unified Inspectable Item Attribute-Class System & Interaction Controller =====
  // Every inspectable list/panel/suggestion item across Physics, Impedance/SI, Patches,
  // Stitch Planning, Signoff, and Canvas hitboxes declares pure data attributes via
  // InspectableItems.register() while sharing ONE interaction & canvas/EDA locate pipeline.

  class InspectableItem {
    constructor(attrs) {
      const a = attrs || {};
      this.id = a.id != null ? String(a.id) : null;
      this.kind = String(a.kind || 'item');
      this.workspace = String(a.workspace || 'physics');
      this.tab = a.tab != null ? String(a.tab) : null;
      this.raw = a.raw && typeof a.raw === 'object' ? a.raw : {};
      this.label = String(a.label || a.net || '目标位置');
      this.severity = a.severity || 'warn';
      this.category = String(a.category || this.kind);
      this.net = a.net != null ? String(a.net) : '';
      this.signalNet = a.signalNet != null && String(a.signalNet).trim() ? String(a.signalNet).trim() : null;
      this.netList = Array.isArray(a.netList) && a.netList.length ? a.netList.map(String) : null;
      this.layer = a.layer != null && String(a.layer).trim() ? String(a.layer).trim() : null;
      this.xMm = a.xMm != null && Number.isFinite(Number(a.xMm)) ? Number(a.xMm) : null;
      this.yMm = a.yMm != null && Number.isFinite(Number(a.yMm)) ? Number(a.yMm) : null;
      this.xMil = a.xMil != null && Number.isFinite(Number(a.xMil)) ? Number(a.xMil) : null;
      this.yMil = a.yMil != null && Number.isFinite(Number(a.yMil)) ? Number(a.yMil) : null;
      this.startMm = Array.isArray(a.startMm) && a.startMm.length >= 2 ? a.startMm.slice(0, 2) : null;
      this.endMm = Array.isArray(a.endMm) && a.endMm.length >= 2 ? a.endMm.slice(0, 2) : null;
      this.startMil = Array.isArray(a.startMil) && a.startMil.length >= 2 ? a.startMil.slice(0, 2) : null;
      this.endMil = Array.isArray(a.endMil) && a.endMil.length >= 2 ? a.endMil.slice(0, 2) : null;
      this.lengthMm = a.lengthMm != null && Number.isFinite(Number(a.lengthMm)) ? Number(a.lengthMm) : null;
      this.bboxMm = Array.isArray(a.bboxMm) && a.bboxMm.length === 4 ? a.bboxMm.slice() : null;
      this.zoomBoxMil = Array.isArray(a.zoomBoxMil) && a.zoomBoxMil.length === 4 ? a.zoomBoxMil.slice() : null;
      this.focusSpanMm = Number.isFinite(Number(a.focusSpanMm)) ? Number(a.focusSpanMm) : 12.0;
      const defaultZoomHalf = typeof ZOOM_HALF_MIL === 'number' ? ZOOM_HALF_MIL : 120;
      this.zoomHalfMil = Number.isFinite(Number(a.zoomHalfMil)) ? Number(a.zoomHalfMil) : defaultZoomHalf;
      this.refdes = a.refdes != null && String(a.refdes).trim() ? String(a.refdes).trim() : null;
      this.refdesList = Array.isArray(a.refdesList) ? a.refdesList.filter(Boolean).map(String) : [];
      if (this.refdes && !this.refdesList.includes(this.refdes)) {
        this.refdesList.unshift(this.refdes);
      }
      this.hasInternalCanvas = a.hasInternalCanvas !== false;
      this.selectInStore = a.selectInStore !== false;
      this.selectionKind = String(a.selectionKind || this.kind);
      this.overlayHint = a.overlayHint && typeof a.overlayHint === 'object' ? a.overlayHint : null;
      this.actionHooks = a.actionHooks && typeof a.actionHooks === 'object' ? a.actionHooks : {};
      this.index = a.index != null ? a.index : null;
    }

    hasPoint() {
      return this.xMm != null && this.yMm != null && Number.isFinite(this.xMm) && Number.isFinite(this.yMm);
    }

    hasBbox() {
      return Array.isArray(this.bboxMm) && this.bboxMm.length === 4;
    }

    canFocusInternal() {
      return this.hasPoint() || this.hasBbox() || this.refdesList.length > 0;
    }

    canLocateInEda() {
      const hostReady = typeof canLocateBoardInEda === 'function' ? canLocateBoardInEda() : false;
      return Boolean(hostReady && (this.hasPoint() || this.hasBbox() || this.refdesList.length > 0 || this.net));
    }

    coordText(digits) {
      if (!this.hasPoint()) return '';
      const d = digits != null ? digits : 2;
      return '(' + this.xMm.toFixed(d) + ', ' + this.yMm.toFixed(d) + ' mm)';
    }

    toActiveTarget() {
      return {
        id: this.id,
        kind: this.kind,
        net: this.net || '',
        layer: this.layer || null,
        xMm: this.xMm,
        yMm: this.yMm,
        xMil: this.xMil,
        yMil: this.yMil,
        startMm: this.startMm ? this.startMm.slice() : null,
        endMm: this.endMm ? this.endMm.slice() : null,
        lengthMm: this.lengthMm,
        bboxMm: this.bboxMm ? this.bboxMm.slice() : null,
        refdes: this.refdes || this.refdesList[0] || null,
        label: this.label || this.net || '目标位置',
      };
    }

    toSelection() {
      return {
        ws: this.workspace,
        kind: this.selectionKind,
        id: this.id,
        item: this.raw,
        label: this.label,
        entity: this,
      };
    }

    preview(opts) {
      return InspectableController.preview(this, opts);
    }

    locateInEda(opts) {
      return InspectableController.locateInEda(this, opts);
    }
  }

  const InspectableItems = (() => {
    const registry = new Map();

    function milFactor() {
      return typeof MIL_PER_MM === 'number' && Number.isFinite(MIL_PER_MM) ? MIL_PER_MM : 39.37007874;
    }

    function finiteNum(v) {
      if (v === null || v === undefined || v === '' || typeof v === 'boolean') return null;
      const n = Number(v);
      return Number.isFinite(n) ? n : null;
    }

    function normalizeLayerStr(raw) {
      if (raw == null) return null;
      const s = String(raw).trim().replaceAll('→', '->');
      return s || null;
    }

    function readPair(pair, scale) {
      const k = scale || 1;
      if (Array.isArray(pair) && pair.length >= 2) {
        const x = finiteNum(pair[0]);
        const y = finiteNum(pair[1]);
        return x != null && y != null ? [x * k, y * k] : null;
      }
      if (pair && typeof pair === 'object') {
        const x = finiteNum(pair.x != null ? pair.x : (pair.x_mm != null ? pair.x_mm : pair.x_mil));
        const y = finiteNum(pair.y != null ? pair.y : (pair.y_mm != null ? pair.y_mm : pair.y_mil));
        return x != null && y != null ? [x * k, y * k] : null;
      }
      return null;
    }

    function expandBbox(acc, x, y) {
      if (x == null || y == null || !Number.isFinite(x) || !Number.isFinite(y)) return;
      if (x < acc[0]) acc[0] = x;
      if (y < acc[1]) acc[1] = y;
      if (x > acc[2]) acc[2] = x;
      if (y > acc[3]) acc[3] = y;
    }

    function expandFromBboxArray(acc, b, scale) {
      if (!Array.isArray(b) || b.length < 4) return false;
      const k = scale || 1;
      const v0 = finiteNum(b[0]);
      const v1 = finiteNum(b[1]);
      const v2 = finiteNum(b[2]);
      const v3 = finiteNum(b[3]);
      if (v0 == null || v1 == null || v2 == null || v3 == null) return false;
      expandBbox(acc, Math.min(v0, v2) * k, Math.min(v1, v3) * k);
      expandBbox(acc, Math.max(v0, v2) * k, Math.max(v1, v3) * k);
      return true;
    }

    function expandFromRing(acc, ring, scale) {
      if (!ring) return;
      let pts = null;
      if (Array.isArray(ring)) {
        // Support flat [x0, y0, x1, y1, ...] or [[x, y], ...] or [{x, y}, ...]
        if (ring.length >= 4 && typeof ring[0] === 'number' && typeof ring[1] === 'number') {
          const k = scale || 1;
          for (let i = 0; i + 1 < ring.length; i += 2) {
            const x = finiteNum(ring[i]);
            const y = finiteNum(ring[i + 1]);
            if (x != null && y != null) expandBbox(acc, x * k, y * k);
          }
          return;
        }
        pts = ring;
      } else if (typeof ring === 'object') {
        pts = ring.ext || ring.points || ring.polygon || ring.vertices || ring.ring || null;
      }
      if (!Array.isArray(pts)) return;
      for (let i = 0; i < pts.length; i += 1) {
        const pt = readPair(pts[i], scale);
        if (pt) expandBbox(acc, pt[0], pt[1]);
      }
    }

    function extractRefdesList(raw, opts) {
      const o = opts || {};
      const r = raw && typeof raw === 'object' ? raw : {};
      const params = r.params && typeof r.params === 'object' ? r.params : {};
      const seen = new Set();
      const out = [];
      const add = (val) => {
        if (val == null) return;
        if (Array.isArray(val)) {
          for (let i = 0; i < val.length; i += 1) add(val[i]);
          return;
        }
        if (typeof val === 'object') {
          add(val.refdes || val.ref || val.designator);
          return;
        }
        const s = String(val).trim();
        if (!s || seen.has(s)) return;
        seen.add(s);
        out.push(s);
      };
      add(o.refdesList);
      add(o.refdes);
      add(r.refdes_list);
      add(r.refdes);
      add(r.ref);
      add(params.refdes);
      add(r.component);
      add(r.components);
      add(r.nearby_refdes);
      add(r.worst_component_refdes);
      add(r.refs);
      add(r.comp_a);
      add(r.comp_b);
      add(r.component_a);
      add(r.component_b);
      add(r.refdes_a);
      add(r.refdes_b);
      return out;
    }

    function lookupComponentCenterMm(refdesList) {
      if (!Array.isArray(refdesList) || !refdesList.length) return null;
      const scene = typeof currentPcbScene === 'function'
        ? currentPcbScene()
        : (typeof state !== 'undefined' && state ? state.pcbScene : null);
      const comps = scene && Array.isArray(scene.components) ? scene.components : null;
      if (!comps || !comps.length) return null;
      for (let i = 0; i < refdesList.length; i += 1) {
        const targetRef = refdesList[i];
        const comp = comps.find((c) => c && (c.ref === targetRef || c.refdes === targetRef || c.designator === targetRef));
        if (!comp) continue;
        const x = finiteNum(comp.x != null ? comp.x : comp.x_mm);
        const y = finiteNum(comp.y != null ? comp.y : comp.y_mm);
        if (x != null && y != null) return [x, y];
      }
      return null;
    }

    function isReturnDiscontinuityRaw(r, o) {
      if (o && o.isReturnSplit) return true;
      if (!r || typeof r !== 'object') return false;
      if (r.category === 'return_path') return true;
      const k = String(r.kind || '').trim();
      if (
        k === 'split_crossing' ||
        k === 'plane_split_crossing' ||
        k === 'antipad_void' ||
        k === 'layer_transition'
      ) {
        return true;
      }
      const rc = String(r.rule_code || r.rule_id || '').trim();
      return rc === 'SI_SPLIT_CROSSING' || rc === 'SI_ANTIPAD_VOID' || rc === 'SI_MISSING_STITCH';
    }

    function inferCrossingEndpointsFromScene(netName, layerName, xMm, yMm, lengthMm) {
      if (!netName || xMm == null || yMm == null || !(lengthMm > 0)) return null;
      const scene = typeof currentPcbScene === 'function'
        ? currentPcbScene()
        : (typeof state !== 'undefined' && state ? state.pcbScene : null);
      const traces = scene && Array.isArray(scene.traces) ? scene.traces : null;
      if (!traces || !traces.length) return null;
      const layerParts = layerName
        ? String(layerName).split('->').map((s) => s.trim()).filter(Boolean)
        : [];
      let best = null;
      let bestDist = Infinity;
      for (let i = 0; i < traces.length; i += 1) {
        const tr = traces[i];
        if (!tr || tr.net !== netName) continue;
        if (
          layerParts.length > 0 &&
          tr.layer &&
          typeof layerNamesMatch === 'function' &&
          !layerParts.some((lp) => layerNamesMatch(lp, tr.layer))
        ) {
          continue;
        }
        const x1 = finiteNum(tr.x1 != null ? tr.x1 : (Array.isArray(tr.start_mm) ? tr.start_mm[0] : null));
        const y1 = finiteNum(tr.y1 != null ? tr.y1 : (Array.isArray(tr.start_mm) ? tr.start_mm[1] : null));
        const x2 = finiteNum(tr.x2 != null ? tr.x2 : (Array.isArray(tr.end_mm) ? tr.end_mm[0] : null));
        const y2 = finiteNum(tr.y2 != null ? tr.y2 : (Array.isArray(tr.end_mm) ? tr.end_mm[1] : null));
        if (x1 == null || y1 == null || x2 == null || y2 == null) continue;
        const vx = x2 - x1;
        const vy = y2 - y1;
        const len2 = vx * vx + vy * vy;
        if (len2 < 1e-9) continue;
        let t = ((xMm - x1) * vx + (yMm - y1) * vy) / len2;
        t = Math.max(0, Math.min(1, t));
        const d = Math.hypot(xMm - (x1 + t * vx), yMm - (y1 + t * vy));
        if (d < bestDist) {
          bestDist = d;
          best = { vx, vy, segLen: Math.sqrt(len2) };
        }
      }
      if (!best || bestDist > 1.5 || best.segLen < 1e-6) return null;
      const ux = best.vx / best.segLen;
      const uy = best.vy / best.segLen;
      const half = 0.5 * lengthMm;
      return {
        startMm: [xMm - ux * half, yMm - uy * half],
        endMm: [xMm + ux * half, yMm + uy * half],
      };
    }

    function resolveGeometry(raw, opts) {
      const r = raw && typeof raw === 'object' ? raw : {};
      const o = opts || {};
      const params = r.params && typeof r.params === 'object' ? r.params : {};
      const roi = r.defect_roi && typeof r.defect_roi === 'object' ? r.defect_roi : {};
      const mpm = milFactor();
      const invMpm = 1 / mpm;
      const isReturnSplit = isReturnDiscontinuityRaw(r, o);

      let xMm = finiteNum(o.xMm != null ? o.xMm : (r.x_mm != null ? r.x_mm : roi.x_mm));
      let yMm = finiteNum(o.yMm != null ? o.yMm : (r.y_mm != null ? r.y_mm : roi.y_mm));
      const rawXMil = finiteNum(
        o.xMil != null ? o.xMil : (r.x_mil != null ? r.x_mil : (roi.x_mil != null ? roi.x_mil : params.x_mil))
      );
      const rawYMil = finiteNum(
        o.yMil != null ? o.yMil : (r.y_mil != null ? r.y_mil : (roi.y_mil != null ? roi.y_mil : params.y_mil))
      );

      if (xMm == null || yMm == null) {
        const px = finiteNum(params.x_mm);
        const py = finiteNum(params.y_mm);
        if (px != null && py != null) {
          xMm = px;
          yMm = py;
        }
      }
      if ((xMm == null || yMm == null) && rawXMil != null && rawYMil != null) {
        xMm = rawXMil * invMpm;
        yMm = rawYMil * invMpm;
      }
      if (xMm == null || yMm == null) {
        const named = [
          r.worst_point_mm,
          r.location_mm,
          r.center_mm,
          r.xy_mm,
          params.location_mm,
          params.center_mm,
          params.xy_mm,
        ];
        for (let i = 0; i < named.length; i += 1) {
          const pt = readPair(named[i], 1);
          if (pt) {
            xMm = pt[0];
            yMm = pt[1];
            break;
          }
        }
      }

      // Collect bounding box from all geometric shapes (including routes[].chamfers teardrop fills)
      const acc = [Infinity, Infinity, -Infinity, -Infinity];
      expandFromBboxArray(acc, o.bboxMm, 1);
      expandFromBboxArray(acc, r.overlap_bbox_mm, 1);
      expandFromBboxArray(acc, r.bbox_mm, 1);
      expandFromBboxArray(acc, r.keepout_bbox_mm, 1);

      const segSourcesMm = [r.segments_mm, params.segments_mm];
      for (let s = 0; s < segSourcesMm.length; s += 1) {
        const segs = segSourcesMm[s];
        if (!Array.isArray(segs)) continue;
        for (let i = 0; i < segs.length; i += 1) {
          const seg = segs[i];
          if (!Array.isArray(seg) || seg.length < 2) continue;
          const a = readPair(seg[0], 1);
          const b = readPair(seg[1], 1);
          if (a) expandBbox(acc, a[0], a[1]);
          if (b) expandBbox(acc, b[0], b[1]);
        }
      }
      const segSourcesMil = [r.segments_mil, params.segments_mil];
      for (let s = 0; s < segSourcesMil.length; s += 1) {
        const segs = segSourcesMil[s];
        if (!Array.isArray(segs)) continue;
        for (let i = 0; i < segs.length; i += 1) {
          const seg = segs[i];
          if (!Array.isArray(seg) || seg.length < 2) continue;
          const a = readPair(seg[0], invMpm);
          const b = readPair(seg[1], invMpm);
          if (a) expandBbox(acc, a[0], a[1]);
          if (b) expandBbox(acc, b[0], b[1]);
        }
      }

      const pairEnds = [
        [r.start_mm, r.end_mm, 1],
        [params.start_mm, params.end_mm, 1],
        [r.start_mil, r.end_mil, invMpm],
        [params.start_mil, params.end_mil, invMpm],
      ];
      for (let i = 0; i < pairEnds.length; i += 1) {
        const a = readPair(pairEnds[i][0], pairEnds[i][2]);
        const b = readPair(pairEnds[i][1], pairEnds[i][2]);
        if (a) expandBbox(acc, a[0], a[1]);
        if (b) expandBbox(acc, b[0], b[1]);
      }

      // Routes (shove_trace / add_copper_strap / widen_trace / Mode A pure-fill teardrop bridges)
      const routes = Array.isArray(r.routes_mm)
        ? r.routes_mm
        : (Array.isArray(params.routes_mm) ? params.routes_mm : null);
      if (routes) {
        for (let i = 0; i < routes.length; i += 1) {
          const rt = routes[i];
          if (!rt || typeof rt !== 'object') continue;
          // Prioritize teardrop chamfer polygons so Mode A bridges center cleanly on the pour
          if (Array.isArray(rt.chamfers)) {
            for (let c = 0; c < rt.chamfers.length; c += 1) {
              expandFromRing(acc, rt.chamfers[c], 1);
            }
          }
          if (Array.isArray(rt.points)) expandFromRing(acc, rt.points, 1);
          if (Array.isArray(rt.support)) expandFromRing(acc, rt.support, 1);
          if (Array.isArray(rt.original) && rt.original.length >= 4) {
            expandBbox(acc, finiteNum(rt.original[0]), finiteNum(rt.original[1]));
            expandBbox(acc, finiteNum(rt.original[2]), finiteNum(rt.original[3]));
          }
        }
      }

      // Standalone polygon/chamfer/path arrays
      const polyLists = [r.chamfers, params.chamfers, r.polygons_mm, params.polygons_mm];
      for (let p = 0; p < polyLists.length; p += 1) {
        const list = polyLists[p];
        if (!Array.isArray(list)) continue;
        for (let i = 0; i < list.length; i += 1) expandFromRing(acc, list[i], 1);
      }
      if (r.polygon_mm) expandFromRing(acc, r.polygon_mm, 1);
      if (params.polygon_mm) expandFromRing(acc, params.polygon_mm, 1);
      if (Array.isArray(r.path_mm)) expandFromRing(acc, r.path_mm, 1);

      let startMm = readPair(o.startMm || r.start_mm || roi.start_mm || params.start_mm, 1) ||
        readPair(o.startMil || r.start_mil || roi.start_mil || params.start_mil, invMpm);
      let endMm = readPair(o.endMm || r.end_mm || roi.end_mm || params.end_mm, 1) ||
        readPair(o.endMil || r.end_mil || roi.end_mil || params.end_mil, invMpm);
      const lengthMm = finiteNum(
        o.lengthMm != null ? o.lengthMm : (r.length_mm != null ? r.length_mm : (r.gap_span_mm != null ? r.gap_span_mm : roi.gap_span_mm))
      );

      let bboxMm = Number.isFinite(acc[0]) && Number.isFinite(acc[1]) &&
        Number.isFinite(acc[2]) && Number.isFinite(acc[3])
        ? acc
        : null;

      // Validate explicit zoom_box_mil ([left, right, top, bottom] in mil)
      const rawZoomBox = Array.isArray(o.zoomBoxMil)
        ? o.zoomBoxMil
        : (Array.isArray(r.zoom_box_mil) ? r.zoom_box_mil : roi.zoom_box_mil);
      let zoomBoxMil = null;
      if (Array.isArray(rawZoomBox) && rawZoomBox.length === 4) {
        const zb = rawZoomBox.map(finiteNum);
        if (zb.every((v) => v != null)) {
          const left = Math.min(zb[0], zb[1]);
          const right = Math.max(zb[0], zb[1]);
          const bottom = Math.min(zb[2], zb[3]);
          const top = Math.max(zb[2], zb[3]);
          zoomBoxMil = [left, right, top, bottom];
        }
      }

      if (xMm == null || yMm == null) {
        if (startMm && endMm) {
          xMm = 0.5 * (startMm[0] + endMm[0]);
          yMm = 0.5 * (startMm[1] + endMm[1]);
        } else if (bboxMm) {
          xMm = 0.5 * (bboxMm[0] + bboxMm[2]);
          yMm = 0.5 * (bboxMm[1] + bboxMm[3]);
        } else if (zoomBoxMil) {
          xMm = 0.5 * (zoomBoxMil[0] + zoomBoxMil[1]) * invMpm;
          yMm = 0.5 * (zoomBoxMil[2] + zoomBoxMil[3]) * invMpm;
        }
      }

      if (isReturnSplit && (!startMm || !endMm) && xMm != null && yMm != null && lengthMm != null && lengthMm > 0) {
        const inferred = inferCrossingEndpointsFromScene(
          o.net || r.net || '',
          o.layer || r.layer || '',
          xMm,
          yMm,
          lengthMm
        );
        if (inferred) {
          startMm = inferred.startMm;
          endMm = inferred.endMm;
        }
      }

      const refdesList = extractRefdesList(r, o);
      if (xMm == null || yMm == null) {
        const compCenter = lookupComponentCenterMm(refdesList);
        if (compCenter) {
          xMm = compCenter[0];
          yMm = compCenter[1];
        }
      }

      const xMil = rawXMil != null ? rawXMil : (xMm != null ? xMm * mpm : null);
      const yMil = rawYMil != null ? rawYMil : (yMm != null ? yMm * mpm : null);
      const startMil = startMm ? [startMm[0] * mpm, startMm[1] * mpm] : null;
      const endMil = endMm ? [endMm[0] * mpm, endMm[1] * mpm] : null;

      let derivedSpanMm = null;
      if (isReturnSplit && xMm != null && yMm != null) {
        const chordMm = startMm && endMm
          ? Math.hypot(endMm[0] - startMm[0], endMm[1] - startMm[1])
          : 0;
        const gapSpanMm = Math.max(lengthMm || 0, chordMm);
        const tightAcc = [xMm, yMm, xMm, yMm];
        if (startMm && endMm) {
          expandBbox(tightAcc, startMm[0], startMm[1]);
          expandBbox(tightAcc, endMm[0], endMm[1]);
        }
        if (Array.isArray(r.antipad_vias)) {
          const guardMm = Math.max(gapSpanMm * 0.75, 2.0);
          for (let i = 0; i < r.antipad_vias.length; i += 1) {
            const av = r.antipad_vias[i];
            const vx = av ? finiteNum(av.x_mm) : null;
            const vy = av ? finiteNum(av.y_mm) : null;
            if (vx != null && vy != null && Math.hypot(vx - xMm, vy - yMm) <= guardMm) {
              expandBbox(tightAcc, vx, vy);
            }
          }
        }
        // Replace any missing or overly wide whole-net bbox with the tight defect bbox
        const maxAllowedBboxMm = Math.max(gapSpanMm * 1.6, 6.0);
        if (
          !bboxMm ||
          Math.abs(bboxMm[2] - bboxMm[0]) > maxAllowedBboxMm ||
          Math.abs(bboxMm[3] - bboxMm[1]) > maxAllowedBboxMm
        ) {
          bboxMm = tightAcc;
        }
        derivedSpanMm = Math.min(24.0, Math.max(9.0, gapSpanMm * 2.5));
        const rawW = Math.abs(bboxMm[2] - bboxMm[0]);
        const rawH = Math.abs(bboxMm[3] - bboxMm[1]);
        const padMm = Math.max(2.0, 0.5 * (derivedSpanMm - Math.max(rawW, rawH)));
        const halfWMm = Math.min(12.0, Math.max(0.5 * derivedSpanMm, 0.5 * rawW + padMm));
        const halfHMm = Math.min(12.0, Math.max(0.5 * derivedSpanMm, 0.5 * rawH + padMm));
        const cxMm = 0.5 * (bboxMm[0] + bboxMm[2]);
        const cyMm = 0.5 * (bboxMm[1] + bboxMm[3]);
        const existingW = zoomBoxMil ? Math.abs(zoomBoxMil[1] - zoomBoxMil[0]) * invMpm : 0;
        const existingH = zoomBoxMil ? Math.abs(zoomBoxMil[2] - zoomBoxMil[3]) * invMpm : 0;
        // Override generic fixed ±120 mil (6.1 mm) box or oversized whole-net box with padded defect ROI
        if (
          !zoomBoxMil ||
          Math.max(existingW, existingH) < derivedSpanMm * 0.85 ||
          Math.max(existingW, existingH) > 24.5
        ) {
          zoomBoxMil = [
            (cxMm - halfWMm) * mpm,
            (cxMm + halfWMm) * mpm,
            (cyMm + halfHMm) * mpm,
            (cyMm - halfHMm) * mpm,
          ];
        }
      } else if (bboxMm) {
        const spanW = Math.max(Math.abs(bboxMm[2] - bboxMm[0]), 0.5);
        const spanH = Math.max(Math.abs(bboxMm[3] - bboxMm[1]), 0.5);
        const padMm = Math.max(1.5, Math.min(Math.max(spanW, spanH) * 0.6, 4.0));
        derivedSpanMm = Math.max(6.0, Math.min(Math.max(spanW, spanH) + padMm * 2.0, 24.0));
        if (!zoomBoxMil) {
          zoomBoxMil = [
            (bboxMm[0] - padMm) * mpm,
            (bboxMm[2] + padMm) * mpm,
            (bboxMm[3] + padMm) * mpm,
            (bboxMm[1] - padMm) * mpm,
          ];
        }
      }

      return {
        xMm,
        yMm,
        xMil,
        yMil,
        startMm,
        endMm,
        startMil,
        endMil,
        lengthMm,
        bboxMm,
        zoomBoxMil,
        derivedSpanMm,
        refdesList,
        refdes: refdesList[0] || null,
      };
    }

    function fallbackActiveNet() {
      if (typeof state !== 'undefined' && state && state.analysis && state.analysis.summary && state.analysis.summary.net) {
        return String(state.analysis.summary.net);
      }
      if (typeof $ === 'function') {
        const sel = $('railSelect');
        if (sel && sel.value) return String(sel.value);
      }
      return '';
    }

    function register(typeName, descriptor) {
      if (!typeName || !descriptor || typeof descriptor !== 'object') return;
      registry.set(String(typeName), descriptor);
    }

    function from(typeName, raw, ctx) {
      if (raw instanceof InspectableItem) return raw;
      const key = String(typeName || 'item');
      const desc = registry.get(key) || registry.get('item') || {};
      const r = raw && typeof raw === 'object' ? raw : {};
      const c = ctx && typeof ctx === 'object' ? ctx : {};

      const resolveField = (prop, fallback) => {
        if (typeof desc[prop] === 'function') return desc[prop](r, c);
        if (desc[prop] !== undefined) return desc[prop];
        return fallback;
      };

      const geomInput = typeof desc.geometryOf === 'function' ? desc.geometryOf(r, c) : r;
      const isSplitItem = key === 'split' || Boolean(resolveField('isReturnSplit', false)) || isReturnDiscontinuityRaw(r, c);
      const geom = resolveGeometry(geomInput, {
        xMm: c.xMm,
        yMm: c.yMm,
        xMil: c.xMil,
        yMil: c.yMil,
        startMm: c.startMm,
        endMm: c.endMm,
        startMil: c.startMil,
        endMil: c.endMil,
        lengthMm: c.lengthMm,
        bboxMm: c.bboxMm,
        zoomBoxMil: c.zoomBoxMil,
        refdes: c.refdes,
        refdesList: c.refdesList,
        net: c.net,
        layer: c.layer,
        isReturnSplit: isSplitItem,
      });

      const resolvedNet = c.net !== undefined
        ? c.net
        : resolveField('net', r.net != null ? r.net : (r.params?.net != null ? r.params.net : fallbackActiveNet()));
      const resolvedLayer = normalizeLayerStr(
        c.layer !== undefined
          ? c.layer
          : resolveField('layer', r.layer || r.start_layer || r.params?.layer || null)
      );
      const resolvedId = c.targetId !== undefined
        ? c.targetId
        : resolveField('id', r.id || r.patch_id || r.via_id || null);
      const resolvedLabel = c.label !== undefined
        ? c.label
        : resolveField('label', r.headline || r.title || r.kind_label || r.rule || resolvedNet || '目标位置');
      const defaultSpan = resolveField('focusSpanMm', 12.0);
      const useBbox = resolveField('useBboxSpan', true);
      const focusSpanMm = finiteNum(c.focusSpanMm) != null
        ? Number(c.focusSpanMm)
        : (geom.derivedSpanMm != null && (useBbox !== false || isSplitItem)
          ? (isSplitItem ? geom.derivedSpanMm : Math.max(defaultSpan * 0.75, geom.derivedSpanMm))
          : defaultSpan);

      const rawSeverity = r.severity_level || r.status || r.severity;
      const severity = typeof normalizeSeverity === 'function'
        ? normalizeSeverity(r.severity_level || r.status, r.severity)
        : (rawSeverity || 'warn');

      return new InspectableItem({
        id: resolvedId,
        kind: resolveField('kind', key),
        workspace: c.workspace || resolveField('workspace', 'physics'),
        tab: c.tab !== undefined ? c.tab : resolveField('tab', null),
        raw: r,
        label: resolvedLabel,
        severity,
        category: resolveField('category', r.category || key),
        net: resolvedNet || '',
        signalNet: c.signalNet !== undefined ? c.signalNet : resolveField('signalNet', r.signal_net || r.params?.signal_net || null),
        netList: Array.isArray(c.netList) ? c.netList : resolveField('netList', null),
        layer: resolvedLayer,
        xMm: geom.xMm,
        yMm: geom.yMm,
        xMil: geom.xMil,
        yMil: geom.yMil,
        startMm: geom.startMm,
        startMil: geom.startMil,
        endMm: geom.endMm,
        endMil: geom.endMil,
        lengthMm: geom.lengthMm,
        bboxMm: geom.bboxMm,
        zoomBoxMil: geom.zoomBoxMil,
        focusSpanMm,
        zoomHalfMil: c.zoomHalfMil != null ? c.zoomHalfMil : resolveField('zoomHalfMil', undefined),
        refdes: geom.refdes,
        refdesList: geom.refdesList,
        hasInternalCanvas: c.hasInternalCanvas !== undefined ? c.hasInternalCanvas : resolveField('hasInternalCanvas', true),
        selectInStore: c.selectInStore !== undefined ? c.selectInStore : resolveField('selectInStore', true),
        selectionKind: c.selectionKind || resolveField('selectionKind', key),
        overlayHint: resolveField('overlayHint', null),
        actionHooks: resolveField('actionHooks', {}),
        index: c.index != null ? c.index : null,
      });
    }

    // ===== Built-in Declarative Attribute Profiles for All Inspectable Sections & Suggestions =====

    register('item', {
      kind: 'item',
      workspace: 'physics',
      focusSpanMm: 12.0,
    });

    register('finding', {
      kind: 'finding',
      workspace: 'physics',
      tab: 'overview',
      selectionKind: 'finding',
      id: (r, c) => String(r.id || ('f_' + (c.index != null ? c.index : 0))),
      label: (r) => (typeof findingSummary === 'function'
        ? findingSummary(r).title
        : (r.headline || r.title || r.rule || '物理预检')),
      focusSpanMm: 12.0,
      useBboxSpan: false,
      overlayHint: (r) => (r.rule_code === 'PHY_CURRENT_DENSITY' ? { analysisModeStandard: 'j_a_mm2' } : null),
      actionHooks: { previewAttr: 'data-finding-locate' },
    });

    register('hotspot', {
      kind: 'hotspot',
      workspace: 'physics',
      tab: 'hotspots',
      selectionKind: 'hotspot',
      id: (r, c) => 'hs_' + (r.rank || ((c.index != null ? c.index : 0) + 1)) + '_' + (r.layer || ''),
      label: (r, c) => '热点 #' + (r.rank || ((c.index != null ? c.index : 0) + 1)),
      focusSpanMm: 12.0,
      actionHooks: { previewClass: 'loc-row' },
    });

    register('via', {
      kind: 'via',
      workspace: 'physics',
      tab: 'vias',
      selectionKind: 'via',
      id: (r, c) => 'via_' + (r.via_id || ((c.index != null ? c.index : 0) + 1)),
      label: (r, c) => '过孔 ' + (r.via_id || ('V' + ((c.index != null ? c.index : 0) + 1))),
      focusSpanMm: 9.0,
      actionHooks: { previewClass: 'loc-row' },
    });

    register('split', {
      kind: 'split',
      workspace: 'physics',
      tab: 'splits',
      selectionKind: 'split',
      isReturnSplit: true,
      id: (r, c) => (typeof splitTargetId === 'function' ? splitTargetId(r) : String(r.id || ('sp_' + (c.index || 0)))),
      label: (r) => r.kind_label || (typeof translateSplitKind === 'function' ? translateSplitKind(r.kind) : (r.kind || '地平面跨分割')),
      focusSpanMm: (r) => Math.min(24.0, Math.max(9.5, (Number(r && r.length_mm) || 0) * 2.5)),
      overlayHint: { forceSplitVisible: true },
      actionHooks: { previewClass: 'loc-row' },
    });

    register('patch', {
      kind: 'patch',
      workspace: 'physics',
      tab: 'patches',
      selectionKind: 'patch',
      id: (r, c) => 'patch_' + (r.patch_id || (c.index != null ? c.index : 0)),
      label: (r, c) => (c.index != null ? 'P' + (c.index + 1) + ' ' : '') +
        (r.kind_label || (typeof translatePatchKind === 'function' ? translatePatchKind(r.kind) : (r.kind || '改板建议'))),
      focusSpanMm: 9.0,
      overlayHint: { forcePatchVisible: true },
      actionHooks: { previewClass: 'loc-patch' },
    });

    register('downgraded_advice', {
      kind: 'downgraded_advice',
      workspace: 'physics',
      tab: 'patches',
      selectionKind: 'advice',
      id: (r, c) => 'advice_' + (c.index != null ? c.index : 0),
      label: (r, c) => c.label || r.target || r.title || r.kind_label || '优化建议',
      net: (r, c) => c.net || r.net || r.netBadge || fallbackActiveNet(),
      focusSpanMm: 12.0,
    });

    register('joint_step', {
      kind: 'joint_step',
      workspace: 'physics',
      tab: 'patches',
      selectionKind: 'patch',
      id: (r, c) => 'joint_' + (r.patch_id || (c.step != null ? c.step : (c.index != null ? c.index : 0))),
      label: (r) => (typeof translatePatchKind === 'function' ? translatePatchKind(r.kind) : (r.kind || '联合方案')) +
        ((r.params?.refdes || r.refdes) ? ' · ' + (r.params?.refdes || r.refdes) : ''),
      focusSpanMm: 10.0,
      overlayHint: { forcePatchVisible: true },
      actionHooks: { previewClass: 'loc-joint-step' },
    });

    register('envelope_branch', {
      kind: 'envelope_branch',
      workspace: 'physics',
      tab: 'overview',
      selectInStore: false,
      id: (r, c) => 'sce_' + (c.net || r.net || '') + '_' + (c.index != null ? c.index : 0) + '_' + (c.refdes || r.ref || ''),
      label: (r, c) => '承载力瓶颈 ' + (c.refdes || r.ref || ''),
      geometryOf: (r) => (r.bottleneck && typeof r.bottleneck === 'object' ? r.bottleneck : r),
      layer: (r) => (r.bottleneck ? r.bottleneck.layer : r.layer),
      net: (r, c) => (r.bottleneck && r.bottleneck.net) || c.net || r.net || fallbackActiveNet(),
      focusSpanMm: 12.0,
      useBboxSpan: false,
    });

    register('impedance_se', {
      kind: 'impedance_se',
      workspace: 'physics',
      tab: 'impedance',
      selectionKind: 'impedance_se',
      id: (r, c) => 'imp_se_' + (c.index != null ? c.index : 0) + '_' + (r.net || ''),
      label: (r) => '阻抗 ' + (r.net || ''),
      net: (r) => r.net || '',
      focusSpanMm: 12.0,
      actionHooks: { previewClass: 'loc-imp' },
    });

    register('impedance_dp', {
      kind: 'impedance_dp',
      workspace: 'physics',
      tab: 'impedance',
      selectionKind: 'impedance_dp',
      id: (r, c) => {
        const name = r.pair_name || r.name || ((r.pos_net || '?') + '/' + (r.neg_net || '?'));
        return 'imp_dp_' + (c.index != null ? c.index : 0) + '_' + name;
      },
      label: (r) => '差分对 ' + (r.pair_name || r.name || r.pos_net || r.neg_net || ''),
      net: (r) => r.pos_net || r.neg_net || '',
      netList: (r) => [r.pos_net, r.neg_net].filter(Boolean),
      focusSpanMm: 12.0,
      actionHooks: { previewClass: 'loc-imp' },
    });

    register('si_hazard', {
      kind: 'si_hazard',
      workspace: 'physics',
      tab: 'impedance',
      selectionKind: 'si',
      id: (r, c) => 'si_haz_' + (c.index != null ? c.index : 0) + '_' + (r.net || r.ref || ''),
      label: (r) => r.ref || r.net || '铜区风险',
      net: (r) => r.net || (Array.isArray(r.nets) ? r.nets[0] : '') || '',
      focusSpanMm: 12.0,
    });

    register('si_crosstalk', {
      kind: 'si_crosstalk',
      workspace: 'physics',
      tab: 'impedance',
      selectionKind: 'si',
      id: (r, c) => 'si_xt_' + (c.index != null ? c.index : 0) + '_' + (r.victim || r.net || ''),
      label: (r) => '串扰 ' + (r.victim || r.net || ''),
      net: (r) => r.victim || r.net || '',
      geometryOf: (r) => (Array.isArray(r.start_mm)
        ? Object.assign({}, r, { x_mm: r.start_mm[0], y_mm: r.start_mm[1] })
        : r),
      focusSpanMm: 12.0,
    });

    register('stitch_candidate', {
      kind: 'stitch_candidate',
      workspace: 'physics',
      tab: 'overview',
      selectInStore: false,
      id: (r, c) => 'stitch_via_' + (r.patch_id || (c.index != null ? c.index : 0)),
      label: (r, c) => '候选孔位 #' + ((c.index != null ? c.index : 0) + 1),
      focusSpanMm: 8.0,
      useBboxSpan: false,
    });

    register('stitch_blocked', {
      kind: 'stitch_blocked',
      workspace: 'physics',
      tab: 'overview',
      selectInStore: false,
      id: (r, c) => 'stitch_blk_' + (c.index != null ? c.index : 0),
      label: (r, c) => '阻塞位置 #' + ((c.index != null ? c.index : 0) + 1),
      focusSpanMm: 8.0,
      useBboxSpan: false,
    });

    register('signoff_finding', {
      kind: 'signoff_finding',
      workspace: 'signoff',
      hasInternalCanvas: false,
      selectionKind: 'finding',
      id: (r) => String(r._fid || r.code || r.rule_id || 'signoff_finding'),
      label: (r, c) => c.label || r.headline || r.rule_name || r.code || '签核发现',
      net: (r) => r.net || '',
      focusSpanMm: 12.0,
    });

    register('collision3d_finding', {
      kind: 'collision3d_finding',
      workspace: 'signoff',
      hasInternalCanvas: false,
      selectionKind: 'finding',
      id: (r, c) => String(r._fid || r.code || ('c3d_' + (c.index != null ? c.index : 0))),
      label: (r, c) => c.label || r.headline || r.message || r.code || '3D 实体干涉',
      net: (r) => r.net || '',
      focusSpanMm: 12.0,
    });

    register('integrity_item', {
      kind: 'integrity_item',
      workspace: 'physics',
      selectionKind: 'integrity',
      id: (r, c) => 'integrity_' + (c.index != null ? c.index : 0),
      label: (r) => r.label || r.refdes || r.net || '完整性定位',
      focusSpanMm: 12.0,
    });

    return {
      InspectableItem,
      register,
      from,
      resolveGeometry,
      extractRefdesList,
      hasType: (k) => registry.has(String(k || '')),
    };
  })();

  const InspectableController = (() => {
    function preview(entityOrRaw, opts) {
      const o = opts || {};
      const entity = entityOrRaw instanceof InspectableItem
        ? entityOrRaw
        : InspectableItems.from(o.kind || 'item', entityOrRaw, o);
      if (!entity) return null;

      if (o.switchTab && entity.tab && typeof switchRightTab === 'function' && state.activeRightTab !== entity.tab) {
        switchRightTab(entity.tab);
      }

      const target = entity.toActiveTarget();
      if (typeof state !== 'undefined' && state) {
        state.activeTarget = target;
      }

      if (target.layer && typeof switchLayerIfAvailable === 'function') {
        switchLayerIfAvailable(target.layer);
      }
      if (
        target.layer &&
        typeof state !== 'undefined' && state && state.activeLayer &&
        !String(target.layer).includes('->') &&
        typeof layerNamesMatch === 'function' &&
        !layerNamesMatch(target.layer, state.activeLayer)
      ) {
        // Non-copper board-wide findings stay visible on whichever copper layer is active.
        target.layer = null;
      }

      if (
        entity.overlayHint &&
        entity.overlayHint.analysisModeStandard &&
        typeof PhysicsPanel !== 'undefined' &&
        PhysicsPanel &&
        typeof PhysicsPanel.active === 'function' &&
        PhysicsPanel.active() &&
        typeof selectAnalysisMode === 'function'
      ) {
        selectAnalysisMode(entity.overlayHint.analysisModeStandard);
      }

      if (typeof syncActiveRowHighlight === 'function') syncActiveRowHighlight();
      if (
        entity.selectInStore &&
        !o.skipStoreSelect &&
        typeof AppStore !== 'undefined' &&
        AppStore &&
        typeof AppStore.select === 'function'
      ) {
        AppStore.select(entity.toSelection());
      }
      if (typeof syncActiveRowHighlight === 'function') syncActiveRowHighlight();

      if (o.scrollRowIntoView && target.id && typeof $ === 'function') {
        const escId = String(target.id).replace(/"/g, '\\"');
        const roots = [$('rightBody'), $('stdStitchList')].filter(Boolean);
        for (let i = 0; i < roots.length; i += 1) {
          const row = roots[i].querySelector('[data-target-id="' + escId + '"]');
          if (row && typeof row.scrollIntoView === 'function') {
            row.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
            break;
          }
        }
      }

      const baseSpan = Number.isFinite(Number(o.focusSpanMm)) ? Number(o.focusSpanMm) : entity.focusSpanMm;
      const span = o.tightZoom ? Math.max(4.5, baseSpan * 0.65) : baseSpan;

      const applyCanvasFocus = (syncPaint) => {
        if (typeof state !== 'undefined' && state && state.activeTarget !== target) return;
        if (!o.preserveCamera && entity.hasPoint() && typeof focusPcbCanvasAt === 'function') {
          focusPcbCanvasAt(entity.xMm, entity.yMm, span);
        } else if (typeof scheduleHeatmapRender === 'function') {
          scheduleHeatmapRender();
        }
        if (syncPaint && typeof renderHeatmap === 'function') {
          renderHeatmap();
        }
      };

      if (o.syncRender) {
        applyCanvasFocus(true);
      } else {
        applyCanvasFocus(false);
        // Re-center once after Inspector expand/resize settles; superseded selections bail out cleanly.
        if (!o.preserveCamera && entity.hasPoint() && typeof requestAnimationFrame === 'function') {
          requestAnimationFrame(() => applyCanvasFocus(false));
        }
      }

      if (!o.silentReadout && typeof $ === 'function') {
        const readout = $('hoverReadout');
        if (readout) {
          const coord = entity.coordText(2);
          const edaHint = entity.canLocateInEda() ? ' · 点「跳转 EDA」可定位到 PCB 画布' : '';
          readout.textContent = '已内部定位：' + entity.label +
            (entity.net ? ' · ' + entity.net : '') +
            (coord ? ' ' + coord : '') + edaHint;
        }
      }

      return entity;
    }

    function locateInEdaAction(entityOrRaw, opts) {
      const o = opts || {};
      const entity = entityOrRaw instanceof InspectableItem
        ? entityOrRaw
        : InspectableItems.from(o.kind || 'item', entityOrRaw, o);
      if (!entity) return Promise.resolve();

      // Synchronously update internal canvas & selection BEFORE touching EDA host or folding panel.
      if (entity.hasInternalCanvas && !o.skipInternalPreview) {
        preview(entity, Object.assign({}, o, { silentReadout: true, syncRender: true }));
      }

      if (typeof locateInEda === 'function') {
        return locateInEda(
          entity.net,
          entity.zoomBoxMil,
          entity.xMil,
          entity.yMil,
          {
            targetId: entity.id,
            kind: entity.kind,
            layer: entity.layer,
            xMm: entity.xMm,
            yMm: entity.yMm,
            startMm: entity.startMm,
            endMm: entity.endMm,
            startMil: entity.startMil,
            endMil: entity.endMil,
            lengthMm: entity.lengthMm,
            bboxMm: entity.bboxMm,
            refdes: entity.refdes,
            refdesList: entity.refdesList.length ? entity.refdesList : null,
            netList: entity.netList,
            signalNet: entity.signalNet,
            label: entity.label,
            focusSpanMm: entity.focusSpanMm,
            zoomHalfMil: entity.zoomHalfMil,
            skipInternalFocus: !entity.hasInternalCanvas || !o.skipInternalPreview || Boolean(o.skipInternalFocus),
            skipFold: Boolean(o.skipFold),
          }
        );
      }
      return Promise.resolve();
    }

    function renderActionButtons(entity, opts) {
      if (!entity) return '';
      const o = opts || {};
      const esc = typeof escapeHtml === 'function' ? escapeHtml : String;
      const canPreview = entity.canFocusInternal();
      const canEda = entity.canLocateInEda();
      const previewLabel = o.previewLabel || '定位';
      const edaLabel = o.edaLabel || '跳转 EDA';
      const previewClass = ['btn', 'btn-xs', o.previewClass || (entity.actionHooks && entity.actionHooks.previewClass) || '']
        .filter(Boolean).join(' ');
      const previewAttr = o.previewAttr || (entity.actionHooks && entity.actionHooks.previewAttr) || '';
      const previewId = o.previewId ? ' id="' + esc(o.previewId) + '"' : '';
      const edaId = o.edaId ? ' id="' + esc(o.edaId) + '"' : '';
      const dataAttrs =
        (o.dataIdx != null ? ' data-idx="' + esc(o.dataIdx) + '"' : '') +
        (o.dataKind ? ' data-kind="' + esc(o.dataKind) + '"' : '') +
        (o.dataStepIdx != null ? ' data-step-idx="' + esc(o.dataStepIdx) + '"' : '') +
        (o.dataPos != null ? ' data-pos="' + esc(o.dataPos) + '"' : '');
      const coordHint = entity.coordText(1);
      const previewTitle = o.previewTitle || (canPreview
        ? ('在当前画布中定位并预览' + (coordHint ? ' ' + coordHint : ''))
        : '此项没有可定位的坐标');
      const edaTitle = canEda
        ? '在嘉立创 EDA 主画布中交叉定位并高亮'
        : '读取 EDA 中的同一块 PCB 后可跳转';

      const previewBtn =
        '<button type="button" class="' + previewClass + '"' + previewId +
        ' data-entity-action="preview"' +
        (previewAttr ? ' ' + previewAttr : '') +
        dataAttrs +
        (canPreview ? '' : ' disabled') +
        ' title="' + esc(previewTitle) + '">' + esc(previewLabel) + '</button>';

      const showEda = o.showEdaButton !== false && (canEda || o.alwaysShowEdaButton);
      const edaBtn = showEda
        ? '<button type="button" class="btn btn-xs btn-eda-jump"' + edaId +
          ' data-entity-action="eda"' +
          dataAttrs +
          (canEda ? '' : ' disabled') +
          ' title="' + esc(edaTitle) + '">' + esc(edaLabel) + '</button>'
        : '';

      let waiveHtml = '';
      if (o.showWaive !== false && typeof WaiverPopover !== 'undefined' && WaiverPopover) {
        const wTarget = o.waiverTarget || WaiverPopover.resolveWaiverTarget(entity.raw, entity.kind, {
          net: entity.net,
          netList: entity.netList,
          refdes: entity.refdes,
        });
        if (wTarget && wTarget.rule_id) {
          const matchedWaiver = o.matchedWaiver !== undefined ? o.matchedWaiver : WaiverPopover.matchWaiver(wTarget);
          const rawSev = typeof normalizeSeverity === 'function'
            ? normalizeSeverity(entity.raw && entity.raw.severity_level, entity.severity)
            : String(entity.severity || '');
          if (matchedWaiver) {
            waiveHtml = WaiverPopover.renderWaivedBadge(matchedWaiver);
          } else if (rawSev !== 'ok' || o.allowWaivePassed) {
            waiveHtml = '<button type="button" class="btn btn-xs btn-waive"' +
              ' data-entity-action="waive"' +
              ' data-waive-rule="' + esc(wTarget.rule_id) + '"' +
              ' data-waive-scope="' + esc(wTarget.scope || '*') + '"' +
              ' aria-expanded="false"' +
              dataAttrs +
              ' title="为此发现添加签核豁免">豁免…</button>';
          }
        }
      }

      const extraHtml = o.extraHtml || '';
      if (o.nowrap) return previewBtn + edaBtn + waiveHtml + extraHtml;
      const wrapClass = o.wrapClass || 'entity-actions';
      return '<div class="' + wrapClass + '">' + previewBtn + edaBtn + waiveHtml + extraHtml + '</div>';
    }

    function bindList(container, resolveEntity, opts) {
      if (!container || typeof container.addEventListener !== 'function' || typeof resolveEntity !== 'function') {
        return () => {};
      }
      const o = opts || {};
      const rowSelector = o.rowSelector || 'tr.row-clickable, [data-entity-row]';
      const ignoreClick = o.ignoreClick || 'button, input, select, textarea, a, details, summary, label';
      const ignoreDblClick = o.ignoreDblClick || 'button, input, select, textarea, a, details, summary, label';

      const isIgnoredInsideRow = (target, row, selector) => {
        if (!target || !target.closest) return false;
        const hit = target.closest(selector);
        if (!hit) return false;
        if (!row) return true;
        return hit !== row && row.contains(hit);
      };

      const onClick = (ev) => {
        const actionBtn = ev.target && ev.target.closest ? ev.target.closest('[data-entity-action]') : null;
        if (actionBtn && container.contains(actionBtn)) {
          const row = actionBtn.closest(rowSelector);
          const entity = resolveEntity(row || actionBtn, actionBtn);
          if (!entity) return;
          ev.stopPropagation();
          if (actionBtn.disabled) return;
          const act = actionBtn.getAttribute('data-entity-action');
          if (act === 'waive') {
            if (typeof WaiverPopover !== 'undefined' && WaiverPopover && typeof WaiverPopover.openPopover === 'function') {
              const target = WaiverPopover.resolveWaiverTarget(entity.raw, entity.kind, {
                ruleId: actionBtn.getAttribute('data-waive-rule') || '',
                scope: actionBtn.getAttribute('data-waive-scope') || '',
                net: entity.net,
                netList: entity.netList,
                refdes: entity.refdes,
              });
              WaiverPopover.openPopover(actionBtn, target, {
                source: 'physics_table_waiver',
                onSaved: () => {
                  if (typeof o.onWaiverSaved === 'function') o.onWaiverSaved(entity, row);
                  else if (typeof renderRightPane === 'function') renderRightPane();
                },
              });
            }
            return;
          }
          if (act === 'eda') {
            if (typeof o.onBeforeAction === 'function') o.onBeforeAction('eda', entity, row);
            locateInEdaAction(entity);
          } else {
            if (typeof o.onBeforeAction === 'function') o.onBeforeAction('preview', entity, row);
            preview(entity);
          }
          return;
        }
        const row = ev.target && ev.target.closest ? ev.target.closest(rowSelector) : null;
        if (!row || !container.contains(row)) return;
        if (isIgnoredInsideRow(ev.target, row, ignoreClick)) return;
        const entity = resolveEntity(row, null);
        if (!entity) return;
        if (typeof o.onBeforeAction === 'function') o.onBeforeAction('preview', entity, row);
        preview(entity);
      };

      const onDblClick = (ev) => {
        const row = ev.target && ev.target.closest ? ev.target.closest(rowSelector) : null;
        if (!row || !container.contains(row)) return;
        if (isIgnoredInsideRow(ev.target, row, ignoreDblClick)) return;
        const entity = resolveEntity(row, null);
        if (!entity) return;
        // Double-click on a list/suggestion row ALWAYS stays inside internal preview canvas (never hijacks to EDA).
        if (typeof o.onBeforeAction === 'function') o.onBeforeAction('preview_tight', entity, row);
        preview(entity, { tightZoom: true });
      };

      const onKeyDown = (ev) => {
        if (ev.key !== 'Enter' && ev.key !== ' ') return;
        const row = ev.target && ev.target.closest ? ev.target.closest(rowSelector) : null;
        if (!row || row !== ev.target || !container.contains(row)) return;
        const entity = resolveEntity(row, null);
        if (!entity) return;
        ev.preventDefault();
        if (!ev.repeat) {
          if (typeof o.onBeforeAction === 'function') o.onBeforeAction('preview', entity, row);
          preview(entity);
        }
      };

      container.addEventListener('click', onClick);
      container.addEventListener('dblclick', onDblClick);
      container.addEventListener('keydown', onKeyDown);
      return () => {
        container.removeEventListener('click', onClick);
        container.removeEventListener('dblclick', onDblClick);
        container.removeEventListener('keydown', onKeyDown);
      };
    }

    function bindActionContainer(container, entity, opts) {
      if (!container || !entity || typeof container.querySelectorAll !== 'function') return;
      const o = opts || {};
      container.querySelectorAll('[data-entity-action]').forEach((btn) => {
        if (btn.dataset && btn.dataset.entityBound === '1') return;
        if (btn.dataset) btn.dataset.entityBound = '1';
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          if (btn.disabled) return;
          const act = btn.getAttribute('data-entity-action');
          if (act === 'eda') {
            if (typeof o.onBeforeAction === 'function') o.onBeforeAction('eda', entity);
            locateInEdaAction(entity);
          } else {
            if (typeof o.onBeforeAction === 'function') o.onBeforeAction('preview', entity);
            preview(entity);
          }
        });
      });
    }

    return {
      preview,
      locateInEda: locateInEdaAction,
      renderActionButtons,
      bindList,
      bindActionContainer,
    };
  })();
