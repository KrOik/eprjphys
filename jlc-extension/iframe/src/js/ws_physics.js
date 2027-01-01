  // ===== Physics Panel Collapsibility & Viewport Preservation =====
  const PHY_KPI_COLLAPSED_KEY = 'eprjphys.phyKpiCollapsed';

  function syncPhysicsDrawerChrome() {
    if (typeof document === 'undefined' || !document || typeof document.querySelector !== 'function') return;
    const root = document.querySelector('.ws-phy-root');
    if (!root || !root.classList) return;
    let hasTopDrawer = false;
    for (const id of ['intentDrawer', 'advBar', 'stitchDrawer', 'readinessDrawer']) {
      const el = typeof $ === 'function' ? $(id) : document.getElementById(id);
      if (el && el.classList && el.classList.contains('show') && el.closest && el.closest('.ws-phy-root')) {
        hasTopDrawer = true;
        break;
      }
    }
    const host = typeof $ === 'function' ? $('phyDrawerHost') : document.getElementById('phyDrawerHost');
    if (host) host.hidden = !hasTopDrawer;
    const prev = root.classList.contains('has-open-drawer');
    root.classList.toggle('has-open-drawer', hasTopDrawer);
    if (prev !== hasTopDrawer && typeof scheduleHeatmapRender === 'function') {
      scheduleHeatmapRender();
    }
  }

  function closeOtherPhysicsDrawers(keepId) {
    const isStandard = typeof PhysicsPanel !== 'undefined' && PhysicsPanel && typeof PhysicsPanel.active === 'function' && PhysicsPanel.active();
    if (isStandard) return;
    if (keepId !== 'intentDrawer' && typeof state !== 'undefined' && state && state.intentOpen) {
      AppStore.patchIntent({ intentOpen: false }, { silent: true });
      const el = typeof $ === 'function' ? $('intentDrawer') : null;
      if (el && el.classList) el.classList.remove('show');
      if (typeof updateIntentToggleLabel === 'function') updateIntentToggleLabel();
    }
    if (keepId !== 'advBar' && typeof state !== 'undefined' && state && state.advOpen) {
      AppStore.patchUi({ advOpen: false }, { silent: true });
      const el = typeof $ === 'function' ? $('advBar') : null;
      if (el && el.classList) el.classList.remove('show');
      if (typeof updateAdvButtonLabel === 'function') updateAdvButtonLabel();
    }
    if (keepId !== 'readinessDrawer' && typeof state !== 'undefined' && state && state.readinessOpen) {
      AppStore.patchReadiness({ readinessOpen: false }, { silent: true });
      const el = typeof $ === 'function' ? $('readinessDrawer') : null;
      if (el && el.classList) el.classList.remove('show');
      if (typeof PhysicsReadiness !== 'undefined' && PhysicsReadiness && typeof PhysicsReadiness.updateToggleUi === 'function') {
        PhysicsReadiness.updateToggleUi();
      }
    }
    if (keepId !== 'stitchDrawer') {
      const el = typeof $ === 'function' ? $('stitchDrawer') : null;
      if (el && el.classList && el.classList.contains('show')) {
        el.classList.remove('show');
        const btn = typeof $ === 'function' ? $('btnStitchToggle') : null;
        if (btn && typeof btn.setAttribute === 'function') btn.setAttribute('aria-expanded', 'false');
      }
    }
  }

  function setPhyKpiCollapsed(collapsed, persist = true) {
    const strip = typeof $ === 'function' ? $('phyKpiStrip') : null;
    if (!strip || !strip.classList) return;
    const isCollapsed = Boolean(collapsed);
    strip.classList.toggle('is-collapsed', isCollapsed);
    const compactRow = typeof $ === 'function' ? $('phyKpiCompactRow') : null;
    if (compactRow) compactRow.hidden = !isCollapsed;
    const btnFold = typeof $ === 'function' ? $('btnPhyKpiFold') : null;
    if (btnFold && typeof btnFold.setAttribute === 'function') {
      btnFold.setAttribute('aria-expanded', String(!isCollapsed));
    }
    const btnExpand = typeof $ === 'function' ? $('btnPhyKpiExpand') : null;
    if (btnExpand && typeof btnExpand.setAttribute === 'function') {
      btnExpand.setAttribute('aria-expanded', String(!isCollapsed));
    }
    if (persist) {
      try { localStorage.setItem(PHY_KPI_COLLAPSED_KEY, isCollapsed ? '1' : '0'); } catch (_e) {}
    }
    if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
  }

  function setPhyIssuesFolded(folded) {
    const splitEl = typeof $ === 'function' ? $('phyDropView') : null;
    if (!splitEl || !splitEl.classList) return;
    const isFolded = Boolean(folded);
    splitEl.classList.toggle('is-issues-folded', isFolded);
    const btn = typeof $ === 'function' ? $('btnPhyIssuesFold') : null;
    if (btn) {
      btn.textContent = isFolded ? '展开 ▴' : '收起 ▾';
      btn.setAttribute('aria-expanded', String(!isFolded));
      btn.title = isFolded ? '展开底部问题列表' : '收起底部问题列表以最大化热图视图';
    }
    if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
  }

  function initPhysicsPanelCollapsers() {
    if (typeof document === 'undefined' || !document || typeof document.addEventListener !== 'function') return;
    if (document.documentElement?.dataset?.phyCollapsersBound === '1') return;
    if (document.documentElement?.dataset) document.documentElement.dataset.phyCollapsersBound = '1';

    // Restore persisted KPI collapse preference (defaults to expanded when unset).
    try {
      if (typeof localStorage !== 'undefined' && localStorage.getItem(PHY_KPI_COLLAPSED_KEY) === '1') {
        setPhyKpiCollapsed(true, false);
      }
    } catch (_e) {}

    // In-panel collapse buttons work identically in both Advanced and Standard (Inspector) modes.
    document.addEventListener('click', (ev) => {
      const btn = ev.target instanceof Element
        ? ev.target.closest('[data-phy-collapse]')
        : null;
      if (!btn) return;
      const drawerId = btn.getAttribute('data-phy-collapse');
      if (drawerId === 'intentDrawer') {
        if (state.intentOpen && $('btnIntentToggle')) $('btnIntentToggle').click();
        else {
          AppStore.patchIntent({ intentOpen: false }, { silent: true });
          $('intentDrawer')?.classList?.remove('show');
          if (typeof updateIntentToggleLabel === 'function') updateIntentToggleLabel();
          if (typeof PhysicsPanel !== 'undefined') PhysicsPanel.drawer('intentDrawer', false);
          syncPhysicsDrawerChrome();
        }
      } else if (drawerId === 'advBar') {
        if (state.advOpen && $('btnAdvToggle')) $('btnAdvToggle').click();
        else {
          AppStore.patchUi({ advOpen: false }, { silent: true });
          $('advBar')?.classList?.remove('show');
          if (typeof updateAdvButtonLabel === 'function') updateAdvButtonLabel();
          if (typeof PhysicsPanel !== 'undefined') PhysicsPanel.drawer('advBar', false);
          syncPhysicsDrawerChrome();
        }
      } else if (drawerId === 'readinessDrawer') {
        if (typeof PhysicsReadiness !== 'undefined' && PhysicsReadiness && typeof PhysicsReadiness.toggleDrawer === 'function') {
          PhysicsReadiness.toggleDrawer(false);
        } else {
          AppStore.patchReadiness({ readinessOpen: false }, { silent: true });
          $('readinessDrawer')?.classList?.remove('show');
          if (typeof PhysicsPanel !== 'undefined') PhysicsPanel.drawer('readinessDrawer', false);
          syncPhysicsDrawerChrome();
        }
      } else if (drawerId === 'stitchDrawer') {
        if (typeof toggleStitchDrawer === 'function') toggleStitchDrawer(false);
        else {
          $('stitchDrawer')?.classList?.remove('show');
          $('btnStitchToggle')?.setAttribute('aria-expanded', 'false');
          syncPhysicsDrawerChrome();
        }
      }
    });

    // Bubble-phase listener on toolbar keeps top config drawers mutually exclusive in Advanced mode.
    const paramsBar = typeof document.querySelector === 'function' ? document.querySelector('.ws-phy-params') : null;
    if (paramsBar && typeof paramsBar.addEventListener === 'function') {
      paramsBar.addEventListener('click', (ev) => {
        const target = ev.target instanceof Element
          ? ev.target.closest('#btnIntentToggle, #btnAdvToggle, #btnStitchToggle, #btnReadinessToggle')
          : null;
        if (!target) return;
        if (target.id === 'btnIntentToggle' && state.intentOpen) {
          closeOtherPhysicsDrawers('intentDrawer');
        } else if (target.id === 'btnAdvToggle' && state.advOpen) {
          closeOtherPhysicsDrawers('advBar');
        } else if (target.id === 'btnReadinessToggle' && state.readinessOpen) {
          closeOtherPhysicsDrawers('readinessDrawer');
        } else if (target.id === 'btnStitchToggle' && $('stitchDrawer')?.classList?.contains('show')) {
          closeOtherPhysicsDrawers('stitchDrawer');
        }
        syncPhysicsDrawerChrome();
      });
    }

    const btnKpiFold = typeof $ === 'function' ? $('btnPhyKpiFold') : null;
    if (btnKpiFold && typeof btnKpiFold.addEventListener === 'function') {
      btnKpiFold.addEventListener('click', () => setPhyKpiCollapsed(true, true));
    }
    const btnKpiExpand = typeof $ === 'function' ? $('btnPhyKpiExpand') : null;
    if (btnKpiExpand && typeof btnKpiExpand.addEventListener === 'function') {
      btnKpiExpand.addEventListener('click', () => setPhyKpiCollapsed(false, true));
    }

    const btnIssuesFold = typeof $ === 'function' ? $('btnPhyIssuesFold') : null;
    if (btnIssuesFold && typeof btnIssuesFold.addEventListener === 'function') {
      btnIssuesFold.addEventListener('click', () => {
        const splitEl = $('phyDropView');
        const folded = Boolean(splitEl && splitEl.classList.contains('is-issues-folded'));
        setPhyIssuesFolded(!folded);
      });
    }

    const rightTabs = typeof $ === 'function' ? $('rightTabs') : null;
    if (rightTabs && typeof rightTabs.addEventListener === 'function') {
      rightTabs.addEventListener('click', (ev) => {
        if (ev.target instanceof Element && ev.target.closest('.tab')) {
          if ($('phyDropView')?.classList?.contains('is-issues-folded')) {
            setPhyIssuesFolded(false);
          }
        }
      }, true);
    }

    const stdExpand = typeof $ === 'function' ? $('stdExpand') : null;
    if (stdExpand && typeof stdExpand.addEventListener === 'function') {
      stdExpand.addEventListener('click', () => {
        if ($('phyDropView')?.classList?.contains('is-issues-folded')) {
          setPhyIssuesFolded(false);
        }
      }, true);
    }

    syncPhysicsDrawerChrome();
  }

  if (typeof document !== 'undefined' && document && typeof document.addEventListener === 'function') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', initPhysicsPanelCollapsers, { once: true });
    } else {
      initPhysicsPanelCollapsers();
    }
  }

  // ===== Physics Workspace (Hero Heatmap + MetricAtoms + Issue Sub-Nav + Inspector) =====
  // One short tour per user. A skipped automatic attempt must never block manual replay.
  const showPhysicsGuide = (() => {
    const emptySteps = [
      {
        target: '#connPill',
        title: '连接计算引擎',
        body: '点这里查看引擎连接状态、启动本地引擎或配置远程地址。',
        advanceOnClick: false,
      },
      {
        target: '#btnPhyGuideOpenLocal',
        title: '打开本地 PCB',
        body: '引擎就绪后，可直接选择电脑上的工程文件开始检查。',
        advanceOnClick: false,
      },
      {
        target: '#btnPhyGuideDemo',
        title: '体验示例板',
        body: '还没准备板子？点这里即可离线预览内置参考示例板。',
        advanceOnClick: false,
      },
    ];
    const analysisSteps = [
      { target: '#railQuickBar', title: '选电源网络', body: '点一路电源，自动计算压降。', advanceOnClick: true },
      { target: '#layerTabs', title: '看主铜层', body: '“主”标出主铜层，圆点表示该层也有铜。', advanceOnClick: true },
      { target: '.ws-phy-hero', title: '定位热点', body: '双击热点，回到 EDA 查看位置。', advanceOnClick: false },
    ];
    let shown = false;
    const attempted = new WeakSet();
    return (manual = false) => {
      const hasBoard = Boolean(state.boardToken);
      const hasAnalysis = Boolean(state.analysis);
      const useEmptyTour = !hasBoard;
      analysisSteps[0].target = (typeof PhysicsPanel !== 'undefined' && PhysicsPanel.standard())
        ? '#railSelect'
        : '#railQuickBar';
      const guide = typeof EDS !== 'undefined' && EDS?.SpotlightGuide;
      if (!manual) {
        if (shown || !hasAnalysis || attempted.has(state.analysis) || Router.current() !== 'physics') return;
        if (document.querySelector('dialog[open], dialog.open, .eds-drawer-backdrop.show, .eds-drawer-backdrop.open, #stitchDrawer.show, #advBar.show, #intentDrawer.show, #readinessDrawer.show')) return;
        attempted.add(state.analysis);
        if (guide?.maybeAutoStart) {
          shown = guide.maybeAutoStart('physics_v1', analysisSteps) !== false;
          return;
        }
      } else if (useEmptyTour) {
        if (guide?.start && guide.start('physics_empty_v1', emptySteps) !== false) return;
        showBanner('①点击左下角查看引擎连接 → ②打开本地 PCB 文件 → ③或点击体验示例板离线预览', 'info');
        return;
      } else if (guide?.start && guide.start('physics_v1', analysisSteps) !== false) {
        shown = true;
        return;
      }
      // Never replace a solver warning with an automatic fallback banner.
      if (manual || !$('banner')?.classList.contains('show')) {
        showBanner('①选电源网络 → ②自动切主铜层看压降 → ③双击热点回 EDA 定位', 'info');
        shown = true;
      }
    };
  })();

  (() => {
    function renderPhysicsInspector(sel, ctx) {
      if (typeof PhysicsPanel !== 'undefined' && PhysicsPanel.standard() && sel?.kind === 'finding' && sel?.item?.headline) {
        return PhysicsPanel.inspector(sel.item, sel.id);
      }
      if (!sel || !sel.item) {
        const prov = buildActiveProvenance('net');
        if (!state.analysis) {
          return EDS.EmptyState({
            title: '未选中物理对象',
            description: '检查后选择热图或问题列表中的条目，查看指标依据与改板建议。',
          });
        }
        const s = state.analysis.summary || {};
        const amb = edsNum(s.ambient_temp_c) != null ? Number(s.ambient_temp_c) : 25;
        const tmax = edsNum(s.peak_temp_c);
        const dt = edsNum(s.peak_temp_rise_c) != null ? Number(s.peak_temp_rise_c) : (tmax != null ? tmax - amb : null);

        const rr = state.analysis.roi_refinement && typeof state.analysis.roi_refinement === 'object'
          ? state.analysis.roi_refinement
          : null;
        const cc = state.analysis.contact_calibration && typeof state.analysis.contact_calibration === 'object'
          ? state.analysis.contact_calibration
          : null;

        let multiscaleHtml = '';
        if (rr || cc) {
          const msAtoms = [];
          if (rr) {
            const isCoupled = rr.bc_mode === 'schur' || edsNum(rr.coupled_sink_drop_mv) != null;
            const coupledVal = edsNum(rr.coupled_sink_drop_mv) != null
              ? Number(rr.coupled_sink_drop_mv)
              : edsNum(rr.refined_max_ir_drop_mv);
            const coarseVal = edsNum(rr.coarse_sink_drop_mv) != null
              ? Number(rr.coarse_sink_drop_mv)
              : edsNum(rr.coarse_max_ir_drop_mv);
            const dxTag = edsNum(rr.dx_fine_mm) != null ? (' · 细网格 ' + Number(rr.dx_fine_mm).toFixed(2) + ' mm') : '';
            const subParts = [];
            if (coarseVal != null) subParts.push('粗网格 ' + EDS.reading(coarseVal, 2) + ' mV');
            if (dxTag) subParts.push(dxTag.slice(3));
            msAtoms.push(EDS.MetricAtom({
              metricKey: 'max_drop_mv',
              label: isCoupled ? '耦合后负载压降' : '精算后最大压降',
              unit: 'mV',
              digits: 2,
              value: coupledVal,
              baseline: coarseVal,
              subtext: subParts.join(' · '),
              provenance: prov,
            }));
            const regionCnt = edsNum(rr.roi_count) != null
              ? Number(rr.roi_count)
              : (Array.isArray(rr.rois) ? rr.rois.length : (Array.isArray(rr.boxes_mm) ? rr.boxes_mm.length : 0));
            msAtoms.push(EDS.MetricAtom({
              label: '精算子域数',
              unit: '个',
              digits: 0,
              value: regionCnt,
              subtext: isCoupled ? '双向耦合精算' : '单向局部加密',
              provenance: prov,
            }));
          }
          if (cc) {
            const viaCnt = edsNum(cc.via_contacts) != null ? Number(cc.via_contacts) : 0;
            const portCnt = edsNum(cc.port_contacts) != null ? Number(cc.port_contacts) : 0;
            const totalCal = viaCnt + portCnt;
            msAtoms.push(EDS.MetricAtom({
              label: '已校准接触数',
              unit: '处',
              digits: 0,
              value: totalCal,
              subtext: '过孔 ' + viaCnt + ' · 端口 ' + portCnt,
              provenance: prov,
            }));
          }
          if (msAtoms.length > 0) {
            multiscaleHtml = EDS.InspectorSection('多尺度耦合与接触校验', msAtoms.join(''));
          }
        }

        const techRows = [
          { label: '几何指纹', value: (ctx.provenance && ctx.provenance.geometry_hash) || state.geometryHash || '' },
          { label: '工况指纹', value: (ctx.provenance && ctx.provenance.conditions_hash) || '' },
          { label: '结果来源', value: ctx.freshness.source || '' },
          { label: '计算时间', value: ctx.freshness.computedAt || '' },
        ];
        if (rr) {
          if (rr.bc_mode) techRows.push({ label: '耦合求解模式', value: String(rr.bc_mode) });
          if (edsNum(rr.interface_size) != null) {
            techRows.push({ label: 'Schur 界面未知量', value: String(rr.interface_size) });
          }
          if (edsNum(rr.interface_residual_a) != null) {
            techRows.push({ label: '界面电流残差', value: Number(rr.interface_residual_a).toExponential(2) + ' A' });
          }
          if (edsNum(rr.max_via_delta_a) != null) {
            techRows.push({ label: '过孔分流最大修正', value: EDS.currents([rr.max_via_delta_a]) });
          }
        }
        if (cc) {
          if (cc.model) techRows.push({ label: '接触校准模型', value: String(cc.model) });
          if (edsNum(cc.native_fallbacks) != null) {
            techRows.push({ label: '接触回退数', value: String(cc.native_fallbacks) });
          }
          if (edsNum(cc.port_radius_mm) != null) {
            techRows.push({ label: '端口等效半径', value: Number(cc.port_radius_mm).toFixed(3) + ' mm' });
          }
        }

        const viaPeak = typeof summarizeViaIpcTempRise === 'function' ? summarizeViaIpcTempRise(state.analysis) : null;
        const viaSubNote = viaPeak && viaPeak.rise > 0
          ? (' · 单孔绝热估算峰值 +' + EDS.reading(viaPeak.rise, 2) + ' K (' + viaPeak.id + '，不含于场温升)')
          : ' · 不含单孔绝热保守估算';
        const paramStale = typeof getPhysicsParamsStaleReason === 'function' ? getPhysicsParamsStaleReason() : null;
        const staleReason = state.boardDirty ? '画布已变更（上次结果）' : paramStale;
        const staleDesc = state.boardDirty
          ? '当前摘要数值为画布变更前的计算结果，点击「同步并检查」更新。'
          : '当前摘要数值对应上一组求解参数，点击「同步并检查」更新。';
        const staleBannerHtml = staleReason
          ? '<div class="si-warn-strip" style="margin-bottom:var(--sp-2);"><span class="badge warn">' + escapeHtml(staleReason) + '</span><span>' + escapeHtml(staleDesc) + '</span></div>'
          : '';

        const dcCmp = typeof getDcBaselineComparison === 'function' ? getDcBaselineComparison(state.analysis) : null;
        const dcIncomp = Boolean(dcCmp && dcCmp.incomparable);
        return EDS.InspectorSection('当前网络摘要', staleBannerHtml + [
          EDS.MetricAtom({ metricKey: 'max_drop_mv', termKey: 'ir_drop', label: '正极最大压降', unit: 'mV', digits: 3, value: s.max_drop_mv, baseline: dcCmp ? dcCmp.drop : null, incomparable: dcIncomp, stale: staleReason, provenance: prov }),
          EDS.MetricAtom({ metricKey: 'peak_j_a_per_mm2', termKey: 'j_mag', label: '峰值电流密度 |J|', unit: 'A/mm²', digits: 1, value: s.peak_j_a_per_mm2, baseline: dcCmp ? dcCmp.j : null, incomparable: dcIncomp, stale: staleReason, provenance: prov }),
          EDS.MetricAtom({ metricKey: 'peak_temp_c', termKey: 'tmax', label: '最高温度 Tmax', unit: '°C', digits: 1, value: tmax, baseline: dcCmp ? dcCmp.tmax : null, incomparable: dcIncomp, subtext: '2.5D 铜皮/走线场', missingReason: '未开启温升评估', stale: staleReason, provenance: prov }),
          EDS.MetricAtom({ metricKey: 'peak_temp_rise_c', termKey: 'delta_t', label: '铜皮/走线场最大温升 ΔT', unit: 'K', kind: 'delta', digits: 2, value: dt, baseline: dcCmp ? dcCmp.dt : null, incomparable: dcIncomp, subtext: '2.5D 电热场 · 环境 ' + amb.toFixed(0) + ' °C' + viaSubNote, missingReason: '未开启温升评估', stale: staleReason, provenance: prov }),
        ].join('')) +
        multiscaleHtml +
        EDS.EmptyState({
          title: '选择一个具体问题',
          description: '点击列表中的压降热点、过载过孔、跨分割或补孔建议以查看定位坐标与改板建议。',
        }) +
        EDS.TechDetails('技术详情', techRows);
      }

      const item = sel.item;
      const isImpDp = sel.kind === 'impedance_dp' || item._imp_kind === 'dp' ||
        item.z_diff_ohm != null || item.zdiff_ohm != null || item.z_diff != null ||
        Boolean(item.pair_name || (item.pos_net && item.neg_net));
      const isImpSe = !isImpDp && (
        sel.kind === 'impedance_se' || item._imp_kind === 'se' ||
        item.z0_ohm != null || item.z0 != null || item.target_z0_ohm != null
      );
      const isImpedanceSel = isImpDp || isImpSe;

      if (isImpedanceSel) {
        const pairNets = isImpDp
          ? [item.pos_net, item.neg_net].filter(Boolean)
          : [item.net].filter(Boolean);
        const netDisplay = item.net_display || (isImpDp
          ? (pairNets.join(' / ') || item.pair_name || item.name || '—')
          : (item.net || '—'));
        const layer = item.layer ? formatLayerDisplay(item.layer, item.layer_display) : '';
        const refRaw = item.ref_layer || item.reference_layer ||
          (Array.isArray(item.ref_layers) ? item.ref_layers.filter(Boolean).join(' / ') : '');
        const refLayer = refRaw ? formatLayerDisplay(refRaw, item.ref_layer_display) : '';
        const topoLabel = typeof formatTopologyLabel === 'function'
          ? formatTopologyLabel(item.topology)
          : String(item.topology || '');
        const insEntity = sel.entity || (typeof InspectableItems !== 'undefined' && InspectableItems
          ? InspectableItems.from(sel.kind || (isImpDp ? 'impedance_dp' : 'impedance_se'), item, {
              targetId: sel.id,
              net: isImpDp ? (item.pos_net || item.neg_net || '') : (item.net || ''),
              netList: pairNets,
              label: sel.label,
            })
          : null);
        const coord = insEntity && insEntity.hasPoint()
          ? insEntity.coordText(2)
          : ((edsNum(item.x_mm) != null && edsNum(item.y_mm) != null)
              ? '(' + Number(item.x_mm).toFixed(2) + ', ' + Number(item.y_mm).toFixed(2) + ') mm'
              : '—');
        const passed = typeof impedanceRowPassed === 'function'
          ? impedanceRowPassed(item)
          : (item.passed !== false && item.pass !== false && String(item.status || 'ok').toLowerCase() !== 'fail');
        const refOnly = !isImpDp && !passed && (
          Boolean(item.is_reference_only) ||
          (typeof isLowSpeedReferenceSe === 'function' && isLowSpeedReferenceSe(item))
        );
        const devNum = edsNum(item.deviation_pct);
        const devStr = devNum != null ? ((devNum > 0 ? '+' : '') + fmtNum(devNum, 1) + '%') : '';
        const verdictLvl = passed ? 'pass' : (refOnly ? 'skipped' : 'fail');
        const verdictText = passed
          ? ('通过' + (devStr ? ' ' + devStr : ''))
          : (refOnly ? ('参考' + (devStr ? ' ' + devStr : '')) : ('超标' + (devStr ? ' ' + devStr : '')));
        const widthMm = edsNum(item.width_mm);
        const gapMm = edsNum(item.gap_mm != null ? item.gap_mm : item.spacing_mm);
        const suggestedW = edsNum(item.suggested_width_mm);
        const impTitle = sel.label || (isImpDp
          ? ('差分对 ' + (item.pair_name || item.name || netDisplay))
          : ('阻抗 ' + netDisplay));

        const impHeadHtml =
          '<div style="display:flex;align-items:center;gap:var(--sp-2);flex-wrap:wrap;">' +
            EDS.VerdictBadge(verdictLvl, { label: verdictText }) +
            '<strong style="font-size:var(--fs-section);">' + escapeHtml(impTitle) + '</strong>' +
          '</div>' +
          '<dl class="eds-ins-kv">' +
            '<dt>网络</dt><dd class="mono">' + escapeHtml(netDisplay) + '</dd>' +
            (layer ? '<dt>信号层</dt><dd>' + escapeHtml(layer) + '</dd>' : '') +
            (refLayer ? '<dt>参考层</dt><dd>' + escapeHtml(refLayer) + '</dd>' : '') +
            (topoLabel ? '<dt>传输结构</dt><dd>' + escapeHtml(topoLabel) + '</dd>' : '') +
            (isImpDp && (widthMm != null || gapMm != null)
              ? '<dt>线宽 / 线距</dt><dd class="mono">' +
                (widthMm != null ? fmtNum(widthMm, 3) : '—') + ' / ' +
                (gapMm != null ? fmtNum(gapMm, 3) : '—') + ' mm</dd>'
              : (!isImpDp && widthMm != null
                  ? '<dt>线宽</dt><dd class="mono">' + fmtNum(widthMm, 3) + ' mm</dd>'
                  : '')) +
            '<dt>坐标</dt><dd class="mono">' + escapeHtml(coord) + '</dd>' +
          '</dl>';

        const impProv = Object.assign({}, buildActiveProvenance('board'), {
          scope: 'board',
          net: '',
          conditions: null,
          stale: ctx && ctx.freshness ? ctx.freshness.stale : null,
        });
        const impMetrics = [];
        if (isImpDp) {
          const zDiff = edsNum(item.z_diff_ohm != null ? item.z_diff_ohm : (item.zdiff_ohm != null ? item.zdiff_ohm : item.z_diff));
          const zTarget = edsNum(item.target_z_diff_ohm != null ? item.target_z_diff_ohm : (item.target_zdiff_ohm != null ? item.target_zdiff_ohm : item.target_ohm));
          impMetrics.push(EDS.MetricAtom({
            label: '仿真 / 目标差分阻抗',
            displayValue: (zDiff != null ? fmtNum(zDiff, 1) : '—') + ' / ' + (zTarget != null ? fmtNum(zTarget, 1) : '—'),
            unit: 'Ω',
            severity: passed ? 'pass' : 'fail',
            subtext: [devStr ? ('偏差 ' + devStr) : '', topoLabel, refLayer ? ('参考层 ' + refLayer) : ''].filter(Boolean).join(' · '),
            scopeLabel: netDisplay,
            conditionsLabel: '',
            provenance: impProv,
          }));
          if (widthMm != null || gapMm != null) {
            impMetrics.push(EDS.MetricAtom({
              label: '线宽 / 线距',
              displayValue: (widthMm != null ? fmtNum(widthMm, 3) : '—') + ' / ' + (gapMm != null ? fmtNum(gapMm, 3) : '—'),
              unit: 'mm',
              subtext: [
                edsNum(item.dielectric_h_mm) != null ? ('介质厚 ' + fmtNum(item.dielectric_h_mm, 3) + ' mm') : '',
                edsNum(item.er) != null ? ('εr ' + fmtNum(item.er, 2)) : '',
                suggestedW != null ? ('建议线宽 ' + fmtNum(suggestedW, 3) + ' mm') : '',
              ].filter(Boolean).join(' · '),
              scopeLabel: netDisplay,
              conditionsLabel: '',
              provenance: impProv,
            }));
          }
          const skewPs = edsNum(item.delay_skew_ps != null ? item.delay_skew_ps : item.skew_ps);
          const skewMm = edsNum(item.length_skew_mm != null ? item.length_skew_mm : item.skew_mm);
          const maxSkew = edsNum(item.max_skew_ps);
          if (skewPs != null || skewMm != null) {
            const skewOk = skewPs == null || maxSkew == null || Math.abs(skewPs) <= Math.abs(maxSkew) + 1e-9;
            impMetrics.push(EDS.MetricAtom({
              label: '对内偏斜',
              value: skewPs != null ? skewPs : skewMm,
              unit: skewPs != null ? 'ps' : 'mm',
              digits: skewPs != null ? 1 : 3,
              severity: skewOk ? 'pass' : 'fail',
              subtext: [
                skewPs != null && skewMm != null ? ('长度差 ' + fmtNum(skewMm, 3) + ' mm') : '',
                maxSkew != null ? ('限值 ±' + fmtNum(Math.abs(maxSkew), 1) + ' ps') : '',
              ].filter(Boolean).join(' · '),
              scopeLabel: netDisplay,
              conditionsLabel: '',
              provenance: impProv,
            }));
          }
        } else {
          const z0 = edsNum(item.z0_ohm != null ? item.z0_ohm : item.z0);
          const zTarget = edsNum(item.target_z0_ohm != null ? item.target_z0_ohm : (item.target_ohm != null ? item.target_ohm : item.target_z0));
          impMetrics.push(EDS.MetricAtom({
            label: '仿真 / 目标单端阻抗',
            displayValue: (z0 != null ? fmtNum(z0, 1) : '—') + ' / ' + (zTarget != null ? fmtNum(zTarget, 1) : '—'),
            unit: 'Ω',
            severity: passed ? 'pass' : (refOnly ? null : 'fail'),
            subtext: [devStr ? ('偏差 ' + devStr) : '', topoLabel, refLayer ? ('参考层 ' + refLayer) : ''].filter(Boolean).join(' · '),
            scopeLabel: netDisplay,
            conditionsLabel: '',
            provenance: impProv,
          }));
          if (widthMm != null) {
            impMetrics.push(EDS.MetricAtom({
              label: '走线线宽',
              value: widthMm,
              unit: 'mm',
              digits: 3,
              subtext: [
                suggestedW != null ? ('建议线宽 ' + fmtNum(suggestedW, 3) + ' mm') : '',
                edsNum(item.dielectric_h_mm) != null ? ('介质厚 ' + fmtNum(item.dielectric_h_mm, 3) + ' mm') : '',
                edsNum(item.er) != null ? ('εr ' + fmtNum(item.er, 2)) : '',
              ].filter(Boolean).join(' · '),
              scopeLabel: netDisplay,
              conditionsLabel: '',
              provenance: impProv,
            }));
          }
          const lenMm = edsNum(item.length_mm);
          const dlyPs = edsNum(item.delay_ps);
          if (lenMm != null || dlyPs != null) {
            impMetrics.push(EDS.MetricAtom({
              label: '走线长度',
              value: lenMm != null ? lenMm : dlyPs,
              unit: lenMm != null ? 'mm' : 'ps',
              digits: lenMm != null ? 2 : 1,
              subtext: lenMm != null && dlyPs != null ? ('传播时延 ' + fmtNum(dlyPs, 1) + ' ps') : '',
              scopeLabel: netDisplay,
              conditionsLabel: '',
              provenance: impProv,
            }));
          }
        }

        const impNote = item.note || item.explanation || item.description || item.message ||
          (refOnly ? '低速调试/控制信号，50 Ω 仅供参考，通常无需按高速受控阻抗强制改线。' : '');
        const impFix = !refOnly ? (item.fix_suggestion || item.advice || '') : '';
        const impExplainHtml = (impNote || impFix)
          ? EDS.InspectorSection('阻抗说明与改板建议',
              (impNote ? '<div style="color:var(--text-primary);">' + escapeHtml(impNote) + '</div>' : '') +
              (impFix ? '<div class="cell-fix">建议：' + escapeHtml(impFix) + '</div>' : '')
            )
          : '';
        const impActionsHtml = EDS.InspectorSection('对象操作',
          insEntity && typeof InspectableController !== 'undefined' && InspectableController
            ? InspectableController.renderActionButtons(insEntity, {
                previewId: 'btnInsPhyLocate',
                previewLabel: '画布定位',
                edaId: 'btnInsPhyLocateEda',
                alwaysShowEdaButton: true,
                wrapClass: 'eds-ins-actions',
              })
            : ('<div class="eds-ins-actions"><button type="button" class="btn btn-xs" id="btnInsPhyLocate"' +
                (canLocateBoardInEda() ? '' : ' disabled title="读取 EDA 中的同一块 PCB 后可定位"') + '>定位</button></div>')
        );
        const impTechRows = [
          { label: '对象类型', value: isImpDp ? '差分阻抗与对内等长' : '单端受控阻抗' },
          { label: '对象编号', value: sel.id || '' },
          { label: '网络', value: netDisplay },
          { label: '传输结构', value: topoLabel },
          { label: '参考层', value: refLayer },
          { label: '介质厚度', value: edsNum(item.dielectric_h_mm) != null ? (fmtNum(item.dielectric_h_mm, 3) + ' mm') : '' },
          { label: '铜厚', value: edsNum(item.copper_thickness_um) != null ? (fmtNum(item.copper_thickness_um, 1) + ' µm') : '' },
          { label: '介电常数 εr', value: edsNum(item.er) != null ? fmtNum(item.er, 2) : '' },
          { label: '奇/偶模阻抗', value: (edsNum(item.z_odd_ohm) != null && edsNum(item.z_even_ohm) != null)
              ? (fmtNum(item.z_odd_ohm, 1) + ' / ' + fmtNum(item.z_even_ohm, 1) + ' Ω')
              : '' },
          { label: '原始层名', value: item.layer || '' },
          { label: '几何指纹', value: (ctx.provenance && ctx.provenance.geometry_hash) || state.geometryHash || '' },
        ];
        return EDS.InspectorSection('对象概要', impHeadHtml) +
          (impMetrics.length > 0 ? EDS.InspectorSection('指标凭据', impMetrics.join('')) : '') +
          impExplainHtml +
          impActionsHtml +
          EDS.TechDetails('技术详情', impTechRows);
      }

      const prov = buildActiveProvenance('net');
      const itemCat = String(item.category || '').toLowerCase();
      const itemCode = String(item.rule_code || '');
      const isBoardSignalKind = sel.kind === 'split' || sel.kind === 'si' || sel.kind === 'integrity' ||
        itemCat === 'return_path' || itemCat === 'layout' ||
        itemCode.startsWith('LAY_') || itemCode.startsWith('SI_');
      const net = item.net || item.victim || (!isBoardSignalKind ? ctx.freshness.net : '') || '';
      const layer = item.layer ? formatLayerDisplay(item.layer, item.layer_display) : '';
      const insEntity = sel.entity || (typeof InspectableItems !== 'undefined' && InspectableItems
        ? InspectableItems.from(sel.kind || 'item', item, {
            targetId: sel.id,
            net: net || '',
            label: sel.label,
          })
        : null);
      const coord = insEntity && insEntity.hasPoint()
        ? insEntity.coordText(2)
        : ((edsNum(item.x_mm) != null && edsNum(item.y_mm) != null)
            ? '(' + Number(item.x_mm).toFixed(2) + ', ' + Number(item.y_mm).toFixed(2) + ') mm'
            : '—');

      const sev = normalizeSeverity(item.severity_level || item.status, item.severity);
      const verdictLvl = sev === 'error' ? 'fail' : (sev === 'warn' ? 'warn' : 'pass');
      const headHtml =
        '<div style="display:flex;align-items:center;gap:var(--sp-2);flex-wrap:wrap;">' +
          EDS.VerdictBadge(verdictLvl, { label: sev === 'error' ? '严重' : (sev === 'warn' ? '警告' : '通过') }) +
          '<strong style="font-size:var(--fs-section);">' + escapeHtml(sel.label || item.headline || item.title || item.rule || '选中对象') + '</strong>' +
        '</div>' +
        '<dl class="eds-ins-kv">' +
          '<dt>网络</dt><dd class="mono">' + escapeHtml(net || '—') + '</dd>' +
          (layer ? '<dt>铜层</dt><dd>' + escapeHtml(layer) + '</dd>' : '') +
          '<dt>坐标</dt><dd class="mono">' + escapeHtml(coord) + '</dd>' +
        '</dl>';

      const metrics = [];
      if (edsNum(item.drop_mv) != null) {
        metrics.push(EDS.MetricAtom({ metricKey: 'max_drop_mv', termKey: 'ir_drop', label: '局部压降', unit: 'mV', digits: 2, value: item.drop_mv, provenance: prov }));
      }
      if (edsNum(item.current_density_a_mm2) != null) {
        metrics.push(EDS.MetricAtom({ metricKey: 'peak_j_a_per_mm2', termKey: 'j_mag', label: '电流密度', unit: 'A/mm²', digits: 1, value: item.current_density_a_mm2, provenance: prov }));
      }
      if (edsNum(item.current_a) != null) {
        const currentUnit = EDS.currentScale([item.current_a, item.max_current_a]);
        metrics.push(EDS.MetricAtom({
          label: '过孔电流',
          unit: currentUnit.unit,
          digits: 2,
          value: item.current_a * currentUnit.factor,
          subtext: edsNum(item.max_current_a) != null ? ('额定上限 ' + EDS.reading(item.max_current_a * currentUnit.factor) + ' ' + currentUnit.unit) : '',
          provenance: prov,
        }));
      }
      if (edsNum(item.estimated_temp_rise_c) != null) {
        const viaDtVal = Number(item.estimated_temp_rise_c);
        const viaDtDigits = Math.abs(viaDtVal) < 1 ? 2 : 1;
        metrics.push(EDS.MetricAtom({
          metricKey: 'peak_temp_rise_c',
          termKey: 'delta_t',
          label: '单孔绝热估算温升 ΔT',
          unit: 'K',
          kind: 'delta',
          digits: viaDtDigits,
          value: viaDtVal,
          subtext: '孤立单孔绝热保守模型（未计相邻铺铜横向导热散热，常高于总览 2.5D 铜皮场温升）',
          title: '按孤立单过孔绝热保守公式反推的孔壁温升，不含多层铺铜热扩散，物理口径不同于总览「铜皮/走线场最大温升」',
          provenance: prov,
        }));
      }
      if (edsNum(item.length_mm) != null) {
        metrics.push(EDS.MetricAtom({ label: '跨分割长度', unit: 'mm', digits: 2, value: item.length_mm, provenance: buildActiveProvenance('board') }));
      }
      // For power-rail overview findings whose values live in item.metrics or analysis.summary, show full MetricAtoms
      const cat = String(item.category || '').toLowerCase();
      const isPowerFinding = sel.kind === 'finding' && !isBoardSignalKind && cat !== 'layout' &&
        !String(item.rule_code || '').startsWith('LAY_') && !String(item.rule_code || '').startsWith('SI_') &&
        (!item.net || !state.analysis?.summary?.net || item.net === state.analysis.summary.net);
      if (metrics.length === 0 && isPowerFinding && state.analysis && state.analysis.summary) {
        const sum = state.analysis.summary;
        const mObj = (item.metrics && typeof item.metrics === 'object') ? item.metrics : {};
        if (cat === 'thermal') {
          const amb = edsNum(sum.ambient_temp_c) != null ? Number(sum.ambient_temp_c) : 25;
          const tm = edsNum(mObj.peak_temp_c != null ? mObj.peak_temp_c : sum.peak_temp_c);
          const dt = edsNum(mObj.temp_rise_c != null ? mObj.temp_rise_c : sum.peak_temp_rise_c);
          if (tm != null) metrics.push(EDS.MetricAtom({ metricKey: 'peak_temp_c', termKey: 'tmax', label: '最高温度 Tmax', unit: '°C', digits: 1, value: tm, provenance: prov }));
          if (dt != null) metrics.push(EDS.MetricAtom({ metricKey: 'peak_temp_rise_c', termKey: 'delta_t', label: '铜皮/走线场最大温升 ΔT', unit: 'K', kind: 'delta', digits: 2, value: dt, subtext: '2.5D 电热场 · 环境 ' + amb.toFixed(0) + ' °C', provenance: prov }));
        } else {
          const dVal = edsNum(mObj.drop_mv != null ? mObj.drop_mv : sum.max_drop_mv);
          const jVal = edsNum(mObj.current_density_a_mm2 != null ? mObj.current_density_a_mm2 : sum.peak_j_a_per_mm2);
          if (dVal != null) metrics.push(EDS.MetricAtom({ metricKey: 'max_drop_mv', termKey: 'ir_drop', label: '最大压降', unit: 'mV', digits: 2, value: dVal, provenance: prov }));
          if (jVal != null) metrics.push(EDS.MetricAtom({ metricKey: 'peak_j_a_per_mm2', termKey: 'j_mag', label: '峰值电流密度 |J|', unit: 'A/mm²', digits: 1, value: jVal, provenance: prov }));
        }
      }

      const isViaItem = sel.kind === 'via' || cat === 'via' || String(item.rule_code || '') === 'PHY_VIA_LOAD' || edsNum(item.estimated_temp_rise_c) != null;
      const viaScopeExplainHtml = isViaItem
        ? '<div class="cell-sub" style="margin-top:var(--sp-1);">温升口径说明：过孔温升采用单孔孤立绝热保守模型（不计相邻大面积铺铜导热散热），与总览「铜皮/走线场最大温升」（全板 2.5D 电热耦合场）物理范围不同，单孔保守值通常更高。</div>'
        : '';
      const rawExp = item.explanation || item.description || item.message || '';
      const explanation = typeof stripStandardCitations === 'function' ? stripStandardCitations(rawExp) : rawExp;
      const fix = item.fix_suggestion || item.advice || (
        item.recommended_additional_vias > 0 ? ('建议并联 +' + item.recommended_additional_vias + ' 个同规格过孔') : ''
      );

      const isFindingSel = sel.kind === 'finding';
      const explainHtml = isFindingSel
        ? EDS.InspectorSection('问题说明', findingGuidanceHtml(item) + viaScopeExplainHtml)
        : (explanation || fix || viaScopeExplainHtml)
        ? EDS.InspectorSection('物理说明与改板建议',
            (explanation ? '<div style="color:var(--text-primary);">' + escapeHtml(explanation) + '</div>' : '') +
            viaScopeExplainHtml +
            (fix ? '<div class="cell-fix">建议：' + escapeHtml(fix) + '</div>' : '')
          )
        : '';

      const actionsHtml = isFindingSel
        ? EDS.InspectorSection('对象操作', findingActionsHtml(insEntity || item, sel.id))
        : EDS.InspectorSection('对象操作',
            insEntity && typeof InspectableController !== 'undefined' && InspectableController
              ? InspectableController.renderActionButtons(insEntity, {
                  previewId: 'btnInsPhyLocate',
                  previewLabel: '画布定位',
                  edaId: 'btnInsPhyLocateEda',
                  alwaysShowEdaButton: true,
                  wrapClass: 'eds-ins-actions',
                  extraHtml: sel.kind === 'patch'
                    ? '<button type="button" class="btn btn-xs" id="btnInsPhyGoPatches">打开补孔列表</button>'
                    : '',
                })
              : ('<div class="eds-ins-actions">' +
                  '<button type="button" class="btn btn-xs" id="btnInsPhyLocate"' +
                    (canLocateBoardInEda() ? '' : ' disabled title="读取 EDA 中的同一块 PCB 后可定位"') + '>定位</button>' +
                  (sel.kind === 'patch' ? '<button type="button" class="btn btn-xs" id="btnInsPhyGoPatches">打开补孔列表</button>' : '') +
                '</div>')
          );

      const techHtml = EDS.TechDetails('技术详情', [
        { label: '对象类型', value: sel.kind || '' },
        { label: '对象编号', value: sel.id || item.id || item.patch_id || item.via_id || '' },
        { label: '规则', value: item.rule || item.category || '' },
        { label: '原始层名', value: item.layer || '' },
        { label: '几何指纹', value: (ctx.provenance && ctx.provenance.geometry_hash) || state.geometryHash || '' },
        { label: '工况指纹', value: (ctx.provenance && ctx.provenance.conditions_hash) || '' },
      ]);

      return EDS.InspectorSection('对象概要', headHtml) +
        (metrics.length > 0 ? EDS.InspectorSection('指标凭据', metrics.join('')) : '') +
        explainHtml +
        actionsHtml +
        techHtml;
    }

    // Prevent blur -> change -> AppStore.refresh() -> toolbar innerHTML replacement
    // from detaching #btnPhysicsPrimary mid-click, and update dirty-parameter stale UI live.
    let pendingPhysicsPrimaryPress = null;
    function flushPhysicsConditionInputs() {
      for (const id of ['inputVoltage', 'inputCurrent', 'phyAdvAmbientTempC', 'readinessAmbientTempC']) {
        const el = typeof $ === 'function' ? /** @type {HTMLInputElement} */ ($(id)) : null;
        if (el && typeof el.value === 'string') {
          const trimmed = el.value.trim();
          if (el.value !== trimmed) el.value = trimmed;
        }
      }
      if (typeof document !== 'undefined' && document && document.activeElement) {
        const ae = /** @type {HTMLElement} */ (document.activeElement);
        if (ae && (ae.id === 'inputVoltage' || ae.id === 'inputCurrent' || ae.id === 'phyAdvAmbientTempC' || ae.id === 'readinessAmbientTempC') && typeof ae.blur === 'function') {
          ae.blur();
        }
      }
    }

    async function runPhysicsPrimaryAction() {
      if (pendingPhysicsPrimaryPress) {
        pendingPhysicsPrimaryPress.handled = true;
        pendingPhysicsPrimaryPress = null;
      }
      flushPhysicsConditionInputs();
      if (!state.connected) return handleReadCurrentPcb();
      if (hasEda()) {
        let needsRead = !state.boardToken || state.boardDirty ||
          Boolean(state.workspaceError || state.vcs?.editorPending);
        let switchedDoc = false;
        if (!needsRead && typeof readEdaProjectContext === 'function') {
          try {
            const edaCtx = await readEdaProjectContext();
            const loaded = state.loadedBoardIdentity;
            if (edaCtx && edaCtx.hasOpenPcb) {
              if (loaded) {
                const same = typeof sameCanvas === 'function'
                  ? sameCanvas(edaCtx, loaded)
                  : Boolean(edaCtx.documentUuid && edaCtx.documentUuid === loaded.documentUuid &&
                      (edaCtx.projectUuid || '') === (loaded.projectUuid || ''));
                const fallbackSame = !edaCtx.documentUuid && !loaded.documentUuid &&
                  Boolean(edaCtx.boardName && edaCtx.boardName === loaded.boardName);
                if (!same && !fallbackSame) {
                  needsRead = true;
                  switchedDoc = true;
                }
              } else if (state.sample) {
                needsRead = true;
                switchedDoc = true;
              }
            } else if (loaded && edaCtx && edaCtx.probedPcb && !edaCtx.hasOpenPcb) {
              needsRead = true;
            }
          } catch (_e) { /* keep existing board if host context probe fails */ }
        }
        if (needsRead) {
          const wasDirty = Boolean(state.boardDirty);
          const res = await handleReadCurrentPcb({ autoAnalyze: false, forceRefresh: wasDirty });
          if (res && state.boardToken && state.rails && state.rails.length > 0) {
            await handleAnalyze({ forceRefresh: Boolean(wasDirty || switchedDoc) });
          }
        } else {
          await handleAnalyze({ forceRefresh: false });
        }
      } else if (!state.boardToken) {
        if ($('fileInput')) $('fileInput').click();
      } else {
        await handleAnalyze({ forceRefresh: Boolean(state.boardDirty) });
      }
    }

    function refreshPhysicsParamStaleSurfaces() {
      if (typeof state === 'undefined' || !state) return;
      AppStore.patchAnalysis({ paramsEditedSinceSolve: true });
      if (typeof renderKpis === 'function') renderKpis();
      else if (typeof syncPhysicsParamStaleTag === 'function') syncPhysicsParamStaleTag();
      if (state.analysis && !state.analysisRun && state.activeRightTab === 'overview' && typeof renderRightPane === 'function') {
        renderRightPane();
      }
      if (typeof Router !== 'undefined' && Router && typeof Router.current === 'function' &&
          Router.current() === 'physics' && typeof Router.renderInspector === 'function' &&
          (!AppStore || !AppStore.selection)) {
        Router.renderInspector();
      }
    }

    if (typeof document !== 'undefined' && document && typeof document.addEventListener === 'function') {
      const isPrimarySyncTarget = (target) => {
        if (!target || typeof target.closest !== 'function') return null;
        return target.closest('#btnPhysicsPrimary, #btnAnalyze, #btnPhyGuideSync, [data-std-click="btnPhysicsPrimary"]');
      };
      const isToolbarActionButton = (target) => {
        if (!target || typeof target.closest !== 'function') return null;
        return isPrimarySyncTarget(target) ||
          target.closest('#edsWsToolbar button, #edsWsPrimarySlot button, #edsWsSecondary button, #stdActions button, #btnScanRails');
      };
      const isPhysicsParamInput = (el) => {
        if (!el) return false;
        const id = el.id || '';
        if (['inputVoltage', 'inputCurrent', 'phyAdvAmbientTempC', 'dxSelect', 'chkCoupled', 'chkLoopGnd', 'chkRoiZoom', 'selRoiBcMode', 'chkCalibrateVias'].includes(id)) {
          return true;
        }
        return Boolean(typeof el.closest === 'function' && el.closest('.ws-phy-params, #advBar'));
      };
      document.addEventListener('mousedown', (ev) => {
        if (typeof Router !== 'undefined' && Router.current && Router.current() !== 'physics') return;
        if (ev.button != null && ev.button !== 0) return;
        const btn = isToolbarActionButton(ev.target);
        if (!btn || btn.disabled) return;
        const ae = document.activeElement;
        pendingPhysicsPrimaryPress = {
          btn,
          btnId: btn.id || '',
          isPrimary: Boolean(isPrimarySyncTarget(btn)),
          focusedInput: ae && ae !== btn ? ae : null,
          handled: false,
        };
        if (ae && ae !== btn && (ae.tagName === 'INPUT' || ae.tagName === 'SELECT' || ae.tagName === 'TEXTAREA' || isPhysicsParamInput(ae))) {
          // Keep input focused through mousedown->mouseup->click so blur/change cannot replace toolbar buttons mid-click.
          ev.preventDefault();
        }
      }, true);
      document.addEventListener('mouseup', (ev) => {
        const pending = pendingPhysicsPrimaryPress;
        pendingPhysicsPrimaryPress = null;
        if (!pending || pending.handled) return;
        if (ev.button != null && ev.button !== 0) return;
        if (typeof Router !== 'undefined' && Router.current && Router.current() !== 'physics') return;
        // Fallback if an async toolbar refresh detached the pressed button before mouseup
        if (pending.btn && pending.btn.isConnected === false) {
          if (pending.isPrimary) {
            const upTarget = isPrimarySyncTarget(ev.target) ||
              (ev.target instanceof Element && ev.target.closest('#edsWsPrimarySlot'));
            if (upTarget && !state.txRunning && !state.analysisRun && !(state.activeBusyTasks > 0)) {
              pending.handled = true;
              const liveBtn = typeof $ === 'function' ? /** @type {HTMLButtonElement} */ ($('btnPhysicsPrimary')) : null;
              if (liveBtn && !liveBtn.disabled && typeof liveBtn.click === 'function') {
                liveBtn.click();
              } else {
                runPhysicsPrimaryAction();
              }
            }
          } else if (pending.btnId && typeof $ === 'function') {
            const upSecondary = isToolbarActionButton(ev.target) ||
              (ev.target instanceof Element && ev.target.closest('#edsWsToolbar, #edsWsSecondary, #stdActions'));
            const liveSecondary = $(pending.btnId);
            if (upSecondary && liveSecondary && !liveSecondary.disabled && typeof liveSecondary.click === 'function') {
              pending.handled = true;
              flushPhysicsConditionInputs();
              liveSecondary.click();
            }
          }
        }
      }, true);
      document.addEventListener('click', (ev) => {
        if (typeof Router !== 'undefined' && Router.current && Router.current() !== 'physics') return;
        const btn = isToolbarActionButton(ev.target);
        if (!btn || btn.disabled || isPrimarySyncTarget(btn)) return;
        flushPhysicsConditionInputs();
        const ae = /** @type {HTMLElement} */ (document.activeElement);
        if (ae && ae !== btn && isPhysicsParamInput(ae) && typeof ae.blur === 'function') {
          // Commit input focus/change after the secondary toolbar button's click handler finishes
          setTimeout(() => {
            if (document.activeElement === ae) ae.blur();
          }, 0);
        }
      }, true);
      const onParamEvent = (ev) => {
        const t = ev && ev.target;
        if (!t || !isPhysicsParamInput(t)) return;
        const id = t.id || '';
        if (['inputVoltage', 'inputCurrent', 'phyAdvAmbientTempC', 'dxSelect', 'chkCoupled', 'chkLoopGnd', 'chkRoiZoom', 'selRoiBcMode', 'chkCalibrateVias'].includes(id)) {
          refreshPhysicsParamStaleSurfaces();
        }
      };
      document.addEventListener('input', onParamEvent, true);
      document.addEventListener('change', onParamEvent, true);
      document.addEventListener('keydown', (ev) => {
        if (ev.key !== 'Enter' || ev.defaultPrevented) return;
        const t = /** @type {HTMLElement} */ (ev.target);
        if (!t || !['inputVoltage', 'inputCurrent', 'phyAdvAmbientTempC'].includes(t.id || '')) return;
        if (typeof Router !== 'undefined' && Router.current && Router.current() !== 'physics') return;
        if (state.txRunning || state.analysisRun || state.activeBusyTasks > 0) return;
        ev.preventDefault();
        const liveBtn = typeof $ === 'function' ? /** @type {HTMLButtonElement} */ ($('btnPhysicsPrimary')) : null;
        if (liveBtn && !liveBtn.disabled && typeof liveBtn.click === 'function') {
          liveBtn.click();
        } else if (state.boardToken) {
          flushPhysicsConditionInputs();
          handleAnalyze({ forceRefresh: false });
        }
      });
    }

    // Router.refreshActive() replays the same options object. Consume a deep link
    // once so a background refresh cannot start a second solve or undo a later pick.
    let appliedRailLink;
    Router.register('physics', {
      title: '物理预检',
      getSubtitle(ctx) {
        if (!ctx.board.loaded) return '同步当前 PCB 并运行电热与回流预检';
        const net = ctx.freshness.net;
        return net ? ('当前网络 ' + net) : '已加载板卡，点击「同步并检查」';
      },
      getPrimaryAction(ctx) {
        if (state.txRunning) {
          return { label: '应用补孔中…', busy: true };
        }
        if (state.analysisRun) {
          return { id: 'btnPhysicsPrimary', label: analysisProgressLabel(state.analysisRun), busy: true };
        }
        if (state.activeBusyTasks > 0) {
          return { label: '同步中…', busy: true };
        }
        const disabledNoRails = Boolean(ctx.board.loaded && !state.boardDirty && (!state.rails || state.rails.length === 0));
        return {
          id: 'btnPhysicsPrimary',
          label: '同步并检查',
          disabled: disabledNoRails,
          disabledReason: '当前工程未识别到可分析电源网络',
          title: hasEda()
            ? '自动同步当前嘉立创 EDA 打开的 PCB 并运行电热预检'
            : (ctx.board.loaded ? '使用当前参数运行电热预检' : '选择本地 .epro2 / .epcb2 / .epru / .eprj3 / .kicad_pcb 文件'),
          onClick: runPhysicsPrimaryAction,
        };
      },
      renderSecondaryActions(slot) {
        const guide = document.createElement('button');
        guide.type = 'button';
        guide.id = 'btnPhysicsGuide';
        guide.className = 'btn btn-xs';
        guide.textContent = '快速引导';
        guide.addEventListener('click', () => showPhysicsGuide(true));
        slot.appendChild(guide);

        const btnPinout = document.createElement('button');
        btnPinout.type = 'button';
        btnPinout.id = 'btnExportPinout';
        btnPinout.className = 'btn btn-xs';
        btnPinout.textContent = '导出引脚表';
        btnPinout.title = '导出当前工程原理图/板级器件引脚连接表 (CSV)';
        btnPinout.disabled = !state.boardToken && !hasEda();
        btnPinout.addEventListener('click', () => {
          if (typeof openPinoutPreview === 'function') openPinoutPreview();
          else if (typeof exportProjectPinout === 'function') exportProjectPinout('csv');
        });
        slot.appendChild(btnPinout);

        const btnFile = document.createElement('button');
        btnFile.type = 'button';
        btnFile.id = 'btnLocalFile';
        btnFile.className = 'btn btn-xs';
        btnFile.textContent = '打开文件…';
        btnFile.title = '从电脑选择 .epro2 / .epcb2 / .epru / .eprj3 / .kicad_pcb 工程文件';
        btnFile.disabled = Boolean(state.txRunning);
        btnFile.addEventListener('click', () => {
          if ($('fileInput')) $('fileInput').click();
        });
        slot.appendChild(btnFile);

        if (state.analysisRun) {
          const cancel = document.createElement('button');
          cancel.type = 'button';
          cancel.className = 'btn btn-xs';
          cancel.setAttribute('data-ep-track', 'progressive_cancel');
          cancel.textContent = '取消';
          cancel.addEventListener('click', cancelAnalysis);
          slot.appendChild(cancel);
        }
      },
      getBadge() {
        if (!state.analysis) return null;
        const netName = (state.analysis.summary && state.analysis.summary.net) || ($('railSelect') && $('railSelect').value) || '';
        const findings = Array.isArray(state.analysis.findings)
          ? state.analysis.findings
          : buildFallbackFindings(state.analysis, netName);
        const errCnt = findings.filter((f) => normalizeSeverity(f.severity_level) === 'error').length;
        const warnCnt = findings.filter((f) => normalizeSeverity(f.severity_level) === 'warn').length;
        if (errCnt > 0) return { text: String(errCnt), level: 'fail' };
        if (warnCnt > 0) return { text: String(warnCnt), level: 'warn' };
        if (state.analysisProgress) return null;
        return { text: '✓', level: 'pass', symbolic: true, ariaLabel: '通过' };
      },
      render(panel, ctx, opts) {
        if (opts && opts.tab) {
          switchRightTab(opts.tab);
        }
        if (opts?.net && opts !== appliedRailLink && $('railSelect')) {
          const sel = $('railSelect');
          const match = Array.from(sel.options).find((o) => o.value === opts.net);
          if (match) appliedRailLink = opts;
          if (match && typeof selectPhysicsRail === 'function') {
            selectPhysicsRail(opts.net);
          } else if (match && sel.value !== opts.net) {
            AppStore.patchAnalysis({ userPickedLayerNet: null }, { silent: true });
            sel.value = opts.net;
            syncRailInputs();
            handleAnalyze({ forceRefresh: false });
          }
        }
        scheduleHeatmapRender();
      },
      renderInspector: renderPhysicsInspector,
      bindInspector(body, sel, ctx) {
        if (typeof PhysicsPanel !== 'undefined' && PhysicsPanel.standard() && sel?.item) {
          const preview = body.querySelector('[data-std-preview]');
          if (preview) preview.onclick = () => openSelectedRepairs(findingPatches(sel.item, true), true);
        }
        if (sel && sel.item) {
          const bItem = sel.item;
          const bIsImpDp = sel.kind === 'impedance_dp' || bItem._imp_kind === 'dp' ||
            bItem.z_diff_ohm != null || bItem.zdiff_ohm != null || bItem.z_diff != null ||
            Boolean(bItem.pair_name || (bItem.pos_net && bItem.neg_net));
          const bIsImpSe = !bIsImpDp && (
            sel.kind === 'impedance_se' || bItem._imp_kind === 'se' ||
            bItem.z0_ohm != null || bItem.z0 != null || bItem.target_z0_ohm != null
          );
          const bCat = String(bItem.category || '').toLowerCase();
          const bCode = String(bItem.rule_code || '');
          const bIsBoardSignal = sel.kind === 'split' || sel.kind === 'si' || sel.kind === 'integrity' ||
            bCat === 'return_path' || bCat === 'layout' ||
            bCode.startsWith('LAY_') || bCode.startsWith('SI_');
          const resolvedBindNet = bIsImpDp
            ? (bItem.pos_net || bItem.neg_net || '')
            : ((bIsImpSe || bIsBoardSignal)
                ? (bItem.net || bItem.victim || '')
                : (bItem.net || (ctx && ctx.freshness && ctx.freshness.net) || ''));
          const resolvedBindNetList = bIsImpDp
            ? [bItem.pos_net, bItem.neg_net].filter(Boolean)
            : (bIsImpSe && bItem.net ? [bItem.net] : undefined);
          const insEntity = sel.entity || (typeof InspectableItems !== 'undefined' && InspectableItems
            ? InspectableItems.from(sel.kind || 'item', bItem, {
                targetId: sel.id,
                net: resolvedBindNet,
                netList: resolvedBindNetList,
                label: sel.label,
              })
            : null);
          if (sel.kind === 'finding') {
            bindFindingActions(body, insEntity || bItem, sel.id);
          } else if (insEntity && typeof InspectableController !== 'undefined' && InspectableController) {
            InspectableController.bindActionContainer(body, insEntity);
          } else {
            const btnLoc = body.querySelector('#btnInsPhyLocate');
            if (btnLoc) {
              btnLoc.addEventListener('click', () => {
                locateTarget(bItem, {
                  mode: 'internal',
                  net: resolvedBindNet,
                  targetId: sel.id,
                  label: sel.label,
                });
              });
            }
          }
        }
        const btnPatch = body.querySelector('#btnInsPhyGoPatches');
        if (btnPatch) {
          btnPatch.addEventListener('click', () => switchRightTab('patches'));
        }
      },
    });

    if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
      EpConfigBus.registerHandler('physics', {
        domains: ['design_rules', 'layout_limits', 'power_intent', 'si_study', 'manifest'],
        onInvalidate: (ev) => {
          const domains = Array.isArray(ev && ev.domains) ? ev.domains : [];
          const manifestOnly = domains.length > 0 && domains.every((d) => d === 'manifest');
          if (manifestOnly) {
            if (typeof renderRightPane === 'function') renderRightPane();
            if (typeof ThermalStudy !== 'undefined' && ThermalStudy && typeof ThermalStudy.sync === 'function') {
              ThermalStudy.sync();
            }
            return;
          }
          AppStore.patchUi({ rulesDirty: true });
          if (typeof invalidateStitchPreview === 'function') invalidateStitchPreview('规则已更改，请重新规划。');
          if (typeof invalidateBoardClientCache === 'function') {
            invalidateBoardClientCache(state.geometryHash || state.boardToken);
          }
          if (state.railScanReport && Array.isArray(state.railScanReport.rails)) {
            if (typeof sortAndRankRailScanRows === 'function') sortAndRankRailScanRows(state.railScanReport.rails);
            if (typeof updateRailsTabBadge === 'function') updateRailsTabBadge();
            if (state.activeRightTab === 'rails' && typeof renderRightPane === 'function') renderRightPane();
          }
        },
        onReload: async (ev) => {
          const domains = Array.isArray(ev && ev.domains) ? ev.domains : [];
          const manifestOnly = domains.length > 0 && domains.every((d) => d === 'manifest');
          if (manifestOnly) {
            if (typeof renderRightPane === 'function') renderRightPane();
            if (typeof ThermalStudy !== 'undefined' && ThermalStudy && typeof ThermalStudy.sync === 'function') {
              ThermalStudy.sync();
            }
            return;
          }
          if (state.railScanReport && Array.isArray(state.railScanReport.rails)) {
            if (typeof sortAndRankRailScanRows === 'function') sortAndRankRailScanRows(state.railScanReport.rails);
            if (typeof updateRailsTabBadge === 'function') updateRailsTabBadge();
            if (state.activeRightTab === 'rails' && typeof renderRightPane === 'function') renderRightPane();
          }
          if (!state.boardToken || state.txRunning || state.analysisRun) return;
          if ($('railSelect') && $('railSelect').value && typeof handleAnalyze === 'function') {
            await handleAnalyze({ forceRefresh: true });
          } else if (typeof renderRightPane === 'function') {
            renderRightPane();
          }
        },
      });
    }
  })();
