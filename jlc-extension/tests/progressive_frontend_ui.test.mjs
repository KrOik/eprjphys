import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const SRC = resolve(dirname(fileURLToPath(import.meta.url)), '../iframe/src');

function readJs(name) {
  return readFileSync(resolve(SRC, 'js', `${name}.js`), 'utf8');
}

function createProgressiveHarness(extraNames = [], extraGlobals = {}) {
  const elements = {};
  const messages = [];
  let bannerOptions;

  const mount = (...ids) => {
    for (const id of ids) {
      elements[id] = {
        style: {},
        value: '',
        innerHTML: '',
        textContent: '',
        scrollTop: 0,
        scrollLeft: 0,
        querySelector: () => null,
        querySelectorAll: () => [],
        addEventListener() {},
      };
    }
  };

  const sandbox = {
    console,
    URL,
    AbortController,
    Date,
    JSON,
    Math,
    Number,
    String,
    Boolean,
    Map,
    Set,
    Object,
    Array,
    RegExp,
    Error,
    TypeError,
    Promise,
    queueMicrotask: globalThis.queueMicrotask,
    setImmediate,
    setTimeout: (fn, ms) => {
      if (!(ms === 0 || (ms >= 320 && ms <= 750))) {
        throw new Error(`unexpected poll/yield delay ${ms}`);
      }
      globalThis.queueMicrotask(fn);
      return 0;
    },
    clearTimeout: () => {},
    setInterval: () => 1,
    clearInterval: () => {},
    cancelAnimationFrame: () => {},
    state: { boardToken: 'board', rails: [], activeBusyTasks: 0, requestGen: 0 },
    elements,
    $: id => elements[id] || null,
    mount,
    window: { addEventListener() {}, removeEventListener() {} },
    document: { querySelector: () => null, readyState: 'loading', addEventListener() {} },
    PcbCanvasEngine: { create: () => ({}) },
    escapeHtml: s => String(s).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;'),
    fmtNum: (x, d) => Number(x ?? 0).toFixed(d),
    normalizeSeverity: s => s,
    showErrorBanner: err => { throw err; },
    messages,
    showBanner: (message, _level, opts) => {
      bannerOptions = opts;
      messages.push(message);
    },
    hideBanner: () => { bannerOptions = undefined; },
    getBannerOptions: () => bannerOptions,
    AppStore: { refresh() {}, get: () => ({ revision: {}, freshness: {}, conditions: {} }) },
    otaController: { confirmTask() {} },
    PerformanceGuard: {
      confirmBeforeSolve: async () => ({ allowed: true, performanceMode: true }),
      beginPerfTask: () => () => {},
      applyPayload(body, guard) { body.performance_mode = guard.performanceMode; return body; },
      mergeRequestOptions: options => options,
    },
    frame: (seq, item_key, patch) => ({ seq, item_key, patch, at_ms: seq }),
    ...extraGlobals,
  };
  sandbox.global = sandbox;
  sandbox.globalThis = sandbox;

  const ctx = vm.createContext(sandbox);
  const edsBoot = `
    const EDS = {
      ...(() => {
        ${readJs('components')}
        const { reading, currentScale, currents, frequency, scaleSeries } = EDS;
        return { reading, currentScale, currents, frequency, scaleSeries };
      })(),
      MetricAtom: o => JSON.stringify(o),
      EmptyState: o => o.description || o.title,
      TermText: (_key, label) => label,
    };
    globalThis.EDS = EDS;
  `;
  const files = ['progressive_runner', 'engine_controller', ...extraNames];
  const exportsTrailer = [
    'globalThis.ProgressiveRunner = ProgressiveRunner;',
    'globalThis.EngineController = EngineController;',
    extraNames.includes('gnd_workbench') ? 'globalThis.GndWorkbench = GndWorkbench;' : '',
  ].filter(Boolean).join('\n');
  const combined = `${edsBoot}\n${files.map(readJs).join('\n')}\n${exportsTrailer}`;
  vm.runInContext(combined, ctx);
  return ctx;
}

