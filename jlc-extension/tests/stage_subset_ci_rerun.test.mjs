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

describe('stage-subset CI rerun, EpConfigBus, S6 refresh, and inline cancel', () => {
  it('forwards partial rerun stages and base_job_id, handles cancelled polls, and posts cancel', async () => {
    const banners = [];
    const errors = [];
    const requests = [];
    const prevReport = { status: 'pass', target: 'tapeout-signoff', stages: [] };
    const state = {
      boardDirty: false,
      vcs: {
        boardPath: 'sample.epro2',
        ciTarget: 'tapeout-signoff',
        ciReport: prevReport,
        ciLastJobId: 'ci_prev_1',
      },
    };
    let pollMode = 'done';
    const env = {
      selectedCheckStages: () => ['integrity', 'physics', 'constraints', 'native_drc'],
      state,
      window: {},
      hasEda: () => false,
      showBanner(msg, lvl) { banners.push({ msg, lvl }); },
      showErrorBanner(e) { errors.push(e.message); },
      checkTargetLabel: () => '投板终审',
      PerformanceGuard: {
        confirmBeforeSolve: async () => ({ allowed: true }),
        beginPerfTask: () => () => {},
        applyPayload: (b) => b,
        mergeRequestOptions: (o) => o,
      },
      AppStore: { refresh() {} },
      Router: { updateBadges() {}, updateToolbar() {} },
      Bus: { emit() {} },
      setInterval() { return 1; },
      clearInterval() {},
      setTimeout(fn) { fn(); },
      async bridgeRequest(url, method, body) {
        requests.push({ url, method, body });
        if (url === '/api/v1/ci/run') {
          return {
            job_id: 'ci_next_2',
            status: 'running',
            progress: { state: 'running', percent: 0 },
          };
        }
        if (url.startsWith('/api/v1/ci/progress')) {
          if (pollMode === 'cancelled') {
            return { status: 'cancelled', progress: { state: 'cancelled' } };
          }
          return {
            job_id: 'ci_next_2',
            status: 'done',
            report: {
              status: 'pass',
              target: 'tapeout-signoff',
              stages: [{ name: 'constraints', status: 'pass' }],
            },
            progress: { state: 'done', percent: 100 },
          };
        }
        return { ok: true };
      },
    };

    vm.runInNewContext(readJs('vcs_client.js'), env);

    // Partial rerun forwards stages and base_job_id
    const res = await env.vcsRunCiPipeline({
      target: 'tapeout-signoff',
      stages: ['constraints'],
      baseJobId: 'ci_prev_1',
    });
    expect(res && res.report).toBeTruthy();
    const runReq = requests.find((r) => r.url === '/api/v1/ci/run');
    expect(JSON.parse(JSON.stringify(runReq.body.stages))).toEqual(['constraints']);
    expect(runReq.body.base_job_id).toBe('ci_prev_1');
    expect(state.vcs.ciLastJobId).toBe('ci_next_2');

    // Cancelled poll stops cleanly without error banner and keeps previous report
    const savedReport = state.vcs.ciReport;
    pollMode = 'cancelled';
    const cancelledRes = await env.vcsRunCiPipeline({ target: 'tapeout-signoff' });
    expect(cancelledRes).toBeNull();
    expect(errors).toEqual([]);
    expect(state.vcs.ciReport).toBe(savedReport);
    expect(state.vcs.ciBusy).toBe(false);
    expect(state.vcs.ciJobId).toBeNull();
    expect(state.vcs.ciProgress).toBeNull();
    expect(banners.some((b) => b.msg.includes('取消'))).toBe(true);

    // vcsCancelCiPipeline posts to /api/v1/jobs/cancel
    state.vcs.ciJobId = 'ci_active_9';
    const ok = await env.vcsCancelCiPipeline();
    expect(ok).toBe(true);
    const cancelReq = requests.find((r) => r.url === '/api/v1/jobs/cancel');
    expect(JSON.parse(JSON.stringify(cancelReq.body))).toEqual({
      id: 'ci_active_9',
      job_id: 'ci_active_9',
    });
  });

  it('wires S0-S6 rerun buttons, EpConfigBus domain mapping, S6 refresh, and inline cancel', () => {
    const plain = (v) => JSON.parse(JSON.stringify(v));
    let ws = null;
    let configHandler = null;
    const ciCalls = [];
    const cancelCalls = [];
    const state = {
      boardToken: 'tok1',
      boardDirty: false,
      vcs: {
        ciTarget: 'tapeout-signoff',
        ciBusy: false,
        ciJobId: null,
        ciLastJobId: 'ci_base_42',
        ciReport: {
          status: 'fail',
          target: 'tapeout-signoff',
          stages: [
            { id: 'S0:integrity', name: 'integrity', status: 'pass', executed: true },
            { id: 'S1:bom_netlist', name: 'bom_netlist', status: 'pass', executed: true },
            { id: 'S2:semantic_diff', name: 'semantic_diff', status: 'pass', executed: true },
            { id: 'S3:physics', name: 'physics', status: 'pass', executed: true },
            { id: 'S4:constraints', name: 'constraints', status: 'fail', executed: true },
            { id: 'S5:native_drc', name: 'native_drc', status: 'pass', executed: true },
            { id: 'S6:netcheck', name: 'netcheck', status: 'skipped', executed: false },
          ],
          findings: [],
          waived_findings: [],
          metrics: {},
        },
      },
    };

    const sandbox = {
      state,
      window: {},
      hasEda: () => false,
      selectedCheckStages: () => [
        'integrity', 'bom_netlist', 'semantic_diff',
        'physics', 'constraints', 'native_drc', 'netcheck',
      ],
      checkTargetLabel: () => '投板终审',
      escapeHtml: String,
      edsNum: (v) => v ?? null,
      vcsRunCiPipeline(opts) { ciCalls.push(opts); return Promise.resolve(null); },
      vcsCancelCiPipeline() { cancelCalls.push(state.vcs.ciJobId); return Promise.resolve(true); },
      EpConfigBus: {
        registerHandler(id, _domains, fn) {
          if (id === 'signoff') configHandler = fn;
        },
      },
      AppStore: {
        selection: null,
        select(s) { this.selection = s; },
        getRuleSpec() {},
        getMetricSpec() {},
      },
      Bus: { on() {}, emit() {} },
      Router: {
        register(id, mod) { if (id === 'signoff') ws = mod; },
        refreshActive() {},
        updateToolbar() {},
        updateBadges() {},
        current: () => 'signoff',
      },
      document: { addEventListener() {}, getElementById: () => null },
      EDS: {
        StageCard: (d) => `<div class="eds-stage-card">${d.stage_id}</div>`,
        VerdictBadge: (l) => l,
        MetricAtom: (d) => `${d.metricKey}=${d.value}`,
        InspectorSection: (t, b) => t + b,
        TechDetails: () => '',
        EmptyState: (o) => o.title,
      },
    };

    vm.createContext(sandbox);
    vm.runInContext(readJs('ws_signoff_s6.js'), sandbox);
    vm.runInContext(readJs('ws_signoff.js'), sandbox);

    // Every stage S0-S6 renders a single-stage rerun button
    const ctx = { board: {}, revision: {} };
    for (const st of state.vcs.ciReport.stages) {
      const html = ws.renderInspector({ ws: 'signoff', kind: 'stage', id: st.id, item: st }, ctx);
      expect(html).toMatch(new RegExp(`data-so-rerun-stage="${st.name}"`));
    }

    // Clicking S4 single-stage rerun button calls vcsRunCiPipeline with constraints + baseJobId
    let s4Click = null;
    const fakeBody = {
      firstElementChild: { dataset: {} },
      querySelector(sel) {
        if (sel === '[data-so-rerun-stage]') {
          return {
            getAttribute: () => 'constraints',
            addEventListener(ev, fn) { if (ev === 'click') s4Click = fn; },
          };
        }
        return null;
      },
      querySelectorAll: () => [],
    };
    const s4Sel = {
      ws: 'signoff',
      kind: 'stage',
      id: 'S4:constraints',
      item: state.vcs.ciReport.stages[4],
    };
    ws.bindInspector(fakeBody, s4Sel);
    s4Click();
    expect(plain(ciCalls.pop())).toEqual({
      target: 'tapeout-signoff',
      stages: ['constraints'],
      baseJobId: 'ci_base_42',
      triggerSource: 'manual',
    });

    // EpConfigBus maps design_rules & layout_limits -> constraints, power_intent -> physics
    configHandler({ domains: ['design_rules'] });
    expect(plain(ciCalls.pop())).toEqual({
      target: 'tapeout-signoff',
      stages: ['constraints'],
      baseJobId: 'ci_base_42',
    });
    configHandler({ domains: ['layout_limits'] });
    expect(plain(ciCalls.pop())).toEqual({
      target: 'tapeout-signoff',
      stages: ['constraints'],
      baseJobId: 'ci_base_42',
    });
    configHandler({ domains: ['power_intent'] });
    expect(plain(ciCalls.pop())).toEqual({
      target: 'tapeout-signoff',
      stages: ['physics'],
      baseJobId: 'ci_base_42',
    });
    configHandler({ domains: ['manifest'] });
    expect(plain(ciCalls.pop())).toEqual({ target: 'tapeout-signoff' });

    // rerunS6WithSchematicRefresh passes netcheck + baseJobId
    const s6Mod = vm.runInContext('WsSignoffS6', sandbox);
    s6Mod.rerunS6WithSchematicRefresh(state.vcs.ciReport, {
      state,
      hasEda: () => false,
      vcsRunCiPipeline: sandbox.vcsRunCiPipeline,
    });
    expect(plain(ciCalls.pop())).toEqual({
      target: 'tapeout-signoff',
      triggerSource: 'manual',
      forceSchematicRefresh: true,
      stages: ['netcheck'],
      baseJobId: 'ci_base_42',
    });

    // Live progress banner includes inline Cancel button bound to ciJobId
    state.vcs.ciBusy = true;
    state.vcs.ciJobId = 'ci_live_77';
    state.vcs.ciProgress = {
      state: 'running',
      current_stage_id: 'S3:physics',
      completed_stages: 1,
      total_stages: 6,
      percent: 30,
      elapsed_ms: 2000,
      eta_ms: 4000,
      partial_stages: [],
    };
    let cancelClick = null;
    const cancelBtn = {
      disabled: false,
      textContent: '取消签核',
      getAttribute: () => 'ci_live_77',
      addEventListener(ev, fn) { if (ev === 'click') cancelClick = fn; },
    };
    const livePanel = {
      innerHTML: '',
      addEventListener() {},
      querySelector: (sel) => (sel === '#btnSoCancelCi' ? cancelBtn : null),
      querySelectorAll: () => [],
    };
    ws.render(livePanel, ctx);
    expect(livePanel.innerHTML).toMatch(/id="btnSoCancelCi"/);
    expect(livePanel.innerHTML).toMatch(/data-so-cancel-ci="ci_live_77"/);
    cancelClick();
    expect(cancelCalls).toEqual(['ci_live_77']);
    expect(cancelBtn.disabled).toBe(true);
  });
});
