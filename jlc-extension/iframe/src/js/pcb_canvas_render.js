  // ===== 2D PCB Canvas Spatial Index & Vector Rendering Passes =====
  const PcbCanvasRender = (() => {
    function _loadSibling(file, globalKey) {
      if (typeof globalThis !== 'undefined' && globalThis[globalKey]) return globalThis[globalKey];
      if (typeof require === 'function') {
        const candidates = ['./' + file, './jlc-extension/iframe/src/js/' + file, './iframe/src/js/' + file];
        for (let i = 0; i < candidates.length; i += 1) {
          try {
            const load = require;
            const loaded = load(candidates[i]);
            if (typeof globalThis !== 'undefined' && globalThis[globalKey]) return globalThis[globalKey];
            if (loaded && Object.keys(loaded).length > 0) return loaded;
          } catch (_) { /* try next */ }
        }
      }
      return null;
    }
    /** @type {typeof PcbCanvasPalette} */
    const _pal = (typeof PcbCanvasPalette !== 'undefined')
      ? PcbCanvasPalette
      : _loadSibling('pcb_canvas_palette.js', 'PcbCanvasPalette');
    /** @type {typeof PcbCanvasField} */
    const _fld = (typeof PcbCanvasField !== 'undefined')
      ? PcbCanvasField
      : _loadSibling('pcb_canvas_field.js', 'PcbCanvasField');
    /** @type {typeof PcbCanvasFieldWorker | null} */
    const _wrk = (typeof PcbCanvasFieldWorker !== 'undefined')
      ? PcbCanvasFieldWorker
      : _loadSibling('pcb_canvas_field_worker.js', 'PcbCanvasFieldWorker');

    const SUBSTRATE_STYLE = _pal.SUBSTRATE_STYLE;
    const PHYSICS_SCALAR_MODES = _pal.PHYSICS_SCALAR_MODES;
    const MAX_GRID_LINES = _pal.MAX_GRID_LINES;
    const samplePhysicsHeatRamp = _pal.samplePhysicsHeatRamp;
    const finiteOr = _pal.finiteOr;
    const computeTextureDimensions = _fld.computeTextureDimensions;
    const buildColorLut = _fld.buildColorLut;
    const fieldTexture = _fld.fieldTexture;
    const contourCacheKey = _fld.contourCacheKey;
    const getCachedContourSegmentsIfPresent = _fld.getCachedContourSegmentsIfPresent;
    const putCachedContourSegments = _fld.putCachedContourSegments;
    const drawContours = _fld.drawContours;

    // Uniform 2D spatial grid built lazily per layer bucket on dense boards
    // to accelerate hover picking (O(1) cell lookup) and zoomed-in frustum culling.
    const SPATIAL_GRID_COLS = 24;
    const SPATIAL_GRID_ROWS = 24;
    const SPATIAL_MIN_ITEMS = 120;
    const EMPTY_SET = new Set();
    const TAG_FONT = 'bold 11px Consolas, monospace';
    const TAG_WIDTH_CACHE_MAX = 4096;

    function createSpatialGrid(bbox, items, getBounds) {
      if (!Array.isArray(items) || items.length < SPATIAL_MIN_ITEMS) return null;
      const minX = bbox[0];
      const minY = bbox[1];
      const spanX = Math.max(1e-3, bbox[2] - minX);
      const spanY = Math.max(1e-3, bbox[3] - minY);
      const cols = SPATIAL_GRID_COLS;
      const rows = SPATIAL_GRID_ROWS;
      const invW = cols / spanX;
      const invH = rows / spanY;
      const cells = new Array(cols * rows);
      for (let idx = 0; idx < items.length; idx += 1) {
        const b = getBounds(items[idx]);
        if (!b) continue;
        const c0 = Math.max(0, Math.min(cols - 1, Math.floor((b[0] - minX) * invW)));
        const c1 = Math.max(0, Math.min(cols - 1, Math.floor((b[2] - minX) * invW)));
        const r0 = Math.max(0, Math.min(rows - 1, Math.floor((b[1] - minY) * invH)));
        const r1 = Math.max(0, Math.min(rows - 1, Math.floor((b[3] - minY) * invH)));
        for (let r = r0; r <= r1; r += 1) {
          const rowOff = r * cols;
          for (let c = c0; c <= c1; c += 1) {
            const ci = rowOff + c;
            let list = cells[ci];
            if (!list) {
              list = [];
              cells[ci] = list;
            }
            list.push(idx);
          }
        }
      }
      return {
        minX,
        minY,
        invW,
        invH,
        cols,
        rows,
        cells,
        items,
        seen: new Uint32Array(items.length),
        stamp: 0,
      };
    }

    function querySpatialRange(grid, x0, y0, x1, y1) {
      if (!grid) return null;
      const c0 = Math.max(0, Math.min(grid.cols - 1, Math.floor((x0 - grid.minX) * grid.invW)));
      const c1 = Math.max(0, Math.min(grid.cols - 1, Math.floor((x1 - grid.minX) * grid.invW)));
      const r0 = Math.max(0, Math.min(grid.rows - 1, Math.floor((y0 - grid.minY) * grid.invH)));
      const r1 = Math.max(0, Math.min(grid.rows - 1, Math.floor((y1 - grid.minY) * grid.invH)));
      const cellCount = (c1 - c0 + 1) * (r1 - r0 + 1);
      // When zoomed out covering most cells, scanning the flat array directly is faster.
      if (cellCount >= (grid.cols * grid.rows) * 0.45) return null;
      let stamp = grid.stamp + 1;
      if (stamp >= 0xfffffffe) {
        grid.seen.fill(0);
        stamp = 1;
      }
      grid.stamp = stamp;
      const seen = grid.seen;
      const items = grid.items;
      const cells = grid.cells;
      const cols = grid.cols;
      const out = [];
      for (let r = r0; r <= r1; r += 1) {
        const rowOff = r * cols;
        for (let c = c0; c <= c1; c += 1) {
          const list = cells[rowOff + c];
          if (!list) continue;
          for (let k = 0; k < list.length; k += 1) {
            const idx = list[k];
            if (seen[idx] !== stamp) {
              seen[idx] = stamp;
              out.push(items[idx]);
            }
          }
        }
      }
      return out;
    }

    function getPadCopperBbox(p) {
      if (!p || !p.copper || !p.copper.length) return null;
      if (p._bbox !== undefined) return p._bbox;
      let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      for (let i = 0; i < p.copper.length; i += 1) {
        const ext = p.copper[i] && p.copper[i].ext;
        if (!Array.isArray(ext)) continue;
        for (let j = 0; j < ext.length; j += 1) {
          const pt = ext[j];
          if (!pt) continue;
          if (pt[0] < minX) minX = pt[0];
          if (pt[0] > maxX) maxX = pt[0];
          if (pt[1] < minY) minY = pt[1];
          if (pt[1] > maxY) maxY = pt[1];
        }
      }
      p._bbox = Number.isFinite(minX) ? [minX, minY, maxX, maxY] : null;
      return p._bbox;
    }

    function ensureBucketSpatial(bucket, bbox) {
      if (!bucket) return null;
      if (bucket._spatial) return bucket._spatial;
      const sp = {
        vias: createSpatialGrid(bbox, bucket.vias, (v) => {
          if (!v || !Number.isFinite(v.x) || !Number.isFinite(v.y)) return null;
          const r = Math.max(finiteOr(v.pad, 0), finiteOr(v.drill, 0)) * 0.5 + 0.5;
          return [v.x - r, v.y - r, v.x + r, v.y + r];
        }),
        pads: createSpatialGrid(bbox, bucket.pads, (p) => {
          if (!p) return null;
          const polyBox = getPadCopperBbox(p);
          if (polyBox) return polyBox;
          if (!Number.isFinite(p.x) || !Number.isFinite(p.y)) return null;
          const r = Math.max(finiteOr(p.w, 0), finiteOr(p.h, 0)) * 0.6 + 0.4;
          return [p.x - r, p.y - r, p.x + r, p.y + r];
        }),
        traces: createSpatialGrid(bbox, bucket.traces, (tr) => {
          if (!tr || !(tr.w > 0)) return null;
          const hw = tr.w * 0.5;
          return [
            Math.min(tr.x1, tr.x2) - hw,
            Math.min(tr.y1, tr.y2) - hw,
            Math.max(tr.x1, tr.x2) + hw,
            Math.max(tr.y1, tr.y2) + hw,
          ];
        }),
        activeComponents: createSpatialGrid(bbox, bucket.activeComponents, (c) => {
          if (!c || !Number.isFinite(c.x) || !Number.isFinite(c.y)) return null;
          const hw = finiteOr(c.w, 1) * 0.5 + 0.5;
          const hh = finiteOr(c.h, 1) * 0.5 + 0.5;
          return [c.x - hw, c.y - hh, c.x + hw, c.y + hh];
        }),
        components: createSpatialGrid(bbox, bucket.components, (c) => {
          if (!c) return null;
          let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
          if (Number.isFinite(c.x) && Number.isFinite(c.y)) {
            const halfR = Math.hypot(finiteOr(c.w, 2), finiteOr(c.h, 2)) * 0.5 + 1.0;
            minX = c.x - halfR;
            minY = c.y - halfR;
            maxX = c.x + halfR;
            maxY = c.y + halfR;
          }
          if (Array.isArray(c.graphics) && c.graphics.length > 0) {
            for (let gIdx = 0; gIdx < c.graphics.length; gIdx += 1) {
              const g = c.graphics[gIdx];
              if (!g || !Array.isArray(g.paths)) continue;
              const pad = finiteOr(g.w, 0) * 0.5 + 0.2;
              for (let pIdx = 0; pIdx < g.paths.length; pIdx += 1) {
                const path = g.paths[pIdx];
                if (!Array.isArray(path)) continue;
                for (let k = 0; k < path.length; k += 1) {
                  const pt = path[k];
                  if (!pt) continue;
                  if (pt[0] - pad < minX) minX = pt[0] - pad;
                  if (pt[0] + pad > maxX) maxX = pt[0] + pad;
                  if (pt[1] - pad < minY) minY = pt[1] - pad;
                  if (pt[1] + pad > maxY) maxY = pt[1] + pad;
                }
              }
            }
          }
          return Number.isFinite(minX) ? [minX, minY, maxX, maxY] : null;
        }),
        drillPads: createSpatialGrid(bbox, bucket.drillPads, (p) => {
          if (!p) return null;
          let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
          if (Array.isArray(p.drill_outline) && p.drill_outline.length >= 3) {
            for (let i = 0; i < p.drill_outline.length; i += 1) {
              const pt = p.drill_outline[i];
              if (!pt) continue;
              if (pt[0] < minX) minX = pt[0];
              if (pt[0] > maxX) maxX = pt[0];
              if (pt[1] < minY) minY = pt[1];
              if (pt[1] > maxY) maxY = pt[1];
            }
          }
          const polyBox = getPadCopperBbox(p);
          if (polyBox) {
            if (polyBox[0] < minX) minX = polyBox[0];
            if (polyBox[1] < minY) minY = polyBox[1];
            if (polyBox[2] > maxX) maxX = polyBox[2];
            if (polyBox[3] > maxY) maxY = polyBox[3];
          }
          if (Number.isFinite(p.x) && Number.isFinite(p.y)) {
            const r = Math.max(finiteOr(p.drill, 0), finiteOr(p.w, 0), finiteOr(p.h, 0)) * 0.65 + 0.4;
            if (p.x - r < minX) minX = p.x - r;
            if (p.y - r < minY) minY = p.y - r;
            if (p.x + r > maxX) maxX = p.x + r;
            if (p.y + r > maxY) maxY = p.y + r;
          }
          return Number.isFinite(minX) ? [minX, minY, maxX, maxY] : null;
        }),
      };
      bucket._spatial = sp;
      return sp;
    }

    /** @satisfies {ThisType<InstanceType<typeof PcbCanvasEngine>>} */
    const passes = {
      _getWorldFrustum(marginPx) {
        const m = finiteOr(marginPx, 24);
        const cw = Math.max(80, finiteOr(this.viewport.width, 640));
        const ch = Math.max(80, finiteOr(this.viewport.height, 420));
        const [ax, ay] = this.screenToWorld(-m, ch + m);
        const [bx, by] = this.screenToWorld(cw + m, -m);
        return {
          minX: Math.min(ax, bx),
          maxX: Math.max(ax, bx),
          minY: Math.min(ay, by),
          maxY: Math.max(ay, by),
        };
      },

      _padInFrustum(p, frustum) {
        if (!frustum || !p) return true;
        if (p.copper && p.copper.length) {
          const b = getPadCopperBbox(p);
          if (b) {
            return b[2] >= frustum.minX && b[0] <= frustum.maxX && b[3] >= frustum.minY && b[1] <= frustum.maxY;
          }
        }
        const r = Math.max(finiteOr(p.w, 0), finiteOr(p.h, 0)) * 0.65 + 0.4;
        return (
          p.x + r >= frustum.minX
          && p.x - r <= frustum.maxX
          && p.y + r >= frustum.minY
          && p.y - r <= frustum.maxY
        );
      },

      _compInFrustum(c, frustum) {
        if (!frustum || !c) return true;
        const scale = Math.max(1e-6, this.cam.scale);
        const halfR = Math.hypot(finiteOr(c.w, 2), finiteOr(c.h, 2)) * 0.75 + 2.0;
        const badgeExtraMm = 26 / scale;
        return (
          c.x + halfR >= frustum.minX
          && c.x - halfR <= frustum.maxX
          && c.y + halfR + badgeExtraMm >= frustum.minY
          && c.y - halfR <= frustum.maxY
        );
      },

      _ringBbox(ring) {
        if (!Array.isArray(ring) || ring.length === 0) return null;
        let minX = Infinity;
        let minY = Infinity;
        let maxX = -Infinity;
        let maxY = -Infinity;
        for (let i = 0; i < ring.length; i += 1) {
          const pt = ring[i];
          if (!pt) continue;
          if (pt[0] < minX) minX = pt[0];
          if (pt[0] > maxX) maxX = pt[0];
          if (pt[1] < minY) minY = pt[1];
          if (pt[1] > maxY) maxY = pt[1];
        }
        return Number.isFinite(minX) ? [minX, minY, maxX, maxY] : null;
      },

      _pourInFrustum(pour, frustum) {
        if (!frustum || !pour) return true;
        if (pour._bbox === undefined) {
          pour._bbox = this._ringBbox(pour.ext);
        }
        const b = pour._bbox;
        if (!b) return true;
        return b[2] >= frustum.minX && b[0] <= frustum.maxX && b[3] >= frustum.minY && b[1] <= frustum.maxY;
      },

      _tracePolygonRing(ctx, ring, closed = true, minStepPx = 0) {
        if (!Array.isArray(ring) || ring.length < (closed ? 3 : 2)) return;
        const bbox = this.getBoardBbox();
        const minX = bbox[0];
        const maxY = bbox[3];
        const ox = this.cam.offsetX;
        const oy = this.cam.offsetY;
        const scale = this.cam.scale;
        const x0 = ox + (ring[0][0] - minX) * scale;
        const y0 = oy + (maxY - ring[0][1]) * scale;
        ctx.moveTo(x0, y0);
        const step = minStepPx > 0 ? minStepPx : (this._activeLod ? this._activeLod.polyMinStepPx : 0);
        let lastX = x0;
        let lastY = y0;
        const lastIdx = ring.length - 1;
        for (let i = 1; i < ring.length; i += 1) {
          const xi = ox + (ring[i][0] - minX) * scale;
          const yi = oy + (maxY - ring[i][1]) * scale;
          if (step > 0 && i < lastIdx && Math.abs(xi - lastX) + Math.abs(yi - lastY) < step) {
            continue;
          }
          ctx.lineTo(xi, yi);
          lastX = xi;
          lastY = yi;
        }
        if (closed) ctx.closePath();
      },

      _rulerMetrics() {
        const unit = typeof getActiveDesignRules === 'function' && getActiveDesignRules().rulerUnit === 'mil' ? 'mil' : 'mm';
        const mmPerUnit = unit === 'mil' ? UnitUtils.MM_PER_MIL : 1;
        const scale = Number.isFinite(this.cam.scale) && this.cam.scale > 0 ? this.cam.scale : 1;
        // Choose a 1/2/5 interval with room for a coordinate between major ticks.
        const target = 64 / (scale * mmPerUnit);
        if (!Number.isFinite(target) || target <= 0) {
          return { unit, step: 10, pitch: 6.4 };
        }
        const decade = 10 ** Math.floor(Math.log10(target));
        const mult = [1, 2, 5, 10].find(n => n * decade >= target) || 10;
        const step = mult * decade;
        const pitch = step * mmPerUnit * scale / 10;
        if (!Number.isFinite(step) || step <= 0 || !Number.isFinite(pitch) || pitch < 1) {
          return { unit, step: 10, pitch: 6.4 };
        }
        return { unit, step, pitch };
      },

      _drawGrid(ctx, cw, ch, gridColor, ruler) {
        const step = ruler && Number.isFinite(ruler.pitch) ? ruler.pitch * 2 : NaN;
        if (!Number.isFinite(step) || step < 2 || !Number.isFinite(cw) || !Number.isFinite(ch) || cw <= 0 || ch <= 0) {
          return;
        }
        const [originX, originY] = this.worldToScreen(0, 0);
        if (!Number.isFinite(originX) || !Number.isFinite(originY)) return;
        ctx.strokeStyle = gridColor || SUBSTRATE_STYLE.grid;
        ctx.lineWidth = 1;
        ctx.beginPath();
        let xCount = 0;
        for (let x = ((originX % step) + step) % step; x < cw && xCount < MAX_GRID_LINES; x += step, xCount += 1) {
          ctx.moveTo(Math.floor(x) + 0.5, 0);
          ctx.lineTo(Math.floor(x) + 0.5, ch);
        }
        let yCount = 0;
        for (let y = ((originY % step) + step) % step; y < ch && yCount < MAX_GRID_LINES; y += step, yCount += 1) {
          ctx.moveTo(0, Math.floor(y) + 0.5);
          ctx.lineTo(cw, Math.floor(y) + 0.5);
        }
        ctx.stroke();
      },

      _drawSubstrate(ctx, palette) {
        const bbox = this.getBoardBbox();
        const outline = this.scene && this.scene.outline;
        ctx.save();
        ctx.beginPath();
        if (outline && Array.isArray(outline.exterior) && outline.exterior.length >= 3) {
          this._tracePolygonRing(ctx, outline.exterior);
          if (Array.isArray(outline.cutouts)) {
            for (let i = 0; i < outline.cutouts.length; i += 1) {
              this._tracePolygonRing(ctx, outline.cutouts[i]);
            }
          }
          ctx.fillStyle = palette ? palette.bg : SUBSTRATE_STYLE.fr4Fill;
          ctx.fill('evenodd');
          // Stroke exterior
          ctx.beginPath();
          this._tracePolygonRing(ctx, outline.exterior);
          ctx.strokeStyle = palette ? palette.edge : SUBSTRATE_STYLE.fr4Edge;
          ctx.lineWidth = 1.4;
          ctx.stroke();
          // Stroke cutouts
          if (Array.isArray(outline.cutouts) && outline.cutouts.length > 0) {
            ctx.beginPath();
            for (let i = 0; i < outline.cutouts.length; i += 1) {
              this._tracePolygonRing(ctx, outline.cutouts[i]);
            }
            ctx.strokeStyle = palette ? palette.edge : SUBSTRATE_STYLE.cutoutEdge;
            ctx.lineWidth = 1.0;
            ctx.stroke();
          }
        } else {
          const [x0, y0] = this.worldToScreen(bbox[0], bbox[3]);
          const [x1, y1] = this.worldToScreen(bbox[2], bbox[1]);
          ctx.fillStyle = palette ? palette.bg : SUBSTRATE_STYLE.fr4Fill;
          ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
          ctx.strokeStyle = palette ? palette.edge : SUBSTRATE_STYLE.fr4Edge;
          ctx.lineWidth = 1.25;
          ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
        }
        ctx.restore();
      },

      _isHeatmapOverlayActive() {
        const ov = this.overlay;
        const effLayer = this._effectiveLayer();
        return Boolean(
          ov && ov.visible && ov.hm && ov.fieldArr && this.scene
          && this._matchLayer(ov.hm.layer, effLayer)
        );
      },

      _cancelOverlayRepaint() {
        if (this._overlayRepaintRaf) {
          if (typeof cancelAnimationFrame === 'function') {
            cancelAnimationFrame(this._overlayRepaintRaf);
          } else {
            clearTimeout(this._overlayRepaintRaf);
          }
          this._overlayRepaintRaf = 0;
        }
      },

      _scheduleOverlayRepaint() {
        if (this._overlayRepaintRaf) return;
        const target = this._lastRenderTarget;
        const opts = this._lastRenderOpts;
        if (!target) return;
        const run = () => {
          this._overlayRepaintRaf = 0;
          const curTarget = this._lastRenderTarget;
          if (!curTarget) return;
          if (typeof curTarget.isConnected === 'boolean' && !curTarget.isConnected) return;
          this.render(curTarget, this._lastRenderOpts || opts);
        };
        if (typeof requestAnimationFrame === 'function') {
          this._overlayRepaintRaf = requestAnimationFrame(run);
        } else {
          this._overlayRepaintRaf = /** @type {any} */ (setTimeout(run, 0));
        }
      },

      _disposeFieldWorker() {
        this._cancelOverlayRepaint();
        if (this._fieldWorker) {
          this._fieldWorker.dispose();
          this._fieldWorker = null;
        }
        this._overlayPendingKey = null;
        this._overlayPendingJob = null;
        this._overlayLatestRequestId += 1;
      },

      _ensureFieldWorker() {
        if (!_wrk || typeof _wrk.createClient !== 'function') return null;
        if (!this._fieldWorker) {
          this._fieldWorker = _wrk.createClient({
            onResult: (res) => this._commitWorkerFieldResult(res),
            onFallback: (meta) => this._handleWorkerFallback(meta),
          });
        }
        return this._fieldWorker;
      },

      _handleWorkerFallback(meta) {
        this._overlayPendingKey = null;
        this._overlayPendingJob = null;
        const ov = this.overlay;
        if (!meta || !ov || !ov.hm || !ov.fieldArr) return;
        if (ov.hm !== meta.hm || ov.cacheKey !== meta.cacheKey) return;
        this._buildOverlayOffscreenSync(meta.targetCap, meta.ramp);
        this._scheduleOverlayRepaint();
      },

      _commitWorkerFieldResult(res) {
        if (!res || res.requestId !== this._overlayLatestRequestId) return;
        const meta = res.meta;
        const ov = this.overlay;
        if (!meta || !ov || !ov.hm || !ov.fieldArr) return;
        if (ov.hm !== meta.hm || ov.cacheKey !== meta.cacheKey) return;
        if (res.pixels && typeof document !== 'undefined') {
          const off = this._texture || document.createElement('canvas');
          if (off.width !== res.outW) off.width = res.outW;
          if (off.height !== res.outH) off.height = res.outH;
          const ctx = off.getContext('2d');
          if (ctx) {
            const ImageDataCtor = typeof window !== 'undefined' ? window.ImageData : undefined;
            let img;
            if (typeof ImageDataCtor === 'function') {
              img = new ImageDataCtor(res.pixels, res.outW, res.outH);
            } else {
              img = ctx.createImageData(res.outW, res.outH);
              img.data.set(res.pixels);
            }
            ctx.putImageData(img, 0, 0);
          }
          ov.offscreen = off;
          this._texture = off;
          this._overlayTexCap = meta.targetCap;
        }
        if (res.contours && meta.contourKey) {
          putCachedContourSegments(meta.contourKey, res.contours);
        }
        this._overlayTexVersion += 1;
        this._overlayPendingKey = null;
        this._overlayPendingJob = null;
        this._scheduleOverlayRepaint();
      },

      _buildOverlayOffscreenSync(targetCap, ramp) {
        const ov = this.overlay;
        if (!ov.hm || !ov.hm.nx || !ov.hm.ny || !ov.fieldArr || typeof document === 'undefined') return null;
        ov.offscreen = fieldTexture(ov.hm, ov.fieldArr, ov.vmin, ov.vmax, ramp,
          !this.scene.gridOnly, this._texture, targetCap);
        this._texture = ov.offscreen;
        this._overlayTexCap = targetCap;
        this._overlayTexVersion += 1;
        return ov.offscreen;
      },

      _buildOverlayOffscreen() {
        const ov = this.overlay;
        if (!ov.hm || !ov.hm.nx || !ov.hm.ny || !ov.fieldArr || typeof document === 'undefined') return null;
        const isStreaming = Boolean(ov.hm.streaming || ov.hm.interactive || this._interacting);
        const lodCap = this._activeLod ? this._activeLod.heatmapCap : 768;
        const targetCap = ov.hm.scrubbing
          ? 320
          : (isStreaming ? Math.min(lodCap, 512) : Math.min(lodCap, 768));
        const needTex = !ov.offscreen || this._overlayTexCap < targetCap;
        const wantContours = Boolean(ov.contours && ov.vmax > ov.vmin);
        const cachedContours = wantContours
          ? getCachedContourSegmentsIfPresent(ov.hm, ov.fieldArr, ov.vmin, ov.vmax)
          : null;
        const needContours = Boolean(wantContours && !cachedContours);
        if (!needTex && !needContours) {
          return ov.offscreen;
        }
        const ramp = typeof ov.colorRamp === 'function'
          ? ov.colorRamp
          : samplePhysicsHeatRamp;

        const client = this._syncOverlayOnly ? null : this._ensureFieldWorker();
        if (!client || !client.isAvailable()) {
          if (needTex) {
            return this._buildOverlayOffscreenSync(targetCap, ramp);
          }
          return ov.offscreen;
        }

        const contourKey = wantContours ? contourCacheKey(ov.hm, ov.fieldArr, ov.vmin, ov.vmax) : '';
        const vectorMask = !this.scene.gridOnly;
        const jobKey = [
          ov.cacheKey,
          targetCap,
          needTex ? '1' : '0',
          needContours ? contourKey : '',
          vectorMask ? '1' : '0',
        ].join('|');

        if (this._overlayPendingKey !== jobKey) {
          const dims = computeTextureDimensions(ov.hm, targetCap);
          const valuesCopy = _wrk.copyScalarGrid(ov.fieldArr, ov.hm.nx * ov.hm.ny);
          const lut = needTex ? buildColorLut(ramp) : null;
          const meta = {
            hm: ov.hm,
            cacheKey: ov.cacheKey,
            targetCap,
            ramp,
            contourKey,
          };
          const submitted = client.submit({
            values: valuesCopy,
            nx: ov.hm.nx,
            ny: ov.hm.ny,
            outW: dims.outW,
            outH: dims.outH,
            min: ov.vmin,
            max: ov.vmax,
            logScale: Boolean(ov.hm.logScale),
            vectorMask,
            lut,
            wantTexture: needTex,
            wantContours: needContours,
            meta,
          });
          if (submitted.fallback) {
            this._overlayPendingKey = null;
            this._overlayPendingJob = null;
            if (needTex) {
              return this._buildOverlayOffscreenSync(targetCap, ramp);
            }
            return ov.offscreen;
          }
          this._overlayPendingKey = jobKey;
          this._overlayLatestRequestId = submitted.requestId;
          this._overlayPendingJob = meta;
        }
        return ov.offscreen;
      },

      _paintCopperMask(ctx) {
        const { width, height } = this.viewport;
        const effLayer = this._effectiveLayer();
        const net = this.overlay.net;
        const clearance = this._maskClearance();
        const lod = this._activeLod;
        const outline = this.scene.outline;
        ctx.save();
        ctx.globalCompositeOperation = 'source-over';
        if (outline && outline.exterior && outline.exterior.length >= 3) {
          ctx.beginPath();
          this._tracePolygonRing(ctx, outline.exterior);
          for (const hole of outline.cutouts || []) this._tracePolygonRing(ctx, hole);
          ctx.clip('evenodd');
        }
        ctx.fillStyle = ctx.strokeStyle = SUBSTRATE_STYLE.white;
        ctx.lineCap = ctx.lineJoin = 'round';
        const bucket = this._getLayerBucket(effLayer);
        const frustum = this._getWorldFrustum(24);
        const netUpper = net ? String(net).trim().toUpperCase() : '';
        const matchNet = (itemNet) => {
          if (!net) return true;
          if (itemNet === net) return true;
          return Boolean(itemNet && String(itemNet).trim().toUpperCase() === netUpper);
        };
        const bbox = this.getBoardBbox();
        const minX = bbox[0];
        const maxY = bbox[3];
        const ox = this.cam.offsetX;
        const oy = this.cam.offsetY;
        const scale = this.cam.scale;
        const minViaOuterR = lod ? lod.minViaOuterR : 0;
        const minViaDrillR = lod ? lod.minViaDrillR : 0.3;
        const minPadPx = lod ? lod.minPadPx : 0;
        const padRectThresh = lod ? lod.padRectThresholdPx : 1.8;
        const spatial = bucket ? ensureBucketSpatial(bucket, bbox) : null;

        const pours = bucket ? bucket.pours : (this.scene.pours || []);
        for (let i = 0; i < pours.length; i += 1) {
          const p = pours[i];
          if ((!bucket && !this._matchLayer(p.layer, effLayer)) || !matchNet(p.net)) continue;
          if (!this._pourInFrustum(p, frustum)) continue;
          this._tracePour(ctx, p, frustum);
          ctx.fill('evenodd');
        }

        // Batch same-net traces by width into minimal stroke calls (spatial-culled when zoomed in)
        const traces = (spatial && spatial.traces && querySpatialRange(spatial.traces, frustum.minX, frustum.minY, frustum.maxX, frustum.maxY))
          || (bucket ? bucket.traces : (this.scene.traces || []));
        const maskTraces = [];
        for (let i = 0; i < traces.length; i += 1) {
          const tr = traces[i];
          if ((!bucket && !this._matchLayer(tr.layer, effLayer)) || !matchNet(tr.net)) continue;
          maskTraces.push(tr);
        }
        this._strokeTracesBatched(ctx, maskTraces, null);

        const pads = (spatial && spatial.pads && querySpatialRange(spatial.pads, frustum.minX, frustum.minY, frustum.maxX, frustum.maxY))
          || (bucket ? bucket.pads : (this.scene.pads || []));
        ctx.beginPath();
        let simplePadCount = 0;
        for (let i = 0; i < pads.length; i += 1) {
          const pad = pads[i];
          if ((!bucket && !this._matchLayer(pad.layer, effLayer)) || !matchNet(pad.net)) continue;
          if (!this._padInFrustum(pad, frustum)) continue;
          const sw = pad._bbox ? (pad._bbox[2] - pad._bbox[0]) * scale : finiteOr(pad.w, 0) * scale;
          const sh = pad._bbox ? (pad._bbox[3] - pad._bbox[1]) * scale : finiteOr(pad.h, 0) * scale;
          const maxDim = Math.max(sw, sh);
          if (maxDim < minPadPx) continue;
          if (maxDim <= padRectThresh) {
            const cx = pad._bbox ? ox + ((pad._bbox[0] + pad._bbox[2]) * 0.5 - minX) * scale : ox + (pad.x - minX) * scale;
            const cy = pad._bbox ? oy + (maxY - (pad._bbox[1] + pad._bbox[3]) * 0.5) * scale : oy + (maxY - pad.y) * scale;
            ctx.rect(cx - sw * 0.5, cy - sh * 0.5, sw, sh);
            simplePadCount += 1;
          } else {
            if (simplePadCount > 0) {
              ctx.fill();
              ctx.beginPath();
              simplePadCount = 0;
            }
            this._tracePad(ctx, pad);
            ctx.fill('evenodd');
            ctx.beginPath();
          }
        }
        if (simplePadCount > 0) ctx.fill();

        const vias = (spatial && spatial.vias && querySpatialRange(spatial.vias, frustum.minX, frustum.minY, frustum.maxX, frustum.maxY))
          || (bucket ? bucket.vias : (this.scene.vias || []));
        ctx.beginPath();
        let viaPadCount = 0;
        for (let i = 0; i < vias.length; i += 1) {
          const via = vias[i];
          if ((!bucket && !this._viaOnLayer(via, effLayer)) || !matchNet(via.net)) continue;
          const rPx = (via.pad || 0) * 0.5 * scale;
          if (!(rPx > 0) || rPx < minViaOuterR) continue;
          const x = ox + (via.x - minX) * scale;
          const y = oy + (maxY - via.y) * scale;
          if (x + rPx < -2 || x - rPx > width + 2 || y + rPx < -2 || y - rPx > height + 2) continue;
          ctx.moveTo(x + rPx, y);
          ctx.arc(x, y, rPx, 0, Math.PI * 2);
          viaPadCount += 1;
        }
        if (viaPadCount > 0) ctx.fill();

        ctx.globalCompositeOperation = 'destination-out';
        ctx.beginPath();
        let cutoutCount = 0;
        for (let i = 0; i < vias.length; i += 1) {
          const via = vias[i];
          if (!bucket && !this._viaOnLayer(via, effLayer)) continue;
          const foreign = net && !matchNet(via.net) && clearance != null;
          const radius = foreign ? Math.max(via.pad, via.drill) / 2 + clearance : via.drill / 2;
          const rPx = radius * scale;
          if (!(rPx > 0) || rPx < minViaDrillR) continue;
          const x = ox + (via.x - minX) * scale;
          const y = oy + (maxY - via.y) * scale;
          if (x + rPx < -2 || x - rPx > width + 2 || y + rPx < -2 || y - rPx > height + 2) continue;
          ctx.moveTo(x + rPx, y);
          ctx.arc(x, y, rPx, 0, Math.PI * 2);
          cutoutCount += 1;
        }
        if (cutoutCount > 0) ctx.fill();

        const drillPads = bucket ? bucket.drillPads : (this.scene.pads || []);
        ctx.beginPath();
        let drillCount = 0;
        for (let i = 0; i < drillPads.length; i += 1) {
          const pad = drillPads[i];
          if (!bucket && !this._matchLayer(pad.layer, effLayer)) continue;
          if (!this._padInFrustum(pad, frustum)) continue;
          if (pad.drill_outline && pad.drill_outline.length >= 3) {
            if (drillCount > 0) {
              ctx.fill();
              ctx.beginPath();
              drillCount = 0;
            }
            ctx.beginPath();
            this._tracePolygonRing(ctx, pad.drill_outline);
            ctx.fill();
            ctx.beginPath();
          } else if (pad.drill > 0) {
            const rPx = pad.drill * 0.5 * scale;
            if (rPx < minViaDrillR) continue;
            const x = ox + (pad.x - minX) * scale;
            const y = oy + (maxY - pad.y) * scale;
            if (x + rPx < -2 || x - rPx > width + 2 || y + rPx < -2 || y - rPx > height + 2) continue;
            ctx.moveTo(x + rPx, y);
            ctx.arc(x, y, rPx, 0, Math.PI * 2);
            drillCount += 1;
          }
        }
        if (drillCount > 0) ctx.fill();
        ctx.restore();
      },

      _copperBaseAlpha(theme) {
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        if (isGndProfile) return 1;
        if (theme && theme.paper) return 0.22;
        const anyOverlayActive = this._isHeatmapOverlayActive();
        if (!anyOverlayActive) return 1;
        const outlineField = Boolean(this.overlay && this.overlay.maskMode === 'outline');
        return outlineField ? 0.72 : 0.42;
      },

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

      _drawHeatmapOverlay(ctx) {
        const ov = this.overlay, hm = ov.hm;
        const effLayer = this._effectiveLayer();
        if (!ov.visible || !hm || !ov.fieldArr || !this.scene || !this._matchLayer(hm.layer, effLayer)) return;
        const isOutlineMask = ov.maskMode === 'outline';
        const staticKey = isOutlineMask
          ? JSON.stringify([ov.cacheKey, ov.net, Boolean(ov.contours), effLayer, 'outline', finiteOr(ov.opacity, 0.78)])
          : JSON.stringify([ov.cacheKey, ov.net, Boolean(ov.contours), effLayer, this._maskClearance()]);
        const blit = (x, y, w, h, smooth = true) => {
          ctx.save();
          ctx.globalAlpha = isOutlineMask ? 1 : Math.max(0.92, finiteOr(ov.opacity, 0.92));
          ctx.imageSmoothingEnabled = smooth;
          ctx.drawImage(this._fieldSurface, x, y, w, h);
          ctx.restore();
        };
        if (this._interacting && ov.offscreen && this._fieldSurface && this._fieldSurfaceMeta && this._fieldSurfaceMeta.staticKey === staticKey) {
          const rect = this._computeReprojectRect(this._fieldSurfaceMeta);
          if (rect) return blit(rect[0], rect[1], rect[2], rect[3], true);
        }
        const off = this._buildOverlayOffscreen();
        if (!off) return;
        const { width, height, dpr } = this.viewport;
        const lodTier = this._activeLod ? this._activeLod.tier : 'detail';
        if (!this._interacting && this._fieldSurface && this._fieldSurfaceMeta && this._fieldSurfaceMeta.staticKey === staticKey) {
          if (this._canReuseSettledMeta(this._fieldSurfaceMeta, staticKey, lodTier, dpr, this._overlayTexVersion)) {
            const rect = this._computeReprojectRect(this._fieldSurfaceMeta, 0.01);
            if (rect) {
              return blit(
                this.cam.offsetX - this._fieldSurfaceMeta.offsetX,
                this.cam.offsetY - this._fieldSurfaceMeta.offsetY,
                this._fieldSurfaceMeta.width,
                this._fieldSurfaceMeta.height,
                false,
              );
            }
          } else if (this._stageAllowed) {
            const rect = this._computeReprojectRect(this._fieldSurfaceMeta);
            if (rect) {
              if (this._refineBudget > 0) {
                this._refineBudget -= 1;
              } else {
                this._refineNeeded = true;
                return blit(rect[0], rect[1], rect[2], rect[3], true);
              }
            }
          }
        }
        const pad = this._gesturePadding();
        const fullW = width + pad.left + pad.right;
        const fullH = height + pad.top + pad.bottom;
        // A hover repaint keeps the camera and the field, so the finished surface still fits.
        const key = JSON.stringify([fullW, fullH, pad.left, pad.top, dpr, this.cam.scale, this.cam.offsetX,
          this.cam.offsetY, this._activeLod.tier, this._overlayTexVersion, hm.antipad_mm, staticKey]);
        if (this._fieldSurfaceKey !== key) {
          const mask = isOutlineMask ? null : this._overlayMask(pad);
          const surface = this._fieldSurface || (this._fieldSurface = document.createElement('canvas'));
          const sw = Math.max(1, Math.floor(fullW * dpr));
          const sh = Math.max(1, Math.floor(fullH * dpr));
          if (surface.width !== sw) surface.width = sw;
          if (surface.height !== sh) surface.height = sh;
          const field = surface.getContext('2d');
          field.clearRect(0, 0, surface.width, surface.height);
          this._withPaddedView(pad, () => {
            this._paintField(field, off, mask, isOutlineMask);
            this._fieldSurfaceMeta = this._viewMeta(staticKey);
          });
          this._fieldSurfaceKey = key;
        }
        blit(-pad.left, -pad.top, fullW, fullH);
      },

      // The copper the field may show on. A wide mask also needs its place on the padded surface.
      _overlayMask(pad) {
        if (!this.scene || this.scene.gridOnly) return null;
        if (this._syncOverlayOnly) return { canvas: this.getCopperMask(), rect: null };
        const { canvas, rect } = this._ensureWideMask(pad);
        return { canvas, rect: [rect[0] + pad.left, rect[1] + pad.top, rect[2], rect[3]] };
      },

      _paintField(field, off, mask, isOutlineMask) {
        const ov = this.overlay, hm = ov.hm;
        const [ox, oy] = hm.origin_mm || [0, 0];
        const rw = hm.nx * hm.dx_mm, rh = hm.ny * (hm.dy_mm || hm.dx_mm);
        const [x, bottom] = this.worldToScreen(ox, oy);
        const scale = this.cam.scale;
        const w = rw * scale, h = rh * scale;
        const [extW, extH] = hm.extent_mm || [rw, rh];
        const { dpr } = this.viewport;
        if (isOutlineMask) {
          const outline = this.scene.outline;
          const fieldAlpha = Math.max(0.05, Math.min(1.0, finiteOr(ov.opacity, 0.78)));
          field.save();
          field.scale(dpr, dpr);
          field.beginPath();
          if (outline && Array.isArray(outline.exterior) && outline.exterior.length >= 3) {
            this._tracePolygonRing(field, outline.exterior);
            if (Array.isArray(outline.cutouts)) {
              for (let i = 0; i < outline.cutouts.length; i += 1) {
                this._tracePolygonRing(field, outline.cutouts[i]);
              }
            }
            field.clip('evenodd');
          } else {
            const bbox = this.getBoardBbox();
            const [bx0, by0] = this.worldToScreen(bbox[0], bbox[3]);
            const [bx1, by1] = this.worldToScreen(bbox[2], bbox[1]);
            field.rect(bx0, by0, bx1 - bx0, by1 - by0);
            field.clip();
          }
          field.imageSmoothingEnabled = true;
          field.globalAlpha = fieldAlpha;
          field.drawImage(off, x, bottom - h, w, h);
          if (ov.contours) {
            const contoursPending = Boolean(
              this._overlayPendingKey
              && !getCachedContourSegmentsIfPresent(hm, ov.fieldArr, ov.vmin, ov.vmax)
            );
            if (!contoursPending) {
              field.globalAlpha = 0.88;
              drawContours(field, hm, ov.fieldArr, ov.vmin, ov.vmax, x, bottom, w, h);
            }
          }
          field.restore();

          field.save();
          field.scale(dpr, dpr);
          if (outline && Array.isArray(outline.exterior) && outline.exterior.length >= 3) {
            field.beginPath();
            this._tracePolygonRing(field, outline.exterior);
            field.strokeStyle = SUBSTRATE_STYLE.fr4Edge;
            field.lineWidth = 1.4;
            field.stroke();
            if (Array.isArray(outline.cutouts) && outline.cutouts.length > 0) {
              field.beginPath();
              for (let i = 0; i < outline.cutouts.length; i += 1) {
                this._tracePolygonRing(field, outline.cutouts[i]);
              }
              field.strokeStyle = SUBSTRATE_STYLE.cutoutEdge;
              field.lineWidth = 1.0;
              field.stroke();
            }
          } else {
            const bbox = this.getBoardBbox();
            const [bx0, by0] = this.worldToScreen(bbox[0], bbox[3]);
            const [bx1, by1] = this.worldToScreen(bbox[2], bbox[1]);
            field.strokeStyle = SUBSTRATE_STYLE.fr4Edge;
            field.lineWidth = 1.25;
            field.strokeRect(bx0, by0, bx1 - bx0, by1 - by0);
          }
          field.restore();
          return;
        }
        field.save();
        field.scale(dpr, dpr);
        field.beginPath();
        field.rect(x, bottom - extH * scale, extW * scale, extH * scale);
        field.clip();
        field.imageSmoothingEnabled = true;
        field.drawImage(off, x, bottom - h, w, h);
        if (ov.contours) {
          const contoursPending = Boolean(
            this._overlayPendingKey
            && !getCachedContourSegmentsIfPresent(hm, ov.fieldArr, ov.vmin, ov.vmax)
          );
          if (!contoursPending) {
            drawContours(field, hm, ov.fieldArr, ov.vmin, ov.vmax, x, bottom, w, h);
          }
        }
        if (mask) {
          field.globalCompositeOperation = 'destination-in';
          if (mask.rect) {
            field.imageSmoothingEnabled = Boolean(this._interacting);
            field.drawImage(mask.canvas, mask.rect[0], mask.rect[1], mask.rect[2], mask.rect[3]);
          } else {
            field.setTransform(1, 0, 0, 1, 0, 0);
            field.drawImage(mask.canvas, 0, 0);
          }
        }
        field.restore();
      },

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

    function attachTo(proto) {
      Object.assign(proto, passes);
    }

    // Attach once so every engine inherits the same render passes and method signatures.
    const RenderBase = /** @type {new () => typeof passes} */ (class {});
    attachTo(RenderBase.prototype);

    const api = {
      RenderBase,
      attachTo,
      createSpatialGrid,
      ensureBucketSpatial,
      querySpatialRange,
    };

    if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
      Object.assign(globalThis, { PcbCanvasRender: api });
    }
    if (typeof module !== 'undefined' && module.exports) {
      Object.assign(module, { exports: api });
    }
    return api;
  })();
