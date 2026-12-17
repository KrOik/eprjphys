  async function handleCheckBridge() {
    if ($('bridgeUrl') && typeof confirmAndApplyBridgeUrl === 'function') {
      let res;
      try {
        res = await confirmAndApplyBridgeUrl($('bridgeUrl').value);
      } catch (err) {
        showErrorBanner(err, '引擎地址校验失败');
        return;
      }
      if (!res || !res.accepted) return;
    }
    await EngineController.retryNow();
    EngineController.open();
  }

  function resetBoardAnalysisState() {
    state.analysis = null;
    state.analyzeParseWarnings = [];
    renderParseWarningsBar();
    state.lastCacheOrigin = null;
    state.activeLayer = null;
    state.activeTarget = null;
    state.lastDrcReport = null;
    state.plotRect = null;
    state.selectedPatchIds = new Set();
    state.patchApplyConfirmPending = false;
    state.appliedPatchIds = new Set();
    state.dcViaStudyResult = null;
    state.whatIfResult = null;
    state.whatIfStale = false;
    state.comparisonResult = null;
    state.lastBeforeSnapshot = null;
    state.railScanReport = null;
    state.canvasPatchHitboxes = [];
    state.hoveredPatchId = null;
    state.deferredSolve = null;
    if (typeof PerformanceGuard !== 'undefined' && PerformanceGuard && typeof PerformanceGuard.clearDeferred === 'function') {
      PerformanceGuard.clearDeferred();
    }
    hideCanvasTooltip();
    state.boardDirty = false;
    updateDirtyUi();
    updateCachePill(null);
    updateRailsTabBadge();
    renderKpis();
    renderLayerTabs();
    renderHeatmap();
    renderRightPane();
  }

  async function inspectBoardBase64(filename, contentBase64, opts) {
    const o = opts || {};
    const reqGen = o.keepGen ? state.requestGen : ++state.requestGen;
    state.activeBusyTasks += 1;
    try {
      if (!o.silent) {
        showBanner('正在解析 PCB 工程「' + filename + '」...', 'info');
      }
      const identity = o.identity || null;
      const data = await bridgeRequest('/api/v1/inspect', 'POST', {
        sample: o.sample || undefined,
        filename: filename || 'current_board.epro2',
        content_base64: contentBase64,
        force_refresh: Boolean(o.forceRefresh),
        client_id: CLIENT_ID,
        build_stamp: BUILD_STAMP,
        document_uuid: identity && identity.documentUuid,
        project_uuid: identity && identity.projectUuid,
        project_name: identity && identity.projectName,
      }, { signal: o.signal });
      if ((o.signal && o.signal.aborted) || reqGen !== state.requestGen) {
        return data;
      }

      if (!o.replayingUpload && !await VaultSecurity.sealUpload({
        filename: data.filename || filename, base64: contentBase64, sample: o.sample, identity,
      }, () => reqGen === state.requestGen && !o.signal?.aborted)) return data;
      const prevGeom = state.geometryHash;
      state.boardToken = data.board_token;
      TopologyWorkbench.invalidate();
      state.geometryHash = data.geometry_hash || data.board_token;
      state.filename = data.filename || filename;
      state.sample = data.sample || null;
      state.loadedBoardIdentity = identity;
      state.loadedDocumentUuid = identity && identity.documentUuid;
      state.workspaceError = data.workspace_error || '';
      state.workspaceErrorDetail = data.workspace_error_detail || '';
      state.rails = Array.isArray(data.rails) ? data.rails : [];
      state.boardSummary = data.board_summary || null;
      if (data.git_revision && typeof data.git_revision === 'object') {
        state.gitRevision = data.git_revision;
      }
      setParseWarnings('inspect', data.parse_warnings);

      if (data.workspace && typeof applyAutoWorkspaceFromInspect === 'function') {
        applyAutoWorkspaceFromInspect(data.workspace, { silent: true });
      }

      if (state.workspaceError) {
        clearAutoWorkspaceBinding();
        showBanner(state.workspaceError, 'warn', { detail: data.workspace_error_detail });
      }

      if (typeof updateServerCacheInfo === 'function') {
        updateServerCacheInfo(data);
      }
      if (o.keepAnalysis) {
        // Silent token recovery: keep user's current rail, voltage, current, and requestGen intact
        state.boardDirty = false;
        updateDirtyUi();
        setConnStatus(true, '已连接', data);
        otaController.confirmTask();
        return data;
      }

      await clearEdaHighlights();
      AppStore.clearSelection('physics');
      resetBoardAnalysisState();

      const layersCount = state.boardSummary && Array.isArray(state.boardSummary.layers)
        ? state.boardSummary.layers.length
        : (state.boardSummary && state.boardSummary.counts && state.boardSummary.counts.copper_layers)
          || (state.boardSummary && state.boardSummary.copper_layer_count)
          || 0;
      const infoText = state.filename + (layersCount ? (' · ' + layersCount + '层') : '');
      $('boardInfo').textContent = infoText;
      $('boardInfo').title = infoText;

      const sel = $('railSelect');
      sel.innerHTML = '';
      if (state.rails.length === 0) {
        const opt = document.createElement('option');
        opt.value = '';
        opt.textContent = '未识别到电源网络';
        sel.appendChild(opt);
        sel.disabled = true;
        if ($('btnAnalyze')) $('btnAnalyze').disabled = true;
        if ($('btnScanRails')) $('btnScanRails').disabled = true;
        if ($('btnLoadIntent')) $('btnLoadIntent').disabled = !state.boardToken;
        if ($('btnSaveIntent')) $('btnSaveIntent').disabled = !state.boardToken;
        if ($('btnResetIntent')) $('btnResetIntent').disabled = !state.boardToken;
        $('railHint').textContent = '';
        if (state.vcs && !state.vcs.boardPath && state.filename) {
          state.vcs.boardPath = state.filename;
        }
        if (!o.silent && !state.workspaceError) {
          showBanner('工程解析完成，但未自动识别到电源网络（请确认网络名包含 VCC/VDD/3V3/5V 等电源标识）。', 'warn');
        }
        otaController.confirmTask();
        return data;
      }

      const defaultNet = data.default_rail || (state.rails.find((r) => r.analyzable) || state.rails[0]).net;
      for (const r of state.rails) {
        const opt = document.createElement('option');
        opt.value = r.net;
        const reasonText = r.unanalysable_reason || '元件不足，无法形成回路';
        const tag = r.analyzable ? '' : ' [' + reasonText + ']';
        const vStr = r.nominal_voltage_v ? ' ' + r.nominal_voltage_v + 'V' : '';
        opt.textContent = r.net + vStr + tag;
        if (r.net === defaultNet) opt.selected = true;
        sel.appendChild(opt);
      }
      sel.disabled = false;
      if ($('btnAnalyze')) $('btnAnalyze').disabled = false;
      if ($('btnScanRails')) $('btnScanRails').disabled = false;
      if ($('btnLoadIntent')) $('btnLoadIntent').disabled = false;
      if ($('btnSaveIntent')) $('btnSaveIntent').disabled = false;
      if ($('btnResetIntent')) $('btnResetIntent').disabled = false;
      state.railRolesByNet = seedRailRolesFromRails(state.rails);
      state.intentDirty = false;
      state.intentSource = 'draft';
      syncRailInputs();
      renderIntentDrawer();
      // Await intent load before auto-analyze so rail roles/currents stay deterministic and hit server cache.
      try {
        await loadIntentFromBridge({ silent: true });
      } catch (_eIntent) {
        // Optional intent file; proceed with drafted rail inputs
      }
      setConnStatus(true, '已连接', data);

      if (state.vcs && !state.vcs.boardPath && state.filename) {
        state.vcs.boardPath = state.filename;
      }
      if (state.vcs && !state.vcs.repoRoot && state.intentPath) {
        const idxSlash = Math.max(state.intentPath.lastIndexOf('/'), state.intentPath.lastIndexOf('\\'));
        if (idxSlash > 0) state.vcs.repoRoot = state.intentPath.slice(0, idxSlash);
      }

      if (!o.silent && !state.workspaceError) {
        const unchangedNote = prevGeom && prevGeom === state.geometryHash ? '（板卡几何未变化，可复用历史检查缓存）' : '';
        const isLargeAuto = Boolean(
          o.autoAnalyze &&
          typeof PerformanceGuard !== 'undefined' &&
          PerformanceGuard &&
          PerformanceGuard.assessLargeProject().isLarge
        );
        const actionNote = isLargeAuto
          ? '（检测到大型工程，等待确认开启性能模式或暂缓求解）'
          : (o.autoAnalyze
              ? '，正在自动运行默认电源轨检查…'
              : '。请核对电压与电流后点击「同步并检查」。');
        showBanner(
          '已自动加载 PCB：' + state.filename + '，默认选中电源网络「' + sel.value + '」' + unchangedNote + actionNote,
          'ok'
        );
      }
      otaController.confirmTask();
      AppStore.refresh();

      if (o.autoAnalyze && sel.value) {
        const defaultRailObj = state.rails.find((r) => r.net === sel.value);
        if (!defaultRailObj || defaultRailObj.analyzable !== false) {
          setTimeout(() => {
            if (state.boardToken === data.board_token && !state.txRunning && state.activeBusyTasks === 0) {
              handleAnalyze({ forceRefresh: false, triggerSource: 'auto' });
            }
          }, 0);
        }
      }
      return data;
    } finally {
      state.activeBusyTasks = Math.max(0, state.activeBusyTasks - 1);
    }
  }

  function syncRailInputs() {
    const net = $('railSelect').value;
    const r = state.rails.find((x) => x.net === net);
    const hintEl = $('railHint');
    if (!r) {
      hintEl.textContent = '';
      hintEl.className = 'rail-hint';
      return;
    }
    // Reset cleanly on every rail switch so stale values never linger
    $('inputVoltage').value = (r.nominal_voltage_v && Number(r.nominal_voltage_v) > 0)
      ? String(r.nominal_voltage_v)
      : '3.3';
    $('inputCurrent').value = (r.max_current_a && Number(r.max_current_a) > 0)
      ? String(r.max_current_a)
      : '1.0';

    const parts = [];
    const srcs = Array.isArray(r.source_refs) ? r.source_refs : [];
    const snks = Array.isArray(r.load_refs)
      ? r.load_refs
      : (Array.isArray(r.sink_refs) ? r.sink_refs : []);
    if (srcs.length > 0 || snks.length > 0) {
      const srcStr = srcs.slice(0, 2).join(',') + (srcs.length > 2 ? '等' : '');
      const snkStr = snks.slice(0, 3).join(',') + (snks.length > 3 ? '等' + snks.length + '个' : '');
      if (srcStr && snkStr) {
        parts.push('路径: ' + srcStr + ' → ' + snkStr);
      }
    }
    const isDefault = Boolean(r.voltage_is_default || r.current_is_default);
    if (!r.analyzable) {
      parts.push(r.unanalysable_reason || '元件不足，无法形成回路');
    } else if (isDefault) {
      parts.push('默认估算，请核对');
    }
    const text = parts.join(' · ');
    hintEl.textContent = text;
    hintEl.title = text;
    hintEl.className = 'rail-hint' + (isDefault || !r.analyzable ? ' warn' : '');
    renderRoleEditor();
    AppStore.refresh();
  }

  function sanitizeExportBaseName(rawName) {
    const cleaned = String(rawName || '')
      .replace(/\.(?:epro2|epcb2|epru|eprj3|kicad_pcb)$/i, '')
      .replace(/[\\/:*?"<>|]/g, '_')
      .trim();
    return cleaned || '当前PCB';
  }

  function showNoOpenProjectGuidance(edaCtx, opts, rawErr) {
    const o = opts || {};
    const ctx = edaCtx || {};
    const hasProj = Boolean(ctx.hasOpenProject);
    const level = o.auto ? 'info' : 'warn';
    const title = hasProj ? '当前未打开 PCB 页面' : '尚未打开工程';
    const projPart = ctx.projectName ? '「' + truncateErrorText(ctx.projectName, 48) + '」' : '';
    const msg = (projPart ? '当前工程' + projPart + '。' : '') +
      '未打开 PCB 文档：请先在嘉立创 EDA 中打开一个 PCB 页面后再点击「同步并检查」。';
    const hints = hasProj
      ? [
          '在嘉立创 EDA 左侧工程树中双击打开 PCB 文档，切回本面板会自动加载。',
          '也可以点击「打开文件…」直接导入本地 .epro2 / .epcb2 工程文件。',
        ]
      : [
          '在嘉立创 EDA 中打开目标工程并切换到 PCB 页面后，切回本面板会自动同步。',
          '也可以点击「打开文件…」直接导入本地 .epro2 / .epcb2 文件，或点击右侧按钮先体验示例板。',
        ];
    const bannerOpts = { title, hints };
    if (rawErr && !o.auto) {
      bannerOpts.detail = truncateErrorText(rawErr, MAX_ERROR_DETAIL_CHARS);
    }
    if (!state.boardToken && state.connected) {
      bannerOpts.actionLabel = '打开示例板';
      bannerOpts.onAction = handleOpenBuiltinDemo;
    } else if (!state.boardToken) {
      bannerOpts.actionLabel = '打开本地文件';
      bannerOpts.onAction = () => {
        if ($('fileInput')) $('fileInput').click();
      };
    }
    showBanner(msg, level, bannerOpts);
  }

  async function handleReadCurrentPcb(opts) {
    const o = opts && typeof opts === 'object' ? opts : {};
    if (state.txRunning) return null;
    if (!state.connected && !o.silent) {
      showBanner('求解器引擎未连接，请先启动服务或检查求解器引擎端口后再同步 PCB。', 'warn', {
        actionLabel: '打开引擎状态',
        onAction: () => EngineController.open(),
      });
      return null;
    }
    let edaCtx = {};
    try {
      if (!hasEda() || !eda.sys_FileManager || typeof eda.sys_FileManager.getDocumentFile !== 'function') {
        if (!o.auto && !o.silent) {
          showBanner(
            '当前在独立浏览器预览模式，无法直接读取 EDA 打开的文档。请点击「打开本地文件...」选择 .epro2 / .epcb2 / .epru 文件。',
            'warn',
            { title: '未检测到嘉立创 EDA 宿主环境' }
          );
        }
        return null;
      }
      edaCtx = typeof readEdaProjectContext === 'function' ? await readEdaProjectContext() : {};
      // Guard before calling getDocumentFile so launching the plugin without an open project/PCB
      // shows friendly guidance instead of triggering a raw host/JS class error.
      if (
        (edaCtx.probedProject && !edaCtx.hasOpenProject && !edaCtx.hasOpenPcb) ||
        ((edaCtx.probedPcb || typeof eda.dmt_Pcb?.getCurrentPcbInfo === 'function') && !edaCtx.hasOpenPcb)
      ) {
        if (!o.silent || o.guideIfEmpty) {
          showNoOpenProjectGuidance(edaCtx, o);
        }
        return null;
      }
      const exportBase = sanitizeExportBaseName(edaCtx.boardName || edaCtx.projectName);
      if (!o.silent) {
        showBanner(
          o.auto
            ? '检测到已打开的 PCB 工程，正在自动加载「' + exportBase + '」...'
            : '正在从嘉立创 EDA 导出当前打开的 PCB 文档...',
          'info'
        );
      }
      let docFile;
      try {
        docFile = await eda.sys_FileManager.getDocumentFile(exportBase, undefined, 'epro2');
      } catch (err) {
        // The host can lose the active document between the probe and export.
        if (err != null && err.name !== 'TypeError' && !/^TypeError:/.test(String(err))) throw err;
      }
      if (!docFile) {
        if (!o.silent || o.guideIfEmpty) {
          showNoOpenProjectGuidance(edaCtx, o);
        }
        return null;
      }
      const fname = (docFile && docFile.name && docFile.name !== 'eprjphys_current.epro2')
        ? docFile.name
        : (exportBase + '.epro2');
      const b64 = await fileOrBlobToBase64(docFile);
      return await inspectBoardBase64(fname, b64, {
        identity: edaCtx,
        silent: Boolean(o.silent),
        forceRefresh: Boolean(o.forceRefresh),
        keepAnalysis: Boolean(o.keepAnalysis),
        keepGen: Boolean(o.keepGen),
        autoAnalyze: o.autoAnalyze !== undefined ? Boolean(o.autoAnalyze) : Boolean(o.auto),
      });
    } catch (err) {
      if (!edaCtx.hasOpenPcb) {
        if (!o.silent || o.guideIfEmpty) {
          showNoOpenProjectGuidance(edaCtx, o, err);
        }
      } else if (!o.silent) {
        showErrorBanner(err, o.auto ? '自动加载当前 PCB 失败' : '读取当前 PCB 失败');
      }
      return null;
    } finally {
      AppStore.refresh();
    }
  }

  async function autoLoadOpenPcbIfReady(opts) {
    const o = opts && typeof opts === 'object' ? opts : {};
    if (!hasEda() || !state.connected || state.txRunning || state.autoLoadInFlight || state.activeBusyTasks > 0) {
      return null;
    }
    if (!eda.sys_FileManager || typeof eda.sys_FileManager.getDocumentFile !== 'function') {
      return null;
    }
    state.autoLoadInFlight = true;
    try {
      const edaCtx = typeof readEdaProjectContext === 'function' ? await readEdaProjectContext() : {};
      if (o.onlyOnChange && state.boardToken) {
        if (!edaCtx.hasOpenPcb || (edaCtx.documentUuid && edaCtx.documentUuid === state.loadedDocumentUuid)) {
          return null;
        }
      }
      if (state.sample && !o.onlyOnChange) return null;
      return await handleReadCurrentPcb({
        auto: true,
        silent: Boolean(o.silent),
        guideIfEmpty: Boolean(o.guideIfEmpty),
        autoAnalyze: o.autoAnalyze !== undefined ? Boolean(o.autoAnalyze) : true,
      });
    } finally {
      state.autoLoadInFlight = false;
    }
  }

  async function handleOpenBuiltinDemo() {
    if (!state.connected || state.txRunning || state.activeBusyTasks > 0) return;
    try {
      await inspectBoardBase64('EprjPhys示例板.epro2', null, { sample: 'builtin', autoAnalyze: true });
    } catch (err) {
      showErrorBanner(err, '打开示例板失败');
    }
  }

  async function handleLocalFileChange(ev) {
    const file = ev.target.files && ev.target.files[0];
    ev.target.value = '';
    if (!file || state.txRunning) return;
    try {
      const b64 = await fileOrBlobToBase64(file);
      await inspectBoardBase64(file.name, b64);
    } catch (err) {
      showErrorBanner(err, '打开本地工程失败');
    }
  }

