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
    const fails = chk.se.concat(chk.dp).filter((r) => !impedanceRowPassed(r)).length;
    badge.style.display = 'inline-flex';
    badge.textContent = String(fails > 0 ? fails : total);
    badge.className = 'tab-count ' + (fails > 0 ? 'err' : 'ok');
    badge.title = fails > 0 ? (fails + ' 项阻抗/等长超标') : ('全部 ' + total + ' 项通过');
  }

  function fmtSignedPct(v) {
    const n = firstFinite(v);
    if (n == null) return '--';
    return (n > 0 ? '+' : '') + n.toFixed(1) + '%';
  }

  function passBadgeHtml(passed) {
    return passed
      ? '<span class="badge ok">通过</span>'
      : '<span class="badge err">超标</span>';
  }

  function renderImpedanceTab(body) {
    const chk = getImpedanceChecks();
    if (!chk || (chk.se.length === 0 && chk.dp.length === 0)) {
      const note = chk && chk.raw && (chk.raw.note || chk.raw.message)
        ? '<div class="cell-sub">' + escapeHtml(chk.raw.note || chk.raw.message) + '</div>'
        : '';
      body.innerHTML =
        '<div class="empty">当前板卡未识别到需要做阻抗控制的高速单端网络或差分对' +
        '（网络名需包含 CLK / USB_DP/DM / *_P/_N 等高速或差分标识，并在叠层中提供介质参数）。' +
        note + '</div>';
      return;
    }

    const seRows = chk.se;
    const dpRows = chk.dp;
    const seFail = seRows.filter((r) => !impedanceRowPassed(r)).length;
    const dpFail = dpRows.filter((r) => !impedanceRowPassed(r)).length;
    const metaBar =
      '<div class="list-meta-bar"><span>单端 ' + (seRows.length - seFail) + '/' + seRows.length + ' 通过 · 差分对 ' +
      (dpRows.length - dpFail) + '/' + dpRows.length + ' 通过（点击整行可定位并高亮最差点）</span></div>';

    const seHtml = seRows.length === 0
      ? '<div class="empty">未发现单端受控阻抗网络。</div>'
      : '<div class="section-title">单端阻抗 Z0</div>' +
        '<table><thead><tr><th>结果</th><th>网络 · 层</th><th>Z0 / 目标</th><th>偏差</th><th>长度 / 时延</th><th>说明</th></tr></thead><tbody>' +
        seRows.map((r, i) => {
          const passed = impedanceRowPassed(r);
          const targetId = 'imp_se_' + i + '_' + (r.net || '');
          const activeCls = state.activeTarget && state.activeTarget.id === targetId ? ' row-active' : '';
          const z0 = firstFinite(r.z0_ohm, r.z0);
          const tgt = firstFinite(r.target_z0_ohm, r.target_ohm, r.target_z0);
          const step = firstFinite(r.max_step_ohm);
          const sub = [r.topology, firstFinite(r.width_mm) != null ? ('W ' + fmtNum(r.width_mm, 3) + ' mm') : '']
            .filter(Boolean).join(' · ');
          return '<tr class="row-clickable' + activeCls + '" data-kind="se" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td>' + passBadgeHtml(passed) + '</td>' +
            '<td class="mono"><div class="cell-main">' + escapeHtml(r.net || '-') + '</div>' +
            '<div class="cell-sub">' + escapeHtml(formatLayerDisplay(r.layer, r.layer_display)) + (sub ? ' · ' + escapeHtml(sub) : '') + '</div></td>' +
            '<td class="mono">' + fmtNum(z0, 1) + ' / ' + fmtNum(tgt, 1) + ' Ω' +
            (step != null && step > 0 ? '<div class="cell-sub">最大突变 ' + fmtNum(step, 1) + ' Ω</div>' : '') + '</td>' +
            '<td class="mono"><span class="badge ' + (passed ? 'ok' : 'err') + '">' + escapeHtml(fmtSignedPct(r.deviation_pct)) + '</span></td>' +
            '<td class="mono">' + fmtNum(r.length_mm, 2) + ' mm<div class="cell-sub">' + fmtNum(r.delay_ps, 1) + ' ps</div></td>' +
            '<td>' + (r.note || r.explanation ? '<div class="cell-sub">' + escapeHtml(r.note || r.explanation) + '</div>' : '') +
            (r.fix_suggestion ? '<div class="cell-fix">建议：' + escapeHtml(r.fix_suggestion) + '</div>' : '') + '</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

    const dpHtml = dpRows.length === 0
      ? '<div class="empty">未发现差分对。</div>'
      : '<div class="section-title">差分阻抗 Zdiff 与对内等长</div>' +
        '<table><thead><tr><th>结果</th><th>差分对 · 层</th><th>Zdiff / 目标</th><th>偏差</th><th>对内偏斜</th><th>说明</th></tr></thead><tbody>' +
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
            ? 'W/S ' + fmtNum(r.width_mm, 3) + '/' + fmtNum(r.gap_mm, 3) + ' mm'
            : '';
          return '<tr class="row-clickable' + activeCls + '" data-kind="dp" data-idx="' + i + '" data-target-id="' + escapeHtml(targetId) + '">' +
            '<td>' + passBadgeHtml(passed) + '</td>' +
            '<td class="mono"><div class="cell-main">' + escapeHtml(name) + '</div>' +
            '<div class="cell-sub">' + escapeHtml((r.pos_net || '') + (r.neg_net ? ' / ' + r.neg_net : '')) + '</div>' +
            '<div class="cell-sub">' + escapeHtml(formatLayerDisplay(r.layer, r.layer_display)) + (geo ? ' · ' + escapeHtml(geo) : '') + '</div></td>' +
            '<td class="mono">' + fmtNum(zd, 1) + ' / ' + fmtNum(tgt, 1) + ' Ω</td>' +
            '<td class="mono"><span class="badge ' + (passed ? 'ok' : 'err') + '">' + escapeHtml(fmtSignedPct(r.deviation_pct)) + '</span></td>' +
            '<td class="mono">' + fmtNum(firstFinite(r.length_skew_mm, r.skew_mm), 3) + ' mm' +
            '<div class="cell-sub"><span class="badge ' + (skewOk ? 'ok' : 'err') + '">' + fmtNum(skewPs, 1) + ' ps</span>' +
            (maxSkew != null ? ' ≤ ' + fmtNum(maxSkew, 1) + ' ps' : '') + '</div></td>' +
            '<td>' + (r.note || r.explanation ? '<div class="cell-sub">' + escapeHtml(r.note || r.explanation) + '</div>' : '') +
            (r.fix_suggestion ? '<div class="cell-fix">建议：' + escapeHtml(r.fix_suggestion) + '</div>' : '') + '</td>' +
            '</tr>';
        }).join('') +
        '</tbody></table>';

    body.innerHTML =
      metaBar + seHtml + dpHtml +
      '<div class="disclaimer">阻抗为二维闭式截面估算（微带线 / 带状线），用于布线前快速预检；签核请使用场求解器。</div>';

    body.querySelectorAll('tr.row-clickable').forEach((tr) => {
      tr.addEventListener('click', () => {
        const idx = Number(tr.getAttribute('data-idx'));
        const isDp = tr.getAttribute('data-kind') === 'dp';
        const r = (isDp ? dpRows : seRows)[idx];
        if (!r) return;
        const wp = readWorstPointMm(r);
        const net = isDp ? (r.pos_net || r.neg_net || '') : (r.net || '');
        const name = isDp ? (r.pair_name || r.name || net) : net;
        locateInEda(
          net,
          r.zoom_box_mil,
          wp ? wp.x * MIL_PER_MM : null,
          wp ? wp.y * MIL_PER_MM : null,
          {
            targetId: tr.getAttribute('data-target-id'),
            layer: r.layer,
            xMm: wp ? wp.x : null,
            yMm: wp ? wp.y : null,
            label: (isDp ? '差分对 ' : '阻抗 ') + name,
          }
        );
      });
    });
  }

