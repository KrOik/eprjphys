  // ===== EDS Reusable Components (docs/design/ui-spec.md section 12) =====
  // Pure renderers using ONLY EDS token variables (zero raw hex, >=11px floor).
  const EDS = (() => {
    // Presentation only. Gate comparisons and exports retain native values.
    function reading(value, digits = 2) {
      if (value == null || value === '' || !Number.isFinite(Number(value))) return '—';
      const n = Number(value);
      const fixed = n.toFixed(digits);
      return n !== 0 && Math.abs(n) < 10 ** (1 - digits) && Number(fixed) !== n
        ? String(Number(n.toPrecision(3))) : fixed;
    }

    function currentScale(values) {
      const peak = values.reduce((a, v) => Number.isFinite(Number(v)) ? Math.max(a, Math.abs(v)) : a, 0);
      if (peak > 0 && peak < 0.001) return { factor: 1e6, unit: 'µA' };
      if (peak > 0 && peak < 1) return { factor: 1000, unit: 'mA' };
      return { factor: 1, unit: 'A' };
    }

    function currents(values, separator = ' / ') {
      const { factor, unit } = currentScale(values);
      return values.map(v => v == null || v === '' ? '—' : reading(v * factor, 2)).join(separator) + ' ' + unit;
    }

    function inductance(nh) {
      if (nh == null || nh === '' || !Number.isFinite(Number(nh))) return '—';
      return Math.abs(nh) > 0 && Math.abs(nh) < 1
        ? reading(nh * 1000) + ' pH' : reading(nh) + ' nH';
    }

    function scaleSeries(values, factor) {
      return values.map(v => v == null || v === '' || !Number.isFinite(Number(v)) ? null : v * factor);
    }

    function frequency(hz) {
      if (hz == null || hz === '' || !Number.isFinite(Number(hz)) || hz < 0) return '—';
      if (Number(hz) === 0) return 'DC (0 Hz)';
      const [scale, unit] = hz >= 1e9 ? [1e9, 'GHz'] : hz >= 1e6 ? [1e6, 'MHz'] : hz >= 1e3 ? [1e3, 'kHz'] : [1, 'Hz'];
      return Number((hz / scale).toPrecision(6)) + ' ' + unit;
    }

    const VERDICT_META = {
      full: { icon: '✓', label: '完整预检通过', cls: 'lvl-full' },
      pass: { icon: '✓', label: '通过预检', cls: 'lvl-pass' },
      conditional: { icon: '✓', label: '有条件通过', cls: 'lvl-conditional' },
      waived: { icon: '⚑', label: '豁免通过', cls: 'lvl-waived' },
      warn: { icon: '!', label: '带警告通过', cls: 'lvl-warn' },
      fail: { icon: '✕', label: '预检未通过', cls: 'lvl-fail' },
      error: { icon: '✕', label: '执行错误', cls: 'lvl-error' },
      skipped: { icon: '⊘', label: '未执行', cls: 'lvl-skipped' },
    };

    const CHANGE_META = {
      added: { sym: '+', label: '新增', cls: 'kind-added' },
      removed: { sym: '−', label: '删除', cls: 'kind-removed' },
      modified: { sym: '~', label: '修改', cls: 'kind-modified' },
      unchanged: { sym: '·', label: '未变', cls: 'kind-unchanged' },
    };

    function formatDuration(sec) {
      const s = Math.max(0, Math.floor(Number(sec) || 0));
      const h = Math.floor(s / 3600);
      const m = Math.floor((s % 3600) / 60);
      const r = s % 60;
      if (h > 0) return h + ' 小时 ' + m + ' 分';
      if (m > 0) return m + ' 分 ' + r + ' 秒';
      return r + ' 秒';
    }

    function formatRelativeTime(isoStr) {
      if (!isoStr) return '';
      const t = Date.parse(isoStr);
      if (!Number.isFinite(t)) return '';
      const diffS = Math.max(0, Math.floor((Date.now() - t) / 1000));
      if (diffS < 60) return diffS + ' s 前';
      const diffM = Math.floor(diffS / 60);
      if (diffM < 60) return diffM + ' 分钟前';
      const diffH = Math.floor(diffM / 60);
      if (diffH < 24) return diffH + ' 小时前';
      return Math.floor(diffH / 24) + ' 天前';
    }

    function formatOwnerShort(owner) {
      const s = String(owner || '').trim();
      if (!s) return '未知';
      return s.replace(/^(?:human|agent|bot):/i, '');
    }

    function formatSourceChip(source, computedAt) {
      const age = formatRelativeTime(computedAt);
      const suffix = age ? ' · ' + age : '';
      if (source === 'solved' || source === 'computed') return '实时求解' + suffix;
      if (source === 'cache_memory' || source === 'client' || source === 'server_memory') return '缓存(内存)' + suffix;
      if (source === 'cache_disk' || source === 'server_disk') return '缓存(磁盘)' + suffix;
      if (source === 'ledger') return '历史账本' + suffix;
      return age ? ('计算于 ' + age) : '未计算';
    }

    function formatRevisionChip(rev) {
      if (rev && rev.tag) return String(rev.tag);
      if (rev && rev.kind === 'commit' && rev.sha) return String(rev.sha).slice(0, 7);
      const gitRev = (typeof state !== 'undefined' && state && (state.gitRevision || (state.vcs && state.vcs.gitRevision))) || null;
      if (gitRev && typeof gitRev === 'object') {
        if (gitRev.display) return String(gitRev.display);
        const gBr = gitRev.branch ? String(gitRev.branch) : 'HEAD';
        const gSha = gitRev.short_commit ? String(gitRev.short_commit).slice(0, 7) : '';
        if (gSha) return gBr + ' @' + gSha + (gitRev.dirty ? '*' : '');
      }
      const vcsBranch = (rev && rev.branch) || (typeof state !== 'undefined' && state && state.vcs && state.vcs.branch) || '';
      const vcsSha = (rev && rev.sha)
        || (typeof state !== 'undefined' && state && state.vcs && state.vcs.headCommit && state.vcs.headCommit.commit_id)
        || '';
      const dirty = Boolean(rev && rev.dirty);
      if (vcsBranch || vcsSha) {
        const br = vcsBranch || 'HEAD';
        const shaPart = vcsSha ? (' @' + String(vcsSha).slice(0, 7)) : '';
        return br + shaPart + (dirty ? '*' : '');
      }
      return '当前未保存修改';
    }

    function formatConditionsChip(cond) {
      if (!cond || typeof cond !== 'object') return '';
      const parts = [];
      if (cond.current_a != null && Number.isFinite(Number(cond.current_a))) {
        parts.push(currents([cond.current_a]));
      }
      if (cond.voltage_v != null && Number.isFinite(Number(cond.voltage_v))) {
        parts.push(reading(cond.voltage_v, 2) + ' V');
      }
      if (cond.ambient_c != null && Number.isFinite(Number(cond.ambient_c))) {
        parts.push(Number(cond.ambient_c).toFixed(0) + ' °C');
      }
      if (cond.dx_mm != null && Number.isFinite(Number(cond.dx_mm))) {
        parts.push(Number(cond.dx_mm) + ' mm');
      }
      return parts.join(' · ');
    }

    function VerdictBadge(level, opts) {
      const cfg = opts && typeof opts === 'object' ? opts : {};
      const key = String(level || 'skipped').toLowerCase();
      const meta = VERDICT_META[key] || VERDICT_META.skipped;
      const text = cfg.label != null ? String(cfg.label) : meta.label;
      const sizeCls = cfg.size === 'display' ? ' size-display' : '';
      const titleAttr = cfg.title ? ' title="' + escapeHtml(cfg.title) + '"' : '';
      return '<span class="eds-verdict ' + meta.cls + sizeCls + '"' + titleAttr + '>' +
        '<span class="eds-verdict-icon" aria-hidden="true">' + meta.icon + '</span>' +
        '<span>' + escapeHtml(text) + '</span>' +
        '</span>';
    }

    function ChangeChip(kind, label) {
      const k = String(kind || 'unchanged').toLowerCase();
      const meta = CHANGE_META[k] || CHANGE_META.unchanged;
      const txt = label != null ? String(label) : meta.label;
      return '<span class="eds-change-chip ' + meta.cls + '">' +
        '<span aria-hidden="true">' + meta.sym + '</span>' +
        '<span>' + escapeHtml(txt) + '</span>' +
        '</span>';
    }

    function RoleBadge(role, text) {
      const isB = String(role || 'A').toUpperCase() === 'B';
      const lbl = text != null ? String(text) : (isB ? 'B' : 'A');
      return '<span class="eds-role-badge ' + (isB ? 'role-b' : 'role-a') + '">' + escapeHtml(lbl) + '</span>';
    }

    function QualityDelta(metricKey, delta, unit, digits) {
      const n = edsNum(delta);
      if (n == null) return '<span class="eds-quality dir-neutral">—</span>';
      const spec = AppStore.getMetricSpec(metricKey);
      const rawUnit = unit != null ? unit : (spec ? spec.unit : '');
      const u = rawUnit === '°C' ? 'K' : rawUnit;
      const d = digits != null ? digits : (spec && spec.digits != null ? spec.digits : 2);
      const dir = AppStore.qualityDirection(metricKey, n);
      const arrow = n > 0 ? '▲' : (n < 0 ? '▼' : '·');
      const sign = n > 0 ? '+' : '';
      return '<span class="eds-quality dir-' + dir + '" title="方向判定: ' + escapeHtml(dir) + '">' +
        '<span aria-hidden="true">' + arrow + '</span>' +
        '<span>' + escapeHtml(sign + reading(n, d) + (u ? (' ' + u) : '')) + '</span>' +
        '</span>';
    }

    const METRIC_FALLBACK_LABELS = {
      low_ecn: '低风险变更',
      medium_ecn: '中风险变更',
      high_ecn: '高风险变更',
      high_risk_changes: '高风险变更',
      critical_ecn: '高风险变更',
      layout_checks_count: '版图检查项数',
      layout_findings_count: '版图发现数',
      layout_skipped_count: '版图跳过项数',
      layout_unwaived_count: '未豁免发现数',
    };

    // MetricAtom: every physics number renders with scope, revision, conditions, source chips + stale badge.
    function MetricAtom(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const spec = o.metricKey ? AppStore.getMetricSpec(o.metricKey) : null;
      const rawLabel = o.label || (o.metricKey && METRIC_FALLBACK_LABELS[o.metricKey]) || (spec ? spec.label_zh : (o.metricKey || '指标'));
      const displayRaw = typeof checkDisplayText === 'function' ? checkDisplayText(rawLabel || '指标') : String(rawLabel || '指标');
      const label = displayRaw.replace(/高危/g, '高风险'); // eds-allow: copy
      let unit = o.unit != null ? o.unit : (spec ? spec.unit : '');
      const digits = o.digits != null ? o.digits : (spec && spec.digits != null ? spec.digits : 1);
      const isDelta = o.kind === 'delta' || (spec && spec.kind === 'delta');
      const valNum = edsNum(o.value);
      let valText = '—';
      if (o.displayValue != null) {
        valText = String(o.displayValue);
      } else if (valNum != null) {
        const prefix = isDelta && valNum > 0 ? '+' : '';
        valText = prefix + reading(valNum, digits);
        if (unit === 'MHz' && !isDelta && o.baseline == null && valNum >= 0) {
          valText = frequency(valNum * 1e6);
          unit = '';
        }
      }
      const sevCls = o.severity ? (' sev-' + o.severity) : (valNum == null && o.displayValue == null ? ' sev-muted' : '');
      const prov = o.provenance || {};
      const scopeChip = o.scopeLabel || (
        prov.scope === 'board'
          ? (prov.railCount ? ('全板 ' + prov.railCount + ' 网络') : '全板')
          : (prov.net ? String(prov.net) : '')
      );
      const revChip = o.revisionLabel || (prov.revision ? formatRevisionChip(prov.revision) : '');
      const condChip = o.conditionsLabel != null ? o.conditionsLabel : formatConditionsChip(prov.conditions);
      const staleMsg = o.stale || prov.stale || null;
      const compact = Boolean(o.compact);

      const tooltipParts = [];
      if (o.title) tooltipParts.push(o.title);
      if (valNum != null) tooltipParts.push(label + ' ' + valText + (unit ? ' ' + unit : ''));
      if (o.subtext) tooltipParts.push(o.subtext);
      if (scopeChip) tooltipParts.push('范围: ' + scopeChip);
      if (revChip) tooltipParts.push('版本: ' + revChip);
      if (condChip) tooltipParts.push('工况: ' + condChip);
      if (staleMsg) tooltipParts.push('警告: ' + staleMsg);
      if (valNum == null && o.missingReason) tooltipParts.push('缺失原因: ' + o.missingReason);

      const chips = [];
      if (staleMsg) {
        chips.push('<span class="eds-ma-chip chip-stale" title="' + escapeHtml(staleMsg) + '">⚠ 已过期</span>');
      }
      if (o.incomparable) {
        chips.push('<span class="eds-ma-chip chip-incomparable" title="范围、版本或工况不一致">不可直接比较</span>');
      }
      if (scopeChip) chips.push('<span class="eds-ma-chip" title="计算范围">' + escapeHtml(scopeChip) + '</span>');
      if (!compact && revChip) chips.push('<span class="eds-ma-chip" title="修订版本">' + escapeHtml(revChip) + '</span>');
      if (!compact && condChip) chips.push('<span class="eds-ma-chip" title="求解工况">' + escapeHtml(condChip) + '</span>');

      let deltaHtml = '';
      if (o.baseline != null && valNum != null && edsNum(o.baseline) != null) {
        deltaHtml = QualityDelta(o.metricKey, valNum - Number(o.baseline), unit, digits);
      }

      const cls = 'eds-metric-atom' + (compact ? ' compact' : '') + (staleMsg ? ' is-stale' : '');
      const idAttr = o.id ? ' id="' + escapeHtml(o.id) + '"' : '';
      return '<div' + idAttr + ' class="' + cls + '" title="' + escapeHtml(tooltipParts.join(' | ')) + '">' +
        '<div class="eds-ma-head">' +
          (o.termKey ? EDS.TermText(o.termKey, label, 'eds-ma-label')
            : '<span class="eds-ma-label">' + escapeHtml(label) + '</span>') +
          deltaHtml +
        '</div>' +
        '<div class="eds-ma-value-row">' +
          '<span class="eds-ma-value' + sevCls + '">' + escapeHtml(valText) + '</span>' +
          (unit && (valText !== '—' || o.showMissingUnit) && valText !== '未开启' && valText !== '未生成'
            ? '<span class="eds-ma-unit">' + escapeHtml(unit) + '</span>'
            : '') +
        '</div>' +
        (o.subtext ? '<div class="eds-ma-sub">' + (o.subtermKey ? EDS.TermText(o.subtermKey, o.subtext) : escapeHtml(o.subtext)) + '</div>' : '') +
        (chips.length > 0 ? '<div class="eds-ma-chips">' + chips.join('') + '</div>' : '') +
      '</div>';
    }

    // StageCard: CI stage with required/optional tag, VerdictBadge, duration, finding count.
    function StageCard(stage, opts) {
      const s = stage || {};
      const o = opts && typeof opts === 'object' ? opts : {};
      const executed = s.executed !== undefined ? Boolean(s.executed) : String(s.status || '').toLowerCase() !== 'skipped';
      const required = s.required !== undefined ? Boolean(s.required) : true;
      const rawStatus = String(s.status || (executed ? 'pass' : 'skipped')).toLowerCase();
      const verdictLvl = !executed ? 'skipped' : (rawStatus === 'pass' ? 'pass' : rawStatus);
      const durMs = edsNum(s.duration_ms != null ? s.duration_ms : s.elapsed_ms);
      const durTxt = durMs != null
        ? (durMs >= 1000 ? (durMs / 1000).toFixed(2) + ' s' : Math.round(durMs) + ' ms')
        : (executed ? '—' : '未执行');
      const fCnt = edsNum(s.findings_count != null ? s.findings_count : (Array.isArray(s.findings) ? s.findings.length : 0));
      const sid = String(s.stage_id || s.id || s.name || '');
      const selectedCls = o.selected ? ' selected' : '';
      return '<div class="eds-stage-card' + selectedCls + '" data-stage-id="' + escapeHtml(sid) + '" tabindex="0" role="button">' +
        '<div class="eds-stage-top">' +
          '<span class="eds-stage-id">' + escapeHtml(sid) + '</span>' +
          '<span class="eds-stage-req' + (required ? ' is-required' : '') + '">' + (required ? '必选' : '可选') + '</span>' +
        '</div>' +
        '<div class="eds-stage-name">' + escapeHtml(s.label_zh || s.title || s.name || sid) + '</div>' +
        '<div class="eds-stage-meta">' +
          VerdictBadge(verdictLvl, { label: !executed ? '未执行' : undefined }) +
          '<span>' + escapeHtml(durTxt + (fCnt > 0 ? (' · ' + fCnt + ' 发现') : '')) + '</span>' +
        '</div>' +
      '</div>';
    }

    // TrendChart: inline SVG with Y axis + unit, threshold line, X revision labels, HEAD marker,
    // breaks between incomparable samples, polarity-aware color (neutral = grey).
    function TrendChart(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const spec = o.metricKey ? AppStore.getMetricSpec(o.metricKey) : null;
      const title = o.title || (spec ? spec.label_zh : (o.metricKey || '趋势'));
      const unit = o.unit != null ? o.unit : (spec ? spec.unit : '');
      const digits = o.digits != null ? o.digits : (spec && spec.digits != null ? spec.digits : 2);
      const rawSeries = Array.isArray(o.series) ? o.series : [];
      const points = rawSeries.filter((p) => p && edsNum(p.value) != null);
      const threshold = edsNum(o.threshold);
      const headSha = o.headSha ? String(o.headSha) : null;

      if (points.length < 2) {
        return '<div class="eds-trend-card">' +
          '<div class="eds-trend-head"><span class="eds-trend-title">' + escapeHtml(title) + '</span></div>' +
          EmptyState({
            title: '暂无可绘制趋势',
            description: '账本中少于 2 个可比版本，运行预检后将自动累积趋势数据。',
          }) +
        '</div>';
      }

      const w = edsNum(o.width) || 460;
      const h = edsNum(o.height) || 156;
      const padL = 52;
      const padR = 28;
      const padT = 22;
      const padB = 28;
      const plotW = Math.max(80, w - padL - padR);
      const plotH = Math.max(48, h - padT - padB);
      const comparePoints = o.comparePoints || (() => '');
      const isStepDelta = Boolean(o.isStepDelta);

      const vals = points.map((p) => Number(p.value));
      if (threshold != null) vals.push(threshold);
      const rawMin = Math.min.apply(null, vals);
      const rawMax = Math.max.apply(null, vals);
      let yMin = rawMin;
      let yMax = rawMax;
      let rawTicks;
      if (digits === 0) {
        if (rawMax - rawMin < 1e-6) {
          const base = Math.round(rawMin);
          const span = Math.max(1, Math.round(Math.abs(base) * 0.2));
          yMin = base >= 0 ? Math.max(0, base - span) : (base - span);
          yMax = (yMin === 0 && base === 0) ? 2 : (base + span);
          rawTicks = [yMin, (yMin + yMax) / 2, yMax];
        } else {
          yMin = Math.floor(rawMin);
          yMax = Math.ceil(rawMax);
          if (yMax - yMin === 1) {
            rawTicks = [yMin, yMax];
          } else {
            if ((yMax - yMin) % 2 !== 0) {
              if (yMax === 0) yMin -= 1;
              else yMax += 1;
            }
            rawTicks = [yMin, (yMin + yMax) / 2, yMax];
          }
        }
      } else {
        if (rawMax - rawMin < 1e-6) {
          const span = Math.abs(rawMax) > 1 ? Math.abs(rawMax) * 0.2 : 1;
          yMin = rawMin >= 0 ? Math.max(0, rawMin - span) : (rawMin - span);
          yMax = rawMax + span;
        } else {
          const margin = (rawMax - rawMin) * 0.12;
          yMin = rawMin >= 0 ? Math.max(0, rawMin - margin) : (rawMin - margin);
          yMax = rawMax + margin;
        }
        rawTicks = [yMin, (yMin + yMax) / 2, yMax];
      }

      const xAt = (i) => padL + (points.length === 1 ? plotW / 2 : (i / (points.length - 1)) * plotW);
      const yAt = (v) => padT + plotH - ((v - yMin) / Math.max(1e-9, yMax - yMin)) * plotH;

      const latest = points[points.length - 1];
      const prev = points[points.length - 2];
      const latestValNum = Number(latest.value);
      const overallDelta = latestValNum - Number(prev.value);
      const latestIssue = comparePoints(prev, latest);
      const dir = !latestIssue
        ? AppStore.qualityDirection(o.metricKey, isStepDelta ? latestValNum : overallDelta)
        : 'neutral';

      // Build line segments only across comparable adjacent samples.
      const segments = [];
      const breaks = [];
      let curSeg = [];
      for (let i = 0; i < points.length; i += 1) {
        const p = points[i];
        const prevP = i > 0 ? points[i - 1] : null;
        const issue = prevP ? comparePoints(prevP, p) : '';
        if (issue) {
          if (curSeg.length > 0) segments.push(curSeg);
          curSeg = [i];
          breaks.push({ x: (xAt(i - 1) + xAt(i)) / 2, label: issue });
        } else {
          curSeg.push(i);
        }
      }
      if (curSeg.length > 0) segments.push(curSeg);

      const seenTickLabels = new Set();
      const gridTicks = [];
      rawTicks.forEach((tv) => {
        const lbl = reading(tv, digits);
        if (!seenTickLabels.has(lbl)) {
          seenTickLabels.add(lbl);
          gridTicks.push({ value: tv, label: lbl });
        }
      });
      const gridSvg = gridTicks.map((t) => {
        const y = yAt(t.value).toFixed(1);
        return '<line class="eds-trend-grid" x1="' + padL + '" y1="' + y + '" x2="' + (w - padR) + '" y2="' + y + '"/>' +
          '<text class="eds-trend-tick" x="' + (padL - 6) + '" y="' + (Number(y) + 4).toFixed(1) + '" text-anchor="end">' +
          escapeHtml(t.label) + '</text>';
      }).join('');

      let thresholdSvg = '';
      if (threshold != null) {
        const tyNum = yAt(threshold);
        const ty = tyNum.toFixed(1);
        const thLblY = (tyNum < padT + 16 ? (tyNum + 12) : (tyNum - 4)).toFixed(1);
        const thLbl = (o.thresholdLabel || '阈值') + ' ' + reading(threshold, digits) + (unit ? (' ' + unit) : '');
        thresholdSvg =
          '<line class="eds-trend-threshold" x1="' + padL + '" y1="' + ty + '" x2="' + (w - padR) + '" y2="' + ty + '"/>' +
          '<text class="eds-trend-threshold-lbl" x="' + (w - padR - 2) + '" y="' + thLblY + '" text-anchor="end">' +
          escapeHtml(thLbl) + '</text>';
      }

      const breakMinX = padL + 24;
      const breakMaxX = w - padR - 24;
      let lastBreakLabelX = -Infinity;
      const breakSvg = breaks.map(({ x, label }) => {
        const text = escapeHtml(label);
        const lineSvg = '<line class="eds-trend-break" x1="' + x.toFixed(1) + '" y1="' + padT + '" x2="' + x.toFixed(1) + '" y2="' + (padT + plotH) + '"><title>' + text + '</title></line>';
        if (breakMinX > breakMaxX) return lineSvg;
        const lx = Math.max(breakMinX, Math.min(breakMaxX, x));
        if (lx - lastBreakLabelX < 52) return lineSvg;
        lastBreakLabelX = lx;
        return lineSvg +
          '<text class="eds-trend-break-lbl" x="' + lx.toFixed(1) + '" y="' + (padT - 7) + '" text-anchor="middle">' + text + '</text>';
      }).join('');

      const linesSvg = segments.map((seg) => {
        if (seg.length < 2) return '';
        const d = seg.map((idx, j) => (j === 0 ? 'M' : 'L') + xAt(idx).toFixed(1) + ' ' + yAt(Number(points[idx].value)).toFixed(1)).join(' ');
        return '<path class="eds-trend-line dir-' + dir + '" d="' + d + '"/>';
      }).join('');

      // Thin X-axis tick labels based on plotW so 7-char mono hashes never overlap.
      const minXLabelGap = 56;
      const shownXIndices = new Set([0, points.length - 1]);
      if (points.length > 2) {
        const lastX = xAt(points.length - 1);
        let prevLabelX = xAt(0);
        const stepX = plotW / (points.length - 1);
        const stride = Math.max(1, Math.ceil(minXLabelGap / Math.max(1, stepX)));
        for (let i = stride; i < points.length - 1; i += stride) {
          const xi = xAt(i);
          if (xi - prevLabelX >= minXLabelGap && lastX - xi >= minXLabelGap) {
            shownXIndices.add(i);
            prevLabelX = xi;
          }
        }
      }

      const selectedRowKey = o.selectedRowKey != null ? String(o.selectedRowKey) : '';
      let activeCrosshairX = null;

      const dotsAndXSvg = points.map((p, i) => {
        const xNum = xAt(i);
        const cx = xNum.toFixed(1);
        const cyNum = yAt(Number(p.value));
        const cy = cyNum.toFixed(1);
        const isHead = Boolean(p.isHead) || (headSha && p.sha && String(p.sha).startsWith(headSha.slice(0, 7)));
        const lbl = p.label || p.tag || (p.sha ? String(p.sha).slice(0, 7) : ('#' + (i + 1)));
        const rowKey = p.rowKey != null ? String(p.rowKey) : '';
        const commitId = p.sha != null ? String(p.sha) : '';
        const isSelected = Boolean(selectedRowKey && rowKey && rowKey === selectedRowKey);
        if (isSelected) activeCrosshairX = cx;
        const headLblY = (cyNum < padT + 14 ? (cyNum + 14) : Math.max(11, cyNum - 8)).toFixed(1);
        const headLbl = isHead
          ? '<text class="eds-trend-head-lbl" x="' + cx + '" y="' + headLblY + '" text-anchor="middle">HEAD</text>'
          : '';
        let xTickSvg = '';
        if (shownXIndices.has(i)) {
          const halfW = Math.min(40, String(lbl).length * 3.5);
          let tickX = cx;
          let tickAnchor = 'middle';
          if (xNum + halfW > w - 4) {
            tickX = (w - 4).toFixed(1);
            tickAnchor = 'end';
          } else if (xNum - halfW < 4) {
            tickX = '4.0';
            tickAnchor = 'start';
          }
          xTickSvg = '<text class="eds-trend-tick' + (isSelected ? ' is-active' : '') + '" data-point-index="' + i + '" x="' + tickX + '" y="' + (h - 7) + '" text-anchor="' + tickAnchor + '">' + escapeHtml(lbl) + '</text>';
        }
        const valText = reading(Number(p.value), digits) + (unit ? (' ' + unit) : '');
        const ariaLabel = title + ' ' + lbl + ': ' + valText;
        const haloSvg = isSelected
          ? '<circle class="eds-trend-dot-halo" cx="' + cx + '" cy="' + cy + '" r="8" aria-hidden="true"/>'
          : '';
        const dotAttrs =
          ' class="eds-trend-dot dir-' + dir + (isHead ? ' is-head' : '') + (isSelected ? ' is-active' : '') + '"' +
          ' cx="' + cx + '" cy="' + cy + '" r="' + (isSelected ? '5' : (isHead ? '4.5' : '3.5')) + '"' +
          ' data-point-index="' + i + '"' +
          ' data-commit="' + escapeHtml(commitId) + '"' +
          ' data-row-key="' + escapeHtml(rowKey) + '"' +
          ' tabindex="0" role="button" aria-label="' + escapeHtml(ariaLabel) + '"';
        return haloSvg +
          '<circle' + dotAttrs + '>' +
          '<title>' + escapeHtml(lbl + ': ' + valText) + '</title></circle>' +
          headLbl +
          xTickSvg;
      }).join('');

      const crosshairSvg = '<line class="eds-trend-crosshair' + (activeCrosshairX != null ? ' is-active' : '') + '"' +
        ' x1="' + (activeCrosshairX != null ? activeCrosshairX : '0') + '"' +
        ' x2="' + (activeCrosshairX != null ? activeCrosshairX : '0') + '"' +
        ' y1="' + padT + '" y2="' + (padT + plotH) + '"' +
        (activeCrosshairX == null ? ' visibility="hidden"' : '') + ' aria-hidden="true"/>';

      const unitSvg = unit
        ? '<text class="eds-trend-tick eds-trend-unit" x="' + (padL - 6) + '" y="' + (padT - 11) + '" text-anchor="end">' + escapeHtml(unit) + '</text>'
        : '';

      const latestValStr = (isStepDelta && latestValNum > 0 ? '+' : '') + reading(latestValNum, digits) + (unit ? (' ' + unit) : '');
      let latestBadgeHtml = '';
      if (latestIssue) {
        latestBadgeHtml = '<span class="eds-ma-chip chip-incomparable">' + escapeHtml(latestIssue) + '</span>';
      } else if (!isStepDelta) {
        latestBadgeHtml = QualityDelta(o.metricKey, overallDelta, unit, digits);
      }
      const latestHtml = '<span class="eds-trend-latest">' +
        '<span>' + escapeHtml(latestValStr) + '</span>' +
        latestBadgeHtml +
      '</span>';

      return '<div class="eds-trend-card">' +
        '<div class="eds-trend-head">' +
          '<span class="eds-trend-title">' + escapeHtml(title) + '</span>' +
          latestHtml +
        '</div>' +
        '<svg class="eds-trend-svg" viewBox="0 0 ' + w + ' ' + h + '" role="img" aria-label="' + escapeHtml(title + ' 趋势图') + '">' +
          gridSvg +
          '<line class="eds-trend-axis" x1="' + padL + '" y1="' + padT + '" x2="' + padL + '" y2="' + (padT + plotH) + '"/>' +
          '<line class="eds-trend-axis" x1="' + padL + '" y1="' + (padT + plotH) + '" x2="' + (w - padR) + '" y2="' + (padT + plotH) + '"/>' +
          unitSvg +
          thresholdSvg +
          breakSvg +
          crosshairSvg +
          linesSvg +
          dotsAndXSvg +
        '</svg>' +
      '</div>';
    }

    function ComputeLoader(label) {
      const text = label != null && String(label).trim() ? String(label).trim() : '计算中';
      return '<span class="eds-compute-loader">' +
        '<span class="eds-loader-bars" aria-hidden="true"><i></i><i></i><i></i><i></i></span>' +
        '<span>' + escapeHtml(text) + '</span>' +
      '</span>';
    }

    function hasEdaDocumentExport() {
      return Boolean(
        typeof hasEda === 'function' && hasEda() &&
        typeof eda !== 'undefined' && eda &&
        eda.sys_FileManager &&
        typeof eda.sys_FileManager.getDocumentFile === 'function'
      );
    }

    function isBoardLoadBusy() {
      return Boolean(typeof state !== 'undefined' && state && (state.txRunning || state.activeBusyTasks > 0));
    }

    function isEngineConnected() {
      return Boolean(typeof state !== 'undefined' && state && state.connected);
    }

    function BoardLoadActions(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const edaReady = hasEdaDocumentExport();
      const busy = isBoardLoadBusy();
      const connected = isEngineConnected();
      const sizeCls = o.compact ? ' btn-xs' : '';
      const syncLabel = o.syncLabel ? String(o.syncLabel) : '同步当前 PCB';
      const fileLabel = o.fileLabel ? String(o.fileLabel) : '打开本地文件…';
      const demoLabel = o.demoLabel ? String(o.demoLabel) : '体验示例板';
      const settingsLabel = o.settingsLabel ? String(o.settingsLabel) : '引擎与路径设置…';
      const syncPrimary = edaReady;
      const filePrimary = !edaReady && connected;
      const demoPrimary = !edaReady && !connected;
      const syncCls = 'btn' + sizeCls + (syncPrimary ? ' btn-primary' : '');
      const fileCls = 'btn' + sizeCls + (filePrimary ? ' btn-primary' : '');
      const demoCls = 'btn' + sizeCls + (demoPrimary ? ' btn-primary' : '');
      const syncTitle = edaReady
        ? '从当前嘉立创 EDA 导出并读取打开的 PCB'
        : '当前为独立浏览器预览模式，无法直接读取 EDA 画布，点击查看本地导入指引或直接使用「打开本地文件…」';
      const fileTitle = connected
        ? '从电脑选择原生 EDA（.epro2 / .epcb2 / .epru / .eprj3 / .kicad_pcb / .kicad_pro / .kicad_sch）或 IPC-2581（.xml / .cvg）、ODB++（.tgz / .tar.gz / .zip）文件'
        : '导入本地原生 EDA（.epro2 / .epcb2 / .epru / .eprj3 / .kicad_pcb / .kicad_pro / .kicad_sch）或 IPC-2581（.xml / .cvg）、ODB++（.tgz / .tar.gz / .zip）文件需连接本地计算引擎（点击可查看连接指引）';
      const demoTitle = connected
        ? '一键加载内置参考示例板，保留在当前工作空间'
        : '离线瞬时预览内置参考示例板，无需连接引擎';
      const dropStatusText = connected
        ? ''
        : '引擎未连接 · 导入本地文件需先启动引擎，或先点击「体验示例板」离线预览';
      const inlineDropHintHtml = connected
        ? '支持拖放 <code>.kicad_pcb</code> + <code>.kicad_pro</code> / <code>.kicad_sch</code>、<code>.epro2</code> / <code>.epcb2</code> / <code>.epru</code> / <code>.eprj3</code>、<code>IPC-2581 (.xml, .cvg)</code> 或 <code>ODB++ (.tgz, .tar.gz, .zip)</code> 导入'
        : '支持拖放 <code>.kicad_pcb</code> + <code>.kicad_pro</code> / <code>.kicad_sch</code>、<code>.epro2</code> / <code>.epcb2</code> / <code>.epru</code> / <code>.eprj3</code>、<code>IPC-2581 (.xml, .cvg)</code> 或 <code>ODB++ (.tgz, .tar.gz, .zip)</code> 导入（需先连接本地引擎）';
      const disabledAttr = busy ? ' disabled' : '';
      const syncIdAttr = o.syncId ? ' id="' + escapeHtml(o.syncId) + '"' : '';
      const fileIdAttr = o.fileId ? ' id="' + escapeHtml(o.fileId) + '"' : '';
      const demoIdAttr = o.demoId ? ' id="' + escapeHtml(o.demoId) + '"' : '';
      const autoAttr = o.autoAnalyze ? ' data-board-auto-analyze="1"' : ' data-board-auto-analyze="0"';
      const showSettings = o.showSettingsLink !== false;
      const dropHintHtml = o.compact
        ? '<div class="eds-board-drop-hint-inline">' + inlineDropHintHtml + '</div>'
        : '<button type="button" class="eds-board-drop-hint' + (connected ? '' : ' is-offline') + '" data-board-action="file-drop" title="' + escapeHtml(fileTitle) + '"' + disabledAttr + '>' +
            '<span class="eds-board-drop-icon" aria-hidden="true">' +
              '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">' +
                '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>' +
                '<polyline points="14 2 14 8 20 8"/>' +
                '<path d="M12 18v-6"/>' +
                '<path d="m9 15 3-3 3 3"/>' +
              '</svg>' +
            '</span>' +
            '<span class="eds-board-drop-title">拖放 KiCad 工程包、PCB 或通用制造文件到此处导入</span>' +
            '<span class="eds-board-drop-status"' + (connected ? ' hidden' : '') + '>' + escapeHtml(dropStatusText) + '</span>' +
            '<span class="eds-board-format-groups">' +
              '<span class="eds-board-format-row">' +
                '<span class="eds-board-format-group-label">原生 EDA：</span>' +
                '<span class="eds-board-format-chip">.kicad_pcb</span>' +
                '<span class="eds-board-format-chip">.kicad_pro</span>' +
                '<span class="eds-board-format-chip">.kicad_sch</span>' +
                '<span class="eds-board-format-chip">.epro2</span>' +
                '<span class="eds-board-format-chip">.epcb2</span>' +
                '<span class="eds-board-format-chip">.epru</span>' +
                '<span class="eds-board-format-chip">.eprj3</span>' +
              '</span>' +
              '<span class="eds-board-format-row">' +
                '<span class="eds-board-format-group-label">通用制造格式（原生）：</span>' +
                '<span class="eds-board-format-chip">IPC-2581 (.xml, .cvg)</span>' +
                '<span class="eds-board-format-chip">ODB++ (.tgz, .tar.gz, .zip)</span>' +
              '</span>' +
            '</span>' +
          '</button>';
      const settingsHtml = showSettings
        ? '<div class="eds-board-load-secondary">' +
            '<button type="button" class="btn btn-xs btn-ghost eds-board-settings-link" data-board-action="settings">' +
              escapeHtml(settingsLabel) +
            '</button>' +
          '</div>'
        : '';
      const exportTipHtml = !o.compact
        ? '<div class="eds-board-export-tip">' +
            '<span class="eds-board-export-tip-icon" aria-hidden="true">' +
              '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">' +
                '<circle cx="12" cy="12" r="10"/>' +
                '<path d="M12 16v-4"/>' +
                '<path d="M12 8h.01"/>' +
              '</svg>' +
            '</span>' +
            '<span>使用 Altium Designer、Allegro 或 Xpedition？可直接导出 IPC-2581 或 ODB++，原生导入铜层、叠层与网络。</span>' +
          '</div>'
        : '';
      return '<div class="eds-board-load-actions' + (o.compact ? ' is-compact' : '') + '" data-eds-board-actions' + autoAttr + '>' +
        dropHintHtml +
        '<div class="eds-board-load-buttons">' +
          '<button type="button" class="' + syncCls + '"' + syncIdAttr + ' data-board-action="sync" title="' + escapeHtml(syncTitle) + '"' + disabledAttr + '>' +
            escapeHtml(syncLabel) +
          '</button>' +
          '<button type="button" class="' + fileCls + '"' + fileIdAttr + ' data-board-action="file" title="' + escapeHtml(fileTitle) + '"' + disabledAttr + '>' +
            escapeHtml(fileLabel) +
          '</button>' +
          '<button type="button" class="' + demoCls + '"' + demoIdAttr + ' data-board-action="demo" title="' + escapeHtml(demoTitle) + '"' + disabledAttr + '>' +
            escapeHtml(demoLabel) +
          '</button>' +
        '</div>' +
        settingsHtml +
        exportTipHtml +
      '</div>';
    }

    function syncBoardLoadActions(root) {
      const host = root || (typeof document !== 'undefined' ? document : null);
      if (!host || typeof host.querySelectorAll !== 'function') return;
      const busy = isBoardLoadBusy();
      const connected = isEngineConnected();
      const edaReady = hasEdaDocumentExport();
      const syncPrimary = edaReady;
      const filePrimary = !edaReady && connected;
      const demoPrimary = !edaReady && !connected;
      const syncTitle = edaReady
        ? '从当前嘉立创 EDA 导出并读取打开的 PCB'
        : '当前为独立浏览器预览模式，无法直接读取 EDA 画布，点击查看本地导入指引或直接使用「打开本地文件…」';
      const fileTitle = connected
        ? '从电脑选择 .epro2 / .epcb2 / .epru / .eprj3 / .kicad_pcb 工程文件'
        : '导入本地 .epro2 / .epcb2 / .epru / .eprj3 / .kicad_pcb 工程文件需连接本地计算引擎（点击可查看连接指引）';
      const demoTitle = connected
        ? '一键加载内置参考示例板，保留在当前工作空间'
        : '离线瞬时预览内置参考示例板，无需连接引擎';
      const dropStatusText = connected
        ? ''
        : '引擎未连接 · 导入本地文件需先启动引擎，或先点击「体验示例板」离线预览';
      const inlineDropHintHtml = connected
        ? '支持拖放 <code>.kicad_pcb</code> / <code>.epro2</code> / <code>.epcb2</code> / <code>.epru</code> / <code>.eprj3</code> 导入'
        : '支持拖放 <code>.kicad_pcb</code> / <code>.epro2</code> / <code>.epcb2</code> / <code>.epru</code> / <code>.eprj3</code> 导入（需先连接本地引擎）';
      const blocks = host.matches && host.matches('[data-eds-board-actions]')
        ? [host]
        : Array.from(host.querySelectorAll('[data-eds-board-actions]'));
      for (const block of blocks) {
        const syncBtn = /** @type {HTMLButtonElement | null} */ (block.querySelector('[data-board-action="sync"]'));
        const fileBtn = /** @type {HTMLButtonElement | null} */ (block.querySelector('[data-board-action="file"]'));
        const fileDropBtn = /** @type {HTMLButtonElement | null} */ (block.querySelector('[data-board-action="file-drop"]'));
        const demoBtn = /** @type {HTMLButtonElement | null} */ (block.querySelector('[data-board-action="demo"]'));
        const inlineHint = /** @type {HTMLElement | null} */ (block.querySelector('.eds-board-drop-hint-inline'));
        if (syncBtn) {
          syncBtn.disabled = busy;
          syncBtn.title = syncTitle;
          syncBtn.classList.toggle('btn-primary', syncPrimary);
        }
        if (fileBtn) {
          fileBtn.disabled = busy;
          fileBtn.title = fileTitle;
          fileBtn.classList.toggle('btn-primary', filePrimary);
        }
        if (fileDropBtn) {
          fileDropBtn.disabled = busy;
          fileDropBtn.title = fileTitle;
          fileDropBtn.classList.toggle('is-offline', !connected);
          const statusEl = /** @type {HTMLElement | null} */ (fileDropBtn.querySelector('.eds-board-drop-status'));
          if (statusEl) {
            statusEl.hidden = connected;
            statusEl.textContent = dropStatusText;
          }
        }
        if (inlineHint) {
          inlineHint.innerHTML = inlineDropHintHtml;
        }
        if (demoBtn) {
          demoBtn.disabled = busy;
          demoBtn.title = demoTitle;
          demoBtn.classList.toggle('btn-primary', demoPrimary);
        }
      }
    }

    function bindBoardLoadActions(root, opts) {
      if (!root) return;
      const o = opts && typeof opts === 'object' ? opts : {};
      const blocks = root.matches && root.matches('[data-eds-board-actions]')
        ? [root]
        : (typeof root.querySelectorAll === 'function' ? Array.from(root.querySelectorAll('[data-eds-board-actions]')) : []);
      for (const block of blocks) {
        if (block.dataset && block.dataset.edsBoardBound === '1') {
          syncBoardLoadActions(block);
          continue;
        }
        if (block.dataset) block.dataset.edsBoardBound = '1';
        const autoAnalyze = o.autoAnalyze !== undefined
          ? Boolean(o.autoAnalyze)
          : block.getAttribute('data-board-auto-analyze') === '1';
        block.addEventListener('click', (ev) => {
          const target = ev.target instanceof Element ? ev.target.closest('[data-board-action]') : null;
          if (!target) return;
          const action = target.getAttribute('data-board-action');
          if (action === 'settings') {
            if (typeof openConnectDrawer === 'function') openConnectDrawer();
            return;
          }
          if (isBoardLoadBusy()) return;
          if (action === 'sync') {
            if (typeof o.onSync === 'function') {
              o.onSync();
            } else if (typeof handleReadCurrentPcb === 'function') {
              handleReadCurrentPcb({ autoAnalyze });
            }
          } else if (action === 'file' || action === 'file-drop') {
            if (typeof o.onFile === 'function') {
              o.onFile();
            } else {
              const input = typeof $ === 'function' ? $('fileInput') : (typeof document !== 'undefined' ? document.getElementById('fileInput') : null);
              if (input && typeof input.click === 'function') input.click();
            }
          } else if (action === 'demo') {
            if (typeof o.onDemo === 'function') {
              o.onDemo();
            } else if (typeof handleOpenBuiltinDemo === 'function') {
              handleOpenBuiltinDemo({ autoAnalyze });
            }
          }
        });
        syncBoardLoadActions(block);
      }
    }

    function isOfflineDemoMode() {
      return Boolean(typeof state !== 'undefined' && state && state.offlineDemo && !state.connected);
    }

    function OfflineDemoGuard(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const workspace = String(o.workspace || '').trim();
      const title = String(
        o.title || (workspace ? ('当前处于离线演示预览 · ' + workspace + '需连接本地引擎') : '当前处于离线演示预览模式（只读）')
      );
      const description = String(
        o.description || '离线演示快照仅支持在物理分析工作空间中浏览。连接本地引擎后即可启用完整的工程同步、版本管理、设计审查与投板预检功能。'
      );
      const extraClass = o.className ? ' ' + escapeHtml(String(o.className).trim()) : '';
      return '<div class="eds-empty eds-offline-demo-guard' + extraClass + '" data-eds-offline-demo-guard="1" role="status">' +
        '<div class="eds-offline-demo-pill"><span class="eds-offline-dot" aria-hidden="true"></span><span>离线演示预览 · 只读</span></div>' +
        '<div class="eds-empty-title">' + escapeHtml(title) + '</div>' +
        '<div class="eds-empty-desc">' + escapeHtml(description) + '</div>' +
        '<div class="eds-empty-actions">' +
          '<button type="button" class="btn btn-primary" data-offline-guard-action="physics">返回物理分析示例</button>' +
          '<button type="button" class="btn" data-offline-guard-action="connect">连接本地引擎</button>' +
        '</div>' +
      '</div>';
    }

    function bindOfflineDemoGuard(root) {
      if (!root) return;
      const blocks = root.matches && root.matches('[data-eds-offline-demo-guard]')
        ? [root]
        : (typeof root.querySelectorAll === 'function' ? Array.from(root.querySelectorAll('[data-eds-offline-demo-guard]')) : []);
      for (const block of blocks) {
        if (block.dataset && block.dataset.edsOfflineGuardBound === '1') continue;
        if (block.dataset) block.dataset.edsOfflineGuardBound = '1';
        block.addEventListener('click', (ev) => {
          const target = ev.target instanceof Element ? ev.target.closest('[data-offline-guard-action]') : null;
          if (!target) return;
          const action = target.getAttribute('data-offline-guard-action');
          if (action === 'physics') {
            if (typeof Router !== 'undefined' && Router && typeof Router.navigate === 'function') {
              Router.navigate('physics');
            }
          } else if (action === 'connect') {
            if (typeof EngineController !== 'undefined' && EngineController && typeof EngineController.open === 'function') {
              EngineController.open({ expandSetup: true });
            }
          }
        });
      }
    }

    function refreshOfflineDemoGuardIfCleared() {
      if (isOfflineDemoMode()) return;
      if (typeof document === 'undefined' || !document.querySelector('[data-eds-offline-demo-guard]')) return;
      if (typeof Router !== 'undefined' && Router && typeof Router.refreshActive === 'function') {
        Router.refreshActive();
      }
    }

    if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
      const syncAllBoardLoadActions = () => {
        if (typeof document !== 'undefined') syncBoardLoadActions(document);
        refreshOfflineDemoGuardIfCleared();
      };
      Bus.on('context', syncAllBoardLoadActions);
      Bus.on('conn:status', syncAllBoardLoadActions);
    }

    function EmptyState(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const actionHtml = o.actionHtml ? '<div class="eds-empty-actions">' + o.actionHtml + '</div>' : '';
      return '<div class="eds-empty">' +
        (o.title ? '<div class="eds-empty-title">' + escapeHtml(o.title) + '</div>' : '') +
        (o.description ? '<div class="eds-empty-desc">' + escapeHtml(o.description) + '</div>' : '') +
        actionHtml +
      '</div>';
    }

    function TechDetails(title, entries) {
      const rows = Array.isArray(entries) ? entries.filter((r) => r && r.value != null && r.value !== '') : [];
      if (rows.length === 0) return '';
      return '<details class="eds-tech-details" data-eds-tech>' +
        '<summary>' + escapeHtml(title || '技术详情') + '</summary>' +
        '<div class="eds-tech-details-body">' +
        rows.map((r) => '<div><strong>' + escapeHtml(r.label) + ':</strong> ' + escapeHtml(r.value) + '</div>').join('') +
        '</div></details>';
    }

    /**
     * Render a normalized error card with optional hints, inline recovery buttons,
     * and collapsible technical details.
     * @param {any} errorOrOpts
     * @param {any} [opts]
     */
    function ErrorState(errorOrOpts, opts) {
      let errObj = null;
      let cfg = {};
      if (opts && typeof opts === 'object') {
        errObj = errorOrOpts && typeof errorOrOpts === 'object' ? errorOrOpts : null;
        cfg = opts;
      } else if (errorOrOpts && typeof errorOrOpts === 'object') {
        if (errorOrOpts.error && typeof errorOrOpts.error === 'object') {
          errObj = errorOrOpts.error;
          cfg = errorOrOpts;
        } else {
          errObj = errorOrOpts;
          cfg = errorOrOpts;
        }
      }
      const title = String(cfg.title ?? errObj?.title ?? '操作未能完成').trim() || '操作未能完成';
      const message = String(cfg.message ?? errObj?.message ?? '').trim();
      const rawHints = Array.isArray(cfg.hints) ? cfg.hints : (Array.isArray(errObj?.hints) ? errObj.hints : []);
      const hints = rawHints.map((h) => String(h || '').trim()).filter(Boolean);
      const detail = String(cfg.detail ?? errObj?.detail ?? '').trim();
      const code = String(cfg.code ?? errObj?.code ?? '').trim();
      const levelRaw = String(cfg.level ?? errObj?.level ?? 'err').toLowerCase();
      const level = levelRaw === 'warn' ? 'warn' : (levelRaw === 'info' ? 'info' : 'err');
      const compact = Boolean(cfg.compact);
      const extraClass = cfg.className ? ' ' + escapeHtml(String(cfg.className).trim()) : '';
      const roleAttr = level === 'info' ? 'status' : 'alert';
      const badgeLabel = level === 'warn' ? '提示' : (level === 'info' ? '说明' : '错误');

      const hintsHtml = hints.length > 0
        ? '<ul class="eds-error-hints">' + hints.map((h) => '<li>' + escapeHtml(h) + '</li>').join('') + '</ul>'
        : '';

      const buttons = [];
      if (Array.isArray(cfg.actions)) {
        for (const a of cfg.actions) {
          if (!a || !a.label) continue;
          const btnClass = 'btn btn-xs' + (a.primary ? ' btn-primary' : '') +
            (a.className ? ' ' + escapeHtml(String(a.className).trim()) : '');
          let attrs = ' type="button" class="' + btnClass + '"';
          if (a.id) attrs += ' id="' + escapeHtml(String(a.id)) + '"';
          if (a.dataAction) attrs += ' data-error-action="' + escapeHtml(String(a.dataAction)) + '"';
          if (a.title) attrs += ' title="' + escapeHtml(String(a.title)) + '"';
          if (a.disabled) attrs += ' disabled';
          buttons.push('<button' + attrs + '>' + escapeHtml(String(a.label)) + '</button>');
        }
      }
      if (cfg.actionHtml) buttons.push(String(cfg.actionHtml));
      const actionsHtml = buttons.length > 0
        ? '<div class="eds-error-actions">' + buttons.join('') + '</div>'
        : '';

      const techEntries = [];
      if (code) techEntries.push({ label: '错误码', value: code });
      if (detail) techEntries.push({ label: '诊断信息', value: detail });
      const techHtml = TechDetails(cfg.detailTitle || '查看技术详情', techEntries);

      return '<div class="eds-error-state lvl-' + level + (compact ? ' is-compact' : '') + extraClass + '" role="' + roleAttr + '">' +
        '<div class="eds-error-head">' +
          '<span class="eds-error-badge">' + escapeHtml(badgeLabel) + '</span>' +
          '<div class="eds-error-title">' + escapeHtml(title) + '</div>' +
        '</div>' +
        (message ? '<div class="eds-error-msg">' + escapeHtml(message) + '</div>' : '') +
        hintsHtml +
        actionsHtml +
        techHtml +
      '</div>';
    }

    function InspectorSection(title, bodyHtml) {
      return '<section class="eds-ins-section">' +
        (title ? '<h3 class="eds-ins-section-title">' + escapeHtml(title) + '</h3>' : '') +
        bodyHtml +
      '</section>';
    }

    function mountPrimaryAction(slot, cfg) {
      if (!slot) return;
      slot.innerHTML = '';
      if (!cfg || !cfg.label) return;
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn btn-primary';
      btn.id = cfg.id || 'edsPrimaryActionBtn';
      btn.textContent = cfg.busy && cfg.busyLabel ? cfg.busyLabel : cfg.label;
      btn.disabled = Boolean(cfg.disabled || cfg.busy);
      if (cfg.busy) {
        btn.setAttribute('aria-busy', 'true');
      } else {
        btn.removeAttribute('aria-busy');
      }
      if (cfg.disabledReason && btn.disabled) {
        btn.title = cfg.disabledReason;
      } else if (cfg.title) {
        btn.title = cfg.title;
      }
      if (typeof cfg.onClick === 'function') {
        btn.addEventListener('click', cfg.onClick);
      }
      slot.appendChild(btn);
    }

    // Universal Resizable Splitter (pointer capture, min/max clamp, localStorage, onResize)
    function attachSplitter(handleEl, opts) {
      if (!handleEl) return null;
      const cfg = opts && typeof opts === 'object' ? opts : {};
      const dir = cfg.direction === 'vertical' ? 'vertical' : 'horizontal';
      const targetEl = cfg.targetEl || handleEl.previousElementSibling || handleEl.nextElementSibling;
      const sizeEl = cfg.sizeEl || targetEl;
      if (!targetEl || !sizeEl) return null;

      const cssVar = cfg.cssVar ? String(cfg.cssVar) : '';
      const styleProp = cfg.styleProp || (dir === 'horizontal' ? 'width' : 'height');
      const invert = Boolean(cfg.invert);
      const storageKey = cfg.storageKey ? String(cfg.storageKey) : '';
      const onResize = typeof cfg.onResize === 'function' ? cfg.onResize : null;
      const onReset = typeof cfg.onReset === 'function' ? cfg.onReset : null;

      const readBound = (val, fallback) => {
        const n = typeof val === 'function' ? Number(val()) : Number(val);
        return Number.isFinite(n) ? n : fallback;
      };
      const getBounds = () => {
        const lo = Math.round(readBound(cfg.min, 120));
        const hi = Math.round(Math.max(lo, readBound(cfg.max, 960)));
        return { lo, hi };
      };
      const clampSize = (px) => {
        const { lo, hi } = getBounds();
        const num = Number(px);
        const safe = Number.isFinite(num) ? num : lo;
        return Math.round(Math.max(lo, Math.min(hi, safe)));
      };

      handleEl.classList.add('eds-splitter', dir === 'horizontal' ? 'eds-splitter-h' : 'eds-splitter-v');
      handleEl.setAttribute('role', 'separator');
      handleEl.setAttribute('aria-orientation', dir === 'horizontal' ? 'vertical' : 'horizontal');
      if (!handleEl.hasAttribute('tabindex')) handleEl.setAttribute('tabindex', '0');

      const existingLabel = (handleEl.getAttribute('aria-label') || '').trim();
      if (!existingLabel) {
        const optLabel = cfg.label != null ? String(cfg.label).trim() : '';
        const rawTitle = (handleEl.getAttribute('title') || '').trim();
        const cleanedTitle = rawTitle
          .replace(/[（(][^）)]*[）)]/g, '')
          .replace(/^拖动/, '')
          .trim();
        const resolvedLabel = optLabel || cleanedTitle || (dir === 'horizontal' ? '调整面板宽度' : '调整面板高度');
        handleEl.setAttribute('aria-label', resolvedLabel);
      }

      let rafId = 0;
      let lastAppliedSize = null;
      const notifyResize = (sz) => {
        if (!onResize) return;
        if (rafId) cancelAnimationFrame(rafId);
        rafId = requestAnimationFrame(() => {
          rafId = 0;
          onResize(sz);
        });
      };

      const getVisualSize = () => {
        const rect = sizeEl.getBoundingClientRect();
        return dir === 'horizontal' ? rect.width : rect.height;
      };
      // Layout CSS sizes are unscaled. Pointer coordinates and bounding boxes
      // include the workbench's UI scale (and any enclosing transforms).
      const getCurrentSize = () => (dir === 'horizontal' ? sizeEl.offsetWidth : sizeEl.offsetHeight) || getVisualSize();

      const getFallbackSize = () => {
        const { lo } = getBounds();
        if (cfg.defaultSize != null && Number.isFinite(Number(cfg.defaultSize))) {
          return clampSize(cfg.defaultSize);
        }
        return clampSize(lo);
      };

      const getEffectiveSize = () => {
        const cur = getCurrentSize();
        if (Number.isFinite(cur) && cur > 0) return clampSize(cur);
        if (lastAppliedSize != null) return clampSize(lastAppliedSize);
        return getFallbackSize();
      };

      const syncAria = (explicitSize) => {
        const { lo, hi } = getBounds();
        const raw = explicitSize != null && Number.isFinite(Number(explicitSize))
          ? Number(explicitSize)
          : getEffectiveSize();
        const now = Math.round(Math.max(lo, Math.min(hi, raw)));
        handleEl.setAttribute('aria-valuemin', String(lo));
        handleEl.setAttribute('aria-valuemax', String(hi));
        handleEl.setAttribute('aria-valuenow', String(now));
        return now;
      };

      const applySize = (px, persist) => {
        const clamped = clampSize(px);
        if (cssVar) {
          targetEl.style.setProperty(cssVar, clamped + 'px');
        } else {
          targetEl.style[styleProp] = clamped + 'px';
        }
        if (cfg.activeClass) targetEl.classList.add(cfg.activeClass);
        lastAppliedSize = clamped;
        syncAria(clamped);
        if (persist && storageKey) {
          try { localStorage.setItem(storageKey, String(clamped)); } catch (_) {}
        }
        notifyResize(clamped);
        return clamped;
      };

      const resetSize = () => {
        if (cssVar) {
          targetEl.style.removeProperty(cssVar);
        } else {
          targetEl.style[styleProp] = '';
        }
        if (cfg.activeClass) targetEl.classList.remove(cfg.activeClass);
        if (storageKey) {
          try { localStorage.removeItem(storageKey); } catch (_) {}
        }
        lastAppliedSize = null;
        syncAria();
        if (onReset) onReset();
        notifyResize(null);
      };

      // Restore persisted size on attach
      let restored = false;
      if (storageKey) {
        try {
          const saved = Number(localStorage.getItem(storageKey));
          if (Number.isFinite(saved) && saved > 0) {
            applySize(saved, false);
            restored = true;
          }
        } catch (_) {}
      }
      if (!restored) {
        syncAria();
      }

      let dragPointer = null;
      let dragScale = 1;
      let startPos = 0;
      let startSize = 0;
      let lastSize = null;
      const bodyCls = dir === 'horizontal' ? 'eds-resizing-h' : 'eds-resizing-v';

      const onPointerDown = (ev) => {
        if (ev.button !== 0 || ev.isPrimary === false || dragPointer != null) return;
        ev.preventDefault();
        dragPointer = ev.pointerId;
        startPos = dir === 'horizontal' ? ev.clientX : ev.clientY;
        startSize = getCurrentSize();
        dragScale = startSize > 0 ? getVisualSize() / startSize || 1 : 1;
        lastSize = null;
        handleEl.classList.add('is-dragging');
        document.body.classList.add(bodyCls);
        window.addEventListener('blur', endDrag);
        window.addEventListener('pointerup', endDrag, true);
        window.addEventListener('pointercancel', endDrag, true);
        if (typeof handleEl.setPointerCapture === 'function') {
          try { handleEl.setPointerCapture(ev.pointerId); } catch (_) {}
        }
      };

      const onPointerMove = (ev) => {
        if (dragPointer == null || ev.pointerId !== dragPointer) return;
        if (!(ev.buttons & 1)) return endDrag(ev);
        const pos = dir === 'horizontal' ? ev.clientX : ev.clientY;
        const delta = (pos - startPos) / dragScale * (invert ? -1 : 1);
        lastSize = applySize(startSize + delta, false);
      };

      const endDrag = (ev) => {
        if (dragPointer == null || (ev?.pointerId != null && ev.pointerId !== dragPointer)) return;
        const id = dragPointer;
        dragPointer = null;
        window.removeEventListener('blur', endDrag);
        window.removeEventListener('pointerup', endDrag, true);
        window.removeEventListener('pointercancel', endDrag, true);
        handleEl.classList.remove('is-dragging');
        document.body.classList.remove(bodyCls);
        if (handleEl.hasPointerCapture?.(id)) handleEl.releasePointerCapture(id);
        if (lastSize != null && storageKey) {
          try { localStorage.setItem(storageKey, String(lastSize)); } catch (_) {}
        }
      };

      const onDblClick = () => {
        if (cfg.defaultSize != null) applySize(cfg.defaultSize, true);
        else resetSize();
      };

      const onKeyDown = (ev) => {
        if (ev.key === 'Home') {
          ev.preventDefault();
          applySize(getBounds().lo, true);
          return;
        }
        if (ev.key === 'End') {
          ev.preventDefault();
          applySize(getBounds().hi, true);
          return;
        }
        if (ev.key === 'Enter') {
          ev.preventDefault();
          onDblClick();
          return;
        }
        const step = ev.shiftKey ? 40 : 16;
        let delta = 0;
        if (dir === 'horizontal') {
          if (ev.key === 'ArrowLeft') delta = invert ? step : -step;
          else if (ev.key === 'ArrowRight') delta = invert ? -step : step;
        } else {
          if (ev.key === 'ArrowUp') delta = invert ? step : -step;
          else if (ev.key === 'ArrowDown') delta = invert ? -step : step;
        }
        if (!delta) return;
        ev.preventDefault();
        applySize(getEffectiveSize() + delta, true);
      };

      handleEl.addEventListener('pointerdown', onPointerDown);
      handleEl.addEventListener('pointermove', onPointerMove);
      handleEl.addEventListener('lostpointercapture', endDrag);
      handleEl.addEventListener('dblclick', onDblClick);
      handleEl.addEventListener('keydown', onKeyDown);

      return {
        setSize: (px, persist) => applySize(px, Boolean(persist)),
        getSize: getCurrentSize,
        reset: resetSize,
        destroy: () => {
          endDrag();
          handleEl.removeEventListener('pointerdown', onPointerDown);
          handleEl.removeEventListener('pointermove', onPointerMove);
          handleEl.removeEventListener('lostpointercapture', endDrag);
          handleEl.removeEventListener('dblclick', onDblClick);
          handleEl.removeEventListener('keydown', onKeyDown);
        },
      };
    }

    // Canvas semantics helper (WCAG 2.2 SC 1.1.1 / SC 4.1.2)
    function attachCanvasSemantics(canvas, opts) {
      if (!canvas || typeof canvas.setAttribute !== 'function') return null;
      const cfg = opts && typeof opts === 'object' ? opts : {};
      const role = cfg.role != null ? String(cfg.role).trim() : 'img';
      if (role && (cfg.forceRole || !canvas.getAttribute('role'))) {
        canvas.setAttribute('role', role);
      }
      const existingLabel = (canvas.getAttribute('aria-label') || '').trim();
      if (cfg.forceLabel || !existingLabel) {
        const optLabel = cfg.label != null ? String(cfg.label).trim() : '';
        const titleLabel = (canvas.getAttribute('title') || '').trim();
        const fallbackLabel = optLabel || titleLabel || '交互画布';
        canvas.setAttribute('aria-label', fallbackLabel);
      }
      if (cfg.focusable === false) {
        if (cfg.removeTabindex && canvas.hasAttribute('tabindex')) {
          canvas.removeAttribute('tabindex');
        }
      } else if (cfg.tabindex != null) {
        canvas.setAttribute('tabindex', String(cfg.tabindex));
      } else if (!canvas.hasAttribute('tabindex')) {
        canvas.setAttribute('tabindex', '0');
      }
      return canvas;
    }

    // Toggle button state sync helper (WCAG 2.2 SC 4.1.2)
    function syncToggleButton(btn, pressed) {
      if (!btn || typeof btn.setAttribute !== 'function') return false;
      const isPressed = Boolean(pressed);
      if (btn.classList && typeof btn.classList.toggle === 'function') {
        btn.classList.toggle('active', isPressed);
      }
      btn.setAttribute('aria-pressed', isPressed ? 'true' : 'false');
      return isPressed;
    }

    // Accessible Horizontal Swipe Slider (WCAG 2.2 SC 2.1.1 / SC 2.5.7 / SC 4.1.2)
    function attachSwipeSlider(handleEl, opts) {
      if (!handleEl || typeof handleEl.setAttribute !== 'function') return null;
      const cfg = opts && typeof opts === 'object' ? opts : {};
      const min = Number.isFinite(Number(cfg.min)) ? Math.round(Number(cfg.min)) : 5;
      const max = Number.isFinite(Number(cfg.max)) ? Math.max(min, Math.round(Number(cfg.max))) : 95;
      const defaultValue = Number.isFinite(Number(cfg.defaultValue))
        ? Math.round(Math.max(min, Math.min(max, Number(cfg.defaultValue))))
        : Math.round((min + max) / 2);
      const step = Number.isFinite(Number(cfg.step)) && Number(cfg.step) > 0 ? Number(cfg.step) : 2;
      const coarseStep = Number.isFinite(Number(cfg.coarseStep)) && Number(cfg.coarseStep) > 0 ? Number(cfg.coarseStep) : 10;
      const pageStep = Number.isFinite(Number(cfg.pageStep)) && Number(cfg.pageStep) > 0 ? Number(cfg.pageStep) : 10;
      const buttonStep = Number.isFinite(Number(cfg.buttonStep)) && Number(cfg.buttonStep) > 0 ? Number(cfg.buttonStep) : 10;
      const trackEl = cfg.trackEl || handleEl.parentElement;
      const onChange = typeof cfg.onChange === 'function' ? cfg.onChange : null;
      const formatValueText = typeof cfg.formatValueText === 'function'
        ? cfg.formatValueText
        : (pct) => 'A ' + pct + '% / B ' + (100 - pct) + '%';

      const clampPct = (val) => {
        const num = Number(val);
        const safe = Number.isFinite(num) ? num : defaultValue;
        return Math.round(Math.max(min, Math.min(max, safe)));
      };

      handleEl.setAttribute('role', 'slider');
      handleEl.setAttribute('aria-orientation', 'horizontal');
      handleEl.setAttribute('aria-valuemin', String(min));
      handleEl.setAttribute('aria-valuemax', String(max));
      if (!handleEl.hasAttribute('tabindex')) handleEl.setAttribute('tabindex', '0');

      const existingLabel = (handleEl.getAttribute('aria-label') || '').trim();
      if (!existingLabel) {
        const optLabel = cfg.label != null ? String(cfg.label).trim() : '';
        const rawTitle = (handleEl.getAttribute('title') || '').trim();
        handleEl.setAttribute('aria-label', optLabel || rawTitle || '对比分割线位置');
      }

      let currentPct = clampPct(cfg.value != null ? cfg.value : defaultValue);

      const syncAria = (explicitPct) => {
        if (explicitPct != null && Number.isFinite(Number(explicitPct))) {
          currentPct = clampPct(explicitPct);
        }
        handleEl.setAttribute('aria-valuemin', String(min));
        handleEl.setAttribute('aria-valuemax', String(max));
        handleEl.setAttribute('aria-valuenow', String(currentPct));
        handleEl.setAttribute('aria-valuetext', String(formatValueText(currentPct)));
        return currentPct;
      };

      const applyValue = (nextPct, notify) => {
        const clamped = clampPct(nextPct);
        currentPct = clamped;
        syncAria(clamped);
        if (notify !== false && onChange) {
          onChange(clamped, clamped / 100);
        }
        return clamped;
      };

      syncAria(currentPct);

      let dragging = false;
      let dragPointerId = null;

      const updateFromClientX = (clientX) => {
        if (!trackEl || !Number.isFinite(clientX)) return;
        const rect = trackEl.getBoundingClientRect();
        const width = Math.max(rect.width, 1);
        const pct = ((clientX - rect.left) / width) * 100;
        applyValue(pct, true);
      };

      const onPointerDown = (ev) => {
        if (ev.button !== 0 || ev.isPrimary === false || dragging) return;
        ev.preventDefault();
        ev.stopPropagation();
        dragging = true;
        dragPointerId = ev.pointerId != null ? ev.pointerId : null;
        handleEl.classList.add('is-dragging');
        if (typeof handleEl.setPointerCapture === 'function' && dragPointerId != null) {
          try { handleEl.setPointerCapture(dragPointerId); } catch (_) {}
        }
        window.addEventListener('pointermove', onPointerMove);
        window.addEventListener('pointerup', endDrag, true);
        window.addEventListener('pointercancel', endDrag, true);
        window.addEventListener('blur', endDrag);
        updateFromClientX(ev.clientX);
      };

      const onPointerMove = (ev) => {
        if (!dragging) return;
        if (dragPointerId != null && ev.pointerId != null && ev.pointerId !== dragPointerId) return;
        if (typeof ev.buttons === 'number' && ev.buttons === 0) {
          endDrag(ev);
          return;
        }
        updateFromClientX(ev.clientX);
      };

      const endDrag = (ev) => {
        if (!dragging) return;
        if (dragPointerId != null && ev && ev.pointerId != null && ev.pointerId !== dragPointerId) return;
        const id = dragPointerId;
        dragging = false;
        dragPointerId = null;
        handleEl.classList.remove('is-dragging');
        window.removeEventListener('pointermove', onPointerMove);
        window.removeEventListener('pointerup', endDrag, true);
        window.removeEventListener('pointercancel', endDrag, true);
        window.removeEventListener('blur', endDrag);
        if (id != null && handleEl.hasPointerCapture?.(id)) {
          try { handleEl.releasePointerCapture(id); } catch (_) {}
        }
      };

      const onKeyDown = (ev) => {
        if (ev.defaultPrevented || ev.isComposing || ev.ctrlKey || ev.metaKey || ev.altKey) return;
        let next = null;
        if (ev.key === 'ArrowLeft') {
          next = currentPct - (ev.shiftKey ? coarseStep : step);
        } else if (ev.key === 'ArrowRight') {
          next = currentPct + (ev.shiftKey ? coarseStep : step);
        } else if (ev.key === 'PageDown') {
          next = currentPct - pageStep;
        } else if (ev.key === 'PageUp') {
          next = currentPct + pageStep;
        } else if (ev.key === 'Home') {
          next = min;
        } else if (ev.key === 'End') {
          next = max;
        } else if (ev.key === 'Enter') {
          next = defaultValue;
        }
        if (next === null) return;
        ev.preventDefault();
        ev.stopPropagation();
        applyValue(next, true);
      };

      const stepLeftBtn = cfg.stepLeftBtn || null;
      const centerBtn = cfg.centerBtn || null;
      const stepRightBtn = cfg.stepRightBtn || null;
      const onStepLeft = () => applyValue(currentPct - buttonStep, true);
      const onCenter = () => applyValue(defaultValue, true);
      const onStepRight = () => applyValue(currentPct + buttonStep, true);

      handleEl.addEventListener('pointerdown', onPointerDown);
      handleEl.addEventListener('lostpointercapture', endDrag);
      handleEl.addEventListener('keydown', onKeyDown);
      if (stepLeftBtn) stepLeftBtn.addEventListener('click', onStepLeft);
      if (centerBtn) centerBtn.addEventListener('click', onCenter);
      if (stepRightBtn) stepRightBtn.addEventListener('click', onStepRight);

      return {
        setValue: (pct, notify) => applyValue(pct, notify),
        getValue: () => currentPct,
        syncAria,
        destroy: () => {
          endDrag();
          handleEl.removeEventListener('pointerdown', onPointerDown);
          handleEl.removeEventListener('lostpointercapture', endDrag);
          handleEl.removeEventListener('keydown', onKeyDown);
          if (stepLeftBtn) stepLeftBtn.removeEventListener('click', onStepLeft);
          if (centerBtn) centerBtn.removeEventListener('click', onCenter);
          if (stepRightBtn) stepRightBtn.removeEventListener('click', onStepRight);
        },
      };
    }

    // Auto-wire Main Shell #edsInspector left-edge resizable splitter
    function initShellInspectorSplitter() {
      const inspector = document.getElementById('edsInspector');
      if (!inspector || !inspector.parentElement) return;
      if (document.getElementById('edsInspectorSplitter')) return;
      const handle = document.createElement('div');
      handle.id = 'edsInspectorSplitter';
      handle.className = 'eds-splitter eds-splitter-h eds-inspector-splitter';
      handle.title = '拖动调整检查器宽度（双击恢复默认）';
      handle.setAttribute('aria-label', '调整检查器宽度');
      inspector.parentElement.insertBefore(handle, inspector);
      attachSplitter(handle, {
        direction: 'horizontal',
        targetEl: inspector,
        cssVar: '--inspector-w-custom',
        label: '调整检查器宽度',
        invert: true,
        min: 220,
        max: () => Math.max(320, Math.floor(window.innerWidth * 0.55)),
        storageKey: 'eds.split.inspector',
        onResize: () => {
          if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
        },
      });
    }

    try {
      if (typeof document !== 'undefined' && document) {
        if (document.readyState === 'loading') {
          document.addEventListener('DOMContentLoaded', initShellInspectorSplitter, { once: true });
        } else {
          initShellInspectorSplitter();
        }
      }
    } catch (_e) {
      // Ignore TDZ / non-DOM harness environments where document is initialized later
    }

    // Delegate to the result region so appended pages and replaced tables
    // share the same readout without registering a listener on every row.
    // Mount on document.body outside #edsApp's CSS transform so fixed viewport
    // coordinates stay aligned with item bounding rects at any UI scale.
    const RESULT_HOVER_TIP_ID = 'edsResultHoverTip';
    const RESULT_HOVER_HIDE_DELAY_MS = 200;
    const RESULT_HOVER_ITEM_SELECTOR = 'tbody tr, .si-mixed-item, .eds-metric-atom, .si-tap-chip';
    const RESULT_HOVER_EXCLUDE_SELECTOR = 'button, input, select, a, summary, [contenteditable], [data-term]';
    let activeResultHoverHide = null;

    function hideResultHover() {
      const fn = activeResultHoverHide;
      activeResultHoverHide = null;
      if (typeof fn === 'function') fn();
    }

    function addDescribedBy(el, id) {
      if (!el || !id) return;
      const cur = (el.getAttribute('aria-describedby') || '').trim();
      const tokens = cur ? cur.split(/\s+/) : [];
      if (!tokens.includes(id)) {
        tokens.push(id);
        el.setAttribute('aria-describedby', tokens.join(' '));
      }
    }

    function removeDescribedBy(el, id) {
      if (!el || !id) return;
      const cur = (el.getAttribute('aria-describedby') || '').trim();
      if (!cur) return;
      const next = cur.split(/\s+/).filter(token => token && token !== id);
      if (next.length) el.setAttribute('aria-describedby', next.join(' '));
      else el.removeAttribute('aria-describedby');
    }

    try {
      if (typeof document !== 'undefined' && document && typeof document.addEventListener === 'function') {
        document.addEventListener('keydown', event => {
          if (event.key === 'Escape') hideResultHover();
        }, true);
      }
      if (typeof window !== 'undefined' && window && typeof window.addEventListener === 'function') {
        window.addEventListener('blur', hideResultHover);
        window.addEventListener('resize', hideResultHover);
      }
      if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
        Bus.on('ui:scale', hideResultHover);
      }
    } catch (_eHoverGlobal) {
      // Ignore non-DOM harness environments where document/window/Bus are unavailable
    }

    function bindResultHover(root) {
      if (!root?.addEventListener || root.closest('[data-result-hover]')) return;
      root.dataset.resultHover = '1';
      let active = null;
      let tip = null;
      let hideTimer = null;
      let pointerOverTip = false;

      const clearHideTimer = () => {
        if (hideTimer != null) {
          clearTimeout(hideTimer);
          hideTimer = null;
        }
      };

      const isTriggerFocused = () => Boolean(
        active &&
        typeof document !== 'undefined' &&
        document.activeElement &&
        (document.activeElement === active || active.contains(document.activeElement)) &&
        !document.activeElement.closest?.(RESULT_HOVER_EXCLUDE_SELECTOR)
      );

      const hide = () => {
        clearHideTimer();
        pointerOverTip = false;
        if (activeResultHoverHide === hide) activeResultHoverHide = null;
        if (active) {
          removeDescribedBy(active, RESULT_HOVER_TIP_ID);
          active = null;
        }
        tip?.remove();
        tip = null;
      };

      const scheduleHide = () => {
        clearHideTimer();
        hideTimer = setTimeout(() => {
          hideTimer = null;
          if (pointerOverTip || isTriggerFocused()) return;
          hide();
        }, RESULT_HOVER_HIDE_DELAY_MS);
      };

      const positionTip = (item, el) => {
        const rect = item.getBoundingClientRect();
        const vw = typeof window !== 'undefined' ? window.innerWidth : 0;
        const vh = typeof window !== 'undefined' ? window.innerHeight : 0;
        const width = el.offsetWidth || 0;
        const height = el.offsetHeight || 0;
        const x = (rect.left + rect.right - width) / 2;
        const above = rect.top - height - 8;
        const below = rect.bottom + 8;
        const y = above >= 8 && below + height + 8 > vh ? above : below;
        const maxLeft = Math.max(8, vw - width - 8);
        const maxTop = Math.max(8, vh - height - 8);
        el.style.left = Math.max(8, Math.min(x, maxLeft)) + 'px';
        el.style.top = Math.max(8, Math.min(y, maxTop)) + 'px';
      };

      const show = item => {
        hideResultHover();
        hide();
        const lines = [];
        const lane = item.closest('.si-lane-card')?.querySelector('.si-lane-title');
        if (lane) lines.push(lane.textContent);
        if (item.cells) {
          const heads = item.closest('table')?.tHead?.rows[0]?.cells;
          for (const cell of item.cells) {
            const label = (heads?.[cell.cellIndex]?.innerText ?? heads?.[cell.cellIndex]?.textContent ?? '').trim();
            if (label === '操作' || cell.querySelector('input,select')) continue;
            const value = (cell.innerText ?? cell.textContent ?? '').trim().split(/\n+/).filter(v => !['定位','修复…','为什么','先试算'].includes(v)).join(' · ');
            if (value) lines.push((label ? label + '  ' : '') + value);
          }
        } else {
          lines.push((item.innerText ?? item.textContent ?? '').trim().replace(/\n+/g, ' '));
        }
        if (item.dataset.params) lines.push(item.dataset.params);
        if (!lines.length) return;
        active = item;
        tip = document.createElement('div');
        tip.id = RESULT_HOVER_TIP_ID;
        tip.className = 'eds-mc-tooltip eds-result-hover';
        tip.setAttribute('role', 'tooltip');
        tip.textContent = lines.join('\n');
        tip.addEventListener('pointerenter', () => {
          pointerOverTip = true;
          clearHideTimer();
        });
        tip.addEventListener('pointerleave', () => {
          pointerOverTip = false;
          scheduleHide();
        });
        (document.body || root).appendChild(tip);
        addDescribedBy(active, RESULT_HOVER_TIP_ID);
        activeResultHoverHide = hide;
        positionTip(item, tip);
      };

      const handlePointer = event => {
        const target = event.target;
        if (target?.closest?.(RESULT_HOVER_EXCLUDE_SELECTOR)) {
          hide();
          return;
        }
        const item = target?.closest?.(RESULT_HOVER_ITEM_SELECTOR);
        if (!item) {
          if (active) scheduleHide();
          return;
        }
        if (item === active && tip?.isConnected) {
          clearHideTimer();
          return;
        }
        show(item);
      };

      root.addEventListener('pointerover', handlePointer);
      root.addEventListener('pointermove', handlePointer);
      root.addEventListener('pointerout', event => {
        if (!active) return;
        const related = event.relatedTarget;
        if (related && (active.contains(related) || tip?.contains(related))) return;
        scheduleHide();
      });
      root.addEventListener('pointerleave', () => {
        if (active) scheduleHide();
      });
      root.addEventListener('focusin', event => {
        const target = event.target;
        if (target?.closest?.(RESULT_HOVER_EXCLUDE_SELECTOR)) {
          hide();
          return;
        }
        const item = target?.closest?.(RESULT_HOVER_ITEM_SELECTOR);
        if (!item) return;
        if (item === active && tip?.isConnected) {
          clearHideTimer();
          return;
        }
        show(item);
      });
      root.addEventListener('focusout', event => {
        if (!active) return;
        const next = event.relatedTarget;
        if (next && active.contains(next) && !next.closest?.(RESULT_HOVER_EXCLUDE_SELECTOR)) return;
        if (pointerOverTip || active.matches?.(':hover')) return;
        hide();
      });
      root.addEventListener('pointerdown', hide);
      root.addEventListener('scroll', hide, true);
      root.addEventListener('keydown', event => {
        if (event.key === 'Escape') hide();
      });
    }

    const activeAsyncActions = new Set();

    function isAsyncActionBusy(key) {
      return activeAsyncActions.has(String(key || ''));
    }

    /**
     * Run an async UI action guarded by a string key to prevent overlapping executions.
     * Automatically manages disabled state, aria-busy, optional busyLabel, and status text.
     * @param {string} key
     * @param {() => Promise<any>} task
     * @param {{
     *   button?: HTMLButtonElement | HTMLElement | null,
     *   buttons?: Array<HTMLButtonElement | HTMLElement | null>,
     *   busyLabel?: string,
     *   statusEl?: HTMLElement | null,
     *   setStatus?: (text: string, tone?: string) => void,
     *   busyStatus?: string,
     *   busyStatusTone?: string,
     *   onBusyChange?: (busy: boolean) => void,
     *   onError?: (err: unknown) => void,
     * }} [opts]
     */
    async function runAsyncAction(key, task, opts) {
      const k = String(key || '');
      if (!k || typeof task !== 'function' || activeAsyncActions.has(k)) {
        return undefined;
      }
      const cfg = opts && typeof opts === 'object' ? opts : {};
      const primaryBtn = cfg.button || null;
      const btnSet = new Set();
      if (primaryBtn) btnSet.add(primaryBtn);
      if (Array.isArray(cfg.buttons)) {
        for (const el of cfg.buttons) {
          if (el) btnSet.add(el);
        }
      }
      const snapshots = [];
      for (const el of btnSet) {
        const isDisabledProp = 'disabled' in el;
        snapshots.push({
          el,
          isDisabledProp,
          wasDisabled: isDisabledProp ? Boolean(/** @type {HTMLButtonElement} */ (el).disabled) : false,
          prevText: el.textContent,
        });
      }

      activeAsyncActions.add(k);
      try {
        for (const snap of snapshots) {
          if (snap.isDisabledProp) {
            /** @type {HTMLButtonElement} */ (snap.el).disabled = true;
          }
          if (typeof snap.el.setAttribute === 'function') {
            snap.el.setAttribute('aria-busy', 'true');
          }
        }
        if (primaryBtn && cfg.busyLabel != null && String(cfg.busyLabel)) {
          primaryBtn.textContent = String(cfg.busyLabel);
        }
        if (cfg.busyStatus) {
          if (typeof cfg.setStatus === 'function') {
            cfg.setStatus(String(cfg.busyStatus), cfg.busyStatusTone || '');
          } else if (cfg.statusEl) {
            cfg.statusEl.hidden = false;
            cfg.statusEl.textContent = String(cfg.busyStatus);
          }
        }
        if (typeof cfg.onBusyChange === 'function') {
          cfg.onBusyChange(true);
        }
        return await task();
      } catch (err) {
        if (typeof cfg.onError === 'function') {
          cfg.onError(err);
          return undefined;
        }
        throw err;
      } finally {
        activeAsyncActions.delete(k);
        for (const snap of snapshots) {
          if (snap.isDisabledProp) {
            /** @type {HTMLButtonElement} */ (snap.el).disabled = snap.wasDisabled;
          }
          if (typeof snap.el.removeAttribute === 'function') {
            snap.el.removeAttribute('aria-busy');
          }
          if (primaryBtn && snap.el === primaryBtn && cfg.busyLabel != null && String(cfg.busyLabel)) {
            snap.el.textContent = snap.prevText;
          }
        }
        if (typeof cfg.onBusyChange === 'function') {
          cfg.onBusyChange(false);
        }
      }
    }

    const TABLIST_CONTROLLERS = new WeakMap();

    /**
     * Attach accessible tablist keyboard navigation (Arrow, Home, End),
     * aria-selected state, and roving tabindex to a role="tablist" container.
     * Safe to call multiple times on the same element.
     *
     * @param {Element|null|undefined} tablistEl
     * @param {{
     *   tabSelector?: string,
     *   orientation?: 'horizontal' | 'vertical',
     *   activeClass?: string,
     *   isSelected?: (tab: HTMLElement) => boolean,
     *   onSelect?: (tab: HTMLElement, ev: Event) => void,
     *   activateOnFocus?: boolean,
     * }} [opts]
     */
    function attachTablist(tablistEl, opts) {
      if (!tablistEl || typeof tablistEl.querySelectorAll !== 'function') {
        return { sync() {}, activate() {}, destroy() {} };
      }
      const prev = TABLIST_CONTROLLERS.get(tablistEl);
      if (prev) prev.destroy();

      const cfg = opts && typeof opts === 'object' ? opts : {};
      const tabSelector = cfg.tabSelector || '[role="tab"]';
      const activeClass = cfg.activeClass === undefined ? 'active' : String(cfg.activeClass || '');
      const activateOnFocus = cfg.activateOnFocus !== false;

      const getOrientation = () => {
        if (cfg.orientation === 'vertical' || cfg.orientation === 'horizontal') return cfg.orientation;
        return tablistEl.getAttribute('aria-orientation') === 'vertical' ? 'vertical' : 'horizontal';
      };

      const getAllTabs = () => /** @type {HTMLElement[]} */ (
        Array.from(tablistEl.querySelectorAll(tabSelector))
      );

      const isEnabledTab = (tab) => {
        if (!tab || tab.hidden) return false;
        if ('disabled' in tab && /** @type {HTMLButtonElement} */ (tab).disabled) return false;
        if (tab.getAttribute('aria-disabled') === 'true') return false;
        return true;
      };

      const defaultIsSelected = (tab) => (
        tab.getAttribute('aria-selected') === 'true'
        || (Boolean(activeClass) && tab.classList.contains(activeClass))
      );

      const sync = (activeTarget) => {
        const tabs = getAllTabs();
        if (!tabs.length) return null;
        let selected = null;
        if (activeTarget && typeof activeTarget === 'object' && 'nodeType' in activeTarget) {
          selected = tabs.find((t) => t === activeTarget) || null;
        } else if (typeof activeTarget === 'function') {
          selected = tabs.find((t) => Boolean(activeTarget(t))) || null;
        } else {
          const check = typeof cfg.isSelected === 'function' ? cfg.isSelected : defaultIsSelected;
          selected = tabs.find((t) => check(t)) || null;
        }
        if (!selected || !isEnabledTab(selected)) {
          selected = tabs.find(isEnabledTab) || tabs[0];
        }
        tabs.forEach((tab) => {
          const isAct = tab === selected;
          if (tab.getAttribute('role') !== 'tab') tab.setAttribute('role', 'tab');
          tab.setAttribute('aria-selected', isAct ? 'true' : 'false');
          tab.setAttribute('tabindex', isAct ? '0' : '-1');
          if (activeClass) tab.classList.toggle(activeClass, isAct);
        });
        return selected;
      };

      const activate = (tab, ev) => {
        if (!tab || !isEnabledTab(tab)) return;
        sync(tab);
        if (typeof tab.focus === 'function') tab.focus();
        if (activateOnFocus) {
          if (typeof cfg.onSelect === 'function') {
            cfg.onSelect(tab, ev);
          } else if (typeof tab.click === 'function') {
            tab.click();
          }
        }
      };

      const onKeyDown = (ev) => {
        if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
        const target = ev.target && typeof ev.target.closest === 'function'
          ? /** @type {HTMLElement|null} */ (ev.target.closest(tabSelector))
          : null;
        if (!target || !tablistEl.contains(target)) return;

        const enabledTabs = getAllTabs().filter(isEnabledTab);
        if (enabledTabs.length < 2) return;
        const idx = enabledTabs.indexOf(target);
        if (idx < 0) return;

        const vertical = getOrientation() === 'vertical';
        let nextIdx = -1;
        if (ev.key === 'Home') {
          nextIdx = 0;
        } else if (ev.key === 'End') {
          nextIdx = enabledTabs.length - 1;
        } else if ((!vertical && ev.key === 'ArrowRight') || (vertical && ev.key === 'ArrowDown')) {
          nextIdx = (idx + 1) % enabledTabs.length;
        } else if ((!vertical && ev.key === 'ArrowLeft') || (vertical && ev.key === 'ArrowUp')) {
          nextIdx = (idx - 1 + enabledTabs.length) % enabledTabs.length;
        }
        if (nextIdx < 0) return;

        ev.preventDefault();
        activate(enabledTabs[nextIdx], ev);
      };

      tablistEl.addEventListener('keydown', onKeyDown);
      sync();

      const controller = {
        sync,
        activate,
        destroy() {
          tablistEl.removeEventListener('keydown', onKeyDown);
          if (TABLIST_CONTROLLERS.get(tablistEl) === controller) {
            TABLIST_CONTROLLERS.delete(tablistEl);
          }
        },
      };
      TABLIST_CONTROLLERS.set(tablistEl, controller);
      return controller;
    }

    let formFieldUid = 0;

    function renderHtmlAttrs(attrs) {
      if (!attrs || typeof attrs !== 'object') return '';
      let out = '';
      for (const [key, val] of Object.entries(attrs)) {
        if (val === undefined || val === null || val === false) continue;
        if (val === true) {
          out += ' ' + key;
        } else {
          out += ' ' + key + '="' + escapeHtml(String(val)) + '"';
        }
      }
      return out;
    }

    function renderFormControlElement(opts, extraAttrs) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const tag = o.tag === 'select' || o.tag === 'textarea' ? o.tag : 'input';
      const attrs = Object.assign({}, o.attrs || {}, extraAttrs || {});
      if (o.id != null && String(o.id).trim() !== '') attrs.id = String(o.id).trim();
      if (tag === 'input' && attrs.type == null) attrs.type = o.type || 'text';
      if (o.className) attrs.class = o.className;
      if (o.placeholder != null && o.placeholder !== '') attrs.placeholder = o.placeholder;
      if (o.step != null && o.step !== '') attrs.step = o.step;
      if (o.min != null && o.min !== '') attrs.min = o.min;
      if (o.max != null && o.max !== '') attrs.max = o.max;
      if (o.list != null && o.list !== '') attrs.list = o.list;
      if (o.style != null && o.style !== '') attrs.style = o.style;
      if (o.title != null && o.title !== '') attrs.title = o.title;
      if (o.disabled) attrs.disabled = true;
      if (o.required) attrs.required = true;
      if (o.spellcheck != null) attrs.spellcheck = String(o.spellcheck);
      if (tag === 'input' && o.value !== undefined && o.value !== null) {
        attrs.value = String(o.value);
      }
      const attrStr = renderHtmlAttrs(attrs);
      if (tag === 'select') {
        return '<select' + attrStr + '>' + (o.optionsHtml || '') + '</select>';
      }
      if (tag === 'textarea') {
        const body = o.content != null ? escapeHtml(String(o.content)) : (o.value != null ? escapeHtml(String(o.value)) : '');
        return '<textarea' + attrStr + '>' + body + '</textarea>';
      }
      return '<input' + attrStr + ' />';
    }

    // FormField: enforces explicit accessible labeling via <label for> (H44), aria-label (ARIA14), or aria-labelledby (ARIA16).
    function FormField(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const label = typeof o.label === 'string' ? o.label.trim() : '';
      const labelledBy = typeof o.labelledBy === 'string' ? o.labelledBy.trim() : '';
      if (!label && !labelledBy) {
        throw new Error('EDS.FormField requires a non-empty label or labelledBy');
      }
      const mode = o.mode || (labelledBy ? 'labelledby' : 'label');
      const suffixHtml = o.suffixHtml || '';
      if (mode === 'aria') {
        const ctrl = o.controlHtml != null
          ? o.controlHtml
          : renderFormControlElement(o, { 'aria-label': label });
        return ctrl + suffixHtml;
      }
      if (mode === 'labelledby') {
        const ctrl = o.controlHtml != null
          ? o.controlHtml
          : renderFormControlElement(o, { 'aria-labelledby': labelledBy });
        return ctrl + suffixHtml;
      }
      const fieldId = (o.id != null && String(o.id).trim() !== '')
        ? String(o.id).trim()
        : ('eds-field-' + (++formFieldUid));
      const labelClasses = [];
      if (o.srOnly) labelClasses.push('sr-only');
      if (o.labelClass) labelClasses.push(String(o.labelClass).trim());
      const clsAttr = labelClasses.length ? ' class="' + escapeHtml(labelClasses.join(' ')) + '"' : '';
      const titleAttr = o.labelTitle ? ' title="' + escapeHtml(String(o.labelTitle)) + '"' : '';
      const labelHtml = '<label' + clsAttr + ' for="' + escapeHtml(fieldId) + '"' + titleAttr + '>' + escapeHtml(label) + '</label>';
      const ctrl = o.controlHtml != null
        ? o.controlHtml
        : renderFormControlElement(Object.assign({}, o, { id: fieldId }));
      const inner = labelHtml + ctrl + suffixHtml;
      if (o.wrapperClass) {
        const wTag = o.wrapperTag || 'span';
        return '<' + wTag + ' class="' + escapeHtml(o.wrapperClass) + '">' + inner + '</' + wTag + '>';
      }
      return inner;
    }

    // TableControl: accessible form control for table cells using row/column context (ARIA14) or aria-labelledby (ARIA16).
    function TableControl(opts) {
      const o = opts && typeof opts === 'object' ? opts : {};
      const explicitLabel = typeof o.label === 'string' ? o.label.trim() : '';
      const rowLabel = typeof o.rowLabel === 'string' ? o.rowLabel.trim() : '';
      const colLabel = typeof o.colLabel === 'string' ? o.colLabel.trim() : '';
      const labelledBy = typeof o.labelledBy === 'string' ? o.labelledBy.trim() : '';
      const computedLabel = explicitLabel || [rowLabel, colLabel].filter(Boolean).join(' - ');
      if (!computedLabel && !labelledBy) {
        throw new Error('EDS.TableControl requires a non-empty label, rowLabel/colLabel, or labelledBy');
      }
      const ariaAttrs = labelledBy
        ? { 'aria-labelledby': labelledBy }
        : { 'aria-label': computedLabel };
      return renderFormControlElement(o, ariaAttrs) + (o.suffixHtml || '');
    }

    const INTERACTIVE_DESCENDANT_SELECTOR = 'button, a, input, select, textarea, summary, details, [contenteditable]';

    function bindKeyboardRow(el, onActivate, opts) {
      if (!el || typeof el.addEventListener !== 'function' || typeof onActivate !== 'function') return;
      const o = opts && typeof opts === 'object' ? opts : {};
      const ignoreSelector = o.ignoreSelector || INTERACTIVE_DESCENDANT_SELECTOR;
      if (!el.hasAttribute('tabindex')) {
        el.setAttribute('tabindex', '0');
      }
      if (o.selected != null) {
        el.setAttribute('aria-selected', String(Boolean(o.selected)));
      }
      const isIgnoredTarget = (target) => {
        if (!target || target === el || typeof target.closest !== 'function') return false;
        const hit = target.closest(ignoreSelector);
        return Boolean(hit && hit !== el && el.contains(hit));
      };
      const updateSelection = () => {
        if (o.selectGroup) {
          const peers = typeof o.selectGroup === 'function'
            ? o.selectGroup(el)
            : (typeof o.selectGroup === 'string' && el.parentElement
                ? el.parentElement.querySelectorAll(o.selectGroup)
                : o.selectGroup);
          if (peers && typeof peers.forEach === 'function') {
            peers.forEach((peer) => peer.setAttribute('aria-selected', String(peer === el)));
            return;
          }
        }
        if (o.updateAriaSelected !== false) {
          el.setAttribute('aria-selected', 'true');
        }
      };
      const trigger = (ev) => {
        updateSelection();
        onActivate(ev, el);
      };
      if (o.bindClick !== false) {
        el.addEventListener('click', (ev) => {
          if (isIgnoredTarget(ev.target)) return;
          trigger(ev);
        });
      }
      el.addEventListener('keydown', (ev) => {
        if (ev.key !== 'Enter' && ev.key !== ' ') return;
        if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.defaultPrevented) return;
        if (isIgnoredTarget(ev.target)) return;
        ev.preventDefault();
        ev.stopPropagation();
        if (!ev.repeat) trigger(ev);
      });
    }

    return {
      reading, currentScale, currents, frequency, scaleSeries, inductance,
      bindResultHover,
      hideResultHover,
      FormField,
      TableControl,
      bindKeyboardRow,
      MetricAtom,
      VerdictBadge,
      StageCard,
      TrendChart,
      ChangeChip,
      RoleBadge,
      QualityDelta,
      EmptyState,
      isOfflineDemoMode,
      OfflineDemoGuard,
      bindOfflineDemoGuard,
      BoardLoadActions,
      bindBoardLoadActions,
      syncBoardLoadActions,
      ErrorState,
      ComputeLoader,
      TechDetails,
      InspectorSection,
      mountPrimaryAction,
      attachSplitter,
      attachCanvasSemantics,
      attachSwipeSlider,
      syncToggleButton,
      isAsyncActionBusy,
      runAsyncAction,
      attachTablist,
      formatDuration,
      formatRelativeTime,
      formatOwnerShort,
      formatSourceChip,
      formatRevisionChip,
      formatConditionsChip,
      openConnectWizard: () => {
        if (typeof openConnectDrawer === 'function') openConnectDrawer();
      },
    };
  })();
