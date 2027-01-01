import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { JSDOM } from 'jsdom';
import { expect, test, vi } from 'vitest';

function setupRailScanEnv() {
  const { window } = new JSDOM(
    '<!doctype html><html><body>' +
      '<div id="banner"><div id="bannerBody"></div><div id="bannerActions"></div></div>' +
      '<select id="dxSelect"><option value="0.5" selected>0.5</option></select>' +
      '<input type="checkbox" id="chkCoupled">' +
      '<input type="checkbox" id="chkLoopGnd">' +
      '<input id="intentPathInput" value="">' +
      '<select id="railSelect"><option value="+5V" selected>+5V</option></select>' +
      '<input id="inputVoltage" value="5.0">' +
      '<input id="inputCurrent" value="1.0">' +
      '<button id="btnScanRails"></button>' +
      '<div id="railProgressiveBar"></div>' +
      '</body></html>',
    { url: 'http://localhost/' },
  );
  const { document } = window;
  const counts = {
    renderRightPane: 0,
    updateRailsTabBadge: 0,
    sortAndRank: 0,
    analyzeCalls: [],
  };

  const env = vm.createContext({
    window,
    document,
    URL,
    URLSearchParams,
    AbortController,
    console,
    setTimeout: (fn) => {
      fn();
      return 1;
    },
    clearTimeout() {},
    setInterval: () => 1,
    clearInterval() {},
    Bus: { emit() {}, on() {} },
    AppStore: { refresh() {}, getRuleSpec() { return null; }, select() {} },
    Router: { current: () => 'physics', register() {}, refreshActive() {}, updateBadges() {}, updateToolbar() {} },
    PerformanceGuard: {
      confirmBeforeSolve: async () => ({ allowed: true, performanceMode: false }),
      applyPayload: (b) => b,
      beginPerfTask: () => () => {},
      mergeRequestOptions: (o) => o,
    },
    EngineController: { syncComputeHud() {} },
    ProgressiveRunner: {
      paint() {},
      async run() {},
    },
    showBanner: vi.fn(),
    showErrorBanner: vi.fn(),
    switchRightTab(tab) {
      env.state.activeRightTab = tab;
    },
    updateRailsTabBadge() {
      counts.updateRailsTabBadge += 1;
    },
    renderRightPane() {
      counts.renderRightPane += 1;
    },
    withInspectorScroll(fn) {
      fn();
    },
    edsNum: (n) => (n != null && Number.isFinite(Number(n)) ? Number(n) : null),
    EDS: { EmptyState: () => '', MetricAtom: () => '', VerdictBadge: String, InspectorSection: () => '' },
    AppStore: {
      patchAnalysis(patch) {
        if (patch && typeof patch === 'object') Object.assign(env.state, patch);
        return env.state;
      },
    },
  });

  for (const name of ['bridge_protocol', 'core_utils', 'core_state', 'physics_inspector', 'physics_widen']) {
    const source = readFileSync(new URL('../iframe/src/js/' + name + '.js', import.meta.url), 'utf8');
    vm.runInContext(source, env, { filename: name + '.js' });
  }
  env.state = vm.runInContext('state', env);

  const origSort = env.sortAndRankRailScanRows;
  env.sortAndRankRailScanRows = (rows) => {
    counts.sortAndRank += 1;
    return origSort(rows);
  };

  Object.assign(env.state, {
    boardToken: 'tok_demo',
    geometryHash: 'geom_demo',
    boardDirty: false,
    txRunning: false,
    railScanRunning: false,
    activeRightTab: 'rails',
    railPeakJByNet: {},
    rails: [
      { net: '+5V', analyzable: true },
      { net: '3V3', analyzable: true },
    ],
  });

  return { env, counts };
}

test('handleScanAllRails issues 0 /api/v1/analyze calls and warms railPeakJByNet when scan-rails includes peak_j_a_per_mm2', async () => {
  const { env, counts } = setupRailScanEnv();
  const scanRails = [
    {
      rank: 1,
      net: '+5V',
      health_level: 'ok',
      severity_score: 0.4,
      nominal_voltage_v: 5.0,
      current_a: 1.0,
      max_drop_mv: 12.5,
      max_drop_limit_mv: 250.0,
      ir_drop_ratio: 0.05,
      voltage_drop_pct: 0.25,
      via_max_utilization: 0.2,
      overloaded_vias_count: 0,
      peak_j_a_per_mm2: 18.425,
    },
    {
      rank: 2,
      net: '3V3',
      health_level: 'ok',
      severity_score: 0.2,
      nominal_voltage_v: 3.3,
      current_a: 0.5,
      max_drop_mv: 8.1,
      max_drop_limit_mv: 165.0,
      ir_drop_ratio: 0.049,
      voltage_drop_pct: 0.245,
      via_max_utilization: 0.1,
      overloaded_vias_count: 0,
      peak_j_a_per_mm2: 9.125,
    },
  ];

  env.ProgressiveRunner.run = async ({ onDone }) => {
    onDone({ board_name: 'demo', rails: scanRails.map((r) => ({ ...r })) }, { fromDirect: true });
  };
  env.bridgeRequest = vi.fn(async (url, method, payload) => {
    counts.analyzeCalls.push({ url, method, payload });
    return { summary: { peak_j_a_per_mm2: 99.9 } };
  });

  await env.handleScanAllRails();

  expect(counts.analyzeCalls).toHaveLength(0);
  expect(env.bridgeRequest).not.toHaveBeenCalled();
  // Only the final render in finally (0 intermediate post-scan enrichment renders).
  expect(counts.renderRightPane).toBe(1);
  expect(counts.updateRailsTabBadge).toBe(1);

  expect(env.state.railPeakJByNet['geom_demo|+5V']).toEqual({
    peak_j_a_per_mm2: 18.425,
    current_a: 1.0,
    dx_mm: 0.5,
  });
  expect(env.state.railPeakJByNet['geom_demo|3V3']).toEqual({
    peak_j_a_per_mm2: 9.125,
    current_a: 0.5,
    dx_mm: 0.5,
  });

  // Subsequent lookup for a row omitting peak_j_a_per_mm2 hits the warm cache.
  expect(env.resolveRailPeakCurrentDensity({ net: '+5V', current_a: 1.0 }, { dxMm: 0.5 })).toBe(18.425);
});

