  // ===== Review 2D Diff Frame Compositor, Snap, Hit-Test & Blink Loop =====
  const WsReviewCanvasFrame = (() => {
    function create(rt) {


    function getCachedLayerDraw(slot, diff, w, h, tw, th, dpr) {
      const entry = rt.revUi.cache[slot];
      const staticKey = rt.buildStaticCacheKey(slot, diff, dpr);
      const cam = state.vcs.diffCam;

      // Active gesture fast-path: reproject cached bitmap in O(1) when covered & within scale ratio
      if (rt.isGestureActive() && entry.canvas && entry.diff === diff && entry.meta && entry.meta.staticKey === staticKey) {
        const rect = rt.computeReprojectRect(entry.meta, diff, w, h);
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

      const pad = rt.computeGesturePadding(diff, w, h, tw, th, dpr);
      const fullW = w + pad.left + pad.right;
      const fullH = h + pad.top + pad.bottom;
      const offTw = pad === rt.NO_PADDING ? tw : Math.max(1, Math.floor(fullW * dpr));
      const offTh = pad === rt.NO_PADDING ? th : Math.max(1, Math.floor(fullH * dpr));
      const blitFullW = offTw / dpr;
      const blitFullH = offTh / dpr;
      const key = rt.buildExactCacheKey(staticKey, fullW, fullH, pad.left, pad.top, cam);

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

      const off = rt.ensureOffscreenCanvas(entry, offTw, offTh);
      const octx = off.getContext('2d');
      if (!octx) return null;
      octx.setTransform(1, 0, 0, 1, 0, 0);
      octx.clearRect(0, 0, offTw, offTh);
      octx.setTransform(dpr, 0, 0, dpr, 0, 0);

      const paintSlot = (paintW, paintH) => {
        if (slot === 'base') {
          rt.renderSnapshotGeom(octx, diff.base_geometry, paintW, paintH, null, 0.88);
        } else if (slot === 'head') {
          rt.renderSnapshotGeom(octx, diff.head_geometry, paintW, paintH, null, 0.92);
        } else {
          rt.renderDiffOverlay(octx, diff, paintW, paintH);
        }
      };

      const paintOx = cam.ox + pad.left;
      const paintOy = cam.oy + pad.bottom;
      if (pad === rt.NO_PADDING) {
        paintSlot(w, h);
      } else {
        const prevCam = state.vcs.diffCam;
        rt.resolveDeps().AppStore.patchVcs({ diffCam: { scale: prevCam.scale, ox: paintOx, oy: paintOy } }, { silent: true });
        try {
          paintSlot(fullW, fullH);
        } finally {
          rt.resolveDeps().AppStore.patchVcs({ diffCam: prevCam }, { silent: true });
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
      const [sx, sy] = rt.worldToScreen(cw[0], cw[1], h);
      const t = rt.tok();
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
      const spatial = rt.ensureDiffSpatial(diff);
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
            if (!rt.layerVisible(v.layer)) continue;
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
          if (!rt.layerVisible(v.layer)) continue;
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
            if (!rt.layerVisible(p.layer)) continue;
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
          if (!rt.layerVisible(p.layer)) continue;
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

      const viasOn = rt.kindVisible('vias');
      const padsOn = rt.kindVisible('pads');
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
      const r = rt.ensureRulerState();
      if (!r.p1) return null;
      const end = r.p2 || (r.active ? (r.snapPoint || (state.vcs.diffCursorWorld ? { x: state.vcs.diffCursorWorld[0], y: state.vcs.diffCursorWorld[1] } : null)) : null);
      if (!end) return { p1: r.p1, p2: null, dx: 0, dy: 0, dist: 0 };
      const dx = end.x - r.p1.x;
      const dy = end.y - r.p1.y;
      return { p1: r.p1, p2: end, dx, dy, dist: Math.hypot(dx, dy) };
    }


    function updateRulerStatus() {
      const el = rt.revUi.panel && rt.revUi.panel.querySelector('#wsRevMeasure');
      if (!el) return;
      const r = rt.ensureRulerState();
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
      const t = rt.tok();
      ctx.save();
      if (r.active && r.snapPoint) {
        const [sx, sy] = rt.worldToScreen(r.snapPoint.x, r.snapPoint.y, h);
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
      const [x1, y1] = rt.worldToScreen(seg.p1.x, seg.p1.y, h);
      ctx.fillStyle = t.focus;
      ctx.beginPath();
      ctx.arc(x1, y1, 3.5, 0, Math.PI * 2);
      ctx.fill();
      if (seg.p2) {
        const [x2, y2] = rt.worldToScreen(seg.p2.x, seg.p2.y, h);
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
      const t = rt.tok();
      const [x0, y1] = rt.worldToScreen(bb[0], bb[3], h);
      const [x1, y0] = rt.worldToScreen(bb[2], bb[1], h);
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
      const t = rt.tok();
      ctx.save();
      pins.forEach((pin, idx) => {
        const isResolved = pin.status === 'resolved';
        if (rt.revUi.hideResolvedPins && isResolved) return;
        const [sx, sy] = rt.worldToScreen(Number(pin.x_mm || 0), Number(pin.y_mm || 0), h);
        const isSelected = rt.revUi.selectedPinId === pin.pin_id;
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
      rt.revUi.rafId = null;
      if (Router.current() !== 'review') return;
      const diff = vcsCurrentDiff();
      if (!diff) {
        rt.invalidateOffscreenCaches(true);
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
          rt.resolveDeps().AppStore.patchVcs({ diffCam: Object.assign({}, tc), diffTargetCam: null }, { silent: true });
        }
      }

      const t = rt.tok();
      const mode = state.vcs.diffMode || 'overlay';
      if (mode === 'side-by-side') {
        const [cvA, cvB] = rt.getDualCanvasEls();
        if (!cvA || !cvB) return;
        const pA = prepCanvas(cvA);
        const pB = prepCanvas(cvB);
        if (!pA || !pB) {
          rt.revUi.rafId = requestAnimationFrame(drawFrame);
          return;
        }
        const dpr = window.devicePixelRatio || 1;
        const twA = cvA.width;
        const thA = cvA.height;
        const twB = cvB.width;
        const thB = cvB.height;
        pA.ctx.fillStyle = t.pcbBg;
        pA.ctx.fillRect(0, 0, pA.w, pA.h);
        rt.drawGrid(pA.ctx, pA.w, pA.h);
        const baseDraw = getCachedLayerDraw('base', diff, pA.w, pA.h, twA, thA, dpr);
        if (baseDraw) blitCachedLayer(pA.ctx, baseDraw);
        else rt.renderSnapshotGeom(pA.ctx, diff.base_geometry, pA.w, pA.h, null, 0.9);
        drawFocusRing(pA.ctx, pA.h);
        drawRuler(pA.ctx, pA.h);
        drawCrosshair(pA.ctx, pA.w, pA.h);

        pB.ctx.fillStyle = t.pcbBg;
        pB.ctx.fillRect(0, 0, pB.w, pB.h);
        rt.drawGrid(pB.ctx, pB.w, pB.h);
        const headDraw = getCachedLayerDraw('head', diff, pB.w, pB.h, twB, thB, dpr);
        if (headDraw) blitCachedLayer(pB.ctx, headDraw);
        else rt.renderSnapshotGeom(pB.ctx, diff.head_geometry, pB.w, pB.h, null, 0.92);
        drawFocusRing(pB.ctx, pB.h);
        drawRuler(pB.ctx, pB.h);
        drawCrosshair(pB.ctx, pB.w, pB.h);
      } else {
        const panel = rt.revUi.panel;
        if (!panel) return;
        let cv = rt.revUi.canvasEl;
        if (!cv || rt.revUi.canvasPanel !== panel || !cv.isConnected) {
          cv = panel.querySelector('#wsRevCanvas');
          rt.revUi.canvasEl = cv;
          rt.revUi.canvasPanel = panel;
          rt.revUi.zoomEl = null;
          rt.revUi.lastZoomText = null;
        }
        if (!cv) return;
        const p = prepCanvas(cv);
        if (!p) {
          rt.revUi.rafId = requestAnimationFrame(drawFrame);
          return;
        }
        const { ctx, w, h } = p;
        const dpr = window.devicePixelRatio || 1;
        const tw = cv.width;
        const th = cv.height;
        ctx.fillStyle = t.pcbBg;
        ctx.fillRect(0, 0, w, h);
        rt.drawGrid(ctx, w, h);

        if (mode === 'overlay') {
          const overlayDraw = getCachedLayerDraw('overlay', diff, w, h, tw, th, dpr);
          if (overlayDraw) {
            blitCachedLayer(ctx, overlayDraw);
          } else {
            rt.renderDiffOverlay(ctx, diff, w, h);
          }
        } else if (mode === 'swipe') {
          const swipeFrac = state.vcs.swipeFrac || 0.5;
          const splitX = Math.round(w * swipeFrac);
          const handle = rt.revUi.panel && rt.revUi.panel.querySelector('#wsRevSwipeHandle');
          if (handle) {
            handle.style.left = splitX + 'px';
            const swipePct = Math.round(Math.max(5, Math.min(95, swipeFrac * 100)));
            if (rt.revUi.swipeSlider && typeof rt.revUi.swipeSlider.syncAria === 'function') {
              rt.revUi.swipeSlider.syncAria(swipePct);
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
          else rt.renderSnapshotGeom(ctx, diff.base_geometry, w, h, null, 0.88);
          ctx.restore();
          ctx.save();
          ctx.beginPath(); ctx.rect(splitX, 0, w - splitX, h); ctx.clip();
          if (headDraw) blitCachedLayer(ctx, headDraw);
          else rt.renderSnapshotGeom(ctx, diff.head_geometry, w, h, null, 0.92);
          ctx.restore();
        } else if (mode === 'blink') {
          const slot = state.vcs.blinkShowHead ? 'head' : 'base';
          const blinkDraw = getCachedLayerDraw(slot, diff, w, h, tw, th, dpr);
          if (blinkDraw) {
            blitCachedLayer(ctx, blinkDraw);
          } else if (state.vcs.blinkShowHead) {
            rt.renderSnapshotGeom(ctx, diff.head_geometry, w, h, null, 0.92);
          } else {
            rt.renderSnapshotGeom(ctx, diff.base_geometry, w, h, null, 0.88);
          }
        }
        drawFocusRing(ctx, h);
        drawRuler(ctx, h);
        drawReviewPins(ctx, h);
      }

      const panel = rt.revUi.panel;
      if (panel) {
        let zoomEl = rt.revUi.zoomEl;
        if (!zoomEl || rt.revUi.canvasPanel !== panel || !zoomEl.isConnected) {
          zoomEl = panel.querySelector('#wsRevZoom');
          rt.revUi.zoomEl = zoomEl;
        }
        if (zoomEl) {
          const zoomText = '缩放 ' + Math.round((state.vcs.diffCam.scale / 6) * 100) + '%';
          if (zoomText !== rt.revUi.lastZoomText) {
            rt.revUi.lastZoomText = zoomText;
            zoomEl.textContent = zoomText;
          }
        }
      }

      if (state.vcs.diffTargetCam) {
        rt.revUi.rafId = requestAnimationFrame(drawFrame);
      }
    }


    function scheduleDraw() {
      if (rt.revUi.rafId == null) {
        rt.revUi.rafId = requestAnimationFrame(drawFrame);
      }
    }


    function refitAndDrawCanvas() {
      requestAnimationFrame(() => {
        if (state.vcs.diffData && !state.vcs.diffFocusBox && state.vcs.diffBoardBbox) {
          rt.fitBbox(state.vcs.diffBoardBbox, false);
        }
        scheduleDraw();
      });
    }


    function syncBlinkControls(panelEl) {
      const root = panelEl || rt.revUi.panel;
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
      if (rt.revUi.blinkTimerId != null) {
        clearInterval(rt.revUi.blinkTimerId);
        rt.revUi.blinkTimerId = null;
      }
    }


    function pauseBlinkPlayback() {
      if (state.vcs.blinkPlaying) {
        rt.resolveDeps().AppStore.patchVcs({ blinkPlaying: false }, { silent: true });
      }
      stopBlinkLoop();
      syncBlinkControls(rt.revUi.panel);
    }


    function stepBlinkFrame() {
      const nextShowHead = !state.vcs.blinkShowHead;
      rt.resolveDeps().AppStore.patchVcs({ blinkShowHead: nextShowHead }, { silent: true });
      syncBlinkControls(rt.revUi.panel);
      scheduleDraw();
    }


    function bindBlinkEnvListeners() {
      rt.revUi.disposeBlinkEnvListeners?.();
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
      rt.revUi.disposeBlinkEnvListeners = () => {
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
      if (rt.revUi.blinkTimerId != null) return;
      rt.resolveDeps().AppStore.patchVcs({ lastBlinkTick: performance.now() }, { silent: true });
      rt.revUi.blinkTimerId = setInterval(() => {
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
          rt.resolveDeps().AppStore.patchVcs({
            lastBlinkTick: now,
            blinkShowHead: !state.vcs.blinkShowHead,
          }, { silent: true });
          const badge = rt.revUi.panel && rt.revUi.panel.querySelector('#wsRevBlinkRole');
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
      const pins = rt.currentReviewData().pins || [];
      for (let i = pins.length - 1; i >= 0; i--) {
        const p = pins[i];
        if (rt.revUi.hideResolvedPins && p.status === 'resolved') continue;
        if (Math.hypot(wx - Number(p.x_mm || 0), wy - Number(p.y_mm || 0)) <= pinTol) {
          return { kind: 'pin', item: p, index: i + 1 };
        }
      }
      const spatial = rt.ensureDiffSpatial(diff);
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

      return {
        getCachedLayerDraw,
        blitCachedLayer,
        drawCrosshair,
        findSnapPoint,
        getRulerSegment,
        updateRulerStatus,
        drawRuler,
        drawFocusRing,
        drawReviewPins,
        prepCanvas,
        drawFrame,
        scheduleDraw,
        refitAndDrawCanvas,
        syncBlinkControls,
        stopBlinkLoop,
        pauseBlinkPlayback,
        stepBlinkFrame,
        bindBlinkEnvListeners,
        startBlinkLoop,
        hitTestCanvas,
      };
    }

    return { create };
  })();
