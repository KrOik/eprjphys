// @vitest-environment node
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const SRC_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../iframe/src');

function readSrc(rel) {
  return readFileSync(path.join(SRC_DIR, rel), 'utf8');
}

function runRailContext({ support = '' } = {}) {
  const scripts = [
    'js/core_state.js',
    'js/progressive_runner.js',
    'js/physics_board.js',
    'js/physics_analysis.js',
  ];
  const code = scripts.map((s) => readSrc(s)).join('\n');

  function element() {
    return {
      value: '',
      textContent: '',
      title: '',
      checked: false,
      disabled: false,
      dataset: {},
      children: [],
      attrs: {},
      style: {},
      get options() { return this.children; },
      querySelector() { return null; },
      replaceChildren() { this.children = []; },
      appendChild(child) {
        if (!this.children.length || child.selected) this.value = child.value;
        this.children.push(child);
      },
      getAttribute(name) { return this.attrs[name]; },
      setAttribute(name, value) { this.attrs[name] = value; },
      scrollIntoView() {},
      focus() {},
    };
  }

  const elements = new Map();
  const document = {
    createElement: element,
    getElementById(id) {
      if (!elements.has(id)) elements.set(id, element());
      return elements.get(id);
    },
  };
  const noop = () => {};
  const banners = [];
  const requests = [];
  const guards = [];
  const allowed = { allowed: true, assessment: { isLarge: false } };

  const defer = () => {
    let resolve;
    const promise = new Promise((r) => { resolve = r; });
    return { resolve, promise };
  };
  const flush = () => new Promise((resolve) => setImmediate(resolve));
  const result = (net, layer) => ({ summary: { net, primary_layer: layer }, layers: ['T', 'B'], heatmaps: [] });

  const sandbox = {
    console,
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    setImmediate,
    AbortController: globalThis.AbortController,
    Uint8Array,
    Promise,
    Map,
    Set,
    Date,
    Math,
    JSON,
    Number,
    String,
    Boolean,
    Array,
    Object,
    RegExp,
    Error,
    TypeError,
    document,
    window: { localStorage: { getItem() { return null; } } },
    exportedFileBytes: async (file) => (
      typeof file?.arrayBuffer === 'function'
        ? new Uint8Array(await file.arrayBuffer())
        : new Uint8Array(0)
    ),
    AppStore: { refresh: noop, clearSelection: noop },
    EngineController: { observeTask: noop, syncComputeHud: noop },
    TopologyWorkbench: { invalidate: noop },
    VaultSecurity: { sealUpload: async () => true },
    otaController: { confirmTask: noop },
    getActiveBoundaryOverrides: () => ({}),
    renderParseWarningsBar: noop,
    renderRoleEditor: noop,
    renderRightPane: noop,
    renderLayerTabs: noop,
    renderHeatmap: noop,
    renderKpis: noop,
    syncModeTabs: noop,
    updateRailsTabBadge: noop,
    updateDirtyUi: noop,
    renderIntentDrawer: noop,
    clearEdaHighlights: noop,
    loadIntentFromBridge: noop,
    setConnStatus: noop,
    clearBoardPowerIntent: noop,
    clearAutoWorkspaceBinding: noop,
    seedRailRolesFromRails: () => ({}),
    updateCachePill: noop,
    setParseWarnings: noop,
    hideCanvasTooltip: noop,
    computeDropPct: () => null,
    showBanner: (...args) => banners.push(args),
    fileOrBlobToBase64: async () => 'test',
    showErrorBanner(err) { throw err; },
    PerformanceGuard: {
      confirmBeforeSolve(o) { guards.push(o); return allowed; },
      beginPerfTask: () => noop,
      applyPayload: (data) => data,
      mergeRequestOptions: (o) => o,
      assessLargeProject: () => allowed.assessment,
    },
    bridgeRequest(url, _method, body, opts) {
      const signal = (opts && opts.signal) || sandbox.__api?.state?.analysisRun?.controller?.signal;
      const req = { ...defer(), url, body, signal };
      requests.push(req);
      return req.promise;
    },
  };

  vm.createContext(sandbox);
  vm.runInContext(
    `'use strict';\n${code}\n${support}\n;globalThis.__api = {
      $, state, applyAnalysisResult, envelopeSummaryText, getNetLayerProfile,
      selectPhysicsRail, focusRailPrimaryLayer, applyPhysicsOperatingPoint,
      railsByVoltage, handleLocalFileChange,
      livePhysicsIntent: typeof livePhysicsIntent === 'function' ? livePhysicsIntent : null,
    };`,
    sandbox,
  );

  const api = sandbox.__api;
  const rails = [
    {
      net: 'A', primary_layer: 'T', primary_layer_display: '顶层', analyzable: true,
      nominal_voltage_v: 5, max_current_a: 1, source_refs: ['J1'], load_refs: ['U1'],
    },
    {
      net: 'B', primary_layer: 'B', primary_layer_display: '底层', analyzable: true,
      nominal_voltage_v: 1.8, max_current_a: 0.25, source_refs: ['U1'], load_refs: ['U2'],
    },
    { net: 'X<&>', primary_layer: 'T', analyzable: false, unanalysable_reason: '单端' },
  ];
  api.state.rails = rails;
  api.state.boardToken = 'tok';
  api.state.connected = true;
  api.$('dxSelect').value = '0.5';
  api.$('railSelect').value = 'A';

  return {
    ...api,
    document,
    banners,
    requests,
    guards,
    allowed,
    defer,
    flush,
    result,
    PerformanceGuard: sandbox.PerformanceGuard,
    layers: [{ name: 'T' }, { name: 'B' }],
    rect: (w, h) => [[0, 0], [w, 0], [w, h], [0, h]],
    tr: (layer, x2, w) => ({ net: 'C', layer, x1: 0, y1: 0, x2, y2: 0, w }),
  };
}