test('handleScanAllRails falls back to /api/v1/analyze on legacy bridge and batches sort/badge/DOM renders', async () => {
  const { env, counts } = setupRailScanEnv();
  const legacyRails = Array.from({ length: 6 }, (_, i) => ({
    rank: i + 1,
    net: 'RAIL_' + (i + 1),
    health_level: 'ok',
    severity_score: 0.1 * (6 - i),
    nominal_voltage_v: 3.3,
    current_a: 1.0 + i * 0.2,
    max_drop_mv: 10 + i,
    max_drop_limit_mv: 165.0,
    ir_drop_ratio: 0.06,
    voltage_drop_pct: 0.3,
    via_max_utilization: 0.1,
    overloaded_vias_count: 0,
  }));
  env.state.rails = legacyRails.map((r) => ({ net: r.net, analyzable: true }));

  env.ProgressiveRunner.run = async ({ onDone }) => {
    onDone({ board_name: 'legacy', rails: legacyRails.map((r) => ({ ...r })) }, { fromDirect: true });
  };
  env.bridgeRequest = vi.fn(async (url, method, payload) => {
    counts.analyzeCalls.push({ url, method, payload });
    const idx = Number(String(payload.net).split('_')[1]) || 1;
    return { summary: { peak_j_a_per_mm2: 10 * idx } };
  });

  await env.handleScanAllRails();

  expect(counts.analyzeCalls).toHaveLength(6);
  expect(counts.analyzeCalls.every((c) => c.url === '/api/v1/analyze')).toBe(true);
  // Batched: 1 intermediate flush after rail 4 + 1 final render in finally = 2 (instead of 7 per-iteration renders).
  expect(counts.renderRightPane).toBe(2);
  expect(counts.updateRailsTabBadge).toBe(2);
  expect(counts.sortAndRank).toBe(2);

  for (const r of env.state.railScanReport.rails) {
    expect(Number.isFinite(r.peak_j_a_per_mm2)).toBe(true);
    expect(env.state.railPeakJByNet['geom_demo|' + r.net]?.peak_j_a_per_mm2).toBe(r.peak_j_a_per_mm2);
  }
});

test('handleScanAllRails preserves 404 early-exit and abort handling in legacy fallback', async () => {
  const { env, counts } = setupRailScanEnv();
  const legacyRails = Array.from({ length: 4 }, (_, i) => ({
    rank: i + 1,
    net: 'R' + (i + 1),
    health_level: 'ok',
    severity_score: 0.1,
    nominal_voltage_v: 3.3,
    current_a: 1.0,
    max_drop_mv: 5,
    max_drop_limit_mv: 165.0,
    ir_drop_ratio: 0.03,
    voltage_drop_pct: 0.15,
    via_max_utilization: 0.1,
    overloaded_vias_count: 0,
  }));
  env.state.rails = legacyRails.map((r) => ({ net: r.net, analyzable: true }));

  env.ProgressiveRunner.run = async ({ onDone }) => {
    onDone({ board_name: 'legacy404', rails: legacyRails.map((r) => ({ ...r })) }, { fromDirect: true });
  };
  env.bridgeRequest = vi.fn(async (url, method, payload) => {
    counts.analyzeCalls.push({ url, method, payload });
    throw new Error('HTTP 404 Unexpected path /api/v1/analyze');
  });

  await env.handleScanAllRails();
  // Early-exit on first 404 without retrying remaining 3 rails.
  expect(counts.analyzeCalls).toHaveLength(1);
  expect(env.state.railScanRunning).toBe(false);

  // Abort mid-enrichment stops immediately and marks report incomplete.
  counts.analyzeCalls.length = 0;
  env.bridgeRequest = vi.fn(async (url, method, payload) => {
    counts.analyzeCalls.push({ url, method, payload });
    if (counts.analyzeCalls.length === 1) {
      env.state.railScanRun.controller.abort();
      return { summary: { peak_j_a_per_mm2: 22.5 } };
    }
    return { summary: { peak_j_a_per_mm2: 33.5 } };
  });

  await env.handleScanAllRails();
  expect(counts.analyzeCalls).toHaveLength(1);
  expect(env.state.railScanReport.incomplete).toBe(true);
  expect(env.state.railScanRunning).toBe(false);
});
