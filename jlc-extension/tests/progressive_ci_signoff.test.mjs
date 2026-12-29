// @vitest-environment node
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const JS_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../iframe/src/js');

function readJs(name) {
  return readFileSync(path.join(JS_DIR, name), 'utf8');
}

describe('progressive CI signoff client polling and live workspace preservation', () => {
  it('polls without restarting countdown and cleans up on completion or error', async () => {
    let now = 0;
    let tick;
    let polls = 0;
    const ticks = [];
    const frames = [];
    const errors = [];
    let fail = false;
    const frame = {
      state: 'running',
      progress_seq: 7,
      elapsed_ms: 4000,
      eta_ms: 8000,
      current_detail_zh: '物理签核',
      partial_stages: [{ status: 'running' }],
      partial_metrics: { components: 2 },
      partial_findings: [{ rule_id: 'A' }],
    };
    const state = { vcs: { boardPath: 'sample.epro2' } };
    const env = {
      selectedCheckStages: () => ['native_drc'],
      state,
      window: {},
      hasEda: () => false,
      showBanner() {},
      showErrorBanner(e) { errors.push(e.message); },
      checkTargetLabel: () => '运行',
      PerformanceGuard: {
        confirmBeforeSolve: async () => ({ allowed: true }),
        beginPerfTask: () => () => {},
        applyPayload: (b) => b,
        mergeRequestOptions: (o) => o,
      },
      AppStore: { refresh() {} },
      Router: { updateBadges() {}, updateToolbar() {} },
      Bus: {
        emit(name, data) {
          if (name === 'vcs:ci-tick') ticks.push(data);
          if (data.reason === 'ci-progress') frames.push(data.vcs.ciProgress);
        },
      },
      Date: { now: () => now },
      setInterval(fn, ms) {
        expect(ms).toBe(1000);
        tick = fn;
        return 1;
      },
      clearInterval(id) {
        expect(id).toBe(1);
        tick = null;
      },
      setTimeout(fn, ms) {
        expect(ms).toBe(350);
        const end = now + ms;
        if (now < 1000 && end >= 1000) {
          now = 1000;
          tick();
        }
        now = end;
        fn();
      },
      async bridgeRequest(url, method) {
        if (method === 'POST') return { job_id: 'ci1', status: 'running', progress: frame };
        expect(url).toBe('/api/v1/ci/progress?job_id=ci1');
        if (fail) return { status: 'error', error: 'fixture error' };
        if (++polls < 4) return { status: 'running', progress: { ...frame } };
        if (polls === 4) {
          now = 9500;
          tick();
          return {
            status: 'running',
            progress: {
              ...frame,
              progress_seq: 8,
              elapsed_ms: 13500,
              eta_ms: 4000,
              percent: 70,
            },
          };
        }
        if (polls === 5) return { status: 'running', progress: frame };
        return {
          status: 'done',
          report: { status: 'pass' },
          progress: { ...frame, state: 'done', progress_seq: 9, eta_ms: null, percent: 100 },
        };
      },
    };

    vm.runInNewContext(readJs('vcs_client.js'), env);

    await env.vcsRunCiPipeline();
    expect(errors).toEqual([]);
    expect(polls).toBe(6);
    expect(frames).toHaveLength(3);
    expect(ticks).toHaveLength(2);
    expect(ticks[1].eta_ms).toBe(0);
    expect(frames[1].eta_ms).toBe(4000);
    expect(frames[2].eta_ms).toBeNull();
    expect(ticks[0].elapsed_ms).toBe(5000);
    expect(ticks[0].eta_ms).toBe(7000);
    expect(ticks[0].current_detail_zh).toBe('物理签核');
    expect(ticks[0].partial_metrics.components).toBe(2);
    expect(ticks[0].partial_findings[0].rule_id).toBe('A');
    expect(ticks[0].partial_stages[0].status).toBe('running');
    expect(state.vcs.ciReport.status).toBe('pass');
    expect(tick).toBeNull();

    fail = true;
    await env.vcsRunCiPipeline();
    expect(errors).toEqual(['fixture error']);
    expect(tick).toBeNull();
    expect(state.vcs.ciProgress).toBeNull();
    expect(state.vcs.ciBusy).toBe(false);
  });

  it('preserves inspector selection, filter, and scroll across live progress reordering', () => {
    const bus = {};
    const clock = {};
    const store = {
      select(s) { this.selection = s; },
      getRuleSpec() {},
      getMetricSpec(key) {
        if (key === 'components') return { key, label_zh: '元件数' };
        return undefined;
      },
    };
    const warning = { stage: 'S0:integrity', rule_id: 'EARLY', severity: 'warning', message: 'early' };
    const blocker = { stage: 'S3:physics', rule_id: 'LATE', severity: 'error', message: 'late' };
    const stages = [
      { id: 'S0:integrity', status: 'warn', duration_ms: 51, metrics: { components: 2 } },
      { id: 'S3:physics', status: 'running', executed: false },
      { id: 'S4:constraints', status: 'pending', executed: false },
    ];
    const vcs = {
      ciBusy: true,
      ciReport: { status: 'pass', metrics: { components: 999 } },
      ciProgress: {
        current_stage_id: 'S3:physics',
        current_detail_zh: '正在扫描高速阻抗…',
        partial_stages: stages,
        partial_findings: [warning],
        partial_metrics: { components: 2 },
        completed_stages: 1,
        total_stages: 3,
        elapsed_ms: 4000,
        eta_ms: 8000,
        percent: 40,
      },
    };
    const ctx = { board: {}, revision: {} };
    const inspector = {
      scrollTop: 0,
      querySelector: () => null,
      querySelectorAll(sel) { return sel === 'details' ? this.details : []; },
    };
    let ws;
    let root = { scrollTop: 0 };
    const panelListeners = {};
    const makeNode = (value, kind) => {
      const el = {
        getAttribute: (attr) => (
          attr === 'data-stage-filter' || attr === 'data-stage-id' || attr === 'data-fid' ? value : null
        ),
        addEventListener(k, fn) { this[k] = fn; },
        classList: { add() {}, remove() {}, toggle() {} },
        closest(sel) {
          if (kind === 'stage' && sel.includes('.eds-stage-card')) return el;
          if (kind === 'filter' && sel.includes('.so-filter-pill')) return el;
          if (kind === 'row' && sel.includes('.so-finding-row')) return el;
          return null;
        },
        click(ev) {
          (panelListeners.click || []).forEach((fn) => fn({ target: el, stopPropagation() {}, ...(ev || {}) }));
        },
      };
      return el;
    };
    const cards = stages.map((s) => makeNode(s.id, 'stage'));
    const filter = makeNode(stages[0].id, 'filter');
    let row;
    const panel = {
      scrollTop: 0,
      contains: () => true,
      addEventListener(k, fn) { (panelListeners[k] ||= []).push(fn); },
      set innerHTML(s) { this.html = s; root = { scrollTop: 0 }; this.scrollTop = 0; },
      querySelector: (sel) => (sel === '.so-root' ? root : null),
      querySelectorAll(sel) {
        if (sel.startsWith('.so-stage-grid')) return cards;
        if (sel.startsWith('.so-filter-pill')) return [filter];
        if (sel === '.so-finding-row[data-fid]') {
          row = makeNode(this.html.match(/data-fid="([^"]+)"/)[1], 'row');
          return [row];
        }
        return [];
      },
    };

    let inspectorHtml = '';
    function inspect() {
      const out = ws.renderInspector(store.selection, ctx);
      if (out && typeof out === 'object' && out.__edsKeepInspector === true) return;
      inspectorHtml = typeof out === 'string' ? out : '';
      inspector.firstElementChild = { dataset: {} };
      inspector.details = [{ open: false }, { open: false }];
      inspector.scrollTop = 0;
      ws.bindInspector(inspector, store.selection);
    }
    function render() {
      ws.render(panel, ctx);
      inspect();
      inspect();
    }

    vm.runInNewContext(readJs('ws_signoff.js'), {
      selectedCheckStages: () => ['netcheck', 'native_drc'],
      state: { vcs },
      AppStore: store,
      checkTargetLabel: () => '终审',
      Bus: { on(k, fn) { bus[k] = fn; } },
      escapeHtml: String,
      edsNum: (v) => v ?? null,
      Router: { register(_id, w) { ws = w; }, refreshActive: render, current: () => 'signoff' },
      document: { addEventListener() {}, getElementById: (id) => (id === 'edsInspectorBody' ? inspector : clock) },
      EDS: {
        StageCard: (d) => `<div class="eds-stage-card">${d.stage_id}</div>`,
        VerdictBadge: (l) => l,
        MetricAtom: (d) => `${d.metricKey}=${d.value}`,
        InspectorSection: (t, b) => t + b,
        TechDetails: () => '',
        EmptyState: (o) => o.title,
      },
    });

    render();
    expect(panel.html).toMatch(/正在扫描高速阻抗/);
    expect(panel.html).toMatch(/已耗时 4s · 预计剩余 ~8s/);
    expect(panel.html).toMatch(/1\/3 · 40%/);
    expect(panel.html).toMatch(/components=2/);
    expect(panel.html).toMatch(/eds-stage-card is-running/);
    expect(panel.html).toMatch(/eds-stage-card is-pending/);
    expect(panel.html).not.toMatch(/so-skeleton|so-pass-notice|components=999|so-prev-report/);

    cards[1].click();
    cards[2].click();
    expect(store.selection).toBeUndefined();

    bus['vcs:ci-tick']({ elapsed_ms: 5000, eta_ms: 7000 });
    expect(clock.textContent).toMatch(/5s · 预计剩余 ~7s/);
    bus['vcs:ci-tick']({ elapsed_ms: 13000, eta_ms: 0, percent: 40 });
    expect(clock.textContent).toMatch(/正在估算/);
    bus['vcs:ci-tick']({ elapsed_ms: 17500, eta_ms: 0, percent: 99 });
    expect(clock.textContent).toMatch(/即将完成/);

    cards[0].click();
    const info = ws.renderInspector(store.selection, ctx);
    expect(info).toMatch(/51 ms/);
    expect(info).toMatch(/自定义检查规则 · early/);
    expect(info).toMatch(/阶段指标components=2/);

    const skipped = { id: 'S5:native_drc', status: 'skipped', executed: false, required: true };
    const inspectSkipped = () => ws.renderInspector({
      ws: 'signoff', kind: 'stage', id: skipped.id, item: skipped,
    }, ctx);
    expect(inspectSkipped()).toMatch(/无法通过签核/);
    skipped.note = 'Skipped because board integrity parse failed.';
    expect(inspectSkipped()).toMatch(/完整性解析未通过/);

    filter.click();
    root.scrollTop = 123;
    panel.scrollTop = 42;
    inspector.scrollTop = 56;
    vcs.ciProgress.partial_stages = [
      { ...stages[0] },
      { ...stages[1], status: 'fail', executed: true },
      { ...stages[2], status: 'running' },
    ];
    render();
    expect(store.selection.item).toBe(vcs.ciProgress.partial_stages[0]);
    expect(root.scrollTop).toBe(123);
    expect(panel.scrollTop).toBe(42);
    expect(inspector.scrollTop).toBe(56);

    row.click({});
    inspect();
    expect(inspector.scrollTop).toBe(0);
    inspector.details[0].open = true;
    inspector.scrollTop = 130;
    const fid = store.selection.id;
    vcs.ciProgress.partial_findings = [blocker, { ...warning }];
    render();
    expect(store.selection.id).toBe(fid);
    expect(store.selection.item.rule_id).toBe('EARLY');
    expect(inspectorHtml).toMatch(/early/);
    expect(inspector.details[0].open).toBe(true);
    expect(inspector.scrollTop).toBe(130);
    expect(panel.html).toMatch(/so-filter-pill active" data-stage-filter="S0:integrity"/);
    expect(panel.html).not.toMatch(/LATE/);

    vcs.ciBusy = false;
    vcs.ciReport = {
      status: 'fail',
      findings: [warning, blocker],
      stages: [
        stages[0],
        vcs.ciProgress.partial_stages[1],
        { id: 'S4:constraints', status: 'pass' },
      ],
    };
    render();
    expect(store.selection.id).toBe(fid);
    expect(store.selection.item.rule_id).toBe('EARLY');
    expect(root.scrollTop).toBe(123);
    expect(inspector.scrollTop).toBe(130);
    expect(inspector.details[0].open).toBe(true);
    expect(panel.html).toMatch(/so-filter-pill active" data-stage-filter="S0:integrity"/);
  });
});
