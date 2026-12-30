import { beforeEach, describe, expect, it, vi } from 'vitest';

function setupDom() {
  document.body.innerHTML = [
    '<div id="edsRail">',
    '  <button class="eds-rail-item" data-ws="physics"></button>',
    '  <button class="eds-rail-item" data-ws="review"></button>',
    '  <button class="eds-rail-item" data-ws="signoff"></button>',
    '  <button class="eds-rail-item" data-ws="versions"></button>',
    '  <button class="eds-rail-item" data-ws="analytics"></button>',
    '</div>',
    '<span id="railBadgePhysics"></span>',
    '<span id="railBadgeReview"></span>',
    '<span id="railBadgeSignoff"></span>',
    '<span id="railBadgeVersions"></span>',
    '<span id="railBadgeAnalytics"></span>',
    '<h2 id="edsWsTitle"></h2>',
    '<span id="edsWsSubtitle"></span>',
    '<div id="edsWsSecondary"></div>',
    '<div id="edsWsPrimarySlot"></div>',
    '<div id="wsPanelPhysics"></div>',
    '<div id="wsPanelReview"></div>',
    '<div id="wsPanelSignoff"></div>',
    '<div id="wsPanelVersions"></div>',
    '<div id="wsPanelAnalytics"></div>',
    '<div id="edsInspectorTitle"></div>',
    '<div id="edsInspectorBody"></div>',
    '<div id="banner"><div id="bannerBody"></div><div id="bannerActions"></div></div>',
  ].join('\n');
}

function makeFinding(idx, stage = 'S4:constraints', severity = 'error') {
  return {
    stage,
    rule_id: severity === 'error' ? 'CONSTRAINT_MIN_TRACE_WIDTH' : 'CONSTRAINT_EDGE_CLEARANCE',
    rule_name: severity === 'error' ? '最小线宽违例' : '板边间距警告',
    severity,
    blocks_signoff: severity === 'error',
    net: `NET_${idx}`,
    refdes: `U${idx}`,
    layer: 'F.Cu',
    x_mm: Number((10 + idx * 0.25).toFixed(2)),
    y_mm: Number((20 + idx * 0.5).toFixed(2)),
    measured: 0.1,
    limit: 0.15,
    limit_op: 'min',
    unit: 'mm',
    headline: `线宽不足 #${idx}`,
    message: `Trace width 0.10mm < 0.15mm on NET_${idx}`,
    why: '过细走线会导致制造良率下降与温升过高。',
    fix_hint: '加宽走线至 0.15mm 以上。',
  };
}

function makeLiveStages(completedCount) {
  const defs = [
    { id: 'S0:integrity', name: 'integrity', required: true },
    { id: 'S1:bom_netlist', name: 'bom_netlist', required: true },
    { id: 'S2:semantic_diff', name: 'semantic_diff', required: false },
    { id: 'S3:physics', name: 'physics', required: true },
    { id: 'S4:constraints', name: 'constraints', required: true },
  ];
  return defs.map((d, i) => {
    if (i < completedCount) {
      return {
        ...d,
        executed: true,
        status: i === 4 ? 'fail' : 'pass',
        duration_ms: 120 + i * 50,
      };
    }
    if (i === completedCount) {
      return { ...d, executed: false, status: 'running' };
    }
    return { ...d, executed: false, status: 'pending' };
  });
}

function spyInnerHTMLSets(el) {
  const proto = Object.getPrototypeOf(el);
  const desc = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML')
    || Object.getOwnPropertyDescriptor(proto, 'innerHTML');
  let sets = 0;
  Object.defineProperty(el, 'innerHTML', {
    configurable: true,
    get() {
      return desc.get.call(this);
    },
    set(v) {
      sets += 1;
      desc.set.call(this, v);
    },
  });
  return {
    get count() {
      return sets;
    },
    reset() {
      sets = 0;
    },
    restore() {
      delete el.innerHTML;
    },
  };
}

