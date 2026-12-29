import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const EXT_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '..');

describe('extension canvas dirty sync behavior', () => {
  it('preserves prior results and shows warnings across physics, signoff, topology, stitch, and thermal when markCanvasDirty fires', async () => {
    const noop = () => {};
    function makeEl(id = '') {
      const classes = new Set();
      const attrs = new Map();
      return {
        id,
        value: '',
        textContent: '',
        innerHTML: '',
        title: '',
        hidden: false,
        disabled: false,
        checked: false,
        style: {},
        dataset: {},
        classList: {
          add: (...cs) => cs.forEach(c => classes.add(c)),
          remove: (...cs) => cs.forEach(c => classes.delete(c)),
          contains: c => classes.has(c),
          toggle: (c, force) => {
            const on = force === undefined ? !classes.has(c) : Boolean(force);
            if (on) classes.add(c); else classes.delete(c);
            return on;
          },
        },
        setAttribute: (k, v) => attrs.set(k, String(v)),
        getAttribute: k => attrs.get(k) ?? null,
        removeAttribute: k => attrs.delete(k),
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
        querySelector: sel => (sel === '[data-stitch-step="power"]' || sel === '[data-std-click]' ? makeEl(sel) : null),
        querySelectorAll: () => [],
        closest: () => null,
      };
    }

    const els = new Map();
    const getEl = id => {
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
      stitchPlan: { board_token: 'tok-1', patch_count: 2, patches: [{ net: 'GND' }], steps: { return: 2 }, blocked: [] },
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
        ciReport: { target: 'pr-fast', status: 'pass', stages: [{ id: 'S0:integrity', status: 'pass', executed: true }], metrics: {}, signoff: { level: 'full' } },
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
      setTimeout, clearTimeout, requestAnimationFrame: fn => fn(),
      CLIENT_ID: 't', BUILD_STAMP: 't', MIL_PER_MM: 39.3700787,
      escapeHtml: s => String(s ?? ''),
      fmtNum: (n, d = 1) => (Number.isFinite(Number(n)) ? Number(n).toFixed(d) : '—'),
      edsNum: v => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null),
      $: getEl,
      document: {
        readyState: 'complete',
        hidden: false,
        activeElement: null,
        addEventListener: noop,
        removeEventListener: noop,
        createElement: tag => makeEl(tag),
        createComment: () => ({}),
        querySelector: sel => (sel === '[data-stitch-step="power"]' ? makeEl('stitchPower') : (sel === '.ws-phy-params' ? getEl('wsPhyParams') : null)),
        querySelectorAll: () => [],
      },
      window: { addEventListener: noop, localStorage: { getItem: () => null, setItem: noop }, sessionStorage: { getItem: () => null, setItem: noop } },
      hasEda: () => false,
      canLocateBoardInEda: () => true,
      isPatchSelectable: () => true,
      isPatchPreviewable: () => true,
      isWidenPatch: () => false,
      getSelectedCandidatePatches: () => state.analysis.patches,
      getActiveDesignRules: () => ({}),
      getActiveHeatmap: () => null,
      boardSceneKey: t => `scene:${t}`,
      checkTargetLabel: t => t || 'pr-fast',
      normalizeSeverity: s => s || 'ok',
      severityBadgeHtml: (lvl, label) => `<span class="badge">${label || lvl}</span>`,
      EDS: {
        MetricAtom: o => `<div id="${o.id || ''}" data-stale="${o.stale || ''}">${o.label}:${o.value ?? ''}</div>`,
        VerdictBadge: (l, o) => `<span class="verdict-${l}">${o?.label || l}</span>`,
        InspectorSection: (t, h) => `<section><h3>${t}</h3>${h}</section>`,
        StageCard: d => `<div class="eds-stage-card">${d?.id || ''}</div>`,
        EmptyState: o => `<div>${o.title || ''}:${o.description || ''}</div>`,
        TechDetails: () => '',
        reading: (v, d = 1) => Number(v).toFixed(d),
        currents: a => a.join('/'),
        annotateTerms: noop,
        bindResultHover: noop,
      },
      AppStore: {
        selection: null,
        get: () => ({
          board: { loaded: true, displayName: 'board.epro2' },
          revision: { kind: 'working', sha: null, dirty: state.boardDirty },
          conditions: { voltage_v: 3.3, current_a: 1.0, ambient_c: 25 },
          freshness: { hasResult: Boolean(state.analysis), source: 'solved', stale: state.boardDirty ? '画布已修改，结果已过期' : null, net: '+3V3', scope: 'net' },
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
      ProgressiveRunner: { paint: (el, p) => painted.push([el?.id, p]) },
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
      getPcbCanvasEngine: () => ({ viewport: { width: 100, height: 100, dpr: 1 }, getPatchHitboxes: () => [] }),
      sampleImportHtml: () => '',
      bindSampleImport: noop,
      buildPcbHighlightsFromState: () => ({}),
      formatLayerDisplay: l => l,
      translateSplitKind: k => k,
      translatePatchKind: k => k,
      findingSummary: f => ({ title: f.title || '' }),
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
      envelopeSummaryText: e => e?.summary_zh || '',
      splitTargetId: s => s?.id || 'split',
      buildFallbackFindings: () => [],
      GLOSSARY: { preview: '' },
      CHECK_TARGET_LABELS: { 'pr-fast': '快速检查' },
      PROGRESS_STAGES: [],
      selectedCheckStages: () => [],
      currentPcbScene: () => null,
      ThermalStudy: { sync: noop },
      WorkspaceLayout: { syncEdition: noop },
      EpWatermark: { applyToCanvas: noop, stampCanvasTile: noop },
      EpTelemetry: { track: noop, trackPrimaryAction: noop },
      TopologyWorkbench: { markStale() { this._stale = true; }, invalidate() { this._inv = true; } },
    });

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
      vm.runInContext(readFileSync(resolve(EXT_DIR, name), 'utf8'), ctx, { filename: name });
    }
    const physicsPanel = vm.runInContext('PhysicsPanel', ctx);
    physicsPanel.init();
    ctx.updateDirtyUi = () => {
      if (state.boardDirty && !state.txRunning) {
        ctx.markStitchStale('⚠ 画布已变更，当前显示上次规划/覆盖结果；请先同步 PCB 后再重新规划或应用。');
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
    ctx.TopologyWorkbench.invalidate = () => { throw new Error('TopologyWorkbench.invalidate must not run on markCanvasDirty'); };

    ctx.markCanvasDirty();

    expect(state.boardDirty).toBe(true);
    expect(analysisAbort.signal.aborted).toBe(true);
    expect(scanAbort.signal.aborted).toBe(true);
    expect(stitchAbort.signal.aborted).toBe(true);
    expect(state.analysisProgress).toBeNull();
    expect(state.patchApplyConfirmPending).toBe(false);
    expect(state.vcs.ciBinding).toBeNull();
    expect(topoStaleCalled).toBe(true);

    expect(state.analysis?.summary.net).toBe('+3V3');
    expect(state.railScanReport).toBeTruthy();
    expect(state.railPeakJByNet['geom-1|+3V3']).toBe(10);
    expect(state.whatIfResult).toBeTruthy();
    expect(state.stitchPlan).toBeTruthy();
    expect(state.stitchReport).toBeTruthy();
    expect(state.vcs.ciReport).toBeTruthy();
    expect(state.vcs.ciEmitters).toBeTruthy();
    expect(getEl('stitchStatus').textContent).toContain('画布已变更');
    expect(getEl('dirtyTag').classList.contains('show')).toBe(true);
    expect(getEl('paramStaleTag').hidden).toBe(true);
    expect(getEl('phyKpiStrip').classList.contains('is-param-stale')).toBe(true);
    expect(getEl('phyKpiCompactSummary').innerHTML).toContain('画布已变更（上次结果）');

    ctx.selectPhysicsRail('+3V3');
    expect(state.analysis).toBeTruthy();

    banners.length = 0;
    ctx.handleWhatIfPrecheck();
    ctx.handleDcViaStudyPreview();
    ctx.handleJointSynthesisPreview();
    expect(banners).toHaveLength(3);
    expect(banners.every(([m, l]) => m.includes('画布已变更') && l === 'warn')).toBe(true);

    ctx.renderRightPane();
    expect(getEl('dirtyTag').textContent).toContain('画布已变更，以下为上次结果。');
    state.activeRightTab = 'patches';
    ctx.renderRightPane();
    expect(getEl('rightBody').innerHTML).toContain('id="btnApplyTransaction" class="btn btn-amber" type="button" disabled');
    ctx.updatePatchSelectionToolbarInPlace();
    expect(getEl('btnApplyTransaction').disabled).toBe(true);
    expect(ctx.Router._ws.physics.getSubtitle(ctx.AppStore.get())).not.toContain('画布已变更');
    expect(ctx.Router._ws.physics.renderInspector(null, ctx.AppStore.get())).toContain('画布已变更（上次结果）');

    physicsPanel.setMode('standard');
    physicsPanel.beforeResults(getEl('rightBody'));
    expect(getEl('dirtyTag').textContent).toContain('画布已变更，以下为上次结果。');

    const soCtx = ctx.AppStore.get();
    expect(ctx.Router._ws.signoff.getSubtitle(soCtx)).toContain('画布已变更（上次结果）');
    expect(ctx.Router._ws.signoff.getPrimaryAction(soCtx).label).toBe('同步并重新签核');
    const soPanel = makeEl('wsPanelSignoff');
    ctx.Router._ws.signoff.render(soPanel, soCtx);
    expect(soPanel.innerHTML).toContain('so-stale-strip');
    expect(soPanel.innerHTML).toContain('当前显示上次签核结果');
    const slotEl = makeEl('edsWsSecondary');
    ctx.Router._ws.signoff.renderSecondaryActions(slotEl);
    expect(slotEl.innerHTML).toContain('id="btnSoCopyPrMd" role="menuitem" disabled');
    expect(slotEl.innerHTML).toContain('id="btnSoDlSarif" role="menuitem" disabled');
    expect(slotEl.innerHTML).toContain('id="btnSoDlJunit" role="menuitem" disabled');

    const thRoot = getEl('thermalStudy');
    thRoot.hidden = false;
    getEl('railSelect').value = '+3V3';
    getEl('edsApp').classList.toggle = noop;
    const thCtx = vm.createContext({
      state, $: getEl, console, escapeHtml: s => String(s ?? ''),
      boardSceneKey: t => `scene:${t}`,
      Router: { current: () => 'physics' },
      scheduleHeatmapRender: noop,
      ThermalCanvas: { create: () => ({ update: noop, setHoverTemp: noop }) },
      ThermalView: () => ({ update: noop, setHoverTemp: noop }),
      createThermalCanvas: () => ({ update: noop, setHoverTemp: noop }),
      ensureBoardScene: async () => ({ layers: [{ name: 'Top' }], outline: [], traces: [] }),
      bridgeRequest: async (_p, _m, body) => (body?.catalog
        ? { ok: true, board_token: 'tok-1', devices: [{ refdes: 'U1', name: 'MCU', layer: 'Top', power_w: 0.2 }] }
        : { ok: true, board_token: 'tok-1', fields: [{}], devices: [{ refdes: 'U1', power_w: 0.2, board_temp_c: 55, junction_temp_c: 60 }] }),
      getActiveBoundaryOverrides: () => ({}),
      getActiveDesignRules: () => ({}),
      EDS: { reading: v => String(v), currents: a => a.join('/'), frequency: f => String(f) },
      showBanner: (m, l) => banners.push([m, l]),
      Bus,
      document: { createElement: tag => makeEl(tag), querySelector: () => null, querySelectorAll: () => [], addEventListener: noop },
      AbortController, structuredClone: globalThis.structuredClone, Map, Set, Number, JSON, Math, Object, Array, Promise,
    });
    state.boardDirty = false;
    thRoot.hidden = true;
    thRoot.querySelector = sel => makeEl(sel);
    getEl('thDevice').querySelector = sel => makeEl(sel);
    getEl('thJoule').checked = false;
    getEl('thConvection').value = 'natural';
    getEl('thAmbient').value = '25';
    getEl('thPitch').value = '0.5';
    vm.runInContext(readFileSync(resolve(EXT_DIR, 'iframe/src/js/physics_thermal.js'), 'utf8'), thCtx, { filename: 'physics_thermal.js' });
    const thermalApi = vm.runInContext('ThermalStudy', thCtx);

    state.thermalUnavailableReason = '板卡发热仿真需要引擎 0.4.1 或更高版本。';
    thermalApi.init();
    expect(getEl('btnThermal').disabled).toBe(true);
    expect(getEl('btnThermal').title).toMatch(/0\.4\.1/);
    await getEl('btnThermal').onclick();
    expect(thRoot.hidden).toBe(true);
    state.thermalUnavailableReason = '';
    thermalApi.sync();
    expect(getEl('btnThermal').disabled).toBe(false);
    await getEl('btnThermal').onclick();
    expect(thRoot.hidden).toBe(false);
    state.boardDirty = true;
    Bus.emit('context');
    expect(thRoot.hidden).toBe(false);
    expect(getEl('thStatus').textContent).toContain('画布已变更');
    expect(getEl('thSolve').disabled).toBe(true);

    ctx.invalidateSignoff();
    expect(state.vcs.ciReport).toBeNull();
    expect(state.vcs.ciEmitters).toBeNull();
  });
});
