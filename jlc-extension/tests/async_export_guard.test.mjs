import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { JSDOM } from 'jsdom';
import { describe, expect, test, vi } from 'vitest';

const read = rel => readFileSync(new URL(rel, import.meta.url), 'utf8');

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function flushMicrotasks() {
  return new Promise(resolve => setTimeout(resolve, 0));
}

function loadComponentsEnv(html = '') {
  const dom = new JSDOM(`<!doctype html><body>${html}</body>`, { url: 'http://localhost/' });
  const { window } = dom;
  const { document } = window;
  const ctx = vm.createContext({
    window,
    document,
    HTMLElement: window.HTMLElement,
    Element: window.Element,
    console,
    escapeHtml: s => String(s ?? ''),
    edsNum: n => (n == null ? null : Number(n)),
    requestAnimationFrame: fn => setTimeout(fn, 0),
    cancelAnimationFrame: id => clearTimeout(id),
    localStorage: window.localStorage,
  });
  vm.runInContext(read('../iframe/src/js/components.js'), ctx, { filename: 'components.js' });
  ctx.EDS = vm.runInContext('EDS', ctx);
  return { dom, window, document, ctx, EDS: ctx.EDS };
}

describe('EDS shared async action guard', () => {
  test('prevents overlapping calls per key, manages disabled/aria-busy/label/status, and cleans up in finally', async () => {
    const { document, EDS } = loadComponentsEnv(`
      <button id="btnMain" type="button">导出</button>
      <button id="btnPeer" type="button">放置</button>
      <div id="status" hidden></div>
    `);
    const btnMain = document.getElementById('btnMain');
    const btnPeer = document.getElementById('btnPeer');
    const statusEl = document.getElementById('status');

    const d = deferred();
    const task = vi.fn(() => d.promise);
    const busyEvents = [];

    const p1 = EDS.runAsyncAction('test.export', task, {
      button: btnMain,
      buttons: [btnMain, btnPeer],
      busyLabel: '导出中…',
      statusEl,
      busyStatus: '正在处理…',
      onBusyChange: busy => busyEvents.push(busy),
    });

    expect(EDS.isAsyncActionBusy('test.export')).toBe(true);
    expect(btnMain.disabled).toBe(true);
    expect(btnPeer.disabled).toBe(true);
    expect(btnMain.getAttribute('aria-busy')).toBe('true');
    expect(btnPeer.getAttribute('aria-busy')).toBe('true');
    expect(btnMain.textContent).toBe('导出中…');
    expect(statusEl.hidden).toBe(false);
    expect(statusEl.textContent).toBe('正在处理…');
    expect(busyEvents).toEqual([true]);

    // Overlapping call for the same key is ignored without invoking task again.
    const p2 = EDS.runAsyncAction('test.export', task, { button: btnMain });
    await expect(p2).resolves.toBeUndefined();
    expect(task).toHaveBeenCalledTimes(1);

    d.resolve('done');
    await expect(p1).resolves.toBe('done');

    expect(EDS.isAsyncActionBusy('test.export')).toBe(false);
    expect(btnMain.disabled).toBe(false);
    expect(btnPeer.disabled).toBe(false);
    expect(btnMain.hasAttribute('aria-busy')).toBe(false);
    expect(btnPeer.hasAttribute('aria-busy')).toBe(false);
    expect(btnMain.textContent).toBe('导出');
    expect(busyEvents).toEqual([true, false]);
  });

  test('always releases lock and restores buttons when task rejects', async () => {
    const { document, EDS } = loadComponentsEnv('<button id="btnErr" type="button">导出</button>');
    const btnErr = document.getElementById('btnErr');
    const onError = vi.fn();

    await EDS.runAsyncAction('test.fail', async () => {
      throw new Error('boom');
    }, {
      button: btnErr,
      busyLabel: '导出中…',
      onError,
    });

    expect(onError).toHaveBeenCalledTimes(1);
    expect(EDS.isAsyncActionBusy('test.fail')).toBe(false);
    expect(btnErr.disabled).toBe(false);
    expect(btnErr.hasAttribute('aria-busy')).toBe(false);
    expect(btnErr.textContent).toBe('导出');
  });

  test('mountPrimaryAction sets aria-busy while busy and removes it otherwise', () => {
    const { document, EDS } = loadComponentsEnv('<div id="slot"></div>');
    const slot = document.getElementById('slot');

    EDS.mountPrimaryAction(slot, { label: '导出签核报告', busy: true, busyLabel: '导出中…' });
    let btn = slot.querySelector('button');
    expect(btn.disabled).toBe(true);
    expect(btn.textContent).toBe('导出中…');
    expect(btn.getAttribute('aria-busy')).toBe('true');

    EDS.mountPrimaryAction(slot, { label: '导出签核报告', busy: false, busyLabel: '导出中…' });
    btn = slot.querySelector('button');
    expect(btn.disabled).toBe(false);
    expect(btn.textContent).toBe('导出签核报告');
    expect(btn.hasAttribute('aria-busy')).toBe(false);
  });
});

