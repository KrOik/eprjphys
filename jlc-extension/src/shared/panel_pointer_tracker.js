  function attachHeaderPointerTracker(panelId) {
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    if (!hostWin || !hostDoc) return false;
    sanitizePanelStorage(hostWin);
    const parts = resolveHostDialogParts(hostWin, hostDoc, panelId);
    const { header: target, dialog, iframe } = parts;
    if (!iframe || !target?.addEventListener) return false;

    // Single-controller contract: if another realm (host vs iframe) already holds a
    // live controller for the SAME dialog & header, reuse it; if stale/different, detach it first.
    const existingShared = getSharedController(hostWin, panelId);
    if (existingShared && existingShared !== panelCollapseState.registeredCtrl) {
      if (
        existingShared.isAlive() &&
        existingShared.getDialog() === dialog &&
        existingShared.getHeader?.() === target &&
        target.getAttribute?.('data-eprjphys-tracking') === '1'
      ) {
        existingShared.revealHeal?.();
        return true;
      }
      try { existingShared.detachOnly?.(); } catch (err) { recordHostDiagnostic('lifecycle', 'attachHeaderPointerTracker.detachExisting', err); }
    }
    if (panelCollapseState.pointerTarget === target && panelCollapseState.trackedDialog === dialog) {
      if (panelCollapseState.state === PANEL_STATE.CLOSED && hostWin.getComputedStyle?.(dialog)?.display !== 'none') {
        setPanelFsmState(PANEL_STATE.EXPANDED);
        healExpandedDialog(panelId);
      }
      return true;
    }
    if (panelCollapseState.active && panelCollapseState.dialog !== dialog) {
      restoreExpandedPanelLayout(panelId);
    }
    detachHeaderPointerTracker();

    ensureCollapsedStylesheet(hostDoc);
    panelCollapseState.hostWin = hostWin;
    panelCollapseState.hostDoc = hostDoc;
    panelCollapseState.trackedDialog = dialog;
    panelCollapseState.iframe = iframe;
    if (!panelCollapseState.active) {
      setPanelFsmState(PANEL_STATE.EXPANDED);
      captureExpandedAnchor(hostWin, hostDoc, parts);
    }

    let suppressClick = false;
    const scheduleClearSuppressClick = () => {
      if (panelCollapseState.suppressClickTimer != null) clearTimeout(panelCollapseState.suppressClickTimer);
      if (typeof setTimeout === 'function') {
        panelCollapseState.suppressClickTimer = setTimeout(() => {
          panelCollapseState.suppressClickTimer = null;
          suppressClick = false;
        }, 0);
      } else {
        suppressClick = false;
      }
    };

    const rememberFold = (ev, current) => {
      const liveBtnRect = safeRect(current.collapseBtn);
      const point = { left: ev.clientX, top: ev.clientY, width: 0, height: 0 };
      const hasRealPoint = (ev.type !== 'click' || ev.detail !== 0) && isUsablePointRect(point, liveBtnRect);
      const validRect = hasRealPoint ? point :
        (isValidRect(liveBtnRect, 1, 1) ? liveBtnRect : panelCollapseState.expandedAnchor?.collapseBtnRect);
      if (validRect) {
        panelCollapseState.lastButtonRect = validRect;
        panelCollapseState.lastButtonTime = Date.now();
      }
      // Capture expanded geometry before native fold mutates the box.
      const anchor = captureExpandedAnchor(hostWin, hostDoc, current);
      if (anchor) {
        panelCollapseState.beforeFold = {
          dialog: current.dialog,
          styles: anchor.styles,
          width: anchor.nativeWidth,
        };
      }
    };

    const onDragStart = (ev) => {
      const el = normalizeEventElement(ev.target);
      if (el?.closest?.('input, textarea, [contenteditable="true"]')) return;
      ev.preventDefault();
    };

    const onSelectStart = (ev) => {
      const el = normalizeEventElement(ev.target);
      if (el?.closest?.('input, textarea, [contenteditable="true"]')) return;
      ev.preventDefault();
    };

    const onPointerDown = (ev) => {
      if (ev.button > 0 || ev.isPrimary === false) return;
      const targetEl = normalizeEventElement(ev.target);
      if (ev.type !== 'mousedown') {
        suppressClick = false;
        if (panelCollapseState.suppressClickTimer != null) {
          clearTimeout(panelCollapseState.suppressClickTimer);
          panelCollapseState.suppressClickTimer = null;
        }
      }
      // EDA may replace the controls on each fold, retaining the same header.
      const current = resolveHostDialogParts(hostWin, hostDoc, panelId);
      const onCollapseBtn = safeContains(current.collapseBtn, targetEl);
      const onCloseBtn = safeContains(current.closeBtn, targetEl);
      const onMaxBtn = safeContains(current.maxBtn, targetEl);
      const onEditable = Boolean(targetEl?.closest?.('input, textarea, [contenteditable="true"]'));

      if (onCollapseBtn || onCloseBtn || onMaxBtn || !onEditable) {
        clearPanelSelections(hostWin, current.iframe);
      }

      if (onCollapseBtn) {
        if (!panelCollapseState.activeGesture || ev.type === 'pointerdown') {
          panelCollapseState.activeGesture = {
            kind: panelCollapseState.active ? 'expand-button' : 'collapse-button',
            initialState: panelCollapseState.active ? PANEL_STATE.COLLAPSED : PANEL_STATE.EXPANDED,
            resolved: false,
            startedAt: Date.now(),
          };
        }
        if (!panelCollapseState.active && (ev.type !== 'mousedown' || !panelCollapseState.beforeFold)) {
          rememberFold(ev, current);
        }
        return;
      }
      if (!panelCollapseState.active) {
        if (ev.type === 'pointerdown') panelCollapseState.activeGesture = null;
        return;
      }

      if (current.buttons.some(b => safeContains(b, targetEl)) ||
          safeContains(current.controlsEl, targetEl) ||
          targetEl?.closest?.('button, [role="button"], a, input, select, textarea, [contenteditable="true"]')) return;

      // EDA also starts a document-wide drag on mousedown. Only one owner
      // may move the compact bar. Leave the native window buttons untouched.
      clearPanelSelections(hostWin, current.iframe);
      ev.preventDefault();
      ev.stopImmediatePropagation();
      if (ev.type === 'pointerdown') {
        startCollapsedDrag(panelId, target, ev, (stopType) => {
          // Only suppress the synthetic click fired on pointerup (and always clear on next tick).
          if (stopType === 'pointerup' || stopType === 'lostpointercapture') {
            suppressClick = true;
            scheduleClearSuppressClick();
          } else {
            suppressClick = false;
          }
        });
      }
    };

    const onHeaderClick = (ev) => {
      const targetEl = normalizeEventElement(ev.target);
      const current = resolveHostDialogParts(hostWin, hostDoc, panelId);
      const onCollapseBtn = safeContains(current.collapseBtn, targetEl);
      const onCloseBtn = safeContains(current.closeBtn, targetEl);
      const onMaxBtn = safeContains(current.maxBtn, targetEl);
      const onAnyControlBtn = onCollapseBtn || onCloseBtn || onMaxBtn || current.buttons.some(b => safeContains(b, targetEl));

      // Pointer capture still generates a click (and possibly a dblclick) on the dragged title.
      // Never swallow an independent button click on collapse/max/close.
      if (suppressClick && ev.detail !== 0 && !onAnyControlBtn) {
        ev.preventDefault();
        ev.stopImmediatePropagation();
        return;
      }
      if (ev.type === 'dblclick') return;

      if (onCloseBtn) {
        clearPanelSelections(hostWin, current.iframe);
        // Strip collapsed attrs/!important styles synchronously BEFORE native close can persist geometry.
        // If the close handler was a no-op/cancelled (dialog remains visible & collapsed), restore compact bar on microtask.
        const wasCollapsed = panelCollapseState.active && panelCollapseState.dialog === current.dialog;
        const savedBeforeClose = wasCollapsed ? {
          beforeFold: panelCollapseState.beforeFold,
          anchor: panelCollapseState.anchor ? { ...panelCollapseState.anchor } : null,
        } : null;
        if (wasCollapsed) {
          restoreExpandedPanelLayout(panelId);
        }
        const checkClosed = () => {
          const dlg = current.dialog;
          const hiddenOrGone =
            !dlg ||
            dlg.isConnected === false ||
            hostWin.getComputedStyle?.(dlg)?.display === 'none' ||
            dlg.hidden === true ||
            (current.iframe && current.iframe.isConnected === false);
          if (hiddenOrGone) {
            handlePanelCloseCleanup(panelId, { releaseFocus: false });
          } else if (wasCollapsed && isDialogCollapsed(hostWin, dlg, current.iframe)) {
            if (savedBeforeClose?.beforeFold) {
              panelCollapseState.beforeFold = savedBeforeClose.beforeFold;
            }
            const restoreAnchor = savedBeforeClose?.anchor
              ? { left: savedBeforeClose.anchor.left, top: savedBeforeClose.anchor.top, width: 0, height: 0 }
              : null;
            syncCollapsedPanelLayout(panelId, { requestFold: true, buttonRect: restoreAnchor });
          }
        };
        if (typeof setTimeout === 'function') setTimeout(checkClosed, 0);
        return;
      }

      if (onMaxBtn) {
        clearPanelSelections(hostWin, current.iframe);
        if (panelCollapseState.active || panelCollapseState.state === PANEL_STATE.COLLAPSING) {
          restoreExpandedPanelLayout(panelId, { enterExpanding: true });
        }
        scheduleExpandedSelfHeal(panelId);
        return;
      }

      if (!onCollapseBtn) return;
      clearPanelSelections(hostWin, current.iframe);
      const gesture = panelCollapseState.activeGesture;
      panelCollapseState.activeGesture = null;
      // Some hosts already toggle on mousedown.
      if (gesture?.resolved && Date.now() - gesture.startedAt < 1000) return;
      if (panelCollapseState.state === PANEL_STATE.EXPANDING && !isDialogCollapsed(hostWin, current.dialog, current.iframe)) {
        panelCollapseState.expandingUntil = 0;
        setPanelFsmState(PANEL_STATE.EXPANDED);
      }
      if (panelCollapseState.active || (panelCollapseState.state === PANEL_STATE.COLLAPSING && isDialogCollapsed(hostWin, current.dialog, current.iframe))) {
        // Release compact constraints before EDA measures the expanded dialog.
        restoreExpandedPanelLayout(panelId, { enterExpanding: true });
        scheduleExpandedSelfHeal(panelId);
        return;
      }
      rememberFold(ev, current);
      scheduleCollapsedPanelSync(panelId, { buttonRect: panelCollapseState.lastButtonRect });
    };

    const onHostPointerUp = () => {
      if (panelCollapseState.state === PANEL_STATE.EXPANDED && panelCollapseState.trackedDialog === dialog) {
        const current = resolveHostDialogParts(hostWin, hostDoc, panelId);
        captureExpandedAnchor(hostWin, hostDoc, current);
      }
    };

    target.addEventListener('pointerdown', onPointerDown, true);
    target.addEventListener('mousedown', onPointerDown, true);
    target.addEventListener('click', onHeaderClick, true);
    target.addEventListener('dblclick', onHeaderClick, true);
    target.addEventListener('dragstart', onDragStart, true);
    target.addEventListener('selectstart', onSelectStart, true);
    hostDoc.addEventListener?.('mouseup', onHostPointerUp, true);
    setAttrSafe(target, 'data-eprjphys-tracking', '1');
    panelCollapseState.pointerTarget = target;
    registerSharedController(hostWin, panelId);

    if (typeof hostWin.addEventListener === 'function') {
      panelCollapseState.expandedResizeHandler = () => {
        if (panelCollapseState.state === PANEL_STATE.EXPANDED || panelCollapseState.state === PANEL_STATE.EXPANDING) {
          healExpandedDialog(panelId);
        }
      };
      try {
        hostWin.addEventListener('resize', panelCollapseState.expandedResizeHandler);
      } catch (err) {
        recordHostDiagnostic('dom', 'attachHeaderPointerTracker.expandedResize', err);
      }
    }

    const sync = () => {
      if (panelCollapseState.reapplying) return;
      if (panelCollapseState.pointerTarget !== target) return;
      if (target.isConnected === false && !attachHeaderPointerTracker(panelId)) return;
      if (panelCollapseState.state === PANEL_STATE.CLOSED) {
        const dlgCs = hostWin.getComputedStyle?.(dialog);
        if (dialog.isConnected !== false && dlgCs?.display !== 'none' && dialog.hidden !== true && !isDialogCollapsed(hostWin, dialog, iframe)) {
          setPanelFsmState(PANEL_STATE.EXPANDED);
          healExpandedDialog(panelId);
        }
        return;
      }
      if (panelCollapseState.state === PANEL_STATE.EXPANDING) {
        if (!isDialogCollapsed(hostWin, dialog, iframe)) {
          healExpandedDialog(panelId);
        }
        return;
      }
      if (panelCollapseState.state === PANEL_STATE.EXPANDED && !panelCollapseState.foldRequest) {
        const current = resolveHostDialogParts(hostWin, hostDoc, panelId);
        captureExpandedAnchor(hostWin, hostDoc, current);
        return;
      }
      syncCollapsedPanelLayout(panelId);
    };
    const resize = hostWin.ResizeObserver && new hostWin.ResizeObserver(sync);
    resize?.observe(iframe);
    resize?.observe(dialog);
    // A hidden iframe can have suspended timers and never receive a resize.
    // Observe its host body directly so folding works even without SDK callbacks.
    const changes = hostWin.MutationObserver && new hostWin.MutationObserver(sync);
    changes?.observe(dialog, { childList: true, subtree: true, attributes: true, attributeFilter: ['style', 'class', 'hidden'] });
    const body = iframe.parentElement;
    if (body && body !== dialog) {
      changes?.observe(body, { childList: true, subtree: true, attributes: true, attributeFilter: ['style', 'class', 'hidden'] });
    }
    panelCollapseState.detachTracker = () => {
      resize?.disconnect();
      changes?.disconnect();
      target.removeEventListener('pointerdown', onPointerDown, true);
      target.removeEventListener('mousedown', onPointerDown, true);
      target.removeEventListener('click', onHeaderClick, true);
      target.removeEventListener('dblclick', onHeaderClick, true);
      target.removeEventListener('dragstart', onDragStart, true);
      target.removeEventListener('selectstart', onSelectStart, true);
      hostDoc.removeEventListener?.('mouseup', onHostPointerUp, true);
      removeAttrSafe(target, 'data-eprjphys-tracking');
    };
    // Self-heal immediately if the newly attached expanded window started offscreen.
    if (!panelCollapseState.active) {
      healExpandedDialog(panelId);
    }
    return true;
  }

  function scheduleAttachHeaderPointerTracker(panelId) {
    if (isStoreHostDomDisabled() || typeof window === 'undefined') return;
    let attempts = 0;
    const tryAttach = () => {
      panelCollapseState.attachTimer = null;
      if (attachHeaderPointerTracker(panelId) || ++attempts >= 8 || typeof setTimeout !== 'function') return;
      panelCollapseState.attachTimer = setTimeout(tryAttach, attempts === 1 ? 50 : 200);
    };
    if (panelCollapseState.attachTimer != null) clearTimeout(panelCollapseState.attachTimer);
    tryAttach();
  }

