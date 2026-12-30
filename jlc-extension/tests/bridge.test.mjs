import { createHmac, webcrypto } from 'node:crypto';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { version } from '../extension.json';

const home = 'http://127.0.0.1:49620';
const remote = 'https://solver.corp.example:49620';
const saved = 'eprjphys_bridge_url';
const remember = saved + '_remember_remote';

beforeEach(() => {
  vi.resetModules();
  localStorage.clear();
  vi.stubGlobal('renderHeatmap', () => {});
  document.body.innerHTML =
    '<input id="engineBridgeUrl"><span id="cfgTechSummary"></span><div id="cfgConnectEndpointSummary"></div>' +
    '<div id="banner"><div id="bannerBody"></div><div id="bannerActions"></div></div>';
});
afterEach(() => vi.useRealTimers());

test.each([
  ['', home], [':49620', home], ['49620', home], ['0.0.0.0:49620', home],
  [' HTTP://127.0.0.1:49620/ ', home], ['[::1]:49620', 'http://[::1]:49620'],
  ['localhost:8765', 'http://localhost:8765'],
])('normalizes local endpoints %j', async (input, expected) => {
  const api = await import('panel:bridge');
  expect(api.parseEngineEndpointUrl(input)).toBe(expected);
  expect(api.isLoopbackEndpointUrl(input)).toBe(true);
});

test.each(['http://localhost.evil.com:49620', 'https://127.0.0.1', remote, '0',
  '70000', 'http://localhost:0', 'http://localhost:70000', 'http://localhost/path',
  'http://name:token@localhost', 'http://127.0.0.1; echo hi', 'bad url', 'ftp://localhost',
  'http://127.0.0.1?x=1', 'http://localhost#abc'])('never generates shell commands for %j', async url => {
  const api = await import('panel:bridge');
  expect(api.engineSetupCommands(url)).toBeNull();
});

test('a bundled wheel uses the local path and permits all supported interpreters', async () => {
  const api = await import('panel:bridge');
  const file = 'eprjphys-' + version + '-py3-none-any.whl';
  const cmd = api.engineSetupCommands(home, file);
  expect(cmd.install).toBe('uv tool install --python ">=3.11" --reinstall-package eprjphys ".\\' + file + '"');
  expect(cmd.pip).toBe('python -m pip install ".\\' + file + '"');
  expect(api.engineSetupCommands(home, 'bad"; exit')).toEqual(cmd);
  expect(api.buildLoopbackFallbackOrigins('https://localhost:49620')).toEqual([home, 'http://localhost:49620']);
  expect(api.buildLoopbackFallbackOrigins(remote)).toEqual([]);
});

