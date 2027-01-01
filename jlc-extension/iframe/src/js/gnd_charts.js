  // ===== EDS MultiCurveChart: Pure-SVG Scientific Multi-Series Curve Renderer =====
  // Zero raw hex colors (EDS --series-1..6 & --chart-cursor tokens only), >=11px floor,
  // color-blind accessible dash + marker styles, log-frequency with DC anchor,
  // brush drag-to-zoom, double-click reset, hover crosshair/tooltip, and click-to-pin callout.
  const GndCharts = (function createCharts() {
    const _ss = typeof SeriesStyles !== 'undefined' && SeriesStyles ? SeriesStyles : null;
    const SERIES_DASH = _ss ? _ss.SERIES_DASH : ['', '6 3', '2 2', '8 3 2 3', '10 3', '4 2 2 2'];
    const SERIES_MARKERS = _ss ? _ss.SERIES_MARKERS : ['circle', 'square', 'diamond', 'triangle', 'circle', 'square'];

    const zoomByChart = new Map(); // chartId -> { xMin, xMax, includeDc }
    const pinByChart = new Map();  // chartId -> dataIndex
    const hiddenByChart = new Map(); // chartId -> Set<seriesKey>
    const chartMeta = new Map();   // chartId -> layout & data metadata for interaction
    const lastClickByChart = new Map(); // chartId -> { time, hadPin, prevPin }

    function seriesKeyOf(s, idx) {
      if (s && s.id != null && String(s.id) !== '') return String(s.id);
      if (s && s.label != null && String(s.label) !== '') return String(s.label);
      return String(idx);
    }

    function fmtFreqShort(hz) {
      const f = Number(hz);
      if (!Number.isFinite(f) || f < 0) return '—';
      if (f === 0) return 'DC';
      const [scale, suffix] = f >= 1e9 ? [1e9, 'G'] : f >= 1e6 ? [1e6, 'M'] : f >= 1e3 ? [1e3, 'k'] : [1, ''];
      return Number((f / scale).toPrecision(4)) + suffix;
    }

    function fmtFreqExact(hz) {
      return EDS.frequency(hz);
    }

    function fmtValAuto(v, digits) {
      if (v == null || v === '') return '—';
      const n = Number(v);
      if (!Number.isFinite(n)) return '—';
      if (digits != null) return EDS.reading(n, digits);
      const a = Math.abs(n);
      if (a === 0) return '0';
      if (a >= 1000) return n.toFixed(0);
      if (a >= 100) return n.toFixed(1);
      if (a >= 1) return n.toFixed(2);
      return a < 0.001 ? n.toExponential(2) : n.toFixed(3);
    }

    function fmtXReadout(val, xFormat, xUnit) {
      if (xFormat === 'freq') return fmtFreqExact(val);
      const unitShort = String(xUnit || '').replace(/^[^(]*\(([^)]+)\).*$/, '$1').trim();
      return fmtValAuto(val, null) + (unitShort ? (' ' + unitShort) : '');
    }

    function markerSvg(kind, cx, cy, cls, rScale) {
      if (_ss) return _ss.markerSvg(kind, cx, cy, cls, rScale);
      const x = Number(cx);
      const y = Number(cy);
      const s = Number(rScale) || 1;
      if (kind === 'square') {
        const half = 3 * s;
        return '<rect class="eds-mc-pt ' + cls + '" x="' + (x - half).toFixed(1) + '" y="' + (y - half).toFixed(1) + '" width="' + (half * 2).toFixed(1) + '" height="' + (half * 2).toFixed(1) + '"/>';
      }
      if (kind === 'diamond') {
        const d = 3.8 * s;
        const pts = [
          x.toFixed(1) + ',' + (y - d).toFixed(1),
          (x + d).toFixed(1) + ',' + y.toFixed(1),
          x.toFixed(1) + ',' + (y + d).toFixed(1),
          (x - d).toFixed(1) + ',' + y.toFixed(1),
        ].join(' ');
        return '<polygon class="eds-mc-pt ' + cls + '" points="' + pts + '"/>';
      }
      if (kind === 'triangle') {
        const dx = 3.6 * s;
        const dyTop = 3.8 * s;
        const dyBot = 3.2 * s;
        const pts = [
          x.toFixed(1) + ',' + (y - dyTop).toFixed(1),
          (x + dx).toFixed(1) + ',' + (y + dyBot).toFixed(1),
          (x - dx).toFixed(1) + ',' + (y + dyBot).toFixed(1),
        ].join(' ');
        return '<polygon class="eds-mc-pt ' + cls + '" points="' + pts + '"/>';
      }
      return '<circle class="eds-mc-pt ' + cls + '" cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="' + (3.2 * s).toFixed(1) + '"/>';
    }

    function legendSwatchSvg(idx) {
      if (_ss) return _ss.legendSwatchSvg(idx);
      const cls = 's-' + (idx % 6);
      const dash = SERIES_DASH[idx % SERIES_DASH.length];
      const dashAttr = dash ? ' stroke-dasharray="' + dash + '"' : '';
      return '<svg width="20" height="10" viewBox="0 0 20 10" aria-hidden="true">' +
        '<line class="eds-mc-line ' + cls + '" x1="1" y1="5" x2="19" y2="5"' + dashAttr + '/>' +
        markerSvg(SERIES_MARKERS[idx % SERIES_MARKERS.length], 10, 5, cls) +
      '</svg>';
    }

    function resetAll() {
      zoomByChart.clear();
      pinByChart.clear();
      hiddenByChart.clear();
      lastClickByChart.clear();
    }

    function resetZoom(chartId) {
      if (chartId) zoomByChart.delete(chartId);
      else zoomByChart.clear();
    }

    function getHiddenSeries(chartId) {
      const set = chartId ? hiddenByChart.get(String(chartId)) : null;
      return set ? Array.from(set) : [];
    }

    function setHiddenSeries(chartId, keys) {
      if (!chartId) return;
      const cid = String(chartId);
      const arr = Array.isArray(keys) ? keys.map((k) => String(k)).filter(Boolean) : [];
      if (arr.length > 0) hiddenByChart.set(cid, new Set(arr));
      else hiddenByChart.delete(cid);
    }

    function toggleSeries(chartId, seriesKey, allKeys) {
      if (!chartId || seriesKey == null) return [];
      const cid = String(chartId);
      const key = String(seriesKey);
      const validKeys = Array.isArray(allKeys) && allKeys.length > 0
        ? allKeys.map((k) => String(k))
        : null;
      const cur = new Set(hiddenByChart.get(cid) || []);
      if (validKeys) {
        for (const k of Array.from(cur)) {
          if (!validKeys.includes(k)) cur.delete(k);
        }
      }
      if (cur.has(key)) {
        cur.delete(key);
      } else {
        const total = validKeys ? validKeys.length : 2;
        if (total - cur.size > 1) {
          cur.add(key);
        } else {
          // Clicking the last remaining visible curve restores all curves.
          cur.clear();
        }
      }
      if (cur.size > 0) hiddenByChart.set(cid, cur);
      else hiddenByChart.delete(cid);
      return Array.from(cur);
    }

    function render(opts) {
      const o = opts || {};
      const xVals = Array.isArray(o.xValues) ? o.xValues : [];
      const series = Array.isArray(o.series) ? o.series.filter((s) => s && Array.isArray(s.values)) : [];
      if (xVals.length < 2 || series.length === 0) {
        return EDS.EmptyState({ title: '暂无曲线数据', description: '运行地回流扫描后将绘制该组曲线。' });
      }

      const chartId = String(o.chartId || ('mc_' + Math.random().toString(36).slice(2, 8)));
      const rawHidden = hiddenByChart.get(chartId) || null;
      const seriesEntries = series.map((s, sIdx) => {
        const key = seriesKeyOf(s, sIdx);
        return {
          s,
          origIdx: sIdx,
          key,
          hidden: Boolean(rawHidden && rawHidden.has(key)),
        };
      });
      const visibleEntries = seriesEntries.filter((e) => !e.hidden);
      const allSeriesHidden = visibleEntries.length === 0;
      const clampLogZero = Boolean(o.clampLogZero);

      const fmtSeriesReadout = (s, idx) => {
        if (!s || !Array.isArray(s.values)) return '—';
        const v = s.values[idx];
        if (v == null || v === '' || !Number.isFinite(Number(v))) return '—';
        const mainStr = fmtValAuto(v, o.yDigits) + (o.yUnit ? (' ' + o.yUnit) : '');
        if (Array.isArray(s.rawValues) && s.rawValues[idx] != null && Number.isFinite(Number(s.rawValues[idx]))) {
          const rDigits = s.rawDigits != null ? s.rawDigits : (o.rawDigits != null ? o.rawDigits : null);
          const physStr = fmtValAuto(s.rawValues[idx], rDigits) + (s.rawUnit ? (' ' + s.rawUnit) : '');
          return physStr + ' (' + mainStr + ')';
        }
        return mainStr;
      };

      const w = Number(o.width) || 520;
      const h = Number(o.height) || 196;
      const compact = h <= 125;
      const padL = 58;
      const padR = 18;
      const padT = compact ? 20 : 22;
      const padB = compact ? 22 : 26;
      const plotW = Math.max(120, w - padL - padR);
      const plotH = Math.max(56, h - padT - padB);

      const MAX_AXIS_TICKS = 128;
      const xIsLog = o.xScale === 'log';
      const yIsLog = o.yScale === 'log';
      const firstXNum = xVals[0] == null || xVals[0] === '' ? NaN : Number(xVals[0]);
      const rawHasDc = xIsLog && Number.isFinite(firstXNum) && firstXNum <= 0;

      // Full data bounds (strictly reject NaN / Infinity / -Infinity so log ticks can never infinite-loop)
      let fullLogMin = 0;
      let fullLogMax = 1;
      if (xIsLog) {
        let minPos = Infinity;
        let maxPos = -Infinity;
        for (let i = 0; i < xVals.length; i += 1) {
          const n = xVals[i] == null || xVals[i] === '' ? NaN : Number(xVals[i]);
          if (Number.isFinite(n) && n > 0) {
            if (n < minPos) minPos = n;
            if (n > maxPos) maxPos = n;
          }
        }
        if (!Number.isFinite(minPos) || !Number.isFinite(maxPos)) {
          minPos = 1;
          maxPos = 10;
        }
        fullLogMin = Math.log10(minPos);
        fullLogMax = Math.log10(Math.max(maxPos, minPos * 1.1));
        if (!Number.isFinite(fullLogMin) || !Number.isFinite(fullLogMax) || fullLogMax <= fullLogMin) {
          fullLogMin = 0;
          fullLogMax = 1;
        }
      } else {
        let minX = Infinity;
        let maxX = -Infinity;
        for (let i = 0; i < xVals.length; i += 1) {
          const n = xVals[i] == null || xVals[i] === '' ? NaN : Number(xVals[i]);
          if (Number.isFinite(n)) {
            if (n < minX) minX = n;
            if (n > maxX) maxX = n;
          }
        }
        if (!Number.isFinite(minX) || !Number.isFinite(maxX)) {
          minX = 0;
          maxX = 1;
        }
        fullLogMin = minX;
        fullLogMax = maxX;
        if (fullLogMax - fullLogMin < 1e-9) fullLogMax = fullLogMin + 1;
      }

      // Active zoom domain
      const zoom = zoomByChart.get(chartId) || null;
      const isZoomed = Boolean(zoom && Number.isFinite(zoom.xMin) && Number.isFinite(zoom.xMax) && zoom.xMax > zoom.xMin);
      const hasDc = rawHasDc && (!isZoomed || Boolean(zoom.includeDc));

      let logXMin = isZoomed ? zoom.xMin : fullLogMin;
      let logXMax = isZoomed ? zoom.xMax : fullLogMax;
      if (!Number.isFinite(logXMin) || !Number.isFinite(logXMax) || logXMax - logXMin < 1e-9) {
        logXMin = fullLogMin;
        logXMax = fullLogMax;
      }

      const dcSlotW = hasDc ? Math.min(34, plotW * 0.08) : 0;
      const acStartX = padL + dcSlotW;
      const acPlotW = Math.max(60, plotW - dcSlotW);

      const xAtIndex = (idx) => {
        const raw = xVals[idx];
        const xv = raw == null || raw === '' ? NaN : Number(raw);
        if (xIsLog) {
          if (rawHasDc && idx === 0) return hasDc ? (padL + 4) : (padL - 999);
          if (!Number.isFinite(xv) || xv <= 0) return padL - 999;
          const lv = Math.log10(Math.max(xv, 1e-12));
          const frac = (lv - logXMin) / Math.max(logXMax - logXMin, 1e-9);
          return acStartX + frac * acPlotW;
        }
        if (!Number.isFinite(xv)) return padL - 999;
        const frac = (xv - logXMin) / Math.max(logXMax - logXMin, 1e-9);
        return padL + frac * plotW;
      };

      const isIndexVisible = (idx) => {
        if (rawHasDc && idx === 0) return hasDc;
        const raw = xVals[idx];
        const xv = raw == null || raw === '' ? NaN : Number(raw);
        if (!Number.isFinite(xv) || (xIsLog && xv <= 0)) return false;
        const keyVal = xIsLog ? Math.log10(Math.max(xv, 1e-12)) : xv;
        const eps = (logXMax - logXMin) * 0.002;
        return keyVal >= logXMin - eps && keyVal <= logXMax + eps;
      };

      // Y range calculation (computed across visible series & visible indices so toggling/zooming auto-rescales!)
      const allVals = [];
      for (let vs = 0; vs < visibleEntries.length; vs += 1) {
        const arr = visibleEntries[vs].s.values;
        for (let i = 0; i < Math.min(xVals.length, arr.length); i += 1) {
          if (isZoomed && !isIndexVisible(i)) continue;
          const n = arr[i] == null ? NaN : Number(arr[i]);
          if (Number.isFinite(n) && (!yIsLog || n > 0)) allVals.push(n);
        }
      }
      if (allVals.length === 0) {
        for (let vs = 0; vs < visibleEntries.length; vs += 1) {
          const arr = visibleEntries[vs].s.values;
          for (let i = 0; i < arr.length; i += 1) {
            const n = arr[i] == null ? NaN : Number(arr[i]);
            if (Number.isFinite(n) && (!yIsLog || n > 0)) allVals.push(n);
          }
        }
      }
      if (o.threshold && Number.isFinite(Number(o.threshold.value))) {
        const tv = Number(o.threshold.value);
        if ((!yIsLog || tv > 0) && (!o.fitSignal || !allVals.length || tv <= 2 * Math.max(...allVals))) allVals.push(tv);
      }

      let yLo;
      let yHi;
      if (yIsLog) {
        const posMax = allVals.length ? Math.max.apply(null, allVals) : 100;
        const floorCut = clampLogZero ? Math.max(1e-6, posMax * 1e-6) : 0;
        const sigVals = floorCut > 0 ? allVals.filter((v) => v >= floorCut) : allVals;
        const posMin = sigVals.length
          ? Math.min.apply(null, sigVals)
          : (allVals.length ? Math.min.apply(null, allVals) : 0.1);
        yLo = Math.floor(Math.log10(Math.max(posMin, clampLogZero ? 1e-6 : 1e-4)));
        yHi = Math.ceil(Math.log10(Math.max(posMax, posMin * 2)));
        if (!Number.isFinite(yLo) || !Number.isFinite(yHi)) {
          yLo = -1;
          yHi = 2;
        }
        if (yHi <= yLo) yHi = yLo + 1;
      } else {
        const optYMin = o.yMin != null && Number.isFinite(Number(o.yMin)) ? Number(o.yMin) : null;
        const optYMax = o.yMax != null && Number.isFinite(Number(o.yMax)) ? Number(o.yMax) : null;
        yLo = optYMin != null ? optYMin : (allVals.length ? Math.min.apply(null, allVals) : 0);
        yHi = optYMax != null ? optYMax : (allVals.length ? Math.max.apply(null, allVals) : 1);
        if (!Number.isFinite(yLo) || !Number.isFinite(yHi)) {
          yLo = 0;
          yHi = 1;
        }
        const minSpan = (o.fitSignal || allVals.length > 0) ? 1e-12 : 1e-6;
        if (yHi - yLo < minSpan) {
          yHi = yLo + (Math.abs(yLo) > 1 ? Math.abs(yLo) * 0.25 : 1);
        } else if (optYMax == null) {
          yHi = yHi + (yHi - yLo) * 0.1;
        }
      }

      const yAtVal = (val) => {
        const n = Number(val);
        if (yIsLog) {
          const lv = Math.log10(Math.max(n, Math.pow(10, yLo)));
          const frac = (lv - yLo) / Math.max(yHi - yLo, o.fitSignal ? 1e-12 : 1e-9);
          return padT + plotH - Math.max(0, Math.min(1, frac)) * plotH;
        }
        const frac = (n - yLo) / Math.max(yHi - yLo, o.fitSignal ? 1e-12 : 1e-9);
        return padT + plotH - Math.max(0, Math.min(1, frac)) * plotH;
      };

      // Y grid lines & ticks (hard iteration cap <= MAX_AXIS_TICKS)
      const yTickVals = [];
      if (yIsLog) {
        const span = Number.isFinite(yHi - yLo) ? Math.max(1, yHi - yLo) : 1;
        const step = Math.max(1, Math.ceil(span / 12), span > 5 ? 2 : 1);
        for (let p = yLo, iter = 0; p <= yHi && iter < MAX_AXIS_TICKS; p += step, iter += 1) {
          yTickVals.push(Math.pow(10, p));
        }
      } else {
        const steps = 4;
        for (let k = 0; k <= steps && k < MAX_AXIS_TICKS; k += 1) {
          yTickVals.push(yLo + (k / steps) * (yHi - yLo));
        }
      }

      const yGridSvg = yTickVals.map((tv) => {
        const py = yAtVal(tv).toFixed(1);
        const lbl = yIsLog ? fmtValAuto(tv, tv >= 1 ? 0 : null) : fmtValAuto(tv, o.yDigits);
        return '<line class="eds-mc-grid" x1="' + padL + '" y1="' + py + '" x2="' + (w - padR) + '" y2="' + py + '"/>' +
          '<text class="eds-mc-tick" x="' + (padL - 6) + '" y="' + (Number(py) + 4).toFixed(1) + '" text-anchor="end">' +
          escapeHtml(lbl) + '</text>';
      }).join('');

      // X grid lines & ticks (crisp even when zoomed within a single decade; hard cap <= MAX_AXIS_TICKS)
      const xTickItems = [];
      if (xIsLog) {
        if (hasDc) {
          xTickItems.push({ px: xAtIndex(0), label: 'DC' });
        }
        const decLo = Math.ceil(logXMin);
        const decHi = Math.floor(logXMax);
        const spanDec = logXMax - logXMin;
        if (Number.isFinite(decLo) && Number.isFinite(decHi) && Number.isFinite(spanDec) && decHi - decLo >= 1) {
          const decStep = Math.max(1, Math.ceil((decHi - decLo + 1) / MAX_AXIS_TICKS));
          for (let d = decLo, iter = 0; d <= decHi && iter < MAX_AXIS_TICKS; d += decStep, iter += 1) {
            const v = Math.pow(10, d);
            const frac = (d - logXMin) / Math.max(spanDec, 1e-9);
            xTickItems.push({
              px: acStartX + frac * acPlotW,
              label: o.xFormat === 'freq' ? fmtFreqShort(v) : fmtValAuto(v),
            });
          }
          const lastX = Math.pow(10, logXMax);
          if (Math.abs(logXMax - decHi) > 0.22 && xTickItems.length < MAX_AXIS_TICKS) {
            xTickItems.push({
              px: acStartX + acPlotW,
              label: o.xFormat === 'freq' ? fmtFreqShort(lastX) : fmtValAuto(lastX),
            });
          }
        } else {
          // Zoomed inside < 1.5 decades: place 4 evenly spaced log ticks
          const steps = 4;
          for (let k = 0; k <= steps && k < MAX_AXIS_TICKS; k += 1) {
            const frac = k / steps;
            const v = Math.pow(10, logXMin + frac * spanDec);
            xTickItems.push({
              px: acStartX + frac * acPlotW,
              label: o.xFormat === 'freq' ? fmtFreqShort(v) : fmtValAuto(v),
            });
          }
        }
      } else {
        const steps = 4;
        for (let k = 0; k <= steps && k < MAX_AXIS_TICKS; k += 1) {
          const frac = k / steps;
          const v = logXMin + frac * (logXMax - logXMin);
          xTickItems.push({
            px: padL + frac * plotW,
            label: fmtValAuto(v, 1),
          });
        }
      }

      const xGridSvg = xTickItems.map((tk) => {
        const isRightEdge = tk.px >= w - padR - 2;
        const anchor = isRightEdge ? 'end' : 'middle';
        return '<line class="eds-mc-grid" x1="' + tk.px.toFixed(1) + '" y1="' + padT + '" x2="' + tk.px.toFixed(1) + '" y2="' + (padT + plotH) + '"/>' +
          '<text class="eds-mc-tick" x="' + tk.px.toFixed(1) + '" y="' + (h - 9) + '" text-anchor="' + anchor + '">' + escapeHtml(tk.label) + '</text>';
      }).join('');

      // Vertical markers (f_RL crossover, SRF dip, anti-resonance peak)
      const markers = Array.isArray(o.markers) ? o.markers : [];
      const markersSvg = markers.map((mk, mIdx) => {
        if (mk == null || mk.xIndex == null || mk.xIndex < 0 || mk.xIndex >= xVals.length) return '';
        if (!isIndexVisible(mk.xIndex)) return '';
        const mx = xAtIndex(mk.xIndex);
        if (mx < padL || mx > w - padR) return '';
        const ly = padT + 12 + (mIdx % 2) * 13;
        const anchor = mx > w - padR - 58 ? 'end' : 'start';
        const tx = anchor === 'end' ? mx - 4 : mx + 4;
        return '<line class="eds-mc-marker" x1="' + mx.toFixed(1) + '" y1="' + padT + '" x2="' + mx.toFixed(1) + '" y2="' + (padT + plotH) + '"/>' +
          '<text class="eds-mc-marker-lbl" x="' + tx.toFixed(1) + '" y="' + ly + '" text-anchor="' + anchor + '">' + escapeHtml(mk.label || '') + '</text>';
      }).join('');

      // Optional horizontal threshold line
      let thresholdSvg = '';
      if (o.threshold && Number.isFinite(Number(o.threshold.value))) {
        const tv = Number(o.threshold.value);
        if (yIsLog ? tv > 0 : tv >= yLo && tv <= yHi) {
          const ty = yAtVal(tv);
          if (ty >= padT && ty <= padT + plotH) {
            thresholdSvg =
              '<line class="eds-mc-threshold" x1="' + padL + '" y1="' + ty.toFixed(1) + '" x2="' + (w - padR) + '" y2="' + ty.toFixed(1) + '"/>' +
              '<text class="eds-mc-threshold-lbl" x="' + (w - padR - 3) + '" y="' + Math.max(padT + 11, ty - 4).toFixed(1) + '" text-anchor="end">' +
              escapeHtml(o.threshold.label || '') + '</text>';
          }
        }
      }

      // Clip path so zoomed lines stay strictly inside plot box
      const clipId = 'edsMcClip_' + chartId.replace(/[^a-zA-Z0-9_-]/g, '_');
      const defsSvg = '<defs><clipPath id="' + clipId + '"><rect x="' + padL + '" y="' + (padT - 4) + '" width="' + plotW + '" height="' + (plotH + 8) + '"/></clipPath></defs>';

      // Optional shaded reference-plane gap / split intervals on linear spatial profile charts
      const gapSpans = (!xIsLog && Array.isArray(o.gapSpans)) ? o.gapSpans : [];
      const gapSpansSvg = gapSpans.length
        ? '<g clip-path="url(#' + clipId + ')">' + gapSpans.map((sp, gIdx) => {
            if (!Array.isArray(sp) || sp.length < 2) return '';
            const g0 = Number(sp[0]);
            const g1 = Number(sp[1]);
            if (!Number.isFinite(g0) || !Number.isFinite(g1) || g1 < g0) return '';
            const spanDom = Math.max(logXMax - logXMin, 1e-9);
            const gx0 = padL + ((g0 - logXMin) / spanDom) * plotW;
            const gx1 = padL + ((g1 - logXMin) / spanDom) * plotW;
            if (gx1 < padL || gx0 > w - padR) return '';
            const bx = Math.max(padL, gx0);
            const bw = Math.max(2, Math.min(w - padR, gx1) - bx);
            const lblX = Math.min(w - padR - 4, Math.max(padL + 4, bx + bw * 0.5));
            const anchor = lblX > w - padR - 42 ? 'end' : (lblX < padL + 42 ? 'start' : 'middle');
            return '<rect class="eds-mc-gap-band" x="' + bx.toFixed(1) + '" y="' + padT + '" width="' + bw.toFixed(1) + '" height="' + plotH + '" fill="var(--verdict-warn-bg)" opacity="0.45"/>' +
              '<line class="eds-mc-marker" x1="' + bx.toFixed(1) + '" y1="' + padT + '" x2="' + bx.toFixed(1) + '" y2="' + (padT + plotH) + '"/>' +
              (bw >= 4 ? '<line class="eds-mc-marker" x1="' + (bx + bw).toFixed(1) + '" y1="' + padT + '" x2="' + (bx + bw).toFixed(1) + '" y2="' + (padT + plotH) + '"/>' : '') +
              (gIdx === 0 ? '<text class="eds-mc-marker-lbl" x="' + lblX.toFixed(1) + '" y="' + (padT + 12) + '" text-anchor="' + anchor + '">参考层跨缝</text>' : '');
          }).join('') + '</g>'
        : '';

      // Data series polylines + sampled accessible markers (preserving original series color/dash index)
      const ptStride = Math.max(1, Math.floor(xVals.length / 7));
      const linesSvg = '<g clip-path="url(#' + clipId + ')">' + visibleEntries.map((entry) => {
        const s = entry.s;
        const sIdx = entry.origIdx;
        const cls = 's-' + (sIdx % 6);
        const dash = SERIES_DASH[sIdx % SERIES_DASH.length];
        const dashAttr = dash ? ' stroke-dasharray="' + dash + '"' : '';
        const mkKind = SERIES_MARKERS[sIdx % SERIES_MARKERS.length];
        const segParts = [];
        const ptParts = [];
        let openPath = false;
        for (let i = 0; i < Math.min(xVals.length, s.values.length); i += 1) {
          if (rawHasDc && i === 0 && !hasDc) {
            openPath = false;
            continue;
          }
          const rawX = xVals[i];
          const xv = rawX == null || rawX === '' ? NaN : Number(rawX);
          if (!Number.isFinite(xv) || (xIsLog && xv <= 0 && !(rawHasDc && i === 0))) {
            openPath = false;
            continue;
          }
          const v = s.values[i] == null ? NaN : Number(s.values[i]);
          if (!Number.isFinite(v) || (yIsLog && (clampLogZero ? v < 0 : v <= 0))) {
            openPath = false;
            continue;
          }
          const px = xAtIndex(i);
          const py = yAtVal(v);
          if (!Number.isFinite(px) || !Number.isFinite(py)) {
            openPath = false;
            continue;
          }
          segParts.push((openPath ? 'L' : 'M') + px.toFixed(1) + ' ' + py.toFixed(1));
          openPath = true;
          if (px >= padL - 2 && px <= w - padR + 2 && (i === 0 || i === xVals.length - 1 || i % ptStride === 0 || i === o.cursorIndex)) {
            ptParts.push(markerSvg(mkKind, px, py, cls));
          }
        }
        return (segParts.length > 1
          ? '<path class="eds-mc-line ' + cls + '" d="' + segParts.join(' ') + '"' + dashAttr + '/>'
          : '') + ptParts.join('');
      }).join('') + '</g>';

      // Synchronized cursor line
      let cursorSvg = '';
      const curIdx = (o.cursorIndex != null && o.cursorIndex >= 0 && o.cursorIndex < xVals.length)
        ? Number(o.cursorIndex)
        : null;
      if (curIdx != null && isIndexVisible(curIdx)) {
        const cx = xAtIndex(curIdx);
        if (cx >= padL && cx <= w - padR) {
          cursorSvg = '<line class="eds-mc-cursor" x1="' + cx.toFixed(1) + '" y1="' + padT + '" x2="' + cx.toFixed(1) + '" y2="' + (padT + plotH) + '"/>';
        }
      }

      // Pinned marker line + highlighted dots + callout bar
      const rawPin = pinByChart.has(chartId) ? pinByChart.get(chartId) : null;
      const pinIdx = (rawPin != null && rawPin >= 0 && rawPin < xVals.length) ? rawPin : null;
      let pinSvg = '';
      let pinBarHtml = '';
      if (pinIdx != null) {
        const pinXLabel = fmtXReadout(xVals[pinIdx], o.xFormat, o.xUnit);
        const pinItems = [];
        const pinDots = [];
        const px = xAtIndex(pinIdx);
        const pinVisible = isIndexVisible(pinIdx) && px >= padL && px <= w - padR;
        for (let vs = 0; vs < visibleEntries.length; vs += 1) {
          const entry = visibleEntries[vs];
          const s = entry.s;
          const sIdx = entry.origIdx;
          const v = s.values[pinIdx];
          const cls = 's-' + (sIdx % 6);
          if (pinVisible && v != null && Number.isFinite(Number(v)) && (!yIsLog || (clampLogZero ? Number(v) >= 0 : Number(v) > 0))) {
            pinDots.push(markerSvg(SERIES_MARKERS[sIdx % SERIES_MARKERS.length], px, yAtVal(v), cls, 1.45));
          }
          pinItems.push(
            '<span class="eds-mc-pin-val">' +
              legendSwatchSvg(sIdx) +
              '<span>' + escapeHtml(String(s.label || s.id || '')) + ':</span> ' +
              '<strong class="mono">' + escapeHtml(fmtSeriesReadout(s, pinIdx)) + '</strong>' +
            '</span>'
          );
        }
        if (pinVisible) {
          pinSvg = '<g class="eds-mc-pin-group">' +
            '<line class="eds-mc-pin-line" x1="' + px.toFixed(1) + '" y1="' + padT + '" x2="' + px.toFixed(1) + '" y2="' + (padT + plotH) + '"/>' +
            pinDots.join('') +
          '</g>';
        }
        pinBarHtml = '<div class="eds-mc-pin-callout">' +
          '<span class="eds-mc-pin-x mono">标定 @ ' + escapeHtml(pinXLabel) + '</span>' +
          '<span class="eds-mc-pin-vals">' + pinItems.join('') + '</span>' +
          '<button type="button" class="btn btn-xs btn-ghost eds-mc-unpin-btn" data-mc-unpin="' + escapeHtml(chartId) + '" title="取消标定">✕</button>' +
        '</div>';
      }

      // Legend with live cursor readout + zoom reset hint
      const zoomHintHtml = isZoomed
        ? '<button type="button" class="eds-mc-zoom-pill" data-mc-reset-zoom="' + escapeHtml(chartId) + '" title="点击或双击图表复原 X 轴范围">已放大 · 双击复原</button>'
        : '';

      const peakIndexOf = (s) => {
        if (!s || !Array.isArray(s.values) || s.values.length === 0) return 0;
        let bestI = 0;
        let bestAbs = -1;
        for (let i = 0; i < s.values.length; i += 1) {
          const n = Number(s.values[i]);
          if (Number.isFinite(n) && Math.abs(n) > bestAbs) {
            bestAbs = Math.abs(n);
            bestI = i;
          }
        }
        return bestI;
      };
      const canToggleLegend = seriesEntries.length > 1 && o.interactiveLegend !== false;
      const legendHtml = '<div class="eds-mc-legend-row">' +
        '<div class="eds-mc-legend">' + seriesEntries.map((entry) => {
          const s = entry.s;
          const sIdx = entry.origIdx;
          const fallbackIdx = o.legendReadout === 'peak' ? peakIndexOf(s) : (s.values.length - 1);
          const readIdx = pinIdx != null ? pinIdx : (curIdx != null ? curIdx : fallbackIdx);
          const vStr = fmtSeriesReadout(s, readIdx);
          const lbl = String(s.label || s.id || '');
          const actionHint = canToggleLegend
            ? (entry.hidden ? ' · 已隐藏（点击恢复显示并重缩放纵轴）' : ' · 点击隐藏该曲线并自动重缩放纵轴')
            : '';
          const tip = lbl + ': ' + vStr + actionHint;
          const toggleAttrs = canToggleLegend
            ? (' role="button" tabindex="0" aria-pressed="' + (entry.hidden ? 'false' : 'true') + '"' +
               ' data-mc-toggle-chart="' + escapeHtml(chartId) + '"' +
               ' data-mc-series-key="' + escapeHtml(entry.key) + '"')
            : '';
          const clsExtra = (canToggleLegend ? ' is-toggleable' : '') + (entry.hidden ? ' is-muted' : '');
          return '<span class="eds-mc-leg-item' + clsExtra + '"' + toggleAttrs + ' title="' + escapeHtml(tip) + '">' +
            legendSwatchSvg(sIdx) +
            '<span class="eds-mc-leg-label">' + escapeHtml(lbl) + '</span>' +
            '<span class="eds-mc-leg-val">' + escapeHtml(vStr) + '</span>' +
          '</span>';
        }).join('') + '</div>' +
        zoomHintHtml +
      '</div>';

      const yUnitSvg = o.yUnit
        ? '<text class="eds-mc-axis-lbl" x="' + (padL + 2) + '" y="' + (padT - 7) + '" text-anchor="start">' + escapeHtml(o.yUnit) + '</text>'
        : '';
      const xUnitSvg = o.xUnit
        ? '<text class="eds-mc-axis-lbl" x="' + (w - padR) + '" y="' + (padT - 7) + '" text-anchor="end">' + escapeHtml(o.xUnit) + '</text>'
        : '';

      const hitAttr = ' data-mc-chart-id="' + escapeHtml(chartId) + '"' +
        (o.interactiveFreq ? ' data-gnd-freq-hit="1"' : '') +
        ' data-pad-l="' + padL + '" data-pad-r="' + padR + '" data-ac-start="' + acStartX.toFixed(2) +
        '" data-ac-w="' + acPlotW.toFixed(2) + '" data-has-dc="' + (hasDc ? '1' : '0') +
        '" data-log-min="' + logXMin.toFixed(6) + '" data-log-max="' + logXMax.toFixed(6) + '" data-vb-w="' + w + '"';

      const allHiddenNoticeSvg = allSeriesHidden
        ? '<text class="eds-mc-axis-lbl" x="' + (padL + plotW / 2).toFixed(1) + '" y="' + (padT + plotH / 2).toFixed(1) + '" text-anchor="middle">已隐藏全部曲线，点击上方图例恢复显示</text>'
        : '';

      const hoverOverlaySvg =
        '<line class="eds-mc-hover-line" x1="0" y1="' + padT + '" x2="0" y2="' + (padT + plotH) + '" style="display:none"/>' +
        '<g class="eds-mc-hover-dots" style="display:none"></g>' +
        '<rect class="eds-mc-brush" x="' + padL + '" y="' + padT + '" width="0" height="' + plotH + '" style="display:none"/>' +
        '<rect class="eds-mc-hit" x="' + padL + '" y="' + padT + '" width="' + plotW + '" height="' + plotH + '"' + hitAttr + '/>';

      // Save chart metadata for interactive handlers
      chartMeta.set(chartId, {
        chartId,
        xVals,
        series,
        seriesEntries,
        visibleEntries,
        allKeys: seriesEntries.map((e) => e.key),
        clampLogZero,
        fmtSeriesReadout,
        xIsLog,
        yIsLog,
        xFormat: o.xFormat || 'num',
        xUnit: o.xUnit || '',
        yUnit: o.yUnit || '',
        yDigits: o.yDigits != null ? o.yDigits : null,
        interactiveFreq: Boolean(o.interactiveFreq),
        rawHasDc,
        hasDc,
        w,
        h,
        padL,
        padR,
        padT,
        padB,
        plotW,
        plotH,
        acStartX,
        acPlotW,
        logXMin,
        logXMax,
        xAtIndex,
        yAtVal,
      });

      return '<div class="eds-mc-wrap" data-chart-id="' + escapeHtml(chartId) + '">' +
        legendHtml +
        '<div class="eds-mc-stage">' +
          '<svg class="eds-mc-svg" viewBox="0 0 ' + w + ' ' + h + '" role="img" aria-label="' + escapeHtml(o.ariaLabel || '多序列工程曲线') + '">' +
            defsSvg +
            yGridSvg +
            xGridSvg +
            '<line class="eds-mc-axis" x1="' + padL + '" y1="' + padT + '" x2="' + padL + '" y2="' + (padT + plotH) + '"/>' +
            '<line class="eds-mc-axis" x1="' + padL + '" y1="' + (padT + plotH) + '" x2="' + (w - padR) + '" y2="' + (padT + plotH) + '"/>' +
            yUnitSvg +
            xUnitSvg +
            gapSpansSvg +
            thresholdSvg +
            markersSvg +
            linesSvg +
            allHiddenNoticeSvg +
            cursorSvg +
            pinSvg +
            hoverOverlaySvg +
          '</svg>' +
          '<div class="eds-mc-tooltip" hidden></div>' +
        '</div>' +
        pinBarHtml +
      '</div>';
    }

    function vbXToDataCoord(meta, vbX) {
      if (meta.xIsLog) {
        if (meta.hasDc && vbX < meta.acStartX - 6) {
          return { isDc: true, val: meta.logXMin };
        }
        const frac = Math.max(0, Math.min(1, (vbX - meta.acStartX) / Math.max(meta.acPlotW, 1)));
        return { isDc: false, val: meta.logXMin + frac * (meta.logXMax - meta.logXMin) };
      }
      const frac = Math.max(0, Math.min(1, (vbX - meta.padL) / Math.max(meta.plotW, 1)));
      return { isDc: false, val: meta.logXMin + frac * (meta.logXMax - meta.logXMin) };
    }

    function nearestIndexForVbX(meta, vbX) {
      const coord = vbXToDataCoord(meta, vbX);
      if (coord.isDc && meta.rawHasDc) return 0;
      let bestIdx = meta.rawHasDc ? 1 : 0;
      let bestDist = Infinity;
      for (let i = (meta.rawHasDc ? 1 : 0); i < meta.xVals.length; i += 1) {
        const raw = meta.xVals[i];
        const xv = raw == null || raw === '' ? NaN : Number(raw);
        if (!Number.isFinite(xv) || (meta.xIsLog && xv <= 0)) continue;
        const keyVal = meta.xIsLog ? Math.log10(xv) : xv;
        const d = Math.abs(keyVal - coord.val);
        if (d < bestDist) {
          bestDist = d;
          bestIdx = i;
        }
      }
      return bestIdx;
    }

    function clientXToVbX(hitRect, meta, clientX) {
      const box = hitRect.getBoundingClientRect();
      if (!box || box.width <= 0) return meta.padL;
      const frac = Math.max(0, Math.min(1, (clientX - box.left) / box.width));
      return meta.padL + frac * meta.plotW;
    }

    function bindInteractions(containerEl, callbacks) {
      if (!containerEl || !containerEl.addEventListener) return;
      const cb = callbacks || {};
      const onFreqCursor = typeof cb.onFreqCursor === 'function' ? cb.onFreqCursor : null;
      const onRerender = typeof cb.onRerender === 'function' ? cb.onRerender : null;

      // Persistent delegated dblclick on container so inner SVG re-render never swallows double-click reset
      containerEl._mcOnRerender = onRerender;
      if (!containerEl.dataset.mcDblBound) {
        containerEl.dataset.mcDblBound = '1';
        containerEl.addEventListener('dblclick', (ev) => {
          const wrapEl = ev.target && ev.target.closest ? ev.target.closest('.eds-mc-wrap[data-chart-id]') : null;
          if (!wrapEl) return;
          const cid = wrapEl.getAttribute('data-chart-id');
          if (cid && zoomByChart.has(cid)) {
            ev.preventDefault();
            zoomByChart.delete(cid);
            lastClickByChart.delete(cid);
            if (typeof containerEl._mcOnRerender === 'function') containerEl._mcOnRerender();
          }
        });
      }

      containerEl.querySelectorAll('[data-mc-reset-zoom]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const cid = btn.getAttribute('data-mc-reset-zoom');
          if (cid) zoomByChart.delete(cid);
          if (onRerender) onRerender();
        });
      });

      containerEl.querySelectorAll('[data-mc-unpin]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const cid = btn.getAttribute('data-mc-unpin');
          if (cid) pinByChart.delete(cid);
          if (onRerender) onRerender();
        });
      });

      const onSeriesToggle = typeof cb.onSeriesToggle === 'function' ? cb.onSeriesToggle : null;
      containerEl.querySelectorAll('[data-mc-toggle-chart]').forEach((item) => {
        const handleToggle = (ev) => {
          ev.preventDefault();
          ev.stopPropagation();
          const cid = item.getAttribute('data-mc-toggle-chart');
          const skey = item.getAttribute('data-mc-series-key');
          if (!cid || skey == null) return;
          const meta = chartMeta.get(cid);
          const hiddenList = toggleSeries(cid, skey, meta ? meta.allKeys : null);
          if (onSeriesToggle) onSeriesToggle(cid, hiddenList);
          if (onRerender) onRerender();
        };
        item.addEventListener('click', handleToggle);
        item.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter' || ev.key === ' ') handleToggle(ev);
        });
      });

      containerEl.querySelectorAll('.eds-mc-wrap[data-chart-id]').forEach((wrap) => {
        const cid = wrap.getAttribute('data-chart-id');
        const meta = chartMeta.get(cid);
        const hitRect = wrap.querySelector('.eds-mc-hit');
        const hoverLine = wrap.querySelector('.eds-mc-hover-line');
        const hoverDots = wrap.querySelector('.eds-mc-hover-dots');
        const brushRect = wrap.querySelector('.eds-mc-brush');
        const tooltip = wrap.querySelector('.eds-mc-tooltip');
        const stage = wrap.querySelector('.eds-mc-stage');
        if (!meta || !hitRect || !hoverLine || !hoverDots || !brushRect || !tooltip || !stage) return;

        let dragging = false;
        let dragMoved = false;
        let startClientX = 0;
        let startVbX = 0;
        let curVbX = 0;

        const hideHover = () => {
          hoverLine.style.display = 'none';
          hoverDots.style.display = 'none';
          tooltip.hidden = true;
        };

        const showHoverAt = (clientX, clientY) => {
          if (!meta.visibleEntries || meta.visibleEntries.length === 0) {
            hideHover();
            return;
          }
          const vbX = clientXToVbX(hitRect, meta, clientX);
          const idx = nearestIndexForVbX(meta, vbX);
          const px = meta.xAtIndex(idx);
          if (px < meta.padL - 2 || px > meta.w - meta.padR + 2) {
            hideHover();
            return;
          }
          hoverLine.setAttribute('x1', px.toFixed(1));
          hoverLine.setAttribute('x2', px.toFixed(1));
          hoverLine.style.display = '';

          const dotParts = [];
          const tipRows = [];
          const activeList = Array.isArray(meta.visibleEntries)
            ? meta.visibleEntries
            : meta.series.map((s, sIdx) => ({ s, origIdx: sIdx }));
          for (let vs = 0; vs < activeList.length; vs += 1) {
            const entry = activeList[vs];
            const s = entry.s;
            const sIdx = entry.origIdx;
            const v = s.values[idx] == null ? NaN : Number(s.values[idx]);
            const cls = 's-' + (sIdx % 6);
            if (Number.isFinite(v) && (!meta.yIsLog || (meta.clampLogZero ? v >= 0 : v > 0))) {
              const py = meta.yAtVal(v);
              dotParts.push(markerSvg(SERIES_MARKERS[sIdx % SERIES_MARKERS.length], px, py, cls, 1.35));
            }
            const valReadout = typeof meta.fmtSeriesReadout === 'function'
              ? meta.fmtSeriesReadout(s, idx)
              : (fmtValAuto(v, meta.yDigits) + (meta.yUnit ? (' ' + meta.yUnit) : ''));
            tipRows.push(
              '<div class="eds-mc-tip-row">' +
                legendSwatchSvg(sIdx) +
                '<span class="eds-mc-tip-lbl">' + escapeHtml(String(s.label || s.id || '')) + '</span>' +
                '<span class="eds-mc-tip-val mono">' + escapeHtml(valReadout) + '</span>' +
              '</div>'
            );
          }
          hoverDots.innerHTML = dotParts.join('');
          hoverDots.style.display = '';

          const xLabel = fmtXReadout(meta.xVals[idx], meta.xFormat, meta.xUnit);
          tooltip.innerHTML = '<div class="eds-mc-tip-head mono">' + escapeHtml(xLabel) + '</div>' + tipRows.join('');
          tooltip.hidden = false;

          const stageBox = stage.getBoundingClientRect();
          const relX = clientX - stageBox.left;
          const relY = clientY - stageBox.top;
          const tipW = tooltip.offsetWidth || 168;
          const tipH = tooltip.offsetHeight || 60;
          const placeLeft = relX + tipW + 14 > stageBox.width;
          const leftPx = Math.max(4, Math.min(stageBox.width - tipW - 4, placeLeft ? (relX - tipW - 10) : (relX + 10)));
          const topPx = Math.max(4, Math.min(stageBox.height - tipH - 4, relY - tipH / 2));
          tooltip.style.left = leftPx + 'px';
          tooltip.style.top = topPx + 'px';
        };

        hitRect.addEventListener('pointerdown', (ev) => {
          if (ev.button !== 0) return;
          ev.preventDefault();
          dragging = true;
          dragMoved = false;
          startClientX = ev.clientX;
          startVbX = clientXToVbX(hitRect, meta, ev.clientX);
          curVbX = startVbX;
          if (typeof hitRect.setPointerCapture === 'function') {
            try { hitRect.setPointerCapture(ev.pointerId); } catch (_) {}
          }
        });

        hitRect.addEventListener('pointermove', (ev) => {
          if (dragging) {
            curVbX = clientXToVbX(hitRect, meta, ev.clientX);
            if (Math.abs(ev.clientX - startClientX) >= 6) {
              dragMoved = true;
              hideHover();
              const x0 = Math.min(startVbX, curVbX);
              const bw = Math.abs(curVbX - startVbX);
              brushRect.setAttribute('x', x0.toFixed(1));
              brushRect.setAttribute('width', bw.toFixed(1));
              brushRect.style.display = '';
            }
            return;
          }
          showHoverAt(ev.clientX, ev.clientY);
        });

        const finishPointer = (ev, cancelled) => {
          if (!dragging) return;
          dragging = false;
          brushRect.style.display = 'none';
          if (ev && typeof hitRect.releasePointerCapture === 'function') {
            try { hitRect.releasePointerCapture(ev.pointerId); } catch (_) {}
          }
          if (cancelled) return;
          if (dragMoved) {
            const x0 = Math.min(startVbX, curVbX);
            const x1 = Math.max(startVbX, curVbX);
            const c0 = vbXToDataCoord(meta, x0);
            const c1 = vbXToDataCoord(meta, x1);
            if (c1.val > c0.val + 1e-6) {
              zoomByChart.set(cid, {
                xMin: c0.val,
                xMax: c1.val,
                includeDc: Boolean(c0.isDc),
              });
              if (onRerender) onRerender();
            }
          } else {
            const now = Date.now();
            const prevClick = lastClickByChart.get(cid);
            if (prevClick && (now - prevClick.time) < 340) {
              lastClickByChart.delete(cid);
              if (prevClick.hadPin) pinByChart.set(cid, prevClick.prevPin);
              else pinByChart.delete(cid);
              if (zoomByChart.has(cid)) {
                zoomByChart.delete(cid);
              }
              if (onRerender) onRerender();
              return;
            }
            const hadPin = pinByChart.has(cid);
            const prevPin = hadPin ? pinByChart.get(cid) : null;
            lastClickByChart.set(cid, { time: now, hadPin, prevPin });

            const idx = nearestIndexForVbX(meta, startVbX);
            if (pinByChart.get(cid) === idx) {
              pinByChart.delete(cid);
            } else {
              pinByChart.set(cid, idx);
            }
            if (meta.interactiveFreq && onFreqCursor) {
              onFreqCursor(idx);
            } else if (onRerender) {
              onRerender();
            }
          }
        };

        hitRect.addEventListener('pointerup', (ev) => finishPointer(ev, false));
        hitRect.addEventListener('pointercancel', (ev) => finishPointer(ev, true));
        hitRect.addEventListener('pointerleave', () => {
          if (!dragging) hideHover();
        });
        hitRect.addEventListener('dblclick', (ev) => {
          ev.preventDefault();
          if (zoomByChart.has(cid)) {
            zoomByChart.delete(cid);
            if (onRerender) onRerender();
          }
        });
      });
    }

    // A result owns its metadata, pins and zoom. Keep IDs stable across redraws
    // without retaining arrays from previous studies in the workbench maps.
    function mount(container, draw, onFreqCursor) {
      const group = createCharts();
      const prefix = 'study_' + Math.random().toString(36).slice(2) + '_';
      const sizes = [];
      // CSS owns the available area. Rebuild the SVG in CSS pixels so the
      // axis labels and hit targets keep their size even on ultrawide panels.
      const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(entries => {
        let changed = false;
        for (const { target } of entries) {
          if (!target.isConnected || !container.contains(target)) {
            observer.unobserve(target);
            continue;
          }
          const index = Number(target.getAttribute('data-plot-index'));
          const width = target.clientWidth, height = target.clientHeight;
          if (width < 200 || height < 96) continue;
          if (sizes[index]?.width === width && sizes[index]?.height === height) continue;
          sizes[index] = { width, height };
          changed = true;
        }
        if (changed) redraw();
      });
      const redraw = () => {
        observer?.disconnect();
        let index = 0;
        container.innerHTML = draw(options => {
          const i = index++;
          return group.render({ ...options, ...sizes[i], chartId: prefix + i });
        });
        if (observer) container.querySelectorAll('.eds-mc-stage').forEach((stage, i) => {
          if (getComputedStyle(stage).getPropertyValue('--study-plot-height')) {
            stage.dataset.plotIndex = i;
            observer.observe(stage);
          }
        });
        EDS.annotateTerms?.(container);
        group.bindInteractions(container, { onRerender: redraw, onFreqCursor });
      };
      redraw();
      return redraw;
    }

    function clientXToFreqIndex(hitRect, clientX, frequenciesHz) {
      if (!hitRect || !Array.isArray(frequenciesHz) || frequenciesHz.length === 0) return 0;
      const box = hitRect.getBoundingClientRect();
      if (!box || box.width <= 0) return 0;
      const vbW = Number(hitRect.getAttribute('data-vb-w')) || 520;
      const padL = Number(hitRect.getAttribute('data-pad-l')) || 56;
      const padR = Number(hitRect.getAttribute('data-pad-r')) || 16;
      const plotW = Math.max(1, vbW - padL - padR);
      const fracInPlot = Math.max(0, Math.min(1, (clientX - box.left) / box.width));
      const vbX = padL + fracInPlot * plotW;

      const hasDc = hitRect.getAttribute('data-has-dc') === '1';
      const acStart = Number(hitRect.getAttribute('data-ac-start')) || padL;
      const acW = Number(hitRect.getAttribute('data-ac-w')) || plotW;
      if (hasDc && vbX < acStart - 6) return 0;

      const logMin = Number(hitRect.getAttribute('data-log-min')) || 4;
      const logMax = Number(hitRect.getAttribute('data-log-max')) || 8.5;
      const acFrac = Math.max(0, Math.min(1, (vbX - acStart) / Math.max(acW, 1)));
      const targetLog = logMin + acFrac * (logMax - logMin);

      let bestIdx = hasDc ? 1 : 0;
      let bestDist = Infinity;
      for (let i = (hasDc ? 1 : 0); i < frequenciesHz.length; i += 1) {
        const f = Number(frequenciesHz[i]);
        if (f <= 0) continue;
        const d = Math.abs(Math.log10(f) - targetLog);
        if (d < bestDist) {
          bestDist = d;
          bestIdx = i;
        }
      }
      return bestIdx;
    }

    return {
      render,
      mount,
      bindInteractions,
      resetAll,
      resetZoom,
      getHiddenSeries,
      setHiddenSeries,
      toggleSeries,
      fmtFreqShort,
      fmtValAuto,
      clientXToFreqIndex,
    };
  })();
