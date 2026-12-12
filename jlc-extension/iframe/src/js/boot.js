  // ===== Event Bindings & EDS Shell Boot =====
  $('btnParseWarningsToggle').addEventListener('click', () => {
    state.parseWarningsExpanded = !state.parseWarningsExpanded;
    renderParseWarningsBar();
  });
  $('btnParseWarningsDismiss').addEventListener('click', () => {
    state.parseWarningsDismissedSig = collectParseWarnings().join('\n');
    renderParseWarningsBar();
  });
  $('btnCheck').addEventListener('click', handleCheckBridge);
  $('fileInput').addEventListener('change', handleLocalFileChange);
  $('railSelect').addEventListener('change', syncRailInputs);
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
  if ($('chkShowHeatmapOverlay')) {
    $('chkShowHeatmapOverlay').addEventListener('change', (ev) => {
      state.showHeatmapOverlay = Boolean(ev.target.checked);
      if (typeof setPcbOverlayVisible === 'function') setPcbOverlayVisible(state.showHeatmapOverlay);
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
    scheduleHeatmapRender();
  });
  $('btnLoadIntent').addEventListener('click', () => loadIntentFromBridge({ silent: false }));
  $('btnSaveIntent').addEventListener('click', saveIntentToBridge);
  $('btnResetIntent').addEventListener('click', () => {
    state.railRolesByNet = seedRailRolesFromRails(state.rails);
    state.devicePowers = [];
    state.intentDirty = false;
    state.intentSource = 'draft';
    if ($('intentPathInput')) $('intentPathInput').value = '';
    renderIntentDrawer();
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
  if ($('chkHidePassed')) {
    $('chkHidePassed').checked = Boolean(state.hidePassed);
    $('chkHidePassed').addEventListener('change', (ev) => {
      state.hidePassed = Boolean(ev.target.checked);
      renderRightPane();
      scheduleHeatmapRender();
    });
  }

  $('bridgeUrl').addEventListener('change', () => {
    try {
      getValidatedBridgeBase();
    } catch (err) {
      showErrorBanner(err, '引擎地址校验失败');
    }
  });

  if ($('btnThemeToggle')) $('btnThemeToggle').addEventListener('click', () => {
    const cur = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    applyTheme(cur === 'dark' ? 'light' : 'dark', 'manual');
  });

  $('modeTabs').querySelectorAll('.tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.activeMode = btn.getAttribute('data-mode');
      syncModeTabs();
      renderHeatmap();
    });
  });

  $('rightTabs').querySelectorAll('.tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.activeRightTab = btn.getAttribute('data-rtab');
      $('rightTabs').querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t === btn));
      renderRightPane();
    });
  });

  const canvas = $('heatmapCanvas');
  canvas.addEventListener('mousemove', (ev) => {
    const pt = canvasEventToCoords(ev);
    if (!pt) {
      if (state.hoveredPatchId != null) {
        state.hoveredPatchId = null;
        scheduleHeatmapRender();
      }
      hideCanvasTooltip();
      canvas.style.cursor = 'crosshair';
      $('hoverReadout').textContent = '悬停查看坐标与数值；单击选中，双击在嘉立创 EDA 中定位并高亮';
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
      ? pt.val.toFixed(2) + ' ' + pt.unit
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
    const r = heatmapHitAt(ev);
    if (!r) return;
    const { pt, hit } = r;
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

  if (typeof ResizeObserver !== 'undefined') {
    const ro = new ResizeObserver(scheduleHeatmapRender);
    ro.observe(canvas.parentElement);
  }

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
    gndWorkbench: typeof GndWorkbench !== 'undefined' ? GndWorkbench : null,
    setTheme: (t) => applyTheme(t, false),
  };

  // Initial theme, persisted bridge URL, build badge, OTA status, shell mount + silent health check
  initTheme();
  initBridgeUrl();
  initVcsStateFromStorage();
  bindShellChrome();
  updateAdvButtonLabel();
  updateIntentToggleLabel();
  renderIntentDrawer();
  renderKpis();
  const stampEl = $('buildStampBadge');
  if (stampEl) {
    stampEl.textContent = '[' + BUILD_STAMP + ']';
  }

  let initialWs = 'physics';
  try {
    const qsWs = new URLSearchParams(window.location.search || '').get('ws');
    if (qsWs && WS_ORDER.includes(qsWs)) initialWs = qsWs;
  } catch (_e) { /* ignore */ }
  Router.navigate(initialWs);
  renderHeatmap();
  renderRightPane();
  renderContextBar(AppStore.get());

  function applyDefaultOwnerFromHealth(healthData) {
    const suggested = healthData && typeof healthData.default_owner === 'string'
      ? healthData.default_owner.trim()
      : '';
    if (!suggested) return;
    state.defaultOwner = suggested;
    if (!state.ownerCustomized && (!state.vcs.owner || state.vcs.owner === 'human:engineer')) {
      state.vcs.owner = suggested;
    }
  }

  let engineProbe = null;
  function probeEngineAndAutoLoad(opts) {
    if (engineProbe) return engineProbe;
    const o = opts || {};
    engineProbe = bridgeRequest('/health', 'GET', null, { timeoutMs: o.timeoutMs || 2000 })
      .then((data) => {
        const buildSuffix = data.build_stamp ? ' · ' + data.build_stamp : '';
        applyDefaultOwnerFromHealth(data);
        setConnStatus(true, '已连接 v' + (data.version || '0.1.0') + buildSuffix, data);
        if (data && typeof data.ota_revision === 'string' && data.ota_revision.trim()) {
          const nextOtaRev = data.ota_revision.trim();
          if (nextOtaRev !== state.lastHealthOtaRevision) {
            state.lastHealthOtaRevision = nextOtaRev;
            otaController.check().catch(() => {});
          }
        }
        bridgeRequest('/api/v1/metrics/catalog', 'GET', null, { timeoutMs: 6000 })
          .then((cat) => AppStore.setMetricCatalog(cat))
          .catch(() => { /* keep built-in fallback catalog */ });
        if (hasEda()) {
          // Auto-read and auto-check on open/switch is enabled by default (configurable in settings).
          autoLoadOpenPcbIfReady({
            auto: true,
            silent: Boolean(o.silent),
            autoAnalyze: Boolean(state.autoAnalyzeOnLoad),
          });
        } else if (state.vcs && state.vcs.repoRoot) {
          vcsRefreshAll({ silent: true });
        }
        return data;
      })
      .catch(() => {
        if (state.connected || !o.silent) setConnStatus(false, '未连接');
        return null;
      })
      .finally(() => { engineProbe = null; });
    return engineProbe;
  }

  window.addEventListener('focus', () => {
    const now = Date.now();
    if (now - (state.lastFocusCheckMs || 0) < 3000) return;
    state.lastFocusCheckMs = now;
    if (!state.connected) {
      probeEngineAndAutoLoad({ silent: true });
    } else if (hasEda()) {
      autoLoadOpenPcbIfReady({
        auto: true,
        onlyOnChange: Boolean(state.boardToken),
        silent: false,
        autoAnalyze: Boolean(state.autoAnalyzeOnLoad),
      });
    }
  });

  probeEngineAndAutoLoad({ silent: false, timeoutMs: 10000 });
  setInterval(() => {
    if (!state.connected) probeEngineAndAutoLoad({ silent: true });
  }, 2000);
})();