function spyScrollTopAccess(el) {
  let val = el.scrollTop || 0;
  let reads = 0;
  let writes = 0;
  Object.defineProperty(el, 'scrollTop', {
    configurable: true,
    get() {
      reads += 1;
      return val;
    },
    set(v) {
      writes += 1;
      val = Number(v) || 0;
    },
  });
  return {
    get reads() {
      return reads;
    },
    get writes() {
      return writes;
    },
    setSilent(v) {
      val = v;
    },
    getSilent() {
      return val;
    },
    reset() {
      reads = 0;
      writes = 0;
    },
    restore() {
      delete el.scrollTop;
    },
  };
}

describe('ws_signoff live progress in-place patching and delegated listeners', () => {
  let state;
  let Router;
  let AppStore;
  let Bus;
  let locateCalls;

  beforeEach(async () => {
    vi.resetModules();
    setupDom();
    locateCalls = [];

    globalThis.$ = (id) => document.getElementById(id);
    globalThis.escapeHtml = (s) => String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
    globalThis.formatLayerDisplay = (l) => String(l || '');
    globalThis.locateTarget = (item, opts) => {
      locateCalls.push({ item, opts });
    };
    globalThis.scheduleHeatmapRender = () => {};
    globalThis.hideBanner = () => {};
    globalThis.showBanner = () => {};
    globalThis.showErrorBanner = () => {};

    const mod = await import('panel:signoff');
    ({ state, Router, AppStore, Bus } = mod);

    // Register lightweight physics/review targets so Jump navigation works cleanly.
    Router.register('physics', { title: '物理', render() {} });
    Router.register('review', { title: '审查', render() {} });

    state.boardToken = 'board-token-A';
    state.filename = 'demo.epcb2';
    state.vcs.boardPath = '/work/demo.epcb2';
    state.vcs.ciTarget = 'pr-fast';
    state.vcs.ciBusy = false;
    state.vcs.ciProgress = null;
    state.vcs.ciReport = null;
    AppStore.selection = null;

    // Mirror shell_chrome.js select/context -> renderInspector wiring
    Bus.on('select', () => Router.renderInspector());
    Bus.on('context', () => Router.renderInspector());

    Router.navigate('signoff');
  });

  it('patches 20 consecutive ci-progress ticks up to 300 findings with zero panel.innerHTML sets, constant listeners, and zero scrollTop reflows', () => {
    const panel = document.getElementById('wsPanelSignoff');
    const inspectorBody = document.getElementById('edsInspectorBody');

    let panelListenerAdds = 0;
    const origPanelAdd = panel.addEventListener.bind(panel);
    vi.spyOn(panel, 'addEventListener').mockImplementation((...args) => {
      panelListenerAdds += 1;
      return origPanelAdd(...args);
    });

    // Start CI run
    state.vcs.ciBusy = true;
    state.vcs.ciProgress = {
      state: 'running',
      percent: 5,
      completed_stages: 0,
      total_stages: 5,
      current_stage_id: 'S0:integrity',
      elapsed_ms: 500,
      eta_ms: 10000,
      current_detail_zh: '正在校验板文件完整性',
      partial_stages: [],
      partial_findings: [],
      partial_metrics: {},
    };
    Bus.emit('vcs:updated', { reason: 'ci-start' });

    // First live progress frame with partial_stages mounts the live shell once
    const initialFindings = Array.from({ length: 100 }, (_, i) =>
      makeFinding(i, 'S4:constraints', i % 3 === 0 ? 'error' : 'warn'));
    state.vcs.ciProgress = {
      state: 'running',
      percent: 20,
      completed_stages: 1,
      total_stages: 5,
      current_stage_id: 'S1:bom_netlist',
      elapsed_ms: 1200,
      eta_ms: 9000,
      current_detail_zh: '正在执行物料审核',
      partial_stages: makeLiveStages(1),
      partial_findings: initialFindings,
      partial_metrics: { components: 42 },
    };
    Bus.emit('vcs:updated', { reason: 'ci-progress' });

    expect(panel.querySelectorAll('.so-finding-row').length).toBe(100);
    const firstRowRef = panel.querySelector('.so-finding-row');
    const s0CardRef = panel.querySelector('.eds-stage-card[data-stage-id="S0:integrity"]');
    const soRoot = panel.querySelector('.so-root');

    // Now spy on panel.innerHTML, descendant addEventListener, and scrollTop for steady-state ticks
    const innerSpy = spyInnerHTMLSets(panel);
    const panelScrollSpy = spyScrollTopAccess(panel);
    const rootScrollSpy = spyScrollTopAccess(soRoot);
    const insScrollSpy = spyScrollTopAccess(inspectorBody);
    const listenersBeforeTicks = panelListenerAdds;

    let descendantListenerAdds = 0;
    const origElemAdd = Element.prototype.addEventListener;
    const elemAddSpy = vi.spyOn(Element.prototype, 'addEventListener').mockImplementation(function (...args) {
      if (this !== panel && panel.contains(this)) {
        descendantListenerAdds += 1;
      }
      return origElemAdd.apply(this, args);
    });

    try {
      for (let tick = 1; tick <= 20; tick += 1) {
        const count = 100 + tick * 10; // scales from 110 up to 300 findings
        const completed = tick < 6 ? 1 : (tick < 12 ? 2 : (tick < 16 ? 3 : 4));
        const findings = Array.from({ length: count }, (_, i) =>
          makeFinding(i, i < 200 ? 'S4:constraints' : 'S3:physics', i % 3 === 0 ? 'error' : 'warn'));
        state.vcs.ciProgress = {
          state: 'running',
          percent: Math.min(98, 20 + tick * 4),
          completed_stages: completed,
          total_stages: 5,
          current_stage_id: completed >= 4 ? 'S4:constraints' : 'S3:physics',
          elapsed_ms: 1200 + tick * 350,
          eta_ms: Math.max(1000, 9000 - tick * 350),
          current_detail_zh: `正在分析批次 #${tick}`,
          partial_stages: makeLiveStages(completed),
          partial_findings: findings,
          partial_metrics: tick >= 12
            ? { components: 42, worst_ir_drop_mv: 18.5 + tick * 0.1 }
            : { components: 42 },
        };
        Bus.emit('vcs:updated', { reason: 'ci-progress' });
        Bus.emit('context', AppStore.get());
      }
    } finally {
      elemAddSpy.mockRestore();
      innerSpy.restore();
      panelScrollSpy.restore();
      rootScrollSpy.restore();
      insScrollSpy.restore();
    }

    // Acceptance Criterion 1: zero panel.innerHTML reassignments across 20 ticks
    expect(innerSpy.count).toBe(0);
    // Acceptance Criterion 2: constant listener bindings on panel and zero per-row/per-card listeners
    expect(panelListenerAdds).toBe(listenersBeforeTicks);
    expect(panelListenerAdds).toBeLessThanOrEqual(2);
    expect(descendantListenerAdds).toBe(0);
    // Acceptance Criterion 5: zero scrollTop read/write cycles
    expect(panelScrollSpy.reads).toBe(0);
    expect(panelScrollSpy.writes).toBe(0);
    expect(rootScrollSpy.reads).toBe(0);
    expect(rootScrollSpy.writes).toBe(0);
    expect(insScrollSpy.reads).toBe(0);
    expect(insScrollSpy.writes).toBe(0);

    // Verify DOM state updated accurately in place
    expect(panel.querySelectorAll('.so-finding-row').length).toBe(300);
    expect(panel.querySelector('.so-finding-row')).toBe(firstRowRef);
    expect(panel.querySelector('.eds-stage-card[data-stage-id="S0:integrity"]')).toBe(s0CardRef);
    expect(panel.querySelector('#soProgressPct').textContent).toBe('4/5 · 98%');
    expect(panel.querySelector('#soProgressFill').style.width).toBe('98%');
    expect(panel.querySelector('#soProgressDetail').textContent).toBe('正在分析批次 #20');
    expect(panel.querySelector('[data-so-section="metrics"]').textContent).toContain('20.5');
    const lastRow = panel.querySelectorAll('.so-finding-row')[299];
    expect(lastRow.textContent).toContain('NET_299');
    expect(lastRow.textContent).toContain('U299');
  });

  it('preserves scroll position, selection, inspector details, and delegated interactions across ci-progress ticks', () => {
    const panel = document.getElementById('wsPanelSignoff');
    const inspectorBody = document.getElementById('edsInspectorBody');

    state.vcs.ciBusy = true;
    const baseFindings = Array.from({ length: 60 }, (_, i) => makeFinding(i, 'S4:constraints', 'error'));
    state.vcs.ciProgress = {
      state: 'running',
      percent: 30,
      completed_stages: 2,
      total_stages: 5,
      current_stage_id: 'S3:physics',
      elapsed_ms: 2000,
      eta_ms: 6000,
      current_detail_zh: '物理求解中',
      partial_stages: makeLiveStages(2),
      partial_findings: baseFindings,
      partial_metrics: { components: 42 },
    };
    Bus.emit('vcs:updated', { reason: 'ci-start' });
    Bus.emit('vcs:updated', { reason: 'ci-progress' });

    const soRoot = panel.querySelector('.so-root');
    soRoot.scrollTop = 420;

    // Click finding #5 to select it
    const row5 = panel.querySelectorAll('.so-finding-row')[5];
    const fid5 = row5.getAttribute('data-fid');
    row5.click();
    expect(row5.classList.contains('selected')).toBe(true);
    expect(AppStore.selection?.id).toBe(fid5);
    const oldSelectedItemRef = AppStore.selection.item;

    // Expand a <details> disclosure inside inspector and scroll inspector
    const details = inspectorBody.querySelectorAll('details');
    expect(details.length).toBeGreaterThan(0);
    const techDetails = details[details.length - 1];
    techDetails.open = true;
    inspectorBody.scrollTop = 180;

    const insInnerSpy = spyInnerHTMLSets(inspectorBody);
    const insScrollSpy = spyScrollTopAccess(inspectorBody);
    insScrollSpy.setSilent(180);

    // Emit 5 ci-progress ticks with fresh cloned finding objects + 10 newly appended findings
    for (let tick = 1; tick <= 5; tick += 1) {
      const nextFindings = Array.from({ length: 60 + tick * 2 }, (_, i) =>
        makeFinding(i, 'S4:constraints', 'error'));
      state.vcs.ciProgress = {
        state: 'running',
        percent: 30 + tick * 10,
        completed_stages: 2,
        total_stages: 5,
        current_stage_id: 'S3:physics',
        elapsed_ms: 2000 + tick * 350,
        eta_ms: 6000 - tick * 350,
        current_detail_zh: `求解迭代 ${tick}`,
        partial_stages: makeLiveStages(2),
        partial_findings: nextFindings,
        partial_metrics: { components: 42 },
      };
      Bus.emit('vcs:updated', { reason: 'ci-progress' });
      Bus.emit('context', AppStore.get());
    }

    // Inspector DOM was never replaced, <details> stayed open, scroll stayed at 180, no forced layout
    expect(insInnerSpy.count).toBe(0);
    expect(insScrollSpy.reads).toBe(0);
    expect(insScrollSpy.writes).toBe(0);
    expect(techDetails.open).toBe(true);
    expect(insScrollSpy.getSilent()).toBe(180);
    expect(soRoot.scrollTop).toBe(420);
    expect(row5.classList.contains('selected')).toBe(true);
    // Selection item was rebound to the latest poll frame's object reference
    expect(AppStore.selection.item).not.toBe(oldSelectedItemRef);
    expect(AppStore.selection.item.net).toBe('NET_5');

    insInnerSpy.restore();
    insScrollSpy.restore();

    // Verify delegated keyboard selection (Enter) on a newly appended row (#68)
    const row68 = panel.querySelectorAll('.so-finding-row')[68];
    const fid68 = row68.getAttribute('data-fid');
    row68.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    expect(AppStore.selection?.id).toBe(fid68);
    expect(row68.classList.contains('selected')).toBe(true);
    expect(row5.classList.contains('selected')).toBe(false);

    // Verify delegated Locate button on a newly appended row
    const locateBtn = row68.querySelector('.so-locate-btn');
    locateBtn.click();
    expect(locateCalls.length).toBe(1);
    expect(locateCalls[0].item.net).toBe('NET_68');
    expect(locateCalls[0].item.x_mm).toBe(27);

    // Verify delegated Jump button navigates to review workspace
    const jumpBtn = row68.querySelector('.so-jump-btn');
    jumpBtn.click();
    expect(Router.current()).toBe('review');
  });

  it('falls back to a clean full render on completion and boardToken switch with zero stale findings', () => {
    const panel = document.getElementById('wsPanelSignoff');

    // Start live run on board A
    state.boardToken = 'board-token-A';
    state.vcs.ciBusy = true;
    state.vcs.ciProgress = {
      state: 'running',
      percent: 40,
      completed_stages: 2,
      total_stages: 5,
      current_stage_id: 'S3:physics',
      elapsed_ms: 1500,
      eta_ms: 4000,
      current_detail_zh: 'Board A 物理签核',
      partial_stages: makeLiveStages(2),
      partial_findings: [
        { ...makeFinding(1, 'S4:constraints', 'error'), net: 'BOARD_A_ONLY_NET' },
      ],
      partial_metrics: { components: 10 },
    };
    Bus.emit('vcs:updated', { reason: 'ci-start' });
    Bus.emit('vcs:updated', { reason: 'ci-progress' });
    expect(panel.textContent).toContain('BOARD_A_ONLY_NET');

    // Switch boardToken to board B -> context event resets caches, next ci-progress does clean full render
    const innerSpy = spyInnerHTMLSets(panel);
    state.boardToken = 'board-token-B';
    Bus.emit('context', AppStore.get());
    state.vcs.ciProgress = {
      state: 'running',
      percent: 25,
      completed_stages: 1,
      total_stages: 5,
      current_stage_id: 'S1:bom_netlist',
      elapsed_ms: 800,
      eta_ms: 5000,
      current_detail_zh: 'Board B 检查中',
      partial_stages: makeLiveStages(1),
      partial_findings: [
        { ...makeFinding(2, 'S4:constraints', 'warn'), net: 'BOARD_B_FRESH_NET' },
      ],
      partial_metrics: { components: 99 },
    };
    Bus.emit('vcs:updated', { reason: 'ci-progress' });
    expect(innerSpy.count).toBeGreaterThan(0);
    expect(panel.textContent).toContain('BOARD_B_FRESH_NET');
    expect(panel.textContent).not.toContain('BOARD_A_ONLY_NET');

    // Transition from live progress to completed report (rep._live === false)
    innerSpy.reset();
    state.vcs.ciBusy = false;
    state.vcs.ciProgress = null;
    state.vcs.ciReport = {
      target: 'pr-fast',
      status: 'pass',
      duration_ms: 3200,
      stages: makeLiveStages(5).map((s) => ({ ...s, status: 'pass', executed: true })),
      findings: [],
      waived_findings: [],
      metrics: { components: 99 },
      signoff: { level: 'full', blocking_count: 0 },
    };
    Bus.emit('vcs:updated', { reason: 'ci-done' });

    expect(innerSpy.count).toBe(1);
    expect(panel.querySelector('#soLiveProgress')).toBeNull();
    expect(panel.querySelector('.so-verdict-banner')).not.toBeNull();
    expect(panel.textContent).not.toContain('BOARD_B_FRESH_NET');
    expect(panel.textContent).not.toContain('BOARD_A_ONLY_NET');
    innerSpy.restore();
  });

  it('keeps #btnSoCancelCi enabled from ci-start through first-stage patches, preserves focus across re-renders, and cancels pre-job runs', async () => {
    const panel = document.getElementById('wsPanelSignoff');
    const banners = [];
    globalThis.showBanner = (msg, level) => banners.push({ msg, level });

    const priorReport = {
      target: 'pr-fast',
      status: 'pass',
      duration_ms: 900,
      stages: makeLiveStages(5).map((s) => ({ ...s, status: 'pass', executed: true })),
      findings: [],
      waived_findings: [],
      metrics: { components: 12 },
      signoff: { level: 'full', blocking_count: 0 },
    };
    state.vcs.ciReport = priorReport;

    // 1. Start CI run before job_id arrives (ciJobId is null)
    state.vcs.ciBusy = true;
    state.vcs.ciJobId = null;
    state.vcs.ciProgress = {
      state: 'running',
      percent: 0,
      completed_stages: 0,
      total_stages: 1,
      current_stage_id: 'S0:integrity',
      elapsed_ms: 100,
      eta_ms: null,
      current_detail_zh: '正在启动签核任务',
      partial_stages: [],
      partial_findings: [],
      partial_metrics: {},
    };
    Bus.emit('vcs:updated', { reason: 'ci-start' });

    const cancelBtn = panel.querySelector('#btnSoCancelCi');
    expect(cancelBtn).not.toBeNull();
    expect(cancelBtn.disabled).toBe(false);
    expect(cancelBtn.getAttribute('data-so-cancel-ci')).toBe('');

    // Focus the cancel button before patching / re-rendering
    cancelBtn.focus();
    expect(document.activeElement).toBe(cancelBtn);

    // 2. First-stage / single-stage rerun ci-progress tick with job_id but no partial_stages
    const innerSpy = spyInnerHTMLSets(panel);
    state.vcs.ciJobId = 'job-stage1-42';
    state.vcs.ciProgress = {
      ...state.vcs.ciProgress,
      percent: 35,
      elapsed_ms: 800,
      current_detail_zh: '正在执行阶段 1',
    };
    Bus.emit('vcs:updated', { reason: 'ci-progress' });

    expect(innerSpy.count).toBe(0);
    expect(panel.querySelector('#btnSoCancelCi')).toBe(cancelBtn);
    expect(cancelBtn.disabled).toBe(false);
    expect(cancelBtn.getAttribute('data-so-cancel-ci')).toBe('job-stage1-42');
    expect(document.activeElement).toBe(cancelBtn);
    innerSpy.restore();

    // 3. Transition from loading banner to live report preserves focus on #btnSoCancelCi
    state.vcs.ciProgress = {
      ...state.vcs.ciProgress,
      percent: 55,
      completed_stages: 1,
      total_stages: 5,
      current_stage_id: 'S1:bom_netlist',
      partial_stages: makeLiveStages(1),
      partial_findings: [makeFinding(0, 'S4:constraints', 'warn')],
    };
    Bus.emit('vcs:updated', { reason: 'ci-progress' });

    const liveCancelBtn = panel.querySelector('#btnSoCancelCi');
    expect(liveCancelBtn).not.toBeNull();
    expect(liveCancelBtn.disabled).toBe(false);
    expect(liveCancelBtn.getAttribute('data-so-cancel-ci')).toBe('job-stage1-42');
    expect(document.activeElement).toBe(liveCancelBtn);

    // 4. Pre-job cancel click (ciJobId === null) still invokes vcsCancelCiPipeline() and unlocks UI
    state.vcs.ciJobId = null;
    state.vcs.ciProgress = {
      state: 'running',
      percent: 0,
      completed_stages: 0,
      total_stages: 5,
      current_stage_id: '',
      elapsed_ms: 50,
      eta_ms: null,
      current_detail_zh: '正在启动签核任务',
      partial_stages: [],
      partial_findings: [],
      partial_metrics: {},
    };
    Bus.emit('vcs:updated', { reason: 'ci-start' });

    const preJobCancelBtn = panel.querySelector('#btnSoCancelCi');
    expect(preJobCancelBtn).not.toBeNull();
    expect(preJobCancelBtn.disabled).toBe(false);
    expect(preJobCancelBtn.getAttribute('data-so-cancel-ci')).toBe('');

    preJobCancelBtn.click();
    await new Promise((r) => setTimeout(r, 10));

    expect(state.vcs.ciBusy).toBe(false);
    expect(state.vcs.ciJobId).toBeNull();
    expect(state.vcs.ciReport).toBe(priorReport);
    expect(panel.querySelector('#soLiveProgress')).toBeNull();
    expect(panel.querySelector('.so-verdict-banner')).not.toBeNull();
    expect(banners.some((b) => b.level === 'info' && b.msg.includes('取消'))).toBe(true);
  });
});
