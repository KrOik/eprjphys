import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, test, vi } from 'vitest';

const TEST_DIR = path.dirname(fileURLToPath(import.meta.url));
const readJs = name => readFileSync(path.resolve(TEST_DIR, '../iframe/src/js', name), 'utf8');

function loadStoreEnv(extraGlobals = {}) {
  const rafQueue = [];
  const rafSpy = vi.fn(cb => {
    rafQueue.push(cb);
    return rafQueue.length;
  });
  const src = readJs('core_utils.js') + '\n' + readJs('core_state.js') + '\n' + readJs('store.js') + '\nreturn { state, Bus, AppStore };';
  const paramNames = ['requestAnimationFrame', ...Object.keys(extraGlobals)];
  const paramValues = [rafSpy, ...Object.values(extraGlobals)];
  const env = new Function(...paramNames, src)(...paramValues);
  return {
    ...env,
    rafSpy,
    flushRaf() {
      while (rafQueue.length) {
        const cb = rafQueue.shift();
        cb(16);
      }
    },
  };
}

function loadFacade(fileName, facadeName, extraDeps = {}, omitDefaults = []) {
  const storeEnv = loadStoreEnv();
  const baseDeps = {
    state: storeEnv.state,
    Bus: storeEnv.Bus,
    AppStore: storeEnv.AppStore,
    $: () => null,
    $$: () => [],
    Router: {
      register: vi.fn(),
      current: vi.fn(() => 'physics'),
      refreshActive: vi.fn(),
      updateToolbar: vi.fn(),
      updateBadges: vi.fn(),
    },
    EDS: {},
    escapeHtml: s => String(s ?? ''),
    showBanner: vi.fn(),
    showErrorBanner: vi.fn(),
    hideBanner: vi.fn(),
    ...extraDeps,
  };
  for (const key of omitDefaults) delete baseDeps[key];
  const src = readJs(fileName) + '\nreturn ' + facadeName + ';';
  const facade = new Function(...Object.keys(baseDeps), src)(...Object.values(baseDeps));
  return { facade, globalState: storeEnv.state, globalAppStore: storeEnv.AppStore, Bus: storeEnv.Bus };
}

function createMockAppStore(targetState) {
  const calls = [];
  const apply = (slice, patch, opts) => {
    calls.push({ slice, patch, opts });
    if (patch && typeof patch === 'object') Object.assign(targetState, patch);
    return targetState;
  };
  const applyVcs = (slice, patch, opts) => {
    calls.push({ slice, patch, opts });
    if (patch && typeof patch === 'object') Object.assign(targetState.vcs, patch);
    return targetState.vcs;
  };
  return {
    calls,
    refresh: vi.fn(),
    patchBoard: vi.fn((p, o) => apply('board', p, o)),
    patchAnalysis: vi.fn((p, o) => apply('analysis', p, o)),
    patchCanvas: vi.fn((p, o) => apply('canvas', p, o)),
    patchEngine: vi.fn((p, o) => apply('engine', p, o)),
    patchVcs: vi.fn((p, o) => applyVcs('vcs', p, o)),
    patchSignoff: vi.fn((p, o) => applyVcs('signoff', p, o)),
  };
}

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
  test('exports all 7 refactored facades from module factories', () => {
    const tpl = readFileSync(path.resolve(TEST_DIR, '../iframe/src/index.tpl.html'), 'utf8');
    for (const name of [
      'BridgeClient',
      'VcsClient',
      'PhysicsBoard',
      'PhysicsAnalysis',
      'PhysicsPatching',
      'WsReview',
      'WsSignoff',
    ]) {
      expect(tpl).toContain(name);
    }
  });
});
