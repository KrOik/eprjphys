  function ensureCollapsedStylesheet(hostDoc) {
    if (isStoreHostDomDisabled()) return;
    /* @@BEGIN_DEV_HOST_DOM */
    if (!hostDoc || typeof hostDoc.createElement !== 'function') return;
    try {
      const existing = hostDoc.getElementById?.(COLLAPSED_STYLE_ID);
      if (existing) {
        if (existing.textContent !== COLLAPSED_BAR_CSS) existing.textContent = COLLAPSED_BAR_CSS;
        return;
      }
      const parent = hostDoc.head || hostDoc.documentElement || hostDoc.body;
      if (!parent || typeof parent.appendChild !== 'function') return;
      const styleEl = hostDoc.createElement('style');
      styleEl.id = COLLAPSED_STYLE_ID;
      styleEl.textContent = COLLAPSED_BAR_CSS;
      parent.appendChild(styleEl);
    } catch (_eCss) {
      // Ignore style injection errors in restricted mock DOMs
    }
    /* @@END_DEV_HOST_DOM */
  }

  function setAttrSafe(el, name, val) {
    if (isStoreHostDomDisabled()) return;
    if (!el || typeof el.setAttribute !== 'function') return;
    try {
      el.setAttribute(name, val);
    } catch (err) {
      recordHostDiagnostic('dom', 'setAttrSafe:' + name, err);
    }
  }

  function removeAttrSafe(el, name) {
    if (isStoreHostDomDisabled()) return;
    if (!el || typeof el.removeAttribute !== 'function') return;
    try {
      el.removeAttribute(name);
    } catch (err) {
      recordHostDiagnostic('dom', 'removeAttrSafe:' + name, err);
    }
  }

  function setStyleImportant(el, cssProp, jsProp, val) {
    if (isStoreHostDomDisabled()) return;
    /* @@BEGIN_DEV_HOST_DOM */
    if (!el || !el.style) return;
    try {
      if (typeof el.style.setProperty === 'function') {
        el.style.setProperty(cssProp, val, 'important');
        return;
      }
    } catch (err) {
      recordHostDiagnostic('dom', 'setStyleImportant.setProperty:' + cssProp, err);
    }
    try {
      el.style[jsProp] = val;
    } catch (err) {
      recordHostDiagnostic('dom', 'setStyleImportant.assign:' + jsProp, err);
    }
    /* @@END_DEV_HOST_DOM */
  }

  function setStyleNormal(el, cssProp, jsProp, val) {
    if (isStoreHostDomDisabled()) return;
    /* @@BEGIN_DEV_HOST_DOM */
    if (!el || !el.style) return;
    try {
      if (typeof el.style.setProperty === 'function' && typeof el.style.removeProperty === 'function') {
        if (val) el.style.setProperty(cssProp, val, '');
        else el.style.removeProperty(cssProp);
        return;
      }
    } catch (err) {
      recordHostDiagnostic('dom', 'setStyleNormal.setProperty:' + cssProp, err);
    }
    try {
      el.style[jsProp] = val || '';
    } catch (err) {
      recordHostDiagnostic('dom', 'setStyleNormal.assign:' + jsProp, err);
    }
    /* @@END_DEV_HOST_DOM */
  }

  function snapshotElementStyles(el) {
    const snap = {};
    if (!el || !el.style) return snap;
    for (let i = 0; i < DIALOG_STYLE_PROPS.length; i += 1) {
      const [cssProp, jsProp] = DIALOG_STYLE_PROPS[i];
      const priority =
        typeof el.style.getPropertyPriority === 'function'
          ? el.style.getPropertyPriority(cssProp)
          : '';
      snap[jsProp] = {
        value: el.style[jsProp] || '',
        priority: priority || '',
      };
    }
    return snap;
  }

  function restoreElementStyles(el, snap, maximized) {
    if (isStoreHostDomDisabled()) return;
    if (!el || !el.style) return;
    try {
      if (typeof el.style.removeProperty === 'function') {
        el.style.removeProperty('--eprjphys-collapsed-w');
      }
    } catch (err) {
      recordHostDiagnostic('dom', 'restoreElementStyles.removeCollapsedVar', err);
    }
    for (let i = 0; i < DIALOG_STYLE_PROPS.length; i += 1) {
      const [cssProp, jsProp] = DIALOG_STYLE_PROPS[i];
      const curPrio = typeof el.style.getPropertyPriority === 'function'
        ? el.style.getPropertyPriority(cssProp)
        : '';
      // Maximizing may already have replaced left/top. Preserve host changes
      // while removing any !important overrides still left by the compact bar.
      if (maximized && curPrio !== 'important') continue;
      if (!snap) {
        if (curPrio === 'important') {
          setStyleNormal(el, cssProp, jsProp, '');
        }
        continue;
      }
      const entry = snap[jsProp];
      const val = entry && typeof entry === 'object' ? entry.value : (entry != null ? entry : '');
      const prio = entry && typeof entry === 'object' ? entry.priority : '';
      try {
        if (typeof el.style.setProperty === 'function' && typeof el.style.removeProperty === 'function') {
          if (val) {
            el.style.setProperty(cssProp, val, prio || '');
          } else {
            el.style.removeProperty(cssProp);
          }
        } else {
          el.style[jsProp] = val;
        }
      } catch (err) {
        recordHostDiagnostic('dom', 'restoreElementStyles:' + cssProp, err);
      }
    }
  }

  function viewportToDialogCssCoords(hostWin, hostDoc, dialog, rect) {
    let cssLeft = rect.left;
    let cssTop = rect.top;
    let cssWidth = rect.width;
    try {
      const parent = dialog.offsetParent;
      const offset = safeRect(parent);
      if (offset && parent !== hostDoc.body && parent !== hostDoc.documentElement) {
        // Pointer positions are viewport pixels. CSS left/top are relative to
        // the scrolled padding edge, possibly inside a scaled host container.
        const sx = (parent.offsetWidth && offset.width / parent.offsetWidth) || 1;
        const sy = (parent.offsetHeight && offset.height / parent.offsetHeight) || 1;
        cssLeft = (rect.left - offset.left) / sx + (parent.scrollLeft || 0) - (parent.clientLeft || 0);
        cssTop = (rect.top - offset.top) / sy + (parent.scrollTop || 0) - (parent.clientTop || 0);
        cssWidth = rect.width / sx;
      } else if (hostWin.getComputedStyle?.(dialog)?.position === 'absolute') {
        cssLeft += hostWin.scrollX || 0;
        cssTop += hostWin.scrollY || 0;
      }
    } catch (_ePos) {
      // Fall back to direct viewport coords
    }
    return { cssLeft, cssTop, cssWidth };
  }

  function applyDialogPosition(hostWin, hostDoc, dialog, rect) {
    if (isStoreHostDomDisabled()) return;
    if (!dialog || !dialog.style || !rect) return;
    const { cssLeft, cssTop, cssWidth } = viewportToDialogCssCoords(hostWin, hostDoc, dialog, rect);
    panelCollapseState.reapplying = true;
    try {
      try {
        if (typeof dialog.style.setProperty === 'function') {
          dialog.style.setProperty('--eprjphys-collapsed-w', cssWidth + 'px');
        }
      } catch (err) {
        recordHostDiagnostic('dom', 'applyDialogPosition.setCollapsedVar', err);
      }
      // Native EDA persists inline dimensions across window lifetimes. Its
      // compact width comes solely from the scoped stylesheet and variable.
      if (!panelCollapseState.nativeDialog) {
        setStyleImportant(dialog, 'width', 'width', cssWidth + 'px');
        setStyleImportant(dialog, 'min-width', 'minWidth', '0px');
        setStyleImportant(dialog, 'max-width', 'maxWidth', cssWidth + 'px');
      }
      setStyleImportant(dialog, 'left', 'left', Math.round(cssLeft) + 'px');
      setStyleImportant(dialog, 'top', 'top', Math.round(cssTop) + 'px');
      setStyleImportant(dialog, 'right', 'right', 'auto');
      setStyleImportant(dialog, 'bottom', 'bottom', 'auto');
      setStyleImportant(dialog, 'margin', 'margin', '0px');
      setStyleImportant(dialog, 'transform', 'transform', 'none');
    } finally {
      panelCollapseState.reapplying = false;
    }
  }

  function getViewportSize(hostWin, hostDoc) {
    const vw =
      (hostWin && Number.isFinite(hostWin.innerWidth) && hostWin.innerWidth > 0 ? hostWin.innerWidth : 0) ||
      (hostDoc && hostDoc.documentElement && Number.isFinite(hostDoc.documentElement.clientWidth)
        ? hostDoc.documentElement.clientWidth
        : 0) ||
      1280;
    const vh =
      (hostWin && Number.isFinite(hostWin.innerHeight) && hostWin.innerHeight > 0 ? hostWin.innerHeight : 0) ||
      (hostDoc && hostDoc.documentElement && Number.isFinite(hostDoc.documentElement.clientHeight)
        ? hostDoc.documentElement.clientHeight
        : 0) ||
      800;
    return { viewportWidth: vw, viewportHeight: vh };
  }

  function clearTimerList(list) {
    if (!Array.isArray(list)) return [];
    for (let i = 0; i < list.length; i += 1) {
      try {
        if (typeof clearTimeout === 'function') {
          clearTimeout(list[i]);
        }
      } catch (err) {
        recordHostDiagnostic('timer', 'clearTimerList', err);
      }
    }
    return [];
  }

  function clearScheduledCollapsedSyncTimers() {
    panelCollapseState.syncTimers = clearTimerList(panelCollapseState.syncTimers);
  }

  function clearScheduledSettleTimers() {
    panelCollapseState.settleTimers = clearTimerList(panelCollapseState.settleTimers);
  }

  function resolveVisibleExpandedRect(dialog, nativeDialog) {
    const dlgRect = safeRect(dialog);
    const innerRect = nativeDialog ? safeRect(nativeDialog) : null;
    return (
      (isValidRect(dlgRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT) ? dlgRect : null) ||
      (isValidRect(innerRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT) ? innerRect : null) ||
      innerRect ||
      dlgRect
    );
  }

  function captureExpandedAnchor(hostWin, hostDoc, parts) {
    if (!parts || !parts.dialog) return null;
    const { dialog, iframe, header, collapseBtn, nativeDialog } = parts;
    if (dialog.getAttribute?.('data-eprjphys-collapsed') === '1') return panelCollapseState.expandedAnchor;
    if (nativeDialog?.dataset?.maximized === 'true') return panelCollapseState.expandedAnchor;
    if (isDialogCollapsed(hostWin, dialog, iframe)) return panelCollapseState.expandedAnchor;

    const visRect = resolveVisibleExpandedRect(dialog, nativeDialog);
    const dlgRect = safeRect(dialog);
    const hdrRect = safeRect(header);
    const btnRect = safeRect(collapseBtn);
    if (!isValidRect(visRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)) {
      return panelCollapseState.expandedAnchor;
    }

    const viewport = getViewportSize(hostWin, hostDoc);
    const onScreen =
      visRect.left >= -2 &&
      visRect.top >= -2 &&
      visRect.right <= viewport.viewportWidth + 2 &&
      visRect.bottom <= viewport.viewportHeight + 2;
    const nativeWNum = parsePositivePx(nativeDialog?.style?.width);
    const nativeHNum = parsePositivePx(nativeDialog?.style?.height);
    const existing = panelCollapseState.expandedAnchor;
    // Never overwrite a valid on-screen anchor with an offscreen rect.
    if (!onScreen && existing && existing.dialog === dialog && existing.onScreen) {
      return existing;
    }

    const styles = snapshotElementStyles(dialog);
    const resolvedNativeWidth =
      nativeWNum >= EXPANDED_MIN_WIDTH
        ? nativeDialog.style.width
        : (nativeDialog && visRect.width >= EXPANDED_MIN_WIDTH
            ? Math.round(visRect.width) + 'px'
            : (existing?.dialog === dialog ? existing.nativeWidth : ''));
    const resolvedNativeHeight =
      nativeHNum >= EXPANDED_MIN_HEIGHT
        ? nativeDialog.style.height
        : (nativeDialog && visRect.height >= EXPANDED_MIN_HEIGHT
            ? Math.round(visRect.height) + 'px'
            : (existing?.dialog === dialog ? existing.nativeHeight : ''));
    const anchor = {
      dialog,
      styles,
      nativeWidth: resolvedNativeWidth,
      nativeHeight: resolvedNativeHeight,
      dialogRect: isValidRect(dlgRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT) ? dlgRect : visRect,
      visibleRect: visRect,
      headerRect: isValidRect(hdrRect, 80, 16) ? hdrRect : null,
      collapseBtnRect: isValidRect(btnRect, 1, 1) ? btnRect : null,
      viewportWidth: viewport.viewportWidth,
      viewportHeight: viewport.viewportHeight,
      onScreen,
    };
    panelCollapseState.expandedAnchor = anchor;
    return anchor;
  }

  function healExpandedDialog(panelId) {
    const { hostWin, hostDoc } = getHostWindowAndDoc(panelId);
    if (!hostWin || !hostDoc) return false;
    if (
      panelCollapseState.state === PANEL_STATE.COLLAPSED ||
      panelCollapseState.state === PANEL_STATE.DRAGGING_COLLAPSED ||
      panelCollapseState.state === PANEL_STATE.COLLAPSING
    ) {
      return false;
    }
    const parts = resolveHostDialogParts(hostWin, hostDoc, panelId);
    const { dialog, iframe, header, nativeDialog, body } = parts;
    if (!dialog || dialog.isConnected === false) return false;

    const csDlg = hostWin.getComputedStyle?.(dialog);
    if (csDlg && csDlg.display === 'none') return false;
    if (isDialogCollapsed(hostWin, dialog, iframe)) return false;

    // Strip any stray collapsed attrs or !important overrides left behind on an expanded dialog.
    // Legacy hosts may use a generic box ID. The iframe body still belongs
    // to the native window, whose maximize geometry must survive late timers.
    const isMax = (nativeDialog || iframe?.parentElement?.parentElement)?.dataset?.maximized === 'true';
    if (dialog.getAttribute?.('data-eprjphys-collapsed') === '1') {
      removeAttrSafe(dialog, 'data-eprjphys-collapsed');
      removeAttrSafe(dialog, 'data-eprjphys-floating');
      if (nativeDialog) removeAttrSafe(nativeDialog, 'data-eprjphys-native-dialog');
      tagCollapsedHeader(null);
      restoreElementStyles(dialog, null, isMax);
    } else if (dialog.style) {
      for (let i = 0; i < DIALOG_STYLE_PROPS.length; i += 1) {
        const [cssProp, jsProp] = DIALOG_STYLE_PROPS[i];
        if (dialog.style.getPropertyPriority?.(cssProp) === 'important') {
          setStyleNormal(dialog, cssProp, jsProp, '');
        }
      }
      try { dialog.style.removeProperty?.('--eprjphys-collapsed-w'); } catch (err) { recordHostDiagnostic('dom', 'healExpandedDialog.removeCollapsedVar', err); }
    }

    if (isMax) {
      if (panelCollapseState.state === PANEL_STATE.EXPANDING) {
        panelCollapseState.expandingUntil = 0;
        setPanelFsmState(PANEL_STATE.EXPANDED);
      }
      return true;
    }

    const viewport = getViewportSize(hostWin, hostDoc);
    const { viewportWidth: vw, viewportHeight: vh } = viewport;
    const margin = COLLAPSED_BAR_VIEWPORT_MARGIN;
    const sizeTarget = nativeDialog || dialog;
    const bodyVisible = Boolean(
      (!body || (!body.hidden && hostWin.getComputedStyle?.(body)?.display !== 'none')) &&
      (!iframe || hostWin.getComputedStyle?.(iframe)?.display !== 'none')
    );

    // Heal collapsed/degenerate expanded size on both native and non-native dialogs when body is visible.
    let visRect = resolveVisibleExpandedRect(dialog, nativeDialog);
    if (bodyVisible && !isValidRect(visRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)) {
      const anchor = panelCollapseState.expandedAnchor;
      const healW = Math.min(
        parsePositivePx(anchor?.nativeWidth) || anchor?.visibleRect?.width || EXPANDED_DEFAULT_WIDTH,
        Math.max(EXPANDED_MIN_WIDTH, vw - margin * 2),
      );
      const healH = Math.min(
        parsePositivePx(anchor?.nativeHeight) || anchor?.visibleRect?.height || EXPANDED_DEFAULT_HEIGHT,
        Math.max(EXPANDED_MIN_HEIGHT, vh - margin * 2),
      );
      setStyleNormal(sizeTarget, 'width', 'width', Math.round(healW) + 'px');
      setStyleNormal(sizeTarget, 'height', 'height', Math.round(healH) + 'px');
      visRect = resolveVisibleExpandedRect(dialog, nativeDialog);
    }

    const hdrRect = safeRect(header);
    const ctrlRect = safeRect(parts.controlsEl) || safeRect(parts.closeBtn) || safeRect(parts.collapseBtn);
    const fitsW = isValidRect(visRect, 1, 1) && visRect.width <= vw - margin * 2;
    const fitsH = isValidRect(visRect, 1, 1) && visRect.height <= vh - margin * 2;
    const controlsOffscreen = Boolean(
      isValidRect(ctrlRect, 1, 1) &&
      (ctrlRect.left < -1 || ctrlRect.top < -1 || ctrlRect.right > vw + 1 || ctrlRect.bottom > vh + 1)
    );
    const boxOffscreen =
      !isValidRect(visRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT) ||
      (fitsW ? (visRect.left < -1 || visRect.right > vw + 1) : (visRect.left < -1 || visRect.left > margin + 2)) ||
      (fitsH ? (visRect.top < -1 || visRect.bottom > vh + 1) : (visRect.top < -1 || visRect.top > margin + 2));
    const hdrOffscreen = Boolean(
      isValidRect(hdrRect, 1, 1) &&
      (hdrRect.left < -1 || hdrRect.top < -1 || hdrRect.right > vw + 1 || hdrRect.bottom > vh + 1)
    );

    if (boxOffscreen || hdrOffscreen || controlsOffscreen) {
      const anchor = panelCollapseState.expandedAnchor;
      const maxAvailW = Math.max(EXPANDED_MIN_WIDTH, vw - margin * 2);
      const maxAvailH = Math.max(EXPANDED_MIN_HEIGHT, vh - margin * 2);
      let w = isValidRect(visRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)
        ? visRect.width
        : (anchor?.visibleRect?.width || Math.min(EXPANDED_DEFAULT_WIDTH, maxAvailW));
      let h = isValidRect(visRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)
        ? visRect.height
        : (anchor?.visibleRect?.height || Math.min(EXPANDED_DEFAULT_HEIGHT, maxAvailH));

      // On narrow / DPI-scaled viewports, clamp oversized dialog dimensions so right-edge controls stay reachable.
      if (w > maxAvailW) {
        w = maxAvailW;
        setStyleNormal(sizeTarget, 'width', 'width', Math.round(w) + 'px');
      }
      if (h > maxAvailH) {
        h = maxAvailH;
        setStyleNormal(sizeTarget, 'height', 'height', Math.round(h) + 'px');
      }

      const seedRect = anchor && anchor.dialog === dialog && anchor.onScreen && isValidRect(anchor.visibleRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT)
        ? { left: anchor.visibleRect.left, top: anchor.visibleRect.top, width: w, height: h }
        : (isValidRect(visRect, EXPANDED_MIN_WIDTH, EXPANDED_MIN_HEIGHT) && visRect.left > -w && visRect.top > -h
            ? { left: visRect.left, top: visRect.top, width: w, height: h }
            : { left: Math.round((vw - w) / 2), top: Math.round((vh - h) / 2), width: w, height: h });
      const clamped = clampRectToViewport(seedRect, viewport, margin);

      // Ensure dialog has a positioned origin and clean transform before applying healed coords.
      const pos = hostWin.getComputedStyle?.(dialog)?.position;
      if (pos && pos !== 'fixed' && pos !== 'absolute') {
        setStyleNormal(dialog, 'position', 'position', 'fixed');
      }
      setStyleNormal(dialog, 'transform', 'transform', 'none');
      setStyleNormal(dialog, 'right', 'right', 'auto');
      setStyleNormal(dialog, 'bottom', 'bottom', 'auto');
      setStyleNormal(dialog, 'margin', 'margin', '0px');
      const { cssLeft, cssTop } = viewportToDialogCssCoords(hostWin, hostDoc, dialog, clamped);
      setStyleNormal(dialog, 'left', 'left', Math.round(cssLeft) + 'px');
      setStyleNormal(dialog, 'top', 'top', Math.round(cssTop) + 'px');
    }

    // Ensure dialog, inner nativeDialog, and header are not stuck invisible or non-interactive.
    for (const el of [dialog, nativeDialog, header]) {
      if (!el || !el.style) continue;
      if (el.style.pointerEvents === 'none') setStyleNormal(el, 'pointer-events', 'pointerEvents', '');
      if (el.style.visibility === 'hidden') setStyleNormal(el, 'visibility', 'visibility', '');
      if (el.style.opacity === '0') setStyleNormal(el, 'opacity', 'opacity', '');
    }

    if (panelCollapseState.state === PANEL_STATE.EXPANDING || panelCollapseState.state === PANEL_STATE.CLOSED || panelCollapseState.state === PANEL_STATE.HIDDEN_FOLDED) {
      panelCollapseState.expandingUntil = 0;
      setPanelFsmState(PANEL_STATE.EXPANDED);
    }
    captureExpandedAnchor(hostWin, hostDoc, parts);
    return true;
  }

  function scheduleExpandedSelfHeal(panelId) {
    clearScheduledSettleTimers();
    const seq = panelCollapseState.transitionSeq;
    const runHeal = () => {
      if (panelCollapseState.transitionSeq !== seq && panelCollapseState.state !== PANEL_STATE.EXPANDING && panelCollapseState.state !== PANEL_STATE.EXPANDED) {
        return;
      }
      healExpandedDialog(panelId);
    };
    if (typeof Promise === 'function') {
      Promise.resolve().then(runHeal);
    }
    if (typeof setTimeout === 'function') {
      const delays = [0, 40, 120, 260];
      for (let i = 0; i < delays.length; i += 1) {
        const tid = setTimeout(runHeal, delays[i]);
        panelCollapseState.settleTimers.push(tid);
      }
    }
  }

