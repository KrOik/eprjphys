  // ===== 2D PCB Canvas Palette, Style, Layer Matching & Highlight Normalizers =====
  const PcbCanvasPalette = (() => {
    const DEFAULT_BBOX = [0, 0, 100, 80];
    const MIN_SCALE = 0.25;
    const MAX_SCALE = 140;
    const DRAG_THRESHOLD_PX = 4;
    // Extra board drawn past each viewport edge during a gesture, as a share of the viewport.
    const GESTURE_PADDING = 0.4;
    const NO_PADDING = Object.freeze({ left: 0, right: 0, top: 0, bottom: 0 });
    const MAX_MASK_READBACK_DIM = 512;
    const MAX_MASK_SAMPLE_CACHE = 6;
    const MAX_GRID_LINES = 4096;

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
        courtyard: 'rgba(' + cy[0] + ', ' + cy[1] + ', ' + cy[2] + ', 0.54)',
      };
    }

    const SUBSTRATE_STYLE = {
      bg: 'rgb(62, 69, 80)',
      grid: 'rgba(255, 255, 255, 0.09)',
      fr4Fill: 'rgb(54, 86, 74)',
      fr4OverlayFill: 'rgb(74, 84, 94)',
      fr4Edge: 'rgb(134, 214, 168)',
      cutoutEdge: 'rgb(112, 174, 142)',
      viaRing: 'rgb(224, 194, 116)',
      viaRingDim: 'rgba(176, 156, 104, 0.45)',
      viaDrill: 'rgb(40, 46, 54)',
      padDrill: 'rgb(40, 46, 54)',
      multiPad: 'rgba(196, 202, 210, 0.94)',
      multiPadDim: 'rgba(166, 172, 182, 0.82)',
      netHiRim: 'rgba(255, 255, 255, 0.82)',
      refText: 'rgba(242, 246, 252, 0.90)',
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
      badgeBgDark: 'rgba(28, 33, 42, 0.90)',
      badgeBgApplied: 'rgba(28, 82, 20, 0.92)',
      badgeBgChecked: 'rgba(10, 102, 204, 0.92)',
      white: 'rgb(255, 255, 255)',
      blackOverlay: 'rgba(0, 0, 0, 0.72)',
    };

    // High-contrast lifted sequential colormap for physics scalar overlays (voltage drop,
    // current density, temperature). Matches .legend-grad in ws_physics.css exactly so low
    // values remain clearly visible in cobalt/indigo instead of vanishing into dark purple/black.
    const PHYSICS_HEAT_STOPS = [
      [68, 104, 214],
      [98, 88, 216],
      [134, 72, 206],
      [168, 62, 180],
      [198, 62, 142],
      [224, 78, 102],
      [242, 112, 64],
      [250, 168, 48],
      [254, 244, 152],
    ];
    const VIRIDIS_STOPS = [
      [68, 1, 84],
      [72, 40, 120],
      [62, 74, 137],
      [49, 104, 142],
      [38, 130, 142],
      [31, 158, 137],
      [53, 183, 121],
      [109, 205, 89],
      [180, 222, 44],
      [253, 231, 37],
    ];
    const TURBO_STOPS = [
      [48, 18, 59],
      [65, 69, 171],
      [38, 140, 238],
      [27, 208, 213],
      [111, 241, 136],
      [206, 240, 56],
      [251, 185, 56],
      [238, 86, 17],
      [122, 4, 3],
    ];
    const GRAYSCALE_STOPS = [
      [44, 48, 56],
      [96, 102, 112],
      [148, 154, 164],
      [202, 208, 216],
      [248, 250, 252],
    ];
    const PHYSICS_SCALAR_MODES = new Set(['drop_mv', 'j_a_mm2', 'temp_c']);

    function sampleStopsRamp(stops, norm) {
      const t = Math.max(0, Math.min(1, Number.isFinite(norm) ? norm : 0));
      const scaled = t * (stops.length - 1);
      const idx = Math.min(stops.length - 2, Math.floor(scaled));
      const u = scaled - idx;
      const c0 = stops[idx];
      const c1 = stops[idx + 1];
      return [
        Math.round(c0[0] + (c1[0] - c0[0]) * u),
        Math.round(c0[1] + (c1[1] - c0[1]) * u),
        Math.round(c0[2] + (c1[2] - c0[2]) * u),
      ];
    }

    function samplePhysicsHeatRamp(norm) {
      return sampleStopsRamp(PHYSICS_HEAT_STOPS, norm);
    }

    function buildCssGradient(stops, angleExpr) {
      const angle = angleExpr || 'var(--legend-angle, 90deg)';
      const parts = stops.map((c) => 'rgb(' + c[0] + ', ' + c[1] + ', ' + c[2] + ')');
      return 'linear-gradient(' + angle + ', ' + parts.join(', ') + ')';
    }

    function createScalarPaletteEntry(id, label, stops, sampler) {
      const sample = typeof sampler === 'function'
        ? sampler
        : (norm) => sampleStopsRamp(stops, norm);
      return Object.freeze({
        id,
        label,
        stops,
        sample,
        cssGradient(angleExpr) {
          return buildCssGradient(stops, angleExpr);
        },
      });
    }

    const SCALAR_PALETTE_LIST = Object.freeze([
      createScalarPaletteEntry('physics_heat', '热力 (默认)', PHYSICS_HEAT_STOPS, samplePhysicsHeatRamp),
      createScalarPaletteEntry('viridis', 'Viridis', VIRIDIS_STOPS),
      createScalarPaletteEntry('turbo', 'Turbo', TURBO_STOPS),
      createScalarPaletteEntry('grayscale', '灰度', GRAYSCALE_STOPS),
    ]);

    const SCALAR_PALETTES = Object.freeze(
      Object.fromEntries(SCALAR_PALETTE_LIST.map((p) => [p.id, p])),
    );

    function getScalarPalette(id) {
      if (id && Object.prototype.hasOwnProperty.call(SCALAR_PALETTES, id)) {
        return SCALAR_PALETTES[id];
      }
      return SCALAR_PALETTES.physics_heat;
    }

    function listScalarPalettes() {
      return SCALAR_PALETTE_LIST;
    }

    function paletteCssGradient(id, angleExpr) {
      return getScalarPalette(id).cssGradient(angleExpr);
    }

    function resolveCanvasBackdrop(themeBg) {
      if (!themeBg) return SUBSTRATE_STYLE.bg;
      const rgb = parseAnyRgb(themeBg);
      if (rgb && (rgb[0] + rgb[1] + rgb[2]) / 3 < 42) {
        return SUBSTRATE_STYLE.bg;
      }
      return themeBg;
    }

    function resolveCanvasGrid(themeGrid) {
      if (!themeGrid) return SUBSTRATE_STYLE.grid;
      const rgb = parseAnyRgb(themeGrid);
      if (rgb && (rgb[0] + rgb[1] + rgb[2]) / 3 < 56) {
        return SUBSTRATE_STYLE.grid;
      }
      return themeGrid;
    }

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

    function layerMatches(itemLayer, activeLayer, fallbackLayer) {
      if (!itemLayer) return true;
      const eff = activeLayer || fallbackLayer || null;
      if (!eff) return true;
      const a = String(itemLayer).trim().toLowerCase();
      const b = String(eff).trim().toLowerCase();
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

    function normalizeViewOptions(opts) {
      const src = opts && typeof opts === 'object' ? opts : null;
      const profile = src && src.profile === 'gnd_field' ? 'gnd_field' : 'standard';
      const focusNet = src && src.focusNet ? String(src.focusNet).trim() : '';
      const showReferenceTraces = Boolean(src && src.showReferenceTraces);
      const showComponentOutlines = Boolean(src && src.showComponentOutlines);
      const suppressBaseVias = Boolean(src && src.suppressBaseVias);
      const hideCopper = Boolean(src && src.hideCopper);
      const suppressRefText = Boolean(src && src.suppressRefText);
      const rightInsetPx = Math.max(0, finiteOr(src && src.rightInsetPx, 0));
      let focusComponentRefs = null;
      let focusRefSet = null;
      let focusRefUpperSet = null;
      if (src && src.focusComponentRefs != null) {
        const rawList = Array.isArray(src.focusComponentRefs)
          ? src.focusComponentRefs
          : (src.focusComponentRefs instanceof Set ? Array.from(src.focusComponentRefs) : []);
        const cleaned = Array.from(
          new Set(rawList.map((r) => String(r || '').trim()).filter(Boolean)),
        ).sort();
        focusComponentRefs = cleaned;
        focusRefSet = new Set(cleaned);
        focusRefUpperSet = new Set(cleaned.map((r) => r.toUpperCase()));
      }
      const baseKey = [
        profile,
        focusNet,
        showReferenceTraces ? '1' : '0',
        showComponentOutlines ? '1' : '0',
        suppressBaseVias ? '1' : '0',
        focusComponentRefs ? focusComponentRefs.join(',') : '',
      ].join('|');
      const _key = (hideCopper || suppressRefText || rightInsetPx > 0)
        ? baseKey + '|' + (hideCopper ? '1' : '0') + '|' + (suppressRefText ? '1' : '0') + '|' + Math.round(rightInsetPx)
        : baseKey;
      return {
        profile,
        focusNet,
        focusNetUpper: focusNet.toUpperCase(),
        showReferenceTraces,
        showComponentOutlines,
        focusComponentRefs,
        focusRefSet,
        focusRefUpperSet,
        suppressBaseVias,
        hideCopper,
        suppressRefText,
        rightInsetPx,
        _key,
      };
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
                return {
                  ref: String(c.ref).trim(),
                  label: String(c.label || c.ref).trim(),
                  color: c.color || null,
                  fillColor: c.fillColor || null,
                  textColor: c.textColor || null,
                  active: Boolean(c.active),
                  priority: finiteOr(c.priority, 0),
                  wMm: c.wMm != null ? finiteOr(c.wMm, null) : null,
                  hMm: c.hMm != null ? finiteOr(c.hMm, null) : null,
                  heatsink: c.heatsink && typeof c.heatsink === 'object' ? c.heatsink : null,
                };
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

    const api = {
      DEFAULT_BBOX,
      MIN_SCALE,
      MAX_SCALE,
      DRAG_THRESHOLD_PX,
      GESTURE_PADDING,
      NO_PADDING,
      MAX_MASK_READBACK_DIM,
      MAX_MASK_SAMPLE_CACHE,
      MAX_GRID_LINES,
      EDA_DEFAULT_RGB,
      SUBSTRATE_STYLE,
      PHYSICS_HEAT_STOPS,
      PHYSICS_SCALAR_MODES,
      SCALAR_PALETTES,
      parseAnyRgb,
      mixRgb,
      buildDynamicLayerPalette,
      sampleStopsRamp,
      samplePhysicsHeatRamp,
      getScalarPalette,
      listScalarPalettes,
      paletteCssGradient,
      resolveCanvasBackdrop,
      resolveCanvasGrid,
      classifyLayerKind,
      layerMatches,
      finiteOr,
      normalizeViewOptions,
      pointInRing,
      normalizeHighlights,
    };

    if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
      Object.assign(globalThis, { PcbCanvasPalette: api });
    }
    if (typeof module !== 'undefined' && module.exports) {
      Object.assign(module, { exports: api });
    }
    return api;
  })();
