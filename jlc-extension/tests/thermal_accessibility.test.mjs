import { readFileSync } from 'node:fs';
import path from 'node:path';
import { describe, expect, test, vi } from 'vitest';
import { ThermalStudy, SeriesStyles, state } from 'panel:thermal';
import {
  getPcbCanvasEngine,
  createThermalCanvas,
} from 'panel:thermal-canvas';
import panelHtml from '../iframe/src/html/physics_thermal.html?raw';

const thermalCss = readFileSync(path.resolve(process.cwd(), 'iframe/src/css/physics_thermal.css'), 'utf8');

const find = selector => document.querySelector(selector);

function makeMultiDeviceTransientResponse(boardToken, req) {
  const snaps = [
    {
      time_s: 0.0,
      peak_temp_c: 25.0,
      min_temp_c: 25.0,
      mean_temp_c: 25.0,
      total_power_w: 0.0,
      fields: [{ layer: 'Top', temp_c: [25.0, 25.0, 25.0, 25.0] }],
    },
    {
      time_s: 0.04,
      peak_temp_c: 54.0,
      min_temp_c: 25.5,
      mean_temp_c: 36.0,
      total_power_w: 2.5,
      fields: [{ layer: 'Top', temp_c: [26.0, 44.0, 54.0, 31.0] }],
    },
    {
      time_s: 0.08,
      peak_temp_c: 72.5,
      min_temp_c: 26.2,
      mean_temp_c: 44.0,
      total_power_w: 2.5,
      fields: [{ layer: 'Top', temp_c: [27.0, 58.0, 72.5, 36.0] }],
    },
    {
      time_s: 0.14,
      peak_temp_c: 61.0,
      min_temp_c: 26.4,
      mean_temp_c: 39.0,
      total_power_w: 0.0,
      fields: [{ layer: 'Top', temp_c: [27.0, 48.0, 61.0, 33.0] }],
    },
    {
      time_s: 0.2,
      peak_temp_c: 46.2,
      min_temp_c: 26.5,
      mean_temp_c: 34.5,
      total_power_w: 0.0,
      fields: [{ layer: 'Top', temp_c: [27.0, 39.0, 46.2, 31.0] }],
    },
  ];
  return {
    ok: true,
    board_token: boardToken,
    mode: 'transient',
    ambient_temp_c: req.ambient_temp_c,
    dx_mm: req.dx_mm,
    nx: 2,
    ny: 2,
    origin_mm: [0, 0],
    peak_temp_c: 72.5,
    min_temp_c: 25.0,
    boundary_converged: true,
    feedback_converged: true,
    heat_balance_error_w: 1e-6,
    heat_balance_ok: true,
    total_thermal_power_w: 2.5,
    thermal_stage: 'full',
    resistance_pending: false,
    fields: snaps[4].fields,
    devices: [
      {
        refdes: 'U1',
        power_w: 1.5,
        board_temp_c: 72.5,
        junction_temp_c: 130.0,
        tj_max_c: 125.0,
        margin_c: -5.0,
        over_temp: true,
        t_reach_tj_max_s: 0.06,
        rating_violations: ['结温超限'],
        review_reasons: [],
      },
      {
        refdes: 'Q1',
        power_w: 1.0,
        board_temp_c: 64.0,
        junction_temp_c: 102.0,
        tj_max_c: 150.0,
        margin_c: 48.0,
        over_temp: false,
        rating_violations: [],
        review_reasons: [],
      },
    ],
    transient: {
      duration_s: 0.2,
      n_steps: 40,
      time_grid_mode: 'piecewise_uniform',
      initial_state: 'ambient',
      times_s: [0.0, 0.04, 0.08, 0.14, 0.2],
      peak_temp_c: [25.0, 54.0, 72.5, 61.0, 46.2],
      device_junction_temps_c: {
        U1: [25.0, 95.0, 130.0, 92.0, 62.0],
        Q1: [25.0, 70.0, 102.0, 80.0, 55.0],
      },
      device_board_temps_c: {
        U1: [25.0, 54.0, 72.5, 61.0, 46.2],
        Q1: [25.0, 48.0, 64.0, 55.0, 42.0],
      },
      snapshot_scale_min_c: 25.0,
      snapshot_scale_max_c: 72.5,
      snapshots: snaps,
    },
  };
}

