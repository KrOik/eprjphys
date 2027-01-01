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
  {
    files: ['dist/index.js'],
    languageOptions: {
      globals: readonly([
        'AbortController', 'Blob', 'BoardLoadWorker', 'BridgeProtocol', 'File', 'FileReader',
        'KeyboardEvent', 'TextDecoder', 'TextEncoder', 'URL', 'atob', 'btoa',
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
