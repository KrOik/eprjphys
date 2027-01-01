import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  state,
  AppStore,
  EDS,
  Router,
  PhysicsExport,
  WsAnalytics,
  mocks,
} from 'panel:analytics';

function seedAnalyticsState(overrides = {}) {
  state.boardToken = 'tok-analytics';
  state.filename = 'eprjphys_demo.epro2';
  state.vcs = {
    repoRoot: '/tmp/demo-repo',
    initialized: true,
    statusBusy: false,
    headCommit: { commit_id: 'a4f6bb6111111111' },
    commits: [
      { commit_id: 'b1c2d3e000000000', message: 'Initial power layout' },
      { commit_id: 'c2d3e4f000000000', message: 'Widen 3V3 trunk trace' },
      { commit_id: 'a4f6bb6111111111', message: 'Add stitching vias near U1' },
    ],
    tags: [
      { name: 'v0.1', commit_id: 'b1c2d3e000000000' },
    ],
    manifestGates: {
      max_ir_drop_mv: 50,
      max_temp_rise_c: 25,
    },
    ledger: [
      {
        commit_id: 'b1c2d3e000000000',
        branch: 'main',
        status: 'warn',
        scope: 'board',
        conditions_hash: '9f3a1c00aa',
        timestamp_utc: '2026-12-27T10:15:00Z',
        metrics: {
          worst_ir_drop_mv: 29.65,
          worst_temp_rise_c: 2.1,
          components: 35,
        },
      },
      {
        commit_id: 'c2d3e4f000000000',
        branch: 'main',
        status: 'pass',
        scope: 'board',
        conditions_hash: '9f3a1c00aa',
        timestamp_utc: '2026-12-28T14:22:00Z',
        metrics: {
          worst_ir_drop_mv: 14.2,
          worst_temp_rise_c: 1.4,
          components: 35,
        },
      },
      {
        commit_id: 'a4f6bb6111111111',
        branch: 'main',
        status: 'pass',
        scope: 'board',
        conditions_hash: '9f3a1c00aa',
        timestamp_utc: '2026-12-29T09:05:00Z',
        metrics: {
          worst_ir_drop_mv: 9.3,
          worst_temp_rise_c: 0.38,
          components: 35,
        },
      },
    ],
    ...overrides,
  };
}

function setupAnalyticsDom() {
  document.body.innerHTML = `
    <div id="wsPanelAnalytics"></div>
    <div id="edsSecActions"></div>
    <div id="edsInspectorTitle"></div>
    <div id="edsInspectorBody"></div>
  `;
  return {
    panel: document.getElementById('wsPanelAnalytics'),
    secSlot: document.getElementById('edsSecActions'),
    inspectorBody: document.getElementById('edsInspectorBody'),
  };
}

