import { expect, test, vi } from 'vitest';
import {
  canvasEventToCoords, formatLinePatchSpec, hideCanvasTooltip,
  invalidateCanvasTooltipLayout, resolvePinoutMeta, showCanvasPatchTooltip, state,
} from 'panel:physics';

test('pinout uses project totals before falling back to unique pins and nets', () => {
  const pins = [
    { designator: 'U1', pin: '1', net: '+3V3' },
    { designator: 'U1', pin: '2', net: 'GND' },
    { designator: 'R1', pin: '1', net: '+3V3' },
  ];
  expect(resolvePinoutMeta({}, pins)).toMatchObject({ totalComponents: 2, totalPins: 3, totalNets: 2 });
  const digest = { project_name: 'demo', counts: { components: 42, pins: 186, nets: 28 } };
  expect(resolvePinoutMeta({ project_digest: digest }, pins)).toEqual({
    projectName: 'demo', totalComponents: 42, totalPins: 186, totalNets: 28,
  });
});

test('only trace patches carry width instructions', () => {
  for (const kind of ['add_thermal_via', 'add_current_via', 'add_stitching_via']) {
    expect(formatLinePatchSpec({ kind, x_mm: 10, y_mm: 20 })).toBe('');
  }
  expect(formatLinePatchSpec({ kind: 'widen_trace', target_width_mm: 0.6 })).toContain('加宽走线');
});

test.each([
  [true, false, false, '待选建议'],
  [true, true, false, '已选待应用'],
  [true, false, true, '已应用'],
  [false, false, false, '仅手动参考'],
])('canvas proposal renders %s/%s/%s as %s', (online, checked, applied, label) => {
  document.body.innerHTML = '<div id="canvasTooltip"></div><div><canvas id="heatmapCanvas"></canvas></div>';
  if (online) vi.stubGlobal('eda', {});
  state.loadedBoardIdentity = online ? { documentUuid: 'doc-1' } : null;
  const patch = {
    kind: 'add_thermal_via', native_supported: true,
    net: '<img src=x onerror=alert(1)>', explanation: '<svg onload=alert(1)>',
    hole_mil: 11.8, diameter_mil: 23.6,
  };
  showCanvasPatchTooltip({ kind: 'patch', idx: 0, patch, xMm: 14.05, yMm: 3.22, checked, applied }, 100, 100);
  const tip = document.getElementById('canvasTooltip');
  expect(tip.textContent).toContain('[' + label + ']');
  expect(tip.textContent).not.toContain('未勾选');
  expect(tip.textContent.includes('非板上已有过孔')).toBe(label === '待选建议');
  expect(tip.textContent).toContain(patch.net);
  expect(tip.textContent).toContain(patch.explanation);
  expect(tip.querySelector('img,svg')).toBeNull();
});

test.each(['hotspot', 'split'])('renders untrusted %s fields as text', kind => {
  document.body.innerHTML = '<div id="canvasTooltip"><b>old</b></div><div><canvas id="heatmapCanvas"></canvas></div>';
  const label = '<svg onload="alert(1)">';
  const item = { net: label, layer: label, kind_label: '跨槽', length_mm: 2.5,
    rank: 4, drop_mv: 1.2, current_density_a_mm2: 3.5 };
  showCanvasPatchTooltip({kind, item, xMm: 1, yMm: 2}, 50, 60);
  const tip = document.getElementById('canvasTooltip');
  expect(tip.textContent).toContain(label);
  expect(tip.textContent).toContain(kind === 'split' ? '2.50 mm' : '3.5 A/mm²');
  expect(tip.querySelector('svg,b')).toBeNull();
});

