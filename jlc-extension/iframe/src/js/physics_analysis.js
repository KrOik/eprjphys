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
        advSig = JSON.stringify(t1.adv);
      } catch (_e) {
        advSig = '';
      }
    }
    return [
      String(geomKey || ''),
      String(net || ''),
      Number(voltageV).toFixed(6),
      currentA == null ? 'normalized' : Number(currentA).toFixed(6),
      Number(dxMm).toFixed(6),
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

  function applyAnalysisResult(data, origin, net, coupled, opts) {
    const o = opts || {};
    const preserveInspect = Boolean(o.preserveInspectState);
    const prevActiveMode = preserveInspect ? state.activeMode : null;
    const prevActiveTarget = preserveInspect ? state.activeTarget : null;
    const prevSelectedPatchIds = preserveInspect && state.selectedPatchIds instanceof Set
      ? new Set(state.selectedPatchIds)
      : null;
    const prevHoveredPatchId = preserveInspect ? state.hoveredPatchId : null;

    if (data && typeof data === 'object' && !data.__edsReceivedAt) {
      data.__edsReceivedAt = new Date().toISOString();
    }
    state.analysis = data;
    state.lastCacheOrigin = origin;
    setParseWarnings('analyze', data && data.parse_warnings);
    if (!o.keepDrc) state.lastDrcReport = null;
    state.activeTarget = preserveInspect ? prevActiveTarget : null;
    if (!o.keepApplied) state.appliedPatchIds = new Set();
    if (!preserveInspect) {
      state.dcViaStudyResult = null;
      state.jointSynthesisResult = null;
      state.whatIfResult = null;
      state.whatIfStale = false;
      state.hoveredPatchId = null;
      state.envelopeQuestionDismissed = false;
      hideCanvasTooltip();
    }

    if (data.roles && typeof data.roles === 'object' && !state.intentDirty && !state.railRolesByNet[net]) {
      const seeded = seedRailRolesFromRails([Object.assign({ net }, data.roles)]);
      if (seeded[net] && seeded[net].length > 0) {
        state.railRolesByNet[net] = seeded[net];
        renderRoleEditor();
      }
    }

    const layers = Array.isArray(data.layers) && data.layers.length > 0
      ? data.layers
      : (Array.isArray(data.heatmaps) ? data.heatmaps.map((h) => h.layer) : []);
    // A manually selected scene layer can be absent from sparse solver heatmaps.
    if (state.userPickedLayerNet !== net || !state.activeLayer) {
      const primary = data.summary?.primary_layer || getNetLayerProfile(net).primary_layer;
      if (primary && (!layers.length || layers.includes(primary))) state.activeLayer = primary;
      else if (layers.length && !layers.includes(state.activeLayer)) state.activeLayer = layers[0];
    }
    renderRailQuickBar();
    if (prevActiveMode && (coupled || prevActiveMode !== 'temp_c')) {
      state.activeMode = prevActiveMode;
    }
    if (!coupled && state.activeMode === 'temp_c') {
      state.activeMode = 'drop_mv';
      syncModeTabs();
    }
    // Patches start unselected unless preserving user selection from Phase-1 progressive preview.
    if (prevSelectedPatchIds && prevSelectedPatchIds.size > 0) {
      const validPatchIds = new Set(
        (Array.isArray(data.patches) ? data.patches : [])
          .map((p) => p && p.id)
          .filter(Boolean)
      );
      state.selectedPatchIds = new Set(
        Array.from(prevSelectedPatchIds).filter((id) => validPatchIds.has(id))
      );
      state.hoveredPatchId = (prevHoveredPatchId && validPatchIds.has(prevHoveredPatchId))
        ? prevHoveredPatchId
        : null;
    } else {
      state.selectedPatchIds = new Set();
      if (preserveInspect) state.hoveredPatchId = null;
    }
    state.patchApplyConfirmPending = false;

    renderKpis();
    renderLayerTabs();
    renderHeatmap();
    renderRightPane();
    AppStore.refresh();

    const s = data.summary || {};
    const cacheMeta = data.cache || {};
    updateCachePill(origin, {
      age_s: cacheMeta.age_s,
      elapsed_ms: s.elapsed_ms != null ? s.elapsed_ms : cacheMeta.compute_elapsed_ms,
    });

    if (o.silentBanner) return;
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
    const completion = resultLabel + '：';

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
    const perfNote = Boolean(s.performance_mode || data.performance_mode) ? '（性能模式 · 全量求解）' : '';
    const level = s.health_level === 'error' ? 'warn' : 'ok';
    const sce = s.safe_current_envelope;
    if (s.health_basis === 'unit_current_trial' && sce && sce.summary_zh) {
      showBanner(completion + sce.summary_zh + perfNote + skipNote + coarsenNote, level);
    } else {
      showBanner(
        completion + net + ' 最大压降 ' + fmtNum(s.max_drop_mv, 1) + ' mV' + pctStr + loopNote + roiNote + perfNote + skipNote + coarsenNote,
        level
      );
    }
  }

  async function handleAnalyze(opts) {
    const forceRefresh = Boolean((opts && opts.forceRefresh) || state.rulesDirty);
    state.rulesDirty = false;
    if (state.txRunning || state.analysisRun) return;
    if (!state.boardToken) {
      showBanner('请先点击右上角「同步并检查」或「打开本地文件...」导入工程。', 'warn');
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
    const t1 = getT1SolverOptions();
    const roiZoom = t1.roiZoom;
    const overrides = getActiveBoundaryOverrides(net);

    if (!Number.isFinite(voltageV) || voltageV <= 0) {
      showBanner('请填写大于 0 的电源电压（例如 3.3 或 5.0 V）。', 'warn', { title: '参数检查未通过' });
      $('inputVoltage').focus();
      return;
    }
    if (!isNormalized && (!Number.isFinite(currentA) || currentA <= 0)) {
      showBanner('请填写大于 0 的负载电流（例如 1.0 或 2.0 A），或留空以自动反推安全承载力。', 'warn', { title: '参数检查未通过' });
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
    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel: '物理检查（' + net + '）',
      dxMm,
      triggerSource: (opts && opts.triggerSource) || 'manual',
      onResume: () => handleAnalyze(Object.assign({}, opts || {}, { triggerSource: 'manual' })),
    });
    if (!guard.allowed || state.txRunning || state.analysisRun ||
        selection !== state.railSelectionVersion || generation !== state.requestGen ||
        $('railSelect').value !== net) return;
    const perfMode = Boolean(guard.performanceMode);
    const isLarge = Boolean(guard && guard.assessment && guard.assessment.isLarge);

    const geomKey = state.geometryHash || state.boardToken;
    const cacheKey = buildClientCacheKey(geomKey, net, voltageV, currentA, dxMm, coupled, includeLoopGnd, roiZoom, overrides, t1, perfMode);

    // 1. Check client-side LRU cache first (unless forceRefresh or boardDirty)
    if (!forceRefresh && !state.boardDirty) {
      const cached = cacheGet(cacheKey);
      if (cached && cached.data) {
        applyAnalysisResult(cached.data, 'client', net, coupled);
        return;
      }
    }

    const reqGen = ++state.requestGen;
    const run = { net, controller: new AbortController(), started: Date.now(), phase1Rendered: false };
    state.analysisRun = run;
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);
    const tick = () => {
      if (state.analysisRun !== run) return;
      const button = $('btnPhysicsPrimary');
      if (button) button.textContent = analysisProgressLabel(run);
    };
    const ticker = setInterval(tick, 1000);
    if ($('btnAnalyze')) $('btnAnalyze').disabled = true;
    state.activeBusyTasks += 1;
    AppStore.refresh();
    const modeTags = [];
    if (perfMode) modeTags.push('性能模式 · 全量求解');
    if (isNormalized) modeTags.push('安全承载力反推');
    if (coupled) modeTags.push('含温升');
    if (includeLoopGnd) modeTags.push('回路压降');
    if (roiZoom) modeTags.push(t1.roiBcMode === 'schur' ? '双向耦合精算' : '热点区域精算');
    if (t1.calibrateVias) modeTags.push('过孔接触校准');
    showBanner(
      (forceRefresh ? '正在强制重新计算' : '正在检查') + '「' + net + '」' +
      (modeTags.length ? '（' + modeTags.join(' + ') + '）' : '') + '，请稍候...',
      'info'
    );

    const buildAnalyzePayload = (extraFields) => {
      const ruleOverrides = typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload() : null;
      const adv = (t1 && t1.adv) || getPhysicsAdvSolverOptions();
      const effectiveAmb = adv.ambient_temp_c != null
        ? adv.ambient_temp_c
        : (ruleOverrides && Number.isFinite(ruleOverrides.ambient_temp_c) ? ruleOverrides.ambient_temp_c : 25.0);
      const basePayload = {
        board_token: state.boardToken,
        net,
        voltage_v: voltageV,
        dx_mm: dxMm,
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
        ambient_temp_c: effectiveAmb,
        rule_overrides: ruleOverrides || undefined,
      };
      if (adv.return_path_config) {
        Object.assign(basePayload, adv.return_path_config);
      }
      if (isNormalized) {
        basePayload.analysis_mode = 'normalized';
      } else {
        basePayload.current_a = currentA;
      }
      const payload = PerformanceGuard.applyPayload(Object.assign(basePayload, overrides), guard);
      return extraFields ? Object.assign({}, payload, extraFields) : payload;
    };

    const runRequestWithRecovery = async (extraFields) => {
      const reqOpts = PerformanceGuard.mergeRequestOptions({ signal: run.controller.signal }, guard);
      try {
        return await bridgeRequest('/api/v1/analyze', 'POST', buildAnalyzePayload(extraFields), reqOpts);
      } catch (firstErr) {
        if (run.controller.signal.aborted || reqGen !== state.requestGen) throw firstErr;
        // Transparently auto-recover once if bridge restarted and lost board_token
        const isMissingToken = firstErr && (
          firstErr.error_code === 'BOARD_TOKEN_NOT_FOUND' ||
          firstErr.error_type === 'BoardTokenNotFoundError' ||
          firstErr.httpStatus === 404
        );
        if (isMissingToken && state.lastUpload && state.lastUpload.sealed) {
          const recovered = await VaultSecurity.openUpload();
          if (!recovered || run.controller.signal.aborted || reqGen !== state.requestGen) throw firstErr;
          showBanner('检测到求解器引擎已重启，正在自动重新同步当前 PCB 工程...', 'info');
          await inspectBoardBase64(recovered.filename, recovered.base64, {
            silent: true,
            keepAnalysis: true,
            replayingUpload: true,
            keepGen: true,
            sample: recovered.sample,
            identity: recovered.identity,
            signal: run.controller.signal,
          });
          recovered.base64 = null;
          if (run.controller.signal.aborted || reqGen !== state.requestGen) throw firstErr;
          return await bridgeRequest('/api/v1/analyze', 'POST', buildAnalyzePayload(extraFields), reqOpts);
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

    try {
      if (isLarge) {
        // Phase 1: Fast rail electro-thermal solve + rail patches (~2s), deferring board-wide audits
        const phase1Data = await runRequestWithRecovery({
          skip_return_path: true,
          skip_board_audits: true,
        });
        if (run.controller.signal.aborted || reqGen !== state.requestGen) return;
        if (typeof updateServerCacheInfo === 'function') {
          updateServerCacheInfo(phase1Data);
        }
        if (phase1Data && phase1Data.geometry_hash) {
          state.geometryHash = phase1Data.geometry_hash;
        }
        run.phase1Origin = resolveCacheOrigin(phase1Data);
        applyAnalysisResult(phase1Data, run.phase1Origin, net, coupled, {
          silentBanner: true,
        });
        run.phase1Rendered = true;
        showBanner(
          '当前网络「' + net + '」电热场' + (cacheHitText(run.phase1Origin) || '已就绪') +
          '，正在后台补全全板跨分割、阻抗与布线复核…',
          'info'
        );

        // Phase 2: Full board audits (return-path, impedance, layout) + seamless merge
        const fullData = await runRequestWithRecovery(null);
        if (run.controller.signal.aborted || reqGen !== state.requestGen) return;
        if (typeof updateServerCacheInfo === 'function') {
          updateServerCacheInfo(fullData);
        }
        if (fullData && fullData.geometry_hash) {
          state.geometryHash = fullData.geometry_hash;
        }
        const finalGeomKey = state.geometryHash || state.boardToken;
        const finalCacheKey = buildClientCacheKey(
          finalGeomKey, net, voltageV, currentA, dxMm, coupled, includeLoopGnd, roiZoom, overrides, t1, perfMode
        );
        cachePut(finalCacheKey, fullData);
        applyAnalysisResult(fullData, resolveCacheOrigin(fullData), net, coupled, {
          phase1Origin: run.phase1Origin,
          keepDrc: true,
          keepApplied: true,
          preserveInspectState: true,
        });
        otaController.confirmTask();
      } else {
        const data = await runRequestWithRecovery(null);
        if (run.controller.signal.aborted || reqGen !== state.requestGen) {
          return; // Stale response from an earlier board/request
        }
        if (typeof updateServerCacheInfo === 'function') {
          updateServerCacheInfo(data);
        }
        if (data.geometry_hash) {
          state.geometryHash = data.geometry_hash;
        }
        const finalGeomKey = state.geometryHash || state.boardToken;
        const finalCacheKey = buildClientCacheKey(
          finalGeomKey, net, voltageV, currentA, dxMm, coupled, includeLoopGnd, roiZoom, overrides, t1, perfMode
        );
        cachePut(finalCacheKey, data);
        applyAnalysisResult(data, resolveCacheOrigin(data), net, coupled);
        otaController.confirmTask();
      }
    } catch (err) {
      if (run.controller.signal.aborted || reqGen !== state.requestGen) return;
      if (run.phase1Rendered) {
        const rawDetail = (err && (err.user_message || err.message))
          ? String(err.user_message || err.message).trim()
          : '';
        const suffix = rawDetail ? '（' + rawDetail + '）' : '';
        showBanner(
          '当前网络「' + net + '」电热场' + (cacheHitText(run.phase1Origin) || '结果已保留') +
          '；后台全板跨分割、阻抗与布线复核未完成' + suffix + '。',
          'warn'
        );
        return;
      }
      const extraOpts = (err && (err.error_code === 'BOARD_TOKEN_NOT_FOUND' || err.httpStatus === 404))
        ? { actionLabel: '重新读取 PCB', onAction: handleReadCurrentPcb }
        : {};
      showErrorBanner(err, '检查未能完成', extraOpts);
    } finally {
      clearInterval(ticker);
      endPerfTask();
      state.activeBusyTasks = Math.max(0, state.activeBusyTasks - 1);
      // An aborted request can finish after its successor is already running.
      if (state.analysisRun === run) {
        state.analysisRun = null;
        if (!state.txRunning && $('btnAnalyze')) {
          $('btnAnalyze').disabled = !state.boardToken || state.rails.length === 0;
        }
      }
      AppStore.refresh();
    }
  }


  function analysisProgressLabel(run) {
    return '求解中… ' + Math.floor((Date.now() - run.started) / 1000) + ' s';
  }

  function cancelAnalysis() {
    if (!state.analysisRun) return;
    const hadPhase1 = Boolean(state.analysisRun.phase1Rendered);
    state.analysisRun.controller.abort();
    if (hadPhase1) {
      showBanner('已停止后台全板复核，当前网络电热场与补丁结果已保留。', 'warn');
    } else {
      showBanner('已取消等待。可以调整条件后重新「同步并检查」。', 'info');
    }
  }
