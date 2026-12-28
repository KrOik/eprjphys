// TypeScript checks the source files. Check lexical scope again after the
// template joins them, so a missing module export is caught before packaging.
import { readFileSync } from 'node:fs';
import { parse } from 'parse5';
import { Linter } from 'eslint';

const html = readFileSync(new URL('../iframe/index.html', import.meta.url), 'utf8');
const doc = parse(html);
const linter = new Linter();
const platform = [
  'AbortController', 'Blob', 'DOMParser', 'Element', 'Event', 'File', 'FileReader',
  'HTMLButtonElement', 'HTMLElement', 'HTMLInputElement', 'HTMLSelectElement',
  'HTMLTableRowElement', 'HTMLTextAreaElement', 'Image', 'IntersectionObserver',
  'KeyboardEvent', 'MutationObserver', 'Node', 'Option', 'Path2D', 'ResizeObserver',
  'TextDecoder', 'TextEncoder', 'URL', 'URLSearchParams', 'Worker', 'atob', 'btoa',
  'cancelAnimationFrame', 'clearInterval', 'clearTimeout', 'console', 'crypto',
  'document', 'fetch', 'getComputedStyle', 'innerHeight', 'innerWidth',
  'localStorage', 'matchMedia', 'navigator', 'performance', 'queueMicrotask', 'requestAnimationFrame',
  'requestIdleCallback', 'sessionStorage', 'setInterval', 'setTimeout', 'structuredClone',
  'window', 'eda', 'EDSStore', 'Integrity', 'Buffer', 'process', 'require', 'module',
];
let scripts = 0;
/** @param {import('parse5').DefaultTreeAdapterTypes.Node} node */
function visit(node) {
  if ('tagName' in node && node.tagName === 'script') {
    const body = node.childNodes.map(child => 'value' in child ? child.value : '').join('');
    if (!body.trim()) throw Error('Missing inline script');
    scripts++;
    const issues = linter.verify(body, {
      languageOptions: {
        sourceType: 'script',
        globals: Object.fromEntries(platform.map(key => [key, 'readonly'])),
      },
      rules: { 'no-undef': ['error', { typeof: true }], 'no-const-assign': 'error' },
    });
    for (const issue of issues) console.error('iframe script %d line %d: %s', scripts, issue.line, issue.message);
    if (issues.length) process.exitCode = 1;
  }
  if ('childNodes' in node) node.childNodes.forEach(visit);
}
visit(doc);
if (!scripts) throw Error('Panel contains no inline scripts');
