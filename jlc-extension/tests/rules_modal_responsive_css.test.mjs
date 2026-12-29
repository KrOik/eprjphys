import { readFileSync } from 'node:fs';
import { beforeEach, expect, test } from 'vitest';
import { bindDesignRulesModal } from 'panel:rules-modal';

const readCss = name => readFileSync(new URL('../iframe/src/css/' + name, import.meta.url), 'utf8');

/**
 * Lightweight CSS rule + at-rule parser that handles grouped selector lists
 * (e.g. `.jlc-rules-dialog, .topo-style-dialog { ... }`) and nested `@container`/`@media` blocks.
 */
function parseCssBlocks(css) {
  const clean = css.replace(/\/\*[\s\S]*?\*\//g, '');
  const rules = [];
  const atRules = [];
  let i = 0;

  function parseDecls(body) {
    const decls = new Map();
    for (const part of body.split(';')) {
      const colon = part.indexOf(':');
      if (colon === -1) continue;
      const prop = part.slice(0, colon).trim().toLowerCase();
      const val = part.slice(colon + 1).trim();
      if (prop) decls.set(prop, val);
    }
    return decls;
  }

  function readBraced() {
    let depth = 0;
    let start = i;
    while (i < clean.length) {
      if (clean[i] === '{') depth++;
      else if (clean[i] === '}') {
        depth--;
        if (depth === 0) {
          const content = clean.slice(start + 1, i);
          i++;
          return content;
        }
      }
      i++;
    }
    return clean.slice(start + 1);
  }

  while (i < clean.length) {
    while (i < clean.length && /\s/.test(clean[i])) i++;
    if (i >= clean.length) break;
    const braceIdx = clean.indexOf('{', i);
    if (braceIdx === -1) break;
    const header = clean.slice(i, braceIdx).trim();
    i = braceIdx;
    const body = readBraced();
    if (header.startsWith('@')) {
      atRules.push({ prelude: header.replace(/\s+/g, ' '), inner: parseCssBlocks(body) });
    } else {
      const selectors = header.split(',').map(s => s.replace(/\s+/g, ' ').trim()).filter(Boolean);
      rules.push({ selectors, decls: parseDecls(body) });
    }
  }
  return { rules, atRules };
}

function getMergedDecls(parsed, selector) {
  const merged = new Map();
  for (const rule of parsed.rules) {
    if (rule.selectors.includes(selector)) {
      for (const [k, v] of rule.decls.entries()) merged.set(k, v);
    }
  }
  return merged;
}

beforeEach(() => {
  document.body.innerHTML = '';
});

test('Design Rules modal CSS supports container queries, grouped dialog selectors, and responsive layout', () => {
  const rulesCss = readCss('rules_modal.css');
  const topoCss = readCss('topology_styles.css');
  const parsed = parseCssBlocks(rulesCss);
  const topoParsed = parseCssBlocks(topoCss);

  // Dialog uses inline-size container queries and allows narrow widths down to 360px,
  // even when grouped with .topo-style-dialog.
  const dialogDecls = getMergedDecls(parsed, '.jlc-rules-dialog');
  expect(dialogDecls.get('container-type')).toBe('inline-size');
  expect(dialogDecls.get('min-width')).toBe('min(360px, 96vw)');

  // Tabs scroll horizontally and individual tab labels do not wrap or shrink.
  const tabsDecls = getMergedDecls(parsed, '.jlc-rules-tabs');
  const tabDecls = getMergedDecls(parsed, '.jlc-rules-tab');
  expect(tabsDecls.get('overflow-x')).toBe('auto');
  expect(tabDecls.get('flex-shrink')).toBe('0');
  expect(tabDecls.get('white-space')).toBe('nowrap');

  // Editor allows horizontal scrolling for wide tables; form rows wrap.
  const editorDecls = getMergedDecls(parsed, '.jlc-rules-editor');
  const formRowDecls = getMergedDecls(parsed, '.jlc-rules-form-row');
  expect(['auto', 'scroll']).toContain(editorDecls.get('overflow') || editorDecls.get('overflow-x'));
  expect(formRowDecls.get('flex-wrap')).toBe('wrap');

  // Footer and its left/right groups wrap; preset select and inputs are not rigidly oversized.
  expect(getMergedDecls(parsed, '.jlc-rules-foot').get('flex-wrap')).toBe('wrap');
  expect(getMergedDecls(parsed, '.jlc-rules-foot-left').get('flex-wrap')).toBe('wrap');
  expect(getMergedDecls(parsed, '.jlc-rules-foot-right').get('flex-wrap')).toBe('wrap');
  expect(getMergedDecls(parsed, '.jlc-rules-preset-select').get('min-width')).not.toBe('150px');
  expect(getMergedDecls(parsed, '.jlc-rules-name-input').get('width')).not.toBe('190px');
  expect(getMergedDecls(parsed, '.jlc-mf-preset-filter').get('flex')).not.toBe('0 0 152px');

  // Narrow breakpoints stack .jlc-rules-body and bound .jlc-rules-tree height.
  for (const preludeRe of [/^@container\s*\(max-width:\s*720px\)$/, /^@media\s*\(max-width:\s*720px\)$/]) {
    const block = parsed.atRules.find(r => preludeRe.test(r.prelude));
    expect(block).toBeDefined();
    expect(getMergedDecls(block.inner, '.jlc-rules-body').get('flex-direction')).toBe('column');
    const treeDecls = getMergedDecls(block.inner, '.jlc-rules-tree');
    expect(treeDecls.get('width')).toBe('100%');
    expect(treeDecls.get('max-height')).toBe('min(160px, 28vh)');
  }

  // Partial .jlc-rules-* media query moved out of topology_styles.css into rules_modal.css.
  expect(parsed.atRules.some(r => /^@media\s*\(max-width:\s*820px\)$/.test(r.prelude))).toBe(true);
  const topoSelectors = new Set(topoParsed.rules.flatMap(r => r.selectors));
  expect(topoSelectors.has('.jlc-rules-tree')).toBe(false);
  expect(topoSelectors.has('.jlc-rules-foot')).toBe(false);
  expect(topoSelectors.has('.jlc-rules-tabs')).toBe(false);
});

test('Design Rules modal drag-resize handle clamps to narrow viewport bounds', () => {
  document.body.innerHTML = `
    <div id="rulesModalBackdrop">
      <div class="jlc-rules-dialog"></div>
      <div id="rulesResizeHandle"></div>
    </div>
  `;
  const dialog = document.querySelector('.jlc-rules-dialog');
  const resizeHandle = document.getElementById('rulesResizeHandle');
  dialog.getBoundingClientRect = () => ({
    width: 520, height: 500, top: 0, left: 0, right: 520, bottom: 500, x: 0, y: 0, toJSON() {},
  });

  Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: 1024 });
  Object.defineProperty(window, 'innerHeight', { configurable: true, writable: true, value: 800 });

  bindDesignRulesModal();

  // Desktop viewport: drag inward should clamp to 360px, not 640px.
  const down1 = new Event('pointerdown');
  Object.assign(down1, { clientX: 500, clientY: 500 });
  resizeHandle.dispatchEvent(down1);
  const move1 = new Event('pointermove');
  Object.assign(move1, { clientX: 200, clientY: 200 });
  window.dispatchEvent(move1);
  expect(dialog.style.width).toBe('360px');
  expect(dialog.style.height).toBe('420px');
  window.dispatchEvent(new Event('pointerup'));

  // Narrow viewport (340x400): clamp to innerWidth - 24 (316px) and innerHeight - 24 (376px).
  window.innerWidth = 340;
  window.innerHeight = 400;
  const down2 = new Event('pointerdown');
  Object.assign(down2, { clientX: 300, clientY: 300 });
  resizeHandle.dispatchEvent(down2);
  const move2 = new Event('pointermove');
  Object.assign(move2, { clientX: 100, clientY: 100 });
  window.dispatchEvent(move2);
  expect(dialog.style.width).toBe('316px');
  expect(dialog.style.height).toBe('376px');
  window.dispatchEvent(new Event('pointerup'));
});
