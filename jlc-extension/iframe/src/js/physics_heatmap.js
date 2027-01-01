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
    if (state.offlineDemo) return null;
    if (state.analysisRun || state.analysisProgress || state.boardDirty) return null;
    const s = state.analysis.summary || {};
    const provCond = (state.analysis.provenance && state.analysis.provenance.conditions) || {};
    const snap = state.analysis.__solvedInputs || null;
    const edited = Boolean(state.paramsEditedSinceSolve);
    const numOf = (val) => (val != null && val !== '' && Number.isFinite(Number(val)) ? Number(val) : null);

    const netSel = typeof $ === 'function' ? $('railSelect') : null;
    if (snap && snap.net && netSel && netSel.value && String(netSel.value) !== String(snap.net)) {
      return '参数已修改，需重算';
    }

    const vEl = typeof $ === 'function' ? $('inputVoltage') : null;
    if (vEl && vEl.value !== undefined) {
      const rawV = String(vEl.value == null ? '' : vEl.value).trim();
      const solvedV = snap && snap.voltageV != null
        ? Number(snap.voltageV)
        : (numOf(provCond.voltage_v) ?? numOf(s.voltage_v) ?? numOf(s.nominal_voltage_v));
      if (solvedV != null) {
        if (rawV === '') {
          if (snap || edited) return '参数已修改，需重算';
        } else {
          const curV = Number(rawV);
          if (!Number.isFinite(curV) || Math.abs(curV - solvedV) > 1e-4) {
            return '参数已修改，需重算';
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
          return '参数已修改，需重算';
        }
      } else {
        const curI = Number(rawI);
        if (!Number.isFinite(curI)) {
          return '参数已修改，需重算';
        }
        if ((snap || edited) && solvedNorm) {
          return '参数已修改，需重算';
        }
        if (!solvedNorm && solvedI != null && Math.abs(curI - solvedI) > 1e-4) {
          return '参数已修改，需重算';
        }
        if (!solvedNorm && snap?.currentPurpose && typeof isCopperStressCurrent === 'function' &&
            isCopperStressCurrent(s.net, curI) !== (snap.currentPurpose === 'copper_stress')) {
          return '参数已修改，需重算';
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
            return '参数已修改，需重算';
          }
        } else {
          const curAmb = Number(rawAmb);
          if (!Number.isFinite(curAmb) || Math.abs(curAmb - solvedAmb) > 1e-4) {
            return '参数已修改，需重算';
          }
        }
      }
    }

    if (snap) {
      const dxEl = typeof $ === 'function' ? $('dxSelect') : null;
      if (dxEl && dxEl.value && snap.dxMm != null) {
        const curDx = Number(dxEl.value);
        if (Number.isFinite(curDx) && Math.abs(curDx - Number(snap.dxMm)) > 1e-4) {
          return '参数已修改，需重算';
        }
      }
      const cplEl = typeof $ === 'function' ? $('chkCoupled') : null;
      if (cplEl && typeof cplEl.checked === 'boolean' && snap.coupled !== undefined && Boolean(cplEl.checked) !== Boolean(snap.coupled)) {
        return '参数已修改，需重算';
      }
      const loopEl = typeof $ === 'function' ? $('chkLoopGnd') : null;
      if (loopEl && typeof loopEl.checked === 'boolean' && snap.includeLoopGnd !== undefined && Boolean(loopEl.checked) !== Boolean(snap.includeLoopGnd)) {
        return '参数已修改，需重算';
      }
      const roiEl = typeof $ === 'function' ? $('chkRoiZoom') : null;
      if (roiEl && typeof roiEl.checked === 'boolean' && snap.roiZoom !== undefined && Boolean(roiEl.checked) !== Boolean(snap.roiZoom)) {
        return '参数已修改，需重算';
      }
      if (snap.deviceThermalSig !== undefined && typeof getDeviceThermalOverridesSignature === 'function' &&
          getDeviceThermalOverridesSignature() !== snap.deviceThermalSig) {
        return '参数已修改，需重算';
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
        baseline: null, incomparable: false,
        missingReason: null, subtext: progress.stopped ? '已停止剩余子项' :
          progress.current_detail_zh || progress.current_label_zh || '正在求解',
      };
    }
    el.outerHTML = EDS.MetricAtom(Object.assign({ id: elId, compact: true }, opts));
  }

  function renderDcBaselineBar(dcCmp, hasAnalysis) {
    const bar = $('dcBaselineBar');
    if (!bar) return;
    if (!dcCmp || !dcCmp.baseline) {
      bar.hidden = true;
      bar.classList.remove('is-incomparable');
      return;
    }
    const fmt = typeof formatDcBaselineSummary === 'function'
      ? formatDcBaselineSummary(dcCmp.baseline)
      : { shortText: '基准已固定', fullTooltip: '' };
    const sumEl = $('dcBaselineSummary');
    if (sumEl) {
      sumEl.textContent = fmt.shortText;
      sumEl.title = fmt.fullTooltip;
    }
    const warnEl = $('dcBaselineWarn');
    if (warnEl) {
      warnEl.hidden = !dcCmp.incomparable;
      warnEl.textContent = dcCmp.incomparable ? '不可直接比较' : '';
      warnEl.title = dcCmp.reason || '范围、版本或工况不一致';
    }
    const repinBtn = $('btnDcBaselineRepin');
    if (repinBtn) {
      repinBtn.hidden = !(dcCmp.incomparable && hasAnalysis && !state.analysisRun);
    }
    bar.classList.toggle('is-incomparable', Boolean(dcCmp.incomparable));
    bar.hidden = false;
  }

  function renderKpis() {
    const hasAnalysis = Boolean(state.analysis);
    if (typeof syncDcBaselineButton === 'function') syncDcBaselineButton();
    const dcCmp = typeof getDcBaselineComparison === 'function'
      ? getDcBaselineComparison(hasAnalysis ? state.analysis : null)
      : null;
    renderDcBaselineBar(dcCmp, hasAnalysis);
    const s = (state.analysis && state.analysis.summary) || {};
    const paramStale = syncPhysicsParamStaleTag();
    const boardStale = Boolean(state.boardDirty && hasAnalysis);
    const effectiveStale = boardStale ? '画布已变更（上次结果）' : paramStale;
    const waitingEl = $('phyKpiWaiting');
    const showWaiting = !hasAnalysis && !state.analysisProgress && !state.analysisRun && !state.boardDirty;
    if (waitingEl) waitingEl.hidden = !showWaiting;
    const dirty = $('dirtyTag');
    if (dirty) {
      dirty.classList.toggle('show', Boolean(state.boardDirty));
      dirty.textContent = hasAnalysis ? '画布已变更，以下为上次结果。' : '画布已变更，请重新同步。';
    }
    const prov = buildActiveProvenance('net');
    const boardProv = buildActiveProvenance('board');

    const compactSumEl = typeof $ === 'function' ? $('phyKpiCompactSummary') : null;
    if (!hasAnalysis) {
      const waiting = '同步并检查后生成';
      mountMetricCard('kpiCardDrop', { metricKey: 'max_drop_mv', termKey: 'ir_drop', label: '最大压降', unit: 'mV', value: null, showMissingUnit: true, missingReason: waiting });
      mountMetricCard('kpiCardJ', { metricKey: 'peak_j_a_per_mm2', termKey: 'j_mag', label: '峰值电流密度 |J|', unit: 'A/mm²', value: null, showMissingUnit: true, missingReason: waiting });
      mountMetricCard('kpiCardTmax', { metricKey: 'peak_temp_c', termKey: 'tmax', label: '最高温度 Tmax', unit: '°C', value: null, showMissingUnit: true, missingReason: waiting });
      mountMetricCard('kpiCardDeltaT', { metricKey: 'peak_temp_rise_c', termKey: 'delta_t', label: '铜皮/走线场最大温升 ΔT', unit: 'K', kind: 'delta', value: null, showMissingUnit: true, title: '2.5D 电热场（不含单孔绝热保守估算）', missingReason: waiting });
      if (compactSumEl) {
        compactSumEl.textContent = state.boardDirty ? '画布已变更，请重新同步。' : showWaiting ? '同步并检查后显示计算结果。' : state.analysisProgress?.stopped ? '检查已停止' : '正在检查…';
      }
      for (const bid of ['tabCntVias', 'tabCntSplits', 'tabCntPatches']) {
        const b = $(bid);
        if (b) b.style.display = 'none';
      }
      return;
    }

    // 1. Max IR Drop
    const trial = s.precheck?.trial_label_zh;
    const trialTag = trial ? trial + ' · ' : '';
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
    const dcIncomp = Boolean(dcCmp && dcCmp.incomparable);
    mountMetricCard('kpiCardDrop', {
      metricKey: 'max_drop_mv', termKey: 'ir_drop',
      label: trial ? '试算最大压降' : '正极最大压降',
      unit: 'mV',
      digits: 3,
      value: drop,
      baseline: dcCmp ? dcCmp.drop : null,
      incomparable: dcIncomp,
      severity: dropSev,
      stale: paramStale,
      subtext: (drop == null ? '无数据' : ((dropPct != null ? fmtNum(dropPct, 2) + '% · 警告/错误 ' + dropWarn + '%/' + dropFail + '% · ' : '警告/错误 90/150 mV · ') + (dropSev === 'fail' ? '压降过大' : dropSev === 'warn' ? '略偏大' : '正常') + loopPart)),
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
      baseline: dcCmp ? dcCmp.j : null,
      incomparable: dcIncomp,
      severity: jSev,
      stale: paramStale,
      subtext: (j == null ? '无数据' : '警告/错误 ' + jWarnLim + '/' + jErrLim + ' A/mm²'),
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
    const maxTjRaw = state.analysis?.max_junction_temp_c ?? s.max_junction_temp_c ?? state.analysis?.electro_thermal?.max_junction_temp_c;
    const maxTj = maxTjRaw != null && Number.isFinite(Number(maxTjRaw)) ? Number(maxTjRaw) : null;
    const djOverDevs = (Array.isArray(state.analysis?.device_junctions) ? state.analysis.device_junctions
      : (Array.isArray(s.device_junctions) ? s.device_junctions
        : (Array.isArray(state.analysis?.electro_thermal?.device_junctions) ? state.analysis.electro_thermal.device_junctions : [])))
      .filter((d) => d && d.over_temp);
    const rawOverDevs = Array.isArray(state.analysis?.over_temp_devices) && state.analysis.over_temp_devices.length
      ? state.analysis.over_temp_devices
      : (Array.isArray(s.over_temp_devices) && s.over_temp_devices.length ? s.over_temp_devices : djOverDevs);
    const overTempRefs = rawOverDevs.map((d) => typeof d === 'string' ? d : (d?.refdes || '')).filter(Boolean);
    const hasTjOverTemp = overTempRefs.length > 0;
    const tSev = t == null
      ? (hasTjOverTemp ? 'fail' : null)
      : ((runaway || hasTjOverTemp || t >= tempFail) ? 'fail' : (t >= tempWarn ? 'warn' : 'pass'));
    const dtSev = rise == null ? null : ((runaway || rise >= riseFail) ? 'fail' : (rise >= riseWarn ? 'warn' : 'pass'));
    const viaPeak = summarizeViaIpcTempRise(state.analysis);
    const viaScopeNote = viaPeak && viaPeak.rise > 0
      ? (' · 单孔绝热估算峰值 +' + EDS.reading(viaPeak.rise, 2) + ' K (' + viaPeak.id + '，孤立绝热模型不含于场温升)')
      : ' · 不含单孔绝热保守估算';
    const dtTitle = '总览温升由 2.5D 板级铜皮/走线电热耦合场求解（含铺铜横向导热与自然对流散热），不含「过孔载流」中的单孔孤立绝热保守估算' +
      (viaPeak && viaPeak.rise > 0 ? ('；当前网络单孔绝热估算峰值 +' + EDS.reading(viaPeak.rise, 2) + ' K (' + viaPeak.id + ')') : '');
    const tjNote = hasTjOverTemp
      ? (' · 结温超限: ' + overTempRefs.slice(0, 3).join(', ') + (maxTj != null ? ' (Tj ' + fmtNum(maxTj, 1) + ' °C)' : ''))
      : (maxTj != null ? (' · 最高结温 Tj ' + fmtNum(maxTj, 1) + ' °C') : '');

    mountMetricCard('kpiCardTmax', {
      metricKey: 'peak_temp_c', termKey: 'tmax',
      label: trial ? '试算最高板温 Tmax' : '最高板温 Tmax',
      unit: '°C',
      digits: 1,
      value: t,
      baseline: dcCmp ? dcCmp.tmax : null,
      incomparable: dcIncomp,
      displayValue: t == null ? (coupledRequested ? '未生成' : '未开启') : undefined,
      severity: tSev,
      stale: paramStale,
      subtext: trialTag + (t == null ? (hasTjOverTemp ? tjNote.slice(3) : nullReason) : ((runaway ? '热失控风险' : '2.5D 铜皮场 · 警告/错误 ' + tempWarn + '/' + tempFail + ' °C') + tjNote)),
      missingReason: nullReason,
      provenance: prov,
    });

    mountMetricCard('kpiCardDeltaT', {
      metricKey: 'peak_temp_rise_c', termKey: 'delta_t',
      label: trial ? '试算最大温升 ΔT' : '铜皮/走线场最大温升 ΔT',
      unit: 'K',
      kind: 'delta',
      digits: 2,
      value: rise,
      baseline: dcCmp ? dcCmp.dt : null,
      incomparable: dcIncomp,
      displayValue: rise == null ? (coupledRequested ? '未生成' : '未开启') : undefined,
      severity: dtSev,
      stale: paramStale,
      title: dtTitle,
      subtext: trialTag + (rise == null ? nullReason : ('2.5D 电热场 · 环境 ' + amb.toFixed(0) + ' °C · 警告/错误 ' + riseWarn + '/' + riseFail + ' K' + viaScopeNote)),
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
      const compactDelta = (metricKey, val, baseVal, unit, digits) => (
        dcCmp && !dcIncomp && val != null && baseVal != null && Number.isFinite(Number(val)) && Number.isFinite(Number(baseVal))
          ? (' ' + EDS.QualityDelta(metricKey, Number(val) - Number(baseVal), unit, digits))
          : ''
      );
      const incompChip = dcIncomp
        ? ' <span class="eds-ma-chip chip-incomparable" title="' + escapeHtml(dcCmp.reason || '范围、版本或工况不一致') + '">不可直接比较</span>'
        : '';
      compactSumEl.innerHTML =
        staleTag + netTag + escapeHtml(trialTag) +
        '压降 <strong class="' + sevCls(dropSev).trim() + '">' + escapeHtml(dropVal) + '</strong>' +
        compactDelta('max_drop_mv', drop, dcCmp && dcCmp.drop, 'mV', 1) + ' · ' +
        '|J| <strong class="' + sevCls(jSev).trim() + '">' + escapeHtml(jVal) + '</strong>' +
        compactDelta('peak_j_a_per_mm2', j, dcCmp && dcCmp.j, 'A/mm²', 1) + ' · ' +
        'Tmax <strong class="' + sevCls(tSev).trim() + '">' + escapeHtml(tVal) + '</strong>' +
        compactDelta('peak_temp_c', t, dcCmp && dcCmp.tmax, '°C', 1) + ' · ' +
        'ΔT <strong class="' + sevCls(dtSev).trim() + '">' + escapeHtml(dtVal) + '</strong>' +
        compactDelta('peak_temp_rise_c', rise, dcCmp && dcCmp.dt, 'K', 1) +
        incompChip;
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
    AppStore.patchCanvas({ userPickedLayerNet: pickedNet, activeLayer: layer }, { silent: true });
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

  function physicsCanvasGuideSignature() {
    const isStd = typeof PhysicsPanel !== 'undefined' && typeof PhysicsPanel.standard === 'function' && PhysicsPanel.standard();
    const snap = typeof EngineController !== 'undefined' && typeof EngineController.getReadinessSnapshot === 'function'
      ? EngineController.getReadinessSnapshot()
      : null;
    if (!isStd) return 'adv';
    return [
      'std',
      snap ? snap.phase : (state.connected ? 'READY' : 'UNAVAILABLE'),
      snap ? (snap.ready ? '1' : '0') : (state.connected ? '1' : '0'),
      state.connected ? '1' : '0',
      snap ? snap.reason : (state.engineBlockReason || ''),
      snap ? snap.origin : '',
      snap ? (snap.hasBootstrapper ? '1' : '0') : '0',
      snap ? snap.bundledWheelName : '',
      snap ? snap.engineVersion : (state.engineDisplayVersion || state.engineVersion || ''),
      state.boardToken || '',
      state.filename || '',
    ].join('|');
  }

  function renderPhysicsCanvasGuide(mode, primary) {
    let overlay = $('phyCanvasGuideOverlay');
    if (!mode) {
      if (overlay) {
        overlay.hidden = true;
        overlay.className = 'phy-canvas-guide';
        delete overlay.dataset.guideSignature;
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
    const empty = mode === 'empty';
    const nextSig = empty ? ('empty|' + String(primary || '')) : physicsCanvasGuideSignature();
    if (mode === 'intro' && overlay.querySelector('.phy-guide-card') && overlay.dataset.guideSignature === nextSig) {
      if (typeof EDS !== 'undefined' && EDS && typeof EDS.syncBoardLoadActions === 'function') {
        EDS.syncBoardLoadActions(overlay);
      }
      return;
    }
    overlay.dataset.guideSignature = nextSig;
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

  function refreshPhysicsCanvasGuide() {
    const overlay = $('phyCanvasGuideOverlay');
    if (!overlay || overlay.hidden || overlay.classList.contains('is-net-empty')) return;
    if (!state.boardToken && !state.analysis) {
      renderPhysicsCanvasGuide('intro');
    }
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
      AppStore.patchCanvas({ activeLayer: primary || layers[0] }, { silent: true });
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
    const wrap = $('modeTabs');
    if (wrap) {
      for (const b of wrap.querySelectorAll('.tab')) {
        b.classList.toggle('active', b.getAttribute('data-mode') === state.activeMode);
      }
    }
    const lockLbl = $('lblLockTempScale');
    if (lockLbl) lockLbl.hidden = state.activeMode !== 'temp_c';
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

  let physicsSearchCtrl = null;
  /** @type {{ kind: string, name: string, boardToken: string } | null} */
  let physicsSearchHighlight = null;

  function clearPhysicsSearchHighlight() {
    if (!physicsSearchHighlight) return;
    physicsSearchHighlight = null;
    _cachedHighlightsSig = null;
  }

  function getPhysicsSearchController() {
    if (physicsSearchCtrl) return physicsSearchCtrl;
    const api = (typeof EDS !== 'undefined' && EDS && EDS.CanvasSearch)
      || (typeof globalThis !== 'undefined' && globalThis.__EDS_CANVAS_SEARCH__)
      || null;
    if (!api || typeof api.create !== 'function') return null;
    physicsSearchCtrl = api.create({
      id: 'phyCanvasSearch',
      getTrigger: () => (typeof $ === 'function' ? $('btnCanvasSearch') : null),
      getEngine: () => (typeof getPcbCanvasEngine === 'function' ? getPcbCanvasEngine() : null),
      onSelect: (item) => {
        if (!item) return;
        const engine = typeof getPcbCanvasEngine === 'function' ? getPcbCanvasEngine() : null;
        physicsSearchHighlight = {
          kind: item.kind,
          name: item.name,
          boardToken: state.boardToken || '',
        };
        _cachedHighlightsSig = null;
        if (engine && typeof engine.setHighlights === 'function') {
          engine.setHighlights(buildPcbHighlightsFromState(typeof getActiveHeatmap === 'function' ? getActiveHeatmap() : null));
        }
        focusPcbCanvasAt(item.xMm, item.yMm, item.spanMm);
      },
    });
    return physicsSearchCtrl;
  }

  function openPhysicsCanvasSearch() {
    const ctrl = getPhysicsSearchController();
    if (ctrl) ctrl.open();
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
    AppStore.patchCanvas({ showHeatmapOverlay: Boolean(visible) }, { silent: true });
    const engine = getPcbCanvasEngine();
    if (engine) engine.setOverlayVisible(state.showHeatmapOverlay);
    scheduleHeatmapRender();
  }

  function setPcbHighlightCategory(category, enabled) {
    const engine = getPcbCanvasEngine();
    if (engine) engine.setHighlightEnabled(category, Boolean(enabled));
    scheduleHeatmapRender();
  }

  let _cachedHighlightsSig = null;
  let _cachedHighlightsVal = null;
  let _cachedHighlightsAnalysis = null;
  let _cachedHighlightsJoint = null;
  let _cachedHighlightsSel = null;
  let _cachedHighlightsTarget = null;

  function _setDigest(setObj) {
    if (!setObj || typeof setObj.size !== 'number') return '';
    if (setObj.size === 0) return '0';
    let out = String(setObj.size);
    for (const v of setObj) out += ',' + v;
    return out;
  }

  function buildPcbHighlightsFromState(hm) {
    const sel = (typeof AppStore !== 'undefined' && AppStore)
      ? (typeof AppStore.getSelection === 'function'
          ? AppStore.getSelection('physics')
          : (AppStore.selection && AppStore.selection.ws === 'physics' ? AppStore.selection : null))
      : null;
    const layerName = (hm && hm.layer) || state.activeLayer || '';
    const showSplits = typeof PhysicsPanel === 'undefined' || PhysicsPanel.showSplits();
    const showPatches = state.showPatchOverlay && (typeof PhysicsPanel === 'undefined' || PhysicsPanel.showPatches());
    const limits = state.hidePassed && typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : null;
    const widenOn = typeof traceWideningEnabled === 'function' ? Boolean(traceWideningEnabled()) : true;
    const edaOn = typeof hasEda === 'function' ? Boolean(hasEda()) : false;
    const sig = [
      layerName,
      state.boardToken || '',
      state.hidePassed ? '1' : '0',
      showSplits ? '1' : '0',
      showPatches ? '1' : '0',
      widenOn ? '1' : '0',
      edaOn ? '1' : '0',
      limits ? (String(limits.jWarnAMm2 ?? '') + '/' + String(limits.jErrorAMm2 ?? '')) : '',
      state.hoveredPatchId == null ? '' : String(state.hoveredPatchId),
      state.hoveredComponentRef || '',
      physicsSearchHighlight && physicsSearchHighlight.boardToken === (state.boardToken || '')
        ? (physicsSearchHighlight.kind + ':' + physicsSearchHighlight.name)
        : '',
      _setDigest(state.selectedPatchIds),
      _setDigest(state.appliedPatchIds),
    ].join('|');
    if (
      _cachedHighlightsVal
      && sig === _cachedHighlightsSig
      && _cachedHighlightsAnalysis === state.analysis
      && _cachedHighlightsJoint === state.jointSynthesisResult
      && _cachedHighlightsSel === sel
      && _cachedHighlightsTarget === state.activeTarget
    ) {
      return _cachedHighlightsVal;
    }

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

    // 1. Hotspots -> modifiedPoints
    const hotspots = (state.analysis && state.analysis.hotspots) || [];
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
    if (state.activeMode === 'temp_c' && state.analysis) {
      const djOver = (Array.isArray(state.analysis.device_junctions) ? state.analysis.device_junctions
        : (Array.isArray(state.analysis.summary?.device_junctions) ? state.analysis.summary.device_junctions
          : (Array.isArray(state.analysis.electro_thermal?.device_junctions) ? state.analysis.electro_thermal.device_junctions : [])))
        .filter((d) => d && d.over_temp);
      const otList = Array.isArray(state.analysis.over_temp_devices) && state.analysis.over_temp_devices.length
        ? state.analysis.over_temp_devices
        : (Array.isArray(state.analysis.summary?.over_temp_devices) && state.analysis.summary.over_temp_devices.length
          ? state.analysis.summary.over_temp_devices
          : djOver);
      for (const d of otList) {
        const ref = typeof d === 'string' ? d : (d && d.refdes);
        if (ref) addComp(ref);
      }
    }
    if (netSeen.size === 0 && state.analysis && state.analysis.summary && state.analysis.summary.net) {
      addNet(state.analysis.summary.net);
    }
    if (physicsSearchHighlight && physicsSearchHighlight.boardToken === (state.boardToken || '')) {
      if (physicsSearchHighlight.kind === 'component') {
        const ref = String(physicsSearchHighlight.name || '').trim();
        if (ref) {
          const existing = components.find((c) => c && c.ref === ref);
          if (existing) {
            existing.active = true;
          } else {
            compSeen.add(ref);
            components.push({ ref, label: ref, active: true, priority: 10 });
          }
        }
      } else if (physicsSearchHighlight.kind === 'net') {
        addNet(physicsSearchHighlight.name);
      }
    }

    const result = Object.freeze({ modifiedPoints, components, copperNets, copperSegments, vias });
    _cachedHighlightsSig = sig;
    _cachedHighlightsVal = result;
    _cachedHighlightsAnalysis = state.analysis;
    _cachedHighlightsJoint = state.jointSynthesisResult;
    _cachedHighlightsSel = sel;
    _cachedHighlightsTarget = state.activeTarget;
    return result;
  }

  function resolveHotspotTempC(hs) {
    if (!hs || typeof hs !== 'object') return null;
    if (hs.temp_c != null && Number.isFinite(Number(hs.temp_c))) return Number(hs.temp_c);
    if (hs.temperature_c != null && Number.isFinite(Number(hs.temperature_c))) return Number(hs.temperature_c);
    const heatmaps = state.analysis && Array.isArray(state.analysis.heatmaps) ? state.analysis.heatmaps : null;
    if (!heatmaps || !heatmaps.length) return null;
    const hm = (hs.layer ? heatmaps.find((h) => h && h.layer === hs.layer) : null) || getActiveHeatmap();
    if (!hm || !Array.isArray(hm.temp_c) || !(hm.nx > 0) || !(hm.ny > 0) || !(hm.dx_mm > 0) || !Array.isArray(hm.origin_mm)) {
      return null;
    }
    const xMm = Number(hs.x_mm);
    const yMm = Number(hs.y_mm);
    if (!Number.isFinite(xMm) || !Number.isFinite(yMm)) return null;
    const ox = Number(hm.origin_mm[0]);
    const oy = Number(hm.origin_mm[1]);
    const dx = Number(hm.dx_mm);
    const dy = Number(hm.dy_mm || hm.dx_mm);
    if (!Number.isFinite(ox) || !Number.isFinite(oy) || !(dx > 0) || !(dy > 0)) return null;
    if (typeof PcbCanvasEngine !== 'undefined' && PcbCanvasEngine && typeof PcbCanvasEngine.sampleScalar === 'function') {
      const sampled = PcbCanvasEngine.sampleScalar(hm.temp_c, hm.nx, hm.ny, (xMm - ox) / dx - 0.5, (yMm - oy) / dy - 0.5);
      if (Number.isFinite(sampled)) return sampled;
    }
    const gx = Math.max(0, Math.min(hm.nx - 1, Math.floor((xMm - ox) / dx)));
    const gy = Math.max(0, Math.min(hm.ny - 1, Math.floor((yMm - oy) / dy)));
    const val = hm.temp_c[gy * hm.nx + gx];
    return Number.isFinite(val) ? Number(val) : null;
  }

  let phyScaleCtrl = null;
  function getPhysicsScaleController() {
    if (phyScaleCtrl) return phyScaleCtrl;
    if (typeof CanvasScaleController === 'undefined' || !CanvasScaleController) return null;
    phyScaleCtrl = CanvasScaleController.create({
      id: 'phyScale',
      getTrigger: () => (typeof $ === 'function' ? $('btnPhyScale') : null),
      getLegendGrad: () => {
        const bar = typeof $ === 'function' ? $('dropScale') : null;
        return bar && typeof bar.querySelector === 'function' ? bar.querySelector('.legend-grad') : null;
      },
      defaultOpacity: 0.58,
      onChange: () => {
        if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
        else renderHeatmap();
      },
    });
    return phyScaleCtrl;
  }

  /** @type {WeakMap<object, { length: number, vmin: number, vmax: number, hasData: boolean }>} */
  const fieldBoundsCache = new WeakMap();

  /** @type {WeakMap<object, { length: number, arrays: Array<ArrayLike<number> | null>, lengths: number[], vmin: number, vmax: number, hasData: boolean }>} */
  const lockedTempBoundsCache = new WeakMap();

  /**
   * Compute and cache finite min/max bounds for a scalar array reference.
   * @param {ArrayLike<number>} arr
   */
  function getFieldBounds(arr) {
    const cached = fieldBoundsCache.get(arr);
    if (cached && cached.length === arr.length) return cached;
    let vmin = Infinity, vmax = -Infinity;
    for (let i = 0; i < arr.length; i += 1) {
      const v = arr[i];
      if (!Number.isFinite(v)) continue;
      if (v < vmin) vmin = v;
      if (v > vmax) vmax = v;
    }
    const stats = { length: arr.length, vmin, vmax, hasData: Number.isFinite(vmin) };
    fieldBoundsCache.set(arr, stats);
    return stats;
  }

  /**
   * Compute and cache locked cross-layer temp_c bounds per heatmaps array reference.
   * @param {Array<{ temp_c?: unknown } | null | undefined>} heatmaps
   */
  function getLockedTempBounds(heatmaps) {
    const n = heatmaps.length;
    const cached = lockedTempBoundsCache.get(heatmaps);
    if (cached && cached.length === n) {
      let valid = true;
      for (let i = 0; i < n; i += 1) {
        const otherHm = heatmaps[i];
        const arr = otherHm && Array.isArray(otherHm.temp_c) ? otherHm.temp_c : null;
        if (cached.arrays[i] !== arr || (arr ? arr.length : -1) !== cached.lengths[i]) {
          valid = false;
          break;
        }
      }
      if (valid) return cached;
    }
    const arrays = new Array(n);
    const lengths = new Array(n);
    let vmin = Infinity, vmax = -Infinity;
    for (let i = 0; i < n; i += 1) {
      const otherHm = heatmaps[i];
      const arr = otherHm && Array.isArray(otherHm.temp_c) ? otherHm.temp_c : null;
      arrays[i] = arr;
      lengths[i] = arr ? arr.length : -1;
      if (!arr) continue;
      const stats = getFieldBounds(arr);
      if (stats.hasData) {
        if (stats.vmin < vmin) vmin = stats.vmin;
        if (stats.vmax > vmax) vmax = stats.vmax;
      }
    }
    const entry = { length: n, arrays, lengths, vmin, vmax, hasData: Number.isFinite(vmin) };
    lockedTempBoundsCache.set(heatmaps, entry);
    return entry;
  }

  function scalarPlot(hm) {
    const mode = state.activeMode;
    const lockLbl = typeof $ === 'function' ? $('lblLockTempScale') : null;
    const hideLock = mode !== 'temp_c';
    if (lockLbl && lockLbl.hidden !== hideLock) lockLbl.hidden = hideLock;
    const lockEl = /** @type {(HTMLInputElement & {_tempScaleBound?: boolean}) | null} */ (
      typeof $ === 'function' ? $('chkLockTempScale') : null
    );
    if (lockEl && !lockEl._tempScaleBound && typeof lockEl.addEventListener === 'function') {
      lockEl._tempScaleBound = true;
      lockEl.addEventListener('change', () => {
        if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
        else renderHeatmap();
      });
    }
    const scaleCtrl = getPhysicsScaleController();
    const modeState = scaleCtrl ? scaleCtrl.getState(mode) : null;
    const isManualRange = Boolean(modeState && modeState.rangeMode === 'manual');
    if (lockEl && lockEl.disabled !== isManualRange) lockEl.disabled = isManualRange;
    const fieldArr = hm && hm[mode];
    const minEl = $('legendMin');
    const maxEl = $('legendMax');
    if (!Array.isArray(fieldArr)) {
      const emptyText = hm ? '--' : '0';
      if (minEl && minEl.textContent !== emptyText) minEl.textContent = emptyText;
      if (maxEl && maxEl.textContent !== emptyText) maxEl.textContent = emptyText;
      return null;
    }
    const fieldBounds = getFieldBounds(fieldArr);
    let vmin = fieldBounds.vmin;
    let vmax = fieldBounds.vmax;
    const hasData = fieldBounds.hasData;
    if (hasData && mode === 'temp_c' && (!modeState || modeState.rangeMode === 'auto') &&
        (!lockEl || lockEl.checked) &&
        state.analysis && Array.isArray(state.analysis.heatmaps)) {
      const locked = getLockedTempBounds(state.analysis.heatmaps);
      if (locked.hasData) {
        if (locked.vmin < vmin) vmin = locked.vmin;
        if (locked.vmax > vmax) vmax = locked.vmax;
      }
    }
    if (!hasData) { vmin = 0; vmax = 1; }
    const unit = mode === 'drop_mv' ? 'mV' : mode === 'j_a_mm2' ? 'A/mm²' : '°C';
    const resolved = scaleCtrl
      ? scaleCtrl.resolve({ mode, fieldArr, rawMin: vmin, rawMax: vmax, hasData, unit, defaultOpacity: 0.58 })
      : null;
    const effMin = resolved ? resolved.vmin : vmin;
    const effMax = resolved ? resolved.vmax : vmax;
    const effOpacity = resolved ? resolved.opacity : 0.58;
    const effRamp = (resolved && resolved.colorRamp)
      || (typeof PcbCanvasEngine !== 'undefined' && PcbCanvasEngine && PcbCanvasEngine.samplePhysicsHeatRamp)
      || colorRamp;
    if (hm) hm.logScale = Boolean(resolved && resolved.logScale);
    const minText = hasData ? EDS.reading(effMin, 2) + ' ' + unit : '—';
    const maxText = hasData ? EDS.reading(effMax, 2) + ' ' + unit : '—';
    if (minEl && minEl.textContent !== minText) minEl.textContent = minText;
    if (maxEl && maxEl.textContent !== maxText) maxEl.textContent = maxText;
    return { hm, net: state.analysis.summary && state.analysis.summary.net,
      mode, fieldArr, vmin: effMin, vmax: effMax, unit, hasData, opacity: effOpacity, colorRamp: effRamp };
  }

  function drawRefinementBoxesOverlay(canvas, engine, theme) {
    if (typeof PhysicsHeatmapOverlays !== 'undefined' && PhysicsHeatmapOverlays) {
      return PhysicsHeatmapOverlays.drawRefinementBoxesOverlay(canvas, engine, theme);
    }
  }

  function readEdsToken(name, fallbackName) {
    if (typeof PhysicsHeatmapOverlays !== 'undefined' && PhysicsHeatmapOverlays) {
      return PhysicsHeatmapOverlays.readEdsToken(name, fallbackName);
    }
    const cs = getComputedStyle(document.documentElement);
    const val = cs.getPropertyValue(name).trim();
    if (val) return val;
    return fallbackName ? cs.getPropertyValue(fallbackName).trim() : '';
  }

  function layerNamesMatch(a, b) {
    if (typeof PhysicsHeatmapOverlays !== 'undefined' && PhysicsHeatmapOverlays) {
      return PhysicsHeatmapOverlays.layerNamesMatch(a, b);
    }
    return !a || !b || String(a).trim().toLowerCase() === String(b).trim().toLowerCase();
  }

  function drawLinePatchGeometryOverlay(canvas, engine, theme) {
    if (typeof PhysicsHeatmapOverlays !== 'undefined' && PhysicsHeatmapOverlays) {
      return PhysicsHeatmapOverlays.drawLinePatchGeometryOverlay(canvas, engine, theme);
    }
  }

  function isLayoutPitfallFinding(f) {
    if (typeof PhysicsHeatmapOverlays !== 'undefined' && PhysicsHeatmapOverlays) {
      return PhysicsHeatmapOverlays.isLayoutPitfallFinding(f);
    }
    return Boolean(f && typeof f === 'object' && String(f.rule_id || f.id || '').toUpperCase().startsWith('LAY_'));
  }

  function getSelectedLayoutFinding() {
    if (typeof PhysicsHeatmapOverlays !== 'undefined' && PhysicsHeatmapOverlays) {
      return PhysicsHeatmapOverlays.getSelectedLayoutFinding();
    }
    return null;
  }

  function drawLayoutFindingOverlay(canvas, engine, theme) {
    if (typeof PhysicsHeatmapOverlays !== 'undefined' && PhysicsHeatmapOverlays) {
      return PhysicsHeatmapOverlays.drawLayoutFindingOverlay(canvas, engine, theme);
    }
  }

  function syncCurrentVectorsToggle(hm) {
    if (typeof PhysicsHeatmapOverlays !== 'undefined' && PhysicsHeatmapOverlays &&
        typeof PhysicsHeatmapOverlays.syncCurrentVectorsToggle === 'function') {
      return PhysicsHeatmapOverlays.syncCurrentVectorsToggle(hm);
    }
    return false;
  }

  function drawCurrentVectorsOverlay(canvas, engine, hm, theme) {
    if (typeof PhysicsHeatmapOverlays !== 'undefined' && PhysicsHeatmapOverlays &&
        typeof PhysicsHeatmapOverlays.drawCurrentVectorsOverlay === 'function') {
      return PhysicsHeatmapOverlays.drawCurrentVectorsOverlay(canvas, engine, hm, theme);
    }
    return 0;
  }

  const legendDisposers = new WeakMap();

  function bindCanvasLegend(foot, side) {
    if (!foot || !side) return () => {};
    const prevDispose = legendDisposers.get(foot);
    if (typeof prevDispose === 'function') prevDispose();
    const scale = foot.querySelector('.legend-bar') || foot.children[foot.children.length - 1];
    const readouts = Array.from(foot.children).filter((el) => el !== scale);
    if (!scale || !readouts.length) return () => {};
    const low = scale.firstElementChild, high = scale.lastElementChild;
    if (!low || !high) return () => {};
    let pending = 0;
    let disposed = false;
    function placeScale() {
      pending = 0;
      if (disposed) return;
      if (!foot.clientWidth || !scale.offsetWidth) return;
      // Measure the horizontal layout even while the scale is docked vertically.
      const bar = getComputedStyle(scale), row = getComputedStyle(foot);
      let readoutWidth = 0;
      for (const el of readouts) {
        if (el instanceof HTMLElement && !el.hidden) {
          readoutWidth += el.getBoundingClientRect().width;
        }
      }
      const required = readoutWidth + low.getBoundingClientRect().width
        + high.getBoundingClientRect().width + parseFloat(bar.getPropertyValue('--legend-length'))
        + 2 * parseFloat(bar.columnGap) + parseFloat(row.columnGap)
        + parseFloat(row.paddingLeft) + parseFloat(row.paddingRight);
      const host = required > foot.getBoundingClientRect().width ? side : foot;
      if (scale.parentElement !== host) host.appendChild(scale);
    }
    let observer = null;
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => {
        if (disposed) return;
        // Moving the scale also resizes the PCB viewport. Let its observers finish first.
        if (!pending) pending = requestAnimationFrame(placeScale);
      });
      for (const element of [foot, ...readouts, low, high, scale]) {
        if (element) observer.observe(element);
      }
    }
    function dispose() {
      if (disposed) return;
      disposed = true;
      if (legendDisposers.get(foot) === dispose) {
        legendDisposers.delete(foot);
      }
      if (observer) {
        observer.disconnect();
        observer = null;
      }
      if (pending) {
        cancelAnimationFrame(pending);
        pending = 0;
      }
    }
    legendDisposers.set(foot, dispose);
    return dispose;
  }

  function syncPhysicsProbeReadout() {
    const engine = typeof getPcbCanvasEngine === 'function' ? getPcbCanvasEngine() : null;
    if (!engine || typeof renderProbeFooter !== 'function') return false;
    const meas = typeof engine.getProbeMeasurement === 'function' ? engine.getProbeMeasurement() : null;
    return renderProbeFooter({
      container: $('dropProbeReadout'),
      metricsEl: $('dropProbeMetrics'),
      hoverEl: $('hoverReadout'),
      measurement: meas,
      variant: 'physics',
    });
  }

  function updateLegendPointer(value) {
    const pointer = $('legendPointer');
    const scaleEl = typeof $ === 'function' ? $('dropScale') : null;
    if (!pointer) return;
    const plot = state.plotRect?.engine.overlay;
    if (!plot?.hm || plot.unit === 'mm' || !Number.isFinite(value)) {
      pointer.hidden = true;
      pointer.classList?.remove('is-overflow');
      if (scaleEl) {
        scaleEl.classList?.remove('has-overflow');
        if (scaleEl.dataset) delete scaleEl.dataset.overflow;
      }
      return;
    }
    const { vmin, vmax, hm } = plot;
    // Match fieldTexture, including its low-end colour for a constant field.
    let fraction = 0;
    if (vmax > vmin) {
      fraction = hm.logScale && vmin > 0
        ? Math.log(Math.max(vmin, value) / vmin) / Math.log(vmax / vmin)
        : (value - vmin) / (vmax - vmin);
    }
    const tol = Math.max(1e-6, Math.abs(vmax - vmin) * 1e-4);
    const isOverflow = vmax > vmin && value > vmax + tol;
    pointer.style.setProperty('--legend-position', (100 * Math.max(0, Math.min(1, fraction))).toFixed(2) + '%');
    pointer.classList?.toggle('is-overflow', isOverflow);
    const unitSuffix = plot.unit ? ' ' + plot.unit : '';
    const readVal = typeof EDS !== 'undefined' && EDS?.reading ? EDS.reading(value, 2) : String(value);
    const readMax = typeof EDS !== 'undefined' && EDS?.reading ? EDS.reading(vmax, 2) : String(vmax);
    pointer.title = isOverflow
      ? ('读数 ' + readVal + unitSuffix + ' (>上限 ' + readMax + unitSuffix + ')')
      : (readVal + unitSuffix);
    if (scaleEl) {
      scaleEl.classList?.toggle('has-overflow', isOverflow);
      if (scaleEl.dataset) {
        if (isOverflow) scaleEl.dataset.overflow = '>' + readMax + unitSuffix;
        else delete scaleEl.dataset.overflow;
      }
    }
    pointer.hidden = false;
  }

  let lastPhysicsPlotExportMeta = null;
  let physicsReportExporting = false;

  function syncPhysicsCanvasExportButton(enabled) {
    const btn = typeof $ === 'function' ? $('btnCanvasExportPng') : null;
    if (btn) btn.disabled = !enabled;
    const reportBtn = typeof $ === 'function' ? $('btnCanvasExportReport') : null;
    if (reportBtn) {
      reportBtn.disabled = physicsReportExporting || !Boolean(state.boardToken && state.analysis);
    }
  }

  function exportPhysicsHtmlReport(mode = 'html') {
    if (!state.boardToken || !state.analysis) {
      if (typeof showBanner === 'function') showBanner('完成物理分析后可导出完整报告。', 'warn');
      return Promise.resolve(null);
    }
    if (typeof PhysicsExport === 'undefined' || !PhysicsExport || typeof PhysicsExport.exportHtmlReport !== 'function') {
      return Promise.resolve(null);
    }
    if (physicsReportExporting) return Promise.resolve(null);
    const net = state.analysis?.summary?.net || (typeof $ === 'function' && $('railSelect')?.value) || '';
    const vRaw = typeof $ === 'function' && $('inputVoltage') ? Number($('inputVoltage').value) : NaN;
    const iRaw = typeof $ === 'function' && $('inputCurrent') ? Number($('inputCurrent').value) : NaN;
    const dxRaw = typeof $ === 'function' && $('dxSelect') ? Number($('dxSelect').value) : NaN;
    const coupled = Boolean(
      (typeof $ === 'function' && $('chkCoupled')?.checked) ||
      state.analysis?.summary?.electro_thermal_converged != null ||
      state.analysis?.summary?.peak_temp_c != null
    );
    const ambRaw = typeof $ === 'function' && $('phyAdvAmbientTempC') && String($('phyAdvAmbientTempC').value || '').trim() !== ''
      ? Number($('phyAdvAmbientTempC').value)
      : Number(state.intentData?.ambient_temp_c);
    const payload = {
      board_token: state.boardToken,
      ...(net ? { net } : {}),
      ...(Number.isFinite(vRaw) && vRaw > 0 ? { voltage_v: vRaw } : {}),
      ...(Number.isFinite(iRaw) && iRaw > 0 ? { current_a: iRaw } : {}),
      ...(Number.isFinite(dxRaw) && dxRaw > 0 ? { dx_mm: dxRaw } : {}),
      coupled,
      ...(Number.isFinite(ambRaw) ? { ambient_temp_c: ambRaw } : {}),
      ...(typeof buildRuleOverridesPayload === 'function' ? { rule_overrides: buildRuleOverridesPayload() } : {}),
    };
    const triggerBtn = typeof $ === 'function' ? $('btnCanvasExportReport') : null;
    return PhysicsExport.exportHtmlReport({
      mode,
      payload,
      boardName: state.filename || 'board',
      net: net || 'rail',
      triggerButton: triggerBtn,
      onBusyChange: (busy) => {
        physicsReportExporting = Boolean(busy);
      },
      shouldKeepDisabled: () => physicsReportExporting || !Boolean(state.boardToken && state.analysis),
    });
  }

  function exportPhysicsHeatmapPng() {
    const canvas = typeof $ === 'function' ? $('heatmapCanvas') : null;
    if (!canvas || !state.plotRect || (!state.analysis && !state.stitchReport)) {
      if (typeof showBanner === 'function') showBanner('完成检查后可导出热图快照。', 'warn');
      return Promise.resolve(null);
    }
    if (typeof PhysicsExport === 'undefined' || !PhysicsExport) return Promise.resolve(null);
    const meta = lastPhysicsPlotExportMeta || {};
    const modeLabels = {
      drop_mv: '压降 (mV)',
      j_a_mm2: '电流密度 (A/mm²)',
      temp_c: '温度 (°C)',
    };
    const modeKey = meta.mode || state.activeMode || 'drop_mv';
    const modeLabel = modeLabels[modeKey] || String(modeKey);
    const netName = meta.net || state.analysis?.summary?.net || (typeof $ === 'function' && $('railSelect')?.value) || 'board';
    const layerRaw = state.activeLayer || '';
    const layerObj = (state.analysis?.heatmaps || []).find((h) => h && layerNamesMatch(h.layer, layerRaw));
    const layerLabel = layerRaw
      ? formatLayerDisplay(layerRaw, layerObj?.layer_display)
      : '全部铜层';
    const minLabel = (typeof $ === 'function' && $('legendMin')?.textContent) || (meta.vmin != null ? String(meta.vmin) : '');
    const maxLabel = (typeof $ === 'function' && $('legendMax')?.textContent) || (meta.vmax != null ? String(meta.vmax) : '');
    const rangeText = (minLabel && maxLabel && minLabel !== '—' && maxLabel !== '—')
      ? ('范围: ' + minLabel + ' ~ ' + maxLabel)
      : '';
    const safeNet = PhysicsExport.sanitizeFilenameSegment(netName, 'board');
    const safeLayer = PhysicsExport.sanitizeFilenameSegment(layerRaw || 'layer', 'layer');
    const safeMode = PhysicsExport.sanitizeFilenameSegment(modeKey, 'field');
    const filename = 'eprjphys_' + safeNet + '_' + safeLayer + '_' + safeMode + '.png';
    return PhysicsExport.exportCanvasPngSnapshot({
      canvas,
      filename,
      legend: {
        visible: Boolean(meta.hasData !== false && minLabel && maxLabel && minLabel !== '--' && minLabel !== '—'),
        minLabel,
        maxLabel,
        unit: meta.unit || '',
        colorRamp: meta.colorRamp,
        logScale: Boolean(meta.logScale),
      },
      metadata: [
        '网络: ' + netName,
        '铜层: ' + layerLabel,
        '模式: ' + modeLabel,
        rangeText,
      ].filter(Boolean),
    });
  }

  function renderHeatmap() {
    const canvas = $('heatmapCanvas');
    if (!canvas || !canvas.parentElement) {
      syncPhysicsCanvasExportButton(false);
      return;
    }
    const unloaded = !state.boardToken && !state.analysis;
    if (unloaded) renderPhysicsCanvasGuide('intro');
    if (!canvas.clientWidth || !canvas.clientHeight) {
      syncPhysicsCanvasExportButton(false);
      return;
    }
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
    lastPhysicsPlotExportMeta = plot
      ? {
          net: plot.net || state.analysis?.summary?.net || '',
          mode: plot.mode || state.activeMode,
          unit: plot.unit || '',
          vmin: plot.vmin,
          vmax: plot.vmax,
          hasData: plot.hasData !== false,
          colorRamp: plot.colorRamp,
          logScale: Boolean(plot.hm && plot.hm.logScale),
        }
      : null;
    const theme = getCanvasThemeTokens();
    const engine = getPcbCanvasEngine();
    const standard = typeof PhysicsPanel !== 'undefined' && PhysicsPanel.active();
    const previousField = state.plotRect?.fieldArr;
    AppStore.patchCanvas({
      plotRect: renderPcbViewport(canvas, {
        layer: state.activeLayer, theme, target: state.activeTarget,
        highlights: standard ? PhysicsPanel.highlights(thermal) : buildPcbHighlightsFromState(thermal),
        plot: plot && { ...plot, visible: !m && state.showHeatmapOverlay && !(standard && drawer), contours: $('chkFieldContours').checked },
      }),
    }, { silent: true });
    syncPhysicsCanvasExportButton(Boolean(state.plotRect && (state.analysis || m)));
    syncCurrentVectorsToggle(!m ? thermal : null);
    syncPhysicsProbeReadout();
    if (!state.plotRect || previousField !== state.plotRect.fieldArr) updateLegendPointer(null);
    if (m && state.plotRect) {
      const gradEl = $('dropScale')?.querySelector('.legend-grad');
      if (gradEl instanceof HTMLElement && gradEl.style.background !== '') gradEl.style.background = '';
      const stitchMinText = '0 mm';
      const stitchMaxText = '阈值 ' + fmtNum(m.target_mm,2) + ' mm';
      const minEl = $('legendMin');
      const maxEl = $('legendMax');
      if (minEl && minEl.textContent !== stitchMinText) minEl.textContent = stitchMinText;
      if (maxEl && maxEl.textContent !== stitchMaxText) maxEl.textContent = stitchMaxText;
      StitchCanvas.draw(canvas, report, m, (x,y)=>engine.worldToScreen(x,y),
        plan, state.showHeatmapOverlay ? 0.72 : 0, engine.viewport.dpr);
      EpWatermark.applyToCanvas(canvas);
    } else if (state.plotRect) {
      drawCurrentVectorsOverlay(canvas, engine, thermal, theme);
      drawRefinementBoxesOverlay(canvas, engine, theme);
      if (!standard || (PhysicsPanel.showPatches() && !drawer)) drawLinePatchGeometryOverlay(canvas, engine, theme);
      drawLayoutFindingOverlay(canvas, engine, theme);
      if (plan) {
        StitchCanvas.draw(canvas, null, null, (x,y)=>engine.worldToScreen(x,y), plan, 0, engine.viewport.dpr);
        EpWatermark.applyToCanvas(canvas);
      }
    }
    AppStore.patchCanvas({ canvasPatchHitboxes: state.plotRect ? engine.getPatchHitboxes() : [] }, { silent: true });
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

  function canvasEventToCoords(ev, opts = undefined) {
    const sampleOpts = opts ? Object.assign({ hitTest: false }, opts) : { hitTest: false };
    return samplePcbViewport(state.plotRect, ev, sampleOpts);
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

  const canvasTooltipCache = {
    tip: /** @type {HTMLElement | null} */ (null),
    wrap: /** @type {HTMLElement | null} */ (null),
    sig: '',
    wrapW: 0,
    wrapH: 0,
    tipW: 0,
    tipH: 0,
    visible: false,
    left: /** @type {number | null} */ (null),
    top: /** @type {number | null} */ (null),
  };

  function invalidateCanvasTooltipLayout() {
    canvasTooltipCache.wrap = null;
    canvasTooltipCache.wrapW = 0;
    canvasTooltipCache.wrapH = 0;
    canvasTooltipCache.tipW = 0;
    canvasTooltipCache.tipH = 0;
  }

  function hideCanvasTooltip() {
    const tip = $('canvasTooltip');
    if (tip && (canvasTooltipCache.visible || tip.classList.contains('show'))) {
      tip.classList.remove('show');
    }
    canvasTooltipCache.visible = false;
    canvasTooltipCache.left = null;
    canvasTooltipCache.top = null;
  }

  function showCanvasPatchTooltip(hb, px, py) {
    const tip = $('canvasTooltip');
    const wrap = $('heatmapCanvas') && $('heatmapCanvas').parentElement;
    if (!tip || !wrap || !hb) return;
    /** @type {Array<{text: string, className: string, spaced: boolean}>} */
    const rowSpecs = [];
    function row(text, className = '', spaced = false) {
      rowSpecs.push({ text: String(text), className, spaced });
    }
    if (hb.kind === 'split' && hb.item) {
      const sp = hb.item;
      const kindLabel = sp.kind_label || translateSplitKind(sp.kind);
      const lenStr = sp.length_mm != null && Number.isFinite(Number(sp.length_mm))
        ? ' · 跨距 ' + Number(sp.length_mm).toFixed(2) + ' mm'
        : '';
      row('地平面跨分割 · ' + (sp.net || '') + ' (' + kindLabel + ')', 'canvas-tooltip-title');
      row('(' + hb.xMm.toFixed(2) + ', ' + hb.yMm.toFixed(2) + ') mm' + lenStr, 'canvas-tooltip-meta');
      row('单击选中列表 · 双击在 EDA 中定位聚焦', '', true);
    } else if (hb.kind === 'hotspot' && hb.item) {
      const hs = hb.item;
      const hsTempC = resolveHotspotTempC(hs);
      const tempPart = hsTempC != null ? (' · 温度 ' + fmtNum(hsTempC, 1) + ' °C') : '';
      row('热点 #' + (hs.rank || (hb.idx + 1)) + ' · ' + (hs.layer || hb.layer || ''), 'canvas-tooltip-title');
      row('压降 ' + fmtNum(hs.drop_mv, 1) + ' mV · 电流密度 ' +
        fmtNum(hs.current_density_a_mm2, 1) + ' A/mm²' + tempPart, 'canvas-tooltip-meta');
      row('单击选中列表 · 双击在 EDA 中定位聚焦', '', true);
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
      const spec = (typeof isLinePatch === 'function' && isLinePatch(p) && typeof formatLinePatchSpec === 'function')
        ? ' · ' + formatLinePatchSpec(p)
        : (p.hole_mil && p.diameter_mil
          ? ' · 孔/盘 ' + fmtNum(p.hole_mil, 1) + '/' + fmtNum(p.diameter_mil, 1) + ' mil'
          : '');
      row('P' + (hb.idx + 1) + ' · ' + kindLabel + ' [' + statusLabel + ']', 'canvas-tooltip-title');
      row((p.net || '') + ' @ (' + hb.xMm.toFixed(2) + ', ' + hb.yMm.toFixed(2) + ') mm' + spec, 'canvas-tooltip-meta');
      row(benefit, '', true);
      if (!hb.applied && !hb.checked && selectable) {
        row('此为建议新增修改点（非板上已有过孔），可在右侧「改板建议」勾选后一键应用', 'canvas-tooltip-meta', true);
      }
    }
    let sig = '';
    for (let i = 0; i < rowSpecs.length; i++) {
      const r = rowSpecs[i];
      sig += (i ? '\n' : '') + r.className + '\x1f' + (r.spaced ? '1' : '0') + '\x1f' + r.text;
    }
    const contentChanged = canvasTooltipCache.tip !== tip || canvasTooltipCache.sig !== sig || tip.childElementCount === 0;
    if (contentChanged) {
      const rows = [];
      for (let i = 0; i < rowSpecs.length; i++) {
        const r = rowSpecs[i];
        const el = document.createElement('div');
        el.className = r.className;
        if (r.spaced) el.style.marginTop = '3px';
        el.textContent = r.text;
        rows.push(el);
      }
      tip.replaceChildren(...rows);
      canvasTooltipCache.tip = tip;
      canvasTooltipCache.sig = sig;
      canvasTooltipCache.tipW = 0;
      canvasTooltipCache.tipH = 0;
    }
    if (!canvasTooltipCache.visible || !tip.classList.contains('show')) {
      tip.classList.add('show');
      canvasTooltipCache.visible = true;
    }
    if (canvasTooltipCache.wrap !== wrap || !(canvasTooltipCache.wrapW > 0 && canvasTooltipCache.wrapH > 0)) {
      const wrapRect = wrap.getBoundingClientRect();
      canvasTooltipCache.wrap = wrap;
      canvasTooltipCache.wrapW = wrapRect.width;
      canvasTooltipCache.wrapH = wrapRect.height;
    }
    if (!(canvasTooltipCache.tipW > 0 && canvasTooltipCache.tipH > 0)) {
      canvasTooltipCache.tipW = tip.offsetWidth || 220;
      canvasTooltipCache.tipH = tip.offsetHeight || 68;
    }
    const tipW = canvasTooltipCache.tipW;
    const tipH = canvasTooltipCache.tipH;
    let left = px + 14;
    let top = py - tipH - 10;
    if (left + tipW > canvasTooltipCache.wrapW - 8) left = Math.max(8, px - tipW - 14);
    if (top < 8) top = Math.min(canvasTooltipCache.wrapH - tipH - 8, py + 14);
    const nextLeft = Math.round(left);
    const nextTop = Math.round(top);
    if (canvasTooltipCache.left !== nextLeft) {
      tip.style.left = nextLeft + 'px';
      canvasTooltipCache.left = nextLeft;
    }
    if (canvasTooltipCache.top !== nextTop) {
      tip.style.top = nextTop + 'px';
      canvasTooltipCache.top = nextTop;
    }
  }