test('remote consent is session-only by default, remembered per origin, cleared on return, and blocks plaintext remote HTTP', async () => {
  const api = await import('panel:bridge');
  const modal = vi.fn().mockResolvedValueOnce({ accepted: true, checked: false })
    .mockResolvedValueOnce({ accepted: true, checked: true });
  vi.stubGlobal('openSettingsConfirmModal', modal);
  const showBanner = vi.fn();
  vi.stubGlobal('showBanner', showBanner);
  localStorage.setItem(saved, remote);
  api.initBridgeUrl();
  expect(api.getValidatedBridgeBase()).toBe(home);
  expect(localStorage.getItem(saved)).toBeNull();
  const insecure = 'http://192.168.1.50:49620';
  expect(api.isBlockedPlainHttpRemoteUrl(insecure)).toBe(true);
  expect(api.parseEngineEndpointUrl(insecure)).toBeNull();
  expect(api.classifyEngineEndpoint(insecure)).toBeNull();
  expect(api.classifyEngineEndpoint(remote)).toMatchObject({ isRemotePlainHttp: false, isHttps: true });
  await expect(api.confirmAndApplyBridgeUrl(insecure)).rejects.toMatchObject({
    code: 'REMOTE_PLAIN_HTTP_FORBIDDEN',
  });
  expect(modal).not.toHaveBeenCalled();
  expect(api.getValidatedBridgeBase()).toBe(home);
  expect(localStorage.getItem(saved)).toBeNull();
  expect(localStorage.getItem(remember)).toBeNull();

  // Previously persisted plaintext remote HTTP is rejected on startup and reset to loopback with notice
  localStorage.setItem(saved, insecure);
  localStorage.setItem(remember, insecure);
  api.initBridgeUrl();
  expect(api.getValidatedBridgeBase()).toBe(home);
  expect(localStorage.getItem(saved)).toBeNull();
  expect(localStorage.getItem(remember)).toBeNull();
  expect(document.querySelector('#banner').className).toContain('warn');
  expect(document.querySelector('#bannerBody').textContent).toContain('明文 HTTP');

  // Remote HTTPS endpoint still supports session-only and remembered consent
  const remoteSession = 'https://session.corp.example:49620';
  expect(await api.confirmAndApplyBridgeUrl(remoteSession)).toMatchObject({ accepted: true, persisted: false });
  expect(modal).toHaveBeenCalledWith(expect.objectContaining({
    checkboxLabel: '保存并记住此外部地址', checkboxChecked: false,
  }));
  expect(api.getValidatedBridgeBase()).toBe(remoteSession);
  expect(document.querySelector('#cfgTechSummary').textContent).toContain('仅本次会话');
  expect(document.querySelector('#cfgConnectEndpointSummary').textContent).toContain('仅本次会话');
  expect(localStorage.getItem(remember)).toBeNull();
  api.initBridgeUrl();
  expect(api.getValidatedBridgeBase()).toBe(home);
  expect(await api.confirmAndApplyBridgeUrl(remote)).toMatchObject({ accepted: true, persisted: true });
  expect(localStorage.getItem(remember)).toBe(remote);
  expect(localStorage.getItem(saved)).toBe(remote);
  vi.resetModules();
  const next = await import('panel:bridge');
  next.initBridgeUrl();
  expect(document.querySelector('#engineBridgeUrl').value).toBe(remote);
  expect(document.querySelector('#cfgTechSummary').textContent).toContain('已记住');
  expect(document.querySelector('#cfgConnectEndpointSummary').textContent).toContain('已记住');
  expect((await next.confirmAndApplyBridgeUrl(remote)).persisted).toBe(true);
  expect(modal).toHaveBeenCalledTimes(2);
  await next.confirmAndApplyBridgeUrl(home);
  expect(localStorage.getItem(saved)).toBe(home);
  expect(localStorage.getItem(remember)).toBeNull();
});

test('stale confirmation cannot restore a previous board or override a newer address', async () => {
  const api = await import('panel:bridge');
  const consent = Promise.withResolvers();
  vi.stubGlobal('openSettingsConfirmModal', () => consent.promise);
  api.state.boardToken = 'old-board';
  api.state.analysisCache.set('old-board', {});
  const pending = api.confirmAndApplyBridgeUrl(remote);
  await api.confirmAndApplyBridgeUrl('51234');
  consent.resolve({ accepted: true, checked: true });
  expect(await pending).toMatchObject({ stale: true, accepted: false });
  expect(api.getValidatedBridgeBase()).toBe('http://127.0.0.1:51234');
  expect(api.state.boardToken).toBeNull();
  expect(api.state.analysisCache.size).toBe(0);
  expect(localStorage.getItem(remember)).toBeNull();
});

test('a running transaction keeps its endpoint', async () => {
  const api = await import('panel:bridge');
  api.state.txRunning = true;
  await expect(api.confirmAndApplyBridgeUrl('51234')).rejects.toThrow('画布任务');
  expect(api.getValidatedBridgeBase()).toBe(home);
});

