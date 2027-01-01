  // ===== EDS Shell Chrome: ContextBar, Inspector Collapse/Auto-Collapse, Connect Project Drawer =====
  const INSPECTOR_COLLAPSE_BREAKPOINT = 960;
  let uiScalePct = 100;
  let inspectorUserCollapsed = null; // null = auto by width; true/false = explicit user choice

  function getUiScale() {
    const scale = uiScalePct / 100;
    return Number.isFinite(scale) && scale > 0 ? scale : 1;
  }

  function isInspectorNarrowViewport() {
    return (window.innerWidth / getUiScale()) < INSPECTOR_COLLAPSE_BREAKPOINT;
  }
  let panelFoldedState = false;
  let wasPanelCollapsed = false;

  let observedHiddenFrame = false;
  let foldInFlight = null;
  let revealGeneration = 0;

  function isPanelVisuallyCollapsed() {
    if (typeof localPanelFrame !== 'function') return false;
    const frame = localPanelFrame();
    if (!frame) return false;
    if (
      typeof window !== 'undefined' &&
      ((Number.isFinite(window.innerHeight) && window.innerHeight < PANEL_COLLAPSE_MIN_PX) ||
        (Number.isFinite(window.innerWidth) && window.innerWidth < PANEL_COLLAPSE_MIN_PX))
    ) {
      return true;
    }
    try {
      const { parent: host } = window;
      return isElementVisuallyCollapsed(host, frame);
    } catch (_) {
      return false;
    }
  }

  function isPanelCollapsed() {
    return panelFoldedState || isPanelVisuallyCollapsed();
  }

  function markPanelExpanded() {
    revealGeneration++;
    observedHiddenFrame = false;
    panelFoldedState = false;
    wasPanelCollapsed = false;
    try {
      localStorage.removeItem('eprjphys_panel_folded');
    } catch (_eStorage) {
      // Ignore storage errors
    }
  }

  function dispatchEscapeToHost(hostWin, hostDoc, targetEl) {
    if (typeof EXT_IS_STORE_BUILD !== 'undefined' && EXT_IS_STORE_BUILD) return false;
    let dispatched = false;
    /* @@BEGIN_DEV_HOST_DOM */
    const dispatchTarget = targetEl || (hostDoc && (hostDoc.activeElement || hostDoc.body)) || hostWin;
    if (dispatchTarget && typeof dispatchTarget.dispatchEvent === 'function') {
      const KeyEvt = (hostWin && hostWin.KeyboardEvent) || KeyboardEvent;
      const init = {
        key: 'Escape',
        code: 'Escape',
        keyCode: 27,
        which: 27,
        bubbles: true,
        cancelable: true,
        composed: true,
      };
      for (const type of ['keydown', 'keyup']) {
        const synthetic = new KeyEvt(type, init);
        try { synthetic.__eprjphysForwarded = true; } catch (_) {}
        try {
          Object.defineProperty(synthetic, 'keyCode', { value: 27 });
          Object.defineProperty(synthetic, 'which', { value: 27 });
        } catch (_eDef) {
          // Ignore non-configurable keyCode/which
        }
        dispatchTarget.dispatchEvent(synthetic);
      }
      dispatched = true;
    }
    /* @@END_DEV_HOST_DOM */
    return dispatched;
  }

  function releaseFocusToHostCanvas(opts) {
    if (typeof EXT_IS_STORE_BUILD !== 'undefined' && EXT_IS_STORE_BUILD) {
      try {
        if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
      } catch (_) {}
      return false;
    }
    let released = false;
    /* @@BEGIN_DEV_HOST_DOM */
    const frame = typeof localPanelFrame === 'function' && localPanelFrame();
    const { parent: parentWin } = window;
    if (frame && parentWin && parentWin !== window) {
      try {
        const root = frame?.closest?.('[id$="eprjphys_main_panel_dialog_box"], [role="dialog"], .dialog, .modal, .window, .iframe-window, .eda-dialog') ||
          frame?.parentElement;
        released = returnPanelFocus(parentWin, frame, root, document, opts?.forwardEscape ? dispatchEscapeToHost : null);
      } catch (_) {
        // A cross-origin frame can only give up its own focus.
        if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
        try { parentWin.focus(); } catch (_) {}
        released = false;
      }
    }
    /* @@END_DEV_HOST_DOM */
    return released;
  }

  function syncPanelCollapsedFocusState(event) {
    // Backgrounding EDA is unrelated to minimizing the panel.
    if (document.hidden) return;
    const hidden = isPanelVisuallyCollapsed();
    if (hidden) {
      observedHiddenFrame = true;
      if (!wasPanelCollapsed || event?.type === 'focus') releaseFocusToHostCanvas();
      wasPanelCollapsed = true;
      return;
    }
    // In worker mode showIFrame cannot call markPanelExpanded directly. A real
    // focus/click or a hidden -> visible transition confirms the panel is back.
    if (panelFoldedState && (observedHiddenFrame || event?.type === 'focus' || event?.type === 'pointerdown')) {
      markPanelExpanded();
    }
    observedHiddenFrame = false;
    if (!panelFoldedState) wasPanelCollapsed = false;
  }


  function sanitizeShellStorage() {
    try {
      if (typeof localStorage === 'undefined' || !localStorage) return;
      const rawScale = localStorage.getItem('eprjphys.uiScale');
      if (rawScale !== null) {
        const n = Number(rawScale);
        if (!Number.isFinite(n) || n < 75 || n > 130) {
          localStorage.removeItem('eprjphys.uiScale');
        }
      }
      const rawOrder = localStorage.getItem('eprjphys.railOrder');
      if (rawOrder !== null) {
        let validOrder = false;
        try {
          const arr = JSON.parse(rawOrder);
          validOrder = Array.isArray(arr) && arr.every((k) => typeof k === 'string');
        } catch (_eOrd) {
          validOrder = false;
        }
        if (!validOrder) localStorage.removeItem('eprjphys.railOrder');
      }
    } catch (_eSanitize) {
      // Ignore storage access errors
    }
  }
  sanitizeShellStorage();

  // A hidden window keeps the live workspace. Closing it would discard unsaved state.
  function foldWorkbenchToPcb(toastMessage) {
    if (!foldInFlight) {
      foldInFlight = hideWorkbench(toastMessage).finally(() => { foldInFlight = null; });
    }
    return foldInFlight;
  }

  async function hideWorkbench(toastMessage) {
    const generation = revealGeneration;
    const frames = eda.sys_IFrame;
    const id = 'eprjphys_main_panel';
    const hide = () => frames.hideIFrame(id);
    let hidden;
    try { hidden = await (typeof tryHostUi === 'function' ? tryHostUi(hide) : hide()); } catch (_) {}
    if (generation !== revealGeneration) return false;
    // Standalone legacy shells without the SDK request wrapper can only
    // close when the host explicitly declines hiding the panel.
    if (hidden === false && typeof tryHostUi !== 'function' && frames.closeIFrame) {
      try { return await frames.closeIFrame(id) === true; } catch (_) { return false; }
    }
    if (hidden !== true) {
      showBanner('EDA 未确认隐藏工作台，当前面板已保留。可重试或拖动窗口查看 PCB。', 'warn');
      return false;
    }
    if (typeof localPanelFrame === 'function' && localPanelFrame()) {
      panelFoldedState = true;
      observedHiddenFrame = isPanelVisuallyCollapsed();
      wasPanelCollapsed = true;
      releaseFocusToHostCanvas();
    }
    if (toastMessage) {
      try {
        const toast = eda.sys_Message?.showToastMessage?.(String(toastMessage), 'info', 4);
        toast?.catch?.(() => {});
      } catch (_) { /* Optional notification. */ }
    }
    return true;
  }

  function bindReturnToPcb() {
    const button = $('btnReturnToPcb');
    if (!button) return;
    const syncAvailability = () => {
      try {
        button.hidden = !hasEda() || typeof eda.sys_IFrame?.hideIFrame !== 'function';
      } catch (_) { button.hidden = true; }
    };
    syncAvailability();
    window.addEventListener('focus', syncAvailability);
    button.addEventListener('click', async () => {
      button.disabled = true;
      try {
        await foldWorkbenchToPcb('已隐藏工作台，从顶栏 EprjPhys 菜单可恢复');
      } finally {
        button.disabled = false;
      }
    });
  }

  window.EprjPhysShell = Object.assign(window.EprjPhysShell || {}, {
    foldWorkbenchToPcb,
    getUiScale,
    isPanelCollapsed, markPanelExpanded, releaseFocusToHostCanvas,
  });

  function syncInspectorCollapseState() {
    const aside = $('edsInspector');
    if (!aside) return;
    const narrow = isInspectorNarrowViewport();
    const shouldCollapse = typeof WorkspaceLayout !== 'undefined' && WorkspaceLayout.standard()
      ? WorkspaceLayout.collapsed()
      : inspectorUserCollapsed != null ? inspectorUserCollapsed : narrow;
    aside.classList.toggle('collapsed', shouldCollapse);
    scheduleHeatmapRender();
  }

  function setInspectorCollapsed(collapsed) {
    if (typeof WorkspaceLayout !== 'undefined' && WorkspaceLayout.standard()) {
      WorkspaceLayout.setCollapsed(collapsed);
      return;
    }
    inspectorUserCollapsed = Boolean(collapsed);
    syncInspectorCollapseState();
  }

  function renderConditionsChip(ctx) {
    const el = $('ctxConditionsChip');
    if (!el) return;
    const study = $('thermalStudy');
    if (study && !study.hidden && !study.closest?.('[hidden]')) {
      const ambient = $('thAmbient')?.value || '—';
      const pitch = $('thPitch')?.value || '—';
      el.textContent = '热检环境 ' + ambient + ' °C · ' + pitch + ' mm';
      el.title = el.textContent + '。最高板温与温升按结果对应的环境温度显示。';
    } else {
      el.textContent = '工况 ' + (EDS.formatConditionsChip((ctx || AppStore.get()).conditions) || '默认工况');
      el.title = '当前求解工况';
    }
  }

  function renderContextBar(ctx) {
    const c = ctx || AppStore.get();
    const projNameEl = $('ctxProjectName');
    const projBtn = $('ctxProjectBtn');
    if (projNameEl) {
      projNameEl.textContent = c.project.connected ? (c.project.name || '已连接工程') : '连接工程…';
    }
    if (projBtn) {
      projBtn.title = c.project.connected
        ? ((c.project.managed ? '已自动绑定当前工程：' : '已连接工程：') + (c.project.name || '当前 PCB'))
        : '读取 PCB 后自动绑定工程。';
    }

    const boardEl = $('boardInfo');
    if (boardEl) {
      if (c.board.loaded && state.boardSummary) {
        const s = state.boardSummary;
        const layersCount = Array.isArray(s.layers)
          ? s.layers.length
          : ((s.counts && s.counts.copper_layers) || s.copper_layer_count || 0);
        const layerPart = layersCount ? (' · ' + layersCount + '层') : '';
        boardEl.textContent = (c.board.displayName || 'PCB') + layerPart;
        boardEl.title = boardEl.textContent;
      } else if (c.board.displayName) {
        boardEl.textContent = c.board.displayName;
        boardEl.title = c.board.displayName;
      } else {
        boardEl.textContent = '未加载板卡';
        boardEl.title = '未加载板卡';
      }
    }

    const revEl = $('ctxRevisionChip');
    if (revEl) {
      const vcsBr = (state.vcs && state.vcs.initialized && (state.vcs.branch || c.revision.branch)) || '';
      const vcsSha = (state.vcs && state.vcs.initialized && (state.vcs.headCommitId || c.revision.sha)) || '';
      const gitRev = state.gitRevision || (state.vcs && state.vcs.gitRevision) || null;
      const br = vcsBr || (gitRev && gitRev.branch) || c.revision.branch || '';
      const sha = (vcsSha ? String(vcsSha).slice(0, 7) : '') || (gitRev && gitRev.short_commit) || (c.revision.sha ? c.revision.sha.slice(0, 7) : '');
      const isDirty = vcsBr
        ? Boolean(c.revision.dirty || (state.vcs && state.vcs.editorPending))
        : Boolean(c.revision.dirty || (gitRev && gitRev.dirty));
      const dot = isDirty ? '<span class="eds-dirty-dot" title="当前分支有未提交改动"></span>' : '';
      if (vcsBr) {
        revEl.innerHTML = '<span class="mono">' + escapeHtml(vcsBr + (sha ? (' @' + sha) : '') + (isDirty ? '*' : '')) + '</span>';
      } else if (gitRev && gitRev.display) {
        revEl.innerHTML = '<span class="mono">' + escapeHtml(gitRev.display) + '</span>';
      } else if (br || sha) {
        revEl.innerHTML = '<span class="mono">' + escapeHtml((br || '当前版本') + (sha ? (' @' + sha) : '') + (isDirty ? '*' : '')) + '</span>';
      } else {
        revEl.innerHTML = '<span class="mono">当前未保存修改</span>' + dot;
      }
    }

    const baseEl = $('ctxBaselineChip');
    if (baseEl) {
      if (c.baseline.ref) {
        const refShort = c.baseline.ref === 'HEAD'
          ? '当前版本'
          : (c.baseline.ref.length > 14 ? c.baseline.ref.slice(0, 7) : c.baseline.ref);
        baseEl.innerHTML = '对比 ' + EDS.RoleBadge('A', refShort);
      } else {
        baseEl.textContent = '基线 未选';
      }
    }

    renderConditionsChip(c);

    const offlineBadge = $('ctxOfflineDemoBadge');
    if (offlineBadge) {
      const showOffline = Boolean(state.offlineDemo);
      offlineBadge.hidden = !showOffline;
      const connectBtn = $('btnOfflineDemoConnect');
      if (connectBtn && !connectBtn.dataset.offlineBound) {
        connectBtn.dataset.offlineBound = '1';
        connectBtn.addEventListener('click', () => {
          if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.open === 'function') {
            EngineController.open({ expandSetup: true });
          }
        });
      }
    }

    const lockEl = $('ctxLockChip');
    if (lockEl) {
      if (c.lock.status === 'mine') {
        lockEl.className = 'eds-ctx-chip lock-mine';
        const rem = c.lock.remainingSec > 0 ? (' · 剩余 ' + EDS.formatDuration(c.lock.remainingSec)) : '';
        lockEl.textContent = EDS.formatOwnerShort(c.lock.owner) + ' 持有' + rem;
        lockEl.title = (c.lock.id ? ('锁编号: ' + c.lock.id + ' · ') : '') + (c.lock.reason || '当前已锁定');
      } else if (c.lock.status === 'conflict') {
        lockEl.className = 'eds-ctx-chip lock-conflict';
        const rem = c.lock.remainingSec > 0 ? (' · 剩余 ' + EDS.formatDuration(c.lock.remainingSec)) : '';
        lockEl.textContent = '锁冲突: ' + EDS.formatOwnerShort(c.lock.owner) + rem;
        lockEl.title = (c.lock.id ? ('锁编号: ' + c.lock.id + ' · ') : '') + '由其他协作者锁定';
      } else {
        lockEl.className = 'eds-ctx-chip';
        lockEl.textContent = '未加锁';
        lockEl.title = '当前板卡未加锁';
      }
    }

    const staleEl = $('ctxStaleChip');
    if (staleEl) {
      if (state.boardDirty) {
        staleEl.hidden = false;
        staleEl.style.display = '';
        const textEl = $('ctxStaleText');
        const label = state.analysis ? '⚠ 画布已变更（上次结果）' : '⚠ 画布已变更';
        if (textEl) textEl.textContent = label;
        else staleEl.textContent = label;
        staleEl.title = c.freshness.stale || '画布已修改，请重新同步并检查';
        const resyncBtn = $('btnCtxResync');
        if (resyncBtn) resyncBtn.disabled = Boolean(state.txRunning);
      } else {
        staleEl.hidden = true;
      }
    }
  }

  let pathEditUnlocked = false;
  let confirmModalResolver = null;
  let confirmModalMode = 'confirm';
  let confirmModalHasCheckbox = false;
  /** @type {{ parent: Node, nextSibling: Node | null } | null} */
  let confirmModalRestoreAnchor = null;
  const bridgeEndpointChecks = new Map();
  /** @type {Record<string, string | boolean> | null} */
  let connectDrawerInitialValues = null;
  let connectDiscardPromptOpen = false;
  const SETTINGS_DEFAULT_CANVAS_CONTROLS = {
    leftClick: 'select',
    leftDblClick: 'locate_eda',
    leftDrag: 'pan',
    middleDrag: 'pan',
    middleClick: 'fit_view',
    rightDrag: 'pan',
    rightClick: 'clear_selection',
    sideBackClick: 'view_back',
    sideForwardClick: 'view_forward',
    singleCharShortcutsEnabled: true,
    fitKey: 'k',
    clearKey: 'Escape',
    probeKey: 'm',
    searchKey: 'Ctrl+F',
    helpToggleKey: '?',
    reviewPrevEcnKey: '[',
    reviewNextEcnKey: ']',
    reviewRulerKey: 'm',
  };
  const SETTINGS_SHORTCUT_KEYS = new Set([
    'fitKey',
    'clearKey',
    'probeKey',
    'searchKey',
    'helpToggleKey',
    'reviewPrevEcnKey',
    'reviewNextEcnKey',
    'reviewRulerKey',
  ]);
  const WATERMARK_FIELD_MAP = [
    ['cfgWmBuild', 'build'],
    ['cfgWmChannel', 'channel'],
    ['cfgWmAuthor', 'author'],
    ['cfgWmProject', 'project'],
    ['cfgWmCustom', 'custom'],
  ];
  /** @type {{ canvasControls: Record<string, string | boolean>, watermark: { enabled: boolean, clipboardWatermarkEnabled: boolean, fields: Record<string, string> } } | null} */
  let settingsDrawerDraft = null;
  /** @type {Record<string, string | boolean> | null} */
  let settingsDrawerInitialValues = null;
  let settingsDiscardPromptOpen = false;
  let settingsDrawerPrevFocus = null;

  function getShortcutsHelper() {
    return (typeof EDS !== 'undefined' && EDS && EDS.Shortcuts)
      || (typeof globalThis !== 'undefined' && globalThis.__EDS_SHORTCUTS__)
      || null;
  }

  function normalizeSettingsCanvasControls(raw) {
    if (typeof normalizeCanvasControls === 'function') {
      return normalizeCanvasControls(raw);
    }
    const src = raw && typeof raw === 'object' ? raw : {};
    const out = Object.assign({}, SETTINGS_DEFAULT_CANVAS_CONTROLS);
    const sc = getShortcutsHelper();
    if (typeof src.singleCharShortcutsEnabled === 'boolean') {
      out.singleCharShortcutsEnabled = src.singleCharShortcutsEnabled;
    }
    for (const k of Object.keys(SETTINGS_DEFAULT_CANVAS_CONTROLS)) {
      if (k === 'singleCharShortcutsEnabled') continue;
      if (SETTINGS_SHORTCUT_KEYS.has(k)) {
        if (Object.prototype.hasOwnProperty.call(src, k) && typeof src[k] === 'string') {
          const trimmed = src[k].trim();
          if (trimmed === '') {
            out[k] = '';
          } else {
            out[k] = sc && typeof sc.normalizeChord === 'function'
              ? (sc.normalizeChord(trimmed) || trimmed)
              : trimmed;
          }
        }
      } else if (typeof src[k] === 'string' && src[k].trim()) {
        out[k] = src[k].trim();
      }
    }
    return out;
  }

  function getDefaultSettingsCanvasControls() {
    return normalizeSettingsCanvasControls(
      typeof DEFAULT_CANVAS_CONTROLS !== 'undefined' ? DEFAULT_CANVAS_CONTROLS : SETTINGS_DEFAULT_CANVAS_CONTROLS
    );
  }

  function readPersistedCanvasControls() {
    return normalizeSettingsCanvasControls(
      typeof getCanvasControls === 'function' ? getCanvasControls() : SETTINGS_DEFAULT_CANVAS_CONTROLS
    );
  }

  function normalizeWatermarkDraftFields(raw) {
    const src = raw && typeof raw === 'object' ? raw : {};
    return {
      build: String(src.build != null ? src.build : '').trim().slice(0, 64),
      channel: String(src.channel != null ? src.channel : '').trim().slice(0, 48),
      author: String(src.author != null ? src.author : '').trim().slice(0, 64),
      project: String(src.project != null ? src.project : '').trim().slice(0, 64),
      custom: String(src.custom != null ? src.custom : '').trim().slice(0, 128),
    };
  }

  function readPersistedWatermarkState() {
    const wm = (typeof EpWatermark !== 'undefined' && EpWatermark) ? EpWatermark : null;
    const lockMode = (wm && typeof wm.getSettingsLockMode === 'function')
      ? wm.getSettingsLockMode()
      : 'unlocked';
    const st = (wm && typeof wm.getSettingsState === 'function')
      ? wm.getSettingsState()
      : { enabled: false, imageEnabled: false, zeroWidthEnabled: false, clipboardWatermarkEnabled: false, lockMode, fields: {} };
    const imageEnabled = Boolean(st.imageEnabled != null ? st.imageEnabled : st.enabled);
    const zeroWidthEnabled = Boolean(st.zeroWidthEnabled != null ? st.zeroWidthEnabled : st.clipboardWatermarkEnabled);
    return {
      lockMode,
      enabled: Boolean(imageEnabled || zeroWidthEnabled),
      imageEnabled,
      zeroWidthEnabled,
      clipboardWatermarkEnabled: zeroWidthEnabled,
      fields: normalizeWatermarkDraftFields(st.fields),
    };
  }

  function ensureSettingsDrawerDraft() {
    if (!settingsDrawerDraft) {
      const wmPersisted = readPersistedWatermarkState();
      settingsDrawerDraft = {
        canvasControls: readPersistedCanvasControls(),
        watermark: {
          enabled: wmPersisted.enabled,
          imageEnabled: wmPersisted.imageEnabled,
          zeroWidthEnabled: wmPersisted.zeroWidthEnabled,
          clipboardWatermarkEnabled: wmPersisted.zeroWidthEnabled,
          fields: Object.assign({}, wmPersisted.fields),
        },
      };
    }
    return settingsDrawerDraft;
  }

  function snapshotSettingsDrawerValues() {
    const canvasControls = normalizeSettingsCanvasControls(
      settingsDrawerDraft ? settingsDrawerDraft.canvasControls : readPersistedCanvasControls()
    );
    const wmState = settingsDrawerDraft
      ? settingsDrawerDraft.watermark
      : readPersistedWatermarkState();
    const wmFields = normalizeWatermarkDraftFields(wmState.fields);
    return {
      cfgThemeMode: $('cfgThemeMode') ? String($('cfgThemeMode').value) : 'auto',
      cfgPhysicsPanel: $('cfgPhysicsPanel') ? String($('cfgPhysicsPanel').value) : 'standard',
      cfgAutoAnalyze: $('cfgAutoAnalyze') ? Boolean($('cfgAutoAnalyze').checked) : false,
      cfgAutoHotReload: $('cfgAutoHotReload') ? Boolean($('cfgAutoHotReload').checked) : true,
      cfgBridgeTimeoutSec: $('cfgBridgeTimeoutSec') ? String($('cfgBridgeTimeoutSec').value) : '120',
      cfgPerfModeEnabled: $('cfgPerfModeEnabled') ? Boolean($('cfgPerfModeEnabled').checked) : false,
      canvasControls: JSON.stringify(canvasControls),
      cfgWatermarkImageEnabled: Boolean(wmState.imageEnabled),
      cfgWatermarkZeroWidthEnabled: Boolean(wmState.zeroWidthEnabled),
      cfgWmBuild: wmFields.build,
      cfgWmChannel: wmFields.channel,
      cfgWmAuthor: wmFields.author,
      cfgWmProject: wmFields.project,
      cfgWmCustom: wmFields.custom,
    };
  }

  function hasUnsavedSettingsDrawerChanges() {
    if (!settingsDrawerInitialValues) return false;
    const current = snapshotSettingsDrawerValues();
    return Object.keys(settingsDrawerInitialValues).some((k) => current[k] !== settingsDrawerInitialValues[k]);
  }

  function snapshotConnectDrawerValues() {
    return {
      cfgRepoRoot: $('cfgRepoRoot') ? String($('cfgRepoRoot').value) : '',
      cfgBoardPath: $('cfgBoardPath') ? String($('cfgBoardPath').value) : '',
      cfgOwner: $('cfgOwner') ? String($('cfgOwner').value) : '',
    };
  }

  function hasUnsavedConnectDrawerChanges() {
    if (!connectDrawerInitialValues) return false;
    const current = snapshotConnectDrawerValues();
    return Object.keys(connectDrawerInitialValues).some((k) => current[k] !== connectDrawerInitialValues[k]);
  }

  function showNativeDialog(dlg) {
    if (!dlg) return;
    dlg.classList.add('open');
    if (typeof dlg.showModal === 'function' && !dlg.open) {
      try {
        dlg.showModal();
      } catch (_e) {
        dlg.setAttribute?.('open', '');
      }
    } else if (!dlg.hasAttribute?.('open')) {
      dlg.setAttribute?.('open', '');
    }
  }

  function closeNativeDialog(dlg) {
    if (!dlg) return;
    dlg.classList.remove('open');
    if (typeof dlg.close === 'function' && dlg.open) {
      try {
        dlg.close();
      } catch (_e) {}
    }
    if (typeof dlg.removeAttribute === 'function') {
      dlg.removeAttribute('open');
    }
  }

  function isShortcutsDialogOpen() {
    const dlg = $('edsShortcutsDialog');
    if (!dlg) return false;
    return dlg.classList.contains('open') || dlg.hasAttribute('open') || Boolean(dlg.open);
  }

  function formatShortcutKeyLabel(raw) {
    const sc = getShortcutsHelper();
    if (sc && typeof sc.formatLabel === 'function') {
      return sc.formatLabel(raw);
    }
    const val = String(raw || '').trim();
    if (!val) return '';
    if (val.toLowerCase() === 'escape') return 'Esc';
    return val;
  }

  function syncShortcutsDialogKeys() {
    const dlg = $('edsShortcutsDialog');
    if (!dlg) return;
    const cc = readPersistedCanvasControls();
    const sc = getShortcutsHelper();
    const singleCharEnabled = cc.singleCharShortcutsEnabled !== false;
    const toggleEl = /** @type {HTMLInputElement | null} */ ($('edsShortcutsSingleCharToggle'));
    if (toggleEl) {
      toggleEl.checked = singleCharEnabled;
    }
    const keys = ['fitKey', 'probeKey', 'searchKey', 'clearKey', 'helpToggleKey', 'reviewPrevEcnKey', 'reviewNextEcnKey', 'reviewRulerKey'];
    dlg.querySelectorAll('[data-shortcut-key]').forEach((el) => {
      const k = el.getAttribute('data-shortcut-key');
      if (!k || !keys.includes(k)) return;
      const rawVal = typeof cc[k] === 'string' ? cc[k] : '';
      const label = formatShortcutKeyLabel(rawVal);
      const suppressedByGlobal = Boolean(
        label && !singleCharEnabled && sc && typeof sc.isSingleCharBinding === 'function' && sc.isSingleCharBinding(rawVal)
      );
      if (!label || suppressedByGlobal) {
        el.textContent = '已禁用';
        el.classList.add('is-disabled');
        el.setAttribute('data-shortcut-disabled', 'true');
        if (suppressedByGlobal) {
          el.setAttribute('title', `单字符快捷键已关闭（原绑定：${label}）`);
        } else {
          el.setAttribute('title', '快捷键已禁用');
        }
      } else {
        el.textContent = label;
        el.classList.remove('is-disabled');
        el.removeAttribute('data-shortcut-disabled');
        el.removeAttribute('title');
      }
    });
  }

  function openShortcutsDialog() {
    const dlg = $('edsShortcutsDialog');
    if (!dlg) return;
    syncShortcutsDialogKeys();
    if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
      EDS.DialogFocus.open(dlg);
      if (!dlg.hasAttribute('open')) dlg.setAttribute('open', '');
    } else {
      showNativeDialog(dlg);
      const focusEl = $('btnDismissShortcutsDialog') || $('btnCloseShortcutsDialog');
      if (focusEl) focusEl.focus({ preventScroll: true });
    }
  }

  function closeShortcutsDialog() {
    const dlg = $('edsShortcutsDialog');
    if (!dlg) return;
    if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
      EDS.DialogFocus.close(dlg);
      dlg.classList.remove('open');
      dlg.removeAttribute('open');
    } else {
      closeNativeDialog(dlg);
    }
  }

  function toggleShortcutsDialog() {
    if (isShortcutsDialogOpen()) closeShortcutsDialog();
    else openShortcutsDialog();
  }

  function isEditableShortcutTarget(target) {
    const sc = getShortcutsHelper();
    if (sc && typeof sc.isEditableTarget === 'function') {
      return sc.isEditableTarget(target);
    }
    const check = (node) => {
      if (!node) return false;
      if (node instanceof HTMLElement && node.isContentEditable) return true;
      if (node instanceof Element) {
        if (node.closest('input, textarea, select, [role="textbox"], [contenteditable=""], [contenteditable="true"]')) {
          return true;
        }
      }
      return false;
    };
    return check(target) || check(document.activeElement);
  }

  function isShortcutsToggleKey(ev) {
    if (ev.isComposing || ev.defaultPrevented) return false;
    const sc = getShortcutsHelper();
    const cc = readPersistedCanvasControls();
    const singleCharEnabled = cc.singleCharShortcutsEnabled !== false;
    if (sc && typeof sc.matchesEvent === 'function') {
      if (sc.matchesEvent(ev, 'Ctrl+/', { singleCharEnabled: true })) return true;
      if (sc.matchesEvent(ev, cc.helpToggleKey, { singleCharEnabled })) return true;
      return false;
    }
    if (isEditableShortcutTarget(ev.target)) return false;
    if ((ev.ctrlKey || ev.metaKey) && !ev.altKey && (ev.key === '/' || ev.code === 'Slash')) return true;
    if (singleCharEnabled && cc.helpToggleKey && ev.key === cc.helpToggleKey && !ev.ctrlKey && !ev.metaKey && !ev.altKey) return true;
    return false;
  }

  function settlePendingConfirmModal() {
    if (!confirmModalResolver) return;
    const prev = confirmModalResolver;
    const prevMode = confirmModalMode;
    const prevHasCheckbox = confirmModalHasCheckbox;
    confirmModalResolver = null;
    confirmModalMode = 'confirm';
    confirmModalHasCheckbox = false;
    if (prevMode === 'prompt') {
      prev(null);
    } else {
      prev(prevHasCheckbox ? { accepted: false, checked: false } : false);
    }
  }

  function openSettingsConfirmModal(opts) {
    const o = opts || {};
    const hasCheckbox = Boolean(o.checkboxLabel);
    const bd = $('edsConfirmBackdrop');
    if (!bd) {
      // Fail closed in sandboxed/headless environments instead of calling window.confirm().
      return Promise.resolve(hasCheckbox ? { accepted: false, checked: false } : false);
    }
    settlePendingConfirmModal();
    const engineDrawer = $('engineDrawer');
    if (engineDrawer && engineDrawer.open && bd.parentElement !== engineDrawer) {
      if (!confirmModalRestoreAnchor && bd.parentNode) {
        confirmModalRestoreAnchor = { parent: bd.parentNode, nextSibling: bd.nextSibling };
      }
      engineDrawer.appendChild(bd);
    }
    if ($('edsConfirmTitle')) $('edsConfirmTitle').textContent = o.title || '确认操作';
    if ($('edsConfirmBody')) $('edsConfirmBody').textContent = o.message || '';
    if ($('btnConfirmCancel')) $('btnConfirmCancel').textContent = o.cancelLabel || '取消';
    if ($('btnConfirmOk')) $('btnConfirmOk').textContent = o.confirmLabel || '确认';
    const inputRow = $('edsConfirmInputRow');
    const inputEl = $('edsConfirmInput');
    const inputErr = $('edsConfirmInputError');
    if (inputRow) inputRow.hidden = true;
    if (inputEl) inputEl.value = '';
    if (inputErr) {
      inputErr.textContent = '';
      inputErr.hidden = true;
    }
    const cbRow = $('edsConfirmCheckboxRow');
    const cb = $('edsConfirmCheckbox');
    const cbLabel = $('edsConfirmCheckboxLabel');
    if (cbRow && cb && cbLabel) {
      if (hasCheckbox) {
        cbLabel.textContent = String(o.checkboxLabel);
        cb.checked = Boolean(o.checkboxChecked);
        cbRow.hidden = false;
      } else {
        cbLabel.textContent = '';
        cb.checked = false;
        cbRow.hidden = true;
      }
    }
    confirmModalMode = 'confirm';
    confirmModalHasCheckbox = hasCheckbox;
    if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
      EDS.DialogFocus.open(bd);
    } else {
      showNativeDialog(bd);
      if ($('btnConfirmOk') && typeof $('btnConfirmOk').focus === 'function') {
        try { $('btnConfirmOk').focus(); } catch (_e) {}
      }
    }
    return new Promise((resolve) => {
      confirmModalResolver = resolve;
    });
  }

  function openSettingsPromptModal(opts) {
    const o = opts || {};
    const bd = $('edsConfirmBackdrop');
    const inputRow = $('edsConfirmInputRow');
    const inputEl = $('edsConfirmInput');
    if (!bd || !inputRow || !inputEl) {
      return Promise.resolve(null);
    }
    settlePendingConfirmModal();
    if ($('edsConfirmTitle')) $('edsConfirmTitle').textContent = o.title || '请输入';
    if ($('edsConfirmBody')) $('edsConfirmBody').textContent = o.message || '';
    if ($('btnConfirmCancel')) $('btnConfirmCancel').textContent = o.cancelLabel || '取消';
    if ($('btnConfirmOk')) $('btnConfirmOk').textContent = o.confirmLabel || '确认';
    const cbRow = $('edsConfirmCheckboxRow');
    const cb = $('edsConfirmCheckbox');
    if (cb) cb.checked = false;
    if (cbRow) cbRow.hidden = true;
    inputEl.value = o.defaultValue != null ? String(o.defaultValue) : '';
    inputEl.placeholder = o.placeholder != null ? String(o.placeholder) : '';
    inputRow.hidden = false;
    const inputErr = $('edsConfirmInputError');
    if (inputErr) {
      inputErr.textContent = '';
      inputErr.hidden = true;
    }
    confirmModalMode = 'prompt';
    confirmModalHasCheckbox = false;
    showNativeDialog(bd);
    try {
      inputEl.focus();
      if (typeof inputEl.select === 'function') inputEl.select();
    } catch (_e) {}
    return new Promise((resolve) => {
      confirmModalResolver = resolve;
    });
  }

  function closeSettingsConfirmModal(accepted) {
    const bd = $('edsConfirmBackdrop');
    const mode = confirmModalMode;
    const inputEl = $('edsConfirmInput');
    const inputValue = inputEl ? inputEl.value : '';
    const cb = $('edsConfirmCheckbox');
    const checked = Boolean(accepted && cb && cb.checked);
    const hasCheckbox = confirmModalHasCheckbox;
    if (bd) {
      if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
        EDS.DialogFocus.close(bd);
      } else {
        closeNativeDialog(bd);
      }
      if (confirmModalRestoreAnchor) {
        const { parent, nextSibling } = confirmModalRestoreAnchor;
        confirmModalRestoreAnchor = null;
        if (parent && bd.parentNode !== parent) {
          parent.insertBefore(bd, nextSibling && nextSibling.parentNode === parent ? nextSibling : null);
        }
      }
    }
    confirmModalMode = 'confirm';
    confirmModalHasCheckbox = false;
    if (cb) cb.checked = false;
    if ($('edsConfirmCheckboxRow')) $('edsConfirmCheckboxRow').hidden = true;
    if ($('edsConfirmInputRow')) $('edsConfirmInputRow').hidden = true;
    if ($('edsConfirmInputError')) {
      $('edsConfirmInputError').textContent = '';
      $('edsConfirmInputError').hidden = true;
    }
    if (confirmModalResolver) {
      const fn = confirmModalResolver;
      confirmModalResolver = null;
      if (mode === 'prompt') {
        fn(accepted ? inputValue : null);
      } else {
        fn(hasCheckbox ? { accepted: Boolean(accepted), checked } : Boolean(accepted));
      }
    }
  }

  function setupMaskedPathControl(inputEl, toggleBtn) {
    if (!inputEl || !toggleBtn) return;
    const label = inputEl.id === 'cfgRepoRoot' ? '工程目录' : '板文件';
    function applyMask(masked) {
      inputEl.classList.toggle('eds-path-masked', masked);
      inputEl.dataset.masked = masked ? '1' : '0';
      toggleBtn.setAttribute('aria-pressed', String(masked));
      toggleBtn.title = (masked ? '显示' : '隐藏') + label;
      toggleBtn.setAttribute('aria-label', toggleBtn.title);
    }
    if (toggleBtn.dataset.edsMaskBound !== '1') {
      toggleBtn.dataset.edsMaskBound = '1';
      toggleBtn.addEventListener('click', () => {
        const nextMasked = inputEl.dataset.masked !== '1';
        applyMask(nextMasked);
      });
    }
    applyMask(true);
  }

  function setPathEditUnlocked(unlocked) {
    pathEditUnlocked = Boolean(unlocked);
    const repoEl = $('cfgRepoRoot');
    const boardEl = $('cfgBoardPath');
    const lockBtn = $('btnTogglePathLock');
    for (const el of [repoEl, boardEl]) {
      if (!el) continue;
      el.readOnly = !pathEditUnlocked;
      el.title = pathEditUnlocked ? '可编辑' : '只读，解锁后可修改';
    }
    if (lockBtn) {
      lockBtn.setAttribute('aria-pressed', pathEditUnlocked ? 'true' : 'false');
      lockBtn.textContent = pathEditUnlocked ? '已解锁（可编辑）' : '解锁手动修改';
    }
  }

  function syncWatermarkSettingsUi() {
    const section = $('cfgWatermarkSection');
    if (!section) return;
    const persisted = readPersistedWatermarkState();
    const lockMode = persisted.lockMode;
    if (lockMode === 'hidden') {
      section.style.display = 'none';
      return;
    }
    section.style.display = '';
    const isReadonly = lockMode === 'readonly';
    const source = (!isReadonly && settingsDrawerDraft && settingsDrawerDraft.watermark)
      ? settingsDrawerDraft.watermark
      : persisted;
    const imageEnabled = Boolean(source.imageEnabled);
    const zeroWidthEnabled = Boolean(source.zeroWidthEnabled);
    const enabled = Boolean(imageEnabled || zeroWidthEnabled);
    const chkImg = /** @type {HTMLInputElement | null} */ ($('cfgWatermarkImageEnabled'));
    const chkZw = /** @type {HTMLInputElement | null} */ ($('cfgWatermarkZeroWidthEnabled'));
    if (chkImg) {
      chkImg.checked = imageEnabled;
      chkImg.disabled = isReadonly;
    }
    if (chkZw) {
      chkZw.checked = zeroWidthEnabled;
      chkZw.disabled = isReadonly;
    }
    if ($('cfgWatermarkStatus')) {
      const activeParts = [];
      if (imageEnabled) activeParts.push('图片信息嵌入');
      if (zeroWidthEnabled) activeParts.push('零宽字符嵌入');
      const baseText = activeParts.length > 0 ? ('已开启：' + activeParts.join(' + ')) : '已关闭';
      $('cfgWatermarkStatus').textContent = isReadonly ? (baseText + '（只读）') : baseText;
    }
    if ($('cfgWatermarkHint')) {
      $('cfgWatermarkHint').textContent = isReadonly
        ? '当前水印配置已由构建策略锁定为只读。'
        : '默认均关闭。可分别开启画布/导出图片隐式信息嵌入与剪贴板/导出文本零宽字符嵌入。';
    }
    const fields = source.fields || {};
    for (const [elId, key] of WATERMARK_FIELD_MAP) {
      const inp = /** @type {HTMLInputElement | null} */ ($(elId));
      if (!inp) continue;
      if (!settingsDrawerDraft || document.activeElement !== inp) {
        inp.value = fields[key] || '';
      }
      inp.disabled = isReadonly || !enabled;
      inp.style.opacity = inp.disabled ? '0.55' : '1';
    }
  }

  let connectDrawerPrevFocus = null;

  function renderCanvasControlsSettings() {
    const body = $('cfgCanvasControlsBody');
    if (!body) return;
    const cc = settingsDrawerDraft
      ? normalizeSettingsCanvasControls(settingsDrawerDraft.canvasControls)
      : readPersistedCanvasControls();
    const optHtml = (choices, current) => choices.map(([val, label]) =>
      '<option value="' + escapeHtml(val) + '"' + (current === val ? ' selected' : '') + '>' + escapeHtml(label) + '</option>'
    ).join('');
    const dragChoices = [['pan', '平移画布'], ['none', '无操作']];
    const leftClickChoices = [
      ['select', '选中 / 查看对象'],
      ['locate_eda', '在 EDA 中定位'],
      ['fit_view', '居中适应画布'],
      ['clear_selection', '取消选中 / 清除高亮'],
      ['none', '无操作'],
    ];
    const dblClickChoices = [
      ['locate_eda', '在 EDA 中定位'],
      ['fit_view', '居中适应画布'],
      ['select', '选中 / 查看对象'],
      ['none', '无操作'],
    ];
    const auxClickChoices = [
      ['fit_view', '居中适应画布'],
      ['clear_selection', '取消选中 / 清除高亮'],
      ['view_back', '视图后退'],
      ['view_forward', '视图前进'],
      ['prev_layer', '切换到上一铜层'],
      ['next_layer', '切换到下一铜层'],
      ['prev_finding', '定位上一条问题'],
      ['next_finding', '定位下一条问题'],
      ['zoom_in', '放大画布'],
      ['zoom_out', '缩小画布'],
      ['none', '无操作'],
    ];
    const makeSelect = (rowLabel, key, choices, current) => {
      if (typeof EDS !== 'undefined' && EDS?.TableControl) {
        return EDS.TableControl({
          tag: 'select',
          className: 'jlc-rules-unit-select',
          rowLabel,
          colLabel: '绑定功能',
          attrs: { 'data-ckey': key },
          optionsHtml: optHtml(choices, current),
        });
      }
      return '<select class="jlc-rules-unit-select" data-ckey="' + escapeHtml(key) + '" aria-label="' + escapeHtml(rowLabel + ' - 绑定功能') + '">' + optHtml(choices, current) + '</select>';
    };
    const makeShortcutInput = (rowLabel, key, value, placeholder, allowDisable) => {
      const valStr = typeof value === 'string' ? value : '';
      const inputHtml = (typeof EDS !== 'undefined' && EDS?.TableControl)
        ? EDS.TableControl({
            type: 'text',
            className: 'jlc-rules-cell-input mono eds-shortcut-input',
            rowLabel,
            colLabel: '绑定功能',
            placeholder: allowDisable ? '已禁用（可输入或按组合键）' : placeholder,
            value: valStr,
            attrs: { 'data-ckey': key, 'data-shortcut-bind': key, autocomplete: 'off', spellcheck: 'false' },
          })
        : '<input type="text" class="jlc-rules-cell-input mono eds-shortcut-input" data-ckey="' + escapeHtml(key) + '" data-shortcut-bind="' + escapeHtml(key) + '" value="' + escapeHtml(valStr) + '" placeholder="' + escapeHtml(allowDisable ? '已禁用（可输入或按组合键）' : placeholder) + '" aria-label="' + escapeHtml(rowLabel + ' - 绑定功能') + '" autocomplete="off" spellcheck="false" />';
      if (!allowDisable) return inputHtml;
      return '<div class="eds-shortcut-cell">' +
        inputHtml +
        '<button type="button" class="btn btn-xs btn-ghost eds-shortcut-clear-btn" data-clear-ckey="' + escapeHtml(key) + '" aria-label="' + escapeHtml('禁用 ' + rowLabel) + '">禁用</button>' +
        '</div>';
    };
    const rows = [
      ['鼠标中键按住拖动', makeSelect('鼠标中键按住拖动', 'middleDrag', dragChoices, cc.middleDrag)],
      ['鼠标右键按住拖动', makeSelect('鼠标右键按住拖动', 'rightDrag', dragChoices, cc.rightDrag)],
      ['鼠标左键按住拖动', makeSelect('鼠标左键按住拖动', 'leftDrag', dragChoices, cc.leftDrag)],
      ['鼠标左键单击', makeSelect('鼠标左键单击', 'leftClick', leftClickChoices, cc.leftClick)],
      ['鼠标左键双击', makeSelect('鼠标左键双击', 'leftDblClick', dblClickChoices, cc.leftDblClick)],
      ['鼠标右键单击', makeSelect('鼠标右键单击', 'rightClick', auxClickChoices, cc.rightClick)],
      ['鼠标中键单击', makeSelect('鼠标中键单击', 'middleClick', auxClickChoices, cc.middleClick)],
      ['鼠标侧键后 (Back / X1)', makeSelect('鼠标侧键后 (Back / X1)', 'sideBackClick', auxClickChoices, cc.sideBackClick)],
      ['鼠标侧键前 (Forward / X2)', makeSelect('鼠标侧键前 (Forward / X2)', 'sideForwardClick', auxClickChoices, cc.sideForwardClick)],
      ['适应画布快捷键', makeShortcutInput('适应画布快捷键', 'fitKey', cc.fitKey, 'k', true)],
      ['切换探针模式快捷键', makeShortcutInput('切换探针模式快捷键', 'probeKey', cc.probeKey, 'm', true)],
      ['查找元件或网络快捷键', makeShortcutInput('查找元件或网络快捷键', 'searchKey', cc.searchKey, 'Ctrl+F', true)],
      ['打开快捷键速查', makeShortcutInput('打开快捷键速查', 'helpToggleKey', cc.helpToggleKey, '?', true)],
      ['审查：上一条 ECN', makeShortcutInput('审查：上一条 ECN', 'reviewPrevEcnKey', cc.reviewPrevEcnKey, '[', true)],
      ['审查：下一条 ECN', makeShortcutInput('审查：下一条 ECN', 'reviewNextEcnKey', cc.reviewNextEcnKey, ']', true)],
      ['审查：切换测距尺', makeShortcutInput('审查：切换测距尺', 'reviewRulerKey', cc.reviewRulerKey, 'm', true)],
      ['取消选中快捷键', makeShortcutInput('取消选中快捷键', 'clearKey', cc.clearKey, 'Escape', false)],
    ];
    const singleCharChecked = cc.singleCharShortcutsEnabled !== false ? ' checked' : '';
    body.innerHTML =
      '<div class="eds-shortcut-toggle-row">' +
      '<label for="cfgSingleCharShortcuts"><input type="checkbox" id="cfgSingleCharShortcuts" data-ckey="singleCharShortcutsEnabled"' + singleCharChecked + ' /><span>启用单字符快捷键</span></label>' +
      '<span class="eds-form-hint" style="margin:0;">关闭后将禁用所有未带修饰键的单字符快捷键（如 ?、[、]、k、m），支持留空禁用或改为修饰键组合（如 Alt+K、Ctrl+Shift+M）。</span>' +
      '</div>' +
      '<table class="jlc-rules-table" style="width:100%;"><thead><tr><th>交互方式</th><th>绑定功能</th></tr></thead><tbody>' +
      rows.map(([label, ctrl]) => '<tr><td>' + escapeHtml(label) + '</td><td>' + ctrl + '</td></tr>').join('') +
      '</tbody></table>' +
      '<div id="cfgShortcutWarning" class="eds-shortcut-warning" role="status" aria-live="polite" hidden></div>';

    const sc = getShortcutsHelper();
    const renderShortcutWarnings = (transientMsg) => {
      const warnEl = /** @type {HTMLElement | null} */ (body.querySelector('#cfgShortcutWarning'));
      if (!warnEl) return;
      const currentCc = settingsDrawerDraft
        ? normalizeSettingsCanvasControls(settingsDrawerDraft.canvasControls)
        : readPersistedCanvasControls();
      const msgs = [];
      if (transientMsg) msgs.push(transientMsg);
      if (sc && typeof sc.findConflicts === 'function') {
        for (const item of sc.findConflicts(currentCc)) {
          if (item && item.message && !msgs.includes(item.message)) {
            msgs.push(item.message);
          }
        }
      }
      if (msgs.length > 0) {
        warnEl.textContent = msgs.join(' ');
        warnEl.hidden = false;
      } else {
        warnEl.textContent = '';
        warnEl.hidden = true;
      }
    };
    renderShortcutWarnings('');

    /** @type {NodeListOf<HTMLInputElement | HTMLSelectElement>} */ (body.querySelectorAll('[data-ckey]')).forEach((el) => {
      const key = el.getAttribute('data-ckey');
      if (!key) return;
      if (el.tagName === 'INPUT' && /** @type {HTMLInputElement} */ (el).type === 'checkbox') {
        el.addEventListener('change', () => {
          const draft = ensureSettingsDrawerDraft();
          draft.canvasControls = normalizeSettingsCanvasControls(
            Object.assign({}, draft.canvasControls, { [key]: Boolean(/** @type {HTMLInputElement} */ (el).checked) })
          );
          renderShortcutWarnings('');
        });
        return;
      }
      const isShortcutField = SETTINGS_SHORTCUT_KEYS.has(key);
      const updateDraft = () => {
        const rawVal = String(el.value || '').trim();
        if (!isShortcutField) {
          if (!rawVal) return;
          const draft = ensureSettingsDrawerDraft();
          draft.canvasControls = normalizeSettingsCanvasControls(
            Object.assign({}, draft.canvasControls, { [key]: rawVal })
          );
          return;
        }
        if (rawVal && sc && typeof sc.isReservedChord === 'function' && sc.isReservedChord(rawVal)) {
          const norm = typeof sc.normalizeChord === 'function' ? sc.normalizeChord(rawVal) : rawVal;
          renderShortcutWarnings(`快捷键 ${norm} 为浏览器保留组合键，已阻止绑定，请改用其他组合键。`);
          return;
        }
        const normalized = rawVal && sc && typeof sc.normalizeChord === 'function'
          ? (sc.normalizeChord(rawVal) || rawVal)
          : rawVal;
        const draft = ensureSettingsDrawerDraft();
        draft.canvasControls = normalizeSettingsCanvasControls(
          Object.assign({}, draft.canvasControls, { [key]: normalized })
        );
        renderShortcutWarnings('');
      };
      el.addEventListener('change', () => {
        updateDraft();
        if (isShortcutField && settingsDrawerDraft) {
          const savedVal = settingsDrawerDraft.canvasControls[key];
          if (typeof savedVal === 'string' && el.value !== savedVal) {
            el.value = savedVal;
          }
        }
      });
      if (el.tagName === 'INPUT') {
        el.addEventListener('input', updateDraft);
        if (isShortcutField) {
          el.addEventListener('keydown', (rawEv) => {
            const ev = /** @type {KeyboardEvent} */ (rawEv);
            if (!ev || ev.isComposing) return;
            // Capture modifier chords (Ctrl/Meta/Alt + key) directly into the input.
            if (ev.ctrlKey || ev.metaKey || ev.altKey) {
              const chord = sc && typeof sc.eventToChord === 'function' ? sc.eventToChord(ev) : '';
              if (!chord) return;
              ev.preventDefault();
              ev.stopPropagation();
              if (sc && typeof sc.isReservedChord === 'function' && sc.isReservedChord(chord)) {
                renderShortcutWarnings(`快捷键 ${chord} 为浏览器保留组合键，已阻止绑定，请改用其他组合键。`);
                return;
              }
              el.value = chord;
              const draft = ensureSettingsDrawerDraft();
              draft.canvasControls = normalizeSettingsCanvasControls(
                Object.assign({}, draft.canvasControls, { [key]: chord })
              );
              renderShortcutWarnings('');
            }
          });
        }
      }
    });

    /** @type {NodeListOf<HTMLButtonElement>} */ (body.querySelectorAll('[data-clear-ckey]')).forEach((btn) => {
      btn.addEventListener('click', () => {
        const key = btn.getAttribute('data-clear-ckey');
        if (!key) return;
        const input = /** @type {HTMLInputElement | null} */ (body.querySelector('[data-ckey="' + key + '"]'));
        if (input) input.value = '';
        const draft = ensureSettingsDrawerDraft();
        draft.canvasControls = normalizeSettingsCanvasControls(
          Object.assign({}, draft.canvasControls, { [key]: '' })
        );
        renderShortcutWarnings('');
      });
    });
  }

  async function openConnectDrawer() {
    const settingsBd = $('edsSettingsBackdrop');
    if (settingsBd && settingsBd.classList && settingsBd.classList.contains('open')) {
      const closed = await requestCloseSettingsDrawer();
      if (!closed) return false;
    }
    if (state.connected && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.syncWithBridge === 'function') {
      EpTelemetry.syncWithBridge();
    }
    if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
      EpTelemetry.track('ui.drawer_open', { drawer: 'connect_project' });
    }
    const bd = $('edsConnectBackdrop');
    if (!bd) return false;
    if (!bd.classList.contains('open') && typeof document !== 'undefined' && document.activeElement) {
      connectDrawerPrevFocus = document.activeElement;
    }
    if ($('cfgRepoRoot')) $('cfgRepoRoot').value = state.vcs.repoRoot || '';
    if ($('cfgBoardPath')) $('cfgBoardPath').value = state.vcs.boardPath || state.filename || '';
    if ($('cfgOwner')) {
      const rawOwner = String(state.vcs.owner || state.defaultOwner || '').trim();
      const cleanedOwner = rawOwner.replace(/^human:/i, '');
      $('cfgOwner').value = (!cleanedOwner || cleanedOwner === 'engineer') ? '' : cleanedOwner;
    }
    if ($('cfgWorkspaceModeHint')) {
      const source = !state.boardToken ? '' : state.sample ? '内置示例' :
        state.loadedBoardIdentity?.documentUuid || state.loadedBoardIdentity?.projectUuid ? 'EDA 在线画布' : '本地文件';
      const binding = state.vcs.workspaceManaged
        ? ('已自动绑定到 ' + (state.vcs.projectName || '当前 PCB'))
        : (state.vcs.managedRepoRoot
            ? '已使用手动自定义目录（仅对当前工程生效）。'
            : (state.workspaceError || '读取 PCB 后自动绑定工程。'));
      $('cfgWorkspaceModeHint').textContent = (source ? source + ' · ' : '') + binding;
    }
    if ($('btnRestoreAutoWorkspace')) {
      $('btnRestoreAutoWorkspace').style.display =
        (!state.vcs.workspaceManaged && state.vcs.managedRepoRoot) ? '' : 'none';
    }
    if (typeof syncBridgeUrlInputDisplay === 'function') {
      syncBridgeUrlInputDisplay();
    } else {
      const fallbackSummary = '引擎地址：' + getValidatedBridgeBase();
      if ($('cfgTechSummary')) $('cfgTechSummary').textContent = fallbackSummary;
      if ($('cfgConnectEndpointSummary')) $('cfgConnectEndpointSummary').textContent = fallbackSummary;
    }
    if (typeof renderBuildTrustUi === 'function') {
      renderBuildTrustUi();
    }
    setPathEditUnlocked(false);
    setupMaskedPathControl($('cfgRepoRoot'), $('btnToggleRepoMask'));
    setupMaskedPathControl($('cfgBoardPath'), $('btnToggleBoardMask'));
    connectDrawerInitialValues = snapshotConnectDrawerValues();
    if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
      EDS.DialogFocus.open(bd);
    } else {
      showNativeDialog(bd);
      if ($('cfgOwner')) $('cfgOwner').focus();
    }
    return true;
  }

  function setBridgeEndpointCheckStatus(statusId, msg, tone) {
    const el = $(statusId);
    if (!el) return;
    if (!msg) {
      el.textContent = '';
      if ('hidden' in el) el.hidden = true;
      else el.style.display = 'none';
      el.style.color = '';
      el.removeAttribute('data-tone');
      return;
    }
    el.textContent = msg;
    if ('hidden' in el) el.hidden = false;
    else el.style.display = 'block';
    el.setAttribute('data-tone', tone || 'info');
    if (tone === 'ok') el.style.color = 'var(--verdict-pass-fg)';
    else if (tone === 'err') el.style.color = 'var(--verdict-fail-fg)';
    else el.style.color = 'var(--text-secondary)';
  }

  function setBridgeEndpointCheckBusy(buttonId, busy) {
    const btn = /** @type {HTMLButtonElement | null} */ ($(buttonId));
    if (btn) {
      btn.disabled = busy;
      btn.textContent = busy ? '检测中…' : '检测服务';
    }
  }

  function resetBridgeEndpointCheck(key = 'engine', opts) {
    const buttonId = opts?.buttonId || 'engineBtnCheck';
    const statusId = opts?.statusId || 'engineBridgeCheckStatus';
    const check = bridgeEndpointChecks.get(key);
    bridgeEndpointChecks.delete(key);
    check?.controller.abort();
    if (check?.confirming) closeSettingsConfirmModal(false);
    setBridgeEndpointCheckBusy(buttonId, false);
    setBridgeEndpointCheckStatus(statusId, '', '');
  }

  async function checkBridgeEndpointDraft(opts) {
    const key = opts?.key || 'engine';
    const inputId = opts?.inputId || 'engineBridgeUrl';
    const buttonId = opts?.buttonId || 'engineBtnCheck';
    const statusId = opts?.statusId || 'engineBridgeCheckStatus';
    if (bridgeEndpointChecks.has(key)) return;
    const inputEl = /** @type {HTMLInputElement | null} */ ($(inputId));
    if (!inputEl) return;
    const raw = inputEl.value;
    const endpoint = classifyEngineEndpoint(raw);
    if (!endpoint) {
      setBridgeEndpointCheckStatus(statusId, makeInvalidBridgeUrlError(raw).message, 'err');
      return;
    }
    const check = { controller: new AbortController(), confirming: false };
    const generation = state.bridgeGeneration;
    const isCurrent = () => bridgeEndpointChecks.get(key) === check &&
      generation === state.bridgeGeneration && inputEl.value === raw;
    bridgeEndpointChecks.set(key, check);
    setBridgeEndpointCheckBusy(buttonId, true);
    setBridgeEndpointCheckStatus(statusId, '正在检测求解器引擎服务…', 'info');
    try {
      if (needsRemoteBridgeConfirmation(endpoint)) {
        check.confirming = true;
        const accepted = await openSettingsConfirmModal({
          title: '安全确认：检测外部求解器服务',
          message: '将向 ' + endpoint.origin + ' 发起一次服务健康检测。',
          confirmLabel: '确认检测',
          cancelLabel: '取消检测',
        });
        check.confirming = false;
        if (!isCurrent()) return;
        if (!accepted) {
          setBridgeEndpointCheckStatus(statusId, '已取消检测。', 'info');
          return;
        }
      }
      const health = await probeBridgeHealth(endpoint.origin, check.controller.signal);
      if (!isCurrent()) return;
      const version = parseEngineSemver(health.version);
      if (health.protocol_version !== 1 || typeof health.instance_id !== 'string' || !health.instance_id.trim()) {
        setBridgeEndpointCheckStatus(statusId, '✗ 引擎协议不兼容，请更新计算引擎。', 'err');
      } else if (!version) {
        setBridgeEndpointCheckStatus(statusId, '✗ 未收到有效的引擎版本，请更新计算引擎。', 'err');
      } else if (engineVersionMismatch(health.version)) {
        setBridgeEndpointCheckStatus(statusId, '✗ 检测到引擎 v' + version.clean + '，需要 v' + MIN_ENGINE_VERSION + ' 或更高版本。', 'err');
      } else if (health.update_state === 'SWITCHING') {
        setBridgeEndpointCheckStatus(statusId, '引擎正在更新，请稍后重新检测。', 'info');
      } else if (health.draining || health.lifecycle_state === 'DRAINING') {
        setBridgeEndpointCheckStatus(statusId, '引擎正在等待当前任务结束，请稍后重新检测。', 'info');
      } else {
        setBridgeEndpointCheckStatus(statusId, '✓ 检测通过 · 引擎 v' + version.clean, 'ok');
      }
    } catch (err) {
      if (!isCurrent()) return;
      const info = normalizeError(err, '服务检测失败');
      let message = info.message;
      if (info.code === 'PERMISSION_DENIED') {
        message = EDA_PERMISSION_HINT;
      } else if (info.code === 'TIMEOUT') {
        message = '本次检测超时，请稍后重试。';
      } else if (info.code === 'CONNECTION_FAILED' || info.code === 'TRANSPORT_ERROR') {
        const start = engineSetupCommands(endpoint.origin)?.start;
        message = start ? '请确认本机引擎已启动（可运行 ' + start + '）。' : '请检查服务地址和网络连接。';
      }
      setBridgeEndpointCheckStatus(statusId, '✗ 服务检测失败。' + message, 'err');
    } finally {
      if (bridgeEndpointChecks.get(key) === check) {
        if (!isCurrent()) setBridgeEndpointCheckStatus(statusId, '', '');
        bridgeEndpointChecks.delete(key);
        setBridgeEndpointCheckBusy(buttonId, false);
      }
    }
  }

  function closeConnectDrawer() {
    setPathEditUnlocked(false);
    setupMaskedPathControl($('cfgRepoRoot'), $('btnToggleRepoMask'));
    setupMaskedPathControl($('cfgBoardPath'), $('btnToggleBoardMask'));
    connectDrawerInitialValues = null;
    const bd = $('edsConnectBackdrop');
    if (bd) {
      if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
        EDS.DialogFocus.close(bd);
      } else {
        closeNativeDialog(bd);
        const prev = connectDrawerPrevFocus;
        connectDrawerPrevFocus = null;
        if (prev && prev.isConnected !== false && typeof prev.focus === 'function') {
          try { prev.focus(); } catch (_e) {}
        }
      }
    }
  }

  async function requestCloseConnectDrawer() {
    const bd = $('edsConnectBackdrop');
    if (!bd || !bd.classList || !bd.classList.contains('open')) return true;
    const confirmBd = $('edsConfirmBackdrop');
    if (connectDiscardPromptOpen || (confirmBd && confirmBd.classList && confirmBd.classList.contains('open'))) return false;
    if (!hasUnsavedConnectDrawerChanges()) {
      closeConnectDrawer();
      return true;
    }
    connectDiscardPromptOpen = true;
    try {
      const ok = await openSettingsConfirmModal({
        title: '放弃未保存的连接设置？',
        message: '当前连接设置中有未保存的修改，关闭后这些更改将会丢失。',
        confirmLabel: '放弃更改',
        cancelLabel: '继续编辑',
      });
      if (ok) {
        closeConnectDrawer();
        return true;
      }
      return false;
    } finally {
      connectDiscardPromptOpen = false;
    }
  }

  async function saveConnectDrawerAndRefresh() {
    const prevRepo = state.vcs.repoRoot;
    const prevBoard = state.vcs.boardPath;
    const prevOwner = state.vcs.owner;
    const nextRepo = $('cfgRepoRoot') ? $('cfgRepoRoot').value.trim() : prevRepo;
    const nextBoard = $('cfgBoardPath') ? $('cfgBoardPath').value.trim() : prevBoard;
    const pathChanged = nextRepo !== prevRepo || nextBoard !== prevBoard;
    if (pathChanged) {
      const ok = await openSettingsConfirmModal({
        title: '确认修改工程路径',
        message: '修改工程目录或板文件将重新载入目标工程，确认继续？',
        confirmLabel: '确认并重载',
        cancelLabel: '取消',
      });
      if (!ok) return;
    }
    const vcsPatch = {};
    if ($('cfgRepoRoot')) vcsPatch.repoRoot = nextRepo;
    if ($('cfgBoardPath')) vcsPatch.boardPath = nextBoard;
    if (Object.keys(vcsPatch).length) AppStore.patchVcs(vcsPatch);
    if (pathChanged && typeof vcsBoardDiffChanged === 'function') vcsBoardDiffChanged();
    if ($('cfgOwner')) {
      const nextOwner = $('cfgOwner').value.trim() || state.defaultOwner || 'human:engineer';
      if (nextOwner !== prevOwner) AppStore.patchUi({ ownerCustomized: true }, { silent: true });
      AppStore.patchVcs({ owner: nextOwner });
    }
    const matchesManaged = Boolean(
      state.vcs.managedRepoRoot &&
      state.vcs.repoRoot === state.vcs.managedRepoRoot &&
      (!state.vcs.managedBoardPath || state.vcs.boardPath === state.vcs.managedBoardPath)
    );
    if (typeof persistVcsInputs === 'function') {
      persistVcsInputs({ explicitOverride: pathChanged && !matchesManaged });
    }
    closeConnectDrawer();
    if (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.refresh === 'function') {
      AppStore.refresh();
    }
    try {
      if (state.vcs.repoRoot && typeof vcsRefreshAll === 'function') {
        await vcsRefreshAll({ silent: false });
      }
      if (pathChanged && state.connected && typeof handleReadCurrentPcb === 'function' && hasEda()) {
        await handleReadCurrentPcb({ auto: false, silent: false, forceRefresh: true });
      }
    } catch (err) {
      showErrorBanner(err, '重载目标工程失败，已保留原状态');
    }
  }

  async function openSettingsDrawer() {
    const connectBd = $('edsConnectBackdrop');
    if (connectBd && connectBd.classList && connectBd.classList.contains('open')) {
      const closed = await requestCloseConnectDrawer();
      if (!closed) return false;
    }
    const bd = $('edsSettingsBackdrop');
    if (!bd) return false;
    if (!bd.classList.contains('open') && typeof document !== 'undefined' && document.activeElement) {
      settingsDrawerPrevFocus = document.activeElement;
    }
    const wmPersisted = readPersistedWatermarkState();
    settingsDrawerDraft = {
      canvasControls: readPersistedCanvasControls(),
      watermark: {
        enabled: wmPersisted.enabled,
        imageEnabled: wmPersisted.imageEnabled,
        zeroWidthEnabled: wmPersisted.zeroWidthEnabled,
        clipboardWatermarkEnabled: wmPersisted.zeroWidthEnabled,
        fields: Object.assign({}, wmPersisted.fields),
      },
    };
    syncWatermarkSettingsUi();
    renderCanvasControlsSettings();
    if (state.connected && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.syncWithBridge === 'function') {
      EpTelemetry.syncWithBridge();
    }
    if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
      EpTelemetry.track('ui.drawer_open', { drawer: 'settings' });
    }
    if ($('cfgThemeMode')) {
      $('cfgThemeMode').value = (typeof currentThemeMode !== 'undefined' && currentThemeMode) ? currentThemeMode : 'auto';
    }
    if ($('cfgPhysicsPanel') && globalThis.PhysicsPanel && typeof globalThis.PhysicsPanel.mode === 'function') {
      $('cfgPhysicsPanel').value = globalThis.PhysicsPanel.mode();
    }
    if ($('cfgAutoAnalyze')) $('cfgAutoAnalyze').checked = Boolean(state.autoAnalyzeOnLoad);
    if ($('cfgAutoHotReload')) $('cfgAutoHotReload').checked = state.autoHotReloadOnConfigChange !== false;
    if ($('cfgBridgeTimeoutSec')) $('cfgBridgeTimeoutSec').value = String(Number(state.bridgeTimeoutSec) || 120);
    if ($('cfgPerfModeEnabled')) $('cfgPerfModeEnabled').checked = Boolean(state.perfModeEnabled);
    if (typeof syncBridgeUrlInputDisplay === 'function') {
      syncBridgeUrlInputDisplay(true);
    } else if ($('cfgTechSummary') && typeof getValidatedBridgeBase === 'function') {
      $('cfgTechSummary').textContent = '引擎地址：' + getValidatedBridgeBase();
    }
    if (typeof renderBuildTrustUi === 'function') {
      renderBuildTrustUi();
    }
    settingsDrawerInitialValues = snapshotSettingsDrawerValues();
    if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
      EDS.DialogFocus.open(bd);
    } else {
      showNativeDialog(bd);
      const firstFocus = $('cfgThemeMode');
      if (firstFocus) firstFocus.focus();
    }
    return true;
  }

  function closeSettingsDrawer() {
    settingsDrawerDraft = null;
    settingsDrawerInitialValues = null;
    const bd = $('edsSettingsBackdrop');
    if (bd) {
      if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
        EDS.DialogFocus.close(bd);
      } else {
        closeNativeDialog(bd);
        const prev = settingsDrawerPrevFocus;
        settingsDrawerPrevFocus = null;
        if (prev && prev.isConnected !== false && typeof prev.focus === 'function') {
          try { prev.focus(); } catch (_e) {}
        }
      }
    }
    syncWatermarkSettingsUi();
  }

  async function requestCloseSettingsDrawer() {
    const bd = $('edsSettingsBackdrop');
    if (!bd || !bd.classList || !bd.classList.contains('open')) return true;
    const confirmBd = $('edsConfirmBackdrop');
    if (settingsDiscardPromptOpen || (confirmBd && confirmBd.classList && confirmBd.classList.contains('open'))) return false;
    if (!hasUnsavedSettingsDrawerChanges()) {
      closeSettingsDrawer();
      return true;
    }
    settingsDiscardPromptOpen = true;
    try {
      const ok = await openSettingsConfirmModal({
        title: '放弃未保存的工作台设置？',
        message: '当前工作台设置中有未保存的修改，关闭后这些更改将会丢失。',
        confirmLabel: '放弃更改',
        cancelLabel: '继续编辑',
      });
      if (ok) {
        closeSettingsDrawer();
        return true;
      }
      return false;
    } finally {
      settingsDiscardPromptOpen = false;
    }
  }

  async function saveSettingsDrawer() {
    const prevPerfMode = Boolean(state.perfModeEnabled);
    const nextPerfMode = $('cfgPerfModeEnabled') ? Boolean($('cfgPerfModeEnabled').checked) : prevPerfMode;
    if (!prevPerfMode && nextPerfMode) {
      const okPerf = await openSettingsConfirmModal({
        title: '开启性能模式警告',
        message: '开启性能模式会造成高 CPU 与高内存占用，确认开启吗？',
        confirmLabel: '确认开启',
        cancelLabel: '取消',
      });
      if (!okPerf) {
        if ($('cfgPerfModeEnabled')) $('cfgPerfModeEnabled').checked = false;
        return;
      }
    }
    if ($('cfgThemeMode') && typeof applyTheme === 'function') {
      const mode = $('cfgThemeMode').value;
      if (mode === 'auto') {
        applyTheme(detectSystemTheme(), 'auto');
        if (typeof refreshHostThemeIfAuto === 'function') refreshHostThemeIfAuto();
      } else {
        applyTheme(mode, 'manual');
      }
    }
    if ($('cfgAutoAnalyze')) {
      AppStore.patchUi({ autoAnalyzeOnLoad: Boolean($('cfgAutoAnalyze').checked) }, { silent: true });
      try {
        window.localStorage.setItem(AUTO_ANALYZE_STORAGE_KEY, state.autoAnalyzeOnLoad ? '1' : '0');
      } catch (_e) {
        // Ignore storage access errors
      }
    }
    if ($('cfgAutoHotReload')) {
      const hotOn = Boolean($('cfgAutoHotReload').checked);
      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.setAutoReload === 'function') {
        EpConfigBus.setAutoReload(hotOn);
      } else {
        AppStore.patchUi({ autoHotReloadOnConfigChange: hotOn }, { silent: true });
      }
    }
    if ($('cfgBridgeTimeoutSec')) {
      const rawSec = Number($('cfgBridgeTimeoutSec').value);
      if (Number.isFinite(rawSec)) {
        const clamped = Math.max(15, Math.min(600, Math.round(rawSec)));
        AppStore.patchUi({ bridgeTimeoutSec: clamped }, { silent: true });
        try {
          window.localStorage.setItem(BRIDGE_TIMEOUT_STORAGE_KEY, String(clamped));
        } catch (_e) {
          // Ignore storage access errors
        }
      }
    }
    if ($('cfgPerfModeEnabled')) {
      AppStore.patchUi({ perfModeEnabled: Boolean(nextPerfMode) }, { silent: true });
      try {
        window.localStorage.setItem(PERF_MODE_STORAGE_KEY, state.perfModeEnabled ? '1' : '0');
      } catch (_e) {
        // Ignore storage access errors
      }
      if (typeof PerformanceGuard !== 'undefined' && PerformanceGuard && typeof PerformanceGuard.syncStatusPill === 'function') {
        PerformanceGuard.syncStatusPill();
      }
    }
    if (settingsDrawerDraft && settingsDrawerDraft.canvasControls && typeof updateCanvasControls === 'function') {
      const nextCanvasControls = normalizeSettingsCanvasControls(settingsDrawerDraft.canvasControls);
      const prevCanvasControls = readPersistedCanvasControls();
      if (JSON.stringify(nextCanvasControls) !== JSON.stringify(prevCanvasControls)) {
        updateCanvasControls(nextCanvasControls, { replace: true });
      }
      syncShortcutsDialogKeys();
    }
    if (settingsDrawerDraft && settingsDrawerDraft.watermark && typeof EpWatermark !== 'undefined' && EpWatermark) {
      const persistedWm = readPersistedWatermarkState();
      if (persistedWm.lockMode === 'unlocked') {
        const nextFields = normalizeWatermarkDraftFields(settingsDrawerDraft.watermark.fields);
        if (JSON.stringify(nextFields) !== JSON.stringify(persistedWm.fields) && typeof EpWatermark.setEncodeFields === 'function') {
          EpWatermark.setEncodeFields(nextFields);
        }
        const nextImgEnabled = Boolean(settingsDrawerDraft.watermark.imageEnabled);
        if (nextImgEnabled !== persistedWm.imageEnabled && typeof EpWatermark.setImageEnabled === 'function') {
          EpWatermark.setImageEnabled(nextImgEnabled);
        }
        const nextZwEnabled = Boolean(settingsDrawerDraft.watermark.zeroWidthEnabled);
        if (nextZwEnabled !== persistedWm.zeroWidthEnabled && typeof EpWatermark.setZeroWidthEnabled === 'function') {
          EpWatermark.setZeroWidthEnabled(nextZwEnabled);
        }
      }
    }
    if ($('cfgPhysicsPanel') && globalThis.PhysicsPanel && typeof globalThis.PhysicsPanel.setMode === 'function') {
      globalThis.PhysicsPanel.setMode($('cfgPhysicsPanel').value);
    }
    closeSettingsDrawer();
    if (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.refresh === 'function') {
      AppStore.refresh();
    }
  }

  function bindRailDragReorder(railNav) {
    if (!railNav || railNav.dataset.edsDragBound === '1') return;
    railNav.dataset.edsDragBound = '1';
    const STORAGE_KEY = 'eprjphys.railOrder';
    const HOLD_MS = 250;
    const MOVE_CANCEL_PX = 6;

    const itemKey = (el) => (el && el.getAttribute('data-ws')) || '';
    const getItems = () => Array.from(railNav.querySelectorAll(':scope > .eds-rail-item[data-ws]'));

    // Restore saved order from localStorage, ignoring stale non-workspace keys and appending any missing core tabs.
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (raw) {
        const saved = JSON.parse(raw);
        if (Array.isArray(saved) && saved.length > 0) {
          const items = getItems();
          const byKey = new Map(items.map((el) => [itemKey(el), el]));
          const ordered = [];
          const seen = new Set();
          for (const k of saved) {
            if (typeof k === 'string' && byKey.has(k) && !seen.has(k)) {
              ordered.push(byKey.get(k));
              seen.add(k);
            }
          }
          for (const el of items) {
            const k = itemKey(el);
            if (!seen.has(k)) ordered.push(el);
          }
          const divider = railNav.querySelector('.eds-rail-divider');
          for (const el of ordered) {
            if (divider) railNav.insertBefore(el, divider);
            else railNav.appendChild(el);
          }
        }
      }
    } catch (_eRestore) {
      // Ignore storage / parse errors
    }

    let holdTimer = null;
    let draggingEl = null;
    let pointerId = null;
    let startX = 0;
    let startY = 0;
    let suppressNextClick = false;
    const indicator = document.createElement('div');
    indicator.className = 'eds-rail-drop-indicator';
    indicator.setAttribute('aria-hidden', 'true');

    function clearHoldTimer() {
      if (holdTimer != null) {
        clearTimeout(holdTimer);
        holdTimer = null;
      }
    }

    function updateDropPosition(clientY) {
      const candidates = getItems().filter((el) => el !== draggingEl);
      if (candidates.length === 0) return;
      let target = candidates[candidates.length - 1];
      let before = false;
      for (const el of candidates) {
        const rect = el.getBoundingClientRect();
        if (clientY < rect.top + rect.height / 2) {
          target = el;
          before = true;
          break;
        }
      }
      if (before) {
        railNav.insertBefore(indicator, target);
      } else {
        railNav.insertBefore(indicator, target.nextSibling);
      }
    }

    function finishDrag(event) {
      if (pointerId == null || (event.pointerId != null && event.pointerId !== pointerId)) return;
      window.removeEventListener('pointermove', onMove, true);
      window.removeEventListener('pointerup', finishDrag, true);
      window.removeEventListener('pointercancel', finishDrag, true);
      window.removeEventListener('blur', finishDrag);
      railNav.removeEventListener('lostpointercapture', finishDrag, true);
      clearHoldTimer();
      const id = pointerId;
      pointerId = null;
      if (!draggingEl) return;
      const el = draggingEl;
      draggingEl = null;
      el.classList.remove('is-dragging');
      if (el.hasPointerCapture?.(id)) el.releasePointerCapture(id);
      if (event.type === 'pointerup' && indicator.parentNode === railNav) {
        railNav.insertBefore(el, indicator);
        const order = getItems().map(itemKey).filter(Boolean);
        try {
          window.localStorage.setItem(STORAGE_KEY, JSON.stringify(order));
        } catch (_eSave) {
          // Ignore storage errors
        }
      }
      if (indicator.parentNode) indicator.parentNode.removeChild(indicator);
    }

    railNav.addEventListener('click', (ev) => {
      if (suppressNextClick && ev.detail !== 0) {
        ev.preventDefault();
        ev.stopPropagation();
        suppressNextClick = false;
      }
    }, true);

    railNav.addEventListener('pointerdown', (ev) => {
      if (ev.button !== 0 || ev.isPrimary === false || pointerId != null) return;
      suppressNextClick = false;
      const btn = ev.target && ev.target.closest ? ev.target.closest('.eds-rail-item[data-ws]') : null;
      if (!btn || btn.parentNode !== railNav) return;
      clearHoldTimer();
      startX = ev.clientX;
      startY = ev.clientY;
      // A press may leave the rail before the long-press timer fires.
      pointerId = ev.pointerId;
      window.addEventListener('pointermove', onMove, true);
      window.addEventListener('pointerup', finishDrag, true);
      window.addEventListener('pointercancel', finishDrag, true);
      window.addEventListener('blur', finishDrag);
      railNav.addEventListener('lostpointercapture', finishDrag, true);
      holdTimer = setTimeout(() => {
        holdTimer = null;
        draggingEl = btn;
        suppressNextClick = true;
        btn.classList.add('is-dragging');
        if (typeof btn.setPointerCapture === 'function') {
          try { btn.setPointerCapture(pointerId); } catch (_) { finishDrag(ev); return; }
        }
        updateDropPosition(startY);
      }, HOLD_MS);
    });

    function onMove(ev) {
      if (ev.pointerId !== pointerId) return;
      if (!(ev.buttons & 1)) return finishDrag(ev);
      if (draggingEl) {
        ev.preventDefault();
        updateDropPosition(ev.clientY);
        return;
      }
      if (holdTimer != null) {
        if (Math.hypot(ev.clientX - startX, ev.clientY - startY) > MOVE_CANCEL_PX) {
          finishDrag(ev);
        }
      }
    }
  }

  function setToolsPopoverOpen(open, opts) {
    const popover = $('edsToolsPopover');
    const btn = $('btnRailTools');
    if (!popover || !btn) return false;
    const next = Boolean(open);
    if (typeof EDS !== 'undefined' && EDS?.MenuButton) {
      if (next) return EDS.MenuButton.open(popover, btn, opts);
      EDS.MenuButton.close(popover, opts);
      return false;
    }
    const wasOpen = !popover.hidden;
    if (wasOpen === next) return wasOpen;
    popover.hidden = !next;
    btn.setAttribute('aria-expanded', next ? 'true' : 'false');
    if (!next && opts && opts.restoreFocus && popover.contains(document.activeElement)) {
      btn.focus({ preventScroll: true });
    }
    return next;
  }

  function isToolsPopoverOpen() {
    const popover = $('edsToolsPopover');
    if (popover && typeof EDS !== 'undefined' && EDS?.MenuButton) {
      return EDS.MenuButton.isOpen(popover);
    }
    return Boolean(popover && !popover.hidden);
  }

  function bindToolsLauncher() {
    const rail = $('edsRail');
    if (rail && !rail.dataset.railViewsBound) {
      rail.dataset.railViewsBound = '1';
      rail.querySelectorAll('.eds-rail-item[data-rail-view]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const viewId = btn.getAttribute('data-rail-view');
          if (viewId) Router.navigate(viewId, { trigger: 'rail' });
        });
      });
    }
    const btn = $('btnRailTools');
    const popover = $('edsToolsPopover');
    if (!btn || !popover) return;
    if (typeof EDS !== 'undefined' && EDS?.MenuButton) {
      EDS.MenuButton.configure(popover, { trigger: btn, visibility: 'hidden' });
      if (!popover.dataset.toolsBound) {
        popover.dataset.toolsBound = '1';
        popover.addEventListener('click', (ev) => {
          const target = ev.target instanceof Element ? ev.target.closest('[data-tool-view]') : null;
          if (!target) return;
          const viewId = target.getAttribute('data-tool-view');
          setToolsPopoverOpen(false);
          if (viewId) Router.navigate(viewId, { trigger: 'tools' });
        });
      }
      return;
    }
    btn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      setToolsPopoverOpen(!isToolsPopoverOpen());
    });
    popover.addEventListener('click', (ev) => {
      const target = ev.target instanceof Element ? ev.target.closest('[data-tool-view]') : null;
      if (!target) return;
      const viewId = target.getAttribute('data-tool-view');
      setToolsPopoverOpen(false);
      if (viewId) Router.navigate(viewId, { trigger: 'tools' });
    });
    document.addEventListener('pointerdown', (ev) => {
      if (!isToolsPopoverOpen()) return;
      const target = ev.target;
      if (target instanceof Node && (popover.contains(target) || btn.contains(target))) return;
      setToolsPopoverOpen(false);
    }, true);
    if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
      Bus.on('navigate', () => {
        if (isToolsPopoverOpen()) setToolsPopoverOpen(false);
      });
    }
  }

  function getActiveHelpWorkspaceId() {
    const rulesModal = $('rulesModalBackdrop');
    if (rulesModal && (rulesModal.open || rulesModal.classList.contains('open') || rulesModal.hasAttribute('open'))) {
      return 'rules';
    }
    if (typeof Router !== 'undefined' && Router && typeof Router.current === 'function') {
      return Router.current() || 'physics';
    }
    return 'physics';
  }

  function openExternalHelpUrl(url) {
    if (typeof EDS !== 'undefined' && EDS?.ExternalLinks && typeof EDS.ExternalLinks.openExternalUrl === 'function') {
      return EDS.ExternalLinks.openExternalUrl(url);
    }
    try {
      const parsed = new URL(String(url || '').trim());
      if (parsed.protocol !== 'https:') return Promise.resolve({ ok: false, opened: false, copied: false });
      const host = parsed.hostname.toLowerCase();
      const allowed = host === 'eprjphys.netlify.app'
        || (host === 'github.com' && (parsed.pathname === '/KrOik/eprjphys' || parsed.pathname.startsWith('/KrOik/eprjphys/')));
      if (!allowed) return Promise.resolve({ ok: false, opened: false, copied: false });
      const win = typeof window !== 'undefined' && typeof window.open === 'function'
        ? window.open(parsed.href, '_blank', 'noopener,noreferrer')
        : null;
      return Promise.resolve({ ok: true, opened: Boolean(win), copied: false, href: parsed.href });
    } catch (_err) {
      return Promise.resolve({ ok: false, opened: false, copied: false });
    }
  }

  function syncHelpMenuWorkspaceItem() {
    const item = $('btnHelpActiveWorkspace');
    const labelEl = $('edsHelpActiveWorkspaceLabel');
    if (!item) return;
    const wsId = getActiveHelpWorkspaceId();
    const guide = (typeof EDS !== 'undefined' && EDS?.ExternalLinks && typeof EDS.ExternalLinks.getWorkspaceGuide === 'function')
      ? EDS.ExternalLinks.getWorkspaceGuide(wsId)
      : { id: 'physics', label: '物理预检与电热分析', url: 'https://eprjphys.netlify.app/physics/heatmap-and-layers.html' };
    const text = '当前工作空间：' + guide.label;
    if (labelEl) labelEl.textContent = text;
    else item.textContent = text;
    item.setAttribute('data-help-url', guide.url);
    item.setAttribute('data-help-workspace', guide.id);
    item.title = text + '（打开在线指南）';
  }

  function setHelpPopoverOpen(open, opts) {
    const popover = $('edsHelpPopover');
    const btn = $('btnOpenHelp');
    if (!popover || !btn) return false;
    const next = Boolean(open);
    if (next) syncHelpMenuWorkspaceItem();
    if (typeof EDS !== 'undefined' && EDS?.MenuButton) {
      if (next) return EDS.MenuButton.open(popover, btn, opts);
      EDS.MenuButton.close(popover, opts);
      return false;
    }
    const wasOpen = !popover.hidden;
    if (wasOpen === next) return wasOpen;
    popover.hidden = !next;
    btn.setAttribute('aria-expanded', next ? 'true' : 'false');
    if (!next && opts && opts.restoreFocus && popover.contains(document.activeElement)) {
      btn.focus({ preventScroll: true });
    }
    return next;
  }

  function isHelpPopoverOpen() {
    const popover = $('edsHelpPopover');
    if (popover && typeof EDS !== 'undefined' && EDS?.MenuButton) {
      return EDS.MenuButton.isOpen(popover);
    }
    return Boolean(popover && !popover.hidden);
  }

  function replayQuickTourFromChrome(trigger) {
    if (typeof Router !== 'undefined' && Router && typeof Router.current === 'function' && Router.current() !== 'physics' && typeof Router.navigate === 'function') {
      Router.navigate('physics', { trigger: trigger || 'help_guide' });
    }
    if (typeof showPhysicsGuide === 'function') {
      showPhysicsGuide(true);
    }
  }

  function bindHelpMenu() {
    const btn = $('btnOpenHelp');
    const popover = $('edsHelpPopover');
    if (!btn || !popover) return;
    syncHelpMenuWorkspaceItem();
    const handleMenuClick = (ev) => {
      const target = ev.target instanceof Element ? ev.target.closest('[role="menuitem"]') : null;
      if (!target || !popover.contains(target)) return;
      const action = target.getAttribute('data-help-action') || '';
      const url = target.getAttribute('data-help-url') || '';
      setHelpPopoverOpen(false);
      if (action === 'shortcuts') {
        openShortcutsDialog();
        return;
      }
      if (action === 'replay_guide') {
        replayQuickTourFromChrome('help_menu');
        return;
      }
      if (url) {
        void openExternalHelpUrl(url);
      }
    };
    if (typeof EDS !== 'undefined' && EDS?.MenuButton) {
      EDS.MenuButton.configure(popover, {
        trigger: btn,
        visibility: 'hidden',
        onOpen: () => syncHelpMenuWorkspaceItem(),
      });
      if (!popover.dataset.helpBound) {
        popover.dataset.helpBound = '1';
        popover.addEventListener('click', handleMenuClick);
      }
    } else if (!popover.dataset.helpBound) {
      popover.dataset.helpBound = '1';
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        setHelpPopoverOpen(!isHelpPopoverOpen());
      });
      popover.addEventListener('click', handleMenuClick);
      document.addEventListener('pointerdown', (ev) => {
        if (!isHelpPopoverOpen()) return;
        const target = ev.target;
        if (target instanceof Node && (popover.contains(target) || btn.contains(target))) return;
        setHelpPopoverOpen(false);
      }, true);
    }
    if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
      Bus.on('navigate', () => {
        syncHelpMenuWorkspaceItem();
        if (isHelpPopoverOpen()) setHelpPopoverOpen(false);
      });
    }
  }

  function bindShellChrome() {
    bindReturnToPcb();
    bindToolsLauncher();
    bindHelpMenu();
    // Rail workspace navigation
    const rail = $('edsRail');
    if (rail) {
      const railNav = rail.querySelector('.eds-rail-nav');
      if (railNav) bindRailDragReorder(railNav);
      rail.querySelectorAll('.eds-rail-item[data-ws]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const ws = btn.getAttribute('data-ws');
          if (ws) Router.navigate(ws, { trigger: 'rail' });
        });
      });
    }

    // If the plugin window is collapsed/hidden and still somehow holds focus,
    // immediately return focus to the host EDA canvas and forward Escape so
    // canvas cancel actions never get trapped by the minimized iframe.
    document.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape' && isPanelCollapsed()) {
        ev.preventDefault();
        ev.stopPropagation();
        releaseFocusToHostCanvas({ forwardEscape: true });
      }
    }, true);

    document.addEventListener('visibilitychange', syncPanelCollapsedFocusState);
    window.addEventListener('pagehide', () => {
      releaseFocusToHostCanvas();
    });
    window.addEventListener('focus', syncPanelCollapsedFocusState);
    document.addEventListener('pointerdown', (event) => {
      if (panelFoldedState) syncPanelCollapsedFocusState(event);
    }, true);

    // Esc closes modals / drawers / tools popover cleanly without trapping host canvas focus;
    // Alt+1..5 switches core workspaces, Alt+6..9 opens full-width utilities via Router.
    const SHORTCUT_TOOL_VIEWS = ['gnd_return', 'topology', 'silkscreen', 'filter'];
    document.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') {
        if (ev.defaultPrevented) return;
        const confirmBd = $('edsConfirmBackdrop');
        if (confirmBd && confirmBd.classList.contains('open')) {
          ev.preventDefault();
          closeSettingsConfirmModal(false);
          return;
        }
        if (isShortcutsDialogOpen()) {
          ev.preventDefault();
          closeShortcutsDialog();
          return;
        }
        const backdrop = $('edsConnectBackdrop');
        if (backdrop && backdrop.classList.contains('open')) {
          ev.preventDefault();
          void requestCloseConnectDrawer();
          return;
        }
        const settingsBd = $('edsSettingsBackdrop');
        if (settingsBd && settingsBd.classList.contains('open')) {
          ev.preventDefault();
          void requestCloseSettingsDrawer();
          return;
        }
        if (isHelpPopoverOpen()) {
          ev.preventDefault();
          setHelpPopoverOpen(false, { restoreFocus: true });
          return;
        }
        if (isToolsPopoverOpen()) {
          ev.preventDefault();
          setToolsPopoverOpen(false, { restoreFocus: true });
        }
        return;
      }
      if (isShortcutsToggleKey(ev)) {
        ev.preventDefault();
        toggleShortcutsDialog();
        return;
      }
      if (!ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
      if (ev.isComposing || ev.defaultPrevented || isEditableShortcutTarget(ev.target)) return;
      const m = /^Digit([1-9])$/.exec(ev.code || '');
      if (!m) return;
      const idx = Number(m[1]) - 1;
      if (idx < WS_ORDER.length) {
        ev.preventDefault();
        Router.navigate(WS_ORDER[idx], { trigger: 'shortcut' });
      } else {
        const toolView = SHORTCUT_TOOL_VIEWS[idx - WS_ORDER.length];
        if (toolView && Router.isFullWidth(toolView)) {
          ev.preventDefault();
          Router.navigate(toolView, { trigger: 'shortcut' });
        }
      }
    });

    // Inspector collapse / expand
    if ($('btnInspectorCollapse')) {
      $('btnInspectorCollapse').addEventListener('click', () => {
        setInspectorCollapsed(true);
        $('btnInspectorExpand')?.focus({ preventScroll: true });
      });
    }
    if ($('btnInspectorExpand')) {
      $('btnInspectorExpand').addEventListener('click', () => {
        setInspectorCollapsed(false);
        $('btnInspectorCollapse')?.focus({ preventScroll: true });
      });
    }

    $('edsMainCol').addEventListener('click', (event) => {
      if (isInspectorNarrowViewport() && !$('edsInspector').classList.contains('collapsed') &&
          event.target instanceof Element && !event.target.closest('button, input, select, textarea, a, label, canvas, [role="button"]')) {
        setInspectorCollapsed(true);
      }
    });

    // Connect Project drawer triggers & inline stale Re-sync action
    if ($('btnCtxResync')) {
      $('btnCtxResync').addEventListener('click', () => {
        if (state.txRunning) return;
        if (typeof handleReadCurrentPcb === 'function') {
          handleReadCurrentPcb({ autoAnalyze: Boolean(state.analysis), forceRefresh: true });
        }
      });
    }
    if ($('btnCloseConfirmModal')) $('btnCloseConfirmModal').addEventListener('click', () => closeSettingsConfirmModal(false));
    if ($('btnConfirmCancel')) $('btnConfirmCancel').addEventListener('click', () => closeSettingsConfirmModal(false));
    if ($('btnConfirmOk')) $('btnConfirmOk').addEventListener('click', () => closeSettingsConfirmModal(true));
    if ($('edsConfirmInput')) {
      $('edsConfirmInput').addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' && !ev.isComposing) {
          ev.preventDefault();
          closeSettingsConfirmModal(true);
        }
      });
    }
    if ($('edsConfirmBackdrop')) {
      if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
        EDS.DialogFocus.configure($('edsConfirmBackdrop'), 'btnConfirmCancel', null, () => closeSettingsConfirmModal(false), { visibility: 'class' });
      }
      $('edsConfirmBackdrop').addEventListener('click', (ev) => {
        if (ev.target === $('edsConfirmBackdrop')) closeSettingsConfirmModal(false);
      });
      $('edsConfirmBackdrop').addEventListener('cancel', (ev) => {
        ev.preventDefault();
        closeSettingsConfirmModal(false);
      });
    }

    Bus.on('watermark:config', syncWatermarkSettingsUi);
    if ($('cfgWatermarkImageEnabled')) {
      $('cfgWatermarkImageEnabled').addEventListener('change', (ev) => {
        if (readPersistedWatermarkState().lockMode !== 'unlocked') {
          syncWatermarkSettingsUi();
          return;
        }
        if (ev.currentTarget instanceof HTMLInputElement) {
          const draft = ensureSettingsDrawerDraft();
          draft.watermark.imageEnabled = Boolean(ev.currentTarget.checked);
          draft.watermark.enabled = Boolean(draft.watermark.imageEnabled || draft.watermark.zeroWidthEnabled);
        }
        syncWatermarkSettingsUi();
      });
    }
    if ($('cfgWatermarkZeroWidthEnabled')) {
      $('cfgWatermarkZeroWidthEnabled').addEventListener('change', (ev) => {
        if (readPersistedWatermarkState().lockMode !== 'unlocked') {
          syncWatermarkSettingsUi();
          return;
        }
        if (ev.currentTarget instanceof HTMLInputElement) {
          const draft = ensureSettingsDrawerDraft();
          draft.watermark.zeroWidthEnabled = Boolean(ev.currentTarget.checked);
          draft.watermark.clipboardWatermarkEnabled = draft.watermark.zeroWidthEnabled;
          draft.watermark.enabled = Boolean(draft.watermark.imageEnabled || draft.watermark.zeroWidthEnabled);
        }
        syncWatermarkSettingsUi();
      });
    }
    WATERMARK_FIELD_MAP.forEach(([elId, key]) => {
      const inp = /** @type {HTMLInputElement | null} */ ($(elId));
      if (!inp) return;
      const updateFieldDraft = () => {
        if (readPersistedWatermarkState().lockMode !== 'unlocked') return;
        const draft = ensureSettingsDrawerDraft();
        draft.watermark.fields[key] = inp.value;
      };
      inp.addEventListener('input', updateFieldDraft);
      inp.addEventListener('change', updateFieldDraft);
    });

    $('btnClearVault').addEventListener('click', async function () {
      const ok = await openSettingsConfirmModal({
        title: '清理本地缓存',
        message: '清理后需要重新同步与计算。本地版本历史和工作文件会保留。',
        confirmLabel: '确认清理',
        cancelLabel: '取消',
      });
      if (!ok) return;
      this.disabled = true;
      AppStore.patchUi({ clearingVault: true }, { silent: true });
      try {
        const clearBoards = $('cfgClearBoards') ? Boolean($('cfgClearBoards').checked) : true;
        const clearWorkspaces = Boolean($('cfgClearWorkspaces')?.checked);
        const clearResp = await bridgeRequest('/api/v1/cache/clear', 'POST', {
          clear_boards: clearBoards,
          clear_workspaces: clearWorkspaces,
        });
        if (typeof updateServerCacheInfo === 'function') updateServerCacheInfo(clearResp);
        clearEngineBoardState();
        closeSettingsDrawer();
        showBanner('已清理本地缓存，保留版本历史和工作文件。', 'info');
      } catch (err) {
        showErrorBanner(err, '清理本地缓存失败');
      } finally {
        AppStore.patchUi({ clearingVault: false }, { silent: true });
        this.disabled = false;
      }
    });
    setupMaskedPathControl($('cfgRepoRoot'), $('btnToggleRepoMask'));
    setupMaskedPathControl($('cfgBoardPath'), $('btnToggleBoardMask'));
    setPathEditUnlocked(false);
    if ($('btnTogglePathLock')) {
      $('btnTogglePathLock').addEventListener('click', () => {
        setPathEditUnlocked(!pathEditUnlocked);
      });
    }
    const restoreDefaultPaths = async (field) => {
      if (field === 'repo' && $('cfgRepoRoot')) {
        $('cfgRepoRoot').value = state.vcs.managedRepoRoot || '';
      } else if (field === 'board' && $('cfgBoardPath')) {
        $('cfgBoardPath').value = state.vcs.managedBoardPath || state.filename || '';
      } else {
        if ($('cfgRepoRoot')) $('cfgRepoRoot').value = state.vcs.managedRepoRoot || '';
        if ($('cfgBoardPath')) $('cfgBoardPath').value = state.vcs.managedBoardPath || state.filename || '';
        setPathEditUnlocked(false);
        if (typeof restoreAutoWorkspace === 'function' && state.vcs.managedRepoRoot) {
          await restoreAutoWorkspace();
        }
      }
      showBanner('已恢复默认自动绑定路径。', 'info');
    };
    if ($('btnResetPathDefault')) $('btnResetPathDefault').addEventListener('click', () => restoreDefaultPaths('all'));
    if ($('btnResetRepoPath')) $('btnResetRepoPath').addEventListener('click', () => restoreDefaultPaths('repo'));
    if ($('btnResetBoardPath')) $('btnResetBoardPath').addEventListener('click', () => restoreDefaultPaths('board'));
    syncWatermarkSettingsUi();
    if ($('ctxProjectBtn')) $('ctxProjectBtn').addEventListener('click', () => { void openConnectDrawer(); });
    if ($('btnOpenShortcuts')) $('btnOpenShortcuts').addEventListener('click', toggleShortcutsDialog);
    if ($('btnCloseShortcutsDialog')) $('btnCloseShortcutsDialog').addEventListener('click', closeShortcutsDialog);
    if ($('btnDismissShortcutsDialog')) $('btnDismissShortcutsDialog').addEventListener('click', closeShortcutsDialog);
    if ($('btnShortcutsReplayGuide')) {
      $('btnShortcutsReplayGuide').addEventListener('click', () => {
        closeShortcutsDialog();
        replayQuickTourFromChrome('shortcuts_guide');
      });
    }
    if ($('edsShortcutsDialog')) {
      const shortcutsDlg = $('edsShortcutsDialog');
      if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
        EDS.DialogFocus.configure(shortcutsDlg, 'btnDismissShortcutsDialog', 'btnOpenShortcuts', closeShortcutsDialog, { visibility: 'class' });
      }
      shortcutsDlg.addEventListener('click', (ev) => {
        const extLink = ev.target instanceof Element ? ev.target.closest('a[data-ext-url]') : null;
        if (extLink) {
          ev.preventDefault();
          const url = extLink.getAttribute('data-ext-url') || extLink.getAttribute('href') || '';
          if (url) void openExternalHelpUrl(url);
          return;
        }
        if (ev.target === shortcutsDlg) closeShortcutsDialog();
      });
      shortcutsDlg.addEventListener('cancel', (ev) => {
        ev.preventDefault();
        closeShortcutsDialog();
      });
      shortcutsDlg.addEventListener('keydown', (ev) => {
        if (isShortcutsToggleKey(ev)) {
          ev.preventDefault();
          closeShortcutsDialog();
        }
      });
    }
    if ($('edsShortcutsSingleCharToggle')) {
      $('edsShortcutsSingleCharToggle').addEventListener('change', (ev) => {
        const chk = /** @type {HTMLInputElement} */ (ev.currentTarget);
        const enabled = Boolean(chk && chk.checked);
        if (typeof updateCanvasControls === 'function') {
          updateCanvasControls({ singleCharShortcutsEnabled: enabled });
        }
        if (settingsDrawerDraft && settingsDrawerDraft.canvasControls) {
          settingsDrawerDraft.canvasControls.singleCharShortcutsEnabled = enabled;
          const settingsChk = /** @type {HTMLInputElement | null} */ ($('cfgSingleCharShortcuts'));
          if (settingsChk) settingsChk.checked = enabled;
        }
        syncShortcutsDialogKeys();
      });
    }
    if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
      Bus.on('canvas-controls-changed', () => {
        syncShortcutsDialogKeys();
      });
    }
    if ($('btnOpenSettings')) $('btnOpenSettings').addEventListener('click', () => { void openSettingsDrawer(); });
    if ($('btnEditEngineEndpoint')) {
      $('btnEditEngineEndpoint').addEventListener('click', () => {
        const openEngine = () => {
          if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.open === 'function') {
            EngineController.open({ focusEndpoint: true });
          }
        };
        if (hasUnsavedConnectDrawerChanges()) {
          void requestCloseConnectDrawer().then((closed) => {
            if (closed) openEngine();
          });
          return;
        }
        closeConnectDrawer();
        openEngine();
      });
    }
    if ($('btnOpenEngineDrawer')) {
      $('btnOpenEngineDrawer').addEventListener('click', async () => {
        const closed = await requestCloseConnectDrawer();
        if (!closed) return;
        if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.open === 'function') {
          await EngineController.open();
        }
      });
    }
    if ($('btnCloseConnectDrawer')) $('btnCloseConnectDrawer').addEventListener('click', () => { void requestCloseConnectDrawer(); });
    if ($('btnCancelConnectDrawer')) $('btnCancelConnectDrawer').addEventListener('click', () => { void requestCloseConnectDrawer(); });
    if ($('edsConnectBackdrop')) {
      if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
        EDS.DialogFocus.configure($('edsConnectBackdrop'), 'cfgOwner', 'ctxProjectBtn', () => { void requestCloseConnectDrawer(); }, { visibility: 'class' });
      }
      $('edsConnectBackdrop').addEventListener('click', (ev) => {
        if (ev.target === $('edsConnectBackdrop')) void requestCloseConnectDrawer();
      });
      $('edsConnectBackdrop').addEventListener('cancel', (ev) => {
        ev.preventDefault();
        void requestCloseConnectDrawer();
      });
    }
    if ($('btnResetCanvasControls')) {
      $('btnResetCanvasControls').addEventListener('click', () => {
        const draft = ensureSettingsDrawerDraft();
        draft.canvasControls = getDefaultSettingsCanvasControls();
        renderCanvasControlsSettings();
        showBanner('已恢复默认画布交互与快捷键绑定，点击“保存设置”后生效。', 'info');
      });
    }
    if (!(typeof EDS !== 'undefined' && EDS?.DialogFocus)) {
      document.addEventListener('keydown', (ev) => {
        if (ev.key !== 'Escape' || ev.defaultPrevented) return;
        const bd = $('edsConnectBackdrop');
        const confirmBd = $('edsConfirmBackdrop');
        if (confirmBd && confirmBd.classList.contains('open')) return;
        if (bd && bd.classList.contains('open')) {
          ev.preventDefault();
          ev.stopPropagation();
          void requestCloseConnectDrawer();
        }
      });
    }
    if ($('btnSaveConnectDrawer')) {
      $('btnSaveConnectDrawer').addEventListener('click', saveConnectDrawerAndRefresh);
    }
    if ($('btnCloseSettingsDrawer')) $('btnCloseSettingsDrawer').addEventListener('click', () => { void requestCloseSettingsDrawer(); });
    if ($('btnCancelSettingsDrawer')) $('btnCancelSettingsDrawer').addEventListener('click', () => { void requestCloseSettingsDrawer(); });
    if ($('edsSettingsBackdrop')) {
      if (typeof EDS !== 'undefined' && EDS?.DialogFocus) {
        EDS.DialogFocus.configure($('edsSettingsBackdrop'), 'cfgThemeMode', 'btnOpenSettings', () => { void requestCloseSettingsDrawer(); }, { visibility: 'class' });
      }
      $('edsSettingsBackdrop').addEventListener('click', (ev) => {
        if (ev.target === $('edsSettingsBackdrop')) void requestCloseSettingsDrawer();
      });
      $('edsSettingsBackdrop').addEventListener('cancel', (ev) => {
        ev.preventDefault();
        void requestCloseSettingsDrawer();
      });
    }
    if ($('btnSaveSettingsDrawer')) {
      $('btnSaveSettingsDrawer').addEventListener('click', saveSettingsDrawer);
    }
    if ($('btnRestoreAutoWorkspace')) {
      $('btnRestoreAutoWorkspace').addEventListener('click', async () => {
        closeConnectDrawer();
        if (typeof restoreAutoWorkspace === 'function') {
          await restoreAutoWorkspace();
        }
      });
    }
    if ($('btnDrawerInitRepo')) {
      $('btnDrawerInitRepo').addEventListener('click', async () => {
        const initPatch = {};
        if ($('cfgRepoRoot')) initPatch.repoRoot = $('cfgRepoRoot').value.trim();
        if ($('cfgBoardPath')) initPatch.boardPath = $('cfgBoardPath').value.trim();
        if ($('cfgOwner')) initPatch.owner = $('cfgOwner').value.trim() || 'human:engineer';
        if (Object.keys(initPatch).length) AppStore.patchVcs(initPatch);
        persistVcsInputs();
        closeConnectDrawer();
        await vcsInitRepo();
      });
    }

    // Live ContextBar + Inspector + Toolbar reactivity
    Bus.on('context', (ctx) => {
      renderContextBar(ctx);
      Router.updateToolbar();
      Router.updateBadges();
      Router.renderInspector();
    });
    Bus.on('select', () => {
      Router.renderInspector();
    });

    // Global UI Zoom (75%..130%, persisted in localStorage) + ResizeObserver canvas sync
    const UI_SCALE_KEY = 'eprjphys.uiScale';
    const UI_SCALE_MIN = 75;
    const UI_SCALE_MAX = 130;
    const UI_SCALE_STEP = 5;
    let resizeRafId = null;

    function triggerActiveCanvasRedraw() {
      if (resizeRafId != null) return;
      resizeRafId = requestAnimationFrame(() => {
        resizeRafId = null;
        if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
        if (typeof TopologyWorkbench !== 'undefined' && TopologyWorkbench && typeof TopologyWorkbench.isOpen === 'function' && TopologyWorkbench.isOpen() && typeof TopologyWorkbench.redraw === 'function') {
          TopologyWorkbench.redraw();
        }
        if (typeof SilkscreenWorkbench !== 'undefined' && SilkscreenWorkbench && typeof SilkscreenWorkbench.isOpen === 'function' && SilkscreenWorkbench.isOpen() && typeof SilkscreenWorkbench.redraw === 'function') {
          SilkscreenWorkbench.redraw();
        }
        if (typeof GndWorkbench !== 'undefined' && GndWorkbench && typeof GndWorkbench.isOpen === 'function' && GndWorkbench.isOpen() && typeof GndWorkbench.renderFieldCanvas === 'function') {
          GndWorkbench.renderFieldCanvas();
        }
      });
    }

    function applyUiScale(nextPct, persist) {
      const clamped = Math.max(UI_SCALE_MIN, Math.min(UI_SCALE_MAX, Math.round(Number(nextPct) || 100)));
      uiScalePct = clamped;
      const scale = clamped / 100;
      if (typeof document !== 'undefined' && document.documentElement) {
        document.documentElement.style.setProperty('--eds-ui-scale', String(scale));
      }
      const appEl = $('edsApp');
      if (appEl) {
        appEl.style.zoom = '';
        if (scale !== 1) {
          appEl.style.transform = 'scale(' + scale + ')';
          appEl.style.transformOrigin = '0 0';
          appEl.style.width = (100 / scale) + 'vw';
          appEl.style.height = (100 / scale) + 'vh';
        } else {
          appEl.style.transform = '';
          appEl.style.transformOrigin = '';
          appEl.style.width = '';
          appEl.style.height = '';
        }
      }
      if ($('btnUiZoomReset')) {
        $('btnUiZoomReset').textContent = clamped + '%';
        $('btnUiZoomReset').setAttribute('aria-label', clamped + '% 重置界面缩放');
      }
      if ($('btnUiZoomOut')) $('btnUiZoomOut').disabled = clamped <= UI_SCALE_MIN;
      if ($('btnUiZoomIn')) $('btnUiZoomIn').disabled = clamped >= UI_SCALE_MAX;
      if (persist !== false) {
        try {
          window.localStorage.setItem(UI_SCALE_KEY, String(clamped));
        } catch (_eScale) {
          // Ignore storage errors
        }
      }
      if (typeof EDS !== 'undefined' && EDS && typeof EDS.hideResultHover === 'function') {
        EDS.hideResultHover();
      }
      if (typeof Bus !== 'undefined' && Bus && typeof Bus.emit === 'function') {
        Bus.emit('ui:scale', { pct: clamped, scale });
      }
      syncInspectorCollapseState();
      triggerActiveCanvasRedraw();
    }

    try {
      const savedScale = Number(window.localStorage.getItem(UI_SCALE_KEY));
      if (Number.isFinite(savedScale) && savedScale >= UI_SCALE_MIN && savedScale <= UI_SCALE_MAX) {
        uiScalePct = Math.round(savedScale);
      }
    } catch (_eScaleInit) {
      // Ignore
    }
    applyUiScale(uiScalePct, false);

    if ($('btnUiZoomOut')) $('btnUiZoomOut').addEventListener('click', () => applyUiScale(uiScalePct - UI_SCALE_STEP, true));
    if ($('btnUiZoomIn')) $('btnUiZoomIn').addEventListener('click', () => applyUiScale(uiScalePct + UI_SCALE_STEP, true));
    if ($('btnUiZoomReset')) $('btnUiZoomReset').addEventListener('click', () => applyUiScale(100, true));

    document.addEventListener('keydown', (ev) => {
      if (!(ev.ctrlKey || ev.metaKey) || ev.altKey) return;
      const ae = document.activeElement;
      if (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA' || ae.tagName === 'SELECT' || (ae instanceof HTMLElement && ae.isContentEditable))) {
        return;
      }
      if (ev.key === '=' || ev.key === '+') {
        ev.preventDefault();
        applyUiScale(uiScalePct + UI_SCALE_STEP, true);
      } else if (ev.key === '-') {
        ev.preventDefault();
        applyUiScale(uiScalePct - UI_SCALE_STEP, true);
      } else if (ev.key === '0') {
        ev.preventDefault();
        applyUiScale(100, true);
      }
    });

    if (typeof ResizeObserver !== 'undefined' && $('edsApp')) {
      try {
        const appRo = new ResizeObserver(() => {
          syncInspectorCollapseState();
          triggerActiveCanvasRedraw();
        });
        appRo.observe($('edsApp'));
      } catch (_eRo) {
        // Ignore
      }
    }

    // Global hover-to-reveal full text on any visually truncated leaf element
    const appRoot = $('edsApp');
    if (appRoot && appRoot.dataset.edsTruncTooltipBound !== '1') {
      appRoot.dataset.edsTruncTooltipBound = '1';
      const TRUNC_TAGS = new Set(['BUTTON', 'LABEL', 'SPAN', 'DIV', 'TD', 'TH', 'DT', 'DD', 'P', 'H1', 'H2', 'H3']);
      appRoot.addEventListener('mouseover', (ev) => {
        const el = ev.target;
        if (!(el instanceof HTMLElement) || !TRUNC_TAGS.has(el.tagName)) return;
        if (el.childElementCount !== 0) return;
        if (el.scrollWidth > el.clientWidth + 1) {
          const txt = (el.textContent || '').trim();
          if (txt && !el.getAttribute('title')) {
            el.setAttribute('title', txt);
            el.dataset.edsAutoTitle = '1';
          }
        } else if (el.dataset.edsAutoTitle === '1') {
          el.removeAttribute('title');
          delete el.dataset.edsAutoTitle;
        }
      });
    }

    window.addEventListener('resize', () => {
      syncPanelCollapsedFocusState();
      syncInspectorCollapseState();
      triggerActiveCanvasRedraw();
    });
    syncInspectorCollapseState();
  }
