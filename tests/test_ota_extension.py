"""Tests for jlc-extension JSON data-pack OTA client and domain catalog wiring."""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from eprjphys.core.ota_registry import OtaCatalogRegistry
from eprjphys.server.ota import sign_ota_manifest
from eprjphys.server.release_trust import ed25519_generate_keypair

REPO_ROOT = Path(__file__).resolve().parents[1]
EXT_DIR = REPO_ROOT / "jlc-extension"
JS_DIR = EXT_DIR / "iframe" / "src" / "js"
INDEX_TPL = EXT_DIR / "iframe" / "src" / "index.tpl.html"
INDEX_HTML = EXT_DIR / "iframe" / "index.html"

OTA_CLIENT_JS = JS_DIR / "ota_catalog_client.js"
CONFIG_HOT_RELOAD_JS = JS_DIR / "config_hot_reload.js"
TOPOLOGY_BLOCKS_JS = JS_DIR / "topology_blocks.js"
PHYSICS_IMPEDANCE_JS = JS_DIR / "physics_impedance.js"
FILTER_ESD_CALC_JS = JS_DIR / "filter_esd_calc.js"
RULES_CONFIG_JS = JS_DIR / "rules_config.js"
MANIFEST_RULES_EDITOR_JS = JS_DIR / "manifest_rules_editor.js"
TOPOLOGY_STYLES_JS = JS_DIR / "topology_styles.js"
BOOT_JS = JS_DIR / "boot.js"


def _sample_frontend_payload() -> dict:
    """Build a real frontend catalog payload via OtaCatalogRegistry.export_frontend_catalogs()."""
    reg = OtaCatalogRegistry()
    reg.apply(
        {
            "schema_version": 1,
            "pack_id": "test-ota-pack",
            "revision": "2026.12.16-r1",
            "published_at": "2026-12-16T00:00:00Z",
            "domains": {
                "topology_parts": {
                    "frontend_block_rules": [
                        {
                            "pattern": "量子时钟芯片|QuantumClk",
                            "block_type": "clock",
                            "side": "top",
                        },
                        {
                            "pattern": "光模块笼子",
                            "block_type": "io",
                            "side": "right",
                        },
                    ],
                },
                "interfaces_and_nets": {
                    "frontend_channel_profiles": [
                        {"value": "pcie5", "label": "PCIe 5.0 (32 Gbps)"},
                        {"value": "usb32gen2", "label": "USB 3.2 Gen 2 (OTA Updated)"},
                    ],
                    "net_patterns": {
                        "debug_low_speed": [r"(?:^|[_-])(?:OTA_SLOW_SIG|ONEWIRE)(?:$|[_-])"],
                    },
                },
                "protection_and_audit": {
                    "esd_catalog": [
                        {
                            "part": "OTA-TVS-USB4-01",
                            "type": "USB4 超低容防护",
                            "vrwm": 5.0,
                            "cjPf": 0.25,
                            "channels": 4,
                            "bidir": True,
                            "esdKv": 20,
                            "pkg": "DFN2510",
                            "ports": ["usb3_typec", "ota_usb4"],
                            "reason": "OTA 推送 USB4 专用 0.25pF 阵列",
                        },
                    ],
                    "filter_presets": [
                        {
                            "id": "ota_notch_400hz",
                            "name": "400 Hz 航电双 T 陷波",
                            "tag": "OTA 陷波",
                            "desc": "OTA 推送 400 Hz 航电电源陷波",
                            "topology": "twin_t",
                            "params": {"r1": 3979, "c1": 100e-9},
                        },
                    ],
                    "port_presets": [
                        {
                            "id": "ota_usb4",
                            "name": "USB4 / Thunderbolt 4",
                            "desc": "40 Gbps 超高速端口",
                            "defaults": {
                                "portType": "ota_usb4",
                                "workingVoltageV": 5,
                                "maxCapacitancePf": 0.3,
                                "channelCount": 4,
                                "bidirectional": True,
                                "esdLevelKv": 15,
                                "packagePref": "DFN2510",
                                "includeSeriesR": False,
                                "includeCmc": True,
                            },
                        },
                    ],
                },
                "numeric_rules": {
                    "design_rules": {
                        "drop_warn_pct": 2.5,
                        "temp_warn_c": 65.0,
                        "seTargetZ0Ohm": 48.0,
                    },
                    "layout_limits": {
                        "LAY_PROTECTION_STUB": {"value": 0.75, "enabled": True},
                        "LAY_OTA_CUSTOM_GAP": {"value": 0.4, "enabled": True},
                    },
                },
            },
        },
        source="test",
    )
    return reg.export_frontend_catalogs()


