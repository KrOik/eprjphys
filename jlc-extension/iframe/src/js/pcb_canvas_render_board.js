  // ===== 2D PCB Canvas Board Base & Detail Caching Passes =====
  const PcbCanvasRenderBoard = (() => {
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
    const EMPTY_SET = _spatial.EMPTY_SET;

    const passes = {
      // Cache the parsed vector stack per layer independently of the scalar field and
      // active highlight sets. During active pan/zoom, reproject the cached bitmap in O(1)
      // when covered, then rebuild at the settled zoom tier once the gesture stops.
      _drawBoardBase(ctx, theme, copper, _components) {
        const effLayer = this._effectiveLayer();
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        const hideCopper = Boolean(this.viewOptions && this.viewOptions.hideCopper);
        const anyOverlayActive = this._isHeatmapOverlayActive();
        const overlayActive = !theme.paper && anyOverlayActive;
        const outlineField = Boolean(overlayActive && this.overlay && this.overlay.maskMode === 'outline');
        const hasCopperDim = Boolean(!isGndProfile && copper && copper.size > 0);
        const copperAlpha = this._copperBaseAlpha(theme);
        const substratePalette = theme.paper
          ? theme
          : (overlayActive ? { bg: SUBSTRATE_STYLE.fr4OverlayFill, edge: SUBSTRATE_STYLE.fr4Edge } : null);
        const draw = target => {
          this._drawSubstrate(target, substratePalette);
          if (hideCopper) return;
          target.save();
          if (copperAlpha < 1) {
            // Soften underlying copper layers while physics heatmap overlay or
            // paper theme is active so scalar fields stand out clearly.
            target.globalAlpha = copperAlpha;
          }
          this._drawPours(target, EMPTY_SET, hasCopperDim);
          this._drawTraces(target, EMPTY_SET, hasCopperDim);
          this._drawPads(target, EMPTY_SET, EMPTY_SET, hasCopperDim);
          target.restore();
        };
        if (typeof document === 'undefined') return draw(ctx);
        const { width, height, dpr } = this.viewport;
        const lod = this._activeLod;
        const baseDpr = lod ? lod.baseDpr : dpr;
        const lodTier = lod ? lod.tier : 'detail';
        const voKey = this.viewOptions ? this.viewOptions._key : 'standard';
        const staticKey = JSON.stringify([effLayer, anyOverlayActive, outlineField, Boolean(theme.paper),
          theme.bg, theme.edge, voKey, hasCopperDim]);
        const cache = this._boardBaseCache;
        let entry = cache.get(staticKey) || null;

        // Fast-path during active wheel-zoom / pan: GPU-reproject cached board bitmap in <1ms
        if (entry && entry.canvas && entry.meta && entry.meta.staticKey === staticKey) {
          if (this._interacting) {
            const rect = this._computeReprojectRect(entry.meta);
            if (rect) {
              cache.delete(staticKey);
              cache.set(staticKey, entry);
              this._boardBase = entry.canvas;
              this._boardBaseKey = entry.key;
              this._boardBaseMeta = entry.meta;
              ctx.save();
              ctx.imageSmoothingEnabled = true;
              ctx.drawImage(entry.canvas, rect[0], rect[1], rect[2], rect[3]);
              ctx.restore();
              return;
            }
          } else if (this._canReuseSettledMeta(entry.meta, staticKey, lodTier, baseDpr)) {
            const rect = this._computeReprojectRect(entry.meta, 0.01);
            if (rect) {
              cache.delete(staticKey);
              cache.set(staticKey, entry);
              this._boardBase = entry.canvas;
              this._boardBaseKey = entry.key;
              this._boardBaseMeta = entry.meta;
              ctx.save();
              ctx.imageSmoothingEnabled = baseDpr < dpr;
              ctx.drawImage(
                entry.canvas,
                this.cam.offsetX - entry.meta.offsetX,
                this.cam.offsetY - entry.meta.offsetY,
                entry.meta.width,
                entry.meta.height,
              );
              ctx.restore();
              return;
            }
          } else if (this._stageAllowed) {
            const rect = this._computeReprojectRect(entry.meta);
            if (rect) {
              if (this._refineBudget > 0) {
                this._refineBudget -= 1;
              } else {
                this._refineNeeded = true;
                cache.delete(staticKey);
                cache.set(staticKey, entry);
                this._boardBase = entry.canvas;
                this._boardBaseKey = entry.key;
                this._boardBaseMeta = entry.meta;
                ctx.save();
                ctx.imageSmoothingEnabled = true;
                ctx.drawImage(entry.canvas, rect[0], rect[1], rect[2], rect[3]);
                ctx.restore();
                return;
              }
            }
          }
        }

        const pad = this._gesturePadding();
        const fullW = width + pad.left + pad.right;
        const fullH = height + pad.top + pad.bottom;
        const key = JSON.stringify([fullW, fullH, pad.left, pad.top, baseDpr, lodTier,
          this.cam.scale, this.cam.offsetX, this.cam.offsetY, staticKey]);
        if (!entry || entry.key !== key) {
          const base = (entry && entry.canvas) || document.createElement('canvas');
          const bw = Math.max(1, Math.floor(fullW * baseDpr));
          const bh = Math.max(1, Math.floor(fullH * baseDpr));
          if (base.width !== bw) base.width = bw;
          if (base.height !== bh) base.height = bh;
          const bg = base.getContext('2d');
          if (!bg) return draw(ctx);
          bg.setTransform(1, 0, 0, 1, 0, 0);
          bg.clearRect(0, 0, bw, bh);
          bg.setTransform(baseDpr, 0, 0, baseDpr, 0, 0);
          bg.save();
          let meta = null;
          this._withPaddedView(pad, () => {
            draw(bg);
            meta = this._viewMeta(staticKey, { dpr: baseDpr });
          });
          bg.restore();
          entry = { canvas: base, key, meta };
        }
        cache.delete(staticKey);
        cache.set(staticKey, entry);
        const limit = this._boardBaseCacheLimit();
        while (cache.size > limit) {
          const oldestKey = cache.keys().next().value;
          const evicted = cache.get(oldestKey);
          cache.delete(oldestKey);
          if (evicted && evicted.canvas) {
            evicted.canvas.width = 0;
            evicted.canvas.height = 0;
          }
        }
        this._boardBase = entry.canvas;
        this._boardBaseKey = entry.key;
        this._boardBaseMeta = entry.meta;
        ctx.save();
        ctx.imageSmoothingEnabled = baseDpr < dpr;
        ctx.drawImage(entry.canvas, -pad.left, -pad.top, fullW, fullH);
        ctx.restore();
      },

      _drawBoardBaseHighlights(ctx, theme, copper, components) {
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        const hideCopper = Boolean(this.viewOptions && this.viewOptions.hideCopper);
        if (isGndProfile || hideCopper) return;
        const hasCopper = Boolean(copper && copper.size > 0);
        const hasComponents = Boolean(components && components.size > 0);
        if (!hasCopper && !hasComponents) return;

        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const pal = this._getLayerPalette(effLayer);
        const anyOverlayActive = this._isHeatmapOverlayActive();
        const overlayActive = !theme.paper && anyOverlayActive;
        const outlineField = Boolean(overlayActive && this.overlay && this.overlay.maskMode === 'outline');
        const substrateFill = theme.paper
          ? (theme.bg || SUBSTRATE_STYLE.fr4Fill)
          : (overlayActive ? SUBSTRATE_STYLE.fr4OverlayFill : SUBSTRATE_STYLE.fr4Fill);

        ctx.save();
        if (theme.paper) {
          ctx.globalAlpha = 0.22;
        } else if (outlineField) {
          ctx.globalAlpha = 0.72;
        } else if (overlayActive) {
          ctx.globalAlpha = 0.42;
        }

        // 1. Highlighted pours (repaint opaque substrate fill first to avoid alpha double-blending)
        if (hasCopper) {
          const pourFrustum = this._getWorldFrustum(24);
          const paintHiPour = (p) => {
            if (!this._pourInFrustum(p, pourFrustum)) return;
            this._tracePour(ctx, p, pourFrustum);
            const prevAlpha = ctx.globalAlpha;
            ctx.globalAlpha = 1;
            ctx.fillStyle = substrateFill;
            ctx.fill('evenodd');
            ctx.globalAlpha = prevAlpha;
            ctx.fillStyle = pal.pourHi;
            ctx.fill('evenodd');
            ctx.strokeStyle = SUBSTRATE_STYLE.netHiRim;
            ctx.lineWidth = 1.25;
            ctx.stroke();
          };
          if (bucket && bucket.poursByNet) {
            for (const net of copper) {
              const list = bucket.poursByNet.get(net);
              if (!list) continue;
              for (let i = 0; i < list.length; i += 1) paintHiPour(list[i]);
            }
          } else {
            const pours = this.scene && Array.isArray(this.scene.pours) ? this.scene.pours : [];
            for (let i = 0; i < pours.length; i += 1) {
              const p = pours[i];
              if (!p || !this._matchLayer(p.layer, effLayer) || !copper.has(p.net)) continue;
              paintHiPour(p);
            }
          }

          // 2. Highlighted traces
          const hiTraces = [];
          if (bucket && bucket.tracesByNet) {
            for (const net of copper) {
              const list = bucket.tracesByNet.get(net);
              if (!list) continue;
              for (let i = 0; i < list.length; i += 1) hiTraces.push(list[i]);
            }
          } else {
            const traces = this.scene && Array.isArray(this.scene.traces) ? this.scene.traces : [];
            for (let i = 0; i < traces.length; i += 1) {
              const tr = traces[i];
              if (!tr || !this._matchLayer(tr.layer, effLayer) || !copper.has(tr.net)) continue;
              hiTraces.push(tr);
            }
          }
          if (hiTraces.length > 0) {
            this._renderFlatTracePass(ctx, hiTraces, pal.traceHi, 0.98);
          }
        }

        // 3. Highlighted pads (copper net highlights and/or component highlights)
        const hiPads = [];
        const needDedup = hasCopper && hasComponents;
        const seenPads = needDedup ? new Set() : null;
        const addHiPad = (pad) => {
          if (seenPads) {
            if (seenPads.has(pad)) return;
            seenPads.add(pad);
          }
          hiPads.push(pad);
        };
        if (bucket && bucket.padsByNet && bucket.padsByRef) {
          if (hasCopper) {
            for (const net of copper) {
              const list = bucket.padsByNet.get(net);
              if (!list) continue;
              for (let i = 0; i < list.length; i += 1) addHiPad(list[i]);
            }
          }
          if (hasComponents) {
            for (const ref of components) {
              const list = bucket.padsByRef.get(ref);
              if (!list) continue;
              for (let i = 0; i < list.length; i += 1) addHiPad(list[i]);
            }
          }
        } else {
          const pads = this.scene && Array.isArray(this.scene.pads) ? this.scene.pads : [];
          for (let i = 0; i < pads.length; i += 1) {
            const p = pads[i];
            if (!p || !this._matchLayer(p.layer, effLayer)) continue;
            if ((hasCopper && copper.has(p.net)) || (hasComponents && components.has(p.ref))) {
              hiPads.push(p);
            }
          }
        }

        if (hiPads.length > 0) {
          const frustum = this._getWorldFrustum(16);
          const bbox = this.getBoardBbox();
          const lod = this._activeLod;
          const padRectThresh = lod ? lod.padRectThresholdPx : 1.8;
          const minX = bbox[0];
          const maxY = bbox[3];
          const ox = this.cam.offsetX;
          const oy = this.cam.offsetY;
          const scale = this.cam.scale;
          const styleBuckets = new Map();
          const pushBucket = (style, pad) => {
            let arr = styleBuckets.get(style);
            if (!arr) { arr = []; styleBuckets.set(style, arr); }
            arr.push(pad);
          };
          const complexPads = [];

          for (let i = 0; i < hiPads.length; i += 1) {
            const p = hiPads[i];
            if (!this._padInFrustum(p, frustum)) continue;
            const isTht = p.drill > 0;
            const isCompHi = hasComponents && components.has(p.ref);
            const isNetHi = hasCopper && copper.has(p.net);
            const sw = p._bbox ? (p._bbox[2] - p._bbox[0]) * scale : finiteOr(p.w, 0) * scale;
            const sh = p._bbox ? (p._bbox[3] - p._bbox[1]) * scale : finiteOr(p.h, 0) * scale;
            const maxDim = Math.max(sw, sh);

            let fillStyle;
            if (isCompHi) {
              fillStyle = SUBSTRATE_STYLE.compPadHi;
            } else if (isTht) {
              fillStyle = SUBSTRATE_STYLE.multiPad;
            } else {
              fillStyle = pal.padHi;
            }

            const hasCopperHoles = Boolean(
              p.copper && p.copper.length && maxDim > padRectThresh
              && p.copper.some((poly) => poly && Array.isArray(poly.holes) && poly.holes.length > 0),
            );
            if (isNetHi || hasCopperHoles) {
              complexPads.push([p, fillStyle, isNetHi, maxDim <= padRectThresh]);
            } else {
              pushBucket(fillStyle, p);
            }
          }

          for (const [fillStyle, group] of styleBuckets) {
            ctx.fillStyle = fillStyle;
            ctx.beginPath();
            for (let i = 0; i < group.length; i += 1) {
              const p = group[i];
              const sw = p._bbox ? (p._bbox[2] - p._bbox[0]) * scale : finiteOr(p.w, 0) * scale;
              const sh = p._bbox ? (p._bbox[3] - p._bbox[1]) * scale : finiteOr(p.h, 0) * scale;
              if (Math.max(sw, sh) <= padRectThresh) {
                const cx = p._bbox ? ox + ((p._bbox[0] + p._bbox[2]) * 0.5 - minX) * scale : ox + (p.x - minX) * scale;
                const cy = p._bbox ? oy + (maxY - (p._bbox[1] + p._bbox[3]) * 0.5) * scale : oy + (maxY - p.y) * scale;
                ctx.rect(cx - sw * 0.5, cy - sh * 0.5, sw, sh);
              } else if (p.copper && p.copper.length) {
                for (let j = 0; j < p.copper.length; j += 1) {
                  this._tracePolygonRing(ctx, p.copper[j].ext);
                }
              } else {
                const cx = ox + (p.x - minX) * scale;
                const cy = oy + (maxY - p.y) * scale;
                if (p.drill > 0 && Math.abs(p.w - p.h) < 0.001) {
                  ctx.moveTo(cx + sw * 0.5, cy);
                  ctx.arc(cx, cy, sw * 0.5, 0, Math.PI * 2);
                } else if (typeof ctx.roundRect === 'function') {
                  ctx.roundRect(cx - sw * 0.5, cy - sh * 0.5, sw, sh, Math.min(sw, sh) * 0.18);
                } else {
                  ctx.rect(cx - sw * 0.5, cy - sh * 0.5, sw, sh);
                }
              }
            }
            ctx.fill();
          }

          for (let i = 0; i < complexPads.length; i += 1) {
            const [p, fillStyle, isNetHi, useRect] = complexPads[i];
            ctx.fillStyle = fillStyle;
            if (useRect) {
              const sw = p._bbox ? (p._bbox[2] - p._bbox[0]) * scale : finiteOr(p.w, 0) * scale;
              const sh = p._bbox ? (p._bbox[3] - p._bbox[1]) * scale : finiteOr(p.h, 0) * scale;
              const cx = p._bbox ? ox + ((p._bbox[0] + p._bbox[2]) * 0.5 - minX) * scale : ox + (p.x - minX) * scale;
              const cy = p._bbox ? oy + (maxY - (p._bbox[1] + p._bbox[3]) * 0.5) * scale : oy + (maxY - p.y) * scale;
              ctx.beginPath();
              ctx.rect(cx - sw * 0.5, cy - sh * 0.5, sw, sh);
              ctx.fill();
            } else {
              this._tracePad(ctx, p);
              ctx.fill('evenodd');
            }
            if (isNetHi) {
              ctx.strokeStyle = SUBSTRATE_STYLE.netHiRim;
              ctx.lineWidth = 1.1;
              ctx.stroke();
            }
          }
        }

        ctx.restore();
      },

      _drawHighlightedComponentPads(ctx, theme, hiCompSet, activeCopperSet) {
        if (!hiCompSet || hiCompSet.size === 0) return;
        const hideCopper = Boolean(this.viewOptions && this.viewOptions.hideCopper);
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        if (hideCopper || isGndProfile) return;
        const copperAlpha = this._copperBaseAlpha(theme);
        ctx.save();
        if (copperAlpha < 1) {
          ctx.globalAlpha = copperAlpha;
        }
        this._drawPads(ctx, hiCompSet, activeCopperSet, activeCopperSet.size > 0, true);
        ctx.restore();
      },

      // Cache static post-heatmap passes (pad drills, vias, and static
      // component silkscreen/courtyards/refdes) per layer in a bounded LRU map
      // independently of active highlight sets so layer toggles and highlight
      // updates reuse warm bitmaps while interactive pan/zoom reprojects in O(1).
      _drawBoardDetail(ctx, copper, _hiCompMap) {
        const effLayer = this._effectiveLayer();
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        const hideCopper = Boolean(this.viewOptions && this.viewOptions.hideCopper);
        if (hideCopper && !isGndProfile) return;
        const hasCopperDim = Boolean(!isGndProfile && copper && copper.size > 0);
        const draw = (target) => {
          if (!hideCopper) {
            this._drawPadDrills(target);
            this._drawVias(target, EMPTY_SET, hasCopperDim);
          }
          this._drawComponentsStatic(target);
        };
        if (typeof document === 'undefined') {
          draw(ctx);
          return;
        }
        const { width, height, dpr } = this.viewport;
        const lod = this._activeLod;
        const lodTier = lod ? lod.tier : 'detail';
        const voKey = this.viewOptions ? this.viewOptions._key : 'standard';
        const staticKey = JSON.stringify([
          effLayer,
          hideCopper,
          Boolean(this._isLightTheme),
          voKey,
          hasCopperDim,
        ]);
        const cache = this._boardDetailCache;
        let entry = cache.get(staticKey) || null;

        // Fast-path during active wheel-zoom / pan, exact-scale settled reuse, or staged refinement
        if (entry && entry.canvas && entry.meta && entry.meta.staticKey === staticKey) {
          if (this._interacting) {
            const rect = this._computeReprojectRect(entry.meta);
            if (rect) {
              cache.delete(staticKey);
              cache.set(staticKey, entry);
              this._boardDetail = entry.canvas;
              this._boardDetailKey = entry.key;
              this._boardDetailMeta = entry.meta;
              ctx.save();
              ctx.imageSmoothingEnabled = true;
              ctx.drawImage(entry.canvas, rect[0], rect[1], rect[2], rect[3]);
              ctx.restore();
              return;
            }
          } else if (this._canReuseSettledMeta(entry.meta, staticKey, lodTier, dpr)) {
            const rect = this._computeReprojectRect(entry.meta, 0.01);
            if (rect) {
              cache.delete(staticKey);
              cache.set(staticKey, entry);
              this._boardDetail = entry.canvas;
              this._boardDetailKey = entry.key;
              this._boardDetailMeta = entry.meta;
              ctx.save();
              ctx.imageSmoothingEnabled = false;
              ctx.drawImage(
                entry.canvas,
                this.cam.offsetX - entry.meta.offsetX,
                this.cam.offsetY - entry.meta.offsetY,
                entry.meta.width,
                entry.meta.height,
              );
              ctx.restore();
              return;
            }
          } else if (this._stageAllowed) {
            const rect = this._computeReprojectRect(entry.meta);
            if (rect) {
              if (this._refineBudget > 0) {
                this._refineBudget -= 1;
              } else {
                this._refineNeeded = true;
                cache.delete(staticKey);
                cache.set(staticKey, entry);
                this._boardDetail = entry.canvas;
                this._boardDetailKey = entry.key;
                this._boardDetailMeta = entry.meta;
                ctx.save();
                ctx.imageSmoothingEnabled = true;
                ctx.drawImage(entry.canvas, rect[0], rect[1], rect[2], rect[3]);
                ctx.restore();
                return;
              }
            }
          }
        }

        const pad = this._gesturePadding();
        const fullW = width + pad.left + pad.right;
        const fullH = height + pad.top + pad.bottom;
        const key = JSON.stringify([
          fullW, fullH, pad.left, pad.top, dpr, lodTier,
          this.cam.scale, this.cam.offsetX, this.cam.offsetY, staticKey,
        ]);
        if (!entry || entry.key !== key) {
          const detail = (entry && entry.canvas) || document.createElement('canvas');
          const sw = Math.max(1, Math.floor(fullW * dpr));
          const sh = Math.max(1, Math.floor(fullH * dpr));
          if (detail.width !== sw) detail.width = sw;
          if (detail.height !== sh) detail.height = sh;
          const dctx = detail.getContext('2d');
          if (!dctx) {
            draw(ctx);
            return;
          }
          dctx.setTransform(1, 0, 0, 1, 0, 0);
          dctx.clearRect(0, 0, sw, sh);
          dctx.setTransform(dpr, 0, 0, dpr, 0, 0);
          dctx.save();
          let meta = null;
          this._withPaddedView(pad, () => {
            draw(dctx);
            meta = this._viewMeta(staticKey);
          });
          dctx.restore();
          entry = { canvas: detail, key, meta };
        }
        cache.delete(staticKey);
        cache.set(staticKey, entry);
        const limit = this._boardBaseCacheLimit();
        while (cache.size > limit) {
          const oldestKey = cache.keys().next().value;
          const evicted = cache.get(oldestKey);
          cache.delete(oldestKey);
          if (evicted && evicted.canvas) {
            evicted.canvas.width = 0;
            evicted.canvas.height = 0;
          }
        }
        this._boardDetail = entry.canvas;
        this._boardDetailKey = entry.key;
        this._boardDetailMeta = entry.meta;
        ctx.save();
        ctx.imageSmoothingEnabled = false;
        ctx.drawImage(entry.canvas, -pad.left, -pad.top, fullW, fullH);
        ctx.restore();
      },

      _drawBoardDetailHighlights(ctx, copper) {
        if (!copper || copper.size === 0) return;
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        const hideCopper = Boolean(this.viewOptions && this.viewOptions.hideCopper);
        if (isGndProfile || hideCopper) return;

        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const bbox = this.getBoardBbox();
        const minX = bbox[0];
        const maxY = bbox[3];
        const ox = this.cam.offsetX;
        const oy = this.cam.offsetY;
        const scale = this.cam.scale;
        const cw = this.viewport.width || 640;
        const ch = this.viewport.height || 420;
        const lod = this._activeLod;
        const minDrillR = lod ? lod.minViaDrillR : 0.3;
        const rectThreshR = lod ? lod.viaRectThresholdR : 0;

        const hiRings = [];
        const drills = [];
        const pushVia = (v) => {
          const outerR = v.pad * scale * 0.5;
          if (!(outerR > 0)) return;
          const cx = ox + (v.x - minX) * scale;
          const cy = oy + (maxY - v.y) * scale;
          if (cx + outerR < -2 || cx - outerR > cw + 2 || cy + outerR < -2 || cy - outerR > ch + 2) return;
          hiRings.push(cx, cy, outerR);
          const innerR = v.drill * scale * 0.5;
          if (innerR >= minDrillR) {
            drills.push(cx, cy, innerR);
          }
        };

        if (bucket && bucket.viasByNet) {
          for (const net of copper) {
            const list = bucket.viasByNet.get(net);
            if (!list) continue;
            for (let i = 0; i < list.length; i += 1) pushVia(list[i]);
          }
        } else {
          const vias = this.scene && Array.isArray(this.scene.vias) ? this.scene.vias : [];
          for (let i = 0; i < vias.length; i += 1) {
            const v = vias[i];
            if (!v || !copper.has(v.net) || !this._viaOnLayer(v, effLayer)) continue;
            pushVia(v);
          }
        }

        if (hiRings.length === 0 && drills.length === 0) return;

        const paintDisks = (coords, style) => {
          if (coords.length === 0) return;
          ctx.fillStyle = style;
          ctx.beginPath();
          for (let j = 0; j < coords.length; j += 3) {
            const cx = coords[j];
            const cy = coords[j + 1];
            const r = coords[j + 2];
            if (r <= rectThreshR) {
              ctx.rect(cx - r, cy - r, r * 2, r * 2);
            } else {
              ctx.moveTo(cx + r, cy);
              ctx.arc(cx, cy, r, 0, Math.PI * 2);
            }
          }
          ctx.fill();
        };

        ctx.save();
        paintDisks(hiRings, SUBSTRATE_STYLE.copperHi);
        paintDisks(drills, SUBSTRATE_STYLE.viaDrill);
        ctx.restore();
      },

    };

    const api = { passes };
    if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
      Object.assign(globalThis, { PcbCanvasRenderBoard: api });
    }
    if (typeof module !== 'undefined' && module.exports) {
      Object.assign(module, { exports: api });
    }
    return api;
  })();
