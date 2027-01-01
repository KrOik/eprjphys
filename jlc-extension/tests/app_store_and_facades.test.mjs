import { readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, test, vi } from 'vitest';
import {
  createMockAppStore,
  loadFacade,
  loadIsolatedScript,
  loadStoreEnv,
  readIndexTemplate,
} from './helpers/panel_loader.mjs';
import {
  INTERNAL_TYPEOF_GUARD_BUDGET,
  LEGACY_STATE_WRITE_BUDGET,
  STATE_OWNER_FILES,
  extractGuaranteedInternalSymbols,
  scanSourceGuardrails,
} from '../tools/lint-panel.mjs';

const TEST_DIR = path.dirname(fileURLToPath(import.meta.url));

afterEach(() => {
  vi.restoreAllMocks();
});

describe('AppStore slice mutators', () => {
  test('all 6 domain slice mutators update state/state.vcs and coalesce context notifications', () => {
    const { state, Bus, AppStore, rafSpy, flushRaf } = loadStoreEnv();
    const received = [];
    Bus.on('context', ctx => received.push(ctx));

    AppStore.patchBoard({ boardToken: 'tok-123', filename: 'demo.epro2' });
    AppStore.patchAnalysis({ selectedNet: 'VCC_3V3', analyzing: true });
    AppStore.patchCanvas({ canvasDirty: true, canvasDirtyReason: 'track-edit' });
    AppStore.patchEngine({ connected: true, engineVersion: '1.2.3' });
    AppStore.patchVcs({ repoRoot: '/tmp/repo', currentBranch: 'main' });
    AppStore.patchSignoff({ ciTarget: 'release', ciBusy: true });

    expect(state.boardToken).toBe('tok-123');
    expect(state.filename).toBe('demo.epro2');
    expect(state.selectedNet).toBe('VCC_3V3');
    expect(state.analyzing).toBe(true);
    expect(state.canvasDirty).toBe(true);
    expect(state.canvasDirtyReason).toBe('track-edit');
    expect(state.connected).toBe(true);
    expect(state.engineVersion).toBe('1.2.3');
    expect(state.vcs.repoRoot).toBe('/tmp/repo');
    expect(state.vcs.currentBranch).toBe('main');
    expect(state.vcs.ciTarget).toBe('release');
    expect(state.vcs.ciBusy).toBe(true);

    // 6 synchronous mutations must coalesce into a single RAF + single Bus 'context' emit
    expect(rafSpy).toHaveBeenCalledTimes(1);
    expect(received).toHaveLength(0);

    flushRaf();
    expect(received).toHaveLength(1);
    expect(received[0].board.loaded).toBe(true);
    expect(received[0].board.filename).toBe('demo.epro2');
    expect(received[0].engine.connected).toBe(true);
  });

  test('{ silent: true } updates state without scheduling RAF or emitting context', () => {
    const { state, Bus, AppStore, rafSpy, flushRaf } = loadStoreEnv();
    const onContext = vi.fn();
    Bus.on('context', onContext);

    AppStore.patchVcs({ blinkPlaying: true }, { silent: true });
    AppStore.patchCanvas({ canvasDirty: false }, { silent: true });

    expect(state.vcs.blinkPlaying).toBe(true);
    expect(state.canvasDirty).toBe(false);
    expect(rafSpy).not.toHaveBeenCalled();
    flushRaf();
    expect(onContext).not.toHaveBeenCalled();
  });

  test('ignores null or non-object patches safely', () => {
    const { state, AppStore, rafSpy } = loadStoreEnv();
    const prevToken = state.boardToken;
    AppStore.patchBoard(null);
    AppStore.patchAnalysis(undefined);
    AppStore.patchVcs('invalid');
    AppStore.patchSignoff(42);
    expect(state.boardToken).toBe(prevToken);
    expect(rafSpy).not.toHaveBeenCalled();
  });
});

