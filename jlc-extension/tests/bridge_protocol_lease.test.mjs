// @vitest-environment node
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { JSDOM } from 'jsdom';
import { expect, test, vi } from 'vitest';
import { boardZip } from './board_zip.mjs';

const extUrl = (rel) => new URL('../' + rel, import.meta.url);
const readLf = (rel) => readFileSync(extUrl(rel), 'utf8').replaceAll('\r\n', '\n');

test('single source of truth: dist/index.js and iframe partials contain zero drifted duplicates', () => {
  const protocolSrc = readLf('iframe/src/js/bridge_protocol.js');
  const workerSrc = readLf('iframe/src/js/board_load_worker.js');
  const hostSrc = readLf('src/index.js');
  const builtHost = readLf('dist/index.js');
  const wbSrc = readLf('iframe/src/js/workbench_bridge.js');
  const clientSrc = readLf('iframe/src/js/bridge_client.js');
  const boardSrc = readLf('iframe/src/js/physics_board.js');

  const includeRe = /^\s*(?:\/\/\s*|\/\*\s*)?@@include ([A-Za-z0-9_./-]+)(?:\s*\*\/)?\s*$/;
  const expandHostPartials = (srcText) =>
    srcText
      .split('\n')
      .map((line) => {
        const m = includeRe.exec(line);
        if (!m) return line;
        const partial = readLf('src/' + m[1]);
        return partial.endsWith('\n') ? partial.slice(0, -1) : partial;
      })
      .join('\n');
  const expandedHostSrc = expandHostPartials(hostSrc);

  expect(hostSrc).toContain('/* @@bridge-protocol */');
  expect(hostSrc).toContain('/* @@board-load-worker */');
  for (const forbidden of [
    'PANEL_PRESENCE_TTL_MS',
    'fnv1aSliceHash',
    'fastEditorFingerprint',
    'canonicalizeEditorJsonl',
    'sameEditorSourceStreaming',
    'createHostLeaseCoordinator(',
  ]) {
    if (forbidden === 'createHostLeaseCoordinator(') {
      expect(expandedHostSrc).toContain('BridgeProtocol.createHostLeaseCoordinator()');
    } else {
      expect(expandedHostSrc).not.toContain(forbidden);
    }
  }

  for (const partial of [wbSrc, clientSrc, boardSrc]) {
    expect(partial).not.toContain('canonicalizeEditorJsonl');
    expect(partial).not.toContain('sameEditorSourceStreaming');
    expect(partial).not.toContain('VOLATILE_NATIVE_TYPES');
    expect(partial).not.toContain('0x06054b50');
  }

  const [, start, rest] = protocolSrc.split(/(\/\/ BEGIN shared bridge protocol)/);
  expect(start).toBe('// BEGIN shared bridge protocol');
  const [sharedBody] = rest.split('// END shared bridge protocol');
  const [, workerStart, workerRest] = workerSrc.split(/(\/\/ BEGIN shared board load worker)/);
  expect(workerStart).toBe('// BEGIN shared board load worker');
  const [sharedWorkerBody] = workerRest.split('// END shared board load worker');
  const expectedBuiltHost = expandedHostSrc
    .split('\n')
    .map((line) => {
      const trimmed = line.trim();
      if (trimmed === '/* @@bridge-protocol */') return sharedBody.replace(/^\n+/, '').trimEnd();
      if (trimmed === '/* @@board-load-worker */') return sharedWorkerBody.replace(/^\n+/, '').trimEnd();
      return line;
    })
    .join('\n');
  expect(builtHost).toBe(expectedBuiltHost);
});

