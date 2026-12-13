  // ===== Sign-off Workspace (owned by @signoff) =====
  // Implements EDS §4.4 graded verdicts, StageCards S0-S5, blockers-first findings with
  // blocking-reason labels & deep links to 审查 / 物理, MetricAtom Inspector, PrimaryAction
  // state machine (运行签核 -> 定位首个阻断项 -> 导出签核报告), and secondary menu for CI templates.
  (() => {
    const STAGE_LABELS = {
      'S0:integrity': '完整性校验',
      'S1:bom_netlist': 'BOM 与网表',
      'S2:semantic_diff': '语义 Diff',
      'S3:physics': '物理签核',
      'S4:constraints': '约束即代码',
      'S5:native_drc': '原生 DRC',
    };

    const STAGE_SHORT_TITLES = {
      'S0:integrity': 'S0 完整性',
      'S1:bom_netlist': 'S1 BOM/网表',
      'S2:semantic_diff': 'S2 语义 Diff',
      'S3:physics': 'S3 物理签核',
      'S4:constraints': 'S4 约束即代码',
      'S5:native_drc': 'S5 原生 DRC',
    };

    const TARGET_OPTIONS = Object.entries(CHECK_TARGET_LABELS).map(([value, label]) => ({ value, label }));

    function findingRuleName(f) {
      const rule = AppStore.getRuleSpec(f.rule_id);
      return f.rule_name || (rule && rule.name) || '签核检查项';
    }

    const INTEGRITY_GATES = {
      GATE_MIN_PDN_WORST_Z_MARGIN_DB: {key:'pdn_worst_z_margin_db',label:'阻抗最小裕量',unit:'dB',digits:3,kind:'absolute'},
      GATE_MAX_PDN_TRANSIENT_UNDERSHOOT_MV: {key:'pdn_transient_undershoot_mv',label:'阶跃最大跌落',unit:'mV',digits:3,kind:'absolute'},
      GATE_MIN_SWITCHER_VICTIM_MARGIN_PCT: {key:'switcher_victim_margin_pct',label:'串扰最小裕量',unit:'%',digits:3,kind:'absolute'},
      GATE_MIN_TOLERANCE_STACK_WORST_MARGIN_MV: {key:'tolerance_stack_worst_margin_mv',label:'容差最小裕量',unit:'mV',digits:3,kind:'absolute'},
    };
    function integrityMetrics(metrics, provenance, compact) {
      return Object.values(INTEGRITY_GATES).filter(s=>edsNum(metrics[s.key])!=null)
        .map(s=>EDS.MetricAtom({...s,metricKey:s.key,value:metrics[s.key],provenance,compact}));
    }
    const RULE_METRIC_MAP = {
      ...INTEGRITY_GATES,
      GATE_MAX_IR_DROP_MV: { key: 'worst_ir_drop_mv', label: '最大压降', unit: 'mV', digits: 2, kind: 'absolute' },
      GATE_MAX_TEMP_RISE_C: { key: 'worst_temp_rise_c', label: '最大温升 ΔT', unit: 'K', digits: 2, kind: 'delta' },
      PHY_TEMP_MAX: { key: 'worst_peak_temp_c', label: '最高温度 Tmax', unit: '°C', digits: 1, kind: 'absolute' },
      PHY_CURRENT_DENSITY: { key: 'peak_j_a_per_mm2', label: '峰值电流密度', unit: 'A/mm²', digits: 2, kind: 'absolute' },
      GATE_MAX_IMPEDANCE_VIOLATIONS: { key: 'impedance_violations', label: '阻抗违例', unit: '项', digits: 0, kind: 'absolute' },
      GATE_IR_DROP_REGRESSION_MV: { key: 'worst_ir_drop_mv', label: '压降回归量', unit: 'mV', digits: 2, kind: 'delta' },
      GATE_IR_DROP_REGRESSION_PCT: { key: null, label: '压降回归率', unit: '%', digits: 2, kind: 'delta' },
      GATE_RETURN_SPLIT_INCREASE: { key: 'return_path_delta', label: '跨分割增量', unit: '处', digits: 0, kind: 'delta' },
      GATE_MAX_CRITICAL_ECN: { key: 'critical_ecn', label: '高危变更', unit: '项', digits: 0, kind: 'absolute' },
      GATE_MAX_HIGH_ECN: { key: 'high_ecn', label: '高风险变更', unit: '项', digits: 0, kind: 'absolute' },
      CONSTRAINT_MIN_TRACE_WIDTH: { key: null, label: '实测线宽', unit: 'mm', digits: 3, kind: 'absolute' },
      CONSTRAINT_EDGE_CLEARANCE: { key: null, label: '实测间距', unit: 'mm', digits: 3, kind: 'absolute' },
      CONSTRAINT_BOARD_SIZE_WIDTH: { key: null, label: '板宽', unit: 'mm', digits: 2, kind: 'absolute' },
      CONSTRAINT_BOARD_SIZE_HEIGHT: { key: null, label: '板高', unit: 'mm', digits: 2, kind: 'absolute' },
      CONSTRAINT_MIN_VIA_COUNT: { key: null, label: '网络过孔数', unit: '个', digits: 0, kind: 'absolute' },
    };

    const ui = {
      stageFilter: null, // null = all stages, or stage id e.g. 'S3:physics'
      menuOpen: false,
      lastReportRef: null,
    };

    // Default demo target to tapeout-signoff so S0-S5 (incl. optional S5 native DRC) run together
    if (!state.vcs.ciTarget || state.vcs.ciTarget === 'pr-fast') {
      state.vcs.ciTarget = 'tapeout-signoff';
    }

    function stageDisplayName(stageOrId) {
      if (!stageOrId) return '未知阶段';
      if (typeof stageOrId === 'string') {
        return STAGE_SHORT_TITLES[stageOrId] || stageOrId;
      }
      const id = String(stageOrId.id || stageOrId.stage_id || '');
      return STAGE_SHORT_TITLES[id] || stageOrId.label_zh || stageOrId.name || id || '阶段';
    }

    function stageCardName(stage) {
      const id = String((stage && (stage.id || stage.stage_id)) || '');
      return STAGE_LABELS[id] || (stage && (stage.label_zh || stage.name)) || id || '阶段';
    }

    function stageShortCode(stageOrId) {
      const raw = typeof stageOrId === 'string'
        ? stageOrId
        : String((stageOrId && (stageOrId.id || stageOrId.stage_id || stageOrId.name)) || '');
      const idx = raw.indexOf(':');
      return idx > 0 ? raw.slice(0, idx) : raw;
    }

    function deriveSignoffInfo(report) {
      if (!report || typeof report !== 'object') return null;
      const stages = Array.isArray(report.stages) ? report.stages : [];
      const active = Array.isArray(report.findings) ? report.findings : [];
      const waived = Array.isArray(report.waived_findings) ? report.waived_findings : [];
      const raw = report.signoff && typeof report.signoff === 'object' ? report.signoff : null;

      const executedStages = stages.filter((s) =>
        s && (s.executed !== undefined ? Boolean(s.executed) : String(s.status || '').toLowerCase() !== 'skipped')
      );
      const optSkipped = raw && Array.isArray(raw.optional_skipped)
        ? raw.optional_skipped
        : stages
            .filter((s) => s && s.required === false && (s.executed === false || String(s.status || '').toLowerCase() === 'skipped'))
            .map((s) => s.id || s.name);
      const reqSkipped = raw && Array.isArray(raw.required_skipped)
        ? raw.required_skipped
        : stages
            .filter((s) => s && s.required !== false && (s.executed === false || String(s.status || '').toLowerCase() === 'skipped'))
            .map((s) => s.id || s.name);

      const blockers = active.filter((f) => isFindingBlocking(f));
      let level = raw && raw.level ? String(raw.level).toLowerCase() : null;
      if (!level) {
        const st = String(report.status || '').toLowerCase();
        if (st === 'error' || report.source_integrity_verified === false) level = 'error';
        else if (st === 'fail' || blockers.length > 0 || reqSkipped.length > 0) level = 'fail';
        else if (waived.length > 0) level = 'waived';
        else if (st === 'warn' || active.length > 0) level = 'warn';
        else if (optSkipped.length > 0) level = 'conditional';
        else level = 'full';
      }

      return {
        level,
        stagesExecuted: raw && raw.stages_executed != null ? Number(raw.stages_executed) : executedStages.length,
        stagesTotal: raw && raw.stages_total != null ? Number(raw.stages_total) : stages.length,
        optionalSkipped: optSkipped,
        requiredSkipped: reqSkipped,
        waivedCount: raw && raw.waived_count != null ? Number(raw.waived_count) : waived.length,
        blockingCount: raw && raw.blocking_count != null ? Number(raw.blocking_count) : blockers.length,
        blockingPolicy: (raw && raw.blocking_policy) || 'severity>=error',
        requireFullSignoff: Boolean(raw && raw.require_full_signoff),
      };
    }

    function isFindingBlocking(f) {
      if (!f || f._waived) return false;
      if (f.blocks_signoff !== undefined && f.blocks_signoff !== null) return Boolean(f.blocks_signoff);
      const sev = String(f.severity || '').toLowerCase();
      return sev === 'error' || sev === 'critical';
    }

    function describeBlockingReason(f, targetName) {
      const tgt = checkTargetLabel(targetName || state.vcs.ciTarget);
      const sev = f.severity_text || (isFindingBlocking(f) ? '严重' : '警告');
      const reason = String((f && f.blocking_reason) || '').toLowerCase();
      if (f._waived || reason === 'waived') {
        const exp = f.waived_by && f.waived_by.expires_on ? (' · 到期 ' + f.waived_by.expires_on) : '';
        return '已豁免 · 不阻止' + tgt + exp;
      }
      if (isFindingBlocking(f) || reason === 'severity_error') {
        return sev + ' · 会阻止' + tgt;
      }
      return sev + ' · 不阻止' + tgt;
    }

    function collectFindings(report) {
      if (!report) return { all: [], blockers: [], nonBlockers: [], waived: [] };
      const active = Array.isArray(report.findings) ? report.findings : [];
      const waivedRaw = Array.isArray(report.waived_findings) ? report.waived_findings : [];
      const taggedActive = active.map((f, idx) =>
        Object.assign({ _fid: 'act_' + idx, _waived: false }, f)
      );
      const taggedWaived = waivedRaw.map((f, idx) =>
        Object.assign({ _fid: 'wav_' + idx, _waived: true }, f)
      );
      const blockers = taggedActive.filter((f) => isFindingBlocking(f));
      const nonBlockers = taggedActive.filter((f) => !isFindingBlocking(f)).concat(taggedWaived);
      return {
        all: blockers.concat(nonBlockers),
        blockers,
        nonBlockers,
        waived: taggedWaived,
      };
    }

    function isPhysicsFinding(f) {
      if (!f) return false;
      const st = String(f.stage || '').toLowerCase();
      const rid = String(f.rule_id || '').toUpperCase();
      return st.includes('physics') || st.startsWith('s3') || rid.startsWith('PHY_');
    }

    function getFindingDeepLink(f) {
      if (isPhysicsFinding(f)) {
        const rid = String((f && f.rule_id) || '').toUpperCase();
        let tab = 'overview';
        if (rid.includes('IMPEDANCE')) tab = 'impedance';
        else if (rid.includes('RETURN') || rid.includes('SPLIT')) tab = 'splits';
        else if (rid.includes('VIA')) tab = 'vias';
        return {
          ws: 'physics',
          label: '在物理空间查看',
          opts: {
            tab,
            net: f.net || undefined,
            select: {
              kind: 'signoff_finding',
              id: f._fid || f.rule_id,
              item: f,
              label: findingRuleName(f) + (f.net ? (' · ' + f.net) : ''),
            },
          },
        };
      }
      const objKey = f.refdes || f.net || f.rule_id || f._fid;
      return {
        ws: 'review',
        label: '在审查空间定位',
        opts: {
          select: {
            kind: 'finding',
            id: String(objKey || ''),
            item: f,
            label: f.refdes || f.net || findingRuleName(f),
            refdes: f.refdes || null,
            net: f.net || null,
            layer: f.layer || null,
            x_mm: f.x_mm,
            y_mm: f.y_mm,
          },
        },
      };
    }

    function navigateToFinding(f) {
      if (!f) return;
      const link = getFindingDeepLink(f);
      Router.navigate(link.ws, link.opts);
    }

    function buildCiProvenance(report, ctx) {
      const prov = (report && report.provenance && typeof report.provenance === 'object')
        ? Object.assign({}, report.provenance)
        : {};
      if (!prov.scope) prov.scope = 'board';
      const railCnt = report && report.metrics && edsNum(report.metrics.rails_scanned);
      if (prov.scope === 'board' && railCnt != null && railCnt > 0 && !prov.railCount) {
        prov.railCount = railCnt;
      }
      if (!prov.revision) {
        prov.revision = {
          kind: ctx.revision.sha ? 'commit' : 'working',
          sha: ctx.revision.sha || null,
          dirty: ctx.revision.dirty,
        };
      }
      if (!prov.conditions && report && report.conditions) {
        prov.conditions = report.conditions;
      }
      if (!prov.source) prov.source = 'solved';
      return prov;
    }

    function inferMetricSpecForFinding(f) {
      const rid = String((f && f.rule_id) || '').toUpperCase();
      const canonical = AppStore.getRuleSpec(rid)?.code || rid;
      if (RULE_METRIC_MAP[canonical]) return RULE_METRIC_MAP[canonical];
      const msg = String((f && f.message) || '');
      if (/\bmV\b/.test(msg)) return { key: 'worst_ir_drop_mv', label: '实测值', unit: 'mV', digits: 2, kind: 'absolute' };
      if (/°C/.test(msg)) return { key: 'worst_peak_temp_c', label: '实测温度 Tmax', unit: '°C', digits: 1, kind: 'absolute' };
      if (/\bK\b/.test(msg)) return { key: 'worst_temp_rise_c', label: '实测温升 ΔT', unit: 'K', digits: 2, kind: 'delta' };
      if (/\bmm\b/.test(msg)) return { key: null, label: '实测值', unit: 'mm', digits: 3, kind: 'absolute' };
      return { key: null, label: '实测值', unit: '', digits: 2, kind: 'absolute' };
    }

    function formatMs(ms) {
      const n = edsNum(ms);
      if (n == null) return '—';
      if (n >= 1000) return (n / 1000).toFixed(2) + ' s';
      return Math.round(n) + ' ms';
    }

    function exportSignoffReport() {
      const rep = state.vcs.ciReport;
      if (!rep) {
        showBanner('尚无可导出的签核报告，请先运行签核。', 'warn');
        return;
      }
      const em = state.vcs.ciEmitters || {};
      const boardBase = vcsNormalizeBase(rep.board || state.vcs.boardPath || 'board').replace(/\.[^.]+$/, '') || 'board';
      const target = rep.target || state.vcs.ciTarget || 'signoff';
      if (em.pr_comment_md) {
        downloadTextBlob(em.pr_comment_md, 'eprjphys-signoff-' + boardBase + '-' + target + '.md', 'text/markdown;charset=utf-8');
        showBanner('已导出签核报告（Markdown 汇总）。', 'ok');
      } else {
        downloadTextBlob(JSON.stringify(rep, null, 2), 'eprjphys-signoff-' + boardBase + '-' + target + '.json', 'application/json;charset=utf-8');
        showBanner('已导出签核报告（JSON）。', 'ok');
      }
    }

    function focusFirstBlocker(panel) {
      const rep = state.vcs.ciReport;
      const groups = collectFindings(rep);
      const first = groups.blockers[0] || groups.all[0];
      if (!first) return;
      ui.stageFilter = null;
      AppStore.select({
        ws: 'signoff',
        kind: 'finding',
        id: first._fid,
        item: first,
        label: findingRuleName(first),
      });
      Router.refreshActive();
      const targetPanel = panel || $('wsPanelSignoff');
      if (targetPanel) {
        const el = targetPanel.querySelector('.so-finding-row[data-fid="' + first._fid + '"]');
        if (el && typeof el.scrollIntoView === 'function') {
          el.scrollIntoView({ block: 'center', behavior: 'smooth' });
        }
      }
    }

    function renderVerdictBanner(report, signoff, groups) {
      const lvl = signoff.level;
      let detailLine = '';
      if (lvl === 'full') {
        detailLine = signoff.stagesExecuted + '/' + signoff.stagesTotal + ' 阶段全部执行并通过，满足流片签核要求。';
      } else if (lvl === 'conditional') {
        const skippedNames = signoff.optionalSkipped.map(stageDisplayName).join('、') || '可选阶段';
        detailLine = signoff.stagesExecuted + '/' + signoff.stagesTotal + ' 阶段已执行 · ' + skippedNames + ' 未执行（可选）';
      } else if (lvl === 'waived') {
        detailLine = '借助 ' + signoff.waivedCount + ' 项有效豁免通过签核（到期前需复核）。';
      } else if (lvl === 'warn') {
        detailLine = '存在 ' + groups.nonBlockers.length + ' 项警告发现 · 警告不阻断（闸门：仅 error 阻断）';
      } else if (lvl === 'fail') {
        if (signoff.requiredSkipped.length > 0 && groups.blockers.length === 0) {
          detailLine = '必选阶段未执行：' + signoff.requiredSkipped.map(stageDisplayName).join('、');
        } else {
          detailLine = '发现 ' + groups.blockers.length + ' 项阻断违例，必须修复后才能通过 ' + (report.target || '签核') + '。';
        }
      } else {
        detailLine = report.source_integrity_verified === false
          ? '源文件完整性校验失败，只读签核被中断。'
          : '签核流水线执行异常，请展开技术详情排查。';
      }

      const waiverRows = [];
      if (lvl === 'waived' || groups.waived.length > 0) {
        for (const wf of groups.waived) {
          const wb = wf.waived_by || {};
          waiverRows.push(
            '<div class="so-waiver-item">' +
              '<span class="badge waived">⚑ ' + escapeHtml(findingRuleName(wf.rule_id ? wf : wb)) + '</span>' +
              '<span>' + escapeHtml(wb.reason || wf.message || '已登记豁免') + '</span>' +
              (wb.approved_by ? '<span class="so-verdict-chip">审批：' + escapeHtml(EDS.formatOwnerShort(wb.approved_by)) + '</span>' : '') +
              '<span class="so-waiver-exp">到期：' + escapeHtml(wb.expires_on || '未设定') + '</span>' +
            '</div>'
          );
        }
      }

      const integrityChip = report.source_integrity_verified === true
        ? '<span class="so-verdict-chip is-ok">只读完整性校验通过</span>'
        : (report.source_integrity_verified === false
            ? '<span class="so-verdict-chip is-fail">只读完整性校验异常</span>'
            : '');

      const blockerChip = groups.blockers.length > 0
        ? '<span class="so-verdict-chip is-fail">' + groups.blockers.length + ' 项阻断</span>'
        : '<span class="so-verdict-chip">0 项阻断</span>';

      const nonBlockerChip = groups.nonBlockers.length > 0
        ? '<span class="so-verdict-chip is-warn">' + groups.nonBlockers.length + ' 项非阻断</span>'
        : '';

      return '<section class="so-verdict-banner lvl-' + escapeHtml(lvl) + '" aria-live="polite">' +
        '<div class="so-verdict-main">' +
          '<div class="so-verdict-top">' +
            EDS.VerdictBadge(lvl, { size: 'display' }) +
            '<span class="so-verdict-detail">' + escapeHtml(detailLine) + '</span>' +
          '</div>' +
          '<div class="so-verdict-meta">' +
            '<span class="so-verdict-chip mono">目标：' + escapeHtml(checkTargetLabel(report.target || state.vcs.ciTarget)) + '</span>' +
            blockerChip +
            nonBlockerChip +
            integrityChip +
          '</div>' +
          (waiverRows.length > 0 ? '<div class="so-waiver-list">' + waiverRows.join('') + '</div>' : '') +
        '</div>' +
      '</section>';
    }

    function renderStagePipeline(stages, sel) {
      const selStageId = sel && sel.kind === 'stage' ? sel.id : null;
      const executedCount = stages.filter((s) =>
        s && (s.executed !== undefined ? Boolean(s.executed) : String(s.status || '').toLowerCase() !== 'skipped')
      ).length;

      const cardsHtml = stages.map((st) => {
        const sid = String(st.id || st.stage_id || st.name || '');
        const executed = st.executed !== undefined ? Boolean(st.executed) : String(st.status || '').toLowerCase() !== 'skipped';
        const rawStatus = String(st.status || (executed ? 'pass' : 'skipped')).toLowerCase();
        const fCnt = st.finding_count != null ? st.finding_count : (st.findings_count != null ? st.findings_count : 0);
        const cardData = {
          id: stageShortCode(sid),
          stage_id: sid,
          label_zh: stageCardName(st),
          required: st.required !== undefined ? Boolean(st.required) : true,
          executed,
          status: rawStatus,
          duration_ms: st.duration_ms,
          findings_count: fCnt,
        };
        let cardHtml = EDS.StageCard(cardData, { selected: selStageId === sid });
        const statusCls = !executed ? ' is-skipped' : (rawStatus === 'fail' || rawStatus === 'error' ? ' is-fail' : (rawStatus === 'warn' ? ' is-warn' : ''));
        if (statusCls) {
          cardHtml = cardHtml.replace('class="eds-stage-card', 'class="eds-stage-card' + statusCls);
        }
        // Keep short code in the top-left label while preserving full stage id on data-stage-id
        cardHtml = cardHtml.replace(
          '<span class="eds-stage-id">' + escapeHtml(sid) + '</span>',
          '<span class="eds-stage-id">' + escapeHtml(stageShortCode(sid)) + '</span>'
        );
        return cardHtml;
      }).join('');

      return '<section class="so-section">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">流水线阶段（S0–S5）</h3>' +
          '<span class="so-section-sub">已执行 ' + executedCount + ' / ' + stages.length + ' · 点击阶段卡查看指标与发现</span>' +
        '</div>' +
        '<div class="so-stage-grid">' + cardsHtml + '</div>' +
      '</section>';
    }

    function renderReportMetricsStrip(report, ctx) {
      const m = report && report.metrics && typeof report.metrics === 'object' ? report.metrics : null;
      if (!m) return '';
      const prov = buildCiProvenance(report, ctx);
      const atoms = integrityMetrics(m, prov, false);
      if (edsNum(m.worst_ir_drop_mv) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'worst_ir_drop_mv',
          value: m.worst_ir_drop_mv,
          provenance: prov,
          compact: false,
        }));
      }
      if (edsNum(m.worst_temp_rise_c) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'worst_temp_rise_c',
          label: '最大温升 ΔT',
          unit: 'K',
          kind: 'delta',
          value: m.worst_temp_rise_c,
          provenance: prov,
          compact: false,
        }));
      }
      if (edsNum(m.constraint_violations) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'constraint_violations',
          value: m.constraint_violations,
          severity: Number(m.constraint_violations) > 0 ? 'fail' : 'pass',
          provenance: prov,
          compact: true,
        }));
      }
      if (edsNum(m.critical_ecn) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'critical_ecn',
          value: m.critical_ecn,
          severity: Number(m.critical_ecn) > 0 ? 'fail' : 'pass',
          provenance: prov,
          compact: true,
        }));
      }
      if (edsNum(m.components) != null && atoms.length < 4) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'components',
          value: m.components,
          provenance: prov,
          compact: true,
        }));
      }
      if (atoms.length === 0) return '';
      return '<section class="so-section">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">签核关键指标</h3>' +
          '<span class="so-section-sub">全板汇总 · 来源与工况随指标绑定</span>' +
        '</div>' +
        '<div class="so-kpi-grid">' + atoms.slice(0, 4).join('') + '</div>' +
      '</section>';
    }

    function renderFindingRow(f, targetName, isSelected) {
      const blocking = isFindingBlocking(f);
      const sev = String(f.severity || 'warning').toLowerCase();
      const rowCls = f._waived ? 'is-waived' : (blocking ? 'is-blocker' : 'is-warn');
      const badgeLvl = f._waived ? 'waived' : (blocking ? 'fail' : 'warn');
      const badgeLabel = f._waived ? '已豁免' : (blocking ? '阻断' : '警告');
      const reasonText = describeBlockingReason(f, targetName);
      const coord = (edsNum(f.x_mm) != null && edsNum(f.y_mm) != null)
        ? '(' + Number(f.x_mm).toFixed(1) + ', ' + Number(f.y_mm).toFixed(1) + ') mm'
        : '';
      const metaParts = [
        f.stage ? stageDisplayName(f.stage) : '',
        f.net || '',
        f.refdes || '',
        f.layer ? formatLayerDisplay(f.layer) : '',
        coord,
      ].filter(Boolean).join(' · ');
      const link = getFindingDeepLink(f);

      return '<div class="so-finding-row ' + rowCls + (isSelected ? ' selected' : '') + '" data-fid="' + escapeHtml(f._fid) + '" tabindex="0" role="button">' +
        '<div class="so-finding-head">' +
          '<div class="so-finding-title">' +
            EDS.VerdictBadge(badgeLvl, { label: badgeLabel }) +
            '<span class="so-finding-rule">' + escapeHtml(findingRuleName(f)) + '</span>' +
            '<span class="so-finding-reason' + (blocking ? ' is-blocking' : '') + '" title="' + escapeHtml(reasonText) + '">' + escapeHtml(reasonText) + '</span>' +
          '</div>' +
          '<span class="so-finding-links">' +
            '<button type="button" class="btn btn-xs so-jump-btn" data-fid="' + escapeHtml(f._fid) + '">' + escapeHtml(link.label) + '</button>' +
          '</span>' +
        '</div>' +
        '<div class="so-finding-msg">' + escapeHtml(f.measured_text || f.headline || findingRuleName(f)) + '</div>' +
        (metaParts ? '<div class="so-finding-foot"><span class="so-finding-meta">' + escapeHtml(metaParts) + '</span></div>' : '') +
      '</div>';
    }

    function renderFindingsSection(report, groups, sel) {
      const stages = Array.isArray(report.stages) ? report.stages : [];
      const targetName = report.target || state.vcs.ciTarget || 'tapeout-signoff';
      const selFid = sel && sel.kind === 'finding' ? sel.id : null;

      const filterFn = (f) => !ui.stageFilter || String(f.stage || '') === ui.stageFilter;
      const blockers = groups.blockers.filter(filterFn);
      const nonBlockers = groups.nonBlockers.filter(filterFn);
      const totalFiltered = blockers.length + nonBlockers.length;

      const filterBar = '<div class="so-findings-controls">' +
        '<button type="button" class="so-filter-pill' + (!ui.stageFilter ? ' active' : '') + '" data-stage-filter="">全部阶段（' + groups.all.length + '）</button>' +
        stages.map((st) => {
          const sid = String(st.id || st.name || '');
          const cnt = groups.all.filter((f) => String(f.stage || '') === sid).length;
          if (cnt === 0 && ui.stageFilter !== sid) return '';
          return '<button type="button" class="so-filter-pill' + (ui.stageFilter === sid ? ' active' : '') + '" data-stage-filter="' + escapeHtml(sid) + '">' +
            escapeHtml(stageShortCode(sid)) + '（' + cnt + '）</button>';
        }).join('') +
      '</div>';

      let bodyHtml = '';
      if (groups.all.length === 0) {
        bodyHtml = '<div class="so-pass-notice">' +
          '<span>✓ 所有已执行签核阶段均未发现违规项。</span>' +
          '<span class="mono">0 阻断 · 0 警告</span>' +
        '</div>';
      } else if (totalFiltered === 0) {
        bodyHtml = EDS.EmptyState({
          title: '当前阶段筛选无发现',
          description: stageDisplayName(ui.stageFilter) + ' 未报告违规或警告项。',
          actionHtml: '<button type="button" class="btn btn-xs" id="btnSoClearFilter">显示全部发现</button>',
        });
      } else {
        if (blockers.length > 0) {
          bodyHtml += '<div class="so-finding-group">' +
            '<div class="so-group-label is-blocking">' +
              '<span>阻断项（必须修复）</span>' +
              '<span class="mono">' + blockers.length + ' 项</span>' +
            '</div>' +
            '<div class="so-finding-list">' +
              blockers.map((f) => renderFindingRow(f, targetName, selFid === f._fid)).join('') +
            '</div>' +
          '</div>';
        }
        if (nonBlockers.length > 0) {
          bodyHtml += '<div class="so-finding-group">' +
            '<div class="so-group-label is-nonblocking">' +
              '<span>非阻断发现与豁免项</span>' +
              '<span class="mono">' + nonBlockers.length + ' 项</span>' +
            '</div>' +
            '<div class="so-finding-list">' +
              nonBlockers.map((f) => renderFindingRow(f, targetName, selFid === f._fid)).join('') +
            '</div>' +
          '</div>';
        }
      }

      return '<section class="so-section">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">发现与阻断项清单</h3>' +
          filterBar +
        '</div>' +
        bodyHtml +
      '</section>';
    }

    function renderTemplatesDrawer() {
      const tpl = state.vcs.ciTemplates;
      if (!state.vcs.ciTplOpen || !tpl) return '';
      const wfPaths = Object.keys(tpl.workflows || {});
      return '<section class="so-tpl-card">' +
        '<div class="so-tpl-head">' +
          '<h3 class="so-section-title">CI 流水线配置模板</h3>' +
          '<button type="button" class="btn btn-xs btn-ghost" id="btnSoCloseTpl">收起</button>' +
        '</div>' +
        '<div class="so-tpl-actions">' +
          '<button type="button" class="btn btn-xs" id="btnSoCopyManifest">复制 eprjphys.yaml</button>' +
          '<button type="button" class="btn btn-xs" id="btnSoDlManifest">下载 eprjphys.yaml</button>' +
          wfPaths.map((wf) =>
            '<button type="button" class="btn btn-xs so-dl-wf" data-wf="' + escapeHtml(wf) + '">下载 ' + escapeHtml(wf.split('/').pop()) + '</button>'
          ).join('') +
        '</div>' +
        '<pre class="so-tpl-pre">' + escapeHtml((tpl.manifest_yaml || '').slice(0, 3000)) + '</pre>' +
      '</section>';
    }

    const DEFAULT_PROGRESS_STAGES = [
      { id: 'S0:integrity', name: 'integrity', status: 'pending' },
      { id: 'S1:bom_netlist', name: 'bom_netlist', status: 'pending' },
      { id: 'S2:semantic_diff', name: 'semantic_diff', status: 'pending' },
      { id: 'S3:physics', name: 'physics', status: 'pending' },
      { id: 'S4:constraints', name: 'constraints', status: 'pending' },
      { id: 'S5:native_drc', name: 'native_drc', status: 'pending' },
    ];

    function renderLiveProgressBanner() {
      const prog = (state.vcs && state.vcs.ciProgress && typeof state.vcs.ciProgress === 'object')
        ? state.vcs.ciProgress
        : {};
      const pct = Math.max(0, Math.min(100, Number(prog.percent) || 0));
      const total = Number(prog.total_stages) || DEFAULT_PROGRESS_STAGES.length;
      const done = Math.min(total, Math.max(0, Number(prog.completed_stages) || 0));
      const curStageId = prog.current_stage_id || prog.current_stage || '';
      const curLabel = curStageId ? stageDisplayName(curStageId) : '准备中';
      const rawStages = Array.isArray(prog.stages) && prog.stages.length > 0
        ? prog.stages
        : DEFAULT_PROGRESS_STAGES;

      const stepsHtml = rawStages.map((st) => {
        const sid = String((st && (st.id || st.stage_id || st.name)) || '');
        const status = String((st && st.status) || 'pending').toLowerCase();
        const cls = status === 'running' ? 'is-running'
          : (status === 'pass' ? 'is-pass'
          : (status === 'warn' ? 'is-warn'
          : (status === 'fail' || status === 'error' ? 'is-fail'
          : (status === 'skipped' ? 'is-skipped' : 'is-pending'))));
        const icon = status === 'running' ? '◉'
          : (status === 'pass' ? '✓'
          : (status === 'warn' ? '!'
          : (status === 'fail' || status === 'error' ? '✕'
          : (status === 'skipped' ? '⊘' : '○'))));
        return '<span class="so-progress-step ' + cls + '" title="' + escapeHtml(stageDisplayName(sid) + ' · ' + status) + '">' +
          '<span aria-hidden="true">' + icon + '</span>' +
          '<span>' + escapeHtml(stageDisplayName(sid)) + '</span>' +
        '</span>';
      }).join('');

      return '<section class="so-progress-card" id="soLiveProgress" aria-live="polite">' +
        '<div class="so-progress-head">' +
          '<div class="so-progress-title">' +
            '<span class="so-progress-dot" aria-hidden="true"></span>' +
            '<span>正在执行签核（' + escapeHtml(checkTargetLabel(state.vcs.ciTarget)) + '）· 当前阶段：' + escapeHtml(curLabel) + '</span>' +
          '</div>' +
          '<span class="so-progress-pct mono">' + done + '/' + total + ' · ' + pct + '%</span>' +
        '</div>' +
        '<div class="so-progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + pct + '">' +
          '<div class="so-progress-fill" style="width:' + Math.max(pct, 4) + '%"></div>' +
        '</div>' +
        '<div class="so-progress-stages">' + stepsHtml + '</div>' +
      '</section>';
    }

    function renderLoadingState() {
      return '<div class="so-root">' +
        renderLiveProgressBanner() +
        '<div class="so-skeleton-grid">' +
          '<div class="so-skeleton-card"></div><div class="so-skeleton-card"></div><div class="so-skeleton-card"></div>' +
          '<div class="so-skeleton-card"></div><div class="so-skeleton-card"></div><div class="so-skeleton-card"></div>' +
        '</div>' +
        '<div class="so-skeleton-row"></div>' +
        '<div class="so-skeleton-row"></div>' +
      '</div>';
    }

    function renderStageInspector(stage, report, ctx) {
      const sid = String(stage.id || stage.name || '');
      const executed = stage.executed !== undefined ? Boolean(stage.executed) : String(stage.status || '').toLowerCase() !== 'skipped';
      const required = stage.required !== undefined ? Boolean(stage.required) : true;
      const rawStatus = String(stage.status || (executed ? 'pass' : 'skipped')).toLowerCase();
      const verdictLvl = !executed ? 'skipped' : (rawStatus === 'pass' ? 'pass' : rawStatus);
      const prov = buildCiProvenance(report, ctx);
      const groups = collectFindings(report);
      const stageFindings = groups.all.filter((f) => String(f.stage || '') === sid);

      const rawNote = String(stage.note || '').trim();
      const humanNote = !executed && sid.includes('native_drc')
        ? '当前未连接嘉立创 EDA 专业版画布，原生 DRC 阶段已跳过（可选阶段，不阻断签核）。'
        : rawNote;

      const headHtml =
        '<div class="so-verdict-top">' +
          EDS.VerdictBadge(verdictLvl, { label: !executed ? '未执行' : undefined }) +
          '<span class="eds-stage-req' + (required ? ' is-required' : '') + '">' + (required ? '必选阶段' : '可选阶段') + '</span>' +
        '</div>' +
        '<dl class="eds-ins-kv">' +
          '<dt>阶段</dt><dd>' + escapeHtml(stageDisplayName(stage)) + '</dd>' +
          '<dt>执行耗时</dt><dd class="mono">' + escapeHtml(formatMs(stage.duration_ms)) + '</dd>' +
          '<dt>发现数</dt><dd class="mono">' + stageFindings.length + ' 项</dd>' +
          (humanNote ? '<dt>说明</dt><dd>' + escapeHtml(humanNote) + '</dd>' : '') +
        '</dl>';

      const stageMetrics = stage.metrics && typeof stage.metrics === 'object' ? stage.metrics : {};
      const metricAtoms = [];
      const techEntries = [
        { label: 'stage_id', value: sid },
        { label: 'required', value: String(required) },
        { label: 'executed', value: String(executed) },
        { label: 'status', value: rawStatus },
      ];
      if (rawNote && rawNote !== humanNote) {
        techEntries.push({ label: 'raw_note', value: rawNote });
      }
      for (const key of Object.keys(stageMetrics)) {
        const val = stageMetrics[key];
        if (key.includes('sha') || key.includes('hash')) {
          techEntries.push({ label: key, value: String(val || '') });
          continue;
        }
        const num = edsNum(val);
        if (num == null) {
          if (val != null && val !== '') techEntries.push({ label: key, value: String(val) });
          continue;
        }
        const spec = AppStore.getMetricSpec(key);
        metricAtoms.push(EDS.MetricAtom({
          metricKey: spec ? spec.key : undefined,
          label: spec ? spec.label_zh : key,
          unit: spec ? spec.unit : '',
          digits: spec && spec.digits != null ? spec.digits : (Number.isInteger(num) ? 0 : 2),
          kind: spec ? spec.kind : 'absolute',
          value: num,
          provenance: prov,
          compact: true,
        }));
      }

      if (report && report.source_sha256) {
        techEntries.push({ label: 'source_digest', value: report.source_sha256 });
      }
      if (report && report.conditions_hash) {
        techEntries.push({ label: 'conditions_hash', value: report.conditions_hash });
      }

      const actionsHtml = EDS.InspectorSection('阶段操作',
        '<div class="eds-ins-actions">' +
          '<button type="button" class="btn btn-xs" id="btnInsSoFilterStage">' +
            (ui.stageFilter === sid ? '显示全部阶段发现' : '仅筛选此阶段发现') +
          '</button>' +
          (sid.includes('physics')
            ? '<button type="button" class="btn btn-xs" id="btnInsSoOpenPhysics">前往物理空间</button>'
            : (sid.includes('diff')
                ? '<button type="button" class="btn btn-xs" id="btnInsSoOpenReview">前往审查空间</button>'
                : '')) +
        '</div>'
      );

      return EDS.InspectorSection('阶段概要', headHtml) +
        (metricAtoms.length > 0 ? EDS.InspectorSection('阶段指标', metricAtoms.join('')) : '') +
        actionsHtml +
        EDS.TechDetails('技术详情', techEntries);
    }

    function renderFindingInspector(f, report, ctx) {
      const blocking = isFindingBlocking(f);
      const badgeLvl = f._waived ? 'waived' : (blocking ? 'fail' : 'warn');
      const badgeLabel = f._waived ? '已豁免' : (blocking ? '阻断签核' : '非阻断警告');
      const targetName = (report && report.target) || state.vcs.ciTarget || 'tapeout-signoff';
      const reasonText = describeBlockingReason(f, targetName);
      const prov = buildCiProvenance(report, ctx);
      if (f.net) {
        prov.scope = 'net';
        prov.net = f.net;
      }

      const headHtml =
        '<div class="so-verdict-top">' +
          EDS.VerdictBadge(badgeLvl, { label: badgeLabel }) +
          '<strong class="mono">' + escapeHtml(findingRuleName(f)) + '</strong>' +
        '</div>' +
        '<div class="so-ins-reason-box' + (f._waived ? ' is-waived' : (blocking ? ' is-blocking' : '')) + '">' +
          escapeHtml(reasonText) +
        '</div>' +
        '<div style="color:var(--text-primary);">' + escapeHtml(f.headline || findingRuleName(f)) + '</div>' +
        (f.fix_hint ? '<div class="cell-fix">' + escapeHtml(f.fix_hint) + '</div>' : '') +
        (f.why ? '<details><summary>为什么</summary>' + escapeHtml(f.why) + '</details>' : '');

      // Measured vs Limit as MetricAtoms
      const mSpec = inferMetricSpecForFinding(f);
      const hasMeasured = f.measured !== null && f.measured !== undefined && f.measured !== '';
      const hasLimit = f.limit !== null && f.limit !== undefined && f.limit !== '';
      let metricsSection = '';
      if (hasMeasured || hasLimit) {
        const mNum = edsNum(f.measured);
        const lNum = edsNum(f.limit);
        const measuredAtom = EDS.MetricAtom({
          metricKey: mSpec.key || undefined,
          label: mSpec.label + '（实测）',
          unit: mNum != null ? mSpec.unit : '',
          digits: mSpec.digits,
          kind: mSpec.kind,
          value: mNum,
          displayValue: mNum == null ? String(f.measured != null ? f.measured : '—') : undefined,
          severity: blocking ? 'fail' : (f._waived ? undefined : 'warn'),
          provenance: prov,
          compact: true,
        });
        const limitAtom = EDS.MetricAtom({
          label: '判定线',
          unit: lNum != null ? mSpec.unit : '',
          digits: mSpec.digits,
          value: lNum,
          displayValue: lNum == null ? String(f.limit != null ? f.limit : '—') : undefined,
          provenance: prov,
          compact: true,
        });
        metricsSection = EDS.InspectorSection('实测值与门禁阈值',
          '<div class="so-ins-pair">' + measuredAtom + limitAtom + '</div>'
        );
      }

      const coord = (edsNum(f.x_mm) != null && edsNum(f.y_mm) != null)
        ? '(' + Number(f.x_mm).toFixed(2) + ', ' + Number(f.y_mm).toFixed(2) + ') mm'
        : '—';
      const locHtml = '<dl class="eds-ins-kv">' +
        '<dt>所属阶段</dt><dd>' + escapeHtml(stageDisplayName(f.stage || '')) + '</dd>' +
        (f.net ? '<dt>网络</dt><dd class="mono">' + escapeHtml(f.net) + '</dd>' : '') +
        (f.refdes ? '<dt>位号</dt><dd class="mono">' + escapeHtml(f.refdes) + '</dd>' : '') +
        (f.layer ? '<dt>铜层</dt><dd>' + escapeHtml(formatLayerDisplay(f.layer)) + '</dd>' : '') +
        '<dt>坐标</dt><dd class="mono">' + escapeHtml(coord) + '</dd>' +
      '</dl>';

      let waiverHtml = '';
      if (f._waived && f.waived_by) {
        const wb = f.waived_by;
        waiverHtml = EDS.InspectorSection('豁免记录',
          '<dl class="eds-ins-kv">' +
            '<dt>范围</dt><dd class="mono">' + escapeHtml(wb.scope || '*') + '</dd>' +
            '<dt>审批人</dt><dd>' + escapeHtml(EDS.formatOwnerShort(wb.approved_by || '')) + '</dd>' +
            '<dt>到期日</dt><dd class="mono">' + escapeHtml(wb.expires_on || '未设定') + '</dd>' +
            (wb.reason ? '<dt>理由</dt><dd>' + escapeHtml(wb.reason) + '</dd>' : '') +
          '</dl>'
        );
      }

      const link = getFindingDeepLink(f);
      const actionsHtml = EDS.InspectorSection('跨空间定位',
        '<div class="eds-ins-actions">' +
          '<button type="button" class="btn btn-xs btn-primary" id="btnInsSoJump">' + escapeHtml(link.label) + '</button>' +
        '</div>'
      );

      const techHtml = EDS.TechDetails('技术详情', [
        { label: 'rule_id', value: f.rule_id || '' },
        { label: 'stage', value: f.stage || '' },
        { label: '检查原文', value: f.message || '' },
        { label: 'severity', value: f.severity || '' },
        { label: 'blocks_signoff', value: String(blocking) },
        { label: 'blocking_reason', value: f.blocking_reason || '' },
        { label: 'measured_raw', value: f.measured != null ? String(f.measured) : '' },
        { label: 'limit_raw', value: f.limit != null ? String(f.limit) : '' },
        { label: 'conditions_hash', value: (report && report.conditions_hash) || '' },
      ]);

      return EDS.InspectorSection('发现概要', headHtml) +
        metricsSection +
        EDS.InspectorSection('定位信息', locHtml) +
        waiverHtml +
        actionsHtml +
        techHtml;
    }

    function renderDefaultSignoffInspector(report, signoff, ctx) {
      if (!report || !signoff) {
        return EDS.EmptyState({
          title: '未运行签核',
          description: '点击工具条右侧「运行签核」执行 S0–S5 多阶段检查；点击任意阶段卡或发现条目在此查看详情。',
        });
      }
      const prov = buildCiProvenance(report, ctx);
      const summaryKv = '<dl class="eds-ins-kv">' +
        '<dt>签核等级</dt><dd>' + EDS.VerdictBadge(signoff.level) + '</dd>' +
        '<dt>流水线目标</dt><dd class="mono">' + escapeHtml(report.target || '—') + '</dd>' +
        '<dt>已执行阶段</dt><dd class="mono">' + signoff.stagesExecuted + ' / ' + signoff.stagesTotal + '</dd>' +
        '<dt>阻断策略</dt><dd class="mono">' + escapeHtml(signoff.blockingPolicy) + '</dd>' +
        '<dt>总耗时</dt><dd class="mono">' + escapeHtml(formatMs(report.duration_ms)) + '</dd>' +
      '</dl>';

      const m = report.metrics || {};
      const atoms = integrityMetrics(m, prov, true);
      if (edsNum(m.worst_ir_drop_mv) != null) {
        atoms.push(EDS.MetricAtom({ metricKey: 'worst_ir_drop_mv', value: m.worst_ir_drop_mv, provenance: prov, compact: true }));
      }
      if (edsNum(m.worst_temp_rise_c) != null) {
        atoms.push(EDS.MetricAtom({ metricKey: 'worst_temp_rise_c', label: '最大温升 ΔT', unit: 'K', kind: 'delta', value: m.worst_temp_rise_c, provenance: prov, compact: true }));
      }

      const techEntries = [
        { label: 'schema_version', value: report.schema_version || '' },
        { label: 'exit_code', value: report.exit_code != null ? String(report.exit_code) : '' },
        { label: 'signoff.level', value: signoff.level },
        { label: 'optional_skipped', value: signoff.optionalSkipped.join(', ') },
        { label: 'required_skipped', value: signoff.requiredSkipped.join(', ') },
        { label: 'source_integrity_verified', value: String(Boolean(report.source_integrity_verified)) },
        { label: 'source_sha256', value: report.source_sha256 || '' }, // eds-allow: term
        { label: 'conditions_hash', value: report.conditions_hash || '' },
      ];

      return EDS.InspectorSection('本次签核概要', summaryKv) +
        (atoms.length > 0 ? EDS.InspectorSection('全板物理摘要', atoms.join('')) : '') +
        EDS.EmptyState({
          title: '选择阶段或发现',
          description: '点击左侧任意阶段卡（S0–S5）或发现条目，在此查看实测值与阈值对比及定位操作。',
        }) +
        EDS.TechDetails('技术详情', techEntries);
    }

    // Close secondary dropdown when clicking outside
    document.addEventListener('click', (ev) => {
      if (!ui.menuOpen) return;
      const wrap = document.querySelector('.so-menu-wrap');
      if (wrap && !wrap.contains(ev.target)) {
        ui.menuOpen = false;
        const pop = wrap.querySelector('.so-menu-pop');
        if (pop) pop.classList.remove('open');
      }
    });

    Bus.on('vcs:updated', () => {
      if (Router.current() === 'signoff') {
        Router.refreshActive();
      } else {
        Router.updateBadges();
      }
    });

    Router.register('signoff', {
      title: '签核门禁',
      getSubtitle(ctx) {
        const rep = state.vcs.ciReport;
        if (!rep) {
          return ctx.board.displayName
            ? ('目标 ' + checkTargetLabel(state.vcs.ciTarget) + ' · 待运行 S0–S5 签核')
            : '流水线阶段 · 分级签核判定 · 阻断项定位';
        }
        const so = deriveSignoffInfo(rep);
        return checkTargetLabel(rep.target || state.vcs.ciTarget) + ' · ' + so.stagesExecuted + '/' + so.stagesTotal + ' 阶段已执行';
      },
      getPrimaryAction(ctx) {
        const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
        if (state.vcs.ciBusy) {
          const pct = state.vcs.ciProgress && Number.isFinite(Number(state.vcs.ciProgress.percent))
            ? Math.round(Number(state.vcs.ciProgress.percent))
            : null;
          return {
            label: '运行签核',
            busy: true,
            busyLabel: pct != null ? ('签核中 ' + pct + '%…') : '签核运行中…',
          };
        }
        const rep = state.vcs.ciReport;
        if (!rep) {
          return {
            label: '运行签核',
            disabled: !hasBoard,
            disabledReason: '请先在「连接工程」中指定板文件',
            title: '执行多阶段只读硬件签核流水线（S0–S5）',
            onClick: () => {
              if (!hasBoard) EDS.openConnectWizard();
              else vcsRunCiPipeline({ target: state.vcs.ciTarget || 'tapeout-signoff' });
            },
          };
        }
        const so = deriveSignoffInfo(rep);
        const groups = collectFindings(rep);
        if ((so.level === 'fail' || so.level === 'error') && groups.blockers.length > 0) {
          return {
            label: '定位首个阻断项',
            title: '高亮并检视首个阻断签核的违例项',
            onClick: () => focusFirstBlocker(),
          };
        }
        if (so.level === 'fail' || so.level === 'error') {
          return {
            label: '重新运行签核',
            disabled: !hasBoard,
            onClick: () => vcsRunCiPipeline({ target: state.vcs.ciTarget || 'tapeout-signoff' }),
          };
        }
        return {
          label: '导出签核报告',
          title: '下载本次签核的 Markdown / JSON 报告',
          onClick: exportSignoffReport,
        };
      },
      getBadge() {
        const rep = state.vcs.ciReport;
        if (!rep) return null;
        const so = deriveSignoffInfo(rep);
        if (!so) return null;
        if (so.level === 'fail' || so.level === 'error') {
          return { text: so.blockingCount > 0 ? String(so.blockingCount) : '✕', level: 'fail' };
        }
        if (so.level === 'warn') return { text: '!', level: 'warn' };
        if (so.level === 'waived') return { text: '⚑', level: 'info' };
        if (so.level === 'conditional' || so.level === 'full') return { text: '✓', level: 'pass' };
        return null;
      },
      renderSecondaryActions(slotEl) {
        const rep = state.vcs.ciReport;
        const hasEmitters = Boolean(state.vcs.ciEmitters);
        const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
        const targetOptsHtml = TARGET_OPTIONS.map((o) =>
          '<option value="' + escapeHtml(o.value) + '"' + (state.vcs.ciTarget === o.value ? ' selected' : '') + '>' + escapeHtml(o.label) + '</option>'
        ).join('');

        slotEl.innerHTML =
          '<select id="soTargetSelect" class="so-target-select" aria-label="签核流水线目标"' + (state.vcs.ciBusy ? ' disabled' : '') + '>' +
            targetOptsHtml +
          '</select>' +
          (rep
            ? '<button type="button" class="btn btn-xs" id="btnSoRerun"' + (state.vcs.ciBusy || !hasBoard ? ' disabled' : '') + '>重新签核</button>'
            : '') +
          '<div class="so-menu-wrap">' +
            '<button type="button" class="btn btn-xs" id="btnSoMoreMenu" aria-haspopup="menu" aria-expanded="' + (ui.menuOpen ? 'true' : 'false') + '">更多 ▾</button>' +
            '<div class="so-menu-pop' + (ui.menuOpen ? ' open' : '') + '" id="soMoreMenuPop" role="menu">' +
              '<div class="so-menu-heading">签核产物</div>' +
              '<button type="button" class="so-menu-item" id="btnSoCopyPrMd" role="menuitem"' + (!hasEmitters ? ' disabled' : '') + '><span>复制 PR 评审汇总</span><span class="mono">MD</span></button>' +
              '<button type="button" class="so-menu-item" id="btnSoDlSarif" role="menuitem"' + (!hasEmitters ? ' disabled' : '') + '><span>下载 SARIF 2.1.0</span><span class="mono">.sarif</span></button>' +
              '<button type="button" class="so-menu-item" id="btnSoDlJunit" role="menuitem"' + (!hasEmitters ? ' disabled' : '') + '><span>下载 JUnit XML</span><span class="mono">.xml</span></button>' +
              '<div class="so-menu-sep"></div>' +
              '<div class="so-menu-heading">流水线模板</div>' +
              '<button type="button" class="so-menu-item" id="btnSoGenTpl" role="menuitem"' + (state.vcs.ciTplBusy ? ' disabled' : '') + '><span>' + (state.vcs.ciTplBusy ? '正在生成模板…' : '生成 CI 配置模板') + '</span><span class="mono">YAML</span></button>' +
            '</div>' +
          '</div>';

        const sel = slotEl.querySelector('#soTargetSelect');
        if (sel) {
          sel.addEventListener('change', () => {
            state.vcs.ciTarget = sel.value;
            Router.updateToolbar();
          });
        }
        const btnRerun = slotEl.querySelector('#btnSoRerun');
        if (btnRerun) {
          btnRerun.addEventListener('click', () => {
            vcsRunCiPipeline({ target: state.vcs.ciTarget || 'tapeout-signoff' });
          });
        }
        const btnMenu = slotEl.querySelector('#btnSoMoreMenu');
        const pop = slotEl.querySelector('#soMoreMenuPop');
        if (btnMenu && pop) {
          btnMenu.addEventListener('click', (ev) => {
            ev.stopPropagation();
            ui.menuOpen = !ui.menuOpen;
            pop.classList.toggle('open', ui.menuOpen);
            btnMenu.setAttribute('aria-expanded', ui.menuOpen ? 'true' : 'false');
          });
        }
        const closeMenu = () => {
          ui.menuOpen = false;
          if (pop) pop.classList.remove('open');
        };
        const btnCopyPr = slotEl.querySelector('#btnSoCopyPrMd');
        if (btnCopyPr) {
          btnCopyPr.addEventListener('click', async () => {
            closeMenu();
            const md = state.vcs.ciEmitters && state.vcs.ciEmitters.pr_comment_md;
            if (!md) return;
            const ok = await copyTextToClipboard(md);
            showBanner(ok ? '已复制 PR 评审汇总（Markdown）到剪贴板。' : '复制失败，请检查剪贴板权限。', ok ? 'ok' : 'warn');
          });
        }
        const btnSarif = slotEl.querySelector('#btnSoDlSarif');
        if (btnSarif) {
          btnSarif.addEventListener('click', () => {
            closeMenu();
            const s = state.vcs.ciEmitters && state.vcs.ciEmitters.sarif_json;
            if (s) {
              downloadTextBlob(s, 'eprjphys-ci.sarif.json', 'application/json;charset=utf-8');
              showBanner('已下载 SARIF 2.1.0 报告（eprjphys-ci.sarif.json）。', 'ok');
            }
          });
        }
        const btnJunit = slotEl.querySelector('#btnSoDlJunit');
        if (btnJunit) {
          btnJunit.addEventListener('click', () => {
            closeMenu();
            const x = state.vcs.ciEmitters && state.vcs.ciEmitters.junit_xml;
            if (x) {
              downloadTextBlob(x, 'eprjphys-ci.junit.xml', 'application/xml;charset=utf-8');
              showBanner('已下载 JUnit XML 测试报告（eprjphys-ci.junit.xml）。', 'ok');
            }
          });
        }
        const btnGenTpl = slotEl.querySelector('#btnSoGenTpl');
        if (btnGenTpl) {
          btnGenTpl.addEventListener('click', async () => {
            closeMenu();
            await vcsGenerateCiTemplates();
            Router.refreshActive();
          });
        }
      },
      render(panel, ctx) {
        if (state.vcs.ciBusy && !state.vcs.ciReport) {
          panel.innerHTML = renderLoadingState();
          return;
        }
        const rep = state.vcs.ciReport;
        if (!rep) {
          const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
          panel.innerHTML = '<div class="so-root"><button class="btn" type="button" data-integrity-open="margins">电压容差预算</button>' +
            EDS.EmptyState({
              title: hasBoard ? '尚未运行硬件签核' : '请先连接工程与板文件',
              description: hasBoard
                ? '点击右上角「运行签核」执行只读 S0–S5 流水线（完整性、BOM/网表、语义 Diff、物理签核、约束与可选原生 DRC）。'
                : '在顶部上下文栏点击「连接工程…」，指定工程目录与板文件后即可运行签核门禁。',
              actionHtml: hasBoard
                ? '<button type="button" class="btn btn-primary" id="btnSoEmptyRun">运行签核</button>'
                : '<button type="button" class="btn btn-primary" id="btnSoEmptyConnect">连接工程…</button>',
            }) +
            renderTemplatesDrawer() +
          '</div>';

          const btnRun = panel.querySelector('#btnSoEmptyRun');
          if (btnRun) btnRun.addEventListener('click', () => vcsRunCiPipeline({ target: state.vcs.ciTarget || 'tapeout-signoff' }));
          const btnConn = panel.querySelector('#btnSoEmptyConnect');
          if (btnConn) btnConn.addEventListener('click', () => EDS.openConnectWizard());
          bindTemplateDrawerEvents(panel);
          return;
        }

        // Auto-select first blocker or skipped stage when a fresh report arrives
        const signoff = deriveSignoffInfo(rep);
        const groups = collectFindings(rep);
        const stages = Array.isArray(rep.stages) ? rep.stages : [];
        if (ui.lastReportRef !== rep) {
          ui.lastReportRef = rep;
          ui.stageFilter = null;
          if (groups.blockers.length > 0) {
            const firstB = groups.blockers[0];
            AppStore.selection = { ws: 'signoff', kind: 'finding', id: firstB._fid, item: firstB, label: findingRuleName(firstB) };
          } else {
            const skippedSt = stages.find((s) => s && (s.executed === false || String(s.status || '').toLowerCase() === 'skipped'));
            const pickSt = skippedSt || stages.find((s) => s && String(s.id || '').includes('physics')) || stages[0];
            if (pickSt) {
              AppStore.selection = { ws: 'signoff', kind: 'stage', id: String(pickSt.id || pickSt.name), item: pickSt, label: stageDisplayName(pickSt) };
            }
          }
        }

        const sel = AppStore.selection && AppStore.selection.ws === 'signoff' ? AppStore.selection : null;
        const liveProgressHtml = state.vcs.ciBusy ? renderLiveProgressBanner() : '';

        panel.innerHTML = '<div class="so-root"><button class="btn" type="button" data-integrity-open="margins">电压容差预算</button>' +
          liveProgressHtml +
          '<div class="' + (state.vcs.ciBusy ? 'so-prev-report-dimmed' : '') + '">' +
            renderVerdictBanner(rep, signoff, groups) +
            renderStagePipeline(stages, sel) +
            renderReportMetricsStrip(rep, ctx) +
            renderFindingsSection(rep, groups, sel) +
            renderTemplatesDrawer() +
          '</div>' +
        '</div>';

        // StageCard selection (click & keyboard)
        panel.querySelectorAll('.so-stage-grid .eds-stage-card[data-stage-id]').forEach((card) => {
          const pick = () => {
            const sid = card.getAttribute('data-stage-id');
            const st = stages.find((s) => String(s.id || s.name || '') === sid);
            if (!st) return;
            AppStore.select({ ws: 'signoff', kind: 'stage', id: sid, item: st, label: stageDisplayName(st) });
            panel.querySelectorAll('.so-stage-grid .eds-stage-card').forEach((c) => c.classList.toggle('selected', c === card));
            panel.querySelectorAll('.so-finding-row').forEach((r) => r.classList.remove('selected'));
          };
          card.addEventListener('click', pick);
          card.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              pick();
            }
          });
        });

        // Stage filter pills
        panel.querySelectorAll('.so-filter-pill[data-stage-filter]').forEach((pill) => {
          pill.addEventListener('click', () => {
            const v = pill.getAttribute('data-stage-filter') || '';
            ui.stageFilter = v || null;
            Router.refreshActive();
          });
        });
        const btnClearFilter = panel.querySelector('#btnSoClearFilter');
        if (btnClearFilter) {
          btnClearFilter.addEventListener('click', () => {
            ui.stageFilter = null;
            Router.refreshActive();
          });
        }

        // Finding row selection + deep-link button
        panel.querySelectorAll('.so-finding-row[data-fid]').forEach((row) => {
          const fid = row.getAttribute('data-fid');
          const finding = groups.all.find((f) => f._fid === fid);
          if (!finding) return;
          const pick = () => {
            AppStore.select({ ws: 'signoff', kind: 'finding', id: fid, item: finding, label: findingRuleName(finding) });
            panel.querySelectorAll('.so-finding-row').forEach((r) => r.classList.toggle('selected', r === row));
            panel.querySelectorAll('.so-stage-grid .eds-stage-card').forEach((c) => c.classList.remove('selected'));
          };
          row.addEventListener('click', (ev) => {
            if (ev.target && ev.target.closest('.so-jump-btn')) return;
            pick();
          });
          row.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              pick();
            }
          });
        });

        panel.querySelectorAll('.so-jump-btn[data-fid]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const fid = btn.getAttribute('data-fid');
            const finding = groups.all.find((f) => f._fid === fid);
            if (finding) navigateToFinding(finding);
          });
        });

        bindTemplateDrawerEvents(panel);
      },
      renderInspector(sel, ctx) {
        const rep = state.vcs.ciReport;
        const signoff = deriveSignoffInfo(rep);
        if (sel && sel.ws === 'signoff' && sel.kind === 'finding' && sel.item) {
          return renderFindingInspector(sel.item, rep, ctx);
        }
        if (sel && sel.ws === 'signoff' && sel.kind === 'stage' && sel.item) {
          return renderStageInspector(sel.item, rep, ctx);
        }
        return renderDefaultSignoffInspector(rep, signoff, ctx);
      },
      bindInspector(body, sel) {
        const btnJump = body.querySelector('#btnInsSoJump');
        if (btnJump && sel && sel.item) {
          btnJump.addEventListener('click', () => navigateToFinding(sel.item));
        }
        const btnFilter = body.querySelector('#btnInsSoFilterStage');
        if (btnFilter && sel && sel.kind === 'stage') {
          btnFilter.addEventListener('click', () => {
            ui.stageFilter = ui.stageFilter === sel.id ? null : sel.id;
            Router.refreshActive();
          });
        }
        const btnPhy = body.querySelector('#btnInsSoOpenPhysics');
        if (btnPhy) {
          btnPhy.addEventListener('click', () => Router.navigate('physics'));
        }
        const btnRev = body.querySelector('#btnInsSoOpenReview');
        if (btnRev) {
          btnRev.addEventListener('click', () => Router.navigate('review'));
        }
      },
    });

    function bindTemplateDrawerEvents(panel) {
      const btnClose = panel.querySelector('#btnSoCloseTpl');
      if (btnClose) {
        btnClose.addEventListener('click', () => {
          state.vcs.ciTplOpen = false;
          Router.refreshActive();
        });
      }
      const btnCopy = panel.querySelector('#btnSoCopyManifest');
      if (btnCopy) {
        btnCopy.addEventListener('click', async () => {
          const txt = state.vcs.ciTemplates && state.vcs.ciTemplates.manifest_yaml;
          if (!txt) return;
          const ok = await copyTextToClipboard(txt);
          showBanner(ok ? '已复制 eprjphys.yaml 模板内容。' : '复制失败。', ok ? 'ok' : 'warn');
        });
      }
      const btnDl = panel.querySelector('#btnSoDlManifest');
      if (btnDl) {
        btnDl.addEventListener('click', () => {
          const txt = state.vcs.ciTemplates && state.vcs.ciTemplates.manifest_yaml;
          if (txt) downloadTextBlob(txt, 'eprjphys.yaml', 'text/yaml;charset=utf-8');
        });
      }
      panel.querySelectorAll('.so-dl-wf[data-wf]').forEach((b) => {
        b.addEventListener('click', () => {
          const wfPath = b.getAttribute('data-wf');
          const txt = state.vcs.ciTemplates && state.vcs.ciTemplates.workflows && state.vcs.ciTemplates.workflows[wfPath];
          if (txt) downloadTextBlob(txt, (wfPath || 'ci.yml').split('/').pop(), 'text/yaml;charset=utf-8');
        });
      });
    }
  })();
