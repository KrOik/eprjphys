  function renderRightPane() {
    const body = $('rightBody');
    if (!body) return;
    const railsHdr = $('railsTabHeader');
    if (railsHdr) {
      railsHdr.style.display = state.activeRightTab === 'rails' ? 'flex' : 'none';
    }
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
      const allFindings = Array.isArray(state.analysis.findings)
        ? state.analysis.findings
        : buildFallbackFindings(state.analysis, netName);
      const findings = state.hidePassed
        ? allFindings.filter((f) => normalizeSeverity(f.severity_level) !== 'ok')
        : allFindings;
      const hiddenFindingsCount = allFindings.length - findings.length;

      const health = summary.health_level || (
        findings.some((f) => normalizeSeverity(f.severity_level) === 'error') ? 'error'
        : findings.some((f) => normalizeSeverity(f.severity_level) === 'warn') ? 'warn' : 'ok'
      );
      const healthLabel = health === 'error' ? '发现高风险项' : health === 'warn' ? '存在待优化项' : '检查通过';
      const overallText = summary.overall_summary || (
        findings.length === 0
          ? '当前电源网络与高速回流未发现明显风险，可直接继续布局或打样。'
          : '共汇总 ' + findings.length + ' 项建议关注的问题，单击查看改法，双击或点「定位」跳转到 PCB。'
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
          '<span class="badge info">含地回路压降</span> ' +
          '电源 ' + fmtNum(li.power_drop_mv != null ? li.power_drop_mv : summary.power_drop_mv, 1) + ' mV + 地弹 ' +
          fmtNum(li.gnd_bounce_mv != null ? li.gnd_bounce_mv : summary.gnd_bounce_mv, 1) + ' mV = 回路总压降 <strong>' +
          fmtNum(li.loop_drop_mv != null ? li.loop_drop_mv : summary.loop_drop_mv, 1) + ' mV</strong>' + escapeHtml(worstRef)
        );
      } else if (summary.loop_drop_mv != null && Number.isFinite(Number(summary.loop_drop_mv))) {
        p3Parts.push(
          '<span class="badge info">含地回路压降</span> 回路总压降 <strong>' +
          fmtNum(summary.loop_drop_mv, 1) + ' mV</strong>' +
          (summary.gnd_bounce_mv != null ? '（地弹 ' + fmtNum(summary.gnd_bounce_mv, 1) + ' mV）' : '')
        );
      }
      if (state.analysis.roi_refinement && typeof state.analysis.roi_refinement === 'object') {
        const rr = state.analysis.roi_refinement;
        p3Parts.push(
          '<span class="badge info">热点区域精算</span> ' +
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
        compOverviewHtml + sampleImportHtml() +
        (state.sample && findings.length ? '<button type="button" class="btn btn-xs" data-preview-all>先试算全部建议</button>' : '');

      if (findings.length === 0) {
        const emptyDesc = hiddenFindingsCount > 0
          ? ('全部 ' + allFindings.length + ' 项检查均已通过（已隐藏 ' + hiddenFindingsCount + ' 项，取消勾选右上角「隐藏已通过」可查看明细）。')
          : '当前未发现需要整改的压降、过孔过载或跨分割问题。';
        body.innerHTML = headHtml + EDS.EmptyState({ description: emptyDesc });
        const btnExpOv0 = body.querySelector('.btn-export-html');
        if (btnExpOv0) btnExpOv0.addEventListener('click', handleExportComparisonHtml);
        bindSampleImport(body);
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
            '<td>' + findingGuidanceHtml(f) + findingActionsHtml(f) + '</td>' +
            '<td class="mono">' + escapeHtml(coordText) + '</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

      const btnExpOv = body.querySelector('.btn-export-html');
      if (btnExpOv) btnExpOv.addEventListener('click', handleExportComparisonHtml);

      bindSampleImport(body);
      const previewAll = body.querySelector('[data-preview-all]');
      if (previewAll) previewAll.addEventListener('click', () =>
        openSelectedRepairs((state.analysis.patches || []).filter(isPatchPreviewable), true));
      body.querySelectorAll('tr.row-clickable').forEach((tr) => {
        const idx = Number(tr.dataset.idx);
        const f = findings[idx];
        const id = String(f.id || ('f_' + idx));
        const locate = bindFindingActions(tr, f, id);
        tr.addEventListener('click', (event) => {
          if (!event.target.closest('details,button')) selectFinding(f, id, 'finding');
        });
        tr.addEventListener('dblclick', (event) => {
          if (canLocateBoardInEda() && !event.target.closest('details,button')) locate();
        });
      });
      return;
    }

    // ===== Tab 2: Hotspots (压降与载流) =====
    if (tab === 'hotspots') {
      const allRows = state.analysis.hotspots || [];
      if (allRows.length === 0) {
        body.innerHTML = EDS.EmptyState({ description: '当前网络未检测到明显压降或电流密度集中热点。' });
        return;
      }
      const rows = state.hidePassed
        ? allRows.filter((h) => {
            const s0 = h.severity_level || (Number(h.current_density_a_mm2 || 0) >= 120 ? 'error' : Number(h.current_density_a_mm2 || 0) >= 65 ? 'warn' : 'ok');
            return s0 !== 'ok';
          })
        : allRows;
      if (rows.length === 0) {
        body.innerHTML = EDS.EmptyState({
          description: '全部 ' + allRows.length + ' 处压降与载流采样点均已通过（已隐藏，取消勾选右上角「隐藏已通过」可查看明细）。',
        });
        return;
      }
      const totalHs = counts.hotspots && counts.hotspots.total != null ? counts.hotspots.total : allRows.length;
      const allHsOk = rows.every((h) => {
        const s0 = h.severity_level || (Number(h.current_density_a_mm2 || 0) >= 120 ? 'error' : Number(h.current_density_a_mm2 || 0) >= 65 ? 'warn' : 'ok');
        return s0 === 'ok';
      });
      const hiddenHs = allRows.length - rows.length;
      const hiddenHsNote = hiddenHs > 0 ? (' · 已隐藏 ' + hiddenHs + ' 处通过项') : '';
      const metaBar = allHsOk
        ? '<div class="list-meta-bar"><span>当前 ' + rows.length + ' 处采样点均在安全范围内，仅供参考（点击「定位」查看位置）</span></div>'
        : '<div class="list-meta-bar"><span>显示 ' + rows.length + ' / 共 ' + totalHs + ' 处热点' + hiddenHsNote + '（点击「定位」自动缩放聚焦）</span></div>';

      body.innerHTML =
        metaBar +
        '<table><thead><tr><th>#</th><th>严重度</th><th>铜层</th><th>压降 / 电流密度</th><th>说明与改板建议</th><th>操作</th></tr></thead><tbody>' +
        rows.map((h, i) => {
          const targetId = 'hs_' + (h.rank || (i + 1)) + '_' + (h.layer || '');
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const sev = h.severity_level || (Number(h.current_density_a_mm2 || 0) >= 120 ? 'error' : Number(h.current_density_a_mm2 || 0) >= 65 ? 'warn' : 'ok');
          const hsTitle = h.title || h.explanation || '电流局部集中';
          const hsSub = (h.explanation && h.explanation !== hsTitle)
            ? '<div class="cell-sub">' + escapeHtml(h.explanation) + '</div>'
            : '';
          const coordText = '(' + fmtNum(h.x_mm, 1) + ', ' + fmtNum(h.y_mm, 1) + ' mm)';
          return '<tr class="row-clickable' + activeCls + '" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td class="mono">' + escapeHtml(h.rank || (i + 1)) + '</td>' +
            '<td>' + severityBadgeHtml(sev) + '</td>' +
            '<td>' + escapeHtml(formatLayerDisplay(h.layer, h.layer_display)) + '</td>' +
            '<td class="mono"><div class="cell-main">' + fmtNum(h.drop_mv, 1) + ' mV</div><div class="cell-sub">' + fmtNum(h.current_density_a_mm2, 1) + ' A/mm²</div></td>' +
            '<td><div class="cell-main">' + escapeHtml(hsTitle) + '</div>' +
            hsSub +
            (h.fix_suggestion ? '<div class="cell-fix">建议：' + escapeHtml(h.fix_suggestion) + '</div>' : '') +
            '</td>' +
            '<td><button class="btn btn-xs loc-row" data-idx="' + i + '" type="button" title="' + escapeHtml(coordText) + '">定位</button></td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

      const btnExpOv = body.querySelector('.btn-export-html');
      if (btnExpOv) btnExpOv.addEventListener('click', handleExportComparisonHtml);

      const locateHotspotAt = (idx) => {
        const h = rows[idx];
        if (!h) return;
        locateTarget(h, {
          net: netName,
          targetId: 'hs_' + (h.rank || (idx + 1)) + '_' + (h.layer || ''),
          layer: h.layer,
          label: '热点 #' + (h.rank || (idx + 1)),
        });
      };
      body.querySelectorAll('.loc-row').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          locateHotspotAt(Number(btn.getAttribute('data-idx')));
        });
      });
      body.querySelectorAll('tr.row-clickable').forEach((tr) => {
        tr.addEventListener('click', (event) => {
          if (event.target.closest('button')) return;
          const idx = Number(tr.getAttribute('data-idx'));
          const h = rows[idx];
          if (!h) return;
          selectFinding(h, 'hs_' + (h.rank || (idx + 1)), 'hotspot');
        });
        tr.addEventListener('dblclick', (event) => {
          if (event.target.closest('button')) return;
          locateHotspotAt(Number(tr.dataset.idx));
        });
      });
      return;
    }

    // ===== Tab 3: Vias (过孔载流) =====
    if (tab === 'vias') {
      const allRows = state.analysis.overloaded_vias || [];
      if (allRows.length === 0) {
        body.innerHTML = EDS.EmptyState({ description: '当前网络未检测到过孔或所有过孔载流安全。' });
        return;
      }
      const rows = state.hidePassed
        ? allRows.filter((v) => {
            const u = Number(v.utilization || 0);
            const sev = v.severity_level || (v.status === 'OVERLOAD' || u >= 1.0 ? 'error' : (v.status === 'WARNING' || u >= 0.8 ? 'warn' : 'ok'));
            return sev !== 'ok';
          })
        : allRows;
      if (rows.length === 0) {
        body.innerHTML = EDS.EmptyState({
          description: '全部 ' + allRows.length + ' 个过孔载流均已通过（已隐藏，取消勾选右上角「隐藏已通过」可查看明细）。',
        });
        return;
      }
      const totalVias = counts.vias && counts.vias.total != null ? counts.vias.total : allRows.length;
      const overloadCnt = summary.overloaded_vias_count != null ? summary.overloaded_vias_count : 0;
      const hiddenVias = allRows.length - rows.length;
      const metaBar = '<div class="list-meta-bar"><span>过载 ' + overloadCnt + ' 个 · 当前显示 ' + rows.length + ' / 共 ' + totalVias + ' 个过孔' + (hiddenVias > 0 ? ' · 已隐藏 ' + hiddenVias + ' 个正常项' : '') + '（点击「定位」自动缩放聚焦）</span></div>';

      body.innerHTML =
        metaBar +
        '<table><thead><tr><th>状态</th><th>过孔</th><th>电流 / 额定</th><th>负载率</th><th>孔径与改板建议</th><th>操作</th></tr></thead><tbody>' +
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
          const coordText = '(' + fmtNum(v.x_mm, 1) + ', ' + fmtNum(v.y_mm, 1) + ' mm)';
          return '<tr class="row-clickable' + activeCls + '" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td>' + severityBadgeHtml(sev, statusLabel) + '</td>' +
            '<td class="mono">' + escapeHtml(v.via_id || ('V' + (i + 1))) + '</td>' +
            '<td class="mono">' + fmtNum(v.current_a, 2) + ' / ' + fmtNum(v.max_current_a, 2) + ' A</td>' +
            '<td class="mono">' + (u * 100).toFixed(0) + '%</td>' +
            '<td><div class="cell-main">孔 ' + fmtNum(v.drill_mm, 2) + ' / 盘 ' + fmtNum(v.pad_mm, 2) + ' mm' + escapeHtml(tempNote) + '</div>' +
            (v.explanation ? '<div class="cell-sub">' + escapeHtml(v.explanation) + '</div>' : '') +
            (fixText ? '<div class="cell-fix">建议：' + escapeHtml(fixText) + '</div>' : '') +
            '</td>' +
            '<td><button class="btn btn-xs loc-row" data-idx="' + i + '" type="button" title="' + escapeHtml(coordText) + '">定位</button></td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

      const btnExpOv = body.querySelector('.btn-export-html');
      if (btnExpOv) btnExpOv.addEventListener('click', handleExportComparisonHtml);

      const locateViaAt = (idx) => {
        const v = rows[idx];
        if (!v) return;
        locateTarget(v, {
          net: v.net || netName,
          targetId: 'via_' + (v.via_id || (idx + 1)),
          label: '过孔 ' + (v.via_id || ('V' + (idx + 1))),
        });
      };
      body.querySelectorAll('.loc-row').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          locateViaAt(Number(btn.getAttribute('data-idx')));
        });
      });
      body.querySelectorAll('tr.row-clickable').forEach((tr) => {
        tr.addEventListener('click', (event) => {
          if (event.target.closest('button')) return;
          const idx = Number(tr.getAttribute('data-idx'));
          const v = rows[idx];
          if (!v) return;
          selectFinding(v, 'via_' + (v.via_id || (idx + 1)), 'via');
        });
        tr.addEventListener('dblclick', (event) => {
          if (event.target.closest('button')) return;
          locateViaAt(Number(tr.dataset.idx));
        });
      });
      return;
    }

    // ===== Tab 4: Return-Path Splits (地平面跨分割) =====
    if (tab === 'splits') {
      const allRows = state.analysis.return_path_violations || [];
      if (allRows.length === 0) {
        body.innerHTML = EDS.EmptyState({ description: '未检测到高速信号跨地平面缝隙或过孔挖空区问题。' });
        return;
      }
      const rows = state.hidePassed
        ? allRows.filter((s) => normalizeSeverity(s.severity_level, s.severity) !== 'ok')
        : allRows;
      if (rows.length === 0) {
        body.innerHTML = EDS.EmptyState({
          description: '全部 ' + allRows.length + ' 处回流检查项均已通过（已隐藏，取消勾选右上角「隐藏已通过」可查看明细）。',
        });
        return;
      }
      const totalSplits = counts.splits && counts.splits.total != null
        ? counts.splits.total
        : (summary.split_crossings_count != null ? summary.split_crossings_count : rows.length);
      const metaBar = '<div class="list-meta-bar"><span>显示前 ' + rows.length + ' / 共 ' + totalSplits + ' 处跨分割（点击「定位」自动缩放聚焦）</span>' +
        '<button type="button" class="btn btn-xs btn-primary" id="btnSplitsOpenGndWb">打开独立地回流扫描台…</button></div>';

      body.innerHTML =
        metaBar +
        '<table><thead><tr><th>严重度</th><th>信号网络</th><th>走线层 / 参考层</th><th>问题类型与改板建议</th><th>操作</th></tr></thead><tbody>' +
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
          const coordText = '(' + fmtNum(s.x_mm, 1) + ', ' + fmtNum(s.y_mm, 1) + ' mm)';
          return '<tr class="row-clickable' + activeCls + '" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td>' + severityBadgeHtml(sev) + '</td>' +
            '<td class="mono">' + escapeHtml(s.net) + '</td>' +
            '<td><div class="cell-main">' + escapeHtml(formatLayerDisplay(s.layer, s.layer_display)) + '</div>' +
            '<div class="cell-sub">参考: ' + escapeHtml(formatLayerDisplay(s.ref_layer, s.ref_layer_display)) + '</div></td>' +
            '<td><div class="cell-main">' + escapeHtml(kindLabel + lenNote) + '</div>' +
            '<div class="cell-sub">' + escapeHtml(desc) + '</div>' +
            '<div class="cell-fix">建议：' + escapeHtml(fix) + '</div></td>' +
            '<td><button class="btn btn-xs loc-row" data-idx="' + i + '" type="button" title="' + escapeHtml(coordText) + '">定位</button></td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

      const btnOpenGnd = body.querySelector('#btnSplitsOpenGndWb');
      if (btnOpenGnd && typeof GndWorkbench !== 'undefined' && GndWorkbench) {
        btnOpenGnd.addEventListener('click', () => GndWorkbench.open({ focusSplitNet: rows[0] ? rows[0].net : '' }));
      }

      const btnExpOv = body.querySelector('.btn-export-html');
      if (btnExpOv) btnExpOv.addEventListener('click', handleExportComparisonHtml);

      const locateSplitAt = (idx) => {
        const s = rows[idx];
        if (!s) return;
        locateTarget(s, {
          net: s.net,
          targetId: 'sp_' + idx + '_' + (s.net || ''),
          layer: s.layer,
          label: s.kind_label || translateSplitKind(s.kind),
        });
      };
      body.querySelectorAll('.loc-row').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          locateSplitAt(Number(btn.getAttribute('data-idx')));
        });
      });
      body.querySelectorAll('tr.row-clickable').forEach((tr) => {
        tr.addEventListener('click', (event) => {
          if (event.target.closest('button')) return;
          const idx = Number(tr.getAttribute('data-idx'));
          const s = rows[idx];
          if (!s) return;
          selectFinding(s, 'sp_' + idx, 'split');
        });
        tr.addEventListener('dblclick', (event) => {
          if (event.target.closest('button')) return;
          locateSplitAt(Number(tr.dataset.idx));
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
    const dcStudyHtml = (() => {
      const ds = state.dcViaStudyResult;
      if (!ds) return '';
      if (ds.rebuild_required) {
        return (
          '<div class="compare-card" id="dcViaStudyCard" style="margin-bottom:8px;border-left:3px solid var(--warn)">' +
          '<div class="compare-card-head">' +
          '<strong>过孔分流预览：需要完整重算</strong>' +
          '<button type="button" class="btn btn-xs btn-ghost btn-clear-dcstudy">清除</button>' +
          '</div>' +
          '<div class="field-label" style="margin-top:4px">' + escapeHtml(ds.error || '该候选过孔超出固定晶格增量模型边界，请使用「先试算」。') + '</div>' +
          '</div>'
        );
      }
      if (!ds.ok) return '';
      const addedStr = Array.isArray(ds.added_via_peak_a) && ds.added_via_peak_a.length
        ? ds.added_via_peak_a.map((a, i) => 'V+' + (i + 1) + ': ' + fmtNum(a, 3) + ' A').join(' · ')
        : '--';
      const topExisting = Array.isArray(ds.existing_via_peak_a)
        ? ds.existing_via_peak_a
            .slice()
            .sort((a, b) => Math.abs(b.delta_a || 0) - Math.abs(a.delta_a || 0))
            .slice(0, 3)
            .map((v) => v.via_id + ': ' + fmtNum(v.before_a, 2) + '→' + fmtNum(v.after_a, 2) + ' A')
            .join(' · ')
        : '';
      return (
        '<div class="compare-card" id="dcViaStudyCard" style="margin-bottom:8px;border-left:3px solid var(--accent)">' +
        '<div class="compare-card-head">' +
        '<strong>过孔分流预览 · ' + escapeHtml(ds.net || '') + ' (' + (ds.study_cache_hit ? '复用 LU 分解' : '首次分解') + ' · ' + fmtNum(ds.elapsed_ms, 1) + ' ms)</strong>' +
        '<button type="button" class="btn btn-xs btn-ghost btn-clear-dcstudy">清除</button>' +
        '</div>' +
        '<div class="mono" style="margin-top:4px;font-size:12px">' +
        '压降: <strong>' + fmtNum(ds.baseline_drop_mv, 2) + ' → ' + fmtNum(ds.updated_drop_mv, 2) + ' mV</strong>' +
        ' (节省 ' + fmtNum(ds.saved_mv, 2) + ' mV / ' + fmtNum(ds.saved_pct, 1) + '%)' +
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
      : '<table><thead><tr><th>选</th><th>编号 / 类型</th><th>网络</th><th>规格与说明</th><th>操作</th></tr></thead><tbody>' +
        patches.map((p, i) => {
          const applied = state.appliedPatchIds.has(p.patch_id);
          const canApply = isPatchPreviewable(p) && !applied && !state.txRunning;
          const checked = canApply && state.selectedPatchIds.has(p.patch_id) ? ' checked' : '';
          const targetId = 'patch_' + (p.patch_id || i);
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const kindLabel = p.kind_label || translatePatchKind(p.kind);
          let specLine;
          if (isWidenPatch(p)) {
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
              rcParts.push('回流电感 L_loop≈' + Number(p.est_loop_inductance_nh).toFixed(2) + ' nH（越低越好）');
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
              : '仅手动参考（需自行微调位置）' + rcTag;
          }
          const desc = p.explanation || p.description || '';
          const appliedTag = applied ? ' <span class="badge ok">已应用</span>' : '';
          const railOkNow = summary && summary.max_drop_mv != null && Number(summary.max_drop_mv) < 50 && Number(summary.peak_j_a_per_mm2 || 0) < 65;
          const sigNetStr = String(p.signal_net || '');
          const isLowSpeedSig = /(?:^|[_-])(?:SWCLK|SWDIO|SWO|JTAG|RENUM|RENUMN|RST|NRST|RESET|LED|KEY|BTN|BOOT|I2C|SCL|SDA|UART|TXD|RXD)(?:$|[_-\d])/i.test(sigNetStr);
          const isHighPriority = p.kind === 'add_current_via' ||
            (p.kind === 'add_stitching_via' && !isLowSpeedSig && /(?:USB|DP|DM|DIFF|DDR|MIPI|PCIE|HDMI|ETH|LVDS)/i.test(sigNetStr));
          const priTag = isHighPriority
            ? ' <span class="badge warn" title="建议优先处理的高速回流或载流问题">优先</span>'
            : ((isWidenPatch(p) && railOkNow) || p.kind === 'add_stitching_via'
              ? ' <span class="badge info" title="低速参考或当前压降已达标，此项为可选优化">可选</span>'
              : '');
          const hasCoords = Number.isFinite(Number(p.x_mil)) && Number.isFinite(Number(p.y_mil));
          return '<tr class="row-clickable' + activeCls + '" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td><input type="checkbox" class="chk-patch" data-pid="' + escapeHtml(p.patch_id) + '"' +
            checked + (canApply ? '' : ' disabled') + ' /></td>' +
            '<td><span class="badge ' + (isPatchSelectable(p) ? 'info' : 'warn') + '">P' + (i + 1) + ' ' + escapeHtml(kindLabel) + '</span>' + priTag + appliedTag + '</td>' +
            '<td class="mono">' + escapeHtml(p.net) + '</td>' +
            '<td><div class="cell-main mono">' + escapeHtml(specLine) + '</div>' +
            (desc ? '<div class="cell-sub">' + escapeHtml(desc) + '</div>' : '') +
            '</td>' +
            '<td><button class="btn btn-xs loc-patch" data-idx="' + i + '" type="button"' + (hasCoords && canLocateBoardInEda() ? '' : ' disabled title="读取 EDA 中的同一块 PCB 后可定位"') + '>定位</button></td>' +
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

    const pendingConfirm = Boolean(state.patchApplyConfirmPending) && nativeCount > 0 && !state.txRunning;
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
        '并重建全板铺铜。前后各运行一次原生 DRC，出现新增错误会自动撤销；提交后可用 Ctrl+Z 整组撤销。</div>' +
        '<span class="pane-head-actions">' +
        '<button id="btnConfirmApplyTransaction" class="btn btn-xs btn-amber" type="button">确认修改</button>' +
        '<button id="btnCancelApplyTransaction" class="btn btn-xs btn-ghost" type="button">取消</button>' +
        '</span>' +
        '</div>'
      : '';

    body.innerHTML =
      '<div class="patch-toolbar">' +
      '<span class="field-label">已选 <strong id="patchSelCount" class="patch-count">' + previewCount + '</strong> 项建议</span>' +
      '<span class="pane-head-actions">' +
      '<button id="btnDcViaStudy" data-ep-track="dc_via_preview" class="btn" type="button"' + (state.txRunning || state.dcViaStudyRunning || !getSelectedCandidatePatches({ preview: true }).some((p) => !isWidenPatch(p)) ? ' disabled' : '') +
      ' title="对比添加所选过孔前后的压降和电流分配，不修改 PCB">预览过孔分流</button>' +
      '<button id="btnWhatIf" class="btn" type="button"' + (state.txRunning || state.whatIfRunning || previewCount === 0 ? ' disabled' : '') +
      ' title="' + GLOSSARY.preview + '">先试算</button>' +
      '<button id="btnApplyTransaction" class="btn btn-amber" type="button"' + (state.txRunning || nativeCount === 0 || pendingConfirm ? ' disabled' : '') +
      ' title="在真实 PCB 中应用勾选的过孔/走线修改并执行原生 DRC 校验（不自动覆盖保存，支持 Ctrl+Z 撤销）">应用所选修改（DRC 校验）…</button>' +
      '<button id="btnExportComparisonHtmlTop" class="btn btn-xs" type="button"' + (!state.boardToken || state.exportingReport ? ' disabled' : '') +
      ' title="导出零外链单文件交互式 HTML 对比报告">导出对比报告</button>' +
      '</span>' +
      '</div>' +
      applyConfirmHtml +
      compareHtml +
      dcStudyHtml +
      whatIfHtml +
      drcHtml +
      patchesTable +
      downgradedHtml +
      '<div class="disclaimer">' +
      '<strong>使用说明：</strong>本插件为本地快速预检工具，支持「先试算 → 原生 DRC 门控补孔 → 自动重读复检 → 导出离线 HTML 对比报告」闭环；' +
      '所有补孔修改均先运行嘉立创 EDA 原生 DRC 校验，若有新增错误会自动撤销；不支持高频趋肤效应、3D 全波辐射或风扇强迫风冷仿真。' +
      '</div>';

    const btnDcStudy = $('btnDcViaStudy');
    if (btnDcStudy) {
      btnDcStudy.addEventListener('click', () => handleDcViaStudyPreview());
    }
    const btnStudy = $('btnDcViaStudy');
    if (btnStudy) btnStudy.disabled = state.txRunning || state.dcViaStudyRunning ||
      !getSelectedCandidatePatches({ preview: true }).some((p) => !isWidenPatch(p));
    const btnWi = $('btnWhatIf');
    if (btnWi) {
      btnWi.addEventListener('click', handleWhatIfPrecheck);
    }
    const btnTx = $('btnApplyTransaction');
    if (btnTx) {
      // Step 1 of 2: reveal the inline confirmation; the board is only touched on 确认修改.
      btnTx.addEventListener('click', () => {
        state.patchApplyConfirmPending = true;
        renderRightPane();
      });
    }
    const btnTxConfirm = $('btnConfirmApplyTransaction');
    if (btnTxConfirm) {
      btnTxConfirm.addEventListener('click', () => {
        state.patchApplyConfirmPending = false;
        handleApplySelectedPatches();
      });
    }
    const btnTxCancel = $('btnCancelApplyTransaction');
    if (btnTxCancel) {
      btnTxCancel.addEventListener('click', () => {
        state.patchApplyConfirmPending = false;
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
        state.dcViaStudyResult = null;
        renderRightPane();
      });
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
        state.dcViaStudyResult = null;
        if ($('dcViaStudyCard')) $('dcViaStudyCard').remove();
        if (state.whatIfResult) state.whatIfStale = true;
        if (state.patchApplyConfirmPending) {
          // Selection changed under an open confirmation: close it so the summary is never stale.
          state.patchApplyConfirmPending = false;
          renderRightPane();
          scheduleHeatmapRender();
          return;
        }
        // Update count, buttons & canvas overlay in-place without rebuilding DOM (preserves scroll position)
        updatePatchSelectionToolbarInPlace();
        scheduleHeatmapRender();
      });
    });
    const locatePatchAt = (idx, moveCanvas) => {
      const p = patches[idx];
      if (!p) return;
      if (moveCanvas) locateTarget(p, {
        net: p.net,
        targetId: 'patch_' + (p.patch_id || idx),
        label: p.kind_label || translatePatchKind(p.kind),
      });
      AppStore.select({ ws: 'physics', kind: 'patch', id: 'patch_' + (p.patch_id || idx), item: p, label: 'P' + (idx + 1) + ' ' + (p.kind_label || translatePatchKind(p.kind)) });
    };
    body.querySelectorAll('.loc-patch').forEach((btn) => {
      btn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        locatePatchAt(Number(btn.getAttribute('data-idx')), true);
      });
    });
    body.querySelectorAll('tr.row-clickable').forEach((tr) => {
      tr.addEventListener('click', () => {
        locatePatchAt(Number(tr.getAttribute('data-idx')), false);
      });
      tr.addEventListener('dblclick', (event) => {
        if (!event.target.closest('button,input')) locatePatchAt(Number(tr.dataset.idx), true);
      });
    });
  }

