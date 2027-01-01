import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import ts from 'typescript';

const readonly = names => Object.fromEntries(names.map(name => [name, 'readonly']));

const scopedRules = {
  'no-undef': 'error',
  'no-const-assign': 'error',
  'no-redeclare': 'error',
};

const nodeGlobals = [
  'AbortController', 'AbortSignal', 'Blob', 'Buffer', 'TextDecoder', 'TextEncoder',
  'URL', 'URLSearchParams', 'atob', 'btoa', 'clearImmediate', 'clearInterval',
  'clearTimeout', 'console', 'crypto', 'fetch', 'process', 'setImmediate',
  'setInterval', 'setTimeout', 'structuredClone',
];

const domTestGlobals = [
  'DOMParser', 'Element', 'Event', 'FocusEvent', 'HTMLAnchorElement',
  'HTMLCanvasElement', 'HTMLElement', 'HTMLInputElement', 'KeyboardEvent',
  'MouseEvent', 'MutationObserver', 'Node', 'document', 'localStorage',
  'performance', 'sessionStorage', 'window',
];

const iframePlatformGlobals = [
  'AbortController', 'AbortSignal', 'Blob', 'Buffer', 'CSS', 'DOMParser', 'Element', 'Event',
  'File', 'FileReader', 'FocusEvent', 'HTMLAnchorElement', 'HTMLButtonElement',
  'HTMLCanvasElement', 'HTMLElement', 'HTMLInputElement', 'HTMLSelectElement',
  'HTMLTableRowElement', 'HTMLTextAreaElement', 'Image', 'ImageData', 'IntersectionObserver',
  'KeyboardEvent', 'MouseEvent', 'MutationObserver', 'Node', 'Option', 'Path2D',
  'ResizeObserver', 'TextDecoder', 'TextEncoder', 'URL', 'URLSearchParams', 'Worker',
  'XMLSerializer', 'atob', 'btoa', 'cancelAnimationFrame', 'clearInterval', 'clearTimeout',
  'console', 'crypto', 'document', 'fetch', 'getComputedStyle', 'innerHeight', 'innerWidth',
  'localStorage', 'matchMedia', 'module', 'navigator', 'performance', 'process',
  'queueMicrotask', 'requestAnimationFrame', 'requestIdleCallback', 'require',
  'sessionStorage', 'setInterval', 'setTimeout', 'structuredClone', 'window',
  'eda', 'EDSStore', 'Integrity',
  // Build-time injected constants and host-shared helpers from index.tpl.html
  'BUILT_IN_METRIC_CATALOG', 'EDS_PROVENANCE_COPY', 'BUILT_IN_DEMO_SNAPSHOT',
  'IS_STORE_BUILD', 'eprjphysTaskModule', 'eprjphysHotUpdate', 'StitchCanvas',
  'PANEL_COLLAPSE_MIN_PX', 'isElementVisuallyCollapsed', 'returnPanelFocus',
  'localPanelFrame', 'sanitizePanelStorage', 'scheduleAttachHeaderPointerTracker',
  'handlePanelCloseCleanup',
];

const manifestDir = fileURLToPath(new URL('./iframe/src', import.meta.url));
const manifest = JSON.parse(readFileSync(path.join(manifestDir, 'module_manifest.json'), 'utf8'));

/** Collect binding names from Identifier, ObjectBindingPattern, or ArrayBindingPattern. */
function collectBindingNames(binding, out) {
  if (ts.isIdentifier(binding)) {
    out.push(binding.text);
  } else if (ts.isObjectBindingPattern(binding) || ts.isArrayBindingPattern(binding)) {
    for (const el of binding.elements) {
      if (ts.isBindingElement(el)) collectBindingNames(el.name, out);
    }
  }
}

/** Collect top-level declared identifiers in a classic JS partial. */
function collectTopLevelDecls(fileName) {
  const src = readFileSync(path.join(manifestDir, 'js', fileName + '.js'), 'utf8');
  const sf = ts.createSourceFile(fileName + '.js', src, ts.ScriptTarget.Latest, false, ts.ScriptKind.JS);
  const names = [];
  for (const stmt of sf.statements) {
    if ((ts.isFunctionDeclaration(stmt) || ts.isClassDeclaration(stmt)) && stmt.name) {
      names.push(stmt.name.text);
    } else if (ts.isVariableStatement(stmt)) {
      for (const decl of stmt.declarationList.declarations) {
        collectBindingNames(decl.name, names);
      }
    }
  }
  return names;
}

// All symbols exported to the shared outer lexical block in index.tpl.html
// (prelude + standalone top-level declarations + all manifest module exports).
const sharedPanelGlobals = new Set(iframePlatformGlobals);
for (const pre of manifest.prelude || []) {
  for (const sym of collectTopLevelDecls(pre.file)) sharedPanelGlobals.add(sym);
}
for (const st of manifest.standalone || []) {
  for (const sym of collectTopLevelDecls(st.file)) sharedPanelGlobals.add(sym);
}
for (const mod of manifest.modules || []) {
  for (const sym of mod.exports || []) sharedPanelGlobals.add(sym);
}