async function setupThermalHarness(boardToken) {
  document.body.innerHTML = panelHtml + '<div id="edsApp"></div><input id="railSelect" value="VCC">' +
    '<input id="inputCurrent" value="5"><input id="inputVoltage" value="5">' +
    '<button id="btnVoltageDrop"></button><button id="btnThermal"></button><button id="btnIntentToggle"></button>';
  Object.assign(state, {
    boardToken,
    boardDirty: false,
    devicePowers: [
      { refdes: 'U1', dissipation_w: '1.5' },
      { refdes: 'Q1', dissipation_w: '1.0' },
    ],
  });
  vi.stubGlobal('Bus', { on: vi.fn() });
  vi.stubGlobal('Router', { current: () => 'physics' });
  vi.stubGlobal('boardSceneKey', v => v);
  const components = [
    { ref: 'U1', value: 'LDO', role: 'ldo', family: 'SOT23' },
    { ref: 'Q1', value: 'MOSFET', role: 'mosfet', family: 'SOIC8' },
  ];
  vi.stubGlobal('ensureBoardScene', async () => ({
    components,
    layers: [{ name: 'Top' }],
    pads: [],
  }));
  vi.stubGlobal('createThermalCanvas', () => ({
    fit: vi.fn(),
    update: vi.fn(),
  }));

  const calls = [];
  vi.stubGlobal('bridgeRequest', async (_, _method, data) => {
    if (data.catalog) return { ok: true, board_token: boardToken, components, packages: [] };
    calls.push(data);
    if (data.mode === 'transient') return makeMultiDeviceTransientResponse(boardToken, data);
    return {
      ok: true,
      board_token: boardToken,
      ambient_temp_c: data.ambient_temp_c,
      dx_mm: data.dx_mm,
      peak_temp_c: 55.0,
      min_temp_c: 25.0,
      boundary_converged: true,
      feedback_converged: true,
      heat_balance_error_w: 0,
      total_thermal_power_w: 2.5,
      fields: [{ layer: 'Top', temp_c: [25, 40, 55, 35] }],
      devices: [
        { refdes: 'U1', power_w: 1.5, board_temp_c: 55.0, junction_temp_c: 80.0, tj_max_c: 125.0, margin_c: 45.0, rating_violations: [], review_reasons: [] },
        { refdes: 'Q1', power_w: 1.0, board_temp_c: 48.0, junction_temp_c: 68.0, tj_max_c: 150.0, margin_c: 82.0, rating_violations: [], review_reasons: [] },
      ],
    };
  });

  ThermalStudy.init();
  find('#btnThermal').click();
  await vi.waitFor(() => expect(calls.length).toBeGreaterThanOrEqual(1));
  return { calls };
}

