import { expect, test, vi } from 'vitest';
import {
  formatLinePatchSpec, resolvePinoutMeta, showCanvasPatchTooltip, state,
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
