  // ===== 2D PCB Canvas Component & Reference Tag Rendering Passes =====
  const PcbCanvasRenderComponents = (() => {
    function _load(file, globalKey) {
      if (typeof loadSibling === 'function') return loadSibling(file, globalKey);
      if (typeof globalThis !== 'undefined' && globalThis[globalKey]) return globalThis[globalKey];
      return null;
    }
    /** @type {typeof PcbCanvasPalette} */
    const _pal = (typeof PcbCanvasPalette !== 'undefined')
      ? PcbCanvasPalette
      : _load('pcb_canvas_palette.js', 'PcbCanvasPalette');
    /** @type {typeof PcbCanvasSpatial} */
    const _spatial = (typeof PcbCanvasSpatial !== 'undefined')
      ? PcbCanvasSpatial
      : _load('pcb_canvas_spatial.js', 'PcbCanvasSpatial');
    const SUBSTRATE_STYLE = _pal.SUBSTRATE_STYLE;
    const finiteOr = _pal.finiteOr;
    const ensureBucketSpatial = _spatial.ensureBucketSpatial;
    const querySpatialRange = _spatial.querySpatialRange;
    const TAG_FONT = 'bold 11px Consolas, monospace';
    const TAG_WIDTH_CACHE_MAX = 4096;

    const passes = {
      _placeAndDrawComponentTags(ctx, hiTagItems) {
        if (!hiTagItems || hiTagItems.length === 0) return;
        const cw = this.viewport.width || 640;
        const ch = this.viewport.height || 420;
        const rBand = (cw >= 120 && ch >= 80) ? 18 : 0;
        const rightInset = (this.viewOptions && this.viewOptions.rightInsetPx) || 0;
        const minBx = rBand + 3;
        const minBy = rBand + 3;
        const maxBx = Math.max(minBx + 36, cw - rightInset - 4);
        const maxBy = Math.max(minBy + 18, ch - 4);
        const th = 15;

        const overlapsRect = (ax, ay, aw, ah, b, pad) => (
          ax < b[0] + b[2] + pad &&
          ax + aw + pad > b[0] &&
          ay < b[1] + b[3] + pad &&
          ay + ah + pad > b[1]
        );

        const courtyardBoxes = hiTagItems.map((it) => [
          it.cx - it.hw, it.cy - it.hh, it.hw * 2, it.hh * 2, it.c.ref,
        ]);

        const order = hiTagItems.slice().sort((a, b) =>
          Number(Boolean(b.hi.active)) - Number(Boolean(a.hi.active))
          || ((b.hi.priority || 0) - (a.hi.priority || 0)),
        );

        const cellSize = Math.max(48, Math.ceil(Math.max(cw, ch) / 48));
        const invCell = 1 / cellSize;
        const gridCols = Math.max(1, Math.ceil(cw * invCell));
        const gridRows = Math.max(1, Math.ceil(ch * invCell));
        const cellCount = gridCols * gridRows;
        const courtyardGrid = new Array(cellCount);
        const placedGrid = new Array(cellCount);
        const insertBox = (grid, box, itemIdx) => {
          const c0 = Math.max(0, Math.min(gridCols - 1, Math.floor(box[0] * invCell)));
          const c1 = Math.max(0, Math.min(gridCols - 1, Math.floor((box[0] + box[2]) * invCell)));
          const r0 = Math.max(0, Math.min(gridRows - 1, Math.floor(box[1] * invCell)));
          const r1 = Math.max(0, Math.min(gridRows - 1, Math.floor((box[1] + box[3]) * invCell)));
          for (let r = r0; r <= r1; r += 1) {
            const rowOff = r * gridCols;
            for (let c = c0; c <= c1; c += 1) {
              const ci = rowOff + c;
              let list = grid[ci];
              if (!list) {
                list = [];
                grid[ci] = list;
              }
              list.push(itemIdx);
            }
          }
        };
        for (let j = 0; j < courtyardBoxes.length; j += 1) {
          insertBox(courtyardGrid, courtyardBoxes[j], j);
        }
        const seenPlaced = new Int32Array(order.length);
        const seenCourtyard = new Int32Array(courtyardBoxes.length);
        const candX = new Float64Array(10);
        const candY = new Float64Array(10);
        let queryStamp = 0;

        ctx.font = TAG_FONT;
        if (!this._tagWidthCache || this._tagWidthCacheFont !== TAG_FONT) {
          this._tagWidthCache = new Map();
          this._tagWidthCacheFont = TAG_FONT;
        }
        const tagWidthCache = this._tagWidthCache;
        const placed = [];
        const maxYLimit = Math.max(minBy, maxBy - th);
        for (let idx = 0; idx < order.length; idx += 1) {
          const it = order[idx];
          const tag = it.hi.label || it.c.ref;
          let tw = tagWidthCache.get(tag);
          if (tw === undefined) {
            tw = Math.ceil(ctx.measureText(tag).width) + 8;
            if (tagWidthCache.size >= TAG_WIDTH_CACHE_MAX) tagWidthCache.clear();
            tagWidthCache.set(tag, tw);
          }
          it.tag = tag;
          it.tw = tw;
          it.th = th;
          const { cx, cy, hw, hh } = it;
          const maxXLimit = Math.max(minBx, maxBx - tw);
          candX[0] = cx - tw * 0.5; candY[0] = cy - hh - th - 2;
          candX[1] = cx - tw * 0.5; candY[1] = cy + hh + 3;
          candX[2] = cx + hw + 5; candY[2] = cy - th * 0.5;
          candX[3] = cx - hw - tw - 5; candY[3] = cy - th * 0.5;
          candX[4] = cx + hw + 4; candY[4] = cy - hh - th - 2;
          candX[5] = cx - hw - tw - 4; candY[5] = cy - hh - th - 2;
          candX[6] = cx + hw + 4; candY[6] = cy + hh + 2;
          candX[7] = cx - hw - tw - 4; candY[7] = cy + hh + 2;
          candX[8] = cx - tw * 0.5; candY[8] = cy - hh - th - 20;
          candX[9] = cx - tw * 0.5; candY[9] = cy + hh + 20;
          let bestBx = 0;
          let bestBy = 0;
          let hasBest = false;
          let bestScore = Infinity;
          for (let k = 0; k < 10; k += 1) {
            const rawX = candX[k];
            const rawY = candY[k];
            const bx = Math.max(minBx, Math.min(maxXLimit, Math.round(rawX)));
            const by = Math.max(minBy, Math.min(maxYLimit, Math.round(rawY)));
            queryStamp += 1;
            let collidesTag = false;
            const pc0 = Math.max(0, Math.min(gridCols - 1, Math.floor((bx - 3) * invCell)));
            const pc1 = Math.max(0, Math.min(gridCols - 1, Math.floor((bx + tw + 3) * invCell)));
            const pr0 = Math.max(0, Math.min(gridRows - 1, Math.floor((by - 3) * invCell)));
            const pr1 = Math.max(0, Math.min(gridRows - 1, Math.floor((by + th + 3) * invCell)));
            for (let r = pr0; r <= pr1 && !collidesTag; r += 1) {
              const rowOff = r * gridCols;
              for (let c = pc0; c <= pc1 && !collidesTag; c += 1) {
                const list = placedGrid[rowOff + c];
                if (!list) continue;
                for (let n = 0; n < list.length; n += 1) {
                  const pIdx = list[n];
                  if (seenPlaced[pIdx] === queryStamp) continue;
                  seenPlaced[pIdx] = queryStamp;
                  if (overlapsRect(bx, by, tw, th, placed[pIdx], 3)) {
                    collidesTag = true;
                    break;
                  }
                }
              }
            }
            if (collidesTag) continue;
            let score = k * 2.0 + Math.hypot(bx - rawX, by - rawY) * 0.35;
            const cc0 = Math.max(0, Math.min(gridCols - 1, Math.floor((bx - 1) * invCell)));
            const cc1 = Math.max(0, Math.min(gridCols - 1, Math.floor((bx + tw + 1) * invCell)));
            const cr0 = Math.max(0, Math.min(gridRows - 1, Math.floor((by - 1) * invCell)));
            const cr1 = Math.max(0, Math.min(gridRows - 1, Math.floor((by + th + 1) * invCell)));
            for (let r = cr0; r <= cr1; r += 1) {
              const rowOff = r * gridCols;
              for (let c = cc0; c <= cc1; c += 1) {
                const list = courtyardGrid[rowOff + c];
                if (!list) continue;
                for (let n = 0; n < list.length; n += 1) {
                  const j = list[n];
                  if (seenCourtyard[j] === queryStamp) continue;
                  seenCourtyard[j] = queryStamp;
                  const cb = courtyardBoxes[j];
                  if (overlapsRect(bx, by, tw, th, cb, 1)) {
                    score += cb[4] === it.c.ref ? 50 : 95;
                  }
                }
              }
            }
            if (score < bestScore) {
              bestScore = score;
              bestBx = bx;
              bestBy = by;
              hasBest = true;
              if (score < 0.5) break;
            }
          }
          const bestRect = hasBest
            ? [bestBx, bestBy, tw, th]
            : [
              Math.max(minBx, Math.min(maxXLimit, Math.round(cx - tw * 0.5))),
              Math.max(minBy, Math.min(maxYLimit, Math.round(cy - hh - th - 2))),
              tw,
              th,
            ];
          const placedIdx = placed.length;
          placed.push(bestRect);
          insertBox(placedGrid, bestRect, placedIdx);
          it.badgeRect = bestRect;
        }

        const paintOrder = hiTagItems.slice().sort((a, b) =>
          Number(Boolean(a.hi.active)) - Number(Boolean(b.hi.active)),
        );
        ctx.font = TAG_FONT;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        for (let idx = 0; idx < paintOrder.length; idx += 1) {
          const it = paintOrder[idx];
          const [bx, by, tw, bh] = it.badgeRect;
          const strokeCol = it.hi.color || SUBSTRATE_STYLE.compHi;
          const textCol = it.hi.textColor || strokeCol;
          const nearFx = Math.max(it.cx - it.hw, Math.min(it.cx + it.hw, bx + tw * 0.5));
          const nearFy = Math.max(it.cy - it.hh, Math.min(it.cy + it.hh, by + bh * 0.5));
          const nearBx = Math.max(bx, Math.min(bx + tw, nearFx));
          const nearBy = Math.max(by, Math.min(by + bh, nearFy));
          if (Math.hypot(nearBx - nearFx, nearBy - nearFy) > 6) {
            ctx.beginPath();
            ctx.moveTo(nearFx, nearFy);
            ctx.lineTo(nearBx, nearBy);
            ctx.strokeStyle = strokeCol;
            ctx.lineWidth = 1.0;
            ctx.stroke();
          }
          ctx.fillStyle = SUBSTRATE_STYLE.badgeBgDark;
          ctx.fillRect(bx, by, tw, bh);
          ctx.strokeStyle = strokeCol;
          ctx.lineWidth = it.hi.active ? 1.5 : 1.0;
          ctx.strokeRect(bx, by, tw, bh);
          ctx.fillStyle = textCol;
          ctx.fillText(it.tag, bx + tw * 0.5, by + bh * 0.5 + 0.5);

          this.componentHitboxes.push({
            ref: it.c.ref,
            cx: it.cx,
            cy: it.cy,
            hw: it.hw,
            hh: it.hh,
            courtyardRect: [it.cx - it.hw, it.cy - it.hh, it.hw * 2, it.hh * 2],
            badgeRect: [bx, by, tw, bh],
          });
        }
      },

      _drawComponentsStatic(ctx) {
        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const bbox = this.getBoardBbox();
        const scale = this.cam.scale;
        const frustum = this._getWorldFrustum(24);
        const spatial = bucket ? ensureBucketSpatial(bucket, bbox) : null;
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';

        if (isGndProfile) {
          const activeComps = (spatial && spatial.activeComponents && querySpatialRange(spatial.activeComponents, frustum.minX, frustum.minY, frustum.maxX, frustum.maxY))
            || (bucket
              ? bucket.activeComponents
              : (this.scene && Array.isArray(this.scene.components) ? this.scene.components : []));
          if (activeComps.length === 0) return;
          const wantOutlines = Boolean(this.viewOptions.showComponentOutlines);
          const hasFocusRefs = Boolean(this.viewOptions.focusRefSet && this.viewOptions.focusRefSet.size > 0);
          if (!wantOutlines && !hasFocusRefs) return;

          const light = Boolean(this._isLightTheme);
          const focusStroke = light ? 'rgba(15, 82, 136, 0.80)' : 'rgba(116, 195, 255, 0.78)';
          const focusFill = light ? 'rgba(15, 82, 136, 0.08)' : 'rgba(116, 195, 255, 0.09)';
          const focusBadgeBg = light ? 'rgba(255, 255, 255, 0.90)' : SUBSTRATE_STYLE.badgeBgDark;
          const mutedStroke = light ? 'rgba(71, 85, 105, 0.40)' : 'rgba(148, 163, 184, 0.34)';
          const mutedText = light ? 'rgba(30, 41, 59, 0.70)' : 'rgba(203, 213, 225, 0.68)';

          ctx.save();
          for (let i = 0; i < activeComps.length; i += 1) {
            const c = activeComps[i];
            if (!bucket && !this._matchLayer(c.layer, effLayer)) continue;
            const isFocus = this._isFocusComponentRef(c.ref);
            if (!isFocus && !wantOutlines) continue;
            if (!this._compInFrustum(c, frustum)) continue;

            const rawBw = finiteOr(c.w, 0) * scale;
            const rawBh = finiteOr(c.h, 0) * scale;
            if (!isFocus && (rawBw < 18 || rawBh < 12)) continue;

            const [cx, cy] = this.worldToScreen(c.x, c.y);
            const bw = isFocus ? Math.max(6, rawBw || 6) : rawBw;
            const bh = isFocus ? Math.max(6, rawBh || 6) : rawBh;

            ctx.save();
            ctx.translate(cx, cy);
            if (c.angle && Math.abs(c.angle) > 0.1) {
              ctx.rotate((-c.angle * Math.PI) / 180);
            }
            if (isFocus) {
              ctx.fillStyle = focusFill;
              ctx.fillRect(-bw * 0.5, -bh * 0.5, bw, bh);
              ctx.strokeStyle = focusStroke;
              ctx.lineWidth = 1.35;
              ctx.strokeRect(-bw * 0.5, -bh * 0.5, bw, bh);
            } else {
              ctx.strokeStyle = mutedStroke;
              ctx.lineWidth = 0.85;
              ctx.strokeRect(-bw * 0.5, -bh * 0.5, bw, bh);
            }
            ctx.restore();

            if (isFocus && c.ref) {
              const tag = c.ref;
              ctx.font = 'bold 11px Consolas, monospace';
              const tw = ctx.measureText(tag).width + 8;
              const bx = cx - tw * 0.5;
              const by = cy - bh * 0.5 - 16;
              ctx.fillStyle = focusBadgeBg;
              ctx.fillRect(bx, by, tw, 14);
              ctx.strokeStyle = focusStroke;
              ctx.lineWidth = 0.9;
              ctx.strokeRect(bx, by, tw, 14);
              ctx.fillStyle = focusStroke;
              ctx.textAlign = 'center';
              ctx.textBaseline = 'middle';
              ctx.fillText(tag, cx, by + 7.5);
            } else if (wantOutlines && rawBw >= 36 && rawBh >= 18 && c.ref) {
              ctx.font = '11px Consolas, monospace';
              ctx.fillStyle = mutedText;
              ctx.textAlign = 'center';
              ctx.textBaseline = 'middle';
              ctx.fillText(c.ref, cx, cy);
            }
          }
          ctx.restore();
          return;
        }

        const hideCopper = Boolean(this.viewOptions && this.viewOptions.hideCopper);
        if (hideCopper) return;

        const comps = (spatial && spatial.components && querySpatialRange(spatial.components, frustum.minX, frustum.minY, frustum.maxX, frustum.maxY))
          || (bucket
            ? bucket.components
            : (this.scene && Array.isArray(this.scene.components) ? this.scene.components : []));
        if (comps.length === 0) return;
        const pal = this._getLayerPalette(effLayer);
        const lod = this._activeLod;
        const compGraphicMinPx = lod ? lod.compGraphicMinPx : 0;
        const suppressRefText = Boolean(this.viewOptions && this.viewOptions.suppressRefText);
        const batchedGraphics = new Map();

        ctx.save();
        for (let i = 0; i < comps.length; i += 1) {
          const c = comps[i];
          if (!this._compInFrustum(c, frustum)) continue;
          const isActive = this._matchLayer(c.layer, effLayer);
          const rawBw = finiteOr(c.w, 0) * scale;
          const rawBh = finiteOr(c.h, 0) * scale;
          const maxDim = Math.max(rawBw, rawBh);
          const skipTinyGraphics = compGraphicMinPx > 0 && maxDim < compGraphicMinPx;
          let hasGraphics = false;
          if (!skipTinyGraphics && Array.isArray(c.graphics) && c.graphics.length > 0) {
            for (let gIdx = 0; gIdx < c.graphics.length; gIdx += 1) {
              const graphic = c.graphics[gIdx];
              if (!graphic || !this._matchLayer(graphic.layer, effLayer)) continue;
              hasGraphics = true;
              if (graphic.fill) {
                ctx.beginPath();
                for (const path of graphic.paths) this._tracePolygonRing(ctx, path, true);
                ctx.fillStyle = pal.courtyard;
                ctx.fill('evenodd');
              } else {
                const lw = Math.round(Math.max(0.5, graphic.w * scale) * 4) * 0.25;
                let list = batchedGraphics.get(lw);
                if (!list) { list = []; batchedGraphics.set(lw, list); }
                for (let pIdx = 0; pIdx < graphic.paths.length; pIdx += 1) {
                  list.push(graphic.paths[pIdx]);
                }
              }
            }
          }
          if (!isActive) continue;

          const [cx, cy] = this.worldToScreen(c.x, c.y);
          const bw = Math.max(4, rawBw);
          const bh = Math.max(4, rawBh);

          if (!skipTinyGraphics && !hasGraphics && !c.footprint_name) {
            ctx.save();
            ctx.translate(cx, cy);
            if (c.angle && Math.abs(c.angle) > 0.1) {
              ctx.rotate((-c.angle * Math.PI) / 180);
            }
            ctx.strokeStyle = pal.courtyard;
            ctx.lineWidth = 0.9;
            ctx.strokeRect(-bw * 0.5, -bh * 0.5, bw, bh);
            ctx.restore();
          }

          if (!suppressRefText && bw >= 26 && bh >= 14 && c.ref) {
            ctx.font = '11px Consolas, monospace';
            ctx.fillStyle = SUBSTRATE_STYLE.refText;
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(c.ref, cx, cy);
          }
        }
        if (batchedGraphics.size > 0) {
          ctx.strokeStyle = pal.courtyard;
          ctx.lineCap = 'round';
          ctx.lineJoin = 'round';
          for (const [lw, paths] of batchedGraphics) {
            ctx.lineWidth = lw;
            ctx.beginPath();
            for (let i = 0; i < paths.length; i += 1) {
              this._tracePolygonRing(ctx, paths[i], false);
            }
            ctx.stroke();
          }
        }
        ctx.restore();
      },

      _drawComponentHighlights(ctx, hiCompMap) {
        this.componentHitboxes = [];
        if (!hiCompMap || hiCompMap.size === 0) return;

        const effLayer = this._effectiveLayer();
        // Ensure layer buckets and _compByRef stay in sync with this.scene
        this._getLayerBucket(effLayer);
        const scale = this.cam.scale;
        const frustum = this._getWorldFrustum(24);
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        const hideCopper = Boolean(this.viewOptions && this.viewOptions.hideCopper);

        const resolveComp = (ref) => {
          let c = this._compByRef ? this._compByRef.get(ref) : null;
          if (!c && this.scene && Array.isArray(this.scene.components)) {
            c = this.scene.components.find((item) => item && item.ref === ref) || null;
          }
          return c;
        };

        if (isGndProfile) {
          const light = Boolean(this._isLightTheme);
          const focusStroke = light ? 'rgba(15, 82, 136, 0.80)' : 'rgba(116, 195, 255, 0.78)';
          const focusFill = light ? 'rgba(15, 82, 136, 0.08)' : 'rgba(116, 195, 255, 0.09)';
          const focusBadgeBg = light ? 'rgba(255, 255, 255, 0.90)' : SUBSTRATE_STYLE.badgeBgDark;

          ctx.save();
          for (const [ref, hi] of hiCompMap) {
            const c = resolveComp(ref);
            if (!c || !this._matchLayer(c.layer, effLayer)) continue;
            if (!this._compInFrustum(c, frustum)) continue;

            const rawBw = finiteOr(c.w, 0) * scale;
            const rawBh = finiteOr(c.h, 0) * scale;
            const [cx, cy] = this.worldToScreen(c.x, c.y);
            const bw = Math.max(6, rawBw || 6);
            const bh = Math.max(6, rawBh || 6);
            const strokeCol = (hi && hi.color) || focusStroke;

            ctx.save();
            ctx.translate(cx, cy);
            if (c.angle && Math.abs(c.angle) > 0.1) {
              ctx.rotate((-c.angle * Math.PI) / 180);
            }
            ctx.fillStyle = focusFill;
            ctx.fillRect(-bw * 0.5, -bh * 0.5, bw, bh);
            ctx.strokeStyle = strokeCol;
            ctx.lineWidth = 1.35;
            ctx.strokeRect(-bw * 0.5, -bh * 0.5, bw, bh);
            ctx.restore();

            if (c.ref) {
              const tag = (hi && hi.label) || c.ref;
              ctx.font = 'bold 11px Consolas, monospace';
              const tw = ctx.measureText(tag).width + 8;
              const bx = cx - tw * 0.5;
              const by = cy - bh * 0.5 - 16;
              ctx.fillStyle = focusBadgeBg;
              ctx.fillRect(bx, by, tw, 14);
              ctx.strokeStyle = strokeCol;
              ctx.lineWidth = 0.9;
              ctx.strokeRect(bx, by, tw, 14);
              ctx.fillStyle = strokeCol;
              ctx.textAlign = 'center';
              ctx.textBaseline = 'middle';
              ctx.fillText(tag, cx, by + 7.5);
            }
          }
          ctx.restore();
          return;
        }

        const hiTagItems = [];
        ctx.save();
        for (const [ref, hi] of hiCompMap) {
          const c = resolveComp(ref);
          if (!c || !this._compInFrustum(c, frustum)) continue;
          const rawBw = finiteOr(c.w || (hi && hi.wMm), 0) * scale;
          const rawBh = finiteOr(c.h || (hi && hi.hMm), 0) * scale;
          if (!hideCopper && Array.isArray(c.graphics) && c.graphics.length > 0) {
            for (let gIdx = 0; gIdx < c.graphics.length; gIdx += 1) {
              const graphic = c.graphics[gIdx];
              if (!graphic || !this._matchLayer(graphic.layer, effLayer)) continue;
              ctx.beginPath();
              for (const path of graphic.paths) this._tracePolygonRing(ctx, path, graphic.fill);
              const color = hi.color || SUBSTRATE_STYLE.compHi;
              if (graphic.fill) {
                ctx.fillStyle = color;
                ctx.fill('evenodd');
              } else {
                ctx.strokeStyle = color;
                ctx.lineCap = 'round';
                ctx.lineJoin = 'round';
                ctx.lineWidth = Math.max(0.5, graphic.w * scale);
                ctx.stroke();
              }
            }
          }

          const [cx, cy] = this.worldToScreen(c.x, c.y);
          const bw = Math.max(4, rawBw);
          const bh = Math.max(4, rawBh);

          ctx.save();
          ctx.translate(cx, cy);
          if (c.angle && Math.abs(c.angle) > 0.1) {
            ctx.rotate((-c.angle * Math.PI) / 180);
          }
          ctx.fillStyle = hi.fillColor || SUBSTRATE_STYLE.compHiFill;
          ctx.fillRect(-bw * 0.5 - 2, -bh * 0.5 - 2, bw + 4, bh + 4);
          if (this._isHeatmapOverlayActive()) {
            ctx.strokeStyle = 'rgba(12, 18, 28, 0.62)';
            ctx.lineWidth = hi.active ? 3.2 : 2.6;
            ctx.strokeRect(-bw * 0.5 - 1, -bh * 0.5 - 1, bw + 2, bh + 2);
          }
          ctx.strokeStyle = hi.color || SUBSTRATE_STYLE.compHi;
          ctx.lineWidth = hi.active ? 2.2 : 2.0;
          ctx.strokeRect(-bw * 0.5 - 1, -bh * 0.5 - 1, bw + 2, bh + 2);
          if (hi.heatsink) {
            const hsW = Math.max(bw, 10);
            const hsH = Math.max(bh, 10);
            const finDensity = finiteOr(hi.heatsink.finDensity, 4);
            const spanMm = Math.max(finiteOr(c.w || hi.wMm, 6), 6);
            const finCount = Math.max(3, Math.min(11, Math.round(spanMm * finDensity / 10) + 1));
            const inset = 2;
            ctx.fillStyle = hi.active ? 'rgba(214, 228, 244, 0.30)' : 'rgba(196, 210, 226, 0.24)';
            ctx.fillRect(-hsW * 0.5, -hsH * 0.5, hsW, hsH);
            ctx.strokeStyle = 'rgba(20, 26, 34, 0.72)';
            ctx.lineWidth = 2.2;
            ctx.beginPath();
            for (let f = 1; f < finCount; f += 1) {
              const fx = -hsW * 0.5 + (hsW * f) / finCount;
              ctx.moveTo(fx, -hsH * 0.5 + inset);
              ctx.lineTo(fx, hsH * 0.5 - inset);
            }
            ctx.stroke();
            ctx.strokeStyle = hi.active ? 'rgba(240, 248, 255, 0.96)' : 'rgba(220, 232, 246, 0.88)';
            ctx.lineWidth = 1.1;
            ctx.stroke();
            ctx.strokeStyle = hi.active ? SUBSTRATE_STYLE.modFocus : 'rgba(210, 224, 240, 0.85)';
            ctx.lineWidth = 1.25;
            ctx.strokeRect(-hsW * 0.5, -hsH * 0.5, hsW, hsH);
          }
          ctx.restore();

          const rad = c.angle && Math.abs(c.angle) > 0.1 ? (-c.angle * Math.PI) / 180 : 0;
          const cosA = Math.abs(Math.cos(rad));
          const sinA = Math.abs(Math.sin(rad));
          const aabbHw = Math.max(3, (bw * cosA + bh * sinA) * 0.5 + 1);
          const aabbHh = Math.max(3, (bw * sinA + bh * cosA) * 0.5 + 1);
          hiTagItems.push({ c, hi, cx, cy, hw: aabbHw, hh: aabbHh });
        }
        if (hiTagItems.length > 0) {
          this._placeAndDrawComponentTags(ctx, hiTagItems);
        }
        ctx.restore();
      },

      _drawComponents(ctx, hiCompMap) {
        this._drawComponentsStatic(ctx);
        this._drawComponentHighlights(ctx, hiCompMap);
      },

    };

    const api = { passes };
    if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
      Object.assign(globalThis, { PcbCanvasRenderComponents: api });
    }
    if (typeof module !== 'undefined' && module.exports) {
      Object.assign(module, { exports: api });
    }
    return api;
  })();
