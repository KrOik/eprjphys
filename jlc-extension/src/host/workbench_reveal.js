  const PANEL_ID = 'eprjphys_main_panel';
  let panelOpenedOnce = false;
  let revealInFlight = null;

  function onWindowButton(button) {
    if (typeof window !== 'undefined') {
      const shared = getSharedController(window, PANEL_ID);
      if (shared?.isAlive()) shared.onButtonCallback(button);
      else handleHostButtonCallback(PANEL_ID, button);
    }
    if (button !== 'close') return;
    panelOpenedOnce = false;
    hostLease.notePanelClosed();
  }

  function eprjphysWorkbenchReveal() {
    if (!revealInFlight) {
      revealInFlight = revealWorkbench().finally(() => { revealInFlight = null; });
    }
    return revealInFlight;
  }

  async function revealWorkbench() {
    let frames;
    try { frames = typeof eda !== 'undefined' && eda?.sys_IFrame; } catch (err) { recordHostDiagnostic('eda', 'revealWorkbench.sys_IFrame', err); }
    if (!frames) {
      showInfo('当前环境不支持工作台窗口，请在 EDA 专业版 4.1+ 中运行。', 'EprjPhys');
      return false;
    }

    // Only an in-process PCB canvas can accept focus and a forwarded Escape.
    // SDK workers and isolated PCB frames use the hide/show command exclusively.
    const directCanvas = typeof window !== 'undefined' && !!window.document &&
      Boolean(findHostCanvasFocusTarget(window.document, null));
    if (directCanvas && panelOpenedOnce && panelCollapseState.active) {
      const parts = resolveHostDialogParts(window, window.document, PANEL_ID);
      if (parts.collapseBtn?.click && isDialogCollapsed(window, parts.dialog, parts.iframe)) {
        parts.collapseBtn.click();
        scheduleExpandedSelfHeal(PANEL_ID);
        return true;
      }
    }
    // Reuse the live iframe. A worker restart can leave a window behind, and
    // EDA may have closed a known window without delivering its close callback.
    const show = () => frames.showIFrame?.(PANEL_ID);
    const open = () => frames.openIFrame?.('/iframe/index.html', 1080, 720, PANEL_ID, {
      title: 'EprjPhys',
      grayscaleMask: false,
      maximizeButton: true,
      resizable: true,
      minimizeButton: directCanvas,
      minimizeStyle: 'constricted',
      buttonCallbackFn: onWindowButton,
      onBeforeCloseCallFn: () => {
        onWindowButton('close');
        return true;
      },
    });
    for (const act of panelOpenedOnce ? [show, open] : [open, show]) {
      let timeout;
      try {
        // Subscribe directly to the SDK's promise, which may live in a
        // different realm. Give its settled callbacks priority over timeout.
        const ok = await new Promise((resolve, reject) => {
          const request = act();
          if (!request?.then) return resolve(request);
          request.then(resolve, reject);
          timeout = setTimeout(() => Promise.resolve().then(() => resolve(null)), 5000);
        });
        if (ok === null) break; // Unknown result. Do not issue a competing request.
        if (ok !== true) continue;
        if (typeof window !== 'undefined' && window.document) {
          const { iframe } = findHostPanelIframe(window.document, PANEL_ID);
          if (iframe) {
            if (act === show) {
              try { iframe.contentWindow?.EprjPhysShell?.markPanelExpanded?.(); } catch (err) { recordHostDiagnostic('dom', 'revealWorkbench.markPanelExpanded', err); }
              getSharedController(window, PANEL_ID)?.onButtonCallback('restore');
            }
            scheduleAttachHeaderPointerTracker(PANEL_ID);
          }
        }
        panelOpenedOnce = true;
        hostLease.notePanelOpened();
        const panelBridgeOrigin = getSavedBridgeUrl();
        if (panelBridgeOrigin && isLoopbackEndpointUrl(panelBridgeOrigin)) {
          const cachedTok = bridgeSessionTokens.get(panelBridgeOrigin);
          if (cachedTok && cachedTok.token) {
            publishBridgeSessionToken(panelBridgeOrigin, cachedTok.token, cachedTok.instanceId);
          } else {
            fetchBridgeSessionToken(panelBridgeOrigin).catch(() => {});
          }
        }
        return true;
      } catch (_) {
        // A duplicate open may reject instead of returning false.
      } finally {
        clearTimeout(timeout);
      }
    }
    if (directCanvas) {
      const { iframe, dialog } = resolveHostDialogParts(window, window.document, PANEL_ID);
      if (iframe && dialog && dialog.isConnected && !isDialogCollapsed(window, dialog, iframe)) {
        scheduleAttachHeaderPointerTracker(PANEL_ID);
        getSharedController(window, PANEL_ID)?.revealHeal?.();
        healExpandedDialog(PANEL_ID);
        scheduleExpandedSelfHeal(PANEL_ID);
        panelOpenedOnce = true;
        hostLease.notePanelOpened();
        return true;
      }
    }
    showInfo('EDA 未能显示 EprjPhys 工作台，请从顶栏菜单重试。', 'EprjPhys');
    return false;
  }