describe('Analytics trend point drilldown and chart export', () => {
  let showBannerSpy;
  let refreshSpy;
  let navigateSpy;

  beforeEach(() => {
    document.body.innerHTML = '';
    showBannerSpy = vi.fn();
    vi.stubGlobal('showBanner', showBannerSpy);
    vi.stubGlobal('hideBanner', vi.fn());
    vi.stubGlobal('vcsRefreshAll', vi.fn());
    vi.stubGlobal('BUILT_IN_METRIC_CATALOG', {
      metrics: {
        worst_ir_drop_mv: {
          label_zh: '最大压降',
          unit: 'mV',
          digits: 2,
          polarity: 'lower_better',
          condition_sensitive: true,
        },
        worst_temp_rise_c: {
          label_zh: '最大温升 ΔT',
          unit: 'K',
          digits: 2,
          polarity: 'lower_better',
          condition_sensitive: true,
        },
        components: {
          label_zh: '元件数',
          unit: '',
          digits: 0,
          polarity: 'neutral',
          condition_sensitive: false,
        },
      },
      aliases: {},
    });
    mocks.downloadTextBlob = vi.fn();
    AppStore.select(null);
    seedAnalyticsState();
    refreshSpy = vi.spyOn(Router, 'refreshActive').mockImplementation(() => {
      const panel = document.getElementById('wsPanelAnalytics');
      if (panel) WsAnalytics.render(panel, { project: { connected: true } });
    });
    navigateSpy = vi.spyOn(Router, 'navigate').mockImplementation(() => {});
  });

  it('emits dot metadata, focus/a11y attributes, crosshair, and active state in EDS.TrendChart', () => {
    const html = EDS.TrendChart({
      metricKey: 'worst_ir_drop_mv',
      title: '最大压降',
      unit: 'mV',
      digits: 2,
      headSha: 'a4f6bb6111111111',
      selectedRowKey: 'c2d3e4f000000000::9f3a1c00aa::1',
      series: [
        { value: 29.65, label: 'v0.1', tag: 'v0.1', sha: 'b1c2d3e000000000', rowKey: 'b1c2d3e000000000::9f3a1c00aa::0' },
        { value: 14.2, label: 'c2d3e4f', sha: 'c2d3e4f000000000', rowKey: 'c2d3e4f000000000::9f3a1c00aa::1' },
        { value: 9.3, label: 'a4f6bb6', sha: 'a4f6bb6111111111', rowKey: 'a4f6bb6111111111::9f3a1c00aa::2', isHead: true },
      ],
    });
    const host = document.createElement('div');
    host.innerHTML = html;

    const dots = host.querySelectorAll('.eds-trend-dot');
    expect(dots).toHaveLength(3);
    expect(dots[1].getAttribute('data-point-index')).toBe('1');
    expect(dots[1].getAttribute('data-commit')).toBe('c2d3e4f000000000');
    expect(dots[1].getAttribute('data-row-key')).toBe('c2d3e4f000000000::9f3a1c00aa::1');
    expect(dots[1].getAttribute('tabindex')).toBe('0');
    expect(dots[1].getAttribute('role')).toBe('button');
    expect(dots[1].getAttribute('aria-label')).toContain('最大压降');
    expect(dots[1].getAttribute('aria-label')).toContain('14.20 mV');
    expect(dots[1].classList.contains('is-active')).toBe(true);
    expect(host.querySelector('.eds-trend-dot-halo')).not.toBeNull();

    const crosshair = host.querySelector('.eds-trend-crosshair');
    expect(crosshair).not.toBeNull();
    expect(crosshair.classList.contains('is-active')).toBe(true);
    expect(crosshair.getAttribute('visibility')).toBeNull();
    expect(crosshair.getAttribute('x1')).toBe(dots[1].getAttribute('cx'));
  });

  it('inlines computed SVG presentation styles in PhysicsExport.serializeStandaloneSvg and supports custom chart labels + PNG fallback', async () => {
    const style = document.createElement('style');
    style.textContent = `
      .eds-trend-line { fill: none; stroke: rgb(139, 195, 74); stroke-width: 2px; }
      .eds-trend-threshold { stroke: rgb(212, 155, 39); stroke-dasharray: 4 3; stroke-width: 1.25px; }
      .eds-trend-tick { fill: rgb(153, 153, 153); font-family: monospace; font-size: 11px; font-weight: 600; }
    `;
    document.head.appendChild(style);

    const wrap = document.createElement('div');
    wrap.innerHTML = EDS.TrendChart({
      metricKey: 'worst_ir_drop_mv',
      title: '最大压降',
      unit: 'mV',
      digits: 2,
      threshold: 50,
      series: [
        { value: 29.65, label: 'b1c2d3e', sha: 'b1c2d3e000000000', rowKey: 'r0' },
        { value: 9.3, label: 'a4f6bb6', sha: 'a4f6bb6111111111', rowKey: 'r1', isHead: true },
      ],
    });
    document.body.appendChild(wrap);
    const svgEl = wrap.querySelector('svg.eds-trend-svg');

    const ser = PhysicsExport.serializeStandaloneSvg(svgEl);
    expect(ser).not.toBeNull();
    expect(ser.svg).toContain('xmlns="http://www.w3.org/2000/svg"');
    expect(ser.svg).toContain('stroke="rgb(139, 195, 74)"');
    expect(ser.svg).toContain('stroke-dasharray="4 3"');
    expect(ser.svg).toContain('font-family="monospace"');
    expect(ser.svg).toContain('font-size="11px"');
    expect(ser.svg).toContain('font-weight="600"');

    const svgRes = PhysicsExport.exportSvgAsSvg(svgEl, 'eprjphys_trend_worst_ir_drop_mv.svg', null, '最大压降趋势图');
    expect(svgRes.message).toContain('最大压降趋势图');
    expect(mocks.downloadTextBlob).toHaveBeenCalledWith(
      expect.stringContaining('<svg'),
      'eprjphys_trend_worst_ir_drop_mv.svg',
      'image/svg+xml;charset=utf-8'
    );

    // Fallback to SVG when URL.createObjectURL is unavailable (headless/restricted webview)
    const origCreateObjectURL = globalThis.URL.createObjectURL;
    globalThis.URL.createObjectURL = undefined;
    try {
      const pngFallback = await PhysicsExport.exportSvgAsPng(svgEl, 'eprjphys_trend_worst_ir_drop_mv.png', null, '最大压降趋势图');
      expect(pngFallback.filename).toBe('eprjphys_trend_worst_ir_drop_mv.svg');
      expect(mocks.downloadTextBlob.mock.calls.at(-1)[1]).toBe('eprjphys_trend_worst_ir_drop_mv.svg');
    } finally {
      globalThis.URL.createObjectURL = origCreateObjectURL;
    }
  });

  it('opens hover/focus popover with rich metadata and wires click/keyboard drilldown actions with stopPropagation', () => {
    const { panel } = setupAnalyticsDom();
    WsAnalytics.render(panel, { project: { connected: true } });

    const card = panel.querySelector('.wsa-chart-wrap[data-metric-key="worst_ir_drop_mv"]');
    const cardClickSpy = vi.fn();
    card.addEventListener('click', cardClickSpy);

    const middleDot = card.querySelector('.eds-trend-dot[data-point-index="1"]');
    expect(middleDot).not.toBeNull();

    // Hover opens popover with commit, branch, value, delta, timestamp, and conditions_hash
    middleDot.dispatchEvent(new window.MouseEvent('mouseenter', { bubbles: false }));
    const popover = panel.querySelector('#wsaPointPopover');
    expect(popover.hidden).toBe(false);
    expect(popover.textContent).toContain('c2d3e4f');
    expect(popover.textContent).toContain('main');
    expect(popover.textContent).toContain('14.20 mV');
    const expectedDt = new Date('2026-12-28T14:22:00Z');
    const pad2 = (n) => String(n).padStart(2, '0');
    const expectedTs = `${pad2(expectedDt.getMonth() + 1)}-${pad2(expectedDt.getDate())} ${pad2(expectedDt.getHours())}:${pad2(expectedDt.getMinutes())}`;
    expect(popover.textContent).toContain(expectedTs);
    expect(popover.textContent).toContain('9f3a1c00');

    // Click dot stops propagation to card and pins popover
    middleDot.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
    expect(cardClickSpy).not.toHaveBeenCalled();

    const pinnedPopover = panel.querySelector('#wsaPointPopover');
    expect(pinnedPopover.hidden).toBe(false);

    // 设为基线 A
    const btnSetA = pinnedPopover.querySelector('[data-pop-action="set-a"]');
    btnSetA.click();
    expect(panel.querySelector('#wsaRevA').value).toBe('c2d3e4f000000000::9f3a1c00aa::1');

    // Re-open via keyboard Enter on HEAD dot and test 设为目标 B + 与上一版 2D 对比 + 在版本中查看
    const headDot = panel.querySelector('.wsa-chart-wrap[data-metric-key="worst_ir_drop_mv"] .eds-trend-dot[data-point-index="2"]');
    headDot.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
    const pop2 = panel.querySelector('#wsaPointPopover');
    expect(pop2.hidden).toBe(false);

    pop2.querySelector('[data-pop-action="diff-prev"]').click();
    expect(navigateSpy).toHaveBeenCalledWith('review', {
      baseRef: 'c2d3e4f000000000',
      headRef: 'a4f6bb6111111111',
    });

    // Re-open and click 在版本中查看
    const midDot2 = panel.querySelector('.wsa-chart-wrap[data-metric-key="worst_ir_drop_mv"] .eds-trend-dot[data-point-index="1"]');
    midDot2.dispatchEvent(new window.MouseEvent('click', { bubbles: true, cancelable: true }));
    panel.querySelector('#wsaPointPopover [data-pop-action="versions"]').click();
    expect(AppStore.selection).toMatchObject({
      ws: 'versions',
      kind: 'commit',
      id: 'c2d3e4f000000000',
    });
    expect(navigateSpy).toHaveBeenCalledWith('versions');
  });

  it('disables 2D diff on oldest/same-commit samples and disables Versions drilldown on synthetic run-N rows', () => {
    seedAnalyticsState({
      commits: [{ commit_id: 'b1c2d3e000000000', message: 'Base' }],
      ledger: [
        {
          commit_id: 'b1c2d3e000000000',
          branch: 'main',
          scope: 'board',
          conditions_hash: 'aaa',
          timestamp_utc: '2026-12-27T10:00:00Z',
          metrics: { worst_ir_drop_mv: 20 },
        },
        {
          commit_id: 'b1c2d3e000000000',
          branch: 'main',
          scope: 'board',
          conditions_hash: 'aaa',
          timestamp_utc: '2026-12-27T11:00:00Z',
          metrics: { worst_ir_drop_mv: 18 },
        },
        {
          branch: 'main',
          scope: 'board',
          conditions_hash: 'aaa',
          timestamp_utc: '2026-12-27T12:00:00Z',
          metrics: { worst_ir_drop_mv: 15 },
        },
      ],
    });
    const { panel } = setupAnalyticsDom();
    WsAnalytics.render(panel, { project: { connected: true } });

    // Uncheck mergeByRevision so duplicate commit row stays visible
    const chk = panel.querySelector('#chkWsaMergeRev');
    chk.checked = false;
    chk.dispatchEvent(new window.Event('change', { bubbles: true }));

    // 1. Oldest sample: 与上一版 2D 对比 disabled, 在版本中查看 enabled
    const dot0 = panel.querySelector('.wsa-chart-wrap[data-metric-key="worst_ir_drop_mv"] .eds-trend-dot[data-point-index="0"]');
    dot0.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
    expect(panel.querySelector('#wsaPointPopover [data-pop-action="diff-prev"]').disabled).toBe(true);
    expect(panel.querySelector('#wsaPointPopover [data-pop-action="versions"]').disabled).toBe(false);

    // 2. Same commit as previous: 与上一版 2D 对比 disabled
    const dot1 = panel.querySelector('.wsa-chart-wrap[data-metric-key="worst_ir_drop_mv"] .eds-trend-dot[data-point-index="1"]');
    dot1.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
    expect(panel.querySelector('#wsaPointPopover [data-pop-action="diff-prev"]').disabled).toBe(true);

    // 3. Synthetic run-3 row: 在版本中查看 disabled, 与上一版 2D 对比 disabled
    const dot2 = panel.querySelector('.wsa-chart-wrap[data-metric-key="worst_ir_drop_mv"] .eds-trend-dot[data-point-index="2"]');
    expect(dot2.getAttribute('data-commit')).toBe('run-3');
    dot2.dispatchEvent(new window.MouseEvent('click', { bubbles: true }));
    expect(panel.querySelector('#wsaPointPopover [data-pop-action="versions"]').disabled).toBe(true);
    expect(panel.querySelector('#wsaPointPopover [data-pop-action="diff-prev"]').disabled).toBe(true);

    // Re-check mergeByRevision to restore default module state
    const chk2 = panel.querySelector('#chkWsaMergeRev');
    chk2.checked = true;
    chk2.dispatchEvent(new window.Event('change', { bubbles: true }));
  });

  it('wires inspector revision rows via bindInspector for Versions and A/B comparison actions', () => {
    const { panel, inspectorBody } = setupAnalyticsDom();
    WsAnalytics.render(panel, { project: { connected: true } });

    const sel = { ws: 'analytics', kind: 'metric', id: 'worst_ir_drop_mv', label: '最大压降' };
    inspectorBody.innerHTML = WsAnalytics.renderInspector(sel);
    WsAnalytics.bindInspector(inspectorBody, sel);

    const rows = inspectorBody.querySelectorAll('.wsa-ins-rev-row[data-row-key]');
    expect(rows).toHaveLength(3);

    // Row 1 (descending order) is c2d3e4f
    const midRow = rows[1];
    expect(midRow.getAttribute('data-commit')).toBe('c2d3e4f000000000');

    midRow.querySelector('[data-ins-action="set-b"]').click();
    expect(panel.querySelector('#wsaRevB').value).toBe('c2d3e4f000000000::9f3a1c00aa::1');

    midRow.querySelector('[data-ins-action="versions"]').click();
    expect(AppStore.selection).toMatchObject({
      ws: 'versions',
      kind: 'commit',
      id: 'c2d3e4f000000000',
    });
    expect(navigateSpy).toHaveBeenCalledWith('versions');
  });

  it('wires per-card and toolbar SVG/PNG export buttons with stopPropagation', () => {
    const { panel, secSlot } = setupAnalyticsDom();
    WsAnalytics.render(panel, { project: { connected: true } });
    WsAnalytics.renderSecondaryActions(secSlot, { project: { connected: true } });

    // Per-card SVG export button stops propagation and exports matching metric filename
    const tempCard = panel.querySelector('.wsa-chart-wrap[data-metric-key="worst_temp_rise_c"]');
    const cardClickSpy = vi.fn();
    tempCard.addEventListener('click', cardClickSpy);

    const cardSvgBtn = tempCard.querySelector('.wsa-chart-export-btn[data-export-format="svg"]');
    cardSvgBtn.click();
    expect(cardClickSpy).not.toHaveBeenCalled();
    expect(mocks.downloadTextBlob).toHaveBeenCalledWith(
      expect.stringContaining('<svg'),
      'eprjphys_trend_worst_temp_rise_c.svg',
      'image/svg+xml;charset=utf-8'
    );

    // Toolbar buttons include 刷新, 导出 CSV, 导出 SVG, 导出 PNG
    const toolbarBtns = Array.from(secSlot.querySelectorAll('button')).map((b) => b.textContent);
    expect(toolbarBtns).toEqual(['刷新', '导出 CSV', '导出 SVG', '导出 PNG']);

    const exportPngSpy = vi.spyOn(PhysicsExport, 'exportSvgAsPng').mockResolvedValue({
      filename: 'eprjphys_trend_worst_ir_drop_mv.png',
    });
    secSlot.querySelectorAll('button')[3].click();
    expect(exportPngSpy).toHaveBeenCalledWith(
      expect.any(Object),
      'eprjphys_trend_worst_ir_drop_mv.png',
      null,
      expect.stringContaining('趋势图')
    );

    expect(refreshSpy).toBeDefined();
  });
});