def test_ota_client_static_security_and_bundle_order() -> None:
    """ota_catalog_client.js must be sandbox-safe (no eval/Function/external URLs)."""
    src = OTA_CLIENT_JS.read_text(encoding="utf-8")
    code_no_comments = re.sub(r"//[^\n]*", "", src)
    assert "new Function" not in code_no_comments
    assert "eval(" not in code_no_comments

    sys.path.insert(0, str(EXT_DIR))
    try:
        import build_eext  # type: ignore[import-not-found]
        import build_iframe  # type: ignore[import-not-found]
    finally:
        sys.path.remove(str(EXT_DIR))

    # Every URL in ota_catalog_client.js must satisfy build_eext._is_allowed_iframe_url
    for url in re.findall(r"https?://[^\s\"'<>()]+", src, flags=re.IGNORECASE):
        assert build_eext._is_allowed_iframe_url(url), (
            f"Forbidden URL in ota_catalog_client.js: {url}"
        )

    # Verify load order in index.tpl.html
    partials = build_iframe.list_partials()
    assert "js/ota_catalog_client.js" in partials
    idx_bus = partials.index("js/config_hot_reload.js")
    idx_ota = partials.index("js/ota_catalog_client.js")
    idx_manifest = partials.index("js/manifest_rules_editor.js")
    idx_rules = partials.index("js/rules_config.js")
    idx_imp = partials.index("js/physics_impedance.js")
    idx_topo = partials.index("js/topology_blocks.js")
    idx_filter = partials.index("js/filter_esd_calc.js")
    idx_boot = partials.index("js/boot.js")

    assert idx_bus < idx_ota < idx_manifest < idx_rules < idx_imp < idx_topo < idx_filter < idx_boot

    # Verify assembled index.html is up-to-date and contains EpOtaCatalogs
    assert build_iframe.check() == [], (
        "Run `uv run python jlc-extension/build_iframe.py` to update index.html"
    )
    assert "const EpOtaCatalogs = (() => {" in INDEX_HTML.read_text(encoding="utf-8")

    # Verify boot.js wires EpOtaCatalogs idle-aware scheduler & health revision hook
    boot_src = BOOT_JS.read_text(encoding="utf-8")
    assert "EpOtaCatalogs.notifyHealthRevision" in boot_src
    assert "EpOtaCatalogs.startScheduler" in boot_src
    assert "ota_catalog_revision" in boot_src


