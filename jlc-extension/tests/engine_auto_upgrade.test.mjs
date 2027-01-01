import { createHash, webcrypto } from 'node:crypto';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { version as extBaseVersion } from '../extension.json';
import engineHtml from '../iframe/src/html/engine.html?raw';
import shellHtml from '../iframe/src/html/shell_body.html?raw';

const byId = (id) => document.getElementById(id);
const localOrigin = 'http://127.0.0.1:49620';

/** Build a minimal valid ZIP archive buffer (PK\x03\x04 ... PK\x05\x06) for wheel verification tests. */
function makeMinimalWheelZip(payloadText = 'eprjphys-wheel-test') {
  const nameBytes = Buffer.from('METADATA', 'utf8');
  const dataBytes = Buffer.from(payloadText, 'utf8');
  const localHeader = Buffer.alloc(30 + nameBytes.length);
  localHeader.writeUInt32LE(0x04034b50, 0); // PK\x03\x04
  localHeader.writeUInt16LE(20, 4);
  localHeader.writeUInt32LE(dataBytes.length, 18);
  localHeader.writeUInt32LE(dataBytes.length, 22);
  localHeader.writeUInt16LE(nameBytes.length, 26);
  nameBytes.copy(localHeader, 30);

  const cdOffset = localHeader.length + dataBytes.length;
  const centralDir = Buffer.alloc(46 + nameBytes.length);
  centralDir.writeUInt32LE(0x02014b50, 0); // PK\x01\x02
  centralDir.writeUInt16LE(20, 4);
  centralDir.writeUInt16LE(20, 6);
  centralDir.writeUInt32LE(dataBytes.length, 20);
  centralDir.writeUInt32LE(dataBytes.length, 24);
  centralDir.writeUInt16LE(nameBytes.length, 28);
  centralDir.writeUInt32LE(0, 42);
  nameBytes.copy(centralDir, 46);

  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0); // PK\x05\x06
  eocd.writeUInt16LE(1, 8);
  eocd.writeUInt16LE(1, 10);
  eocd.writeUInt32LE(centralDir.length, 12);
  eocd.writeUInt32LE(cdOffset, 16);
  eocd.writeUInt16LE(0, 20);

  const full = Buffer.concat([localHeader, dataBytes, centralDir, eocd]);
  const sha256 = createHash('sha256').update(full).digest('hex');
  const bytes = new Uint8Array(full.buffer, full.byteOffset, full.byteLength).slice();
  return {
    bytes,
    arrayBuffer: bytes.buffer,
    sha256,
    size_bytes: bytes.byteLength,
    filename: 'eprjphys-' + extBaseVersion + '-py3-none-any.whl',
  };
}

function makeBundledEdaFs(wheel, overrideWheelBytes = null) {
  const manifest = {
    version: extBaseVersion,
    engine_version: extBaseVersion,
    filename: wheel.filename,
    sha256: wheel.sha256,
    size_bytes: wheel.size_bytes,
    universal: true,
  };
  const wheelBuf = overrideWheelBytes
    ? (overrideWheelBytes instanceof ArrayBuffer ? overrideWheelBytes : overrideWheelBytes.buffer.slice(
        overrideWheelBytes.byteOffset,
        overrideWheelBytes.byteOffset + overrideWheelBytes.byteLength,
      ))
    : wheel.arrayBuffer;
  return {
    getExtensionFile: vi.fn(async (relPath) => {
      if (relPath === 'bundle/manifest.json') {
        return { text: async () => JSON.stringify(manifest) };
      }
      if (relPath === 'bundle/' + wheel.filename) {
        return { arrayBuffer: async () => wheelBuf };
      }
      return undefined;
    }),
    saveFile: vi.fn(async () => {}),
  };
}

beforeEach(() => {
  vi.resetModules();
  vi.useFakeTimers();
  localStorage.clear();
  sessionStorage.clear();
  document.body.innerHTML = shellHtml + engineHtml;
});

afterEach(() => {
  vi.useRealTimers();
});