test('showCanvasPatchTooltip memoizes DOM rows and layout measurements for repeated same-target calls', () => {
  document.body.innerHTML = '<div id="canvasTooltip"></div><div id="wrap"><canvas id="heatmapCanvas"></canvas></div>';
  vi.stubGlobal('eda', {});
  state.loadedBoardIdentity = { documentUuid: 'doc-1' };
  const tip = document.getElementById('canvasTooltip');
  const wrap = document.getElementById('wrap');
  let wrapWidth = 600;
  let wrapHeight = 400;
  const wrapRectSpy = vi.spyOn(wrap, 'getBoundingClientRect').mockImplementation(() => ({
    left: 0, top: 0, right: wrapWidth, bottom: wrapHeight, width: wrapWidth, height: wrapHeight,
    x: 0, y: 0, toJSON() {},
  }));
  let offsetWidthReads = 0;
  let offsetHeightReads = 0;
  Object.defineProperty(tip, 'offsetWidth', {
    configurable: true,
    get() { offsetWidthReads += 1; return 200; },
  });
  Object.defineProperty(tip, 'offsetHeight', {
    configurable: true,
    get() { offsetHeightReads += 1; return 64; },
  });
  const replaceSpy = vi.spyOn(tip, 'replaceChildren');
  const createElSpy = vi.spyOn(document, 'createElement');

  const patch = {
    kind: 'add_thermal_via', native_supported: true,
    net: 'VCC_3V3', explanation: '降低局部压降',
    hole_mil: 11.8, diameter_mil: 23.6,
  };
  const hb = { kind: 'patch', idx: 0, patch, xMm: 10.5, yMm: 5.25, checked: false, applied: false };

  // Initial hover builds DOM and measures layout once.
  showCanvasPatchTooltip(hb, 120, 140);
  expect(replaceSpy).toHaveBeenCalledTimes(1);
  expect(createElSpy).toHaveBeenCalledTimes(4);
  expect(wrapRectSpy).toHaveBeenCalledTimes(1);
  expect(offsetWidthReads).toBe(1);
  expect(offsetHeightReads).toBe(1);
  expect(tip.classList.contains('show')).toBe(true);
  expect(tip.style.left).toBe('134px');
  expect(tip.style.top).toBe('66px');
  const firstChildRef = tip.firstElementChild;

  // Repeated same-target moves must not rebuild DOM or re-read layout.
  for (let i = 1; i <= 50; i++) {
    showCanvasPatchTooltip(hb, 120 + i * 0.5, 140 + i * 0.5);
  }
  expect(replaceSpy).toHaveBeenCalledTimes(1);
  expect(createElSpy).toHaveBeenCalledTimes(4);
  expect(wrapRectSpy).toHaveBeenCalledTimes(1);
  expect(offsetWidthReads).toBe(1);
  expect(offsetHeightReads).toBe(1);
  expect(tip.firstElementChild).toBe(firstChildRef);
  expect(tip.style.left).toBe('159px');
  expect(tip.style.top).toBe('91px');

  // Hiding and re-showing the same target preserves memoized DOM content while resetting visibility/coords.
  hideCanvasTooltip();
  expect(tip.classList.contains('show')).toBe(false);
  showCanvasPatchTooltip(hb, 145, 165);
  expect(tip.classList.contains('show')).toBe(true);
  expect(replaceSpy).toHaveBeenCalledTimes(1);
  expect(createElSpy).toHaveBeenCalledTimes(4);
  expect(tip.style.left).toBe('159px');
  expect(tip.style.top).toBe('91px');

  // Invalidating layout forces re-measurement of wrapper and tooltip without rebuilding DOM rows.
  wrapWidth = 300;
  wrapHeight = 200;
  invalidateCanvasTooltipLayout();
  showCanvasPatchTooltip(hb, 260, 40);
  expect(replaceSpy).toHaveBeenCalledTimes(1);
  expect(wrapRectSpy).toHaveBeenCalledTimes(2);
  expect(offsetWidthReads).toBe(2);
  expect(offsetHeightReads).toBe(2);
  // Clamped to left of pointer because 260 + 14 + 200 > 300 - 8, and below pointer because 40 - 64 - 10 < 8.
  expect(tip.style.left).toBe('46px');
  expect(tip.style.top).toBe('54px');

  // Changing patch state updates signature, rebuilds DOM, and re-measures tooltip.
  showCanvasPatchTooltip({ ...hb, checked: true }, 120, 140);
  expect(replaceSpy).toHaveBeenCalledTimes(2);
  expect(tip.textContent).toContain('[已选待应用]');
  expect(offsetWidthReads).toBe(3);

  showCanvasPatchTooltip({ ...hb, checked: false, applied: true }, 120, 140);
  expect(replaceSpy).toHaveBeenCalledTimes(3);
  expect(tip.textContent).toContain('[已应用]');
  expect(offsetWidthReads).toBe(4);

  createElSpy.mockRestore();
});

test('canvasEventToCoords disables unused feature hit testing and forwards cached rect', () => {
  const sampleSpy = vi.fn(() => ({ px: 10, py: 20, xMm: 1, yMm: 2, xMil: 39.37, yMil: 78.74, val: 0.5, unit: 'mV', feature: null }));
  vi.stubGlobal('samplePcbViewport', sampleSpy);
  const prevPlotRect = state.plotRect;
  state.plotRect = { engine: {}, canvas: {}, hm: null, fieldArr: null, unit: 'mV' };
  const rect = { left: 10, top: 20, width: 400, height: 300 };
  const ev = { clientX: 50, clientY: 60 };
  try {
    canvasEventToCoords(ev);
    expect(sampleSpy).toHaveBeenLastCalledWith(state.plotRect, ev, { hitTest: false });
    canvasEventToCoords(ev, { rect });
    expect(sampleSpy).toHaveBeenLastCalledWith(state.plotRect, ev, { hitTest: false, rect });
  } finally {
    state.plotRect = prevPlotRect;
    vi.unstubAllGlobals();
  }
});
