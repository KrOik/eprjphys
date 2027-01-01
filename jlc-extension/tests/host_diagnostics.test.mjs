import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { expect, test, vi } from 'vitest';

const EXT_DIR = path.resolve(import.meta.dirname, '..');
const SRC_DIR = path.join(EXT_DIR, 'src');

function loadHostSandbox({ buildChannel = 'dev', windowObj = {}, documentObj = {}, consoleObj = console } = {}) {
  const distSrc = fs
    .readFileSync(path.join(EXT_DIR, 'dist', 'index.js'), 'utf8')
    .replaceAll('__EPRJPHYS_BUILD_CHANNEL__', buildChannel)
    .replaceAll('__EPRJPHYS_VERSION__', '0.4.6')
    .replace(
      'getHostDiagnostics,',
      'getHostDiagnostics, recordHostDiagnostic, getSavedBridgeUrl, setAttrSafe, setStyleImportant, returnPanelFocus,',
    );
  const sandbox = {
    window: windowObj,
    document: documentObj,
    console: consoleObj,
    setTimeout,
    clearTimeout,
    URL,
  };
  vm.createContext(sandbox);
  vm.runInContext(distSrc, sandbox);
  return sandbox.edaEsbuildExportName;
}

test('host diagnostic helper captures suppressed storage and DOM catch errors without throwing and bounds ring buffer', () => {
  const debugSpy = vi.fn();
  const throwingStorage = {
    getItem() {
      throw new Error('storage-denied');
    },
  };
  const host = loadHostSandbox({
    buildChannel: 'dev',
    windowObj: { localStorage: throwingStorage },
    consoleObj: { debug: debugSpy, warn: vi.fn(), error: vi.fn() },
  });

  host.clearHostDiagnostics();
  expect(host.getHostDiagnostics()).toEqual([]);

  // Storage catch in getSavedBridgeUrl preserves default fallback URL and records diagnostic.
  const url = host.getSavedBridgeUrl();
  expect(url).toBe('http://127.0.0.1:49620');

  // DOM catch in setAttrSafe and setStyleImportant records diagnostics without throwing.
  const brokenEl = {
    setAttribute() {
      throw new Error('attr-readonly');
    },
    style: {
      setProperty() {
        throw new Error('style-prop-blocked');
      },
      set width(_v) {
        throw new Error('style-assign-blocked');
      },
    },
  };
  expect(() => host.setAttrSafe(brokenEl, 'data-test', '1')).not.toThrow();
  expect(() => host.setStyleImportant(brokenEl, 'width', 'width', '160px')).not.toThrow();

  const entries = host.getHostDiagnostics();
  expect(entries.map((e) => [e.category, e.context, e.message])).toEqual([
    ['storage', 'getSavedBridgeUrl', 'storage-denied'],
    ['dom', 'setAttrSafe:data-test', 'attr-readonly'],
    ['dom', 'setStyleImportant.setProperty:width', 'style-prop-blocked'],
    ['dom', 'setStyleImportant.assign:width', 'style-assign-blocked'],
  ]);
  expect(debugSpy).toHaveBeenCalledTimes(4);

  // Ring buffer stays bounded at 64 entries, evicting oldest entries first.
  host.clearHostDiagnostics();
  for (let i = 0; i < 80; i += 1) {
    host.recordHostDiagnostic('dom', 'overflow-' + i, new Error('err-' + i));
  }
  const bounded = host.getHostDiagnostics();
  expect(bounded).toHaveLength(64);
  expect(bounded[0].context).toBe('overflow-16');
  expect(bounded[63].context).toBe('overflow-79');
});