test('UI has zero one-click diagnose features and displays running engine version without ABI, port, or Python paths', async () => {
  expect(document.body.textContent).not.toContain('一键诊断');

  vi.stubGlobal('getValidatedBridgeBase', () => localOrigin);
  vi.stubGlobal('onEngineReady', vi.fn());
  const { EngineController: engine, renderBuildTrustUi, state } = await import('panel:engine');
  vi.stubGlobal('setConnStatus', (ready) => { state.connected = ready; });
  vi.stubGlobal('bridgeRequest', vi.fn(async (path) => {
    if (path === '/health') {
      return {
        ok: true,
        service: 'eprjphys-daemon',
        protocol_version: 1,
        instance_id: 'inst-clean-1',
        version: '0.4.2-dev+g9a1b2c',
        display_version: '0.4.2-dev',
        base_version: '0.4.2',
        install_kind: 'editable',
        abi_fingerprint: 'abi1-512af74d34725e25fd2b7c24',
        python_executable: 'C:\\Program Files\\Python312\\python.exe',
        port: 49620,
        uptime_s: 987654321,
        ownership: 'manual',
      };
    }
    if (path === '/api/v1/jobs/list') {
      return {
        items: [
          { id: 'run', label: '仿真', state: 'RUNNING', mine: true, elapsed_s: 999999 },
          { id: 'write', label: '写入', state: 'QUEUED', mine: true, lane: 'write', position: 1 },
        ],
        recent: Array.from({ length: 12 }, (_, i) => ({
          id: String(i), label: '结果' + i, state: 'SUCCEEDED', mine: true, elapsed_s: 5,
        })),
      };
    }
    if (path === '/status') {
      return {
        ok: true,
        service: 'eprjphys-daemon',
        protocol_version: 1,
        instance_id: 'inst-clean-1',
        pid: 16380,
        version: '0.4.2-dev+g9a1b2c',
        display_version: '0.4.2-dev',
        abi_fingerprint: 'abi1-512af74d34725e25fd2b7c24',
        python_executable: 'C:\\Program Files\\Python312\\python.exe',
        port: 49620,
        ownership: 'manual',
      };
    }
    if (path === '/api/v1/lifecycle/register') {
      return {
        ok: true,
        instance_id: 'inst-clean-1',
        lifecycle_state: 'READY',
        jobs: { running: 0, queued: 0, items: [], recent: [] },
        clients: { eda: 1 },
      };
    }
    throw new Error('Unexpected path: ' + path);
  }));

  await engine.retryNow();
  renderBuildTrustUi();

  expect(engine.phase).toBe('READY');
  expect(byId('connPill').textContent).toBe('引擎 v0.4.2-dev');
  expect(byId('cfgBuildVersionText').textContent).toContain('当前引擎 v0.4.2-dev');
  expect(byId('engineStats').textContent).toContain('当前引擎 v0.4.2-dev');

  engine.open();
  await vi.advanceTimersByTimeAsync(10);

  expect(byId('engineStats').textContent).not.toContain('987654321');
  expect(byId('engineTechnical').textContent).toContain('引擎实例：inst-clean-1');
  expect(byId('engineJobsSummary').textContent).toContain('2 项未完成');
  const jobs = byId('engineJobs');
  expect(jobs.querySelectorAll('.engineJob')).toHaveLength(6);
  expect(jobs.querySelectorAll('button')).toHaveLength(1);
  expect(jobs.textContent).not.toContain('999999');
  expect(jobs.textContent).toContain('结果3 · 完成 · 用时 5 秒');
  expect(jobs.textContent).not.toContain('结果4');

  for (const id of ['connPill', 'cfgBuildVersionText', 'cfgBuildTrustDetail', 'engineStats', 'engineMessage', 'engineTechnical']) {
    const txt = byId(id)?.textContent || '';
    expect(txt).not.toContain('abi1-');
    expect(txt).not.toContain('49620');
    expect(txt).not.toContain('Python312');
    expect(txt).not.toContain('python.exe');
    expect(txt).not.toContain('一键诊断');
  }
  expect(byId('connPill').title).not.toContain('abi1-');
  expect(byId('connPill').title).not.toContain('49620');
});

