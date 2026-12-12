  // ===== Independent Full-Width Copper GND Return & Noise Scan Workbench =====
  const GndWorkbench = (() => {
    const KIND_LABELS = {
      switching_power: '开关电源',
      high_speed_io: '高速驱动',
      transient_load: '瞬态负载',
      analog_ref: '模拟敏感',
      clock_pll: '时钟/晶振',
      connector_cm: '接口共模',
      digital_ref: '芯片参考地',
      custom: '自定义',
    };

    const gndState = {
      open: false,
      consoleCollapsed: false,
      consoleTab: 'aggressors', // 'aggressors' | 'victims' | 'decaps'
      viewMode: 'grid', // 'grid' | 'group1' | 'group2' | 'group3' | 'group4' | 'matrix'
      group1Sub: 'dual', // 'dual' | 'layers' | 'components'
      group3Sub: 'time',
      waveIndex: 0,
      group4Sub: 'voltage', // 'voltage' | 'current'
      busy: false,
      identifiedToken: null,
      ident: null,
      aggressors: [],
      victims: [],
      decaps: [],
      scanResult: null,
      cursorIndex: 0,
      mapLayer: '',
      mapMode: 'j_a_mm2', // 'j_a_mm2' | 'v_mv'
      portsDirty: false,
      capOverridesNf: {}, // { [refdes]: number }
      previewVias: [], // [{ x_mm, y_mm, drill_mm, pad_mm, start_layer, end_layer }]
      returnStudyResult: null,
      returnStudyBusy: false,
    };

    function formatFreqFull(hz) {
      const f = Number(hz);
      if (!Number.isFinite(f) || f <= 0) return 'DC (0 Hz)';
      if (f >= 1e9) return (f / 1e9).toFixed(2) + ' GHz';
      if (f >= 1e6) return (f / 1e6).toFixed(2) + ' MHz';
      if (f >= 1e3) return (f / 1e3).toFixed(1) + ' kHz';
      return f.toFixed(0) + ' Hz';
    }

    function readCssVar(name, fallback) {
      try {
        const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
        return v || fallback;
      } catch (_e) {
        return fallback;
      }
    }

    function parseHexRgb(hex) {
      const h = String(hex || '').replace('#', '').trim();
      if (h.length !== 6) return [128, 128, 128];
      return [
        parseInt(h.slice(0, 2), 16),
        parseInt(h.slice(2, 4), 16),
        parseInt(h.slice(4, 6), 16),
      ];
    }

    function getHeatStopsRgb() {
      const stops = [];
      for (let i = 0; i <= 8; i += 1) {
        stops.push(parseHexRgb(readCssVar('--heat-' + i, '')));
      }
      return stops;
    }

    function sampleInferno(stops, t) {
      const clamped = Math.max(0, Math.min(1, Number(t) || 0));
      const pos = clamped * (stops.length - 1);
      const lo = Math.floor(pos);
      const hi = Math.min(stops.length - 1, lo + 1);
      const frac = pos - lo;
      const a = stops[lo];
      const b = stops[hi];
      return 'rgb(' +
        Math.round(a[0] + (b[0] - a[0]) * frac) + ',' +
        Math.round(a[1] + (b[1] - a[1]) * frac) + ',' +
        Math.round(a[2] + (b[2] - a[2]) * frac) + ')';
    }

    function updateRailState() {
      const body = document.querySelector('.eds-body');
      if (body) body.classList.toggle('gnd-standalone-active', gndState.open);

      const rail = $('edsRail');
      if (rail) {
        const gBtn = $('btnRailGndReturn');
        if (gBtn) {
          gBtn.classList.toggle('active', gndState.open);
          gBtn.setAttribute('aria-pressed', gndState.open ? 'true' : 'false');
        }
        if (gndState.open) {
          rail.querySelectorAll('.eds-rail-item[data-ws]').forEach((b) => {
            b.classList.remove('active');
            b.setAttribute('aria-selected', 'false');
          });
        }
      }

      const badge = $('railBadgeGndReturn');
      if (badge) {
        const res = gndState.scanResult;
        const cnt = res && res.summary ? Number(res.summary.findings_count || 0) : 0;
        if (cnt > 0) {
          const lvl = res.summary.health_level === 'error' ? 'fail' : 'warn';
          badge.textContent = String(cnt);
          badge.className = 'eds-rail-badge show ' + lvl;
        } else if (res) {
          badge.textContent = '✓';
          badge.className = 'eds-rail-badge show pass';
        } else {
          badge.textContent = '';
          badge.className = 'eds-rail-badge';
        }
      }
    }

    function setBusy(isBusy, label) {
      gndState.busy = Boolean(isBusy);
      const btnRun = $('btnGndRunScan');
      if (btnRun) {
        btnRun.disabled = gndState.busy || !state.boardToken;
        btnRun.textContent = gndState.busy ? (label || '求解扫频中…') : '运行频域与噪声扫描';
      }
      const btnId = $('btnGndAutoIdentify');
      if (btnId) btnId.disabled = gndState.busy || !state.boardToken;
      const btnExp = $('btnGndExportCsv');
      if (btnExp) btnExp.disabled = gndState.busy || !gndState.scanResult;
    }

    function populateGndNetAndCatalog() {
      const ident = gndState.ident;
      const netSel = $('gndNetSelect');
      if (netSel) {
        if (!ident || !Array.isArray(ident.gnd_nets) || ident.gnd_nets.length === 0) {
          netSel.innerHTML = '<option value="">请先读取 PCB</option>';
          netSel.disabled = true;
        } else {
          netSel.disabled = false;
          netSel.innerHTML = ident.gnd_nets.map((n) =>
            '<option value="' + escapeHtml(n) + '"' + (n === ident.primary_gnd_net ? ' selected' : '') + '>' + escapeHtml(n) + '</option>'
          ).join('');
        }
      }

      const padSel = $('gndAddPadSelect');
      if (padSel) {
        const pads = (ident && Array.isArray(ident.gnd_pads_catalog)) ? ident.gnd_pads_catalog : [];
        if (pads.length === 0) {
          padSel.innerHTML = '<option value="">无可选 GND 焊盘（支持坐标点）</option>';
        } else {
          padSel.innerHTML = '<option value="">选择 GND 焊盘手动添加…</option>' +
            pads.map((p, i) =>
              '<option value="' + i + '">' + escapeHtml(p.label + ' · ' + p.layer + ' (' + p.x_mm + ', ' + p.y_mm + ' mm)') + '</option>'
            ).join('');
        }
      }

      if ($('gndCntAgg')) $('gndCntAgg').textContent = String(gndState.aggressors.length);
      if ($('gndCntVic')) $('gndCntVic').textContent = String(gndState.victims.length);
      if ($('gndCntCap')) $('gndCntCap').textContent = String(gndState.decaps.length);
    }

    function renderKpis() {
      const res = gndState.scanResult;
      const s = (res && res.summary) || {};
      const netName = (res && res.gnd_net) || (gndState.ident && gndState.ident.primary_gnd_net) || 'GND';
      const prov = {
        scope: 'net',
        net: netName,
        source: res ? (res.cache_hit ? 'cache_memory' : 'computed') : 'none',
      };

      const elCross = $('gndKpiCrossover');
      if (elCross) {
        elCross.outerHTML = EDS.MetricAtom({
          id: 'gndKpiCrossover',
          metricKey: 'gnd_rl_crossover_mhz',
          label: '阻感交越频率 f_RL',
          value: s.gnd_rl_crossover_mhz,
          unit: 'MHz',
          digits: 2,
          compact: true,
          subtext: s.z_dc_self_mohm != null ? ('直流自阻 ' + fmtNum(s.z_dc_self_mohm, 2) + ' mΩ') : '低频→高频回流转折',
          provenance: prov,
        });
      }

      const elRes = $('gndKpiResonance');
      if (elRes) {
        const srfTxt = s.gnd_srf_mhz != null ? ('去耦谷 ' + fmtNum(s.gnd_srf_mhz, 1) + ' MHz · ') : '';
        elRes.outerHTML = EDS.MetricAtom({
          id: 'gndKpiResonance',
          metricKey: 'gnd_peak_resonance_mhz',
          label: '主谐振峰 f_anti',
          value: s.gnd_peak_resonance_mhz,
          unit: 'MHz',
          digits: 1,
          compact: true,
          subtext: s.z_peak_self_mohm != null ? (srfTxt + '峰值 |Z| ' + fmtNum(s.z_peak_self_mohm, 1) + ' mΩ') : '含分布电容与退耦回路',
          provenance: prov,
        });
      }

      const elTz = $('gndKpiTransferZ');
      if (elTz) {
        elTz.outerHTML = EDS.MetricAtom({
          id: 'gndKpiTransferZ',
          metricKey: 'peak_gnd_transfer_z_mohm',
          label: '最大转移阻抗 |Z21|',
          value: s.peak_gnd_transfer_z_mohm,
          unit: 'mΩ',
          digits: 2,
          compact: true,
          subtext: res ? ('退耦 ' + (s.decap_count || 0) + ' 颗 · 地孔 ' + (s.stitching_via_count || 0) + ' 段') : '源→敏感端公共地阻抗',
          provenance: prov,
        });
      }

      const elVn = $('gndKpiVictimNoise');
      if (elVn) {
        const sev = s.health_level === 'error' ? 'err' : (s.health_level === 'warn' ? 'warn' : (res ? 'ok' : ''));
        elVn.outerHTML = EDS.MetricAtom({
          id: 'gndKpiVictimNoise',
          metricKey: 'peak_victim_gnd_noise_mv',
          label: '敏感端峰值地弹',
          value: s.peak_victim_gnd_noise_mv,
          unit: 'mV',
          digits: 2,
          severity: sev,
          compact: true,
          subtext: s.worst_victim_label ? ('最差端: ' + s.worst_victim_label) : '多源叠加感应噪声',
          provenance: prov,
        });
      }
    }

    function renderPortList() {
      const host = $('gndPortListHost');
      const addBar = $('gndAddPortBar');
      if (!host) return;

      if (!state.boardToken) {
        host.innerHTML = EDS.EmptyState({
          title: '尚未读取 PCB',
          description: '请先在「物理」工作空间读取当前 PCB 或加载本地板卡，再自动识别地回流噪声端口。',
        });
        if (addBar) addBar.style.display = 'none';
        return;
      }

      if (addBar) {
        addBar.style.display = gndState.consoleTab === 'decaps' ? 'none' : 'flex';
      }

      if (gndState.consoleTab === 'aggressors') {
        if (gndState.aggressors.length === 0) {
          host.innerHTML = EDS.EmptyState({ title: '暂无噪声攻击源', description: '请点击上方「重新自动识别」或从下方选择 GND 焊盘手动添加。' });
          return;
        }
        host.innerHTML = gndState.aggressors.map((a, idx) =>
          '<div class="gnd-port-card' + (a.enabled ? '' : ' disabled-port') + '" data-agg-idx="' + idx + '">' +
            '<div class="gnd-port-head">' +
              '<input type="checkbox" class="gnd-agg-chk" data-idx="' + idx + '"' + (a.enabled ? ' checked' : '') + ' title="参与本次噪声注入扫描" />' +
              '<span class="gnd-port-name" title="' + escapeHtml(a.label) + '">' + escapeHtml(a.label) + '</span>' +
              '<span class="gnd-port-kind">' + escapeHtml(KIND_LABELS[a.kind] || a.kind) + '</span>' +
              '<button type="button" class="btn btn-xs btn-ghost gnd-agg-del" data-idx="' + idx + '" title="移除此注入源">✕</button>' +
            '</div>' +
            '<div class="gnd-port-meta mono">' + escapeHtml(a.layer + ' (' + fmtNum(a.x_mm, 1) + ', ' + fmtNum(a.y_mm, 1) + ' mm)') + (a.reason ? ' · ' + escapeHtml(a.reason) : '') + '</div>' +
            '<div class="gnd-port-params">' +
              '<label class="gnd-mini-field"><span>波形</span><select class="gnd-agg-wf" data-idx="' + idx + '">' +
                '<option value="trapezoid"' + (a.waveform === 'trapezoid' ? ' selected' : '') + '>梯形开关脉冲</option>' +
                '<option value="unit_ac"' + (a.waveform === 'unit_ac' ? ' selected' : '') + '>单位扫频 (平谱)</option>' +
                '<option value="single_tone"' + (a.waveform === 'single_tone' ? ' selected' : '') + '>单频正弦</option>' +
              '</select></label>' +
              '<label class="gnd-mini-field"><span>I_pk(A)</span><input type="number" step="0.05" min="0.005" class="gnd-agg-ipk" data-idx="' + idx + '" value="' + escapeHtml(a.current_peak_a) + '" /></label>' +
              '<label class="gnd-mini-field"><span>f_sw(MHz)</span><input type="number" step="0.5" min="0.01" class="gnd-agg-fsw" data-idx="' + idx + '" value="' + escapeHtml(a.fundamental_mhz) + '" /></label>' +
              '<label class="gnd-mini-field"><span>t_r(ns)</span><input type="number" step="0.5" min="0.1" class="gnd-agg-tr" data-idx="' + idx + '" value="' + escapeHtml(a.rise_time_ns) + '" /></label>' +
            '</div>' +
          '</div>'
        ).join('');

        host.querySelectorAll('.gnd-agg-chk').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            if (gndState.aggressors[i]) {
              gndState.aggressors[i].enabled = Boolean(el.checked);
              gndState.portsDirty = true;
              renderPortList();
            }
          });
        });
        host.querySelectorAll('.gnd-agg-del').forEach((el) => {
          el.addEventListener('click', () => {
            const i = Number(el.getAttribute('data-idx'));
            if (gndState.aggressors.length <= 1) {
              showBanner('至少需保留 1 个噪声注入攻击源。', 'warn');
              return;
            }
            gndState.aggressors.splice(i, 1);
            gndState.portsDirty = true;
            populateGndNetAndCatalog();
            renderPortList();
          });
        });
        host.querySelectorAll('.gnd-agg-wf').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            if (gndState.aggressors[i]) { gndState.aggressors[i].waveform = el.value; gndState.portsDirty = true; }
          });
        });
        host.querySelectorAll('.gnd-agg-ipk').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            const v = Number(el.value);
            if (gndState.aggressors[i] && Number.isFinite(v) && v > 0) { gndState.aggressors[i].current_peak_a = v; gndState.portsDirty = true; }
          });
        });
        host.querySelectorAll('.gnd-agg-fsw').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            const v = Number(el.value);
            if (gndState.aggressors[i] && Number.isFinite(v) && v > 0) { gndState.aggressors[i].fundamental_mhz = v; gndState.portsDirty = true; }
          });
        });
        host.querySelectorAll('.gnd-agg-tr').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            const v = Number(el.value);
            if (gndState.aggressors[i] && Number.isFinite(v) && v > 0) { gndState.aggressors[i].rise_time_ns = v; gndState.portsDirty = true; }
          });
        });
        return;
      }

      if (gndState.consoleTab === 'victims') {
        if (gndState.victims.length === 0) {
          host.innerHTML = EDS.EmptyState({ title: '暂无敏感观测端', description: '请从下方选择 GND 焊盘添加敏感观测探针。' });
          return;
        }
        host.innerHTML = gndState.victims.map((v, idx) =>
          '<div class="gnd-port-card' + (v.enabled ? '' : ' disabled-port') + '">' +
            '<div class="gnd-port-head">' +
              '<input type="checkbox" class="gnd-vic-chk" data-idx="' + idx + '"' + (v.enabled ? ' checked' : '') + ' title="参与曲线叠绘与耦合扫描" />' +
              '<span class="gnd-port-name" title="' + escapeHtml(v.label) + '">' + escapeHtml(v.label) + '</span>' +
              '<span class="gnd-port-kind">' + escapeHtml(KIND_LABELS[v.kind] || v.kind) + '</span>' +
              '<button type="button" class="btn btn-xs btn-ghost gnd-vic-del" data-idx="' + idx + '" title="移除此观测端">✕</button>' +
            '</div>' +
            '<div class="gnd-port-meta mono">' + escapeHtml(v.layer + ' (' + fmtNum(v.x_mm, 1) + ', ' + fmtNum(v.y_mm, 1) + ' mm)') + (v.reason ? ' · ' + escapeHtml(v.reason) : '') + '</div>' +
            '<div class="gnd-port-params">' +
              '<label class="gnd-mini-field"><span>噪声预算 (mV)</span><input type="number" step="1" min="0.5" class="gnd-vic-bud" data-idx="' + idx + '" value="' + escapeHtml(v.noise_budget_mv) + '" /></label>' +
            '</div>' +
          '</div>'
        ).join('');

        host.querySelectorAll('.gnd-vic-chk').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            if (gndState.victims[i]) { gndState.victims[i].enabled = Boolean(el.checked); gndState.portsDirty = true; renderPortList(); }
          });
        });
        host.querySelectorAll('.gnd-vic-del').forEach((el) => {
          el.addEventListener('click', () => {
            const i = Number(el.getAttribute('data-idx'));
            if (gndState.victims.length <= 1) {
              showBanner('至少需保留 1 个敏感观测端。', 'warn');
              return;
            }
            gndState.victims.splice(i, 1);
            gndState.portsDirty = true;
            populateGndNetAndCatalog();
            renderPortList();
          });
        });
        host.querySelectorAll('.gnd-vic-bud').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            const v = Number(el.value);
            if (gndState.victims[i] && Number.isFinite(v) && v > 0) { gndState.victims[i].noise_budget_mv = v; gndState.portsDirty = true; }
          });
        });
        return;
      }

      // Tab 3: Auto-detected decoupling capacitors + ReturnStudy live full-band preview
      const decapsHtml = gndState.decaps.length === 0
        ? EDS.EmptyState({
            title: '未检测到跨接电源与地的去耦电容',
            description: '当前模型将自动采用层间介质分布电容 jωC 计算高频平面腔体响应；仍可在下方添加候选地孔进行 回流阻抗预览。',
          })
        : gndState.decaps.map((c) => {
            const hasOvr = Object.prototype.hasOwnProperty.call(gndState.capOverridesNf, c.refdes);
            const curNf = hasOvr ? gndState.capOverridesNf[c.refdes] : c.capacitance_nf;
            return (
              '<div class="gnd-port-card' + (hasOvr ? ' is-modified' : '') + '">' +
                '<div class="gnd-port-head">' +
                  '<span class="gnd-port-name mono">' + escapeHtml(c.refdes + ' (' + (c.value || (fmtNum(c.capacitance_nf, 1) + ' nF')) + ')') + '</span>' +
                  '<span class="gnd-port-kind mono">SRF ' + fmtNum(c.srf_mhz, 1) + ' MHz</span>' +
                '</div>' +
                '<div class="gnd-port-meta mono">' +
                  escapeHtml(c.power_net + ' ↔ ' + c.gnd_net + ' · ESL ' + fmtNum(c.esl_nh, 2) + ' nH · ESR ' + fmtNum(c.esr_mohm, 1) + ' mΩ · (' + fmtNum(c.x_mm, 1) + ', ' + fmtNum(c.y_mm, 1) + ' mm)') +
                '</div>' +
                '<div class="gnd-port-meta">' + (c.mounting_area_mm2 > 0
                  ? '安装回路 ' + fmtNum(c.mounting_area_mm2, 3) + ' mm² · ESL 已计入安装增量 ' + fmtNum(c.mounting_esl_nh, 3) + ' nH'
                  : '未提取安装回路，使用给定 ESL') + '</div>' +
                '<div class="gnd-decap-edit-row">' +
                  '<span class="field-label">试算容值(nF)</span>' +
                  '<input type="number" step="1" min="0" class="gnd-decap-nf-input" data-ref="' + escapeHtml(c.refdes) + '" value="' + escapeHtml(curNf) + '" />' +
                  '<button type="button" class="btn btn-xs gnd-decap-preset" data-ep-track="return_cap_preset" data-ref="' + escapeHtml(c.refdes) + '" data-nf="0">开路</button>' +
                  '<button type="button" class="btn btn-xs gnd-decap-preset" data-ep-track="return_cap_preset" data-ref="' + escapeHtml(c.refdes) + '" data-nf="22">22n</button>' +
                  '<button type="button" class="btn btn-xs gnd-decap-preset" data-ep-track="return_cap_preset" data-ref="' + escapeHtml(c.refdes) + '" data-nf="100">100n</button>' +
                  '<button type="button" class="btn btn-xs gnd-decap-preset" data-ep-track="return_cap_preset" data-ref="' + escapeHtml(c.refdes) + '" data-nf="1000">1µ</button>' +
                  (hasOvr ? '<button type="button" class="btn btn-xs btn-ghost gnd-decap-reset" data-ref="' + escapeHtml(c.refdes) + '">恢复</button>' : '') +
                '</div>' +
              '</div>'
            );
          }).join('');

      const viaListHtml = gndState.previewVias.length
        ? '<div class="field-label mono" style="margin-top:4px">' +
            gndState.previewVias.map((v, i) =>
              'V+' + (i + 1) + ' (' + fmtNum(v.x_mm, 1) + ', ' + fmtNum(v.y_mm, 1) + ' mm · Ø' + fmtNum(v.drill_mm, 2) + ') ' +
              '<button type="button" class="btn btn-xs btn-ghost gnd-prev-via-del" data-vidx="' + i + '">✕</button>'
            ).join(' ') +
          '</div>'
        : '';

      const viaBoxHtml =
        '<div class="gnd-via-preview-box">' +
          '<div class="gnd-port-head"><span class="gnd-port-name">地孔与去耦电容试算</span>' +
            '<button type="button" class="btn btn-xs btn-primary" id="btnGndRunReturnStudy" data-ep-track="return_preview"' + (gndState.returnStudyBusy ? ' disabled' : '') + '>' + (gndState.returnStudyBusy ? '预览中…' : '全频段试算') + '</button>' +
          '</div>' +
          '<div class="gnd-decap-edit-row">' +
            '<label class="gnd-mini-field"><span>X(mm)</span><input type="number" step="0.5" id="gndPrevViaX" placeholder="10.0" /></label>' +
            '<label class="gnd-mini-field"><span>Y(mm)</span><input type="number" step="0.5" id="gndPrevViaY" placeholder="5.0" /></label>' +
            '<label class="gnd-mini-field"><span>孔径</span><input type="number" step="0.05" min="0.1" id="gndPrevViaDrill" value="0.3" /></label>' +
            '<button type="button" class="btn btn-xs" id="btnGndAddPreviewVia" data-ep-track="return_add_via">+ 加孔试算</button>' +
          '</div>' +
          viaListHtml +
        '</div>';

      host.innerHTML = decapsHtml + viaBoxHtml;

      host.querySelectorAll('.gnd-decap-nf-input').forEach((el) => {
        el.addEventListener('change', () => {
          const ref = el.getAttribute('data-ref');
          const v = Number(el.value);
          if (ref && Number.isFinite(v) && v >= 0) {
            gndState.capOverridesNf[ref] = v;
            renderPortList();
            runReturnStudyPreview();
          }
        });
      });
      host.querySelectorAll('.gnd-decap-preset').forEach((el) => {
        el.addEventListener('click', () => {
          const ref = el.getAttribute('data-ref');
          const nf = Number(el.getAttribute('data-nf'));
          if (ref && Number.isFinite(nf) && nf >= 0) {
            gndState.capOverridesNf[ref] = nf;
            renderPortList();
            runReturnStudyPreview();
          }
        });
      });
      host.querySelectorAll('.gnd-decap-reset').forEach((el) => {
        el.addEventListener('click', () => {
          const ref = el.getAttribute('data-ref');
          if (ref) {
            delete gndState.capOverridesNf[ref];
            renderPortList();
            runReturnStudyPreview();
          }
        });
      });
      host.querySelectorAll('.gnd-prev-via-del').forEach((el) => {
        el.addEventListener('click', () => {
          const idx = Number(el.getAttribute('data-vidx'));
          if (Number.isInteger(idx) && idx >= 0) {
            gndState.previewVias.splice(idx, 1);
            renderPortList();
            runReturnStudyPreview();
          }
        });
      });
      const btnAddVia = $('btnGndAddPreviewVia');
      if (btnAddVia) {
        btnAddVia.addEventListener('click', () => {
          const xVal = $('gndPrevViaX').valueAsNumber;
          const yVal = $('gndPrevViaY').valueAsNumber;
          const dVal = Number(($('gndPrevViaDrill') && $('gndPrevViaDrill').value) || 0.3);
          if (!Number.isFinite(xVal) || !Number.isFinite(yVal)) {
            showBanner('请输入有效的候选地孔 X / Y 坐标 (mm)。', 'warn');
            return;
          }
          gndState.previewVias.push({ x_mm: xVal, y_mm: yVal, drill_mm: dVal > 0 ? dVal : 0.3, pad_mm: Math.max(0.6, dVal * 2) });
          renderPortList();
          runReturnStudyPreview();
        });
      }
      const btnRunRs = $('btnGndRunReturnStudy');
      if (btnRunRs) {
        btnRunRs.addEventListener('click', () => runReturnStudyPreview());
      }
    }

    function renderReturnPreviewStrip() {
      const strip = $('gndReturnPreviewStrip');
      if (!strip) return;
      const rs = gndState.returnStudyResult;
      if (!rs) {
        strip.hidden = true;
        strip.innerHTML = '';
        return;
      }
      strip.hidden = false;
      if (rs.rebuild_required) {
        strip.className = 'gnd-preview-strip is-warn';
        strip.innerHTML =
          '<strong>回流阻抗预览：需检查端口连通性</strong>' +
          '<span class="mono">' + escapeHtml(rs.error || '存在浮空端口或超出固定晶格范围') + '</span>' +
          '<span class="spacer"></span>' +
          '<button type="button" class="btn btn-xs btn-ghost" id="btnGndResetPreview">清除预览</button>';
      } else if (rs.ok) {
        strip.className = 'gnd-preview-strip';
        const ci = Math.max(0, Math.min(gndState.cursorIndex, (rs.frequencies_hz || []).length - 1));
        const curBase = rs.baseline_loop_mohm && rs.baseline_loop_mohm[ci];
        const curUpd = rs.updated_loop_mohm && rs.updated_loop_mohm[ci];
        const curSave = rs.saved_loop_mohm && rs.saved_loop_mohm[ci];
        const hitTag = rs.study_cache_hit ? '复用分解' : '首次全频段分解';
        strip.innerHTML =
          '<strong>回流阻抗预览 (' + hitTag + ' · ' + fmtNum(rs.elapsed_ms, 1) + ' ms · ' + (rs.frequencies_hz || []).length + ' 频点)</strong>' +
          '<span class="mono">激励 ' + escapeHtml(rs.preview_aggressor_id || '') + ' · 游标 |Z_loop|: ' + fmtNum(curBase, 2) + ' → ' + fmtNum(curUpd, 2) + ' mΩ (Δ ' + (curSave >= 0 ? '降 ' : '升 ') + fmtNum(Math.abs(curSave || 0), 2) + ' mΩ)</span>' +
          '<span class="mono">峰值 |Z|: ' + fmtNum(rs.peak_before_mohm, 2) + ' → ' + fmtNum(rs.peak_after_mohm, 2) + ' mΩ</span>' +
          '<span class="mono">残差 ' + (rs.max_residual != null ? Number(rs.max_residual).toExponential(1) : '--') + '</span>' +
          '<span class="spacer"></span>' +
          '<button type="button" class="btn btn-xs btn-ghost" id="btnGndResetPreview">重置预览</button>';
      }
      const btnReset = $('btnGndResetPreview');
      if (btnReset) {
        btnReset.addEventListener('click', resetReturnStudyPreview);
      }
    }

    function resetReturnStudyPreview() {
      gndState.previewPending = false;
      gndState.capOverridesNf = {};
      gndState.previewVias = [];
      gndState.previewVersion = (gndState.previewVersion || 0) + 1;
      gndState.returnStudyResult = null;
      renderPortList();
      renderReturnPreviewStrip();
      renderCurveCards();
    }

    async function runReturnStudyPreview() {
      if (!state.boardToken) return null;
      const version = gndState.previewVersion = (gndState.previewVersion || 0) + 1;
      if (gndState.returnStudyBusy) {
        gndState.previewPending = true;
        return null;
      }
      const hasEdits = Object.keys(gndState.capOverridesNf).length > 0 || gndState.previewVias.length > 0;
      if (!hasEdits) {
        resetReturnStudyPreview();
        showBanner('请先修改电容值或添加候选地孔。试算不会修改 PCB。', 'warn');
        return null;
      }
      gndState.returnStudyBusy = true;
      renderPortList();
      try {
        const fmaxMhz = Number(($('gndFmaxSelect') && $('gndFmaxSelect').value) || 300);
        const dxMm = Number(($('gndDxSelect') && $('gndDxSelect').value) || 1.5);
        const nPts = fmaxMhz >= 500 ? 41 : 33;
        const body = {
          board_token: state.boardToken,
          gnd_net: ($('gndNetSelect') && $('gndNetSelect').value) || undefined,
          f_min_khz: 10.0,
          f_max_mhz: fmaxMhz,
          n_points: nPts,
          dx_mm: dxMm,
          include_plane_capacitance: Boolean(!$('chkGndPlaneCap') || $('chkGndPlaneCap').checked),
          include_decaps: Boolean(!$('chkGndDecaps') || $('chkGndDecaps').checked),
          include_trace_mutual: Boolean(!$('chkGndTraceMutual') || $('chkGndTraceMutual').checked),
          aggressors: gndState.aggressors,
          victims: gndState.victims,
          full_sweep: true,
          capacitance_nf: gndState.capOverridesNf,
          candidate_vias: gndState.previewVias,
        };
        if (gndState.scanResult && Array.isArray(gndState.scanResult.frequencies_hz) && gndState.scanResult.frequencies_hz.length) {
          body.frequencies_hz = gndState.scanResult.frequencies_hz;
        }
        const data = await bridgeRequest('/api/v1/study/return/preview', 'POST', body, { timeoutMs: 60000 });
        if (version !== gndState.previewVersion || body.board_token !== state.boardToken) return null;
        gndState.returnStudyResult = data;
        renderReturnPreviewStrip();
        renderCurveCards();
        return data;
      } catch (err) {
        if (version !== gndState.previewVersion) return null;
        gndState.returnStudyResult = null;
        renderReturnPreviewStrip();
        renderCurveCards();
        showErrorBanner(err, '回流阻抗预览失败');
        return null;
      } finally {
        gndState.returnStudyBusy = false;
        if (gndState.previewPending) {
          gndState.previewPending = false;
          runReturnStudyPreview();
        }
        renderPortList();
      }
    }

    function pickNearestSnapshot(res, freqIndex) {
      const fs = res && res.field_snapshots;
      if (!fs || !fs.snapshots) return null;
      const avail = Array.isArray(fs.available_indices) ? fs.available_indices : [];
      if (avail.length === 0) return null;
      let best = avail[0];
      let bestDist = Math.abs(avail[0] - freqIndex);
      for (let i = 1; i < avail.length; i += 1) {
        const d = Math.abs(avail[i] - freqIndex);
        if (d < bestDist) {
          bestDist = d;
          best = avail[i];
        }
      }
      return fs.snapshots[String(best)] || null;
    }

    function syncMapLayerSelect() {
      const sel = $('gndMapLayerSelect');
      if (!sel) return;
      const res = gndState.scanResult;
      const layers = (res && Array.isArray(res.layer_names)) ? res.layer_names : [];
      if (layers.length === 0) {
        sel.innerHTML = '<option value="">无铜层</option>';
        return;
      }
      if (!gndState.mapLayer || !layers.includes(gndState.mapLayer)) {
        // Default to the layer carrying the highest DC/mid-freq share.
        const ls = res.curves && res.curves.layer_share && res.curves.layer_share.layer_series;
        let pick = layers[0];
        if (Array.isArray(ls) && ls.length > 0) {
          let bestShare = -1;
          for (let i = 0; i < ls.length; i += 1) {
            const vals = ls[i].values || [];
            const avg = vals.length ? vals.reduce((a, b) => a + Number(b || 0), 0) / vals.length : 0;
            if (avg > bestShare) { bestShare = avg; pick = ls[i].layer || layers[0]; }
          }
        }
        gndState.mapLayer = pick;
      }
      sel.innerHTML = layers.map((ln) =>
        '<option value="' + escapeHtml(ln) + '"' + (ln === gndState.mapLayer ? ' selected' : '') + '>' + escapeHtml(formatLayerDisplay(ln)) + '</option>'
      ).join('');
    }

    function renderFieldCanvas() {
      const canvas = $('gndFieldCanvas');
      if (!canvas) return;
      const wrap = canvas.parentElement;
      const rect = wrap.getBoundingClientRect();
      const cw = Math.max(200, Math.floor(rect.width));
      const ch = Math.max(120, Math.floor(rect.height));
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      if (canvas.width !== Math.floor(cw * dpr) || canvas.height !== Math.floor(ch * dpr)) {
        canvas.width = Math.floor(cw * dpr);
        canvas.height = Math.floor(ch * dpr);
      }
      const ctx = canvas.getContext('2d');
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      const bgCol = readCssVar('--pcb-bg', '');
      const boardCol = readCssVar('--pcb-board', '');
      const frameCol = readCssVar('--pcb-frame', '');
      const textCol = readCssVar('--pcb-text', '');
      const accentCol = readCssVar('--accent', '');
      const failCol = readCssVar('--verdict-fail', '');
      const passCol = readCssVar('--verdict-pass', '');
      const warnCol = readCssVar('--verdict-warn', '');

      ctx.fillStyle = bgCol;
      ctx.fillRect(0, 0, cw, ch);

      const res = gndState.scanResult;
      const snap = pickNearestSnapshot(res, gndState.cursorIndex);
      if (!res || !snap || !snap.layers) {
        ctx.fillStyle = textCol;
        ctx.font = '12px sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText('运行扫描后显示铜层 GND 频点场分布', cw / 2, ch / 2);
        if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.stampCanvasTile === 'function') {
          EpWatermark.stampCanvasTile(ctx, cw, ch);
        }
        return;
      }

      const layerObj = snap.layers[gndState.mapLayer] || snap.layers[res.layer_names[0]];
      if (!layerObj) return;
      const grid = gndState.mapMode === 'v_mv' ? layerObj.v_mv : layerObj.j_a_mm2;
      const vmax = gndState.mapMode === 'v_mv'
        ? Math.max(Number(layerObj.v_max_mv || 0), 1e-6)
        : Math.max(Number(layerObj.j_max_a_mm2 || 0), 1e-6);

      const bounds = res.field_snapshots.bounds_mm || [0, 0, 10, 10];
      const bx0 = Number(bounds[0]);
      const by0 = Number(bounds[1]);
      const bx1 = Number(bounds[2]);
      const by1 = Number(bounds[3]);
      const bw = Math.max(bx1 - bx0, 1);
      const bh = Math.max(by1 - by0, 1);

      const pad = 16;
      const scale = Math.min((cw - pad * 2) / bw, (ch - pad * 2) / bh);
      const drawW = bw * scale;
      const drawH = bh * scale;
      const ox = (cw - drawW) / 2;
      const oy = (ch - drawH) / 2;

      const worldToPx = (wx, wy) => ({
        x: ox + (wx - bx0) * scale,
        y: oy + (by1 - wy) * scale,
      });

      ctx.fillStyle = boardCol;
      ctx.fillRect(ox, oy, drawW, drawH);

      // Render copper heatmap cells
      const ny = Array.isArray(grid) ? grid.length : 0;
      const nx = ny > 0 && Array.isArray(grid[0]) ? grid[0].length : 0;
      const stops = getHeatStopsRgb();
      if (ny > 0 && nx > 0) {
        const cellW = drawW / nx;
        const cellH = drawH / ny;
        for (let r = 0; r < ny; r += 1) {
          const row = grid[r];
          const py = oy + (ny - 1 - r) * cellH;
          for (let c = 0; c < nx; c += 1) {
            const val = row[c];
            if (val == null || !Number.isFinite(Number(val))) continue;
            const norm = Math.sqrt(Math.max(0, Number(val)) / vmax);
            ctx.fillStyle = sampleInferno(stops, norm);
            ctx.fillRect(ox + c * cellW, py, cellW + 0.6, cellH + 0.6);
          }
        }
      }

      // Draw spatial profile sampling path
      const profPts = res.curves && res.curves.spatial_profile && res.curves.spatial_profile.path_points_mm;
      if (Array.isArray(profPts) && profPts.length >= 2) {
        ctx.save();
        ctx.strokeStyle = accentCol;
        ctx.lineWidth = 1.5;
        ctx.setLineDash([4, 3]);
        ctx.beginPath();
        for (let i = 0; i < profPts.length; i += 1) {
          const p = worldToPx(profPts[i][0], profPts[i][1]);
          if (i === 0) ctx.moveTo(p.x, p.y);
          else ctx.lineTo(p.x, p.y);
        }
        ctx.stroke();
        ctx.restore();
      }

      // Draw return-current flow arrows (in current density mode)
      const vecs = Array.isArray(layerObj.vectors) ? layerObj.vectors : [];
      if (gndState.mapMode === 'j_a_mm2' && vecs.length > 0) {
        ctx.save();
        ctx.strokeStyle = textCol;
        ctx.lineWidth = 1.1;
        for (let i = 0; i < Math.min(vecs.length, 48); i += 1) {
          const v = vecs[i];
          const p = worldToPx(v.x_mm, v.y_mm);
          const len = Math.max(5, Math.min(12, 5 + 7 * (v.mag / vmax)));
          const dx = v.ux * len;
          const dy = -v.uy * len;
          ctx.beginPath();
          ctx.moveTo(p.x - dx * 0.4, p.y - dy * 0.4);
          ctx.lineTo(p.x + dx * 0.6, p.y + dy * 0.6);
          ctx.stroke();
        }
        ctx.restore();
      }

      // Draw Reference 0V Anchor, Aggressors, Victims
      const drawPin = (wx, wy, fill, tag) => {
        const p = worldToPx(wx, wy);
        ctx.beginPath();
        ctx.arc(p.x, p.y, 4.5, 0, Math.PI * 2);
        ctx.fillStyle = fill;
        ctx.fill();
        ctx.strokeStyle = bgCol;
        ctx.lineWidth = 1.2;
        ctx.stroke();
        ctx.fillStyle = textCol;
        ctx.font = '11px sans-serif';
        ctx.textAlign = 'left';
        ctx.fillText(tag, p.x + 6, p.y + 4);
      };

      if (res.reference_anchor) {
        drawPin(res.reference_anchor.x_mm, res.reference_anchor.y_mm, passCol, '0V');
      }
      for (let i = 0; i < gndState.aggressors.length; i += 1) {
        const a = gndState.aggressors[i];
        if (a.enabled) drawPin(a.x_mm, a.y_mm, failCol, '源' + (i + 1));
      }
      for (let i = 0; i < gndState.victims.length; i += 1) {
        const v = gndState.victims[i];
        if (v.enabled) drawPin(v.x_mm, v.y_mm, warnCol, '敏' + (i + 1));
      }

      ctx.strokeStyle = frameCol;
      ctx.lineWidth = 1;
      ctx.strokeRect(ox, oy, drawW, drawH);

      if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.stampCanvasTile === 'function') {
        EpWatermark.stampCanvasTile(ctx, cw, ch);
      }

      if ($('gndMapReadout')) {
        $('gndMapReadout').textContent = '频点快照: ' + snap.freq_label + ' · ' + formatLayerDisplay(gndState.mapLayer);
      }
      if ($('gndMapScale')) {
        const unit = gndState.mapMode === 'v_mv' ? 'mV/A' : 'A/mm²';
        $('gndMapScale').textContent = '峰值 ' + GndCharts.fmtValAuto(vmax) + ' ' + unit;
      }
    }

    function updateCursorBadge() {
      const badge = $('gndCursorBadge');
      const res = gndState.scanResult;
      if (!badge) return;
      if (!res || !Array.isArray(res.frequencies_hz) || res.frequencies_hz.length === 0) {
        badge.textContent = '游标: --';
        return;
      }
      const f = res.frequencies_hz[Math.max(0, Math.min(res.frequencies_hz.length - 1, gndState.cursorIndex))];
      badge.textContent = '游标 f0 = ' + formatFreqFull(f);
    }

    function renderCurveCards() {
      const host = $('gndChartsHost');
      if (!host) return;
      const res = gndState.scanResult;
      if (!res || !res.curves) {
        host.innerHTML = EDS.EmptyState({
          title: state.boardToken ? '已就绪，点击右上角「运行频域与噪声扫描」' : '尚未加载 PCB 板卡',
          description: state.boardToken
            ? '将自动识别铜层 GND 攻击源与敏感端，执行 DC ~ 300 MHz 分布 R(f)+jωL+jωC 求解并生成四组同步联动工程曲线。'
            : '请先在左侧「物理」工作空间读取嘉立创 PCB 或导入本地板文件，再切换至此独立工作台。',
        });
        return;
      }

      updateCursorBadge();
      const freqs = res.frequencies_hz || [];
      const mk = res.markers || {};
      const freqMarkers = [];
      if (mk.rl_crossover_index != null) freqMarkers.push({ xIndex: mk.rl_crossover_index, label: 'f_RL 交越' });
      if (mk.srf_index != null) freqMarkers.push({ xIndex: mk.srf_index, label: '去耦 SRF' });
      if (mk.antiresonance_index != null) freqMarkers.push({ xIndex: mk.antiresonance_index, label: '谐振峰' });

      const isSingle = gndState.viewMode !== 'grid' && gndState.viewMode !== 'matrix';
      const chartW = isSingle ? 860 : 500;
      const chartH = isSingle ? 250 : 176;

      // === Matrix & Findings View ===
      if (gndState.viewMode === 'matrix') {
        const rows = Array.isArray(res.coupling_matrix) ? res.coupling_matrix : [];
        const finds = Array.isArray(res.findings) ? res.findings : [];
        const matHtml = rows.length === 0
          ? EDS.EmptyState({ title: '暂无耦合对数据' })
          : '<table class="gnd-table"><thead><tr><th>严重度</th><th>攻击源</th><th>敏感观测端</th><th class="num">直流 Z_DC</th><th class="num">峰值 |Z21|</th><th class="num">峰值频点</th><th class="num">感应地弹</th><th class="num">预算</th></tr></thead><tbody>' +
            rows.map((r) =>
              '<tr>' +
                '<td>' + severityBadgeHtml(r.severity_level) + '</td>' +
                '<td>' + escapeHtml(r.aggressor_label) + '</td>' +
                '<td>' + escapeHtml(r.victim_label) + '</td>' +
                '<td class="num">' + fmtNum(r.z_dc_mohm, 2) + ' mΩ</td>' +
                '<td class="num">' + fmtNum(r.z_peak_mohm, 2) + ' mΩ</td>' +
                '<td class="num">' + fmtNum(r.z_peak_freq_mhz, 2) + ' MHz</td>' +
                '<td class="num"><strong>' + fmtNum(r.peak_noise_mv, 2) + ' mV</strong></td>' +
                '<td class="num">' + fmtNum(r.budget_mv, 1) + ' mV</td>' +
              '</tr>'
            ).join('') +
            '</tbody></table>';

        const findHtml = finds.length === 0
          ? '<div class="gnd-port-meta">当前扫描配置下，所有已启用的敏感端地弹均在预算范围内。</div>'
          : finds.map((f) =>
              '<div class="gnd-finding-item sev-' + escapeHtml(f.severity_level || 'warn') + '">' +
                '<div class="gnd-port-head">' +
                  severityBadgeHtml(f.severity_level) +
                  '<span class="gnd-port-name">' + escapeHtml(f.title) + '</span>' +
                  '<span class="mono">' + escapeHtml(f.measured + ' / ' + f.limit) + '</span>' +
                '</div>' +
                '<div class="gnd-port-meta">' + escapeHtml(f.explanation || '') + '</div>' +
                '<div class="cell-fix">建议：' + escapeHtml(f.fix_suggestion || '') + '</div>' +
              '</div>'
            ).join('');

        const local = res.local_returns || [];
        const localHtml = !local.length ? '' : '<section><h3 class="gnd-pane-title">局部回流 · 单颗缝合孔试算（正值表示下降）</h3>' +
          '<table class="gnd-table"><thead><tr><th>信号与候选孔 (mm)</th><th>频率</th><th>等效 L (nH)</th><th>局部 |Z21| (mΩ)</th><th>位移电流 (mA/A)</th></tr></thead><tbody>' +
          local.map((r) => {
            const change = (key, delta) => !r.before ? '—' : fmtNum(r.before[key], 3) +
              (r.after ? ' → ' + fmtNum(r.after[key], 3) + (delta == null ? '' : ' (Δ ' + fmtNum(delta, 3) + ')') : '');
            return '<tr><td>' + escapeHtml(r.net + ' · ' + r.layer) + '<br>' +
              (r.suggested_stitching_via_mm || []).map((x) => fmtNum(x, 2)).join(', ') +
              (r.reason ? '<br>无法比较 · ' + escapeHtml(r.reason) : '') + '</td><td>' +
              fmtNum(r.frequency_hz / 1e6, 3) + ' MHz</td><td>' + change('loop_nh', r.saved_loop_nh) +
              (r.before && r.before.loop_nh < 0 ? '（容性）' : '') + '</td><td>' +
              change('transfer_mohm', r.saved_transfer_mohm) + '</td><td>' +
              change('displacement_ma_per_a') + '</td></tr>';
          }).join('') + '</tbody></table></section>';
        host.innerHTML = '<div class="gnd-matrix-wrap">' + localHtml +
          '<section><h3 class="gnd-pane-title">攻击源 × 敏感端公共阻抗与地弹耦合矩阵</h3>' + matHtml + '</section>' +
          '<section><h3 class="gnd-pane-title">自动诊断与降噪建议</h3>' + findHtml + '</section>' +
        '</div>';
        return;
      }

      // === Curve Group 1 (Core): Layer/Via Return Share (%) + R(f)/ωL(f)/(ωC)⁻¹ Crossover ===
      const ls = res.curves.layer_share || {};
      const ic = res.curves.impedance_components || {};
      const shareSeries = (ls.layer_series || []).concat((ls.shunt_series || []).filter((s) =>
        Array.isArray(s.values) && s.values.some((v) => Number(v) > 0.1)
      ));
      const shareChartHtml = GndCharts.render({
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
        height: gndState.group1Sub === 'dual' && !isSingle ? 132 : chartH,
        interactiveFreq: true,
      });
      const compChartHtml = GndCharts.render({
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
        height: gndState.group1Sub === 'dual' && !isSingle ? 132 : chartH,
        interactiveFreq: true,
      });

      const g1Body = gndState.group1Sub === 'layers'
        ? shareChartHtml
        : (gndState.group1Sub === 'components'
            ? compChartHtml
            : '<div class="gnd-dual-stack">' + shareChartHtml + compChartHtml + '</div>');

      const card1 =
        '<article class="gnd-curve-card is-core">' +
          '<div class="gnd-curve-head">' +
            '<span class="gnd-curve-title">组1 · 各铜层/过孔回流分流占比 (%) &amp; R/ωL/(ωC)⁻¹ 交越</span>' +
            '<div class="gnd-curve-actions">' +
              '<button type="button" class="gnd-subtab' + (gndState.group1Sub === 'dual' ? ' active' : '') + '" data-g1sub="dual">双联</button>' +
              '<button type="button" class="gnd-subtab' + (gndState.group1Sub === 'layers' ? ' active' : '') + '" data-g1sub="layers">分流%</button>' +
              '<button type="button" class="gnd-subtab' + (gndState.group1Sub === 'components' ? ' active' : '') + '" data-g1sub="components">交越</button>' +
              '<button type="button" class="btn btn-xs" data-focus-view="' + (gndState.viewMode === 'group1' ? 'grid' : 'group1') + '">' + (gndState.viewMode === 'group1' ? '还原' : '放大') + '</button>' +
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
      const card2 =
        '<article class="gnd-curve-card">' +
          '<div class="gnd-curve-head">' +
            '<span class="gnd-curve-title">组2 · 端口自阻抗 |Z11(f)| 与跨端转移阻抗 |Z21(f)| 谐振谱</span>' +
            '<div class="gnd-curve-actions">' +
              '<button type="button" class="btn btn-xs" data-focus-view="' + (gndState.viewMode === 'group2' ? 'grid' : 'group2') + '">' + (gndState.viewMode === 'group2' ? '还原' : '放大') + '</button>' +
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
      const minBudget = vicSeries.length
        ? Math.min.apply(null, vicSeries.map((s) => Number(s.budget_mv || 25)))
        : null;
      const waves = (res.time_domain && res.time_domain.waveforms) || [];
      const wave = waves[gndState.waveIndex] || waves[0];
      const sub3 = !wave && gndState.group3Sub === 'time' ? 'spectrum' : gndState.group3Sub;
      const g3Html = sub3 === 'time'
        ? '<select aria-label="地弹波形端口对" id="gndWavePair">' +
          waves.map((w, i) => '<option value="' + i + '"' + (w === wave ? ' selected' : '') + '>' + escapeHtml(w.label) + '</option>').join('') +
          '</select>' + GndCharts.render({
            chartId: 'gnd_bounce_time', ariaLabel: '单周期带限地弹波形',
            xValues: wave.time_ns, xScale: 'linear', xFormat: 'num', xUnit: '时间 (ns)',
            yScale: 'linear', yUnit: 'mV', width: chartW, height: chartH, interactiveFreq: false,
            cursorIndex: wave.time_ns.indexOf(wave.peak_time_ns),
            series: [{ id: 'v_bounce', label: '峰值处地弹', values: wave.v_bounce_mv }],
          }) + '<div class="gnd-port-meta mono">|峰值| ' + fmtNum(wave.peak_abs_mv, 3) +
          ' mV @ ' + fmtNum(wave.peak_time_ns, 3) + ' ns · 峰峰值 ' + fmtNum(wave.peak_to_peak_mv, 3) +
          ' mV · ' + fmtNum(wave.bandwidth_hz / 1e6, 2) + ' MHz' + (wave.includes_dc ? ' · 含直流' : ' · 仅交流') + '</div>'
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
            series: trc.series || [],
            threshold: minBudget != null ? { value: minBudget, label: '敏感端预算 ' + minBudget + ' mV' } : null,
            width: chartW,
            height: chartH,
            interactiveFreq: false,
          })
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
            series: vicSeries,
            markers: freqMarkers,
            threshold: minBudget != null ? { value: minBudget, label: '敏感端预算 ' + minBudget + ' mV' } : null,
            cursorIndex: gndState.cursorIndex,
            width: chartW,
            height: chartH,
            interactiveFreq: true,
          });

      const card3 =
        '<article class="gnd-curve-card">' +
          '<div class="gnd-curve-head">' +
            '<span class="gnd-curve-title">组3 · 敏感端地弹</span>' +
            '<div class="gnd-curve-actions">' +
              (wave ? '<button type="button" class="gnd-subtab' + (sub3 === 'time' ? ' active' : '') + '" data-g3sub="time">时域波形</button>' : '') +
              '<button type="button" class="gnd-subtab' + (sub3 === 'spectrum' ? ' active' : '') + '" data-g3sub="spectrum">地弹频谱</button>' +
              '<button type="button" class="gnd-subtab' + (gndState.group3Sub === 'tr_sweep' ? ' active' : '') + '" data-g3sub="tr_sweep">t_r 扫描</button>' +
              '<button type="button" class="btn btn-xs" data-focus-view="' + (gndState.viewMode === 'group3' ? 'grid' : 'group3') + '">' + (gndState.viewMode === 'group3' ? '还原' : '放大') + '</button>' +
            '</div>' +
          '</div>' +
          '<div class="gnd-curve-body">' + g3Html + '</div>' +
        '</article>';

      // === Curve Group 4: Spatial Profile along Return Path (DC vs Crossover vs High-Freq) ===
      const sp = res.curves.spatial_profile || {};
      const spSeries = gndState.group4Sub === 'current'
        ? (sp.current_density_series || [])
        : (sp.voltage_mv_series || []);
      const card4 =
        '<article class="gnd-curve-card">' +
          '<div class="gnd-curve-head">' +
            '<span class="gnd-curve-title" title="' + escapeHtml(sp.path_label || '') + '">组4 · 空间剖面 (' + escapeHtml(sp.path_label || '源→敏感端') + ')</span>' +
            '<div class="gnd-curve-actions">' +
              '<button type="button" class="gnd-subtab' + (gndState.group4Sub === 'voltage' ? ' active' : '') + '" data-g4sub="voltage">地弹 |V(s)|</button>' +
              '<button type="button" class="gnd-subtab' + (gndState.group4Sub === 'current' ? ' active' : '') + '" data-g4sub="current">电流 |J(s)|</button>' +
              '<button type="button" class="btn btn-xs" data-focus-view="' + (gndState.viewMode === 'group4' ? 'grid' : 'group4') + '">' + (gndState.viewMode === 'group4' ? '还原' : '放大') + '</button>' +
            '</div>' +
          '</div>' +
          '<div class="gnd-curve-body">' +
            GndCharts.render({
              chartId: 'gnd_spatial_prof',
              ariaLabel: '沿地回流路径空间电位与电流密度剖面曲线',
              xValues: sp.distances_mm || [],
              xScale: 'linear',
              xFormat: 'num',
              xUnit: '路径距离 (mm)',
              yScale: 'linear',
              yUnit: gndState.group4Sub === 'current' ? 'A/mm²' : 'mV/A',
              yMin: 0,
              series: spSeries,
              width: chartW,
              height: chartH,
              interactiveFreq: false,
            }) +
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
        renderCurveCards();
      });
      // Bind card sub-toggles & zoom buttons
      host.querySelectorAll('[data-g1sub]').forEach((b) => {
        b.addEventListener('click', () => { gndState.group1Sub = b.getAttribute('data-g1sub'); renderCurveCards(); });
      });
      host.querySelectorAll('[data-g3sub]').forEach((b) => {
        b.addEventListener('click', () => { gndState.group3Sub = b.getAttribute('data-g3sub'); renderCurveCards(); });
      });
      host.querySelectorAll('[data-g4sub]').forEach((b) => {
        b.addEventListener('click', () => { gndState.group4Sub = b.getAttribute('data-g4sub'); renderCurveCards(); });
      });
      host.querySelectorAll('[data-focus-view]').forEach((b) => {
        b.addEventListener('click', () => {
          setViewMode(b.getAttribute('data-focus-view') || 'grid');
        });
      });

      // Bind synchronized frequency cursor clicks across all frequency-domain SVG charts
      host.querySelectorAll('[data-gnd-freq-hit="1"]').forEach((rectEl) => {
        rectEl.addEventListener('click', (ev) => {
          const idx = GndCharts.clientXToFreqIndex(rectEl, ev.clientX, freqs);
          setCursorIndex(idx);
        });
      });
    }

    function setCursorIndex(idx) {
      const res = gndState.scanResult;
      if (!res || !Array.isArray(res.frequencies_hz) || res.frequencies_hz.length === 0) return;
      gndState.cursorIndex = Math.max(0, Math.min(res.frequencies_hz.length - 1, Number(idx) || 0));
      renderReturnPreviewStrip();
      renderCurveCards();
      renderFieldCanvas();
    }

    function setViewMode(mode) {
      gndState.viewMode = mode || 'grid';
      const tabs = $('gndViewTabs');
      if (tabs) {
        tabs.querySelectorAll('[data-gview]').forEach((b) => {
          const act = b.getAttribute('data-gview') === gndState.viewMode;
          b.classList.toggle('active', act);
          b.setAttribute('aria-selected', act ? 'true' : 'false');
        });
      }
      renderCurveCards();
    }

    function renderAll() {
      populateGndNetAndCatalog();
      renderKpis();
      renderPortList();
      renderReturnPreviewStrip();
      syncMapLayerSelect();
      renderCurveCards();
      renderFieldCanvas();
      updateRailState();
      setBusy(gndState.busy);
    }

    async function runAutoIdentify(opts) {
      const o = opts || {};
      if (!state.boardToken) {
        renderAll();
        return null;
      }
      setBusy(true, '正在自动识别端口…');
      try {
        const netVal = $('gndNetSelect') && !o.resetNet ? $('gndNetSelect').value : '';
        const payload = { board_token: state.boardToken };
        if (netVal) payload.gnd_net = netVal;
        const data = await bridgeRequest('/api/v1/gnd-return/identify', 'POST', payload, { timeoutMs: 15000 });
        if (payload.board_token !== state.boardToken) return null;
        gndState.scanResult = null;
        resetReturnStudyPreview();
        gndState.identifiedToken = state.boardToken;
        gndState.ident = data;
        gndState.aggressors = Array.isArray(data.aggressors) ? data.aggressors.map((a) => Object.assign({}, a)) : [];
        gndState.victims = Array.isArray(data.victims) ? data.victims.map((v) => Object.assign({}, v)) : [];
        gndState.decaps = Array.isArray(data.decaps) ? data.decaps.map((d) => Object.assign({}, d)) : [];
        gndState.portsDirty = false;
        if ($('gndMeshInfo')) {
          $('gndMeshInfo').textContent =
            '主地 ' + data.primary_gnd_net + ' · 攻击源 ' + gndState.aggressors.length +
            ' · 敏感端 ' + gndState.victims.length + ' · 去耦 ' + gndState.decaps.length;
        }
        renderAll();
        if (o.autoScan) {
          await runScan({ forceRefresh: false });
        }
        return data;
      } catch (err) {
        showErrorBanner(err, '自动识别地回流噪声端口失败');
        return null;
      } finally {
        setBusy(false);
      }
    }

    async function runScan(opts) {
      const o = opts || {};
      if (!state.boardToken) {
        showBanner('请先在「物理」工作空间读取当前 PCB。', 'warn');
        return null;
      }
      if (!gndState.ident || gndState.identifiedToken !== state.boardToken) {
        await runAutoIdentify({ resetNet: true, autoScan: false });
      }
      setBusy(true, '2.5D 频域扫描中…');
      try {
        const fmaxMhz = Number(($('gndFmaxSelect') && $('gndFmaxSelect').value) || 300);
        const dxMm = Number(($('gndDxSelect') && $('gndDxSelect').value) || 1.5);
        const nPts = fmaxMhz >= 500 ? 41 : 33;
        const body = {
          board_token: state.boardToken,
          gnd_net: ($('gndNetSelect') && $('gndNetSelect').value) || undefined,
          f_min_khz: 10.0,
          f_max_mhz: fmaxMhz,
          n_points: nPts,
          dx_mm: dxMm,
          include_plane_capacitance: Boolean(!$('chkGndPlaneCap') || $('chkGndPlaneCap').checked),
          include_decaps: Boolean(!$('chkGndDecaps') || $('chkGndDecaps').checked),
          include_trace_mutual: Boolean(!$('chkGndTraceMutual') || $('chkGndTraceMutual').checked),
          aggressors: gndState.aggressors,
          victims: gndState.victims,
          force_refresh: Boolean(o.forceRefresh),
        };
        const data = await bridgeRequest('/api/v1/gnd-return/scan', 'POST', body, { timeoutMs: 60000 });
        if (body.board_token !== state.boardToken) return null;
        resetReturnStudyPreview();
        gndState.scanResult = data;
        const waves = (data.time_domain && data.time_domain.waveforms) || [];
        gndState.waveIndex = waves.reduce((best, w, i) => w.peak_abs_mv > waves[best].peak_abs_mv ? i : best, 0);
        gndState.portsDirty = false;
        gndState.cursorIndex = (data.markers && data.markers.default_cursor_index != null)
          ? Number(data.markers.default_cursor_index)
          : 0;
        if ($('gndMeshInfo') && data.grid) {
          $('gndMeshInfo').textContent =
            '网格 dx=' + fmtNum(data.grid.dx_mm, 2) + ' mm · GND ' + data.grid.active_gnd_cells +
            ' 格 · 腔体 ' + data.grid.active_cavity_cells + ' 格' + (data.cache_hit ? ' (缓存)' : '');
        }
        renderAll();
        return data;
      } catch (err) {
        showErrorBanner(err, '铜层 GND 频域与噪声扫描失败');
        return null;
      } finally {
        setBusy(false);
      }
    }

    function exportCsv() {
      const res = gndState.scanResult;
      if (!res || !Array.isArray(res.frequencies_hz)) return;
      const waves = (res.time_domain && res.time_domain.waveforms) || [];
      if (gndState.group3Sub === 'time' && gndState.viewMode === 'group3' && waves.length) {
        const wave = waves[gndState.waveIndex] || waves[0];
        const lines = ['time_ns,v_bounce_mv'].concat(wave.time_ns.map((t, i) => t + ',' + wave.v_bounce_mv[i]));
        downloadTextBlob(lines.join('\n') + '\n', 'eprjphys_ground_bounce.csv', 'text/csv;charset=utf-8');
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
        showBanner('已导出地回流频扫曲线 CSV（共 ' + freqs.length + ' 频点）。', 'ok');
      }
    }

    function handleAddPortFromPad() {
      const sel = $('gndAddPadSelect');
      const ident = gndState.ident;
      if (!sel || !ident || !Array.isArray(ident.gnd_pads_catalog)) return;
      const idx = Number(sel.value);
      if (!Number.isInteger(idx) || idx < 0 || idx >= ident.gnd_pads_catalog.length) {
        showBanner('请先在下拉框中选择一个 GND 焊盘。', 'warn');
        return;
      }
      const pad = ident.gnd_pads_catalog[idx];
      if (gndState.consoleTab === 'aggressors') {
        gndState.aggressors.push({
          port_id: 'agg_manual_' + pad.refdes + '_' + pad.pin + '_' + Date.now(),
          label: pad.label + ' 手动注入源',
          kind: 'custom',
          layer: pad.layer,
          x_mm: pad.x_mm,
          y_mm: pad.y_mm,
          refdes: pad.refdes,
          pin: pad.pin,
          associated_net: ident.primary_gnd_net,
          enabled: true,
          waveform: 'trapezoid',
          current_peak_a: 0.5,
          fundamental_mhz: 1.0,
          rise_time_ns: 5.0,
          duty_cycle: 0.5,
          confidence: 1.0,
          reason: '手动添加的 GND 注入端',
        });
      } else if (gndState.consoleTab === 'victims') {
        gndState.victims.push({
          port_id: 'vic_manual_' + pad.refdes + '_' + pad.pin + '_' + Date.now(),
          label: pad.label + ' 手动观测端',
          kind: 'custom',
          layer: pad.layer,
          x_mm: pad.x_mm,
          y_mm: pad.y_mm,
          refdes: pad.refdes,
          pin: pad.pin,
          associated_net: ident.primary_gnd_net,
          enabled: true,
          noise_budget_mv: 15.0,
          confidence: 1.0,
          reason: '手动添加的敏感观测端',
        });
      }
      gndState.portsDirty = true;
      populateGndNetAndCatalog();
      renderPortList();
    }

    function open(opts) {
      const o = opts || {};
      const wasOpen = gndState.open;
      gndState.open = true;
      updateRailState();
      renderAll();
      if (!wasOpen && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.trackWorkspaceSwitch === 'function') {
        const prevWs = (typeof Router !== 'undefined' && Router && typeof Router.current === 'function')
          ? Router.current()
          : 'physics';
        EpTelemetry.trackWorkspaceSwitch(prevWs, 'gnd_return', o.focusSplitNet ? 'split_link' : 'rail');
      }
      if (state.boardToken && (!gndState.ident || gndState.identifiedToken !== state.boardToken)) {
        runAutoIdentify({ resetNet: true, autoScan: true });
      } else if (state.boardToken && !gndState.scanResult && !gndState.busy) {
        runScan({ forceRefresh: false });
      } else if (o.focusSplitNet && gndState.scanResult) {
        showBanner('已切换至地回流独立面板，可查看 ' + o.focusSplitNet + ' 所在铜层的频域回流收拢曲线。', 'info');
      }
    }

    function close() {
      if (!gndState.open) return;
      gndState.open = false;
      updateRailState();
    }

    function bind() {
      const railBtn = $('btnRailGndReturn');
      if (railBtn) {
        railBtn.addEventListener('click', () => open());
      }
      if ($('btnGndRunScan')) {
        $('btnGndRunScan').addEventListener('click', () => runScan({ forceRefresh: gndState.portsDirty }));
      }
      if ($('btnGndAutoIdentify')) {
        $('btnGndAutoIdentify').addEventListener('click', () => runAutoIdentify({ resetNet: false, autoScan: false }));
      }
      if ($('btnGndExportCsv')) {
        $('btnGndExportCsv').addEventListener('click', exportCsv);
      }
      if ($('btnGndToggleConsole')) {
        $('btnGndToggleConsole').addEventListener('click', () => {
          gndState.consoleCollapsed = !gndState.consoleCollapsed;
          const wb = $('gndWbBody');
          if (wb) wb.classList.toggle('left-collapsed', gndState.consoleCollapsed);
          $('btnGndToggleConsole').textContent = gndState.consoleCollapsed ? '展开控制台' : '收起控制台';
          renderCurveCards();
        });
      }
      if ($('gndNetSelect')) {
        $('gndNetSelect').addEventListener('change', () => runAutoIdentify({ resetNet: false, autoScan: true }));
      }
      if ($('btnGndAddPort')) {
        $('btnGndAddPort').addEventListener('click', handleAddPortFromPad);
      }
      const cTabs = $('gndConsoleTabs');
      if (cTabs) {
        cTabs.querySelectorAll('[data-gtab]').forEach((b) => {
          b.addEventListener('click', () => {
            gndState.consoleTab = b.getAttribute('data-gtab') || 'aggressors';
            cTabs.querySelectorAll('[data-gtab]').forEach((x) => {
              const act = x === b;
              x.classList.toggle('active', act);
              x.setAttribute('aria-selected', act ? 'true' : 'false');
            });
            renderPortList();
          });
        });
      }
      const vTabs = $('gndViewTabs');
      if (vTabs) {
        vTabs.querySelectorAll('[data-gview]').forEach((b) => {
          b.addEventListener('click', () => setViewMode(b.getAttribute('data-gview') || 'grid'));
        });
      }
      if ($('gndMapLayerSelect')) {
        $('gndMapLayerSelect').addEventListener('change', () => {
          gndState.mapLayer = $('gndMapLayerSelect').value;
          renderFieldCanvas();
        });
      }
      if ($('gndMapModeSelect')) {
        $('gndMapModeSelect').addEventListener('change', () => {
          gndState.mapMode = $('gndMapModeSelect').value;
          renderFieldCanvas();
        });
      }
      if ($('btnGndJumpDc')) {
        $('btnGndJumpDc').addEventListener('click', () => setCursorIndex(0));
      }
      if ($('btnGndJumpRl')) {
        $('btnGndJumpRl').addEventListener('click', () => {
          const mk = gndState.scanResult && gndState.scanResult.markers;
          if (mk && mk.rl_crossover_index != null) setCursorIndex(mk.rl_crossover_index);
        });
      }
      if ($('btnGndJumpRes')) {
        $('btnGndJumpRes').addEventListener('click', () => {
          const mk = gndState.scanResult && gndState.scanResult.markers;
          if (mk && mk.antiresonance_index != null) setCursorIndex(mk.antiresonance_index);
        });
      }

      // Close standalone GND workbench whenever the user switches back to any of the 5 workspaces.
      Bus.on('navigate', () => {
        if (gndState.open) close();
      });

      // Keep in sync when a new board is loaded.
      Bus.on('context', () => {
        if (gndState.open && state.boardToken && gndState.identifiedToken !== state.boardToken && !gndState.busy) {
          runAutoIdentify({ resetNet: true, autoScan: true });
        } else if (gndState.open) {
          setBusy(gndState.busy);
        }
      });

      window.addEventListener('resize', () => {
        if (gndState.open) renderFieldCanvas();
      });
    }

    return {
      bind,
      open,
      close,
      isOpen: () => gndState.open,
      renderFieldCanvas,
      runAutoIdentify,
      runScan,
      setCursorIndex,
    };
  })();
