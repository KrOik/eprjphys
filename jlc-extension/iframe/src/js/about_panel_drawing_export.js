  // ===== About Workbench: 2D Panel Geometry Memoization, Wireframe & CAD/CAM Exporters =====
  const AboutPanelDrawingExport = (() => {
    const MAX_GEOM_PER_MODEL = 16;
    let geomCacheByModel = new WeakMap();
    let wireframeSvgCache = new WeakMap();

    function clearCache() {
      geomCacheByModel = new WeakMap();
      wireframeSvgCache = new WeakMap();
    }

    function passesHeightFilter(item, clearanceHeightMm) {
      if (item.exemptFromHeightFilter || item.cat === 'hole' || item.cat === 'led') return true;
      if (item.heightMm == null || !Number.isFinite(item.heightMm)) return true;
      if (clearanceHeightMm <= 0) return true;
      return item.heightMm + 1e-6 >= clearanceHeightMm;
    }

    function clipSegmentToRect(ax, ay, bx, by, rx0, ry0, rx1, ry1) {
      const dx = bx - ax;
      const dy = by - ay;
      const p = [-dx, dx, -dy, dy];
      const q = [ax - rx0, rx1 - ax, ay - ry0, ry1 - ay];
      let u0 = 0;
      let u1 = 1;
      for (let i = 0; i < 4; i += 1) {
        if (Math.abs(p[i]) < 1e-12) {
          if (q[i] <= 1e-9) return null;
        } else {
          const t = q[i] / p[i];
          if (p[i] < 0) {
            if (t > u1) return null;
            if (t > u0) u0 = t;
          } else {
            if (t < u0) return null;
            if (t < u1) u1 = t;
          }
        }
      }
      if (u1 - u0 <= 1e-7) return null;
      return [u0, u1];
    }

    function pointStrictlyInsideRect(pt, rx0, ry0, rx1, ry1) {
      return pt[0] > rx0 + 1e-6 && pt[0] < rx1 - 1e-6 && pt[1] > ry0 + 1e-6 && pt[1] < ry1 - 1e-6;
    }

    function rectCwParam(rx0, ry0, rx1, ry1, pt) {
      const clampNum = AboutGeometryUtils.clampNum;
      const w = Math.max(1e-6, rx1 - rx0);
      const h = Math.max(1e-6, ry1 - ry0);
      const faces = [
        { d: Math.abs(pt[1] - ry1), t: 0 + clampNum((pt[0] - rx0) / w, 0, 1) },
        { d: Math.abs(pt[0] - rx1), t: 1 + clampNum((ry1 - pt[1]) / h, 0, 1) },
        { d: Math.abs(pt[1] - ry0), t: 2 + clampNum((rx1 - pt[0]) / w, 0, 1) },
        { d: Math.abs(pt[0] - rx0), t: 3 + clampNum((pt[1] - ry0) / h, 0, 1) },
      ];
      faces.sort((a, b) => a.d - b.d);
      return faces[0].t;
    }

    function cwInnerCornersBetween(rx0, ry0, rx1, ry1, pEnter, pExit) {
      const corners = [
        [rx0, ry1],
        [rx1, ry1],
        [rx1, ry0],
        [rx0, ry0],
      ];
      const t0 = rectCwParam(rx0, ry0, rx1, ry1, pEnter);
      let t1 = rectCwParam(rx0, ry0, rx1, ry1, pExit);
      if (t1 <= t0 + 1e-6) t1 += 4;
      const kStart = Math.ceil(t0 + 1e-6);
      const kEnd = Math.floor(t1 - 1e-6);
      const res = [];
      for (let k = kStart; k <= kEnd; k += 1) {
        res.push(corners[((k % 4) + 4) % 4]);
      }
      return res;
    }

    function mergeEdgeNotchesForCarving(edgeNotches, boardW, boardH) {
      if (!Array.isArray(edgeNotches) || edgeNotches.length <= 1) return edgeNotches || [];
      const buckets = { left: [], right: [], bottom: [], top: [] };
      for (let i = 0; i < edgeNotches.length; i += 1) {
        const n = edgeNotches[i];
        const dists = [
          { edge: 'left', d: n.panelX - n.effW * 0.5 },
          { edge: 'right', d: (boardW - n.panelX) - n.effW * 0.5 },
          { edge: 'bottom', d: n.panelY - n.effH * 0.5 },
          { edge: 'top', d: (boardH - n.panelY) - n.effH * 0.5 },
        ];
        dists.sort((a, b) => a.d - b.d);
        const edge = dists[0].edge;
        const isVertEdge = (edge === 'left' || edge === 'right');
        const s0 = isVertEdge ? (n.panelY - n.effH * 0.5) : (n.panelX - n.effW * 0.5);
        const s1 = isVertEdge ? (n.panelY + n.effH * 0.5) : (n.panelX + n.effW * 0.5);
        const inner = edge === 'left' ? (n.panelX + n.effW * 0.5)
          : (edge === 'right' ? (boardW - (n.panelX - n.effW * 0.5))
          : (edge === 'bottom' ? (n.panelY + n.effH * 0.5)
          : (boardH - (n.panelY - n.effH * 0.5))));
        buckets[edge].push({ edge, s0, s1, inner, raw: n });
      }

      const merged = [];
      const edgeKeys = ['left', 'right', 'bottom', 'top'];
      for (let ei = 0; ei < edgeKeys.length; ei += 1) {
        const edge = edgeKeys[ei];
        const list = buckets[edge];
        if (!list.length) continue;
        list.sort((a, b) => a.s0 - b.s0);
        let cur = list[0];
        for (let k = 1; k < list.length; k += 1) {
          const nxt = list[k];
          if (nxt.s0 <= cur.s1 + 0.35) {
            cur = {
              edge,
              s0: Math.min(cur.s0, nxt.s0),
              s1: Math.max(cur.s1, nxt.s1),
              inner: Math.max(cur.inner, nxt.inner),
              raw: {
                id: cur.raw.id + '+' + nxt.raw.id,
                ref: cur.raw.ref + '+' + nxt.raw.ref,
              },
            };
          } else {
            merged.push(cur);
            cur = nxt;
          }
        }
        merged.push(cur);
      }

      return merged.map((m) => {
        const span = Math.max(1.0, m.s1 - m.s0);
        const mid = (m.s0 + m.s1) * 0.5;
        const depth = Math.max(1.0, m.inner);
        if (m.edge === 'left') {
          return { id: m.raw.id, ref: m.raw.ref, panelX: depth * 0.5, panelY: mid, effW: depth, effH: span };
        }
        if (m.edge === 'right') {
          return { id: m.raw.id, ref: m.raw.ref, panelX: boardW - depth * 0.5, panelY: mid, effW: depth, effH: span };
        }
        if (m.edge === 'bottom') {
          return { id: m.raw.id, ref: m.raw.ref, panelX: mid, panelY: depth * 0.5, effW: span, effH: depth };
        }
        return { id: m.raw.id, ref: m.raw.ref, panelX: mid, panelY: boardH - depth * 0.5, effW: span, effH: depth };
      });
    }

    function carveOneEdgeNotch(polyCCW, notch, boardW, boardH) {
      const clampNum = AboutGeometryUtils.clampNum;
      const dedupePolygon = AboutGeometryUtils.dedupePolygon;
      const ensureCCW = AboutGeometryUtils.ensureCCW;
      if (!Array.isArray(polyCCW) || polyCCW.length < 3) {
        return { poly: polyCCW, throat: null };
      }
      const px = notch.panelX;
      const py = notch.panelY;
      const ew = notch.effW;
      const eh = notch.effH;

      const dists = [
        { edge: 'left', d: px - ew * 0.5 },
        { edge: 'right', d: (boardW - px) - ew * 0.5 },
        { edge: 'bottom', d: py - eh * 0.5 },
        { edge: 'top', d: (boardH - py) - eh * 0.5 },
      ];
      dists.sort((a, b) => a.d - b.d);
      const edge = dists[0].edge;
      const OUT_PAD = 6.0;
      let rx0;
      let ry0;
      let rx1;
      let ry1;
      if (edge === 'left') {
        rx0 = -OUT_PAD;
        rx1 = clampNum(px + ew * 0.5, 1.0, Math.max(1.2, boardW - 0.8));
        ry0 = clampNum(py - eh * 0.5, 0.3, Math.max(0.5, boardH - 1.0));
        ry1 = clampNum(py + eh * 0.5, Math.min(boardH - 0.3, ry0 + 1.0), Math.max(1.0, boardH - 0.3));
      } else if (edge === 'right') {
        rx0 = clampNum(px - ew * 0.5, 0.8, Math.max(1.0, boardW - 1.0));
        rx1 = boardW + OUT_PAD;
        ry0 = clampNum(py - eh * 0.5, 0.3, Math.max(0.5, boardH - 1.0));
        ry1 = clampNum(py + eh * 0.5, Math.min(boardH - 0.3, ry0 + 1.0), Math.max(1.0, boardH - 0.3));
      } else if (edge === 'bottom') {
        rx0 = clampNum(px - ew * 0.5, 0.3, Math.max(0.5, boardW - 1.0));
        rx1 = clampNum(px + ew * 0.5, Math.min(boardW - 0.3, rx0 + 1.0), Math.max(1.0, boardW - 0.3));
        ry0 = -OUT_PAD;
        ry1 = clampNum(py + eh * 0.5, 1.0, Math.max(1.2, boardH - 0.8));
      } else {
        rx0 = clampNum(px - ew * 0.5, 0.3, Math.max(0.5, boardW - 1.0));
        rx1 = clampNum(px + ew * 0.5, Math.min(boardW - 0.3, rx0 + 1.0), Math.max(1.0, boardW - 0.3));
        ry0 = clampNum(py - eh * 0.5, 0.8, Math.max(1.0, boardH - 1.0));
        ry1 = boardH + OUT_PAD;
      }

      let startIdx = -1;
      for (let s = 0; s < polyCCW.length; s += 1) {
        if (!pointStrictlyInsideRect(polyCCW[s], rx0, ry0, rx1, ry1)) {
          startIdx = s;
          break;
        }
      }
      if (startIdx < 0) return { poly: polyCCW, throat: null };

      const ordered = [];
      for (let j = 0; j < polyCCW.length; j += 1) {
        ordered.push(polyCCW[(startIdx + j) % polyCCW.length]);
      }

      const out = [];
      let pendingEnter = null;
      let throat = null;

      for (let i = 0; i < ordered.length; i += 1) {
        const a = ordered[i];
        const b = ordered[(i + 1) % ordered.length];
        const aIn = pointStrictlyInsideRect(a, rx0, ry0, rx1, ry1);
        const clip = clipSegmentToRect(a[0], a[1], b[0], b[1], rx0, ry0, rx1, ry1);

        if (!clip) {
          if (!aIn) out.push(a);
          continue;
        }

        const u0 = clip[0];
        const u1 = clip[1];
        if (!aIn) {
          out.push(a);
        }
        if (u0 > 1e-7 || (!aIn && !pendingEnter)) {
          const pEnter = [a[0] + (b[0] - a[0]) * u0, a[1] + (b[1] - a[1]) * u0];
          out.push(pEnter);
          pendingEnter = pEnter;
        }
        if (u1 < 1 - 1e-7 && pendingEnter) {
          const pExit = [a[0] + (b[0] - a[0]) * u1, a[1] + (b[1] - a[1]) * u1];
          const innerCorners = cwInnerCornersBetween(rx0, ry0, rx1, ry1, pendingEnter, pExit);
          for (let ci = 0; ci < innerCorners.length; ci += 1) {
            out.push(innerCorners[ci]);
          }
          out.push(pExit);
          throat = {
            id: notch.id,
            ref: notch.ref,
            edge,
            points: [pendingEnter].concat(innerCorners, [pExit]),
            ghostBox: [px - ew * 0.5, py - eh * 0.5, px + ew * 0.5, py + eh * 0.5],
          };
          pendingEnter = null;
        }
      }

      const cleaned = dedupePolygon(out, 1e-4);
      if (cleaned.length < 3) return { poly: polyCCW, throat: null };
      return { poly: ensureCCW(cleaned), throat };
    }

    function buildSlotPolygon(cx, cy, w, h, arcSegments) {
      const segs = arcSegments || 16;
      const pts = [];
      if (w >= h) {
        const r = h * 0.5;
        const dx = (w - h) * 0.5;
        for (let i = 0; i <= segs; i += 1) {
          const theta = -Math.PI * 0.5 + (Math.PI * i) / segs;
          pts.push([cx + dx + r * Math.cos(theta), cy + r * Math.sin(theta)]);
        }
        for (let i = 0; i <= segs; i += 1) {
          const theta = Math.PI * 0.5 + (Math.PI * i) / segs;
          pts.push([cx - dx + r * Math.cos(theta), cy + r * Math.sin(theta)]);
        }
      } else {
        const rv = w * 0.5;
        const dy = (h - w) * 0.5;
        for (let i = 0; i <= segs; i += 1) {
          const theta = (Math.PI * i) / segs;
          pts.push([cx + rv * Math.cos(theta), cy + dy + rv * Math.sin(theta)]);
        }
        for (let i = 0; i <= segs; i += 1) {
          const theta = Math.PI + (Math.PI * i) / segs;
          pts.push([cx + rv * Math.cos(theta), cy - dy + rv * Math.sin(theta)]);
        }
      }
      return AboutGeometryUtils.dedupePolygon(pts, 1e-5);
    }

    function formatCutoutSizeDisplay(c) {
      if (c.shape === 'circle') return 'Ø' + c.effD.toFixed(2) + ' mm';
      if (c.shape === 'slot') return '槽 ' + c.effW.toFixed(2) + ' × ' + c.effH.toFixed(2) + ' mm · ' + c.slotAngleDeg.toFixed(1) + '°';
      if (c.shape === 'notch') return '豁口 ' + c.effW.toFixed(2) + ' × ' + c.effH.toFixed(2);
      return c.effW.toFixed(2) + ' × ' + c.effH.toFixed(2) + ' mm';
    }

    function formatCutoutSizeCsv(c) {
      if (c.shape === 'circle') return 'D' + c.effD.toFixed(2);
      return c.effW.toFixed(2) + 'x' + c.effH.toFixed(2);
    }

    function buildGeometryCacheKey(side, origin, tol, clearH, enabledCats, rowOverrides, overridesRev) {
      const ec = enabledCats || {};
      const catsKey = [
        ec.button ? '1' : '0',
        ec.led ? '1' : '0',
        ec.switch ? '1' : '0',
        ec.connector ? '1' : '0',
        ec.hole ? '1' : '0',
      ].join('');
      let ovKey = '';
      if (overridesRev != null) {
        ovKey = 'r:' + String(overridesRev);
      } else if (rowOverrides && typeof rowOverrides === 'object') {
        const keys = Object.keys(rowOverrides).sort();
        const parts = [];
        for (let i = 0; i < keys.length; i += 1) {
          const k = keys[i];
          const v = rowOverrides[k];
          if (!v) continue;
          parts.push(k + ':' + (typeof v.enabled === 'boolean' ? (v.enabled ? '1' : '0') : '') + ':' + (v.shape || ''));
        }
        ovKey = parts.join(',');
      }
      return [
        side,
        origin,
        tol.toFixed(4),
        clearH.toFixed(4),
        catsKey,
        ovKey,
      ].join('|');
    }

    function computePanelGeometry(model, config) {
      const clampNum = AboutGeometryUtils.clampNum;
      const roundN = AboutGeometryUtils.roundN;
      const ensureCCW = AboutGeometryUtils.ensureCCW;
      const CAT_NAMES = AboutPanelDrawingCutouts.CAT_NAMES;
      const SHAPE_NAMES = AboutPanelDrawingCutouts.SHAPE_NAMES;

      const cfg = (config && typeof config === 'object') ? config : {};
      const side = (cfg.side === 'bottom' || cfg.side === 'top') ? cfg.side : 'top';
      const origin = (cfg.origin === 'center' || cfg.origin === 'bottom-left') ? cfg.origin : 'bottom-left';
      const tol = clampNum(cfg.toleranceMm !== undefined ? cfg.toleranceMm : 0.2, 0, 0.5);
      const clearH = clampNum(cfg.clearanceHeightMm !== undefined ? cfg.clearanceHeightMm : 2.0, 0, 20);
      const enabledCats = cfg.enabledCats || {
        button: true,
        led: true,
        switch: true,
        connector: true,
        hole: true,
      };
      const rowOverrides = cfg.rowOverrides || Object.create(null);

      if (!model) {
        return {
          hasBoard: false,
          boardName: '未加载板卡',
          side,
          origin,
          toleranceMm: tol,
          clearanceHeightMm: clearH,
          widthMm: 0,
          heightMm: 0,
          originOffset: [0, 0],
          stampText: '',
          stampTextCn: '',
          rawOutline: [],
          notchedOutline: [],
          notchThroats: [],
          candidateRows: [],
          activeCutouts: [],
          interiorCutouts: [],
          edgeNotches: [],
        };
      }

      const cacheKey = buildGeometryCacheKey(side, origin, tol, clearH, enabledCats, rowOverrides, cfg.overridesRev);
      let modelCache = geomCacheByModel.get(model);
      if (modelCache) {
        const hit = modelCache.get(cacheKey);
        if (hit) {
          modelCache.delete(cacheKey);
          modelCache.set(cacheKey, hit);
          return hit;
        }
      }

      const W = model.widthMm;
      const H = model.heightMm;
      const ox = origin === 'center' ? W * 0.5 : 0;
      const oy = origin === 'center' ? H * 0.5 : 0;

      const baseOutline = side === 'bottom'
        ? ensureCCW(model.exteriorLocal.map((p) => [W - p[0], p[1]]))
        : ensureCCW(model.exteriorLocal.slice());

      const candidateRows = [];
      const activeCutouts = [];
      const interiorCutouts = [];
      const edgeNotches = [];

      for (let i = 0; i < model.cutouts.length; i += 1) {
        const item = model.cutouts[i];
        if (item.side !== side && item.side !== 'both') continue;
        if (!enabledCats[item.cat]) continue;
        if (!passesHeightFilter(item, clearH)) continue;

        const ov = rowOverrides[item.id] || null;
        const shape = (ov && ov.shape && SHAPE_NAMES[ov.shape]) ? ov.shape : item.defaultShape;
        const defChecked = item.defaultChecked !== false;
        const rowChecked = (ov && typeof ov.enabled === 'boolean') ? ov.enabled : defChecked;

        const effTol = (item.cat === 'hole' || item.applyTolerance === false) ? 0 : tol;
        const panelX = side === 'bottom' ? (W - item.localX) : item.localX;
        const panelY = item.localY;
        const coordX = roundN(panelX - ox, 3);
        const coordY = roundN(panelY - oy, 3);

        const effD = roundN(item.baseD + effTol * 2, 3);
        let effW = roundN(item.baseW + effTol * 2, 3);
        const effH = roundN(item.baseH + effTol * 2, 3);
        const drillSlot = shape === 'slot' ? item.drillSlot : null;
        if (shape === 'slot' && !drillSlot && Math.abs(effW - effH) < 0.35) {
          effW = roundN(effW + 1.2, 3);
        }
        const slotOutline = drillSlot
          ? ensureCCW(side === 'bottom' ? drillSlot.outline.map(([x, y]) => [W - x, y]) : drillSlot.outline)
          : null;
        let slotAngleDeg = drillSlot ? drillSlot.angleDeg : (effW >= effH ? 0 : 90);
        if (side === 'bottom' && slotAngleDeg && slotAngleDeg !== 90) slotAngleDeg = -slotAngleDeg;

        const rowObj = {
          id: item.id,
          ref: item.ref,
          cat: item.cat,
          catLabel: CAT_NAMES[item.cat] || item.cat,
          side: item.side,
          activeSideLabel: side === 'bottom' ? '背板' : '顶板',
          shape,
          shapeLabel: SHAPE_NAMES[shape] || '矩形',
          enabled: rowChecked,
          panelX: roundN(panelX, 3),
          panelY: roundN(panelY, 3),
          coordX,
          coordY,
          effTol,
          effD,
          effR: roundN(effD * 0.5, 4),
          effW,
          effH,
          slotOutline,
          slotAngleDeg,
          topExtent: slotOutline
            ? slotOutline.reduce((max, p) => Math.max(max, p[1] - panelY), 0)
            : (shape === 'circle' ? effD : effH) * 0.5,
          heightMm: item.heightMm,
          heightLabel: item.cat === 'hole' ? '贯穿' : (item.cat === 'led' ? '透光' : ((item.heightMm || 0).toFixed(1) + ' mm')),
          isEdgeOverhang: item.isEdgeOverhang,
          desc: item.desc,
          sizeDisplay: '',
          sizeCsv: '',
        };
        rowObj.sizeDisplay = formatCutoutSizeDisplay(rowObj);
        rowObj.sizeCsv = formatCutoutSizeCsv(rowObj);

        candidateRows.push(rowObj);
        if (rowObj.enabled) {
          activeCutouts.push(rowObj);
          if (rowObj.shape === 'notch') {
            edgeNotches.push(rowObj);
          } else {
            interiorCutouts.push(rowObj);
          }
        }
      }

      let notchedOutline = baseOutline;
      const notchThroats = [];
      const carvingNotches = mergeEdgeNotchesForCarving(edgeNotches, W, H);
      for (let ni = 0; ni < carvingNotches.length; ni += 1) {
        const carved = carveOneEdgeNotch(notchedOutline, carvingNotches[ni], W, H);
        notchedOutline = carved.poly;
        if (carved.throat) {
          notchThroats.push(carved.throat);
        }
      }

      const geom = {
        hasBoard: true,
        boardName: model.boardName,
        side,
        origin,
        toleranceMm: tol,
        clearanceHeightMm: clearH,
        widthMm: W,
        heightMm: H,
        originOffset: [ox, oy],
        stampText: side === 'bottom'
          ? '[BOTTOM PANEL - MIRROR / EXTERIOR VIEW / X-MIRRORED]'
          : '[TOP PANEL - EXTERIOR VIEW]',
        stampTextCn: side === 'bottom'
          ? 'BOTTOM PANEL - MIRROR (背面视图 · 左右镜像)'
          : 'TOP PANEL (正面视图)',
        rawOutline: baseOutline,
        notchedOutline,
        notchThroats,
        candidateRows,
        activeCutouts,
        interiorCutouts,
        edgeNotches,
      };

      if (!modelCache) {
        modelCache = new Map();
        geomCacheByModel.set(model, modelCache);
      }
      if (modelCache.size >= MAX_GEOM_PER_MODEL) {
        const oldestKey = modelCache.keys().next().value;
        if (oldestKey !== undefined) modelCache.delete(oldestKey);
      }
      modelCache.set(cacheKey, geom);
      return geom;
    }

    // 1. AutoCAD R12 (AC1009) ASCII DXF Generator
    function generateDXF(geom) {
      if (!geom || !geom.hasBoard) return '';
      const sanitizeAsciiText = AboutGeometryUtils.sanitizeAsciiText;
      const ox = geom.originOffset[0];
      const oy = geom.originOffset[1];
      const W = geom.widthMm;
      const H = geom.heightMm;
      const minExtX = -ox - 8;
      const minExtY = -oy - 10;
      const maxExtX = (W - ox) + 12;
      const maxExtY = (H - oy) + 10;

      const lines = [];
      function pushPair(code, val) {
        lines.push(String(code));
        lines.push(String(val));
      }
      function fmtDxfNum(n) {
        return Number(n || 0).toFixed(4);
      }

      pushPair(0, 'SECTION');
      pushPair(2, 'HEADER');
      pushPair(9, '$ACADVER');
      pushPair(1, 'AC1009');
      pushPair(9, '$INSUNITS');
      pushPair(70, 4);
      pushPair(9, '$MEASUREMENT');
      pushPair(70, 1);
      pushPair(9, '$EXTMIN');
      pushPair(10, fmtDxfNum(minExtX));
      pushPair(20, fmtDxfNum(minExtY));
      pushPair(30, '0.0000');
      pushPair(9, '$EXTMAX');
      pushPair(10, fmtDxfNum(maxExtX));
      pushPair(20, fmtDxfNum(maxExtY));
      pushPair(30, '0.0000');
      pushPair(0, 'ENDSEC');

      pushPair(0, 'SECTION');
      pushPair(2, 'TABLES');

      pushPair(0, 'TABLE');
      pushPair(2, 'LTYPE');
      pushPair(70, 1);
      pushPair(0, 'LTYPE');
      pushPair(2, 'CONTINUOUS');
      pushPair(70, 0);
      pushPair(3, 'Solid line');
      pushPair(72, 65);
      pushPair(73, 0);
      pushPair(40, '0.0');
      pushPair(0, 'ENDTAB');

      const dxfLayers = [
        { name: 'OUTLINE', color: 7 },
        { name: 'CUTOUTS', color: 1 },
        { name: 'EDGE_NOTCHES', color: 5 },
        { name: 'LABELS', color: 2 },
        { name: 'DIMENSIONS', color: 6 },
      ];
      pushPair(0, 'TABLE');
      pushPair(2, 'LAYER');
      pushPair(70, dxfLayers.length);
      for (let li = 0; li < dxfLayers.length; li += 1) {
        pushPair(0, 'LAYER');
        pushPair(2, dxfLayers[li].name);
        pushPair(70, 0);
        pushPair(62, dxfLayers[li].color);
        pushPair(6, 'CONTINUOUS');
      }
      pushPair(0, 'ENDTAB');

      pushPair(0, 'TABLE');
      pushPair(2, 'STYLE');
      pushPair(70, 1);
      pushPair(0, 'STYLE');
      pushPair(2, 'STANDARD');
      pushPair(70, 0);
      pushPair(40, '0.0');
      pushPair(41, '1.0');
      pushPair(50, '0.0');
      pushPair(71, 0);
      pushPair(42, '2.0');
      pushPair(3, 'txt');
      pushPair(4, '');
      pushPair(0, 'ENDTAB');

      pushPair(0, 'ENDSEC');

      pushPair(0, 'SECTION');
      pushPair(2, 'BLOCKS');
      pushPair(0, 'ENDSEC');

      pushPair(0, 'SECTION');
      pushPair(2, 'ENTITIES');

      function emitClosedPolyline(layerName, ptsPanel) {
        if (!Array.isArray(ptsPanel) || ptsPanel.length < 3) return;
        pushPair(0, 'POLYLINE');
        pushPair(8, layerName);
        pushPair(66, 1);
        pushPair(10, '0.0000');
        pushPair(20, '0.0000');
        pushPair(30, '0.0000');
        pushPair(70, 1);
        for (let k = 0; k < ptsPanel.length; k += 1) {
          pushPair(0, 'VERTEX');
          pushPair(8, layerName);
          pushPair(10, fmtDxfNum(ptsPanel[k][0] - ox));
          pushPair(20, fmtDxfNum(ptsPanel[k][1] - oy));
          pushPair(30, '0.0000');
        }
        pushPair(0, 'SEQEND');
        pushPair(8, layerName);
      }

      function emitLine(layerName, x1, y1, x2, y2) {
        pushPair(0, 'LINE');
        pushPair(8, layerName);
        pushPair(10, fmtDxfNum(x1));
        pushPair(20, fmtDxfNum(y1));
        pushPair(30, '0.0000');
        pushPair(11, fmtDxfNum(x2));
        pushPair(21, fmtDxfNum(y2));
        pushPair(31, '0.0000');
      }

      function emitText(layerName, x, y, height, str) {
        const safe = sanitizeAsciiText(str);
        if (!safe) return;
        pushPair(0, 'TEXT');
        pushPair(8, layerName);
        pushPair(10, fmtDxfNum(x));
        pushPair(20, fmtDxfNum(y));
        pushPair(30, '0.0000');
        pushPair(40, fmtDxfNum(height));
        pushPair(1, safe);
        pushPair(7, 'STANDARD');
      }

      emitClosedPolyline('OUTLINE', geom.notchedOutline);

      for (let ni = 0; ni < geom.edgeNotches.length; ni += 1) {
        const en = geom.edgeNotches[ni];
        emitLine('EDGE_NOTCHES', en.coordX - 0.8, en.coordY, en.coordX + 0.8, en.coordY);
        emitLine('EDGE_NOTCHES', en.coordX, en.coordY - 0.8, en.coordX, en.coordY + 0.8);
        emitText('LABELS', en.coordX - 1.5, en.coordY + 1.1, 1.3, en.ref + ' NOTCH ' + en.sizeCsv);
      }

      for (let ci = 0; ci < geom.interiorCutouts.length; ci += 1) {
        const c = geom.interiorCutouts[ci];
        if (c.shape === 'circle') {
          pushPair(0, 'CIRCLE');
          pushPair(8, 'CUTOUTS');
          pushPair(10, fmtDxfNum(c.coordX));
          pushPair(20, fmtDxfNum(c.coordY));
          pushPair(30, '0.0000');
          pushPair(40, fmtDxfNum(c.effR));
        } else if (c.shape === 'slot') {
          emitClosedPolyline('CUTOUTS', c.slotOutline || buildSlotPolygon(c.panelX, c.panelY, c.effW, c.effH, 16));
        } else {
          const x0 = c.panelX - c.effW * 0.5;
          const y0 = c.panelY - c.effH * 0.5;
          const x1 = c.panelX + c.effW * 0.5;
          const y1 = c.panelY + c.effH * 0.5;
          emitClosedPolyline('CUTOUTS', [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]);
        }
        emitText('LABELS', c.coordX + 0.6, c.coordY + 0.6, 1.2, c.ref + ' ' + c.sizeCsv);
      }

      const leftX = -ox;
      const rightX = W - ox;
      const botY = -oy;
      const topY = H - oy;
      const dimY = topY + 4.0;
      const dimX = rightX + 4.0;

      emitLine('DIMENSIONS', leftX, topY + 1.0, leftX, dimY + 1.0);
      emitLine('DIMENSIONS', rightX, topY + 1.0, rightX, dimY + 1.0);
      emitLine('DIMENSIONS', leftX, dimY, rightX, dimY);
      emitText('DIMENSIONS', (leftX + rightX) * 0.5 - 5.5, dimY + 0.8, 1.6, W.toFixed(2) + ' mm');

      emitLine('DIMENSIONS', rightX + 1.0, botY, dimX + 1.0, botY);
      emitLine('DIMENSIONS', rightX + 1.0, topY, dimX + 1.0, topY);
      emitLine('DIMENSIONS', dimX, botY, dimX, topY);
      emitText('DIMENSIONS', dimX + 1.0, (botY + topY) * 0.5 - 0.8, 1.6, H.toFixed(2) + ' mm');

      emitLine('DIMENSIONS', -1.2, 0, 1.2, 0);
      emitLine('DIMENSIONS', 0, -1.2, 0, 1.2);
      emitText('DIMENSIONS', 0.5, -2.0, 1.1, '(0,0)');

      const boardSafe = sanitizeAsciiText(geom.boardName) || 'BOARD';
      emitText(
        'LABELS',
        leftX,
        botY - 4.8,
        1.7,
        boardSafe + ' ' + geom.stampText + ' TOL:+' + geom.toleranceMm.toFixed(2) + 'mm'
      );

      pushPair(0, 'ENDSEC');
      pushPair(0, 'EOF');
      return lines.join('\n') + '\n';
    }

    // 2. 1:1 Physical Millimeter SVG (.svg) Generator (uses rgb() colors and scale(0.1) text >= 16)
    function generateSVG(geom) {
      if (!geom || !geom.hasBoard) return '';
      const escXml = AboutGeometryUtils.escXml;
      const W = geom.widthMm;
      const H = geom.heightMm;
      const ox = geom.originOffset[0];
      const oy = geom.originOffset[1];
      const padLeft = 12;
      const padTop = 13;
      const padRight = 18;
      const padBottom = 16;
      const totalW = W + padLeft + padRight;
      const totalH = H + padTop + padBottom;

      function sx(px) { return px; }
      function sy(py) { return H - py; }

      function polyToSvgPath(pts) {
        if (!pts || !pts.length) return '';
        const parts = [];
        for (let i = 0; i < pts.length; i += 1) {
          parts.push((i === 0 ? 'M ' : 'L ') + sx(pts[i][0]).toFixed(3) + ' ' + sy(pts[i][1]).toFixed(3));
        }
        parts.push('Z');
        return parts.join(' ');
      }

      function svgTextScaled(xMm, yMm, sizeMmTimes10, extraAttrs, content) {
        return (
          '    <text transform="translate(' + xMm.toFixed(3) + ' ' + yMm.toFixed(3) + ') scale(0.1)" font-size="' +
          String(sizeMmTimes10) + '"' + (extraAttrs ? (' ' + extraAttrs) : '') + '>' +
          escXml(content) + '</text>'
        );
      }

      const out = [];
      out.push('<?xml version="1.0" encoding="UTF-8"?>');
      out.push(
        '<svg xmlns="http://www.w3.org/2000/svg" width="' +
        totalW.toFixed(3) + 'mm" height="' +
        totalH.toFixed(3) + 'mm" viewBox="' +
        (-padLeft).toFixed(3) + ' ' + (-padTop).toFixed(3) + ' ' +
        totalW.toFixed(3) + ' ' + totalH.toFixed(3) + '">'
      );
      out.push('  <title>' + escXml(geom.boardName + ' - ' + geom.stampText) + '</title>');
      out.push('  <desc>1:1 Physical Millimeter Panel Drawing generated by EprjPhys</desc>');

      out.push('  <g id="OUTLINE" fill="none" stroke="rgb(17, 17, 17)" stroke-width="0.22" stroke-linejoin="round">');
      out.push('    <path d="' + polyToSvgPath(geom.notchedOutline) + '"/>');
      out.push('  </g>');

      out.push('  <g id="EDGE_NOTCHES" fill="none" stroke="rgb(9, 88, 217)" stroke-width="0.14" stroke-dasharray="0.8 0.6">');
      for (let ni = 0; ni < geom.edgeNotches.length; ni += 1) {
        const en = geom.edgeNotches[ni];
        const gx = sx(en.panelX) - en.effW * 0.5;
        const gy = sy(en.panelY) - en.effH * 0.5;
        out.push('    <rect x="' + gx.toFixed(3) + '" y="' + gy.toFixed(3) + '" width="' + en.effW.toFixed(3) + '" height="' + en.effH.toFixed(3) + '"/>');
      }
      out.push('  </g>');

      out.push('  <g id="CUTOUTS" fill="none" stroke="rgb(17, 17, 17)" stroke-width="0.18">');
      for (let ci = 0; ci < geom.interiorCutouts.length; ci += 1) {
        const c = geom.interiorCutouts[ci];
        const cxSvg = sx(c.panelX);
        const cySvg = sy(c.panelY);
        if (c.shape === 'circle') {
          out.push('    <circle cx="' + cxSvg.toFixed(3) + '" cy="' + cySvg.toFixed(3) + '" r="' + c.effR.toFixed(3) + '"/>');
        } else if (c.slotOutline) {
          out.push('    <path d="' + polyToSvgPath(c.slotOutline) + '"/>');
        } else if (c.shape === 'slot') {
          const rSlot = Math.min(c.effW, c.effH) * 0.5;
          out.push(
            '    <rect x="' + (cxSvg - c.effW * 0.5).toFixed(3) +
            '" y="' + (cySvg - c.effH * 0.5).toFixed(3) +
            '" width="' + c.effW.toFixed(3) +
            '" height="' + c.effH.toFixed(3) +
            '" rx="' + rSlot.toFixed(3) + '" ry="' + rSlot.toFixed(3) + '"/>'
          );
        } else {
          out.push(
            '    <rect x="' + (cxSvg - c.effW * 0.5).toFixed(3) +
            '" y="' + (cySvg - c.effH * 0.5).toFixed(3) +
            '" width="' + c.effW.toFixed(3) +
            '" height="' + c.effH.toFixed(3) + '"/>'
          );
        }
      }
      out.push('  </g>');

      const orgSvgX = sx(ox);
      const orgSvgY = sy(oy);
      out.push('  <g id="DIMENSIONS" fill="none" stroke="rgb(89, 89, 89)" stroke-width="0.12">');
      out.push('    <line x1="0" y1="-1.2" x2="0" y2="-5.8"/>');
      out.push('    <line x1="' + W.toFixed(3) + '" y1="-1.2" x2="' + W.toFixed(3) + '" y2="-5.8"/>');
      out.push('    <line x1="0" y1="-4.6" x2="' + W.toFixed(3) + '" y2="-4.6"/>');
      out.push('    <line x1="' + (W + 1.2).toFixed(3) + '" y1="0" x2="' + (W + 5.8).toFixed(3) + '" y2="0"/>');
      out.push('    <line x1="' + (W + 1.2).toFixed(3) + '" y1="' + H.toFixed(3) + '" x2="' + (W + 5.8).toFixed(3) + '" y2="' + H.toFixed(3) + '"/>');
      out.push('    <line x1="' + (W + 4.6).toFixed(3) + '" y1="0" x2="' + (W + 4.6).toFixed(3) + '" y2="' + H.toFixed(3) + '"/>');
      out.push('    <line x1="' + (orgSvgX - 1.6).toFixed(3) + '" y1="' + orgSvgY.toFixed(3) + '" x2="' + (orgSvgX + 1.6).toFixed(3) + '" y2="' + orgSvgY.toFixed(3) + '" stroke="rgb(9, 88, 217)" stroke-width="0.16"/>');
      out.push('    <line x1="' + orgSvgX.toFixed(3) + '" y1="' + (orgSvgY - 1.6).toFixed(3) + '" x2="' + orgSvgX.toFixed(3) + '" y2="' + (orgSvgY + 1.6).toFixed(3) + '" stroke="rgb(9, 88, 217)" stroke-width="0.16"/>');
      out.push('  </g>');

      out.push('  <g id="LABELS" font-family="Consolas, Microsoft YaHei, sans-serif" fill="rgb(38, 38, 38)">');
      out.push(svgTextScaled(W * 0.5, -5.6, 21, 'text-anchor="middle"', W.toFixed(2) + ' mm'));
      out.push(svgTextScaled(W + 5.8, H * 0.5 + 0.7, 21, '', H.toFixed(2) + ' mm'));
      out.push(svgTextScaled(orgSvgX + 0.8, orgSvgY - 0.8, 16, 'fill="rgb(9, 88, 217)"', '(0,0)'));

      for (let li = 0; li < geom.activeCutouts.length; li += 1) {
        const ac = geom.activeCutouts[li];
        const lxSvg = sx(ac.panelX);
        const lySvg = sy(ac.panelY);
        const dyLbl = -(ac.topExtent + 0.7);
        out.push(svgTextScaled(lxSvg, lySvg + dyLbl, 16, 'text-anchor="middle"', ac.ref + ' (' + ac.sizeCsv + ')'));
      }

      const stampColor = geom.side === 'bottom' ? 'rgb(173, 78, 0)' : 'rgb(24, 45, 65)';
      out.push(svgTextScaled(0, H + 5.2, 22, 'font-weight="bold" fill="' + stampColor + '"', geom.boardName + ' · ' + geom.stampTextCn));
      out.push(
        svgTextScaled(
          0,
          H + 8.4,
          18,
          'fill="rgb(89, 89, 89)"',
          '原点: ' + (geom.origin === 'center' ? '板中心 (0,0)' : '左下角 (0,0)') +
          ' | 割缝公差: +' + geom.toleranceMm.toFixed(2) + ' mm' +
          ' | 离板净空: >= ' + geom.clearanceHeightMm.toFixed(1) + ' mm'
        )
      );
      out.push('  </g>');
      out.push('</svg>');
      return out.join('\n') + '\n';
    }

    // 3. Pure JS Minimal Vector PDF 1.4 Generator
    function pdfEscapeText(str) {
      return AboutGeometryUtils.sanitizeAsciiText(str)
        .replace(/\\/g, '\\\\')
        .replace(/\(/g, '\\(')
        .replace(/\)/g, '\\)');
    }

    function generatePDF(geom) {
      if (!geom || !geom.hasBoard) return '';
      const sanitizeAsciiText = AboutGeometryUtils.sanitizeAsciiText;
      const PT_PER_MM = UnitUtils.PT_PER_MM;
      const W = geom.widthMm;
      const H = geom.heightMm;
      const ox = geom.originOffset[0];
      const oy = geom.originOffset[1];

      let pageWMm = 210;
      let pageHMm = 297;
      if (W > 164 && W <= 255 && H <= 155) {
        pageWMm = 297;
        pageHMm = 210;
      } else if (W > 164 || H > 210) {
        pageWMm = Math.max(210, Math.ceil(W + 56));
        pageHMm = Math.max(297, Math.ceil(H + 96));
      }

      const pageWPt = pageWMm * PT_PER_MM;
      const pageHPt = pageHMm * PT_PER_MM;
      const boardOriginXMm = (pageWMm - W) * 0.5;
      const boardOriginYMm = Math.max(76, pageHMm - H - 46);

      function ptX(panelXMm) { return ((boardOriginXMm + panelXMm) * PT_PER_MM).toFixed(3); }
      function ptY(panelYMm) { return ((boardOriginYMm + panelYMm) * PT_PER_MM).toFixed(3); }
      function pagePtX(mmX) { return (mmX * PT_PER_MM).toFixed(3); }
      function pagePtY(mmY) { return (mmY * PT_PER_MM).toFixed(3); }

      const cmds = [];
      function pushText(fontKey, sizePt, xPt, yPt, text) {
        const safe = pdfEscapeText(text);
        if (!safe) return;
        cmds.push('BT /' + fontKey + ' ' + sizePt.toFixed(2) + ' Tf ' + xPt + ' ' + yPt + ' Td (' + safe + ') Tj ET');
      }

      function pushCirclePath(cxMm, cyMm, rMm) {
        const k = 0.552284749831;
        const cx = (boardOriginXMm + cxMm) * PT_PER_MM;
        const cy = (boardOriginYMm + cyMm) * PT_PER_MM;
        const r = rMm * PT_PER_MM;
        const kr = k * r;
        cmds.push(
          (cx + r).toFixed(3) + ' ' + cy.toFixed(3) + ' m ' +
          (cx + r).toFixed(3) + ' ' + (cy + kr).toFixed(3) + ' ' + (cx + kr).toFixed(3) + ' ' + (cy + r).toFixed(3) + ' ' + cx.toFixed(3) + ' ' + (cy + r).toFixed(3) + ' c ' +
          (cx - kr).toFixed(3) + ' ' + (cy + r).toFixed(3) + ' ' + (cx - r).toFixed(3) + ' ' + (cy + kr).toFixed(3) + ' ' + (cx - r).toFixed(3) + ' ' + cy.toFixed(3) + ' c ' +
          (cx - r).toFixed(3) + ' ' + (cy - kr).toFixed(3) + ' ' + (cx - kr).toFixed(3) + ' ' + (cy - r).toFixed(3) + ' ' + cx.toFixed(3) + ' ' + (cy - r).toFixed(3) + ' c ' +
          (cx + kr).toFixed(3) + ' ' + (cy - r).toFixed(3) + ' ' + (cx + r).toFixed(3) + ' ' + (cy - kr).toFixed(3) + ' ' + (cx + r).toFixed(3) + ' ' + cy.toFixed(3) + ' c S'
        );
      }

      function pushPolygonPath(ptsPanel) {
        if (!ptsPanel || ptsPanel.length < 3) return;
        const segs = [ptX(ptsPanel[0][0]) + ' ' + ptY(ptsPanel[0][1]) + ' m'];
        for (let i = 1; i < ptsPanel.length; i += 1) {
          segs.push(ptX(ptsPanel[i][0]) + ' ' + ptY(ptsPanel[i][1]) + ' l');
        }
        segs.push('h S');
        cmds.push(segs.join(' '));
      }

      const safeBoardName = sanitizeAsciiText(geom.boardName) || 'PCB_Board';
      cmds.push('0.12 0.16 0.22 RG 0.8 w');
      cmds.push(pagePtX(14) + ' ' + pagePtY(14) + ' ' + ((pageWMm - 28) * PT_PER_MM).toFixed(3) + ' ' + ((pageHMm - 28) * PT_PER_MM).toFixed(3) + ' re S');

      pushText('F2', 11, pagePtX(18), pagePtY(pageHMm - 22), 'EprjPhys 1:1 Panel Verification Drawing - ' + safeBoardName);
      pushText('F2', 9.5, pagePtX(18), pagePtY(pageHMm - 27.5), geom.stampText);
      pushText(
        'F1',
        8,
        pagePtX(18),
        pagePtY(pageHMm - 32.5),
        'Board: ' + W.toFixed(2) + ' x ' + H.toFixed(2) + ' mm | Origin: ' +
        (geom.origin === 'center' ? 'CENTER (0,0)' : 'BOTTOM-LEFT (0,0)') +
        ' | Kerf Tolerance: +' + geom.toleranceMm.toFixed(2) + ' mm | Print at 100% Actual Size'
      );

      const barX0 = 18;
      const barY = pageHMm - 40;
      cmds.push('0 0 0 RG 0.7 w');
      cmds.push(pagePtX(barX0) + ' ' + pagePtY(barY) + ' m ' + pagePtX(barX0 + 50) + ' ' + pagePtY(barY) + ' l S');
      for (let tm = 0; tm <= 50; tm += 10) {
        const tickH = (tm === 0 || tm === 50) ? 2.8 : 1.8;
        cmds.push(pagePtX(barX0 + tm) + ' ' + pagePtY(barY) + ' m ' + pagePtX(barX0 + tm) + ' ' + pagePtY(barY + tickH) + ' l S');
        pushText('F1', 6.5, pagePtX(barX0 + tm - 1.2), pagePtY(barY - 2.8), String(tm));
      }
      pushText('F2', 7.5, pagePtX(barX0 + 54), pagePtY(barY - 0.5), '1:1 PRINT SCALE CHECK = 50.0 mm');

      cmds.push('0 0 0 RG 0.75 w [] 0 d');
      pushPolygonPath(geom.notchedOutline);

      if (geom.edgeNotches.length > 0) {
        cmds.push('0.05 0.35 0.75 RG 0.45 w [2.5 2] 0 d');
        for (let ni = 0; ni < geom.edgeNotches.length; ni += 1) {
          const en = geom.edgeNotches[ni];
          const nx0 = en.panelX - en.effW * 0.5;
          const ny0 = en.panelY - en.effH * 0.5;
          cmds.push(
            ptX(nx0) + ' ' + ptY(ny0) + ' ' +
            (en.effW * PT_PER_MM).toFixed(3) + ' ' + (en.effH * PT_PER_MM).toFixed(3) + ' re S'
          );
        }
        cmds.push('[] 0 d');
      }

      cmds.push('0 0 0 RG 0.65 w [] 0 d');
      for (let ci = 0; ci < geom.interiorCutouts.length; ci += 1) {
        const c = geom.interiorCutouts[ci];
        if (c.shape === 'circle') {
          pushCirclePath(c.panelX, c.panelY, c.effR);
        } else if (c.shape === 'slot') {
          pushPolygonPath(c.slotOutline || buildSlotPolygon(c.panelX, c.panelY, c.effW, c.effH, 16));
        } else {
          const rx0 = c.panelX - c.effW * 0.5;
          const ry0 = c.panelY - c.effH * 0.5;
          cmds.push(
            ptX(rx0) + ' ' + ptY(ry0) + ' ' +
            (c.effW * PT_PER_MM).toFixed(3) + ' ' + (c.effH * PT_PER_MM).toFixed(3) + ' re S'
          );
        }
      }

      cmds.push('0.35 0.35 0.35 RG 0.35 w');
      for (let li = 0; li < geom.activeCutouts.length; li += 1) {
        const ac = geom.activeCutouts[li];
        cmds.push(ptX(ac.panelX - 0.9) + ' ' + ptY(ac.panelY) + ' m ' + ptX(ac.panelX + 0.9) + ' ' + ptY(ac.panelY) + ' l S');
        cmds.push(ptX(ac.panelX) + ' ' + ptY(ac.panelY - 0.9) + ' m ' + ptX(ac.panelX) + ' ' + ptY(ac.panelY + 0.9) + ' l S');
        const lblOffset = ac.topExtent + 0.8;
        pushText('F1', 6.5, ptX(ac.panelX - 2.5), ptY(ac.panelY + lblOffset), ac.ref + ' ' + ac.sizeCsv);
      }

      cmds.push('0.3 0.3 0.3 RG 0.4 w');
      cmds.push(ptX(0) + ' ' + ptY(H + 1.2) + ' m ' + ptX(0) + ' ' + ptY(H + 5.5) + ' l S');
      cmds.push(ptX(W) + ' ' + ptY(H + 1.2) + ' m ' + ptX(W) + ' ' + ptY(H + 5.5) + ' l S');
      cmds.push(ptX(0) + ' ' + ptY(H + 4.2) + ' m ' + ptX(W) + ' ' + ptY(H + 4.2) + ' l S');
      pushText('F1', 7.5, ptX(W * 0.5 - 6), ptY(H + 5.0), W.toFixed(2) + ' mm');

      cmds.push(ptX(W + 1.2) + ' ' + ptY(0) + ' m ' + ptX(W + 5.5) + ' ' + ptY(0) + ' l S');
      cmds.push(ptX(W + 1.2) + ' ' + ptY(H) + ' m ' + ptX(W + 5.5) + ' ' + ptY(H) + ' l S');
      cmds.push(ptX(W + 4.2) + ' ' + ptY(0) + ' m ' + ptX(W + 4.2) + ' ' + ptY(H) + ' l S');
      pushText('F1', 7.5, ptX(W + 5.2), ptY(H * 0.5 - 1.0), H.toFixed(2) + ' mm');

      cmds.push('0.05 0.35 0.75 RG 0.6 w');
      cmds.push(ptX(ox - 1.8) + ' ' + ptY(oy) + ' m ' + ptX(ox + 1.8) + ' ' + ptY(oy) + ' l S');
      cmds.push(ptX(ox) + ' ' + ptY(oy - 1.8) + ' m ' + ptX(ox) + ' ' + ptY(oy + 1.8) + ' l S');
      pushText('F2', 6.5, ptX(ox + 0.8), ptY(oy - 2.6), '(0,0)');

      const schedStartY = Math.min(62, boardOriginYMm - 12);
      pushText('F2', 8, pagePtX(18), pagePtY(schedStartY), 'CUTOUT SCHEDULE (X, Y in mm relative to selected origin):');
      const maxSchedRows = Math.min(geom.activeCutouts.length, 10);
      for (let si = 0; si < maxSchedRows; si += 1) {
        const sr = geom.activeCutouts[si];
        const rowY = schedStartY - 4.2 * (si + 1);
        if (rowY < 17) break;
        const lineStr =
          (si + 1) + '. ' + sr.ref +
          ' [' + sr.cat.toUpperCase() + ' / ' + sr.shape.toUpperCase() + ']' +
          '  X=' + sr.coordX.toFixed(2) + ' mm, Y=' + sr.coordY.toFixed(2) + ' mm' +
          '  Size=' + sr.sizeCsv + ' mm' +
          (sr.shape === 'slot' ? '  Angle=' + sr.slotAngleDeg.toFixed(1) + ' deg' : '');
        pushText('F1', 7.2, pagePtX(20), pagePtY(rowY), lineStr);
      }

      const streamBody = cmds.join('\n') + '\n';
      const objects = [
        '1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n',
        '2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n',
        '3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ' + pageWPt.toFixed(2) + ' ' + pageHPt.toFixed(2) + '] /Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>\nendobj\n',
        '4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n',
        '5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>\nendobj\n',
        '6 0 obj\n<< /Length ' + streamBody.length + ' >>\nstream\n' + streamBody + 'endstream\nendobj\n',
      ];

      let pdf = '%PDF-1.4\n';
      const offsets = [0];
      for (let oi = 0; oi < objects.length; oi += 1) {
        offsets.push(pdf.length);
        pdf += objects[oi];
      }
      const xrefPos = pdf.length;
      pdf += 'xref\n0 ' + (objects.length + 1) + '\n';
      pdf += '0000000000 65535 f \n';
      for (let xi = 1; xi < offsets.length; xi += 1) {
        pdf += String(offsets[xi]).padStart(10, '0') + ' 00000 n \n';
      }
      pdf += 'trailer\n<< /Size ' + (objects.length + 1) + ' /Root 1 0 R >>\n';
      pdf += 'startxref\n' + xrefPos + '\n%%EOF\n';
      return pdf;
    }

    // 4. RS-274X Gerber Mechanical Outline & Cutouts (.gko) Generator
    function generateGerber(geom) {
      if (!geom || !geom.hasBoard) return '';
      const sanitizeAsciiText = AboutGeometryUtils.sanitizeAsciiText;
      const ox = geom.originOffset[0];
      const oy = geom.originOffset[1];
      const SCALE = 100000;

      function gCoord(mmVal) { return String(Math.round(Number(mmVal || 0) * SCALE)); }
      function gXY(xMm, yMm) { return 'X' + gCoord(xMm) + 'Y' + gCoord(yMm); }

      const safeBoard = sanitizeAsciiText(geom.boardName) || 'PCB_Board';
      const lines = [
        'G04 EprjPhys 2D Panel Mechanical Outline & Cutouts (RS-274X .gko)*',
        'G04 Board: ' + safeBoard + ' | Size: ' + geom.widthMm.toFixed(3) + 'x' + geom.heightMm.toFixed(3) + ' mm*',
        'G04 View: ' + sanitizeAsciiText(geom.stampText) + '*',
        'G04 Origin: ' + (geom.origin === 'center' ? 'BOARD_CENTER' : 'BOTTOM_LEFT') + ' | Tolerance: +' + geom.toleranceMm.toFixed(2) + ' mm*',
        '%FSLAX45Y45*%',
        '%MOMM*%',
        '%TF.FileFunction,Profile,NP*%',
        '%TF.Part,Single*%',
        '%LPD*%',
        '%ADD10C,0.10000*%',
        'D10*',
        'G75*',
      ];

      function plotClosedLoop(ptsPanel) {
        if (!Array.isArray(ptsPanel) || ptsPanel.length < 3) return;
        lines.push('G01*');
        const startXY = gXY(ptsPanel[0][0] - ox, ptsPanel[0][1] - oy);
        lines.push(startXY + 'D02*');
        for (let i = 1; i < ptsPanel.length; i += 1) {
          lines.push(gXY(ptsPanel[i][0] - ox, ptsPanel[i][1] - oy) + 'D01*');
        }
        lines.push(startXY + 'D01*');
      }

      function plotClosedCircle(cx, cy, r) {
        const xRight = gCoord(cx + r);
        const xLeft = gCoord(cx - r);
        const yMid = gCoord(cy);
        const halfSpan = Math.round((Number(xRight) - Number(xLeft)) * 0.5);
        const xStart = Number(xLeft) + halfSpan * 2;
        lines.push('G01*');
        lines.push('X' + xStart + 'Y' + yMid + 'D02*');
        lines.push('G03*');
        lines.push('X' + xLeft + 'Y' + yMid + 'I-' + halfSpan + 'J0D01*');
        lines.push('X' + xStart + 'Y' + yMid + 'I' + halfSpan + 'J0D01*');
        lines.push('G01*');
      }

      lines.push('G04 --- Outer Panel Profile (with Edge Notches Merged) ---*');
      plotClosedLoop(geom.notchedOutline);

      if (geom.interiorCutouts.length > 0) {
        lines.push('G04 --- Interior Cutout Loops ---*');
        for (let ci = 0; ci < geom.interiorCutouts.length; ci += 1) {
          const c = geom.interiorCutouts[ci];
          if (c.shape === 'circle') {
            plotClosedCircle(c.coordX, c.coordY, c.effR);
          } else if (c.shape === 'slot') {
            plotClosedLoop(c.slotOutline || buildSlotPolygon(c.panelX, c.panelY, c.effW, c.effH, 20));
          } else {
            const x0 = c.panelX - c.effW * 0.5;
            const y0 = c.panelY - c.effH * 0.5;
            const x1 = c.panelX + c.effW * 0.5;
            const y1 = c.panelY + c.effH * 0.5;
            plotClosedLoop([[x0, y0], [x1, y0], [x1, y1], [x0, y1]]);
          }
        }
      }

      lines.push('M02*');
      return lines.join('\n') + '\n';
    }

    // 5. UTF-8 BOM CNC / Drilling Coordinate CSV (.csv) Generator
    function csvCell(val) {
      const s = String(val == null ? '' : val);
      if (/[",\r\n]/.test(s)) {
        return '"' + s.replace(/"/g, '""') + '"';
      }
      return s;
    }

    function generateCSV(geom) {
      if (!geom || !geom.hasBoard) return '';
      const rows = ['类别,位号,形状,X(mm),Y(mm),尺寸(mm),所在面,槽长轴角度(°，从+X逆时针)'];
      const sideLabel = geom.side === 'bottom' ? '背板（左右镜像）' : '顶板';
      for (let i = 0; i < geom.activeCutouts.length; i += 1) {
        const c = geom.activeCutouts[i];
        rows.push([
          csvCell(c.catLabel),
          csvCell(c.ref),
          csvCell(c.shapeLabel),
          c.coordX.toFixed(2),
          c.coordY.toFixed(2),
          csvCell(c.sizeCsv),
          csvCell(sideLabel),
          c.shape === 'slot' ? c.slotAngleDeg.toFixed(1) : '',
        ].join(','));
      }
      return '\uFEFF' + rows.join('\r\n') + '\r\n';
    }

    function generateFilePayload(format, geom) {
      if (!geom || !geom.hasBoard) return null;
      const spec = AboutPanelDrawingCutouts.getFormatSpec(format);

      let content = '';
      if (spec.id === 'DXF') content = generateDXF(geom);
      else if (spec.id === 'SVG') content = generateSVG(geom);
      else if (spec.id === 'PDF') content = generatePDF(geom);
      else if (spec.id === 'GKO') content = generateGerber(geom);
      else if (spec.id === 'CSV') content = generateCSV(geom);

      const sideSuffix = geom.side === 'bottom' ? 'bottom-mirror' : 'top';
      const filename = AboutGeometryUtils.sanitizeFileStem(geom.boardName, { fallback: 'PCB_Board' }) + '-panel-' + sideSuffix + spec.ext;
      const byteLength = AboutGeometryUtils.encodeUtf8(content).byteLength;

      return {
        format: spec.id,
        ext: spec.ext,
        mime: spec.mime,
        filename,
        content,
        bytes: byteLength,
        side: geom.side,
        cutoutCount: geom.activeCutouts.length,
      };
    }

    // Monochrome 1:1 CAD Wireframe inside modal (memoized per geom object; uses scale(0.1) text >= 17)
    function buildModalWireframeSvg(geom) {
      if (!geom || !geom.hasBoard) return '';
      const cachedSvg = wireframeSvgCache.get(geom);
      if (cachedSvg !== undefined) return cachedSvg;

      const escXml = AboutGeometryUtils.escXml;
      const W = geom.widthMm;
      const H = geom.heightMm;
      const ox = geom.originOffset[0];
      const oy = geom.originOffset[1];
      const padL = 8;
      const padT = 8;
      const padR = 13;
      const padB = 9;
      const vbW = W + padL + padR;
      const vbH = H + padT + padB;

      function sx(px) { return px; }
      function sy(py) { return H - py; }
      function pathFromPoly(pts) {
        if (!pts || !pts.length) return '';
        const d = [];
        for (let i = 0; i < pts.length; i += 1) {
          d.push((i === 0 ? 'M' : 'L') + sx(pts[i][0]).toFixed(2) + ',' + sy(pts[i][1]).toFixed(2));
        }
        d.push('Z');
        return d.join(' ');
      }
      function wfText(x, y, szTimes10, cls, extra, txt) {
        return (
          '<text transform="translate(' + x.toFixed(2) + ' ' + y.toFixed(2) + ') scale(0.1)" font-size="' +
          String(szTimes10) + '" class="' + cls + '"' + (extra ? (' ' + extra) : '') + '>' +
          escXml(txt) + '</text>'
        );
      }

      const parts = [];
      parts.push(
        '<svg class="ep-panel-wf-svg" viewBox="' +
        (-padL).toFixed(2) + ' ' + (-padT).toFixed(2) + ' ' + vbW.toFixed(2) + ' ' + vbH.toFixed(2) +
        '" role="img" aria-label="面板 1:1 单色 CAD 线框预览">'
      );

      const orgX = sx(ox);
      const orgY = sy(oy);
      parts.push('<line x1="' + (-padL + 1).toFixed(2) + '" y1="' + orgY.toFixed(2) + '" x2="' + (W + 2).toFixed(2) + '" y2="' + orgY.toFixed(2) + '" class="ep-wf-axis"/>');
      parts.push('<line x1="' + orgX.toFixed(2) + '" y1="-2" x2="' + orgX.toFixed(2) + '" y2="' + (H + 2).toFixed(2) + '" class="ep-wf-axis"/>');

      parts.push('<path d="' + pathFromPoly(geom.notchedOutline) + '" class="ep-wf-outline"/>');

      for (let ni = 0; ni < geom.edgeNotches.length; ni += 1) {
        const en = geom.edgeNotches[ni];
        parts.push(
          '<rect x="' + (sx(en.panelX) - en.effW * 0.5).toFixed(2) +
          '" y="' + (sy(en.panelY) - en.effH * 0.5).toFixed(2) +
          '" width="' + en.effW.toFixed(2) +
          '" height="' + en.effH.toFixed(2) + '" class="ep-wf-notch-ghost"/>'
        );
      }

      for (let ci = 0; ci < geom.interiorCutouts.length; ci += 1) {
        const c = geom.interiorCutouts[ci];
        const cx = sx(c.panelX);
        const cy = sy(c.panelY);
        if (c.shape === 'circle') {
          parts.push('<circle cx="' + cx.toFixed(2) + '" cy="' + cy.toFixed(2) + '" r="' + c.effR.toFixed(2) + '" class="ep-wf-cutout"/>');
        } else if (c.slotOutline) {
          parts.push('<path d="' + pathFromPoly(c.slotOutline) + '" class="ep-wf-cutout"/>');
        } else if (c.shape === 'slot') {
          const rCap = Math.min(c.effW, c.effH) * 0.5;
          parts.push(
            '<rect x="' + (cx - c.effW * 0.5).toFixed(2) + '" y="' + (cy - c.effH * 0.5).toFixed(2) +
            '" width="' + c.effW.toFixed(2) + '" height="' + c.effH.toFixed(2) +
            '" rx="' + rCap.toFixed(2) + '" class="ep-wf-cutout"/>'
          );
        } else {
          parts.push(
            '<rect x="' + (cx - c.effW * 0.5).toFixed(2) + '" y="' + (cy - c.effH * 0.5).toFixed(2) +
            '" width="' + c.effW.toFixed(2) + '" height="' + c.effH.toFixed(2) + '" class="ep-wf-cutout"/>'
          );
        }
      }

      for (let li = 0; li < geom.activeCutouts.length; li += 1) {
        const ac = geom.activeCutouts[li];
        const ax = sx(ac.panelX);
        const ay = sy(ac.panelY);
        parts.push('<line x1="' + (ax - 0.7).toFixed(2) + '" y1="' + ay.toFixed(2) + '" x2="' + (ax + 0.7).toFixed(2) + '" y2="' + ay.toFixed(2) + '" class="ep-wf-cross"/>');
        parts.push('<line x1="' + ax.toFixed(2) + '" y1="' + (ay - 0.7).toFixed(2) + '" x2="' + ax.toFixed(2) + '" y2="' + (ay + 0.7).toFixed(2) + '" class="ep-wf-cross"/>');
        const lblY = ay - ac.topExtent - 0.5;
        parts.push(wfText(ax, lblY, 17, 'ep-wf-lbl', 'text-anchor="middle"', ac.ref));
      }

      parts.push('<line x1="0" y1="-3.4" x2="' + W.toFixed(2) + '" y2="-3.4" class="ep-wf-dim"/>');
      parts.push('<line x1="0" y1="-1.2" x2="0" y2="-4.4" class="ep-wf-dim"/>');
      parts.push('<line x1="' + W.toFixed(2) + '" y1="-1.2" x2="' + W.toFixed(2) + '" y2="-4.4" class="ep-wf-dim"/>');
      parts.push(wfText(W * 0.5, -4.3, 19, 'ep-wf-dim-txt', 'text-anchor="middle"', W.toFixed(1) + ' mm'));

      parts.push('<line x1="' + (W + 3.4).toFixed(2) + '" y1="0" x2="' + (W + 3.4).toFixed(2) + '" y2="' + H.toFixed(2) + '" class="ep-wf-dim"/>');
      parts.push('<line x1="' + (W + 1.2).toFixed(2) + '" y1="0" x2="' + (W + 4.4).toFixed(2) + '" y2="0" class="ep-wf-dim"/>');
      parts.push('<line x1="' + (W + 1.2).toFixed(2) + '" y1="' + H.toFixed(2) + '" x2="' + (W + 4.4).toFixed(2) + '" y2="' + H.toFixed(2) + '"/>');
      parts.push(wfText(W + 4.4, H * 0.5 + 0.6, 19, 'ep-wf-dim-txt', '', H.toFixed(1) + ' mm'));

      parts.push('<circle cx="' + orgX.toFixed(2) + '" cy="' + orgY.toFixed(2) + '" r="0.65" class="ep-wf-origin"/>');
      parts.push(wfText(0, H + 5.2, 18, 'ep-wf-stamp', '', geom.stampText));
      parts.push('</svg>');

      const svg = parts.join('');
      wireframeSvgCache.set(geom, svg);
      return svg;
    }

    return {
      passesHeightFilter,
      clipSegmentToRect,
      pointStrictlyInsideRect,
      rectCwParam,
      cwInnerCornersBetween,
      mergeEdgeNotchesForCarving,
      carveOneEdgeNotch,
      buildSlotPolygon,
      formatCutoutSizeDisplay,
      formatCutoutSizeCsv,
      computePanelGeometry,
      generateDXF,
      generateSVG,
      pdfEscapeText,
      generatePDF,
      generateGerber,
      csvCell,
      generateCSV,
      generateFilePayload,
      buildModalWireframeSvg,
      clearCache,
    };
  })();