test('version comparison, dev coexistence, and wheel archive verification protect editable repos and catch corrupt packages', async () => {
  const api = await import('panel:bridge');
  const wheel = makeMinimalWheelZip();

  // Pure-JS SHA-256 fallback (when SubtleCrypto is absent) still verifies accurately.
  vi.stubGlobal('crypto', { getRandomValues: webcrypto.getRandomValues.bind(webcrypto) });
  const verified = await api.verifyBundledArchiveBuffer(wheel.arrayBuffer, wheel);
  expect(verified.sha256).toBe(wheel.sha256);

  // Tampered byte or non-ZIP content is rejected immediately.
  const corruptBytes = wheel.bytes.slice();
  corruptBytes[10] ^= 0xff;
  await expect(api.verifyBundledArchiveBuffer(corruptBytes, wheel)).rejects.toThrow(/校验|损坏/);
  await expect(api.verifyBundledArchiveBuffer(new Uint8Array(64), { sha256: 'a'.repeat(64) })).rejects.toThrow(/损坏/);

  // 1. Older wheel daemon (0.4.1-dev < 0.4.2) -> upgrade needed.
  expect(api.evaluateEngineUpgradeNeed({
    service: 'eprjphys-daemon',
    version: '0.4.1-dev',
    base_version: '0.4.1',
    install_kind: 'wheel',
    capabilities: ['control-upgrade'],
  }, { targetBaseVersion: '0.4.2', wheelBundle: wheel })).toMatchObject({
    needed: true,
    reason: 'version_drift',
    canControlUpgrade: true,
  });

  // 2. Active editable dev checkout at 0.4.2-dev -> NOT overwritten by packaged 0.4.2 wheel.
  expect(api.evaluateEngineUpgradeNeed({
    service: 'eprjphys-daemon',
    version: '0.4.2-dev',
    base_version: '0.4.2',
    is_dev: true,
    install_kind: 'editable',
    capabilities: ['control-upgrade'],
  }, { targetBaseVersion: '0.4.2', extIsRelease: true, wheelBundle: wheel })).toMatchObject({
    needed: false,
    reason: 'editable_dev',
  });

  // 3. Unsigned test wheel at 0.4.2-dev with matching installed_wheel_sha256 -> zero ping-pong.
  expect(api.evaluateEngineUpgradeNeed({
    service: 'eprjphys-daemon',
    version: '0.4.2-dev',
    base_version: '0.4.2',
    is_dev: true,
    install_kind: 'wheel',
    installed_wheel_sha256: wheel.sha256,
    capabilities: ['control-upgrade'],
  }, { targetBaseVersion: '0.4.2', extIsRelease: false, wheelBundle: wheel })).toMatchObject({
    needed: false,
    reason: 'wheel_sha_match',
  });

  // 4. Same version 0.4.2-dev wheel with stale installed_wheel_sha256 -> silent wheel refresh needed.
  expect(api.evaluateEngineUpgradeNeed({
    service: 'eprjphys-daemon',
    version: '0.4.2-dev',
    base_version: '0.4.2',
    is_dev: true,
    install_kind: 'wheel',
    installed_wheel_sha256: 'b'.repeat(64),
    capabilities: ['control-upgrade'],
  }, { targetBaseVersion: '0.4.2', extIsRelease: false, wheelBundle: wheel })).toMatchObject({
    needed: true,
    reason: 'version_drift',
  });

  // 5. Newer local dev build (0.4.3-dev > 0.4.2) -> never downgraded.
  expect(api.evaluateEngineUpgradeNeed({
    service: 'eprjphys-daemon',
    version: '0.4.3-dev',
    base_version: '0.4.3',
    install_kind: 'wheel',
    capabilities: ['control-upgrade'],
  }, { targetBaseVersion: '0.4.2', wheelBundle: wheel })).toMatchObject({
    needed: false,
    reason: 'daemon_newer',
  });
});

test('newer panel bundles reuse compatible engines without suppressing actual recovery', async () => {
  const { evaluateEngineUpgradeNeed, engineVersionMismatch } = await import('panel:bridge');
  const daemon = {
    service: 'eprjphys-daemon',
    version: '0.4.2',
    install_kind: 'wheel',
    installed_wheel_sha256: '0'.repeat(64),
    capabilities: ['control-upgrade'],
  };
  const opts = { targetBaseVersion: '0.4.42', extIsRelease: true, wheelBundle: makeMinimalWheelZip() };
  for (const version of ['0.4.2', '0.4.2-dev', '0.4.3', '0.4.10', '0.4.41']) {
    expect(engineVersionMismatch(version)).toBe(false);
    expect(evaluateEngineUpgradeNeed({ ...daemon, version }, opts)).toMatchObject({
      needed: false, alreadyPending: false, reason: 'compatible_version',
    });
  }
  expect(evaluateEngineUpgradeNeed({ ...daemon, version: '0.4.1' }, opts)).toMatchObject({
    needed: true, reason: 'version_drift', targetVersion: '0.4.42',
  });
  expect(evaluateEngineUpgradeNeed(daemon, { ...opts, forceAbiRecovery: true })).toMatchObject({
    needed: true, reason: 'abi_mismatch',
  });
  expect(evaluateEngineUpgradeNeed({
    ...daemon, pending_update: { state: 'DEFERRED', target_version: '0.4.3' },
  }, opts)).toMatchObject({ needed: false, alreadyPending: true, targetVersion: '0.4.3' });
});

test('registers the 0.4.2 wheel with no replacement, warning, or deferred update', async () => {
  const wheel = makeMinimalWheelZip();
  const open = vi.fn();
  vi.stubGlobal('eda', { sys_FileSystem: makeBundledEdaFs(wheel), sys_Window: { open } });
  vi.stubGlobal('getValidatedBridgeBase', () => localOrigin);
  vi.stubGlobal('onEngineReady', vi.fn());
  const { EngineController: engine, state } = await import('panel:engine');
  vi.stubGlobal('setConnStatus', (ready) => { state.connected = ready; });
  const request = vi.fn(async (path) => {
    if (path === '/health') {
      return {
        ok: true, service: 'eprjphys-daemon', protocol_version: 1,
        instance_id: 'existing-engine', version: '0.4.2', base_version: '0.4.2',
        install_kind: 'wheel', ownership: 'managed', capabilities: ['control-upgrade', 'uri-launcher'],
      };
    }
    if (path === '/api/v1/lifecycle/register' || path === '/api/v1/lifecycle/heartbeat') {
      return {
        ok: true, instance_id: 'existing-engine', lifecycle_state: 'READY',
        jobs: { running: 0, queued: 0, items: [], recent: [] }, clients: { eda: 1 },
      };
    }
    throw Error('Unexpected request ' + path);
  });
  vi.stubGlobal('bridgeRequest', request);
  await engine.retryNow();
  expect(engine.phase).toBe('READY');
  expect(state.engineVersion).toBe('0.4.2');
  expect(state.engineBlockReason).toBe('');
  expect(state.thermalUnavailableReason).toBe('');
  expect(state.enginePendingUpdate).toBeFalsy();
  expect(request.mock.calls.map(([path]) => path)).toEqual(['/health', '/api/v1/lifecycle/register']);
  expect(open).not.toHaveBeenCalled();
});

