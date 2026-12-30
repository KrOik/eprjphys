  // ===== Standalone Filter Calculator & Port ESD Protection Workbench =====
  const FilterWorkbench = (() => {
    /** @param {Event} event @param {string} selector */
    function closestControl(event, selector) {
      const match = event.target instanceof Element ? event.target.closest(selector) : null;
      return match instanceof HTMLElement ? match : null;
    }

    const panel = $('filterWorkbenchPanel');
    const esc = escapeHtml;
    const CUSTOM_PRESETS_STORAGE_KEY = 'eprjphys.filter.customPresets.v1';
    const CUSTOM_ESD_STORAGE_KEY = 'eprjphys.filter.customEsdParts.v1';

    const fState = {
      opened: false,
      mode: 'filter', // 'filter' | 'esd'
      activeFilterPreset: 'notch_50hz',
      customFilterPresets: [],
      customEsdParts: [],
      editingCustomPresetId: null,
      filterCfg: {
        topology: 'twin_t',
        r1: 31831,
        c1: 100e-9,
        r2: 1000,
        c2: 100e-9,
        r3: 1000,
        c3: 100e-9,
        l: 10e-6,
        rLoad: 0,
        rSource: 0,
        cEsrMohm: 0,
        cEslNh: 0,
      },
      lastFilterResult: null,
      activePortPreset: 'usb2',
      esdCfg: {
        portType: 'usb2',
        portTraceMm: 2,
        gndViaTraceMm: 0.5,
        workingVoltageV: 5,
        maxCapacitancePf: 3,
        channelCount: 2,
        bidirectional: false,
        esdLevelKv: 15,
        packagePref: 'SOT-23-6',
        includeSeriesR: false,
        includeCmc: true,
      },
      chipOverrides: {}, // { [chipId]: boolean }
      lastEsdResult: null,
      detectedPorts: [],
      detectedFilters: [],
      leftCollapsed: false,
      detectedPortsCollapsed: false,
    };

    let statusTimer = null;
    let offContext = null;
    let offSceneReady = null;
    let chartGridEl = null;
    let chartGridObserver = null;
    let chartResizeRafId = 0;
    let pagehideBound = false;

    function cancelChartResizeRaf() {
      if (chartResizeRafId) {
        cancelAnimationFrame(chartResizeRafId);
        chartResizeRafId = 0;
      }
    }

    function disconnectChartGridObserver() {
      cancelChartResizeRaf();
      if (chartGridObserver) {
        chartGridObserver.disconnect();
      }
    }

    function connectChartGridObserver() {
      if (!chartGridObserver) return;
      if (!chartGridEl || !chartGridEl.isConnected) {
        chartGridEl = document.querySelector('#fltViewFilter .flt-charts-grid');
      }
      if (chartGridEl) {
        chartGridObserver.observe(chartGridEl);
      }
    }

    function showStatus(msg, tone) {
      const bar = $('fltStatusBar');
      if (!bar) return;
      bar.textContent = msg;
      bar.className = 'flt-status' + (tone ? ' ' + tone : '');
      bar.hidden = false;
      if (statusTimer) clearTimeout(statusTimer);
      statusTimer = setTimeout(() => {
        bar.hidden = true;
      }, 3200);
    }

    function pickBestUnit(val, kind) {
      const v = Number(val);
      if (!Number.isFinite(v) || v <= 0) {
        if (kind === 'r') return { scaled: 1, unitKey: '1000' };
        if (kind === 'c') return { scaled: 100, unitKey: '1e-9' };
        return { scaled: 10, unitKey: '1e-6' };
      }
      if (kind === 'r') {
        if (v >= 1e6) return { scaled: v / 1e6, unitKey: '1000000' };
        if (v >= 1e3) return { scaled: v / 1e3, unitKey: '1000' };
        return { scaled: v, unitKey: '1' };
      }
      if (kind === 'c') {
        if (v >= 1e-6) return { scaled: v / 1e-6, unitKey: '1e-6' };
        if (v >= 1e-9) return { scaled: v / 1e-9, unitKey: '1e-9' };
        return { scaled: v / 1e-12, unitKey: '1e-12' };
      }
      // inductance
      if (v >= 1e-3) return { scaled: v / 1e-3, unitKey: '1e-3' };
      if (v >= 1e-6) return { scaled: v / 1e-6, unitKey: '1e-6' };
      return { scaled: v / 1e-9, unitKey: '1e-9' };
    }

    function setUnitInput(valId, unitId, rawVal, kind) {
      const inp = $(valId);
      const sel = $(unitId);
      if (!inp || !sel) return;
      if (Number(rawVal) === 0) {
        sel.value = kind === 'r' ? '1' : (kind === 'c' ? '1e-9' : '1e-6');
        inp.value = '0';
        return;
      }
      const picked = pickBestUnit(rawVal, kind);
      sel.value = picked.unitKey;
      if (sel.selectedIndex < 0 && sel.options.length) {
        const targetNum = Number(picked.unitKey);
        let bestIdx = 0;
        let bestDiff = Infinity;
        for (let i = 0; i < sel.options.length; i += 1) {
          const d = Math.abs(Number(sel.options[i].value) - targetNum);
          if (d < bestDiff) {
            bestDiff = d;
            bestIdx = i;
          }
        }
        sel.selectedIndex = bestIdx;
      }
      inp.value = String(Number(picked.scaled.toPrecision(4)));
    }

    function readUnitInput(valId, unitId, fallback) {
      const inp = $(valId);
      const sel = $(unitId);
      if (!inp || !sel) return fallback;
      const v = Number(inp.value);
      const u = Number(sel.value);
      if (!Number.isFinite(v) || v < 0 || !Number.isFinite(u) || u <= 0) return fallback;
      return v * u;
    }

    function formatShortHz(f) {
      if (f >= 1e9) return Number((f / 1e9).toPrecision(3)) + 'G';
      if (f >= 1e6) return Number((f / 1e6).toPrecision(3)) + 'M';
      if (f >= 1e3) return Number((f / 1e3).toPrecision(3)) + 'k';
      if (f >= 1) return f.toFixed(0);
      return f.toFixed(1);
    }

    function renderBodeSvg(res) {
      const host = $('fltBodeChart');
      if (!host || !res || !res.bodePoints || !res.bodePoints.length) return;
      const W = Math.max(280, Math.round(host.clientWidth || 380));
      const H = Math.max(210, Math.round(host.clientHeight || 230));
      const padL = 42;
      const padR = 38;
      const padT = 14;
      const padB = 26;
      const plotW = W - padL - padR;
      const plotH = H - padT - padB;

      const pts = res.bodePoints;
      const logMin = Math.log10(Math.max(pts[0].fHz, 1e-3));
      const logMax = Math.log10(Math.max(pts[pts.length - 1].fHz, pts[0].fHz * 10));
      const dbMax = Math.max(10, Math.ceil((res.peakingDb + 4) / 10) * 10);
      const dbMin = -60;

      const xOf = (f) => padL + ((Math.log10(Math.max(f, 1e-3)) - logMin) / Math.max(logMax - logMin, 1e-6)) * plotW;
      const yDb = (db) => {
        const clamped = Math.max(dbMin, Math.min(dbMax, db));
        return padT + ((dbMax - clamped) / (dbMax - dbMin)) * plotH;
      };
      const yPh = (deg) => {
        const clamped = Math.max(-180, Math.min(180, deg));
        return padT + ((180 - clamped) / 360) * plotH;
      };

      let gridSvg = '';
      const decStart = Math.ceil(logMin);
      const decEnd = Math.floor(logMax);
      const decStep = Math.max(1, Math.ceil((decEnd - decStart) / 6));
      for (let d = decStart; d <= decEnd; d += decStep) {
        const f = Math.pow(10, d);
        const x = xOf(f);
        gridSvg += '<line x1="' + x.toFixed(1) + '" y1="' + padT + '" x2="' + x.toFixed(1) + '" y2="' + (padT + plotH) + '" stroke="var(--border-subtle)" stroke-width="1"/>';
        if (x <= padL + plotW - 24) {
          const anchor = x < padL + 12 ? 'start' : 'middle';
          gridSvg += '<text x="' + x.toFixed(1) + '" y="' + (H - 8) + '" text-anchor="' + anchor + '" fill="var(--text-secondary)" font-size="11">' + esc(formatShortHz(f)) + '</text>';
        }
      }

      for (let db = dbMin; db <= dbMax; db += 20) {
        const y = yDb(db);
        gridSvg += '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (padL + plotW) + '" y2="' + y.toFixed(1) + '" stroke="var(--border-subtle)" stroke-width="1"/>';
        gridSvg += '<text x="' + (padL - 6) + '" y="' + (y + 4).toFixed(1) + '" text-anchor="end" fill="var(--text-secondary)" font-size="11">' + db + '</text>';
      }

      // -3 dB reference line
      const y3 = yDb(res.passbandDb - 3);
      gridSvg += '<line x1="' + padL + '" y1="' + y3.toFixed(1) + '" x2="' + (padL + plotW) + '" y2="' + y3.toFixed(1) + '" stroke="var(--border-control-hi)" stroke-dasharray="3 3" stroke-width="1"/>';

      // Right axis phase labels
      [-180, 0, 180].forEach((deg) => {
        const y = yPh(deg);
        gridSvg += '<text x="' + (W - 4) + '" y="' + (y + 4).toFixed(1) + '" text-anchor="end" fill="var(--series-2)" font-size="11">' + deg + '°</text>';
      });

      const magPath = pts
        .map((p, i) => (i === 0 ? 'M' : 'L') + xOf(p.fHz).toFixed(1) + ',' + yDb(p.magDb).toFixed(1))
        .join(' ');
      const phPath = pts
        .map((p, i) => (i === 0 ? 'M' : 'L') + xOf(p.fHz).toFixed(1) + ',' + yPh(p.phaseDeg).toFixed(1))
        .join(' ');

      const fcX = xOf(res.fcHz);
      const fcLabel = (res.config.topology === 'twin_t' ? 'f0=' : 'fc=') + FilterEsdCalc.formatSI(res.fcHz, 'Hz', 2);
      const labelAnchor = fcX > padL + plotW * 0.68 ? 'end' : 'start';
      const labelDx = labelAnchor === 'end' ? -5 : 5;

      host.innerHTML =
        '<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="幅频与相频波特图">' +
        '<rect x="' + padL + '" y="' + padT + '" width="' + plotW + '" height="' + plotH + '" fill="none" stroke="var(--border-control-hi)" stroke-width="1"/>' +
        gridSvg +
        '<path d="' + phPath + '" fill="none" stroke="var(--series-2)" stroke-width="1.3" stroke-dasharray="4 3" opacity="0.8"/>' +
        '<path d="' + magPath + '" fill="none" stroke="var(--series-1)" stroke-width="2"/>' +
        '<line x1="' + fcX.toFixed(1) + '" y1="' + padT + '" x2="' + fcX.toFixed(1) + '" y2="' + (padT + plotH) + '" stroke="var(--chart-cursor)" stroke-width="1.2" stroke-dasharray="3 2"/>' +
        '<text x="' + (fcX + labelDx).toFixed(1) + '" y="' + (padT + 13) + '" text-anchor="' + labelAnchor + '" fill="var(--chart-cursor)" font-size="11" font-weight="600">' + esc(fcLabel) + '</text>' +
        '<text x="' + (padL + 4) + '" y="' + (padT + 12) + '" fill="var(--text-secondary)" font-size="11">dB</text>' +
        '<text x="' + (padL + plotW) + '" y="' + (H - 8) + '" text-anchor="end" fill="var(--text-secondary)" font-size="11">Hz</text>' +
        '</svg>';
    }

    function renderStepSvg(res) {
      const host = $('fltStepChart');
      if (!host || !res || !res.stepPoints || !res.stepPoints.length) return;
      const W = Math.max(280, Math.round(host.clientWidth || 380));
      const H = Math.max(210, Math.round(host.clientHeight || 230));
      const padL = 42;
      const padR = 14;
      const padT = 14;
      const padB = 26;
      const plotW = W - padL - padR;
      const plotH = H - padT - padB;

      const pts = res.stepPoints;
      const tMax = Math.max(pts[pts.length - 1].tS, 1e-12);
      const ySs = Number.isFinite(res.steadyStateV) ? res.steadyStateV : 1.0;
      let vMax = Math.max(0.2, ySs * 1.1);
      let vMin = 0;
      pts.forEach((p) => {
        if (p.v * 1.08 > vMax) vMax = p.v * 1.08;
        if (p.v < vMin) vMin = p.v;
      });
      vMax = Math.max(ySs > 0.5 ? 1.15 : 0.25, Math.ceil(vMax * 5) / 5);
      vMin = Math.min(0, Math.floor(vMin * 5) / 5);

      const xOf = (t) => padL + (t / tMax) * plotW;
      const yOf = (v) => padT + ((vMax - v) / Math.max(vMax - vMin, 1e-6)) * plotH;

      let gridSvg = '';
      for (let i = 0; i <= 4; i += 1) {
        const t = (tMax * i) / 4;
        const x = xOf(t);
        const anchor = i === 0 ? 'start' : (i === 4 ? 'end' : 'middle');
        gridSvg += '<line x1="' + x.toFixed(1) + '" y1="' + padT + '" x2="' + x.toFixed(1) + '" y2="' + (padT + plotH) + '" stroke="var(--border-subtle)" stroke-width="1"/>';
        gridSvg += '<text x="' + x.toFixed(1) + '" y="' + (H - 8) + '" text-anchor="' + anchor + '" fill="var(--text-secondary)" font-size="11">' + esc(FilterEsdCalc.formatSI(t, 's', 1)) + '</text>';
      }

      const vSteps = 4;
      for (let i = 0; i <= vSteps; i += 1) {
        const v = vMin + ((vMax - vMin) * i) / vSteps;
        const y = yOf(v);
        gridSvg += '<line x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (padL + plotW) + '" y2="' + y.toFixed(1) + '" stroke="var(--border-subtle)" stroke-width="1"/>';
        gridSvg += '<text x="' + (padL - 6) + '" y="' + (y + 4).toFixed(1) + '" text-anchor="end" fill="var(--text-secondary)" font-size="11">' + v.toFixed(2) + '</text>';
      }

      // Steady-state reference line
      if (ySs >= vMin && ySs <= vMax) {
        const yRef = yOf(ySs);
        gridSvg += '<line x1="' + padL + '" y1="' + yRef.toFixed(1) + '" x2="' + (padL + plotW) + '" y2="' + yRef.toFixed(1) + '" stroke="var(--series-3)" stroke-dasharray="3 3" stroke-width="1"/>';
      }

      // tau & 12-bit settling markers
      let tauMarker = '';
      if (res.tauS > 0 && res.tauS <= tMax) {
        const tx = xOf(res.tauS);
        const tauNearRight = tx > padL + plotW - 64;
        const tauNearLeft = tx < padL + 66;
        const tauAnchor = tauNearRight ? 'end' : 'start';
        const tauDx = tauNearRight ? -4 : 4;
        const tauY = tauNearLeft ? (padT + 26) : (padT + 13);
        tauMarker +=
          '<line x1="' + tx.toFixed(1) + '" y1="' + padT + '" x2="' + tx.toFixed(1) + '" y2="' + (padT + plotH) + '" stroke="var(--series-3)" stroke-dasharray="3 2" stroke-width="1.2"/>' +
          '<text x="' + (tx + tauDx).toFixed(1) + '" y="' + tauY + '" text-anchor="' + tauAnchor + '" fill="var(--series-3)" font-size="11">τ=' + esc(FilterEsdCalc.formatSI(res.tauS, 's', 1)) + '</text>';
      }
      if (Number.isFinite(res.settle12BitS) && res.settle12BitS > 0) {
        const s12Label = FilterEsdCalc.formatSI(res.settle12BitS, 's', 2);
        if (res.settle12BitS <= tMax) {
          const sx = xOf(res.settle12BitS);
          const sNearRight = sx > padL + plotW - 84;
          const sAnchor = sNearRight ? 'end' : 'start';
          const sDx = sNearRight ? -4 : 4;
          tauMarker +=
            '<line x1="' + sx.toFixed(1) + '" y1="' + padT + '" x2="' + sx.toFixed(1) + '" y2="' + (padT + plotH) + '" stroke="var(--chart-cursor)" stroke-dasharray="2 2" stroke-width="1.1"/>' +
            '<text x="' + (sx + sDx).toFixed(1) + '" y="' + (padT + plotH - 6) + '" text-anchor="' + sAnchor + '" fill="var(--chart-cursor)" font-size="11">12b=' + esc(s12Label) + '</text>';
        } else {
          tauMarker +=
            '<text x="' + (padL + plotW - 4) + '" y="' + (padT + 13) + '" text-anchor="end" fill="var(--chart-cursor)" font-size="11">12-bit 建立 ' + esc(s12Label) + ' →</text>';
        }
      }

      const pathD = pts
        .map((p, i) => (i === 0 ? 'M' : 'L') + xOf(p.tS).toFixed(1) + ',' + yOf(p.v).toFixed(1))
        .join(' ');

      host.innerHTML =
        '<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="单位阶跃响应曲线">' +
        '<rect x="' + padL + '" y="' + padT + '" width="' + plotW + '" height="' + plotH + '" fill="none" stroke="var(--border-control-hi)" stroke-width="1"/>' +
        gridSvg +
        tauMarker +
        '<path d="' + pathD + '" fill="none" stroke="var(--series-1)" stroke-width="2"/>' +
        '<text x="' + (padL + 4) + '" y="' + (padT + 12) + '" fill="var(--text-secondary)" font-size="11">Vout/Vin</text>' +
        '</svg>';
    }

    function renderSchematicSvg(res) {
      const host = $('fltSchematicHost');
      if (!host || !res || !res.config) return;
      const cfg = res.config;
      const topo = cfg.topology;
      const fmt = FilterEsdCalc.formatSI;

      const wire = (x1, y1, x2, y2) =>
        '<line x1="' + x1 + '" y1="' + y1 + '" x2="' + x2 + '" y2="' + y2 + '" stroke="var(--text-primary)" stroke-width="1.8" stroke-linecap="round"/>';
      const dot = (x, y) =>
        '<circle cx="' + x + '" cy="' + y + '" r="3.2" fill="var(--text-primary)"/>';
      const port = (x, y, label, align) => {
        const anchor = align === 'left' ? 'end' : 'start';
        const dx = align === 'left' ? -10 : 10;
        return (
          '<circle cx="' + x + '" cy="' + y + '" r="4" fill="var(--bg-recessed)" stroke="var(--accent)" stroke-width="2"/>' +
          '<text x="' + (x + dx) + '" y="' + (y + 4) + '" text-anchor="' + anchor + '" fill="var(--accent)" font-size="12" font-weight="600">' + esc(label) + '</text>'
        );
      };
      const gnd = (x, y) =>
        wire(x, y, x, y + 10) +
        '<line x1="' + (x - 12) + '" y1="' + (y + 10) + '" x2="' + (x + 12) + '" y2="' + (y + 10) + '" stroke="var(--text-primary)" stroke-width="1.8"/>' +
        '<line x1="' + (x - 7) + '" y1="' + (y + 15) + '" x2="' + (x + 7) + '" y2="' + (y + 15) + '" stroke="var(--text-primary)" stroke-width="1.6"/>' +
        '<line x1="' + (x - 3) + '" y1="' + (y + 20) + '" x2="' + (x + 3) + '" y2="' + (y + 20) + '" stroke="var(--text-primary)" stroke-width="1.4"/>' +
        '<text x="' + x + '" y="' + (y + 34) + '" text-anchor="middle" fill="var(--text-secondary)" font-size="11">GND</text>';

      const resH = (x1, x2, y, name, val) => {
        const cx = (x1 + x2) / 2;
        const bw = 44;
        const bh = 16;
        return (
          wire(x1, y, cx - bw / 2, y) +
          wire(cx + bw / 2, y, x2, y) +
          '<rect x="' + (cx - bw / 2) + '" y="' + (y - bh / 2) + '" width="' + bw + '" height="' + bh + '" rx="2" fill="var(--bg-recessed)" stroke="var(--series-1)" stroke-width="1.8"/>' +
          '<text x="' + cx + '" y="' + (y - 14) + '" text-anchor="middle" fill="var(--text-primary)" font-size="11" font-weight="600">' + esc(name) + '</text>' +
          '<text x="' + cx + '" y="' + (y + 22) + '" text-anchor="middle" fill="var(--series-1)" font-size="11">' + esc(val) + '</text>'
        );
      };

      const resV = (x, y1, y2, name, val, side) => {
        const cy = (y1 + y2) / 2;
        const bw = 16;
        const bh = 36;
        const dx = side === 'left' ? -14 : 14;
        const anchor = side === 'left' ? 'end' : 'start';
        return (
          wire(x, y1, x, cy - bh / 2) +
          wire(x, cy + bh / 2, x, y2) +
          '<rect x="' + (x - bw / 2) + '" y="' + (cy - bh / 2) + '" width="' + bw + '" height="' + bh + '" rx="2" fill="var(--bg-recessed)" stroke="var(--series-1)" stroke-width="1.8"/>' +
          '<text x="' + (x + dx) + '" y="' + (cy - 3) + '" text-anchor="' + anchor + '" fill="var(--text-primary)" font-size="11" font-weight="600">' + esc(name) + '</text>' +
          '<text x="' + (x + dx) + '" y="' + (cy + 12) + '" text-anchor="' + anchor + '" fill="var(--series-1)" font-size="11">' + esc(val) + '</text>'
        );
      };

      const capH = (x1, x2, y, name, val) => {
        const cx = (x1 + x2) / 2;
        const gap = 5;
        return (
          wire(x1, y, cx - gap, y) +
          wire(cx + gap, y, x2, y) +
          '<line x1="' + (cx - gap) + '" y1="' + (y - 13) + '" x2="' + (cx - gap) + '" y2="' + (y + 13) + '" stroke="var(--series-2)" stroke-width="2.2"/>' +
          '<line x1="' + (cx + gap) + '" y1="' + (y - 13) + '" x2="' + (cx + gap) + '" y2="' + (y + 13) + '" stroke="var(--series-2)" stroke-width="2.2"/>' +
          '<text x="' + cx + '" y="' + (y - 18) + '" text-anchor="middle" fill="var(--text-primary)" font-size="11" font-weight="600">' + esc(name) + '</text>' +
          '<text x="' + cx + '" y="' + (y + 26) + '" text-anchor="middle" fill="var(--series-2)" font-size="11">' + esc(val) + '</text>'
        );
      };

      const capV = (x, y1, y2, name, val, side) => {
        const cy = (y1 + y2) / 2;
        const gap = 5;
        const dx = side === 'left' ? -16 : 16;
        const anchor = side === 'left' ? 'end' : 'start';
        return (
          wire(x, y1, x, cy - gap) +
          wire(x, cy + gap, x, y2) +
          '<line x1="' + (x - 13) + '" y1="' + (cy - gap) + '" x2="' + (x + 13) + '" y2="' + (cy - gap) + '" stroke="var(--series-2)" stroke-width="2.2"/>' +
          '<line x1="' + (x - 13) + '" y1="' + (cy + gap) + '" x2="' + (x + 13) + '" y2="' + (cy + gap) + '" stroke="var(--series-2)" stroke-width="2.2"/>' +
          '<text x="' + (x + dx) + '" y="' + (cy - 3) + '" text-anchor="' + anchor + '" fill="var(--text-primary)" font-size="11" font-weight="600">' + esc(name) + '</text>' +
          '<text x="' + (x + dx) + '" y="' + (cy + 12) + '" text-anchor="' + anchor + '" fill="var(--series-2)" font-size="11">' + esc(val) + '</text>'
        );
      };

      const indH = (x1, x2, y, name, val) => {
        const cx = (x1 + x2) / 2;
        const r = 7;
        const startX = cx - 4 * r;
        const endX = cx + 4 * r;
        const arcs =
          'M ' + startX + ' ' + y +
          ' A ' + r + ' ' + r + ' 0 0 1 ' + (startX + 2 * r) + ' ' + y +
          ' A ' + r + ' ' + r + ' 0 0 1 ' + (startX + 4 * r) + ' ' + y +
          ' A ' + r + ' ' + r + ' 0 0 1 ' + (startX + 6 * r) + ' ' + y +
          ' A ' + r + ' ' + r + ' 0 0 1 ' + endX + ' ' + y;
        return (
          wire(x1, y, startX, y) +
          wire(endX, y, x2, y) +
          '<path d="' + arcs + '" fill="none" stroke="var(--series-3)" stroke-width="2"/>' +
          '<text x="' + cx + '" y="' + (y - 14) + '" text-anchor="middle" fill="var(--text-primary)" font-size="11" font-weight="600">' + esc(name) + '</text>' +
          '<text x="' + cx + '" y="' + (y + 20) + '" text-anchor="middle" fill="var(--series-3)" font-size="11">' + esc(val) + '</text>'
        );
      };

      const W = 640;
      let H = 190;
      const yMain = 56;
      const yGnd = 142;
      let body = '';

      if (topo === 'rc1_lp') {
        body =
          port(72, yMain, 'Vin', 'left') +
          resH(76, 310, yMain, 'R1', fmt(cfg.r1, 'Ω')) +
          dot(310, yMain) +
          capV(310, yMain, yGnd, 'C1', fmt(cfg.c1, 'F'), 'right') +
          gnd(310, yGnd) +
          wire(310, yMain, 560, yMain) +
          port(564, yMain, 'Vout', 'right');
      } else if (topo === 'rc1_hp') {
        body =
          port(72, yMain, 'Vin', 'left') +
          capH(76, 310, yMain, 'C1', fmt(cfg.c1, 'F')) +
          dot(310, yMain) +
          resV(310, yMain, yGnd, 'R1', fmt(cfg.r1, 'Ω'), 'right') +
          gnd(310, yGnd) +
          wire(310, yMain, 560, yMain) +
          port(564, yMain, 'Vout', 'right');
      } else if (topo === 'rc2') {
        body =
          port(64, yMain, 'Vin', 'left') +
          resH(68, 224, yMain, 'R1', fmt(cfg.r1, 'Ω')) +
          dot(224, yMain) +
          capV(224, yMain, yGnd, 'C1', fmt(cfg.c1, 'F'), 'right') +
          gnd(224, yGnd) +
          resH(224, 412, yMain, 'R2', fmt(cfg.r2, 'Ω')) +
          dot(412, yMain) +
          capV(412, yMain, yGnd, 'C2', fmt(cfg.c2, 'F'), 'right') +
          gnd(412, yGnd) +
          wire(412, yMain, 568, yMain) +
          port(572, yMain, 'Vout', 'right');
      } else if (topo === 'rc3') {
        body =
          port(56, yMain, 'Vin', 'left') +
          resH(60, 178, yMain, 'R1', fmt(cfg.r1, 'Ω')) +
          dot(178, yMain) +
          capV(178, yMain, yGnd, 'C1', fmt(cfg.c1, 'F'), 'right') +
          gnd(178, yGnd) +
          resH(178, 326, yMain, 'R2', fmt(cfg.r2, 'Ω')) +
          dot(326, yMain) +
          capV(326, yMain, yGnd, 'C2', fmt(cfg.c2, 'F'), 'right') +
          gnd(326, yGnd) +
          resH(326, 474, yMain, 'R3', fmt(cfg.r3, 'Ω')) +
          dot(474, yMain) +
          capV(474, yMain, yGnd, 'C3', fmt(cfg.c3, 'F'), 'right') +
          gnd(474, yGnd) +
          wire(474, yMain, 576, yMain) +
          port(580, yMain, 'Vout', 'right');
      } else if (topo === 'lc') {
        const lLabel = 'L (' + fmt(cfg.r1, 'Ω') + ' DCR)';
        body =
          port(68, yMain, 'Vin', 'left') +
          indH(72, 270, yMain, lLabel, fmt(cfg.l, 'H')) +
          dot(270, yMain) +
          capV(270, yMain, yGnd, 'C1', fmt(cfg.c1, 'F'), 'right') +
          gnd(270, yGnd) +
          wire(270, yMain, 424, yMain) +
          (cfg.rLoad > 0
            ? dot(424, yMain) + resV(424, yMain, yGnd, 'R_load', fmt(cfg.rLoad, 'Ω'), 'right') + gnd(424, yGnd)
            : '') +
          wire(424, yMain, 564, yMain) +
          port(568, yMain, 'Vout', 'right');
      } else if (topo === 'pi_clc') {
        const lLabel = 'L (' + fmt(cfg.r1, 'Ω') + ' DCR)';
        body =
          port(58, yMain, 'Vin', 'left') +
          wire(62, yMain, 146, yMain) +
          dot(146, yMain) +
          capV(146, yMain, yGnd, 'C1', fmt(cfg.c1, 'F'), 'right') +
          gnd(146, yGnd) +
          indH(146, 336, yMain, lLabel, fmt(cfg.l, 'H')) +
          dot(336, yMain) +
          capV(336, yMain, yGnd, 'C2', fmt(cfg.c2, 'F'), 'right') +
          gnd(336, yGnd) +
          wire(336, yMain, 466, yMain) +
          (cfg.rLoad > 0
            ? dot(466, yMain) + resV(466, yMain, yGnd, 'R_load', fmt(cfg.rLoad, 'Ω'), 'right') + gnd(466, yGnd)
            : '') +
          wire(466, yMain, 574, yMain) +
          port(578, yMain, 'Vout', 'right');
      } else if (topo === 'pi_crc') {
        body =
          port(58, yMain, 'Vin', 'left') +
          wire(62, yMain, 146, yMain) +
          dot(146, yMain) +
          capV(146, yMain, yGnd, 'C1', fmt(cfg.c1, 'F'), 'right') +
          gnd(146, yGnd) +
          resH(146, 336, yMain, 'R1', fmt(cfg.r1, 'Ω')) +
          dot(336, yMain) +
          capV(336, yMain, yGnd, 'C2', fmt(cfg.c2, 'F'), 'right') +
          gnd(336, yGnd) +
          wire(336, yMain, 466, yMain) +
          (cfg.rLoad > 0
            ? dot(466, yMain) + resV(466, yMain, yGnd, 'R_load', fmt(cfg.rLoad, 'Ω'), 'right') + gnd(466, yGnd)
            : '') +
          wire(466, yMain, 574, yMain) +
          port(578, yMain, 'Vout', 'right');
      } else if (topo === 'twin_t') {
        H = 248;
        const yMid = 104;
        const yTop = 44;
        const yBot = 160;
        const yGndT = 204;
        body =
          port(58, yMid, 'Vin', 'left') +
          wire(62, yMid, 120, yMid) +
          dot(120, yMid) +
          wire(120, yTop, 120, yBot) +
          // Upper R-R-2C branch
          resH(120, 300, yTop, 'R1', fmt(cfg.r1, 'Ω')) +
          dot(300, yTop) +
          resH(300, 504, yTop, 'R1', fmt(cfg.r1, 'Ω')) +
          capV(300, yTop, yMid + 18, '2C', fmt(cfg.c1 * 2, 'F'), 'right') +
          wire(300, yMid + 18, 266, yMid + 18) +
          wire(266, yMid + 18, 266, yGndT) +
          // Lower C-C-(R/2) branch
          capH(120, 344, yBot, 'C1', fmt(cfg.c1, 'F')) +
          dot(344, yBot) +
          capH(344, 504, yBot, 'C1', fmt(cfg.c1, 'F')) +
          resV(344, yBot, yGndT, 'R/2', fmt(cfg.r1 / 2, 'Ω'), 'right') +
          // Shared GND bus
          wire(266, yGndT, 344, yGndT) +
          dot(305, yGndT) +
          gnd(305, yGndT) +
          // Output recombine
          wire(504, yTop, 504, yBot) +
          dot(504, yMid) +
          wire(504, yMid, 574, yMid) +
          port(578, yMid, 'Vout', 'right');
      } else {
        // rl_lp: ferrite bead (L + R) + shunt C + optional R_load
        body =
          port(56, yMain, 'Vin', 'left') +
          indH(60, 204, yMain, 'L (磁珠)', fmt(cfg.l, 'H')) +
          resH(204, 336, yMain, 'R (损耗)', fmt(cfg.r1, 'Ω')) +
          dot(336, yMain) +
          capV(336, yMain, yGnd, 'C1', fmt(cfg.c1, 'F'), 'right') +
          gnd(336, yGnd) +
          wire(336, yMain, 468, yMain) +
          (cfg.rLoad > 0
            ? dot(468, yMain) + resV(468, yMain, yGnd, 'R_load', fmt(cfg.rLoad, 'Ω'), 'right') + gnd(468, yGnd)
            : '') +
          wire(468, yMain, 574, yMain) +
          port(578, yMain, 'Vout', 'right');
      }

      if ($('fltSchCaption')) {
        $('fltSchCaption').textContent = res.topologyLabel + ' · ' + (topo === 'twin_t' ? 'f0=' : 'fc=') + fmt(res.fcHz, 'Hz', 2);
      }

      host.innerHTML =
        '<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' + esc(res.topologyLabel + '电路原理图') + '">' +
        body +
        '</svg>';
    }

    function syncFilterFieldVisibility() {
      const topo = FilterEsdCalc.TOPOLOGIES[fState.filterCfg.topology] || FilterEsdCalc.TOPOLOGIES.rc1_lp;
      const fields = topo.fields || [];
      if ($('fltTargetLabel')) {
        $('fltTargetLabel').textContent = fields.includes('l') ? '按理想谐振频率 f0 反算 L (E24)' :
          topo.id === 'twin_t' ? '按陷波中心频率 f0 反算 R (E24)' : '按目标截止频率反算 R (E24)';
      }
      /** @type {NodeListOf<HTMLElement>} */ (panel.querySelectorAll('.flt-param-row')).forEach((row) => {
        const key = row.dataset.param;
        row.hidden = key !== 'rLoad' && key !== 'rSource' && !fields.includes(key);
      });
      const r1Label = $('fltR1Label');
      if (r1Label) {
        if (topo.id === 'lc' || topo.id === 'pi_clc') {
          r1Label.textContent = '电感 DCR';
          r1Label.title = '电感直流内阻 DCR (Ω)';
        } else if (topo.id === 'rl_lp') {
          r1Label.textContent = '磁珠等效 R';
          r1Label.title = '磁珠直流与损耗等效串联电阻 R (Ω)';
        } else {
          r1Label.textContent = 'R1';
          r1Label.title = '第一级串联电阻 R1';
        }
      }
    }

    function syncFilterInputsFromState() {
      const cfg = fState.filterCfg;
      if ($('fltTopology')) $('fltTopology').value = cfg.topology;
      setUnitInput('fltR1Val', 'fltR1Unit', cfg.r1, 'r');
      setUnitInput('fltC1Val', 'fltC1Unit', cfg.c1, 'c');
      setUnitInput('fltR2Val', 'fltR2Unit', cfg.r2, 'r');
      setUnitInput('fltC2Val', 'fltC2Unit', cfg.c2, 'c');
      setUnitInput('fltR3Val', 'fltR3Unit', cfg.r3, 'r');
      setUnitInput('fltC3Val', 'fltC3Unit', cfg.c3, 'c');
      setUnitInput('fltLVal', 'fltLUnit', cfg.l, 'l');
      if (cfg.rLoad > 0) {
        setUnitInput('fltRLoadVal', 'fltRLoadUnit', cfg.rLoad, 'r');
      } else {
        if ($('fltRLoadVal')) $('fltRLoadVal').value = '0';
        if ($('fltRLoadUnit')) $('fltRLoadUnit').value = '1';
      }
      if (cfg.rSource > 0) {
        setUnitInput('fltRSourceVal', 'fltRSourceUnit', cfg.rSource, 'r');
      } else {
        if ($('fltRSourceVal')) $('fltRSourceVal').value = '0';
        if ($('fltRSourceUnit')) $('fltRSourceUnit').value = '1';
      }
      if ($('fltCEsrMohm')) $('fltCEsrMohm').value = String(cfg.cEsrMohm || 0);
      if ($('fltCEslNh')) $('fltCEslNh').value = String(cfg.cEslNh || 0);
      syncFilterFieldVisibility();
    }

    function readFilterInputsToState() {
      fState.filterCfg.topology = ($('fltTopology') && $('fltTopology').value) || 'rc1_lp';
      fState.filterCfg.r1 = readUnitInput('fltR1Val', 'fltR1Unit', fState.filterCfg.r1);
      fState.filterCfg.c1 = readUnitInput('fltC1Val', 'fltC1Unit', fState.filterCfg.c1);
      fState.filterCfg.r2 = readUnitInput('fltR2Val', 'fltR2Unit', fState.filterCfg.r2);
      fState.filterCfg.c2 = readUnitInput('fltC2Val', 'fltC2Unit', fState.filterCfg.c2);
      fState.filterCfg.r3 = readUnitInput('fltR3Val', 'fltR3Unit', fState.filterCfg.r3);
      fState.filterCfg.c3 = readUnitInput('fltC3Val', 'fltC3Unit', fState.filterCfg.c3);
      fState.filterCfg.l = readUnitInput('fltLVal', 'fltLUnit', fState.filterCfg.l);
      fState.filterCfg.rLoad = readUnitInput('fltRLoadVal', 'fltRLoadUnit', 0);
      fState.filterCfg.rSource = readUnitInput('fltRSourceVal', 'fltRSourceUnit', 0);
      const esr = Number($('fltCEsrMohm') && $('fltCEsrMohm').value);
      const esl = Number($('fltCEslNh') && $('fltCEslNh').value);
      fState.filterCfg.cEsrMohm = Number.isFinite(esr) && esr >= 0 ? esr : 0;
      fState.filterCfg.cEslNh = Number.isFinite(esl) && esl >= 0 ? esl : 0;
    }

    function inputError(ids, positive = [], inline = false) {
      let message = '';
      for (const id of ids) {
        const el = /** @type {HTMLInputElement | null} */ ($(id));
        if (!el?.validity) continue;
        const label = el.closest('.flt-field,.flt-esd-custom-field')?.querySelector('label,span')?.textContent || el.getAttribute('aria-label') || id;
        const invalid = !el.validity.valid || el.value === '' || (positive.includes(id) && el.valueAsNumber <= 0);
        el.setAttribute('aria-invalid', String(invalid));
        const reason = invalid && !message
          ? el.validationMessage || (positive.includes(id) ? '请填写大于 0 的数值' : '请填写数值')
          : '';
        if (reason) message = label + '：' + reason;
        if (inline) {
          const errorId = id + 'Error';
          let note = $(errorId);
          if (!note && reason) {
            note = document.createElement('small');
            note.id = errorId;
            note.className = 'flt-field-error';
            note.setAttribute('role', 'status');
            el.closest('.flt-field')?.after(note);
            el.setAttribute('aria-describedby', errorId);
          }
          if (note && note.textContent !== reason) {
            note.textContent = reason;
            note.hidden = !reason;
          }
        }
      }
      return message;
    }

    function setResultText(ids, text) {
      for (const id of ids) {
        const el = $(id);
        if (el) el.textContent = el.title = text;
      }
    }

    function inverseHint() {
      const topo = fState.filterCfg.topology;
      const capacitor = topo === 'pi_clc' || topo === 'pi_crc' ? 'C2' : 'C1';
      return '基于当前 ' + capacitor + (['lc','pi_clc','rl_lp'].includes(topo) ? ' 反算理想谐振频率对应的电感' : ' 反算推荐 E24 阻值');
    }

    function renderFilterView(readInputs = false) {
      const fields = FilterEsdCalc.TOPOLOGIES[fState.filterCfg.topology].fields;
      const ids = fields.map(key => 'flt' + key[0].toUpperCase() + key.slice(1) + 'Val');
      const positive = ids.filter(id => id !== 'fltRLoadVal' && !(id === 'fltR1Val' && fields.includes('l')));
      const error = inputError([...new Set([...ids,'fltRLoadVal','fltRSourceVal','fltCEsrMohm','fltCEslNh'])], positive, true);
      for (const id of ['btnFltSolveTarget','btnFltApplyE24','btnFltCopyBom']) {
        if ($(id)) /** @type {HTMLButtonElement} */ ($(id)).disabled = Boolean(error);
      }
      if (error) {
        fState.lastFilterResult = null;
        setResultText(['fltKpiFc','fltKpiRise','fltKpiTau','fltKpiSettle12','fltKpiSlope'], '—');
        setResultText(['fltBodeChart','fltStepChart','fltSchematicHost','fltBomList','fltKpiMeta','fltStepSubhead'], '');
        setResultText(['fltContextSummary','fltSolveResult','fltPeakWarn'], '');
        if ($('fltPeakWarn')) $('fltPeakWarn').hidden = true;
        if (fState.mode === 'filter' && $('fltTopMeta')) $('fltTopMeta').textContent = '参数待修正';
        return;
      }
      if (readInputs) readFilterInputsToState();
      const res = FilterEsdCalc.computeFilter(fState.filterCfg);
      fState.lastFilterResult = res;
      const isNotch = res.config.topology === 'twin_t';

      const fcText = FilterEsdCalc.formatSI(res.fcHz, 'Hz', 2);
      const tauText = FilterEsdCalc.formatSI(res.tauS, 's', 2);
      const settle12Text = res.undamped ? '不收敛（无阻尼）' : FilterEsdCalc.formatSI(res.settle12BitS, 's', 2);
      const settle16Text = res.undamped ? '不收敛（无阻尼）' : FilterEsdCalc.formatSI(res.settle16BitS, 's', 2);
      const settle99Text = res.undamped ? '不收敛（无阻尼）' : FilterEsdCalc.formatSI(res.settle99S, 's', 2);

      let riseLabelText = '10–90% 上升时间';
      let riseLabelTitle = '单位阶跃响应从稳态值 10% 上升至 90% 的时间';
      let riseValText = FilterEsdCalc.formatSI(res.riseTime10_90S, 's', 2);
      let riseValTitle = '10–90% 上升时间 = ' + riseValText;
      if (res.riseTimeMode === 'notch_recovery_90') {
        riseLabelText = '陷波恢复时间 (至90%)';
        riseLabelTitle = '带阻/陷波拓扑不适用常规 10–90% 上升时间（y(0+)=1 下陷后恢复至稳态）；此处显示下陷后恢复至 90% 稳态值的时刻';
        riseValText = Number.isFinite(res.notchRecovery90S)
          ? FilterEsdCalc.formatSI(res.notchRecovery90S, 's', 2)
          : '不适用（带阻/陷波）';
        riseValTitle = '常规 10–90% 上升时间不适用（带阻/陷波） · 陷波恢复至 90% 稳态值时刻 = ' + riseValText;
      } else if (res.riseTimeMode === 'hp_decay_90_10') {
        riseLabelText = '90–10% 衰减时间';
        riseLabelTitle = '高通拓扑不适用常规 10–90% 上升时间（y(0+) 跃变后衰减回 0）；此处显示从 90% 衰减至 10% 的时间';
        riseValText = Number.isFinite(res.decayTime90_10S)
          ? FilterEsdCalc.formatSI(res.decayTime90_10S, 's', 2)
          : '不适用（高通）';
        riseValTitle = '常规 10–90% 上升时间不适用（高通） · 90–10% 衰减时间 = ' + riseValText;
      }

      if ($('fltKpiFcLabel')) {
        $('fltKpiFcLabel').textContent = isNotch ? '陷波中心频率 f0' : '截止频率 (-3 dB)';
        $('fltKpiFcLabel').title = isNotch ? '双 T 陷波中心抑制频率 f0' : '通带衰减 -3 dB 对应的截止频率 fc';
      }
      if ($('fltKpiFc')) {
        $('fltKpiFc').textContent = fcText;
        $('fltKpiFc').title = (isNotch ? '陷波中心频率 f0 = ' : '截止频率 fc = ') + fcText;
      }
      if ($('fltKpiTau')) {
        $('fltKpiTau').textContent = tauText;
        $('fltKpiTau').title = '等效时间常数 τ = ' + tauText + '（99% 建立 ' + settle99Text + '）';
      }
      if ($('fltKpiRiseLabel')) {
        $('fltKpiRiseLabel').textContent = riseLabelText;
        $('fltKpiRiseLabel').title = riseLabelTitle;
      }
      if ($('fltKpiRise')) {
        $('fltKpiRise').textContent = riseValText;
        $('fltKpiRise').title = riseValTitle;
      }
      if ($('fltKpiSettle12')) {
        $('fltKpiSettle12').textContent = settle12Text;
        $('fltKpiSettle12').title =
          '12-bit 建立时间（±1/4096 = ±0.0244%）= ' + settle12Text +
          ' · 16-bit 建立时间（±1/65536 = ±0.00153%）= ' + settle16Text;
      }
      if ($('fltKpiSlope')) {
        let slopeShort;
        let slopeFull;
        if (isNotch) {
          const depth = res.notchDepthDb != null ? res.notchDepthDb.toFixed(0) : '-60';
          slopeShort = '深度 ' + depth + ' dB';
          slopeFull = '双 T 陷波中心衰减深度 ' + depth + ' dB（Q=0.25）';
        } else if (res.qFactor != null && res.peakingDb > 0.2) {
          slopeShort = res.rolloffDbDec + 'dB/dec +' + res.peakingDb.toFixed(1) + 'dB';
          slopeFull = res.rolloffDbDec + ' dB/dec · Q=' + res.qFactor.toFixed(2) + ' · 谐振峰 +' + res.peakingDb.toFixed(1) + ' dB';
        } else {
          slopeShort = res.rolloffDbDec + ' dB/dec';
          slopeFull = '阻带滚降斜率 ' + res.rolloffDbDec + ' dB/dec' + (res.qFactor != null ? (' · Q=' + res.qFactor.toFixed(2)) : '');
        }
        $('fltKpiSlope').textContent = slopeShort;
        $('fltKpiSlope').title = slopeFull;
      }

      if ($('fltContextSummary')) {
        const ctxText = res.topologyLabel + ' · ' + (isNotch ? 'f0=' : 'fc=') + fcText;
        $('fltContextSummary').textContent = ctxText;
        $('fltContextSummary').title = ctxText + (res.e24Suggestion ? (' · ' + res.e24Suggestion.bomSummary) : '');
      }
      if ($('fltKpiMeta')) {
        const metaParts = ['16-bit 建立 ' + settle16Text];
        if (isNotch) {
          metaParts.push('带阻/陷波不适用常规上升时间');
        }
        if (res.settle12BitBeyondPlot) {
          metaParts.push('欠阻尼振荡超出当前绘图窗口');
        }
        $('fltKpiMeta').textContent = metaParts.join(' · ');
      }
      if ($('fltStepSubhead')) {
        if (res.undamped) {
          $('fltStepSubhead').textContent = '阶跃响应图（V vs t · 无阻尼持续等幅振荡）';
        } else if (res.settle12BitBeyondPlot) {
          $('fltStepSubhead').textContent = '阶跃响应图（V vs t · 12-bit 建立于 ' + settle12Text + '）';
        } else {
          $('fltStepSubhead').textContent = '阶跃响应图（V vs t）';
        }
      }

      const warnEl = $('fltPeakWarn');
      if (warnEl) {
        if (res.resonanceWarning) {
          warnEl.textContent =
            '谐振峰告警：Q=' + res.qFactor.toFixed(2) +
            '，在 ' + FilterEsdCalc.formatSI(res.peakFreqHz, 'Hz', 2) +
            ' 处存在 +' + res.peakingDb.toFixed(1) +
            ' dB 谐振尖峰，建议增加阻尼（并联 RC 阻尼支路或增大电容 ESR / 降低负载阻抗）。';
          warnEl.hidden = false;
        } else {
          warnEl.hidden = true;
        }
      }

      renderBodeSvg(res);
      renderStepSvg(res);
      renderSchematicSvg(res);

      const bomEl = $('fltBomList');
      if (bomEl && res.e24Suggestion) {
        bomEl.innerHTML = res.e24Suggestion.items
          .map((it) =>
            '<span class="flt-bom-pill">' +
            '<span>' + esc(it.label) + '</span>' +
            '<strong>' + esc(it.stdText) + '</strong>' +
            '<span class="flt-muted">(原 ' + esc(it.rawText) + ')</span>' +
            '</span>'
          )
          .join('');
      }

      if ($('fltTopMeta') && fState.mode === 'filter') {
        $('fltTopMeta').textContent = res.topologyLabel + ' · ' + FilterEsdCalc.formatSI(res.fcHz, 'Hz', 2);
      }

      if ($('fltPresetGrid')) {
        /** @type {NodeListOf<HTMLButtonElement>} */ ($('fltPresetGrid').querySelectorAll('[data-flt-preset]')).forEach((b) => {
          b.setAttribute('aria-pressed', String(b.dataset.fltPreset === fState.activeFilterPreset));
        });
      }
      if ($('fltQuickPreset') && fState.mode === 'filter') {
        $('fltQuickPreset').value = fState.activeFilterPreset || '';
      }
    }

    function loadCustomPresets() {
      try {
        if (typeof window === 'undefined' || !window.localStorage) return [];
        const raw = window.localStorage.getItem(CUSTOM_PRESETS_STORAGE_KEY);
        return FilterEsdCalc.parseCustomPresets(raw);
      } catch (_err) {
        return [];
      }
    }

    function saveCustomPresets() {
      try {
        if (typeof window === 'undefined' || !window.localStorage) return false;
        window.localStorage.setItem(
          CUSTOM_PRESETS_STORAGE_KEY,
          FilterEsdCalc.serializeCustomPresets(fState.customFilterPresets),
        );
        return true;
      } catch (_err) {
        return false;
      }
    }

    function getAllFilterPresets() {
      return FilterEsdCalc.FILTER_PRESETS.concat(fState.customFilterPresets);
    }

    function renderFilterPresetGrid() {
      const fGrid = $('fltPresetGrid');
      if (!fGrid) return;
      const builtinHtml = FilterEsdCalc.FILTER_PRESETS
        .map((p) =>
          '<button type="button" class="flt-preset-btn" data-flt-preset="' + esc(p.id) + '" title="' + esc(p.desc) + '" aria-pressed="' + String(p.id === fState.activeFilterPreset) + '">' +
          '<span class="flt-preset-name">' + esc(p.name) + '</span>' +
          '<span class="flt-preset-tag">' + esc(p.tag) + '</span>' +
          '</button>'
        )
        .join('');
      const customHtml = fState.customFilterPresets
        .map((p) =>
          '<div class="flt-preset-custom" role="listitem">' +
          '<button type="button" class="flt-preset-btn" data-flt-preset="' + esc(p.id) + '" title="' + esc(p.desc) + '" aria-pressed="' + String(p.id === fState.activeFilterPreset) + '">' +
          '<span class="flt-preset-name">' + esc(p.name) + '</span>' +
          '<span class="flt-preset-tag">' + esc(p.tag) + '</span>' +
          '</button>' +
          '<div class="flt-preset-actions">' +
          '<button type="button" class="flt-preset-act" data-custom-edit="' + esc(p.id) + '" title="编辑自定义预设" aria-label="' + esc('编辑自定义预设 ' + p.name) + '">✎</button>' +
          '<button type="button" class="flt-preset-act flt-preset-act-del" data-custom-del="' + esc(p.id) + '" title="删除自定义预设" aria-label="' + esc('删除自定义预设 ' + p.name) + '">✕</button>' +
          '</div>' +
          '</div>'
        )
        .join('');
      const addHtml =
        '<button type="button" class="flt-preset-btn flt-preset-add" id="btnFltAddCustom" data-flt-add-custom="1" title="新增自定义滤波预设配置">' +
        '<span class="flt-preset-name">+ 自定义配置</span>' +
        '<span class="flt-preset-tag">新增拓扑与器件参数</span>' +
        '</button>';
      fGrid.innerHTML = builtinHtml + customHtml + addHtml;
      if ($('fltCustomCount')) {
        $('fltCustomCount').textContent = fState.customFilterPresets.length
          ? '含 ' + fState.customFilterPresets.length + ' 项自定义'
          : '';
      }
    }

    function showCustomError(msg) {
      const el = $('fltCustomError');
      if (!el) return;
      if (msg) {
        el.textContent = msg;
        el.hidden = false;
      } else {
        el.textContent = '';
        el.hidden = true;
      }
    }

    function syncCustomFieldVisibility() {
      const topoKey = ($('fltCustomTopology') && $('fltCustomTopology').value) || 'rc1_lp';
      const topo = FilterEsdCalc.TOPOLOGIES[topoKey] || FilterEsdCalc.TOPOLOGIES.rc1_lp;
      const fields = topo.fields || [];
      /** @type {NodeListOf<HTMLElement>} */ (panel.querySelectorAll('.flt-custom-param-row')).forEach((row) => {
        const key = row.dataset.cparam;
        row.hidden = !fields.includes(key);
      });
      const r1Label = $('fltCustomR1Label');
      if (r1Label) {
        if (topo.id === 'lc' || topo.id === 'pi_clc') {
          r1Label.textContent = '电感 DCR';
          r1Label.title = '电感直流内阻 DCR (Ω)';
        } else if (topo.id === 'rl_lp') {
          r1Label.textContent = '磁珠等效 R';
          r1Label.title = '磁珠直流与损耗等效串联电阻 R (Ω)';
        } else {
          r1Label.textContent = 'R1';
          r1Label.title = '第一级串联电阻 R1';
        }
      }
    }

    function fillCustomModalParams(cfg) {
      const c = cfg || fState.filterCfg;
      const topoKey = FilterEsdCalc.TOPOLOGIES[c.topology] ? c.topology : 'rc1_lp';
      if ($('fltCustomTopology')) $('fltCustomTopology').value = topoKey;
      setUnitInput('fltCustomR1Val', 'fltCustomR1Unit', c.r1 != null ? c.r1 : fState.filterCfg.r1, 'r');
      setUnitInput('fltCustomC1Val', 'fltCustomC1Unit', c.c1 != null ? c.c1 : fState.filterCfg.c1, 'c');
      setUnitInput('fltCustomR2Val', 'fltCustomR2Unit', c.r2 != null ? c.r2 : fState.filterCfg.r2, 'r');
      setUnitInput('fltCustomC2Val', 'fltCustomC2Unit', c.c2 != null ? c.c2 : fState.filterCfg.c2, 'c');
      setUnitInput('fltCustomR3Val', 'fltCustomR3Unit', c.r3 != null ? c.r3 : fState.filterCfg.r3, 'r');
      setUnitInput('fltCustomC3Val', 'fltCustomC3Unit', c.c3 != null ? c.c3 : fState.filterCfg.c3, 'c');
      setUnitInput('fltCustomLVal', 'fltCustomLUnit', c.l != null ? c.l : fState.filterCfg.l, 'l');
      setUnitInput('fltCustomRLoadVal', 'fltCustomRLoadUnit', c.rLoad != null ? c.rLoad : fState.filterCfg.rLoad, 'r');
      syncCustomFieldVisibility();
    }

    function openCustomModal(editId) {
      const modal = $('fltCustomModal');
      if (!modal) return;
      const existing = editId
        ? fState.customFilterPresets.find((p) => p.id === editId)
        : null;
      fState.editingCustomPresetId = existing ? existing.id : null;
      if ($('fltCustomModalTitle')) {
        $('fltCustomModalTitle').textContent = existing ? '编辑自定义滤波预设' : '新增自定义滤波预设';
      }
      if ($('fltCustomName')) $('fltCustomName').value = existing ? existing.name : '';
      if ($('fltCustomTag')) $('fltCustomTag').value = existing ? existing.tag : '自定义';
      if ($('fltCustomDesc')) $('fltCustomDesc').value = existing ? existing.desc : '';
      if (existing) {
        fillCustomModalParams(Object.assign({}, fState.filterCfg, { topology: existing.topology }, existing.params));
      } else {
        fillCustomModalParams(fState.filterCfg);
      }
      showCustomError('');
      if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
        EDS.DialogFocus.open(modal);
      } else {
        modal.hidden = false;
        if (typeof modal.showModal === 'function' && !modal.open) {
          try {
            modal.showModal();
          } catch (_e) {
            modal.setAttribute?.('open', 'open');
          }
        }
        if ($('fltCustomName') && typeof $('fltCustomName').focus === 'function') {
          $('fltCustomName').focus();
        }
      }
    }

    function closeCustomModal() {
      const modal = $('fltCustomModal');
      if (modal) {
        if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
          EDS.DialogFocus.close(modal);
        } else {
          if (typeof modal.close === 'function' && modal.open) {
            try { modal.close(); } catch (_e) {}
          } else if (typeof modal.removeAttribute === 'function') {
            modal.removeAttribute('open');
          }
          modal.hidden = true;
        }
      }
      fState.editingCustomPresetId = null;
      showCustomError('');
    }

    function readCustomModalParams(topoKey) {
      const topo = FilterEsdCalc.TOPOLOGIES[topoKey];
      if (!topo) return null;
      const specs = {
        r1: { valId: 'fltCustomR1Val', unitId: 'fltCustomR1Unit', label: 'R1', allowZero: topoKey === 'lc' || topoKey === 'pi_clc' || topoKey === 'rl_lp' },
        c1: { valId: 'fltCustomC1Val', unitId: 'fltCustomC1Unit', label: 'C1', allowZero: false },
        r2: { valId: 'fltCustomR2Val', unitId: 'fltCustomR2Unit', label: 'R2', allowZero: false },
        c2: { valId: 'fltCustomC2Val', unitId: 'fltCustomC2Unit', label: 'C2', allowZero: false },
        r3: { valId: 'fltCustomR3Val', unitId: 'fltCustomR3Unit', label: 'R3', allowZero: false },
        c3: { valId: 'fltCustomC3Val', unitId: 'fltCustomC3Unit', label: 'C3', allowZero: false },
        l: { valId: 'fltCustomLVal', unitId: 'fltCustomLUnit', label: '电感 L', allowZero: false },
        rLoad: { valId: 'fltCustomRLoadVal', unitId: 'fltCustomRLoadUnit', label: '负载 R_load', allowZero: true },
      };
      const params = {};
      const fields = topo.fields || [];
      for (let i = 0; i < fields.length; i += 1) {
        const key = fields[i];
        const spec = specs[key];
        if (!spec) continue;
        const inp = $(spec.valId);
        const sel = $(spec.unitId);
        const v = inp ? Number(inp.value) : NaN;
        const u = sel ? Number(sel.value) : 1;
        if (!Number.isFinite(v) || !Number.isFinite(u) || u <= 0 || (spec.allowZero ? v < 0 : v <= 0)) {
          showCustomError('请输入有效的 ' + spec.label + ' 参数值（需' + (spec.allowZero ? '大于等于 0' : '大于 0') + '）。');
          return null;
        }
        params[key] = v * u;
      }
      if (topoKey === 'pi_clc' || topoKey === 'pi_crc') {
        params.rSource = Number.isFinite(fState.filterCfg.rSource) ? fState.filterCfg.rSource : 0.5;
      }
      return params;
    }

    function handleSaveCustomPreset(ev) {
      if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
      const name = ($('fltCustomName') && $('fltCustomName').value || '').trim();
      if (!name) {
        showCustomError('请输入自定义预设名称。');
        return;
      }
      const tag = ($('fltCustomTag') && $('fltCustomTag').value || '').trim() || '自定义';
      const desc = ($('fltCustomDesc') && $('fltCustomDesc').value || '').trim();
      const topoKey = ($('fltCustomTopology') && $('fltCustomTopology').value) || 'rc1_lp';
      const params = readCustomModalParams(topoKey);
      if (!params) return;

      const normalized = FilterEsdCalc.normalizeCustomPreset({
        id: fState.editingCustomPresetId || undefined,
        name,
        tag,
        desc,
        topology: topoKey,
        params,
      });
      if (!normalized) {
        showCustomError('自定义预设参数校验失败，请检查输入。');
        return;
      }

      const idx = fState.editingCustomPresetId
        ? fState.customFilterPresets.findIndex((p) => p.id === fState.editingCustomPresetId)
        : -1;
      if (idx >= 0) {
        fState.customFilterPresets[idx] = normalized;
      } else {
        fState.customFilterPresets.push(normalized);
      }

      const persisted = saveCustomPresets();
      renderFilterPresetGrid();
      populateQuickPresets();
      applyFilterPreset(normalized.id);
      closeCustomModal();
      showStatus(
        (idx >= 0 ? '已更新并应用自定义预设「' : '已添加并应用自定义预设「') + normalized.name + '」' + (persisted ? '。' : '（当前环境未启用本地持久化）。'),
        'ok',
      );
    }

    function handleDeleteCustomPreset(presetId) {
      const idx = fState.customFilterPresets.findIndex((p) => p.id === presetId);
      if (idx < 0) return;
      const removed = fState.customFilterPresets[idx];
      fState.customFilterPresets.splice(idx, 1);
      saveCustomPresets();
      if (fState.activeFilterPreset === presetId) {
        fState.activeFilterPreset = '';
      }
      renderFilterPresetGrid();
      populateQuickPresets();
      renderFilterView();
      showStatus('已删除自定义预设「' + removed.name + '」。', 'ok');
    }

    function applyFilterPreset(presetId) {
      const preset = getAllFilterPresets().find((p) => p.id === presetId);
      if (!preset) return;
      fState.activeFilterPreset = preset.id;
      fState.filterCfg = Object.assign(
        {},
        fState.filterCfg,
        { topology: preset.topology, rLoad: 0, rSource: 0, cEsrMohm: 0, cEslNh: 0 },
        preset.params,
      );
      syncFilterInputsFromState();
      renderFilterView();
      // Only preset changes reset the inverse design target. Keep manual edits on redraw.
      const result = fState.lastFilterResult;
      if (!result) return;
      const hz = FilterEsdCalc.TOPOLOGIES[result.config.topology].fields.includes('l') ? result.f0Hz : result.fcHz;
      const unit = hz >= 1e6 ? 1e6 : hz >= 1e3 ? 1e3 : 1;
      if ($('fltTargetFreqUnit')) $('fltTargetFreqUnit').value = String(unit);
      if ($('fltTargetFreqVal')) $('fltTargetFreqVal').value = String(Number((hz / unit).toPrecision(6)));
      if ($('fltSolveResult')) {
        const defHint = inverseHint();
        $('fltSolveResult').textContent = defHint;
        $('fltSolveResult').title = defHint;
      }
      if ($('fltQuickPreset') && fState.mode === 'filter') {
        $('fltQuickPreset').value = preset.id;
      }
    }

    function handleSolveTargetFreq() {
      const fVal = Number(($('fltTargetFreqVal') && $('fltTargetFreqVal').value) || 0);
      const fUnit = Number(($('fltTargetFreqUnit') && $('fltTargetFreqUnit').value) || 1);
      const targetHz = fVal * fUnit;
      const topo = fState.filterCfg.topology;
      const fixedC = (topo === 'pi_clc' || topo === 'pi_crc') ? fState.filterCfg.c2 : fState.filterCfg.c1;
      const solved = FilterEsdCalc.solveComponentFromTarget(topo, targetHz, fixedC, fState.filterCfg);
      if (!solved) {
        setResultText(['fltSolveResult'], '请输入有效的目标频率和电容值。');
        return;
      }
      if (solved.solvedParam === 'l' && solved.e24L_H) {
        fState.filterCfg.l = solved.e24L_H;
      } else if (solved.e24R_Ohm) {
        fState.filterCfg.r1 = solved.e24R_Ohm;
        if (topo === 'rc2' || topo === 'rc3') {
          fState.filterCfg.r2 = solved.e24R_Ohm;
          fState.filterCfg.r3 = solved.e24R_Ohm;
        }
      }
      fState.activeFilterPreset = '';
      syncFilterInputsFromState();
      renderFilterView();
      // Preserve the user's entered target frequency in #fltTargetFreqVal / #fltTargetFreqUnit untouched.
      if ($('fltSolveResult')) {
        const summary = solved.solvedParam === 'l'
          ? solved.summary.replace('实际 f0=', '理想谐振 f0=') + ' · 实际电路截止频率 (-3 dB) ' + $('fltKpiFc').textContent
          : solved.summary;
        setResultText(['fltSolveResult'], summary);
      }
      showStatus('已填入反算 E24 标准值。', 'ok');
    }

    function handleApplyE24() {
      const res = fState.lastFilterResult;
      if (!res || !res.e24Suggestion) return;
      const map = res.e24Suggestion.map || {};
      ['r1', 'c1', 'r2', 'c2', 'r3', 'c3', 'l'].forEach((k) => {
        if (map[k] && Number.isFinite(map[k])) fState.filterCfg[k] = map[k];
      });
      fState.activeFilterPreset = '';
      syncFilterInputsFromState();
      renderFilterView();
      showStatus('已应用所有 E24 标准推荐值。', 'ok');
    }

    async function handleCopyBom() {
      const res = fState.lastFilterResult;
      if (!res || !res.e24Suggestion) return;
      const txt = res.topologyLabel + ' (' + FilterEsdCalc.formatSI(res.fcHz, 'Hz', 2) + '): ' + res.e24Suggestion.bomSummary;
      if (typeof copyTextToClipboard === 'function') {
        const ok = await copyTextToClipboard(txt);
        showStatus(ok ? '已复制 BOM 参数到剪贴板。' : '请手动复制 BOM 参数。', ok ? 'ok' : 'warn');
      }
    }

    // ===== Tab 2: Port & ESD Protection =====
    function buildMergedBoardSummary() {
      const summary = {};
      const netsSet = new Set();
      const mergedNets = [];
      const mergedComps = [];
      const byRef = new Map();

      const pushNet = (n) => {
        if (!n) return;
        const name = typeof n === 'string' ? n.trim() : String(n.net || n.name || '').trim();
        if (!name || netsSet.has(name)) return;
        netsSet.add(name);
        mergedNets.push(typeof n === 'string' ? name : n);
      };
      const pushComp = (c) => {
        if (!c || typeof c !== 'object') return;
        const ref = String(c.refdes || c.ref || c.designator || '').trim();
        const id = ref.toUpperCase();
        const existing = byRef.get(id);
        if (!existing) {
          const copy = { ...c };
          if (c.net) copy.nets = [...(Array.isArray(c.nets) ? c.nets : []), c.net];
          if (id) byRef.set(id, copy);
          mergedComps.push(copy);
          return;
        }
        if (c.net) existing.nets = [...new Set([...(existing.nets || []), c.net])];
        for (const [field, value] of Object.entries(c)) {
          if (['nets', 'pads', 'pins'].includes(field) && Array.isArray(value)) {
            existing[field] = [...new Set([...(existing[field] || []), ...value])];
          } else if (value != null && value !== '') existing[field] = value;
        }
      };

      if (typeof state !== 'undefined' && state) {
        if (state.boardSummary && typeof state.boardSummary === 'object') {
          Object.assign(summary, state.boardSummary);
          (Array.isArray(state.boardSummary.nets) ? state.boardSummary.nets : []).forEach(pushNet);
          (Array.isArray(state.boardSummary.net_names) ? state.boardSummary.net_names : []).forEach(pushNet);
          (Array.isArray(state.boardSummary.signal_nets) ? state.boardSummary.signal_nets : []).forEach(pushNet);
          (Array.isArray(state.boardSummary.components) ? state.boardSummary.components : []).forEach(pushComp);
          (Array.isArray(state.boardSummary.connectors) ? state.boardSummary.connectors : []).forEach(pushComp);
        }
        if (Array.isArray(state.rails) && state.rails.length) {
          summary.rails = state.rails.slice();
          state.rails.forEach(pushNet);
        }
        if (state.analysis && typeof state.analysis === 'object') {
          if (Array.isArray(state.analysis.rails)) {
            summary.rails = (summary.rails || []).concat(state.analysis.rails);
            state.analysis.rails.forEach(pushNet);
          }
          (Array.isArray(state.analysis.nets) ? state.analysis.nets : []).forEach(pushNet);
          (Array.isArray(state.analysis.signal_nets) ? state.analysis.signal_nets : []).forEach(pushNet);
          (Array.isArray(state.analysis.components) ? state.analysis.components : []).forEach(pushComp);
        }
        const impChecks = (typeof getImpedanceChecks === 'function' ? getImpedanceChecks() : null) ||
          (state.analysis && (state.analysis.impedance || state.analysis.impedance_checks)) || null;
        if (impChecks && typeof impChecks === 'object') {
          (Array.isArray(impChecks.dp) ? impChecks.dp : []).forEach((p) => {
            if (!p) return;
            pushNet(p.pos_net);
            pushNet(p.neg_net);
            if (!p.pos_net && !p.neg_net) pushNet(p.pair_name);
          });
          (Array.isArray(impChecks.se) ? impChecks.se : []).forEach((t) => {
            if (t && t.net) pushNet(t.net);
          });
          (Array.isArray(impChecks.diff_pair_checks) ? impChecks.diff_pair_checks : []).forEach((p) => {
            if (!p) return;
            pushNet(p.pos_net);
            pushNet(p.neg_net);
            if (!p.pos_net && !p.neg_net) pushNet(p.pair_name);
          });
          (Array.isArray(impChecks.single_ended_checks) ? impChecks.single_ended_checks : []).forEach((t) => {
            if (t && t.net) pushNet(t.net);
          });
          (Array.isArray(impChecks.diff_pairs) ? impChecks.diff_pairs : []).forEach((p) => {
            if (!p) return;
            pushNet(p.pos_net);
            pushNet(p.neg_net);
            if (!p.pos_net && !p.neg_net) pushNet(p.pair_name);
          });
          (Array.isArray(impChecks.single_ended) ? impChecks.single_ended : []).forEach((t) => {
            if (t && t.net) pushNet(t.net);
          });
        }
        const scene = typeof currentPcbScene === 'function' ? currentPcbScene() : state.pcbScene;
        if (scene) {
          for (const field of ['pads', 'vias']) {
            if (Array.isArray(scene[field])) {
              summary[field] = [...(Array.isArray(summary[field]) ? summary[field] : []), ...scene[field]];
            }
          }
          const padNetsByRef = new Map();
          (Array.isArray(scene.pads) ? scene.pads : []).forEach((pad) => {
            if (!pad || !pad.ref || !pad.net) return;
            if (!padNetsByRef.has(pad.ref)) padNetsByRef.set(pad.ref, new Set());
            padNetsByRef.get(pad.ref).add(pad.net);
          });
          (Array.isArray(scene.components) ? scene.components : []).forEach((c) => {
            if (!c) return;
            const ref = String(c.refdes || c.ref || '').trim();
            const nets = ref && padNetsByRef.has(ref) ? Array.from(padNetsByRef.get(ref)) : (Array.isArray(c.nets) ? c.nets : []);
            pushComp(Object.assign({}, c, { refdes: ref, nets }));
          });
        }
        if (state.intentData && typeof state.intentData === 'object') {
          if (Array.isArray(state.intentData.series_links)) {
            summary.series_links = state.intentData.series_links.slice();
          }
          if (state.intentData.models && state.intentData.models.capacitors) {
            summary.capModels = state.intentData.models.capacitors;
          }
          if (Array.isArray(state.intentData.rails)) {
            summary.rails = (summary.rails || []).concat(state.intentData.rails);
          }
        }
        if (state.railRolesByNet && typeof state.railRolesByNet === 'object') {
          Object.entries(state.railRolesByNet).forEach(([netName, comps]) => {
            pushNet(netName);
            if (Array.isArray(comps)) {
              comps.forEach((c) => {
                if (c && c.refdes) pushComp({ refdes: c.refdes, nets: [netName] });
              });
            }
          });
        }
      }
      if (mergedNets.length) summary.nets = mergedNets;
      if (mergedComps.length) summary.components = mergedComps;
      return summary;
    }

    function refreshDetectedFilters() {
      const viewEl = $('fltViewFilter');
      if (!viewEl || typeof FilterEsdCalc.detectBoardFilterNetworks !== 'function') return;
      let bar = $('fltDetectedFiltersBar');
      if (!bar) {
        if (typeof document === 'undefined' || typeof document.createElement !== 'function') return;
        bar = document.createElement('div');
        bar.id = 'fltDetectedFiltersBar';
        bar.className = 'flt-context-bar flt-detected-filters-bar';
        bar.innerHTML =
          '<span class="flt-context-title">当前 PCB 识别到的滤波网络：</span>' +
          '<div class="flt-detected-list" id="fltDetectedFiltersList"></div>';
        const ctxBar = $('fltFilterContextBar');
        if (ctxBar && ctxBar.parentNode === viewEl) {
          if (typeof ctxBar.insertAdjacentElement === 'function') ctxBar.insertAdjacentElement('afterend', bar);
          else if (typeof viewEl.insertBefore === 'function') viewEl.insertBefore(bar, ctxBar.nextSibling || null);
        } else if (typeof viewEl.prepend === 'function') {
          viewEl.prepend(bar);
        } else if (typeof viewEl.appendChild === 'function') {
          viewEl.appendChild(bar);
        }
        bar.addEventListener('click', (ev) => {
          const btn = closestControl(ev, '[data-detected-flt-idx]');
          if (!btn) return;
          const item = fState.detectedFilters[Number(btn.dataset.detectedFltIdx)];
          if (!item) return;
          fState.activeFilterPreset = '';
          fState.filterCfg = Object.assign(
            FilterEsdCalc.sanitizeConfigForTopology(fState.filterCfg, item.topology),
            item.params,
            { topology: item.topology },
          );
          syncFilterInputsFromState();
          renderFilterView();
          showStatus('已从当前 PCB 载入滤波网络「' + item.label + '」。', 'ok');
        });
      }
      const summary = buildMergedBoardSummary();
      const filters = FilterEsdCalc.detectBoardFilterNetworks(summary);
      fState.detectedFilters = filters;
      const listEl = $('fltDetectedFiltersList');
      if (!listEl) return;
      if (!filters.length) {
        bar.hidden = true;
        return;
      }
      bar.hidden = false;
      const provPill = (typeof EpProvenance !== 'undefined' && EpProvenance)
        ? EpProvenance.pillHtml({ source: 'board_attribute', basis: '从当前 PCB 拓扑与器件值自动识别' })
        : '';
      listEl.innerHTML = filters
        .map((flt, idx) =>
          '<button type="button" class="flt-port-pill" data-detected-flt-idx="' + idx + '" title="' + esc(flt.detail) + '">' +
          '<strong>' + esc(flt.label) + '</strong>' +
          '<span>载入参数</span>' +
          provPill +
          '</button>'
        )
        .join('');
    }

    function refreshDetectedPorts() {
      refreshDetectedFilters();
      const listEl = $('fltDetectedPortsList');
      if (!listEl) return;
      if (fState.opened && fState.mode === 'esd' && typeof ensureBoardScene === 'function' &&
          typeof currentPcbScene === 'function' && state.boardToken && !currentPcbScene()) {
        ensureBoardScene(state.boardToken);
      }
      const summary = buildMergedBoardSummary();
      const ports = FilterEsdCalc.detectBoardExternalPorts(summary);
      fState.detectedPorts = ports;
      const countEl = $('fltDetectedPortsCount');
      if (countEl) {
        countEl.textContent = ports.length ? '(' + ports.length + ')' : '';
      }
      if (!ports.length) {
        const hasBoard = typeof state !== 'undefined' && state && Boolean(state.boardToken || state.filename);
        listEl.innerHTML = hasBoard
          ? '<span class="flt-muted">当前 PCB 暂未识别到命名的外部端口网络，可直接从下方选择端口预设。</span>'
          : '<span class="flt-muted">未同步 PCB 工程，可直接选择下方端口预设配置 ESD 防护方案。</span>';
        return;
      }
      listEl.innerHTML = ports
        .map((p, idx) => {
          const stCls = p.protectionStatus === 'protected' ? 'flt-port-status-ok' : 'flt-port-status-miss';
          const stHtml = p.protectionSummary
            ? '<span class="' + stCls + '">' + esc(p.protectionSummary) + '</span>'
            : '';
          return '<button type="button" class="flt-port-pill" data-detected-idx="' + idx + '" title="' + esc(p.detail) + '">' +
            '<strong>' + esc(p.sourceLabel) + '</strong>' +
            '<span>' + esc(p.presetName) + ' · ' + p.profile.channelCount + ' 路 · 载入</span>' +
            stHtml +
            '</button>';
        })
        .join('');
    }

    function syncEsdInputsFromState() {
      const c = fState.esdCfg;
      if ($('fltEsdVoltage')) $('fltEsdVoltage').value = String(c.workingVoltageV);
      if ($('fltEsdCap')) $('fltEsdCap').value = String(c.maxCapacitancePf);
      if ($('fltEsdChannels')) $('fltEsdChannels').value = String(c.channelCount);
      if ($('fltEsdPortTrace')) $('fltEsdPortTrace').value = String(c.portTraceMm);
      if ($('fltEsdGndViaTrace')) $('fltEsdGndViaTrace').value = String(c.gndViaTraceMm);
      if ($('fltEsdBidir')) $('fltEsdBidir').value = c.bidirectional ? '1' : '0';
      if ($('fltEsdLevel')) $('fltEsdLevel').value = String(c.esdLevelKv);
      if ($('fltEsdPkg')) $('fltEsdPkg').value = c.packagePref || '不限';
      if ($('chkFltSeriesR')) $('chkFltSeriesR').checked = Boolean(c.includeSeriesR);
      if ($('chkFltCmc')) $('chkFltCmc').checked = Boolean(c.includeCmc);
    }

    function readEsdInputsToState() {
      const v = Number(($('fltEsdVoltage') && $('fltEsdVoltage').value) || 5);
      const cap = Number(($('fltEsdCap') && $('fltEsdCap').value) || 3);
      fState.esdCfg.workingVoltageV = Number.isFinite(v) && v > 0 ? v : 5;
      fState.esdCfg.maxCapacitancePf = Number.isFinite(cap) && cap > 0 ? cap : 3;
      fState.esdCfg.channelCount = Number(($('fltEsdChannels') && $('fltEsdChannels').value) || 2);
      for (const [id, field] of [['fltEsdPortTrace', 'portTrace'], ['fltEsdGndViaTrace', 'gndViaTrace']]) {
        const el = /** @type {HTMLInputElement | null} */ ($(id));
        if (!el) continue;
        const mm = Number(el.value);
        if (el.value !== '' && Number.isFinite(mm) && mm >= 0 && mm !== fState.esdCfg[field + 'Mm']) {
          fState.esdCfg[field + 'Mm'] = mm;
          fState.esdCfg[field + 'Source'] = 'manual';
        }
      }
      fState.esdCfg.bidirectional = ($('fltEsdBidir') && $('fltEsdBidir').value) === '1';
      fState.esdCfg.esdLevelKv = Number(($('fltEsdLevel') && $('fltEsdLevel').value) || 15);
      fState.esdCfg.packagePref = ($('fltEsdPkg') && $('fltEsdPkg').value) || '不限';
      fState.esdCfg.includeSeriesR = Boolean($('chkFltSeriesR') && $('chkFltSeriesR').checked);
      fState.esdCfg.includeCmc = Boolean($('chkFltCmc') && $('chkFltCmc').checked);
    }

    function rebuildLcKeywordPreview() {
      const res = fState.lastEsdResult;
      if (!res) return;
      const chips = res.keywordChips.map((chip) => ({
        ...chip,
        enabled: Object.prototype.hasOwnProperty.call(fState.chipOverrides, chip.id)
          ? fState.chipOverrides[chip.id]
          : chip.enabled,
      }));
      const chipsHost = $('fltLcChips');
      if (chipsHost) {
        chipsHost.innerHTML = chips
          .map((chip) =>
            '<button type="button" class="flt-kw-chip" data-kw-id="' + esc(chip.id) + '" aria-pressed="' + String(chip.enabled) + '">' +
            '<span>' + esc(chip.label) + ': ' + esc(chip.text) + '</span>' +
            '</button>'
          )
          .join('');
      }
      const kwString = chips.filter((c) => c.enabled).map((c) => c.text).join(' ');
      if ($('fltLcInput')) $('fltLcInput').value = kwString;
    }

    function loadCustomEsdParts() {
      try {
        if (typeof window === 'undefined' || !window.localStorage) return [];
        const raw = window.localStorage.getItem(CUSTOM_ESD_STORAGE_KEY);
        if (!raw) return [];
        const arr = JSON.parse(raw);
        return Array.isArray(arr) ? arr.filter((x) => x && x.part) : [];
      } catch (_e) {
        return [];
      }
    }

    function saveCustomEsdParts() {
      try {
        if (typeof window !== 'undefined' && window.localStorage) {
          window.localStorage.setItem(CUSTOM_ESD_STORAGE_KEY, JSON.stringify(fState.customEsdParts));
        }
      } catch (_e) { /* ignore */ }
    }

    function renderCustomEsdList() {
      const host = $('fltCustomEsdList');
      if (!host) return;
      if (!fState.customEsdParts.length) {
        host.innerHTML = '<span class="flt-muted">暂无自定义型号，添加后将实时参与评分推荐。</span>';
        return;
      }
      host.innerHTML = fState.customEsdParts.map((p, idx) =>
        '<div class="flt-custom-esd-item">' +
          '<span class="mono">' + esc(p.part) + ' (' + esc(p.vrwm) + ' V, ' + esc(p.cjPf) + ' pF, ' + esc(p.channels) + 'ch)</span>' +
          '<button type="button" class="btn btn-xs btn-ghost" data-custom-esd-del="' + idx + '" title="删除自定义型号">×</button>' +
        '</div>'
      ).join('');
      host.querySelectorAll('[data-custom-esd-del]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const i = Number(btn.getAttribute('data-custom-esd-del'));
          if (Number.isInteger(i) && i >= 0) {
            fState.customEsdParts.splice(i, 1);
            saveCustomEsdParts();
            renderCustomEsdList();
            renderEsdView();
          }
        });
      });
    }

    function renderEsdView(readInputs = false) {
      const error = inputError(['fltEsdVoltage','fltEsdCap','fltEsdChannels','fltEsdPortTrace','fltEsdGndViaTrace'], [], true);
      if ($('btnFltCopyLc')) $('btnFltCopyLc').disabled = Boolean(error);
      if (error) {
        fState.lastEsdResult = null;
        setResultText(['fltEsdSummaryTag','fltEsdRecList','fltEsdTraceEstimate'], '');
        setResultText(['fltEsdTipsList','fltLcChips','fltAuxKeywords'], '');
        if ($('fltLcInput')) $('fltLcInput').value = '';
        if (fState.mode === 'esd' && $('fltTopMeta')) $('fltTopMeta').textContent = '参数待修正';
        return;
      }
      if (readInputs) readEsdInputsToState();
      const res = FilterEsdCalc.recommendPortProtection(Object.assign({}, fState.esdCfg, { customParts: fState.customEsdParts }));
      fState.lastEsdResult = res;

      const recHost = $('fltEsdRecList');
      if (recHost) {
        recHost.innerHTML = (res.hasMatchingTvs ? '' :
          '<p>没有同时满足接口、极性、电压、电容和静电等级的 TVS。请核对参数或补充自定义型号。</p>') + res.recommendations
          .map((rec) =>
            '<article class="flt-rec-card" data-esd-role="' + esc(rec.role) + '">' +
            '<div class="flt-rec-head">' +
            '<span class="flt-rec-part mono">' + esc(rec.part) + '</span>' +
            '<span class="flt-rec-type">' + esc(rec.type) + '</span>' +
            '</div>' +
            '<div class="flt-rec-specs">' +
            '<span class="flt-spec-tag" title="反向截止工作电压">V_RWM ' + esc(rec.vrwm) + '</span>' +
            '<span class="flt-spec-tag" title="单线寄生结电容">Cj ' + esc(rec.cjPf) + '</span>' +
            (rec.vcClamp ? '<span class="flt-spec-tag" title="钳位电压 Vc">Vc ' + esc(rec.vcClamp) + '</span>' : '') +
            (rec.dynamicClampV != null ? '<span class="flt-spec-tag" title="目录 Vc 加走线感应电压，非实测 IC 端电压">8 kV 路径残压估算 ≈ ' + rec.dynamicClampV.toFixed(1) + ' V</span>' : '') + // eds-allow: copy
            '<span class="flt-spec-tag" title="通道数与极性">' + esc(rec.channels) + '</span>' +
            '<span class="flt-spec-tag" title="推荐常用标准封装">常用封装：' + esc(rec.pkg) + '</span>' +
            '<span class="flt-spec-tag" title="静电防护等级">' + esc(rec.esdKv) + '</span>' +
            (rec.datasheetRef && typeof EpProvenance !== 'undefined' && EpProvenance ? EpProvenance.pillHtml({ source: 'datasheet_catalog', basis: rec.datasheetRef }) : '') +
            '</div>' +
            '<div class="flt-rec-reason">' + esc(rec.reason) + '</div>' +
            '</article>'
          )
          .join('');
      }

      const estimate = $('fltEsdTraceEstimate');
      if (estimate) {
        const source = ref => ref === 'manual' ? '手动' : ref ? ref + ' 直线估算' : '默认';
        const p = res.parasitics;
        estimate.textContent = '端口侧 ' + source(fState.esdCfg.portTraceSource) + '，接地侧 ' +
          source(fState.esdCfg.gndViaTraceSource) + '。按 0.9 nH/mm 估算两段走线共 ' +
          p.traceInductanceNh.toFixed(2) + ' nH。IEC 8 kV 接触放电参考前沿（30 A / 0.8 ns）下，' +
          '路径残压增量约 ' + p.extraClampV.toFixed(1) + ' V。请用实际布线长度校正，结果仅用于布局比较。';
      }
      const tipsHost = $('fltEsdTipsList');
      if (tipsHost) {
        tipsHost.innerHTML = res.layoutTips.map((tip) => '<li>' + esc(tip) + '</li>').join('');
      }

      const summaryEl = $('fltEsdSummaryTag');
      if (summaryEl) {
        summaryEl.textContent =
          res.config.workingVoltageV + ' V · ≤' + res.config.maxCapacitancePf + ' pF · ' +
          res.config.channelCount + '路' + (res.config.bidirectional ? '双向' : '单向');
      }

      rebuildLcKeywordPreview();

      const auxHost = $('fltAuxKeywords');
      if (auxHost) {
        if (res.auxKeywords && res.auxKeywords.length) {
          auxHost.hidden = false;
          auxHost.innerHTML =
            '<span>配套器件搜索词：</span>' +
            res.auxKeywords
              .map((aux, i) =>
                '<button type="button" class="btn btn-xs" data-aux-kw="' + i + '" title="点击复制">' +
                esc(aux.label + '：' + aux.keywords) +
                '</button>'
              )
              .join('');
        } else {
          auxHost.hidden = true;
          auxHost.innerHTML = '';
        }
      }

      if ($('fltTopMeta') && fState.mode === 'esd') {
        const preset = FilterEsdCalc.PORT_PRESETS.find((p) => p.id === fState.activePortPreset);
        $('fltTopMeta').textContent = (preset ? preset.name : '端口防护') + ' · ±' + res.config.esdLevelKv + ' kV';
      }

      if ($('fltPortPresetGrid')) {
        /** @type {NodeListOf<HTMLButtonElement>} */ ($('fltPortPresetGrid').querySelectorAll('[data-port-preset]')).forEach((b) => {
          b.setAttribute('aria-pressed', String(b.dataset.portPreset === fState.activePortPreset));
        });
      }
    }

    function applyPortPreset(presetId, overrides) {
      const preset = FilterEsdCalc.PORT_PRESETS.find((p) => p.id === presetId);
      if (!preset) return;
      fState.activePortPreset = preset.id;
      fState.esdCfg = Object.assign({}, preset.defaults, overrides || {});
      fState.chipOverrides = {};
      syncEsdInputsFromState();
      renderEsdView();
      if ($('fltQuickPreset') && fState.mode === 'esd') {
        $('fltQuickPreset').value = preset.id;
      }
    }

    function populateQuickPresets() {
      const sel = $('fltQuickPreset');
      if (!sel) return;
      const customPlaceholder = '<option value="">自定义</option>';
      if (fState.mode === 'filter') {
        const builtinOpts = FilterEsdCalc.FILTER_PRESETS
          .map((p) => '<option value="' + esc(p.id) + '">' + esc(p.name) + '</option>')
          .join('');
        const customOpts = fState.customFilterPresets.length
          ? '<optgroup label="自定义预设">' +
            fState.customFilterPresets
              .map((p) => '<option value="' + esc(p.id) + '">' + esc(p.name) + '</option>')
              .join('') +
            '</optgroup>'
          : '';
        sel.innerHTML = customPlaceholder + builtinOpts + customOpts;
        sel.value = fState.activeFilterPreset || '';
      } else {
        sel.innerHTML = customPlaceholder + FilterEsdCalc.PORT_PRESETS
          .map((p) => '<option value="' + esc(p.id) + '">' + esc(p.name) + '</option>')
          .join('');
        sel.value = fState.activePortPreset || '';
      }
    }

    function setMode(nextMode) {
      fState.mode = nextMode === 'esd' ? 'esd' : 'filter';
      if ($('fltViewFilter')) $('fltViewFilter').hidden = fState.mode !== 'filter';
      if ($('fltViewEsd')) $('fltViewEsd').hidden = fState.mode !== 'esd';
      if ($('fltModes')) {
        /** @type {NodeListOf<HTMLButtonElement>} */ ($('fltModes').querySelectorAll('[data-mode]')).forEach((b) => {
          b.setAttribute('aria-pressed', String(b.dataset.mode === fState.mode));
        });
      }
      populateQuickPresets();
      if (fState.mode === 'filter') {
        renderFilterView();
      } else {
        refreshDetectedPorts();
        renderEsdView();
      }
    }

    function toggle(openFlag) {
      fState.opened = Boolean(openFlag);
    }

    function deactivate() {
      disconnectChartGridObserver();
      if (!fState.opened) return;
      toggle(false);
    }

    function activate() {
      if (fState.opened) return;
      toggle(true);
      connectChartGridObserver();
      refreshDetectedPorts();
      if (fState.mode === 'filter') renderFilterView();
      else renderEsdView();
    }

    function dispose() {
      disconnectChartGridObserver();
      chartGridObserver = null;
      chartGridEl = null;
      if (statusTimer) {
        clearTimeout(statusTimer);
        statusTimer = null;
      }
      if (typeof offContext === 'function') {
        offContext();
        offContext = null;
      }
      if (typeof offSceneReady === 'function') {
        offSceneReady();
        offSceneReady = null;
      }
      if (pagehideBound && typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
        window.removeEventListener('pagehide', dispose);
        pagehideBound = false;
      }
      if (fState.opened) toggle(false);
    }

    function close() {
      if (!fState.opened) return;
      if (typeof Router !== 'undefined' && Router && Router.current() === 'filter') {
        Router.navigate(Router.lastWorkspace(), { trigger: 'close' });
        return;
      }
      deactivate();
    }

    function open(trigger = 'tools') {
      const opts = typeof trigger === 'object' && trigger !== null
        ? trigger
        : { trigger: typeof trigger === 'string' && trigger ? trigger : 'tools' };
      if (typeof Router !== 'undefined' && Router && typeof Router.navigate === 'function') {
        Router.navigate('filter', opts);
        return;
      }
      activate();
    }

    function redraw() {
      if (!fState.opened) return;
      if (fState.mode === 'filter' && fState.lastFilterResult) {
        renderBodeSvg(fState.lastFilterResult);
        renderStepSvg(fState.lastFilterResult);
        renderSchematicSvg(fState.lastFilterResult);
      }
    }

    function populateStaticLists() {
      const topoOptions = Object.keys(FilterEsdCalc.TOPOLOGIES)
        .map((id) => {
          const t = FilterEsdCalc.TOPOLOGIES[id];
          return '<option value="' + esc(t.id) + '">' + esc(t.label) + '</option>';
        })
        .join('');
      const topoSel = $('fltTopology');
      if (topoSel) topoSel.innerHTML = topoOptions;
      const customTopoSel = $('fltCustomTopology');
      if (customTopoSel) customTopoSel.innerHTML = topoOptions;
      renderFilterPresetGrid();
      const pGrid = $('fltPortPresetGrid');
      if (pGrid) {
        pGrid.innerHTML = FilterEsdCalc.PORT_PRESETS
          .map((p) =>
            '<button type="button" class="flt-preset-btn" data-port-preset="' + esc(p.id) + '" title="' + esc(p.desc) + '" aria-pressed="false">' +
            '<span class="flt-preset-name">' + esc(p.name) + '</span>' +
            '<span class="flt-preset-tag">' + esc(p.defaults.workingVoltageV + 'V · ≤' + p.defaults.maxCapacitancePf + 'pF') + '</span>' +
            '</button>'
          )
          .join('');
      }
    }

    function syncLeftCollapsed() {
      if (panel && typeof panel.querySelectorAll === 'function') {
        panel.querySelectorAll('.flt-workarea').forEach((wa) => {
          wa.classList.toggle('is-left-collapsed', fState.leftCollapsed);
        });
      }
      const btn = $('btnFltToggleLeft');
      if (btn) {
        btn.setAttribute('aria-expanded', String(!fState.leftCollapsed));
        btn.classList.toggle('active', !fState.leftCollapsed);
        btn.textContent = fState.leftCollapsed ? '展开参数栏 ▸' : '收起参数栏 ◂';
      }
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(() => redraw());
      } else {
        redraw();
      }
    }

    function syncDetectedPortsBarCollapsed() {
      const bar = $('fltDetectedPortsBar');
      if (bar) bar.classList.toggle('is-collapsed', fState.detectedPortsCollapsed);
      const btn = $('btnFltTogglePortsBar');
      if (btn) {
        btn.setAttribute('aria-expanded', String(!fState.detectedPortsCollapsed));
        btn.textContent = fState.detectedPortsCollapsed ? '展开 ▾' : '收起 ▴';
      }
    }

    function bind() {
      if (!panel || typeof FilterEsdCalc === 'undefined') return;
      fState.customFilterPresets = loadCustomPresets();
      fState.customEsdParts = loadCustomEsdParts();
      populateStaticLists();
      populateQuickPresets();
      syncFilterInputsFromState();
      syncEsdInputsFromState();
      renderCustomEsdList();
      renderFilterView();
      renderEsdView();
      refreshDetectedPorts();

      if ($('btnFltToggleLeft')) {
        $('btnFltToggleLeft').addEventListener('click', () => {
          fState.leftCollapsed = !fState.leftCollapsed;
          syncLeftCollapsed();
        });
      }
      if (panel && typeof panel.querySelectorAll === 'function') {
        panel.querySelectorAll('[data-flt-hide-left]').forEach((btn) => {
          btn.addEventListener('click', () => {
            fState.leftCollapsed = true;
            syncLeftCollapsed();
          });
        });
      }
      if ($('btnFltTogglePortsBar')) {
        $('btnFltTogglePortsBar').addEventListener('click', () => {
          fState.detectedPortsCollapsed = !fState.detectedPortsCollapsed;
          syncDetectedPortsBarCollapsed();
        });
      }
      syncLeftCollapsed();
      syncDetectedPortsBarCollapsed();

      if (typeof Router !== 'undefined' && Router && typeof Router.registerFullWidth === 'function') {
        Router.registerFullWidth('filter', {
          title: '滤波与端口防护',
          bodyClass: 'flt-standalone-active',
          activate,
          deactivate,
          isOpen: () => fState.opened,
        });
      }

      if ($('fltModes')) {
        $('fltModes').addEventListener('click', (ev) => {
          const btn = closestControl(ev, '[data-mode]');
          if (btn) setMode(btn.dataset.mode);
        });
      }

      if ($('fltQuickPreset')) {
        $('fltQuickPreset').addEventListener('change', (ev) => {
          const id = /** @type {HTMLSelectElement} */ (ev.target).value;
          if (!id) {
            if (fState.mode === 'filter') {
              fState.activeFilterPreset = '';
              renderFilterView();
            } else {
              fState.activePortPreset = '';
              renderEsdView();
            }
            return;
          }
          if (fState.mode === 'filter') applyFilterPreset(id);
          else applyPortPreset(id);
        });
      }

      if ($('fltPresetGrid')) {
        $('fltPresetGrid').addEventListener('click', (ev) => {
          const addBtn = closestControl(ev, '[data-flt-add-custom]');
          if (addBtn) {
            openCustomModal(null);
            return;
          }
          const editBtn = closestControl(ev, '[data-custom-edit]');
          if (editBtn) {
            openCustomModal(editBtn.dataset.customEdit);
            return;
          }
          const delBtn = closestControl(ev, '[data-custom-del]');
          if (delBtn) {
            handleDeleteCustomPreset(delBtn.dataset.customDel);
            return;
          }
          const btn = closestControl(ev, '[data-flt-preset]');
          if (btn) applyFilterPreset(btn.dataset.fltPreset);
        });
      }

      if ($('fltCustomTopology')) {
        $('fltCustomTopology').addEventListener('change', () => {
          syncCustomFieldVisibility();
          showCustomError('');
        });
      }
      if ($('btnFltCustomFromCurrent')) {
        $('btnFltCustomFromCurrent').addEventListener('click', () => {
          fillCustomModalParams(fState.filterCfg);
          showCustomError('');
        });
      }
      if ($('fltCustomForm')) {
        $('fltCustomForm').addEventListener('submit', handleSaveCustomPreset);
      }
      if ($('fltCustomModal')) {
        if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
          EDS.DialogFocus.configure($('fltCustomModal'), 'fltCustomName', null, closeCustomModal, { visibility: 'hidden' });
        }
        $('fltCustomModal').addEventListener('click', (ev) => {
          if (ev.target === $('fltCustomModal') || closestControl(ev, '[data-custom-close]')) {
            closeCustomModal();
          }
        });
        $('fltCustomModal').addEventListener('cancel', (ev) => {
          ev.preventDefault();
          closeCustomModal();
        });
        $('fltCustomModal').addEventListener('keydown', (ev) => {
          if (ev.key === 'Escape' && !ev.defaultPrevented) {
            closeCustomModal();
          }
        });
      }

      const onTopologyChange = () => {
        const nextTopo = ($('fltTopology') && $('fltTopology').value) || 'rc1_lp';
        fState.activeFilterPreset = '';
        fState.filterCfg = FilterEsdCalc.sanitizeConfigForTopology(fState.filterCfg, nextTopo);
        syncFilterInputsFromState();
        renderFilterView();
        if ($('fltSolveResult')) {
          const defHint = inverseHint();
          $('fltSolveResult').textContent = defHint;
          $('fltSolveResult').title = defHint;
        }
      };

      const onFilterParamChange = () => {
        fState.activeFilterPreset = '';
        setResultText(['fltSolveResult'], inverseHint());
        renderFilterView(true);
      };

      if ($('fltTopology')) {
        $('fltTopology').addEventListener('change', onTopologyChange);
      }

      ['fltR1Val', 'fltR1Unit', 'fltC1Val', 'fltC1Unit',
        'fltR2Val', 'fltR2Unit', 'fltC2Val', 'fltC2Unit',
        'fltR3Val', 'fltR3Unit', 'fltC3Val', 'fltC3Unit',
        'fltLVal', 'fltLUnit', 'fltRLoadVal', 'fltRLoadUnit',
        'fltRSourceVal', 'fltRSourceUnit', 'fltCEsrMohm', 'fltCEslNh'].forEach((id) => {
        const el = $(id);
        if (!el) return;
        el.addEventListener(el.tagName === 'SELECT' ? 'change' : 'input', onFilterParamChange);
      });

      if ($('btnFltSolveTarget')) {
        $('btnFltSolveTarget').addEventListener('click', handleSolveTargetFreq);
      }
      const resetTargetHint = () => {
        if (fState.lastFilterResult) setResultText(['fltSolveResult'], inverseHint());
      };
      $('fltTargetFreqVal')?.addEventListener('input', resetTargetHint);
      $('fltTargetFreqUnit')?.addEventListener('change', resetTargetHint);
      if ($('btnFltApplyE24')) {
        $('btnFltApplyE24').addEventListener('click', handleApplyE24);
      }
      if ($('btnFltCopyBom')) {
        $('btnFltCopyBom').addEventListener('click', handleCopyBom);
      }

      // Tab 2 bindings
      if ($('fltPortPresetGrid')) {
        $('fltPortPresetGrid').addEventListener('click', (ev) => {
          const btn = closestControl(ev, '[data-port-preset]');
          if (btn) applyPortPreset(btn.dataset.portPreset);
        });
      }

      if ($('fltDetectedPortsList')) {
        $('fltDetectedPortsList').addEventListener('click', (ev) => {
          const btn = closestControl(ev, '[data-detected-idx]');
          if (!btn) return;
          const item = fState.detectedPorts[Number(btn.dataset.detectedIdx)];
          if (!item) return;
          applyPortPreset(item.portType, item.profile);
          showStatus('已载入接口「' + item.sourceLabel + '」防护参数。', 'ok');
        });
      }

      const onEsdParamChange = () => {
        fState.chipOverrides = {};
        renderEsdView(true);
      };

      ['fltEsdVoltage', 'fltEsdCap', 'fltEsdChannels', 'fltEsdBidir',
        'fltEsdPortTrace', 'fltEsdGndViaTrace', 'fltEsdLevel', 'fltEsdPkg', 'chkFltSeriesR', 'chkFltCmc'].forEach((id) => {
        const el = /** @type {HTMLInputElement | HTMLSelectElement} */ ($(id));
        if (!el) return;
        el.addEventListener(el.tagName === 'SELECT' || el.type === 'checkbox' ? 'change' : 'input', onEsdParamChange);
      });

      if ($('btnFltAddCustomEsd')) {
        const customIds = ['fltCustomEsdVrwm','fltCustomEsdCj','fltCustomEsdCh','fltCustomEsdKv'];
        let customError = '';
        for (const id of customIds) {
          $(id)?.addEventListener('input', () => {
            if (!customError) return;
            const status = $('fltStatusBar');
            const previous = customError;
            customError = inputError(customIds);
            if (status && status.textContent === previous) {
              if (customError) showStatus(customError, 'warn');
              else status.hidden = true;
            }
          });
        }
        $('btnFltAddCustomEsd').addEventListener('click', () => {
          const part = String(($('fltCustomEsdPart') && $('fltCustomEsdPart').value) || '').trim();
          if (!part) {
            showStatus('请填写自定义 TVS / ESD 型号名称。', 'warn');
            return;
          }
          customError = inputError(customIds);
          if (customError) {
            showStatus(customError, 'warn');
            /** @type {HTMLInputElement | null} */ (panel.querySelector('.flt-esd-custom-field input:invalid'))?.reportValidity();
            return;
          }
          const vrwm = $('fltCustomEsdVrwm').valueAsNumber;
          const cjPf = $('fltCustomEsdCj').valueAsNumber;
          const channels = $('fltCustomEsdCh').valueAsNumber;
          const bidir = ($('fltCustomEsdBidir') && $('fltCustomEsdBidir').value) === '1';
          const esdKv = $('fltCustomEsdKv').valueAsNumber;
          const pkg = String(($('fltCustomEsdPkg') && $('fltCustomEsdPkg').value) || 'DFN1006').trim() || 'DFN1006';
          fState.customEsdParts.push({ part, vrwm, cjPf, channels, bidir, esdKv, pkg });
          saveCustomEsdParts();
          if ($('fltCustomEsdPart')) $('fltCustomEsdPart').value = '';
          renderCustomEsdList();
          renderEsdView();
          showStatus('已添加自定义防护型号 ' + part + ' 并重新评分。', 'ok');
        });
      }

      if ($('fltLcChips')) {
        $('fltLcChips').addEventListener('click', (ev) => {
          const btn = closestControl(ev, '[data-kw-id]');
          if (!btn) return;
          const id = btn.dataset.kwId;
          const cur = btn.getAttribute('aria-pressed') === 'true';
          fState.chipOverrides[id] = !cur;
          rebuildLcKeywordPreview();
        });
      }

      if ($('btnFltCopyLc')) {
        $('btnFltCopyLc').addEventListener('click', async () => {
          const text = ($('fltLcInput') && $('fltLcInput').value.trim()) || '';
          if (!text) return;
          if (typeof copyTextToClipboard === 'function') {
            const ok = await copyTextToClipboard(text);
            showStatus(ok ? '已复制搜索关键词：' + text : '请手动复制输入框内的关键词。', ok ? 'ok' : 'warn');
          }
        });
      }

      if ($('fltAuxKeywords')) {
        $('fltAuxKeywords').addEventListener('click', async (ev) => {
          const btn = closestControl(ev, '[data-aux-kw]');
          if (!btn || !fState.lastEsdResult) return;
          const aux = fState.lastEsdResult.auxKeywords[Number(btn.dataset.auxKw)];
          if (!aux) return;
          if (typeof copyTextToClipboard === 'function') {
            const ok = await copyTextToClipboard(aux.keywords);
            showStatus(ok ? '已复制配套器件搜索词：' + aux.keywords : '请手动复制。', ok ? 'ok' : 'warn');
          }
        });
      }

      if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
        if (typeof offContext === 'function') offContext();
        if (typeof offSceneReady === 'function') offSceneReady();
        offContext = Bus.on('context', refreshDetectedPorts);
        offSceneReady = Bus.on('pcb-scene-ready', () => {
          if (fState.opened && fState.mode === 'esd') refreshDetectedPorts();
        });
      }

      if (typeof ResizeObserver !== 'undefined') {
        disconnectChartGridObserver();
        chartGridEl = document.querySelector('#fltViewFilter .flt-charts-grid');
        if (chartGridEl) {
          chartGridObserver = new ResizeObserver(() => {
            if (!fState.opened || fState.mode !== 'filter' || !fState.lastFilterResult) return;
            if (chartResizeRafId) cancelAnimationFrame(chartResizeRafId);
            chartResizeRafId = requestAnimationFrame(() => {
              chartResizeRafId = 0;
              if (!fState.opened || fState.mode !== 'filter' || !fState.lastFilterResult) return;
              renderBodeSvg(fState.lastFilterResult);
              renderStepSvg(fState.lastFilterResult);
            });
          });
          if (fState.opened) {
            chartGridObserver.observe(chartGridEl);
          }
        }
      }

      if (!pagehideBound && typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
        window.addEventListener('pagehide', dispose);
        pagehideBound = true;
      }
    }

    return {
      open,
      close,
      activate,
      deactivate,
      dispose,
      bind,
      redraw,
      setMode,
      applyFilterPreset,
      applyPortPreset,
      getCustomPresets: () => fState.customFilterPresets.slice(),
      openCustomModal,
      closeCustomModal,
      deleteCustomPreset: handleDeleteCustomPreset,
      isOpen: () => fState.opened,
    };
  })();
