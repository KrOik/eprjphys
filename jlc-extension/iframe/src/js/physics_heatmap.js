  // ===== KPI Rendering (Relative % IR-drop grading, fixed null coercion) =====
  function computeDropPct(summary) {
    if (!summary) return null;
    if (summary.voltage_drop_pct != null && Number.isFinite(Number(summary.voltage_drop_pct))) {
      return Number(summary.voltage_drop_pct);
    }
    const dropMv = summary.max_drop_mv;
    const vNom = summary.voltage_v || summary.nominal_voltage_v || parseFloat($('inputVoltage').value);
    if (dropMv != null && Number.isFinite(Number(dropMv)) && Number.isFinite(Number(vNom)) && Number(vNom) > 0) {
      return (Number(dropMv) / (Number(vNom) * 1000.0)) * 100.0;
    }
    return null;
  }

  function buildActiveProvenance(scopeOverride) {
    const ctx = AppStore.get();
    const prov = ctx.provenance && typeof ctx.provenance === 'object' ? Object.assign({}, ctx.provenance) : {};
    return {
      scope: scopeOverride || prov.scope || ctx.freshness.scope || 'net',
      net: prov.net || ctx.freshness.net || '',
      railCount: state.rails ? state.rails.length : 0,
      revision: prov.revision || {
        kind: ctx.revision.kind || 'working',
        sha: ctx.revision.sha,
        dirty: ctx.revision.dirty,
      },
      conditions: prov.conditions || ctx.conditions,
      source: prov.source || ctx.freshness.source,
      computed_at: prov.computed_at || ctx.freshness.computedAt,
      stale: ctx.freshness.stale,
    };
  }

  function mountMetricCard(elId, opts) {
    const el = $(elId);
    if (!el) return;
    el.outerHTML = EDS.MetricAtom(Object.assign({ id: elId, compact: true }, opts));
  }

  function renderKpis() {
    const hasAnalysis = Boolean(state.analysis);
    const s = (state.analysis && state.analysis.summary) || {};
    const prov = buildActiveProvenance('net');
    const boardProv = buildActiveProvenance('board');

    if (!hasAnalysis) {
      const waiting = '运行检查后生成';
      mountMetricCard('kpiCardDrop', { metricKey: 'max_drop_mv', label: '最大压降', unit: 'mV', value: null, subtext: '等待检查', missingReason: waiting });
      mountMetricCard('kpiCardJ', { metricKey: 'peak_j_a_per_mm2', label: '峰值电流密度', unit: 'A/mm²', value: null, subtext: '等待检查', missingReason: waiting });
      mountMetricCard('kpiCardTmax', { metricKey: 'peak_temp_c', label: '最高温度 Tmax', unit: '°C', value: null, subtext: '等待检查', missingReason: waiting });
      mountMetricCard('kpiCardDeltaT', { metricKey: 'peak_temp_rise_c', label: '最大温升 ΔT', unit: 'K', kind: 'delta', value: null, subtext: '等待检查', missingReason: waiting });
      for (const bid of ['tabCntVias', 'tabCntSplits', 'tabCntPatches']) {
        const b = $(bid);
        if (b) b.style.display = 'none';
      }
      return;
    }

    // 1. Max IR Drop
    const drop = s.max_drop_mv != null && Number.isFinite(Number(s.max_drop_mv)) ? Number(s.max_drop_mv) : null;
    const dropPct = computeDropPct(s);
    const dropSev = drop == null ? null : (
      dropPct != null
        ? (dropPct >= 5.0 ? 'fail' : dropPct >= 3.0 ? 'warn' : 'pass')
        : (drop > 150 ? 'fail' : drop > 90 ? 'warn' : 'pass')
    );
    const loopPart = s.loop_drop_mv != null && Number.isFinite(Number(s.loop_drop_mv))
      ? ' · 回路 ' + Number(s.loop_drop_mv).toFixed(1) + ' mV'
      : '';
    mountMetricCard('kpiCardDrop', {
      metricKey: 'max_drop_mv',
      label: '最大压降',
      unit: 'mV',
      digits: 1,
      value: drop,
      severity: dropSev,
      subtext: drop == null ? '无数据' : ((dropPct != null ? dropPct.toFixed(1) + '% · ' : '') + (dropSev === 'fail' ? '压降过大' : dropSev === 'warn' ? '略偏大' : '正常') + loopPart),
      provenance: prov,
    });

    // 2. Peak Current Density
    const j = s.peak_j_a_per_mm2 != null && Number.isFinite(Number(s.peak_j_a_per_mm2)) ? Number(s.peak_j_a_per_mm2) : null;
    const jSev = j == null ? null : (j >= 60 ? 'fail' : j >= 30 ? 'warn' : 'pass');
    mountMetricCard('kpiCardJ', {
      metricKey: 'peak_j_a_per_mm2',
      label: '峰值电流密度',
      unit: 'A/mm²',
      digits: 1,
      value: j,
      severity: jSev,
      subtext: j == null ? '无数据' : (jSev === 'fail' ? '铜皮瓶颈' : jSev === 'warn' ? '局部偏高' : '载流充足'),
      provenance: prov,
    });

    // 3 & 4. Tmax (°C) and ΔT (K) strictly separated per EDS section 5
    const t = s.peak_temp_c != null && Number.isFinite(Number(s.peak_temp_c)) ? Number(s.peak_temp_c) : null;
    const amb = s.ambient_temp_c != null && Number.isFinite(Number(s.ambient_temp_c)) ? Number(s.ambient_temp_c) : 25.0;
    const rise = s.peak_temp_rise_c != null && Number.isFinite(Number(s.peak_temp_rise_c))
      ? Number(s.peak_temp_rise_c)
      : (t != null ? t - amb : null);
    const coupledRequested = Boolean(s.coupled != null ? s.coupled : ($('chkCoupled') && $('chkCoupled').checked));
    const hm0 = getActiveHeatmap();
    const nullReason = (hm0 && hm0.temp_c_null_reason) || (coupledRequested ? '温度场未生成' : '未勾选「同时评估温升」');
    const runaway = Boolean(s.thermal_runaway_risk);
    const tSev = t == null ? null : ((runaway || t >= 85) ? 'fail' : (t >= 60 ? 'warn' : 'pass'));
    const dtSev = rise == null ? null : ((runaway || rise >= 45) ? 'fail' : (rise >= 25 ? 'warn' : 'pass'));

    mountMetricCard('kpiCardTmax', {
      metricKey: 'peak_temp_c',
      label: '最高温度 Tmax',
      unit: '°C',
      digits: 1,
      value: t,
      displayValue: t == null ? (coupledRequested ? '未生成' : '未开启') : undefined,
      severity: tSev,
      subtext: t == null ? nullReason : (runaway ? '热失控风险' : tSev === 'fail' ? '≥85 °C 过高' : tSev === 'warn' ? '温度偏高' : '温度正常'),
      missingReason: nullReason,
      provenance: prov,
    });

    mountMetricCard('kpiCardDeltaT', {
      metricKey: 'peak_temp_rise_c',
      label: '最大温升 ΔT',
      unit: 'K',
      kind: 'delta',
      digits: 1,
      value: rise,
      displayValue: rise == null ? (coupledRequested ? '未生成' : '未开启') : undefined,
      severity: dtSev,
      subtext: rise == null ? nullReason : ('环境 ' + amb.toFixed(0) + ' °C'),
      missingReason: nullReason,
      provenance: prov,
    });

    // Update issue sub-nav count badges (overloaded vias, return-path splits, native patches)
    const vias = s.overloaded_vias_count != null ? Number(s.overloaded_vias_count) : 0;
    const splits = s.split_crossings_count != null ? Number(s.split_crossings_count) : 0;
    const allPatches = (state.analysis && state.analysis.patches) || [];
    const nativePatches = allPatches.filter((p) => p.native_supported).length;
    const setTabBadge = (id, count, cls) => {
      const b = $(id);
      if (!b) return;
      b.style.display = 'inline-flex';
      b.textContent = String(count);
      b.className = 'tab-count ' + cls;
    };
    setTabBadge('tabCntVias', vias, vias > 0 ? 'err' : 'ok');
    setTabBadge('tabCntSplits', splits, splits > 0 ? 'warn' : 'ok');
    setTabBadge('tabCntPatches', nativePatches, nativePatches > 0 ? '' : 'ok');
  }

  function renderLayerTabs() {
    const wrap = $('layerTabs');
    wrap.innerHTML = '';
    const heatmaps = (state.analysis && state.analysis.heatmaps) || [];
    if (heatmaps.length === 0) {
      wrap.innerHTML = '<span class="tab-placeholder">开始检查后显示铜层</span>';
      return;
    }
    for (const hm of heatmaps) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'tab' + (hm.layer === state.activeLayer ? ' active' : '');
      btn.textContent = formatLayerDisplay(hm.layer, hm.layer_display);
      btn.title = '切换到铜层: ' + hm.layer;
      btn.addEventListener('click', () => {
        state.activeLayer = hm.layer;
        renderLayerTabs();
        renderHeatmap();
      });
      wrap.appendChild(btn);
    }
  }

  function syncModeTabs() {
    for (const b of $('modeTabs').querySelectorAll('.tab')) {
      b.classList.toggle('active', b.getAttribute('data-mode') === state.activeMode);
    }
  }

  let cachedHeatStops = null;
  function colorRamp(norm) {
    if (!cachedHeatStops) cachedHeatStops = getHeatRampStops();
    const stops = cachedHeatStops;
    // Map normalized field across 0.14..1.0 of the EDS inferno ramp so zero-drop copper
    // remains visibly silhouetted in deep indigo/violet against the dark PCB background.
    const t = 0.14 + Math.max(0, Math.min(1, norm)) * 0.86;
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

  function getActiveHeatmap() {
    if (!state.analysis || !Array.isArray(state.analysis.heatmaps)) return null;
    return state.analysis.heatmaps.find((h) => h.layer === state.activeLayer) || state.analysis.heatmaps[0] || null;
  }

  function drawCadGrid(ctx, cw, ch, gridColor) {
    const step = 24;
    ctx.strokeStyle = gridColor;
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let x = step; x < cw; x += step) {
      ctx.moveTo(x + 0.5, 0);
      ctx.lineTo(x + 0.5, ch);
    }
    for (let y = step; y < ch; y += step) {
      ctx.moveTo(0, y + 0.5);
      ctx.lineTo(cw, y + 0.5);
    }
    ctx.stroke();
  }

  function renderHeatmap() {
    const canvas = $('heatmapCanvas');
    if (!canvas || !canvas.parentElement) return;
    const rect = canvas.parentElement.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return;

    const dpr = window.devicePixelRatio || 1;
    const cw = Math.max(200, Math.floor(rect.width));
    const ch = Math.max(160, Math.floor(rect.height));
    canvas.width = Math.floor(cw * dpr);
    canvas.height = Math.floor(ch * dpr);
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const theme = getCanvasThemeTokens();
    ctx.fillStyle = theme.bg;
    ctx.fillRect(0, 0, cw, ch);
    drawCadGrid(ctx, cw, ch, theme.grid);

    const hm = getActiveHeatmap();
    if (!hm || !hm.nx || !hm.ny) {
      state.plotRect = null;
      $('legendMin').textContent = '0';
      $('legendMax').textContent = '0';
      ctx.fillStyle = theme.text;
      ctx.font = '12px "Microsoft YaHei", "Segoe UI", sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText('点击「开始检查」后，此处将展示各铜层的压降与电流分布图', cw / 2, ch / 2);
      return;
    }

    const fieldArr = hm[state.activeMode];
    if (!Array.isArray(fieldArr)) {
      state.plotRect = null;
      ctx.fillStyle = theme.text;
      ctx.font = '12px "Microsoft YaHei", "Segoe UI", sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      const msg = state.activeMode === 'temp_c'
        ? (hm.temp_c_null_reason || '未开启温升评估：请在上方「高级选项」中勾选「同时评估温升」后重新检查')
        : '当前铜层无此分布数据';
      ctx.fillText(msg, cw / 2, ch / 2);
      $('legendMin').textContent = '--';
      $('legendMax').textContent = '--';
      return;
    }

    let vmin = Infinity;
    let vmax = -Infinity;
    for (let i = 0; i < fieldArr.length; i++) {
      const v = fieldArr[i];
      if (v !== null && v !== undefined && Number.isFinite(v)) {
        if (v < vmin) vmin = v;
        if (v > vmax) vmax = v;
      }
    }
    if (!Number.isFinite(vmin)) {
      vmin = 0;
      vmax = 1;
    }
    const span = Math.max(1e-9, vmax - vmin);
    const unit = state.activeMode === 'drop_mv' ? 'mV' : state.activeMode === 'j_a_mm2' ? 'A/mm²' : '°C';
    $('legendMin').textContent = vmin.toFixed(1) + ' ' + unit;
    $('legendMax').textContent = vmax.toFixed(1) + ' ' + unit;

    // Use accurate extent_mm (falling back to nx*dx_mm) so downsampled heatmaps never drift
    const rasterWidthMm = hm.nx * hm.dx_mm;
    const rasterHeightMm = hm.ny * hm.dy_mm;
    const hasExtent = Array.isArray(hm.extent_mm) && hm.extent_mm.length === 2
      && Number.isFinite(Number(hm.extent_mm[0])) && Number.isFinite(Number(hm.extent_mm[1]))
      && Number(hm.extent_mm[0]) > 0 && Number(hm.extent_mm[1]) > 0;
    const widthMm = hasExtent ? Number(hm.extent_mm[0]) : rasterWidthMm;
    const heightMm = hasExtent ? Number(hm.extent_mm[1]) : rasterHeightMm;

    const pad = 16;
    const scale = Math.min((cw - pad * 2) / Math.max(1e-6, widthMm), (ch - pad * 2) / Math.max(1e-6, heightMm));
    const plotW = widthMm * scale;
    const plotH = heightMm * scale;
    const plotX = (cw - plotW) / 2;
    const plotY = (ch - plotH) / 2;

    const originX = Array.isArray(hm.origin_mm) ? Number(hm.origin_mm[0]) : 0;
    const originY = Array.isArray(hm.origin_mm) ? Number(hm.origin_mm[1]) : 0;
    state.plotRect = {
      x: plotX,
      y: plotY,
      w: plotW,
      h: plotH,
      originX,
      originY,
      widthMm,
      heightMm,
      hm,
      unit,
    };

    // Draw raster cells with Y-up convention, clipped to exact true extent_mm
    const off = document.createElement('canvas');
    off.width = hm.nx;
    off.height = hm.ny;
    const octx = off.getContext('2d');
    const img = octx.createImageData(hm.nx, hm.ny);
    const px = img.data;
    const [eR, eG, eB] = theme.emptyCellRgb;
    for (let r = 0; r < hm.ny; r++) {
      const canvasRow = hm.ny - 1 - r;
      for (let c = 0; c < hm.nx; c++) {
        const val = fieldArr[r * hm.nx + c];
        const di = (canvasRow * hm.nx + c) * 4;
        if (val === null || val === undefined || !Number.isFinite(val)) {
          px[di] = eR;
          px[di + 1] = eG;
          px[di + 2] = eB;
          px[di + 3] = 255;
        } else {
          const [R, G, B] = colorRamp((val - vmin) / span);
          px[di] = R;
          px[di + 1] = G;
          px[di + 2] = B;
          px[di + 3] = 255;
        }
      }
    }
    octx.putImageData(img, 0, 0);

    const drawW = rasterWidthMm * scale;
    const drawH = rasterHeightMm * scale;
    // Bottom-left of raster aligns with bottom-left of true board (plotX, plotY + plotH)
    const drawX = plotX;
    const drawY = plotY + plotH - drawH;

    ctx.save();
    ctx.beginPath();
    ctx.rect(plotX, plotY, plotW, plotH);
    ctx.clip();
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(off, drawX, drawY, drawW, drawH);
    ctx.restore();

    // Crisp CAD board outline
    ctx.strokeStyle = theme.frame;
    ctx.lineWidth = 1;
    ctx.strokeRect(Math.round(plotX) - 0.5, Math.round(plotY) - 0.5, Math.round(plotW) + 1, Math.round(plotH) + 1);

    function mmToCanvas(xMm, yMm) {
      const u = (xMm - originX) / Math.max(1e-6, widthMm);
      const v = (yMm - originY) / Math.max(1e-6, heightMm);
      return [plotX + u * plotW, plotY + (1 - v) * plotH];
    }

    // Overlay hotspots on active layer
    const hotspots = (state.analysis && state.analysis.hotspots) || [];
    for (const hs of hotspots) {
      if (hs.layer && hs.layer !== hm.layer) continue;
      if (!Number.isFinite(Number(hs.x_mm)) || !Number.isFinite(Number(hs.y_mm))) continue;
      const [cx, cy] = mmToCanvas(Number(hs.x_mm), Number(hs.y_mm));
      ctx.beginPath();
      ctx.arc(cx, cy, 7.5, 0, Math.PI * 2);
      ctx.fillStyle = theme.verdictFail;
      ctx.fill();
      ctx.lineWidth = 1.5;
      ctx.strokeStyle = theme.accentOn;
      ctx.stroke();
      ctx.fillStyle = theme.accentOn;
      ctx.font = 'bold 11px Consolas, monospace';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(String(hs.rank || ''), cx, cy + 0.5);
    }

    // Overlay return-path split crossings on active layer
    const splits = (state.analysis && state.analysis.return_path_violations) || [];
    for (const sp of splits) {
      if (sp.layer && sp.layer !== hm.layer) continue;
      if (!Number.isFinite(Number(sp.x_mm)) || !Number.isFinite(Number(sp.y_mm))) continue;
      const [cx, cy] = mmToCanvas(Number(sp.x_mm), Number(sp.y_mm));
      ctx.beginPath();
      ctx.moveTo(cx, cy - 5.5);
      ctx.lineTo(cx + 5.5, cy);
      ctx.lineTo(cx, cy + 5.5);
      ctx.lineTo(cx - 5.5, cy);
      ctx.closePath();
      ctx.fillStyle = theme.accent;
      ctx.fill();
      ctx.lineWidth = 1.25;
      ctx.strokeStyle = theme.accentOn;
      ctx.stroke();
    }

    // Overlay candidate / applied stitch vias on the heatmap canvas
    state.canvasPatchHitboxes = [];
    const patchesOverlay = (state.analysis && state.analysis.patches) || [];
    if (state.showPatchOverlay && patchesOverlay.length > 0) {
      for (let i = 0; i < patchesOverlay.length; i += 1) {
        const p = patchesOverlay[i];
        const xMm = p.x_mm != null && Number.isFinite(Number(p.x_mm))
          ? Number(p.x_mm)
          : (p.x_mil != null && Number.isFinite(Number(p.x_mil)) ? Number(p.x_mil) / MIL_PER_MM : NaN);
        const yMm = p.y_mm != null && Number.isFinite(Number(p.y_mm))
          ? Number(p.y_mm)
          : (p.y_mil != null && Number.isFinite(Number(p.y_mil)) ? Number(p.y_mil) / MIL_PER_MM : NaN);
        if (!Number.isFinite(xMm) || !Number.isFinite(yMm)) continue;
        const [vx, vy] = mmToCanvas(xMm, yMm);
        const applied = state.appliedPatchIds.has(p.patch_id);
        const checked = isPatchSelectable(p) && state.selectedPatchIds.has(p.patch_id) && !applied;
        const isHovered = state.hoveredPatchId != null && state.hoveredPatchId === p.patch_id;
        const isFocused = state.activeTarget && state.activeTarget.id === ('patch_' + (p.patch_id || i));

        state.canvasPatchHitboxes.push({
          idx: i,
          patch: p,
          cx: vx,
          cy: vy,
          radius: 12,
          xMm,
          yMm,
          applied,
          checked,
        });

        ctx.save();
        if (checked || isHovered || isFocused) {
          ctx.beginPath();
          ctx.arc(vx, vy, isHovered || isFocused ? 13.5 : 10.5, 0, Math.PI * 2);
          ctx.fillStyle = applied
            ? 'rgba(82, 196, 26, 0.25)'
            : (isHovered || isFocused ? 'rgba(0, 229, 255, 0.30)' : 'rgba(24, 144, 255, 0.22)');
          ctx.fill();
        }
        // Dashed or solid outer ring
        ctx.beginPath();
        ctx.setLineDash(applied ? [] : [3.5, 2.5]);
        ctx.arc(vx, vy, 8.2, 0, Math.PI * 2);
        ctx.lineWidth = isHovered || isFocused ? 2.4 : (checked ? 2.0 : 1.5);
        ctx.strokeStyle = applied
          ? theme.verdictPass
          : (checked ? theme.accent : (p.native_supported ? theme.text : theme.verdictWarn));
        ctx.stroke();
        ctx.setLineDash([]);

        // Inner drill circle
        ctx.beginPath();
        ctx.arc(vx, vy, 3.0, 0, Math.PI * 2);
        ctx.fillStyle = applied ? theme.verdictPass : (checked ? theme.verdictWarn : theme.bg);
        ctx.fill();
        ctx.lineWidth = 1.1;
        ctx.strokeStyle = theme.accentOn;
        ctx.stroke();

        // Compact index badge (P1, P2, ...)
        const tag = (applied ? '✓P' : 'P') + (i + 1);
        ctx.font = 'bold 11px Consolas, monospace';
        const tw = ctx.measureText(tag).width + 6;
        const bx = vx + 8;
        const by = vy - 14;
        ctx.fillStyle = applied
          ? 'rgba(30, 82, 18, 0.90)'
          : (checked ? 'rgba(9, 109, 217, 0.92)' : 'rgba(38, 42, 48, 0.85)');
        ctx.fillRect(bx, by, tw, 14);
        ctx.strokeStyle = checked ? theme.accent : 'rgba(255, 255, 255, 0.45)';
        ctx.lineWidth = 0.8;
        ctx.strokeRect(bx, by, tw, 14);
        ctx.fillStyle = theme.accentOn;
        ctx.textAlign = 'left';
        ctx.textBaseline = 'middle';
        ctx.fillText(tag, bx + 3, by + 7.5);
        ctx.restore();
      }
    }

    // High-contrast active target crosshair so identical-net hotspots remain visually distinct
    const tgt = state.activeTarget;
    const tgtMatchesLayer = !tgt || !tgt.layer || tgt.layer === hm.layer || String(tgt.layer).includes('->');
    if (tgt && tgt.xMm != null && tgt.yMm != null && tgtMatchesLayer) {
      const [tx, ty] = mmToCanvas(tgt.xMm, tgt.yMm);
      ctx.save();
      ctx.beginPath();
      ctx.arc(tx, ty, 12, 0, Math.PI * 2);
      ctx.lineWidth = 4;
      ctx.strokeStyle = 'rgba(0, 0, 0, 0.72)';
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(tx, ty, 12, 0, Math.PI * 2);
      ctx.lineWidth = 2;
      ctx.strokeStyle = theme.accent;
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(tx - 18, ty); ctx.lineTo(tx - 8, ty);
      ctx.moveTo(tx + 8, ty); ctx.lineTo(tx + 18, ty);
      ctx.moveTo(tx, ty - 18); ctx.lineTo(tx, ty - 8);
      ctx.moveTo(tx, ty + 8); ctx.lineTo(tx, ty + 18);
      ctx.lineWidth = 3;
      ctx.strokeStyle = 'rgba(0, 0, 0, 0.72)';
      ctx.stroke();
      ctx.lineWidth = 1.6;
      ctx.strokeStyle = theme.accentOn;
      ctx.stroke();
      ctx.restore();
    }
  }

  function canvasEventToCoords(ev) {
    if (!state.plotRect) return null;
    const canvas = $('heatmapCanvas');
    const rect = canvas.getBoundingClientRect();
    const px = ev.clientX - rect.left;
    const py = ev.clientY - rect.top;
    const pr = state.plotRect;
    if (px < pr.x || px > pr.x + pr.w || py < pr.y || py > pr.y + pr.h) return null;
    const u = (px - pr.x) / pr.w;
    const v = 1 - (py - pr.y) / pr.h; // Y-up
    const xMm = pr.originX + u * pr.widthMm;
    const yMm = pr.originY + v * pr.heightMm;
    const dx = Number(pr.hm.dx_mm) || (pr.widthMm / Math.max(1, pr.hm.nx));
    const dy = Number(pr.hm.dy_mm) || (pr.heightMm / Math.max(1, pr.hm.ny));
    const c = Math.max(0, Math.min(pr.hm.nx - 1, Math.floor((xMm - pr.originX) / dx)));
    const r = Math.max(0, Math.min(pr.hm.ny - 1, Math.floor((yMm - pr.originY) / dy)));
    const arr = pr.hm[state.activeMode];
    const val = Array.isArray(arr) ? arr[r * pr.hm.nx + c] : null;
    return {
      px,
      py,
      xMm,
      yMm,
      xMil: xMm * MIL_PER_MM,
      yMil: yMm * MIL_PER_MM,
      val,
      unit: pr.unit,
    };
  }

  function hitTestCanvasPatch(px, py) {
    const boxes = state.canvasPatchHitboxes || [];
    let best = null;
    let bestDist = Infinity;
    for (const hb of boxes) {
      const d = Math.hypot(px - hb.cx, py - hb.cy);
      if (d <= hb.radius && d < bestDist) {
        best = hb;
        bestDist = d;
      }
    }
    return best;
  }

  function hideCanvasTooltip() {
    const tip = $('canvasTooltip');
    if (tip) tip.classList.remove('show');
  }

  function showCanvasPatchTooltip(hb, px, py) {
    const tip = $('canvasTooltip');
    const wrap = $('heatmapCanvas') && $('heatmapCanvas').parentElement;
    if (!tip || !wrap || !hb) return;
    const p = hb.patch;
    const kindLabel = p.kind_label || translatePatchKind(p.kind);
    const statusLabel = hb.applied ? '已应用' : (hb.checked ? '已勾选' : (isPatchSelectable(p) ? '未勾选' : '仅手动参考'));
    const benefit = p.explanation || p.description || (
      state.whatIfResult && state.whatIfResult.delta && state.whatIfResult.delta.max_drop_mv != null
        ? '虚拟试算预计总压降变化 ' + Number(state.whatIfResult.delta.max_drop_mv).toFixed(1) + ' mV'
        : '点击可直接定位并在右侧补孔列表高亮'
    );
    const spec = p.hole_mil && p.diameter_mil
      ? ' · 孔/盘 ' + fmtNum(p.hole_mil, 1) + '/' + fmtNum(p.diameter_mil, 1) + ' mil'
      : '';
    tip.innerHTML =
      '<div class="canvas-tooltip-title">P' + (hb.idx + 1) + ' · ' + escapeHtml(kindLabel) + ' [' + escapeHtml(statusLabel) + ']</div>' +
      '<div class="canvas-tooltip-meta">' + escapeHtml(p.net || '') + ' @ (' + hb.xMm.toFixed(2) + ', ' + hb.yMm.toFixed(2) + ') mm' + escapeHtml(spec) + '</div>' +
      '<div style="margin-top:3px;">' + escapeHtml(benefit) + '</div>';
    tip.classList.add('show');
    const wrapRect = wrap.getBoundingClientRect();
    const tipW = tip.offsetWidth || 220;
    const tipH = tip.offsetHeight || 68;
    let left = px + 14;
    let top = py - tipH - 10;
    if (left + tipW > wrapRect.width - 8) left = Math.max(8, px - tipW - 14);
    if (top < 8) top = Math.min(wrapRect.height - tipH - 8, py + 14);
    tip.style.left = Math.round(left) + 'px';
    tip.style.top = Math.round(top) + 'px';
  }