describe('Topology workbench async export guard', () => {
  function setupTopology() {
    const html = read('../iframe/src/html/topology_workbench.html');
    const dom = new JSDOM(`<!doctype html><body>${html}<div id="wbTopoList"></div><button id="btnRailTopology" type="button"></button><span id="railBadgeTopology"></span></body>`, { url: 'http://localhost/' });
    const { window } = dom;
    const { document } = window;
    window.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });

    const requests = [];
    const downloads = [];
    const errorBanners = [];
    let nextBridgeHandler = async () => ({});

    const ctx = vm.createContext({
      window,
      document,
      Element: window.Element,
      HTMLElement: window.HTMLElement,
      HTMLInputElement: window.HTMLInputElement,
      matchMedia: window.matchMedia,
      console,
      setTimeout,
      clearTimeout,
      requestAnimationFrame: fn => setTimeout(fn, 0),
      cancelAnimationFrame: id => clearTimeout(id),
      localStorage: window.localStorage,
      $: id => document.getElementById(id),
      escapeHtml: s => String(s ?? ''),
      edsNum: n => (n == null ? null : Number(n)),
      getActiveDesignRules: () => ({ topologyStyle: { active: 0, profiles: [] } }),
      canLocateBoardInEda: () => false,
      hasEda: () => false,
      topologyRoles: () => ({}),
      PerformanceGuard: {
        confirmBeforeSolve: async () => ({ allowed: true }),
        applyPayload: b => b,
        beginPerfTask: () => () => {},
        mergeRequestOptions: o => o,
      },
      state: { boardToken: 'tok-1', boardReadVersion: 1, intentData: null, autoAnalyzeOnLoad: false },
      Bus: { on() {}, emit() {} },
      TopologyGraph: function TopologyGraph() {
        return new Proxy({ expanded: new Set() }, {
          get: (target, prop) => (prop in target ? target[prop] : (prop === 'hitTest' ? () => null : () => {})),
        });
      },
      bridgeRequest: async (url, method, payload, opts) => {
        requests.push({ url, method, payload, opts });
        return nextBridgeHandler(url, method, payload, opts);
      },
      downloadTextBlob: (text, name, mime) => {
        downloads.push({ text, name, mime });
      },
      showErrorBanner: (err, prefix) => {
        errorBanners.push({ err, prefix });
      },
    });

    vm.runInContext(read('../iframe/src/js/components.js'), ctx, { filename: 'components.js' });
    vm.runInContext(read('../iframe/src/js/topology_styles.js'), ctx, { filename: 'topology_styles.js' });
    vm.runInContext(read('../iframe/src/js/topology_filters.js'), ctx, { filename: 'topology_filters.js' });
    vm.runInContext(read('../iframe/src/js/topology_workbench.js'), ctx, { filename: 'topology_workbench.js' });
    ctx.TopologyWorkbench = vm.runInContext('TopologyWorkbench', ctx);
    ctx.EDS = vm.runInContext('EDS', ctx);
    ctx.TopologyWorkbench.bind();

    const extractReply = {
      content_hash: 'h1',
      source_kind: 'pcb',
      parse_warnings: [],
      decap_proximity_mm: 10,
      summary: { core_nodes: 1, power_rails: 0, data_paths: 0 },
      nodes: [{ refdes: 'U1', category: 'ic', category_zh: '芯片', model: 'MCU', x_mm: 0, y_mm: 0 }],
      edges: [],
      power_tree: [],
      clock_branches: [],
      data_paths: [],
      board_outline: [],
      board_bbox: [0, 0, 10, 10],
    };

    return {
      document,
      ctx,
      requests,
      downloads,
      errorBanners,
      setBridgeHandler(fn) { nextBridgeHandler = fn; },
      async loadBoard() {
        nextBridgeHandler = async () => extractReply;
        document.getElementById('btnTopoExtract').click();
        await flushMicrotasks();
        await flushMicrotasks();
        requests.length = 0;
      },
    };
  }

  test('rapid clicks send only one extract request, disable trigger & menu items with aria-busy and busy label', async () => {
    const env = setupTopology();
    await env.loadBoard();

    const btnExport = env.document.getElementById('btnTopoExport');
    const btnMd = env.document.getElementById('btnTopoExportMd');
    const btnCsv = env.document.getElementById('btnTopoExportCsv');
    const btnJson = env.document.getElementById('btnTopoExportJson');
    expect(btnExport.disabled).toBe(false);
    expect(btnExport.textContent).toBe('导出 ▾');

    const d = deferred();
    env.setBridgeHandler(() => d.promise);

    btnMd.click();
    btnMd.click();
    btnCsv.click();
    await flushMicrotasks();

    expect(env.requests).toHaveLength(1);
    expect(env.requests[0].url).toBe('/api/v1/topology/extract');
    expect(env.requests[0].payload.export_format).toBe('md');
    expect(btnExport.disabled).toBe(true);
    expect(btnExport.getAttribute('aria-busy')).toBe('true');
    expect(btnExport.textContent).toBe('导出中…');
    for (const item of [btnMd, btnCsv, btnJson]) {
      expect(item.disabled).toBe(true);
      expect(item.getAttribute('aria-busy')).toBe('true');
    }

    d.resolve({ report: '# Topology' });
    await flushMicrotasks();

    expect(env.downloads).toHaveLength(1);
    expect(env.downloads[0].name).toBe('board_topology.md');
    expect(btnExport.disabled).toBe(false);
    expect(btnExport.hasAttribute('aria-busy')).toBe(false);
    expect(btnExport.textContent).toBe('导出 ▾');
    for (const item of [btnMd, btnCsv, btnJson]) {
      expect(item.disabled).toBe(false);
      expect(item.hasAttribute('aria-busy')).toBe(false);
    }
  });

  test('discards stale response if board generation changes mid-export and clears busy on error', async () => {
    const env = setupTopology();
    await env.loadBoard();

    const btnExport = env.document.getElementById('btnTopoExport');
    const btnJson = env.document.getElementById('btnTopoExportJson');

    // Case 1: generation changes mid-export -> discard stale response
    const d1 = deferred();
    env.setBridgeHandler(() => d1.promise);
    btnJson.click();
    await flushMicrotasks();

    env.ctx.TopologyWorkbench.invalidate();
    d1.resolve({ report: { stale: true } });
    await flushMicrotasks();

    expect(env.downloads).toHaveLength(0);
    expect(btnExport.hasAttribute('aria-busy')).toBe(false);
    expect(btnExport.textContent).toBe('导出 ▾');

    // Case 2: reload board and force bridge error -> restore controls + showErrorBanner
    await env.loadBoard();
    env.setBridgeHandler(async () => { throw new Error('bridge timeout'); });
    btnJson.click();
    await flushMicrotasks();

    expect(env.errorBanners).toHaveLength(1);
    expect(env.errorBanners[0].prefix).toBe('导出失败');
    expect(btnExport.disabled).toBe(false);
    expect(btnExport.hasAttribute('aria-busy')).toBe(false);
    expect(btnExport.textContent).toBe('导出 ▾');
  });
});