describe('physics rail autoswitch, layer inference, and in-flight request ownership', () => {
  it('enforces rail strip DOM, CSS, and boot wiring contracts', () => {
    const html = readSrc('html/ws_physics.html');
    const css = readSrc('css/ws_physics.css');
    const board = readSrc('js/physics_board.js');
    const boot = readSrc('js/boot.js');

    for (const name of ['railQuickBar', 'railSelect', 'railHint', 'btnQuickScanRails']) {
      expect(html.split(`id="${name}"`).length - 1).toBe(1);
    }
    expect(html).toContain('电源检查');
    expect(html + board).not.toContain('railPart');
    expect(html + board).not.toContain('· 6轨');
    for (const selector of ['.phy-canvas-guide', '.layer-role-pill', '.tab.is-net-empty']) {
      expect(css).toContain(selector);
    }
    expect(boot).toContain("$('railSelect').addEventListener('change', () => selectPhysicsRail(");
    expect(boot).toContain('selectPhysicsRail(pill.dataset.railNet)');
    expect(boot).toContain("Bus.on('pcb-scene-ready', focusRailPrimaryLayer)");
  });

  it('does not show legacy free-split numbers as supply current', () => {
    const h = runRailContext();
    const data = h.result('A', 'T');
    const env = {
      version: 1,
      decision: 'allocation_sensitive',
      summary_zh: 'A U2 单独取电最先受限，约 0.457 A。只带板载负载约 0.686 A。优化分流后合计最多约 3.41 A，各支路上限不能相加。是否超限取决于实际分流。',
      branches: [{ ref: 'U4', i_max_a: 3.41 }],
    };
    Object.assign(data.summary, {
      performance_mode: true,
      safe_current_envelope: env,
      skipped_sinks: ['TP1'],
    });
    h.applyAnalysisResult(data, 'client', 'A', false);
    const [message, level] = h.banners.at(-1);
    expect(level).toBe('warn');
    expect(message).toMatch(/补充各支路电流.*已自动跳过/);
    expect(message).not.toMatch(/0\.457|3\.41|0\.686|全量求解|性能模式/);
    expect(env.branches[0].i_max_a).toBe(3.41);

    const old = h.envelopeSummaryText({
      version: 2,
      net: '+3V3',
      decision: 'unknown',
      summary_zh: '+3V3 仅看铜路，LED4 单独取电时最先受限，约 1.25 A。实际负载未知，1 A 仅用于试算。',
    });
    expect(old).toMatch(/供电预算和负载电流/);
    expect(old).not.toMatch(/LED4|1 A|1\.25/);

    const current = '负载 0.6 A 超过供电预算 0.5 A。';
    expect(h.envelopeSummaryText({ version: 2, summary_zh: current })).toBe(current);
  });

  it('handles scene fallback holes, ties, and backend priority', () => {
    const h = runRailContext();
    h.state.pcbScene = {
      layers: h.layers,
      pours: [
        { net: 'C', layer: 'B', ext: h.rect(10, 10), holes: [h.rect(9, 10).reverse()] },
        { net: 'OTHER', layer: 'T', ext: h.rect(100, 100) },
      ],
      traces: [h.tr('T', 5, 1), h.tr('T', 4.2, 1), h.tr('B', 1e-6, 5), h.tr('T', 1, -1)],
    };
    const profile = h.getNetLayerProfile('C');
    expect(profile.layer_count).toBe(2);
    expect(profile.layer_stats.map((s) => s.layer)).toEqual(['T', 'B']);
    expect(profile.layer_stats[1].pour_area_mm2).toBe(10);
    expect(profile.layer_stats[1].trace_count).toBe(0);
    expect(profile.layer_stats[0].trace_count).toBe(3);
    expect(profile.layer_stats[0].trace_area_mm2).toBe(9.2);
    expect(profile.primary_layer).toBe('T');

    h.state.pcbScene = {
      layers: h.layers,
      pours: [{ net: 'C', layer: 'B', ext: h.rect(10, 10) }],
      traces: [h.tr('T', 1, 1)],
    };
    expect(h.getNetLayerProfile('C').primary_layer).toBe('B');
    expect(h.getNetLayerProfile('none').primary_layer).toBeNull();

    h.state.rails.push({ net: 'C', primary_layer: 'T', layer_stats: [{ layer: 'T', trace_count: 2 }] });
    expect(h.getNetLayerProfile('C').layer_count).toBe(1);
    expect(h.getNetLayerProfile('C').primary_layer).toBe('T');

    h.state.analysis = h.result('OTHER', 'B');
    expect(h.getNetLayerProfile('C').primary_layer).toBe('T');
    h.state.analysis = h.result('C', 'B');
    expect(h.getNetLayerProfile('C').primary_layer).toBe('B');
  });

  it('resolves absolute threshold stack order and pad ties', () => {
    const h = runRailContext();
    h.state.pcbScene = {
      layers: h.layers,
      pours: [{ net: 'C', layer: 'T', ext: h.rect(1, 1) }],
      traces: [h.tr('B', 1, 0.75)],
    };
    expect(h.getNetLayerProfile('C').primary_layer).toBe('B');

    h.state.pcbScene = { layers: h.layers, traces: [h.tr('B', 1, 1), h.tr('T', 2, 0.5)] };
    expect(h.getNetLayerProfile('C').primary_layer).toBe('T');

    h.state.pcbScene = {
      layers: h.layers,
      traces: [h.tr('B', 1, 1), h.tr('T', 1, 1)],
      pads: [
        { net: 'C', layer: 'multi-layer', w: 1, h: 1 },
        { net: 'C', layer: 'B', copper: [{ ext: h.rect(2, 2) }] },
      ],
    };
    expect(h.getNetLayerProfile('C').primary_layer).toBe('B');
    expect(h.getNetLayerProfile('C').layer_stats.map((s) => s.pad_area_mm2)).toEqual([1, 5]);

    h.state.pcbScene = { layers: h.layers, traces: [h.tr('B', 1, 1), h.tr('T', 1, 1)] };
    expect(h.getNetLayerProfile('C').primary_layer).toBe('T');

    h.state.rails = [{
      net: 'C',
      layer_stats: [
        { layer: 'T', pour_area_mm2: 100, trace_count: 1 },
        { layer: 'I', pour_area_mm2: 94, trace_count: 2 },
        { layer: 'B', pour_area_mm2: 88, trace_count: 3 },
      ],
    }];
    expect(h.getNetLayerProfile('C').primary_layer).toBe('I');
  });

  it('updates thermal rail selection without duplicate study', async () => {
    const h = runRailContext();
    h.document.getElementById('thermalStudy').hidden = false;
    await h.selectPhysicsRail('A');
    await h.flush();
    expect(h.document.getElementById('railSelect').value).toBe('A');
    expect(h.requests).toHaveLength(0);
    expect(h.guards).toHaveLength(0);
  });

  it('aborts stale responses on quick rail switch and reuses cache', async () => {
    const h = runRailContext();
    h.state.activeMode = 'temp_c';
    h.state.userPickedLayerNet = 'A';
    h.state.railScanReport = { rails: [{ net: 'A' }] };
    const first = h.selectPhysicsRail('A');
    await h.flush();
    expect(h.requests).toHaveLength(1);

    const second = h.selectPhysicsRail('B');
    expect(h.state.userPickedLayerNet).toBeNull();
    expect(h.state.activeLayer).toBe('B');
    expect(h.state.activeMode).toBe('drop_mv');
    expect(h.state.activeTarget.net).toBe('B');
    expect(h.state.analysis).toBeNull();
    expect(h.requests[0].signal.aborted).toBe(true);

    await h.flush();
    expect(h.requests).toHaveLength(2);
    expect(h.guards[1].triggerSource).toBe('rail_switch');
    const current = h.requests[1];
    expect(current.url).toBe('/api/v1/analyze');
    expect(current.body.net).toBe('B');
    expect(current.body.voltage_v).toBe(1.8);
    expect(current.body.current_a).toBe(0.25);
    expect(current.body.force_refresh).toBe(false);
    expect(h.$('railSelect').value).toBe('B');
    expect(h.$('railQuickCount').textContent).toBe('共 3 路电源');
    expect(h.$('railQuickLayer').textContent).toBe('主层:底层');
    expect(h.$('railQuickPath').textContent).toBe('源→载 U1 → U2');

    const pills = h.$('railQuickList').children;
    expect(pills.map((p) => p.dataset.railNet)).toEqual(['B', 'A', 'X<&>']);
    expect(pills[0].attrs['aria-pressed']).toBe('true');
    expect(pills[2].textContent).toBe('X<&>');
    expect(pills.every((p) => p.dataset.epTrack === 'physics_rail_switch')).toBe(true);

    h.requests[0].resolve(h.result('A', 'T'));
    await first;
    expect(h.state.analysisRun.net).toBe('B');
    expect(h.$('btnAnalyze').disabled).toBe(true);
    expect(h.state.analysis).toBeNull();

    await h.selectPhysicsRail('B');
    expect(h.requests).toHaveLength(2);
    expect(current.signal.aborted).toBe(false);
    current.resolve(h.result('B', 'T'));
    await second;
    expect(h.state.activeLayer).toBe('T');
    expect(h.state.activeBusyTasks).toBe(0);
    expect(h.state.analysisRun).toBeNull();
    expect(h.state.railScanReport.rails).toHaveLength(1);

    await h.selectPhysicsRail('X<&>');
    expect(h.state.analysis).toBeNull();
    expect(h.state.activeTarget.net).toBe('X<&>');
    expect(h.state.activeLayer).toBe('T');
    expect(h.requests).toHaveLength(2);

    await h.selectPhysicsRail('B');
    expect(h.requests).toHaveLength(2);
    expect(h.state.lastCacheOrigin).toBe('client');
    expect(h.state.activeLayer).toBe('T');
  });

  it('prevents stale results on late guard resolution and unanalyzable selection', async () => {
    const h = runRailContext();
    const consent = h.defer();
    h.PerformanceGuard.confirmBeforeSolve = () => consent.promise;
    const earlier = h.selectPhysicsRail('A');
    await h.selectPhysicsRail('X<&>');
    consent.resolve(h.allowed);
    await earlier;
    expect(h.requests).toHaveLength(0);

    h.PerformanceGuard.confirmBeforeSolve = () => h.allowed;
    const later = h.selectPhysicsRail('B');
    await h.flush();
    expect(h.requests).toHaveLength(1);
    await h.selectPhysicsRail('X<&>');
    expect(h.requests[0].signal.aborted).toBe(true);
    h.requests[0].resolve(h.result('B', 'B'));
    await later;
    expect(h.state.activeTarget.net).toBe('X<&>');
    expect(h.state.analysis).toBeNull();
    expect(h.state.analysisRun).toBeNull();
    expect(h.state.activeBusyTasks).toBe(0);
    expect(h.$('btnAnalyze').disabled).toBe(false);
    expect(await h.selectPhysicsRail('unknown')).toBe(false);
    expect(h.$('railSelect').value).toBe('X<&>');

    h.state.boardDirty = true;
    await h.selectPhysicsRail('A');
    expect(h.state.boardDirty).toBe(true);
    expect(h.requests).toHaveLength(1);

    h.state.txRunning = true;
    expect(await h.selectPhysicsRail('B')).toBe(false);
    expect(h.$('railSelect').value).toBe('A');
  });

  it('preserves manual layer across scene and second phase but resets for other net', async () => {
    const h = runRailContext();
    h.allowed.assessment.isLarge = true;
    const both = h.selectPhysicsRail('B');
    await h.flush();
    expect(h.requests[0].body.progressive).toBe(true);
    h.state.userPickedLayerNet = 'B';
    h.state.activeLayer = 'T';
    h.focusRailPrimaryLayer();
    expect(h.state.activeLayer).toBe('T');

    h.requests[0].resolve(h.result('B', 'B'));
    await both;
    expect(h.state.activeLayer).toBe('T');
    h.applyAnalysisResult(h.result('B', 'B'), 'client', 'B', false);
    expect(h.state.activeLayer).toBe('T');
    h.applyAnalysisResult({ ...h.result('B', 'B'), layers: ['B'] }, 'computed', 'B', false);
    expect(h.state.activeLayer).toBe('T');

    await h.selectPhysicsRail('A', { autoAnalyze: false });
    expect(h.requests).toHaveLength(1);
    expect(h.state.userPickedLayerNet).toBeNull();
    expect(h.state.analysis).toBeNull();
    h.applyAnalysisResult(h.result('A', 'B'), 'server_disk', 'A', false);
    expect(h.state.activeLayer).toBe('B');
  });

  it('restores scan inputs only on the edited rail', async () => {
    const h = runRailContext();
    const opts = { autoAnalyze: false, scanInputs: { net: 'A', inputVoltage: '3.3', inputCurrent: '0.25' } };
    await h.selectPhysicsRail('A', opts);
    expect(h.$('inputCurrent').value).toBe('0.25');
    await h.selectPhysicsRail('B', opts);
    expect(Boolean(h.$('inputCurrent').dataset.userEdited)).toBe(false);
    expect(Boolean(h.$('inputVoltage').dataset.userEdited)).toBe(false);
    await h.selectPhysicsRail('A', opts);
    expect(h.$('inputVoltage').value).toBe('3.3');
    expect(h.$('inputCurrent').value).toBe('0.25');
    expect(Boolean(h.$('inputCurrent').dataset.userEdited)).toBe(true);
  });

  it('preserves other trial edits on rescan without mutating saved loads', () => {
    const intent = readSrc('js/physics_intent.js');
    const support = intent.slice(
      intent.indexOf('function setTrialCurrent('),
      intent.indexOf('function buildIntentPayloadForSave('),
    );
    const h = runRailContext({ support });
    h.state.intentData = { rails: [{ net: 'A', nominal_voltage_v: 5, max_current_a: 0.7 }, { net: 'B' }] };
    h.$('railSelect').value = 'B';
    h.$('inputVoltage').value = '5.1';
    h.$('inputCurrent').value = '0.4';
    h.$('inputCurrent').dataset.userEdited = 'true';
    const edits = new Map([['A', { inputVoltage: '4.8', inputCurrent: '0.25' }]]);
    const scan = {};
    h.applyPhysicsOperatingPoint(scan, edits);
    const [a, b] = scan.intent.rails;
    expect(a.nominal_voltage_v).toBe(4.8);
    expect(a.max_current_a).toBe(0.25);
    expect(a.field_provenance.max_current_a.purpose).toBe('copper_stress');
    expect(b.max_current_a).toBe(0.4);
    expect(h.state.intentData.rails[0].max_current_a).toBe(0.7);
    expect(h.livePhysicsIntent(25).rails[0].max_current_a).toBe(0.7);
    edits.get('A').inputCurrent = '';
    expect(h.livePhysicsIntent(25, edits).rails[0].max_current_a).toBeUndefined();
  });

  it('drops stale values for scan-only rails and disconnected previews', async () => {
    const h = runRailContext();
    h.state.railScanReport = { rails: [{ net: 'VDD', nominal_voltage_v: 1.2, max_current_a: 0.9 }] };
    h.state.pcbScene = { layers: h.layers, pours: [{ net: 'VDD', layer: 'B', ext: h.rect(5, 3) }] };
    expect(await h.selectPhysicsRail('VDD', { autoAnalyze: false })).toBe(true);
    expect(h.$('railSelect').value).toBe('VDD');
    expect(h.$('inputVoltage').value).toBe('1.2');
    expect(h.$('railQuickCount').textContent).toBe('共 4 路电源');
    expect(h.state.activeLayer).toBe('B');
    expect(h.state.railScanReport.rails).toHaveLength(1);
    expect(h.requests).toHaveLength(0);

    h.applyAnalysisResult(h.result('VDD', 'T'), 'client', 'VDD', false);
    h.state.connected = false;
    await h.selectPhysicsRail('VDD');
    expect(h.state.analysis).toBeNull();
    expect(h.state.lastCacheOrigin).toBeNull();
    expect(h.state.activeTarget.net).toBe('VDD');
    expect(h.state.activeLayer).toBe('B');
    expect(h.$('railSelect').children.map((opt) => opt.value)).toEqual(['VDD', 'B', 'A', 'X<&>']);
    expect(h.$('railSelect').children[0].textContent).toBe('VDD 1.2 V');
    expect(
      h.railsByVoltage([
        { net: 'V12', nominal_voltage_v: 12 },
        { net: 'NC' },
        { net: 'NEG', nominal_voltage_v: -1.2 },
        { net: 'V3_10', nominal_voltage_v: 3.3 },
        { net: 'V3_2', nominal_voltage_v: 3.3 },
      ]).map((r) => r.net),
    ).toEqual(['NEG', 'V3_2', 'V3_10', 'V12', 'NC']);
    expect(h.requests).toHaveLength(0);
  });

  it('respects local file auto-analyze opt-out and late scene arrival', async () => {
    const h = runRailContext();
    const input = { files: [{ name: 'trial.epro2' }], value: 'trial.epro2' };
    const inspect = { board_token: 'board', geometry_hash: 'geom', rails: [{ net: 'C', analyzable: true }] };
    h.state.autoAnalyzeOnLoad = false;
    const first = h.handleLocalFileChange({ target: input });
    await h.flush();
    expect(input.value).toBe('');
    expect(h.requests[0].url).toBe('/api/v1/inspect');
    h.requests[0].resolve(inspect);
    await first;
    await new Promise((r) => setTimeout(r, 5));
    expect(h.requests).toHaveLength(1);

    h.state.pcbScene = { layers: h.layers, traces: [h.tr('B', 3, 1)] };
    h.focusRailPrimaryLayer();
    expect(h.state.activeLayer).toBe('B');

    h.state.autoAnalyzeOnLoad = true;
    const second = h.handleLocalFileChange({ target: input });
    await h.flush();
    h.requests[1].resolve(inspect);
    await second;
    await new Promise((r) => setTimeout(r, 5));
    expect(h.requests).toHaveLength(3);
    expect(h.guards[0].triggerSource).toBe('auto');
    expect(h.requests[2].body.net).toBe('C');
    h.requests[2].resolve(h.result('C', 'B'));
    await h.flush();
    expect(h.state.activeLayer).toBe('B');
    expect(h.state.activeBusyTasks).toBe(0);
  });
});
