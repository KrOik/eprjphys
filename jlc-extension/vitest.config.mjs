import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';
import ts from 'typescript';

// Compile entire classic scripts in template order. The test-only exports never
// become globals in the EDA iframe and are independent of function formatting.
const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const version = JSON.parse(read('extension.json')).version;
// Expose private functions while retaining the whole closure and its original return value.
function instrument(source, { private: names = [], enableWidening = false }) {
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
        return [node, f.createExpressionStatement(f.createAssignment(
          f.createPropertyAccessExpression(f.createIdentifier('helpers'), name), f.createIdentifier(name)))];
      }
      return ts.visitEachChild(node, visit, context);
    }
    return root => ts.visitNode(root, visit);
  }]);
  try {
    if (found.size !== names.length + Number(enableWidening)) throw Error('Missing test bindings for ' + names);
    return 'export const helpers = {};\n' + ts.createPrinter().printFile(result.transformed[0]);
  } finally {
    result.dispose();
  }
}

const groups = {
  'panel:protocol': {
    files: ['bridge_protocol'], exports: ['BridgeProtocol'],
  },
  'panel:task': {
    files: [], host: ['task_module.js'], exports: ['eprjphysTaskModule'],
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
    exports: ['isPatchSelectable', 'applyWidenTracePatchNative'],
    mocks: ['traceWideningEnabled'],
  },
  'panel:sync-utils': {
    files: ['core_state', 'bridge_client'],
    exports: ['state', 'selectedCheckStages', 'arrayBufferToBase64', 'exportedFileBytes', 'fileOrBlobToBase64'],
  },
  'panel:sync': {
    files: ['canvas_write', 'physics_board', 'physics_patching', 'workbench_bridge',
      'vcs_client', 'physics_intent', 'feature_flags', 'physics_widen'],
    host: ['task_module.js', 'hot_update.js'],
    exports: ['WorkbenchBridge', 'eprjphysTaskModule', 'eprjphysHotUpdate', 'applyStitchPlan',
      'autoLoadOpenPcbIfReady', 'beginCanvasWrite', 'canvasSignature', 'captureSignoffBinding',
      'collectHostDrcForSignoff', 'confirmSignoffExport', 'countNewlyIntroducedDrcErrors',
      'ensureFreshBoardSyncedForVcs', 'extractDrcInfo', 'handleApplySelectedPatches',
      'handleReadCurrentPcb', 'inspectBoardBase64', 'invalidateSignoff', 'listenForCanvasChanges',
      'loadIntentFromBridge', 'loadPanelSessionPointer', 'restoreCachedSession', 'scheduleCanvasCheck',
      'vcsRunCiPipeline', 'verifyCanvasBeforeWrite'],
    mocks: ['renderRailQuickBar', 'updateRailsTabBadge', 'invalidateStitchPreview', 'markStitchStale',
      'notifyVcsUpdated', 'vcsShowErrorBanner', 'ensureFreshBoardSyncedForVcs', 'applyIntentResponseToState',
      'nativeStitchPatch', 'getSelectedCandidatePatches', 'formatLinePatchSpec', 'runPostPatchAutoRecheck',
      'syncStitchActions'],
  },
  'panel:thermal': {
    files: ['core_state', 'shell_chrome', 'intent_presets', 'physics_intent', 'physics_heatmap_overlays', 'physics_thermal'],
    exports: ['state', 'ThermalStudy', 'PhysicsHeatmapOverlays', 'devicePowerOrigin', 'applyIntentResponseToState',
      'buildIntentPayloadForSave', 'getActiveBoundaryOverrides', 'renderConditionsChip',
      'renderRoleEditor', 'saveIntentToBridge'],
    mocks: ['renderIntentDrawer', 'renderDevicePowerEditor'],
  },
  'panel:bridge': {
    files: ['core_state', 'vault_security', 'core_theme', 'components', 'bridge_client', 'engine_version'],
    exports: ['engineVersionMismatch', 'parseEngineSemver', 'compareEngineSemver',
      'formatRunningEngineVersion', 'computeSha256Hex', 'verifyBundledArchiveBuffer',
      'evaluateEngineUpgradeNeed', 'bridgeRequest', 'normalizeError', 'setConnStatus',
      'hasPendingBridgeWork', 'state', 'VaultSecurity', 'initBridgeUrl',
      'getValidatedBridgeBase', 'confirmAndApplyBridgeUrl', 'parseEngineEndpointUrl',
      'classifyEngineEndpoint', 'buildLoopbackFallbackOrigins', 'isLoopbackEndpointUrl',
      'engineSetupCommands', 'detectHostThemeFromEda', 'copyTextToClipboard', 'tryHostUi',
      'packJsonEnvelope', 'unpackJsonEnvelope', 'BridgeProtocol'],
  },
  'panel:write': {
    files: ['core_state', 'canvas_write'],
    exports: ['beginCanvasWrite', 'state'],
  },
  'panel:settings': {
    files: ['core_state', 'bridge_client', 'engine_version', 'shell_chrome'],
    exports: ['foldWorkbenchToPcb', 'markPanelExpanded', 'dispatchEscapeToHost', 'setupMaskedPathControl', 'setPathEditUnlocked', 'syncDaemonLogHint',
      'handleSettingsCheckBridge', 'closeConnectDrawer', 'closeSettingsConfirmModal',
      'initBridgeUrl', 'getValidatedBridgeBase', 'confirmAndApplyBridgeUrl', 'state'],
  },
  'panel:engine': {
    files: ['core_state', 'physics_board', 'engine_version', 'build_trust', 'engine_controller'],
    exports: ['EngineController', 'renderBuildTrustUi',
      'formatRunningEngineVersion', 'evaluateEngineUpgradeNeed', 'verifyBundledArchiveBuffer',
      'computeSha256Hex', 'state'],
  },
  'panel:physics': {
    files: ['core_state', 'components', 'physics_pinout', 'physics_heatmap',
      'physics_patching', 'feature_flags', 'physics_widen'],
    exports: ['state', 'formatLinePatchSpec', 'resolvePinoutMeta', 'showCanvasPatchTooltip'],
  },
  'panel:telemetry': {
    files: ['core_state', 'telemetry_watermark'],
    exports: ['EpTelemetry', 'EpWatermark'],
  },
  'panel:filter': {
    files: ['core_state', 'filter_esd_calc', 'filter_workbench'],
    exports: ['state', 'FilterEsdCalc', 'FilterWorkbench'],
  },
  'panel:canvas-engine': {
    files: ['core_state', 'pcb_canvas_palette', 'pcb_canvas_field', 'pcb_canvas_render', 'pcb_canvas_engine'],
    exports: ['PcbCanvasEngine'],
  },
  'panel:patching-audit': {
    files: ['core_state', 'components', 'feature_flags', 'physics_patching', 'physics_widen'],
    exports: ['state', 'resolveActiveElectricalInputs', 'normalizeJointCatalogPayload',
      'handleWhatIfPrecheck', 'handleDcViaStudyPreview', 'handleJointSynthesisPreview',
      'runPostPatchAutoRecheck', 'handleExportComparisonHtml', 'applyStitchPlan'],
    private: ['computeStitchFreqHint'],
  },
  'panel:silkscreen-audit': {
    files: ['core_state', 'canvas_write', 'physics_board', 'silkscreen_catalog', 'silkscreen_renderer', 'silkscreen_workbench'],
    host: ['task_module.js', 'hot_update.js'],
    exports: ['state', 'eprjphysTaskModule', 'SilkscreenWorkbench', 'beginCanvasWrite', 'markCanvasDirty', 'sameCanvas'],
  },
  'panel:review-audit': {
    files: ['core_state', 'store', 'core_theme', 'components', 'router', 'vcs_client', 'ws_review'],
    exports: ['state', 'Router', 'AppStore', 'Bus'],
  },
  'panel:task-runtime': {
    files: ['core_state', 'bridge_client', 'task_runtime'],
    host: ['task_module.js', 'hot_update.js'],
    exports: ['state', 'eprjphysTaskModule', 'eprjphysHotUpdate', 'syncTaskOta', 'resetTaskOta'],
  },
  'panel:teardown-viewport': {
    files: ['core_state', 'store', 'pcb_canvas_palette', 'pcb_canvas_field', 'pcb_canvas_render',
      'pcb_canvas_engine', 'pcb_viewport', 'physics_heatmap', 'thermal_canvas'],
    exports: ['Bus', 'state', 'PcbCanvasEngine', 'bindPcbViewport', 'getPcbCanvasEngine',
      'bindCanvasLegend', 'createThermalCanvas'],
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
    exports: ['Bus', 'state', 'GndWorkbench'],
  },
  'panel:teardown-silkscreen': {
    files: ['core_state', 'store', 'pcb_canvas_palette', 'pcb_canvas_field', 'pcb_canvas_render',
      'pcb_canvas_engine', 'canvas_write', 'physics_board', 'silkscreen_catalog',
      'silkscreen_renderer', 'silkscreen_workbench'],
    host: ['task_module.js', 'hot_update.js'],
    exports: ['Bus', 'state', 'SilkscreenWorkbench'],
  },
};

