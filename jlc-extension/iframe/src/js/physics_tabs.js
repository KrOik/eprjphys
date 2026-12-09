  function renderRightPane() {
    const body = $('rightBody');
    if (!body) return;
    updateOverviewTabBadge();
    updateRailsTabBadge();
    updateImpedanceTabBadge();

    if (state.activeRightTab === 'rails') {
      renderRailsScanTab(body);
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

    const tab = state.activeRightTab;
    const summary = state.analysis.summary || {};
    const counts = summary.counts || {};
    const netName = summary.net || $('railSelect').value;

    // ===== Tab 1: EasyEDA Pro DRC-Style Overview =====
    if (tab === 'overview') {
      const findings = Array.isArray(state.analysis.findings)
        ? state.analysis.findings
        : buildFallbackFindings(state.analysis, netName);

      const health = summary.health_level || (
        findings.some((f) => normalizeSeverity(f.severity_level) === 'error') ? 'error'
        : findings.some((f) => normalizeSeverity(f.severity_level) === 'warn') ? 'warn' : 'ok'
      );
      const healthLabel = health === 'error' ? '发现高风险项' : health === 'warn' ? '存在待优化项' : '检查通过';
      const overallText = summary.overall_summary || (
        findings.length === 0
          ? '当前电源网络与高速回流未发现明显风险，可直接继续布局或打样。'
          : '共汇总 ' + findings.length + ' 项建议关注的问题，点击任意一行可直接定位并高亮画布。'
      );
      const topActions = Array.isArray(summary.top_actions) ? summary.top_actions : [];
      const actionsHtml = topActions.length > 0
        ? '<ul class="overview-actions">' + topActions.map((a) => '<li>' + escapeHtml(a) + '</li>').join('') + '</ul>'
        : '';

      const compOverviewHtml = state.comparisonResult
        ? renderComparisonCardHtml(state.comparisonResult, 'post_patch')
        : '';

      const p3Parts = [];
      if (state.analysis.loop_ir && typeof state.analysis.loop_ir === 'object') {
        const li = state.analysis.loop_ir;
        const worstRef = li.worst_component_refdes ? ' · 最差器件 ' + li.worst_component_refdes : '';
        p3Parts.push(
          '<span class="badge info">Power+GND 回路</span> ' +
          '电源 ' + fmtNum(li.power_drop_mv != null ? li.power_drop_mv : summary.power_drop_mv, 1) + ' mV + 地弹 ' +
          fmtNum(li.gnd_bounce_mv != null ? li.gnd_bounce_mv : summary.gnd_bounce_mv, 1) + ' mV = 回路总压降 <strong>' +
          fmtNum(li.loop_drop_mv != null ? li.loop_drop_mv : summary.loop_drop_mv, 1) + ' mV</strong>' + escapeHtml(worstRef)
        );
      } else if (summary.loop_drop_mv != null && Number.isFinite(Number(summary.loop_drop_mv))) {
        p3Parts.push(
          '<span class="badge info">Power+GND 回路</span> 回路总压降 <strong>' +
          fmtNum(summary.loop_drop_mv, 1) + ' mV</strong>' +
          (summary.gnd_bounce_mv != null ? '（地弹 ' + fmtNum(summary.gnd_bounce_mv, 1) + ' mV）' : '')
        );
      }
      if (state.analysis.roi_refinement && typeof state.analysis.roi_refinement === 'object') {
        const rr = state.analysis.roi_refinement;
        p3Parts.push(
          '<span class="badge info">热点 ROI 加密</span> ' +
          '粗网格 ' + fmtNum(rr.coarse_max_ir_drop_mv, 1) + ' mV → 局部细网格 <strong>' +
          fmtNum(rr.refined_max_ir_drop_mv, 1) + ' mV</strong>' +
          (rr.dx_fine_mm ? ' (dx=' + fmtNum(rr.dx_fine_mm, 2) + ' mm)' : '')
        );
      }
      const phase3Html = p3Parts.length > 0
        ? '<div class="list-meta-bar" style="flex-wrap:wrap;gap:6px 12px;">' +
          p3Parts.map((seg) => '<span>' + seg + '</span>').join('') + '</div>'
        : '';

      const headHtml =
        '<div class="overview-head">' +
        '<div class="overview-head-row">' +
        severityBadgeHtml(health, healthLabel) +
        '<span>' + escapeHtml(overallText) + '</span>' +
        '</div>' +
        actionsHtml +
        '</div>' +
        phase3Html +
        compOverviewHtml;

      if (findings.length === 0) {
        body.innerHTML = headHtml + '<div class="empty">当前未发现需要整改的压降、过孔过载或跨分割问题。</div>';
        const btnExpOv0 = body.querySelector('.btn-export-html');
        if (btnExpOv0) btnExpOv0.addEventListener('click', handleExportComparisonHtml);
        return;
      }

      const ruleNameMap = {
        ir_drop: '压降与载流',
        via: '过孔载流',
        thermal: '温升风险',
        return_path: '地平面跨分割',
      };

      body.innerHTML =
        headHtml +
        '<table><thead><tr><th>严重度</th><th>检查项</th><th>对象 (网络 · 层)</th><th>说明与改板建议</th><th>位置 (mm)</th></tr></thead><tbody>' +
        findings.map((f, i) => {
          const targetId = String(f.id || ('f_' + i));
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const ruleLabel = f.rule || ruleNameMap[f.category] || '物理预检';
          const layerLabel = f.layer ? formatLayerDisplay(f.layer, f.layer_display) : '跨层/通孔';
          const coordText = (f.x_mm != null && Number.isFinite(Number(f.x_mm)))
            ? '(' + fmtNum(f.x_mm, 1) + ', ' + fmtNum(f.y_mm, 1) + ')'
            : '-';
          return '<tr class="row-clickable' + activeCls + '" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td>' + severityBadgeHtml(f.severity_level) + '</td>' +
            '<td>' + escapeHtml(ruleLabel) + '</td>' +
            '<td class="mono"><div class="cell-main">' + escapeHtml(f.net || netName) + '</div><div class="cell-sub">' + escapeHtml(layerLabel) + '</div></td>' +
            '<td><div class="cell-main">' + escapeHtml(f.title || '') + '</div>' +
            (f.explanation ? '<div class="cell-sub">' + escapeHtml(f.explanation) + '</div>' : '') +
            (f.fix_suggestion ? '<div class="cell-fix">建议：' + escapeHtml(f.fix_suggestion) + '</div>' : '') +
            '</td>' +
            '<td class="mono">' + escapeHtml(coordText) + '</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

      const btnExpOv = body.querySelector('.btn-export-html');
      if (btnExpOv) btnExpOv.addEventListener('click', handleExportComparisonHtml);

      body.querySelectorAll('tr.row-clickable').forEach((tr) => {
        tr.addEventListener('click', () => {
          const idx = Number(tr.getAttribute('data-idx'));
          const f = findings[idx];
          if (!f) return;
          locateInEda(f.net || netName, f.zoom_box_mil, f.x_mil, f.y_mil, {
            targetId: String(f.id || ('f_' + idx)),
            layer: f.layer,
            xMm: f.x_mm,
            yMm: f.y_mm,
            label: f.title || f.rule,
          });
          AppStore.select({ ws: 'physics', kind: 'finding', id: String(f.id || ('f_' + idx)), item: f, label: f.title || f.rule || '物理发现' });
        });
      });
      return;
    }

    // ===== Tab 2: Hotspots (压降与载流) =====
    if (tab === 'hotspots') {
      const rows = state.analysis.hotspots || [];
      if (rows.length === 0) {
        body.innerHTML = '<div class="empty">当前网络未检测到明显压降或电流密度集中热点。</div>';
        return;
      }
      const totalHs = counts.hotspots && counts.hotspots.total != null ? counts.hotspots.total : rows.length;
      const metaBar = '<div class="list-meta-bar"><span>显示前 ' + rows.length + ' / 共 ' + totalHs + ' 处热点（点击整行可定位画布）</span></div>';

      body.innerHTML =
        metaBar +
        '<table><thead><tr><th>#</th><th>严重度</th><th>铜层</th><th>压降 / |J|</th><th>说明与改板建议</th><th>坐标 (mm)</th></tr></thead><tbody>' +
        rows.map((h, i) => {
          const targetId = 'hs_' + (h.rank || (i + 1)) + '_' + (h.layer || '');
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const sev = h.severity_level || (Number(h.current_density_a_mm2 || 0) >= 60 ? 'error' : Number(h.current_density_a_mm2 || 0) >= 30 ? 'warn' : 'ok');
          const hsTitle = h.title || h.explanation || '电流局部集中';
          const hsSub = (h.explanation && h.explanation !== hsTitle)
            ? '<div class="cell-sub">' + escapeHtml(h.explanation) + '</div>'
            : '';
          return '<tr class="row-clickable' + activeCls + '" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td class="mono">' + escapeHtml(h.rank || (i + 1)) + '</td>' +
            '<td>' + severityBadgeHtml(sev) + '</td>' +
            '<td>' + escapeHtml(formatLayerDisplay(h.layer, h.layer_display)) + '</td>' +
            '<td class="mono"><div class="cell-main">' + fmtNum(h.drop_mv, 1) + ' mV</div><div class="cell-sub">' + fmtNum(h.current_density_a_mm2, 1) + ' A/mm²</div></td>' +
            '<td><div class="cell-main">' + escapeHtml(hsTitle) + '</div>' +
            hsSub +
            (h.fix_suggestion ? '<div class="cell-fix">建议：' + escapeHtml(h.fix_suggestion) + '</div>' : '') +
            '</td>' +
            '<td class="mono">(' + fmtNum(h.x_mm, 1) + ', ' + fmtNum(h.y_mm, 1) + ')</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

      const btnExpOv = body.querySelector('.btn-export-html');
      if (btnExpOv) btnExpOv.addEventListener('click', handleExportComparisonHtml);

      body.querySelectorAll('tr.row-clickable').forEach((tr) => {
        tr.addEventListener('click', () => {
          const idx = Number(tr.getAttribute('data-idx'));
          const h = rows[idx];
          if (!h) return;
          locateInEda(netName, h.zoom_box_mil, h.x_mil, h.y_mil, {
            targetId: 'hs_' + (h.rank || (idx + 1)) + '_' + (h.layer || ''),
            layer: h.layer,
            xMm: h.x_mm,
            yMm: h.y_mm,
            label: '热点 #' + (h.rank || (idx + 1)),
          });
          AppStore.select({ ws: 'physics', kind: 'hotspot', id: 'hs_' + (h.rank || (idx + 1)), item: h, label: '热点 #' + (h.rank || (idx + 1)) });
        });
      });
      return;
    }

    // ===== Tab 3: Vias (过孔载流) =====
    if (tab === 'vias') {
      const rows = state.analysis.overloaded_vias || [];
      if (rows.length === 0) {
        body.innerHTML = '<div class="empty">当前网络未检测到过孔或所有过孔载流安全。</div>';
        return;
      }
      const totalVias = counts.vias && counts.vias.total != null ? counts.vias.total : rows.length;
      const overloadCnt = summary.overloaded_vias_count != null ? summary.overloaded_vias_count : 0;
      const metaBar = '<div class="list-meta-bar"><span>过载 ' + overloadCnt + ' 个 · 当前显示 ' + rows.length + ' / 共 ' + totalVias + ' 个过孔（点击整行可定位画布）</span></div>';

      body.innerHTML =
        metaBar +
        '<table><thead><tr><th>状态</th><th>过孔</th><th>电流 / 额定</th><th>负载率</th><th>孔径与改板建议</th><th>坐标 (mm)</th></tr></thead><tbody>' +
        rows.map((v, i) => {
          const targetId = 'via_' + (v.via_id || (i + 1));
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const u = Number(v.utilization || 0);
          const sev = v.severity_level || (v.status === 'OVERLOAD' || u >= 1.0 ? 'error' : (v.status === 'WARNING' || u >= 0.8 ? 'warn' : 'ok'));
          const statusLabel = sev === 'error' ? '过载' : sev === 'warn' ? '偏高' : '正常';
          const tempNote = v.estimated_temp_rise_c != null && Number.isFinite(Number(v.estimated_temp_rise_c))
            ? ' · 估算温升 +' + Number(v.estimated_temp_rise_c).toFixed(1) + '°C'
            : '';
          const addNote = v.recommended_additional_vias > 0
            ? '建议并联 +' + v.recommended_additional_vias + ' 个同规格过孔'
            : '';
          const fixText = v.fix_suggestion || addNote;
          return '<tr class="row-clickable' + activeCls + '" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td>' + severityBadgeHtml(sev, statusLabel) + '</td>' +
            '<td class="mono">' + escapeHtml(v.via_id || ('V' + (i + 1))) + '</td>' +
            '<td class="mono">' + fmtNum(v.current_a, 2) + ' / ' + fmtNum(v.max_current_a, 2) + ' A</td>' +
            '<td class="mono">' + (u * 100).toFixed(0) + '%</td>' +
            '<td><div class="cell-main">孔 ' + fmtNum(v.drill_mm, 2) + ' / 盘 ' + fmtNum(v.pad_mm, 2) + ' mm' + escapeHtml(tempNote) + '</div>' +
            (v.explanation ? '<div class="cell-sub">' + escapeHtml(v.explanation) + '</div>' : '') +
            (fixText ? '<div class="cell-fix">建议：' + escapeHtml(fixText) + '</div>' : '') +
            '</td>' +
            '<td class="mono">(' + fmtNum(v.x_mm, 1) + ', ' + fmtNum(v.y_mm, 1) + ')</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

      const btnExpOv = body.querySelector('.btn-export-html');
      if (btnExpOv) btnExpOv.addEventListener('click', handleExportComparisonHtml);

      body.querySelectorAll('tr.row-clickable').forEach((tr) => {
        tr.addEventListener('click', () => {
          const idx = Number(tr.getAttribute('data-idx'));
          const v = rows[idx];
          if (!v) return;
          locateInEda(v.net || netName, v.zoom_box_mil, v.x_mil, v.y_mil, {
            targetId: 'via_' + (v.via_id || (idx + 1)),
            xMm: v.x_mm,
            yMm: v.y_mm,
            label: '过孔 ' + (v.via_id || ('V' + (idx + 1))),
          });
          AppStore.select({ ws: 'physics', kind: 'via', id: 'via_' + (v.via_id || (idx + 1)), item: v, label: '过孔 ' + (v.via_id || ('V' + (idx + 1))) });
        });
      });
      return;
    }

    // ===== Tab 4: Return-Path Splits (地平面跨分割) =====
    if (tab === 'splits') {
      const rows = state.analysis.return_path_violations || [];
      if (rows.length === 0) {
        body.innerHTML = '<div class="empty">未检测到高速信号跨地平面缝隙或过孔挖空区问题。</div>';
        return;
      }
      const totalSplits = counts.splits && counts.splits.total != null
        ? counts.splits.total
        : (summary.split_crossings_count != null ? summary.split_crossings_count : rows.length);
      const metaBar = '<div class="list-meta-bar"><span>显示前 ' + rows.length + ' / 共 ' + totalSplits + ' 处跨分割（点击整行可定位画布）</span></div>';

      body.innerHTML =
        metaBar +
        '<table><thead><tr><th>严重度</th><th>信号网络</th><th>走线层 / 参考层</th><th>问题类型与改板建议</th><th>坐标 (mm)</th></tr></thead><tbody>' +
        rows.map((s, i) => {
          const targetId = 'sp_' + i + '_' + (s.net || '');
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const sev = normalizeSeverity(s.severity_level, s.severity);
          const kindLabel = s.kind_label || translateSplitKind(s.kind);
          const lenNote = s.length_mm != null && Number.isFinite(Number(s.length_mm))
            ? '（跨距 ' + Number(s.length_mm).toFixed(2) + ' mm）'
            : '';
          const desc = s.explanation || s.message || '高速信号下方参考铜皮不连续，回流路径变长易引发干扰。';
          const fix = s.fix_suggestion || '调整信号走线避开缝隙，或在附近增加参考地缝合过孔。';
          return '<tr class="row-clickable' + activeCls + '" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td>' + severityBadgeHtml(sev) + '</td>' +
            '<td class="mono">' + escapeHtml(s.net) + '</td>' +
            '<td><div class="cell-main">' + escapeHtml(formatLayerDisplay(s.layer, s.layer_display)) + '</div>' +
            '<div class="cell-sub">参考: ' + escapeHtml(formatLayerDisplay(s.ref_layer, s.ref_layer_display)) + '</div></td>' +
            '<td><div class="cell-main">' + escapeHtml(kindLabel + lenNote) + '</div>' +
            '<div class="cell-sub">' + escapeHtml(desc) + '</div>' +
            '<div class="cell-fix">建议：' + escapeHtml(fix) + '</div></td>' +
            '<td class="mono">(' + fmtNum(s.x_mm, 1) + ', ' + fmtNum(s.y_mm, 1) + ')</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

      const btnExpOv = body.querySelector('.btn-export-html');
      if (btnExpOv) btnExpOv.addEventListener('click', handleExportComparisonHtml);

      body.querySelectorAll('tr.row-clickable').forEach((tr) => {
        tr.addEventListener('click', () => {
          const idx = Number(tr.getAttribute('data-idx'));
          const s = rows[idx];
          if (!s) return;
          locateInEda(s.net, s.zoom_box_mil, s.x_mil, s.y_mil, {
            targetId: 'sp_' + idx + '_' + (s.net || ''),
            layer: s.layer,
            xMm: s.x_mm,
            yMm: s.y_mm,
            label: s.kind_label || translateSplitKind(s.kind),
          });
          AppStore.select({ ws: 'physics', kind: 'split', id: 'sp_' + idx, item: s, label: (s.net || '') + ' 跨分割' });
        });
      });
      return;
    }

    // ===== Tab 5: One-Click Via Patching & DRC Check (一键补过孔) =====
    const patches = state.analysis.patches || [];
    const downgraded = state.analysis.downgraded || [];
    const nativeCount = patches.filter(
      (p) => isPatchSelectable(p) && state.selectedPatchIds.has(p.patch_id) && !state.appliedPatchIds.has(p.patch_id)
    ).length;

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

    const patchesTable = patches.length === 0
      ? '<div class="empty">当前网络暂无可自动添加的补孔建议。</div>'
      : '<table><thead><tr><th>选</th><th>编号 / 类型</th><th>网络</th><th>规格与说明</th><th>操作</th></tr></thead><tbody>' +
        patches.map((p, i) => {
          const applied = state.appliedPatchIds.has(p.patch_id);
          const canApply = isPatchSelectable(p) && !applied && !state.txRunning;
          const checked = canApply && state.selectedPatchIds.has(p.patch_id) ? ' checked' : '';
          const targetId = 'patch_' + (p.patch_id || i);
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const kindLabel = p.kind_label || translatePatchKind(p.kind);
          let specLine;
          if (isWidenPatch(p)) {
            const wg = resolveWidenGeometry(p);
            const wStr = Number.isFinite(wg.targetW) ? '目标线宽 ' + fmtNum(wg.targetW, 1) + ' mil' : '目标线宽未提供';
            specLine = hasTraceApi()
              ? '加宽走线 · ' + wStr + '（同一 DRC 门控事务）'
              : '加宽走线 · ' + wStr + '（当前宿主无 pcb_PrimitiveLine，需手动修改）';
          } else {
            specLine = p.native_supported
              ? '位置 (' + fmtNum(p.x_mm != null ? p.x_mm : (p.x_mil / MIL_PER_MM), 2) + ', ' +
                fmtNum(p.y_mm != null ? p.y_mm : (p.y_mil / MIL_PER_MM), 2) + ' mm) · 孔径 ' +
                fmtNum(p.hole_mil, 1) + ' / 焊盘 ' + fmtNum(p.diameter_mil, 1) + ' mil'
              : '仅手动参考（需自行微调位置）';
          }
          const desc = p.explanation || p.description || '';
          const appliedTag = applied ? ' <span class="badge ok">已应用</span>' : '';
          const hasCoords = Number.isFinite(Number(p.x_mil)) && Number.isFinite(Number(p.y_mil));
          return '<tr class="row-clickable' + activeCls + '" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td><input type="checkbox" class="chk-patch" data-pid="' + escapeHtml(p.patch_id) + '"' +
            checked + (canApply ? '' : ' disabled') + ' /></td>' +
            '<td><span class="badge ' + (isPatchSelectable(p) ? 'info' : 'warn') + '">P' + (i + 1) + ' ' + escapeHtml(kindLabel) + '</span>' + appliedTag + '</td>' +
            '<td class="mono">' + escapeHtml(p.net) + '</td>' +
            '<td><div class="cell-main mono">' + escapeHtml(specLine) + '</div>' +
            (desc ? '<div class="cell-sub">' + escapeHtml(desc) + '</div>' : '') +
            '</td>' +
            '<td><button class="btn btn-xs loc-patch" data-idx="' + i + '" type="button"' + (hasCoords ? '' : ' disabled') + '>定位</button></td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

    const downgradedHtml = downgraded.length > 0
      ? '<div class="section-box"><div class="section-title">需手动调整位置（周围空间不足，未自动放置过孔）</div>' +
        downgraded.map((d) => {
          if (typeof d === 'string') {
            return '<div class="advice-item">• ' + escapeHtml(d) + '</div>';
          }
          const netTag = d.net ? '[' + d.net + '] ' : '';
          const title = d.title || (d.kind_label || translatePatchKind(d.kind));
          const reason = d.blocking_reason_label || (d.blocking_reason ? translateBlockingReason(d.blocking_reason) : '');
          const fix = d.fix_suggestion || d.advice || d.explanation || d.message || '请在附近腾出空间后手动补充过孔或加宽铜皮。';
          return '<div class="advice-item">• <strong>' + escapeHtml(netTag + title) + '</strong>' +
            (reason ? '（' + escapeHtml(reason) + '）' : '') +
            '：' + escapeHtml(fix) + '</div>';
        }).join('') +
        '</div>'
      : '';

    body.innerHTML =
      '<div class="patch-toolbar">' +
      '<span class="field-label">已选过孔: <strong id="patchSelCount" class="patch-count">' + nativeCount + '</strong> 个</span>' +
      '<span class="pane-head-actions">' +
      '<button id="btnWhatIf" class="btn" type="button"' + (state.txRunning || state.whatIfRunning || nativeCount === 0 ? ' disabled' : '') +
      ' title="不修改真实 PCB，在内存中虚拟注入勾选过孔并预测压降、温升与过载过孔变化">虚拟试算 (What-If)</button>' +
      '<button id="btnApplyTransaction" class="btn btn-amber" type="button"' + (state.txRunning || nativeCount === 0 ? ' disabled' : '') +
      '>一键补过孔 + DRC + 自动复检</button>' +
      '<button id="btnExportComparisonHtmlTop" class="btn btn-xs" type="button"' + (!state.boardToken || state.exportingReport ? ' disabled' : '') +
      ' title="导出零外链单文件交互式 HTML 对比报告">导出对比报告</button>' +
      '</span>' +
      '</div>' +
      compareHtml +
      whatIfHtml +
      drcHtml +
      patchesTable +
      downgradedHtml +
      '<div class="disclaimer">' +
      '<strong>使用说明：</strong>本插件为本地快速预检工具，支持「虚拟试算 (What-If) → 原生 DRC 门控补孔 → 自动重读复检 → 导出离线 HTML 对比报告」闭环；' +
      '所有补孔修改均先运行嘉立创 EDA 原生 DRC 校验，若有新增错误会自动撤销；不支持高频趋肤效应、3D 全波辐射或风扇强迫风冷仿真。' +
      '</div>';

    const btnWi = $('btnWhatIf');
    if (btnWi) {
      btnWi.addEventListener('click', handleWhatIfPrecheck);
    }
    const btnTx = $('btnApplyTransaction');
    if (btnTx) {
      btnTx.addEventListener('click', handleApplySelectedPatches);
    }
    const btnExpTop = $('btnExportComparisonHtmlTop');
    if (btnExpTop) {
      btnExpTop.addEventListener('click', handleExportComparisonHtml);
    }
    body.querySelectorAll('.btn-export-html').forEach((b) => {
      b.addEventListener('click', handleExportComparisonHtml);
    });
    body.querySelectorAll('.btn-clear-whatif').forEach((b) => {
      b.addEventListener('click', () => {
        state.whatIfResult = null;
        state.whatIfStale = false;
        renderRightPane();
      });
    });
    body.querySelectorAll('.chk-patch').forEach((chk) => {
      chk.addEventListener('click', (ev) => ev.stopPropagation());
      chk.addEventListener('change', () => {
        const pid = chk.getAttribute('data-pid');
        if (chk.checked) state.selectedPatchIds.add(pid);
        else state.selectedPatchIds.delete(pid);
        if (state.whatIfResult) state.whatIfStale = true;
        // Update count, buttons & canvas overlay in-place without rebuilding DOM (preserves scroll position)
        updatePatchSelectionToolbarInPlace();
        scheduleHeatmapRender();
      });
    });
    const locatePatchAt = (idx) => {
      const p = patches[idx];
      if (!p) return;
      locateInEda(p.net, p.zoom_box_mil, p.x_mil, p.y_mil, {
        targetId: 'patch_' + (p.patch_id || idx),
        xMm: p.x_mm,
        yMm: p.y_mm,
        label: p.kind_label || translatePatchKind(p.kind),
      });
      AppStore.select({ ws: 'physics', kind: 'patch', id: 'patch_' + (p.patch_id || idx), item: p, label: 'P' + (idx + 1) + ' ' + (p.kind_label || translatePatchKind(p.kind)) });
    };
    body.querySelectorAll('.loc-patch').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        locatePatchAt(Number(btn.getAttribute('data-idx')));
      });
    });
    body.querySelectorAll('tr.row-clickable').forEach((tr) => {
      tr.addEventListener('click', () => {
        locatePatchAt(Number(tr.getAttribute('data-idx')));
      });
    });
  }

