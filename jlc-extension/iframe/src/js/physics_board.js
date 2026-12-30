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
      for (const rail of railsByVoltage(rails)) {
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
      const selected = /** @type {HTMLElement} */ (pill).dataset.railNet === net;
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

  function railMagnitude(rail) {
    const voltage = rail.nominal_voltage_v;
    return voltage != null && String(voltage).trim() && Number.isFinite(Number(voltage))
      ? Math.abs(Number(voltage)) : Infinity;
  }

  function railsByVoltage(rails) {
    return [...rails].sort((a, b) => railMagnitude(a) - railMagnitude(b) ||
      a.net.localeCompare(b.net, 'zh-CN', { numeric: true }));
  }

  function renderRailOptions(sel, selected) {
    sel.replaceChildren();
    for (const r of railsByVoltage(state.rails)) {
      const opt = document.createElement('option');
      opt.value = r.net;
      const tag = r.analyzable === false ? ' [' + (r.unanalysable_reason || '元件不足，无法形成回路') + ']' : '';
      opt.textContent = r.net + (Number.isFinite(railMagnitude(r)) ? ' ' + r.nominal_voltage_v + ' V' : '') + tag;
      opt.title = opt.textContent;
      opt.selected = r.net === selected;
      sel.appendChild(opt);
    }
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
      renderRailOptions(sel, net);
    }
    const canAnalyze = rail.analyzable !== false && !state.boardDirty && state.connected;
    const sameResult = (canAnalyze || state.boardDirty) && state.analysis?.summary?.net === net;
    const sameRun = canAnalyze && state.analysisRun?.net === net && !state.analysisRun.controller.signal.aborted;
    if (!sameRun) abortRailAnalysis();
    state.railSelectionVersion += 1;
    state.userPickedLayerNet = null;
    sel.value = net;
    sel.title = net;
    if (!sameResult) {
      clearRailAnalysisState();
      // A net-only target highlights the copper without inventing a hotspot.
      state.activeTarget = { net };
    }
    if (sameResult) state.activeTarget = null;
    AppStore.clearSelection('physics');
    if (!sameRun && opts.scanInputs?.net === net) {
      syncRailInputs();
      for (const id of ['inputVoltage', 'inputCurrent']) {
        if (opts.scanInputs[id] == null) continue;
        const field = /** @type {HTMLInputElement} */ ($(id));
        field.value = opts.scanInputs[id];
        field.dataset.userEdited = 'true';
      }
      syncRailProvenanceChips();
    } else if (!sameResult && !sameRun) syncRailInputs();
    state.activeMode = 'drop_mv';
    if ($('stitchField')) $('stitchField').value = '';
    syncModeTabs();
    focusRailPrimaryLayer();
    renderKpis();
    renderHeatmap();
    renderRightPane();
    AppStore.refresh();

    if (state.offlineDemo && !state.connected) {
      const snap = getOfflineDemoSnapshot();
      const precomputed = snap && snap.analyses && snap.analyses[net];
      if (precomputed) {
        applyAnalysisResult(cloneOfflinePayload(precomputed), 'offline_snapshot', net, true, { silentBanner: true });
        return true;
      }
      promptConnectEngineForLiveAction('切换并重算「' + net + '」网络');
      return true;
    }

    if (!canAnalyze) {
      const reason = rail.analyzable === false
        ? rail.unanalysable_reason || '无法形成供电回路'
        : state.boardDirty ? '画布已修改，请重新同步' : '引擎未连接';
      showBanner('当前仅查看「' + net + '」铜层：' + reason + '。', 'warn');
    } else if (!sameRun && opts.autoAnalyze !== false && $('thermalStudy')?.hidden !== false) {
      // The thermal workbench reacts to rail changes itself when Joule heat
      // is enabled. Do not launch an additional full voltage-drop study.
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
    state.paramsEditedSinceSolve = false;
    if (typeof syncPhysicsParamStaleTag === 'function') syncPhysicsParamStaleTag();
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
    if (typeof PhysicsReadiness !== 'undefined' && PhysicsReadiness && typeof PhysicsReadiness.abortReadinessCheck === 'function') {
      PhysicsReadiness.abortReadinessCheck();
    }
    if (state.railScanRun) state.railScanRun.controller.abort();
    clearRailAnalysisState();
    state.railSelectionVersion += 1;
    state.userPickedLayerNet = null;
    state.railScanReport = null;
    state.railScanEdits = null;
    state.railPeakJByNet = {};
    if (state.pcbSceneToken && !currentPcbScene()) {
      state.pcbScene = null;
      state.pcbSceneToken = null;
    }
    if (!state.rails.length) renderRailQuickBar();
    state.boardDirty = false;
    if (typeof vcsBoardDiffChanged === 'function') vcsBoardDiffChanged();
    updateDirtyUi();
    updateRailsTabBadge();
    renderKpis();
    renderLayerTabs();
    renderHeatmap();
    renderRightPane();
  }

  function sameCanvas(a, b) {
    return Boolean(a?.documentUuid && a.documentUuid === b?.documentUuid &&
      (a.projectUuid || '') === (b.projectUuid || ''));
  }

  let _lazyBoardBridgeProtocol = null;

  function _getBoardBridgeProtocol() {
    if (typeof BridgeProtocol !== 'undefined' && BridgeProtocol) return BridgeProtocol;
    if (_lazyBoardBridgeProtocol) return _lazyBoardBridgeProtocol;
    if (typeof require === 'function') {
      try {
        const loadMod = require;
        const mod = loadMod('./bridge_protocol.js');
        if (mod && typeof mod.canvasSignature === 'function') {
          _lazyBoardBridgeProtocol = mod;
          return mod;
        }
      } catch (_eReq) { /* standalone VM */ }
    }
    if (typeof process !== 'undefined' && process && typeof process.getBuiltinModule === 'function') {
      try {
        const fsMod = /** @type {any} */ (process.getBuiltinModule('node:fs'));
        const pathMod = /** @type {any} */ (process.getBuiltinModule('node:path'));
        const vmMod = /** @type {any} */ (process.getBuiltinModule('node:vm'));
        for (const rel of [
          'iframe/src/js/bridge_protocol.js',
          'jlc-extension/iframe/src/js/bridge_protocol.js',
          'js/bridge_protocol.js',
        ]) {
          const candidate = pathMod.resolve(rel);
          if (fsMod.existsSync(candidate)) {
            const mod = vmMod.runInThisContext(
              fsMod.readFileSync(candidate, 'utf8') + '\n;BridgeProtocol;',
              { filename: candidate },
            );
            if (mod && typeof mod.canvasSignature === 'function') {
              _lazyBoardBridgeProtocol = mod;
              return mod;
            }
          }
        }
      } catch (_eVm) { /* isolated VM */ }
    }
    throw new Error('BridgeProtocol module is required');
  }

  function zipMemberIndex(bytes) {
    return _getBoardBridgeProtocol().zipMemberIndex(bytes);
  }

  function canvasSignature(file) {
    return _getBoardBridgeProtocol().canvasSignature(file);
  }

  let pendingRestoreExport = null;

  function markCanvasDirty() {
    pendingRestoreExport = null;
    state.lastVerifiedCanvasExport = null;
    if (!state.boardToken || state.boardDirty) return;
    state.boardDirty = true;
    if (typeof vcsBoardDiffChanged === 'function') vcsBoardDiffChanged();
    if (typeof invalidateSignoff === 'function') invalidateSignoff({ keepReport: true });
    ++state.requestGen;
    ++state.railSelectionVersion;
    abortRailAnalysis();
    state.railScanRun?.controller.abort();
    state.stitchRun?.controller.abort();
    if (state.analysisProgress) {
      state.analysisProgress = null;
      if (typeof ProgressiveRunner !== 'undefined' && ProgressiveRunner && typeof ProgressiveRunner.paint === 'function') {
        ProgressiveRunner.paint($('phyProgressiveBar'), null);
      }
    }
    state.patchApplyConfirmPending = false;
    VaultSecurity.clearUpload();
    if (typeof TopologyWorkbench !== 'undefined' && TopologyWorkbench && typeof TopologyWorkbench.markStale === 'function') {
      TopologyWorkbench.markStale();
    }
    if (typeof markStitchStale === 'function') {
      markStitchStale();
    }
    updateDirtyUi();
    renderHeatmap();
    renderRightPane();
  }

  async function readCanvasSignature(ctx, opts) {
    const file = await eda.sys_FileManager.getDocumentFile(
      sanitizeExportBaseName(ctx.boardName || ctx.projectName), undefined, 'epro2');
    const signature = await canvasSignature(file);
    const liveCtx = await readEdaProjectContext();
    const matched = sameCanvas(ctx, liveCtx);
    if (opts && opts.returnContext) {
      return { signature, ctx: liveCtx, switched: !matched };
    }
    if (!matched) throw new Error('PCB 已切换。');
    return signature;
  }

  async function verifyCanvasBeforeWrite(opts) {
    const o = opts && typeof opts === 'object' ? opts : null;
    const identity = state.loadedBoardIdentity;
    const revision = state.canvasRevision;
    const readVersion = state.boardReadVersion;
    const token = state.boardToken;
    let verified = false;
    try {
      const liveCtx = !state.boardDirty && state.canvasSignature ? await readEdaProjectContext() : null;
      const same = Boolean(liveCtx && sameCanvas(identity, liveCtx));
      const vs = o?.verifiedSync;
      const canReuseVerified = Boolean(
        same &&
        vs &&
        token &&
        vs.boardToken === token &&
        vs.canvasSignature === state.canvasSignature &&
        vs.canvasRevision === revision &&
        vs.boardReadVersion === readVersion &&
        revision === state.canvasRevision &&
        readVersion === state.boardReadVersion &&
        token === state.boardToken &&
        !state.boardDirty
      );
      if (canReuseVerified) {
        verified = true;
      } else if (same) {
        verified = await readCanvasSignature(identity) === state.canvasSignature;
      }
    } catch (_err) { /* Do not authorize a write if the host could not export. */ }
    if (!verified || revision !== state.canvasRevision || readVersion !== state.boardReadVersion ||
        token !== state.boardToken || state.boardDirty) {
      if (token === state.boardToken) markCanvasDirty();
      throw new Error('PCB 已变化，请同步后重新预览。');
    }
  }

  let canvasTimer;
  let pendingContentCheck = false;
  function scheduleCanvasCheck(verifyContent = false) {
    // A focus/visibility event must never downgrade a pending edit check.
    pendingContentCheck ||= verifyContent;
    clearTimeout(canvasTimer);
    canvasTimer = setTimeout(() => {
      canvasTimer = null;
      if (state.txRunning || state.autoLoadInFlight || state.vcs?.revisionBusy || state.vcs?.commitBusy) return scheduleCanvasCheck();
      const verify = pendingContentCheck;
      pendingContentCheck = false;
      if (!verify && document.hidden) return;
      autoLoadOpenPcbIfReady({
        onlyOnChange: true, verifyContent: verify, silent: true,
        autoAnalyze: Boolean(state.autoAnalyzeOnLoad),
      }).catch(() => {});
    }, 250);
  }

  function listenForCanvasChanges() {
    if (!hasEda()) return;
    const events = eda.pcb_Event;
    const ids = [];
    function changed(type) {
      if (!['add', 'delete', 'modify', 'remove'].includes(type)) return;
      ++state.canvasRevision;
      if (state.txRunning) {
        // Own edits must not invalidate the transaction's ownership guard.
        scheduleCanvasCheck(true);
      } else if (state.loadedDocumentUuid) {
        markCanvasDirty();
      }
    }
    for (const kind of ['Primitive', 'Net']) {
      const id = 'eprjphys-' + CLIENT_ID + '-' + kind;
      try {
        const add = events?.['add' + kind + 'EventListener'];
        if (typeof add !== 'function') continue;
        ids.push(id);
        Promise.resolve(add.call(events, id, 'all', changed, false)).catch(() => {});
      } catch (_e) { /* Older hosts rely on focus/visibility probes. */ }
    }
    const onVisible = () => { if (!document.hidden) scheduleCanvasCheck(); };
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('pagehide', () => {
      document.removeEventListener('visibilitychange', onVisible);
      clearTimeout(canvasTimer);
      for (const id of ids) {
        try { Promise.resolve(events.removeEventListener(id)).catch(() => {}); } catch (_e) {}
      }
    }, { once: true });
  }

  async function inspectBoardBase64(filename, contentBase64, opts) {
    const o = opts || {};
    if (o.replayingUpload && (state.boardDirty || state.requireManualBoardRead ||
        o.origin !== getValidatedBridgeBase())) return null;
    const read = o.readVersion ?? ++state.boardReadVersion;
    const revision = state.canvasRevision;
    const reqGen = o.keepGen ? state.requestGen : ++state.requestGen;
    const current = () => read === state.boardReadVersion && reqGen === state.requestGen &&
      !o.signal?.aborted && (!o.identity || revision === state.canvasRevision);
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
        editor_source: o.editorSource || undefined,
        defer_baseline: o.deferBaseline || undefined,
        restore_transaction_id: o.transactionId || undefined,
        accepted_copper: o.acceptedCopper || undefined,
        force_refresh: Boolean(o.forceRefresh),
        client_id: CLIENT_ID,
        build_stamp: BUILD_STAMP,
        document_uuid: identity && identity.documentUuid,
        project_uuid: identity && identity.projectUuid,
        project_name: identity && identity.projectName,
      }, { signal: o.signal });
      if (!current() || !data?.board_token) return null;
      if (o.readVersion != null && o.identity?.documentUuid &&
          !sameCanvas(o.identity, await readEdaProjectContext())) return null;
      if (!current()) return null;
      const keepInputs = state.boardToken && (sameCanvas(identity, state.loadedBoardIdentity) ||
        (!identity && state.boardToken === data.board_token));
      const selectedNet = keepInputs && $('railSelect')?.value;
      const keepAnalysis = o.keepAnalysis && !state.boardDirty &&
        (o.replayingUpload || (state.boardToken === data.board_token && o.signature === state.canvasSignature &&
          sameCanvas(identity, state.loadedBoardIdentity)));
      const nextRails = Array.isArray(data.rails) ? data.rails : [];
      const nextDefaultNet = (!keepAnalysis && nextRails.length > 0)
        ? (selectedNet && nextRails.some(r => r.net === selectedNet)
          ? selectedNet
          : data.default_rail || (nextRails.find((r) => r.analyzable) || nextRails[0]).net)
        : '';
      const intentPathInput = String($('intentPathInput')?.value || '').trim();
      const clearPromise = !keepAnalysis ? clearEdaHighlights() : Promise.resolve();
      const sealPromise = !o.replayingUpload
        ? VaultSecurity.sealUpload({
          filename: data.filename || filename,
          base64: contentBase64,
          bytes: o.rawBytes,
          sample: o.sample,
          identity,
        }, current)
        : Promise.resolve(true);
      const prefetchedIntent = (!keepAnalysis && nextRails.length > 0 && typeof prefetchIntentFromBridge === 'function')
        ? prefetchIntentFromBridge({
          boardToken: data.board_token,
          net: nextDefaultNet,
          intentPath: intentPathInput,
        })
        : null;
      const [, sealed] = await Promise.all([clearPromise, sealPromise]);
      if (!sealed || !current()) return null;
      if ((state.boardToken !== data.board_token || (!o.replayingUpload && state.canvasSignature !== o.signature)) &&
          typeof invalidateSignoff === 'function') invalidateSignoff();
      if (!o.replayingUpload) state.canvasSignature = o.signature || null;
      state.requireManualBoardRead = false;
      const prevGeom = state.geometryHash;
      if (typeof invalidateStitchPreview === 'function') invalidateStitchPreview('已同步 PCB，请重新规划。');
      const switchingBoards = Boolean(state.boardToken && !keepInputs && !keepAnalysis);
      if (switchingBoards && typeof shouldClearDcBaselineForBoard === 'function' &&
          shouldClearDcBaselineForBoard(identity, data.filename || filename)) {
        state.dcBaseline = null;
      }
      if (!keepInputs && !keepAnalysis) clearBoardPowerIntent();
      state.boardToken = data.board_token;
      state.offlineDemo = false;
      TopologyWorkbench.invalidate();
      state.geometryHash = data.geometry_hash || data.board_token;
      state.filename = data.filename || filename;
      state.sample = data.sample || null;
      state.loadedBoardIdentity = identity;
      state.loadedDocumentUuid = identity && identity.documentUuid;
      savePanelSessionPointer();
      state.workspaceError = data.workspace_error || '';
      state.workspaceErrorDetail = data.workspace_error_detail || '';
      state.rails = Array.isArray(data.rails) ? data.rails : [];
      state.boardSummary = data.board_summary || null;
      if (data.git_revision && typeof data.git_revision === 'object') {
        state.gitRevision = data.git_revision;
      }
      setParseWarnings('inspect', data.parse_warnings);

      if (switchingBoards) clearAutoWorkspaceBinding();
      if (data.workspace && typeof applyAutoWorkspaceFromInspect === 'function') {
        applyAutoWorkspaceFromInspect(data.workspace, { silent: true });
      }

      if (state.workspaceError) {
        if (data.pending_workspace) {
          applyAutoWorkspaceFromInspect(data.pending_workspace, { silent: true });
          state.vcs.editorPending = true;
        } else if (data.history_workspace) {
          applyAutoWorkspaceFromInspect(data.history_workspace, { silent: true });
        } else clearAutoWorkspaceBinding();
        showBanner(state.workspaceError, 'warn', {
          detail: data.workspace_error_detail,
          recovery: data.pending_workspace || /EDITOR_SYNC_PENDING/.test(data.workspace_error_detail || '') ? 'editor-sync' : '',
        });
      } else if (!o.replayingUpload) {
        state.lastBoardSyncError = null;
        if (data.workspace && state.vcs) state.vcs.editorPending = false;
        if (typeof clearRecoveredBanner === 'function') {
          clearRecoveredBanner('board-sync');
          if (data.workspace) clearRecoveredBanner('editor-sync');
        }
      }

      if (typeof updateServerCacheInfo === 'function') {
        updateServerCacheInfo(data);
      }
      if (keepAnalysis) {
        // Silent token recovery: keep user's current rail, voltage, current, and requestGen intact
        state.boardDirty = false;
        if (typeof vcsBoardDiffChanged === 'function') vcsBoardDiffChanged();
        updateDirtyUi();
        setConnStatus(true, '已连接', data);
        return data;
      }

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
        sel.title = '';
        opt.textContent = '未识别到电源网络';
        sel.appendChild(opt);
        sel.disabled = true;
        if ($('btnAnalyze')) $('btnAnalyze').disabled = true;
        if ($('btnScanRails')) $('btnScanRails').disabled = true;
        if ($('btnLoadIntent')) $('btnLoadIntent').disabled = !state.boardToken;
        if ($('btnSaveIntent')) $('btnSaveIntent').disabled = !state.boardToken;
        if ($('btnResetIntent')) $('btnResetIntent').disabled = !state.boardToken;
        $('railHint').textContent = '';
        if (!keepInputs) {
          for (const id of ['inputVoltage', 'inputCurrent']) {
            const field = /** @type {HTMLInputElement} */ ($(id));
            if (!field) continue;
            field.value = '';
            if (field.dataset) delete field.dataset.userEdited;
          }
          if (state.intentOpen) renderIntentDrawer();
          else if (typeof updateIntentToggleLabel === 'function') updateIntentToggleLabel();
        }
        if (state.vcs && !state.vcs.boardPath && state.filename) {
          state.vcs.boardPath = state.filename;
        }
        if (!o.silent && !state.workspaceError) {
          showBanner('工程解析完成，但未自动识别到电源网络（请确认网络名包含 VCC/VDD/3V3/5V 等电源标识）。', 'warn');
        }
        if (typeof PhysicsReadiness !== 'undefined' && PhysicsReadiness && typeof PhysicsReadiness.checkBoardReadiness === 'function') {
          PhysicsReadiness.checkBoardReadiness({ triggerSource: 'board_sync' });
        }
        return data;
      }

      const defaultNet = selectedNet && state.rails.some(r => r.net === selectedNet)
        ? selectedNet : data.default_rail || (state.rails.find((r) => r.analyzable) || state.rails[0]).net;
      renderRailOptions(sel, defaultNet);
      sel.disabled = false;
      if ($('btnAnalyze')) $('btnAnalyze').disabled = false;
      if ($('btnScanRails')) $('btnScanRails').disabled = false;
      if ($('btnLoadIntent')) $('btnLoadIntent').disabled = false;
      if ($('btnSaveIntent')) $('btnSaveIntent').disabled = false;
      if ($('btnResetIntent')) $('btnResetIntent').disabled = false;
      state.railRolesByNet = seedRailRolesFromRails(state.rails);
      state.intentDirty = false;
      state.intentSource = 'draft';
      syncRailInputs(Boolean(selectedNet && defaultNet === selectedNet));
      const selection = state.railSelectionVersion;
      state.activeTarget = { net: sel.value };
      focusRailPrimaryLayer();
      renderHeatmap();
      renderIntentDrawer();
      // Await intent load before auto-analyze so rail roles/currents stay deterministic and hit server cache.
      try {
        await loadIntentFromBridge({ silent: true, prefetched: prefetchedIntent });
      } catch (_eIntent) {
        // Optional intent file; proceed with drafted rail inputs
      }
      if (!current() || state.boardToken !== data.board_token) return null;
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
      AppStore.refresh();

      if (typeof PhysicsReadiness !== 'undefined' && PhysicsReadiness && typeof PhysicsReadiness.checkBoardReadiness === 'function') {
        PhysicsReadiness.checkBoardReadiness({ triggerSource: 'board_sync' });
      }

      if (o.autoAnalyze && sel.value) {
        const defaultRailObj = state.rails.find((r) => r.net === sel.value);
        if (!defaultRailObj || defaultRailObj.analyzable !== false) {
          setTimeout(() => {
            if (current() && !state.boardDirty && state.boardToken === data.board_token &&
                selection === state.railSelectionVersion && !state.txRunning && !state.analysisRun) {
              handleAnalyze({ forceRefresh: false, triggerSource: 'auto' });
            }
          }, 0);
        }
      }
      return data;
    } finally {
      state.activeBusyTasks = Math.max(0, state.activeBusyTasks - 1);
      if (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.refresh === 'function') {
        AppStore.refresh();
      }
    }
  }

  const SESSION_POINTER_KEY = 'eprjphys_last_session_v1';

  function savePanelSessionPointer(extra) {
    try {
      if (!state.boardToken) return;
      const sel = $('railSelect');
      const payload = Object.assign({
        boardToken: state.boardToken,
        canvasSignature: state.canvasSignature,
        origin: getValidatedBridgeBase(),
        documentUuid: state.loadedDocumentUuid || (state.loadedBoardIdentity && state.loadedBoardIdentity.documentUuid) || '',
        projectUuid: (state.loadedBoardIdentity && state.loadedBoardIdentity.projectUuid) || '',
        selectedRail: (sel && sel.value) || (state.analysis && state.analysis.summary && state.analysis.summary.net) || '',
      }, extra || {});
      // The engine already caches boards by document. Keep this hint tab-local.
      window.sessionStorage.setItem(SESSION_POINTER_KEY, JSON.stringify(payload));
    } catch (_e) {}
  }

  function loadPanelSessionPointer() {
    try {
      const raw = window.sessionStorage.getItem(SESSION_POINTER_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      return parsed && parsed.origin === getValidatedBridgeBase() ? parsed : null;
    } catch (_e) {
      return null;
    }
  }

  async function restoreCachedSession(outCtx) {
    pendingRestoreExport = null;
    if (state.requireManualBoardRead) return false;
    if (state.boardToken) return true;
    const read = ++state.boardReadVersion;
    const revision = state.canvasRevision;
    let saved = loadPanelSessionPointer();
    let edaId = null;
    if (hasEda()) {
      let timer;
      try {
        edaId = await Promise.race([
          readEdaProjectContext(),
          new Promise((resolve) => { timer = setTimeout(() => resolve(null), 1500); }),
        ]);
      } catch (_e) {
        return false;
      } finally {
        clearTimeout(timer);
      }
      if (!edaId || (edaId.probedPcb && !edaId.hasOpenPcb)) return false;
      if (saved && (saved.documentUuid !== (edaId.documentUuid || '') ||
          saved.projectUuid !== (edaId.projectUuid || ''))) saved = null;
    }
    // An unscoped lookup can return a different panel's most recent board.
    if (!edaId?.documentUuid && !saved?.boardToken) return false;
    const params = new URLSearchParams();
    if (edaId && edaId.documentUuid) params.set('document_uuid', edaId.documentUuid);
    if (edaId && edaId.projectUuid) params.set('project_uuid', edaId.projectUuid);
    if (saved && saved.boardToken) params.set('board_token', saved.boardToken);
    const qs = params.toString();
    let resp = null;
    try {
      resp = await bridgeRequest('/api/v1/session/restore' + (qs ? '?' + qs : ''), 'GET', null, { timeoutMs: 6000 });
    } catch (_e) {
      return false;
    }
    if (!resp || !resp.found || !resp.inspect) return false;
    if (state.boardToken) return true;
    const data = resp.inspect;
    const boardToken = data.board_token || resp.board_token;
    // The engine can fall back to the last cached board even on a miss.
    if (!boardToken || (!edaId?.documentUuid && boardToken !== saved?.boardToken)) return false;
    if (edaId?.documentUuid && resp.document_uuid !== edaId.documentUuid) return false;
    if (edaId?.projectUuid && resp.project_uuid !== edaId.projectUuid) return false;

    // A matching UID alone does not prove that cached results still apply.
    const canVerify = Boolean(edaId?.documentUuid) &&
      typeof eda.sys_FileManager?.getDocumentFile === 'function';
    if (canVerify) {
      if (!saved?.canvasSignature || saved.boardToken !== boardToken) return false;
      let docFile;
      let buffer;
      let signature;
      try {
        const exportBase = sanitizeExportBaseName(edaId.boardName || edaId.projectName);
        docFile = await eda.sys_FileManager.getDocumentFile(exportBase, undefined, 'epro2');
        if (!docFile) return false;
        buffer = await exportedFileBytes(docFile);
        signature = await canvasSignature(buffer);
        if (!sameCanvas(edaId, await readEdaProjectContext())) return false;
      } catch (_e) { return false; }
      if (signature !== saved.canvasSignature) {
        if (read === state.boardReadVersion && revision === state.canvasRevision && !state.txRunning) {
          const snapshot = {
            docFile,
            buffer,
            signature,
            edaCtx: edaId,
            canvasRevision: revision,
            boardReadVersion: read,
          };
          pendingRestoreExport = snapshot;
          if (outCtx && typeof outCtx === 'object') outCtx.preExported = snapshot;
        }
        return false;
      }
    }
    if (read !== state.boardReadVersion || revision !== state.canvasRevision) return false;
    if (typeof invalidateSignoff === 'function') invalidateSignoff();
    state.canvasSignature = saved?.canvasSignature || null;
    const restoredIdentity = edaId || {
      documentUuid: resp.document_uuid || (saved && saved.documentUuid) || '',
      projectUuid: resp.project_uuid || (saved && saved.projectUuid) || '',
      projectName: '',
    };
    if (typeof invalidateStitchPreview === 'function') invalidateStitchPreview('已同步 PCB，请重新规划。');
    if (typeof shouldClearDcBaselineForBoard === 'function' &&
        shouldClearDcBaselineForBoard(restoredIdentity, data.filename || resp.filename || '')) {
      state.dcBaseline = null;
    }
    clearBoardPowerIntent();
    state.boardToken = boardToken;
    TopologyWorkbench.invalidate();
    state.geometryHash = data.geometry_hash || state.boardToken;
    state.filename = data.filename || resp.filename || 'PCB.epro2';
    state.sample = data.sample || null;
    state.loadedBoardIdentity = restoredIdentity;
    state.loadedDocumentUuid = restoredIdentity.documentUuid || '';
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
      if (data.pending_workspace && typeof applyAutoWorkspaceFromInspect === 'function') {
        applyAutoWorkspaceFromInspect(data.pending_workspace, { silent: true });
        state.vcs.editorPending = true;
      } else if (data.history_workspace && typeof applyAutoWorkspaceFromInspect === 'function') {
        applyAutoWorkspaceFromInspect(data.history_workspace, { silent: true });
      } else if (typeof clearAutoWorkspaceBinding === 'function') {
        clearAutoWorkspaceBinding();
      }
    }
    if (typeof updateServerCacheInfo === 'function') {
      updateServerCacheInfo(resp);
    }

    const layersCount = state.boardSummary && Array.isArray(state.boardSummary.layers)
      ? state.boardSummary.layers.length
      : (state.boardSummary && state.boardSummary.counts && state.boardSummary.counts.copper_layers) || 0;
    const infoText = state.filename + (layersCount ? (' · ' + layersCount + '层') : '');
    if ($('boardInfo')) {
      $('boardInfo').textContent = infoText;
      $('boardInfo').title = infoText;
    }

    const sel = $('railSelect');
    const cachedAnalysis = (!edaId || canVerify) && resp.analysis &&
      typeof resp.analysis === 'object' ? resp.analysis : null;
    if (edaId && !canVerify) markCanvasDirty();
    const preferredNet = (cachedAnalysis && cachedAnalysis.summary && cachedAnalysis.summary.net)
      || (saved && saved.selectedRail)
      || data.default_rail
      || ((state.rails.find((r) => r.analyzable) || state.rails[0] || {}).net || '');

    if (sel) {
      sel.innerHTML = '';
      if (state.rails.length === 0) {
        const opt = document.createElement('option');
        opt.value = '';
        sel.title = '';
        opt.textContent = '未识别到电源网络';
        sel.appendChild(opt);
        sel.disabled = true;
      } else {
        renderRailOptions(sel, preferredNet);
        sel.disabled = false;
      }
    }
    if ($('btnAnalyze')) $('btnAnalyze').disabled = state.rails.length === 0;
    if ($('btnScanRails')) $('btnScanRails').disabled = state.rails.length === 0;
    if ($('btnLoadIntent')) $('btnLoadIntent').disabled = !state.boardToken;
    if ($('btnSaveIntent')) $('btnSaveIntent').disabled = !state.boardToken;
    if ($('btnResetIntent')) $('btnResetIntent').disabled = !state.boardToken;
    state.railRolesByNet = seedRailRolesFromRails(state.rails);
    if (resp.intent && typeof resp.intent === 'object') {
      applyIntentResponseToState({
        source: resp.intent_source || 'draft',
        intent_path: resp.intent_path || '',
        intent: resp.intent,
      }, sel ? sel.value : '');
    }
    syncRailInputs();
    renderIntentDrawer();
    if (sel && sel.value) {
      state.activeTarget = { net: sel.value };
    }
    focusRailPrimaryLayer();
    setConnStatus(true, '已连接', resp);
    renderRailQuickBar();

    if (cachedAnalysis && typeof applyAnalysisResult === 'function') {
      const aNet = (cachedAnalysis.summary && cachedAnalysis.summary.net) || (sel ? sel.value : '');
      const coupled = Boolean(cachedAnalysis.summary && cachedAnalysis.summary.peak_temp_c != null);
      applyAnalysisResult(cachedAnalysis, 'engine_cache', aNet, coupled, { silent: true });
    } else {
      renderHeatmap();
    }
    savePanelSessionPointer();
    AppStore.refresh();
    return true;
  }

  function resolveRailProvenance(net, r, intentRail, kind) {
    const inf = state.intentData?.analysis?.inference;
    if (kind === 'voltage') {
      return intentRail?.voltage_provenance ||
        r?.voltage_provenance ||
        intentRail?.field_provenance?.nominal_voltage_v ||
        r?.field_provenance?.nominal_voltage_v ||
        inf?.voltage_provenance?.[net] ||
        null;
    }
    return intentRail?.current_provenance ||
      r?.current_provenance ||
      intentRail?.field_provenance?.suggested_current_a ||
      r?.field_provenance?.suggested_current_a ||
      intentRail?.field_provenance?.supply_limit_a ||
      r?.field_provenance?.supply_limit_a ||
      intentRail?.field_provenance?.max_current_a ||
      r?.field_provenance?.max_current_a ||
      inf?.current_provenance?.[net] ||
      null;
  }

  function computeRailSuggestedCurrent(net, r) {
    const intentRail = state.intentData?.rails?.find((x) => x && x.net === net);
    const direct = Number(intentRail?.suggested_current_a ?? r?.suggested_current_a ?? state.intentData?.analysis?.inference?.suggested_current_a?.[net]);
    if (Number.isFinite(direct) && direct > 0) {
      return {
        amps: Number(direct.toPrecision(4)),
        prov: resolveRailProvenance(net, r, intentRail, 'current') || { source: 'power_tree_derived', basis: '电源树下游负载折算' },
      };
    }
    const flowMap = state.intentData?.analysis?.inference?.load_flow_a?.[net];
    if (flowMap && typeof flowMap === 'object') {
      const entries = Object.entries(flowMap).filter(([, v]) => Number.isFinite(Number(v)) && Number(v) > 0);
      const sum = entries.reduce((acc, [, v]) => acc + Number(v), 0);
      if (sum > 0) {
        const breakdown = entries.slice(0, 4).map(([ref, v]) => ref + ' ' + Number(Number(v).toPrecision(3)) + 'A').join(' + ');
        return {
          amps: Number(sum.toPrecision(4)),
          prov: resolveRailProvenance(net, r, intentRail, 'current') || { source: 'power_tree_derived', basis: '下游器件折算汇总：' + breakdown + (entries.length > 4 ? ' …' : '') },
        };
      }
    }
    return null;
  }

  function syncRailProvenanceChips() {
    const net = $('railSelect') ? $('railSelect').value : '';
    const r = state.rails.find((x) => x.net === net);
    const intentRail = state.intentData?.rails?.find((x) => x && x.net === net);

    // Voltage provenance tag near #inputVoltage
    const vInput = $('inputVoltage');
    if (vInput && vInput.parentNode) {
      let vProvEl = $('inputVoltageProv');
      if (!vProvEl) {
        vProvEl = document.createElement('span');
        vProvEl.id = 'inputVoltageProv';
        vInput.parentNode.appendChild(vProvEl);
        vInput.addEventListener('input', () => {
          vInput.dataset.userEdited = 'true';
          if (typeof EpProvenance !== 'undefined' && EpProvenance) {
            vProvEl.innerHTML = EpProvenance.pillHtml('user', { fallbackBasis: '用户手动输入电压' });
          }
        });
      }
      if (!r) {
        vProvEl.innerHTML = '';
      } else {
        const vProv = vInput.dataset.userEdited ? { source: 'user_manual', basis: '用户手动输入电压' } :
          resolveRailProvenance(net, r, intentRail, 'voltage') ||
          (r.voltage_is_default
            ? { source: 'heuristic_default', basis: '未从网络名/分压器识别到电压，默认 3.3 V' }
            : { source: 'board_attribute', basis: '从网络名或板卡稳压器自动识别' });
        vProvEl.innerHTML = (typeof EpProvenance !== 'undefined' && EpProvenance)
          ? EpProvenance.pillHtml(vProv)
          : '';
      }
    }

    // Clickable suggested-current chip near #inputCurrent
    const iInput = $('inputCurrent');
    if (iInput && iInput.parentNode) {
      const stress = Number(r?.stress_current_a);
      const operating = Number(r?.operating_current_a);
      iInput.title = ['铜路试算电流 (A)，留空时估算各支路铜路阈值。器件耗散功率在热检中独立设置。',
        stress > 0 ? '压力测试 ' + stress + ' A' : '',
        operating > 0 ? '已声明工作电流 ' + operating + ' A' : '实际工作电流待确认',
      ].filter(Boolean).join(' · ');
      let chip = /** @type {HTMLButtonElement} */ ($('inputCurrentSuggestChip'));
      if (!chip) {
        chip = document.createElement('button');
        chip.id = 'inputCurrentSuggestChip';
        chip.type = 'button';
        chip.className = 'ep-suggest-chip';
        chip.hidden = true;
        iInput.parentNode.appendChild(chip);
      }
      const sug = net ? computeRailSuggestedCurrent(net, r) : null;
      const curVal = Number(iInput.value);
      const alreadyMatches = sug && Number.isFinite(curVal) && curVal > 0 && Math.abs(curVal - sug.amps) < 1e-4;
      if (!sug || alreadyMatches) {
        chip.hidden = true;
      } else {
        const labelVal = typeof EDS !== 'undefined' && EDS?.currents ? EDS.currents([sug.amps]) : (sug.amps + ' A');
        chip.textContent = '建议 ' + labelVal;
        chip.title = '点击将估算负载 ' + sug.amps + ' A 用于铜路试算' + (sug.prov?.basis ? ('（' + sug.prov.basis + '）') : '');
        chip.hidden = false;
        chip.onclick = () => {
          iInput.value = String(sug.amps);
          iInput.dispatchEvent(new Event('input', { bubbles: true }));
          iInput.dispatchEvent(new Event('change', { bubbles: true }));
          chip.hidden = true;
        };
      }
    }
  }

  function syncRailInputs(preserveEdits = false) {
    const net = $('railSelect').value;
    $('railSelect').title = net;
    const r = state.rails.find((x) => x.net === net);
    const hintEl = $('railHint');
    if (!r) {
      hintEl.textContent = '';
      hintEl.className = 'rail-hint';
      syncRailProvenanceChips();
      return;
    }
    const voltage = $('inputVoltage');
    const current = $('inputCurrent');
    const intent = state.intentData?.rails?.find(rail => rail.net === net);
    if (!preserveEdits || !voltage.dataset.userEdited) {
      delete voltage.dataset.userEdited;
      voltage.value = String(intent?.nominal_voltage_v || r.nominal_voltage_v || 3.3);
    }
    if (!preserveEdits || !current.dataset?.userEdited) {
      if (current.dataset) delete current.dataset.userEdited;
      current.value = Number(r.max_current_a) > 0 ? String(r.max_current_a) : '';
      if (typeof syncDeclaredRailTotal === 'function') syncDeclaredRailTotal(net, intent);
    }
    syncRailProvenanceChips();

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
    state.paramsEditedSinceSolve = false;
    if (typeof syncPhysicsParamStaleTag === 'function') syncPhysicsParamStaleTag();
    AppStore.refresh();
  }

  function sanitizeExportBaseName(rawName) {
    return _getBoardBridgeProtocol().sanitizeExportBaseName(rawName, '当前PCB');
  }

  function showNoOpenProjectGuidance(edaCtx, opts, rawErr) {
    const o = opts || {};
    const ctx = edaCtx || {};
    const hasProj = Boolean(ctx.hasOpenProject);
    const level = o.auto ? 'info' : 'warn';
    const title = hasProj ? '当前未打开 PCB 页面' : '尚未打开工程';
    const projPart = ctx.projectName ? '「' + truncateErrorText(ctx.projectName, 48) + '」' : '';
    const msg = (projPart ? '当前工程' + projPart + '。' : '') +
      '在嘉立创 EDA 中打开工程的 PCB 页面，返回面板后会自动同步。若未同步，点击「同步并检查」。';
    const hints = ['也可通过「打开文件…」或拖放导入本地 .epro2 / .epcb2 / .epru / .eprj3 / .kicad_pcb 工程文件。'];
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
  // Coalesce only concurrent reads. Never reuse the pre-export value after
  // getDocumentFile, since the editor can change during an export.
  const pendingSourceReads = new WeakMap();
  function readSourceOnce(fm, documentUuid) {
    const pending = pendingSourceReads.get(fm);
    if (pending && pending.id === documentUuid) return pending.promise;
    const entry = { id: documentUuid, promise: null };
    entry.promise = Promise.resolve().then(() => fm.getDocumentSource()).finally(() => {
      if (pendingSourceReads.get(fm) === entry) pendingSourceReads.delete(fm);
    });
    pendingSourceReads.set(fm, entry);
    return entry.promise;
  }


  async function handleReadCurrentPcb(opts) {
    const o = opts && typeof opts === 'object' ? opts : {};
    if (state.txRunning || (state.requireManualBoardRead && o.auto)) return null;
    if (!state.connected && !o.silent) {
      if (state.offlineDemo) {
        promptConnectEngineForLiveAction('同步当前 PCB');
        return null;
      }
      showBanner('引擎未连接，请启动服务或检查引擎地址后再同步 PCB。', 'warn', {
        recovery: 'engine', actionLabel: '打开引擎状态',
        onAction: () => EngineController.open({ expandSetup: true }),
      });
      return null;
    }
    const candidateSnapshot = o.preExported || null;
    pendingRestoreExport = null;
    const prevReadVersion = state.boardReadVersion;
    const preReadVersion = prevReadVersion;
    const readVersion = ++state.boardReadVersion;
    const revision = state.canvasRevision;
    state.lastBoardSyncError = null;
    let edaCtx = {};
    try {
      if (!hasEda() || !eda.sys_FileManager || typeof eda.sys_FileManager.getDocumentFile !== 'function') {
        if (!o.auto && !o.silent) {
          showBanner(
            '当前在独立浏览器预览模式，无法直接读取 EDA 打开的文档。请点击「打开本地文件...」或拖放选择 .epro2 / .epcb2 / .epru / .eprj3 / .kicad_pcb 文件。',
            'warn',
            { title: '未检测到嘉立创 EDA 宿主环境' }
          );
        }
        return null;
      }
      const canReuseCtx = Boolean(
        o.edaCtx &&
        typeof o.edaCtx === 'object' &&
        o.edaCtxReadVersion === preReadVersion &&
        o.edaCtxCanvasRevision === revision
      );
      edaCtx = canReuseCtx
        ? o.edaCtx
        : (typeof readEdaProjectContext === 'function' ? await readEdaProjectContext() : {});
      if (o.binding) WorkbenchBridge.assertBinding(o.binding, edaCtx);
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
      const fm = eda.sys_FileManager;
      const canReuseSnapshot = Boolean(
        candidateSnapshot &&
        !o.forceRefresh &&
        !o.binding &&
        candidateSnapshot.docFile &&
        candidateSnapshot.buffer &&
        candidateSnapshot.signature &&
        candidateSnapshot.canvasRevision === revision &&
        candidateSnapshot.boardReadVersion === prevReadVersion &&
        sameCanvas(candidateSnapshot.edaCtx, edaCtx) &&
        readVersion === state.boardReadVersion &&
        revision === state.canvasRevision &&
        !state.txRunning
      );
      let editorSource;
      let docFile;
      let buffer;
      let signature;
      if (canReuseSnapshot) {
        docFile = candidateSnapshot.docFile;
        buffer = candidateSnapshot.buffer;
        signature = candidateSnapshot.signature;
      } else {
        // Only associate a stable native source with the matching local export.
        const canCapture = edaCtx.documentUuid && edaCtx.projectUuid &&
          typeof fm.getDocumentSource === 'function' && isLoopbackEndpointUrl(getValidatedBridgeBase());
        if (canCapture) {
          try { editorSource = await readSourceOnce(fm, edaCtx.documentUuid); } catch (_) { /* export-only host */ }
          if (readVersion !== state.boardReadVersion || revision !== state.canvasRevision || state.txRunning) return null;
        }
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
        buffer = await exportedFileBytes(docFile);
        signature = await canvasSignature(buffer);
      }
      const rawDocName = (docFile && docFile.name && docFile.name !== 'eprjphys_current.epro2')
        ? String(docFile.name).trim()
        : '';
      const fname = rawDocName
        ? (/\.(?:epro2|epcb2|epru|eprj3|kicad_pcb)$/i.test(rawDocName) ? rawDocName : rawDocName + '.epro2')
        : (exportBase + '.epro2');
      const canShortCircuit = Boolean(
        (o.auto || o.keepAnalysis) &&
        !o.forceRefresh &&
        !o.binding &&
        !state.boardDirty &&
        !state.requireManualBoardRead &&
        !state.workspaceError &&
        !state.vcs?.editorPending &&
        state.boardToken &&
        signature &&
        signature === state.canvasSignature &&
        sameCanvas(edaCtx, state.loadedBoardIdentity)
      );
      if (canShortCircuit) {
        if (readVersion !== state.boardReadVersion || revision !== state.canvasRevision || state.txRunning) return null;
        if (edaCtx.documentUuid && !sameCanvas(edaCtx, await readEdaProjectContext())) return null;
        if (readVersion !== state.boardReadVersion || revision !== state.canvasRevision || state.txRunning ||
            state.boardDirty || state.requireManualBoardRead || !state.boardToken ||
            signature !== state.canvasSignature || !sameCanvas(edaCtx, state.loadedBoardIdentity)) {
          return null;
        }
        return {
          board_token: state.boardToken,
          filename: state.filename || fname,
          reused: true,
        };
      }
      const hasEditorSource = typeof editorSource === 'string' && Boolean(editorSource);
      const b64Promise = fileOrBlobToBase64(buffer);
      const afterSourcePromise = hasEditorSource
        ? readSourceOnce(fm, edaCtx.documentUuid).catch(() => undefined)
        : Promise.resolve(undefined);
      const [b64, after] = await Promise.all([b64Promise, afterSourcePromise]);
      let postExportCtx = null;
      if (hasEditorSource) {
        // Some hosts regenerate metadata in source text on export. Verify via a second
        // export signature that the PCB did not change, and keep the post-export source.
        let sameSource = after === editorSource;
        if (!sameSource && typeof after === 'string' && after) {
          if (typeof BoardLoadWorker !== 'undefined' && BoardLoadWorker &&
              typeof BoardLoadWorker.sameEditorSource === 'function') {
            sameSource = await BoardLoadWorker.sameEditorSource(editorSource, after);
          } else if (typeof WorkbenchBridge !== 'undefined' &&
              typeof WorkbenchBridge.sameEditorSource === 'function') {
            sameSource = WorkbenchBridge.sameEditorSource(editorSource, after);
          }
        }
        if (sameSource) {
          editorSource = after;
        } else {
          if (readVersion !== state.boardReadVersion || revision !== state.canvasRevision || state.txRunning) return null;
          const checkedRes = await readCanvasSignature(edaCtx, { returnContext: true });
          if (readVersion !== state.boardReadVersion || revision !== state.canvasRevision || state.txRunning) return null;
          if (checkedRes.switched) return null;
          if (checkedRes.signature !== signature) {
            markCanvasDirty();
            throw new Error('导出期间画布已变化，请重新同步。');
          }
          postExportCtx = checkedRes.ctx;
          editorSource = (typeof after === 'string' && after) ? after : undefined;
        }
      } else editorSource = undefined;
      // Avoid iframe OOM/stalls or exceeding HTTP bridge body limits on very large real boards
      // when attaching uncompressed editor_source inline alongside content_base64.
      const MAX_INLINE_EDITOR_SOURCE_CHARS = 32 * 1024 * 1024;
      const MAX_INLINE_INSPECT_CHARS = 80 * 1024 * 1024;
      if (editorSource && (editorSource.length > MAX_INLINE_EDITOR_SOURCE_CHARS ||
          (b64.length + editorSource.length) > MAX_INLINE_INSPECT_CHARS)) {
        editorSource = undefined;
      }
      if (readVersion !== state.boardReadVersion || revision !== state.canvasRevision || state.txRunning) return null;
      if (edaCtx.documentUuid) {
        const liveCtx = postExportCtx || await readEdaProjectContext();
        if (!sameCanvas(edaCtx, liveCtx)) return null;
      }
      if (readVersion !== state.boardReadVersion || revision !== state.canvasRevision || state.txRunning) return null;
      if (state.loadedDocumentUuid && (signature !== state.canvasSignature ||
          !sameCanvas(edaCtx, state.loadedBoardIdentity))) markCanvasDirty();
      return await inspectBoardBase64(fname, b64, {
        readVersion, signature,
        rawBytes: buffer,
        editorSource: editorSource && isLoopbackEndpointUrl(getValidatedBridgeBase()) ? editorSource : undefined,
        deferBaseline: true,
        transactionId: o.binding?.transaction_id || undefined,
        acceptedCopper: o.binding?.accepted_copper || undefined,
        identity: edaCtx,
        silent: Boolean(o.silent),
        forceRefresh: Boolean(o.forceRefresh),
        keepAnalysis: Boolean(o.keepAnalysis),
        keepGen: Boolean(o.keepGen),
        autoAnalyze: o.autoAnalyze !== undefined ? Boolean(o.autoAnalyze) : Boolean(o.auto),
      });
    } catch (err) {
      if (readVersion !== state.boardReadVersion || revision !== state.canvasRevision) return null;
      state.lastBoardSyncError = err;
      if (!edaCtx.hasOpenPcb) {
        if (!o.silent || o.guideIfEmpty) {
          showNoOpenProjectGuidance(edaCtx, o, err);
        }
      } else if (!o.silent) {
        showErrorBanner(err, o.auto ? '自动加载当前 PCB 失败' : '读取当前 PCB 失败', { recovery: 'board-sync' });
      }
      return null;
    } finally {
      AppStore.refresh();
    }
  }

  async function autoLoadOpenPcbIfReady(opts) {
    if (state.requireManualBoardRead) return false;
    const o = opts && typeof opts === 'object' ? opts : {};
    if (!hasEda() || state.txRunning || state.autoLoadInFlight || state.vcs?.revisionBusy || state.vcs?.commitBusy ||
        typeof eda.sys_FileManager?.getDocumentFile !== 'function') return null;
    const preExported = o.preExported || pendingRestoreExport;
    pendingRestoreExport = null;
    const read = state.boardReadVersion;
    const revision = state.canvasRevision;
    const token = state.boardToken;
    const current = () => read === state.boardReadVersion && token === state.boardToken && !state.txRunning;
    state.autoLoadInFlight = true;
    try {
      const edaCtx = await readEdaProjectContext();
      if (!current()) return null;
      if (o.onlyOnChange && (!edaCtx.hasOpenPcb || !edaCtx.documentUuid)) return null;
      if (o.onlyOnChange && token) {
        if (!state.loadedDocumentUuid) return null;
        // Native screenshots and alt-tab both refocus the iframe. Exporting a
        // document here opens the host's modal progress UI even in silent mode.
        // Primitive/net listeners track edits; writes always verify the file.
        const loaded = state.loadedBoardIdentity;
        const sameDocument = edaCtx.documentUuid === state.loadedDocumentUuid;
        if (sameDocument && (!edaCtx.projectUuid || !loaded?.projectUuid) && !o.verifyContent) return null;
        if (sameCanvas(edaCtx, loaded)) {
          if (!o.verifyContent || state.boardDirty) return null;
          try {
            const signature = await readCanvasSignature(edaCtx);
            if (current() && signature !== state.canvasSignature) markCanvasDirty();
          } catch (_err) {
            if (current()) markCanvasDirty();
          }
          return null;
        }
        markCanvasDirty();
      }
      // Signature checks are local even when disconnected or using a remote engine.
      if (!state.connected || state.activeBusyTasks > 0 || state.sample ||
          !isLoopbackEndpointUrl(getValidatedBridgeBase())) return null;
      return await handleReadCurrentPcb({
        auto: true,
        silent: Boolean(o.silent),
        guideIfEmpty: Boolean(o.guideIfEmpty),
        keepAnalysis: Boolean(o.keepAnalysis),
        keepGen: Boolean(o.keepAnalysis),
        autoAnalyze: o.autoAnalyze !== undefined ? Boolean(o.autoAnalyze) : true,
        edaCtx,
        edaCtxReadVersion: read,
        edaCtxCanvasRevision: revision,
        preExported: preExported || undefined,
      });
    } finally {
      state.autoLoadInFlight = false;
    }
  }

  function getOfflineDemoSnapshot() {
    if (typeof BUILT_IN_DEMO_SNAPSHOT === 'undefined' || !BUILT_IN_DEMO_SNAPSHOT || typeof BUILT_IN_DEMO_SNAPSHOT !== 'object') {
      return null;
    }
    return BUILT_IN_DEMO_SNAPSHOT;
  }

  function cloneOfflinePayload(obj) {
    return obj == null ? null : JSON.parse(JSON.stringify(obj));
  }

  function promptConnectEngineForLiveAction(actionLabel) {
    const label = actionLabel ? String(actionLabel) : '执行实时求解操作';
    if (typeof showBanner === 'function') {
      showBanner('当前为演示预览模式（离线快照），' + label + '需连接本地计算引擎。', 'warn', {
        recovery: 'engine',
        actionLabel: '连接本地引擎',
        onAction: () => {
          if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.open === 'function') {
            EngineController.open({ expandSetup: true });
          }
        },
      });
    }
    return false;
  }

  let offlineParamGuardsBound = false;
  function bindOfflineDemoParamGuards() {
    if (offlineParamGuardsBound || typeof document === 'undefined') return;
    offlineParamGuardsBound = true;
    for (const id of ['inputCurrent', 'inputVoltage', 'phyAdvAmbientTempC']) {
      const el = $(id);
      if (!el || typeof el.addEventListener !== 'function') continue;
      el.addEventListener('change', () => {
        if (state.offlineDemo && !state.connected) {
          promptConnectEngineForLiveAction('修改求解参数并重算');
        }
      });
    }
  }

  function loadOfflineDemoSnapshot(opts) {
    const o = opts && typeof opts === 'object' ? opts : {};
    const snap = getOfflineDemoSnapshot();
    if (!snap || !snap.inspect || !snap.scene || !snap.analyses) {
      return null;
    }
    bindOfflineDemoParamGuards();
    const insp = cloneOfflinePayload(snap.inspect);
    const scene = cloneOfflinePayload(snap.scene);
    const analyses = snap.analyses;
    const requestedNet = o.net && analyses[o.net] ? o.net : null;
    const defaultNet = requestedNet ||
      (snap.default_rail && analyses[snap.default_rail] ? snap.default_rail : null) ||
      (insp.default_rail && analyses[insp.default_rail] ? insp.default_rail : null) ||
      Object.keys(analyses)[0] || '';

    state.boardReadVersion += 1;
    state.requestGen += 1;
    state.requireManualBoardRead = false;
    state.boardDirty = false;
    state.offlineDemo = true;
    state.boardToken = insp.board_token || 'offline-demo-stm32f103';
    state.geometryHash = insp.geometry_hash || state.boardToken;
    state.filename = insp.filename || '立创地阔星STM32F103示例板.epro2';
    state.sample = insp.sample || { kind: 'builtin', offline_snapshot: true };
    state.loadedBoardIdentity = null;
    state.loadedDocumentUuid = null;
    state.workspaceError = '';
    state.workspaceErrorDetail = '';
    state.rails = Array.isArray(insp.rails) ? insp.rails : [];
    state.boardSummary = insp.board_summary || null;
    setParseWarnings('inspect', insp.parse_warnings);

    AppStore.clearSelection('physics');
    resetBoardAnalysisState();
    state.pcbScene = scene;
    state.pcbSceneToken = boardSceneKey(state.boardToken);
    if (typeof getPcbCanvasEngine === 'function' && typeof setViewportScene === 'function') {
      const engine = getPcbCanvasEngine();
      if (engine) setViewportScene(engine, scene);
    }

    const layersCount = state.boardSummary && Array.isArray(state.boardSummary.layers)
      ? state.boardSummary.layers.length
      : (state.boardSummary && state.boardSummary.counts && state.boardSummary.counts.copper_layers)
        || (state.boardSummary && state.boardSummary.copper_layer_count)
        || (Array.isArray(scene.layers) ? scene.layers.length : 0);
    const infoText = state.filename + (layersCount ? (' · ' + layersCount + '层') : '');
    if ($('boardInfo')) {
      $('boardInfo').textContent = infoText;
      $('boardInfo').title = infoText;
    }

    const sel = $('railSelect');
    if (sel) {
      renderRailOptions(sel, defaultNet);
      sel.disabled = state.rails.length === 0;
    }
    if ($('btnAnalyze')) $('btnAnalyze').disabled = state.rails.length === 0;
    if ($('btnScanRails')) $('btnScanRails').disabled = state.rails.length === 0;
    state.railRolesByNet = seedRailRolesFromRails(state.rails);
    state.intentDirty = false;
    state.intentSource = 'draft';
    syncRailInputs(false);
    if (defaultNet) state.activeTarget = { net: defaultNet };
    focusRailPrimaryLayer();
    renderRailQuickBar();

    const initialAnalysis = defaultNet && analyses[defaultNet] ? cloneOfflinePayload(analyses[defaultNet]) : null;
    if (initialAnalysis) {
      state.activeMode = 'temp_c';
      if (typeof syncModeTabs === 'function') syncModeTabs();
      applyAnalysisResult(initialAnalysis, 'offline_snapshot', defaultNet, true, { silentBanner: true });
    } else {
      renderKpis();
      renderLayerTabs();
      renderHeatmap();
      renderRightPane();
      AppStore.refresh();
    }
    if (typeof renderContextBar === 'function') renderContextBar();
    if (!o.silent && typeof showBanner === 'function') {
      showBanner(
        '已进入演示预览模式（离线快照）：' + state.filename + '，可自由缩放、切换铜层与温度/压降视图。',
        'info',
        {
          actionLabel: '连接本地引擎',
          onAction: () => {
            if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.open === 'function') {
              EngineController.open({ expandSetup: true });
            }
          },
        }
      );
    }
    return insp;
  }

  let offlineUpgradeInFlight = false;
  if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
    Bus.on('conn:status', (ev) => {
      if (!ev || !ev.connected || ev.wasConnected || !state.offlineDemo || offlineUpgradeInFlight) return;
      offlineUpgradeInFlight = true;
      const activeNet = $('railSelect') ? $('railSelect').value : '';
      Promise.resolve()
        .then(async () => {
          state.offlineDemo = false;
          if (typeof renderContextBar === 'function') renderContextBar();
          await inspectBoardBase64('EprjPhys示例板.epro2', null, {
            sample: 'builtin',
            autoAnalyze: true,
            silent: true,
          });
          if (activeNet && $('railSelect') && $('railSelect').value !== activeNet &&
              state.rails.some((r) => r.net === activeNet)) {
            await selectPhysicsRail(activeNet, { autoAnalyze: true });
          }
          if (typeof showBanner === 'function') {
            showBanner('已连接本地引擎，示例板已无缝升级为实时求解模式。', 'ok');
          }
        })
        .catch(() => {
          // Keep current workspace intact if live upgrade fails transiently
        })
        .finally(() => {
          offlineUpgradeInFlight = false;
        });
    });
  }

  async function handleOpenBuiltinDemo(opts) {
    const o = opts && typeof opts === 'object' && !(typeof Event !== 'undefined' && opts instanceof Event) ? opts : {};
    if (state.txRunning || state.activeBusyTasks > 0) return null;
    if (!state.connected) {
      const hydrated = loadOfflineDemoSnapshot(o);
      if (hydrated) return hydrated;
      if (!o.silent && typeof showBanner === 'function') {
        showBanner('引擎未连接，请先启动或连接求解器引擎后再体验示例板。', 'warn', {
          recovery: 'engine',
          actionLabel: '打开引擎状态',
          onAction: () => {
            if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.open === 'function') {
              EngineController.open({ expandSetup: true });
            }
          },
        });
      }
      if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.open === 'function') {
        EngineController.open({ expandSetup: true });
      }
      return null;
    }
    const autoAnalyze = o.autoAnalyze !== undefined ? Boolean(o.autoAnalyze) : true;
    try {
      return await inspectBoardBase64('EprjPhys示例板.epro2', null, { sample: 'builtin', autoAnalyze });
    } catch (err) {
      showErrorBanner(err, '打开示例板失败');
      return null;
    }
  }

  function isSupportedBoardFileName(name) {
    const proto = _getBoardBridgeProtocol();
    const re = (proto && proto.EXPORT_EXT_RE instanceof RegExp)
      ? proto.EXPORT_EXT_RE
      : /\.(?:epro2|epcb2|epru|eprj3|kicad_pcb)$/i;
    return re.test(String(name || '').trim());
  }

  async function importLocalBoardFile(file) {
    if (!file || state.txRunning || state.activeBusyTasks > 0) return null;
    const fileName = String((file && file.name) || '').trim();
    if (!fileName || !isSupportedBoardFileName(fileName)) {
      if (typeof showBanner === 'function') {
        showBanner(
          '不支持的文件格式「' + (fileName || '未命名文件') + '」，请导入 .kicad_pcb / .epro2 / .epcb2 / .epru / .eprj3 文件。',
          'warn',
          { title: '文件格式不支持' },
        );
      }
      return null;
    }
    const readVersion = ++state.boardReadVersion;
    try {
      const buffer = await exportedFileBytes(file);
      if (readVersion !== state.boardReadVersion || state.txRunning) return null;
      const b64 = await fileOrBlobToBase64(buffer);
      if (readVersion !== state.boardReadVersion || state.txRunning) return null;
      return await inspectBoardBase64(fileName, b64, {
        readVersion,
        rawBytes: buffer,
        autoAnalyze: state.autoAnalyzeOnLoad !== false,
      });
    } catch (err) {
      if (readVersion === state.boardReadVersion) showErrorBanner(err, '打开本地工程失败');
      return null;
    }
  }

  async function handleLocalFileChange(ev) {
    const target = ev && ev.target ? /** @type {HTMLInputElement} */ (ev.target) : null;
    const file = target && target.files && target.files[0];
    if (target) target.value = '';
    if (!file) return null;
    return await importLocalBoardFile(file);
  }

  /**
   * @param {HTMLElement | null} hostEl
   */
  function bindWorkspaceBoardDrop(hostEl) {
    if (!hostEl || (hostEl.dataset && hostEl.dataset.boardDropBound === '1')) return;
    if (hostEl.dataset) hostEl.dataset.boardDropBound = '1';

    let overlay = hostEl.querySelector(':scope > .eds-board-drop-overlay');
    if (!overlay && typeof document !== 'undefined') {
      overlay = document.createElement('div');
      overlay.className = 'eds-board-drop-overlay';
      overlay.setAttribute('aria-hidden', 'true');
      overlay.innerHTML =
        '<div class="eds-board-drop-overlay-card">' +
          '<div class="eds-board-drop-overlay-title">释放以导入 PCB 文件</div>' +
          '<div class="eds-board-drop-formats">' +
            '<span class="eds-board-format-chip">.kicad_pcb</span>' +
            '<span class="eds-board-format-chip">.epro2</span>' +
            '<span class="eds-board-format-chip">.epcb2</span>' +
            '<span class="eds-board-format-chip">.epru</span>' +
            '<span class="eds-board-format-chip">.eprj3</span>' +
          '</div>' +
        '</div>';
      hostEl.appendChild(overlay);
    }

    let dragDepth = 0;

    function isInsideSilkPreview(ev) {
      const target = ev && ev.target;
      return Boolean(target && typeof target.closest === 'function' && target.closest('#silkPreviewStage'));
    }

    function isBoardBusy() {
      return Boolean(state.txRunning || state.activeBusyTasks > 0);
    }

    function hasFileTransfer(ev) {
      const dt = ev && ev.dataTransfer;
      if (!dt) return false;
      if (dt.files && dt.files.length > 0) return true;
      if (dt.types) {
        const types = Array.from(dt.types);
        return types.includes('Files') || types.includes('application/x-moz-file');
      }
      return false;
    }

    function setDragActive(active) {
      hostEl.classList.toggle('is-board-drag-over', Boolean(active));
    }

    hostEl.addEventListener('dragenter', (ev) => {
      if (isInsideSilkPreview(ev) || isBoardBusy() || !hasFileTransfer(ev)) return;
      ev.preventDefault();
      dragDepth += 1;
      setDragActive(true);
    });

    hostEl.addEventListener('dragover', (ev) => {
      if (isInsideSilkPreview(ev) || isBoardBusy() || !hasFileTransfer(ev)) return;
      ev.preventDefault();
      if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'copy';
      setDragActive(true);
    });

    hostEl.addEventListener('dragleave', (ev) => {
      if (isInsideSilkPreview(ev)) return;
      if (dragDepth > 0) dragDepth -= 1;
      if (dragDepth <= 0) {
        dragDepth = 0;
        setDragActive(false);
      }
    });

    hostEl.addEventListener('drop', (ev) => {
      if (isInsideSilkPreview(ev)) return;
      dragDepth = 0;
      setDragActive(false);
      if (!hasFileTransfer(ev)) return;
      ev.preventDefault();
      if (isBoardBusy()) return;
      const files = ev.dataTransfer && ev.dataTransfer.files ? Array.from(ev.dataTransfer.files) : [];
      if (files.length === 0) return;
      if (files.length > 1) {
        if (typeof showBanner === 'function') {
          showBanner(
            '一次仅支持拖放导入单个 PCB 文件（.kicad_pcb / .epro2 / .epcb2 / .epru / .eprj3）。',
            'warn',
            { title: '请拖放单个文件' },
          );
        }
        return;
      }
      void importLocalBoardFile(files[0]);
    });
  }

