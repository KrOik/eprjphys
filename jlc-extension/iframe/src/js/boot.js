  // ===== Event Bindings & EDS Shell Boot =====
  $('btnParseWarningsToggle').addEventListener('click', () => {
    AppStore.patchUi({ parseWarningsExpanded: !state.parseWarningsExpanded }, { silent: true });
    renderParseWarningsBar();
  });
  $('btnParseWarningsDismiss').addEventListener('click', () => {
    AppStore.patchUi({ parseWarningsDismissedSig: collectParseWarnings().join('\n') }, { silent: true });
    renderParseWarningsBar();
  });
  $('fileInput').addEventListener('change', handleLocalFileChange);
  if ($('edsWsHost')) bindWorkspaceBoardDrop($('edsWsHost'));
  $('railSelect').addEventListener('change', () => selectPhysicsRail($('railSelect').value));
  $('railQuickBar').addEventListener('click', (ev) => {
    const target = /** @type {Element} */ (ev.target);
    const pill = /** @type {HTMLElement} */ (target.closest('[data-rail-net]'));
    if (pill) selectPhysicsRail(pill.dataset.railNet);
  });
  $('btnQuickScanRails').addEventListener('click', async (ev) => {
    if (state.txRunning || state.railScanRunning || !state.boardToken) return;
    const button = /** @type {HTMLButtonElement} */ (ev.currentTarget);
    button.disabled = true;
    try {
      await handleScanAllRails();
    } finally {
      button.disabled = false;
    }
  });
  // Capture the choice before renderLayerTabs replaces the clicked node.
  $('layerTabs').addEventListener('click', (ev) => {
    if (/** @type {Element} */ (ev.target).closest('button.tab')) {
      AppStore.patchAnalysis({ userPickedLayerNet: $('railSelect').value }, { silent: true });
    }
  }, true);
  $('inputVoltage').addEventListener('change', () => AppStore.refresh());
  $('inputCurrent').addEventListener('input', () => {
    $('inputCurrent').dataset.userEdited = 'true';
  });
  $('inputCurrent').addEventListener('change', () => AppStore.refresh());
  if ($('btnScanRails')) $('btnScanRails').addEventListener('click', handleScanAllRails);
  if ($('btnAnalyze')) $('btnAnalyze').addEventListener('click', () => handleAnalyze({ forceRefresh: false }));
  if ($('btnDcBaseline')) $('btnDcBaseline').addEventListener('click', () => toggleDcBaseline());
  if ($('btnDcBaselineClear')) $('btnDcBaselineClear').addEventListener('click', () => clearDcBaseline());
  if ($('btnDcBaselineRepin')) $('btnDcBaselineRepin').addEventListener('click', () => pinDcBaseline());
  $('btnClearHighlight').addEventListener('click', handleClearHighlightClick);
  $('btnCloseBanner').addEventListener('click', hideBanner);

  if ($('btnCanvasFit')) {
    $('btnCanvasFit').addEventListener('click', () => {
      if (typeof fitPcbCanvasView === 'function') fitPcbCanvasView();
    });
  }
  if ($('btnCanvasExportPng')) {
    $('btnCanvasExportPng').addEventListener('click', () => {
      if (typeof exportPhysicsHeatmapPng === 'function') exportPhysicsHeatmapPng();
    });
  }
  if ($('btnCanvasExportReport') && $('phyReportExportMenu') && typeof PhysicsExport !== 'undefined' && PhysicsExport?.bindReportExportMenu) {
    PhysicsExport.bindReportExportMenu({
      triggerBtn: $('btnCanvasExportReport'),
      menuEl: $('phyReportExportMenu'),
      onExportHtml: () => {
        if (typeof exportPhysicsHtmlReport === 'function') return exportPhysicsHtmlReport('html');
        return null;
      },
      onPrintPdf: () => {
        if (typeof exportPhysicsHtmlReport === 'function') return exportPhysicsHtmlReport('print');
        return null;
      },
    });
  }
  if ($('btnCanvasProbe')) {
    $('btnCanvasProbe').addEventListener('click', () => {
      const engine = typeof getPcbCanvasEngine === 'function' ? getPcbCanvasEngine() : null;
      if (!engine || typeof engine.toggleProbeMode !== 'function') return;
      engine.toggleProbeMode();
      if (typeof syncProbeUiState === 'function') syncProbeUiState(engine);
      if (!engine.isProbeMode() && typeof syncPhysicsProbeReadout === 'function') syncPhysicsProbeReadout();
      scheduleHeatmapRender();
    });
  }
  if ($('btnCanvasSearch')) {
    $('btnCanvasSearch').addEventListener('click', () => {
      const ctrl = typeof getPhysicsSearchController === 'function' ? getPhysicsSearchController() : null;
      if (ctrl) ctrl.toggle();
    });
  }
  if ($('btnDropProbeCopy')) {
    $('btnDropProbeCopy').addEventListener('click', async () => {
      const btn = $('btnDropProbeCopy');
      const box = $('dropProbeReadout');
      const text = box && box.dataset ? (box.dataset.copyText || '') : '';
      if (!text) return;
      const ok = typeof copyTextToClipboard === 'function'
        ? await copyTextToClipboard(text, { skipWatermark: true })
        : false;
      if (btn && ok) {
        const orig = btn.textContent;
        btn.textContent = '已复制';
        setTimeout(() => { if (btn.textContent === '已复制') btn.textContent = orig; }, 1400);
      }
    });
  }
  if ($('btnDropProbeClear')) {
    $('btnDropProbeClear').addEventListener('click', () => {
      const engine = typeof getPcbCanvasEngine === 'function' ? getPcbCanvasEngine() : null;
      if (engine && typeof engine.clearProbe === 'function') engine.clearProbe();
      if (typeof syncPhysicsProbeReadout === 'function') syncPhysicsProbeReadout();
      if ($('hoverReadout')) {
        $('hoverReadout').textContent = '悬停查看坐标与数值；单击选中，双击在嘉立创 EDA 中定位并高亮';
      }
      scheduleHeatmapRender();
    });
  }
  $('chkRefinementOverlay').addEventListener('change', scheduleHeatmapRender);
  $('chkFieldContours').addEventListener('change', scheduleHeatmapRender);
  if ($('chkCurrentVectors')) {
    $('chkCurrentVectors').addEventListener('change', scheduleHeatmapRender);
  }
  if ($('chkShowHeatmapOverlay')) {
    $('chkShowHeatmapOverlay').addEventListener('change', (ev) => {
      setPcbOverlayVisible(/** @type {HTMLInputElement} */ (ev.target).checked);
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
      const enabled = Boolean(/** @type {HTMLInputElement} */ (ev.target).checked);
      if (state.highlightFilters) {
        AppStore.patchUi({ highlightFilters: Object.assign({}, state.highlightFilters, { [cat]: enabled }) }, { silent: true });
      }
      if (typeof setPcbHighlightCategory === 'function') setPcbHighlightCategory(cat, enabled);
    });
  });

  $('btnAdvToggle').addEventListener('click', () => {
    AppStore.patchUi({ advOpen: !state.advOpen }, { silent: true });
    $('advBar').classList.toggle('show', state.advOpen);
    if (state.advOpen && typeof EDS !== 'undefined' && EDS?.SpotlightGuide?.isActive?.()) {
      EDS.SpotlightGuide.dismiss(false);
    }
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
    if (state.intentOpen) {
      closeIntentDrawer({ restoreFocus: false });
    } else {
      openIntentDrawer({ returnFocus: $('btnIntentToggle') });
    }
  });
  if (typeof syncAmbientTempOverrideUi === 'function') syncAmbientTempOverrideUi();
  if ($('phyAdvAmbientTempC')) {
    $('phyAdvAmbientTempC').addEventListener('input', () => {
      if (typeof syncAmbientTempOverrideUi === 'function') syncAmbientTempOverrideUi();
    });
    $('phyAdvAmbientTempC').addEventListener('change', () => {
      if (typeof syncAmbientTempOverrideUi === 'function') syncAmbientTempOverrideUi();
    });
  }
  if ($('btnPhyAdvAmbientReset')) {
    $('btnPhyAdvAmbientReset').addEventListener('click', () => {
      const inp = /** @type {HTMLInputElement | null} */ ($('phyAdvAmbientTempC'));
      if (inp) {
        inp.value = '';
        inp.dispatchEvent(new Event('change', { bubbles: true }));
        inp.focus();
      }
      if (typeof syncAmbientTempOverrideUi === 'function') syncAmbientTempOverrideUi();
    });
  }
  $('btnLoadIntent').addEventListener('click', async () => {
    await loadIntentFromBridge({ silent: false });
    renderRailQuickBar();
  });
  $('roleEditorBody').addEventListener('click', (ev) => {
    if (/** @type {Element} */ (ev.target).closest('.role-btn')) renderRailQuickBar();
  });
  $('btnSaveIntent').addEventListener('click', saveIntentToBridge);
  $('btnResetIntent').addEventListener('click', async () => {
    if (!await loadIntentFromBridge({ silent: true, reset: true })) return;
    renderRailQuickBar();
    showBanner('已恢复自动识别的供电、负载及估算功耗。', 'info');
  });
  $('btnAddDeviceRow').addEventListener('click', (ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    state.devicePowers.push({ refdes: '', dissipation_w: '1.0', theta_ja_c_per_w: null, note: '' });
    AppStore.patchIntent({ intentDirty: true });
    updateIntentToggleLabel();
    renderDevicePowerEditor();
    const sec = $('secDevicePower');
    if (sec) sec.open = true;
  });
  $('chkShowPatchOverlay').addEventListener('change', (ev) => {
    const showPatchOverlay = Boolean(/** @type {HTMLInputElement} */ (ev.target).checked);
    const patch = { showPatchOverlay };
    if (!showPatchOverlay) {
      patch.hoveredPatchId = null;
      hideCanvasTooltip();
    }
    AppStore.patchUi(patch, { silent: true });
    scheduleHeatmapRender();
  });
  if (typeof bindDesignRulesModal === 'function') {
    bindDesignRulesModal();
  }
  if (typeof PhysicsReadiness !== 'undefined' && PhysicsReadiness && typeof PhysicsReadiness.bind === 'function') {
    PhysicsReadiness.bind();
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
  if (typeof MechanicalExportWorkbench !== 'undefined' && MechanicalExportWorkbench && typeof MechanicalExportWorkbench.bind === 'function') {
    MechanicalExportWorkbench.bind();
  }
  if ($('chkHidePassed')) {
    $('chkHidePassed').checked = Boolean(state.hidePassed);
    $('chkHidePassed').addEventListener('change', (ev) => {
      AppStore.patchUi({ hidePassed: Boolean(/** @type {HTMLInputElement} */ (ev.target).checked) }, { silent: true });
      renderRightPane();
      scheduleHeatmapRender();
    });
  }
  if ($('chkHideWaived')) {
    $('chkHideWaived').checked = Boolean(state.hideWaived);
    $('chkHideWaived').addEventListener('change', (ev) => {
      AppStore.patchUi({ hideWaived: Boolean(/** @type {HTMLInputElement} */ (ev.target).checked) }, { silent: true });
      renderRightPane();
    });
  }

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
      AppStore.patchUi({ activeRightTab: btn.getAttribute('data-rtab') }, { silent: true });
      PhysicsPanel.changeTab();
      $('rightTabs').querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t === btn));
      renderRightPane();
    });
  });

  const canvas = $('heatmapCanvas');
  const disposeDropLegend = bindCanvasLegend($('dropFoot'), $('dropScaleSide'));
  const disposeThermalLegend = bindCanvasLegend($('thFoot'), $('thScaleSide'));
  const coordMm = document.createElement('span');
  const coordMil = document.createElement('span');
  const fieldValue = document.createElement('span');
  const flowAngle = document.createElement('span');
  function handlePhysicsCanvasAction(action) {
    if (action === 'toggle_probe') {
      const engine = typeof getPcbCanvasEngine === 'function' ? getPcbCanvasEngine() : null;
      if (typeof syncProbeUiState === 'function') syncProbeUiState(engine);
      if (typeof syncPhysicsProbeReadout === 'function') syncPhysicsProbeReadout();
      scheduleHeatmapRender();
      return;
    }
    if (action === 'open_search') {
      if (typeof openPhysicsCanvasSearch === 'function') openPhysicsCanvasSearch();
      return;
    }
    if (action === 'clear_selection') {
      if (typeof clearPhysicsSearchHighlight === 'function') clearPhysicsSearchHighlight();
      const engine = typeof getPcbCanvasEngine === 'function' ? getPcbCanvasEngine() : null;
      if (engine && typeof engine.hasProbe === 'function' && engine.hasProbe()) {
        engine.clearProbe();
        if (typeof syncPhysicsProbeReadout === 'function') syncPhysicsProbeReadout();
        if ($('hoverReadout')) {
          $('hoverReadout').textContent = '悬停查看坐标与数值；单击选中，双击在嘉立创 EDA 中定位并高亮';
        }
      } else if (engine && typeof engine.isProbeMode === 'function' && engine.isProbeMode()) {
        engine.setInteractionMode('select');
        if (typeof syncProbeUiState === 'function') syncProbeUiState(engine);
      }
      AppStore.patchUi({ activeTarget: null }, { silent: true });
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
        /** @type {HTMLButtonElement} */ (tabs[nextIdx]).click();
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
        /** @type {HTMLTableRowElement} */ (rows[nextIdx]).click();
        rows[nextIdx].scrollIntoView({ block: 'nearest', behavior: 'smooth' });
      }
    }
  }
  const disposePhysicsViewport = bindPcbViewport(canvas, scheduleHeatmapRender, null, handlePhysicsCanvasAction);
  let hoverMoveFrame = 0;
  let pendingHoverMove = null;
  let cachedHeatmapRect = null;
  let lastHoverReadoutText = '';

  function cancelPendingHoverMove() {
    if (hoverMoveFrame) {
      cancelAnimationFrame(hoverMoveFrame);
      hoverMoveFrame = 0;
    }
    pendingHoverMove = null;
  }

  function invalidateHeatmapRect() {
    cachedHeatmapRect = null;
    if (typeof invalidateCanvasTooltipLayout === 'function') {
      invalidateCanvasTooltipLayout();
    }
  }

  function getCachedHeatmapRect() {
    return cachedHeatmapRect || (cachedHeatmapRect = canvas.getBoundingClientRect());
  }

  function setHoverReadoutText(text) {
    const readout = $('hoverReadout');
    if (!readout) return;
    if (lastHoverReadoutText === text && readout.firstChild !== coordMm && readout.textContent === text) return;
    readout.textContent = text;
    lastHoverReadoutText = text;
  }

  canvas.addEventListener('mouseenter', invalidateHeatmapRect);
  if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('resize', invalidateHeatmapRect, { passive: true });
    window.addEventListener('scroll', invalidateHeatmapRect, { passive: true, capture: true });
  }
  window.addEventListener('pagehide', () => {
    cancelPendingHoverMove();
    if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
      window.removeEventListener('resize', invalidateHeatmapRect);
      window.removeEventListener('scroll', invalidateHeatmapRect, true);
    }
    disposeDropLegend();
    disposeThermalLegend();
    disposePhysicsViewport();
  });
  bindHeatmapTelemetryOnce(canvas);
  Bus.on('pcb-scene-ready', focusRailPrimaryLayer);

  function processHeatmapMouseMove(ev) {
    const engine = typeof getPcbCanvasEngine === 'function' ? getPcbCanvasEngine() : null;
    if (engine && typeof engine.isProbeMode === 'function' && engine.isProbeMode()) {
      if (ev.buttons) return;
      if (state.hoveredPatchId != null) {
        AppStore.patchUi({ hoveredPatchId: null }, { silent: true });
      }
      hideCanvasTooltip();
      if (canvas.style.cursor !== 'crosshair') canvas.style.cursor = 'crosshair';
      if (!state.plotRect) return;
      const rect = getCachedHeatmapRect();
      const px = ev.clientX - rect.left;
      const py = ev.clientY - rect.top;
      const resolved = engine.resolveProbePoint(px, py);
      engine.setProbeCursor(resolved.xMm, resolved.yMm, resolved);
      const sampled = engine.sampleOverlayAtWorld(resolved.xMm, resolved.yMm, resolved);
      updateLegendPointer(sampled.value);
      if (engine.hasProbe()) {
        lastHoverReadoutText = '';
        syncPhysicsProbeReadout();
      } else {
        const valStr = sampled.value !== null && Number.isFinite(sampled.value)
          ? EDS.reading(sampled.value, 2) + ' ' + (sampled.unit || '')
          : 'N/A (无铜区)';
        const readout = $('hoverReadout');
        if (readout) {
          lastHoverReadoutText = '';
          coordMm.textContent = '(' + resolved.xMm.toFixed(2) + ', ' + resolved.yMm.toFixed(2) + ') mm' +
            (resolved.snapLabel ? (' [' + resolved.snapLabel + ']') : '');
          coordMil.textContent = '(' + (resolved.xMm * MIL_PER_MM).toFixed(1) + ', ' + (resolved.yMm * MIL_PER_MM).toFixed(1) + ') mil';
          fieldValue.textContent = '探针 A 预览: ' + valStr + ' · 单击固定 A 点';
          if (readout.firstChild !== coordMm) readout.replaceChildren(coordMm, coordMil, fieldValue);
        }
      }
      scheduleHeatmapRender();
      return;
    }
    const pt = canvasEventToCoords(ev, { rect: getCachedHeatmapRect() });
    updateLegendPointer(pt?.val);
    if (!pt) {
      if (state.hoveredPatchId != null) {
        AppStore.patchUi({ hoveredPatchId: null }, { silent: true });
        scheduleHeatmapRender();
      }
      hideCanvasTooltip();
      if (canvas.style.cursor !== 'crosshair') canvas.style.cursor = 'crosshair';
      setHoverReadoutText('滚轮缩放 · 中键/右键拖动平移 · 左键单击预览，双击在嘉立创 EDA 中定位');
      return;
    }
    const hit = hitTestCanvasPatch(pt.px, pt.py);
    if (hit) {
      if (canvas.style.cursor !== 'pointer') canvas.style.cursor = 'pointer';
      const hoverKey = hit.hoverKey || (hit.patch && hit.patch.patch_id) || null;
      if (state.hoveredPatchId !== hoverKey) {
        AppStore.patchUi({ hoveredPatchId: hoverKey }, { silent: true });
        scheduleHeatmapRender();
      }
      showCanvasPatchTooltip(hit, pt.px, pt.py);
      if (hit.kind === 'split' && hit.item) {
        const sp = hit.item;
        setHoverReadoutText(
          '地平面跨分割 ' + (sp.net || '') + ' @ (' + hit.xMm.toFixed(2) + ', ' + hit.yMm.toFixed(2) + ') mm | 单击选中，双击在 EDA 定位'
        );
      } else if (hit.kind === 'hotspot' && hit.item) {
        const hs = hit.item;
        setHoverReadoutText(
          '热点 #' + (hs.rank || (hit.idx + 1)) + ' (' + fmtNum(hs.drop_mv, 1) + ' mV) @ (' + hit.xMm.toFixed(2) + ', ' + hit.yMm.toFixed(2) + ') mm | 单击选中，双击在 EDA 定位'
        );
      } else if (hit.patch) {
        const kindLabel = hit.patch.kind_label || translatePatchKind(hit.patch.kind);
        setHoverReadoutText(
          '候选修改 P' + (hit.idx + 1) + ' (' + kindLabel + ') | ' + (hit.patch.net || '') +
          ' @ (' + hit.xMm.toFixed(2) + ', ' + hit.yMm.toFixed(2) + ') mm | 单击聚焦列表，双击在 EDA 定位'
        );
      }
      return;
    }
    if (state.hoveredPatchId != null) {
      AppStore.patchUi({ hoveredPatchId: null }, { silent: true });
      scheduleHeatmapRender();
    }
    hideCanvasTooltip();
    if (canvas.style.cursor !== 'crosshair') canvas.style.cursor = 'crosshair';
    const valStr = pt.val !== null && pt.val !== undefined && Number.isFinite(pt.val)
      ? EDS.reading(pt.val, 2) + ' ' + pt.unit
      : '无铜区';
    const readout = $('hoverReadout');
    if (readout) {
      lastHoverReadoutText = '';
      coordMm.textContent = '(' + pt.xMm.toFixed(2) + ', ' + pt.yMm.toFixed(2) + ') mm';
      coordMil.textContent = '(' + pt.xMil.toFixed(1) + ', ' + pt.yMil.toFixed(1) + ') mil';
      fieldValue.textContent = '当前值: ' + valStr;
      const hasAngle = pt.flowAngleDeg !== null && pt.flowAngleDeg !== undefined && Number.isFinite(pt.flowAngleDeg);
      if (hasAngle) {
        flowAngle.textContent = '流向: ' + Math.round(pt.flowAngleDeg) + '°';
        if (readout.firstChild !== coordMm || readout.lastChild !== flowAngle) {
          readout.replaceChildren(coordMm, coordMil, fieldValue, flowAngle);
        }
      } else if (readout.firstChild !== coordMm || readout.lastChild !== fieldValue) {
        readout.replaceChildren(coordMm, coordMil, fieldValue);
      }
    }
  }

  canvas.addEventListener('mousemove', (ev) => {
    if (ev.buttons) {
      cancelPendingHoverMove();
      hideCanvasTooltip();
      return;
    }
    pendingHoverMove = { clientX: ev.clientX, clientY: ev.clientY, buttons: ev.buttons };
    if (!hoverMoveFrame) {
      hoverMoveFrame = requestAnimationFrame(() => {
        hoverMoveFrame = 0;
        const next = pendingHoverMove;
        pendingHoverMove = null;
        if (next) processHeatmapMouseMove(next);
      });
    }
  });

  canvas.addEventListener('mouseleave', () => {
    cancelPendingHoverMove();
    lastHoverReadoutText = '';
    updateLegendPointer(null);
    const engine = typeof getPcbCanvasEngine === 'function' ? getPcbCanvasEngine() : null;
    const clearedCursor = Boolean(engine && typeof engine.setProbeCursor === 'function' && engine.setProbeCursor(null));
    if (clearedCursor) {
      syncPhysicsProbeReadout();
      scheduleHeatmapRender();
    }
    if (state.hoveredPatchId != null) {
      AppStore.patchUi({ hoveredPatchId: null }, { silent: true });
      scheduleHeatmapRender();
    }
    hideCanvasTooltip();
  });

  // Single click = inspect inside the panel only (never touches the host canvas).
  // Double click = update internal focus and jump the host PCB to the clicked spot.
  function heatmapHitAt(ev) {
    const pt = canvasEventToCoords(ev);
    if (!pt) return null;
    const hit = hitTestCanvasPatch(pt.px, pt.py);
    return { pt, hit };
  }

  function canvasHitToEntity(hit) {
    if (!hit || typeof InspectableItems === 'undefined' || !InspectableItems) return null;
    if (hit.kind === 'split' && hit.item) {
      return InspectableItems.from('split', hit.item, {
        index: hit.idx,
        targetId: hit.hoverKey || ('sp_' + hit.idx + '_' + (hit.item.net || '')),
        xMm: hit.xMm,
        yMm: hit.yMm,
      });
    }
    if (hit.kind === 'hotspot' && hit.item) {
      const netName = (state.analysis && state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
      return InspectableItems.from('hotspot', hit.item, {
        index: hit.idx,
        net: hit.item.net || netName,
        targetId: hit.hoverKey || ('hs_' + (hit.item.rank || (hit.idx + 1)) + '_' + (hit.item.layer || '')),
        xMm: hit.xMm,
        yMm: hit.yMm,
      });
    }
    if (hit.patch) {
      return InspectableItems.from('patch', hit.patch, {
        index: hit.idx,
        targetId: 'patch_' + (hit.patch.patch_id || hit.idx),
        xMm: hit.xMm,
        yMm: hit.yMm,
      });
    }
    return null;
  }

  canvas.addEventListener('click', (ev) => {
    const engine = typeof getPcbCanvasEngine === 'function' ? getPcbCanvasEngine() : null;
    if (engine && engine._recentDragUntil && Date.now() < engine._recentDragUntil) return;
    if (engine && typeof engine.isProbeMode === 'function' && engine.isProbeMode()) {
      if (!state.plotRect) return;
      const rect = canvas.getBoundingClientRect();
      const px = ev.clientX - rect.left;
      const py = ev.clientY - rect.top;
      const resolved = engine.resolveProbePoint(px, py);
      engine.setProbePoint(resolved.xMm, resolved.yMm, resolved);
      syncPhysicsProbeReadout();
      scheduleHeatmapRender();
      return;
    }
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
      const hitEntity = canvasHitToEntity(hit);
      if (hitEntity && typeof InspectableController !== 'undefined' && InspectableController) {
        InspectableController.preview(hitEntity, {
          switchTab: true,
          scrollRowIntoView: true,
          preserveCamera: true,
        });
        return;
      }
    }
    $('hoverReadout').textContent =
      '已选 (' + pt.xMm.toFixed(2) + ', ' + pt.yMm.toFixed(2) + ') mm · 双击在 PCB 中定位';
  });

  canvas.addEventListener('dblclick', (ev) => {
    const engine = typeof getPcbCanvasEngine === 'function' ? getPcbCanvasEngine() : null;
    if (engine && typeof engine.isProbeMode === 'function' && engine.isProbeMode()) return;
    const ctrl = typeof getCanvasControls === 'function' ? getCanvasControls() : { leftDblClick: 'locate_eda' };
    if (ctrl.leftDblClick !== 'locate_eda') return;
    const r = heatmapHitAt(ev);
    if (!r) return;
    const { pt, hit } = r;
    if (hit) {
      const hitEntity = canvasHitToEntity(hit);
      if (hitEntity && typeof InspectableController !== 'undefined' && InspectableController) {
        InspectableController.locateInEda(hitEntity, {
          switchTab: true,
          scrollRowIntoView: true,
          preserveCamera: true,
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
      AppStore.patchVcs({ ttlTimerId: null }, { silent: true });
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
    mechanicalExportWorkbench: typeof MechanicalExportWorkbench !== 'undefined' ? MechanicalExportWorkbench : null,
    aboutWorkbench: typeof MechanicalExportWorkbench !== 'undefined' ? MechanicalExportWorkbench : null,
    normalizeError,
    truncateErrorText,
    setTheme: (t) => applyTheme(t, false),
  };
  window.EprjPhysShell = Object.assign(window.EprjPhysShell || {}, {
    topologyWorkbench: TopologyWorkbench,
    gndWorkbench: typeof GndWorkbench !== 'undefined' ? GndWorkbench : null,
    silkscreenWorkbench: typeof SilkscreenWorkbench !== 'undefined' ? SilkscreenWorkbench : null,
    filterWorkbench: typeof FilterWorkbench !== 'undefined' ? FilterWorkbench : null,
    mechanicalExportWorkbench: typeof MechanicalExportWorkbench !== 'undefined' ? MechanicalExportWorkbench : null,
    aboutWorkbench: typeof MechanicalExportWorkbench !== 'undefined' ? MechanicalExportWorkbench : null,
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

  // Initial theme, persisted bridge URL, build badge, OTA status, shell mount + silent health check
  initTheme();
  initBridgeUrl();
  initVcsStateFromStorage();
  bindShellChrome();
  PhysicsPanel.init();
  ThermalStudy.init();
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

  function applyDefaultOwnerFromHealth() {
    AppStore.patchUi({ defaultOwner: 'human:engineer' }, { silent: true });
    if (!state.ownerCustomized && !String(state.vcs.owner || '').trim()) {
      AppStore.patchVcs({ owner: 'human:engineer' }, { silent: true });
    }
  }

  function onEngineReady(data) {
    if (typeof WorkbenchBridge !== 'undefined') WorkbenchBridge.start();
    if (data && typeof data === 'object') {
      const engineVersion = typeof data.version === 'string' ? data.version.trim() : '';
      const engineDisplayVersion = typeof formatRunningEngineVersion === 'function'
        ? formatRunningEngineVersion(data)
        : engineVersion;
      AppStore.patchEngine({
        engineVersion,
        engineDisplayVersion,
        engineInstallKind: typeof data.install_kind === 'string' ? data.install_kind.trim() : '',
        engineBuildStamp: typeof data.build_stamp === 'string' ? data.build_stamp.trim() : '',
        engineBuildTrust: data.build_trust && typeof data.build_trust === 'object'
          ? data.build_trust
          : null,
      }, { silent: true });
      renderBuildTrustUi();
      ThermalStudy.sync();
    }
    applyDefaultOwnerFromHealth();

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
      const restoreCtx = {};
      restoreCachedSession(restoreCtx).then((restored) => {
        if (restored) return;
        if (hasEda()) {
          autoLoadOpenPcbIfReady({
            auto: true,
            silent: true,
            guideIfEmpty: !state.boardToken,
            autoAnalyze: Boolean(state.autoAnalyzeOnLoad),
            preExported: restoreCtx.preExported || undefined,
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
        // Only retry a failed local sync. Normal focus events must not reopen
        // the host export UI for an already loaded document.
        const retrySync = Boolean(state.lastBoardSyncError && $('banner')?.dataset?.recovery === 'board-sync');
        autoLoadOpenPcbIfReady({
          onlyOnChange: Boolean(state.boardToken) && !retrySync,
          keepAnalysis: retrySync,
          auto: true,
          silent: true,
          guideIfEmpty: !state.boardToken,
          autoAnalyze: !retrySync && Boolean(state.autoAnalyzeOnLoad),
        });
      } else if (!warnedRemoteAutoUploadOrigins.has(activeOrigin)) {
        warnedRemoteAutoUploadOrigins.add(activeOrigin);
        showBanner(
          '当前已连接外部求解器（' + activeOrigin +
            '），已暂停自动上传 PCB，请确认后手动点击「读取当前 PCB」。',
          'info',
          { title: '远程求解器模式' }
        );
      }
    } else if (state.vcs && state.vcs.repoRoot) {
      vcsRefreshAll({ silent: true });
    }
  }
  listenForCanvasChanges();
  window.addEventListener('focus', () => {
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
