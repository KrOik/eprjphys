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

    const CANONICAL_ALIAS = {
      worst_max_drop_mv: 'worst_ir_drop_mv',
      critical_ecns: 'critical_ecn',
      component_count: 'components',
      net_count: 'nets',
      total_ecn_changes: 'total_changes',
      drc_errors: 'native_drc_errors',
    };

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

    // Fallback set for physics/electrical/thermal/SI/PDN metrics when backend catalog
    // has not yet supplied `condition_sensitive`.
    const CONDITION_SENSITIVE_METRICS = new Set([
      'worst_ir_drop_mv',
      'worst_max_drop_mv',
      'max_ir_drop_mv',
      'max_drop_mv',
      'min_voltage_v',
      'peak_j_a_per_mm2',
      'worst_temp_rise_c',
      'peak_temp_rise_c',
      'max_delta_t_c',
      'worst_peak_temp_c',
      'peak_temp_c',
      'max_temp_c',
      'total_overloaded_vias',
      'overloaded_vias_count',
      'return_path_crossings',
      'return_path_delta',
      'split_crossings_count',
      'impedance_violations',
      'pdn_target_violations',
      'pdn_worst_z_margin_db',
      'pdn_transient_undershoot_mv',
      'switcher_victim_margin_pct',
      'tolerance_stack_worst_margin_mv',
      'worst_lane_insertion_loss_db',
      'min_lane_eye_height_mv',
      'max_lane_scd21_db',
      'max_lane_sdc21_db',
      'min_lane_sdd21_db',
      'max_lane_sdd11_db',
      'min_lane_pda_height_mv',
      'min_lane_pda_width_ui',
      'max_next_pct',
      'max_fext_pct',
      'fab_band_violations_count',
      'worst_ic_pdn_ratio',
      'peak_gnd_transfer_z_mohm',
      'peak_victim_gnd_noise_mv',
      'gnd_rl_crossover_mhz',
      'gnd_peak_resonance_mhz',
      'error_rails',
      'warn_rails',
    ]);

    // Metrics that already represent a per-commit first-order delta against base
    const STEP_DELTA_METRICS = new Set(['return_path_delta']);

    // Temperature rise metrics whose kind === 'delta' specifically means ΔT
    const TEMP_DELTA_METRICS = new Set(['worst_temp_rise_c', 'peak_temp_rise_c', 'max_delta_t_c']);

    const FALLBACK_POLARITY = {
      worst_ir_drop_mv: 'lower_better',
      max_drop_mv: 'lower_better',
      min_voltage_v: 'higher_better',
      peak_j_a_per_mm2: 'lower_better',
      worst_temp_rise_c: 'lower_better',
      peak_temp_rise_c: 'lower_better',
      worst_peak_temp_c: 'lower_better',
      peak_temp_c: 'lower_better',
      total_overloaded_vias: 'lower_better',
      overloaded_vias_count: 'lower_better',
      constraint_violations: 'lower_better',
      return_path_delta: 'lower_better',
      return_path_crossings: 'lower_better',
      impedance_violations: 'lower_better',
      critical_ecn: 'lower_better',
      high_ecn: 'lower_better',
      floating_nets_count: 'lower_better',
      native_drc_errors: 'lower_better',
      drc_warnings: 'lower_better',
      format_audit_errors: 'lower_better',
      format_audit_warnings: 'lower_better',
      padcheck_errors: 'lower_better',
      padcheck_warnings: 'lower_better',
      dfm_errors: 'lower_better',
      dfm_warnings: 'lower_better',
      dfm_score: 'higher_better',
      assertions_errors: 'lower_better',
      collision_3d_errors: 'lower_better',
      collision_3d_warnings: 'lower_better',
      diff_geometry_blocking: 'lower_better',
      diff_geometry_errors: 'lower_better',
      diff_geometry_warnings: 'lower_better',
    };

    function isConditionSensitive(metricKey) {
      const spec = AppStore.getMetricSpec(metricKey);
      if (spec && typeof spec.condition_sensitive === 'boolean') {
        return spec.condition_sensitive;
      }
      return CONDITION_SENSITIVE_METRICS.has(metricKey);
    }

    function isStepDeltaMetric(metricKey) {
      const spec = AppStore.getMetricSpec(metricKey);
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
    let revAKey = '';
    let revBKey = '';
    let busBound = false;

    function canonicalKey(rawKey) {
      return CANONICAL_ALIAS[rawKey] || rawKey;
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
      const spec = AppStore.getMetricSpec(metricKey);
      const pol = (spec && spec.polarity) || FALLBACK_POLARITY[metricKey] || 'neutral';
      if (pol === 'lower_better') return { polarity: pol, label: '越低越好', isNeutral: false };
      if (pol === 'higher_better') return { polarity: pol, label: '越高越好', isNeutral: false };
      return { polarity: 'neutral', label: '中性计数', isNeutral: true };
    }

    function getMetricDisplayMeta(metricKey) {
      const spec = AppStore.getMetricSpec(metricKey);
      const condSensitive = isConditionSensitive(metricKey);
      // Keep Tmax (°C, absolute) and ΔT (K, delta) strictly separated
      if (metricKey === 'worst_temp_rise_c' || metricKey === 'peak_temp_rise_c') {
        return {
          key: metricKey,
          label: (spec && spec.label_zh) || '最大温升 ΔT',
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
      const fallbackLabels = {
        floating_nets_count: '悬空网络',
        low_ecn: '低风险变更',
        medium_ecn: '中风险变更',
        high_ecn: '高风险变更',
        critical_ecn: '严重风险变更',
        return_path_delta: '回流跨分割变化',
        total_changes: '变更总数',
        layout_checks_count: '版图检查项数',
        layout_findings_count: '版图发现数',
        layout_skipped_count: '版图跳过项数',
        layout_unwaived_count: '未豁免发现数',
        format_audit_errors: '格式审计错误',
        format_audit_warnings: '格式审计警告',
        padcheck_errors: '焊盘检查错误',
        padcheck_warnings: '焊盘检查警告',
        dfm_errors: '制造预检错误',
        dfm_warnings: '制造预检警告',
        dfm_score: '制造预检得分',
        assertions_errors: '设计断言错误',
        assertions_checked: '已检设计断言',
        assertions_skipped: '跳过设计断言',
        collision_3d_errors: '3D 干涉错误',
        collision_3d_warnings: '3D 干涉警告',
        diff_geometry_blocking: '差分几何阻断',
        diff_geometry_errors: '差分几何错误',
        diff_geometry_warnings: '差分几何警告',
        native_drc_errors: '原生 DRC 错误',
        drc_warnings: '原生 DRC 警告',
      };
      return {
        key: metricKey,
        label: (spec && spec.label_zh) || fallbackLabels[metricKey] || metricKey.replace(/_/g, ' '),
        unit: spec && spec.unit != null ? spec.unit : '',
        digits: spec && spec.digits != null ? Math.min(spec.digits, 2) : 0,
        kind: (spec && spec.kind) || (isStepDeltaMetric(metricKey) ? 'delta' : 'absolute'),
        polarity: (spec && spec.polarity) || FALLBACK_POLARITY[metricKey] || 'neutral',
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
        const rawCond = row.conditions_hash ? String(row.conditions_hash) : null;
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
          rowKey: cid + '::' + (rawCond || '') + '::' + i,
          commitId: cid,
          shortId: shortSha(cid),
          tag,
          label: tag || shortSha(cid),
          branch: row.branch || '',
          target: row.target || '',
          status: String(row.status || '').toLowerCase(),
          scope: row.scope || 'board',
          conditionsHash: rawCond,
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
            conditions_hash: e.conditionsHash,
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
      const escCsv = (s) => {
        const str = String(s == null ? '' : s);
        return /[",\n]/.test(str) ? ('"' + str.replace(/"/g, '""') + '"') : str;
      };
      const header = ['revision', 'tag', 'branch', 'target', 'status', 'scope', 'conditions_hash', 'timestamp_utc'].concat(keys);
      const lines = [header.map(escCsv).join(',')];
      for (let i = 0; i < entries.length; i += 1) {
        const e = entries[i];
        const row = [
          e.commitId, e.tag || '', e.branch, e.target, e.status, e.scope, e.rawConditionsHash || '', e.timestampUtc,
        ].concat(keys.map((k) => (e.metrics[k] != null ? e.metrics[k] : '')));
        lines.push(row.map(escCsv).join(','));
      }
      downloadTextBlob(lines.join('\n') + '\n', 'eprjphys_qor_trends.csv', 'text/csv;charset=utf-8');
      showBanner('已导出 QoR 历史趋势 CSV（共 ' + entries.length + ' 条版本记录）。', 'ok');
    }

    function renderComparisonSection(entries, keys, sel) {
      ensureCompareSelection(entries);
      const entryA = entries.find((e) => e.rowKey === revAKey) || entries[0];
      const entryB = entries.find((e) => e.rowKey === revBKey) || entries[entries.length - 1];
      if (!entryA || !entryB) return '';

      const sameCond = !entryA.conditionsHash || !entryB.conditionsHash || entryA.conditionsHash === entryB.conditionsHash;
      const sameScope = entryA.scope === entryB.scope;
      const hasCondSensitiveMismatch = !sameCond && keys.some((k) =>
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
      const formatShortTs = (ts) => {
        if (!ts) return '';
        if (typeof vcsFormatShortTime === 'function') {
          const s = String(vcsFormatShortTime(ts) || '').trim();
          if (s) return s;
        }
        const m = String(ts).match(/(\d{2}-\d{2})[T ](\d{2}:\d{2})/);
        return m ? (m[1] + ' ' + m[2]) : String(ts).slice(0, 16);
      };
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
        const metricComparable = sameScope && (!meta.condition_sensitive || sameCond);
        const stepDelta = isStepDeltaMetric(k);
        if (va != null && vb != null) {
          if (stepDelta) {
            if (!metricComparable) {
              deltaCell = '<span class="eds-quality dir-neutral" title="工况或范围不一致，不可直接比较">' +
                escapeHtml(formatValueWithUnit(vb, meta)) +
                '</span> <span class="eds-ma-chip chip-incomparable">不可比</span>';
            } else {
              deltaCell = EDS.QualityDelta(k, Number(vb), meta.unit, meta.digits);
            }
          } else {
            const diff = Number(vb) - Number(va);
            if (!metricComparable) {
              const arrow = diff > 0 ? '▲' : (diff < 0 ? '▼' : '·');
              const sign = diff > 0 ? '+' : '';
              deltaCell = '<span class="eds-quality dir-neutral" title="工况或范围不一致，不可直接比较">' +
                arrow + ' ' + escapeHtml(sign + EDS.reading(diff, meta.digits) + (meta.unit === '°C' ? ' K' : meta.unit ? ' ' + meta.unit : '')) +
                '</span> <span class="eds-ma-chip chip-incomparable">不可比</span>';
            } else {
              deltaCell = EDS.QualityDelta(k, diff, meta.unit, meta.digits);
            }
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

      return '<section class="wsa-section" aria-label="任意两版本回归对比">' +
        '<div class="wsa-sec-head">' +
          '<h3 class="wsa-sec-title">回归对比表</h3>' +
          '<span class="wsa-sec-meta">质量箭头按指标极性着色，中性计数保持灰色</span>' +
        '</div>' +
        '<div class="wsa-cmp-card">' +
          '<div class="wsa-cmp-toolbar">' +
            '<div class="wsa-cmp-pickers">' +
              EDS.RoleBadge('A', 'A') +
              '<select id="wsaRevA" aria-label="选择基线版本 A">' + optsA + '</select>' +
              '<span class="wsa-cmp-arrow" aria-hidden="true">→</span>' +
              EDS.RoleBadge('B', 'B') +
              '<select id="wsaRevB" aria-label="选择目标版本 B">' + optsB + '</select>' +
              '<button type="button" class="btn btn-xs" id="btnWsaSwap" title="交换基线与目标">⇄</button>' +
            '</div>' +
            '<button type="button" class="btn btn-xs" id="btnWsaOpenReview" title="在审查工作空间打开这两个版本的 2D Diff">前往审查 2D 对比</button>' +
          '</div>' +
          (!sameScope
            ? '<div class="wsa-cmp-warn" role="status">⚠ 所选版本计算范围不一致，数值不可直接比较</div>'
            : (hasCondSensitiveMismatch
                ? '<div class="wsa-cmp-warn" role="status">⚠ 所选版本工况不一致，工况敏感指标不可直接比较</div>'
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
              '<tbody>' + (rowsHtml || '<tr><td colspan="5" style="text-align:center;color:var(--text-muted);">所选版本间暂无可比指标</td></tr>') + '</tbody>' +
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
          description: '请选择其他趋势图或运行签核累积历史记录。',
        });
      }

      const latest = pts[pts.length - 1];
      const prev = pts.length >= 2 ? pts[pts.length - 2] : null;
      const condSensitive = meta.condition_sensitive;
      const stepDelta = isStepDeltaMetric(metricKey);
      const sameCond = !condSensitive || !prev || !latest.conditions_hash || !prev.conditions_hash || latest.conditions_hash === prev.conditions_hash;

      const atomHtml = EDS.MetricAtom({
        metricKey,
        label: meta.label,
        value: latest.value,
        unit: meta.unit,
        digits: meta.digits,
        kind: meta.kind,
        baseline: !stepDelta && prev && sameCond ? prev.value : null,
        incomparable: condSensitive && prev ? !sameCond : false,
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
          '<dt>历史样本</dt><dd class="num">' + pts.length + ' 个版本</dd>' +
        '</dl>';

      const historyParts = [];
      for (let i = pts.length - 1; i >= 0; i -= 1) {
        const p = pts[i];
        const prevP = i > 0 ? pts[i - 1] : null;
        const condChanged = condSensitive && prevP && prevP.conditions_hash && p.conditions_hash && prevP.conditions_hash !== p.conditions_hash;
        let deltaHtml;
        if (stepDelta) {
          deltaHtml = condChanged
            ? '<span class="eds-ma-chip chip-incomparable">工况变更</span>'
            : EDS.QualityDelta(metricKey, Number(p.value), meta.unit, meta.digits);
        } else {
          deltaHtml = prevP
            ? (condChanged
                ? '<span class="eds-ma-chip chip-incomparable">工况变更</span>'
                : EDS.QualityDelta(metricKey, Number(p.value) - Number(prevP.value), meta.unit, meta.digits))
            : '<span class="eds-quality dir-neutral">基线</span>';
        }

        historyParts.push(
          '<div class="wsa-ins-rev-row' + (p.isHead ? ' is-head' : '') + '">' +
            '<span class="mono">' + escapeHtml(p.label) + (p.isHead ? ' <strong>HEAD</strong>' : '') + '</span>' +
            '<span class="mono">' + escapeHtml(formatValueWithUnit(p.value, meta)) + '</span>' +
            deltaHtml +
          '</div>'
        );
        if (condChanged) {
          historyParts.push('<div class="wsa-ins-break">工况变更 · 趋势折线已断开</div>');
        }
      }

      const techEntries = [
        { label: '规范指标键', value: metricKey },
        { label: '最新提交号', value: latest.sha || '' },
        { label: '计算范围', value: latest.scope || 'board' },
        { label: '最新工况指纹', value: latest.rawConditionsHash || '未记录（历史行）' },
      ];

      return EDS.InspectorSection('最新指标概览', atomHtml + metaKv) +
        EDS.InspectorSection('版本演进明细', '<div class="wsa-ins-rev-list">' + historyParts.join('') + '</div>') +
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
        if (!ctx.project.connected) return '未连接工程';
        const entries = normalizeLedgerRevisions();
        if (entries.length === 0) return '暂无历史记录';
        return entries.length + ' 个版本 · 指标趋势与回归对比';
      },
      getPrimaryAction() {
        // Read-only analytics workspace: no primary button (docs/design/ui-spec.md section 8)
        return null;
      },
      renderSecondaryActions(slotEl, ctx) {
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
      },
      mount() {
        initBusOnce();
        if (state.vcs && state.vcs.repoRoot && !state.vcs.initialized && !state.vcs.statusBusy) {
          vcsRefreshAll({ silent: true });
        }
      },
      render(panel, ctx) {
        initBusOnce();
        /** @type {Partial<typeof state.vcs>} */
        const v = state.vcs || {};

        if (!ctx.project.connected) {
          panel.innerHTML = EDS.EmptyState({
            title: '尚未连接硬件工程',
            description: '连接本地工程目录后，将自动加载历史签核记录并绘制跨版本指标趋势。',
            actionHtml: '<button type="button" class="btn btn-primary" id="btnWsaConnect">连接工程…</button>',
          });
          const btn = panel.querySelector('#btnWsaConnect');
          if (btn) btn.addEventListener('click', () => EDS.openConnectWizard());
          return;
        }

        const entries = normalizeLedgerRevisions();
        if (entries.length === 0) {
          if (panel.querySelector('#btnWsaGoSignoff')) return;
          panel.innerHTML = EDS.EmptyState({
            title: '暂无历史趋势数据',
            description: '运行签核后，历史指标将自动记录并在此绘制跨版本趋势。',
            actionHtml: '<button type="button" class="btn btn-primary" id="btnWsaGoSignoff">前往运行签核</button>' +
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
                showConditionBreaks: meta.condition_sensitive,
                isStepDelta: isStepDeltaMetric(k),
                width: 380,
                height: 122,
              }), 380);
              const single = pts.length === 1
                ? ' data-single-value="' + escapeHtml(formatValueWithUnit(pts[0].value, meta)) + '"'
                : '';
              return '<div class="wsa-chart-wrap' + (isSel ? ' selected' : '') + '" data-metric-key="' + escapeHtml(k) + '"' + single + ' tabindex="0" role="button">' +
                chartHtml +
                '<div class="wsa-chart-foot">' +
                  '<span class="wsa-polarity-tag' + (pol.isNeutral ? ' is-neutral' : '') + '">' + escapeHtml(pol.label) + '</span>' +
                  '<span>' + pts.length + ' 个版本' + (th ? (' · ' + th.label + ' ' + EDS.reading(th.value, meta.digits) + (meta.unit ? (' ' + meta.unit) : '')) : '') + '</span>' +
                '</div>' +
              '</div>';
            }).join('') + '</div>';

        const rawCount = Array.isArray(v.ledger) ? v.ledger.length : 0;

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
                '<span class="num">' + entries.length + ' 点 / ' + rawCount + ' 条记录</span>' +
              '</div>' +
            '</div>' +
            '<div class="wsa-scroll">' +
              '<section class="wsa-section" aria-label="QoR 指标趋势图">' +
                '<div class="wsa-sec-head">' +
                  '<h3 class="wsa-sec-title">QoR 指标趋势</h3>' +
                  '<span class="wsa-sec-meta">点击任意曲线在右侧检查器查看版本演进明细</span>' +
                '</div>' +
                chartsHtml +
              '</section>' +
              renderComparisonSection(entries, keys, sel) +
            '</div>' +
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
          AppStore.select({ ws: 'analytics', kind: 'metric', id: k, label: meta.label });
          Router.refreshActive();
        };

        panel.querySelectorAll('.wsa-chart-wrap[data-metric-key]').forEach((el) => {
          const k = el.getAttribute('data-metric-key');
          el.addEventListener('click', () => selectMetric(k));
          el.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              selectMetric(k);
            }
          });
        });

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
            if (!eA || !eB) return;
            state.vcs.diffBaseRef = eA.commitId;
            state.vcs.diffHeadRef = eB.commitId;
            AppStore.refresh();
            Router.navigate('review', { baseRef: eA.commitId, headRef: eB.commitId });
            vcsRunDiff({ baseRef: eA.commitId, headRef: eB.commitId });
          });
        }
      },
      renderInspector(sel) {
        if (!sel || sel.ws !== 'analytics' || sel.kind !== 'metric') return '';
        return renderMetricInspector(sel.id);
      },
    };
  })();

  Router.register('analytics', WsAnalytics);
