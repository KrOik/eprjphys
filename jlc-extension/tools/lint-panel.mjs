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
const ids = new Set();
const toolViews = new Set();
const styleChunks = [];
const scriptChunks = [];
const textChunks = [];

/** @param {import('parse5').DefaultTreeAdapterTypes.Node} node */
function visit(node) {
  if ('attrs' in node && Array.isArray(node.attrs)) {
    for (const attr of node.attrs) {
      if (attr.name === 'id' && attr.value) ids.add(attr.value);
      if (attr.name === 'data-tool-view' && attr.value) toolViews.add(attr.value);
    }
  }
  if ('nodeName' in node && node.nodeName === '#text' && 'value' in node) {
    textChunks.push(node.value);
  }
  if ('tagName' in node && node.tagName === 'style') {
    styleChunks.push(node.childNodes.map(child => 'value' in child ? child.value : '').join(''));
  }
  if ('tagName' in node && node.tagName === 'script') {
    const body = node.childNodes.map(child => 'value' in child ? child.value : '').join('');
    if (!body.trim()) throw Error('Missing inline script');
    scripts++;
    scriptChunks.push(body);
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

const requiredToolViews = ['topology', 'silkscreen', 'gnd_return', 'filter'];
for (const view of requiredToolViews) {
  if (!toolViews.has(view)) {
    console.error('DOM contract: missing [data-tool-view="%s"] launcher item', view);
    process.exitCode = 1;
  }
}

const requiredIds = [
  'topologyWorkbenchPanel', 'topoGraphCanvas', 'topoCategory', 'btnTopoDirectory',
  'topoTools', 'topoMap', 'btnTopoBox', 'btnTopoFocus', 'btnTopoInspector',
  'topoDisplayMenu', 'topoLayoutMenu', 'topoExportMenu', 'topoLayers',
  'topoBlocks', 'topoTypes', 'btnTopoStyles',
  'silkscreenWorkbenchPanel', 'silkBoardCanvas', 'silkDropzone',
];
for (const id of requiredIds) {
  if (!ids.has(id)) {
    console.error('DOM contract: missing required element #%s', id);
    process.exitCode = 1;
  }
}

if (ids.has('rotateVaultKey')) {
  console.error('DOM contract: forbidden legacy element #rotateVaultKey present');
  process.exitCode = 1;
}

const allText = textChunks.join('\n');
const forbiddenCopy = [
  '嘉立创官方', '嘉立创推荐', '工艺与法规通过', '已验证官方参考域名',
  '反白徽章', '重置本地缓存密钥',
];
for (const phrase of forbiddenCopy) {
  if (allText.includes(phrase)) {
    console.error('DOM contract: forbidden legacy copy present: %s', phrase);
    process.exitCode = 1;
  }
}

const allCss = styleChunks.join('\n');
for (const cssRule of ['color-scheme: dark', 'color-scheme: light', 'select option', 'select optgroup']) {
  if (!allCss.includes(cssRule)) {
    console.error('CSS contract: missing shell theme/select rule "%s"', cssRule);
    process.exitCode = 1;
  }
}

const allScript = scriptChunks.join('\n');
for (const symbol of ['TopologyWorkbench', 'topologyHarnesses', 'SilkscreenCatalog', 'SilkscreenRenderer', 'SilkscreenWorkbench', 'attachSplitter']) {
  if (!allScript.includes(symbol)) {
    console.error('Script contract: missing required workbench symbol "%s"', symbol);
    process.exitCode = 1;
  }
}
