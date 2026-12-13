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
    renderImpedanceRows(body);
    mountBoardStudies(body);
  }

  function renderImpedanceRows(body) {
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


  function formatBerLabel(ber) {
    const n = firstFinite(ber);
    if (n == null || n <= 0) return '—';
    return n.toExponential(0).replace('e-0', 'e-');
  }

  function formatSignedVal(v, digits, unit) {
    const n = firstFinite(v);
    if (n == null) return '';
    return (n >= 0 ? '+' : '') + n.toFixed(digits) + (unit ? ' ' + unit : '');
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

    const profileName = l.profile && l.profile.name ? l.profile.name : '';
    const warnings = Array.isArray(l.warnings) ? l.warnings : [];
    return '<div class="si-lane-card">' +
      '<div class="si-lane-head">' +
        '<span class="si-lane-title">' + esc((l.nets || []).join(' / ')) + '</span>' +
        laneVerdictBadge(l.verdict) +
        (profileName ? '<span class="si-lane-profile">' + esc(profileName) + '</span>' : '') +
      '</div>' +
      kpiHtml +
      eqSummaryHtml +
      mixedHtml +
      (warnings.length ? '<div class="cell-sub">' + esc(warnings.join(' · ')) + '</div>' : '') +
      '<div class="si-charts-grid">' + tdrChart + eyeChart + '</div>' +
    '</div>';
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
      xtalk:'邻线串扰',pdntarget:'去耦与目标阻抗',netlist:'下载 S 参数与 SPICE'};
    const esc = value => escapeHtml(String(value));
    const num = value => fmtNum(value,2);
    panel.innerHTML = '<summary>信道与制板检查 <span class="badge info">准备度待查</span></summary>'+
      '<div class="si-actions"><label>网络 <select class="si-net-picker"><option value="">全部受控线</option>'+
      groups.map((g,i)=>'<option value="'+i+'">'+esc(g.join(' / '))+'</option>').join('')+'</select></label>'+
      Object.entries(labels).map(([key,t])=>'<button type="button" class="btn btn-xs" data-study="'+key+'">'+t+'</button>').join('')+
      '</div>'+
      '<div class="si-eq-bar" aria-label="接收机均衡与抖动设置">'+
        '<label class="si-eq-field">均衡 <select data-eq="equalization"><option value="auto" selected>自动 CTLE + DFE</option><option value="off">关闭均衡</option></select></label>'+
        '<label class="si-eq-field">CTLE 上限 (dB) <input type="number" class="si-eq-num" data-eq="ctle_max_db" value="6" min="0" max="24" step="1"/></label>'+
        '<label class="si-eq-field">DFE 抽头 <input type="number" class="si-eq-num" data-eq="dfe_taps" value="3" min="0" max="8" step="1"/></label>'+
        '<label class="si-eq-field">RJ (ps) <input type="number" class="si-eq-num si-eq-opt" data-eq="rj_ps" min="0" step="0.5" placeholder="沿用规范"/></label>'+
        '<label class="si-eq-field">DJ (ps) <input type="number" class="si-eq-num si-eq-opt" data-eq="dj_ps" min="0" step="0.5" placeholder="沿用规范"/></label>'+
        '<label class="si-eq-field">目标误码率 <select data-eq="eye_ber"><option value="1e-12" selected>1e-12</option><option value="1e-9">1e-9</option><option value="1e-6">1e-6</option></select></label>'+
        '<button type="button" class="btn btn-xs" data-eq-run="1">重算眼图</button>'+
      '</div>'+
      '<div class="si-results" aria-live="polite"></div>';
    host.prepend(panel);
    const picker = panel.querySelector('.si-net-picker');
    if (groups.length) picker.value = '0';
    const eqBar = panel.querySelector('.si-eq-bar');
    const eqModeSel = eqBar.querySelector('[data-eq="equalization"]');
    const ctleInput = eqBar.querySelector('[data-eq="ctle_max_db"]');
    const dfeInput = eqBar.querySelector('[data-eq="dfe_taps"]');
    const rjInput = eqBar.querySelector('[data-eq="rj_ps"]');
    const djInput = eqBar.querySelector('[data-eq="dj_ps"]');
    const berSel = eqBar.querySelector('[data-eq="eye_ber"]');
    const eqRunBtn = eqBar.querySelector('[data-eq-run="1"]');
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
      const ctle = firstFinite(ctleInput.value);
      if (ctle != null) cfg.ctle_max_db = Math.max(0, Math.min(24, ctle));
      const dfe = firstFinite(dfeInput.value);
      if (dfe != null) cfg.dfe_taps = Math.max(0, Math.min(8, Math.round(dfe)));
      const rj = firstFinite(rjInput.value);
      if (rj != null && rj >= 0) cfg.rj_ps = rj;
      const dj = firstFinite(djInput.value);
      if (dj != null && dj >= 0) cfg.dj_ps = dj;
      const ber = firstFinite(berSel.value);
      if (ber != null && ber > 0 && ber < 0.5) cfg.eye_ber = ber;
      return cfg;
    };
    const main = panel.querySelector('.si-results');
    const badge = panel.querySelector('.badge');
    const notify = action => window.EpTelemetry?.trackPrimaryAction('physics','si_'+action);
    const grid = (headers,rows) => '<table><thead><tr>'+headers.map(h=>'<th>'+esc(h)+'</th>').join('')+
      '</tr></thead><tbody>'+rows.map(r=>'<tr>'+r.map(v=>'<td>'+esc(v)+'</td>').join('')+'</tr>').join('')+'</tbody></table>';
    const plot = (x,lines,unit,xUnit,extra) => GndCharts.render(Object.assign({xValues:x,xScale:xUnit==='Hz'?'log':'linear',
      xFormat:xUnit==='Hz'?'freq':'num',xUnit,yUnit:unit,width:520,height:202,
      series:lines.map(([label,values],i)=>({id:'si'+i,label,values}))}, extra || {}));
    let serial = 0;
    async function show(action) {
      const current = ++serial;
      eqBar.classList.toggle('show', action === 'channel');
      const config = {spectrum:false};
      if (picker.value !== '') config.nets = groups[Number(picker.value)];
      if (action==='fabband') Object.assign(config,{fields:true,solver:'auto'});
      if (action==='channel') Object.assign(config, readChannelEqConfig());
      const domain = action==='readiness'?'board':action==='pdntarget'?'power':'signal';
      notify(action);
      main.textContent = '正在计算…';
      try {
        const r = await bridgeRequest('/api/v1/'+domain+'/'+action,'POST',
          {board_token:token,config},{timeoutMs:120000});
        if (current!==serial || token!==state.boardToken || !panel.isConnected) return;
        if (action==='readiness') {
          badge.textContent = r.missing_count ? '待补 '+r.missing_count+' 项' : '输入齐备';
          const reasons = {nominal_voltage_v:'额定电压',max_current_a:'最大电流',source_refs:'供电端',
            load_refs:'负载端',loss_tangent:'损耗角正切',permittivity:'介电常数',thickness_m:'介质厚度',
            rated_voltage_v:'电容耐压',target_ohm:'目标阻抗',interface_profile:'接口类型'};
          main.innerHTML = r.ready ? '未发现缺失项。' : grid(['对象','待补参数'],
            r.items.map(i=>[i.subject,reasons[i.missing]||i.missing]));
        } else if (action==='fabband') {
          const rows = [...(r.single_ended||[]),...(r.diff_pairs||[])].filter(c=>c.fab_band);
          const status = {inside:'带内',band_leaves:'公差越界',nominal_outside:'标称越界'};
          main.innerHTML = '<label>制程合成 <select><option value="wc">最坏情况</option><option value="rss">均方根</option></select></label><div></div>'+
            '<details><summary>兼容叠层对比</summary>'+grid(['叠层','标称阻抗 Ω'],
              r.stackups.map(s=>[s.preset,Object.entries(s.checks).map(([n,c])=>n+' '+num(c.nominal_ohm)).join(' · ')]))+'</details>';
          const mode = main.querySelector('select');
          mode.onchange = () => {
            notify('band');
            main.querySelector('div').innerHTML = grid(['网络','标称 Ω','范围 Ω','判定'],rows.map(c=>{
              const b=c.fab_band;
              return [c.net||c.pair_name,num(b.nominal_ohm),b[mode.value+'_range'].map(num).join(' – '),
                status[mode.value==='wc'?b.status:b.rss_status]];
            }));
          };
          mode.onchange();
          if (r.note) {
            const note=document.createElement('p');
            note.textContent=r.note;
            main.appendChild(note);
          }
          if (r.section) drawSection(main,r.section,notify);
        } else if (action==='channel') {
          const lanes = Array.isArray(r.lanes) ? r.lanes : [];
          const skipped = Array.isArray(r.skipped) ? r.skipped : [];
          main.innerHTML = lanes.map(l => renderChannelLane(l, plot, esc, num)).join('') +
            skipped.map(x=>'<p>'+esc(x.reason)+'</p>').join('') +
            '<div class="disclaimer">线性信道、CTLE/DFE 接收机统计眼图与估算预算，仅供预检。</div>';
        } else if (action==='xtalk') {
          main.innerHTML = r.count ? grid(['受扰线','干扰线','近端 %','远端 %','重叠 mm'],
            r.segments.map(t=>[t.victim,t.aggressor,num(t.next_pct),num(t.fext_pct),num(t.length_mm)])) : '未找到相邻耦合段。';
          main.querySelectorAll('tbody tr').forEach((tr,i)=>{
            const t=r.segments[i];
            tr.className='row-clickable';
            tr.tabIndex=0;
            tr.onclick=()=>{ notify('locate'); locateTarget({x_mm:t.start_mm[0],y_mm:t.start_mm[1]},
              {net:t.victim,layer:t.layer,label:'串扰 '+t.victim}); };
            tr.onkeydown=e=>{ if(e.key==='Enter') tr.click(); };
          });
        } else if (action==='pdntarget') {
          main.innerHTML=r.ics.map(ic=>'<h4>'+esc(ic.net+' / '+ic.refdes)+' · 峰值比 '+num(ic.worst_ratio)+'</h4>'+
            plot(ic.frequency_hz,[['负载端',ic.z_ohm],['目标',ic.target_ohm]],'Ω','Hz')+
            grid(['去耦','有效 nF','回路 nH'],ic.capacitors.map(c=>[c.refdes,num(c.capacitance_nf),num(c.total_loop_nh)]))).join('') ||
            '请先补充电源电压、负载位号与阶跃电流。';
        } else {
          const bytes=Uint8Array.from(atob(r.zip_base64),c=>c.charCodeAt(0));
          const link=document.createElement('a');
          link.href=URL.createObjectURL(new Blob([bytes],{type:'application/zip'}));
          link.download='channels.zip';
          link.click();
          setTimeout(()=>URL.revokeObjectURL(link.href),1500);
          main.innerHTML=grid(['网络','回算偏差 dB','预算'],r.fidelity.map(m=>[m.nets.join(' / '),
            num(m.max_error_db),m.within_budget?'通过':'超出']));
        }
      } catch (err) {
        if (current===serial) main.textContent = '检查失败 · '+err.message;
      }
    }
    panel.querySelectorAll('[data-study]').forEach(b=>{ b.onclick=()=>show(b.dataset.study); });
    eqRunBtn.onclick = () => show('channel');
    panel.ontoggle=()=>{ if (panel.open && !serial) show('readiness'); };
    picker.onchange=()=>{ serial++; main.textContent='请选择检查项。'; };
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
    picker.onchange=()=>{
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
      box.querySelector('output').textContent=section.net+' · '+section.backend.toUpperCase()+' · 峰值 '+peak.toPrecision(4);
      window.EpWatermark?.applyToCanvas(canvas);
    };
    picker.onchange();
  }