describe('progressive physics frontend runtime contracts', () => {
  it('handles direct and legacy responses without polling', async () => {
    const ctx = createProgressiveHarness();
    for (const answer of [{ ok: true, status: 'done', cache: { hit: true } }, { ok: true, summary: {} }]) {
      const original = { net: 'A' };
      const calls = [];
      const result = await ctx.ProgressiveRunner.run({
        endpoint: '/api/v1/analyze',
        payload: original,
        guard: { performanceMode: true },
        requestFn: async (path, method, body) => {
          calls.push(path);
          expect(method).toBe('POST');
          expect(body).toEqual({ net: 'A', progressive: true, performance_mode: true });
          return answer;
        },
        onDelta: () => { throw new Error('direct response must not poll'); },
        onDone: (value, meta) => {
          expect(value).toBe(answer);
          expect(meta).toEqual({ fromDirect: true });
          calls.push('done');
        },
      });
      expect(result).toBe(answer);
      expect(calls).toEqual(['/api/v1/analyze', 'done']);
      expect(original).toEqual({ net: 'A' });
      expect(ctx.ProgressiveRunner.getActiveHudSummary()).toBeNull();
    }
  });

  it('orders polled deltas, advances cursors, counts down ETA, and updates HUD', async () => {
    const ctx = createProgressiveHarness();
    ctx.mount('edsComputeHud', 'edsComputeHudText');
    let now = 0;
    let ticker = null;
    const origNow = Date.now;
    Date.now = () => now;
    try {
      ctx.setInterval = (fn, ms) => { expect(ms).toBe(1000); ticker = fn; return 9; };
      ctx.clearInterval = id => { expect(id).toBe(9); ticker = null; };
      ctx.state.activePerfModeTasks = 1;
      const seen = [];
      const etas = [];
      const cursors = [];
      const { run, formatEta, renderBarHtml } = ctx.ProgressiveRunner;

      expect(formatEta(12000)).toBe('预计剩余 ~12 秒');
      expect(formatEta(75000)).toBe('预计剩余 ~1 分 15 秒');
      expect(formatEta(null)).toBe('正在估算剩余时间…');
      expect(formatEta(0)).toBe('即将完成…');
      expect(renderBarHtml({ state: 'running', percent: 0, elapsed_ms: 50, eta_ms: 630 })).toMatch(/正在估算剩余时间/);
      const overrun = renderBarHtml({ state: 'running', percent: 28, elapsed_ms: 52400, eta_ms: 0 });
      expect(overrun).toMatch(/已用时 52 秒/);
      expect(overrun).not.toMatch(/即将完成/);
      expect(renderBarHtml({ state: 'running', percent: 99.9, elapsed_ms: 92000, eta_ms: 1 })).toMatch(/99%/);

      const html = renderBarHtml({
        current_label_zh: '<img>',
        current_detail_zh: '第 3 轮',
        completed_items: 1,
        total_items: 3,
        stages: ['done', 'running', 'pending'].map(state => ({ state, label_zh: '<label>' })),
        percent: 55,
        eta_ms: 12000,
      }, { cancelable: true });
      for (const s of ['✓', '◉', '○', '取消', '55%', '1 / 3', '第 3 轮', '预计剩余 ~12 秒']) {
        expect(html).toContain(s);
      }
      expect(html).not.toMatch(/<img>|<label>/);

      await run({
        endpoint: '/api/v1/analyze',
        requestFn: async (path, method) => {
          if (method === 'POST') {
            return { progressive_job: true, job_id: 'xy/1', seq: 0, progress: { percent: 62, eta_ms: 12000 } };
          }
          const url = new URL(path, 'http://localhost');
          expect(url.searchParams.get('job_id')).toBe('xy/1');
          cursors.push(url.searchParams.get('since_seq'));
          if (cursors.length === 1) {
            expect(ctx.$('edsComputeHudText').textContent).toMatch(/性能模式.*62%.*12s/);
            now = 1000;
            ticker();
            return { status: 'running', seq: 8, progress: { percent: 72, eta_ms: 3000 }, deltas: [{ seq: 2 }, { seq: 1 }, { seq: 2 }] };
          }
          return {
            status: 'done', seq: 3, deltas: [{ seq: 2 }, { seq: 3 }],
            progress: { state: 'done', percent: 100, eta_ms: 0 }, final_meta: { stamp: 5 },
          };
        },
        onProgress: p => etas.push(p.eta_ms),
        onDelta: async d => { seen.push(d.seq); },
        onDone: (data, meta) => {
          expect(meta.fromDirect).toBe(false);
          expect(data.stamp).toBe(5);
          seen.push('done');
        },
      });
      expect(seen).toEqual([1, 2, 3, 'done']);
      expect(cursors).toEqual(['0', '2']);
      expect(etas).toEqual([12000, 11000, 9000, 0]);
      expect(ticker).toBeNull();
      expect(ctx.ProgressiveRunner.getActiveHudSummary()).toBeNull();
    } finally {
      Date.now = origNow;
    }
  });

  it('releases job and HUD when progress polling fails', async () => {
    const ctx = createProgressiveHarness();
    const cancelled = [];
    await expect(ctx.ProgressiveRunner.run({
      endpoint: '/api/v1/analyze',
      requestFn: async (path, method, body) => {
        if (path.endsWith('/cancel')) { cancelled.push(body.job_id); return { ok: true }; }
        if (method === 'POST') return { progressive_job: true, job_id: 'stale' };
        throw Object.assign(new Error('old engine'), { httpStatus: 404 });
      },
    })).rejects.toMatchObject({ httpStatus: 404 });
    expect(cancelled).toEqual(['stale']);
    expect(ctx.ProgressiveRunner.getActiveHudSummary()).toBeNull();
  });

  it('stops inflight polls on abort and discards late frames', async () => {
    const ctx = createProgressiveHarness();
    const controller = new AbortController();
    const cancelled = [];
    let finish;
    const job = ctx.ProgressiveRunner.run({
      endpoint: '/api/v1/scan-rails',
      signal: controller.signal,
      requestFn: async (path, method, body, opts) => {
        if (path.endsWith('cancel')) {
          expect(method).toBe('POST');
          expect(opts.signal).toBeFalsy();
          cancelled.push(body);
          return { ok: true };
        }
        if (method === 'POST') return { progressive_job: true, job_id: 'job' };
        const response = new Promise(resolve => { finish = resolve; });
        controller.abort();
        return response;
      },
      onDelta: () => { throw new Error('late delta'); },
      onDone: () => { throw new Error('late result'); },
    });
    await expect(job).rejects.toMatchObject({ name: 'AbortError' });
    expect(cancelled).toEqual([{ job_id: 'job' }]);
    finish({ status: 'done', deltas: [{ seq: 1 }] });
    await new Promise(resolve => setImmediate(resolve));
    expect(ctx.ProgressiveRunner.getActiveHudSummary()).toBeNull();

    await expect(ctx.ProgressiveRunner.run({
      endpoint: '/api/v1/analyze',
      requestFn: async (_path, method) => (
        method === 'POST'
          ? { progressive_job: true, job_id: 'err' }
          : { status: 'error', error: { message: '无有效网格', code: 'NO_GRID' } }
      ),
    })).rejects.toMatchObject({ message: '无有效网格', error_code: 'NO_GRID' });
  });

  it('recovers stale board tokens, merges deltas non-destructively, and caches final analysis', async () => {
    const ctx = createProgressiveHarness(['physics_analysis']);
    ctx.mount(
      'railSelect', 'inputVoltage', 'inputCurrent', 'dxSelect', 'chkCoupled',
      'phyProgressiveBar', 'btnPhysicsPrimary', 'rightBody',
    );
    ctx.$('railSelect').value = 'VCC';
    ctx.$('inputVoltage').value = '3.3';
    ctx.$('dxSelect').value = '0.5';
    ctx.$('chkCoupled').checked = true;
    const target = { id: 'via-1' };
    Object.assign(ctx.state, {
      activeLayer: 'B',
      activeMode: 'temp_c',
      activeRightTab: 'overview',
      activeTarget: target,
      selectedPatchIds: new Set(['P']),
      lastUpload: { sealed: true, origin: 'http://127.0.0.1:49620' },
      analysisCache: new Map(),
      analysis: { summary: { obsolete: true } },
    });
    ctx.$('rightBody').scrollTop = 180;
    const calls = [];
    const modes = [];

    Object.assign(ctx, {
      DEFAULT_TOP_N: 20,
      ANALYSIS_CACHE_MAX: 4,
      getActiveBoundaryOverrides: () => ({}),
      getValidatedBridgeBase: () => 'http://127.0.0.1:49620',
      VaultSecurity: {
        openUpload: async () => ({ filename: 'board', base64: 'data', origin: 'http://127.0.0.1:49620' }),
      },
      inspectBoardBase64: async (_file, _content, opts) => {
        expect(opts.keepGen).toBeTruthy();
        ctx.state.boardToken = 'fresh';
        expect(opts.origin).toBe('http://127.0.0.1:49620');
        return { board_token: 'fresh' };
      },
      renderKpis() {},
      renderLayerTabs() {},
      syncModeTabs() {},
      setParseWarnings() {},
      updateCachePill() {},
      renderRightPane() { ctx.$('rightBody').scrollTop = 0; },
      computeDropPct: () => null,
      renderHeatmap() { modes.push(ctx.state.activeMode); },
      bridgeRequest: async (path, method, payload) => {
        calls.push(path);
        if (method === 'POST') {
          expect(payload.progressive).toBe(true);
          expect(payload.performance_mode).toBe(true);
          if (payload.board_token === 'board') throw { error_code: 'BOARD_TOKEN_NOT_FOUND' };
          expect(payload.board_token).toBe('fresh');
          return { progressive_job: true, job_id: 'p', progress: { pending_items: ['thermal_coupled'] } };
        }
        if (path.endsWith('since_seq=0')) {
          return {
            status: 'running',
            progress: { percent: 48, eta_ms: 6500, pending_items: ['thermal_coupled', 'layout_audit'] },
            deltas: [
              ctx.frame(1, 'grid_roles', { layers: ['T', 'B'] }),
              ctx.frame(2, 'dc_ir_vias', { summary: { net: 'VCC', max_drop_mv: 1 }, heatmaps: [{ layer: 'B', drop_mv: [1] }] }),
              ctx.frame(3, 'rail_patches', { patches: [{ patch_id: 'P' }] }),
            ],
          };
        }
        expect(ctx.state.activeMode).toBe('drop_mv');
        expect(ctx.state.activeLayer).toBe('B');
        expect(ctx.state.selectedPatchIds.has('P')).toBe(true);
        expect(ctx.state.activeTarget).toBe(target);
        expect(ctx.$('rightBody').scrollTop).toBe(180);
        expect(ctx.$('btnPhysicsPrimary').textContent).toMatch(/48%/);
        expect(ctx.state.analysisCache.size).toBe(0);
        return {
          status: 'done',
          progress: { percent: 100 },
          deltas: [
            ctx.frame(4, 'thermal_coupled', { summary: { peak_temp_c: 30 }, heatmaps: [{ layer: 'B', temp_c: [30] }] }),
            ctx.frame(5, 'layout_audit', { layout_audit: { findings: [] } }),
          ],
          final_meta: { summary: { elapsed_ms: 123 }, cache: { hit: false } },
        };
      },
    });

    await ctx.handleAnalyze();
    expect(calls).toHaveLength(4);
    expect(ctx.state.analysis.summary).toEqual({ net: 'VCC', max_drop_mv: 1, peak_temp_c: 30, elapsed_ms: 123 });
    expect(ctx.state.analysis.layout_audit).toBeTruthy();
    expect(ctx.state.analysisCache.size).toBe(1);
    expect(ctx.state.analysisRun).toBeNull();
    expect(ctx.state.activeBusyTasks).toBe(0);
    expect(ctx.state.activeMode).toBe('temp_c');
    expect(modes).toContain('drop_mv');
    expect(ctx.state.activeTarget).toBe(target);
    expect(ctx.state.activeLayer).toBe('B');
    expect(ctx.state.selectedPatchIds.has('P')).toBe(true);
    expect(ctx.$('rightBody').scrollTop).toBe(180);
    expect(ctx.$('phyProgressiveBar').style.display).toBe('none');

    await ctx.handleAnalyze();
    expect(calls).toHaveLength(4);

    let opens = 0;
    let replays = 0;
    ctx.handleReadCurrentPcb = () => {};
    ctx.inspectBoardBase64 = async () => { replays += 1; };
    ctx.VaultSecurity.openUpload = async () => { opens += 1; };
    for (const failure of [{ httpStatus: 404 }, { error_code: 'BOARD_TOKEN_NOT_FOUND' }]) {
      ctx.bridgeRequest = async () => { throw failure; };
      ctx.getValidatedBridgeBase = () => (failure.httpStatus ? 'http://127.0.0.1:49620' : 'https://other.example');
      await expect(ctx.handleAnalyze({ forceRefresh: true })).rejects.toBe(failure);
    }
    expect(opens).toBe(0);
    expect(replays).toBe(0);
  });

  it('prevents pending tabs and thermal KPIs from reporting pass or false absence', () => {
    const ctx = createProgressiveHarness(['physics_analysis', 'physics_heatmap', 'physics_tabs']);
    ctx.mount('rightBody', 'inputVoltage', 'kpiCardDrop', 'kpiCardJ', 'kpiCardTmax', 'kpiCardDeltaT');
    Object.assign(ctx, {
      updateOverviewTabBadge() {},
      updateRailsTabBadge() {},
      updateImpedanceTabBadge() {},
    });
    ctx.state.analysis = { summary: { max_drop_mv: 2, voltage_v: 3.3 }, heatmaps: [] };
    ctx.state.analysisProgress = {
      pendingItems: new Set(['thermal_coupled', 'rail_patches', 'return_path', 'impedance']),
      current_detail_zh: '电热耦合迭代第 3 轮',
      eta_ms: 6000,
      percent: 54,
    };
    ctx.renderKpis();
    for (const id of ['kpiCardTmax', 'kpiCardDeltaT']) {
      expect(ctx.$(id).outerHTML).toMatch(/计算中…/);
      expect(ctx.$(id).outerHTML).toMatch(/第 3 轮/);
      expect(ctx.$(id).outerHTML).not.toMatch(/未生成|通过/);
    }
    for (const tab of ['splits', 'patches', 'impedance']) {
      ctx.state.activeRightTab = tab;
      ctx.renderRightPane();
      expect(ctx.$('rightBody').innerHTML).toMatch(/计算中….*54%.*剩余 ~6 秒/);
      expect(ctx.$('rightBody').innerHTML).not.toMatch(/未检测到|通过/);
    }
    ctx.state.analysisProgress.stopped = true;
    ctx.renderRightPane();
    ctx.renderKpis();
    expect(ctx.$('rightBody').innerHTML).toMatch(/未完成/);
    expect(ctx.$('kpiCardDeltaT').outerHTML).toMatch(/未完成/);
  });

  it('preserves same-board camera and explicit mode selection across new heatmaps', () => {
    const ctx = createProgressiveHarness(['physics_analysis', 'pcb_viewport']);
    ctx.mount('rightBody');
    const cam = { scale: 3, x: 14, y: 26 };
    const engine = { setScene(_s, opts) { if (opts.fit) cam.scale = 1; } };
    ctx.state.geometryHash = 'board-a';
    ctx.setViewportScene(engine, { gridOnly: true });
    cam.scale = 5;
    ctx.state.boardToken = 'refreshed';
    ctx.setViewportScene(engine, { layers: [] });
    expect(cam).toEqual({ scale: 5, x: 14, y: 26 });
    ctx.state.geometryHash = 'board-b';
    ctx.setViewportScene(engine, {});
    expect(cam.scale).toBe(1);

    Object.assign(ctx, {
      renderHeatmap() {},
      renderKpis() {},
      syncModeTabs() {},
      renderLayerTabs() {},
      renderRightPane() {},
      updateOverviewTabBadge() {},
      updateImpedanceTabBadge() {},
    });
    ctx.state.activeMode = 'temp_c';
    ctx.state.analysisRun = { received: new Set(), coupled: true };
    ctx.applyAnalysisDelta(ctx.frame(1, 'dc_ir_vias', { heatmaps: [{ drop_mv: [2] }] }), {});
    expect(ctx.state.activeMode).toBe('drop_mv');
    ctx.selectAnalysisMode('drop_mv');
    ctx.applyAnalysisDelta(ctx.frame(2, 'thermal_coupled', { heatmaps: [{ temp_c: [33] }] }), {});
    expect(ctx.state.activeMode).toBe('drop_mv');
  });

  it('renders rail batches immediately, ranks them, and does not steal the active tab', async () => {
    const ctx = createProgressiveHarness(['physics_analysis', 'feature_flags', 'physics_widen', 'physics_inspector']);
    ctx.mount('railSelect', 'dxSelect', 'chkCoupled', 'rightBody', 'railProgressiveBar');
    Object.assign(ctx.state, {
      rails: [{ net: 'A' }, { net: 'B' }, { net: 'C' }],
      railScanSort: { key: 'rank', dir: 'asc' },
    });
    const body = ctx.$('rightBody');
    let polls = 0;
    const railA = { net: 'A', health_level: 'ok', severity_score: 0 };
    const railB = { net: 'B', health_level: 'error', severity_score: 3 };
    const final = { rails: [{ ...railB, rank: 1 }, { ...railA, rank: 2 }], ok: true };

    Object.assign(ctx, {
      DEFAULT_TOP_N: 10,
      livePhysicsIntent: () => null,
      severityBadgeHtml: s => s,
      updateRailsTabBadge() {},
      switchRightTab(tab) { ctx.state.activeRightTab = tab; ctx.renderRightPane(); },
      renderRightPane() { ctx.renderRailScanProgress(); ctx.renderRailsScanTab(body); body.scrollTop = 0; },
      bridgeRequest: async (_path, method, payload) => {
        if (method === 'POST') {
          expect(payload.progressive).toBe(true);
          expect(ctx.state.activeRightTab).toBe('rails');
          expect(body.innerHTML).toMatch(/<thead>/);
          expect(body.innerHTML).not.toMatch(/未检测到|通过/);
          body.scrollTop = 72;
          return { progressive_job: true, job_id: 'r' };
        }
        if (++polls === 1) {
          return {
            status: 'running',
            deltas: [ctx.frame(1, 'rails_init', { total_rails: 3 }), ctx.frame(2, 'rail_item', { rail: railA })],
          };
        }
        expect(body.scrollTop).toBe(72);
        expect(body.innerHTML).toMatch(/data-rail-net="A"/);
        if (polls === 2) {
          return {
            status: 'running',
            deltas: [
              ctx.frame(3, 'rail_item', { rail: railB }),
              ctx.frame(4, 'rail_skipped', { skipped_envelope: { net: 'C' } }),
            ],
          };
        }
        expect(ctx.state.railScanReport.rails.map(r => [r.net, r.rank])).toEqual([['B', 1], ['A', 2]]);
        expect(ctx.$('railProgressiveBar').innerHTML).toMatch(/已完成 3 \/ 3 路/);
        expect(ctx.state.railScanReport.skipped_envelopes).toHaveLength(1);
        ctx.state.activeRightTab = 'overview';
        return { status: 'done', deltas: [ctx.frame(5, 'rails_full', final)] };
      },
    });
    await ctx.handleScanAllRails();
    expect(ctx.state.railScanReport).toEqual(final);
    expect(ctx.state.activeRightTab).toBe('overview');
    expect(ctx.state.railScanRunning).toBe(false);
  });

  it('merges unordered GND frequency batches, preserves pinned cursor, and renders terminal waveform', async () => {
    const charts = {};
    const ctx = createProgressiveHarness(['gnd_workbench_ports', 'gnd_workbench_curves', 'gnd_workbench'], {
      GndCharts: {
        resetAll() {},
        bindInteractions() {},
        render(o) { charts[o.chartId] = o; return '<div>curve</div>'; },
      },
    });
    ctx.mount(
      'gndScaleError', 'btnGndPlaceVia', 'btnGndExportCsv', 'gndChartsHost', 'gndMeshInfo',
      'gndProgressiveBar', 'gndKpiTransferZ', 'gndKpiVictimNoise', 'railBadgeGndReturn', 'gndCursorBadge',
    );
    const batch = (frequencies_hz, values) => ({
      frequencies_hz, z_self_loop_mohm: values, r_eff_mohm: values, xl_mohm: values, xc_mohm: values,
      peak_transfer_mohm: values, total_freqs: 4,
    });
    const result = {
      ok: true, frequencies_hz: [0, 10, 20, 30], curves: {}, summary: { findings_count: 0 },
      time_domain: { waveforms: [{ label: 'R', time_ns: [0, 1], v_bounce_mv: [1, 4], peak_abs_mv: 4 }] },
      field_snapshots: { grid: { cells: {} } },
    };
    let n = 0;
    ctx.bridgeRequest = async (path, method, payload) => {
      if (path.endsWith('identify')) return { primary_gnd_net: 'GND' };
      if (method === 'POST') {
        expect(path).toBe('/api/v1/gnd-return/scan');
        expect(payload.progressive).toBe(true);
        return { progressive_job: true, job_id: 'g' };
      }
      if (++n === 1) {
        return {
          status: 'running',
          deltas: [
            ctx.frame(1, 'mesh_ports', { gnd_net: 'GND', active_gnd_cells: 158, active_cavity_cells: 26, dx_mm: 1, frequencies_hz: [0, 10, 20, 30] }),
            ctx.frame(2, 'freq_batch', batch([20, 30], [2, 3])),
          ],
        };
      }
      if (n === 2) {
        expect(ctx.$('gndMeshInfo').textContent).toMatch(/158 格/);
        expect(ctx.$('gndProgressiveBar').innerHTML).toMatch(/扫描中 · 已算 2 \/ 4 个频点/);
        expect(charts.gnd_transfer_z.xValues).toEqual([20, 30]);
        expect(ctx.$('railBadgeGndReturn').className || '').not.toMatch(/pass/);
        expect(ctx.$('gndKpiVictimNoise').outerHTML).toMatch(/计算中/);
        ctx.GndWorkbench.setCursorIndex(1);
        return { status: 'running', deltas: [ctx.frame(3, 'freq_batch', batch([0, 10, 20], [5, 1, 22]))] };
      }
      expect(charts.gnd_transfer_z.xValues).toEqual([0, 10, 20, 30]);
      expect(charts.gnd_transfer_z.series[0].values).toEqual([5, 1, 22, 3]);
      expect(charts.gnd_imp_comp.cursorIndex).toBe(3);
      expect(JSON.parse(ctx.$('gndKpiTransferZ').outerHTML).value).toBe(22);
      expect(ctx.$('btnGndExportCsv').disabled).toBe(true);
      return { status: 'done', deltas: [ctx.frame(4, 'gnd_scan_full', result)] };
    };
    expect(await ctx.GndWorkbench.runScan()).toEqual(result);
    expect(charts.gnd_bounce_time.xValues).toEqual([0, 1]);
    expect(charts.gnd_transfer_z.cursorIndex).toBe(3);
    expect(ctx.$('btnGndExportCsv').disabled).toBe(false);
    expect(ctx.$('gndProgressiveBar').style.display).toBe('none');
  });

  it('cancels late job acknowledgments and drains terminal pages', async () => {
    const ctx = createProgressiveHarness();
    let acknowledge;
    const controller = new AbortController();
    const cancelled = [];
    const running = ctx.ProgressiveRunner.run({
      endpoint: '/api/v1/analyze',
      signal: controller.signal,
      requestFn: (path, method, body, options) => {
        if (path.endsWith('cancel')) { cancelled.push(body.job_id); return { ok: true }; }
        expect(method).toBe('POST');
        expect(options.signal).toBeUndefined();
        return new Promise(resolve => { acknowledge = resolve; });
      },
      onDone: () => { throw new Error('cancelled before acknowledgement'); },
    });
    controller.abort();
    await expect(running).rejects.toMatchObject({ name: 'AbortError' });
    acknowledge({ progressive_job: true, job_id: 'late' });
    await new Promise(resolve => setImmediate(resolve));
    expect(cancelled).toEqual(['late']);
    expect(ctx.ProgressiveRunner.getActiveHudSummary()).toBeNull();

    const events = [];
    await ctx.ProgressiveRunner.run({
      endpoint: '/api/v1/analyze',
      requestFn: async (path, method) => {
        if (method === 'POST') return { progressive_job: true, job_id: 'two-pages', seq: 2 };
        const first = path.endsWith('since_seq=0');
        return { status: 'done', seq: 2, deltas: [{ seq: first ? 1 : 2 }], final_meta: { complete: !first } };
      },
      onDelta: d => events.push(d.seq),
      onDone: result => events.push(result.complete),
    });
    expect(events).toEqual([1, 2, true]);

    await expect(ctx.ProgressiveRunner.run({
      endpoint: '/api/v1/analyze',
      requestFn: async (_path, method) => (
        method === 'POST' ? { progressive_job: true, job_id: 'missing' } : { status: 'done', seq: 2, deltas: [{ seq: 2 }] }
      ),
      onDone: () => { throw new Error('incomplete report cannot be cached'); },
    })).rejects.toThrow(/缺少中间结果/);
  });

  it('returns concurrent HUD to the still-active job', async () => {
    const ctx = createProgressiveHarness();
    ctx.mount('edsComputeHud', 'edsComputeHudText');
    const finish = {};
    const launch = (id, percent) => ctx.ProgressiveRunner.run({
      endpoint: `/api/v1/${id}`,
      requestFn: async (_path, method) => {
        if (method === 'POST') return { progressive_job: true, job_id: id, progress: { percent } };
        return new Promise(resolve => { finish[id] = () => resolve({ status: 'done', deltas: [] }); });
      },
    });
    const a = launch('scan-rails', 12);
    const b = launch('analyze', 67);
    await new Promise(resolve => setImmediate(resolve));
    expect(ctx.ProgressiveRunner.getActiveHudSummary().percent).toBe(67);
    finish.analyze();
    await b;
    expect(ctx.$('edsComputeHudText').textContent).toMatch(/12%/);
    finish['scan-rails']();
    await a;
    expect(ctx.ProgressiveRunner.getActiveHudSummary()).toBeNull();
    expect(ctx.$('edsComputeHud').style.display).toBe('none');
  });

  it('retains cancelled cold DC preview without caching or passing pending checks', async () => {
    const ctx = createProgressiveHarness(['physics_analysis', 'physics_heatmap', 'physics_tabs', 'physics_impedance']);
    ctx.mount(
      'railSelect', 'inputVoltage', 'inputCurrent', 'dxSelect', 'chkCoupled', 'rightBody',
      'phyProgressiveBar', 'kpiCardTmax', 'kpiCardDeltaT', 'tabCntImpedance',
    );
    ctx.$('railSelect').value = 'VCC';
    ctx.$('inputVoltage').value = '3.3';
    ctx.$('dxSelect').value = '1';
    ctx.$('chkCoupled').checked = true;
    Object.assign(ctx.state, {
      activeMode: 'drop_mv',
      activeRightTab: 'splits',
      analysisCache: new Map(),
      analysis: { summary: { peak_temp_c: 43 }, impedance: { single_ended_checks: [{ passed: true }] } },
    });
    const cancelled = [];
    let polls = 0;
    Object.assign(ctx, {
      DEFAULT_TOP_N: 20,
      ANALYSIS_CACHE_MAX: 4,
      getActiveBoundaryOverrides: () => ({}),
      updateOverviewTabBadge() {},
      updateRailsTabBadge() {},
      bridgeRequest: async (path, method, body) => {
        if (path.endsWith('/cancel')) { cancelled.push(body.job_id); return { ok: true }; }
        if (method === 'POST') {
          expect(ctx.$('tabCntImpedance').style.display).toBe('none');
          expect(ctx.$('kpiCardTmax').outerHTML).toMatch(/计算中/);
          return { progressive_job: true, job_id: 'cold' };
        }
        if (++polls === 1) {
          return {
            status: 'running',
            progress: { percent: 32 },
            deltas: [ctx.frame(1, 'dc_ir_vias', { summary: { max_drop_mv: 4 }, heatmaps: [{ layer: 'top', drop_mv: [4] }] })],
          };
        }
        expect(ctx.$('rightBody').innerHTML).toMatch(/计算中/);
        ctx.cancelAnalysis();
        return { status: 'done', deltas: [ctx.frame(2, 'thermal_coupled', { summary: { peak_temp_c: 97 } })] };
      },
    });
    await ctx.handleAnalyze();
    expect(cancelled).toEqual(['cold']);
    expect(ctx.state.analysis.summary.max_drop_mv).toBe(4);
    expect(ctx.state.analysis.summary.peak_temp_c).toBeUndefined();
    expect(ctx.state.analysisCache.size).toBe(0);
    expect(ctx.state.activeBusyTasks).toBe(0);
    expect(ctx.state.analysisProgress.stopped).toBe(true);
    expect(ctx.$('rightBody').innerHTML).toMatch(/未完成/);
    expect(ctx.$('rightBody').innerHTML).not.toMatch(/未检测到|通过/);
    expect(ctx.$('kpiCardTmax').outerHTML).toMatch(/未完成/);
  });

  it('extends rail patches from return_path without losing scroll or selection', () => {
    const ctx = createProgressiveHarness(['physics_analysis']);
    ctx.mount('rightBody');
    const run = { received: new Set(), scrollByTab: new Map() };
    Object.assign(ctx.state, {
      activeRightTab: 'patches',
      analysisRun: run,
      selectedPatchIds: new Set(['P']),
      analysisProgress: { pendingItems: new Set(['rail_patches', 'return_path']) },
    });
    const views = [];
    let clamped = false;
    let top = 125;
    Object.defineProperty(ctx.$('rightBody'), 'scrollTop', {
      get() { return top; },
      set(t) { top = clamped ? 0 : t; },
    });
    Object.assign(ctx, {
      renderKpis() {},
      updateOverviewTabBadge() {},
      updateImpedanceTabBadge() {},
      renderRightPane() {
        const stage = ctx.pendingAnalysisTab('patches');
        clamped = !!stage;
        top = 0;
        views.push(stage || ctx.state.analysis.patches.map(p => p.patch_id));
      },
    });
    ctx.applyAnalysisDelta(ctx.frame(1, 'rail_patches', { patches: [] }), { pending_items: [] });
    expect(top).toBe(0);
    ctx.applyAnalysisDelta(ctx.frame(2, 'return_path', { patches: [{ patch_id: 'P' }] }), { pending_items: [] });
    expect(top).toBe(125);
    ctx.applyAnalysisDelta(ctx.frame(3, 'layout_audit', { findings: [] }), { pending_items: [] });
    expect(views).toEqual(['return_path', ['P']]);
    expect(ctx.state.selectedPatchIds.has('P')).toBe(true);
  });

  it('switches rail detail without cancelling the active board scan', async () => {
    const ctx = createProgressiveHarness(['physics_inspector']);
    ctx.mount('rightBody', 'railSelect');
    const sel = ctx.$('railSelect');
    sel.options = [{ value: 'VCC', set selected(on) { if (on) sel.value = this.value; } }];
    let click;
    const row = { getAttribute: () => 'VCC', addEventListener: (_, fn) => { click = fn; } };
    ctx.$('rightBody').querySelectorAll = q => (q === 'tr[data-rail-net]' ? [row] : []);
    const previous = new AbortController();
    const boardScan = new AbortController();
    Object.assign(ctx.state, {
      analysisRun: { controller: previous, finished: Promise.resolve() },
      railScanRun: { controller: boardScan },
      railScanRunning: true,
      railScanSort: { key: 'rank' },
      railScanReport: { rails: [{ net: 'VCC', health_level: 'ok', rank: 1 }] },
    });
    const events = [];
    Object.assign(ctx, {
      severityBadgeHtml: s => s,
      syncRailInputs() {},
      switchRightTab: tab => events.push(tab),
      handleAnalyze: () => events.push(sel.value),
    });
    ctx.renderRailsScanTab(ctx.$('rightBody'));
    await click();
    expect(previous.signal.aborted).toBe(true);
    expect(boardScan.signal.aborted).toBe(false);
    expect(events).toEqual(['overview', 'VCC']);
  });

  it('animates status dotfield for determinate, indeterminate, done, and reduced motion states', async () => {
    const ctx = createProgressiveHarness();
    ctx.mount('edsComputeHud', 'edsComputeHudText', 'edsStatusDotField', 'edsStatusDotCanvas');
    const makeClassList = () => {
      const set = new Set();
      return {
        add: (...ks) => ks.forEach(k => set.add(k)),
        remove: (...ks) => ks.forEach(k => set.delete(k)),
        toggle: (k, on) => (
          on === undefined
            ? (set.has(k) ? (set.delete(k), false) : (set.add(k), true))
            : (on ? set.add(k) : set.delete(k), Boolean(on))
        ),
        contains: k => set.has(k),
      };
    };
    const field = ctx.$('edsStatusDotField');
    field.classList = makeClassList();
    const cv = ctx.$('edsStatusDotCanvas');
    let rect = { width: 180, height: 22 };
    let arcs = 0;
    let clears = 0;
    let gradients = 0;
    let accentDraws = 0;
    const drawCtx = {
      globalAlpha: 1,
      fillStyle: '',
      setTransform() {},
      clearRect() { clears += 1; },
      createRadialGradient() { gradients += 1; return { addColorStop() {} }; },
      fillRect() {},
      beginPath() {},
      arc() { arcs += 1; },
      fill() { if (this.fillStyle === '#1890FF') accentDraws += 1; },
    };
    cv.getBoundingClientRect = () => rect;
    cv.getContext = () => drawCtx;

    let reduced = false;
    ctx.window.devicePixelRatio = 2;
    ctx.window.matchMedia = () => ({ matches: reduced });
    ctx.window.getComputedStyle = () => ({
      getPropertyValue: name => (name === '--accent' ? '#1890FF' : name === '--text-primary' ? '#262626' : ''),
    });

    const rafQueue = new Map();
    let rafSeq = 0;
    ctx.requestAnimationFrame = fn => { const id = ++rafSeq; rafQueue.set(id, fn); return id; };
    ctx.cancelAnimationFrame = id => { rafQueue.delete(id); };
    const timers = [];
    ctx.setTimeout = (fn, ms) => {
      if (ms === 0 || (ms >= 320 && ms <= 750 && ms !== 380)) {
        globalThis.queueMicrotask(fn);
        return 0;
      }
      const id = timers.length + 1;
      timers.push({ id, fn, ms, cleared: false });
      return id;
    };
    ctx.clearTimeout = id => {
      const t = timers.find(x => x.id === id);
      if (t) t.cleared = true;
    };

    // 1) Indeterminate request
    const doneReq = ctx.EngineController.trackRequest('读取板件', false);
    expect(field.classList.contains('is-active')).toBe(true);
    expect(rafQueue.size).toBe(1);
    const [rafId, rafFn] = [...rafQueue.entries()][0];
    rafQueue.delete(rafId);
    rafFn(1200);
    expect(gradients).toBeGreaterThanOrEqual(1);
    expect(arcs).toBeGreaterThanOrEqual(60);
    expect(cv.width).toBe(360);
    expect(cv.height).toBe(44);
    doneReq();
    expect(field.classList.contains('is-active')).toBe(false);
    expect(field.classList.contains('is-done')).toBe(false);
    expect(clears).toBeGreaterThanOrEqual(2);
    const arcsAfterStop = arcs;
    for (const fn of [...rafQueue.values()]) fn(1400);
    expect(arcs).toBe(arcsAfterStop);

    // 2) Determinate progressive job
    arcs = 0;
    accentDraws = 0;
    rafQueue.clear();
    let finishJob;
    const job = ctx.ProgressiveRunner.run({
      endpoint: '/api/v1/analyze',
      requestFn: async (_path, method) => {
        if (method === 'POST') return { progressive_job: true, job_id: 'j1', progress: { percent: 65 } };
        return new Promise(resolve => { finishJob = () => resolve({ status: 'done', deltas: [] }); });
      },
    });
    await new Promise(resolve => setImmediate(resolve));
    expect(ctx.ProgressiveRunner.getActiveHudSummary().known).toBe(true);
    expect(field.classList.contains('is-active')).toBe(true);
    for (let step = 0; step < 30; step++) {
      const entry = [...rafQueue.entries()][0];
      expect(entry).toBeTruthy();
      rafQueue.delete(entry[0]);
      entry[1](step * 16);
    }
    expect(accentDraws).toBeGreaterThan(0);
    finishJob();
    await job;
    expect(ctx.$('edsComputeHud').style.display).toBe('none');
    expect(field.classList.contains('is-done')).toBe(true);
    const fadeTimer = timers.find(t => t.ms === 380 && !t.cleared);
    expect(fadeTimer).toBeTruthy();
    fadeTimer.fn();
    expect(field.classList.contains('is-done')).toBe(false);

    // 3) Reduced motion
    reduced = true;
    rafQueue.clear();
    arcs = 0;
    const doneReduced = ctx.EngineController.trackRequest('索引', false);
    expect(rafQueue.size).toBe(0);
    expect(arcs).toBeGreaterThanOrEqual(60);
    doneReduced();

    // 4) Narrow side slot (< 36px)
    rect = { width: 24, height: 22 };
    arcs = 0;
    const doneNarrow = ctx.EngineController.trackRequest('窄屏', false);
    expect(arcs).toBe(0);
    doneNarrow();
  });
});
