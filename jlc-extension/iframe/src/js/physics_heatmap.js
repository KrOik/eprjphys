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
      const waiting = '同步并检查后生成';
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

    // 2. Peak Current Density (respects user Design Rules thresholds)
    const rules = typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : null;
    const jWarnLim = rules && Number.isFinite(Number(rules.jWarnAMm2)) ? Number(rules.jWarnAMm2) : 65;
    const jErrLim = rules && Number.isFinite(Number(rules.jErrorAMm2)) ? Number(rules.jErrorAMm2) : 120;
    const j = s.peak_j_a_per_mm2 != null && Number.isFinite(Number(s.peak_j_a_per_mm2)) ? Number(s.peak_j_a_per_mm2) : null;
    const jSev = j == null ? null : (j >= jErrLim ? 'fail' : j >= jWarnLim ? 'warn' : 'pass');
    mountMetricCard('kpiCardJ', {
      metricKey: 'peak_j_a_per_mm2',
      label: '峰值电流密度',
      unit: 'A/mm²',
      digits: 1,
      value: j,
      severity: jSev,
      subtext: j == null ? '无数据' : (jSev === 'fail' ? ('铜皮瓶颈（≥' + jErrLim.toFixed(0) + '）') : jSev === 'warn' ? ('局部偏高（限 ' + jWarnLim.toFixed(0) + '）') : ('载流充足（限 ' + jWarnLim.toFixed(0) + '）')),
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
    const totalPatches = (state.analysis.patches || []).length;
    setTabBadge('tabCntPatches', totalPatches, totalPatches > 0 ? '' : 'ok');
  }

  function renderLayerTabs() {
    const wrap = $('layerTabs');
    if (!wrap) return;
    wrap.innerHTML = '';
    const heatmaps = (state.analysis && state.analysis.heatmaps) || [];
    const sceneLayers = (state.pcbScene && Array.isArray(state.pcbScene.layers)) ? state.pcbScene.layers : [];
    if (heatmaps.length === 0 && sceneLayers.length === 0) {
      wrap.innerHTML = '<span class="tab-placeholder">开始检查后显示铜层</span>';
      return;
    }
    const displays = new Map(heatmaps.map((hm) => [hm.layer, hm.layer_display]));
    const layers = sceneLayers.length ? sceneLayers.map((ly) => ly.name) : Array.from(displays.keys());
    const items = layers.map((layer) => ({ layer, display: displays.get(layer) || '' }));
    if (!layers.includes(state.activeLayer)) {
      state.activeLayer = items[0].layer;
    }
    const engine = getPcbCanvasEngine();
    for (const item of items) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'tab' + (item.layer === state.activeLayer ? ' active' : '');
      const sw = document.createElement('span');
      sw.className = 'layer-swatch';
      if (engine && typeof engine.getLayerSwatchColor === 'function') {
        sw.style.backgroundColor = engine.getLayerSwatchColor(item.layer);
      }
      btn.appendChild(sw);
      btn.appendChild(document.createTextNode(formatLayerDisplay(item.layer, item.display)));
      btn.title = '切换到铜层: ' + item.layer;
      btn.addEventListener('click', () => {
        state.activeLayer = item.layer;
        if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
          EpTelemetry.recordCanvasInteraction('heatmap', 'layer');
        }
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
    const heatmaps = state.analysis.heatmaps;
    return (state.activeLayer ? heatmaps.find((h) => h.layer === state.activeLayer) : heatmaps[0]) || null;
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

  let pcbEngineInstance = null;
  let pcbEngineBoundCanvas = null;
  let heatmapTelemetryBoundCanvas = null;
  let pcbSceneInFlightToken = null;

  function bindHeatmapTelemetryOnce(canvas) {
    if (!canvas || heatmapTelemetryBoundCanvas === canvas || typeof canvas.addEventListener !== 'function') return;
    heatmapTelemetryBoundCanvas = canvas;
    canvas.addEventListener('click', () => {
      if (pcbEngineInstance && typeof pcbEngineInstance.wasRecentDrag === 'function' && pcbEngineInstance.wasRecentDrag()) {
        return;
      }
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
        EpTelemetry.recordCanvasInteraction('heatmap', 'click');
      }
    });
    canvas.addEventListener('wheel', () => {
      if (!state.pcbScene && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
        EpTelemetry.recordCanvasInteraction('heatmap', 'zoom');
      }
    }, { passive: true });
  }

  function getPcbCanvasEngine() {
    if (typeof PcbCanvasEngine === 'undefined' || !PcbCanvasEngine) return null;
    if (!pcbEngineInstance) {
      pcbEngineInstance = PcbCanvasEngine.create();
    }
    const canvas = $('heatmapCanvas');
    if (canvas) {
      bindHeatmapTelemetryOnce(canvas);
    }
    if (canvas && pcbEngineBoundCanvas !== canvas) {
      pcbEngineBoundCanvas = canvas;
      pcbEngineInstance.bindInteractions(canvas, {
        onCameraChange: () => {
          scheduleHeatmapRender();
        },
      });
    }
    return pcbEngineInstance;
  }

  async function syncEdaLayerColors() {
    if (!hasEda() || !eda.pcb_Layer) return null;
    const byName = {};
    const byId = {};
    try {
      let layers = null;
      if (typeof eda.pcb_Layer.getAllLayers === 'function') {
        layers = await eda.pcb_Layer.getAllLayers();
      }
      if (Array.isArray(layers)) {
        for (let i = 0; i < layers.length; i += 1) {
          const ly = layers[i];
          if (!ly || typeof ly !== 'object') continue;
          const lid = ly.id != null ? ly.id : ly.layerId;
          const name = String(ly.name || ly.layerName || ly.customName || '').trim();
          let col = ly.color || ly.layerColor || ly.rgba || '';
          if (!col && lid != null && typeof eda.pcb_Layer.getLayerColor === 'function') {
            try {
              col = await eda.pcb_Layer.getLayerColor(lid);
            } catch (_e) { /* ignore */ }
          }
          if (typeof col === 'string' && col.trim()) {
            const c = col.trim();
            if (name) byName[name.toLowerCase()] = c;
            if (lid != null) byId[String(lid)] = c;
          }
        }
      }
    } catch (_err) {
      // Host API optional; falls back to .epcb2 color or JLC EDA defaults
    }
    const result = { byName, byId };
    state.edaLayerColors = result;
    const engine = getPcbCanvasEngine();
    if (engine && typeof engine.setLayerColors === 'function') {
      engine.setLayerColors(result);
    }
    return result;
  }

  function boardSceneKey(token) {
    return token ? token + ':' + (state.geometryHash || '') : null;
  }

  async function ensureBoardScene(boardToken, opts) {
    const token = boardToken || state.boardToken;
    if (!token) return null;
    const o = opts || {};
    const key = boardSceneKey(token);
    if (!o.force && state.pcbScene && state.pcbSceneToken === key) {
      return state.pcbScene;
    }
    if (pcbSceneInFlightToken === key) return null;
    pcbSceneInFlightToken = key;
    try {
      const res = await bridgeRequest(
        '/api/v1/board/scene?board_token=' + encodeURIComponent(token),
        'GET',
        null,
        { timeoutMs: 15000 },
      );
      if (boardSceneKey(state.boardToken) !== key) return null;
      if (res && res.ok && res.scene && typeof res.scene === 'object') {
        state.pcbScene = res.scene;
        state.pcbSceneToken = key;
        const engine = getPcbCanvasEngine();
        if (engine) {
          engine.setScene(res.scene, { fit: true });
        }
        await syncEdaLayerColors();
        renderLayerTabs();
        scheduleHeatmapRender();
        return res.scene;
      }
    } catch (_err) {
      // Graceful fallback to heatmap-only rendering when scene endpoint is unavailable
    } finally {
      if (pcbSceneInFlightToken === key) {
        pcbSceneInFlightToken = null;
      }
    }
    return null;
  }

  function fitPcbCanvasView() {
    const engine = getPcbCanvasEngine();
    const canvas = $('heatmapCanvas');
    if (!engine) return;
    const rect = canvas && canvas.parentElement ? canvas.parentElement.getBoundingClientRect() : null;
    engine.resetView(rect ? rect.width : undefined, rect ? rect.height : undefined);
    if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
      EpTelemetry.recordCanvasInteraction('heatmap', 'zoom');
    }
    scheduleHeatmapRender();
  }

  function focusPcbCanvasAt(xMm, yMm, spanMm) {
    const engine = getPcbCanvasEngine();
    if (!engine || !Number.isFinite(Number(xMm)) || !Number.isFinite(Number(yMm))) return;
    if (typeof engine.focusPoint === 'function') {
      engine.focusPoint(Number(xMm), Number(yMm), spanMm || 12.0);
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.recordCanvasInteraction === 'function') {
        EpTelemetry.recordCanvasInteraction('heatmap', 'zoom');
      }
      scheduleHeatmapRender();
    }
  }

  function setPcbOverlayVisible(visible) {
    state.showFieldOverlay = Boolean(visible);
    const engine = getPcbCanvasEngine();
    if (engine) engine.setOverlayVisible(state.showFieldOverlay);
    scheduleHeatmapRender();
  }

  function setPcbHighlightCategory(category, enabled) {
    const engine = getPcbCanvasEngine();
    if (engine) engine.setHighlightEnabled(category, Boolean(enabled));
    scheduleHeatmapRender();
  }

  function buildPcbHighlightsFromState(hm) {
    const modifiedPoints = [];
    const components = [];
    const compSeen = new Set();
    const copperNets = [];
    const netSeen = new Set();
    const copperSegments = [];
    const vias = [];
    const viaSeen = new Set();

    const addComp = (ref, label) => {
      const r = String(ref || '').trim();
      if (!r || compSeen.has(r)) return;
      compSeen.add(r);
      components.push({ ref: r, label: label || r });
    };
    const addNet = (net) => {
      const n = String(net || '').trim();
      if (!n || netSeen.has(n)) return;
      netSeen.add(n);
      copperNets.push(n);
    };
    const addVia = (xMm, yMm, net, severity, label) => {
      if (!Number.isFinite(xMm) || !Number.isFinite(yMm)) return;
      const key = xMm.toFixed(2) + ',' + yMm.toFixed(2);
      if (viaSeen.has(key)) return;
      viaSeen.add(key);
      vias.push({ xMm, yMm, net: net || '', severity: severity || 'info', label: label || '' });
    };

    const layerName = (hm && hm.layer) || state.activeLayer || '';

    // 1. Hotspots -> modifiedPoints
    const hotspots = (state.analysis && state.analysis.hotspots) || [];
    for (let i = 0; i < hotspots.length; i += 1) {
      const hs = hotspots[i];
      if (!Number.isFinite(Number(hs.x_mm)) || !Number.isFinite(Number(hs.y_mm))) continue;
      if (state.hidePassed) {
        const hsSev = hs.severity_level || (Number(hs.current_density_a_mm2 || 0) >= 120 ? 'error' : Number(hs.current_density_a_mm2 || 0) >= 65 ? 'warn' : 'ok');
        if (hsSev === 'ok') continue;
      }
      const hsKey = 'hs_' + (hs.rank || (i + 1)) + '_' + (hs.layer || '');
      modifiedPoints.push({
        kind: 'hotspot',
        idx: i,
        item: hs,
        hoverKey: hsKey,
        tag: String(hs.rank || (i + 1)),
        layer: hs.layer || layerName,
        xMm: Number(hs.x_mm),
        yMm: Number(hs.y_mm),
        net: hs.net || '',
        hovered: state.hoveredPatchId === hsKey,
        focused: Boolean(state.activeTarget && state.activeTarget.id === hsKey),
      });
    }

    // 2. Return-path split crossings -> modifiedPoints
    const splits = (state.analysis && state.analysis.return_path_violations) || [];
    for (let i = 0; i < splits.length; i += 1) {
      const sp = splits[i];
      if (!Number.isFinite(Number(sp.x_mm)) || !Number.isFinite(Number(sp.y_mm))) continue;
      if (state.hidePassed && normalizeSeverity(sp.severity_level, sp.severity) === 'ok') continue;
      const spKey = 'sp_' + i + '_' + (sp.net || '');
      modifiedPoints.push({
        kind: 'split',
        idx: i,
        item: sp,
        hoverKey: spKey,
        layer: sp.layer || layerName,
        xMm: Number(sp.x_mm),
        yMm: Number(sp.y_mm),
        net: sp.net || '',
        hovered: state.hoveredPatchId === spKey,
        focused: Boolean(state.activeTarget && state.activeTarget.id === spKey),
      });
    }

    // 3. Candidate / applied patches -> modifiedPoints (+ copperSegments for widen_trace)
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
        const applied = state.appliedPatchIds.has(p.patch_id);
        if (state.hidePassed && applied) continue;
        const checked = isPatchSelectable(p) && state.selectedPatchIds.has(p.patch_id) && !applied;
        const isHovered = state.hoveredPatchId != null && state.hoveredPatchId === p.patch_id;
        const isFocused = state.activeTarget && state.activeTarget.id === ('patch_' + (p.patch_id || i));

        let startMm = null;
        let endMm = null;
        let segmentsMm = null;
        if (Array.isArray(p.segments_mm) && p.segments_mm.length > 0) {
          segmentsMm = p.segments_mm
            .filter((seg) => Array.isArray(seg) && seg.length >= 2 && Array.isArray(seg[0]) && Array.isArray(seg[1]))
            .map((seg) => [[Number(seg[0][0]), Number(seg[0][1])], [Number(seg[1][0]), Number(seg[1][1])]]);
        } else if (Array.isArray(p.segments_mil) && p.segments_mil.length > 0) {
          segmentsMm = p.segments_mil
            .filter((seg) => Array.isArray(seg) && seg.length >= 2 && Array.isArray(seg[0]) && Array.isArray(seg[1]))
            .map((seg) => [
              [Number(seg[0][0]) / MIL_PER_MM, Number(seg[0][1]) / MIL_PER_MM],
              [Number(seg[1][0]) / MIL_PER_MM, Number(seg[1][1]) / MIL_PER_MM],
            ]);
        }
        if (Array.isArray(p.start_mm) && Array.isArray(p.end_mm)) {
          startMm = [Number(p.start_mm[0]), Number(p.start_mm[1])];
          endMm = [Number(p.end_mm[0]), Number(p.end_mm[1])];
        } else if (Array.isArray(p.start_mil) && Array.isArray(p.end_mil)) {
          startMm = [Number(p.start_mil[0]) / MIL_PER_MM, Number(p.start_mil[1]) / MIL_PER_MM];
          endMm = [Number(p.end_mil[0]) / MIL_PER_MM, Number(p.end_mil[1]) / MIL_PER_MM];
        }
        const targetWidthMm = p.target_width_mm != null
          ? Number(p.target_width_mm)
          : (p.target_width_mil != null ? Number(p.target_width_mil) / MIL_PER_MM : null);

        if (Number.isFinite(xMm) && Number.isFinite(yMm)) {
          modifiedPoints.push({
            kind: p.kind || 'patch',
            hoverKey: p.patch_id || ('patch_' + i),
            idx: i,
            patch: p,
            tag: (applied ? '✓P' : 'P') + (i + 1),
            layer: p.layer || '',
            xMm,
            yMm,
            startMm,
            endMm,
            segmentsMm,
            targetWidthMm,
            applied,
            checked,
            hovered: isHovered,
            focused: isFocused,
            nativeSupported: Boolean(p.native_supported),
          });
        }
        if (startMm && endMm && (checked || isHovered || isFocused)) {
          copperSegments.push({
            net: p.net || '',
            layer: p.layer || '',
            x1: startMm[0],
            y1: startMm[1],
            x2: endMm[0],
            y2: endMm[1],
            w: p.current_width_mm != null ? Number(p.current_width_mm) : 0.25,
            targetW: targetWidthMm,
          });
        }
      }
    }

    // 4. Overloaded vias -> vias
    const overloadedVias = (state.analysis && (state.analysis.overloaded_vias || state.analysis.vias)) || [];
    for (let i = 0; i < overloadedVias.length; i += 1) {
      const v = overloadedVias[i];
      const sev = normalizeSeverity(v.severity_level || v.status, v.severity);
      if (sev === 'ok' && !v.overloaded) continue;
      const vx = v.x_mm != null ? Number(v.x_mm) : (v.x_mil != null ? Number(v.x_mil) / MIL_PER_MM : NaN);
      const vy = v.y_mm != null ? Number(v.y_mm) : (v.y_mil != null ? Number(v.y_mil) / MIL_PER_MM : NaN);
      addVia(vx, vy, v.net, sev, v.via_id || '');
    }

    // 5. Active Inspector selection / activeTarget -> components, copperNets, vias
    const sel = (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.getSelection === 'function')
      ? AppStore.getSelection('physics')
      : null;
    const selItem = sel && sel.item ? sel.item : null;
    if (selItem) {
      if (selItem.refdes) addComp(selItem.refdes);
      if (selItem.component) addComp(selItem.component);
      if (selItem.worst_component_refdes) addComp(selItem.worst_component_refdes);
      if (Array.isArray(selItem.components)) {
        for (const c of selItem.components) addComp(c);
      }
      if (selItem.net) addNet(selItem.net);
      if (sel.kind === 'via' || selItem.via_id || selItem.category === 'via') {
        const vx = selItem.x_mm != null ? Number(selItem.x_mm) : NaN;
        const vy = selItem.y_mm != null ? Number(selItem.y_mm) : NaN;
        addVia(vx, vy, selItem.net, 'error', selItem.via_id || '');
      }
    }
    if (state.activeTarget) {
      if (state.activeTarget.refdes) addComp(state.activeTarget.refdes);
      if (state.activeTarget.net) addNet(state.activeTarget.net);
    }
    if (state.hoveredComponentRef) {
      addComp(state.hoveredComponentRef);
    }
    if (netSeen.size === 0 && state.analysis && state.analysis.summary && state.analysis.summary.net) {
      addNet(state.analysis.summary.net);
    }

    return { modifiedPoints, components, copperNets, copperSegments, vias };
  }

  function renderHeatmap() {
    const canvas = $('heatmapCanvas');
    if (!canvas || !canvas.parentElement) return;
    const rect = canvas.parentElement.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return;

    const sceneIsCurrent = state.pcbScene && state.pcbSceneToken === boardSceneKey(state.boardToken);
    if (state.boardToken && !sceneIsCurrent) {
      ensureBoardScene(state.boardToken);
    }

    const theme = getCanvasThemeTokens();
    const hm = getActiveHeatmap();
    const engine = getPcbCanvasEngine();

    // Primary path: realistic 2D vector PCB canvas with optional blended physics overlay
    if (engine && sceneIsCurrent) {
      const fieldArr = hm && Array.isArray(hm[state.activeMode]) ? hm[state.activeMode] : null;
      const unit = state.activeMode === 'drop_mv' ? 'mV' : state.activeMode === 'j_a_mm2' ? 'A/mm²' : '°C';
      if (hm && fieldArr) {
        let vmin = Infinity;
        let vmax = -Infinity;
        for (let i = 0; i < fieldArr.length; i += 1) {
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
        if ($('legendMin')) $('legendMin').textContent = vmin.toFixed(1) + ' ' + unit;
        if ($('legendMax')) $('legendMax').textContent = vmax.toFixed(1) + ' ' + unit;
        engine.setHeatmapOverlay({
          hm,
          net: state.analysis.summary && state.analysis.summary.net,
          mode: state.activeMode,
          fieldArr,
          vmin,
          vmax,
          unit,
          colorRamp,
          visible: state.showFieldOverlay !== false,
        });
      } else {
        engine.setHeatmapOverlay(null);
        if ($('legendMin')) $('legendMin').textContent = hm ? '--' : '0';
        if ($('legendMax')) $('legendMax').textContent = hm ? '--' : '0';
      }

      if (engine.getScene() !== state.pcbScene) {
        engine.setScene(state.pcbScene, { fit: true });
      }
      engine.setActiveLayer(state.activeLayer || (hm && hm.layer) || null);
      engine.setHighlights(buildPcbHighlightsFromState(hm));
      engine.setActiveTarget(state.activeTarget);
      engine.render(canvas, { theme });

      state.canvasPatchHitboxes = engine.getPatchHitboxes();
      const bbox = engine.getBoardBbox();
      const [bx0, by0] = engine.worldToScreen(bbox[0], bbox[3]);
      const [bx1, by1] = engine.worldToScreen(bbox[2], bbox[1]);
      state.plotRect = {
        engine,
        x: bx0,
        y: by0,
        w: Math.max(1, bx1 - bx0),
        h: Math.max(1, by1 - by0),
        originX: hm && Array.isArray(hm.origin_mm) ? Number(hm.origin_mm[0]) : bbox[0],
        originY: hm && Array.isArray(hm.origin_mm) ? Number(hm.origin_mm[1]) : bbox[1],
        widthMm: hm && Array.isArray(hm.extent_mm) && Number(hm.extent_mm[0]) > 0
          ? Number(hm.extent_mm[0])
          : (hm && hm.nx ? hm.nx * Number(hm.dx_mm || 0.5) : Math.max(1e-3, bbox[2] - bbox[0])),
        heightMm: hm && Array.isArray(hm.extent_mm) && Number(hm.extent_mm[1]) > 0
          ? Number(hm.extent_mm[1])
          : (hm && hm.ny ? hm.ny * Number(hm.dy_mm || 0.5) : Math.max(1e-3, bbox[3] - bbox[1])),
        hm,
        unit,
      };
      return;
    }

    // Fallback path: heatmap-only canvas when vector PCB scene is unavailable
    const dpr = window.devicePixelRatio || 1;
    const cw = Math.max(200, Math.floor(rect.width));
    const ch = Math.max(160, Math.floor(rect.height));
    canvas.width = Math.floor(cw * dpr);
    canvas.height = Math.floor(ch * dpr);
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    ctx.fillStyle = theme.bg;
    ctx.fillRect(0, 0, cw, ch);
    drawCadGrid(ctx, cw, ch, theme.grid);

    if (!hm || !hm.nx || !hm.ny) {
      state.plotRect = null;
      $('legendMin').textContent = '0';
      $('legendMax').textContent = '0';
      ctx.fillStyle = theme.text;
      ctx.font = '12px "Microsoft YaHei", "Segoe UI", sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText('点击「同步并检查」后，此处将展示 PCB 铜层与压降电流分布', cw / 2, ch / 2);
      if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.stampCanvasTile === 'function') {
        EpWatermark.stampCanvasTile(ctx, cw, ch);
      }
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
      if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.stampCanvasTile === 'function') {
        EpWatermark.stampCanvasTile(ctx, cw, ch);
      }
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
        if (state.hidePassed && applied) continue;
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

    if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.stampCanvasTile === 'function') {
      EpWatermark.stampCanvasTile(ctx, cw, ch);
    }
  }

  const renderHeatmapCanvas = renderHeatmap;

  function canvasEventToCoords(ev) {
    if (!state.plotRect) return null;
    const canvas = $('heatmapCanvas');
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    const px = ev.clientX - rect.left;
    const py = ev.clientY - rect.top;
    const pr = state.plotRect;

    if (pr.engine && state.pcbScene) {
      const [xMm, yMm] = pr.engine.screenToWorld(px, py);
      let val = null;
      if (pr.hm && pr.hm.nx && pr.hm.ny) {
        const dx = Number(pr.hm.dx_mm) || (pr.widthMm / Math.max(1, pr.hm.nx));
        const dy = Number(pr.hm.dy_mm) || (pr.heightMm / Math.max(1, pr.hm.ny));
        const c = Math.floor((xMm - pr.originX) / dx);
        const r = Math.floor((yMm - pr.originY) / dy);
        if (c >= 0 && c < pr.hm.nx && r >= 0 && r < pr.hm.ny) {
          const arr = pr.hm[state.activeMode];
          val = Array.isArray(arr) ? arr[r * pr.hm.nx + c] : null;
        }
      }
      return {
        px,
        py,
        xMm,
        yMm,
        xMil: xMm * MIL_PER_MM,
        yMil: yMm * MIL_PER_MM,
        val,
        unit: pr.unit || '',
        feature: pr.engine.hitTestFeature(px, py),
      };
    }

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
      const inCircle = d <= hb.radius;
      let inBadge = false;
      if (Array.isArray(hb.badgeRect) && hb.badgeRect.length === 4) {
        const [bx, by, bw, bh] = hb.badgeRect;
        inBadge = px >= bx - 2 && px <= bx + bw + 2 && py >= by - 2 && py <= by + bh + 2;
      }
      if ((inCircle || inBadge) && d < bestDist) {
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
    if (hb.kind === 'split' && hb.item) {
      const sp = hb.item;
      const kindLabel = sp.kind_label || translateSplitKind(sp.kind);
      const lenStr = sp.length_mm != null && Number.isFinite(Number(sp.length_mm))
        ? ' · 跨距 ' + Number(sp.length_mm).toFixed(2) + ' mm'
        : '';
      tip.innerHTML =
        '<div class="canvas-tooltip-title">地平面跨分割 · ' + escapeHtml(sp.net || '') + ' (' + escapeHtml(kindLabel) + ')</div>' +
        '<div class="canvas-tooltip-meta">(' + hb.xMm.toFixed(2) + ', ' + hb.yMm.toFixed(2) + ') mm' + escapeHtml(lenStr) + '</div>' +
        '<div style="margin-top:3px;">单击选中列表 · 双击在 EDA 中定位聚焦</div>';
    } else if (hb.kind === 'hotspot' && hb.item) {
      const hs = hb.item;
      tip.innerHTML =
        '<div class="canvas-tooltip-title">热点 #' + escapeHtml(hs.rank || (hb.idx + 1)) + ' · ' + escapeHtml(hs.layer || hb.layer || '') + '</div>' +
        '<div class="canvas-tooltip-meta">压降 ' + fmtNum(hs.drop_mv, 1) + ' mV · 电流密度 ' + fmtNum(hs.current_density_a_mm2, 1) + ' A/mm²</div>' +
        '<div style="margin-top:3px;">单击选中列表 · 双击在 EDA 中定位聚焦</div>';
    } else {
      const p = hb.patch;
      if (!p) return;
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
    }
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