describe('Refactored module facades with resolveDeps()', () => {
  test('BridgeClient executes with injected mock deps without mutating global state', () => {
    const { facade, globalState } = loadFacade(
      'bridge_client.js',
      'BridgeClient',
      { DEFAULT_BRIDGE_URL: 'http://127.0.0.1:8765' },
      ['showBanner', 'showErrorBanner', 'hideBanner'],
    );
    const mockState = { connected: false, vcs: {} };
    const mockStore = createMockAppStore(mockState);

    facade.resolveDeps({
      state: mockState,
      AppStore: mockStore,
      updateDirtyUi: vi.fn(),
    });

    facade.setConnStatus('ok', 'Connected');
    expect(mockStore.patchEngine).toHaveBeenCalled();
    expect(mockState.connected).toBe(true);
    expect(globalState.connected).toBe(false);

    facade.resetDeps();
    expect(facade.resolveDeps().state).toBe(globalState);
  });

  test('VcsClient executes with injected mock deps without mutating global state', () => {
    const { facade, globalState } = loadFacade('vcs_client.js', 'VcsClient');
    const mockState = {
      boardToken: 'b1',
      vcs: { ciBusy: true, ciBinding: { boardToken: 'b1' }, ciReport: { id: 'r1' }, ciGeneration: 1 },
    };
    const mockStore = createMockAppStore(mockState);

    facade.resolveDeps({
      state: mockState,
      AppStore: mockStore,
      notifyVcsUpdated: vi.fn(),
    });

    facade.invalidateSignoff();
    expect(mockStore.patchSignoff).toHaveBeenCalled();
    expect(mockState.vcs.ciBusy).toBe(false);
    expect(mockState.vcs.ciBinding).toBeNull();
    expect(mockState.vcs.ciReport).toBeNull();
    expect(mockState.vcs.ciGeneration).toBe(2);
    expect(globalState.vcs.ciGeneration).toBe(0);

    facade.resetDeps();
    expect(facade.resolveDeps().state).toBe(globalState);
  });

  test('PhysicsBoard executes with injected mock deps without mutating global state', () => {
    const { facade, globalState } = loadFacade('physics_board.js', 'PhysicsBoard', {
      VaultSecurity: { clearUpload: vi.fn() },
      updateDirtyUi: vi.fn(),
      renderHeatmap: vi.fn(),
      renderRightPane: vi.fn(),
      syncStitchActions: vi.fn(),
    });
    const mockState = { boardToken: 'tok-1', boardDirty: false, requestGen: 2, vcs: {} };
    const mockStore = createMockAppStore(mockState);

    facade.resolveDeps({
      state: mockState,
      AppStore: mockStore,
      updateDirtyUi: vi.fn(),
      setControlsLocked: vi.fn(),
      updateCachePill: vi.fn(),
    });

    facade.markCanvasDirty();
    expect(mockStore.patchCanvas).toHaveBeenCalledWith({ lastVerifiedCanvasExport: null });
    expect(mockStore.patchBoard).toHaveBeenCalledWith({ boardDirty: true });
    expect(mockStore.patchAnalysis).toHaveBeenCalled();
    expect(mockState.boardDirty).toBe(true);
    expect(mockState.requestGen).toBe(3);
    expect(globalState.boardDirty).toBe(false);

    facade.resetDeps();
    expect(facade.resolveDeps().state).toBe(globalState);
  });

  test('PhysicsAnalysis executes with injected mock deps without mutating global state', () => {
    const { facade, globalState } = loadFacade('physics_analysis.js', 'PhysicsAnalysis');
    const abort = vi.fn();
    const mockState = {
      activeMode: 'dc',
      analysisRun: { controller: { abort } },
      vcs: {},
    };
    const mockStore = createMockAppStore(mockState);

    facade.resolveDeps({
      state: mockState,
      AppStore: mockStore,
      setControlsLocked: vi.fn(),
      showBanner: vi.fn(),
      syncModeTabs: vi.fn(),
      renderHeatmap: vi.fn(),
    });

    facade.cancelAnalysis();
    expect(abort).toHaveBeenCalledTimes(1);
    facade.selectAnalysisMode('thermal');
    expect(mockStore.patchAnalysis).toHaveBeenCalledWith({ activeMode: 'thermal' });
    expect(mockState.activeMode).toBe('thermal');
    expect(globalState.activeMode).not.toBe('thermal');

    facade.resetDeps();
    expect(facade.resolveDeps().state).toBe(globalState);
  });

  test('PhysicsPatching executes with injected mock deps without mutating global state', () => {
    const stubEl = {
      textContent: '',
      className: '',
      replaceChildren: vi.fn(),
      querySelectorAll: () => [],
    };
    const { facade, globalState } = loadFacade('physics_patching.js', 'PhysicsPatching', {
      $: () => stubEl,
      scheduleHeatmapRender: vi.fn(),
    });
    const mockState = {
      stitchVersion: 1,
      stitchPlan: { plan: [1] },
      stitchReport: { ok: true },
      stitchStale: false,
      stitchRun: null,
      vcs: {},
    };
    const mockStore = createMockAppStore(mockState);

    facade.resolveDeps({
      state: mockState,
      AppStore: mockStore,
      syncStitchActions: vi.fn(),
      renderHeatmap: vi.fn(),
    });

    facade.invalidateStitchPreview('re-run');
    expect(mockStore.patchAnalysis).toHaveBeenCalled();
    expect(mockState.stitchVersion).toBe(2);
    expect(mockState.stitchPlan).toBeNull();
    expect(mockState.stitchReport).toBeNull();
    expect(globalState.stitchVersion).toBe(0);

    facade.resetDeps();
    expect(facade.resolveDeps().state).toBe(globalState);
  });

  test('WsReview exposes resolveDeps/resetDeps and writes via injected AppStore', () => {
    const { facade, globalState } = loadFacade('ws_review.js', 'WsReview', {
      vcsCurrentDiff: vi.fn(() => null),
      vcsCurrentDiffError: vi.fn(() => null),
      vcsBoardDiffChanged: vi.fn(() => false),
      vcsSyncDiffState: vi.fn(),
      vcsRunDiff: vi.fn(),
      vcsCancelDiff: vi.fn(),
    });
    const mockState = { vcs: { filters: null } };
    const mockStore = createMockAppStore(mockState);

    facade.resolveDeps({ state: mockState, AppStore: mockStore });
    const filters = facade.ensureFiltersState();
    expect(filters).toBeTruthy();
    expect(mockStore.patchVcs).toHaveBeenCalled();
    expect(mockState.vcs.filters).toBe(filters);
    expect(globalState.vcs.filters).not.toBe(filters);

    facade.resetDeps();
    expect(facade.resolveDeps().state).toBe(globalState);
  });

  test('WsSignoff exposes resolveDeps/resetDeps and uses injected state', () => {
    const { facade, globalState } = loadFacade('ws_signoff.js', 'WsSignoff', {
      vcsCurrentDiff: vi.fn(() => null),
      vcsRunCiPipeline: vi.fn(),
      vcsCancelCiPipeline: vi.fn(),
      selectCiTarget: vi.fn(),
      confirmSignoffExport: vi.fn(),
      vcsGenerateCiTemplates: vi.fn(),
    });
    const mockState = { vcs: { ciTarget: 'release' } };
    const mockStore = createMockAppStore(mockState);

    facade.resolveDeps({ state: mockState, AppStore: mockStore });
    expect(facade.resolveDeps().state).toBe(mockState);
    expect(facade.resolveDeps().AppStore).toBe(mockStore);
    expect(facade.findingCode({ code: 'DFM_001' })).toBe('DFM_001');
    expect(Array.isArray(facade.getDynamicTargetOptions(null))).toBe(true);

    facade.resetDeps();
    expect(facade.resolveDeps().state).toBe(globalState);
  });
});

