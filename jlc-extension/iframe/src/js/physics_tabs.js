  function isLayoutFinding(f) {
    if (!f || typeof f !== 'object') return false;
    const cat = String(f.category || '').toLowerCase();
    if (cat === 'layout') return true;
    const code = String(f.rule_code || f.rule_id || f.code || '');
    return code.startsWith('LAY_');
  }

  function classifyLayoutFindingBadge(f) {
    const code = String((f && (f.rule_code || f.rule_id || f.code)) || '');
    if (code === 'LAY_POUR_NECK') return '铺铜颈缩';
    if (code.startsWith('LAY_DECOUPLING_')) return '电源去耦';
    if (code.startsWith('LAY_PROTECTION_')) return '接口保护';
    if (code.startsWith('LAY_FEEDBACK_')) return '反馈耦合';
    if (code === 'LAY_THERMAL_VIAS') return '散热焊盘';
    if (code === 'LAY_SENSITIVE_CLEARANCE') return '敏感器件间距';
    if (code.startsWith('LAY_CRYSTAL_')) return '晶振禁布区';
    if (code === 'LAY_SHUNT_SHARED') return '开尔文采样';
    if (code === 'LAY_PAD_SPOKES') return '热焊盘载流';
    return '布局布线';
  }

  function issueFilterState(tab, netName) {
    const scope = JSON.stringify([state.boardToken, state.geometryHash, tab === 'overview' ? netName : '']);
    if (!state.issueFilters) AppStore.patchUi({ issueFilters: {} }, { silent: true });
    const filters = state.issueFilters;
    if (filters[tab]?.scope !== scope) filters[tab] = { scope, kind: '', net: '', q: '', severity: '' };
    return filters[tab];
  }

  function issueOptions(entries, placeholder, selected) {
    const options = new Map(entries.filter(([value,label]) => value && label));
    if (selected && !options.has(selected)) options.set(selected, selected);
    const collator = new Intl.Collator('zh-CN', {numeric:true});
    return '<option value="">' + placeholder + '</option>' +
      [...options].sort((a,b) => collator.compare(a[1], b[1]))
        .map(([value, label]) => '<option value="' + escapeHtml(value) + '"' +
          (selected === value ? ' selected' : '') + '>' + escapeHtml(label) + '</option>').join('');
  }

  function issueFiltersHtml(filter, kinds, nets, opts) {
    const o = opts || {};
    const searchHtml = o.includeSearch
      ? '<input type="search" class="num-input phy-tbl-search" data-issue-search aria-label="' +
          escapeHtml(o.searchPlaceholder || '搜索网络、层或说明…') + '" placeholder="' +
          escapeHtml(o.searchPlaceholder || '搜索网络、层或说明…') + '" value="' + escapeHtml(filter.q || '') + '" />'
      : '';
    const sevHtml = o.includeSeverity
      ? '<select class="dx-select" data-issue-filter="severity" aria-label="严重度">' +
          '<option value="">全部严重度</option>' +
          '<option value="error"' + (filter.severity === 'error' ? ' selected' : '') + '>严重</option>' +
          '<option value="warn"' + (filter.severity === 'warn' ? ' selected' : '') + '>警告</option>' +
          '<option value="ok"' + (filter.severity === 'ok' ? ' selected' : '') + '>通过</option>' +
        '</select>'
      : '';
    return searchHtml + sevHtml +
      '<label>问题类型 <select class="dx-select" data-issue-filter="kind">' +
      issueOptions(kinds, '全部问题类型', filter.kind) + '</select></label>' +
      '<label>网络 <select class="dx-select mono" data-issue-filter="net">' +
      issueOptions(nets.map(n => [n,n]), '全部网络', filter.net) + '</select></label>' +
      '<button type="button" class="btn btn-xs" data-issue-reset>重置</button>';
  }

  function bindIssueFilters(body, filter, refresh) {
    const selects = body.querySelectorAll('[data-issue-filter]');
    selects.forEach(el => {
      el.title = el.selectedOptions[0]?.textContent || '';
      el.onchange = () => {
        filter[el.dataset.issueFilter] = el.value;
        el.title = el.selectedOptions[0]?.textContent || '';
        refresh();
      };
    });
    const inlineSearch = /** @type {HTMLInputElement | null} */ (body.querySelector('[data-issue-search]'));
    if (inlineSearch) {
      let timer = null;
      inlineSearch.oninput = () => {
        clearTimeout(timer);
        const selStart = inlineSearch.selectionStart;
        const selEnd = inlineSearch.selectionEnd;
        filter.q = inlineSearch.value;
        timer = setTimeout(() => {
          refresh();
          const next = /** @type {HTMLInputElement | null} */ (body.querySelector('[data-issue-search]'));
          if (next) {
            try {
              next.focus({ preventScroll: true });
              if (typeof selStart === 'number') next.setSelectionRange(selStart, selEnd ?? selStart);
            } catch (_e) {}
          }
        }, 120);
      };
    }
    const clear = body.querySelector('[data-issue-reset]');
    if (clear) clear.onclick = () => {
      Object.assign(filter, { kind:'', net:'', q:'', severity:'' });
      selects.forEach(el => { el.value = ''; el.title = ''; });
      if (inlineSearch) inlineSearch.value = '';
      const search = body.querySelector('#splitsFeedSearch');
      if (search) search.value = '';
      refresh(true);
    };
  }

  function issueParameters(row, overview = false) {
    const parts = [row.rule_code];
    if (!overview) parts.push(row.measured_text, row.limit_text && '判定阈值 ' + row.limit_text);
    if (row.length_mm != null) parts.push('跨距 ' + fmtNum(row.length_mm, 3) + ' mm');
    if (row.ref_layer) parts.push('参考层 ' + formatLayerDisplay(row.ref_layer, row.ref_layer_display));
    if (row.x_mm != null && row.y_mm != null) parts.push('位置 (' + fmtNum(row.x_mm,3) + ', ' + fmtNum(row.y_mm,3) + ') mm');
    return escapeHtml(parts.filter(Boolean).join(' · '));
  }

  function formatEnvelopeMeshBadge(env) {
    const meshStatus = env && env.mesh_check && env.mesh_check.status;
    if (meshStatus === 'converged') {
      return '<span class="badge ok">网格已收敛</span>';
    }
    if (meshStatus === 'unresolved' || (env && env.status === 'mesh_unresolved')) {
      return '<span class="badge warn">网格未收敛</span>';
    }
    if (env && env.status === 'role_conflict') {
      return '<span class="badge warn">方向冲突</span>';
    }
    if (meshStatus === 'not_required') {
      return '<span class="badge info">常规网格</span>';
    }
    if (env && env.status === 'unrated') {
      return '<span class="badge warn">暂未评级</span>';
    }
    return '<span class="badge info">初筛估算</span>';
  }

  function formatEnvelopeLimiterBadge(branch) {
    const key = String((branch && (branch.limiter || branch.status)) || '');
    if (key === 'drop') return '<span class="badge warn">压降</span>';
    if (key === 'via') return '<span class="badge err">过孔温升</span>';
    if (key === 'thermal_neck') return '<span class="badge warn">铜段温升</span>';
    if (key === 'disconnected') return '<span class="badge err">未连通</span>';
    if (key === 'terminal_overlap') return '<span class="badge warn">焊盘重叠</span>';
    if (key === 'missing_pad') return '<span class="badge warn">缺焊盘</span>';
    if (key === 'mesh_unresolved') return '<span class="badge warn">网格未收敛</span>';
    return '<span class="badge info">' + escapeHtml(key || '—') + '</span>';
  }

  function hasEnvelopePoint(bn) {
    return bn && [bn.x_mm, bn.y_mm].every(n =>
      (typeof n === 'number' || (typeof n === 'string' && n.trim())) && Number.isFinite(Number(n)));
  }

  function formatEnvelopeBottleneck(branch) {
    const bn = branch && branch.bottleneck;
    if (bn && typeof bn === 'object') {
      const parts = [];
      if (bn.layer) parts.push(formatLayerDisplay(bn.layer));
      if (hasEnvelopePoint(bn)) {
        parts.push('(' + fmtNum(bn.x_mm, 1) + ', ' + fmtNum(bn.y_mm, 1) + ' mm)');
      }
      if (bn.kind === 'via') {
        const viaTag = bn.via_id ? String(bn.via_id) : '过孔';
        const drillTag = bn.drill_mm != null && Number.isFinite(Number(bn.drill_mm))
          ? ' 孔 ' + fmtNum(bn.drill_mm, 2) + ' mm'
          : '';
        parts.push(viaTag + drillTag);
      } else if (bn.width_mm != null && Number.isFinite(Number(bn.width_mm))) {
        parts.push('宽 ' + fmtNum(bn.width_mm, 2) + ' mm');
      }
      if (parts.length > 0) return parts.join(' · ');
    }
    return (branch && branch.summary_zh) ? String(branch.summary_zh) : '—';
  }

  function renderSafeCurrentEnvelopeCard(env, netName) {
    if (!env || typeof env !== 'object') return '';
    const branches = Array.isArray(env.branches) ? env.branches : [];
    const titleNet = env.net || netName || '';
    const summaryText = envelopeSummaryText(env);
    const meshBadge = formatEnvelopeMeshBadge(env);

    const rowsHtml = branches.length > 0
      ? '<table class="sce-table"><thead><tr><th>支路</th><th>类型</th><th>单支路铜路阈值</th><th>受限项</th><th>瓶颈位置</th></tr></thead><tbody>' +
        branches.map((b, idx) => {
          const bn = b && b.bottleneck;
          const canLoc = hasEnvelopePoint(bn);
          const imaxStr = (b && b.i_max_a != null && Number.isFinite(Number(b.i_max_a)))
            ? EDS.currents([b.i_max_a])
            : '—';
          const roleChip = b && b.external
            ? '<span class="sce-role-chip sce-role-ext">外接</span>'
            : '<span class="sce-role-chip sce-role-onboard">板载</span>';
          const targetId = 'sce_' + titleNet + '_' + idx + '_' + (b?.ref || '');
          const active = canLoc && state.activeTarget?.id === targetId;
          const rowCls = 'sce-branch-row' + (canLoc ? ' row-clickable' : '') + (active ? ' row-active' : '');
          const attrs = canLoc ? ' data-target-id="' + escapeHtml(targetId) + '" tabindex="0" title="单击定位瓶颈位置"' : '';
          return '<tr class="' + rowCls + '" data-branch-idx="' + idx + '"' + attrs + '>' +
            '<td class="mono">' + escapeHtml((b && b.ref) || '—') + '</td>' +
            '<td>' + roleChip + '</td>' +
            '<td class="mono sce-imax">' + escapeHtml(imaxStr) + '</td>' +
            '<td>' + formatEnvelopeLimiterBadge(b) + '</td>' +
            '<td class="mono sce-bottleneck">' + escapeHtml(formatEnvelopeBottleneck(b)) + '</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>'
      : '';

    const q = env.question;
    const questionHtml = (q && typeof q === 'object' && q.text_zh && !state.envelopeQuestionDismissed)
      ? '<div id="sceQuestionBar" class="sce-question-bar">' +
        '<span class="sce-question-text">' + escapeHtml(q.text_zh) + '</span>' +
        '<span class="sce-question-actions">' +
        '<button id="btnSceConfirmSafe" type="button" class="btn btn-xs" data-sce-action="dismiss">收起提示</button>' +
        '<button id="btnSceEnterCurrent" type="button" class="btn btn-xs btn-primary" data-sce-action="enter-current">填写总负载…</button>' +
        '</span>' +
        '</div>'
      : '';

    const budget = env.power_budget;
    const sources = (env.source_refs || []).join('、');
    const metric = (label, value) => '<span>' + label + '<strong>' +
      escapeHtml(Number.isFinite(value) ? EDS.currents([value]) : '待确认') + '</strong></span>';
    const margin = budget?.margin_a;
    const metrics = '<div class="sce-metrics">' +
      metric('可用电流', budget?.capacity_a) + metric(budget?.estimated_onboard_a != null ? '板载估计' : '工况负载',
        env.operating_current_a ?? budget?.estimated_onboard_a) +
      metric(margin < 0 ? '缺口' : '剩余裕量', margin < 0 ? -margin : margin) + '</div>';
    const reasons = [
      sources && '供电端 ' + sources,
      budget?.estimated_onboard_a != null && '板载估计来自电源拓扑，不含外接负载，未用于超限判定。',
      env.supply_limit_a != null && '供电预算 ' + EDS.currents([env.supply_limit_a]),
      budget?.missing_limit_refs?.length && '待确认器件限值 ' + budget.missing_limit_refs.join('、'),
      budget?.capacity_a != null && '按当前负载比例比较供电预算、器件限值与铜路约束，取最小值。余量仅适用于相同比例。',
      ...(env.limit_violations || []),
      rowsHtml && '下表为各支路单独取电时的铜路估算值，不能相加或作为整网供电能力。',
    ].filter(Boolean).map(line => '<div>' + escapeHtml(line) + '</div>').join('');
    const open = !summaryText || state.activeTarget?.id?.startsWith('sce_');
    const edit = ['unknown','allocation_sensitive'].includes(env.decision)
      ? '<button type="button" class="btn btn-xs" id="btnSceBudget">补充供电与负载参数</button>' : '';

    return '<div id="safeCurrentEnvelopeCard" class="sce-card">' +
      '<div class="sce-card-head">' +
      '<span class="sce-card-title">供电能力与裕量' + (titleNet ? ' · <span class="mono">' + escapeHtml(titleNet) + '</span>' : '') + '</span>' +
      '<span class="sce-card-badges">' + meshBadge + '</span>' +
      '</div>' +
      (summaryText ? '<div class="sce-summary">' + escapeHtml(summaryText) + '</div>' : '') +
      metrics + edit +
      '<details class="sce-details"' + (open ? ' open' : '') + '><summary>为什么</summary>' +
      reasons + rowsHtml + questionHtml + '</details>' +
      '</div>';
  }

  function bindSafeCurrentEnvelopeCard(body, env, netName) {
    if (!body || !env || typeof env !== 'object') return;
    const branches = Array.isArray(env.branches) ? env.branches : [];
    const sceTable = body.querySelector('.sce-table');
    if (sceTable && typeof InspectableItems !== 'undefined' && InspectableItems &&
        typeof InspectableController !== 'undefined' && InspectableController) {
      InspectableController.bindList(
        sceTable,
        (row) => {
          if (!row || !row.hasAttribute('data-target-id')) return null;
          const idx = Number(row.dataset.branchIdx);
          const branch = branches[idx];
          if (!branch || !hasEnvelopePoint(branch.bottleneck)) return null;
          return InspectableItems.from('envelope_branch', branch, {
            index: idx,
            net: branch.bottleneck.net || env.net || netName,
            refdes: branch.ref,
            targetId: row.dataset.targetId,
          });
        },
        { rowSelector: 'tr.sce-branch-row[data-target-id]' }
      );
    } else {
      body.querySelectorAll('tr.sce-branch-row[data-target-id]').forEach((tr) => {
        const branch = branches[Number(tr.dataset.branchIdx)];
        const bn = branch?.bottleneck;
        if (!hasEnvelopePoint(bn)) return;
        const locate = () => locateTarget(bn, {
          mode: 'internal',
          net: bn.net || env.net || netName,
          targetId: tr.dataset.targetId,
          // The envelope solver uses a Unicode arrow, the canvas expects "->".
          layer: String(bn.layer || '').replaceAll('→', '->'),
          refdes: branch.ref,
          label: '承载力瓶颈 ' + (branch.ref || ''),
        });
        tr.addEventListener('click', (event) => {
          if (event.detail <= 1 && !event.target.closest('button')) locate();
        });
        tr.addEventListener('keydown', (event) => {
          if (event.target !== tr || !['Enter', ' '].includes(event.key)) return;
          event.preventDefault();
          if (!event.repeat) locate();
        });
      });
    }

    body.querySelector('#btnSceBudget')?.addEventListener('click', () => {
      if (!state.intentOpen) $('btnIntentToggle').click();
      $('intentDrawer')?.scrollIntoView({block:'nearest'});
    });
    const btnSafe = body.querySelector('#btnSceConfirmSafe');
    if (btnSafe) {
      btnSafe.addEventListener('click', () => {
        AppStore.patchUi({ envelopeQuestionDismissed: true }, { silent: true });
        renderRightPane();
        showBanner('已收起提示，未更改负载或判定。', 'info');
      });
    }
    const btnEnter = body.querySelector('#btnSceEnterCurrent');
    if (btnEnter) {
      btnEnter.addEventListener('click', () => {
        const inp = $('inputCurrent');
        if (inp) {
          inp.focus();
          inp.select();
          const onKey = (ev) => {
            if (ev.key === 'Enter') {
              inp.removeEventListener('keydown', onKey);
              handleAnalyze({ forceRefresh: false });
            }
          };
          inp.addEventListener('keydown', onKey);
        }
        showBanner('上方填写整条电源轨的总负载 (A)。单个接口电流请在负载配置中填写。', 'info');
      });
    }
  }

  function focusFirstOverviewRow() {
    const body = $('rightBody');
    const first = /** @type {HTMLButtonElement} */ (body.querySelector('.phy-table-overview [data-finding-locate]:enabled'));
    body.scrollTop = 0;
    if (first) first.click();
    else {
      AppStore.patchUi({ activeTarget: null }, { silent: true });
      AppStore.clearSelection('physics');
      scheduleHeatmapRender();
    }
  }

  function renderRightPane() {
    const body = $('rightBody');
    if (!body) return;
    if (typeof PhysicsPanel !== 'undefined') PhysicsPanel.beforeResults(body);
    renderRightPaneContent(body);
    EDS.annotateTerms?.(body);
  }

  function renderLoopDropSummary(analysis) {
    const summary = analysis.summary || {};
    const parts = [];
    if (analysis.loop_ir && typeof analysis.loop_ir === 'object') {
      const li = analysis.loop_ir;
      // Global maxima may occur at different locations. Only display a
      // breakdown when both drops belong to the same load.
      const load = li.component_drops?.find(c => c.refdes === li.worst_component_refdes);
      const total = li.loop_drop_mv ?? summary.loop_drop_mv;
      if (li.gnd_return_open || total == null || !Number.isFinite(Number(total))) {
        parts.push('<span class="badge warn">地回路未求解</span> 请检查回流网络及端子连接。');
      } else if (load) {
        parts.push(
          '<span class="badge info">含地回路压降</span> 最差器件 ' + escapeHtml(load.refdes) +
          ' · 电源 ' + fmtNum(load.power_drop_mv, 3) + ' mV · 地弹 ' + fmtNum(load.gnd_bounce_mv, 3) +
          ' mV · 回路总压降 <strong>' + fmtNum(load.loop_drop_mv, 3) + ' mV</strong>' +
          (load.effective_supply_v != null ? ' · 有效供电 ' + fmtNum(load.effective_supply_v, 4) + ' V' : '') +
          (load.gnd_return_matched === false || li.ground_return_estimated ? '（含估算回流端）' : '')
        );
        if (li.thermal_feedback) {
          parts.push(' · 供电铜损 ' + fmtNum(li.supply_joule_power_w * 1000, 3) +
            ' mW · 回流铜损 ' + fmtNum(li.ground_joule_power_w * 1000, 3) +
            ' mW · 合计 ' + fmtNum(li.total_loop_joule_power_w * 1000, 3) + ' mW');
        }
      } else {
        const estimate = li.drop_basis === 'separate_maxima' || li.degraded_reason;
        parts.push('<span class="badge info">含地回路压降</span> ' +
          (estimate ? '电源与地各自峰值之和（估算）' : '回路总压降') +
          ' <strong>' + fmtNum(total, 3) + ' mV</strong>');
      }
    } else if (summary.loop_drop_mv != null && Number.isFinite(Number(summary.loop_drop_mv))) {
      parts.push(
        '<span class="badge info">含地回路压降</span> 回路总压降 <strong>' +
        fmtNum(summary.loop_drop_mv, 3) + ' mV</strong>'
      );
    }
    return parts.join('');
  }

  function renderRightPaneContent(body) {
    body._disposeSplits?.();
    EDS.bindResultHover?.(body);
    const railsHdr = $('railsTabHeader');
    if (railsHdr) {
      railsHdr.style.display = state.activeRightTab === 'rails' && state.railScanReport ? 'flex' : 'none';
    }
    updateOverviewTabBadge();
    updateRailsTabBadge();
    updateImpedanceTabBadge();
    if (state.railScanRun) renderRailScanProgress();

    if (state.activeRightTab === 'rails') {
      renderRailsScanTab(body);
      return;
    }

    const progress = state.analysisProgress;
    const waitingFor = progress && pendingAnalysisTab(state.activeRightTab);
    if (waitingFor) {
      const stage = (progress.stages || []).find((s) => s.id === waitingFor);
      const labels = {
        dc_ir_vias: '直流压降与载流', return_path: '跨分割回流',
        rail_patches: '补孔建议', impedance: '高速阻抗',
      };
      const fraction = stage?.fraction ?? stage?.subprogress;
      const percent = Number.isFinite(fraction) ? Math.round(fraction * 100) + '%' :
        '总进度 ' + Math.round(progress.percent || 0) + '%';
      const note = progress.stopped ? '已停止，尚无此项结论。' :
        percent + ' · ' + ProgressiveRunner.formatEta(progress.eta_ms);
      body.innerHTML = '<div class="phy-stage-wait" role="status"><strong>' +
        escapeHtml(stage?.label_zh || labels[waitingFor]) + (progress.stopped ? ' · 未完成' : ' · 计算中…') +
        '</strong><div>' + escapeHtml(note) + '</div></div>';
      return;
    }

    if (!state.analysis) {
      renderEmptyOnboarding(body);
      return;
    }

    if (state.activeRightTab === 'impedance') {
      renderImpedanceTab(body);
      return;
    }
    const loopSummary = state.activeRightTab === 'overview' ? renderLoopDropSummary(state.analysis) : '';
    if (typeof PhysicsPanel !== 'undefined' && PhysicsPanel.renderResults(body, loopSummary)) return;

    const tab = state.activeRightTab;
    const summary = state.analysis.summary || {};
    const counts = summary.counts || {};
    const netName = summary.net || $('railSelect').value;

    // ===== Tab 1: EasyEDA Pro DRC-Style Overview =====
    if (tab === 'overview') {
      const standard = typeof PhysicsPanel !== 'undefined' && PhysicsPanel.standard();
      const allFindings = standard
        ? PhysicsPanel.findings() : Array.isArray(state.analysis.findings)
        ? state.analysis.findings
        : buildFallbackFindings(state.analysis, netName);
      const severity = f => normalizeSeverity(f.severity_level, f.severity);
      const visibleFindings = state.hidePassed
        ? allFindings.filter((f) => severity(f) !== 'ok')
        : allFindings;
      const hiddenFindingsCount = allFindings.length - visibleFindings.length;
      const layoutCount = visibleFindings.filter(isLayoutFinding).length;
      const isElectrical = f => !isLayoutFinding(f) && (!standard || f.category !== 'return_path');
      const electricalCount = visibleFindings.filter(isElectrical).length;
      const activeFilter = state.overviewFindingFilter || 'all';
      const matches = { error: f => severity(f) === 'error', warn: f => severity(f) === 'warn',
        layout: isLayoutFinding, electrical: isElectrical };
      const grouped = matches[activeFilter] ? visibleFindings.filter(matches[activeFilter]) : visibleFindings;
      const ruleNameMap = {
        ir_drop:'压降与载流', via:'过孔载流', thermal:'温升风险', device_thermal:'器件结温',
        return_path:'地平面跨分割', layout:'布局布线',
      };
      const splitTypes = { SI_SPLIT_CROSSING:'split_crossing', SI_ANTIPAD_VOID:'antipad_void', SI_MISSING_STITCH:'layer_transition' };
      const issueKind = f => {
        if (isLayoutFinding(f)) return classifyLayoutFindingBadge(f);
        if (f.rule_code === 'PHY_DEVICE_TJ') return f.rule || '器件结温';
        const kind = f.kind || splitTypes[f.rule_code];
        if (f.category === 'return_path' && kind) return f.kind_label || translateSplitKind(kind);
        return f.rule || ruleNameMap[f.category] || '物理预检';
      };
      const filter = issueFilterState(tab, netName);
      const tblCtrl = typeof PhysicsTableController !== 'undefined' ? PhysicsTableController : null;
      const ovSortState = tblCtrl ? tblCtrl.getState('overview', { scopeExtra: netName, defaultSort: { key: '', dir: 'desc' } }) : { sort: { key: '', dir: 'desc' } };
      const waiverOfFinding = (f) => {
        if (typeof WaiverPopover === 'undefined' || !WaiverPopover) return null;
        return WaiverPopover.matchWaiver(WaiverPopover.resolveWaiverTarget(f, 'finding', {
          net: f.net || netName,
          refdes: f.refdes || f.component,
        }));
      };
      const ovObjTitle = (f) => (f.rule_code === 'PHY_DEVICE_TJ' && (f.refdes || f.component))
        ? ((f.refdes || f.component) + (f.net ? ' · ' + f.net : ''))
        : (f.net || f.refdes || f.component || netName);
      let findings = grouped.filter(f => {
        if (state.hideWaived && waiverOfFinding(f)) return false;
        if (filter.kind && issueKind(f) !== filter.kind) return false;
        if (filter.net && (f.net || netName) !== filter.net) return false;
        if (filter.q && tblCtrl) {
          const sum = typeof findingSummary === 'function' ? findingSummary(f) : { title: '', why: '' };
          if (!tblCtrl.matchesQuery(filter.q, [
            ovObjTitle(f), f.net, f.refdes, f.component, f.layer, f.layer_display,
            f.rule_code, f.rule, issueKind(f), sum.title, sum.why, f.message,
          ])) return false;
        }
        return true;
      });
      const ovColumns = [
        { key: 'severity', label: '严重度', type: 'severity', defaultDir: 'desc', sortValue: (f) => severity(f) },
        { key: 'rule', label: '检查项', type: 'string', defaultDir: 'asc', sortValue: (f) => issueKind(f) },
        { key: 'object', label: '对象 (网络 · 层)', type: 'string', defaultDir: 'asc', sortValue: (f) => ovObjTitle(f) },
        { key: 'description', label: '问题说明', type: 'string', defaultDir: 'asc', sortValue: (f) => (typeof findingSummary === 'function' ? findingSummary(f).title : (f.title || f.message || '')) },
        {
          key: 'position', label: '位置 (mm)', type: 'number', defaultDir: 'asc',
          sortValue: (f) => {
            const pt = typeof findingPoint === 'function' ? findingPoint(f) : null;
            return pt ? pt[0] : null;
          },
        },
      ];
      if (tblCtrl) findings = tblCtrl.sortRows(findings, ovColumns, ovSortState.sort);

      const targetIdFor = f => String(f.id || ('f_' + allFindings.indexOf(f)));
      const health = summary.health_level || (
        visibleFindings.some((f) => severity(f) === 'error') ? 'error'
        : visibleFindings.some((f) => severity(f) === 'warn') ? 'warn' : 'ok'
      );
      const healthLabel = health === 'error' ? '发现高风险项' : health === 'warn' ? '存在待优化项' : summary.safe_current_envelope?.decision === 'unknown' ? '供电能力待核实' : '检查通过';
      const envelope = summary.safe_current_envelope;
      const overallText = envelope?.summary_zh && ['exceeds', 'allocation_sensitive'].includes(envelope.decision)
        ? envelopeSummaryText(envelope) : visibleFindings.length
        ? '共 ' + visibleFindings.length + ' 项检查结果，单击条目可在当前画布定位。'
        : envelope?.summary_zh ? envelopeSummaryText(envelope) : '当前检查范围内无待处理问题。';

      const compOverviewHtml = state.comparisonResult
        ? renderComparisonCardHtml(state.comparisonResult, 'post_patch')
        : '';

      const p3Parts = [];
      if (loopSummary) p3Parts.push(loopSummary);
      if (state.analysis.roi_refinement && typeof state.analysis.roi_refinement === 'object') {
        const rr = state.analysis.roi_refinement;
        const isCoupled = rr.bc_mode === 'schur' || rr.coupled_sink_drop_mv != null;
        const cVal = isCoupled && rr.coarse_sink_drop_mv != null ? rr.coarse_sink_drop_mv : rr.coarse_max_ir_drop_mv;
        const rVal = isCoupled && rr.coupled_sink_drop_mv != null ? rr.coupled_sink_drop_mv : rr.refined_max_ir_drop_mv;
        p3Parts.push(
          '<span class="badge info">' + (isCoupled ? '双向耦合精算' : '热点区域精算') + '</span> ' +
          '粗网格 ' + fmtNum(cVal, 1) + ' mV → ' + (isCoupled ? '耦合后 ' : '局部细网格 ') + '<strong>' +
          fmtNum(rVal, 1) + ' mV</strong>' +
          (rr.dx_fine_mm ? ' (dx=' + fmtNum(rr.dx_fine_mm, 2) + ' mm)' : '')
        );
      }
      const djList = Array.isArray(state.analysis.device_junctions)
        ? state.analysis.device_junctions
        : (Array.isArray(state.analysis.electro_thermal?.device_junctions) ? state.analysis.electro_thermal.device_junctions : []);
      const maxTjVal = state.analysis.max_junction_temp_c ?? summary.max_junction_temp_c ??
        (djList.length ? Math.max(...djList.map((d) => Number(d?.junction_temp_c)).filter(Number.isFinite)) : null);
      const rawOverDevs = Array.isArray(state.analysis.over_temp_devices) && state.analysis.over_temp_devices.length
        ? state.analysis.over_temp_devices
        : djList.filter((d) => d && d.over_temp);
      const overRefs = rawOverDevs.map((d) => typeof d === 'string' ? d : (d?.refdes || '')).filter(Boolean);
      if (djList.length > 0 || overRefs.length > 0 || (maxTjVal != null && Number.isFinite(Number(maxTjVal)))) {
        p3Parts.push(
          '<span class="badge ' + (overRefs.length > 0 ? 'err' : 'info') + '">器件 2R 结温</span> ' +
          (maxTjVal != null && Number.isFinite(Number(maxTjVal))
            ? '最高结温 <strong>' + fmtNum(maxTjVal, 1) + ' °C</strong>'
            : ('已评估 ' + djList.length + ' 个器件')) +
          (overRefs.length > 0 ? ' · 超温器件 <strong>' + escapeHtml(overRefs.join(', ')) + '</strong>' : '')
        );
      }
      const phase3Html = p3Parts.length > 0
        ? '<div class="list-meta-bar" style="flex-wrap:wrap;gap:6px 12px;">' +
          p3Parts.map((seg) => '<span>' + seg + '</span>').join('') + '</div>'
        : '';

      const safeEnvelopeHtml = summary.safe_current_envelope && !standard
        ? renderSafeCurrentEnvelopeCard(summary.safe_current_envelope, netName)
        : '';

      const filterPills = [
        { key: 'all', label: standard ? '已载入' : '全部', count: visibleFindings.length },
        { key: 'error', label: '严重', count: visibleFindings.filter(f => severity(f) === 'error').length },
        { key: 'warn', label: '警告', count: visibleFindings.filter(f => severity(f) === 'warn').length },
        { key: 'electrical', label: '电热与压降', count: electricalCount },
        { key: 'layout', label: '布局布线', count: layoutCount },
      ];
      const filterStripHtml =
        '<div id="overviewFilterStrip" class="overview-filter-strip issue-filters" role="group" aria-label="问题分类筛选">' +
        filterPills.map((fp) => {
          const isAct = activeFilter === fp.key;
          return '<button type="button" class="overview-filter-pill' + (isAct ? ' active' : '') +
            '" data-overview-filter="' + fp.key + '" aria-pressed="' + (isAct ? 'true' : 'false') + '">' +
            escapeHtml(fp.label) + '<span class="overview-filter-cnt">' + fp.count + '</span></button>';
        }).join('') +
        issueFiltersHtml(filter, grouped.map(issueKind).map(k => [k,k]), grouped.map(f => f.net || netName), { includeSearch: true, searchPlaceholder: '搜索网络、规则或说明…' }) +
        '<span class="phy-tbl-counter mono">显示 ' + findings.length + ' / ' + grouped.length + ' 项</span>' +
        '<button type="button" id="btnExportOverviewCsv" class="btn btn-xs meta-export-btn"' + (findings.length === 0 ? ' disabled' : '') + ' title="导出当前筛选的问题总览表为 CSV">导出 CSV</button>' +
        '</div>';

      const paramStaleNotice = typeof getPhysicsParamsStaleReason === 'function' ? getPhysicsParamsStaleReason() : null;
      const boardStaleNotice = state.boardDirty ? '画布已变更，当前显示上次计算结果，点击「同步并检查」更新。' : null;
      const headHtml =
        safeEnvelopeHtml +
        (standard && !progress && !paramStaleNotice && !boardStaleNotice ? '' : '<div class="overview-head">' +
        '<div class="overview-head-row">' +
        (boardStaleNotice ? '<span class="badge warn">画布已变更</span><span>当前显示上次计算结果，点击「同步并检查」更新。</span>' : '') +
        (paramStaleNotice ? '<span class="badge warn">' + escapeHtml(paramStaleNotice) + '</span>' : '') +
        (progress
          ? '<span class="badge info">部分结果</span>' + (progress.stopped ? '仅显示已完成的检查项。' : '正在补全其余检查项。')
          : severityBadgeHtml(health, healthLabel) + '<span>' + escapeHtml(overallText) + '</span>') +
        '</div>' +
        '</div>') +
        phase3Html +
        compOverviewHtml + sampleImportHtml() +
        (state.sample && visibleFindings.length ? '<button type="button" class="btn btn-xs" data-preview-all>先试算全部建议</button>' : '') +
        filterStripHtml;

      const bindOverviewFilters = () => {
        const previewAll = body.querySelector('[data-preview-all]');
        if (previewAll) previewAll.addEventListener('click', () =>
          openSelectedRepairs((state.analysis.patches || []).filter(isPatchPreviewable), true));
        bindIssueFilters(body, filter, reset => {
          if (reset) AppStore.patchUi({ overviewFindingFilter: 'all' }, { silent: true });
          renderRightPane();
          focusFirstOverviewRow();
        });
        body.querySelectorAll('.overview-filter-pill').forEach((btn) => {
          btn.addEventListener('click', () => {
            AppStore.patchUi({ overviewFindingFilter: btn.getAttribute('data-overview-filter') || 'all' }, { silent: true });
            filter.kind = filter.net = '';
            renderRightPane();
            focusFirstOverviewRow();
          });
        });
      };

      if (findings.length === 0) {
        let emptyDesc;
        if (filter.kind || filter.net || filter.q || state.hideWaived) {
          emptyDesc = '没有符合当前筛选条件的检查项。';
        } else if (activeFilter === 'error' || activeFilter === 'warn') {
          emptyDesc = activeFilter === 'error' ? '当前没有严重问题。' : '当前没有警告。';
        } else if (visibleFindings.length > 0 && activeFilter === 'layout') {
          emptyDesc = '当前未检测到布局布线问题。';
        } else if (visibleFindings.length > 0 && activeFilter === 'electrical') {
          emptyDesc = '当前未检测到电热与压降问题。';
        } else if (hiddenFindingsCount > 0) {
          emptyDesc = '全部 ' + allFindings.length + ' 项检查均已通过（已隐藏 ' + hiddenFindingsCount + ' 项，取消勾选右上角「隐藏已通过」可查看明细）。';
        } else {
          emptyDesc = '当前未发现需要整改的压降、过孔过载、跨分割或布线问题。';
        }
        if (progress) {
          emptyDesc = progress.stopped ? '检查已中断，此项尚无完整结论。' : '计算中… 其余检查结果就绪后会自动显示。';
        }
        body.innerHTML = headHtml + EDS.EmptyState({ description: emptyDesc });
        const btnExpOv0 = body.querySelector('.btn-export-html');
        if (btnExpOv0) btnExpOv0.addEventListener('click', handleExportComparisonHtml);
        bindSampleImport(body);
        bindSafeCurrentEnvelopeCard(body, summary.safe_current_envelope, netName);
        bindOverviewFilters();
        return;
      }

      const ovTheadHtml = tblCtrl
        ? tblCtrl.renderHeaderRow(ovColumns, ovSortState.sort)
        : '<tr><th>严重度</th><th>检查项</th><th>对象 (网络 · 层)</th><th>问题说明</th><th>位置 (mm)</th></tr>';
      body.innerHTML =
        headHtml +
        '<table class="phy-table phy-table-overview"><colgroup><col class="col-sev"/><col class="col-rule"/><col class="col-obj"/><col class="col-desc"/><col class="col-pos"/></colgroup><thead>' + ovTheadHtml + '</thead><tbody>' +
        findings.map((f, i) => {
          const targetId = targetIdFor(f);
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const waivedCls = waiverOfFinding(f) ? ' row-waived' : '';
          const ruleLabel = f.category === 'return_path' ? issueKind(f) : f.rule || ruleNameMap[f.category] || '物理预检';
          const isLay = isLayoutFinding(f);
          const layBadge = isLay ? classifyLayoutFindingBadge(f) : '';
          const ruleCellHtml = isLay
            ? '<span class="badge lay-cat-badge">' + escapeHtml(layBadge) + '</span>'
            : escapeHtml(ruleLabel);
          const layerLabel = f.layer ? formatLayerDisplay(f.layer, f.layer_display) : '跨层/通孔';
          const fPt = typeof findingPoint === 'function' ? findingPoint(f) : null;
          const coordText = fPt
            ? '(' + fmtNum(fPt[0], 1) + ', ' + fmtNum(fPt[1], 1) + ')'
            : '-';
          const objTitle = ovObjTitle(f);
          return '<tr class="row-clickable' + activeCls + waivedCls + '" tabindex="0" data-params="' + issueParameters(f, true) + '" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td>' + severityBadgeHtml(severity(f)) + '</td>' +
            '<td>' + ruleCellHtml + '</td>' +
            '<td class="mono"><div class="cell-main">' + escapeHtml(objTitle) + '</div><div class="cell-sub">' + escapeHtml(layerLabel) + '</div></td>' +
            '<td><div class="finding-summary">' + findingGuidanceHtml(f) + findingActionsHtml(f, targetId) + '</div></td>' +
            '<td class="mono">' + escapeHtml(coordText) + '</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

      const btnExpOv = body.querySelector('.btn-export-html');
      if (btnExpOv) btnExpOv.addEventListener('click', handleExportComparisonHtml);
      const btnExpOvCsv = body.querySelector('#btnExportOverviewCsv');
      if (btnExpOvCsv) {
        btnExpOvCsv.addEventListener('click', () => {
          if (typeof PhysicsExport === 'undefined' || !PhysicsExport || !findings.length) return;
          const netSlug = PhysicsExport.sanitizeFilenameSegment(netName || state.filename || 'board', 'board');
          const sevLabel = (s) => (s === 'error' ? 'ERROR' : s === 'warn' ? 'WARNING' : 'PASS');
          const csvRows = findings.map((f) => {
            const ruleLabel = f.category === 'return_path' ? issueKind(f) : f.rule || ruleNameMap[f.category] || '物理预检';
            const isLay = isLayoutFinding(f);
            const catLabel = isLay ? classifyLayoutFindingBadge(f) : ruleLabel;
            const layerLabel = f.layer ? formatLayerDisplay(f.layer, f.layer_display) : '跨层/通孔';
            const fPt = typeof findingPoint === 'function' ? findingPoint(f) : null;
            const objTitle = (f.rule_code === 'PHY_DEVICE_TJ' && (f.refdes || f.component))
              ? ((f.refdes || f.component) + (f.net ? ' · ' + f.net : ''))
              : (f.net || f.refdes || f.component || netName);
            return [
              sevLabel(severity(f)),
              catLabel,
              objTitle || '',
              layerLabel,
              f.title || '',
              typeof findingSummary === 'function' ? findingSummary(f) : (f.explanation || f.message || ''),
              fPt && Number.isFinite(Number(fPt[0])) ? Number(Number(fPt[0]).toFixed(3)) : '',
              fPt && Number.isFinite(Number(fPt[1])) ? Number(Number(fPt[1]).toFixed(3)) : '',
              f.fix_suggestion || '',
            ];
          });
          PhysicsExport.exportCsv({
            headers: ['severity', 'category', 'object', 'layer', 'title', 'summary', 'x_mm', 'y_mm', 'fix_suggestion'],
            rows: csvRows,
            filename: 'eprjphys_' + netSlug + '_overview.csv',
          });
        });
      }

      bindSampleImport(body);
      bindSafeCurrentEnvelopeCard(body, summary.safe_current_envelope, netName);
      bindOverviewFilters();
      const overviewTable = body.querySelector('.phy-table-overview');
      if (tblCtrl && overviewTable) {
        tblCtrl.bindSortHeaders(overviewTable, ovSortState, () => renderRightPane(), {
          focusRoot: body,
          scopeSelector: '.phy-table-overview',
        });
      }
      if (overviewTable && typeof InspectableItems !== 'undefined' && InspectableItems &&
          typeof InspectableController !== 'undefined' && InspectableController) {
        InspectableController.bindList(
          overviewTable,
          (row) => {
            if (!row || row.classList.contains('sce-branch-row')) return null;
            const idx = Number(row.dataset.idx);
            const f = findings[idx];
            if (!f) return null;
            return InspectableItems.from('finding', f, { targetId: targetIdFor(f), index: idx });
          },
          { rowSelector: 'tr.row-clickable' }
        );
        overviewTable.querySelectorAll('tr.row-clickable').forEach((tr) => {
          const idx = Number(tr.dataset.idx);
          const f = findings[idx];
          if (!f) return;
          const fix = tr.querySelector('[data-finding-fix]');
          if (fix) {
            fix.addEventListener('click', (event) => {
              event.stopPropagation();
              const preview = !canLocateBoardInEda();
              openSelectedRepairs(findingPatches(f, preview), preview);
            });
          }
        });
      } else {
        body.querySelectorAll('tr.row-clickable').forEach((tr) => {
          if (tr.classList.contains('sce-branch-row')) return;
          const idx = Number(tr.dataset.idx);
          const f = findings[idx];
          if (!f) return;
          const id = targetIdFor(f);
          bindFindingActions(tr, f, id);
          if (typeof EDS !== 'undefined' && typeof EDS.bindKeyboardRow === 'function') {
            EDS.bindKeyboardRow(tr, () => selectFinding(f, id, 'finding'), {
              selectGroup: 'tr.row-clickable',
              selected: tr.classList.contains('row-active'),
            });
          } else {
            tr.addEventListener('click', (event) => {
              if (!event.target.closest('details,button')) selectFinding(f, id, 'finding');
            });
          }
        });
      }
      return;
    }

    // ===== Tab 2: Hotspots (压降与载流) =====
    if (tab === 'hotspots') {
      const allRows = state.analysis.hotspots || [];
      const activeRules = typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : {};
      const jWarnRule = Number.isFinite(Number(activeRules.jWarnAMm2)) ? Number(activeRules.jWarnAMm2) : 65;
      const jErrRule = Number.isFinite(Number(activeRules.jErrorAMm2)) ? Number(activeRules.jErrorAMm2) : 120;
      if (allRows.length === 0) {
        body.innerHTML = EDS.EmptyState({ description: '当前网络未检测到明显压降或电流密度集中热点。' });
        return;
      }
      const sevOfHs = (h) => h.severity_level || (Number(h.current_density_a_mm2 || 0) >= jErrRule ? 'error' : Number(h.current_density_a_mm2 || 0) >= jWarnRule ? 'warn' : 'ok');
      const hsTempOf = (h) => (typeof resolveHotspotTempC === 'function'
        ? resolveHotspotTempC(h)
        : (h && h.temp_c != null && Number.isFinite(Number(h.temp_c)) ? Number(h.temp_c) : null));
      const hsWaiverOf = (h) => (typeof WaiverPopover !== 'undefined' && WaiverPopover
        ? WaiverPopover.matchWaiver(WaiverPopover.resolveWaiverTarget(h, 'hotspot', { net: h.net || netName }))
        : null);

      const baseRows = state.hidePassed ? allRows.filter((h) => sevOfHs(h) !== 'ok') : allRows;
      if (baseRows.length === 0) {
        body.innerHTML = EDS.EmptyState({
          description: '全部 ' + allRows.length + ' 处压降与载流采样点均已通过（已隐藏，取消勾选右上角「隐藏已通过」可查看明细）。',
        });
        return;
      }

      const tblCtrl = typeof PhysicsTableController !== 'undefined' ? PhysicsTableController : null;
      const tabState = tblCtrl ? tblCtrl.getState('hotspots', { scopeExtra: netName, defaultSort: { key: '', dir: 'desc' } }) : { sort: { key: '', dir: 'desc' }, q: '', severity: '', layer: '' };
      const layerOpts = allRows.filter((h) => h && h.layer).map((h) => [h.layer, formatLayerDisplay(h.layer, h.layer_display)]);
      let rows = baseRows.filter((h) => {
        if (state.hideWaived && hsWaiverOf(h)) return false;
        if (tabState.severity && sevOfHs(h) !== tabState.severity) return false;
        if (tabState.layer && h.layer !== tabState.layer) return false;
        if (tabState.q && tblCtrl && !tblCtrl.matchesQuery(tabState.q, [
          h.net || netName, h.layer, h.layer_display, h.title, h.explanation, h.fix_suggestion,
        ])) return false;
        return true;
      });
      const anyHsTemp = baseRows.some((h) => hsTempOf(h) != null);
      const metricHeaderLabel = anyHsTemp ? '压降 / |J| / 温度' : '压降 / 电流密度';
      const hsColumns = [
        { key: 'rank', label: '#', type: 'number', defaultDir: 'asc', sortValue: (h, idx) => h.rank ?? (idx + 1) },
        { key: 'severity', label: '严重度', type: 'severity', defaultDir: 'desc', sortValue: (h) => sevOfHs(h) },
        { key: 'layer', label: '铜层', type: 'string', defaultDir: 'asc', sortValue: (h) => formatLayerDisplay(h.layer, h.layer_display) },
        { key: 'metric', label: metricHeaderLabel, type: 'number', defaultDir: 'desc', sortValue: (h) => Number.isFinite(Number(h.current_density_a_mm2)) ? Number(h.current_density_a_mm2) : Number(h.drop_mv) },
        { key: 'description', label: '问题说明', type: 'string', defaultDir: 'asc', sortValue: (h) => h.title || h.explanation || '' },
        { key: 'actions', label: '操作', sortable: false },
      ];
      if (tblCtrl) rows = tblCtrl.sortRows(rows, hsColumns, tabState.sort);

      const totalHs = counts.hotspots && counts.hotspots.total != null ? counts.hotspots.total : allRows.length;
      const allHsOk = baseRows.length > 0 && baseRows.every((h) => sevOfHs(h) === 'ok');
      const hiddenHs = allRows.length - baseRows.length;
      const hiddenHsNote = hiddenHs > 0 ? (' · 已隐藏 ' + hiddenHs + ' 处通过项') : '';
      const toolbarHtml = tblCtrl
        ? tblCtrl.renderToolbar({
            tabKey: 'hotspots',
            state: tabState,
            searchPlaceholder: '搜索网络、层或说明…',
            facets: [
              {
                key: 'severity',
                placeholder: '全部严重度',
                preserveOrder: true,
                options: [['error', '严重'], ['warn', '警告'], ['ok', '正常']],
              },
              {
                key: 'layer',
                placeholder: '全部铜层',
                options: layerOpts,
              },
            ],
            counterText: '显示 ' + rows.length + ' / 共 ' + totalHs + ' 处热点',
          })
        : '';
      const metaBar = allHsOk
        ? '<div class="list-meta-bar"><span>当前 ' + rows.length + ' 处采样点均未超过设定阈值（单击行在画布内预览）</span><button type="button" id="btnExportHotspotsCsv" class="btn btn-xs meta-export-btn" title="导出当前热点列表为 CSV">导出 CSV</button></div>'
        : '<div class="list-meta-bar"><span>显示 ' + rows.length + ' / 共 ' + totalHs + ' 处热点' + hiddenHsNote + '（单击行在画布内预览，点「跳转 EDA」定位到 PCB）</span><button type="button" id="btnExportHotspotsCsv" class="btn btn-xs meta-export-btn" title="导出当前热点列表为 CSV">导出 CSV</button></div>';

      if (rows.length === 0) {
        body.innerHTML = toolbarHtml + EDS.EmptyState({ description: '没有符合当前筛选条件的热点。' });
        if (tblCtrl) tblCtrl.bindToolbar(body, 'hotspots', tabState, () => renderRightPane(), { debounceMs: 120 });
        return;
      }

      const hotspotEntityAt = (i) => {
        const h = rows[i];
        if (!h || typeof InspectableItems === 'undefined' || !InspectableItems) return null;
        return InspectableItems.from('hotspot', h, { index: i, net: h.net || netName });
      };

      // Bucket original segments by layer and x, keeping the unique-match rule.
      const segments = new Map();
      for (const p of state.analysis?.patches || []) {
        if (p.net !== netName || !(isWidenPatch(p) || isShovePatch(p))) continue;
        if (!segments.has(p.layer)) segments.set(p.layer, new Map());
        const grid = segments.get(p.layer);
        for (const r of p.routes_mm || p.params?.routes_mm || []) {
          if (r.original?.length !== 5) continue;
          const [sx, sy, ex, ey, w] = r.original;
          const lo = Math.floor((Math.min(sx, ex) - w / 2 - 1e-6) / 2);
          const hi = Math.floor((Math.max(sx, ex) + w / 2 + 1e-6) / 2);
          const keys = hi - lo >= 256 || !Number.isSafeInteger(lo) || !Number.isSafeInteger(hi)
            ? ['long'] : Array.from({length: Math.max(0, hi - lo + 1)}, (_, k) => k + lo);
          for (const key of keys) {
            if (!grid.has(key)) grid.set(key, []);
            grid.get(key).push({p, sx, sy, dx: ex - sx, dy: ey - sy, w});
          }
        }
      }
      const matchingPatch = new Map();
      rows.forEach((h) => {
        const grid = segments.get(h.layer);
        if (!grid) return;
        const hits = new Set();
        for (const key of [Math.floor(h.x_mm / 2), 'long']) {
          for (const {p, sx, sy, dx, dy, w} of grid.get(key) || []) {
            const t = Math.max(0, Math.min(1, ((h.x_mm-sx)*dx + (h.y_mm-sy)*dy)/(dx*dx+dy*dy)));
            if (Math.hypot(h.x_mm-sx-t*dx, h.y_mm-sy-t*dy) <= w/2 + 1e-6) hits.add(p);
          }
        }
        if (hits.size === 1) matchingPatch.set(h, hits.values().next().value);
      });

      const hsTheadHtml = tblCtrl
        ? tblCtrl.renderHeaderRow(hsColumns, tabState.sort)
        : '<tr><th>#</th><th>严重度</th><th>铜层</th><th>' + metricHeaderLabel + '</th><th>问题说明</th><th>操作</th></tr>';

      body.innerHTML =
        metaBar + toolbarHtml +
        '<table class="phy-table phy-table-hotspots"><colgroup><col class="col-rank"/><col class="col-sev"/><col class="col-layer"/><col class="col-metric"/><col class="col-desc"/><col class="col-act"/></colgroup><thead>' + hsTheadHtml + '</thead><tbody>' +
        rows.map((h, i) => {
          const hsEnt = hotspotEntityAt(i);
          const targetId = hsEnt ? hsEnt.id : ('hs_' + (h.rank || (i + 1)) + '_' + (h.layer || ''));
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const matchedW = hsWaiverOf(h);
          const waivedCls = matchedW ? ' row-waived' : '';
          const sev = sevOfHs(h);
          const hotspotPatch = matchingPatch.get(h) || null;
          const hsTitle = h.title || h.explanation || '电流局部集中';
          const hsMergeBadge = Number(h.merged_count || 1) > 1
            ? ' <span class="badge info" title="同走线邻近热点已自动合并">合并 ' + Number(h.merged_count) + ' 处</span>'
            : '';
          const hsSub = (h.explanation && h.explanation !== hsTitle)
            ? '<div class="cell-sub">' + escapeHtml(h.explanation) + '</div>'
            : '';
          const coordText = '(' + fmtNum(h.x_mm, 1) + ', ' + fmtNum(h.y_mm, 1) + ' mm)';
          const widenBtnHtml = typeof widenAction === 'function' ? widenAction(hotspotPatch) : '';
          const actHtml = hsEnt && typeof InspectableController !== 'undefined' && InspectableController
            ? InspectableController.renderActionButtons(hsEnt, { dataIdx: i, extraHtml: widenBtnHtml, matchedWaiver: matchedW })
            : ('<button class="btn btn-xs loc-row" data-idx="' + i + '" type="button" title="' + escapeHtml(coordText) + '">定位</button>' + widenBtnHtml);
          const hsTemp = hsTempOf(h);
          const hsTempText = hsTemp != null ? (' · ' + fmtNum(hsTemp, 1) + ' °C') : '';
          return '<tr class="row-clickable' + activeCls + waivedCls + '" tabindex="0" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td class="mono">' + escapeHtml(h.rank || (i + 1)) + '</td>' +
            '<td>' + severityBadgeHtml(sev) + '</td>' +
            '<td>' + escapeHtml(formatLayerDisplay(h.layer, h.layer_display)) + '</td>' +
            '<td class="mono"><div class="cell-main">' + fmtNum(h.drop_mv, 1) + ' mV</div><div class="cell-sub">' + fmtNum(h.current_density_a_mm2, 1) + ' A/mm²' + escapeHtml(hsTempText) + '</div></td>' +
            '<td><div class="cell-main">' + escapeHtml(hsTitle) + hsMergeBadge + '</div>' +
            hsSub +
            (h.fix_suggestion ? '<div class="cell-fix">建议：' + escapeHtml(h.fix_suggestion) + '</div>' : '') +
            '</td>' +
            '<td>' + actHtml + '</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

      const btnExpOv = body.querySelector('.btn-export-html');
      if (btnExpOv) btnExpOv.addEventListener('click', handleExportComparisonHtml);
      const btnExpHsCsv = body.querySelector('#btnExportHotspotsCsv');
      if (btnExpHsCsv) {
        btnExpHsCsv.addEventListener('click', () => {
          if (typeof PhysicsExport === 'undefined' || !PhysicsExport || !rows.length) return;
          const netSlug = PhysicsExport.sanitizeFilenameSegment(netName || state.filename || 'board', 'board');
          const sevLabel = (s) => (s === 'error' ? 'ERROR' : s === 'warn' ? 'WARNING' : 'PASS');
          const numOrEmpty = (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : '');
          const headers = anyHsTemp
            ? ['rank', 'severity', 'layer', 'drop_mv', 'current_density_a_mm2', 'temp_c', 'x_mm', 'y_mm', 'merged_count', 'title', 'explanation', 'fix_suggestion']
            : ['rank', 'severity', 'layer', 'drop_mv', 'current_density_a_mm2', 'x_mm', 'y_mm', 'merged_count', 'title', 'explanation', 'fix_suggestion'];
          const csvRows = rows.map((h, i) => {
            const sev = h.severity_level || (Number(h.current_density_a_mm2 || 0) >= jErrRule ? 'error' : Number(h.current_density_a_mm2 || 0) >= jWarnRule ? 'warn' : 'ok');
            const base = [
              h.rank || (i + 1),
              sevLabel(sev),
              formatLayerDisplay(h.layer, h.layer_display),
              numOrEmpty(h.drop_mv),
              numOrEmpty(h.current_density_a_mm2),
            ];
            if (anyHsTemp) {
              const ht = hsTempOf(h);
              base.push(ht != null && Number.isFinite(Number(ht)) ? Number(ht) : '');
            }
            base.push(
              numOrEmpty(h.x_mm),
              numOrEmpty(h.y_mm),
              Number(h.merged_count || 1),
              h.title || h.explanation || '电流局部集中',
              h.explanation || '',
              h.fix_suggestion || ''
            );
            return base;
          });
          PhysicsExport.exportCsv({
            headers,
            rows: csvRows,
            filename: 'eprjphys_' + netSlug + '_hotspots.csv',
          });
        });
      }

      if (tblCtrl) {
        tblCtrl.bindToolbar(body, 'hotspots', tabState, () => renderRightPane(), { debounceMs: 120 });
        tblCtrl.bindSortHeaders(body, tabState, () => renderRightPane());
      }
      if (typeof bindWidenActions === 'function') bindWidenActions(body);
      const hsTable = body.querySelector('.phy-table-hotspots');
      if (hsTable && typeof InspectableController !== 'undefined' && InspectableController) {
        InspectableController.bindList(
          hsTable,
          (row, btn) => {
            const rawIdx = (btn && btn.getAttribute('data-idx')) || (row && row.getAttribute('data-idx'));
            return rawIdx != null ? hotspotEntityAt(Number(rawIdx)) : null;
          },
          { rowSelector: 'tr.row-clickable' }
        );
      } else {
        const previewHotspotAt = (idx) => {
          const h = rows[idx];
          if (!h) return;
          selectFinding(h, 'hs_' + (h.rank || (idx + 1)) + '_' + (h.layer || ''), 'hotspot');
        };
        body.querySelectorAll('.loc-row').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            previewHotspotAt(Number(btn.getAttribute('data-idx')));
          });
        });
        body.querySelectorAll('tr.row-clickable').forEach((tr) => {
          const onActivate = () => previewHotspotAt(Number(tr.getAttribute('data-idx')));
          if (typeof EDS !== 'undefined' && typeof EDS.bindKeyboardRow === 'function') {
            EDS.bindKeyboardRow(tr, onActivate, {
              selectGroup: 'tr.row-clickable',
              selected: tr.classList.contains('row-active'),
            });
          } else {
            tr.addEventListener('click', (event) => {
              if (event.target.closest('button')) return;
              onActivate();
            });
          }
        });
      }
      return;
    }

    // ===== Tab 3: Vias (过孔载流) =====
    if (tab === 'vias') {
      const allRows = state.analysis.overloaded_vias || [];
      const activeRules = typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : {};
      const viaWarnRatio = (Number.isFinite(Number(activeRules.viaWarnUtilPct)) ? Number(activeRules.viaWarnUtilPct) : 80) / 100;
      const viaErrRatio = (Number.isFinite(Number(activeRules.viaErrorUtilPct)) ? Number(activeRules.viaErrorUtilPct) : 100) / 100;
      if (allRows.length === 0) {
        body.innerHTML = EDS.EmptyState({ description: '当前网络未检测到过孔或未发现过孔载流超限。' });
        return;
      }
      const sevOfVia = (v) => {
        const u = Number(v.utilization || 0);
        return v.severity_level || (v.status === 'OVERLOAD' || u >= viaErrRatio ? 'error' : (v.status === 'WARNING' || u >= viaWarnRatio ? 'warn' : 'ok'));
      };
      const viaWaiverOf = (v) => (typeof WaiverPopover !== 'undefined' && WaiverPopover
        ? WaiverPopover.matchWaiver(WaiverPopover.resolveWaiverTarget(v, 'via', { ruleId: 'PHY_VIA_LOAD', net: v.net || netName }))
        : null);
      const baseRows = state.hidePassed ? allRows.filter((v) => sevOfVia(v) !== 'ok') : allRows;
      if (baseRows.length === 0) {
        body.innerHTML = EDS.EmptyState({
          description: '全部 ' + allRows.length + ' 个过孔载流均已通过（已隐藏，取消勾选右上角「隐藏已通过」可查看明细）。',
        });
        return;
      }

      const tblCtrl = typeof PhysicsTableController !== 'undefined' ? PhysicsTableController : null;
      const tabState = tblCtrl ? tblCtrl.getState('vias', { scopeExtra: netName, defaultSort: { key: '', dir: 'desc' } }) : { sort: { key: '', dir: 'desc' }, q: '', severity: '' };
      let rows = baseRows.filter((v) => {
        if (state.hideWaived && viaWaiverOf(v)) return false;
        if (tabState.severity && sevOfVia(v) !== tabState.severity) return false;
        if (tabState.q && tblCtrl && !tblCtrl.matchesQuery(tabState.q, [
          v.via_id, v.net || netName, v.explanation, v.fix_suggestion, v.status,
        ])) return false;
        return true;
      });

      const viaColumns = [
        { key: 'severity', label: '状态', type: 'severity', defaultDir: 'desc', sortValue: (v) => sevOfVia(v) },
        { key: 'via_id', label: '过孔', type: 'string', defaultDir: 'asc', sortValue: (v, idx) => v.via_id || ('V' + (idx + 1)) },
        { key: 'current_a', label: '电流 / 额定', type: 'number', defaultDir: 'desc', title: '电流取层间分段净流的最大幅值。铜损按各支路分别计算再求和，反向支路也会发热。', sortValue: (v) => v.current_a },
        { key: 'utilization', label: '负载率', type: 'number', defaultDir: 'desc', sortValue: (v) => v.utilization },
        { key: 'description', label: '孔径与改板建议', type: 'number', defaultDir: 'desc', sortValue: (v) => v.estimated_temp_rise_c ?? v.drill_mm },
        { key: 'actions', label: '操作', sortable: false },
      ];
      if (tblCtrl) rows = tblCtrl.sortRows(rows, viaColumns, tabState.sort);

      const totalVias = counts.vias && counts.vias.total != null ? counts.vias.total : allRows.length;
      const overloadCnt = summary.overloaded_vias_count != null ? summary.overloaded_vias_count : 0;
      const hiddenVias = allRows.length - baseRows.length;
      const toolbarHtml = tblCtrl
        ? tblCtrl.renderToolbar({
            tabKey: 'vias',
            state: tabState,
            searchPlaceholder: '搜索过孔编号或说明…',
            facets: [
              {
                key: 'severity',
                placeholder: '全部状态',
                preserveOrder: true,
                options: [['error', '过载'], ['warn', '偏高'], ['ok', '正常']],
              },
            ],
            counterText: '显示 ' + rows.length + ' / 共 ' + totalVias + ' 个过孔',
          })
        : '';
      const metaBar = toolbarHtml + '<div class="list-meta-bar" style="flex-wrap:wrap;gap:4px 12px;">' +
        '<span>过载 ' + overloadCnt + ' 个' + (hiddenVias > 0 ? ' · 已隐藏 ' + hiddenVias + ' 个正常项' : '') + '（单击行在画布内预览，点「跳转 EDA」定位到 PCB）</span>' +
        '<span>温升口径：单孔孤立绝热保守估算（未计铺铜横向导热散热，数值通常高于总览 2.5D 铜皮/走线场温升）</span>' +
        '<button type="button" id="btnExportViasCsv" class="btn btn-xs meta-export-btn" title="导出当前过孔载流表为 CSV">导出 CSV</button>' +
        '</div>';

      if (rows.length === 0) {
        body.innerHTML = metaBar + EDS.EmptyState({ description: '没有符合当前筛选条件的过孔。' });
        if (tblCtrl) tblCtrl.bindToolbar(body, 'vias', tabState, () => renderRightPane(), { debounceMs: 120 });
        return;
      }

      const viaEntityAt = (i) => {
        const v = rows[i];
        if (!v || typeof InspectableItems === 'undefined' || !InspectableItems) return null;
        return InspectableItems.from('via', v, { index: i, net: v.net || netName });
      };

      const viaTheadHtml = tblCtrl
        ? tblCtrl.renderHeaderRow(viaColumns, tabState.sort)
        : '<tr><th>状态</th><th>过孔</th><th title="电流取层间分段净流的最大幅值。铜损按各支路分别计算再求和，反向支路也会发热。">电流 / 额定</th><th>负载率</th><th>孔径与改板建议</th><th>操作</th></tr>';

      body.innerHTML =
        metaBar +
        '<table class="phy-table phy-table-vias"><colgroup><col class="col-sev"/><col class="col-via"/><col class="col-curr"/><col class="col-util"/><col class="col-desc"/><col class="col-act"/></colgroup><thead>' + viaTheadHtml + '</thead><tbody>' +
        rows.map((v, i) => {
          const viaEnt = viaEntityAt(i);
          const targetId = viaEnt ? viaEnt.id : ('via_' + (v.via_id || (i + 1)));
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const matchedW = viaWaiverOf(v);
          const waivedCls = matchedW ? ' row-waived' : '';
          const u = Number(v.utilization || 0);
          const sev = sevOfVia(v);
          const statusLabel = sev === 'error' ? '过载' : sev === 'warn' ? '偏高' : '正常';
          const hasViaDt = v.estimated_temp_rise_c != null && Number.isFinite(Number(v.estimated_temp_rise_c));
          const viaDtDigits = hasViaDt && Math.abs(Number(v.estimated_temp_rise_c)) < 1 ? 2 : 1;
          const tempNote = hasViaDt
            ? ' · 单孔绝热估算温升 +' + EDS.reading(v.estimated_temp_rise_c, viaDtDigits) + ' K'
            : '';
          const viaModelSub = hasViaDt
            ? '<div class="cell-sub">孤立单孔绝热保守估算（未计相邻多层铺铜热扩散，不同于总览 2.5D 铜皮场温升）</div>'
            : '';
          const addNote = v.recommended_additional_vias > 0
            ? '建议并联 +' + v.recommended_additional_vias + ' 个同规格过孔'
            : '';
          const fixText = v.fix_suggestion || addNote;
          const coordText = '(' + fmtNum(v.x_mm, 1) + ', ' + fmtNum(v.y_mm, 1) + ' mm)';
          const actHtml = viaEnt && typeof InspectableController !== 'undefined' && InspectableController
            ? InspectableController.renderActionButtons(viaEnt, { dataIdx: i, matchedWaiver: matchedW })
            : '<button class="btn btn-xs loc-row" data-idx="' + i + '" type="button" title="' + escapeHtml(coordText) + '">定位</button>';
          return '<tr class="row-clickable' + activeCls + waivedCls + '" tabindex="0" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td>' + severityBadgeHtml(sev, statusLabel) + '</td>' +
            '<td class="mono">' + escapeHtml(v.via_id || ('V' + (i + 1))) + '</td>' +
            '<td class="mono">' + EDS.currents([v.current_a, v.max_current_a]) + '</td>' +
            '<td class="mono">' + (u * 100).toFixed(0) + '%</td>' +
            '<td><div class="cell-main">孔 ' + fmtNum(v.drill_mm, 2) + ' / 盘 ' + fmtNum(v.pad_mm, 2) + ' mm' + escapeHtml(tempNote) + '</div>' +
            viaModelSub +
            (v.explanation ? '<div class="cell-sub">' + escapeHtml(typeof stripStandardCitations === 'function' ? stripStandardCitations(v.explanation) : v.explanation) + '</div>' : '') +
            (fixText ? '<div class="cell-fix">建议：' + escapeHtml(fixText) + '</div>' : '') +
            '</td>' +
            '<td>' + actHtml + '</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

      const btnExpOv = body.querySelector('.btn-export-html');
      if (btnExpOv) btnExpOv.addEventListener('click', handleExportComparisonHtml);
      const btnExpViasCsv = body.querySelector('#btnExportViasCsv');
      if (btnExpViasCsv) {
        btnExpViasCsv.addEventListener('click', () => {
          if (typeof PhysicsExport === 'undefined' || !PhysicsExport || !rows.length) return;
          const netSlug = PhysicsExport.sanitizeFilenameSegment(netName || state.filename || 'board', 'board');
          const numOrEmpty = (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : '');
          const csvRows = rows.map((v, i) => {
            const u = Number(v.utilization || 0);
            const sev = v.severity_level || (v.status === 'OVERLOAD' || u >= viaErrRatio ? 'error' : (v.status === 'WARNING' || u >= viaWarnRatio ? 'warn' : 'ok'));
            const statusLabel = sev === 'error' ? 'OVERLOAD' : sev === 'warn' ? 'WARNING' : 'PASS';
            const addNote = v.recommended_additional_vias > 0
              ? '建议并联 +' + v.recommended_additional_vias + ' 个同规格过孔'
              : '';
            return [
              v.via_id || ('V' + (i + 1)),
              statusLabel,
              numOrEmpty(v.current_a),
              numOrEmpty(v.max_current_a),
              Number.isFinite(u) ? Number((u * 100).toFixed(2)) : '',
              numOrEmpty(v.drill_mm),
              numOrEmpty(v.pad_mm),
              numOrEmpty(v.estimated_temp_rise_c),
              numOrEmpty(v.x_mm),
              numOrEmpty(v.y_mm),
              numOrEmpty(v.recommended_additional_vias),
              v.fix_suggestion || addNote,
            ];
          });
          PhysicsExport.exportCsv({
            headers: [
              'via_id', 'status', 'current_a', 'max_current_a', 'utilization_pct',
              'drill_mm', 'pad_mm', 'estimated_temp_rise_c', 'x_mm', 'y_mm',
              'recommended_additional_vias', 'fix_suggestion',
            ],
            rows: csvRows,
            filename: 'eprjphys_' + netSlug + '_vias.csv',
          });
        });
      }

      if (tblCtrl) {
        tblCtrl.bindToolbar(body, 'vias', tabState, () => renderRightPane(), { debounceMs: 120 });
        tblCtrl.bindSortHeaders(body, tabState, () => renderRightPane());
      }

      const viaTable = body.querySelector('.phy-table-vias');
      if (viaTable && typeof InspectableController !== 'undefined' && InspectableController) {
        InspectableController.bindList(
          viaTable,
          (row, btn) => {
            const rawIdx = (btn && btn.getAttribute('data-idx')) || (row && row.getAttribute('data-idx'));
            return rawIdx != null ? viaEntityAt(Number(rawIdx)) : null;
          },
          { rowSelector: 'tr.row-clickable' }
        );
      } else {
        const previewViaAt = (idx) => {
          const v = rows[idx];
          if (!v) return;
          selectFinding(v, 'via_' + (v.via_id || (idx + 1)), 'via');
        };
        body.querySelectorAll('.loc-row').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            previewViaAt(Number(btn.getAttribute('data-idx')));
          });
        });
        body.querySelectorAll('tr.row-clickable').forEach((tr) => {
          const onActivate = () => previewViaAt(Number(tr.getAttribute('data-idx')));
          if (typeof EDS !== 'undefined' && typeof EDS.bindKeyboardRow === 'function') {
            EDS.bindKeyboardRow(tr, onActivate, {
              selectGroup: 'tr.row-clickable',
              selected: tr.classList.contains('row-active'),
            });
          } else {
            tr.addEventListener('click', (event) => {
              if (event.target.closest('button')) return;
              onActivate();
            });
          }
        });
      }
      return;
    }

    // ===== Tab 4: Return-Path Splits (地平面跨分割 — 无限滚动懒加载 + 预加载) =====
    if (tab === 'splits') {
      const initialRows = state.analysis.return_path_violations || [];
      const totalSplits = counts.splits && counts.splits.total != null
        ? counts.splits.total
        : (summary.split_crossings_count != null ? summary.split_crossings_count : initialRows.length);
      if (initialRows.length === 0 && totalSplits === 0) {
        body.innerHTML = EDS.EmptyState({ description: '未检测到高速信号跨地平面缝隙或过孔挖空区问题。' });
        return;
      }

      const token = state.boardToken;
      const remote = Boolean(token && initialRows.length < totalSplits);
      const filter = issueFilterState(tab, netName);
      const tblCtrl = typeof PhysicsTableController !== 'undefined' ? PhysicsTableController : null;
      const splitSortState = tblCtrl ? tblCtrl.getState('splits', { defaultSort: { key: '', dir: 'desc' } }) : { sort: { key: '', dir: 'desc' } };
      const splitWaiverOf = (s) => (typeof WaiverPopover !== 'undefined' && WaiverPopover
        ? WaiverPopover.matchWaiver(WaiverPopover.resolveWaiverTarget(s, 'split', { net: s.net }))
        : null);
      const splitColumns = [
        { key: 'severity', label: '严重度', type: 'severity', defaultDir: 'desc', sortValue: (s) => normalizeSeverity(s.severity_level, s.severity) },
        { key: 'net', label: '信号网络', type: 'string', defaultDir: 'asc', sortValue: (s) => s.net || '' },
        { key: 'layer', label: '走线层 / 参考层', type: 'string', defaultDir: 'asc', sortValue: (s) => formatLayerDisplay(s.layer, s.layer_display) },
        { key: 'kind', label: '问题类型与改板建议', type: 'number', defaultDir: 'desc', sortValue: (s) => s.length_mm },
        { key: 'actions', label: '操作', sortable: false },
      ];
      const initial = initialRows.filter(s => !state.hidePassed || normalizeSeverity(s.severity_level, s.severity) !== 'ok');
      const kindOf = s => s.kind || s.kind_label || '';
      const localRows = () => {
        const filtered = initial.filter(s => (!state.hideWaived || !splitWaiverOf(s)) &&
          (!filter.severity || normalizeSeverity(s.severity_level, s.severity) === filter.severity) &&
          (!filter.net || filter.net === s.net) &&
          (!filter.kind || filter.kind === kindOf(s)) &&
          (!filter.q || [s.net, s.layer, s.layer_display, s.ref_layer, s.ref_layer_display, s.message]
            .some(v => String(v || '').toLowerCase().includes(filter.q.toLowerCase()))));
        return tblCtrl ? tblCtrl.sortRows(filtered, splitColumns, splitSortState.sort) : filtered;
      };
      const renderSplitRowHtml = (s, i) => {
        const targetId = splitTargetId(s);
        const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
        const matchedW = splitWaiverOf(s);
        const waivedCls = matchedW ? ' row-waived' : '';
        const sev = normalizeSeverity(s.severity_level, s.severity);
        const kindLabel = s.kind_label || translateSplitKind(s.kind);
        const lenNote = s.length_mm != null && Number.isFinite(Number(s.length_mm)) && Number(s.length_mm) > 0
          ? '（跨距 ' + Number(s.length_mm).toFixed(2) + ' mm）'
          : '';
        const mergeBadge = Number(s.merged_count || 1) > 1
          ? ' <span class="badge info" title="同走线邻近触发已合并为一条">合并 ' + Number(s.merged_count) + ' 处</span>'
          : '';
        const desc = s.explanation || s.message || '高速信号下方参考铜皮不连续，回流路径变长易引发干扰。';
        const fix = s.fix_suggestion;
        const coordText = '(' + fmtNum(s.x_mm, 1) + ', ' + fmtNum(s.y_mm, 1) + ' mm)';
        const spEnt = typeof InspectableItems !== 'undefined' && InspectableItems
          ? InspectableItems.from('split', s, { index: i })
          : null;
        const actHtml = spEnt && typeof InspectableController !== 'undefined' && InspectableController
          ? InspectableController.renderActionButtons(spEnt, { dataIdx: i, matchedWaiver: matchedW })
          : '<button class="btn btn-xs loc-row" data-idx="' + i + '" type="button" title="' + escapeHtml(coordText) + '">定位</button>';
        return '<tr class="row-clickable' + activeCls + waivedCls + '" tabindex="0" data-params="' + issueParameters(s) + '" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
          '<td>' + severityBadgeHtml(sev) + '</td>' +
          '<td class="mono phy-net-cell" title="' + escapeHtml(s.net) + '">' + escapeHtml(s.net) + '</td>' +
          '<td><div class="cell-main">' + escapeHtml(formatLayerDisplay(s.layer, s.layer_display)) + '</div>' +
          '<div class="cell-sub">参考: ' + escapeHtml(formatLayerDisplay(s.ref_layer, s.ref_layer_display)) + '</div></td>' +
          '<td><div class="cell-main">' + escapeHtml(kindLabel + lenNote) + mergeBadge + '</div>' +
          '<div class="cell-sub">' + escapeHtml(desc) + '</div>' +
          (fix ? '<div class="cell-fix">建议：' + escapeHtml(fix) + '</div>' : '') + '</td>' +
          '<td>' + actHtml + '</td>' +
          '</tr>';
      };

      const renderSplitsThead = () => (tblCtrl
        ? tblCtrl.renderHeaderRow(splitColumns, splitSortState.sort)
        : '<tr><th>严重度</th><th>信号网络</th><th>走线层 / 参考层</th><th>问题类型与改板建议</th><th>操作</th></tr>');

      body.innerHTML =
        '<div class="list-meta-bar issue-filters">' +
          '<span id="splitsFeedCounter" role="status"></span>' +
          issueFiltersHtml(filter, initial.map(s => [kindOf(s), s.kind_label || translateSplitKind(s.kind)]), initial.map(s => s.net), { includeSeverity: true }) +
          '<input type="search" id="splitsFeedSearch" class="num-input" aria-label="搜索网络或铜层" placeholder="搜索网络或铜层…" value="' + escapeHtml(filter.q) + '"/>' +
          '<button type="button" class="btn btn-xs meta-export-btn" id="btnExportSplitsCsv" disabled title="导出当前已加载的跨分割筛选结果为 CSV">导出 CSV</button>' +
          '<button type="button" class="btn btn-xs btn-primary" id="btnSplitsOpenGndWb">打开独立地回流扫描台…</button>' +
        '</div>' +
        '<table class="phy-table phy-table-splits"><colgroup><col class="col-sev"/><col class="col-net"/><col class="col-layer"/><col class="col-desc"/><col class="col-act"/></colgroup><thead id="splitsFeedThead">' + renderSplitsThead() + '</thead><tbody id="splitsFeedTbody"></tbody></table>' +
        '<div id="splitsFeedSentinel"></div>';

      const theadEl = body.querySelector('#splitsFeedThead');
      const tbodyEl = body.querySelector('#splitsFeedTbody');
      const counter = body.querySelector('#splitsFeedCounter');
      const sentinel = body.querySelector('#splitsFeedSentinel');
      const search = body.querySelector('#splitsFeedSearch');
      const MAX_AUTO_ADVANCE_PAGES = 5;
      let visibleRows = [], total = 0, available = initialRows.length, fetchedOffset = 0;
      let revision = 0, loading = false, hasMore = false, failed = false, choicesLoaded = false;
      let observer, searchTimer;

      const updateStatus = () => {
        counter.textContent = '已显示 ' + visibleRows.length + ' / ' + (loading && !hasMore ? '…' : total) +
          ' 处匹配项 · 共 ' + totalSplits + ' 处跨分割';
        const btnExpSplits = body.querySelector('#btnExportSplitsCsv');
        if (btnExpSplits) btnExpSplits.disabled = visibleRows.length === 0;
        if (loading) sentinel.textContent = '正在加载跨分割项…';
        else if (failed || hasMore) {
          const remaining = Math.max(0, total - fetchedOffset);
          sentinel.innerHTML = '<button type="button" class="btn btn-xs" id="btnSplitsLoadMore">' +
            (failed ? '加载失败，点击重试' : '加载更多（剩余 ' + remaining + ' 项）') + '</button>';
          sentinel.querySelector('button').onclick = () => loadPage(!hasMore);
        } else if (available < totalSplits) sentinel.textContent = '仅能筛选已获取的 ' + available + ' 项，请重新运行检查以获取完整结果。';
        else if (visibleRows.length) sentinel.textContent = '已加载全部匹配项';
        else sentinel.textContent = state.hidePassed ? '无匹配结果（已隐藏通过项）' : '无匹配结果';
      };

      const loadPage = async reset => {
        if (loading || (!reset && !hasMore)) return;
        const current = revision;
        loading = true;
        failed = false;
        updateStatus();
        let isReset = Boolean(reset);
        let consecutiveEmpty = 0;
        try {
          while (true) {
            const requestOffset = isReset ? 0 : fetchedOffset;
            const params = new URLSearchParams({
              board_token: token, offset: String(requestOffset), limit: '60',
              hide_passed: state.hidePassed ? '1' : '0',
            });
            if (!choicesLoaded) params.set('facets', '1');
            for (const key of ['kind', 'net', 'q', 'severity']) if (filter[key]) params.set(key, filter[key]);
            if (splitSortState.sort && splitSortState.sort.key) {
              params.set('sort_by', splitSortState.sort.key);
              params.set('sort_dir', splitSortState.sort.dir);
            }
            const resp = await bridgeRequest('/api/v1/return-violations?' + params, 'GET', null, { timeoutMs: 8000 });
            if (current !== revision || token !== state.boardToken) return;
            if (!Array.isArray(resp?.items) || (resp.has_more && !resp.items.length)) throw new Error('跨分割分页数据异常');
            if (resp.kinds && resp.nets && !choicesLoaded) {
              const setOptions = (key, options, placeholder) => {
                const el = body.querySelector('[data-issue-filter="' + key + '"]');
                el.innerHTML = issueOptions(options, placeholder, filter[key]);
                el.title = el.selectedOptions[0]?.textContent || '';
              };
              setOptions('kind', Object.entries(resp.kinds), '全部问题类型');
              setOptions('net', resp.nets.map(n => [n,n]), '全部网络');
              choicesLoaded = true;
            }
            total = resp.total;
            available = resp.available ?? totalSplits;
            hasMore = Boolean(resp.has_more);
            fetchedOffset = requestOffset + resp.items.length;
            const pageItems = state.hideWaived ? resp.items.filter((s) => !splitWaiverOf(s)) : resp.items;
            const start = isReset ? 0 : visibleRows.length;
            visibleRows = isReset ? pageItems : visibleRows.concat(pageItems);
            const html = pageItems.map((s,i) => renderSplitRowHtml(s, start+i)).join('');
            if (isReset) tbodyEl.innerHTML = html;
            else if (html) tbodyEl.insertAdjacentHTML('beforeend', html);
            isReset = false;

            if (state.hideWaived && pageItems.length === 0 && hasMore) {
              consecutiveEmpty++;
              if (consecutiveEmpty < MAX_AUTO_ADVANCE_PAGES) {
                updateStatus();
                continue;
              }
            }
            break;
          }
        } catch (_err) {
          if (current === revision) failed = true;
        } finally {
          if (current === revision && token === state.boardToken) {
            loading = false;
            updateStatus();
          }
        }
      };

      const bindSplitsHeaderSort = () => {
        if (tblCtrl && theadEl) {
          theadEl.innerHTML = renderSplitsThead();
          tblCtrl.bindSortHeaders(theadEl, splitSortState, () => {
            bindSplitsHeaderSort();
            refresh();
          });
        }
      };

      const refresh = () => {
        clearTimeout(searchTimer);
        revision++;
        loading = hasMore = failed = false;
        fetchedOffset = 0;
        visibleRows = localRows();
        total = visibleRows.length;
        tbodyEl.innerHTML = visibleRows.map(renderSplitRowHtml).join('');
        if (remote) loadPage(true);
        else updateStatus();
      };
      bindSplitsHeaderSort();
      bindIssueFilters(body, filter, refresh);
      search.oninput = () => {
        clearTimeout(searchTimer);
        revision++;
        filter.q = search.value.trim();
        searchTimer = setTimeout(refresh, 180);
      };
      refresh();
      if (remote && typeof IntersectionObserver !== 'undefined') {
        observer = new IntersectionObserver(entries => {
          if (!failed && entries.some(e => e.isIntersecting)) loadPage(false);
        }, { root: body, rootMargin: '240px 0px' });
        observer.observe(sentinel);
      }
      body._disposeSplits = () => {
        revision++;
        clearTimeout(searchTimer);
        observer?.disconnect();
        delete body._disposeSplits;
      };

      const btnExpSplitsCsv = body.querySelector('#btnExportSplitsCsv');
      if (btnExpSplitsCsv) {
        btnExpSplitsCsv.addEventListener('click', () => {
          if (typeof PhysicsExport === 'undefined' || !PhysicsExport || !visibleRows.length) return;
          const boardSlug = PhysicsExport.sanitizeFilenameSegment(state.filename || netName || 'board', 'board');
          const sevLabel = (s) => (s === 'error' ? 'ERROR' : s === 'warn' ? 'WARNING' : 'PASS');
          const numOrEmpty = (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : '');
          const csvRows = visibleRows.map((s) => {
            const sev = normalizeSeverity(s.severity_level, s.severity);
            return [
              sevLabel(sev),
              s.net || '',
              formatLayerDisplay(s.layer, s.layer_display),
              formatLayerDisplay(s.ref_layer, s.ref_layer_display),
              s.kind_label || translateSplitKind(s.kind),
              numOrEmpty(s.length_mm),
              numOrEmpty(s.x_mm),
              numOrEmpty(s.y_mm),
              Number(s.merged_count || 1),
              s.explanation || s.message || '',
              s.fix_suggestion || '',
            ];
          });
          const partialNote = (hasMore || visibleRows.length < total)
            ? ('仅导出当前已加载的 ' + visibleRows.length + ' / ' + total + ' 条分页结果')
            : '';
          PhysicsExport.exportCsv({
            headers: [
              'severity', 'net', 'layer', 'ref_layer', 'kind',
              'length_mm', 'x_mm', 'y_mm', 'merged_count', 'explanation', 'fix_suggestion',
            ],
            rows: csvRows,
            filename: 'eprjphys_' + boardSlug + '_splits.csv',
            statusNote: partialNote,
          });
        });
      }

      const btnOpenGnd = body.querySelector('#btnSplitsOpenGndWb');
      if (btnOpenGnd && typeof GndWorkbench !== 'undefined' && GndWorkbench) {
        btnOpenGnd.addEventListener('click', () => GndWorkbench.open({ focusSplitNet: visibleRows[0] ? visibleRows[0].net : '' }));
      }

      const btnExpOv = body.querySelector('.btn-export-html');
      if (btnExpOv) btnExpOv.addEventListener('click', handleExportComparisonHtml);

      if (tbodyEl && typeof InspectableItems !== 'undefined' && InspectableItems &&
          typeof InspectableController !== 'undefined' && InspectableController) {
        InspectableController.bindList(
          tbodyEl,
          (row, btn) => {
            const rawIdx = (btn && btn.getAttribute('data-idx')) || (row && row.getAttribute('data-idx'));
            const s = rawIdx != null ? visibleRows[Number(rawIdx)] : null;
            return s ? InspectableItems.from('split', s, { index: Number(rawIdx) }) : null;
          },
          { rowSelector: 'tr.row-clickable' }
        );
      } else if (tbodyEl) {
        const activateSplitRow = (tr) => {
          const idx = Number(tr.getAttribute('data-idx'));
          const s = visibleRows[idx];
          if (!s) return;
          tbodyEl.querySelectorAll('tr.row-clickable').forEach((r) => r.setAttribute('aria-selected', String(r === tr)));
          selectFinding(s, splitTargetId(s), 'split');
          if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
        };
        tbodyEl.addEventListener('click', (ev) => {
          const locBtn = ev.target.closest('.loc-row');
          if (locBtn) {
            ev.stopPropagation();
            const s = visibleRows[Number(locBtn.getAttribute('data-idx'))];
            if (s) selectFinding(s, splitTargetId(s), 'split');
            return;
          }
          const tr = ev.target.closest('tr.row-clickable');
          if (!tr || ev.target.closest('button, a, input, select, details')) return;
          activateSplitRow(tr);
        });
        tbodyEl.addEventListener('keydown', (ev) => {
          if (ev.key !== 'Enter' && ev.key !== ' ') return;
          if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.defaultPrevented) return;
          const tr = ev.target.closest('tr.row-clickable');
          if (!tr || ev.target.closest('button, a, input, select, details')) return;
          ev.preventDefault();
          ev.stopPropagation();
          if (!ev.repeat) activateSplitRow(tr);
        });
      }
      return;
    }

    // ===== Tab 5: One-Click Via Patching & DRC Check (一键补过孔) =====
    const patches = state.analysis.patches || [];
    const downgraded = state.analysis.downgraded || [];
    const nativeCount = patches.filter(
      (p) => isPatchSelectable(p) && state.selectedPatchIds.has(p.patch_id) && !state.appliedPatchIds.has(p.patch_id)
    ).length;

    const previewCount = getSelectedCandidatePatches({ preview: true }).length;
    const drcHtml = state.lastDrcReport
      ? '<div class="drc-box show ' + (state.lastDrcReport.passed ? 'ok' : 'err') + '">' +
        escapeHtml(state.lastDrcReport.message) + '</div>'
      : '';

    const compareHtml = state.comparisonResult
      ? renderComparisonCardHtml(state.comparisonResult, 'post_patch')
      : '';
    const whatIfHtml = state.whatIfResult
      ? renderComparisonCardHtml(state.whatIfResult, 'what_if')
      : '';
    const jointForm = Object.assign({
      K: 2,
      W: 2,
      M: 1,
      dropMv: '',
      includeReturnDc: false,
      includePdn: true,
      loopMask: '',
      transferMask: '',
      pdnMask: '',
      wDrop: '',
      wLoss: '',
      wLoop: '',
      wTransfer: '',
      wPdn: '',
      acFminHz: '',
      acFmaxHz: '',
      pdnFminHz: '100000',
      pdnFmaxHz: '30000000',
      sourceRMohm: '',
      sourceLNh: '',
      viaSource: 'auto',
      swapPasses: '',
      mlccCatalogJson: '',
    }, state.jointSynthForm || {});
    const jointDrawerHtml = state.jointDrawerOpen
      ? '<div id="jointSynthDrawer" class="section-box" style="margin-bottom:var(--sp-2);padding:var(--sp-2);background:var(--bg-recessed);border:1px solid var(--border-subtle);border-radius:var(--radius);">' +
        '<div style="display:flex;flex-wrap:wrap;align-items:center;gap:var(--sp-2);font-size:var(--fs-body);">' +
        '<label class="field-group"><span>过孔 K</span><input id="jointBudgetK" class="num-input" type="number" min="0" max="32" step="1" value="' + escapeHtml(jointForm.K) + '" aria-label="过孔上限 K" /></label>' +
        (traceWideningEnabled() ? '<label class="field-group"><span>扩线 W</span><input id="jointBudgetW" class="num-input" type="number" min="0" max="32" step="1" value="' + escapeHtml(jointForm.W) + '" aria-label="加宽走线上限 W" /></label>' : '') +
        '<label class="field-group"><span>换料 M</span><input id="jointBudgetM" class="num-input" type="number" min="0" max="32" step="1" value="' + escapeHtml(jointForm.M) + '" aria-label="电容换料上限 M" /></label>' +
        '<label class="field-group"><span>目标压降 (mV)</span><input id="jointTargetDropMv" class="num-input" type="number" min="0.1" step="0.5" placeholder="可选" value="' + escapeHtml(jointForm.dropMv) + '" aria-label="目标压降毫伏" /></label>' +
        '<label class="check-wrap"><input id="jointIncludeReturnDc" type="checkbox"' + (jointForm.includeReturnDc ? ' checked' : '') + ' /><span>计入回流地直流压降</span></label>' +
        '<label class="check-wrap"><input id="jointIncludePdn" type="checkbox"' + (jointForm.includePdn ? ' checked' : '') + ' /><span>计入 PDN 目标频段</span></label>' +
        '<button id="btnRunJointSynth" class="btn btn-xs btn-primary" type="button"' + (state.txRunning || state.jointSynthesisRunning ? ' disabled' : '') + '>' +
        (state.jointSynthesisRunning ? '寻优计算中…' : '运行联合寻优') + '</button>' +
        '<button id="btnJointCollapse" class="btn btn-xs phy-drawer-collapse" type="button" title="收起联合预算寻优面板">收起 ▴</button>' +
        '</div>' +
        '<details id="jointAdvDetails" style="margin-top:var(--sp-2);font-size:var(--fs-meta);">' +
          '<summary style="cursor:pointer;color:var(--text-secondary);">高级寻优参数（掩码 / 权重 / 频段 / 源阻抗 / MLCC 料库）</summary>' +
          '<div style="display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;padding-top:6px;">' +
            '<label class="field-group"><span>回路掩码(Ω)</span><input id="jointLoopMask" class="num-input" type="text" style="width:76px;" placeholder="如 0.1" value="' + escapeHtml(jointForm.loopMask) + '" /></label>' +
            '<label class="field-group"><span>转移掩码(Ω)</span><input id="jointTransferMask" class="num-input" type="text" style="width:76px;" placeholder="可选" value="' + escapeHtml(jointForm.transferMask) + '" /></label>' +
            '<label class="field-group"><span>PDN 掩码(Ω)</span><input id="jointPdnMask" class="num-input" type="text" style="width:76px;" placeholder="如 0.05" value="' + escapeHtml(jointForm.pdnMask) + '" /></label>' +
            '<label class="field-group"><span>权重(压降/反谐振/回路/转移/PDN)</span>' +
              '<input id="jointWDrop" class="num-input" type="number" step="0.1" min="0" style="width:46px;" placeholder="1" value="' + escapeHtml(jointForm.wDrop) + '" aria-label="压降权重" />' +
              '<input id="jointWLoss" class="num-input" type="number" step="0.1" min="0" style="width:46px;" placeholder="0" value="' + escapeHtml(jointForm.wLoss) + '" aria-label="反谐振权重" />' +
              '<input id="jointWLoop" class="num-input" type="number" step="0.1" min="0" style="width:46px;" placeholder="0" value="' + escapeHtml(jointForm.wLoop) + '" aria-label="回路权重" />' +
              '<input id="jointWTransfer" class="num-input" type="number" step="0.1" min="0" style="width:46px;" placeholder="0" value="' + escapeHtml(jointForm.wTransfer) + '" aria-label="转移权重" />' +
              '<input id="jointWPdn" class="num-input" type="number" step="0.1" min="0" style="width:46px;" placeholder="0" value="' + escapeHtml(jointForm.wPdn) + '" aria-label="PDN 权重" />' +
            '</label>' +
            '<label class="field-group"><span>AC 频段(Hz)</span>' +
              '<input id="jointAcFmin" class="num-input" type="number" step="any" min="1" style="width:76px;" placeholder="10000" value="' + escapeHtml(jointForm.acFminHz) + '" />' +
              '<span>~</span>' +
              '<input id="jointAcFmax" class="num-input" type="number" step="any" min="1" style="width:82px;" placeholder="100000000" value="' + escapeHtml(jointForm.acFmaxHz) + '" />' +
            '</label>' +
            '<label class="field-group"><span>PDN 频段(Hz)</span>' +
              '<input id="jointPdnFmin" class="num-input" type="number" step="any" min="1" style="width:76px;" value="' + escapeHtml(jointForm.pdnFminHz) + '" />' +
              '<span>~</span>' +
              '<input id="jointPdnFmax" class="num-input" type="number" step="any" min="1" style="width:82px;" value="' + escapeHtml(jointForm.pdnFmaxHz) + '" />' +
            '</label>' +
            '<label class="field-group"><span>源内阻(mΩ)</span><input id="jointSrcR" class="num-input" type="number" step="0.5" min="0.1" style="width:60px;" placeholder="默认" value="' + escapeHtml(jointForm.sourceRMohm) + '" /></label>' +
            '<label class="field-group"><span>源电感(nH)</span><input id="jointSrcL" class="num-input" type="number" step="0.1" min="0" style="width:60px;" placeholder="默认" value="' + escapeHtml(jointForm.sourceLNh) + '" /></label>' +
            '<label class="field-group"><span>过孔候选源</span><select id="jointViaSource" class="dx-select"><option value="auto"' + (jointForm.viaSource === 'auto' ? ' selected' : '') + '>自动</option><option value="field"' + ((jointForm.viaSource === 'field' || jointForm.viaSource === 'grid') ? ' selected' : '') + '>场驱动扫描</option><option value="stitch"' + ((jointForm.viaSource === 'stitch' || jointForm.viaSource === 'candidates') ? ' selected' : '') + '>缝合候选</option><option value="hybrid"' + (jointForm.viaSource === 'hybrid' ? ' selected' : '') + '>混合候选</option></select></label>' +
            '<label class="field-group"><span>交换轮次</span><input id="jointSwapPasses" class="num-input" type="number" step="1" min="0" max="10" style="width:52px;" placeholder="自动" value="' + escapeHtml(jointForm.swapPasses) + '" /></label>' +
            '<label class="field-group" style="width:100%;"><span>自定义 MLCC 料库 (JSON)</span><input id="jointMlccCatalog" class="num-input mono" type="text" style="flex:1;min-width:220px;" placeholder=\'{"GRM155R71C104K":{"manufacturer":"Murata","package":"0402","c_nf":100,"rated_v":16,"dielectric":"X7R","esr_mohm":15,"esl_nh":0.4}}\' value="' + escapeHtml(jointForm.mlccCatalogJson) + '" /></label>' +
          '</div>' +
        '</details>' +
        (traceWideningEnabled() ? '<div style="margin-top:var(--sp-1);font-size:var(--fs-meta);color:var(--text-secondary);">在给定过孔 (K)、加宽走线 (W) 与 MLCC 换料 (M) 预算内联合搜索最优组合；电容换料可一键写回电源意图。</div>' : '') +
        '</div>'
      : '';

    const jointCardHtml = (() => {
      const js = state.jointSynthesisResult;
      if (!js || (js.board_token && js.board_token !== state.boardToken)) return '';
      if (js.rebuild_required || !js.ok) {
        return (
          '<div class="compare-card" id="jointSynthCard" style="margin-bottom:var(--sp-2);border-left:3px solid var(--verdict-warn);">' +
          '<div class="compare-card-head">' +
          '<strong>联合预算寻优：未生成有效方案</strong>' +
          '<button type="button" class="btn btn-xs btn-ghost btn-clear-joint">清除</button>' +
          '</div>' +
          '<div class="field-label" style="margin-top:var(--sp-1);">' + escapeHtml(js.error || '当前预算或约束下未找到满足校验的联合方案，请调整参数后重试。') + '</div>' +
          '</div>'
        );
      }

      const prov = buildActiveProvenance('net');
      const base = js.baseline || {};
      const after = js.after || {};
      const searchMeta = js.search || {};
      const used = js.used || {};
      const budget = js.budget || {};
      const jsPatches = Array.isArray(js.patches) ? js.patches : [];
      const jsSteps = Array.isArray(js.steps) ? js.steps : [];
      const patchById = new Map(jsPatches.map((p) => [p.patch_id, p]));
      const geomPatches = jsPatches.filter((p) => p && p.kind !== 'fit_mlcc' && p.kind !== 'replace_mlcc');
      const mlccPatches = jsPatches.filter((p) => p && (p.kind === 'fit_mlcc' || p.kind === 'replace_mlcc'));

      const certBadge = searchMeta.certified_minimum
        ? EDS.VerdictBadge('pass', { label: '已证最小修改集' })
        : searchMeta.certified_optimum
          ? EDS.VerdictBadge('pass', { label: '已证预算最优' })
          : EDS.VerdictBadge('conditional', { label: '启发式协同方案' });

      const atoms = [];
      atoms.push(EDS.MetricAtom({
        compact: true,
        metricKey: 'max_drop_mv',
        label: '最大压降',
        unit: 'mV',
        digits: 2,
        value: after.drop_mv,
        baseline: base.drop_mv,
        subtext: '原板 ' + fmtNum(base.drop_mv, 2) + ' mV',
        provenance: prov,
      }));
      if (base.loss_w != null && after.loss_w != null) {
        atoms.push(EDS.MetricAtom({
          compact: true,
          label: '导体损耗',
          unit: 'mW',
          digits: 1,
          value: Number(after.loss_w) * 1000,
          subtext: '原板 ' + fmtNum(Number(base.loss_w) * 1000, 1) + ' mW',
          provenance: prov,
        }));
      }
      if (after.pdn && after.pdn.peak_ohm != null) {
        const bPdn = base.pdn && base.pdn.peak_ohm != null ? Number(base.pdn.peak_ohm) * 1000 : null;
        atoms.push(EDS.MetricAtom({
          compact: true,
          label: 'PDN 阻抗峰',
          unit: 'mΩ',
          digits: 1,
          value: Number(after.pdn.peak_ohm) * 1000,
          subtext: bPdn != null ? ('原板 ' + fmtNum(bPdn, 1) + ' mΩ') : '',
          provenance: prov,
        }));
      }
      if (after.loop && after.loop.peak_ohm != null) {
        const bLoop = base.loop && base.loop.peak_ohm != null ? Number(base.loop.peak_ohm) : null;
        atoms.push(EDS.MetricAtom({
          compact: true,
          label: '回路阻抗峰',
          unit: 'mΩ',
          digits: 2,
          value: Number(after.loop.peak_ohm) * 1000,
          subtext: bLoop != null ? ('原板 ' + fmtNum(bLoop * 1000, 2) + ' mΩ') : '',
          provenance: prov,
        }));
      }

      let indepHtml = '';
      if (js.independent_top_k && typeof js.independent_top_k === 'object') {
        const ind = js.independent_top_k;
        const extraMv = Number(ind.extra_saved_mv || 0);
        const objGain = Number(ind.objective_gain || 0);
        const indDrop = ind.after && ind.after.drop_mv != null ? fmtNum(ind.after.drop_mv, 2) + ' mV' : '--';
        const cmpMsg = extraMv > 0.005
          ? '联合寻优比独立拼凑单点 Top-K 多节省 ' + fmtNum(extraMv, 2) + ' mV（独立 Top-K 压降 ' + indDrop + '）'
          : (objGain > 1e-6
            ? '联合寻优综合目标优于独立拼凑 Top-K（规避单点叠加引发的阻抗/阻尼回升，独立 Top-K 压降 ' + indDrop + '）'
            : '联合寻优与独立 Top-K 压降持平（独立 Top-K 压降 ' + indDrop + '），已同步校验协同效应');
        indepHtml =
          '<div style="margin-top:var(--sp-2);padding:var(--sp-1) var(--sp-2);background:var(--verdict-pass-bg);border:1px solid var(--verdict-pass-border);border-radius:var(--radius);font-size:var(--fs-meta);color:var(--verdict-pass-fg);">' +
          '<strong>协同对比：</strong>' + escapeHtml(cmpMsg) +
          '</div>';
      }

      const stepsHtml = jsSteps.length === 0
        ? '<div class="field-label" style="margin-top:var(--sp-2);">当前预算下未产生有效改板步骤（原板已满足目标或无可放置候选）。</div>'
        : '<table style="margin-top:var(--sp-2);"><thead><tr><th>步</th><th>动作类型</th><th>目标与规格</th><th>边际收益</th><th>操作</th></tr></thead><tbody>' +
          jsSteps.map((st, idx) => {
            const p = patchById.get(st.patch_id) || {};
            const params = (p.params && typeof p.params === 'object') ? p.params : {};
            const isMlcc = p.kind === 'fit_mlcc' || p.kind === 'replace_mlcc';
            const kindLabel = translatePatchKind(p.kind);
            let spec = '';
            if (isMlcc) {
              const ref = params.refdes || p.patch_id || '';
              const ms = (params.model_spec && typeof params.model_spec === 'object') ? params.model_spec : {};
              let modelText = '';
              if (typeof params.model_spec === 'string' && params.model_spec.trim()) {
                modelText = params.model_spec.trim();
              } else {
                const mpn = String(params.mpn || (typeof params.part === 'string' ? params.part : '') || '').trim();
                const nomF = Number(params.nominal_f != null ? params.nominal_f : ms.nominal_f);
                let valStr = String(params.value || '').trim();
                if (!valStr && Number.isFinite(nomF) && nomF > 0) {
                  if (nomF >= 1e-6) valStr = parseFloat((nomF * 1e6).toPrecision(4)) + 'µF';
                  else if (nomF >= 1e-9) valStr = parseFloat((nomF * 1e9).toPrecision(4)) + 'nF';
                  else valStr = parseFloat((nomF * 1e12).toPrecision(4)) + 'pF';
                }
                const diel = String(params.dielectric || ms.dielectric || '').trim();
                const ratedV = params.rated_v != null ? params.rated_v : ms.rated_v;
                const pkg = String(params.package || '').trim();
                const detailParts = [
                  valStr,
                  diel,
                  (ratedV != null && Number.isFinite(Number(ratedV)) ? parseFloat(Number(ratedV).toPrecision(4)) + 'V' : ''),
                  pkg,
                ].filter(Boolean);
                if (mpn) {
                  modelText = detailParts.length ? (mpn + ' (' + detailParts.join(' / ') + ')') : mpn;
                } else {
                  const esrOhm = Number(params.esr_ohm != null ? params.esr_ohm : ms.esr_ohm);
                  const eslH = Number(params.esl_h != null ? params.esl_h : ms.esl_h);
                  if (Number.isFinite(esrOhm) && esrOhm > 0) {
                    detailParts.push('ESR ' + parseFloat((esrOhm * 1e3).toPrecision(3)) + ' mΩ');
                  }
                  if (Number.isFinite(eslH) && eslH > 0) {
                    detailParts.push('ESL ' + EDS.inductance(eslH * 1e9));
                  }
                  modelText = detailParts.join(' / ');
                }
              }
              spec = (ref ? ref + ' → ' : '') + (modelText || '建议低 ESL 型号') + '（BOM 建议）';
            } else if (p.kind === 'widen_trace') {
              const w0 = params.original_width_mm != null ? fmtNum(params.original_width_mm, 2) : '?';
              const w1 = params.target_width_mm != null ? fmtNum(params.target_width_mm, 2) : '?';
              spec = (p.net || '') + (p.layer ? ' · ' + p.layer : '') + ' · ' + w0 + ' → ' + w1 + ' mm';
            } else {
              spec = (p.net || '') +
                (params.x_mm != null && params.y_mm != null ? ' @ (' + fmtNum(params.x_mm, 2) + ', ' + fmtNum(params.y_mm, 2) + ') mm' : '') +
                (params.drill_mm != null ? ' · 孔 ' + fmtNum(params.drill_mm, 2) + ' mm' : '');
            }
            const gainParts = [];
            if (st.saved_mv != null && Number.isFinite(Number(st.saved_mv))) {
              const sv = Number(st.saved_mv);
              gainParts.push((sv >= 0 ? '-' : '+') + fmtNum(Math.abs(sv), 2) + ' mV');
            }
            if (st.saved_peak_ohm && st.saved_peak_ohm.pdn != null && Number.isFinite(Number(st.saved_peak_ohm.pdn))) {
              const sp = Number(st.saved_peak_ohm.pdn) * 1000;
              if (Math.abs(sp) >= 0.05) {
                gainParts.push('PDN ' + (sp >= 0 ? '-' : '+') + fmtNum(Math.abs(sp), 1) + ' mΩ');
              }
            }
            const stepEnt = typeof InspectableItems !== 'undefined' && InspectableItems
              ? InspectableItems.from('joint_step', p, { index: idx, step: st.step, net: p.net || js.net || netName })
              : null;
            const hasLoc = stepEnt ? stepEnt.canFocusInternal() : Boolean(
              (params.x_mm != null && params.y_mm != null) ||
              (Array.isArray(params.start_mm) && Array.isArray(params.end_mm)) ||
              params.refdes
            );
            const stepTargetId = stepEnt ? stepEnt.id : ('joint_' + (p.patch_id || st.step || idx));
            const stepActiveCls = state.activeTarget && state.activeTarget.id === stepTargetId ? ' row-active' : '';
            const stepActHtml = stepEnt && typeof InspectableController !== 'undefined' && InspectableController
              ? InspectableController.renderActionButtons(stepEnt, { dataStepIdx: idx })
              : '<button type="button" class="btn btn-xs loc-joint-step" data-step-idx="' + idx + '"' + (hasLoc ? '' : ' disabled') + '>定位</button>';
            return '<tr class="row-clickable' + stepActiveCls + '" tabindex="0" data-step-idx="' + idx + '" data-target-id="' + escapeHtml(stepTargetId) + '">' +
              '<td class="mono">#' + escapeHtml(st.step != null ? st.step : (idx + 1)) + '</td>' +
              '<td><span class="badge ' + (isMlcc ? 'warn' : 'info') + '">' + escapeHtml(kindLabel) + '</span>' +
              (isMlcc ? ' <span class="badge warn" title="仅作 BOM 选型建议">BOM 换料</span>' : '') + '</td>' +
              '<td class="mono">' + escapeHtml(spec) + '</td>' +
              '<td class="mono">' + escapeHtml(gainParts.join(' · ') || '—') + '</td>' +
              '<td>' + stepActHtml + '</td>' +
              '</tr>';
          }).join('') +
          '</tbody></table>';

      const mlccNoteHtml = mlccPatches.length > 0
        ? '<div style="margin-top:var(--sp-2);font-size:var(--fs-meta);color:var(--text-secondary);">' +
          '<strong>BOM 换料建议（' + mlccPatches.length + ' 项）：</strong>仅用于原理图/BOM 选型核对。' +
          '</div>'
        : '';

      const geomBtnHtml = geomPatches.length > 0
        ? '<button id="btnSelectJointGeom" type="button" class="btn btn-xs">勾选方案中的几何修改（' + geomPatches.length + ' 项）</button>'
        : '';
      const writeIntentBtnHtml = (js.updated_intent && typeof js.updated_intent === 'object') || mlccPatches.length > 0
        ? '<button id="btnWriteJointMlccIntent" type="button" class="btn btn-xs btn-primary">写回电容选型至电源意图</button>'
        : '';

      return (
        '<div class="compare-card" id="jointSynthCard" style="margin-bottom:var(--sp-2);border-left:3px solid var(--accent);">' +
        '<div class="compare-card-head" style="flex-wrap:wrap;gap:var(--sp-2);">' +
        '<span style="display:flex;align-items:center;gap:var(--sp-2);flex-wrap:wrap;">' +
        '<strong>联合预算优化方案 · ' + escapeHtml(js.net || '') + '</strong>' +
        certBadge +
        '<span class="badge info">已用 K=' + escapeHtml(used.K || 0) + '/' + escapeHtml(budget.K || 0) +
        (traceWideningEnabled() ? ' · W=' + escapeHtml(used.W || 0) + '/' + escapeHtml(budget.W || 0) : '') +
        ' · M=' + escapeHtml(used.M || 0) + '/' + escapeHtml(budget.M || 0) + '</span>' +
        '</span>' +
        '<span class="pane-head-actions">' +
        geomBtnHtml +
        writeIntentBtnHtml +
        '<button type="button" class="btn btn-xs btn-ghost btn-clear-joint">清除</button>' +
        '</span>' +
        '</div>' +
        '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(132px,1fr));gap:var(--sp-2);margin-top:var(--sp-2);">' +
        atoms.join('') +
        '</div>' +
        indepHtml +
        stepsHtml +
        mlccNoteHtml +
        '</div>'
      );
    })();

    const dcStudyHtml = (() => {
      const ds = state.dcViaStudyResult;
      if (!ds) return '';
      if (ds.rebuild_required || ds.error_code === 'REBUILD_REQUIRED') {
        return (
          '<div class="compare-card" id="dcViaStudyCard" style="margin-bottom:8px;border-left:3px solid var(--verdict-warn)">' +
          '<div class="compare-card-head">' +
          '<strong>压降预览：需要完整重算</strong>' +
          '<button type="button" class="btn btn-xs btn-ghost btn-clear-dcstudy">清除</button>' +
          '</div>' +
          '<div class="field-label" style="margin-top:4px">' + escapeHtml(ds.error || ds.user_message || '该候选过孔超出固定晶格增量模型边界，请使用「先试算」。') + '</div>' +
          '</div>'
        );
      }
      if (!ds.ok) return '';
      const addedStr = Array.isArray(ds.added_via_peak_a) && ds.added_via_peak_a.length
        ? ds.added_via_peak_a.map((a, i) => 'V+' + (i + 1) + ': ' + EDS.currents([a])).join(' · ')
        : '--';
      const topExisting = Array.isArray(ds.existing_via_peak_a)
        ? ds.existing_via_peak_a
            .slice()
            .sort((a, b) => Math.abs(b.delta_a || 0) - Math.abs(a.delta_a || 0))
            .slice(0, 3)
            .map((v) => v.via_id + ': ' + EDS.currents([v.before_a, v.after_a], ' → '))
            .join(' · ')
        : '';
      return (
        '<div class="compare-card" id="dcViaStudyCard" style="margin-bottom:8px;border-left:3px solid var(--accent)">' +
        '<div class="compare-card-head">' +
        '<strong>压降预览 · ' + escapeHtml(ds.net || '') + ' (' + (ds.study_cache_hit ? '复用 LU 分解' : '首次分解') + ' · ' + fmtNum(ds.elapsed_ms, 1) + ' ms)</strong>' +
        '<button type="button" class="btn btn-xs btn-ghost btn-clear-dcstudy">清除</button>' +
        '</div>' +
        '<div class="mono" style="margin-top:4px;font-size:12px">' +
        '压降: <strong>' + fmtNum(ds.baseline_drop_mv, 2) + ' → ' + fmtNum(ds.updated_drop_mv, 2) + ' mV</strong>' +
        ' (' + (typeof savedQuantity === 'function' ? savedQuantity(ds.saved_mv, 2, 'mV') : ((Number(ds.saved_mv) >= 0 ? '减少 ' : '增加 ') + fmtNum(Math.abs(Number(ds.saved_mv)), 2) + ' mV')) + ' / ' + (typeof savedQuantity === 'function' ? savedQuantity(ds.saved_pct, 1, '%') : ((Number(ds.saved_pct) >= 0 ? '减少 ' : '增加 ') + fmtNum(Math.abs(Number(ds.saved_pct)), 1) + '%')) + ')' +
        ' · 焦耳损耗: ' + fmtNum(ds.baseline_loss_w, 4) + ' → ' + fmtNum(ds.updated_loss_w, 4) + ' W' +
        ' · 残差: ' + (ds.residual != null ? Number(ds.residual).toExponential(1) : '--') +
        '</div>' +
        '<div class="field-label mono" style="margin-top:3px">新增孔峰值电流: ' + escapeHtml(addedStr) +
        (topExisting ? ' ｜ 原有过孔分流: ' + escapeHtml(topExisting) : '') + '</div>' +
        '</div>'
      );
    })();

    const patchesTable = patches.length === 0
      ? EDS.EmptyState({ description: '当前网络暂无可自动添加的补孔建议。' })
      : '<table class="phy-table phy-table-patches"><colgroup><col class="col-chk"/><col class="col-kind"/><col class="col-net"/><col class="col-spec"/><col class="col-act"/></colgroup><thead><tr><th>选</th><th>编号 / 类型</th><th>网络</th><th>规格与说明</th><th>操作</th></tr></thead><tbody>' +
        patches.map((p, i) => {
          const applied = state.appliedPatchIds.has(p.patch_id);
          const canApply = isPatchPreviewable(p) && !applied && !state.txRunning;
          const checked = canApply && state.selectedPatchIds.has(p.patch_id) ? ' checked' : '';
          const targetId = 'patch_' + (p.patch_id || i);
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const kindLabel = p.kind_label || translatePatchKind(p.kind);
          let specLine;
          const customLineSpec = typeof formatLinePatchSpec === 'function' ? formatLinePatchSpec(p) : '';
          if (customLineSpec) {
            specLine = customLineSpec;
          } else if (isWidenPatch(p)) {
            const wg = resolveWidenGeometry(p);
            const wStr = Number.isFinite(wg.targetW) ? '目标线宽 ' + fmtNum(wg.targetW / MIL_PER_MM, 2) + ' mm' : '目标线宽未提供';
            const segCnt = Number(p.segment_count || (Array.isArray(p.segments_mm) ? p.segments_mm.length : 1));
            const chainNote = segCnt > 1 ? ' · 整条 ' + segCnt + ' 段走线' : '';
            specLine = hasTraceApi()
              ? '加宽走线 · ' + wStr + chainNote + '（同一 DRC 门控事务）'
              : '加宽走线 · ' + wStr + chainNote + '（在 EDA 中手动调整）';
          } else {
            const rcParts = [];
            if (p.est_loop_inductance_nh != null && Number.isFinite(Number(p.est_loop_inductance_nh))) {
              rcParts.push('回流电感 L_loop≈' + EDS.inductance(p.est_loop_inductance_nh));
            }
            if (p.est_r_reduction_pct != null && Number.isFinite(Number(p.est_r_reduction_pct))) {
              rcParts.push('预计降阻 -' + Number(p.est_r_reduction_pct).toFixed(0) + '%');
            }
            if (p.dual_layer_copper) {
              rcParts.push('双层铜皮直连');
            }
            const rcTag = rcParts.length > 0 ? ' · ' + rcParts.join(' · ') : '';
            specLine = p.native_supported
              ? '位置 (' + fmtNum(p.x_mm != null ? p.x_mm : (p.x_mil / MIL_PER_MM), 2) + ', ' +
                fmtNum(p.y_mm != null ? p.y_mm : (p.y_mil / MIL_PER_MM), 2) + ' mm) · 孔径 ' +
                fmtNum(p.hole_mil, 1) + ' / 焊盘 ' + fmtNum(p.diameter_mil, 1) + ' mil' + rcTag
              : '建议微调位置后手动放置' + rcTag;
          }
          const desc = p.explanation || p.description || '';
          const appliedTag = applied ? ' <span class="badge ok">已应用</span>' : '';
          const activeRulesPatch = typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : {};
          const jWarnPatch = Number.isFinite(Number(activeRulesPatch.jWarnAMm2)) ? Number(activeRulesPatch.jWarnAMm2) : 65;
          const railOkNow = summary && summary.max_drop_mv != null && Number(summary.max_drop_mv) < 50 && Number(summary.peak_j_a_per_mm2 || 0) < jWarnPatch;
          const sigNetStr = String(p.signal_net || '');
          const isLowSpeedSig = /(?:^|[_-])(?:SWCLK|SWDIO|SWO|JTAG|RENUM|RENUMN|RST|NRST|RESET|LED|KEY|BTN|BOOT|I2C|SCL|SDA|UART|TXD|RXD)(?:$|[_-\d])/i.test(sigNetStr);
          const isHighPriority = p.kind === 'add_current_via' ||
            (p.kind === 'add_stitching_via' && !isLowSpeedSig && /(?:USB|DP|DM|DIFF|DDR|MIPI|PCIE|HDMI|ETH|LVDS)/i.test(sigNetStr));
          const priTag = isHighPriority
            ? ' <span class="badge warn" title="建议优先处理的高速回流或载流问题">优先</span>'
            : ((isWidenPatch(p) && railOkNow) || p.kind === 'add_stitching_via'
              ? ' <span class="badge info" title="低速参考或当前压降已达标，此项为可选优化">可选</span>'
              : '');
          const patchEnt = typeof InspectableItems !== 'undefined' && InspectableItems
            ? InspectableItems.from('patch', p, { index: i })
            : null;
          const hasCoords = patchEnt
            ? patchEnt.canFocusInternal()
            : ((Number.isFinite(Number(p.x_mm)) && Number.isFinite(Number(p.y_mm))) ||
               (Number.isFinite(Number(p.x_mil)) && Number.isFinite(Number(p.y_mil))));
          const widenPatchBtnHtml = typeof widenAction === 'function' ? widenAction(p) : '';
          const patchActHtml = patchEnt && typeof InspectableController !== 'undefined' && InspectableController
            ? InspectableController.renderActionButtons(patchEnt, { dataIdx: i, extraHtml: widenPatchBtnHtml })
            : ('<button class="btn btn-xs loc-patch" data-idx="' + i + '" type="button"' + (hasCoords ? '' : ' disabled title="此项没有可定位的坐标"') + '>定位</button>' + widenPatchBtnHtml);
          return '<tr class="row-clickable' + activeCls + '" tabindex="0" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td><input type="checkbox" class="chk-patch" data-pid="' + escapeHtml(p.patch_id) + '"' +
            checked + (canApply ? '' : ' disabled') + ' /></td>' +
            '<td><span class="badge ' + (isPatchSelectable(p) ? 'info' : 'warn') + '">P' + (i + 1) + ' ' + escapeHtml(kindLabel) + '</span>' + priTag + appliedTag + '</td>' +
            '<td class="mono phy-net-cell" title="' + escapeHtml(p.net) + '">' + escapeHtml(p.net) + '</td>' +
            '<td><div class="cell-main mono">' + escapeHtml(specLine) + '</div>' +
            (desc ? '<div class="cell-sub">' + escapeHtml(desc) + '</div>' : '') +
            '</td>' +
            '<td>' + patchActHtml + '</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

    const cleanAdviceText = (raw) => String(raw || '')
      .replace(/（[^）]*(?:未自动放置|覆铜区域而非单根走线|周围空间不足)[^）]*）/g, '')
      .replace(/\([^)]*(?:未自动放置|覆铜区域而非单根走线|周围空间不足)[^)]*\)/g, '')
      .replace(/^需手动(?:优化|调整位置|调整)\s*[:：]\s*/, '')
      .replace(/建议手动/g, '建议')
      .replace(/\s{2,}/g, ' ')
      .trim();

    const normalizeAdviceEntry = (d) => {
      if (typeof d === 'string') {
        let txt = d.trim();
        let netBadge = '';
        const netMatch = txt.match(/^\[([^\]]+)\]\s*/);
        if (netMatch) {
          netBadge = netMatch[1].trim();
          txt = txt.slice(netMatch[0].length).trim();
        }
        txt = txt.replace(/^需手动(?:优化|调整位置|调整)\s*[:：]\s*/, '');
        const colonIdx = txt.search(/[:：]/);
        let target = '';
        let bodyTxt = txt;
        if (colonIdx > 0 && colonIdx < 48) {
          target = cleanAdviceText(txt.slice(0, colonIdx));
          bodyTxt = cleanAdviceText(txt.slice(colonIdx + 1));
        } else {
          bodyTxt = cleanAdviceText(txt);
        }
        bodyTxt = bodyTxt || '建议挪开周围走线后加宽铜皮或补充过孔。';
        const unitLabel = /走线|加宽|推挤|补铜/.test(target + ' ' + bodyTxt) ? '段' : '处';
        return { netBadge, target, bodyTxt, unitLabel };
      }
      const netBadge = d && d.net ? String(d.net).trim() : '';
      const rawKind = (d && (d.kind_label || translatePatchKind(d.kind))) || '';
      const rawTitle = cleanAdviceText(d && d.title ? d.title : rawKind);
      const layerDisp = d && d.layer ? formatLayerDisplay(d.layer, d.layer_display) : '';
      const targetParts = [];
      if (rawTitle) targetParts.push(rawTitle);
      if (layerDisp && !rawTitle.includes(layerDisp)) targetParts.push(layerDisp);
      const target = targetParts.join(' · ') || '布线与铜皮优化';
      const rawFix = (d && (d.fix_suggestion || d.advice || d.explanation || d.message)) || '';
      const bodyTxt = cleanAdviceText(rawFix) || '建议挪开周围信号线后加宽走线，或增加铜厚/平行铺铜层。';
      const kindStr = String((d && d.kind) || '').toLowerCase();
      const unitLabel = (kindStr === 'widen_trace' || kindStr === 'shove_trace' || kindStr === 'add_copper_strap' || /走线|加宽/.test(target))
        ? '段'
        : '处';
      return { netBadge, target, bodyTxt, unitLabel };
    };

    const groupedAdvice = [];
    const adviceGroupMap = new Map();
    for (const d of downgraded) {
      const norm = normalizeAdviceEntry(d);
      const key = norm.netBadge + '\u0000' + norm.target + '\u0000' + norm.bodyTxt;
      const existing = adviceGroupMap.get(key);
      if (existing) {
        existing.count += 1;
        if (!existing.sampleRaw && d && typeof d === 'object') existing.sampleRaw = d;
      } else {
        const entry = Object.assign({ count: 1, sampleRaw: (d && typeof d === 'object') ? d : null }, norm);
        adviceGroupMap.set(key, entry);
        groupedAdvice.push(entry);
      }
    }

    const adviceEntityAt = (idx) => {
      const g = groupedAdvice[idx];
      if (!g || typeof InspectableItems === 'undefined' || !InspectableItems) return null;
      const src = g.sampleRaw ? Object.assign({}, g.sampleRaw, { net: g.sampleRaw.net || g.netBadge }) : { net: g.netBadge };
      return InspectableItems.from('downgraded_advice', src, {
        index: idx,
        net: g.netBadge || (g.sampleRaw && g.sampleRaw.net) || netName,
        label: g.target || '优化建议',
      });
    };

    const renderGroupedAdviceItem = (g, idx) => {
      const countBadge = g.count > 1
        ? '<span class="badge info mono advice-count" title="合并自 ' + g.count + ' 条同类建议">×' + g.count + ' ' + escapeHtml(g.unitLabel) + '</span>'
        : '';
      const advEnt = adviceEntityAt(idx);
      const locatable = Boolean(advEnt && advEnt.canFocusInternal());
      const advTargetId = advEnt ? advEnt.id : ('advice_' + idx);
      const activeCls = locatable && state.activeTarget && state.activeTarget.id === advTargetId ? ' row-active' : '';
      const rowAttrs = locatable
        ? ' data-entity-row="advice" data-advice-idx="' + idx + '" data-target-id="' + escapeHtml(advTargetId) + '" tabindex="0"'
        : '';
      const actHtml = locatable && typeof InspectableController !== 'undefined' && InspectableController
        ? InspectableController.renderActionButtons(advEnt, { dataIdx: idx })
        : '';
      return '<div class="advice-item' + (locatable ? ' row-clickable' : '') + activeCls + '"' + rowAttrs + '>' +
        (g.netBadge || g.target || countBadge || actHtml
          ? '<div class="advice-item-head">' +
            (g.netBadge ? '<span class="badge info mono">[' + escapeHtml(g.netBadge) + ']</span>' : '') +
            (g.target ? '<span class="advice-target">' + escapeHtml(g.target) + '</span>' : '') +
            countBadge +
            actHtml +
            '</div>'
          : '') +
        '<div class="advice-text">' + escapeHtml(g.bodyTxt) + '</div>' +
      '</div>';
    };

    const adviceSummaryBadge = downgraded.length > groupedAdvice.length
      ? ' <span class="badge info mono">' + groupedAdvice.length + ' 类 · 共 ' + downgraded.length + ' 处</span>'
      : '';
    const downgradedHtml = groupedAdvice.length > 0
      ? '<div class="section-box advice-box"><div class="section-title">优化建议' + adviceSummaryBadge + '</div><div class="advice-list">' +
        groupedAdvice.map((g, idx) => renderGroupedAdviceItem(g, idx)).join('') +
        '</div></div>'
      : '';

    const pendingConfirm = Boolean(state.patchApplyConfirmPending) &&
      nativeCount > 0 && !state.txRunning && !progress;
    const selectedForConfirm = pendingConfirm
      ? patches.filter((p) => isPatchSelectable(p) && state.selectedPatchIds.has(p.patch_id) && !state.appliedPatchIds.has(p.patch_id))
      : [];
    const confirmWidenCount = selectedForConfirm.filter((p) => isWidenPatch(p)).length;
    const confirmViaCount = selectedForConfirm.length - confirmWidenCount;
    const applyConfirmHtml = pendingConfirm
      ? '<div class="patch-apply-confirm" role="alertdialog" aria-label="确认修改 PCB">' +
        '<div class="patch-apply-confirm-text"><strong>即将修改当前 PCB：</strong>' +
        (confirmViaCount > 0 ? '放置 ' + confirmViaCount + ' 个过孔；' : '') +
        (confirmWidenCount > 0 ? '加宽 ' + confirmWidenCount + ' 段走线；' : '') +
        '并重建全板铺铜，前后各运行一次原生 DRC（新增错误自动回滚，建议先保存或备份当前 PCB，支持 Ctrl+Z 撤销）。</div>' +
        '<span class="pane-head-actions">' +
        '<button id="btnConfirmApplyTransaction" class="btn btn-xs btn-amber" type="button">确认修改</button>' +
        '<button id="btnCancelApplyTransaction" class="btn btn-xs btn-ghost" type="button">取消</button>' +
        '</span>' +
        '</div>'
      : '';

    body.innerHTML =
      '<div class="patch-toolbar">' +
      '<button id="btnPatchStitch" class="btn btn-xs" type="button">四步缝合与扇出</button>' +
      '<button id="btnJointToggle" class="btn btn-xs" type="button" aria-controls="jointSynthDrawer" aria-expanded="' + (state.jointDrawerOpen ? 'true' : 'false') + '">联合预算寻优 ' + (state.jointDrawerOpen ? '▴' : '▾') + '</button>' +
      '<span class="field-label">已选 <strong id="patchSelCount" class="patch-count">' + previewCount + '</strong> 项建议</span>' +
      '<span class="pane-head-actions">' +
      '<button id="btnDcViaStudy" data-ep-track="dc_via_preview" class="btn" type="button"' + (state.txRunning || state.dcViaStudyRunning || previewCount === 0 ? ' disabled' : '') +
      ' title="对比加宽走线、添加过孔前后的压降和电流分配">预览压降</button>' +
      '<button id="btnWhatIf" class="btn" type="button"' + (state.txRunning || state.whatIfRunning || previewCount === 0 ? ' disabled' : '') +
      ' title="' + GLOSSARY.preview + '">先试算</button>' +
      '<button id="btnApplyTransaction" class="btn btn-amber" type="button"' + (progress || state.txRunning || state.boardDirty || nativeCount === 0 || pendingConfirm ? ' disabled' : '') +
      ' title="' + (state.boardDirty ? '画布已变更，同步并检查后可应用修改' : progress ? '完成本次检查并确认最终建议后可修改 PCB' :
        '在 PCB 中应用勾选的过孔/走线修改并执行原生 DRC 校验（支持 Ctrl+Z 撤销）') +
        '">应用所选修改…</button>' +
      '<button id="btnExportComparisonHtmlTop" class="btn btn-xs" type="button"' + (!state.boardToken || state.exportingReport ? ' disabled' : '') +
      ' title="导出零外链单文件交互式离线对比报告">导出离线报告</button>' +
      '</span>' +
      '</div>' +
      jointDrawerHtml +
      applyConfirmHtml +
      compareHtml +
      jointCardHtml +
      dcStudyHtml +
      whatIfHtml +
      drcHtml +
      patchesTable +
      downgradedHtml;

    const btnJointToggle = $('btnJointToggle');
    if (btnJointToggle) {
      btnJointToggle.addEventListener('click', () => {
        AppStore.patchUi({ jointDrawerOpen: !state.jointDrawerOpen }, { silent: true });
        renderRightPane();
      });
    }
    const btnJointCollapse = $('btnJointCollapse');
    if (btnJointCollapse) {
      btnJointCollapse.addEventListener('click', () => {
        AppStore.patchUi({ jointDrawerOpen: false }, { silent: true });
        renderRightPane();
      });
    }
    const syncJointForm = () => {
      if (!state.jointSynthForm) {
        AppStore.patchUi({ jointSynthForm: { K: 2, W: 2, M: 1, dropMv: '', includeReturnDc: false, includePdn: true } }, { silent: true });
      }
      const f = state.jointSynthForm;
      if ($('jointBudgetK')) f.K = $('jointBudgetK').value;
      if ($('jointBudgetW')) f.W = $('jointBudgetW').value;
      if ($('jointBudgetM')) f.M = $('jointBudgetM').value;
      if ($('jointTargetDropMv')) f.dropMv = $('jointTargetDropMv').value;
      if ($('jointIncludeReturnDc')) f.includeReturnDc = Boolean($('jointIncludeReturnDc').checked);
      if ($('jointIncludePdn')) f.includePdn = Boolean($('jointIncludePdn').checked);
      if ($('jointLoopMask')) f.loopMask = $('jointLoopMask').value;
      if ($('jointTransferMask')) f.transferMask = $('jointTransferMask').value;
      if ($('jointPdnMask')) f.pdnMask = $('jointPdnMask').value;
      if ($('jointWDrop')) f.wDrop = $('jointWDrop').value;
      if ($('jointWLoss')) f.wLoss = $('jointWLoss').value;
      if ($('jointWLoop')) f.wLoop = $('jointWLoop').value;
      if ($('jointWTransfer')) f.wTransfer = $('jointWTransfer').value;
      if ($('jointWPdn')) f.wPdn = $('jointWPdn').value;
      if ($('jointAcFmin')) f.acFminHz = $('jointAcFmin').value;
      if ($('jointAcFmax')) f.acFmaxHz = $('jointAcFmax').value;
      if ($('jointPdnFmin')) f.pdnFminHz = $('jointPdnFmin').value;
      if ($('jointPdnFmax')) f.pdnFmaxHz = $('jointPdnFmax').value;
      if ($('jointSrcR')) f.sourceRMohm = $('jointSrcR').value;
      if ($('jointSrcL')) f.sourceLNh = $('jointSrcL').value;
      if ($('jointViaSource')) f.viaSource = $('jointViaSource').value;
      if ($('jointSwapPasses')) f.swapPasses = $('jointSwapPasses').value;
      if ($('jointMlccCatalog')) f.mlccCatalogJson = $('jointMlccCatalog').value;
    };
    for (const fid of [
      'jointBudgetK', 'jointBudgetW', 'jointBudgetM', 'jointTargetDropMv', 'jointIncludeReturnDc', 'jointIncludePdn',
      'jointLoopMask', 'jointTransferMask', 'jointPdnMask', 'jointWDrop', 'jointWLoss', 'jointWLoop', 'jointWTransfer', 'jointWPdn',
      'jointAcFmin', 'jointAcFmax', 'jointPdnFmin', 'jointPdnFmax', 'jointSrcR', 'jointSrcL', 'jointViaSource', 'jointSwapPasses', 'jointMlccCatalog',
    ]) {
      const fel = $(fid);
      if (fel) {
        fel.addEventListener('input', syncJointForm);
        fel.addEventListener('change', syncJointForm);
      }
    }
    const btnRunJoint = $('btnRunJointSynth');
    if (btnRunJoint) {
      btnRunJoint.addEventListener('click', () => {
        syncJointForm();
        handleJointSynthesisPreview();
      });
    }
    const btnWriteJointIntent = $('btnWriteJointMlccIntent');
    if (btnWriteJointIntent) {
      btnWriteJointIntent.addEventListener('click', async () => {
        if (typeof handleWriteJointMlccToIntent === 'function') {
          await handleWriteJointMlccToIntent();
        }
      });
    }
    body.querySelectorAll('.btn-clear-joint').forEach((b) => {
      b.addEventListener('click', () => {
        AppStore.patchAnalysis({ jointSynthesisResult: null });
        renderRightPane();
        scheduleHeatmapRender();
      });
    });
    const btnSelJointGeom = $('btnSelectJointGeom');
    if (btnSelJointGeom) {
      btnSelJointGeom.addEventListener('click', () => {
        const js = state.jointSynthesisResult;
        if (!js || !Array.isArray(js.patches)) return;
        const geom = js.patches.filter((p) => p && p.kind !== 'fit_mlcc' && p.kind !== 'replace_mlcc');
        let matched = 0;
        for (const jp of geom) {
          const jParams = (jp.params && typeof jp.params === 'object') ? jp.params : {};
          let targetPatch = patches.find((p) => p.patch_id === jp.patch_id && isPatchPreviewable(p) && !state.appliedPatchIds.has(p.patch_id));
          if (!targetPatch) {
            const jx = jParams.x_mm != null
              ? Number(jParams.x_mm)
              : (Array.isArray(jParams.start_mm) && Array.isArray(jParams.end_mm)
                ? (Number(jParams.start_mm[0]) + Number(jParams.end_mm[0])) / 2
                : NaN);
            const jy = jParams.y_mm != null
              ? Number(jParams.y_mm)
              : (Array.isArray(jParams.start_mm) && Array.isArray(jParams.end_mm)
                ? (Number(jParams.start_mm[1]) + Number(jParams.end_mm[1])) / 2
                : NaN);
            if (Number.isFinite(jx) && Number.isFinite(jy)) {
              let bestD = 2.0;
              for (const cand of patches) {
                if (!isPatchPreviewable(cand) || state.appliedPatchIds.has(cand.patch_id)) continue;
                if (isWidenPatch(cand) !== (jp.kind === 'widen_trace')) continue;
                const cx = cand.x_mm != null ? Number(cand.x_mm) : (cand.x_mil != null ? Number(cand.x_mil) / MIL_PER_MM : NaN);
                const cy = cand.y_mm != null ? Number(cand.y_mm) : (cand.y_mil != null ? Number(cand.y_mil) / MIL_PER_MM : NaN);
                if (!Number.isFinite(cx) || !Number.isFinite(cy)) continue;
                const d = Math.hypot(cx - jx, cy - jy);
                if (d < bestD) {
                  bestD = d;
                  targetPatch = cand;
                }
              }
            }
          }
          if (targetPatch) {
            state.selectedPatchIds.add(targetPatch.patch_id);
            matched += 1;
          }
        }
        AppStore.patchUi({ patchApplyConfirmPending: false }, { silent: true });
        renderRightPane();
        scheduleHeatmapRender();
        if (matched > 0) {
          showBanner('已勾选 ' + matched + ' 项几何修改建议（过孔与走线，不含 BOM 换料）。', 'ok');
        } else {
          showBanner('联合方案中的 ' + geom.length + ' 项几何修改已叠加到热图，请通过步骤表「定位」核对坐标。', 'info');
        }
      });
    }
    const jointCardEl = body.querySelector('#jointSynthCard');
    if (jointCardEl && typeof InspectableItems !== 'undefined' && InspectableItems &&
        typeof InspectableController !== 'undefined' && InspectableController) {
      InspectableController.bindList(
        jointCardEl,
        (row, btn) => {
          const js = state.jointSynthesisResult;
          if (!js || !Array.isArray(js.steps)) return null;
          const rawIdx = (btn && btn.getAttribute('data-step-idx')) || (row && row.getAttribute('data-step-idx'));
          if (rawIdx == null) return null;
          const st = js.steps[Number(rawIdx)];
          if (!st) return null;
          const p = (Array.isArray(js.patches) ? js.patches : []).find((x) => x.patch_id === st.patch_id);
          if (!p) return null;
          return InspectableItems.from('joint_step', p, {
            index: Number(rawIdx),
            step: st.step,
            net: p.net || js.net || netName,
          });
        },
        { rowSelector: 'tr[data-step-idx]' }
      );
    } else {
      body.querySelectorAll('.loc-joint-step').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const js = state.jointSynthesisResult;
          if (!js || !Array.isArray(js.steps)) return;
          const st = js.steps[Number(btn.getAttribute('data-step-idx'))];
          if (!st) return;
          const p = (Array.isArray(js.patches) ? js.patches : []).find((x) => x.patch_id === st.patch_id);
          if (!p) return;
          const params = (p.params && typeof p.params === 'object') ? p.params : {};
          let xMm = params.x_mm != null ? Number(params.x_mm) : NaN;
          let yMm = params.y_mm != null ? Number(params.y_mm) : NaN;
          if ((!Number.isFinite(xMm) || !Number.isFinite(yMm)) && Array.isArray(params.start_mm) && Array.isArray(params.end_mm)) {
            xMm = (Number(params.start_mm[0]) + Number(params.end_mm[0])) / 2;
            yMm = (Number(params.start_mm[1]) + Number(params.end_mm[1])) / 2;
          }
          const target = {
            net: p.net || js.net || netName,
            layer: p.layer || '',
            refdes: params.refdes || '',
            x_mm: Number.isFinite(xMm) ? xMm : undefined,
            y_mm: Number.isFinite(yMm) ? yMm : undefined,
          };
          locateTarget(target, {
            mode: 'internal',
            net: target.net,
            targetId: 'joint_' + (p.patch_id || st.step),
            layer: target.layer,
            label: translatePatchKind(p.kind) + (params.refdes ? ' · ' + params.refdes : ''),
          });
        });
      });
    }

    const btnDcStudy = $('btnDcViaStudy');
    if (btnDcStudy) {
      btnDcStudy.addEventListener('click', () => handleDcViaStudyPreview());
    }
    const btnStudy = $('btnDcViaStudy');
    if (btnStudy) btnStudy.disabled = state.txRunning || state.dcViaStudyRunning ||
      previewCount === 0;
    const btnWi = $('btnWhatIf');
    if (btnWi) {
      btnWi.addEventListener('click', handleWhatIfPrecheck);
    }
    const btnTx = $('btnApplyTransaction');
    if (btnTx) {
      // Step 1 of 2: reveal the inline confirmation; the board is only touched on 确认修改.
      btnTx.addEventListener('click', () => {
        AppStore.patchUi({ patchApplyConfirmPending: true }, { silent: true });
        renderRightPane();
      });
    }
    const btnTxConfirm = $('btnConfirmApplyTransaction');
    if (btnTxConfirm) {
      btnTxConfirm.addEventListener('click', () => {
        AppStore.patchUi({ patchApplyConfirmPending: false }, { silent: true });
        handleApplySelectedPatches();
      });
    }
    const btnTxCancel = $('btnCancelApplyTransaction');
    if (btnTxCancel) {
      btnTxCancel.addEventListener('click', () => {
        AppStore.patchUi({ patchApplyConfirmPending: false }, { silent: true });
        renderRightPane();
      });
    }
    const btnExpTop = $('btnExportComparisonHtmlTop');
    if (btnExpTop) {
      btnExpTop.addEventListener('click', handleExportComparisonHtml);
    }
    body.querySelectorAll('.btn-export-html').forEach((b) => {
      b.addEventListener('click', handleExportComparisonHtml);
    });
    body.querySelectorAll('.btn-clear-dcstudy').forEach((b) => {
      b.addEventListener('click', () => {
        AppStore.patchAnalysis({ dcViaStudyResult: null });
        renderRightPane();
      });
    });
    body.querySelectorAll('.btn-clear-whatif').forEach((b) => {
      b.addEventListener('click', () => {
        AppStore.patchAnalysis({ whatIfResult: null, whatIfStale: false });
        renderRightPane();
      });
    });
    body.querySelectorAll('.chk-patch').forEach((chk) => {
      chk.addEventListener('click', (ev) => ev.stopPropagation());
      chk.addEventListener('change', () => {
        const pid = chk.getAttribute('data-pid');
        if (chk.checked) state.selectedPatchIds.add(pid);
        else state.selectedPatchIds.delete(pid);
        const selPatch = { dcViaStudyResult: null };
        if ($('dcViaStudyCard')) $('dcViaStudyCard').remove();
        if (state.whatIfResult) selPatch.whatIfStale = true;
        if (state.patchApplyConfirmPending) {
          // Selection changed under an open confirmation: close it so the summary is never stale.
          selPatch.patchApplyConfirmPending = false;
          AppStore.patchAnalysis(selPatch, { silent: true });
          renderRightPane();
          scheduleHeatmapRender();
          return;
        }
        AppStore.patchAnalysis(selPatch, { silent: true });
        // Update count, buttons & canvas overlay in-place without rebuilding DOM (preserves scroll position)
        updatePatchSelectionToolbarInPlace();
        scheduleHeatmapRender();
      });
    });
    if (typeof bindWidenActions === 'function') bindWidenActions(body);
    const patchesTableEl = body.querySelector('.phy-table-patches');
    if (patchesTableEl && typeof InspectableItems !== 'undefined' && InspectableItems &&
        typeof InspectableController !== 'undefined' && InspectableController) {
      InspectableController.bindList(
        patchesTableEl,
        (row, btn) => {
          const rawIdx = (btn && btn.getAttribute('data-idx')) || (row && row.getAttribute('data-idx'));
          const idx = rawIdx != null ? Number(rawIdx) : -1;
          const p = patches[idx];
          return p ? InspectableItems.from('patch', p, { index: idx }) : null;
        },
        { rowSelector: 'tr.row-clickable' }
      );
    } else {
      const previewPatchAt = (idx) => {
        const p = patches[idx];
        if (!p) return;
        const targetId = 'patch_' + (p.patch_id || idx);
        const label = 'P' + (idx + 1) + ' ' + (p.kind_label || translatePatchKind(p.kind));
        locateTarget(p, { mode: 'internal', net: p.net, targetId, label });
        AppStore.select({ ws: 'physics', kind: 'patch', id: targetId, item: p, label });
      };
      body.querySelectorAll('.loc-patch').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          previewPatchAt(Number(btn.getAttribute('data-idx')));
        });
      });
      body.querySelectorAll('.phy-table-patches tr.row-clickable').forEach((tr) => {
        const onActivate = () => previewPatchAt(Number(tr.getAttribute('data-idx')));
        if (typeof EDS !== 'undefined' && typeof EDS.bindKeyboardRow === 'function') {
          EDS.bindKeyboardRow(tr, onActivate, {
            selectGroup: 'tr.row-clickable',
            selected: tr.classList.contains('row-active'),
          });
        } else {
          tr.addEventListener('click', (event) => {
            if (event.target.closest('button,input')) return;
            onActivate();
          });
        }
      });
    }
    const adviceListEl = body.querySelector('.advice-list');
    if (adviceListEl && typeof InspectableController !== 'undefined' && InspectableController) {
      InspectableController.bindList(
        adviceListEl,
        (row, btn) => {
          const rawIdx = (btn && btn.getAttribute('data-idx')) || (row && row.getAttribute('data-advice-idx'));
          return rawIdx != null ? adviceEntityAt(Number(rawIdx)) : null;
        },
        { rowSelector: '.advice-item[data-entity-row]' }
      );
    }
  }

  function initPhysicsVerticalSplitter() {
    const handle = $('phySplitHandle');
    const splitEl = handle && handle.parentElement;
    const heroEl = splitEl && splitEl.querySelector('.ws-phy-hero');
    if (!handle || !splitEl || !heroEl || handle.dataset.splitterBound) return;
    if (typeof EDS === 'undefined' || !EDS || typeof EDS.attachSplitter !== 'function') return;
    handle.dataset.splitterBound = '1';
    EDS.attachSplitter(handle, {
      direction: 'vertical',
      targetEl: splitEl,
      sizeEl: heroEl,
      cssVar: '--phy-hero-h',
      label: '调整热图与列表高度',
      activeClass: 'has-custom-split',
      min: 160,
      max: () => (splitEl.clientHeight || 520) - handle.offsetHeight - 120,
      storageKey: 'eds.split.physicsHero',
      onResize: () => {
        if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
      },
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initPhysicsVerticalSplitter, { once: true });
  } else {
    initPhysicsVerticalSplitter();
  }
