  // ===== GND Workbench Multi-Curve Cards (Matrix & Groups 1-4) & CSV Export =====
  const GndWorkbenchCurves = (() => {
    function resolveDeps(deps) {
      if (deps && typeof deps === 'object') return deps;
      return {
        $: typeof $ === 'function' ? $ : () => null,
        state: typeof state !== 'undefined' ? state : {},
        gndState: {},
        EDS: typeof EDS !== 'undefined' ? EDS : {},
        GndCharts: typeof GndCharts !== 'undefined' ? GndCharts : null,
        escapeHtml: typeof escapeHtml === 'function' ? escapeHtml : String,
        fmtNum: typeof fmtNum === 'function' ? fmtNum : (v, d = 2) => Number(v ?? 0).toFixed(d),
        formatLayerDisplay: typeof formatLayerDisplay === 'function' ? formatLayerDisplay : String,
        severityBadgeHtml: typeof severityBadgeHtml === 'function' ? severityBadgeHtml : String,
        stripStandardCitations: typeof stripStandardCitations === 'function' ? stripStandardCitations : null,
        showBanner: typeof showBanner === 'function' ? showBanner : () => {},
        downloadTextBlob: typeof downloadTextBlob === 'function' ? downloadTextBlob : null,
        scanFrequencyRange: () => ({ fminHz: 10000, fmaxMhz: 300 }),
        fmtNoiseMv: (v) => String(v ?? '—'),
        localizeLocalReturnReason: (r) => String(r || ''),
        updateCursorBadge: () => {},
        setCursorIndex: () => {},
        setViewMode: () => {},
      };
    }

    function renderCurveCards(deps) {
      const d = resolveDeps(deps);
      const {
        $, state, gndState, EDS, GndCharts, escapeHtml, fmtNum, formatLayerDisplay,
        severityBadgeHtml, stripStandardCitations, scanFrequencyRange, fmtNoiseMv,
        localizeLocalReturnReason, updateCursorBadge, setCursorIndex, setViewMode,
      } = d;
      const rerender = () => (typeof d.renderCurveCards === 'function' ? d.renderCurveCards() : renderCurveCards(d));

      const host = $('gndChartsHost');
      if (!host) return;
      const res = gndState.scanResult;
      const freqs = res?.frequencies_hz || [];
      const fmaxMhz = freqs?.length ? freqs[freqs.length - 1] / 1e6 : scanFrequencyRange().fmaxMhz;
      if ($('gndModelTag')) {
        const start = freqs?.length && freqs[0] > 0 ? EDS.frequency(freqs[0]) : 'DC';
        $('gndModelTag').textContent = '2.5D R(f)+jωL+jωC · ' + start + '~' + EDS.frequency(fmaxMhz * 1e6);
      }
      const waiting = res?.partial ? '<div class="phy-stage-wait">' +
        (res.stopped ? '扫描已停止，仅显示已完成的频点。' : '计算中… 完整频响就绪后自动补全。') + '</div>' : '';
      if (res?.partial && (res.frequencies_hz.length < 2 || gndState.viewMode === 'matrix')) {
        updateCursorBadge();
        host.innerHTML = waiting;
        return;
      }
      if (!res || !res.curves) {
        host.innerHTML = EDS.EmptyState({
          title: !state.boardToken ? '先同步 PCB 或打开本地工程，即可识别回流端口。' : gndState.busy ? '正在分析地回流…' : '待扫描',
        });
        return;
      }

      updateCursorBadge();
      const mk = res.markers || {};
      const freqMarkers = [];
      if (mk.rl_crossover_index != null) freqMarkers.push({ xIndex: mk.rl_crossover_index, label: 'f_RL 交越' });
      if (mk.srf_index != null) freqMarkers.push({ xIndex: mk.srf_index, label: '去耦 SRF' });
      if (mk.shunt_crossover_index != null) freqMarkers.push({ xIndex: mk.shunt_crossover_index, label: '分流交越' });
      const peak = d.peakTarget?.(res);
      if (peak) freqMarkers.push({ xIndex: peak.index, label: peak.resonance ? '反谐振峰' : '阻抗峰值' });

      const isSingle = gndState.viewMode !== 'grid' && gndState.viewMode !== 'matrix';
      // Avoid building SVG for hidden series when moving the frequency cursor.
      const visible = group => !isSingle || gndState.viewMode === group;
      const chartW = isSingle ? 860 : 500;
      const chartH = isSingle ? 250 : 224;
      const dualH = isSingle ? 196 : 114;
      const timeH = isSingle ? chartH : 186;

      // === Matrix & Findings View ===
      if (gndState.viewMode === 'matrix') {
        const rows = Array.isArray(res.coupling_matrix) ? res.coupling_matrix : [];
        const finds = Array.isArray(res.findings) ? res.findings : [];
        const matHtml = rows.length === 0
          ? EDS.EmptyState({ title: '暂无耦合对数据' })
          : '<table class="gnd-table"><thead><tr><th>严重度</th><th>噪声注入源</th><th>敏感观测端</th><th class="num">' + EDS.TermText('z_dc', '直流 Z_DC') + '</th><th class="num">' + EDS.TermText('z21', '峰值 |Z21|') + '</th><th class="num">峰值频点</th><th class="num">感应地弹</th><th class="num">预算</th></tr></thead><tbody>' +
            rows.map((r) =>
              '<tr>' +
                '<td>' + severityBadgeHtml(r.severity_level) + '</td>' +
                '<td>' + escapeHtml(r.aggressor_label) + '</td>' +
                '<td>' + escapeHtml(r.victim_label) + '</td>' +
                '<td class="num">' + fmtNum(r.z_dc_mohm, 2) + ' mΩ</td>' +
                '<td class="num">' + fmtNum(r.z_peak_mohm, 2) + ' mΩ</td>' +
                '<td class="num">' + EDS.frequency(r.z_peak_freq_mhz == null ? null : r.z_peak_freq_mhz * 1e6) + '</td>' +
                '<td class="num"><strong>' + fmtNoiseMv(r.peak_noise_mv) + '</strong></td>' +
                '<td class="num">' + fmtNoiseMv(r.budget_mv) + '</td>' +
              '</tr>'
            ).join('') +
            '</tbody></table>';

        const findHtml = finds.length === 0
          ? '<div class="gnd-port-meta">当前扫描配置下，所有已启用的敏感端地弹均在预算范围内。</div>'
          : finds.map((f) =>
              '<div class="gnd-finding-item sev-' + escapeHtml(f.severity_level || 'warn') + '">' +
                '<div class="gnd-port-head">' +
                  severityBadgeHtml(f.severity_level) +
                  '<span class="gnd-port-name" title="' + escapeHtml(f.title) + '">' + escapeHtml(f.title) + '</span>' +
                  '<span class="mono">' + escapeHtml('仿真值 ' + f.measured + ' · 限值 ' + f.limit) + '</span>' +
                '</div>' +
                '<div class="gnd-port-meta">' + escapeHtml(typeof stripStandardCitations === 'function' ? stripStandardCitations(f.explanation || '') : (f.explanation || '')) + '</div>' +
                '<div class="cell-fix">建议：' + escapeHtml(f.fix_suggestion || '') + '</div>' +
              '</div>'
            ).join('');

        const local = res.local_returns || [];
        const localHtml = !local.length ? '' : '<section><h3 class="gnd-pane-title">局部回流 · 单颗缝合孔试算</h3>' +
          '<table class="gnd-table"><thead><tr><th>信号与候选孔 (mm)</th><th>频率</th><th>等效 L (nH)</th><th>' + EDS.TermText('z21', '局部 |Z21| (mΩ)') + '</th><th>位移电流 (mA，注入 1 A)</th></tr></thead><tbody>' +
          local.map((r) => {
            const fmtSaved = (v, dgt, u) => typeof savedQuantity === 'function' ? savedQuantity(v, dgt, u) : (!Number(v) ? '无变化（' + fmtNum(0, dgt) + ' ' + u + '）' : (Number(v) > 0 ? '减少 ' : '增加 ') + fmtNum(Math.abs(Number(v)), dgt) + ' ' + u);
            const change = (key, delta) => !r.before ? '—' : fmtNum(r.before[key], 3) +
              (r.after ? ' → ' + fmtNum(r.after[key], 3) + (delta == null ? '' : '（' + fmtSaved(delta, 3, key === 'loop_nh' ? 'nH' : 'mΩ') + '）') : '');
            return '<tr><td>' + escapeHtml(r.net + ' · ' + r.layer) + '<br>' +
              escapeHtml((d.suggestedPoint?.(r) || r.suggested_stitching_via_mm || []).join(', ')) +
              (r.reason ? '<br><span class="gnd-reason-note">无法比较 · ' + escapeHtml(localizeLocalReturnReason(r.reason)) + '</span>' : '') + '</td><td>' +
              EDS.frequency(r.frequency_hz) + '</td><td>' + change('loop_nh', r.saved_loop_nh) +
              (r.before && r.before.loop_nh < 0 ? '（容性）' : '') + '</td><td>' +
              change('transfer_mohm', r.saved_transfer_mohm) + '</td><td>' +
              change('displacement_ma_per_a') + '</td></tr>';
          }).join('') + '</tbody></table></section>';
        host.innerHTML = '<div class="gnd-matrix-wrap">' + localHtml +
          '<section><h3 class="gnd-pane-title">噪声注入源 × 敏感端公共阻抗与地弹耦合矩阵</h3>' + matHtml + '</section>' +
          '<section><h3 class="gnd-pane-title">自动诊断与降噪建议</h3>' + findHtml + '</section>' +
        '</div>';
        return;
      }

      if (!GndCharts || typeof GndCharts.render !== 'function') return;

      // === Curve Group 1 (Core): Layer/Via Return Share (%) + R(f)/ωL(f)/(ωC)⁻¹ Crossover ===
      const ls = res.curves.layer_share || {};
      const ic = res.curves.impedance_components || {};
      const shareSeries = (ls.layer_series || []).concat((ls.shunt_series || []).filter((s) =>
        Array.isArray(s.values) && s.values.some((v) => Number(v) > 0.1)
      ));
      const shareChartHtml = !visible('group1') || gndState.group1Sub === 'components' ? '' : waiting || GndCharts.render({
        chartId: 'gnd_layer_share',
        ariaLabel: '各 GND 铜层与过孔去耦回流分流占比曲线',
        xValues: freqs,
        xScale: 'log',
        xFormat: 'freq',
        xUnit: '频率 (Hz)',
        yScale: 'linear',
        yUnit: '%',
        yMin: 0,
        yMax: 100,
        yDigits: 1,
        series: shareSeries,
        markers: freqMarkers,
        cursorIndex: gndState.cursorIndex,
        width: chartW,
        height: gndState.group1Sub === 'dual' ? dualH : chartH,
        interactiveFreq: true,
      });
      const compChartHtml = !visible('group1') || gndState.group1Sub === 'layers' ? '' : GndCharts.render({
        chartId: 'gnd_imp_comp',
        ariaLabel: 'R(f) / ωL(f) / (ωC)⁻¹ 阻抗分量交越与谐振分解曲线',
        xValues: freqs,
        xScale: 'log',
        xFormat: 'freq',
        xUnit: '频率 (Hz)',
        yScale: 'log',
        yUnit: 'mΩ',
        series: (ic.series || []).filter((s) => Array.isArray(s.values) && s.values.some((v) => Number(v) > 1e-6)),
        markers: freqMarkers,
        cursorIndex: gndState.cursorIndex,
        width: chartW,
        height: gndState.group1Sub === 'dual' ? dualH : chartH,
        interactiveFreq: true,
      });

      const g1Body = gndState.group1Sub === 'layers'
        ? shareChartHtml
        : (gndState.group1Sub === 'components'
            ? compChartHtml
            : '<div class="gnd-dual-stack">' + shareChartHtml + compChartHtml + '</div>');

      const g1Title = '组1 · 铜层分流与跨层占比（分开统计） · 阻抗交越';
      const shareHint = '铜层按横向支路电流幅值与路径长度的乘积归一化。过孔跨层、去耦和平面电容占比单独计算，不能与各铜层占比相加。';
      const card1 =
        '<article class="gnd-curve-card is-core">' +
          '<div class="gnd-curve-head">' +
            '<span class="gnd-curve-title" title="' + escapeHtml(shareHint) + '">' + escapeHtml(g1Title) + '</span>' +
            '<div class="gnd-curve-actions">' +
              '<button type="button" class="gnd-subtab' + (gndState.group1Sub === 'dual' ? ' active' : '') + '" data-g1sub="dual" title="同时显示分流占比与阻抗分量交越">双联</button>' +
              '<button type="button" class="gnd-subtab' + (gndState.group1Sub === 'layers' ? ' active' : '') + '" data-g1sub="layers" title="仅显示各铜层/过孔回流分流占比 (%)">分流%</button>' +
              '<button type="button" class="gnd-subtab' + (gndState.group1Sub === 'components' ? ' active' : '') + '" data-g1sub="components" title="仅显示 R(f) / ωL(f) / (ωC)⁻¹ 交越曲线">交越</button>' +
              '<button type="button" class="btn btn-xs" data-focus-view="' + (gndState.viewMode === 'group1' ? 'grid' : 'group1') + '" title="' + (gndState.viewMode === 'group1' ? '返回四组联动视图' : '放大查看组1曲线') + '">' + (gndState.viewMode === 'group1' ? '还原' : '放大') + '</button>' +
            '</div>' +
          '</div>' +
          '<div class="gnd-curve-body">' + g1Body + '</div>' +
        '</article>';

      // === Curve Group 2: Self & Transfer Impedance |Z11(f)| / |Z21(f)| Plane Resonance ===
      const tz = res.curves.transfer_z || {};
      const tzSeries = (tz.series || []).map((s) => ({ id: s.id, label: s.label, values: s.values_mohm || [] }));
      const rs = gndState.returnStudyResult;
      if (rs && rs.ok && Array.isArray(rs.updated_loop_mohm) && rs.updated_loop_mohm.length === freqs.length) {
        tzSeries.push({
          id: 'return_study_loop_preview',
          label: '预览 |Z_loop|',
          values: rs.updated_loop_mohm,
          dashed: true,
        });
        if (Array.isArray(rs.updated_transfer_mohm) && rs.updated_transfer_mohm.length === freqs.length) {
          tzSeries.push({
            id: 'return_study_tr_preview',
            label: '预览最大 |Z21|',
            values: rs.updated_transfer_mohm,
            dashed: true,
          });
        }
      }
      const g2Title = '组2 · 端口自阻抗 |Z11(f)| 与跨端转移阻抗 |Z21(f)| 谐振谱';
      const card2 = !visible('group2') ? '' :
        '<article class="gnd-curve-card">' +
          '<div class="gnd-curve-head">' +
            '<span class="gnd-curve-title" title="' + escapeHtml(g2Title) + '">组2 · ' + EDS.TermText('z11', '端口自阻抗 |Z11(f)|') + ' 与' + EDS.TermText('z21', '跨端转移阻抗 |Z21(f)|') + ' 谐振谱</span>' +
            '<div class="gnd-curve-actions">' +
              '<button type="button" class="btn btn-xs" data-focus-view="' + (gndState.viewMode === 'group2' ? 'grid' : 'group2') + '" title="' + (gndState.viewMode === 'group2' ? '返回四组联动视图' : '放大查看组2曲线') + '">' + (gndState.viewMode === 'group2' ? '还原' : '放大') + '</button>' +
            '</div>' +
          '</div>' +
          '<div class="gnd-curve-body">' +
            GndCharts.render({
              chartId: 'gnd_transfer_z',
              ariaLabel: '端口自阻抗与转移阻抗频响曲线',
              xValues: freqs,
              xScale: 'log',
              xFormat: 'freq',
              xUnit: '频率 (Hz)',
              yScale: 'log',
              yUnit: 'mΩ',
              series: tzSeries,
              markers: freqMarkers,
              cursorIndex: gndState.cursorIndex,
              width: chartW,
              height: chartH,
              interactiveFreq: true,
            }) +
          '</div>' +
        '</article>';

      // === Curve Group 3: Victim Induced Noise Spectrum V_noise(f) & Rise-Time t_r Sweep ===
      const nc = res.curves.noise_spectrum || {};
      const trc = res.curves.tr_sweep || {};
      const vicSeries = nc.victim_series_mv || [];
      // A shared limit line is meaningful only for identical port budgets.
      const budgetOptions = (series) => {
        const budgets = series.map((s) => Number(s.budget_mv));
        if (budgets.length && budgets[0] > 0 && Number.isFinite(budgets[0]) && budgets.every((b) => b === budgets[0])) {
          return { series, threshold: { value: budgets[0], label: '敏感端预算 ' + budgets[0] + ' mV' } };
        }
        return {
          series: series.map((s, i) => Number.isFinite(budgets[i]) && budgets[i] > 0
            ? { ...s, label: (s.label || s.id) + '（预算 ' + budgets[i] + ' mV）' }
            : s),
        };
      };
      const waves = (res.time_domain && res.time_domain.waveforms) || [];
      const wave = waves[gndState.waveIndex] || waves[0];
      const fdr = trc.freq_derating && trc.freq_derating.valid && Array.isArray(trc.freq_derating.series) && trc.freq_derating.series.length > 0
        ? trc.freq_derating
        : null;
      const sub3 = (!wave && gndState.group3Sub === 'time')
        ? 'spectrum'
        : (!fdr && gndState.group3Sub === 'fsw_derating' ? 'spectrum' : gndState.group3Sub);
      const fdrSwept = fdr && Array.isArray(fdr.swept_aggressor_ids) ? fdr.swept_aggressor_ids : [];
      const fdrAggLabel = (id) => {
        const a = (res.aggressors || []).find((x) => x && x.port_id === id);
        return a ? (a.label || a.refdes || id) : id;
      };
      const fdrNominalHz = fdr && Number.isFinite(Number(fdr.nominal_fsw_mhz)) && Number(fdr.nominal_fsw_mhz) > 0
        ? Number(fdr.nominal_fsw_mhz) * 1e6
        : null;
      const fdrNominalIdx = (
        fdr && fdrNominalHz && Array.isArray(fdr.fsw_hz) && fdr.fsw_hz.length
        && fdr.fsw_hz[0] > 0 && fdr.fsw_hz[fdr.fsw_hz.length - 1] > 0
        && fdrNominalHz >= fdr.fsw_hz[0] * 0.9 && fdrNominalHz <= fdr.fsw_hz[fdr.fsw_hz.length - 1] * 1.1
      )
        ? fdr.fsw_hz.reduce((best, f, i) => (
            f > 0 && Math.abs(Math.log(f / fdrNominalHz)) < Math.abs(Math.log(Math.max(fdr.fsw_hz[best], 1e-12) / fdrNominalHz))
              ? i
              : best
          ), 0)
        : -1;
      const fdrMetaHtml = fdr
        ? '<div class="gnd-port-meta mono">' +
            (fdrSwept.length ? escapeHtml('扫频源: ' + fdrSwept.slice(0, 3).map(fdrAggLabel).join('、') + (fdrSwept.length > 3 ? ' +' + (fdrSwept.length - 3) : '') + ' · ') : '') +
            fdr.series.slice(0, 3).map((s) => {
              const safeTxt = s.max_safe_fsw_mhz == null
                ? '全频段超预算（建议降流至 ' + fmtNum(Number(s.safe_current_scale || 0) * 100, 1) + '%）'
                : (s.derating_required
                    ? ('需降频至 ≤ ' + EDS.frequency(s.max_safe_fsw_mhz * 1e6))
                    : ('安全上限 ≥ ' + EDS.frequency(s.max_safe_fsw_mhz * 1e6)));
              return escapeHtml((s.label || s.id) + ': ' + safeTxt);
            }).join(' · ') + '</div>'
        : '';
      const g3Html = !visible('group3') ? '' : waiting ? waiting : sub3 === 'time'
        ? '<select aria-label="地弹波形端口对" id="gndWavePair" class="gnd-wave-select" title="' + escapeHtml(wave.label || '地弹波形端口对') + '">' +
          waves.map((w, i) => '<option value="' + i + '" title="' + escapeHtml(w.label) + '"' + (w === wave ? ' selected' : '') + '>' + escapeHtml(w.label) + '</option>').join('') +
          '</select>' + GndCharts.render({
            chartId: 'gnd_bounce_time', ariaLabel: '单周期带限地弹波形',
            xValues: wave.time_ns, xScale: 'linear', xFormat: 'num', xUnit: '时间 (ns)',
            yScale: 'linear', yUnit: 'mV', width: chartW, height: timeH, interactiveFreq: false,
            cursorIndex: wave.time_ns.indexOf(wave.peak_time_ns),
            series: [{ id: 'v_bounce', label: '峰值处地弹', values: wave.v_bounce_mv }],
          }) + '<div class="gnd-port-meta mono">|峰值| ' + fmtNum(wave.peak_abs_mv, 3) +
          ' mV @ ' + fmtNum(wave.peak_time_ns, 3) + ' ns · 峰峰值 ' + fmtNum(wave.peak_to_peak_mv, 3) +
          ' mV · ' + EDS.frequency(wave.bandwidth_hz) + (wave.includes_dc ? ' · 含直流' : ' · 仅交流') + '</div>'
        : sub3 === 'tr_sweep'
        ? GndCharts.render({
            chartId: 'gnd_tr_sweep',
            ariaLabel: '脉冲边沿上升时间 t_r 参数扫描曲线',
            xValues: trc.tr_ns || [],
            xScale: 'log',
            xFormat: 'num',
            xUnit: '上升时间 t_r (ns)',
            yScale: 'linear',
            yUnit: 'mV',
            yMin: 0,
            ...budgetOptions(trc.series || []),
            width: chartW,
            height: chartH,
            interactiveFreq: false,
          })
        : sub3 === 'fsw_derating' && fdr
        ? GndCharts.render({
            chartId: 'gnd_fsw_derating',
            ariaLabel: '开关与时钟工作频率 f_sw 降频包络曲线',
            xValues: fdr.fsw_hz || [],
            xScale: 'log',
            xFormat: 'freq',
            xUnit: '工作频率 f_sw (Hz)',
            yScale: 'linear',
            yUnit: 'mV',
            yMin: 0,
            ...budgetOptions(fdr.series || []),
            markers: fdrNominalIdx >= 0 ? [{ xIndex: fdrNominalIdx, label: '标称 f_sw' }] : [],
            width: chartW,
            height: timeH,
            interactiveFreq: false,
          }) + fdrMetaHtml
        : GndCharts.render({
            chartId: 'gnd_noise_spec',
            ariaLabel: '敏感端感应地弹噪声频谱曲线',
            xValues: freqs,
            xScale: 'log',
            xFormat: 'freq',
            xUnit: '频率 (Hz)',
            yScale: 'linear',
            yUnit: 'mV',
            yMin: 0,
            ...budgetOptions(vicSeries),
            fitSignal: true,
            markers: freqMarkers,
            cursorIndex: gndState.cursorIndex,
            width: chartW,
            height: chartH,
            interactiveFreq: true,
          });

      const g3Title = '组3 · 敏感端地弹（时域波形 / 感应地弹频谱 / t_r 扫描 / 降频曲线）';
      const card3 =
        '<article class="gnd-curve-card">' +
          '<div class="gnd-curve-head">' +
            '<span class="gnd-curve-title" title="' + escapeHtml(g3Title) + '">组3 · 敏感端地弹</span>' +
            '<div class="gnd-curve-actions">' +
              (wave ? '<button type="button" class="gnd-subtab' + (sub3 === 'time' ? ' active' : '') + '" data-g3sub="time" title="查看单周期带限时域地弹波形">时域波形</button>' : '') +
              '<button type="button" class="gnd-subtab' + (sub3 === 'spectrum' ? ' active' : '') + '" data-g3sub="spectrum" title="查看敏感端感应地弹频谱">地弹频谱</button>' +
              '<button type="button" class="gnd-subtab' + (sub3 === 'tr_sweep' ? ' active' : '') + '" data-term="tr_sweep" data-g3sub="tr_sweep" title="查看脉冲上升时间 t_r 敏感度扫描">t_r 扫描</button>' +
              (fdr ? '<button type="button" class="gnd-subtab' + (sub3 === 'fsw_derating' ? ' active' : '') + '" data-g3sub="fsw_derating" title="查看开关/时钟频率 f_sw 降频包络与噪声预算安全频率上限">降频曲线</button>' : '') +
              '<button type="button" class="btn btn-xs" data-focus-view="' + (gndState.viewMode === 'group3' ? 'grid' : 'group3') + '" title="' + (gndState.viewMode === 'group3' ? '返回四组联动视图' : '放大查看组3曲线') + '">' + (gndState.viewMode === 'group3' ? '还原' : '放大') + '</button>' +
            '</div>' +
          '</div>' +
          '<div class="gnd-curve-body">' + g3Html + '</div>' +
        '</article>';

      // === Curve Group 4: Spatial Profile along Return Path (DC vs Crossover vs High-Freq) ===
      const sp = res.curves.spatial_profile || {};
      const spRawSeries = gndState.group4Sub === 'current'
        ? (sp.current_density_series || [])
        : (sp.voltage_mv_series || []);
      const g4RawUnit = gndState.group4Sub === 'current' ? 'A/mm²' : 'mV';
      const g4Scale = gndState.group4Scale || 'log';
      const spAllKeys = spRawSeries.map((s, idx) =>
        String(s && s.id != null && String(s.id) !== '' ? s.id : (s && s.label != null && String(s.label) !== '' ? s.label : idx))
      );
      const spSeries = spRawSeries.map((s, idx) => {
        if (!s || !Array.isArray(s.values)) return s;
        const stableKey = spAllKeys[idx];
        if (g4Scale !== 'norm') {
          return s.id != null && String(s.id) !== '' ? s : { ...s, id: stableKey };
        }
        let peak = 0;
        for (let i = 0; i < s.values.length; i += 1) {
          const v = Number(s.values[i]);
          if (Number.isFinite(v) && Math.abs(v) > peak) peak = Math.abs(v);
        }
        const denom = peak > 0 ? peak : 1;
        const normVals = s.values.map((v) => {
          const n = Number(v);
          return Number.isFinite(n) ? (n / denom) * 100 : null;
        });
        const peakTxt = (typeof GndCharts.fmtValAuto === 'function' ? GndCharts.fmtValAuto(peak) : fmtNum(peak, 2)) + ' ' + g4RawUnit;
        return {
          ...s,
          id: stableKey,
          label: String(s.label || s.id || '') + ' [峰值 ' + peakTxt + ']',
          values: normVals,
          rawValues: s.values,
          rawUnit: g4RawUnit,
        };
      });
      const spLowFreqHiddenKeys = spRawSeries.length >= 2
        ? spRawSeries
            .map((s, idx) => ({ s, key: spAllKeys[idx], idx }))
            .filter(({ s, idx }) => (spRawSeries.length > 2 ? idx >= 2 : idx === 1)
              && (Number(s && s.freq_hz) > 0 || /谐振|高频/i.test(String((s && s.label) || ''))))
            .map((x) => x.key)
        : [];
      const curHiddenG4 = typeof GndCharts.getHiddenSeries === 'function' ? GndCharts.getHiddenSeries('gnd_spatial_prof') : [];
      const isG4AllVisible = curHiddenG4.length === 0;
      const isG4LowOnly = spLowFreqHiddenKeys.length > 0
        && curHiddenG4.length === spLowFreqHiddenKeys.length
        && spLowFreqHiddenKeys.every((k) => curHiddenG4.includes(k));
      const g4ScaleBarHtml =
        '<div class="gnd-g4-toolbar" role="toolbar" aria-label="空间剖面纵轴尺度与频段筛选">' +
          '<span class="gnd-g4-group">' +
            '<span class="field-label">纵轴</span>' +
            '<button type="button" class="gnd-subtab' + (g4Scale === 'linear' ? ' active' : '') + '" data-g4scale="linear" title="按统一线性物理量程绘制；可点击下方图例或「仅低频」隐藏高频曲线以自动放大低频轴">线性</button>' +
            '<button type="button" class="gnd-subtab' + (g4Scale === 'log' ? ' active' : '') + '" data-g4scale="log" title="按对数纵轴同时展示微伏/毫伏级 DC、交越与伏级高频谐振剖面">对数 (Log)</button>' +
            '<button type="button" class="gnd-subtab' + (g4Scale === 'norm' ? ' active' : '') + '" data-g4scale="norm" title="将每条频段曲线按各自空间峰值归一化为 0~100% 对比瓶颈形状，悬停与图例仍显示精确物理读数">峰值归一化 (%)</button>' +
          '</span>' +
          (spLowFreqHiddenKeys.length > 0
            ? '<span class="gnd-g4-group">' +
                '<span class="field-label">聚焦</span>' +
                '<button type="button" class="gnd-subtab' + (isG4AllVisible ? ' active' : '') + '" data-g4focus="all" title="显示全部频段剖面曲线">全部</button>' +
                '<button type="button" class="gnd-subtab' + (isG4LowOnly ? ' active' : '') + '" data-g4focus="low" title="仅显示 DC 与阻感交越低频曲线并自动重缩放纵轴">仅低频(DC+交越)</button>' +
              '</span>'
            : '') +
        '</div>';
      const g4RefNote = sp.reference_layer
        ? (' · 参考层 ' + formatLayerDisplay(sp.reference_layer) + (Array.isArray(sp.gap_spans_mm) && sp.gap_spans_mm.length ? (' · 跨缝 ' + sp.gap_spans_mm.length + ' 处') : ''))
        : '';
      const g4Title = '组4 · 1 A 注入剖面 (' + (sp.path_label || '源→敏感端') + g4RefNote + ')';
      const card4 = !visible('group4') ? '' :
        '<article class="gnd-curve-card">' +
          '<div class="gnd-curve-head">' +
            '<span class="gnd-curve-title" title="' + escapeHtml(g4Title) + '">' + escapeHtml(g4Title) + '</span>' +
            '<div class="gnd-curve-actions">' +
              '<button type="button" class="gnd-subtab' + (gndState.group4Sub === 'voltage' ? ' active' : '') + '" data-g4sub="voltage" title="沿路径查看 1 A 注入时的地电位 |V(s)|">地电位 |V(s)|</button>' +
              '<button type="button" class="gnd-subtab' + (gndState.group4Sub === 'current' ? ' active' : '') + '" data-g4sub="current" title="沿路径查看电流密度 |J(s)|">电流密度 |J(s)|</button>' +
              '<button type="button" class="btn btn-xs" data-focus-view="' + (gndState.viewMode === 'group4' ? 'grid' : 'group4') + '" title="' + (gndState.viewMode === 'group4' ? '返回四组联动视图' : '放大查看组4曲线') + '">' + (gndState.viewMode === 'group4' ? '还原' : '放大') + '</button>' +
            '</div>' +
          '</div>' +
          '<div class="gnd-curve-body">' +
            (waiting ? waiting : (g4ScaleBarHtml + GndCharts.render({
              chartId: 'gnd_spatial_prof',
              ariaLabel: '沿地回流路径空间电位与电流密度剖面曲线',
              xValues: sp.distances_mm || [],
              xScale: 'linear',
              xFormat: 'num',
              xUnit: '路径距离 (mm)',
              yScale: g4Scale === 'log' ? 'log' : 'linear',
              yUnit: g4Scale === 'norm' ? '%' : g4RawUnit,
              yMin: g4Scale === 'log' ? undefined : 0,
              yMax: g4Scale === 'norm' ? 100 : undefined,
              yDigits: g4Scale === 'norm' ? 1 : undefined,
              clampLogZero: g4Scale === 'log',
              legendReadout: 'peak',
              fitSignal: true,
              gapSpans: sp.gap_spans_mm || [],
              series: spSeries,
              width: chartW,
              height: chartH,
              interactiveFreq: false,
            }))) +
          '</div>' +
        '</article>';

      let cardsHtml;
      if (gndState.viewMode === 'group1') cardsHtml = card1;
      else if (gndState.viewMode === 'group2') cardsHtml = card2;
      else if (gndState.viewMode === 'group3') cardsHtml = card3;
      else if (gndState.viewMode === 'group4') cardsHtml = card4;
      else cardsHtml = card1 + card2 + card3 + card4;

      host.innerHTML = '<div class="gnd-charts-grid' + (isSingle ? ' single-focus' : '') + '">' + cardsHtml + '</div>';

      const pair = $('gndWavePair');
      if (pair) pair.addEventListener('change', () => {
        gndState.waveIndex = Number(pair.value);
        rerender();
      });
      // Bind card sub-toggles & zoom buttons
      host.querySelectorAll('[data-g1sub]').forEach((b) => {
        b.addEventListener('click', () => { gndState.group1Sub = b.getAttribute('data-g1sub'); rerender(); });
      });
      host.querySelectorAll('[data-g3sub]').forEach((b) => {
        b.addEventListener('click', () => { gndState.group3Sub = b.getAttribute('data-g3sub'); rerender(); });
      });
      host.querySelectorAll('[data-g4sub]').forEach((b) => {
        b.addEventListener('click', () => {
          const nextSub = b.getAttribute('data-g4sub');
          if (nextSub && nextSub !== gndState.group4Sub) {
            if (typeof GndCharts.setHiddenSeries === 'function') GndCharts.setHiddenSeries('gnd_spatial_prof', []);
            gndState.group4Sub = nextSub;
            rerender();
          }
        });
      });
      host.querySelectorAll('[data-g4scale]').forEach((b) => {
        b.addEventListener('click', () => {
          gndState.group4Scale = b.getAttribute('data-g4scale') || 'log';
          rerender();
        });
      });
      host.querySelectorAll('[data-g4focus]').forEach((b) => {
        b.addEventListener('click', () => {
          const mode = b.getAttribute('data-g4focus');
          if (typeof GndCharts.setHiddenSeries === 'function') {
            if (mode === 'low' && spLowFreqHiddenKeys.length > 0) {
              GndCharts.setHiddenSeries('gnd_spatial_prof', spLowFreqHiddenKeys);
              if (gndState.group4Scale === 'log') gndState.group4Scale = 'linear';
            } else {
              GndCharts.setHiddenSeries('gnd_spatial_prof', []);
            }
          }
          rerender();
        });
      });
      host.querySelectorAll('[data-focus-view]').forEach((b) => {
        b.addEventListener('click', () => {
          setViewMode(b.getAttribute('data-focus-view') || 'grid');
        });
      });

      // Bind brush drag-to-zoom, double-click reset, hover crosshair/tooltip, click-to-pin & synced frequency cursor
      GndCharts.bindInteractions(host, {
        onFreqCursor: (idx) => setCursorIndex(idx),
        onRerender: () => rerender(),
      });
    }

    function exportCsv(deps) {
      const d = resolveDeps(deps);
      const { gndState, downloadTextBlob, showBanner } = d;
      const res = gndState.scanResult;
      if (!res || res.partial || !Array.isArray(res.frequencies_hz)) return;
      const waves = (res.time_domain && res.time_domain.waveforms) || [];
      if (gndState.group3Sub === 'time' && gndState.viewMode === 'group3' && waves.length) {
        const wave = waves[gndState.waveIndex] || waves[0];
        const lines = ['time_ns,v_bounce_mv'].concat(wave.time_ns.map((t, i) => t + ',' + wave.v_bounce_mv[i]));
        if (typeof downloadTextBlob === 'function') {
          downloadTextBlob(lines.join('\n') + '\n', 'eprjphys_ground_bounce.csv', 'text/csv;charset=utf-8');
        }
        return;
      }
      const freqs = res.frequencies_hz;
      const ls = (res.curves && res.curves.layer_share) || {};
      const ic = (res.curves && res.curves.impedance_components) || {};
      const tz = (res.curves && res.curves.transfer_z) || {};
      const nc = (res.curves && res.curves.noise_spectrum) || {};

      const cols = [];
      for (const s of (ls.layer_series || [])) cols.push({ name: s.label + '(%)', vals: s.values });
      for (const s of (ls.shunt_series || [])) cols.push({ name: s.label + '(%)', vals: s.values });
      for (const s of (ic.series || [])) cols.push({ name: s.label + '(mOhm)', vals: s.values });
      for (const p of (tz.complex_pairs || [])) {
        const key = p.aggressor_id + '→' + p.victim_id;
        cols.push({ name: 'Re Z21 ' + key + '(mOhm)', vals: p.real_mohm });
        cols.push({ name: 'Im Z21 ' + key + '(mOhm)', vals: p.imag_mohm });
      }
      for (const s of (tz.series || [])) cols.push({ name: s.label + '(mOhm)', vals: s.values_mohm });
      for (const s of (nc.victim_series_mv || [])) cols.push({ name: '地弹_' + s.label + '(mV)', vals: s.values });

      const preview = gndState.returnStudyResult;
      if (preview && preview.ok && preview.frequencies_hz.length === freqs.length) {
        cols.push({ name: '试算前回路阻抗(mOhm)', vals: preview.baseline_loop_mohm });
        cols.push({ name: '试算后回路阻抗(mOhm)', vals: preview.updated_loop_mohm });
        cols.push({ name: '试算后最大转移阻抗(mOhm)', vals: preview.updated_transfer_mohm });
      }
      const esc = (v) => {
        const s = String(v == null ? '' : v);
        return /[",\n]/.test(s) ? ('"' + s.replace(/"/g, '""') + '"') : s;
      };
      const lines = [['freq_hz'].concat(cols.map((c) => c.name)).map(esc).join(',')];
      for (let i = 0; i < freqs.length; i += 1) {
        lines.push([freqs[i]].concat(cols.map((c) => (c.vals && c.vals[i] != null ? c.vals[i] : ''))).map(esc).join(','));
      }
      if (typeof downloadTextBlob === 'function') {
        downloadTextBlob(lines.join('\n') + '\n', 'eprjphys_gnd_return_curves.csv', 'text/csv;charset=utf-8');
        showBanner('已导出地回流频扫曲线（共 ' + freqs.length + ' 频点）。', 'ok');
      }
    }

    return {
      renderCurveCards,
      exportCsv,
    };
  })();

  if (typeof module !== 'undefined' && module && module.exports && (typeof globalThis === 'undefined' || module !== globalThis.module)) {
    Object.assign(module, { exports: GndWorkbenchCurves });
  }
  if (typeof globalThis !== 'undefined' && typeof process !== 'undefined' && process.versions && process.versions.node) {
    Object.assign(globalThis, { GndWorkbenchCurves });
  }
