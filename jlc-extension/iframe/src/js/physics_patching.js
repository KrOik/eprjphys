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
    const roiZoom = Boolean($('chkRoiZoom') && $('chkRoiZoom').checked);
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
          candidate_vias: buildCandidateViaPayload(patches.filter((p) => !isWidenPatch(p))),
          include_return_path: true,
          candidate_patches: patches.filter(isWidenPatch),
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
    const widths = patches.filter(isWidenPatch);
    const candidateVias = custom ? customVias : buildCandidateViaPayload(patches.filter((p) => !isWidenPatch(p)));
    if (!candidateVias.length && !widths.length) {
      showBanner('请勾选至少 1 个加宽走线或添加过孔的建议。', 'warn');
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