describe('index.tpl.html facade exports', () => {
  test('exports all 7 refactored facades and shared foundation factories from module factories', () => {
    const tpl = readIndexTemplate();
    const exported = extractGuaranteedInternalSymbols(tpl);
    for (const name of [
      'createFallbackStore',
      'createModuleDepsResolver',
      'BridgeClient',
      'VcsClient',
      'PhysicsBoard',
      'PhysicsAnalysis',
      'PhysicsPatching',
      'WsReview',
      'WsSignoff',
    ]) {
      expect(exported.has(name), `expected ${name} in exported symbols`).toBe(true);
    }
  });
});

describe('Expanded AppStore mutators and shared factories', () => {
  test('patchIntent, patchReadiness, and patchUi update state and coalesce RAF context notifications', () => {
    const { state, Bus, AppStore, rafSpy, flushRaf } = loadStoreEnv();
    const received = [];
    Bus.on('context', ctx => received.push(ctx));

    AppStore.patchIntent({ intentDirty: true, intentData: { ambient_temp_c: 45 } });
    AppStore.patchReadiness({ readinessBusy: true, readinessAutoTimer: 99 });
    AppStore.patchUi({ activeRightTab: 'thermal', rulesDirty: true, txRunning: true });

    expect(state.intentDirty).toBe(true);
    expect(state.intentData.ambient_temp_c).toBe(45);
    expect(state.readinessBusy).toBe(true);
    expect(state.readinessAutoTimer).toBe(99);
    expect(state.activeRightTab).toBe('thermal');
    expect(state.rulesDirty).toBe(true);
    expect(state.txRunning).toBe(true);

    expect(rafSpy).toHaveBeenCalledTimes(1);
    expect(received).toHaveLength(0);
    flushRaf();
    expect(received).toHaveLength(1);
  });

  test('patchIntent, patchReadiness, and patchUi honor { silent: true }', () => {
    const { state, AppStore, rafSpy } = loadStoreEnv();
    AppStore.patchIntent({ intentDirty: false }, { silent: true });
    AppStore.patchReadiness({ readinessData: { ready: true } }, { silent: true });
    AppStore.patchUi({ activeTarget: { id: 'via-1' } }, { silent: true });

    expect(state.intentDirty).toBe(false);
    expect(state.readinessData).toEqual({ ready: true });
    expect(state.activeTarget).toEqual({ id: 'via-1' });
    expect(rafSpy).not.toHaveBeenCalled();
  });

  test('canonical createFallbackStore supports all 9 patch* methods for isolated target state', () => {
    const { AppStore, createFallbackStore } = loadStoreEnv();
    expect(typeof AppStore.createFallbackStore).toBe('function');

    const target = { vcs: {} };
    const fallback = createFallbackStore(target);
    fallback.patchBoard({ boardToken: 'fb-1' });
    fallback.patchAnalysis({ activeMode: 'thermal' });
    fallback.patchCanvas({ activeLayer: 'Bottom' });
    fallback.patchEngine({ connected: true });
    fallback.patchIntent({ intentDirty: true });
    fallback.patchReadiness({ readinessBusy: true });
    fallback.patchUi({ txRunning: true });
    fallback.patchVcs({ currentBranch: 'dev' });
    fallback.patchSignoff({ ciTarget: 'release' });
    fallback.refresh();

    expect(target.boardToken).toBe('fb-1');
    expect(target.activeMode).toBe('thermal');
    expect(target.activeLayer).toBe('Bottom');
    expect(target.connected).toBe(true);
    expect(target.intentDirty).toBe(true);
    expect(target.readinessBusy).toBe(true);
    expect(target.txRunning).toBe(true);
    expect(target.vcs.currentBranch).toBe('dev');
    expect(target.vcs.ciTarget).toBe('release');
  });

  test('canonical createModuleDepsResolver merges overrides, caches default deps, and resets cleanly', () => {
    const { state, AppStore, createModuleDepsResolver } = loadStoreEnv();
    expect(typeof AppStore.createDepsResolver).toBe('function');

    const resolver = createModuleDepsResolver(() => ({
      helper: 'default-helper',
    }));

    const base = resolver.resolveDeps();
    expect(base.state).toBe(state);
    expect(base.AppStore).toBe(AppStore);
    expect(base.helper).toBe('default-helper');

    const altState = { vcs: {} };
    const overridden = resolver.resolveDeps({ state: altState, helper: 'mock-helper' });
    expect(overridden.state).toBe(altState);
    expect(overridden.helper).toBe('mock-helper');
    // When state is overridden without an explicit AppStore, a fallback store bound to altState is created
    overridden.AppStore.patchBoard({ boardToken: 'alt-token' });
    expect(altState.boardToken).toBe('alt-token');
    expect(state.boardToken).not.toBe('alt-token');

    resolver.resetDeps();
    const restored = resolver.resolveDeps();
    expect(restored.state).toBe(state);
    expect(restored.AppStore).toBe(AppStore);
    expect(restored.helper).toBe('default-helper');
  });
});