test('vault keys are isolated by origin, including WebViews without SubtleCrypto', async () => {
  vi.stubGlobal('crypto', webcrypto);
  const { VaultSecurity: vault } = await import('panel:bridge');
  const key = vault.getVaultKey();
  expect(key).toMatch(/^[a-f0-9]{64}$/);
  expect(await vault.getVaultKeyForOrigin(home)).toBe(key);
  const keyA = await vault.getVaultKeyForOrigin(remote);
  expect(keyA).not.toBe(key);
  expect(await vault.getVaultKeyForOrigin(remote)).toBe(keyA);
  vi.stubGlobal('crypto', { getRandomValues: webcrypto.getRandomValues.bind(webcrypto) });
  const other = 'https://b.example.com:49620';
  const keyB = await vault.getVaultKeyForOrigin(other);
  expect(new Set([key, keyA, keyB]).size).toBe(3);
  expect(keyB).toBe(createHmac('sha256', Buffer.from(key, 'hex')).update('eprjphys/origin-vault/v1:' + other).digest('hex'));
});

test('the EDA host reads the theme and times out stalled SDK calls', async () => {
  const api = await import('panel:bridge');
  vi.useFakeTimers();
  const read = vi.fn().mockResolvedValueOnce('dark').mockImplementationOnce(() => new Promise(() => {}));
  vi.stubGlobal('eda', { sys_Window: { getCurrentTheme: read } });
  expect(await api.detectHostThemeFromEda()).toBe('dark');
  const pending = api.detectHostThemeFromEda();
  await vi.advanceTimersByTimeAsync(1500);
  expect(await pending).toBeNull();
  expect(read).toHaveBeenCalledTimes(2);
});

test.each([true, false])('background host respects remembered remote = %s', async optedIn => {
  localStorage.setItem(saved, remote);
  if (optedIn) localStorage.setItem(remember, remote);
  const request = vi.fn().mockResolvedValue({ ok: true, status: 200, json: async () => ({ ok: true, version }) });
  vi.stubGlobal('eda', { sys_ClientUrl: { request } });
  const { default: host } = await import('panel:host');
  await host.sendBridgeHeartbeat();
  if (optedIn) {
    expect(request).not.toHaveBeenCalled();
    expect(localStorage.getItem(remember)).toBe(remote);
    expect(localStorage.getItem(saved)).toBe(remote);
  } else {
    expect(request).toHaveBeenCalledWith(home + '/health', 'GET', undefined, expect.any(Object));
    expect(localStorage.getItem(saved)).toBeNull();
  }
});

test('opt-out survives reload, EDA version is awaited, overlay cannot add CSS', async () => {
  vi.useFakeTimers();
  localStorage.setItem('eprjphys.telemetry.enabled', '0');
  localStorage.setItem('eprjphys.telemetry.pending_sync', '1');
  vi.stubGlobal('eda', { sys_Environment: { getVersion: async () => 'v4.2.15' } });
  const { EpTelemetry, EpWatermark } = await import('panel:telemetry');
  expect(EpTelemetry.isEnabled()).toBe(false);
  expect(EpTelemetry.getPrivacyState().local_enabled).toBe(false);
  expect(EpTelemetry.detectHostEdaVersion()).toBe('4.2.x');
  const apply = overlay_data_uri => EpWatermark.applySpec({ overlay_data_uri }).overlay_data_uri;
  expect(apply('data:image/png;base64,AAAA"); background-image:url("https://evil.example/x')).toBe('');
  expect(apply('data:image/png;base64,iVBORw0KGgo=')).toBe('data:image/png;base64,iVBORw0KGgo=');
});

test.each([
  [null, false], ['v0.4.0-dev', false], ['0.3.99', true],
  ['0.4.10+local', false], ['0.5.0', false], ['0.4.x', true],
])('engine %s is checked against the API minimum', async (version, mismatch) => {
  const { engineVersionMismatch } = await import('panel:bridge');
  expect(engineVersionMismatch(version, '0.4.0')).toBe(mismatch);
});

test('thermal capability and basic connectivity have separate minima', async () => {
  const { engineVersionMismatch } = await import('panel:bridge');
  expect(engineVersionMismatch('0.4.0')).toBe(false);
  expect(engineVersionMismatch('0.4.0', '0.4.1')).toBe(true);
});

