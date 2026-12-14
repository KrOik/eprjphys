  // ===== EDS MultiCurveChart: Pure-SVG Scientific Multi-Series Curve Renderer =====
  // Zero raw hex colors (EDS --series-1..6 & --chart-cursor tokens only), >=11px floor,
  // color-blind accessible dash + marker styles, log-frequency with DC anchor, and
  // synchronized frequency cursor callbacks.
  const GndCharts = (() => {
    const SERIES_DASH = ['', '6 3', '2 2', '8 3 2 3', '10 3', '4 2 2 2'];
    const SERIES_MARKERS = ['circle', 'square', 'diamond', 'triangle', 'circle', 'square'];

    function fmtFreqShort(hz) {
      const f = Number(hz);
      if (!Number.isFinite(f) || f <= 0) return 'DC';
      if (f >= 1e9) return (f / 1e9).toFixed(f >= 1e10 ? 0 : 1) + 'G';
      if (f >= 1e6) return (f / 1e6).toFixed(f >= 1e7 ? 0 : 1) + 'M';
      if (f >= 1e3) return (f / 1e3).toFixed(f >= 1e4 ? 0 : 1) + 'k';
      return f.toFixed(0);
    }

    function fmtValAuto(v, digits) {
      const n = Number(v);
      if (!Number.isFinite(n)) return '—';
      if (digits != null) return n.toFixed(digits);
      const a = Math.abs(n);
      if (a === 0) return '0';
      if (a >= 1000) return n.toFixed(0);
      if (a >= 100) return n.toFixed(1);
      if (a >= 1) return n.toFixed(2);
      return n.toFixed(3);
    }

    function markerSvg(kind, cx, cy, cls) {
      const x = Number(cx);
      const y = Number(cy);
      if (kind === 'square') {
        return '<rect class="eds-mc-pt ' + cls + '" x="' + (x - 3).toFixed(1) + '" y="' + (y - 3).toFixed(1) + '" width="6" height="6"/>';
      }
      if (kind === 'diamond') {
        const pts = [
          x.toFixed(1) + ',' + (y - 3.8).toFixed(1),
          (x + 3.8).toFixed(1) + ',' + y.toFixed(1),
          x.toFixed(1) + ',' + (y + 3.8).toFixed(1),
          (x - 3.8).toFixed(1) + ',' + y.toFixed(1),
        ].join(' ');
        return '<polygon class="eds-mc-pt ' + cls + '" points="' + pts + '"/>';
      }
      if (kind === 'triangle') {
        const pts = [
          x.toFixed(1) + ',' + (y - 3.8).toFixed(1),
          (x + 3.6).toFixed(1) + ',' + (y + 3.2).toFixed(1),
          (x - 3.6).toFixed(1) + ',' + (y + 3.2).toFixed(1),
        ].join(' ');
        return '<polygon class="eds-mc-pt ' + cls + '" points="' + pts + '"/>';
      }
      return '<circle class="eds-mc-pt ' + cls + '" cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="3.2"/>';
    }

    function legendSwatchSvg(idx) {
      const cls = 's-' + (idx % 6);
      const dash = SERIES_DASH[idx % SERIES_DASH.length];
      const dashAttr = dash ? ' stroke-dasharray="' + dash + '"' : '';
      return '<svg width="20" height="10" viewBox="0 0 20 10" aria-hidden="true">' +
        '<line class="eds-mc-line ' + cls + '" x1="1" y1="5" x2="19" y2="5"' + dashAttr + '/>' +
        markerSvg(SERIES_MARKERS[idx % SERIES_MARKERS.length], 10, 5, cls) +
      '</svg>';
    }

    /**
     * Render a pure-SVG scientific multi-series curve chart.
     *
     * opts:
     * - chartId: string
     * - xValues: number[] (frequencies in Hz, distances in mm, or t_r in ns)
     * - xScale: 'log' | 'linear' (for 'log', xValues[0] === 0 gets a dedicated DC slot)
     * - xFormat: 'freq' | 'num'
     * - xUnit: string
     * - yScale: 'log' | 'linear'
     * - yUnit: string
     * - yMin: number | null (optional fixed lower bound, e.g. 0 for %)
     * - yMax: number | null (optional fixed upper bound, e.g. 100 for %)
     * - yDigits: number | null
     * - series: [{ id, label, values: number[] }]
     * - markers: [{ xIndex, label }]
     * - threshold: { value: number, label: string } | null
     * - cursorIndex: number | null
     * - width: number (default 520)
     * - height: number (default 196)
     * - interactiveFreq: boolean (attaches data-chart-freq-interactive for synced cursor)
     */
    function render(opts) {
      const o = opts || {};
      const xVals = Array.isArray(o.xValues) ? o.xValues : [];
      const series = Array.isArray(o.series) ? o.series.filter((s) => s && Array.isArray(s.values)) : [];
      if (xVals.length < 2 || series.length === 0) {
        return EDS.EmptyState({ title: '暂无曲线数据', description: '运行地回流扫描后将绘制该组曲线。' });
      }

      const w = Number(o.width) || 520;
      const h = Number(o.height) || 196;
      const compact = h <= 125;
      const padL = 54;
      const padR = 14;
      const padT = compact ? 16 : 18;
      const padB = compact ? 22 : 26;
      const plotW = Math.max(120, w - padL - padR);
      const plotH = Math.max(56, h - padT - padB);

      const xIsLog = o.xScale === 'log';
      const yIsLog = o.yScale === 'log';
      const hasDc = xIsLog && Number(xVals[0]) <= 0;

      // X mapping (supports DC left anchor + log decades for AC points)
      let logXMin = 0;
      let logXMax = 1;
      const dcSlotW = hasDc ? Math.min(34, plotW * 0.08) : 0;
      const acStartX = padL + dcSlotW;
      const acPlotW = Math.max(60, plotW - dcSlotW);

      if (xIsLog) {
        const posXs = xVals.filter((v) => Number(v) > 0);
        const minPos = posXs.length ? Math.min.apply(null, posXs) : 1;
        const maxPos = posXs.length ? Math.max.apply(null, posXs) : 10;
        logXMin = Math.log10(minPos);
        logXMax = Math.log10(Math.max(maxPos, minPos * 1.1));
      } else {
        logXMin = Math.min.apply(null, xVals);
        logXMax = Math.max.apply(null, xVals);
        if (logXMax - logXMin < 1e-9) logXMax = logXMin + 1;
      }

      const xAtIndex = (idx) => {
        const xv = Number(xVals[idx]);
        if (xIsLog) {
          if (hasDc && idx === 0) return padL + 4;
          const lv = Math.log10(Math.max(xv, Math.pow(10, logXMin)));
          const frac = (lv - logXMin) / Math.max(logXMax - logXMin, 1e-9);
          return acStartX + Math.max(0, Math.min(1, frac)) * acPlotW;
        }
        const frac = (xv - logXMin) / Math.max(logXMax - logXMin, 1e-9);
        return padL + Math.max(0, Math.min(1, frac)) * plotW;
      };

      // Y range calculation
      const allVals = [];
      for (let s = 0; s < series.length; s += 1) {
        const arr = series[s].values;
        for (let i = 0; i < arr.length; i += 1) {
          const n = Number(arr[i]);
          if (Number.isFinite(n) && (!yIsLog || n > 0)) allVals.push(n);
        }
      }
      if (o.threshold && Number.isFinite(Number(o.threshold.value))) {
        const tv = Number(o.threshold.value);
        if (!yIsLog || tv > 0) allVals.push(tv);
      }

      let yLo;
      let yHi;
      if (yIsLog) {
        const posMin = allVals.length ? Math.min.apply(null, allVals) : 0.1;
        const posMax = allVals.length ? Math.max.apply(null, allVals) : 100;
        yLo = Math.floor(Math.log10(Math.max(posMin, 1e-4)));
        yHi = Math.ceil(Math.log10(Math.max(posMax, posMin * 2)));
        if (yHi <= yLo) yHi = yLo + 1;
      } else {
        yLo = o.yMin != null ? Number(o.yMin) : (allVals.length ? Math.min.apply(null, allVals) : 0);
        yHi = o.yMax != null ? Number(o.yMax) : (allVals.length ? Math.max.apply(null, allVals) : 1);
        if (yHi - yLo < 1e-6) {
          yHi = yLo + (Math.abs(yLo) > 1 ? Math.abs(yLo) * 0.25 : 1);
        } else if (o.yMax == null) {
          yHi = yHi + (yHi - yLo) * 0.1;
        }
      }

      const yAtVal = (val) => {
        const n = Number(val);
        if (yIsLog) {
          const lv = Math.log10(Math.max(n, Math.pow(10, yLo)));
          const frac = (lv - yLo) / Math.max(yHi - yLo, 1e-9);
          return padT + plotH - Math.max(0, Math.min(1, frac)) * plotH;
        }
        const frac = (n - yLo) / Math.max(yHi - yLo, 1e-9);
        return padT + plotH - Math.max(0, Math.min(1, frac)) * plotH;
      };

      // Y grid lines & ticks
      const yTickVals = [];
      if (yIsLog) {
        const span = yHi - yLo;
        const step = span > 5 ? 2 : 1;
        for (let p = yLo; p <= yHi; p += step) yTickVals.push(Math.pow(10, p));
      } else {
        const steps = 4;
        for (let k = 0; k <= steps; k += 1) {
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

      // X grid lines & ticks
      const xTickItems = [];
      if (xIsLog) {
        if (hasDc) {
          xTickItems.push({ px: xAtIndex(0), label: 'DC' });
        }
        const decLo = Math.ceil(logXMin);
        const decHi = Math.floor(logXMax);
        for (let d = decLo; d <= decHi; d += 1) {
          const v = Math.pow(10, d);
          const frac = (d - logXMin) / Math.max(logXMax - logXMin, 1e-9);
          xTickItems.push({
            px: acStartX + frac * acPlotW,
            label: o.xFormat === 'freq' ? fmtFreqShort(v) : fmtValAuto(v),
          });
        }
        const lastX = xVals[xVals.length - 1];
        if (lastX > 0 && Math.abs(Math.log10(lastX) - decHi) > 0.22) {
          xTickItems.push({
            px: xAtIndex(xVals.length - 1),
            label: o.xFormat === 'freq' ? fmtFreqShort(lastX) : fmtValAuto(lastX),
          });
        }
      } else {
        const steps = 4;
        for (let k = 0; k <= steps; k += 1) {
          const frac = k / steps;
          const v = logXMin + frac * (logXMax - logXMin);
          xTickItems.push({
            px: padL + frac * plotW,
            label: fmtValAuto(v, 1),
          });
        }
      }

      const xGridSvg = xTickItems.map((tk) =>
        '<line class="eds-mc-grid" x1="' + tk.px.toFixed(1) + '" y1="' + padT + '" x2="' + tk.px.toFixed(1) + '" y2="' + (padT + plotH) + '"/>' +
        '<text class="eds-mc-tick" x="' + tk.px.toFixed(1) + '" y="' + (h - 9) + '" text-anchor="middle">' + escapeHtml(tk.label) + '</text>'
      ).join('');

      // Vertical markers (f_RL crossover, SRF dip, anti-resonance peak)
      const markers = Array.isArray(o.markers) ? o.markers : [];
      const markersSvg = markers.map((mk, mIdx) => {
        if (mk == null || mk.xIndex == null || mk.xIndex < 0 || mk.xIndex >= xVals.length) return '';
        const mx = xAtIndex(mk.xIndex);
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
        if (!yIsLog || tv > 0) {
          const ty = yAtVal(tv);
          if (ty >= padT && ty <= padT + plotH) {
            thresholdSvg =
              '<line class="eds-mc-threshold" x1="' + padL + '" y1="' + ty.toFixed(1) + '" x2="' + (w - padR) + '" y2="' + ty.toFixed(1) + '"/>' +
              '<text class="eds-mc-threshold-lbl" x="' + (w - padR - 3) + '" y="' + Math.max(padT + 11, ty - 4).toFixed(1) + '" text-anchor="end">' +
              escapeHtml(o.threshold.label || '') + '</text>';
          }
        }
      }

      // Data series polylines + sampled accessible markers
      const ptStride = Math.max(1, Math.floor(xVals.length / 7));
      const linesSvg = series.map((s, sIdx) => {
        const cls = 's-' + (sIdx % 6);
        const dash = SERIES_DASH[sIdx % SERIES_DASH.length];
        const dashAttr = dash ? ' stroke-dasharray="' + dash + '"' : '';
        const mkKind = SERIES_MARKERS[sIdx % SERIES_MARKERS.length];
        const segParts = [];
        const ptParts = [];
        let openPath = false;
        for (let i = 0; i < Math.min(xVals.length, s.values.length); i += 1) {
          const v = Number(s.values[i]);
          if (!Number.isFinite(v) || (yIsLog && v <= 0)) {
            openPath = false;
            continue;
          }
          const px = xAtIndex(i);
          const py = yAtVal(v);
          segParts.push((openPath ? 'L' : 'M') + px.toFixed(1) + ' ' + py.toFixed(1));
          openPath = true;
          if (i === 0 || i === xVals.length - 1 || i % ptStride === 0 || i === o.cursorIndex) {
            ptParts.push(markerSvg(mkKind, px, py, cls));
          }
        }
        return (segParts.length > 1
          ? '<path class="eds-mc-line ' + cls + '" d="' + segParts.join(' ') + '"' + dashAttr + '/>'
          : '') + ptParts.join('');
      }).join('');

      // Synchronized cursor line
      let cursorSvg = '';
      const curIdx = (o.cursorIndex != null && o.cursorIndex >= 0 && o.cursorIndex < xVals.length)
        ? Number(o.cursorIndex)
        : null;
      if (curIdx != null) {
        const cx = xAtIndex(curIdx).toFixed(1);
        cursorSvg = '<line class="eds-mc-cursor" x1="' + cx + '" y1="' + padT + '" x2="' + cx + '" y2="' + (padT + plotH) + '"/>';
      }

      // Legend with live cursor readout and full-text hover tooltip
      const legendHtml = '<div class="eds-mc-legend">' + series.map((s, sIdx) => {
        const readIdx = curIdx != null ? curIdx : (s.values.length - 1);
        const rv = s.values[readIdx];
        const vStr = fmtValAuto(rv, o.yDigits) + (o.yUnit ? (' ' + o.yUnit) : '');
        const lbl = String(s.label || s.id || '');
        const tip = lbl + ': ' + vStr;
        return '<span class="eds-mc-leg-item" title="' + escapeHtml(tip) + '">' +
          legendSwatchSvg(sIdx) +
          '<span class="eds-mc-leg-label">' + escapeHtml(lbl) + '</span>' +
          '<span class="eds-mc-leg-val">' + escapeHtml(vStr) + '</span>' +
        '</span>';
      }).join('') + '</div>';

      const yUnitSvg = o.yUnit
        ? '<text class="eds-mc-axis-lbl" x="' + (padL + 2) + '" y="' + (padT - 6) + '" text-anchor="start">' + escapeHtml(o.yUnit) + '</text>'
        : '';
      const xUnitSvg = o.xUnit
        ? '<text class="eds-mc-axis-lbl" x="' + (w - padR) + '" y="' + (padT - 6) + '" text-anchor="end">' + escapeHtml(o.xUnit) + '</text>'
        : '';

      const hitAttr = o.interactiveFreq
        ? ' data-gnd-freq-hit="1" data-pad-l="' + padL + '" data-pad-r="' + padR + '" data-ac-start="' + acStartX.toFixed(2) + '" data-ac-w="' + acPlotW.toFixed(2) + '" data-has-dc="' + (hasDc ? '1' : '0') + '" data-log-min="' + logXMin.toFixed(6) + '" data-log-max="' + logXMax.toFixed(6) + '" data-vb-w="' + w + '"'
        : '';
      const hitRect = o.interactiveFreq
        ? '<rect class="eds-mc-hit" x="' + padL + '" y="' + padT + '" width="' + plotW + '" height="' + plotH + '"' + hitAttr + '/>'
        : '';

      return '<div class="eds-mc-wrap">' +
        legendHtml +
        '<svg class="eds-mc-svg" viewBox="0 0 ' + w + ' ' + h + '" role="img" aria-label="' + escapeHtml(o.ariaLabel || '多序列工程曲线') + '">' +
          yGridSvg +
          xGridSvg +
          '<line class="eds-mc-axis" x1="' + padL + '" y1="' + padT + '" x2="' + padL + '" y2="' + (padT + plotH) + '"/>' +
          '<line class="eds-mc-axis" x1="' + padL + '" y1="' + (padT + plotH) + '" x2="' + (w - padR) + '" y2="' + (padT + plotH) + '"/>' +
          yUnitSvg +
          xUnitSvg +
          thresholdSvg +
          markersSvg +
          linesSvg +
          cursorSvg +
          hitRect +
        '</svg>' +
      '</div>';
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
      fmtFreqShort,
      fmtValAuto,
      clientXToFreqIndex,
    };
  })();
