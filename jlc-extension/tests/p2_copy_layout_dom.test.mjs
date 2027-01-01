import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';

const METRIC_CATALOG = vi.hoisted(() => {
  const catalog = {
    metrics: {
      electrical_errors: { key: 'electrical_errors', label_zh: '电气检查错误' },
      drc_errors: { key: 'drc_errors', label_zh: '设计规则检查错误' },
      worst_temp_rise_c: { key: 'worst_temp_rise_c', label_zh: '最大温升 ΔT' },
    },
  };
  globalThis.BUILT_IN_METRIC_CATALOG = catalog;
  return catalog;
});

import {
  EDS,
  checkDisplayText,
  checkTargetLabel,
  helpers,
  mocks,
  state,
  stitchPhysicsSummary,
  updateStitchAutoHint,
} from 'panel:p2-copy-layout';

const root = resolve(process.cwd(), 'iframe/src');
const read = rel => readFileSync(join(root, rel), 'utf8');
const nested = /<button\b(?:(?!<\/button>)[\s\S])*?<button\b/i;

const initialVcs = structuredClone(state.vcs);
const savedComputeStitchFreqHint = mocks.computeStitchFreqHint;

function setupDom() {
  document.body.innerHTML = '<header></header><main></main><div id="stitchDrawer"></div>';
  for (const key of Object.keys(state.vcs)) delete state.vcs[key];
  Object.assign(state.vcs, structuredClone(initialVcs));
  vi.stubGlobal('vcsFormatShortTime', String);
  vi.stubGlobal('BUILT_IN_METRIC_CATALOG', METRIC_CATALOG);

  const ctx = { project: { connected: true }, revision: {}, board: {}, lock: { status: 'unlocked' } };
  const commit = { commit_id: 'abc12345', message: '提交', parent_ids: [] };
  Object.assign(state.vcs, {
    initialized: true,
    commits: [commit],
    headCommit: commit,
    ledger: [1, 2].map(n => ({
      commit_id: commit.commit_id,
      target: 'tapeout-signoff',
      status: 'pass',
      metrics: { electrical_errors: n, worst_temp_rise_c: n, drc_errors: n },
    })),
  });
  return { ctx, panel: document.querySelector('main') };
}

beforeEach(() => {
  mocks.computeStitchFreqHint = savedComputeStitchFreqHint;
});

afterEach(() => {
  mocks.computeStitchFreqHint = savedComputeStitchFreqHint;
});