export default defineConfig({
  test: { maxWorkers: 2, environment: 'jsdom', unstubGlobals: true, restoreMocks: true },
  plugins: [{
    name: 'panel-scripts',
    resolveId(id) {
      if (id === 'panel:host' || id === 'panel:host-encoding' || Object.hasOwn(groups, id)) return '\0' + id;
    },
    load(id) {
      if (!id.startsWith('\0panel:')) return;
      const source = path => {
        const url = new URL(path, import.meta.url);
        this.addWatchFile(fileURLToPath(url));
        return read(path).replaceAll('__EPRJPHYS_VERSION__', version);
      };
      if (id === '\0panel:host') return source('dist/index.js') + '\nexport default edaEsbuildExportName;';
      if (id === '\0panel:host-encoding') {
        return instrument(source('dist/index.js'), { private: ['sanitizeHostExportBaseName'] }) +
          '\nexport default edaEsbuildExportName;';
      }
      const group = groups[id.substring(1)];
      const needsProtocol = ['bridge_client', 'physics_board', 'workbench_bridge']
        .some(name => group.files.includes(name));
      const wanted = needsProtocol && !group.files.includes('bridge_protocol')
        ? ['bridge_protocol', ...group.files]
        : group.files;
      const files = source('iframe/src/index.tpl.html').split(/\r?\n/)
        .map(line => /^@@include js\/(\w+)\.js$/.exec(line)?.[1])
        .filter(name => wanted.includes(name));
      if (files.length !== wanted.length) throw Error('Missing panel scripts for ' + id);
      const scripts = [...(group.host || []), ...files.map(name => 'iframe/src/js/' + name + '.js')];
      const code = scripts.map(source).join('\n');
      // Setter hooks replace same-scope dependencies, which vi.stubGlobal cannot reach.
      const setters = (group.mocks || []).map(name =>
        'set ' + name + '(value) { ' + name + ' = value; }, get ' + name + '() { return ' + name + '; }');
      return (group.private || group.enableWidening ? instrument(code, group) : code) +
        '\nexport { ' + group.exports.join(', ') + ' };' +
        (setters.length ? '\nexport const mocks = {' + setters.join(', ') + '};' : '');
    },
  }],
});
