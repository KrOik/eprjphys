  // ===== 2D PCB Canvas Spatial Index, Frustum Culling, Grid & Substrate =====
  const PcbCanvasSpatial = (() => {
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
    const SPATIAL_GRID_COLS = 24;
    const SPATIAL_GRID_ROWS = 24;
    const SPATIAL_MIN_ITEMS = 120;
    const EMPTY_SET = new Set();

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

    /** @satisfies {ThisType<InstanceType<typeof PcbCanvasEngine>>} */    const passes = {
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

    };

    const api = {
      EMPTY_SET,
      createSpatialGrid,
      querySpatialRange,
      getPadCopperBbox,
      ensureBucketSpatial,
      passes,
    };
    if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
      Object.assign(globalThis, { PcbCanvasSpatial: api });
    }
    if (typeof module !== 'undefined' && module.exports) {
      Object.assign(module, { exports: api });
    }
    return api;
  })();