describe('Migrated legacy modules via shared panel_loader', () => {
  test('physics_warnings.js writes parse warnings through AppStore.patchAnalysis', () => {
    const mockState = { inspectParseWarnings: [], analyzeParseWarnings: [], vcs: {} };
    const mockStore = createMockAppStore(mockState);
    const { exports } = loadIsolatedScript(
      'physics_warnings.js',
      '{ setParseWarnings, collectParseWarnings }',
      {
        state: mockState,
        AppStore: mockStore,
        renderParseWarningsBar: vi.fn(),
      },
    );

    exports.setParseWarnings('inspect', ['warn-a']);
    expect(mockStore.patchAnalysis).toHaveBeenCalledWith(
      { inspectParseWarnings: ['warn-a'], analyzeParseWarnings: [] },
      { silent: true },
    );
    expect(mockState.inspectParseWarnings).toEqual(['warn-a']);

    exports.setParseWarnings('analyze', ['warn-b']);
    expect(mockStore.patchAnalysis).toHaveBeenCalledWith(
      { analyzeParseWarnings: ['warn-b'] },
      { silent: true },
    );
    expect(mockState.analyzeParseWarnings).toEqual(['warn-b']);
  });

  test('config_hot_reload.js writes autoHotReloadOnConfigChange through AppStore.patchUi', () => {
    const mockState = { autoHotReloadOnConfigChange: true, vcs: {} };
    const mockStore = createMockAppStore(mockState);
    const { exports } = loadIsolatedScript(
      'config_hot_reload.js',
      'EpConfigBus',
      {
        state: mockState,
        AppStore: mockStore,
        AUTO_HOT_RELOAD_STORAGE_KEY: 'test_hot_reload',
      },
    );

    exports.setAutoReload(false);
    expect(mockStore.patchUi).toHaveBeenCalledWith({ autoHotReloadOnConfigChange: false });
    expect(mockState.autoHotReloadOnConfigChange).toBe(false);
    expect(exports.isAutoReloadEnabled()).toBe(false);
  });

  test('vault_security.js clears lastUpload through AppStore.patchBoard', () => {
    const mockState = { lastUpload: { filename: 'old.epro2' }, vcs: {} };
    const mockStore = createMockAppStore(mockState);
    const { exports } = loadIsolatedScript(
      'vault_security.js',
      'VaultSecurity',
      {
        state: mockState,
        AppStore: mockStore,
        getValidatedBridgeBase: () => 'http://127.0.0.1:8765',
      },
    );

    exports.clearUpload();
    expect(mockStore.patchBoard).toHaveBeenCalledWith({ lastUpload: null }, { silent: true });
    expect(mockState.lastUpload).toBeNull();
  });
});