test('address parsing rejects malformed and plaintext remote HTTP inputs while preserving loopback and HTTPS', async () => {
  const api = await import('panel:bridge');
  for (const [input, expected, local] of [
    ['   ', home, true], ['127.0.0.1:49620', home, true], ['http://0.0.0.0:49620/', home, true],
    ['localhost:49620', 'http://localhost:49620', true], ['HTTPS://localhost:49620/', 'https://localhost:49620', true],
    ['[::1]:49620', 'http://[::1]:49620', true],
    ['8765', 'http://127.0.0.1:8765', true], [':8765', 'http://127.0.0.1:8765', true],
    ['https://192.168.1.50:49620', 'https://192.168.1.50:49620', false],
    ['https://solver.corp.example:49620', 'https://solver.corp.example:49620', false],
  ]) {
    expect(api.parseEngineEndpointUrl(input)).toBe(expected);
    expect(api.isLoopbackEndpointUrl(input)).toBe(local);
  }
  for (const blockedPlainHttp of [
    'http://192.168.1.50:49620',
    '192.168.1.50:49620',
    'http://solver.corp.example:49620',
    'solver.corp.example:49620',
  ]) {
    expect(api.isBlockedPlainHttpRemoteUrl(blockedPlainHttp)).toBe(true);
    expect(api.parseEngineEndpointUrl(blockedPlainHttp)).toBeNull();
    expect(api.isLoopbackEndpointUrl(blockedPlainHttp)).toBe(false);
  }
  for (const bad of ['0', ':0', '70000', ':70000', 'http://localhost:0', 'http://localhost:70000',
    'http://127.0.0.1; echo hi', 'http://name:token@localhost', 'http://localhost/path',
    'bad url', 'bad', 'ftp://127.0.0.1:49620', 'javascript:alert(1)']) {
    expect(api.parseEngineEndpointUrl(bad)).toBeNull();
  }
  expect(api.buildLoopbackFallbackOrigins('https://127.0.0.1:49620')).toEqual([home]);
  expect(api.buildLoopbackFallbackOrigins('http://localhost:49620')).toEqual([home]);
  expect(api.buildLoopbackFallbackOrigins(home)).toEqual([]);
});

test('host relays per-daemon bridge_session_token via MessageBus and iframe attaches X-EprjPhys-Bridge-Token without persisting it', async () => {
  const busListeners = new Set();
  const daemonTokenV1 = 'daemon-session-token-v1-secret-value';
  const daemonTokenV2 = 'daemon-session-token-v2-rotated-value';
  let activeDaemonToken = daemonTokenV1;

  const clientUrlRequest = vi.fn(async (url) => {
    if (url.endsWith('/status')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          service: 'eprjphys-daemon',
          instance_id: 'inst-1',
          bridge_session_token: activeDaemonToken,
        }),
      };
    }
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  });

  vi.stubGlobal('eda', {
    sys_MessageBus: {
      subscribe: (_topic, cb) => {
        busListeners.add(cb);
        return { unsubscribe: () => busListeners.delete(cb) };
      },
      publish: (_topic, msg) => {
        for (const cb of busListeners) cb(msg);
      },
    },
    sys_ClientUrl: { request: clientUrlRequest },
  });

  const { default: host } = await import('panel:host');
  const api = await import('panel:bridge');
  host.activate();

  // Simulate iframe requesting a token via MessageBus or receiving it on a loopback fetch.
  const fetchMock = vi.fn(async (_url, init) => {
    const sent = init?.headers?.['X-EprjPhys-Bridge-Token'];
    if (sent === activeDaemonToken) {
      return {
        ok: true,
        status: 200,
        headers: { get: () => 'application/json' },
        text: async () => JSON.stringify({ ok: true, status: 'alive' }),
      };
    }
    return {
      ok: false,
      status: 403,
      headers: { get: () => 'application/json' },
      text: async () => JSON.stringify({ ok: false, error_code: 'ORIGIN_FORBIDDEN' }),
    };
  });
  vi.stubGlobal('fetch', fetchMock);

  // Initial request gets 403 ORIGIN_FORBIDDEN (no token yet), refreshes via host/ClientUrl, and retries with token v1.
  const first = await api.bridgeRequest('/health', 'GET', null, { baseUrl: home });
  expect(first).toMatchObject({ ok: true, status: 'alive' });
  expect(api.getBridgeSessionToken(home)).toBe(daemonTokenV1);
  expect(fetchMock).toHaveBeenCalledTimes(2);
  expect(fetchMock.mock.calls[1][1].headers['X-EprjPhys-Bridge-Token']).toBe(daemonTokenV1);

  // Daemon restart rotates the session token; iframe refreshes automatically on 403 ORIGIN_FORBIDDEN.
  activeDaemonToken = daemonTokenV2;
  const second = await api.bridgeRequest('/health', 'GET', null, { baseUrl: home });
  expect(second).toMatchObject({ ok: true, status: 'alive' });
  expect(api.getBridgeSessionToken(home)).toBe(daemonTokenV2);
  expect(fetchMock.mock.calls[fetchMock.mock.calls.length - 1][1].headers['X-EprjPhys-Bridge-Token']).toBe(daemonTokenV2);

  // Token must never be written to localStorage.
  for (let i = 0; i < localStorage.length; i += 1) {
    const k = localStorage.key(i);
    const v = localStorage.getItem(k);
    expect(String(v)).not.toContain(daemonTokenV1);
    expect(String(v)).not.toContain(daemonTokenV2);
  }

  await host.deactivate();
});