test('envelope packing and unpacking parity across BridgeProtocol, host, bridge_client, and task_module', async () => {
  const dom = new JSDOM('<!doctype html><input id="bridgeUrl"><span id="cfgTechSummary"></span>', {
    url: 'http://127.0.0.1/',
  });
  vi.stubGlobal('window', dom.window);
  vi.stubGlobal('document', dom.window.document);
  vi.stubGlobal('localStorage', dom.window.localStorage);

  const { BridgeProtocol } = await import('panel:protocol');
  const { default: host } = await import('panel:host');
  const bridge = await import('panel:bridge');
  const { eprjphysTaskModule: task } = await import('panel:task');

  const packers = [
    ['BridgeProtocol', BridgeProtocol.packJsonEnvelope, BridgeProtocol.unpackJsonEnvelope],
    ['host', host.packJsonEnvelope, host.unpackJsonEnvelope],
    ['bridge_client', bridge.packJsonEnvelope, bridge.unpackJsonEnvelope],
    ['task_module', task.packEnvelope, task.unpackEnvelope],
  ];

  const cases = [
    ['eprjphysResultJson', { ok: true, board_token: 'tok-1', nested: { a: [1, 2] } }, false],
    ['eprjphysResultJson', { ok: true, board_token: 'tok-1' }, true],
    ['eprjphysArrayJson', ['netA', 'netB', { x: 1 }], false],
    ['eprjphysArrayJson', ['netA', 'netB'], true],
    ['eprjphysScalarJson', 'plain-string', false],
    ['eprjphysNullJson', null, false],
    ['eprjphysBoolJson', false, false],
  ];

  for (const [key, payload, statusOnly] of cases) {
    const reference = BridgeProtocol.packJsonEnvelope(key, payload, statusOnly);
    if (Array.isArray(payload) && !statusOnly) {
      expect(reference).toEqual({ value: payload, [key]: JSON.stringify(payload) });
    }
    for (const [label, pack, unpack] of packers) {
      const packed = pack(key, payload, statusOnly);
      expect(packed, label + ' pack parity').toEqual(reference);
      const unpacked = unpack({ unrelated: 'ignored', ...packed }, 'missingKey', key, 'fallbackKey');
      expect(unpacked, label + ' unpack parity').toEqual(payload);
    }
  }

  for (const [label, , unpack] of packers) {
    const passthrough = { ok: true, plain: 42 };
    expect(unpack(passthrough, 'eprjphysResultJson'), label).toBe(passthrough);
    expect(unpack(null, 'eprjphysResultJson'), label).toBeNull();
    expect(() => unpack({ eprjphysResultJson: '{broken-json' }, 'eprjphysResultJson'), label)
      .toThrowError(expect.objectContaining({ code: 'BRIDGE_RESPONSE_ENVELOPE_INVALID' }));
  }
  dom.window.close();
});

test('editor-source fingerprint parity: host background mirror preserves volatile-regenerated native source', async () => {
  const { BridgeProtocol } = await import('panel:protocol');
  const { default: host } = await import('panel:host');

  const buildNativePcb = ({ width, ticket, layer = 1, fillId = '1234567890abcdef', coord = 2.0, trailingPipe = true }) => [
    `{"type":"DOCHEAD","ticket":${ticket}}||{"docType":"PCB","uuid":"pcb_1","client":"cli_${ticket}","version":"${ticket}","editVersion":"4.1.${ticket}","updateTime":${1700000000 + ticket}}|`,
    `{"type":"ACTIVE_LAYER"}||{"layerId":${layer}}|`,
    `{"type":"CANVAS"}||{"zoom":${1 + ticket * 0.1},"x":${ticket}}|`,
    `{"type":"POURED","id":"p1"}||{"pourFill":[{"path":[[1,${coord},3]],"id":"${fillId}"}]}|`,
    `{"type":"LINE","ticket":${ticket},"id":"l1"}||{"width":${width},"netName":"VCC","layerId":1}` + (trailingPipe ? '|' : ''),
  ].join('\n');

  const snapBeforeExport = buildNativePcb({ width: 10, ticket: 1, layer: 1, fillId: 'aaaa1111bbbb2222', coord: 2.0 });
  const snapAfterExportVolatileOnly = buildNativePcb({
    width: 10,
    ticket: 9,
    layer: 2,
    fillId: 'cccc3333dddd4444',
    coord: 2.0000000002,
    trailingPipe: false,
  }) + '\r\n';
  const snapEditedTrace = buildNativePcb({ width: 14, ticket: 9 });

  expect(BridgeProtocol.sameEditorSource(snapBeforeExport, snapAfterExportVolatileOnly)).toBe(true);
  expect(host.sameEditorSource(snapBeforeExport, snapAfterExportVolatileOnly)).toBe(true);
  expect(BridgeProtocol.sameEditorSource(snapBeforeExport, snapEditedTrace)).toBe(false);
  expect(host.sameEditorSource(snapBeforeExport, snapEditedTrace)).toBe(false);

  // Verify host background `mirror` actually retains editor_source when EasyEDA bumps
  // volatile DOCHEAD/CANVAS fields during getDocumentFile(), and drops it on real edits.
  let pollHostFn = null;
  let sourceReads = 0;
  let postExportSource = snapAfterExportVolatileOnly;
  let pendingCommand = { id: 'cmd-1', action: 'mirror', document_uuid: 'pcb_1', project_uuid: 'proj_1' };
  const inspectPayloads = [];
  const rawZip = boardZip({ 'PCB/board.epcb2': snapBeforeExport });

  vi.stubGlobal('setTimeout', (fn) => {
    if (fn.name === 'pollHost') pollHostFn = fn;
    return 1;
  });
  vi.stubGlobal('clearTimeout', () => {});
  vi.stubGlobal('eda', {
    dmt_SelectControl: {
      getCurrentDocumentInfo: async () => ({ documentType: 3, uuid: 'pcb_1', parentProjectUuid: 'proj_1' }),
    },
    dmt_Pcb: {
      getCurrentPcbInfo: async () => ({ uuid: 'pcb_1', name: 'MainBoard', parentProjectUuid: 'proj_1' }),
    },
    sys_FileManager: {
      getDocumentSource: async () => (++sourceReads % 2 === 1 ? snapBeforeExport : postExportSource),
      getDocumentFile: async () => ({ name: 'MainBoard.epro2', arrayBuffer: async () => rawZip }),
    },
    sys_ClientUrl: {
      request: async (url, _method, body) => {
        const req = body ? JSON.parse(body) : {};
        if (url.endsWith('/status')) return { status: 200, data: { ok: true, service: 'eprjphys-daemon' } };
        if (url.endsWith('/inspect')) {
          inspectPayloads.push(req);
          return { status: 200, data: { ok: true, board_token: 'tok-' + inspectPayloads.length } };
        }
        if (url.endsWith('/heartbeat')) {
          const cmd = pendingCommand;
          pendingCommand = null;
          return { status: 200, data: { ok: true, workbench_command: cmd } };
        }
        return { status: 200, data: { ok: true } };
      },
    },
  });

  host.activate();
  assert.ok(pollHostFn);
  await pollHostFn();
  expect(inspectPayloads).toHaveLength(1);
  expect(inspectPayloads[0].editor_source).toBe(snapBeforeExport);

  // Real edit during export must drop editor_source so mismatched source is never paired with the ZIP.
  postExportSource = snapEditedTrace;
  pendingCommand = { id: 'cmd-2', action: 'mirror', document_uuid: 'pcb_1', project_uuid: 'proj_1' };
  await pollHostFn();
  expect(inspectPayloads).toHaveLength(2);
  expect(inspectPayloads[1].editor_source).toBeUndefined();
  await host.deactivate();
});

