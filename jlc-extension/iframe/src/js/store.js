  // ===== EDS Shell: store.js — AppContext + event bus + MetricCatalog cache =====
  const Bus = (() => {
    const handlers = new Map();
    return {
      on(evt, fn) {
        if (!handlers.has(evt)) handlers.set(evt, new Set());
        handlers.get(evt).add(fn);
        return () => this.off(evt, fn);
      },
      off(evt, fn) {
        const set = handlers.get(evt);
        if (set) set.delete(fn);
      },
      emit(evt, payload) {
        const set = handlers.get(evt);
        if (!set) return;
        for (const fn of Array.from(set)) {
          try {
            fn(payload);
          } catch (err) {
            console.error('[EprjPhys bus]', evt, err);
          }
        }
      },
    };
  })();

  const LEGACY_METRIC_ALIASES = {
    ir_drop_mv: 'max_drop_mv',
  };

  const DEFAULT_METRIC_CATALOG = (
    typeof BUILT_IN_METRIC_CATALOG !== 'undefined' &&
    BUILT_IN_METRIC_CATALOG &&
    BUILT_IN_METRIC_CATALOG.metrics &&
    typeof BUILT_IN_METRIC_CATALOG.metrics === 'object'
  ) ? BUILT_IN_METRIC_CATALOG.metrics : {};

  const DEFAULT_METRIC_ALIASES = Object.assign(
    {},
    LEGACY_METRIC_ALIASES,
    (
      typeof BUILT_IN_METRIC_CATALOG !== 'undefined' &&
      BUILT_IN_METRIC_CATALOG &&
      BUILT_IN_METRIC_CATALOG.aliases &&
      typeof BUILT_IN_METRIC_CATALOG.aliases === 'object'
    ) ? BUILT_IN_METRIC_CATALOG.aliases : {}
  );

  let metricCatalogMap = Object.assign({}, DEFAULT_METRIC_CATALOG);
  let metricCatalogAliases = Object.assign({}, DEFAULT_METRIC_ALIASES);

  function edsBaseName(p) {
    const s = String(p || '').replace(/[\\/]+$/, '');
    if (!s) return '';
    const parts = s.split(/[\\/]/);
    return parts[parts.length - 1] || s;
  }

  function edsNum(v) {
    const n = Number(v);
    return v != null && v !== '' && Number.isFinite(n) ? n : null;
  }

  function deriveAppContext() {
    /** @type {Partial<typeof state.vcs>} */
    const v = state.vcs || {};
    const summary = (state.analysis && state.analysis.summary) || {};
    const prov = (state.analysis && state.analysis.provenance) || null;
    const head = v.headCommit || null;
    const bs = v.boardStatus || null;
    const dirty = bs ? (bs.state === 'modified' || bs.dirty === true) : Boolean(state.boardDirty);
    let lockInfo = { status: 'unlocked', lock: null, remainingSec: 0 };
    try {
      if (typeof vcsGetActiveLockState === 'function') lockInfo = vcsGetActiveLockState();
    } catch (_e) { /* ignore */ }

    const getEl = (id) => (typeof document !== 'undefined' && document && typeof document.getElementById === 'function' ? document.getElementById(id) : null);
    const condFromInputs = {
      voltage_v: edsNum(getEl('inputVoltage') && /** @type {HTMLInputElement} */ (getEl('inputVoltage')).value),
      current_a: edsNum(getEl('inputCurrent') && /** @type {HTMLInputElement} */ (getEl('inputCurrent')).value),
      ambient_c: 25,
      dx_mm: edsNum(getEl('dxSelect') && /** @type {HTMLSelectElement} */ (getEl('dxSelect')).value),
      coupled: Boolean(getEl('chkCoupled') && /** @type {HTMLInputElement} */ (getEl('chkCoupled')).checked),
    };
    const conditions = prov && prov.conditions && typeof prov.conditions === 'object'
      ? Object.assign({}, condFromInputs, prov.conditions)
      : condFromInputs;
    if (summary.ambient_temp_c != null && edsNum(summary.ambient_temp_c) != null) {
      conditions.ambient_c = edsNum(summary.ambient_temp_c);
    }
    const net = summary.net || (getEl('railSelect') && /** @type {HTMLSelectElement} */ (getEl('railSelect')).value) || '';
    let source = null;
    if (prov && prov.source) source = prov.source;
    else if (state.lastCacheOrigin === 'client' || state.lastCacheOrigin === 'server_memory') source = 'cache_memory';
    else if (state.lastCacheOrigin === 'server_disk') source = 'cache_disk';
    else if (state.analysis) source = 'solved';

    const computedAt = (prov && prov.computed_at) || (state.analysis && state.analysis.__edsReceivedAt) || null;
    let stale = null;
    if (state.analysis && state.boardDirty) stale = '画布已修改，结果已过期';
    else if (state.analysis && prov && prov.geometry_hash && state.geometryHash && prov.geometry_hash !== state.geometryHash) {
      stale = '板几何已变化，结果已过期';
    }
    const boardDisplay = state.filename || edsBaseName(v.boardPath) || '';
    return {
      project: {
        repoRoot: v.repoRoot || '',
        name: v.projectName || state.projectName || edsBaseName(v.repoRoot),
        connected: Boolean(v.repoRoot),
        managed: Boolean(v.workspaceManaged),
        initialized: Boolean(v.initialized),
      },
      board: {
        filename: state.filename || '',
        boardPath: v.boardPath || '',
        displayName: boardDisplay,
        loaded: Boolean(state.boardToken),
      },
      revision: {
        branch: v.branch || null,
        sha: head && head.commit_id ? String(head.commit_id) : null,
        dirty,
        kind: prov && prov.revision ? prov.revision.kind : 'working',
      },
      baseline: {
        ref: v.diffBaseRef || null,
        headRef: v.diffHeadRef || null,
      },
      conditions,
      lock: {
        status: lockInfo.status,
        owner: lockInfo.lock ? (lockInfo.lock.owner || '') : '',
        id: lockInfo.lock ? (lockInfo.lock.lock_id || lockInfo.lock.id || '') : '',
        reason: lockInfo.lock ? (lockInfo.lock.reason || '') : '',
        remainingSec: lockInfo.remainingSec || 0,
      },
      freshness: {
        hasResult: Boolean(state.analysis),
        source,
        computedAt,
        stale,
        net,
        scope: (prov && prov.scope) || (net ? 'net' : 'board'),
      },
      provenance: prov,
      selection: AppStore.selection,
      engine: { connected: Boolean(state.connected) },
      vcs: v,
    };
  }

  const AppStore = {
    selection: null,
    get() {
      return deriveAppContext();
    },
    select(sel) {
      this.selection = sel || null;
      Bus.emit('select', this.selection);
    },
    clearSelection(ws) {
      if (!this.selection) return;
      if (ws && this.selection.ws !== ws) return;
      this.select(null);
    },
    getRuleSpec(code) {
      const canonical = (state.ruleAliases && state.ruleAliases[code]) || code;
      return state.ruleCatalog && state.ruleCatalog[canonical];
    },
    setMetricCatalog(payload) {
      if (!payload || typeof payload !== 'object') return;
      if (Array.isArray(payload.rules)) {
        const cleanText = typeof stripStandardCitations === 'function' ? stripStandardCitations : (x) => String(x || '');
        state.ruleCatalog = Object.fromEntries(payload.rules.map((rule) => {
          if (rule && typeof rule === 'object' && rule.why) {
            return [rule.code, Object.assign({}, rule, { why: cleanText(rule.why) })];
          }
          return [rule.code, rule];
        }));
        state.ruleAliases = payload.rule_aliases || {};
      }
      if (payload.metrics && typeof payload.metrics === 'object') {
        metricCatalogMap = Object.assign({}, DEFAULT_METRIC_CATALOG, payload.metrics);
      }
      if (payload.aliases && typeof payload.aliases === 'object') {
        metricCatalogAliases = Object.assign({}, DEFAULT_METRIC_ALIASES, metricCatalogAliases, payload.aliases);
      }
      Bus.emit('catalog', metricCatalogMap);
      this.refresh();
    },
    getMetricSpec(key) {
      const k = String(key || '').trim();
      if (!k) return null;
      const resolved = metricCatalogAliases[k] || k;
      return metricCatalogMap[resolved] || metricCatalogMap[k] || null;
    },
    getMetricCatalog() {
      return metricCatalogMap;
    },
    getMetricAliases() {
      return metricCatalogAliases;
    },
    qualityDirection(key, delta) {
      const n = edsNum(delta);
      if (n == null || n === 0) return 'neutral';
      const spec = this.getMetricSpec(key);
      if (!spec || spec.polarity === 'neutral') return 'neutral';
      if (spec.polarity === 'lower_better') return n < 0 ? 'improved' : 'degraded';
      if (spec.polarity === 'higher_better') return n > 0 ? 'improved' : 'degraded';
      return 'neutral';
    },
    _applyStatePatch(patch, opts) {
      if (!patch || typeof patch !== 'object') return state;
      Object.assign(state, patch);
      if (!opts || !opts.silent) this.refresh();
      return state;
    },
    _applyVcsPatch(patch, opts) {
      if (!patch || typeof patch !== 'object') return state.vcs;
      if (!state.vcs || typeof state.vcs !== 'object') {
        Object.assign(state, { vcs: {} });
      }
      Object.assign(state.vcs, patch);
      if (!opts || !opts.silent) this.refresh();
      return state.vcs;
    },
    /** @param {Partial<typeof state>} patch @param {{ silent?: boolean }} [opts] */
    patchBoard(patch, opts) {
      return this._applyStatePatch(patch, opts);
    },
    /** @param {Partial<typeof state>} patch @param {{ silent?: boolean }} [opts] */
    patchAnalysis(patch, opts) {
      return this._applyStatePatch(patch, opts);
    },
    /** @param {Partial<typeof state>} patch @param {{ silent?: boolean }} [opts] */
    patchCanvas(patch, opts) {
      return this._applyStatePatch(patch, opts);
    },
    /** @param {Partial<typeof state>} patch @param {{ silent?: boolean }} [opts] */
    patchEngine(patch, opts) {
      return this._applyStatePatch(patch, opts);
    },
    /** @param {Partial<typeof state>} patch @param {{ silent?: boolean }} [opts] */
    patchIntent(patch, opts) {
      return this._applyStatePatch(patch, opts);
    },
    /** @param {Partial<typeof state>} patch @param {{ silent?: boolean }} [opts] */
    patchReadiness(patch, opts) {
      return this._applyStatePatch(patch, opts);
    },
    /** @param {Partial<typeof state>} patch @param {{ silent?: boolean }} [opts] */
    patchUi(patch, opts) {
      return this._applyStatePatch(patch, opts);
    },
    /** @param {Partial<typeof state.vcs>} patch @param {{ silent?: boolean }} [opts] */
    patchVcs(patch, opts) {
      return this._applyVcsPatch(patch, opts);
    },
    /** @param {Partial<typeof state.vcs>} patch @param {{ silent?: boolean }} [opts] */
    patchSignoff(patch, opts) {
      return this._applyVcsPatch(patch, opts);
    },
    createFallbackStore(st) {
      return createFallbackStore(st);
    },
    createDepsResolver(buildExtras) {
      return createModuleDepsResolver(buildExtras);
    },
    _refreshQueued: false,
    refresh() {
      if (this._refreshQueued) return;
      this._refreshQueued = true;
      const run = () => {
        this._refreshQueued = false;
        let ctx;
        try {
          ctx = deriveAppContext();
        } catch (_e) {
          return;
        }
        Bus.emit('context', ctx);
      };
      if (typeof requestAnimationFrame === 'function') requestAnimationFrame(run);
      else setTimeout(run, 0);
    },
  };

  function createFallbackStore(st) {
    const target = st && typeof st === 'object' ? st : { vcs: {} };
    const applyRoot = (patch) => {
      if (patch && typeof patch === 'object') Object.assign(target, patch);
      return target;
    };
    const applyVcs = (patch) => {
      if (patch && typeof patch === 'object') {
        if (!target.vcs || typeof target.vcs !== 'object') target.vcs = {};
        Object.assign(target.vcs, patch);
      }
      return target.vcs;
    };
    return {
      selection: null,
      get() {
        return {};
      },
      select(sel) {
        this.selection = sel || null;
      },
      clearSelection(ws) {
        if (!this.selection) return;
        if (ws && this.selection.ws !== ws) return;
        this.selection = null;
      },
      patchBoard: applyRoot,
      patchAnalysis: applyRoot,
      patchCanvas: applyRoot,
      patchEngine: applyRoot,
      patchIntent: applyRoot,
      patchReadiness: applyRoot,
      patchUi: applyRoot,
      patchVcs: applyVcs,
      patchSignoff: applyVcs,
      refresh() {},
    };
  }

  function createModuleDepsResolver(buildExtras) {
    let activeDeps = null;

    function buildDefaultDeps(overrides) {
      const o = overrides && typeof overrides === 'object' ? overrides : null;
      const hasStateOverride = Boolean(o && o.state !== undefined);
      const st = hasStateOverride ? o.state : (typeof state !== 'undefined' ? state : { vcs: {} });
      const store = (o && o.AppStore)
        || (!hasStateOverride ? AppStore : createFallbackStore(st));
      const extras = typeof buildExtras === 'function' ? buildExtras(o, st, store) : null;
      const base = Object.assign({ state: st, AppStore: store }, extras || {});
      return o ? Object.assign(base, o) : base;
    }

    function resolveDeps(overrides) {
      if (overrides && typeof overrides === 'object') {
        activeDeps = buildDefaultDeps(overrides);
        return activeDeps;
      }
      if (activeDeps) return activeDeps;
      return buildDefaultDeps();
    }

    function resetDeps() {
      activeDeps = null;
    }

    return { resolveDeps, resetDeps };
  }
