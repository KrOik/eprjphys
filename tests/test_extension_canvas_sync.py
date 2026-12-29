"""Exercise the production iframe and host DRC functions without an EDA installation."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

EXTENSION = Path(__file__).resolve().parents[1] / "jlc-extension"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="Node required for EDA host mock")


def test_canvas_dirty_preserves_results_and_shows_warnings() -> None:
    """When markCanvasDirty fires, all panels keep prior results and show a stale warning."""
    assert NODE
    result = subprocess.run(
        [NODE, "-"],
        cwd=EXTENSION,
        input=r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const noop = () => {};

function makeEl(id = '') {
  const classes = new Set();
  const attrs = new Map();
  const el = {
    id, value: '', textContent: '', innerHTML: '', title: '',
    hidden: false, disabled: false, checked: false, style: {}, dataset: {},
    classList: {
      add: (...cs) => cs.forEach((c) => classes.add(c)),
      remove: (...cs) => cs.forEach((c) => classes.delete(c)),
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        const on = force === undefined ? !classes.has(c) : Boolean(force);
        if (on) classes.add(c); else classes.delete(c);
        return on;
      },
    },
    setAttribute: (k, v) => attrs.set(k, String(v)),
    getAttribute: (k) => attrs.get(k) ?? null,
    removeAttribute: (k) => attrs.delete(k),
    addEventListener: noop,
    appendChild: noop,
    insertBefore: noop,
    before: noop,
    after: noop,
    remove: noop,
    insertAdjacentHTML: noop,
    replaceChildren: noop,
    parentElement: null,
    children: [],
    options: [],
    querySelector: (sel) => (
      sel === '[data-stitch-step="power"]' || sel === '[data-std-click]' ? makeEl(sel) : null
    ),
    querySelectorAll: () => [],
    closest: () => null,
  };
  return el;
}

const els = new Map();
const getEl = (id) => {
  if (!els.has(id)) els.set(id, makeEl(id));
  return els.get(id);
};

const busHandlers = new Map();
const Bus = {
  on: (evt, fn) => {
    if (!busHandlers.has(evt)) busHandlers.set(evt, new Set());
    busHandlers.get(evt).add(fn);
    return () => busHandlers.get(evt).delete(fn);
  },
  emit: (evt, payload) => {
    const s = busHandlers.get(evt);
    if (!s) return;
    for (const fn of s) fn(payload);
  },
};

const state = {
  boardToken: 'tok-1',
  geometryHash: 'geom-1',
  loadedDocumentUuid: 'doc-1',
  loadedBoardIdentity: { documentUuid: 'doc-1', projectUuid: 'proj-1' },
  boardReadVersion: 1,
  canvasRevision: 1,
  requestGen: 1,
  railSelectionVersion: 1,
  boardDirty: false,
  txRunning: false,
  activeBusyTasks: 0,
  connected: true,
  activeRightTab: 'overview',
  stitchVersion: 1,
  stitchPlan: {
    board_token: 'tok-1', patch_count: 2, patches: [{ net: 'GND' }],
    steps: { return: 2 }, blocked: [],
  },
  stitchReport: { board_token: 'tok-1', maps: [] },
  whatIfResult: { net: '+3V3', applied_patches_count: 1 },
  railScanReport: { rails: [{ net: '+3V3', max_drop_mv: 25 }] },
  railPeakJByNet: { 'geom-1|+3V3': 10 },
  analysis: {
    summary: {
      net: '+3V3', max_drop_mv: 25, peak_j_a_per_mm2: 18, peak_temp_c: 42,
      peak_temp_rise_c: 17, ambient_temp_c: 25, health_level: 'ok', overall_summary: 'OK',
    },
    findings: [],
    patches: [{ patch_id: 'p1', kind: 'add_current_via', net: '+3V3', native_supported: true }],
    downgraded: [],
  },
  analysisProgress: { percent: 40, current_label_zh: '求解中' },
  patchApplyConfirmPending: true,
  selectedPatchIds: new Set(['p1']),
  appliedPatchIds: new Set(),
  vcs: {
    ciTarget: 'pr-fast',
    ciBusy: false,
    ciGeneration: 1,
    ciBinding: { token: 'tok-1' },
    ciReport: {
      target: 'pr-fast', status: 'pass',
      stages: [{ id: 'S0:integrity', status: 'pass', executed: true }],
      metrics: {}, signoff: { level: 'full' },
    },
    ciEmitters: { pr_comment_md: '# ok' },
    boardPath: 'board.epro2',
  },
  rails: [{ net: '+3V3', nominal_voltage_v: 3.3, analyzable: true }],
};

getEl('railSelect').value = '+3V3';
getEl('inputVoltage').value = '3.3';
getEl('inputCurrent').value = '1.0';
getEl('dxSelect').value = '0.5';
getEl('paramStaleTag').hidden = true;
getEl('thermalStudy').hidden = false;

const banners = [];
const painted = [];
const ctx = vm.createContext({
  state, Bus, console, TextEncoder, TextDecoder, ArrayBuffer, URLSearchParams, Set, Map,
  setTimeout, clearTimeout, requestAnimationFrame: (fn) => fn(),
  CLIENT_ID: 't', BUILD_STAMP: 't', MIL_PER_MM: 39.3700787,
  escapeHtml: (s) => String(s ?? ''),
  fmtNum: (n, d = 1) => Number.isFinite(Number(n)) ? Number(n).toFixed(d) : '—',
  edsNum: (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
  $: getEl,
  document: {
    readyState: 'complete',
    hidden: false,
    activeElement: null,
    addEventListener: noop,
    removeEventListener: noop,
    createElement: (tag) => makeEl(tag),
    createComment: () => ({}),
    querySelector: (sel) => (
      sel === '[data-stitch-step="power"]'
        ? makeEl('stitchPower')
        : (sel === '.ws-phy-params' ? getEl('wsPhyParams') : null)
    ),
    querySelectorAll: () => [],
  },
  window: {
    addEventListener: noop,
    localStorage: { getItem: () => null, setItem: noop },
    sessionStorage: { getItem: () => null, setItem: noop },
  },
  hasEda: () => false,
  canLocateBoardInEda: () => true,
  isPatchSelectable: () => true,
  isPatchPreviewable: () => true,
  isWidenPatch: () => false,
  getSelectedCandidatePatches: () => state.analysis.patches,
  getActiveDesignRules: () => ({}),
  getActiveHeatmap: () => null,
  boardSceneKey: (t) => 'scene:' + t,
  checkTargetLabel: (t) => t || 'pr-fast',
  normalizeSeverity: (s) => s || 'ok',
  severityBadgeHtml: (lvl, label) => `<span class="badge">${label || lvl}</span>`,
  EDS: {
    MetricAtom: (o) => (
      `<div id="${o.id || ''}" data-stale="${o.stale || ''}">`
      + `${o.label}:${o.value ?? ''}</div>`
    ),
    VerdictBadge: (l, o) => `<span class="verdict-${l}">${o?.label || l}</span>`,
    InspectorSection: (t, h) => `<section><h3>${t}</h3>${h}</section>`,
    StageCard: (d) => `<div class="eds-stage-card">${d?.id || ''}</div>`,
    EmptyState: (o) => `<div>${o.title || ''}:${o.description || ''}</div>`,
    TechDetails: () => '',
    reading: (v, d = 1) => Number(v).toFixed(d),
    currents: (a) => a.join('/'),
    annotateTerms: noop,
    bindResultHover: noop,
  },
  AppStore: {
    selection: null,
    get: () => ({
      board: { loaded: true, displayName: 'board.epro2' },
      revision: { kind: 'working', sha: null, dirty: state.boardDirty },
      conditions: { voltage_v: 3.3, current_a: 1.0, ambient_c: 25 },
      freshness: {
        hasResult: Boolean(state.analysis), source: 'solved',
        stale: state.boardDirty ? '画布已修改，结果已过期' : null, net: '+3V3', scope: 'net',
      },
      provenance: null,
    }),
    refresh: noop,
    clearSelection: noop,
    getRuleSpec: () => null,
    getMetricSpec: () => null,
  },
  Router: {
    _current: 'physics',
    _ws: {},
    current() { return this._current; },
    register(name, def) { this._ws[name] = def; },
    refreshActive: noop,
    updateBadges: noop,
    updateToolbar: noop,
    renderInspector: noop,
  },
  ProgressiveRunner: {
    paint: (el, p) => painted.push([el?.id, p]),
  },
  VaultSecurity: { clearUpload: noop },
  showBanner: (m, l) => banners.push([m, l]),
  hideBanner: noop,
  hideCanvasTooltip: noop,
  renderParseWarningsBar: noop,
  updateCachePill: noop,
  updateRailsTabBadge: noop,
  updateOverviewTabBadge: noop,
  updateImpedanceTabBadge: noop,
  renderLayerTabs: noop,
  scheduleHeatmapRender: noop,
  renderHeatmap: noop,
  syncStitchActions: noop,
  updateAdvButtonLabel: noop,
  updateIntentToggleLabel: noop,
  syncPhysicsDrawerChrome: noop,
  syncInspectorCollapseState: noop,
  renderPcbViewport: () => null,
  getCanvasThemeTokens: () => ({ text: '#000' }),
  getPcbCanvasEngine: () => ({
    viewport: { width: 100, height: 100, dpr: 1 }, getPatchHitboxes: () => [],
  }),
  sampleImportHtml: () => '',
  bindSampleImport: noop,
  buildPcbHighlightsFromState: () => ({}),
  formatLayerDisplay: (l) => l,
  translateSplitKind: (k) => k,
  translatePatchKind: (k) => k,
  findingSummary: (f) => ({ title: f.title || '' }),
  findingPatches: () => [],
  findingGuidanceHtml: () => '',
  findingActionsHtml: () => '',
  getActiveBoundaryOverrides: () => ({}),
  renderRailScanProgress: noop,
  renderRailQuickBar: noop,
  syncRailInputs: noop,
  focusRailPrimaryLayer: noop,
  syncModeTabs: noop,
  renderEmptyOnboarding: noop,
  renderComparisonCardHtml: () => '',
  traceWideningEnabled: () => false,
  isCopperStrapPatch: () => false,
  isLinePatch: () => false,
  formatLinePatchSpec: () => '',
  resolveWidenGeometry: () => ({}),
  hasTraceApi: () => false,
  blockedWidening: () => false,
  getImpedanceChecks: () => null,
  getPhysicsAdvSolverOptions: () => ({}),
  buildRuleOverridesPayload: () => ({}),
  envelopeSummaryText: (e) => e?.summary_zh || '',
  splitTargetId: (s) => s?.id || 'split',
  buildFallbackFindings: () => [],
  GLOSSARY: { preview: '' },
  CHECK_TARGET_LABELS: { 'pr-fast': '快速检查' },
  PROGRESS_STAGES: [],
  selectedCheckStages: () => [],
  checkTargetLabel: (t) => t || 'pr-fast',
  currentPcbScene: () => null,
  ThermalStudy: { sync: noop },
  WorkspaceLayout: { syncEdition: noop },
  EpWatermark: { applyToCanvas: noop, stampCanvasTile: noop },
  EpTelemetry: { track: noop, trackPrimaryAction: noop },
  TopologyWorkbench: { markStale() { this._stale = true; }, invalidate() { this._inv = true; } },
});

// Provide minimal renderKpis/updateDirtyUi stubs overridden by real scripts below
for (const name of [
  'iframe/src/js/physics_board.js',
  'iframe/src/js/physics_patching.js',
  'iframe/src/js/physics_heatmap.js',
  'iframe/src/js/physics_inspector.js',
  'iframe/src/js/physics_standard.js',
  'iframe/src/js/physics_tabs.js',
  'iframe/src/js/ws_physics.js',
  'iframe/src/js/vcs_client.js',
  'iframe/src/js/ws_signoff.js',
]) {
  vm.runInContext(fs.readFileSync(name, 'utf8'), ctx, { filename: name });
}
const physicsPanel = vm.runInContext('PhysicsPanel', ctx);
physicsPanel.init();
ctx.updateDirtyUi = () => {
  if (state.boardDirty && !state.txRunning) {
    ctx.markStitchStale(
      '⚠ 画布已变更，当前显示上次规划/覆盖结果；请先同步 PCB 后再重新规划或应用。',
    );
  }
  getEl('dirtyTag').classList.toggle('show', Boolean(state.boardDirty));
  ctx.renderKpis();
};

const analysisAbort = new AbortController();
const scanAbort = new AbortController();
const stitchAbort = new AbortController();
state.analysisRun = { controller: analysisAbort };
state.railScanRun = { controller: scanAbort };
state.stitchRun = { controller: stitchAbort };
let topoStaleCalled = false;
ctx.TopologyWorkbench.markStale = () => { topoStaleCalled = true; };
ctx.TopologyWorkbench.invalidate = () => {
  throw new Error('TopologyWorkbench.invalidate must not run on markCanvasDirty');
};

// Fire markCanvasDirty
ctx.markCanvasDirty();

// 1. Safety guards active
assert.equal(state.boardDirty, true);
assert.equal(analysisAbort.signal.aborted, true);
assert.equal(scanAbort.signal.aborted, true);
assert.equal(stitchAbort.signal.aborted, true);
assert.equal(state.analysisProgress, null);
assert.equal(state.patchApplyConfirmPending, false);
assert.equal(state.vcs.ciBinding, null);
assert.equal(topoStaleCalled, true);

// 2. Prior results preserved
assert.ok(state.analysis, 'state.analysis must be preserved');
assert.equal(state.analysis.summary.net, '+3V3');
assert.ok(state.railScanReport, 'state.railScanReport must be preserved');
assert.ok(state.railPeakJByNet['geom-1|+3V3'], 'state.railPeakJByNet must be preserved');
assert.ok(state.whatIfResult, 'state.whatIfResult must be preserved');
assert.ok(state.stitchPlan, 'state.stitchPlan must be preserved');
assert.ok(state.stitchReport, 'state.stitchReport must be preserved');
assert.ok(state.vcs.ciReport, 'state.vcs.ciReport must be preserved');
assert.ok(state.vcs.ciEmitters, 'state.vcs.ciEmitters must be preserved');
assert.ok(getEl('stitchStatus').textContent.includes('画布已变更'));
assert.equal(getEl('dirtyTag').classList.contains('show'), true);
assert.equal(
  getEl('paramStaleTag').hidden, true, 'paramStaleTag must remain strictly for param edits',
);
assert.equal(getEl('phyKpiStrip').classList.contains('is-param-stale'), true);
assert.ok(getEl('phyKpiCompactSummary').innerHTML.includes('画布已变更（上次结果）'));

// 3. Re-selecting same rail keeps analysis
ctx.selectPhysicsRail('+3V3');
assert.ok(state.analysis);

// 4. Preview actions are blocked while boardDirty
banners.length = 0;
ctx.handleWhatIfPrecheck();
ctx.handleDcViaStudyPreview();
ctx.handleJointSynthesisPreview();
assert.equal(banners.length, 3);
assert.ok(banners.every(([m, l]) => m.includes('画布已变更') && l === 'warn'));

// 5. Physics Overview (Standard verdict + Advanced Overview banner) & Patches & Inspector
ctx.renderRightPane();
assert.ok(
  getEl('dirtyTag').textContent.includes('画布已变更，以下为上次结果。'),
  'Shared warning must identify stale results',
);
physicsPanel.setMode('advanced');
ctx.renderRightPane();
assert.ok(
  getEl('rightBody').innerHTML.includes('画布已变更'),
  'Advanced Overview must show stale warning',
);
assert.ok(getEl('rightBody').innerHTML.includes('当前显示上次计算结果'));
state.activeRightTab = 'patches';
ctx.renderRightPane();
assert.ok(
  getEl('rightBody').innerHTML.includes(
    'id="btnApplyTransaction" class="btn btn-amber" type="button" disabled',
  ),
  'apply button must be disabled when dirty',
);
ctx.updatePatchSelectionToolbarInPlace();
assert.equal(getEl('btnApplyTransaction').disabled, true);
assert.ok(!ctx.Router._ws.physics.getSubtitle(ctx.AppStore.get()).includes('画布已变更'));
const insHtml = ctx.Router._ws.physics.renderInspector(null, ctx.AppStore.get());
assert.ok(insHtml.includes('画布已变更（上次结果）'));

// 6. Standard mode verdict keeps verdict and displays stale chip
physicsPanel.setMode('standard');
physicsPanel.beforeResults(getEl('rightBody'));
assert.ok(getEl('dirtyTag').textContent.includes('画布已变更，以下为上次结果。'));

// 7. Signoff keeps report, shows stale strip, switches PrimaryAction, disables export buttons
const soCtx = ctx.AppStore.get();
assert.ok(ctx.Router._ws.signoff.getSubtitle(soCtx).includes('画布已变更（上次结果）'));
assert.equal(ctx.Router._ws.signoff.getPrimaryAction(soCtx).label, '同步并重新签核');
const soPanel = makeEl('wsPanelSignoff');
ctx.Router._ws.signoff.render(soPanel, soCtx);
assert.ok(soPanel.innerHTML.includes('so-stale-strip'));
assert.ok(soPanel.innerHTML.includes('当前显示上次签核结果'));
const slotEl = makeEl('edsWsSecondary');
ctx.Router._ws.signoff.renderSecondaryActions(slotEl);
assert.ok(slotEl.innerHTML.includes('id="btnSoCopyPrMd" role="menuitem" disabled'));
assert.ok(slotEl.innerHTML.includes('id="btnSoDlSarif" role="menuitem" disabled'));
assert.ok(slotEl.innerHTML.includes('id="btnSoDlJunit" role="menuitem" disabled'));

// 8. ThermalStudy stays open with previous result and shows warning when boardDirty becomes true
const thRoot = getEl('thermalStudy');
thRoot.hidden = false;
getEl('railSelect').value = '+3V3';
getEl('edsApp').classList.toggle = noop;
const thCtx = vm.createContext({
  state, $: getEl, console, escapeHtml: (s) => String(s ?? ''),
  boardSceneKey: (t) => 'scene:' + t,
  Router: { current: () => 'physics' },
  scheduleHeatmapRender: noop,
  ThermalCanvas: { create: () => ({ update: noop, setHoverTemp: noop }) },
  ThermalView: () => ({ update: noop, setHoverTemp: noop }),
  createThermalCanvas: () => ({ update: noop, setHoverTemp: noop }),
  ensureBoardScene: async () => ({ layers: [{ name: 'Top' }], outline: [], traces: [] }),
  bridgeRequest: async (_p, _m, body) => body?.catalog
    ? ({
        ok: true, board_token: 'tok-1',
        devices: [{ refdes: 'U1', name: 'MCU', layer: 'Top', power_w: 0.2 }],
      })
    : ({
        ok: true, board_token: 'tok-1', fields: [{}],
        devices: [{ refdes: 'U1', power_w: 0.2, board_temp_c: 55, junction_temp_c: 60 }],
      }),
  getActiveBoundaryOverrides: () => ({}),
  getActiveDesignRules: () => ({}),
  EDS: { reading: (v) => String(v), currents: (a) => a.join('/'), frequency: (f) => String(f) },
  showBanner: (m, l) => banners.push([m, l]),
  Bus,
  document: {
    createElement: (tag) => makeEl(tag), querySelector: () => null,
    querySelectorAll: () => [], addEventListener: noop,
  },
  AbortController, structuredClone, Map, Set, Number, JSON, Math, Object, Array, Promise,
});
// Save dirty=false to load thermal result cleanly first
state.boardDirty = false;
thRoot.hidden = true;
thRoot.querySelector = (sel) => makeEl(sel);
getEl('thDevice').querySelector = (sel) => makeEl(sel);
getEl('thJoule').checked = false;
getEl('thConvection').value = 'natural';
getEl('thAmbient').value = '25';
getEl('thPitch').value = '0.5';
vm.runInContext(
  fs.readFileSync('iframe/src/js/physics_thermal.js', 'utf8'),
  thCtx,
  { filename: 'physics_thermal.js' },
);
const thermalApi = vm.runInContext('ThermalStudy', thCtx);
(async () => {
  state.thermalUnavailableReason = '板卡发热仿真需要引擎 0.4.1 或更高版本。';
  thermalApi.init();
  assert.equal(getEl('btnThermal').disabled, true);
  assert.match(getEl('btnThermal').title, /0\.4\.1/);
  await getEl('btnThermal').onclick();
  assert.equal(thRoot.hidden, true);
  state.thermalUnavailableReason = '';
  thermalApi.sync();
  assert.equal(getEl('btnThermal').disabled, false);
  await getEl('btnThermal').onclick();
  assert.equal(thRoot.hidden, false);
  state.boardDirty = true;
  Bus.emit('context');
  assert.equal(thRoot.hidden, false, 'ThermalStudy must stay open when boardDirty becomes true');
  assert.ok(getEl('thStatus').textContent.includes('画布已变更'));
  assert.equal(getEl('thSolve').disabled, true);
  // Explicit invalidateSignoff() without keepReport still clears ciReport
  ctx.invalidateSignoff();
  assert.equal(state.vcs.ciReport, null);
  assert.equal(state.vcs.ciEmitters, null);
  console.log('preserve-ok');
})().catch((e) => { console.error(e); process.exitCode = 1; });
""",
        text=True,
        capture_output=True,
        encoding="utf8",
        timeout=20,
    )
    assert result.returncode == 0 and "preserve-ok" in result.stdout, result.stderr