// Build per-file ESLint configs for every iframe script:
// shared panel exports (excluding own top-level decls to avoid false no-redeclare)
// + intra-group sibling top-level declarations (matching create*Module() lexical scope).
const iframeScriptConfigs = [];

for (const pre of manifest.prelude || []) {
  const ownDecls = new Set(collectTopLevelDecls(pre.file));
  const globals = [...sharedPanelGlobals].filter(name => !ownDecls.has(name));
  iframeScriptConfigs.push({
    files: [`iframe/src/js/${pre.file}.js`],
    languageOptions: { globals: readonly(globals) },
    rules: scopedRules,
  });
}

for (const st of manifest.standalone || []) {
  const ownDecls = new Set(collectTopLevelDecls(st.file));
  const globals = [...sharedPanelGlobals].filter(name => !ownDecls.has(name));
  iframeScriptConfigs.push({
    files: [`iframe/src/js/${st.file}.js`],
    languageOptions: { globals: readonly(globals) },
    rules: scopedRules,
  });
}

for (const mod of manifest.modules || []) {
  const groupDecls = new Map();
  for (const f of mod.files) {
    groupDecls.set(f, collectTopLevelDecls(f));
  }
  for (const f of mod.files) {
    const ownDecls = new Set(groupDecls.get(f) || []);
    const fileGlobals = new Set();
    for (const sym of sharedPanelGlobals) {
      if (!ownDecls.has(sym)) fileGlobals.add(sym);
    }
    for (const sibling of mod.files) {
      if (sibling === f) continue;
      for (const decl of groupDecls.get(sibling) || []) {
        if (!ownDecls.has(decl)) fileGlobals.add(decl);
      }
    }
    iframeScriptConfigs.push({
      files: [`iframe/src/js/${f}.js`],
      languageOptions: { globals: readonly([...fileGlobals]) },
      rules: scopedRules,
    });
  }
}

export default [
  { ignores: ['node_modules/**', 'coverage/**'] },
  {
    files: ['**/*.js', '**/*.mjs'],
    rules: {
      'no-dupe-args': 'error',
      'no-dupe-class-members': 'error',
      'no-dupe-keys': 'error',
      'no-duplicate-case': 'error',
      'no-func-assign': 'error',
      'no-invalid-regexp': 'error',
      'no-setter-return': 'error',
      'no-unsafe-finally': 'error',
      'no-unreachable': 'error',
      'valid-typeof': 'error',
    },
  },
  { files: ['**/*.js'], languageOptions: { sourceType: 'script' } },
  ...iframeScriptConfigs,
  {
    files: ['dist/index.js'],
    languageOptions: {
      globals: readonly([
        'AbortController', 'Blob', 'BoardLoadWorker', 'BridgeProtocol', 'File', 'FileReader',
        'KeyboardEvent', 'TextDecoder', 'TextEncoder', 'URL', 'Worker', 'atob', 'btoa',
        'clearInterval', 'clearTimeout', 'console', 'crypto', 'eda', 'fetch',
        'setInterval', 'setTimeout', 'window',
      ]),
    },
    rules: scopedRules,
  },
  {
    files: ['src/**/*.js'],
    languageOptions: {
      globals: readonly([
        'AbortController', 'Blob', 'BridgeProtocol', 'Buffer', 'File', 'FileReader',
        'KeyboardEvent', 'TextDecoder', 'TextEncoder', 'URL', 'atob', 'btoa',
        'clearInterval', 'clearTimeout', 'console', 'crypto', 'eda', 'fetch',
        'module', 'setInterval', 'setTimeout', 'window',
      ]),
    },
  },
  {
    files: ['task_module.js', 'hot_update.js'],
    languageOptions: {
      globals: readonly([
        'AbortController', 'Blob', 'BridgeProtocol', 'Buffer', 'TextDecoder', 'TextEncoder',
        'atob', 'btoa', 'clearInterval', 'clearTimeout', 'console', 'crypto',
        'eda', 'fetch', 'module', 'setInterval', 'setTimeout',
      ]),
    },
    rules: scopedRules,
  },
  {
    files: ['precheck_task_module.mjs', 'tools/**/*.mjs', 'vitest.config.mjs'],
    languageOptions: {
      globals: readonly(nodeGlobals),
    },
    rules: scopedRules,
  },
  {
    files: ['tests/**/*.mjs'],
    languageOptions: {
      globals: readonly([...nodeGlobals, ...domTestGlobals]),
    },
    rules: scopedRules,
  },
];
