import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, expect, test, vi } from 'vitest';

const here = dirname(fileURLToPath(import.meta.url));
const readHtml = name => readFileSync(resolve(here, '../iframe/src/html/' + name), 'utf8');

function mountShellWithWorkbench(htmlFile) {
  document.body.innerHTML = `
    <div id="statusBanner" class="status-banner show">active banner</div>
    <div class="eds-body">
      <div id="edsRail">
        <button class="eds-rail-item" data-ws="physics"></button>
        <button id="btnRailTools"></button>
      </div>
      <div id="edsToolsPopover">
        <button data-tool-view="gnd_return"></button>
        <button data-tool-view="topology"></button>
        <button data-tool-view="silkscreen"></button>
        <button data-tool-view="filter"></button>
      </div>
      <section id="wsPanelPhysics" class="active"></section>
      ${readHtml(htmlFile)}
    </div>
  `;
}

beforeEach(() => {
  vi.resetModules();
  vi.stubGlobal('matchMedia', () => ({
    matches: false,
    media: '',
    addEventListener() {},
    removeEventListener() {},
    addListener() {},
    removeListener() {},
    dispatchEvent() { return false; },
  }));
  vi.stubGlobal('scheduleHeatmapRender', () => {});
  vi.stubGlobal('getActiveDesignRules', () => null);
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
});

test.each([
  {
    name: 'GndWorkbench',
    viewId: 'gnd_return',
    htmlFile: 'gnd_workbench.html',
    moduleId: 'panel:workbench-gnd',
    exportName: 'GndWorkbench',
  },
  {
    name: 'TopologyWorkbench',
    viewId: 'topology',
    htmlFile: 'topology_workbench.html',
    moduleId: 'panel:workbench-topology',
    exportName: 'TopologyWorkbench',
  },
  {
    name: 'SilkscreenWorkbench',
    viewId: 'silkscreen',
    htmlFile: 'silkscreen_workbench.html',
    moduleId: 'panel:workbench-silkscreen',
    exportName: 'SilkscreenWorkbench',
  },
  {
    name: 'FilterWorkbench',
    viewId: 'filter',
    htmlFile: 'filter_workbench.html',
    moduleId: 'panel:workbench-filter',
    exportName: 'FilterWorkbench',
  },
])('$name hides active banners on both open() and close()', async ({ viewId, htmlFile, moduleId, exportName }) => {
  mountShellWithWorkbench(htmlFile);
  const mod = await import(/* @vite-ignore */ moduleId);
  const workbench = mod[exportName];
  const router = mod.Router;
  const mocks = mod.mocks;

  if ('getPcbCanvasEngine' in mocks) {
    mocks.getPcbCanvasEngine = () => ({ resetView() {}, resize() {}, setScene() {}, render() {} });
  }
  if ('bindPcbViewport' in mocks) {
    mocks.bindPcbViewport = () => {};
  }
  if (mod.TopologyStyles) {
    vi.stubGlobal('getActiveDesignRules', () => ({ topologyStyle: mod.TopologyStyles.normalize(null) }));
  }
  const hideSpy = vi.fn();
  mocks.hideBanner = hideSpy;

  workbench.bind();
  router.register('physics', { title: 'Physics', mount() {}, update() {} });
  router.navigate('physics');
  hideSpy.mockClear();

  workbench.open();
  expect(router.current()).toBe(viewId);
  expect(workbench.isOpen()).toBe(true);
  expect(hideSpy).toHaveBeenCalled();

  hideSpy.mockClear();
  workbench.close();
  expect(router.current()).toBe('physics');
  expect(workbench.isOpen()).toBe(false);
  expect(hideSpy).toHaveBeenCalled();
});