test('host and iframe share endpoint normalization, build-channel resolution, and client ID generation via BridgeProtocol', async () => {
  const { default: host } = await import('panel:host');
  const api = await import('panel:bridge');
  const { BridgeProtocol } = await import('panel:protocol');

  const cases = [
    ['', home, true],
    [':49620', home, true],
    ['49620', home, true],
    ['0.0.0.0:49620', home, true],
    ['http://0.0.0.0:49620/', home, true],
    ['[::1]:49620', 'http://[::1]:49620', true],
    ['http://[::1]:49620/', 'http://[::1]:49620', true],
    ['localhost:8765', 'http://localhost:8765', true],
    [remote, remote, false],
    ['http://192.168.1.50:49620', null, false],
    ['http://solver.corp.example:49620', null, false],
    ['http://localhost:0', null, false],
    ['http://localhost/path', null, false],
    ['bad url', null, false],
  ];

  for (const [input, expected, expectedLoopback] of cases) {
    expect(host.validateEngineEndpointUrl(input)).toBe(expected);
    expect(api.parseEngineEndpointUrl(input)).toBe(expected);
    expect(BridgeProtocol.parseEngineEndpointUrl(input)).toBe(expected);
    expect(api.isLoopbackEndpointUrl(input)).toBe(expectedLoopback);
    expect(BridgeProtocol.isLoopbackEndpointUrl(input)).toBe(expectedLoopback);
  }

  // Build channel parity for store, verified release, untrusted release, and dev builds.
  const storeMeta = BridgeProtocol.resolveBuildChannel('store', '__EPRJPHYS_ATTESTATION_FP__', undefined, '0.4.3');
  expect(storeMeta).toMatchObject({
    buildChannel: 'store',
    isStoreBuild: true,
    isVerifiedRelease: false,
    isDevBuild: true,
    effectiveVersion: '0.4.3-dev',
  });
  const releaseMeta = BridgeProtocol.resolveBuildChannel(
    'release',
    BridgeProtocol.OFFICIAL_RELEASE_KEY_ID + ':deadbeef',
    BridgeProtocol.OFFICIAL_RELEASE_KEY_ID,
    '0.4.3',
  );
  expect(releaseMeta).toMatchObject({
    buildChannel: 'release',
    isStoreBuild: true,
    isVerifiedRelease: true,
    isDevBuild: false,
    effectiveVersion: '0.4.3',
  });
  const untrustedRelease = BridgeProtocol.resolveBuildChannel('release', 'otherkey:deadbeef', undefined, '0.4.3');
  expect(untrustedRelease).toMatchObject({
    buildChannel: 'dev',
    isStoreBuild: false,
    isVerifiedRelease: false,
    isDevBuild: true,
  });

  expect(BridgeProtocol.generateClientId('eprjphys-ext-')).toMatch(/^eprjphys-ext-[0-9a-f]{12}$/);
  expect(BridgeProtocol.generateClientId('eprjphys-ui-')).toMatch(/^eprjphys-ui-[0-9a-f]{12}$/);
});

