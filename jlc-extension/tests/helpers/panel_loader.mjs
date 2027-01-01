import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { vi } from 'vitest';

const HELPERS_DIR = path.dirname(fileURLToPath(import.meta.url));
const EXTENSION_ROOT = path.resolve(HELPERS_DIR, '../..');

export function readPanelJs(name) {
  return readFileSync(path.resolve(EXTENSION_ROOT, 'iframe/src/js', name), 'utf8');
}

export function readIndexTemplate() {
  return readFileSync(path.resolve(EXTENSION_ROOT, 'iframe/src/index.tpl.html'), 'utf8');
}

export function loadStoreEnv(extraGlobals = {}) {
  const rafQueue = [];
  const rafSpy = vi.fn(cb => {
    rafQueue.push(cb);
    return rafQueue.length;
  });
  const src = [
    readPanelJs('core_utils.js'),
    readPanelJs('core_state.js'),
    readPanelJs('store.js'),
    'return { state, Bus, AppStore, createFallbackStore, createModuleDepsResolver };',
  ].join('\n');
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

export function createFoundationDeps(storeEnv, extraDeps = {}, omitDefaults = []) {
  const baseDeps = {
    state: storeEnv.state,
    Bus: storeEnv.Bus,
    AppStore: storeEnv.AppStore,
    createFallbackStore: storeEnv.createFallbackStore,
    createModuleDepsResolver: storeEnv.createModuleDepsResolver,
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
  return baseDeps;
}

export function loadIsolatedScript(fileNames, returnExpr, extraDeps = {}, omitDefaults = []) {
  const files = Array.isArray(fileNames) ? fileNames : [fileNames];
  const storeEnv = loadStoreEnv();
  const deps = createFoundationDeps(storeEnv, extraDeps, omitDefaults);
  const src = files.map(readPanelJs).join('\n') + '\nreturn (' + returnExpr + ');';
  const exports = new Function(...Object.keys(deps), src)(...Object.values(deps));
  return {
    exports,
    deps,
    storeEnv,
    globalState: storeEnv.state,
    globalAppStore: storeEnv.AppStore,
    Bus: storeEnv.Bus,
  };
}

export function loadFacade(fileName, facadeName, extraDeps = {}, omitDefaults = []) {
  const loaded = loadIsolatedScript(fileName, facadeName, extraDeps, omitDefaults);
  return {
    facade: loaded.exports,
    globalState: loaded.globalState,
    globalAppStore: loaded.globalAppStore,
    Bus: loaded.Bus,
    storeEnv: loaded.storeEnv,
  };
}

export function createMockAppStore(targetState) {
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
    patchIntent: vi.fn((p, o) => apply('intent', p, o)),
    patchReadiness: vi.fn((p, o) => apply('readiness', p, o)),
    patchUi: vi.fn((p, o) => apply('ui', p, o)),
  };
}
