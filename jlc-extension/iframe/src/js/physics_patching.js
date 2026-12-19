  // ===== DRC Fingerprint Diffing + Transactional Via Patching =====
  function buildDrcFingerprint(item) {
    if (item == null) return '';
    if (typeof item !== 'object') return String(item);
    const rule = item.rule || item.ruleName || item.type || item.category || item.errorType || item.name || '';
    const net = item.net || item.netName || '';
    const layer = item.layer || item.layerName || item.layerId || (item.layerIds || []).join(',');
    const obj = item.objectId || item.primitiveId || item.id || item.uuid || item.obj1 || '';
    const other = item.obj2 || '';
    const position = item.position || item;
    const x = position.x != null && Number.isFinite(Number(position.x)) ? Number(position.x).toFixed(1) : '';
    const y = position.y != null && Number.isFinite(Number(position.y)) ? Number(position.y).toFixed(1) : '';
    const msg = item.message || item.description || item.title || '';
    return [rule, net, layer, obj, other, x, y, msg].join('|');
  }

  function extractDrcInfo(drcResult) {
    if (drcResult == null) return { count: 0, incomplete: true, fingerprints: null };
    if (typeof drcResult === 'number') return { count: drcResult, incomplete: false, fingerprints: null };
    if (Array.isArray(drcResult)) {
      const fpMap = new Map();
      for (const it of drcResult) {
        const fp = buildDrcFingerprint(it);
        fpMap.set(fp, (fpMap.get(fp) || 0) + 1);
      }
      return { count: drcResult.length, incomplete: false, fingerprints: fpMap };
    }
    if (typeof drcResult === 'object') {
      const incomplete = drcResult.state === 'incomplete' || Number(drcResult.failedItems || 0) > 0;
      const list = Array.isArray(drcResult.violations) ? drcResult.violations
        : Array.isArray(drcResult.errors) ? drcResult.errors
        : Array.isArray(drcResult.items) ? drcResult.items
        : Array.isArray(drcResult.list) ? drcResult.list
        : null;
      if (list) {
        const fpMap = new Map();
        for (const it of list) {
          const fp = buildDrcFingerprint(it);
          fpMap.set(fp, (fpMap.get(fp) || 0) + 1);
        }
        return { count: list.length, incomplete, fingerprints: fpMap };
      }
      if (typeof drcResult.totalCount === 'number') return { count: drcResult.totalCount, incomplete, fingerprints: null };
      if (typeof drcResult.errorCount === 'number') return { count: drcResult.errorCount, incomplete, fingerprints: null };
      if (typeof drcResult.count === 'number') return { count: drcResult.count, incomplete, fingerprints: null };
      if (typeof drcResult.total === 'number') return { count: drcResult.total, incomplete, fingerprints: null };
      if (drcResult.result) return extractDrcInfo(drcResult.result);
    }
    return { count: 0, incomplete: true, fingerprints: null };
  }

  function countNewlyIntroducedDrcErrors(beforeInfo, afterInfo) {
    if (beforeInfo.fingerprints && afterInfo.fingerprints) {
      let added = 0;
      for (const [fp, afterCnt] of afterInfo.fingerprints.entries()) {
        const beforeCnt = beforeInfo.fingerprints.get(fp) || 0;
        if (afterCnt > beforeCnt) {
          added += (afterCnt - beforeCnt);
        }
      }
      return added;
    }
    return Math.max(0, afterInfo.count - beforeInfo.count);
  }

  function getSelectedCandidatePatches(opts) {
    return ((state.analysis && state.analysis.patches) || []).filter(
      (p) => (opts && opts.preview ? isPatchPreviewable(p) : isPatchSelectable(p)) && state.selectedPatchIds.has(p.patch_id) && !state.appliedPatchIds.has(p.patch_id)
    );
  }

  function buildCandidateViaPayload(patches) {
    return (patches || []).map((p) => ({
      patch_id: p.patch_id,
      kind: p.kind,
      net: p.net,
      x_mm: p.x_mm != null && Number.isFinite(Number(p.x_mm))
        ? Number(p.x_mm)
        : (Number(p.x_mil || 0) / MIL_PER_MM),
      y_mm: p.y_mm != null && Number.isFinite(Number(p.y_mm))
        ? Number(p.y_mm)
        : (Number(p.y_mil || 0) / MIL_PER_MM),
      x_mil: p.x_mil,
      y_mil: p.y_mil,
      drill_mm: p.drill_mm != null && Number.isFinite(Number(p.drill_mm))
        ? Number(p.drill_mm)
        : (p.hole_mil ? Number(p.hole_mil) / MIL_PER_MM : 0.3),
      pad_mm: p.pad_mm != null && Number.isFinite(Number(p.pad_mm))
        ? Number(p.pad_mm)
        : (p.diameter_mil ? Number(p.diameter_mil) / MIL_PER_MM : 0.6),
      hole_mil: p.hole_mil,
      diameter_mil: p.diameter_mil,
      start_layer: p.start_layer,
      end_layer: p.end_layer,
    }));
  }

  function inferShoveOffsetDirection(p) {
    const routes = Array.isArray(p && p.routes_mm)
      ? p.routes_mm
      : (p && p.params && Array.isArray(p.params.routes_mm) ? p.params.routes_mm : []);
    for (let i = 0; i < routes.length; i += 1) {
      const r = routes[i];
      if (!r || !Array.isArray(r.original) || r.original.length < 4 || !Array.isArray(r.points) || r.points.length < 3) {
        continue;
      }
      const ox = (Number(r.original[0]) + Number(r.original[2])) / 2;
      const oy = (Number(r.original[1]) + Number(r.original[3])) / 2;
      let bestDx = 0;
      let bestDy = 0;
      let bestDist = 0;
      for (let j = 1; j < r.points.length - 1; j += 1) {
        const pt = r.points[j];
        if (!Array.isArray(pt) || pt.length < 2) continue;
        const dx = Number(pt[0]) - ox;
        const dy = Number(pt[1]) - oy;
        const ax = Number(r.original[2]) - Number(r.original[0]);
        const ay = Number(r.original[3]) - Number(r.original[1]);
        const alen = Math.hypot(ax, ay);
        if (!(alen > 1e-6)) continue;
        const nx = -ay / alen;
        const ny = ax / alen;
        const signed = (Number(pt[0]) - Number(r.original[0])) * nx + (Number(pt[1]) - Number(r.original[1])) * ny;
        if (Math.abs(signed) > bestDist) {
          bestDist = Math.abs(signed);
          bestDx = signed * nx;
          bestDy = signed * ny;
        }
      }
      if (bestDist > 1e-4) {
        if (Math.abs(bestDx) >= Math.abs(bestDy)) {
          return bestDx >= 0 ? '+X 侧' : '-X 侧';
        }
        return bestDy >= 0 ? '+Y 侧' : '-Y 侧';
      }
    }
    return '';
  }

  function computeStrapLengthMm(p) {
    const routes = Array.isArray(p && p.routes_mm)
      ? p.routes_mm
      : (p && p.params && Array.isArray(p.params.routes_mm) ? p.params.routes_mm : []);
    if (routes.length > 0 && routes[0] && Array.isArray(routes[0].points) && routes[0].points.length >= 2) {
      let total = 0;
      const pts = routes[0].points;
      for (let i = 1; i < pts.length; i += 1) {
        total += Math.hypot(Number(pts[i][0]) - Number(pts[i - 1][0]), Number(pts[i][1]) - Number(pts[i - 1][1]));
      }
      if (Number.isFinite(total) && total > 0) return total;
    }
    if (Array.isArray(p && p.start_mm) && Array.isArray(p && p.end_mm)) {
      const d = Math.hypot(Number(p.end_mm[0]) - Number(p.start_mm[0]), Number(p.end_mm[1]) - Number(p.start_mm[1]));
      if (Number.isFinite(d) && d > 0) return d;
    }
    return null;
  }

  function formatLinePatchSpec(p) {
    if (!p) return '';
    const kind = String(p.kind || '').toLowerCase();
    if (kind !== 'widen_trace' && kind !== 'shove_trace' && kind !== 'add_copper_strap') return '';
    const params = p.params && typeof p.params === 'object' ? p.params : {};
    const targetMm = p.target_width_mm != null
      ? Number(p.target_width_mm)
      : (params.target_width_mm != null
        ? Number(params.target_width_mm)
        : (p.target_width_mil != null ? Number(p.target_width_mil) / MIL_PER_MM : NaN));
    const origMm = p.original_width_mm != null
      ? Number(p.original_width_mm)
      : (p.current_width_mm != null
        ? Number(p.current_width_mm)
        : (params.original_width_mm != null ? Number(params.original_width_mm) : NaN));

    if (kind === 'shove_trace') {
      const widthPart = Number.isFinite(origMm) && Number.isFinite(targetMm)
        ? fmtNum(origMm, 2) + ' → ' + fmtNum(targetMm, 2) + ' mm'
        : (Number.isFinite(targetMm) ? '目标线宽 ' + fmtNum(targetMm, 2) + ' mm' : '线宽未提供');
      const offMm = p.max_offset_mm != null
        ? Number(p.max_offset_mm)
        : (params.max_offset_mm != null ? Number(params.max_offset_mm) : NaN);
      const dir = inferShoveOffsetDirection(p);
      const offPart = Number.isFinite(offMm) && offMm > 0
        ? ' · 偏心让位 ' + (dir ? dir + ' ' : '') + fmtNum(offMm, 2) + ' mm · 45° 过渡'
        : ' · 45° 过渡';
      const segCnt = Number(p.segment_count || (Array.isArray(p.routes_mm) ? p.routes_mm.length : 1));
      const chainNote = segCnt > 1 ? ' · ' + segCnt + ' 段' : '';
      const txNote = (typeof hasTraceApi === 'function' && hasTraceApi() && typeof hasTraceCreateApi === 'function' && hasTraceCreateApi())
        ? ' · DRC 校验应用'
        : ' · 手动调整';
      return '偏心让位加宽 · ' + widthPart + offPart + chainNote + txNote;
    }

    if (kind === 'add_copper_strap') {
      const lenMm = computeStrapLengthMm(p);
      const neckMm = p.neck_width_mm != null
        ? Number(p.neck_width_mm)
        : (params.neck_width_mm != null ? Number(params.neck_width_mm) : NaN);
      const layerTxt = p.layer ? formatLayerDisplay(p.layer, p.layer_display) : '';
      const parts = ['局部咽喉补铜'];
      if (Number.isFinite(targetMm)) parts.push('补铜宽 ' + fmtNum(targetMm, 2) + ' mm');
      if (lenMm != null) parts.push('长 ' + fmtNum(lenMm, 2) + ' mm');
      if (layerTxt) parts.push(layerTxt);
      if (Number.isFinite(neckMm) && neckMm > 0) parts.push('细颈 ' + fmtNum(neckMm, 2) + ' mm 补强');
      const txNote = (typeof hasTraceCreateApi === 'function' && hasTraceCreateApi())
        ? ' · DRC 校验应用'
        : ' · 手动调整';
      return parts.join(' · ') + txNote;
    }

    const wStr = Number.isFinite(targetMm)
      ? (Number.isFinite(origMm) ? fmtNum(origMm, 2) + ' → ' + fmtNum(targetMm, 2) + ' mm' : '目标线宽 ' + fmtNum(targetMm, 2) + ' mm')
      : '目标线宽未提供';
    const segCnt = Number(p.segment_count || (Array.isArray(p.segments_mm) ? p.segments_mm.length : 1));
    const chainNote = segCnt > 1 ? ' · 整条 ' + segCnt + ' 段走线' : '';
    const txNote = (typeof hasTraceApi === 'function' && hasTraceApi())
      ? ' · DRC 校验应用'
      : ' · 手动调整';
    return '加宽走线 · ' + wStr + chainNote + txNote;
  }

  function buildNativeApplyPatchPayload(p) {
    const kind = String((p && p.kind) || 'add_current_via').toLowerCase();
    if (kind === 'shove_trace' || kind === 'add_copper_strap') {
      const params = p.params && typeof p.params === 'object' ? p.params : {};
      return {
        patch_id: p.patch_id,
        kind,
        net: p.net,
        layer: p.layer,
        layer_id: p.layer_id != null ? p.layer_id : wtLayerId(p),
        routes_mm: p.routes_mm || params.routes_mm,
        routes_mil: p.routes_mil || params.routes_mil,
        start_mm: p.start_mm || params.start_mm,
        end_mm: p.end_mm || params.end_mm,
        start_mil: p.start_mil,
        end_mil: p.end_mil,
        target_width_mm: p.target_width_mm != null ? p.target_width_mm : params.target_width_mm,
        target_width_mil: p.target_width_mil,
        original_width_mm: p.original_width_mm != null ? p.original_width_mm : p.current_width_mm,
        neck_width_mm: p.neck_width_mm != null ? p.neck_width_mm : params.neck_width_mm,
        max_offset_mm: p.max_offset_mm != null ? p.max_offset_mm : params.max_offset_mm,
        match_tol_mil: p.match_tol_mil,
      };
    }
    if (kind === 'widen_trace') {
      const wg = resolveWidenGeometry(p);
      return {
        patch_id: p.patch_id,
        kind,
        net: p.net,
        layer: p.layer,
        layer_id: p.layer_id != null ? p.layer_id : wtLayerId(p),
        start_mil: wg.start ? [wg.start.x, wg.start.y] : p.start_mil,
        end_mil: wg.end ? [wg.end.x, wg.end.y] : p.end_mil,
        x_mil: wg.mid ? wg.mid.x : p.x_mil,
        y_mil: wg.mid ? wg.mid.y : p.y_mil,
        target_width_mil: Number.isFinite(wg.targetW) ? wg.targetW : p.target_width_mil,
        match_tol_mil: p.match_tol_mil,
      };
    }
    return {
      patch_id: p.patch_id,
      kind,
      net: p.net,
      x_mil: p.x_mil != null ? Number(p.x_mil) : (Number(p.x_mm || 0) * MIL_PER_MM),
      y_mil: p.y_mil != null ? Number(p.y_mil) : (Number(p.y_mm || 0) * MIL_PER_MM),
      hole_mil: p.hole_mil != null ? Number(p.hole_mil) : (Number(p.drill_mm || 0.3) * MIL_PER_MM),
      diameter_mil: p.diameter_mil != null ? Number(p.diameter_mil) : (Number(p.pad_mm || 0.6) * MIL_PER_MM),
      layer_id: p.layer_id,
      stub_width_mil: p.stub_width_mil,
      stub_points_mil: p.stub_points_mil,
    };
  }

  async function handleWhatIfPrecheck() {
    if (state.txRunning || state.whatIfRunning) return;
    if (!state.boardToken || !state.analysis) {
      showBanner('请先完成一次电源检查，再进行虚拟试算。', 'warn');
      return;
    }
    const patches = getSelectedCandidatePatches({ preview: true });
    const analysis = state.analysis;
    const boardToken = state.boardToken;
    const unchanged = () => state.analysis === analysis && state.boardToken === boardToken &&
      patches.length === getSelectedCandidatePatches({ preview: true }).length &&
      patches.every(p=>state.selectedPatchIds.has(p.patch_id));
    if (patches.length === 0) {
      showBanner('请先勾选要试算的改板建议。', 'warn');
      return;
    }
    const net = (state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
    const voltageV = parseFloat($('inputVoltage').value) || 3.3;
    const currentA = parseFloat($('inputCurrent').value) || 1.0;
    const dxMm = parseFloat($('dxSelect').value) || 0.5;
    const coupled = Boolean($('chkCoupled').checked);
    const includeLoopGnd = Boolean($('chkLoopGnd') && $('chkLoopGnd').checked);
    const t1 = typeof getT1SolverOptions === 'function'
      ? getT1SolverOptions()
      : { roiZoom: Boolean($('chkRoiZoom') && $('chkRoiZoom').checked), roiBcMode: 'schur', calibrateVias: false };
    const roiZoom = t1.roiZoom;
    const overrides = getActiveBoundaryOverrides(net);

    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel: '虚拟预演试算（' + net + '）',
      dxMm,
      triggerSource: 'manual',
      onResume: () => handleWhatIfPrecheck(),
    });
    if (!guard.allowed || !unchanged()) return;
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);

    state.whatIfRunning = true;
    state.activeBusyTasks += 1;
    updatePatchSelectionToolbarInPlace();
    showBanner('正在试算 ' + patches.length + ' 项改板建议' + (guard.performanceMode ? '（性能模式 · 全量求解）' : '') + '…', 'info');
    try {
      const ruleOverrides = typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload() : null;
      const reqPayload = PerformanceGuard.applyPayload(Object.assign(
        {
          board_token: state.boardToken,
          net,
          voltage_v: voltageV,
          current_a: currentA,
          dx_mm: dxMm,
          coupled,
          include_loop_gnd: includeLoopGnd,
          roi_zoom: roiZoom,
          roi_bc_mode: roiZoom ? t1.roiBcMode : undefined,
          calibrate_vias: t1.calibrateVias,
          candidate_vias: buildCandidateViaPayload(patches.filter((p) => !isLinePatch(p))),
          include_return_path: true,
          candidate_patches: patches.filter(isLinePatch),
          rule_overrides: ruleOverrides || undefined,
        },
        overrides
      ), guard);
      const data = await bridgeRequest('/api/v1/what-if', 'POST', reqPayload, PerformanceGuard.mergeRequestOptions({}, guard));
      if (!unchanged()) {
        showBanner('当前 PCB、检查结果或选中的建议已变化，请重新试算。', 'warn');
        return;
      }
      state.whatIfResult = data;
      state.whatIfStale = false;
      const paired = typeof PhysicsPanel !== 'undefined' && PhysicsPanel.compare(data,patches);
      const bDrop = data.before && data.before.max_drop_mv;
      const aDrop = data.after && data.after.max_drop_mv;
      const dPct = data.delta && data.delta.max_drop_pct;
      const pctText = dPct != null && Number.isFinite(Number(dPct))
        ? ' (' + (Number(dPct) > 0 ? '+' : '') + Number(dPct).toFixed(1) + '%)'
        : '';
      if (paired) hideBanner();
      else showBanner(
        '试算完成，预计压降 ' + fmtNum(bDrop, 1) + ' → ' + fmtNum(aDrop, 1) + ' mV' + pctText + '，未修改 PCB。',
        'ok'
      );
      renderRightPane();
      scheduleHeatmapRender();
      otaController.confirmTask();
    } catch (err) {
      showErrorBanner(err, '试算失败');
    } finally {
      endPerfTask();
      state.whatIfRunning = false;
      state.activeBusyTasks = Math.max(0, state.activeBusyTasks - 1);
      updatePatchSelectionToolbarInPlace();
    }
  }

  async function handleDcViaStudyPreview(customVias) {
    if (state.txRunning || state.dcViaStudyRunning) return;
    if (!state.boardToken || !state.analysis) {
      showBanner('请先完成一次电源检查，再预览压降。', 'warn');
      return;
    }
    const custom = Array.isArray(customVias) && customVias.length > 0;
    const patches = custom ? [] : getSelectedCandidatePatches({ preview: true });
    const widths = patches.filter(isLinePatch);
    const candidateVias = custom ? customVias : buildCandidateViaPayload(patches.filter((p) => !isLinePatch(p)));
    if (!candidateVias.length && !widths.length) {
      showBanner('请勾选至少 1 个走线优化、咽喉补铜或添加过孔的建议。', 'warn');
      return;
    }
    const net = (state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
    const voltageV = parseFloat($('inputVoltage').value) || 3.3;
    const currentA = parseFloat($('inputCurrent').value) || 1.0;
    const dxMm = parseFloat($('dxSelect').value) || 0.5;
    const overrides = getActiveBoundaryOverrides(net);

    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel: '直流过孔压降预览（' + net + '）',
      dxMm,
      triggerSource: 'manual',
      onResume: () => handleDcViaStudyPreview(customVias),
    });
    if (!guard.allowed) return;
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);

    const analysis = state.analysis;
    state.dcViaStudyRunning = true;
    state.activeBusyTasks += 1;
    updatePatchSelectionToolbarInPlace();
    try {
      const reqPayload = PerformanceGuard.applyPayload(Object.assign(
        {
          board_token: state.boardToken,
          net,
          voltage_v: voltageV,
          current_a: currentA,
          dx_mm: dxMm,
          ambient_temp_c: 25.0,
          candidate_vias: candidateVias,
          candidate_patches: widths,
        },
        overrides
      ), guard);
      const data = await bridgeRequest('/api/v1/study/dc-via/preview', 'POST', reqPayload, PerformanceGuard.mergeRequestOptions({}, guard));
      if (analysis !== state.analysis || reqPayload.board_token !== state.boardToken) return;
      if (!custom) {
        const selected = getSelectedCandidatePatches({ preview: true });
        if (selected.length !== patches.length || selected.some((p, i) => p.patch_id !== patches[i].patch_id)) return;
      }
      state.dcViaStudyResult = data;
      if (data && data.rebuild_required) {
        showBanner(
          '当前修改超出固定晶格增量预览范围（' + (data.error || '需完整重算') + '），请使用「先试算」执行完整重建。',
          'warn'
        );
      } else if (data && data.ok) {
        const hitTag = data.study_cache_hit ? '复用分解' : '首次分解';
        showBanner(
          '压降预览（' + hitTag + ' · ' + fmtNum(data.elapsed_ms, 1) + ' ms）：压降 ' +
            fmtNum(data.baseline_drop_mv, 2) + ' → ' + fmtNum(data.updated_drop_mv, 2) +
            ' mV（节省 ' + fmtNum(data.saved_mv, 2) + ' mV），未修改 PCB。',
          'ok'
        );
      }
      renderRightPane();
    } catch (err) {
      showErrorBanner(err, '压降预览失败');
    } finally {
      endPerfTask();
      state.dcViaStudyRunning = false;
      state.activeBusyTasks = Math.max(0, state.activeBusyTasks - 1);
      updatePatchSelectionToolbarInPlace();
    }
  }

  async function handleJointSynthesisPreview() {
    if (state.txRunning || state.jointSynthesisRunning) return;
    if (!state.boardToken || !state.analysis) {
      showBanner('请先完成一次电源检查，再运行联合预算寻优。', 'warn');
      return;
    }
    const form = state.jointSynthForm || { K: 2, W: 2, M: 1, dropMv: '', includeReturnDc: false, includePdn: true };
    const kVal = parseInt(form.K, 10);
    const wVal = parseInt(form.W, 10);
    const mVal = parseInt(form.M, 10);
    const K = Number.isFinite(kVal) ? Math.max(0, Math.min(32, kVal)) : 0;
    const W = Number.isFinite(wVal) ? Math.max(0, Math.min(32, wVal)) : 0;
    const M = Number.isFinite(mVal) ? Math.max(0, Math.min(32, mVal)) : 0;
    if (K + W + M <= 0) {
      showBanner('请至少为过孔 (K)、加宽走线 (W) 或电容换料 (M) 设置一项大于 0 的预算。', 'warn');
      return;
    }
    if (K + W + M > 48) {
      showBanner('联合预算总数 (K + W + M) 不能超过 48。', 'warn');
      return;
    }
    const dropStr = String(form.dropMv != null ? form.dropMv : '').trim();
    let targetDropMv = null;
    if (dropStr !== '') {
      const parsed = parseFloat(dropStr);
      if (!Number.isFinite(parsed) || parsed <= 0) {
        showBanner('目标压降须为大于 0 的正数 (mV)，或留空自动最小化。', 'warn');
        return;
      }
      targetDropMv = parsed;
    }

    const net = (state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
    const voltageV = parseFloat($('inputVoltage').value) || 3.3;
    const currentA = parseFloat($('inputCurrent').value) || 1.0;
    const dxMm = parseFloat($('dxSelect').value) || 0.5;
    const rawOverrides = getActiveBoundaryOverrides(net) || {};
    const safeOverrides = {};
    for (const k of ['source_refs', 'sink_refs', 'sink_currents', 'sink_weights']) {
      if (rawOverrides[k] !== undefined) safeOverrides[k] = rawOverrides[k];
    }

    const jointCfg = {
      budget: { K, W, M },
      include_return_dc: Boolean(form.includeReturnDc),
    };
    const targets = {};
    if (targetDropMv != null) targets.drop_mv = targetDropMv;
    const parseMaskVal = (raw) => {
      const s = String(raw || '').trim();
      if (!s) return null;
      if (s.startsWith('[') || s.startsWith('{')) {
        try { return JSON.parse(s); } catch (_e) { return null; }
      }
      const n = Number(s);
      return Number.isFinite(n) && n > 0 ? n : null;
    };
    const loopMask = parseMaskVal(form.loopMask);
    if (loopMask != null) targets.loop_mask = loopMask;
    const transferMask = parseMaskVal(form.transferMask);
    if (transferMask != null) targets.transfer_mask = transferMask;
    const pdnMask = parseMaskVal(form.pdnMask);
    if (pdnMask != null) targets.pdn_mask = pdnMask;
    if (Object.keys(targets).length > 0) jointCfg.targets = targets;

    const weights = {};
    for (const [fk, tk] of [['wDrop', 'dc_drop'], ['wLoss', 'loss'], ['wLoop', 'loop'], ['wTransfer', 'transfer'], ['wPdn', 'pdn']]) {
      const v = String(form[fk] != null ? form[fk] : '').trim();
      if (v !== '' && Number.isFinite(Number(v)) && Number(v) >= 0) weights[tk] = Number(v);
    }
    if (Object.keys(weights).length > 0) jointCfg.weights = weights;

    const acCfg = {};
    const acMin = parseFloat(form.acFminHz);
    const acMax = parseFloat(form.acFmaxHz);
    if (Number.isFinite(acMin) && acMin > 0 && Number.isFinite(acMax) && acMax > acMin) {
      acCfg.band_hz = [acMin, acMax];
    }
    if (Object.keys(acCfg).length > 0) jointCfg.ac = acCfg;

    if (form.includePdn || pdnMask != null || String(form.sourceRMohm || '').trim() || String(form.sourceLNh || '').trim()) {
      const pdnFmin = parseFloat(form.pdnFminHz);
      const pdnFmax = parseFloat(form.pdnFmaxHz);
      const pdnCfg = {
        band_hz: [
          Number.isFinite(pdnFmin) && pdnFmin > 0 ? pdnFmin : 1e5,
          Number.isFinite(pdnFmax) && pdnFmax > 0 ? pdnFmax : 3e7,
        ],
      };
      const srcR = parseFloat(form.sourceRMohm);
      const srcL = parseFloat(form.sourceLNh);
      if (Number.isFinite(srcR) && srcR >= 0) pdnCfg.source_r_mohm = srcR;
      if (Number.isFinite(srcL) && srcL >= 0) pdnCfg.source_l_nh = srcL;
      jointCfg.pdn = pdnCfg;
    }
    if (form.viaSource && form.viaSource !== 'auto') jointCfg.via_source = form.viaSource;
    const swPasses = parseInt(form.swapPasses, 10);
    if (Number.isFinite(swPasses) && swPasses >= 0) jointCfg.swap_passes = swPasses;
    const catRaw = String(form.mlccCatalogJson || '').trim();
    if (catRaw) {
      try {
        const parsedCat = JSON.parse(catRaw);
        if (Array.isArray(parsedCat) && parsedCat.length > 0) jointCfg.catalog = parsedCat;
      } catch (_e) {
        showBanner('自定义 MLCC 料库 JSON 格式无效，请检查后重试。', 'warn');
        return;
      }
    }

    const ruleOverrides = typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload() : null;
    const ambTemp = ruleOverrides && Number.isFinite(ruleOverrides.ambient_temp_c) ? ruleOverrides.ambient_temp_c : 25.0;

    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel: '联合预算寻优（' + net + '）',
      dxMm,
      triggerSource: 'manual',
      onResume: () => handleJointSynthesisPreview(),
    });
    if (!guard.allowed) return;
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);

    const analysisRef = state.analysis;
    const boardTokenRef = state.boardToken;
    state.jointSynthesisRunning = true;
    state.activeBusyTasks += 1;
    renderRightPane();
    showBanner(
      '正在执行联合预算寻优（过孔 K=' + K + ' · 扩线 W=' + W + ' · 换料 M=' + M + '）' +
      (guard.performanceMode ? '（性能模式 · 全量求解）' : '') + '…',
      'info'
    );

    try {
      const reqPayload = PerformanceGuard.applyPayload(Object.assign(
        {
          board_token: boardTokenRef,
          net,
          voltage_v: voltageV,
          current_a: currentA,
          dx_mm: dxMm,
          ambient_temp_c: ambTemp,
          joint_synthesis: jointCfg,
          rule_overrides: ruleOverrides || undefined,
        },
        safeOverrides
      ), guard);
      const data = await bridgeRequest(
        '/api/v1/study/dc-via/preview',
        'POST',
        reqPayload,
        PerformanceGuard.mergeRequestOptions({ timeoutMs: 120000 }, guard)
      );
      if (analysisRef !== state.analysis || boardTokenRef !== state.boardToken) return;
      state.jointSynthesisResult = data;
      if (data && data.rebuild_required) {
        showBanner('联合寻优超出固定网格校验范围：' + (data.error || '请调整预算或精度后重试。'), 'warn');
      } else if (data && data.ok) {
        const bDrop = data.baseline && data.baseline.drop_mv;
        const aDrop = data.after && data.after.drop_mv;
        const used = data.used || {};
        showBanner(
          '联合预算寻优完成（已用 K=' + (used.K || 0) + ' / W=' + (used.W || 0) + ' / M=' + (used.M || 0) + '）：压降 ' +
          fmtNum(bDrop, 2) + ' → ' + fmtNum(aDrop, 2) + ' mV（节省 ' + fmtNum(data.saved_mv, 2) + ' mV），未修改 PCB。',
          'ok'
        );
      }
      renderRightPane();
      scheduleHeatmapRender();
      otaController.confirmTask();
    } catch (err) {
      showErrorBanner(err, '联合预算寻优失败');
    } finally {
      endPerfTask();
      state.jointSynthesisRunning = false;
      state.activeBusyTasks = Math.max(0, state.activeBusyTasks - 1);
      renderRightPane();
    }
  }

  function normalizeCapSpecForIntent(params, existing) {
    const src = (params && params.model_spec && typeof params.model_spec === 'object')
      ? params.model_spec
      : (params && typeof params === 'object' ? params : {});
    const prev = (existing && typeof existing === 'object') ? existing : {};
    const out = {};
    const nomF = src.nominal_f != null ? Number(src.nominal_f)
      : (params && params.nominal_f != null ? Number(params.nominal_f)
        : (params && params.c_nf != null ? Number(params.c_nf) * 1e-9
          : (prev.nominal_f != null ? Number(prev.nominal_f)
            : (prev.c_nf != null ? Number(prev.c_nf) * 1e-9 : NaN))));
    if (Number.isFinite(nomF) && nomF > 0) out.nominal_f = nomF;
    const ratedV = src.rated_v != null ? src.rated_v : (params && params.rated_v != null ? params.rated_v : prev.rated_v);
    if (ratedV != null && Number.isFinite(Number(ratedV)) && Number(ratedV) > 0) out.rated_v = Number(ratedV);
    const diel = src.dielectric != null ? src.dielectric : (params && params.dielectric != null ? params.dielectric : prev.dielectric);
    if (typeof diel === 'string' && diel.trim()) out.dielectric = diel.trim();
    const tol = src.tolerance != null ? src.tolerance : prev.tolerance;
    if (tol != null && tol !== '') out.tolerance = tol;
    const esrOhm = src.esr_ohm != null ? Number(src.esr_ohm)
      : (params && params.esr_ohm != null ? Number(params.esr_ohm)
        : (params && params.esr_mohm != null ? Number(params.esr_mohm) * 1e-3
          : (prev.esr_ohm != null ? Number(prev.esr_ohm)
            : (prev.esr_mohm != null ? Number(prev.esr_mohm) * 1e-3 : NaN))));
    if (Number.isFinite(esrOhm) && esrOhm >= 0) out.esr_ohm = esrOhm;
    const eslH = src.esl_h != null ? Number(src.esl_h)
      : (params && params.esl_h != null ? Number(params.esl_h)
        : (params && params.esl_nh != null ? Number(params.esl_nh) * 1e-9
          : (prev.esl_h != null ? Number(prev.esl_h)
            : (prev.esl_nh != null ? Number(prev.esl_nh) * 1e-9 : NaN))));
    if (Number.isFinite(eslH) && eslH >= 0) out.esl_h = eslH;
    if (Array.isArray(src.bias_curve)) out.bias_curve = src.bias_curve;
    else if (Array.isArray(prev.bias_curve)) out.bias_curve = prev.bias_curve;
    if (Array.isArray(src.temperature_curve)) out.temperature_curve = src.temperature_curve;
    else if (Array.isArray(prev.temperature_curve)) out.temperature_curve = prev.temperature_curve;
    const aging = src.aging_pct_decade != null ? src.aging_pct_decade : prev.aging_pct_decade;
    if (aging != null && Number.isFinite(Number(aging))) out.aging_pct_decade = Number(aging);
    const hours = src.hours != null ? src.hours : prev.hours;
    if (hours != null && Number.isFinite(Number(hours))) out.hours = Number(hours);
    const kappa = src.kappa_rated != null ? src.kappa_rated : prev.kappa_rated;
    if (kappa != null && Number.isFinite(Number(kappa))) out.kappa_rated = Number(kappa);
    const spice = src.spice != null ? src.spice : prev.spice;
    if (typeof spice === 'string' && spice.trim()) out.spice = spice.trim();
    const partStr = (typeof src.part === 'string' && src.part.trim())
      ? src.part.trim()
      : (params && typeof params.mpn === 'string' && params.mpn.trim()
        ? params.mpn.trim()
        : (params && typeof params.part === 'string' && params.part.trim()
          ? params.part.trim()
          : (typeof prev.part === 'string' && prev.part.trim() ? prev.part.trim() : '')));
    if (partStr) out.part = partStr;
    return out;
  }

  async function handleWriteJointMlccToIntent() {
    const js = state.jointSynthesisResult;
    if (!state.boardToken || !js) return;
    let nextIntent = js.updated_intent && typeof js.updated_intent === 'object'
      ? JSON.parse(JSON.stringify(js.updated_intent))
      : (typeof buildIntentPayloadForSave === 'function'
          ? buildIntentPayloadForSave()
          : JSON.parse(JSON.stringify(state.intentData || { schema_version: '0.2' })));
    if (!js.updated_intent && Array.isArray(js.patches)) {
      const mlccList = js.patches.filter((p) => p && (p.kind === 'fit_mlcc' || p.kind === 'replace_mlcc'));
      if (!nextIntent.models || typeof nextIntent.models !== 'object') nextIntent.models = {};
      if (!nextIntent.models.capacitors || typeof nextIntent.models.capacitors !== 'object') nextIntent.models.capacitors = {};
      for (const p of mlccList) {
        const params = p.params && typeof p.params === 'object' ? p.params : {};
        const ref = String(params.refdes || '').trim();
        if (!ref) continue;
        nextIntent.models.capacitors[ref] = normalizeCapSpecForIntent(params, nextIntent.models.capacitors[ref]);
        if (nextIntent.c_at_bias && typeof nextIntent.c_at_bias === 'object') {
          delete nextIntent.c_at_bias[ref];
        }
      }
    }
    try {
      const body = { board_token: state.boardToken, intent: nextIntent, save_to_disk: true };
      const pathInput = $('intentPathInput') ? $('intentPathInput').value.trim() : '';
      if (pathInput) body.intent_path = pathInput;
      const resp = await bridgeRequest('/api/v1/intent', 'POST', body, { timeoutMs: 15000 });
      if (resp && resp.intent) state.intentData = resp.intent;
      if (resp && resp.saved_path) state.intentPath = resp.saved_path;
      state.intentDirty = false;
      if (typeof renderIntentDrawer === 'function') renderIntentDrawer();
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
        EpTelemetry.track('extension.joint_write_intent', {});
      }
      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
        EpConfigBus.emitChange(['power_intent'], { source: 'joint_synthesis', reason: 'write_mlcc_selection' });
      }
      showBanner('已将电容选型写回电源意图' + (resp && resp.saved_path ? '（' + resp.saved_path + '）' : '') + '。', 'ok');
    } catch (err) {
      showErrorBanner(err, '写回电容选型至电源意图失败');
    }
  }

  async function runPostPatchAutoRecheck(beforeSnap, appliedEntries, opts) {
    const o = opts || {};
    if (!beforeSnap || !canLocateBoardInEda()) return false;
    if (!hasEda() || !eda.sys_FileManager || typeof eda.sys_FileManager.getDocumentFile !== 'function') {
      return false;
    }
    showBanner('步骤 5/5：正在自动重读改板后 PCB 并复检对比...', 'info');
    const edaCtx = await readEdaProjectContext();
    const identity = beforeSnap.identity || state.loadedBoardIdentity;
    if (identity.documentUuid && edaCtx.documentUuid !== identity.documentUuid) {
      throw new Error('请切回刚刚修复的 PCB 页面再复检。');
    }
    const exportBase = sanitizeExportBaseName(edaCtx.boardName || state.filename);
    const docFile = await eda.sys_FileManager.getDocumentFile(exportBase, undefined, 'epro2');
    if (!docFile) {
      throw new Error('未能重新导出改板后的 PCB 文档，请点击「重新读取」手动复检。');
    }
    const fname = (docFile && docFile.name) ? docFile.name : (exportBase + '.epro2');
    const b64 = await fileOrBlobToBase64(docFile);
    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel: '改板后自动复检（' + (beforeSnap.net || 'PCB') + '）',
      dxMm: beforeSnap.dxMm,
      triggerSource: 'manual',
      onResume: () => runPostPatchAutoRecheck(beforeSnap, appliedEntries, opts),
    });
    if (!guard.allowed) return false;
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);
    const reqBody = PerformanceGuard.applyPayload(Object.assign(
      {
        before_board_token: beforeSnap.boardToken,
        before_summary: beforeSnap.summary || undefined,
        content_base64: b64,
        filename: fname,
        project_uuid: identity.projectUuid,
        document_uuid: identity.documentUuid,
        project_name: identity.projectName,
        net: beforeSnap.net,
        voltage_v: beforeSnap.voltageV,
        current_a: beforeSnap.currentA,
        dx_mm: beforeSnap.dxMm,
        coupled: beforeSnap.coupled,
        include_loop_gnd: beforeSnap.includeLoopGnd,
        roi_zoom: beforeSnap.roiZoom,
        roi_bc_mode: beforeSnap.roiZoom ? (beforeSnap.roiBcMode || ($('selRoiBcMode') && $('selRoiBcMode').value) || 'schur') : undefined,
        calibrate_vias: beforeSnap.calibrateVias != null ? Boolean(beforeSnap.calibrateVias) : Boolean($('chkCalibrateVias') && $('chkCalibrateVias').checked),
        applied_patches: appliedEntries || beforeSnap.appliedPatches || [],
        rule_overrides: typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload() : undefined,
      },
      beforeSnap.overrides || {}
    ), guard);
    const requestGen = state.requestGen;
    let rec;
    try {
      rec = await bridgeRequest('/api/v1/recheck', 'POST', reqBody, PerformanceGuard.mergeRequestOptions({}, guard));
    } finally {
      endPerfTask();
    }
    if (requestGen !== state.requestGen || !await VaultSecurity.sealUpload(
      { filename: fname, base64: b64, identity }, () => requestGen === state.requestGen
    )) return false;
    if (rec.board_token) state.boardToken = rec.board_token;
    if (rec.geometry_hash) state.geometryHash = rec.geometry_hash;
    state.filename = fname;
    state.boardDirty = false;
    updateDirtyUi();

    state.comparisonResult = {
      mode: 'post_patch',
      net: beforeSnap.net,
      before_board_token: beforeSnap.boardToken,
      after_board_token: rec.board_token || state.boardToken,
      before: rec.before || beforeSnap.summary || {},
      after: rec.after || (rec.analysis && rec.analysis.summary) || {},
      delta: rec.delta || {},
      comparison: rec.comparison || null,
      applied_patches: appliedEntries || beforeSnap.appliedPatches || [],
    };
    state.dcViaStudyResult = null;
    state.jointSynthesisResult = null;
    state.whatIfResult = null;
    state.whatIfStale = false;

    if (rec.analysis && typeof rec.analysis === 'object') {
      applyAnalysisResult(rec.analysis, 'computed', beforeSnap.net, beforeSnap.coupled, {
        keepDrc: true,
        keepApplied: false,
        silentBanner: true,
      });
    } else {
      renderKpis();
      renderHeatmap();
      renderRightPane();
    }

    const bDrop = state.comparisonResult.before.max_drop_mv;
    const aDrop = state.comparisonResult.after.max_drop_mv;
    const dPct = state.comparisonResult.delta.max_drop_pct;
    const bVias = state.comparisonResult.before.overloaded_vias_count;
    const aVias = state.comparisonResult.after.overloaded_vias_count;
    const pctStr = dPct != null && Number.isFinite(Number(dPct))
      ? ' (' + (Number(dPct) > 0 ? '+' : '') + Number(dPct).toFixed(1) + '%)'
      : '';
    const viaStr = bVias != null && aVias != null ? (' · 过载过孔 ' + bVias + ' → ' + aVias) : '';
    if (state.vcs.repoRoot) vcsRefreshAll({ silent: true });
    if (rec.workspace_error) {
      showBanner(rec.workspace_error, 'warn', { detail: rec.workspace_error_detail });
    } else if (!o.silentBanner) {
      showBanner(
        '补孔 + DRC + 自动复检闭环完成！ΔV: ' + fmtNum(bDrop, 1) + ' → ' + fmtNum(aDrop, 1) + ' mV' + pctStr + viaStr + (rec.workspace_snapshot ? '。已保存修复快照。' : '。'),
        'ok',
        {
          title: '改板实测对比就绪',
          actionLabel: '导出离线报告',
          onAction: handleExportComparisonHtml,
        }
      );
    }
    return true;
  }

  async function handleExportComparisonHtml() {
    if (state.exportingReport) return;
    if (!state.boardToken && !state.comparisonResult) {
      showBanner('请先完成分析或改板复检后再导出离线对比报告。', 'warn');
      return;
    }
    const comp = state.comparisonResult || null;
    const wi = state.whatIfResult || null;
    const net = (comp && comp.net) || (wi && wi.net) || (state.analysis && state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
    const voltageV = parseFloat($('inputVoltage').value) || 3.3;
    const currentA = parseFloat($('inputCurrent').value) || 1.0;
    const dxMm = parseFloat($('dxSelect').value) || 0.5;
    const coupled = Boolean($('chkCoupled').checked);
    const overrides = getActiveBoundaryOverrides(net);

    state.exportingReport = true;
    const btn = $('btnExportComparisonHtml');
    if (btn) btn.disabled = true;
    showBanner('正在生成离线对比报告...', 'info');
    try {
      const payload = Object.assign(
        {
          before_board_token: (comp && comp.before_board_token) || state.boardToken,
          after_board_token: (comp && comp.after_board_token) || state.boardToken,
          board_token: state.boardToken,
          before_summary: (comp && comp.before) || (wi && wi.before) || (state.analysis && state.analysis.summary) || undefined,
          net,
          voltage_v: voltageV,
          current_a: currentA,
          dx_mm: dxMm,
          coupled,
          applied_patches: (comp && comp.applied_patches) || [],
          rule_overrides: typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload() : undefined,
          format: 'json',
        },
        overrides
      );
      const resp = await bridgeRequest('/api/v1/report/comparison', 'POST', payload);
      const htmlContent = resp && typeof resp.html === 'string' ? resp.html : '';
      if (!htmlContent) {
        throw new Error('服务端未返回离线报告内容');
      }
      const safeNet = String(net || 'board').replace(/[^a-zA-Z0-9._-]+/g, '_');
      const filename = (resp && resp.filename) || ('eprjphys_comparison_' + safeNet + '.html');
      const blob = new Blob([htmlContent], { type: 'text/html;charset=utf-8' });
      const blobUrl = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = blobUrl;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(() => URL.revokeObjectURL(blobUrl), 2500);
      showBanner('离线单文件对比报告已导出：' + filename + '（零外链依赖，可双击离线打开）。', 'ok');
    } catch (err) {
      showErrorBanner(err, '导出离线对比报告失败');
    } finally {
      state.exportingReport = false;
      const b2 = $('btnExportComparisonHtml');
      if (b2) b2.disabled = false;
    }
  }

  function updateRailsTabBadge() {
    const badge = $('tabCntRails');
    if (!badge) return;
    const rep = state.railScanReport;
    if (!rep || !Array.isArray(rep.rails) || rep.rails.length === 0) {
      badge.style.display = 'none';
      return;
    }
    const errCnt = rep.rails.filter((r) => normalizeSeverity(r.health_level) === 'error').length;
    const warnCnt = rep.rails.filter((r) => normalizeSeverity(r.health_level) === 'warn').length;
    badge.style.display = 'inline-flex';
    badge.textContent = String(errCnt + warnCnt);
    badge.title = '已扫描 ' + rep.rails.length + ' 路，高风险 ' + errCnt + ' 路，待优化 ' + warnCnt + ' 路';
    badge.className = 'tab-count ' + (errCnt > 0 ? 'err' : warnCnt > 0 ? 'warn' :
      state.railScanRunning || rep.incomplete ? '' : 'ok');
  }

  function switchRightTab(tabName) {
    state.activeRightTab = tabName;
    $('rightTabs').querySelectorAll('.tab').forEach((t) => {
      t.classList.toggle('active', t.getAttribute('data-rtab') === tabName);
    });
    renderRightPane();
  }


  function toggleStitchDrawer(show) {
    EpTelemetry.track('extension.stitch_drawer', {opened:show});
    $('stitchDrawer').classList.toggle('show', show);
    $('btnStitchToggle').setAttribute('aria-expanded', String(show));
    if (typeof PhysicsPanel !== 'undefined') PhysicsPanel.drawer('stitchDrawer', show);
    scheduleHeatmapRender();
  }

  function stitchRequest() {
    const req = {
      board_token: state.boardToken,
      ground_mm: Number($('stitchGround').value),
      power_mm: Number($('stitchPower').value),
      target_distance_mm: Number($('stitchReturn').value),
    };
    if ($('stitchMHz') && $('stitchMHz').value) req.f_max_mhz = Number($('stitchMHz').value);
    if ($('stitchRiseNs') && $('stitchRiseNs').value) {
      const rt = Number($('stitchRiseNs').value);
      if (Number.isFinite(rt) && rt > 0) req.rise_time_ns = rt;
    }
    if ($('stitchPixelMm') && $('stitchPixelMm').value) {
      const px = Number($('stitchPixelMm').value);
      if (Number.isFinite(px) && px > 0) req.pixel_mm = px;
    }
    if ($('stitchScope') && $('stitchScope').value) req.scope = $('stitchScope').value;
    const parseNetList = (id) => {
      const el = $(id);
      if (!el || !String(el.value || '').trim()) return null;
      const arr = String(el.value).split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
      return arr.length > 0 ? arr : null;
    };
    const nets = parseNetList('stitchNets');
    if (nets) req.nets = nets;
    const gndNets = parseNetList('stitchGroundNets');
    if (gndNets) req.ground_nets = gndNets;
    const ruleOverrides = typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload() : null;
    if (ruleOverrides) req.rule_overrides = ruleOverrides;
    return req;
  }

  function stitchSummary(report) {
    const info = [];
    if (report.coverage_scope !== 'pour') info.push('未服务 '+report.unserved_count+' 孔');
    if (report.coverage_scope !== 'return') info.push('待覆盖 '+fmtNum(report.uncovered_mm2,2)+
      ' mm² · 不可缝合 '+fmtNum(report.unstitchable_mm2,2)+' mm²');
    return info.join(' · ');
  }

  function stitchPhysicsSummary(plan) {
    const ph = plan.physics || {}, info = [];
    if (ph.delta_l_mount_nh != null) info.push('安装电感减少 ' + fmtNum(ph.delta_l_mount_nh,3) + ' nH');
    for (const row of ph.power || []) {
      info.push(row.net+' 压降减少 '+fmtNum(row.delta_v_drop_mv,3)+' mV，过孔利用率 '+
        fmtNum(row.before_utilization*100,1)+'% → '+fmtNum(row.after_utilization*100,1)+'%');
    }
    for (const port of ph.return_ports || []) {
      if (port.status==='compared') info.push(port.patch_id+' 回路电感减少 '+
        fmtNum(port.saved_loop_nh,3)+' nH，转移阻抗减少 '+fmtNum(port.saved_transfer_mohm,2)+' mΩ');
    }
    const unavailable = Object.keys(ph.power_unavailable || {});
    if (unavailable.length) info.push(unavailable.length+' 个电源缺少可比较的工况');
    return info.length ? info.join(' · ') : '缺少可比较的负载或参考端口';
  }

  function syncStitchActions() {
    if (typeof PhysicsPanel !== 'undefined') PhysicsPanel.updatePlan();
    const busy = Boolean(state.stitchRun || state.txRunning);
    const plan = state.stitchPlan;
    const ready = !busy && !state.boardDirty && plan?.board_token === state.boardToken && plan?.patch_count;
    $('btnStitchScan').disabled = busy;
    $('btnStitchPlan').disabled = busy;
    $('btnStitchApply').disabled = !ready || !canLocateBoardInEda();
    $('btnStitchEvaluate').disabled = !ready || !plan.preview_id ||
      !(plan.steps.pad || plan.steps.power || plan.steps.return);
    const power = document.querySelector('[data-stitch-step="power"]').checked;
    $('stitchHotspots').disabled = state.txRunning || !power;
    $('stitchPowerScope').disabled = state.txRunning || !power || !!$('stitchNets').value.trim();
  }

  function invalidateStitchPreview(message, scope = 'all') {
    if (!$('stitchDrawer') || state.stitchVersion == null) return;
    ++state.stitchVersion;
    state.stitchRun?.controller.abort();
    if (scope !== 'coverage') state.stitchPlan = null;
    if (scope !== 'plan') {
      state.stitchReport = null;
      $('stitchField').replaceChildren(new Option('常规物理场',''));
    }
    $('stitchStatus').textContent = message;
    syncStitchActions();
    scheduleHeatmapRender();
  }

  async function loadStitchMap() {
    const report = state.stitchReport;
    const field = $('stitchField');
    const m = report?.maps[field.value];
    if (!m || m.data || !report.map_id || m.loading) return;
    m.loading = true;
    try {
      const page = await bridgeRequest('/api/v1/stitch/map','POST',
        {board_token:report.board_token, map_id:report.map_id, index:m.index});
      if (state.stitchReport !== report || report.board_token !== state.boardToken ||
          report.maps[field.value] !== m) return;
      // Keep just the active layer decoded. Other layers remain lossless on the engine.
      for (const other of report.maps) delete other.data;
      m.data = page.data;
      renderHeatmap();
    } catch (err) {
      if (state.stitchReport === report && report.maps[field.value] === m) {
        field.value = '';
        showBanner(err.message, 'warn');
      }
    } finally { m.loading = false; }
  }

  function showStitchReport(report, plan) {
    const field = $('stitchField');
    if (report && report !== state.stitchReport) {
      const previous = field.value;
      field.replaceChildren(new Option('常规物理场',''));
      report.maps.forEach((m,i)=>field.add(new Option(
        (m.kind==='return_distance_mm'?'回流测地距离':'铺铜缝合覆盖')+' · '+m.net+' / '+m.layer, i)));
      if (report.maps.length) {
        field.value = report.maps[previous] ? previous : '0';
        state.activeLayer = report.maps[field.value].layer;
      }
    }
    state.stitchReport = report;
    state.stitchPlan = plan;
    const info = report ? [stitchSummary(report), ...(report.coverage_scope === 'return' ? [] : ['地缝合半径 '+fmtNum(report.ground_mm,2)+' mm']),
      '紫纹无回流，灰纹不可缝合，粉环超距，叉号阻塞'] : [];
    if (plan) {
      const counts = Object.entries({pad:'扇出',power:'电源',return:'回流',ground:'地'})
        .filter(([key])=>key in plan.steps).map(([key,name])=>name+' '+plan.steps[key]);
      info.push('新增 '+plan.patch_count+' 孔（'+counts.join('、')+'），阻塞 '+plan.blocked.length+' 处');
      if ('power' in plan.steps && plan.power_nets) {
        info.push('电源范围 '+plan.power_nets.length+' 个网络'+(plan.hotspots?'（含热点加密）':''));
      }
      if (plan.physics) info.push('预计 '+stitchPhysicsSummary(plan));
    }
    if (report?.warnings?.length || plan?.warnings?.length) info.push('板框与铺铜不相交，请核对板框');
    $('stitchStatus').textContent = info.join(' · ');
    renderLayerTabs();
    renderHeatmap();
    loadStitchMap();
  }

  async function runStitchPreview(action) {
    if (state.stitchRun || state.txRunning) return;
    if (!state.boardToken || state.boardDirty) return showBanner('请先同步当前 PCB。','warn');
    const steps = [...document.querySelectorAll('[data-stitch-step]:checked')].map(el=>el.dataset.stitchStep);
    if (action === 'plan' && !steps.length) return showBanner('请至少选择一个步骤。','warn');
    const req = stitchRequest();
    const plan = state.stitchPlan;
    const version = state.stitchVersion;
    const labels = {coverage:'检查缝合覆盖', plan:'规划选中步骤', evaluate:'评估当前方案'};
    if (action === 'coverage') Object.assign(req, {include_fields:true, lazy_maps:true,
      coverage_scope:$('stitchCoverageScope').value});
    if (action === 'plan') Object.assign(req, {steps, with_physics:false,
      use_hotspots:steps.includes('power') && $('stitchHotspots').checked,
      power_scope:$('stitchPowerScope').value});
    if (action === 'evaluate') {
      if (!plan?.preview_id || plan.board_token !== state.boardToken) return;
      req.preview_id = plan.preview_id;
    }
    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel:labels[action], dxMm:req.pixel_mm || undefined, triggerSource:'manual',
      onResume:()=>runStitchPreview(action),
    });
    if (!guard.allowed || state.stitchRun || state.txRunning || version !== state.stitchVersion ||
        req.board_token !== state.boardToken || state.boardDirty) return;
    const run = {controller:new AbortController(), action};
    state.stitchRun = run;
    const current = ()=>run === state.stitchRun && version === state.stitchVersion &&
      req.board_token === state.boardToken && !state.boardDirty;
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);
    const bar = $('stitchProgress');
    if (action === 'plan') {
      state.stitchPlan = null;
      scheduleHeatmapRender();
    }
    syncStitchActions();
    const cancel = ()=>run.controller.abort();
    const progress = p=>{
      if (!current()) return;
      const queued = p.state === 'queued';
      ProgressiveRunner.paint(bar,p,{onCancel:cancel,
        label:queued?'等待引擎调度':p.current_label_zh || labels[action],
        count:'已用 '+Math.floor((p.elapsed_ms || 0)/1000)+' 秒', indeterminate:queued});
    };
    try {
      $('stitchStatus').textContent = labels[action]+' · 只读计算中，取消不会写入 PCB。';
      progress({state:'queued'});
      if (action !== 'evaluate') EpTelemetry.track('extension.stitch_'+action,{steps_count:steps.length});
      const data = await ProgressiveRunner.run({endpoint:'/api/v1/stitch/'+action,
        payload:req,guard,signal:run.controller.signal,onProgress:progress,timeoutMs:180000});
      if (!current() || run.controller.signal.aborted) return;
      if (data.board_token !== state.boardToken) throw new Error('板卡已更改，请重新同步。');
      if (action === 'evaluate') showStitchReport(state.stitchReport,{...plan,physics:data.physics});
      else if (action === 'plan') showStitchReport(state.stitchReport,data);
      else showStitchReport(data,state.stitchPlan);
    } catch(err) {
      if (current()) $('stitchStatus').textContent = err.cancelled || run.controller.signal.aborted
        ? '已取消'+labels[action]+'，未写入 PCB。' : err.message;
    } finally {
      endPerfTask();
      if (state.stitchRun === run) {
        state.stitchRun = null;
        ProgressiveRunner.paint(bar,null);
        syncStitchActions();
      }
    }
  }

  function nativeStitchPatch(p) {
    const v = p.params;
    return {kind:p.kind,patch_id:p.patch_id,net:p.net,x_mil:v.x_mm*MIL_PER_MM,
      y_mil:v.y_mm*MIL_PER_MM,hole_mil:v.drill_mm*MIL_PER_MM,diameter_mil:v.pad_mm*MIL_PER_MM,
      layer_id:v.stub_layer_id || wtLayerId({layer:(v.stub_layer||'').replace(/ /g,'')}),
      stub_width_mil:v.stub_width_mm*MIL_PER_MM,
      stub_points_mil:v.stub_points_mm?.map(pt=>pt.map(x=>x*MIL_PER_MM))};
  }

  async function applyStitchPlan() {
    const plan=state.stitchPlan, identity=state.loadedBoardIdentity;
    if (!plan?.patch_count || !identity || state.stitchRun || state.txRunning || !canLocateBoardInEda()) return;
    const token = state.boardToken;
    const current = ()=>plan===state.stitchPlan && token===state.boardToken && plan.board_token===token;
    if (!current() || state.boardDirty) return showBanner('PCB 已变化，请同步并重新预览。','warn');
    EpTelemetry.track('extension.stitch_apply',{patches_count:plan.patch_count});
    const net = state.analysis?.summary?.net || $('railSelect').value;
    const snap = {boardToken:token,identity,net,summary:state.analysis?.summary,
      voltageV:parseFloat($('inputVoltage').value),currentA:parseFloat($('inputCurrent').value),
      dxMm:parseFloat($('dxSelect').value),coupled:$('chkCoupled').checked,
      includeLoopGnd:$('chkLoopGnd').checked,roiZoom:$('chkRoiZoom').checked,
      roiBcMode:($('selRoiBcMode') && $('selRoiBcMode').value) || 'schur',
      calibrateVias:Boolean($('chkCalibrateVias') && $('chkCalibrateVias').checked),
      overrides:net ? getActiveBoundaryOverrides(net) : {}};
    state.txRunning = true;
    setControlsLocked(true);
    $('stitchDrawer').querySelectorAll('input,button,select').forEach(b=>b.disabled=true);
    const status = $('stitchStatus');
    let committed = false;
    try {
      const ctx = await readEdaProjectContext();
      if (!current() || !identity.documentUuid || ctx.documentUuid!==identity.documentUuid ||
          (identity.projectUuid && ctx.projectUuid!==identity.projectUuid)) {
        throw new Error('请切回预览时的 PCB 并重新同步。');
      }
      status.textContent = '正在重铺铜并检查新增违例…';
      eprjphysTaskModule.setOwnershipGuard(current);
      const result = await eprjphysTaskModule.handlers['/bridge/eprjphys/apply-patches']({
        patches:plan.patches.map(nativeStitchPatch),pruneOnDrcError:true});
      if (!result.committed) throw new Error(result.error || '新增违例未消除，已撤销本批修改。');
      committed = true;
      state.stitchPlan = null;
      state.boardDirty = true;
      updateDirtyUi();
      const applied = result.results.filter(r=>r.status==='applied').map(r=>plan.patches[r.index]);
      status.textContent = '已写入，正在重读 PCB…';
      if (net && snap.summary) {
        if (!await runPostPatchAutoRecheck(snap,applied)) throw new Error('请重新同步 PCB。');
      } else {
        const file = await eda.sys_FileManager.getDocumentFile('stitch',undefined,'epro2');
        if (!file) throw new Error('未读取到修改后的 PCB。');
        await inspectBoardBase64(file.name || 'stitch.epro2',await fileOrBlobToBase64(file),
          {identity,forceRefresh:true,silent:true});
      }
      invalidateStitchPreview('已写入 PCB。');
      const comparison = state.comparisonResult;
      const checked = comparison?.before_board_token===token &&
        comparison?.after_board_token===state.boardToken;
      const beforeDrop = checked ? comparison.before?.max_drop_mv : null;
      const afterDrop = checked ? comparison.after?.max_drop_mv : null;
      status.textContent = '已提交 '+result.appliedCount+' 孔，剔除 '+result.prunedCount+
        ' 孔，新增违例 0。可按需重新检查覆盖。'+
        (beforeDrop==null || afterDrop==null ? '' :
          ' · '+net+' 压降 '+fmtNum(beforeDrop,3)+' → '+fmtNum(afterDrop,3)+' mV');
    } catch(err) {
      status.textContent = (committed?'已写入，复检未完成。':'未提交。')+err.message;
    } finally {
      eprjphysTaskModule.setOwnershipGuard(null);
      state.txRunning=false;
      setControlsLocked(false);
      $('stitchDrawer').querySelectorAll('input,button,select').forEach(b=>b.disabled=false);
      syncStitchActions();
    }
  }

  function bindStitchDrawer() {
    state.stitchVersion = 0;
    $('btnStitchToggle').onclick = ()=>toggleStitchDrawer(!$('stitchDrawer').classList.contains('show'));
    $('rightBody').addEventListener('click',ev=>{
      if (ev.target.closest('#btnPatchStitch')) toggleStitchDrawer(true);
    });
    $('btnStitchAll').onclick=()=>{
      document.querySelectorAll('[data-stitch-step]').forEach(c=>c.checked=true);
      invalidateStitchPreview('已选中四步，请点击规划。','plan');
    };
    $('btnStitchScan').onclick=()=>runStitchPreview('coverage');
    $('btnStitchPlan').onclick=()=>runStitchPreview('plan');
    $('btnStitchEvaluate').onclick=()=>runStitchPreview('evaluate');
    $('btnStitchApply').onclick=applyStitchPlan;
    syncStitchActions();
    const onStitchParamChange = (ev) => {
      if (ev.target.id === 'stitchField') return;
      if (ev.target.tagName !== 'INPUT' && ev.target.tagName !== 'SELECT') return;
      if (ev.target.id === 'stitchCoverageScope') {
        invalidateStitchPreview('覆盖范围已更改，请重新检查覆盖。','coverage');
        return;
      }
      const planOnly = ev.target.hasAttribute('data-stitch-step') ||
        ['stitchPowerScope','stitchHotspots'].includes(ev.target.id);
      invalidateStitchPreview('参数已更改，请重新规划。',planOnly?'plan':'all');
    };
    $('stitchDrawer').addEventListener('input', onStitchParamChange);
    $('stitchDrawer').addEventListener('change', onStitchParamChange);
    $('stitchField').onchange=()=>{
      EpTelemetry.track('extension.stitch_layer',{});
      const m=state.stitchReport?.maps[$('stitchField').value];
      if (m) state.activeLayer=m.layer;
      loadStitchMap();
      renderLayerTabs();
      renderHeatmap();
    };
  }