test('host, BridgeProtocol, and hot_update validateLoopbackOtaOrigin agree and attach OTA_ORIGIN_NOT_LOOPBACK code', async () => {
  const { default: host } = await import('panel:host');
  const { BridgeProtocol } = await import('panel:protocol');
  const { eprjphysHotUpdate: hotUpdate } = await import('panel:task-runtime');

  for (const [input, expected] of [
    ['http://127.0.0.1:49620/', 'http://127.0.0.1:49620'],
    ['http://localhost:49620', 'http://localhost:49620'],
    ['http://[::1]:49620/', 'http://[::1]:49620'],
  ]) {
    expect(host.validateLoopbackOtaOrigin(input)).toBe(expected);
    expect(BridgeProtocol.validateLoopbackOtaOrigin(input)).toBe(expected);
    expect(hotUpdate.validateLoopbackOtaOrigin(input)).toBe(expected);
  }

  for (const bad of [
    null,
    'https://127.0.0.1:49620',
    'https://example.com',
    'http://192.168.1.50:49620',
    'http://0.0.0.0:49620',
    'http://localhost.evil.com:49620',
    'http://127.0.0.1:0',
    'http://127.0.0.1:70000',
  ]) {
    for (const validator of [
      host.validateLoopbackOtaOrigin,
      BridgeProtocol.validateLoopbackOtaOrigin,
      hotUpdate.validateLoopbackOtaOrigin,
    ]) {
      let caught = null;
      try {
        validator(bad);
      } catch (err) {
        caught = err;
      }
      expect(caught).toBeInstanceOf(Error);
      expect(caught.code).toBe('OTA_ORIGIN_NOT_LOOPBACK');
    }
  }
});

