  // ===== 2D PCB Canvas Field & Worker Offscreen Compositing Passes =====
  const PcbCanvasRenderField = (() => {
    function _load(file, globalKey) {
      if (typeof loadSibling === 'function') return loadSibling(file, globalKey);
      if (typeof globalThis !== 'undefined' && globalThis[globalKey]) return globalThis[globalKey];
      return null;
    }
    /** @type {typeof PcbCanvasPalette} */
    const _pal = (typeof PcbCanvasPalette !== 'undefined')
      ? PcbCanvasPalette
      : _load('pcb_canvas_palette.js', 'PcbCanvasPalette');
    /** @type {typeof PcbCanvasField} */
    const _fld = (typeof PcbCanvasField !== 'undefined')
      ? PcbCanvasField
      : _load('pcb_canvas_field.js', 'PcbCanvasField');
    /** @type {typeof PcbCanvasFieldWorker | null} */
    const _wrk = (typeof PcbCanvasFieldWorker !== 'undefined')
      ? PcbCanvasFieldWorker
      : _load('pcb_canvas_field_worker.js', 'PcbCanvasFieldWorker');

    /** @type {typeof PcbCanvasSpatial} */
    const _spatial = (typeof PcbCanvasSpatial !== 'undefined')
      ? PcbCanvasSpatial
      : _load('pcb_canvas_spatial.js', 'PcbCanvasSpatial');

    const SUBSTRATE_STYLE = _pal.SUBSTRATE_STYLE;
    const PHYSICS_SCALAR_MODES = _pal.PHYSICS_SCALAR_MODES;
    const samplePhysicsHeatRamp = _pal.samplePhysicsHeatRamp;
    const finiteOr = _pal.finiteOr;
    const ensureBucketSpatial = _spatial.ensureBucketSpatial;
    const querySpatialRange = _spatial.querySpatialRange;
    const computeTextureDimensions = _fld.computeTextureDimensions;
    const buildColorLut = _fld.buildColorLut;
    const fieldTexture = _fld.fieldTexture;
    const contourCacheKey = _fld.contourCacheKey;
    const getCachedContourSegmentsIfPresent = _fld.getCachedContourSegmentsIfPresent;
    const putCachedContourSegments = _fld.putCachedContourSegments;
    const drawContours = _fld.drawContours;

    const passes = {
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

    };

    const api = { passes };
    if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
      Object.assign(globalThis, { PcbCanvasRenderField: api });
    }
    if (typeof module !== 'undefined' && module.exports) {
      Object.assign(module, { exports: api });
    }
    return api;
  })();