describe('lint-panel.mjs AST guardrails and ratchets', () => {
  test('LEGACY_STATE_WRITE_BUDGET is empty and no script outside store.js defines createFallbackStore', () => {
    expect(Object.keys(LEGACY_STATE_WRITE_BUDGET)).toEqual([]);

    const tpl = readIndexTemplate();
    const guaranteed = extractGuaranteedInternalSymbols(tpl);
    expect(guaranteed.has('AppStore')).toBe(true);
    expect(guaranteed.has('state')).toBe(true);
    expect(guaranteed.has('Bus')).toBe(true);
    expect(guaranteed.has('createFallbackStore')).toBe(true);
    expect(guaranteed.has('createModuleDepsResolver')).toBe(true);
    expect(guaranteed.has('window')).toBe(false);
    expect(guaranteed.has('document')).toBe(false);
    expect(guaranteed.has('eda')).toBe(false);
    expect(guaranteed.has('requestAnimationFrame')).toBe(false);

    const jsDir = path.resolve(TEST_DIR, '../iframe/src/js');
    for (const file of readdirSync(jsDir).filter(f => f.endsWith('.js')).sort()) {
      const src = readFileSync(path.join(jsDir, file), 'utf8');
      const report = scanSourceGuardrails(file, src, guaranteed);
      if (!STATE_OWNER_FILES.has(file)) {
        expect(report.fallbackStoreFactories, `${file} must not define local fallback store`).toEqual([]);
        expect(report.stateWrites, `${file} must not mutate state.* directly`).toEqual([]);
      }
      const budget = INTERNAL_TYPEOF_GUARD_BUDGET[file] ?? 0;
      expect(report.internalTypeofGuards.length, `${file} internal typeof guard budget`).toBeLessThanOrEqual(budget);
    }
  });

  test('AST scanner catches internal typeof guards and fallback store copies while ignoring external host typeof checks', () => {
    const guaranteed = extractGuaranteedInternalSymbols(readIndexTemplate());
    const sample = [
      'if (typeof window !== "undefined" && typeof document !== "undefined") {}',
      'if (typeof eda !== "undefined" && typeof requestAnimationFrame === "function") {}',
      'if (typeof AppStore !== "undefined" && typeof state !== "undefined") {}',
      'function _createFallbackStore() { return {}; }',
      'state.boardToken = "bad";',
    ].join('\n');

    const report = scanSourceGuardrails('synthetic_module.js', sample, guaranteed);
    expect(report.internalTypeofGuards.map(g => g.symbol)).toEqual(['AppStore', 'state']);
    expect(report.fallbackStoreFactories.map(f => f.name)).toEqual(['_createFallbackStore']);
    expect(report.stateWrites.map(w => w.text)).toEqual(['state.boardToken']);
  });
});