describe('Silkscreen workbench async PNG export guard', () => {
  function setupSilkscreen() {
    const html = read('../iframe/src/html/silkscreen_workbench.html');
    const dom = new JSDOM(`<!doctype html><body>${html}</body>`, { url: 'http://localhost/' });
    const { window } = dom;
    const { document } = window;
    window.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });

    const downloads = [];
    let rasterizeImpl = async () => ({ blob: new Blob(['png']), dataUrl: 'data:image/png;base64,AA==', pixelWidth: 100, pixelHeight: 50 });
    const rasterizeSpy = vi.fn((...args) => rasterizeImpl(...args));

    const ctx = vm.createContext({
      window,
      document,
      Element: window.Element,
      HTMLElement: window.HTMLElement,
      HTMLInputElement: window.HTMLInputElement,
      Blob,
      URL: {
        createObjectURL: () => {
          downloads.push('blob');
          return 'blob:test';
        },
        revokeObjectURL: () => {},
      },
      console,
      setTimeout,
      clearTimeout,
      requestAnimationFrame: fn => setTimeout(fn, 0),
      cancelAnimationFrame: id => clearTimeout(id),
      localStorage: window.localStorage,
      $: id => document.getElementById(id),
      escapeHtml: s => String(s ?? ''),
      edsNum: n => (n == null ? null : Number(n)),
      state: { boardSummary: null, txRunning: false },
      Bus: { on() {}, emit() {} },
      downloadBinaryBlob: (blob, dataUrl, fname) => {
        downloads.push({ blob, dataUrl, fname });
      },
      downloadTextBlob: () => {},
      hasEda: () => false,
    });

    vm.runInContext(read('../iframe/src/js/core_utils.js'), ctx, { filename: 'core_utils.js' });
    vm.runInContext(read('../iframe/src/js/components.js'), ctx, { filename: 'components.js' });
    vm.runInContext(read('../iframe/src/js/silkscreen_catalog.js'), ctx, { filename: 'silkscreen_catalog.js' });
    vm.runInContext(read('../iframe/src/js/silkscreen_renderer.js'), ctx, { filename: 'silkscreen_renderer.js' });
    ctx.SilkscreenRenderer = vm.runInContext('SilkscreenRenderer', ctx);
    ctx.SilkscreenRenderer.rasterizeSvgToPng = rasterizeSpy;
    vm.runInContext(read('../iframe/src/js/silkscreen_workbench.js'), ctx, { filename: 'silkscreen_workbench.js' });
    ctx.SilkscreenWorkbench = vm.runInContext('SilkscreenWorkbench', ctx);
    ctx.SilkscreenWorkbench.bind();
    ctx.SilkscreenWorkbench.open();

    return {
      document,
      downloads,
      rasterizeSpy,
      setRasterizeImpl(fn) { rasterizeImpl = fn; },
    };
  }

  test('rapid clicks rasterize once, disable PNG & Place with aria-busy, show progress status, and recover on error', async () => {
    const env = setupSilkscreen();
    const btnPng = env.document.getElementById('btnSilkExportPng');
    const btnPlace = env.document.getElementById('btnSilkPlace');
    const statusBar = env.document.getElementById('silkStatusBar');

    expect(btnPng.disabled).toBe(false);
    expect(btnPlace.disabled).toBe(false);

    const d = deferred();
    env.setRasterizeImpl(() => d.promise);

    btnPng.click();
    btnPng.click();
    await flushMicrotasks();

    expect(env.rasterizeSpy).toHaveBeenCalledTimes(1);
    expect(btnPng.disabled).toBe(true);
    expect(btnPlace.disabled).toBe(true);
    expect(btnPng.getAttribute('aria-busy')).toBe('true');
    expect(btnPlace.getAttribute('aria-busy')).toBe('true');
    expect(btnPng.textContent).toBe('导出中…');
    expect(statusBar.hidden).toBe(false);
    expect(statusBar.textContent).toContain('正在光栅化');

    d.resolve({ blob: new Blob(['png']), dataUrl: 'data:image/png;base64,AA==', pixelWidth: 200, pixelHeight: 100 });
    await flushMicrotasks();

    expect(env.downloads).toHaveLength(1);
    expect(btnPng.disabled).toBe(false);
    expect(btnPlace.disabled).toBe(false);
    expect(btnPng.hasAttribute('aria-busy')).toBe(false);
    expect(btnPlace.hasAttribute('aria-busy')).toBe(false);
    expect(btnPng.textContent).toBe('导出 PNG');
    expect(statusBar.className).toContain('ok');

    // Error recovery
    env.setRasterizeImpl(async () => { throw new Error('canvas OOM'); });
    btnPng.click();
    await flushMicrotasks();

    expect(btnPng.disabled).toBe(false);
    expect(btnPlace.disabled).toBe(false);
    expect(btnPng.hasAttribute('aria-busy')).toBe(false);
    expect(btnPlace.hasAttribute('aria-busy')).toBe(false);
    expect(btnPng.textContent).toBe('导出 PNG');
    expect(statusBar.className).toContain('err');
    expect(statusBar.textContent).toContain('canvas OOM');
  });
});

