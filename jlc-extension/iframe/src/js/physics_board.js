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

  // Legacy bridges expose only the vector scene. Index it once, not once per
  // pill or redraw; new scenes are immutable and replace the old cache key.
  const sceneLayerProfiles = new WeakMap();

  function sceneNetLayers(scene) {
    if (sceneLayerProfiles.has(scene)) return sceneLayerProfiles.get(scene);
    const layers = (scene.layers || []).map((layer) => layer.name || layer).filter(Boolean);
    const order = new Map(layers.map((name, i) => [name, i]));
    const outerLayers = layers.length > 1 ? [layers[0], layers[layers.length - 1]] : layers;
    const nets = new Map();
    const statFor = (net, layer) => {
      if (!net || !layer || (order.size && !order.has(layer))) return null;
      if (!nets.has(net)) nets.set(net, new Map());
      const byLayer = nets.get(net);
      if (!byLayer.has(layer)) {
        byLayer.set(layer, {
          layer, layer_display: formatLayerDisplay(layer),
          pour_area_mm2: 0, trace_count: 0, trace_length_mm: 0, trace_area_mm2: 0,
          pad_count: 0, pad_area_mm2: 0,
        });
      }
      return byLayer.get(layer);
    };
    const ringArea = (ring) => {
      if (!Array.isArray(ring) || ring.length < 3) return 0;
      let twiceArea = 0;
      for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
        twiceArea += ring[j][0] * ring[i][1] - ring[i][0] * ring[j][1];
      }
      return Math.abs(twiceArea) / 2;
    };
    const netArea = (poly) => Math.max(0,
      ringArea(poly.ext) - (poly.holes || []).reduce((sum, hole) => sum + ringArea(hole), 0));
    for (const pour of scene.pours || []) {
      const area = netArea(pour);
      if (!(area > 0)) continue;
      const stat = statFor(pour.net, pour.layer);
      if (stat) stat.pour_area_mm2 += area;
    }
    for (const trace of scene.traces || []) {
      const length = Math.hypot(trace.x2 - trace.x1, trace.y2 - trace.y1);
      if (!(length > 1e-6)) continue;
      const stat = statFor(trace.net, trace.layer);
      if (!stat) continue;
      stat.trace_count += 1;
      stat.trace_length_mm += length;
      stat.trace_area_mm2 += length * Math.max(0, Number(trace.w) || 0);
    }
    for (const pad of scene.pads || []) {
      const area = pad.copper?.length
        ? pad.copper.reduce((sum, poly) => sum + netArea(poly), 0)
        : Math.max(0, Number(pad.w) || 0) * Math.max(0, Number(pad.h) || 0);
      const through = !order.has(pad.layer) && (pad.drill > 0 ||
        /^(?:multi-?layer|multi|all|through|tht)$/i.test(String(pad.layer || '').trim()));
      const sides = through && layers.length ? outerLayers : [pad.layer];
      for (const layer of sides) {
        const stat = statFor(pad.net, layer);
        if (!stat) continue;
        stat.pad_count += 1;
        stat.pad_area_mm2 += area;
      }
    }
    const result = new Map();
    for (const [net, byLayer] of nets) {
      const stats = Array.from(byLayer.values());
      if (order.size) stats.sort((a, b) => order.get(a.layer) - order.get(b.layer));
      result.set(net, stats);
    }
    sceneLayerProfiles.set(scene, result);
    return result;
  }

  function primaryCopperLayer(stats) {
    // Compare every candidate with the maximum, never chain pairwise near-ties.
    const area = (s) => (Number(s.pour_area_mm2) || 0) + (Number(s.trace_area_mm2) || 0);
    const maxArea = stats.reduce((max, s) => Math.max(max, area(s)), 0);
    const tolerance = Math.max(0.25, 0.08 * maxArea);
    const rank = (a, b) => (a.trace_count || 0) - (b.trace_count || 0)
      || (a.trace_length_mm || 0) - (b.trace_length_mm || 0)
      || (a.pad_area_mm2 || 0) - (b.pad_area_mm2 || 0);
    let best = null;
    for (const stat of stats) {
      if (area(stat) < maxArea - tolerance) continue;
      if (!best || rank(stat, best) > 0) best = stat;
    }
    return best ? best.layer : null;
  }

  function getNetLayerProfile(net) {
    const rail = state.rails.find((r) => r.net === net) || {};
    const summary = state.analysis?.summary;
    const solvedLayer = summary?.net === net ? summary.primary_layer : null;
    let stats = rail.layer_stats;
    if (!Array.isArray(stats)) {
      const scene = state.pcbSceneToken ? currentPcbScene() : state.pcbScene;
      stats = (scene && sceneNetLayers(scene).get(net)) || [];
    }
    const primary = solvedLayer || rail.primary_layer || primaryCopperLayer(stats);
    const display = (primary === rail.primary_layer && rail.primary_layer_display)
      || stats.find((s) => s.layer === primary)?.layer_display;
    return {
      primary_layer: primary,
      primary_layer_display: primary ? formatLayerDisplay(primary, display) : '',
      layer_count: rail.layer_count ?? stats.length,
      layer_stats: stats,
    };
  }

  let renderedQuickRails = null;

  function renderRailQuickBar() {
    const bar = $('railQuickBar');
    if (!bar) return;
    const net = $('railSelect').value;
    const rails = state.rails;
    bar.hidden = !state.boardToken || !rails.length;
    const list = $('railQuickList');
    if (renderedQuickRails !== rails) {
      renderedQuickRails = rails;
      list.replaceChildren();
      $('railQuickCount').textContent = '共 ' + rails.length + ' 路电源';
      for (const rail of rails) {
        const pill = document.createElement('button');
        pill.type = 'button';
        pill.className = 'rail-quick-pill';
        pill.dataset.railNet = rail.net;
        // The delegated telemetry handler only records this static tag, never the net.
        pill.dataset.epTrack = 'physics_rail_switch';
        pill.textContent = rail.net;
        pill.title = rail.net + (rail.analyzable === false
          ? '：' + (rail.unanalysable_reason || '仅查看铜层') : '：查看压降');
        list.appendChild(pill);
      }
    }
    if (bar.hidden) return;
    for (const pill of list.children) {
      const selected = pill.dataset.railNet === net;
      const changed = pill.getAttribute('aria-pressed') !== String(selected);
      pill.setAttribute('aria-pressed', String(selected));
      if (changed && selected) pill.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
    const profile = getNetLayerProfile(net);
    const layer = $('railQuickLayer');
    const label = profile.primary_layer_display || '—';
    layer.title = '主层:' + label;
    // Keep the raw EDA name in the tooltip rather than squeezing out the path.
    layer.textContent = '主层:' + label.replace(/^(顶层|底层|内层\s*\d+)\s+\([^)]+\)$/, '$1');
    const rail = rails.find((r) => r.net === net) || {};
    const roles = state.railRolesByNet?.[net];
    const refs = (role, fallback) => Array.isArray(roles) && roles.length
      ? roles.filter((c) => c.role === role).map((c) => c.refdes) : fallback || [];
    const sources = refs('source', rail.source_refs);
    const loads = refs('sink', rail.load_refs || rail.sink_refs);
    const brief = (items) => items.length > 1 ? items[0] + '等' + items.length + '个' : items[0] || '—';
    const path = $('railQuickPath');
    path.textContent = '源→载 ' + brief(sources) + ' → ' + brief(loads);
    path.title = (sources.join(', ') || '未指定供电端') + ' → ' + (loads.join(', ') || '未指定负载');
  }

  function focusRailPrimaryLayer() {
    const net = $('railSelect').value;
    if (net && state.userPickedLayerNet !== net) {
      const primary = getNetLayerProfile(net).primary_layer;
      if (primary) state.activeLayer = primary;
    }
    renderRailQuickBar();
    renderLayerTabs();
  }

  function abortRailAnalysis() {
    const run = state.analysisRun;
    if (!run) return;
    state.analysisRun = null;
    run.controller.abort();
    if ($('btnAnalyze')) $('btnAnalyze').disabled = state.txRunning || !state.boardToken || !state.rails.length;
  }

  async function selectPhysicsRail(net, opts = {}) {
    const sel = $('railSelect');
    if (state.txRunning || !sel || !net || !state.boardToken) return false;
    let rail = state.rails.find((r) => r.net === net);
    if (!rail) {
      // A board-wide scan can discover a rail absent from the initial intent.
      const scanned = state.railScanReport?.rails?.find((r) => r.net === net);
      if (!scanned) return false;
      rail = { analyzable: true, ...scanned };
      state.rails = [...state.rails, rail];
      if (!Array.from(sel.options).some((o) => o.value === net)) {
        const option = document.createElement('option');
        option.value = net;
        option.textContent = net;
        sel.appendChild(option);
      }
    }
    const canAnalyze = rail.analyzable !== false && !state.boardDirty && state.connected;
    const sameResult = canAnalyze && state.analysis?.summary?.net === net;
    const sameRun = canAnalyze && state.analysisRun?.net === net && !state.analysisRun.controller.signal.aborted;
    if (!sameRun) abortRailAnalysis();
    state.railSelectionVersion += 1;
    state.userPickedLayerNet = null;
    sel.value = net;
    if (!sameResult) {
      clearRailAnalysisState();
      // A net-only target highlights the copper without inventing a hotspot.
      state.activeTarget = { net };
    }
    if (sameResult) state.activeTarget = null;
    AppStore.clearSelection('physics');
    if (!sameResult && !sameRun) syncRailInputs();
    state.activeMode = 'drop_mv';
    if ($('stitchField')) $('stitchField').value = '';
    syncModeTabs();
    focusRailPrimaryLayer();
    renderKpis();
    renderHeatmap();
    renderRightPane();
    AppStore.refresh();

    if (!canAnalyze) {
      const reason = rail.analyzable === false
        ? rail.unanalysable_reason || '无法形成供电回路'
        : state.boardDirty ? '画布已修改，请重新同步' : '引擎未连接';
      showBanner('当前仅查看「' + net + '」铜层：' + reason + '。', 'warn');
    } else if (!sameRun && opts.autoAnalyze !== false) {
      await handleAnalyze({ forceRefresh: false, triggerSource: 'rail_switch' });
    }
    return true;
  }

  function clearRailAnalysisState() {
    state.analysisProgress = null;
    if (typeof ProgressiveRunner !== 'undefined' && ProgressiveRunner && typeof ProgressiveRunner.paint === 'function') {
      ProgressiveRunner.paint($('phyProgressiveBar'), null);
    }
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
    state.jointSynthesisResult = null;
    state.whatIfResult = null;
    state.whatIfStale = false;
    state.comparisonResult = null;
    state.lastBeforeSnapshot = null;
    state.canvasPatchHitboxes = [];
    state.hoveredPatchId = null;
    state.deferredSolve = null;
    if (typeof PerformanceGuard !== 'undefined' && PerformanceGuard && typeof PerformanceGuard.clearDeferred === 'function') {
      PerformanceGuard.clearDeferred();
    }
    hideCanvasTooltip();
    updateCachePill(null);
  }

  function resetBoardAnalysisState() {
    abortRailAnalysis();
    if (state.railScanRun) state.railScanRun.controller.abort();
    clearRailAnalysisState();
    state.railSelectionVersion += 1;
    state.userPickedLayerNet = null;
    state.railScanReport = null;
    if (state.pcbSceneToken && !currentPcbScene()) {
      state.pcbScene = null;
      state.pcbSceneToken = null;
    }
    if (!state.rails.length) renderRailQuickBar();
    state.boardDirty = false;
    updateDirtyUi();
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
      const selection = state.railSelectionVersion;
      state.activeTarget = { net: sel.value };
      focusRailPrimaryLayer();
      renderHeatmap();
      renderIntentDrawer();
      // Await intent load before auto-analyze so rail roles/currents stay deterministic and hit server cache.
      try {
        await loadIntentFromBridge({ silent: true });
      } catch (_eIntent) {
        // Optional intent file; proceed with drafted rail inputs
      }
      if (state.boardToken !== data.board_token) return data;
      renderRailQuickBar();
      if (reqGen !== state.requestGen || selection !== state.railSelectionVersion) return data;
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
        const assessment = o.autoAnalyze && typeof PerformanceGuard !== 'undefined'
          ? PerformanceGuard.assessLargeProject() : null;
        let actionNote = o.autoAnalyze
          ? '，正在自动运行默认电源轨检查…'
          : '。请核对电压与电流后点击「同步并检查」。';
        if (assessment && assessment.isLarge) {
          actionNote = PerformanceGuard.prefersPerformance(assessment)
            ? '，正在沿用性能模式检查默认电源轨…'
            : '（检测到大型工程，等待确认开启性能模式或暂缓求解）';
        }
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
            if (state.boardToken === data.board_token && reqGen === state.requestGen &&
                selection === state.railSelectionVersion && !state.txRunning && !state.analysisRun) {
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
      await inspectBoardBase64(file.name, b64, { autoAnalyze: state.autoAnalyzeOnLoad !== false });
    } catch (err) {
      showErrorBanner(err, '打开本地工程失败');
    }
  }