describe('Shared SeriesStyles helper and thermal accessibility (WCAG 2.2)', () => {
  test('SeriesStyles exposes --series-1..6 tokens, dash patterns, marker shapes, and swatches', () => {
    expect(SeriesStyles.SERIES_TOKENS).toEqual([
      '--series-1', '--series-2', '--series-3', '--series-4', '--series-5', '--series-6',
    ]);
    expect(SeriesStyles.SERIES_DASH).toEqual(['', '6 3', '2 2', '8 3 2 3', '10 3', '4 2 2 2']);
    expect(SeriesStyles.SERIES_MARKERS).toEqual(['circle', 'square', 'diamond', 'triangle', 'circle', 'square']);

    const s1 = SeriesStyles.getStyle(1);
    expect(s1.cssVar).toBe('var(--series-2)');
    expect(s1.dash).toBe('6 3');
    expect(s1.dashArray).toEqual([6, 3]);
    expect(s1.marker).toBe('square');

    const swatch = SeriesStyles.legendSwatchSvg(1, { inlineStyle: true });
    expect(swatch).toContain('aria-hidden="true"');
    expect(swatch).toContain('stroke="var(--series-2)"');
    expect(swatch).toContain('stroke-dasharray="6 3"');
    expect(swatch).toContain('<rect ');
  });

  test('disclosure buttons expose valid aria-controls matching controlled panels and CSS enforces --target-min', () => {
    document.body.innerHTML = panelHtml;
    const expected = [
      ['thMetricsFold', 'thMetrics'],
      ['thSourcesFold', 'thSourcesPanel'],
      ['thSectionToggle', 'thSectionDrawer'],
      ['thInspectorFold', 'thInspectorPanel'],
      ['thFold', 'thTable'],
    ];
    for (const [btnId, panelId] of expected) {
      const btn = document.getElementById(btnId);
      const panelEl = document.getElementById(panelId);
      expect(btn).toBeTruthy();
      expect(panelEl).toBeTruthy();
      expect(btn.getAttribute('aria-controls')).toBe(panelId);
      expect(btn.hasAttribute('aria-expanded')).toBe(true);
    }

    // Verify CSS target size rules for non-.btn controls and .th-pin-del
    expect(thermalCss).toMatch(/#thermalStudy button:not\(\.btn\)\s*\{[^}]*min-width:\s*var\(--target-min\)[^}]*min-height:\s*var\(--target-min\)/);
    expect(thermalCss).toMatch(/#thermalStudy \.th-pin-del\s*\{[^}]*min-width:\s*var\(--target-min\)[^}]*min-height:\s*var\(--target-min\)/);
    expect(thermalCss).toMatch(/\.th-transient-svg:focus-visible\s*\{[^}]*box-shadow:\s*var\(--int-focus-ring\)/);
  });

  test('transient chart uses shared series styles, --verdict-fail-fg on Tj,max, swatches, and focus-preserving keyboard scrubbing', async () => {
    await setupThermalHarness('board-a11y-tr');

    vi.useFakeTimers();
    try {
      find('#thMode').value = 'transient';
      find('#thMode').dispatchEvent(new window.Event('change', { bubbles: true }));
      await vi.advanceTimersByTimeAsync(400);
    } finally {
      vi.useRealTimers();
    }

    const svg = find('#thTable svg.th-transient-svg');
    expect(svg).toBeTruthy();

    // High-contrast Tj,max text uses --verdict-fail-fg
    const tjText = [...svg.querySelectorAll('text')].find(el => el.textContent.includes('Tj,max'));
    expect(tjText).toBeTruthy();
    expect(tjText.getAttribute('fill')).toBe('var(--verdict-fail-fg)');

    // Multi-series curves use --series-1 / --series-2, distinct dash patterns, and markers
    const seriesPaths = [...svg.querySelectorAll('path')].filter(p => (p.getAttribute('stroke') || '').startsWith('var(--series-'));
    expect(seriesPaths).toHaveLength(2);
    expect(seriesPaths[0].getAttribute('stroke')).toBe('var(--series-1)');
    expect(seriesPaths[1].getAttribute('stroke')).toBe('var(--series-2)');
    expect(seriesPaths[1].getAttribute('stroke-dasharray')).toBe('6 3');
    expect(svg.querySelectorAll('rect').length).toBeGreaterThanOrEqual(1);

    // Legend renders matching SVG swatches
    const swatches = [...find('.th-transient-legend').querySelectorAll('svg.th-lg-swatch')];
    expect(swatches.length).toBeGreaterThanOrEqual(3);
    expect(swatches.some(s => s.innerHTML.includes('var(--series-2)') && s.innerHTML.includes('stroke-dasharray="6 3"'))).toBe(true);

    // Slider ARIA attributes on .th-transient-svg
    expect(svg.getAttribute('tabindex')).toBe('0');
    expect(svg.getAttribute('role')).toBe('slider');
    expect(svg.getAttribute('aria-valuemin')).toBe('0');
    expect(svg.getAttribute('aria-valuemax')).toBe('4');
    expect(svg.getAttribute('aria-valuenow')).toBe('4');
    expect(svg.getAttribute('aria-valuetext')).toContain('200.00 ms');

    // Keyboard scrubbing keeps focus on the exact same SVG node and syncs #thScrubRange + cursor line
    svg.focus();
    expect(document.activeElement).toBe(svg);
    const cursorBefore = svg.querySelector('.th-transient-cursor').getAttribute('x1');

    svg.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true }));
    expect(document.activeElement).toBe(svg);
    expect(find('#thTable svg.th-transient-svg')).toBe(svg);
    expect(svg.getAttribute('aria-valuenow')).toBe('3');
    expect(find('#thScrubRange').value).toBe('3');
    expect(svg.querySelector('.th-transient-cursor').getAttribute('x1')).not.toBe(cursorBefore);

    svg.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Home', bubbles: true, cancelable: true }));
    expect(document.activeElement).toBe(svg);
    expect(svg.getAttribute('aria-valuenow')).toBe('0');
    expect(find('#thScrubRange').value).toBe('0');

    svg.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'PageUp', bubbles: true, cancelable: true }));
    expect(document.activeElement).toBe(svg);
    expect(Number(svg.getAttribute('aria-valuenow'))).toBeGreaterThan(0);

    svg.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'PageDown', bubbles: true, cancelable: true }));
    expect(document.activeElement).toBe(svg);
    expect(svg.getAttribute('aria-valuenow')).toBe('0');

    svg.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true, cancelable: true }));
    expect(document.activeElement).toBe(svg);
    expect(svg.getAttribute('aria-valuenow')).toBe('1');
    expect(find('#thScrubRange').value).toBe('1');

    svg.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'End', bubbles: true, cancelable: true }));
    expect(document.activeElement).toBe(svg);
    expect(svg.getAttribute('aria-valuenow')).toBe('4');
    expect(find('#thScrubRange').value).toBe('4');
  });

  test('chassis and edge clamp delete buttons expose descriptive aria-label and aria-hidden glyph', async () => {
    await setupThermalHarness('board-a11y-bc');

    find('#thAddChassis').click();
    find('#thAddClamp').click();

    const chDel = find('[data-del-chassis="0"]');
    const clDel = find('[data-del-clamp="0"]');
    expect(chDel).toBeTruthy();
    expect(clDel).toBeTruthy();
    expect(chDel.getAttribute('aria-label')).toContain('CH1');
    expect(clDel.getAttribute('aria-label')).toContain('#1');
    expect(chDel.querySelector('[aria-hidden="true"]')?.textContent).toBe('×');
    expect(clDel.querySelector('[aria-hidden="true"]')?.textContent).toBe('×');

    // Clicking the inner aria-hidden span still removes the row
    chDel.querySelector('[aria-hidden="true"]').click();
    expect(find('[data-del-chassis="0"]')).toBeNull();
    find('[data-del-clamp="0"] [aria-hidden="true"]').click();
    expect(find('[data-del-clamp="0"]')).toBeNull();
  });

  test('1D cross-section applies shared dash patterns, point markers, and synchronized legend linked via aria-describedby', () => {
    document.body.innerHTML = panelHtml;
    const study = document.getElementById('thermalStudy');
    if (study) study.hidden = false;

    const dashCalls = [];
    const markerDraws = [];
    const noop = () => {};
    const mockCtx = {
      save: noop,
      restore: noop,
      scale: noop,
      beginPath: noop,
      closePath: noop,
      moveTo: noop,
      lineTo: noop,
      arc: () => markerDraws.push('circle'),
      rect: () => markerDraws.push('square'),
      fill: () => markerDraws.push('fill'),
      clip: noop,
      stroke: noop,
      fillRect: noop,
      strokeRect: noop,
      clearRect: noop,
      translate: noop,
      rotate: noop,
      setTransform: noop,
      setLineDash: (arr) => dashCalls.push([...arr]),
      drawImage: noop,
      createImageData: (w, h) => ({ width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }),
      putImageData: noop,
      getImageData: (x, y, w, h) => ({ width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }),
      createLinearGradient: () => ({ addColorStop: noop }),
      measureText: t => ({ width: String(t).length * 6.5 }),
      fillText: noop,
      fillStyle: '',
      strokeStyle: '',
      lineWidth: 1,
      lineCap: 'butt',
      lineJoin: 'miter',
      globalAlpha: 1,
      font: '',
      textAlign: 'left',
      textBaseline: 'alphabetic',
    };

    vi.spyOn(window.HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => mockCtx);
    const canvas = document.getElementById('thCanvas');
    Object.defineProperty(canvas, 'offsetParent', { value: document.body, configurable: true });
    Object.defineProperty(canvas, 'clientWidth', { value: 400, configurable: true });
    Object.defineProperty(canvas, 'clientHeight', { value: 300, configurable: true });
    const rect = { left: 0, top: 0, right: 400, bottom: 300, width: 400, height: 300, x: 0, y: 0, toJSON() {} };
    canvas.getBoundingClientRect = () => rect;
    canvas.parentElement.getBoundingClientRect = () => rect;

    const secCanvas = document.getElementById('thSectionCanvas');
    Object.defineProperty(secCanvas, 'clientWidth', { value: 520, configurable: true });
    Object.defineProperty(secCanvas, 'clientHeight', { value: 148, configurable: true });
    vi.stubGlobal('requestAnimationFrame', fn => { fn(0); return 1; });
    vi.stubGlobal('cancelAnimationFrame', () => {});

    // Verify canvas role and aria-describedby wiring
    expect(secCanvas.getAttribute('role')).toBe('img');
    expect(secCanvas.getAttribute('aria-describedby')).toBe('thSectionLegend');

    const view = createThermalCanvas(() => {}, {});
    const scene = {
      bbox: [0, 0, 20, 20],
      layers: [
        { name: 'TopLayer', layer_id: 1 },
        { name: 'Inner1', layer_id: 3 },
        { name: 'BottomLayer', layer_id: 2 },
      ],
      outline: { exterior: [[0, 0], [20, 0], [20, 20], [0, 20]], cutouts: [] },
      vias: [],
      pads: [],
      traces: [],
      pours: [],
      components: [],
    };
    const res = {
      nx: 20,
      ny: 20,
      dx_mm: 1.0,
      origin_mm: [0, 0],
      layer_names: ['TopLayer', 'Inner1', 'BottomLayer'],
      layer_z_mm: [0.02, 0.8, 1.58],
      fields: [
        { layer: 'TopLayer', z_mm: 0.02, temp_c: new Array(400).fill(65) },
        { layer: 'Inner1', z_mm: 0.8, temp_c: new Array(400).fill(58) },
        { layer: 'BottomLayer', z_mm: 1.58, temp_c: new Array(400).fill(50) },
      ],
      devices: [],
      min_temp_c: 40,
      peak_temp_c: 70,
      solved_ambient_c: 25,
    };
    view.update(scene, res, 0, [], null);
    const engine = getPcbCanvasEngine();
    engine.setProbePoint(2, 10, { layer: 'TopLayer', layerIndex: 0 });
    engine.setProbePoint(18, 10, { layer: 'TopLayer', layerIndex: 0 });
    engine.addProbePin(10, 10, { name: 'P1', layer: 'TopLayer', layerIndex: 0 });
    view.update(scene, res, 0, [], null);

    // Pin delete button has aria-label and aria-hidden glyph
    const pinDel = document.querySelector('.th-pin-del');
    expect(pinDel).toBeTruthy();
    expect(pinDel.getAttribute('aria-label')).toContain('P1');
    expect(pinDel.querySelector('[aria-hidden="true"]')?.textContent).toBe('×');

    // Open in 2D mode: legend strip stays visually hidden while providing 2D description
    document.getElementById('thSectionToggle').click();
    const legendEl = document.getElementById('thSectionLegend');
    expect(legendEl.hidden).toBe(true);
    expect(legendEl.textContent).toContain('2D');

    // Switch to 1D mode: legend strip becomes visible with matching swatches and canvas uses dash patterns + markers
    dashCalls.length = 0;
    markerDraws.length = 0;
    document.getElementById('thSectionMode1d').click();
    expect(legendEl.hidden).toBe(false);
    const items = [...legendEl.querySelectorAll('.th-lg-item')];
    expect(items).toHaveLength(3);
    expect(items[0].textContent).toContain('TopLayer');
    expect(items[1].textContent).toContain('Inner1');
    expect(items[2].textContent).toContain('BottomLayer');
    expect(items[1].innerHTML).toContain('stroke-dasharray="6 3"');
    expect(items[2].innerHTML).toContain('stroke-dasharray="2 2"');

    // Canvas received the shared dash arrays and drew markers
    expect(dashCalls).toContainEqual([6, 3]);
    expect(dashCalls).toContainEqual([2, 2]);
    expect(markerDraws).toContain('circle');
    expect(markerDraws).toContain('square');
    expect(markerDraws).toContain('fill');
  });
});
