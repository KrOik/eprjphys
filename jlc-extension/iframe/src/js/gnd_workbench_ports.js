  // ===== GND Workbench Port Catalog, KPIs, Port Editor & Return Preview Strip =====
  const GndWorkbenchPorts = (() => {
    const KIND_LABELS = {
      switching_power: '开关电源',
      high_speed_io: '高速驱动',
      transient_load: '瞬态负载',
      motor_driver: '电机/H桥驱动',
      gate_driver: '栅极驱动',
      class_d_audio: 'D类功放',
      relay_driver: '继电器/电磁阀',
      clock_osc: '时钟/晶振源',
      analog_ref: '模拟敏感',
      clock_pll: '时钟/晶振',
      connector_cm: '接口共模',
      digital_ref: '芯片参考地',
      custom: '自定义',
    };

    const CONFIDENCE_LABELS = {
      high: '默认识别',
      medium: '自动识别',
      low: '候选',
    };

    const LOCAL_RETURN_REASON_LABELS = {
      missing_reference_transition: '缺少参考层切换信息',
      no_local_reference: '局部无有效参考平面',
      unresolved_image_ports: '镜像回流端口重合或未解析',
      no_ground_probe: '缺少地平面观测探针',
      probe_outside_copper: '观测探针超出地铜皮范围',
      floating_reference: '参考平面处于浮空状态',
      not_ground_stitch: '候选孔非当前地网络',
      insufficient_ground_contacts: '可用地层铜皮不足（需≥2层有效重叠）',
      candidate_obstructed: '候选孔位置被异网铜皮或已有过孔阻挡',
      unresolved_via_contacts: '无法建立完整层间过孔接触',
      too_many_via_contacts: '候选孔接触节点过多',
      floating_via_contact: '候选孔接触到浮空地孤岛',
      ill_conditioned_via: '候选孔矩阵病态无法求解',
      unbalanced_via: '候选孔电流平衡校验未通过',
    };

    function resolveDeps(deps) {
      if (deps && typeof deps === 'object') return deps;
      return {
        $: typeof $ === 'function' ? $ : () => null,
        state: typeof state !== 'undefined' ? state : {},
        gndState: {},
        EDS: typeof EDS !== 'undefined' ? EDS : {},
        EpProvenance: typeof EpProvenance !== 'undefined' ? EpProvenance : null,
        escapeHtml: typeof escapeHtml === 'function' ? escapeHtml : String,
        fmtNum: typeof fmtNum === 'function' ? fmtNum : (v, d = 2) => Number(v ?? 0).toFixed(d),
        showBanner: typeof showBanner === 'function' ? showBanner : () => {},
        updateText: () => {},
        scheduleField: () => {},
        getDefaultTrialViaSpec: () => ({ drill_mm: 0.3, pad_mm: 0.5 }),
        trialGrid: () => null,
        describeTrialVia: v => '(' + v.x_mm + ', ' + v.y_mm + ') mm',
        hasViaData: () => false,
        runReturnStudyPreview: () => {},
        resetReturnStudyPreview: () => {},
      };
    }

    function gndProvPill(source, confidence, basis, extraLabel, deps) {
      const d = deps && typeof deps === 'object' ? deps : null;
      const provMod = d ? d.EpProvenance : (typeof EpProvenance !== 'undefined' ? EpProvenance : null);
      if (provMod && typeof provMod.pillHtml === 'function') {
        return provMod.pillHtml({ source, confidence, basis }, extraLabel ? { label: extraLabel } : {});
      }
      const esc = (d && typeof d.escapeHtml === 'function') ? d.escapeHtml : (typeof escapeHtml === 'function' ? escapeHtml : String);
      const src = String(source || '').trim().toLowerCase();
      if (!src && !extraLabel) return '';
      const map = {
        user: ['手动', 'ep-prov-user'],
        datasheet_catalog: ['手动校验', 'ep-prov-datasheet'],
        interface_profile: ['接口规范', 'ep-prov-derived'],
        power_tree_derived: ['功率树', 'ep-prov-derived'],
        board_attribute: ['板卡拓扑', 'ep-prov-derived'],
        package_template: ['封装估算', 'ep-prov-assumed'],
        heuristic_default: ['默认试算', 'ep-prov-assumed'],
      };
      const [lbl, cls] = map[src] || [extraLabel || '默认试算', 'ep-prov-assumed'];
      const title = ['来源：' + lbl, basis || ''].filter(Boolean).join(' · ');
      return '<span class="ep-prov-pill ' + cls + '" title="' + esc(title) + '">' + esc(extraLabel || lbl) + '</span>';
    }

    function resolveAggConfidenceLevel(a) {
      if (!a || typeof a !== 'object') return 'low';
      const lvl = String(a.confidence_level || '').trim().toLowerCase();
      if (lvl === 'high' || lvl === 'medium' || lvl === 'low') return lvl;
      const score = Number(a.confidence);
      if (Number.isFinite(score) && score >= 0.85) return 'high';
      if (Number.isFinite(score) && score >= 0.70) return 'medium';
      return 'low';
    }

    function localizeLocalReturnReason(reason) {
      const key = String(reason || '').trim();
      if (!key) return '';
      if (Object.prototype.hasOwnProperty.call(LOCAL_RETURN_REASON_LABELS, key)) {
        return LOCAL_RETURN_REASON_LABELS[key];
      }
      return key;
    }

    function previewContext(gndState) {
      const viaCount = gndState.previewVias?.length || 0;
      const capCount = new Set([
        ...Object.keys(gndState.capOverridesNf || {}),
        ...Object.keys(gndState.capEsrOverridesMohm || {}),
        ...Object.keys(gndState.capEslOverridesNh || {}),
      ]).size;
      const title = viaCount && capCount ? '地回流过孔与去耦电容试算失败'
        : viaCount ? '地回流过孔补偿试算失败' : '去耦电容试算失败';
      return { viaCount, capCount, title };
    }

    function formatReturnPreviewError(rs, hasVias = true, hasCaps = !hasVias) {
      const raw = String(
        rs?.error || rs?.user_message || rs?.message || rs?.technical_detail || ''
      ).trim();
      const numerical = /residual|converge|singular|ill-conditioned|nonfinite|KCL|未收敛|残差|病态/i.test(raw);
      if (/unbound capacitor port|capacitor port|mounting pair|cavity|enabled capacitor/i.test(raw)) {
        return '修改的电容端口未接入当前扫频网格，请确认已启用去耦电容并核对连接后重新扫频。';
      }
      if (hasVias && hasCaps && numerical) {
        return '联合试算未通过数值校验，请分别核对去耦电容参数和候选地孔落点后重新试算。';
      }
      if (!hasVias) {
        return numerical
          ? '去耦电容局部求解未收敛，请核对容值及寄生参数，重新扫频后再试算。'
          : '请核对去耦电容参数与连接，重新运行频域扫描后再试算。';
      }
      if (!rs || typeof rs !== 'object') return '地回流过孔补偿试算失败，请调整落点位置后重试。';
      const code = String(rs.error_code || rs.code || '').trim().toUpperCase();
      if (/outside the existing mesh|needs new copper|outside the study lattice/i.test(raw)) {
        return '候选地孔坐标未命中有效铺铜/焊盘网格，请调整坐标或直接在铜区点击放置';
      }
      if (/changes the active island|floating/i.test(raw)) {
        return '落点涉及浮空孤岛或改变了有效连通域，请在主参考地连续铜皮区域内放置候选地孔。';
      }
      if (/belongs to another net/i.test(raw)) {
        return '候选地孔归属网络与当前目标地网络不一致，请检查地网络选择。';
      }
      if (numerical) {
        return '该落点局部求解未收敛或矩阵病态，请略微调整候选地孔坐标后重试。';
      }
      if (/remeshing/i.test(raw)) {
        return '修改超出当前固定网格范围，请重新运行频域扫描后再试算。';
      }
      if (rs.rebuild_required || code === 'REBUILD_REQUIRED') {
        return '候选地孔坐标未命中有效铺铜/焊盘网格，请调整坐标或直接在铜区点击放置';
      }
      if (raw && /[\u4e00-\u9fff]/.test(raw)) return raw;
      return '地回流过孔补偿试算未通过，请调整落点至有效参考地铜皮内后重试。';
    }

    function isReturnPreviewDomainError(err) {
      if (!err || typeof err !== 'object') return false;
      const code = String(err.error_code || err.code || '').trim().toUpperCase();
      if (err.rebuild_required || code === 'REBUILD_REQUIRED') return true;
      const raw = String(err.error || err.user_message || err.message || err.technical_detail || '');
      return /outside the existing mesh|needs new copper|outside the study lattice|changes the active island|floating|belongs to another net|residual|converge|singular|ill-conditioned|nonfinite|KCL|remeshing|capacitor port|mounting pair|cavity|未收敛|残差|病态/i.test(raw);
    }

    function padCatalogPriority(pad) {
      const ref = String((pad && (pad.refdes || pad.label)) || '').trim();
      if (/^(U|J|CN|USB|FPC)(?:[^A-Za-z]|$)/i.test(ref) || /^(U|J|CN|USB|FPC)\d/i.test(ref)) return 0;
      if (/^(IC|CON|HDMI|ETH|RJ|BTB|PCIE|SD|SIM|P|VR|Q|SW|Y|X)\d/i.test(ref)) return 1;
      if (/^(L|FB|D|TP|R)\d/i.test(ref)) return 2;
      if (/^C\d/i.test(ref)) return 3;
      return 4;
    }

    function populateGndNetAndCatalog(deps) {
      const d = resolveDeps(deps);
      const { $, state, gndState, escapeHtml: esc } = d;
      const ident = gndState.ident;
      const netSel = $('gndNetSelect');
      if (netSel) {
        if (!ident || !Array.isArray(ident.gnd_nets) || ident.gnd_nets.length === 0) {
          const hint = !state.boardToken ? '未读取' : gndState.identifyRun ? '识别地网络中…' : '待识别地网络';
          netSel.innerHTML = '<option value="">' + hint + '</option>';
          netSel.disabled = true;
          netSel.title = hint;
        } else {
          netSel.disabled = false;
          netSel.innerHTML = ident.gnd_nets.map((n) =>
            '<option value="' + esc(n) + '" title="' + esc(n) + '"' + (n === ident.primary_gnd_net ? ' selected' : '') + '>' + esc(n) + '</option>'
          ).join('');
          netSel.title = netSel.value || ident.primary_gnd_net || '目标地网络';
        }
      }

      const padSel = $('gndAddPadSelect');
      if (padSel) {
        const pads = (ident && Array.isArray(ident.gnd_pads_catalog)) ? ident.gnd_pads_catalog : [];
        if (pads.length === 0) {
          padSel.innerHTML = '<option value="" title="无可选 GND 焊盘（支持坐标点）">无可选 GND 焊盘（支持坐标点）</option>';
          padSel.title = '无可选 GND 焊盘（支持坐标点）';
        } else {
          const MAX_PAD_OPTIONS = 300;
          let displayEntries;
          if (pads.length > MAX_PAD_OPTIONS) {
            displayEntries = pads
              .map((p, i) => ({ pad: p, idx: i, prio: padCatalogPriority(p) }))
              .sort((a, b) => (a.prio - b.prio) || (a.idx - b.idx))
              .slice(0, MAX_PAD_OPTIONS);
          } else {
            displayEntries = pads.map((p, i) => ({ pad: p, idx: i }));
          }
          const promptText = pads.length > MAX_PAD_OPTIONS
            ? '选择 GND 焊盘手动添加（优先展示前 ' + MAX_PAD_OPTIONS + ' 个芯片/接口焊盘）…'
            : '选择 GND 焊盘手动添加…';
          padSel.innerHTML = '<option value="" title="' + esc(promptText) + '">' + esc(promptText) + '</option>' +
            displayEntries.map(({ pad: p, idx }) => {
              const txt = p.label + ' · ' + p.layer + ' (' + p.x_mm + ', ' + p.y_mm + ' mm)';
              return '<option value="' + idx + '" title="' + esc(txt) + '">' + esc(txt) + '</option>';
            }).join('');
          padSel.title = '选择 GND 焊盘手动添加端口';
        }
      }
    }

    function renderPortSummary(deps) {
      const d = resolveDeps(deps);
      const { $, state, gndState, updateText } = d;
      const ident = gndState.ident;
      const row = $('gndPortSummary');
      if (!row) return;
      row.hidden = !ident || !state.boardToken || gndState.identifiedToken !== state.boardToken;
      if (row.hidden) return;
      const res = gndState.scanResult;
      const ref = res?.reference_anchor || ident.reference_anchor;
      const active = gndState.aggressors.filter((a) => a.enabled);
      const probes = gndState.victims.filter((v) => v.enabled);
      const caps = $('chkGndDecaps')?.checked === false ? [] : gndState.decaps.filter((c) => !c.unbound);
      const vias = res?.summary?.stitching_via_count ?? ident.gnd_via_count;
      const describe = (id, title, items, limit) => {
        const el = $(id);
        if (!el) return;
        const refs = items.map((p) => p.refdes || p.label || p.port_id);
        el.textContent = title + ' ' + (refs.slice(0, limit).join('、') || '0')
          + (refs.length > limit ? ' +' + (refs.length - limit) : '');
        el.title = refs.join('、');
      };
      describe('gndActiveSources', '噪声注入源', active, 3);
      describe('gndActiveProbes', '敏感端', probes, 3);
      describe('gndActiveCaps', '去耦', caps, 3);
      updateText('gndActiveVias', '地孔 ' + (vias ?? '—'));
      updateText('gndActiveRef', '参考地 ' + (ref?.refdes ? ref.refdes + '.' + ref.pin : ref?.label || '—'));
      const splitDomains = Array.isArray(ident.split_ground_domains) ? ident.split_ground_domains : [];
      let splitEl = $('gndSplitDomainPill');
      const docRef = d.document || (typeof document !== 'undefined' ? document : null);
      if (splitDomains.length > 1) {
        if (!splitEl && docRef && typeof docRef.createElement === 'function' && typeof row.appendChild === 'function') {
          splitEl = docRef.createElement('span');
          splitEl.id = 'gndSplitDomainPill';
          splitEl.className = 'ep-prov-pill ep-prov-derived';
          row.appendChild(splitEl);
        }
        if (splitEl) {
          const names = splitDomains.map((dom) => dom.net || dom.domain).filter(Boolean);
          const detail = splitDomains.map((dom) => {
            const bridges = Array.isArray(dom.bridge_refs) && dom.bridge_refs.length ? (' 桥接:' + dom.bridge_refs.join(',')) : '';
            return (dom.net || dom.domain) + ' (' + (dom.pad_count ?? 0) + '焊盘' + bridges + ')';
          }).join(' · ');
          splitEl.textContent = '分地域 ' + splitDomains.length + ': ' + names.slice(0, 3).join('/');
          splitEl.title = '检测到多个独立地网络域：' + detail;
          splitEl.hidden = false;
        }
      } else if (splitEl) {
        splitEl.hidden = true;
      }
      updateText('gndCntAgg', String(active.length));
      updateText('gndCntVic', String(probes.length));
      updateText('gndCntCap', String(caps.length));
    }

    function peakTarget(res) {
      if (!res || res.partial || res.summary?.balance_passed === false || res.field_snapshots?.diagnostic_only) return null;
      const freqs = res.frequencies_hz || [];
      const valid = i => Number.isInteger(i) && i >= 0 && i < freqs.length && Number.isFinite(freqs[i]) && freqs[i] > 0;
      const mk = res.markers || {};
      const z = res.curves?.transfer_z?.series?.find(s => s.kind === 'self')?.values_mohm
        || res.curves?.impedance_components?.series?.find(s => s.id === 'z_mag')?.values || [];
      const anti = mk.antiresonance_index;
      if (valid(anti) && valid(anti - 1) && valid(anti + 1)) {
        return { index: anti, hz: freqs[anti], resonance: true, mohm: res.summary?.z_antiresonance_mohm ?? z[anti] };
      }
      // Older engines may omit the peak marker or specify only a user cursor.
      // Recover a sample maximum from |Z11| without inventing a resonance.
      let index = mk.impedance_peak_index;
      if (!valid(index)) {
        index = null;
        z.forEach((value, i) => {
          if (valid(i) && Number.isFinite(value) && (index == null || value >= z[index])) index = i;
        });
      }
      return index == null ? null : {
        index, hz: freqs[index], resonance: false, mohm: z[index] ?? res.summary?.z_peak_self_mohm,
      };
    }

    function renderKpis(deps) {
      const d = resolveDeps(deps);
      const { $, gndState, EDS, fmtNum } = d;
      const res = gndState.scanResult;
      const s = (res && res.summary) || {};
      const netName = (res && res.gnd_net) || (gndState.ident && gndState.ident.primary_gnd_net) || 'GND';
      const prov = {
        scope: 'net',
        net: netName,
        source: res ? (res.cache_hit ? 'cache_memory' : 'computed') : 'none',
      };

      const peak = peakTarget(res);
      const jump = $('btnGndJumpRes');
      if (jump) {
        jump.disabled = !peak;
        jump.textContent = peak?.resonance ? '反谐振峰' : '阻抗峰值';
        jump.title = !peak ? '等待有效的完整扫频结果'
          : peak.resonance ? '跳转到主反谐振峰频率' : '跳转到交流扫频范围内 |Z11| 最大的频点';
      }
      if (res?.partial) {
        // A peak among available samples is not yet a resonance diagnosis.
        const label = res.stopped ? '未完成' : '计算中…';
        // The shared scan progress and stop status carry the sample count.
        const metric = (id, name, unit, value, subtext = '') => {
          const el = $(id);
          if (el) el.outerHTML = EDS.MetricAtom({
            id, label: name, unit: value == null ? '' : unit, value, displayValue: value == null ? label : undefined,
            digits: 2, compact: true, subtext, provenance: prov,
          });
        };
        metric('gndKpiCrossover', '直流自阻', 'mΩ', s.z_dc_self_mohm);
        metric('gndKpiResonance', '当前 |Z| 峰值', 'mΩ', s.z_peak_self_mohm);
        metric('gndKpiTransferZ', '当前最大 |Z21|', 'mΩ', s.peak_gnd_transfer_z_mohm);
        metric('gndKpiVictimNoise', '敏感端峰值地弹', 'mV', null, '等待完整频响');
        return;
      }

      const elCross = $('gndKpiCrossover');
      if (elCross) {
        elCross.outerHTML = EDS.MetricAtom({
          id: 'gndKpiCrossover',
          metricKey: 'gnd_rl_crossover_mhz',
          termKey: 'f_rl', label: '阻感交越频率 f_RL',
          value: s.gnd_rl_crossover_mhz,
          unit: 'MHz',
          digits: 2,
          compact: true,
          subtermKey: s.z_dc_self_mohm != null ? 'z_dc' : null,
          subtext: s.z_dc_self_mohm != null ? ('直流自阻 ' + fmtNum(s.z_dc_self_mohm, 2) + ' mΩ') : '低频→高频回流转折',
          provenance: prov,
        });
      }

      const elRes = $('gndKpiResonance');
      if (elRes) {
        const srfTxt = s.gnd_srf_mhz != null ? ('去耦谷 ' + EDS.frequency(s.gnd_srf_mhz == null ? null : s.gnd_srf_mhz * 1e6) + ' · ') : '';
        elRes.outerHTML = EDS.MetricAtom({
          id: 'gndKpiResonance',
          metricKey: peak?.resonance ? 'gnd_peak_resonance_mhz' : 'gnd_impedance_peak_mhz',
          termKey: peak?.resonance ? 'f_anti' : null,
          label: peak?.resonance ? '主反谐振峰 f_anti' : '扫频阻抗峰值频率',
          value: peak ? peak.hz / 1e6 : null,
          unit: 'MHz',
          digits: 1,
          compact: true,
          subtermKey: peak?.mohm != null ? 'z_mag' : null,
          subtext: peak?.mohm != null ? (srfTxt + '峰值 |Z| ' + fmtNum(peak.mohm, 1) + ' mΩ') : '等待有效的完整扫频结果',
          provenance: prov,
        });
      }

      const elTz = $('gndKpiTransferZ');
      if (elTz) {
        const shuntCrossTxt = s.gnd_shunt_crossover_mhz != null
          ? ('交越 ' + EDS.frequency(s.gnd_shunt_crossover_mhz * 1e6) + ' · ')
          : '';
        elTz.outerHTML = EDS.MetricAtom({
          id: 'gndKpiTransferZ',
          metricKey: 'peak_gnd_transfer_z_mohm',
          termKey: 'z21', label: '最大转移阻抗 |Z21|',
          value: s.peak_gnd_transfer_z_mohm,
          unit: 'mΩ',
          digits: 2,
          compact: true,
          subtext: res ? (shuntCrossTxt + '去耦 ' + (s.decap_count || 0) + ' 颗 · 地孔 ' + (s.stitching_via_count || 0) + ' 个') : '源→敏感端公共地阻抗',
          provenance: prov,
        });
      }

      const elVn = $('gndKpiVictimNoise');
      if (elVn) {
        const sev = s.health_level === 'error' ? 'err' : (s.health_level === 'warn' ? 'warn' : (res ? 'ok' : ''));
        elVn.outerHTML = EDS.MetricAtom({
          id: 'gndKpiVictimNoise',
          metricKey: 'peak_victim_gnd_noise_mv',
          termKey: 'v_bounce', label: '敏感端峰值地弹',
          value: s.peak_victim_gnd_noise_mv > 0 && s.peak_victim_gnd_noise_mv < 0.01
            ? s.peak_victim_gnd_noise_mv * 1000 : s.peak_victim_gnd_noise_mv,
          unit: s.peak_victim_gnd_noise_mv > 0 && s.peak_victim_gnd_noise_mv < 0.01 ? 'µV' : 'mV',
          digits: 2,
          severity: sev,
          compact: true,
          subtext: s.worst_victim_label ? ('最差端: ' + s.worst_victim_label) : '各源独立计算取峰值',
          provenance: prov,
        });
      }
    }

    function parseTrialPoints(text) {
      const normalized = text.trim().replaceAll('（', '(').replaceAll('）', ')')
        .replaceAll('，', ',').replaceAll('；', ';');
      const number = /[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?/i.source;
      const separator = /(?:\s*[,;]\s*|\s+)/y;
      const pair = '(' + number + ')' + separator.source + '(' + number + ')';
      const pattern = new RegExp('\\(\\s*' + pair + '\\s*\\)|' + pair, 'iy');
      const points = [];
      let index = 0;
      while (index < normalized.length) {
        pattern.lastIndex = index;
        const m = pattern.exec(normalized);
        if (!m) return null;
        const xy = [Number(m[1] ?? m[3]), Number(m[2] ?? m[4])];
        if (!xy.every(Number.isFinite)) return null;
        points.push(xy);
        index = pattern.lastIndex;
        if (index === normalized.length) break;
        separator.lastIndex = index;
        if (!separator.test(normalized)) return null;
        index = separator.lastIndex;
      }
      return points.length ? points : null;
    }

    function renderPortList(deps) {
      const d = resolveDeps(deps);
      const {
        $, state, gndState, EDS, escapeHtml: esc, fmtNum, showBanner,
        getDefaultTrialViaSpec, trialGrid, hasViaData, scheduleField, runReturnStudyPreview,
      } = d;
      const markChanged = d.markScanChanged || (() => { gndState.portsDirty = true; });
      const rerenderList = () => (typeof d.renderPortList === 'function' ? d.renderPortList() : renderPortList(d));
      const repopulateCatalog = () => (typeof d.populateGndNetAndCatalog === 'function' ? d.populateGndNetAndCatalog() : populateGndNetAndCatalog(d));

      renderPortSummary(d);
      const host = $('gndPortListHost');
      const addBar = $('gndAddPortBar');
      if (!host) return;

      if (!state.boardToken) {
        host.textContent = '回流端口';
        if (addBar) addBar.style.display = 'none';
        return;
      }

      if (addBar) {
        addBar.style.display = gndState.consoleTab === 'decaps' ? 'none' : 'flex';
      }

      if (gndState.consoleTab === 'aggressors') {
        if (gndState.aggressors.length === 0) {
          host.innerHTML = EDS.EmptyState({ title: '暂无噪声注入源', description: '点击「恢复默认」重新识别，或选择 GND 焊盘手动添加。' });
          return;
        }
        host.innerHTML = gndState.aggressors.map((a, idx) => {
          const confLvl = resolveAggConfidenceLevel(a);
          const manualPort = a.port_id?.startsWith('agg_manual_');
          const confText = manualPort ? '手动端口' : CONFIDENCE_LABELS[confLvl];
          const wfSrc = a.waveform_source || (manualPort ? 'user' : (a.waveform_assumed === false ? 'datasheet_catalog' : 'heuristic_default'));
          const wfBasis = [a.waveform_basis, a.datasheet_ref].filter(Boolean).join(' · ');
          const bothManual = manualPort && ['user','user_manual'].includes(wfSrc);
          const wfPill = gndProvPill(wfSrc, a.waveform_confidence, wfBasis, bothManual ? '手动端口与波形' : undefined, d);
          return '<div class="gnd-port-card' + (a.enabled ? '' : ' disabled-port') + (confLvl === 'low' ? ' is-low-conf' : '') + '" data-agg-idx="' + idx + '">' +
            '<div class="gnd-port-head">' +
              '<input type="checkbox" class="gnd-agg-chk" data-idx="' + idx + '"' + (a.enabled ? ' checked' : '') + ' title="参与本次噪声注入扫描" />' +
              '<span class="gnd-port-name" title="' + esc(a.label) + '">' + esc(a.label) + '</span>' +
              (bothManual ? '' : '<span class="gnd-conf-badge is-' + confLvl + '">' + esc(confText) + '</span>') +
              wfPill +
              '<span class="gnd-port-kind">' + esc(KIND_LABELS[a.kind] || a.kind) + '</span>' +
              '<button type="button" class="btn btn-xs btn-ghost gnd-agg-del" data-idx="' + idx + '" title="移除此注入源">✕</button>' +
            '</div>' +
            '<div class="gnd-port-meta mono">' + esc(a.layer + ' (' + fmtNum(a.x_mm, 1) + ', ' + fmtNum(a.y_mm, 1) + ' mm)') + (a.part_family ? (' · ' + esc(a.part_family)) : '') + '</div>' +
            '<div class="gnd-port-params">' +
              '<label class="gnd-mini-field"><span>波形</span><select class="gnd-agg-wf" data-idx="' + idx + '" title="选择注入激励波形">' +
                '<option value="trapezoid" title="梯形开关脉冲"' + (a.waveform === 'trapezoid' ? ' selected' : '') + '>梯形开关脉冲</option>' +
                '<option value="unit_ac" title="单位扫频 (平谱)"' + (a.waveform === 'unit_ac' ? ' selected' : '') + '>单位扫频 (平谱)</option>' +
                '<option value="single_tone" title="单频正弦"' + (a.waveform === 'single_tone' ? ' selected' : '') + '>单频正弦</option>' +
              '</select></label>' +
              '<label class="gnd-mini-field"><span>峰值电流 (A)</span><input type="number" step="any" min="0" required class="gnd-agg-ipk" data-idx="' + idx + '" value="' + esc(a.current_peak_a) + '" /></label>' +
              '<label class="gnd-mini-field"><span>开关频率 (MHz)</span><input type="number" step="any" min="0" required class="gnd-agg-fsw" data-idx="' + idx + '" value="' + esc(a.fundamental_mhz) + '" /></label>' +
              '<label class="gnd-mini-field"><span>上升时间 (ns)</span><input type="number" step="any" min="0" required class="gnd-agg-tr" data-idx="' + idx + '" value="' + esc(a.rise_time_ns) + '" /></label>' +
            '</div>' +
          '</div>';
        }).join('');

        const markWaveformEdited = (i) => {
          if (!gndState.aggressors[i]) return;
          gndState.aggressors[i].waveform_assumed = false;
          gndState.aggressors[i].waveform_source = 'user';
          gndState.aggressors[i].waveform_basis = '用户手动编辑波形参数';
          const card = host.querySelector('[data-agg-idx="' + i + '"]');
          const pill = card && card.querySelector('.ep-prov-pill');
          const manualPort = gndState.aggressors[i].port_id?.startsWith('agg_manual_');
          if (manualPort) card?.querySelector('.gnd-conf-badge')?.remove();
          if (pill) pill.outerHTML = gndProvPill('user', 'high', '用户手动编辑波形参数', manualPort ? '手动端口与波形' : undefined, d);
        };

        host.querySelectorAll('.gnd-agg-chk').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            if (gndState.aggressors[i]) {
              gndState.aggressors[i].enabled = Boolean(el.checked);
              markChanged();
              rerenderList();
              scheduleField();
            }
          });
        });
        host.querySelectorAll('.gnd-agg-del').forEach((el) => {
          el.addEventListener('click', () => {
            const i = Number(el.getAttribute('data-idx'));
            if (gndState.aggressors.length <= 1) {
              showBanner('请至少保留一个噪声注入源。', 'warn');
              return;
            }
            gndState.aggressors.splice(i, 1);
            markChanged();
            repopulateCatalog();
            rerenderList();
            scheduleField();
          });
        });
        host.querySelectorAll('.gnd-agg-wf').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            if (gndState.aggressors[i]) { gndState.aggressors[i].waveform = el.value; markChanged(); markWaveformEdited(i); }
          });
        });
        host.querySelectorAll('.gnd-agg-ipk').forEach((el) => {
          el.addEventListener('input', () => {
            const i = Number(el.getAttribute('data-idx'));
            const v = Number(el.value);
            el.setCustomValidity?.(Number.isFinite(v) && v > 0 ? '' : '请填写大于 0 的数值。');
            markChanged();
            if (gndState.aggressors[i] && Number.isFinite(v) && v > 0) { gndState.aggressors[i].current_peak_a = v; markWaveformEdited(i); }
          });
        });
        host.querySelectorAll('.gnd-agg-fsw').forEach((el) => {
          el.addEventListener('input', () => {
            const i = Number(el.getAttribute('data-idx'));
            const v = Number(el.value);
            el.setCustomValidity?.(Number.isFinite(v) && v > 0 ? '' : '请填写大于 0 的数值。');
            markChanged();
            if (gndState.aggressors[i] && Number.isFinite(v) && v > 0) { gndState.aggressors[i].fundamental_mhz = v; markWaveformEdited(i); }
          });
        });
        host.querySelectorAll('.gnd-agg-tr').forEach((el) => {
          el.addEventListener('input', () => {
            const i = Number(el.getAttribute('data-idx'));
            const v = Number(el.value);
            el.setCustomValidity?.(Number.isFinite(v) && v > 0 ? '' : '请填写大于 0 的数值。');
            markChanged();
            if (gndState.aggressors[i] && Number.isFinite(v) && v > 0) { gndState.aggressors[i].rise_time_ns = v; markWaveformEdited(i); }
          });
        });
        return;
      }

      if (gndState.consoleTab === 'victims') {
        if (gndState.victims.length === 0) {
          host.innerHTML = EDS.EmptyState({ title: '暂无敏感观测端', description: '请从下方选择 GND 焊盘添加敏感观测探针。' });
          return;
        }
        host.innerHTML = gndState.victims.map((v, idx) => {
          const vicSrc = v.victim_source || (v.port_id?.startsWith('vic_manual_') ? 'user' : 'heuristic_default');
          const vicBasis = [v.victim_basis, v.datasheet_ref].filter(Boolean).join(' · ');
          const vicPill = gndProvPill(vicSrc, v.victim_confidence, vicBasis, undefined, d);
          return '<div class="gnd-port-card' + (v.enabled ? '' : ' disabled-port') + '" data-vic-idx="' + idx + '">' +
            '<div class="gnd-port-head">' +
              '<input type="checkbox" class="gnd-vic-chk" data-idx="' + idx + '"' + (v.enabled ? ' checked' : '') + ' title="参与曲线叠绘与耦合扫描" />' +
              '<span class="gnd-port-name" title="' + esc(v.label) + '">' + esc(v.label) + '</span>' +
              vicPill +
              '<span class="gnd-port-kind">' + esc(KIND_LABELS[v.kind] || v.kind) + '</span>' +
              '<button type="button" class="btn btn-xs btn-ghost gnd-vic-del" data-idx="' + idx + '" title="移除此观测端">✕</button>' +
            '</div>' +
            '<div class="gnd-port-meta mono">' + esc(v.layer + ' (' + fmtNum(v.x_mm, 1) + ', ' + fmtNum(v.y_mm, 1) + ' mm)') + (v.part_family ? (' · ' + esc(v.part_family)) : '') + '</div>' +
            '<div class="gnd-port-params">' +
              '<label class="gnd-mini-field"><span>噪声预算 (mV)</span><input type="number" step="any" min="0" required class="gnd-vic-bud" data-idx="' + idx + '" value="' + esc(v.noise_budget_mv) + '" /></label>' +
            '</div>' +
          '</div>';
        }).join('');

        host.querySelectorAll('.gnd-vic-chk').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            if (gndState.victims[i]) { gndState.victims[i].enabled = Boolean(el.checked); markChanged(); rerenderList(); scheduleField(); }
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
            markChanged();
            repopulateCatalog();
            rerenderList();
            scheduleField();
          });
        });
        host.querySelectorAll('.gnd-vic-bud').forEach((el) => {
          el.addEventListener('input', () => {
            const i = Number(el.getAttribute('data-idx'));
            const v = Number(el.value);
            el.setCustomValidity?.(Number.isFinite(v) && v > 0 ? '' : '请填写大于 0 的数值。');
            markChanged();
            if (gndState.victims[i] && Number.isFinite(v) && v > 0) {
              gndState.victims[i].noise_budget_mv = v;
              gndState.victims[i].victim_source = 'user';
              gndState.victims[i].victim_basis = '用户手动设定噪声预算';
              const card = host.querySelector('[data-vic-idx="' + i + '"]');
              const pill = card && card.querySelector('.ep-prov-pill');
              if (pill) pill.outerHTML = gndProvPill('user', 'high', '用户手动设定噪声预算', undefined, d);
            }
          });
        });
        return;
      }

      // Tab 3: Auto-detected decoupling capacitors + ReturnStudy live full-band preview
      const decapsHtml = gndState.decaps.length === 0
        ? EDS.EmptyState({
            title: '未检测到去耦电容',
          })
        : gndState.decaps.map((c) => {
            const hasOvr = Object.prototype.hasOwnProperty.call(gndState.capOverridesNf, c.refdes)
              || Object.prototype.hasOwnProperty.call(gndState.capEsrOverridesMohm, c.refdes)
              || Object.prototype.hasOwnProperty.call(gndState.capEslOverridesNh, c.refdes);
            const curNf = Object.prototype.hasOwnProperty.call(gndState.capOverridesNf, c.refdes) ? gndState.capOverridesNf[c.refdes] : c.capacitance_nf;
            const curEsr = Object.prototype.hasOwnProperty.call(gndState.capEsrOverridesMohm, c.refdes) ? gndState.capEsrOverridesMohm[c.refdes] : c.esr_mohm;
            const curEsl = Object.prototype.hasOwnProperty.call(gndState.capEslOverridesNh, c.refdes) ? gndState.capEslOverridesNh[c.refdes] : c.esl_nh;
            const unavailable = c.unbound && !gndState.portsDirty;
            const srf = curNf > 0 && curEsl > 0 ? 1e9 / (2 * Math.PI * Math.sqrt(curNf * curEsl)) : null;
            const nomNf = Number(c.nominal_nf);
            const effNf = Number(c.derated_nf ?? c.capacitance_nf);
            const diel = String(c.dielectric || '').trim();
            const capDerateLine = (Number.isFinite(nomNf) && nomNf > 0)
              ? ('标称 ' + fmtNum(nomNf, 1) + ' nF → 有效 ' + fmtNum(Number.isFinite(effNf) && effNf > 0 ? effNf : nomNf, 1) + ' nF' + (diel ? (' (' + diel + ')') : ''))
              : (diel ? ('介质 ' + diel) : '');
            const decapPill = hasOvr
              ? gndProvPill('user', 'high', '用户试算覆盖容值/ESR/ESL', undefined, d)
              : gndProvPill(c.decap_source || (diel ? 'board_attribute' : 'package_template'), c.decap_confidence, c.decap_basis || '', undefined, d);
            return (
              '<div class="gnd-port-card' + (hasOvr ? ' is-modified' : '') + '">' +
                '<div class="gnd-port-head">' +
                  '<span class="gnd-port-name mono" title="' + esc(c.refdes + ' (' + (c.value || (fmtNum(c.capacitance_nf, 1) + ' nF')) + ')') + '">' + esc(c.refdes + ' (' + (c.value || (fmtNum(c.capacitance_nf, 1) + ' nF')) + ')') + '</span>' +
                  decapPill +
                  '<span class="gnd-port-kind mono" data-term="srf" tabindex="0">' + (hasOvr ? '试算 ' : '') + (curNf === 0 ? '开路' : 'SRF ' + EDS.frequency(srf)) + '</span>' +
                '</div>' +
                (capDerateLine ? ('<div class="gnd-port-meta mono">' + esc(capDerateLine) + '</div>') : '') +
                '<div class="gnd-port-meta mono">' +
                  esc(c.power_net + ' ↔ ' + c.gnd_net + ' · ESL ' + EDS.inductance(curEsl) + ' · ESR ' + fmtNum(curEsr, 1) + ' mΩ · (' + fmtNum(c.x_mm, 1) + ', ' + fmtNum(c.y_mm, 1) + ' mm)') +
                '</div>' +
                '<div class="gnd-port-meta">' + (unavailable
                  ? '未接入本次扫描网格，请核对连接或减小网格后重新扫频。'
                  : c.mounting_area_mm2 > 0
                  ? '安装回路 ' + fmtNum(c.mounting_area_mm2, 3) + ' mm² · 附加 ESL ' + EDS.inductance(c.mounting_esl_nh)
                  : '') + '</div>' +
                (unavailable ? '' : '<div class="gnd-decap-edit-row">' +
                  '<span class="field-label">试算容值(nF)</span>' +
                  '<input type="number" step="1" min="0" class="gnd-decap-nf-input" data-ref="' + esc(c.refdes) + '" value="' + esc(curNf) + '" />' +
                  '<button type="button" class="btn btn-xs gnd-decap-preset" data-ep-track="return_cap_preset" data-ref="' + esc(c.refdes) + '" data-nf="0">开路</button>' +
                  '<button type="button" class="btn btn-xs gnd-decap-preset" data-ep-track="return_cap_preset" data-ref="' + esc(c.refdes) + '" data-nf="22">22n</button>' +
                  '<button type="button" class="btn btn-xs gnd-decap-preset" data-ep-track="return_cap_preset" data-ref="' + esc(c.refdes) + '" data-nf="100">100n</button>' +
                  '<button type="button" class="btn btn-xs gnd-decap-preset" data-ep-track="return_cap_preset" data-ref="' + esc(c.refdes) + '" data-nf="1000">1µ</button>' +
                '</div>' +
                '<div class="gnd-decap-edit-row" style="margin-top:3px;">' +
                  '<label class="gnd-mini-field" title="等效串联电阻，求解下限 0.1 mΩ"><span>ESR(mΩ)</span><input type="number" step="any" min="0" class="gnd-decap-esr-input" style="width:54px;" data-ref="' + esc(c.refdes) + '" value="' + esc(curEsr != null ? Number(curEsr) : '') + '" /></label>' +
                  '<label class="gnd-mini-field" title="总等效串联电感，包含安装回路"><span>总 ESL(nH)</span><input type="number" step="any" min="0" class="gnd-decap-esl-input" style="width:54px;" data-ref="' + esc(c.refdes) + '" value="' + esc(curEsl != null ? Number(curEsl) : '') + '" /></label>' +
                '</div>') +
                (hasOvr ? '<button type="button" class="btn btn-xs btn-ghost gnd-decap-reset" data-ref="' + esc(c.refdes) + '">恢复</button>' : '') +
              '</div>'
            );
          }).join('');

      const viaListHtml = gndState.previewVias.length
        ? '<div class="gnd-prev-via-list mono">' +
            gndState.previewVias.map((v, i) =>
              '<span class="gnd-prev-via-chip">V+' + (i + 1) + ' ' + esc(d.describeTrialVia(v)) + ' · Ø' + fmtNum(v.drill_mm, 3) +
              '<button type="button" class="btn btn-xs btn-ghost gnd-prev-via-del" data-vidx="' + i + '" title="移除候选孔">✕</button></span>'
            ).join('') +
          '</div>'
        : '';

      const defTrialVia = getDefaultTrialViaSpec();
      const viaBoxHtml =
        '<div class="gnd-via-preview-box">' +
          '<div class="gnd-port-head"><span class="gnd-port-name">地孔与去耦电容试算</span>' +
            '<button type="button" class="btn btn-xs btn-primary" id="btnGndRunReturnStudy" data-ep-track="return_preview"' + (gndState.returnStudyBusy ? ' disabled' : '') + '>' + (gndState.returnStudyBusy ? '预览中…' : '全频段试算') + '</button>' +
          '</div>' +
          '<textarea id="gndPrevViaBatch" rows="2" style="width:100%;box-sizing:border-box" aria-label="批量候选孔坐标 (mm)" placeholder="批量坐标 (mm)，如 (21.91, 9.86)；每行一组。留空则使用下方 X、Y"></textarea>' +
          '<div class="gnd-decap-edit-row">' +
            '<label class="gnd-mini-field"><span>X(mm)</span><input type="number" step="any" id="gndPrevViaX" placeholder="—" /></label>' +
            '<label class="gnd-mini-field"><span>Y(mm)</span><input type="number" step="any" id="gndPrevViaY" placeholder="—" /></label>' +
            '<label class="gnd-mini-field"><span>孔径(mm)</span><input type="number" step="any" min="0.1" id="gndPrevViaDrill" value="' + esc(defTrialVia.drill_mm) + '" placeholder="' + esc(defTrialVia.drill_mm) + '" aria-label="候选孔孔径 (mm)" /></label>' +
            '<button type="button" class="btn btn-xs" id="btnGndAddPreviewVia" data-ep-track="return_add_via">+ 加孔试算</button>' +
          '</div>' +
          viaListHtml +
        '</div>';

      host.innerHTML = viaBoxHtml + decapsHtml;
      // Only prefill a trial point. It enters the comparison on explicit add.
      const source = gndState.aggressors.find((a) => a.enabled);
      if (source && !gndState.portsDirty && hasViaData()) {
        const grid = trialGrid(defTrialVia);
        const nearest = grid?.nearest(source.x_mm, source.y_mm);
        if (nearest) {
          if ($('gndPrevViaX')) $('gndPrevViaX').value = nearest.x_mm;
          if ($('gndPrevViaY')) $('gndPrevViaY').value = nearest.y_mm;
        }
      }

      for (const [selector, overrides] of [
        ['.gnd-decap-nf-input', gndState.capOverridesNf],
        ['.gnd-decap-esr-input', gndState.capEsrOverridesMohm],
        ['.gnd-decap-esl-input', gndState.capEslOverridesNh],
      ]) {
        host.querySelectorAll(selector).forEach((el) => {
          el.addEventListener('change', () => {
            const ref = el.getAttribute('data-ref');
            if (!ref) return;
            const v = Number(el.value);
            if (el.validity?.badInput || !Number.isFinite(v) || v < 0) {
              showBanner('去耦电容参数需为非负数。', 'warn');
              rerenderList();
              return;
            }
            if (el.value.trim() === '') delete overrides[ref];
            else overrides[ref] = v;
            rerenderList();
            runReturnStudyPreview({ afterEdit: true });
          });
        });
      }
      host.querySelectorAll('.gnd-decap-preset').forEach((el) => {
        el.addEventListener('click', () => {
          const ref = el.getAttribute('data-ref');
          const nf = Number(el.getAttribute('data-nf'));
          if (ref && Number.isFinite(nf) && nf >= 0) {
            gndState.capOverridesNf[ref] = nf;
            rerenderList();
            runReturnStudyPreview();
          }
        });
      });
      host.querySelectorAll('.gnd-decap-reset').forEach((el) => {
        el.addEventListener('click', () => {
          const ref = el.getAttribute('data-ref');
          if (ref) {
            delete gndState.capOverridesNf[ref];
            delete gndState.capEsrOverridesMohm[ref];
            delete gndState.capEslOverridesNh[ref];
            rerenderList();
            runReturnStudyPreview({ afterEdit: true });
          }
        });
      });
      host.querySelectorAll('.gnd-prev-via-del').forEach((el) => {
        el.addEventListener('click', () => {
          const idx = Number(el.getAttribute('data-vidx'));
          if (Number.isInteger(idx) && idx >= 0) {
            gndState.previewVias.splice(idx, 1);
            rerenderList();
            runReturnStudyPreview({ afterEdit: true });
          }
        });
      });
      // Pasting a complete coordinate list into either numeric input is also supported.
      for (const id of ['gndPrevViaX', 'gndPrevViaY']) {
        $(id)?.addEventListener('paste', event => {
          const text = event.clipboardData?.getData('text')?.trim();
          if (!text || !/[,;，；()\s（）]/.test(text)) return;
          event.preventDefault();
          $('gndPrevViaBatch').value = text;
        });
      }
      const btnAddVia = $('btnGndAddPreviewVia');
      if (btnAddVia) {
        btnAddVia.addEventListener('click', () => {
          const reason = d.viaPlacementBlocker();
          if (reason) return showBanner(reason, 'warn');
          const batch = $('gndPrevViaBatch')?.value.trim();
          const points = parseTrialPoints(batch || ($('gndPrevViaX').value + ', ' + $('gndPrevViaY').value));
          if (!points) return showBanner('坐标文本格式无法解析，请输入成对的 X、Y 毫米坐标，例如 (21.91, 9.86)。', 'warn');
          const drill = Number($('gndPrevViaDrill').value);
          if (!Number.isFinite(drill) || drill < 0.1 || drill > 10) return showBanner('请输入 0.1 至 10 mm 的孔径。', 'warn');
          return d.addTrialPoints(points, getDefaultTrialViaSpec(drill));
        });
      }
      const btnRunRs = $('btnGndRunReturnStudy');
      if (btnRunRs) {
        btnRunRs.addEventListener('click', () => runReturnStudyPreview());
      }
    }

    function renderReturnPreviewStrip(deps) {
      const d = resolveDeps(deps);
      const { $, gndState, escapeHtml: esc, fmtNum, resetReturnStudyPreview } = d;
      const strip = $('gndReturnPreviewStrip');
      if (!strip) return;
      const rs = gndState.returnStudyResult;
      const context = previewContext(gndState);
      if (!rs && gndState.returnStudyBusy && (context.viaCount || context.capCount)) {
        strip.hidden = false;
        strip.className = 'gnd-preview-strip';
        strip.textContent = '正在计算改前与改后场分布…';
        return;
      }
      if (!rs) {
        strip.hidden = true;
        strip.innerHTML = '';
        return;
      }
      strip.hidden = false;
      if (rs.rebuild_required || rs.ok === false) {
        const msg = formatReturnPreviewError(rs, context.viaCount > 0, context.capCount > 0);
        strip.className = 'gnd-preview-strip is-warn';
        strip.setAttribute('role', 'alert');
        strip.innerHTML =
          '<strong>' + esc(context.title) + '</strong>' +
          '<span>' + esc(msg) + '</span>' +
          '<span class="spacer"></span>' +
          '<button type="button" class="btn btn-xs btn-ghost" id="btnGndResetPreview">清除试算</button>';
      } else if (rs.ok) {
        strip.className = 'gnd-preview-strip';
        strip.removeAttribute('role');
        const ci = Math.max(0, Math.min(gndState.cursorIndex, (rs.frequencies_hz || []).length - 1));
        const curBase = rs.baseline_loop_mohm && rs.baseline_loop_mohm[ci];
        const curUpd = rs.updated_loop_mohm && rs.updated_loop_mohm[ci];
        const curSave = rs.saved_loop_mohm && rs.saved_loop_mohm[ci];
        const hitTag = rs.study_cache_hit ? '复用分解' : '首次全频段分解';
        strip.innerHTML =
          '<strong>回流阻抗预览 (' + hitTag + ' · ' + fmtNum(rs.elapsed_ms, 1) + ' ms · ' + (rs.frequencies_hz || []).length + ' 频点)</strong>' +
          '<span class="mono">噪声注入源 ' + esc(gndState.aggressors.find((a) => a.port_id === rs.preview_aggressor_id)?.refdes || rs.preview_aggressor_id || '') + ' · 游标 |Z_loop| ' + fmtNum(curBase, 2) + ' → ' + fmtNum(curUpd, 2) + ' mΩ' + (Number.isFinite(curSave) ? ' · ' + (typeof savedQuantity === 'function' ? savedQuantity(curSave, 4, 'mΩ') : ((Number(curSave) >= 0 ? '减少 ' : '增加 ') + fmtNum(Math.abs(Number(curSave)), 4) + ' mΩ')) : '') + '</span>' +
          '<span class="mono" data-term="z_mag" tabindex="0">全频段最大 |Z| ' + fmtNum(rs.peak_before_mohm, 2) + ' → ' + fmtNum(rs.peak_after_mohm, 2) + ' mΩ</span>' +
          '<span class="mono">残差 ' + (rs.max_residual != null ? Number(rs.max_residual).toExponential(1) : '--') + '</span>' +
          '<span class="spacer"></span>' +
          '<button type="button" class="btn btn-xs btn-ghost" id="btnGndResetPreview">重置预览</button>';
      }
      const btnReset = $('btnGndResetPreview');
      if (btnReset && typeof resetReturnStudyPreview === 'function') {
        btnReset.addEventListener('click', resetReturnStudyPreview);
      }
    }

    return {
      KIND_LABELS,
      CONFIDENCE_LABELS,
      LOCAL_RETURN_REASON_LABELS,
      gndProvPill,
      resolveAggConfidenceLevel,
      localizeLocalReturnReason,
      previewContext,
      peakTarget,
      formatReturnPreviewError,
      isReturnPreviewDomainError,
      padCatalogPriority,
      populateGndNetAndCatalog,
      renderPortSummary,
      renderKpis,
      renderPortList,
      renderReturnPreviewStrip,
    };
  })();

  if (typeof module !== 'undefined' && module && module.exports && (typeof globalThis === 'undefined' || module !== globalThis.module)) {
    Object.assign(module, { exports: GndWorkbenchPorts });
  }
  if (typeof globalThis !== 'undefined' && typeof process !== 'undefined' && process.versions && process.versions.node) {
    Object.assign(globalThis, { GndWorkbenchPorts });
  }
