import { readFileSync } from 'node:fs';
import { afterEach, expect, test, vi } from 'vitest';

const source = [
  'core_utils.js',
  'about_modal.js',
  'about_geometry_utils.js',
  'about_scale_preview_scene.js',
  'about_scale_preview_view.js',
  'about_scale_preview.js',
]
  .map(name => readFileSync(new URL('../iframe/src/js/' + name, import.meta.url), 'utf8'))
  .join('\n');
const loadPreview = new Function('state', 'copyTextToClipboard', source + '\nreturn AboutScalePreview;');
const copyButton = () => document.querySelector('[data-sp-copy-size]');

function setup(state = {}) {
  const context = new Proxy({ measureText: () => ({ width: 20 }) }, {
    get: (target, key) => target[key] ?? (() => {}),
  });
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(context);
  const copy = vi.fn().mockResolvedValue(true);
  const preview = loadPreview(state, copy);
  preview.open();
  return { copy, preview };
}

afterEach(() => {
  window.AboutScalePreview?.close();
  delete window.AboutScalePreview;
  delete window.__EPRJ_SCALE_PREVIEW__;
  delete window.EprjPhysScaleUtils;
  document.body.innerHTML = '';
  document.head.innerHTML = '';
});

test('copies the width and height from the board bounds in the selected unit, independent of view rotation', async () => {
  const state = { pcbScene: { bbox_mm: [5, 6, 55.8, 31.4] } };
  const { copy, preview } = setup(state);
  copyButton().click();
  await Promise.resolve();
  expect(copy).toHaveBeenCalledWith('50.8 × 25.4 mm', expect.objectContaining({ skipWatermark: true }));
  expect(copyButton().textContent).toBe('已复制');
  preview.setRotation(90);
  const units = document.getElementById('spUnitSelect');
  units.value = 'mil';
  units.dispatchEvent(new Event('change'));
  expect(copyButton().textContent).toBe('复制尺寸');
  copyButton().click();
  expect(copy.mock.lastCall[0]).toBe('2000 × 1000 mil');
  state.pcbScene = null;
  preview.refresh();
  expect(copyButton().disabled).toBe(true);
});

test('does not copy placeholder dimensions and supports custom sizes without a board', async () => {
  const state = {};
  const { copy, preview } = setup(state);
  expect(copyButton().disabled).toBe(true);
  state.pcbScene = { bbox_mm: [0, 0, 0, 0] };
  preview.refresh();
  expect(copyButton().disabled).toBe(true);
  copyButton().click();
  expect(copy).not.toHaveBeenCalled();
  const width = document.getElementById('inputWidthMm');
  width.value = '52.4x20.3mm';
  width.dispatchEvent(new Event('change'));
  copy.mockResolvedValueOnce(false);
  copyButton().click();
  await Promise.resolve();
  expect(copy.mock.lastCall[0]).toBe('52.4 × 20.3 mm');
  expect(copyButton().textContent).toBe('复制失败');
  preview.setUnit('cm');
  copyButton().click();
  expect(copy.mock.lastCall[0]).toBe('5.24 × 2.03 cm');
  document.getElementById('btnPresetCurrent').click();
  expect(copyButton().disabled).toBe(true);
});
