  // ===== 2D PCB Canvas Highlight, Probe & Ruler Overlay Passes =====
  const PcbCanvasRenderOverlays = (() => {
    function _load(file, globalKey) {
      if (typeof loadSibling === 'function') return loadSibling(file, globalKey);
      if (typeof globalThis !== 'undefined' && globalThis[globalKey]) return globalThis[globalKey];
      return null;
    }
    /** @type {typeof PcbCanvasPalette} */
    const _pal = (typeof PcbCanvasPalette !== 'undefined')
      ? PcbCanvasPalette
      : _load('pcb_canvas_palette.js', 'PcbCanvasPalette');
    const SUBSTRATE_STYLE = _pal.SUBSTRATE_STYLE;
    const MAX_GRID_LINES = _pal.MAX_GRID_LINES;
    const finiteOr = _pal.finiteOr;
    const passes = {
      _drawCopperSegmentHighlights(ctx) {
        if (!this.highlightEnabled.copper) return;
        const segs = this.highlights.copperSegments;
        if (!segs || segs.length === 0) return;
        const effLayer = this._effectiveLayer();

        ctx.save();
        ctx.lineCap = 'round';
        for (let i = 0; i < segs.length; i += 1) {
          const s = segs[i];
          if (s.layer && !this._matchLayer(s.layer, effLayer)) continue;
          const x1 = finiteOr(s.x1, NaN);
          const y1 = finiteOr(s.y1, NaN);
          const x2 = finiteOr(s.x2, NaN);
          const y2 = finiteOr(s.y2, NaN);
          if (![x1, y1, x2, y2].every(Number.isFinite)) continue;
          const [sx1, sy1] = this.worldToScreen(x1, y1);
          const [sx2, sy2] = this.worldToScreen(x2, y2);
          const baseW = Math.max(2.5, finiteOr(s.w, 0.3) * this.cam.scale);

          if (s.targetW && Number.isFinite(Number(s.targetW))) {
            const targetPx = Math.max(baseW + 3, Number(s.targetW) * this.cam.scale);
            ctx.save();
            ctx.setLineDash([5, 3]);
            ctx.strokeStyle = SUBSTRATE_STYLE.modWarn;
            ctx.lineWidth = targetPx;
            ctx.globalAlpha = 0.35;
            ctx.beginPath();
            ctx.moveTo(sx1, sy1);
            ctx.lineTo(sx2, sy2);
            ctx.stroke();
            ctx.restore();
          }

          ctx.strokeStyle = SUBSTRATE_STYLE.copperHiGlow;
          ctx.lineWidth = baseW + 6;
          ctx.beginPath();
          ctx.moveTo(sx1, sy1);
          ctx.lineTo(sx2, sy2);
          ctx.stroke();

          ctx.strokeStyle = SUBSTRATE_STYLE.copperHi;
          ctx.lineWidth = baseW;
          ctx.beginPath();
          ctx.moveTo(sx1, sy1);
          ctx.lineTo(sx2, sy2);
          ctx.stroke();
        }
        ctx.restore();
      },

      _drawViaHighlights(ctx) {
        if (!this.highlightEnabled.vias) return;
        const hiVias = this.highlights.vias;
        if (!hiVias || hiVias.length === 0) return;

        ctx.save();
        for (let i = 0; i < hiVias.length; i += 1) {
          const v = hiVias[i];
          const xMm = finiteOr(v.xMm !== undefined ? v.xMm : v.x, NaN);
          const yMm = finiteOr(v.yMm !== undefined ? v.yMm : v.y, NaN);
          if (!Number.isFinite(xMm) || !Number.isFinite(yMm)) continue;
          const [vx, vy] = this.worldToScreen(xMm, yMm);
          const sev = String(v.severity || '').toLowerCase();
          const color = (sev === 'error' || sev === 'fail' || sev === 'high' || sev === 'overload')
            ? SUBSTRATE_STYLE.viaHiErr
            : (sev === 'warn' || sev === 'warning' || sev === 'medium')
              ? SUBSTRATE_STYLE.viaHiWarn
              : SUBSTRATE_STYLE.viaHiInfo;

          ctx.beginPath();
          ctx.arc(vx, vy, 11.5, 0, Math.PI * 2);
          ctx.fillStyle = color;
          ctx.globalAlpha = 0.22;
          ctx.fill();
          ctx.globalAlpha = 1;

          ctx.beginPath();
          ctx.arc(vx, vy, 8.5, 0, Math.PI * 2);
          ctx.strokeStyle = color;
          ctx.lineWidth = 2.0;
          ctx.stroke();

          ctx.beginPath();
          ctx.moveTo(vx - 13, vy); ctx.lineTo(vx - 6, vy);
          ctx.moveTo(vx + 6, vy); ctx.lineTo(vx + 13, vy);
          ctx.moveTo(vx, vy - 13); ctx.lineTo(vx, vy - 6);
          ctx.moveTo(vx, vy + 6); ctx.lineTo(vx, vy + 13);
          ctx.strokeStyle = color;
          ctx.lineWidth = 1.4;
          ctx.stroke();
        }
        ctx.restore();
      },

      _drawModifiedPoints(ctx, theme) {
        this.patchHitboxes = [];
        if (!this.highlightEnabled.modifiedPoints) return;
        const pts = this.highlights.modifiedPoints;
        if (!pts || pts.length === 0) return;

        const accent = (theme && theme.accent) || SUBSTRATE_STYLE.modChecked;
        const accentOn = (theme && theme.accentOn) || SUBSTRATE_STYLE.white;
        const passCol = (theme && theme.verdictPass) || SUBSTRATE_STYLE.modApplied;
        const warnCol = (theme && theme.verdictWarn) || SUBSTRATE_STYLE.modWarn;
        const failCol = (theme && theme.verdictFail) || SUBSTRATE_STYLE.modErr;
        const pulse = 1 + 0.14 * Math.sin(this._pulsePhase);
        const placedBadgeRects = [];
        const cw = this.viewport.width || 800;
        const ch = this.viewport.height || 400;

        const rectsOverlap = (a, b, pad) => (
          a[0] < b[0] + b[2] + pad &&
          a[0] + a[2] + pad > b[0] &&
          a[1] < b[1] + b[3] + pad &&
          a[1] + a[3] + pad > b[1]
        );

        const placeBadgeRect = (vx, vy, tw, th) => {
          const offsets = [
            [8, -14],
            [8, 4],
            [-tw - 8, -14],
            [-tw - 8, 4],
            [-tw / 2, -22],
            [-tw / 2, 10],
            [18, -24],
            [18, 12],
            [-tw - 18, -24],
            [-tw - 18, 12],
            [8, -32],
            [8, 20],
            [-tw - 8, -32],
            [-tw - 8, 20],
          ];
          let chosen = null;
          for (let k = 0; k < offsets.length; k += 1) {
            const bx = Math.max(4, Math.min(cw - tw - 4, vx + offsets[k][0]));
            const by = Math.max(4, Math.min(ch - th - 4, vy + offsets[k][1]));
            const cand = [bx, by, tw, th];
            let collides = false;
            for (let j = 0; j < placedBadgeRects.length; j += 1) {
              if (rectsOverlap(cand, placedBadgeRects[j], 2.5)) {
                collides = true;
                break;
              }
            }
            if (!collides) {
              chosen = cand;
              break;
            }
          }
          if (!chosen) {
            let bx = Math.max(4, Math.min(cw - tw - 4, vx + 8));
            let by = Math.max(4, Math.min(ch - th - 4, vy - 14));
            for (let step = 1; step <= 8; step += 1) {
              const cand = [bx, Math.max(4, Math.min(ch - th - 4, by + (step % 2 === 0 ? step * 9 : -step * 9))), tw, th];
              let collides = false;
              for (let j = 0; j < placedBadgeRects.length; j += 1) {
                if (rectsOverlap(cand, placedBadgeRects[j], 2)) {
                  collides = true;
                  break;
                }
              }
              if (!collides) {
                chosen = cand;
                break;
              }
            }
            if (!chosen) chosen = [bx, by, tw, th];
          }
          placedBadgeRects.push(chosen);
          return chosen;
        };

        const effLayer = this._effectiveLayer();
        for (let i = 0; i < pts.length; i += 1) {
          const mp = pts[i];
          if (mp.layer && !this._matchLayer(mp.layer, effLayer) && !String(mp.layer).includes('->')) {
            continue;
          }

          const widenSegs = (Array.isArray(mp.segmentsMm) && mp.segmentsMm.length > 0)
            ? mp.segmentsMm
            : ((Array.isArray(mp.startMm) && Array.isArray(mp.endMm) && mp.startMm.length >= 2 && mp.endMm.length >= 2)
              ? [[mp.startMm, mp.endMm]]
              : null);
          if (widenSegs && widenSegs.length > 0) {
            const targetPx = Math.max(6, finiteOr(mp.targetWidthMm, 0.5) * this.cam.scale);
            const strokeCol = mp.applied ? passCol : (mp.checked ? SUBSTRATE_STYLE.modFocus : warnCol);
            const buildChainPath = (c) => {
              c.beginPath();
              let prevEnd = null;
              for (let sIdx = 0; sIdx < widenSegs.length; sIdx += 1) {
                const seg = widenSegs[sIdx];
                if (!seg || seg.length < 2) continue;
                const [sx1, sy1] = this.worldToScreen(seg[0][0], seg[0][1]);
                const [sx2, sy2] = this.worldToScreen(seg[1][0], seg[1][1]);
                const cont = prevEnd && Math.hypot(sx1 - prevEnd[0], sy1 - prevEnd[1]) <= 1.5;
                if (!cont) {
                  c.moveTo(sx1, sy1);
                }
                c.lineTo(sx2, sy2);
                prevEnd = [sx2, sy2];
              }
            };
            ctx.save();
            ctx.lineCap = 'round';
            ctx.lineJoin = 'round';
            ctx.strokeStyle = strokeCol;
            ctx.lineWidth = targetPx;
            ctx.globalAlpha = 0.34;
            buildChainPath(ctx);
            ctx.stroke();
            ctx.globalAlpha = 0.95;
            ctx.setLineDash([6, 4]);
            ctx.lineWidth = 1.8;
            buildChainPath(ctx);
            ctx.stroke();
            ctx.restore();
          }

          const xMm = finiteOr(mp.xMm, NaN);
          const yMm = finiteOr(mp.yMm, NaN);
          if (!Number.isFinite(xMm) || !Number.isFinite(yMm)) continue;
          const [vx, vy] = this.worldToScreen(xMm, yMm);

          if (mp.kind === 'hotspot') {
            this.patchHitboxes.push({
              kind: 'hotspot',
              hoverKey: mp.hoverKey || ('hs_' + i),
              idx: mp.idx != null ? mp.idx : i,
              item: mp.item || null,
              cx: vx,
              cy: vy,
              radius: 12,
              xMm,
              yMm,
              layer: mp.layer || '',
              net: mp.net || '',
            });
            ctx.save();
            if (mp.hovered || mp.focused) {
              ctx.beginPath();
              ctx.arc(vx, vy, 12.5 * pulse, 0, Math.PI * 2);
              ctx.fillStyle = 'rgba(255, 77, 79, 0.28)';
              ctx.fill();
            }
            ctx.beginPath();
            ctx.arc(vx, vy, mp.hovered || mp.focused ? 9.0 : 7.5, 0, Math.PI * 2);
            ctx.fillStyle = failCol;
            ctx.fill();
            ctx.lineWidth = mp.hovered || mp.focused ? 2.2 : 1.5;
            ctx.strokeStyle = accentOn;
            ctx.stroke();
            ctx.fillStyle = accentOn;
            ctx.font = 'bold 11px Consolas, monospace';
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(String(mp.tag || ''), vx, vy + 0.5);
            ctx.restore();
            continue;
          }

          if (mp.kind === 'split') {
            this.patchHitboxes.push({
              kind: 'split',
              hoverKey: mp.hoverKey || ('sp_' + i),
              idx: mp.idx != null ? mp.idx : i,
              item: mp.item || null,
              cx: vx,
              cy: vy,
              radius: 13,
              xMm,
              yMm,
              layer: mp.layer || '',
              net: mp.net || '',
            });
            ctx.save();
            if (mp.hovered || mp.focused) {
              const halfW = 11;
              const halfH = 11;
              const cLen = 4.5;
              const x0 = vx - halfW;
              const y0 = vy - halfH;
              const x1 = vx + halfW;
              const y1 = vy + halfH;
              ctx.strokeStyle = 'rgba(0, 229, 255, 0.55)';
              ctx.lineWidth = 1.0;
              ctx.setLineDash([3, 2]);
              ctx.strokeRect(x0, y0, halfW * 2, halfH * 2);
              ctx.setLineDash([]);
              ctx.strokeStyle = accentOn;
              ctx.lineWidth = 1.8;
              ctx.beginPath();
              ctx.moveTo(x0, y0 + cLen); ctx.lineTo(x0, y0); ctx.lineTo(x0 + cLen, y0);
              ctx.moveTo(x1 - cLen, y0); ctx.lineTo(x1, y0); ctx.lineTo(x1, y0 + cLen);
              ctx.moveTo(x0, y1 - cLen); ctx.lineTo(x0, y1); ctx.lineTo(x0 + cLen, y1);
              ctx.moveTo(x1 - cLen, y1); ctx.lineTo(x1, y1); ctx.lineTo(x1, y1 - cLen);
              ctx.stroke();
            } else {
              const dRad = 6.0;
              ctx.beginPath();
              ctx.moveTo(vx, vy - dRad);
              ctx.lineTo(vx + dRad, vy);
              ctx.lineTo(vx, vy + dRad);
              ctx.lineTo(vx - dRad, vy);
              ctx.closePath();
              ctx.fillStyle = accent;
              ctx.fill();
              ctx.lineWidth = 1.25;
              ctx.strokeStyle = accentOn;
              ctx.stroke();
            }
            ctx.restore();
            continue;
          }

          let badgeRect = null;
          if (mp.tag) {
            ctx.save();
            ctx.font = 'bold 11px Consolas, monospace';
            const twEst = ctx.measureText(mp.tag).width + 6;
            badgeRect = placeBadgeRect(vx, vy, twEst, 14);
            ctx.restore();
          }
          if (mp.patch) {
            this.patchHitboxes.push({
              kind: 'patch',
              hoverKey: mp.hoverKey || mp.patch.patch_id || ('patch_' + i),
              idx: mp.idx != null ? mp.idx : i,
              patch: mp.patch,
              item: mp.patch,
              cx: vx,
              cy: vy,
              radius: 14,
              badgeRect,
              xMm,
              yMm,
              layer: mp.layer || '',
              net: mp.patch.net || '',
              applied: Boolean(mp.applied),
              checked: Boolean(mp.checked),
            });
          }

          ctx.save();
          if (mp.checked || mp.hovered || mp.focused) {
            ctx.beginPath();
            ctx.arc(vx, vy, (mp.hovered || mp.focused ? 13.5 : 10.5) * pulse, 0, Math.PI * 2);
            ctx.fillStyle = mp.applied
              ? 'rgba(82, 196, 26, 0.26)'
              : (mp.hovered || mp.focused ? 'rgba(0, 229, 255, 0.30)' : 'rgba(24, 144, 255, 0.22)');
            ctx.fill();
          }

          ctx.beginPath();
          ctx.setLineDash(mp.applied ? [] : [3.5, 2.5]);
          ctx.arc(vx, vy, 8.2, 0, Math.PI * 2);
          ctx.lineWidth = mp.hovered || mp.focused ? 2.4 : (mp.checked ? 2.0 : 1.5);
          ctx.strokeStyle = mp.applied
            ? passCol
            : (mp.checked ? accent : (mp.nativeSupported !== false ? accentOn : warnCol));
          ctx.stroke();
          ctx.setLineDash([]);

          ctx.beginPath();
          ctx.arc(vx, vy, 3.0, 0, Math.PI * 2);
          ctx.fillStyle = mp.applied ? passCol : (mp.checked ? warnCol : SUBSTRATE_STYLE.bg);
          ctx.fill();
          ctx.lineWidth = 1.1;
          ctx.strokeStyle = accentOn;
          ctx.stroke();

          if (mp.tag && badgeRect) {
            const [bx, by, tw, th] = badgeRect;
            const bcx = bx + tw * 0.5;
            const bcy = by + th * 0.5;
            if (Math.hypot(bcx - vx, bcy - vy) > 18) {
              const anchorX = Math.max(bx, Math.min(bx + tw, vx));
              const anchorY = Math.max(by, Math.min(by + th, vy));
              ctx.beginPath();
              ctx.moveTo(vx, vy);
              ctx.lineTo(anchorX, anchorY);
              ctx.strokeStyle = mp.checked ? accent : 'rgba(255, 255, 255, 0.55)';
              ctx.lineWidth = 1.0;
              ctx.stroke();
            }
            ctx.font = 'bold 11px Consolas, monospace';
            ctx.fillStyle = mp.applied
              ? SUBSTRATE_STYLE.badgeBgApplied
              : (mp.checked ? SUBSTRATE_STYLE.badgeBgChecked : SUBSTRATE_STYLE.badgeBgDark);
            ctx.fillRect(bx, by, tw, th);
            ctx.strokeStyle = mp.checked || mp.hovered ? accent : 'rgba(255, 255, 255, 0.45)';
            ctx.lineWidth = mp.hovered ? 1.4 : 0.8;
            ctx.strokeRect(bx, by, tw, th);
            ctx.fillStyle = accentOn;
            ctx.textAlign = 'left';
            ctx.textBaseline = 'middle';
            ctx.fillText(mp.tag, bx + 3, by + 7.5);
          }
          ctx.restore();
        }
      },

      _drawActiveTarget(ctx, theme) {
        const tgt = this.activeTarget;
        if (!tgt || tgt.xMm == null || tgt.yMm == null) return;
        if (!Number.isFinite(Number(tgt.xMm)) || !Number.isFinite(Number(tgt.yMm))) return;
        const effLayer = this._effectiveLayer();
        if (tgt.layer && !this._matchLayer(tgt.layer, effLayer) && !String(tgt.layer).includes('->')) {
          return;
        }
        const [tx, ty] = this.worldToScreen(Number(tgt.xMm), Number(tgt.yMm));
        const accent = (theme && theme.accent) || SUBSTRATE_STYLE.modFocus;
        const accentOn = (theme && theme.accentOn) || SUBSTRATE_STYLE.white;

        ctx.save();
        ctx.beginPath();
        ctx.arc(tx, ty, 12.5, 0, Math.PI * 2);
        ctx.lineWidth = 4;
        ctx.strokeStyle = SUBSTRATE_STYLE.blackOverlay;
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(tx, ty, 12.5, 0, Math.PI * 2);
        ctx.lineWidth = 2;
        ctx.strokeStyle = accent;
        ctx.stroke();

        ctx.beginPath();
        ctx.moveTo(tx - 18, ty); ctx.lineTo(tx - 8, ty);
        ctx.moveTo(tx + 8, ty); ctx.lineTo(tx + 18, ty);
        ctx.moveTo(tx, ty - 18); ctx.lineTo(tx, ty - 8);
        ctx.moveTo(tx, ty + 8); ctx.lineTo(tx, ty + 18);
        ctx.lineWidth = 3;
        ctx.strokeStyle = SUBSTRATE_STYLE.blackOverlay;
        ctx.stroke();
        ctx.lineWidth = 1.6;
        ctx.strokeStyle = accentOn;
        ctx.stroke();
        ctx.restore();
      },

      _drawProbeOverlay(ctx, theme) {
        const probe = this.probe;
        const pins = Array.isArray(this.pins) ? this.pins : [];
        const accentOn = (theme && theme.accentOn) || SUBSTRATE_STYLE.white;
        const colA = SUBSTRATE_STYLE.modFocus || 'rgb(0, 229, 255)';
        const colB = SUBSTRATE_STYLE.modWarn || 'rgb(250, 173, 20)';
        const colPin = SUBSTRATE_STYLE.compHi || 'rgb(82, 232, 152)';
        const halo = SUBSTRATE_STYLE.blackOverlay || 'rgba(0, 0, 0, 0.72)';
        const badgeBg = SUBSTRATE_STYLE.badgeBgDark || 'rgba(28, 33, 42, 0.90)';

        const drawPin = (x, y, tag, color, isLiveTarget, snapped, otherLayer) => {
          ctx.save();
          if (otherLayer) ctx.globalAlpha = 0.72;
          if (snapped || otherLayer) {
            ctx.beginPath();
            ctx.arc(x, y, 11, 0, Math.PI * 2);
            ctx.lineWidth = 1.4;
            ctx.strokeStyle = color;
            ctx.setLineDash([2.5, 2]);
            ctx.stroke();
            ctx.setLineDash([]);
          }
          // Crosshair ticks
          ctx.beginPath();
          ctx.moveTo(x - 12, y); ctx.lineTo(x - 6, y);
          ctx.moveTo(x + 6, y); ctx.lineTo(x + 12, y);
          ctx.moveTo(x, y - 12); ctx.lineTo(x, y - 6);
          ctx.moveTo(x, y + 6); ctx.lineTo(x, y + 12);
          ctx.lineWidth = 2.8;
          ctx.strokeStyle = halo;
          ctx.stroke();
          ctx.lineWidth = 1.4;
          ctx.strokeStyle = accentOn;
          ctx.stroke();

          // Center pin circle
          ctx.beginPath();
          ctx.arc(x, y, isLiveTarget ? 4.5 : 5.5, 0, Math.PI * 2);
          if (isLiveTarget) {
            ctx.lineWidth = 3.2;
            ctx.strokeStyle = halo;
            ctx.stroke();
            ctx.lineWidth = 1.8;
            ctx.strokeStyle = color;
            ctx.stroke();
          } else {
            ctx.fillStyle = color;
            ctx.fill();
            ctx.lineWidth = 2.6;
            ctx.strokeStyle = halo;
            ctx.stroke();
            ctx.lineWidth = 1.4;
            ctx.strokeStyle = accentOn;
            ctx.stroke();
          }

          if (tag) {
            ctx.font = 'bold 11px Consolas, monospace';
            const tw = ctx.measureText(tag).width + 8;
            const th = 16;
            const cw = this.viewport.width || 640;
            const ch = this.viewport.height || 420;
            const band = this._showRulers && cw >= 120 && ch >= 80 ? 20 : 4;
            let bx = x + 10;
            let by = y - th - 6;
            if (bx + tw > cw - 4) bx = x - tw - 10;
            if (by < band) by = y + 8;
            bx = Math.max(band, Math.min(cw - tw - 4, bx));
            by = Math.max(band, Math.min(ch - th - 4, by));
            ctx.fillStyle = badgeBg;
            ctx.fillRect(bx, by, tw, th);
            ctx.strokeStyle = color;
            ctx.lineWidth = 1.1;
            ctx.strokeRect(bx, by, tw, th);
            ctx.fillStyle = accentOn;
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(tag, bx + tw * 0.5, by + th * 0.5 + 0.5);
          }
          ctx.restore();
        };

        // Draw persistent named pins across all layers
        for (let i = 0; i < pins.length; i += 1) {
          const pin = pins[i];
          if (!pin) continue;
          const [px, py] = this.worldToScreen(pin.xMm, pin.yMm);
          if (!Number.isFinite(px) || !Number.isFinite(py)) continue;
          const otherLayer = Boolean(pin.layer && this.activeLayer && pin.layer !== this.activeLayer);
          const tag = otherLayer ? (pin.name + '@' + pin.layer) : (pin.name || ('P' + (i + 1)));
          drawPin(px, py, tag, colPin, false, Boolean(pin.snapKind), otherLayer);
        }

        if (!probe) return;
        const hasA = Boolean(probe.a);
        const isProbeMode = typeof this.isProbeMode === 'function' ? this.isProbeMode() : this.interactionMode === 'probe';
        if (!hasA) {
          // Show subtle snap ring when hovering a via/pad in probe mode before click 1
          if (isProbeMode && probe.cursor && probe.cursor.snapKind) {
            const [sx, sy] = this.worldToScreen(probe.cursor.xMm, probe.cursor.yMm);
            if (Number.isFinite(sx) && Number.isFinite(sy)) {
              ctx.save();
              ctx.beginPath();
              ctx.arc(sx, sy, 9.5, 0, Math.PI * 2);
              ctx.lineWidth = 3.2;
              ctx.strokeStyle = SUBSTRATE_STYLE.blackOverlay;
              ctx.stroke();
              ctx.lineWidth = 1.6;
              ctx.strokeStyle = SUBSTRATE_STYLE.modFocus;
              ctx.stroke();
              ctx.restore();
            }
          }
          return;
        }

        const meas = typeof this.getProbeMeasurement === 'function' ? this.getProbeMeasurement() : null;
        if (!meas || !meas.a) return;
        const [ax, ay] = this.worldToScreen(meas.a.xMm, meas.a.yMm);
        if (!Number.isFinite(ax) || !Number.isFinite(ay)) return;

        if (meas.b) {
          const [bx, by] = this.worldToScreen(meas.b.xMm, meas.b.yMm);
          if (Number.isFinite(bx) && Number.isFinite(by)) {
            // Dashed connecting line (dark halo + crisp foreground)
            ctx.save();
            ctx.lineCap = 'round';
            const dash = meas.isLive ? [4, 4] : [6, 4];
            ctx.beginPath();
            ctx.moveTo(ax, ay);
            ctx.lineTo(bx, by);
            ctx.setLineDash(dash);
            ctx.lineWidth = 3.4;
            ctx.strokeStyle = halo;
            ctx.stroke();
            ctx.lineWidth = 1.7;
            ctx.strokeStyle = meas.isLive ? colA : accentOn;
            ctx.stroke();
            ctx.setLineDash([]);
            ctx.restore();

            // Compact midpoint label pill
            const parts = [];
            if (meas.delta !== null && Number.isFinite(meas.delta)) {
              const prefix = meas.maskMode === 'outline' ? 'ΔTb ' : 'Δ ';
              const sign = meas.delta > 0 ? '+' : '';
              const digits = meas.maskMode === 'outline' ? 1 : 2;
              parts.push(prefix + sign + meas.delta.toFixed(digits) + (meas.unit ? (' ' + meas.unit) : ''));
            }
            if (meas.dMm !== null && Number.isFinite(meas.dMm)) {
              parts.push(meas.dMm.toFixed(2) + ' mm');
            }
            if (parts.length > 0) {
              const labelText = parts.join(' · ');
              ctx.save();
              ctx.font = 'bold 11px Consolas, monospace';
              const tw = ctx.measureText(labelText).width + 10;
              const th = 18;
              const cw = this.viewport.width || 640;
              const ch = this.viewport.height || 420;
              const band = this._showRulers && cw >= 120 && ch >= 80 ? 20 : 4;
              const mx = (ax + bx) * 0.5;
              const my = (ay + by) * 0.5;
              const segLen = Math.hypot(bx - ax, by - ay);
              let ox = 0;
              let oy = -16;
              if (segLen > 1) {
                const nx = -(by - ay) / segLen;
                const ny = (bx - ax) / segLen;
                ox = nx * 14;
                oy = ny * 14;
                if (oy > 0) { ox = -ox; oy = -oy; }
              }
              const lx = Math.max(band, Math.min(cw - tw - 4, mx + ox - tw * 0.5));
              const ly = Math.max(band, Math.min(ch - th - 4, my + oy - th * 0.5));
              ctx.fillStyle = badgeBg;
              ctx.fillRect(lx, ly, tw, th);
              ctx.strokeStyle = meas.isLive ? colA : colB;
              ctx.lineWidth = 1.1;
              ctx.strokeRect(lx, ly, tw, th);
              ctx.fillStyle = accentOn;
              ctx.textAlign = 'center';
              ctx.textBaseline = 'middle';
              ctx.fillText(labelText, lx + tw * 0.5, ly + th * 0.5 + 0.5);
              ctx.restore();
            }

            const bOther = Boolean(meas.b.layer && this.activeLayer && meas.b.layer !== this.activeLayer);
            const bTag = meas.isLive ? '' : (meas.isCrossLayer && meas.b.layer ? ('B@' + meas.b.layer) : 'B');
            drawPin(bx, by, bTag, colB, meas.isLive, Boolean(meas.b.snapKind), bOther);
          }
        }

        const aOther = Boolean(meas.a.layer && this.activeLayer && meas.a.layer !== this.activeLayer);
        const aTag = (meas.isCrossLayer && meas.a.layer) ? ('A@' + meas.a.layer) : 'A';
        drawPin(ax, ay, aTag, colA, false, Boolean(meas.a.snapKind), aOther);
      },

      _drawRulers(ctx, cw, ch, ruler = this._rulerMetrics()) {
        if (cw < 120 || ch < 80 || !ruler) return;
        const band = 18;
        const { unit, step, pitch } = ruler;
        if (!Number.isFinite(pitch) || pitch < 1 || !Number.isFinite(step) || step <= 0) return;
        const [originX, originY] = this.worldToScreen(0, 0);
        if (!Number.isFinite(originX) || !Number.isFinite(originY)) return;
        const ink = this._isLightTheme ? 'rgb(38,55,70)' : 'rgb(237,242,247)';
        ctx.save();
        ctx.fillStyle = this._isLightTheme ? 'rgba(237,242,246,0.78)' : 'rgba(24,30,38,0.68)';
        ctx.fillRect(0, 0, cw, band);
        ctx.fillRect(0, band, band, ch - band);
        ctx.fillStyle = ink;
        ctx.strokeStyle = this._isLightTheme ? 'rgba(38,55,70,0.65)' : 'rgba(237,242,247,0.72)';
        ctx.lineWidth = 1;
        ctx.font = '11px Consolas, monospace';
        ctx.textBaseline = 'middle';
        ctx.textAlign = 'center';
        ctx.fillText(unit, band / 2, band / 2, band - 1);
        ctx.textAlign = 'left';

        // Exclude the unit corner at the start of X and the end of rotated Y.
        const drawAxis = (start, end, origin) => {
          const first = Math.ceil((start - origin) / pitch);
          const last = Math.floor((end - origin) / pitch);
          const count = Math.min(MAX_GRID_LINES, Math.max(0, last - first + 1));
          ctx.beginPath();
          for (let offset = 0; offset < count; offset++) {
            const i = first + offset;
            const pos = Math.floor(origin + i * pitch) + 0.5;
            const major = i % 10 === 0;
            const size = major ? band - 1 : i % 5 === 0 ? 7 : 4;
            ctx.moveTo(pos, band);
            ctx.lineTo(pos, band - size);
            if (!major) continue;
            const label = String(Number((i * step / 10).toFixed(6)));
            const width = ctx.measureText(label).width;
            if (width + 6 > pitch * 10 || pos + width + 4 > end) continue;
            ctx.fillText(label, pos + 3, 6.5);
          }
          ctx.stroke();
        };
        drawAxis(band, cw, originX);
        ctx.translate(0, ch);
        ctx.rotate(-Math.PI / 2);
        drawAxis(0, ch - band, ch - originY);
        ctx.restore();
      },
    };

    const api = { passes };
    if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
      Object.assign(globalThis, { PcbCanvasRenderOverlays: api });
    }
    if (typeof module !== 'undefined' && module.exports) {
      Object.assign(module, { exports: api });
    }
    return api;
  })();
