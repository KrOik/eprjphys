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
        ? ' · 偏心让位 ' + (dir ? dir + ' ' : '') + fmtNum(offMm, 2) + ' mm（45° 连续过渡）'
        : ' · 45° 连续过渡';
      const segCnt = Number(p.segment_count || (Array.isArray(p.routes_mm) ? p.routes_mm.length : 1));
      const chainNote = segCnt > 1 ? ' · ' + segCnt + ' 段' : '';
      const txNote = (typeof hasTraceApi === 'function' && hasTraceApi() && typeof hasTraceCreateApi === 'function' && hasTraceCreateApi())
        ? '（同一 DRC 门控事务）'
        : '（在 EDA 中手动调整）';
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
        ? '（同一 DRC 门控事务）'
        : '（在 EDA 中手动调整）';
      return parts.join(' · ') + txNote;
    }

    const wStr = Number.isFinite(targetMm)
      ? (Number.isFinite(origMm) ? fmtNum(origMm, 2) + ' → ' + fmtNum(targetMm, 2) + ' mm' : '目标线宽 ' + fmtNum(targetMm, 2) + ' mm')
      : '目标线宽未提供';
    const segCnt = Number(p.segment_count || (Array.isArray(p.segments_mm) ? p.segments_mm.length : 1));
    const chainNote = segCnt > 1 ? ' · 整条 ' + segCnt + ' 段走线' : '';
    const txNote = (typeof hasTraceApi === 'function' && hasTraceApi())
      ? '（同一 DRC 门控事务）'
      : '（在 EDA 中手动调整）';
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

    state.whatIfRunning = true;
    state.activeBusyTasks += 1;
    updatePatchSelectionToolbarInPlace();
    showBanner('正在试算 ' + patches.length + ' 项改板建议…', 'info');
    try {
      const reqPayload = Object.assign(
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
        },
        overrides
      );
      const data = await bridgeRequest('/api/v1/what-if', 'POST', reqPayload);
      state.whatIfResult = data;
      state.whatIfStale = false;
      const bDrop = data.before && data.before.max_drop_mv;
      const aDrop = data.after && data.after.max_drop_mv;
      const dPct = data.delta && data.delta.max_drop_pct;
      const pctText = dPct != null && Number.isFinite(Number(dPct))
        ? ' (' + (Number(dPct) > 0 ? '+' : '') + Number(dPct).toFixed(1) + '%)'
        : '';
      showBanner(
        '试算完成，预计压降 ' + fmtNum(bDrop, 1) + ' → ' + fmtNum(aDrop, 1) + ' mV' + pctText + '，未修改 PCB。',
        'ok'
      );
      renderRightPane();
      scheduleHeatmapRender();
      otaController.confirmTask();
    } catch (err) {
      showErrorBanner(err, '试算失败');
    } finally {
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

    const analysis = state.analysis;
    state.dcViaStudyRunning = true;
    state.activeBusyTasks += 1;
    updatePatchSelectionToolbarInPlace();
    try {
      const reqPayload = Object.assign(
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
      );
      const data = await bridgeRequest('/api/v1/study/dc-via/preview', 'POST', reqPayload);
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
    if (targetDropMv != null) {
      jointCfg.targets = { drop_mv: targetDropMv };
    }
    if (form.includePdn) {
      jointCfg.pdn = { band_hz: [1e5, 3e7] };
    }

    const analysisRef = state.analysis;
    const boardTokenRef = state.boardToken;
    state.jointSynthesisRunning = true;
    state.activeBusyTasks += 1;
    renderRightPane();
    showBanner('正在执行联合预算寻优（过孔 K=' + K + ' · 扩线 W=' + W + ' · 换料 M=' + M + '）…', 'info');

    try {
      const reqPayload = Object.assign(
        {
          board_token: boardTokenRef,
          net,
          voltage_v: voltageV,
          current_a: currentA,
          dx_mm: dxMm,
          ambient_temp_c: 25.0,
          joint_synthesis: jointCfg,
        },
        safeOverrides
      );
      const data = await bridgeRequest('/api/v1/study/dc-via/preview', 'POST', reqPayload, { timeoutMs: 120000 });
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
      state.jointSynthesisRunning = false;
      state.activeBusyTasks = Math.max(0, state.activeBusyTasks - 1);
      renderRightPane();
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
    const reqBody = Object.assign(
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
      },
      beforeSnap.overrides || {}
    );
    const requestGen = state.requestGen;
    const rec = await bridgeRequest('/api/v1/recheck', 'POST', reqBody);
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
          actionLabel: '导出离线对比报告 (HTML)',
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
    showBanner('正在生成离线单文件 HTML 对比报告...', 'info');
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
          format: 'json',
        },
        overrides
      );
      const resp = await bridgeRequest('/api/v1/report/comparison', 'POST', payload);
      const htmlContent = resp && typeof resp.html === 'string' ? resp.html : '';
      if (!htmlContent) {
        throw new Error('服务端未返回 HTML 报告内容');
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
    badge.textContent = String(rep.rails.length);
    badge.className = 'tab-count ' + (errCnt > 0 ? 'err' : warnCnt > 0 ? 'warn' : 'ok');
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
    scheduleHeatmapRender();
  }

  function stitchRequest() {
    const req = {board_token: state.boardToken, ground_mm: Number($('stitchGround').value),
      power_mm: Number($('stitchPower').value), target_distance_mm: Number($('stitchReturn').value)};
    if ($('stitchMHz').value) req.f_max_mhz = Number($('stitchMHz').value);
    return req;
  }

  function stitchSummary(report) {
    return '未服务 ' + report.unserved_count + ' 孔 · 待覆盖 ' + fmtNum(report.uncovered_mm2, 2) +
      ' mm² · 不可缝合 ' + fmtNum(report.unstitchable_mm2, 2) + ' mm²';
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
    return info.length ? info.join(' · ') : '缺少可比较的负载或参考端口';
  }

  function showStitchReport(report, plan) {
    const field = $('stitchField'), previous = field.value;
    state.stitchReport = report;
    state.stitchPlan = plan;
    field.replaceChildren(new Option('常规物理场',''));
    report.maps.forEach((m,i)=>field.add(new Option(
      (m.kind==='return_distance_mm'?'回流测地距离':'铺铜缝合覆盖')+' · '+m.net+' / '+m.layer, i)));
    if (report.maps.length) {
      field.value = report.maps[previous] ? previous : '0';
      state.activeLayer = report.maps[field.value].layer;
    }
    const info = [stitchSummary(report),'地缝合半径 '+fmtNum(report.ground_mm,2)+' mm',
      '紫纹无回流，灰纹不可缝合，粉环超距，叉号阻塞'];
    if (plan) {
      const counts = Object.entries({pad:'扇出',power:'电源',return:'回流',ground:'地'})
        .filter(([key])=>key in plan.steps).map(([key,name])=>name+' '+plan.steps[key]);
      info.push('新增 '+plan.patch_count+' 孔（'+counts.join('、')+'），阻塞 '+plan.blocked.length+' 处',
        '预计 '+stitchPhysicsSummary(plan));
    }
    if (report.warnings.length) info.push('板框与铺铜不相交，请核对板框');
    $('stitchStatus').textContent = info.join(' · ');
    renderLayerTabs();
    renderHeatmap();
  }

  async function runStitchPreview(preview) {
    if (!state.boardToken || state.boardDirty) {
      showBanner('请先同步当前 PCB。','warn');
      return;
    }
    const steps = [...document.querySelectorAll('[data-stitch-step]:checked')].map(
      el=>el.dataset.stitchStep);
    if (preview && !steps.length) return showBanner('请至少选择一个步骤。','warn');
    const req = stitchRequest();
    const options = {timeoutMs:180000};
    const version = ++state.stitchVersion;
    state.stitchPlan = null;
    $('btnStitchApply').disabled = true;
    $('stitchStatus').textContent = preview ? '正在计算各步骤和物理变化…' : '正在计算铜皮内的测地距离…';
    EpTelemetry.track(preview?'extension.stitch_plan':'extension.stitch_coverage',
      {steps_count:steps.length});
    try {
      const report = await bridgeRequest('/api/v1/stitch/coverage','POST',
        {...req,include_fields:true},options);
      if (version!==state.stitchVersion || req.board_token!==state.boardToken) return;
      const plan = preview ? await bridgeRequest('/api/v1/stitch/plan','POST',
        {...req,steps,with_physics:true},options) : null;
      if (version!==state.stitchVersion || req.board_token!==state.boardToken) return;
      showStitchReport(report,plan);
      $('btnStitchApply').disabled = !plan?.patch_count || !canLocateBoardInEda() || state.boardDirty;
    } catch(err) {
      if (version===state.stitchVersion) $('stitchStatus').textContent = err.message;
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
    const plan=state.stitchPlan, before=state.stitchReport, identity=state.loadedBoardIdentity;
    if (!plan || !identity || state.txRunning || !canLocateBoardInEda()) return;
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
    $('stitchDrawer').querySelectorAll('input,button').forEach(b=>b.disabled=true);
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
      const after = await bridgeRequest('/api/v1/stitch/coverage','POST',
        {...stitchRequest(),include_fields:true},{timeoutMs:180000});
      showStitchReport(after,null);
      const comparison = state.comparisonResult;
      const checked = comparison?.before_board_token===token &&
        comparison?.after_board_token===state.boardToken;
      const beforeDrop = checked ? comparison.before?.max_drop_mv : null;
      const afterDrop = checked ? comparison.after?.max_drop_mv : null;
      status.textContent = '已提交 '+result.appliedCount+' 孔，剔除 '+result.prunedCount+
        ' 孔，新增违例 0。'+stitchSummary(before)+' → '+stitchSummary(after)+
        (beforeDrop==null || afterDrop==null ? '' :
          ' · '+net+' 压降 '+fmtNum(beforeDrop,3)+' → '+fmtNum(afterDrop,3)+' mV');
    } catch(err) {
      status.textContent = (committed?'已写入，复检未完成。':'未提交。')+err.message;
    } finally {
      eprjphysTaskModule.setOwnershipGuard(null);
      state.txRunning=false;
      setControlsLocked(false);
      $('stitchDrawer').querySelectorAll('input,button').forEach(b=>b.disabled=false);
      $('btnStitchApply').disabled=true;
    }
  }

  function bindStitchDrawer() {
    state.stitchVersion = 0;
    $('btnStitchToggle').onclick = ()=>toggleStitchDrawer(!$('stitchDrawer').classList.contains('show'));
    $('rightBody').addEventListener('click',ev=>{
      if (ev.target.closest('#btnPatchStitch')) toggleStitchDrawer(true);
    });
    $('btnStitchScan').onclick=()=>runStitchPreview(false);
    $('btnStitchPlan').onclick=()=>runStitchPreview(true);
    $('btnStitchApply').onclick=applyStitchPlan;
    $('stitchDrawer').addEventListener('input',ev=>{
      if (ev.target.tagName!=='INPUT') return;
      ++state.stitchVersion;
      state.stitchPlan=null;
      $('btnStitchApply').disabled=true;
      $('stitchStatus').textContent='参数已更改，请重新预览。';
      renderHeatmap();
    });
    $('stitchField').onchange=()=>{
      EpTelemetry.track('extension.stitch_layer',{});
      const m=state.stitchReport?.maps[$('stitchField').value];
      if (m) state.activeLayer=m.layer;
      renderLayerTabs();
      renderHeatmap();
    };
  }

