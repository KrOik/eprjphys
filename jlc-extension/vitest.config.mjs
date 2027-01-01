import { readdirSync, readFileSync } from 'node:fs';
import { availableParallelism } from 'node:os';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';
import ts from 'typescript';

// Compile entire classic scripts in template order. The test-only exports never
// become globals in the EDA iframe and are independent of function formatting.
const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const version = JSON.parse(read('extension.json')).version;
// Expose private functions while retaining the whole closure and its original return value.
function instrument(source, { private: names = [], enableWidening = false, emitHeader = true }) {
  const file = ts.createSourceFile('panel.js', source, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
  const found = new Set();
  const result = ts.transform(file, [context => {
    const f = context.factory;
    function visit(node) {
      if (enableWidening && ts.isVariableDeclaration(node) && node.name.text === 'TRACE_WIDENING_ENABLED') {
        if (found.has(node.name.text) || node.initializer?.kind !== ts.SyntaxKind.FalseKeyword) {
          throw Error('Expected one disabled TRACE_WIDENING_ENABLED flag');
        }
        found.add(node.name.text);
        return f.updateVariableDeclaration(node, node.name, node.exclamationToken, node.type, f.createTrue());
      }
      if (ts.isFunctionDeclaration(node) && names.includes(node.name?.text)) {
        const name = node.name.text;
        if (found.has(name)) throw Error('Ambiguous private helper ' + name);
        found.add(name);
        const visited = ts.visitEachChild(node, visit, context);
        return [visited, f.createExpressionStatement(f.createAssignment(
          f.createPropertyAccessExpression(f.createIdentifier('helpers'), name), f.createIdentifier(name)))];
      }
      if (ts.isVariableStatement(node)) {
        const visited = ts.visitEachChild(node, visit, context);
        const exports = [];
        for (const decl of visited.declarationList.declarations) {
          if (ts.isIdentifier(decl.name) && names.includes(decl.name.text)) {
            const name = decl.name.text;
            if (found.has(name)) throw Error('Ambiguous private helper ' + name);
            found.add(name);
            exports.push(f.createExpressionStatement(f.createAssignment(
              f.createPropertyAccessExpression(f.createIdentifier('helpers'), name), f.createIdentifier(name))));
          }
        }
        return exports.length ? [visited, ...exports] : visited;
      }
      return ts.visitEachChild(node, visit, context);
    }
    return root => ts.visitNode(root, visit);
  }]);
  try {
    if (found.size !== names.length + Number(enableWidening)) throw Error('Missing test bindings for ' + names);
    return (emitHeader ? 'export const helpers = {};\n' : '') + ts.createPrinter().printFile(result.transformed[0]);
  } finally {
    result.dispose();
  }
}

const groups = {
  'panel:protocol': {
    files: ['bridge_protocol'], exports: ['BridgeProtocol'],
  },
  'panel:board-worker': {
    files: ['bridge_protocol', 'board_load_worker'], exports: ['BridgeProtocol', 'BoardLoadWorker'],
  },
  'panel:eda': {
    files: ['core_state', 'physics_eda'], exports: ['state', 'clearEdaHighlights'],
  },
  'panel:task': {
    files: [],
    host: ['task_module.js'],
    exports: ['eprjphysTaskModule'],
    private: ['uint8ToBase64Safe', 'bytesContainSchematicPayload'],
  },
  'panel:task-enabled': {
    files: [], host: ['task_module.js'], exports: ['eprjphysTaskModule'], enableWidening: true,
  },
  'panel:comparison': {
    files: ['physics_comparison'], exports: ['PhysicsComparison'],
  },
  'panel:units': {
    files: ['components', 'physics_heatmap', 'gnd_charts', 'integrity', 'integrity_panel'],
    exports: ['EDS', 'renderKpis', 'scalarPlot', 'updateLegendPointer', 'GndCharts'],
    private: ['cursor', 'formValue', 'nativeValue'],
  },
  'panel:widen': {
    files: ['feature_flags', 'physics_widen'],
    exports: ['isPatchSelectable', 'resolveWidenGeometry', 'applyPhysicalPatches', 'handleApplySelectedPatches'],
    mocks: ['traceWideningEnabled'],
  },
  'panel:sync-utils': {
    files: ['core_state', 'board_load_worker', 'bridge_client'],
    exports: ['state', 'selectedCheckStages', 'arrayBufferToBase64', 'exportedFileBytes', 'fileOrBlobToBase64', 'BoardLoadWorker'],
  },
  'panel:sync': {
    files: ['board_load_worker', 'task_runtime', 'canvas_write', 'physics_board', 'physics_patching', 'workbench_bridge',
      'vcs_client', 'physics_intent', 'feature_flags', 'physics_widen'],
    host: ['task_module.js', 'hot_update.js'],
    exports: ['WorkbenchBridge', 'BoardLoadWorker', 'eprjphysTaskModule', 'eprjphysHotUpdate', 'resolveLayerId', 'applyStitchPlan',
      'autoLoadOpenPcbIfReady', 'beginCanvasWrite', 'canvasSignature', 'captureSignoffBinding',
      'collectHostDrcForSignoff', 'confirmSignoffExport', 'countNewlyIntroducedDrcErrors',
      'ensureFreshBoardSyncedForVcs', 'extractDrcInfo', 'handleApplySelectedPatches',
      'handleLocalFileChange', 'importLocalBoardFile', 'handleReadCurrentPcb', 'inspectBoardBase64', 'invalidateSignoff', 'listenForCanvasChanges',
      'loadIntentFromBridge', 'loadPanelSessionPointer', 'restoreCachedSession', 'scheduleCanvasCheck',
      'vcsCancelCiPipeline', 'vcsCancelDiff', 'vcsRunCiPipeline', 'vcsRunDiff', 'verifyCanvasBeforeWrite'],
    mocks: ['renderRailQuickBar', 'updateRailsTabBadge', 'invalidateStitchPreview', 'markStitchStale',
      'notifyVcsUpdated', 'vcsShowErrorBanner', 'ensureFreshBoardSyncedForVcs', 'applyIntentResponseToState',
      'nativeStitchPatch', 'getSelectedCandidatePatches', 'formatLinePatchSpec', 'runPostPatchAutoRecheck',
      'syncStitchActions'],
  },
  'panel:thermal': {
    files: ['core_state', 'shell_chrome', 'intent_presets', 'physics_intent', 'physics_heatmap_overlays', 'physics_thermal'],
    exports: ['state', 'ThermalStudy', 'SeriesStyles', 'PhysicsHeatmapOverlays', 'devicePowerOrigin', 'applyIntentResponseToState',
      'buildIntentPayloadForSave', 'getActiveBoundaryOverrides', 'renderConditionsChip',
      'renderRoleEditor', 'saveIntentToBridge'],
    mocks: ['renderIntentDrawer', 'renderDevicePowerEditor'],
  },
  'panel:bridge': {
    files: ['core_state', 'vault_security', 'core_theme', 'components', 'bridge_client', 'engine_version'],
    exports: ['engineVersionMismatch', 'parseEngineSemver', 'compareEngineSemver',
      'formatRunningEngineVersion', 'computeSha256Hex', 'verifyBundledArchiveBuffer',
      'evaluateEngineUpgradeNeed', 'bridgeRequest', 'normalizeError', 'setConnStatus',
      'showBanner', 'showErrorBanner', 'hideBanner', 'buildSanitizedDiagnosticReport',
      'buildSanitizedDiagnosticBundle', 'buildDiagnosticIssueUrl', 'openExternalIssueUrl',
      'exportDiagnosticBundle', 'DIAGNOSTIC_ISSUE_URL', 'MAX_ISSUE_URL_CHARS',
      'sanitizeDiagnosticText', 'TRANSIENT_RETRY_ERROR_CODES', 'MAX_DIAGNOSTIC_DETAIL_CHARS',
      'hasPendingBridgeWork', 'state', 'VaultSecurity', 'initBridgeUrl',
      'getValidatedBridgeBase', 'confirmAndApplyBridgeUrl', 'parseEngineEndpointUrl',
      'classifyEngineEndpoint', 'buildLoopbackFallbackOrigins', 'isLoopbackEndpointUrl',
      'isBlockedPlainHttpRemoteUrl',
      'getBridgeSessionToken', 'setBridgeSessionToken', 'clearBridgeSessionToken',
      'engineSetupCommands', 'detectHostThemeFromEda', 'copyTextToClipboard', 'tryHostUi',
      'packJsonEnvelope', 'unpackJsonEnvelope', 'BridgeProtocol', 'readEdaProjectContext'],
  },
  'panel:write': {
    files: ['core_state', 'canvas_write'],
    exports: ['beginCanvasWrite', 'state'],
  },
  'panel:settings': {
    files: ['core_state', 'bridge_client', 'engine_version', 'shell_chrome'],
    exports: ['foldWorkbenchToPcb', 'markPanelExpanded', 'dispatchEscapeToHost', 'setupMaskedPathControl', 'setPathEditUnlocked', 'syncDaemonLogHint',
      'checkBridgeEndpointDraft', 'resetBridgeEndpointCheck', 'handleSettingsCheckBridge', 'openConnectDrawer', 'closeConnectDrawer', 'requestCloseConnectDrawer', 'hasUnsavedConnectDrawerChanges',
      'saveConnectDrawerAndRefresh', 'openSettingsDrawer', 'closeSettingsDrawer', 'requestCloseSettingsDrawer', 'hasUnsavedSettingsDrawerChanges',
      'saveSettingsDrawer', 'syncWatermarkSettingsUi',
      'openSettingsConfirmModal', 'closeSettingsConfirmModal', 'bindShellChrome',
      'initBridgeUrl', 'getValidatedBridgeBase', 'confirmAndApplyBridgeUrl', 'state'],
  },
  'panel:rules-modal': {
    files: ['core_state', 'store', 'core_theme', 'components', 'menu_button', 'bridge_client', 'engine_version', 'shell_chrome',
      'topology_styles', 'topology_style_editor', 'config_hot_reload', 'ota_catalog_client', 'intent_presets',
      'manifest_rules_views', 'manifest_rules_intent', 'manifest_rules_editor', 'rules_config'],
    exports: ['state', 'EpConfigBus', 'EpOtaCatalogs', 'TopologyStyles', 'ManifestRulesEditor',
      'openDesignRulesModal', 'closeDesignRulesModal', 'requestCloseDesignRulesModal',
      'hasUnsavedDesignRuleChanges', 'bindDesignRulesModal', 'getActiveDesignRules',
      'openSettingsConfirmModal', 'closeSettingsConfirmModal', 'bindShellChrome'],
  },
  'panel:engine': {
    files: ['core_state', 'components', 'dialog_focus', 'physics_board', 'engine_version', 'build_trust', 'engine_controller'],
    exports: ['EDS', 'EngineController', 'renderBuildTrustUi',
      'formatRunningEngineVersion', 'evaluateEngineUpgradeNeed', 'verifyBundledArchiveBuffer',
      'computeSha256Hex', 'state'],
  },
  'panel:physics': {
    files: ['core_state', 'components', 'physics_pinout', 'physics_heatmap',
      'physics_patching', 'feature_flags', 'physics_widen'],
    exports: ['state', 'formatLinePatchSpec', 'resolvePinoutMeta', 'showCanvasPatchTooltip', 'exportProjectPinout', 'openPinoutPreview',
      'hideCanvasTooltip', 'invalidateCanvasTooltipLayout', 'canvasEventToCoords'],
  },
  'panel:telemetry': {
    files: ['core_state', 'telemetry_watermark'],
    exports: ['EpTelemetry', 'EpWatermark'],
  },
  'panel:ui-prefs': {
    files: [
      'core_state', 'store', 'core_theme', 'components', 'dialog_focus', 'menu_button', 'topology_styles', 'topology_style_editor',
      'config_hot_reload', 'ota_catalog_client', 'intent_presets',
      'manifest_rules_views', 'manifest_rules_intent', 'manifest_rules_editor',
      'rules_config', 'shell_chrome', 'physics_intent',
    ],
    exports: [
      'state', 'Bus', 'EDS', 'TopologyStyles', 'renderTopologyEditor', 'closeTopologyColorPicker',
      'EpConfigBus', 'ManifestRulesIntent', 'ManifestRulesEditor',
      'DEFAULT_CANVAS_CONTROLS', 'getActiveDesignRules', 'getCanvasControls',
      'updateCanvasControls', 'updateTopologyStyle', 'syncAmbientTempOverrideUi',
      'setCanonicalAmbientTempC', 'openDesignRulesModal', 'closeDesignRulesModal',
      'requestCloseDesignRulesModal', 'hasUnsavedDesignRuleChanges',
      'bindDesignRulesModal', 'openConnectDrawer', 'closeConnectDrawer', 'requestCloseConnectDrawer',
      'openSettingsDrawer', 'closeSettingsDrawer', 'requestCloseSettingsDrawer',
      'hasUnsavedSettingsDrawerChanges', 'saveSettingsDrawer', 'bindShellChrome',
      'openIntentDrawer', 'closeIntentDrawer', 'renderIntentDrawer',
    ],
  },
  'panel:empty-ctas': {
    files: ['core_state', 'store', 'components', 'router', 'physics_board'],
    exports: [
      'state', 'Bus', 'AppStore', 'EDS', 'Router',
      'handleOpenBuiltinDemo', 'handleReadCurrentPcb',
      'importLocalBoardFile', 'handleLocalFileChange', 'bindWorkspaceBoardDrop',
    ],
  },
  'panel:teardown-viewport': {
    files: ['core_state', 'store', 'pcb_canvas_palette', 'pcb_canvas_field', 'pcb_canvas_render',
      'pcb_canvas_engine', 'pcb_viewport', 'physics_heatmap', 'thermal_section', 'thermal_viewer_3d', 'thermal_canvas'],
    exports: ['Bus', 'state', 'PcbCanvasEngine', 'bindPcbViewport', 'getPcbCanvasEngine',
      'bindCanvasLegend', 'createThermalSectionDrawer', 'createThermalViewer3D', 'createThermalCanvas'],
  },
  'panel:thermal-canvas': {
    files: ['core_state', 'store', 'pcb_canvas_palette', 'pcb_canvas_field', 'pcb_canvas_render',
      'pcb_canvas_engine', 'pcb_viewport', 'thermal_section', 'thermal_viewer_3d', 'thermal_canvas'],
    exports: ['Bus', 'state', 'SeriesStyles', 'PcbCanvasEngine', 'getPcbCanvasEngine', 'setViewportScene',
      'renderProbeFooter', 'createThermalSectionDrawer', 'createThermalViewer3D', 'createThermalCanvas'],
  },
  'panel:teardown-topology': {
    files: ['core_state', 'store', 'topology_styles', 'topology_filters', 'topology_layout',
      'topology_blocks', 'topology_graph', 'topology_workbench'],
    exports: ['Bus', 'state', 'TopologyGraph', 'TopologyWorkbench'],
  },
  'panel:teardown-gnd': {
    files: ['core_state', 'store', 'components', 'term_help', 'pcb_canvas_palette', 'pcb_canvas_field',
      'pcb_canvas_render', 'pcb_canvas_engine', 'pcb_viewport', 'gnd_workbench_ports',
      'gnd_workbench_curves', 'gnd_workbench'],
    exports: ['Bus', 'state', 'EDS', 'GndWorkbench'],
    privateByFile: {
      gnd_workbench: ['gndState', 'toggleViaPlacement', 'renderPortList', 'renderCurveCards', 'renderKpis', 'runReturnStudyPreview'],
    },
  },
  'panel:teardown-silkscreen': {
    files: ['core_state', 'store', 'pcb_canvas_palette', 'pcb_canvas_field', 'pcb_canvas_render',
      'pcb_canvas_engine', 'canvas_write', 'physics_board', 'silkscreen_catalog',
      'silkscreen_renderer', 'silkscreen_workbench'],
    host: ['task_module.js', 'hot_update.js'],
    exports: ['Bus', 'state', 'SilkscreenWorkbench'],
  },
  'panel:teardown-filter': {
    files: ['core_state', 'store', 'filter_esd_calc', 'filter_workbench'],
    exports: ['Bus', 'state', 'FilterEsdCalc', 'FilterWorkbench'],
    private: ['buildMergedBoardSummary', 'readEsdInputsToState', 'renderEsdView'],
  },
  'panel:signoff': {
    files: ['core_state', 'store', 'core_theme', 'components', 'menu_button', 'router', 'vcs_client', 'waiver_popover', 'ws_signoff'],
    exports: ['state', 'Router', 'AppStore', 'Bus', 'EDS', 'WaiverPopover', 'WsSignoff'],
  },
  'panel:operating-point-signoff': {
    files: [
      'core_state', 'store', 'core_theme', 'components', 'menu_button', 'router',
      'bridge_client', 'vcs_client', 'inspectable_items', 'physics_eda', 'waiver_popover', 'ws_signoff',
    ],
    exports: [
      'state', 'Router', 'AppStore', 'Bus', 'EDS', 'WsSignoff',
      'buildLoopbackFallbackOrigins', 'normalizeError', 'vcsSanitizeError',
      'showBanner', 'clearRecoveredBanner', 'captureSignoffBinding',
      'vcsRunCiPipeline', 'confirmSignoffExport', 'invalidateSignoff', 'selectedCheckStages',
    ],
    mocks: [
      'bridgeRequest', 'showErrorBanner', 'canLocateBoardInEda',
      'readEdaProjectContext', 'clearEdaHighlights', 'invokeHostLocate',
    ],
    privateByFile: { router: ['registry'] },
  },
  'panel:operating-point-analysis': {
    files: ['core_state', 'physics_board', 'physics_intent', 'physics_analysis', 'physics_widen'],
    exports: [
      'state', 'syncDeclaredRailTotal', 'handleAnalyze', 'handleScanAllRails',
      'applyPhysicsOperatingPoint', 'buildIntentPayloadForSave',
    ],
    mocks: ['applyAnalysisResult'],
  },
  'panel:p2-copy-layout': {
    files: ['core_state', 'store', 'components', 'router', 'physics_patching', 'ws_versions', 'ws_analytics'],
    exports: [
      'state', 'Router', 'EDS', 'checkDisplayText', 'checkTargetLabel',
      'updateStitchAutoHint', 'stitchPhysicsSummary',
    ],
    mocks: ['computeStitchFreqHint'],
    privateByFile: { router: ['registry'] },
  },
  'panel:canvas-probe': {
    files: ['core_state', 'pcb_canvas_palette', 'pcb_canvas_field', 'pcb_canvas_render', 'pcb_canvas_engine', 'pcb_viewport'],
    exports: ['PcbCanvasEngine', 'getPcbCanvasEngine', 'setViewportScene', 'renderProbeFooter', 'formatProbeCopyText', 'syncProbeUiState', 'MIL_PER_MM', 'state'],
  },
  'panel:scale-popover': {
    files: [
      'core_state', 'components', 'pcb_canvas_palette', 'pcb_canvas_field',
      'pcb_canvas_render', 'pcb_canvas_engine',
      'canvas_scale_popover', 'physics_heatmap', 'thermal_canvas',
    ],
    exports: [
      'state', 'EDS', 'PcbCanvasEngine', 'PcbCanvasPalette', 'PcbCanvasField',
      'CanvasScaleController', 'scalarPlot', 'updateLegendPointer',
      'createThermalCanvas', 'getPhysicsScaleController',
    ],
  },
  'panel:gnd-field': {
    files: ['core_state', 'pcb_canvas_palette', 'pcb_canvas_field', 'pcb_canvas_render', 'pcb_canvas_engine', 'gnd_field'],
    exports: ['PcbCanvasEngine', 'GndField'],
  },
  'panel:silkscreen-audit': {
    files: ['core_state', 'components', 'canvas_write', 'physics_board', 'silkscreen_catalog', 'silkscreen_renderer', 'silkscreen_workbench'],
    host: ['task_module.js', 'hot_update.js'],
    exports: ['state', 'eprjphysTaskModule', 'SilkscreenRenderer', 'SilkscreenWorkbench', 'beginCanvasWrite', 'markCanvasDirty', 'sameCanvas'],
  },
  'panel:task-runtime': {
    files: ['core_state', 'bridge_client', 'task_runtime'],
    host: ['task_module.js', 'hot_update.js'],
    exports: ['state', 'eprjphysTaskModule', 'eprjphysHotUpdate', 'resolveLayerId', 'syncTaskOta', 'resetTaskOta'],
  },
  'panel:eda-ipc': {
    files: ['core_state', 'physics_pinout', 'physics_eda', 'about_workbench'],
    exports: ['state', 'readLiveProjectPins', 'clearEdaHighlights', 'AboutWorkbench'],
    private: ['probeHostBoardStats'],
  },
  'panel:standard-hero': {
    files: [
      'core_state', 'store', 'components', 'menu_button', 'router', 'bridge_client',
      'physics_board', 'physics_heatmap', 'physics_inspector', 'physics_standard',
      'engine_version', 'build_trust', 'engine_controller',
    ],
    exports: [
      'state', 'EngineController', 'PhysicsPanel', 'renderPhysicsCanvasGuide',
      'refreshPhysicsCanvasGuide', 'setConnStatus', 'handleReadCurrentPcb',
      'engineSetupCommands', 'EDA_PERMISSION_HINT',
    ],
    mocks: ['bridgeRequest', 'getValidatedBridgeBase', 'copyTextToClipboard', 'handleOpenBuiltinDemo', 'showBanner'],
  },
  'panel:canvas-engine': {
    files: ['core_state', 'pcb_canvas_palette', 'pcb_canvas_field', 'pcb_canvas_render', 'pcb_canvas_engine'],
    exports: ['PcbCanvasEngine'],
  },
  'panel:dc-vectors': {
    files: [
      'core_state', 'store', 'components', 'router',
      'pcb_canvas_palette', 'pcb_canvas_field', 'pcb_canvas_render', 'pcb_canvas_engine',
      'pcb_viewport', 'physics_heatmap_overlays', 'physics_heatmap', 'physics_standard',
    ],
    exports: [
      'state', 'PcbCanvasEngine', 'PhysicsHeatmapOverlays', 'PhysicsPanel',
      'samplePcbViewport', 'syncCurrentVectorsToggle', 'drawCurrentVectorsOverlay',
    ],
    private: ['populateMenu'],
    mocks: ['scheduleHeatmapRender'],
  },
  'panel:readiness': {
    files: [
      'core_state', 'store', 'components', 'menu_button', 'router', 'config_hot_reload',
      'intent_presets', 'physics_intent', 'physics_readiness', 'physics_impedance',
      'ws_physics', 'physics_standard', 'integrity', 'integrity_panel',
    ],
    exports: [
      'state', 'Bus', 'Router', 'AppStore', 'EpConfigBus', 'EpProvenance',
      'PhysicsReadiness', 'PhysicsPanel', 'mountBoardStudies',
      'hydrateRailRoleDefaults', 'seedRailRolesFromRails', 'buildIntentPayloadForSave',
      'closeOtherPhysicsDrawers', 'syncPhysicsDrawerChrome', 'initPhysicsPanelCollapsers',
    ],
  },
  'panel:empty-engine': {
    files: ['core_state', 'store', 'components', 'menu_button', 'dialog_focus', 'bridge_client', 'engine_version', 'shell_chrome',
      'physics_inspector', 'physics_standard', 'engine_controller'],
    exports: ['state', 'Bus', 'EDS', 'setConnStatus', 'initBridgeUrl', 'getValidatedBridgeBase',
      'confirmAndApplyBridgeUrl', 'closeSettingsConfirmModal', 'renderPhysicsGuideIntro',
      'renderEmptyOnboarding', 'PhysicsPanel', 'EngineController',
      'openConnectDrawer', 'closeConnectDrawer', 'requestCloseConnectDrawer',
      'openSettingsDrawer', 'closeSettingsDrawer', 'requestCloseSettingsDrawer',
      'bindShellChrome'],
  },
  'panel:review-audit': {
    files: [
      'core_state', 'store', 'core_theme', 'components', 'router',
      'table_controller',
      'pcb_canvas_palette', 'pcb_canvas_field', 'pcb_canvas_render',
      'vcs_client', 'ws_review',
    ],
    exports: ['state', 'Router', 'AppStore', 'Bus', 'PcbCanvasRender', 'BlinkUtils'],
    mocks: ['vcsCurrentDiff'],
    private: ['findSnapPoint', 'hitTestCanvas'],
  },
  'panel:review-bom-branches': {
    files: ['core_state', 'store', 'core_theme', 'components', 'router', 'table_controller', 'vcs_client', 'ws_versions', 'ws_review'],
    exports: [
      'state', 'Router', 'AppStore', 'Bus', 'PhysicsTableController',
      'VcsClient', 'normalizeBranchRef', 'resolveRefToCommit', 'formatRefFilenameSegment',
      'vcsDiffKey', 'vcsSyncDiffState', 'vcsRefreshAll',
    ],
    mocks: ['vcsCurrentDiff', 'downloadTextBlob', 'vcsDiffResultKey'],
    private: ['bindPair'],
  },
  'panel:onboarding': {
    files: [
      'core_state', 'store', 'core_theme', 'components', 'dialog_focus', 'menu_button', 'spotlight_guide',
      'router', 'topology_styles', 'topology_style_editor', 'config_hot_reload', 'ota_catalog_client',
      'intent_presets', 'manifest_rules_views', 'manifest_rules_intent', 'manifest_rules_editor',
      'rules_config', 'shell_chrome', 'ws_physics', 'physics_standard',
    ],
    exports: [
      'state', 'Bus', 'Router', 'AppStore', 'EDS', 'PhysicsPanel', 'showPhysicsGuide',
      'bindShellChrome', 'openShortcutsDialog', 'closeShortcutsDialog', 'toggleShortcutsDialog',
      'isShortcutsDialogOpen', 'openSettingsDrawer', 'closeSettingsDrawer',
      'getCanvasControls', 'updateCanvasControls',
    ],
  },
  'panel:physics-export': {
    files: [
      'core_state', 'components', 'vcs_client', 'physics_intent', 'physics_export',
      'physics_heatmap', 'physics_warnings', 'physics_impedance',
      'physics_inspector', 'physics_tabs', 'physics_thermal',
    ],
    exports: [
      'state', 'EDS', 'downloadTextBlob', 'PhysicsExport', 'exportPhysicsHeatmapPng',
      'exportPhysicsHtmlReport', 'syncPhysicsCanvasExportButton',
      'renderRightPane', 'ThermalStudy',
    ],
    mocks: ['downloadTextBlob'],
  },
  'panel:tables': {
    files: [
      'core_state', 'store', 'components', 'dialog_focus', 'config_hot_reload',
      'intent_presets', 'physics_intent', 'physics_heatmap_overlays',
      'manifest_rules_views', 'manifest_rules_intent', 'manifest_rules_editor',
      'waiver_popover', 'table_controller', 'inspectable_items',
      'physics_impedance', 'physics_inspector', 'physics_tabs', 'physics_thermal',
    ],
    exports: [
      'state', 'Bus', 'EDS', 'EpConfigBus', 'ManifestRulesEditor',
      'WaiverPopover', 'PhysicsTableController', 'InspectableController',
      'renderRightPane', 'renderImpedanceTab', 'renderRailsScanTab',
      'ThermalStudy',
    ],
  },
  'panel:core-utils': {
    files: [
      'core_utils', 'core_state', 'pcb_canvas_palette', 'physics_heatmap_overlays',
      'about_geometry_utils', 'about_panel_drawing_cutouts', 'about_scale_preview_scene',
      'silkscreen_catalog',
    ],
    host: ['task_module.js'],
    exports: [
      'LayerUtils', 'UnitUtils', 'EscapeUtils', 'BlinkUtils',
      'MIL_PER_MM', 'escapeHtml', 'formatLayerDisplay',
      'PcbCanvasPalette', 'PhysicsHeatmapOverlays',
      'AboutGeometryUtils', 'AboutPanelDrawingCutouts', 'AboutScalePreviewScene',
      'SilkscreenCatalog',
    ],
    private: ['resolveLayerId'],
  },
  'panel:review-layer-color': {
    files: ['core_utils', 'core_state', 'store', 'core_theme', 'components', 'router', 'table_controller', 'vcs_client', 'ws_review'],
    exports: ['LayerUtils', 'EscapeUtils'],
    private: ['layerColor', 'buildEcnCsv'],
  },
  'panel:menu-button': {
    files: [
      'core_state', 'store', 'core_theme', 'components', 'dialog_focus', 'menu_button', 'shortcuts',
      'router', 'vcs_client', 'shell_chrome', 'ws_physics', 'physics_standard',
      'waiver_popover', 'ws_signoff',
    ],
    exports: ['state', 'Bus', 'AppStore', 'EDS', 'Router', 'bindShellChrome', 'PhysicsPanel', 'WsSignoff'],
  },
  'panel:shortcuts': {
    files: [
      'core_utils', 'core_state', 'store', 'core_theme', 'components', 'shortcuts',
      'dialog_focus', 'router', 'vcs_client', 'shell_chrome',
      'topology_styles', 'topology_style_editor', 'config_hot_reload', 'ota_catalog_client',
      'intent_presets', 'manifest_rules_views', 'manifest_rules_intent', 'manifest_rules_editor',
      'rules_config',
      'pcb_canvas_palette', 'pcb_canvas_field', 'pcb_canvas_render', 'pcb_canvas_engine',
      'ws_review',
    ],
    exports: [
      'state', 'Bus', 'Router', 'AppStore', 'EDS',
      'DEFAULT_CANVAS_CONTROLS', 'normalizeCanvasControls', 'getCanvasControls', 'updateCanvasControls',
      'bindShellChrome', 'openSettingsDrawer', 'closeSettingsDrawer', 'saveSettingsDrawer',
      'openShortcutsDialog', 'closeShortcutsDialog', 'isShortcutsDialogOpen', 'syncShortcutsDialogKeys',
      'PcbCanvasEngine', 'WsReview',
    ],
    mocks: ['vcsCurrentDiff'],
  },
  'panel:canvas-search': {
    files: [
      'core_utils', 'core_state', 'store', 'components', 'shortcuts', 'canvas_search_popover',
      'pcb_canvas_palette', 'pcb_canvas_field', 'pcb_canvas_render', 'pcb_canvas_engine',
      'pcb_viewport', 'canvas_scale_popover', 'physics_heatmap', 'thermal_section', 'thermal_canvas',
    ],
    exports: [
      'state', 'Bus', 'EDS', 'PcbCanvasEngine', 'getPcbCanvasEngine', 'setViewportScene',
      'getPhysicsSearchController', 'openPhysicsCanvasSearch', 'clearPhysicsSearchHighlight',
      'focusPcbCanvasAt', 'createThermalCanvas',
    ],
  },
  'panel:analytics': {
    files: [
      'core_state', 'store', 'core_theme', 'components', 'router',
      'vcs_client', 'physics_export', 'ws_analytics',
    ],
    exports: [
      'state', 'Bus', 'AppStore', 'EDS', 'Router', 'PhysicsExport', 'WsAnalytics', 'downloadTextBlob',
    ],
    mocks: ['downloadTextBlob'],
  },
  'panel:offline-demo-guard': {
    files: [
      'core_utils', 'core_state', 'store', 'core_theme', 'components', 'router',
      'table_controller', 'vcs_client', 'shell_chrome', 'physics_board',
      'ws_analytics', 'ws_versions', 'ws_review', 'ws_signoff',
    ],
    exports: [
      'state', 'Bus', 'AppStore', 'EDS', 'Router',
      'handleOpenBuiltinDemo', 'loadOfflineDemoSnapshot', 'renderContextBar',
    ],
  },
};

function resolveMaxWorkers() {
  const raw = process.env.VITEST_MAX_WORKERS;
  if (raw != null && raw !== '') {
    const parsed = Number.parseInt(raw, 10);
    if (Number.isFinite(parsed) && parsed >= 1) return parsed;
  }
  const cpus = typeof availableParallelism === 'function' ? availableParallelism() : 2;
  return Math.max(2, Math.min(cpus, 6));
}

const panelLoadCache = new Map();

function invalidateCachedPanelModules(changedFile) {
  const normalized = resolve(changedFile);
  for (const [key, entry] of panelLoadCache) {
    if (entry.files.has(normalized)) panelLoadCache.delete(key);
  }
}

export default defineConfig({
  test: { maxWorkers: resolveMaxWorkers(), environment: 'jsdom', unstubGlobals: true, restoreMocks: true },
  plugins: [{
    name: 'panel-scripts',
    resolveId(id) {
      if (id === 'panel:host' || id === 'panel:host-encoding' || Object.hasOwn(groups, id)) return '\0' + id;
    },
    watchChange(changedId) {
      invalidateCachedPanelModules(changedId);
    },
    handleHotUpdate({ file }) {
      invalidateCachedPanelModules(file);
    },
    load(id) {
      if (!id.startsWith('\0panel:')) return;
      const cached = panelLoadCache.get(id);
      if (cached) {
        for (const filePath of cached.files) this.addWatchFile(filePath);
        return cached.code;
      }
      const watchedFiles = new Set();
      const source = path => {
        const filePath = resolve(fileURLToPath(new URL(path, import.meta.url)));
        watchedFiles.add(filePath);
        this.addWatchFile(filePath);
        return read(path).replaceAll('__EPRJPHYS_VERSION__', version);
      };
      const watchDir = relDir => {
        const dirUrl = new URL(relDir, import.meta.url);
        for (const name of readdirSync(dirUrl)) {
          if (name.endsWith('.js')) {
            const fp = resolve(fileURLToPath(new URL(name, dirUrl)));
            watchedFiles.add(fp);
            this.addWatchFile(fp);
          }
        }
      };
      let output;
      if (id === '\0panel:host') {
        watchDir('src/host/');
        watchDir('src/shared/');
        output = source('dist/index.js') + '\nexport default edaEsbuildExportName;';
      } else if (id === '\0panel:host-encoding') {
        watchDir('src/host/');
        watchDir('src/shared/');
        output = instrument(source('dist/index.js'), { private: ['sanitizeHostExportBaseName'] }) +
          '\nexport default edaEsbuildExportName;';
      } else {
        const group = groups[id.substring(1)];
        const needsProtocol = ['core_state', 'bridge_client', 'vcs_client', 'physics_board', 'workbench_bridge']
          .some(name => group.files.includes(name));
        const needsSha256 = ['vault_security', 'engine_version']
          .some(name => group.files.includes(name));
        const needsCoreUtils = [
          'core_state', 'ws_review', 'pcb_canvas_palette', 'physics_heatmap_overlays',
          'about_scale_preview_scene', 'about_panel_drawing_cutouts', 'inspectable_items',
          'ws_signoff', 'pcb_canvas_engine', 'pcb_canvas_render', 'about_panel_drawing_export',
          'silkscreen_renderer', 'silkscreen_workbench', 'about_geometry_utils', 'about_export_3d',
          'intent_presets', 'manifest_rules_intent', 'manifest_rules_views', 'silkscreen_catalog',
          'ws_analytics', 'gnd_workbench_curves',
        ].some(name => group.files.includes(name));
        const needsShortcuts = [
          'components', 'shell_chrome', 'rules_config', 'pcb_canvas_engine', 'ws_review',
        ].some(name => group.files.includes(name));
        const needsSeriesStyles = [
          'gnd_charts', 'thermal_section', 'physics_thermal',
        ].some(name => group.files.includes(name));
        const needsStore = [
          'core_state', 'bridge_client', 'vcs_client', 'physics_board', 'physics_patching',
          'physics_analysis', 'ws_review', 'ws_signoff', 'physics_intent', 'physics_readiness',
          'engine_controller', 'physics_widen', 'boot', 'physics_tabs', 'shell_chrome',
          'ws_versions', 'physics_standard', 'ws_physics', 'physics_inspector', 'physics_impedance',
          'physics_heatmap', 'physics_thermal', 'performance_guard', 'physics_eda',
          'workbench_bridge', 'pcb_viewport', 'physics_warnings', 'rules_config', 'core_theme',
          'integrity_panel', 'silkscreen_workbench', 'vault_security', 'config_hot_reload',
          'inspectable_items',
        ].some(name => group.files.includes(name));
        const autoStore = needsStore && !group.files.includes('store');
        const wanted = [...group.files];
        if (autoStore) wanted.unshift('store');
        if (needsSeriesStyles && !wanted.includes('series_styles')) wanted.unshift('series_styles');
        if (needsShortcuts && !wanted.includes('shortcuts')) wanted.unshift('shortcuts');
        if (needsCoreUtils && !wanted.includes('core_utils')) wanted.unshift('core_utils');
        if (needsProtocol && !wanted.includes('bridge_protocol')) wanted.unshift('bridge_protocol');
        if (needsSha256 && !wanted.includes('sha256_fallback')) wanted.unshift('sha256_fallback');
        const files = source('iframe/src/index.tpl.html').split(/\r?\n/)
          .map(line => /^@@include js\/(\w+)\.js$/.exec(line)?.[1])
          .filter(name => wanted.includes(name));
        if (files.length !== wanted.length) throw Error('Missing panel scripts for ' + id);
        if ((group.host || []).includes('task_module.js')) watchDir('src/task/');
        const privateByFile = group.privateByFile || null;
        const scripts = [
          ...(group.host || []).map(path => ({ key: path, path })),
          ...files.map(name => ({ key: name, path: 'iframe/src/js/' + name + '.js' })),
        ];
        const code = scripts.map(({ key, path }) => {
          let raw = source(path);
          if (autoStore && key === 'store') {
            raw = 'const { AppStore, createFallbackStore, createModuleDepsResolver } = (() => {\n' +
              raw +
              '\nreturn { AppStore, createFallbackStore, createModuleDepsResolver };\n})();';
          }
          const filePrivate = privateByFile && privateByFile[key];
          return filePrivate ? instrument(raw, { private: filePrivate, emitHeader: false }) : raw;
        }).join('\n');
        // Setter hooks replace same-scope dependencies, which vi.stubGlobal cannot reach.
        const setters = (group.mocks || []).map(name =>
          'set ' + name + '(value) { ' + name + ' = value; }, get ' + name + '() { return ' + name + '; }');
        const hasHelpersHeader = Boolean(group.private || group.enableWidening);
        const instrumented = hasHelpersHeader
          ? instrument(code, group)
          : (privateByFile ? 'export const helpers = {};\n' + code : code);
        output = instrumented +
          '\nexport { ' + group.exports.join(', ') + ' };' +
          (setters.length ? '\nexport const mocks = {' + setters.join(', ') + '};' : '');
      }
      panelLoadCache.set(id, { code: output, files: watchedFiles });
      return output;
    },
  }],
});