describe('Signoff workspace async export guard', () => {
  function setupSignoff() {
    const dom = new JSDOM(`
      <!doctype html>
      <body>
        <div id="edsWsPrimarySlot"></div>
        <div id="edsWsSecondary"></div>
        <div id="wsPanelSignoff"></div>
        <div id="banner"><div id="bannerBody"></div><div id="bannerActions"></div></div>
      </body>
    `, { url: 'http://localhost/' });
    const { window } = dom;
    const { document } = window;

    const downloads = [];
    const banners = [];
    const errorBanners = [];
    let verifyImpl = async () => true;
    const verifySpy = vi.fn(() => verifyImpl());

    const ctx = vm.createContext({
      window,
      document,
      Element: window.Element,
      HTMLElement: window.HTMLElement,
      URL,
      URLSearchParams,
      AbortController,
      console,
      setTimeout,
      clearTimeout,
      requestAnimationFrame: fn => setTimeout(fn, 0),
      cancelAnimationFrame: id => clearTimeout(id),
      localStorage: window.localStorage,
      $: id => document.getElementById(id),
      escapeHtml: s => String(s ?? ''),
      edsNum: n => (n == null ? null : Number(n)),
      Bus: { on() {}, emit() {} },
      AppStore: {
        selection: { ws: 'signoff', kind: 'finding', id: 'f-1', label: 'F1' },
        get() { return { project: { connected: true } }; },
        refresh() {},
        getRuleSpec() { return null; },
        select(item) { this.selection = item; },
      },
      Router: {
        signoff: null,
        current: () => 'signoff',
        register(id, mod) { this[id] = mod; },
        refreshActive() {},
        updateBadges() {},
        updateToolbar() {
          const mod = this.signoff;
          if (!mod) return;
          const sec = document.getElementById('edsWsSecondary');
          const prim = document.getElementById('edsWsPrimarySlot');
          mod.renderSecondaryActions(sec, ctx.AppStore.get());
          ctx.EDS.mountPrimaryAction(prim, mod.getPrimaryAction(ctx.AppStore.get()));
        },
      },
      hasEda: () => true,
      verifyCanvasBeforeWrite: verifySpy,
      downloadTextBlob: (text, name, mime) => {
        downloads.push({ text, name, mime });
      },
      copyTextToClipboard: async () => true,
      showBanner: (msg, tone) => {
        banners.push({ msg, tone });
      },
      showErrorBanner: (err, prefix) => {
        errorBanners.push({ err, prefix });
      },
    });

    vm.runInContext(read('../iframe/src/js/core_utils.js'), ctx, { filename: 'core_utils.js' });
    vm.runInContext(read('../iframe/src/js/core_state.js'), ctx, { filename: 'core_state.js' });
    vm.runInContext(read('../iframe/src/js/store.js'), ctx, { filename: 'store.js' });
    ctx.hasEda = () => true;
    vm.runInContext(read('../iframe/src/js/components.js'), ctx, { filename: 'components.js' });
    vm.runInContext(read('../iframe/src/js/vcs_client.js'), ctx, { filename: 'vcs_client.js' });
    ctx.downloadTextBlob = (text, name, mime) => {
      downloads.push({ text, name, mime });
    };
    vm.runInContext(read('../iframe/src/js/ws_signoff.js'), ctx, { filename: 'ws_signoff.js' });
    ctx.EDS = vm.runInContext('EDS', ctx);
    ctx.state = vm.runInContext('state', ctx);

    const v = ctx.state.vcs;
    Object.assign(v, {
      boardPath: 'board.epcb2',
      repoRoot: '/repo',
      ciTarget: 'pr-fast',
      ciBusy: false,
      ciReport: {
        target: 'pr-fast',
        status: 'pass',
        board: 'board.epcb2',
        stages: [{ stage_id: 'S3:physics', status: 'pass', findings: [] }],
      },
      ciEmitters: {
        pr_comment_md: '# PR Signoff',
        sarif_json: '{"version":"2.1.0"}',
        junit_xml: '<testsuite/>',
      },
    });
    v.ciBinding = ctx.captureSignoffBinding();
    ctx.Router.updateToolbar();

    return {
      document,
      ctx,
      downloads,
      banners,
      errorBanners,
      verifySpy,
      setVerifyImpl(fn) { verifyImpl = fn; },
    };
  }

  test('blocks re-entry across primary and menu exports, disables all 4 triggers with aria-busy, preserves selection', async () => {
    const env = setupSignoff();
    const d = deferred();
    env.setVerifyImpl(() => d.promise);

    const initialSelection = env.ctx.AppStore.selection;
    const primaryBtn = env.document.querySelector('#edsWsPrimarySlot button');
    expect(primaryBtn.textContent).toBe('导出预检报告');
    expect(primaryBtn.disabled).toBe(false);

    // Click primary export button while verifyCanvasBeforeWrite is pending
    primaryBtn.click();
    await flushMicrotasks();

    const busyPrimary = env.document.querySelector('#edsWsPrimarySlot button');
    const btnCopy = env.document.getElementById('btnSoCopyPrMd');
    const btnSarif = env.document.getElementById('btnSoDlSarif');
    const btnJunit = env.document.getElementById('btnSoDlJunit');

    expect(busyPrimary.disabled).toBe(true);
    expect(busyPrimary.textContent).toBe('导出中…');
    expect(busyPrimary.getAttribute('aria-busy')).toBe('true');
    for (const item of [btnCopy, btnSarif, btnJunit]) {
      expect(item.disabled).toBe(true);
      expect(item.getAttribute('aria-busy')).toBe('true');
    }

    // Attempt re-entry via primary and menu triggers
    busyPrimary.click();
    btnCopy.click();
    btnSarif.click();
    btnJunit.click();
    await flushMicrotasks();
    expect(env.verifySpy).toHaveBeenCalledTimes(1);
    expect(env.ctx.AppStore.selection).toBe(initialSelection);

    d.resolve(true);
    await flushMicrotasks();

    expect(env.downloads).toHaveLength(1);
    const donePrimary = env.document.querySelector('#edsWsPrimarySlot button');
    expect(donePrimary.disabled).toBe(false);
    expect(donePrimary.textContent).toBe('导出预检报告');
    expect(donePrimary.hasAttribute('aria-busy')).toBe(false);
    for (const id of ['btnSoCopyPrMd', 'btnSoDlSarif', 'btnSoDlJunit']) {
      const el = env.document.getElementById(id);
      expect(el.disabled).toBe(false);
      expect(el.hasAttribute('aria-busy')).toBe(false);
    }
  });

  test('menu export disables all four triggers and recovers cleanly on error', async () => {
    const env = setupSignoff();
    const d = deferred();
    env.setVerifyImpl(() => d.promise);

    env.document.getElementById('btnSoDlSarif').click();
    await flushMicrotasks();

    const busyPrimary = env.document.querySelector('#edsWsPrimarySlot button');
    expect(busyPrimary.disabled).toBe(true);
    expect(busyPrimary.textContent).toBe('导出中…');
    expect(busyPrimary.getAttribute('aria-busy')).toBe('true');
    for (const id of ['btnSoCopyPrMd', 'btnSoDlSarif', 'btnSoDlJunit']) {
      const el = env.document.getElementById(id);
      expect(el.disabled).toBe(true);
      expect(el.getAttribute('aria-busy')).toBe('true');
    }

    // Force an error after host check resolves
    env.ctx.downloadTextBlob = () => { throw new Error('disk full'); };
    d.resolve(true);
    await flushMicrotasks();

    expect(env.errorBanners).toHaveLength(1);
    expect(env.errorBanners[0].prefix).toBe('下载 SARIF 报告失败');
    const donePrimary = env.document.querySelector('#edsWsPrimarySlot button');
    expect(donePrimary.disabled).toBe(false);
    expect(donePrimary.textContent).toBe('导出预检报告');
    expect(donePrimary.hasAttribute('aria-busy')).toBe(false);
    for (const id of ['btnSoCopyPrMd', 'btnSoDlSarif', 'btnSoDlJunit']) {
      const el = env.document.getElementById(id);
      expect(el.disabled).toBe(false);
      expect(el.hasAttribute('aria-busy')).toBe(false);
    }
  });
});
