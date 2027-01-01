  const PANEL_STATE = Object.freeze({
    CLOSED: 'CLOSED',
    EXPANDED: 'EXPANDED',
    COLLAPSING: 'COLLAPSING',
    COLLAPSED: 'COLLAPSED',
    DRAGGING_COLLAPSED: 'DRAGGING_COLLAPSED',
    EXPANDING: 'EXPANDING',
    HIDDEN_FOLDED: 'HIDDEN_FOLDED',
  });
  const PANEL_CONTROLLER_SLOT = '__EPRJPHYS_PANEL_CONTROLLER__';
  const PANEL_FOLDED_STORAGE_KEY = 'eprjphys_panel_folded';
  const PANEL_GEOMETRY_STORAGE_KEY = 'eprjphys_panel_geometry';
  const EXPANDED_MIN_WIDTH = 320;
  const EXPANDED_MIN_HEIGHT = 240;
  const EXPANDED_DEFAULT_WIDTH = 1080;
  const EXPANDED_DEFAULT_HEIGHT = 720;
  const EXPANDING_SETTLE_MS = 450;
  const COLLAPSED_BAR_MIN_WIDTH = 144;
  const COLLAPSED_BAR_MAX_WIDTH = 256;
  const COLLAPSED_BAR_DEFAULT_WIDTH = 160;
  const COLLAPSED_BAR_DEFAULT_HEIGHT = 36;
  const COLLAPSED_BAR_VIEWPORT_MARGIN = 8;
  const COLLAPSED_HEADER_GAP_PX = 6;
  const COLLAPSED_HEADER_PAD_X_PX = 14;
  const COLLAPSED_TITLE_SAFETY_PX = 4;
  let COLLAPSED_STYLE_ID = '';
  /* @@BEGIN_DEV_HOST_DOM */
  COLLAPSED_STYLE_ID = 'eprjphys-collapsed-panel-style';
  /* @@END_DEV_HOST_DOM */
  const DIALOG_CONTAINER_SELECTOR =
    '[role="dialog"], .dialog, .modal, .window, .iframe-window, .eda-dialog, .el-dialog, .ant-modal, [class*="dialog"], [class*="modal"], [class*="window"]';
  const HEADER_SELECTOR =
    '[class*="header"], [class*="titlebar"], [class*="title-bar"], [class*="title_bar"], .dialog-header, .window-header, .modal-header, header';
  const DIALOG_STYLE_PROPS = [
    ['width', 'width'],
    ['min-width', 'minWidth'],
    ['max-width', 'maxWidth'],
    ['left', 'left'],
    ['top', 'top'],
    ['right', 'right'],
    ['bottom', 'bottom'],
    ['margin', 'margin'],
    ['margin-left', 'marginLeft'],
    ['margin-top', 'marginTop'],
    ['transform', 'transform'],
  ];
  // EDA 4.1 considers every visible flex modal a keyboard dialog, including
  // folded extensions. Its PCB frame checks this independently of DOM focus.
  const EDA_PANEL_ROOT = '#eprjphys_main_panel[data-render="react"]:not([mask="true"])';
  let COLLAPSED_BAR_CSS = '';
  /* @@BEGIN_DEV_HOST_DOM */
  COLLAPSED_BAR_CSS = [
    // Keep the native title bar mounted but out of the dialog key path.
    // Never override SDK hideIFrame. Unfold removes the rule automatically.
    EDA_PANEL_ROOT + ':not([hidden]):not([style*="display: none"]):not([style*="display:none"])' +
      ':has(#eprjphys_main_panel_dialog_box[data-eprjphys-collapsed="1"]) {',
    '  display: grid !important;',
    '  pointer-events: none !important;',
    '}',
    // Prevent drag-selection/Ctrl+A highlight on tracked host headers (expanded & collapsed)
    // without blocking editable controls inside a custom header.
    '[data-eprjphys-tracking="1"],',
    '[data-eprjphys-tracking="1"] *:not(input):not(textarea):not([contenteditable="true"]) {',
    '  user-select: none !important;',
    '  -webkit-user-select: none !important;',
    '}',
    // Before the first native drag EDA can center the box in normal flow.
    // Give only the folded bar its own viewport origin, before reading offsetParent.
    '[data-eprjphys-collapsed="1"][data-eprjphys-floating="1"] {',
    '  position: fixed !important;',
    '}',
    '[data-eprjphys-collapsed="1"] {',
    '  translate: none !important;',
    '  transition: none !important;',
    '  box-sizing: border-box !important;',
    '  width: var(--eprjphys-collapsed-w, 160px) !important;',
    '  min-width: 0 !important;',
    '  max-width: var(--eprjphys-collapsed-w, 160px) !important;',
    '  pointer-events: none !important;',
    '  box-shadow: none !important;',
    '  filter: none !important;',
    // This box can be a zero-height positioning anchor. Never clip the
    // overhanging header to it. Remove shadows at their source instead.
    '  overflow: visible !important;',
    '}',
    '[data-eprjphys-collapsed="1"]::before,',
    '[data-eprjphys-collapsed="1"]::after,',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-frame="1"]::before,',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-frame="1"]::after {',
    '  box-shadow: none !important;',
    '  filter: none !important;',
    '  pointer-events: none !important;',
    '}',
    // EDA can insert a separate shadow container between box and dialog.
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-frame="1"] {',
    // A separately centered inner dialog must follow the outer drag target.
    '  position: relative !important;',
    '  inset: auto !important;',
    '  transform: none !important;',
    '  translate: none !important;',
    '  margin: 0 !important;',
    '  width: 100% !important;',
    '  max-width: 100% !important;',
    '  min-width: 0 !important;',
    '  box-sizing: border-box !important;',
    '  box-shadow: none !important;',
    '  filter: none !important;',
    '  padding-inline: 0 !important;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-header="1"] {',
    '  pointer-events: auto !important;',
    '  cursor: move;',
    '  touch-action: none !important;',
    '  user-select: none !important;',
    '  -webkit-user-select: none !important;',
    '  display: flex !important;',
    '  flex-wrap: nowrap !important;',
    '  align-items: center !important;',
    '  justify-content: space-between !important;',
    '  width: 100% !important;',
    '  max-width: 100% !important;',
    '  gap: 2px !important;',
    '  padding-left: 8px !important;',
    '  padding-right: 6px !important;',
    '  box-sizing: border-box !important;',
    '  min-width: 0 !important;',
    '  overflow: hidden !important;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-header="1"] * {',
    '  user-select: none !important;',
    '  -webkit-user-select: none !important;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-title="1"] {',
    '  position: static !important;',
    '  inset: auto !important;',
    '  flex: 0 1 auto !important;',
    '  text-align: left !important;',
    '  order: -1 !important;',
    '  width: auto !important;',
    '  min-width: 0 !important;',
    '  margin: 0 auto 0 0 !important;',
    '  padding: 0 4px 0 0 !important;',
    '  overflow: hidden !important;',
    '  max-width: none !important;',
    '  white-space: nowrap !important;',
    '  transform: none !important;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-controls="1"] {',
    '  position: static !important;',
    '  inset: auto !important;',
    '  flex: 0 0 auto !important;',
    '  display: inline-flex !important;',
    '  width: auto !important;',
    '  max-width: none !important;',
    '  overflow: visible !important;',
    '  min-width: 0 !important;',
    '  align-items: center !important;',
    '  gap: 2px !important;',
    '  margin: 0 !important;',
    '  padding: 0 !important;',
    '  transform: none !important;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-btn="1"] {',
    '  position: static !important;',
    '  inset: auto !important;',
    '  flex: 0 0 auto !important;',
    '  margin: 0 !important;',
    '  transform: none !important;',
    '}',
    // Preserve the host nodes, handlers and icons. Reserve three real hit
    // targets even when the native constricted style hides the last one.
    '[data-eprjphys-collapsed="1"] [data-eprjphys-native-dialog="1"] [data-eprjphys-collapse-btn="1"] {',
    '  position: relative !important;',
    '  display: inline-flex !important;',
    '  align-items: center !important;',
    '  justify-content: center !important;',
    '  box-sizing: border-box !important;',
    '  flex: 0 0 32px !important;',
    '  width: 32px !important;',
    '  min-width: 0 !important;',
    '  max-width: none !important;',
    '  min-height: 24px !important;',
    '  padding: 0 !important;',
    '  visibility: visible !important;',
    '  opacity: 1 !important;',
    '  pointer-events: auto !important;',
    '  cursor: pointer;',
    '}',
    '[data-eprjphys-collapsed="1"] [data-eprjphys-collapse-hidden="1"] {',
    '  display: none !important;',
    '}',
  ].join('\n');
  /* @@END_DEV_HOST_DOM */

  const panelCollapseState = {
    state: /** @type {typeof PANEL_STATE[keyof typeof PANEL_STATE]} */ (PANEL_STATE.CLOSED),
    transitionSeq: 0,
    expandingUntil: 0,
    active: false,
    reapplying: false,
    hostWin: null,
    hostDoc: null,
    dialog: null,
    iframe: null,
    header: null,
    titleEl: null,
    controlsEl: null,
    directBtns: [],
    frameEls: [],
    hiddenEls: [],
    savedDialogStyles: null,
    beforeFold: null,
    expandedAnchor: null,
    foldRequest: null,
    activeGesture: null,
    nativeDialog: null,
    targetRect: null,
    anchor: null,
    stopDrag: null,
    lastButtonRect: null,
    lastButtonTime: 0,
    pointerTarget: null,
    trackedDialog: null,
    registeredCtrl: null,
    detachTracker: null,
    attachTimer: null,
    resizeHandler: null,
    expandedResizeHandler: null,
    mutationObserver: null,
    syncTimers: [],
    settleTimers: [],
    suppressClickTimer: null,
  };

  function setPanelFsmState(nextState) {
    panelCollapseState.state = nextState;
    panelCollapseState.transitionSeq += 1;
    panelCollapseState.active =
      nextState === PANEL_STATE.COLLAPSED || nextState === PANEL_STATE.DRAGGING_COLLAPSED;
    return panelCollapseState.transitionSeq;
  }

  function isValidRect(rect, minW, minH) {
    const mw = Number.isFinite(minW) ? minW : 1;
    const mh = Number.isFinite(minH) ? minH : 1;
    return Boolean(
      rect &&
      Number.isFinite(rect.left) &&
      Number.isFinite(rect.top) &&
      Number.isFinite(rect.width) &&
      Number.isFinite(rect.height) &&
      rect.width >= mw &&
      rect.height >= mh
    );
  }

  function isUsablePointRect(rect, liveBtnRect) {
    if (!rect || !Number.isFinite(rect.left) || !Number.isFinite(rect.top)) return false;
    if (isValidRect(rect, 1, 1)) return true;
    if (rect.width !== 0 || rect.height !== 0) return false;
    if (rect.left < 0 || rect.top < 0) return false;
    if (rect.left === 0 && rect.top === 0) {
      return Boolean(isValidRect(liveBtnRect, 1, 1) && liveBtnRect.left <= 4 && liveBtnRect.top <= 4);
    }
    return true;
  }

  function parsePositivePx(raw) {
    if (typeof raw !== 'string') return NaN;
    const trimmed = raw.trim();
    if (!trimmed || trimmed.endsWith('%')) return NaN;
    const n = parseFloat(trimmed);
    return Number.isFinite(n) && n > 0 ? n : NaN;
  }

  function clampRectToViewport(rect, viewport, margin) {
    const m = Number.isFinite(margin) && margin >= 0 ? margin : COLLAPSED_BAR_VIEWPORT_MARGIN;
    const vw = Number.isFinite(viewport?.viewportWidth) && viewport.viewportWidth > 0 ? viewport.viewportWidth : 1280;
    const vh = Number.isFinite(viewport?.viewportHeight) && viewport.viewportHeight > 0 ? viewport.viewportHeight : 800;
    const rawW = Number.isFinite(rect?.width) && rect.width > 0 ? rect.width : Math.min(EXPANDED_DEFAULT_WIDTH, Math.max(1, vw - m * 2));
    const rawH = Number.isFinite(rect?.height) && rect.height > 0 ? rect.height : Math.min(EXPANDED_DEFAULT_HEIGHT, Math.max(1, vh - m * 2));
    const width = Math.round(rawW);
    const height = Math.round(rawH);
    let left = Number.isFinite(rect?.left) ? rect.left : Math.round((vw - width) / 2);
    let top = Number.isFinite(rect?.top) ? rect.top : Math.round((vh - height) / 2);
    if (width <= vw - m * 2) {
      left = Math.min(Math.max(left, m), vw - width - m);
    } else {
      left = Math.min(Math.max(left, 0), Math.max(0, vw - 180));
    }
    if (height <= vh - m * 2) {
      top = Math.min(Math.max(top, m), vh - height - m);
    } else {
      top = Math.min(Math.max(top, 0), Math.max(0, vh - 80));
    }
    return { left: Math.round(left), top: Math.round(top), width, height };
  }

  function sanitizePanelStorage(win) {
    try {
      const storage = win && win.localStorage;
      if (!storage || typeof storage.getItem !== 'function') return;
      const folded = storage.getItem(PANEL_FOLDED_STORAGE_KEY);
      if (folded !== null && folded !== '1') {
        storage.removeItem(PANEL_FOLDED_STORAGE_KEY);
      }
      const rawGeom = storage.getItem(PANEL_GEOMETRY_STORAGE_KEY);
      if (rawGeom !== null) {
        let valid = false;
        try {
          const g = JSON.parse(rawGeom);
          valid = Boolean(
            g &&
            typeof g === 'object' &&
            Number.isFinite(g.left) &&
            Number.isFinite(g.top) &&
            Number.isFinite(g.width) &&
            Number.isFinite(g.height) &&
            g.width >= EXPANDED_MIN_WIDTH &&
            g.height >= EXPANDED_MIN_HEIGHT &&
            g.left >= -40 &&
            g.top >= -40
          );
        } catch (_eParse) {
          valid = false;
        }
        if (!valid) storage.removeItem(PANEL_GEOMETRY_STORAGE_KEY);
      }
    } catch (_eStore) {
      // Ignore storage access errors in sandboxed hosts
    }
  }

  function isNodeContentEditable(node) {
    const el = normalizeEventElement(node);
    return Boolean(el && (el.isContentEditable || el.closest?.('[contenteditable="true"]')));
  }

  function clearNonEditableSelection(win, forceClear) {
    if (!win || typeof win.getSelection !== 'function') return;
    try {
      const sel = win.getSelection();
      if (!sel || (sel.rangeCount === 0 && !String(sel.toString?.() || '').length)) return;
      // window.getSelection().removeAllRanges() does NOT affect <input>/<textarea>
      // internal selection; only preserve active [contenteditable="true"] selections.
      if (!forceClear && (isNodeContentEditable(sel.anchorNode) || isNodeContentEditable(sel.focusNode))) {
        return;
      }
      if (typeof sel.removeAllRanges === 'function') sel.removeAllRanges();
      else if (typeof sel.empty === 'function') sel.empty();
    } catch (_eSel) {
      // Ignore cross-origin / detached frame selection errors
    }
  }

  function clearPanelSelections(hostWin, iframe) {
    clearNonEditableSelection(hostWin, false);
    try {
      const innerWin = iframe?.contentWindow;
      if (innerWin && innerWin !== hostWin) {
        clearNonEditableSelection(innerWin, true);
      }
    } catch (_eInnerSel) {
      // Ignore cross-origin iframe
    }
  }

  function normalizeEventElement(target) {
    if (!target) return null;
    if (target.nodeType === 1) return target;
    return target.parentElement || target.parentNode || null;
  }

  function getSharedControllerMap(hostWin, createIfMissing) {
    if (!hostWin) return null;
    try {
      if (!hostWin[PANEL_CONTROLLER_SLOT] && createIfMissing) {
        hostWin[PANEL_CONTROLLER_SLOT] = Object.create(null);
      }
      return hostWin[PANEL_CONTROLLER_SLOT] || null;
    } catch (_eSlot) {
      return null;
    }
  }

  function getSharedController(hostWin, panelId) {
    const map = getSharedControllerMap(hostWin, false);
    return map && panelId ? map[panelId] || null : null;
  }

  function computeCollapsedBarWidth(metrics) {
    const m = metrics || {};
    const titleW = Number.isFinite(m.titleWidth) && m.titleWidth > 0 ? Math.ceil(m.titleWidth) : 0;
    const controlsW = Number.isFinite(m.controlsWidth) && m.controlsWidth > 0 ? Math.ceil(m.controlsWidth) : 0;
    if (titleW > 0 && controlsW > 0) {
      const needed =
        titleW +
        COLLAPSED_TITLE_SAFETY_PX +
        COLLAPSED_HEADER_GAP_PX +
        controlsW +
        COLLAPSED_HEADER_PAD_X_PX;
      return Math.max(COLLAPSED_BAR_MIN_WIDTH, Math.min(COLLAPSED_BAR_MAX_WIDTH, needed));
    }
    return COLLAPSED_BAR_DEFAULT_WIDTH;
  }

  function computeCollapsedBarRect(opts) {
    const o = opts || {};
    const viewportW = Number.isFinite(o.viewportWidth) && o.viewportWidth > 0 ? o.viewportWidth : 1280;
    const viewportH = Number.isFinite(o.viewportHeight) && o.viewportHeight > 0 ? o.viewportHeight : 800;
    const margin = Number.isFinite(o.margin) && o.margin >= 0 ? o.margin : COLLAPSED_BAR_VIEWPORT_MARGIN;
    const maxAvailW = Math.max(1, viewportW - margin * 2);
    const width = Math.min(
      Number.isFinite(o.width) && o.width > 0 ? o.width : COLLAPSED_BAR_DEFAULT_WIDTH,
      maxAvailW,
    );
    const height = Number.isFinite(o.height) && o.height > 0 ? o.height : COLLAPSED_BAR_DEFAULT_HEIGHT;

    let anchorX;
    let anchorY;
    const btn = o.buttonRect;
    const validBtnRect = isValidRect(btn, 1, 1);
    const validBtnPoint = Boolean(
      btn &&
      !validBtnRect &&
      btn.width === 0 &&
      btn.height === 0 &&
      Number.isFinite(btn.left) &&
      Number.isFinite(btn.top) &&
      btn.left >= 0 &&
      btn.top >= 0 &&
      (btn.left > 0 || btn.top > 0)
    );
    const validDialogRect = isValidRect(o.dialogRect, 1, 1);
    if (validBtnRect) {
      anchorX = btn.left + btn.width / 2;
      anchorY = btn.top + btn.height / 2;
    } else if (validBtnPoint) {
      anchorX = btn.left;
      anchorY = btn.top;
    } else if (validDialogRect && Number.isFinite(o.dialogRect.right)) {
      anchorX = o.dialogRect.right - Math.min(64, Math.max(24, o.dialogRect.width * 0.1));
      anchorY = o.dialogRect.top + height / 2;
    } else {
      anchorX = viewportW - margin - width / 2;
      anchorY = margin + height / 2;
    }

    const idealLeft = anchorX - width / 2;
    const idealTop = anchorY - height / 2;
    const maxLeft = Math.max(margin, viewportW - width - margin);
    const maxTop = Math.max(margin, viewportH - height - margin);
    const left = Math.round(Math.min(Math.max(idealLeft, margin), maxLeft));
    const top = Math.round(Math.min(Math.max(idealTop, margin), maxTop));

    return {
      left,
      top,
      width: Math.round(width),
      height: Math.round(height),
      anchorX,
      anchorY,
    };
  }

