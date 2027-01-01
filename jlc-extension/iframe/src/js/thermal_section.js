  // Collapsible 2D Canvas cross-section drawer (1D T(s) line profile & 2D T(s, z) slice)
  // plus persistent named pin bar and CSV export. Zero external runtime dependencies.
  const THERMAL_SECTION_STOPS = [
    [0.0, 24, 34, 88],
    [0.25, 114, 38, 128],
    [0.5, 204, 62, 74],
    [0.75, 242, 146, 36],
    [1.0, 252, 236, 152],
  ];

  const THERMAL_SECTION_RGBA_LUT = (() => {
    const lut = new Uint8ClampedArray(256 * 4);
    for (let idx = 0; idx < 256; idx += 1) {
      const t = idx / 255;
      let r = 252;
      let g = 236;
      let bl = 152;
      for (let i = 0; i < THERMAL_SECTION_STOPS.length - 1; i += 1) {
        const a = THERMAL_SECTION_STOPS[i];
        const b = THERMAL_SECTION_STOPS[i + 1];
        if (t <= b[0]) {
          const f = (t - a[0]) / Math.max(1e-6, b[0] - a[0]);
          r = Math.round(a[1] + (b[1] - a[1]) * f);
          g = Math.round(a[2] + (b[2] - a[2]) * f);
          bl = Math.round(a[3] + (b[3] - a[3]) * f);
          break;
        }
      }
      const off = idx * 4;
      lut[off] = r;
      lut[off + 1] = g;
      lut[off + 2] = bl;
      lut[off + 3] = 255;
    }
    return lut;
  })();

  function createThermalSectionDrawer(opts) {
    const cfg = opts || {};
    const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
    const resultIds = new WeakMap();
    let nextResultId = 1;

    let open = false;
    let mode = '2d';
    let nSamples = clamp(Math.round(Number(cfg.nSamples) || 64), 2, 512);
    let result = null;
    let activeLayer = '';
    let measurement = null;
    let pins = [];
    let scaleLow = 25;
    let scaleHigh = 85;
    let colorRamp = 'physics_heat';
    let lastSlice = null;
    let lastSliceKey = null;
    let lastPinsKey = null;
    let lastPinsBarEl = null;
    let lastMetaText = null;
    let lastPaintKey = null;
    let lastPaintCanvas = null;
    let cachedThemeColors = null;
    let themeVersion = 0;
    let heatmapCanvas = null;
    let heatmapCtx = null;
    let heatmapImgData = null;

    function getResultId(res) {
      if (!res || typeof res !== 'object') return 0;
      let id = resultIds.get(res);
      if (!id) {
        id = nextResultId;
        nextResultId += 1;
        resultIds.set(res, id);
      }
      return id;
    }

    function buildSliceKey() {
      if (!measurement || !measurement.a || !measurement.b || !result || !Array.isArray(result.fields) || !result.fields.length) {
        return '';
      }
      const x0 = Number(measurement.a.xMm);
      const y0 = Number(measurement.a.yMm);
      const x1 = Number(measurement.b.xMm);
      const y1 = Number(measurement.b.yMm);
      if (!Number.isFinite(x0) || !Number.isFinite(y0) || !Number.isFinite(x1) || !Number.isFinite(y1)) {
        return '';
      }
      const srvTag = serverSlice && serverSlice.nSamples === nSamples ? serverSliceKey : '';
      return getResultId(result) + '|' + result.fields.length + '|' +
        x0 + ',' + y0 + '|' + x1 + ',' + y1 + '|' + nSamples + '|' + srvTag;
    }

    function ensureSlice() {
      const key = buildSliceKey();
      if (!key) {
        lastSlice = null;
        lastSliceKey = '';
        return null;
      }
      if (lastSliceKey === key && lastSlice) {
        return lastSlice;
      }
      lastSlice = computeSliceData(result, measurement.a, measurement.b, nSamples);
      lastSliceKey = key;
      return lastSlice;
    }

    function buildPinsKey() {
      if (!pins.length) return '';
      const parts = new Array(pins.length);
      for (let i = 0; i < pins.length; i += 1) {
        const pin = pins[i];
        const valKey = pin.value !== null && Number.isFinite(pin.value) ? pin.value.toFixed(1) : 'N/A';
        const xKey = Number.isFinite(pin.xMm) ? pin.xMm.toFixed(1) : '';
        const yKey = Number.isFinite(pin.yMm) ? pin.yMm.toFixed(1) : '';
        parts[i] = String(pin.id || '') + ':' + String(pin.name || '') + ':' +
          String(pin.layer || '') + ':' + xKey + ',' + yKey + ':' + valKey;
      }
      return parts.join('|');
    }

    function buildPaintKey(sliceKey, cssW, cssH, dpr) {
      return sliceKey + '|' + mode + '|' + activeLayer + '|' +
        scaleLow + ',' + scaleHigh + '|' + cssW + 'x' + cssH + '@' + dpr + '|t' + themeVersion;
    }

    function invalidateTheme() {
      cachedThemeColors = null;
      themeVersion += 1;
    }
    let serverSliceKey = '';
    let serverSlice = null;
    let serverFetchSeq = 0;

    function resolveLayerZ(resultObj, fieldObj, idx, total) {
      if (fieldObj && Number.isFinite(Number(fieldObj.z_mm))) {
        return Number(fieldObj.z_mm);
      }
      const zArr = Array.isArray(resultObj && resultObj.layer_z_mm) ? resultObj.layer_z_mm : null;
      const names = Array.isArray(resultObj && resultObj.layer_names) ? resultObj.layer_names : null;
      if (zArr && names && fieldObj && fieldObj.layer) {
        const matchIdx = names.indexOf(fieldObj.layer);
        if (matchIdx >= 0 && Number.isFinite(Number(zArr[matchIdx]))) {
          return Number(zArr[matchIdx]);
        }
      }
      if (zArr && idx < zArr.length && Number.isFinite(Number(zArr[idx]))) {
        return Number(zArr[idx]);
      }
      return total > 1 ? (idx * 1.6) / (total - 1) : 0;
    }

    function sampleFieldAt(fieldArr, res, xMm, yMm) {
      if (!fieldArr || !res || !Array.isArray(res.origin_mm) || !(res.dx_mm > 0)) return null;
      const ox = Number(res.origin_mm[0]);
      const oy = Number(res.origin_mm[1]);
      const dx = Number(res.dx_mm);
      const nx = Number(res.nx);
      const ny = Number(res.ny);
      if (!(nx > 0) || !(ny > 0)) return null;
      if (xMm < ox || xMm > ox + nx * dx || yMm < oy || yMm > oy + ny * dx) return null;
      if (typeof cfg.isPointOnBoard === 'function' && !cfg.isPointOnBoard(xMm, yMm)) {
        return null;
      }
      const v = PcbCanvasEngine.sampleScalar(
        fieldArr,
        nx,
        ny,
        (xMm - ox) / dx - 0.5,
        (yMm - oy) / dx - 0.5,
      );
      return Number.isFinite(v) ? v : null;
    }

    function normalizeServerSlice(raw, aPt, bPt) {
      if (!raw || !Array.isArray(raw.s_mm) || !Array.isArray(raw.layers) || !raw.layers.length) return null;
      const n = raw.s_mm.length;
      const x0 = Number(aPt.xMm);
      const y0 = Number(aPt.yMm);
      const x1 = Number(bPt.xMm);
      const y1 = Number(bPt.yMm);
      const xMm = [];
      const yMm = [];
      for (let k = 0; k < n; k += 1) {
        const u = n > 1 ? k / (n - 1) : 0;
        xMm.push(x0 + (x1 - x0) * u);
        yMm.push(y0 + (y1 - y0) * u);
      }
      const layers = raw.layers.map((l, idx) => ({
        layer: String(l.layer || ('L' + (idx + 1))),
        zMm: Number(l.z_mm),
        tempC: Array.isArray(l.temp_c) ? l.temp_c.map(v => (v !== null && Number.isFinite(Number(v)) ? Number(v) : null)) : [],
      }));
      const solids = Array.isArray(raw.solids) ? raw.solids : [];
      return {
        sMm: raw.s_mm.map(Number),
        xMm,
        yMm,
        lengthMm: Number(raw.length_mm) || Math.hypot(x1 - x0, y1 - y0),
        nSamples: n,
        layers,
        solids,
        minTempC: raw.min_temp_c !== null && Number.isFinite(Number(raw.min_temp_c)) ? Number(raw.min_temp_c) : null,
        maxTempC: raw.max_temp_c !== null && Number.isFinite(Number(raw.max_temp_c)) ? Number(raw.max_temp_c) : null,
        source: 'server',
      };
    }

    function maybeFetchServerSlice(res, aPt, bPt, count) {
      if (typeof cfg.fetchServerCrossSection !== 'function' || !res || !aPt || !bPt) return;
      const has3d = Array.isArray(res.solid_voxels) && res.solid_voxels.length > 0;
      if (!has3d && !cfg.preferServerCrossSection) return;
      const snapIdx = Number.isInteger(res._snapshot_index) ? res._snapshot_index : '';
      const key = [
        res.volume_key || '',
        snapIdx,
        Number(aPt.xMm).toFixed(3),
        Number(aPt.yMm).toFixed(3),
        Number(bPt.xMm).toFixed(3),
        Number(bPt.yMm).toFixed(3),
        count,
      ].join('|');
      if (key === serverSliceKey) return;
      serverSliceKey = key;
      serverSlice = null;
      const seq = ++serverFetchSeq;
      Promise.resolve(cfg.fetchServerCrossSection({
        x0_mm: Number(aPt.xMm),
        y0_mm: Number(aPt.yMm),
        x1_mm: Number(bPt.xMm),
        y1_mm: Number(bPt.yMm),
        n_samples: count,
        volume_key: res.volume_key || undefined,
        snapshot_index: Number.isInteger(res._snapshot_index) ? res._snapshot_index : undefined,
      })).then(raw => {
        if (seq !== serverFetchSeq || key !== serverSliceKey) return;
        const norm = normalizeServerSlice(raw, aPt, bPt);
        if (norm) {
          serverSlice = norm;
          lastSlice = null;
          lastSliceKey = null;
          lastPaintKey = null;
          draw();
        }
      }).catch(() => {});
    }

    function computeSliceData(res, aPt, bPt, count) {
      const fields = Array.isArray(res && res.fields) ? res.fields : [];
      if (!fields.length || !aPt || !bPt) return null;
      const n = clamp(Math.round(Number(count) || 64), 2, 512);
      const x0 = Number(aPt.xMm);
      const y0 = Number(aPt.yMm);
      const x1 = Number(bPt.xMm);
      const y1 = Number(bPt.yMm);
      if (!Number.isFinite(x0) || !Number.isFinite(y0) || !Number.isFinite(x1) || !Number.isFinite(y1)) {
        return null;
      }
      const lengthMm = Math.hypot(x1 - x0, y1 - y0);
      const sMm = [];
      const xMm = [];
      const yMm = [];
      for (let k = 0; k < n; k += 1) {
        const u = k / (n - 1);
        sMm.push(lengthMm * u);
        xMm.push(x0 + (x1 - x0) * u);
        yMm.push(y0 + (y1 - y0) * u);
      }
      let minTempC = Infinity;
      let maxTempC = -Infinity;
      const layers = fields.map((f, idx) => {
        const zMm = resolveLayerZ(res, f, idx, fields.length);
        const tempC = [];
        for (let k = 0; k < n; k += 1) {
          const v = sampleFieldAt(f && f.temp_c, res, xMm[k], yMm[k]);
          tempC.push(v);
          if (v !== null) {
            if (v < minTempC) minTempC = v;
            if (v > maxTempC) maxTempC = v;
          }
        }
        return {
          layer: (f && f.layer) ? String(f.layer) : ('L' + (idx + 1)),
          zMm,
          tempC,
        };
      });
      return {
        sMm,
        xMm,
        yMm,
        lengthMm,
        nSamples: n,
        layers,
        minTempC: Number.isFinite(minTempC) ? minTempC : null,
        maxTempC: Number.isFinite(maxTempC) ? maxTempC : null,
      };
    }

    function buildCsv(slice, viewMode, activeLayerName) {
      if (!slice || !Array.isArray(slice.sMm) || !slice.layers.length) return '';
      const useSingle = viewMode === '1d' && activeLayerName && slice.layers.some(l => l.layer === activeLayerName);
      const cols = useSingle
        ? slice.layers.filter(l => l.layer === activeLayerName)
        : slice.layers;
      const header = ['s_mm', 'x_mm', 'y_mm'].concat(
        cols.map(l => l.layer + '_z' + l.zMm.toFixed(4) + 'mm_C'),
      );
      const lines = [header.join(',')];
      for (let k = 0; k < slice.sMm.length; k += 1) {
        const row = [
          slice.sMm[k].toFixed(4),
          slice.xMm[k].toFixed(4),
          slice.yMm[k].toFixed(4),
        ];
        for (let i = 0; i < cols.length; i += 1) {
          const v = cols[i].tempC[k];
          row.push(v !== null && Number.isFinite(v) ? v.toFixed(2) : '');
        }
        lines.push(row.join(','));
      }
      return lines.join('\n') + '\n';
    }

    function thermalRgb(tNorm) {
      const t = clamp(tNorm, 0, 1);
      if (typeof PcbCanvasEngine !== 'undefined' && PcbCanvasEngine && typeof PcbCanvasEngine.getScalarPalette === 'function') {
        const pal = PcbCanvasEngine.getScalarPalette(colorRamp || 'physics_heat');
        if (pal && typeof pal.sample === 'function') {
          const rgb = pal.sample(t);
          return 'rgb(' + rgb[0] + ',' + rgb[1] + ',' + rgb[2] + ')';
        }
      }
      const idx = Math.round(t * 255);
      const off = idx * 4;
      return 'rgb(' + THERMAL_SECTION_RGBA_LUT[off] + ',' +
        THERMAL_SECTION_RGBA_LUT[off + 1] + ',' +
        THERMAL_SECTION_RGBA_LUT[off + 2] + ')';
    }

    function getThemeColors() {
      if (cachedThemeColors) return cachedThemeColors;
      const cs = typeof window !== 'undefined' && typeof window.getComputedStyle === 'function'
        ? window.getComputedStyle(document.documentElement)
        : null;
      const pick = (name, fallback) => {
        const val = cs ? cs.getPropertyValue(name).trim() : '';
        return val || fallback;
      };
      const ssRef = typeof SeriesStyles !== 'undefined' && SeriesStyles ? SeriesStyles : null;
      const seriesTokens = ['--series-1', '--series-2', '--series-3', '--series-4', '--series-5', '--series-6'];
      const seriesColors = seriesTokens.map((tok, i) => (
        ssRef ? ssRef.resolveColor(i, cs) : (pick(tok, 'var(' + tok + ')'))
      ));
      cachedThemeColors = {
        bg: pick('--bg-recessed', 'rgb(24, 28, 36)'),
        grid: pick('--border-subtle', 'rgba(148, 163, 184, 0.25)'),
        text: pick('--text-secondary', 'rgb(160, 174, 192)'),
        textHi: pick('--text-primary', 'rgb(236, 240, 245)'),
        accent: pick('--accent', 'rgb(56, 189, 248)'),
        warn: pick('--verdict-warn-fg', 'rgb(250, 173, 20)'),
        seriesColors,
      };
      return cachedThemeColors;
    }

    function renderPinsBar() {
      const bar = $('thSectionPins');
      if (!bar) return;
      const nextKey = buildPinsKey();
      if (bar === lastPinsBarEl && nextKey === lastPinsKey) return;
      lastPinsBarEl = bar;
      lastPinsKey = nextKey;
      if (!pins.length) {
        bar.hidden = true;
        bar.replaceChildren();
        return;
      }
      bar.hidden = false;
      const nodes = pins.map(pin => {
        const chip = document.createElement('span');
        chip.className = 'th-pin-chip';
        chip.dataset.pinId = pin.id;
        const valStr = pin.value !== null && Number.isFinite(pin.value)
          ? (pin.value.toFixed(1) + ' °C')
          : 'N/A';
        const layerStr = pin.layer ? ('[' + pin.layer + '] ') : '';
        const label = document.createElement('span');
        label.className = 'th-pin-label';
        label.textContent = pin.name + ' ' + layerStr + valStr + ' (' + pin.xMm.toFixed(1) + ', ' + pin.yMm.toFixed(1) + ')';
        const del = document.createElement('button');
        del.type = 'button';
        del.className = 'th-pin-del';
        del.title = '移除固定测点 ' + pin.name;
        del.setAttribute('aria-label', '移除固定测点 ' + pin.name);
        const delGlyph = document.createElement('span');
        delGlyph.setAttribute('aria-hidden', 'true');
        delGlyph.textContent = '×';
        del.appendChild(delGlyph);
        del.onclick = () => {
          if (typeof cfg.onRemovePin === 'function') cfg.onRemovePin(pin.id);
        };
        chip.appendChild(label);
        chip.appendChild(del);
        return chip;
      });
      bar.replaceChildren(...nodes);
    }

    function renderSectionLegend(slice, viewMode) {
      const legendEl = $('thSectionLegend');
      if (!legendEl) return;
      if (!slice || !Array.isArray(slice.layers) || !slice.layers.length || slice.minTempC === null || slice.maxTempC === null) {
        legendEl.hidden = true;
        legendEl.textContent = '尚未选取 A、B 剖面线段，使用差分探针 (M) 在板面选取两点后生成温度剖面。';
        return;
      }
      const is1d = viewMode === '1d' || slice.layers.length < 2;
      if (!is1d) {
        legendEl.hidden = true;
        legendEl.textContent = '2D Z向温度截面 A→B ' + slice.lengthMm.toFixed(2) + ' mm，共 ' +
          slice.layers.length + ' 层，温度范围 ' + slice.minTempC.toFixed(1) + ' ~ ' + slice.maxTempC.toFixed(1) + ' °C。';
        return;
      }
      legendEl.hidden = false;
      const ss = typeof SeriesStyles !== 'undefined' && SeriesStyles ? SeriesStyles : null;
      const nodes = slice.layers.map((layerRow, li) => {
        const isActive = !activeLayer || layerRow.layer === activeLayer;
        const item = document.createElement('span');
        item.className = 'th-lg-item' + (isActive ? ' is-active' : '');
        item.dataset.layer = layerRow.layer;
        if (ss) {
          const swatchWrap = document.createElement('span');
          swatchWrap.innerHTML = ss.legendSwatchSvg(li, { inlineStyle: true });
          const svg = swatchWrap.firstElementChild;
          if (svg) item.appendChild(svg);
        }
        const text = document.createElement('span');
        text.textContent = 'L' + (li + 1) + ' ' + layerRow.layer + ' (Z ' + layerRow.zMm.toFixed(2) + ' mm)';
        item.appendChild(text);
        return item;
      });
      legendEl.replaceChildren(...nodes);
    }

    function draw() {
      const drawer = $('thSectionDrawer');
      const canvas = /** @type {HTMLCanvasElement | null} */ ($('thSectionCanvas'));
      if (canvas && typeof EDS !== 'undefined' && EDS && typeof EDS.attachCanvasSemantics === 'function') {
        EDS.attachCanvasSemantics(canvas, { label: '温度剖面切片画布', focusable: true });
      }
      const metaEl = $('thSectionMeta');
      const exportBtn = /** @type {HTMLButtonElement | null} */ ($('thSectionExportCsv'));
      const sliceKey = buildSliceKey();
      const hasSegment = Boolean(sliceKey);
      if (hasSegment && open) {
        maybeFetchServerSlice(result, measurement.a, measurement.b, nSamples);
      }
      if (hasSegment && serverSlice && serverSlice.nSamples === nSamples) {
        lastSlice = serverSlice;
        lastSliceKey = sliceKey;
      }

      renderPinsBar();
      if (!open || !drawer || drawer.hidden || !canvas) {
        if (sliceKey !== lastSliceKey) {
          lastSlice = null;
          lastSliceKey = null;
        }
        if (exportBtn) {
          exportBtn.disabled = !sliceKey;
        }
        return;
      }

      const slice = ensureSlice();
      if (exportBtn) {
        exportBtn.disabled = !slice;
      }
      if (metaEl) {
        let metaText;
        if (slice) {
          const z0 = slice.layers[0].zMm;
          const z1 = slice.layers[slice.layers.length - 1].zMm;
          metaText = 'A→B ' + slice.lengthMm.toFixed(2) + ' mm · ' +
            slice.layers.length + ' 层 · Z ' + z0.toFixed(2) + '~' + z1.toFixed(2) + ' mm';
        } else {
          metaText = '启用差分探针 (M) 并选取 A、B 两点以生成剖面';
        }
        if (metaText !== lastMetaText) {
          metaEl.textContent = metaText;
          lastMetaText = metaText;
        }
      }
      renderSectionLegend(slice, mode);

      const dpr = (typeof window !== 'undefined' && window.devicePixelRatio) ? Math.min(2, window.devicePixelRatio) : 1;
      const cssW = Math.max(280, canvas.clientWidth || 520);
      const cssH = Math.max(120, canvas.clientHeight || 148);
      const targetW = Math.round(cssW * dpr);
      const targetH = Math.round(cssH * dpr);
      const paintKey = buildPaintKey(sliceKey, cssW, cssH, dpr);
      if (canvas === lastPaintCanvas && paintKey === lastPaintKey && canvas.width === targetW && canvas.height === targetH) {
        return;
      }

      const ctx = typeof canvas.getContext === 'function' ? canvas.getContext('2d') : null;
      if (!ctx) return;

      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }
      lastPaintCanvas = canvas;
      lastPaintKey = paintKey;
      ctx.save();
      ctx.scale(dpr, dpr);
      const th = getThemeColors();
      ctx.fillStyle = th.bg;
      ctx.fillRect(0, 0, cssW, cssH);

      if (!slice || slice.minTempC === null || slice.maxTempC === null) {
        ctx.fillStyle = th.text;
        ctx.font = '12px sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText('使用差分探针 (M) 在板面选取 A、B 两点以生成 1D/2D 温度剖面', cssW * 0.5, cssH * 0.5);
        ctx.restore();
        return;
      }

      const padL = 62;
      const padR = 54;
      const padT = 14;
      const padB = 24;
      const plotW = Math.max(40, cssW - padL - padR);
      const plotH = Math.max(40, cssH - padT - padB);
      const tMin = Math.min(scaleLow, lastSlice.minTempC);
      const tMax = Math.max(scaleHigh, lastSlice.maxTempC, tMin + 0.2);

      if (mode === '1d' || lastSlice.layers.length < 2) {
        // 1D T(s) line profile
        ctx.strokeStyle = th.grid;
        ctx.lineWidth = 1;
        for (let i = 0; i <= 4; i += 1) {
          const y = padT + (plotH * i) / 4;
          ctx.beginPath();
          ctx.moveTo(padL, y);
          ctx.lineTo(padL + plotW, y);
          ctx.stroke();
          const tv = tMax - ((tMax - tMin) * i) / 4;
          ctx.fillStyle = th.text;
          ctx.font = '11px Consolas, monospace';
          ctx.textAlign = 'right';
          ctx.textBaseline = 'middle';
          ctx.fillText(tv.toFixed(1) + '°', padL - 6, y);
        }

        const ss = typeof SeriesStyles !== 'undefined' && SeriesStyles ? SeriesStyles : null;
        const fallbackTokens = ['--series-1', '--series-2', '--series-3', '--series-4', '--series-5', '--series-6'];
        const fallbackDashes = [[], [6, 3], [2, 2], [8, 3, 2, 3], [10, 3], [4, 2, 2, 2]];
        const fallbackMarkers = ['circle', 'square', 'diamond', 'triangle', 'circle', 'square'];
        for (let li = 0; li < lastSlice.layers.length; li += 1) {
          const layerRow = lastSlice.layers[li];
          const isActive = !activeLayer || layerRow.layer === activeLayer;
          const style = ss
            ? ss.getStyle(li)
            : {
                token: fallbackTokens[li % fallbackTokens.length],
                cssVar: 'var(' + fallbackTokens[li % fallbackTokens.length] + ')',
                dashArray: fallbackDashes[li % fallbackDashes.length],
                marker: fallbackMarkers[li % fallbackMarkers.length],
              };
          const resolved = th.seriesColors[li % th.seriesColors.length] || style.cssVar;
          const validPts = [];
          ctx.save();
          ctx.beginPath();
          let started = false;
          for (let k = 0; k < layerRow.tempC.length; k += 1) {
            const v = layerRow.tempC[k];
            if (v === null) {
              started = false;
              continue;
            }
            const x = padL + (plotW * k) / Math.max(1, layerRow.tempC.length - 1);
            const y = padT + plotH * (1 - clamp((v - tMin) / Math.max(1e-6, tMax - tMin), 0, 1));
            validPts.push({ x, y });
            if (!started) {
              ctx.moveTo(x, y);
              started = true;
            } else {
              ctx.lineTo(x, y);
            }
          }
          if (typeof ctx.setLineDash === 'function') {
            ctx.setLineDash(style.dashArray);
          }
          ctx.strokeStyle = resolved;
          ctx.lineWidth = isActive ? 2.2 : 1.2;
          ctx.globalAlpha = isActive ? 1.0 : 0.65;
          ctx.stroke();
          ctx.restore();

          if (validPts.length) {
            const markerCount = Math.min(6, validPts.length);
            ctx.save();
            ctx.globalAlpha = isActive ? 1.0 : 0.75;
            for (let m = 0; m < markerCount; m += 1) {
              const ptIdx = markerCount === 1
                ? 0
                : Math.round((m * (validPts.length - 1)) / (markerCount - 1));
              const pt = validPts[ptIdx];
              if (ss) {
                ss.drawCanvasMarker(ctx, style.marker, pt.x, pt.y, isActive ? 3.4 : 2.6, resolved, th.bg);
              } else {
                ctx.beginPath();
                ctx.fillStyle = resolved;
                ctx.arc(pt.x, pt.y, isActive ? 3.4 : 2.6, 0, Math.PI * 2);
                ctx.fill();
              }
            }
            ctx.restore();
          }
        }
      } else {
        // 2D T(s, z) cross-section at true physical layer_z_mm spacing
        const layers = lastSlice.layers;
        const zMin = layers[0].zMm;
        const zMax = Math.max(zMin + 1e-4, layers[layers.length - 1].zMm);
        const zToY = z => padT + plotH * ((z - zMin) / (zMax - zMin));
        const nCols = lastSlice.sMm.length;
        const nRowsZ = 24;
        const invRange = 1 / Math.max(1e-6, tMax - tMin);

        let blitted = false;
        if (typeof document !== 'undefined' && typeof document.createElement === 'function' && typeof ctx.drawImage === 'function') {
          if (!heatmapCanvas) {
            heatmapCanvas = document.createElement('canvas');
            heatmapCtx = typeof heatmapCanvas.getContext === 'function' ? heatmapCanvas.getContext('2d') : null;
          }
          if (heatmapCtx && typeof heatmapCtx.createImageData === 'function' && typeof heatmapCtx.putImageData === 'function') {
            if (heatmapCanvas.width !== nCols || heatmapCanvas.height !== nRowsZ) {
              heatmapCanvas.width = nCols;
              heatmapCanvas.height = nRowsZ;
              heatmapImgData = null;
            }
            if (!heatmapImgData || heatmapImgData.width !== nCols || heatmapImgData.height !== nRowsZ) {
              heatmapImgData = heatmapCtx.createImageData(nCols, nRowsZ);
            }
            const data = heatmapImgData.data;
            data.fill(0);
            for (let r = 0; r < nRowsZ; r += 1) {
              const zVal = zMin + ((r + 0.5) / nRowsZ) * (zMax - zMin);
              let lo = 0;
              let hi = layers.length - 1;
              for (let li = 0; li < layers.length - 1; li += 1) {
                if (zVal >= layers[li].zMm && zVal <= layers[li + 1].zMm) {
                  lo = li;
                  hi = li + 1;
                  break;
                }
              }
              const zSpan = Math.max(1e-6, layers[hi].zMm - layers[lo].zMm);
              const fz = clamp((zVal - layers[lo].zMm) / zSpan, 0, 1);
              const rowOffset = r * nCols * 4;
              const loTemps = layers[lo].tempC;
              const hiTemps = layers[hi].tempC;
              for (let k = 0; k < nCols; k += 1) {
                const tLo = loTemps[k];
                const tHi = hiTemps[k];
                if (tLo === null && tHi === null) continue;
                const tv = (tLo !== null && tHi !== null)
                  ? (tLo * (1 - fz) + tHi * fz)
                  : (tLo !== null ? tLo : tHi);
                const norm = clamp((tv - tMin) * invRange, 0, 1);
                const lutOff = Math.round(norm * 255) * 4;
                const pxOff = rowOffset + k * 4;
                data[pxOff] = THERMAL_SECTION_RGBA_LUT[lutOff];
                data[pxOff + 1] = THERMAL_SECTION_RGBA_LUT[lutOff + 1];
                data[pxOff + 2] = THERMAL_SECTION_RGBA_LUT[lutOff + 2];
                data[pxOff + 3] = 255;
              }
            }
            heatmapCtx.putImageData(heatmapImgData, 0, 0);
            ctx.drawImage(heatmapCanvas, padL, padT, plotW, plotH);
            blitted = true;
          }
        }
        if (!blitted) {
          const colW = plotW / Math.max(1, nCols - 1);
          const rowH = plotH / nRowsZ;
          for (let r = 0; r < nRowsZ; r += 1) {
            const zVal = zMin + ((r + 0.5) / nRowsZ) * (zMax - zMin);
            let lo = 0;
            let hi = layers.length - 1;
            for (let li = 0; li < layers.length - 1; li += 1) {
              if (zVal >= layers[li].zMm && zVal <= layers[li + 1].zMm) {
                lo = li;
                hi = li + 1;
                break;
              }
            }
            const zSpan = Math.max(1e-6, layers[hi].zMm - layers[lo].zMm);
            const fz = clamp((zVal - layers[lo].zMm) / zSpan, 0, 1);
            const y = padT + (r / nRowsZ) * plotH;
            for (let k = 0; k < nCols; k += 1) {
              const tLo = layers[lo].tempC[k];
              const tHi = layers[hi].tempC[k];
              if (tLo === null && tHi === null) continue;
              const tv = (tLo !== null && tHi !== null)
                ? (tLo * (1 - fz) + tHi * fz)
                : (tLo !== null ? tLo : tHi);
              const norm = (tv - tMin) * invRange;
              ctx.fillStyle = thermalRgb(norm);
              const x = padL + (k / Math.max(1, nCols - 1)) * plotW - colW * 0.5;
              ctx.fillRect(Math.max(padL, x), y, colW + 1, rowH + 1);
            }
          }
        }

        // Copper layer horizontal reference lines + true Z labels
        ctx.font = '11px Consolas, monospace';
        for (let li = 0; li < layers.length; li += 1) {
          const ly = zToY(layers[li].zMm);
          ctx.save();
          ctx.strokeStyle = layers[li].layer === activeLayer ? th.textHi : 'rgba(255,255,255,0.45)';
          ctx.lineWidth = layers[li].layer === activeLayer ? 1.5 : 1;
          ctx.setLineDash([4, 3]);
          ctx.beginPath();
          ctx.moveTo(padL, ly);
          ctx.lineTo(padL + plotW, ly);
          ctx.stroke();
          ctx.restore();
          ctx.fillStyle = layers[li].layer === activeLayer ? th.textHi : th.text;
          ctx.textAlign = 'right';
          ctx.textBaseline = 'middle';
          ctx.fillText('L' + (li + 1) + ' ' + layers[li].zMm.toFixed(2), padL - 6, ly);
        }

        // Right-side min/max colorbar
        const cbX = padL + plotW + 10;
        const cbW = 8;
        if (typeof ctx.createLinearGradient === 'function') {
          const grad = ctx.createLinearGradient(0, padT, 0, padT + plotH);
          for (let i = THERMAL_SECTION_STOPS.length - 1; i >= 0; i -= 1) {
            const s = THERMAL_SECTION_STOPS[i];
            grad.addColorStop(1 - s[0], 'rgb(' + s[1] + ',' + s[2] + ',' + s[3] + ')');
          }
          ctx.fillStyle = grad;
          ctx.fillRect(cbX, padT, cbW, plotH);
        } else {
          for (let py = 0; py < plotH; py += 2) {
            ctx.fillStyle = thermalRgb(1 - py / Math.max(1, plotH));
            ctx.fillRect(cbX, padT + py, cbW, 3);
          }
        }
        ctx.fillStyle = th.text;
        ctx.textAlign = 'left';
        ctx.textBaseline = 'top';
        ctx.fillText(tMax.toFixed(1) + '°', cbX + cbW + 4, padT);
        ctx.textBaseline = 'bottom';
        ctx.fillText(tMin.toFixed(1) + '°', cbX + cbW + 4, padT + plotH);
      }

      // X-axis ticks (s_mm along A -> B)
      ctx.fillStyle = th.text;
      ctx.font = '11px Consolas, monospace';
      ctx.textBaseline = 'top';
      ctx.textAlign = 'left';
      ctx.fillText('A (0 mm)', padL, padT + plotH + 5);
      ctx.textAlign = 'center';
      ctx.fillText((lastSlice.lengthMm * 0.5).toFixed(1) + ' mm', padL + plotW * 0.5, padT + plotH + 5);
      ctx.textAlign = 'right';
      ctx.fillText('B (' + lastSlice.lengthMm.toFixed(2) + ' mm)', padL + plotW, padT + plotH + 5);

      ctx.restore();
    }

    function syncControls() {
      const drawer = $('thSectionDrawer');
      const toggleBtn = $('thSectionToggle');
      if (drawer) drawer.hidden = !open;
      if (toggleBtn) toggleBtn.setAttribute('aria-expanded', String(open));
      const b1 = $('thSectionMode1d');
      const b2 = $('thSectionMode2d');
      if (b1) b1.setAttribute('aria-pressed', String(mode === '1d'));
      if (b2) b2.setAttribute('aria-pressed', String(mode === '2d'));
      const sampEl = /** @type {HTMLSelectElement | null} */ ($('thSectionSamples'));
      if (sampEl) sampEl.value = String(nSamples);
    }

    function setSamples(nextCount) {
      nSamples = clamp(Math.round(Number(nextCount) || 64), 2, 512);
      serverSliceKey = '';
      serverSlice = null;
      syncControls();
      draw();
      return nSamples;
    }

    function setOpen(next) {
      open = Boolean(next);
      syncControls();
      if (open) draw();
      return open;
    }

    function setMode(nextMode) {
      mode = nextMode === '1d' ? '1d' : '2d';
      syncControls();
      draw();
      return mode;
    }

    function exportCsv() {
      const slice = ensureSlice();
      if (!slice) return '';
      const csv = buildCsv(slice, mode, activeLayer);
      if (!csv) return '';
      const filename = 'thermal_' + (mode === '1d' ? 'profile' : 'cross_section') + '.csv';
      if (typeof cfg.onExportCsv === 'function') {
        cfg.onExportCsv(csv, filename);
      } else if (typeof downloadTextBlob === 'function') {
        downloadTextBlob(csv, filename, 'text/csv;charset=utf-8');
      }
      return csv;
    }

    function bindDom() {
      const toggleBtn = $('thSectionToggle');
      if (toggleBtn) {
        toggleBtn.onclick = () => setOpen(!open);
      }
      const closeBtn = $('thSectionClose');
      if (closeBtn) {
        closeBtn.onclick = () => setOpen(false);
      }
      const b1 = $('thSectionMode1d');
      if (b1) {
        b1.onclick = () => setMode('1d');
      }
      const b2 = $('thSectionMode2d');
      if (b2) {
        b2.onclick = () => setMode('2d');
      }
      const expBtn = $('thSectionExportCsv');
      if (expBtn) {
        expBtn.onclick = () => exportCsv();
      }
      const sampEl = /** @type {HTMLSelectElement | null} */ ($('thSectionSamples'));
      if (sampEl) {
        sampEl.onchange = () => setSamples(Number(sampEl.value));
      }
      syncControls();
    }

    bindDom();

    return {
      isOpen: () => open,
      getMode: () => mode,
      getSamples: () => nSamples,
      setOpen,
      setMode,
      invalidateTheme,
      setSamples,
      computeSliceData,
      buildCsv,
      exportCsv,
      getLastSlice: () => ensureSlice(),
      update(next) {
        const s = next || {};
        if ('result' in s) {
          if (result !== s.result) {
            serverSliceKey = '';
            serverSlice = null;
          }
          result = s.result;
        }
        if ('activeLayer' in s) activeLayer = s.activeLayer || '';
        if ('measurement' in s) measurement = s.measurement || null;
        if ('pins' in s) pins = Array.isArray(s.pins) ? s.pins : [];
        if (Number.isFinite(s.scaleLow)) scaleLow = s.scaleLow;
        if (Number.isFinite(s.scaleHigh)) scaleHigh = s.scaleHigh;
        if (typeof s.colorRamp === 'string' && s.colorRamp) colorRamp = s.colorRamp;
        draw();
      },
      draw,
    };
  }
