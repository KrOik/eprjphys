import { readFileSync } from 'node:fs';
import { expect, test } from 'vitest';

const read = rel => readFileSync(new URL('../iframe/src/' + rel, import.meta.url), 'utf8');

test('all 4 单项制板检查 buttons provide non-empty hover explanation tooltips and accessibility labels', () => {
  const dfmSrc = read('js/ws_signoff_dfm.js');
  const wsStdSrc = read('js/workspace_standard.js');

  const dfmMod = new Function(dfmSrc + '\nreturn WsSignoffDfm;')();
  const html = dfmMod.renderGeometryGates({
    state: { boardToken: 'tok1', vcs: {} },
    escapeHtml: s => String(s ?? ''),
    $: () => null,
  });

  document.body.innerHTML = '<div id="wsPanelSignoff"><div class="so-root">' +
    '<button class="btn" type="button" data-integrity-open="margins">供电电压裕量分析</button>' +
    html +
  '</div></div>';

  const padBtn = document.querySelector('[data-gate-run="padcheck"]');
  const dfmBtn = document.querySelector('[data-gate-run="dfm"]');
  expect(padBtn).not.toBeNull();
  expect(dfmBtn).not.toBeNull();
  for (const btn of [padBtn, dfmBtn]) {
    expect(btn.getAttribute('data-check-tip')?.trim().length).toBeGreaterThan(10);
    expect(btn.getAttribute('title')?.trim().length).toBeGreaterThan(10);
    expect(btn.getAttribute('aria-label')?.trim().length).toBeGreaterThan(10);
  }

  // Mount WorkspaceStandard.enhance on signoff root to create wbMargins and wbCollision
  const stdCtx = {
    document,
    window,
    $: id => document.getElementById(id),
    state: { vcs: { ciReport: null } },
    PhysicsPanel: { standard: () => true },
    Router: { current: () => 'signoff' },
    Bus: { on: () => {} },
    escapeHtml: s => String(s ?? ''),
  };
  const stdMod = new Function(...Object.keys(stdCtx), wsStdSrc + '\nreturn WorkspaceLayout;')(...Object.values(stdCtx));
  stdMod.mount('signoff', document.getElementById('wsPanelSignoff'));

  const marginsBtn = document.getElementById('wbMargins');
  const collisionBtn = document.getElementById('wbCollision');
  expect(marginsBtn).not.toBeNull();
  expect(collisionBtn).not.toBeNull();
  for (const btn of [marginsBtn, collisionBtn]) {
    expect(btn.getAttribute('data-check-tip')?.trim().length).toBeGreaterThan(10);
    expect(btn.getAttribute('title')?.trim().length).toBeGreaterThan(10);
    expect(btn.getAttribute('aria-label')?.trim().length).toBeGreaterThan(10);
    expect(btn.getAttribute('data-check-tip-align')).toBe('right');
  }
});
