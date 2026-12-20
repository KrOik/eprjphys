  // ===== EDS Shell Chrome: ContextBar, Inspector Collapse/Auto-Collapse, Connect Project Drawer =====
  const INSPECTOR_COLLAPSE_BREAKPOINT = 960;
  const PANEL_COLLAPSE_MIN_PX = 80;
  let inspectorUserCollapsed = null; // null = auto by width; true/false = explicit user choice
  let panelFoldedState = false;
  let wasPanelCollapsed = false;

  function findHostCanvasFocusTarget(hostDoc, excludeRoot) {
    if (!hostDoc || typeof hostDoc.querySelectorAll !== 'function') return null;
    let canvases;
    try {
      canvases = hostDoc.querySelectorAll('canvas');
    } catch (_e) {
      return null;
    }
    let bestCanvas = null;
    let bestArea = 0;
    for (let i = 0; i < canvases.length; i += 1) {
      const c = canvases[i];
      if (!c || (excludeRoot && typeof excludeRoot.contains === 'function' && excludeRoot.contains(c))) {
        continue;
      }
      let rect;
      try {
        rect = c.getBoundingClientRect();
      } catch (_eRect) {
        continue;
      }
      if (!rect || rect.width < 120 || rect.height < 120) continue;
      const area = rect.width * rect.height;
      if (area > bestArea) {
        bestArea = area;
        bestCanvas = c;
      }
    }
    if (!bestCanvas) return null;
    if (
      (typeof bestCanvas.hasAttribute === 'function' && bestCanvas.hasAttribute('tabindex')) ||
      bestCanvas.tabIndex >= 0
    ) {
      return bestCanvas;
    }
    if (typeof bestCanvas.closest === 'function') {
      const focusableAncestor = bestCanvas.closest('[tabindex]');
      if (
        focusableAncestor &&
        focusableAncestor !== hostDoc.body &&
        focusableAncestor !== hostDoc.documentElement &&
        (!excludeRoot || typeof excludeRoot.contains !== 'function' || !excludeRoot.contains(focusableAncestor))
      ) {
        return focusableAncestor;
      }
    }
    return bestCanvas;
  }

  function isFrameContainerCollapsed() {
    try {
      const parentWin = window.parent && window.parent !== window ? window.parent : null;
      const frameEl = window.frameElement;
      if (!parentWin || !frameEl) return false;
      let cur = frameEl;
      for (let depth = 0; cur && depth < 5; depth += 1) {
        if (cur.tagName === 'BODY' || cur.tagName === 'HTML') break;
        if (typeof parentWin.getComputedStyle === 'function') {
          const cs = parentWin.getComputedStyle(cur);
          if (cs && (cs.display === 'none' || cs.visibility === 'hidden' || cs.opacity === '0')) {
            return true;
          }
        }
        if (typeof cur.getBoundingClientRect === 'function') {
          const rect = cur.getBoundingClientRect();
          if (rect && (rect.width < PANEL_COLLAPSE_MIN_PX || rect.height < PANEL_COLLAPSE_MIN_PX)) {
            return true;
          }
        }
        cur = cur.parentElement;
      }
    } catch (_eCrossOrigin) {
      // Cross-origin parent frame; fall back to local viewport/visibility checks
    }
    return false;
  }

  function isPanelCollapsed() {
    if (panelFoldedState) return true;
    if (typeof document !== 'undefined' && document.hidden) return true;
    if (
      typeof window !== 'undefined' &&
      ((Number.isFinite(window.innerHeight) && window.innerHeight < PANEL_COLLAPSE_MIN_PX) ||
        (Number.isFinite(window.innerWidth) && window.innerWidth < PANEL_COLLAPSE_MIN_PX))
    ) {
      return true;
    }
    return isFrameContainerCollapsed();
  }

  function markPanelExpanded() {
    panelFoldedState = false;
    wasPanelCollapsed = false;
    try {
      localStorage.removeItem('eprjphys_panel_folded');
    } catch (_eStorage) {
      // Ignore storage errors
    }
  }

  function dispatchEscapeToHost(hostWin, hostDoc, targetEl) {
    const dispatchTarget = targetEl || (hostDoc && (hostDoc.activeElement || hostDoc.body)) || hostWin;
    if (!dispatchTarget || typeof dispatchTarget.dispatchEvent !== 'function') return false;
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
      try {
        Object.defineProperty(synthetic, 'keyCode', { value: 27 });
        Object.defineProperty(synthetic, 'which', { value: 27 });
      } catch (_eDef) {
        // Ignore non-configurable keyCode/which
      }
      dispatchTarget.dispatchEvent(synthetic);
    }
    return true;
  }

  function releaseFocusToHostCanvas(opts) {
    const options = opts || {};
    try {
      if (document.activeElement && typeof document.activeElement.blur === 'function') {
        document.activeElement.blur();
      }
    } catch (_eBlurSelf) {
      // Ignore
    }
    try {
      if (typeof window.blur === 'function') {
        window.blur();
      }
    } catch (_eWinBlur) {
      // Ignore
    }
    const parentWin = window.parent && window.parent !== window ? window.parent : null;
    if (!parentWin) return false;

    let parentDoc = null;
    let canvasTarget = null;
    try {
      parentDoc = parentWin.document;
      const frameEl = window.frameElement || null;
      const excludeRoot =
        frameEl && typeof frameEl.closest === 'function'
          ? (frameEl.closest('[role="dialog"], .dialog, .modal, .window, .iframe-window, .eda-dialog') ||
            frameEl.parentElement)
          : frameEl;
      if (parentDoc) {
        const ae = parentDoc.activeElement;
        const focusInPlugin =
          Boolean(ae && frameEl && ae === frameEl) ||
          Boolean(ae && excludeRoot && typeof excludeRoot.contains === 'function' && excludeRoot.contains(ae));
        if (
          ae &&
          ae !== parentDoc.body &&
          ae !== parentDoc.documentElement &&
          (focusInPlugin || options.forceBlurHost) &&
          typeof ae.blur === 'function'
        ) {
          ae.blur();
        }
        canvasTarget = findHostCanvasFocusTarget(parentDoc, excludeRoot);
        if (canvasTarget && typeof canvasTarget.focus === 'function') {
          canvasTarget.focus({ preventScroll: true });
        }
      }
    } catch (_eParentDom) {
      // Cross-origin parent frame; still attempt parentWin.focus() below
    }

    try {
      if (typeof parentWin.focus === 'function') {
        parentWin.focus();
      }
    } catch (_eParentFocus) {
      // Ignore
    }

    if (options.forwardEscape) {
      try {
        dispatchEscapeToHost(parentWin, parentDoc, canvasTarget);
      } catch (_eForwardEsc) {
        // Ignore cross-origin dispatch failure
      }
    }
    return true;
  }

  function scheduleReleaseFocusToHostCanvas(opts) {
    releaseFocusToHostCanvas(opts);
    if (typeof setTimeout === 'function') {
      setTimeout(() => {
        if (isPanelCollapsed()) releaseFocusToHostCanvas({ forceBlurHost: true });
      }, 0);
      setTimeout(() => {
        if (isPanelCollapsed()) releaseFocusToHostCanvas({ forceBlurHost: true });
      }, 60);
    }
  }

  function syncPanelCollapsedFocusState() {
    const collapsed = isPanelCollapsed();
    if (collapsed && !wasPanelCollapsed) {
      wasPanelCollapsed = true;
      scheduleReleaseFocusToHostCanvas({ forceBlurHost: true });
    } else if (!collapsed) {
      wasPanelCollapsed = false;
      if (panelFoldedState) {
        markPanelExpanded();
      }
    }
  }

  async function foldWorkbenchToPcb(toastMessage) {
    const PANEL_ID = 'eprjphys_main_panel';
    if (!hasEda() || !eda.sys_IFrame) {
      if (toastMessage) showBanner(toastMessage, 'info');
      return false;
    }
    try {
      if (document.activeElement && typeof document.activeElement.blur === 'function') {
        document.activeElement.blur();
      }
    } catch (_ePreBlur) {
      // Ignore
    }
    let folded = false;
    let hiddenViaHide = false;
    if (typeof eda.sys_IFrame.hideIFrame === 'function') {
      try {
        folded = Boolean(await eda.sys_IFrame.hideIFrame(PANEL_ID));
        if (!folded) {
          folded = Boolean(await eda.sys_IFrame.hideIFrame());
        }
        hiddenViaHide = folded;
      } catch (_eHide) {
        folded = false;
        hiddenViaHide = false;
      }
    }
    panelFoldedState = hiddenViaHide;
    try {
      if (hiddenViaHide) localStorage.setItem('eprjphys_panel_folded', '1');
      else localStorage.removeItem('eprjphys_panel_folded');
    } catch (_eStorage) {
      // Ignore storage errors
    }
    if (!folded && typeof eda.sys_IFrame.closeIFrame === 'function') {
      try {
        folded = Boolean(await eda.sys_IFrame.closeIFrame(PANEL_ID));
        if (!folded) {
          folded = Boolean(await eda.sys_IFrame.closeIFrame());
        }
      } catch (_eClose) {
        folded = false;
      }
    }
    if (folded) {
      wasPanelCollapsed = true;
      scheduleReleaseFocusToHostCanvas({ forceBlurHost: true });
    }
    if (
      toastMessage &&
      eda.sys_Message &&
      typeof eda.sys_Message.showToastMessage === 'function'
    ) {
      try {
        eda.sys_Message.showToastMessage(String(toastMessage), 'info', 4);
      } catch (_eToast) {
        // Ignore host toast failure
      }
    }
    return folded;
  }

  window.EprjPhysShell = Object.assign(window.EprjPhysShell || {}, {
    foldWorkbenchToPcb,
    isPanelCollapsed,
    markPanelExpanded,
    releaseFocusToHostCanvas,
  });

  function syncInspectorCollapseState() {
    const aside = $('edsInspector');
    if (!aside) return;
    const narrow = window.innerWidth < INSPECTOR_COLLAPSE_BREAKPOINT;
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
      const isDirty = Boolean(c.revision.dirty || (gitRev && gitRev.dirty));
      const dot = isDirty ? '<span class="eds-dirty-dot" title="当前分支有未提交改动"></span>' : '';
      if (vcsBr) {
        revEl.innerHTML = '<span class="mono">' + escapeHtml(vcsBr + (sha ? (' @' + sha) : '') + (isDirty ? '*' : '')) + '</span>';
      } else if (gitRev && gitRev.display) {
        revEl.innerHTML = '<span class="mono">' + escapeHtml(gitRev.display) + '</span>';
      } else if (br || sha) {
        revEl.innerHTML = '<span class="mono">' + escapeHtml((br || 'HEAD') + (sha ? (' @' + sha) : '') + (isDirty ? '*' : '')) + '</span>';
      } else {
        revEl.innerHTML = '<span class="mono">HEAD (未提交)</span>' + dot;
      }
    }

    const baseEl = $('ctxBaselineChip');
    if (baseEl) {
      if (c.baseline.ref) {
        const refShort = c.baseline.ref.length > 14 ? c.baseline.ref.slice(0, 7) : c.baseline.ref;
        baseEl.innerHTML = '对比 ' + EDS.RoleBadge('A', refShort);
      } else {
        baseEl.textContent = '基线 未选';
      }
    }

    const condEl = $('ctxConditionsChip');
    if (condEl) {
      const condTxt = EDS.formatConditionsChip(c.conditions) || '默认工况';
      condEl.textContent = '工况 ' + condTxt;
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
        staleEl.style.display = '';
        staleEl.textContent = '⚠ 画布已变更';
        staleEl.title = c.freshness.stale || '画布已修改，请重新同步并检查';
      } else {
        staleEl.style.display = 'none';
      }
    }
  }

  const maskedPathControllers = new Map();
  let pathEditUnlocked = false;
  let confirmModalResolver = null;
  let confirmModalHasCheckbox = false;

  function openSettingsConfirmModal(opts) {
    const o = opts || {};
    const hasCheckbox = Boolean(o.checkboxLabel);
    const bd = $('edsConfirmBackdrop');
    if (!bd) {
      const ok = Boolean(window.confirm(o.message || '确认继续？'));
      return Promise.resolve(hasCheckbox ? { accepted: ok, checked: false } : ok);
    }
    if (confirmModalResolver) {
      const prev = confirmModalResolver;
      const prevHasCheckbox = confirmModalHasCheckbox;
      confirmModalResolver = null;
      confirmModalHasCheckbox = false;
      prev(prevHasCheckbox ? { accepted: false, checked: false } : false);
    }
    if ($('edsConfirmTitle')) $('edsConfirmTitle').textContent = o.title || '确认操作';
    if ($('edsConfirmBody')) $('edsConfirmBody').textContent = o.message || '';
    if ($('btnConfirmCancel')) $('btnConfirmCancel').textContent = o.cancelLabel || '取消';
    if ($('btnConfirmOk')) $('btnConfirmOk').textContent = o.confirmLabel || '确认';
    const cbRow = $('edsConfirmCheckboxRow');
    const cb = $('edsConfirmCheckbox');
    const cbLabel = $('edsConfirmCheckboxLabel');
    if (cbRow && cb && cbLabel) {
      if (hasCheckbox) {
        cbLabel.textContent = String(o.checkboxLabel);
        cb.checked = Boolean(o.checkboxChecked);
        cbRow.style.display = 'flex';
      } else {
        cbLabel.textContent = '';
        cb.checked = false;
        cbRow.style.display = 'none';
      }
    }
    bd.classList.add('open');
    confirmModalHasCheckbox = hasCheckbox;
    return new Promise((resolve) => {
      confirmModalResolver = resolve;
    });
  }

  function closeSettingsConfirmModal(accepted) {
    const bd = $('edsConfirmBackdrop');
    if (bd) bd.classList.remove('open');
    const cb = $('edsConfirmCheckbox');
    const checked = Boolean(accepted && cb && cb.checked);
    const hasCheckbox = confirmModalHasCheckbox;
    confirmModalHasCheckbox = false;
    if (cb) cb.checked = false;
    if ($('edsConfirmCheckboxRow')) $('edsConfirmCheckboxRow').style.display = 'none';
    if (confirmModalResolver) {
      const fn = confirmModalResolver;
      confirmModalResolver = null;
      fn(hasCheckbox ? { accepted: Boolean(accepted), checked } : Boolean(accepted));
    }
  }

  function setupMaskedPathControl(inputEl, toggleBtn) {
    if (!inputEl) return;
    let revealed = false;
    function applyMask() {
      if (revealed) {
        inputEl.style.filter = '';
        inputEl.style.userSelect = '';
        inputEl.dataset.masked = '0';
      } else {
        inputEl.style.filter = 'blur(5px)';
        inputEl.style.userSelect = 'none';
        inputEl.dataset.masked = '1';
      }
      if (toggleBtn) {
        toggleBtn.setAttribute('aria-pressed', revealed ? 'true' : 'false');
        toggleBtn.style.opacity = revealed ? '1' : '0.72';
      }
    }
    if (toggleBtn && toggleBtn.dataset.edsMaskBound !== '1') {
      toggleBtn.dataset.edsMaskBound = '1';
      toggleBtn.addEventListener('click', () => {
        revealed = !revealed;
        applyMask();
      });
    }
    const ctrl = {
      setRevealed(next) {
        revealed = Boolean(next);
        applyMask();
      },
      isRevealed() {
        return revealed;
      },
    };
    maskedPathControllers.set(inputEl.id, ctrl);
    applyMask();
  }

  function setPathEditUnlocked(unlocked) {
    pathEditUnlocked = Boolean(unlocked);
    const repoEl = $('cfgRepoRoot');
    const boardEl = $('cfgBoardPath');
    const lockBtn = $('btnTogglePathLock');
    for (const el of [repoEl, boardEl]) {
      if (!el) continue;
      el.readOnly = !pathEditUnlocked;
      el.style.opacity = pathEditUnlocked ? '1' : '0.78';
      el.style.cursor = pathEditUnlocked ? 'text' : 'default';
    }
    if (pathEditUnlocked) {
      for (const ctrl of maskedPathControllers.values()) ctrl.setRevealed(true);
    }
    if (lockBtn) {
      lockBtn.setAttribute('aria-pressed', pathEditUnlocked ? 'true' : 'false');
      lockBtn.textContent = pathEditUnlocked ? '已解锁（可编辑）' : '解锁手动修改';
    }
  }

  function resetMaskedPathInputs() {
    setPathEditUnlocked(false);
    for (const ctrl of maskedPathControllers.values()) {
      ctrl.setRevealed(false);
    }
  }

  function syncWatermarkSettingsUi() {
    const section = $('cfgWatermarkSection');
    if (!section) return;
    const wm = (typeof EpWatermark !== 'undefined' && EpWatermark) ? EpWatermark : null;
    const lockMode = (wm && typeof wm.getSettingsLockMode === 'function')
      ? wm.getSettingsLockMode()
      : 'unlocked';
    if (lockMode === 'hidden') {
      section.style.display = 'none';
      return;
    }
    section.style.display = '';
    const st = (wm && typeof wm.getSettingsState === 'function')
      ? wm.getSettingsState()
      : { enabled: false, lockMode, fields: {} };
    const enabled = Boolean(st.enabled);
    const isReadonly = lockMode === 'readonly';
    const chk = $('cfgWatermarkEnabled');
    if (chk) {
      chk.checked = enabled;
      chk.disabled = isReadonly;
    }
    if ($('cfgWatermarkStatus')) {
      $('cfgWatermarkStatus').textContent = isReadonly
        ? (enabled ? '已开启（只读）' : '已关闭（只读）')
        : (enabled ? '已开启' : '已关闭');
    }
    if ($('cfgWatermarkHint')) {
      $('cfgWatermarkHint').textContent = isReadonly
        ? '当前水印配置已由构建策略锁定为只读。'
        : '默认关闭。开启后将实时生效于剪贴板、导出文件与画布覆盖层。';
    }
    const fields = st.fields || {};
    const fieldMap = [
      ['cfgWmBuild', 'build'],
      ['cfgWmChannel', 'channel'],
      ['cfgWmAuthor', 'author'],
      ['cfgWmProject', 'project'],
      ['cfgWmCustom', 'custom'],
    ];
    for (const [elId, key] of fieldMap) {
      const inp = $(elId);
      if (!inp) continue;
      if (document.activeElement !== inp) {
        inp.value = fields[key] || '';
      }
      inp.disabled = isReadonly || !enabled;
      inp.style.opacity = inp.disabled ? '0.55' : '1';
    }
  }

  function openConnectDrawer() {
    syncWatermarkSettingsUi();
    if (state.connected && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.syncWithBridge === 'function') {
      EpTelemetry.syncWithBridge();
    }
    if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
      EpTelemetry.track('ui.drawer_open', { drawer: 'connect_settings' });
    }
    const bd = $('edsConnectBackdrop');
    if (!bd) return;
    if ($('cfgRepoRoot')) $('cfgRepoRoot').value = state.vcs.repoRoot || '';
    if ($('cfgBoardPath')) $('cfgBoardPath').value = state.vcs.boardPath || state.filename || '';
    if ($('cfgOwner')) $('cfgOwner').value = state.vcs.owner || state.edaCustomerCode || state.defaultOwner || 'human:engineer';
    if (!state.ownerCustomized && !state.edaCustomerCode && typeof resolveEdaCustomerCode === 'function') {
      resolveEdaCustomerCode().then((code) => {
        if (!code) return;
        state.defaultOwner = code;
        state.vcs.owner = code;
        if ($('cfgOwner') && document.activeElement !== $('cfgOwner')) $('cfgOwner').value = code;
        AppStore.refresh();
      }).catch(() => {});
    }
    if ($('cfgThemeMode')) $('cfgThemeMode').value = currentThemeMode || 'auto';
    if ($('cfgPhysicsPanel')) $('cfgPhysicsPanel').value = PhysicsPanel.mode();
    if ($('cfgAutoAnalyze')) $('cfgAutoAnalyze').checked = Boolean(state.autoAnalyzeOnLoad);
    if ($('cfgAutoHotReload')) $('cfgAutoHotReload').checked = state.autoHotReloadOnConfigChange !== false;
    if ($('cfgBridgeTimeoutSec')) $('cfgBridgeTimeoutSec').value = String(Number(state.bridgeTimeoutSec) || 120);
    if ($('cfgPerfModeEnabled')) $('cfgPerfModeEnabled').checked = Boolean(state.perfModeEnabled);
    if ($('cfgWorkspaceModeHint')) {
      $('cfgWorkspaceModeHint').textContent = state.vcs.workspaceManaged
        ? ('已自动绑定到 ' + (state.vcs.projectName || '当前 PCB'))
        : (state.vcs.managedRepoRoot
            ? '当前正在使用手动自定义目录（仅对当前工程生效）。'
            : (state.workspaceError || '读取 PCB 后自动绑定工程。'));
    }
    if ($('btnRestoreAutoWorkspace')) {
      $('btnRestoreAutoWorkspace').style.display =
        (!state.vcs.workspaceManaged && state.vcs.managedRepoRoot) ? '' : 'none';
    }
    if (typeof syncBridgeUrlInputDisplay === 'function') {
      syncBridgeUrlInputDisplay();
    } else if ($('cfgTechSummary')) {
      $('cfgTechSummary').textContent = '求解器引擎端口：' + getValidatedBridgeBase();
    }
    if (typeof renderBuildTrustUi === 'function') {
      renderBuildTrustUi();
    }
    setSettingsBridgeCheckStatus('', '');
    resetMaskedPathInputs();
    bd.classList.add('open');
    if ($('cfgOwner')) $('cfgOwner').focus();
  }

  function setSettingsBridgeCheckStatus(msg, tone) {
    const el = $('cfgBridgeCheckStatus');
    if (!el) return;
    if (!msg) {
      el.textContent = '';
      el.style.display = 'none';
      el.style.color = '';
      el.removeAttribute('data-tone');
      return;
    }
    el.textContent = msg;
    el.style.display = 'block';
    el.setAttribute('data-tone', tone || 'info');
    if (tone === 'ok') el.style.color = 'var(--verdict-pass-fg)';
    else if (tone === 'err') el.style.color = 'var(--verdict-fail-fg)';
    else el.style.color = 'var(--text-secondary)';
  }

  async function handleSettingsCheckBridge() {
    const btn = $('btnCheck');
    if (btn) {
      btn.disabled = true;
      btn.textContent = '检测中…';
    }
    setSettingsBridgeCheckStatus('正在检测求解器引擎服务…', 'info');
    try {
      if ($('bridgeUrl') && typeof confirmAndApplyBridgeUrl === 'function') {
        let res;
        try {
          res = await confirmAndApplyBridgeUrl($('bridgeUrl').value);
        } catch (err) {
          const errMsg = (err && err.message) ? err.message : String(err || '引擎地址校验失败');
          setSettingsBridgeCheckStatus('引擎地址校验失败：' + errMsg, 'err');
          showErrorBanner(err, '引擎地址校验失败');
          return;
        }
        if (!res || !res.accepted) {
          setSettingsBridgeCheckStatus('已取消更改引擎地址。', 'info');
          return;
        }
      }
      if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.retryNow === 'function') {
        await EngineController.retryNow();
      }
      if (typeof renderBuildTrustUi === 'function') {
        renderBuildTrustUi();
      }
      const base = (typeof getValidatedBridgeBase === 'function') ? getValidatedBridgeBase() : ($('bridgeUrl') ? $('bridgeUrl').value.trim() : '');
      const isReady = Boolean(state.connected) || (
        typeof EngineController !== 'undefined' &&
        EngineController &&
        typeof EngineController.status === 'function' &&
        EngineController.status() === 'READY'
      );
      if (isReady) {
        setSettingsBridgeCheckStatus('✓ 服务连接正常（' + base + '）', 'ok');
      } else {
        setSettingsBridgeCheckStatus('✗ 未检测到求解器服务（' + base + '），请确认本地引擎已启动。', 'err');
      }
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = '检测服务';
      }
    }
  }

  function closeConnectDrawer() {
    resetMaskedPathInputs();
    const bd = $('edsConnectBackdrop');
    if (bd) bd.classList.remove('open');
  }

  async function saveConnectDrawerAndRefresh() {
    let bridgeChanged = false;
    if ($('bridgeUrl') && typeof confirmAndApplyBridgeUrl === 'function') {
      let bridgeRes;
      try {
        bridgeRes = await confirmAndApplyBridgeUrl($('bridgeUrl').value);
      } catch (err) {
        showErrorBanner(err, '引擎地址校验失败');
        return;
      }
      if (!bridgeRes || !bridgeRes.accepted) return;
      bridgeChanged = Boolean(bridgeRes.changed);
    }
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
    if ($('cfgRepoRoot')) state.vcs.repoRoot = nextRepo;
    if ($('cfgBoardPath')) state.vcs.boardPath = nextBoard;
    if ($('cfgOwner')) {
      const nextOwner = $('cfgOwner').value.trim() || state.defaultOwner || 'human:engineer';
      if (nextOwner !== prevOwner) state.ownerCustomized = true;
      state.vcs.owner = nextOwner;
    }
    if ($('cfgThemeMode')) {
      const mode = $('cfgThemeMode').value;
      if (mode === 'auto') {
        applyTheme(detectSystemTheme(), 'auto');
        refreshHostThemeIfAuto();
      } else {
        applyTheme(mode, 'manual');
      }
    }
    if ($('cfgAutoAnalyze')) {
      state.autoAnalyzeOnLoad = Boolean($('cfgAutoAnalyze').checked);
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
        state.autoHotReloadOnConfigChange = hotOn;
      }
    }
    if ($('cfgBridgeTimeoutSec')) {
      const rawSec = Number($('cfgBridgeTimeoutSec').value);
      if (Number.isFinite(rawSec)) {
        const clamped = Math.max(15, Math.min(600, Math.round(rawSec)));
        state.bridgeTimeoutSec = clamped;
        try {
          window.localStorage.setItem(BRIDGE_TIMEOUT_STORAGE_KEY, String(clamped));
        } catch (_e) {
          // Ignore storage access errors
        }
      }
    }
    if ($('cfgPerfModeEnabled')) {
      state.perfModeEnabled = Boolean(nextPerfMode);
      try {
        window.localStorage.setItem(PERF_MODE_STORAGE_KEY, state.perfModeEnabled ? '1' : '0');
      } catch (_e) {
        // Ignore storage access errors
      }
      if (typeof PerformanceGuard !== 'undefined' && PerformanceGuard && typeof PerformanceGuard.syncStatusPill === 'function') {
        PerformanceGuard.syncStatusPill();
      }
    }
    const matchesManaged = Boolean(
      state.vcs.managedRepoRoot &&
      state.vcs.repoRoot === state.vcs.managedRepoRoot &&
      (!state.vcs.managedBoardPath || state.vcs.boardPath === state.vcs.managedBoardPath)
    );
    persistVcsInputs({ explicitOverride: pathChanged && !matchesManaged });
    if ($('cfgPhysicsPanel')) PhysicsPanel.setMode($('cfgPhysicsPanel').value);
    closeConnectDrawer();
    AppStore.refresh();
    if (bridgeChanged) {
      EngineController.retryNow();
    }
    try {
      if (state.vcs.repoRoot) {
        await vcsRefreshAll({ silent: false });
      }
      if (pathChanged && state.connected && typeof handleReadCurrentPcb === 'function' && hasEda()) {
        await handleReadCurrentPcb({ auto: false, silent: false, forceRefresh: true });
      }
    } catch (err) {
      showErrorBanner(err, '重载目标工程失败，已保留原状态');
    }
  }

  function bindRailDragReorder(railNav) {
    if (!railNav || railNav.dataset.edsDragBound === '1') return;
    railNav.dataset.edsDragBound = '1';
    const STORAGE_KEY = 'eprjphys.railOrder';
    const HOLD_MS = 250;
    const MOVE_CANCEL_PX = 6;

    const itemKey = (el) => (el && (el.getAttribute('data-ws') || el.id)) || '';
    const getItems = () => Array.from(railNav.querySelectorAll(':scope > .eds-rail-item'));

    // Restore saved order from localStorage, appending any newly added items at the end.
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
          const divider = railNav.querySelector(':scope > .eds-rail-divider');
          for (const el of ordered) {
            railNav.appendChild(el);
          }
          if (divider) {
            // Keep divider after the 5th item when present for visual grouping
            const afterIdx = Math.min(5, ordered.length);
            if (afterIdx < ordered.length) {
              railNav.insertBefore(divider, ordered[afterIdx]);
            } else {
              railNav.appendChild(divider);
            }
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
    let dropTarget = null;
    let dropBefore = true;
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
      dropTarget = target;
      dropBefore = before;
      if (before) {
        railNav.insertBefore(indicator, target);
      } else {
        railNav.insertBefore(indicator, target.nextSibling);
      }
    }

    function finishDrag(commit) {
      clearHoldTimer();
      if (!draggingEl) return;
      const el = draggingEl;
      draggingEl = null;
      el.classList.remove('is-dragging');
      if (pointerId != null && typeof el.releasePointerCapture === 'function') {
        try { el.releasePointerCapture(pointerId); } catch (_eRel) { /* ignore */ }
      }
      pointerId = null;
      if (commit && indicator.parentNode === railNav) {
        railNav.insertBefore(el, indicator);
        const order = getItems().map(itemKey).filter(Boolean);
        try {
          window.localStorage.setItem(STORAGE_KEY, JSON.stringify(order));
        } catch (_eSave) {
          // Ignore storage errors
        }
      }
      if (indicator.parentNode) indicator.parentNode.removeChild(indicator);
      dropTarget = null;
      setTimeout(() => { suppressNextClick = false; }, 0);
    }

    railNav.addEventListener('click', (ev) => {
      if (suppressNextClick) {
        ev.preventDefault();
        ev.stopPropagation();
        suppressNextClick = false;
      }
    }, true);

    railNav.addEventListener('pointerdown', (ev) => {
      if (ev.button !== 0) return;
      const btn = ev.target && ev.target.closest ? ev.target.closest('.eds-rail-item') : null;
      if (!btn || btn.parentNode !== railNav) return;
      clearHoldTimer();
      startX = ev.clientX;
      startY = ev.clientY;
      const capturedPid = ev.pointerId;
      holdTimer = setTimeout(() => {
        holdTimer = null;
        draggingEl = btn;
        pointerId = capturedPid;
        suppressNextClick = true;
        btn.classList.add('is-dragging');
        if (typeof btn.setPointerCapture === 'function') {
          try { btn.setPointerCapture(capturedPid); } catch (_eCap) { /* ignore */ }
        }
        updateDropPosition(startY);
      }, HOLD_MS);
    });

    railNav.addEventListener('pointermove', (ev) => {
      if (draggingEl) {
        ev.preventDefault();
        updateDropPosition(ev.clientY);
        return;
      }
      if (holdTimer != null) {
        if (Math.hypot(ev.clientX - startX, ev.clientY - startY) > MOVE_CANCEL_PX) {
          clearHoldTimer();
        }
      }
    });

    railNav.addEventListener('pointerup', () => {
      if (draggingEl) finishDrag(true);
      else clearHoldTimer();
    });

    railNav.addEventListener('pointercancel', () => {
      if (draggingEl) finishDrag(false);
      else clearHoldTimer();
    });
  }

  function bindShellChrome() {
    // Rail workspace navigation
    const rail = $('edsRail');
    if (rail) {
      const railNav = rail.querySelector('.eds-rail-nav');
      if (railNav) bindRailDragReorder(railNav);
      rail.querySelectorAll('.eds-rail-item[data-ws]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const ws = btn.getAttribute('data-ws');
          if (typeof GndWorkbench !== 'undefined' && GndWorkbench && GndWorkbench.isOpen()) {
            GndWorkbench.close();
          }
          if (typeof SilkscreenWorkbench !== 'undefined' && SilkscreenWorkbench && SilkscreenWorkbench.isOpen()) {
            SilkscreenWorkbench.close();
          }
          if (typeof FilterWorkbench !== 'undefined' && FilterWorkbench && FilterWorkbench.isOpen()) {
            FilterWorkbench.close();
          }
          if (ws) Router.navigate(ws);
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
        releaseFocusToHostCanvas({ forceBlurHost: true, forwardEscape: true });
      }
    }, true);

    document.addEventListener('visibilitychange', syncPanelCollapsedFocusState);
    window.addEventListener('pagehide', () => {
      releaseFocusToHostCanvas({ forceBlurHost: true });
    });
    window.addEventListener('focus', () => {
      if (isPanelCollapsed()) {
        releaseFocusToHostCanvas({ forceBlurHost: true });
      } else if (panelFoldedState) {
        markPanelExpanded();
      }
    });

    // Esc closes the connect drawer even while focus is inside one of its inputs;
    // Alt+1..5 switches workspaces, Alt+6 opens the independent GND return workbench.
    document.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') {
        const confirmBd = $('edsConfirmBackdrop');
        if (confirmBd && confirmBd.classList.contains('open')) {
          ev.preventDefault();
          closeSettingsConfirmModal(false);
          return;
        }
        const backdrop = $('edsConnectBackdrop');
        if (backdrop && backdrop.classList.contains('open')) {
          ev.preventDefault();
          closeConnectDrawer();
        }
        return;
      }
      if (!ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
      const m = /^Digit([1-9])$/.exec(ev.code || '');
      if (!m) return;
      const idx = Number(m[1]) - 1;
      if (idx < WS_ORDER.length) {
        ev.preventDefault();
        if (typeof GndWorkbench !== 'undefined' && GndWorkbench && GndWorkbench.isOpen()) {
          GndWorkbench.close();
        }
        if (typeof SilkscreenWorkbench !== 'undefined' && SilkscreenWorkbench && SilkscreenWorkbench.isOpen()) {
          SilkscreenWorkbench.close();
        }
        if (typeof FilterWorkbench !== 'undefined' && FilterWorkbench && FilterWorkbench.isOpen()) {
          FilterWorkbench.close();
        }
        Router.navigate(WS_ORDER[idx]);
      } else if (idx === WS_ORDER.length && typeof GndWorkbench !== 'undefined' && GndWorkbench) {
        ev.preventDefault();
        GndWorkbench.open();
      } else if (idx === WS_ORDER.length + 1) {
        ev.preventDefault();
        TopologyWorkbench.open('shortcut');
      } else if (idx === WS_ORDER.length + 2 && typeof SilkscreenWorkbench !== 'undefined' && SilkscreenWorkbench) {
        ev.preventDefault();
        SilkscreenWorkbench.open('shortcut');
      } else if (idx === WS_ORDER.length + 3 && typeof FilterWorkbench !== 'undefined' && FilterWorkbench) {
        ev.preventDefault();
        FilterWorkbench.open('shortcut');
      }
    });

    // Inspector collapse / expand
    if ($('btnInspectorCollapse')) {
      $('btnInspectorCollapse').addEventListener('click', () => setInspectorCollapsed(true));
    }
    if ($('btnInspectorExpand')) {
      $('btnInspectorExpand').addEventListener('click', () => setInspectorCollapsed(false));
    }

    $('edsMainCol').addEventListener('click', (event) => {
      if (window.innerWidth < INSPECTOR_COLLAPSE_BREAKPOINT && !$('edsInspector').classList.contains('collapsed') &&
          !event.target.closest('button, input, select, textarea, a, label, canvas, [role="button"]')) {
        setInspectorCollapsed(true);
      }
    });

    // Connect Project drawer triggers
    if ($('btnCloseConfirmModal')) $('btnCloseConfirmModal').addEventListener('click', () => closeSettingsConfirmModal(false));
    if ($('btnConfirmCancel')) $('btnConfirmCancel').addEventListener('click', () => closeSettingsConfirmModal(false));
    if ($('btnConfirmOk')) $('btnConfirmOk').addEventListener('click', () => closeSettingsConfirmModal(true));
    if ($('edsConfirmBackdrop')) {
      $('edsConfirmBackdrop').addEventListener('click', (ev) => {
        if (ev.target === $('edsConfirmBackdrop')) closeSettingsConfirmModal(false);
      });
    }

    Bus.on('watermark:config', syncWatermarkSettingsUi);
    if ($('cfgWatermarkEnabled')) {
      $('cfgWatermarkEnabled').addEventListener('change', (ev) => {
        if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.setEnabled === 'function') {
          EpWatermark.setEnabled(ev.currentTarget.checked);
        }
        syncWatermarkSettingsUi();
      });
    }
    [
      ['cfgWmBuild', 'build'],
      ['cfgWmChannel', 'channel'],
      ['cfgWmAuthor', 'author'],
      ['cfgWmProject', 'project'],
      ['cfgWmCustom', 'custom'],
    ].forEach(([elId, key]) => {
      const inp = $(elId);
      if (!inp) return;
      const pushField = () => {
        if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.setEncodeFields === 'function') {
          const patch = {};
          patch[key] = inp.value;
          EpWatermark.setEncodeFields(patch);
        }
      };
      inp.addEventListener('input', pushField);
      inp.addEventListener('change', pushField);
    });

    $('btnClearVault').addEventListener('click', async function () {
      const ok = await openSettingsConfirmModal({
        title: '清理本地缓存',
        message: '确认清理本地缓存与托管副本？清理后下次打开工程需要重新同步与计算。',
        confirmLabel: '确认清理',
        cancelLabel: '取消',
      });
      if (!ok) return;
      this.disabled = true;
      state.clearingVault = true;
      try {
        const clearBoards = $('cfgClearBoards') ? Boolean($('cfgClearBoards').checked) : true;
        const clearWorkspaces = $('cfgClearWorkspaces') ? Boolean($('cfgClearWorkspaces').checked) : true;
        const clearResp = await bridgeRequest('/api/v1/cache/clear', 'POST', {
          clear_boards: clearBoards,
          clear_workspaces: clearWorkspaces,
        });
        if (typeof updateServerCacheInfo === 'function') updateServerCacheInfo(clearResp);
        ++state.requestGen;
        VaultSecurity.clearUpload();
        state.analysisCache.clear();
        state.pcbScene = state.pcbSceneToken = state.boardToken = state.geometryHash = null;
        state.boardSummary = state.loadedBoardIdentity = state.loadedDocumentUuid = null;
        state.rails = [];
        state.inspectParseWarnings = [];
        state.highlightedNets.clear();
        state.intentData = state.sample = null;
        state.intentPath = '';
        state.railRolesByNet = {};
        state.filename = '';
        $('boardInfo').textContent = '未加载板卡';
        $('boardInfo').title = '';
        $('railSelect').replaceChildren();
        $('railSelect').disabled = true;
        $('railHint').textContent = '';
        AppStore.clearSelection('physics');
        TopologyWorkbench.invalidate();
        clearAutoWorkspaceBinding();
        Object.assign(state.vcs, {
          branch: null, boardStatus: null, locks: [], branches: [], tags: [],
          activeLockToken: '', diffBaseRef: 'HEAD', diffHeadRef: '__WORKDIR__', gitRevision: null,
          diffData: null, ciReport: null, ciProgress: null, ciJobId: null, ciEmitters: null,
          workspaceManaged: false, conflictAlert: null,
        });
        state.gitRevision = null;
        resetBoardAnalysisState();
        closeConnectDrawer();
        showBanner('已清理本地缓存与托管副本。', 'info');
      } catch (err) {
        showErrorBanner(err, '清理本地缓存失败');
      } finally {
        state.clearingVault = false;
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
    if ($('ctxProjectBtn')) $('ctxProjectBtn').addEventListener('click', openConnectDrawer);
    if ($('btnOpenSettings')) $('btnOpenSettings').addEventListener('click', openConnectDrawer);
    if ($('btnCloseConnectDrawer')) $('btnCloseConnectDrawer').addEventListener('click', closeConnectDrawer);
    if ($('btnCancelConnectDrawer')) $('btnCancelConnectDrawer').addEventListener('click', closeConnectDrawer);
    if ($('edsConnectBackdrop')) {
      $('edsConnectBackdrop').addEventListener('click', (ev) => {
        if (ev.target === $('edsConnectBackdrop')) closeConnectDrawer();
      });
    }
    if ($('btnSaveConnectDrawer')) {
      $('btnSaveConnectDrawer').addEventListener('click', saveConnectDrawerAndRefresh);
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
        if ($('cfgRepoRoot')) state.vcs.repoRoot = $('cfgRepoRoot').value.trim();
        if ($('cfgBoardPath')) state.vcs.boardPath = $('cfgBoardPath').value.trim();
        if ($('cfgOwner')) state.vcs.owner = $('cfgOwner').value.trim() || 'human:engineer';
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
    let uiScalePct = 100;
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
      if (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA' || ae.tagName === 'SELECT' || ae.isContentEditable)) {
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
          syncPanelCollapsedFocusState();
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
        if (!el || el.nodeType !== 1 || !TRUNC_TAGS.has(el.tagName)) return;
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
    syncPanelCollapsedFocusState();
    syncInspectorCollapseState();
  }