_NODE_HARNESS = r"""
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const paths = JSON.parse(process.argv[1]);
const payload = JSON.parse(process.argv[2]);
const testPubKeyB64 = process.argv[3];
const wrongPubKeyB64 = process.argv[4];

function makeMemoryStorage(initial) {
  const map = new Map(Object.entries(initial || {}));
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(String(k), String(v)); },
    removeItem: (k) => { map.delete(String(k)); },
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

(async () => {
  // ===== 1. Core EpOtaCatalogs lifecycle, loopback guard, EpConfigBus, storage, reset =====
  {
    const ctx = createBaseContext();
    vm.runInContext(fs.readFileSync(paths.configHotReload, 'utf8'), ctx);
    vm.runInContext(fs.readFileSync(paths.otaClient, 'utf8'), ctx);

    const ota = ctx.EpOtaCatalogs;
    const bus = vm.runInContext('EpConfigBus', ctx);
    assert.ok(ota, 'EpOtaCatalogs must be exported');
    assert.equal(ota.getSnapshot().active, false);
    assert.equal(ota.getSnapshot().revision, '0');
    assert.ok(bus.DOMAINS.includes('ota_catalogs'), 'EpConfigBus must include ota_catalogs domain');

    // Reject non-loopback origin without fetching
    let fetchCalls = 0;
    const nonLoop = await ota.syncIfNeeded('2026.12.16-r1', {
      origin: 'https://evil.example.com:49620',
      fetcher: async () => { fetchCalls += 1; return payload; },
    });
    assert.equal(nonLoop.ok, false);
    assert.equal(nonLoop.skipped, true);
    assert.equal(nonLoop.reason, 'OTA_ORIGIN_NOT_LOOPBACK');
    assert.equal(fetchCalls, 0);

    // Track EpConfigBus invalidation
    const invalidatedDomains = [];
    const expectedDomains = [
      'ota_catalogs', 'topology_query', 'si_study', 'filter_esd', 'design_rules', 'layout_limits',
    ];
    bus.registerHandler('test_ota_listener', {
      domains: expectedDomains,
      isActive: () => false,
      onInvalidate: (ev) => invalidatedDomains.push(...ev.domains),
    });

    // 1a. Reject unsigned, tampered, and wrong-key packs and fall back to built-in catalogs
    const unsignedPayload = Object.assign({}, payload);
    delete unsignedPayload.signature;
    delete unsignedPayload.signature_alg;
    delete unsignedPayload.key_id;
    const unsignedRes = ota.applySnapshot(unsignedPayload, {
      publicKeyRawB64: testPubKeyB64,
    });
    assert.equal(unsignedRes.ok, false);
    assert.equal(unsignedRes.error, 'OTA_CATALOG_SIGNATURE_MISSING');
    assert.equal(ota.getSnapshot().active, false);

    const tamperedPayload = JSON.parse(JSON.stringify(payload));
    tamperedPayload.revision = '2099.99.99-tampered';
    const tamperedRes = ota.applySnapshot(tamperedPayload, {
      publicKeyRawB64: testPubKeyB64,
    });
    assert.equal(tamperedRes.ok, false);
    assert.equal(tamperedRes.error, 'OTA_CATALOG_SIGNATURE_INVALID');
    assert.equal(ota.getSnapshot().active, false);

    const wrongKeyRes = ota.applySnapshot(payload, {
      publicKeyRawB64: wrongPubKeyB64,
    });
    assert.equal(wrongKeyRes.ok, false);
    assert.equal(wrongKeyRes.error, 'OTA_CATALOG_SIGNATURE_INVALID');
    assert.equal(ota.getSnapshot().active, false);

    // Default pinned release key also rejects packs signed by ephemeral test key
    const pinnedRejectRes = ota.applySnapshot(payload);
    assert.equal(pinnedRejectRes.ok, false);
    assert.equal(pinnedRejectRes.error, 'OTA_CATALOG_SIGNATURE_INVALID');
    assert.equal(ota.getSnapshot().active, false);

    // Valid loopback sync with matching Ed25519 public key
    const syncRes = await ota.syncIfNeeded('2026.12.16-r1', {
      origin: 'http://127.0.0.1:49620',
      publicKeyRawB64: testPubKeyB64,
      fetcher: async (path) => {
        assert.equal(path, '/api/v1/ota/catalogs');
        fetchCalls += 1;
        return payload;
      },
    });
    assert.equal(syncRes.ok, true);
    assert.equal(syncRes.changed, true);
    assert.equal(syncRes.revision, '2026.12.16-r1');
    assert.equal(fetchCalls, 1);
    for (const d of expectedDomains) {
      assert.ok(invalidatedDomains.includes(d), 'Missing EpConfigBus invalidation for ' + d);
    }

    // Same revision skips fetch
    const noopRes = await ota.syncIfNeeded('2026.12.16-r1', {
      fetcher: async () => { fetchCalls += 1; return payload; },
    });
    assert.equal(noopRes.ok, true);
    assert.equal(noopRes.unchanged, true);
    assert.equal(fetchCalls, 1);

    // Offline / fetch failure preserves last good snapshot
    const failRes = await ota.syncIfNeeded('2026.12.16-r2', {
      fetcher: async () => { throw new Error('ECONNREFUSED'); },
    });
    assert.equal(failRes.ok, false);
    assert.equal(ota.getSnapshot().revision, '2026.12.16-r1');
    assert.equal(ota.getSnapshot().active, true);

    // Schema mismatch fails closed without mutating active snapshot
    const badSchema = ota.applySnapshot({ schema_version: 99, revision: 'bad', catalogs: {} });
    assert.equal(badSchema.ok, false);
    assert.equal(badSchema.error, 'OTA_CATALOG_SCHEMA_MISMATCH');
    assert.equal(ota.getSnapshot().revision, '2026.12.16-r1');

    // Persisted in localStorage and restored in a fresh context (and tampered storage rejected)
    const savedDump = ctx.__storage._dump();
    assert.ok(savedDump[ota.STORAGE_KEY], 'Snapshot must be persisted to localStorage');
    const ctx2 = createBaseContext(savedDump);
    vm.runInContext(fs.readFileSync(paths.otaClient, 'utf8'), ctx2);
    // Default boot restore uses pinned release key so test-key snapshot is purged fail-closed
    assert.equal(ctx2.EpOtaCatalogs.getSnapshot().active, false);
    assert.equal(ctx2.__storage.getItem(ota.STORAGE_KEY), null);
    // Restoring persisted signed envelope with matching test public key succeeds
    ctx2.__storage.setItem(ota.STORAGE_KEY, savedDump[ota.STORAGE_KEY]);
    const restored = ctx2.EpOtaCatalogs.restoreFromStorage({ publicKeyRawB64: testPubKeyB64 });
    assert.equal(restored, true);
    assert.equal(ctx2.EpOtaCatalogs.getSnapshot().active, true);
    assert.equal(ctx2.EpOtaCatalogs.getSnapshot().revision, '2026.12.16-r1');

    // Reset clears snapshot and storage
    ota.reset();
    assert.equal(ota.getSnapshot().active, false);
    assert.equal(ota.getSnapshot().revision, '0');
    assert.equal(ctx.__storage.getItem(ota.STORAGE_KEY), null);
  }

  // ===== 2. topology_blocks.js OTA wiring =====
  {
    const ctx = createBaseContext();
    vm.runInContext(fs.readFileSync(paths.otaClient, 'utf8'), ctx);
    vm.runInContext(fs.readFileSync(paths.topologyBlocks, 'utf8'), ctx);

    const node = {
      refdes: 'U99', kind: 'ic', category_zh: '量子时钟芯片',
      input_ports: [], output_ports: [], bidir_ports: [],
    };
    const cage = {
      refdes: 'J99', kind: 'ic', category_zh: '光模块笼子',
      input_ports: [], output_ports: [], bidir_ports: [],
    };
    const hub = {
      refdes: 'U1', kind: 'mcu_soc', category_zh: '微控制器',
      input_ports: ['a'], output_ports: ['b'], bidir_ports: [],
    };

    // Before OTA: unknown category falls back to discrete
    assert.equal(vm.runInContext('topologyType', ctx)(node), 'discrete');

    // Apply OTA pack
    ctx.EpOtaCatalogs.applySnapshot(payload, { silent: true, publicKeyRawB64: testPubKeyB64 });
    assert.equal(vm.runInContext('topologyType', ctx)(node), 'clock');
    assert.equal(vm.runInContext('topologyType', ctx)(cage), 'io');
    const roles = vm.runInContext('topologyRoles', ctx)([hub, node, cage], []);
    assert.equal(roles.get('U99').side, 'top');
    assert.equal(roles.get('J99').side, 'right');

    // Reset reverts to built-in
    ctx.EpOtaCatalogs.reset({ silent: true });
    assert.equal(vm.runInContext('topologyType', ctx)(node), 'discrete');
  }

  // ===== 3. physics_impedance.js OTA wiring =====
  {
    const ctx = createBaseContext();
    vm.runInContext(fs.readFileSync(paths.otaClient, 'utf8'), ctx);
    vm.runInContext(fs.readFileSync(paths.physicsImpedance, 'utf8'), ctx);

    const getProfiles = vm.runInContext('getChannelProfileOptions', ctx);
    const getLowSpeedRe = vm.runInContext('getActiveLowSpeedRegex', ctx);

    assert.equal(getProfiles().some(([v]) => v === 'pcie5'), false);
    assert.equal(getLowSpeedRe().test('BOARD_OTA_SLOW_SIG'), false);

    ctx.EpOtaCatalogs.applySnapshot(payload, { silent: true, publicKeyRawB64: testPubKeyB64 });
    const merged = getProfiles();
    assert.ok(merged.some(([v, l]) => v === 'pcie5' && l === 'PCIe 5.0 (32 Gbps)'));
    assert.ok(merged.some(([v, l]) => v === 'usb32gen2' && l === 'USB 3.2 Gen 2 (OTA Updated)'));
    assert.equal(getLowSpeedRe().test('BOARD_OTA_SLOW_SIG'), true);
    assert.equal(getLowSpeedRe().test('MCU_SWCLK'), true);
  }

  // ===== 4. filter_esd_calc.js OTA wiring + customParts precedence =====
  {
    const ctx = createBaseContext();
    vm.runInContext(fs.readFileSync(paths.otaClient, 'utf8'), ctx);
    vm.runInContext(fs.readFileSync(paths.filterEsdCalc, 'utf8'), ctx);

    const calc = vm.runInContext('FilterEsdCalc', ctx);
    assert.equal(calc.FILTER_PRESETS.some((p) => p.id === 'ota_notch_400hz'), false);
    assert.equal(calc.PORT_PRESETS.some((p) => p.id === 'ota_usb4'), false);
    assert.equal(calc.ESD_CATALOG.some((p) => p.part === 'OTA-TVS-USB4-01'), false);

    ctx.EpOtaCatalogs.applySnapshot(payload, { silent: true, publicKeyRawB64: testPubKeyB64 });
    assert.equal(calc.FILTER_PRESETS.some((p) => p.id === 'ota_notch_400hz'), true);
    assert.equal(calc.PORT_PRESETS.some((p) => p.id === 'ota_usb4'), true);
    assert.equal(calc.ESD_CATALOG.some((p) => p.part === 'OTA-TVS-USB4-01'), true);

    const rec = calc.recommendPortProtection({
      portType: 'ota_usb4',
      workingVoltageV: 5,
      maxCapacitancePf: 0.3,
      channelCount: 4,
      bidirectional: true,
      esdLevelKv: 15,
      packagePref: 'DFN2510',
    });
    assert.equal(rec.recommendations[0].part, 'OTA-TVS-USB4-01');

    // User customPart overriding same part name takes highest priority
    const recCustom = calc.recommendPortProtection({
      portType: 'ota_usb4',
      workingVoltageV: 5,
      maxCapacitancePf: 0.3,
      channelCount: 4,
      bidirectional: true,
      esdLevelKv: 15,
      packagePref: 'DFN2510',
      customParts: [
        {
          part: 'OTA-TVS-USB4-01',
          type: '用户覆盖型号',
          vrwm: 5.0,
          cjPf: 0.2,
          channels: 4,
          bidir: true,
          esdKv: 25,
          pkg: 'DFN2510',
          ports: ['ota_usb4'],
          reason: 'USER_OVERRIDE_REASON',
        },
      ],
    });
    assert.equal(recCustom.recommendations[0].reason, 'USER_OVERRIDE_REASON');
  }

  // ===== 5. rules_config.js & manifest_rules_editor.js OTA wiring =====
  {
    // Pre-save a user override for tempWarnC = 72; leave dropWarnPct unset
    const ctx = createBaseContext({
      eprjphys_design_rules_v1: JSON.stringify({ tempWarnC: 72 }),
    });
    vm.runInContext(fs.readFileSync(paths.topologyStyles, 'utf8'), ctx);
    vm.runInContext(fs.readFileSync(paths.configHotReload, 'utf8'), ctx);
    vm.runInContext(fs.readFileSync(paths.otaClient, 'utf8'), ctx);
    vm.runInContext(fs.readFileSync(paths.manifestRulesEditor, 'utf8'), ctx);
    vm.runInContext(fs.readFileSync(paths.rulesConfig, 'utf8'), ctx);

    const getRules = vm.runInContext('getActiveDesignRules', ctx);
    const mfEditor = vm.runInContext('ManifestRulesEditor', ctx);

    // Before OTA: built-in dropWarnPct=3.0, user tempWarnC=72
    assert.equal(getRules().dropWarnPct, 3.0);
    assert.equal(getRules().tempWarnC, 72);

    // Apply OTA pack -> EpConfigBus triggers reactive update
    ctx.EpOtaCatalogs.applySnapshot(payload, { publicKeyRawB64: testPubKeyB64 });
    // OTA updates non-user-overridden dropWarnPct (2.5) and seTargetZ0Ohm (48.0)
    assert.equal(getRules().dropWarnPct, 2.5);
    assert.equal(getRules().seTargetZ0Ohm, 48.0);
    // User-saved tempWarnC (72) MUST win over OTA temp_warn_c (65.0)
    assert.equal(getRules().tempWarnC, 72);

    // manifest_rules_editor.js fallback layout_limits updated + new rule appended
    const limits = mfEditor.getEffectiveLayoutLimitsCatalog();
    const stub = limits.find((x) => x.id === 'LAY_PROTECTION_STUB');
    const custom = limits.find((x) => x.id === 'LAY_OTA_CUSTOM_GAP');
    assert.ok(
      stub && stub.default_value === 0.75,
      'OTA must update LAY_PROTECTION_STUB default_value',
    );
    assert.ok(
      custom && custom.default_value === 0.4,
      'OTA must append new LAY_OTA_CUSTOM_GAP rule',
    );
  }

  // ===== 6. Idle-aware scheduled OTA checker (grace, activity, busy, jank, idle) =====
  {
    const ctx = createBaseContext();
    ctx.EngineController = { phase: 'READY' };
    ctx.PerformanceGuard = { isBusy: () => false };
    vm.runInContext(fs.readFileSync(paths.configHotReload, 'utf8'), ctx);
    vm.runInContext(fs.readFileSync(paths.otaClient, 'utf8'), ctx);

    const ota = ctx.EpOtaCatalogs;
    let clock = 1_700_000_000_000;
    const nowFn = () => clock;
    let fetchCount = 0;
    let nudgeCount = 0;
    const fetcher = async () => { fetchCount += 1; return payload; };
    const nudgeFetcher = async () => { nudgeCount += 1; return { ok: true }; };

    ota.configureScheduler({
      now: nowFn,
      resetStartTime: true,
      startupGraceMs: 90_000,
      checkIntervalMs: 1_800_000,
      userIdleMs: 10_000,
      maxEventLoopLagMs: 50,
      deferBaseMs: 15_000,
      lastUserActivityAt: clock,
    });

    // 6a. Startup grace deferral (never runs right at startup)
    const graceRes = await ota.runScheduledCheck({
      now: nowFn,
      lagProbe: async () => 2,
      fetcher,
      nudgeFetcher,
    });
    assert.equal(graceRes.deferred, true);
    assert.equal(graceRes.reason, 'STARTUP_GRACE');
    assert.equal(graceRes.scheduler.isHostIdle, false);
    assert.equal(graceRes.scheduler.lastDeferredReason, 'STARTUP_GRACE');
    assert.equal(fetchCount, 0);

    // Health revision notification during startup grace queues without immediate fetch
    const qRes = ota.notifyHealthRevision('2026.12.16-r1', { now: nowFn });
    assert.equal(qRes.queued, true);
    assert.equal(qRes.scheduler.pendingHealthRevision, '2026.12.16-r1');
    assert.equal(fetchCount, 0);

    // Advance past 90s startup grace
    clock += 100_000;

    // 6b. User-activity deferral (recent pointer/key activity < 10s ago)
    ota.recordUserActivity(clock - 3_000);
    const activeRes = await ota.runScheduledCheck({
      now: nowFn,
      lagProbe: async () => 2,
      fetcher,
      nudgeFetcher,
    });
    assert.equal(activeRes.deferred, true);
    assert.equal(activeRes.reason, 'USER_ACTIVE');
    assert.equal(activeRes.scheduler.isHostIdle, false);
    assert.equal(fetchCount, 0);

    // Advance past 10s user idle threshold
    clock += 12_000;

    // 6c. Busy-engine / UI deferral (activeBusyTasks, PerformanceGuard, EngineController)
    ctx.state.activeBusyTasks = 1;
    const busyTaskRes = await ota.runScheduledCheck({
      now: nowFn,
      lagProbe: async () => 2,
      fetcher,
      nudgeFetcher,
    });
    assert.equal(busyTaskRes.deferred, true);
    assert.equal(busyTaskRes.reason, 'ENGINE_OR_UI_BUSY');
    ctx.state.activeBusyTasks = 0;

    ctx.PerformanceGuard = { isBusy: () => true };
    const busyGuardRes = await ota.runScheduledCheck({
      now: nowFn,
      lagProbe: async () => 2,
      fetcher,
      nudgeFetcher,
    });
    assert.equal(busyGuardRes.deferred, true);
    assert.equal(busyGuardRes.reason, 'ENGINE_OR_UI_BUSY');
    assert.ok(
      busyGuardRes.retryInMs > busyTaskRes.retryInMs,
      'Exponential backoff must grow on consecutive defers',
    );
    ctx.PerformanceGuard = { isBusy: () => false };

    ctx.EngineController.phase = 'BUSY';
    const busyPhaseRes = await ota.runScheduledCheck({
      now: nowFn,
      lagProbe: async () => 2,
      fetcher,
      nudgeFetcher,
    });
    assert.equal(busyPhaseRes.deferred, true);
    assert.equal(busyPhaseRes.reason, 'ENGINE_OR_UI_BUSY');
    ctx.EngineController.phase = 'READY';
    assert.equal(fetchCount, 0);

    // 6d. Main-thread lag/jank deferral (> 50ms) with capped exponential backoff
    const jank1 = await ota.runScheduledCheck({
      now: nowFn,
      lagProbe: async () => 85,
      fetcher,
      nudgeFetcher,
    });
    assert.equal(jank1.deferred, true);
    assert.equal(jank1.reason, 'MAIN_THREAD_JANK');
    assert.equal(jank1.scheduler.lastMeasuredLagMs, 85);
    const jank2 = await ota.runScheduledCheck({
      now: nowFn,
      lagProbe: async () => 120,
      fetcher,
      nudgeFetcher,
    });
    assert.equal(jank2.deferred, true);
    assert.equal(jank2.reason, 'MAIN_THREAD_JANK');
    assert.ok(jank2.scheduler.consecutiveDefers > jank1.scheduler.consecutiveDefers);
    assert.ok(jank2.retryInMs >= jank1.retryInMs && jank2.retryInMs <= 300_000);
    assert.equal(fetchCount, 0);

    // 6e. Clean idle window executes nudge + catalog fetch + clears defer/pending state
    const cleanRes = await ota.runScheduledCheck({
      now: nowFn,
      lagProbe: async () => 4,
      fetcher,
      nudgeFetcher,
      publicKeyRawB64: testPubKeyB64,
    });
    assert.equal(cleanRes.ok, true);
    assert.equal(cleanRes.deferred, false);
    assert.equal(cleanRes.nudged, true);
    assert.equal(fetchCount, 1);
    assert.equal(nudgeCount, 1);
    assert.equal(cleanRes.scheduler.isHostIdle, true);
    assert.equal(cleanRes.scheduler.lastDeferredReason, null);
    assert.equal(cleanRes.scheduler.consecutiveDefers, 0);
    assert.equal(cleanRes.scheduler.pendingHealthRevision, '');
    assert.equal(cleanRes.scheduler.lastCheckAt, clock);
    assert.equal(ota.getSnapshot().revision, '2026.12.16-r1');

    // Second idle check within checkIntervalMs throttles POST /api/v1/ota/sync nudge
    clock += 60_000;
    const secondRes = await ota.runScheduledCheck({
      now: nowFn,
      lagProbe: async () => 3,
      fetcher,
      nudgeFetcher,
      publicKeyRawB64: testPubKeyB64,
    });
    assert.equal(secondRes.ok, true);
    assert.equal(secondRes.nudged, false);
    assert.equal(nudgeCount, 1);

    // Start & stop scheduler lifecycle
    const started = ota.startScheduler({ now: nowFn });
    assert.equal(started.running, true);
    assert.ok(started.nextCheckAt > clock);
    const stopped = ota.stopScheduler();
    assert.equal(stopped.running, false);
    assert.equal(stopped.nextCheckAt, null);
  }

  console.log('OTA_EXTENSION_TESTS_OK');
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""


@pytest.mark.node
def test_ota_extension_runtime_behavior_with_node() -> None:
    """Run jlc-extension JS modules in Node vm to verify OTA sync, merge, fallback, and bus."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node executable not available on PATH")

    seed, pub = ed25519_generate_keypair()
    _, wrong_pub = ed25519_generate_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")
    wrong_pub_b64 = base64.b64encode(wrong_pub).decode("ascii")
    payload = sign_ota_manifest(_sample_frontend_payload(), seed)
    paths = {
        "otaClient": str(OTA_CLIENT_JS),
        "configHotReload": str(CONFIG_HOT_RELOAD_JS),
        "topologyBlocks": str(TOPOLOGY_BLOCKS_JS),
        "physicsImpedance": str(PHYSICS_IMPEDANCE_JS),
        "filterEsdCalc": str(FILTER_ESD_CALC_JS),
        "rulesConfig": str(RULES_CONFIG_JS),
        "manifestRulesEditor": str(MANIFEST_RULES_EDITOR_JS),
        "topologyStyles": str(TOPOLOGY_STYLES_JS),
    }

    proc = subprocess.run(
        [
            node,
            "-e",
            _NODE_HARNESS,
            json.dumps(paths),
            json.dumps(payload),
            pub_b64,
            wrong_pub_b64,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Node harness failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "OTA_EXTENSION_TESTS_OK" in proc.stdout
