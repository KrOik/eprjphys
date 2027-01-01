  function detachCollapsedWatchers() {
    clearScheduledCollapsedSyncTimers();
    panelCollapseState.stopDrag?.();
    const win = panelCollapseState.hostWin || (typeof window !== 'undefined' ? window : null);
    const dlg = panelCollapseState.dialog;
    if (panelCollapseState.resizeHandler && win && typeof win.removeEventListener === 'function') {
      try {
        win.removeEventListener('resize', panelCollapseState.resizeHandler);
      } catch (err) {
        recordHostDiagnostic('dom', 'detachCollapsedWatchers.resize', err);
      }
    }
    panelCollapseState.resizeHandler = null;
    if (panelCollapseState.collapsedFocusHandler && dlg && typeof dlg.removeEventListener === 'function') {
      try {
        dlg.removeEventListener('focusin', panelCollapseState.collapsedFocusHandler, true);
      } catch (err) {
        recordHostDiagnostic('dom', 'detachCollapsedWatchers.focusin', err);
      }
    }
    panelCollapseState.collapsedFocusHandler = null;
    if (panelCollapseState.collapsedKeyHandler) {
      try {
        panelCollapseState.collapsedKeyTarget?.removeEventListener('keydown', panelCollapseState.collapsedKeyHandler, true);
      } catch (err) {
        recordHostDiagnostic('dom', 'detachCollapsedWatchers.keydown', err);
      }
    }
    panelCollapseState.collapsedKeyTarget = null;
    panelCollapseState.collapsedKeyHandler = null;
    if (panelCollapseState.mutationObserver) {
      try {
        if (typeof panelCollapseState.mutationObserver.disconnect === 'function') {
          panelCollapseState.mutationObserver.disconnect();
        }
      } catch (err) {
        recordHostDiagnostic('dom', 'detachCollapsedWatchers.mutationObserver', err);
      }
    }
    panelCollapseState.mutationObserver = null;
  }

  function detachHeaderPointerTracker() {
    panelCollapseState.foldRequest = null;
    panelCollapseState.activeGesture = null;
    if (panelCollapseState.attachTimer != null) clearTimeout(panelCollapseState.attachTimer);
    panelCollapseState.attachTimer = null;
    if (panelCollapseState.suppressClickTimer != null) clearTimeout(panelCollapseState.suppressClickTimer);
    panelCollapseState.suppressClickTimer = null;
    panelCollapseState.stopDrag?.();
    panelCollapseState.detachTracker?.();
    panelCollapseState.detachTracker = null;
    if (panelCollapseState.expandedResizeHandler && panelCollapseState.hostWin?.removeEventListener) {
      try {
        panelCollapseState.hostWin.removeEventListener('resize', panelCollapseState.expandedResizeHandler);
      } catch (err) {
        recordHostDiagnostic('dom', 'detachHeaderPointerTracker.expandedResize', err);
      }
    }
    panelCollapseState.expandedResizeHandler = null;
    panelCollapseState.pointerTarget = null;
    panelCollapseState.trackedDialog = null;
    panelCollapseState.lastButtonRect = null;
    panelCollapseState.lastButtonTime = 0;
    if (!panelCollapseState.active) panelCollapseState.beforeFold = null;
  }

  function startCollapsedDrag(panelId, target, down, onDragged) {
    const { hostWin, hostDoc, dialog, anchor, iframe } = panelCollapseState;
    const dlgRect = safeRect(dialog);
    const hdrRect = safeRect(panelCollapseState.header);
    const start =
      (isValidRect(dlgRect, 40, 16) ? dlgRect : null) ||
      (isValidRect(hdrRect, 40, 16) ? hdrRect : null) ||
      panelCollapseState.targetRect;
    if (!start || panelCollapseState.stopDrag || !anchor) return;
    clearPanelSelections(hostWin, iframe);
    const id = down.pointerId;
    let moved = false;
    let frame = null;
    let stopped = false;
    setPanelFsmState(PANEL_STATE.DRAGGING_COLLAPSED);

    const paint = () => {
      frame = null;
      reclampCollapsedPanel();
      panelCollapseState.mutationObserver?.takeRecords();
    };
    const update = (event) => {
      const dx = event.clientX - down.clientX;
      const dy = event.clientY - down.clientY;
      if (!Number.isFinite(dx) || !Number.isFinite(dy)) return;
      if (!moved && Math.hypot(dx, dy) < 4) return;
      if (!moved) {
        moved = true;
        clearPanelSelections(hostWin, iframe);
      }
      const { viewportWidth: vw, viewportHeight: vh } = getViewportSize(hostWin, hostDoc);
      const margin = COLLAPSED_BAR_VIEWPORT_MARGIN;
      const barW = Math.min(anchor.preferredWidth || start.width, Math.max(1, vw - margin * 2));
      const barH = (panelCollapseState.targetRect && panelCollapseState.targetRect.height) || start.height || COLLAPSED_BAR_DEFAULT_HEIGHT;
      const rawCenterX = start.left + start.width / 2 + dx;
      const rawCenterY = start.top + barH / 2 + dy;
      const minCx = margin + barW / 2;
      const maxCx = Math.max(minCx, vw - margin - barW / 2);
      const minCy = margin + barH / 2;
      const maxCy = Math.max(minCy, vh - margin - barH / 2);
      anchor.left = Math.min(Math.max(rawCenterX, minCx), maxCx);
      anchor.top = Math.min(Math.max(rawCenterY, minCy), maxCy);
      if (frame === null) {
        if (typeof hostWin.requestAnimationFrame === 'function') {
          frame = hostWin.requestAnimationFrame(paint);
        } else {
          paint();
        }
      }
    };
    const move = (event) => {
      if (event.pointerId !== id) return;
      if (!(event.buttons & 1)) return stop(event);
      update(event);
    };
    const onKeyDown = (event) => {
      if (event && event.key === 'Escape') stop(event);
    };
    const onVisChange = () => {
      if (hostDoc.hidden) stop({ type: 'visibilitychange' });
    };
    const stop = (event) => {
      if (stopped) return;
      if (event?.pointerId != null && event.pointerId !== id) return;
      stopped = true;
      // The last movement may be coalesced into pointerup. Cancellation events
      // have unreliable coordinates (often 0,0), so keep the last good sample.
      if (event?.type === 'pointerup') update(event);
      panelCollapseState.stopDrag = null;
      hostDoc.removeEventListener('pointermove', move, true);
      hostDoc.removeEventListener('pointerup', stop, true);
      hostDoc.removeEventListener('pointercancel', stop, true);
      hostDoc.removeEventListener('keydown', onKeyDown, true);
      hostDoc.removeEventListener('visibilitychange', onVisChange);
      target.removeEventListener('lostpointercapture', stop, true);
      hostWin.removeEventListener('blur', stop);
      try {
        if (target.hasPointerCapture?.(id)) target.releasePointerCapture(id);
      } catch (err) {
        recordHostDiagnostic('dom', 'startCollapsedDrag.releasePointerCapture', err);
      }
      if (frame !== null) {
        try { hostWin.cancelAnimationFrame?.(frame); } catch (err) { recordHostDiagnostic('dom', 'startCollapsedDrag.cancelAnimationFrame', err); }
        frame = null;
        if (event) paint();
      }
      if (panelCollapseState.state === PANEL_STATE.DRAGGING_COLLAPSED) {
        setPanelFsmState(PANEL_STATE.COLLAPSED);
      }
      if (panelCollapseState.active) {
        returnPanelFocus(hostWin, iframe, dialog);
      }
      if (moved) onDragged(event?.type || '');
      if (event && event.type !== 'blur' && event.type !== 'visibilitychange') {
        releaseHostFocusToCanvas(panelId, true);
      }
    };
    panelCollapseState.stopDrag = stop;
    hostDoc.addEventListener('pointermove', move, true);
    hostDoc.addEventListener('pointerup', stop, true);
    hostDoc.addEventListener('pointercancel', stop, true);
    hostDoc.addEventListener('keydown', onKeyDown, true);
    hostDoc.addEventListener('visibilitychange', onVisChange);
    target.addEventListener('lostpointercapture', stop, true);
    hostWin.addEventListener('blur', stop);
    try { target.setPointerCapture?.(id); } catch (err) { recordHostDiagnostic('dom', 'startCollapsedDrag.setPointerCapture', err); }
  }

  function registerSharedController(hostWin, panelId) {
    const map = getSharedControllerMap(hostWin, true);
    if (!map) return null;
    const ctrl = {
      panelId,
      getState: () => panelCollapseState.state,
      isAlive: () => Boolean(
        panelCollapseState.pointerTarget &&
        panelCollapseState.pointerTarget.isConnected !== false &&
        panelCollapseState.trackedDialog &&
        panelCollapseState.trackedDialog.isConnected !== false
      ),
      getDialog: () => panelCollapseState.trackedDialog || panelCollapseState.dialog,
      getHeader: () => panelCollapseState.pointerTarget,
      onButtonCallback: (button) => handleHostButtonCallback(panelId, button),
      revealHeal: () => {
        sanitizePanelStorage(hostWin);
        scheduleExpandedSelfHeal(panelId);
      },
      detachOnly: () => {
        detachCollapsedWatchers();
        clearScheduledSettleTimers();
        detachHeaderPointerTracker();
        if (map[panelId] === ctrl) delete map[panelId];
        if (panelCollapseState.registeredCtrl === ctrl) panelCollapseState.registeredCtrl = null;
      },
      destroy: (opts) => handlePanelCloseCleanup(panelId, opts),
    };
    map[panelId] = ctrl;
    panelCollapseState.registeredCtrl = ctrl;
    return ctrl;
  }

  function handlePanelCloseCleanup(panelId, opts) {
    const o = opts || {};
    const hostWin = panelCollapseState.hostWin || getHostWindowAndDoc(panelId).hostWin;
    const hostDoc = panelCollapseState.hostDoc || hostWin?.document || null;
    const liveParts = hostWin && hostDoc ? resolveHostDialogParts(hostWin, hostDoc, panelId) : null;
    const myDialog = panelCollapseState.trackedDialog || panelCollapseState.dialog;
    const myCtrl = panelCollapseState.registeredCtrl;
    const shared = getSharedController(hostWin, panelId);

    // A delayed pagehide from a replaced iframe must never tear down a newer live controller.
    if (o.fromPagehide && shared && shared !== myCtrl && shared.isAlive()) {
      const sharedDlg = shared.getDialog();
      if (sharedDlg && sharedDlg !== myDialog) {
        detachCollapsedWatchers();
        clearScheduledSettleTimers();
        detachHeaderPointerTracker();
        panelCollapseState.registeredCtrl = null;
        return true;
      }
    }

    clearPanelSelections(hostWin, liveParts?.iframe || panelCollapseState.iframe);

    if (shared && shared !== myCtrl) {
      const sharedDlg = shared.getDialog();
      if (!myDialog || sharedDlg === myDialog || !shared.isAlive()) {
        try { shared.destroy({ ...o, fromPagehide: false }); } catch (err) { recordHostDiagnostic('lifecycle', 'handlePanelCloseCleanup.destroyShared', err); }
      }
    }

    const dlg = panelCollapseState.dialog || panelCollapseState.trackedDialog || liveParts?.dialog || null;
    const frm = panelCollapseState.iframe || liveParts?.iframe || null;
    const keepTrackerForHiddenReuse = Boolean(
      o.keepTracker ||
      (
        !o.forceDetach &&
        !o.fromPagehide &&
        dlg &&
        dlg.isConnected !== false &&
        frm &&
        frm.isConnected !== false &&
        hostWin?.getComputedStyle?.(dlg)?.display === 'none'
      )
    );

    restoreExpandedPanelLayout(panelId, { forClose: true });
    panelCollapseState.expandedAnchor = null;
    panelCollapseState.beforeFold = null;
    panelCollapseState.expandingUntil = 0;
    try {
      const storage = (hostWin || (typeof window !== 'undefined' ? window : null))?.localStorage;
      storage?.removeItem?.(PANEL_FOLDED_STORAGE_KEY);
    } catch (err) {
      recordHostDiagnostic('storage', 'handlePanelCloseCleanup.removeFoldedKey', err);
    }

    if (!keepTrackerForHiddenReuse) {
      detachHeaderPointerTracker();
      const map = getSharedControllerMap(hostWin, false);
      if (map && map[panelId] && (map[panelId] === myCtrl || !map[panelId].isAlive())) {
        delete map[panelId];
      }
      panelCollapseState.registeredCtrl = null;
    }

    if (o.releaseFocus) {
      releaseHostFocusToCanvas(panelId, false);
    }
    return true;
  }

  function handleHostButtonCallback(panelId, button) {
    const btnName = String(button || '').toLowerCase();
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    const liveParts = hostWin && hostDoc ? resolveHostDialogParts(hostWin, hostDoc, panelId) : null;
    clearPanelSelections(hostWin || panelCollapseState.hostWin, liveParts?.iframe || panelCollapseState.iframe);

    if (btnName.includes('restore')) {
      restoreExpandedPanelLayout(panelId, { enterExpanding: true });
      scheduleExpandedSelfHeal(panelId);
      return;
    }
    if (/min|collaps|fold/.test(btnName)) {
      const collapsedNow = Boolean(liveParts?.dialog && isDialogCollapsed(hostWin, liveParts.dialog, liveParts.iframe));
      // An asynchronous unfold may report minimize before the body is visible.
      if (panelCollapseState.state === PANEL_STATE.EXPANDING) {
        if (!collapsedNow) {
          panelCollapseState.expandingUntil = 0;
          healExpandedDialog(panelId);
        } else if (Date.now() < panelCollapseState.expandingUntil) {
          return;
        } else {
          setPanelFsmState(PANEL_STATE.EXPANDED);
        }
      }
      const gesture = panelCollapseState.activeGesture;
      if ((panelCollapseState.active || gesture?.initialState === PANEL_STATE.COLLAPSED) && !collapsedNow) {
        if (gesture) gesture.resolved = true;
        restoreExpandedPanelLayout(panelId, { enterExpanding: true });
        healExpandedDialog(panelId);
        scheduleExpandedSelfHeal(panelId);
        return;
      }
      if (gesture?.initialState === PANEL_STATE.EXPANDED && collapsedNow) gesture.resolved = true;
      scheduleCollapsedPanelSync(panelId, { buttonRect: captureCollapseButtonRect(panelId) });
      return;
    }
    if (btnName.indexOf('max') >= 0) {
      if (panelCollapseState.active || panelCollapseState.state === PANEL_STATE.COLLAPSING) {
        restoreExpandedPanelLayout(panelId, { enterExpanding: true });
      }
      scheduleExpandedSelfHeal(panelId);
      return;
    }
    if (btnName.indexOf('close') >= 0) {
      handlePanelCloseCleanup(panelId, { releaseFocus: true });
    }
  }

