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
        explanation: (typeof stripStandardCitations === 'function' ? stripStandardCitations(v.explanation) : (v.explanation || '')) || ('仿真电流 / 安全额定 ' + EDS.currents([v.current_a, v.max_current_a]) + '。'),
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

  function renderPhysicsEmptyState(container, opts) {
    if (!container) return;
    const surface = opts?.surface === 'pane' ? 'pane' : 'canvas';
    const isStandard = Boolean(opts?.standard);
    const connected = Boolean(state.connected);
    const hasBoard = Boolean(state.boardToken);
    const busy = Boolean(state.txRunning || state.activeBusyTasks > 0);
    const endpoint = typeof getValidatedBridgeBase === 'function' ? getValidatedBridgeBase() : DEFAULT_BRIDGE_URL;
    const epInfo = typeof classifyEngineEndpoint === 'function' ? classifyEngineEndpoint(endpoint) : null;
    const isRemote = Boolean(epInfo && !epInfo.isLoopback);
    const cleanVer = (typeof formatRunningEngineVersion === 'function'
      ? formatRunningEngineVersion(state.engineDisplayVersion || state.engineVersion)
      : '') || String(state.engineDisplayVersion || state.engineVersion || '').trim();

    const readinessBanner = connected
      ? '<div class="phy-engine-banner is-ready" role="status">' +
          '<span class="phy-engine-banner-dot" aria-hidden="true"></span>' +
          '<span class="phy-engine-banner-text">' +
            '<strong>' + (isRemote ? '远程计算引擎已就绪' : '本地计算引擎已就绪') + '</strong>' +
            (cleanVer ? '<span class="phy-engine-banner-ver">v' + escapeHtml(cleanVer) + '</span>' : '') +
          '</span>' +
          '<button type="button" class="btn btn-xs btn-ghost" data-empty-action="setup">引擎状态</button>' +
        '</div>'
      : '<div class="phy-engine-banner is-disconnected" role="status">' +
          '<div class="phy-engine-banner-info">' +
            '<span class="phy-engine-banner-dot" aria-hidden="true"></span>' +
            '<div class="phy-engine-banner-copy">' +
              '<strong>计算引擎未连接</strong>' +
              '<span>请先安装或启动本地引擎，或配置远程引擎地址。</span>' +
            '</div>' +
          '</div>' +
          '<div class="phy-engine-banner-actions">' +
            '<button type="button" class="btn btn-xs btn-primary" data-empty-action="setup">配置并启动引擎</button>' +
            '<button type="button" class="btn btn-xs btn-ghost" data-empty-action="remote">配置远程地址</button>' +
          '</div>' +
        '</div>';

    const guideText = hasBoard
      ? '已读取 PCB（' + escapeHtml(state.filename || '当前板卡') + '），核对电压和负载电流后点击「同步并检查」。'
      : connected
        ? '在嘉立创 EDA 中打开 PCB 后即可同步，也可打开本地文件或体验内置示例板。'
        : '引擎未连接时可直接离线预览内置示例板；连接引擎后可一键同步当前 PCB 或打开本地文件。';

    const syncIdAttr = surface === 'canvas' ? ' id="btnPhyGuideSync"' : '';
    const fileIdAttr = surface === 'canvas' ? ' id="btnPhyGuideOpenLocal"' : '';
    const demoIdAttr = surface === 'canvas' ? ' id="btnPhyGuideDemo"' : ' id="btnOpenBuiltinDemo"';
    const disabledAttr = (!connected || busy) ? ' disabled' : '';
    const disabledTitle = !connected ? ' title="请先连接计算引擎"' : '';
    const demoDisabledAttr = busy ? ' disabled' : '';
    const demoTitle = connected
      ? ' title="一键加载内置参考示例板"'
      : ' title="离线瞬时预览内置参考示例板，无需连接引擎"';
    const syncBtnClass = connected ? 'btn btn-xs btn-primary' : 'btn btn-xs';
    const demoBtnClass = !connected ? 'btn btn-xs btn-primary' : 'btn btn-xs';
    const syncLabel = connected ? '同步并检查' : '同步并检查（需先连接引擎）';
    const demoLabel = connected ? '体验示例板' : '体验示例板（离线预览）';
    const showFileBtn = isStandard || Boolean($('btnLocalFile'));

    const dropHintHtml = !hasBoard
      ? '<button type="button" class="eds-board-drop-hint" data-empty-action="file" title="从电脑选择原生 EDA（.epro2 / .epcb2 / .epru / .eprj3 / .kicad_pcb / .kicad_pro / .kicad_sch）或 IPC-2581（.xml / .cvg）、ODB++（.tgz / .tar.gz / .zip）文件"' + disabledAttr + disabledTitle + '>' +
          '<span class="eds-board-drop-icon" aria-hidden="true">' +
            '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">' +
              '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>' +
              '<polyline points="14 2 14 8 20 8"/>' +
              '<path d="M12 18v-6"/>' +
              '<path d="m9 15 3-3 3 3"/>' +
            '</svg>' +
          '</span>' +
          '<span class="eds-board-drop-title">拖放 KiCad 工程包、PCB 或通用制造文件到此处导入</span>' +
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
        '</button>'
      : '';

    const exportTipHtml = !hasBoard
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

    const cardHtml =
      '<div class="phy-guide-card phy-empty-state' + (surface === 'pane' ? ' is-pane' : '') +
        (surface === 'canvas' && !$('railQuickBar') ? ' section-box' : '') +
        '" data-engine-ready="' + (connected ? 'true' : 'false') + '">' +
        '<h2 class="eds-ws-title phy-empty-title">开始 PCB 检查</h2>' +
        readinessBanner +
        '<div class="phy-guide-steps">' + guideText + '</div>' +
        dropHintHtml +
        '<div class="phy-guide-actions">' +
          '<button type="button"' + syncIdAttr + ' class="' + syncBtnClass + '" data-empty-action="sync"' + disabledAttr + disabledTitle + '>' + syncLabel + '</button>' +
          (showFileBtn
            ? '<button type="button"' + fileIdAttr + ' class="btn btn-xs" data-empty-action="file" title="从电脑选择原生 EDA（.epro2 / .epcb2 / .epru / .eprj3 / .kicad_pcb / .kicad_pro / .kicad_sch）或 IPC-2581（.xml / .cvg）、ODB++（.tgz / .tar.gz / .zip）文件"' + disabledAttr + disabledTitle + '>打开文件…</button>'
            : '') +
          (!hasBoard
            ? '<button type="button"' + demoIdAttr + ' class="' + demoBtnClass + '" data-empty-action="demo"' + demoDisabledAttr + demoTitle + '>' + demoLabel + '</button>'
            : '') +
        '</div>' +
        exportTipHtml +
      '</div>';

    container.innerHTML = surface === 'pane' ? cardHtml + sampleImportHtml() : cardHtml;
    if (container.dataset) {
      container.dataset.connected = String(connected);
      container.dataset.hasBoard = String(hasBoard);
      container.dataset.edition = isStandard ? 'standard' : 'advanced';
    }

    const setupBtn = container.querySelector('[data-empty-action="setup"]');
    if (setupBtn) {
      setupBtn.addEventListener('click', () => {
        if (typeof EngineController !== 'undefined' && EngineController) {
          EngineController.open({ tab: 'setup' });
        }
      });
    }
    const remoteBtn = container.querySelector('[data-empty-action="remote"]');
    if (remoteBtn) {
      remoteBtn.addEventListener('click', () => {
        if (typeof EngineController !== 'undefined' && EngineController) {
          EngineController.open({ tab: 'setup', focusEndpoint: true });
        }
      });
    }
    const syncBtn = container.querySelector('[data-empty-action="sync"]');
    if (syncBtn) {
      syncBtn.addEventListener('click', () => {
        if (!state.connected || state.txRunning || state.activeBusyTasks > 0) return;
        const action = $('btnPhysicsPrimary');
        if (action) action.click();
        else if (typeof handleReadCurrentPcb === 'function') handleReadCurrentPcb({ autoAnalyze: true });
      });
    }
    const fileBtns = container.querySelectorAll('[data-empty-action="file"]');
    for (const fileBtn of fileBtns) {
      fileBtn.addEventListener('click', () => {
        if (!state.connected || state.txRunning || state.activeBusyTasks > 0) return;
        const localBtn = $('btnLocalFile');
        if (localBtn) localBtn.click();
        else if ($('fileInput')) $('fileInput').click();
      });
    }
    const demoBtn = container.querySelector('[data-empty-action="demo"]');
    if (demoBtn) {
      demoBtn.addEventListener('click', () => {
        if (state.txRunning || state.activeBusyTasks > 0) return;
        if (typeof EDS !== 'undefined' && EDS?.SpotlightGuide?.dismiss) EDS.SpotlightGuide.dismiss(false);
        if (typeof handleOpenBuiltinDemo === 'function') handleOpenBuiltinDemo();
      });
    }
    if (surface === 'pane') bindSampleImport(container);
  }

  function refreshPhysicsEmptyStates() {
    const overlay = $('phyCanvasGuideOverlay');
    if (overlay && !overlay.hidden && overlay.querySelector('.phy-guide-card')) {
      renderPhysicsGuideIntro(overlay);
    }
    const body = $('rightBody');
    if (!state.analysis && body && body.querySelector('.phy-empty-state')) {
      renderEmptyOnboarding(body);
    }
  }

  if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
    Bus.on('conn:status', refreshPhysicsEmptyStates);
  }

  function renderPhysicsGuideIntro(overlay) {
    const isStandard = typeof PhysicsPanel !== 'undefined' && PhysicsPanel.standard();
    if (isStandard) {
      PhysicsPanel.intro(overlay);
      return;
    }
    renderPhysicsEmptyState(overlay, { surface: 'canvas', standard: false });
  }

  function renderEmptyOnboarding(body) {
    const isStandard = typeof PhysicsPanel !== 'undefined' && PhysicsPanel.standard();
    renderPhysicsEmptyState(body, { surface: 'pane', standard: isStandard });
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
    LAY_ACUTE_ANGLE: ['走线存在锐角折弯（酸蚀陷阱）', '小于 90° 的锐角内侧在蚀刻工艺中易残留药水形成酸蚀陷阱（Acid Trap）导致铜箔过蚀断线，同时在高频下引起局部阻抗突变。'],
    LAY_VIA_IN_PAD: ['未塞孔过孔落入焊盘或距焊盘过近（吸锡风险）', '未树脂塞孔且未阻焊盖油的过孔直接打在 SMD 焊盘内或过近时，回流焊熔融锡膏会沿过孔毛细吸锡，造成虚焊、少锡或立碑。'],
    LAY_COPPER_EDGE_CLEARANCE: ['铜皮或走线距板边净距不足', '走线或铜皮距板边过近在数控铣边或 V-CUT 分板时易出现侧边露铜、铜箔起翘分层或与金属外壳短接风险。'],
    LAY_TOMBSTONE_ASYMMETRY: ['小封装阻容两端热连接不对称（立碑风险）', '0201/0402/0603 阻容一端直连大面积铺铜而另一端仅接细线时，回流焊两端熔锡不同步极易产生拉偏或立碑。'],
    LAY_MOUNTING_HOLE_KEEPOUT: ['安装孔周边器件距孔边过近', '器件过于靠近安装孔边缘在锁付螺钉帽、垫片或铜柱时极易被压损、刮伤或引发绝缘击穿短路。'],
    LAY_COMPONENT_EDGE_CLEARANCE: ['贴片器件距板边工艺距不足', '无工艺边时贴片器件过近板边会被 SMT 导轨顶撞或受分板机械应力导致陶瓷电容/芯片隐裂。'],
    LAY_3W_CROSSTALK_SPACING: ['高速或时钟线并行间距不满足 3W 原则', '高速或时钟线与邻近异网走线长距离并行且边缘净距不足 2 倍线宽（中心距 3W）时，互容互感耦合显著增大，易引发串扰与时序抖动。'],
    LAY_20H_PLANE_PULLBACK: ['电源平面相对相邻地平面内缩不足 20H', '多层板内层电源平面未相对相邻地平面外边缘内缩足够介质厚度倍数时，边缘交变电场易向外辐射导致 EMI 超标。'],
    LAY_HS_PLANE_SPLIT_CROSSING: ['高速信号线跨越相邻参考平面分割缝', '高速、时钟或差分线跨越相邻参考平面分割缝会迫使高频回流绕远，引发阻抗突变、信号反射与强电磁辐射。'],
    LAY_RETURN_VIA_DISTANCE: ['高速信号换层过孔缺少就近伴随回流地过孔', '高速信号换层时若旁侧缺少就近接地过孔提供回流通道，回流电流被迫绕行整个平面，显著恶化信号完整性与 EMI。'],
    LAY_HS_STUB_LENGTH: ['高速信号存在过长分支残桩（Stub）', '高速信号线上拉出的悬空分叉残桩或过长测试点支线会产生末端开路反射与谐振陷波，严重压缩信号眼图裕量。'],
    LAY_DIFF_INTRA_SKEW: ['高速差分对内 P/N 等长偏差超限', '差分对内 P/N 走线长度偏差过大会引入相位偏移并将差模信号转化为共模噪声，导致眼图闭合与辐射超标。'],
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
    const rawWhy = copy?.[1] || item.why || '';
    return {title, why: typeof stripStandardCitations === 'function' ? stripStandardCitations(rawWhy) : rawWhy};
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
    const wTarget = typeof WaiverPopover !== 'undefined' && WaiverPopover
      ? WaiverPopover.resolveWaiverTarget(raw, 'finding', { net: raw && raw.net, refdes: raw && (raw.refdes || raw.component) })
      : null;
    const matchedWaiver = wTarget && wTarget.rule_id && typeof WaiverPopover !== 'undefined' && WaiverPopover
      ? WaiverPopover.matchWaiver(wTarget)
      : null;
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
        waiverTarget: wTarget,
        matchedWaiver,
      });
    }
    let waiveFallbackHtml = '';
    if (wTarget && wTarget.rule_id && typeof WaiverPopover !== 'undefined' && WaiverPopover) {
      const rawSev = normalizeSeverity(raw && raw.severity_level, raw && raw.severity);
      if (matchedWaiver) {
        waiveFallbackHtml = WaiverPopover.renderWaivedBadge(matchedWaiver);
      } else if (rawSev !== 'ok') {
        waiveFallbackHtml = '<button type="button" class="btn btn-xs btn-waive" data-entity-action="waive"' +
          ' data-waive-rule="' + escapeHtml(wTarget.rule_id) + '"' +
          ' data-waive-scope="' + escapeHtml(wTarget.scope || '*') + '" aria-expanded="false" title="为此发现添加签核豁免">豁免…</button>';
      }
    }
    return '<div class="eds-ins-actions">' +
      '<button type="button" class="btn btn-xs" data-finding-locate' +
      (findingPoint(raw) ? ' title="在当前画布中定位"' : ' disabled title="此项没有可定位的坐标"') + '>定位</button>' +
      waiveFallbackHtml +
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
    AppStore.patchUi({ activeTarget: target }, { silent: true });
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
    const patch = {
      selectedPatchIds: new Set(patches.map((p) => p.patch_id)),
      patchApplyConfirmPending: false,
      dcViaStudyResult: null,
    };
    if ($('dcViaStudyCard')) $('dcViaStudyCard').remove();
    if (state.whatIfResult) patch.whatIfStale = true;
    AppStore.patchAnalysis(patch, { silent: true });
    switchRightTab('patches');
    if (preview) handleWhatIfPrecheck();
  }

  function updatePatchSelectionToolbarInPlace() {
    const nativeCount = getSelectedCandidatePatches().length;
    const previewCount = getSelectedCandidatePatches({ preview: true }).length;
    const countEl = $('patchSelCount');
    if (countEl) countEl.textContent = String(previewCount);
    const btnTx = $('btnApplyTransaction');
    if (btnTx) btnTx.disabled = Boolean(state.analysisProgress) || state.txRunning || Boolean(state.boardDirty) ||
      nativeCount === 0 || Boolean(state.patchApplyConfirmPending);
    const btnStudy = $('btnDcViaStudy');
    if (btnStudy) btnStudy.disabled = state.txRunning || state.dcViaStudyRunning ||
      previewCount === 0;
    const btnWi = $('btnWhatIf');
    if (btnWi) btnWi.disabled = state.txRunning || state.whatIfRunning || previewCount === 0;
  }

  function resolveRailPeakCurrentDensity(r, opts) {
    if (!r || typeof r !== 'object') return null;
    const reqDx = opts && Number.isFinite(Number(opts.dxMm)) ? Number(opts.dxMm) : null;
    const candidates = [
      r.peak_j_a_per_mm2,
      r.max_current_density,
      r.max_current_density_a_mm2,
      r.peak_current_density_a_per_mm2,
      r.current_density_a_mm2,
      r.peak_j,
      r.summary && r.summary.peak_j_a_per_mm2,
    ];
    for (let i = 0; i < candidates.length; i += 1) {
      const v = candidates[i];
      if (v != null && v !== '' && typeof v !== 'boolean' && Number.isFinite(Number(v))) {
        return Number(v);
      }
    }
    if (Array.isArray(r.hotspots) && r.hotspots.length > 0) {
      let best = null;
      for (let i = 0; i < r.hotspots.length; i += 1) {
        const h = r.hotspots[i];
        const hv = h && (h.current_density_a_mm2 ?? h.current_density_a_per_mm2);
        if (hv != null && Number.isFinite(Number(hv))) {
          best = best == null ? Number(hv) : Math.max(best, Number(hv));
        }
      }
      if (best != null) return best;
    }
    if (typeof state !== 'undefined' && state && r.net) {
      const geomKey = String(state.geometryHash || state.boardToken || '');
      const bKey = geomKey + '|' + r.net;
      const cached = state.railPeakJByNet && state.railPeakJByNet[bKey];
      if (cached && Number.isFinite(Number(cached.peak_j_a_per_mm2))) {
        const sameCur = r.current_a == null || cached.current_a == null ||
          Math.abs(Number(r.current_a) - Number(cached.current_a)) <= 1e-3;
        const sameDx = reqDx == null || cached.dx_mm == null ||
          Math.abs(reqDx - Number(cached.dx_mm)) <= 1e-3;
        if (sameCur && sameDx) return Number(cached.peak_j_a_per_mm2);
      }
      const matchesSolvedAnalysis = (ana) => {
        if (!ana || typeof ana !== 'object') return null;
        if (ana.__solvedGeomKey && geomKey && ana.__solvedGeomKey !== geomKey) return null;
        const sum = ana.summary;
        if (!sum || sum.net !== r.net || sum.peak_j_a_per_mm2 == null || !Number.isFinite(Number(sum.peak_j_a_per_mm2))) {
          return null;
        }
        const sameCur = r.current_a == null || sum.current_a == null ||
          Math.abs(Number(r.current_a) - Number(sum.current_a)) <= 1e-3;
        const solvedDx = ana.__solvedInputs && Number.isFinite(Number(ana.__solvedInputs.dxMm))
          ? Number(ana.__solvedInputs.dxMm)
          : null;
        const sameDx = reqDx == null || solvedDx == null || Math.abs(reqDx - solvedDx) <= 1e-3;
        return (sameCur && sameDx) ? Number(sum.peak_j_a_per_mm2) : null;
      };
      const activeJ = matchesSolvedAnalysis(state.analysis);
      if (activeJ != null) return activeJ;
      if (state.analysisCache instanceof Map) {
        const prefix = geomKey ? (geomKey + '|') : '';
        for (const [k, entry] of state.analysisCache.entries()) {
          if (prefix && !String(k).startsWith(prefix)) continue;
          const cachedJ = matchesSolvedAnalysis(entry && entry.data);
          if (cachedJ != null) return cachedJ;
        }
      }
    }
    return null;
  }

  function evaluateRailScanRow(r) {
    const rules = typeof getActiveDesignRules === 'function' ? (getActiveDesignRules() || {}) : {};
    const jWarn = Number.isFinite(Number(rules.jWarnAMm2)) ? Number(rules.jWarnAMm2) : 65;
    const jErr = Number.isFinite(Number(rules.jErrorAMm2)) ? Number(rules.jErrorAMm2) : 120;
    const dropWarnPct = Number.isFinite(Number(rules.dropWarnPct)) ? Number(rules.dropWarnPct) : 3;
    const dropErrPct = Number.isFinite(Number(rules.dropErrorPct)) ? Number(rules.dropErrorPct) : 5;
    const tempWarnC = Number.isFinite(Number(rules.tempWarnC)) ? Number(rules.tempWarnC) : 60;
    const tempErrC = Number.isFinite(Number(rules.tempErrorC)) ? Number(rules.tempErrorC) : 85;
    const riseWarnK = Number.isFinite(Number(rules.tempRiseWarnC)) ? Number(rules.tempRiseWarnC) : 25;
    const riseErrK = Number.isFinite(Number(rules.tempRiseErrorC)) ? Number(rules.tempRiseErrorC) : 45;
    const viaWarnPct = Number.isFinite(Number(rules.viaWarnUtilPct)) ? Number(rules.viaWarnUtilPct) : 80;
    const viaErrPct = Number.isFinite(Number(rules.viaErrorUtilPct)) ? Number(rules.viaErrorUtilPct) : 100;

    if (r && typeof r === 'object' && r._server_health_level === undefined) {
      const initBase = r._base_health_level !== undefined
        ? r._base_health_level
        : (r.health_level != null ? r.health_level : 'ok');
      r._server_health_level = initBase;
      r._base_health_level = initBase;
    }

    const sevRank = { error: 0, warn: 1, ok: 2 };
    const baselineRaw = r && r._server_health_level !== undefined
      ? r._server_health_level
      : (r && r._base_health_level !== undefined
          ? r._base_health_level
          : (r && r.health_level != null ? r.health_level : 'ok'));
    let sev = normalizeSeverity(baselineRaw);
    if (!(sev in sevRank)) sev = 'ok';
    const escalate = (next) => {
      if ((sevRank[next] ?? 2) < (sevRank[sev] ?? 2)) sev = next;
    };

    const peakJ = resolveRailPeakCurrentDensity(r);
    let jSev = 'ok';
    if (peakJ != null) {
      if (peakJ >= jErr) {
        jSev = 'error';
        escalate('error');
      } else if (peakJ >= jWarn) {
        jSev = 'warn';
        escalate('warn');
      }
    }

    const numVal = (v) => (v != null && v !== '' && typeof v !== 'boolean' && Number.isFinite(Number(v)) ? Number(v) : null);
    const vDropPct = numVal(r && r.voltage_drop_pct);
    const irRatio = numVal(r && r.ir_drop_ratio);
    const hasCustomDropRules = Number.isFinite(Number(rules.dropWarnPct)) || Number.isFinite(Number(rules.dropErrorPct));
    if (vDropPct != null) {
      if (vDropPct >= dropErrPct) escalate('error');
      else if (vDropPct >= dropWarnPct) escalate('warn');
    } else if (!hasCustomDropRules && irRatio != null) {
      if (irRatio >= 1.0) escalate('error');
      else if (irRatio >= 0.6) escalate('warn');
    }

    const peakTemp = numVal(r && r.peak_temp_c);
    const peakRise = numVal(r && r.peak_temp_rise_c);
    if ((peakTemp != null && peakTemp >= tempErrC) || (peakRise != null && peakRise >= riseErrK)) {
      escalate('error');
    } else if ((peakTemp != null && peakTemp >= tempWarnC) || (peakRise != null && peakRise >= riseWarnK)) {
      escalate('warn');
    }

    const ovVias = numVal(r && r.overloaded_vias_count);
    const viaUtil = numVal(r && r.via_max_utilization);
    const hasCustomViaRules = Number.isFinite(Number(rules.viaWarnUtilPct)) || Number.isFinite(Number(rules.viaErrorUtilPct));
    if (viaUtil != null) {
      if (viaUtil * 100 >= viaErrPct) escalate('error');
      else if (viaUtil * 100 >= viaWarnPct) escalate('warn');
    }
    if (!hasCustomViaRules && ovVias != null && ovVias > 0) {
      escalate('error');
    }

    // Only propagate structural (non-threshold) power findings so live design-rule relaxation never stays latched
    if (typeof state !== 'undefined' && state && !state.rulesDirty && state.analysis && r && r.net) {
      const aSum = state.analysis.summary || {};
      if (aSum.net === r.net && Array.isArray(state.analysis.findings)) {
        const sameCur = r.current_a == null || aSum.current_a == null ||
          Math.abs(Number(r.current_a) - Number(aSum.current_a)) <= 1e-3;
        if (sameCur) {
          for (let i = 0; i < state.analysis.findings.length; i += 1) {
            const f = state.analysis.findings[i];
            if (!f) continue;
            const cat = String(f.category || '').toLowerCase();
            const code = String(f.rule_code || '');
            if (cat === 'return_path' || cat === 'layout' || cat === 'ir_drop' || cat === 'via' || cat === 'thermal' ||
                code.startsWith('LAY_') || code.startsWith('SI_') ||
                code === 'PHY_CURRENT_DENSITY' || code === 'PHY_VIA_LOAD' || code === 'PHY_IR_DROP' || code === 'PHY_THERMAL') {
              continue;
            }
            if (f.net && f.net !== r.net) continue;
            const fSev = normalizeSeverity(f.severity_level, f.severity);
            if (fSev === 'error' || fSev === 'warn') escalate(fSev);
          }
        }
      }
    }

    const baseScore = numVal(r && r.severity_score) ?? 0;
    const jTerm = peakJ != null && jErr > 0 ? (peakJ / jErr) * 2.0 : 0;
    const effectiveScore = Number((baseScore + jTerm).toFixed(3));

    if (r && typeof r === 'object') {
      r.health_level = sev;
    }

    return { sev, peakJ, jSev, jWarn, jErr, effectiveScore };
  }

  function sortAndRankRailScanRows(rows) {
    if (!Array.isArray(rows)) return rows;
    const grade = { error: 0, warn: 1, ok: 2 };
    rows.sort((a, b) => {
      const ea = evaluateRailScanRow(a);
      const eb = evaluateRailScanRow(b);
      return (grade[ea.sev] ?? 2) - (grade[eb.sev] ?? 2) ||
        eb.effectiveScore - ea.effectiveScore ||
        (Number(b.max_drop_mv) || 0) - (Number(a.max_drop_mv) || 0) ||
        (String(a.net || '') < String(b.net || '') ? -1 : String(a.net || '') > String(b.net || '') ? 1 : 0);
    });
    rows.forEach((r, idx) => { r.rank = idx + 1; });
    return rows;
  }

  function renderRailsScanTab(body) {
    const rep = state.railScanReport;
    if (!rep || !Array.isArray(rep.rails)) {
      const canScan = Boolean(state.boardToken && state.rails.length > 0);
      body.innerHTML =
        '<div class="empty">' +
        '<div style="color:var(--text-primary);font-weight:600;margin-bottom:6px;">全板多电源轨一键体检</div>' +
        '<div>自动扫描板卡上全部可分析电源轨，按电流密度集中、压降超标率、温升与过孔负载率综合排序，点击任意电源行即可直达该网络详细分析。</div>' +
        '<div style="margin-top:10px;">' +
        '<button id="btnScanRailsInline" class="btn btn-primary" type="button"' + (canScan ? '' : ' disabled title="同步 PCB 后可扫描全部电源轨"') + '>扫描全部电源轨</button>' +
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

    const evalMap = new Map(rawRows.map((r) => [r, evaluateRailScanRow(r)]));
    if (typeof updateRailsTabBadge === 'function') updateRailsTabBadge();

    const tblCtrl = typeof PhysicsTableController !== 'undefined' ? PhysicsTableController : null;
    const tabState = tblCtrl
      ? tblCtrl.getState('rails', { defaultSort: state.railScanSort || { key: 'rank', dir: 'asc' } })
      : { sort: state.railScanSort || { key: 'rank', dir: 'asc' }, q: '', severity: '' };
    if (tabState.sort && tabState.sort.key) {
      AppStore.patchAnalysis({ railScanSort: { key: tabState.sort.key, dir: tabState.sort.dir } }, { silent: true });
    }

    const railWaiverOf = (r) => {
      if (typeof WaiverPopover === 'undefined' || !WaiverPopover) return { target: null, waiver: null };
      const evRes = evalMap.get(r);
      const defaultRule = evRes && (evRes.jSev === 'error' || evRes.jSev === 'warn')
        ? 'PHY_CURRENT_DENSITY'
        : 'POWER_PATH';
      const target = WaiverPopover.resolveWaiverTarget(r, 'rail', { ruleId: defaultRule, net: r.net });
      return { target, waiver: WaiverPopover.matchWaiver(target) };
    };

    const waiverMap = new Map(rawRows.map((r) => [r, railWaiverOf(r)]));

    const errCnt = rawRows.filter((r) => evalMap.get(r).sev === 'error').length;
    const warnCnt = rawRows.filter((r) => evalMap.get(r).sev === 'warn').length;
    const okCnt = rawRows.length - errCnt - warnCnt;

    let filteredRows = rawRows.filter((r) => {
      const evRes = evalMap.get(r);
      const wInfo = waiverMap.get(r);
      if (state.hidePassed && evRes.sev === 'ok') return false;
      if (state.hideWaived && wInfo && wInfo.waiver) return false;
      if (tabState.severity && evRes.sev !== tabState.severity) return false;
      if (tabState.q && tblCtrl && !tblCtrl.matchesQuery(tabState.q, [r.net, r.nominal_voltage_v, r.precheck?.trial_label_zh])) {
        return false;
      }
      return true;
    });

    const sortKey = (tabState.sort && tabState.sort.key) || 'rank';
    const sortDir = tabState.sort && tabState.sort.dir === 'desc' ? -1 : 1;
    const grade = { error: 0, warn: 1, ok: 2 };
    const railColumns = [
      {
        key: 'rank', label: '#', type: 'number', defaultDir: 'asc',
        compare: (a, b, dirMult) => {
          const ea = evalMap.get(a);
          const eb = evalMap.get(b);
          const gDiff = (grade[ea.sev] ?? 2) - (grade[eb.sev] ?? 2);
          if (gDiff !== 0) return gDiff * dirMult;
          return ((Number(a.rank) || 0) - (Number(b.rank) || 0)) * dirMult;
        },
      },
      {
        key: 'severity_score', label: '状态', type: 'severity', defaultDir: 'desc',
        compare: (a, b, dirMult) => {
          const ea = evalMap.get(a);
          const eb = evalMap.get(b);
          const gDiff = (grade[eb.sev] ?? 2) - (grade[ea.sev] ?? 2);
          if (gDiff !== 0) return gDiff * dirMult;
          return (ea.effectiveScore - eb.effectiveScore) * dirMult;
        },
      },
      { key: 'net', label: '电源网络', type: 'string', defaultDir: 'asc', sortValue: (r) => r.net || '' },
      { key: 'max_drop_mv', label: '最大压降 / 占比', type: 'number', defaultDir: 'desc', sortValue: (r) => r.max_drop_mv },
      { key: 'peak_j_a_per_mm2', label: '峰值电流密度', type: 'number', defaultDir: 'desc', sortValue: (r) => evalMap.get(r).peakJ },
      { key: 'peak_temp_c', label: '最高温 / 温升', type: 'number', defaultDir: 'desc', sortValue: (r) => r.peak_temp_c },
      { key: 'via_max_utilization', label: '过孔负载率', type: 'number', defaultDir: 'desc', sortValue: (r) => r.via_max_utilization },
      { key: 'actions', label: '操作', sortable: false },
    ];
    filteredRows = tblCtrl
      ? tblCtrl.sortRows(filteredRows, railColumns, tabState.sort)
      : filteredRows;

    const activeNet = $('railSelect') ? $('railSelect').value : '';
    const metaBar =
      '<div class="list-meta-bar">' +
      '<span>已扫描 ' + rawRows.length + ' 路电源：' +
        '<strong style="color:var(--verdict-fail-fg)">' + errCnt + ' 高风险</strong> · ' +
        '<strong style="color:var(--verdict-warn-fg)">' + warnCnt + ' 待优化</strong> · ' +
        '<strong style="color:var(--verdict-pass-fg)">' + okCnt + ' 通过</strong>（含峰值电流密度判定，点击行跳转分析）</span>' +
      '<button id="btnExportRailsCsv" class="btn btn-xs meta-export-btn" type="button"' + (!filteredRows.length ? ' disabled' : '') + ' title="导出当前排序下的全板电源扫描结果为 CSV">导出 CSV</button>' +
      '<button id="btnRescanRails" class="btn btn-xs" type="button"' + (state.railScanRunning ? ' disabled' : '') + '>重新扫描</button>' +
      '</div>';

    const toolbarHtml = tblCtrl
      ? tblCtrl.renderToolbar({
          tabKey: 'rails',
          state: tabState,
          searchPlaceholder: '搜索电源网络…',
          facets: [
            {
              key: 'severity',
              placeholder: '全部状态',
              preserveOrder: true,
              options: [['error', '高风险'], ['warn', '待优化'], ['ok', '通过']],
            },
          ],
          counterText: '显示 ' + filteredRows.length + ' / 共 ' + rawRows.length + ' 路电源',
        })
      : '';

    const theadHtml = tblCtrl
      ? tblCtrl.renderHeaderRow(railColumns, tabState.sort)
      : '<tr><th>#</th><th>状态</th><th>电源网络</th><th>最大压降 / 占比</th><th>峰值电流密度</th><th>最高温 / 温升</th><th>过孔负载率</th><th>操作</th></tr>';

    const rowsHtml = filteredRows.length === 0
      ? '<div class="empty">没有符合当前筛选条件的电源轨。</div>'
      : '<table class="phy-table-rails"><thead>' + theadHtml + '</thead><tbody>' +
      filteredRows.map((r, idx) => {
        const evRes = evalMap.get(r);
        const sev = evRes.sev;
        const wInfo = waiverMap.get(r) || { target: null, waiver: null };
        const activeCls = r.net === activeNet ? ' row-active' : '';
        const waivedCls = wInfo.waiver ? ' row-waived' : '';
        const dropPct = r.voltage_drop_pct != null && Number.isFinite(Number(r.voltage_drop_pct))
          ? Number(r.voltage_drop_pct).toFixed(1) + '%'
          : '--';
        const limitStr = r.max_drop_limit_mv != null && Number.isFinite(Number(r.max_drop_limit_mv))
          ? ' / 限 ' + fmtNum(r.max_drop_limit_mv, 2) + ' mV'
          : '';
        const loopSub = r.loop_drop_mv != null && Number.isFinite(Number(r.loop_drop_mv))
          ? ' · 回路 ' + fmtNum(r.loop_drop_mv, 2) + ' mV'
          : '';
        let jCellHtml = '--';
        if (evRes.peakJ != null) {
          const jTxt = fmtNum(evRes.peakJ, 1) + ' A/mm²';
          const jBadge = evRes.jSev === 'error'
            ? ' <span class="badge err">电流集中 ' + escapeHtml(jTxt) + '</span>'
            : (evRes.jSev === 'warn'
                ? ' <span class="badge warn">电流偏高 ' + escapeHtml(jTxt) + '</span>'
                : '');
          jCellHtml = '<div class="cell-main">' + escapeHtml(jTxt) + jBadge + '</div>' +
            '<div class="cell-sub">限值 ' + escapeHtml(evRes.jWarn + ' / ' + evRes.jErr) + ' A/mm²</div>';
        }
        const trial = r.precheck?.trial_label_zh;
        const tempTxt = r.peak_temp_c != null && Number.isFinite(Number(r.peak_temp_c))
          ? Number(r.peak_temp_c).toFixed(1) + '°C' +
            (r.peak_temp_rise_c != null ? ' (+' + fmtNum(r.peak_temp_rise_c, 2) + ' K)' : '')
          : '--';
        const viaPct = r.via_max_utilization != null && Number.isFinite(Number(r.via_max_utilization))
          ? (Number(r.via_max_utilization) * 100).toFixed(0) + '%'
          : '--';
        const viaOv = r.overloaded_vias_count != null && Number(r.overloaded_vias_count) > 0
          ? ' <span class="badge err">' + r.overloaded_vias_count + ' 过载</span>'
          : '';
        const displayRank = sortKey === 'rank' && sortDir === 1 ? (idx + 1) : (r.rank != null ? r.rank : (idx + 1));
        let actCellHtml = '';
        if (wInfo.waiver && typeof WaiverPopover !== 'undefined' && WaiverPopover) {
          actCellHtml = WaiverPopover.renderWaivedBadge(wInfo.waiver);
        } else if (sev !== 'ok' && wInfo.target && wInfo.target.rule_id) {
          actCellHtml = '<button type="button" class="btn btn-xs btn-waive" data-rail-waive="' + escapeHtml(r.net) + '"' +
            ' data-waive-rule="' + escapeHtml(wInfo.target.rule_id) + '"' +
            ' data-waive-scope="' + escapeHtml(wInfo.target.scope || r.net || '*') + '"' +
            ' aria-expanded="false" title="为此电源轨添加签核豁免">豁免…</button>';
        }
        return '<tr class="row-clickable' + activeCls + waivedCls + '" data-rail-net="' + escapeHtml(r.net) + '">' +
          '<td class="mono">' + escapeHtml(displayRank) + '</td>' +
          '<td>' + severityBadgeHtml(sev) + '</td>' +
          '<td class="mono phy-net-cell" title="' + escapeHtml(r.net) + '"><div class="cell-main">' + escapeHtml(r.net) + '</div>' +
            '<div class="cell-sub">' + fmtNum(r.nominal_voltage_v, 2) + ' V · ' + (trial ? escapeHtml(trial) : EDS.currents([r.current_a])) + '</div></td>' +
          '<td class="mono"><div class="cell-main">' + fmtNum(r.max_drop_mv, 3) + ' mV (' + dropPct + ')</div>' +
            '<div class="cell-sub">' + escapeHtml(limitStr + loopSub) + '</div></td>' +
          '<td class="mono">' + jCellHtml + '</td>' +
          '<td class="mono">' + (trial && tempTxt !== '--' ? '试算 ' : '') + escapeHtml(tempTxt) + '</td>' +
          '<td class="mono">' + escapeHtml(viaPct) + viaOv + '</td>' +
          '<td><div class="entity-actions">' + actCellHtml + '</div></td>' +
          '</tr>';
      }).join('') +
      '</tbody></table>';

    body.innerHTML =
      (rep.incomplete ? '<div class="phy-stage-wait">扫描已中断，仅显示已完成的电源轨。</div>' : '') +
      (rawRows.length ? metaBar + toolbarHtml : '') +
      rowsHtml;

    const btnExportRails = body.querySelector('#btnExportRailsCsv');
    if (btnExportRails) {
      btnExportRails.addEventListener('click', () => {
        if (typeof PhysicsExport === 'undefined' || !PhysicsExport) return;
        const boardSlug = PhysicsExport.sanitizeFilenameSegment(state.filename || 'board', 'board');
        const sevLabel = (s) => (s === 'error' ? 'ERROR' : s === 'warn' ? 'WARNING' : 'PASS');
        const numOrEmpty = (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : '');
        const csvRows = filteredRows.map((r, idx) => {
          const evRes = evalMap.get(r);
          const displayRank = sortKey === 'rank' && sortDir === 1 ? (idx + 1) : (r.rank != null ? r.rank : (idx + 1));
          const viaUtilPct = r.via_max_utilization != null && Number.isFinite(Number(r.via_max_utilization))
            ? Number((Number(r.via_max_utilization) * 100).toFixed(2))
            : '';
          return [
            displayRank,
            sevLabel(evRes.sev),
            r.net || '',
            numOrEmpty(r.nominal_voltage_v),
            numOrEmpty(r.current_a),
            numOrEmpty(r.max_drop_mv),
            numOrEmpty(r.voltage_drop_pct),
            numOrEmpty(r.max_drop_limit_mv),
            numOrEmpty(r.loop_drop_mv),
            evRes.peakJ != null && Number.isFinite(Number(evRes.peakJ)) ? Number(evRes.peakJ) : '',
            numOrEmpty(r.peak_temp_c),
            numOrEmpty(r.peak_temp_rise_c),
            viaUtilPct,
            numOrEmpty(r.overloaded_vias_count),
          ];
        });
        const filterNote = filteredRows.length < rawRows.length
          ? ('已按当前筛选导出 ' + filteredRows.length + ' / ' + rawRows.length + ' 路电源')
          : '';
        PhysicsExport.exportCsv({
          headers: [
            'rank', 'status', 'net', 'nominal_voltage_v', 'current_a',
            'max_drop_mv', 'voltage_drop_pct', 'max_drop_limit_mv', 'loop_drop_mv',
            'peak_j_a_per_mm2', 'peak_temp_c', 'peak_temp_rise_c',
            'via_max_utilization_pct', 'overloaded_vias_count',
          ],
          rows: csvRows,
          filename: 'eprjphys_' + boardSlug + '_all_rails.csv',
          statusNote: filterNote,
        });
      });
    }

    const btnRescan = $('btnRescanRails');
    if (btnRescan) btnRescan.addEventListener('click', handleScanAllRails);

    if (tblCtrl) {
      tblCtrl.bindToolbar(body, 'rails', tabState, () => renderRightPane(), { debounceMs: 120 });
      tblCtrl.bindSortHeaders(body, tabState, (nextSort) => {
        AppStore.patchAnalysis({ railScanSort: { key: nextSort.key, dir: nextSort.dir } }, { silent: true });
        renderRightPane();
      });
    }

    body.querySelectorAll('[data-rail-waive]').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        if (typeof WaiverPopover !== 'undefined' && WaiverPopover) {
          WaiverPopover.openPopover(btn, {
            rule_id: btn.getAttribute('data-waive-rule') || 'POWER_PATH',
            scope: btn.getAttribute('data-waive-scope') || btn.getAttribute('data-rail-waive') || '*',
          }, {
            source: 'physics_table_waiver',
            onSaved: () => renderRightPane(),
          });
        }
      });
    });

    body.querySelectorAll('tr[data-rail-net]').forEach((tr) => {
      tr.addEventListener('click', async (ev) => {
        if (ev.target && ev.target.closest && ev.target.closest('button')) return;
        const targetNet = tr.getAttribute('data-rail-net');
        if (!targetNet || state.txRunning) return;
        const board = state.boardToken;
        switchRightTab('overview');
        if (typeof selectPhysicsRail === 'function') {
          const edits = state.railScanEdits;
          const scanInputs = edits && edits.intent === state.intentData && edits.board === board
            ? edits.byNet.get(targetNet) : null;
          return selectPhysicsRail(targetNet, { scanInputs });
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
        AppStore.patchAnalysis({ userPickedLayerNet: null }, { silent: true });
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

