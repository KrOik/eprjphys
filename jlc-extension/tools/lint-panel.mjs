// TypeScript checks the source files. Check lexical scope again after the
// template joins them, so a missing module export is caught before packaging.
// Also enforce AppStore mutation boundaries and prevent ad-hoc window.* leaks.
import { readdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { parse } from 'parse5';
import { Linter } from 'eslint';
import ts from 'typescript';

const html = readFileSync(new URL('../iframe/index.html', import.meta.url), 'utf8');
const doc = parse(html);
const linter = new Linter();
const platform = [
  'AbortController', 'Blob', 'CSS', 'DOMParser', 'Element', 'Event', 'File', 'FileReader',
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

// Static guardrails over iframe/src/js/*.js:
// 1) Block direct `state.*` mutations in AppStore-migrated files and ratchet legacy files.
// 2) Block ad-hoc `window.<prop> = ...` leaks outside the explicit host-IPC allowlist.
const MIGRATED_STATE_MUTATION_FILES = new Set([
  'bridge_client.js',
  'vcs_client.js',
  'physics_board.js',
  'physics_patching.js',
  'physics_analysis.js',
  'ws_review.js',
  'ws_signoff.js',
]);

// Store module owns canonical state mutations.
const STATE_OWNER_FILES = new Set(['store.js']);

// Ratchet budget for not-yet-migrated legacy scripts (must only decrease, never grow).
/** @type {Record<string, number>} */
const LEGACY_STATE_WRITE_BUDGET = {
  'boot.js': 24,
  'config_hot_reload.js': 1,
  'core_theme.js': 2,
  'engine_controller.js': 29,
  'inspectable_items.js': 1,
  'integrity_panel.js': 2,
  'pcb_viewport.js': 3,
  'performance_guard.js': 4,
  'physics_eda.js': 4,
  'physics_heatmap.js': 6,
  'physics_impedance.js': 7,
  'physics_inspector.js': 8,
  'physics_intent.js': 45,
  'physics_readiness.js': 32,
  'physics_standard.js': 11,
  'physics_tabs.js': 19,
  'physics_thermal.js': 5,
  'physics_warnings.js': 3,
  'physics_widen.js': 24,
  'rules_config.js': 3,
  'shell_chrome.js': 13,
  'silkscreen_workbench.js': 2,
  'vault_security.js': 2,
  'workbench_bridge.js': 4,
  'ws_physics.js': 9,
  'ws_versions.js': 13,
};

/** @type {Record<string, Set<string>>} */
const ALLOWED_WINDOW_ASSIGNMENTS = {
  'boot.js': new Set(['__EPRJPHYS_EDS__', 'EprjPhysShell']),
  'shell_chrome.js': new Set(['EprjPhysShell']),
};

/** @param {ts.SyntaxKind} kind */
function isAssignmentOperator(kind) {
  return kind >= ts.SyntaxKind.FirstAssignment && kind <= ts.SyntaxKind.LastAssignment;
}

/** @param {ts.Expression} expr */
function unwrapRootExpression(expr) {
  let cur = expr;
  while (ts.isParenthesizedExpression(cur)) cur = cur.expression;
  while (ts.isPropertyAccessExpression(cur) || ts.isElementAccessExpression(cur)) cur = cur.expression;
  return cur;
}

const jsDir = fileURLToPath(new URL('../iframe/src/js', import.meta.url));
const jsFiles = readdirSync(jsDir).filter(name => name.endsWith('.js')).sort();

for (const file of jsFiles) {
  const src = readFileSync(path.join(jsDir, file), 'utf8');
  const sf = ts.createSourceFile(file, src, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
  /** @type {Array<{ line: number, text: string }>} */
  const stateWrites = [];

  /** @param {ts.Node} node */
  function scan(node) {
    if (ts.isBinaryExpression(node) && isAssignmentOperator(node.operatorToken.kind)) {
      const lhs = node.left;
      if (ts.isPropertyAccessExpression(lhs) && ts.isIdentifier(lhs.expression) && lhs.expression.text === 'window') {
        const prop = lhs.name.text;
        const allowed = ALLOWED_WINDOW_ASSIGNMENTS[file];
        if (!allowed || !allowed.has(prop)) {
          const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;
          console.error('window leak in %s:%d: disallowed assignment to window.%s (export from index.tpl.html factory instead)', file, line, prop);
          process.exitCode = 1;
        }
      }
      if ((ts.isPropertyAccessExpression(lhs) || ts.isElementAccessExpression(lhs))) {
        const root = unwrapRootExpression(lhs);
        if (ts.isIdentifier(root) && root.text === 'state') {
          const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;
          stateWrites.push({ line, text: lhs.getText(sf) });
        }
      }
    } else if (
      (ts.isPrefixUnaryExpression(node) || ts.isPostfixUnaryExpression(node))
      && (node.operator === ts.SyntaxKind.PlusPlusToken || node.operator === ts.SyntaxKind.MinusMinusToken)
    ) {
      const op = node.operand;
      if (ts.isPropertyAccessExpression(op) || ts.isElementAccessExpression(op)) {
        const root = unwrapRootExpression(op);
        if (ts.isIdentifier(root) && root.text === 'state') {
          const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;
          stateWrites.push({ line, text: op.getText(sf) });
        }
      }
    } else if (ts.isDeleteExpression(node)) {
      const op = node.expression;
      if (ts.isPropertyAccessExpression(op) || ts.isElementAccessExpression(op)) {
        const root = unwrapRootExpression(op);
        if (ts.isIdentifier(root) && root.text === 'state') {
          const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;
          stateWrites.push({ line, text: 'delete ' + op.getText(sf) });
        }
      }
    } else if (
      ts.isCallExpression(node)
      && ts.isPropertyAccessExpression(node.expression)
      && ts.isIdentifier(node.expression.expression)
      && node.expression.expression.text === 'Object'
      && node.expression.name.text === 'assign'
      && node.arguments.length >= 1
    ) {
      const root = unwrapRootExpression(node.arguments[0]);
      if (ts.isIdentifier(root) && root.text === 'state') {
        const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;
        stateWrites.push({ line, text: 'Object.assign(' + node.arguments[0].getText(sf) + ', ...)' });
      }
    }
    ts.forEachChild(node, scan);
  }
  scan(sf);

  if (STATE_OWNER_FILES.has(file)) continue;

  if (MIGRATED_STATE_MUTATION_FILES.has(file)) {
    for (const write of stateWrites) {
      console.error('direct state mutation in migrated file %s:%d: %s (use AppStore.patch* instead)', file, write.line, write.text);
      process.exitCode = 1;
    }
  } else {
    const budget = LEGACY_STATE_WRITE_BUDGET[file] ?? 0;
    if (stateWrites.length > budget) {
      console.error(
        'direct state mutation ratchet exceeded in %s: found %d writes (budget %d); use AppStore.patch* instead',
        file,
        stateWrites.length,
        budget,
      );
      for (const write of stateWrites.slice(0, 5)) {
        console.error('  %s:%d -> %s', file, write.line, write.text);
      }
      process.exitCode = 1;
    }
  }
}
