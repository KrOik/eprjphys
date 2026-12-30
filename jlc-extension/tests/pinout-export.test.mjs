import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { state, exportProjectPinout, openPinoutPreview } from 'panel:physics';

function page(offset, pin) {
  return {
    ok: true,
    project_digest: { project_name: 'board', content_hash: 'one-board', counts: { pins: 2 } },
    query: { offset, limit: 1 },
    page_info: {
      offset, total_matched_pins: 2, returned_pins: 1,
      has_more: offset === 0, next_offset: offset === 0 ? 1 : null,
    },
    pins: [{ designator: 'U1', pin, net: 'DATA' }],
    nets: [{ net: 'DATA', endpoints: ['U1.' + pin], pin_count: 2, omitted: 1 }],
    unconnected_pins: offset ? [{ designator: 'C2', pin: '2' }] : [],
  };
}

let request, click;
beforeEach(() => {
  Object.assign(state, { boardToken: 'A', boardReadVersion: 0, filename: 'board.epro2' });
  request = vi.fn(async (_path, _method, body) => page(body.offset, String(body.offset + 1)));
  vi.stubGlobal('bridgeRequest', request);
  vi.stubGlobal('showBanner', vi.fn());
  vi.stubGlobal('showErrorBanner', vi.fn());
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL() { return 'blob:pinout'; }
    static revokeObjectURL() {}
  });
  click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
});

afterEach(() => { document.body.replaceChildren(); });

test('JSON collects every page, including endpoints and disconnected pins', async () => {
  const data = await exportProjectPinout('json');
  expect(request.mock.calls.map(c => c[2].offset)).toEqual([0, 1]);
  expect(data.pins.map(p => p.pin)).toEqual(['1', '2']);
  expect(data.nets).toEqual([{ net: 'DATA', endpoints: ['U1.1', 'U1.2'], pin_count: 2, omitted: 0 }]);
  expect(data.unconnected_pins).toEqual([{ designator: 'C2', pin: '2' }]);
  expect(data.page_info).toMatchObject({ returned_pins: 2, has_more: false, next_offset: null });
  expect(click).toHaveBeenCalledTimes(1);
});

test.each(['stalled cursor', 'changed digest', 'short last page', 'changed board'])(
  'a %s cannot produce a partial JSON download', async failure => {
    request.mockImplementation(async (_path, _method, { offset }) => {
      const result = page(offset, String(offset + 1));
      if (failure === 'stalled cursor') result.page_info.next_offset = 0;
      if (offset && failure === 'changed digest') result.project_digest.content_hash = 'different';
      if (offset && failure === 'short last page') result.pins = [];
      if (offset && failure === 'changed board') state.boardToken = 'B';
      return result;
    });
    expect(await exportProjectPinout('json')).toBeNull();
    expect(click).not.toHaveBeenCalled();
    expect(request.mock.calls.length).toBeLessThanOrEqual(2);
    if (failure !== 'changed board') expect(globalThis.showErrorBanner).toHaveBeenCalledTimes(1);
  }
);

test('a late pin preview is discarded even for a reread with the same token', async () => {
  request.mockImplementation(async () => {
    state.boardReadVersion++;
    return page(0, '1');
  });
  expect(await openPinoutPreview()).toBeNull();
  expect(document.getElementById('pinoutPreviewDialog')).toBeNull();
  expect(globalThis.showErrorBanner).not.toHaveBeenCalled();
});

test('changing the board after opening the preview prevents another board from being exported', async () => {
  vi.stubGlobal('hideBanner', vi.fn());
  await openPinoutPreview();
  state.boardToken = 'B';
  document.getElementById('btnPinoutDlCsv').click();
  expect(request).toHaveBeenCalledTimes(1);
  expect(click).not.toHaveBeenCalled();
  expect(globalThis.showBanner).toHaveBeenLastCalledWith(expect.stringContaining('重新打开'), 'warn');
});
