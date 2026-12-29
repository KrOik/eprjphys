// @vitest-environment node
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const JS_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../iframe/src/js');

function readJs(name) {
  return readFileSync(path.join(JS_DIR, name), 'utf8');
}

describe('frontend error UX, truncation, and no-project guidance', () => {
  it('truncates massive class dumps, hides raw JS errors, and guides when no project/PCB is open', async () => {
    const protocolSrc = readJs('bridge_protocol.js');
    const bridgeSrc = readJs('bridge_client.js');
    const boardSrc = readJs('physics_board.js');

    const bannerCalls = [];
    let getDocFileCalled = 0;
    let mockProjectInfo = null;
    let mockPcbInfo = null;
    let mockDocInfo = null;

    function makeEl(id) {
      return {
        id,
        className: '',
        textContent: '',
        innerHTML: '',
        title: '',
        disabled: false,
        value: '',
        style: {},
        classList: { toggle() {}, add() {}, remove() {} },
        appendChild() {},
        addEventListener() {},
        click() {},
      };
    }
    const elements = {};
    function $(id) {
      if (!elements[id]) elements[id] = makeEl(id);
      return elements[id];
    }

    const sandbox = {
      DEFAULT_BRIDGE_URL: 'http://127.0.0.1:49620',
      console,
      setTimeout,
      clearTimeout,
      Date,
      Math,
      JSON,
      Error,
      TypeError,
      ReferenceError,
      SyntaxError,
      String,
      Number,
      Boolean,
      Array,
      Object,
      Set,
      Map,
      RegExp,
      Promise,
      $,
      document: {
        addEventListener: () => {},
        querySelector: () => null,
        querySelectorAll: () => [],
        createElement: (tag) => makeEl(tag),
      },
      window: {},
      navigator: {},
      state: {
        connected: true,
        txRunning: false,
        activeBusyTasks: 0,
        boardToken: null,
        projectUuid: null,
        projectName: '',
        documentUuid: null,
        rails: [],
      },
      SERVE_START_CMD: '步骤 1：启动引擎',
      BUILD_STAMP: 'test',
      CLIENT_ID: 'test-client',
      OTA_LOOPBACK_RE: /^http:\/\/(?:127\.0\.0\.1|localhost)(?::(\d{1,5}))?\/?$/i,
      hasEda: () => true,
      escapeHtml: (s) => String(s),
      scheduleHeatmapRender: () => {},
      renderRightPane: () => {},
      renderKpis: () => {},
      renderLayerTabs: () => {},
      renderHeatmap: () => {},
      hideCanvasTooltip: () => {},
      updateRailsTabBadge: () => {},
      renderParseWarningsBar: () => {},
      AppStore: { refresh() {}, clearSelection() {} },
      TopologyWorkbench: { invalidate() {} },
      eda: {
        dmt_Project: {
          getCurrentProjectInfo: async () => mockProjectInfo,
        },
        dmt_Pcb: {
          getCurrentPcbInfo: async () => mockPcbInfo,
        },
        dmt_SelectControl: {
          getCurrentDocumentInfo: async () => mockDocInfo,
        },
        sys_FileManager: {
          getDocumentFile: async () => {
            getDocFileCalled += 1;
            return null;
          },
        },
      },
      __bannerCalls: bannerCalls,
    };

    vm.createContext(sandbox);
    const combined = `
${protocolSrc}
${bridgeSrc}
${boardSrc}
const _origShowBanner = showBanner;
showBanner = function(msg, level, opts) {
  __bannerCalls.push({ msg, level, opts: opts || {} });
  return _origShowBanner(msg, level, opts);
};
globalThis.__exports = {
  truncateErrorText,
  normalizeError,
  showErrorBanner,
  readEdaProjectContext,
  handleReadCurrentPcb,
};
`;
    vm.runInContext(combined, sandbox);

    const {
      truncateErrorText,
      normalizeError,
      showErrorBanner,
      handleReadCurrentPcb,
    } = sandbox.__exports;

    // 1. Massive class-name dump (200k chars) must truncate fast and never appear in primary message
    const hugeClasses = Array.from({ length: 5000 }, (_, i) => `Com.Example.InternalClassName_${i}`).join('.');
    const t0 = Date.now();
    const normHuge = normalizeError(new TypeError(hugeClasses), '解析工程失败');
    const elapsedMs = Date.now() - t0;
    expect(elapsedMs).toBeLessThanOrEqual(500);
    expect(normHuge.message).not.toContain('InternalClassName');
    expect(normHuge.detail).toContain('已截断');
    expect(normHuge.detail.length).toBeLessThanOrEqual(860);

    // 2. Generic JS ReferenceError must be hidden in detail, with readable Chinese message
    const normRef = normalizeError(new ReferenceError('fooBarWidget is not defined'), '页面交互异常');
    expect(normRef.message).not.toContain('fooBarWidget');
    expect(normRef.message).not.toContain('ReferenceError');
    expect(normRef.detail).toContain('ReferenceError');

    // 3. SyntaxError -> friendly data parse guidance (warn, not scary red err)
    const normSyn = normalizeError(new SyntaxError('Unexpected token < in JSON at position 0'));
    expect(normSyn.code).toBe('INVALID_RESPONSE_FORMAT');
    expect(normSyn.level).toBe('warn');

    // 4. Cyclic object error must never throw
    const cyclic = {};
    cyclic.self = cyclic;
    const cyclicText = truncateErrorText(cyclic, 120);
    expect(typeof cyclicText).toBe('string');
    expect(cyclicText.length).toBeGreaterThan(0);

    // 5. No project open: show guidance without calling getDocumentFile
    bannerCalls.length = 0;
    getDocFileCalled = 0;
    mockProjectInfo = null;
    mockPcbInfo = null;
    mockDocInfo = null;
    await handleReadCurrentPcb({ auto: true, silent: true, guideIfEmpty: true });
    expect(getDocFileCalled).toBe(0);
    expect(bannerCalls).toHaveLength(1);
    expect(bannerCalls[0].level).toBe('info');
    expect(bannerCalls[0].opts.title).toBe('尚未打开工程');

    // 6. Manual sync from a schematic without an open PCB should warn
    bannerCalls.length = 0;
    getDocFileCalled = 0;
    mockProjectInfo = { uuid: 'proj-1', name: 'PowerBoard' };
    mockPcbInfo = null;
    mockDocInfo = { uuid: 'sch-1', documentType: 1, name: 'Sheet1' };
    await handleReadCurrentPcb({ auto: false, silent: false });
    expect(getDocFileCalled).toBe(0);
    expect(bannerCalls).toHaveLength(1);
    expect(bannerCalls[0].level).toBe('warn');
    expect(bannerCalls[0].opts.title).toBe('当前未打开 PCB 页面');
    expect(bannerCalls[0].msg).toContain('PowerBoard');

    // Document can close after a successful probe; SDK sometimes rejects without an Error
    mockPcbInfo = { uuid: 'pcb-1', name: 'Board' };
    for (const reason of [
      undefined,
      null,
      new TypeError("Cannot read properties of undefined (reading 'message')"),
    ]) {
      sandbox.eda.sys_FileManager.getDocumentFile = async () => { throw reason; };
      bannerCalls.length = 0;
      await handleReadCurrentPcb();
      const last = bannerCalls.at(-1);
      expect(last.level).toBe('warn');
      expect(last.msg).toContain('打开工程的 PCB 页面');
      expect(last.msg).toContain('同步并检查');
      expect(last.msg).not.toContain('TypeError');
    }

    for (const reason of [undefined, null, {}, { message: null }]) {
      expect(normalizeError(reason).code).toBe('UNKNOWN_ERROR');
    }

    sandbox.state.connected = false;
    bannerCalls.length = 0;
    await handleReadCurrentPcb();
    expect(bannerCalls).toHaveLength(1);
    expect(bannerCalls[0].opts.actionLabel).toBe('打开引擎状态');
    sandbox.state.connected = true;

    // 7. showErrorBanner respects info.level ('warn' for EDA API unavailable)
    bannerCalls.length = 0;
    showErrorBanner(
      new TypeError("Cannot read properties of undefined (reading 'getDocumentFile')"),
      '读取失败',
    );
    expect(bannerCalls).toHaveLength(1);
    expect(bannerCalls[0].level).toBe('warn');
  });
});
