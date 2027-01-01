  // ===== 2D Vector PCB Canvas Rendering Engine (offline, zero external dependencies) =====
  // Architecture adapted from MIT-licensed 2D PCB canvas renderers (see THIRD_PARTY_NOTICES.md).
  const PcbCanvasEngine = (() => {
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
    /** @type {typeof PcbCanvasRender} */
    const _rnd = (typeof PcbCanvasRender !== 'undefined')
      ? PcbCanvasRender
      : _loadSibling('pcb_canvas_render.js', 'PcbCanvasRender');

    const DEFAULT_BBOX = _pal.DEFAULT_BBOX;
    const MIN_SCALE = _pal.MIN_SCALE;
    const MAX_SCALE = _pal.MAX_SCALE;
    const DRAG_THRESHOLD_PX = _pal.DRAG_THRESHOLD_PX;
    const GESTURE_PADDING = _pal.GESTURE_PADDING;
    const NO_PADDING = _pal.NO_PADDING;
    const MAX_MASK_READBACK_DIM = _pal.MAX_MASK_READBACK_DIM;
    const MAX_MASK_SAMPLE_CACHE = _pal.MAX_MASK_SAMPLE_CACHE;
    const EDA_DEFAULT_RGB = _pal.EDA_DEFAULT_RGB;
    const SUBSTRATE_STYLE = _pal.SUBSTRATE_STYLE;
    const PHYSICS_HEAT_STOPS = _pal.PHYSICS_HEAT_STOPS;
    const SCALAR_PALETTES = _pal.SCALAR_PALETTES;
    const parseAnyRgb = _pal.parseAnyRgb;
    const buildDynamicLayerPalette = _pal.buildDynamicLayerPalette;
    const samplePhysicsHeatRamp = _pal.samplePhysicsHeatRamp;
    const getScalarPalette = _pal.getScalarPalette;
    const listScalarPalettes = _pal.listScalarPalettes;
    const paletteCssGradient = _pal.paletteCssGradient;
    const resolveCanvasBackdrop = _pal.resolveCanvasBackdrop;
    const resolveCanvasGrid = _pal.resolveCanvasGrid;
    const classifyLayerKind = _pal.classifyLayerKind;
    const layerMatches = _pal.layerMatches;
    const normalizeViewOptions = _pal.normalizeViewOptions;
    const finiteOr = _pal.finiteOr;
    const pointInRing = _pal.pointInRing;
    const normalizeHighlights = _pal.normalizeHighlights;

    const sampleScalar = _fld.sampleScalar;
    const levelAt = _fld.levelAt;
    const fieldTexture = _fld.fieldTexture;
    const isoSegments = _fld.isoSegments;
    const drawContours = _fld.drawContours;

    function releaseCanvas(canvas) {
      if (!canvas) return;
      canvas.width = 0;
      canvas.height = 0;
    }

    class Engine extends _rnd.RenderBase {
      constructor(opts) {
        super();
        const o = opts || {};
        this.scene = null;
        this.activeLayer = null;
        this.viewport = { width: finiteOr(o.width, 640), height: finiteOr(o.height, 420) };
        this.cam = {
          scale: 4,
          offsetX: 20,
          offsetY: 20,
          minScale: finiteOr(o.minScale, MIN_SCALE),
          maxScale: finiteOr(o.maxScale, MAX_SCALE),
          isFitted: true,
        };
        this.overlay = {
          hm: null,
          net: '',
          mode: 'drop_mv',
          maskMode: 'copper',
          fieldArr: null,
          vmin: 0,
          vmax: 1,
          unit: 'mV',
          colorRamp: null,
          visible: true,
          opacity: 0.58,
          cacheKey: '',
          offscreen: null,
        };
        this.highlights = normalizeHighlights(null);
        this._lastHighlightSpec = null;
        this.highlightEnabled = {
          modifiedPoints: true,
          components: true,
          copper: true,
          vias: true,
        };
        this.activeTarget = null;
        this.interactionMode = 'select';
        /** @type {{ a: any, b: any, cursor: any }} */
        this.probe = { a: null, b: null, cursor: null };
        /** @type {any[]} */
        this.pins = [];
        this._nextPinSeq = 1;
        this.patchHitboxes = [];
        this.componentHitboxes = [];
        this._recentDragUntil = 0;
        this._pulsePhase = 0;
        this.edaLayerColors = { byName: {}, byId: {} };
        this._layerColorSignature = null;
        this._layerPaletteCache = new Map();
        this._copperLayerOrder = [];
        this._layerBuckets = null;
        this._layerBucketOrder = [];
        this._bucketStamp = null;
        this._searchIndex = null;
        this._searchIndexStamp = null;
        this._compByRef = new Map();
        this.viewOptions = normalizeViewOptions(null);
        this._interacting = false;
        // Hosts that draw their own rulers, or need true-to-scale detail once settled.
        this._showRulers = o.rulers !== false;
        this._fullDetailWhenSettled = Boolean(o.fullDetailWhenSettled);
        this._bboxCache = null;
        /** @type {Map<string, { canvas: HTMLCanvasElement, key: string | null, meta: { staticKey: string, scale: number, offsetX: number, offsetY: number, width: number, height: number, lodTier: string, dpr: number, overlayTexVersion: number } | null }>} */
        this._boardBaseCache = new Map();
        /** @type {Map<string, { canvas: HTMLCanvasElement, key: string | null, meta: { staticKey: string, scale: number, offsetX: number, offsetY: number, width: number, height: number } | null }>} */
        this._boardDetailCache = new Map();
        /** @type {HTMLCanvasElement | null} */
        this._boardDetail = null;
        /** @type {HTMLCanvasElement | null} */
        this._fieldSurface = null;
        /** @type {HTMLCanvasElement | null} */
        this._traceLayerCanvas = null;
        /** @type {HTMLCanvasElement | null} */
        this._motion = null;
        /** @type {ReturnType<typeof fieldTexture> | null} */
        this._texture = null;
        this._texture = null;
        this._boardBase = null;
        this._boardBaseKey = null;
        this._boardBaseMeta = null;
        this._boardDetailMeta = null;
        this._boardDetailKey = null;
        this._fieldSurfaceMeta = null;
        this._fieldSurfaceKey = null;
        this._overlayTexCap = 0;
        this._overlayTexVersion = 0;
        this._fieldWorker = null;
        this._overlayPendingKey = null;
        this._overlayLatestRequestId = 0;
        this._overlayPendingJob = null;
        this._overlayRepaintRaf = 0;
        this._refineRaf = 0;
        this._stageAllowed = false;
        this._refineBudget = 0;
        this._refineNeeded = false;
        this._inStagedRefine = false;
        this._lastCanvasDpr = 0;
        this._lastRenderTarget = null;
        this._lastRenderOpts = null;
        this._syncOverlayOnly = false;
        this._wideMask = null;
        /** @type {HTMLCanvasElement | null} */
        this._hmMaskCanvas = null;
        this._maskKey = null;
        this._maskWidth = NaN;
        this._maskHeight = NaN;
        this._maskDpr = NaN;
        this._maskScale = NaN;
        this._maskOffsetX = NaN;
        this._maskOffsetY = NaN;
        this._maskLayer = null;
        this._maskNet = '';
        this._maskClearanceVal = NaN;
        this._maskLodTier = '';
        this._maskSample = null;
        this._maskSampleCache = new Map();
        /** @type {HTMLCanvasElement | null} */
        this._maskReadbackCanvas = null;
        this._maskPixels = null;
        this._maskPixelsKey = null;
        this._tagWidthCache = null;
        this._tagWidthCacheFont = '';
        /** @type {Set<() => void>} */
        this._interactionUnbinds = new Set();
        this._activeLod = {
          tier: 'overview',
          zoomRatio: 1,
          nativeDpr: 1,
          dpr: 1,
          baseDpr: 1,
          primitiveCount: 0,
          isDense: false,
          isHeavy: false,
          polyMinStepPx: 0.4,
          minHolePx: 0,
          minTraceLenPx: 0,
          padRectThresholdPx: 1.8,
          minPadPx: 0,
          minViaOuterR: 0,
          minViaDrillR: 0.3,
          viaRectThresholdR: 0,
          compGraphicMinPx: 0,
          heatmapCap: 1536,
        };
      }

      setLayerColors(colorMap) {
        const signature = JSON.stringify([colorMap && colorMap.byName, colorMap && colorMap.byId]);
        if (signature === this._layerColorSignature) return this;
        this._layerColorSignature = signature;
        if (colorMap && typeof colorMap === 'object') {
          this.edaLayerColors = {
            byName: Object.assign({}, colorMap.byName || {}),
            byId: Object.assign({}, colorMap.byId || {}),
          };
        } else {
          this.edaLayerColors = { byName: {}, byId: {} };
        }
        this._layerPaletteCache.clear();
        this._cancelStagedRefinement();
        this._clearBoardBaseCache();
        this._clearBoardDetailCache();
        return this;
      }

      _boardBaseCacheLimit() {
        return Math.min(8, Math.max(4, this._copperLayerOrder.length));
      }

      _clearBoardBaseCache() {
        if (this._boardBaseCache) {
          for (const entry of this._boardBaseCache.values()) {
            if (entry && entry.canvas) {
              entry.canvas.width = 0;
              entry.canvas.height = 0;
            }
          }
          this._boardBaseCache.clear();
        }
        this._boardBase = null;
        this._boardBaseKey = null;
        this._boardBaseMeta = null;
      }

      _clearBoardDetailCache() {
        if (this._boardDetailCache) {
          for (const entry of this._boardDetailCache.values()) {
            if (entry && entry.canvas) {
              entry.canvas.width = 0;
              entry.canvas.height = 0;
            }
          }
          this._boardDetailCache.clear();
        }
        releaseCanvas(this._boardDetail);
        this._boardDetail = null;
        this._boardDetailKey = null;
        this._boardDetailMeta = null;
      }

      getLayerSwatchColor(layerName) {
        return this._getLayerPalette(layerName).swatch;
      }

      _getLayerPalette(layerName) {
        const key = String(layerName || '').trim().toLowerCase();
        if (this._layerPaletteCache.has(key)) {
          return this._layerPaletteCache.get(key);
        }
        let rgb = null;
        // 1. Live JLC EDA host color by layer name
        if (this.edaLayerColors && this.edaLayerColors.byName) {
          const direct = this.edaLayerColors.byName[key];
          if (direct) rgb = parseAnyRgb(direct);
        }
        // 2. Scene layer metadata (byId from live EDA, or .epcb2 color field)
        let sceneLayer = null;
        let innerOrdinal = 0;
        if (this.scene && Array.isArray(this.scene.layers)) {
          for (let i = 0; i < this.scene.layers.length; i += 1) {
            const ly = this.scene.layers[i];
            const lname = String(ly.name || '').trim().toLowerCase();
            if (lname === key) {
              sceneLayer = ly;
              break;
            }
            if (classifyLayerKind(ly.name) === 'inner') {
              innerOrdinal += 1;
            }
          }
        }
        if (!rgb && sceneLayer && sceneLayer.layer_id != null && this.edaLayerColors && this.edaLayerColors.byId) {
          const byIdColor = this.edaLayerColors.byId[String(sceneLayer.layer_id)];
          if (byIdColor) rgb = parseAnyRgb(byIdColor);
        }
        if (!rgb && sceneLayer && sceneLayer.color) {
          rgb = parseAnyRgb(sceneLayer.color);
        }
        // 3. Official JLC EDA Pro default palette by role / inner index
        if (!rgb) {
          const kind = classifyLayerKind(layerName);
          if (kind === 'top') {
            rgb = EDA_DEFAULT_RGB.top;
          } else if (kind === 'bottom') {
            rgb = EDA_DEFAULT_RGB.bottom;
          } else {
            rgb = EDA_DEFAULT_RGB.inner[innerOrdinal % EDA_DEFAULT_RGB.inner.length];
          }
        }
        const pal = buildDynamicLayerPalette(rgb);
        this._layerPaletteCache.set(key, pal);
        return pal;
      }

      _resetMaskCacheFields() {
        this._maskKey = null;
        this._maskWidth = NaN;
        this._maskHeight = NaN;
        this._maskDpr = NaN;
        this._maskScale = NaN;
        this._maskOffsetX = NaN;
        this._maskOffsetY = NaN;
        this._maskLayer = null;
        this._maskNet = '';
        this._maskClearanceVal = NaN;
        this._maskLodTier = '';
      }

      _releaseOverlayBuffers() {
        releaseCanvas(this._texture);
        this._texture = null;
        if (this.overlay) {
          releaseCanvas(this.overlay.offscreen);
          this.overlay.offscreen = null;
        }
        releaseCanvas(this._fieldSurface);
        this._fieldSurface = null;
        releaseCanvas(this._hmMaskCanvas);
        this._hmMaskCanvas = null;
        if (this._wideMask) {
          releaseCanvas(this._wideMask.canvas);
          this._wideMask = null;
        }
        releaseCanvas(this._maskReadbackCanvas);
        this._maskReadbackCanvas = null;
        if (this._motion) {
          if (this._motion.isConnected && typeof this._motion.remove === 'function') {
            this._motion.remove();
          }
          releaseCanvas(this._motion);
          this._motion = null;
        }
        if (this._maskSampleCache) this._maskSampleCache.clear();
        this._resetMaskCacheFields();
        this._maskSample = null;
        this._maskPixels = null;
        this._maskPixelsKey = null;
        this._fieldSurfaceKey = null;
        this._fieldSurfaceMeta = null;
        this._overlayTexCap = 0;
      }

      releaseBuffers() {
        this._cancelStagedRefinement();
        this._releaseOverlayBuffers();
        this._clearBoardBaseCache();
        this._clearBoardDetailCache();
        releaseCanvas(this._traceLayerCanvas);
        this._traceLayerCanvas = null;
        return this;
      }

      destroy() {
        this._cancelStagedRefinement();
        this._disposeFieldWorker();
        this._lastRenderTarget = null;
        this._lastRenderOpts = null;
        this.releaseBuffers();
        if (this._interactionUnbinds && this._interactionUnbinds.size > 0) {
          for (const unbind of Array.from(this._interactionUnbinds)) {
            unbind();
          }
          this._interactionUnbinds.clear();
        }
        this.scene = null;
        this._copperLayerOrder = [];
        if (this._layerPaletteCache) this._layerPaletteCache.clear();
        this._layerBuckets = null;
        this._layerBucketOrder = [];
        this._bucketStamp = null;
        if (this._compByRef) this._compByRef.clear();
        this.patchHitboxes = [];
        this.componentHitboxes = [];
        this._bboxCache = null;
        this._visualBboxScene = null;
        this._visualBbox = null;
        if (this.overlay) {
          this.overlay.hm = null;
          this.overlay.net = '';
          this.overlay.maskMode = 'copper';
          this.overlay.fieldArr = null;
          this.overlay.colorRamp = null;
          this.overlay.cacheKey = '';
          this.overlay.offscreen = null;
        }
        return this;
      }

      setScene(scene, opts) {
        this._cancelStagedRefinement();
        const nextScene = scene && typeof scene === 'object' ? scene : null;
        const o = opts || {};
        const sceneChanged = nextScene !== this.scene;
        if (!nextScene || sceneChanged) {
          this.releaseBuffers();
          if (!nextScene || o.preserveProbe !== true) {
            this.clearProbe();
            this.interactionMode = 'select';
          }
        } else {
          this._resetMaskCacheFields();
          this._maskSample = null;
          this._maskPixels = null;
          this._maskPixelsKey = null;
          if (this._maskSampleCache) this._maskSampleCache.clear();
          this.overlay.offscreen = null;
          this._overlayTexCap = 0;
          this._boardBaseKey = null;
          this._boardBaseMeta = null;
          this._fieldSurfaceMeta = null;
          this._fieldSurfaceKey = null;
          this._wideMask = null;
        }
        this.scene = nextScene;
        this._copperLayerOrder = (this.scene && Array.isArray(this.scene.layers))
          ? this.scene.layers.map((layer) => layer && layer.name).filter(Boolean)
          : [];
        this._layerPaletteCache.clear();
        this._clearBoardBaseCache();
        this._clearBoardDetailCache();
        this._fieldSurfaceMeta = null;
        this._fieldSurfaceKey = null;
        this._wideMask = null;
        this._bboxCache = null;
        this._visualBboxScene = null;
        this._visualBbox = null;
        this._searchIndex = null;
        this._searchIndexStamp = null;
        this._buildLayerBuckets();
        if (this.scene && !this.activeLayer && this._copperLayerOrder.length > 0) {
          this.activeLayer = this._copperLayerOrder[0] || null;
        }
        if (o.fit !== false) {
          this.cam.isFitted = true;
          this.fitToBoard(this.viewport.width, this.viewport.height);
        }
        return this;
      }

      getScene() {
        return this.scene;
      }

      _effectiveLayer() {
        return this.activeLayer || (this._copperLayerOrder.length > 0 ? this._copperLayerOrder[0] : null);
      }

      _matchLayer(itemLayer, activeLayerOverride) {
        if (!itemLayer) return true;
        const eff = activeLayerOverride !== undefined && activeLayerOverride !== null && activeLayerOverride !== ''
          ? activeLayerOverride
          : this._effectiveLayer();
        return layerMatches(itemLayer, eff, this._copperLayerOrder[0] || null);
      }

      setViewOptions(opts) {
        const next = normalizeViewOptions(opts);
        if (!this.viewOptions || this.viewOptions._key !== next._key) {
          this._cancelStagedRefinement();
          this.viewOptions = next;
          this._clearBoardBaseCache();
          this._clearBoardDetailCache();
        }
        return this;
      }

      getViewOptions() {
        const vo = this.viewOptions || normalizeViewOptions(null);
        return {
          profile: vo.profile,
          focusNet: vo.focusNet,
          showReferenceTraces: vo.showReferenceTraces,
          showComponentOutlines: vo.showComponentOutlines,
          focusComponentRefs: vo.focusComponentRefs ? vo.focusComponentRefs.slice() : null,
          suppressBaseVias: vo.suppressBaseVias,
          hideCopper: Boolean(vo.hideCopper),
          suppressRefText: Boolean(vo.suppressRefText),
          rightInsetPx: finiteOr(vo.rightInsetPx, 0),
        };
      }

      _matchesFocusNet(itemNet) {
        const vo = this.viewOptions;
        const targetUpper = (vo && vo.focusNetUpper) || 'GND';
        if (!itemNet) return false;
        if (vo && vo.focusNet && itemNet === vo.focusNet) return true;
        return String(itemNet).trim().toUpperCase() === targetUpper;
      }

      _isFocusComponentRef(ref) {
        if (!ref) return false;
        const vo = this.viewOptions;
        if (!vo || !vo.focusRefSet) return false;
        if (vo.focusRefSet.has(ref)) return true;
        return Boolean(vo.focusRefUpperSet && vo.focusRefUpperSet.has(String(ref).trim().toUpperCase()));
      }

      _captureBucketStamp(sc) {
        if (!sc || typeof sc !== 'object') return null;
        return {
          layers: sc.layers,
          layersLen: Array.isArray(sc.layers) ? sc.layers.length : -1,
          pours: sc.pours,
          poursLen: Array.isArray(sc.pours) ? sc.pours.length : -1,
          traces: sc.traces,
          tracesLen: Array.isArray(sc.traces) ? sc.traces.length : -1,
          pads: sc.pads,
          padsLen: Array.isArray(sc.pads) ? sc.pads.length : -1,
          vias: sc.vias,
          viasLen: Array.isArray(sc.vias) ? sc.vias.length : -1,
          components: sc.components,
          componentsLen: Array.isArray(sc.components) ? sc.components.length : -1,
        };
      }

      _isBucketStampValid() {
        const sc = this.scene;
        const st = this._bucketStamp;
        if (!sc || !st || !this._layerBuckets) return false;
        return (
          st.layers === sc.layers
          && st.layersLen === (Array.isArray(sc.layers) ? sc.layers.length : -1)
          && st.pours === sc.pours
          && st.poursLen === (Array.isArray(sc.pours) ? sc.pours.length : -1)
          && st.traces === sc.traces
          && st.tracesLen === (Array.isArray(sc.traces) ? sc.traces.length : -1)
          && st.pads === sc.pads
          && st.padsLen === (Array.isArray(sc.pads) ? sc.pads.length : -1)
          && st.vias === sc.vias
          && st.viasLen === (Array.isArray(sc.vias) ? sc.vias.length : -1)
          && st.components === sc.components
          && st.componentsLen === (Array.isArray(sc.components) ? sc.components.length : -1)
        );
      }

      _buildLayerBuckets() {
        this._layerBuckets = null;
        this._layerBucketOrder = [];
        this._bucketStamp = null;
        this._compByRef.clear();
        const sc = this.scene;
        if (!sc || sc.gridOnly) return;

        if (Array.isArray(sc.components)) {
          for (let i = 0; i < sc.components.length; i += 1) {
            const c = sc.components[i];
            if (c && c.ref) this._compByRef.set(c.ref, c);
          }
        }

        const layerNames = this._copperLayerOrder;
        if (!layerNames || layerNames.length === 0) return;

        const buckets = layerNames.map((name) => ({
          name,
          key: String(name).trim().toLowerCase(),
          pours: [],
          traces: [],
          pads: [],
          drillPads: [],
          vias: [],
          components: [],
          activeComponents: [],
          poursByNet: new Map(),
          tracesByNet: new Map(),
          padsByNet: new Map(),
          padsByRef: new Map(),
          viasByNet: new Map(),
          _spatial: null,
        }));
        const pushBucketMap = (map, mapKey, item) => {
          if (!mapKey) return;
          let arr = map.get(mapKey);
          if (!arr) {
            arr = [];
            map.set(mapKey, arr);
          }
          arr.push(item);
        };
        const byKey = new Map();
        for (let i = 0; i < buckets.length; i += 1) {
          if (!byKey.has(buckets[i].key)) byKey.set(buckets[i].key, buckets[i]);
        }

        const itemLayerCache = new Map();
        const resolveIndicesForLayer = (rawLayer) => {
          const cacheKey = rawLayer == null ? '\0' : String(rawLayer);
          let hit = itemLayerCache.get(cacheKey);
          if (hit !== undefined) return hit;
          hit = [];
          for (let li = 0; li < layerNames.length; li += 1) {
            if (layerMatches(rawLayer, layerNames[li])) hit.push(li);
          }
          itemLayerCache.set(cacheKey, hit);
          return hit;
        };

        const pours = Array.isArray(sc.pours) ? sc.pours : [];
        for (let i = 0; i < pours.length; i += 1) {
          const p = pours[i];
          if (!p) continue;
          const idxs = resolveIndicesForLayer(p.layer);
          for (let k = 0; k < idxs.length; k += 1) {
            const b = buckets[idxs[k]];
            b.pours.push(p);
            pushBucketMap(b.poursByNet, p.net, p);
          }
        }

        const traces = Array.isArray(sc.traces) ? sc.traces : [];
        for (let i = 0; i < traces.length; i += 1) {
          const tr = traces[i];
          if (!tr) continue;
          const idxs = resolveIndicesForLayer(tr.layer);
          for (let k = 0; k < idxs.length; k += 1) {
            const b = buckets[idxs[k]];
            b.traces.push(tr);
            pushBucketMap(b.tracesByNet, tr.net, tr);
          }
        }

        const pads = Array.isArray(sc.pads) ? sc.pads : [];
        for (let i = 0; i < pads.length; i += 1) {
          const pad = pads[i];
          if (!pad) continue;
          const hasDrill = pad.drill > 0 || Boolean(pad.drill_outline && pad.drill_outline.length >= 3);
          const idxs = resolveIndicesForLayer(pad.layer);
          for (let k = 0; k < idxs.length; k += 1) {
            const b = buckets[idxs[k]];
            b.pads.push(pad);
            pushBucketMap(b.padsByNet, pad.net, pad);
            pushBucketMap(b.padsByRef, pad.ref, pad);
            if (hasDrill) b.drillPads.push(pad);
          }
        }

        const viaSpanCache = new Map();
        const resolveViaIndices = (v) => {
          if (!v.start_layer || !v.end_layer) {
            let all = viaSpanCache.get('\0');
            if (!all) {
              all = buckets.map((_, idx) => idx);
              viaSpanCache.set('\0', all);
            }
            return all;
          }
          const skey = String(v.start_layer) + '\0' + String(v.end_layer);
          let hit = viaSpanCache.get(skey);
          if (hit !== undefined) return hit;
          hit = [];
          for (let li = 0; li < layerNames.length; li += 1) {
            if (this._viaOnLayer(v, layerNames[li])) hit.push(li);
          }
          viaSpanCache.set(skey, hit);
          return hit;
        };

        const vias = Array.isArray(sc.vias) ? sc.vias : [];
        for (let i = 0; i < vias.length; i += 1) {
          const v = vias[i];
          if (!v) continue;
          const idxs = resolveViaIndices(v);
          for (let k = 0; k < idxs.length; k += 1) {
            const b = buckets[idxs[k]];
            b.vias.push(v);
            pushBucketMap(b.viasByNet, v.net, v);
          }
        }

        const comps = Array.isArray(sc.components) ? sc.components : [];
        for (let i = 0; i < comps.length; i += 1) {
          const c = comps[i];
          if (!c) continue;
          const activeIdxs = resolveIndicesForLayer(c.layer);
          for (let k = 0; k < activeIdxs.length; k += 1) {
            buckets[activeIdxs[k]].activeComponents.push(c);
          }
          if (Array.isArray(c.graphics) && c.graphics.length > 0) {
            const seen = new Set(activeIdxs);
            for (let k = 0; k < activeIdxs.length; k += 1) {
              buckets[activeIdxs[k]].components.push(c);
            }
            for (let gIdx = 0; gIdx < c.graphics.length; gIdx += 1) {
              const g = c.graphics[gIdx];
              if (!g) continue;
              const gIdxs = resolveIndicesForLayer(g.layer);
              for (let k = 0; k < gIdxs.length; k += 1) {
                const bIdx = gIdxs[k];
                if (!seen.has(bIdx)) {
                  seen.add(bIdx);
                  buckets[bIdx].components.push(c);
                }
              }
            }
          } else {
            for (let k = 0; k < activeIdxs.length; k += 1) {
              buckets[activeIdxs[k]].components.push(c);
            }
          }
        }

        this._layerBuckets = byKey;
        this._layerBucketOrder = buckets;
        this._bucketStamp = this._captureBucketStamp(sc);
        this._searchIndex = null;
        this._searchIndexStamp = null;
      }

      _buildSearchIndex() {
        const sc = this.scene;
        if (!sc || sc.gridOnly) {
          this._searchIndex = [];
          this._searchIndexStamp = null;
          return this._searchIndex;
        }
        if (this._copperLayerOrder.length > 0 && !this._isBucketStampValid()) {
          this._buildLayerBuckets();
        }
        const stamp = this._captureBucketStamp(sc);
        const cachedStamp = this._searchIndexStamp;
        if (
          Array.isArray(this._searchIndex)
          && cachedStamp
          && cachedStamp.scene === stamp.scene
          && cachedStamp.layersLen === stamp.layersLen
          && cachedStamp.poursLen === stamp.poursLen
          && cachedStamp.tracesLen === stamp.tracesLen
          && cachedStamp.padsLen === stamp.padsLen
          && cachedStamp.viasLen === stamp.viasLen
          && cachedStamp.compsLen === stamp.compsLen
        ) {
          return this._searchIndex;
        }

        const [bMinX, bMinY, bMaxX, bMaxY] = this.getBoardBbox();
        const boardSpan = Math.max(10, Math.max(bMaxX - bMinX, bMaxY - bMinY));
        const maxFrameSpan = boardSpan * 1.15;

        const compMap = new Map();
        const netMap = new Map();

        const ensureEntry = (map, kind, name) => {
          const key = String(name || '').trim();
          if (!key) return null;
          let entry = map.get(key);
          if (!entry) {
            entry = {
              kind,
              name: key,
              nameLower: key.toLowerCase(),
              minX: Infinity,
              minY: Infinity,
              maxX: -Infinity,
              maxY: -Infinity,
              layers: new Set(),
              padSet: new Set(),
              padCount: 0,
            };
            map.set(key, entry);
          }
          return entry;
        };

        const expandPoint = (entry, x, y, hw, hh) => {
          if (!entry || !Number.isFinite(x) || !Number.isFinite(y)) return;
          const dx = Number.isFinite(hw) && hw > 0 ? hw : 0;
          const dy = Number.isFinite(hh) && hh > 0 ? hh : 0;
          if (x - dx < entry.minX) entry.minX = x - dx;
          if (x + dx > entry.maxX) entry.maxX = x + dx;
          if (y - dy < entry.minY) entry.minY = y - dy;
          if (y + dy > entry.maxY) entry.maxY = y + dy;
        };

        const expandPad = (entry, pad, layerName) => {
          if (!entry || !pad) return;
          if (layerName) entry.layers.add(layerName);
          else if (pad.layer) entry.layers.add(String(pad.layer).trim());
          if (!entry.padSet.has(pad)) {
            entry.padSet.add(pad);
            entry.padCount += 1;
          }
          if (Array.isArray(pad.outline) && pad.outline.length >= 3) {
            for (let i = 0; i < pad.outline.length; i += 1) {
              const pt = pad.outline[i];
              if (pt) expandPoint(entry, Number(pt[0]), Number(pt[1]), 0, 0);
            }
          } else if (Number.isFinite(Number(pad.x)) && Number.isFinite(Number(pad.y))) {
            const w = Number.isFinite(Number(pad.w)) ? Math.abs(Number(pad.w)) * 0.5 : (Number.isFinite(Number(pad.r)) ? Math.abs(Number(pad.r)) : 0.2);
            const h = Number.isFinite(Number(pad.h)) ? Math.abs(Number(pad.h)) * 0.5 : w;
            expandPoint(entry, Number(pad.x), Number(pad.y), w, h);
          }
        };

        const comps = Array.isArray(sc.components) ? sc.components : [];
        for (let i = 0; i < comps.length; i += 1) {
          const c = comps[i];
          if (!c) continue;
          const ref = String(c.ref || c.refdes || '').trim();
          if (!ref) continue;
          const entry = ensureEntry(compMap, 'component', ref);
          if (!entry) continue;
          if (c.layer) entry.layers.add(String(c.layer).trim());
          if (Number.isFinite(Number(c.x)) && Number.isFinite(Number(c.y))) {
            const w = Number.isFinite(Number(c.w)) ? Math.abs(Number(c.w)) : 0;
            const h = Number.isFinite(Number(c.h)) ? Math.abs(Number(c.h)) : 0;
            const rad = c.angle ? (-Number(c.angle) * Math.PI) / 180 : 0;
            const cosA = Math.abs(Math.cos(rad));
            const sinA = Math.abs(Math.sin(rad));
            const hw = (w * cosA + h * sinA) * 0.5;
            const hh = (w * sinA + h * cosA) * 0.5;
            expandPoint(entry, Number(c.x), Number(c.y), hw, hh);
          }
          if (Array.isArray(c.graphics)) {
            for (let g = 0; g < c.graphics.length; g += 1) {
              const paths = c.graphics[g] && c.graphics[g].paths;
              if (!Array.isArray(paths)) continue;
              for (let p = 0; p < paths.length; p += 1) {
                const ring = paths[p];
                if (!Array.isArray(ring)) continue;
                for (let k = 0; k < ring.length; k += 1) {
                  const pt = ring[k];
                  if (pt) expandPoint(entry, Number(pt[0]), Number(pt[1]), 0, 0);
                }
              }
            }
          }
        }

        const buckets = Array.isArray(this._layerBucketOrder) ? this._layerBucketOrder : [];
        if (buckets.length > 0) {
          for (let bi = 0; bi < buckets.length; bi += 1) {
            const b = buckets[bi];
            if (!b) continue;
            if (b.padsByRef) {
              b.padsByRef.forEach((padList, ref) => {
                const entry = ensureEntry(compMap, 'component', ref);
                if (!entry || !Array.isArray(padList)) return;
                for (let i = 0; i < padList.length; i += 1) {
                  expandPad(entry, padList[i], b.name);
                }
              });
            }
            if (b.padsByNet) {
              b.padsByNet.forEach((padList, net) => {
                const entry = ensureEntry(netMap, 'net', net);
                if (!entry || !Array.isArray(padList)) return;
                for (let i = 0; i < padList.length; i += 1) {
                  expandPad(entry, padList[i], b.name);
                }
              });
            }
            if (b.viasByNet) {
              b.viasByNet.forEach((viaList, net) => {
                const entry = ensureEntry(netMap, 'net', net);
                if (!entry || !Array.isArray(viaList)) return;
                entry.layers.add(b.name);
                for (let i = 0; i < viaList.length; i += 1) {
                  const v = viaList[i];
                  if (!v) continue;
                  const r = Number.isFinite(Number(v.r)) ? Math.abs(Number(v.r)) : 0.25;
                  expandPoint(entry, Number(v.x), Number(v.y), r, r);
                }
              });
            }
            if (b.tracesByNet) {
              b.tracesByNet.forEach((traceList, net) => {
                const entry = ensureEntry(netMap, 'net', net);
                if (!entry || !Array.isArray(traceList)) return;
                entry.layers.add(b.name);
                for (let i = 0; i < traceList.length; i += 1) {
                  const tr = traceList[i];
                  if (!tr) continue;
                  const hw = Number.isFinite(Number(tr.w)) ? Math.abs(Number(tr.w)) * 0.5 : 0.1;
                  if (Array.isArray(tr.pts) && tr.pts.length > 0) {
                    for (let p = 0; p < tr.pts.length; p += 1) {
                      const pt = tr.pts[p];
                      if (pt) expandPoint(entry, Number(pt[0]), Number(pt[1]), hw, hw);
                    }
                  } else if (Number.isFinite(Number(tr.x1)) && Number.isFinite(Number(tr.y1))) {
                    expandPoint(entry, Number(tr.x1), Number(tr.y1), hw, hw);
                    if (Number.isFinite(Number(tr.x2)) && Number.isFinite(Number(tr.y2))) {
                      expandPoint(entry, Number(tr.x2), Number(tr.y2), hw, hw);
                    }
                  }
                }
              });
            }
            if (b.poursByNet) {
              b.poursByNet.forEach((pourList, net) => {
                const entry = ensureEntry(netMap, 'net', net);
                if (!entry || !Array.isArray(pourList)) return;
                entry.layers.add(b.name);
                for (let i = 0; i < pourList.length; i += 1) {
                  const p = pourList[i];
                  if (!p) continue;
                  if (Array.isArray(p.bbox) && p.bbox.length === 4) {
                    expandPoint(entry, Number(p.bbox[0]), Number(p.bbox[1]), 0, 0);
                    expandPoint(entry, Number(p.bbox[2]), Number(p.bbox[3]), 0, 0);
                  } else if (Array.isArray(p.exterior)) {
                    for (let k = 0; k < p.exterior.length; k += 1) {
                      const pt = p.exterior[k];
                      if (pt) expandPoint(entry, Number(pt[0]), Number(pt[1]), 0, 0);
                    }
                  }
                }
              });
            }
          }
        } else {
          const pads = Array.isArray(sc.pads) ? sc.pads : [];
          for (let i = 0; i < pads.length; i += 1) {
            const pad = pads[i];
            if (!pad) continue;
            if (pad.ref) expandPad(ensureEntry(compMap, 'component', pad.ref), pad, pad.layer || '');
            if (pad.net) expandPad(ensureEntry(netMap, 'net', pad.net), pad, pad.layer || '');
          }
        }

        const layerOrderIndex = new Map();
        for (let i = 0; i < this._copperLayerOrder.length; i += 1) {
          layerOrderIndex.set(String(this._copperLayerOrder[i]).trim().toLowerCase(), i);
        }
        const finalize = (entry) => {
          if (!Number.isFinite(entry.minX) || !Number.isFinite(entry.maxX) || !Number.isFinite(entry.minY) || !Number.isFinite(entry.maxY)) {
            return null;
          }
          const w = Math.max(0, entry.maxX - entry.minX);
          const h = Math.max(0, entry.maxY - entry.minY);
          const rawSpan = Math.max(w, h);
          const minSpan = entry.kind === 'component' ? 6 : 8;
          const mult = entry.kind === 'component' ? 2.2 : 1.45;
          const spanMm = Math.max(minSpan, Math.min(maxFrameSpan, rawSpan * mult));
          const layers = Array.from(entry.layers).filter(Boolean).sort((a, b) => {
            const ia = layerOrderIndex.has(a.toLowerCase()) ? layerOrderIndex.get(a.toLowerCase()) : 999;
            const ib = layerOrderIndex.has(b.toLowerCase()) ? layerOrderIndex.get(b.toLowerCase()) : 999;
            return ia !== ib ? ia - ib : a.localeCompare(b);
          });
          return {
            kind: entry.kind,
            name: entry.name,
            nameLower: entry.nameLower,
            layers,
            padCount: entry.padCount,
            xMm: (entry.minX + entry.maxX) * 0.5,
            yMm: (entry.minY + entry.maxY) * 0.5,
            spanMm,
            bbox: [entry.minX, entry.minY, entry.maxX, entry.maxY],
          };
        };

        const out = [];
        compMap.forEach((e) => {
          const item = finalize(e);
          if (item) out.push(item);
        });
        netMap.forEach((e) => {
          const item = finalize(e);
          if (item) out.push(item);
        });
        out.sort((a, b) => {
          if (a.kind !== b.kind) return a.kind === 'component' ? -1 : 1;
          return a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' });
        });

        this._searchIndex = out;
        this._searchIndexStamp = stamp;
        return out;
      }

      searchTargets(query, opts) {
        const index = this._buildSearchIndex();
        if (!index || index.length === 0) return [];
        const o = opts && typeof opts === 'object' ? opts : {};
        const limit = Number.isFinite(Number(o.limit)) && Number(o.limit) > 0 ? Math.floor(Number(o.limit)) : 12;
        const q = String(query == null ? '' : query).trim().toLowerCase();
        if (!q) {
          return index.slice(0, limit).map((item) => ({
            kind: item.kind,
            name: item.name,
            layers: item.layers.slice(),
            padCount: item.padCount,
            xMm: item.xMm,
            yMm: item.yMm,
            spanMm: item.spanMm,
            bbox: item.bbox.slice(),
          }));
        }
        const scored = [];
        for (let i = 0; i < index.length; i += 1) {
          const item = index[i];
          const nl = item.nameLower;
          const pos = nl.indexOf(q);
          if (pos < 0) continue;
          let rank = 3;
          if (nl === q) {
            rank = 0;
          } else if (pos === 0) {
            rank = 1;
          } else {
            const prevCh = nl.charAt(pos - 1);
            if (prevCh === '_' || prevCh === '-' || prevCh === '/' || prevCh === '.' || prevCh === ' ') {
              rank = 2;
            }
          }
          scored.push({ item, rank, pos });
        }
        scored.sort((a, b) => {
          if (a.rank !== b.rank) return a.rank - b.rank;
          if (a.item.kind !== b.item.kind) return a.item.kind === 'component' ? -1 : 1;
          if (a.pos !== b.pos) return a.pos - b.pos;
          if (a.item.name.length !== b.item.name.length) return a.item.name.length - b.item.name.length;
          return a.item.name.localeCompare(b.item.name, undefined, { numeric: true, sensitivity: 'base' });
        });
        return scored.slice(0, limit).map(({ item }) => ({
          kind: item.kind,
          name: item.name,
          layers: item.layers.slice(),
          padCount: item.padCount,
          xMm: item.xMm,
          yMm: item.yMm,
          spanMm: item.spanMm,
          bbox: item.bbox.slice(),
        }));
      }

      _getLayerBucket(targetLayer) {
        const sc = this.scene;
        if (!sc || sc.gridOnly) return null;
        if (this._copperLayerOrder.length !== (Array.isArray(sc.layers) ? sc.layers.length : 0)) {
          this._copperLayerOrder = Array.isArray(sc.layers)
            ? sc.layers.map((layer) => layer && layer.name).filter(Boolean)
            : [];
        }
        if (this._copperLayerOrder.length > 0 && !this._isBucketStampValid()) {
          this._buildLayerBuckets();
        }
        const eff = targetLayer || this._effectiveLayer();
        if (this._layerBuckets && eff) {
          const norm = String(eff).trim().toLowerCase();
          const direct = this._layerBuckets.get(norm);
          if (direct) return direct;
          for (let i = 0; i < this._layerBucketOrder.length; i += 1) {
            const b = this._layerBucketOrder[i];
            if (layerMatches(b.name, eff)) return b;
          }
          return {
            name: eff,
            key: norm,
            pours: [],
            traces: [],
            pads: [],
            drillPads: [],
            vias: [],
            components: [],
            activeComponents: [],
            poursByNet: new Map(),
            tracesByNet: new Map(),
            padsByNet: new Map(),
            padsByRef: new Map(),
            viasByNet: new Map(),
            _spatial: null,
          };
        }
        return null;
      }

      getActiveLayerVias() {
        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        if (bucket) return bucket.vias;
        const vias = this.scene && Array.isArray(this.scene.vias) ? this.scene.vias : [];
        return vias.filter((v) => v && this._viaOnLayer(v, effLayer));
      }

      setActiveLayer(layerName) {
        const nextLayer = layerName || null;
        const prevEff = this._effectiveLayer();
        this.activeLayer = nextLayer;
        const nextEff = this._effectiveLayer();
        const changed = prevEff !== null && nextEff !== null && prevEff !== nextEff;
        if (prevEff !== nextEff) {
          this._cancelStagedRefinement();
        }
        if (changed && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
          EpTelemetry.recordCanvasInteraction('pcb_2d', 'layer');
        }
        return this;
      }

      _viaOnLayer(via, targetLayer) {
        const effLayer = targetLayer !== undefined ? targetLayer : this._effectiveLayer();
        if (!effLayer || !via.start_layer || !via.end_layer) return true;
        const layers = this._copperLayerOrder;
        const start = layers.indexOf(via.start_layer);
        const end = layers.indexOf(via.end_layer);
        const active = layers.findIndex((layer) => layerMatches(layer, effLayer));
        if (start < 0 || end < 0 || active < 0) {
          return layerMatches(via.start_layer, effLayer)
            || layerMatches(via.end_layer, effLayer);
        }
        return active >= Math.min(start, end) && active <= Math.max(start, end);
      }

      _viaOnActiveLayer(via) {
        return this._viaOnLayer(via, this._effectiveLayer());
      }

      setHeatmapOverlay(overlayOpts) {
        this._cancelStagedRefinement();
        if (!overlayOpts || !overlayOpts.hm) {
          this._disposeFieldWorker();
          this._releaseOverlayBuffers();
          this.overlay.hm = null;
          this.overlay.net = '';
          this.overlay.maskMode = 'copper';
          this.overlay.fieldArr = null;
          this.overlay.cacheKey = '';
          this.overlay.offscreen = null;
          return this;
        }
        const hm = overlayOpts.hm;
        const mode = overlayOpts.mode || 'drop_mv';
        const maskMode = overlayOpts.maskMode === 'outline' ? 'outline' : 'copper';
        const fieldArr = (Array.isArray(overlayOpts.fieldArr) || ArrayBuffer.isView(overlayOpts.fieldArr)) ? overlayOpts.fieldArr : null;
        const vmin = finiteOr(overlayOpts.vmin, 0);
        const vmax = finiteOr(overlayOpts.vmax, 1);
        const unit = overlayOpts.unit || '';
        const key = [
          hm.layer || '',
          mode,
          hm.nx || 0,
          hm.ny || 0,
          vmin, vmax, !!hm.logScale,
          fieldArr ? fieldArr.length : 0,
          maskMode,
        ].join('|');
        if (key !== this.overlay.cacheKey || hm !== this.overlay.hm || fieldArr !== this.overlay.fieldArr
            || overlayOpts.colorRamp !== this.overlay.colorRamp) {
          if (this._fieldWorker) this._fieldWorker.cancel();
          this._overlayPendingKey = null;
          this._overlayPendingJob = null;
          this._overlayLatestRequestId += 1;
          this.overlay.offscreen = null;
          this._overlayTexCap = 0;
          this.overlay.cacheKey = key;
        }
        this.overlay.hm = hm;
        this.overlay.net = overlayOpts.net || '';
        this.overlay.mode = mode;
        this.overlay.maskMode = maskMode;
        this.overlay.fieldArr = fieldArr;
        this.overlay.contours = Boolean(overlayOpts.contours);
        this.overlay.vmin = vmin;
        this.overlay.vmax = vmax;
        this.overlay.unit = unit;
        this.overlay.colorRamp = typeof overlayOpts.colorRamp === 'function' ? overlayOpts.colorRamp : null;
        if (overlayOpts.visible !== undefined) {
          this.overlay.visible = Boolean(overlayOpts.visible);
        }
        if (overlayOpts.opacity !== undefined) {
          this.overlay.opacity = Math.max(0.05, Math.min(1.0, finiteOr(overlayOpts.opacity, 0.58)));
        }
        return this;
      }

      setOverlayVisible(visible) {
        const next = Boolean(visible);
        const changed = this.overlay.visible !== next;
        if (changed) this._cancelStagedRefinement();
        this.overlay.visible = next;
        if (changed && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
          EpTelemetry.recordCanvasInteraction('pcb_2d', 'layer');
        }
        return this;
      }

      setOverlayOpacity(opacity) {
        this._cancelStagedRefinement();
        this.overlay.opacity = Math.max(0.05, Math.min(1.0, finiteOr(opacity, 0.58)));
        return this;
      }

      dispose() {
        this._cancelStagedRefinement();
        this._disposeFieldWorker();
        this._lastRenderTarget = null;
        this._lastRenderOpts = null;
        return this;
      }

      setHighlights(spec) {
        if (spec && spec === this._lastHighlightSpec && Object.isFrozen(spec) && this.highlights) {
          return this;
        }
        this._lastHighlightSpec = (spec && typeof spec === 'object' && Object.isFrozen(spec)) ? spec : null;
        this.highlights = normalizeHighlights(spec);
        return this;
      }

      getHighlights() {
        return {
          modifiedPoints: this.highlights.modifiedPoints.slice(),
          components: this.highlights.components.slice(),
          copperNets: this.highlights.copperNets.slice(),
          copperSegments: this.highlights.copperSegments.slice(),
          vias: this.highlights.vias.slice(),
        };
      }

      clearHighlights() {
        this._lastHighlightSpec = null;
        this.highlights = normalizeHighlights(null);
        this.activeTarget = null;
        return this;
      }

      setHighlightEnabled(category, enabled) {
        const next = Boolean(enabled);
        let changed = false;
        if (category === 'copperNets' || category === 'copperSegments') {
          changed = this.highlightEnabled.copper !== next;
          this.highlightEnabled.copper = next;
        } else if (Object.prototype.hasOwnProperty.call(this.highlightEnabled, category)) {
          changed = this.highlightEnabled[category] !== next;
          this.highlightEnabled[category] = next;
        }
        if (changed && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
          EpTelemetry.recordCanvasInteraction('pcb_2d', 'highlight');
        }
        return this;
      }

      getHighlightEnabled() {
        return Object.assign({}, this.highlightEnabled);
      }

      setActiveTarget(target) {
        this.activeTarget = target && typeof target === 'object' ? target : null;
        return this;
      }

      getBoardBbox() {
        const src = this.scene && this.scene.bbox_mm;
        if (Array.isArray(src) && src.length === 4) {
          const hit = this._bboxCache;
          if (hit && hit.x0 === src[0] && hit.y0 === src[1] && hit.x1 === src[2] && hit.y1 === src[3]) {
            return hit.box;
          }
          const box = src.map(Number);
          if (box.every(Number.isFinite) && box[2] > box[0] && box[3] > box[1]) {
            this._bboxCache = { x0: src[0], y0: src[1], x1: src[2], y1: src[3], box };
            return box;
          }
        }
        const hm = this.overlay && this.overlay.hm;
        if (hm && hm.nx && hm.ny) {
          const ox = Array.isArray(hm.origin_mm) ? finiteOr(hm.origin_mm[0], 0) : 0;
          const oy = Array.isArray(hm.origin_mm) ? finiteOr(hm.origin_mm[1], 0) : 0;
          const w = Array.isArray(hm.extent_mm) && finiteOr(hm.extent_mm[0], 0) > 0
            ? Number(hm.extent_mm[0])
            : hm.nx * finiteOr(hm.dx_mm, 0.5);
          const h = Array.isArray(hm.extent_mm) && finiteOr(hm.extent_mm[1], 0) > 0
            ? Number(hm.extent_mm[1])
            : hm.ny * finiteOr(hm.dy_mm, 0.5);
          if (w > 0 && h > 0) return [ox, oy, ox + w, oy + h];
        }
        return DEFAULT_BBOX.slice();
      }

      _getVisualBoardBbox() {
        const base = this.getBoardBbox();
        if (!this.scene || !Array.isArray(this.scene.components)) return base;
        if (this._visualBboxScene === this.scene && this._visualBbox) return this._visualBbox;
        let [minX, minY, maxX, maxY] = base;
        const maxOverhang = 18;
        const loX = minX - maxOverhang;
        const hiX = maxX + maxOverhang;
        const loY = minY - maxOverhang;
        const hiY = maxY + maxOverhang;
        const expandPt = (px, py) => {
          if (!Number.isFinite(px) || !Number.isFinite(py)) return;
          if (px < loX || px > hiX || py < loY || py > hiY) return;
          if (px < minX) minX = px;
          if (px > maxX) maxX = px;
          if (py < minY) minY = py;
          if (py > maxY) maxY = py;
        };
        for (let i = 0; i < this.scene.components.length; i += 1) {
          const c = this.scene.components[i];
          if (!c) continue;
          if (Number.isFinite(c.x) && Number.isFinite(c.y)) {
            const w = Number.isFinite(c.w) ? Math.abs(c.w) : 0;
            const h = Number.isFinite(c.h) ? Math.abs(c.h) : 0;
            const rad = c.angle ? (-c.angle * Math.PI) / 180 : 0;
            const cosA = Math.abs(Math.cos(rad));
            const sinA = Math.abs(Math.sin(rad));
            const hw = (w * cosA + h * sinA) * 0.5;
            const hh = (w * sinA + h * cosA) * 0.5;
            expandPt(c.x - hw, c.y - hh);
            expandPt(c.x + hw, c.y + hh);
          }
          if (Array.isArray(c.graphics)) {
            for (let g = 0; g < c.graphics.length; g += 1) {
              const paths = c.graphics[g] && c.graphics[g].paths;
              if (!Array.isArray(paths)) continue;
              for (let p = 0; p < paths.length; p += 1) {
                const ring = paths[p];
                if (!Array.isArray(ring)) continue;
                for (let k = 0; k < ring.length; k += 1) {
                  const pt = ring[k];
                  if (pt) expandPt(pt[0], pt[1]);
                }
              }
            }
          }
        }
        this._visualBboxScene = this.scene;
        this._visualBbox = [minX, minY, maxX, maxY];
        return this._visualBbox;
      }

      fitToBoard(width, height, padPx) {
        this._cancelStagedRefinement();
        const cw = Math.max(80, finiteOr(width, this.viewport.width));
        const ch = Math.max(80, finiteOr(height, this.viewport.height));
        this.viewport.width = cw;
        this.viewport.height = ch;
        const pad = finiteOr(padPx, 22);
        const rightInset = (this.viewOptions && this.viewOptions.rightInsetPx) || 0;
        const [minX, minY, maxX, maxY] = this.getBoardBbox();
        if (rightInset > 0) {
          const rulerBand = (cw >= 120 && ch >= 80) ? 18 : 0;
          const leftPad = rulerBand + 20;
          const topPad = rulerBand + 20;
          const rightPad = Math.max(pad, rightInset);
          const bottomPad = pad;
          const [vMinX, vMinY, vMaxX, vMaxY] = this._getVisualBoardBbox();
          const bw = Math.max(1e-3, vMaxX - vMinX);
          const bh = Math.max(1e-3, vMaxY - vMinY);
          const availW = Math.max(60, cw - leftPad - rightPad);
          const availH = Math.max(60, ch - topPad - bottomPad);
          const scale = Math.max(
            this.cam.minScale,
            Math.min(this.cam.maxScale, Math.min(availW / bw, availH / bh)),
          );
          const targetLeft = leftPad + (availW - bw * scale) * 0.5;
          const targetTop = topPad + (availH - bh * scale) * 0.5;
          this.cam.scale = scale;
          this.cam.offsetX = targetLeft - (vMinX - minX) * scale;
          this.cam.offsetY = targetTop - (maxY - vMaxY) * scale;
          this.cam.isFitted = true;
          return this.cam;
        }
        const bw = Math.max(1e-3, maxX - minX);
        const bh = Math.max(1e-3, maxY - minY);
        const scale = Math.max(
          this.cam.minScale,
          Math.min(this.cam.maxScale, Math.min((cw - pad * 2) / bw, (ch - pad * 2) / bh)),
        );
        const plotW = bw * scale;
        const plotH = bh * scale;
        this.cam.scale = scale;
        this.cam.offsetX = (cw - plotW) * 0.5;
        this.cam.offsetY = (ch - plotH) * 0.5;
        this.cam.isFitted = true;
        return this.cam;
      }

      resetView(width, height) {
        return this.fitToBoard(width, height);
      }

      worldToScreen(xMm, yMm) {
        const box = this.getBoardBbox();
        return [
          this.cam.offsetX + (xMm - box[0]) * this.cam.scale,
          this.cam.offsetY + (box[3] - yMm) * this.cam.scale,
        ];
      }

      screenToWorld(px, py) {
        const [minX, _minY, _maxX, maxY] = this.getBoardBbox();
        const s = Math.max(1e-6, this.cam.scale);
        return [
          minX + (px - this.cam.offsetX) / s,
          maxY - (py - this.cam.offsetY) / s,
        ];
      }

      zoomAt(screenX, screenY, factor) {
        const f = finiteOr(factor, 1);
        if (f <= 0 || f === 1) return this.cam;
        const [wx, wy] = this.screenToWorld(screenX, screenY);
        const nextScale = Math.max(this.cam.minScale, Math.min(this.cam.maxScale, this.cam.scale * f));
        if (Math.abs(nextScale - this.cam.scale) < 1e-9) return this.cam;
        this._cancelStagedRefinement();
        this.cam.scale = nextScale;
        const [minX, _minY, _maxX, maxY] = this.getBoardBbox();
        this.cam.offsetX = screenX - (wx - minX) * nextScale;
        this.cam.offsetY = screenY - (maxY - wy) * nextScale;
        this.cam.isFitted = false;
        return this.cam;
      }

      panBy(dxPx, dyPx) {
        this._cancelStagedRefinement();
        this.cam.offsetX += finiteOr(dxPx, 0);
        this.cam.offsetY += finiteOr(dyPx, 0);
        this.cam.isFitted = false;
        return this.cam;
      }

      focusPoint(xMm, yMm, spanMm) {
        this._cancelStagedRefinement();
        const cw = Math.max(80, this.viewport.width);
        const ch = Math.max(80, this.viewport.height);
        if (spanMm && spanMm > 0) {
          const targetScale = Math.min(cw, ch) / spanMm;
          this.cam.scale = Math.max(this.cam.minScale, Math.min(this.cam.maxScale, targetScale));
        }
        const [minX, _minY, _maxX, maxY] = this.getBoardBbox();
        this.cam.offsetX = cw * 0.5 - (xMm - minX) * this.cam.scale;
        this.cam.offsetY = ch * 0.5 - (maxY - yMm) * this.cam.scale;
        this.cam.isFitted = false;
        return this.cam;
      }

      setInteracting(active) {
        this._interacting = Boolean(active);
        if (this._interacting) this._cancelStagedRefinement();
        return this;
      }

      isInteracting() {
        return this._interacting;
      }

      wasRecentDrag() {
        return Date.now() < this._recentDragUntil;
      }

      getPatchHitboxes() {
        return this.patchHitboxes;
      }

      getComponentHitboxes() {
        return this.componentHitboxes;
      }

      hitTestPatch(px, py) {
        let best = null;
        let bestDist = Infinity;
        for (let i = 0; i < this.patchHitboxes.length; i += 1) {
          const hb = this.patchHitboxes[i];
          const d = Math.hypot(px - hb.cx, py - hb.cy);
          if (d <= hb.radius && d < bestDist) {
            best = hb;
            bestDist = d;
          }
        }
        return best;
      }

      isPointOnBoard(xMm, yMm) {
        if (!this.scene || !Number.isFinite(xMm) || !Number.isFinite(yMm)) return false;
        const outline = this.scene.outline;
        if (outline && Array.isArray(outline.exterior) && outline.exterior.length >= 3) {
          let inside = pointInRing(xMm, yMm, outline.exterior);
          if (Array.isArray(outline.cutouts)) {
            for (let i = 0; i < outline.cutouts.length; i += 1) {
              if (pointInRing(xMm, yMm, outline.cutouts[i])) inside = !inside;
            }
          }
          return inside;
        }
        const [x0, y0, x1, y1] = this.getBoardBbox();
        return xMm >= x0 && xMm <= x1 && yMm >= y0 && yMm <= y1;
      }

      hitTestFeature(px, py) {
        if (!this.scene) return null;
        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const [wx, wy] = this.screenToWorld(px, py);
        const tolMm = Math.max(0.35, 8 / Math.max(1e-6, this.cam.scale));
        const spatial = bucket && _rnd ? _rnd.ensureBucketSpatial(bucket, this.getBoardBbox()) : null;

        // 1. Check vias first (compact targets, spatial-grid accelerated on dense boards)
        const vias = (spatial && spatial.vias && _rnd.querySpatialRange(spatial.vias, wx - tolMm, wy - tolMm, wx + tolMm, wy + tolMm))
          || (bucket ? bucket.vias : (Array.isArray(this.scene.vias) ? this.scene.vias : []));
        let bestVia = null;
        let bestViaD = Infinity;
        for (let i = 0; i < vias.length; i += 1) {
          const v = vias[i];
          if (!bucket && !this._viaOnLayer(v, effLayer)) continue;
          const r = Math.max(v.pad * 0.6, tolMm);
          if (Math.abs(wx - v.x) > r || Math.abs(wy - v.y) > r) continue;
          const d = Math.hypot(wx - v.x, wy - v.y);
          if (d <= r && d < bestViaD) {
            bestVia = v;
            bestViaD = d;
          }
        }
        if (bestVia) {
          return { kind: 'via', item: bestVia, xMm: bestVia.x, yMm: bestVia.y };
        }

        // 2. Check pads (spatial-grid accelerated on dense boards)
        const padTol = tolMm * 0.5;
        const pads = (spatial && spatial.pads && _rnd.querySpatialRange(spatial.pads, wx - padTol, wy - padTol, wx + padTol, wy + padTol))
          || (bucket ? bucket.pads : (Array.isArray(this.scene.pads) ? this.scene.pads : []));
        for (let i = 0; i < pads.length; i += 1) {
          const p = pads[i];
          if (!bucket && !this._matchLayer(p.layer, effLayer)) continue;
          let onPad;
          if (p.copper && p.copper.length) {
            onPad = p.copper.some((poly) => pointInRing(wx, wy, poly.ext)
                && !poly.holes.some((ring) => pointInRing(wx, wy, ring)));
          } else {
            let pdx = wx - p.x;
            let pdy = wy - p.y;
            if (p.angle) {
              const rad = (-p.angle * Math.PI) / 180;
              const cos = Math.cos(rad);
              const sin = Math.sin(rad);
              const rx = pdx * cos - pdy * sin;
              const ry = pdx * sin + pdy * cos;
              pdx = rx;
              pdy = ry;
            }
            onPad = Math.abs(pdx) <= p.w * 0.55 + tolMm * 0.25
              && Math.abs(pdy) <= p.h * 0.55 + tolMm * 0.25;
          }
          if (onPad) {
            return { kind: 'pad', item: p, xMm: p.x, yMm: p.y };
          }
        }

        // 3. Check component courtyards (prefer smallest enclosing component)
        const comps = (spatial && spatial.activeComponents && _rnd.querySpatialRange(spatial.activeComponents, wx, wy, wx, wy))
          || (bucket ? bucket.activeComponents : (Array.isArray(this.scene.components) ? this.scene.components : []));
        let bestComp = null;
        let bestArea = Infinity;
        for (let i = 0; i < comps.length; i += 1) {
          const c = comps[i];
          if (!bucket && !this._matchLayer(c.layer, effLayer)) continue;
          let cdx = wx - c.x;
          let cdy = wy - c.y;
          if (c.angle) {
            const rad = (-c.angle * Math.PI) / 180;
            const cos = Math.cos(rad);
            const sin = Math.sin(rad);
            const rx = cdx * cos - cdy * sin;
            const ry = cdx * sin + cdy * cos;
            cdx = rx;
            cdy = ry;
          }
          if (Math.abs(cdx) <= c.w * 0.5 && Math.abs(cdy) <= c.h * 0.5) {
            const area = c.w * c.h;
            if (area < bestArea) {
              bestArea = area;
              bestComp = c;
            }
          }
        }
        if (bestComp) {
          return { kind: 'component', item: bestComp, xMm: bestComp.x, yMm: bestComp.y };
        }
        return null;
      }

      _getFitScale(cw, ch) {
        const [minX, minY, maxX, maxY] = this.getBoardBbox();
        const bw = Math.max(1e-3, maxX - minX);
        const bh = Math.max(1e-3, maxY - minY);
        const pad = 22;
        return Math.max(
          this.cam.minScale,
          Math.min(this.cam.maxScale, Math.min((Math.max(80, cw) - pad * 2) / bw, (Math.max(80, ch) - pad * 2) / bh)),
        );
      }

      _getActiveLayerPrimitiveCount() {
        const bucket = this._getLayerBucket(this._effectiveLayer());
        if (bucket) {
          return bucket.pours.length + bucket.traces.length + bucket.pads.length + bucket.vias.length + bucket.components.length;
        }
        const sc = this.scene;
        if (!sc || sc.gridOnly) return 0;
        return (Array.isArray(sc.pours) ? sc.pours.length : 0)
          + (Array.isArray(sc.traces) ? sc.traces.length : 0)
          + (Array.isArray(sc.pads) ? sc.pads.length : 0)
          + (Array.isArray(sc.vias) ? sc.vias.length : 0)
          + (Array.isArray(sc.components) ? sc.components.length : 0);
      }

      _computeLod(cw, ch, nativeDpr) {
        const rawDpr = Math.max(0.5, finiteOr(nativeDpr, 1));
        const fitScale = this._getFitScale(cw, ch);
        const zoomRatio = Math.max(0.1, this.cam.scale / Math.max(1e-6, fitScale));
        const primitiveCount = this._getActiveLayerPrimitiveCount();
        const isDense = primitiveCount >= 1200;
        const isHeavy = primitiveCount >= 5000;
        const scrubbing = Boolean(this.overlay && this.overlay.hm && this.overlay.hm.scrubbing);
        const interacting = Boolean(this._interacting || scrubbing);

        let tier = 'detail';
        if (interacting) {
          tier = 'interactive';
        } else if (this.cam.isFitted || zoomRatio <= 1.35) {
          tier = 'overview';
        } else if (zoomRatio <= 3.0) {
          tier = 'medium';
        }

        let dpr = rawDpr;
        let baseDpr = rawDpr;
        let polyMinStepPx = 0.4;
        let minHolePx = 0;
        let minTraceLenPx = 0;
        let padRectThresholdPx = 1.8;
        let minPadPx = 0;
        let minViaOuterR = 0;
        let minViaDrillR = 0.3;
        let viaRectThresholdR = 0;
        let compGraphicMinPx = 0;
        let heatmapCap = 1536;

        if (tier === 'interactive') {
          dpr = Math.min(rawDpr, isHeavy ? 0.65 : (isDense ? 0.75 : 1.0));
          baseDpr = Math.min(dpr, isHeavy ? 0.55 : (isDense ? 0.65 : 0.85));
          polyMinStepPx = 2.0;
          minHolePx = 2.2;
          minTraceLenPx = isDense ? 1.8 : 0.8;
          padRectThresholdPx = 6.0;
          minPadPx = isDense ? 1.0 : 0;
          minViaOuterR = isDense ? 1.0 : 0.45;
          minViaDrillR = 1.2;
          viaRectThresholdR = 2.0;
          compGraphicMinPx = isDense ? 16 : 8;
          heatmapCap = 320;
        } else if (tier === 'overview') {
          dpr = Math.min(rawDpr, isHeavy ? 0.8 : (isDense ? 0.9 : 1.0));
          baseDpr = Math.min(dpr, isHeavy ? 0.7 : (isDense ? 0.8 : 1.0));
          polyMinStepPx = 1.4;
          minHolePx = isDense ? 1.6 : 0;
          minTraceLenPx = isDense ? 1.2 : 0;
          padRectThresholdPx = 4.5;
          minPadPx = isDense ? 0.75 : 0;
          minViaOuterR = isDense ? 0.75 : 0;
          minViaDrillR = 0.9;
          viaRectThresholdR = isDense ? 1.6 : 0;
          compGraphicMinPx = isDense ? 12 : 0;
          heatmapCap = 512;
        } else if (tier === 'medium') {
          dpr = Math.min(rawDpr, isHeavy ? 1.25 : 1.5);
          baseDpr = Math.min(dpr, isHeavy ? 1.0 : 1.25);
          polyMinStepPx = 0.9;
          minHolePx = isDense ? 0.9 : 0;
          minTraceLenPx = isDense ? 0.6 : 0;
          padRectThresholdPx = 3.0;
          minPadPx = 0;
          minViaOuterR = isDense ? 0.4 : 0;
          minViaDrillR = 0.55;
          viaRectThresholdR = isDense ? 1.1 : 0;
          compGraphicMinPx = isDense ? 6 : 0;
          heatmapCap = 768;
        }

        if (this._fullDetailWhenSettled && !this._interacting) {
          dpr = baseDpr = Math.max(1, rawDpr);
          polyMinStepPx = Math.min(polyMinStepPx, 0.45);
          padRectThresholdPx = Math.min(padRectThresholdPx, 1.8);
        }

        return {
          tier,
          zoomRatio,
          nativeDpr: rawDpr,
          dpr,
          baseDpr,
          primitiveCount,
          isDense,
          isHeavy,
          polyMinStepPx,
          minHolePx,
          minTraceLenPx,
          padRectThresholdPx,
          minPadPx,
          minViaOuterR,
          minViaDrillR,
          viaRectThresholdR,
          compGraphicMinPx,
          heatmapCap,
        };
      }

      _gesturePadding() {
        if (this._syncOverlayOnly) return NO_PADDING;
        const { width, height } = this.viewport;
        const [minX, minY, maxX, maxY] = this.getBoardBbox();
        const { scale, offsetX, offsetY } = this.cam;
        const clip = (hidden, limit) => Math.ceil(Math.max(0, Math.min(hidden, limit)));
        const left = clip(-offsetX, width * GESTURE_PADDING);
        const right = clip(offsetX + (maxX - minX) * scale - width, width * GESTURE_PADDING);
        const top = clip(-offsetY, height * GESTURE_PADDING);
        const bottom = clip(offsetY + (maxY - minY) * scale - height, height * GESTURE_PADDING);
        if (!left && !right && !top && !bottom) return NO_PADDING;
        return { left, right, top, bottom };
      }

      _withPaddedView(pad, paint) {
        if (pad === NO_PADDING) return paint();
        const { viewport, cam } = this;
        this.viewport = Object.assign({}, viewport, {
          width: viewport.width + pad.left + pad.right,
          height: viewport.height + pad.top + pad.bottom,
        });
        this.cam = Object.assign({}, cam, { offsetX: cam.offsetX + pad.left, offsetY: cam.offsetY + pad.top });
        try {
          return paint();
        } finally {
          this.viewport = viewport;
          this.cam = cam;
        }
      }

      _viewMeta(staticKey, extra) {
        const lod = this._activeLod;
        const meta = {
          staticKey,
          scale: this.cam.scale,
          offsetX: this.cam.offsetX,
          offsetY: this.cam.offsetY,
          width: this.viewport.width,
          height: this.viewport.height,
          lodTier: lod ? lod.tier : 'detail',
          dpr: this.viewport.dpr,
          overlayTexVersion: this._overlayTexVersion,
        };
        if (extra && typeof extra === 'object') {
          Object.assign(meta, extra);
        }
        return meta;
      }

      _canReuseSettledMeta(meta, staticKey, targetLodTier, targetDpr, targetTexVersion) {
        if (!meta || meta.staticKey !== staticKey) return false;
        if (!(meta.scale > 0)) return false;
        if (Math.abs(this.cam.scale - meta.scale) > 1e-6) return false;
        if (meta.lodTier !== targetLodTier) return false;
        if (meta.dpr !== targetDpr) return false;
        if (targetTexVersion !== undefined && meta.overlayTexVersion !== targetTexVersion) return false;
        return true;
      }

      _cancelStagedRefinement() {
        if (this._refineRaf) {
          if (typeof cancelAnimationFrame === 'function') {
            cancelAnimationFrame(this._refineRaf);
          } else {
            clearTimeout(this._refineRaf);
          }
          this._refineRaf = 0;
        }
        this._refineNeeded = false;
      }

      _scheduleStagedRefinement() {
        if (this._refineRaf) return;
        const target = this._lastRenderTarget;
        const opts = this._lastRenderOpts;
        if (!target || typeof requestAnimationFrame !== 'function') return;
        this._refineRaf = requestAnimationFrame(() => {
          this._refineRaf = 0;
          if (this._interacting) return;
          const curTarget = this._lastRenderTarget;
          if (!curTarget) return;
          if (typeof curTarget.isConnected === 'boolean' && !curTarget.isConnected) return;
          this._inStagedRefine = true;
          try {
            this.render(curTarget, this._lastRenderOpts || opts);
          } finally {
            this._inStagedRefine = false;
          }
        });
      }

      getRenderQuality() {
        return Object.assign({}, this._activeLod);
      }

      _computeReprojectRect(meta, tol = 2) {
        if (!meta || !(meta.scale > 0)) return null;
        const r = this.cam.scale / meta.scale;
        if (!(r >= 0.4 && r <= 2.5)) return null;
        const dx = this.cam.offsetX - meta.offsetX * r;
        const dy = this.cam.offsetY - meta.offsetY * r;
        const dw = meta.width * r;
        const dh = meta.height * r;
        const [minX, minY, maxX, maxY] = this.getBoardBbox();
        const bwPx = Math.max(1, (maxX - minX) * this.cam.scale);
        const bhPx = Math.max(1, (maxY - minY) * this.cam.scale);
        const cw = this.viewport.width || 640;
        const ch = this.viewport.height || 420;
        const visLeft = Math.max(0, this.cam.offsetX);
        const visRight = Math.min(cw, this.cam.offsetX + bwPx);
        const visTop = Math.max(0, this.cam.offsetY);
        const visBottom = Math.min(ch, this.cam.offsetY + bhPx);
        if (dx > visLeft + tol || dx + dw < visRight - tol || dy > visTop + tol || dy + dh < visBottom - tol) {
          return null;
        }
        return [dx, dy, dw, dh];
      }

      getCopperMask() {
        if (!this.scene || this.scene.gridOnly) return null;
        const { width, height, dpr } = this.viewport;
        const { scale, offsetX, offsetY } = this.cam;
        const layer = this._effectiveLayer();
        const net = this.overlay.net == null ? '' : this.overlay.net;
        const clearance = this._maskClearance();
        const lod = this._activeLod;
        const lodTier = lod ? lod.tier : 'detail';
        if (
          this._hmMaskCanvas
          && this._maskKey !== null
          && (width === this._maskWidth || (Number.isNaN(width) && Number.isNaN(this._maskWidth)))
          && (height === this._maskHeight || (Number.isNaN(height) && Number.isNaN(this._maskHeight)))
          && (dpr === this._maskDpr || (Number.isNaN(dpr) && Number.isNaN(this._maskDpr)))
          && (scale === this._maskScale || (Number.isNaN(scale) && Number.isNaN(this._maskScale)))
          && (offsetX === this._maskOffsetX || (Number.isNaN(offsetX) && Number.isNaN(this._maskOffsetX)))
          && (offsetY === this._maskOffsetY || (Number.isNaN(offsetY) && Number.isNaN(this._maskOffsetY)))
          && layer === this._maskLayer
          && net === this._maskNet
          && (clearance === this._maskClearanceVal
            || (Number.isNaN(clearance) && Number.isNaN(this._maskClearanceVal)))
          && lodTier === this._maskLodTier
        ) {
          return this._hmMaskCanvas;
        }
        const staticKey = this._maskStaticKey(layer, net, clearance);
        const key = `${width}\x1f${height}\x1f${dpr}\x1f${scale}\x1f${offsetX}\x1f${offsetY}\x1f${lodTier}\x1f${staticKey}`;
        const mask = this._hmMaskCanvas || document.createElement('canvas');
        const mw = Math.max(1, Math.floor(width * dpr));
        const mh = Math.max(1, Math.floor(height * dpr));
        if (mask.width !== mw) mask.width = mw;
        if (mask.height !== mh) mask.height = mh;
        const ctx = mask.getContext('2d');
        if (!ctx) return null;
        ctx.globalCompositeOperation = 'source-over';
        ctx.setTransform(1, 0, 0, 1, 0, 0);
        ctx.clearRect(0, 0, mw, mh);
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        if (this._interacting) {
          const wide = this._gestureMask();
          ctx.drawImage(wide.canvas, wide.rect[0], wide.rect[1], wide.rect[2], wide.rect[3]);
        } else if (!this._syncOverlayOnly) {
          const wide = this._ensureWideMask();
          ctx.save();
          ctx.imageSmoothingEnabled = false;
          ctx.drawImage(wide.canvas, wide.rect[0], wide.rect[1], wide.rect[2], wide.rect[3]);
          ctx.restore();
        } else {
          this._paintCopperMask(ctx);
        }
        this._hmMaskCanvas = mask;
        this._maskSample = null;
        this._maskPixels = null;
        this._maskPixelsKey = null;
        this._maskKey = key;
        this._maskWidth = width;
        this._maskHeight = height;
        this._maskDpr = dpr;
        this._maskScale = scale;
        this._maskOffsetX = offsetX;
        this._maskOffsetY = offsetY;
        this._maskLayer = layer;
        this._maskNet = net;
        this._maskClearanceVal = clearance;
        this._maskLodTier = lodTier;
        return mask;
      }

      _maskClearance() {
        const hm = this.overlay.hm;
        return !hm || hm.antipad_mm === undefined ? 0.1 : hm.antipad_mm;
      }

      _maskStaticKey(
        layer = this._effectiveLayer(),
        net = this.overlay.net == null ? '' : this.overlay.net,
        clearance = this._maskClearance(),
      ) {
        return `${layer == null ? '' : layer}\x1f${net}\x1f${clearance}`;
      }

      _ensureWideMask(padOverride) {
        const staticKey = this._maskStaticKey();
        const lodTier = this._activeLod ? this._activeLod.tier : 'detail';
        const { dpr } = this.viewport;
        const cached = this._wideMask;
        if (cached && cached.canvas && cached.meta) {
          if (this._interacting) {
            if (cached.meta.staticKey === staticKey) {
              const rect = this._computeReprojectRect(cached.meta);
              if (rect) return { canvas: cached.canvas, rect };
            }
          } else if (this._canReuseSettledMeta(cached.meta, staticKey, lodTier, dpr)) {
            const rect = this._computeReprojectRect(cached.meta, 0.01);
            if (rect) {
              return {
                canvas: cached.canvas,
                rect: [
                  this.cam.offsetX - cached.meta.offsetX,
                  this.cam.offsetY - cached.meta.offsetY,
                  cached.meta.width,
                  cached.meta.height,
                ],
              };
            }
          }
        }
        const canvas = cached && cached.canvas ? cached.canvas : document.createElement('canvas');
        const pad = padOverride || this._gesturePadding();
        return this._withPaddedView(pad, () => {
          const { width, height } = this.viewport;
          const cw = Math.max(1, Math.floor(width * dpr));
          const ch = Math.max(1, Math.floor(height * dpr));
          if (canvas.width !== cw) canvas.width = cw;
          if (canvas.height !== ch) canvas.height = ch;
          const ctx = canvas.getContext('2d');
          ctx.globalCompositeOperation = 'source-over';
          ctx.setTransform(1, 0, 0, 1, 0, 0);
          ctx.clearRect(0, 0, cw, ch);
          ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
          this._paintCopperMask(ctx);
          this._wideMask = { canvas, meta: this._viewMeta(staticKey) };
          return { canvas, rect: [-pad.left, -pad.top, width, height] };
        });
      }

      _gestureMask() {
        return this._ensureWideMask();
      }

      copperMaskSample() {
        const mask = this.getCopperMask();
        if (!mask) return null;
        if (this._maskSample && this._maskKey !== null && this._maskSample.key === this._maskKey) {
          return this._maskSample;
        }
        const cacheKey = this._maskKey || (mask.width + 'x' + mask.height);
        if (this._maskSample && this._maskSample.key === cacheKey) {
          return this._maskSample;
        }
        if (this._maskSampleCache && this._maskSampleCache.has(cacheKey)) {
          const hit = this._maskSampleCache.get(cacheKey);
          this._maskSampleCache.delete(cacheKey);
          this._maskSampleCache.set(cacheKey, hit);
          this._maskSample = hit;
          return hit;
        }
        const mw = Math.max(1, Math.floor(mask.width || 1));
        const mh = Math.max(1, Math.floor(mask.height || 1));
        const maxDim = Math.max(mw, mh, 1);
        const scale = maxDim > MAX_MASK_READBACK_DIM ? (MAX_MASK_READBACK_DIM / maxDim) : 1;
        let rw = Math.max(1, Math.round(mw * scale));
        let rh = Math.max(1, Math.round(mh * scale));
        let data;
        if (typeof document !== 'undefined' && typeof document.createElement === 'function') {
          const rb = this._maskReadbackCanvas || (this._maskReadbackCanvas = document.createElement('canvas'));
          if (rb.width !== rw) rb.width = rw;
          if (rb.height !== rh) rb.height = rh;
          const rctx = rb.getContext('2d', { willReadFrequently: true });
          if (rctx) {
            rctx.setTransform(1, 0, 0, 1, 0, 0);
            rctx.clearRect(0, 0, rw, rh);
            rctx.imageSmoothingEnabled = false;
            rctx.drawImage(mask, 0, 0, rw, rh);
            data = rctx.getImageData(0, 0, rw, rh).data;
          }
        }
        if (!data) {
          const mctx = mask.getContext('2d', { willReadFrequently: true });
          rw = Math.min(mw, MAX_MASK_READBACK_DIM);
          rh = Math.min(mh, MAX_MASK_READBACK_DIM);
          data = mctx.getImageData(0, 0, rw, rh).data;
        }
        const sample = {
          data,
          width: rw,
          height: rh,
          maskWidth: mw,
          maskHeight: mh,
          scaleX: rw / mw,
          scaleY: rh / mh,
          key: cacheKey,
        };
        this._maskSample = sample;
        if (this._maskSampleCache) {
          this._maskSampleCache.set(cacheKey, sample);
          while (this._maskSampleCache.size > MAX_MASK_SAMPLE_CACHE) {
            const oldestKey = this._maskSampleCache.keys().next().value;
            this._maskSampleCache.delete(oldestKey);
          }
        }
        return sample;
      }

      isCopperAt(cssX, cssY) {
        const sample = this.copperMaskSample();
        if (!sample) return true;
        const { width, height } = this.viewport;
        if (!(width > 0 && height > 0)) return false;
        const sx = Math.floor((cssX / width) * sample.width);
        const sy = Math.floor((cssY / height) * sample.height);
        if (sx < 0 || sy < 0 || sx >= sample.width || sy >= sample.height) return false;
        return sample.data[((sy * sample.width + sx) << 2) + 3] > 100;
      }

      copperPixels() {
        const sample = this.copperMaskSample();
        if (!sample) return null;
        if (this._maskPixels && this._maskPixelsKey === sample.key) {
          return this._maskPixels;
        }
        const { data, width: rw, height: rh, maskWidth: mw, maskHeight: mh, scaleX, scaleY } = sample;
        if (rw === mw && rh === mh) {
          this._maskPixels = data;
          this._maskPixelsKey = sample.key;
          return data;
        }
        const fullLen = mw * mh * 4;
        const view = new Proxy(data, {
          get(target, prop) {
            if (prop === 'length' || prop === 'byteLength') return fullLen;
            if (prop === 'width') return rw;
            if (prop === 'height') return rh;
            if (prop === 'maskWidth') return mw;
            if (prop === 'maskHeight') return mh;
            if (prop === 'scaleX') return scaleX;
            if (prop === 'scaleY') return scaleY;
            if (prop === 'raw') return target;
            if (prop === 'downsampled') return true;
            if (typeof prop === 'string' && prop.length > 0) {
              const code = prop.charCodeAt(0);
              if (code >= 48 && code <= 57) {
                const idx = Number(prop);
                if (Number.isInteger(idx) && idx >= 0) {
                  const pix = idx >>> 2;
                  const ch = idx & 3;
                  const mx = pix % mw;
                  const my = (pix / mw) | 0;
                  if (my >= mh) return undefined;
                  const sx = Math.min(rw - 1, Math.floor(mx * scaleX));
                  const sy = Math.min(rh - 1, Math.floor(my * scaleY));
                  return target[((sy * rw + sx) << 2) | ch];
                }
              }
            }
            const val = Reflect.get(target, prop, target);
            return typeof val === 'function' ? val.bind(target) : val;
          },
        });
        this._maskPixels = view;
        this._maskPixelsKey = sample.key;
        return view;
      }

      paintMotion(paint, canvas) {
        if (!paint) {
          if (this._motion) {
            if ((!canvas || this._motion.previousElementSibling === canvas || this._motion.isConnected)
                && typeof this._motion.remove === 'function') {
              this._motion.remove();
            }
            releaseCanvas(this._motion);
            this._motion = null;
          }
          return;
        }
        if (canvas) {
          if (!this._motion) {
            this._motion = document.createElement('canvas');
            this._motion.setAttribute('aria-hidden', 'true');
            this._motion.style.cssText = 'position:absolute;inset:0;pointer-events:none;width:100%;height:100%';
          }
          if (this._motion.previousElementSibling !== canvas) canvas.after(this._motion);
          if (this._motion.width !== canvas.width) this._motion.width = canvas.width;
          if (this._motion.height !== canvas.height) this._motion.height = canvas.height;
        }
        if (!this._motion || !this._motion.isConnected) return;
        const ctx = this._motion.getContext('2d');
        const { dpr } = this.viewport;
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        paint(ctx);
      }

      render(canvasOrTarget, opts) {
        const o = opts || {};
        this._lastRenderTarget = canvasOrTarget || null;
        this._lastRenderOpts = opts || null;
        if (this._motion && (!this.overlay.hm || this._motion.previousElementSibling !== canvasOrTarget)) {
          this._motion.remove();
        }
        const theme = o.theme || {};
        let ctx = null;
        let nativeDpr = 1;
        let dpr = 1;
        let cw = this.viewport.width;
        let ch = this.viewport.height;
        const isDomCanvas = Boolean(canvasOrTarget && typeof canvasOrTarget.getContext === 'function');

        if (isDomCanvas) {
          const canvas = canvasOrTarget;
          const parent = canvas.parentElement;
          const rect = parent && typeof parent.getBoundingClientRect === 'function'
            ? parent.getBoundingClientRect()
            : { width: o.width || canvas.width || cw, height: o.height || canvas.height || ch };
          cw = Math.max(200, Math.floor(rect.width || cw));
          ch = Math.max(60, Math.floor(rect.height || ch));
          nativeDpr = (typeof window !== 'undefined' && window.devicePixelRatio) || 1;
        } else if (canvasOrTarget && canvasOrTarget.ctx) {
          ctx = canvasOrTarget.ctx;
          cw = Math.max(80, Math.floor(finiteOr(canvasOrTarget.width, cw)));
          ch = Math.max(80, Math.floor(finiteOr(canvasOrTarget.height, ch)));
          nativeDpr = finiteOr(canvasOrTarget.dpr, 1);
        } else {
          return null;
        }

        const sizeChanged = cw !== this.viewport.width || ch !== this.viewport.height;
        if (sizeChanged && !this.cam.isFitted) {
          this.cam.offsetX += (cw - this.viewport.width) / 2;
          this.cam.offsetY += (ch - this.viewport.height) / 2;
        }
        this.viewport.width = cw;
        this.viewport.height = ch;
        if (this.cam.isFitted) {
          this.fitToBoard(cw, ch, theme.paper && ch >= 260 && cw >= 400 ? 48 : undefined);
        }

        this._activeLod = this._computeLod(cw, ch, nativeDpr);
        dpr = this._activeLod.dpr;
        this.viewport.dpr = dpr;

        if (isDomCanvas) {
          const canvas = canvasOrTarget;
          const canvasDpr = (this._interacting && !sizeChanged && this._lastCanvasDpr > dpr)
            ? this._lastCanvasDpr
            : dpr;
          this._lastCanvasDpr = canvasDpr;
          const pw = Math.max(1, Math.floor(cw * canvasDpr));
          const ph = Math.max(1, Math.floor(ch * canvasDpr));
          if (canvas.width !== pw || canvas.height !== ph) {
            canvas.width = pw;
            canvas.height = ph;
          }
          ctx = canvas.getContext('2d');
          if (!ctx) return null;
          if (typeof ctx.setTransform === 'function') {
            ctx.setTransform(canvasDpr, 0, 0, canvasDpr, 0, 0);
          }
        }

        if (theme.paper) {
          const paper = ctx.createLinearGradient(0, 0, 0, ch);
          paper.addColorStop(0, theme.paper[0]);
          paper.addColorStop(1, theme.paper[1]);
          ctx.fillStyle = paper;
        } else {
          ctx.fillStyle = resolveCanvasBackdrop(theme.bg);
        }
        ctx.fillRect(0, 0, cw, ch);
        const ruler = this._rulerMetrics();
        this._drawGrid(ctx, cw, ch, theme.paper ? (theme.grid || SUBSTRATE_STYLE.grid) : resolveCanvasGrid(theme.grid), ruler);

        const bgRgb = parseAnyRgb(theme && theme.bg);
        this._isLightTheme = Boolean(bgRgb && (bgRgb[0] + bgRgb[1] + bgRgb[2]) / 3 > 128);

        this.componentHitboxes = [];
        if (!this.scene) return { width: cw, height: ch, hasScene: false };

        const copper = new Set(this.highlightEnabled.copper ? this.highlights.copperNets : []);
        const components = new Map();
        if (this.highlightEnabled.components) {
          for (const component of this.highlights.components) components.set(component.ref, component);
        }
        const compRefSet = new Set(components.keys());
        const canStage = Boolean(
          !this._interacting
          && !this._syncOverlayOnly
          && !o.sync
          && typeof requestAnimationFrame === 'function'
          && canvasOrTarget
          && !(typeof canvasOrTarget.isConnected === 'boolean' && !canvasOrTarget.isConnected)
        );
        this._stageAllowed = canStage;
        this._refineBudget = this._inStagedRefine ? 1 : 0;
        this._refineNeeded = false;
        try {
          this._drawBoardBase(ctx, theme, copper, compRefSet);
          this._drawBoardBaseHighlights(ctx, theme, copper, compRefSet);
          this._drawHeatmapOverlay(ctx);
          this._drawBoardDetail(ctx, copper, components);
        } finally {
          this._stageAllowed = false;
          this._refineBudget = 0;
        }
        if (canStage && this._refineNeeded) {
          this._scheduleStagedRefinement();
        } else if (!canStage) {
          this._cancelStagedRefinement();
        }
        this._drawBoardDetailHighlights(ctx, copper);
        this._drawComponentHighlights(ctx, components);
        this._drawCopperSegmentHighlights(ctx);
        this._drawViaHighlights(ctx);
        this._drawModifiedPoints(ctx, theme);
        this._drawActiveTarget(ctx, theme);
        if (typeof this._drawProbeOverlay === 'function') {
          this._drawProbeOverlay(ctx, theme);
        }
        if (this._showRulers) this._drawRulers(ctx, cw, ch, ruler);
        if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.stampCanvasTile === 'function') {
          EpWatermark.stampCanvasTile(ctx, cw, ch);
        }

        return {
          width: cw,
          height: ch,
          hasScene: true,
          cam: Object.assign({}, this.cam),
          patchHitboxes: this.patchHitboxes.length,
        };
      }

      setInteractionMode(mode) {
        const next = mode === 'probe' ? 'probe' : 'select';
        const changed = this.interactionMode !== next;
        this.interactionMode = next;
        if (next !== 'probe' && this.probe && this.probe.cursor) {
          this.probe.cursor = null;
        }
        return changed;
      }

      getInteractionMode() {
        return this.interactionMode === 'probe' ? 'probe' : 'select';
      }

      isProbeMode() {
        return this.interactionMode === 'probe';
      }

      toggleProbeMode() {
        const next = this.isProbeMode() ? 'select' : 'probe';
        this.setInteractionMode(next);
        return this.isProbeMode();
      }

      _resolveLayerIndexForName(layerName) {
        const layers = Array.isArray(this.scene && this.scene.layers) ? this.scene.layers : [];
        if (!layers.length) return null;
        if (!layerName) return 0;
        const idx = layers.findIndex(l => l && (l.name === layerName || this._matchLayer(l.name, layerName)));
        return idx >= 0 ? idx : null;
      }

      _normalizeProbePoint(xMm, yMm, meta) {
        const x = Number(xMm);
        const y = Number(yMm);
        if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
        const m = meta && typeof meta === 'object' ? meta : {};
        const layers = Array.isArray(this.scene && this.scene.layers) ? this.scene.layers : [];
        let layerIndex = Number.isInteger(m.layerIndex) && m.layerIndex >= 0 ? m.layerIndex : null;
        let layer = typeof m.layer === 'string' && m.layer ? m.layer : '';
        if (!layer && layerIndex !== null && layers[layerIndex] && layers[layerIndex].name) {
          layer = String(layers[layerIndex].name);
        }
        if (!layer && this.activeLayer) {
          layer = String(this.activeLayer);
        }
        if (layerIndex === null && layer) {
          layerIndex = this._resolveLayerIndexForName(layer);
        }
        return {
          xMm: x,
          yMm: y,
          layer,
          layerIndex,
          name: typeof m.name === 'string' ? m.name.trim() : '',
          snapKind: m.snapKind === 'via' || m.snapKind === 'pad' ? m.snapKind : null,
          snapLabel: typeof m.snapLabel === 'string' && m.snapLabel ? m.snapLabel : '',
        };
      }

      resolveProbePoint(px, py) {
        const [rawX, rawY] = this.screenToWorld(px, py);
        const hit = this.hitTestFeature(px, py);
        if (hit && (hit.kind === 'via' || hit.kind === 'pad') && Number.isFinite(hit.xMm) && Number.isFinite(hit.yMm)) {
          let snapLabel = '';
          if (hit.kind === 'pad' && hit.item) {
            const ref = hit.item.ref ? String(hit.item.ref) : '';
            const pin = hit.item.pin != null && hit.item.pin !== '' ? ('.' + String(hit.item.pin)) : '';
            snapLabel = ref ? (ref + pin) : 'Pad';
          } else if (hit.kind === 'via') {
            snapLabel = (hit.item && hit.item.net) ? ('Via ' + String(hit.item.net)) : 'Via';
          }
          return {
            xMm: Number(hit.xMm),
            yMm: Number(hit.yMm),
            snapKind: hit.kind,
            snapLabel,
            snapped: true,
          };
        }
        return {
          xMm: rawX,
          yMm: rawY,
          snapKind: null,
          snapLabel: '',
          snapped: false,
        };
      }

      setProbePoint(xMm, yMm, meta) {
        const pt = this._normalizeProbePoint(xMm, yMm, meta);
        if (!pt) return null;
        if (!this.probe) this.probe = { a: null, b: null, cursor: null };
        if (!this.probe.a || this.probe.b) {
          this.probe.a = pt;
          this.probe.b = null;
          this.probe.cursor = null;
          return 'a';
        }
        this.probe.b = pt;
        this.probe.cursor = null;
        return 'b';
      }

      setProbeCursor(xMm, yMm, meta) {
        if (!this.probe) this.probe = { a: null, b: null, cursor: null };
        if (xMm == null || yMm == null) {
          const had = Boolean(this.probe.cursor);
          this.probe.cursor = null;
          return had;
        }
        const pt = this._normalizeProbePoint(xMm, yMm, meta);
        this.probe.cursor = pt;
        return Boolean(pt);
      }

      clearProbe() {
        const had = Boolean(this.probe && (this.probe.a || this.probe.b || this.probe.cursor));
        this.probe = { a: null, b: null, cursor: null };
        return had;
      }

      hasProbe() {
        return Boolean(this.probe && this.probe.a);
      }

      getProbeState() {
        const p = this.probe || { a: null, b: null, cursor: null };
        return {
          mode: this.getInteractionMode(),
          a: p.a ? Object.assign({}, p.a) : null,
          b: p.b ? Object.assign({}, p.b) : null,
          cursor: p.cursor ? Object.assign({}, p.cursor) : null,
          pins: this.getProbePins(),
        };
      }

      addProbePin(xMm, yMm, meta) {
        const pt = this._normalizeProbePoint(xMm, yMm, meta);
        if (!pt) return null;
        if (!Array.isArray(this.pins)) this.pins = [];
        const seq = this._nextPinSeq || 1;
        this._nextPinSeq = seq + 1;
        const pin = Object.assign({}, pt, {
          id: 'pin_' + seq,
          name: pt.name || ('P' + seq),
        });
        this.pins.push(pin);
        return Object.assign({}, pin);
      }

      renameProbePin(id, name) {
        if (!Array.isArray(this.pins)) return null;
        const pin = this.pins.find(item => item && item.id === id);
        if (!pin) return null;
        const clean = typeof name === 'string' ? name.trim() : '';
        if (clean) pin.name = clean;
        return Object.assign({}, pin);
      }

      removeProbePin(id) {
        if (!Array.isArray(this.pins)) return false;
        const before = this.pins.length;
        this.pins = this.pins.filter(item => item && item.id !== id);
        return this.pins.length !== before;
      }

      clearProbePins() {
        const had = Array.isArray(this.pins) && this.pins.length > 0;
        this.pins = [];
        return had;
      }

      getProbePins() {
        if (!Array.isArray(this.pins)) return [];
        return this.pins.map(item => Object.assign({}, item));
      }

      getProbePinMeasurements(opts) {
        const pins = this.getProbePins();
        if (!pins.length) return [];
        const o = opts || {};
        const milPerMm = UnitUtils.MIL_PER_MM;
        const sampler = typeof o.sampleFn === 'function'
          ? o.sampleFn
          : (x, y, pt) => this.sampleOverlayAtWorld(x, y, pt);
        const unitOverride = typeof o.unit === 'string' ? o.unit : null;
        return pins.map(pin => {
          const sampled = sampler(pin.xMm, pin.yMm, pin);
          const rawVal = sampled && typeof sampled === 'object' ? sampled.value : sampled;
          const val = (rawVal !== null && rawVal !== undefined && Number.isFinite(Number(rawVal)))
            ? Number(rawVal)
            : null;
          const unit = unitOverride != null
            ? unitOverride
            : ((sampled && typeof sampled === 'object' && sampled.unit) || (this.overlay && this.overlay.unit) || '');
          return Object.assign({}, pin, {
            xMil: pin.xMm * milPerMm,
            yMil: pin.yMm * milPerMm,
            value: val,
            unit,
            onCopper: sampled && typeof sampled === 'object' ? Boolean(sampled.onCopper) : val !== null,
          });
        });
      }

      sampleOverlayAtWorld(xMm, yMm, opts) {
        const ov = this.overlay;
        const unit = (ov && ov.unit) || '';
        const hm = ov && ov.hm;
        const fieldArr = ov && ov.fieldArr;
        if (!hm || !fieldArr || !(hm.dx_mm > 0) || !(hm.nx > 0) || !(hm.ny > 0)) {
          return { value: null, unit, onCopper: false };
        }
        const [ox, oy] = Array.isArray(hm.origin_mm) ? hm.origin_mm : [0, 0];
        const dy = hm.dy_mm || hm.dx_mm;
        const gx = (xMm - ox) / hm.dx_mm;
        const gy = (yMm - oy) / dy;
        const inGrid = gx >= 0 && gy >= 0 && gx < hm.nx && gy < hm.ny;
        if (!inGrid) {
          return { value: null, unit, onCopper: false };
        }
        let validRegion = false;
        if (ov.maskMode === 'outline') {
          validRegion = this.isPointOnBoard(xMm, yMm);
        } else {
          const [px, py] = this.worldToScreen(xMm, yMm);
          const mask = this.getCopperMask();
          const inViewport = px >= 0 && py >= 0 && px < this.viewport.width && py < this.viewport.height;
          const idx = Math.floor(gy) * hm.nx + Math.floor(gx);
          const cellFinite = Number.isFinite(fieldArr[idx]);
          if (mask && inViewport) {
            validRegion = this.isCopperAt(px, py);
            if (!validRegion && cellFinite && opts && (opts.snapKind === 'via' || opts.snapKind === 'pad')) {
              const hit = this.hitTestFeature(px, py);
              if (hit && (hit.kind === 'via' || hit.kind === 'pad')) {
                validRegion = true;
              }
            }
          } else {
            validRegion = cellFinite;
          }
        }
        if (!validRegion) {
          return { value: null, unit, onCopper: false };
        }
        const v = sampleScalar(fieldArr, hm.nx, hm.ny, gx - 0.5, gy - 0.5);
        return {
          value: Number.isFinite(v) ? v : null,
          unit,
          onCopper: true,
        };
      }

      getProbeMeasurement(opts) {
        const p = this.probe;
        if (!p || !p.a) return null;
        const o = opts || {};
        const milPerMm = UnitUtils.MIL_PER_MM;
        const sampler = typeof o.sampleFn === 'function'
          ? o.sampleFn
          : (x, y, pt) => this.sampleOverlayAtWorld(x, y, pt);
        const unitOverride = typeof o.unit === 'string' ? o.unit : null;
        const samplePoint = (pt) => {
          if (!pt) return null;
          const sampled = sampler(pt.xMm, pt.yMm, pt);
          const rawVal = sampled && typeof sampled === 'object' ? sampled.value : sampled;
          const val = (rawVal !== null && rawVal !== undefined && Number.isFinite(Number(rawVal)))
            ? Number(rawVal)
            : null;
          const unit = unitOverride != null
            ? unitOverride
            : ((sampled && typeof sampled === 'object' && sampled.unit) || (this.overlay && this.overlay.unit) || '');
          return {
            xMm: pt.xMm,
            yMm: pt.yMm,
            xMil: pt.xMm * milPerMm,
            yMil: pt.yMm * milPerMm,
            layer: pt.layer || '',
            layerIndex: Number.isInteger(pt.layerIndex) ? pt.layerIndex : null,
            snapKind: pt.snapKind || null,
            snapLabel: pt.snapLabel || '',
            value: val,
            unit,
            onCopper: sampled && typeof sampled === 'object' ? Boolean(sampled.onCopper) : val !== null,
          };
        };
        const a = samplePoint(p.a);
        const rawB = p.b || (this.isProbeMode() ? p.cursor : null);
        const isLive = Boolean(!p.b && rawB);
        const b = rawB ? samplePoint(rawB) : null;
        const unit = (b && b.unit) || (a && a.unit) || (this.overlay && this.overlay.unit) || '';
        const dxMm = b ? (b.xMm - a.xMm) : null;
        const dyMm = b ? (b.yMm - a.yMm) : null;
        const dMm = b ? Math.hypot(dxMm, dyMm) : null;
        const delta = (a && b && a.value !== null && b.value !== null) ? (b.value - a.value) : null;
        const isCrossLayer = Boolean(
          a && b && a.layer && b.layer && a.layer !== b.layer
        );
        return {
          a,
          b,
          isLive,
          isCrossLayer,
          delta,
          unit,
          dxMm,
          dyMm,
          dMm,
          dxMil: dxMm !== null ? dxMm * milPerMm : null,
          dyMil: dyMm !== null ? dyMm * milPerMm : null,
          dMil: dMm !== null ? dMm * milPerMm : null,
          mode: (this.overlay && this.overlay.mode) || '',
          maskMode: (this.overlay && this.overlay.maskMode) || 'copper',
          layer: this.activeLayer || '',
        };
      }

      _ensureCamHistory() {
        if (!Array.isArray(this._camHistory)) {
          this._camHistory = [];
          this._camHistoryIdx = -1;
        }
      }

      pushCameraHistory() {
        if (!this.cam || !Number.isFinite(this.cam.scale) || this.cam.scale <= 0) return;
        this._ensureCamHistory();
        const snap = {
          offsetX: this.cam.offsetX,
          offsetY: this.cam.offsetY,
          scale: this.cam.scale,
          isFitted: Boolean(this.cam.isFitted),
        };
        const cur = this._camHistory[this._camHistoryIdx];
        if (
          cur
          && Math.abs(cur.offsetX - snap.offsetX) < 0.5
          && Math.abs(cur.offsetY - snap.offsetY) < 0.5
          && Math.abs(cur.scale - snap.scale) / Math.max(cur.scale, 1e-6) < 0.01
        ) {
          return;
        }
        if (this._camHistoryIdx < this._camHistory.length - 1) {
          this._camHistory.splice(this._camHistoryIdx + 1);
        }
        this._camHistory.push(snap);
        if (this._camHistory.length > 32) {
          this._camHistory.shift();
        }
        this._camHistoryIdx = this._camHistory.length - 1;
      }

      navigateCameraHistory(delta) {
        this._ensureCamHistory();
        if (this._camHistory.length === 0) return false;
        const nextIdx = this._camHistoryIdx + (delta < 0 ? -1 : 1);
        if (nextIdx < 0 || nextIdx >= this._camHistory.length) return false;
        this._camHistoryIdx = nextIdx;
        this._cancelStagedRefinement();
        const snap = this._camHistory[nextIdx];
        this.cam.offsetX = snap.offsetX;
        this.cam.offsetY = snap.offsetY;
        this.cam.scale = snap.scale;
        this.cam.isFitted = snap.isFitted;
        return true;
      }

      bindInteractions(canvas, callbacks) {
        if (!canvas || typeof canvas.addEventListener !== 'function') {
          return () => {};
        }
        const cb = callbacks || {};
        if (typeof EDS !== 'undefined' && EDS && typeof EDS.attachCanvasSemantics === 'function') {
          EDS.attachCanvasSemantics(canvas, {
            label: cb.ariaLabel || 'PCB 画布',
            focusable: true,
          });
        } else if (typeof canvas.setAttribute === 'function') {
          if (!canvas.getAttribute('role')) canvas.setAttribute('role', 'img');
          if (!canvas.hasAttribute('tabindex')) canvas.setAttribute('tabindex', '0');
          if (!(canvas.getAttribute('aria-label') || '').trim()) {
            canvas.setAttribute('aria-label', (cb.ariaLabel && String(cb.ariaLabel).trim()) || (canvas.getAttribute('title') || '').trim() || 'PCB 画布');
          }
        }
        const fallbackControls = {
          leftClick: 'select',
          leftDblClick: 'locate_eda',
          leftDrag: 'pan',
          middleDrag: 'pan',
          middleClick: 'fit_view',
          rightDrag: 'pan',
          rightClick: 'clear_selection',
          sideBackClick: 'view_back',
          sideForwardClick: 'view_forward',
          singleCharShortcutsEnabled: true,
          fitKey: 'k',
          clearKey: 'Escape',
          probeKey: 'm',
          searchKey: 'Ctrl+F',
        };
        const readControls = () => (
          typeof getCanvasControls === 'function'
            ? Object.assign({}, fallbackControls, getCanvasControls())
            : fallbackControls
        );
        let dragging = false;
        let activeButton = -1;
        let moved = false;
        let lastX = 0;
        let lastY = 0;
        let settleTimer = null;
        let camChangeRaf = 0;
        const SETTLE_MS = 140;

        const clearSettleTimer = () => {
          if (settleTimer !== null) {
            clearTimeout(settleTimer);
            settleTimer = null;
          }
        };

        const cancelCamRaf = () => {
          if (camChangeRaf && typeof cancelAnimationFrame === 'function') {
            cancelAnimationFrame(camChangeRaf);
          }
          camChangeRaf = 0;
        };

        const emitCameraChangeImmediate = () => {
          cancelCamRaf();
          if (typeof cb.onCameraChange === 'function') cb.onCameraChange(this.cam);
        };

        // Coalesce high-frequency wheel/mousemove events into at most one redraw per frame.
        const scheduleCameraChange = () => {
          if (typeof cb.onCameraChange !== 'function') return;
          if (typeof requestAnimationFrame !== 'function') {
            cb.onCameraChange(this.cam);
            return;
          }
          if (camChangeRaf) return;
          camChangeRaf = requestAnimationFrame(() => {
            camChangeRaf = 0;
            cb.onCameraChange(this.cam);
          });
        };

        const markInteracting = () => {
          this._interacting = true;
          this._cancelStagedRefinement();
          clearSettleTimer();
          settleTimer = setTimeout(() => {
            settleTimer = null;
            if (!dragging && this._interacting) {
              this._interacting = false;
              this.pushCameraHistory();
              emitCameraChangeImmediate();
            }
          }, SETTLE_MS);
        };

        const dispatchAction = (action, ev) => {
          if (!action || action === 'none') return;
          const rect = canvas.getBoundingClientRect();
          const sx = ev && Number.isFinite(ev.clientX) ? ev.clientX - rect.left : rect.width * 0.5;
          const sy = ev && Number.isFinite(ev.clientY) ? ev.clientY - rect.top : rect.height * 0.5;
          const [xMm, yMm] = this.screenToWorld(sx, sy);
          if (action === 'fit_view') {
            this.pushCameraHistory();
            this.fitToBoard();
            this.pushCameraHistory();
            emitCameraChangeImmediate();
            return;
          }
          if (action === 'view_back') {
            if (this.navigateCameraHistory(-1)) emitCameraChangeImmediate();
            return;
          }
          if (action === 'view_forward') {
            if (this.navigateCameraHistory(1)) emitCameraChangeImmediate();
            return;
          }
          if (action === 'zoom_in' || action === 'zoom_out') {
            this.pushCameraHistory();
            this.zoomAt(sx, sy, action === 'zoom_in' ? 1.25 : 1 / 1.25);
            this.pushCameraHistory();
            emitCameraChangeImmediate();
            return;
          }
          if (typeof cb.onAction === 'function') {
            cb.onAction(action, { px: sx, py: sy, xMm, yMm, event: ev });
          }
        };

        const onWheel = (ev) => {
          if (!this.scene) return;
          ev.preventDefault();
          if (!this._interacting) this.pushCameraHistory();
          const rect = canvas.getBoundingClientRect();
          const sx = ev.clientX - rect.left;
          const sy = ev.clientY - rect.top;
          const factor = ev.deltaY < 0 ? 1.18 : 1 / 1.18;
          markInteracting();
          this.zoomAt(sx, sy, factor);
          if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
            EpTelemetry.recordCanvasInteraction('pcb_2d', 'zoom');
          }
          scheduleCameraChange();
        };

        const dragActionForButton = (btn, ctrl) => {
          if (btn === 0) return ctrl.leftDrag;
          if (btn === 1) return ctrl.middleDrag;
          if (btn === 2) return ctrl.rightDrag;
          return 'none';
        };

        const clickActionForButton = (btn, ctrl) => {
          if (btn === 0) return ctrl.leftClick;
          if (btn === 1) return ctrl.middleClick;
          if (btn === 2) return ctrl.rightClick;
          if (btn === 3) return ctrl.sideBackClick;
          if (btn === 4) return ctrl.sideForwardClick;
          return 'none';
        };

        const onMouseDown = (ev) => {
          if (!this.scene) return;
          if (ev.button === 1 || ev.button === 3 || ev.button === 4) {
            ev.preventDefault();
          }
          const ctrl = readControls();
          activeButton = ev.button;
          moved = false;
          lastX = ev.clientX;
          lastY = ev.clientY;
          if (dragActionForButton(ev.button, ctrl) === 'pan') {
            dragging = true;
            this.pushCameraHistory();
          } else {
            dragging = false;
          }
        };

        const onMouseMove = (ev) => {
          if (!dragging) return;
          const dx = ev.clientX - lastX;
          const dy = ev.clientY - lastY;
          if (!moved && Math.hypot(dx, dy) < DRAG_THRESHOLD_PX) return;
          moved = true;
          lastX = ev.clientX;
          lastY = ev.clientY;
          markInteracting();
          this.panBy(dx, dy);
          canvas.style.cursor = 'grabbing';
          scheduleCameraChange();
        };

        const endDrag = (ev) => {
          if (ev && (ev.button === 3 || ev.button === 4)) {
            ev.preventDefault();
          }
          const btn = activeButton;
          const wasDragging = dragging;
          const wasMoved = moved;
          dragging = false;
          activeButton = -1;
          moved = false;
          if (wasDragging && wasMoved) {
            this._recentDragUntil = Date.now() + 180;
            canvas.style.cursor = 'crosshair';
            if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
              EpTelemetry.recordCanvasInteraction('pcb_2d', 'pan');
            }
            clearSettleTimer();
            if (this._interacting) {
              this._interacting = false;
              this.pushCameraHistory();
              emitCameraChangeImmediate();
            }
            return;
          }
          if (!wasMoved && btn >= 1 && ev && ev.button === btn) {
            const ctrl = readControls();
            dispatchAction(clickActionForButton(btn, ctrl), ev);
          }
        };

        const onAuxClick = (ev) => {
          if (ev.button === 1 || ev.button === 3 || ev.button === 4) {
            ev.preventDefault();
          }
        };

        const onContextMenu = (ev) => {
          const ctrl = readControls();
          if (ctrl.rightDrag !== 'none' || ctrl.rightClick !== 'none') {
            ev.preventDefault();
          }
        };

        const onDblClick = (ev) => {
          const ctrl = readControls();
          if (ctrl.leftDblClick === 'none') return;
          if (ctrl.leftDblClick === 'fit_view' || ctrl.leftDblClick === 'view_back' || ctrl.leftDblClick === 'view_forward' || ctrl.leftDblClick === 'zoom_in' || ctrl.leftDblClick === 'zoom_out') {
            dispatchAction(ctrl.leftDblClick, ev);
            return;
          }
          if (typeof cb.onDblClick === 'function') {
            const rect = canvas.getBoundingClientRect();
            const sx = ev.clientX - rect.left;
            const sy = ev.clientY - rect.top;
            const [xMm, yMm] = this.screenToWorld(sx, sy);
            cb.onDblClick({ px: sx, py: sy, xMm, yMm, event: ev });
          }
        };

        const onKeyDown = (ev) => {
          if (!this.scene) return;
          const isCanvasFocused = (typeof document !== 'undefined' && document.activeElement === canvas)
            || ev.target === canvas;
          if (!isCanvasFocused && canvas.offsetParent === null) return;
          if (ev.defaultPrevented || ev.isComposing) return;
          const shortcutsApi = (typeof EDS !== 'undefined' && EDS && EDS.Shortcuts)
            || (typeof globalThis !== 'undefined' && globalThis.__EDS_SHORTCUTS__)
            || null;
          if (shortcutsApi && typeof shortcutsApi.isEditableTarget === 'function') {
            if (shortcutsApi.isEditableTarget(ev.target)) return;
          } else {
            const t = ev.target;
            if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
          }
          if (document.querySelector('.jlc-rules-backdrop.open, #edsSettingsBackdrop.open')) return;
          if (isCanvasFocused && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
            const panStep = ev.shiftKey ? 120 : 40;
            if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight' || ev.key === 'ArrowUp' || ev.key === 'ArrowDown') {
              ev.preventDefault();
              const dx = ev.key === 'ArrowLeft' ? panStep : (ev.key === 'ArrowRight' ? -panStep : 0);
              const dy = ev.key === 'ArrowUp' ? panStep : (ev.key === 'ArrowDown' ? -panStep : 0);
              this.pushCameraHistory();
              this.panBy(dx, dy);
              this.pushCameraHistory();
              emitCameraChangeImmediate();
              return;
            }
            if (ev.key === '+' || ev.key === '=' || ev.code === 'NumpadAdd') {
              ev.preventDefault();
              dispatchAction('zoom_in', null);
              return;
            }
            if (ev.key === '-' || ev.code === 'NumpadSubtract') {
              ev.preventDefault();
              dispatchAction('zoom_out', null);
              return;
            }
            if (ev.key === '0' || ev.code === 'Digit0' || ev.code === 'Numpad0') {
              ev.preventDefault();
              dispatchAction('fit_view', null);
              return;
            }
          }
          const ctrl = readControls();
          const matchOpts = { singleCharEnabled: ctrl.singleCharShortcutsEnabled !== false };
          if (shortcutsApi && typeof shortcutsApi.matchesEvent === 'function') {
            if (ctrl.searchKey && shortcutsApi.matchesEvent(ev, ctrl.searchKey, matchOpts)) {
              ev.preventDefault();
              dispatchAction('open_search', ev);
              return;
            }
            if (!this.scene) return;
            if (shortcutsApi.matchesEvent(ev, ctrl.fitKey, matchOpts)) {
              ev.preventDefault();
              dispatchAction('fit_view', null);
            } else if (shortcutsApi.matchesEvent(ev, ctrl.probeKey, matchOpts)) {
              ev.preventDefault();
              this.toggleProbeMode();
              dispatchAction('toggle_probe', null);
            } else if (shortcutsApi.matchesEvent(ev, ctrl.clearKey, matchOpts)) {
              dispatchAction('clear_selection', null);
            }
            return;
          }
          const key = String(ev.key || '').toLowerCase();
          if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && !ev.shiftKey && ctrl.searchKey && key === 'f') {
            ev.preventDefault();
            dispatchAction('open_search', ev);
            return;
          }
          if (!this.scene) return;
          if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
          if (ctrl.singleCharShortcutsEnabled !== false && ctrl.fitKey && key === String(ctrl.fitKey).toLowerCase()) {
            ev.preventDefault();
            dispatchAction('fit_view', null);
          } else if (ctrl.singleCharShortcutsEnabled !== false && ctrl.probeKey && key === String(ctrl.probeKey).toLowerCase()) {
            ev.preventDefault();
            this.toggleProbeMode();
            dispatchAction('toggle_probe', null);
          } else if (ctrl.clearKey && key === String(ctrl.clearKey).toLowerCase()) {
            dispatchAction('clear_selection', null);
          }
        };

        canvas.addEventListener('wheel', onWheel, { passive: false });
        canvas.addEventListener('mousedown', onMouseDown);
        canvas.addEventListener('auxclick', onAuxClick);
        canvas.addEventListener('contextmenu', onContextMenu);
        window.addEventListener('mousemove', onMouseMove);
        window.addEventListener('mouseup', endDrag);
        window.addEventListener('keydown', onKeyDown);
        canvas.addEventListener('dblclick', onDblClick);

        let unbound = false;
        const unbind = () => {
          if (unbound) return;
          unbound = true;
          if (this._interactionUnbinds) this._interactionUnbinds.delete(unbind);
          clearSettleTimer();
          cancelCamRaf();
          this._cancelStagedRefinement();
          this._interacting = false;
          canvas.removeEventListener('wheel', onWheel);
          canvas.removeEventListener('mousedown', onMouseDown);
          canvas.removeEventListener('auxclick', onAuxClick);
          canvas.removeEventListener('contextmenu', onContextMenu);
          window.removeEventListener('mousemove', onMouseMove);
          window.removeEventListener('mouseup', endDrag);
          window.removeEventListener('keydown', onKeyDown);
          canvas.removeEventListener('dblclick', onDblClick);
        };
        if (this._interactionUnbinds) this._interactionUnbinds.add(unbind);
        return unbind;
      }
    }

    // Shared export entry point. Always use the interactive renderer, its camera,
    // active-layer rules, reference labels and net highlighting.
    Engine.snapshot = function snapshot({ scene, layer, refs = [], nets = [], bbox }) {
      const engine = Engine.create();
      engine._syncOverlayOnly = true;
      /** @type {HTMLCanvasElement | null} */
      let canvas = null;
      try {
        engine.setScene(scene);
        const focus = scene.components.filter(c => refs.includes(c.ref));
        const layers = scene.layers.map(l => l.name);
        const requested = layer || focus[0]?.layer || engine.activeLayer;
        const active = layers.find(l => l === requested)
          || layers.find(l => layerMatches(l, requested, null)) || (!layers.length && requested);
        if (!active) throw new Error('Unknown layer. Available: ' + layers.join(', '));
        engine.setActiveLayer(active);
        if (focus.some(c => !engine._matchLayer(c.layer, active))) {
          throw new Error('Select components on one layer per image.');
        }
        engine.setHighlights({ components: refs, copperNets: nets });
        if (!bbox && focus.length) {
          const halfExtents = focus.map((c) => {
            const rad = ((Number(c.angle) || 0) * Math.PI) / 180;
            const ac = Math.abs(Math.cos(rad));
            const as = Math.abs(Math.sin(rad));
            return {
              x: c.x,
              y: c.y,
              hx: 0.5 * (c.w * ac + c.h * as),
              hy: 0.5 * (c.w * as + c.h * ac),
            };
          });
          bbox = [
            Math.min(...halfExtents.map(e => e.x - e.hx)) - 2.5,
            Math.min(...halfExtents.map(e => e.y - e.hy)) - 2.5,
            Math.max(...halfExtents.map(e => e.x + e.hx)) + 2.5,
            Math.max(...halfExtents.map(e => e.y + e.hy)) + 2.5,
          ];
        }
        const [x0, y0, x1, y1] = bbox || engine.getBoardBbox();
        if (focus.some(c => c.x < x0 || c.x > x1 || c.y < y0 || c.y > y1)) {
          throw new Error('Selected reference outside bbox_mm.');
        }
        const fit = Math.min(1136 / (x1 - x0), 800 / (y1 - y0));
        const width = Math.max(480, Math.round((x1 - x0) * fit) + 64);
        const height = Math.max(360, Math.round((y1 - y0) * fit) + 64);
        engine.fitToBoard(width, height);
        if (bbox) engine.focusPoint((x0 + x1) / 2, (y0 + y1) / 2, Math.min(width, height) / fit);
        canvas = document.createElement('canvas');
        engine.render(canvas, { width, height });
        const [left, upper] = engine.screenToWorld(0, 0);
        const [right, lower] = engine.screenToWorld(width, height);
        const visible = scene.components.filter(c => engine._matchLayer(c.layer, active)
          && c.x >= left && c.x <= right && c.y >= lower && c.y <= upper);
        visible.sort((a, b) => Number(refs.includes(b.ref)) - Number(refs.includes(a.ref))
          || b.w * b.h - a.w * a.h);
        return {
          png: canvas.toDataURL('image/png').split(',')[1],
          layer: active, size_px: [canvas.width, canvas.height],
          bbox_mm: [left, lower, right, upper].map(n => Number(n.toFixed(5))),
          visible_parts: visible.length,
          components: visible.slice(0, 40).map(c => {
            const [x, y] = engine.worldToScreen(c.x, c.y);
            return [c.ref, Math.round(x * canvas.width / width), Math.round(y * canvas.height / height)];
          }),
        };
      } finally {
        engine.destroy();
        releaseCanvas(canvas);
      }
    };

    Engine.sampleScalar = sampleScalar;
    Engine.levelAt = levelAt;
    Engine.fieldTexture = fieldTexture;
    Engine.isoSegments = isoSegments;
    Engine.drawContours = drawContours;
    Engine.PHYSICS_HEAT_STOPS = PHYSICS_HEAT_STOPS;
    Engine.SCALAR_PALETTES = SCALAR_PALETTES;
    Engine.samplePhysicsHeatRamp = samplePhysicsHeatRamp;
    Engine.getScalarPalette = getScalarPalette;
    Engine.listScalarPalettes = listScalarPalettes;
    Engine.paletteCssGradient = paletteCssGradient;
    Engine.SUBSTRATE_STYLE = SUBSTRATE_STYLE;
    Engine.create = function create(opts) {
      return new Engine(opts);
    };

    if (typeof window !== 'undefined') {
      Object.assign(window, { EprjPcbCanvasEngine: Engine });
    }
    if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
      Object.assign(globalThis, { PcbCanvasEngine: Engine });
    }
    if (typeof module !== 'undefined' && module.exports) {
      Object.assign(module, { exports: Engine });
    }

    return Engine;
  })();
