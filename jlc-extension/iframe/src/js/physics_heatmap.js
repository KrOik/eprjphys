  // ===== KPI Rendering (Relative % IR-drop grading, fixed null coercion) =====
  function computeDropPct(summary) {
    if (!summary) return null;
    if (summary.voltage_drop_pct != null && Number.isFinite(Number(summary.voltage_drop_pct))) {
      return Number(summary.voltage_drop_pct);
    }
    const dropMv = summary.max_drop_mv;
    const vNom = summary.voltage_v || summary.nominal_voltage_v || parseFloat($('inputVoltage')?.value);
    if (dropMv != null && Number.isFinite(Number(dropMv)) && Number.isFinite(Number(vNom)) && Number(vNom) > 0) {
      return (Number(dropMv) / (Number(vNom) * 1000.0)) * 100.0;
    }
    return null;
  }

  function summarizeViaIpcTempRise(analysis) {
    const list = (analysis && (analysis.overloaded_vias || analysis.vias)) || [];
    if (!Array.isArray(list) || list.length === 0) return null;
    let best = null;
    for (let i = 0; i < list.length; i += 1) {
      const v = list[i];
      if (!v || v.estimated_temp_rise_c == null || v.estimated_temp_rise_c === '') continue;
      const dt = Number(v.estimated_temp_rise_c);
      if (!Number.isFinite(dt)) continue;
      if (!best || dt > best.rise) {
        best = {
          id: String(v.via_id || ('V' + (i + 1))),
          rise: dt,
        };
      }
    }
    return best;
  }

  function getPhysicsParamsStaleReason() {
    if (typeof state === 'undefined' || !state || !state.analysis) return null;
    if (state.analysisRun || state.analysisProgress || state.boardDirty) return null;
    const s = state.analysis.summary || {};
    const provCond = (state.analysis.provenance && state.analysis.provenance.conditions) || {};
    const snap = state.analysis.__solvedInputs || null;
    const edited = Boolean(state.paramsEditedSinceSolve);
    const numOf = (val) => (val != null && val !== '' && Number.isFinite(Number(val)) ? Number(val) : null);

    const netSel = typeof $ === 'function' ? $('railSelect') : null;
    if (snap && snap.net && netSel && netSel.value && String(netSel.value) !== String(snap.net)) {
      return '参数已修改（未重新计算）';
    }

    const vEl = typeof $ === 'function' ? $('inputVoltage') : null;
    if (vEl && vEl.value !== undefined) {
      const rawV = String(vEl.value == null ? '' : vEl.value).trim();
      const solvedV = snap && snap.voltageV != null
        ? Number(snap.voltageV)
        : (numOf(provCond.voltage_v) ?? numOf(s.voltage_v) ?? numOf(s.nominal_voltage_v));
      if (solvedV != null) {
        if (rawV === '') {
          if (snap || edited) return '参数已修改（未重新计算）';
        } else {
          const curV = Number(rawV);
          if (!Number.isFinite(curV) || Math.abs(curV - solvedV) > 1e-4) {
            return '参数已修改（未重新计算）';
          }
        }
      }
    }

    const iEl = typeof $ === 'function' ? $('inputCurrent') : null;
    if (iEl && iEl.value !== undefined) {
      const rawI = String(iEl.value == null ? '' : iEl.value).trim();
      const curNorm = rawI === '';
      const solvedNorm = snap
        ? Boolean(snap.isNormalized)
        : (s.health_basis === 'unit_current_trial' || (s.precheck && s.precheck.mode === 'normalized'));
      const solvedI = snap && !snap.isNormalized && snap.currentA != null
        ? Number(snap.currentA)
        : (numOf(provCond.current_a) ?? numOf(s.current_a));
      if (curNorm) {
        if ((snap || edited) && !solvedNorm && solvedI != null) {
          return '参数已修改（未重新计算）';
        }
      } else {
        const curI = Number(rawI);
        if (!Number.isFinite(curI)) {
          return '参数已修改（未重新计算）';
        }
        if ((snap || edited) && solvedNorm) {
          return '参数已修改（未重新计算）';
        }
        if (!solvedNorm && solvedI != null && Math.abs(curI - solvedI) > 1e-4) {
          return '参数已修改（未重新计算）';
        }
      }
    }

    const ambEl = typeof $ === 'function' ? $('phyAdvAmbientTempC') : null;
    if (ambEl && ambEl.value !== undefined) {
      const rawAmb = String(ambEl.value == null ? '' : ambEl.value).trim();
      const solvedAmb = snap && snap.ambientTempC != null
        ? Number(snap.ambientTempC)
        : (numOf(provCond.ambient_c) ?? numOf(s.ambient_temp_c));
      if (solvedAmb != null) {
        if (rawAmb === '') {
          if ((snap && snap.rawAmbientStr) || (edited && Math.abs(25 - solvedAmb) > 1e-4)) {
            return '参数已修改（未重新计算）';
          }
        } else {
          const curAmb = Number(rawAmb);
          if (!Number.isFinite(curAmb) || Math.abs(curAmb - solvedAmb) > 1e-4) {
            return '参数已修改（未重新计算）';
          }
        }
      }
    }

    if (snap) {
      const dxEl = typeof $ === 'function' ? $('dxSelect') : null;
      if (dxEl && dxEl.value && snap.dxMm != null) {
        const curDx = Number(dxEl.value);
        if (Number.isFinite(curDx) && Math.abs(curDx - Number(snap.dxMm)) > 1e-4) {
          return '参数已修改（未重新计算）';
        }
      }
      const cplEl = typeof $ === 'function' ? $('chkCoupled') : null;
      if (cplEl && typeof cplEl.checked === 'boolean' && snap.coupled !== undefined && Boolean(cplEl.checked) !== Boolean(snap.coupled)) {
        return '参数已修改（未重新计算）';
      }
      const loopEl = typeof $ === 'function' ? $('chkLoopGnd') : null;
      if (loopEl && typeof loopEl.checked === 'boolean' && snap.includeLoopGnd !== undefined && Boolean(loopEl.checked) !== Boolean(snap.includeLoopGnd)) {
        return '参数已修改（未重新计算）';
      }
      const roiEl = typeof $ === 'function' ? $('chkRoiZoom') : null;
      if (roiEl && typeof roiEl.checked === 'boolean' && snap.roiZoom !== undefined && Boolean(roiEl.checked) !== Boolean(snap.roiZoom)) {
        return '参数已修改（未重新计算）';
      }
    }
    return null;
  }

  function syncPhysicsParamStaleTag() {
    if (typeof $ !== 'function') return null;
    const reason = getPhysicsParamsStaleReason();
    const tag = $('paramStaleTag');
    if (tag) {
      tag.hidden = !reason;
      if (tag.classList && typeof tag.classList.toggle === 'function') {
        tag.classList.toggle('show', Boolean(reason));
      }
    }
    const strip = $('phyKpiStrip');
    if (strip && strip.classList && typeof strip.classList.toggle === 'function') {
      strip.classList.toggle('is-param-stale', Boolean(reason || (state.boardDirty && state.analysis)));
    }
    return reason;
  }

  function buildActiveProvenance(scopeOverride) {
    const ctx = AppStore.get();
    const prov = ctx.provenance && typeof ctx.provenance === 'object' ? Object.assign({}, ctx.provenance) : {};
    const paramStale = scopeOverride === 'board' ? null : getPhysicsParamsStaleReason();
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
      stale: ctx.freshness.stale || paramStale,
    };
  }

  function mountMetricCard(elId, opts) {
    const el = $(elId);
    if (!el) return;
    const progress = state.analysisProgress;
    const thermal = elId === 'kpiCardTmax' || elId === 'kpiCardDeltaT';
    if (progress?.pendingItems?.has('dc_ir_vias') ||
        (thermal && progress?.pendingItems?.has('thermal_coupled'))) {
      opts = {
        ...opts, value: null, unit: '', displayValue: progress.stopped ? '未完成' : '计算中…', severity: null,
        missingReason: null, subtext: progress.stopped ? '已停止剩余子项' :
          progress.current_detail_zh || progress.current_label_zh || '正在求解',
      };
    }
    el.outerHTML = EDS.MetricAtom(Object.assign({ id: elId, compact: true }, opts));
  }

  function renderKpis() {
    const hasAnalysis = Boolean(state.analysis);
    const s = (state.analysis && state.analysis.summary) || {};
    const paramStale = syncPhysicsParamStaleTag();
    const boardStale = Boolean(state.boardDirty && hasAnalysis);
    const effectiveStale = boardStale ? '画布已变更（上次结果）' : paramStale;
    const stalePrefix = effectiveStale ? (effectiveStale + ' · ') : '';
    const prov = buildActiveProvenance('net');
    const boardProv = buildActiveProvenance('board');

    const compactSumEl = typeof $ === 'function' ? $('phyKpiCompactSummary') : null;
    if (!hasAnalysis) {
      const waiting = '同步并检查后生成';
      mountMetricCard('kpiCardDrop', { metricKey: 'max_drop_mv', termKey: 'ir_drop', label: '最大压降', unit: 'mV', value: null, subtext: '等待检查', missingReason: waiting });
      mountMetricCard('kpiCardJ', { metricKey: 'peak_j_a_per_mm2', termKey: 'j_mag', label: '峰值电流密度 |J|', unit: 'A/mm²', value: null, subtext: '等待检查', missingReason: waiting });
      mountMetricCard('kpiCardTmax', { metricKey: 'peak_temp_c', termKey: 'tmax', label: '最高温度 Tmax', unit: '°C', value: null, subtext: '等待检查', missingReason: waiting });
      mountMetricCard('kpiCardDeltaT', { metricKey: 'peak_temp_rise_c', termKey: 'delta_t', label: '铜皮/走线场最大温升 ΔT', unit: 'K', kind: 'delta', value: null, subtext: '等待检查 · 2.5D 电热场（不含单孔绝热保守估算）', missingReason: waiting });
      if (compactSumEl) {
        compactSumEl.textContent = '等待检查 · 点击「同步并检查」生成压降、电流密度与温升指标';
      }
      for (const bid of ['tabCntVias', 'tabCntSplits', 'tabCntPatches']) {
        const b = $(bid);
        if (b) b.style.display = 'none';
      }
      return;
    }

    // 1. Max IR Drop
    const drop = s.max_drop_mv != null && Number.isFinite(Number(s.max_drop_mv)) ? Number(s.max_drop_mv) : null;
    const rules = typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : null;
    const rawPct = computeDropPct(s);
    const dropPct = rawPct == null ? null : Number(rawPct.toFixed(2));
    const dropWarn = rules?.dropWarnPct ?? 3;
    const dropFail = rules?.dropErrorPct ?? 5;
    const tempWarn = rules?.tempWarnC ?? 60;
    const tempFail = rules?.tempErrorC ?? 85;
    const riseWarn = rules?.tempRiseWarnC ?? 25;
    const riseFail = rules?.tempRiseErrorC ?? 45;
    const dropSev = drop == null ? null : (
      dropPct != null
        ? (dropPct >= dropFail ? 'fail' : dropPct >= dropWarn ? 'warn' : 'pass')
        : (drop > 150 ? 'fail' : drop > 90 ? 'warn' : 'pass')
    );
    const loopPart = s.loop_drop_mv != null && Number.isFinite(Number(s.loop_drop_mv))
      ? ' · 回路 ' + fmtNum(s.loop_drop_mv, 2) + ' mV'
      : '';
    mountMetricCard('kpiCardDrop', {
      metricKey: 'max_drop_mv', termKey: 'ir_drop',
      label: '最大压降',
      unit: 'mV',
      digits: 1,
      value: drop,
      severity: dropSev,
      stale: paramStale,
      subtext: stalePrefix + (drop == null ? '无数据' : ((dropPct != null ? fmtNum(dropPct, 2) + '% · 警告/错误 ' + dropWarn + '%/' + dropFail + '% · ' : '警告/错误 90/150 mV · ') + (dropSev === 'fail' ? '压降过大' : dropSev === 'warn' ? '略偏大' : '正常') + loopPart)),
      provenance: prov,
    });

    // 2. Peak Current Density (respects user Design Rules thresholds)
    const jWarnLim = rules && Number.isFinite(Number(rules.jWarnAMm2)) ? Number(rules.jWarnAMm2) : 65;
    const jErrLim = rules && Number.isFinite(Number(rules.jErrorAMm2)) ? Number(rules.jErrorAMm2) : 120;
    const j = s.peak_j_a_per_mm2 != null && Number.isFinite(Number(s.peak_j_a_per_mm2)) ? Number(s.peak_j_a_per_mm2) : null;
    const jSev = j == null ? null : (j >= jErrLim ? 'fail' : j >= jWarnLim ? 'warn' : 'pass');
    mountMetricCard('kpiCardJ', {
      metricKey: 'peak_j_a_per_mm2', termKey: 'j_mag',
      label: '峰值电流密度 |J|',
      unit: 'A/mm²',
      digits: 1,
      value: j,
      severity: jSev,
      stale: paramStale,
      subtext: stalePrefix + (j == null ? '无数据' : '警告/错误 ' + jWarnLim + '/' + jErrLim + ' A/mm²'),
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
    const tSev = t == null ? null : ((runaway || t >= tempFail) ? 'fail' : (t >= tempWarn ? 'warn' : 'pass'));
    const dtSev = rise == null ? null : ((runaway || rise >= riseFail) ? 'fail' : (rise >= riseWarn ? 'warn' : 'pass'));
    const viaPeak = summarizeViaIpcTempRise(state.analysis);
    const viaScopeNote = viaPeak && viaPeak.rise > 0
      ? (' · 单孔绝热估算峰值 +' + EDS.reading(viaPeak.rise, 2) + ' K (' + viaPeak.id + '，孤立绝热模型不含于场温升)')
      : ' · 不含单孔绝热保守估算';
    const dtTitle = '总览温升由 2.5D 板级铜皮/走线电热耦合场求解（含铺铜横向导热与自然对流散热），不含「过孔载流」中的单孔孤立绝热保守估算' +
      (viaPeak && viaPeak.rise > 0 ? ('；当前网络单孔绝热估算峰值 +' + EDS.reading(viaPeak.rise, 2) + ' K (' + viaPeak.id + ')') : '');

    mountMetricCard('kpiCardTmax', {
      metricKey: 'peak_temp_c', termKey: 'tmax',
      label: '最高温度 Tmax',
      unit: '°C',
      digits: 1,
      value: t,
      displayValue: t == null ? (coupledRequested ? '未生成' : '未开启') : undefined,
      severity: tSev,
      stale: paramStale,
      subtext: stalePrefix + (t == null ? nullReason : (runaway ? '热失控风险' : '2.5D 铜皮场 · 警告/错误 ' + tempWarn + '/' + tempFail + ' °C')),
      missingReason: nullReason,
      provenance: prov,
    });

    mountMetricCard('kpiCardDeltaT', {
      metricKey: 'peak_temp_rise_c', termKey: 'delta_t',
      label: '铜皮/走线场最大温升 ΔT',
      unit: 'K',
      kind: 'delta',
      digits: 1,
      value: rise,
      displayValue: rise == null ? (coupledRequested ? '未生成' : '未开启') : undefined,
      severity: dtSev,
      stale: paramStale,
      title: dtTitle,
      subtext: stalePrefix + (rise == null ? nullReason : ('2.5D 电热场 · 环境 ' + amb.toFixed(0) + ' °C · 警告/错误 ' + riseWarn + '/' + riseFail + ' K' + viaScopeNote)),
      missingReason: nullReason,
      provenance: prov,
    });

    if (compactSumEl) {
      const sevCls = (sev) => (sev === 'pass' || sev === 'warn' || sev === 'fail' ? ' sev-' + sev : '');
      const netTag = s.net ? '<span class="mono">' + escapeHtml(s.net) + '</span> · ' : '';
      const staleTag = effectiveStale ? '<span class="badge warn">' + escapeHtml(effectiveStale) + '</span> ' : '';
      const dropVal = drop != null ? (fmtNum(drop, 1) + ' mV') : '—';
      const jVal = j != null ? (fmtNum(j, 1) + ' A/mm²') : '—';
      const tVal = t != null ? (fmtNum(t, 1) + ' °C') : (coupledRequested ? '未生成' : '未开启');
      const dtVal = rise != null ? ((rise >= 0 ? '+' : '') + fmtNum(rise, 1) + ' K') : (coupledRequested ? '未生成' : '未开启');
      compactSumEl.innerHTML =
        staleTag + netTag +
        '压降 <strong class="' + sevCls(dropSev).trim() + '">' + escapeHtml(dropVal) + '</strong> · ' +
        '|J| <strong class="' + sevCls(jSev).trim() + '">' + escapeHtml(jVal) + '</strong> · ' +
        'Tmax <strong class="' + sevCls(tSev).trim() + '">' + escapeHtml(tVal) + '</strong> · ' +
        'ΔT <strong class="' + sevCls(dtSev).trim() + '">' + escapeHtml(dtVal) + '</strong>';
    }

    // Update issue sub-nav count badges (overloaded vias, return-path splits, native patches)
    const vias = s.overloaded_vias_count != null ? Number(s.overloaded_vias_count) : 0;
    const splits = s.split_crossings_count != null ? Number(s.split_crossings_count) : 0;
    const allPatches = (state.analysis && state.analysis.patches) || [];
    const nativePatches = allPatches.filter((p) => p.native_supported).length;
    const setTabBadge = (id, count, cls) => {
      const b = $(id);
      if (!b) return;
      const pendingItems = state.analysisProgress?.pendingItems;
      if (pendingItems?.has('dc_ir_vias') ||
          (id === 'tabCntSplits' && pendingItems?.has('return_path')) ||
          (id === 'tabCntPatches' && (pendingItems?.has('rail_patches') ||
            (!count && pendingItems?.has('return_path'))))) {
        b.style.display = 'none';
        return;
      }
      b.style.display = 'inline-flex';
      b.textContent = String(count);
      b.className = 'tab-count ' + cls;
    };
    setTabBadge('tabCntVias', vias, vias > 0 ? 'err' : 'ok');
    setTabBadge('tabCntSplits', splits, splits > 0 ? 'warn' : 'ok');
    const totalPatches = (state.analysis.patches || []).length;
    setTabBadge('tabCntPatches', totalPatches, totalPatches > 0 ? '' : 'ok');
  }

  // Older bridges expose only scene primitives and/or heatmaps. Do this work
  // on tab rebuild, never in the pan/zoom paint loop.
  function legacyTabStats(scene, net, layers) {
    const rows = new Map(layers.map(layer => [layer, {
      layer, pour_area_mm2: 0, trace_area_mm2: 0, trace_length_mm: 0,
      trace_count: 0, pad_count: 0, pad_area_mm2: 0,
    }]));
    const area = (ring) => {
      if (ring.length < 3) return 0;
      const [x, y] = ring[0];
      let sum = 0;
      for (let i = 2; i < ring.length; i++) {
        const a = ring[i - 1], b = ring[i];
        sum += (a[0] - x) * (b[1] - y) - (b[0] - x) * (a[1] - y);
      }
      return Math.abs(sum) / 2;
    };
    const copperArea = p => Math.max(0, area(p.ext || []) -
      (p.holes || []).reduce((sum, ring) => sum + area(ring), 0));
    for (const p of scene.pours || []) {
      if (p.net !== net || !rows.has(p.layer)) continue;
      rows.get(p.layer).pour_area_mm2 += copperArea(p);
    }
    for (const t of scene.traces || []) {
      if (t.net !== net || !rows.has(t.layer)) continue;
      const len = Math.hypot(t.x2 - t.x1, t.y2 - t.y1);
      if (!(len > 1e-6)) continue;
      const row = rows.get(t.layer);
      row.trace_count++;
      row.trace_length_mm += len;
      row.trace_area_mm2 += len * Math.max(t.w || 0, 0);
    }
    // As in the bridge, count unspecified through-hole lands on the two outer faces only.
    const outer = layers.length <= 2 ? layers : [layers[0], layers[layers.length - 1]];
    for (const p of scene.pads || []) {
      if (p.net !== net) continue;
      const through = p.drill > 0 || /^(multi(layer)?|all|through|tht)$/i.test(String(p.layer).replace(/[\s_-]+/g, ''));
      const padLayers = rows.has(p.layer) ? [p.layer] : through ? outer : [];
      const padArea = p.copper?.length ? p.copper.reduce((s, poly) => s + copperArea(poly), 0)
        : Math.max(0, p.w || 0) * Math.max(0, p.h || 0);
      for (const layer of padLayers) {
        const row = rows.get(layer);
        row.pad_count++;
        row.pad_area_mm2 += padArea;
      }
    }
    return Array.from(rows.values());
  }

  function physicsTabProfile(net, scene, layers, heatmaps) {
    const stats = new Map();
    if (!net) return { stats };
    const profile = (typeof getNetLayerProfile === 'function' && getNetLayerProfile(net))
      || state.rails?.find(r => r.net === net) || {};
    const summary = state.analysis?.summary;
    const sameNet = !summary?.net || summary.net === net;
    const requested = (sameNet && summary?.primary_layer) || profile.primary_layer;
    let primary = layers.includes(requested) ? requested : null;
    const rows = Array.isArray(profile.layer_stats) && profile.layer_stats.length
      ? profile.layer_stats : (scene ? legacyTabStats(scene, net, layers) : []);
    for (const row of rows) {
      if (!layers.includes(row?.layer)) continue;
      const area = (row.pour_area_mm2 || 0) + (row.trace_area_mm2 || 0);
      if (area > 0 || row.trace_count || row.pad_count || row.pad_area_mm2) {
        stats.set(row.layer, { ...row, area });
      }
    }
    if (!primary && stats.size) {
      const candidates = layers.map(layer => stats.get(layer)).filter(Boolean);
      const maxArea = Math.max(...candidates.map(s => s.area));
      primary = candidates.filter(s => maxArea - s.area <= Math.max(0.25, 0.08 * maxArea))
        .sort((a, b) => b.trace_count - a.trace_count || b.trace_length_mm - a.trace_length_mm
          || b.pad_area_mm2 - a.pad_area_mm2)[0]?.layer;
    }
    // Grid-only fallback: a zero drop is a valid cell, not an empty layer.
    if (sameNet && !stats.size) {
      let best = 0, densest = null;
      for (const hm of heatmaps) {
        if (!layers.includes(hm.layer)) continue;
        const cells = hm.active_cells ?? hm.drop_mv?.reduce((n, v) => n + Number.isFinite(v), 0);
        if (!(cells > 0)) continue;
        stats.set(hm.layer, { cells, area: cells * hm.dx_mm * (hm.dy_mm || hm.dx_mm) });
        if (cells > best) { best = cells; densest = hm.layer; }
      }
      if (!primary) primary = densest;
    }
    return { primary, stats };
  }

  function pickPhysicsLayer(layer, pickedNet) {
    state.userPickedLayerNet = pickedNet;
    state.activeLayer = layer;
    const field = $('stitchField');
    const maps = state.stitchReport?.maps;
    const current = field && maps?.[field.value];
    if (current) {
      const index = maps.findIndex(m => m.layer === layer && m.net === current.net && m.kind === current.kind);
      field.value = index < 0 ? '' : String(index);
      if (index >= 0 && typeof loadStitchMap === 'function') loadStitchMap();
    }
    if (typeof EpTelemetry !== 'undefined') EpTelemetry?.recordCanvasInteraction?.('heatmap', 'layer');
    renderLayerTabs();
    renderHeatmap();
  }

  function renderPhysicsCanvasGuide(mode, primary) {
    let overlay = $('phyCanvasGuideOverlay');
    if (!mode) {
      if (overlay) {
        overlay.hidden = true;
        overlay.className = 'phy-canvas-guide';
      }
      return;
    }
    const canvas = $('heatmapCanvas');
    const host = canvas?.closest?.('.canvas-wrap') || canvas?.parentElement;
    if (!host) return;
    if (!overlay) {
      overlay = document.createElement('div');
      overlay.id = 'phyCanvasGuideOverlay';
      host.appendChild(overlay);
    }
    overlay.hidden = false;
    if (mode === 'intro' && overlay.querySelector('.phy-guide-card')) return;
    const empty = mode === 'empty';
    overlay.className = 'phy-canvas-guide' + (empty ? ' is-net-empty' : '');
    // Standalone build without the quick bar stylesheet: never displace the canvas.
    if (!$('railQuickBar')) {
      overlay.style.cssText = 'position:absolute;max-width:100%;max-height:100%;overflow:auto;text-align:center;' +
        (empty ? 'top:var(--sp-1)' : '');
    }
    if (!empty) {
      renderPhysicsGuideIntro(overlay);
      return;
    }
    overlay.innerHTML = '<button type="button" id="btnPhyGuideReturn" class="btn btn-xs phy-guide-return">' +
      '当前网络在此层无铜皮·切回主铜层</button>';
    overlay.querySelector('button').addEventListener('click', () => pickPhysicsLayer(primary, null));
  }

  function physicsLayerNames(scene, heatmaps) {
    const source = scene?.layers?.length ? scene.layers
      : state.boardSummary?.layers?.length ? state.boardSummary.layers
      : state.analysis?.layers?.length ? state.analysis.layers : heatmaps;
    return source.map(ly => typeof ly === 'string' ? ly : ly.name || ly.layer).filter(Boolean);
  }

  function renderLayerTabs() {
    const wrap = $('layerTabs');
    if (!wrap) return;
    const restoreFocus = document.activeElement?.closest?.('#layerTabs, #btnPhyGuideReturn');
    wrap.innerHTML = '';
    const heatmaps = state.analysis?.heatmaps || [];
    const scene = typeof currentPcbScene === 'function' ? currentPcbScene() : state.pcbScene;
    const layers = physicsLayerNames(scene, heatmaps);
    if (!layers.length) {
      wrap.innerHTML = '<span class="tab-placeholder">开始检查后显示铜层</span>';
      renderPhysicsCanvasGuide(!state.boardToken && !state.analysis ? 'intro' : '');
      return;
    }
    const activeNet = $('railSelect')?.value || state.analysis?.summary?.net || '';
    const { primary, stats } = physicsTabProfile(activeNet, scene, layers, heatmaps);
    const displays = new Map(heatmaps.map(hm => [hm.layer, hm.layer_display]));
    if (!state.activeLayer || (!layers.includes(state.activeLayer) && !state.analysisProgress)) {
      state.activeLayer = primary || layers[0];
    }
    const engine = getPcbCanvasEngine();
    let active;
    for (const layer of layers) {
      const row = stats.get(layer);
      const main = layer === primary;
      const empty = !main && !row && stats.size > 0;
      const btn = document.createElement('button');
      btn.type = 'button';
      if (layer === state.activeLayer) active = btn;
      btn.className = 'tab' + (btn === active ? ' active' : '') + (empty ? ' is-net-empty' : '');
      btn.setAttribute('aria-pressed', String(btn === active));
      const sw = document.createElement('span');
      sw.className = 'layer-swatch';
      if (engine && typeof engine.getLayerSwatchColor === 'function') {
        sw.style.backgroundColor = engine.getLayerSwatchColor(layer);
      }
      btn.appendChild(sw);
      const label = formatLayerDisplay(layer, displays.get(layer) || row?.layer_display);
      btn.appendChild(document.createTextNode(label));
      const role = main ? '主铜层' : row ? '当前网络有铜' : empty ? '当前网络无铜' : '';
      btn.setAttribute('aria-label', role ? label + '，' + role : label);
      btn.title = '切换到铜层: ' + layer;
      if (main || row) {
        const mark = document.createElement('span');
        mark.className = main ? 'layer-role-pill' : 'layer-role-dot';
        mark.textContent = main ? '主' : '●';
        btn.appendChild(mark);
        if (main) btn.title += ' · 主铜层';
        if (row?.cells) {
          btn.title += ' · ' + row.cells + ' 个有效网格' +
            (Number.isFinite(row.area) ? '，约 ' + row.area.toFixed(2) + ' mm²' : '') + ' · 走线段数未知';
        } else if (row) {
          btn.title += ' · 铺铜与走线面积 ' + row.area.toFixed(2) + ' mm² · 走线 ' +
            (row.trace_count || 0) + ' 段 · 焊盘 ' + (row.pad_count || 0) + ' 个';
        }
      } else if (empty) btn.title += ' · 当前网络在此层无铜皮';
      btn.addEventListener('click', () => pickPhysicsLayer(layer, activeNet));
      wrap.appendChild(btn);
    }
    // The main layer can be well outside the initially visible strip on a large stack.
    if (restoreFocus) active?.focus({ preventScroll: true });
    if (wrap.clientWidth && wrap.scrollWidth > wrap.clientWidth) {
      active?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
    const offerReturn = primary && state.activeLayer !== primary && stats.size && !stats.has(state.activeLayer);
    renderPhysicsCanvasGuide(offerReturn ? 'empty' : '', primary);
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

  let heatmapTelemetryBoundCanvas = null;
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
    state.showHeatmapOverlay = Boolean(visible);
    const engine = getPcbCanvasEngine();
    if (engine) engine.setOverlayVisible(state.showHeatmapOverlay);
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
    const limits = state.hidePassed && typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : null;
    for (let i = 0; i < hotspots.length; i += 1) {
      const hs = hotspots[i];
      if (!Number.isFinite(Number(hs.x_mm)) || !Number.isFinite(Number(hs.y_mm))) continue;
      if (state.hidePassed) {
        const density = Number(hs.current_density_a_mm2 || 0);
        const hsSev = hs.severity_level || (density >= (limits?.jErrorAMm2 ?? 120) ? 'error' : density >= (limits?.jWarnAMm2 ?? 65) ? 'warn' : 'ok');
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
    const splits = typeof PhysicsPanel !== 'undefined' && !PhysicsPanel.showSplits()
      ? [] : (state.analysis && state.analysis.return_path_violations) || [];
    for (let i = 0; i < splits.length; i += 1) {
      const sp = splits[i];
      if (!Number.isFinite(Number(sp.x_mm)) || !Number.isFinite(Number(sp.y_mm))) continue;
      if (state.hidePassed && normalizeSeverity(sp.severity_level, sp.severity) === 'ok') continue;
      const spKey = splitTargetId(sp);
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
    const drawPatches = state.showPatchOverlay && (typeof PhysicsPanel === 'undefined' || PhysicsPanel.showPatches());
    const activeTargetId = state.activeTarget ? state.activeTarget.id : null;
    if (patchesOverlay.length > 0 && (drawPatches || (activeTargetId && String(activeTargetId).startsWith('patch_')))) {
      for (let i = 0; i < patchesOverlay.length; i += 1) {
        const p = patchesOverlay[i];
        const patchTargetId = 'patch_' + (p.patch_id || i);
        const isFocused = Boolean(activeTargetId && activeTargetId === patchTargetId);
        if (!drawPatches && !isFocused) continue;
        const applied = state.appliedPatchIds.has(p.patch_id);
        if (state.hidePassed && applied && !isFocused) continue;
        const checked = isPatchSelectable(p) && state.selectedPatchIds.has(p.patch_id) && !applied;
        const isHovered = state.hoveredPatchId != null && state.hoveredPatchId === p.patch_id;

        const geom = typeof InspectableItems !== 'undefined' && InspectableItems
          ? InspectableItems.resolveGeometry(p)
          : null;
        const xMm = geom && geom.xMm != null
          ? geom.xMm
          : (p.x_mm != null && Number.isFinite(Number(p.x_mm))
            ? Number(p.x_mm)
            : (p.x_mil != null && Number.isFinite(Number(p.x_mil)) ? Number(p.x_mil) / MIL_PER_MM : NaN));
        const yMm = geom && geom.yMm != null
          ? geom.yMm
          : (p.y_mm != null && Number.isFinite(Number(p.y_mm))
            ? Number(p.y_mm)
            : (p.y_mil != null && Number.isFinite(Number(p.y_mil)) ? Number(p.y_mil) / MIL_PER_MM : NaN));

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
            hoverKey: p.patch_id || patchTargetId,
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
        if (checked || isHovered || isFocused) {
          const curW = p.current_width_mm != null ? Number(p.current_width_mm) : 0.25;
          if (segmentsMm && segmentsMm.length > 0) {
            for (let sIdx = 0; sIdx < segmentsMm.length; sIdx += 1) {
              const seg = segmentsMm[sIdx];
              copperSegments.push({
                net: p.net || '',
                layer: p.layer || '',
                x1: seg[0][0],
                y1: seg[0][1],
                x2: seg[1][0],
                y2: seg[1][1],
                w: curW,
                targetW: targetWidthMm,
              });
            }
          } else if (startMm && endMm) {
            copperSegments.push({
              net: p.net || '',
              layer: p.layer || '',
              x1: startMm[0],
              y1: startMm[1],
              x2: endMm[0],
              y2: endMm[1],
              w: curW,
              targetW: targetWidthMm,
            });
          }
        }
      }
    }

    // 3b. Joint synthesis geometric patches overlay (vias & trace widenings; MLCC swaps are BOM-only)
    const jsRes = state.jointSynthesisResult;
    if (
      drawPatches &&
      jsRes &&
      jsRes.ok &&
      (!jsRes.board_token || jsRes.board_token === state.boardToken) &&
      Array.isArray(jsRes.patches)
    ) {
      const existingPatchIds = new Set(patchesOverlay.map((p) => p.patch_id));
      for (let i = 0; i < jsRes.patches.length; i += 1) {
        const jp = jsRes.patches[i];
        if (!jp || jp.kind === 'fit_mlcc' || jp.kind === 'replace_mlcc') continue;
        if (jp.patch_id && existingPatchIds.has(jp.patch_id)) continue;
        const params = (jp.params && typeof jp.params === 'object') ? jp.params : {};
        if ((jp.kind === 'widen_trace' || jp.kind === 'shove_trace' || jp.kind === 'add_copper_strap') && Array.isArray(params.start_mm) && Array.isArray(params.end_mm)) {
          const sx = Number(params.start_mm[0]);
          const sy = Number(params.start_mm[1]);
          const ex = Number(params.end_mm[0]);
          const ey = Number(params.end_mm[1]);
          if (Number.isFinite(sx) && Number.isFinite(sy) && Number.isFinite(ex) && Number.isFinite(ey)) {
            copperSegments.push({
              net: jp.net || '',
              layer: jp.layer || '',
              x1: sx,
              y1: sy,
              x2: ex,
              y2: ey,
              w: params.original_width_mm != null ? Number(params.original_width_mm) : 0.25,
              targetW: params.target_width_mm != null ? Number(params.target_width_mm) : null,
            });
          }
        } else if (Number.isFinite(Number(params.x_mm)) && Number.isFinite(Number(params.y_mm))) {
          addVia(Number(params.x_mm), Number(params.y_mm), jp.net || '', 'info', 'J' + (i + 1));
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
    const sel = (typeof AppStore !== 'undefined' && AppStore)
      ? (typeof AppStore.getSelection === 'function'
          ? AppStore.getSelection('physics')
          : (AppStore.selection && AppStore.selection.ws === 'physics' ? AppStore.selection : null))
      : null;
    const selItem = sel && sel.item ? sel.item : null;
    if (selItem) {
      if (sel.entity && Array.isArray(sel.entity.refdesList)) {
        for (const r of sel.entity.refdesList) addComp(r);
      }
      if (selItem.refdes) addComp(selItem.refdes);
      if (selItem.component) addComp(selItem.component);
      if (selItem.worst_component_refdes) addComp(selItem.worst_component_refdes);
      if (Array.isArray(selItem.components)) {
        for (const c of selItem.components) addComp(c);
      }
      if (sel.entity && Array.isArray(sel.entity.netList)) {
        for (const n of sel.entity.netList) addNet(n);
      }
      if (sel.entity && sel.entity.net) addNet(sel.entity.net);
      if (selItem.pos_net) addNet(selItem.pos_net);
      if (selItem.neg_net) addNet(selItem.neg_net);
      if (selItem.net) addNet(selItem.net);
      if (sel.kind === 'via' || selItem.via_id || selItem.category === 'via') {
        const vx = sel.entity && sel.entity.xMm != null ? sel.entity.xMm : (selItem.x_mm != null ? Number(selItem.x_mm) : NaN);
        const vy = sel.entity && sel.entity.yMm != null ? sel.entity.yMm : (selItem.y_mm != null ? Number(selItem.y_mm) : NaN);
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

  function scalarPlot(hm) {
    const mode = state.activeMode;
    const fieldArr = hm && hm[mode];
    if (!Array.isArray(fieldArr)) {
      $('legendMin').textContent = $('legendMax').textContent = hm ? '--' : '0';
      return null;
    }
    let vmin = Infinity, vmax = -Infinity;
    for (const v of fieldArr) {
      if (!Number.isFinite(v)) continue;
      if (v < vmin) vmin = v;
      if (v > vmax) vmax = v;
    }
    const hasData = Number.isFinite(vmin);
    if (!hasData) { vmin = 0; vmax = 1; }
    const unit = mode === 'drop_mv' ? 'mV' : mode === 'j_a_mm2' ? 'A/mm²' : '°C';
    $('legendMin').textContent = hasData ? EDS.reading(vmin, 2) + ' ' + unit : '—';
    $('legendMax').textContent = hasData ? EDS.reading(vmax, 2) + ' ' + unit : '—';
    return { hm, net: state.analysis.summary && state.analysis.summary.net,
      mode, fieldArr, vmin, vmax, unit, hasData, opacity: 0.58, colorRamp };
  }

  function drawRefinementBoxesOverlay(canvas, engine, theme) {
    const rr = state.analysis && state.analysis.roi_refinement;
    if (!rr || typeof rr !== 'object' || !engine || !canvas) return;
    if (!state.showHeatmapOverlay) return;
    if (state.highlightFilters && state.highlightFilters.modifiedPoints === false) return;

    const rawList = Array.isArray(rr.rois) && rr.rois.length > 0
      ? rr.rois
      : (Array.isArray(rr.boxes_mm) ? rr.boxes_mm : []);
    if (rawList.length === 0) return;

    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const dpr = (engine.viewport && engine.viewport.dpr) || 1;
    const isCoupled = rr.bc_mode === 'schur' || rr.coupled_sink_drop_mv != null;
    const accent = (theme && theme.accent) || getComputedStyle(document.documentElement).getPropertyValue('--accent').trim();
    const accentOn = (theme && theme.accentOn) || getComputedStyle(document.documentElement).getPropertyValue('--accent-on').trim();

    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.strokeStyle = accent;
    ctx.lineWidth = 1.75;
    ctx.setLineDash([6, 4]);
    ctx.font = '600 11px "Microsoft YaHei", "Segoe UI", sans-serif';
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';

    for (let i = 0; i < rawList.length; i += 1) {
      const entry = rawList[i];
      let bounds = null;
      let idxLabel = i + 1;
      let fineDx = rr.dx_fine_mm;
      if (Array.isArray(entry) && entry.length >= 4) {
        bounds = entry;
      } else if (entry && typeof entry === 'object') {
        if (Array.isArray(entry.bounds_mm) && entry.bounds_mm.length >= 4) {
          bounds = entry.bounds_mm;
        } else if (
          entry.xmin_mm != null && entry.ymin_mm != null &&
          entry.xmax_mm != null && entry.ymax_mm != null
        ) {
          bounds = [entry.xmin_mm, entry.ymin_mm, entry.xmax_mm, entry.ymax_mm];
        }
        if (entry.roi_index != null) idxLabel = entry.roi_index;
        if (entry.dx_fine_mm != null) fineDx = entry.dx_fine_mm;
      }
      if (!bounds) continue;
      const xMin = Number(bounds[0]);
      const yMin = Number(bounds[1]);
      const xMax = Number(bounds[2]);
      const yMax = Number(bounds[3]);
      if (!Number.isFinite(xMin) || !Number.isFinite(yMin) || !Number.isFinite(xMax) || !Number.isFinite(yMax)) {
        continue;
      }

      const [sx0, sy0] = engine.worldToScreen(xMin, yMax);
      const [sx1, sy1] = engine.worldToScreen(xMax, yMin);
      const rx = Math.min(sx0, sx1);
      const ry = Math.min(sy0, sy1);
      const rw = Math.abs(sx1 - sx0);
      const rh = Math.abs(sy1 - sy0);
      if (rw < 2 || rh < 2) continue;

      ctx.strokeRect(rx, ry, rw, rh);

      const dxTag = fineDx != null && Number.isFinite(Number(fineDx))
        ? ' ' + Number(fineDx).toFixed(2) + 'mm'
        : '';
      const label = (isCoupled ? '双向精算 #' : '精算区 #') + idxLabel + dxTag;
      const padX = 5;
      const pillH = 16;
      const textW = ctx.measureText(label).width;
      const pillW = Math.ceil(textW + padX * 2);
      const pillX = rx;
      const pillY = Math.max(2, ry - pillH - 2);

      ctx.save();
      ctx.setLineDash([]);
      ctx.fillStyle = accent;
      ctx.fillRect(pillX, pillY, pillW, pillH);
      ctx.fillStyle = accentOn;
      ctx.fillText(label, pillX + padX, pillY + pillH / 2);
      ctx.restore();
    }

    ctx.restore();
  }

  function readEdsToken(name, fallbackName) {
    const cs = getComputedStyle(document.documentElement);
    const val = cs.getPropertyValue(name).trim();
    if (val) return val;
    if (fallbackName) {
      const fb = cs.getPropertyValue(fallbackName).trim();
      if (fb) return fb;
    }
    return '';
  }

  function layerNamesMatch(a, b) {
    if (!a || !b) return true;
    const norm = (s) => String(s).trim().toLowerCase().replace(/[\s_-]+/g, '');
    const na = norm(a);
    const nb = norm(b);
    if (na === nb) return true;
    if (na === 'multilayer' || na === 'all' || nb === 'multilayer' || nb === 'all') return true;
    if ((na === 'top' || na === 'toplayer' || na === 'f.cu') && (nb === 'top' || nb === 'toplayer' || nb === 'f.cu')) return true;
    if ((na === 'bottom' || na === 'bottomlayer' || na === 'b.cu') && (nb === 'bottom' || nb === 'bottomlayer' || nb === 'b.cu')) return true;
    return false;
  }

  function drawLinePatchGeometryOverlay(canvas, engine, theme) {
    if (!engine || !canvas) return;
    if (state.highlightFilters && state.highlightFilters.modifiedPoints === false) return;
    const patches = (state.analysis && state.analysis.patches) || [];
    if (!patches.length) return;

    const sel = (typeof AppStore !== 'undefined' && AppStore)
      ? (typeof AppStore.getSelection === 'function'
          ? AppStore.getSelection('physics')
          : (AppStore.selection && AppStore.selection.ws === 'physics' ? AppStore.selection : null))
      : null;
    const selPatchId = sel && sel.kind === 'patch' && sel.item ? sel.item.patch_id : null;
    const activeTargetId = state.activeTarget ? state.activeTarget.id : null;
    const drawPatches = state.showPatchOverlay && (typeof PhysicsPanel === 'undefined' || PhysicsPanel.showPatches());
    const hasFocusedPatch = Boolean(
      selPatchId != null || (activeTargetId && String(activeTargetId).startsWith('patch_'))
    );
    if (!drawPatches && !hasFocusedPatch) return;

    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const dpr = (engine.viewport && engine.viewport.dpr) || 1;
    const [ox0, oy0] = engine.worldToScreen(0, 0);
    const [ox1, oy1] = engine.worldToScreen(1, 0);
    const pxPerMm = Math.hypot(ox1 - ox0, oy1 - oy0) || 1;

    const colRemoved = readEdsToken('--change-removed', '--verdict-warn');
    const colAdded = readEdsToken('--change-added', '--verdict-pass');
    const colSelected = readEdsToken('--int-selected', '--accent') || (theme && theme.accent) || colAdded;
    const colAccentOn = readEdsToken('--accent-on', '--pcb-text') || (theme && theme.accentOn);
    const activeLayer = state.activeLayer || '';

    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';

    for (let i = 0; i < patches.length; i += 1) {
      const p = patches[i];
      if (!p) continue;
      const kind = String(p.kind || '').toLowerCase();
      if (kind !== 'shove_trace' && kind !== 'add_copper_strap') continue;
      const isFocused = Boolean(
        (activeTargetId && activeTargetId === ('patch_' + (p.patch_id || i))) ||
        (selPatchId != null && selPatchId === p.patch_id)
      );
      if (!drawPatches && !isFocused) continue;
      if (state.hidePassed && state.appliedPatchIds.has(p.patch_id) && !isFocused) continue;
      if (activeLayer && p.layer && !layerNamesMatch(p.layer, activeLayer)) continue;

      const isChecked = state.selectedPatchIds.has(p.patch_id) && !state.appliedPatchIds.has(p.patch_id);
      const isHovered = state.hoveredPatchId != null && state.hoveredPatchId === p.patch_id;
      const active = isChecked || isHovered || isFocused;
      const params = p.params && typeof p.params === 'object' ? p.params : {};
      const routes = Array.isArray(p.routes_mm)
        ? p.routes_mm
        : (Array.isArray(params.routes_mm) ? params.routes_mm : []);

      if (kind === 'shove_trace') {
        for (let rIdx = 0; rIdx < routes.length; rIdx += 1) {
          const r = routes[rIdx];
          if (!r || typeof r !== 'object') continue;
          const isPureFillBridge =
            Array.isArray(r.chamfers) &&
            r.chamfers.length > 0 &&
            Array.isArray(r.points) &&
            r.points.length === 2 &&
            Array.isArray(r.widths) &&
            r.widths.length === 1 &&
            Array.isArray(r.original) &&
            r.original.length >= 5 &&
            Math.abs(Number(r.widths[0]) - Number(r.original[4])) < 1e-4 &&
            ((Math.hypot(Number(r.points[0][0]) - Number(r.original[0]), Number(r.points[0][1]) - Number(r.original[1])) < 1e-3 &&
              Math.hypot(Number(r.points[1][0]) - Number(r.original[2]), Number(r.points[1][1]) - Number(r.original[3])) < 1e-3) ||
             (Math.hypot(Number(r.points[0][0]) - Number(r.original[2]), Number(r.points[0][1]) - Number(r.original[3])) < 1e-3 &&
              Math.hypot(Number(r.points[1][0]) - Number(r.original[0]), Number(r.points[1][1]) - Number(r.original[1])) < 1e-3));
          // 1) Dashed original trace (skip when Mode A pure-fill bridge keeps original trace intact)
          if (!isPureFillBridge && Array.isArray(r.original) && r.original.length >= 5) {
            const [sx, sy] = engine.worldToScreen(Number(r.original[0]), Number(r.original[1]));
            const [ex, ey] = engine.worldToScreen(Number(r.original[2]), Number(r.original[3]));
            const origW = Math.max(1.5, Number(r.original[4]) * pxPerMm * 0.65);
            ctx.save();
            ctx.globalAlpha = active ? 0.85 : 0.55;
            ctx.strokeStyle = colRemoved;
            ctx.lineWidth = Math.min(origW, 4);
            ctx.setLineDash([6, 4]);
            ctx.beginPath();
            ctx.moveTo(sx, sy);
            ctx.lineTo(ex, ey);
            ctx.stroke();
            ctx.restore();
          }
          // 2) Pad-boundary teardrop solid copper fill polygons (r.chamfers)
          if (Array.isArray(r.chamfers) && r.chamfers.length > 0) {
            for (let cIdx = 0; cIdx < r.chamfers.length; cIdx += 1) {
              const ring = r.chamfers[cIdx];
              if (!Array.isArray(ring) || ring.length < 3) continue;
              ctx.save();
              ctx.setLineDash([]);
              ctx.beginPath();
              for (let vIdx = 0; vIdx < ring.length; vIdx += 1) {
                const pt = ring[vIdx];
                if (!Array.isArray(pt) || pt.length < 2) continue;
                const [vx, vy] = engine.worldToScreen(Number(pt[0]), Number(pt[1]));
                if (vIdx === 0) ctx.moveTo(vx, vy);
                else ctx.lineTo(vx, vy);
              }
              ctx.closePath();
              ctx.globalAlpha = active ? 0.44 : 0.26;
              ctx.fillStyle = colAdded;
              ctx.fill();
              ctx.globalAlpha = active ? 0.96 : 0.78;
              ctx.strokeStyle = active ? colSelected : colAdded;
              ctx.lineWidth = active ? 2 : 1.5;
              ctx.stroke();
              ctx.restore();
            }
          }
          // 3) Solid shifted/widened corridor (skip drawing widened stroke when Mode A pure-fill bridge leaves original line unchanged)
          if (!isPureFillBridge && Array.isArray(r.points) && r.points.length >= 2 && Array.isArray(r.widths)) {
            for (let j = 0; j < r.widths.length; j += 1) {
              const a = r.points[j];
              const b = r.points[j + 1];
              if (!Array.isArray(a) || !Array.isArray(b)) continue;
              const [sx, sy] = engine.worldToScreen(Number(a[0]), Number(a[1]));
              const [ex, ey] = engine.worldToScreen(Number(b[0]), Number(b[1]));
              const wPx = Math.max(3, Number(r.widths[j]) * pxPerMm);
              ctx.save();
              ctx.setLineDash([]);
              ctx.globalAlpha = active ? 0.42 : 0.24;
              ctx.strokeStyle = colAdded;
              ctx.lineWidth = wPx;
              ctx.beginPath();
              ctx.moveTo(sx, sy);
              ctx.lineTo(ex, ey);
              ctx.stroke();

              ctx.globalAlpha = active ? 0.95 : 0.72;
              ctx.strokeStyle = active ? colSelected : colAdded;
              ctx.lineWidth = active ? 2 : 1.5;
              ctx.beginPath();
              ctx.moveTo(sx, sy);
              ctx.lineTo(ex, ey);
              ctx.stroke();
              ctx.restore();
            }
          }
        }
      } else if (kind === 'add_copper_strap') {
        const segs = [];
        const supports = [];
        for (let rIdx = 0; rIdx < routes.length; rIdx += 1) {
          const r = routes[rIdx];
          if (!r || typeof r !== 'object') continue;
          if (Array.isArray(r.support) && r.support.length >= 2) {
            supports.push([r.support[0], r.support[1]]);
          }
          if (Array.isArray(r.points) && r.points.length >= 2 && Array.isArray(r.widths)) {
            for (let j = 0; j < r.widths.length; j += 1) {
              segs.push([r.points[j], r.points[j + 1], Number(r.widths[j])]);
            }
          }
        }
        if (segs.length === 0 && Array.isArray(p.start_mm) && Array.isArray(p.end_mm)) {
          const wMm = Number(p.target_width_mm || params.target_width_mm || 0.5);
          segs.push([p.start_mm, p.end_mm, wMm]);
        }
        for (let sIdx = 0; sIdx < supports.length; sIdx += 1) {
          const [a, b] = supports[sIdx];
          const [sx, sy] = engine.worldToScreen(Number(a[0]), Number(a[1]));
          const [ex, ey] = engine.worldToScreen(Number(b[0]), Number(b[1]));
          ctx.save();
          ctx.globalAlpha = active ? 0.75 : 0.45;
          ctx.strokeStyle = colRemoved;
          ctx.lineWidth = 1.5;
          ctx.setLineDash([4, 3]);
          ctx.beginPath();
          ctx.moveTo(sx, sy);
          ctx.lineTo(ex, ey);
          ctx.stroke();
          ctx.restore();
        }
        for (let sIdx = 0; sIdx < segs.length; sIdx += 1) {
          const [a, b, wMm] = segs[sIdx];
          const [sx, sy] = engine.worldToScreen(Number(a[0]), Number(a[1]));
          const [ex, ey] = engine.worldToScreen(Number(b[0]), Number(b[1]));
          const wPx = Math.max(4, wMm * pxPerMm);
          ctx.save();
          ctx.setLineDash([]);
          ctx.globalAlpha = active ? 0.48 : 0.28;
          ctx.strokeStyle = colAdded;
          ctx.lineWidth = wPx;
          ctx.beginPath();
          ctx.moveTo(sx, sy);
          ctx.lineTo(ex, ey);
          ctx.stroke();

          ctx.globalAlpha = active ? 0.95 : 0.75;
          ctx.strokeStyle = active ? colSelected : colAdded;
          ctx.lineWidth = active ? 2 : 1.5;
          ctx.beginPath();
          ctx.moveTo(sx, sy);
          ctx.lineTo(ex, ey);
          ctx.stroke();

          ctx.fillStyle = active ? colSelected : colAdded;
          ctx.beginPath();
          ctx.arc(sx, sy, 3.2, 0, Math.PI * 2);
          ctx.arc(ex, ey, 3.2, 0, Math.PI * 2);
          ctx.fill();
          ctx.restore();
        }
      }

      if (active && Number.isFinite(Number(p.x_mm)) && Number.isFinite(Number(p.y_mm))) {
        const [lx, ly] = engine.worldToScreen(Number(p.x_mm), Number(p.y_mm));
        const hasFills = routes.some((r) => r && Array.isArray(r.chamfers) && r.chamfers.length > 0);
        const tag = kind === 'shove_trace'
          ? ('P' + (i + 1) + (hasFills ? ' 泪滴铺铜' : ' 偏心让位'))
          : ('P' + (i + 1) + ' 咽喉补铜');
        ctx.save();
        ctx.setLineDash([]);
        ctx.font = '600 11px "Microsoft YaHei", "Segoe UI", sans-serif';
        ctx.textBaseline = 'middle';
        ctx.textAlign = 'left';
        const padX = 5;
        const pillH = 16;
        const pillW = Math.ceil(ctx.measureText(tag).width + padX * 2);
        const pillX = lx + 8;
        const pillY = Math.max(2, ly - pillH - 6);
        ctx.fillStyle = colSelected;
        ctx.fillRect(pillX, pillY, pillW, pillH);
        ctx.fillStyle = colAccentOn;
        ctx.fillText(tag, pillX + padX, pillY + pillH / 2);
        ctx.restore();
      }
    }

    ctx.restore();
  }

  function isLayoutPitfallFinding(f) {
    if (!f || typeof f !== 'object') return false;
    const ruleId = String(f.rule_id || f.ruleId || f.id || f.rule || '').trim().toUpperCase();
    if (ruleId.startsWith('LAY_')) return true;
    const cat = String(f.category || '').trim().toLowerCase();
    return cat === 'layout_pitfall' || cat === 'layout';
  }

  function getSelectedLayoutFinding() {
    const sel = (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.getSelection === 'function')
      ? AppStore.getSelection('physics')
      : null;
    if (sel && sel.item && isLayoutPitfallFinding(sel.item)) {
      return sel.item;
    }
    const targetId = state.activeTarget && state.activeTarget.id ? String(state.activeTarget.id) : '';
    if (!targetId) return null;
    const findings = (state.analysis && Array.isArray(state.analysis.findings)) ? state.analysis.findings : [];
    for (let i = 0; i < findings.length; i += 1) {
      const f = findings[i];
      if (!isLayoutPitfallFinding(f)) continue;
      if (String(f.id || ('f_' + i)) === targetId || String(f.rule_id || '') === targetId) {
        return f;
      }
    }
    const auditFindings = (state.analysis && state.analysis.layout_audit && Array.isArray(state.analysis.layout_audit.findings))
      ? state.analysis.layout_audit.findings
      : [];
    for (let i = 0; i < auditFindings.length; i += 1) {
      const f = auditFindings[i];
      if (String(f.id || ('lay_' + i)) === targetId || String(f.rule_id || '') === targetId) {
        return f;
      }
    }
    return null;
  }

  function drawLayoutFindingOverlay(canvas, engine, theme) {
    if (!engine || !canvas) return;
    const f = getSelectedLayoutFinding();
    if (!f) return;
    const xMm = f.x_mm != null ? Number(f.x_mm) : NaN;
    const yMm = f.y_mm != null ? Number(f.y_mm) : NaN;
    if (!Number.isFinite(xMm) || !Number.isFinite(yMm)) return;
    if (state.activeLayer && f.layer && !layerNamesMatch(f.layer, state.activeLayer)) return;

    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const dpr = (engine.viewport && engine.viewport.dpr) || 1;
    const [sx, sy] = engine.worldToScreen(xMm, yMm);

    const sev = normalizeSeverity(f.severity_level || f.severity);
    const ringColor = sev === 'error'
      ? readEdsToken('--verdict-fail', '--accent')
      : sev === 'warn'
        ? readEdsToken('--verdict-warn', '--accent')
        : readEdsToken('--int-selected', '--accent') || (theme && theme.accent);
    const textOn = sev === 'error'
      ? readEdsToken('--verdict-fail-on', '--accent-on')
      : sev === 'warn'
        ? readEdsToken('--verdict-warn-on', '--accent-on')
        : readEdsToken('--accent-on', '--pcb-text') || (theme && theme.accentOn);

    ctx.save();
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    // Outer dashed indicator ring
    ctx.strokeStyle = ringColor;
    ctx.lineWidth = 2;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.arc(sx, sy, 16, 0, Math.PI * 2);
    ctx.stroke();

    // Inner solid crisp ring + crosshair ticks
    ctx.setLineDash([]);
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(sx, sy, 9.5, 0, Math.PI * 2);
    ctx.stroke();

    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(sx - 14, sy); ctx.lineTo(sx - 6, sy);
    ctx.moveTo(sx + 6, sy); ctx.lineTo(sx + 14, sy);
    ctx.moveTo(sx, sy - 14); ctx.lineTo(sx, sy - 6);
    ctx.moveTo(sx, sy + 6); ctx.lineTo(sx, sy + 14);
    ctx.stroke();

    // Crisp EDS label pill
    const badgeLabel = String(f.rule_id || f.rule || '布线复核');
    ctx.font = '600 11px "Microsoft YaHei", "Segoe UI", sans-serif';
    ctx.textBaseline = 'middle';
    ctx.textAlign = 'left';
    const padX = 6;
    const pillH = 18;
    const pillW = Math.ceil(ctx.measureText(badgeLabel).width + padX * 2);
    const pillX = sx + 18;
    const pillY = Math.max(4, sy - pillH - 4);
    ctx.fillStyle = ringColor;
    ctx.fillRect(pillX, pillY, pillW, pillH);
    ctx.fillStyle = textOn;
    ctx.fillText(badgeLabel, pillX + padX, pillY + pillH / 2);

    ctx.restore();
  }

  function renderHeatmap() {
    const canvas = $('heatmapCanvas');
    if (!canvas || !canvas.parentElement) return;
    const unloaded = !state.boardToken && !state.analysis;
    if (unloaded) renderPhysicsCanvasGuide('intro');
    if (!canvas.clientWidth || !canvas.clientHeight) return;
    const report = state.stitchReport;
    const drawer = $('stitchDrawer')?.classList.contains('show');
    const selectedMap = drawer && report && report.board_token === state.boardToken &&
      report.maps[$('stitchField').value];
    const m = selectedMap?.data ? selectedMap : null;
    const plan = drawer && state.stitchPlan?.board_token === state.boardToken
      ? state.stitchPlan : null;
    // A stitching map may display another net. Only offer a return for the rail view.
    const overlay = $('phyCanvasGuideOverlay');
    if (!unloaded && overlay) {
      const hide = Boolean(m || plan) || !overlay.classList.contains('is-net-empty');
      if (overlay.hidden !== hide) overlay.hidden = hide;
    }
    const thermal = m || getActiveHeatmap();
    const plot = m ? {hm:m, fieldArr:StitchCanvas.decode(m).values, unit:'mm',
      mode:m.kind, vmin:0,vmax:m.target_mm,colorRamp} : scalarPlot(thermal);
    const theme = getCanvasThemeTokens();
    const engine = getPcbCanvasEngine();
    const standard = typeof PhysicsPanel !== 'undefined' && PhysicsPanel.active();
    state.plotRect = renderPcbViewport(canvas, {
      layer: state.activeLayer, theme, target: state.activeTarget,
      highlights: standard ? PhysicsPanel.highlights(thermal) : buildPcbHighlightsFromState(thermal),
      plot: plot && { ...plot, visible: !m && state.showHeatmapOverlay && !(standard && drawer), contours: $('chkFieldContours').checked },
    });
    if (m && state.plotRect) {
      $('legendMin').textContent = '0 mm';
      $('legendMax').textContent = '阈值 ' + fmtNum(m.target_mm,2) + ' mm';
      StitchCanvas.draw(canvas, report, m, (x,y)=>engine.worldToScreen(x,y),
        plan, state.showHeatmapOverlay ? 0.72 : 0, engine.viewport.dpr);
      EpWatermark.applyToCanvas(canvas);
    } else if (state.plotRect) {
      drawRefinementBoxesOverlay(canvas, engine, theme);
      if (!standard || (PhysicsPanel.showPatches() && !drawer)) drawLinePatchGeometryOverlay(canvas, engine, theme);
      drawLayoutFindingOverlay(canvas, engine, theme);
      if (plan) {
        StitchCanvas.draw(canvas, null, null, (x,y)=>engine.worldToScreen(x,y), plan, 0, engine.viewport.dpr);
        EpWatermark.applyToCanvas(canvas);
      }
    }
    state.canvasPatchHitboxes = state.plotRect ? engine.getPatchHitboxes() : [];
    if (!state.plotRect) {
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = theme.text;
      ctx.font = '12px "Microsoft YaHei", "Segoe UI", sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      const msg = !thermal
        ? '点击「同步并检查」后，此处将展示 PCB 铜层与压降电流分布'
        : state.activeMode === 'temp_c' ? thermal.temp_c_null_reason || '请在高级选项中开启温升评估后重新检查'
          : '当前铜层无此分布数据';
      if (!unloaded) ctx.fillText(msg, engine.viewport.width / 2, engine.viewport.height / 2);
      // Keep the empty canvas watermarked even when the DOM guide replaces the caption.
      if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.stampCanvasTile === 'function') {
        EpWatermark.stampCanvasTile(ctx, engine.viewport.width, engine.viewport.height);
      }
      return;
    }
    if (!m && plot?.hasData && state.showHeatmapOverlay && typeof showPhysicsGuide === 'function') {
      showPhysicsGuide();
    }
  }

  const renderHeatmapCanvas = renderHeatmap;

  function canvasEventToCoords(ev) {
    return samplePcbViewport(state.plotRect, ev);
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
      const selectable = isPatchSelectable(p);
      const statusLabel = hb.applied
        ? '已应用'
        : (hb.checked ? '已选待应用' : (selectable ? '待选建议' : '仅手动参考'));
      const benefit = p.explanation || p.description || (
        state.whatIfResult && state.whatIfResult.delta && state.whatIfResult.delta.max_drop_mv != null
          ? '虚拟试算预计总压降变化 ' + fmtNum(state.whatIfResult.delta.max_drop_mv, 2) + ' mV'
          : '点击可直接定位并在右侧改板建议列表高亮'
      );
      const actionHint = !hb.applied && !hb.checked && selectable
        ? '<div class="canvas-tooltip-meta" style="margin-top:3px;">此为建议新增修改点（非板上已有过孔），可在右侧「改板建议」勾选后一键应用</div>'
        : '';
      const spec = (typeof isLinePatch === 'function' && isLinePatch(p) && typeof formatLinePatchSpec === 'function')
        ? ' · ' + formatLinePatchSpec(p)
        : (p.hole_mil && p.diameter_mil
          ? ' · 孔/盘 ' + fmtNum(p.hole_mil, 1) + '/' + fmtNum(p.diameter_mil, 1) + ' mil'
          : '');
      tip.innerHTML =
        '<div class="canvas-tooltip-title">P' + (hb.idx + 1) + ' · ' + escapeHtml(kindLabel) + ' [' + escapeHtml(statusLabel) + ']</div>' +
        '<div class="canvas-tooltip-meta">' + escapeHtml(p.net || '') + ' @ (' + hb.xMm.toFixed(2) + ', ' + hb.yMm.toFixed(2) + ') mm' + escapeHtml(spec) + '</div>' +
        '<div style="margin-top:3px;">' + escapeHtml(benefit) + '</div>' +
        actionHint;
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

