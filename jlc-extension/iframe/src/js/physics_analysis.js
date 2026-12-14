  function getT1SolverOptions() {
    const roiZoom = Boolean($('chkRoiZoom') && $('chkRoiZoom').checked);
    const calibrateVias = Boolean($('chkCalibrateVias') && $('chkCalibrateVias').checked);
    const rawMode = ($('selRoiBcMode') && $('selRoiBcMode').value) || 'schur';
    const roiBcMode = (roiZoom && calibrateVias)
      ? 'schur'
      : (rawMode === 'flux_matched' ? 'flux_matched' : 'schur');
    return { roiZoom, roiBcMode, calibrateVias };
  }

  // ===== Bug 3: Client-side LRU Cache + Force Refresh + Auto-Recovery =====
  function buildClientCacheKey(geomKey, net, voltageV, currentA, dxMm, coupled, loopGnd, roiZoom, overrides, t1Opts) {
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
      String(DEFAULT_TOP_N),
      ovSig,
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

  function applyAnalysisResult(data, origin, net, coupled, opts) {
    const o = opts || {};
    if (data && typeof data === 'object' && !data.__edsReceivedAt) {
      data.__edsReceivedAt = new Date().toISOString();
    }
    state.analysis = data;
    state.lastCacheOrigin = origin;
    setParseWarnings('analyze', data && data.parse_warnings);
    if (!o.keepDrc) state.lastDrcReport = null;
    state.activeTarget = null;
    if (!o.keepApplied) state.appliedPatchIds = new Set();
    state.dcViaStudyResult = null;
    state.jointSynthesisResult = null;
    state.whatIfResult = null;
    state.whatIfStale = false;
    state.hoveredPatchId = null;
    state.envelopeQuestionDismissed = false;
    hideCanvasTooltip();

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
    if (!state.activeLayer || !layers.includes(state.activeLayer)) {
      state.activeLayer = layers.length > 0 ? layers[0] : null;
    }
    if (!coupled && state.activeMode === 'temp_c') {
      state.activeMode = 'drop_mv';
      syncModeTabs();
    }
    // Patches start unselected: the user opts in to every board modification.
    state.selectedPatchIds = new Set();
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
    if (state.workspaceError) {
      showBanner(state.workspaceError, 'warn', { detail: state.workspaceErrorDetail });
      return;
    }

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
    const level = s.health_level === 'error' ? 'warn' : 'ok';
    const sce = s.safe_current_envelope;
    if (s.health_basis === 'unit_current_trial' && sce && sce.summary_zh) {
      showBanner('检查完成：' + sce.summary_zh + skipNote + coarsenNote, level);
    } else {
      showBanner(
        '检查完成：' + net + ' 最大压降 ' + fmtNum(s.max_drop_mv, 1) + ' mV' + pctStr + loopNote + roiNote + skipNote + coarsenNote,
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

    const geomKey = state.geometryHash || state.boardToken;
    const cacheKey = buildClientCacheKey(geomKey, net, voltageV, currentA, dxMm, coupled, includeLoopGnd, roiZoom, overrides, t1);

    // 1. Check client-side LRU cache first (unless forceRefresh or boardDirty)
    if (!forceRefresh && !state.boardDirty) {
      const cached = cacheGet(cacheKey);
      if (cached && cached.data) {
        applyAnalysisResult(cached.data, 'client', net, coupled);
        return;
      }
    }

    const reqGen = ++state.requestGen;
    const run = { controller: new AbortController(), started: Date.now() };
    state.analysisRun = run;
    const tick = () => {
      const button = $('btnPhysicsPrimary');
      if (button) button.textContent = analysisProgressLabel(run);
    };
    const ticker = setInterval(tick, 1000);
    if ($('btnAnalyze')) $('btnAnalyze').disabled = true;
    state.activeBusyTasks += 1;
    AppStore.refresh();
    const modeTags = [];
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

    const runRequest = async () => {
      const ruleOverrides = typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload() : null;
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
        skip_return_path: false,
        top_n: DEFAULT_TOP_N,
        force_refresh: forceRefresh,
        include_timing: true,
        ambient_temp_c: ruleOverrides && Number.isFinite(ruleOverrides.ambient_temp_c) ? ruleOverrides.ambient_temp_c : 25.0,
        rule_overrides: ruleOverrides || undefined,
      };
      if (isNormalized) {
        basePayload.analysis_mode = 'normalized';
      } else {
        basePayload.current_a = currentA;
      }
      const payload = Object.assign(basePayload, overrides);
      return await bridgeRequest('/api/v1/analyze', 'POST', payload, { signal: run.controller.signal });
    };

    try {
      let data;
      try {
        data = await runRequest();
      } catch (firstErr) {
        if (run.controller.signal.aborted || reqGen !== state.requestGen) return;
        // Transparently auto-recover once if bridge restarted and lost board_token
        const isMissingToken = firstErr && (
          firstErr.error_code === 'BOARD_TOKEN_NOT_FOUND' ||
          firstErr.error_type === 'BoardTokenNotFoundError' ||
          firstErr.httpStatus === 404
        );
        if (isMissingToken && state.lastUpload && state.lastUpload.sealed) {
          const recovered = await VaultSecurity.openUpload();
          if (!recovered || run.controller.signal.aborted || reqGen !== state.requestGen) return;
          showBanner('检测到本地引擎已重启，正在自动重新同步当前 PCB 工程...', 'info');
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
          if (run.controller.signal.aborted || reqGen !== state.requestGen) return;
          data = await runRequest();
        } else {
          throw firstErr;
        }
      }
      if (run.controller.signal.aborted || reqGen !== state.requestGen) {
        return; // Stale response from an earlier board/request
      }

      if (data.geometry_hash) {
        state.geometryHash = data.geometry_hash;
      }
      const finalGeomKey = state.geometryHash || state.boardToken;
      const finalCacheKey = buildClientCacheKey(finalGeomKey, net, voltageV, currentA, dxMm, coupled, includeLoopGnd, roiZoom, overrides, t1);
      cachePut(finalCacheKey, data);

      const cacheInfo = data.cache || {};
      const origin = cacheInfo.hit
        ? (cacheInfo.source === 'disk' ? 'server_disk' : 'server_memory')
        : 'computed';
      applyAnalysisResult(data, origin, net, coupled);
      otaController.confirmTask();
    } catch (err) {
      if (run.controller.signal.aborted || reqGen !== state.requestGen) return;
      const extraOpts = (err && (err.error_code === 'BOARD_TOKEN_NOT_FOUND' || err.httpStatus === 404))
        ? { actionLabel: '重新读取 PCB', onAction: handleReadCurrentPcb }
        : {};
      showErrorBanner(err, '检查未能完成', extraOpts);
    } finally {
      clearInterval(ticker);
      state.analysisRun = null;
      state.activeBusyTasks = Math.max(0, state.activeBusyTasks - 1);
      if (!state.txRunning && reqGen === state.requestGen) {
        if ($('btnAnalyze')) $('btnAnalyze').disabled = !state.boardToken || state.rails.length === 0;
      }
      AppStore.refresh();
    }
  }


  function analysisProgressLabel(run) {
    return '求解中… ' + Math.floor((Date.now() - run.started) / 1000) + ' s';
  }

  function cancelAnalysis() {
    if (!state.analysisRun) return;
    state.analysisRun.controller.abort();
    showBanner('已取消等待。可以调整条件后重新「同步并检查」。', 'info');
  }
