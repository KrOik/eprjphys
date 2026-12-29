import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, expect, test, vi } from 'vitest';

const here = dirname(fileURLToPath(import.meta.url));
const gndHtml = readFileSync(resolve(here, '../iframe/src/html/gnd_workbench.html'), 'utf8');

const messages = [];
let bannerOptions = null;

async function loadGnd(boardToken) {
  vi.resetModules();
  document.body.innerHTML = gndHtml;
  const mod = await import('panel:workbench-gnd');
  mod.state.boardToken = boardToken;
  mod.state.boardId = boardToken;
  mod.state.boardSummary = { board_id: boardToken };
  mod.mocks.getPcbCanvasEngine = () => ({});
  mod.mocks.bindPcbViewport = () => {};
  mod.mocks.hideBanner = () => {};
  mod.mocks.showBanner = (msg, _level, opts) => {
    messages.push(msg);
    bannerOptions = opts || null;
  };
  return mod;
}

beforeEach(() => {
  messages.length = 0;
  bannerOptions = null;
});

test('GND via button recovers cached field without trial sites using native jsdom window events', async () => {
  const { GndWorkbench, mocks } = await loadGnd('tok-b1');
  const btn = document.getElementById('btnGndPlaceVia');
  btn.disabled = false;
  GndWorkbench.bind();

  btn.click();
  await Promise.resolve();
  expect(messages.at(-1)).toMatch(/请先完成地回流扫描/);

  const calls = [];
  let sites = [[0, 800, 800, 800]];
  mocks.bridgeRequest = async (path, _method, payload) => {
    if (path.endsWith('identify')) return { primary_gnd_net: 'GND' };
    expect(btn.disabled).toBe(false);
    btn.click();
    await Promise.resolve();
    expect(messages.at(-1)).toMatch(/正在准备地回流数据/);
    calls.push(payload.force_refresh);
    const fields = { grid: { nx: 1, dx_mm: 1, dy_mm: 1, origin_mm: [0, 0], cells: { GND: [0] } } };
    if (payload.force_refresh) fields.trial_vias = { rules: {}, sites };
    return {
      ok: true,
      status: 'done',
      cache_hit: !payload.force_refresh,
      layer_names: ['GND'],
      frequencies_hz: [0],
      curves: {},
      field_snapshots: fields,
    };
  };

  await GndWorkbench.runScan();
  expect(btn.disabled).toBe(false);
  expect(btn.title).toMatch(/重新扫描/);

  btn.click();
  await Promise.resolve();
  expect(messages.at(-1)).toMatch(/缺少候选孔位数据/);
  expect(calls).toEqual([false]);
  expect(bannerOptions?.actionLabel).toBe('重新扫描');

  await bannerOptions.onAction();
  expect(calls).toEqual([false, true]);
  expect(document.getElementById('gndTrialBar').hidden).toBe(false);
  expect(document.getElementById('gndTrialHint').textContent).toMatch(/绿色网格/);

  btn.click();
  await Promise.resolve();
  expect(document.getElementById('gndTrialBar').hidden).toBe(true);

  btn.click();
  await Promise.resolve();
  expect(calls).toEqual([false, true]);

  btn.click();
  await Promise.resolve();
  sites = [];
  await GndWorkbench.runScan({ forceRefresh: true });
  expect(btn.disabled).toBe(false);
  btn.click();
  await Promise.resolve();
  expect(messages.at(-1)).toMatch(/没有符合当前规则的候选孔位/);
  expect(document.getElementById('gndTrialBar').hidden).toBe(true);
});

test('GND unified scan button and export label behavior', async () => {
  const { state, GndWorkbench, mocks } = await loadGnd('tok-b2');
  state.autoAnalyzeOnLoad = false;
  const parsed = new DOMParser().parseFromString(gndHtml, 'text/html');
  expect(parsed.getElementById('btnGndAutoIdentify')).toBeNull();
  expect(parsed.getElementById('btnGndResetPorts')).not.toBeNull();
  const exportBtn = parsed.getElementById('btnGndExportCsv');
  expect(exportBtn?.textContent?.trim()).toBe('导出曲线');

  GndWorkbench.bind();
  const trace = [];
  mocks.bridgeRequest = async (path, _method, payload) => {
    if (path.endsWith('identify')) {
      trace.push('identify');
      return {
        primary_gnd_net: 'GND',
        aggressors: [{ port_id: 'a1', enabled: true, label: 'U1', current_peak_a: 1.0, fundamental_mhz: 1.0, rise_time_ns: 5.0 }],
        victims: [],
      };
    }
    trace.push('scan:' + Boolean(payload.force_refresh));
    return {
      ok: true,
      status: 'done',
      layer_names: ['GND'],
      frequencies_hz: [0],
      curves: {},
      field_snapshots: { grid: { nx: 1, dx_mm: 1, dy_mm: 1, origin_mm: [0, 0], cells: { GND: [0] } } },
    };
  };

  document.getElementById('btnGndRunScan').disabled = false;
  document.getElementById('btnGndRunScan').click();
  await new Promise(r => setTimeout(r, 25));
  expect(trace).toEqual(['identify', 'scan:false']);

  document.getElementById('btnGndRunScan').click();
  await new Promise(r => setTimeout(r, 25));
  expect(trace).toEqual(['identify', 'scan:false', 'scan:false']);

  document.getElementById('btnGndResetPorts').disabled = false;
  document.getElementById('btnGndResetPorts').click();
  await new Promise(r => setTimeout(r, 25));
  expect(trace).toEqual(['identify', 'scan:false', 'scan:false', 'identify']);
});