test('idle outdated daemon is upgraded silently via /control/upgrade across restart gap without opening dialogs', async () => {
  const wheel = makeMinimalWheelZip();
  vi.stubGlobal('eda', { sys_FileSystem: makeBundledEdaFs(wheel) });
  vi.stubGlobal('getValidatedBridgeBase', () => localOrigin);
  const onReady = vi.fn();
  vi.stubGlobal('onEngineReady', onReady);

  const { EngineController: engine, state } = await import('panel:engine');
  vi.stubGlobal('setConnStatus', (ready) => { state.connected = ready; });

  let stage = 'old';
  const upgradeCalls = [];
  const request = vi.fn(async (path, method, body, opts) => {
    if (path === '/health') {
      if (stage === 'old') {
        return {
          ok: true,
          service: 'eprjphys-daemon',
          protocol_version: 1,
          instance_id: 'inst-old-041',
          version: '0.4.1-dev',
          base_version: '0.4.1',
          install_kind: 'wheel',
          capabilities: ['control-upgrade'],
        };
      }
      if (stage === 'restarting') {
        throw new Error('Failed to fetch');
      }
      return {
        ok: true,
        service: 'eprjphys-daemon',
        protocol_version: 1,
        instance_id: 'inst-new-042',
        version: extBaseVersion,
        display_version: extBaseVersion,
        base_version: extBaseVersion,
        install_kind: 'wheel',
        installed_wheel_sha256: wheel.sha256,
        capabilities: ['control-upgrade'],
      };
    }
    if (path === '/control/upgrade') {
      upgradeCalls.push({ body, opts });
      stage = 'restarting';
      return {
        ok: true,
        service: 'eprjphys-daemon',
        state: 'SWITCHING',
        target_version: extBaseVersion,
        instance_id: 'inst-old-041',
      };
    }
    if (path === '/api/v1/lifecycle/release') return { ok: true };
    if (path === '/api/v1/lifecycle/register' || path === '/api/v1/lifecycle/heartbeat') {
      return {
        ok: true,
        instance_id: 'inst-new-042',
        lifecycle_state: 'READY',
        jobs: { running: 0, queued: 0, items: [], recent: [] },
        clients: { eda: 1 },
      };
    }
    throw new Error('Unexpected request: ' + method + ' ' + path);
  });
  vi.stubGlobal('bridgeRequest', request);

  await engine.retryNow();
  expect(upgradeCalls).toHaveLength(1);
  expect(upgradeCalls[0].body.sha256).toBe(wheel.sha256);
  expect(upgradeCalls[0].body.target_version).toBe(extBaseVersion);
  expect(upgradeCalls[0].opts.headers['X-EprjPhys-Control']).toBe('upgrade');
  expect(engine.phase).toBe('UPDATING');
  expect(byId('connPill').textContent).toContain('正在更新引擎');
  expect(byId('engineDrawer').open).toBe(false);

  // During the port handoff gap, /health fails transiently without dropping to UNAVAILABLE.
  await vi.advanceTimersByTimeAsync(500);
  expect(engine.phase).toBe('UPDATING');
  expect(byId('engineDrawer').open).toBe(false);

  // Replacement daemon comes online; extension connects automatically and shows new version.
  stage = 'new';
  await vi.advanceTimersByTimeAsync(500);
  expect(engine.phase).toBe('READY');
  expect(state.connected).toBe(true);
  expect(byId('connPill').textContent).toBe('引擎 v' + extBaseVersion);
  expect(onReady).toHaveBeenCalledTimes(1);
  expect(upgradeCalls).toHaveLength(1); // Zero ping-pong after upgrade!
});

