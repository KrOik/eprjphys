// TypeScript checks the source files. Check lexical scope again after the
// template joins them, so a missing module export is caught before packaging.
// Also enforce AppStore mutation boundaries and prevent ad-hoc window.* leaks.
import { readdirSync, readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { parse } from 'parse5';
import { Linter } from 'eslint';
import ts from 'typescript';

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

// Static guardrails over iframe/src/js/*.js:
// 1) Block direct `state.*` mutations in AppStore-migrated files and ratchet legacy files.
// 2) Block ad-hoc `window.<prop> = ...` leaks outside the explicit host-IPC allowlist.
// 3) Block duplicated local `createFallbackStore` / `_createFallbackStore` factories outside `store.js`.
// 4) Ratchet internal `typeof <guaranteedSymbol>` guards for symbols guaranteed by `index.tpl.html`.
export const MIGRATED_STATE_MUTATION_FILES = new Set([
  'bridge_client.js',
  'vcs_client.js',
  'physics_board.js',
  'physics_patching.js',
  'physics_analysis.js',
  'ws_review.js',
  'ws_review_spatial.js',
  'ws_review_data.js',
  'ws_review_bom.js',
  'ws_review_canvas_draw.js',
  'ws_review_canvas_frame.js',
  'ws_review_selection.js',
  'ws_review_schematic.js',
  'ws_review_drawers.js',
  'ws_review_inspector.js',
  'ws_review_events.js',
  'ws_review_canvas_input.js',
  'ws_signoff.js',
  'physics_intent.js',
  'physics_readiness.js',
  'engine_controller.js',
  'physics_widen.js',
  'boot.js',
  'physics_tabs.js',
  'shell_chrome.js',
  'ws_versions.js',
  'physics_standard.js',
  'ws_physics.js',
  'physics_inspector.js',
  'physics_impedance.js',
  'physics_heatmap.js',
  'physics_thermal.js',
  'config_hot_reload.js',
  'core_theme.js',
  'inspectable_items.js',
  'integrity_panel.js',
  'pcb_viewport.js',
  'performance_guard.js',
  'physics_eda.js',
  'physics_warnings.js',
  'rules_config.js',
  'silkscreen_workbench.js',
  'vault_security.js',
  'workbench_bridge.js',
]);

// Store module owns canonical state mutations and fallback store factory.
export const STATE_OWNER_FILES = new Set(['store.js']);

// Ratchet budget for not-yet-migrated legacy scripts (empty: all legacy scripts migrated).
/** @type {Record<string, number>} */
export const LEGACY_STATE_WRITE_BUDGET = {};

// Ratchet budget for internal `typeof <sym>` guards targeting symbols guaranteed by
// `index.tpl.html` lexical module assembly (must only decrease, never grow).
// External/host globals (`window`, `document`, `eda`, `requestAnimationFrame`, etc.)
// are intentionally excluded and remain allowed.
/** @type {Record<string, number>} */
export const INTERNAL_TYPEOF_GUARD_BUDGET = {
  'about_export_3d.js': 3,
  'about_modal.js': 3,
  'about_panel_drawing.js': 11,
  'about_scale_preview.js': 11,
  'about_workbench.js': 12,
  'boot.js': 61,
  'bridge_client.js': 68,
  'bridge_schematic_cache.js': 4,
  'build_trust.js': 6,
  'canvas_scale_popover.js': 3,
  'canvas_search_popover.js': 3,
  'components.js': 18,
  'config_hot_reload.js': 10,
  'core_state.js': 2,
  'core_theme.js': 1,
  'core_utils.js': 1,
  'engine_controller.js': 80,
  'external_links.js': 4,
  'filter_esd_calc.js': 1,
  'filter_workbench.js': 18,
  'gnd_charts.js': 1,
  'gnd_workbench.js': 28,
  'gnd_workbench_curves.js': 15,
  'gnd_workbench_ports.js': 10,
  'inspectable_items.js': 35,
  'integrity.js': 6,
  'integrity_panel.js': 5,
  'intent_presets.js': 2,
  'manifest_rules_editor.js': 7,
  'manifest_rules_intent.js': 14,
  'manifest_rules_views.js': 6,
  'menu_button.js': 1,
  'ota_catalog_client.js': 11,
  'pcb_canvas_engine.js': 11,
  'pcb_canvas_field_worker.js': 1,
  'pcb_canvas_render.js': 1,
  'pcb_canvas_render_board.js': 1,
  'pcb_canvas_render_components.js': 1,
  'pcb_canvas_render_copper.js': 1,
  'pcb_canvas_render_field.js': 1,
  'pcb_canvas_render_overlays.js': 1,
  'pcb_canvas_spatial.js': 2,
  'pcb_viewport.js': 2,
  'performance_guard.js': 4,
  'physics_analysis.js': 27,
  'physics_board.js': 52,
  'physics_comparison.js': 3,
  'physics_eda.js': 11,
  'physics_export.js': 12,
  'physics_heatmap.js': 71,
  'physics_heatmap_overlays.js': 7,
  'physics_impedance.js': 33,
  'physics_inspector.js': 41,
  'physics_intent.js': 24,
  'physics_patching.js': 24,
  'physics_pinout.js': 1,
  'physics_readiness.js': 77,
  'physics_standard.js': 25,
  'physics_tabs.js': 55,
  'physics_thermal.js': 25,
  'physics_widen.js': 21,
  'progressive_runner.js': 7,
  'router.js': 5,
  'rules_config.js': 42,
  'shell_chrome.js': 69,
  'shortcuts.js': 1,
  'silkscreen_workbench.js': 20,
  'store.js': 3,
  'table_controller.js': 2,
  'task_runtime.js': 3,
  'telemetry_watermark.js': 33,
  'thermal_canvas.js': 12,
  'thermal_section.js': 6,
  'thermal_viewer_3d.js': 2,
  'topology_blocks.js': 1,
  'topology_graph.js': 1,
  'topology_workbench.js': 16,
  'vault_security.js': 2,
  'vcs_client.js': 24,
  'waiver_popover.js': 6,
  'workbench_bridge.js': 6,
  'workspace_standard.js': 3,
  'ws_analytics.js': 11,
  'ws_physics.js': 77,
  'ws_review.js': 12,
  'ws_review_canvas_input.js': 7,
  'ws_review_drawers.js': 4,
  'ws_review_events.js': 8,
  'ws_review_inspector.js': 1,
  'ws_review_schematic.js': 1,
  'ws_review_spatial.js': 1,
  'ws_signoff.js': 64,
  'ws_signoff_3d.js': 15,
  'ws_signoff_dfm.js': 11,
  'ws_signoff_s6.js': 11,
  'ws_versions.js': 21,
};

/** @type {Record<string, Set<string>>} */
const ALLOWED_WINDOW_ASSIGNMENTS = {
  'boot.js': new Set(['__EPRJPHYS_EDS__', 'EprjPhysShell']),
  'shell_chrome.js': new Set(['EprjPhysShell']),
};

const PLATFORM_GLOBAL_SET = new Set(platform);
const FALLBACK_STORE_FACTORY_NAMES = new Set(['createFallbackStore', '_createFallbackStore']);

/**
 * Extract all symbol names guaranteed to be bound in lexical scope by `index.tpl.html`
 * via `const { ... } = create*Module(...)`.
 * @param {string} templateSource
 * @returns {Set<string>}
 */
export function extractGuaranteedInternalSymbols(templateSource) {
  const symbols = new Set();
  const text = String(templateSource || '');
  for (const match of text.matchAll(/const\s*\{([\s\S]*?)\}\s*=\s*create\w+Module\s*\(/g)) {
    for (const raw of match[1].split(',')) {
      const cleaned = raw.replace(/\/\/[^\n]*/g, '').replace(/\/\*[\s\S]*?\*\//g, '').trim();
      if (!cleaned) continue;
      const parts = cleaned.split(':');
      const ident = (parts.length > 1 ? parts[1] : parts[0]).trim();
      if (/^[A-Za-z_$][A-Za-z0-9_$]*$/.test(ident) && !PLATFORM_GLOBAL_SET.has(ident)) {
        symbols.add(ident);
      }
    }
  }
  const closeIds = [...text.matchAll(/^@@module-close ([a-z0-9_-]+)$/gm)].map(m => m[1]);
  if (closeIds.length > 0) {
    const manifestCandidates = [];
    if (typeof import.meta.url === 'string' && import.meta.url.startsWith('file:')) {
      manifestCandidates.push(
        path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../iframe/src/module_manifest.json'),
      );
    }
    manifestCandidates.push(
      path.resolve('iframe/src/module_manifest.json'),
      path.resolve('jlc-extension/iframe/src/module_manifest.json'),
    );
    let manifest = null;
    for (const candidate of manifestCandidates) {
      try {
        manifest = JSON.parse(readFileSync(candidate, 'utf8'));
        break;
      } catch (_e) { /* try next candidate */ }
    }
    if (!manifest) {
      throw Error('Unable to locate module_manifest.json for @@module-close expansion');
    }
    const byId = new Map((manifest.modules || []).map(mod => [mod.id, mod]));
    for (const id of closeIds) {
      const mod = byId.get(id);
      if (!mod) continue;
      for (const ident of mod.exports || []) {
        if (/^[A-Za-z_$][A-Za-z0-9_$]*$/.test(ident) && !PLATFORM_GLOBAL_SET.has(ident)) {
          symbols.add(ident);
        }
      }
    }
  }
  return symbols;
}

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

/**
 * Scan a JS source string for state writes, window leaks, duplicated fallback store
 * factories, and internal `typeof` guards targeting guaranteed symbols.
 * @param {string} file
 * @param {string} src
 * @param {Set<string>} guaranteedSymbols
 */
export function scanSourceGuardrails(file, src, guaranteedSymbols) {
  const sf = ts.createSourceFile(file, src, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
  /** @type {Array<{ line: number, text: string }>} */
  const stateWrites = [];
  /** @type {Array<{ line: number, prop: string }>} */
  const windowLeaks = [];
  /** @type {Array<{ line: number, name: string }>} */
  const fallbackStoreFactories = [];
  /** @type {Array<{ line: number, text: string, symbol: string }>} */
  const internalTypeofGuards = [];

  /** @param {ts.Node} node */
  function scan(node) {
    if (ts.isFunctionDeclaration(node) && node.name && FALLBACK_STORE_FACTORY_NAMES.has(node.name.text)) {
      const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;
      fallbackStoreFactories.push({ line, name: node.name.text });
    } else if (
      ts.isVariableDeclaration(node)
      && ts.isIdentifier(node.name)
      && FALLBACK_STORE_FACTORY_NAMES.has(node.name.text)
    ) {
      const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;
      fallbackStoreFactories.push({ line, name: node.name.text });
    } else if (
      ts.isTypeOfExpression(node)
      && ts.isIdentifier(node.expression)
      && guaranteedSymbols.has(node.expression.text)
    ) {
      const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;
      internalTypeofGuards.push({ line, text: node.getText(sf), symbol: node.expression.text });
    } else if (ts.isBinaryExpression(node) && isAssignmentOperator(node.operatorToken.kind)) {
      const lhs = node.left;
      if (ts.isPropertyAccessExpression(lhs) && ts.isIdentifier(lhs.expression) && lhs.expression.text === 'window') {
        const prop = lhs.name.text;
        const allowed = ALLOWED_WINDOW_ASSIGNMENTS[file];
        if (!allowed || !allowed.has(prop)) {
          const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1;
          windowLeaks.push({ line, prop });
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
  return { stateWrites, windowLeaks, fallbackStoreFactories, internalTypeofGuards };
}

function runCli() {
  const html = readFileSync(new URL('../iframe/index.html', import.meta.url), 'utf8');
  const doc = parse(html);
  const linter = new Linter();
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

  const tplSrc = readFileSync(new URL('../iframe/src/index.tpl.html', import.meta.url), 'utf8');
  const guaranteedSymbols = extractGuaranteedInternalSymbols(tplSrc);
  const jsDir = fileURLToPath(new URL('../iframe/src/js', import.meta.url));
  const jsFiles = readdirSync(jsDir).filter(name => name.endsWith('.js')).sort();

  for (const file of jsFiles) {
    const src = readFileSync(path.join(jsDir, file), 'utf8');
    const {
      stateWrites,
      windowLeaks,
      fallbackStoreFactories,
      internalTypeofGuards,
    } = scanSourceGuardrails(file, src, guaranteedSymbols);

    for (const leak of windowLeaks) {
      console.error('window leak in %s:%d: disallowed assignment to window.%s (export from index.tpl.html factory instead)', file, leak.line, leak.prop);
      process.exitCode = 1;
    }

    if (!STATE_OWNER_FILES.has(file)) {
      for (const factory of fallbackStoreFactories) {
        console.error('duplicated fallback store factory in %s:%d: %s (use AppStore.createFallbackStore / AppStore.createDepsResolver from store.js instead)', file, factory.line, factory.name);
        process.exitCode = 1;
      }
    }

    const typeofBudget = INTERNAL_TYPEOF_GUARD_BUDGET[file] ?? 0;
    if (internalTypeofGuards.length > typeofBudget) {
      console.error(
        'internal typeof guard ratchet exceeded in %s: found %d guards (budget %d); guaranteed index.tpl.html exports do not need typeof checks',
        file,
        internalTypeofGuards.length,
        typeofBudget,
      );
      for (const guard of internalTypeofGuards.slice(0, 5)) {
        console.error('  %s:%d -> %s', file, guard.line, guard.text);
      }
      process.exitCode = 1;
    }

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
  // 3) Validate module_manifest.json against index.tpl.html and reject unused cross-module exports.
  const srcDir = fileURLToPath(new URL('../iframe/src', import.meta.url));
  const manifestPath = path.join(srcDir, 'module_manifest.json');
  const tplPath = path.join(srcDir, 'index.tpl.html');
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
  const tplText = readFileSync(tplPath, 'utf8');

  const tplOrder = [...tplText.matchAll(/^@@include js\/(\w+)\.js$/gm)].map(m => m[1]);
  const manifestOrder = Array.isArray(manifest.scriptOrder) ? manifest.scriptOrder : [];
  if (tplOrder.join(',') !== manifestOrder.join(',')) {
    console.error('module_manifest.json scriptOrder is out of sync with index.tpl.html');
    process.exitCode = 1;
  }

  const CONTRACT_PUBLIC_EXPORTS = new Set([
    'BridgeClient', 'VcsClient', 'PhysicsBoard', 'PhysicsAnalysis',
    'PhysicsPatching', 'WsReview', 'WsSignoff',
    'GndField', 'AboutScalePreview',
    'createFallbackStore', 'createModuleDepsResolver',
  ]);

  /** @type {Map<string, string>} */
  const jsSources = new Map();
  for (const file of jsFiles) {
    jsSources.set(file, readFileSync(path.join(jsDir, file), 'utf8'));
  }

  for (const mod of manifest.modules || []) {
    const ownFiles = new Set((mod.files || []).map((/** @type {string} */ f) => f + '.js'));
    for (const sym of mod.exports || []) {
      if (sym === '$' || CONTRACT_PUBLIC_EXPORTS.has(sym)) continue;
      const escaped = sym.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      const symRe = new RegExp(`\\b${escaped}\\b`);
      let usedExternally = tplText.includes('IS_STORE_BUILD = ' + sym);
      if (!usedExternally) {
        for (const [file, src] of jsSources.entries()) {
          if (!ownFiles.has(file) && symRe.test(src)) {
            usedExternally = true;
            break;
          }
        }
      }
      if (!usedExternally) {
        console.error(
          'unused manifest export in module_manifest.json: %s.%s (prune dead cross-module export)',
          mod.id,
          sym,
        );
        process.exitCode = 1;
      }
    }
  }

  // 4) File-size ratchet: block new files over 800 lines and prevent refactored files from growing back.
  const MAX_NEW_FILE_LINES = 800;
  /** @type {Record<string, number>} */
  const LEGACY_FILE_LINE_BUDGET = {
    'about_panel_drawing.js': 1108,
    'about_panel_drawing_cutouts.js': 1622,
    'about_panel_drawing_export.js': 1334,
    'about_scale_preview.js': 1451,
    'about_scale_preview_scene.js': 977,
    'about_scale_preview_view.js': 1108,
    'boot.js': 859,
    'bridge_client.js': 3017,
    'bridge_protocol.js': 1154,
    'canvas_scale_popover.js': 834,
    'components.js': 2139,
    'engine_controller.js': 2665,
    'filter_esd_calc.js': 2620,
    'filter_workbench.js': 2182,
    'gnd_charts.js': 1090,
    'gnd_workbench.js': 3106,
    'gnd_workbench_ports.js': 888,
    'inspectable_items.js': 1293,
    'integrity_panel.js': 2372,
    'manifest_rules_editor.js': 1293,
    'manifest_rules_intent.js': 1371,
    'manifest_rules_views.js': 1086,
    'ota_catalog_client.js': 1465,
    'pcb_canvas_engine.js': 3097,
    'physics_analysis.js': 1101,
    'physics_board.js': 2343,
    'physics_heatmap.js': 1925,
    'physics_heatmap_overlays.js': 803,
    'physics_impedance.js': 1817,
    'physics_inspector.js': 1063,
    'physics_intent.js': 1942,
    'physics_patching.js': 2479,
    'physics_readiness.js': 970,
    'physics_standard.js': 900,
    'physics_tabs.js': 2512,
    'physics_thermal.js': 3833,
    'physics_widen.js': 949,
    'rules_config.js': 2288,
    'shell_chrome.js': 2551,
    'silkscreen_catalog.js': 2091,
    'silkscreen_workbench.js': 3188,
    'telemetry_watermark.js': 1950,
    'thermal_canvas.js': 1271,
    'thermal_section.js': 892,
    'thermal_viewer_3d.js': 969,
    'topology_workbench.js': 1232,
    'vcs_client.js': 2554,
    'ws_analytics.js': 1416,
    'ws_physics.js': 1201,
    'ws_signoff.js': 3632,
    'ws_signoff_3d.js': 882,
    'ws_signoff_dfm.js': 1049,
    'ws_versions.js': 1718,
  };

  for (const [file, src] of jsSources.entries()) {
    const lineCount = src.split('\n').length;
    const maxLines = LEGACY_FILE_LINE_BUDGET[file] ?? MAX_NEW_FILE_LINES;
    if (lineCount > maxLines) {
      console.error(
        'file-size ratchet exceeded in %s: %d lines (limit %d); split into smaller focused modules',
        file,
        lineCount,
        maxLines,
      );
      process.exitCode = 1;
    }
  }
}

const isMain = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (isMain) {
  runCli();
}
