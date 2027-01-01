  function captureCollapseButtonRect(panelId) {
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    const parts = hostWin && hostDoc ? resolveHostDialogParts(hostWin, hostDoc, panelId) : null;
    const liveBtnRect = parts ? safeRect(parts.collapseBtn) : null;
    if (
      panelCollapseState.lastButtonRect &&
      Date.now() - panelCollapseState.lastButtonTime < 1500 &&
      isUsablePointRect(panelCollapseState.lastButtonRect, liveBtnRect)
    ) {
      return panelCollapseState.lastButtonRect;
    }
    if (isValidRect(liveBtnRect, 1, 1)) {
      return liveBtnRect;
    }
    if (isValidRect(panelCollapseState.expandedAnchor?.collapseBtnRect, 1, 1)) {
      return panelCollapseState.expandedAnchor.collapseBtnRect;
    }
    return null;
  }

  function restoreExpandedPanelLayout(_panelId, opts) {
    const o = opts || {};
    detachCollapsedWatchers();
    clearScheduledSettleTimers();
    panelCollapseState.foldRequest = null;
    const dlg = panelCollapseState.dialog;
    if (dlg) {
      const inner = panelCollapseState.nativeDialog;
      const isMax = inner?.dataset?.maximized === 'true';
      if (inner) {
        removeAttrSafe(inner, 'data-eprjphys-native-dialog');
        const restoreW =
          (panelCollapseState.beforeFold?.dialog === dlg && parsePositivePx(panelCollapseState.beforeFold.width) >= EXPANDED_MIN_WIDTH
            ? panelCollapseState.beforeFold.width
            : '') ||
          (panelCollapseState.expandedAnchor?.dialog === dlg && parsePositivePx(panelCollapseState.expandedAnchor.nativeWidth) >= EXPANDED_MIN_WIDTH
            ? panelCollapseState.expandedAnchor.nativeWidth
            : '');
        if (!isMax && restoreW) {
          inner.style.width = restoreW;
        }
      }
      const snapToRestore =
        panelCollapseState.savedDialogStyles ||
        (panelCollapseState.expandedAnchor?.dialog === dlg ? panelCollapseState.expandedAnchor.styles : null);
      restoreElementStyles(dlg, snapToRestore, isMax);
      panelCollapseState.beforeFold = null;
      panelCollapseState.nativeDialog = null;
      removeAttrSafe(dlg, 'data-eprjphys-collapsed');
      removeAttrSafe(dlg, 'data-eprjphys-floating');
    }
    const frm = panelCollapseState.iframe;
    if (frm && panelCollapseState.savedIframeInert !== undefined) {
      try { frm.inert = Boolean(panelCollapseState.savedIframeInert); } catch (err) { recordHostDiagnostic('dom', 'restoreExpandedPanelLayout.restoreInert', err); }
      panelCollapseState.savedIframeInert = undefined;
    }
    tagCollapsedHeader(null);
    panelCollapseState.lastButtonRect = null;
    panelCollapseState.lastButtonTime = 0;
    panelCollapseState.dialog = null;
    panelCollapseState.savedDialogStyles = null;
    panelCollapseState.targetRect = null;
    panelCollapseState.anchor = null;
    if (o.forClose) {
      panelCollapseState.expandingUntil = 0;
      setPanelFsmState(PANEL_STATE.CLOSED);
    } else if (o.enterExpanding) {
      panelCollapseState.expandingUntil = Date.now() + EXPANDING_SETTLE_MS;
      setPanelFsmState(PANEL_STATE.EXPANDING);
    } else {
      panelCollapseState.expandingUntil = 0;
      setPanelFsmState(PANEL_STATE.EXPANDED);
    }
    return true;
  }

  function reclampCollapsedPanel() {
    if (!panelCollapseState.active || !panelCollapseState.dialog) return;
    const hostWin = panelCollapseState.hostWin || (typeof window !== 'undefined' ? window : null);
    if (!hostWin || !hostWin.document) return;
    const hostDoc = hostWin.document;
    const dlgRect = safeRect(panelCollapseState.dialog);
    const curRect =
      (isValidRect(dlgRect, 40, 16) ? dlgRect : null) ||
      safeRect(panelCollapseState.header) ||
      dlgRect;
    if (!curRect) return;
    const anchor = panelCollapseState.anchor;
    if (!anchor) return;
    const clamped = computeCollapsedBarRect({
      width: anchor.preferredWidth,
      height: panelCollapseState.targetRect.height,
      buttonRect: anchor,
      ...getViewportSize(hostWin, hostDoc),
    });
    panelCollapseState.targetRect = clamped;
    if (Math.abs(clamped.left - curRect.left) > 1 || Math.abs(clamped.top - curRect.top) > 1 ||
        Math.abs(curRect.width - clamped.width) > 2) {
      applyDialogPosition(hostWin, hostDoc, panelCollapseState.dialog, clamped);
    }
  }

  function tagCollapsedHeader(parts) {
    const state = panelCollapseState;
    const directBtns = parts && (parts.nativeDialog || !parts.controlsEl) ? parts.buttons : [];
    const frameEls = [];
    if (parts?.header && safeContains(parts.dialog, parts.header)) {
      for (let el = parts.header.parentElement; el && el !== parts.dialog; el = el.parentElement) {
        frameEls.push(el);
      }
    }
    const hiddenEls = parts?.extraElements || [];
    for (const [key, attr] of [['header', 'header'], ['titleEl', 'title'], ['controlsEl', 'controls']]) {
      const node = parts?.[key] || null;
      if (state[key] === node) continue;
      removeAttrSafe(state[key], 'data-eprjphys-collapse-' + attr);
      setAttrSafe(node, 'data-eprjphys-collapse-' + attr, '1');
      state[key] = node;
    }
    for (const [key, nodes, attr] of [['frameEls', frameEls, 'frame'], ['directBtns', directBtns, 'btn'], ['hiddenEls', hiddenEls, 'hidden']]) {
      for (const old of state[key]) {
        if (!nodes.includes(old)) removeAttrSafe(old, 'data-eprjphys-collapse-' + attr);
      }
      for (const node of nodes) {
        if (!state[key].includes(node)) setAttrSafe(node, 'data-eprjphys-collapse-' + attr, '1');
      }
      state[key] = nodes;
    }
  }

  function isDialogCollapsed(hostWin, dialog, iframe) {
    // A short positioning wrapper alone says nothing about the visible panel.
    const content = safeRect(iframe);
    if (content && content.width > 0 && content.height >= PANEL_COLLAPSE_MIN_PX) return false;
    const bounds = safeRect(dialog);
    const style = hostWin.getComputedStyle?.(dialog);
    if (style?.visibility === 'hidden' || style?.display === 'none' || style?.opacity === '0') return false;
    const body = dialog.id?.endsWith('_dialog_box') && iframe?.parentElement;
    // A hidden window has no visible header either. A native positioning
    // anchor can have no box while its absolutely positioned header is live.
    if (bounds && (!bounds.width || !bounds.height)) {
      const header = body && safeRect(body.previousElementSibling);
      if (!header?.width || !header.height) return false;
    }
    if (body && safeContains(body, iframe)) return body.hidden || hostWin.getComputedStyle(body).display === 'none';
    return Boolean(
      content && content.height < PANEL_COLLAPSE_MIN_PX &&
      bounds && bounds.height > 0 && bounds.height < PANEL_COLLAPSE_MIN_PX
    );
  }

  function resolveValidCollapseAnchor(hostDoc, parts, providedBtnRect, dialogRect, headerRect) {
    const liveBtnRect = safeRect(parts.collapseBtn);
    if (isUsablePointRect(providedBtnRect, liveBtnRect)) return providedBtnRect;
    if (
      panelCollapseState.lastButtonRect &&
      Date.now() - panelCollapseState.lastButtonTime < 1500 &&
      isUsablePointRect(panelCollapseState.lastButtonRect, liveBtnRect)
    ) {
      return panelCollapseState.lastButtonRect;
    }
    if (isValidRect(liveBtnRect, 1, 1)) return liveBtnRect;
    const cachedBtn = panelCollapseState.expandedAnchor?.collapseBtnRect;
    if (isValidRect(cachedBtn, 1, 1)) return cachedBtn;
    if (isValidRect(headerRect, 80, 16)) {
      return {
        left: headerRect.right - Math.min(64, Math.max(24, headerRect.width * 0.1)),
        top: headerRect.top,
        width: 28,
        height: headerRect.height,
      };
    }
    const cachedDlg = panelCollapseState.expandedAnchor?.dialogRect;
    if (isValidRect(cachedDlg, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)) {
      return {
        left: cachedDlg.right - 64,
        top: cachedDlg.top,
        width: 28,
        height: COLLAPSED_BAR_DEFAULT_HEIGHT,
      };
    }
    if (isValidRect(dialogRect, 80, 16)) {
      return {
        left: dialogRect.right - Math.min(64, Math.max(24, dialogRect.width * 0.1)),
        top: dialogRect.top,
        width: 28,
        height: Math.min(dialogRect.height, COLLAPSED_BAR_DEFAULT_HEIGHT),
      };
    }
    return null;
  }

  function syncCollapsedPanelLayout(panelId, opts) {
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    if (!hostWin || !hostDoc) return null;
    const parts = resolveHostDialogParts(hostWin, hostDoc, panelId);
    const { iframe, dialog, header, controlsEl, buttons } = parts;
    if (!dialog) return null;
    // Only the tracker that captured the pointer owns this dialog's layout.
    const tracker = header || dialog;
    if (tracker.getAttribute?.('data-eprjphys-tracking') === '1' &&
        tracker !== panelCollapseState.pointerTarget) return null;

    // HARD GUARD: EXPANDING -> COLLAPSING is forbidden while settling an unfold!
    if (panelCollapseState.state === PANEL_STATE.EXPANDING) {
      if (!isDialogCollapsed(hostWin, dialog, iframe)) {
        panelCollapseState.expandingUntil = 0;
        healExpandedDialog(panelId);
        return { collapsed: false };
      }
      if (Date.now() < panelCollapseState.expandingUntil) {
        return { collapsed: false };
      }
    }

    // A hidden iframe is normal during startup, remounts and host tab changes.
    // Observers can confirm a requested fold but must never initiate one.
    if (opts?.requestFold && !panelCollapseState.active) {
      setPanelFsmState(PANEL_STATE.COLLAPSING);
      panelCollapseState.foldRequest = { dialog, iframe, until: Date.now() + 1200 };
    }
    const request = panelCollapseState.foldRequest;
    if (!panelCollapseState.active && (!request || request.dialog !== dialog ||
        request.iframe !== iframe || Date.now() > request.until)) {
      if (panelCollapseState.state === PANEL_STATE.COLLAPSING && (!request || Date.now() > request.until)) {
        panelCollapseState.foldRequest = null;
        setPanelFsmState(PANEL_STATE.EXPANDED);
      }
      return { collapsed: false };
    }
    const collapsed = isDialogCollapsed(hostWin, dialog, iframe);
    if (!collapsed) {
      if (panelCollapseState.active) {
        restoreExpandedPanelLayout(panelId, { enterExpanding: true });
        healExpandedDialog(panelId);
      }
      return { collapsed: false };
    }

    clearPanelSelections(hostWin, iframe);

    if (!header) {
      if (iframe) returnPanelFocus(hostWin, iframe, dialog);
      return { collapsed: true };
    }
    if (panelCollapseState.active && panelCollapseState.dialog === dialog) {
      const controlsChanged = parts.nativeDialog && (panelCollapseState.controlsEl !== controlsEl ||
        panelCollapseState.directBtns.length !== buttons.length ||
        buttons.some((btn, index) => btn !== panelCollapseState.directBtns[index]));
      tagCollapsedHeader(parts);
      if (controlsChanged) {
        // A late-mounted close button needs room without resetting the drag anchor.
        panelCollapseState.anchor.preferredWidth = measureCompactWidth(hostDoc, parts);
      }
      if (dialog.getAttribute?.('data-eprjphys-collapsed') !== '1') {
        setAttrSafe(dialog, 'data-eprjphys-collapsed', '1');
      }
      if (!panelCollapseState.stopDrag) reclampCollapsedPanel();
      const activeEl = hostDoc.activeElement;
      if (activeEl && (activeEl === iframe || activeEl === dialog || safeContains(dialog, activeEl))) {
        returnPanelFocus(hostWin, iframe, dialog);
      }
      return { collapsed: true, rect: panelCollapseState.targetRect };
    }
    if (typeof dialog.getAttribute === 'function' && dialog.getAttribute('data-eprjphys-collapsed') === '1') {
      return { collapsed: true, rect: safeRect(dialog) };
    }

    ensureCollapsedStylesheet(hostDoc);
    const dialogRect = safeRect(dialog);
    const headerRect = safeRect(header);
    const providedBtnRect = opts && opts.buttonRect ? opts.buttonRect : null;
    const buttonRect = resolveValidCollapseAnchor(hostDoc, parts, providedBtnRect, dialogRect, headerRect);

    // Prefer verified pre-fold EXPANDED styles; never snapshot corrupted collapsed coordinates if valid anchor exists.
    const savedStyles =
      (panelCollapseState.beforeFold?.dialog === dialog && panelCollapseState.beforeFold.styles) ||
      (panelCollapseState.expandedAnchor?.dialog === dialog && panelCollapseState.expandedAnchor.styles) ||
      snapshotElementStyles(dialog);

    if (parts.nativeDialog) {
      panelCollapseState.nativeDialog = parts.nativeDialog;
      setAttrSafe(parts.nativeDialog, 'data-eprjphys-native-dialog', '1');
    }
    const position = hostWin.getComputedStyle?.(dialog)?.position;
    if (position && position !== 'absolute' && position !== 'fixed') {
      setAttrSafe(dialog, 'data-eprjphys-floating', '1');
    }
    // Measure after switching to the compact styles. Otherwise a hidden close
    // control contributes zero width, and the native maximum clips its icon.
    setAttrSafe(dialog, 'data-eprjphys-collapsed', '1');
    tagCollapsedHeader(parts);
    const targetWidth = measureCompactWidth(hostDoc, parts);
    const targetHeight =
      (headerRect && headerRect.height > 0 && headerRect.height < PANEL_COLLAPSE_MIN_PX
        ? headerRect.height
        : 0) ||
      (dialogRect && dialogRect.height > 0 && dialogRect.height < PANEL_COLLAPSE_MIN_PX
        ? dialogRect.height
        : COLLAPSED_BAR_DEFAULT_HEIGHT);

    const { viewportWidth, viewportHeight } = getViewportSize(hostWin, hostDoc);
    const rect = computeCollapsedBarRect({
      width: targetWidth,
      height: targetHeight,
      buttonRect,
      dialogRect: isValidRect(dialogRect, 80, 16) ? dialogRect : panelCollapseState.expandedAnchor?.dialogRect,
      viewportWidth,
      viewportHeight,
    });

    applyDialogPosition(hostWin, hostDoc, dialog, rect);

    setPanelFsmState(PANEL_STATE.COLLAPSED);
    panelCollapseState.foldRequest = null;
    panelCollapseState.hostWin = hostWin;
    panelCollapseState.hostDoc = hostDoc;
    panelCollapseState.dialog = dialog;
    panelCollapseState.iframe = iframe;
    panelCollapseState.savedDialogStyles = savedStyles;
    panelCollapseState.targetRect = rect;
    panelCollapseState.anchor = {
      left: rect.anchorX, top: rect.anchorY, width: 0, height: 0, preferredWidth: targetWidth,
    };
    if (iframe) {
      try {
        if (panelCollapseState.savedIframeInert === undefined) {
          panelCollapseState.savedIframeInert = Boolean(iframe.inert);
        }
        iframe.inert = true;
      } catch (err) {
        recordHostDiagnostic('dom', 'syncCollapsedPanelLayout.setInert', err);
      }
    }

    detachCollapsedWatchers();
    if (typeof hostWin.addEventListener === 'function') {
      panelCollapseState.resizeHandler = () => reclampCollapsedPanel();
      try {
        hostWin.addEventListener('resize', panelCollapseState.resizeHandler);
      } catch (err) {
        recordHostDiagnostic('dom', 'syncCollapsedPanelLayout.addResize', err);
      }
    }
    if (typeof dialog.addEventListener === 'function') {
      panelCollapseState.collapsedFocusHandler = () => {
        if (!panelCollapseState.active) return;
        const release = () => {
          if (!panelCollapseState.active) return;
          const activeEl = hostDoc.activeElement;
          if (activeEl && (activeEl === iframe || activeEl === dialog || safeContains(dialog, activeEl))) {
            returnPanelFocus(hostWin, iframe, dialog);
          }
        };
        if (typeof setTimeout === 'function') setTimeout(release, 0);
        else release();
      };
      try {
        dialog.addEventListener('focusin', panelCollapseState.collapsedFocusHandler, true);
      } catch (err) {
        recordHostDiagnostic('dom', 'syncCollapsedPanelLayout.addFocusin', err);
      }
    }
    /* @@BEGIN_DEV_HOST_DOM */
    const keyTarget = typeof hostWin.addEventListener === 'function' ? hostWin : hostDoc;
    if (typeof keyTarget.addEventListener === 'function') {
      panelCollapseState.collapsedKeyHandler = (ev) => {
        if (!panelCollapseState.active || ev?.key !== 'Escape' || ev.__eprjphysForwarded ||
            ev.defaultPrevented || ev.isComposing || ev.repeat) return;
        // Let native canvas and editor events through. Only reroute keys lost
        // to the folded panel or to the unfocused host document/window.
        const target = ev.target;
        const unowned = target === hostWin || target === hostDoc ||
          target === hostDoc.body || target === hostDoc.documentElement;
        if (!unowned && target !== iframe && target !== dialog && !safeContains(dialog, target)) return;
        // Keep the original, trusted key event for EDA's native PCB dispatcher.
        // Only older hosts without the native modal wrapper need a canvas relay.
        const root = dialog.closest?.(EDA_PANEL_ROOT);
        if (root && hostWin.getComputedStyle?.(root)?.display === 'grid') {
          returnPanelFocus(hostWin, iframe, dialog);
          return;
        }
        returnPanelFocus(hostWin, iframe, dialog, null, (win, doc, canvas) => {
          if (!canvas) return;
          ev.preventDefault?.();
          ev.stopImmediatePropagation?.();
          dispatchEscapeToHostCanvas(win, doc, canvas);
        });
      };
      try {
        keyTarget.addEventListener('keydown', panelCollapseState.collapsedKeyHandler, true);
        panelCollapseState.collapsedKeyTarget = keyTarget;
      } catch (err) {
        recordHostDiagnostic('dom', 'syncCollapsedPanelLayout.addKeydown', err);
      }
    }
    /* @@END_DEV_HOST_DOM */
    if (typeof hostWin.MutationObserver === 'function') {
      try {
        const mo = new hostWin.MutationObserver(() => {
          if (!panelCollapseState.active || panelCollapseState.reapplying || !panelCollapseState.dialog) return;
          const curStyle = hostWin.getComputedStyle?.(dialog);
          if (curStyle?.display === 'none' || dialog.hidden === true || dialog.isConnected === false) {
            restoreExpandedPanelLayout(panelId, { forClose: true });
            return;
          }
          if (iframe && !isDialogCollapsed(hostWin, dialog, iframe)) {
            restoreExpandedPanelLayout(panelId, { enterExpanding: true });
            healExpandedDialog(panelId);
            return;
          }
          if (!panelCollapseState.stopDrag) reclampCollapsedPanel();
          // Discard our own style mutations, including fractional host rounding.
          mo.takeRecords();
        });
        mo.observe(dialog, { attributes: true, attributeFilter: ['style', 'class', 'hidden'] });
        panelCollapseState.mutationObserver = mo;
      } catch (err) {
        recordHostDiagnostic('dom', 'syncCollapsedPanelLayout.mutationObserver', err);
      }
    }
    // Including iframe-only operation: a display:none child may never receive
    // its own resize event or a button callback from the extension worker.
    returnPanelFocus(hostWin, iframe, dialog);
    return { collapsed: true, rect };
  }

  function measureCompactWidth(hostDoc, parts) {
    return computeCollapsedBarWidth({
      titleWidth: measureTitleIntrinsicWidth(hostDoc, parts.titleEl) || 68,
      controlsWidth: measureControlsWidth(parts.controlsEl, parts.buttons) || 96,
    });
  }

  function scheduleCollapsedPanelSync(panelId, opts) {
    if (typeof window === 'undefined') return;
    clearScheduledCollapsedSyncTimers();
    syncCollapsedPanelLayout(panelId, { ...opts, requestFold: true });
    if (typeof setTimeout === 'function') {
      const delays = [0, 32, 100, 250];
      for (let i = 0; i < delays.length; i += 1) {
        const tid = setTimeout(() => {
          syncCollapsedPanelLayout(panelId, opts);
        }, delays[i]);
        panelCollapseState.syncTimers.push(tid);
      }
    }
  }

  function releaseHostFocusToCanvas(panelId, requireCollapsed) {
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    if (!hostDoc) return false;
    const { iframe, dialog } = resolveHostDialogParts(hostWin, hostDoc, panelId);
    const root = panelCollapseState.dialog || dialog;
    if (requireCollapsed && (!iframe || !isElementVisuallyCollapsed(hostWin, iframe))) return false;
    return returnPanelFocus(hostWin, iframe, root);
  }

