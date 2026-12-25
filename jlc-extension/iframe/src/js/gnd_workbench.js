  // ===== Independent Full-Width Copper GND Return & Noise Scan Workbench =====
  const GndWorkbench = (() => {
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

    function gndProvPill(source, confidence, basis, extraLabel) {
      if (typeof EpProvenance !== 'undefined' && EpProvenance && typeof EpProvenance.pillHtml === 'function') {
        return EpProvenance.pillHtml({ source, confidence, basis }, extraLabel ? { label: extraLabel } : {});
      }
      const src = String(source || '').trim().toLowerCase();
      if (!src && !extraLabel) return '';
      const map = {
        user: ['手动', 'ep-prov-user'],
        datasheet_catalog: ['手册校验', 'ep-prov-datasheet'],
        interface_profile: ['接口规范', 'ep-prov-derived'],
        power_tree_derived: ['功率树', 'ep-prov-derived'],
        board_attribute: ['板卡拓扑', 'ep-prov-derived'],
        package_template: ['封装估算', 'ep-prov-assumed'],
        heuristic_default: ['默认试算', 'ep-prov-assumed'],
      };
      const [lbl, cls] = map[src] || [extraLabel || '默认试算', 'ep-prov-assumed'];
      const title = ['来源：' + lbl, basis || ''].filter(Boolean).join(' · ');
      return '<span class="ep-prov-pill ' + cls + '" title="' + escapeHtml(title) + '">' + escapeHtml(extraLabel || lbl) + '</span>';
    }

    const CONFIDENCE_LABELS = {
      high: '默认识别',
      medium: '自动识别',
      low: '候选',
    };

    function resolveAggConfidenceLevel(a) {
      if (!a || typeof a !== 'object') return 'low';
      const lvl = String(a.confidence_level || '').trim().toLowerCase();
      if (lvl === 'high' || lvl === 'medium' || lvl === 'low') return lvl;
      const score = Number(a.confidence);
      if (Number.isFinite(score) && score >= 0.85) return 'high';
      if (Number.isFinite(score) && score >= 0.70) return 'medium';
      return 'low';
    }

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

    function localizeLocalReturnReason(reason) {
      const key = String(reason || '').trim();
      if (!key) return '';
      if (Object.prototype.hasOwnProperty.call(LOCAL_RETURN_REASON_LABELS, key)) {
        return LOCAL_RETURN_REASON_LABELS[key];
      }
      return key;
    }

    function formatReturnPreviewError(rs) {
      if (!rs || typeof rs !== 'object') return '地回流过孔补偿试算失败，请调整落点位置后重试。';
      const raw = String(
        rs.error || rs.user_message || rs.message || rs.technical_detail || ''
      ).trim();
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
      if (/residual|converge|singular|ill-conditioned|nonfinite/i.test(raw)) {
        return '该落点局部求解未收敛或矩阵病态，请略微调整候选地孔坐标后重试。';
      }
      if (/remeshing|capacitor port|mounting pair|cavity/i.test(raw)) {
        return '修改的电容端口超出当前固定网格范围，请重新运行频域扫描后再试算。';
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
      return /outside the existing mesh|needs new copper|outside the study lattice|changes the active island|floating|belongs to another net|residual|converge|singular|ill-conditioned|nonfinite|remeshing|capacitor port|mounting pair|cavity/i.test(raw);
    }

    const gndState = {
      open: false,
      consoleCollapsed: false,
      consoleTab: 'aggressors', // 'aggressors' | 'victims' | 'decaps'
      viewMode: 'grid', // 'grid' | 'group1' | 'group2' | 'group3' | 'group4' | 'matrix'
      group1Sub: 'dual', // 'dual' | 'layers' | 'components'
      group3Sub: 'time',
      waveIndex: 0,
      group4Sub: 'voltage', // 'voltage' | 'current'
      group4Scale: 'log', // 'linear' | 'log' | 'norm'
      busy: false,
      identifiedToken: null,
      ident: null,
      aggressors: [],
      victims: [],
      decaps: [],
      scanResult: null,
      scanRun: null,
      cursorIndex: 0,
      mapLayer: '',
      userPickedLayer: false,
      layerBoardToken: null,
      _lastScanLayerRes: null,
      _lastLayerSelectKey: '',
      mapMode: 'j_a_mm2', // 'j_a_mm2' | 'v_mv'
      fieldView: 'before',
      portsDirty: false,
      capOverridesNf: {}, // { [refdes]: number }
      capEsrOverridesMohm: {}, // { [refdes]: number }
      capEslOverridesNh: {}, // { [refdes]: number }
      previewVias: [], // [{ x_mm, y_mm, drill_mm, pad_mm, start_layer, end_layer }]
      returnStudyResult: null,
      returnStudyBusy: false,
    };

    function getDefaultTrialViaSpec(requestedDrill) {
      const rules = typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : {};
      const board = gndState.scanResult?.field_snapshots?.trial_vias?.rules || {};
      const positive = value => Number.isFinite(Number(value)) && Number(value) > 0 ? Number(value) : 0;
      const drill = positive(requestedDrill) || Math.max(
        positive(rules.stitchViaDrillMm) || 0.3,
        positive(board.default_via_drill_mm), positive(board.min_via_drill_mm)
      );
      const pad = Math.max(
        positive(rules.stitchViaPadMm), positive(board.default_via_pad_mm), positive(board.min_via_pad_mm),
        drill + 2 * (positive(board.min_annular_ring_mm) || 0.1)
      );
      return { drill_mm: drill, pad_mm: pad };
    }

    // Use the baseline lattice for both rendering and hit testing, even in Δ view.
    let trialCache = null;
    function trialGrid(spec, existing = gndState.previewVias) {
      const fs = gndState.scanResult?.field_snapshots;
      if (!fs?.trial_vias || !fs.grid || gndState.identifiedToken !== state.boardToken) return null;
      const { sites, rules } = fs.trial_vias;
      const { nx, dx_mm: dx, dy_mm: dy, origin_mm: [ox, oy] } = fs.grid;
      const local = typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : {};
      const gap = Math.max(local.clearanceMm ?? 0.15, rules.min_clearance_mm || 0);
      const hole = Math.max(local.holeClearanceMm ?? 0.2, rules.hole_clearance_mm || 0);
      const edge = Math.max(local.boardEdgeClearanceMm ?? 0.25, rules.edge_clearance_mm || 0);
      const radius = spec.pad_mm / 2;
      const free = Math.max(radius + gap, spec.drill_mm / 2 + hole);
      const key = JSON.stringify([spec.drill_mm, spec.pad_mm, gap, hole, edge, existing]);
      if (trialCache?.gridSource === fs.grid && trialCache.key === key) return trialCache.grid;
      const allowed = new Map();
      if (spec.drill_mm >= (rules.min_via_drill_mm || 0) && spec.pad_mm >= (rules.min_via_pad_mm || 0)
          && spec.pad_mm + 1e-10 >= spec.drill_mm + 2 * (rules.min_annular_ring_mm || 0)) {
        for (const [id, copper, obstacle, border] of sites) {
          if (copper < radius * 1000 || obstacle < free * 1000 || border < (radius + edge) * 1000) continue;
          const x_mm = ox + (id % nx + 0.5) * dx;
          const y_mm = oy + (Math.floor(id / nx) + 0.5) * dy;
          if (existing.some(v => Math.hypot(x_mm - v.x_mm, y_mm - v.y_mm) <
              Math.max(radius + v.pad_mm / 2 + gap, (spec.drill_mm + v.drill_mm) / 2 + hole))) continue;
          allowed.set(id, { x_mm, y_mm, drill_mm: spec.drill_mm, pad_mm: spec.pad_mm });
        }
      }
      const grid = { allowed, dx, dy, at(x, y) {
        const col = Math.floor((x - ox) / dx), row = Math.floor((y - oy) / dy);
        return col >= 0 && col < nx ? allowed.get(row * nx + col) : null;
      } };
      trialCache = { gridSource: fs.grid, key, grid };
      return grid;
    }

    function drawTrialSites(ctx) {
      const grid = trialGrid(getDefaultTrialViaSpec());
      if (!grid?.allowed.size) return;
      ctx.save();
      ctx.fillStyle = 'rgba(15, 235, 126, 0.52)';
      for (const { x_mm: x, y_mm: y } of grid.allowed.values()) {
        const [a, b] = engine.worldToScreen(x - grid.dx / 2, y - grid.dy / 2);
        const [c, d] = engine.worldToScreen(x + grid.dx / 2, y + grid.dy / 2);
        ctx.fillRect(a, b, c - a, d - b);
      }
      ctx.restore();
    }

    function formatFreqFull(hz) {
      return EDS.frequency(hz);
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
        } else if (res && !res.partial) {
          badge.textContent = '✓';
          badge.className = 'eds-rail-badge show pass';
        } else {
          badge.textContent = '';
          badge.className = 'eds-rail-badge';
        }
      }
    }

    function viaPlacementBlocker() {
      if (!state.boardToken) return '请先在「物理」工作空间读取当前 PCB。';
      if (gndState.returnStudyBusy) return '正在计算回流对比，请完成后再选择过孔。';
      if (gndState.busy) return '正在准备地回流数据，请完成后再选择过孔。';
      const res = gndState.scanResult;
      if (!res || res.partial || gndState.identifiedToken !== state.boardToken) {
        return '请先点击「运行频域与噪声扫描」，完成当前 PCB 的地回流扫描。';
      }
      const cells = res.field_snapshots?.grid?.cells;
      if (cells && !cells[gndState.mapLayer]?.length) {
        return '当前铜层没有可用的地铜网格，请在「铜层」中选择有地铜的图层。';
      }
      return '';
    }

    function hasViaData() {
      const fs = gndState.scanResult?.field_snapshots;
      return fs?.grid?.cells && Array.isArray(fs.trial_vias?.sites);
    }

    function syncViaButton() {
      const btn = $('btnGndPlaceVia');
      btn.title = placing ? '退出地回流过孔选点模式' : viaPlacementBlocker() ||
        (!hasViaData() ? '缺少候选孔位，点击查看原因和重新扫描选项'
          : '点击绿色网格选择候选地回流过孔，对比补偿前后的回流电流密度与阻抗，不修改 PCB');
    }

    async function toggleViaPlacement(refresh = false) {
      if (!placing) {
        const reason = viaPlacementBlocker();
        if (reason) return showBanner(reason, 'info');
        if (!hasViaData()) {
          if (!refresh) {
            return showBanner('当前扫描结果缺少候选孔位数据，重新扫描后才能选择地回流过孔。', 'info', {
              actionLabel: '重新扫描',
              onAction: () => {
                hideBanner();
                if (!placing) return toggleViaPlacement(true);
              },
            });
          }
          const fresh = await runScan({ forceRefresh: true, keepTrial: true });
          if (!fresh || fresh !== gndState.scanResult) return;
          const blocker = viaPlacementBlocker();
          if (blocker) return showBanner(blocker, 'info');
          if (!hasViaData()) {
            return showBanner('重新扫描后仍缺少候选孔位数据，请更新后端引擎并重启后再试。', 'warn');
          }
        }
        if (!trialGrid(getDefaultTrialViaSpec())?.allowed.size) {
          return showBanner('没有符合当前规则的候选孔位。', 'info');
        }
      }
      placing = !placing;
      syncTrialBar();
      scheduleField();
    }

    function setBusy(isBusy, label) {
      gndState.busy = Boolean(isBusy);
      gndState.busyLabel = isBusy ? (label || gndState.busyLabel) : '';
      if (gndState.busy) stopAnimation();
      const btnRun = $('btnGndRunScan');
      if (btnRun) {
        btnRun.disabled = gndState.busy || !state.boardToken;
        btnRun.textContent = gndState.busy ? (gndState.busyLabel || '求解扫频中…') : '运行频域与噪声扫描';
      }
      const btnExp = $('btnGndExportCsv');
      const usable = gndState.scanResult && !gndState.scanResult.partial;
      if (btnExp) btnExp.disabled = gndState.busy || !usable;
      const btnReset = $('btnGndResetPorts');
      if (btnReset) btnReset.disabled = gndState.busy || !state.boardToken;
      syncViaButton();
      if ($('gndNetSelect')) $('gndNetSelect').disabled = gndState.busy || !state.boardToken;
      scheduleField();
    }

    function padCatalogPriority(pad) {
      const ref = String((pad && (pad.refdes || pad.label)) || '').trim();
      if (/^(U|J|CN|USB|FPC)(?:[^A-Za-z]|$)/i.test(ref) || /^(U|J|CN|USB|FPC)\d/i.test(ref)) return 0;
      if (/^(IC|CON|HDMI|ETH|RJ|BTB|PCIE|SD|SIM|P|VR|Q|SW|Y|X)\d/i.test(ref)) return 1;
      if (/^(L|FB|D|TP|R)\d/i.test(ref)) return 2;
      if (/^C\d/i.test(ref)) return 3;
      return 4;
    }

    function populateGndNetAndCatalog() {
      const ident = gndState.ident;
      const netSel = $('gndNetSelect');
      if (netSel) {
        if (!ident || !Array.isArray(ident.gnd_nets) || ident.gnd_nets.length === 0) {
          const hint = !state.boardToken ? '请先读取 PCB' : gndState.identifyRun ? '识别地网络中…' : '待识别地网络';
          netSel.innerHTML = '<option value="">' + hint + '</option>';
          netSel.disabled = true;
          netSel.title = hint;
        } else {
          netSel.disabled = false;
          netSel.innerHTML = ident.gnd_nets.map((n) =>
            '<option value="' + escapeHtml(n) + '" title="' + escapeHtml(n) + '"' + (n === ident.primary_gnd_net ? ' selected' : '') + '>' + escapeHtml(n) + '</option>'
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
          padSel.innerHTML = '<option value="" title="' + escapeHtml(promptText) + '">' + escapeHtml(promptText) + '</option>' +
            displayEntries.map(({ pad: p, idx }) => {
              const txt = p.label + ' · ' + p.layer + ' (' + p.x_mm + ', ' + p.y_mm + ' mm)';
              return '<option value="' + idx + '" title="' + escapeHtml(txt) + '">' + escapeHtml(txt) + '</option>';
            }).join('');
          padSel.title = '选择 GND 焊盘手动添加端口';
        }
      }
    }

    function renderPortSummary() {
      const ident = gndState.ident;
      const row = $('gndPortSummary');
      if (!row) return;
      row.hidden = !ident || !state.boardToken || gndState.identifiedToken !== state.boardToken;
      if (row.hidden) return;
      const res = gndState.scanResult;
      const ref = res?.reference_anchor || ident.reference_anchor;
      const active = gndState.aggressors.filter(a => a.enabled);
      const probes = gndState.victims.filter(v => v.enabled);
      const caps = $('chkGndDecaps')?.checked === false ? [] : gndState.decaps.filter(c => !c.unbound);
      const vias = res?.summary?.stitching_via_count ?? ident.gnd_via_count;
      const describe = (id, title, items, limit) => {
        const el = $(id);
        if (!el) return;
        const refs = items.map(p => p.refdes || p.label || p.port_id);
        el.textContent = title + ' ' + (refs.slice(0, limit).join('、') || '0')
          + (refs.length > limit ? ' +' + (refs.length - limit) : '');
        el.title = refs.join('、');
      };
      describe('gndActiveSources', '干扰源', active, 3);
      describe('gndActiveProbes', '敏感端', probes, 3);
      describe('gndActiveCaps', '去耦', caps, 3);
      updateText('gndActiveVias', '地孔 ' + (vias ?? '—'));
      updateText('gndActiveRef', '参考地 ' + (ref?.refdes ? ref.refdes + '.' + ref.pin : ref?.label || '—'));
      const splitDomains = Array.isArray(ident.split_ground_domains) ? ident.split_ground_domains : [];
      let splitEl = $('gndSplitDomainPill');
      if (splitDomains.length > 1) {
        if (!splitEl && typeof document !== 'undefined' && typeof document.createElement === 'function' && typeof row.appendChild === 'function') {
          splitEl = document.createElement('span');
          splitEl.id = 'gndSplitDomainPill';
          splitEl.className = 'ep-prov-pill ep-prov-derived';
          row.appendChild(splitEl);
        }
        if (splitEl) {
          const names = splitDomains.map((d) => d.net || d.domain).filter(Boolean);
          const detail = splitDomains.map((d) => {
            const bridges = Array.isArray(d.bridge_refs) && d.bridge_refs.length ? (' 桥接:' + d.bridge_refs.join(',')) : '';
            return (d.net || d.domain) + ' (' + (d.pad_count ?? 0) + '焊盘' + bridges + ')';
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

    function renderKpis() {
      const res = gndState.scanResult;
      const s = (res && res.summary) || {};
      const netName = (res && res.gnd_net) || (gndState.ident && gndState.ident.primary_gnd_net) || 'GND';
      const prov = {
        scope: 'net',
        net: netName,
        source: res ? (res.cache_hit ? 'cache_memory' : 'computed') : 'none',
      };

      if (res?.partial) {
        // A peak among available samples is not yet a resonance diagnosis.
        const label = res.stopped ? '未完成' : '计算中…';
        const sampled = '已算 ' + res.frequencies_hz.length + ' 个频点';
        const metric = (id, name, unit, value, subtext) => {
          const el = $(id);
          if (el) el.outerHTML = EDS.MetricAtom({
            id, label: name, unit: value == null ? '' : unit, value, displayValue: value == null ? label : undefined,
            digits: 2, compact: true, subtext, provenance: prov,
          });
        };
        metric('gndKpiCrossover', '直流自阻', 'mΩ', s.z_dc_self_mohm, sampled);
        metric('gndKpiResonance', '当前 |Z| 峰值', 'mΩ', s.z_peak_self_mohm, sampled);
        metric('gndKpiTransferZ', '当前最大 |Z21|', 'mΩ', s.peak_gnd_transfer_z_mohm, sampled);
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
          metricKey: 'gnd_peak_resonance_mhz',
          termKey: 'f_anti', label: '主谐振峰 f_anti',
          value: s.gnd_peak_resonance_mhz,
          unit: 'MHz',
          digits: 1,
          compact: true,
          subtermKey: s.z_peak_self_mohm != null ? 'z_mag' : null,
          subtext: s.z_peak_self_mohm != null ? (srfTxt + '峰值 |Z| ' + fmtNum(s.z_peak_self_mohm, 1) + ' mΩ') : '含分布电容与退耦回路',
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

    function renderPortList() {
      renderPortSummary();
      const host = $('gndPortListHost');
      const addBar = $('gndAddPortBar');
      if (!host) return;

      if (!state.boardToken) {
        host.textContent = '读取 PCB 后可识别回流端口。';
        if (addBar) addBar.style.display = 'none';
        return;
      }

      if (addBar) {
        addBar.style.display = gndState.consoleTab === 'decaps' ? 'none' : 'flex';
      }

      if (gndState.consoleTab === 'aggressors') {
        if (gndState.aggressors.length === 0) {
          host.innerHTML = EDS.EmptyState({ title: '暂无噪声攻击源', description: '请点击下方「恢复默认」重新识别，或选择 GND 焊盘手动添加。' });
          return;
        }
        host.innerHTML = gndState.aggressors.map((a, idx) => {
          const confLvl = resolveAggConfidenceLevel(a);
          const confText = a.port_id?.startsWith('agg_manual_') ? '手动' : CONFIDENCE_LABELS[confLvl];
          const wfSrc = a.waveform_source || (a.port_id?.startsWith('agg_manual_') ? 'user' : (a.waveform_assumed === false ? 'datasheet_catalog' : 'heuristic_default'));
          const wfBasis = [a.waveform_basis, a.datasheet_ref].filter(Boolean).join(' · ');
          const wfPill = gndProvPill(wfSrc, a.waveform_confidence, wfBasis);
          return '<div class="gnd-port-card' + (a.enabled ? '' : ' disabled-port') + (confLvl === 'low' ? ' is-low-conf' : '') + '" data-agg-idx="' + idx + '">' +
            '<div class="gnd-port-head">' +
              '<input type="checkbox" class="gnd-agg-chk" data-idx="' + idx + '"' + (a.enabled ? ' checked' : '') + ' title="参与本次噪声注入扫描" />' +
              '<span class="gnd-port-name" title="' + escapeHtml(a.label) + '">' + escapeHtml(a.label) + '</span>' +
              '<span class="gnd-conf-badge is-' + confLvl + '">' + escapeHtml(confText) + '</span>' +
              wfPill +
              '<span class="gnd-port-kind">' + escapeHtml(KIND_LABELS[a.kind] || a.kind) + '</span>' +
              '<button type="button" class="btn btn-xs btn-ghost gnd-agg-del" data-idx="' + idx + '" title="移除此注入源">✕</button>' +
            '</div>' +
            '<div class="gnd-port-meta mono">' + escapeHtml(a.layer + ' (' + fmtNum(a.x_mm, 1) + ', ' + fmtNum(a.y_mm, 1) + ' mm)') + (a.part_family ? (' · ' + escapeHtml(a.part_family)) : '') + '</div>' +
            '<div class="gnd-port-params">' +
              '<label class="gnd-mini-field"><span>波形</span><select class="gnd-agg-wf" data-idx="' + idx + '" title="选择注入激励波形">' +
                '<option value="trapezoid" title="梯形开关脉冲"' + (a.waveform === 'trapezoid' ? ' selected' : '') + '>梯形开关脉冲</option>' +
                '<option value="unit_ac" title="单位扫频 (平谱)"' + (a.waveform === 'unit_ac' ? ' selected' : '') + '>单位扫频 (平谱)</option>' +
                '<option value="single_tone" title="单频正弦"' + (a.waveform === 'single_tone' ? ' selected' : '') + '>单频正弦</option>' +
              '</select></label>' +
              '<label class="gnd-mini-field"><span>I_pk(A)</span><input type="number" step="0.05" min="0.005" class="gnd-agg-ipk" data-idx="' + idx + '" value="' + escapeHtml(a.current_peak_a) + '" /></label>' +
              '<label class="gnd-mini-field"><span>f_sw(MHz)</span><input type="number" step="0.5" min="0.01" class="gnd-agg-fsw" data-idx="' + idx + '" value="' + escapeHtml(a.fundamental_mhz) + '" /></label>' +
              '<label class="gnd-mini-field"><span>t_r(ns)</span><input type="number" step="0.5" min="0.1" class="gnd-agg-tr" data-idx="' + idx + '" value="' + escapeHtml(a.rise_time_ns) + '" /></label>' +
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
          if (pill) pill.outerHTML = gndProvPill('user', 'high', '用户手动编辑波形参数');
        };

        host.querySelectorAll('.gnd-agg-chk').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            if (gndState.aggressors[i]) {
              gndState.aggressors[i].enabled = Boolean(el.checked);
              gndState.portsDirty = true;
              renderPortList();
              scheduleField();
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
            scheduleField();
          });
        });
        host.querySelectorAll('.gnd-agg-wf').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            if (gndState.aggressors[i]) { gndState.aggressors[i].waveform = el.value; gndState.portsDirty = true; markWaveformEdited(i); }
          });
        });
        host.querySelectorAll('.gnd-agg-ipk').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            const v = Number(el.value);
            if (gndState.aggressors[i] && Number.isFinite(v) && v > 0) { gndState.aggressors[i].current_peak_a = v; gndState.portsDirty = true; markWaveformEdited(i); }
          });
        });
        host.querySelectorAll('.gnd-agg-fsw').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            const v = Number(el.value);
            if (gndState.aggressors[i] && Number.isFinite(v) && v > 0) { gndState.aggressors[i].fundamental_mhz = v; gndState.portsDirty = true; markWaveformEdited(i); }
          });
        });
        host.querySelectorAll('.gnd-agg-tr').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            const v = Number(el.value);
            if (gndState.aggressors[i] && Number.isFinite(v) && v > 0) { gndState.aggressors[i].rise_time_ns = v; gndState.portsDirty = true; markWaveformEdited(i); }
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
          const vicPill = gndProvPill(vicSrc, v.victim_confidence, vicBasis);
          return '<div class="gnd-port-card' + (v.enabled ? '' : ' disabled-port') + '" data-vic-idx="' + idx + '">' +
            '<div class="gnd-port-head">' +
              '<input type="checkbox" class="gnd-vic-chk" data-idx="' + idx + '"' + (v.enabled ? ' checked' : '') + ' title="参与曲线叠绘与耦合扫描" />' +
              '<span class="gnd-port-name" title="' + escapeHtml(v.label) + '">' + escapeHtml(v.label) + '</span>' +
              vicPill +
              '<span class="gnd-port-kind">' + escapeHtml(KIND_LABELS[v.kind] || v.kind) + '</span>' +
              '<button type="button" class="btn btn-xs btn-ghost gnd-vic-del" data-idx="' + idx + '" title="移除此观测端">✕</button>' +
            '</div>' +
            '<div class="gnd-port-meta mono">' + escapeHtml(v.layer + ' (' + fmtNum(v.x_mm, 1) + ', ' + fmtNum(v.y_mm, 1) + ' mm)') + (v.part_family ? (' · ' + escapeHtml(v.part_family)) : '') + '</div>' +
            '<div class="gnd-port-params">' +
              '<label class="gnd-mini-field"><span>噪声预算 (mV)</span><input type="number" step="1" min="0.5" class="gnd-vic-bud" data-idx="' + idx + '" value="' + escapeHtml(v.noise_budget_mv) + '" /></label>' +
            '</div>' +
          '</div>';
        }).join('');

        host.querySelectorAll('.gnd-vic-chk').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            if (gndState.victims[i]) { gndState.victims[i].enabled = Boolean(el.checked); gndState.portsDirty = true; renderPortList(); scheduleField(); }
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
            scheduleField();
          });
        });
        host.querySelectorAll('.gnd-vic-bud').forEach((el) => {
          el.addEventListener('change', () => {
            const i = Number(el.getAttribute('data-idx'));
            const v = Number(el.value);
            if (gndState.victims[i] && Number.isFinite(v) && v > 0) {
              gndState.victims[i].noise_budget_mv = v;
              gndState.victims[i].victim_source = 'user';
              gndState.victims[i].victim_basis = '用户手动设定噪声预算';
              gndState.portsDirty = true;
              const card = host.querySelector('[data-vic-idx="' + i + '"]');
              const pill = card && card.querySelector('.ep-prov-pill');
              if (pill) pill.outerHTML = gndProvPill('user', 'high', '用户手动设定噪声预算');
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
            const nomNf = Number(c.nominal_nf);
            const effNf = Number(c.derated_nf ?? c.capacitance_nf);
            const diel = String(c.dielectric || '').trim();
            const capDerateLine = (Number.isFinite(nomNf) && nomNf > 0)
              ? ('标称 ' + fmtNum(nomNf, 1) + ' nF → 有效 ' + fmtNum(Number.isFinite(effNf) && effNf > 0 ? effNf : nomNf, 1) + ' nF' + (diel ? (' (' + diel + ')') : ''))
              : (diel ? ('介质 ' + diel) : '');
            const decapPill = hasOvr
              ? gndProvPill('user', 'high', '用户试算覆盖容值/ESR/ESL')
              : gndProvPill(c.decap_source || (diel ? 'board_attribute' : 'package_template'), c.decap_confidence, c.decap_basis || '');
            return (
              '<div class="gnd-port-card' + (hasOvr ? ' is-modified' : '') + '">' +
                '<div class="gnd-port-head">' +
                  '<span class="gnd-port-name mono" title="' + escapeHtml(c.refdes + ' (' + (c.value || (fmtNum(c.capacitance_nf, 1) + ' nF')) + ')') + '">' + escapeHtml(c.refdes + ' (' + (c.value || (fmtNum(c.capacitance_nf, 1) + ' nF')) + ')') + '</span>' +
                  decapPill +
                  '<span class="gnd-port-kind mono" data-term="srf" tabindex="0">SRF ' + EDS.frequency(c.srf_mhz == null ? null : c.srf_mhz * 1e6) + '</span>' +
                '</div>' +
                (capDerateLine ? ('<div class="gnd-port-meta mono">' + escapeHtml(capDerateLine) + '</div>') : '') +
                '<div class="gnd-port-meta mono">' +
                  escapeHtml(c.power_net + ' ↔ ' + c.gnd_net + ' · ESL ' + EDS.inductance(c.esl_nh) + ' · ESR ' + fmtNum(c.esr_mohm, 1) + ' mΩ · (' + fmtNum(c.x_mm, 1) + ', ' + fmtNum(c.y_mm, 1) + ' mm)') +
                '</div>' +
                '<div class="gnd-port-meta">' + (c.unbound
                  ? '未接入本次扫描网格'
                  : c.mounting_area_mm2 > 0
                  ? '安装回路 ' + fmtNum(c.mounting_area_mm2, 3) + ' mm² · 附加 ESL ' + EDS.inductance(c.mounting_esl_nh)
                  : '') + '</div>' +
                '<div class="gnd-decap-edit-row">' +
                  '<span class="field-label">试算容值(nF)</span>' +
                  '<input type="number" step="1" min="0" class="gnd-decap-nf-input" data-ref="' + escapeHtml(c.refdes) + '" value="' + escapeHtml(curNf) + '" />' +
                  '<button type="button" class="btn btn-xs gnd-decap-preset" data-ep-track="return_cap_preset" data-ref="' + escapeHtml(c.refdes) + '" data-nf="0">开路</button>' +
                  '<button type="button" class="btn btn-xs gnd-decap-preset" data-ep-track="return_cap_preset" data-ref="' + escapeHtml(c.refdes) + '" data-nf="22">22n</button>' +
                  '<button type="button" class="btn btn-xs gnd-decap-preset" data-ep-track="return_cap_preset" data-ref="' + escapeHtml(c.refdes) + '" data-nf="100">100n</button>' +
                  '<button type="button" class="btn btn-xs gnd-decap-preset" data-ep-track="return_cap_preset" data-ref="' + escapeHtml(c.refdes) + '" data-nf="1000">1µ</button>' +
                  (hasOvr ? '<button type="button" class="btn btn-xs btn-ghost gnd-decap-reset" data-ref="' + escapeHtml(c.refdes) + '">恢复</button>' : '') +
                '</div>' +
                '<div class="gnd-decap-edit-row" style="margin-top:3px;">' +
                  '<label class="gnd-mini-field"><span>ESR(mΩ)</span><input type="number" step="1" min="0" class="gnd-decap-esr-input" style="width:54px;" data-ref="' + escapeHtml(c.refdes) + '" value="' + escapeHtml(curEsr != null ? Number(curEsr) : '') + '" /></label>' +
                  '<label class="gnd-mini-field"><span>ESL(nH)</span><input type="number" step="0.05" min="0" class="gnd-decap-esl-input" style="width:54px;" data-ref="' + escapeHtml(c.refdes) + '" value="' + escapeHtml(curEsl != null ? Number(curEsl) : '') + '" /></label>' +
                '</div>' +
              '</div>'
            );
          }).join('');

      const viaListHtml = gndState.previewVias.length
        ? '<div class="gnd-prev-via-list mono">' +
            gndState.previewVias.map((v, i) =>
              '<span class="gnd-prev-via-chip">V+' + (i + 1) + ' (' + fmtNum(v.x_mm, 1) + ', ' + fmtNum(v.y_mm, 1) + ' mm · Ø' + fmtNum(v.drill_mm, 2) + ')' +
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
          '<div class="gnd-decap-edit-row">' +
            '<label class="gnd-mini-field"><span>X(mm)</span><input type="number" step="any" id="gndPrevViaX" placeholder="—" /></label>' +
            '<label class="gnd-mini-field"><span>Y(mm)</span><input type="number" step="any" id="gndPrevViaY" placeholder="—" /></label>' +
            '<label class="gnd-mini-field"><span>孔径(mm)</span><input type="number" step="any" min="0.1" id="gndPrevViaDrill" value="' + escapeHtml(defTrialVia.drill_mm) + '" placeholder="' + escapeHtml(defTrialVia.drill_mm) + '" aria-label="候选孔孔径 (mm)" /></label>' +
            '<button type="button" class="btn btn-xs" id="btnGndAddPreviewVia" data-ep-track="return_add_via">+ 加孔试算</button>' +
          '</div>' +
          viaListHtml +
        '</div>';

      host.innerHTML = viaBoxHtml + decapsHtml;
      // Only prefill a trial point. It enters the comparison on explicit add.
      const source = gndState.aggressors.find(a => a.enabled);
      if (source && !gndState.portsDirty && hasViaData()) {
        const grid = trialGrid(defTrialVia);
        let nearest, distance = Infinity;
        for (const site of grid?.allowed.values() || []) {
          const d = Math.hypot(site.x_mm - source.x_mm, site.y_mm - source.y_mm);
          if (d < distance) { nearest = site; distance = d; }
        }
        if (nearest) {
          $('gndPrevViaX').value = nearest.x_mm;
          $('gndPrevViaY').value = nearest.y_mm;
        }
      }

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
            delete gndState.capEsrOverridesMohm[ref];
            delete gndState.capEslOverridesNh[ref];
            renderPortList();
            runReturnStudyPreview();
          }
        });
      });
      host.querySelectorAll('.gnd-decap-esr-input').forEach((el) => {
        el.addEventListener('change', () => {
          const ref = el.getAttribute('data-ref');
          const v = Number(el.value);
          if (ref && Number.isFinite(v) && v >= 0) {
            gndState.capEsrOverridesMohm[ref] = v;
            renderPortList();
            runReturnStudyPreview();
          }
        });
      });
      host.querySelectorAll('.gnd-decap-esl-input').forEach((el) => {
        el.addEventListener('change', () => {
          const ref = el.getAttribute('data-ref');
          const v = Number(el.value);
          if (ref && Number.isFinite(v) && v >= 0) {
            gndState.capEslOverridesNh[ref] = v;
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
          const defSpec = getDefaultTrialViaSpec();
          const dVal = Number(($('gndPrevViaDrill') && $('gndPrevViaDrill').value) || defSpec.drill_mm);
          if (!Number.isFinite(xVal) || !Number.isFinite(yVal)) {
            showBanner('请输入有效的候选地孔 X / Y 坐标 (mm)。', 'warn');
            return;
          }
          const addedVia = trialGrid(getDefaultTrialViaSpec(dVal))?.at(xVal, yVal);
          if (!addedVia) {
            showBanner('请先完成扫描并输入可放孔网格内的坐标，孔位将吸附到网格中心。', 'warn');
            return;
          }
          gndState.previewVias.push(addedVia);
          renderPortList();
          runReturnStudyPreview({ rollbackVia: addedVia });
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
      if (!rs && gndState.returnStudyBusy && (gndState.previewVias.length || Object.keys(gndState.capOverridesNf).length)) {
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
        const msg = formatReturnPreviewError(rs);
        strip.className = 'gnd-preview-strip is-warn';
        strip.setAttribute('role', 'alert');
        strip.innerHTML =
          '<strong>地回流过孔补偿试算失败</strong>' +
          '<span>' + escapeHtml(msg) + '</span>' +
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
          '<span class="mono">干扰源 ' + escapeHtml(gndState.aggressors.find(a => a.port_id === rs.preview_aggressor_id)?.refdes || rs.preview_aggressor_id || '') + ' · 游标 |Z_loop| ' + fmtNum(curBase, 2) + ' → ' + fmtNum(curUpd, 2) + ' mΩ' + (Number.isFinite(curSave) ? ' · Δ ' + fmtNum(-curSave, 4) + ' mΩ' : '') + '</span>' +
          '<span class="mono" data-term="z_mag" tabindex="0">全频段最大 |Z| ' + fmtNum(rs.peak_before_mohm, 2) + ' → ' + fmtNum(rs.peak_after_mohm, 2) + ' mΩ</span>' +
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
      selectedVia = null;
      placing = false;
      sweep = null;
      position = null;
      gndState.fieldView = 'before';
      scheduleField();
      gndState.previewPending = false;
      gndState.capOverridesNf = {};
      gndState.capEsrOverridesMohm = {};
      gndState.capEslOverridesNh = {};
      gndState.previewVias = [];
      gndState.previewVersion = (gndState.previewVersion || 0) + 1;
      gndState.returnStudyResult = null;
      renderPortList();
      renderReturnPreviewStrip();
      renderCurveCards();
    }

    function scanFrequencyRange() {
      const fminHzRaw = $('gndAdvFminHz') && $('gndAdvFminHz').value.trim() ? Number($('gndAdvFminHz').value) : null;
      const fminHz = fminHzRaw != null && Number.isFinite(fminHzRaw) && fminHzRaw > 0 ? fminHzRaw : 10000.0;
      const fmaxHzRaw = $('gndAdvFmaxHz') && $('gndAdvFmaxHz').value.trim() ? Number($('gndAdvFmaxHz').value) : null;
      const fmaxMhz = (fmaxHzRaw != null && Number.isFinite(fmaxHzRaw) && fmaxHzRaw > fminHz)
        ? (fmaxHzRaw / 1e6)
        : Number(($('gndFmaxSelect') && $('gndFmaxSelect').value) || 300);
      return { fminHz, fmaxMhz };
    }

    function scanParams() {
      const rules = typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : {};
      const { fminHz, fmaxMhz } = scanFrequencyRange();
      const dxCustom = $('gndAdvDxMm') && $('gndAdvDxMm').value.trim() ? Number($('gndAdvDxMm').value) : null;
      const dxMm = (dxCustom != null && Number.isFinite(dxCustom) && dxCustom >= 0.2)
        ? dxCustom
        : Number(($('gndDxSelect') && $('gndDxSelect').value) || 1.5);
      const nPtsCustom = $('gndAdvNPoints') && $('gndAdvNPoints').value.trim() ? Math.round(Number($('gndAdvNPoints').value)) : null;
      const nPts = (nPtsCustom != null && Number.isFinite(nPtsCustom) && nPtsCustom >= 5)
        ? Math.min(201, nPtsCustom)
        : (fmaxMhz >= 500 ? 41 : 33);
      const ambCustom = $('gndAdvAmbientTempC') && $('gndAdvAmbientTempC').value.trim() ? Number($('gndAdvAmbientTempC').value) : null;
      const ambTemp = (ambCustom != null && Number.isFinite(ambCustom))
        ? ambCustom
        : (Number.isFinite(Number(rules.ambientTempC)) ? Number(rules.ambientTempC) : 25.0);
      const antiCustom = $('gndAdvAntipadClearanceMm') && $('gndAdvAntipadClearanceMm').value.trim() ? Number($('gndAdvAntipadClearanceMm').value) : null;
      const antipadClearance = (antiCustom != null && Number.isFinite(antiCustom) && antiCustom >= 0)
        ? antiCustom
        : (Number.isFinite(Number(rules.antipadClearanceMm)) ? Number(rules.antipadClearanceMm) : 0.2);
      const sweepSolver = ($('gndAdvSweepSolver') && $('gndAdvSweepSolver').value) || 'auto';
      return {
        board_token: state.boardToken,
        gnd_net: ($('gndNetSelect') && $('gndNetSelect').value) || undefined,
        f_min_hz: fminHz,
        f_min_khz: fminHz / 1000.0,
        f_max_hz: fmaxMhz * 1e6,
        f_max_mhz: fmaxMhz,
        n_points: nPts,
        dx_mm: dxMm,
        ambient_temp_c: ambTemp,
        include_dc: Boolean(!$('chkGndAdvIncludeDc') || $('chkGndAdvIncludeDc').checked),
        include_skin_effect: Boolean(!$('chkGndAdvSkinEffect') || $('chkGndAdvSkinEffect').checked),
        include_inductance: Boolean(!$('chkGndAdvInductance') || $('chkGndAdvInductance').checked),
        subtract_foreign_via_antipads: Boolean(!$('chkGndAdvSubtractAntipads') || $('chkGndAdvSubtractAntipads').checked),
        antipad_clearance_mm: antipadClearance,
        sweep_solver: sweepSolver,
        include_plane_capacitance: Boolean(!$('chkGndPlaneCap') || $('chkGndPlaneCap').checked),
        include_decaps: Boolean(!$('chkGndDecaps') || $('chkGndDecaps').checked),
        include_trace_mutual: Boolean(!$('chkGndTraceMutual') || $('chkGndTraceMutual').checked),
        aggressors: gndState.aggressors.length ? gndState.aggressors : undefined,
        victims: gndState.victims.length ? gndState.victims : undefined,
      };
    }

    async function runReturnStudyPreview(opts) {
      const rollbackVia = opts && opts.rollbackVia ? opts.rollbackVia : null;
      const rollbackDraftVia = () => {
        if (!rollbackVia) return false;
        const idx = gndState.previewVias.lastIndexOf(rollbackVia);
        if (idx >= 0) {
          gndState.previewVias.splice(idx, 1);
          return true;
        }
        return false;
      };
      if (!state.boardToken) return null;
      const version = gndState.previewVersion = (gndState.previewVersion || 0) + 1;
      if (gndState.returnStudyBusy) {
        gndState.previewPending = true;
        return null;
      }
      const hasEdits = Object.keys(gndState.capOverridesNf).length > 0
        || Object.keys(gndState.capEsrOverridesMohm).length > 0
        || Object.keys(gndState.capEslOverridesNh).length > 0
        || gndState.previewVias.length > 0;
      if (!hasEdits) {
        resetReturnStudyPreview();
        showBanner('请先修改电容值或添加候选地孔。', 'warn');
        return null;
      }
      const guard = await PerformanceGuard.confirmBeforeSolve({
        taskLabel: '地回流阻抗预览',
        dxMm: scanParams().dx_mm,
        triggerSource: 'manual',
        onResume: () => runReturnStudyPreview(),
      });
      if (!guard.allowed) return null;
      const endPerfTask = PerformanceGuard.beginPerfTask(guard);
      gndState.returnStudyBusy = true;
      stopAnimation();
      gndState.returnStudyResult = null;
      renderReturnPreviewStrip();
      scheduleField();
      renderPortList();
      try {
        if (!gndState.scanResult || gndState.scanResult.partial || gndState.portsDirty) {
          const scan = await runScan({ keepTrial: true, perfGuard: guard });
          if (!scan) {
            rollbackDraftVia();
            return null;
          }
          if (version !== gndState.previewVersion) return null;
        }
        for (const [i, via] of gndState.previewVias.entries()) {
          const site = trialGrid(via, gndState.previewVias.slice(0, i))?.at(via.x_mm, via.y_mm);
          if (!site || Math.hypot(site.x_mm - via.x_mm, site.y_mm - via.y_mm) > 1e-7) {
            showBanner('网格或间距已改变，请清空后在绿色区域重新选孔。', 'warn');
            return null;
          }
        }
        const body = PerformanceGuard.applyPayload({
          ...scanParams(), full_sweep: true, include_fields: true,
          capacitance_nf: gndState.capOverridesNf,
          esr_mohm: Object.keys(gndState.capEsrOverridesMohm).length ? gndState.capEsrOverridesMohm : undefined,
          esl_nh: Object.keys(gndState.capEslOverridesNh).length ? gndState.capEslOverridesNh : undefined,
          candidate_vias: gndState.previewVias,
          reference_point: gndState.scanResult.reference_anchor,
          frequencies_hz: gndState.scanResult.frequencies_hz,
        }, guard);
        const data = await bridgeRequest(
          '/api/v1/study/return/preview',
          'POST',
          body,
          PerformanceGuard.mergeRequestOptions({ timeoutMs: 60000, allowSoftErrorCodes: ['REBUILD_REQUIRED'] }, guard)
        );
        if (version !== gndState.previewVersion || body.board_token !== state.boardToken) return null;
        gndState.returnStudyResult = data;
        gndState.fieldView = data.ok && data.field_snapshots ? 'delta' : 'before';
        if (data.ok === false || data.rebuild_required) {
          if (rollbackDraftVia()) {
            gndState.returnStudyResult = null;
          }
          const friendlyMsg = formatReturnPreviewError(data);
          showBanner(friendlyMsg, 'warn', {
            title: '地回流过孔补偿试算失败',
            detail: [data.error_code, data.error].filter(Boolean).join(': '),
          });
        } else if (data.ok && data.field_snapshots && body.candidate_vias.length) {
          $('gndMapModeSelect').value = gndState.mapMode = 'j_a_mm2';
          const segments = data.field_snapshots.grid.via_segments || [];
          const last = segments[segments.length - 1];
          if (last && last.candidate) selectedVia = last.id;
        }
        syncTrialBar();
        scheduleField();
        renderReturnPreviewStrip();
        renderCurveCards();
        return data;
      } catch (err) {
        if (version !== gndState.previewVersion) return null;
        rollbackDraftVia();
        gndState.returnStudyResult = null;
        syncTrialBar();
        scheduleField();
        renderReturnPreviewStrip();
        renderCurveCards();
        if (isReturnPreviewDomainError(err)) {
          showBanner(formatReturnPreviewError(err), 'warn', {
            title: '地回流过孔补偿试算失败',
            detail: [err.error_code, err.message || err.technical_detail].filter(Boolean).join(': '),
          });
        } else {
          showErrorBanner(err, '回流阻抗预览失败');
        }
        return null;
      } finally {
        endPerfTask();
        gndState.returnStudyBusy = false;
        syncTrialBar();
        scheduleField();
        if (!gndState.returnStudyResult) renderReturnPreviewStrip();
        if (gndState.previewPending) {
          gndState.previewPending = false;
          runReturnStudyPreview();
        }
        renderPortList();
      }
    }

    function extractLayerNames(rawLayers) {
      if (!Array.isArray(rawLayers)) return [];
      const out = [];
      for (let i = 0; i < rawLayers.length; i += 1) {
        const item = rawLayers[i];
        const name = typeof item === 'string'
          ? item.trim()
          : (item && typeof item === 'object' ? String(item.name || item.layer || '').trim() : '');
        if (name && !out.includes(name)) out.push(name);
      }
      return out;
    }

    function resolveAvailableBoardLayers() {
      const summaryLayers = extractLayerNames(state.boardSummary && state.boardSummary.layers);
      if (summaryLayers.length > 0) return summaryLayers;
      const sc = typeof currentPcbScene === 'function' ? currentPcbScene() : null;
      return extractLayerNames(sc && sc.layers);
    }

    function syncMapLayerSelect() {
      const curToken = state.boardToken || null;
      if (gndState.layerBoardToken !== curToken) {
        gndState.layerBoardToken = curToken;
        gndState.userPickedLayer = false;
        gndState._lastScanLayerRes = null;
        gndState.mapLayer = '';
      }
      const sel = $('gndMapLayerSelect');
      const res = (gndState.scanResult && gndState.identifiedToken === state.boardToken)
        ? gndState.scanResult
        : null;
      const scanLayers = (res && Array.isArray(res.layer_names)) ? extractLayerNames(res.layer_names) : [];
      const layers = scanLayers.length > 0 ? scanLayers : resolveAvailableBoardLayers();
      if (layers.length === 0) {
        if (sel && gndState._lastLayerSelectKey !== '__empty__') {
          sel.innerHTML = '<option value="">无铜层</option>';
          gndState._lastLayerSelectKey = '__empty__';
        }
        return;
      }
      if (res && scanLayers.length > 0) {
        const needScanAutoPick = (!gndState.mapLayer || !layers.includes(gndState.mapLayer))
          || (!gndState.userPickedLayer && gndState._lastScanLayerRes !== res);
        if (needScanAutoPick) {
          // Default to the layer carrying the highest DC/mid-freq share.
          const ls = res.curves && res.curves.layer_share && res.curves.layer_share.layer_series;
          let pick = layers.find((ln) => /gnd/i.test(ln)) || layers[0];
          if (Array.isArray(ls) && ls.length > 0) {
            let bestShare = -1;
            for (let i = 0; i < ls.length; i += 1) {
              const vals = ls[i].values || [];
              const avg = vals.length ? vals.reduce((a, b) => a + Number(b || 0), 0) / vals.length : 0;
              if (avg > bestShare && ls[i].layer && layers.includes(ls[i].layer)) {
                bestShare = avg;
                pick = ls[i].layer;
              }
            }
          }
          gndState.mapLayer = pick;
        }
        gndState._lastScanLayerRes = res;
      } else if (!gndState.mapLayer || !layers.includes(gndState.mapLayer)) {
        gndState.mapLayer = layers.find((ln) => /gnd/i.test(ln)) || layers[0];
      }

      if (!sel) return;
      const selectKey = layers.join('\0');
      if (gndState._lastLayerSelectKey !== selectKey) {
        sel.innerHTML = layers.map((ln) => {
          const disp = formatLayerDisplay(ln);
          return '<option value="' + escapeHtml(ln) + '" title="' + escapeHtml(disp) + '"' + (ln === gndState.mapLayer ? ' selected' : '') + '>' + escapeHtml(disp) + '</option>';
        }).join('');
        gndState._lastLayerSelectKey = selectKey;
      } else if (sel.value !== gndState.mapLayer) {
        sel.value = gndState.mapLayer;
      }
      sel.title = gndState.mapLayer ? formatLayerDisplay(gndState.mapLayer) : '选择 GND 铜层';
    }

    let engine = null;
    let flow = null;
    let animationId = 0, lastTime = 0;
    let cachedField = null;
    let currentSource = null;
    let expanded = false, placing = false, selectedVia = null;
    let fieldViewport = null, paintId = 0;
    let position = null;
    let playing = !window.matchMedia || !window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    const MAX_LAZY_CACHED_FRAMES = 16;
    const lazyFrameLru = new WeakMap();
    const lazyFrameLoad = {
      gen: 0,
      controller: null,
      fs: null,
      key: '',
      indices: [],
      loading: false,
      errorKey: '',
      errorMessage: '',
      errorPermanent: false,
      promise: null,
    };

    function activeFieldSnapshots() {
      const res = gndState.scanResult;
      const preview = gndState.returnStudyResult;
      const pair = preview && preview.ok && preview.field_snapshots;
      return pair || (res && res.field_snapshots) || null;
    }

    function isLazyFrame(frame, fs) {
      if (frame && typeof frame === 'object' && frame.lazy === true) return true;
      if (!fs || !fs.lazy_frames || !fs.scan_id) return false;
      if (!frame || typeof frame !== 'object') return true;
      if (frame.lazy === false && frame.layers && typeof frame.layers === 'object') return false;
      const hasLayers = Boolean(frame.layers && typeof frame.layers === 'object');
      const hasFlat = frame.v_mv !== undefined || frame.jx_re !== undefined;
      return !hasLayers && !hasFlat;
    }

    function getMissingLazyIndices(fs, pos) {
      if (!fs || !fs.lazy_frames || !fs.scan_id) return [];
      const frames = fs.before || fs.frames;
      if (!Array.isArray(frames) || frames.length === 0) return [];
      const clamped = Math.max(0, Math.min(frames.length - 1, Number(pos) || 0));
      const lo = Math.floor(clamped);
      const hi = Math.ceil(clamped);
      const out = [];
      if (isLazyFrame(frames[lo], fs)) out.push(lo);
      if (hi !== lo && isLazyFrame(frames[hi], fs)) out.push(hi);
      return out;
    }

    function touchLazyFrameCache(fs, idx, originalStub, protectedIndices) {
      let lru = lazyFrameLru.get(fs);
      if (!lru) {
        lru = new Map();
        lazyFrameLru.set(fs, lru);
      }
      const stub = lru.has(idx) ? lru.get(idx) : originalStub;
      lru.delete(idx);
      lru.set(idx, stub);
      if (lru.size <= MAX_LAZY_CACHED_FRAMES) return;
      const frames = fs.before || fs.frames;
      const keep = new Set(protectedIndices || []);
      for (const [evictIdx, evictStub] of lru.entries()) {
        if (lru.size <= MAX_LAZY_CACHED_FRAMES) break;
        if (keep.has(evictIdx)) continue;
        if (Array.isArray(frames) && evictStub) {
          frames[evictIdx] = Object.assign({}, evictStub, { lazy: true });
        }
        lru.delete(evictIdx);
      }
    }

    function syncLazyLoadingUi(loading, errMsg) {
      const pane = $('gndMapPane');
      if (pane && pane.dataset) {
        if (loading) pane.dataset.lazyLoading = 'true';
        else delete pane.dataset.lazyLoading;
      }
      const readout = $('gndMapReadout');
      if (readout && readout.dataset) {
        if (loading) readout.dataset.lazyLoading = 'true';
        else delete readout.dataset.lazyLoading;
      }
      if (loading) {
        updateText('gndMapLegend', '正在按需加载该频点场图…');
      } else if (errMsg) {
        updateText('gndMapLegend', errMsg);
      }
    }

    function abortLazyFrameLoad() {
      lazyFrameLoad.gen += 1;
      if (lazyFrameLoad.controller) {
        try { lazyFrameLoad.controller.abort(); } catch (_e) { /* ignore */ }
        lazyFrameLoad.controller = null;
      }
      lazyFrameLoad.fs = null;
      lazyFrameLoad.key = '';
      lazyFrameLoad.indices = [];
      lazyFrameLoad.loading = false;
      lazyFrameLoad.errorKey = '';
      lazyFrameLoad.errorMessage = '';
      lazyFrameLoad.errorPermanent = false;
      lazyFrameLoad.promise = null;
      syncLazyLoadingUi(false);
    }

    function ensureLazyFramesForPos(fs, pos, opts) {
      if (!fs || !fs.lazy_frames || !fs.scan_id) return null;
      const frames = fs.before || fs.frames;
      if (!Array.isArray(frames) || frames.length === 0) return null;
      const forceRetry = Boolean(opts && opts.forceRetry);
      const clamped = Math.max(0, Math.min(frames.length - 1, Number(pos) || 0));
      const lo = Math.floor(clamped);
      const hi = Math.ceil(clamped);
      const protectedIndices = lo === hi ? [lo] : [lo, hi];
      const lru = lazyFrameLru.get(fs);
      if (lru) {
        if (lru.has(lo)) touchLazyFrameCache(fs, lo, lru.get(lo), protectedIndices);
        if (hi !== lo && lru.has(hi)) touchLazyFrameCache(fs, hi, lru.get(hi), protectedIndices);
      }
      const missing = getMissingLazyIndices(fs, pos);
      if (missing.length === 0) {
        if (lazyFrameLoad.loading) abortLazyFrameLoad();
        return null;
      }
      const reqKey = String(fs.scan_id) + ':' + missing.join(',');
      if (forceRetry && lazyFrameLoad.errorKey === reqKey && !lazyFrameLoad.errorPermanent) {
        lazyFrameLoad.errorKey = '';
        lazyFrameLoad.errorMessage = '';
      }
      if (lazyFrameLoad.errorKey === reqKey && lazyFrameLoad.fs === fs) {
        if (sweep) {
          sweep = null;
          position = null;
          stopAnimation();
          scheduleField();
        }
        syncLazyLoadingUi(false, lazyFrameLoad.errorMessage || '该频点场图缓存已过期，请重新扫描');
        return null;
      }
      if (lazyFrameLoad.loading && lazyFrameLoad.fs === fs && lazyFrameLoad.key === reqKey) {
        syncLazyLoadingUi(true);
        return lazyFrameLoad.promise;
      }
      if (lazyFrameLoad.controller) {
        try { lazyFrameLoad.controller.abort(); } catch (_e) { /* ignore */ }
      }
      const gen = ++lazyFrameLoad.gen;
      const controller = new AbortController();
      lazyFrameLoad.controller = controller;
      lazyFrameLoad.fs = fs;
      lazyFrameLoad.key = reqKey;
      lazyFrameLoad.indices = missing.slice();
      lazyFrameLoad.loading = true;
      lazyFrameLoad.errorKey = '';
      lazyFrameLoad.errorMessage = '';
      lazyFrameLoad.errorPermanent = false;
      syncLazyLoadingUi(true);

      const endpoint = (fs.frame_endpoint && typeof fs.frame_endpoint === 'string')
        ? fs.frame_endpoint
        : '/api/v1/gnd-return/frame';
      const scanId = String(fs.scan_id);

      const promise = (async () => {
        try {
          for (let k = 0; k < missing.length; k += 1) {
            const idx = missing[k];
            if (gen !== lazyFrameLoad.gen || controller.signal.aborted) return false;
            if (!isLazyFrame(frames[idx], fs)) continue;
            const prevStub = frames[idx] && typeof frames[idx] === 'object'
              ? Object.assign({}, frames[idx])
              : { freq_index: idx, lazy: true };
            const url = endpoint
              + '?scan_id=' + encodeURIComponent(scanId)
              + '&freq_index=' + encodeURIComponent(String(idx));
            const resp = await bridgeRequest(url, 'GET', null, {
              signal: controller.signal,
              timeoutMs: 15000,
            });
            if (gen !== lazyFrameLoad.gen || controller.signal.aborted) return false;
            const frameData = resp && resp.frame && typeof resp.frame === 'object' ? resp.frame : null;
            if (!frameData) throw new Error('未收到该频点的场图数据');
            const hydrated = Object.assign({}, prevStub, frameData);
            delete hydrated.lazy;
            frames[idx] = hydrated;
            touchLazyFrameCache(fs, idx, prevStub, protectedIndices);
          }
          if (gen !== lazyFrameLoad.gen || controller.signal.aborted) return false;
          lazyFrameLoad.loading = false;
          lazyFrameLoad.controller = null;
          lazyFrameLoad.key = '';
          lazyFrameLoad.indices = [];
          lazyFrameLoad.promise = null;
          cachedField = null;
          if (sweep && sweep.cache) sweep.cache = {};
          syncLazyLoadingUi(false);
          scheduleField();
          return true;
        } catch (err) {
          if (gen !== lazyFrameLoad.gen || controller.signal.aborted
              || (err && (err.cancelled || err.name === 'AbortError'))) {
            return false;
          }
          lazyFrameLoad.loading = false;
          lazyFrameLoad.controller = null;
          lazyFrameLoad.key = '';
          lazyFrameLoad.indices = [];
          lazyFrameLoad.promise = null;
          lazyFrameLoad.errorKey = reqKey;
          lazyFrameLoad.errorPermanent = Boolean(err && err.httpStatus === 404);
          lazyFrameLoad.errorMessage = lazyFrameLoad.errorPermanent
            ? '该频点场图缓存已过期，请重新扫描'
            : '按需加载频点场图失败，请重试';
          if (sweep) {
            sweep = null;
            position = null;
            stopAnimation();
          }
          syncLazyLoadingUi(false, lazyFrameLoad.errorMessage);
          scheduleField();
          return false;
        }
      })();
      lazyFrameLoad.promise = promise;
      return promise;
    }

    function isSolverJobRunning() {
      if (gndState.busy || gndState.scanRun || gndState.returnStudyBusy) return true;
      if (typeof state !== 'undefined' && state) {
        if (Number(state.activeBusyTasks) > 0 || state.analysisRun || state.railScanRunning) return true;
      }
      if (
        typeof ProgressiveRunner !== 'undefined' && ProgressiveRunner
        && typeof ProgressiveRunner.getActiveHudSummary === 'function'
        && ProgressiveRunner.getActiveHudSummary()
      ) {
        return true;
      }
      return false;
    }

    function stopAnimation() {
      cancelAnimationFrame(animationId);
      animationId = 0;
      lastTime = 0;
    }

    function isFieldActive() {
      return gndState.open && (expanded || !gndState.consoleCollapsed) && !document.hidden;
    }

    function scheduleField() {
      if (!isFieldActive()) { stopAnimation(); return; }
      if (sweep) sweep.nextReadout = 0;
      if (paintId) return;
      paintId = requestAnimationFrame(() => {
        paintId = 0;
        renderFieldCanvas();
      });
    }

    let sweep = null, frequencyAxis = null;
    let scaleMode = '', logScale = true, lockedRange = null, shownRange = null;
    let legendKey = '';
    const scalePrefs = new Map();

    function showPhase() {
      const deg = flow && flow.ac ? Math.round(flow.phase * 180 / Math.PI) : 0;
      const label = flow && flow.ac ? deg + '°' : 'DC';
      if ($('gndPhase').textContent !== label) {
        $('gndPhase').textContent = label;
        $('gndPhaseAngle').value = deg;
      }
      if (flow?.selectedVia) updateText('gndViaDirection', flow.viaDirection());
    }

    function updateText(id, value) {
      const element = $(id);
      if (!element) return;
      if (element.textContent !== value) element.textContent = value;
      if (element.title !== value) element.title = value;
    }

    function syncFrequencyList(freqs, pos) {
      if (frequencyAxis !== freqs) {
        frequencyAxis = freqs;
        const options = freqs.map((f, i) => {
          const lbl = formatFreqFull(f);
          return '<option value="' + i + '" title="' + escapeHtml(lbl) + '">' + escapeHtml(lbl) + '</option>';
        }).join('');
        for (const id of ['gndFrequencyList', 'gndSweepStart', 'gndSweepEnd']) $(id).innerHTML = options;
        $('gndSweepEnd').selectedIndex = freqs.length - 1;
      }
      const list = $('gndFrequencyList');
      if (freqs.length && list.selectedIndex !== Math.round(pos)) list.selectedIndex = Math.round(pos);
      $('btnGndSweep').disabled = freqs.length < 2 || $('gndSweepStart').value === $('gndSweepEnd').value;
      updateText('btnGndSweep', sweep ? '停止扫频' : '播放扫频');
      $('gndSweepStart').disabled = $('gndSweepEnd').disabled = Boolean(sweep);
    }

    function animate(time) {
      animationId = 0;
      if (!flow || !isFieldActive() || isSolverJobRunning()) {
        lastTime = 0;
        return;
      }
      const dt = lastTime ? Math.min(0.08, (time - lastTime) / 1000) : 1 / 60;
      lastTime = time;
      if (sweep) {
        const fs = activeFieldSnapshots();
        const curPos = position == null ? sweep.start : position;
        if (fs && getMissingLazyIndices(fs, curPos).length > 0) {
          ensureLazyFramesForPos(fs, curPos);
          return;
        }
        // Hold phase constant so the frequency response is directly comparable.
        sweep.elapsed += dt;
        const t = sweep.elapsed / sweep.duration;
        if (t >= 1) setCursorIndex(sweep.end);
        else {
          position = sweep.start + (sweep.end - sweep.start) * t;
          // A camera or settings change already queued a full redraw this frame.
          if (paintId) {
            cancelAnimationFrame(paintId);
            paintId = 0;
          }
          renderFieldCanvas(dt);
        }
        return;
      }
      flow.advancePhase(dt);
      if (flow.mode !== 'none') engine.paintMotion(ctx => flow.draw(ctx, dt));
      showPhase();
      if (playing) animationId = requestAnimationFrame(animate);
    }

    function setConsoleCollapsed(collapsed) {
      gndState.consoleCollapsed = collapsed;
      const wbBody = $('gndWbBody');
      if (wbBody && wbBody.classList) wbBody.classList.toggle('left-collapsed', collapsed);
      const btnToggle = $('btnGndToggleConsole');
      if (btnToggle) {
        // In curve view the map toolbar disappears with the left pane.
        const anchor = collapsed && !expanded ? $('btnGndJumpRes') : $('btnGndNoise');
        if (typeof anchor?.after === 'function') anchor.after(btnToggle);
        else if (anchor?.parentNode && typeof anchor.parentNode.insertBefore === 'function') anchor.parentNode.insertBefore(btnToggle, anchor.nextSibling || null);
        btnToggle.textContent = collapsed ? '展开控制台' : '收起控制台';
        btnToggle.setAttribute('aria-expanded', String(!collapsed));
      }
    }

    function setKpiCollapsed(collapsed) {
      const panel = $('gndWorkbenchPanel');
      if (panel) panel.classList.toggle('kpi-collapsed', Boolean(collapsed));
      const btn = $('btnGndToggleKpi');
      if (btn) {
        btn.textContent = collapsed ? '展开指标' : '收起指标';
        btn.setAttribute('aria-expanded', String(!collapsed));
      }
      scheduleField();
    }

    function setPortsPaneCollapsed(collapsed) {
      const pane = $('gndConsolePane');
      if (!pane) return;
      const isCollapsed = Boolean(collapsed);
      pane.classList.toggle('is-collapsed', isCollapsed);
      const btn = $('btnGndTogglePorts');
      if (btn) {
        btn.textContent = isCollapsed ? '展开' : '收起';
        btn.setAttribute('aria-expanded', String(!isCollapsed));
      }
      if (isCollapsed && $('gndMapPane')?.classList.contains('is-collapsed')) {
        setMiniMapCollapsed(false);
      }
      scheduleField();
    }

    function setMiniMapCollapsed(collapsed) {
      const map = $('gndMapPane');
      if (!map || expanded) return;
      const isCollapsed = Boolean(collapsed);
      map.classList.toggle('is-collapsed', isCollapsed);
      const btn = $('btnGndToggleMiniMap');
      if (btn) {
        btn.textContent = isCollapsed ? '展开' : '收起';
        btn.setAttribute('aria-expanded', String(!isCollapsed));
      }
      if (isCollapsed && $('gndConsolePane')?.classList.contains('is-collapsed')) {
        setPortsPaneCollapsed(false);
      }
      scheduleField();
    }

    function leaveField() {
      stopAnimation();
      sweep = null;
      position = null;
      placing = false;
    }

    function expandField(value) {
      expanded = value;
      const pane = $('gndMapPane');
      const wbBody = $('gndWbBody');
      if (wbBody && wbBody.classList) wbBody.classList.toggle('field-expanded', expanded);
      const btnExpand = $('btnGndExpand');
      if (btnExpand) {
        btnExpand.textContent = expanded ? '返回曲线' : '展开场图';
        if (typeof btnExpand.setAttribute === 'function') {
          btnExpand.setAttribute('aria-expanded', String(expanded));
        }
      }
      setConsoleCollapsed(expanded);
      if (expanded) {
        if (pane) pane.classList.remove('is-collapsed');
        const btnMini = $('btnGndToggleMiniMap');
        if (btnMini) {
          btnMini.textContent = '收起';
          btnMini.setAttribute('aria-expanded', 'true');
        }
        const host = $('gndChartsHost');
        if (pane && host && host.parentElement && typeof host.parentElement.insertBefore === 'function') {
          host.parentElement.insertBefore(pane, host);
        }
        const freqList = $('gndFrequencyList');
        if (freqList) freqList.selectedIndex = -1;
      } else {
        const wbLeft = $('gndWbLeft');
        if (pane && wbLeft && typeof wbLeft.appendChild === 'function') {
          wbLeft.appendChild(pane);
        }
        if (sweep) setCursorIndex(Math.round(position));
        renderCurveCards();
      }
      scheduleField();
    }

    function resetScale(mode) {
      if (!mode) scalePrefs.clear();
      scaleMode = mode;
      logScale = mode === 'j_a_mm2';
      lockedRange = null;
      const scaleErr = $('gndScaleError');
      if (scaleErr) scaleErr.hidden = true;
    }

    function syncScale(field, mode, refreshUi) {
      const key = (field.delta ? 'delta-' : '') + mode;
      const changed = scaleMode !== key;
      if (scaleMode !== key) {
        if (scaleMode) scalePrefs.set(scaleMode, { logScale, lockedRange });
        resetScale(key);
        if (scalePrefs.has(key)) {
          ({ logScale, lockedRange } = scalePrefs.get(key));
        }
      }
      const range = shownRange = GndField.plotRange(field, logScale, lockedRange);
      field.hm.logScale = range.logScale;
      if (!refreshUi && !changed) return range;
      $('gndAuto').checked = !lockedRange;
      $('gndLog').checked = range.logScale;
      $('gndLog').disabled = field.delta;
      $('gndLinear').checked = !range.logScale;
      $('btnGndScaleApply').disabled = $('gndMax').disabled = !lockedRange;
      $('gndMin').disabled = !lockedRange || field.delta;
      for (const [id, value, label] of [['gndMax', range.max, '上限'], ['gndMin', range.min, '下限']]) {
        const input = $(id);
        const kind = range.logScale ? 'log' : 'linear';
        if (!lockedRange || changed || input.dataset.scale !== kind) {
          input.dataset.scale = kind;
          input.step = 'any';
          input.title = range.logScale ? '输入以 10 为底的指数，例如 -3 表示 10⁻³' : '色标' + label;
          document.querySelector('label[for="' + id + '"]').textContent = label + (range.logScale ? ' 10^' : '');
          input.value = Number((range.logScale ? Math.log10(value) : value).toPrecision(7));
        }
      }
      return range;
    }

    function applyScale() {
      const read = id => logScale ? 10 ** $(id).valueAsNumber : $(id).valueAsNumber;
      const min = read('gndMin'), max = read('gndMax');
      const delta = cachedField && cachedField.delta;
      const error = $('gndScaleError');
      error.hidden = delta ? max > 0 && Number.isFinite(2 * max)
        : max > min && (logScale ? min > 0 && Number.isFinite(max / min) : min >= 0);
      if (!error.hidden) {
        error.textContent = delta ? '差分上限须大于 0' : logScale ? '请输入有效指数，下限指数须小于上限指数' : '须满足 0 ≤ 下限 < 上限';
        return;
      }
      lockedRange = { min: delta ? -max : min, max };
      if (delta) $('gndMin').value = -max;
      scheduleField();
    }

    function fmtNoiseMv(value) {
      return value == null || !Number.isFinite(Number(value)) ? '—' : EDS.reading(value, 2) + ' mV';
    }

    function resolveFieldDisplayUnit(maxAbs, voltage) {
      const a = Math.abs(Number(maxAbs) || 0);
      if (voltage) {
        if (a >= 1000) return { scale: 1e-3, unit: 'V' };
        if (a > 0 && a < 0.01) return { scale: 1e3, unit: 'µV' };
        return { scale: 1, unit: 'mV' };
      }
      if (a >= 1000) return { scale: 1e-3, unit: 'kA/mm²' };
      if (a > 0 && a < 0.01) return { scale: 1e3, unit: 'mA/mm²' };
      return { scale: 1, unit: 'A/mm²' };
    }

    function formatColorbarTick(scaledVal) {
      const n = Number(scaledVal);
      if (!Number.isFinite(n)) return '—';
      const a = Math.abs(n);
      if (a < 1e-12) return '0';
      let digits;
      if (a >= 100) digits = 0;
      else if (a >= 10) digits = 1;
      else if (a >= 1) digits = 2;
      else if (a >= 0.01) digits = 3;
      else digits = 4;
      const fixed = n.toFixed(digits);
      if (digits === 0) return fixed === '-0' ? '0' : fixed;
      const trimmed = fixed.replace(/(\.\d*?[1-9])0+$/, '$1').replace(/\.0+$/, '');
      return trimmed === '-0' ? '0' : trimmed;
    }

    function drawLegend(field, range, voltage) {
      const { min, max, logScale } = range;
      const maxAbs = Math.max(Math.abs(min), Math.abs(max), Math.abs(field.peak || 0));
      const { scale, unit } = resolveFieldDisplayUnit(maxAbs, voltage);
      const name = (field.delta ? 'Δ' : '') + (voltage ? '|V|' : '|J|');
      $('gndColorKey').hidden = false;
      const peakText = (field.delta ? '最大绝对差 ' : '峰值 ') + formatColorbarTick((field.peak || 0) * scale) + ' ' + unit;
      updateText('gndPlotPeak', peakText);
      const key = [name, min, max, logScale, !!lockedRange, unit].join('/');
      if (key === legendKey) return;
      legendKey = key;
      updateText('gndMapScale', name + ' [' + unit + ']');
      updateText('gndScaleType', (logScale ? '对数' : '线性') + (lockedRange ? ' · 固定' : ' · 自动'));
      const bar = $('gndScaleBar');
      const tickIntervals = 6;
      while (bar.children.length > tickIntervals + 1) bar.lastElementChild.remove();
      for (let i = 0; i <= tickIntervals; i++) {
        const t = 1 - i / tickIntervals;
        const value = PcbCanvasEngine.levelAt(min, max, logScale, t);
        if (!bar.children[i]) {
          const tick = document.createElement('span');
          bar.appendChild(tick);
        }
        const tickEl = bar.children[i];
        tickEl.style.top = (100 * i / tickIntervals) + '%';
        const text = formatColorbarTick(value * scale);
        if (tickEl.textContent !== text) tickEl.textContent = text;
        tickEl.title = text + ' ' + unit;
      }
      const stops = [];
      for (let i = 0; i <= 16; i++) {
        const t = 1 - i / 16;
        stops.push('rgb(' + field.ramp(t).join(',') + ')');
      }
      bar.style.background = 'linear-gradient(to bottom,' + stops.join(',') + ')';
    }

    function drawDimensions(ctx) {
      if (!engine.cam.isFitted || engine.viewport.width < 400 || engine.viewport.height < 260) return;
      const [x0, y0, x1, y1] = engine.getBoardBbox();
      const [left, bottom] = engine.worldToScreen(x0, y0);
      const [right, top] = engine.worldToScreen(x1, y1);
      ctx.save();
      ctx.lineWidth = 1;
      ctx.fillStyle = ctx.strokeStyle = getCssToken('--field-warning');
      ctx.font = '12px Consolas, monospace';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      const dimension = (length, mm) => {
        const label = Number(mm.toFixed(3)) + ' mm';
        const gap = ctx.measureText(label).width / 2 + 6;
        if (length < 2 * gap + 20) return;
        ctx.beginPath();
        for (const x of [0, length]) {
          const dir = x ? -1 : 1;
          ctx.moveTo(x, 4);
          ctx.lineTo(x, 31);
          ctx.moveTo(x, 25);
          ctx.lineTo(length / 2 - dir * gap, 25);
          ctx.moveTo(x + dir * 6, 22);
          ctx.lineTo(x, 25);
          ctx.lineTo(x + dir * 6, 28);
        }
        ctx.stroke();
        ctx.fillText(label, length / 2, 25);
      };
      ctx.translate(left, bottom);
      dimension(right - left, x1 - x0);
      ctx.translate(0, top - bottom);
      ctx.rotate(Math.PI / 2);
      dimension(bottom - top, y1 - y0);
      ctx.restore();
    }

    function drawAnnotations(ctx, res, theme, screenVias) {
      const labels = [];
      if (placing) drawTrialSites(ctx);
      drawDimensions(ctx);
      const showPins = $('chkGndPins').checked && engine.viewport.height >= 160;
      if (!showPins && !gndState.previewVias.length) return labels;
      const path = res.curves && res.curves.spatial_profile && res.curves.spatial_profile.path_points_mm;
      ctx.save();
      if (showPins && Array.isArray(path) && path.length >= 2) {
        ctx.strokeStyle = 'rgba(23,40,56,0.58)';
        ctx.lineWidth = 1.2;
        ctx.setLineDash([5, 3]);
        ctx.beginPath();
        path.forEach(([x, y], i) => {
          const [px, py] = engine.worldToScreen(x, y);
          if (i) ctx.lineTo(px, py);
          else ctx.moveTo(px, py);
        });
        ctx.stroke();
        ctx.setLineDash([]);
      }
      const pin = (p, color, label) => {
        const [x, y] = engine.worldToScreen(p.x_mm, p.y_mm);
        const w = ctx.measureText(label).width + 14;
        const h = 18;
        const pos = GndField.placePortLabel(x, y, w, h, engine.viewport, labels, screenVias);
        const ox = x + (pos ? pos[0] : 0);
        const oy = y + (pos ? pos[1] : 0);
        ctx.strokeStyle = color;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x, y);
        if (pos) ctx.lineTo(ox + w * 0.5, oy + h * 0.5);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(x, y, 4, 0, 2 * Math.PI);
        ctx.fillStyle = color;
        ctx.fill();
        ctx.strokeStyle = getCssToken('--field-white');
        ctx.lineWidth = 1.7;
        ctx.stroke();
        if (!pos) return;
        labels.push([ox, oy, w, h]);
        ctx.beginPath();
        ctx.rect(ox, oy, w, h);
        ctx.fillStyle = getCssToken('--field-overlay');
        ctx.fill();
        ctx.strokeStyle = color;
        ctx.lineWidth = 0.9;
        ctx.stroke();
        ctx.fillStyle = color;
        ctx.fillText(label, ox + 7, oy + 13);
      };
      ctx.font = 'bold 11px sans-serif';
      ctx.textAlign = 'left';
      if (showPins) {
        if (res.reference_anchor) pin(res.reference_anchor, theme.cool, '0 V');
        (res.aggressors || []).forEach((a, i) => { if (a.enabled) pin(a, theme.warm, '源 ' + (i + 1)); });
        (res.victims || []).forEach((v, i) => { if (v.enabled) pin(v, theme.ink, '敏 ' + (i + 1)); });
      }
      if (Array.isArray(gndState.previewVias) && gndState.previewVias.length > 0) {
        gndState.previewVias.forEach((pv, i) => {
          const [vx, vy] = engine.worldToScreen(pv.x_mm, pv.y_mm);
          ctx.save();
          ctx.beginPath();
          ctx.arc(vx, vy, 7, 0, 2 * Math.PI);
          ctx.setLineDash([3, 2]);
          ctx.strokeStyle = getCssToken('--field-warning');
          ctx.lineWidth = 1.6;
          ctx.stroke();
          ctx.setLineDash([]);
          ctx.fillStyle = getCssToken('--field-overlay');
          ctx.fillRect(vx + 9, vy - 9, 32, 16);
          ctx.strokeStyle = getCssToken('--field-warning');
          ctx.lineWidth = 1;
          ctx.strokeRect(vx + 9, vy - 9, 32, 16);
          ctx.fillStyle = getCssToken('--field-warning');
          ctx.font = 'bold 11px Consolas, monospace';
          ctx.fillText('V+' + (i + 1), vx + 13, vy + 3);
          labels.push([vx + 9, vy - 9, 32, 16]);
          ctx.restore();
        });
      }
      ctx.restore();
      return labels;
    }

    function syncTrialBar() {
      const bar = $('gndTrialBar');
      const canvas = $('gndFieldCanvas');
      if (canvas) canvas.classList.toggle('is-placing', Boolean(placing));
      if (!bar) return;
      const viaCnt = Array.isArray(gndState.previewVias) ? gndState.previewVias.length : 0;
      const capCnt = Object.keys(gndState.capOverridesNf || {}).length;
      const rs = gndState.returnStudyResult;
      const hasFailedPreview = Boolean(rs && (rs.ok === false || rs.rebuild_required));
      const showBar = Boolean(placing || viaCnt > 0 || hasFailedPreview);
      bar.hidden = !showBar;
      bar.classList.toggle('is-error', hasFailedPreview);
      const hint = $('gndTrialHint');
      if (hint) {
        if (hasFailedPreview && !placing) {
          hint.textContent = '试算失败：' + formatReturnPreviewError(rs);
        } else {
          hint.textContent = placing
            ? (trialGrid(getDefaultTrialViaSpec())?.allowed.size
              ? '点击绿色网格选择地回流过孔 · 已选 ' + viaCnt + ' 颗'
              : '没有可用孔位，请检查两端地铜、间距和孔径')
            : gndState.returnStudyBusy ? '正在计算补偿前后的回流场…'
            : rs?.field_snapshots ? '已试算 ' + viaCnt + ' 颗 · 可切换改前、改后或差分并播放对比'
            : '已选择 ' + viaCnt + ' 颗候选地回流过孔，请运行补偿对比';
        }
      }
      const btnRun = $('btnGndTrialRun');
      if (btnRun) {
        btnRun.disabled = Boolean(gndState.returnStudyBusy || gndState.busy || (viaCnt === 0 && capCnt === 0));
        btnRun.textContent = gndState.returnStudyBusy ? '对比计算中…' : '运行补偿对比';
      }
      const btnUndo = $('btnGndTrialUndo');
      if (btnUndo) btnUndo.disabled = Boolean(gndState.returnStudyBusy || viaCnt === 0);
      const btnClear = $('btnGndTrialClear');
      if (btnClear) btnClear.disabled = Boolean(gndState.returnStudyBusy || (viaCnt === 0 && capCnt === 0 && !gndState.returnStudyResult));
    }

    function showViaInfo() {
      syncTrialBar();
      const info = $('gndViaInfo');
      const v = flow && flow.selectedVia;
      info.hidden = !v;
      info.classList.toggle('is-trial', Boolean(v && v.candidate));
      if (v) {
        const dispAbs = v.barrelAbs != null ? v.barrelAbs : v.abs;
        const dispBase = v.barrelBase != null ? v.barrelBase : v.baseline;
        const pRe = v.abs > 1e-6 ? v.re : (v.barrelRe != null ? v.barrelRe : v.re);
        const pIm = v.abs > 1e-6 ? v.im : (v.barrelIm != null ? v.barrelIm : v.im);
        const phase = Math.atan2(pIm, pRe) * 180 / Math.PI;
        const currents = gndState.fieldView === 'before' ? [dispAbs] : [dispBase, dispAbs];
        const sharePct = v.barrelSharePct != null ? v.barrelSharePct : (dispAbs * 100);
        const tapNote = (v.barrelAbs != null && Math.abs(v.barrelAbs - v.abs) > 1e-4)
          ? (' · 本层净汇流 ' + EDS.currents([v.abs]))
          : '';
        $('gndViaDetails').textContent = (v.candidate ? '候选孔' : '地孔') + ' (' + v.x_mm.toFixed(2) + ', ' + v.y_mm.toFixed(2)
          + ') mm · ' + v.other.map(formatLayerDisplay).join(' / ') + ' · 孔筒分流 '
          + EDS.currents(currents, ' → ') + ' · 过孔分担 ' + fmtNum(sharePct, 2) + '%' + tapNote
          + (dispAbs > 1e-10 ? ' ∠' + phase.toFixed(1) + '°' : '');
      } else {
        $('gndViaDetails').textContent = $('gndViaDirection').textContent = '';
      }
    }

    function resolveFocusGndNet(res) {
      return (res && res.gnd_net)
        || ($('gndNetSelect') && $('gndNetSelect').value)
        || (gndState.ident && gndState.ident.primary_gnd_net)
        || 'GND';
    }

    function collectFocusComponentRefs(res) {
      const refs = new Set();
      const pushRef = (r) => {
        const s = String(r || '').trim();
        if (s) refs.add(s);
      };
      (gndState.aggressors || []).forEach((a) => { if (a && a.enabled) pushRef(a.refdes); });
      (gndState.victims || []).forEach((v) => { if (v && v.enabled) pushRef(v.refdes); });
      if (res) {
        (res.aggressors || []).forEach((a) => { if (a && a.enabled) pushRef(a.refdes); });
        (res.victims || []).forEach((v) => { if (v && v.enabled) pushRef(v.refdes); });
        if (res.reference_anchor) pushRef(res.reference_anchor.refdes);
      }
      if (gndState.ident && gndState.ident.reference_anchor) {
        pushRef(gndState.ident.reference_anchor.refdes);
      }
      for (const map of [gndState.capOverridesNf, gndState.capEsrOverridesMohm, gndState.capEslOverridesNh]) {
        if (map && typeof map === 'object') {
          Object.keys(map).forEach(pushRef);
        }
      }
      return Array.from(refs).sort();
    }

    // Only the workbench owns frequency, phase, annotations and trial selection.
    function renderFieldCanvas(frameDt = 0) {
      if (!isFieldActive()) { stopAnimation(); return; }
      const canvas = $('gndFieldCanvas');
      $('gndProbe').hidden = true;
      const scene = currentPcbScene();
      const dt = sweep && Number.isFinite(frameDt) ? frameDt : 0;
      // Keep the slider and physical fields at display cadence. Text, tick labels
      // and via readouts need not cause a full layout on every animation frame.
      const refreshUi = !dt || sweep.elapsed >= sweep.nextReadout;
      if (sweep && refreshUi) sweep.nextReadout = sweep.elapsed + 1 / 15;
      const plot = prepareField(scene, refreshUi);
      const activeRes = (gndState.scanResult && gndState.identifiedToken === state.boardToken)
        ? gndState.scanResult
        : null;
      const focusNet = resolveFocusGndNet(activeRes);
      const viewOptions = {
        profile: 'gnd_field',
        focusNet,
        showReferenceTraces: Boolean($('chkGndRefTraces') && $('chkGndRefTraces').checked),
        showComponentOutlines: Boolean($('chkGndCompOutlines') && $('chkGndCompOutlines').checked),
        focusComponentRefs: collectFocusComponentRefs(activeRes),
        suppressBaseVias: !$('chkGndVias').checked,
      };
      const palette = GndField.getFieldPalette();
      fieldViewport = renderPcbViewport(canvas, {
        layer: gndState.mapLayer,
        theme: palette,
        plot: plot && { ...plot, visible: true, contours: $('chkGndContours').checked },
        viewOptions,
      });
      if (fieldViewport && plot) paintField(canvas, plot, palette, dt, refreshUi);
      else stopAnimation();
    }

    function prepareField(scene, refreshUi) {
      if (refreshUi) syncMapLayerSelect();
      const res = gndState.scanResult;
      const activeRes = (res && gndState.identifiedToken === state.boardToken) ? res : null;
      const focusNet = resolveFocusGndNet(activeRes);
      const preview = gndState.returnStudyResult;
      const pair = preview && preview.ok && preview.field_snapshots;
      const fs = pair || (res && res.field_snapshots);
      const layer = gndState.mapLayer, mode = gndState.mapMode;
      const pos = position == null ? gndState.cursorIndex : position;
      const freqs = (res && res.frequencies_hz) || [];
      if (refreshUi) syncFrequencyList(freqs, pos);
      const slider = $('gndFrequency');
      slider.disabled = !freqs.length;
      slider.max = Math.max(0, freqs.length - 1);
      slider.value = pos;
      const view = gndState.fieldView = pair ? gndState.fieldView : 'before';
      $('btnGndCompareSweep').hidden = !pair;
      $('btnGndCompareSweep').disabled = $('btnGndSweep').disabled;
      updateText('btnGndCompareSweep', sweep ? '停止对比' : '播放对比');
      const delta = view === 'delta';
      const voltage = mode === 'v_mv';
      $('gndMapModeSelect').dataset.term = voltage ? 'v_bounce' : 'j_mag';
      if ($('gndMapLayerSelect').value !== layer) $('gndMapLayerSelect').value = layer || '';
      $('gndCompare').querySelectorAll('[data-field-view]').forEach(btn => {
        const key = btn.dataset.fieldView;
        btn.disabled = key !== 'before' && !pair;
        btn.classList.toggle('active', key === view);
        btn.setAttribute('aria-pressed', String(key === view));
        if (key === 'delta') {
          btn.dataset.term = voltage ? 'delta_v' : 'delta_j';
          const label = voltage ? 'Δ|V|' : 'Δ|J|';
          if (btn.textContent !== label) btn.textContent = label;
        }
      });
      const overlayMode = $('gndVectorMode').value;
      $('chkGndVias').disabled = !scene;
      $('btnGndPlaceVia').setAttribute('aria-pressed', String(placing));
      const layerReady = fs && fs.grid && fs.grid.cells[layer] && fs.grid.cells[layer].length;
      $('gndVectorMode').disabled = !layerReady;
      syncViaButton();
      const missingLazy = fs && fs.grid && layerReady ? getMissingLazyIndices(fs, pos) : [];
      if (missingLazy.length > 0) {
        ensureLazyFramesForPos(fs, pos);
        const f0 = freqs[Math.floor(pos)];
        const f1 = freqs[Math.ceil(pos)];
        const frac = pos - Math.floor(pos);
        const hz = f0 > 0 ? f0 * Math.pow((f1 || f0) / f0, frac) : (f1 || 0) * frac;
        const isStillLoading = Boolean(lazyFrameLoad.loading);
        const statusShort = isStillLoading
          ? '加载场图中…'
          : (lazyFrameLoad.errorPermanent ? '缓存已过期' : '加载失败');
        const statusLong = isStillLoading
          ? '正在按需加载该频点场图…'
          : (lazyFrameLoad.errorMessage || '该频点场图加载失败');
        if (refreshUi) {
          const readoutLabel = (freqs.length ? formatFreqFull(hz) + ' · ' : '') + statusShort;
          slider.setAttribute('aria-valuetext', readoutLabel);
          updateText('gndMapReadout', readoutLabel);
          syncLazyLoadingUi(isStillLoading, lazyFrameLoad.errorMessage);
        }
        if (cachedField && currentSource === fs && cachedField.layer === layer
            && cachedField.mode === mode && cachedField.view === view) {
          const prevRange = syncScale(cachedField, mode, false);
          return {
            hm: cachedField.hm, net: res.gnd_net, fieldArr: cachedField.values, mode, opacity: 1,
            vmin: prevRange.min, vmax: prevRange.max, colorRamp: cachedField.ramp,
            unit: voltage ? 'mV' : 'A/mm²',
            field: cachedField, hz, overlayMode,
          };
        }
        if (refreshUi) {
          updateText(
            'gndResultName',
            [focusNet, gndState.mapLayer ? formatLayerDisplay(gndState.mapLayer) : '', statusLong]
              .filter(Boolean)
              .join('  /  '),
          );
        }
        return null;
      }
      if (fs && fs.lazy_frames && fs.scan_id) {
        ensureLazyFramesForPos(fs, pos);
      }
      const key = [pos, layer, mode, view, position != null].join('|');
      if (fs !== currentSource || !cachedField || cachedField.key !== key) {
        const field = fs && fs.grid
          ? (layerReady ? GndField.read(fs, layer, pos, mode, view, sweep?.cache) : null)
          : GndField.legacy(fs, layer, pos, mode);
        if (field) {
          field.hm.scrubbing = position != null;
          field.hm.streaming = Boolean(gndState.scanRun || res?.partial);
        }
        cachedField = field && { ...field, key, layer, mode, view };
        currentSource = fs;
      }
      const field = cachedField;
      if (!res || !field || !freqs.length || gndState.identifiedToken !== state.boardToken) {
        leaveField();
        flow = null;
        $('gndPhase').textContent = '—';
        $('gndMapReadout').textContent = '—';
        if (scene && state.boardToken) {
          const previewStatus = gndState.scanRun
            ? '正在求解地回流场…'
            : gndState.busy
              ? '正在自动识别端口…'
              : (activeRes ? '本层没有回流场数据' : '地平面铜皮预览（点击「开始扫频」查看回流场）');
          updateText(
            'gndResultName',
            [focusNet, gndState.mapLayer ? formatLayerDisplay(gndState.mapLayer) : '', previewStatus]
              .filter(Boolean)
              .join('  /  '),
          );
        } else {
          updateText('gndResultName', !state.boardToken ? '请先同步 PCB' : gndState.scanRun
            ? '正在求解地回流场…' : gndState.busy ? '正在自动识别端口…' : res ? '本层没有回流场数据' : '点击右上角「开始扫频」运行扫描');
        }
        $('gndColorKey').hidden = true;
        $('gndMapLegend').textContent = $('gndPlotPeak').textContent = '';
        $('btnGndSweep').disabled = $('gndPhaseAngle').disabled = $('btnGndMotion').disabled = true;
        $('gndViaInfo').hidden = true;
        return null;
      }
      const { hm } = field;
      const range = syncScale(field, mode, refreshUi);
      if (refreshUi) drawLegend(field, range, voltage);
      const f0 = freqs[Math.floor(pos)], f1 = freqs[Math.ceil(pos)];
      const frac = pos - Math.floor(pos);
      const hz = f0 > 0 ? f0 * Math.pow(f1 / f0, frac) : f1 * frac;
      if (refreshUi) {
        const label = field.legacy ? '旧快照 ' + field.legacy : (frac ? '插值 ' : '') + formatFreqFull(hz);
        slider.setAttribute('aria-valuetext', label);
        updateText('gndMapReadout', label);
        const warning = fs.diagnostic_only ? '仅诊断 · ' : !scene ? '网格预览 · ' : '';
        const source = (res.aggressors || []).find(a => a.enabled);
        // Both field frames and profiles are solved with unit current, independent of I_pk.
        const name = (source ? (source.label || source.id) + ' · ' : '') + '1 A 注入';
        const resultName = [res.gnd_net, formatLayerDisplay(layer), voltage ? '地电位幅值' : '电流密度', name];
        updateText('gndResultName', resultName.filter(Boolean).join('  /  '));
        const legend = [];
        if (delta) legend.push('青色下降，橙色上升');
        if (field.legacy) legend.push('旧快照无相位');
        else {
          if (overlayMode !== 'none') legend.push((delta ? '改后' : '') + (hz ? '瞬时电流 Re[J exp(jφ)]' : '直流电流'));
          if (field.vias.length) legend.push('单击地孔查看分流和方向');
          if (hm.dx_mm) legend.push('网格 ' + Number(hm.dx_mm.toPrecision(4)) + ' mm');
        }
        updateText('gndMapLegend', warning + legend.join('　│　'));
      }
      return {
        hm, net: res.gnd_net, fieldArr: field.values, mode, opacity: 1,
        vmin: range.min, vmax: range.max, colorRamp: field.ramp,
        unit: voltage ? 'mV' : 'A/mm²',
        field, hz, overlayMode,
      };
    }

    function paintField(canvas, plot, palette, dt, refreshUi) {
      if (!plot || document.hidden || !isFieldActive()) {
        stopAnimation();
        $('gndViaInfo').hidden = true;
        return;
      }
      const { field, hz, overlayMode } = plot;
      if (!flow) flow = new GndField.Flow();
      flow.setField(engine, field, hz > 0, overlayMode, selectedVia, palette);
      const ctx = canvas.getContext('2d');
      const probe = flow.selectedVia;
      flow.labels = drawAnnotations(ctx, gndState.scanResult, palette, probe ? [probe] : []);
      if (probe) {
        flow.drawViaSelection(ctx);
        flow.labels.push([probe.x - 10, probe.y - 10, 20, 20]);
      }
      const dynamic = !field.legacy && (overlayMode !== 'none' || probe?.abs > 1e-10);
      const phaseEnabled = dynamic && hz > 0;
      const canPlay = phaseEnabled || (dynamic && overlayMode === 'stream');
      if (refreshUi) {
        $('gndPhaseAngle').disabled = !phaseEnabled || Boolean(sweep);
        $('btnGndMotion').disabled = !canPlay || Boolean(sweep);
        updateText('btnGndMotion', (canPlay && playing && !sweep ? '暂停' : '播放')
          + (hz || overlayMode !== 'stream' ? '相位' : '流线'));
        showPhase();
        showViaInfo();
      }
      const solverBusy = isSolverJobRunning();
      const run = !sweep && playing && canPlay && !solverBusy;
      // Keep the reference phase fixed during frequency playback, but advect
      // existing arrows through the interpolated current instead of reseeding.
      engine.paintMotion(overlayMode === 'none' ? null : ctx => flow.draw(ctx, dt), canvas);
      if ((sweep || run) && !solverBusy) {
        if (!animationId) animationId = requestAnimationFrame(animate);
      } else stopAnimation();
    }

    function pickVia(x, y) {
      if (!flow || !isFieldActive()) return false;
      if (engine.wasRecentDrag()) return true;
      if (placing) {
        const via = trialGrid(getDefaultTrialViaSpec())?.at(...engine.screenToWorld(x, y));
        if (!via || gndState.returnStudyBusy) {
          showBanner('请选择绿色高亮区域，孔位将吸附到网格中心。', 'warn');
          return true;
        }
        selectedVia = null;
        gndState.returnStudyResult = null;
        renderReturnPreviewStrip();
        gndState.previewVias.push(via);
        renderPortList();
        syncTrialBar();
      } else {
        const old = selectedVia;
        selectedVia = flow.nearestVia(x, y)?.id ?? null;
        if (old === null && selectedVia === null) return false;
      }
      scheduleField();
      return true;
    }

    function bindField() {
      engine = getPcbCanvasEngine();
      const canvas = $('gndFieldCanvas');
      const fit = () => { engine.resetView(); scheduleField(); };
      bindPcbViewport(canvas, scheduleField, fit);
      $('btnGndFit').addEventListener('click', fit);
      $('btnGndCompareSweep').addEventListener('click', () => $('btnGndSweep').click());
      $('btnGndNoise').addEventListener('click', () => {
        gndState.group3Sub = 'spectrum';
        expandField(false);
        setViewMode('group3');
      });
      $('btnGndExpand').addEventListener('click', () => expandField(!expanded));
      const findHoveredVia = (px, py) => {
        const res = gndState.scanResult;
        const gndNet = (res && res.gnd_net) || 'GND';
        const via = flow?.nearestVia(px, py);
        if (via) {
          const kindLabel = via.candidate ? '候选地回流过孔' : 'GND 回流过孔';
          const dispI = via.barrelAbs != null ? via.barrelAbs : via.abs;
          const shareTxt = via.barrelSharePct != null ? (' (' + fmtNum(via.barrelSharePct, 1) + '%)') : '';
          return kindLabel + ' (' + gndNet + ') · ' + EDS.currents([dispI]) + shareTxt + ' · ('
            + Number(via.x_mm).toFixed(2) + ', ' + Number(via.y_mm).toFixed(2) + ') mm'
            + (via.id === selectedVia ? '' : ' · 单击查看方向');
        }
        const scene = typeof currentPcbScene === 'function' ? currentPcbScene() : null;
        if (scene && Array.isArray(scene.vias) && engine && typeof engine.worldToScreen === 'function' && typeof engine.screenToWorld === 'function') {
          const [wx, wy] = engine.screenToWorld(px, py);
          const scale = Math.max(1e-6, (engine.cam && engine.cam.scale) || 1);
          const tolMm = 6 / scale;
          const activeVias = typeof engine.getActiveLayerVias === 'function'
            ? engine.getActiveLayerVias()
            : scene.vias;
          let best = null;
          let bestDist = 6;
          for (let i = 0; i < activeVias.length; i += 1) {
            const sv = activeVias[i];
            if (sv == null || sv.x == null || sv.y == null) continue;
            const vx = Number(sv.x);
            const vy = Number(sv.y);
            if (Math.abs(vx - wx) > tolMm || Math.abs(vy - wy) > tolMm) continue;
            if (typeof engine._viaOnActiveLayer === 'function' && !engine._viaOnActiveLayer(sv)) continue;
            const [sx, sy] = engine.worldToScreen(vx, vy);
            const d = Math.hypot(sx - px, sy - py);
            if (d < bestDist) { bestDist = d; best = sv; }
          }
          if (best) {
            const netName = String(best.net || '').trim();
            const isGnd = netName && gndNet && netName.toUpperCase() === String(gndNet).toUpperCase();
            const kindLabel = isGnd ? 'GND 回流过孔' : '异网/信号过孔';
            return kindLabel + (netName ? ' (' + netName + ')' : '') + ' · ('
              + Number(best.x).toFixed(2) + ', ' + Number(best.y).toFixed(2) + ') mm';
          }
        }
        return '';
      };

      const probe = $('gndProbe');
      canvas.addEventListener('mouseleave', () => { probe.hidden = true; });
      canvas.addEventListener('mousemove', ev => {
        const pt = !ev.buttons && samplePcbViewport(fieldViewport, ev, { hitTest: false });
        if (!pt) { probe.hidden = true; return; }
        const viaTip = findHoveredVia(pt.px, pt.py);
        if (viaTip) {
          probe.hidden = false;
          probe.textContent = viaTip;
          return;
        }
        if (!Number.isFinite(pt.val)) {
          probe.hidden = true;
          return;
        }
        probe.hidden = false;
        const coords = expanded ? '(' + pt.xMm.toFixed(2) + ', ' + pt.yMm.toFixed(2) + ') mm    ' : '';
        const delta = gndState.fieldView === 'delta';
        const voltage = gndState.mapMode === 'v_mv';
        const refMax = shownRange ? Math.max(Math.abs(shownRange.min), Math.abs(shownRange.max)) : Math.abs(pt.val);
        const { scale, unit } = resolveFieldDisplayUnit(refMax, voltage);
        const isHot = !placing && !delta && shownRange && Math.abs(shownRange.max) > 0
          && Math.abs(pt.val) >= Math.abs(shownRange.max) * 0.65;
        const hotTip = isHot ? ' · 点击「尝试补偿地回流过孔」评估此处的分流效果' : '';
        probe.textContent = coords + (delta ? 'Δ ' : '') + (delta && pt.val > 0 ? '+' : '')
          + formatColorbarTick(pt.val * scale) + ' ' + unit + hotTip;
      });
      canvas.addEventListener('click', ev => {
        const pt = samplePcbViewport(fieldViewport, ev, { hitTest: false });
        if (pt) pickVia(pt.px, pt.py);
      });
      for (const id of [
        'chkGndContours', 'chkGndVias', 'chkGndPins',
        'chkGndRefTraces', 'chkGndCompOutlines',
        'gndVectorMode', 'gndSweepStart', 'gndSweepEnd',
      ]) {
        if ($(id)) $(id).addEventListener('change', scheduleField);
      }
      $('gndFrequencyList').addEventListener('change', ev => setCursorIndex(ev.target.selectedIndex));
      $('btnGndSweep').addEventListener('click', () => {
        if (sweep) {
          setCursorIndex(Math.round(position));
          return;
        }
        const start = $('gndSweepStart').selectedIndex, end = $('gndSweepEnd').selectedIndex;
        if (!flow || start === end) return;
        if (!lazyFrameLoad.errorPermanent) {
          lazyFrameLoad.errorKey = '';
          lazyFrameLoad.errorMessage = '';
        }
        sweep = { start, end, cache: {}, elapsed: 0, nextReadout: 0, duration: Math.max(2, Math.abs(end - start) * 0.3) };
        if (!flow.ac) flow.phase = 0;
        position = start;
        scheduleField();
      });
      $('gndPhaseAngle').addEventListener('input', ev => {
        if (!flow || sweep) return;
        playing = false;
        stopAnimation();
        flow.phase = Number(ev.target.value) * Math.PI / 180;
        flow.fresh = true;
        if (flow.mode !== 'none') engine.paintMotion(ctx => flow.draw(ctx, 0));
        showPhase();
        updateText('btnGndMotion', '播放相位');
      });
      for (const id of ['gndLog', 'gndLinear']) {
        $(id).addEventListener('change', () => {
          logScale = $('gndLog').checked;
          if (lockedRange && logScale && lockedRange.min <= 0) {
            lockedRange.min = lockedRange.max / 1000;
          }
          $('gndScaleError').hidden = true;
          scheduleField();
        });
      }
      $('gndAuto').addEventListener('change', ev => {
        lockedRange = ev.target.checked || !shownRange ? null : { min: shownRange.min, max: shownRange.max };
        $('gndScaleError').hidden = true;
        scheduleField();
      });
      $('btnGndScaleApply').addEventListener('click', applyScale);
      for (const id of ['gndMax', 'gndMin']) {
        $(id).addEventListener('keydown', ev => { if (ev.key === 'Enter') applyScale(); });
      }
      $('btnGndScaleReset').addEventListener('click', () => {
        resetScale(scaleMode);
        scheduleField();
      });
      $('btnGndMotion').addEventListener('click', () => {
        playing = !playing;
        if (!playing) stopAnimation();
        scheduleField();
      });
      $('btnGndPlaceVia').addEventListener('click', () => toggleViaPlacement());
      if ($('btnGndTrialRun')) {
        $('btnGndTrialRun').addEventListener('click', () => {
          placing = false;
          syncTrialBar();
          runReturnStudyPreview();
        });
      }
      if ($('btnGndTrialUndo')) {
        $('btnGndTrialUndo').addEventListener('click', () => {
          if (gndState.previewVias.length > 0) {
            gndState.previewVias.pop();
            gndState.returnStudyResult = null;
            selectedVia = null;
            renderReturnPreviewStrip();
            renderPortList();
            syncTrialBar();
            scheduleField();
          }
        });
      }
      if ($('btnGndTrialClear')) {
        $('btnGndTrialClear').addEventListener('click', () => {
          const keepPlacing = placing;
          resetReturnStudyPreview();
          placing = keepPlacing;
          syncTrialBar();
          scheduleField();
        });
      }
      if ($('btnGndTrialExit')) {
        $('btnGndTrialExit').addEventListener('click', () => {
          placing = false;
          syncTrialBar();
          scheduleField();
        });
      }
      $('gndCompare').addEventListener('click', ev => {
        if (!ev.target.dataset.fieldView || ev.target.disabled) return;
        gndState.fieldView = ev.target.dataset.fieldView;
        scheduleField();
      });
      $('gndFrequency').addEventListener('keydown', ev => {
        const steps = { ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1 };
        if (!steps[ev.key]) return;
        ev.preventDefault();
        setCursorIndex(gndState.cursorIndex + steps[ev.key]);
      });
      $('gndFrequency').addEventListener('input', ev => {
        sweep = null;
        position = Number(ev.target.value);
        if (isFieldActive()) {
          ensureLazyFramesForPos(activeFieldSnapshots(), position, { forceRetry: true });
        }
        scheduleField();
      });
      $('gndFrequency').addEventListener('change', ev => setCursorIndex(Math.round(Number(ev.target.value))));
      document.addEventListener('visibilitychange', () => document.hidden ? stopAnimation() : scheduleField());
      if (typeof ResizeObserver !== 'undefined') {
        const list = $('gndFrequencyList');
        new ResizeObserver(() => {
          const row = list.options[list.selectedIndex];
          if (!row || !list.clientHeight) return;
          // Do not scroll the outer dock when revealing the current solve point.
          const offset = row.getBoundingClientRect().top - list.getBoundingClientRect().top;
          if (offset < 0 || offset + row.offsetHeight > list.clientHeight) {
            list.scrollTop += offset - (list.clientHeight - row.offsetHeight) / 2;
          }
        }).observe(list);
        const canvasInner = $('gndFieldCanvas')?.parentElement;
        if (canvasInner) {
          new ResizeObserver(() => {
            if (isFieldActive()) scheduleField();
          }).observe(canvasInner);
        }
      }
    }

    function updateCursorBadge() {
      const badge = $('gndCursorBadge');
      const res = gndState.scanResult;
      if (!badge) return;
      if (!res || !Array.isArray(res.frequencies_hz) || res.frequencies_hz.length === 0) {
        badge.textContent = '游标: --';
        badge.title = '当前同步游标频率';
        return;
      }
      const f = res.frequencies_hz[Math.max(0, Math.min(res.frequencies_hz.length - 1, gndState.cursorIndex))];
      badge.textContent = '游标 f0 = ' + formatFreqFull(f);
      badge.title = badge.textContent;
    }

    function renderCurveCards() {
      const host = $('gndChartsHost');
      if (!host) return;
      const res = gndState.scanResult;
      const fmaxMhz = scanFrequencyRange().fmaxMhz;
      if ($('gndModelTag')) {
        $('gndModelTag').textContent = '2.5D R(f)+jωL+jωC · DC~' + EDS.frequency(fmaxMhz * 1e6);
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
          title: !state.boardToken ? '尚未加载 PCB' : gndState.busy ? '正在分析地回流…' : '待扫描',
        });
        return;
      }

      updateCursorBadge();
      const freqs = res.frequencies_hz || [];
      const mk = res.markers || {};
      const freqMarkers = [];
      if (mk.rl_crossover_index != null) freqMarkers.push({ xIndex: mk.rl_crossover_index, label: 'f_RL 交越' });
      if (mk.srf_index != null) freqMarkers.push({ xIndex: mk.srf_index, label: '去耦 SRF' });
      if (mk.shunt_crossover_index != null) freqMarkers.push({ xIndex: mk.shunt_crossover_index, label: '分流交越' });
      if (mk.antiresonance_index != null) freqMarkers.push({ xIndex: mk.antiresonance_index, label: '谐振峰' });

      const isSingle = gndState.viewMode !== 'grid' && gndState.viewMode !== 'matrix';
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
          : '<table class="gnd-table"><thead><tr><th>严重度</th><th>攻击源</th><th>敏感观测端</th><th class="num">' + EDS.TermText('z_dc', '直流 Z_DC') + '</th><th class="num">' + EDS.TermText('z21', '峰值 |Z21|') + '</th><th class="num">峰值频点</th><th class="num">感应地弹</th><th class="num">预算</th></tr></thead><tbody>' +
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
                  '<span class="mono">' + escapeHtml('实测 ' + f.measured + ' · 限值 ' + f.limit) + '</span>' +
                '</div>' +
                '<div class="gnd-port-meta">' + escapeHtml(typeof stripStandardCitations === 'function' ? stripStandardCitations(f.explanation || '') : (f.explanation || '')) + '</div>' +
                '<div class="cell-fix">建议：' + escapeHtml(f.fix_suggestion || '') + '</div>' +
              '</div>'
            ).join('');

        const local = res.local_returns || [];
        const localHtml = !local.length ? '' : '<section><h3 class="gnd-pane-title">局部回流 · 单颗缝合孔试算（正值表示下降）</h3>' +
          '<table class="gnd-table"><thead><tr><th>信号与候选孔 (mm)</th><th>频率</th><th>等效 L (nH)</th><th>' + EDS.TermText('z21', '局部 |Z21| (mΩ)') + '</th><th>位移电流 (mA，注入 1 A)</th></tr></thead><tbody>' +
          local.map((r) => {
            const change = (key, delta) => !r.before ? '—' : fmtNum(r.before[key], 3) +
              (r.after ? ' → ' + fmtNum(r.after[key], 3) + (delta == null ? '' : ' (Δ ' + fmtNum(delta, 3) + ')') : '');
            return '<tr><td>' + escapeHtml(r.net + ' · ' + r.layer) + '<br>' +
              (r.suggested_stitching_via_mm || []).map((x) => fmtNum(x, 2)).join(', ') +
              (r.reason ? '<br><span class="gnd-reason-note">无法比较 · ' + escapeHtml(localizeLocalReturnReason(r.reason)) + '</span>' : '') + '</td><td>' +
              EDS.frequency(r.frequency_hz) + '</td><td>' + change('loop_nh', r.saved_loop_nh) +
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
      const shareChartHtml = waiting || GndCharts.render({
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
        height: gndState.group1Sub === 'dual' ? dualH : chartH,
        interactiveFreq: true,
      });

      const g1Body = gndState.group1Sub === 'layers'
        ? shareChartHtml
        : (gndState.group1Sub === 'components'
            ? compChartHtml
            : '<div class="gnd-dual-stack">' + shareChartHtml + compChartHtml + '</div>');

      const g1Title = '组1 · 各铜层/过孔回流分流占比 (%) & R/ωL/(ωC)⁻¹ 交越';
      const card1 =
        '<article class="gnd-curve-card is-core">' +
          '<div class="gnd-curve-head">' +
            '<span class="gnd-curve-title" title="' + escapeHtml(g1Title) + '">' + escapeHtml(g1Title) + '</span>' +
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
      const card2 =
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
        const budgets = series.map(s => Number(s.budget_mv));
        if (budgets.length && budgets[0] > 0 && Number.isFinite(budgets[0]) && budgets.every(b => b === budgets[0])) {
          return { series, threshold: { value: budgets[0], label: '敏感端预算 ' + budgets[0] + ' mV' } };
        }
        return { series: series.map((s, i) => Number.isFinite(budgets[i]) && budgets[i] > 0
          ? { ...s, label: (s.label || s.id) + '（预算 ' + budgets[i] + ' mV）' } : s) };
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
      const fdrNominalHz = fdr && Number.isFinite(Number(fdr.nominal_fsw_mhz)) ? Number(fdr.nominal_fsw_mhz) * 1e6 : null;
      const fdrNominalIdx = (fdr && fdrNominalHz && Array.isArray(fdr.fsw_hz) && fdr.fsw_hz.length)
        ? fdr.fsw_hz.reduce((best, f, i) => (Math.abs(Math.log(f / fdrNominalHz)) < Math.abs(Math.log(fdr.fsw_hz[best] / fdrNominalHz)) ? i : best), 0)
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
      const g3Html = waiting ? waiting : sub3 === 'time'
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
      const card4 =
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
        b.addEventListener('click', () => {
          const nextSub = b.getAttribute('data-g4sub');
          if (nextSub && nextSub !== gndState.group4Sub) {
            if (typeof GndCharts.setHiddenSeries === 'function') GndCharts.setHiddenSeries('gnd_spatial_prof', []);
            gndState.group4Sub = nextSub;
            renderCurveCards();
          }
        });
      });
      host.querySelectorAll('[data-g4scale]').forEach((b) => {
        b.addEventListener('click', () => {
          gndState.group4Scale = b.getAttribute('data-g4scale') || 'log';
          renderCurveCards();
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
          renderCurveCards();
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
        onRerender: () => renderCurveCards(),
      });
    }

    function setCursorIndex(idx) {
      const res = gndState.scanResult;
      if (!res || !Array.isArray(res.frequencies_hz) || res.frequencies_hz.length === 0) return;
      sweep = null;
      position = null;
      gndState.cursorIndex = Math.max(0, Math.min(res.frequencies_hz.length - 1, Number(idx) || 0));
      if (gndState.scanRun) gndState.scanRun.pinnedHz = res.frequencies_hz[gndState.cursorIndex];
      if (isFieldActive()) {
        ensureLazyFramesForPos(activeFieldSnapshots(), gndState.cursorIndex, { forceRetry: true });
      }
      renderReturnPreviewStrip();
      renderCurveCards();
      scheduleField();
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
      scheduleField();
      updateRailState();
      setBusy(gndState.busy);
    }

    function runAutoIdentify(opts) {
      if (!state.boardToken) { renderAll(); return Promise.resolve(null); }
      const net = opts?.resetNet ? '' : $('gndNetSelect')?.value || '';
      const pending = gndState.identifyRun;
      if (pending?.board === state.boardToken && pending.net === net) return pending.promise;
      pending?.controller.abort();
      const run = { board: state.boardToken, net, controller: new AbortController() };
      gndState.identifyRun = run;
      run.promise = identifyPorts(run, opts);
      return run.promise;
    }

    async function identifyPorts(run, opts) {
      const o = opts || {};
      const current = () => gndState.identifyRun === run && run.board === state.boardToken;
      const start = Date.now();
      const paint = () => ProgressiveRunner.paint($('gndProgressiveBar'), { elapsed_ms: Date.now() - start }, {
        label: '识别地网络、噪声源、敏感端和去耦电容', indeterminate: true,
        onCancel: () => run.controller.abort(),
      });
      setBusy(true, '正在自动识别端口…');
      if ($('gndMeshInfo')) $('gndMeshInfo').textContent = '正在读取端口…';
      if (!gndState.ident) populateGndNetAndCatalog();
      paint();
      const timer = setInterval(paint, 1000);
      let identifiedData = null;
      try {
        const payload = { board_token: run.board, preview: true };
        if (run.net) payload.gnd_net = run.net;
        const data = await bridgeRequest('/api/v1/gnd-return/identify', 'POST', payload,
          { signal: run.controller.signal, timeoutMs: 120000 });
        if (!current() || run.controller.signal.aborted) return null;
        gndState.scanResult = null;
        if (typeof GndCharts !== 'undefined' && GndCharts && typeof GndCharts.resetAll === 'function') {
          GndCharts.resetAll();
        }
        resetScale('');
        resetReturnStudyPreview();
        gndState.identifiedToken = state.boardToken;
        gndState.ident = data;
        const preserveManual = Boolean(o.preserveManual) && gndState.identifiedToken === run.board;
        const prevUserAggs = preserveManual ? new Map(gndState.aggressors.filter(a => a && a.waveform_source === 'user').map(a => [a.port_id, a])) : new Map();
        const prevManualAggs = preserveManual ? gndState.aggressors.filter(a => a && String(a.port_id || '').startsWith('agg_manual_')) : [];
        const prevUserVics = preserveManual ? new Map(gndState.victims.filter(v => v && v.victim_source === 'user').map(v => [v.port_id, v])) : new Map();
        const prevManualVics = preserveManual ? gndState.victims.filter(v => v && String(v.port_id || '').startsWith('vic_manual_')) : [];
        const aggMeta = (data && typeof data.aggressor_meta === 'object' && data.aggressor_meta) || {};
        const vicMeta = (data && typeof data.victim_meta === 'object' && data.victim_meta) || {};
        gndState.aggressors = Array.isArray(data.aggressors)
          ? data.aggressors.map((a) => {
              const merged = Object.assign({}, (a && a.port_id && aggMeta[a.port_id]) || {}, a);
              const prev = a && a.port_id ? prevUserAggs.get(a.port_id) : null;
              if (prev) {
                merged.waveform = prev.waveform;
                merged.current_peak_a = prev.current_peak_a;
                merged.fundamental_mhz = prev.fundamental_mhz;
                merged.rise_time_ns = prev.rise_time_ns;
                merged.enabled = prev.enabled;
                merged.waveform_assumed = false;
                merged.waveform_source = 'user';
                merged.waveform_basis = prev.waveform_basis || '用户手动编辑波形参数';
              }
              return merged;
            })
          : [];
        for (const ma of prevManualAggs) {
          if (!gndState.aggressors.some(x => x.port_id === ma.port_id)) gndState.aggressors.push(ma);
        }
        gndState.victims = Array.isArray(data.victims)
          ? data.victims.map((v) => {
              const merged = Object.assign({}, (v && v.port_id && vicMeta[v.port_id]) || {}, v);
              const prev = v && v.port_id ? prevUserVics.get(v.port_id) : null;
              if (prev) {
                merged.noise_budget_mv = prev.noise_budget_mv;
                merged.enabled = prev.enabled;
                merged.victim_source = 'user';
                merged.victim_basis = prev.victim_basis || '用户手动设定噪声预算';
              }
              return merged;
            })
          : [];
        for (const mv of prevManualVics) {
          if (!gndState.victims.some(x => x.port_id === mv.port_id)) gndState.victims.push(mv);
        }
        gndState.decaps = Array.isArray(data.decaps) ? data.decaps.map((d) => Object.assign({}, d)) : [];
        // Older bridges can return only disabled candidates. Apply defaults
        // once on identification, preserving subsequent manual edits.
        for (const ports of [gndState.aggressors, gndState.victims]) {
          if (ports.length && !ports.some(p => p.enabled)) {
            const best = ports.reduce((a, b) => Number(b.confidence || 0) > Number(a.confidence || 0) ? b : a);
            best.enabled = true;
          }
        }
        gndState.portsDirty = false;
        if ($('gndMeshInfo')) {
          $('gndMeshInfo').textContent =
            '主地 ' + data.primary_gnd_net + ' · 攻击源 ' + gndState.aggressors.length +
            ' · 敏感端 ' + gndState.victims.length + ' · 去耦 ' + gndState.decaps.length;
        }
        identifiedData = data;
      } catch (err) {
        if (!current()) return null;
        if ($('gndMeshInfo')) $('gndMeshInfo').textContent = run.controller.signal.aborted ? '已取消端口识别' : '端口识别失败，请重试';
        if (run.controller.signal.aborted) return null;
        showErrorBanner(err, '自动识别地回流噪声端口失败');
        return null;
      } finally {
        clearInterval(timer);
        if (gndState.identifyRun === run) {
          gndState.identifyRun = null;
          ProgressiveRunner.paint($('gndProgressiveBar'), null);
          setBusy(false);
          renderAll();
        }
      }
      if (identifiedData && o.autoScan) {
        await runScan({ forceRefresh: false, triggerSource: 'auto' });
      }
      return identifiedData;
    }

    function renderMeshInfo(grid, cacheHit) {
      if (!$('gndMeshInfo') || !grid) return;
      $('gndMeshInfo').textContent =
        '网格 dx=' + fmtNum(grid.dx_mm, 2) + ' mm · GND ' + grid.active_gnd_cells +
        ' 格 · 腔体 ' + grid.active_cavity_cells + ' 格' + (cacheHit ? ' (缓存)' : '');
    }

    // Adaptive anchors and parallel bands may arrive in any order. Accumulate
    // numeric frequency rows cheaply during burst deltas, and build sorted
    // columns once per batch before coalescing DOM/SVG rebuilds into a single rAF.
    const FREQ_BATCH_FIELDS = ['z_self_loop_mohm', 'r_eff_mohm', 'xl_mohm', 'xc_mohm', 'peak_transfer_mohm'];

    function accumulateFrequencyBatch(run, batch) {
      (batch.frequencies_hz || []).forEach((hz, i) => {
        if (!Number.isFinite(hz) || hz < 0) return;
        const row = run.points.get(hz) || {};
        for (const key of FREQ_BATCH_FIELDS) {
          if (Array.isArray(batch[key])) row[key] = batch[key][i];
        }
        run.points.set(hz, row);
      });
      run.done = Math.max(run.done, batch.completed_freqs || run.points.size);
      run.total = Math.max(run.done, batch.total_freqs || run.total);
    }

    function buildPartialScanResult(run) {
      const hz = Array.from(run.points.keys()).sort((a, b) => a - b);
      const column = (key) => hz.map((f) => run.points.get(f)[key]);
      const zSelf = column('z_self_loop_mohm');
      const transfer = column('peak_transfer_mohm');
      const peak = (values) => values.reduce((best, n) =>
        Number.isFinite(n) && (best == null || n > best) ? n : best, null);
      return {
        partial: true, grid: run.grid, gnd_net: run.net, frequencies_hz: hz,
        summary: {
          z_dc_self_mohm: run.points.get(0)?.z_self_loop_mohm,
          z_peak_self_mohm: peak(zSelf), peak_gnd_transfer_z_mohm: peak(transfer),
        },
        curves: {
          impedance_components: { series: [
            { id: 'r_eff', label: 'R(f)', values: column('r_eff_mohm') },
            { id: 'xl', label: 'ωL', values: column('xl_mohm') },
            { id: 'xc', label: '1/(ωC)', values: column('xc_mohm') },
          ] },
          transfer_z: { series: [
            { id: 'self_loop', label: '|Z_loop|', values_mohm: zSelf },
            { id: 'peak_transfer', label: '最大 |Z21|', values_mohm: transfer },
          ] },
        },
      };
    }

    function cancelPendingDeltaRender(run) {
      if (run && run.deltaRafId) {
        if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(run.deltaRafId);
        run.deltaRafId = 0;
      }
    }

    function flushScanDeltaUi(run) {
      if (!run || gndState.scanRun !== run || state.boardToken !== run.boardToken) return;
      run.deltaRafId = 0;
      if (run.meshInfoDirty) {
        run.meshInfoDirty = false;
        renderMeshInfo(run.grid, false);
      }
      if (run.previewStripDirty) {
        run.previewStripDirty = false;
        renderReturnPreviewStrip();
      }
      if (run.latestProgress) showScanProgress(run, run.latestProgress);
      renderKpis();
      renderCurveCards();
      updateRailState();
      scheduleField();
    }

    function scheduleScanDeltaUi(run) {
      if (typeof requestAnimationFrame !== 'function') {
        flushScanDeltaUi(run);
        return;
      }
      if (run.deltaRafId) return;
      run.deltaRafId = requestAnimationFrame(() => {
        flushScanDeltaUi(run);
      });
    }

    function showScanProgress(run, progress) {
      if (!run.grid && $('gndMeshInfo')) {
        $('gndMeshInfo').textContent = progress.current_detail_zh || progress.current_label_zh || '正在准备网格…';
      }
      ProgressiveRunner.paint($('gndProgressiveBar'), progress, {
        label: run.done ? '频点扫描 ' + run.done + ' / ' + run.total :
          (progress.current_label_zh || '准备地回流网格与端口'), count: '',
        onCancel: () => run.controller.abort(),
      });
    }

    function applyScanDelta(run, delta, progress, batchMeta) {
      const patch = delta.patch || {};
      const meta = batchMeta || progress || {};
      const isLastInBatch = meta.isLastInBatch !== false;
      if (delta.item_key === 'gnd_scan_full') {
        cancelPendingDeltaRender(run);
        run.result = patch;
        return;
      }
      if (delta.item_key === 'mesh_ports') {
        run.grid = patch.grid || patch;
        run.net = patch.gnd_net || run.net;
        run.total = patch.frequencies_hz?.length || run.total;
        run.meshInfoDirty = true;
      } else if (delta.item_key !== 'freq_batch') return;
      if (!run.previewStarted) {
        run.previewStarted = true;
        sweep = position = null;
        gndState.returnStudyResult = null;
        run.previewStripDirty = true;
      }
      if (delta.item_key === 'freq_batch') {
        accumulateFrequencyBatch(run, patch);
      }
      run.latestProgress = progress;
      // Coalesce burst freq_batch deltas: skip DOM/SVG rebuilds until the last delta in the batch.
      if (!isLastInBatch) return;
      const partial = buildPartialScanResult(run);
      gndState.scanResult = partial;
      gndState.cursorIndex = Math.max(0, partial.frequencies_hz.indexOf(run.pinnedHz));
      scheduleScanDeltaUi(run);
    }

    async function runScan(opts) {
      if (gndState.scanRun) return null;
      const o = opts || {};
      if (!state.boardToken) {
        showBanner('请先在「物理」工作空间读取当前 PCB。', 'warn');
        return null;
      }
      const board = state.boardToken;
      const needIdentify = Boolean(o.reidentify) || !gndState.ident || gndState.identifiedToken !== board;
      if (needIdentify) {
        const identified = await runAutoIdentify({
          resetNet: !gndState.ident || gndState.identifiedToken !== board,
          autoScan: false,
          preserveManual: o.reidentify ? Boolean(o.preserveManual) : false,
        });
        if (!identified || board !== state.boardToken) return null;
      }
      const hasIdentifiedAggs = Array.isArray(gndState.aggressors) && gndState.aggressors.length > 0;
      const hasEnabledAgg = !hasIdentifiedAggs || gndState.aggressors.some((a) => a && a.enabled);
      if (!hasEnabledAgg) {
        expandField(false);
        setConsoleCollapsed(false);
        gndState.consoleTab = 'aggressors';
        const cTabs = $('gndConsoleTabs');
        if (cTabs) {
          cTabs.querySelectorAll('[data-gtab]').forEach((x) => {
            const act = x.getAttribute('data-gtab') === 'aggressors';
            x.classList.toggle('active', act);
            x.setAttribute('aria-selected', act ? 'true' : 'false');
          });
        }
        renderPortList();
        if (o.triggerSource !== 'auto') {
          showBanner('请选择干扰源（至少启用一个），或重置识别后再扫描。', 'warn', {
            actionLabel: '重置识别并扫描',
            onAction: () => {
              hideBanner();
              runScan({ reidentify: true, preserveManual: false, forceRefresh: true });
            },
          });
        }
        return null;
      }
      const guard = o.perfGuard || await PerformanceGuard.confirmBeforeSolve({
        taskLabel: '铜层 GND 频域与噪声扫描',
        dxMm: scanParams().dx_mm,
        triggerSource: o.triggerSource || 'manual',
        onResume: () => runScan(Object.assign({}, o, { triggerSource: 'manual', perfGuard: undefined })),
      });
      if (!guard.allowed || gndState.scanRun || board !== state.boardToken) return null;
      const endPerfTask = o.perfGuard ? () => {} : PerformanceGuard.beginPerfTask(guard);
      abortLazyFrameLoad();
      const body = { ...scanParams(), force_refresh: Boolean(o.forceRefresh) };
      const run = {
        controller: new AbortController(), boardToken: body.board_token, net: body.gnd_net,
        points: new Map(), total: body.n_points, done: 0, result: null,
        deltaRafId: 0, meshInfoDirty: false, previewStripDirty: false, latestProgress: null,
      };
      gndState.scanRun = run;
      const current = () => gndState.scanRun === run && state.boardToken === run.boardToken;
      setBusy(true, guard.performanceMode ? '性能模式 · 2.5D 频域扫描中…' : '2.5D 频域扫描中…');
      try {
        showScanProgress(run, { percent: 0 });
        await ProgressiveRunner.run({
          endpoint: '/api/v1/gnd-return/scan', payload: body, guard, timeoutMs: 60000,
          signal: run.controller.signal,
          onProgress(progress) {
            if (current()) showScanProgress(run, progress);
          },
          onDelta(delta, progress, meta) {
            if (current()) applyScanDelta(run, delta, progress, meta);
          },
          onDone(result, { fromDirect }) {
            if (current()) {
              cancelPendingDeltaRender(run);
              run.result = fromDirect ? result : { ...run.result, ...result };
            }
          },
        });
        if (!current()) return null;
        const data = run.result;
        if (!data?.curves || !Array.isArray(data.frequencies_hz)) throw new Error('未收到完整的频率响应');
        if (!o.keepTrial) resetReturnStudyPreview();
        sweep = null;
        position = null;
        gndState.scanResult = data;
        if (Array.isArray(data.decaps) && body.include_decaps) {
          // The sweep returns only contacts that landed on its grid. Keep
          // unbound parts in the identified inventory when changing pitch.
          const bound = new Map(data.decaps.map(c => [c.refdes, c]));
          const inventory = gndState.ident?.decaps || data.decaps;
          gndState.decaps = inventory.map(c => bound.has(c.refdes)
            ? { ...bound.get(c.refdes) } : { ...c, unbound: true });
          if (gndState.ident) gndState.ident.mounting_deferred = false;
        }
        const waves = (data.time_domain && data.time_domain.waveforms) || [];
        gndState.waveIndex = waves.reduce((best, w, i) => w.peak_abs_mv > waves[best].peak_abs_mv ? i : best, 0);
        gndState.portsDirty = false;
        const pinned = data.frequencies_hz.indexOf(run.pinnedHz);
        const defaultIdx = Number(data.markers?.default_cursor_index ?? data.field_snapshots?.default_frame_index ?? 0);
        gndState.cursorIndex = pinned >= 0 ? pinned : defaultIdx;
        renderMeshInfo(data.grid, data.cache_hit);
        renderAll();
        return data;
      } catch (err) {
        if (!current()) return null;
        cancelPendingDeltaRender(run);
        if (gndState.scanResult?.partial) {
          gndState.scanResult.stopped = true;
          renderKpis();
          renderCurveCards();
        }
        if (err.cancelled || run.controller.signal.aborted) {
          if ($('gndMeshInfo')) $('gndMeshInfo').textContent = '扫描已停止 · 已完成 ' + run.done + ' 个频点';
          showBanner(run.points.size ? '已停止扫描，已完成频点的曲线仍可查看。' : '已停止频域扫描。', 'info');
        } else {
          if ($('gndMeshInfo')) $('gndMeshInfo').textContent = '扫描失败 · 请查看错误信息';
          showErrorBanner(err, '铜层 GND 频域与噪声扫描失败');
        }
        return null;
      } finally {
        endPerfTask();
        cancelPendingDeltaRender(run);
        if (gndState.scanRun === run) {
          gndState.scanRun = null;
          ProgressiveRunner.paint($('gndProgressiveBar'), null);
          setBusy(false);
        }
      }
    }

    function exportCsv() {
      const res = gndState.scanResult;
      if (!res || res.partial || !Array.isArray(res.frequencies_hz)) return;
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
        showBanner('已导出地回流频扫曲线（共 ' + freqs.length + ' 频点）。', 'ok');
      }
    }

    function handleAddPortFromPad() {
      const sel = $('gndAddPadSelect');
      const ident = gndState.ident;
      if (!sel || !ident || !Array.isArray(ident.gnd_pads_catalog)) return;
      const rawVal = String(sel.value || '').trim();
      const idx = rawVal === '' ? NaN : Number(rawVal);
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
          confidence_level: 'high',
          waveform_assumed: true,
          waveform_source: 'heuristic_default',
          reason: '手动注入',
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
      if (!wasOpen && typeof hideBanner === 'function') hideBanner();
      const prevWs = (typeof TopologyWorkbench !== 'undefined' && TopologyWorkbench && TopologyWorkbench.isOpen())
        ? 'topology'
        : ((typeof SilkscreenWorkbench !== 'undefined' && SilkscreenWorkbench && SilkscreenWorkbench.isOpen())
            ? 'silkscreen'
            : ((typeof FilterWorkbench !== 'undefined' && FilterWorkbench && FilterWorkbench.isOpen())
                ? 'filter'
                : ((typeof AboutWorkbench !== 'undefined' && AboutWorkbench && AboutWorkbench.isOpen())
                    ? 'about'
                    : ((typeof Router !== 'undefined' && Router && typeof Router.current === 'function')
                        ? Router.current()
                        : 'physics'))));
      TopologyWorkbench.close();
      if (typeof SilkscreenWorkbench !== 'undefined' && SilkscreenWorkbench) SilkscreenWorkbench.close();
      if (typeof FilterWorkbench !== 'undefined' && FilterWorkbench && FilterWorkbench.isOpen()) FilterWorkbench.close();
      if (typeof AboutWorkbench !== 'undefined' && AboutWorkbench && AboutWorkbench.isOpen()) AboutWorkbench.close();
      gndState.open = true;
      if (!wasOpen || o.expandField != null || o.focusSplitNet) expandField(Boolean(o.expandField && !o.focusSplitNet));
      if (state.boardToken) ensureBoardScene(state.boardToken);
      updateRailState();
      renderAll();
      if (!wasOpen && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.trackWorkspaceSwitch === 'function') {
        EpTelemetry.trackWorkspaceSwitch(prevWs, 'gnd_return', o.focusSplitNet ? 'split_link' : 'rail');
      }
      ensureScan(o);
    }

    function ensureScan(o = {}) {
      if (gndState.busy) return;
      const allowAutoScan = Boolean(state.autoAnalyzeOnLoad);
      if (state.boardToken && (!gndState.ident || gndState.identifiedToken !== state.boardToken)) {
        runAutoIdentify({ resetNet: true, autoScan: allowAutoScan });
      } else if (state.boardToken && !gndState.scanResult && !gndState.busy && allowAutoScan) {
        runScan({ forceRefresh: false, triggerSource: 'auto' });
      } else if (o.focusSplitNet && gndState.scanResult) {
        showBanner('已切换至地回流独立面板，可查看 ' + o.focusSplitNet + ' 所在铜层的频域回流收拢曲线。', 'info');
      }
    }

    function close() {
      if (!gndState.open) return;
      if (typeof hideBanner === 'function') hideBanner();
      gndState.open = false;
      abortLazyFrameLoad();
      leaveField();
      fieldViewport = null;
      updateRailState();
      scheduleHeatmapRender();
    }

    function bind() {
      EDS.annotateTerms?.($('gndWorkbenchPanel'));
      bindField();
      const wbBody = $('gndWbBody');
      const wbLeft = $('gndWbLeft');
      if (wbBody && wbLeft && !$('gndSplitHandle') && typeof EDS !== 'undefined' && EDS && typeof EDS.attachSplitter === 'function') {
        const handle = document.createElement('div');
        handle.id = 'gndSplitHandle';
        handle.className = 'eds-splitter eds-splitter-h';
        handle.title = '拖动调整控制台与曲线区宽度（双击恢复默认）';
        wbLeft.insertAdjacentElement('afterend', handle);
        EDS.attachSplitter(handle, {
          direction: 'horizontal',
          targetEl: wbLeft,
          cssVar: '--gnd-left-w',
          min: 240,
          max: () => Math.max(320, Math.floor((wbBody.clientWidth || 960) * 0.58)),
          storageKey: 'eds.split.gndLeft',
          onResize: () => {
            scheduleField();
          },
        });
      }
      const consolePane = $('gndConsolePane');
      if (wbLeft && consolePane && !$('gndLeftSplitHandle') && typeof EDS !== 'undefined' && EDS && typeof EDS.attachSplitter === 'function') {
        const vHandle = document.createElement('div');
        vHandle.id = 'gndLeftSplitHandle';
        vHandle.className = 'eds-splitter eds-splitter-v';
        vHandle.title = '拖动调整端口列表与回流场预览高度（双击恢复默认）';
        consolePane.insertAdjacentElement('afterend', vHandle);
        EDS.attachSplitter(vHandle, {
          direction: 'vertical',
          targetEl: consolePane,
          cssVar: '--gnd-console-h',
          min: 96,
          max: () => Math.max(160, Math.floor((wbLeft.clientHeight || 480) - 148)),
          storageKey: 'eds.split.gndConsoleH',
          onResize: () => {
            scheduleField();
          },
        });
      }
      if ($('btnGndToggleKpi')) {
        $('btnGndToggleKpi').addEventListener('click', () => {
          const panel = $('gndWorkbenchPanel');
          setKpiCollapsed(!panel?.classList.contains('kpi-collapsed'));
        });
      }
      if ($('btnGndCloseAdv')) {
        $('btnGndCloseAdv').addEventListener('click', () => {
          const drawer = $('gndAdvSolverDrawer');
          if (drawer) drawer.open = false;
          scheduleField();
        });
      }
      if ($('gndAdvSolverDrawer')) {
        $('gndAdvSolverDrawer').addEventListener('toggle', () => {
          scheduleField();
        });
      }
      if ($('btnGndTogglePorts')) {
        $('btnGndTogglePorts').addEventListener('click', () => {
          const pane = $('gndConsolePane');
          setPortsPaneCollapsed(!pane?.classList.contains('is-collapsed'));
        });
      }
      if ($('btnGndToggleMiniMap')) {
        $('btnGndToggleMiniMap').addEventListener('click', () => {
          const map = $('gndMapPane');
          setMiniMapCollapsed(!map?.classList.contains('is-collapsed'));
        });
      }
      $('btnGndStitch')?.addEventListener('click', () => {
        close();
        Router.navigate('physics');
        toggleStitchDrawer(true);
      });
      for (const id of [
        'gndDxSelect', 'gndFmaxSelect', 'chkGndPlaneCap', 'chkGndDecaps', 'chkGndTraceMutual',
        'gndAdvFminHz', 'gndAdvFmaxHz', 'gndAdvNPoints', 'gndAdvDxMm', 'gndAdvAmbientTempC',
        'gndAdvAntipadClearanceMm', 'gndAdvSweepSolver', 'chkGndAdvIncludeDc', 'chkGndAdvSkinEffect',
        'chkGndAdvInductance', 'chkGndAdvSubtractAntipads',
      ]) {
        const el = $(id);
        if (!el) continue;
        el.addEventListener('change', () => {
          gndState.portsDirty = true;
          if (id === 'chkGndDecaps') renderPortSummary();
          if (id === 'gndFmaxSelect' || id === 'gndAdvFmaxHz') {
            const sp = scanParams();
            if ($('gndModelTag')) $('gndModelTag').textContent = '2.5D R(f)+jωL+jωC · DC~' + EDS.frequency(sp.f_max_mhz * 1e6);
            if (!gndState.scanResult) renderCurveCards();
          }
        });
      }
      const railBtn = $('btnRailGndReturn');
      if (railBtn) {
        railBtn.addEventListener('click', () => open());
      }
      if ($('btnGndRunScan')) {
        $('btnGndRunScan').addEventListener('click', () => runScan({ forceRefresh: gndState.portsDirty }));
      }
      if ($('btnGndResetPorts')) {
        $('btnGndResetPorts').addEventListener('click', () => {
          return runAutoIdentify({ resetNet: false, autoScan: Boolean(state.autoAnalyzeOnLoad), preserveManual: false });
        });
      }
      if ($('btnGndExportCsv')) {
        $('btnGndExportCsv').addEventListener('click', exportCsv);
      }
      if ($('btnGndToggleConsole')) {
        $('btnGndToggleConsole').addEventListener('click', () => {
          setConsoleCollapsed(!gndState.consoleCollapsed);
          scheduleField();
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
      $('gndPortSummary')?.querySelectorAll('[data-port-tab]').forEach(btn => {
        btn.addEventListener('click', () => {
          if (expanded) expandField(false);
          setConsoleCollapsed(false);
          cTabs?.querySelector('[data-gtab="' + btn.dataset.portTab + '"]')?.click();
          const host = $('gndPortListHost');
          if (host) host.scrollTop = btn.id === 'gndActiveCaps' ? host.querySelector('.gnd-via-preview-box')?.offsetHeight || 0 : 0;
          scheduleField();
        });
      });
      const vTabs = $('gndViewTabs');
      if (vTabs) {
        vTabs.querySelectorAll('[data-gview]').forEach((b) => {
          b.addEventListener('click', () => setViewMode(b.getAttribute('data-gview') || 'grid'));
        });
      }
      if ($('gndMapLayerSelect')) {
        $('gndMapLayerSelect').addEventListener('change', () => {
          gndState.mapLayer = $('gndMapLayerSelect').value;
          gndState.userPickedLayer = Boolean(gndState.mapLayer);
          $('gndMapLayerSelect').title = gndState.mapLayer ? formatLayerDisplay(gndState.mapLayer) : '选择 GND 铜层';
          scheduleField();
        });
      }
      if ($('gndMapModeSelect')) {
        $('gndMapModeSelect').addEventListener('change', () => {
          gndState.mapMode = $('gndMapModeSelect').value;
          scheduleField();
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
      Bus.on('theme', scheduleField);
      Bus.on('progressive-job-state', (ev) => {
        if (ev && ev.active) stopAnimation();
        else if (isFieldActive()) scheduleField();
      });
      Bus.on('navigate', () => {
        if (gndState.open) close();
      });

      // Keep in sync when a new board is loaded.
      Bus.on('context', () => {
        if (gndState.identifyRun && gndState.identifyRun.board !== state.boardToken) {
          gndState.identifyRun.controller.abort();
          gndState.identifyRun = null;
          ProgressiveRunner.paint($('gndProgressiveBar'), null);
          setBusy(false);
        }
        if (gndState.scanRun && gndState.scanRun.boardToken !== state.boardToken) {
          cancelPendingDeltaRender(gndState.scanRun);
          gndState.scanRun.controller.abort();
          gndState.scanRun = null;
          ProgressiveRunner.paint($('gndProgressiveBar'), null);
          setBusy(false);
        }
        if (gndState.identifiedToken !== state.boardToken) {
          abortLazyFrameLoad();
          gndState.ident = null;
          gndState.aggressors = [];
          gndState.victims = [];
          gndState.decaps = [];
          renderPortSummary();
        }
        if (gndState.layerBoardToken !== (state.boardToken || null)) {
          gndState.layerBoardToken = state.boardToken || null;
          gndState.userPickedLayer = false;
          gndState._lastScanLayerRes = null;
          gndState.mapLayer = '';
        }
        if (gndState.identifiedToken !== state.boardToken && gndState.scanResult) {
          gndState.scanResult = null;
          resetReturnStudyPreview();
          cachedField = currentSource = flow = null;
          stopAnimation();
        }
        if (gndState.open && state.boardToken && gndState.identifiedToken !== state.boardToken && !gndState.busy) {
          ensureBoardScene(state.boardToken);
          syncMapLayerSelect();
          scheduleField();
          runAutoIdentify({ resetNet: true, autoScan: Boolean(state.autoAnalyzeOnLoad) });
        } else if (gndState.open) {
          syncMapLayerSelect();
          setBusy(gndState.busy);
        }
      });

      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
        EpConfigBus.registerHandler('gnd', {
          domains: ['design_rules', 'power_intent', 'gnd_config'],
          isActive: () => gndState.open,
          onInvalidate: () => {
            gndState.portsDirty = true;
          },
          onReload: () => {
            if (!gndState.open || !state.boardToken || gndState.busy) return;
            runScan({ forceRefresh: true });
          },
        });
      }
    }

    function invalidate() {
      abortLazyFrameLoad();
      if (gndState.scanRun) {
        cancelPendingDeltaRender(gndState.scanRun);
        gndState.scanRun.controller.abort();
      }
      gndState.portsDirty = true;
      gndState.scanResult = null;
      resetReturnStudyPreview();
    }

    return {
      bind,
      open,
      close,
      invalidate,
      isOpen: () => gndState.open,
      redraw: () => {
        if (isFieldActive()) scheduleField();
      },
      renderFieldCanvas,
      runAutoIdentify,
      runScan,
      setCursorIndex,
    };
  })();
