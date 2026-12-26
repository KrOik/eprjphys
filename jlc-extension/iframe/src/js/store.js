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

  const DEFAULT_METRIC_CATALOG = {
    worst_ir_drop_mv: { key: 'worst_ir_drop_mv', label_zh: '最大压降', unit: 'mV', polarity: 'lower_better', kind: 'absolute', scope: 'board', digits: 2, condition_sensitive: true },
    max_drop_mv: { key: 'max_drop_mv', label_zh: '最大压降', unit: 'mV', polarity: 'lower_better', kind: 'absolute', scope: 'net', digits: 2, condition_sensitive: true },
    peak_j_a_per_mm2: { key: 'peak_j_a_per_mm2', label_zh: '峰值电流密度', unit: 'A/mm²', polarity: 'lower_better', kind: 'absolute', scope: 'net', digits: 1, condition_sensitive: true },
    peak_temp_c: { key: 'peak_temp_c', label_zh: '最高温度 Tmax', unit: '°C', polarity: 'lower_better', kind: 'absolute', scope: 'net', digits: 1, condition_sensitive: true },
    worst_peak_temp_c: { key: 'worst_peak_temp_c', label_zh: '最高温度 Tmax', unit: '°C', polarity: 'lower_better', kind: 'absolute', scope: 'board', digits: 1, condition_sensitive: true },
    peak_temp_rise_c: { key: 'peak_temp_rise_c', label_zh: '最大温升 ΔT', unit: 'K', polarity: 'lower_better', kind: 'delta', scope: 'net', digits: 1, condition_sensitive: true },
    worst_temp_rise_c: { key: 'worst_temp_rise_c', label_zh: '最大温升 ΔT', unit: 'K', polarity: 'lower_better', kind: 'delta', scope: 'board', digits: 1, condition_sensitive: true },
    overloaded_vias_count: { key: 'overloaded_vias_count', label_zh: '过载过孔', unit: '个', polarity: 'lower_better', kind: 'absolute', scope: 'net', digits: 0, condition_sensitive: true },
    split_crossings_count: { key: 'split_crossings_count', label_zh: '地平面跨分割', unit: '处', polarity: 'lower_better', kind: 'absolute', scope: 'net', digits: 0, condition_sensitive: true },
    return_path_crossings: { key: 'return_path_crossings', label_zh: '地平面跨分割', unit: '处', polarity: 'lower_better', kind: 'absolute', scope: 'board', digits: 0, condition_sensitive: true },
    return_path_delta: { key: 'return_path_delta', label_zh: '回流跨分割变化', unit: '', polarity: 'lower_better', kind: 'delta', scope: 'board', digits: 0, condition_sensitive: true },
    constraint_violations: { key: 'constraint_violations', label_zh: '约束违例', unit: '项', polarity: 'lower_better', kind: 'absolute', scope: 'board', digits: 0, condition_sensitive: false },
    diff_geometry_blocking: { key: 'diff_geometry_blocking', label_zh: '差分几何阻断', unit: '', polarity: 'lower_better', kind: 'absolute', scope: 'board', digits: 0, condition_sensitive: false },
    diff_geometry_errors: { key: 'diff_geometry_errors', label_zh: '差分几何错误', unit: '', polarity: 'lower_better', kind: 'absolute', scope: 'board', digits: 0, condition_sensitive: false },
    diff_geometry_warnings: { key: 'diff_geometry_warnings', label_zh: '差分几何警告', unit: '', polarity: 'lower_better', kind: 'absolute', scope: 'board', digits: 0, condition_sensitive: false },
    component_count: { key: 'component_count', label_zh: '元件数', unit: '个', polarity: 'neutral', kind: 'absolute', scope: 'board', digits: 0, condition_sensitive: false },
    components: { key: 'components', label_zh: '元件数', unit: '个', polarity: 'neutral', kind: 'absolute', scope: 'board', digits: 0, condition_sensitive: false },
    net_count: { key: 'net_count', label_zh: '网络数', unit: '个', polarity: 'neutral', kind: 'absolute', scope: 'board', digits: 0, condition_sensitive: false },
    nets: { key: 'nets', label_zh: '网络数', unit: '个', polarity: 'neutral', kind: 'absolute', scope: 'board', digits: 0, condition_sensitive: false },
    copper_layers: { key: 'copper_layers', label_zh: '铜层数', unit: '层', polarity: 'neutral', kind: 'absolute', scope: 'board', digits: 0, condition_sensitive: false },
    total_changes: { key: 'total_changes', label_zh: '总变更数', unit: '项', polarity: 'neutral', kind: 'absolute', scope: 'board', digits: 0, condition_sensitive: false },
    total_ecn_changes: { key: 'total_ecn_changes', label_zh: 'ECN 变更数', unit: '项', polarity: 'neutral', kind: 'absolute', scope: 'board', digits: 0, condition_sensitive: false },
  };

  let metricCatalogMap = Object.assign({}, DEFAULT_METRIC_CATALOG);
  let metricCatalogAliases = {
    worst_max_drop_mv: 'worst_ir_drop_mv',
    ir_drop_mv: 'max_drop_mv',
  };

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

    const condFromInputs = {
      voltage_v: edsNum($('inputVoltage') && $('inputVoltage').value),
      current_a: edsNum($('inputCurrent') && $('inputCurrent').value),
      ambient_c: 25,
      dx_mm: edsNum($('dxSelect') && $('dxSelect').value),
      coupled: Boolean($('chkCoupled') && $('chkCoupled').checked),
    };
    const conditions = prov && prov.conditions && typeof prov.conditions === 'object'
      ? Object.assign({}, condFromInputs, prov.conditions)
      : condFromInputs;
    if (summary.ambient_temp_c != null && edsNum(summary.ambient_temp_c) != null) {
      conditions.ambient_c = edsNum(summary.ambient_temp_c);
    }
    const net = summary.net || ($('railSelect') && $('railSelect').value) || '';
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
        metricCatalogAliases = Object.assign({}, metricCatalogAliases, payload.aliases);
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
    qualityDirection(key, delta) {
      const n = edsNum(delta);
      if (n == null || n === 0) return 'neutral';
      const spec = this.getMetricSpec(key);
      if (!spec || spec.polarity === 'neutral') return 'neutral';
      if (spec.polarity === 'lower_better') return n < 0 ? 'improved' : 'degraded';
      if (spec.polarity === 'higher_better') return n > 0 ? 'improved' : 'degraded';
      return 'neutral';
    },
    _refreshQueued: false,
    refresh() {
      if (this._refreshQueued) return;
      this._refreshQueued = true;
      const run = () => {
        this._refreshQueued = false;
        Bus.emit('context', deriveAppContext());
      };
      if (typeof requestAnimationFrame === 'function') requestAnimationFrame(run);
      else setTimeout(run, 0);
    },
  };
