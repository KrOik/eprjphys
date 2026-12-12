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

  const LOW_SPEED_NET_RE = /(?:^|[_-])(?:SWCLK|SWDIO|SWO|JTAG|TMS|TCK|TDI|TDO|RENUM|RENUMN|RST|NRST|RESET|LED|KEY|BTN|BOOT|I2C|SCL|SDA|UART|TXD|RXD)(?:$|[_-\d])/i;

  function isLowSpeedReferenceSe(r) {
    const net = String((r && r.net) || '').trim();
    if (!net) return false;
    return LOW_SPEED_NET_RE.test(net);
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
    if (!chk || total === 0) {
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
    return (n > 0 ? '+' : '') + n.toFixed(1) + '%';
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
      return '<span class="badge info" title="低速控制/调试信号，50 Ω 仅供参考，通常无需按高速阻抗改线">参考</span>';
    }
    return '<span class="badge err">超标</span>';
  }

  function renderImpedanceTab(body) {
    const chk = getImpedanceChecks();
    if (!chk || (chk.se.length === 0 && chk.dp.length === 0)) {
      if (collectParseWarnings().some(isNetlistWarning) || isNetlistWarning(chk?.raw?.note)) {
        body.innerHTML = '<div class="empty">当前 PCB 有较多走线未分配网络名，无法按名称识别这些走线中的高速线与差分对。' +
          '请在嘉立创 EDA 执行「设计 → 从原理图更新 PCB」，或为目标走线指定网络名后再检查。' +
          '已命名的电源网络仍可检查压降与温升。</div>';
        return;
      }
      const note = chk && chk.raw && (chk.raw.note || chk.raw.message)
        ? '<div class="cell-sub">' + escapeHtml(chk.raw.note || chk.raw.message) + '</div>'
        : '';
      body.innerHTML =
        '<div class="empty">当前板卡未识别到需要做阻抗控制的高速单端网络或差分对' +
        '（网络名需包含 CLK / USB_DP/DM / *_P/_N 等高速或差分标识，并在叠层中提供介质参数）。' +
        note + '</div>';
      return;
    }

    const allSeRows = chk.se;
    const allDpRows = chk.dp;
    const seRows = state.hidePassed ? allSeRows.filter((r) => !impedanceRowPassed(r)) : allSeRows;
    const dpRows = state.hidePassed ? allDpRows.filter((r) => !impedanceRowPassed(r)) : allDpRows;
    const seHardFail = allSeRows.filter((r) => !impedanceRowPassed(r) && !isLowSpeedReferenceSe(r)).length;
    const dpFail = allDpRows.filter((r) => !impedanceRowPassed(r)).length;
    const hiddenImp = (allSeRows.length - seRows.length) + (allDpRows.length - dpRows.length);
    const metaBar =
      '<div class="list-meta-bar"><span>单端 ' + allSeRows.length + ' 项' + (seHardFail > 0 ? '（' + seHardFail + ' 项高速超标）' : '（高速项正常）') +
      ' · 差分对 ' + (allDpRows.length - dpFail) + '/' + allDpRows.length + ' 通过' +
      (hiddenImp > 0 ? ' · 已隐藏 ' + hiddenImp + ' 项通过项' : '') +
      '（低速调试/控制线标「参考」为非强制；点击「定位」聚焦最差点）</span></div>';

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
          return '<tr class="row-clickable' + activeCls + '" data-kind="se" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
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
            '<td><button class="btn btn-xs loc-imp" data-kind="se" data-idx="' + i + '" type="button">定位</button></td>' +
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
          return '<tr class="row-clickable' + activeCls + '" data-kind="dp" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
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
            (maxSkew != null ? ' ≤ ' + fmtNum(maxSkew, 1) + ' ps' : '') + '</div></td>' +
            '<td>' + (r.note || r.explanation ? '<div class="cell-sub">' + escapeHtml(r.note || r.explanation) + '</div>' : '') +
            (r.fix_suggestion ? '<div class="cell-fix">建议：' + escapeHtml(r.fix_suggestion) + '</div>' : '') + '</td>' +
            '<td><button class="btn btn-xs loc-imp" data-kind="dp" data-idx="' + i + '" type="button">定位</button></td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

    body.innerHTML =
      metaBar + seHtml + dpHtml +
      '<div class="disclaimer">阻抗为二维闭式截面估算（微带线 / 带状线 / 共面波导），用于布线前快速预检；签核请使用专业 2D/3D 场求解器。</div>';

    const locateImpedanceRow = (kind, idx, targetId) => {
      const isDp = kind === 'dp';
      const r = (isDp ? dpRows : seRows)[idx];
      if (!r) return;
      const wp = readWorstPointMm(r);
      const net = isDp ? (r.pos_net || r.neg_net || '') : (r.net || '');
      const name = isDp ? (r.pair_name || r.name || net) : net;
      locateTarget(
        Object.assign({}, r, {
          x_mm: wp ? wp.x : r.x_mm,
          y_mm: wp ? wp.y : r.y_mm,
        }),
        {
          net,
          targetId,
          layer: r.layer,
          label: (isDp ? '差分对 ' : '阻抗 ') + name,
        }
      );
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

