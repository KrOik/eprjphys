import { generateKeyPairSync, sign } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { describe, expect, it } from 'vitest';

const EXT_DIR = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const SRC_DIR = resolve(EXT_DIR, 'iframe/src');
const JS_DIR = resolve(SRC_DIR, 'js');

const readJs = name => readFileSync(resolve(JS_DIR, name), 'utf8');

function generateEd25519Keypair() {
  const { privateKey, publicKey } = generateKeyPairSync('ed25519');
  const spkiDer = publicKey.export({ type: 'spki', format: 'der' });
  const rawPubB64 = Buffer.from(spkiDer.subarray(spkiDer.length - 32)).toString('base64');
  return { privateKey, rawPubB64 };
}

function canonicalJson(value) {
  if (value === null || typeof value !== 'object') return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(',')}]`;
  const keys = Object.keys(value).sort();
  return `{${keys.map(k => `${JSON.stringify(k)}:${canonicalJson(value[k])}`).join(',')}}`;
}

function signOtaPayload(payload, privateKey, keyId = 'test-ota-key') {
  const copy = JSON.parse(JSON.stringify(payload));
  delete copy.signature;
  delete copy.signature_alg;
  delete copy.key_id;
  const sig = sign(null, Buffer.from(canonicalJson(copy), 'utf8'), privateKey).toString('base64');
  return {
    ...copy,
    signature: sig,
    signature_alg: 'Ed25519',
    key_id: keyId,
  };
}

function sampleFrontendPayload() {
  return {
    schema_version: 1,
    pack_id: 'test-ota-pack',
    revision: '2026.12.16-r1',
    published_at: '2026-12-16T00:00:00Z',
    catalogs: {
      topology_block_rules: [
        { pattern: '量子时钟芯片|QuantumClk', block_type: 'clock', side: 'top' },
        { pattern: '光模块笼子', block_type: 'io', side: 'right' },
      ],
      channel_profiles: [
        { value: 'pcie5', label: 'PCIe 5.0 (32 Gbps)' },
        { value: 'usb32gen2', label: 'USB 3.2 Gen 2 (OTA Updated)' },
      ],
      net_patterns: {
        debug_low_speed: ['(?:^|[_-])(?:OTA_SLOW_SIG|ONEWIRE)(?:$|[_-])'],
      },
      esd_catalog: [
        {
          part: 'OTA-TVS-USB4-01',
          type: 'USB4 超低容防护',
          vrwm: 5.0,
          cjPf: 0.25,
          channels: 4,
          bidir: true,
          esdKv: 20,
          pkg: 'DFN2510',
          ports: ['usb3_typec', 'ota_usb4'],
          reason: 'OTA 推送 USB4 专用 0.25pF 阵列',
        },
      ],
      filter_presets: [
        {
          id: 'ota_notch_400hz',
          name: '400 Hz 航电双 T 陷波',
          tag: 'OTA 陷波',
          desc: 'OTA 推送 400 Hz 航电电源陷波',
          topology: 'twin_t',
          params: { r1: 3979, c1: 100e-9 },
        },
      ],
      port_presets: [
        {
          id: 'ota_usb4',
          name: 'USB4 / Thunderbolt 4',
          desc: '40 Gbps 超高速端口',
          defaults: {
            portType: 'ota_usb4',
            workingVoltageV: 5,
            maxCapacitancePf: 0.3,
            channelCount: 4,
            bidirectional: true,
            esdLevelKv: 15,
            packagePref: 'DFN2510',
            includeSeriesR: false,
            includeCmc: true,
          },
        },
      ],
      design_rules: {
        drop_warn_pct: 2.5,
        temp_warn_c: 65.0,
        seTargetZ0Ohm: 48.0,
      },
      layout_limits: {
        LAY_PROTECTION_STUB: { value: 0.75, enabled: true },
        LAY_OTA_CUSTOM_GAP: { value: 0.4, enabled: true },
      },
    },
  };
}

function makeMemoryStorage(initial) {
  const map = new Map(Object.entries(initial || {}));
  return {
    getItem: k => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(String(k), String(v)); },
    removeItem: k => { map.delete(String(k)); },
    _dump: () => Object.fromEntries(map.entries()),
  };
}

function createBaseContext(storageInit) {
  const storage = makeMemoryStorage(storageInit);
  const busEvents = [];
  const ctx = {
    Date, JSON, Math, Number, String, Boolean, Map, Set, Object, Array,
    RegExp, Error, TypeError, Promise,
    setTimeout, clearTimeout,
    console,
    state: { autoHotReloadOnConfigChange: true, lowSpeedNetFilter: '' },
    Bus: { emit: (evt, data) => busEvents.push({ evt, data }) },
    Router: { current: () => 'physics' },
    window: { localStorage: storage },
    localStorage: storage,
    getValidatedBridgeBase: () => 'http://127.0.0.1:49620',
    __busEvents: busEvents,
    __storage: storage,
  };
  ctx.globalThis = ctx;
  return vm.createContext(ctx);
}

describe('JSON data-pack OTA client and domain catalog wiring', () => {
  it('keeps ota_catalog_client.js sandbox-safe and correctly ordered in index.tpl.html', () => {
    const src = readJs('ota_catalog_client.js');
    const codeNoComments = src.replace(/\/\/[^\n]*/g, '');
    expect(codeNoComments).not.toContain('new Function');
    expect(codeNoComments).not.toContain('eval(');

    const tpl = readFileSync(resolve(SRC_DIR, 'index.tpl.html'), 'utf8');
    const partials = Array.from(tpl.matchAll(/@@include\s+(\S+)/g), m => m[1]);
    const idx = name => partials.indexOf(name);
    expect(idx('js/ota_catalog_client.js')).toBeGreaterThan(-1);
    expect(idx('js/config_hot_reload.js')).toBeLessThan(idx('js/ota_catalog_client.js'));
    expect(idx('js/ota_catalog_client.js')).toBeLessThan(idx('js/manifest_rules_editor.js'));
    expect(idx('js/manifest_rules_editor.js')).toBeLessThan(idx('js/rules_config.js'));
    expect(idx('js/rules_config.js')).toBeLessThan(idx('js/physics_impedance.js'));
    expect(idx('js/physics_impedance.js')).toBeLessThan(idx('js/topology_blocks.js'));
    expect(idx('js/topology_blocks.js')).toBeLessThan(idx('js/filter_esd_calc.js'));
    expect(idx('js/filter_esd_calc.js')).toBeLessThan(idx('js/boot.js'));

    const bootSrc = readJs('boot.js');
    expect(bootSrc).toContain('EpOtaCatalogs.notifyHealthRevision');
    expect(bootSrc).toContain('EpOtaCatalogs.startScheduler');
    expect(bootSrc).toContain('ota_catalog_revision');
  });

  it('enforces loopback guard, Ed25519 signature verification, EpConfigBus invalidation, storage persistence, and schema fail-closed', async () => {
    const testKey = generateEd25519Keypair();
    const wrongKey = generateEd25519Keypair();
    const payload = signOtaPayload(sampleFrontendPayload(), testKey.privateKey);
    const ctx = createBaseContext();
    vm.runInContext(readJs('config_hot_reload.js'), ctx);
    vm.runInContext(readJs('ota_catalog_client.js'), ctx);

    const ota = ctx.EpOtaCatalogs;
    const bus = vm.runInContext('EpConfigBus', ctx);
    expect(ota).toBeTruthy();
    expect(ota.getSnapshot().active).toBe(false);
    expect(ota.getSnapshot().revision).toBe('0');
    expect(bus.DOMAINS).toContain('ota_catalogs');

    let fetchCalls = 0;
    const nonLoop = await ota.syncIfNeeded('2026.12.16-r1', {
      origin: 'https://evil.example.com:49620',
      fetcher: async () => { fetchCalls += 1; return payload; },
    });
    expect(nonLoop).toMatchObject({ ok: false, skipped: true, reason: 'OTA_ORIGIN_NOT_LOOPBACK' });
    expect(fetchCalls).toBe(0);

    const invalidatedDomains = [];
    const expectedDomains = ['ota_catalogs', 'topology_query', 'si_study', 'filter_esd', 'design_rules', 'layout_limits'];
    bus.registerHandler('test_ota_listener', {
      domains: expectedDomains,
      isActive: () => false,
      onInvalidate: ev => invalidatedDomains.push(...ev.domains),
    });

    // Reject unsigned, tampered, wrong-key, and unpinned-key payloads fail-closed
    const unsignedPayload = sampleFrontendPayload();
    expect(ota.applySnapshot(unsignedPayload, { publicKeyRawB64: testKey.rawPubB64 })).toMatchObject({
      ok: false,
      error: 'OTA_CATALOG_SIGNATURE_MISSING',
    });
    expect(ota.getSnapshot().active).toBe(false);

    const tamperedPayload = JSON.parse(JSON.stringify(payload));
    tamperedPayload.revision = '2099.99.99-tampered';
    expect(ota.applySnapshot(tamperedPayload, { publicKeyRawB64: testKey.rawPubB64 })).toMatchObject({
      ok: false,
      error: 'OTA_CATALOG_SIGNATURE_INVALID',
    });
    expect(ota.getSnapshot().active).toBe(false);

    expect(ota.applySnapshot(payload, { publicKeyRawB64: wrongKey.rawPubB64 })).toMatchObject({
      ok: false,
      error: 'OTA_CATALOG_SIGNATURE_INVALID',
    });
    expect(ota.getSnapshot().active).toBe(false);

    expect(ota.applySnapshot(payload)).toMatchObject({
      ok: false,
      error: 'OTA_CATALOG_SIGNATURE_INVALID',
    });
    expect(ota.getSnapshot().active).toBe(false);

    const syncRes = await ota.syncIfNeeded('2026.12.16-r1', {
      origin: 'http://127.0.0.1:49620',
      publicKeyRawB64: testKey.rawPubB64,
      fetcher: async path => {
        expect(path).toBe('/api/v1/ota/catalogs');
        fetchCalls += 1;
        return payload;
      },
    });
    expect(syncRes).toMatchObject({ ok: true, changed: true, revision: '2026.12.16-r1' });
    expect(fetchCalls).toBe(1);
    for (const d of expectedDomains) expect(invalidatedDomains).toContain(d);

    const noopRes = await ota.syncIfNeeded('2026.12.16-r1', {
      fetcher: async () => { fetchCalls += 1; return payload; },
    });
    expect(noopRes).toMatchObject({ ok: true, unchanged: true });
    expect(fetchCalls).toBe(1);

    const failRes = await ota.syncIfNeeded('2026.12.16-r2', {
      fetcher: async () => { throw new Error('ECONNREFUSED'); },
    });
    expect(failRes.ok).toBe(false);
    expect(ota.getSnapshot().revision).toBe('2026.12.16-r1');
    expect(ota.getSnapshot().active).toBe(true);

    const badSchema = ota.applySnapshot({ schema_version: 99, revision: 'bad', catalogs: {} });
    expect(badSchema).toMatchObject({ ok: false, error: 'OTA_CATALOG_SCHEMA_MISMATCH' });
    expect(ota.getSnapshot().revision).toBe('2026.12.16-r1');

    const savedDump = ctx.__storage._dump();
    expect(savedDump[ota.STORAGE_KEY]).toBeTruthy();
    const ctx2 = createBaseContext(savedDump);
    vm.runInContext(readJs('ota_catalog_client.js'), ctx2);
    // Default boot restore uses pinned release key so test-key snapshot is purged fail-closed
    expect(ctx2.EpOtaCatalogs.getSnapshot().active).toBe(false);
    expect(ctx2.__storage.getItem(ota.STORAGE_KEY)).toBeNull();
    // Restoring persisted signed envelope with matching test public key succeeds
    ctx2.__storage.setItem(ota.STORAGE_KEY, savedDump[ota.STORAGE_KEY]);
    expect(ctx2.EpOtaCatalogs.restoreFromStorage({ publicKeyRawB64: testKey.rawPubB64 })).toBe(true);
    expect(ctx2.EpOtaCatalogs.getSnapshot().active).toBe(true);
    expect(ctx2.EpOtaCatalogs.getSnapshot().revision).toBe('2026.12.16-r1');

    ota.reset();
    expect(ota.getSnapshot().active).toBe(false);
    expect(ota.getSnapshot().revision).toBe('0');
    expect(ctx.__storage.getItem(ota.STORAGE_KEY)).toBeNull();
  });

  it('wires OTA catalogs into topology_blocks, physics_impedance, filter_esd_calc, rules_config, and manifest_rules_editor', () => {
    const testKey = generateEd25519Keypair();
    const payload = signOtaPayload(sampleFrontendPayload(), testKey.privateKey);
    const verifyOpts = { silent: true, publicKeyRawB64: testKey.rawPubB64 };

    // 1) topology_blocks
    {
      const ctx = createBaseContext();
      vm.runInContext(readJs('ota_catalog_client.js'), ctx);
      vm.runInContext(readJs('topology_blocks.js'), ctx);
      const node = { refdes: 'U99', kind: 'ic', category_zh: '量子时钟芯片', input_ports: [], output_ports: [], bidir_ports: [] };
      const cage = { refdes: 'J99', kind: 'ic', category_zh: '光模块笼子', input_ports: [], output_ports: [], bidir_ports: [] };
      const hub = { refdes: 'U1', kind: 'mcu_soc', category_zh: '微控制器', input_ports: ['a'], output_ports: ['b'], bidir_ports: [] };

      expect(vm.runInContext('topologyType', ctx)(node)).toBe('discrete');
      ctx.EpOtaCatalogs.applySnapshot(payload, verifyOpts);
      expect(vm.runInContext('topologyType', ctx)(node)).toBe('clock');
      expect(vm.runInContext('topologyType', ctx)(cage)).toBe('io');
      const roles = vm.runInContext('topologyRoles', ctx)([hub, node, cage], []);
      expect(roles.get('U99').side).toBe('top');
      expect(roles.get('J99').side).toBe('right');
      ctx.EpOtaCatalogs.reset({ silent: true });
      expect(vm.runInContext('topologyType', ctx)(node)).toBe('discrete');
    }

    // 2) physics_impedance
    {
      const ctx = createBaseContext();
      vm.runInContext(readJs('ota_catalog_client.js'), ctx);
      vm.runInContext(readJs('physics_impedance.js'), ctx);
      const getProfiles = vm.runInContext('getChannelProfileOptions', ctx);
      const getLowSpeedRe = vm.runInContext('getActiveLowSpeedRegex', ctx);
      expect(getProfiles().some(([v]) => v === 'pcie5')).toBe(false);
      expect(getLowSpeedRe().test('BOARD_OTA_SLOW_SIG')).toBe(false);
      ctx.EpOtaCatalogs.applySnapshot(payload, verifyOpts);
      const merged = getProfiles();
      expect(merged.some(([v, l]) => v === 'pcie5' && l === 'PCIe 5.0 (32 Gbps)')).toBe(true);
      expect(merged.some(([v, l]) => v === 'usb32gen2' && l === 'USB 3.2 Gen 2 (OTA Updated)')).toBe(true);
      expect(getLowSpeedRe().test('BOARD_OTA_SLOW_SIG')).toBe(true);
      expect(getLowSpeedRe().test('MCU_SWCLK')).toBe(true);
    }

    // 3) filter_esd_calc
    {
      const ctx = createBaseContext();
      vm.runInContext(readJs('ota_catalog_client.js'), ctx);
      vm.runInContext(readJs('filter_esd_calc.js'), ctx);
      const calc = vm.runInContext('FilterEsdCalc', ctx);
      expect(calc.FILTER_PRESETS.some(p => p.id === 'ota_notch_400hz')).toBe(false);
      ctx.EpOtaCatalogs.applySnapshot(payload, verifyOpts);
      expect(calc.FILTER_PRESETS.some(p => p.id === 'ota_notch_400hz')).toBe(true);
      expect(calc.PORT_PRESETS.some(p => p.id === 'ota_usb4')).toBe(true);
      expect(calc.ESD_CATALOG.some(p => p.part === 'OTA-TVS-USB4-01')).toBe(true);

      const rec = calc.recommendPortProtection({
        portType: 'ota_usb4', workingVoltageV: 5, maxCapacitancePf: 0.3,
        channelCount: 4, bidirectional: true, esdLevelKv: 15, packagePref: 'DFN2510',
      });
      expect(rec.recommendations[0].part).toBe('OTA-TVS-USB4-01');

      const recCustom = calc.recommendPortProtection({
        portType: 'ota_usb4', workingVoltageV: 5, maxCapacitancePf: 0.3,
        channelCount: 4, bidirectional: true, esdLevelKv: 15, packagePref: 'DFN2510',
        customParts: [{
          part: 'OTA-TVS-USB4-01', type: '用户覆盖型号', vrwm: 5.0, cjPf: 0.2,
          channels: 4, bidir: true, esdKv: 25, pkg: 'DFN2510', ports: ['ota_usb4'],
          reason: 'USER_OVERRIDE_REASON',
        }],
      });
      expect(recCustom.recommendations[0].reason).toBe('USER_OVERRIDE_REASON');
    }

    // 4) rules_config & manifest_rules_editor
    {
      const ctx = createBaseContext({ eprjphys_design_rules_v1: JSON.stringify({ tempWarnC: 72 }) });
      vm.runInContext(readJs('topology_styles.js'), ctx);
      vm.runInContext(readJs('config_hot_reload.js'), ctx);
      vm.runInContext(readJs('ota_catalog_client.js'), ctx);
      vm.runInContext(readJs('manifest_rules_editor.js'), ctx);
      vm.runInContext(readJs('rules_config.js'), ctx);

      const getRules = vm.runInContext('getActiveDesignRules', ctx);
      const mfEditor = vm.runInContext('ManifestRulesEditor', ctx);
      expect(getRules().dropWarnPct).toBe(3.0);
      expect(getRules().tempWarnC).toBe(72);

      ctx.EpOtaCatalogs.applySnapshot(payload, { publicKeyRawB64: testKey.rawPubB64 });
      expect(getRules().dropWarnPct).toBe(2.5);
      expect(getRules().seTargetZ0Ohm).toBe(48.0);
      expect(getRules().tempWarnC).toBe(72);

      const limits = mfEditor.getEffectiveLayoutLimitsCatalog();
      expect(limits.find(x => x.id === 'LAY_PROTECTION_STUB')?.default_value).toBe(0.75);
      expect(limits.find(x => x.id === 'LAY_OTA_CUSTOM_GAP')?.default_value).toBe(0.4);
    }
  });

  it('defers scheduled OTA checks during startup grace, user activity, engine busy, and jank, then syncs on idle', async () => {
    const testKey = generateEd25519Keypair();
    const payload = signOtaPayload(sampleFrontendPayload(), testKey.privateKey);
    const ctx = createBaseContext();
    ctx.EngineController = { phase: 'READY' };
    ctx.PerformanceGuard = { isBusy: () => false };
    vm.runInContext(readJs('config_hot_reload.js'), ctx);
    vm.runInContext(readJs('ota_catalog_client.js'), ctx);

    const ota = ctx.EpOtaCatalogs;
    let clock = 1_700_000_000_000;
    const nowFn = () => clock;
    let fetchCount = 0;
    let nudgeCount = 0;
    const fetcher = async () => { fetchCount += 1; return payload; };
    const nudgeFetcher = async () => { nudgeCount += 1; return { ok: true }; };

    ota.configureScheduler({
      now: nowFn, resetStartTime: true, startupGraceMs: 90_000, checkIntervalMs: 1_800_000,
      userIdleMs: 10_000, maxEventLoopLagMs: 50, deferBaseMs: 15_000, lastUserActivityAt: clock,
    });

    const graceRes = await ota.runScheduledCheck({ now: nowFn, lagProbe: async () => 2, fetcher, nudgeFetcher });
    expect(graceRes).toMatchObject({ deferred: true, reason: 'STARTUP_GRACE' });
    expect(fetchCount).toBe(0);

    const qRes = ota.notifyHealthRevision('2026.12.16-r1', { now: nowFn });
    expect(qRes.queued).toBe(true);
    expect(qRes.scheduler.pendingHealthRevision).toBe('2026.12.16-r1');

    clock += 100_000;
    ota.recordUserActivity(clock - 3_000);
    const activeRes = await ota.runScheduledCheck({ now: nowFn, lagProbe: async () => 2, fetcher, nudgeFetcher });
    expect(activeRes).toMatchObject({ deferred: true, reason: 'USER_ACTIVE' });

    clock += 12_000;
    ctx.state.activeBusyTasks = 1;
    const busyTaskRes = await ota.runScheduledCheck({ now: nowFn, lagProbe: async () => 2, fetcher, nudgeFetcher });
    expect(busyTaskRes).toMatchObject({ deferred: true, reason: 'ENGINE_OR_UI_BUSY' });
    ctx.state.activeBusyTasks = 0;

    ctx.PerformanceGuard = { isBusy: () => true };
    const busyGuardRes = await ota.runScheduledCheck({ now: nowFn, lagProbe: async () => 2, fetcher, nudgeFetcher });
    expect(busyGuardRes.retryInMs).toBeGreaterThan(busyTaskRes.retryInMs);
    ctx.PerformanceGuard = { isBusy: () => false };

    ctx.EngineController.phase = 'BUSY';
    const busyPhaseRes = await ota.runScheduledCheck({ now: nowFn, lagProbe: async () => 2, fetcher, nudgeFetcher });
    expect(busyPhaseRes).toMatchObject({ deferred: true, reason: 'ENGINE_OR_UI_BUSY' });
    ctx.EngineController.phase = 'READY';

    const jank1 = await ota.runScheduledCheck({ now: nowFn, lagProbe: async () => 85, fetcher, nudgeFetcher });
    expect(jank1).toMatchObject({ deferred: true, reason: 'MAIN_THREAD_JANK' });
    const jank2 = await ota.runScheduledCheck({ now: nowFn, lagProbe: async () => 120, fetcher, nudgeFetcher });
    expect(jank2.scheduler.consecutiveDefers).toBeGreaterThan(jank1.scheduler.consecutiveDefers);
    expect(jank2.retryInMs).toBeLessThanOrEqual(300_000);

    const cleanRes = await ota.runScheduledCheck({
      now: nowFn,
      lagProbe: async () => 4,
      fetcher,
      nudgeFetcher,
      publicKeyRawB64: testKey.rawPubB64,
    });
    expect(cleanRes).toMatchObject({ ok: true, deferred: false, nudged: true });
    expect(fetchCount).toBe(1);
    expect(nudgeCount).toBe(1);
    expect(ota.getSnapshot().revision).toBe('2026.12.16-r1');

    clock += 60_000;
    const secondRes = await ota.runScheduledCheck({
      now: nowFn,
      lagProbe: async () => 3,
      fetcher,
      nudgeFetcher,
      publicKeyRawB64: testKey.rawPubB64,
    });
    expect(secondRes).toMatchObject({ ok: true, nudged: false });
    expect(nudgeCount).toBe(1);

    const started = ota.startScheduler({ now: nowFn });
    expect(started.running).toBe(true);
    expect(started.nextCheckAt).toBeGreaterThan(clock);
    const stopped = ota.stopScheduler();
    expect(stopped.running).toBe(false);
    expect(stopped.nextCheckAt).toBeNull();
  });
});
