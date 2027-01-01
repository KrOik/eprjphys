  // ===== 2D PCB Canvas Vector Copper Geometry Passes (Pours, Traces, Pads, Vias) =====
  const PcbCanvasRenderCopper = (() => {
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

    const passes = {
      _tracePour(ctx, pour, frustum) {
        ctx.beginPath();
        this._tracePolygonRing(ctx, pour.ext);
        const holes = pour.holes;
        if (!Array.isArray(holes) || holes.length === 0) return;
        const lod = this._activeLod;
        const minHolePx = lod ? lod.minHolePx : 0;
        const scale = this.cam.scale;
        if ((frustum || minHolePx > 0) && !pour._holeBboxes && holes.length > 8) {
          pour._holeBboxes = holes.map((h) => this._ringBbox(h));
        }
        const hBoxes = pour._holeBboxes;
        for (let i = 0; i < holes.length; i += 1) {
          if (hBoxes) {
            const hb = hBoxes[i];
            if (hb) {
              if (frustum && (hb[2] < frustum.minX || hb[0] > frustum.maxX || hb[3] < frustum.minY || hb[1] > frustum.maxY)) {
                continue;
              }
              if (minHolePx > 0 && Math.max((hb[2] - hb[0]) * scale, (hb[3] - hb[1]) * scale) < minHolePx) {
                continue;
              }
            }
          }
          this._tracePolygonRing(ctx, holes[i]);
        }
      },

      _drawPours(ctx, activeCopperSet, hasCopperDim) {
        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const pours = bucket ? bucket.pours : (this.scene && Array.isArray(this.scene.pours) ? this.scene.pours : []);
        if (pours.length === 0) return;

        const frustum = this._getWorldFrustum(24);
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        if (isGndProfile) {
          const fieldActive = this._isHeatmapOverlayActive();
          const light = Boolean(this._isLightTheme);
          const fillCol = fieldActive
            ? (light ? 'rgba(42, 108, 138, 0.14)' : 'rgba(56, 148, 176, 0.14)')
            : (light ? 'rgba(42, 108, 138, 0.34)' : 'rgba(56, 148, 176, 0.30)');
          const strokeCol = fieldActive
            ? (light ? 'rgba(26, 82, 110, 0.30)' : 'rgba(96, 188, 214, 0.28)')
            : (light ? 'rgba(26, 82, 110, 0.72)' : 'rgba(96, 188, 214, 0.64)');
          ctx.save();
          for (let i = 0; i < pours.length; i += 1) {
            const p = pours[i];
            if (!bucket && !this._matchLayer(p.layer, effLayer)) continue;
            if (!this._matchesFocusNet(p.net)) continue;
            if (!this._pourInFrustum(p, frustum)) continue;
            this._tracePour(ctx, p, frustum);
            ctx.fillStyle = fillCol;
            ctx.fill('evenodd');
            ctx.strokeStyle = strokeCol;
            ctx.lineWidth = fieldActive ? 0.8 : 1.05;
            ctx.stroke();
          }
          ctx.restore();
          return;
        }

        const pal = this._getLayerPalette(effLayer);
        for (let i = 0; i < pours.length; i += 1) {
          const p = pours[i];
          if (!bucket && !this._matchLayer(p.layer, effLayer)) continue;
          if (!this._pourInFrustum(p, frustum)) continue;
          const isHiNet = activeCopperSet.has(p.net);
          this._tracePour(ctx, p, frustum);
          ctx.fillStyle = isHiNet
            ? pal.pourHi
            : (hasCopperDim ? pal.pourDim : pal.pour);
          ctx.fill('evenodd');
          if (isHiNet) {
            ctx.strokeStyle = SUBSTRATE_STYLE.netHiRim;
            ctx.lineWidth = 1.25;
            ctx.stroke();
          }
        }
      },

      _strokeTrace(ctx, trace, strokeOpts) {
        if (!(trace.w > 0)) return false;
        const [x1, y1] = this.worldToScreen(trace.x1, trace.y1);
        const [x2, y2] = this.worldToScreen(trace.x2, trace.y2);
        const rawW = trace.w * this.cam.scale;
        const cw = this.viewport.width || 640;
        const ch = this.viewport.height || 420;
        const pad = Math.max(rawW * 0.5, 2) + 4;
        if ((x1 < -pad && x2 < -pad) || (x1 > cw + pad && x2 > cw + pad)
            || (y1 < -pad && y2 < -pad) || (y1 > ch + pad && y2 > ch + pad)) {
          return false;
        }
        if (strokeOpts && strokeOpts.minLenPx > 0) {
          if (Math.hypot(x2 - x1, y2 - y1) < strokeOpts.minLenPx) return false;
        }
        ctx.lineWidth = (strokeOpts && strokeOpts.minWidthPx > 0)
          ? Math.max(strokeOpts.minWidthPx, Math.min(strokeOpts.maxWidthPx || Infinity, rawW))
          : rawW;
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();
        return true;
      },

      _strokeTracesBatched(ctx, list, strokeOpts) {
        if (!list || list.length === 0) return 0;
        const bbox = this.getBoardBbox();
        const minX = bbox[0];
        const maxY = bbox[3];
        const ox = this.cam.offsetX;
        const oy = this.cam.offsetY;
        const scale = this.cam.scale;
        const cw = this.viewport.width || 640;
        const ch = this.viewport.height || 420;
        const lod = this._activeLod;
        const optMinLen = strokeOpts && strokeOpts.minLenPx > 0 ? strokeOpts.minLenPx : 0;
        const minLenPx = Math.max(optMinLen, lod ? lod.minTraceLenPx : 0);
        const minLenSq = minLenPx * minLenPx;
        const minW = strokeOpts && strokeOpts.minWidthPx > 0 ? strokeOpts.minWidthPx : 0;
        const maxW = strokeOpts && strokeOpts.maxWidthPx > 0 ? strokeOpts.maxWidthPx : Infinity;
        const quantize = list.length > 64 && lod && (lod.tier === 'overview' || lod.tier === 'interactive');

        const buckets = new Map();
        let drawn = 0;
        for (let i = 0; i < list.length; i += 1) {
          const trace = list[i];
          if (!trace || !(trace.w > 0)) continue;
          const x1 = ox + (trace.x1 - minX) * scale;
          const y1 = oy + (maxY - trace.y1) * scale;
          const x2 = ox + (trace.x2 - minX) * scale;
          const y2 = oy + (maxY - trace.y2) * scale;
          const rawW = trace.w * scale;
          const pad = Math.max(rawW * 0.5, 2) + 4;
          if ((x1 < -pad && x2 < -pad) || (x1 > cw + pad && x2 > cw + pad)
              || (y1 < -pad && y2 < -pad) || (y1 > ch + pad && y2 > ch + pad)) {
            continue;
          }
          if (minLenSq > 0) {
            const dx = x2 - x1;
            const dy = y2 - y1;
            if (dx * dx + dy * dy < minLenSq) continue;
          }
          let lw = minW > 0 ? Math.max(minW, Math.min(maxW, rawW)) : rawW;
          if (quantize) {
            lw = Math.max(0.25, Math.round(lw * 4) * 0.25);
          }
          let coords = buckets.get(lw);
          if (!coords) {
            coords = [];
            buckets.set(lw, coords);
          }
          coords.push(x1, y1, x2, y2);
          drawn += 1;
        }
        if (drawn === 0) return 0;
        for (const [lw, coords] of buckets) {
          ctx.lineWidth = lw;
          ctx.beginPath();
          for (let j = 0; j < coords.length; j += 4) {
            ctx.moveTo(coords[j], coords[j + 1]);
            ctx.lineTo(coords[j + 2], coords[j + 3]);
          }
          ctx.stroke();
        }
        return drawn;
      },

      _renderFlatTracePass(ctx, list, solidColor, alpha, strokeOpts) {
        if (!list || list.length === 0) return;
        const cw = Math.max(1, Math.round(this.viewport.width || 800));
        const ch = Math.max(1, Math.round(this.viewport.height || 400));
        const dpr = Math.max(0.5, (this._activeLod && this._activeLod.baseDpr) || this.viewport.dpr || 1);
        const canOffscreen = typeof document !== 'undefined' && typeof document.createElement === 'function';

        if (canOffscreen) {
          if (!this._traceLayerCanvas) {
            this._traceLayerCanvas = document.createElement('canvas');
          }
          const off = this._traceLayerCanvas;
          const pw = Math.max(1, Math.floor(cw * dpr));
          const ph = Math.max(1, Math.floor(ch * dpr));
          if (off.width !== pw || off.height !== ph) {
            off.width = pw;
            off.height = ph;
          }
          const octx = off.getContext('2d');
          if (octx) {
            octx.setTransform(dpr, 0, 0, dpr, 0, 0);
            octx.clearRect(0, 0, cw, ch);
            octx.lineCap = 'round';
            octx.lineJoin = 'round';
            octx.strokeStyle = solidColor;
            const drawn = this._strokeTracesBatched(octx, list, strokeOpts);
            if (drawn > 0) {
              // Composite the entire layer once at uniform alpha -> zero joint overlap shadows/dots
              ctx.save();
              ctx.globalAlpha = alpha;
              ctx.drawImage(off, 0, 0, cw, ch);
              ctx.restore();
            }
            return;
          }
        }

        // Headless fallback (e.g. Node unit tests without DOM canvas)
        ctx.save();
        ctx.lineCap = 'round';
        ctx.lineJoin = 'round';
        ctx.globalAlpha = alpha;
        ctx.strokeStyle = solidColor;
        this._strokeTracesBatched(ctx, list, strokeOpts);
        ctx.restore();
      },

      _drawTraces(ctx, activeCopperSet, hasCopperDim) {
        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const bbox = this.getBoardBbox();
        const frustum = this._getWorldFrustum(24);
        const spatial = bucket ? ensureBucketSpatial(bucket, bbox) : null;
        const traces = (spatial && spatial.traces && querySpatialRange(spatial.traces, frustum.minX, frustum.minY, frustum.maxX, frustum.maxY))
          || (bucket ? bucket.traces : (this.scene && Array.isArray(this.scene.traces) ? this.scene.traces : []));
        if (traces.length === 0) return;

        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        if (isGndProfile) {
          const wantGhost = Boolean(this.viewOptions.showReferenceTraces);
          const focusTraces = [];
          const ghostTraces = [];
          for (let i = 0; i < traces.length; i += 1) {
            const tr = traces[i];
            if (!bucket && !this._matchLayer(tr.layer, effLayer)) continue;
            if (this._matchesFocusNet(tr.net)) {
              focusTraces.push(tr);
            } else if (wantGhost) {
              ghostTraces.push(tr);
            }
          }
          if (wantGhost && ghostTraces.length > 0) {
            this._renderFlatTracePass(ctx, ghostTraces, 'rgba(148, 163, 184, 1)', 0.14, {
              minLenPx: 1.5,
              minWidthPx: 0.75,
            });
          }
          if (focusTraces.length > 0) {
            const fieldActive = this._isHeatmapOverlayActive();
            this._renderFlatTracePass(
              ctx,
              focusTraces,
              'rgb(46, 134, 164)',
              fieldActive ? 0.28 : 0.78,
            );
          }
          return;
        }

        const activeBaseTraces = [];
        const hiTraces = [];
        for (let i = 0; i < traces.length; i += 1) {
          const tr = traces[i];
          if (!bucket && !this._matchLayer(tr.layer, effLayer)) continue;
          if (activeCopperSet.has(tr.net)) {
            hiTraces.push(tr);
          } else {
            activeBaseTraces.push(tr);
          }
        }

        const pal = this._getLayerPalette(effLayer);
        this._renderFlatTracePass(ctx, activeBaseTraces, pal.traceSolid, hasCopperDim ? 0.52 : 0.92);
        this._renderFlatTracePass(ctx, hiTraces, pal.traceHi, 0.98);
      },

      _tracePad(ctx, pad) {
        ctx.beginPath();
        if (pad.copper && pad.copper.length) {
          for (const poly of pad.copper) {
            this._tracePolygonRing(ctx, poly.ext);
            for (const hole of poly.holes) this._tracePolygonRing(ctx, hole);
          }
          return;
        }
        const [cx, cy] = this.worldToScreen(pad.x, pad.y);
        const w = pad.w * this.cam.scale;
        const h = pad.h * this.cam.scale;
        if (pad.drill > 0 && Math.abs(pad.w - pad.h) < 0.001) {
          ctx.arc(cx, cy, w * 0.5, 0, Math.PI * 2);
        } else if (typeof ctx.roundRect === 'function') {
          ctx.roundRect(cx - w * 0.5, cy - h * 0.5, w, h, Math.min(w, h) * 0.18);
        } else {
          ctx.rect(cx - w * 0.5, cy - h * 0.5, w, h);
        }
      },

      _drawPads(ctx, hiCompSet, activeCopperSet, hasCopperDim, onlyHighlightedComponents = false) {
        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const frustum = this._getWorldFrustum(16);
        const bbox = this.getBoardBbox();
        const spatial = bucket ? ensureBucketSpatial(bucket, bbox) : null;
        const pads = (spatial && spatial.pads && querySpatialRange(spatial.pads, frustum.minX, frustum.minY, frustum.maxX, frustum.maxY))
          || (bucket ? bucket.pads : (this.scene && Array.isArray(this.scene.pads) ? this.scene.pads : []));
        if (pads.length === 0) return;

        const lod = this._activeLod;
        const minPadPx = lod ? lod.minPadPx : 0;
        const padRectThresh = lod ? lod.padRectThresholdPx : 1.8;
        const minX = bbox[0];
        const maxY = bbox[3];
        const ox = this.cam.offsetX;
        const oy = this.cam.offsetY;
        const scale = this.cam.scale;

        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        if (isGndProfile) {
          if (onlyHighlightedComponents) return;
          const fieldActive = this._isHeatmapOverlayActive();
          const light = Boolean(this._isLightTheme);
          const padFill = fieldActive
            ? (light ? 'rgba(34, 96, 126, 0.22)' : 'rgba(72, 168, 196, 0.22)')
            : (light ? 'rgba(34, 96, 126, 0.62)' : 'rgba(72, 168, 196, 0.56)');
          const padStroke = fieldActive
            ? (light ? 'rgba(22, 72, 98, 0.34)' : 'rgba(120, 206, 228, 0.32)')
            : (light ? 'rgba(22, 72, 98, 0.76)' : 'rgba(120, 206, 228, 0.68)');
          ctx.save();
          ctx.fillStyle = padFill;
          ctx.strokeStyle = padStroke;
          ctx.lineWidth = 0.9;
          for (let i = 0; i < pads.length; i += 1) {
            const p = pads[i];
            if (!bucket && !this._matchLayer(p.layer, effLayer)) continue;
            if (!this._matchesFocusNet(p.net)) continue;
            if (!this._padInFrustum(p, frustum)) continue;
            this._tracePad(ctx, p);
            ctx.fill('evenodd');
            if (!fieldActive) ctx.stroke();
          }
          ctx.restore();
          return;
        }

        const pal = this._getLayerPalette(effLayer);
        // Group simple/hole-free pads by fillStyle to cut thousands of fill() calls down to ~2-4.
        const styleBuckets = new Map();
        const pushBucket = (style, pad) => {
          let arr = styleBuckets.get(style);
          if (!arr) { arr = []; styleBuckets.set(style, arr); }
          arr.push(pad);
        };
        const complexPads = [];

        for (let i = 0; i < pads.length; i += 1) {
          const p = pads[i];
          const isCompHi = hiCompSet.has(p.ref);
          if (onlyHighlightedComponents && !isCompHi) continue;
          if (!bucket && !this._matchLayer(p.layer, effLayer)) continue;
          if (!this._padInFrustum(p, frustum)) continue;
          const isTht = p.drill > 0;
          const isNetHi = activeCopperSet.has(p.net);
          const sw = p._bbox ? (p._bbox[2] - p._bbox[0]) * scale : finiteOr(p.w, 0) * scale;
          const sh = p._bbox ? (p._bbox[3] - p._bbox[1]) * scale : finiteOr(p.h, 0) * scale;
          const maxDim = Math.max(sw, sh);
          if (!isCompHi && !isNetHi && maxDim < minPadPx) continue;

          let fillStyle;
          if (isCompHi) {
            fillStyle = SUBSTRATE_STYLE.compPadHi;
          } else if (isTht) {
            fillStyle = isNetHi ? SUBSTRATE_STYLE.multiPad : (hasCopperDim ? SUBSTRATE_STYLE.multiPadDim : SUBSTRATE_STYLE.multiPad);
          } else if (isNetHi) {
            fillStyle = pal.padHi;
          } else {
            fillStyle = hasCopperDim ? pal.padDim : pal.pad;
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

        ctx.save();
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
        ctx.restore();
      },

      _drawPadDrills(ctx) {
        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const bbox = this.getBoardBbox();
        const frustum = this._getWorldFrustum(16);
        const spatial = bucket ? ensureBucketSpatial(bucket, bbox) : null;
        const drillPads = (spatial && spatial.drillPads && querySpatialRange(spatial.drillPads, frustum.minX, frustum.minY, frustum.maxX, frustum.maxY))
          || (bucket ? bucket.drillPads : (this.scene && Array.isArray(this.scene.pads) ? this.scene.pads : []));
        if (drillPads.length === 0) return;

        const lod = this._activeLod;
        const minDrillR = lod ? lod.minViaDrillR : 0.3;
        const minX = bbox[0];
        const maxY = bbox[3];
        const ox = this.cam.offsetX;
        const oy = this.cam.offsetY;
        const scale = this.cam.scale;
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        ctx.save();
        ctx.fillStyle = isGndProfile && this._isLightTheme
          ? 'rgba(54, 66, 76, 0.72)'
          : SUBSTRATE_STYLE.padDrill;
        ctx.beginPath();
        let batched = 0;
        for (let i = 0; i < drillPads.length; i += 1) {
          const pad = drillPads[i];
          if (!(pad.drill > 0) && !(pad.drill_outline && pad.drill_outline.length >= 3)) continue;
          if (!bucket && !this._matchLayer(pad.layer, effLayer)) continue;
          if (isGndProfile && !this._matchesFocusNet(pad.net)) continue;
          if (!this._padInFrustum(pad, frustum)) continue;
          if (pad.drill_outline && pad.drill_outline.length) {
            if (batched > 0) {
              ctx.fill();
              ctx.beginPath();
              batched = 0;
            }
            ctx.beginPath();
            this._tracePolygonRing(ctx, pad.drill_outline);
            ctx.fill();
            ctx.beginPath();
          } else {
            const r = pad.drill * scale * 0.5;
            if (r < minDrillR) continue;
            const x = ox + (pad.x - minX) * scale;
            const y = oy + (maxY - pad.y) * scale;
            ctx.moveTo(x + r, y);
            ctx.arc(x, y, r, 0, Math.PI * 2);
            batched += 1;
          }
        }
        if (batched > 0) ctx.fill();
        ctx.restore();
      },

      _drawVias(ctx, activeCopperSet, hasCopperDim) {
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        if (isGndProfile && this.viewOptions.suppressBaseVias) return;

        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const bbox = this.getBoardBbox();
        const frustum = this._getWorldFrustum(16);
        const spatial = bucket ? ensureBucketSpatial(bucket, bbox) : null;
        const vias = (spatial && spatial.vias && querySpatialRange(spatial.vias, frustum.minX, frustum.minY, frustum.maxX, frustum.maxY))
          || (bucket ? bucket.vias : (this.scene && Array.isArray(this.scene.vias) ? this.scene.vias : []));
        if (vias.length === 0) return;

        const minX = bbox[0];
        const maxY = bbox[3];
        const ox = this.cam.offsetX;
        const oy = this.cam.offsetY;
        const scale = this.cam.scale;
        const cw = this.viewport.width || 640;
        const ch = this.viewport.height || 420;
        const lod = this._activeLod;
        const minOuterR = lod ? lod.minViaOuterR : 0;
        const minDrillR = lod ? lod.minViaDrillR : 0.3;
        const rectThreshR = lod ? lod.viaRectThresholdR : 0;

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

        if (isGndProfile) {
          const light = Boolean(this._isLightTheme);
          const focusRing = light ? 'rgba(34, 96, 126, 0.54)' : 'rgba(76, 172, 198, 0.48)';
          const focusDrill = light ? 'rgba(54, 66, 76, 0.78)' : SUBSTRATE_STYLE.viaDrill;
          const foreignHole = light ? 'rgba(64, 76, 86, 0.30)' : 'rgba(18, 24, 32, 0.62)';
          const focusRings = [];
          const focusDrills = [];
          const foreignHoles = [];
          const gndMinR = Math.max(0.55, minOuterR);
          for (let i = 0; i < vias.length; i += 1) {
            const v = vias[i];
            if (!bucket && !this._viaOnLayer(v, effLayer)) continue;
            const outerR = Math.max(v.pad || 0, v.drill || 0) * scale * 0.5;
            if (outerR < gndMinR) continue;
            const cx = ox + (v.x - minX) * scale;
            const cy = oy + (maxY - v.y) * scale;
            if (cx + outerR < -2 || cx - outerR > cw + 2 || cy + outerR < -2 || cy - outerR > ch + 2) continue;
            if (this._matchesFocusNet(v.net)) {
              focusRings.push(cx, cy, outerR);
              const innerR = (v.drill || 0) * scale * 0.5;
              if (innerR >= Math.max(0.35, minDrillR)) {
                focusDrills.push(cx, cy, innerR);
              }
            } else {
              foreignHoles.push(cx, cy, outerR);
            }
          }
          ctx.save();
          paintDisks(foreignHoles, foreignHole);
          paintDisks(focusRings, focusRing);
          paintDisks(focusDrills, focusDrill);
          ctx.restore();
          return;
        }

        const normalRings = [];
        const hiRings = [];
        const drills = [];
        for (let i = 0; i < vias.length; i += 1) {
          const v = vias[i];
          if (!bucket && !this._viaOnLayer(v, effLayer)) continue;
          const outerR = v.pad * scale * 0.5;
          const isNetHi = activeCopperSet.has(v.net);
          if (!isNetHi && outerR < minOuterR) continue;
          const cx = ox + (v.x - minX) * scale;
          const cy = oy + (maxY - v.y) * scale;
          if (cx + outerR < -2 || cx - outerR > cw + 2 || cy + outerR < -2 || cy - outerR > ch + 2) continue;
          if (isNetHi) {
            hiRings.push(cx, cy, outerR);
          } else {
            normalRings.push(cx, cy, outerR);
          }
          const innerR = v.drill * scale * 0.5;
          if (innerR >= minDrillR) {
            drills.push(cx, cy, innerR);
          }
        }

        ctx.save();
        paintDisks(normalRings, hasCopperDim ? SUBSTRATE_STYLE.viaRingDim : SUBSTRATE_STYLE.viaRing);
        paintDisks(hiRings, SUBSTRATE_STYLE.copperHi);
        paintDisks(drills, SUBSTRATE_STYLE.viaDrill);
        ctx.restore();
      },

    };

    const api = { passes };
    if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
      Object.assign(globalThis, { PcbCanvasRenderCopper: api });
    }
    if (typeof module !== 'undefined' && module.exports) {
      Object.assign(module, { exports: api });
    }
    return api;
  })();
