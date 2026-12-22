  // ===== Right Inspector Pane (EasyEDA Pro DRC-Style Overview + Detail Tabs) =====
  function buildFallbackFindings(analysis, netName) {
    const out = [];
    const rules = typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : null;
    const hs = (analysis && analysis.hotspots) || [];
    for (let i = 0; i < hs.length; i++) {
      const h = hs[i];
      const density = Number(h.current_density_a_mm2 || 0);
      const sev = h.severity_level ? normalizeSeverity(h.severity_level)
        : density >= (rules?.jErrorAMm2 ?? 120) ? 'error' : density >= (rules?.jWarnAMm2 ?? 65) ? 'warn' : 'ok';
      if (sev === 'ok') continue;
      out.push({
        id: 'hs_' + (h.rank || i + 1) + '_' + (h.layer || ''),
        category: 'ir_drop',
        rule: '压降与载流',
        rule_code: h.rule_code || 'PHY_CURRENT_DENSITY',
        severity_level: sev,
        title: h.title || ('热点 #' + (h.rank || i + 1) + '：电流密度 ' + fmtNum(h.current_density_a_mm2, 1) + ' A/mm²，压降 ' + fmtNum(h.drop_mv, 1) + ' mV'),
        net: netName,
        layer: h.layer,
        layer_display: h.layer_display,
        explanation: h.explanation || '此处铜皮截面偏窄或电流集中，容易引起局部压降增大和发热。',
        fix_suggestion: h.fix_suggestion || '加宽此处电源走线或铺铜，必要时在附近并联过孔分流。',
        x_mm: h.x_mm,
        y_mm: h.y_mm,
        x_mil: h.x_mil,
        y_mil: h.y_mil,
        zoom_box_mil: h.zoom_box_mil,
      });
    }
    const vias = (analysis && analysis.overloaded_vias) || [];
    for (let i = 0; i < vias.length; i++) {
      const v = vias[i];
      const u = Number(v.utilization || 0);
      const sev = v.severity_level ? normalizeSeverity(v.severity_level) : (u * 100 >= (rules?.viaErrorUtilPct ?? 100) ? 'error' : u * 100 >= (rules?.viaWarnUtilPct ?? 80) ? 'warn' : 'ok');
      if (sev === 'ok') continue;
      out.push({
        id: 'via_' + (v.via_id || i + 1),
        category: 'via',
        rule: '过孔载流',
        severity_level: sev,
        title: v.title || ('过孔 ' + (v.via_id || ('V' + (i + 1))) + ' 负载率 ' + (u * 100).toFixed(0) + '%'),
        net: v.net || netName,
        layer: '',
        explanation: v.explanation || ('实测电流 / 安全额定 ' + EDS.currents([v.current_a, v.max_current_a]) + '。'),
        fix_suggestion: v.fix_suggestion || '在附近并联 1~2 个相同网络过孔分担电流，或切到「缝合地过孔」自动放置。',
        x_mm: v.x_mm,
        y_mm: v.y_mm,
        x_mil: v.x_mil,
        y_mil: v.y_mil,
        zoom_box_mil: v.zoom_box_mil,
      });
    }
    const splits = (analysis && analysis.return_path_violations) || [];
    for (let i = 0; i < splits.length; i++) {
      const sp = splits[i];
      const sev = normalizeSeverity(sp.severity_level, sp.severity);
      out.push({
        id: splitTargetId(sp),
        category: 'return_path',
        kind: sp.kind,
        kind_label: sp.kind_label,
        ref_layer: sp.ref_layer,
        length_mm: sp.length_mm,
        rule: '地平面跨分割',
        severity_level: sev,
        title: sp.title || (sp.net + ' ' + (sp.kind_label || translateSplitKind(sp.kind))),
        net: sp.net,
        layer: sp.layer,
        layer_display: sp.layer_display,
        explanation: sp.explanation || sp.message || '高速信号下方参考铜皮存在缝隙，回流路径被迫绕行。',
        fix_suggestion: sp.fix_suggestion || '',
        fix_patch_ids: sp.fix_patch_ids || [],
        x_mm: sp.x_mm,
        y_mm: sp.y_mm,
        x_mil: sp.x_mil,
        y_mil: sp.y_mil,
        zoom_box_mil: sp.zoom_box_mil,
      });
    }
    const order = { error: 0, warn: 1, ok: 2 };
    out.sort((a, b) => (order[a.severity_level] ?? 2) - (order[b.severity_level] ?? 2));
    return out;
  }

  function updateOverviewTabBadge() {
    const badge = $('tabCntOverview');
    if (!badge) return;
    if (!state.analysis) {
      badge.style.display = 'none';
      return;
    }
    const netName = (state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
    const findings = Array.isArray(state.analysis.findings)
      ? state.analysis.findings
      : buildFallbackFindings(state.analysis, netName);
    const errCnt = findings.filter((f) => normalizeSeverity(f.severity_level) === 'error').length;
    const warnCnt = findings.filter((f) => normalizeSeverity(f.severity_level) === 'warn').length;
    const total = errCnt + warnCnt;
    if (!total && state.analysisProgress) {
      badge.style.display = 'none';
      return;
    }
    badge.style.display = 'inline-flex';
    badge.textContent = String(total);
    badge.className = 'tab-count ' + (errCnt > 0 ? 'err' : warnCnt > 0 ? 'warn' : 'ok');
  }

  function sampleImportHtml() {
    if (!state.sample) return '';
    const path = state.sample.export_path;
    return '<div class="section-box"><strong>示例板</strong>' +
      '<div class="cell-sub">在面板中可先试算。要在嘉立创 EDA 定位和补孔，请通过「文件 → 导入 → 嘉立创EDA专业版」打开示例工程。</div>' +
      (path ? '<div class="cell-sub">' + escapeHtml(path) + '</div>' +
        '<button type="button" class="btn btn-xs" data-copy-sample>复制路径</button>'
        : '<div class="cell-sub">示例工程也位于引擎发布包的「示例工程」目录。</div>') +
      '</div>';
  }

  function bindSampleImport(body) {
    const button = body.querySelector('[data-copy-sample]');
    if (!button) return;
    button.addEventListener('click', async () => {
      button.textContent = await copyTextToClipboard(state.sample.export_path) ? '已复制' : '请手动复制';
    });
  }

  function renderPhysicsGuideIntro(overlay) {
    if (typeof PhysicsPanel !== 'undefined' && PhysicsPanel.standard()) {
      PhysicsPanel.intro(overlay);
      return;
    }
    overlay.innerHTML =
      '<div class="phy-guide-card' + ($('railQuickBar') ? '' : ' section-box') + '">' +
        '<div class="phy-guide-steps"><span>①选电源网络</span> → ' +
          '<span>②自动切主铜层看压降</span> → <span>③双击热点回 EDA 定位</span></div>' +
        '<div class="phy-guide-actions">' +
          '<button type="button" id="btnPhyGuideSync" class="btn btn-xs btn-primary">同步并检查</button> ' +
          '<button type="button" id="btnPhyGuideDemo" class="btn btn-xs">体验示例板</button>' +
        '</div>' +
      '</div>';
    overlay.querySelector('#btnPhyGuideSync').addEventListener('click', () => {
      if (state.txRunning || state.activeBusyTasks > 0) return;
      const action = $('btnPhysicsPrimary');
      if (action) action.click(); // Same path as the toolbar, including standalone file selection.
      else handleReadCurrentPcb({ autoAnalyze: true });
    });
    overlay.querySelector('#btnPhyGuideDemo').addEventListener('click', () => {
      if (!state.connected) {
        showBanner('请先连接求解器引擎，再体验示例板。', 'warn', {
          actionLabel: '打开引擎状态', onAction: () => EngineController.open(),
        });
        return;
      }
      handleOpenBuiltinDemo();
    });
  }

  function renderEmptyOnboarding(body) {
    const engine = state.connected
      ? '<details><summary>✓ 本地引擎已连接</summary>面板可运行 PCB 检查。</details>'
      : '<div><button type="button" class="btn btn-xs" id="engineGuide">打开后端状态</button></div>';
    const pcb = state.boardToken
      ? '<details><summary>✓ 已读取 PCB</summary>' + escapeHtml(state.filename) + '</details>'
      : state.connected
        ? '<div>在嘉立创 EDA 打开 PCB 后会自动读取，也可直接打开内置示例板。</div>'
        : '<div>需先启动后端；连接后端后将自动读取当前打开的 PCB，也可打开内置示例板。</div>';
    const check = state.boardToken
      ? '核对电压和负载电流，点击「同步并检查」。'
      : '读取后可运行电源与回流检查。';
    body.innerHTML = EDS.EmptyState({
      title: '开始 PCB 检查',
      actionHtml: '<div class="empty-steps">' + engine + pcb + '<div>' + check + '</div></div>' +
        (!state.boardToken ? '<button id="btnOpenBuiltinDemo" type="button" class="btn btn-xs"' +
          (state.connected ? '>打开示例板' : ' disabled>打开示例板（需先启动后端）') + '</button>' : ''),
    }) + sampleImportHtml();
    if ($('engineGuide')) $('engineGuide').onclick=EngineController.open;
    const demo = $('btnOpenBuiltinDemo');
    if (demo) demo.addEventListener('click', handleOpenBuiltinDemo);
    bindSampleImport(body);
  }

  // Keep overview copy independent of quantitative report headlines, including older engines.
  const findingCopy = {
    POWER_PATH: ['供电路径压降或电流密度偏高', '导电截面不足会增加局部电阻和电流密度，可能导致压降增大或发热。'],
    PHY_CURRENT_DENSITY: ['局部电流密度过高', '电流集中会增加单位体积的电阻损耗，可能引起局部温升。'],
    PHY_IR_DROP: ['供电路径压降偏高', '供电路径上的电阻会降低负载端电压，可能影响器件稳定运行。'],
    PHY_VIA_LOAD: ['过孔载流裕量不足', '孔壁铜层的导电截面有限，电流集中可能导致过孔过热。'],
    PHY_TEMP: ['局部温度或温升偏高', '持续高温会加速材料老化，降低器件可靠性。'],
    SI_SPLIT_CROSSING: ['信号走线跨越参考平面分割区', '参考平面不连续会增大回流环路面积，增加辐射和串扰风险。'],
    SI_ANTIPAD_VOID: ['信号走线跨越过孔避空区', '密集的过孔避空区会破坏参考平面的连续性，引起局部阻抗变化。'],
    SI_MISSING_STITCH: ['信号换层处缺少就近回流过孔', '回流路径延长会增加环路电感，可能引起串扰和辐射。'],
    LAY_POUR_NECK: ['铺铜局部收窄', '导电截面减小会增大局部电阻和电流密度。'],
    LAY_PAD_SPOKES: ['热焊盘连接总宽度不足', '连接线过窄会增加焊盘附近的压降和温升。'],
    LAY_DECOUPLING_MISSING: ['电源引脚缺少就近去耦电容', '局部储能不足可能增大负载瞬态引起的电压波动。'],
    LAY_DECOUPLING_OPEN: ['去耦回路不完整', '回路断开会使去耦电容无法提供瞬态电流。'],
    LAY_DECOUPLING_LENGTH: ['去耦回路过长', '回路寄生电感会降低高频去耦效果。'],
    LAY_DECOUPLING_AREA: ['去耦回路面积过大', '回路面积增大会增加寄生电感和电磁耦合。'],
    LAY_PROTECTION_RETURN: ['保护器件接地路径过长', '接地路径的寄生电感会增大瞬态残余电压。'],
    LAY_PROTECTION_ORDER: ['接口保护器件布置顺序异常', '瞬态过电压可能在保护器件有效钳位前到达受保护引脚。'],
    LAY_FEEDBACK_LENGTH: ['反馈路径过长', '反馈走线易耦合开关噪声，影响输出电压稳定性。'],
    LAY_SHUNT_SHARED: ['采样路径与大电流路径共用导体', '共用导体的压降会引入电流测量误差。'],
    LAY_THERMAL_VIAS: ['散热焊盘有效过孔不足', '跨层导热能力不足可能导致器件结温升高。'],
  };

  function findingSummary(item) {
    const code = item.rule_code || ({via:'PHY_VIA_LOAD', thermal:'PHY_TEMP',
      ir_drop:'POWER_PATH'})[item.category] ||
      ({split_crossing:'SI_SPLIT_CROSSING', antipad_void:'SI_ANTIPAD_VOID', layer_transition:'SI_MISSING_STITCH'})[item.kind];
    const copy = findingCopy[code];
    const rule = item.rule_name || item.rule;
    const level = normalizeSeverity(item.severity_level, item.severity);
    let title = copy?.[0] || rule || item.headline || item.title || '物理检查';
    if (level === 'ok') title = (rule || '检查项') + '通过';
    else if (code === 'PHY_VIA_LOAD' && level === 'error') title = '过孔载流超限';
    else if (code === 'PHY_CURRENT_DENSITY' && level === 'warn') title = '局部电流密度偏高';
    else if (code === 'PHY_TEMP') title = item.unit === 'K' ? '局部温升偏高' : '局部温度偏高';
    return {title, why: copy?.[1] || item.why || ''};
  }

  function findingGuidanceHtml(item) {
    const {title, why} = findingSummary(item);
    return '<div class="cell-main"><strong>' + escapeHtml(title) + '</strong></div>' +
      (why ? '<details class="finding-why"><summary>为什么</summary>' + escapeHtml(why) + '</details>' : '');
  }

  function findingPoint(item) {
    if (typeof InspectableItems !== 'undefined' && InspectableItems) {
      const g = InspectableItems.resolveGeometry(item);
      if (g && g.xMm != null && g.yMm != null) return [g.xMm, g.yMm];
      return null;
    }
    const valid = n => n != null && n !== '' && Number.isFinite(Number(n));
    if (valid(item.x_mm) && valid(item.y_mm)) return [Number(item.x_mm), Number(item.y_mm)];
    if (valid(item.x_mil) && valid(item.y_mil)) return [item.x_mil / MIL_PER_MM, item.y_mil / MIL_PER_MM];
    const b = item.zoom_box_mil;
    if (Array.isArray(b) && b.length === 4 && b.every(valid)) {
      const [left, right, top, bottom] = b.map(Number);
      return [(left + right) / (2 * MIL_PER_MM), (top + bottom) / (2 * MIL_PER_MM)];
    }
    return null;
  }

  function findingPatches(item, preview) {
    const linked = new Set(item.fix_patch_ids || []);
    return ((state.analysis && state.analysis.patches) || []).filter((patch) =>
      linked.has(patch.patch_id) && !state.appliedPatchIds.has(patch.patch_id) &&
      (preview ? isPatchPreviewable(patch) : isPatchSelectable(patch)));
  }

  function findingActionsHtml(item, targetId) {
    const raw = (typeof InspectableItem !== 'undefined' && item instanceof InspectableItem)
      ? item.raw
      : item;
    const preview = !canLocateBoardInEda();
    const canFix = findingPatches(raw, preview).length > 0;
    const fixHtml = canFix
      ? '<button type="button" class="btn btn-xs" data-finding-fix' +
        (state.txRunning || state.whatIfRunning ? ' disabled' : '') + '>' + (preview ? '先试算' : '修复…') + '</button>'
      : '';
    if (typeof InspectableItems !== 'undefined' && InspectableItems &&
        typeof InspectableController !== 'undefined' && InspectableController) {
      const entity = (typeof InspectableItem !== 'undefined' && item instanceof InspectableItem)
        ? item
        : InspectableItems.from('finding', raw, targetId != null ? { targetId } : undefined);
      return InspectableController.renderActionButtons(entity, {
        previewLabel: '定位',
        previewAttr: 'data-finding-locate',
        wrapClass: 'eds-ins-actions',
        extraHtml: fixHtml,
      });
    }
    return '<div class="eds-ins-actions">' +
      '<button type="button" class="btn btn-xs" data-finding-locate' +
      (findingPoint(raw) ? ' title="在当前画布中定位"' : ' disabled title="此项没有可定位的坐标"') + '>定位</button>' +
      fixHtml +
      '</div>';
  }

  function selectFinding(item, targetId, kind, opts) {
    const resolvedKind = kind || 'finding';
    if (typeof InspectableItems !== 'undefined' && InspectableItems &&
        typeof InspectableController !== 'undefined' && InspectableController) {
      const entity = item instanceof InspectableItem
        ? item
        : InspectableItems.from(resolvedKind, item, Object.assign({ targetId }, opts || {}));
      return InspectableController.preview(entity, opts);
    }
    const label = resolvedKind === 'finding' ? findingSummary(item).title : item.headline || item.title || item.rule || '物理预检';
    const point = findingPoint(item);
    const target = { id: targetId, kind: resolvedKind, label, net: item.net || state.analysis?.summary?.net,
      layer: item.layer || item.start_layer, xMm: point?.[0], yMm: point?.[1] };
    state.activeTarget = target;
    syncActiveRowHighlight();
    AppStore.select({ ws: 'physics', kind: resolvedKind, id: targetId, item, label });
    if (!point) {
      if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
      return;
    }
    switchLayerIfAvailable(target.layer);
    if (target.layer && state.activeLayer && !String(target.layer).includes('->') &&
        typeof layerNamesMatch === 'function' && !layerNamesMatch(target.layer, state.activeLayer)) {
      target.layer = null;
    }
    if (typeof focusPcbCanvasAt === 'function') focusPcbCanvasAt(point[0], point[1], 12);
    if (typeof requestAnimationFrame === 'function') {
      requestAnimationFrame(() => {
        if (state.activeTarget === target && typeof focusPcbCanvasAt === 'function') focusPcbCanvasAt(point[0], point[1], 12);
      });
    }
  }

  function bindFindingActions(container, item, id) {
    const raw = (typeof InspectableItem !== 'undefined' && item instanceof InspectableItem)
      ? item.raw
      : item;
    if (typeof InspectableItems !== 'undefined' && InspectableItems &&
        typeof InspectableController !== 'undefined' && InspectableController) {
      const entity = (typeof InspectableItem !== 'undefined' && item instanceof InspectableItem)
        ? item
        : InspectableItems.from('finding', raw, { targetId: id });
      InspectableController.bindActionContainer(container, entity);
    } else {
      const locate = container.querySelector('[data-finding-locate]');
      const locateItem = () => selectFinding(raw, id, 'finding');
      if (locate) locate.addEventListener('click', (event) => { event.stopPropagation(); locateItem(); });
    }
    const fix = container.querySelector('[data-finding-fix]');
    if (fix && (!fix.dataset || fix.dataset.fixBound !== '1')) {
      if (fix.dataset) fix.dataset.fixBound = '1';
      fix.addEventListener('click', (event) => {
        event.stopPropagation();
        const preview = !canLocateBoardInEda();
        openSelectedRepairs(findingPatches(raw, preview), preview);
      });
    }
  }

  function openSelectedRepairs(patches, preview) {
    if (!patches.length || state.txRunning || state.whatIfRunning) return;
    state.selectedPatchIds = new Set(patches.map((p) => p.patch_id));
    state.patchApplyConfirmPending = false;
    state.dcViaStudyResult = null;
    if ($('dcViaStudyCard')) $('dcViaStudyCard').remove();
    if (state.whatIfResult) state.whatIfStale = true;
    switchRightTab('patches');
    if (preview) handleWhatIfPrecheck();
  }

  function updatePatchSelectionToolbarInPlace() {
    const nativeCount = getSelectedCandidatePatches().length;
    const previewCount = getSelectedCandidatePatches({ preview: true }).length;
    const countEl = $('patchSelCount');
    if (countEl) countEl.textContent = String(previewCount);
    const btnTx = $('btnApplyTransaction');
    if (btnTx) btnTx.disabled = Boolean(state.analysisProgress) || state.txRunning ||
      nativeCount === 0 || Boolean(state.patchApplyConfirmPending);
    const btnStudy = $('btnDcViaStudy');
    if (btnStudy) btnStudy.disabled = state.txRunning || state.dcViaStudyRunning ||
      previewCount === 0;
    const btnWi = $('btnWhatIf');
    if (btnWi) btnWi.disabled = state.txRunning || state.whatIfRunning || previewCount === 0;
  }

  function renderRailsScanTab(body) {
    const rep = state.railScanReport;
    if (!rep || !Array.isArray(rep.rails)) {
      const canScan = Boolean(state.boardToken && state.rails.length > 0);
      body.innerHTML =
        '<div class="empty">' +
        '<div style="color:var(--text-primary);font-weight:600;margin-bottom:6px;">全板多电源轨一键体检</div>' +
        '<div>自动扫描板卡上全部可分析电源轨，按压降超标率、温升与过孔负载率排序，点击任意电源行即可直达该网络详细分析。</div>' +
        '<div style="margin-top:10px;">' +
        '<button id="btnScanRailsInline" class="btn btn-primary" type="button"' + (canScan ? '' : ' disabled') + '>一键扫描全部电源轨</button>' +
        '</div></div>';
      const btnInline = $('btnScanRailsInline');
      if (btnInline) btnInline.addEventListener('click', handleScanAllRails);
      return;
    }

    const rawRows = rep.rails.slice();
    if (rawRows.length === 0 && !state.railScanRunning) {
      body.innerHTML = '<div class="empty">' +
        (rep.incomplete ? '扫描已停止，尚无完整结果。' : '当前工程未检测到可分析的电源轨。') + '</div>';
      return;
    }

    const sortKey = state.railScanSort.key || 'rank';
    const sortDir = state.railScanSort.dir === 'desc' ? -1 : 1;
    rawRows.sort((a, b) => {
      const av = a[sortKey];
      const bv = b[sortKey];
      if (typeof av === 'string' || typeof bv === 'string') {
        return String(av || '').localeCompare(String(bv || '')) * sortDir;
      }
      const an = av != null && Number.isFinite(Number(av)) ? Number(av) : -Infinity;
      const bn = bv != null && Number.isFinite(Number(bv)) ? Number(bv) : -Infinity;
      return (an - bn) * sortDir;
    });

    const errCnt = rawRows.filter((r) => normalizeSeverity(r.health_level) === 'error').length;
    const warnCnt = rawRows.filter((r) => normalizeSeverity(r.health_level) === 'warn').length;
    const okCnt = rawRows.length - errCnt - warnCnt;
    const activeNet = $('railSelect') ? $('railSelect').value : '';

    const arrowFor = (key) => {
      if (state.railScanSort.key !== key) return '';
      return '<span class="sort-arrow">' + (state.railScanSort.dir === 'asc' ? '▲' : '▼') + '</span>';
    };

    const metaBar =
      '<div class="list-meta-bar">' +
      '<span>已扫描 ' + rawRows.length + ' 路电源：' +
        '<strong style="color:var(--err)">' + errCnt + ' 高风险</strong> · ' +
        '<strong style="color:var(--warn)">' + warnCnt + ' 待优化</strong> · ' +
        '<strong style="color:var(--ok)">' + okCnt + ' 通过</strong>（点击行跳转分析）</span>' +
      '<button id="btnRescanRails" class="btn btn-xs" type="button"' + (state.railScanRunning ? ' disabled' : '') + '>重新扫描</button>' +
      '</div>';

    body.innerHTML =
      (rep.incomplete ? '<div class="phy-stage-wait">扫描已中断，仅显示已完成的电源轨。</div>' : '') +
      (rawRows.length ? metaBar : '') +
      '<table><thead><tr>' +
      '<th class="sortable" data-sort="rank"># ' + arrowFor('rank') + '</th>' +
      '<th class="sortable" data-sort="severity_score">状态' + arrowFor('severity_score') + '</th>' +
      '<th class="sortable" data-sort="net">电源网络' + arrowFor('net') + '</th>' +
      '<th class="sortable" data-sort="max_drop_mv">最大压降 / 占比' + arrowFor('max_drop_mv') + '</th>' +
      '<th class="sortable" data-sort="peak_temp_c">最高温 / 温升' + arrowFor('peak_temp_c') + '</th>' +
      '<th class="sortable" data-sort="via_max_utilization">过孔负载率' + arrowFor('via_max_utilization') + '</th>' +
      '</tr></thead><tbody>' +
      rawRows.map((r) => {
        const sev = normalizeSeverity(r.health_level);
        const activeCls = r.net === activeNet ? ' row-active' : '';
        const dropPct = r.voltage_drop_pct != null && Number.isFinite(Number(r.voltage_drop_pct))
          ? Number(r.voltage_drop_pct).toFixed(1) + '%'
          : '--';
        const limitStr = r.max_drop_limit_mv != null && Number.isFinite(Number(r.max_drop_limit_mv))
          ? ' / 限 ' + fmtNum(r.max_drop_limit_mv, 2) + ' mV'
          : '';
        const loopSub = r.loop_drop_mv != null && Number.isFinite(Number(r.loop_drop_mv))
          ? ' · 回路 ' + fmtNum(r.loop_drop_mv, 2) + ' mV'
          : '';
        const tempTxt = r.peak_temp_c != null && Number.isFinite(Number(r.peak_temp_c))
          ? Number(r.peak_temp_c).toFixed(1) + '°C' +
            (r.peak_temp_rise_c != null ? ' (+' + fmtNum(r.peak_temp_rise_c, 1) + ' K)' : '')
          : '--';
        const viaPct = r.via_max_utilization != null && Number.isFinite(Number(r.via_max_utilization))
          ? (Number(r.via_max_utilization) * 100).toFixed(0) + '%'
          : '--';
        const viaOv = r.overloaded_vias_count != null && Number(r.overloaded_vias_count) > 0
          ? ' <span class="badge err">' + r.overloaded_vias_count + ' 过载</span>'
          : '';
        return '<tr class="row-clickable' + activeCls + '" data-rail-net="' + escapeHtml(r.net) + '">' +
          '<td class="mono">' + escapeHtml(r.rank != null ? r.rank : '-') + '</td>' +
          '<td>' + severityBadgeHtml(sev) + '</td>' +
          '<td class="mono"><div class="cell-main">' + escapeHtml(r.net) + '</div>' +
            '<div class="cell-sub">' + fmtNum(r.nominal_voltage_v, 2) + ' V · ' + EDS.currents([r.current_a]) + '</div></td>' +
          '<td class="mono"><div class="cell-main">' + fmtNum(r.max_drop_mv, 2) + ' mV (' + dropPct + ')</div>' +
            '<div class="cell-sub">' + escapeHtml(limitStr + loopSub) + '</div></td>' +
          '<td class="mono">' + escapeHtml(tempTxt) + '</td>' +
          '<td class="mono">' + escapeHtml(viaPct) + viaOv + '</td>' +
          '</tr>';
      }).join('') +
      '</tbody></table>';

    const btnRescan = $('btnRescanRails');
    if (btnRescan) btnRescan.addEventListener('click', handleScanAllRails);

    body.querySelectorAll('th.sortable').forEach((th) => {
      th.addEventListener('click', () => {
        const key = th.getAttribute('data-sort');
        if (!key) return;
        if (state.railScanSort.key === key) {
          state.railScanSort.dir = state.railScanSort.dir === 'asc' ? 'desc' : 'asc';
        } else {
          state.railScanSort = { key, dir: key === 'rank' || key === 'net' ? 'asc' : 'desc' };
        }
        renderRightPane();
      });
    });

    body.querySelectorAll('tr[data-rail-net]').forEach((tr) => {
      tr.addEventListener('click', async () => {
        const targetNet = tr.getAttribute('data-rail-net');
        if (!targetNet || state.txRunning) return;
        const board = state.boardToken;
        switchRightTab('overview');
        if (typeof selectPhysicsRail === 'function') {
          return selectPhysicsRail(targetNet);
        }
        const sel = $('railSelect');
        if (sel) {
          let exists = false;
          for (const opt of sel.options) {
            if (opt.value === targetNet) {
              opt.selected = true;
              exists = true;
              break;
            }
          }
          if (!exists) {
            const opt = document.createElement('option');
            opt.value = targetNet;
            opt.textContent = targetNet;
            opt.selected = true;
            sel.appendChild(opt);
          }
          syncRailInputs();
        }
        state.userPickedLayerNet = null;
        // A second row click may arrive before the previous rail finished.
        // Cancel only its detail job, not the independent all-rail scan.
        const prior = state.analysisRun;
        if (prior) {
          prior.controller.abort();
          await prior.finished;
          if (board !== state.boardToken || sel?.value !== targetNet) return;
        }
        handleAnalyze({ forceRefresh: false });
      });
    });
  }

