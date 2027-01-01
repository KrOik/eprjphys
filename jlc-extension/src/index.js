var edaEsbuildExportName = (() => {
  'use strict';

  /* @@bridge-protocol */
  /* @@board-load-worker */

  /* @@include host/bridge_identity.js */
  /* @@include shared/host_diagnostics.js */
  /* @@include host/bridge_lifecycle.js */

  const layoutFrame = null;
  /* @@include shared/panel_focus.js */
  /* @@include shared/panel_constants_state.js */
  /* @@include shared/panel_dialog_discovery.js */
  /* @@include shared/panel_style_heal.js */
  /* @@include shared/panel_drag_lifecycle.js */
  /* @@include shared/panel_pointer_tracker.js */
  /* @@include shared/panel_collapse_layout.js */
  /* @@include host/workbench_reveal.js */

  return {
    activate,
    deactivate,
    eprjphysWorkbenchReveal,
    getBuildInfo,
    getClientIdentity,
    sendBridgeHeartbeat,
    packJsonEnvelope,
    unpackJsonEnvelope,
    validateLoopbackOtaOrigin,
    validateEngineEndpointUrl,
    encodeBoard,
    sameEditorSource,
    BridgeProtocol,
    BoardLoadWorker,
    computeCollapsedBarWidth,
    computeCollapsedBarRect,
    clampRectToViewport,
    syncCollapsedPanelLayout,
    restoreExpandedPanelLayout,
    COLLAPSED_BAR_CSS,
    PANEL_STATE,
    getHostDiagnostics,
    clearHostDiagnostics,
  };
})();
