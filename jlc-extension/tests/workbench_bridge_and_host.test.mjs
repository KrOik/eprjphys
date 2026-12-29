// @vitest-environment node
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const EXT_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const WORKBENCH_BRIDGE_JS = path.join(EXT_DIR, 'iframe/src/js/workbench_bridge.js');
const BRIDGE_PROTOCOL_JS = path.join(EXT_DIR, 'iframe/src/js/bridge_protocol.js');
const DIST_INDEX_JS = path.join(EXT_DIR, 'dist/index.js');
const EXTENSION_JSON = path.join(EXT_DIR, 'extension.json');

function readBridge() {
  return `${readFileSync(BRIDGE_PROTOCOL_JS, 'utf8')}\n${readFileSync(WORKBENCH_BRIDGE_JS, 'utf8')}`;
}

function readDistIndex() {
  return readFileSync(DIST_INDEX_JS, 'utf8');
}

describe('WorkbenchBridge and extension host lifecycle contracts', () => {
  it('checks document source, save, and export on panel restore', async () => {
    const state = {
      loadedDocumentUuid: 'doc',
      loadedBoardIdentity: { projectUuid: 'p' },
      boardToken: 'B',
    };
    let live = 'B';
    let uuid = 'doc';
    let writes = 0;
    let saves = 0;
    let exportsCount = 0;
    let saveOK = true;

    const sandbox = {
      state,
      readEdaProjectContext: async () => ({ documentUuid: uuid, projectUuid: 'p', hasOpenPcb: true }),
      verifyCanvasBeforeWrite: async () => {},
      markCanvasDirty: () => { state.boardDirty = true; },
      handleReadCurrentPcb: async () => {
        exportsCount++;
        state.boardToken = live;
        state.boardDirty = false;
        return { board_token: live };
      },
      eda: {
        sys_FileManager: {
          getDocumentSource: async () => live,
          setDocumentSource: async (s) => { writes++; live = s; return true; },
        },
        pcb_Document: { save: async () => { saves++; return saveOK; } },
      },
    };
    vm.createContext(sandbox);
    const wb = vm.runInContext(`${readBridge()}\n;WorkbenchBridge;`, sandbox);

    const cmd = {
      action: 'restore',
      board_token: 'B',
      expected_source: 'B',
      restore_source: 'A',
      document_uuid: 'doc',
      project_uuid: 'p',
    };

    const snap = await wb.execute({ ...cmd, action: 'mirror' });
    expect(snap.document_source).toBe('B');

    uuid = 'other';
    expect((await wb.execute(cmd)).ok).toBe(false);

    uuid = 'doc';
    live = 'user edits';
    expect((await wb.execute(cmd)).ok).toBe(false);
    expect(writes).toBe(0);

    live = 'B';
    saveOK = false;
    expect((await wb.execute(cmd)).ok).toBe(false);
    expect(state.boardDirty).toBe(true);
    expect(exportsCount).toBe(1);

    saveOK = true;
    const retry = await wb.execute(cmd, true);
    expect(retry.ok).toBe(true);
    expect(writes).toBe(1);

    live = 'B';
    state.boardToken = 'B';
    state.boardDirty = false;
    const result = await wb.execute(cmd);
    expect(result.ok).toBe(true);
    expect(result.source_verified).toBe(true);
    expect(result.board_token).toBe('A');
    expect(saves).toBe(3);
    expect(exportsCount).toBe(3);
    expect(state.txRunning).toBe(false);

    expect((await wb.execute(cmd)).ok).toBe(false);
    expect(writes).toBe(2);
  });

  it('executes allowed native panel actions and rejects wrong document or unknown actions', async () => {
    const state = {
      loadedDocumentUuid: 'doc',
      loadedBoardIdentity: { projectUuid: 'project' },
      boardToken: 'token',
    };
    const Router = { order: ['versions'], navigate(ws) { this.ws = ws; }, current() { return this.ws; } };
    const sandbox = {
      window: {},
      state,
      MIL_PER_MM: 1 / 0.0254,
      Router,
      eda: {
        dmt_EditorControl: {
          zoomTo(x) {
            expect(Math.round(x)).toBe(100);
            return true;
          },
        },
      },
      readEdaProjectContext: async () => ({
        documentUuid: 'doc', projectUuid: 'project', hasOpenPcb: true,
      }),
      collectHostDrcForSignoff: async () => ({ ok: true, count: 2 }),
      buildRuleOverridesPayload: () => ({ rule: 1 }),
      ManifestRulesEditor: { getLayoutLimitsPayload: () => ({ limit: 42 }) },
      handleReadCurrentPcb: async () => ({ board_token: 'token' }),
    };
    vm.createContext(sandbox);
    const wb = vm.runInContext(`${readBridge()}\n;WorkbenchBridge;`, sandbox);

    const params = {
      document_uuid: 'doc',
      project_uuid: 'project',
      workspace: 'versions',
      x_mm: 2.54,
      y_mm: 0,
    };
    for (const action of ['current', 'mirror', 'native', 'thresholds', 'focus', 'zoom']) {
      const reply = await wb.execute({ ...params, action });
      expect(reply.ok).toBe(true);
    }

    const wrong = { ...params, action: 'zoom', document_uuid: 'other' };
    expect((await wb.execute(wrong)).ok).toBe(false);
    expect((await wb.execute({ ...params, action: 'eval' })).ok).toBe(false);
  });

  it('suspends local host polling when remote workbench is active and resumes on local switch', async () => {
    const local = 'http://127.0.0.1:49620';
    const remote = 'https://solver.example';
    const key = 'eprjphys_bridge_url';
    const remember = `${key}_remember_remote`;
    const store = new Map([[key, remote], [remember, remote]]);
    let pollHost;
    let poll;
    let close;
    let origin = local;
    const busListeners = new Map();
    const mockWindow = {
      localStorage: { getItem: (k) => store.get(k), removeItem: (k) => store.delete(k) },
      addEventListener: (_ev, fn) => { close = fn; },
    };
    const requests = [];
    const eda = {
      sys_MessageBus: {
        subscribe: (topic, fn) => { busListeners.set(topic, fn); },
        publish: (topic, msg) => busListeners.get(topic)?.(msg),
      },
      dmt_SelectControl: {
        getCurrentDocumentInfo: async () => ({
          documentType: 3, uuid: 'pcb', parentProjectUuid: 'project',
        }),
      },
      sys_ClientUrl: {
        request: async (url) => {
          requests.push(url);
          return { ok: true, service: 'eprjphys-daemon' };
        },
      },
    };
    const timer = (fn) => {
      if (fn.name === 'pollHost') pollHost = fn;
      if (fn.name === 'poll') poll = fn;
    };

    const host = new Function('window', 'eda', 'setTimeout', `${readDistIndex()};return edaEsbuildExportName;`)(
      mockWindow,
      eda,
      timer,
    );
    const panel = new Function(
      'window',
      'eda',
      'setTimeout',
      'getValidatedBridgeBase',
      'bridgeRequest',
      "const CLIENT_ID='ui',BUILD_STAMP='test',DEFAULT_BRIDGE_URL='http://127.0.0.1:49620',"
      + 'state={connected:true},hasEda=()=>true,isLoopbackEndpointUrl=s=>s===DEFAULT_BRIDGE_URL,'
      + "readEdaProjectContext=async()=>({hasOpenPcb:true,documentUuid:'pcb',projectUuid:'project'});"
      + `${readBridge()};return WorkbenchBridge;`,
    )(mockWindow, eda, timer, () => origin, async (p) => { requests.push(origin + p); return {}; });

    host.activate();
    await pollHost();
    await host.sendBridgeHeartbeat();
    await host.sendBridgeHeartbeat(local);
    expect(requests).toEqual([]);

    store.clear();
    panel.beforeSwitch(remote);
    origin = remote;
    await pollHost();
    expect(requests).toEqual([]);

    panel.beforeSwitch(local);
    origin = local;
    await pollHost();
    expect(requests.some((url) => url.endsWith('/register'))).toBe(true);

    panel.start();
    await poll();
    requests.length = 0;

    panel.beforeSwitch(remote);
    origin = remote;
    await pollHost();
    await poll();
    await pollHost();
    expect(requests).toEqual([`${local}/api/v1/sessions/disconnect`, `${local}/api/v1/sessions/disconnect`]);

    panel.beforeSwitch(local);
    origin = local;
    await poll();
    expect(requests.at(-1).endsWith('/heartbeat')).toBe(true);

    close();
    await host.deactivate();
    expect(requests.every((url) => url.startsWith(`${local}/`))).toBe(true);

    requests.length = 0;
    eda.sys_MessageBus = undefined;
    eda.sys_IFrame = { openIFrame: async () => true };
    host.activate();
    await host.eprjphysWorkbenchReveal();
    expect(requests.every((url) => url === `${local}/status`)).toBe(true);

    requests.length = 0;
    const origNow = Date.now;
    const now = origNow();
    Date.now = () => now + 30000;
    try {
      await pollHost();
      await host.deactivate();
      expect(requests).toEqual([]);
    } finally {
      Date.now = origNow;
    }
  });

  it('handles host handoff, document switch, presence pause, and reconnect cleanly', async () => {
    const manifest = JSON.parse(readFileSync(EXTENSION_JSON, 'utf8'));
    expect(manifest.activationEvents.onStartupFinished).toBeTruthy();

    let tick;
    let presence;
    let close;
    let command;
    let exported = 0;
    let uploaded = 0;
    let reply;
    let doc = { documentType: 3, uuid: 'A', parentProjectUuid: 'P' };
    const live = new Set();

    const eda = {
      dmt_SelectControl: { getCurrentDocumentInfo: async () => doc },
      sys_FileManager: {
        getDocumentFile: async () => {
          exported++;
          doc = { ...doc, uuid: 'B' };
          return new globalThis.Blob(['old']);
        },
      },
      sys_IFrame: {
        openIFrame: async (...args) => {
          close = args.at(-1).buttonCallbackFn;
          return true;
        },
      },
      sys_MessageBus: { subscribe: (_t, callback) => { presence = callback; } },
      sys_ClientUrl: {
        request: async (url, _method, body) => {
          const req = JSON.parse(body || '{}');
          if (url.endsWith('/status')) return { service: 'eprjphys-daemon' };
          if (url.endsWith('/register')) live.add(req.document_uuid);
          if (url.endsWith('/disconnect')) live.clear();
          if (url.endsWith('/inspect')) uploaded++;
          if (url.endsWith('/heartbeat')) {
            if (req.workbench_result) reply = req.workbench_result;
            const next = command;
            command = null;
            return { ok: true, workbench_command: next };
          }
          return { ok: true };
        },
      },
    };
    const timer = (fn) => {
      if (fn.name === 'pollHost') tick = fn;
      return 1;
    };

    const host = new Function(
      'eda',
      'setTimeout',
      'clearTimeout',
      `${readDistIndex()};return edaEsbuildExportName;`,
    )(eda, timer, () => {});

    host.activate();
    await tick();
    expect([...live]).toEqual(['A']);
    expect(close).toBeUndefined();

    command = { action: 'mirror', id: 'm', project_uuid: 'P', document_uuid: 'A' };
    await tick();
    expect(exported).toBe(1);
    expect(uploaded).toBe(0);
    expect(reply.ok).toBe(false);

    await tick();
    expect([...live]).toEqual(['B']);

    await host.eprjphysWorkbenchReveal();
    presence('online');
    await tick();
    expect(live.size).toBe(0);

    close('close');
    await tick();
    expect([...live]).toEqual(['B']);

    doc = { ...doc, documentType: 1 };
    await tick();
    expect(live.size).toBe(0);

    await host.deactivate();
  });
});
