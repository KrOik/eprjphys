  // ===== Review 2D Diff Camera & Primitive Geometry Renderer =====
  const WsReviewCanvasDraw = (() => {
    function create(rt) {


    // ===== Canvas Camera & Rendering =====
    function getCanvasEl() {
      if (!rt.revUi.panel) return null;
      if ((state.vcs.diffMode || 'overlay') === 'side-by-side') {
        const cvA = rt.revUi.panel.querySelector('#wsRevCanvasA');
        if (cvA) return cvA;
      }
      return rt.revUi.panel.querySelector('#wsRevCanvas');
    }


    function getDualCanvasEls() {
      if (!rt.revUi.panel) return [null, null];
      return [
        rt.revUi.panel.querySelector('#wsRevCanvasA'),
        rt.revUi.panel.querySelector('#wsRevCanvasB'),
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
      const d = rt.resolveDeps();
      if (animate) {
        d.AppStore.patchVcs({ diffTargetCam: next }, { silent: true });
      } else {
        d.AppStore.patchVcs({ diffCam: next, diffTargetCam: null }, { silent: true });
      }
    }


    function focusBbox(bbox, deps) {
      const d = rt.resolveDeps(deps);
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
      const t = rt.tok();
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
        if (dash) ctx.setLineDash(rt.EMPTY_DASH);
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
        if (dash) ctx.setLineDash(rt.EMPTY_DASH);
      } else if (dash) {
        ctx.lineCap = 'butt';
        ctx.setLineDash([Math.max(5, Math.round(lw * 0.9)), Math.max(4, Math.round(lw * 0.6))]);
        ctx.lineWidth = lw;
        ctx.stroke();
        ctx.setLineDash(rt.EMPTY_DASH);
      } else {
        ctx.lineCap = 'round';
        ctx.lineWidth = lw;
        ctx.stroke();
      }
    }


    function drawVia(ctx, via, h, color, alpha, outlineOnly, dash) {
      const t = rt.tok();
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
        if (dash) ctx.setLineDash(rt.EMPTY_DASH);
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
        if (dash) ctx.setLineDash(rt.EMPTY_DASH);
      } else {
        ctx.fillStyle = color;
        ctx.fillRect(sx - pw * 0.5, sy - ph * 0.5, pw, ph);
      }
    }


    function drawComp(ctx, comp, h, color, alpha, dash) {
      const bb = comp.bbox_mm;
      if (!bb || bb.length !== 4) return;
      const t = rt.tok();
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
      if (dash) ctx.setLineDash(rt.EMPTY_DASH);
      if (rt.revUi.showLabels && c.scale >= 3.0 && comp.refdes) {
        ctx.fillStyle = color;
        ctx.font = '600 11px ' + t.fontMono;
        ctx.fillText(comp.refdes, x0 + 2, y1 - 3);
      }
    }


    function renderSnapshotGeom(ctx, geom, w, h, overrideColor, alphaBoost) {
      if (!geom) return;
      const t = rt.tok();
      const diff = vcsCurrentDiff();
      const f = rt.ensureFiltersState();
      const layersMap = f.layers;
      const kindsMap = f.kinds;
      const iso = rt.getActiveIsolationTarget(diff);
      const dimFactor = 0.1;
      const bounds = rt.ensureGeomBounds(geom);
      const [vx0, vy0, vx1, vy1] = rt.getVisibleWorldBounds(w, h);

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
          const match = iso ? rt.matchesIsolation(pr, iso) : true;
          const col = match ? (overrideColor || rt.layerColor(pr.layer)) : (overrideColor || t.unchanged);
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
          const match = iso ? rt.matchesIsolation(tr, iso) : true;
          const col = match ? (overrideColor || rt.layerColor(tr.layer)) : (overrideColor || t.unchanged);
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
          const match = iso ? rt.matchesIsolation(pd, iso) : true;
          const col = match ? (overrideColor || rt.layerColor(pd.layer)) : (overrideColor || t.unchanged);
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
          const match = iso ? rt.matchesIsolation(v, iso) : true;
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
          const match = iso ? rt.matchesIsolation(c, iso) : true;
          const col = match ? (overrideColor || t.layerSilkTop) : (overrideColor || t.unchanged);
          drawComp(ctx, c, h, col, match ? (alphaBoost * 0.85) : (alphaBoost * dimFactor), null);
        }
      }
      ctx.restore();
    }


    function renderDiffOverlay(ctx, diff, w, h) {
      const t = rt.tok();
      const iso = rt.getActiveIsolationTarget(diff);
      const dimA = 0.1;
      const overlayBounds = rt.ensureDiffOverlayBounds(diff);
      const [vx0, vy0, vx1, vy1] = rt.getVisibleWorldBounds(w, h);

      ctx.save();
      if (!state.vcs.diffOnly) {
        renderSnapshotGeom(ctx, diff.base_geometry, w, h, t.unchanged, t.unchangedAlpha);
      } else if (rt.kindVisible('outline')) {
        for (const ring of ((diff.head_geometry || {}).outline || [])) {
          drawPoly(ctx, ring, h, t.pcbFrame, 0, 1.3);
        }
      }
      const remDash = [5, 3];
      for (const [layer, cats] of Object.entries(diff.layer_diff || {})) {
        if (!rt.layerVisible(layer)) continue;
        const lb = overlayBounds && overlayBounds.layers[layer];
        if (rt.kindVisible('pours')) {
          const poursRem = (cats.pours && cats.pours.removed) || [];
          for (let i = 0; i < poursRem.length; i++) {
            const off = i * 4;
            if (lb && (lb.poursRemoved[off + 2] < vx0 || lb.poursRemoved[off] > vx1 || lb.poursRemoved[off + 3] < vy0 || lb.poursRemoved[off + 1] > vy1)) continue;
            const p = poursRem[i];
            const match = rt.matchesIsolation(p, iso);
            drawPoly(ctx, p.points, h, match ? t.removed : t.unchanged, 0, match ? 1.7 : 0.8, remDash);
          }
          const poursAdd = (cats.pours && cats.pours.added) || [];
          for (let i = 0; i < poursAdd.length; i++) {
            const off = i * 4;
            if (lb && (lb.poursAdded[off + 2] < vx0 || lb.poursAdded[off] > vx1 || lb.poursAdded[off + 3] < vy0 || lb.poursAdded[off + 1] > vy1)) continue;
            const p = poursAdd[i];
            const match = rt.matchesIsolation(p, iso);
            drawPoly(ctx, p.points, h, match ? t.added : t.unchanged, match ? 0.08 : 0.01, match ? 1.7 : 0.8);
          }
          const poursMod = (cats.pours && cats.pours.modified) || [];
          for (let i = 0; i < poursMod.length; i++) {
            const off = i * 4;
            const m = poursMod[i];
            const match = rt.matchesIsolation(m, iso);
            if (!lb || (lb.poursModBase[off + 2] >= vx0 && lb.poursModBase[off] <= vx1 && lb.poursModBase[off + 3] >= vy0 && lb.poursModBase[off + 1] <= vy1)) {
              drawPoly(ctx, m.base.points, h, match ? t.removed : t.unchanged, 0, match ? 1.0 : 0.7, remDash);
            }
            if (!lb || (lb.poursModHead[off + 2] >= vx0 && lb.poursModHead[off] <= vx1 && lb.poursModHead[off + 3] >= vy0 && lb.poursModHead[off + 1] <= vy1)) {
              drawPoly(ctx, m.head.points, h, match ? t.modified : t.unchanged, match ? 0.08 : 0.01, match ? 1.7 : 0.8);
            }
          }
        }
        if (rt.kindVisible('traces')) {
          const tracesRem = (cats.traces && cats.traces.removed) || [];
          for (let i = 0; i < tracesRem.length; i++) {
            const off = i * 4;
            if (lb && (lb.tracesRemoved[off + 2] < vx0 || lb.tracesRemoved[off] > vx1 || lb.tracesRemoved[off + 3] < vy0 || lb.tracesRemoved[off + 1] > vy1)) continue;
            const tr = tracesRem[i];
            const match = rt.matchesIsolation(tr, iso);
            drawTrace(ctx, tr, h, match ? t.removed : t.unchanged, match ? 0.95 : dimA, remDash, true);
          }
          const tracesAdd = (cats.traces && cats.traces.added) || [];
          for (let i = 0; i < tracesAdd.length; i++) {
            const off = i * 4;
            if (lb && (lb.tracesAdded[off + 2] < vx0 || lb.tracesAdded[off] > vx1 || lb.tracesAdded[off + 3] < vy0 || lb.tracesAdded[off + 1] > vy1)) continue;
            const tr = tracesAdd[i];
            const match = rt.matchesIsolation(tr, iso);
            drawTrace(ctx, tr, h, match ? t.added : t.unchanged, match ? 0.95 : dimA, null, true);
          }
          const tracesMod = (cats.traces && cats.traces.modified) || [];
          for (let i = 0; i < tracesMod.length; i++) {
            const off = i * 4;
            const m = tracesMod[i];
            const match = rt.matchesIsolation(m, iso);
            if (!lb || (lb.tracesModBase[off + 2] >= vx0 && lb.tracesModBase[off] <= vx1 && lb.tracesModBase[off + 3] >= vy0 && lb.tracesModBase[off + 1] <= vy1)) {
              drawTrace(ctx, m.base, h, match ? t.removed : t.unchanged, match ? 0.48 : dimA, remDash, true);
            }
            if (!lb || (lb.tracesModHead[off + 2] >= vx0 && lb.tracesModHead[off] <= vx1 && lb.tracesModHead[off + 3] >= vy0 && lb.tracesModHead[off + 1] <= vy1)) {
              drawTrace(ctx, m.head, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, null, true);
            }
          }
        }
        if (rt.kindVisible('pads')) {
          const padsRem = (cats.pads && cats.pads.removed) || [];
          for (let i = 0; i < padsRem.length; i++) {
            const off = i * 4;
            if (lb && (lb.padsRemoved[off + 2] < vx0 || lb.padsRemoved[off] > vx1 || lb.padsRemoved[off + 3] < vy0 || lb.padsRemoved[off + 1] > vy1)) continue;
            const p = padsRem[i];
            const match = rt.matchesIsolation(p, iso);
            drawPad(ctx, p, h, match ? t.removed : t.unchanged, match ? 0.95 : dimA, true, remDash);
          }
          const padsAdd = (cats.pads && cats.pads.added) || [];
          for (let i = 0; i < padsAdd.length; i++) {
            const off = i * 4;
            if (lb && (lb.padsAdded[off + 2] < vx0 || lb.padsAdded[off] > vx1 || lb.padsAdded[off + 3] < vy0 || lb.padsAdded[off + 1] > vy1)) continue;
            const p = padsAdd[i];
            const match = rt.matchesIsolation(p, iso);
            drawPad(ctx, p, h, match ? t.added : t.unchanged, match ? 0.95 : dimA, true, null);
          }
          const padsMod = (cats.pads && cats.pads.modified) || [];
          for (let i = 0; i < padsMod.length; i++) {
            const off = i * 4;
            if (lb && (lb.padsModHead[off + 2] < vx0 || lb.padsModHead[off] > vx1 || lb.padsModHead[off + 3] < vy0 || lb.padsModHead[off + 1] > vy1)) continue;
            const m = padsMod[i];
            const match = rt.matchesIsolation(m, iso);
            drawPad(ctx, m.head, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, true, null);
          }
        }
        if (rt.kindVisible('vias')) {
          const viasRem = (cats.vias && cats.vias.removed) || [];
          for (let i = 0; i < viasRem.length; i++) {
            const off = i * 4;
            if (lb && (lb.viasRemoved[off + 2] < vx0 || lb.viasRemoved[off] > vx1 || lb.viasRemoved[off + 3] < vy0 || lb.viasRemoved[off + 1] > vy1)) continue;
            const v = viasRem[i];
            const match = rt.matchesIsolation(v, iso);
            drawVia(ctx, v, h, match ? t.removed : t.unchanged, match ? 0.95 : dimA, true, remDash);
          }
          const viasAdd = (cats.vias && cats.vias.added) || [];
          for (let i = 0; i < viasAdd.length; i++) {
            const off = i * 4;
            if (lb && (lb.viasAdded[off + 2] < vx0 || lb.viasAdded[off] > vx1 || lb.viasAdded[off + 3] < vy0 || lb.viasAdded[off + 1] > vy1)) continue;
            const v = viasAdd[i];
            const match = rt.matchesIsolation(v, iso);
            drawVia(ctx, v, h, match ? t.added : t.unchanged, match ? 0.95 : dimA, true, null);
          }
          const viasMod = (cats.vias && cats.vias.modified) || [];
          for (let i = 0; i < viasMod.length; i++) {
            const off = i * 4;
            if (lb && (lb.viasModHead[off + 2] < vx0 || lb.viasModHead[off] > vx1 || lb.viasModHead[off + 3] < vy0 || lb.viasModHead[off + 1] > vy1)) continue;
            const m = viasMod[i];
            const match = rt.matchesIsolation(m, iso);
            drawVia(ctx, m.head, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, true, null);
          }
        }
      }
      if (rt.kindVisible('components')) {
        const bd = diff.bom_diff || {};
        const bomRem = bd.removed || [];
        for (let i = 0; i < bomRem.length; i++) {
          const off = i * 4;
          if (overlayBounds && (overlayBounds.bomRemoved[off + 2] < vx0 || overlayBounds.bomRemoved[off] > vx1 || overlayBounds.bomRemoved[off + 3] < vy0 || overlayBounds.bomRemoved[off + 1] > vy1)) continue;
          const c = bomRem[i];
          if (c.layer && !rt.layerVisible(c.layer)) continue;
          const match = rt.matchesIsolation(c, iso);
          drawComp(ctx, c, h, match ? t.removed : t.unchanged, match ? 0.95 : dimA, remDash);
        }
        const bomAdd = bd.added || [];
        for (let i = 0; i < bomAdd.length; i++) {
          const off = i * 4;
          if (overlayBounds && (overlayBounds.bomAdded[off + 2] < vx0 || overlayBounds.bomAdded[off] > vx1 || overlayBounds.bomAdded[off + 3] < vy0 || overlayBounds.bomAdded[off + 1] > vy1)) continue;
          const c = bomAdd[i];
          if (c.layer && !rt.layerVisible(c.layer)) continue;
          const match = rt.matchesIsolation(c, iso);
          drawComp(ctx, c, h, match ? t.added : t.unchanged, match ? 0.95 : dimA, null);
        }
        const bomMod = bd.modified || [];
        for (let i = 0; i < bomMod.length; i++) {
          const off = i * 4;
          if (overlayBounds && (overlayBounds.bomModified[off + 2] < vx0 || overlayBounds.bomModified[off] > vx1 || overlayBounds.bomModified[off + 3] < vy0 || overlayBounds.bomModified[off + 1] > vy1)) continue;
          const m = bomMod[i];
          const match = rt.matchesIsolation(m, iso);
          drawComp(ctx, { refdes: m.refdes, bbox_mm: m.bbox_mm }, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, null);
        }
        const placement = diff.placement_diff || [];
        for (let i = 0; i < placement.length; i++) {
          const off = i * 4;
          if (overlayBounds && (overlayBounds.placement[off + 2] < vx0 || overlayBounds.placement[off] > vx1 || overlayBounds.placement[off + 3] < vy0 || overlayBounds.placement[off + 1] > vy1)) continue;
          const mv = placement[i];
          const match = rt.matchesIsolation(mv, iso);
          drawComp(ctx, { refdes: mv.refdes, bbox_mm: mv.bbox_mm }, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, null);
        }
      }
      ctx.restore();
    }

      return {
        getCanvasEl,
        getDualCanvasEls,
        fitBbox,
        focusBbox,
        worldToScreen,
        screenToWorld,
        drawGrid,
        drawPoly,
        drawTrace,
        drawVia,
        drawPad,
        drawComp,
        renderSnapshotGeom,
        renderDiffOverlay,
      };
    }

    return { create };
  })();
