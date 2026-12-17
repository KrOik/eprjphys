  // ===== EpConfigBus: Reactive Hot-Reload Coordinator across all workspaces =====
  const EpConfigBus = (() => {
    const DOMAINS = Object.freeze([
      'design_rules',
      'layout_limits',
      'manifest',
      'power_intent',
      'si_study',
      'gnd_config',
      'silkscreen_dfm',
      'filter_esd',
      'topology_query',
      'vcs_diff',
      'engine_runtime',
      'ota_catalogs',
    ]);

    const revisions = Object.create(null);
    for (let i = 0; i < DOMAINS.length; i += 1) {
      revisions[DOMAINS[i]] = 0;
    }

    // id -> { id, domains: Set<string>|null, isActive: fn, onInvalidate: fn|null, onReload: fn|null, pending: Set<string>, timer: number|null }
    const handlers = new Map();

    function normalizeDomains(domains) {
      const list = Array.isArray(domains) ? domains : (domains ? [domains] : []);
      const out = [];
      for (let i = 0; i < list.length; i += 1) {
        const d = String(list[i] || '').trim();
        if (d && out.indexOf(d) < 0) out.push(d);
      }
      return out;
    }

    function getRevision(domain) {
      return Number(revisions[domain] || 0);
    }

    function getRevisions() {
      return Object.assign({}, revisions);
    }

    function isAutoReloadEnabled() {
      return !(typeof state !== 'undefined' && state && state.autoHotReloadOnConfigChange === false);
    }

    function setAutoReload(enabled) {
      const next = Boolean(enabled);
      if (typeof state !== 'undefined' && state) {
        state.autoHotReloadOnConfigChange = next;
      }
      try {
        if (typeof AUTO_HOT_RELOAD_STORAGE_KEY === 'string' && window.localStorage) {
          window.localStorage.setItem(AUTO_HOT_RELOAD_STORAGE_KEY, next ? '1' : '0');
        }
      } catch (_e) {
        // Ignore storage errors
      }
      return next;
    }

    function registerHandler(id, fnOrOpts, maybeFn) {
      const key = String(id || '').trim();
      if (!key) throw new Error('EpConfigBus.registerHandler requires a non-empty id');
      let domains = null;
      let isActive = () => (typeof Router !== 'undefined' && Router && typeof Router.current === 'function' && Router.current() === key);
      let onInvalidate = null;
      let onReload = null;

      if (typeof fnOrOpts === 'function') {
        onReload = fnOrOpts;
      } else if (Array.isArray(fnOrOpts)) {
        const norm = normalizeDomains(fnOrOpts);
        domains = norm.length > 0 ? new Set(norm) : null;
        if (typeof maybeFn === 'function') onReload = maybeFn;
      } else if (fnOrOpts && typeof fnOrOpts === 'object') {
        if (Array.isArray(fnOrOpts.domains) && fnOrOpts.domains.length > 0) {
          domains = new Set(normalizeDomains(fnOrOpts.domains));
        }
        if (typeof fnOrOpts.isActive === 'function') isActive = fnOrOpts.isActive;
        if (typeof fnOrOpts.onInvalidate === 'function') onInvalidate = fnOrOpts.onInvalidate;
        if (typeof fnOrOpts.onReload === 'function') onReload = fnOrOpts.onReload;
      }

      const prev = handlers.get(key);
      const pending = prev ? prev.pending : new Set();
      if (prev && prev.timer != null) clearTimeout(prev.timer);

      const entry = {
        id: key,
        domains,
        isActive,
        onInvalidate,
        onReload,
        pending,
        timer: null,
      };
      handlers.set(key, entry);

      return () => {
        const cur = handlers.get(key);
        if (cur === entry) {
          if (cur.timer != null) clearTimeout(cur.timer);
          handlers.delete(key);
        }
      };
    }

    function invalidateSharedCaches(changedDomains) {
      const has = (d) => changedDomains.indexOf(d) >= 0;
      if (has('design_rules') || has('layout_limits') || has('power_intent') || has('manifest') || has('ota_catalogs')) {
        if (typeof invalidateBoardClientCache === 'function' && typeof state !== 'undefined' && state) {
          try {
            invalidateBoardClientCache(state.geometryHash || state.boardToken);
          } catch (_e) { /* ignore */ }
        }
      }
      if (has('power_intent') || has('design_rules') || has('manifest')) {
        if (typeof Integrity !== 'undefined' && Integrity && typeof Integrity.invalidateCache === 'function') {
          try { Integrity.invalidateCache(); } catch (_e) { /* ignore */ }
        }
      }
      if (has('power_intent') || has('topology_query') || has('design_rules') || has('ota_catalogs')) {
        if (typeof TopologyWorkbench !== 'undefined' && TopologyWorkbench && typeof TopologyWorkbench.invalidate === 'function') {
          try { TopologyWorkbench.invalidate(); } catch (_e) { /* ignore */ }
        }
      }
      if (has('design_rules') || has('power_intent') || has('gnd_config')) {
        if (typeof GndWorkbench !== 'undefined' && GndWorkbench && typeof GndWorkbench.invalidate === 'function') {
          try { GndWorkbench.invalidate(); } catch (_e) { /* ignore */ }
        }
      }
      if (has('manifest') && typeof state !== 'undefined' && state && state.vcs) {
        if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.syncManifestSummaryToVcs === 'function') {
          try { ManifestRulesEditor.syncManifestSummaryToVcs(); } catch (_e) { /* ignore */ }
        }
      }
    }

    function scheduleReload(entry, opts) {
      if (!entry || typeof entry.onReload !== 'function') return;
      if (entry.timer != null) clearTimeout(entry.timer);
      entry.timer = setTimeout(() => {
        entry.timer = null;
        if (entry.pending.size === 0) return;
        const domains = Array.from(entry.pending);
        entry.pending.clear();
        const ev = { domains, revisions: getRevisions(), opts: opts || {} };
        try {
          const res = entry.onReload(ev);
          if (res && typeof res.catch === 'function') {
            res.catch((err) => console.error('[EpConfigBus reload]', entry.id, err));
          }
        } catch (err) {
          console.error('[EpConfigBus reload]', entry.id, err);
        }
      }, 45);
    }

    function emitChange(domains, opts) {
      const changed = normalizeDomains(domains);
      if (changed.length === 0) return getRevisions();
      const o = opts && typeof opts === 'object' ? opts : {};

      for (let i = 0; i < changed.length; i += 1) {
        const d = changed[i];
        revisions[d] = Number(revisions[d] || 0) + 1;
      }

      invalidateSharedCaches(changed);

      const autoReload = isAutoReloadEnabled() || Boolean(o.forceReload);
      const revSnapshot = getRevisions();

      handlers.forEach((entry) => {
        const matched = entry.domains
          ? changed.filter((d) => entry.domains.has(d))
          : changed.slice();
        if (matched.length === 0) return;

        if (typeof entry.onInvalidate === 'function') {
          try {
            entry.onInvalidate({ domains: matched, revisions: revSnapshot, opts: o });
          } catch (err) {
            console.error('[EpConfigBus invalidate]', entry.id, err);
          }
        }

        for (let i = 0; i < matched.length; i += 1) {
          entry.pending.add(matched[i]);
        }

        let active = false;
        try {
          active = Boolean(entry.isActive());
        } catch (_e) {
          active = false;
        }
        if (active && autoReload) {
          scheduleReload(entry, o);
        }
      });

      if (typeof Bus !== 'undefined' && Bus && typeof Bus.emit === 'function') {
        Bus.emit('config:changed', { domains: changed, revisions: revSnapshot, opts: o });
      }
      return revSnapshot;
    }

    function flushIfStale(id, opts) {
      const entry = handlers.get(String(id || ''));
      if (!entry || entry.pending.size === 0) return false;
      const o = opts && typeof opts === 'object' ? opts : {};
      if (!isAutoReloadEnabled() && !o.forceReload) return false;
      scheduleReload(entry, Object.assign({ trigger: 'tab_switch' }, o));
      return true;
    }

    function isStale(id) {
      const entry = handlers.get(String(id || ''));
      return Boolean(entry && entry.pending.size > 0);
    }

    function clearStale(id) {
      const entry = handlers.get(String(id || ''));
      if (entry) {
        entry.pending.clear();
        if (entry.timer != null) {
          clearTimeout(entry.timer);
          entry.timer = null;
        }
      }
    }

    return {
      DOMAINS,
      getRevision,
      getRevisions,
      isAutoReloadEnabled,
      setAutoReload,
      registerHandler,
      emitChange,
      flushIfStale,
      isStale,
      clearStale,
    };
  })();
