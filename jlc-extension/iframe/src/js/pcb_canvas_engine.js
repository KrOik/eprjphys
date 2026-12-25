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
    const PHYSICS_SCALAR_MODES = new Set(['drop_mv', 'j_a_mm2', 'temp_c']);

    function samplePhysicsHeatRamp(norm) {
      const t = Math.max(0, Math.min(1, Number.isFinite(norm) ? norm : 0));
      const scaled = t * (PHYSICS_HEAT_STOPS.length - 1);
      const idx = Math.min(PHYSICS_HEAT_STOPS.length - 2, Math.floor(scaled));
      const u = scaled - idx;
      const c0 = PHYSICS_HEAT_STOPS[idx];
      const c1 = PHYSICS_HEAT_STOPS[idx + 1];
      return [
        Math.round(c0[0] + (c1[0] - c0[0]) * u),
        Math.round(c0[1] + (c1[1] - c0[1]) * u),
        Math.round(c0[2] + (c1[2] - c0[2]) * u),
      ];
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
    const textureBuffers = new WeakMap();
    const MAX_MASK_READBACK_DIM = 512;
    const MAX_MASK_SAMPLE_CACHE = 6;
    const MAX_GRID_LINES = 4096;
    function fieldTexture(hm, values, min, max, ramp, vectorMask, reuse, maxCap) {
      const { nx, ny } = hm;
      // While dragging, streaming, or zoomed out use a bounded intermediate texture with
      // the same cell centres and bilinear weights so EasyEDA's main thread never stalls.
      const defaultCap = hm.scrubbing ? 320 : (hm.streaming || hm.interactive ? 512 : 768);
      const cap = (Number.isFinite(maxCap) && maxCap > 0) ? Math.min(defaultCap, maxCap) : defaultCap;
      const maxGrid = Math.max(1, nx, ny);
      let outW;
      let outH;
      if (maxGrid > cap) {
        const shrink = cap / maxGrid;
        outW = Math.max(1, Math.round(nx * shrink));
        outH = Math.max(1, Math.round(ny * shrink));
      } else {
        const maxFactor = cap <= 384 ? 4 : (maxGrid <= 32 ? 12 : 8);
        const factor = Math.max(1, Math.min(maxFactor, Math.floor(cap / maxGrid)));
        outW = nx * factor;
        outH = ny * factor;
      }
      const stepX = nx / outW;
      const stepY = ny / outH;
      const off = reuse || document.createElement('canvas');
      if (off.width !== outW) off.width = outW;
      if (off.height !== outH) off.height = outH;
      const ctx = off.getContext('2d');
      // The sweep changes values, not the ramp or the texture dimensions.
      let buffer = textureBuffers.get(off);
      if (!buffer || buffer.width !== off.width || buffer.height !== off.height || buffer.ramp !== ramp) {
        buffer = {
          width: off.width, height: off.height, ramp,
          img: ctx.createImageData(off.width, off.height),
          lut: Array.from({ length: 1025 }, (_, i) => ramp(i / 1024)),
        };
        textureBuffers.set(off, buffer);
      } else {
        // Missing cells must stay transparent when changing layers or boards.
        buffer.img.data.fill(0);
      }
      const { img, lut } = buffer;
      const log = hm.logScale && min > 0;
      const scale = max > min ? 1024 / (log ? Math.log(max / min) : max - min) : 0;
      for (let py = 0; py < off.height; py++) {
        const y = (py + 0.5) * stepY - 0.5;
        const ry = Math.max(0, Math.min(ny - 1, Math.round(y)));
        let k = (off.height - 1 - py) * off.width * 4;
        for (let px = 0; px < off.width; px++, k += 4) {
          const x = (px + 0.5) * stepX - 0.5;
          const rx = Math.max(0, Math.min(nx - 1, Math.round(x)));
          if (!vectorMask && !Number.isFinite(values[ry * nx + rx])) continue;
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
    // determinant for ambiguous cases. A contour never bridges a missing corner,
    // skips negligible-gradient cells, and prunes tiny isolated pad-edge stubs.
    function isoSegments(values, nx, ny, level, minGrad) {
      const raw = [];
      const gradFloor = Number.isFinite(minGrad) && minGrad > 0 ? minGrad : 0;
      for (let y = 0; y < ny - 1; y++) {
        for (let x = 0; x < nx - 1; x++) {
          const i = y * nx + x;
          const a = values[i], b = values[i + 1], c = values[i + nx + 1], d = values[i + nx];
          if (!Number.isFinite(a) || !Number.isFinite(b) || !Number.isFinite(c) || !Number.isFinite(d)) continue;
          const lo = Math.min(a, b, c, d);
          const hi = Math.max(a, b, c, d);
          if (level < lo || level > hi || (hi - lo) <= gradFloor) continue;
          const edges = [];
          if ((a >= level) !== (b >= level)) edges.push([x + (level - a) / (b - a), y]);
          if ((b >= level) !== (c >= level)) edges.push([x + 1, y + (level - b) / (c - b)]);
          if ((d >= level) !== (c >= level)) edges.push([x + (level - d) / (c - d), y + 1]);
          if ((a >= level) !== (d >= level)) edges.push([x, y + (level - a) / (d - a)]);
          if (edges.length === 4 && (a - level) * (c - level) < (b - level) * (d - level)) {
            edges.push(edges.shift());
          }
          for (let j = 0; j < edges.length; j += 2) {
            const p0 = edges[j], p1 = edges[j + 1];
            const len = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]);
            if (len > 1e-4) raw.push([p0[0], p0[1], p1[0], p1[1], len]);
          }
        }
      }
      if (raw.length === 0) return [];
      if (nx <= 4 || ny <= 4 || !(gradFloor > 0)) {
        const direct = [];
        for (let i = 0; i < raw.length; i++) {
          const s = raw[i];
          direct.push(s[0], s[1], s[2], s[3]);
        }
        return direct;
      }

      // Group connected segments into chains and prune tiny isolated 1-2 segment noise fragments
      const keyOf = (px, py) => Math.round(px * 512) + ',' + Math.round(py * 512);
      const adj = new Map();
      const addAdj = (k, idx) => {
        let bucket = adj.get(k);
        if (!bucket) { bucket = []; adj.set(k, bucket); }
        bucket.push(idx);
      };
      for (let idx = 0; idx < raw.length; idx++) {
        addAdj(keyOf(raw[idx][0], raw[idx][1]), idx);
        addAdj(keyOf(raw[idx][2], raw[idx][3]), idx);
      }

      const visited = new Uint8Array(raw.length);
      const lines = [];
      for (let idx = 0; idx < raw.length; idx++) {
        if (visited[idx]) continue;
        const comp = [];
        const stack = [idx];
        visited[idx] = 1;
        let totalLen = 0;
        while (stack.length) {
          const cur = stack.pop();
          const seg = raw[cur];
          comp.push(cur);
          totalLen += seg[4];
          const k0 = keyOf(seg[0], seg[1]);
          const k1 = keyOf(seg[2], seg[3]);
          for (const nb of (adj.get(k0) || [])) {
            if (!visited[nb]) { visited[nb] = 1; stack.push(nb); }
          }
          for (const nb of (adj.get(k1) || [])) {
            if (!visited[nb]) { visited[nb] = 1; stack.push(nb); }
          }
        }
        // Keep meaningful contours (>= 3 segments or total length >= 2.2 grid cells)
        if (comp.length >= 3 || totalLen >= 2.2) {
          for (let c = 0; c < comp.length; c++) {
            const s = raw[comp[c]];
            lines.push(s[0], s[1], s[2], s[3]);
          }
        }
      }
      return lines;
    }

    function drawContours(ctx, hm, values, min, max, left, bottom, width, height) {
      if (!(max > min)) return;
      const sx = width / hm.nx, sy = height / hm.ny;
      const minGrad = (max - min) * 1e-4;
      ctx.save();
      ctx.beginPath();
      for (let n = 1; n < 8; n++) {
        const lines = isoSegments(values, hm.nx, hm.ny, levelAt(min, max, hm.logScale, n / 8), minGrad);
        for (let i = 0; i < lines.length; i += 4) {
          ctx.moveTo(left + (lines[i] + 0.5) * sx, bottom - (lines[i + 1] + 0.5) * sy);
          ctx.lineTo(left + (lines[i + 2] + 0.5) * sx, bottom - (lines[i + 3] + 0.5) * sy);
        }
      }
      ctx.lineJoin = 'round';
      ctx.lineWidth = 2;
      ctx.strokeStyle = hm.cells ? 'rgba(255,255,255,0.66)' : 'rgba(12,18,28,0.58)';
      ctx.stroke();
      ctx.lineWidth = 0.9;
      ctx.strokeStyle = hm.cells ? 'rgba(10,29,47,0.74)' : 'rgba(255,255,255,0.94)';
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
        this.highlightEnabled = {
          modifiedPoints: true,
          components: true,
          copper: true,
          vias: true,
        };
        this.activeTarget = null;
        this.patchHitboxes = [];
        this.componentHitboxes = [];
        this._recentDragUntil = 0;
        this._pulsePhase = 0;
        this.edaLayerColors = { byName: {}, byId: {} };
        this._layerPaletteCache = new Map();
        this._copperLayerOrder = [];
        this._layerBuckets = null;
        this._layerBucketOrder = [];
        this._bucketStamp = null;
        this._compByRef = new Map();
        this.viewOptions = normalizeViewOptions(null);
        this._interacting = false;
        this._boardBaseMeta = null;
        this._fieldSurfaceMeta = null;
        this._overlayTexCap = 0;
        this._maskSample = null;
        this._maskSampleCache = new Map();
        this._maskReadbackCanvas = null;
        this._maskPixels = null;
        this._maskPixelsKey = null;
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
        this._maskSample = null;
        this._maskPixels = null;
        this._maskPixelsKey = null;
        if (this._maskSampleCache) this._maskSampleCache.clear();
        this.overlay.offscreen = null;
        this._overlayTexCap = 0;
        this.scene = scene && typeof scene === 'object' ? scene : null;
        this._copperLayerOrder = (this.scene && Array.isArray(this.scene.layers))
          ? this.scene.layers.map((layer) => layer && layer.name).filter(Boolean)
          : [];
        this._layerPaletteCache.clear();
        this._boardBaseKey = null;
        this._boardBaseMeta = null;
        this._fieldSurfaceMeta = null;
        this._buildLayerBuckets();
        const o = opts || {};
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
          this.viewOptions = next;
          this._boardBaseKey = null;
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
        }));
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
          for (let k = 0; k < idxs.length; k += 1) buckets[idxs[k]].pours.push(p);
        }

        const traces = Array.isArray(sc.traces) ? sc.traces : [];
        for (let i = 0; i < traces.length; i += 1) {
          const tr = traces[i];
          if (!tr) continue;
          const idxs = resolveIndicesForLayer(tr.layer);
          for (let k = 0; k < idxs.length; k += 1) buckets[idxs[k]].traces.push(tr);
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
          for (let k = 0; k < idxs.length; k += 1) buckets[idxs[k]].vias.push(v);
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
          // Unknown layer name explicitly requested on a multi-layer board -> empty bucket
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
          this._boardBaseKey = null;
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
        if (!overlayOpts || !overlayOpts.hm) {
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
          this.overlay.offscreen = null;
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
      }

      _padInFrustum(p, frustum) {
        if (!frustum || !p) return true;
        if (p.copper && p.copper.length) {
          if (!p._bbox) {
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
          }
          if (p._bbox) {
            const b = p._bbox;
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
      }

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

        // 1. Check vias first (compact targets)
        const vias = bucket ? bucket.vias : (Array.isArray(this.scene.vias) ? this.scene.vias : []);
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

        // 2. Check pads
        const pads = bucket ? bucket.pads : (Array.isArray(this.scene.pads) ? this.scene.pads : []);
        for (let i = 0; i < pads.length; i += 1) {
          const p = pads[i];
          if (!bucket && !this._matchLayer(p.layer, effLayer)) continue;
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
        const comps = bucket ? bucket.activeComponents : (Array.isArray(this.scene.components) ? this.scene.components : []);
        let bestComp = null;
        let bestArea = Infinity;
        for (let i = 0; i < comps.length; i += 1) {
          const c = comps[i];
          if (!bucket && !this._matchLayer(c.layer, effLayer)) continue;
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

      getRenderQuality() {
        return Object.assign({}, this._activeLod);
      }

      _computeReprojectRect(meta) {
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
        // Only reuse the cached bitmap when no previously-clipped board region is now exposed.
        const tol = 2;
        if (dx > visLeft + tol || dx + dw < visRight - tol || dy > visTop + tol || dy + dh < visBottom - tol) {
          return null;
        }
        return [dx, dy, dw, dh];
      }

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
      }

      _pourInFrustum(pour, frustum) {
        if (!frustum || !pour) return true;
        if (pour._bbox === undefined) {
          pour._bbox = this._ringBbox(pour.ext);
        }
        const b = pour._bbox;
        if (!b) return true;
        return b[2] >= frustum.minX && b[0] <= frustum.maxX && b[3] >= frustum.minY && b[1] <= frustum.maxY;
      }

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
      }

      _rulerMetrics() {
        const unit = typeof getActiveDesignRules === 'function' && getActiveDesignRules().rulerUnit === 'mil' ? 'mil' : 'mm';
        const mmPerUnit = unit === 'mil' ? 0.0254 : 1;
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
      }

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

      _isHeatmapOverlayActive() {
        const ov = this.overlay;
        const effLayer = this._effectiveLayer();
        return Boolean(
          ov && ov.visible && ov.hm && ov.fieldArr && this.scene
          && this._matchLayer(ov.hm.layer, effLayer)
        );
      }

      _buildOverlayOffscreen() {
        const ov = this.overlay;
        if (!ov.hm || !ov.hm.nx || !ov.hm.ny || !ov.fieldArr || typeof document === 'undefined') return null;
        const isStreaming = Boolean(ov.hm.streaming || ov.hm.interactive || this._interacting);
        const lodCap = this._activeLod ? this._activeLod.heatmapCap : 768;
        const targetCap = ov.hm.scrubbing
          ? 320
          : (isStreaming ? Math.min(lodCap, 512) : Math.min(lodCap, 768));
        if (!ov.offscreen || this._overlayTexCap !== targetCap) {
          const usePhysicsRamp = !ov.hm.cells && PHYSICS_SCALAR_MODES.has(ov.mode);
          const ramp = usePhysicsRamp
            ? samplePhysicsHeatRamp
            : (ov.colorRamp || samplePhysicsHeatRamp);
          ov.offscreen = fieldTexture(ov.hm, ov.fieldArr, ov.vmin, ov.vmax, ramp,
            !this.scene.gridOnly, this._texture, targetCap);
          this._texture = ov.offscreen;
          this._overlayTexCap = targetCap;
        }
        return ov.offscreen;
      }

      // Union same-net primitives separately so overlaps do not XOR. Keep the
      // resulting DPR mask intact for the transparent particle layer as well.
      getCopperMask() {
        if (!this.scene || this.scene.gridOnly) return null;
        const { width, height, dpr } = this.viewport;
        const { net, hm } = this.overlay;
        const effLayer = this._effectiveLayer();
        const clearance = !hm || hm.antipad_mm === undefined ? 0.1 : hm.antipad_mm;
        const lod = this._activeLod;
        const lodTier = lod ? lod.tier : 'detail';
        const key = JSON.stringify([width, height, dpr, this.cam.scale, this.cam.offsetX,
          this.cam.offsetY, effLayer, net, clearance, lodTier]);
        if (key === this._maskKey) return this._hmMaskCanvas;
        const mask = this._hmMaskCanvas || document.createElement('canvas');
        mask.width = Math.max(1, Math.floor(width * dpr));
        mask.height = Math.max(1, Math.floor(height * dpr));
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

        const pours = bucket ? bucket.pours : (this.scene.pours || []);
        for (let i = 0; i < pours.length; i += 1) {
          const p = pours[i];
          if ((!bucket && !this._matchLayer(p.layer, effLayer)) || !matchNet(p.net)) continue;
          if (!this._pourInFrustum(p, frustum)) continue;
          this._tracePour(ctx, p, frustum);
          ctx.fill('evenodd');
        }

        // Batch same-net traces by width into minimal stroke calls
        const traces = bucket ? bucket.traces : (this.scene.traces || []);
        const maskTraces = [];
        for (let i = 0; i < traces.length; i += 1) {
          const tr = traces[i];
          if ((!bucket && !this._matchLayer(tr.layer, effLayer)) || !matchNet(tr.net)) continue;
          maskTraces.push(tr);
        }
        this._strokeTracesBatched(ctx, maskTraces, null);

        const pads = bucket ? bucket.pads : (this.scene.pads || []);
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

        const vias = bucket ? bucket.vias : (this.scene.vias || []);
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

        this._hmMaskCanvas = mask;
        this._maskSample = null;
        this._maskPixels = null;
        this._maskPixelsKey = null;
        this._maskKey = key;
        return mask;
      }

      // Downsample the HiDPI copper mask onto a bounded software-backed (<= 512 px)
      // canvas before calling getImageData so EasyEDA's Electron GPU process never
      // stalls on full-HiDPI readbacks, and cache per board/layer/camera key.
      copperMaskSample() {
        const mask = this.getCopperMask();
        if (!mask) return null;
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
        // Preserve full-mask coordinate indexing for legacy callers (e.g. pcb_viewport.js)
        // while keeping the underlying readback buffer strictly capped at <= 512x512.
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

      // Cache the parsed vector stack independently of the scalar field. The
      // exact same geometry, highlight sets and camera feed every result mode.
      // During active pan/zoom, reproject the cached bitmap in O(1) when covered,
      // then rebuild at the settled zoom tier once the gesture stops.
      _drawBoardBase(ctx, theme, copper, components) {
        const effLayer = this._effectiveLayer();
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        const hideCopper = Boolean(this.viewOptions && this.viewOptions.hideCopper);
        const anyOverlayActive = this._isHeatmapOverlayActive();
        const overlayActive = !theme.paper && anyOverlayActive;
        const outlineField = Boolean(overlayActive && this.overlay && this.overlay.maskMode === 'outline');
        const substratePalette = theme.paper
          ? theme
          : (overlayActive ? { bg: SUBSTRATE_STYLE.fr4OverlayFill, edge: SUBSTRATE_STYLE.fr4Edge } : null);
        const draw = target => {
          this._drawSubstrate(target, substratePalette);
          if (hideCopper) return;
          target.save();
          if (!isGndProfile) {
            if (theme.paper) {
              target.globalAlpha = 0.22;
            } else if (outlineField) {
              target.globalAlpha = 0.72;
            } else if (overlayActive) {
              // Soften underlying copper layers while physics heatmap overlay is active
              // so voltage-drop / current-density / thermal fields stand out clearly.
              target.globalAlpha = 0.42;
            }
          }
          this._drawPours(target, copper, copper.size > 0);
          this._drawTraces(target, copper, copper.size > 0);
          this._drawPads(target, components, copper, copper.size > 0);
          target.restore();
        };
        if (typeof document === 'undefined') return draw(ctx);
        const { width, height, dpr } = this.viewport;
        const lod = this._activeLod;
        const baseDpr = lod ? lod.baseDpr : dpr;
        const lodTier = lod ? lod.tier : 'detail';
        const voKey = this.viewOptions ? this.viewOptions._key : 'standard';
        const staticKey = JSON.stringify([effLayer, anyOverlayActive, outlineField, Boolean(theme.paper),
          theme.bg, theme.edge, voKey, [...copper], [...components]]);

        // Fast-path during active wheel-zoom / pan: GPU-reproject cached board bitmap in <1ms
        if (this._interacting && this._boardBase && this._boardBaseMeta && this._boardBaseMeta.staticKey === staticKey) {
          const rect = this._computeReprojectRect(this._boardBaseMeta);
          if (rect) {
            ctx.save();
            ctx.imageSmoothingEnabled = true;
            ctx.drawImage(this._boardBase, rect[0], rect[1], rect[2], rect[3]);
            ctx.restore();
            return;
          }
        }

        const key = JSON.stringify([width, height, baseDpr, lodTier, this.cam.scale, this.cam.offsetX, this.cam.offsetY, staticKey]);
        const base = this._boardBase || (this._boardBase = document.createElement('canvas'));
        if (this._boardBaseKey !== key) {
          base.width = Math.max(1, Math.floor(width * baseDpr));
          base.height = Math.max(1, Math.floor(height * baseDpr));
          const bg = base.getContext('2d');
          bg.setTransform(baseDpr, 0, 0, baseDpr, 0, 0);
          draw(bg);
          this._boardBaseKey = key;
          this._boardBaseMeta = {
            staticKey,
            scale: this.cam.scale,
            offsetX: this.cam.offsetX,
            offsetY: this.cam.offsetY,
            width,
            height,
            baseDpr,
            tier: lodTier,
          };
        }
        ctx.save();
        ctx.imageSmoothingEnabled = baseDpr < dpr;
        ctx.drawImage(base, 0, 0, width, height);
        ctx.restore();
      }

      // The browser composites transient marks against the stationary board.
      // This layer has no camera, interaction handlers or geometry of its own.
      paintMotion(paint, canvas) {
        if (!paint) {
          if (this._motion && this._motion.previousElementSibling === canvas) this._motion.remove();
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

      _drawHeatmapOverlay(ctx) {
        const ov = this.overlay, hm = ov.hm;
        const effLayer = this._effectiveLayer();
        if (!ov.visible || !hm || !ov.fieldArr || !this.scene || !this._matchLayer(hm.layer, effLayer)) return;
        const isOutlineMask = ov.maskMode === 'outline';
        const overlayStaticKey = isOutlineMask
          ? JSON.stringify([ov.cacheKey, ov.net, Boolean(ov.contours), effLayer, 'outline', finiteOr(ov.opacity, 0.78)])
          : JSON.stringify([ov.cacheKey, ov.net, Boolean(ov.contours), effLayer]);
        if (this._interacting && this._fieldSurface && this._fieldSurfaceMeta && this._fieldSurfaceMeta.staticKey === overlayStaticKey) {
          const rect = this._computeReprojectRect(this._fieldSurfaceMeta);
          if (rect) {
            ctx.save();
            ctx.globalAlpha = isOutlineMask ? 1 : Math.max(0.92, finiteOr(ov.opacity, 0.92));
            ctx.imageSmoothingEnabled = true;
            ctx.drawImage(this._fieldSurface, rect[0], rect[1], rect[2], rect[3]);
            ctx.restore();
            return;
          }
        }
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
        const sw = Math.max(1, Math.floor(width * dpr));
        const sh = Math.max(1, Math.floor(height * dpr));
        if (surface.width !== sw) surface.width = sw;
        if (surface.height !== sh) surface.height = sh;
        const field = surface.getContext('2d');
        field.clearRect(0, 0, surface.width, surface.height);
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
            field.globalAlpha = 0.88;
            drawContours(field, hm, ov.fieldArr, ov.vmin, ov.vmax, x, bottom, w, h);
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

          this._fieldSurfaceMeta = {
            staticKey: overlayStaticKey,
            scale: this.cam.scale,
            offsetX: this.cam.offsetX,
            offsetY: this.cam.offsetY,
            width,
            height,
          };
          ctx.save();
          ctx.globalAlpha = 1;
          ctx.drawImage(surface, 0, 0, width, height);
          ctx.restore();
          return;
        }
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
        this._fieldSurfaceMeta = {
          staticKey: overlayStaticKey,
          scale: this.cam.scale,
          offsetX: this.cam.offsetX,
          offsetY: this.cam.offsetY,
          width,
          height,
        };
        ctx.save();
        ctx.globalAlpha = Math.max(0.92, finiteOr(ov.opacity, 0.92));
        ctx.drawImage(surface, 0, 0, width, height);
        ctx.restore();
      }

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
      }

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
      }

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
      }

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
      }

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
      }

      _drawTraces(ctx, activeCopperSet, hasCopperDim) {
        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const traces = bucket ? bucket.traces : (this.scene && Array.isArray(this.scene.traces) ? this.scene.traces : []);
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
        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const pads = bucket ? bucket.pads : (this.scene && Array.isArray(this.scene.pads) ? this.scene.pads : []);
        if (pads.length === 0) return;

        const frustum = this._getWorldFrustum(16);
        const lod = this._activeLod;
        const minPadPx = lod ? lod.minPadPx : 0;
        const padRectThresh = lod ? lod.padRectThresholdPx : 1.8;
        const bbox = this.getBoardBbox();
        const minX = bbox[0];
        const maxY = bbox[3];
        const ox = this.cam.offsetX;
        const oy = this.cam.offsetY;
        const scale = this.cam.scale;

        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        if (isGndProfile) {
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
          if (!bucket && !this._matchLayer(p.layer, effLayer)) continue;
          if (!this._padInFrustum(p, frustum)) continue;
          const isTht = p.drill > 0;
          const isCompHi = hiCompSet.has(p.ref);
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
      }

      _drawPadDrills(ctx) {
        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const drillPads = bucket ? bucket.drillPads : (this.scene && Array.isArray(this.scene.pads) ? this.scene.pads : []);
        if (drillPads.length === 0) return;

        const frustum = this._getWorldFrustum(16);
        const lod = this._activeLod;
        const minDrillR = lod ? lod.minViaDrillR : 0.3;
        const bbox = this.getBoardBbox();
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
      }

      _drawVias(ctx, activeCopperSet, hasCopperDim) {
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';
        if (isGndProfile && this.viewOptions.suppressBaseVias) return;

        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const vias = bucket ? bucket.vias : (this.scene && Array.isArray(this.scene.vias) ? this.scene.vias : []);
        if (vias.length === 0) return;
        const bbox = this.getBoardBbox();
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
        paintDisks(normalRings, hasCopperDim ? SUBSTRATE_STYLE.viaRingDim : SUBSTRATE_STYLE.viaRing);
        paintDisks(hiRings, SUBSTRATE_STYLE.copperHi);
        paintDisks(drills, SUBSTRATE_STYLE.viaDrill);
        ctx.restore();
      }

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

        const overlaps = (a, b, pad) => (
          a[0] < b[0] + b[2] + pad &&
          a[0] + a[2] + pad > b[0] &&
          a[1] < b[1] + b[3] + pad &&
          a[1] + a[3] + pad > b[1]
        );

        const courtyardBoxes = hiTagItems.map((it) => [
          it.cx - it.hw, it.cy - it.hh, it.hw * 2, it.hh * 2, it.c.ref,
        ]);

        const order = hiTagItems.slice().sort((a, b) =>
          Number(Boolean(b.hi.active)) - Number(Boolean(a.hi.active))
          || ((b.hi.priority || 0) - (a.hi.priority || 0)),
        );

        ctx.font = 'bold 11px Consolas, monospace';
        const placed = [];
        for (let idx = 0; idx < order.length; idx += 1) {
          const it = order[idx];
          const tag = it.hi.label || it.c.ref;
          const tw = Math.ceil(ctx.measureText(tag).width) + 8;
          it.tag = tag;
          it.tw = tw;
          it.th = th;
          const { cx, cy, hw, hh } = it;
          const candidates = [
            [cx - tw * 0.5, cy - hh - th - 2],
            [cx - tw * 0.5, cy + hh + 3],
            [cx + hw + 5, cy - th * 0.5],
            [cx - hw - tw - 5, cy - th * 0.5],
            [cx + hw + 4, cy - hh - th - 2],
            [cx - hw - tw - 4, cy - hh - th - 2],
            [cx + hw + 4, cy + hh + 2],
            [cx - hw - tw - 4, cy + hh + 2],
            [cx - tw * 0.5, cy - hh - th - 20],
            [cx - tw * 0.5, cy + hh + 20],
          ];
          let bestRect = null;
          let bestScore = Infinity;
          const clampX = (v) => Math.max(minBx, Math.min(Math.max(minBx, maxBx - tw), Math.round(v)));
          const clampY = (v) => Math.max(minBy, Math.min(Math.max(minBy, maxBy - th), Math.round(v)));
          for (let k = 0; k < candidates.length; k += 1) {
            const rawX = candidates[k][0];
            const rawY = candidates[k][1];
            const bx = clampX(rawX);
            const by = clampY(rawY);
            const cand = [bx, by, tw, th];
            let collidesTag = false;
            for (let p = 0; p < placed.length; p += 1) {
              if (overlaps(cand, placed[p], 3)) {
                collidesTag = true;
                break;
              }
            }
            if (collidesTag) continue;
            let score = k * 2.0 + Math.hypot(bx - rawX, by - rawY) * 0.35;
            for (let j = 0; j < courtyardBoxes.length; j += 1) {
              const cb = courtyardBoxes[j];
              if (overlaps(cand, cb, 1)) {
                score += cb[4] === it.c.ref ? 50 : 95;
              }
            }
            if (score < bestScore) {
              bestScore = score;
              bestRect = cand;
              if (score < 0.5) break;
            }
          }
          if (!bestRect) {
            bestRect = [clampX(cx - tw * 0.5), clampY(cy - hh - th - 2), tw, th];
          }
          placed.push(bestRect);
          it.badgeRect = bestRect;
        }

        const paintOrder = hiTagItems.slice().sort((a, b) =>
          Number(Boolean(a.hi.active)) - Number(Boolean(b.hi.active)),
        );
        ctx.font = 'bold 11px Consolas, monospace';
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
      }

      _drawComponents(ctx, hiCompMap) {
        this.componentHitboxes = [];
        const effLayer = this._effectiveLayer();
        const bucket = this._getLayerBucket(effLayer);
        const scale = this.cam.scale;
        const frustum = this._getWorldFrustum(24);
        const isGndProfile = this.viewOptions && this.viewOptions.profile === 'gnd_field';

        if (isGndProfile) {
          const activeComps = bucket
            ? bucket.activeComponents
            : (this.scene && Array.isArray(this.scene.components) ? this.scene.components : []);
          if (activeComps.length === 0) return;
          const wantOutlines = Boolean(this.viewOptions.showComponentOutlines);
          const hasFocusRefs = Boolean(
            (this.viewOptions.focusRefSet && this.viewOptions.focusRefSet.size > 0)
            || (hiCompMap && hiCompMap.size > 0),
          );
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
            const hi = hiCompMap ? hiCompMap.get(c.ref) : null;
            const isFocus = Boolean(hi || this._isFocusComponentRef(c.ref));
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
              const strokeCol = (hi && hi.color) || focusStroke;
              ctx.fillStyle = focusFill;
              ctx.fillRect(-bw * 0.5, -bh * 0.5, bw, bh);
              ctx.strokeStyle = strokeCol;
              ctx.lineWidth = 1.35;
              ctx.strokeRect(-bw * 0.5, -bh * 0.5, bw, bh);
            } else {
              ctx.strokeStyle = mutedStroke;
              ctx.lineWidth = 0.85;
              ctx.strokeRect(-bw * 0.5, -bh * 0.5, bw, bh);
            }
            ctx.restore();

            if (isFocus && c.ref) {
              const tag = (hi && hi.label) || c.ref;
              const strokeCol = (hi && hi.color) || focusStroke;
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

        let comps = bucket
          ? bucket.components
          : (this.scene && Array.isArray(this.scene.components) ? this.scene.components : []);
        if (bucket && hiCompMap && hiCompMap.size > 0) {
          const extra = [];
          for (const ref of hiCompMap.keys()) {
            const c = this._compByRef.get(ref);
            if (c && !comps.includes(c)) extra.push(c);
          }
          if (extra.length > 0) comps = comps.concat(extra);
        }
        if (comps.length === 0) return;
        const pal = this._getLayerPalette(effLayer);
        const lod = this._activeLod;
        const compGraphicMinPx = lod ? lod.compGraphicMinPx : 0;
        const hideCopper = Boolean(this.viewOptions && this.viewOptions.hideCopper);
        const suppressRefText = Boolean(this.viewOptions && this.viewOptions.suppressRefText);
        const batchedGraphics = new Map();
        const hiTagItems = [];

        ctx.save();
        for (let i = 0; i < comps.length; i += 1) {
          const c = comps[i];
          if (!this._compInFrustum(c, frustum)) continue;
          const hi = hiCompMap.get(c.ref);
          if (hideCopper && !hi) continue;
          const isActive = this._matchLayer(c.layer, effLayer);
          const rawBw = finiteOr(c.w || (hi && hi.wMm), 0) * scale;
          const rawBh = finiteOr(c.h || (hi && hi.hMm), 0) * scale;
          const maxDim = Math.max(rawBw, rawBh);
          const skipTinyGraphics = !hi && compGraphicMinPx > 0 && maxDim < compGraphicMinPx;
          let hasGraphics = false;
          if (!hideCopper && !skipTinyGraphics && Array.isArray(c.graphics) && c.graphics.length > 0) {
            for (let gIdx = 0; gIdx < c.graphics.length; gIdx += 1) {
              const graphic = c.graphics[gIdx];
              if (!graphic || !this._matchLayer(graphic.layer, effLayer)) continue;
              hasGraphics = true;
              if (graphic.fill || hi) {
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
          if (!isActive && !hi) continue;

          const [cx, cy] = this.worldToScreen(c.x, c.y);
          const bw = Math.max(4, rawBw);
          const bh = Math.max(4, rawBh);

          if (hi || (!skipTinyGraphics && !hasGraphics && !c.footprint_name)) {
            ctx.save();
            ctx.translate(cx, cy);
            if (c.angle && Math.abs(c.angle) > 0.1) {
              ctx.rotate((-c.angle * Math.PI) / 180);
            }
            if (hi) {
              // Glowing highlighted component courtyard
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
                // Draw metallic heatsink fin ribs over the package footprint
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
            } else {
              ctx.strokeStyle = pal.courtyard;
              ctx.lineWidth = 0.9;
              ctx.strokeRect(-bw * 0.5, -bh * 0.5, bw, bh);
            }
            ctx.restore();
          }

          // Refdes label (always >= 11px font; draw if component is large enough or highlighted)
          if (hi) {
            const rad = c.angle && Math.abs(c.angle) > 0.1 ? (-c.angle * Math.PI) / 180 : 0;
            const cosA = Math.abs(Math.cos(rad));
            const sinA = Math.abs(Math.sin(rad));
            const aabbHw = Math.max(3, (bw * cosA + bh * sinA) * 0.5 + 1);
            const aabbHh = Math.max(3, (bw * sinA + bh * cosA) * 0.5 + 1);
            hiTagItems.push({ c, hi, cx, cy, hw: aabbHw, hh: aabbHh });
          } else if (!suppressRefText && bw >= 26 && bh >= 14 && c.ref) {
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
        if (hiTagItems.length > 0) {
          this._placeAndDrawComponentTags(ctx, hiTagItems);
        }
        ctx.restore();
      }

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

        const effLayer = this._effectiveLayer();
        for (let i = 0; i < pts.length; i += 1) {
          const mp = pts[i];
          if (mp.layer && !this._matchLayer(mp.layer, effLayer) && !String(mp.layer).includes('->')) {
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
      }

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
      }

      render(canvasOrTarget, opts) {
        const o = opts || {};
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
        // Keep the same world point centred when the shared camera changes panes.
        if (sizeChanged && !this.cam.isFitted) {
          this.cam.offsetX += (cw - this.viewport.width) / 2;
          this.cam.offsetY += (ch - this.viewport.height) / 2;
        }
        this.viewport.width = cw;
        this.viewport.height = ch;
        if (this.cam.isFitted) {
          this.fitToBoard(cw, ch, theme.paper && ch >= 260 && cw >= 400 ? 48 : undefined);
        }

        // Compute zoom- and density-adaptive PPI / LOD tier for this frame.
        // Global overview uses reduced backing PPI & simplified geometry; zooming in
        // smoothly upgrades to full native HiDPI and full vector precision.
        this._activeLod = this._computeLod(cw, ch, nativeDpr);
        dpr = this._activeLod.dpr;
        this.viewport.dpr = dpr;

        if (isDomCanvas) {
          const canvas = canvasOrTarget;
          const pw = Math.max(1, Math.floor(cw * dpr));
          const ph = Math.max(1, Math.floor(ch * dpr));
          if (canvas.width !== pw || canvas.height !== ph) {
            canvas.width = pw;
            canvas.height = ph;
          }
          ctx = canvas.getContext('2d');
          if (!ctx) return null;
          if (typeof ctx.setTransform === 'function') {
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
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
        const hideCopper = Boolean(this.viewOptions && this.viewOptions.hideCopper);
        this._drawBoardBase(ctx, theme, copper, new Set(components.keys()));
        this._drawHeatmapOverlay(ctx);
        if (!hideCopper) {
          this._drawPadDrills(ctx);
          this._drawVias(ctx, copper, copper.size > 0);
        }
        if (!hideCopper || components.size > 0) {
          this._drawComponents(ctx, components);
        }
        this._drawCopperSegmentHighlights(ctx);
        this._drawViaHighlights(ctx);
        this._drawModifiedPoints(ctx, theme);
        this._drawActiveTarget(ctx, theme);
        this._drawRulers(ctx, cw, ch, ruler);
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
          fitKey: 'k',
          clearKey: 'Escape',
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
        const SETTLE_MS = 140;

        const clearSettleTimer = () => {
          if (settleTimer !== null) {
            clearTimeout(settleTimer);
            settleTimer = null;
          }
        };

        const markInteracting = () => {
          this._interacting = true;
          clearSettleTimer();
          settleTimer = setTimeout(() => {
            settleTimer = null;
            if (!dragging && this._interacting) {
              this._interacting = false;
              this.pushCameraHistory();
              if (typeof cb.onCameraChange === 'function') cb.onCameraChange(this.cam);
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
            if (typeof cb.onCameraChange === 'function') cb.onCameraChange(this.cam);
            return;
          }
          if (action === 'view_back') {
            if (this.navigateCameraHistory(-1) && typeof cb.onCameraChange === 'function') {
              cb.onCameraChange(this.cam);
            }
            return;
          }
          if (action === 'view_forward') {
            if (this.navigateCameraHistory(1) && typeof cb.onCameraChange === 'function') {
              cb.onCameraChange(this.cam);
            }
            return;
          }
          if (action === 'zoom_in' || action === 'zoom_out') {
            this.pushCameraHistory();
            this.zoomAt(sx, sy, action === 'zoom_in' ? 1.25 : 1 / 1.25);
            this.pushCameraHistory();
            if (typeof cb.onCameraChange === 'function') cb.onCameraChange(this.cam);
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
          if (typeof cb.onCameraChange === 'function') cb.onCameraChange(this.cam);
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
          if (typeof cb.onCameraChange === 'function') cb.onCameraChange(this.cam);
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
            // Snap to settled crisp resolution immediately when user releases drag.
            clearSettleTimer();
            if (this._interacting) {
              this._interacting = false;
              this.pushCameraHistory();
              if (typeof cb.onCameraChange === 'function') cb.onCameraChange(this.cam);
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
          if (!this.scene || canvas.offsetParent === null) return;
          if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
          const t = ev.target;
          if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
          if (document.querySelector('.jlc-rules-backdrop.open')) return;
          const ctrl = readControls();
          const key = String(ev.key || '').toLowerCase();
          if (ctrl.fitKey && key === String(ctrl.fitKey).toLowerCase()) {
            ev.preventDefault();
            dispatchAction('fit_view', null);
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

        return () => {
          clearSettleTimer();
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
      }
    }

    // Shared export entry point. Always use the interactive renderer, its camera,
    // active-layer rules, reference labels and net highlighting.
    Engine.snapshot = function snapshot({ scene, layer, refs = [], nets = [], bbox }) {
      const engine = Engine.create();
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
        bbox = [
          Math.min(...focus.map(c => c.x - c.w / 2)) - 2.5,
          Math.min(...focus.map(c => c.y - c.h / 2)) - 2.5,
          Math.max(...focus.map(c => c.x + c.w / 2)) + 2.5,
          Math.max(...focus.map(c => c.y + c.h / 2)) + 2.5,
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
      const canvas = document.createElement('canvas');
      engine.render(canvas, {width, height});
      const [left, upper] = engine.screenToWorld(0, 0);
      const [right, lower] = engine.screenToWorld(width, height);
      const visible = scene.components.filter(c => engine._matchLayer(c.layer, active)
        && c.x >= left && c.x <= right && c.y >= lower && c.y <= upper);
      visible.sort((a,b) => Number(refs.includes(b.ref)) - Number(refs.includes(a.ref))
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
    };

    Engine.sampleScalar = sampleScalar;
    Engine.levelAt = levelAt;
    Engine.fieldTexture = fieldTexture;
    Engine.isoSegments = isoSegments;
    Engine.drawContours = drawContours;
    Engine.PHYSICS_HEAT_STOPS = PHYSICS_HEAT_STOPS;
    Engine.samplePhysicsHeatRamp = samplePhysicsHeatRamp;
    Engine.SUBSTRATE_STYLE = SUBSTRATE_STYLE;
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
