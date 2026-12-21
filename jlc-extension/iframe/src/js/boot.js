  // ===== Event Bindings & EDS Shell Boot =====
  $('btnParseWarningsToggle').addEventListener('click', () => {
    state.parseWarningsExpanded = !state.parseWarningsExpanded;
    renderParseWarningsBar();
  });
  $('btnParseWarningsDismiss').addEventListener('click', () => {
    state.parseWarningsDismissedSig = collectParseWarnings().join('\n');
    renderParseWarningsBar();
  });
  $('btnCheck').addEventListener('click', typeof handleSettingsCheckBridge === 'function' ? handleSettingsCheckBridge : handleCheckBridge);
  $('fileInput').addEventListener('change', handleLocalFileChange);
  $('railSelect').addEventListener('change', () => selectPhysicsRail($('railSelect').value));
  $('railQuickBar').addEventListener('click', (ev) => {
    const pill = ev.target.closest('[data-rail-net]');
    if (pill) selectPhysicsRail(pill.dataset.railNet);
  });
  $('btnQuickScanRails').addEventListener('click', async (ev) => {
    if (state.txRunning || state.railScanRunning || !state.boardToken) return;
    const button = ev.currentTarget;
    button.disabled = true;
    try {
      await handleScanAllRails();
    } finally {
      button.disabled = false;
    }
  });
  // Capture the choice before renderLayerTabs replaces the clicked node.
  $('layerTabs').addEventListener('click', (ev) => {
    if (ev.target.closest('button.tab')) state.userPickedLayerNet = $('railSelect').value;
  }, true);
  $('inputVoltage').addEventListener('change', () => AppStore.refresh());
  $('inputCurrent').addEventListener('change', () => AppStore.refresh());
  if ($('btnScanRails')) $('btnScanRails').addEventListener('click', handleScanAllRails);
  if ($('btnAnalyze')) $('btnAnalyze').addEventListener('click', () => handleAnalyze({ forceRefresh: false }));
  $('btnClearHighlight').addEventListener('click', handleClearHighlightClick);
  $('btnCloseBanner').addEventListener('click', hideBanner);

  if ($('btnCanvasFit')) {
    $('btnCanvasFit').addEventListener('click', () => {
      if (typeof fitPcbCanvasView === 'function') fitPcbCanvasView();
    });
  }
  $('chkFieldContours').addEventListener('change', scheduleHeatmapRender);
  if ($('chkShowHeatmapOverlay')) {
    $('chkShowHeatmapOverlay').addEventListener('change', (ev) => {
      setPcbOverlayVisible(ev.target.checked);
    });
  }
  [
    ['chkHlModified', 'modifiedPoints'],
    ['chkHlComponents', 'components'],
    ['chkHlCopper', 'copper'],
    ['chkHlVias', 'vias'],
  ].forEach(([elId, cat]) => {
    const el = $(elId);
    if (!el) return;
    el.addEventListener('change', (ev) => {
      const enabled = Boolean(ev.target.checked);
      if (state.highlightFilters) state.highlightFilters[cat] = enabled;
      if (typeof setPcbHighlightCategory === 'function') setPcbHighlightCategory(cat, enabled);
    });
  });

  $('btnAdvToggle').addEventListener('click', () => {
    state.advOpen = !state.advOpen;
    $('advBar').classList.toggle('show', state.advOpen);
    PhysicsPanel.drawer('advBar', state.advOpen);
    updateAdvButtonLabel();
    scheduleHeatmapRender();
  });
  $('dxSelect').addEventListener('change', () => { updateAdvButtonLabel(); AppStore.refresh(); });
  try { $('chkCoupled').checked = localStorage.getItem('eprjphys.coupled') !== 'false'; } catch (_e) { /* optional settings */ }
  $('chkCoupled').addEventListener('change', () => {
    try { localStorage.setItem('eprjphys.coupled', String($('chkCoupled').checked)); } catch (_e) { /* optional settings */ }
    updateAdvButtonLabel();
    AppStore.refresh();
  });
  $('chkLoopGnd').closest('label').title = GLOSSARY.loop;
  $('chkRoiZoom').closest('label').title = GLOSSARY.roi;
  $('btnIntentToggle').title = GLOSSARY.intent;
  $('chkLoopGnd').addEventListener('change', () => { updateAdvButtonLabel(); AppStore.refresh(); });
  $('chkRoiZoom').addEventListener('change', () => { updateAdvButtonLabel(); AppStore.refresh(); });

  $('btnIntentToggle').addEventListener('click', () => {
    state.intentOpen = !state.intentOpen;
    $('intentDrawer').classList.toggle('show', state.intentOpen);
    updateIntentToggleLabel();
    if (state.intentOpen) renderIntentDrawer();
    PhysicsPanel.drawer('intentDrawer', state.intentOpen);
    scheduleHeatmapRender();
  });
  $('btnLoadIntent').addEventListener('click', async () => {
    await loadIntentFromBridge({ silent: false });
    renderRailQuickBar();
  });
  $('roleEditorBody').addEventListener('click', (ev) => {
    if (ev.target.closest('.role-btn')) renderRailQuickBar();
  });
  $('btnSaveIntent').addEventListener('click', saveIntentToBridge);
  $('btnResetIntent').addEventListener('click', () => {
    state.railRolesByNet = seedRailRolesFromRails(state.rails);
    state.devicePowers = [];
    state.intentDirty = false;
    state.intentSource = 'draft';
    if ($('intentPathInput')) $('intentPathInput').value = '';
    renderIntentDrawer();
    renderRailQuickBar();
    showBanner('已恢复为当前工程自动识别的源/负载角色与默认功耗。', 'info');
  });
  $('btnAddDeviceRow').addEventListener('click', (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    state.devicePowers.push({ refdes: '', dissipation_w: '1.0', theta_ja_c_per_w: null, note: '' });
    state.intentDirty = true;
    updateIntentToggleLabel();
    renderDevicePowerEditor();
    const sec = $('secDevicePower');
    if (sec) sec.open = true;
  });
  $('chkShowPatchOverlay').addEventListener('change', (ev) => {
    state.showPatchOverlay = Boolean(ev.target.checked);
    if (!state.showPatchOverlay) {
      state.hoveredPatchId = null;
      hideCanvasTooltip();
    }
    scheduleHeatmapRender();
  });
  if (typeof bindDesignRulesModal === 'function') {
    bindDesignRulesModal();
  }
  if (typeof GndWorkbench !== 'undefined' && GndWorkbench && typeof GndWorkbench.bind === 'function') {
    GndWorkbench.bind();
  }
  TopologyWorkbench.bind();
  if (typeof SilkscreenWorkbench !== 'undefined' && SilkscreenWorkbench && typeof SilkscreenWorkbench.bind === 'function') {
    SilkscreenWorkbench.bind();
  }
  if (typeof FilterWorkbench !== 'undefined' && FilterWorkbench && typeof FilterWorkbench.bind === 'function') {
    FilterWorkbench.bind();
  }
  if ($('chkHidePassed')) {
    $('chkHidePassed').checked = Boolean(state.hidePassed);
    $('chkHidePassed').addEventListener('change', (ev) => {
      state.hidePassed = Boolean(ev.target.checked);
      renderRightPane();
      scheduleHeatmapRender();
    });
  }

  $('bridgeUrl').addEventListener('change', async () => {
    try {
      const res = await confirmAndApplyBridgeUrl($('bridgeUrl').value);
      if (res && res.accepted && res.changed) {
        EngineController.retryNow();
      }
    } catch (err) {
      showErrorBanner(err, '引擎地址校验失败');
    }
  });

  if ($('btnThemeToggle')) $('btnThemeToggle').addEventListener('click', () => {
    const cur = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    applyTheme(cur === 'dark' ? 'light' : 'dark', 'manual');
  });

  bindStitchDrawer();
  $('modeTabs').querySelectorAll('.tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      $('stitchField').value = '';
      selectAnalysisMode(btn.getAttribute('data-mode'));
    });
  });

  $('rightTabs').querySelectorAll('.tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.activeRightTab = btn.getAttribute('data-rtab');
      PhysicsPanel.changeTab();
      $('rightTabs').querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t === btn));
      renderRightPane();
    });
  });

  const canvas = $('heatmapCanvas');
  function handlePhysicsCanvasAction(action) {
    if (action === 'clear_selection') {
      state.activeTarget = null;
      if (typeof AppStore !== 'undefined' && AppStore.clearSelection) AppStore.clearSelection('physics');
      if (typeof syncActiveRowHighlight === 'function') syncActiveRowHighlight();
      if (typeof clearEdaHighlights === 'function') clearEdaHighlights();
      scheduleHeatmapRender();
      return;
    }
    if (action === 'prev_layer' || action === 'next_layer') {
      const tabs = $('layerTabs') ? Array.from($('layerTabs').querySelectorAll('button[data-layer]')) : [];
      if (tabs.length > 1) {
        const curIdx = Math.max(0, tabs.findIndex((b) => b.classList.contains('active')));
        const nextIdx = (curIdx + (action === 'next_layer' ? 1 : -1) + tabs.length) % tabs.length;
        tabs[nextIdx].click();
      }
      return;
    }
    if (action === 'prev_finding' || action === 'next_finding') {
      const rows = $('rightBody') ? Array.from($('rightBody').querySelectorAll('tr.row-clickable')) : [];
      if (rows.length > 0) {
        const curIdx = rows.findIndex((r) => r.classList.contains('row-active'));
        const nextIdx = curIdx < 0
          ? 0
          : (curIdx + (action === 'next_finding' ? 1 : -1) + rows.length) % rows.length;
        rows[nextIdx].click();
        rows[nextIdx].scrollIntoView({ block: 'nearest', behavior: 'smooth' });
      }
    }
  }
  bindPcbViewport(canvas, scheduleHeatmapRender, null, handlePhysicsCanvasAction);
  bindHeatmapTelemetryOnce(canvas);
  Bus.on('pcb-scene-ready', focusRailPrimaryLayer);
  canvas.addEventListener('mousemove', (ev) => {
    const pt = canvasEventToCoords(ev);
    if (!pt) {
      if (state.hoveredPatchId != null) {
        state.hoveredPatchId = null;
        scheduleHeatmapRender();
      }
      hideCanvasTooltip();
      canvas.style.cursor = 'crosshair';
      $('hoverReadout').textContent = '滚轮缩放 · 中键/右键拖动平移 · 左键单击选中，双击在嘉立创 EDA 中定位';
      return;
    }
    const hit = hitTestCanvasPatch(pt.px, pt.py);
    if (hit) {
      canvas.style.cursor = 'pointer';
      const hoverKey = hit.hoverKey || (hit.patch && hit.patch.patch_id) || null;
      if (state.hoveredPatchId !== hoverKey) {
        state.hoveredPatchId = hoverKey;
        scheduleHeatmapRender();
      }
      showCanvasPatchTooltip(hit, pt.px, pt.py);
      if (hit.kind === 'split' && hit.item) {
        const sp = hit.item;
        $('hoverReadout').textContent =
          '地平面跨分割 ' + (sp.net || '') + ' @ (' + hit.xMm.toFixed(2) + ', ' + hit.yMm.toFixed(2) + ') mm | 单击选中，双击在 EDA 定位';
      } else if (hit.kind === 'hotspot' && hit.item) {
        const hs = hit.item;
        $('hoverReadout').textContent =
          '热点 #' + (hs.rank || (hit.idx + 1)) + ' (' + fmtNum(hs.drop_mv, 1) + ' mV) @ (' + hit.xMm.toFixed(2) + ', ' + hit.yMm.toFixed(2) + ') mm | 单击选中，双击在 EDA 定位';
      } else if (hit.patch) {
        const kindLabel = hit.patch.kind_label || translatePatchKind(hit.patch.kind);
        $('hoverReadout').textContent =
          '候选修改 P' + (hit.idx + 1) + ' (' + kindLabel + ') | ' + (hit.patch.net || '') +
          ' @ (' + hit.xMm.toFixed(2) + ', ' + hit.yMm.toFixed(2) + ') mm | 单击聚焦列表，双击在 EDA 定位';
      }
      return;
    }
    if (state.hoveredPatchId != null) {
      state.hoveredPatchId = null;
      scheduleHeatmapRender();
    }
    hideCanvasTooltip();
    canvas.style.cursor = 'crosshair';
    const valStr = pt.val !== null && pt.val !== undefined && Number.isFinite(pt.val)
      ? EDS.reading(pt.val, 2) + ' ' + pt.unit
      : '无铜区';
    $('hoverReadout').textContent =
      '(' + pt.xMm.toFixed(2) + ', ' + pt.yMm.toFixed(2) + ') mm | (' +
      pt.xMil.toFixed(1) + ', ' + pt.yMil.toFixed(1) + ') mil | 当前值: ' + valStr;
  });

  canvas.addEventListener('mouseleave', () => {
    if (state.hoveredPatchId != null) {
      state.hoveredPatchId = null;
      scheduleHeatmapRender();
    }
    hideCanvasTooltip();
  });

  // Single click = inspect inside the panel only (never touches the host canvas).
  // Double click = clear host highlights and zoom the PCB to the clicked spot.
  function heatmapHitAt(ev) {
    const pt = canvasEventToCoords(ev);
    if (!pt) return null;
    const hit = hitTestCanvasPatch(pt.px, pt.py);
    return { pt, hit };
  }

  canvas.addEventListener('click', (ev) => {
    const engine = typeof getPcbCanvasEngine === 'function' ? getPcbCanvasEngine() : null;
    if (engine && engine._recentDragUntil && Date.now() < engine._recentDragUntil) return;
    const ctrl = typeof getCanvasControls === 'function' ? getCanvasControls() : { leftClick: 'select' };
    if (ctrl.leftClick === 'none') return;
    if (ctrl.leftClick === 'fit_view') {
      if (engine) {
        engine.pushCameraHistory?.();
        engine.fitToBoard();
        engine.pushCameraHistory?.();
        scheduleHeatmapRender();
      }
      return;
    }
    if (ctrl.leftClick === 'clear_selection') {
      handlePhysicsCanvasAction('clear_selection');
      return;
    }
    const r = heatmapHitAt(ev);
    if (!r) return;
    const { pt, hit } = r;
    if (ctrl.leftClick === 'locate_eda') {
      const netName = (state.analysis && state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
      locateInEda(netName, null, pt.xMil, pt.yMil, {
        targetId: 'canvas_click',
        layer: state.activeLayer,
        xMm: pt.xMm,
        yMm: pt.yMm,
        label: '画布定位位置',
      });
      return;
    }
    if (hit) {
      if (hit.kind === 'split' && hit.item) {
        const sp = hit.item;
        const targetId = hit.hoverKey || ('sp_' + hit.idx + '_' + (sp.net || ''));
        switchRightTab('splits');
        state.activeTarget = {
          id: targetId,
          net: sp.net || '',
          layer: sp.layer || null,
          xMm: hit.xMm,
          yMm: hit.yMm,
          label: sp.kind_label || translateSplitKind(sp.kind),
        };
        selectFinding(sp, targetId, 'split');
        syncActiveRowHighlight();
        scheduleHeatmapRender();
        const row = $('rightBody') && $('rightBody').querySelector('tr[data-target-id="' + targetId.replace(/"/g, '\\"') + '"]');
        if (row && typeof row.scrollIntoView === 'function') {
          row.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        }
        return;
      }
      if (hit.kind === 'hotspot' && hit.item) {
        const hs = hit.item;
        const targetId = hit.hoverKey || ('hs_' + (hs.rank || (hit.idx + 1)) + '_' + (hs.layer || ''));
        switchRightTab('hotspots');
        state.activeTarget = {
          id: targetId,
          net: hs.net || '',
          layer: hs.layer || null,
          xMm: hit.xMm,
          yMm: hit.yMm,
          label: '热点 #' + (hs.rank || (hit.idx + 1)),
        };
        selectFinding(hs, targetId, 'hotspot');
        syncActiveRowHighlight();
        scheduleHeatmapRender();
        const row = $('rightBody') && $('rightBody').querySelector('tr[data-target-id="' + targetId.replace(/"/g, '\\"') + '"]');
        if (row && typeof row.scrollIntoView === 'function') {
          row.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        }
        return;
      }
      if (hit.patch) {
        const p = hit.patch;
        const targetId = 'patch_' + (p.patch_id || hit.idx);
        switchRightTab('patches');
        state.activeTarget = {
          id: targetId,
          net: p.net || '',
          layer: p.layer || null,
          xMm: hit.xMm,
          yMm: hit.yMm,
          label: 'P' + (hit.idx + 1) + ' ' + (p.kind_label || translatePatchKind(p.kind)),
        };
        AppStore.select({ ws: 'physics', kind: 'patch', id: targetId, item: p, label: state.activeTarget.label });
        syncActiveRowHighlight();
        scheduleHeatmapRender();
        const row = $('rightBody') && $('rightBody').querySelector('tr[data-target-id="' + targetId.replace(/"/g, '\\"') + '"]');
        if (row && typeof row.scrollIntoView === 'function') {
          row.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        }
        return;
      }
    }
    $('hoverReadout').textContent =
      '已选 (' + pt.xMm.toFixed(2) + ', ' + pt.yMm.toFixed(2) + ') mm · 双击在 PCB 中定位';
  });

  canvas.addEventListener('dblclick', (ev) => {
    const ctrl = typeof getCanvasControls === 'function' ? getCanvasControls() : { leftDblClick: 'locate_eda' };
    if (ctrl.leftDblClick !== 'locate_eda') return;
    const r = heatmapHitAt(ev);
    if (!r) return;
    const { pt, hit } = r;
    if (hit) {
      if (hit.kind === 'split' && hit.item) {
        locateTarget(hit.item, {
          net: hit.item.net,
          targetId: hit.hoverKey,
          layer: hit.item.layer,
          label: hit.item.kind_label || translateSplitKind(hit.item.kind),
        });
        return;
      }
      if (hit.kind === 'hotspot' && hit.item) {
        const netName = (state.analysis && state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
        locateTarget(hit.item, {
          net: hit.item.net || netName,
          targetId: hit.hoverKey,
          layer: hit.item.layer,
          label: '热点 #' + (hit.item.rank || (hit.idx + 1)),
        });
        return;
      }
      if (hit.patch) {
        const p = hit.patch;
        locateTarget(p, {
          net: p.net,
          targetId: 'patch_' + (p.patch_id || hit.idx),
          label: '候选修改 P' + (hit.idx + 1) + ' · ' + (p.kind_label || translatePatchKind(p.kind)),
        });
        return;
      }
    }
    const netName = (state.analysis && state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
    locateInEda(netName, null, pt.xMil, pt.yMil, {
      targetId: 'canvas_click',
      layer: state.activeLayer,
      xMm: pt.xMm,
      yMm: pt.yMm,
      label: '画布双击位置',
    });
  });

  window.addEventListener('resize', () => {
    scheduleHeatmapRender();
  });
  window.addEventListener('beforeunload', () => {
    clearEdaHighlights();
    if (state.vcs && state.vcs.ttlTimerId != null) {
      clearInterval(state.vcs.ttlTimerId);
      state.vcs.ttlTimerId = null;
    }
  });

  if (typeof MutationObserver !== 'undefined') {
    const mo = new MutationObserver(() => {
      syncThemeButtonLabel();
      scheduleHeatmapRender();
    });
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  }

  // Expose minimal EDS hook on window for workspace modules and headless verification
  window.__EPRJPHYS_EDS__ = {
    router: Router,
    store: AppStore,
    bus: Bus,
    eds: EDS,
    topologyWorkbench: TopologyWorkbench,
    gndWorkbench: typeof GndWorkbench !== 'undefined' ? GndWorkbench : null,
    silkscreenWorkbench: typeof SilkscreenWorkbench !== 'undefined' ? SilkscreenWorkbench : null,
    filterWorkbench: typeof FilterWorkbench !== 'undefined' ? FilterWorkbench : null,
    normalizeError,
    truncateErrorText,
    setTheme: (t) => applyTheme(t, false),
  };
  window.EprjPhysShell = Object.assign(window.EprjPhysShell || {}, {
    topologyWorkbench: TopologyWorkbench,
    gndWorkbench: typeof GndWorkbench !== 'undefined' ? GndWorkbench : null,
    silkscreenWorkbench: typeof SilkscreenWorkbench !== 'undefined' ? SilkscreenWorkbench : null,
    filterWorkbench: typeof FilterWorkbench !== 'undefined' ? FilterWorkbench : null,
  });

  // Global uncaught error guard: translate unexpected JS/host class errors into readable guidance
  // with truncated technical details as fallback, rate-limited to avoid flooding.
  let lastGlobalErrAt = 0;
  function handleUnexpectedRuntimeError(err) {
    const now = Date.now();
    if (now - lastGlobalErrAt < 2500) return;
    const msg = String((err && err.message) || err || '').slice(0, 256);
    if (!msg || /ResizeObserver loop/i.test(msg)) return;
    lastGlobalErrAt = now;
    try {
      showErrorBanner(err, '页面交互异常');
    } catch (_eBanner) {
      // Never let error reporting itself throw
    }
  }
  window.addEventListener('error', (ev) => {
    handleUnexpectedRuntimeError((ev && ev.error) || (ev && ev.message));
  });
  window.addEventListener('unhandledrejection', (ev) => {
    handleUnexpectedRuntimeError(ev && ev.reason);
  });

  function engineVersionMismatch(version) {
    const base = (value) => String(value || '').trim().replace(/^v/, '').replace(/-dev$/, '');
    return Boolean(version && base(version) !== base(EXT_EFFECTIVE_VERSION));
  }

  function renderBuildTrustUi() {
    const extVerified = Boolean(EXT_IS_VERIFIED_RELEASE);
    const engTrust = state.engineBuildTrust && typeof state.engineBuildTrust === 'object'
      ? state.engineBuildTrust
      : null;
    const engConnected = Boolean(state.connected && state.engineVersion);
    const engVerified = Boolean(
      engTrust && engTrust.verified === true && engTrust.is_dev === false
    );
    const verified = engConnected && extVerified && engVerified;
    const mismatch = engConnected && engineVersionMismatch(state.engineVersion);
    const statusPill = $('buildChannelPill');
    if (statusPill) {
      statusPill.style.display = 'none';
      statusPill.textContent = '';
    }
    const badge = $('cfgBuildChannelBadge');
    if (badge) {
      badge.className = 'pill ' + (!engConnected || mismatch ? 'warn' : 'ok');
      badge.textContent = !state.connected ? '未连接' : !engConnected ? '版本未知' :
        mismatch ? '版本不匹配' : verified ? '已验证' : '已连接';
    }
    const verEl = $('cfgBuildVersionText');
    if (verEl) {
      verEl.textContent = '扩展 ' + EXT_EFFECTIVE_VERSION + ' · 引擎 ' +
        (engConnected ? state.engineVersion : state.connected ? '版本未知' : '未连接');
    }
    const detailEl = $('cfgBuildTrustDetail');
    if (detailEl) {
      detailEl.textContent = !state.connected ? '等待连接求解引擎。' :
        !engConnected ? '引擎未报告版本，无法检查兼容性。' :
        mismatch ? '扩展与引擎版本不匹配，建议安装配套版本。' :
        verified ? '扩展与引擎版本一致，构建已验证。' : '扩展与引擎版本一致，构建未验证。';
    }
    const ota = otaController?.getStatus();
    const otaEl = $('cfgTaskOtaStatus');
    if (otaEl) {
      const moduleLabel = ota?.revision ? '任务模块 ' + ota.revision.slice(0, 12) : '内置任务模块';
      const stage = { probation: '待业务验证', confirmed: '业务已验证', 'rolled-back': '已回退',
        unsupported: '当前环境不支持热更新' }[ota?.activeState];
      otaEl.textContent = moduleLabel + (stage ? ' · ' + stage : '') +
        (ota?.lastError ? ' · ' + truncateErrorText(ota.lastError, MAX_ERROR_MESSAGE_CHARS) : '');
    }
    const rollback = $('cfgTaskRollback');
    if (rollback) {
      rollback.hidden = !ota?.canRollback;
      rollback.onclick = rollbackTaskOta;
    }

    const stampEl = $('buildStampBadge');
    if (stampEl) {
      const displayStamp = EXT_IS_DEV_BUILD && BUILD_STAMP.indexOf('-dev') < 0
        ? BUILD_STAMP + '-dev'
        : BUILD_STAMP;
      stampEl.textContent = '[' + displayStamp + ']';
    }

    const attEl = $('buildAttestationBadge');
    if (attEl) {
      const parts = [];
      parts.push('ext:' + (EXT_ATTESTATION_FP || 'unverified'));
      if (engConnected) {
        const engFp = engTrust && engTrust.attestation_fingerprint
          ? String(engTrust.attestation_fingerprint)
          : 'unverified';
        parts.push('engine:' + engFp);
      }
      attEl.textContent = parts.join(' | ');
    }
  }

  // Initial theme, persisted bridge URL, build badge, OTA status, shell mount + silent health check
  initTheme();
  initBridgeUrl();
  initVcsStateFromStorage();
  bindShellChrome();
  PhysicsPanel.init();
  WorkspaceLayout.init();
  updateAdvButtonLabel();
  updateIntentToggleLabel();
  renderIntentDrawer();
  renderKpis();
  renderBuildTrustUi();

  let initialWs = 'physics';
  try {
    const qsWs = new URLSearchParams(window.location.search || '').get('ws');
    if (qsWs && WS_ORDER.includes(qsWs)) initialWs = qsWs;
  } catch (_e) { /* ignore */ }
  Router.navigate(initialWs);
  renderHeatmap();
  renderRightPane();
  renderContextBar(AppStore.get());

  function extractCustomerCodeFromValue(val) {
    if (val == null) return '';
    if (typeof val === 'string' || typeof val === 'number') {
      return String(val).trim();
    }
    if (typeof val === 'object') {
      const keys = [
        'customerCode', 'customer_code', 'userCode', 'user_code',
        'code', 'uid', 'username', 'userName', 'nickname', 'name',
      ];
      for (const k of keys) {
        const v = val[k];
        if (v != null && String(v).trim()) {
          return String(v).trim();
        }
      }
    }
    return '';
  }

  async function resolveEdaCustomerCode() {
    if (!hasEda()) return '';
    const namespaces = [
      eda.sys_Environment,
      eda.sys_ClientSystem,
      eda.dmt_User,
      eda.sys_User,
      eda.sys_Account,
    ].filter(Boolean);
    const methods = [
      'getCustomerCode',
      'getUserCode',
      'getUserInfo',
      'getCurrentUser',
      'getAccountInfo',
      'getUserName',
    ];
    for (const ns of namespaces) {
      for (const fn of methods) {
        if (typeof ns[fn] !== 'function') continue;
        try {
          const res = await ns[fn]();
          const code = extractCustomerCodeFromValue(res);
          if (code) {
            state.edaCustomerCode = code;
            return code;
          }
        } catch (_eProbe) {
          // Optional host API; try next candidate
        }
      }
      const direct = extractCustomerCodeFromValue(ns);
      if (direct) {
        state.edaCustomerCode = direct;
        return direct;
      }
    }
    return '';
  }

  function isNumericOsOwner(ownerStr) {
    const cleaned = String(ownerStr || '').trim().replace(/^human:/i, '');
    return /^\d{4,}$/.test(cleaned);
  }

  function applyDefaultOwnerFromHealth(healthData) {
    const suggested = healthData && typeof healthData.default_owner === 'string'
      ? healthData.default_owner.trim()
      : '';
    const preferred = state.edaCustomerCode || (!isNumericOsOwner(suggested) ? suggested : '');
    if (preferred) {
      state.defaultOwner = preferred;
      if (!state.ownerCustomized && (!state.vcs.owner || state.vcs.owner === 'human:engineer' || isNumericOsOwner(state.vcs.owner))) {
        state.vcs.owner = preferred;
      }
    } else if (suggested && (!state.defaultOwner || state.defaultOwner === 'human:engineer')) {
      state.defaultOwner = suggested;
      if (!state.ownerCustomized && (!state.vcs.owner || state.vcs.owner === 'human:engineer')) {
        state.vcs.owner = suggested;
      }
    }
  }

  function onEngineReady(data) {
    if (typeof WorkbenchBridge !== 'undefined') WorkbenchBridge.start();
    if (data && typeof data === 'object') {
      state.engineVersion = typeof data.version === 'string' ? data.version.trim() : '';
      state.engineBuildStamp = typeof data.build_stamp === 'string' ? data.build_stamp.trim() : '';
      state.engineBuildTrust = data.build_trust && typeof data.build_trust === 'object'
        ? data.build_trust
        : null;
      renderBuildTrustUi();
    }
    applyDefaultOwnerFromHealth(data);
    resolveEdaCustomerCode().then((code) => {
      if (!code) return;
      state.defaultOwner = code;
      if (!state.ownerCustomized || isNumericOsOwner(state.vcs.owner)) {
        state.vcs.owner = code;
        if ($('cfgOwner') && document.activeElement !== $('cfgOwner')) {
          $('cfgOwner').value = code;
        }
        AppStore.refresh();
      }
    }).catch(() => {});

    if (typeof EpOtaCatalogs !== 'undefined' && EpOtaCatalogs) {
      const healthCatRev =
        data && typeof data.ota_catalog_revision === 'string' ? data.ota_catalog_revision.trim() : '';
      if (typeof EpOtaCatalogs.notifyHealthRevision === 'function') {
        EpOtaCatalogs.notifyHealthRevision(healthCatRev);
      } else if (typeof EpOtaCatalogs.syncIfNeeded === 'function') {
        EpOtaCatalogs.syncIfNeeded(healthCatRev).catch(() => {});
      }
    }
    bridgeRequest('/api/v1/metrics/catalog', 'GET', null, { timeoutMs: 6000 })
      .then((cat) => AppStore.setMetricCatalog(cat))
      .catch(() => { /* keep built-in fallback catalog */ });
    const activeOrigin = getValidatedBridgeBase();
    const isLoopback = isLoopbackEndpointUrl(activeOrigin);
    if (state.requireManualBoardRead) {
      showBanner('已切换引擎。请手动读取当前 PCB 或打开工程文件。', 'info');
      return;
    }
    if (isLoopback && !state.boardToken && typeof restoreCachedSession === 'function') {
      restoreCachedSession().then((restored) => {
        if (restored) return;
        if (hasEda()) {
          autoLoadOpenPcbIfReady({
            auto: true,
            silent: true,
            guideIfEmpty: !state.boardToken,
            autoAnalyze: Boolean(state.autoAnalyzeOnLoad),
          });
        } else if (state.vcs && state.vcs.repoRoot) {
          vcsRefreshAll({ silent: true });
        }
      }).catch(() => {
        if (hasEda()) {
          autoLoadOpenPcbIfReady({
            auto: true,
            silent: true,
            guideIfEmpty: !state.boardToken,
            autoAnalyze: Boolean(state.autoAnalyzeOnLoad),
          });
        }
      });
    } else if (hasEda()) {
      if (isLoopback) {
        // Reconnecting on focus must not re-export an already loaded document.
        autoLoadOpenPcbIfReady({
          onlyOnChange: Boolean(state.boardToken),
          auto: true,
          silent: true,
          guideIfEmpty: !state.boardToken,
          autoAnalyze: Boolean(state.autoAnalyzeOnLoad),
        });
      } else if (!warnedRemoteAutoUploadOrigins.has(activeOrigin)) {
        warnedRemoteAutoUploadOrigins.add(activeOrigin);
        const epInfo = classifyEngineEndpoint(activeOrigin);
        showBanner(
          '当前已连接外部求解器（' + activeOrigin + (epInfo && epInfo.isRemotePlainHttp ? ' · 明文 HTTP' : '') +
            '），已暂停自动上传 PCB，请确认后手动点击「读取当前 PCB」。',
          epInfo && epInfo.isRemotePlainHttp ? 'warn' : 'info',
          { title: '远程求解器模式' }
        );
      }
    } else if (state.vcs && state.vcs.repoRoot) {
      vcsRefreshAll({ silent: true });
    }
  }
  listenForCanvasChanges();
  window.addEventListener('focus', () => {
    if (
      window.EprjPhysShell &&
      typeof window.EprjPhysShell.isPanelCollapsed === 'function' &&
      window.EprjPhysShell.isPanelCollapsed()
    ) {
      // The shell owns focus transfer, including the first click after showIFrame.
      return;
    }
    if (!state.connected) EngineController.retryNow();
    if (hasEda()) scheduleCanvasCheck();
  });
  if (typeof EpOtaCatalogs !== 'undefined' && EpOtaCatalogs && typeof EpOtaCatalogs.startScheduler === 'function') {
    EpOtaCatalogs.startScheduler();
    window.addEventListener('pagehide', () => {
      if (typeof EpOtaCatalogs.stopScheduler === 'function') EpOtaCatalogs.stopScheduler();
    });
  }
  if (typeof PerformanceGuard !== 'undefined' && PerformanceGuard && typeof PerformanceGuard.syncStatusPill === 'function') {
    PerformanceGuard.syncStatusPill();
  }
  EngineController.init();
})();