test('single-owner lease coordination prevents split-brain dual-polling across long commands, busy solves, and multi-panel lifecycle', async () => {
  vi.useFakeTimers();
  const noop = () => {};
  const busListeners = new Set();
  const hostCalls = [];
  const panelCalls = [];
  let hostPoll = null;
  let panelPoll = null;
  let commandGate = null;
  let queuedPanelCommand = null;

  const dom = new JSDOM('<!doctype html>', { url: 'http://127.0.0.1/' });
  vi.stubGlobal('window', dom.window);
  vi.stubGlobal('document', dom.window.document);
  vi.stubGlobal('localStorage', dom.window.localStorage);

  const realSetTimeout = globalThis.setTimeout;
  vi.stubGlobal('setTimeout', (fn, ms) => {
    if (fn.name === 'pollHost') {
      hostPoll = fn;
      return 101;
    }
    if (fn.name === 'poll') {
      panelPoll = fn;
      return 202;
    }
    return realSetTimeout(fn, ms);
  });

  const edaStub = {
    sys_MessageBus: {
      subscribe: (_topic, cb) => {
        busListeners.add(cb);
        return { unsubscribe: () => busListeners.delete(cb) };
      },
      publish: (_topic, msg) => {
        for (const cb of busListeners) cb(msg);
      },
    },
    dmt_SelectControl: {
      getCurrentDocumentInfo: async () => ({ documentType: 3, uuid: 'pcb_live', parentProjectUuid: 'proj_live' }),
    },
    dmt_Pcb: {
      getCurrentPcbInfo: async () => ({ uuid: 'pcb_live', name: 'LiveBoard', parentProjectUuid: 'proj_live' }),
    },
    sys_ClientUrl: {
      request: async (url) => {
        hostCalls.push(new URL(url).pathname);
        if (url.endsWith('/status')) return { status: 200, data: { ok: true, service: 'eprjphys-daemon' } };
        return { status: 200, data: { ok: true } };
      },
    },
  };
  vi.stubGlobal('eda', edaStub);

  const { default: host } = await import('panel:host');
  const { BridgeProtocol } = host;

  const { state, ...syncUtils } = await import('panel:sync-utils');
  Object.assign(state, {
    connected: true,
    bridgeGeneration: 1,
    boardDirty: false,
    boardToken: 'tok-live',
    loadedDocumentUuid: 'pcb_live',
    loadedBoardIdentity: { projectUuid: 'proj_live', documentUuid: 'pcb_live' },
    documentUuid: 'pcb_live',
    projectUuid: 'proj_live',
    activeBusyTasks: 0,
    txRunning: false,
  });
  for (const [k, v] of Object.entries({
    ...syncUtils,
    state,
    CLIENT_ID: 'eprjphys-ui-panelA',
    BUILD_STAMP: 'test',
    DEFAULT_BRIDGE_URL: 'http://127.0.0.1:49620',
    hasEda: () => true,
    isLoopbackEndpointUrl: (u) => String(u).startsWith('http://127.0.0.1'),
    getValidatedBridgeBase: () => 'http://127.0.0.1:49620',
    readEdaProjectContext: async () => ({
      hasEda: true,
      hasOpenPcb: true,
      hasOpenProject: true,
      documentUuid: 'pcb_live',
      projectUuid: 'proj_live',
      boardName: 'LiveBoard',
      projectName: 'LiveProj',
    }),
    collectHostDrcForSignoff: async () => {
      if (commandGate) await commandGate;
      return { ok: true, count: 0, violations: [] };
    },
    bridgeRequest: async (path) => {
      panelCalls.push(path);
      if (path === '/api/v1/sessions/heartbeat') {
        const cmd = queuedPanelCommand;
        queuedPanelCommand = null;
        return { ok: true, workbench_command: cmd };
      }
      return { ok: true };
    },
    $: () => ({ appendChild: noop }),
    showBanner: noop,
    showErrorBanner: noop,
    TopologyWorkbench: { invalidate: noop, markStale: noop },
    AppStore: { refresh: noop, clearSelection: noop },
    updateDirtyUi: noop,
    hideCanvasTooltip: noop,
    renderParseWarningsBar: noop,
    updateCachePill: noop,
    updateRailsTabBadge: noop,
    renderHeatmap: noop,
    renderRightPane: noop,
    renderLayerTabs: noop,
    renderKpis: noop,
    clearEdaHighlights: noop,
    setParseWarnings: noop,
  })) {
    vi.stubGlobal(k, v);
  }
  const { WorkbenchBridge } = await import('panel:sync');

  // 1. Panel closed -> background host polls and registers cleanly.
  host.activate();
  await hostPoll();
  expect(hostCalls).toEqual(['/status', '/api/v1/sessions/register', '/api/v1/sessions/heartbeat']);

  // 2. Panel starts WITHOUT host.eprjphysWorkbenchReveal() (e.g. worker reload or early boot):
  //    Host must still recognize the panel's online lease and disconnect immediately on next tick!
  hostCalls.length = 0;
  WorkbenchBridge.start();
  await panelPoll();
  expect(panelCalls).toEqual(['/api/v1/sessions/register', '/api/v1/sessions/heartbeat']);

  await hostPoll();
  expect(hostCalls).toEqual(['/api/v1/sessions/disconnect']);

  // 3. Even 30s later (> 2x the old 14s TTL), active lease (45s) keeps host suspended (zero split-brain).
  hostCalls.length = 0;
  await vi.advanceTimersByTimeAsync(30000);
  await hostPoll();
  expect(hostCalls).toEqual([]);

  // 4. Long foreground command (65s > 4x old 14s TTL and > 45s active TTL) renews busy lease every 10s:
  //    Host must NEVER jump in mid-command!
  let releaseGate;
  commandGate = new Promise((resolve) => { releaseGate = resolve; });
  queuedPanelCommand = { id: 'long-drc', action: 'native', document_uuid: 'pcb_live', project_uuid: 'proj_live' };
  const inflightPoll = panelPoll();
  await vi.advanceTimersByTimeAsync(65000);
  await hostPoll();
  expect(hostCalls).toEqual([]);
  releaseGate();
  await inflightPoll;
  await panelPoll(); // delivers reply

  // 5. Multi-panel isolation + sequence monotonicity: a second panel disconnecting or stale seq
  //    must NOT clobber Panel A's active lease!
  const panelB = BridgeProtocol.createPanelLeasePublisher({
    clientId: 'eprjphys-ui-panelB',
    publish: (m) => edaStub.sys_MessageBus.publish(BridgeProtocol.PANEL_PRESENCE_TOPIC, m),
  });
  panelB.claimOnline({ documentUuid: 'pcb_live', projectUuid: 'proj_live' });
  panelB.releaseClosed();
  // Inject a stale out-of-order seq=1 offline frame for panelA (whose current seq > 1)
  edaStub.sys_MessageBus.publish(
    BridgeProtocol.PANEL_PRESENCE_TOPIC,
    BridgeProtocol.encodePanelLease({ clientId: 'eprjphys-ui-panelA', mode: 'offline', seq: 1 }),
  );
  await hostPoll();
  expect(hostCalls).toEqual([]);

  // 6. Panel A closes (pagehide) -> deterministic immediate release (0ms wait), host resumes background sync!
  dom.window.dispatchEvent(new dom.window.Event('pagehide'));
  await hostPoll();
  expect(hostCalls).toEqual(['/status', '/api/v1/sessions/register', '/api/v1/sessions/heartbeat']);

  await host.deactivate();
  expect(busListeners.size).toBe(0);
  dom.window.close();
});
