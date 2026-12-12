  // ===== 2D Vector PCB Canvas Rendering Engine (offline, zero external dependencies) =====
  // Architecture adapted from MIT-licensed 2D PCB canvas renderers (see THIRD_PARTY_NOTICES.md).
  const PcbCanvasEngine = (() => {
    const DEFAULT_BBOX = [0, 0, 100, 80];
    const MIN_SCALE = 0.25;
    const MAX_SCALE = 140;
    const DRAG_THRESHOLD_PX = 4;

    // JLC EDA Pro default RGB colors per layer role/index (overridden live by eda.pcb_Layer or .epcb2)
    const EDA_DEFAULT_RGB = {
      top: [238, 42, 42],
      bottom: [42, 122, 255],
      inner: [
        [196, 152, 42],
        [180, 82, 205],
        [0, 176, 152],
        [224, 122, 46],
      ],
    };

    function parseAnyRgb(colorStr) {
      if (!colorStr || typeof colorStr !== 'string') return null;
      const s = colorStr.trim();
      const mRgb = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i.exec(s);
      if (mRgb) {
        return [
          Math.max(0, Math.min(255, Number(mRgb[1]))),
          Math.max(0, Math.min(255, Number(mRgb[2]))),
          Math.max(0, Math.min(255, Number(mRgb[3]))),
        ];
      }
      if (s.charAt(0) === '#' && (s.length === 7 || s.length === 9 || s.length === 4)) {
        let hex = s.slice(1);
        if (hex.length === 3) {
          hex = hex[0] + hex[0] + hex[1] + hex[1] + hex[2] + hex[2];
        }
        const r = parseInt(hex.slice(0, 2), 16);
        const g = parseInt(hex.slice(2, 4), 16);
        const b = parseInt(hex.slice(4, 6), 16);
        if (Number.isFinite(r) && Number.isFinite(g) && Number.isFinite(b)) {
          return [r, g, b];
        }
      }
      return null;
    }

    function mixRgb(rgb, target, t) {
      return [
        Math.round(rgb[0] + (target[0] - rgb[0]) * t),
        Math.round(rgb[1] + (target[1] - rgb[1]) * t),
        Math.round(rgb[2] + (target[2] - rgb[2]) * t),
      ];
    }

    function buildDynamicLayerPalette(rgb) {
      const [r, g, b] = rgb;
      const hi = mixRgb(rgb, [255, 255, 255], 0.28);
      const padBase = mixRgb(rgb, [255, 255, 255], 0.20);
      const padMuted = mixRgb(rgb, [220, 224, 232], 0.14);
      const cy = mixRgb(rgb, [235, 240, 248], 0.55);
      return {
        rgb,
        swatch: 'rgb(' + r + ', ' + g + ', ' + b + ')',
        pour: 'rgba(' + r + ', ' + g + ', ' + b + ', 0.34)',
        pourDim: 'rgba(' + r + ', ' + g + ', ' + b + ', 0.20)',
        pourHi: 'rgba(' + hi[0] + ', ' + hi[1] + ', ' + hi[2] + ', 0.42)',
        pourHiStroke: 'rgba(' + hi[0] + ', ' + hi[1] + ', ' + hi[2] + ', 0.92)',
        trace: 'rgba(' + r + ', ' + g + ', ' + b + ', 0.92)',
        traceSolid: 'rgb(' + r + ', ' + g + ', ' + b + ')',
        traceHi: 'rgb(' + hi[0] + ', ' + hi[1] + ', ' + hi[2] + ')',
        traceDim: 'rgba(' + r + ', ' + g + ', ' + b + ', 0.56)',
        pad: 'rgba(' + padBase[0] + ', ' + padBase[1] + ', ' + padBase[2] + ', 0.95)',
        padHi: 'rgba(' + hi[0] + ', ' + hi[1] + ', ' + hi[2] + ', 0.98)',
        padDim: 'rgba(' + padMuted[0] + ', ' + padMuted[1] + ', ' + padMuted[2] + ', 0.84)',
        courtyard: 'rgba(' + cy[0] + ', ' + cy[1] + ', ' + cy[2] + ', 0.44)',
      };
    }

    const SUBSTRATE_STYLE = {
      bg: 'rgb(18, 21, 26)',
      grid: 'rgba(255, 255, 255, 0.045)',
      fr4Fill: 'rgb(20, 48, 36)',
      fr4Edge: 'rgb(112, 196, 146)',
      cutoutEdge: 'rgb(92, 148, 118)',
      viaRing: 'rgb(214, 184, 108)',
      viaRingDim: 'rgba(156, 138, 86, 0.35)',
      viaDrill: 'rgb(14, 18, 22)',
      padDrill: 'rgb(14, 18, 22)',
      multiPad: 'rgba(196, 202, 210, 0.94)',
      multiPadDim: 'rgba(166, 172, 182, 0.82)',
      netHiRim: 'rgba(255, 255, 255, 0.82)',
      refText: 'rgba(226, 234, 242, 0.78)',
      copperHi: 'rgb(0, 229, 255)',
      copperHiFill: 'rgba(0, 229, 255, 0.32)',
      copperHiGlow: 'rgba(0, 229, 255, 0.24)',
      compHi: 'rgb(82, 232, 152)',
      compHiFill: 'rgba(82, 232, 152, 0.16)',
      compPadHi: 'rgba(120, 250, 182, 0.92)',
      viaHiErr: 'rgb(255, 77, 79)',
      viaHiWarn: 'rgb(250, 173, 20)',
      viaHiInfo: 'rgb(0, 229, 255)',
      modApplied: 'rgb(82, 196, 26)',
      modChecked: 'rgb(24, 144, 255)',
      modFocus: 'rgb(0, 229, 255)',
      modWarn: 'rgb(250, 173, 20)',
      modErr: 'rgb(255, 77, 79)',
      badgeBgDark: 'rgba(22, 26, 32, 0.88)',
      badgeBgApplied: 'rgba(28, 82, 20, 0.92)',
      badgeBgChecked: 'rgba(10, 102, 204, 0.92)',
      white: 'rgb(255, 255, 255)',
      blackOverlay: 'rgba(0, 0, 0, 0.72)',
    };

    function classifyLayerKind(layerName) {
      const low = String(layerName || '').trim().toLowerCase();
      const compact = low.replace(/[\s_-]+/g, '');
      if (!compact || compact === 'top' || compact === 'toplayer' || compact === 'f.cu' || compact === 'l1' || low === '顶层') {
        return 'top';
      }
      if (compact === 'bottom' || compact === 'bottomlayer' || compact === 'b.cu' || low === '底层') {
        return 'bottom';
      }
      return 'inner';
    }

    function layerMatches(itemLayer, activeLayer) {
      if (!activeLayer || !itemLayer) return true;
      const a = String(itemLayer).trim().toLowerCase();
      const b = String(activeLayer).trim().toLowerCase();
      if (a === b) return true;
      const ac = a.replace(/[\s_-]+/g, '');
      const bc = b.replace(/[\s_-]+/g, '');
      if (ac === bc) return true;
      if (ac === 'multi' || ac === 'multilayer' || ac === 'all' || ac === 'through') return true;
      const ak = classifyLayerKind(a);
      const bk = classifyLayerKind(b);
      return ak === bk && (ak === 'top' || ak === 'bottom');
    }

    function finiteOr(v, fb) {
      const n = Number(v);
      return Number.isFinite(n) ? n : fb;
    }

    function pointInRing(x, y, ring) {
      let inside = false;
      for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
        const [ax, ay] = ring[i];
        const [bx, by] = ring[j];
        if ((ay > y) !== (by > y) && x < ax + (bx - ax) * (y - ay) / (by - ay)) {
          inside = !inside;
        }
      }
      return inside;
    }

    function normalizeHighlights(spec) {
      const src = spec && typeof spec === 'object' ? spec : {};
      const modifiedPoints = Array.isArray(src.modifiedPoints)
        ? src.modifiedPoints.filter((m) => m && typeof m === 'object')
        : [];
      const components = Array.isArray(src.components)
        ? src.components
            .map((c) => {
              if (typeof c === 'string') return { ref: c.trim(), label: c.trim() };
              if (c && typeof c === 'object' && c.ref) {
                return { ref: String(c.ref).trim(), label: String(c.label || c.ref).trim(), color: c.color || null };
              }
              return null;
            })
            .filter((c) => c && c.ref)
        : [];
      const copperNets = Array.isArray(src.copperNets)
        ? Array.from(new Set(src.copperNets.map((n) => String(n || '').trim()).filter(Boolean)))
        : [];
      const copperSegments = Array.isArray(src.copperSegments)
        ? src.copperSegments.filter((s) => s && typeof s === 'object')
        : [];
      const vias = Array.isArray(src.vias)
        ? src.vias.filter((v) => v && typeof v === 'object')
        : [];
      return { modifiedPoints, components, copperNets, copperSegments, vias };
    }

    // Grid origins denote the lower-left cell edge. All interpolation and contours
    // use cell centres. Renormalize the weights at missing copper, never inject 0 V.
    function sampleScalar(values, nx, ny, x, y) {
      x = Math.max(0, Math.min(nx - 1, x));
      y = Math.max(0, Math.min(ny - 1, y));
      const col = Math.floor(x), row = Math.floor(y);
      const tx = x - col, ty = y - row;
      const i = row * nx + col;
      const a = values[i], b = values[i + 1], c = values[i + nx], d = values[i + nx + 1];
      const wa = Number.isFinite(a) ? (1 - tx) * (1 - ty) : 0;
      const wb = Number.isFinite(b) ? tx * (1 - ty) : 0;
      const wc = Number.isFinite(c) ? (1 - tx) * ty : 0;
      const wd = Number.isFinite(d) ? tx * ty : 0;
      const total = wa + wb + wc + wd;
      return total > 0 ? ((wa ? a * wa : 0) + (wb ? b * wb : 0)
        + (wc ? c * wc : 0) + (wd ? d * wd : 0)) / total : NaN;
    }

    // Map the interpolated physical value, keeping legend ticks and iso-levels
    // on the very same scale. A signed difference always uses a linear axis.
    function levelAt(min, max, logScale, fraction) {
      return logScale && min > 0 ? min * Math.pow(max / min, fraction) : min + (max - min) * fraction;
    }

    // Upsample the scalar before applying the nonlinear colour ramp. GPU filtering
    // handles the remaining fractional scale without allocating a board-sized bitmap.
    function fieldTexture(hm, values, min, max, ramp, vectorMask, reuse) {
      const { nx, ny } = hm;
      // While dragging use a smaller intermediate texture with exactly the
      // same cell centres and bilinear weights. Rebuild at rest for deep zoom.
      const cap = hm.scrubbing ? 320 : 1536;
      const factor = Math.max(1, Math.min(hm.scrubbing ? 4 : 12, Math.floor(cap / Math.max(nx, ny))));
      const off = reuse || document.createElement('canvas');
      if (off.width !== nx * factor) off.width = nx * factor;
      if (off.height !== ny * factor) off.height = ny * factor;
      const ctx = off.getContext('2d');
      const img = ctx.createImageData(off.width, off.height);
      const lut = Array.from({ length: 1025 }, (_, i) => ramp(i / 1024));
      const log = hm.logScale && min > 0;
      const scale = max > min ? 1024 / (log ? Math.log(max / min) : max - min) : 0;
      for (let py = 0; py < off.height; py++) {
        const y = (py + 0.5) / factor - 0.5;
        let k = (off.height - 1 - py) * off.width * 4;
        for (let px = 0; px < off.width; px++, k += 4) {
          const x = (px + 0.5) / factor - 0.5;
          if (!vectorMask && !Number.isFinite(values[Math.round(y) * nx + Math.round(x)])) continue;
          const v = sampleScalar(values, nx, ny, x, y);
          if (!Number.isFinite(v)) continue;
          const t = Math.max(0, Math.min(1024, (log ? Math.log(Math.max(min, v) / min) : v - min) * scale));
          const lo = Math.min(1023, Math.floor(t)), f = t - lo;
          const a = lut[lo], b = lut[lo + 1];
          img.data[k] = a[0] + (b[0] - a[0]) * f;
          img.data[k + 1] = a[1] + (b[1] - a[1]) * f;
          img.data[k + 2] = a[2] + (b[2] - a[2]) * f;
          img.data[k + 3] = 255;
        }
      }
      ctx.putImageData(img, 0, 0);
      return off;
    }

    // Marching squares in cell-centre coordinates, using the bilinear saddle
    // determinant for ambiguous cases. A contour never bridges a missing corner.
    function isoSegments(values, nx, ny, level) {
      const lines = [];
      for (let y = 0; y < ny - 1; y++) {
        for (let x = 0; x < nx - 1; x++) {
          const i = y * nx + x;
          const a = values[i], b = values[i + 1], c = values[i + nx + 1], d = values[i + nx];
          if (!Number.isFinite(a) || !Number.isFinite(b) || !Number.isFinite(c) || !Number.isFinite(d)) continue;
          const edges = [];
          if ((a >= level) !== (b >= level)) edges.push([x + (level - a) / (b - a), y]);
          if ((b >= level) !== (c >= level)) edges.push([x + 1, y + (level - b) / (c - b)]);
          if ((d >= level) !== (c >= level)) edges.push([x + (level - d) / (c - d), y + 1]);
          if ((a >= level) !== (d >= level)) edges.push([x, y + (level - a) / (d - a)]);
          if (edges.length === 4 && (a - level) * (c - level) < (b - level) * (d - level)) {
            edges.push(edges.shift());
          }
          for (let j = 0; j < edges.length; j += 2) lines.push(...edges[j], ...edges[j + 1]);
        }
      }
      return lines;
    }

    function drawContours(ctx, hm, values, min, max, left, bottom, width, height) {
      if (!(max > min)) return;
      const sx = width / hm.nx, sy = height / hm.ny;
      ctx.save();
      ctx.beginPath();
      for (let n = 1; n < 8; n++) {
        const lines = isoSegments(values, hm.nx, hm.ny, levelAt(min, max, hm.logScale, n / 8));
        for (let i = 0; i < lines.length; i += 4) {
          ctx.moveTo(left + (lines[i] + 0.5) * sx, bottom - (lines[i + 1] + 0.5) * sy);
          ctx.lineTo(left + (lines[i + 2] + 0.5) * sx, bottom - (lines[i + 3] + 0.5) * sy);
        }
      }
      ctx.lineJoin = 'round';
      ctx.lineWidth = 2;
      ctx.strokeStyle = hm.cells ? 'rgba(255,255,255,0.66)' : 'rgba(6,12,25,0.48)';
      ctx.stroke();
      ctx.lineWidth = 0.85;
      ctx.strokeStyle = hm.cells ? 'rgba(10,29,47,0.74)' : 'rgba(255,255,255,0.92)';
      ctx.stroke();
      ctx.restore();
    }

    class Engine {
      constructor(opts) {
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
        this.highlightEnabled = {
          modifiedPoints: true,
          components: true,
          copper: true,
          vias: true,
        };
        this.activeTarget = null;
        this.patchHitboxes = [];
        this._recentDragUntil = 0;
        this._pulsePhase = 0;
        this.edaLayerColors = { byName: {}, byId: {} };
        this._layerPaletteCache = new Map();
        this._copperLayerOrder = [];
      }

      setLayerColors(colorMap) {
        if (colorMap && typeof colorMap === 'object') {
          this.edaLayerColors = {
            byName: Object.assign({}, colorMap.byName || {}),
            byId: Object.assign({}, colorMap.byId || {}),
          };
        } else {
          this.edaLayerColors = { byName: {}, byId: {} };
        }
        this._layerPaletteCache.clear();
        this._boardBaseKey = null;
        return this;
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

      setScene(scene, opts) {
        this._maskKey = null;
        this.overlay.offscreen = null;
        this.scene = scene && typeof scene === 'object' ? scene : null;
        this._copperLayerOrder = (this.scene && Array.isArray(this.scene.layers))
          ? this.scene.layers.map((layer) => layer.name)
          : [];
        this._layerPaletteCache.clear();
        this._boardBaseKey = null;
        const o = opts || {};
        if (this.scene && !this.activeLayer && Array.isArray(this.scene.layers) && this.scene.layers.length > 0) {
          this.activeLayer = this.scene.layers[0].name || null;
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

      setActiveLayer(layerName) {
        const nextLayer = layerName || null;
        const changed = this.activeLayer !== null && nextLayer !== null && this.activeLayer !== nextLayer;
        this.activeLayer = nextLayer;
        if (changed && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
          EpTelemetry.recordCanvasInteraction('pcb_2d', 'layer');
        }
        return this;
      }

      _viaOnActiveLayer(via) {
        if (!this.activeLayer || !via.start_layer || !via.end_layer) return true;
        const layers = this._copperLayerOrder;
        const start = layers.indexOf(via.start_layer);
        const end = layers.indexOf(via.end_layer);
        const active = layers.findIndex((layer) => layerMatches(layer, this.activeLayer));
        if (start < 0 || end < 0 || active < 0) {
          return layerMatches(via.start_layer, this.activeLayer)
            || layerMatches(via.end_layer, this.activeLayer);
        }
        return active >= Math.min(start, end) && active <= Math.max(start, end);
      }

      setHeatmapOverlay(overlayOpts) {
        if (!overlayOpts || !overlayOpts.hm) {
          this.overlay.hm = null;
          this.overlay.net = '';
          this.overlay.fieldArr = null;
          this.overlay.cacheKey = '';
          this.overlay.offscreen = null;
          return this;
        }
        const hm = overlayOpts.hm;
        const mode = overlayOpts.mode || 'drop_mv';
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
        ].join('|');
        if (key !== this.overlay.cacheKey || hm !== this.overlay.hm || fieldArr !== this.overlay.fieldArr
            || overlayOpts.colorRamp !== this.overlay.colorRamp) {
          this.overlay.offscreen = null;
          this.overlay.cacheKey = key;
        }
        this.overlay.hm = hm;
        this.overlay.net = overlayOpts.net || '';
        this.overlay.mode = mode;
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
        this.overlay.visible = next;
        if (changed && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
          EpTelemetry.recordCanvasInteraction('pcb_2d', 'layer');
        }
        return this;
      }

      setOverlayOpacity(opacity) {
        this.overlay.opacity = Math.max(0.05, Math.min(1.0, finiteOr(opacity, 0.58)));
        return this;
      }

      setHighlights(spec) {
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
        if (this.scene && Array.isArray(this.scene.bbox_mm) && this.scene.bbox_mm.length === 4) {
          const b = this.scene.bbox_mm.map(Number);
          if (b.every(Number.isFinite) && b[2] > b[0] && b[3] > b[1]) {
            return b;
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

      fitToBoard(width, height, padPx) {
        const cw = Math.max(80, finiteOr(width, this.viewport.width));
        const ch = Math.max(80, finiteOr(height, this.viewport.height));
        this.viewport.width = cw;
        this.viewport.height = ch;
        const pad = finiteOr(padPx, 22);
        const [minX, minY, maxX, maxY] = this.getBoardBbox();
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
        const [minX, _minY, _maxX, maxY] = this.getBoardBbox();
        return [
          this.cam.offsetX + (xMm - minX) * this.cam.scale,
          this.cam.offsetY + (maxY - yMm) * this.cam.scale,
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
        this.cam.scale = nextScale;
        const [minX, _minY, _maxX, maxY] = this.getBoardBbox();
        this.cam.offsetX = screenX - (wx - minX) * nextScale;
        this.cam.offsetY = screenY - (maxY - wy) * nextScale;
        this.cam.isFitted = false;
        return this.cam;
      }

      panBy(dxPx, dyPx) {
        this.cam.offsetX += finiteOr(dxPx, 0);
        this.cam.offsetY += finiteOr(dyPx, 0);
        this.cam.isFitted = false;
        return this.cam;
      }

      focusPoint(xMm, yMm, spanMm) {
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

      wasRecentDrag() {
        return Date.now() < this._recentDragUntil;
      }

      getPatchHitboxes() {
        return this.patchHitboxes;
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

      hitTestFeature(px, py) {
        if (!this.scene) return null;
        const [wx, wy] = this.screenToWorld(px, py);
        const tolMm = Math.max(0.35, 8 / Math.max(1e-6, this.cam.scale));

        // 1. Check vias first (compact targets)
        const vias = Array.isArray(this.scene.vias) ? this.scene.vias : [];
        let bestVia = null;
        let bestViaD = Infinity;
        for (let i = 0; i < vias.length; i += 1) {
          const v = vias[i];
          if (!this._viaOnActiveLayer(v)) continue;
          const d = Math.hypot(wx - v.x, wy - v.y);
          const r = Math.max(v.pad * 0.6, tolMm);
          if (d <= r && d < bestViaD) {
            bestVia = v;
            bestViaD = d;
          }
        }
        if (bestVia) {
          return { kind: 'via', item: bestVia, xMm: bestVia.x, yMm: bestVia.y };
        }

        // 2. Check pads
        const pads = Array.isArray(this.scene.pads) ? this.scene.pads : [];
        for (let i = 0; i < pads.length; i += 1) {
          const p = pads[i];
          if (!layerMatches(p.layer, this.activeLayer)) continue;
          const onPad = p.copper && p.copper.length
            ? p.copper.some((poly) => pointInRing(wx, wy, poly.ext)
                && !poly.holes.some((ring) => pointInRing(wx, wy, ring)))
            : Math.abs(wx - p.x) <= p.w * 0.55 + tolMm * 0.25
              && Math.abs(wy - p.y) <= p.h * 0.55 + tolMm * 0.25;
          if (onPad) {
            return { kind: 'pad', item: p, xMm: p.x, yMm: p.y };
          }
        }

        // 3. Check component courtyards (prefer smallest enclosing component)
        const comps = Array.isArray(this.scene.components) ? this.scene.components : [];
        let bestComp = null;
        let bestArea = Infinity;
        for (let i = 0; i < comps.length; i += 1) {
          const c = comps[i];
          if (!layerMatches(c.layer, this.activeLayer)) continue;
          if (Math.abs(wx - c.x) <= c.w * 0.5 && Math.abs(wy - c.y) <= c.h * 0.5) {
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

      _tracePolygonRing(ctx, ring, closed = true) {
        if (!Array.isArray(ring) || ring.length < (closed ? 3 : 2)) return;
        const [x0, y0] = this.worldToScreen(ring[0][0], ring[0][1]);
        ctx.moveTo(x0, y0);
        for (let i = 1; i < ring.length; i += 1) {
          const [xi, yi] = this.worldToScreen(ring[i][0], ring[i][1]);
          ctx.lineTo(xi, yi);
        }
        if (closed) ctx.closePath();
      }

      _drawGrid(ctx, cw, ch, gridColor) {
        const step = 28;
        ctx.strokeStyle = gridColor || SUBSTRATE_STYLE.grid;
        ctx.lineWidth = 1;
        ctx.beginPath();
        const ox = ((this.cam.offsetX % step) + step) % step;
        const oy = ((this.cam.offsetY % step) + step) % step;
        for (let x = ox; x < cw; x += step) {
          ctx.moveTo(Math.round(x) + 0.5, 0);
          ctx.lineTo(Math.round(x) + 0.5, ch);
        }
        for (let y = oy; y < ch; y += step) {
          ctx.moveTo(0, Math.round(y) + 0.5);
          ctx.lineTo(cw, Math.round(y) + 0.5);
        }
        ctx.stroke();
      }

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
      }

      _buildOverlayOffscreen() {
        const ov = this.overlay;
        if (!ov.hm || !ov.hm.nx || !ov.hm.ny || !ov.fieldArr || typeof document === 'undefined') return null;
        if (!ov.offscreen) {
          const ramp = ov.colorRamp || ((t) => [40 + 215 * t, 30 + 180 * t * (1 - t), 180 * (1 - t)]);
          ov.offscreen = fieldTexture(ov.hm, ov.fieldArr, ov.vmin, ov.vmax, ramp,
            !this.scene.gridOnly, this._texture);
          this._texture = ov.offscreen;
        }
        return ov.offscreen;
      }

      // Union same-net primitives separately so overlaps do not XOR. Keep the
      // resulting DPR mask intact for the transparent particle layer as well.
      getCopperMask() {
        if (!this.scene || this.scene.gridOnly) return null;
        const { width, height, dpr } = this.viewport;
        const { net, hm } = this.overlay;
        const clearance = hm.antipad_mm === undefined ? 0.1 : hm.antipad_mm;
        const key = JSON.stringify([width, height, dpr, this.cam.scale, this.cam.offsetX,
          this.cam.offsetY, this.activeLayer, net, clearance]);
        if (key === this._maskKey) return this._hmMaskCanvas;
        const mask = this._hmMaskCanvas || document.createElement('canvas');
        mask.width = Math.floor(width * dpr);
        mask.height = Math.floor(height * dpr);
        const ctx = mask.getContext('2d');
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        const outline = this.scene.outline;
        if (outline && outline.exterior && outline.exterior.length >= 3) {
          ctx.beginPath();
          this._tracePolygonRing(ctx, outline.exterior);
          for (const hole of outline.cutouts || []) this._tracePolygonRing(ctx, hole);
          ctx.clip('evenodd');
        }
        ctx.fillStyle = ctx.strokeStyle = SUBSTRATE_STYLE.white;
        ctx.lineCap = ctx.lineJoin = 'round';
        const onRail = (item) => layerMatches(item.layer, this.activeLayer) && (!net || item.net === net);
        const disk = (item, radius) => {
          if (!(radius > 0)) return;
          const [x, y] = this.worldToScreen(item.x, item.y);
          ctx.beginPath();
          ctx.arc(x, y, radius * this.cam.scale, 0, Math.PI * 2);
          ctx.fill();
        };
        for (const p of this.scene.pours || []) {
          if (!onRail(p)) continue;
          this._tracePour(ctx, p);
          ctx.fill('evenodd');
        }
        for (const tr of this.scene.traces || []) {
          if (onRail(tr)) this._strokeTrace(ctx, tr);
        }
        for (const pad of this.scene.pads || []) {
          if (!onRail(pad)) continue;
          this._tracePad(ctx, pad);
          ctx.fill('evenodd');
        }
        for (const via of this.scene.vias || []) {
          if (this._viaOnActiveLayer(via) && (!net || via.net === net)) disk(via, via.pad / 2);
        }
        ctx.globalCompositeOperation = 'destination-out';
        for (const via of this.scene.vias || []) {
          if (!this._viaOnActiveLayer(via)) continue;
          const foreign = net && via.net !== net && clearance != null;
          disk(via, foreign ? Math.max(via.pad, via.drill) / 2 + clearance : via.drill / 2);
        }
        for (const pad of this.scene.pads || []) {
          if (!layerMatches(pad.layer, this.activeLayer)) continue;
          if (pad.drill_outline && pad.drill_outline.length >= 3) {
            ctx.beginPath();
            this._tracePolygonRing(ctx, pad.drill_outline);
            ctx.fill();
          } else disk(pad, pad.drill / 2);
        }
        this._hmMaskCanvas = mask;
        this._maskPixels = null;
        this._maskKey = key;
        return mask;
      }

      copperPixels() {
        const mask = this.getCopperMask();
        if (!mask) return null;
        if (!this._maskPixels) {
          this._maskPixels = mask.getContext('2d').getImageData(0, 0, mask.width, mask.height).data;
        }
        return this._maskPixels;
      }

      // Cache the parsed vector stack independently of the scalar field. The
      // exact same geometry, highlight sets and camera feed every result mode.
      _drawBoardBase(ctx, theme, copper, components) {
        const draw = target => {
          this._drawSubstrate(target, theme.paper ? theme : null);
          target.save();
          if (theme.paper) target.globalAlpha = 0.22;
          this._drawPours(target, copper, copper.size > 0);
          this._drawTraces(target, copper, copper.size > 0);
          this._drawPads(target, components, copper, copper.size > 0);
          target.restore();
        };
        if (typeof document === 'undefined') return draw(ctx);
        const { width, height, dpr } = this.viewport;
        const key = JSON.stringify([width, height, dpr, this.cam.scale, this.cam.offsetX, this.cam.offsetY,
          this.activeLayer, theme.bg, theme.edge, [...copper], [...components]]);
        const base = this._boardBase || (this._boardBase = document.createElement('canvas'));
        if (this._boardBaseKey !== key) {
          base.width = Math.floor(width * dpr);
          base.height = Math.floor(height * dpr);
          const bg = base.getContext('2d');
          bg.scale(dpr, dpr);
          draw(bg);
          this._boardBaseKey = key;
        }
        ctx.drawImage(base, 0, 0, width, height);
      }

      // The browser composites transient marks against the stationary board.
      // This layer has no camera, interaction handlers or geometry of its own.
      paintMotion(paint, canvas) {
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

      _drawHeatmapOverlay(ctx) {
        const ov = this.overlay, hm = ov.hm;
        if (!ov.visible || !hm || !ov.fieldArr || !this.scene || !layerMatches(hm.layer, this.activeLayer)) return;
        const off = this._buildOverlayOffscreen();
        if (!off) return;
        const [ox, oy] = hm.origin_mm || [0, 0];
        const rw = hm.nx * hm.dx_mm, rh = hm.ny * (hm.dy_mm || hm.dx_mm);
        const [x, bottom] = this.worldToScreen(ox, oy);
        const scale = this.cam.scale;
        const w = rw * scale, h = rh * scale;
        const [extW, extH] = hm.extent_mm || [rw, rh];
        const { width, height, dpr } = this.viewport;
        const surface = this._fieldSurface || (this._fieldSurface = document.createElement('canvas'));
        if (surface.width !== Math.floor(width * dpr)) surface.width = Math.floor(width * dpr);
        if (surface.height !== Math.floor(height * dpr)) surface.height = Math.floor(height * dpr);
        const field = surface.getContext('2d');
        field.clearRect(0, 0, surface.width, surface.height);
        field.save();
        field.scale(dpr, dpr);
        field.beginPath();
        field.rect(x, bottom - extH * scale, extW * scale, extH * scale);
        field.clip();
        field.imageSmoothingEnabled = true;
        field.drawImage(off, x, bottom - h, w, h);
        if (ov.contours) drawContours(field, hm, ov.fieldArr, ov.vmin, ov.vmax, x, bottom, w, h);
        const mask = this.getCopperMask();
        if (mask) {
          field.globalCompositeOperation = 'destination-in';
          field.setTransform(1, 0, 0, 1, 0, 0);
          field.drawImage(mask, 0, 0);
        }
        field.restore();
        ctx.save();
        ctx.globalAlpha = ov.opacity;
        ctx.drawImage(surface, 0, 0, width, height);
        ctx.restore();
      }

      _tracePour(ctx, pour) {
        ctx.beginPath();
        this._tracePolygonRing(ctx, pour.ext);
        for (const hole of pour.holes || []) this._tracePolygonRing(ctx, hole);
      }

      _drawPours(ctx, activeCopperSet, hasCopperDim) {
        const pours = this.scene && Array.isArray(this.scene.pours) ? this.scene.pours : [];
        if (pours.length === 0) return;

        const pal = this._getLayerPalette(this.activeLayer);
        for (let i = 0; i < pours.length; i += 1) {
          const p = pours[i];
          if (!layerMatches(p.layer, this.activeLayer)) continue;
          const isHiNet = activeCopperSet.has(p.net);
          this._tracePour(ctx, p);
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
      }

      _strokeTrace(ctx, trace) {
        if (!(trace.w > 0)) return;
        const [x1, y1] = this.worldToScreen(trace.x1, trace.y1);
        const [x2, y2] = this.worldToScreen(trace.x2, trace.y2);
        ctx.lineWidth = trace.w * this.cam.scale;
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();
      }

      _renderFlatTracePass(ctx, list, solidColor, alpha) {
        if (!list || list.length === 0) return;
        const cw = Math.max(1, Math.round(this.viewport.width || 800));
        const ch = Math.max(1, Math.round(this.viewport.height || 400));
        const dpr = Math.max(1, this.viewport.dpr || 1);
        const canOffscreen = typeof document !== 'undefined' && typeof document.createElement === 'function';

        if (canOffscreen) {
          if (!this._traceLayerCanvas) {
            this._traceLayerCanvas = document.createElement('canvas');
          }
          const off = this._traceLayerCanvas;
          const pw = Math.round(cw * dpr);
          const ph = Math.round(ch * dpr);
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
            for (const tr of list) this._strokeTrace(octx, tr);
            // Composite the entire layer once at uniform alpha -> zero joint overlap shadows/dots
            ctx.save();
            ctx.globalAlpha = alpha;
            ctx.drawImage(off, 0, 0, cw, ch);
            ctx.restore();
            return;
          }
        }

        // Headless fallback (e.g. Node unit tests without DOM canvas)
        ctx.save();
        ctx.lineCap = 'round';
        ctx.lineJoin = 'round';
        ctx.globalAlpha = alpha;
        ctx.strokeStyle = solidColor;
        for (const tr of list) this._strokeTrace(ctx, tr);
        ctx.restore();
      }

      _drawTraces(ctx, activeCopperSet, hasCopperDim) {
        const traces = this.scene && Array.isArray(this.scene.traces) ? this.scene.traces : [];
        if (traces.length === 0) return;

        const activeBaseTraces = [];
        const hiTraces = [];
        for (let i = 0; i < traces.length; i += 1) {
          const tr = traces[i];
          if (!layerMatches(tr.layer, this.activeLayer)) continue;
          if (activeCopperSet.has(tr.net)) {
            hiTraces.push(tr);
          } else {
            activeBaseTraces.push(tr);
          }
        }

        const pal = this._getLayerPalette(this.activeLayer);
        this._renderFlatTracePass(ctx, activeBaseTraces, pal.traceSolid, hasCopperDim ? 0.52 : 0.92);
        this._renderFlatTracePass(ctx, hiTraces, pal.traceHi, 0.98);
      }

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
      }

      _drawPads(ctx, hiCompSet, activeCopperSet, hasCopperDim) {
        const pads = this.scene && Array.isArray(this.scene.pads) ? this.scene.pads : [];
        if (pads.length === 0) return;

        const pal = this._getLayerPalette(this.activeLayer);

        ctx.save();
        for (let i = 0; i < pads.length; i += 1) {
          const p = pads[i];
          if (!layerMatches(p.layer, this.activeLayer)) continue;
          const isTht = p.drill > 0;
          const isCompHi = hiCompSet.has(p.ref);
          const isNetHi = activeCopperSet.has(p.net);

          if (isCompHi) {
            ctx.fillStyle = SUBSTRATE_STYLE.compPadHi;
          } else if (isTht) {
            ctx.fillStyle = isNetHi ? SUBSTRATE_STYLE.multiPad : (hasCopperDim ? SUBSTRATE_STYLE.multiPadDim : SUBSTRATE_STYLE.multiPad);
          } else if (isNetHi) {
            ctx.fillStyle = pal.padHi;
          } else {
            ctx.fillStyle = hasCopperDim ? pal.padDim : pal.pad;
          }

          this._tracePad(ctx, p);
          ctx.fill('evenodd');
          if (isNetHi) {
            ctx.strokeStyle = SUBSTRATE_STYLE.netHiRim;
            ctx.lineWidth = 1.1;
            ctx.stroke();
          }

        }
        ctx.restore();
      }

      _drawPadDrills(ctx) {
        ctx.save();
        ctx.fillStyle = SUBSTRATE_STYLE.padDrill;
        for (const pad of this.scene.pads || []) {
          if (!(pad.drill > 0) || !layerMatches(pad.layer, this.activeLayer)) continue;
          ctx.beginPath();
          if (pad.drill_outline && pad.drill_outline.length) {
            this._tracePolygonRing(ctx, pad.drill_outline);
          } else {
            const [x, y] = this.worldToScreen(pad.x, pad.y);
            ctx.arc(x, y, pad.drill * this.cam.scale * 0.5, 0, Math.PI * 2);
          }
          ctx.fill();
        }
        ctx.restore();
      }

      _drawVias(ctx, activeCopperSet, hasCopperDim) {
        const vias = this.scene && Array.isArray(this.scene.vias) ? this.scene.vias : [];
        if (vias.length === 0) return;
        const scale = this.cam.scale;

        ctx.save();
        for (let i = 0; i < vias.length; i += 1) {
          const v = vias[i];
          if (!this._viaOnActiveLayer(v)) continue;
          const [cx, cy] = this.worldToScreen(v.x, v.y);
          const outerR = v.pad * scale * 0.5;
          const innerR = v.drill * scale * 0.5;
          const isNetHi = activeCopperSet.has(v.net);

          ctx.beginPath();
          ctx.arc(cx, cy, outerR, 0, Math.PI * 2);
          ctx.fillStyle = isNetHi
            ? SUBSTRATE_STYLE.copperHi
            : (hasCopperDim ? SUBSTRATE_STYLE.viaRingDim : SUBSTRATE_STYLE.viaRing);
          ctx.fill();

          ctx.beginPath();
          ctx.arc(cx, cy, innerR, 0, Math.PI * 2);
          ctx.fillStyle = SUBSTRATE_STYLE.viaDrill;
          ctx.fill();
        }
        ctx.restore();
      }

      _drawComponents(ctx, hiCompMap) {
        const comps = this.scene && Array.isArray(this.scene.components) ? this.scene.components : [];
        if (comps.length === 0) return;
        const scale = this.cam.scale;
        const pal = this._getLayerPalette(this.activeLayer);

        ctx.save();
        for (let i = 0; i < comps.length; i += 1) {
          const c = comps[i];
          const hi = hiCompMap.get(c.ref);
          const isActive = layerMatches(c.layer, this.activeLayer);
          const graphics = (c.graphics || []).filter((graphic) => layerMatches(graphic.layer, this.activeLayer));
          for (const graphic of graphics) {
            ctx.beginPath();
            for (const path of graphic.paths) this._tracePolygonRing(ctx, path, graphic.fill);
            const color = hi ? (hi.color || SUBSTRATE_STYLE.compHi) : pal.courtyard;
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
          if (!isActive && !hi) continue;

          const [cx, cy] = this.worldToScreen(c.x, c.y);
          const bw = Math.max(4, c.w * scale);
          const bh = Math.max(4, c.h * scale);

          ctx.save();
          ctx.translate(cx, cy);
          if (c.angle && Math.abs(c.angle) > 0.1) {
            ctx.rotate((-c.angle * Math.PI) / 180);
          }

          if (hi) {
            // Glowing highlighted component courtyard
            ctx.fillStyle = SUBSTRATE_STYLE.compHiFill;
            ctx.fillRect(-bw * 0.5 - 2, -bh * 0.5 - 2, bw + 4, bh + 4);
            ctx.strokeStyle = hi.color || SUBSTRATE_STYLE.compHi;
            ctx.lineWidth = 2.0;
            ctx.strokeRect(-bw * 0.5 - 1, -bh * 0.5 - 1, bw + 2, bh + 2);
          } else if (!graphics.length && !c.footprint_name) {
            ctx.strokeStyle = pal.courtyard;
            ctx.lineWidth = 0.9;
            ctx.strokeRect(-bw * 0.5, -bh * 0.5, bw, bh);
          }
          ctx.restore();

          // Refdes label (always >= 11px font; draw if component is large enough or highlighted)
          if (hi) {
            const tag = hi.label || c.ref;
            ctx.font = 'bold 11px Consolas, monospace';
            const tw = ctx.measureText(tag).width + 8;
            const bx = cx - tw * 0.5;
            const by = cy - bh * 0.5 - 17;
            ctx.fillStyle = SUBSTRATE_STYLE.badgeBgDark;
            ctx.fillRect(bx, by, tw, 15);
            ctx.strokeStyle = hi.color || SUBSTRATE_STYLE.compHi;
            ctx.lineWidth = 1.0;
            ctx.strokeRect(bx, by, tw, 15);
            ctx.fillStyle = hi.color || SUBSTRATE_STYLE.compHi;
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(tag, cx, by + 8);
          } else if (bw >= 26 && bh >= 14 && c.ref) {
            ctx.font = '11px Consolas, monospace';
            ctx.fillStyle = SUBSTRATE_STYLE.refText;
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(c.ref, cx, cy);
          }
        }
        ctx.restore();
      }

      _drawCopperSegmentHighlights(ctx) {
        if (!this.highlightEnabled.copper) return;
        const segs = this.highlights.copperSegments;
        if (!segs || segs.length === 0) return;

        ctx.save();
        ctx.lineCap = 'round';
        for (let i = 0; i < segs.length; i += 1) {
          const s = segs[i];
          if (s.layer && !layerMatches(s.layer, this.activeLayer)) continue;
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
      }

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

          // Halo
          ctx.beginPath();
          ctx.arc(vx, vy, 11.5, 0, Math.PI * 2);
          ctx.fillStyle = color;
          ctx.globalAlpha = 0.22;
          ctx.fill();
          ctx.globalAlpha = 1;

          // Crisp outer ring
          ctx.beginPath();
          ctx.arc(vx, vy, 8.5, 0, Math.PI * 2);
          ctx.strokeStyle = color;
          ctx.lineWidth = 2.0;
          ctx.stroke();

          // Crosshair ticks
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
      }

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
            // Fallback: nudge vertically until clear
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

        for (let i = 0; i < pts.length; i += 1) {
          const mp = pts[i];
          if (mp.layer && !layerMatches(mp.layer, this.activeLayer) && !String(mp.layer).includes('->')) {
            continue;
          }

          // Trace-widening envelope (whole-chain continuous polyline with zero bend overlap)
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
              // Expand into a clear hollow rectangular focus frame so the copper/gap underneath is never occluded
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
              // Crisp L-shaped corner brackets around the open center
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

          // Patch via / modified point marker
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
              // Draw crisp thin leader line when badge was displaced to avoid overlap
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
      }

      _drawActiveTarget(ctx, theme) {
        const tgt = this.activeTarget;
        if (!tgt || tgt.xMm == null || tgt.yMm == null) return;
        if (!Number.isFinite(Number(tgt.xMm)) || !Number.isFinite(Number(tgt.yMm))) return;
        if (tgt.layer && !layerMatches(tgt.layer, this.activeLayer) && !String(tgt.layer).includes('->')) {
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
      }

      _drawScaleBar(ctx, cw, ch) {
        const targetPx = 72;
        const mmRaw = targetPx / Math.max(1e-6, this.cam.scale);
        const niceSteps = [0.2, 0.5, 1, 2, 5, 10, 20, 50, 100];
        let stepMm = niceSteps[niceSteps.length - 1];
        for (let i = 0; i < niceSteps.length; i += 1) {
          if (niceSteps[i] >= mmRaw) {
            stepMm = niceSteps[i];
            break;
          }
        }
        const barPx = stepMm * this.cam.scale;
        if (barPx < 20 || barPx > cw * 0.45) return;
        const x = 12;
        const y = ch - 12;
        ctx.save();
        ctx.fillStyle = SUBSTRATE_STYLE.badgeBgDark;
        ctx.fillRect(x - 4, y - 18, Math.max(barPx + 10, 52), 22);
        ctx.strokeStyle = SUBSTRATE_STYLE.white;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.moveTo(x, y - 3);
        ctx.lineTo(x, y);
        ctx.lineTo(x + barPx, y);
        ctx.lineTo(x + barPx, y - 3);
        ctx.stroke();
        ctx.fillStyle = SUBSTRATE_STYLE.white;
        ctx.font = '11px Consolas, monospace';
        ctx.textAlign = 'left';
        ctx.textBaseline = 'bottom';
        ctx.fillText(stepMm + ' mm', x + 2, y - 4);
        ctx.restore();
      }

      render(canvasOrTarget, opts) {
        const o = opts || {};
        if (this._motion && (!this.overlay.hm || this._motion.previousElementSibling !== canvasOrTarget)) {
          this._motion.remove();
        }
        const theme = o.theme || {};
        let ctx = null;
        let dpr = 1;
        let cw = this.viewport.width;
        let ch = this.viewport.height;

        if (canvasOrTarget && typeof canvasOrTarget.getContext === 'function') {
          const canvas = canvasOrTarget;
          const parent = canvas.parentElement;
          const rect = parent && typeof parent.getBoundingClientRect === 'function'
            ? parent.getBoundingClientRect()
            : { width: o.width || canvas.width || cw, height: o.height || canvas.height || ch };
          cw = Math.max(200, Math.floor(rect.width || cw));
          ch = Math.max(60, Math.floor(rect.height || ch));
          dpr = (typeof window !== 'undefined' && window.devicePixelRatio) || 1;
          // Avoid copying multiple large HiDPI surfaces on each slider input.
          // The camera stays in CSS pixels. A settled solver sample uses full DPR.
          if (this.overlay.hm && this.overlay.hm.scrubbing) dpr = 1;
          if (canvas.width !== Math.floor(cw * dpr) || canvas.height !== Math.floor(ch * dpr)) {
            canvas.width = Math.floor(cw * dpr);
            canvas.height = Math.floor(ch * dpr);
          }
          ctx = canvas.getContext('2d');
          if (!ctx) return null;
          if (typeof ctx.setTransform === 'function') {
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
          }
        } else if (canvasOrTarget && canvasOrTarget.ctx) {
          ctx = canvasOrTarget.ctx;
          cw = Math.max(80, Math.floor(finiteOr(canvasOrTarget.width, cw)));
          ch = Math.max(80, Math.floor(finiteOr(canvasOrTarget.height, ch)));
        } else {
          return null;
        }

        const sizeChanged = cw !== this.viewport.width || ch !== this.viewport.height;
        // Keep the same world point centred when the shared camera changes panes.
        if (sizeChanged && !this.cam.isFitted) {
          this.cam.offsetX += (cw - this.viewport.width) / 2;
          this.cam.offsetY += (ch - this.viewport.height) / 2;
        }
        this.viewport.width = cw;
        this.viewport.height = ch;
        this.viewport.dpr = dpr;
        if (this.cam.isFitted) {
          this.fitToBoard(cw, ch, theme.paper && ch >= 260 && cw >= 400 ? 48 : undefined);
        }

        if (theme.paper) {
          const paper = ctx.createLinearGradient(0, 0, 0, ch);
          paper.addColorStop(0, theme.paper[0]);
          paper.addColorStop(1, theme.paper[1]);
          ctx.fillStyle = paper;
        } else {
          ctx.fillStyle = theme.bg || SUBSTRATE_STYLE.bg;
        }
        ctx.fillRect(0, 0, cw, ch);
        this._drawGrid(ctx, cw, ch, theme.grid || SUBSTRATE_STYLE.grid);

        if (!this.scene) return { width: cw, height: ch, hasScene: false };

        const copper = new Set(this.highlightEnabled.copper ? this.highlights.copperNets : []);
        const components = new Map();
        if (this.highlightEnabled.components) {
          for (const component of this.highlights.components) components.set(component.ref, component);
        }
        this._drawBoardBase(ctx, theme, copper, new Set(components.keys()));
        this._drawHeatmapOverlay(ctx);
        this._drawPadDrills(ctx);
        this._drawVias(ctx, copper, copper.size > 0);
        this._drawComponents(ctx, components);
        this._drawCopperSegmentHighlights(ctx);
        this._drawViaHighlights(ctx);
        this._drawModifiedPoints(ctx, theme);
        this._drawActiveTarget(ctx, theme);
        if (!theme.paper || (!this.cam.isFitted && ch >= 160)) this._drawScaleBar(ctx, cw, ch);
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

      bindInteractions(canvas, callbacks) {
        if (!canvas || typeof canvas.addEventListener !== 'function') {
          return () => {};
        }
        const cb = callbacks || {};
        let dragging = false;
        let moved = false;
        let lastX = 0;
        let lastY = 0;

        const onWheel = (ev) => {
          if (!this.scene) return;
          ev.preventDefault();
          const rect = canvas.getBoundingClientRect();
          const sx = ev.clientX - rect.left;
          const sy = ev.clientY - rect.top;
          const factor = ev.deltaY < 0 ? 1.18 : 1 / 1.18;
          this.zoomAt(sx, sy, factor);
          if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
            EpTelemetry.recordCanvasInteraction('pcb_2d', 'zoom');
          }
          if (typeof cb.onCameraChange === 'function') cb.onCameraChange(this.cam);
        };

        const onMouseDown = (ev) => {
          if (ev.button !== 0 || !this.scene) return;
          dragging = true;
          moved = false;
          lastX = ev.clientX;
          lastY = ev.clientY;
        };

        const onMouseMove = (ev) => {
          if (!dragging) return;
          const dx = ev.clientX - lastX;
          const dy = ev.clientY - lastY;
          if (!moved && Math.hypot(dx, dy) < DRAG_THRESHOLD_PX) return;
          moved = true;
          lastX = ev.clientX;
          lastY = ev.clientY;
          this.panBy(dx, dy);
          canvas.style.cursor = 'grabbing';
          if (typeof cb.onCameraChange === 'function') cb.onCameraChange(this.cam);
        };

        const endDrag = () => {
          if (!dragging) return;
          dragging = false;
          if (moved) {
            this._recentDragUntil = Date.now() + 180;
            canvas.style.cursor = 'crosshair';
            if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
              EpTelemetry.recordCanvasInteraction('pcb_2d', 'pan');
            }
          }
          moved = false;
        };

        const onDblClick = (ev) => {
          if (typeof cb.onDblClick === 'function') {
            const rect = canvas.getBoundingClientRect();
            const sx = ev.clientX - rect.left;
            const sy = ev.clientY - rect.top;
            const [xMm, yMm] = this.screenToWorld(sx, sy);
            cb.onDblClick({ px: sx, py: sy, xMm, yMm, event: ev });
          }
        };

        canvas.addEventListener('wheel', onWheel, { passive: false });
        canvas.addEventListener('mousedown', onMouseDown);
        window.addEventListener('mousemove', onMouseMove);
        window.addEventListener('mouseup', endDrag);
        canvas.addEventListener('dblclick', onDblClick);

        return () => {
          canvas.removeEventListener('wheel', onWheel);
          canvas.removeEventListener('mousedown', onMouseDown);
          window.removeEventListener('mousemove', onMouseMove);
          window.removeEventListener('mouseup', endDrag);
          canvas.removeEventListener('dblclick', onDblClick);
        };
      }
    }

    Engine.sampleScalar = sampleScalar;
    Engine.levelAt = levelAt;
    Engine.fieldTexture = fieldTexture;
    Engine.isoSegments = isoSegments;
    Engine.drawContours = drawContours;
    Engine.create = function create(opts) {
      return new Engine(opts);
    };

    if (typeof window !== 'undefined') {
      window.EprjPcbCanvasEngine = Engine;
    }
    if (typeof globalThis !== 'undefined') {
      globalThis.PcbCanvasEngine = Engine;
    }
    if (typeof module !== 'undefined' && module.exports) {
      module.exports = Engine;
    }

    return Engine;
  })();
