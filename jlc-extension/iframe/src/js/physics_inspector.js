  // ===== Right Inspector Pane (EasyEDA Pro DRC-Style Overview + Detail Tabs) =====
  function buildFallbackFindings(analysis, netName) {
    const out = [];
    const hs = (analysis && analysis.hotspots) || [];
    for (let i = 0; i < hs.length; i++) {
      const h = hs[i];
      const sev = normalizeSeverity(h.severity_level, Number(h.current_density_a_mm2 || 0) > 60 ? 4 : 2);
      if (sev === 'ok') continue;
      out.push({
        id: 'hs_' + (h.rank || i + 1) + '_' + (h.layer || ''),
        category: 'ir_drop',
        rule: '压降与载流',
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
      const sev = v.severity_level ? normalizeSeverity(v.severity_level) : (u >= 1.0 ? 'error' : u >= 0.8 ? 'warn' : 'ok');
      if (sev === 'ok') continue;
      out.push({
        id: 'via_' + (v.via_id || i + 1),
        category: 'via',
        rule: '过孔载流',
        severity_level: sev,
        title: v.title || ('过孔 ' + (v.via_id || ('V' + (i + 1))) + ' 负载率 ' + (u * 100).toFixed(0) + '%'),
        net: v.net || netName,
        layer: '',
        explanation: v.explanation || ('实测电流 ' + fmtNum(v.current_a, 2) + ' A / 安全额定 ' + fmtNum(v.max_current_a, 2) + ' A。'),
        fix_suggestion: v.fix_suggestion || '在附近并联 1~2 个相同网络过孔分担电流，或切到「一键补过孔」自动放置。',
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
        id: 'sp_' + i + '_' + (sp.net || ''),
        category: 'return_path',
        rule: '地平面跨分割',
        severity_level: sev,
        title: sp.title || (sp.net + ' ' + (sp.kind_label || translateSplitKind(sp.kind))),
        net: sp.net,
        layer: sp.layer,
        layer_display: sp.layer_display,
        explanation: sp.explanation || sp.message || '高速信号下方参考铜皮存在缝隙，回流路径被迫绕行。',
        fix_suggestion: sp.fix_suggestion || '调整走线避开缝隙，或在跨分割处就近增加地回流缝合过孔。',
        x_mm: sp.x_mm,
        y_mm: sp.y_mm,
        x_mil: sp.x_mil,
        y_mil: sp.y_mil,
        zoom_box_mil: sp.zoom_box_mil,
      });
    }
    const order = { error: 0, warn: 1, ok: 2 };
    out.sort((a, b) => (order[a.severity_level] || 2) - (order[b.severity_level] || 2));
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
    badge.style.display = 'inline-flex';
    badge.textContent = String(total);
    badge.className = 'tab-count ' + (errCnt > 0 ? 'err' : warnCnt > 0 ? 'warn' : 'ok');
  }

  function renderEmptyOnboarding(body) {
    const step1Status = state.connected
      ? '<span class="badge ok">已连接</span> 本地求解引擎就绪'
      : '<span class="badge err">未连接</span> 启动本地求解引擎（首次使用请在本机终端运行下方命令）';
    const cmdHtml = state.connected
      ? ''
      : '<div class="cmd-copy-box"><span>' + escapeHtml(SERVE_START_CMD) + '</span>' +
        '<button id="btnEmptyCopyCmd" class="btn btn-xs" type="button">复制命令</button></div>';
    const step2Status = state.boardToken
      ? '<span class="badge ok">已加载</span> ' + escapeHtml(state.filename)
      : '点击左上角「读取当前 PCB」（或「打开本地文件...」）导入设计';
    body.innerHTML =
      '<div class="empty">' +
      '<div style="color:var(--text-primary);font-weight:600;margin-bottom:4px;">3 步完成 PCB 电源压降、过孔载流与地平面跨分割检查</div>' +
      '<div class="empty-steps">' +
      '<div><span class="step-num">1.</span>' + step1Status + cmdHtml + '</div>' +
      '<div><span class="step-num">2.</span>' + step2Status + '</div>' +
      '<div><span class="step-num">3.</span>核对目标电源网络的电压与负载电流，点击「开始检查」</div>' +
      '</div></div>';
    const copyBtn = $('btnEmptyCopyCmd');
    if (copyBtn) {
      copyBtn.addEventListener('click', async () => {
        const ok = await copyTextToClipboard(SERVE_START_CMD);
        copyBtn.textContent = ok ? '已复制' : '请手动复制';
        setTimeout(() => { copyBtn.textContent = '复制命令'; }, 1800);
      });
    }
  }

  function updatePatchSelectionToolbarInPlace() {
    const patches = (state.analysis && state.analysis.patches) || [];
    const nativeCount = patches.filter(
      (p) => isPatchSelectable(p) && state.selectedPatchIds.has(p.patch_id) && !state.appliedPatchIds.has(p.patch_id)
    ).length;
    const countEl = $('patchSelCount');
    if (countEl) countEl.textContent = String(nativeCount);
    const btnTx = $('btnApplyTransaction');
    if (btnTx) btnTx.disabled = state.txRunning || nativeCount === 0;
    const btnWi = $('btnWhatIf');
    if (btnWi) btnWi.disabled = state.txRunning || state.whatIfRunning || nativeCount === 0;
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
    if (rawRows.length === 0) {
      body.innerHTML = '<div class="empty">当前工程未检测到可分析的电源轨。</div>';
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
      metaBar +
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
          ? ' / 限 ' + Number(r.max_drop_limit_mv).toFixed(0) + 'mV'
          : '';
        const loopSub = r.loop_drop_mv != null && Number.isFinite(Number(r.loop_drop_mv))
          ? ' · 回路 ' + Number(r.loop_drop_mv).toFixed(1) + 'mV'
          : '';
        const tempTxt = r.peak_temp_c != null && Number.isFinite(Number(r.peak_temp_c))
          ? Number(r.peak_temp_c).toFixed(1) + '°C' +
            (r.peak_temp_rise_c != null ? ' (+' + Number(r.peak_temp_rise_c).toFixed(1) + '°C)' : '')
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
            '<div class="cell-sub">' + fmtNum(r.nominal_voltage_v, 2) + 'V · ' + fmtNum(r.current_a, 2) + 'A</div></td>' +
          '<td class="mono"><div class="cell-main">' + fmtNum(r.max_drop_mv, 1) + ' mV (' + dropPct + ')</div>' +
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
      tr.addEventListener('click', () => {
        const targetNet = tr.getAttribute('data-rail-net');
        if (!targetNet) return;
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
        switchRightTab('overview');
        handleAnalyze({ forceRefresh: false });
      });
    });
  }

