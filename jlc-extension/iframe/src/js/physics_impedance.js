  // ===== High-Speed Impedance & Diff-Pair Skew Inspector (阻抗与差分) =====
  function firstFinite() {
    for (let i = 0; i < arguments.length; i += 1) {
      const v = arguments[i];
      if (v == null || v === '' || typeof v === 'boolean') continue;
      const n = Number(v);
      if (Number.isFinite(n)) return n;
    }
    return null;
  }

  function readWorstPointMm(row) {
    const wp = row && (row.worst_point_mm || row.worst_point);
    if (Array.isArray(wp) && wp.length >= 2) {
      const x = firstFinite(wp[0]);
      const y = firstFinite(wp[1]);
      if (x != null && y != null) return { x, y };
    } else if (wp && typeof wp === 'object') {
      const x = firstFinite(wp.x_mm, wp.x);
      const y = firstFinite(wp.y_mm, wp.y);
      if (x != null && y != null) return { x, y };
    }
    return null;
  }

  function getImpedanceChecks() {
    const imp = state.analysis && state.analysis.impedance;
    if (!imp || typeof imp !== 'object') return null;
    const se = Array.isArray(imp.single_ended_checks) ? imp.single_ended_checks.filter((r) => r && typeof r === 'object') : [];
    const dp = Array.isArray(imp.diff_pair_checks) ? imp.diff_pair_checks.filter((r) => r && typeof r === 'object') : [];
    return { se, dp, raw: imp };
  }

  const DEFAULT_LOW_SPEED_PATTERN = '(?:^|[_-])(?:SWCLK|SWDIO|SWO|JTAG|TMS|TCK|TDI|TDO|RENUM|RENUMN|RST|NRST|RESET|LED|KEY|BTN|BOOT|I2C|SCL|SDA|UART|TXD|RXD)(?:$|[_-\\d])';
  const LOW_SPEED_NET_RE = new RegExp(DEFAULT_LOW_SPEED_PATTERN, 'i');

  function getActiveLowSpeedRegex() {
    const custom = state.lowSpeedNetFilter != null && String(state.lowSpeedNetFilter).trim()
      ? String(state.lowSpeedNetFilter).trim()
      : (typeof getActiveDesignRules === 'function' && getActiveDesignRules().lowSpeedNetPattern
          ? String(getActiveDesignRules().lowSpeedNetPattern).trim()
          : '');
    if (custom) {
      try {
        return new RegExp(custom, 'i');
      } catch (_e) {
        return LOW_SPEED_NET_RE;
      }
    }
    if (typeof EpOtaCatalogs !== 'undefined' && EpOtaCatalogs && typeof EpOtaCatalogs.getDomain === 'function') {
      const np = EpOtaCatalogs.getDomain('net_patterns');
      const extras = np && Array.isArray(np.debug_low_speed) ? np.debug_low_speed : [];
      if (extras.length > 0) {
        const parts = [DEFAULT_LOW_SPEED_PATTERN];
        for (let i = 0; i < extras.length; i += 1) {
          if (typeof extras[i] === 'string' && extras[i].trim()) {
            parts.push('(?:' + extras[i].trim() + ')');
          }
        }
        try {
          return new RegExp(parts.join('|'), 'i');
        } catch (_e2) {
          return LOW_SPEED_NET_RE;
        }
      }
    }
    return LOW_SPEED_NET_RE;
  }

  function isLowSpeedReferenceSe(r) {
    const net = String((r && r.net) || '').trim();
    if (!net) return false;
    return getActiveLowSpeedRegex().test(net);
  }

  async function handleRescanImpedance() {
    if (!state.boardToken || state.impedanceRescanning) return;
    const perfGuard = typeof PerformanceGuard !== 'undefined' && PerformanceGuard ? PerformanceGuard : null;
    const guard = perfGuard ? await perfGuard.confirmBeforeSolve({
      taskLabel: '全板阻抗与差分对扫描',
      triggerSource: 'manual',
      onResume: () => handleRescanImpedance(),
    }) : { allowed: true, performanceMode: false };
    if (!guard.allowed) return;
    const endPerfTask = perfGuard ? perfGuard.beginPerfTask(guard) : () => {};
    state.impedanceRescanning = true;
    const btn = $('btnRescanImpedance');
    if (btn) {
      btn.disabled = true;
      btn.textContent = '重扫中…';
    }
    try {
      const ruleOverrides = typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload() : {};
      const basePayload = Object.assign({ board_token: state.boardToken, rule_overrides: ruleOverrides }, ruleOverrides);
      const payload = perfGuard ? perfGuard.applyPayload(basePayload, guard) : basePayload;
      const reqOpts = perfGuard ? perfGuard.mergeRequestOptions({ timeoutMs: 60000 }, guard) : { timeoutMs: 60000 };
      const data = await bridgeRequest(
        '/api/v1/impedance',
        'POST',
        payload,
        reqOpts
      );
      if (!state.analysis) state.analysis = {};
      state.analysis.impedance = data && data.impedance ? data.impedance : data;
      updateImpedanceTabBadge();
      if ($('rightBody') && state.activeRightTab === 'impedance') {
        renderImpedanceTab($('rightBody'));
      }
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
        EpTelemetry.track('extension.impedance_rescan', {});
      }
      showBanner(
        '已完成独立阻抗与差分对重扫' + ((guard.performanceMode || (data && data.performance_mode)) ? '（性能模式 · 全量求解）' : '') + '。',
        'ok'
      );
    } catch (err) {
      showErrorBanner(err, '重扫阻抗失败');
    } finally {
      endPerfTask();
      state.impedanceRescanning = false;
      const b2 = $('btnRescanImpedance');
      if (b2) {
        b2.disabled = false;
        b2.textContent = '重扫阻抗';
      }
    }
  }

  function impedanceRowPassed(r) {
    if (typeof r.passed === 'boolean') return r.passed;
    if (typeof r.pass === 'boolean') return r.pass;
    const st = String(r.status || '').toLowerCase();
    if (st) return st === 'pass' || st === 'ok' || st === 'passed';
    return true;
  }

  function updateImpedanceTabBadge() {
    const badge = $('tabCntImpedance');
    if (!badge) return;
    const chk = getImpedanceChecks();
    const total = chk ? chk.se.length + chk.dp.length : 0;
    if (state.analysisProgress?.pendingItems?.has('impedance') || !chk || total === 0) {
      badge.style.display = 'none';
      return;
    }
    const hardSeFails = chk.se.filter((r) => !impedanceRowPassed(r) && !isLowSpeedReferenceSe(r)).length;
    const hardDpFails = chk.dp.filter((r) => !impedanceRowPassed(r)).length;
    const fails = hardSeFails + hardDpFails;
    badge.style.display = 'inline-flex';
    badge.textContent = String(fails > 0 ? fails : total);
    badge.className = 'tab-count ' + (fails > 0 ? 'err' : 'ok');
    badge.title = fails > 0 ? (fails + ' 项高速阻抗/等长超标') : ('共 ' + total + ' 项（高速指标正常）');
  }

  function fmtSignedPct(v) {
    const n = firstFinite(v);
    if (n == null) return '--';
    return (n > 0 ? '+' : '') + fmtNum(n, 1) + '%';
  }

  function formatTopologyLabel(topo) {
    const raw = String(topo || '').trim().toLowerCase();
    if (!raw) return '';
    if (raw === 'cpwg') return '共面波导 (CPWG)';
    if (raw === 'microstrip') return '微带线';
    if (raw === 'stripline') return '带状线';
    return String(topo);
  }

  function passBadgeHtml(passed, isReferenceOnly) {
    if (passed) return '<span class="cell-sub">通过</span>';
    if (isReferenceOnly) {
      return '<span class="badge info" title="低速控制/调试信号，通常无需按 50 Ω 改线">参考</span>';
    }
    return '<span class="badge err">超标</span>';
  }

  function impedanceParameters(row) {
    const values = [
      ['介质厚度', row.dielectric_h_mm, 'mm'], ['铜厚', row.copper_thickness_um, 'µm'],
      ['εr', row.er], ['有效介电常数', row.eps_eff],
      ['偶模阻抗', row.z_even_ohm, 'Ω'], ['奇模阻抗', row.z_odd_ohm, 'Ω'],
      ['正线长度', row.pos_length_mm, 'mm'], ['负线长度', row.neg_length_mm, 'mm'],
      ['偏斜限值', row.max_skew_ps, 'ps'], ['建议线宽', row.suggested_width_mm, 'mm'],
      ['采样超差长度', row.section_stats?.outside_mm, 'mm'],
      ['最差截面', row.section_stats?.worst_ohm, 'Ω'],
    ];
    const parts = values.filter(([,v]) => firstFinite(v) != null)
      .map(([label,v,unit]) => [label,v,unit].filter(x => x != null).join(' '));
    const point = readWorstPointMm(row);
    if (point) parts.push('最差点 (' + point.x + ', ' + point.y + ') mm');
    return escapeHtml(parts.join(' · '));
  }

  function renderImpedanceTab(body) {
    renderImpedanceRows(body);
    mountBoardStudies(body);
  }

  function renderImpedanceRows(body) {
    const chk = getImpedanceChecks();
    const curLowSpeedPat = state.lowSpeedNetFilter != null
      ? String(state.lowSpeedNetFilter)
      : (typeof getActiveDesignRules === 'function' && getActiveDesignRules().lowSpeedNetPattern
          ? String(getActiveDesignRules().lowSpeedNetPattern)
          : '');
    const toolbarHtml =
      '<div class="list-meta-bar imp-toolbar">' +
        '<button type="button" id="btnRescanImpedance" class="btn btn-xs btn-primary"' + (!state.boardToken || state.impedanceRescanning ? ' disabled' : '') + '>' +
          (state.impedanceRescanning ? '重扫中…' : '重扫阻抗') +
        '</button>' +
        '<label class="field-group" title="匹配此正则的单端网络标记为低速参考线，不计入高速阻抗超标">' +
          '<span class="field-label">低速参考筛选</span>' +
          '<input id="impLowSpeedFilter" class="num-input mono" type="text" style="width:170px;" value="' + escapeHtml(curLowSpeedPat) + '" placeholder="默认 SWD/I2C/UART/RST..." />' +
        '</label>' +
      '</div>';
    const bindImpToolbar = () => {
      const toolbar = body.querySelector('.imp-toolbar');
      if (toolbar && typeof ResizeObserver !== 'undefined') {
        const measure = () => body.style.setProperty('--imp-toolbar-height', toolbar.offsetHeight + 'px');
        const observer = new ResizeObserver(() => {
          if (toolbar.isConnected) measure();
          else observer.disconnect();
        });
        observer.observe(toolbar);
        measure();
      }
      const btn = body.querySelector('#btnRescanImpedance');
      if (btn) btn.addEventListener('click', handleRescanImpedance);
      const inp = body.querySelector('#impLowSpeedFilter');
      if (inp) {
        inp.addEventListener('change', () => {
          state.lowSpeedNetFilter = inp.value.trim();
          updateImpedanceTabBadge();
          renderImpedanceTab(body);
        });
      }
    };
    if (!chk || (chk.se.length === 0 && chk.dp.length === 0)) {
      if (collectParseWarnings().some(isNetlistWarning) || isNetlistWarning(chk?.raw?.note)) {
        body.innerHTML = toolbarHtml + '<div class="empty">当前 PCB 有较多走线未分配网络名，无法按名称识别这些走线中的高速线与差分对。' +
          '请在嘉立创 EDA 执行「设计 → 从原理图更新 PCB」，或为目标走线指定网络名后再检查。' +
          '已命名的电源网络仍可检查压降与温升。</div>';
        bindImpToolbar();
        return;
      }
      const note = chk && chk.raw && (chk.raw.note || chk.raw.message)
        ? '<div class="cell-sub">' + escapeHtml(chk.raw.note || chk.raw.message) + '</div>'
        : '';
      body.innerHTML = toolbarHtml +
        '<div class="empty">当前板卡未识别到需要做阻抗控制的高速单端网络或差分对' +
        '（网络名需包含 CLK / USB_DP/DM / *_P/_N 等高速或差分标识，并在叠层中提供介质参数）。' +
        note + '</div>';
      bindImpToolbar();
      return;
    }

    const allSeRows = chk.se;
    const allDpRows = chk.dp;
    const seRows = state.hidePassed ? allSeRows.filter((r) => !impedanceRowPassed(r)) : allSeRows;
    const dpRows = state.hidePassed ? allDpRows.filter((r) => !impedanceRowPassed(r)) : allDpRows;
    const seHardFail = allSeRows.filter((r) => !impedanceRowPassed(r) && !isLowSpeedReferenceSe(r)).length;
    const dpFail = allDpRows.filter((r) => !impedanceRowPassed(r)).length;
    const hiddenImp = (allSeRows.length - seRows.length) + (allDpRows.length - dpRows.length);
    const metaBar = toolbarHtml +
      '<div class="list-meta-bar"><span>单端 ' + allSeRows.length + ' 项' + (seHardFail > 0 ? '（' + seHardFail + ' 项高速超标）' : '（高速项正常）') +
      ' · 差分对 ' + (allDpRows.length - dpFail) + '/' + allDpRows.length + ' 通过' +
      (hiddenImp > 0 ? ' · 已隐藏 ' + hiddenImp + ' 项通过项' : '') +
      '（低速调试/控制线标「参考」为非强制；单击行在画布内预览最差点，点「跳转 EDA」定位到 PCB）</span></div>';

    const buildImpedanceInspectPayload = (kind, r) => {
      if (!r) return null;
      const isDp = kind === 'dp';
      const passed = impedanceRowPassed(r);
      const refOnly = !isDp && !passed && isLowSpeedReferenceSe(r);
      const wp = readWorstPointMm(r);
      const pairNets = isDp
        ? [r.pos_net, r.neg_net].filter(Boolean)
        : [r.net].filter(Boolean);
      const netDisplay = isDp
        ? (pairNets.join(' / ') || r.pair_name || r.name || '')
        : (r.net || '');
      return Object.assign({}, r, {
        _imp_kind: isDp ? 'dp' : 'se',
        net_display: netDisplay,
        passed,
        is_reference_only: refOnly,
        severity_level: passed ? 'ok' : (refOnly ? 'ok' : 'error'),
        x_mm: wp ? wp.x : r.x_mm,
        y_mm: wp ? wp.y : r.y_mm,
      });
    };

    const impEntityAt = (kind, idx) => {
      const isDp = kind === 'dp';
      const r = (isDp ? dpRows : seRows)[idx];
      if (!r || typeof InspectableItems === 'undefined' || !InspectableItems) return null;
      const itemWithWorst = buildImpedanceInspectPayload(kind, r);
      return InspectableItems.from(isDp ? 'impedance_dp' : 'impedance_se', itemWithWorst, {
        index: idx,
        netList: isDp ? [r.pos_net, r.neg_net].filter(Boolean) : [r.net].filter(Boolean),
      });
    };

    const seHtml = seRows.length === 0
      ? '<div class="empty">' + (allSeRows.length > 0 ? ('全部 ' + allSeRows.length + ' 项单端阻抗均已通过（已隐藏，取消勾选右上角「隐藏已通过」可查看）。') : '未发现单端受控阻抗网络。') + '</div>'
      : '<div class="section-title">单端阻抗 Z0</div>' +
        '<table><thead><tr><th>结果</th><th>网络 · 层</th><th title="Z0：单端走线特征阻抗（常规高速目标 50 Ω）">Z0 / 目标</th><th>偏差</th><th title="走线总长与信号传播时延（1 ps 约对应 0.15 mm）">长度 / 时延</th><th>说明</th><th>操作</th></tr></thead><tbody>' +
        seRows.map((r, i) => {
          const passed = impedanceRowPassed(r);
          const refOnly = !passed && isLowSpeedReferenceSe(r);
          const targetId = 'imp_se_' + i + '_' + (r.net || '');
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const z0 = firstFinite(r.z0_ohm, r.z0);
          const tgt = firstFinite(r.target_z0_ohm, r.target_ohm, r.target_z0);
          const step = firstFinite(r.max_step_ohm);
          const sub = [formatTopologyLabel(r.topology), firstFinite(r.width_mm) != null ? ('线宽 ' + fmtNum(r.width_mm, 3) + ' mm') : '']
            .filter(Boolean).join(' · ');
          const refNote = refOnly ? '<div class="cell-sub">低速调试/控制信号，通常无需按 50 Ω 强制调宽。</div>' : '';
          const seEnt = impEntityAt('se', i);
          const seActHtml = seEnt && typeof InspectableController !== 'undefined' && InspectableController
            ? InspectableController.renderActionButtons(seEnt, { dataKind: 'se', dataIdx: i })
            : '<button class="btn btn-xs loc-imp" data-kind="se" data-idx="' + i + '" type="button">定位</button>';
          return '<tr class="row-clickable' + activeCls + '" tabindex="0" data-params="' + impedanceParameters(r) + '" data-kind="se" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td>' + passBadgeHtml(passed, refOnly) + '</td>' +
            '<td class="mono"><div class="cell-main">' + escapeHtml(r.net || '-') + '</div>' +
            '<div class="cell-sub">' + escapeHtml(formatLayerDisplay(r.layer, r.layer_display)) + (sub ? ' · ' + escapeHtml(sub) : '') + '</div></td>' +
            '<td class="mono">' + fmtNum(z0, 1) + ' / ' + fmtNum(tgt, 1) + ' Ω' +
            (step != null && step > 0 ? '<div class="cell-sub">最大突变 ' + fmtNum(step, 1) + ' Ω</div>' : '') + '</td>' +
            '<td class="mono">' + (passed
              ? escapeHtml(fmtSignedPct(r.deviation_pct))
              : '<span class="badge ' + (refOnly ? 'info' : 'err') + '">' + escapeHtml(fmtSignedPct(r.deviation_pct)) + '</span>') + '</td>' +
            '<td class="mono">' + fmtNum(r.length_mm, 2) + ' mm<div class="cell-sub">' + fmtNum(r.delay_ps, 1) + ' ps</div></td>' +
            '<td>' + refNote + (r.note || r.explanation ? '<div class="cell-sub">' + escapeHtml(r.note || r.explanation) + '</div>' : '') +
            (!refOnly && r.fix_suggestion ? '<div class="cell-fix">建议：' + escapeHtml(r.fix_suggestion) + '</div>' : '') + '</td>' +
            '<td>' + seActHtml + '</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

    const dpHtml = dpRows.length === 0
      ? '<div class="empty">未发现差分对。</div>'
      : '<div class="section-title">差分阻抗 Zdiff 与对内等长</div>' +
        '<table><thead><tr><th>结果</th><th>差分对 · 层</th><th title="Zdiff：差分对耦合阻抗（USB 通常 90 Ω，以太网/PCIe 等 100 Ω）">Zdiff / 目标</th><th>偏差</th><th title="对内偏斜：差分对正负两条线的长度/时间差，越小越对称">对内偏斜</th><th>说明</th><th>操作</th></tr></thead><tbody>' +
        dpRows.map((r, i) => {
          const passed = impedanceRowPassed(r);
          const name = r.pair_name || r.name || ((r.pos_net || '?') + '/' + (r.neg_net || '?'));
          const targetId = 'imp_dp_' + i + '_' + name;
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const zd = firstFinite(r.z_diff_ohm, r.zdiff_ohm, r.z_diff);
          const tgt = firstFinite(r.target_z_diff_ohm, r.target_zdiff_ohm, r.target_ohm);
          const skewPs = firstFinite(r.delay_skew_ps, r.skew_ps);
          const maxSkew = firstFinite(r.max_skew_ps);
          const skewOk = skewPs == null || maxSkew == null || Math.abs(skewPs) <= Math.abs(maxSkew) + 1e-9;
          const geo = firstFinite(r.width_mm) != null
            ? '线宽/线距 ' + fmtNum(r.width_mm, 3) + '/' + fmtNum(r.gap_mm, 3) + ' mm'
            : '';
          const dpEnt = impEntityAt('dp', i);
          const dpActHtml = dpEnt && typeof InspectableController !== 'undefined' && InspectableController
            ? InspectableController.renderActionButtons(dpEnt, { dataKind: 'dp', dataIdx: i })
            : '<button class="btn btn-xs loc-imp" data-kind="dp" data-idx="' + i + '" type="button">定位</button>';
          return '<tr class="row-clickable' + activeCls + '" tabindex="0" data-params="' + impedanceParameters(r) + '" data-kind="dp" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td>' + passBadgeHtml(passed, false) + '</td>' +
            '<td class="mono"><div class="cell-main">' + escapeHtml(name) + '</div>' +
            '<div class="cell-sub">' + escapeHtml((r.pos_net || '') + (r.neg_net ? ' / ' + r.neg_net : '')) + '</div>' +
            '<div class="cell-sub">' + escapeHtml(formatLayerDisplay(r.layer, r.layer_display)) + (geo ? ' · ' + escapeHtml(geo) : '') + '</div></td>' +
            '<td class="mono">' + fmtNum(zd, 1) + ' / ' + fmtNum(tgt, 1) + ' Ω</td>' +
            '<td class="mono">' + (passed
              ? escapeHtml(fmtSignedPct(r.deviation_pct))
              : '<span class="badge err">' + escapeHtml(fmtSignedPct(r.deviation_pct)) + '</span>') + '</td>' +
            '<td class="mono">' + fmtNum(firstFinite(r.length_skew_mm, r.skew_mm), 3) + ' mm' +
            '<div class="cell-sub">' + (skewOk
              ? (fmtNum(skewPs, 1) + ' ps')
              : ('<span class="badge err">' + fmtNum(skewPs, 1) + ' ps</span>')) +
            (maxSkew != null ? ' · 限值 ±' + fmtNum(Math.abs(maxSkew), 1) + ' ps' : '') + '</div></td>' +
            '<td>' + (r.note || r.explanation ? '<div class="cell-sub">' + escapeHtml(r.note || r.explanation) + '</div>' : '') +
            (r.fix_suggestion ? '<div class="cell-fix">建议：' + escapeHtml(r.fix_suggestion) + '</div>' : '') + '</td>' +
            '<td>' + dpActHtml + '</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

    body.innerHTML =
      metaBar + seHtml + dpHtml +
      '<div class="disclaimer">基于二维闭式截面估算（微带线 / 带状线 / 共面波导），用于布线前预检。</div>';
    bindImpToolbar();

    if (typeof InspectableController !== 'undefined' && InspectableController) {
      body.querySelectorAll('table').forEach((tbl) => {
        if (!tbl.querySelector('tr[data-kind]')) return;
        InspectableController.bindList(
          tbl,
          (row, btn) => {
            const kind = (btn && btn.getAttribute('data-kind')) || (row && row.getAttribute('data-kind'));
            const rawIdx = (btn && btn.getAttribute('data-idx')) || (row && row.getAttribute('data-idx'));
            return kind && rawIdx != null ? impEntityAt(kind, Number(rawIdx)) : null;
          },
          { rowSelector: 'tr.row-clickable[data-kind]' }
        );
      });
    } else {
      const locateImpedanceRow = (kind, idx, targetId) => {
        const isDp = kind === 'dp';
        const r = (isDp ? dpRows : seRows)[idx];
        if (!r) return;
        const itemPayload = buildImpedanceInspectPayload(kind, r);
        const net = isDp ? (r.pos_net || r.neg_net || '') : (r.net || '');
        const name = isDp ? (r.pair_name || r.name || itemPayload.net_display || net) : net;
        const label = (isDp ? '差分对 ' : '阻抗 ') + name;
        const resolvedId = targetId || (isDp ? ('imp_dp_' + idx + '_' + name) : ('imp_se_' + idx + '_' + net));
        locateTarget(
          itemPayload,
          {
            mode: 'internal',
            net,
            targetId: resolvedId,
            layer: r.layer,
            label,
          }
        );
        if (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.select === 'function') {
          AppStore.select({
            ws: 'physics',
            kind: isDp ? 'impedance_dp' : 'impedance_se',
            id: resolvedId,
            item: itemPayload,
            label,
          });
        }
      };
      body.querySelectorAll('.loc-imp').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const kind = btn.getAttribute('data-kind');
          const idx = Number(btn.getAttribute('data-idx'));
          const tr = btn.closest('tr');
          locateImpedanceRow(kind, idx, tr ? tr.getAttribute('data-target-id') : null);
        });
      });
      body.querySelectorAll('tr.row-clickable').forEach((tr) => {
        tr.addEventListener('click', (ev) => {
          if (ev.target.closest('button')) return;
          locateImpedanceRow(
            tr.getAttribute('data-kind'),
            Number(tr.getAttribute('data-idx')),
            tr.getAttribute('data-target-id')
          );
        });
      });
    }
  }


  function formatBerLabel(ber) {
    const n = firstFinite(ber);
    if (n == null || n <= 0) return '—';
    return n.toExponential(0).replace('e-0', 'e-');
  }

  function formatSignedVal(v, digits, unit) {
    const n = firstFinite(v);
    if (n == null) return '';
    return (n >= 0 ? '+' : '') + EDS.reading(n, digits) + (unit ? ' ' + unit : '');
  }

  function laneVerdictBadge(verdict) {
    const v = String(verdict || '').toUpperCase();
    if (v === 'PASS') return EDS.VerdictBadge('pass', { label: '通过' });
    if (v === 'WARN') return EDS.VerdictBadge('warn', { label: '警告' });
    if (v === 'FAIL') return EDS.VerdictBadge('fail', { label: '超标' });
    return EDS.VerdictBadge('skipped', { label: verdict || '未知' });
  }

  function modePassBadge(passVal) {
    if (passVal === true) return EDS.VerdictBadge('pass', { label: '通过' });
    if (passVal === false) return EDS.VerdictBadge('fail', { label: '超标' });
    return EDS.VerdictBadge('skipped', { label: '未覆盖' });
  }

  function formatSiWarning(code) {
    const raw = String(code || '').trim();
    if (!raw) return '';
    const mRes = /^assumed_series_resistance:([^=]+)=([0-9.eE+-]+)ohm$/i.exec(raw);
    if (mRes) {
      return '串联电阻 ' + mRes[1] + ' 缺少阻值，暂按 ' + mRes[2] + ' Ω 估算（可在参数栏「缺省串联电阻」覆写）';
    }
    const map = {
      assumed_profile: '采用默认接口规范估算',
      disconnected_segments: '存在未连通走线段',
      local_reference_detour_estimate: '参考平面存在局部绕行估算',
      increase_frequency_points: '建议增加频点数以提高精度',
      emi_common_mode_conversion: '共模转换偏高（EMI 风险）',
      differential_mode_distortion: '差模失真偏高',
      no_impedance_target_or_traces: '缺少阻抗目标或走线数据',
    };
    return map[raw] || raw;
  }

  function formatSiSkippedReason(reason) {
    const raw = String(reason || '').trim();
    if (!raw) return '该通道暂不可计算';
    const mMiss = /^Missing series resistance\s+(.+)$/i.exec(raw);
    if (mMiss) return '串联电阻 ' + mMiss[1] + ' 缺少阻值';
    const mNoSeg = /^No routed segments for\s+(.+)$/i.exec(raw);
    if (mNoSeg) return '网络 ' + mNoSeg[1] + ' 未找到已布线段';
    const mNoEnd = /^No routed endpoint on\s+(.+)$/i.exec(raw);
    if (mNoEnd) return '网络 ' + mNoEnd[1] + ' 未找到有效走线端点';
    const mNoPath = /^No through path on\s+(.+)$/i.exec(raw);
    if (mNoPath) return '网络 ' + mNoPath[1] + ' 未找到贯通路径';
    if (/Meshed signal nets require explicit path isolation/i.test(raw)) {
      return '网状信号网络存在环路，需隔离单一路径后再评估';
    }
    if (/Signal via has no mapped copper span/i.test(raw)) {
      return '信号过孔缺少有效铜层跨度映射';
    }
    return raw;
  }

  function renderSiWarningsBlock(warnings, esc) {
    const list = Array.isArray(warnings) ? warnings.filter(Boolean) : [];
    if (!list.length) return '';
    const hasAssumedRes = list.some((w) => /^assumed_series_resistance:/i.test(String(w)));
    const lines = list.map((w) => esc(formatSiWarning(w)));
    if (hasAssumedRes) {
      return '<div class="si-warn-strip"><span class="badge warn">含默认阻值估算</span><span>' + lines.join(' · ') + '</span></div>';
    }
    return '<div class="cell-sub">' + lines.join(' · ') + '</div>';
  }

  function renderChannelLane(l, plot, esc, num) {
    const eye = l.eye || null;
    const sbr = l.sbr && typeof l.sbr === 'object' ? l.sbr : null;
    const eq = l.equalization && typeof l.equalization === 'object' ? l.equalization : null;
    const eqBefore = eq && eq.before && typeof eq.before === 'object' ? eq.before : null;
    const eqAfter = eq && eq.after && typeof eq.after === 'object' ? eq.after : null;
    const afterStat = eqAfter && eqAfter.statistical_eye && typeof eqAfter.statistical_eye === 'object'
      ? eqAfter.statistical_eye : null;
    const afterPda = eqAfter && eqAfter.pda && typeof eqAfter.pda === 'object' ? eqAfter.pda : null;
    const beforePda = eqBefore && eqBefore.pda && typeof eqBefore.pda === 'object' ? eqBefore.pda : null;

    const eyeHeightVal = firstFinite(afterStat && afterStat.height_mv, eqAfter && eqAfter.height_mv, eye && eye.height_mv);
    const eyeWidthVal = firstFinite(afterStat && afterStat.width_ui, eqAfter && eqAfter.width_ui, eye && eye.width_ui);
    const heightGain = firstFinite(eq && eq.height_gain_mv);
    const widthGain = firstFinite(eq && eq.width_gain_ui);
    const ctleDb = firstFinite(eqAfter && eqAfter.ctle_db);
    const ctleSub = eq
      ? (eq.mode === 'off' ? '均衡已关闭' : (eq.applied ? '自动寻优' : '无需增益'))
      : '未配置均衡';

    const kpiHtml = '<div class="si-kpi-row">' +
      EDS.MetricAtom({
        label: '奈奎斯特插损',
        unit: 'dB',
        digits: 2,
        value: firstFinite(l.insertion_loss_db),
        compact: true,
        conditionsLabel: '',
      }) +
      EDS.MetricAtom({
        label: afterStat ? '统计眼高' : '接收眼高',
        unit: 'mV',
        digits: 1,
        value: eyeHeightVal,
        subtext: heightGain != null ? ('均衡 ' + formatSignedVal(heightGain, 1, 'mV')) : '',
        compact: true,
        conditionsLabel: '',
      }) +
      EDS.MetricAtom({
        label: afterStat ? '统计眼宽' : '接收眼宽',
        unit: 'UI',
        digits: 3,
        value: eyeWidthVal,
        subtext: widthGain != null ? ('均衡 ' + formatSignedVal(widthGain, 3, 'UI')) : '',
        compact: true,
        conditionsLabel: '',
      }) +
      EDS.MetricAtom({
        label: '最优 CTLE 增益',
        unit: 'dB',
        digits: 1,
        value: ctleDb,
        subtext: ctleSub,
        compact: true,
        conditionsLabel: '',
      }) +
    '</div>';

    let eqSummaryHtml = '';
    if (eq || sbr) {
      const taps = eqAfter && Array.isArray(eqAfter.dfe_taps) ? eqAfter.dfe_taps : [];
      const tapChips = taps.length
        ? taps.map((w, idx) => '<span class="si-tap-chip">Tap ' + (idx + 1) + ' ' + esc(formatSignedVal(w, 3, '')) + '</span>').join('')
        : '<span class="si-tap-chip">DFE 未启用</span>';
      const isiParts = [];
      const preL1 = firstFinite(sbr && sbr.pre_cursor_l1);
      const postL1 = firstFinite(sbr && sbr.post_cursor_l1);
      const berVal = firstFinite(sbr && sbr.target_ber);
      if (preL1 != null) isiParts.push('前游标 ISI ' + fmtNum(preL1, 3));
      if (postL1 != null) isiParts.push('后游标 ISI ' + fmtNum(postL1, 3));
      if (berVal != null) isiParts.push('目标 BER ' + formatBerLabel(berVal));
      eqSummaryHtml = '<div class="si-eq-summary">' +
        '<span class="si-eq-summary-lbl">DFE 抽头</span>' +
        '<div class="si-tap-list">' + tapChips + '</div>' +
        (isiParts.length ? '<div class="si-isi-meta">' + esc(isiParts.join(' · ')) + '</div>' : '') +
      '</div>';
    }

    let mixedHtml = '';
    const mm = l.mixed_mode && typeof l.mixed_mode === 'object' ? l.mixed_mode : null;
    if (mm) {
      const scdLimit = firstFinite(mm.max_scd21_db);
      const sdcLimit = firstFinite(mm.max_sdc21_db);
      mixedHtml = '<div class="si-mixed-card">' +
        '<div class="si-mixed-head">差分混合模 S 参数</div>' +
        '<div class="si-mixed-grid">' +
          '<div class="si-mixed-item">' +
            '<div class="si-mixed-lbl">差模插损 Sdd21</div>' +
            '<div class="si-mixed-val">' + (firstFinite(mm.sdd21_db) != null ? (num(mm.sdd21_db) + ' dB') : '—') + '</div>' +
          '</div>' +
          '<div class="si-mixed-item">' +
            '<div class="si-mixed-lbl">差模回损 Sdd11</div>' +
            '<div class="si-mixed-val">' + (firstFinite(mm.sdd11_db) != null ? (num(mm.sdd11_db) + ' dB') : '—') + '</div>' +
          '</div>' +
          '<div class="si-mixed-item">' +
            '<div class="si-mixed-lbl">共模转换 Scd21</div>' +
            '<div class="si-mixed-val">' + (firstFinite(mm.scd21_db) != null ? (num(mm.scd21_db) + ' dB') : '—') + ' ' + modePassBadge(mm.scd21_pass) + '</div>' +
            (scdLimit != null ? '<div class="si-mixed-sub">限值 ≤ ' + num(scdLimit) + ' dB</div>' : '') +
          '</div>' +
          '<div class="si-mixed-item">' +
            '<div class="si-mixed-lbl">差模畸变 Sdc21</div>' +
            '<div class="si-mixed-val">' + (firstFinite(mm.sdc21_db) != null ? (num(mm.sdc21_db) + ' dB') : '—') + ' ' + modePassBadge(mm.sdc21_pass) + '</div>' +
            (sdcLimit != null ? '<div class="si-mixed-sub">限值 ≤ ' + num(sdcLimit) + ' dB</div>' : '') +
          '</div>' +
        '</div>' +
      '</div>';
    }

    const tdrChart = l.tdr && Array.isArray(l.tdr.time_ps) && l.tdr.time_ps.length >= 2
      ? plot(l.tdr.time_ps, [['时域阻抗', l.tdr.z_ohm]], 'Ω', 'ps', { ariaLabel: '时域反射阻抗曲线' })
      : '';

    let eyeChart = '';
    const phaseUi = sbr && Array.isArray(sbr.phase_ui) && sbr.phase_ui.length >= 2 ? sbr.phase_ui : null;
    if (phaseUi && eq) {
      const eyeLines = [];
      if (beforePda && Array.isArray(beforePda.high_mv) && Array.isArray(beforePda.low_mv)) {
        eyeLines.push(['均衡前 PDA 上界', beforePda.high_mv]);
        eyeLines.push(['均衡前 PDA 下界', beforePda.low_mv]);
      }
      if (afterPda && Array.isArray(afterPda.high_mv) && Array.isArray(afterPda.low_mv)) {
        eyeLines.push(['均衡后 PDA 上界', afterPda.high_mv]);
        eyeLines.push(['均衡后 PDA 下界', afterPda.low_mv]);
      }
      if (afterStat && Array.isArray(afterStat.high_mv) && Array.isArray(afterStat.low_mv)) {
        eyeLines.push(['统计眼图上界', afterStat.high_mv]);
        eyeLines.push(['统计眼图下界', afterStat.low_mv]);
      }
      if (eyeLines.length) {
        eyeChart = plot(phaseUi, eyeLines, 'mV', 'UI', {
          cursorIndex: Math.floor(phaseUi.length / 2),
          ariaLabel: '均衡前后接收机眼图轮廓',
        });
      }
    }
    if (!eyeChart && eye && Array.isArray(eye.high_mv) && eye.high_mv.length >= 2) {
      eyeChart = plot(
        eye.high_mv.map((_, i) => i / eye.high_mv.length),
        [['高电平下界', eye.high_mv], ['低电平上界', eye.low_mv]],
        'mV',
        'UI',
        { ariaLabel: '线性眼图轮廓' }
      );
    }

    const profileLabels = {
      generic: '通用规范',
      default: '默认规范',
      usb2: 'USB 2.0',
      usb_hs: 'USB 2.0 高速',
      usb_fs: 'USB 2.0 全速',
      usb3: 'USB 3.x',
      pcie: 'PCIe',
      eth: '以太网',
      rgmii: 'RGMII',
      miipi: 'MIPI',
      mipi: 'MIPI',
      hdmi: 'HDMI',
      ddr: 'DDR',
      spi: 'SPI',
      qspi: 'QSPI',
      i2c: 'I2C',
      uart: 'UART',
      swd: 'SWD 调试',
      jtag: 'JTAG 调试',
    };
    const rawProfileName = l.profile && l.profile.name ? String(l.profile.name).trim() : '';
    const profileLabel = rawProfileName
      ? (profileLabels[rawProfileName.toLowerCase()] || rawProfileName)
      : '';
    const warnings = Array.isArray(l.warnings) ? l.warnings : [];
    const hasAssumedRes = warnings.some((w) => /^assumed_series_resistance:/i.test(String(w)));
    return '<div class="si-lane-card">' +
      '<div class="si-lane-metrics"><div class="si-lane-head">' +
        '<span class="si-lane-title">' + esc((l.nets || []).join(' / ')) + '</span>' +
        laneVerdictBadge(l.verdict) +
        (hasAssumedRes ? '<span class="badge warn" title="串联电阻缺少阻值，已按默认串联电阻估算">含默认串联阻值</span>' : '') +
        (profileLabel ? '<span class="badge info si-lane-profile" title="' + esc(rawProfileName) + '">规范：' + esc(profileLabel) + '</span>' : '') +
      '</div>' +
      kpiHtml +
      eqSummaryHtml +
      mixedHtml + '</div>' +
      '<div class="si-charts-grid">' + tdrChart + eyeChart + '</div>' +
      renderSiWarningsBlock(warnings, esc) +
    '</div>';
  }

  const CHANNEL_PROFILE_OPTIONS = [
    ['', '自动识别'],
    ['generic', '通用 NRZ (generic)'],
    ['pcie4', 'PCIe 4.0 (16 Gbps)'],
    ['pcie3', 'PCIe 3.0 (8 Gbps)'],
    ['pcie2', 'PCIe 2.0 (5 Gbps)'],
    ['pcie1', 'PCIe 1.0 (2.5 Gbps)'],
    ['usb32gen2', 'USB 3.2 Gen 2 (10 Gbps)'],
    ['usb32gen1', 'USB 3.2 Gen 1 (5 Gbps)'],
    ['usb2hs', 'USB 2.0 HS (480 Mbps)'],
    ['10gbasekr', '10GBASE-KR (10.3 Gbps)'],
    ['sgmii', 'SGMII (1.25 Gbps)'],
    ['rgmii', 'RGMII 2.0 (250 Mbps)'],
    ['1000baset', '1000BASE-T'],
    ['hdmi20', 'HDMI 2.0 (6 Gbps)'],
    ['hdmi14', 'HDMI 1.4 (3.4 Gbps)'],
    ['mipidphy', 'MIPI D-PHY (2.5 Gbps)'],
    ['lvds', 'LVDS (1 Gbps)'],
    ['ddr4addr', 'DDR4 Addr/Cmd'],
    ['ddr4dq', 'DDR4 DQ (3.2 Gbps)'],
    ['ddr3addr', 'DDR3 Addr/Cmd'],
    ['ddr3dq', 'DDR3 DQ (1.6 Gbps)'],
    ['qspi', 'QSPI (100 Mbps)'],
    ['sdio', 'SDIO SDR104'],
  ];

  function getChannelProfileOptions() {
    const merged = CHANNEL_PROFILE_OPTIONS.map((pair) => [pair[0], pair[1]]);
    if (typeof EpOtaCatalogs === 'undefined' || !EpOtaCatalogs || typeof EpOtaCatalogs.getDomain !== 'function') {
      return merged;
    }
    const otaProfiles = EpOtaCatalogs.getDomain('channel_profiles');
    if (!Array.isArray(otaProfiles) || otaProfiles.length === 0) return merged;
    const idxByVal = new Map();
    for (let i = 0; i < merged.length; i += 1) {
      idxByVal.set(merged[i][0], i);
    }
    for (let i = 0; i < otaProfiles.length; i += 1) {
      const item = otaProfiles[i];
      const val = Array.isArray(item) ? String(item[0] || '').trim() : String((item && (item.value || item.name)) || '').trim();
      const lbl = Array.isArray(item) ? String(item[1] || '').trim() : String((item && (item.label || item.standard)) || '').trim();
      if (!val || !lbl) continue;
      if (idxByVal.has(val)) {
        merged[idxByVal.get(val)] = [val, lbl];
      } else {
        idxByVal.set(val, merged.length);
        merged.push([val, lbl]);
      }
    }
    return merged;
  }

  function mountBoardStudies(host, selected) {
    const token = state.boardToken;
    if (!token) return;
    const panel = document.createElement('details');
    panel.className = 'si-study';
    const checks = getImpedanceChecks();
    const groups = selected ? [selected] : [
      ...(checks?.dp || []).map(p => [p.pos_net,p.neg_net]),
      ...(checks?.se || []).map(t => [t.net])
    ];
    const labels = {readiness:'准备度',fabband:'公差带与截面场',channel:'TDR 与统计眼图',
      xtalk:'邻线串扰',exposure:'干扰源扫描',hazards:'铜区与通道',pdntarget:'去耦与目标阻抗',netlist:'下载 S 参数与 SPICE'};
    const esc = value => escapeHtml(String(value));
    const num = value => fmtNum(value,2);
    const profileOptsHtml = getChannelProfileOptions().map(([v, t]) => '<option value="' + esc(v) + '">' + esc(t) + '</option>').join('');
    panel.innerHTML = '<summary>信道与制板检查 <span class="badge info">准备度待查</span></summary>'+
      '<div class="si-actions"><label>网络 <select class="si-net-picker"><option value="">全部受控线</option>'+
      groups.map((g,i)=>'<option value="'+i+'">'+esc(g.join(' / '))+'</option>').join('')+'</select></label>'+
      Object.entries(labels).map(([key,t])=>'<button type="button" class="btn btn-xs" data-study="'+key+'">'+t+'</button>').join('')+
      '<span class="si-study-status" role="status"></span></div>'+
      // Study 1: readiness parameter bar
      '<div class="si-study-bar" data-study-bar="readiness" style="display:none;flex-wrap:wrap;gap:6px 10px;align-items:center;margin:6px 0;font-size:var(--fs-meta);">'+
        '<label class="field-group"><span>检查类别</span><select data-rd="category" class="dx-select"><option value="all" selected>全部类别</option><option value="power">电源与负载</option><option value="stackup">叠层介质</option><option value="capacitor">去耦电容</option><option value="impedance">目标阻抗</option><option value="channel">高速接口</option></select></label>'+
        '<button type="button" class="btn btn-xs btn-primary" data-bar-run="readiness">重新评估</button>'+
      '</div>'+
      // Study 2: fabband parameter bar
      '<div class="si-study-bar" data-study-bar="fabband" style="display:none;flex-wrap:wrap;gap:6px 10px;align-items:center;margin:6px 0;font-size:var(--fs-meta);">'+
        '<label class="field-group"><span>介质厚±%</span><input type="number" class="num-input" style="width:52px;" data-fb="h_pct" placeholder="10" min="0" max="50" step="any"/></label>'+
        '<label class="field-group"><span>εr±%</span><input type="number" class="num-input" style="width:52px;" data-fb="er_pct" placeholder="5" min="0" max="50" step="any"/></label>'+
        '<label class="field-group"><span>铜厚±%</span><input type="number" class="num-input" style="width:52px;" data-fb="t_pct" placeholder="10" min="0" max="50" step="any"/></label>'+
        '<label class="field-group"><span>线宽±%</span><input type="number" class="num-input" style="width:52px;" data-fb="width_pct" placeholder="10" min="0" max="50" step="any"/></label>'+
        '<label class="field-group"><span>求解器</span><select data-fb="solver" class="dx-select"><option value="auto" selected>自动</option><option value="closed_form">闭式</option><option value="bem">边界元</option><option value="fdm">有限差分</option></select></label>'+
        '<label class="field-group"><span>截面场引擎</span><select data-fb="field_backend" class="dx-select"><option value="auto" selected>自动</option><option value="bem">BEM</option><option value="fdm">FDM</option></select></label>'+
        '<label class="field-group"><span>分辨率</span><input type="number" class="num-input" style="width:50px;" data-fb="field_resolution" value="6" min="2" max="24" step="1"/></label>'+
        '<label class="field-group"><span>叠层预设</span><select data-fb="stackup_preset" class="dx-select" style="max-width:190px;"><option value="">自动识别</option></select><span data-fb-preset-badge></span></label>'+
        '<label class="check-wrap"><input type="checkbox" data-fb="include_soldermask" checked/><span>计入阻焊</span></label>'+
        '<button type="button" class="btn btn-xs btn-primary" data-bar-run="fabband">重算公差带</button>'+
      '</div>'+
      // Study 3: channel parameter bar (existing eqBar + profile + collapsible profile_overrides)
      '<div class="si-eq-bar" aria-label="接收机均衡与抖动设置">'+
        '<label class="si-eq-field">接口规范 <select data-ch="profile">'+profileOptsHtml+'</select><span data-ch-auto-profile></span></label>'+
        '<label class="si-eq-field">均衡 <select data-eq="equalization"><option value="auto" selected>自动 CTLE + DFE</option><option value="off">关闭均衡</option></select></label>'+
        '<label class="si-eq-field">CTLE 上限 (dB) <input type="number" class="si-eq-num" data-eq="ctle_max_db" value="6" min="0" max="24" step="any"/></label>'+
        '<label class="si-eq-field">DFE 抽头 <input type="number" class="si-eq-num" data-eq="dfe_taps" value="3" min="0" max="8" step="1"/></label>'+
        '<label class="si-eq-field">RJ (ps) <input type="number" class="si-eq-num si-eq-opt" data-eq="rj_ps" min="0" step="any" placeholder="沿用规范"/></label>'+
        '<label class="si-eq-field">DJ (ps) <input type="number" class="si-eq-num si-eq-opt" data-eq="dj_ps" min="0" step="any" placeholder="沿用规范"/></label>'+
        '<label class="si-eq-field">目标误码率 <select data-eq="eye_ber"><option value="1e-12" selected>1e-12</option><option value="1e-9">1e-9</option><option value="1e-6">1e-6</option></select></label>'+
        '<button type="button" class="btn btn-xs btn-primary" data-eq-run="1">重算眼图</button>'+
        '<details style="width:100%;margin-top:4px;font-size:var(--fs-meta);">'+
          '<summary style="cursor:pointer;color:var(--text-secondary);">高级规范覆写</summary>'+
          '<div style="display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;padding-top:4px;">'+
            '<label class="field-group"><span>速率(Gbps)</span><input type="number" class="num-input" style="width:60px;" data-po="rate_gbps" step="any" min="0.01" placeholder="默认"/></label>'+
            '<label class="field-group"><span>上升沿(ps)</span><input type="number" class="num-input" style="width:60px;" data-po="rise_ps" step="any" min="1" placeholder="默认"/></label>'+
            '<label class="field-group"><span>摆幅(mV)</span><input type="number" class="num-input" style="width:60px;" data-po="swing_mv" step="any" min="1" placeholder="默认"/></label>'+
            '<label class="field-group"><span>Tx(Ω)</span><input type="number" class="num-input" style="width:54px;" data-po="tx_ohm" step="any" min="1" placeholder="默认"/></label>'+
            '<label class="field-group"><span>Rx(Ω)</span><input type="number" class="num-input" style="width:54px;" data-po="rx_ohm" step="any" min="1" placeholder="默认"/></label>'+
            '<label class="field-group"><span>Rx(pF)</span><input type="number" class="num-input" style="width:54px;" data-po="rx_pf" step="any" min="0" placeholder="默认"/></label>'+
            '<label class="field-group"><span>最大插损(dB)</span><input type="number" class="num-input" style="width:56px;" data-po="max_loss_db" step="any" min="0" placeholder="默认"/></label>'+
            '<label class="field-group"><span>最小回损(dB)</span><input type="number" class="num-input" style="width:56px;" data-po="min_return_db" step="any" min="0" placeholder="默认"/></label>'+
            '<label class="field-group"><span>最小眼高(mV)</span><input type="number" class="num-input" style="width:56px;" data-po="min_eye_mv" step="any" min="0" placeholder="默认"/></label>'+
            '<label class="field-group"><span>最小眼宽(UI)</span><input type="number" class="num-input" style="width:56px;" data-po="min_eye_ui" step="any" min="0" max="1" placeholder="默认"/></label>'+
            '<label class="field-group"><span>最大偏斜(ps)</span><input type="number" class="num-input" style="width:56px;" data-po="max_skew_ps" step="any" min="0" placeholder="默认"/></label>'+
            '<label class="field-group"><span>DFE 限幅</span><input type="number" class="num-input" style="width:56px;" data-po="dfe_limit" step="any" min="0" placeholder="默认"/></label>'+
            '<label class="field-group"><span>Scd21 上限(dB)</span><input type="number" class="num-input" style="width:58px;" data-po="max_scd21_db" step="any" placeholder="默认"/></label>'+
            '<label class="field-group"><span>Sdc21 上限(dB)</span><input type="number" class="num-input" style="width:58px;" data-po="max_sdc21_db" step="any" placeholder="默认"/></label>'+
            '<label class="field-group"><span>频点数</span><input type="number" class="num-input" style="width:62px;" data-ch="n_freqs" step="1" min="33" max="4097" placeholder="自动"/></label>'+
            '<label class="field-group" title="串联电阻缺少 BOM 阻值时的默认估算值 (Ω)"><span>缺省串联电阻(Ω)</span><input type="number" class="num-input" style="width:56px;" data-ch="default_series_resistance_ohm" step="any" min="0" placeholder="22"/></label>'+
          '</div>'+
        '</details>'+
      '</div>'+
      '<div class="si-study-bar" data-foil-options style="display:none;flex-wrap:wrap;gap:6px 10px;align-items:center;margin:6px 0;font-size:var(--fs-meta);">'+
        '<label class="field-group"><span>铜箔</span><select data-ch="roughness" class="dx-select"><option value="hvlp">HVLP</option><option value="standard_ed">标准 ED</option><option value="smooth">理想光滑</option><option value="rtf">RTF / 实测</option></select></label>'+
        '<label class="field-group"><span>粗糙度模型</span><select data-ch="roughness_model" class="dx-select"><option value="huray">Huray</option><option value="groisse">Groisse</option><option value="hammerstad">Hammerstad</option></select></label>'+
        '<label class="field-group" title="Groisse 和 Hammerstad 使用均方根粗糙度，填写后覆盖预设"><span>Rq (µm)</span><input type="number" class="num-input" data-ch="rq_um" min="0" step="any" style="width:68px;"/></label>'+
      '</div>'+
      // Study 4: xtalk parameter bar
      '<div class="si-study-bar" data-study-bar="xtalk" style="display:none;flex-wrap:wrap;gap:6px 10px;align-items:center;margin:6px 0;font-size:var(--fs-meta);">'+
        '<label class="field-group"><span>激励模型</span><select data-xt="profile" class="dx-select">'+profileOptsHtml+'</select></label>'+
        '<label class="field-group"><span>上升沿(ps)</span><input type="number" class="num-input" style="width:64px;" data-xt="rise_time_ps" step="any" min="1" placeholder="自动"/></label>'+
        '<label class="field-group"><span>最大间距(mm)</span><input type="number" class="num-input" style="width:60px;" data-xt="max_spacing_mm" step="any" min="0.05" placeholder="自动"/></label>'+
        '<label class="field-group"><span>最小并行长(mm)</span><input type="number" class="num-input" style="width:60px;" data-xt="min_overlap_mm" step="any" min="0.1" placeholder="自动"/></label>'+
        '<label class="field-group"><span>干扰摆幅(V)</span><input type="number" class="num-input" style="width:58px;" data-xt="v_aggressor_v" step="any" min="0.1" placeholder="3.3"/></label>'+
        '<label class="check-wrap"><input type="checkbox" data-xt="lossy" checked/><span>计入远端损耗</span></label>'+
        '<label class="field-group"><span>tan δ</span><input type="number" class="num-input" style="width:60px;" data-xt="loss_tangent" step="any" min="0" max="0.12" placeholder="叠层"/></label>'+
        '<label class="field-group"><span>求解器</span><select data-xt="solver" class="dx-select"><option value="auto" selected>自动</option><option value="closed_form">闭式</option><option value="fem">FEM</option><option value="fvm">FVM</option></select></label>'+
        '<button type="button" class="btn btn-xs btn-primary" data-bar-run="xtalk">重算串扰</button>'+
      '</div>'+
      // Study 5: pdntarget parameter bar
      '<div class="si-study-bar" data-study-bar="pdntarget" style="display:none;flex-wrap:wrap;gap:6px 10px;align-items:center;margin:6px 0;font-size:var(--fs-meta);">'+
        '<label class="field-group"><span>纹波容差(%)</span><input type="number" class="num-input" style="width:54px;" data-pdn="ripple_pct" step="any" min="0.1" max="20" placeholder="5"/></label>'+
        '<label class="field-group"><span>阶跃电流(A)</span><input type="number" class="num-input" style="width:58px;" data-pdn="step_current_a" step="any" min="0.01" placeholder="自动"/></label>'+
        '<label class="field-group"><span>上升沿(ns)</span><input type="number" class="num-input" style="width:58px;" data-pdn="rise_time_ns" step="any" min="0.1" placeholder="自动"/></label>'+
        '<label class="field-group"><span>起始频率(Hz)</span><input type="number" class="num-input" style="width:76px;" data-pdn="f_min_hz" step="any" min="1" placeholder="10000"/></label>'+
        '<label class="field-group"><span>终止频率(Hz)</span><input type="number" class="num-input" style="width:84px;" data-pdn="f_max_hz" step="any" min="1000" placeholder="100000000"/></label>'+
        '<label class="field-group"><span>VRM 内阻(mΩ)</span><input type="number" class="num-input" style="width:58px;" data-pdn="vrm_r_mohm" step="any" min="0" placeholder="默认"/></label>'+
        '<label class="field-group"><span>VRM 电感(nH)</span><input type="number" class="num-input" style="width:58px;" data-pdn="vrm_l_nh" step="any" min="0" placeholder="默认"/></label>'+
        '<label class="field-group"><span>封装回路(nH)</span><input type="number" class="num-input" style="width:58px;" data-pdn="bga_loop_nh" step="any" min="0" placeholder="默认"/></label>'+
        '<label class="field-group"><span>自定义掩码</span><input type="text" class="num-input mono" style="width:110px;" data-pdn="mask" placeholder="[[1e5,0.05]]"/></label>'+
        '<button type="button" class="btn btn-xs btn-primary" data-bar-run="pdntarget">重算目标阻抗</button>'+
      '</div>'+
      // Study 6: netlist parameter bar
      '<div class="si-study-bar" data-study-bar="netlist" style="display:none;flex-wrap:wrap;gap:6px 10px;align-items:center;margin:6px 0;font-size:var(--fs-meta);">'+
        '<label class="field-group" title="留空按信道目标选择端口参考阻抗。单端取目标值，差分取目标值的一半。缺少目标或信道参考值不一致时取 50 Ω。"><span>参考阻抗 Z0(Ω)</span><input type="number" class="num-input" style="width:56px;" data-nl="z0_ohm" step="any" min="1" placeholder="自动"/></label>'+
        '<label class="field-group"><span>最高频率(Hz)</span><input type="number" class="num-input" style="width:88px;" data-nl="f_max_hz" step="any" min="1e6" placeholder="自动"/></label>'+
        '<label class="field-group"><span>拟合容差(dB)</span><input type="number" class="num-input" style="width:56px;" data-nl="fidelity_budget_db" step="any" min="0.01" placeholder="默认"/></label>'+
        '<label class="field-group"><span>拟合极点数</span><input type="number" class="num-input" style="width:56px;" data-nl="poles" step="1" min="2" max="64" placeholder="自动"/></label>'+
        '<label class="field-group" title="串联电阻缺少 BOM 阻值时的默认估算值 (Ω)"><span>缺省串联电阻(Ω)</span><input type="number" class="num-input" style="width:56px;" data-nl="default_series_resistance_ohm" step="any" min="0" placeholder="22"/></label>'+
        '<button type="button" class="btn btn-xs btn-primary" data-bar-run="netlist">导出网表包</button>'+
      '</div>'+
      '<div class="si-progress" style="display:none" aria-live="polite"></div>'+
      '<div class="si-results" aria-live="polite"></div>';
    host.prepend(panel);
    const picker = /** @type {HTMLSelectElement} */ (panel.querySelector('.si-net-picker'));
    if (groups.length) picker.value = '0';
    const labelPicker = () => { picker.title = picker.selectedOptions?.[0]?.textContent || ''; };
    labelPicker();
    // Populate fabband stackup preset selector lazily (from fabband r.stackups or GET /api/v1/stackup/presets on focus)
    const fbPresetSel = /** @type {HTMLSelectElement} */ (panel.querySelector('[data-fb="stackup_preset"]'));
    const fbPresetBadge = panel.querySelector('[data-fb-preset-badge]');
    const populateFabStackupPresets = async (detectedId, opts) => {
      if (!fbPresetSel) return;
      const o = opts || {};
      const layerCnt = (state.boardSummary && Array.isArray(state.boardSummary.layers))
        ? state.boardSummary.layers.length
        : (state.boardSummary?.counts?.copper_layers || 0);
      const pref = detectedId || state.intentData?.stackup_preset || state.boardSummary?.stackup_preset || '';
      if (o.fetchRemote && !Array.isArray(state._stackupPresetsCache) && typeof bridgeRequest === 'function' && state.connected !== false) {
        try {
          const resp = await bridgeRequest('/api/v1/stackup/presets', 'GET', null, { timeoutMs: 8000 });
          if (resp && Array.isArray(resp.presets)) state._stackupPresetsCache = resp.presets;
        } catch (_e) { /* graceful offline fallback */ }
      }
      const fromStudy = Array.isArray(o.stackups)
        ? o.stackups.filter((s) => s && s.preset).map((s) => ({ id: String(s.preset), label: String(s.label || s.preset) }))
        : [];
      const presets = Array.isArray(state._stackupPresetsCache) && state._stackupPresetsCache.length
        ? state._stackupPresetsCache
        : fromStudy;
      const isEdited = Boolean(fbPresetSel.dataset && fbPresetSel.dataset.edited === 'true');
      const curSelected = isEdited ? fbPresetSel.value : (pref || fbPresetSel.value || '');
      let optsHtml = '<option value="">自动识别</option>';
      let matched = !curSelected;
      for (const p of presets) {
        if (!p || !p.id) continue;
        const pid = String(p.id);
        const matchLayer = !layerCnt || !p.layer_count || Number(p.layer_count) === Number(layerCnt);
        if (!matchLayer && pid !== curSelected) continue;
        const lbl = p.label && p.label !== pid ? (p.label + ' (' + pid + ')') : pid;
        if (pid === curSelected) matched = true;
        optsHtml += '<option value="' + esc(pid) + '"' + (pid === curSelected ? ' selected' : '') + '>' + esc(lbl) + '</option>';
      }
      if (!matched && curSelected) {
        optsHtml += '<option value="' + esc(curSelected) + '" selected>' + esc(curSelected) + '</option>';
      }
      fbPresetSel.innerHTML = optsHtml;
      if (fbPresetBadge) {
        const autoTag = detectedId || state.boardSummary?.stackup_preset || '';
        fbPresetBadge.innerHTML = (autoTag && !isEdited && typeof EpProvenance !== 'undefined' && EpProvenance)
          ? EpProvenance.pillHtml({ source: 'board_attribute', basis: '自动匹配叠层：' + autoTag })
          : '';
      }
    };
    if (fbPresetSel) {
      fbPresetSel.onfocus = () => { populateFabStackupPresets('', { fetchRemote: true }); };
      fbPresetSel.onchange = () => {
        if (fbPresetSel.dataset) fbPresetSel.dataset.edited = fbPresetSel.value ? 'true' : '';
        if (fbPresetBadge && typeof EpProvenance !== 'undefined' && EpProvenance) {
          fbPresetBadge.innerHTML = fbPresetSel.value ? EpProvenance.pillHtml('user', { fallbackBasis: '用户选择叠层预设' }) : '';
        }
      };
    }
    const chAutoProfileEl = panel.querySelector('[data-ch-auto-profile]');
    const updateChannelAutoProfileBadge = (laneOrProfile) => {
      if (!chAutoProfileEl) return;
      const profSel = /** @type {HTMLSelectElement} */ (eqBar.querySelector('[data-ch="profile"]'));
      if (profSel && profSel.value) {
        chAutoProfileEl.innerHTML = '';
        return;
      }
      const prof = laneOrProfile && typeof laneOrProfile === 'object' ? (laneOrProfile.profile || laneOrProfile) : null;
      const pName = prof && prof.name ? String(prof.name).trim() : '';
      if (!pName) {
        chAutoProfileEl.innerHTML = '';
        return;
      }
      const pSrc = prof.source || prof.match_source || (pName.toLowerCase() === 'generic' ? 'heuristic_default' : 'interface_profile');
      const pBasis = prof.basis || prof.reason || ('自动匹配接口规范：' + pName);
      chAutoProfileEl.innerHTML = (typeof EpProvenance !== 'undefined' && EpProvenance)
        ? EpProvenance.pillHtml({ source: pSrc, basis: pBasis }, { label: pName })
        : '<span class="ep-prov-pill ep-prov-derived" title="' + esc(pBasis) + '">' + esc(pName) + '</span>';
    };
    const eqBar = panel.querySelector('.si-eq-bar');
    if (eqBar) {
      const profSel = /** @type {HTMLSelectElement} */ (eqBar.querySelector('[data-ch="profile"]'));
      if (profSel) profSel.onchange = () => updateChannelAutoProfileBadge(null);
    }
    const foilBar = /** @type {HTMLElement} */ (panel.querySelector('[data-foil-options]'));
    const foilSel = /** @type {HTMLSelectElement} */ (foilBar.querySelector('[data-ch="roughness"]'));
    const lawSel = /** @type {HTMLSelectElement} */ (foilBar.querySelector('[data-ch="roughness_model"]'));
    const rqInput = /** @type {HTMLInputElement} */ (foilBar.querySelector('[data-ch="rq_um"]'));
    const syncFoil = () => {
      const measured = foilSel.value === 'rtf';
      if (measured && lawSel.value === 'huray') lawSel.value = 'groisse';
      /** @type {HTMLOptionElement} */ (lawSel.querySelector('[value="huray"]')).disabled = measured;
      rqInput.required = measured;
      rqInput.disabled = lawSel.value === 'huray' || foilSel.value === 'smooth';
      rqInput.placeholder = rqInput.disabled ? '—' : measured ? '必填' : foilSel.value === 'hvlp' ? '0.35' : '1.5';
    };
    foilSel.onchange = () => { rqInput.value = ''; syncFoil(); };
    lawSel.onchange = syncFoil;
    syncFoil();
    const eqModeSel = /** @type {HTMLSelectElement} */ (eqBar.querySelector('[data-eq="equalization"]'));
    const ctleInput = /** @type {HTMLInputElement} */ (eqBar.querySelector('[data-eq="ctle_max_db"]'));
    const dfeInput = /** @type {HTMLInputElement} */ (eqBar.querySelector('[data-eq="dfe_taps"]'));
    const rjInput = /** @type {HTMLInputElement} */ (eqBar.querySelector('[data-eq="rj_ps"]'));
    const djInput = /** @type {HTMLInputElement} */ (eqBar.querySelector('[data-eq="dj_ps"]'));
    const berSel = /** @type {HTMLSelectElement} */ (eqBar.querySelector('[data-eq="eye_ber"]'));
    const eqRunBtn = /** @type {HTMLButtonElement} */ (eqBar.querySelector('[data-eq-run="1"]'));
    const syncEqControlState = () => {
      const off = eqModeSel.value === 'off';
      ctleInput.disabled = off;
      dfeInput.disabled = off;
    };
    eqModeSel.onchange = syncEqControlState;
    syncEqControlState();
    const readChannelEqConfig = () => {
      const cfg = {
        equalization: eqModeSel.value === 'off' ? 'off' : 'auto',
      };
      const profSel = /** @type {HTMLSelectElement} */ (eqBar.querySelector('[data-ch="profile"]'));
      if (profSel && profSel.value) cfg.profile = profSel.value;
      const nFreqs = firstFinite(/** @type {HTMLInputElement} */ (eqBar.querySelector('[data-ch="n_freqs"]'))?.value);
      if (nFreqs != null && nFreqs >= 33) cfg.points = Math.round(nFreqs);
      const defRes = firstFinite(/** @type {HTMLInputElement} */ (eqBar.querySelector('[data-ch="default_series_resistance_ohm"]'))?.value);
      if (defRes != null && defRes >= 0) cfg.default_series_resistance_ohm = defRes;
      const po = {};
      /** @type {NodeListOf<HTMLInputElement>} */ (eqBar.querySelectorAll('[data-po]')).forEach((inp) => {
        if (!inp || !inp.dataset || !inp.dataset.po) return;
        const v = firstFinite(inp.value);
        if (v != null) po[inp.dataset.po] = v;
      });
      if (Object.keys(po).length > 0) cfg.profile_overrides = po;
      const ctle = firstFinite(ctleInput.value);
      if (!ctleInput.disabled && ctle != null) cfg.ctle_max_db = ctle;
      const dfe = firstFinite(dfeInput.value);
      if (!dfeInput.disabled && dfe != null) cfg.dfe_taps = dfe;
      const rj = firstFinite(rjInput.value);
      if (rj != null && rj >= 0) cfg.rj_ps = rj;
      const dj = firstFinite(djInput.value);
      if (dj != null && dj >= 0) cfg.dj_ps = dj;
      const ber = firstFinite(berSel.value);
      if (ber != null && ber > 0 && ber < 0.5) cfg.eye_ber = ber;
      return cfg;
    };
    const readStudyBarConfig = (action) => {
      if (action === 'exposure') action = 'xtalk';
      const bar = panel.querySelector('[data-study-bar="' + action + '"]');
      if (!bar) return {};
      const out = {};
      if (action === 'readiness') {
        // Category is a view over the same full-board readiness snapshot.
        out.category = 'all';
        out.include_layout = false;
      } else if (action === 'fabband') {
        out.fields = true;
        const proc = {};
        for (const k of ['h_pct', 'er_pct', 't_pct', 'width_pct']) {
          const v = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-fb="' + k + '"]'))?.value);
          if (v != null && v >= 0) proc[k] = v;
        }
        if (Object.keys(proc).length > 0) out.process = proc;
        const solver = /** @type {HTMLSelectElement} */ (bar.querySelector('[data-fb="solver"]'))?.value || 'auto';
        out.solver = solver;
        const fb = /** @type {HTMLSelectElement} */ (bar.querySelector('[data-fb="field_backend"]'))?.value || 'auto';
        out.backend = fb;
        out.field_backend = fb;
        const res = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-fb="field_resolution"]'))?.value);
        if (res != null && res >= 2) { out.resolution = Math.round(res); out.field_resolution = Math.round(res); }
        const preset = String(/** @type {HTMLSelectElement} */ (bar.querySelector('[data-fb="stackup_preset"]'))?.value || '').trim();
        if (preset) out.stackup_preset = preset;
        const sm = /** @type {HTMLInputElement} */ (bar.querySelector('[data-fb="include_soldermask"]'));
        if (sm) out.include_soldermask = Boolean(sm.checked);
      } else if (action === 'xtalk') {
        const profile = /** @type {HTMLSelectElement} */ (bar.querySelector('[data-xt="profile"]'))?.value;
        if (profile && profile !== 'auto') out.profile = profile;
        const rt = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-xt="rise_time_ps"]'))?.value);
        if (rt != null && rt > 0) { out.rise_ps = rt; out.rise_time_ps = rt; }
        const sp = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-xt="max_spacing_mm"]'))?.value);
        if (sp != null && sp > 0) out.max_spacing_mm = sp;
        const ov = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-xt="min_overlap_mm"]'))?.value);
        if (ov != null && ov > 0) out.min_overlap_mm = ov;
        const va = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-xt="v_aggressor_v"]'))?.value);
        if (va != null && va > 0) out.v_aggressor_v = va;
        const slv = /** @type {HTMLSelectElement} */ (bar.querySelector('[data-xt="solver"]'))?.value;
        out.lossy = /** @type {HTMLInputElement} */ (bar.querySelector('[data-xt="lossy"]')).checked;
        const tan = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-xt="loss_tangent"]')).value);
        if (out.lossy && tan != null) out.loss_tangent = tan;
        if (slv && slv !== 'auto') out.solver = slv;
      } else if (action === 'pdntarget') {
        const rp = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-pdn="ripple_pct"]'))?.value);
        if (rp != null && rp > 0) out.ripple_pct = rp;
        const sa = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-pdn="step_current_a"]'))?.value);
        if (sa != null && sa > 0) { out.step_a = sa; out.step_current_a = sa; }
        const rt = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-pdn="rise_time_ns"]'))?.value);
        if (rt != null && rt > 0) out.rise_time_ns = rt;
        const fmin = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-pdn="f_min_hz"]'))?.value);
        if (fmin != null && fmin > 0) out.f_min_hz = fmin;
        const fmax = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-pdn="f_max_hz"]'))?.value);
        if (fmax != null && fmax > 0) out.f_max_hz = fmax;
        const vr = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-pdn="vrm_r_mohm"]'))?.value);
        if (vr != null && vr >= 0) { out.source_r_ohm = vr / 1000; out.vrm_r_mohm = vr; }
        const vl = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-pdn="vrm_l_nh"]'))?.value);
        if (vl != null && vl >= 0) { out.source_l_nh = vl; out.vrm_l_nh = vl; }
        const bga = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-pdn="bga_loop_nh"]'))?.value);
        if (bga != null && bga >= 0) out.bga_loop_nh = bga;
        if ((out.f_min_hz ?? 10000) >= (out.f_max_hz ?? 1e8)) throw Error('终止频率必须大于起始频率。');
        const mRaw = String(/** @type {HTMLInputElement} */ (bar.querySelector('[data-pdn="mask"]'))?.value || '').trim();
        if (mRaw) {
          try {
            const points = JSON.parse(mRaw);
            if (!Array.isArray(points) || !points.length || !points.every((pair, i) =>
              Array.isArray(pair) && pair.length === 2 && pair.every(v => Number.isFinite(v) && v > 0) &&
              (!i || pair[0] > points[i - 1][0]))) throw Error();
            out.mask = points;
          } catch (_e) {
            throw Error('自定义掩码须为按频率递增的正数数组，如 [[10000,0.05],[10000000,0.1]]（Hz、Ω）。');
          }
        }
      } else if (action === 'netlist') {
        const z0 = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-nl="z0_ohm"]'))?.value);
        if (z0 != null && z0 > 0) { out.ref = z0; out.z0_ohm = z0; }
        const fmax = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-nl="f_max_hz"]'))?.value);
        if (fmax != null && fmax > 0) out.f_max_hz = fmax;
        const fid = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-nl="fidelity_budget_db"]'))?.value);
        if (fid != null && fid > 0) out.fidelity_budget_db = fid;
        const poles = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-nl="poles"]'))?.value);
        if (poles != null && poles >= 2) out.poles = Math.round(poles);
        const defRes = firstFinite(/** @type {HTMLInputElement} */ (bar.querySelector('[data-nl="default_series_resistance_ohm"]'))?.value);
        if (defRes != null && defRes >= 0) out.default_series_resistance_ohm = defRes;
      }
      return out;
    };
    const main = panel.querySelector('.si-results');
    // Scroll only the study's own workspace. An automatic readiness check must
    // leave the study picker visible, and a closed study must stay closed.
    function revealStudyResult(opts) {
      if (!panel.open || !host.clientHeight || opts?.triggerSource === 'auto') return;
      const root = host.closest?.('.ws-phy-root');
      if (root?.clientHeight && root.scrollHeight > root.clientHeight) {
        const area = root.getBoundingClientRect(), pane = host.getBoundingClientRect();
        root.scrollTop += Math.min(pane.top - area.top, Math.max(0, pane.bottom - area.bottom));
      }
      const result = main.getBoundingClientRect();
      const top = result.top - host.getBoundingClientRect().top - host.clientTop;
      host.scrollTop += Math.min(top, Math.max(0, top + result.height - host.clientHeight));
    }
    const progress = panel.querySelector('.si-progress');
    EDS.annotateTerms?.(panel);
    EDS.bindResultHover(main);
    const statusEl = panel.querySelector('.si-study-status');
    const category = /** @type {HTMLSelectElement} */ (panel.querySelector('[data-rd="category"]'));
    const badge = panel.querySelector('.badge');
    const notify = action => window.EpTelemetry?.trackPrimaryAction('physics','si_'+action);
    const grid = (headers,rows) => '<table><thead><tr>'+headers.map(h=>'<th>'+esc(h)+'</th>').join('')+
      '</tr></thead><tbody>'+rows.map(r=>'<tr>'+r.map(v=>'<td>'+esc(v)+'</td>').join('')+'</tr>').join('')+'</tbody></table>';
    const plotWith = render => (x,lines,unit,xUnit,extra) => render(Object.assign({xValues:x,xScale:xUnit==='Hz'?'log':'linear',
      xFormat:xUnit==='Hz'?'freq':'num',xUnit,yUnit:unit,width:520,height:202,
      series:lines.map(([label,values],i)=>({id:'si'+i,label,values}))}, extra || {}));
    let serial = 0;
    let activeStudy = null;
    const xtalkBar = panel.querySelector('[data-study-bar="xtalk"]');
    const lossyInput = /** @type {HTMLInputElement} */ (xtalkBar.querySelector('[data-xt="lossy"]'));
    const tangentInput = /** @type {HTMLInputElement} */ (xtalkBar.querySelector('[data-xt="loss_tangent"]'));
    const syncLossOptions = () => {
      const xtalkLoss = (activeStudy === 'xtalk' || activeStudy === 'exposure') && lossyInput.checked;
      tangentInput.disabled = !xtalkLoss;
      const visible = activeStudy === 'channel' || activeStudy === 'netlist' || xtalkLoss;
      foilBar.style.display = visible ? 'flex' : 'none';
      return visible;
    };
    lossyInput.onchange = syncLossOptions;
    let activeSlot = null;
    let detailRequest = null;
    function stopStudy() {
      activeSlot?.controller?.abort();
      activeSlot = null;
      if (typeof ProgressiveRunner !== 'undefined') ProgressiveRunner.paint(progress, null);
    }
    function stopDetail() {
      detailRequest?.abort();
      detailRequest = null;
    }
    async function showLanePicker(r, plot, current, invalidate) {
      const rows = r.lanes;
      const failed = rows.filter(l => l.verdict === 'FAIL').length;
      const warn = rows.filter(l => l.verdict === 'WARN').length;
      const first = Math.max(0, rows.findIndex(l => l.verdict === (failed ? 'FAIL' : 'WARN')));
      const options = rows.map((l, i) => {
        const verdict = {FAIL:'未通过', WARN:'警告', PASS:'通过'}[l.verdict] || l.verdict;
        return '<option value="' + i + '">' + esc(l.nets.join(' / ') + ' · ' + verdict +
          ' · 眼高 ' + num(l.eye_height_mv ?? l.eye?.height_mv) + ' mV · 插损 ' + num(l.insertion_loss_db) + ' dB') + '</option>';
      });
      main.innerHTML = '<div class="si-lane-summary">共 ' + rows.length + ' 条信道 · ' +
        failed + ' 条未通过 · ' + warn + ' 条警告</div>' +
        '<label class="si-lane-summary">查看信道 <select class="dx-select" data-si-lane>' +
        options.join('') + '</select></label><div data-si-detail></div>' +
        (r.skipped || []).map(x => '<p class="si-skip-note">' +
          esc((x.nets || []).join(' / ') + ' ' + formatSiSkippedReason(x.reason)) + '</p>').join('') +
        '<div class="disclaimer">线性信道、CTLE/DFE 接收机统计眼图与估算预算，仅供预检。</div>';
      const select = /** @type {HTMLSelectElement} */ (main.querySelector('[data-si-lane]'));
      const detail = main.querySelector('[data-si-detail]');
      const recent = new Map();
      async function load() {
        stopDetail();
        const index = Number(select.value);
        const controller = new AbortController();
        detailRequest = controller;
        const valid = () => current() && detail.isConnected && detailRequest === controller;
        detail.innerHTML = '<div class="si-skip-note">正在读取信道曲线…</div>';
        try {
          let lane = r.lane_page_id ? recent.get(index) : rows[index];
          if (!lane) {
            const data = await bridgeRequest('/api/v1/results/page', 'POST', {
              board_token:token, kind:'channel', page_id:r.lane_page_id, index,
            }, {signal:controller.signal, timeoutMs:30000});
            if (!valid()) return;
            if (data.index !== index || data.page_id !== r.lane_page_id || !data.items) {
              throw new Error('信道记录已过期');
            }
            lane = data.items;
          }
          recent.delete(index);
          recent.set(index, lane);
          if (recent.size > 4) recent.delete(recent.keys().next().value);
          if (!valid()) return;
          // A fresh container isolates the previous plot's resize observer.
          updateChannelAutoProfileBadge(lane);
          detail.innerHTML = '<div class="si-lane-plots"></div>';
          GndCharts.mount(detail.firstElementChild, render => renderChannelLane(lane, plot(render), esc, num));
          EDS.annotateTerms?.(detail);
        } catch (err) {
          if (!valid()) return;
          if (controller.signal.aborted || err?.cancelled || err?.canceled || err?.name === 'AbortError') {
            detail.innerHTML = '';
            return;
          }
          const norm = typeof normalizeError === 'function'
            ? normalizeError(err, '读取信道详情失败')
            : {
                title: '读取信道详情失败',
                message: '无法读取信道曲线，请重试。',
                hints: [],
                detail: String((err && err.message) || err || ''),
                code: '',
                level: 'err',
              };
          if (norm && norm.code === 'CANCELLED') {
            detail.innerHTML = '';
            return;
          }
          const expired = err?.httpStatus === 404 || err?.httpStatus === 410 || /过期/.test(String(err?.message || ''));
          if (expired) invalidate();
          const retryLabel = expired ? '重新计算信道' : '重试读取信道';
          detail.innerHTML = EDS.ErrorState(norm, {
            compact: true,
            actions: [{ label: retryLabel, primary: true, dataAction: 'si-retry-lane' }],
          });
          const retryBtn = detail.querySelector('[data-error-action="si-retry-lane"]');
          if (retryBtn) {
            retryBtn.addEventListener('click', () => {
              if (expired) show('channel', { forceRefresh: true });
              else load();
            });
          }
        } finally {
          if (detailRequest === controller) detailRequest = null;
        }
      }
      select.value = String(first);
      select.onchange = load;
      await load();
    }
    const studyBtns = Array.from(/** @type {NodeListOf<HTMLButtonElement>} */ (panel.querySelectorAll('[data-study]')));
    function setActiveStudyBtn(action) {
      studyBtns.forEach((b) => {
        if (!b || !b.dataset) return;
        const isCur = b.dataset.study === action;
        if (b.classList && typeof b.classList.toggle === 'function') b.classList.toggle('btn-primary', isCur);
        if (typeof b.setAttribute === 'function') b.setAttribute('aria-pressed', String(isCur));
      });
      /** @type {NodeListOf<HTMLElement>} */ (panel.querySelectorAll('[data-study-bar]')).forEach((bar) => {
        if (bar && bar.style && bar.dataset) {
          bar.style.display = bar.dataset.studyBar === (action==='exposure'?'xtalk':action) ? 'flex' : 'none';
        }
      });
    }
    async function applySuggestedAutofill(suggestions) {
      if (!state.boardToken || !Array.isArray(suggestions) || !suggestions.length) return;
      const base = JSON.parse(JSON.stringify(state.intentData || { schema_version: '0.2', rails: [], devices: [], models: {} }));
      base.rails = Array.isArray(base.rails) ? base.rails : [];
      base.devices = Array.isArray(base.devices) ? base.devices : [];
      base.models = base.models && typeof base.models === 'object' ? base.models : {};
      base.models.capacitors = base.models.capacitors && typeof base.models.capacitors === 'object' ? base.models.capacitors : {};
      let applied = 0;
      const powerFields = new Set(['nominal_voltage_v', 'max_current_a', 'supply_limit_a', 'source_refs', 'load_refs']);
      for (const s of suggestions) {
        if (!s || !s.field || s.value == null || s.value === '') continue;
        const cat = String(s.category || '').toLowerCase();
        const target = String(s.target || '').trim();
        const field = String(s.field || '').trim();
        // IMPORTANT: Check capacitor rated_voltage_v BEFORE power category (readiness emits cap ratings under category='power').
        if (field === 'rated_voltage_v' || field === 'rated_v' || cat === 'capacitor') {
          if (!target) continue;
          const cap = base.models.capacitors[target] || (base.models.capacitors[target] = {});
          if (cap.confirmed === true && cap.rated_v != null) continue;
          const rv = Number(s.value);
          if (Number.isFinite(rv) && rv > 0) {
            cap.rated_v = rv;
            applied += 1;
          }
        } else if (field === 'stackup_preset' || cat === 'stackup') {
          if (!base.stackup_preset && field === 'stackup_preset') {
            base.stackup_preset = String(s.value);
            applied += 1;
          }
        } else if (field === 'target_zdiff_ohm' || field === 'target_z0_ohm' || field === 'target_ohm' || cat === 'impedance') {
          if (!target) continue;
          const numVal = Number(s.value);
          if (!Number.isFinite(numVal) || numVal <= 0) continue;
          base.analysis = base.analysis && typeof base.analysis === 'object' ? base.analysis : {};
          base.analysis.impedance_targets = base.analysis.impedance_targets && typeof base.analysis.impedance_targets === 'object'
            ? base.analysis.impedance_targets : {};
          const curTgt = base.analysis.impedance_targets[target] || {};
          if (curTgt.confirmed === true && curTgt[field] != null) continue;
          base.analysis.impedance_targets[target] = Object.assign({}, curTgt, {
            [field]: numVal,
            source: s.source || 'interface_profile',
            basis: s.basis || '',
            confirmed: false,
          });
          applied += 1;
        } else if (field === 'interface_profile' || cat === 'channel') {
          if (!target) continue;
          base.analysis = base.analysis && typeof base.analysis === 'object' ? base.analysis : {};
          base.analysis.interface_profiles = base.analysis.interface_profiles && typeof base.analysis.interface_profiles === 'object'
            ? base.analysis.interface_profiles : {};
          if (!base.analysis.interface_profiles[target]) {
            base.analysis.interface_profiles[target] = String(s.value);
            applied += 1;
          }
        } else if (powerFields.has(field) || cat === 'power') {
          if (!target || !powerFields.has(field)) continue;
          let rail = base.rails.find((r) => r && r.net === target);
          if (!rail) {
            rail = { net: target, confirmed: false };
            base.rails.push(rail);
          }
          if (rail.confirmed === true && rail[field] != null && rail[field] !== '') continue;
          rail[field] = s.value;
          rail.confirmed = false;
          applied += 1;
        }
      }
      if (!applied) {
        showBanner('所有可补齐项均已存在或已确认，无需覆盖。', 'info');
        return;
      }
      try {
        const body = { board_token: state.boardToken, intent: base, save_to_disk: false };
        const resp = await bridgeRequest('/api/v1/intent', 'POST', body, { timeoutMs: 15000 });
        if (resp && resp.intent) state.intentData = resp.intent;
        else state.intentData = base;
        state.intentDirty = true;
        if (typeof renderIntentDrawer === 'function') renderIntentDrawer();
        if (typeof syncRailProvenanceChips === 'function') syncRailProvenanceChips();
        if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
          EpConfigBus.emitChange(['power_intent'], { source: 'readiness_autofill' });
        }
        showBanner('已补齐 ' + applied + ' 项草稿，核对后再保存。', 'ok');
        if (activeStudy === 'readiness') show('readiness', { forceRefresh: true });
      } catch (err) {
        showErrorBanner(err, '补齐参数失败');
      }
    }
    function findSuggestionForReadinessItem(it, suggestions) {
      if (!it || !Array.isArray(suggestions) || !suggestions.length) return null;
      const subj = String(it.subject || '').trim();
      const miss = String(it.missing || '').trim();
      const aliasMap = {
        target_ohm: ['target_ohm', 'target_zdiff_ohm', 'target_z0_ohm'],
        permittivity: ['stackup_preset', 'permittivity'],
        loss_tangent: ['stackup_preset', 'loss_tangent'],
        thickness_m: ['stackup_preset', 'thickness_m'],
        rated_voltage_v: ['rated_voltage_v', 'rated_v'],
        interface_profile: ['interface_profile'],
      };
      const fields = aliasMap[miss] || [miss];
      const exact = suggestions.find((s) => s && String(s.target || '').trim() === subj && fields.includes(String(s.field || '').trim()));
      if (exact) return exact;
      if (['permittivity', 'loss_tangent', 'thickness_m'].includes(miss)) {
        const stk = suggestions.find((s) => s && (String(s.field || '').trim() === 'stackup_preset' || String(s.category || '').toLowerCase() === 'stackup'));
        if (stk) return stk;
      }
      return null;
    }
    async function dismissReadinessItem(itemKey) {
      if (!state.boardToken || !itemKey) return;
      const base = typeof buildIntentPayloadForSave === 'function'
        ? buildIntentPayloadForSave()
        : JSON.parse(JSON.stringify(state.intentData || { schema_version: '0.2' }));
      const previous = Array.isArray(base.dismissed_items)
        ? Object.fromEntries(base.dismissed_items.map(id => [id, '已豁免']))
        : base.dismissed_items;
      base.dismissed_items = { ...previous, [itemKey]: '用户已在准备度检查中豁免该推断项' };
      try {
        const body = { board_token: state.boardToken, intent: base, save_to_disk: true };
        const pathInput = $('intentPathInput') ? $('intentPathInput').value.trim() : '';
        if (pathInput) body.intent_path = pathInput;
        const resp = await bridgeRequest('/api/v1/intent', 'POST', body, { timeoutMs: 15000 });
        if (resp && resp.intent) state.intentData = resp.intent;
        if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
          EpConfigBus.emitChange(['power_intent'], { source: 'readiness_dismiss' });
        }
        if (activeStudy === 'readiness') show('readiness', { forceRefresh: true });
      } catch (err) {
        showErrorBanner(err, '豁免推断项失败');
      }
    }
    async function show(action, opts) {
      stopDetail();
      const current = ++serial;
      const isCurrent = () => current === serial && token === state.boardToken && panel.isConnected;
      const studyLabels = {
        readiness: '专项研究就绪检查',
        fabband: '制程阻抗公差带扫描',
        channel: '高速信道眼图与均衡求解',
        xtalk: '相邻走线串扰扫描',
        exposure: '干扰源与邻线扫描',
        hazards: '全板铜区与器件通道',
        pdntarget: '去耦目标阻抗扫描',
        netlist: '高速信道网表提取',
      };
      const perfGuard = typeof PerformanceGuard !== 'undefined' && PerformanceGuard ? PerformanceGuard : null;
      const guard = perfGuard ? await perfGuard.confirmBeforeSolve({
        taskLabel: studyLabels[action] || ('板级专项研究 (' + action + ')'),
        triggerSource: (opts && opts.triggerSource) || 'manual',
        onResume: () => isCurrent() && show(action, { ...opts, triggerSource: 'manual' }),
      }) : { allowed: true, performanceMode: false };
      if (!guard.allowed || !isCurrent()) return;
      activeStudy = action;
      setActiveStudyBtn(action);
      eqBar.classList.toggle('show', action === 'channel');
      const usesFoil = syncLossOptions();
      /** @type {{spectrum:boolean, roughness?:string, roughness_model?:string, rq_um?:number, nets?:string[]}} */
      let config;
      /** @type {HTMLInputElement | null} */
      let invalidInput = null;
      try {
        if (['xtalk','exposure','pdntarget','channel','netlist','fabband'].includes(action)) {
          const bar = action === 'channel' ? eqBar : action === 'exposure' ? xtalkBar :
            panel.querySelector('[data-study-bar="' + action + '"]');
          const invalid = /** @type {HTMLInputElement | null} */ (bar.querySelector('input[type="number"]:invalid'));
          if (invalid?.validity && !invalid.validity.valid) {
            invalidInput = invalid;
            const details = invalid.closest('details');
            if (details) details.open = true;
            invalid.reportValidity();
            throw Error((invalid.closest('label')?.textContent?.trim() || '参数') + '：' + invalid.validationMessage);
          }
        }
        config = Object.assign({spectrum:false}, readStudyBarConfig(action));
      } catch (error) {
        stopStudy();
        statusEl.textContent = '参数检查未通过';
        const norm = typeof normalizeError === 'function'
          ? normalizeError(error, '参数检查未通过')
          : {
              title: '参数检查未通过',
              message: '请检查并修正无效的参数输入。',
              hints: [],
              detail: String((error && error.message) || error || ''),
              code: '',
              level: 'warn',
            };
        main.innerHTML = EDS.ErrorState(norm, {
          compact: true,
          actions: [{ label: '定位并修改参数', primary: true, dataAction: 'si-fix-input' }],
        });
        const fixBtn = main.querySelector('[data-error-action="si-fix-input"]');
        if (fixBtn) {
          fixBtn.addEventListener('click', () => {
            const targetBar = action === 'channel' ? eqBar : action === 'exposure' ? xtalkBar :
              panel.querySelector('[data-study-bar="' + action + '"]');
            const targetInput = invalidInput ||
              /** @type {HTMLInputElement | null} */ (targetBar?.querySelector('input:invalid, input[type="number"], select'));
            if (targetInput) {
              const det = targetInput.closest('details');
              if (det) det.open = true;
              targetInput.focus();
              if (typeof targetInput.select === 'function') targetInput.select();
            }
          });
        }
        return;
      }
      if (!tangentInput.disabled && !tangentInput.reportValidity()) {
        statusEl.textContent = '请填写 0 到 0.12 之间的损耗角正切，或留空沿用叠层。';
        return;
      }
      if (usesFoil) {
        if (!rqInput.reportValidity()) {
          statusEl.textContent = '请填写有效的铜箔均方根粗糙度 Rq (µm)。';
          return;
        }
        if (foilSel.value !== 'rtf') config.roughness = foilSel.value;
        config.roughness_model = lawSel.value;
        if (!rqInput.disabled && rqInput.value !== '') config.rq_um = rqInput.valueAsNumber;
      }
      if (picker.value !== '' && !['readiness','pdntarget','hazards'].includes(action)) {
        config.nets = groups[Number(picker.value)];
      }
      if (action==='channel') Object.assign(config, readChannelEqConfig());
      const domain = ['readiness','hazards'].includes(action)?'board':action==='pdntarget'?'power':'signal';
      notify(action);
      Object.assign(main, { _mcOnRerender: null });
      statusEl.textContent = '';
      try {
        const baseReqBody = {board_token:token,config};
        if (action === 'channel') baseReqBody.lazy_lanes = true;
        const reqBody = perfGuard ? perfGuard.applyPayload(baseReqBody, guard) : baseReqBody;
        const reqOpts = perfGuard ? perfGuard.mergeRequestOptions({timeoutMs:120000}, guard) : {timeoutMs:120000};
        const force = Boolean(opts?.forceRefresh);
        const cacheable = action !== 'netlist' && !state.boardDirty && typeof cacheGet === 'function';
        const key = (state.geometryHash || token) + '|study|' + action + '|' + JSON.stringify(reqBody);
        // Store the pending request in the existing board LRU. Clearing or
        // evicting a slot also prevents a late response from repopulating it.
        let slot = cacheable && !force ? cacheGet(key)?.data : null;
        if (slot?.controller?.signal.aborted) slot = null;
        if (activeSlot && activeSlot !== slot) stopStudy();
        const localHit = Boolean(slot?.result);
        if (!slot?.result && !slot?.pending) {
          slot = {};
          if (cacheable) cachePut(key, slot);
          if (force) reqBody.force_refresh = true;
          const finish = perfGuard ? perfGuard.beginPerfTask(guard) : () => {};
          const endpoint = '/api/v1/'+domain+'/'+action;
          const useJob = action !== 'readiness' && typeof ProgressiveRunner !== 'undefined';
          if (useJob) {
            slot.controller = new AbortController();
            activeSlot = slot;
          }
          const request = useJob ? ProgressiveRunner.run({
            endpoint, payload:reqBody, guard, timeoutMs:reqOpts.timeoutMs, signal:slot.controller.signal,
            onProgress: p => slot.paint?.(p),
          }) : bridgeRequest(endpoint, 'POST', reqBody, reqOpts);
          slot.pending = request
            .then(result => {
              if (result.ok === false) throw new Error(result.message || '未获得检查结果');
              slot.result = result;
              return result;
            })
            .catch(err => {
              if (cacheable && state.analysisCache.get(key)?.data === slot) state.analysisCache.delete(key);
              throw err;
            })
            .finally(() => {
              delete slot.pending;
              delete slot.controller;
              delete slot.paint;
              finish();
            });
        }
        if (slot.controller) {
          activeSlot = slot;
          slot.paint = p => {
            if (token !== state.boardToken || !panel.isConnected) {
              slot.controller?.abort();
              return;
            }
            if (activeSlot === slot) ProgressiveRunner.paint(progress, p, {
              onCancel: () => slot.controller?.abort(),
            });
          };
        }
        if (!localHit) main.textContent = guard.performanceMode ? '性能模式 · 正在计算…' : '正在计算…';
        const r = slot.result || await slot.pending;
        if (!isCurrent()) return;
        statusEl.textContent = localHit ? '面板缓存命中' : r.cache?.hit ? '服务缓存命中' : '';
        if (action==='readiness') {
          badge.textContent = r.missing_count ? '待补 '+r.missing_count+' 项' : '输入齐备';
          const reasons = {nominal_voltage_v:'额定电压',max_current_a:'最大电流',source_refs:'供电端',
            load_refs:'负载端',loss_tangent:'损耗角正切',permittivity:'介电常数',thickness_m:'介质厚度',
            rated_voltage_v:'电容耐压',target_ohm:'目标阻抗',interface_profile:'接口类型'};
          const suggestions = Array.isArray(r.suggested_autofill) ? r.suggested_autofill : [];
          const autofillBarHtml = suggestions.length
            ? '<div class="ep-autofill-bar" style="margin-bottom:6px;">' +
                '<span class="cell-sub">依据器件手册与功率树推断，保留已确认配置</span>' +
                '<button type="button" class="btn btn-xs btn-primary" data-rd-autofill="1">补齐 ' + suggestions.length + ' 项</button>' +
              '</div>'
            : '';
          if (r.ready && !suggestions.length) {
            main.innerHTML = '未发现缺失项。';
          } else {
            const items = (Array.isArray(r.items) ? r.items : []).filter(it =>
              !category.value || category.value === 'all' ||
              category.value === (it.missing === 'rated_voltage_v' ? 'capacitor' : it.category));
            if (!items.length && !suggestions.length) {
              main.textContent = '该类别没有待补参数。';
              return;
            }
            main.innerHTML = autofillBarHtml + (items.length
              ? '<table class="si-readiness-table"><thead><tr><th>对象</th><th>待补参数</th><th>智能建议</th><th>操作</th></tr></thead><tbody>' +
                items.map((it, idx) => {
                  const missKey = String(it.missing || '');
                  const dismissKey = it.id || it.dismiss_key;
                  const isImpFix = missKey === 'target_ohm' || missKey === 'interface_profile';
                  const targetNode = isImpFix ? 'impedance' : 'pi_intent_full';
                  const intentSubTab = missKey === 'rated_voltage_v' || it.category === 'capacitor'
                    ? 'caps'
                    : (it.category === 'regulator'
                      ? 'regulators'
                      : (it.category === 'load'
                        ? 'loads'
                        : (it.category === 'device' || missKey === 'dissipation_w' || missKey === 'theta_ja_c_per_w'
                          ? 'devices'
                          : 'rails')));
                  const sug = findSuggestionForReadinessItem(it, suggestions);
                  const sugHtml = sug
                    ? '<span class="mono">' + esc(String(sug.value)) + '</span>' +
                      (typeof EpProvenance !== 'undefined' && EpProvenance ? EpProvenance.pillHtml(sug) : '')
                    : '<span class="cell-sub">—</span>';
                  return '<tr data-params="' + esc((it.source === 'estimate' ? '推断项' : '板级参数') + ' · ' + missKey) + '">' +
                    '<td class="mono">' + esc(it.subject || '') + '</td>' +
                    '<td>' + esc(reasons[missKey] || missKey) + '</td>' +
                    '<td>' + sugHtml + '</td>' +
                    '<td style="white-space:nowrap;">' +
                      '<button type="button" class="btn btn-xs" data-rd-fix="' + esc(targetNode) + '" data-rd-subtab="' + esc(intentSubTab) + '">去补齐</button> ' +
                      (it.dismissible && dismissKey ? '<button type="button" class="btn btn-xs btn-ghost" data-rd-dismiss="' + esc(dismissKey) + '" data-rd-idx="' + idx + '">豁免推断项</button>' : '') +
                    '</td>' +
                  '</tr>';
                }).join('') +
                '</tbody></table>'
              : '<div class="cell-sub">该类别无硬性缺失项。</div>');
            const afBtn = /** @type {HTMLButtonElement} */ (main.querySelector('[data-rd-autofill]'));
            if (afBtn) afBtn.onclick = () => applySuggestedAutofill(suggestions);
            /** @type {NodeListOf<HTMLButtonElement>} */ (main.querySelectorAll('[data-rd-fix]')).forEach((btn) => {
              btn.onclick = () => {
                const node = btn.getAttribute('data-rd-fix') || 'pi_intent_full';
                const subTab = btn.getAttribute('data-rd-subtab') || 'rails';
                if (node === 'pi_intent_full' || node.startsWith('pi_')) {
                  if (typeof openIntentDrawer === 'function') {
                    openIntentDrawer({ fullSheet: true, subTab, returnFocus: btn });
                  } else if ($('btnIntentToggle') && !state.intentOpen) {
                    $('btnIntentToggle').click();
                  }
                  return;
                }
                if (typeof openDesignRulesModal === 'function') {
                  openDesignRulesModal(node, { returnFocus: btn });
                }
              };
            });
            /** @type {NodeListOf<HTMLButtonElement>} */ (main.querySelectorAll('[data-rd-dismiss]')).forEach((btn) => {
              btn.onclick = () => dismissReadinessItem(btn.getAttribute('data-rd-dismiss'));
            });
          }
        } else if (action==='fabband') {
          if (r.detected_preset || r.stackup_preset || (Array.isArray(r.stackups) && r.stackups.length)) {
            populateFabStackupPresets(r.detected_preset || r.stackup_preset || '', { stackups: r.stackups });
          }
          const rows = [...(r.single_ended||[]),...(r.diff_pairs||[])].filter(c=>c.fab_band);
          const status = {inside:'带内',band_leaves:'公差越界',nominal_outside:'标称越界'};
          main.innerHTML = '<label>制程合成 <select><option value="wc">最坏情况</option><option value="rss">均方根</option></select></label><div></div>'+
            '<details><summary>兼容叠层对比</summary>'+grid(['叠层','标称阻抗 Ω'],
              r.stackups.map(s=>[s.preset,Object.entries(s.checks).map(([n,c])=>n+' '+num(c.nominal_ohm)).join(' · ')]))+'</details>';
          const mode = main.querySelector('select');
          const renderBand = () => {
            notify('band');
            main.querySelector('div').innerHTML = grid(['网络','标称 Ω','范围 Ω','判定'],rows.map(c=>{
              const b=c.fab_band;
              return [c.net||c.pair_name,num(b.nominal_ohm),b[mode.value+'_range'].map(num).join(' – '),
                status[mode.value==='wc'?b.status:b.rss_status]];
            }));
          };
          mode.onchange = renderBand;
          renderBand();
          if (r.note) {
            const note=document.createElement('p');
            note.textContent=r.note;
            main.appendChild(note);
          }
          if (r.section) drawSection(main,r.section,notify);
        } else if (action==='channel') {
          const lanes = Array.isArray(r.lanes) ? r.lanes : [];
          if (lanes.length) updateChannelAutoProfileBadge(lanes[0]);
          if (lanes.length > 1) {
            await showLanePicker(r, plotWith, isCurrent, () => {
              if (state.analysisCache?.get(key)?.data === slot) state.analysisCache.delete(key);
            });
            if (isCurrent()) revealStudyResult(opts);
            return;
          }
          const skipped = Array.isArray(r.skipped) ? r.skipped : [];
          GndCharts.mount(main, render => lanes.map(l => renderChannelLane(l, plotWith(render), esc, num)).join('') +
            skipped.map(x=>'<p class="si-skip-note">'+esc((Array.isArray(x.nets) && x.nets.length ? x.nets.join(' / ') + '：' : '') + formatSiSkippedReason(x.reason))+'</p>').join('') +
            '<div class="disclaimer">线性信道、CTLE/DFE 接收机统计眼图与估算预算，仅供预检。</div>');
        } else if (action==='hazards') {
          const kinds={neck:'铜颈',thin_extension:'狭长残铜',unanchored:'未找到焊盘或过孔连接'};
          const links={parallel_path:'内外并联',same_net_path:'同网铜连接，内部待核',
            internal_net_conflict:'内部通路与网络冲突',unresolved:'焊盘未确认',no_copper_path_found:'未追踪到铜路径'};
          const rows=[...r.findings,...r.links];
          main.innerHTML='<h4>全板铜区 · '+num(r.width_mm)+' mm 筛查宽度</h4>'+
            (r.findings.length?grid(['网络','层','类型','宽 mm / 面积 mm²','附近对象'],
              r.findings.map(t=>[t.net,t.layer,kinds[t.kind]||t.kind,t.width_mm!=null?num(t.width_mm)+' mm':num(t.area_mm2)+' mm²',
                t.nearby.map(n=>n.net+' ('+n.id+')').join(' · ')])):'未发现匹配的铜区风险。')+
            '<h4>器件通道</h4>'+(r.links.length?grid(['器件','引脚','网络','铜路径 mm','状态'],
              r.links.map(t=>[t.ref,t.pins.join(' ↔ '),(t.nets||[]).join(' / '),t.copper_mm==null?'—':num(t.copper_mm),links[t.status]||t.status])):'没有可核对的器件通道。')+
            '<p>'+esc(r.scope_note)+' 另有 '+esc(r.omitted+r.links_omitted)+' 项未显示。</p>';
          /** @type {NodeListOf<HTMLTableRowElement>} */ (main.querySelectorAll('tbody tr')).forEach((tr,i)=>{
            const t=rows[i];
            if(!t?.xy_mm) return;
            tr.className='row-clickable'; tr.tabIndex=0;
            tr.onclick=()=>{
              notify('locate');
              if (typeof InspectableItems !== 'undefined' && InspectableItems &&
                  typeof InspectableController !== 'undefined' && InspectableController) {
                InspectableController.preview(InspectableItems.from('si_hazard', t, { index: i }));
              } else {
                locateTarget({x_mm:t.xy_mm[0],y_mm:t.xy_mm[1]},
                  {mode:'internal',net:t.net||t.nets?.[0],layer:t.layer,label:t.ref||t.net});
              }
            };
            tr.onkeydown=e=>{if(e.key==='Enter') tr.click();};
          });
        } else if (action==='xtalk'||action==='exposure') {
          const near=r.proximity||[];
          const vAggPill = (r.v_aggressor_source && typeof EpProvenance !== 'undefined' && EpProvenance)
            ? (' · 干扰摆幅 ' + (r.v_aggressor_v != null ? num(r.v_aggressor_v) + ' V' : '') + EpProvenance.pillHtml({ source: r.v_aggressor_source, basis: r.v_aggressor_basis || '' }))
            : '';
          main.innerHTML = '<p>耦合段 '+esc(r.count)+' · 告警 '+esc(r.warning_count||0)+' · 未列出 '+esc(r.omitted||0)+vAggPill+'</p>'+
            (r.count ? grid(['受扰线','干扰线','近端 %','远端 %','并行 mm','间距 mm','边沿 ps','近端 mV'],
            r.segments.map(t=>[t.victim,t.aggressor,num(t.next_pct),num(t.fext_pct),num(t.length_mm),t.gap_mm==null?'—':num(t.gap_mm),
              (t.rise_ps??'—')+(t.edge_source==='fallback'?' 默认':''),t.next_mv==null?'—':num(t.next_mv)])) : '未找到符合平行耦合模型的走线段。')+
            (action==='exposure'?'<h4>时钟与开关节点附近</h4><p>'+esc((r.devices||[]).map(d=>d.ref+' '+d.nets.join('/')).join(' · '))+'</p>'+
              (near.length?grid(['源网络','相邻网络','源层','邻层','投影净距 mm'],near.map(t=>[t.source,t.neighbor,t.layer,t.other_layer,num(t.projected_gap_mm)])):'未找到邻近走线。')+
              '<p>'+esc(r.scope_note)+' 另有 '+esc(r.proximity_omitted)+' 项未显示。</p>':'');
          /** @type {NodeListOf<HTMLTableRowElement>} */ (main.querySelectorAll('tbody tr')).forEach((tr,i)=>{
            const p=near[i-r.segments.length];
            const t=r.segments[i]||(p&&{start_mm:p.xy_mm,victim:p.neighbor,layer:p.other_layer});
            if (!t) return;
            tr.className='row-clickable';
            tr.tabIndex=0;
            tr.onclick=()=>{
              notify('locate');
              if (typeof InspectableItems !== 'undefined' && InspectableItems &&
                  typeof InspectableController !== 'undefined' && InspectableController) {
                InspectableController.preview(InspectableItems.from('si_crosstalk', t, { index: i }));
              } else {
                locateTarget({x_mm:t.start_mm[0],y_mm:t.start_mm[1]},
                  {mode:'internal',net:t.victim,layer:t.layer,label:'串扰 '+t.victim});
              }
            };
            tr.onkeydown=e=>{ if(e.key==='Enter') tr.click(); };
          });
        } else if (action==='pdntarget') {
          GndCharts.mount(main, render => r.ics.map(ic=>'<h4>'+esc(ic.net+' / '+ic.refdes)+' · 峰值比 '+num(ic.worst_ratio)+'</h4>'+
            plotWith(render)(ic.frequency_hz,[['负载端',EDS.scaleSeries(ic.z_ohm,1000)],['目标',EDS.scaleSeries(ic.target_ohm,1000)]],'mΩ','Hz')+
            grid(['去耦','有效 nF','回路电感'],ic.capacitors.map(c=>[c.refdes,num(c.capacitance_nf),EDS.inductance(c.total_loop_nh)]))).join('') ||
            '请先补充电源电压、负载位号与阶跃电流。');
        } else {
          const bytes=Uint8Array.from(atob(r.zip_base64),c=>c.charCodeAt(0));
          const link=document.createElement('a');
          link.href=URL.createObjectURL(new Blob([bytes],{type:'application/zip'}));
          link.download='channels.zip';
          link.click();
          setTimeout(()=>URL.revokeObjectURL(link.href),1500);
          const warnHtml = renderSiWarningsBlock(r.warnings, esc);
          const reference = Number.isFinite(r.reference_impedance_ohm)
            ? '<p data-si-reference>本次导出端口参考阻抗 '+esc(r.reference_impedance_ohm)+' Ω</p>' : '';
          main.innerHTML = warnHtml + reference + grid(['网络','回算偏差 dB','预算'],r.fidelity.map(m=>[m.nets.join(' / '),
            num(m.max_error_db),m.within_budget?'通过':'超出']));
        }
        EDS.annotateTerms?.(main);
        revealStudyResult(opts);
      } catch (err) {
        if (isCurrent()) {
          if (err?.cancelled || err?.canceled || err?.name === 'AbortError') {
            main.textContent = '已取消' + labels[action] + '。';
            return;
          }
          const norm = typeof normalizeError === 'function'
            ? normalizeError(err, (labels[action] || '专项研究') + '失败')
            : {
                title: (labels[action] || '专项研究') + '失败',
                message: '计算未能完成，请重试。',
                hints: [],
                detail: String((err && err.message) || err || ''),
                code: '',
                level: 'err',
              };
          if (norm && norm.code === 'CANCELLED') {
            main.textContent = '已取消' + labels[action] + '。';
            return;
          }
          main.innerHTML = EDS.ErrorState(norm, {
            compact: true,
            actions: [{ label: '重试' + (labels[action] || '检查'), primary: true, dataAction: 'si-retry-study' }],
          });
          const retryBtn = main.querySelector('[data-error-action="si-retry-study"]');
          if (retryBtn) {
            retryBtn.addEventListener('click', () => show(action, { forceRefresh: true }));
          }
        }
      } finally {
        if (isCurrent()) stopStudy();
      }
    }
    studyBtns.forEach(b=>{ b.onclick=()=>show(b.dataset.study); });
    /** @type {NodeListOf<HTMLButtonElement>} */ (panel.querySelectorAll('[data-bar-run]')).forEach((b) => {
      if (b && b.dataset && b.dataset.barRun) b.onclick = () => show(
        b.dataset.barRun==='xtalk' && activeStudy==='exposure' ? 'exposure' : b.dataset.barRun,
        { forceRefresh: true });
    });
    category.onchange = () => show('readiness');
    eqRunBtn.onclick = () => show('channel', { forceRefresh: true });
    panel.ontoggle=()=>{ if (panel.open && !serial) show('readiness', { triggerSource: 'auto' }); };
    picker.onchange=()=>{
      labelPicker();
      // Changing the signal selection must never start a solve or a download.
      if (activeStudy === 'readiness' || activeStudy === 'pdntarget') return;
      serial++;
      stopDetail();
      stopStudy();
      statusEl.textContent = '';
      main.textContent = '网络已切换，请点击检查项开始计算。';
    };
  }

  function drawSection(main,section,notify) {
    const f=section.fields;
    const box=document.createElement('div');
    box.className='si-section';
    box.innerHTML='<label>截面场 <select><option value="phi_v">电势 V</option><option value="e_v_m">电场 V/m</option>'+
      '<option value="h_a_m">磁场 A/m</option><option value="sheet_j_a_m">表面电流 A/m</option>'+
      '<option value="poynting_w_m2">功率密度 W/m²</option></select></label> <output></output>'+
      '<canvas width="680" height="280" aria-label="走线横截面分布"></canvas>';
    main.appendChild(box);
    const picker=box.querySelector('select'), canvas=box.querySelector('canvas');
    const ctx=canvas.getContext('2d');
    const renderField=()=>{
      notify('field');
      const values=f[picker.value];
      const peak=Math.max(...values.map(row=>Math.max(...row)));
      const map=(a,n)=>a.map(v=>n*(v-a[0])/(a[a.length-1]-a[0]));
      const xs=map(f.x_mm,canvas.width), zs=map(f.z_mm,canvas.height);
      for(let j=0;j<zs.length-1;j++) for(let i=0;i<xs.length-1;i++) {
        const t=Math.sqrt(Math.max(0,values[j][i])/(peak||1));
        ctx.fillStyle='hsl('+(223-200*t)+' 78% '+(20+41*t)+'%)';
        ctx.fillRect(xs[i],canvas.height-zs[j+1],xs[i+1]-xs[i]+1,zs[j+1]-zs[j]+1);
      }
      const output = box.querySelector('output');
      const units = {phi_v:'V', e_v_m:'V/m', h_a_m:'A/m', sheet_j_a_m:'A/m', poynting_w_m2:'W/m²'};
      const unit = units[picker.value];
      const summary = section.net+' · '+section.backend.toUpperCase()+' · 峰值 '+peak.toPrecision(4)+' '+unit;
      output.textContent = summary;
      canvas.onpointermove = e => {
        const rect = canvas.getBoundingClientRect();
        const cell = (axis, v) => {
          const end = axis.findIndex(n => n > v);
          return end < 0 ? axis.length - 2 : Math.max(0, end - 1);
        };
        const i = cell(xs, (e.clientX-rect.left)*canvas.width/rect.width);
        const j = cell(zs, (rect.bottom-e.clientY)*canvas.height/rect.height);
        output.textContent = summary + ' · X ' + fmtNum(f.x_mm[i], 3) + ' mm · Z ' + fmtNum(f.z_mm[j], 3) +
          ' mm · ' + Number(values[j][i]).toPrecision(4) + ' ' + unit;
      };
      canvas.onpointerleave = () => { output.textContent = summary; };
      window.EpWatermark?.applyToCanvas(canvas);
    };
    picker.onchange=renderField;
    renderField();
  }