test('background host and foreground panel emit identical native DRC results and board context checks', async () => {
  const payloads = [
    {
      errorCount: 2,
      result: {
        violations: [
          { category: 'Clearance', netName: 'VCC_3V3', layerName: 'TopLayer', title: 'Pad spacing', position: { x: 12.5, y: 34.25 } },
          { errorType: 'Width', net: 'GND', layerId: 2, description: 'Too narrow', x: 5, y: 8 },
        ],
      },
    },
    {
      ok: false,
      violations: [{ name: 'Short', net: 'USB_DP', layer: 'L1', message: 'Short circuit' }],
    },
    { complete: false, count: 0 },
    { drcComplete: false, errors: [] },
    { drcIncomplete: true, errors: [] },
    { cancelled: true, errors: [] },
    { error: 'DRC_TIMEOUT', errors: [] },
    { truncated: true, items: [{ rule: 'R1', message: 'm1' }] },
    { hasMore: true, list: [{ rule: 'R2', message: 'm2' }] },
    { failedItems: 1, violations: [] },
    { state: 'running', violations: [] },
    { state: 'failed', total: 0 },
    { totalCount: 3, violations: [{ rule: 'R3', message: 'only one' }] },
  ];

  const { BridgeProtocol } = await import('panel:protocol');

  for (let i = 0; i < payloads.length; i += 1) {
    const rawPayload = payloads[i];
    let hostReply = null;
    let heartbeatCalls = 0;

    vi.resetModules();
    vi.stubGlobal('hasEda', () => true);
    vi.stubGlobal('eda', {
      dmt_SelectControl: {
        getCurrentDocumentInfo: async () => ({ uuid: 'pcb-1', parentProjectUuid: 'proj-1', documentType: 3, name: 'MainBoard' }),
      },
      dmt_Pcb: {
        getCurrentPcbInfo: async () => ({ uuid: 'pcb-1', parentProjectUuid: 'proj-1', name: 'MainBoard' }),
      },
      dmt_Project: {
        getCurrentProjectInfo: async () => ({ uuid: 'proj-1', friendlyName: 'DemoProj' }),
      },
      pcb_Drc: {
        checkDetailed: async () => rawPayload,
      },
      sys_ClientUrl: {
        request: async (url, _method, body) => {
          if (url.endsWith('/status')) {
            return { ok: true, status: 200, json: async () => ({ ok: true, service: 'eprjphys-daemon' }) };
          }
          if (url.endsWith('/api/v1/sessions/register')) {
            return { ok: true, status: 200, json: async () => ({ ok: true }) };
          }
          if (url.endsWith('/api/v1/sessions/heartbeat')) {
            heartbeatCalls += 1;
            const parsed = JSON.parse(body);
            if (parsed.workbench_result) {
              hostReply = parsed.workbench_result;
              return { ok: true, status: 200, json: async () => ({ ok: true }) };
            }
            return {
              ok: true,
              status: 200,
              json: async () => ({
                ok: true,
                workbench_command: heartbeatCalls === 1
                  ? { id: 'cmd-' + i, action: 'native', document_uuid: 'pcb-1', project_uuid: 'proj-1' }
                  : null,
              }),
            };
          }
          return { ok: true, status: 200, json: async () => ({ ok: true }) };
        },
      },
    });

    const syncMod = await import('panel:sync');
    const fgDrc = await syncMod.collectHostDrcForSignoff();

    const { default: host } = await import('panel:host');
    host.activate();
    for (let tick = 0; tick < 30 && !hostReply; tick += 1) {
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
    await host.deactivate();

    expect(hostReply).not.toBeNull();
    expect(hostReply.ok).toBe(true);
    expect(hostReply.host_drc).toEqual(fgDrc);
    expect(hostReply.host_drc).toEqual(BridgeProtocol.normalizeHostDrcResult(rawPayload));
  }

  // Strict board context check rejects non-PCB tabs and mismatched UUIDs.
  expect(
    await BridgeProtocol.probeActiveBoardContext(
      {
        dmt_SelectControl: { getCurrentDocumentInfo: async () => ({ uuid: 'sch-1', documentType: 1 }) },
        dmt_Pcb: { getCurrentPcbInfo: async () => ({ uuid: 'pcb-1', parentProjectUuid: 'proj-1' }) },
      },
      { strict: true },
    ),
  ).toBeNull();
  expect(
    await BridgeProtocol.probeActiveBoardContext(
      {
        dmt_SelectControl: { getCurrentDocumentInfo: async () => ({ uuid: 'pcb-A', documentType: 3, parentProjectUuid: 'proj-1' }) },
        dmt_Pcb: { getCurrentPcbInfo: async () => ({ uuid: 'pcb-B', parentProjectUuid: 'proj-1' }) },
      },
      { strict: true },
    ),
  ).toBeNull();
  expect(
    await BridgeProtocol.probeActiveBoardContext(
      {
        dmt_SelectControl: { getCurrentDocumentInfo: async () => ({ uuid: 'pcb-1', documentType: 3, parentProjectUuid: 'proj-1', name: 'BoardA' }) },
        dmt_Pcb: { getCurrentPcbInfo: async () => ({ uuid: 'pcb-1', parentProjectUuid: 'proj-1', name: 'BoardA' }) },
        dmt_Project: { getCurrentProjectInfo: async () => ({ uuid: 'proj-1', friendlyName: 'ProjA' }) },
      },
      { strict: true },
    ),
  ).toEqual({
    document_uuid: 'pcb-1',
    project_uuid: 'proj-1',
    board_name: 'BoardA',
    project_name: 'ProjA',
  });
});

