  // ===== Health Check & Board Inspection =====
  async function handleCheckBridge() {
    $('btnCheck').disabled = true;
    try {
      const data = await bridgeRequest('/health', 'GET', null, { timeoutMs: 8000 });
      setConnStatus(true, '已连接 v' + (data.version || '0.1.0'), data);
      const cachedBoards = data.cached_boards != null ? data.cached_boards : 0;
      const cachedAnalyses = data.cached_analyses != null ? data.cached_analyses : 0;
      showBanner(
        '本地求解引擎连接正常 (' + getValidatedBridgeBase() + ')，已缓存 ' + cachedBoards + ' 个工程、' + cachedAnalyses + ' 条检查结果。',
        'ok'
      );
    } catch (err) {
      setConnStatus(false, '未连接');
      showErrorBanner(err, '检测本地引擎失败');
    } finally {
      $('btnCheck').disabled = false;
    }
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
    state.appliedPatchIds = new Set();
    state.whatIfResult = null;
    state.whatIfStale = false;
    state.comparisonResult = null;
    state.lastBeforeSnapshot = null;
    state.railScanReport = null;
    state.canvasPatchHitboxes = [];
    state.hoveredPatchId = null;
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
      const data = await bridgeRequest('/api/v1/inspect', 'POST', {
        filename: filename || 'current_board.epro2',
        content_base64: contentBase64,
        force_refresh: Boolean(o.forceRefresh),
        client_id: CLIENT_ID,
        build_stamp: BUILD_STAMP,
        document_uuid: state.documentUuid,
      });
      if (reqGen !== state.requestGen && !o.keepGen) {
        return data;
      }

      const prevGeom = state.geometryHash;
      state.boardToken = data.board_token;
      state.geometryHash = data.geometry_hash || data.board_token;
      state.filename = data.filename || filename;
      state.lastUpload = { filename: state.filename, base64: contentBase64 };
      state.rails = Array.isArray(data.rails) ? data.rails : [];
      state.boardSummary = data.board_summary || null;
      setParseWarnings('inspect', data.parse_warnings);

      if (o.keepAnalysis) {
        // Silent token recovery: keep user's current rail, voltage, current, and requestGen intact
        state.boardDirty = false;
        updateDirtyUi();
        setConnStatus(true, '已连接');
        otaController.confirmTask();
        return data;
      }

      await clearEdaHighlights();
      resetBoardAnalysisState();

      const layersCount = state.boardSummary && Array.isArray(state.boardSummary.layers)
        ? state.boardSummary.layers.length
        : (state.boardSummary && state.boardSummary.counts && state.boardSummary.counts.copper_layers)
          || (state.boardSummary && state.boardSummary.copper_layer_count)
          || '?';
      const infoText = state.filename + '  ·  ' + layersCount + ' 铜层  ·  ' + state.rails.length + ' 路电源';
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
        $('btnAnalyze').disabled = true;
        $('btnForceRefresh').disabled = true;
        if ($('btnScanRails')) $('btnScanRails').disabled = true;
        if ($('btnLoadIntent')) $('btnLoadIntent').disabled = !state.boardToken;
        if ($('btnSaveIntent')) $('btnSaveIntent').disabled = !state.boardToken;
        if ($('btnResetIntent')) $('btnResetIntent').disabled = !state.boardToken;
        $('railHint').textContent = '';
        if (state.vcs && !state.vcs.boardPath && state.filename) {
          state.vcs.boardPath = state.filename;
        }
        if (!o.silent) {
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
      $('btnAnalyze').disabled = false;
      $('btnForceRefresh').disabled = false;
      if ($('btnScanRails')) $('btnScanRails').disabled = false;
      if ($('btnLoadIntent')) $('btnLoadIntent').disabled = false;
      if ($('btnSaveIntent')) $('btnSaveIntent').disabled = false;
      if ($('btnResetIntent')) $('btnResetIntent').disabled = false;
      state.railRolesByNet = seedRailRolesFromRails(state.rails);
      state.intentDirty = false;
      state.intentSource = 'draft';
      syncRailInputs();
      renderIntentDrawer();
      loadIntentFromBridge({ silent: true });
      setConnStatus(true, '已连接');

      if (state.vcs && !state.vcs.boardPath && state.filename) {
        state.vcs.boardPath = state.filename;
      }
      if (state.vcs && !state.vcs.repoRoot && state.intentPath) {
        const idxSlash = Math.max(state.intentPath.lastIndexOf('/'), state.intentPath.lastIndexOf('\\'));
        if (idxSlash > 0) state.vcs.repoRoot = state.intentPath.slice(0, idxSlash);
      }

      if (!o.silent) {
        const unchangedNote = prevGeom && prevGeom === state.geometryHash ? '（板卡几何未变化，可复用历史检查缓存）' : '';
        showBanner(
          '已读取 PCB：' + state.filename + '，默认选中电源网络「' + sel.value + '」' + unchangedNote + '。请核对电压与电流后点击「开始检查」。',
          'ok'
        );
      }
      otaController.confirmTask();
      AppStore.refresh();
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

  async function handleReadCurrentPcb() {
    if (state.txRunning) return;
    $('btnReadPcb').disabled = true;
    try {
      if (!hasEda() || !eda.sys_FileManager || typeof eda.sys_FileManager.getDocumentFile !== 'function') {
        showBanner(
          '当前在独立浏览器预览模式，无法直接读取 EDA 打开的文档。请点击「打开本地文件...」选择 .epro2 / .epcb2 / .epru 文件。',
          'warn',
          { title: '未检测到嘉立创 EDA 宿主环境' }
        );
        return;
      }
      showBanner('正在从嘉立创 EDA 导出当前打开的 PCB 文档...', 'info');
      const docFile = await eda.sys_FileManager.getDocumentFile('eprjphys_current', undefined, 'epro2');
      if (!docFile) {
        showBanner('未获取到 PCB 文档，请先在嘉立创 EDA 中打开一个 PCB 页面后再重试。', 'warn', {
          title: '未打开 PCB 文档',
        });
        return;
      }
      const fname = (docFile && docFile.name) ? docFile.name : 'eprjphys_current.epro2';
      const b64 = await fileOrBlobToBase64(docFile);
      await inspectBoardBase64(fname, b64);
    } catch (err) {
      showErrorBanner(err, '读取当前 PCB 失败');
    } finally {
      if (!state.txRunning) $('btnReadPcb').disabled = false;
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