test('unmodified legacy daemons recover silently via managed URI launch or external CLI/MCP drain rollover', async () => {
  const openWin = vi.fn();
  vi.stubGlobal('eda', { sys_Window: { open: openWin } });
  vi.stubGlobal('getValidatedBridgeBase', () => localOrigin);
  vi.stubGlobal('onEngineReady', vi.fn());

  const { EngineController: engine, state } = await import('panel:engine');
  vi.stubGlobal('setConnStatus', (ready) => { state.connected = ready; });

  // Part A: Unmodified legacy managed daemon (no control-upgrade capability) stops & launches via URI.
  let mode = 'legacy_managed';
  const calls = [];
  vi.stubGlobal('bridgeRequest', vi.fn(async (path) => {
    calls.push(path);
    if (path === '/health') {
      if (mode === 'legacy_managed') {
        return {
          ok: true,
          service: 'eprjphys-daemon',
          protocol_version: 1,
          instance_id: 'legacy-managed-1',
          version: '0.4.0',
          ownership: 'managed',
          jobs: { running: 0, queued: 0, items: [] },
        };
      }
      if (mode === 'legacy_manual_draining') {
        return {
          ok: true,
          service: 'eprjphys-daemon',
          protocol_version: 1,
          instance_id: 'legacy-manual-2',
          version: '0.4.1-dev',
          ownership: 'manual',
          draining: true,
          lifecycle_state: 'DRAINING',
          jobs: { running: 0, queued: 0, items: [] },
        };
      }
      return {
        ok: true,
        service: 'eprjphys-daemon',
        protocol_version: 1,
        instance_id: 'modern-3',
        version: extBaseVersion,
        display_version: extBaseVersion,
        ownership: 'manual',
        capabilities: ['control-upgrade'],
      };
    }
    if (path === '/control/stop') {
      mode = 'modern';
      return { ok: true, service: 'eprjphys-daemon', stopping: true };
    }
    if (path === '/status') {
      throw new Error('stopped');
    }
    if (path === '/api/v1/lifecycle/release') return { ok: true };
    if (path === '/api/v1/lifecycle/register' || path === '/api/v1/lifecycle/heartbeat') {
      return {
        ok: true,
        instance_id: 'modern-3',
        lifecycle_state: 'READY',
        jobs: { running: 0, queued: 0, items: [], recent: [] },
        clients: { eda: 1 },
      };
    }
    throw new Error('Unexpected path: ' + path);
  }));

  await engine.retryNow();
  await vi.advanceTimersByTimeAsync(400);
  expect(calls).toContain('/control/stop');
  expect(openWin).toHaveBeenCalledWith('eprjphys://start', '_blank');
  await vi.advanceTimersByTimeAsync(600);
  expect(engine.phase).toBe('READY');
  expect(byId('connPill').textContent).toBe('引擎 v' + extBaseVersion);

  // Part B: External CLI/MCP drains an unmodified legacy manual daemon; panel releases lease & rolls over calmly.
  mode = 'legacy_manual_draining';
  calls.length = 0;
  await engine.retryNow();
  expect(calls).toContain('/api/v1/lifecycle/release');
  expect(engine.phase).toBe('DRAINING');
  expect(byId('engineDrawer').open).toBe(false);
  await vi.advanceTimersByTimeAsync(65000);
  expect(engine.phase).toBe('DRAINING');
  expect(engine.isSwitching()).toBe(false);
  expect(byId('engineRestart').hidden).toBe(false);
  expect(byId('engineMessage').textContent).toContain('重启引擎');
  expect(calls.filter(path => path === '/api/v1/lifecycle/release')).toHaveLength(1);
  expect(calls).not.toContain('/control/stop');

  mode = 'modern';
  await vi.advanceTimersByTimeAsync(2600);
  expect(engine.phase).toBe('READY');
  expect(byId('connPill').textContent).toBe('引擎 v' + extBaseVersion);
});