test('host diagnostic logging in store mode captures suppressed errors with zero writes to window.parent.document', () => {
  const debugSpy = vi.fn();
  const createElementSpy = vi.fn();
  const appendChildSpy = vi.fn();
  const setAttrSpy = vi.fn();
  const mockParentDoc = {
    head: { appendChild: appendChildSpy },
    body: { appendChild: appendChildSpy },
    createElement: createElementSpy,
    querySelectorAll: () => [],
    querySelector: () => null,
  };
  const mockParentWin = {
    document: mockParentDoc,
    focus: vi.fn(),
  };
  const throwingLocalDoc = {
    activeElement: {
      blur() {
        throw new Error('blur-blocked');
      },
    },
  };
  const throwingStorage = {
    getItem() {
      throw new Error('store-storage-blocked');
    },
  };

  const host = loadHostSandbox({
    buildChannel: 'store',
    windowObj: {
      parent: mockParentWin,
      document: throwingLocalDoc,
      localStorage: throwingStorage,
    },
    documentObj: throwingLocalDoc,
    consoleObj: { debug: debugSpy, warn: vi.fn(), error: vi.fn() },
  });

  host.clearHostDiagnostics();
  expect(host.getBuildInfo().buildChannel).toBe('store');
  expect(host.getSavedBridgeUrl()).toBe('http://127.0.0.1:49620');
  expect(host.returnPanelFocus(mockParentWin, null, { setAttribute: setAttrSpy }, throwingLocalDoc)).toBe(false);

  const entries = host.getHostDiagnostics();
  expect(entries.map((e) => [e.category, e.context, e.message])).toEqual([
    ['storage', 'getSavedBridgeUrl', 'store-storage-blocked'],
    ['focus', 'returnPanelFocus.blurLocal', 'blur-blocked'],
  ]);
  expect(debugSpy).not.toHaveBeenCalled();
  expect(createElementSpy).not.toHaveBeenCalled();
  expect(appendChildSpy).not.toHaveBeenCalled();
  expect(setAttrSpy).not.toHaveBeenCalled();
});

test('host and task source partials satisfy line-count, empty-catch, unit-constant, and marker-slicing guardrails', () => {
  const dirs = ['.', 'host', 'shared', 'task'];
  const sourceFiles = [];
  for (const rel of dirs) {
    const dirPath = path.join(SRC_DIR, rel);
    for (const name of fs.readdirSync(dirPath)) {
      if (name.endsWith('.js')) {
        sourceFiles.push(path.join(dirPath, name));
      }
    }
  }
  expect(sourceFiles.length).toBeGreaterThan(20);

  for (const filePath of sourceFiles) {
    const lines = fs.readFileSync(filePath, 'utf8').split(/\r?\n/);
    expect(lines.length, path.relative(EXT_DIR, filePath)).toBeLessThanOrEqual(600);
  }

  for (const rel of ['host', 'shared']) {
    const dirPath = path.join(SRC_DIR, rel);
    for (const name of fs.readdirSync(dirPath)) {
      if (!name.endsWith('.js')) continue;
      const content = fs.readFileSync(path.join(dirPath, name), 'utf8');
      expect(content, `${rel}/${name} must have zero empty catch blocks`).not.toMatch(
        /\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}/,
      );
    }
  }

  // 0.0254 conversion literal is consolidated in src/task/constants_envelope.js only.
  const taskDir = path.join(SRC_DIR, 'task');
  for (const name of fs.readdirSync(taskDir)) {
    if (!name.endsWith('.js')) continue;
    const content = fs.readFileSync(path.join(taskDir, name), 'utf8');
    if (name === 'constants_envelope.js') {
      expect(content).toContain('const MIL_TO_MM = 0.0254;');
      expect(content).toContain('const MM_TO_MIL = 1 / MIL_TO_MM;');
    } else {
      expect(content, `src/task/${name} must use MM_TO_MIL / MIL_TO_MM`).not.toContain('0.0254');
    }
  }

  // build_iframe.py no longer slices // BEGIN shared panel* comment markers out of src/index.js.
  const buildIframePy = fs.readFileSync(path.join(EXT_DIR, 'build_iframe.py'), 'utf8');
  expect(buildIframePy).not.toContain('entry.partition(f"// BEGIN shared');
  expect(buildIframePy).toContain('def assemble_task_module(');
  expect(buildIframePy).toContain('def write_task_module(');
  expect(buildIframePy).toContain('def check_task_module(');
});
