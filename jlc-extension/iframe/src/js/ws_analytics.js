  // ===== Analytics Workspace (ws_analytics.js — owned by @versions) =====
  // Full EDS TrendCharts (axes, unit, manifest gate thresholds, X revision/tag labels,
  // HEAD marker, conditions_hash line breaks), catalog polarity colouring (neutral = grey),
  // separate Tmax vs ΔT metrics, and any-two-revision regression comparison table.
  const WsAnalytics = (() => {
    const SKIP_KEYS = new Set([
      'exit_code', 'duration_ms', 'elapsed_ms', 'timestamp', 'timestamp_utc',
      'commit_id', 'branch', 'target', 'status', 'scope', 'conditions_hash',
      'source_sha256', 'physics_verdict', 'rails_scanned', 'duplicate_refdes_count',
      'single_pin_nets_count', 'parse_warnings_count', 'parse_warnings',
    ]);

    function getBuiltInCatalog() {
      return (
        typeof BUILT_IN_METRIC_CATALOG !== 'undefined' &&
        BUILT_IN_METRIC_CATALOG &&
        typeof BUILT_IN_METRIC_CATALOG === 'object'
      ) ? BUILT_IN_METRIC_CATALOG : null;
    }

    function getCatalogSpec(metricKey) {
      if (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.getMetricSpec === 'function') {
        const spec = AppStore.getMetricSpec(metricKey);
        if (spec) return spec;
      }
      const builtIn = getBuiltInCatalog();
      if (!builtIn || !builtIn.metrics || typeof builtIn.metrics !== 'object') return null;
      const aliases = builtIn.aliases && typeof builtIn.aliases === 'object' ? builtIn.aliases : null;
      const resolved = (aliases && aliases[metricKey]) || metricKey;
      return builtIn.metrics[resolved] || builtIn.metrics[metricKey] || null;
    }

    const METRIC_PRIORITY = [
      'worst_ir_drop_mv',
      'max_drop_mv',
      'worst_temp_rise_c',
      'peak_temp_rise_c',
      'worst_peak_temp_c',
      'peak_temp_c',
      'constraint_violations',
      'return_path_delta',
      'return_path_crossings',
      'impedance_violations',
      'critical_ecn',
      'high_ecn',
      'floating_nets_count',
      'components',
      'nets',
      'copper_layers',
      'total_changes',
    ];

    const CATEGORY_MAP = {
      worst_ir_drop_mv: 'physics',
      max_drop_mv: 'physics',
      min_voltage_v: 'physics',
      peak_j_a_per_mm2: 'physics',
      worst_temp_rise_c: 'physics',
      peak_temp_rise_c: 'physics',
      worst_peak_temp_c: 'physics',
      peak_temp_c: 'physics',
      total_overloaded_vias: 'physics',
      overloaded_vias_count: 'physics',
      constraint_violations: 'signoff',
      return_path_delta: 'signoff',
      return_path_crossings: 'signoff',
      impedance_violations: 'signoff',
      critical_ecn: 'signoff',
      high_ecn: 'signoff',
      floating_nets_count: 'signoff',
      electrical_errors: 'signoff',
      native_drc_errors: 'signoff',
      format_audit_errors: 'signoff',
      format_audit_warnings: 'signoff',
      padcheck_errors: 'signoff',
      padcheck_warnings: 'signoff',
      dfm_errors: 'signoff',
      dfm_warnings: 'signoff',
      assertions_errors: 'signoff',
      collision_3d_errors: 'signoff',
      collision_3d_warnings: 'signoff',
      diff_geometry_blocking: 'signoff',
      diff_geometry_errors: 'signoff',
      diff_geometry_warnings: 'signoff',
      components: 'counts',
      nets: 'counts',
      copper_layers: 'counts',
      total_changes: 'counts',
      traces: 'counts',
      vias: 'counts',
      pads: 'counts',
    };

    const GATE_FOR_METRIC = {
      worst_ir_drop_mv: 'max_ir_drop_mv',
      max_drop_mv: 'max_ir_drop_mv',
      worst_temp_rise_c: 'max_temp_rise_c',
      peak_temp_rise_c: 'max_temp_rise_c',
      return_path_delta: 'max_return_split_increase',
      impedance_violations: 'max_impedance_violations',
      critical_ecn: 'max_critical_ecn',
      high_ecn: 'max_high_ecn',
    };

    const RULE_TO_METRIC_GATE = {
      GATE_MAX_IR_DROP_MV: 'worst_ir_drop_mv',
      GATE_MAX_TEMP_RISE_C: 'worst_temp_rise_c',
      GATE_RETURN_SPLIT_INCREASE: 'return_path_delta',
      GATE_MAX_IMPEDANCE_VIOLATIONS: 'impedance_violations',
      GATE_MAX_CRITICAL_ECN: 'critical_ecn',
      GATE_MAX_HIGH_ECN: 'high_ecn',
    };

    // Manifest zero-tolerance gates defined in GatesConfig defaults
    const DEFAULT_ZERO_GATES = new Set(['constraint_violations', 'return_path_delta', 'critical_ecn']);

    // Core featured metrics shown first so TrendCharts + regression table fit 1080x720
    const CORE_METRICS = new Set([
      'worst_ir_drop_mv',
      'worst_temp_rise_c',
      'worst_peak_temp_c',
      'peak_temp_c',
      'constraint_violations',
      'components',
    ]);

    // Derived from the build-time injected Python metric catalog.
    const CONDITION_SENSITIVE_METRICS = new Set(
      (() => {
        const builtIn = getBuiltInCatalog();
        if (!builtIn || !builtIn.metrics || typeof builtIn.metrics !== 'object') return [];
        return Object.entries(builtIn.metrics)
          .filter(([, spec]) => Boolean(spec && spec.condition_sensitive === true))
          .map(([key]) => key);
      })()
    );

    // Metrics that already represent a per-commit first-order delta against base
    const STEP_DELTA_METRICS = new Set(['return_path_delta']);

    // Temperature rise metrics whose kind === 'delta' specifically means ΔT
    const TEMP_DELTA_METRICS = new Set(['worst_temp_rise_c', 'peak_temp_rise_c', 'max_delta_t_c']);

    function isConditionSensitive(metricKey) {
      const spec = getCatalogSpec(metricKey);
      if (spec && typeof spec.condition_sensitive === 'boolean') {
        return spec.condition_sensitive;
      }
      return CONDITION_SENSITIVE_METRICS.has(canonicalKey(metricKey));
    }

    function isStepDeltaMetric(metricKey) {
      const spec = getCatalogSpec(metricKey);
      if (spec && typeof spec.step_delta === 'boolean') {
        return spec.step_delta;
      }
      return STEP_DELTA_METRICS.has(metricKey);
    }

    function getMetricSemanticsLabel(metricKey, meta) {
      if (TEMP_DELTA_METRICS.has(metricKey)) return '相对温升差值 (ΔT)';
      if (isStepDeltaMetric(metricKey)) return '相对基线变化量';
      if (meta && meta.kind === 'delta') return '相对差值';
      return '绝对物理量 / 计数';
    }

    let activeCategory = 'core'; // 'core' | 'all' | 'physics' | 'signoff' | 'counts'
    let mergeByRevision = true;

    function sampleCount(samples) {
      const revisions = new Set(samples.map(p => p.commitId || p.sha)).size;
      if (mergeByRevision) return revisions + ' 个版本';
      return samples.length + ' 次签核' + (revisions < samples.length ? '（' + revisions + ' 个版本）' : '');
    }
    let revAKey = '';
    let revBKey = '';
    let activePointRowKey = '';
    let pinnedPoint = null;
    let lastPanelEl = null;
    let popoverHideTimer = null;
    let outsideClickHandler = null;
    let escapeKeyHandler = null;
    let busBound = false;

    function isSyntheticCommitId(cid) {
      const s = String(cid || '').trim();
      return !s || /^run-\d+$/i.test(s);
    }

    function canOpenCommitInVersions(commitId) {
      if (isSyntheticCommitId(commitId)) return false;
      const commits = state.vcs && Array.isArray(state.vcs.commits) ? state.vcs.commits : [];
      if (commits.length > 0) {
        return commits.some((c) => c && String(c.commit_id) === String(commitId));
      }
      return true;
    }

    function canDiffWithPrevious(pts, idx) {
      if (!Array.isArray(pts) || idx <= 0) {
        return { ok: false, baseRef: '', headRef: '', reason: '当前为最早样本，无上一版本可对比' };
      }
      const cur = pts[idx];
      const prev = pts[idx - 1];
      if (!cur || !prev || !cur.sha || !prev.sha) {
        return { ok: false, baseRef: '', headRef: '', reason: '缺少提交信息，无法对比' };
      }
      if (isSyntheticCommitId(cur.sha) || isSyntheticCommitId(prev.sha)) {
        return { ok: false, baseRef: '', headRef: '', reason: '当前记录无关联提交，仅支持指标对比' };
      }
      if (String(cur.sha) === String(prev.sha)) {
        return { ok: false, baseRef: '', headRef: '', reason: '与上一条记录属于同一提交，仅支持指标对比' };
      }
      return { ok: true, baseRef: String(prev.sha), headRef: String(cur.sha), reason: '' };
    }

    function openCommitInVersions(commitId, label) {
      if (!canOpenCommitInVersions(commitId)) return false;
      const cid = String(commitId);
      AppStore.select({
        ws: 'versions',
        kind: 'commit',
        id: cid,
        label: label || shortSha(cid),
      });
      Router.navigate('versions');
      return true;
    }

    function formatShortTs(ts) {
      if (!ts) return '';
      if (typeof vcsFormatShortTime === 'function') {
        const s = String(vcsFormatShortTime(ts) || '').trim();
        if (s) return s;
      }
      const m = String(ts).match(/(\d{2}-\d{2})[T ](\d{2}:\d{2})/);
      return m ? (m[1] + ' ' + m[2]) : String(ts).slice(0, 16);
    }

    function findTrendSvgForMetric(metricKey) {
      const root = lastPanelEl || (typeof document !== 'undefined' ? document.getElementById('wsPanelAnalytics') : null);
      if (!root) return null;
      if (metricKey) {
        const wraps = root.querySelectorAll('.wsa-chart-wrap[data-metric-key]');
        for (let i = 0; i < wraps.length; i += 1) {
          if (wraps[i].getAttribute('data-metric-key') === metricKey) {
            const svg = wraps[i].querySelector('svg.eds-trend-svg');
            if (svg) return svg;
          }
        }
      }
      return root.querySelector('svg.eds-trend-svg');
    }

    function exportTrendChart(metricKey, format, explicitSvgEl) {
      const sel = AppStore.selection;
      const resolvedKey = metricKey || (sel && sel.ws === 'analytics' && sel.kind === 'metric' ? sel.id : '');
      const svgEl = explicitSvgEl || findTrendSvgForMetric(resolvedKey);
      const meta = resolvedKey ? getMetricDisplayMeta(resolvedKey) : null;
      const chartLabel = (meta && meta.label ? meta.label : '趋势') + '趋势图';
      if (!svgEl) {
        showBanner('当前没有可导出的' + chartLabel + '。', 'warn');
        return null;
      }
      if (typeof PhysicsExport === 'undefined' || !PhysicsExport) {
        showBanner('当前环境不支持图表导出。', 'warn');
        return null;
      }
      const safeKey = typeof PhysicsExport.sanitizeFilenameSegment === 'function'
        ? PhysicsExport.sanitizeFilenameSegment(resolvedKey || 'chart', 'chart')
        : String(resolvedKey || 'chart').replace(/[^a-zA-Z0-9._-]+/g, '_');
      if (format === 'png') {
        return PhysicsExport.exportSvgAsPng(svgEl, 'eprjphys_trend_' + safeKey + '.png', null, chartLabel);
      }
      return PhysicsExport.exportSvgAsSvg(svgEl, 'eprjphys_trend_' + safeKey + '.svg', null, chartLabel);
    }

    function canonicalKey(rawKey) {
      const k = String(rawKey || '').trim();
      if (!k) return rawKey;
      if (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.getMetricAliases === 'function') {
        const aliases = AppStore.getMetricAliases();
        if (aliases && aliases[k]) return aliases[k];
      }
      const builtIn = getBuiltInCatalog();
      if (builtIn && builtIn.aliases && builtIn.aliases[k]) {
        return builtIn.aliases[k];
      }
      return rawKey;
    }

    function shortSha(id) {
      return id ? String(id).slice(0, 7) : '';
    }

    function getTagsByCommit() {
      const map = Object.create(null);
      const tags = Array.isArray(state.vcs.tags) ? state.vcs.tags : [];
      for (let i = 0; i < tags.length; i += 1) {
        const t = tags[i];
        if (!t || !t.commit_id) continue;
        const cid = String(t.commit_id);
        if (!map[cid]) map[cid] = [];
        map[cid].push(t.name);
      }
      return map;
    }

    function getCommitMsgById() {
      const map = Object.create(null);
      const commits = Array.isArray(state.vcs.commits) ? state.vcs.commits : [];
      for (let i = 0; i < commits.length; i += 1) {
        const c = commits[i];
        if (c && c.commit_id) map[String(c.commit_id)] = String(c.message || '');
      }
      return map;
    }

    function collectKnownGates() {
      const gates = Object.create(null);
      const mergeObj = (obj) => {
        if (!obj || typeof obj !== 'object') return;
        for (const [k, v] of Object.entries(obj)) {
          const n = edsNum(v);
          if (n != null) gates[k] = n;
        }
      };
      /** @type {Partial<typeof state.vcs> & {gates?: Record<string, unknown>}} */
      const v = state.vcs || {};
      if (v.gates) mergeObj(v.gates);
      if (v.diffData && v.diffData.gates) mergeObj(v.diffData.gates);
      if (v.ciReport) {
        if (v.ciReport.gates) mergeObj(v.ciReport.gates);
        if (v.ciReport.manifest && v.ciReport.manifest.gates) mergeObj(v.ciReport.manifest.gates);
        const findings = Array.isArray(v.ciReport.findings) ? v.ciReport.findings : [];
        for (let i = 0; i < findings.length; i += 1) {
          const f = findings[i];
          if (!f || !f.rule_id || edsNum(f.limit) == null) continue;
          const mKey = RULE_TO_METRIC_GATE[String(f.rule_id)];
          if (mKey && GATE_FOR_METRIC[mKey] && gates[GATE_FOR_METRIC[mKey]] == null) {
            gates[GATE_FOR_METRIC[mKey]] = Number(f.limit);
          }
        }
      }
      const ledger = Array.isArray(v.ledger) ? v.ledger : [];
      for (let i = 0; i < ledger.length; i += 1) {
        if (ledger[i] && ledger[i].gates) mergeObj(ledger[i].gates);
      }
      // Latest manifest gates always win so live edits hot-refresh trend threshold lines
      if (v.manifestSummary && v.manifestSummary.gates) mergeObj(v.manifestSummary.gates);
      if (v.manifestGates) mergeObj(v.manifestGates);
      return gates;
    }

    function lookupThreshold(metricKey, knownGates) {
      const gateName = GATE_FOR_METRIC[metricKey];
      if (gateName && knownGates[gateName] != null) {
        return { value: knownGates[gateName], label: '检查阈值' };
      }
      if (DEFAULT_ZERO_GATES.has(metricKey)) {
        return { value: 0, label: '检查阈值' };
      }
      return null;
    }

    function getPolarityInfo(metricKey) {
      const spec = getCatalogSpec(metricKey);
      const pol = (spec && spec.polarity) || 'neutral';
      if (pol === 'lower_better') return { polarity: pol, label: '越低越好', isNeutral: false };
      if (pol === 'higher_better') return { polarity: pol, label: '越高越好', isNeutral: false };
      return { polarity: 'neutral', label: '中性计数', isNeutral: true };
    }

    function getMetricDisplayMeta(metricKey) {
      const spec = getCatalogSpec(metricKey);
      const condSensitive = isConditionSensitive(metricKey);
      // Keep Tmax (°C, absolute) and ΔT (K, delta) strictly separated
      if (metricKey === 'worst_temp_rise_c' || metricKey === 'peak_temp_rise_c') {
        return {
          key: metricKey,
          label: '最大温升 ΔT',
          unit: 'K',
          digits: spec && spec.digits != null ? Math.min(spec.digits, 2) : 1,
          kind: 'delta',
          polarity: 'lower_better',
          condition_sensitive: condSensitive,
        };
      }
      if (metricKey === 'worst_peak_temp_c' || metricKey === 'peak_temp_c') {
        return {
          key: metricKey,
          label: '最高温度 Tmax',
          unit: '°C',
          digits: spec && spec.digits != null ? Math.min(spec.digits, 2) : 1,
          kind: 'absolute',
          polarity: 'lower_better',
          condition_sensitive: condSensitive,
        };
      }
      const metricLabelsDict = typeof CHECK_METRIC_LABELS !== 'undefined' && CHECK_METRIC_LABELS ? CHECK_METRIC_LABELS : {};
      const rawMetricLabel = (spec && spec.label_zh) || metricLabelsDict[metricKey] || metricKey;
      return {
        key: metricKey,
        label: typeof checkDisplayText === 'function' ? checkDisplayText(rawMetricLabel) : String(rawMetricLabel),
        unit: spec && spec.unit != null ? spec.unit : '',
        digits: spec && spec.digits != null ? Math.min(spec.digits, 2) : 0,
        kind: (spec && spec.kind) || (isStepDeltaMetric(metricKey) ? 'delta' : 'absolute'),
        polarity: (spec && spec.polarity) || 'neutral',
        condition_sensitive: condSensitive,
      };
    }

    function normalizeLedgerRevisions() {
      const raw = Array.isArray(state.vcs.ledger) ? state.vcs.ledger : [];
      if (raw.length === 0) return [];
      const tagsByCommit = getTagsByCommit();
      const msgByCommit = getCommitMsgById();
      const headSha = state.vcs.headCommit && state.vcs.headCommit.commit_id
        ? String(state.vcs.headCommit.commit_id)
        : '';

      const entries = [];
      const idxByCommit = Object.create(null);
      for (let i = 0; i < raw.length; i += 1) {
        const row = raw[i];
        if (!row || typeof row !== 'object') continue;
        const cid = String(row.commit_id || row.rev || ('run-' + (i + 1)));
        const tags = tagsByCommit[cid] || [];
        const tag = tags.length > 0 ? tags[0] : null;
        const rawCond = typeof row.conditions_hash === 'string' ? row.conditions_hash : '';
        const metrics = Object.create(null);
        const src = row.metrics && typeof row.metrics === 'object' ? row.metrics : row;
        for (const [k, v] of Object.entries(src)) {
          if (SKIP_KEYS.has(k)) continue;
          const n = edsNum(v);
          if (n == null) continue;
          const ck = canonicalKey(k);
          metrics[ck] = n;
        }
        const entry = {
          rowKey: cid + '::' + rawCond + '::' + i,
          commitId: cid,
          shortId: shortSha(cid),
          tag,
          label: tag || shortSha(cid),
          branch: row.branch || '',
          target: row.target || '',
          status: String(row.status || '').toLowerCase(),
          scope: row.scope || 'board',
          conditionsHash: rawCond.trim() || null,
          rawConditionsHash: rawCond,
          timestampUtc: row.timestamp_utc || '',
          message: msgByCommit[cid] || '',
          isHead: Boolean(headSha && cid === headSha),
          metrics,
        };
        if (mergeByRevision) {
          if (idxByCommit[entry.commitId] != null) {
            entries[idxByCommit[entry.commitId]] = entry;
            continue;
          }
          idxByCommit[entry.commitId] = entries.length;
        }
        entries.push(entry);
      }
      return entries;
    }

    function extractMetricCatalogFromEntries(entries) {
      const seriesByKey = Object.create(null);
      for (let i = 0; i < entries.length; i += 1) {
        const e = entries[i];
        for (const [k, val] of Object.entries(e.metrics)) {
          if (!seriesByKey[k]) seriesByKey[k] = [];
          seriesByKey[k].push({
            value: val,
            label: e.label,
            tag: e.tag,
            sha: e.commitId,
            rowKey: e.rowKey,
            branch: e.branch,
            message: e.message,
            status: e.status,
            conditionsHash: e.conditionsHash,
            rawConditionsHash: e.rawConditionsHash,
            scope: e.scope,
            timestampUtc: e.timestampUtc,
            isHead: e.isHead,
          });
        }
      }

      const keys = Object.keys(seriesByKey).sort((a, b) => {
        const ia = METRIC_PRIORITY.indexOf(a);
        const ib = METRIC_PRIORITY.indexOf(b);
        return (ia === -1 ? 999 : ia) - (ib === -1 ? 999 : ib) || a.localeCompare(b);
      });

      return { keys, seriesByKey };
    }

    function matchesCategory(key) {
      if (activeCategory === 'all') return true;
      if (activeCategory === 'core') return CORE_METRICS.has(key);
      const cat = CATEGORY_MAP[key];
      if (cat) return cat === activeCategory;
      const pol = getPolarityInfo(key);
      if (activeCategory === 'counts') return pol.isNeutral;
      return activeCategory === 'signoff';
    }

    function formatValueWithUnit(val, meta) {
      const n = edsNum(val);
      if (n == null) return '—';
      const prefix = meta.kind === 'delta' && n > 0 ? '+' : '';
      return prefix + EDS.reading(n, meta.digits) + (meta.unit ? (' ' + meta.unit) : '');
    }

    function ensureCompareSelection(entries) {
      if (entries.length === 0) {
        revAKey = '';
        revBKey = '';
        return;
      }
      const validKeys = new Set(entries.map((e) => e.rowKey));
      if (!revBKey || !validKeys.has(revBKey)) {
        const headEntry = entries.find((e) => e.isHead);
        revBKey = headEntry ? headEntry.rowKey : entries[entries.length - 1].rowKey;
      }
      if (!revAKey || !validKeys.has(revAKey) || (entries.length > 1 && revAKey === revBKey)) {
        // Default Rev A to earliest tagged baseline or earliest entry != B
        const tagged = entries.find((e) => e.tag && e.rowKey !== revBKey);
        const firstOther = entries.find((e) => e.rowKey !== revBKey);
        revAKey = (tagged || firstOther || entries[0]).rowKey;
      }
    }

    function ensureMetricSelection(keys, seriesByKey) {
      const sel = AppStore.selection;
      if (sel && sel.ws === 'analytics' && sel.kind === 'metric' && seriesByKey[sel.id]) {
        return;
      }
      if (keys.length > 0) {
        const firstKey = keys[0];
        const meta = getMetricDisplayMeta(firstKey);
        AppStore.select({
          ws: 'analytics',
          kind: 'metric',
          automatic: true,
          id: firstKey,
          label: meta.label,
        });
      }
    }

    function exportLedgerCsv(entries, keys) {
      if (!entries.length || !keys.length) {
        showBanner('当前没有可导出的历史趋势数据。', 'warn');
        return;
      }
      const header = ['revision', 'tag', 'branch', 'target', 'status', 'scope', 'conditions_hash', 'timestamp_utc'].concat(keys);
      const lines = [header.map(EscapeUtils.escapeCsv).join(',')];
      for (let i = 0; i < entries.length; i += 1) {
        const e = entries[i];
        const row = [
          e.commitId, e.tag || '', e.branch, e.target, e.status, e.scope, e.rawConditionsHash || '', e.timestampUtc,
        ].concat(keys.map((k) => (e.metrics[k] != null ? e.metrics[k] : '')));
        lines.push(row.map(EscapeUtils.escapeCsv).join(','));
      }
      downloadTextBlob(lines.join('\n') + '\n', 'eprjphys_qor_trends.csv', 'text/csv;charset=utf-8');
      showBanner('已导出 QoR 历史趋势 CSV（共 ' + sampleCount(entries) + '）。', 'ok');
    }

    function comparisonIssue(a, b, conditionSensitive) {
      if (a.scope !== b.scope) return '范围不一致';
      if (!conditionSensitive) return '';
      if (!a.conditionsHash || !b.conditionsHash) return '工况未记录';
      return a.conditionsHash === b.conditionsHash ? '' : '工况变更';
    }

    function renderComparisonSection(entries, keys, sel) {
      ensureCompareSelection(entries);
      const entryA = entries.find((e) => e.rowKey === revAKey) || entries[0];
      const entryB = entries.find((e) => e.rowKey === revBKey) || entries[entries.length - 1];
      if (!entryA || !entryB) return '';

      const sameScope = entryA.scope === entryB.scope;
      const issue = comparisonIssue(entryA, entryB, true);
      const hasCondSensitiveMismatch = issue && keys.some((k) =>
        isConditionSensitive(k) && entryA.metrics[k] != null && entryB.metrics[k] != null
      );

      const baseOptLabel = (e) => {
        const prefix = e.tag ? (e.tag + ' (' + e.shortId + ')') : e.shortId;
        const headTag = e.isHead ? ' [HEAD]' : '';
        return prefix + headTag;
      };
      const labelCounts = Object.create(null);
      entries.forEach((e) => {
        const bl = baseOptLabel(e);
        labelCounts[bl] = (labelCounts[bl] || 0) + 1;
      });
      const seenIdx = Object.create(null);
      const optLabelByKey = Object.create(null);
      entries.forEach((e) => {
        const bl = baseOptLabel(e);
        if (labelCounts[bl] > 1) {
          seenIdx[bl] = (seenIdx[bl] || 0) + 1;
          const tsPart = formatShortTs(e.timestampUtc);
          optLabelByKey[e.rowKey] = bl + (tsPart ? (' · #' + seenIdx[bl] + ' ' + tsPart) : (' · #' + seenIdx[bl]));
        } else {
          optLabelByKey[e.rowKey] = bl;
        }
      });

      const optsA = entries.map((e) =>
        '<option value="' + escapeHtml(e.rowKey) + '"' + (e.rowKey === entryA.rowKey ? ' selected' : '') + '>' + escapeHtml(optLabelByKey[e.rowKey]) + '</option>'
      ).join('');
      const optsB = entries.map((e) =>
        '<option value="' + escapeHtml(e.rowKey) + '"' + (e.rowKey === entryB.rowKey ? ' selected' : '') + '>' + escapeHtml(optLabelByKey[e.rowKey]) + '</option>'
      ).join('');

      const rowsHtml = keys.map((k) => {
        const meta = getMetricDisplayMeta(k);
        const pol = getPolarityInfo(k);
        const va = entryA.metrics[k];
        const vb = entryB.metrics[k];
        if (va == null && vb == null) return '';
        const isSel = sel && sel.ws === 'analytics' && sel.kind === 'metric' && sel.id === k;

        let deltaCell = '<span class="eds-quality dir-neutral">—</span>';
        const metricIssue = comparisonIssue(entryA, entryB, meta.condition_sensitive);
        const stepDelta = isStepDeltaMetric(k);
        if (va != null && vb != null) {
          const diff = stepDelta ? Number(vb) : Number(vb) - Number(va);
          if (!metricIssue) {
            deltaCell = EDS.QualityDelta(k, diff, meta.unit, meta.digits);
          } else {
            let value = '—';
            if (metricIssue !== '工况未记录') {
              const arrow = diff > 0 ? '▲' : (diff < 0 ? '▼' : '·');
              const sign = diff > 0 ? '+' : '';
              value = stepDelta ? formatValueWithUnit(vb, meta) :
                arrow + ' ' + sign + EDS.reading(diff, meta.digits) + (meta.unit === '°C' ? ' K' : meta.unit ? ' ' + meta.unit : '');
            }
            deltaCell = '<span class="eds-quality dir-neutral" title="' + metricIssue + '，不可直接比较">' +
              escapeHtml(value) + '</span> <span class="eds-ma-chip chip-incomparable">不可比</span>';
          }
        }

        return '<tr data-metric-key="' + escapeHtml(k) + '"' + (isSel ? ' class="selected"' : '') + '>' +
          '<td><span class="wsa-metric-name">' + escapeHtml(meta.label) + '</span></td>' +
          '<td><span class="wsa-polarity-tag' + (pol.isNeutral ? ' is-neutral' : '') + '">' + escapeHtml(pol.label) + '</span></td>' +
          '<td class="col-num mono">' + escapeHtml(formatValueWithUnit(va, meta)) + '</td>' +
          '<td class="col-num mono">' + escapeHtml(formatValueWithUnit(vb, meta)) + '</td>' +
          '<td class="col-num">' + deltaCell + '</td>' +
        '</tr>';
      }).filter(Boolean).join('');

      return '<section class="wsa-section" aria-label="两次签核回归对比">' +
        '<div class="wsa-sec-head">' +
          '<h3 class="wsa-sec-title">回归对比表</h3>' +
          '<span class="wsa-sec-meta">质量箭头按指标极性着色，中性计数保持灰色</span>' +
        '</div>' +
        '<div class="wsa-cmp-card">' +
          '<div class="wsa-cmp-toolbar">' +
            '<div class="wsa-cmp-pickers">' +
              EDS.RoleBadge('A', 'A') +
              '<select id="wsaRevA" aria-label="选择基线记录 A">' + optsA + '</select>' +
              '<span class="wsa-cmp-arrow" aria-hidden="true">→</span>' +
              EDS.RoleBadge('B', 'B') +
              '<select id="wsaRevB" aria-label="选择目标记录 B">' + optsB + '</select>' +
              '<button type="button" class="btn btn-xs" id="btnWsaSwap" title="交换基线与目标">⇄</button>' +
            '</div>' +
            '<button type="button" class="btn btn-xs" id="btnWsaOpenReview"' + (entryA.commitId === entryB.commitId
              ? ' disabled title="同一提交的签核记录仅支持指标对比"' : ' title="在审查工作空间打开这两个版本的 2D Diff"') + '>前往审查 2D 对比</button>' +
          '</div>' +
          (!sameScope
            ? '<div class="wsa-cmp-warn" role="status">⚠ 所选记录计算范围不一致，数值不可直接比较</div>'
            : (hasCondSensitiveMismatch
                ? '<div class="wsa-cmp-warn" role="status">⚠ 所选记录' +
                  (issue === '工况未记录' ? '缺少工况指纹' : '工况不一致') + '，工况敏感指标不可直接比较</div>'
                : '')) +
          '<div class="wsa-table-wrap">' +
            '<table class="wsa-table">' +
              '<thead><tr>' +
                '<th>指标</th>' +
                '<th>极性</th>' +
                '<th class="col-num">基线 A (' + escapeHtml(entryA.label === entryB.label ? optLabelByKey[entryA.rowKey] : entryA.label) + ')</th>' +
                '<th class="col-num">目标 B (' + escapeHtml(entryA.label === entryB.label ? optLabelByKey[entryB.rowKey] : entryB.label) + ')</th>' +
                '<th class="col-num">变化 (质量方向)</th>' +
              '</tr></thead>' +
              '<tbody>' + (rowsHtml || '<tr><td colspan="5" style="text-align:center;color:var(--text-muted);">所选记录间暂无可比指标</td></tr>') + '</tbody>' +
            '</table>' +
          '</div>' +
        '</div>' +
      '</section>';
    }

    function renderMetricInspector(metricKey) {
      const entries = normalizeLedgerRevisions();
      const { seriesByKey } = extractMetricCatalogFromEntries(entries);
      const pts = seriesByKey[metricKey] || [];
      const meta = getMetricDisplayMeta(metricKey);
      const pol = getPolarityInfo(metricKey);
      const knownGates = collectKnownGates();
      const th = lookupThreshold(metricKey, knownGates);

      if (pts.length === 0) {
        return EDS.EmptyState({
          title: '该指标暂无历史数据',
          description: '请选择其他趋势图或运行预检累积历史记录。',
        });
      }

      const latest = pts[pts.length - 1];
      const prev = pts.length >= 2 ? pts[pts.length - 2] : null;
      const condSensitive = meta.condition_sensitive;
      const stepDelta = isStepDeltaMetric(metricKey);
      const issue = prev ? comparisonIssue(prev, latest, condSensitive) : '';

      const atomHtml = EDS.MetricAtom({
        metricKey,
        label: meta.label,
        value: latest.value,
        unit: meta.unit,
        digits: meta.digits,
        kind: meta.kind,
        baseline: !stepDelta && prev && !issue ? prev.value : null,
        incomparable: Boolean(issue),
        provenance: {
          scope: latest.scope || 'board',
          revision: { kind: 'commit', sha: latest.sha, tag: latest.tag },
          source: 'ledger',
          computed_at: latest.timestampUtc,
        },
      });

      const metaKv =
        '<dl class="eds-ins-kv">' +
          '<dt>质量极性</dt><dd><span class="wsa-polarity-tag' + (pol.isNeutral ? ' is-neutral' : '') + '">' + escapeHtml(pol.label) + '</span></dd>' +
          '<dt>数值语义</dt><dd>' + escapeHtml(getMetricSemanticsLabel(metricKey, meta)) + '</dd>' +
          '<dt>检查阈值</dt><dd class="mono">' + (th ? escapeHtml(th.label + ' ' + EDS.reading(th.value, meta.digits) + (meta.unit ? (' ' + meta.unit) : '')) : '未配置') + '</dd>' +
          '<dt>历史样本</dt><dd class="num">' + sampleCount(pts) + '</dd>' +
        '</dl>';

      const historyParts = [];
      for (let i = pts.length - 1; i >= 0; i -= 1) {
        const p = pts[i];
        const prevP = i > 0 ? pts[i - 1] : null;
        const breakReason = prevP ? comparisonIssue(prevP, p, condSensitive) : '';
        let deltaHtml = '<span class="eds-quality dir-neutral">基线</span>';
        if (breakReason) {
          deltaHtml = '<span class="eds-ma-chip chip-incomparable">' + breakReason + '</span>';
        } else if (stepDelta || prevP) {
          const delta = stepDelta ? Number(p.value) : Number(p.value) - Number(prevP.value);
          deltaHtml = EDS.QualityDelta(metricKey, delta, meta.unit, meta.digits);
        }

        const isSelectedRow = Boolean(activePointRowKey && p.rowKey && p.rowKey === activePointRowKey);
        const canVer = canOpenCommitInVersions(p.sha);
        const rowCls = 'wsa-ins-rev-row' + (p.isHead ? ' is-head' : '') + (isSelectedRow ? ' is-selected' : '');
        historyParts.push(
          '<div class="' + rowCls + '" data-row-key="' + escapeHtml(p.rowKey || '') + '" data-commit="' + escapeHtml(p.sha || '') + '" data-metric-key="' + escapeHtml(metricKey) + '" data-point-index="' + i + '" tabindex="0">' +
            '<div class="wsa-ins-rev-top">' +
              '<span class="wsa-ins-rev-id mono">' +
                (isSelectedRow ? '<span class="wsa-ins-rev-dot" aria-hidden="true"></span>' : '') +
                escapeHtml(p.label) + (p.isHead ? ' <strong>HEAD</strong>' : '') +
              '</span>' +
              '<span class="wsa-ins-rev-actions">' +
                '<button type="button" class="wsa-ins-rev-btn" data-ins-action="versions"' + (canVer ? ' title="在版本中查看此提交"' : ' disabled title="当前记录无关联 Git 提交"') + '>版本</button>' +
                '<button type="button" class="wsa-ins-rev-btn" data-ins-action="set-a" title="设为基线 A">A</button>' +
                '<button type="button" class="wsa-ins-rev-btn" data-ins-action="set-b" title="设为目标 B">B</button>' +
              '</span>' +
            '</div>' +
            '<div class="wsa-ins-rev-bot">' +
              '<span class="mono">' + escapeHtml(formatValueWithUnit(p.value, meta)) + '</span>' +
              deltaHtml +
            '</div>' +
          '</div>'
        );
        if (breakReason) {
          historyParts.push('<div class="wsa-ins-break">' + breakReason + ' · 趋势折线已断开</div>');
        }
      }

      const techEntries = [
        { label: '指标名称', value: meta.label },
        { label: '最新提交号', value: latest.sha || '' },
        { label: '计算范围', value: ({ board: '整板', rail: '电源网络', project: '工程' })[latest.scope || 'board'] || latest.scope },
        { label: '最新工况指纹', value: latest.rawConditionsHash || '未记录（历史行）' },
      ];

      return EDS.InspectorSection('最新指标概览', atomHtml + metaKv) +
        EDS.InspectorSection('签核历史明细', '<div class="wsa-ins-rev-list">' + historyParts.join('') + '</div>') +
        EDS.InspectorSection('', EDS.TechDetails('技术详情', techEntries));
    }

    function initBusOnce() {
      if (busBound) return;
      busBound = true;
      Bus.on('vcs:updated', () => {
        if (Router.current() === 'analytics') Router.refreshActive();
      });
      Bus.on('catalog', () => {
        if (Router.current() === 'analytics') Router.refreshActive();
      });
      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
        EpConfigBus.registerHandler('analytics', ['manifest'], () => {
          if (Router.current() === 'analytics') Router.refreshActive();
        });
      }
    }

    return {
      title: '质量趋势',
      getSubtitle(ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return '离线演示模式（只读）';
        if (!ctx.project.connected) return '未连接工程';
        const entries = normalizeLedgerRevisions();
        if (entries.length === 0) return '暂无历史记录';
        return '指标趋势与回归对比';
      },
      getPrimaryAction() {
        // Read-only analytics workspace: no primary button (docs/design/ui-spec.md section 8)
        return null;
      },
      renderSecondaryActions(slotEl, ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return;
        if (!ctx.project.connected) return;
        /** @type {Partial<typeof state.vcs>} */
        const v = state.vcs || {};
        const entries = normalizeLedgerRevisions();
        const { keys } = extractMetricCatalogFromEntries(entries);

        const btnRef = document.createElement('button');
        btnRef.type = 'button';
        btnRef.className = 'btn btn-xs';
        btnRef.textContent = v.statusBusy ? '刷新中…' : '刷新';
        btnRef.disabled = Boolean(v.statusBusy);
        btnRef.addEventListener('click', () => vcsRefreshAll({ silent: false }));
        slotEl.appendChild(btnRef);

        const btnCsv = document.createElement('button');
        btnCsv.type = 'button';
        btnCsv.className = 'btn btn-xs';
        btnCsv.textContent = '导出 CSV';
        btnCsv.disabled = entries.length === 0;
        btnCsv.title = '导出当前历史趋势数据为 CSV 文件';
        btnCsv.addEventListener('click', () => exportLedgerCsv(entries, keys));
        slotEl.appendChild(btnCsv);

        const btnSvg = document.createElement('button');
        btnSvg.type = 'button';
        btnSvg.className = 'btn btn-xs';
        btnSvg.textContent = '导出 SVG';
        btnSvg.disabled = entries.length < 2;
        btnSvg.title = '导出当前选中指标的趋势图为 SVG 矢量图';
        btnSvg.addEventListener('click', () => {
          const curSel = AppStore.selection;
          const mKey = curSel && curSel.ws === 'analytics' && curSel.kind === 'metric' ? curSel.id : (keys[0] || '');
          exportTrendChart(mKey, 'svg');
        });
        slotEl.appendChild(btnSvg);

        const btnPng = document.createElement('button');
        btnPng.type = 'button';
        btnPng.className = 'btn btn-xs';
        btnPng.textContent = '导出 PNG';
        btnPng.disabled = entries.length < 2;
        btnPng.title = '导出当前选中指标的趋势图为 PNG 图片';
        btnPng.addEventListener('click', () => {
          const curSel = AppStore.selection;
          const mKey = curSel && curSel.ws === 'analytics' && curSel.kind === 'metric' ? curSel.id : (keys[0] || '');
          exportTrendChart(mKey, 'png');
        });
        slotEl.appendChild(btnPng);
      },
      mount() {
        initBusOnce();
        if (state.vcs && state.vcs.repoRoot && !state.vcs.initialized && !state.vcs.statusBusy) {
          vcsRefreshAll({ silent: true });
        }
      },
      render(panel, ctx) {
        initBusOnce();
        lastPanelEl = panel;
        if (popoverHideTimer) {
          clearTimeout(popoverHideTimer);
          popoverHideTimer = null;
        }
        if (outsideClickHandler) {
          document.removeEventListener('click', outsideClickHandler);
          outsideClickHandler = null;
        }
        if (escapeKeyHandler) {
          document.removeEventListener('keydown', escapeKeyHandler);
          escapeKeyHandler = null;
        }
        /** @type {Partial<typeof state.vcs>} */
        const v = state.vcs || {};

        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) {
          panel.innerHTML = EDS.OfflineDemoGuard({
            workspace: '质量趋势',
            description: '当前处于离线演示预览模式（只读），质量趋势需要连接本地引擎并关联工程历史记录后才可查看。可返回物理分析继续体验示例板，或连接本地引擎启用完整功能。',
          });
          EDS.bindOfflineDemoGuard(panel);
          return;
        }

        if (!ctx.project.connected) {
          panel.innerHTML = EDS.EmptyState({
            title: '尚未连接硬件工程',
            description: '同步当前 PCB、打开本地工程或体验内置示例板后，将自动关联工程并绘制跨版本签核指标趋势。',
            actionHtml: EDS.BoardLoadActions({ autoAnalyze: false }),
          });
          EDS.bindBoardLoadActions(panel, { autoAnalyze: false });
          return;
        }

        const entries = normalizeLedgerRevisions();
        if (entries.length === 0) {
          if (panel.querySelector('#btnWsaGoSignoff')) return;
          panel.innerHTML = EDS.EmptyState({
            title: '暂无历史趋势数据',
            description: '运行预检后，历史指标将自动记录并在此绘制跨版本趋势。',
            actionHtml: '<button type="button" class="btn btn-primary" id="btnWsaGoSignoff">前往运行预检</button>' +
              '<button type="button" class="btn" id="btnWsaRefreshEmpty">刷新</button>',
          });
          const b1 = panel.querySelector('#btnWsaGoSignoff');
          if (b1) {
            b1.addEventListener('click', () => {
              if (typeof hideBanner === 'function') hideBanner();
              Router.navigate('signoff');
            });
          }
          const b2 = panel.querySelector('#btnWsaRefreshEmpty');
          if (b2) b2.addEventListener('click', () => vcsRefreshAll({ silent: false }));
          return;
        }

        const { keys, seriesByKey } = extractMetricCatalogFromEntries(entries);
        const visibleKeys = keys.filter(matchesCategory);
        ensureMetricSelection(visibleKeys.length > 0 ? visibleKeys : keys, seriesByKey);
        const sel = AppStore.selection;
        const knownGates = collectKnownGates();
        const headSha = v.headCommit && v.headCommit.commit_id ? String(v.headCommit.commit_id) : null;

        const coreCount = keys.filter((k) => CORE_METRICS.has(k)).length;
        const filterDefs = [
          { id: 'core', label: '核心指标 (' + coreCount + ')' },
          { id: 'all', label: '全部 (' + keys.length + ')' },
          { id: 'physics', label: '电热物理' },
          { id: 'signoff', label: '签核违例' },
          { id: 'counts', label: '中性计数' },
        ];

        const fixHeadLabelOverlap = (svgHtml, chartW) => {
          return String(svgHtml || '').replace(
            /<text class="eds-trend-head-lbl" x="([^"]+)" y="([^"]+)" text-anchor="middle">HEAD<\/text>/g,
            (_m, xStr, yStr) => {
              const xVal = parseFloat(xStr);
              if (!Number.isFinite(xVal)) return _m;
              if (xVal <= 68) {
                return '<text class="eds-trend-head-lbl" x="' + Math.max(xVal + 4, 56).toFixed(1) + '" y="' + yStr + '" text-anchor="start">HEAD</text>';
              }
              if (xVal >= chartW - 32) {
                return '<text class="eds-trend-head-lbl" x="' + Math.min(xVal - 2, chartW - 14).toFixed(1) + '" y="' + yStr + '" text-anchor="end">HEAD</text>';
              }
              return _m;
            }
          );
        };

        const chartKeys = visibleKeys.length > 0 ? visibleKeys : keys;
        const chartsHtml = chartKeys.length === 0
          ? EDS.EmptyState({ title: '当前分类下无指标', description: '请切换为「全部」查看所有趋势曲线。' })
          : '<div class="wsa-chart-grid">' + chartKeys.map((k) => {
              const meta = getMetricDisplayMeta(k);
              const pol = getPolarityInfo(k);
              const pts = seriesByKey[k] || [];
              const th = lookupThreshold(k, knownGates);
              const isSel = sel && sel.ws === 'analytics' && sel.kind === 'metric' && sel.id === k;
              const chartHtml = fixHeadLabelOverlap(EDS.TrendChart({
                metricKey: k,
                title: meta.label,
                unit: meta.unit,
                digits: meta.digits,
                series: pts,
                threshold: th ? th.value : null,
                thresholdLabel: th ? th.label : '检查阈值',
                headSha,
                selectedRowKey: isSel ? activePointRowKey : '',
                comparePoints: (a, b) => comparisonIssue(a, b, meta.condition_sensitive),
                isStepDelta: isStepDeltaMetric(k),
                width: 380,
                height: 122,
              }), 380);
              const single = pts.length === 1
                ? ' data-single-value="' + escapeHtml(formatValueWithUnit(pts[0].value, meta)) + '"'
                : '';
              const canExportChart = pts.length >= 2;
              return '<div class="wsa-chart-wrap' + (isSel ? ' selected' : '') + '" data-metric-key="' + escapeHtml(k) + '"' + single + ' tabindex="0" role="button">' +
                chartHtml +
                '<div class="wsa-chart-foot">' +
                  '<span class="wsa-polarity-tag' + (pol.isNeutral ? ' is-neutral' : '') + '">' + escapeHtml(pol.label) + '</span>' +
                  '<span class="wsa-chart-foot-right">' +
                    '<span>' + sampleCount(pts) + (th ? (' · ' + th.label + ' ' + EDS.reading(th.value, meta.digits) + (meta.unit ? (' ' + meta.unit) : '')) : '') + '</span>' +
                    '<button type="button" class="wsa-chart-export-btn" data-export-format="svg" data-metric-key="' + escapeHtml(k) + '"' + (canExportChart ? ' title="导出 SVG 矢量图"' : ' disabled title="样本不足，无法导出"') + '>SVG</button>' +
                    '<button type="button" class="wsa-chart-export-btn" data-export-format="png" data-metric-key="' + escapeHtml(k) + '"' + (canExportChart ? ' title="导出 PNG 图片"' : ' disabled title="样本不足，无法导出"') + '>PNG</button>' +
                  '</span>' +
                '</div>' +
              '</div>';
            }).join('') + '</div>';

        const rawCount = Array.isArray(v.ledger) ? v.ledger.length : 0;
        const countLabel = mergeByRevision
          ? entries.length + ' 个版本 · 每版取最近一次'
          : entries.length + ' 次签核 · ' + new Set(entries.map(entry => entry.commitId)).size + ' 个版本';

        panel.innerHTML =
          '<div class="wsa-root">' +
            '<div class="wsa-bar">' +
              '<div class="wsa-filter-group" role="tablist" aria-label="指标分类筛选">' +
                filterDefs.map((f) =>
                  '<button type="button" class="wsa-filter-btn' + (activeCategory === f.id ? ' active' : '') + '" data-cat="' + f.id + '" role="tab" aria-selected="' + (activeCategory === f.id ? 'true' : 'false') + '">' +
                  escapeHtml(f.label) + '</button>'
                ).join('') +
              '</div>' +
              '<div class="wsa-bar-right">' +
                '<label class="check-wrap" title="按提交版本去重，每个版本只保留最新一条运行记录"><input type="checkbox" id="chkWsaMergeRev"' + (mergeByRevision ? ' checked' : '') + ' /><span>按版本合并</span></label>' +
                '<span class="num">' + countLabel + (entries.length < rawCount ? ' · 原始 ' + rawCount + ' 条' : '') + '</span>' +
              '</div>' +
            '</div>' +
            '<div class="wsa-scroll">' +
              '<section class="wsa-section" aria-label="QoR 指标趋势图">' +
                '<div class="wsa-sec-head">' +
                  '<h3 class="wsa-sec-title">QoR 指标趋势</h3>' +
                  '<span class="wsa-sec-meta">点击任意曲线在右侧检查器查看签核历史明细</span>' +
                '</div>' +
                chartsHtml +
              '</section>' +
              renderComparisonSection(entries, keys, sel) +
            '</div>' +
            '<div class="wsa-point-popover" id="wsaPointPopover" role="dialog" aria-label="趋势点详情与操作" hidden></div>' +
          '</div>';

        // Bind filter buttons
        panel.querySelectorAll('.wsa-filter-btn[data-cat]').forEach((btn) => {
          btn.addEventListener('click', () => {
            activeCategory = btn.getAttribute('data-cat') || 'all';
            Router.refreshActive();
          });
        });

        const chkMerge = panel.querySelector('#chkWsaMergeRev');
        if (chkMerge) {
          chkMerge.addEventListener('change', () => {
            mergeByRevision = chkMerge.checked;
            Router.refreshActive();
          });
        }

        // Bind chart card & table row selection
        const selectMetric = (k) => {
          const meta = getMetricDisplayMeta(k);
          pinnedPoint = null;
          AppStore.select({ ws: 'analytics', kind: 'metric', id: k, label: meta.label });
          Router.refreshActive();
        };

        panel.querySelectorAll('.wsa-chart-wrap[data-metric-key]').forEach((el) => {
          const k = el.getAttribute('data-metric-key');
          el.addEventListener('click', () => selectMetric(k));
          el.addEventListener('keydown', (ev) => {
            if (ev.target && ev.target !== el) return;
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              selectMetric(k);
            }
          });
        });

        // Bind per-card SVG / PNG export buttons
        panel.querySelectorAll('.wsa-chart-export-btn[data-export-format]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const fmt = btn.getAttribute('data-export-format') || 'svg';
            const mKey = btn.getAttribute('data-metric-key') || '';
            const cardWrap = btn.closest('.wsa-chart-wrap');
            const svgEl = cardWrap ? cardWrap.querySelector('svg.eds-trend-svg') : null;
            exportTrendChart(mKey, fmt, svgEl);
          });
        });

        // Shared floating trend point popover
        const rootEl = panel.querySelector('.wsa-root');
        const popoverEl = panel.querySelector('#wsaPointPopover');
        const clearHideTimer = () => {
          if (popoverHideTimer) {
            clearTimeout(popoverHideTimer);
            popoverHideTimer = null;
          }
        };
        const resetHoverCrosshair = (svgEl) => {
          if (!svgEl) return;
          const line = svgEl.querySelector('.eds-trend-crosshair');
          if (!line) return;
          const activeDot = svgEl.querySelector('.eds-trend-dot.is-active');
          if (activeDot) {
            const ax = activeDot.getAttribute('cx') || '0';
            line.setAttribute('x1', ax);
            line.setAttribute('x2', ax);
            line.removeAttribute('visibility');
          } else {
            line.setAttribute('visibility', 'hidden');
          }
        };
        const hidePopover = (force) => {
          clearHideTimer();
          if (!force && pinnedPoint) return;
          if (force) pinnedPoint = null;
          if (popoverEl) {
            popoverEl.hidden = true;
            popoverEl.innerHTML = '';
          }
          panel.querySelectorAll('svg.eds-trend-svg').forEach(resetHoverCrosshair);
        };
        const scheduleHidePopover = () => {
          clearHideTimer();
          if (pinnedPoint) return;
          popoverHideTimer = setTimeout(() => hidePopover(false), 180);
        };

        const showPointPopover = (dotEl, metricKey, pointIdx) => {
          if (!popoverEl || !rootEl || !dotEl) return;
          const pts = seriesByKey[metricKey] || [];
          const pt = pts[pointIdx];
          if (!pt) return;
          clearHideTimer();

          const meta = getMetricDisplayMeta(metricKey);
          const prevPt = pointIdx > 0 ? pts[pointIdx - 1] : null;
          const condSensitive = meta.condition_sensitive;
          const stepDelta = isStepDeltaMetric(metricKey);
          const breakReason = prevPt ? comparisonIssue(prevPt, pt, condSensitive) : '';
          let deltaHtml = '<span class="eds-quality dir-neutral">基线</span>';
          if (breakReason) {
            deltaHtml = '<span class="eds-ma-chip chip-incomparable">' + escapeHtml(breakReason) + '</span>';
          } else if (stepDelta || prevPt) {
            const delta = stepDelta ? Number(pt.value) : Number(pt.value) - Number(prevPt.value);
            deltaHtml = EDS.QualityDelta(metricKey, delta, meta.unit, meta.digits);
          }

          const tsText = formatShortTs(pt.timestampUtc);
          const condText = pt.rawConditionsHash
            ? ('工况指纹 ' + String(pt.rawConditionsHash).slice(0, 8))
            : '工况未记录';
          const shaShort = shortSha(pt.sha) || pt.label;
          const canVer = canOpenCommitInVersions(pt.sha);
          const diffCheck = canDiffWithPrevious(pts, pointIdx);

          const badges = [];
          if (pt.tag) badges.push('<span class="wsa-pop-badge is-tag mono">' + escapeHtml(pt.tag) + '</span>');
          if (pt.branch) badges.push('<span class="wsa-pop-badge is-branch mono">' + escapeHtml(pt.branch) + '</span>');

          popoverEl.innerHTML =
            '<div class="wsa-pop-head">' +
              '<div class="wsa-pop-id">' +
                '<span class="wsa-pop-sha mono">' + escapeHtml(shaShort) + '</span>' +
                badges.join('') +
              '</div>' +
              (tsText ? '<span class="wsa-pop-ts mono">' + escapeHtml(tsText) + '</span>' : '') +
            '</div>' +
            '<div class="wsa-pop-body">' +
              '<div class="wsa-pop-val-row">' +
                '<span class="wsa-pop-val mono">' + escapeHtml(formatValueWithUnit(pt.value, meta)) + '</span>' +
                deltaHtml +
              '</div>' +
              (pt.message ? '<div class="wsa-pop-msg">' + escapeHtml(pt.message) + '</div>' : '') +
              '<div class="wsa-pop-cond mono">' + escapeHtml(condText) + '</div>' +
            '</div>' +
            '<div class="wsa-pop-actions">' +
              '<button type="button" class="wsa-pop-btn" data-pop-action="versions"' + (canVer ? '' : ' disabled title="当前记录无关联 Git 提交"') + '>在版本中查看</button>' +
              '<button type="button" class="wsa-pop-btn" data-pop-action="set-a">设为基线 A</button>' +
              '<button type="button" class="wsa-pop-btn" data-pop-action="set-b">设为目标 B</button>' +
              '<button type="button" class="wsa-pop-btn is-primary" data-pop-action="diff-prev"' + (diffCheck.ok ? '' : (' disabled title="' + escapeHtml(diffCheck.reason) + '"')) + '>与上一版 2D 对比</button>' +
            '</div>';

          popoverEl.hidden = false;

          // Update hover crosshair on the target SVG
          const svgEl = dotEl.closest('svg.eds-trend-svg');
          if (svgEl) {
            const ch = svgEl.querySelector('.eds-trend-crosshair');
            const cx = dotEl.getAttribute('cx');
            if (ch && cx != null) {
              ch.setAttribute('x1', cx);
              ch.setAttribute('x2', cx);
              ch.removeAttribute('visibility');
            }
          }

          // Position popover next to dot within .wsa-root bounds
          const rootRect = rootEl.getBoundingClientRect();
          const dotRect = dotEl.getBoundingClientRect();
          const popW = popoverEl.offsetWidth || 236;
          const popH = popoverEl.offsetHeight || 136;
          const rootW = rootRect.width || 800;
          const rootH = rootRect.height || 520;
          let left = (dotRect.right - rootRect.left) + 10;
          if (left + popW > rootW - 8) {
            left = (dotRect.left - rootRect.left) - popW - 10;
          }
          left = Math.max(8, Math.min(Math.max(8, rootW - popW - 8), left));
          let top = (dotRect.top - rootRect.top) - 24;
          if (top + popH > rootH - 8) {
            top = rootH - popH - 8;
          }
          top = Math.max(8, top);
          popoverEl.style.left = Math.round(left) + 'px';
          popoverEl.style.top = Math.round(top) + 'px';

          // Bind popover action buttons
          popoverEl.querySelectorAll('.wsa-pop-btn[data-pop-action]').forEach((actBtn) => {
            actBtn.addEventListener('click', (ev) => {
              ev.stopPropagation();
              const act = actBtn.getAttribute('data-pop-action');
              if (act === 'versions') {
                hidePopover(true);
                openCommitInVersions(pt.sha, pt.label);
              } else if (act === 'set-a') {
                revAKey = pt.rowKey || '';
                hidePopover(true);
                Router.refreshActive();
              } else if (act === 'set-b') {
                revBKey = pt.rowKey || '';
                hidePopover(true);
                Router.refreshActive();
              } else if (act === 'diff-prev' && diffCheck.ok) {
                hidePopover(true);
                Router.navigate('review', { baseRef: diffCheck.baseRef, headRef: diffCheck.headRef });
              }
            });
          });
        };

        if (popoverEl) {
          popoverEl.addEventListener('mouseenter', clearHideTimer);
          popoverEl.addEventListener('mouseleave', scheduleHidePopover);
          popoverEl.addEventListener('click', (ev) => ev.stopPropagation());
        }

        const activateDot = (dotEl, metricKey, pointIdx) => {
          const rk = dotEl.getAttribute('data-row-key') || '';
          const meta = getMetricDisplayMeta(metricKey);
          activePointRowKey = rk;
          pinnedPoint = { metricKey, rowKey: rk };
          AppStore.select({ ws: 'analytics', kind: 'metric', id: metricKey, label: meta.label });
          Router.refreshActive();
          // Re-anchor popover immediately if refreshActive did not synchronously re-render
          const latestDot = panel.querySelector(
            '.wsa-chart-wrap[data-metric-key="' + metricKey + '"] .eds-trend-dot[data-point-index="' + pointIdx + '"]'
          ) || dotEl;
          showPointPopover(latestDot, metricKey, pointIdx);
        };

        panel.querySelectorAll('.wsa-chart-wrap[data-metric-key]').forEach((cardEl) => {
          const metricKey = cardEl.getAttribute('data-metric-key') || '';
          cardEl.querySelectorAll('.eds-trend-dot[data-row-key]').forEach((dotEl) => {
            const pointIdx = Number(dotEl.getAttribute('data-point-index'));
            dotEl.addEventListener('mouseenter', () => {
              if (!pinnedPoint) showPointPopover(dotEl, metricKey, pointIdx);
            });
            dotEl.addEventListener('mouseleave', scheduleHidePopover);
            dotEl.addEventListener('focus', () => {
              if (!pinnedPoint) showPointPopover(dotEl, metricKey, pointIdx);
            });
            dotEl.addEventListener('blur', () => {
              if (!pinnedPoint) scheduleHidePopover();
            });
            dotEl.addEventListener('click', (ev) => {
              ev.stopPropagation();
              activateDot(dotEl, metricKey, pointIdx);
            });
            dotEl.addEventListener('keydown', (ev) => {
              if (ev.key === 'Enter' || ev.key === ' ') {
                ev.preventDefault();
                ev.stopPropagation();
                activateDot(dotEl, metricKey, pointIdx);
              }
            });
          });
        });

        outsideClickHandler = (ev) => {
          if (!pinnedPoint) return;
          const target = ev.target;
          if (popoverEl && target instanceof Node && popoverEl.contains(target)) return;
          if (target instanceof Element && target.closest('.eds-trend-dot[data-row-key]')) return;
          hidePopover(true);
        };
        document.addEventListener('click', outsideClickHandler);

        escapeKeyHandler = (ev) => {
          if (ev.key === 'Escape' && popoverEl && !popoverEl.hidden) {
            hidePopover(true);
          }
        };
        document.addEventListener('keydown', escapeKeyHandler);

        // Restore pinned popover after re-render
        if (pinnedPoint && pinnedPoint.metricKey && pinnedPoint.rowKey) {
          const wraps = panel.querySelectorAll('.wsa-chart-wrap[data-metric-key]');
          for (let i = 0; i < wraps.length; i += 1) {
            if (wraps[i].getAttribute('data-metric-key') !== pinnedPoint.metricKey) continue;
            const dots = wraps[i].querySelectorAll('.eds-trend-dot[data-row-key]');
            for (let j = 0; j < dots.length; j += 1) {
              if (dots[j].getAttribute('data-row-key') === pinnedPoint.rowKey) {
                showPointPopover(dots[j], pinnedPoint.metricKey, Number(dots[j].getAttribute('data-point-index')));
                break;
              }
            }
          }
        }

        panel.querySelectorAll('.wsa-table tbody tr[data-metric-key]').forEach((tr) => {
          tr.addEventListener('click', () => selectMetric(tr.getAttribute('data-metric-key')));
        });

        // Bind regression comparison selectors
        const selA = panel.querySelector('#wsaRevA');
        const selB = panel.querySelector('#wsaRevB');
        if (selA) {
          selA.addEventListener('change', () => {
            revAKey = selA.value;
            Router.refreshActive();
          });
        }
        if (selB) {
          selB.addEventListener('change', () => {
            revBKey = selB.value;
            Router.refreshActive();
          });
        }
        const btnSwap = panel.querySelector('#btnWsaSwap');
        if (btnSwap) {
          btnSwap.addEventListener('click', () => {
            const tmp = revAKey;
            revAKey = revBKey;
            revBKey = tmp;
            Router.refreshActive();
          });
        }
        const btnOpenRev = panel.querySelector('#btnWsaOpenReview');
        if (btnOpenRev) {
          btnOpenRev.addEventListener('click', () => {
            const eA = entries.find((e) => e.rowKey === revAKey);
            const eB = entries.find((e) => e.rowKey === revBKey);
            if (!eA || !eB || eA.commitId === eB.commitId) return;
            // Review owns the pair, invalidates the previous result and runs the diff.
            Router.navigate('review', { baseRef: eA.commitId, headRef: eB.commitId });
          });
        }
      },
      renderInspector(sel) {
        if (!sel || sel.ws !== 'analytics' || sel.kind !== 'metric') return '';
        return renderMetricInspector(sel.id);
      },
      bindInspector(bodyEl, sel) {
        if (!bodyEl || !sel || sel.ws !== 'analytics' || sel.kind !== 'metric') return;
        const metricKey = sel.id;
        bodyEl.querySelectorAll('.wsa-ins-rev-row[data-row-key]').forEach((rowEl) => {
          const rowKey = rowEl.getAttribute('data-row-key') || '';
          const commitId = rowEl.getAttribute('data-commit') || '';
          const idEl = rowEl.querySelector('.wsa-ins-rev-id');
          const label = idEl ? String(idEl.textContent || '').replace(/\bHEAD\b/, '').trim() : shortSha(commitId);

          rowEl.addEventListener('click', () => {
            activePointRowKey = rowKey;
            pinnedPoint = { metricKey, rowKey };
            Router.refreshActive();
          });
          rowEl.addEventListener('keydown', (ev) => {
            if (ev.target && ev.target !== rowEl) return;
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              activePointRowKey = rowKey;
              pinnedPoint = { metricKey, rowKey };
              Router.refreshActive();
            }
          });

          rowEl.querySelectorAll('.wsa-ins-rev-btn[data-ins-action]').forEach((btn) => {
            btn.addEventListener('click', (ev) => {
              ev.stopPropagation();
              const action = btn.getAttribute('data-ins-action');
              if (action === 'versions') {
                openCommitInVersions(commitId, label);
              } else if (action === 'set-a') {
                revAKey = rowKey;
                Router.refreshActive();
              } else if (action === 'set-b') {
                revBKey = rowKey;
                Router.refreshActive();
              }
            });
          });
        });
      },
    };
  })();

  Router.register('analytics', WsAnalytics);