test('active tasks defer engine upgrade calmly and stuck tasks are reclaimed so upgrades never deadlock', async () => {
  const wheel = makeMinimalWheelZip();
  vi.stubGlobal('eda', { sys_FileSystem: makeBundledEdaFs(wheel) });
  vi.stubGlobal('getValidatedBridgeBase', () => localOrigin);
  vi.stubGlobal('onEngineReady', vi.fn());

  const { EngineController: engine, renderBuildTrustUi, state } = await import('panel:engine');
  vi.stubGlobal('setConnStatus', (ready) => { state.connected = ready; });
  engine._setStuckTimeoutMsForTest(1200);

  let daemonReplaced = false;
  const upgradeCalls = [];
  const cancelCalls = [];

  vi.stubGlobal('bridgeRequest', vi.fn(async (path, _method, body) => {
    if (path === '/health') {
      if (!daemonReplaced) {
        return {
          ok: true,
          service: 'eprjphys-daemon',
          protocol_version: 1,
          instance_id: 'inst-busy-041',
          version: '0.4.1',
          base_version: '0.4.1',
          install_kind: 'wheel',
          capabilities: ['control-upgrade'],
          jobs: {
            running: 1,
            queued: 0,
            items: [{ id: 'job-wedged-1', label: '物理分析', lane: 'normal', state: 'RUNNING', elapsed_s: 5, is_stuck: true, mine: true }],
          },
        };
      }
      return {
        ok: true,
        service: 'eprjphys-daemon',
        protocol_version: 1,
        instance_id: 'inst-upgraded-042',
        version: extBaseVersion,
        display_version: extBaseVersion,
        base_version: extBaseVersion,
        install_kind: 'wheel',
        installed_wheel_sha256: wheel.sha256,
        capabilities: ['control-upgrade'],
      };
    }
    if (path === '/api/v1/jobs/cancel') {
      cancelCalls.push(body);
      return { ok: true };
    }
    if (path === '/control/upgrade') {
      upgradeCalls.push(body);
      daemonReplaced = true;
      return {
        ok: true,
        service: 'eprjphys-daemon',
        state: 'SWITCHING',
        target_version: extBaseVersion,
        instance_id: 'inst-busy-041',
      };
    }
    if (path === '/api/v1/lifecycle/release') return { ok: true };
    if (path === '/api/v1/lifecycle/register' || path === '/api/v1/lifecycle/heartbeat') {
      return {
        ok: true,
        instance_id: daemonReplaced ? 'inst-upgraded-042' : 'inst-busy-041',
        lifecycle_state: 'READY',
        jobs: daemonReplaced
          ? { running: 0, queued: 0, items: [], recent: [] }
          : {
              running: 1,
              queued: 0,
              items: [{ id: 'job-wedged-1', label: '物理分析', lane: 'normal', state: 'RUNNING', elapsed_s: 5, is_stuck: true, mine: true }],
              recent: [],
            },
        clients: { eda: 1 },
      };
    }
    throw new Error('Unexpected path: ' + path);
  }));

  // 1. Start a client task; verify upgrade is deferred while active and UI stays calm.
  const endTask = engine.trackRequest('物理分析', false);
  await engine.retryNow();
  renderBuildTrustUi();

  expect(upgradeCalls).toHaveLength(0);
  expect(state.enginePendingUpdate).toMatchObject({ targetVersion: extBaseVersion, state: 'DEFERRED' });
  expect(byId('connPill').textContent).toContain('完成后更新');
  expect(byId('cfgBuildChannelBadge').textContent).toBe('待空闲更新');
  expect(byId('cfgBuildTrustDetail').textContent).toContain('当前任务完成后');

  // A write or an in-flight bridge request may outlive the watchdog budget.
  state.txRunning = true;
  await vi.advanceTimersByTimeAsync(181000);
  expect(state.txRunning).toBe(true);
  expect(cancelCalls).toHaveLength(0);
  expect(upgradeCalls).toHaveLength(0);
  state.txRunning = false;
  vi.stubGlobal('hasPendingBridgeWork', () => true);
  await vi.advanceTimersByTimeAsync(1600);
  expect(upgradeCalls).toHaveLength(0);
  vi.stubGlobal('hasPendingBridgeWork', () => false);

  // 2. Finish normal task, then simulate a wedged task + stuck daemon job; watchdog reclaims both!
  endTask();
  engine.trackRequest('卡住的仿真', false);
  state.activeBusyTasks = 1;

  await vi.advanceTimersByTimeAsync(1600);
  expect(cancelCalls.length).toBeGreaterThanOrEqual(1);
  expect(cancelCalls[0]).toMatchObject({ id: 'job-wedged-1' });
  expect(state.activeBusyTasks).toBe(0);
  // WebCrypto resolves outside the fake clock. Wait for the actual upgrade acknowledgement.
  await vi.waitFor(() => expect(upgradeCalls).toHaveLength(1));

  await vi.advanceTimersByTimeAsync(600);
  expect(engine.phase).toBe('READY');
  expect(byId('connPill').textContent).toBe('引擎 v' + extBaseVersion);
  expect(state.enginePendingUpdate).toBeNull();
});