describe('P2 copy, layout, and DOM contracts', () => {
  test('模板用词、按钮结构及频率提示的相邻节点间距', () => {
    for (const dir of ['js', 'html']) {
      for (const f of readdirSync(join(root, dir)).filter(n => /\.(js|html)$/.test(n))) {
        const src = read(join(dir, f));
        expect(src, f).not.toMatch(/手册校验|\d+\s*mm接口|压降减少\s*-|在画布或列表中选择一个对象/);
        expect(src, f).not.toMatch(nested);
      }
    }
    setupDom();
    mocks.computeStitchFreqHint = () => ({ lambda20Mm: 12, fMaxMhz: 100, riseNs: 1 });
    vi.stubGlobal('EpProvenance', { pillHtml: () => '<span>接口规范</span>' });
    updateStitchAutoHint();
    expect(document.querySelector('#stitchDrawer').textContent).toMatch(/12 mm 接口规范 填入建议/);
  });

  test('缝合收益按方向显示', () => {
    setupDom();
    for (const [value, label] of [
      [-0.029, '增加 0.029 mV'],
      [0.029, '减少 0.029 mV'],
      [0, '无变化（0.000 mV）'],
    ]) {
      const text = stitchPhysicsSummary({
        physics: {
          power: [{ net: 'USB_IN_+5V', delta_v_drop_mv: value }],
          delta_l_mount_nh: -1,
          return_ports: [{ status: 'compared', saved_loop_nh: -1, saved_transfer_mohm: 0 }],
        },
      });
      expect(text).toContain('压降' + label);
      expect(text).toMatch(/安装电感增加.*回路电感增加.*转移阻抗无变化/);
    }
  });

  test('中文标签与同提交多次签核', () => {
    const { panel, ctx } = setupDom();
    expect(checkDisplayText('electrical errors / drc errors / worst_temp_rise_c'))
      .toBe('电气检查错误 / 设计规则检查错误 / 最大温升 ΔT');
    expect(['tapeout-signoff', 'physics-full', 'quick-drc'].map(checkTargetLabel))
      .toEqual(['投板终审', '物理检查', '快速设计规则检查']);

    const mod = helpers.registry.get('analytics');
    mod.render(panel, ctx);
    expect(mod.getSubtitle(ctx)).toBe('指标趋势与回归对比');
    expect(panel.textContent).toMatch(/1 个版本 · 每版取最近一次/);

    panel.querySelector('#chkWsaMergeRev').click();
    mod.render(panel, ctx);
    expect(mod.getSubtitle(ctx)).toBe('指标趋势与回归对比');
    expect(panel.textContent).toMatch(/2 次签核 · 1 个版本/);

    for (const text of [
      panel.textContent,
      mod.renderInspector({ ws: 'analytics', kind: 'metric', id: 'worst_temp_rise_c' }),
    ]) {
      expect(text).toMatch(/2 次签核（1 个版本）/);
      expect(text).not.toMatch(/2 个版本/);
    }
    expect(panel.textContent).toMatch(/电气检查错误/);
    expect(panel.textContent).toMatch(/最大温升 ΔT/);
    expect(panel.querySelector('#btnWsaOpenReview').disabled).toBe(true);
  });

  test('版本页含工具栏仅一个主操作，解析前检查按钮嵌套', () => {
    const { panel, ctx } = setupDom();
    const mod = helpers.registry.get('versions');
    const descriptor = Object.getOwnPropertyDescriptor(document.defaultView.Element.prototype, 'innerHTML');
    let raw;
    Object.defineProperty(panel, 'innerHTML', {
      ...descriptor,
      set(value) {
        raw = value;
        descriptor.set.call(this, value);
      },
    });
    for (const initialized of [false, true]) {
      state.vcs.initialized = initialized;
      EDS.mountPrimaryAction(document.querySelector('header'), mod.getPrimaryAction(ctx));
      mod.render(panel, ctx);
      expect(raw).not.toMatch(nested);
      expect(document.querySelectorAll('button button')).toHaveLength(0);
      expect(document.querySelectorAll('.btn-primary')).toHaveLength(1);
    }
    const html = mod.renderInspector({ ws: 'versions', kind: 'commit', item: state.vcs.commits[0] }, ctx);
    expect(html).not.toMatch(nested);
    expect(html).toMatch(/投板终审/);
    expect(html).not.toMatch(/tapeout-signoff/);
  });

  test('窄屏保留滚动路径、文字换行及电源网络提示', () => {
    const physics = read('css/ws_physics.css');
    expect(physics).toMatch(/\.tabs-flush \.tab\s*\{[^}]*flex: none;[^}]*white-space: nowrap;/);
    expect(physics).toMatch(/\.tabs-flush\s*\{[^}]*overflow-x: auto;/);
    expect(physics).toMatch(/\.ws-phy-kpis \.eds-ma-label\s*\{[^}]*white-space: normal;/);
    expect(read('js/physics_board.js')).toMatch(/opt\.title = opt\.textContent/);
    expect(read('css/ws_analytics.css')).toMatch(/\.wsa-table-wrap\s*\{[^}]*overflow-x: auto;/);
    expect(read('css/filter_workbench.css')).toMatch(/#fltDetectedPortsBar\s*\{[^}]*overflow-y: auto;/);
    expect(read('css/shell.css')).toMatch(/\.eds-drawer-body\s*\{[^}]*min-height: 0;[^}]*overflow-y: auto;/);
  });
});
