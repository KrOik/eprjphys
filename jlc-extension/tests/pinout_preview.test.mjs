import { readFileSync } from 'node:fs';
import { beforeEach, expect, test, vi } from 'vitest';

const read = rel => readFileSync(new URL(rel, import.meta.url), 'utf8');
const source = read('../iframe/src/js/physics_pinout.js');
const byId = id => document.getElementById(id);
const copyButton = () => document.querySelector('[data-copy-pinout]');
const pinList = size => Array.from({ length: size }, (_, i) => ({
  designator: 'U1', pin: String(i + 1), pin_name: 'IO' + i, net: 'N' + i, net_class: 'signal',
}));

function preview(pins, projectSize = pins.length) {
  const state = { boardToken: 'board' };
  const showBanner = vi.fn();
  const showErrorBanner = vi.fn();
  const download = vi.fn();
  const copy = vi.fn().mockResolvedValue(true);
  const bridge = vi.fn(async (_url, _method, { limit, offset, include_csv_full }) => ({
    ok: true,
    project_digest: { project_name: 'Board', content_hash: 'one-board', counts: { pins: projectSize } },
    page_info: {
      offset, total_matched_pins: pins.length, returned_pins: Math.min(limit, pins.length - offset),
      has_more: offset + limit < pins.length, next_offset: offset + limit < pins.length ? offset + limit : null,
    },
    pins: pins.slice(offset, offset + limit),
    ...(include_csv_full && { csv_full: 'full CSV' }),
  }));
  const context = {
    window: {}, state, $: byId, hasEda: () => false, copyTextToClipboard: copy, bridgeRequest: bridge,
    escapeHtml: value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;'),
    showBanner, showErrorBanner, hideBanner: vi.fn(), download,
  };
  const exports = new Function(
    ...Object.keys(context),
    source + '\ntriggerPinoutBlobDownload = download;\nreturn { openPinoutPreview, exportProjectPinout };',
  )(...Object.values(context));
  return { state, bridge, copy, download, showBanner, showErrorBanner, ...exports };
}

beforeEach(() => { document.body.replaceChildren(); });

test('copies the visible five columns as a plain spreadsheet table and reports clipboard failure', async () => {
  const pins = pinList(3);
  pins[0].pin_name = '<EN>';
  pins[1].net = '';
  pins[2].pin_name = '=1+2';
  pins[2].net = 'V\tCC\r\n2';
  const api = preview(pins);
  await api.openPinoutPreview();
  expect(document.querySelectorAll('tbody tr')).toHaveLength(3);
  expect(document.querySelector('tbody tr').textContent).toContain('<EN>');
  copyButton().click();
  expect(api.copy).toHaveBeenCalledWith([
    '器件\t引脚号\t引脚名\t网络\t类别',
    'U1\t1\t<EN>\tN0\tsignal',
    'U1\t2\tIO1\tNC\tsignal',
    "U1\t3\t'=1+2\tV CC 2\tsignal",
  ].join('\r\n'), expect.objectContaining({ skipWatermark: true }));
  await vi.waitFor(() => expect(api.showBanner).toHaveBeenLastCalledWith(expect.stringContaining('3 行'), 'ok'));
  api.copy.mockResolvedValueOnce(false);
  copyButton().click();
  await vi.waitFor(() => expect(api.showBanner).toHaveBeenLastCalledWith(expect.stringContaining('复制失败'), 'warn'));
});

test('an empty preview cannot copy the placeholder row', async () => {
  const api = preview([]);
  await api.openPinoutPreview();
  expect(copyButton().disabled).toBe(true);
  copyButton().click();
  expect(api.copy).not.toHaveBeenCalled();
});

test('distinguishes the preview, JSON matches, and project-wide CSV for a large board', async () => {
  const api = preview(pinList(2037), 2050);
  await api.openPinoutPreview();
  expect(document.querySelectorAll('tbody tr')).toHaveLength(120);
  expect(byId('pinoutPreviewDialog').textContent).toContain('CSV 导出全部引脚 · JSON 导出全部 2037');
  copyButton().click();
  expect(api.copy.mock.calls[0][0].split('\r\n')).toHaveLength(121);
  await api.exportProjectPinout('json');
  const json = JSON.parse(api.download.mock.calls[0][0]);
  expect(json.pins).toHaveLength(2037);
  expect(api.bridge.mock.calls.at(-1)[2]).toMatchObject({ offset: 2000, limit: 2000 });
  expect(json.page_info.total_matched_pins).toBe(2037);
  expect(api.showBanner).toHaveBeenLastCalledWith(expect.stringContaining('2037 个引脚'), 'ok');
  await api.exportProjectPinout('csv');
  expect(api.download).toHaveBeenLastCalledWith('\ufefffull CSV', 'text/csv;charset=utf-8', 'Board_pinout.csv');
  expect(api.showBanner).toHaveBeenLastCalledWith(expect.stringContaining('2050 个引脚'), 'ok');
});

test('a complete JSON export at the exact limit does not report truncation', async () => {
  const api = preview(pinList(2000));
  await api.openPinoutPreview();
  expect(byId('pinoutPreviewDialog').textContent).toContain('JSON 导出全部 2000');
  await api.exportProjectPinout('json');
  expect(api.showBanner).toHaveBeenLastCalledWith(expect.stringContaining('2000 个引脚'), 'ok');
});
