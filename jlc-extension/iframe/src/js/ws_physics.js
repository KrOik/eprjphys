  // ===== Physics Workspace (Hero Heatmap + MetricAtoms + Issue Sub-Nav + Inspector) =====
  // One short tour per user. A skipped automatic attempt must never block manual replay.
  const showPhysicsGuide = (() => {
    const steps = [
      { target: '#railQuickBar', title: '选电源网络', body: '点一路电源，自动计算压降。' },
      { target: '#layerTabs', title: '看主铜层', body: '“主”标出主铜层，圆点表示该层也有铜。' },
      { target: '.ws-phy-hero', title: '定位热点', body: '双击热点，回到 EDA 查看位置。' },
    ];
    let shown = false;
    const attempted = new WeakSet();
    return (manual = false) => {
      if (typeof PhysicsPanel !== 'undefined' && PhysicsPanel.standard()) {
        if (!manual) return;
        steps[0].target = state.boardToken ? '#railSelect' : '#phyCanvasGuideOverlay';
      } else steps[0].target = '#railQuickBar';
      const guide = typeof EDS !== 'undefined' && EDS?.SpotlightGuide;
      if (!manual) {
        if (shown || !state.analysis || attempted.has(state.analysis) || Router.current() !== 'physics') return;
        if (document.querySelector('dialog[open], .eds-drawer-backdrop.show, .eds-drawer-backdrop.open, #stitchDrawer.show, #advBar.show, #intentDrawer.show')) return;
        attempted.add(state.analysis);
        if (guide?.maybeAutoStart) {
          shown = guide.maybeAutoStart('physics_v1', steps) !== false;
          return;
        }
      } else if (guide?.start && guide.start('physics_v1', steps) !== false) {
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
            description: '点击右上角「同步并检查」后，点击热图或下方问题列表中的任意条目，在此查看详细指标凭据与改板建议。',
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

        return EDS.InspectorSection('当前网络摘要', [
          EDS.MetricAtom({ metricKey: 'max_drop_mv', termKey: 'ir_drop', label: '最大压降', unit: 'mV', digits: 1, value: s.max_drop_mv, provenance: prov }),
          EDS.MetricAtom({ metricKey: 'peak_j_a_per_mm2', termKey: 'j_mag', label: '峰值电流密度 |J|', unit: 'A/mm²', digits: 1, value: s.peak_j_a_per_mm2, provenance: prov }),
          EDS.MetricAtom({ metricKey: 'peak_temp_c', termKey: 'tmax', label: '最高温度 Tmax', unit: '°C', digits: 1, value: tmax, missingReason: '未开启温升评估', provenance: prov }),
          EDS.MetricAtom({ metricKey: 'peak_temp_rise_c', termKey: 'delta_t', label: '最大温升 ΔT', unit: 'K', kind: 'delta', digits: 1, value: dt, subtext: '环境 ' + amb.toFixed(0) + ' °C', missingReason: '未开启温升评估', provenance: prov }),
        ].join('')) +
        multiscaleHtml +
        EDS.EmptyState({
          title: '选择一个具体问题',
          description: '点击列表中的压降热点、过载过孔、跨分割或补孔建议以查看定位坐标与改板建议。',
        }) +
        EDS.TechDetails('技术详情', techRows);
      }

      const item = sel.item;
      const prov = buildActiveProvenance('net');
      const net = item.net || ctx.freshness.net || '';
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
        metrics.push(EDS.MetricAtom({ metricKey: 'peak_temp_rise_c', termKey: 'delta_t', label: '估算温升 ΔT', unit: 'K', kind: 'delta', digits: 1, value: item.estimated_temp_rise_c, provenance: prov }));
      }
      if (edsNum(item.length_mm) != null) {
        metrics.push(EDS.MetricAtom({ label: '跨分割长度', unit: 'mm', digits: 2, value: item.length_mm, provenance: buildActiveProvenance('board') }));
      }
      // For overview findings whose values live in item.metrics or analysis.summary, still show full MetricAtoms
      if (metrics.length === 0 && state.analysis && state.analysis.summary) {
        const sum = state.analysis.summary;
        const cat = String(item.category || '').toLowerCase();
        const mObj = (item.metrics && typeof item.metrics === 'object') ? item.metrics : {};
        if (cat === 'thermal') {
          const amb = edsNum(sum.ambient_temp_c) != null ? Number(sum.ambient_temp_c) : 25;
          const tm = edsNum(mObj.peak_temp_c != null ? mObj.peak_temp_c : sum.peak_temp_c);
          const dt = edsNum(mObj.temp_rise_c != null ? mObj.temp_rise_c : sum.peak_temp_rise_c);
          if (tm != null) metrics.push(EDS.MetricAtom({ metricKey: 'peak_temp_c', termKey: 'tmax', label: '最高温度 Tmax', unit: '°C', digits: 1, value: tm, provenance: prov }));
          if (dt != null) metrics.push(EDS.MetricAtom({ metricKey: 'peak_temp_rise_c', termKey: 'delta_t', label: '最大温升 ΔT', unit: 'K', kind: 'delta', digits: 1, value: dt, subtext: '环境 ' + amb.toFixed(0) + ' °C', provenance: prov }));
        } else {
          const dVal = edsNum(mObj.drop_mv != null ? mObj.drop_mv : sum.max_drop_mv);
          const jVal = edsNum(mObj.current_density_a_mm2 != null ? mObj.current_density_a_mm2 : sum.peak_j_a_per_mm2);
          if (dVal != null) metrics.push(EDS.MetricAtom({ metricKey: 'max_drop_mv', termKey: 'ir_drop', label: '最大压降', unit: 'mV', digits: 2, value: dVal, provenance: prov }));
          if (jVal != null) metrics.push(EDS.MetricAtom({ metricKey: 'peak_j_a_per_mm2', termKey: 'j_mag', label: '峰值电流密度 |J|', unit: 'A/mm²', digits: 1, value: jVal, provenance: prov }));
        }
      }

      const explanation = item.explanation || item.description || item.message || '';
      const fix = item.fix_suggestion || item.advice || (
        item.recommended_additional_vias > 0 ? ('建议并联 +' + item.recommended_additional_vias + ' 个同规格过孔') : ''
      );

      const isFindingSel = sel.kind === 'finding';
      const explainHtml = isFindingSel
        ? EDS.InspectorSection('问题说明', findingGuidanceHtml(item))
        : (explanation || fix)
        ? EDS.InspectorSection('物理说明与改板建议',
            (explanation ? '<div style="color:var(--text-primary);">' + escapeHtml(explanation) + '</div>' : '') +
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
            : (ctx.board.loaded ? '使用当前参数运行电热预检' : '选择本地 .epro2 / .epcb2 / .epru / .eprj3 文件'),
          onClick: async () => {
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
          },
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
        btnFile.title = '从电脑选择 .epro2 / .epcb2 / .epru / .eprj3 工程文件';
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
        return { text: '✓', level: 'pass' };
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
            state.userPickedLayerNet = null;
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
          const insEntity = sel.entity || (typeof InspectableItems !== 'undefined' && InspectableItems
            ? InspectableItems.from(sel.kind || 'item', sel.item, {
                targetId: sel.id,
                net: sel.item.net || ctx.freshness.net || '',
                label: sel.label,
              })
            : null);
          if (sel.kind === 'finding') {
            bindFindingActions(body, insEntity || sel.item, sel.id);
          } else if (insEntity && typeof InspectableController !== 'undefined' && InspectableController) {
            InspectableController.bindActionContainer(body, insEntity);
          } else {
            const btnLoc = body.querySelector('#btnInsPhyLocate');
            if (btnLoc) {
              btnLoc.addEventListener('click', () => {
                locateTarget(sel.item, {
                  mode: 'internal',
                  net: sel.item.net || ctx.freshness.net || '',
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
        domains: ['design_rules', 'layout_limits', 'power_intent', 'si_study'],
        onInvalidate: () => {
          state.rulesDirty = true;
          if (typeof invalidateStitchPreview === 'function') invalidateStitchPreview('规则已更改，请重新规划。');
          if (typeof invalidateBoardClientCache === 'function') {
            invalidateBoardClientCache(state.geometryHash || state.boardToken);
          }
        },
        onReload: async () => {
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
