  // ===== EpOtaCatalogs: Loopback-Only JSON Data-Pack OTA Client =====
  // Pure JSON data-pack overlay client (zero eval / zero new Function / zero external URLs).
  // Fetches verified catalog packs from the local solver engine (/api/v1/ota/catalogs),
  // caches the last good snapshot in memory + localStorage, and broadcasts reactive
  // updates via EpConfigBus. Gracefully falls back to built-in catalogs when offline.
  const EpOtaCatalogs = (() => {
    const STORAGE_KEY = 'eprjphys_ota_catalogs_v1';
    const EXPECTED_SCHEMA_VERSION = 1;
    const MAX_STORAGE_BYTES = 2_000_000;
    const MAX_REGEX_CHARS = 2048;
    const LOOPBACK_RE = /^http:\/\/(?:127\.0\.0\.1|localhost)(?::([0-9]{1,5}))?\/?$/i;

    function createEmptyCatalogs() {
      return {
        topology_block_rules: [],
        channel_profiles: [],
        interface_profiles: [],
        net_patterns: {},
        esd_catalog: [],
        filter_presets: [],
        port_presets: [],
        design_rules: {},
        layout_limits: {},
        performance_budget: {},
      };
    }

    function createBuiltinSnapshot() {
      return {
        schema_version: EXPECTED_SCHEMA_VERSION,
        active: false,
        pack_id: 'builtin',
        revision: '0',
        published_at: '',
        applied_at: '',
        sha256: '',
        domains_summary: {},
        catalogs: createEmptyCatalogs(),
        source: 'builtin',
        lastSyncedAt: null,
        lastError: null,
      };
    }

    let snapshot = createBuiltinSnapshot();
    let syncInFlight = null;

    function isPlainObject(val) {
      return Boolean(val) && typeof val === 'object' && !Array.isArray(val);
    }

    function deepClone(val) {
      try {
        return JSON.parse(JSON.stringify(val));
      } catch (_e) {
        return val;
      }
    }

    function isSafeRegex(pattern) {
      if (typeof pattern !== 'string') return false;
      const trimmed = pattern.trim();
      if (!trimmed || trimmed.length > MAX_REGEX_CHARS) return false;
      try {
        // eslint-disable-next-line no-new
        new RegExp(trimmed, 'i');
        return true;
      } catch (_e) {
        return false;
      }
    }

    function sanitizeNumMap(raw) {
      if (!isPlainObject(raw)) return {};
      const out = {};
      for (const [k, v] of Object.entries(raw)) {
        const key = String(k || '').trim();
        if (!key) continue;
        if (typeof v === 'boolean') {
          out[key] = v;
        } else if (typeof v === 'number' && Number.isFinite(v)) {
          out[key] = v;
        }
      }
      return out;
    }

    function sanitizeLayoutLimits(raw) {
      if (!isPlainObject(raw)) return {};
      const out = {};
      for (const [k, v] of Object.entries(raw)) {
        const key = String(k || '').trim();
        if (!key) continue;
        if (typeof v === 'boolean') {
          out[key] = { enabled: v };
        } else if (typeof v === 'number' && Number.isFinite(v) && v >= 0) {
          out[key] = { value: v, enabled: true };
        } else if (isPlainObject(v)) {
          const entry = { enabled: v.enabled !== false };
          if (v.value != null && typeof v.value === 'number' && Number.isFinite(v.value) && v.value >= 0) {
            entry.value = v.value;
          }
          if (typeof v.title === 'string' && v.title.trim()) entry.title = v.title.trim();
          if (typeof v.category === 'string' && v.category.trim()) entry.category = v.category.trim();
          if (typeof v.unit === 'string' && v.unit.trim()) entry.unit = v.unit.trim();
          if (typeof v.minimum === 'boolean') entry.minimum = v.minimum;
          out[key] = entry;
        }
      }
      return out;
    }

    function sanitizeTopologyBlockRules(raw) {
      if (!Array.isArray(raw)) return [];
      const validTypes = new Set(['clock', 'io', 'supply', 'storage', 'link', 'chip', 'discrete']);
      const validSides = new Set(['top', 'bottom', 'left', 'right', 'center']);
      const out = [];
      for (let i = 0; i < raw.length; i += 1) {
        const item = raw[i];
        if (!isPlainObject(item) || !isSafeRegex(item.pattern)) continue;
        const entry = { pattern: String(item.pattern).trim() };
        if (typeof item.block_type === 'string' && validTypes.has(item.block_type.trim())) {
          entry.block_type = item.block_type.trim();
        }
        if (typeof item.side === 'string' && validSides.has(item.side.trim())) {
          entry.side = item.side.trim();
        }
        if (typeof item.role === 'string' && item.role.trim()) {
          entry.role = item.role.trim();
        }
        if (entry.block_type || entry.side || entry.role) {
          out.push(entry);
        }
      }
      return out;
    }

    function sanitizeNetPatterns(raw) {
      if (!isPlainObject(raw)) return {};
      const out = {};
      for (const [bucket, list] of Object.entries(raw)) {
        const key = String(bucket || '').trim().toLowerCase();
        if (!key || !Array.isArray(list)) continue;
        const valid = [];
        for (let i = 0; i < list.length; i += 1) {
          if (isSafeRegex(list[i])) {
            valid.push(String(list[i]).trim());
          }
        }
        if (valid.length > 0) {
          out[key] = valid;
        }
      }
      return out;
    }

    function sanitizeChannelProfiles(raw, fallbackInterfaceProfiles) {
      const out = [];
      const seen = new Set();
      const pushEntry = (val, label, extra) => {
        const v = String(val || '').trim();
        const l = String(label || '').trim();
        if (!v || !l || seen.has(v)) return;
        seen.add(v);
        out.push(Object.assign({}, extra || {}, { value: v, label: l }));
      };
      if (Array.isArray(raw)) {
        for (let i = 0; i < raw.length; i += 1) {
          const item = raw[i];
          if (Array.isArray(item) && item.length >= 2) {
            pushEntry(item[0], item[1]);
          } else if (isPlainObject(item)) {
            pushEntry(
              item.value != null ? item.value : item.name,
              item.label != null ? item.label : item.standard,
              item
            );
          }
        }
      }
      if (out.length === 0 && Array.isArray(fallbackInterfaceProfiles)) {
        for (let i = 0; i < fallbackInterfaceProfiles.length; i += 1) {
          const p = fallbackInterfaceProfiles[i];
          if (isPlainObject(p) && p.name) {
            pushEntry(p.name, p.standard || p.name, {
              rate_gbps: p.rate_gbps,
              rise_ps: p.rise_ps,
              zdiff_ohm: p.zdiff_ohm,
            });
          }
        }
      }
      return out;
    }

    function sanitizeDictList(raw) {
      if (!Array.isArray(raw)) return [];
      const out = [];
      for (let i = 0; i < raw.length; i += 1) {
        if (isPlainObject(raw[i])) {
          out.push(deepClone(raw[i]));
        }
      }
      return out;
    }

    function normalizePayload(raw, sourceLabel) {
      if (!isPlainObject(raw)) {
        return { ok: false, error: 'OTA_CATALOG_INVALID_PAYLOAD' };
      }
      // Unwrap nested server envelopes if catalogs itself holds export_frontend_catalogs()
      const inner = isPlainObject(raw.catalogs) && isPlainObject(raw.catalogs.catalogs)
        ? raw.catalogs
        : raw;
      const manifestObj = isPlainObject(raw.manifest)
        ? raw.manifest
        : (isPlainObject(inner.manifest) ? inner.manifest : {});

      const schemaVer =
        inner.schema_version != null
          ? inner.schema_version
          : (manifestObj.schema_version != null ? manifestObj.schema_version : EXPECTED_SCHEMA_VERSION);
      if (typeof schemaVer !== 'number' || schemaVer !== EXPECTED_SCHEMA_VERSION) {
        return { ok: false, error: 'OTA_CATALOG_SCHEMA_MISMATCH' };
      }

      const catSrc = isPlainObject(inner.catalogs) ? inner.catalogs : {};
      // Support both flat export_frontend_catalogs() keys and domain-grouped keys
      const topoDom = isPlainObject(catSrc.topology_parts) ? catSrc.topology_parts : {};
      const ifaceDom = isPlainObject(catSrc.interfaces_and_nets) ? catSrc.interfaces_and_nets : {};
      const protDom = isPlainObject(catSrc.protection_and_audit) ? catSrc.protection_and_audit : {};
      const numDom = isPlainObject(catSrc.numeric_rules) ? catSrc.numeric_rules : {};

      const rawInterfaceProfiles = Array.isArray(catSrc.interface_profiles)
        ? catSrc.interface_profiles
        : (Array.isArray(ifaceDom.interface_profiles) ? ifaceDom.interface_profiles : []);
      const rawChannelProfiles = Array.isArray(catSrc.channel_profiles)
        ? catSrc.channel_profiles
        : (Array.isArray(ifaceDom.frontend_channel_profiles) ? ifaceDom.frontend_channel_profiles : []);

      const catalogs = {
        topology_block_rules: sanitizeTopologyBlockRules(
          catSrc.topology_block_rules != null ? catSrc.topology_block_rules : topoDom.frontend_block_rules
        ),
        channel_profiles: sanitizeChannelProfiles(rawChannelProfiles, rawInterfaceProfiles),
        interface_profiles: sanitizeDictList(rawInterfaceProfiles),
        net_patterns: sanitizeNetPatterns(
          catSrc.net_patterns != null ? catSrc.net_patterns : ifaceDom.net_patterns
        ),
        esd_catalog: sanitizeDictList(
          catSrc.esd_catalog != null ? catSrc.esd_catalog : protDom.esd_catalog
        ),
        filter_presets: sanitizeDictList(
          catSrc.filter_presets != null ? catSrc.filter_presets : protDom.filter_presets
        ),
        port_presets: sanitizeDictList(
          catSrc.port_presets != null ? catSrc.port_presets : protDom.port_presets
        ),
        design_rules: sanitizeNumMap(
          catSrc.design_rules != null ? catSrc.design_rules : numDom.design_rules
        ),
        layout_limits: sanitizeLayoutLimits(
          catSrc.layout_limits != null ? catSrc.layout_limits : numDom.layout_limits
        ),
        performance_budget: sanitizeNumMap(
          catSrc.performance_budget != null ? catSrc.performance_budget : numDom.performance_budget
        ),
      };

      const revision = String(
        raw.revision != null
          ? raw.revision
          : (inner.revision != null
              ? inner.revision
              : (manifestObj.revision != null ? manifestObj.revision : '0'))
      ).trim() || '0';
      const packId = String(
        inner.pack_id || manifestObj.pack_id || (revision === '0' ? 'builtin' : 'ota-pack')
      ).trim();
      const sha256 = String(raw.sha256 || inner.sha256 || '').trim().toLowerCase();
      const hasAnyCatalogData =
        catalogs.topology_block_rules.length > 0 ||
        catalogs.channel_profiles.length > 0 ||
        catalogs.interface_profiles.length > 0 ||
        Object.keys(catalogs.net_patterns).length > 0 ||
        catalogs.esd_catalog.length > 0 ||
        catalogs.filter_presets.length > 0 ||
        catalogs.port_presets.length > 0 ||
        Object.keys(catalogs.design_rules).length > 0 ||
        Object.keys(catalogs.layout_limits).length > 0 ||
        Object.keys(catalogs.performance_budget).length > 0;
      const active =
        typeof inner.active === 'boolean'
          ? inner.active
          : (typeof raw.active === 'boolean' ? raw.active : (hasAnyCatalogData || (revision !== '0' && Boolean(sha256))));

      return {
        ok: true,
        snapshot: {
          schema_version: EXPECTED_SCHEMA_VERSION,
          active,
          pack_id: packId,
          revision,
          published_at: String(inner.published_at || manifestObj.published_at || '').trim(),
          applied_at: String(inner.applied_at || '').trim(),
          sha256,
          domains_summary: isPlainObject(inner.domains_summary)
            ? deepClone(inner.domains_summary)
            : (isPlainObject(manifestObj.domains_summary) ? deepClone(manifestObj.domains_summary) : {}),
          catalogs,
          source: sourceLabel || 'engine',
          lastSyncedAt: Date.now(),
          lastError: null,
        },
      };
    }

    function persistToStorage(snap) {
      try {
        if (typeof window === 'undefined' || !window.localStorage) return;
        if (!snap || !snap.active) {
          window.localStorage.removeItem(STORAGE_KEY);
          return;
        }
        const serialized = JSON.stringify({
          schema_version: snap.schema_version,
          active: snap.active,
          pack_id: snap.pack_id,
          revision: snap.revision,
          published_at: snap.published_at,
          applied_at: snap.applied_at,
          sha256: snap.sha256,
          domains_summary: snap.domains_summary,
          catalogs: snap.catalogs,
        });
        if (serialized.length <= MAX_STORAGE_BYTES) {
          window.localStorage.setItem(STORAGE_KEY, serialized);
        }
      } catch (_e) {
        // Ignore storage quota or sandbox errors
      }
    }

    function restoreFromStorage() {
      try {
        if (typeof window === 'undefined' || !window.localStorage) return false;
        const raw = window.localStorage.getItem(STORAGE_KEY);
        if (!raw || raw.length > MAX_STORAGE_BYTES) return false;
        const parsed = JSON.parse(raw);
        const norm = normalizePayload(parsed, 'local_cache');
        if (norm.ok && norm.snapshot && norm.snapshot.active) {
          snapshot = norm.snapshot;
          return true;
        }
      } catch (_e) {
        // Ignore corrupt storage and keep built-in fallback
      }
      return false;
    }

    function computeAffectedBusDomains(prevSnap, nextSnap) {
      const domains = ['ota_catalogs'];
      const prevCat = (prevSnap && prevSnap.catalogs) || createEmptyCatalogs();
      const nextCat = (nextSnap && nextSnap.catalogs) || createEmptyCatalogs();
      const diff = (a, b) => JSON.stringify(a) !== JSON.stringify(b);

      if (diff(prevCat.topology_block_rules, nextCat.topology_block_rules)) {
        domains.push('topology_query');
      }
      if (
        diff(prevCat.channel_profiles, nextCat.channel_profiles) ||
        diff(prevCat.interface_profiles, nextCat.interface_profiles) ||
        diff(prevCat.net_patterns, nextCat.net_patterns)
      ) {
        domains.push('si_study');
      }
      if (
        diff(prevCat.esd_catalog, nextCat.esd_catalog) ||
        diff(prevCat.filter_presets, nextCat.filter_presets) ||
        diff(prevCat.port_presets, nextCat.port_presets)
      ) {
        domains.push('filter_esd');
      }
      if (diff(prevCat.design_rules, nextCat.design_rules)) {
        domains.push('design_rules');
      }
      if (diff(prevCat.layout_limits, nextCat.layout_limits)) {
        domains.push('layout_limits');
      }
      return domains;
    }

    function emitBusUpdate(domains, meta) {
      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
        try {
          EpConfigBus.emitChange(domains, Object.assign({ source: 'ota_catalogs' }, meta || {}));
        } catch (_e) {
          // Ignore bus callback errors
        }
      } else if (typeof Bus !== 'undefined' && Bus && typeof Bus.emit === 'function') {
        try {
          Bus.emit('ota:catalogs_updated', Object.assign({ domains }, meta || {}));
        } catch (_e2) {
          // Ignore
        }
      }
    }

    function isLoopbackOrigin(origin) {
      if (typeof validateLoopbackOtaOrigin === 'function') {
        try {
          validateLoopbackOtaOrigin(origin);
          return true;
        } catch (_e) {
          return false;
        }
      }
      const trimmed = String(origin || '').trim();
      const m = LOOPBACK_RE.exec(trimmed);
      if (!m) return false;
      if (m[1] !== undefined) {
        const port = Number(m[1]);
        if (!Number.isInteger(port) || port < 1 || port > 65535) return false;
      }
      return true;
    }

    function getSnapshot() {
      return Object.assign({}, snapshot, {
        domains_summary: deepClone(snapshot.domains_summary),
        catalogs: deepClone(snapshot.catalogs),
      });
    }

    function getDomain(name) {
      const key = String(name || '').trim();
      if (!key) return null;
      const cats = snapshot.catalogs || createEmptyCatalogs();
      if (Object.prototype.hasOwnProperty.call(cats, key)) {
        return deepClone(cats[key]);
      }
      // Support domain-grouped accessors as well
      if (key === 'topology_parts') {
        return { frontend_block_rules: deepClone(cats.topology_block_rules) };
      }
      if (key === 'interfaces_and_nets') {
        return {
          frontend_channel_profiles: deepClone(cats.channel_profiles),
          interface_profiles: deepClone(cats.interface_profiles),
          net_patterns: deepClone(cats.net_patterns),
        };
      }
      if (key === 'protection_and_audit') {
        return {
          esd_catalog: deepClone(cats.esd_catalog),
          filter_presets: deepClone(cats.filter_presets),
          port_presets: deepClone(cats.port_presets),
        };
      }
      if (key === 'numeric_rules') {
        return {
          design_rules: deepClone(cats.design_rules),
          layout_limits: deepClone(cats.layout_limits),
          performance_budget: deepClone(cats.performance_budget),
        };
      }
      return null;
    }

    function applySnapshot(payload, opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const norm = normalizePayload(payload, o.source || 'engine');
      if (!norm.ok) {
        snapshot.lastError = norm.error;
        return { ok: false, error: norm.error, snapshot: getSnapshot() };
      }
      const prev = snapshot;
      const next = norm.snapshot;
      const changed =
        prev.active !== next.active ||
        prev.revision !== next.revision ||
        prev.sha256 !== next.sha256 ||
        JSON.stringify(prev.catalogs) !== JSON.stringify(next.catalogs);
      snapshot = next;
      if (o.persist !== false) {
        persistToStorage(next);
      }
      const affectedDomains = changed ? computeAffectedBusDomains(prev, next) : [];
      if (changed && !o.silent) {
        emitBusUpdate(affectedDomains, {
          revision: next.revision,
          sha256: next.sha256,
          pack_id: next.pack_id,
        });
      }
      return {
        ok: true,
        changed,
        revision: next.revision,
        sha256: next.sha256,
        affectedDomains,
        snapshot: getSnapshot(),
      };
    }

    function reset(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const prev = snapshot;
      const next = createBuiltinSnapshot();
      const affectedDomains = computeAffectedBusDomains(prev, next);
      snapshot = next;
      try {
        if (typeof window !== 'undefined' && window.localStorage) {
          window.localStorage.removeItem(STORAGE_KEY);
        }
      } catch (_e) {
        // Ignore storage errors
      }
      if (!o.silent && (prev.active || affectedDomains.length > 1)) {
        emitBusUpdate(affectedDomains, { revision: '0', reset: true });
      }
      return getSnapshot();
    }

    async function syncIfNeeded(healthRevision, opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const revHint = typeof healthRevision === 'string' ? healthRevision.trim() : '';

      // Enforce loopback-only OTA data-pack origin
      const origin =
        typeof o.origin === 'string' && o.origin.trim()
          ? o.origin.trim()
          : (typeof getValidatedBridgeBase === 'function' ? getValidatedBridgeBase() : 'http://127.0.0.1:49620');
      if (!isLoopbackOrigin(origin)) {
        return {
          ok: false,
          skipped: true,
          reason: 'OTA_ORIGIN_NOT_LOOPBACK',
          snapshot: getSnapshot(),
        };
      }

      if (!o.force && revHint && snapshot.revision === revHint && (snapshot.active || revHint === '0')) {
        return {
          ok: true,
          unchanged: true,
          revision: snapshot.revision,
          snapshot: getSnapshot(),
        };
      }

      if (syncInFlight) {
        return await syncInFlight;
      }

      syncInFlight = (async () => {
        try {
          let resp;
          if (typeof o.fetcher === 'function') {
            resp = await o.fetcher('/api/v1/ota/catalogs');
          } else if (typeof bridgeRequest === 'function') {
            resp = await bridgeRequest('/api/v1/ota/catalogs', 'GET', null, { timeoutMs: o.timeoutMs || 6000 });
          } else {
            return {
              ok: false,
              error: 'OTA_FETCH_UNAVAILABLE',
              snapshot: getSnapshot(),
            };
          }
          return applySnapshot(resp, { source: 'engine', silent: Boolean(o.silent) });
        } catch (err) {
          const msg = (err && err.message) ? String(err.message) : String(err || 'OTA_SYNC_FAILED');
          snapshot.lastError = msg;
          return {
            ok: false,
            error: msg,
            snapshot: getSnapshot(),
          };
        } finally {
          syncInFlight = null;
        }
      })();

      return await syncInFlight;
    }

    // ===== Idle-Aware Scheduled Automatic OTA Update Checker =====
    const DEFAULT_STARTUP_GRACE_MS = 90_000;
    const DEFAULT_CHECK_INTERVAL_MS = 1_800_000; // 30 minutes
    const DEFAULT_USER_IDLE_MS = 10_000;
    const DEFAULT_MAX_EVENT_LOOP_LAG_MS = 50;
    const DEFAULT_DEFER_BASE_MS = 15_000;
    const DEFAULT_DEFER_MAX_MS = 300_000;
    const JANK_PROBE_SLICE_MS = 20;
    const ACTIVITY_EVENTS = ['pointerdown', 'pointermove', 'mousedown', 'wheel', 'keydown', 'touchstart', 'input'];

    const initNow = Date.now();
    const sched = {
      running: false,
      startedAt: initNow,
      startupGraceMs: DEFAULT_STARTUP_GRACE_MS,
      startupGraceUntil: initNow + DEFAULT_STARTUP_GRACE_MS,
      checkIntervalMs: DEFAULT_CHECK_INTERVAL_MS,
      userIdleMs: DEFAULT_USER_IDLE_MS,
      maxEventLoopLagMs: DEFAULT_MAX_EVENT_LOOP_LAG_MS,
      deferBaseMs: DEFAULT_DEFER_BASE_MS,
      deferMaxMs: DEFAULT_DEFER_MAX_MS,
      nudgeRemoteSync: true,
      lastUserActivityAt: initNow,
      lastCheckAt: null,
      nextCheckAt: null,
      lastNudgeAt: null,
      lastDeferredReason: null,
      consecutiveDefers: 0,
      pendingHealthRevision: '',
      lastMeasuredLagMs: null,
      timerId: null,
      listenersBound: false,
      checkInFlight: null,
    };

    function nowMs(opts) {
      if (opts && typeof opts.now === 'function') return Number(opts.now());
      return Date.now();
    }

    function recordUserActivity(ts) {
      const t = typeof ts === 'number' && Number.isFinite(ts) ? ts : Date.now();
      if (t > sched.lastUserActivityAt) {
        sched.lastUserActivityAt = t;
      }
    }

    function onDomActivity() {
      const t = Date.now();
      if (t - sched.lastUserActivityAt >= 250) {
        sched.lastUserActivityAt = t;
      }
    }

    function bindActivityListeners() {
      if (sched.listenersBound) return;
      if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
      for (let i = 0; i < ACTIVITY_EVENTS.length; i += 1) {
        try {
          window.addEventListener(ACTIVITY_EVENTS[i], onDomActivity, { passive: true, capture: true });
        } catch (_e) {
          // Ignore sandboxed listener restrictions
        }
      }
      sched.listenersBound = true;
    }

    function unbindActivityListeners() {
      if (!sched.listenersBound) return;
      if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
        for (let i = 0; i < ACTIVITY_EVENTS.length; i += 1) {
          try {
            window.removeEventListener(ACTIVITY_EVENTS[i], onDomActivity, { capture: true });
          } catch (_e) {
            // Ignore
          }
        }
      }
      sched.listenersBound = false;
    }

    function isEngineOrUiBusy() {
      if (typeof state !== 'undefined' && state) {
        if (Number(state.activeBusyTasks) > 0) return true;
        if (Number(state.activePerfModeTasks) > 0) return true;
        if (state.impedanceRescanning === true) return true;
        if (state.vcs && state.vcs.ciBusy === true) return true;
      }
      if (
        typeof PerformanceGuard !== 'undefined' &&
        PerformanceGuard &&
        typeof PerformanceGuard.isBusy === 'function' &&
        PerformanceGuard.isBusy()
      ) {
        return true;
      }
      if (typeof EngineController !== 'undefined' && EngineController) {
        const ph = EngineController.phase;
        if (ph === 'BUSY' || ph === 'DRAINING' || ph === 'PROBING' || ph === 'STARTING') {
          return true;
        }
      }
      return false;
    }

    function isHostIdleNow(opts) {
      const t = nowMs(opts);
      if (t < sched.startupGraceUntil) return false;
      if (isEngineOrUiBusy()) return false;
      if (t - sched.lastUserActivityAt < sched.userIdleMs) return false;
      return true;
    }

    async function measureMainThreadLagMs(opts) {
      if (opts && typeof opts.lagProbe === 'function') {
        const measured = await opts.lagProbe();
        const num = Number(measured);
        return Number.isFinite(num) && num >= 0 ? num : 0;
      }
      const start = Date.now();
      await new Promise((resolve) => {
        const id = setTimeout(resolve, JANK_PROBE_SLICE_MS);
        if (id && typeof id.unref === 'function') id.unref();
      });
      let lag = Math.max(0, Date.now() - start - JANK_PROBE_SLICE_MS);
      if (typeof requestIdleCallback === 'function') {
        const idlePenalty = await new Promise((resolve) => {
          try {
            requestIdleCallback(
              (deadline) => {
                if (deadline && !deadline.didTimeout && typeof deadline.timeRemaining === 'function') {
                  resolve(deadline.timeRemaining() < 5 ? sched.maxEventLoopLagMs + 1 : 0);
                } else {
                  resolve(0);
                }
              },
              { timeout: 100 }
            );
          } catch (_e) {
            resolve(0);
          }
        });
        if (idlePenalty > lag) lag = idlePenalty;
      }
      return lag;
    }

    function clearSchedulerTimer() {
      if (sched.timerId != null) {
        clearTimeout(sched.timerId);
        sched.timerId = null;
      }
    }

    function computeBackoffMs(defers) {
      const exp = Math.max(0, Math.min(8, Number(defers) - 1));
      return Math.min(sched.deferMaxMs, sched.deferBaseMs * Math.pow(2, exp));
    }

    function scheduleNextTimer(delayMs, opts) {
      clearSchedulerTimer();
      const t = nowMs(opts);
      const safeDelay = Math.max(100, Math.floor(Number(delayMs) || sched.checkIntervalMs));
      sched.nextCheckAt = t + safeDelay;
      if (!sched.running) return;
      sched.timerId = setTimeout(() => {
        sched.timerId = null;
        runScheduledCheck().catch(() => {});
      }, safeDelay);
      if (sched.timerId && typeof sched.timerId.unref === 'function') {
        sched.timerId.unref();
      }
    }

    function configureScheduler(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const t = nowMs(o);
      if (typeof o.startupGraceMs === 'number' && Number.isFinite(o.startupGraceMs) && o.startupGraceMs >= 0) {
        sched.startupGraceMs = Math.floor(o.startupGraceMs);
        sched.startupGraceUntil = sched.startedAt + sched.startupGraceMs;
      }
      if (typeof o.startupGraceUntil === 'number' && Number.isFinite(o.startupGraceUntil)) {
        sched.startupGraceUntil = Math.floor(o.startupGraceUntil);
      }
      if (typeof o.checkIntervalMs === 'number' && Number.isFinite(o.checkIntervalMs) && o.checkIntervalMs >= 1000) {
        sched.checkIntervalMs = Math.floor(o.checkIntervalMs);
      }
      if (typeof o.userIdleMs === 'number' && Number.isFinite(o.userIdleMs) && o.userIdleMs >= 0) {
        sched.userIdleMs = Math.floor(o.userIdleMs);
      }
      if (typeof o.maxEventLoopLagMs === 'number' && Number.isFinite(o.maxEventLoopLagMs) && o.maxEventLoopLagMs >= 0) {
        sched.maxEventLoopLagMs = Number(o.maxEventLoopLagMs);
      }
      if (typeof o.deferBaseMs === 'number' && Number.isFinite(o.deferBaseMs) && o.deferBaseMs >= 100) {
        sched.deferBaseMs = Math.floor(o.deferBaseMs);
      }
      if (typeof o.deferMaxMs === 'number' && Number.isFinite(o.deferMaxMs) && o.deferMaxMs >= sched.deferBaseMs) {
        sched.deferMaxMs = Math.floor(o.deferMaxMs);
      }
      if (typeof o.nudgeRemoteSync === 'boolean') {
        sched.nudgeRemoteSync = o.nudgeRemoteSync;
      }
      if (typeof o.lastUserActivityAt === 'number' && Number.isFinite(o.lastUserActivityAt)) {
        sched.lastUserActivityAt = o.lastUserActivityAt;
      }
      if (o.resetStartTime) {
        sched.startedAt = t;
        sched.startupGraceUntil = t + sched.startupGraceMs;
      }
      return getSchedulerState({ now: () => t });
    }

    function getSchedulerState(opts) {
      return {
        running: sched.running,
        startedAt: sched.startedAt,
        startupGraceUntil: sched.startupGraceUntil,
        startupGraceMs: sched.startupGraceMs,
        checkIntervalMs: sched.checkIntervalMs,
        userIdleMs: sched.userIdleMs,
        maxEventLoopLagMs: sched.maxEventLoopLagMs,
        lastUserActivityAt: sched.lastUserActivityAt,
        lastCheckAt: sched.lastCheckAt,
        nextCheckAt: sched.nextCheckAt,
        lastNudgeAt: sched.lastNudgeAt,
        lastDeferredReason: sched.lastDeferredReason,
        consecutiveDefers: sched.consecutiveDefers,
        pendingHealthRevision: sched.pendingHealthRevision,
        lastMeasuredLagMs: sched.lastMeasuredLagMs,
        isHostIdle: isHostIdleNow(opts),
      };
    }

    function deferCheck(reason, opts, customDelayMs) {
      sched.lastDeferredReason = reason;
      sched.consecutiveDefers += 1;
      const delay =
        typeof customDelayMs === 'number' && Number.isFinite(customDelayMs) && customDelayMs > 0
          ? customDelayMs
          : computeBackoffMs(sched.consecutiveDefers);
      if (sched.running) {
        scheduleNextTimer(delay, opts);
      }
      return {
        ok: false,
        deferred: true,
        reason,
        retryInMs: delay,
        scheduler: getSchedulerState(opts),
      };
    }

    async function runScheduledCheck(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      if (sched.checkInFlight) {
        return await sched.checkInFlight;
      }
      sched.checkInFlight = (async () => {
        const t = nowMs(o);
        const origin =
          typeof o.origin === 'string' && o.origin.trim()
            ? o.origin.trim()
            : (typeof getValidatedBridgeBase === 'function' ? getValidatedBridgeBase() : 'http://127.0.0.1:49620');
        if (!isLoopbackOrigin(origin)) {
          sched.lastDeferredReason = 'OTA_ORIGIN_NOT_LOOPBACK';
          if (sched.running) scheduleNextTimer(sched.checkIntervalMs, o);
          return {
            ok: false,
            skipped: true,
            reason: 'OTA_ORIGIN_NOT_LOOPBACK',
            scheduler: getSchedulerState(o),
          };
        }

        // 1. Startup grace period check (never run OTA immediately on startup/open)
        if (!o.bypassStartupGrace && t < sched.startupGraceUntil) {
          return deferCheck('STARTUP_GRACE', o, Math.max(1000, sched.startupGraceUntil - t));
        }

        // 2. Engine / UI busy check (never interrupt solve, patch, CI, or heavy render)
        if (isEngineOrUiBusy()) {
          return deferCheck('ENGINE_OR_UI_BUSY', o);
        }

        // 3. User interaction idle check
        const idleElapsed = t - sched.lastUserActivityAt;
        if (idleElapsed < sched.userIdleMs) {
          const waitMore = Math.max(1000, sched.userIdleMs - idleElapsed);
          return deferCheck('USER_ACTIVE', o, waitMore);
        }

        // 4. Main-thread responsiveness / jank probe
        const lagMs = await measureMainThreadLagMs(o);
        sched.lastMeasuredLagMs = lagMs;
        if (lagMs > sched.maxEventLoopLagMs) {
          return deferCheck('MAIN_THREAD_JANK', o);
        }

        // Re-check busy/activity right after async lag probe
        if (isEngineOrUiBusy()) {
          return deferCheck('ENGINE_OR_UI_BUSY', o);
        }

        // Clean idle window achieved!
        sched.consecutiveDefers = 0;
        sched.lastDeferredReason = null;
        sched.lastCheckAt = nowMs(o);

        // Optionally nudge engine remote sync (throttled to checkIntervalMs)
        const shouldNudge =
          (o.nudgeRemoteSync !== undefined ? Boolean(o.nudgeRemoteSync) : sched.nudgeRemoteSync) &&
          (sched.lastNudgeAt === null || sched.lastCheckAt - sched.lastNudgeAt >= sched.checkIntervalMs);
        let nudged = false;
        if (shouldNudge) {
          sched.lastNudgeAt = sched.lastCheckAt;
          try {
            if (typeof o.nudgeFetcher === 'function') {
              await o.nudgeFetcher('/api/v1/ota/sync');
              nudged = true;
            } else if (typeof bridgeRequest === 'function') {
              await bridgeRequest('/api/v1/ota/sync', 'POST', {}, { timeoutMs: 8000 });
              nudged = true;
            }
          } catch (_eNudge) {
            // Remote sync may be unconfigured or offline; proceed with local catalog check
          }
        }

        const revHint = sched.pendingHealthRevision;
        const syncRes = await syncIfNeeded(revHint, {
          force: Boolean(o.force || nudged || revHint),
          origin,
          fetcher: o.fetcher,
          timeoutMs: o.timeoutMs,
          silent: o.silent,
        });
        if (syncRes && syncRes.ok) {
          sched.pendingHealthRevision = '';
        }
        if (sched.running) {
          scheduleNextTimer(sched.checkIntervalMs, o);
        }
        return Object.assign({}, syncRes, {
          deferred: false,
          nudged,
          scheduler: getSchedulerState(o),
        });
      })();

      try {
        return await sched.checkInFlight;
      } finally {
        sched.checkInFlight = null;
      }
    }

    function notifyHealthRevision(healthRevision, opts) {
      const rev = typeof healthRevision === 'string' ? healthRevision.trim() : '';
      if (!rev || (rev === snapshot.revision && (snapshot.active || rev === '0'))) {
        return { queued: false, reason: 'UNCHANGED', scheduler: getSchedulerState(opts) };
      }
      sched.pendingHealthRevision = rev;
      const t = nowMs(opts);
      const graceRemain = Math.max(0, sched.startupGraceUntil - t);
      const idleRemain = Math.max(0, sched.userIdleMs - (t - sched.lastUserActivityAt));
      const delay = Math.max(graceRemain, idleRemain, 1000);
      if (sched.running) {
        if (sched.nextCheckAt === null || t + delay < sched.nextCheckAt) {
          scheduleNextTimer(delay, opts);
        }
      }
      return { queued: true, revision: rev, delayMs: delay, scheduler: getSchedulerState(opts) };
    }

    function startScheduler(opts) {
      if (opts && typeof opts === 'object') {
        configureScheduler(opts);
      }
      bindActivityListeners();
      sched.running = true;
      const t = nowMs(opts);
      const initialDelay = Math.max(1000, sched.startupGraceUntil - t);
      scheduleNextTimer(initialDelay, opts);
      return getSchedulerState(opts);
    }

    function stopScheduler() {
      sched.running = false;
      clearSchedulerTimer();
      unbindActivityListeners();
      sched.nextCheckAt = null;
      return getSchedulerState();
    }

    // Restore cached OTA snapshot silently on startup if available
    restoreFromStorage();

    const api = {
      STORAGE_KEY,
      EXPECTED_SCHEMA_VERSION,
      DEFAULT_STARTUP_GRACE_MS,
      DEFAULT_CHECK_INTERVAL_MS,
      DEFAULT_USER_IDLE_MS,
      DEFAULT_MAX_EVENT_LOOP_LAG_MS,
      getSnapshot,
      getDomain,
      syncIfNeeded,
      applySnapshot,
      reset,
      startScheduler,
      stopScheduler,
      configureScheduler,
      runScheduledCheck,
      notifyHealthRevision,
      recordUserActivity,
      getSchedulerState,
    };

    if (typeof globalThis !== 'undefined') {
      globalThis.EpOtaCatalogs = api;
    }
    if (typeof window !== 'undefined') {
      window.EpOtaCatalogs = api;
    }
    return api;
  })();
