  const PhysicsAnalysis = (() => {
    let activeDeps = null;

    function createFallbackStore(st) {
      const target = st && typeof st === 'object' ? st : {};
      const applyRoot = (patch) => {
        if (patch && typeof patch === 'object') Object.assign(target, patch);
        return target;
      };
      const applyVcs = (patch) => {
        if (patch && typeof patch === 'object') {
          if (!target.vcs || typeof target.vcs !== 'object') target.vcs = {};
          Object.assign(target.vcs, patch);
        }
        return target.vcs;
      };
      return {
        patchBoard: applyRoot,
        patchAnalysis: applyRoot,
        patchCanvas: applyRoot,
        patchEngine: applyRoot,
        patchVcs: applyVcs,
        patchSignoff: applyVcs,
        refresh() {},
      };
    }

    function buildDefaultDeps(overrides) {
      const o = overrides && typeof overrides === 'object' ? overrides : null;
      const st = o && o.state !== undefined ? o.state : (typeof state !== 'undefined' ? state : { vcs: {} });
      const store = (o && o.AppStore)
        || (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.patchAnalysis === 'function' && (!o || o.state === undefined)
          ? AppStore
          : createFallbackStore(st));
      const base = {
        state: st,
        AppStore: store,
        $: typeof $ === 'function' ? $ : (id) => (typeof document !== 'undefined' ? document.getElementById(id) : null),
        syncModeTabs: typeof syncModeTabs === 'function' ? syncModeTabs : () => {},
        renderHeatmap: typeof renderHeatmap === 'function' ? renderHeatmap : () => {},
        scheduleHeatmapRender: typeof scheduleHeatmapRender === 'function' ? scheduleHeatmapRender : null,
        renderLayerTabs: typeof renderLayerTabs === 'function' ? renderLayerTabs : () => {},
        renderKpis: typeof renderKpis === 'function' ? renderKpis : () => {},
        renderRightPane: typeof renderRightPane === 'function' ? renderRightPane : () => {},
        updateOverviewTabBadge: typeof updateOverviewTabBadge === 'function' ? updateOverviewTabBadge : () => {},
        updateImpedanceTabBadge: typeof updateImpedanceTabBadge === 'function' ? updateImpedanceTabBadge : () => {},
        updateRailsTabBadge: typeof updateRailsTabBadge === 'function' ? updateRailsTabBadge : null,
        blockedWidening: typeof blockedWidening === 'function' ? blockedWidening : null,
        getDeviceThermalOverridesSignature: typeof getDeviceThermalOverridesSignature === 'function' ? getDeviceThermalOverridesSignature : null,
        evaluateRailScanRow: typeof evaluateRailScanRow === 'function' ? evaluateRailScanRow : null,
        sortAndRankRailScanRows: typeof sortAndRankRailScanRows === 'function' ? sortAndRankRailScanRows : null,
        savePanelSessionPointer: typeof savePanelSessionPointer === 'function' ? savePanelSessionPointer : null,
        getNetLayerProfile: typeof getNetLayerProfile === 'function' ? getNetLayerProfile : null,
        renderRailQuickBar: typeof renderRailQuickBar === 'function' ? renderRailQuickBar : null,
        updateServerCacheInfo: typeof updateServerCacheInfo === 'function' ? updateServerCacheInfo : null,
        applyAnalysisResult: typeof applyAnalysisResult === 'function' ? applyAnalysisResult : applyAnalysisResultImpl,
      };
      return o ? Object.assign(base, o) : base;
    }

    function resolveDeps(deps) {
      if (deps && typeof deps === 'object') {
        activeDeps = buildDefaultDeps(deps);
        return activeDeps;
      }
      if (activeDeps) return activeDeps;
      return buildDefaultDeps();
    }

    function resetDeps() {
      activeDeps = null;
    }

  function getPhysicsAdvSolverOptions() {
    const numOrNull = (id) => {
      const el = $(id);
      if (!el || String(el.value || '').trim() === '') return null;
      const v = Number(el.value);
      return Number.isFinite(v) ? v : null;
    };
    const intOrNull = (id) => {
      const v = numOrNull(id);
      return v != null ? Math.round(v) : null;
    };
    const ambientTempC = numOrNull('phyAdvAmbientTempC');
    const topN = intOrNull('phyAdvTopN');
    const portRadiusMm = numOrNull('phyAdvPortRadiusMm');
    const roiDxMm = numOrNull('phyAdvRoiDxMm');
    const maxRails = intOrNull('phyAdvMaxRails');
    const rp = {};
    const minGap = numOrNull('phyAdvMinGapMm');
    if (minGap != null && minGap > 0) rp.min_gap_mm = minGap;
    const maxViaDist = numOrNull('phyAdvMaxViaDistMm');
    if (maxViaDist != null && maxViaDist > 0) rp.max_transition_via_dist_mm = maxViaDist;
    const tMetric = $('phyAdvTransitionMetric') ? String($('phyAdvTransitionMetric').value || '') : '';
    if (tMetric && tMetric !== 'geodesic') rp.transition_metric = tMetric;
    if ($('phyAdvReqAllStripline') && $('phyAdvReqAllStripline').checked) rp.require_all_stripline_refs = true;
    if ($('phyAdvIncAllNonGndVias') && $('phyAdvIncAllNonGndVias').checked) rp.include_all_non_ground_vias = true;
    const fFreq = numOrNull('phyAdvFieldFreqHz');
    if (fFreq != null && fFreq > 0) rp.field_frequency_hz = fFreq;
    const maxFc = intOrNull('phyAdvMaxFieldCrossings');
    if (maxFc != null && maxFc >= 0) rp.max_field_crossings = maxFc;
    const fDx = numOrNull('phyAdvFieldDxMm');
    if (fDx != null && fDx > 0) rp.field_dx_mm = fDx;
    return {
      ambient_temp_c: ambientTempC,
      top_n: topN != null && topN >= 1 ? Math.min(200, topN) : DEFAULT_TOP_N,
      port_radius_mm: portRadiusMm != null && portRadiusMm > 0 ? portRadiusMm : null,
      roi_dx_mm: roiDxMm != null && roiDxMm > 0 ? roiDxMm : null,
      max_rails: maxRails != null && maxRails >= 1 ? Math.min(100, maxRails) : null,
      return_path_config: Object.keys(rp).length > 0 ? rp : null,
    };
  }

  function physicsOperatingConditions(adv = getPhysicsAdvSolverOptions()) {
    const rules = typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload() : {};
    const ambient = adv.ambient_temp_c ?? rules?.ambient_temp_c ?? state.intentData?.ambient_temp_c ?? 25;
    return {
      ambient_temp_c: ambient,
      rule_overrides: { ...rules, ambient_temp_c: ambient },
    };
  }

  // The DC toolbar edits a copper-path test. Operating loads are declared in
  // the supply editor or in the separate board thermal study.
  function isCopperStressCurrent(net, currentA) {
    if (!(currentA > 0)) return false;
    if ($('inputCurrent')?.dataset?.userEdited) return true;
    const intent = state.intentData?.rails?.find(r => r.net === net);
    const marked = intent?.field_provenance?.max_current_a;
    const stress = marked?.purpose === 'copper_stress' && marked.value === intent.max_current_a
      ? marked.value : state.rails?.find(r => r.net === net)?.stress_current_a;
    return stress != null && Number(stress) === currentA;
  }

  function applyPhysicsOperatingPoint(body, scanEdits = null) {
    const conditions = physicsOperatingConditions();
    Object.assign(body, conditions);
    const intent = livePhysicsIntent(conditions.ambient_temp_c, scanEdits);
    if (intent) body.intent = intent;
    const dx = Number($('dxSelect')?.value);
    if (dx > 0) body.dx_mm = dx;
    if ($('chkCoupled')) body.coupled = Boolean($('chkCoupled').checked);
  }

  function getT1SolverOptions() {
    const roiZoom = Boolean($('chkRoiZoom') && $('chkRoiZoom').checked);
    const calibrateVias = Boolean($('chkCalibrateVias') && $('chkCalibrateVias').checked);
    const rawMode = ($('selRoiBcMode') && $('selRoiBcMode').value) || 'schur';
    const roiBcMode = (roiZoom && calibrateVias)
      ? 'schur'
      : (rawMode === 'flux_matched' ? 'flux_matched' : 'schur');
    const adv = getPhysicsAdvSolverOptions();
    return { roiZoom, roiBcMode, calibrateVias, adv };
  }

  // ===== Bug 3: Client-side LRU Cache + Force Refresh + Auto-Recovery =====
  function buildClientCacheKey(geomKey, net, voltageV, currentA, dxMm, coupled, loopGnd, roiZoom, overrides, t1Opts, perfMode) {
    let ovSig = '';
    if (overrides && Object.keys(overrides).length > 0) {
      try {
        ovSig = JSON.stringify(overrides);
      } catch (_e) {
        ovSig = '';
      }
    }
    const t1 = t1Opts || {};
    const roiModeTag = roiZoom ? String(t1.roiBcMode || 'schur') : '';
    const calViaTag = t1.calibrateVias ? '1' : '0';
    let advSig = '';
    if (t1.adv) {
      try {
        advSig = JSON.stringify([t1.adv, t1.conditions, t1.intent]);
      } catch (_e) {
        advSig = '';
      }
    }
    return [
      String(geomKey || ''),
      typeof traceWideningEnabled === 'function' && traceWideningEnabled() ? '1' : '0',
      String(net || ''),
      String(voltageV),
      currentA == null ? 'normalized' : String(currentA),
      String(dxMm),
      coupled ? '1' : '0',
      loopGnd ? '1' : '0',
      roiZoom ? '1' : '0',
      roiModeTag,
      calViaTag,
      String((t1.adv && t1.adv.top_n) || DEFAULT_TOP_N),
      perfMode ? 'perf95' : 'std',
      ovSig,
      advSig,
    ].join('|');
  }

  function cacheGet(key) {
    if (!state.analysisCache.has(key)) return null;
    const entry = state.analysisCache.get(key);
    // Refresh LRU order
    state.analysisCache.delete(key);
    state.analysisCache.set(key, entry);
    return entry;
  }

  function cachePut(key, data) {
    if (state.analysisCache.has(key)) {
      state.analysisCache.delete(key);
    }
    state.analysisCache.set(key, { data, cachedAt: Date.now() });
    while (state.analysisCache.size > ANALYSIS_CACHE_MAX) {
      const oldestKey = state.analysisCache.keys().next().value;
      state.analysisCache.delete(oldestKey);
    }
  }

  function invalidateBoardClientCache(geomKey) {
    if (!geomKey) return;
    const prefix = String(geomKey) + '|';
    for (const k of Array.from(state.analysisCache.keys())) {
      if (k.startsWith(prefix)) {
        state.analysisCache.delete(k);
      }
    }
  }

  function cacheHitText(origin) {
    if (origin === 'server_disk') return '命中磁盘缓存';
    if (origin === 'server_memory') return '命中内存缓存';
    if (origin === 'client') return '命中面板缓存';
    return '';
  }

  // A single poll can contain several frames. Keep a stage pending until its
  // own frame has been merged; the snapshot can be newer than the first frame.
  const analysisTabStages = {
    overview: 'dc_ir_vias', hotspots: 'dc_ir_vias', vias: 'dc_ir_vias',
    splits: 'return_path', impedance: 'impedance', patches: 'rail_patches',
  };

  function pendingAnalysisTab(tab) {
    const pending = state.analysisProgress?.pendingItems;
    const id = analysisTabStages[tab];
    if (pending?.has(id)) return id;
    // Return checks can append further patches after the rail's own scan.
    if (tab === 'patches' && pending?.has('return_path') && !state.analysis?.patches?.length) {
      return 'return_path';
    }
    return null;
  }

  function selectAnalysisMode(mode, deps) {
    const d = resolveDeps(deps);
    // Choosing even the temporary voltage mode explicitly cancels auto-restore.
    const run = d.state.analysisRun;
    if (run) Object.assign(run, { restoreTemperature: false });
    d.AppStore.patchAnalysis({ activeMode: mode });
    d.syncModeTabs();
    d.renderHeatmap();
  }

  function withInspectorScroll(render) {
    const body = $('rightBody');
    const tab = state.activeRightTab;
    const saved = state.analysisRun?.scrollByTab;
    // A short waiting card can clamp scrollTop to zero. Restore the last real
    // list position when it is replaced, not the clamped placeholder offset.
    const position = saved?.get(tab) || { top: body?.scrollTop, left: body?.scrollLeft };
    const focus = document.activeElement;
    const focusId = focus && body?.contains?.(focus) ? focus.id : '';
    render();
    if (focusId && $(focusId) !== focus) $(focusId)?.focus({ preventScroll: true });
    if (!body) return;
    if (pendingAnalysisTab(tab)) saved?.set(tab, position);
    else saved?.delete(tab);
    body.scrollTop = position.top;
    body.scrollLeft = position.left;
  }

  function filterAnalysisPatches(data) {
    const d = resolveDeps();
    if (!data || !d.blockedWidening) return;
    for (const key of ['patches', 'downgraded']) {
      if (Array.isArray(data[key]) && data[key].some(d.blockedWidening)) {
        data[key] = data[key].filter(p => !d.blockedWidening(p));
      }
    }
  }

  function mergeAnalysisPatch(data, patch) {
    // Arrays (including large field buffers) are authoritative, not append-only.
    return { ...data, ...patch, summary: { ...data?.summary, ...patch?.summary } };
  }

  function analysisProgressSnapshot(run, progress, received) {
    const d = resolveDeps();
    const pendingItems = new Set([
      ...(d.state.analysisProgress?.pendingItems || []), ...(progress.pending_items || []),
    ]);
    for (const stage of progress.stages || []) {
      if ((stage.state || stage.status) === 'skipped') pendingItems.delete(stage.id);
    }
    if (received) run.received.add(received);
    for (const id of run.received) pendingItems.delete(id);
    d.AppStore.patchAnalysis({ analysisProgress: { ...progress, pendingItems } });
  }

  function applyAnalysisDelta(delta, progress) {
    const d = resolveDeps();
    const run = d.state.analysisRun;
    const key = delta.item_key;
    const patch = delta.patch || {};
    analysisProgressSnapshot(run, progress, key);
    const deltaPatch = {};
    if (!run.partial) {
      deltaPatch.dcViaStudyResult = null;
      deltaPatch.jointSynthesisResult = null;
      deltaPatch.whatIfResult = null;
      deltaPatch.whatIfStale = false;
      deltaPatch.lastDrcReport = null;
      deltaPatch.appliedPatchIds = new Set();
    }
    run.partial = mergeAnalysisPatch(run.partial, patch);
    filterAnalysisPatches(run.partial);
    deltaPatch.analysis = run.partial;
    let modeChanged = false;
    if (key === 'dc_ir_vias' && d.state.activeMode === 'temp_c' &&
        !run.partial.heatmaps?.some((h) => Array.isArray(h.temp_c))) {
      run.restoreTemperature = run.coupled;
      deltaPatch.activeMode = 'drop_mv';
      modeChanged = true;
    }
    if (key === 'thermal_coupled' && run.restoreTemperature && d.state.activeMode === 'drop_mv') {
      run.restoreTemperature = false;
      deltaPatch.activeMode = 'temp_c';
      modeChanged = true;
    }
    d.AppStore.patchAnalysis(deltaPatch);
    if (modeChanged) d.syncModeTabs();
    // Render in place, never reset the PCB scene/camera or clear inspector
    // selection. Unrelated frames must not unmount an active patch editor.
    if (patch.heatmaps?.length) d.renderLayerTabs();
    if (run.partial.heatmaps?.length || d.state.pcbScene) {
      if (d.scheduleHeatmapRender) d.scheduleHeatmapRender();
      else d.renderHeatmap();
    }
    d.renderKpis();
    const tab = d.state.activeRightTab;
    if (tab === 'overview' || analysisTabStages[tab] === key ||
        (tab === 'patches' && (patch.patches || patch.downgraded || key === 'return_path')) ||
        (key === 'thermal_coupled' && (tab === 'hotspots' || tab === 'vias'))) {
      withInspectorScroll(d.renderRightPane);
    } else {
      d.updateOverviewTabBadge();
      d.updateImpedanceTabBadge();
    }
  }

  function showAnalysisProgress(run, progress) {
    const previous = state.analysisProgress;
    analysisProgressSnapshot(run, progress);
    run.progress = progress;
    ProgressiveRunner.paint($('phyProgressiveBar'), progress, { onCancel: cancelAnalysis });
    const button = $('btnPhysicsPrimary');
    if (button) button.textContent = analysisProgressLabel(run);
    const pending = state.analysisProgress.pendingItems;
    if (!previous || ((pending.has('dc_ir_vias') || pending.has('thermal_coupled')) &&
        previous.current_detail_zh !== progress.current_detail_zh)) renderKpis();
    if (pendingAnalysisTab(state.activeRightTab)) withInspectorScroll(renderRightPane);
  }

  function envelopeSummaryText(env) {
    const text = String(env?.summary_zh || '');
    if (env?.version >= 3 || !/单独取电|优化分流后|仅看铜路|只带板载负载约/.test(text)) return text;
    // Legacy reports have no verified rail capacity. Retain explicit violations.
    const net = env.net ? env.net + ' ' : '';
    if (env.limit_violations?.length) return net + env.limit_violations[0] + '。';
    if (env.decision === 'exceeds') return net + '当前负载超限，请复核供电与支路电流。';
    if (env.decision === 'allocation_sensitive') return net + '请补充各支路电流以判断是否超限。';
    if (env.decision === 'within') return net + '当前工况未超限，重新检查可查看供电裕量。';
    return net + '供电能力待确认，请核对供电预算和负载电流。';
  }

  function applyAnalysisResultImpl(data, origin, net, coupled, opts) {
    const o = opts || {};
    const preserveInspect = Boolean(o.preserveInspectState);
    const prevActiveMode = preserveInspect ? state.activeMode : null;
    const prevActiveTarget = preserveInspect ? state.activeTarget : null;
    const prevSelectedPatchIds = preserveInspect && state.selectedPatchIds instanceof Set
      ? new Set(state.selectedPatchIds)
      : null;
    const prevHoveredPatchId = preserveInspect ? state.hoveredPatchId : null;

    const d = resolveDeps();
    if (data && typeof data === 'object' && !data.__edsReceivedAt) {
      data.__edsReceivedAt = new Date().toISOString();
    }
    d.AppStore.patchAnalysis({ analysisProgress: null, paramsEditedSinceSolve: false });
    filterAnalysisPatches(data);
    if (data && typeof data === 'object') {
      const ds = data.summary || {};
      const dp = (data.provenance && data.provenance.conditions) || {};
      const rawIStr = ($('inputCurrent') && $('inputCurrent').value != null)
        ? String($('inputCurrent').value).trim()
        : '';
      const rawVVal = $('inputVoltage') ? parseFloat($('inputVoltage').value) : NaN;
      const rawAmbStr = ($('phyAdvAmbientTempC') && $('phyAdvAmbientTempC').value != null)
        ? String($('phyAdvAmbientTempC').value).trim()
        : '';
      const solvedIsNorm = ds.health_basis === 'unit_current_trial' ||
        (ds.precheck && ds.precheck.mode === 'normalized') ||
        (rawIStr === '' && ds.current_a == null);
      data.__solvedGeomKey = String(d.state.geometryHash || d.state.boardToken || '');
      data.__solvedInputs = {
        net: String(ds.net || net || ''),
        voltageV: Number.isFinite(Number(ds.voltage_v))
          ? Number(ds.voltage_v)
          : (Number.isFinite(Number(dp.voltage_v)) ? Number(dp.voltage_v) : (Number.isFinite(rawVVal) ? rawVVal : null)),
        currentA: solvedIsNorm
          ? null
          : (Number.isFinite(Number(ds.current_a))
              ? Number(ds.current_a)
              : (Number.isFinite(Number(dp.current_a)) ? Number(dp.current_a) : (rawIStr ? parseFloat(rawIStr) : null))),
        isNormalized: Boolean(solvedIsNorm && rawIStr === ''),
        currentPurpose: ds.precheck?.current_purpose,
        ambientTempC: Number.isFinite(Number(ds.ambient_temp_c))
          ? Number(ds.ambient_temp_c)
          : (Number.isFinite(Number(dp.ambient_c)) ? Number(dp.ambient_c) : (rawAmbStr ? parseFloat(rawAmbStr) : 25)),
        rawAmbientStr: rawAmbStr,
        dxMm: $('dxSelect') && Number.isFinite(parseFloat($('dxSelect').value))
          ? parseFloat($('dxSelect').value)
          : (Number.isFinite(Number(dp.dx_mm)) ? Number(dp.dx_mm) : null),
        coupled: Boolean(coupled),
        includeLoopGnd: $('chkLoopGnd') ? Boolean($('chkLoopGnd').checked) : undefined,
        roiZoom: $('chkRoiZoom') ? Boolean($('chkRoiZoom').checked) : undefined,
        deviceThermalSig: d.getDeviceThermalOverridesSignature ? d.getDeviceThermalOverridesSignature() : '',
      };
      if (ds.peak_j_a_per_mm2 != null && Number.isFinite(Number(ds.peak_j_a_per_mm2))) {
        const solvedNet = String(ds.net || net || '');
        if (solvedNet) {
          const bKey = String(d.state.geometryHash || d.state.boardToken || '') + '|' + solvedNet;
          const nextPeakJ = Object.assign({}, d.state.railPeakJByNet || {}, {
            [bKey]: {
              peak_j_a_per_mm2: Number(ds.peak_j_a_per_mm2),
              current_a: Number.isFinite(Number(ds.current_a)) ? Number(ds.current_a) : null,
              dx_mm: data.__solvedInputs && Number.isFinite(Number(data.__solvedInputs.dxMm))
                ? Number(data.__solvedInputs.dxMm)
                : null,
            },
          });
          d.AppStore.patchBoard({ railPeakJByNet: nextPeakJ });
          if (d.state.railScanReport && Array.isArray(d.state.railScanReport.rails)) {
            let changedRail = false;
            for (const row of d.state.railScanReport.rails) {
              if (!row || row.net !== solvedNet) continue;
              const sameCurrent = row.current_a == null || ds.current_a == null ||
                Math.abs(Number(row.current_a) - Number(ds.current_a)) <= 1e-3;
              if (sameCurrent) {
                row.peak_j_a_per_mm2 = Number(ds.peak_j_a_per_mm2);
                d.evaluateRailScanRow?.(row);
                changedRail = true;
              }
            }
            if (changedRail) {
              d.sortAndRankRailScanRows?.(d.state.railScanReport.rails);
              d.updateRailsTabBadge?.();
            }
          }
        }
      }
    }
    const resultPatch = {
      analysis: data,
      lastCacheOrigin: origin,
      activeTarget: preserveInspect ? prevActiveTarget : null,
      patchApplyConfirmPending: false,
    };
    if (!o.keepDrc) resultPatch.lastDrcReport = null;
    if (!o.keepApplied) {
      resultPatch.appliedPatchIds = new Set();
      resultPatch.dcViaStudyResult = null;
      resultPatch.jointSynthesisResult = null;
      resultPatch.whatIfResult = null;
      resultPatch.whatIfStale = false;
    }
    if (!preserveInspect) {
      resultPatch.hoveredPatchId = null;
      resultPatch.envelopeQuestionDismissed = false;
      hideCanvasTooltip();
    }
    d.AppStore.patchAnalysis(resultPatch);
    d.savePanelSessionPointer?.({ selectedRail: net || (data && data.summary && data.summary.net) || '' });
    setParseWarnings('analyze', data && data.parse_warnings);

    if (data.roles && typeof data.roles === 'object' && !d.state.intentDirty && !d.state.railRolesByNet[net]) {
      const seeded = seedRailRolesFromRails([Object.assign({ net }, data.roles)]);
      if (seeded[net] && seeded[net].length > 0) {
        d.AppStore.patchBoard({
          railRolesByNet: Object.assign({}, d.state.railRolesByNet || {}, { [net]: seeded[net] }),
        });
        renderRoleEditor();
      }
    }

    const layers = Array.isArray(data.layers) && data.layers.length > 0
      ? data.layers
      : (Array.isArray(data.heatmaps) ? data.heatmaps.map((h) => h.layer) : []);
    // A manually selected scene layer can be absent from sparse solver heatmaps.
    if (d.state.userPickedLayerNet !== net || !d.state.activeLayer) {
      const primary = data.summary?.primary_layer
        || (d.getNetLayerProfile ? d.getNetLayerProfile(net).primary_layer : null);
      if (primary && (!layers.length || layers.includes(primary))) d.AppStore.patchCanvas({ activeLayer: primary });
      else if (layers.length && !layers.includes(d.state.activeLayer)) d.AppStore.patchCanvas({ activeLayer: layers[0] });
    }
    d.renderRailQuickBar?.();
    const modePatch = {};
    let modeSynced = false;
    let nextMode = d.state.activeMode;
    if (prevActiveMode && (coupled || prevActiveMode !== 'temp_c')) {
      nextMode = prevActiveMode;
      modePatch.activeMode = nextMode;
    }
    if (!coupled && nextMode === 'temp_c') {
      modePatch.activeMode = 'drop_mv';
      modeSynced = true;
    }
    // Validate selections only against the complete result, never against partial frames.
    if (prevSelectedPatchIds && prevSelectedPatchIds.size > 0) {
      const validPatchIds = new Set(
        (Array.isArray(data.patches) ? data.patches : [])
          .map((p) => p && (p.patch_id ?? p.id))
          .filter(Boolean)
      );
      modePatch.selectedPatchIds = new Set(
        Array.from(prevSelectedPatchIds).filter((id) => validPatchIds.has(id))
      );
      modePatch.hoveredPatchId = (prevHoveredPatchId && validPatchIds.has(prevHoveredPatchId))
        ? prevHoveredPatchId
        : null;
    } else {
      modePatch.selectedPatchIds = new Set();
      if (preserveInspect) modePatch.hoveredPatchId = null;
    }
    d.AppStore.patchAnalysis(modePatch);
    if (modeSynced) d.syncModeTabs();

    d.renderKpis();
    d.renderLayerTabs();
    d.renderHeatmap();
    if (preserveInspect) withInspectorScroll(d.renderRightPane);
    else d.renderRightPane();

    const s = data.summary || {};
    const cacheMeta = data.cache || {};
    updateCachePill(origin, {
      age_s: cacheMeta.age_s,
      elapsed_ms: s.elapsed_ms != null ? s.elapsed_ms : cacheMeta.compute_elapsed_ms,
    });

    if (o.silentBanner) return;
    // A tall parameter drawer can push the entire plot below a short viewport.
    // Only an explicit run may move the workspace, never a background refresh.
    if (o.revealResults) {
      const strip = $('phyKpiStrip');
      const root = strip?.closest?.('.ws-phy-root');
      if (root?.clientHeight && root.scrollHeight > root.clientHeight && strip.clientHeight) {
        root.scrollTop += strip.getBoundingClientRect().top - root.getBoundingClientRect().top - root.clientTop;
      }
    }
    // A fast full-board reply can replace the preview banner before the next paint.
    // Keep both sources visible, without claiming that a preview hit covers the audits.
    const previewHit = cacheHitText(o.phase1Origin);
    const finalHit = cacheHitText(origin);
    const hits = [];
    if (previewHit) hits.push('电热场' + previewHit);
    if (finalHit) hits.push((o.phase1Origin ? '全板结果' : '') + finalHit);
    else if (previewHit) hits.push('全板结果为本次计算');
    const resultLabel = hits.length ? '检查完成（' + hits.join('，') + '）' : '检查完成';
    if (state.workspaceError) {
      showBanner(resultLabel + '。' + state.workspaceError, 'warn', { detail: state.workspaceErrorDetail });
      return;
    }
    const trial = s.precheck?.trial_label_zh;
    const completion = resultLabel + '：' + (trial ? trial + (coupled ? '，温度仅适用于本次试算。' : '。') : '');

    const skipNote = Array.isArray(s.skipped_sinks) && s.skipped_sinks.length > 0
      ? '（已自动跳过 ' + s.skipped_sinks.length + ' 个未连通测试点/悬空焊盘）'
      : '';
    const coarsenNote = s.auto_coarsened && s.actual_dx_mm
      ? '（板面较大，精度已自动调整为 ' + fmtNum(s.actual_dx_mm, 2) + ' mm）'
      : '';
    const loopNote = s.loop_drop_mv != null && Number.isFinite(Number(s.loop_drop_mv))
      ? ' · 回路总压降 ' + fmtNum(s.loop_drop_mv, 1) + ' mV'
      : '';
    let roiNote = '';
    if (data.roi_refinement && typeof data.roi_refinement === 'object') {
      const rr = data.roi_refinement;
      const isCoupled = rr.bc_mode === 'schur' || rr.coupled_sink_drop_mv != null;
      if (isCoupled && rr.coarse_sink_drop_mv != null && rr.coupled_sink_drop_mv != null) {
        roiNote = ' · 已完成双向耦合精算（负载均压降 ' + fmtNum(rr.coarse_sink_drop_mv, 1) + ' → ' + fmtNum(rr.coupled_sink_drop_mv, 1) + ' mV）';
      } else if (isCoupled) {
        roiNote = ' · 已完成双向耦合精算';
      } else {
        roiNote = ' · 已完成热点区域精算';
      }
    }
    const vPct = computeDropPct(s);
    const pctStr = vPct != null ? ' (' + vPct.toFixed(1) + '%)' : '';
    const djOverList = (Array.isArray(data.device_junctions) ? data.device_junctions
      : (Array.isArray(s.device_junctions) ? s.device_junctions
        : (Array.isArray(data.electro_thermal?.device_junctions) ? data.electro_thermal.device_junctions : [])))
      .filter((d) => d && d.over_temp);
    const overTempDevs = Array.isArray(data.over_temp_devices) && data.over_temp_devices.length
      ? data.over_temp_devices
      : (Array.isArray(s.over_temp_devices) && s.over_temp_devices.length ? s.over_temp_devices : djOverList);
    const overTempNote = overTempDevs.length > 0
      ? ' · 器件结温超限 (' + overTempDevs.slice(0, 3).map((r) => typeof r === 'string' ? r : (r?.refdes || '')).filter(Boolean).join(', ') + ')'
      : '';
    const sce = s.safe_current_envelope;
    const review = ['exceeds', 'allocation_sensitive'].includes(sce?.decision);
    const level = review || overTempDevs.length > 0 || ['warn', 'error'].includes(s.health_level) ? 'warn'
      : sce?.decision === 'unknown' ? 'info' : 'ok';
    if (typeof PhysicsPanel !== 'undefined' && PhysicsPanel.active() && level === 'ok' &&
        !trial && s.health_basis !== 'unit_current_trial' && !skipNote && !coarsenNote && !loopNote && !roiNote && !overTempNote) {
      if ($('banner').matches('.info,.ok')) hideBanner();
      return;
    }
    if ((review || s.health_basis === 'unit_current_trial') && sce && sce.summary_zh) {
      showBanner(completion + envelopeSummaryText(sce) + overTempNote + skipNote + coarsenNote, level);
    } else {
      showBanner(
        completion + net + ' 最大压降 ' + fmtNum(s.max_drop_mv, 1) + ' mV' + pctStr + loopNote + roiNote + overTempNote + skipNote + coarsenNote,
        level
      );
    }
  }

  async function handleAnalyze(opts) {
    if (state.offlineDemo && !state.connected) {
      if (typeof promptConnectEngineForLiveAction === 'function') {
        promptConnectEngineForLiveAction('修改参数并重新求解');
      }
      return;
    }
    if (state.boardDirty) return showBanner('画布已变更，请重新同步。', 'warn');
    if (state.txRunning || state.analysisRun) return;
    const forceRefresh = Boolean((opts && opts.forceRefresh) || state.rulesDirty);
    if (!state.boardToken) {
      showBanner('同步 PCB 或打开本地工程。', 'warn');
      return;
    }
    const net = $('railSelect').value;
    if (!net) {
      showBanner('请先选择一个需要检查的电源网络。', 'warn');
      return;
    }
    const voltageV = parseFloat($('inputVoltage').value);
    const rawCurrentStr = ($('inputCurrent') && $('inputCurrent').value != null)
      ? String($('inputCurrent').value).trim()
      : '';
    const isNormalized = rawCurrentStr === '';
    const currentA = isNormalized ? null : parseFloat(rawCurrentStr);
    const dxMm = parseFloat($('dxSelect').value);
    const coupled = Boolean($('chkCoupled').checked);
    const includeLoopGnd = Boolean($('chkLoopGnd') && $('chkLoopGnd').checked);
    const solverOptions = getT1SolverOptions();
    const t1 = {
      ...solverOptions,
      conditions: physicsOperatingConditions(solverOptions.adv),
      intent: state.intentData,
    };
    const roiZoom = t1.roiZoom;
    const overrides = {
      ...getActiveBoundaryOverrides(net),
      ...(isCopperStressCurrent(net, currentA) ? { current_purpose: 'copper_stress' } : {}),
    };

    if (!Number.isFinite(voltageV) || voltageV <= 0) {
      showBanner('请填写大于 0 的电源电压（例如 3.3 或 5.0 V）。', 'warn', { title: '参数检查未通过' });
      $('inputVoltage').focus();
      return;
    }
    if (!isNormalized && (!Number.isFinite(currentA) || currentA <= 0)) {
      showBanner('请填写大于 0 的负载电流（例如 1.0 或 2.0 A），或留空以估算铜路载流阈值。', 'warn', { title: '参数检查未通过' });
      $('inputCurrent').focus();
      return;
    }
    if (!Number.isFinite(dxMm) || dxMm < 0.05 || dxMm > 5.0) {
      showBanner('检查精度应在 0.05 ~ 5.0 mm 之间。', 'warn', { title: '参数检查未通过' });
      return;
    }

    // A rail change can also supersede a solve while its confirmation is pending.
    const selection = state.railSelectionVersion;
    const generation = state.requestGen;
    const board = state.boardToken;
    const triggerSource = opts?.triggerSource || 'manual';
    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel: '物理检查（' + net + '）',
      dxMm,
      triggerSource,
      onResume: () => handleAnalyze(Object.assign({}, opts || {}, { triggerSource: 'manual' })),
    });
    if (!guard.allowed || state.boardDirty || state.txRunning || state.analysisRun ||
        (triggerSource === 'rail_switch' && $('thermalStudy')?.hidden === false) ||
        board !== state.boardToken ||
        selection !== state.railSelectionVersion || generation !== state.requestGen ||
        $('railSelect').value !== net) return;
    const d = resolveDeps();
    d.AppStore.patchAnalysis({ rulesDirty: false });
    const perfMode = Boolean(guard.performanceMode);
    const coarsePreview = Boolean(guard.coarsePreview && Number.isFinite(Number(guard.coarseDxMm)) && Number(guard.coarseDxMm) > 0);
    const effectiveDxMm = coarsePreview ? Number(guard.coarseDxMm) : dxMm;

    const geomKey = d.state.geometryHash || d.state.boardToken;
    const cacheKey = buildClientCacheKey(geomKey, net, voltageV, currentA, effectiveDxMm, coupled, includeLoopGnd, roiZoom, overrides, t1, perfMode);

    // 1. Check client-side LRU cache first (unless forceRefresh or boardDirty)
    if (!forceRefresh && !d.state.boardDirty) {
      const cached = cacheGet(cacheKey);
      if (cached && cached.data) {
        d.applyAnalysisResult(cached.data, 'client', net, coupled, {
          preserveInspectState: true, revealResults: triggerSource === 'manual',
        });
        return;
      }
    }

    const reqGen = (d.state.requestGen || 0) + 1;
    const run = {
      net, triggerSource, yieldedToThermal: false,
      controller: new AbortController(), coupled, received: new Set(), scrollByTab: new Map(),
      partial: null, previousProgress: d.state.analysisProgress, restoreTemperature: false,
    };
    /** @type {() => void} */
    let release;
    run.finished = new Promise((resolve) => { release = () => resolve(undefined); });
    d.AppStore.patchAnalysis({
      requestGen: reqGen,
      analysisRun: run,
      analysisProgress: null,
      activeBusyTasks: (d.state.activeBusyTasks || 0) + 1,
    });
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);
    showAnalysisProgress(run, {
      percent: 0, current_label_zh: '准备物理检查', current_detail_zh: '',
      pending_items: ['grid_roles', 'dc_ir_vias', 'rail_patches', 'return_path', 'impedance',
        'layout_audit', ...(coupled ? ['thermal_coupled'] : [])],
    });
    if ($('btnAnalyze')) $('btnAnalyze').disabled = true;
    syncDcBaselineButton();
    const modeTags = [];
    if (perfMode) modeTags.push('性能模式 · 全量求解');
    if (coarsePreview) modeTags.push('粗网格预览 ' + effectiveDxMm.toFixed(1) + ' mm');
    if (isNormalized) modeTags.push('铜路载流估算');
    if (overrides.current_purpose === 'copper_stress') modeTags.push('铜路压力试算');
    if (coupled) modeTags.push('含温升');
    if (includeLoopGnd) modeTags.push('回路压降');
    if (roiZoom) modeTags.push(t1.roiBcMode === 'schur' ? '双向耦合精算' : '热点区域精算');
    if (t1.calibrateVias) modeTags.push('过孔接触校准');
    showBanner(
      (forceRefresh ? '正在强制重新计算' : '正在检查') + '「' + net + '」' +
      (modeTags.length ? '（' + modeTags.join(' + ') + '）' : '') + '，请稍候...',
      'info'
    );

    const buildAnalyzePayload = () => {
      const adv = t1.adv;
      const basePayload = {
        board_token: state.boardToken,
        net,
        voltage_v: voltageV,
        dx_mm: effectiveDxMm,
        coupled,
        include_loop_gnd: includeLoopGnd,
        roi_zoom: roiZoom,
        roi_bc_mode: roiZoom ? t1.roiBcMode : undefined,
        calibrate_vias: t1.calibrateVias,
        port_radius_mm: adv.port_radius_mm != null ? adv.port_radius_mm : undefined,
        roi_dx_mm: adv.roi_dx_mm != null ? adv.roi_dx_mm : undefined,
        max_rails: adv.max_rails != null ? adv.max_rails : undefined,
        return_path_config: adv.return_path_config || undefined,
        skip_return_path: false,
        top_n: adv.top_n || DEFAULT_TOP_N,
        force_refresh: forceRefresh,
        include_timing: true,
        ...t1.conditions,
      };
      if (adv.return_path_config) {
        Object.assign(basePayload, adv.return_path_config);
      }
      const excitation = isNormalized ? { analysis_mode: 'normalized' } : { current_a: currentA };
      return Object.assign(basePayload, excitation, overrides);
    };

    const runRequestWithRecovery = async (path, method, body, reqOpts) => {
      // A missing job is not a missing board: never repeat a solve on a poll error.
      if (path !== '/api/v1/analyze') return bridgeRequest(path, method, body, reqOpts);
      try {
        return await bridgeRequest(path, method, body, reqOpts);
      } catch (firstErr) {
        if (run.controller.signal.aborted || reqGen !== state.requestGen) throw firstErr;
        // Transparently auto-recover once if bridge restarted and lost board_token
        const isMissingToken = firstErr && (
          firstErr.error_code === 'BOARD_TOKEN_NOT_FOUND' ||
          firstErr.error_type === 'BoardTokenNotFoundError'
        );
        if (isMissingToken && state.lastUpload?.sealed && !state.requireManualBoardRead && !state.boardDirty) {
          const origin = getValidatedBridgeBase();
          if (state.lastUpload.origin !== origin) throw firstErr;
          const recovered = await VaultSecurity.openUpload();
          const current = () => !run.controller.signal.aborted && reqGen === state.requestGen &&
            getValidatedBridgeBase() === origin && !state.requireManualBoardRead && !state.boardDirty;
          if (!recovered || recovered.origin !== origin || !current()) throw firstErr;
          showBanner('检测到求解器引擎已重启，正在自动重新同步当前 PCB 工程...', 'info');
          try {
            const restored = await inspectBoardBase64(recovered.filename, recovered.base64, {
              silent: true,
              keepAnalysis: true,
              replayingUpload: true,
              origin,
              keepGen: true,
              sample: recovered.sample,
              identity: recovered.identity,
              signal: run.controller.signal,
            });
            if (!restored?.board_token || restored.board_token !== state.boardToken || !current()) throw firstErr;
          } finally {
            recovered.base64 = null;
          }
          return bridgeRequest(path, method, { ...body, board_token: state.boardToken }, reqOpts);
        }
        throw firstErr;
      }
    };

    const resolveCacheOrigin = (resData) => {
      const cacheInfo = (resData && resData.cache) || {};
      return cacheInfo.hit
        ? (cacheInfo.source === 'disk' ? 'server_disk' : 'server_memory')
        : 'computed';
    };

    const currentRun = () => reqGen === state.requestGen && !run.controller.signal.aborted;
    try {
      await ProgressiveRunner.run({
        endpoint: '/api/v1/analyze',
        payload: buildAnalyzePayload(),
        guard, signal: run.controller.signal, requestFn: runRequestWithRecovery,
        onProgress(progress) {
          if (currentRun()) showAnalysisProgress(run, progress);
        },
        onDelta(delta, progress) {
          if (currentRun()) applyAnalysisDelta(delta, progress);
        },
        onDone(result, { fromDirect }) {
          if (!currentRun()) return;
          const data = fromDirect ? result : mergeAnalysisPatch(run.partial, result);
          if (!fromDirect && !run.received.has('dc_ir_vias') && !data.heatmaps?.length) {
            throw new Error('检查缺少直流结果，请重新计算');
          }
          d.updateServerCacheInfo?.(data);
          if (data.geometry_hash) d.AppStore.patchBoard({ geometryHash: data.geometry_hash });
          const finalCacheKey = buildClientCacheKey(
            d.state.geometryHash || d.state.boardToken, net, voltageV, currentA, dxMm,
            coupled, includeLoopGnd, roiZoom, overrides, t1, perfMode
          );
          cachePut(finalCacheKey, data);
          d.applyAnalysisResult(data, resolveCacheOrigin(data), net, coupled, {
            preserveInspectState: true, keepApplied: !!run.partial, keepDrc: !!run.partial,
            revealResults: triggerSource === 'manual',
          });
        },
      });
    } catch (err) {
      if (reqGen !== d.state.requestGen) return;
      if (run.partial) {
        d.AppStore.patchAnalysis({ analysisProgress: { ...d.state.analysisProgress, stopped: true } });
      } else {
        d.AppStore.patchAnalysis({ analysisProgress: run.previousProgress });
      }
      d.renderKpis();
      withInspectorScroll(d.renderRightPane);
      if (run.controller.signal.aborted || err.cancelled) {
        if (run.yieldedToThermal) return;
        showBanner(run.partial ? '已停止剩余子项，已完成的结果仍可查看。' : '已停止本次检查。', 'info');
        return;
      }
      const extraOpts = Object.assign(
        { onRetry: () => handleAnalyze(Object.assign({}, opts || {}, { triggerSource: 'manual' })) },
        err && (err.error_code === 'BOARD_TOKEN_NOT_FOUND' || err.httpStatus === 404)
          ? { actionLabel: '重新读取 PCB', onAction: handleReadCurrentPcb }
          : {}
      );
      showErrorBanner(err, run.partial ? '检查中断，已保留已完成的结果' : '检查未能完成', extraOpts);
    } finally {
      release();
      const finallyPatch = { activeBusyTasks: Math.max(0, (d.state.activeBusyTasks || 0) - 1) };
      endPerfTask();
      const wasActiveRun = d.state.analysisRun === run;
      if (wasActiveRun) finallyPatch.analysisRun = null;
      d.AppStore.patchAnalysis(finallyPatch);
      if (wasActiveRun) {
        if (!d.state.analysis) d.renderKpis();
        ProgressiveRunner.paint($('phyProgressiveBar'), null);
      }
      if (!d.state.txRunning && reqGen === d.state.requestGen && $('btnAnalyze')) {
        $('btnAnalyze').disabled = !d.state.boardToken || d.state.rails.length === 0;
      }
      syncDcBaselineButton();
      d.AppStore.refresh();
      EngineController.syncComputeHud();
    }
  }

  function getActiveStackupPresetLabel() {
    const sel = /** @type {HTMLSelectElement | null} */ (typeof $ === 'function' ? $('readinessStackupPreset') : null);
    if (sel && sel.value) {
      const opt = sel.selectedOptions && sel.selectedOptions[0];
      const txt = opt && opt.textContent ? String(opt.textContent).trim() : '';
      return txt || String(sel.value).trim();
    }
    const intentPreset = state.intentData && state.intentData.stackup_preset
      ? String(state.intentData.stackup_preset).trim()
      : '';
    if (intentPreset) return intentPreset;
    const summaryPreset = state.boardSummary && state.boardSummary.stackup_preset
      ? String(state.boardSummary.stackup_preset).trim()
      : '';
    return summaryPreset || '自动识别';
  }

  function captureDcBaseline(data) {
    if (!data || typeof data !== 'object') return null;
    const s = data.summary || {};
    const inputs = data.__solvedInputs && typeof data.__solvedInputs === 'object' ? data.__solvedInputs : {};
    const t = edsNum(s.peak_temp_c);
    const amb = edsNum(inputs.ambientTempC != null ? inputs.ambientTempC : s.ambient_temp_c);
    const effAmb = amb != null ? amb : 25;
    const rise = edsNum(s.peak_temp_rise_c) != null
      ? edsNum(s.peak_temp_rise_c)
      : (t != null ? t - effAmb : null);
    const isNorm = Boolean(
      inputs.isNormalized != null
        ? inputs.isNormalized
        : (s.health_basis === 'unit_current_trial' || (s.precheck && s.precheck.mode === 'normalized'))
    );
    const includeLoopGnd = inputs.includeLoopGnd != null
      ? Boolean(inputs.includeLoopGnd)
      : Boolean(edsNum(s.loop_drop_mv) != null || ($('chkLoopGnd') && $('chkLoopGnd').checked));
    const coupled = inputs.coupled != null
      ? Boolean(inputs.coupled)
      : Boolean(s.coupled != null ? s.coupled : (t != null || rise != null));
    return {
      summary: {
        max_drop_mv: edsNum(s.max_drop_mv),
        peak_j_a_per_mm2: edsNum(s.peak_j_a_per_mm2),
        peak_temp_c: t,
        peak_temp_rise_c: rise,
        loop_drop_mv: edsNum(s.loop_drop_mv),
        overloaded_vias_count: edsNum(s.overloaded_vias_count),
      },
      solvedInputs: {
        net: String(inputs.net || s.net || ($('railSelect') && $('railSelect').value) || ''),
        voltageV: edsNum(inputs.voltageV != null ? inputs.voltageV : s.voltage_v),
        currentA: isNorm ? null : edsNum(inputs.currentA != null ? inputs.currentA : s.current_a),
        isNormalized: isNorm,
        currentPurpose: inputs.currentPurpose || (s.precheck && s.precheck.current_purpose) || null,
        ambientTempC: effAmb,
        dxMm: edsNum(inputs.dxMm),
        coupled,
        includeLoopGnd,
        roiZoom: Boolean(inputs.roiZoom),
      },
      solvedGeomKey: String(data.__solvedGeomKey || state.geometryHash || state.boardToken || ''),
      stackupLabel: getActiveStackupPresetLabel(),
      boardIdentity: {
        documentUuid: String(state.loadedDocumentUuid || (state.loadedBoardIdentity && state.loadedBoardIdentity.documentUuid) || ''),
        projectUuid: String((state.loadedBoardIdentity && state.loadedBoardIdentity.projectUuid) || ''),
        filename: String(state.filename || ''),
      },
      pinnedAt: new Date().toISOString(),
    };
  }

  function shouldClearDcBaselineForBoard(nextIdentity, nextFilename) {
    const base = state.dcBaseline;
    if (!base) return false;
    const prev = base.boardIdentity || {};
    const prevDoc = String(prev.documentUuid || '');
    const prevProj = String(prev.projectUuid || '');
    const nextDoc = String((nextIdentity && nextIdentity.documentUuid) || '');
    const nextProj = String((nextIdentity && nextIdentity.projectUuid) || '');
    if (prevDoc || nextDoc) {
      return !(prevDoc && nextDoc && prevDoc === nextDoc && prevProj === nextProj);
    }
    const prevFile = String(prev.filename || '');
    const nextFile = String(nextFilename || '');
    if (prevFile && nextFile) {
      return prevFile !== nextFile;
    }
    return true;
  }

  function getDcBaselineComparison(analysisData) {
    const base = state.dcBaseline;
    if (!base) return null;
    const s = (analysisData && analysisData.summary) || {};
    const curInputs = (analysisData && analysisData.__solvedInputs) || {};
    const curNet = String(
      curInputs.net || s.net || ($('railSelect') && $('railSelect').value) || ''
    );
    const baseNet = String((base.solvedInputs && base.solvedInputs.net) || '');
    const hasCurrentRun = Boolean(analysisData && typeof analysisData === 'object');
    const curNorm = hasCurrentRun
      ? Boolean(
          curInputs.isNormalized != null
            ? curInputs.isNormalized
            : (s.health_basis === 'unit_current_trial' || (s.precheck && s.precheck.mode === 'normalized'))
        )
      : Boolean(base.solvedInputs && base.solvedInputs.isNormalized);
    const baseNorm = Boolean(base.solvedInputs && base.solvedInputs.isNormalized);
    const netMismatch = Boolean(curNet && baseNet && curNet !== baseNet);
    const modeMismatch = hasCurrentRun && curNorm !== baseNorm;
    const incomparable = netMismatch || modeMismatch;
    const reason = netMismatch
      ? ('网络不一致（基准 ' + baseNet + ' ≠ 当前 ' + curNet + '）')
      : (modeMismatch ? '试算模式不一致（1 A 试算 ≠ 定电流求解）' : '');
    const bs = base.summary || {};
    return {
      baseline: base,
      incomparable,
      netMismatch,
      modeMismatch,
      reason,
      drop: incomparable ? null : edsNum(bs.max_drop_mv),
      j: incomparable ? null : edsNum(bs.peak_j_a_per_mm2),
      tmax: incomparable ? null : edsNum(bs.peak_temp_c),
      dt: incomparable ? null : edsNum(bs.peak_temp_rise_c),
    };
  }

  function formatDcBaselineSummary(baseline) {
    if (!baseline) return { shortText: '', fullTooltip: '' };
    const inp = baseline.solvedInputs || {};
    const parts = [];
    if (inp.net) parts.push(inp.net);
    if (baseline.stackupLabel) parts.push(baseline.stackupLabel);
    if (inp.voltageV != null && Number.isFinite(Number(inp.voltageV))) {
      parts.push(fmtNum(inp.voltageV, 2) + ' V');
    }
    if (inp.isNormalized) {
      parts.push('1 A 试算');
    } else if (inp.currentA != null && Number.isFinite(Number(inp.currentA))) {
      parts.push(fmtNum(inp.currentA, 2) + ' A');
    }
    if (inp.ambientTempC != null && Number.isFinite(Number(inp.ambientTempC))) {
      parts.push(fmtNum(inp.ambientTempC, 0) + ' °C');
    }
    parts.push(inp.includeLoopGnd ? '含地回路' : '不含地回路');
    const tipParts = [
      '基准网络: ' + (inp.net || '—'),
      '叠层预设: ' + (baseline.stackupLabel || '自动识别'),
      '电压: ' + (inp.voltageV != null ? fmtNum(inp.voltageV, 2) + ' V' : '—'),
      '电流: ' + (inp.isNormalized ? '1 A 试算' : (inp.currentA != null ? fmtNum(inp.currentA, 2) + ' A' : '—')),
      '环境温度: ' + (inp.ambientTempC != null ? fmtNum(inp.ambientTempC, 1) + ' °C' : '25 °C'),
      '地回路: ' + (inp.includeLoopGnd ? '含地回路压降' : '不含地回路'),
      '温升耦合: ' + (inp.coupled ? '开启' : '未开启'),
    ];
    if (inp.dxMm != null && Number.isFinite(Number(inp.dxMm))) {
      tipParts.push('网格精度: ' + fmtNum(inp.dxMm, 2) + ' mm');
    }
    return {
      shortText: '基准: ' + parts.join(' · '),
      fullTooltip: tipParts.join(' | '),
    };
  }

  function syncDcBaselineButton() {
    const btn = /** @type {HTMLButtonElement | null} */ (typeof $ === 'function' ? $('btnDcBaseline') : null);
    if (!btn) return;
    const pinned = Boolean(state.dcBaseline);
    const solving = Boolean(state.analysisRun);
    btn.disabled = solving || (!pinned && !state.analysis);
    btn.setAttribute('aria-pressed', String(pinned));
    btn.textContent = pinned ? '已设基准' : '设为基准';
    btn.title = pinned
      ? '已固定对比基准，点击清除基准'
      : '将当前压降求解结果固定为对比基准，修改叠层、电流、地回路、环境温度或改板后即时查看指标变化';
  }

  function pinDcBaseline() {
    if (!state.analysis || state.analysisRun) return false;
    AppStore.patchAnalysis({ dcBaseline: captureDcBaseline(state.analysis) }, { silent: true });
    syncDcBaselineButton();
    if (typeof renderKpis === 'function') renderKpis();
    if (typeof renderRightPane === 'function') renderRightPane();
    AppStore.refresh();
    return Boolean(state.dcBaseline);
  }

  function clearDcBaseline() {
    if (!state.dcBaseline) return false;
    AppStore.patchAnalysis({ dcBaseline: null }, { silent: true });
    syncDcBaselineButton();
    if (typeof renderKpis === 'function') renderKpis();
    if (typeof renderRightPane === 'function') renderRightPane();
    AppStore.refresh();
    return true;
  }

  function toggleDcBaseline() {
    if (state.analysisRun) return false;
    if (state.dcBaseline) return clearDcBaseline();
    return pinDcBaseline();
  }

  function analysisProgressLabel(run) {
    const p = run.progress;
    return p ? '求解中 ' + Math.round(p.percent || 0) + '% · ' + ProgressiveRunner.formatEta(p.eta_ms, true) : '求解中…';
  }

  function cancelAnalysis(deps) {
    const d = resolveDeps(deps);
    if (d.state.analysisRun) d.state.analysisRun.controller.abort();
  }

    return {
      resolveDeps, resetDeps,
      getPhysicsAdvSolverOptions, isCopperStressCurrent, applyPhysicsOperatingPoint,
      getT1SolverOptions, cacheGet, cachePut, invalidateBoardClientCache,
      pendingAnalysisTab, selectAnalysisMode, withInspectorScroll,
      envelopeSummaryText, applyAnalysisResult: applyAnalysisResultImpl, handleAnalyze,
      analysisProgressLabel, cancelAnalysis,
      getActiveStackupPresetLabel, captureDcBaseline, shouldClearDcBaselineForBoard,
      getDcBaselineComparison, formatDcBaselineSummary, syncDcBaselineButton,
      pinDcBaseline, clearDcBaseline, toggleDcBaseline,
    };
  })();

  var {
    getPhysicsAdvSolverOptions, isCopperStressCurrent, applyPhysicsOperatingPoint,
    getT1SolverOptions, cacheGet, cachePut, invalidateBoardClientCache,
    pendingAnalysisTab, selectAnalysisMode, withInspectorScroll,
    envelopeSummaryText, applyAnalysisResult, handleAnalyze,
    analysisProgressLabel, cancelAnalysis,
    getActiveStackupPresetLabel, captureDcBaseline, shouldClearDcBaselineForBoard,
    getDcBaselineComparison, formatDcBaselineSummary, syncDcBaselineButton,
    pinDcBaseline, clearDcBaseline, toggleDcBaseline,
  } = PhysicsAnalysis;