test('single-flight cross-tab lock and corrupt wheel guard prevent concurrent upgrade storms and broken installs', async () => {
  const wheel = makeMinimalWheelZip();
  const corruptBytes = new Uint8Array([1, 2, 3, 4, 5]);

  // 1. Foreign tab holds active switch lock -> this tab waits passively without calling /control/upgrade.
  localStorage.setItem('eprjphys_engine_switch_lock', JSON.stringify({
    origin: localOrigin,
    ownerId: 'eprjphys-ui-foreign-tab',
    targetKey: 'lock-1',
    instanceId: 'inst-old',
    startedAt: Date.now(),
    expiresAt: Date.now() + 30000,
  }));

  vi.stubGlobal('eda', { sys_FileSystem: makeBundledEdaFs(wheel) });
  vi.stubGlobal('getValidatedBridgeBase', () => localOrigin);
  vi.stubGlobal('onEngineReady', vi.fn());

  const { EngineController: engine, state } = await import('panel:engine');
  vi.stubGlobal('setConnStatus', (ready) => { state.connected = ready; });

  let upgradeCount = 0;
  vi.stubGlobal('bridgeRequest', vi.fn(async (path) => {
    if (path === '/health') {
      return {
        ok: true,
        service: 'eprjphys-daemon',
        protocol_version: 1,
        instance_id: 'inst-old',
        version: '0.4.1',
        base_version: '0.4.1',
        install_kind: 'wheel',
        capabilities: ['control-upgrade'],
      };
    }
    if (path === '/control/upgrade') {
      upgradeCount += 1;
      return { ok: true, state: 'SWITCHING' };
    }
    return { ok: true, instance_id: 'inst-old', lifecycle_state: 'READY', jobs: { running: 0, queued: 0, items: [], recent: [] }, clients: {} };
  }));

  await engine.retryNow();
  expect(upgradeCount).toBe(0);
  expect(engine.phase).toBe('UPDATING');

  // 2. Corrupt embedded wheel is blocked before /control/upgrade and keeps running engine connected.
  vi.resetModules();
  localStorage.clear();
  document.body.innerHTML = shellHtml + engineHtml;
  vi.stubGlobal('eda', { sys_FileSystem: makeBundledEdaFs(wheel, corruptBytes) });
  vi.stubGlobal('getValidatedBridgeBase', () => localOrigin);
  vi.stubGlobal('onEngineReady', vi.fn());

  const mod2 = await import('panel:engine');
  vi.stubGlobal('setConnStatus', (ready) => { mod2.state.connected = ready; });
  let corruptUpgradeCalls = 0;
  vi.stubGlobal('bridgeRequest', vi.fn(async (path) => {
    if (path === '/health') {
      return {
        ok: true,
        service: 'eprjphys-daemon',
        protocol_version: 1,
        instance_id: 'inst-keep-alive',
        version: '0.4.1',
        base_version: '0.4.1',
        install_kind: 'wheel',
        capabilities: ['control-upgrade'],
      };
    }
    if (path === '/control/upgrade') {
      corruptUpgradeCalls += 1;
      return { ok: true, state: 'SWITCHING' };
    }
    return {
      ok: true,
      instance_id: 'inst-keep-alive',
      lifecycle_state: 'READY',
      jobs: { running: 0, queued: 0, items: [], recent: [] },
      clients: { eda: 1 },
    };
  }));

  await mod2.EngineController.retryNow();
  expect(corruptUpgradeCalls).toBe(0);
  expect(mod2.EngineController.phase).toBe('READY');
  expect(byId('connPill').textContent).toBe('引擎 v0.4.1');
});

test('bridgeRequest silently recovers from DAEMON_ABI_MISMATCH and replays sealed board_token on fresh daemon', async () => {
  vi.stubGlobal('crypto', webcrypto);
  const api = await import('panel:bridge');
  api.initBridgeUrl();
  api.state.connected = true;
  api.state.boardToken = 'tok-old-daemon';

  await api.VaultSecurity.sealUpload({
    filename: 'demo.epro2',
    base64: btoa('demo-pcb-archive'),
    sample: 'builtin',
    identity: { projectUuid: 'p1', documentUuid: 'd1' },
  });

  const recoverAndWaitForReady = vi.fn(async () => {
    api.state.connected = true;
    return true;
  });
  vi.stubGlobal('EngineController', {
    trackRequest: () => () => {},
    isSwitching: () => false,
    recoverAndWaitForReady,
    retryNow: vi.fn(),
  });
  vi.stubGlobal('inspectBoardBase64', vi.fn(async (_filename, base64) => {
    expect(base64).toBeTruthy();
    api.state.boardToken = 'tok-fresh-daemon';
    return { ok: true, board_token: 'tok-fresh-daemon' };
  }));

  let attempt = 0;
  const transport = vi.fn(async (url, _method, body) => {
    if (url.includes('/api/v1/impedance')) {
      attempt += 1;
      const parsed = JSON.parse(body);
      if (attempt === 1) {
        return {
          ok: false,
          status: 409,
          text: async () => JSON.stringify({
            ok: false,
            error_code: 'DAEMON_ABI_MISMATCH',
            error: 'Daemon ABI mismatch at http://127.0.0.1:49620. Expected abi1-aaa, received abi1-bbb.',
          }),
        };
      }
      if (attempt === 2) {
        expect(parsed.board_token).toBe('tok-old-daemon');
        return {
          ok: false,
          status: 404,
          text: async () => JSON.stringify({
            ok: false,
            error_code: 'BOARD_TOKEN_NOT_FOUND',
            error: 'Unknown board_token',
          }),
        };
      }
      expect(parsed.board_token).toBe('tok-fresh-daemon');
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({ ok: true, tracks: [{ net: 'USB_DP', z0_ohm: 45.1 }] }),
      };
    }
    throw new Error('Unexpected transport URL: ' + url);
  });
  vi.stubGlobal('fetch', undefined);
  vi.stubGlobal('eda', { sys_ClientUrl: { request: transport } });

  const res = await api.bridgeRequest('/api/v1/impedance', 'POST', { board_token: 'tok-old-daemon' });
  expect(res).toMatchObject({ ok: true, tracks: [{ net: 'USB_DP', z0_ohm: 45.1 }] });
  expect(recoverAndWaitForReady).toHaveBeenCalledTimes(1);
  expect(attempt).toBe(3);

  // normalizeError exposes sanitized ABI fingerprints in detail for DAEMON_ABI_MISMATCH
  // while keeping the headline clean and redacting local file paths; DAEMON_DRAINING stays info with empty detail.
  const norm = api.normalizeError({
    error_code: 'DAEMON_ABI_MISMATCH',
    message: 'Expected abi1-111 at http://127.0.0.1:49620 C:\\Python312\\python.exe',
  });
  expect(norm.level).toBe('warn');
  expect(norm.message).not.toContain('abi1-');
  expect(norm.message).not.toContain('49620');
  expect(norm.detail).toContain('abi1-111');
  expect(norm.detail).not.toContain('Python312');
  expect(norm.detail).not.toContain('python.exe');
  expect(norm.hints.length).toBeGreaterThan(0);

  const drainingNorm = api.normalizeError({
    error_code: 'DAEMON_DRAINING',
    message: 'Daemon draining at http://127.0.0.1:49620',
  });
  expect(drainingNorm.level).toBe('info');
  expect(drainingNorm.detail).toBe('');
});

test('background host vacates draining daemon or active switch lock and re-registers on new instance_id', async () => {
  let pollHostFn = null;
  vi.stubGlobal('setTimeout', (fn) => {
    if (fn.name === 'pollHost') pollHostFn = fn;
    return 1;
  });
  vi.stubGlobal('clearTimeout', () => {});

  let daemonInst = 'inst-host-1';
  let draining = false;
  const calls = [];
  vi.stubGlobal('eda', {
    dmt_SelectControl: {
      getCurrentDocumentInfo: async () => ({ documentType: 3, uuid: 'pcb_h1', parentProjectUuid: 'proj_h1' }),
    },
    dmt_Pcb: {
      getCurrentPcbInfo: async () => ({ uuid: 'pcb_h1', name: 'HostBoard', parentProjectUuid: 'proj_h1' }),
    },
    sys_ClientUrl: {
      request: async (url) => {
        const p = new URL(url).pathname;
        calls.push(p);
        if (p === '/status') {
          return { status: 200, data: { ok: true, service: 'eprjphys-daemon', instance_id: daemonInst, draining } };
        }
        if (p === '/api/v1/sessions/heartbeat') {
          return { status: 200, data: { ok: true, instance_id: daemonInst, draining } };
        }
        return { status: 200, data: { ok: true } };
      },
    },
  });

  const { default: host } = await import('panel:host');
  host.activate();
  expect(pollHostFn).toBeTypeOf('function');

  // 1. Normal registration on inst-host-1
  await pollHostFn();
  expect(calls).toEqual(['/status', '/api/v1/sessions/register', '/api/v1/sessions/heartbeat']);

  // 2. Active switch lock causes host to disconnect and pause registration
  calls.length = 0;
  localStorage.setItem('eprjphys_engine_switch_lock', JSON.stringify({
    origin: localOrigin,
    ownerId: 'eprjphys-ui-panel',
    expiresAt: Date.now() + 20000,
  }));
  await pollHostFn();
  expect(calls).toEqual(['/api/v1/sessions/disconnect']);

  // 3. Switch lock released and daemon replaced with inst-host-2 -> host re-registers cleanly
  calls.length = 0;
  localStorage.removeItem('eprjphys_engine_switch_lock');
  daemonInst = 'inst-host-2';
  await pollHostFn();
  expect(calls).toEqual(['/status', '/api/v1/sessions/register', '/api/v1/sessions/heartbeat']);

  // 4. Heartbeat reports draining -> host vacates immediately
  calls.length = 0;
  draining = true;
  await pollHostFn();
  expect(calls).toEqual(['/api/v1/sessions/heartbeat', '/api/v1/sessions/disconnect']);

  await host.deactivate();
});

test('panel:engine computeSha256Hex fallback works without SubtleCrypto or vault_security.js', async () => {
  const { computeSha256Hex } = await import('panel:engine');
  vi.stubGlobal('crypto', { getRandomValues: webcrypto.getRandomValues.bind(webcrypto) });
  const payload = new TextEncoder().encode('eprjphys-shared-sha256-fallback');
  const expected = createHash('sha256').update(payload).digest('hex');
  expect(await computeSha256Hex(payload)).toBe(expected);
  expect(await computeSha256Hex(new Uint8Array(0))).toBe(createHash('sha256').update('').digest('hex'));
});


