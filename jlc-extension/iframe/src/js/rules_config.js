  // ===== JLC EDA Pro Style Design Rules Configuration (设计规则) =====
  const DESIGN_RULES_STORAGE_KEY = 'eprjphys_design_rules_v1';

  const DEFAULT_DESIGN_RULES = {
    preset: 'standard_1oz',
    unit: 'mm',
    activeProfileName: 'copperThickness1oz',
    topologyStyle: TopologyStyles.normalize(),
    // 1. 物理阈值：压降与电流密度
    dropWarnPct: 3.0,
    dropErrorPct: 5.0,
    jWarnAMm2: 65.0,
    jErrorAMm2: 120.0,
    // 2. 过孔载流与电热
    viaTargetTempRiseC: 10.0,
    viaWarnUtilPct: 80.0,
    viaErrorUtilPct: 100.0,
    ambientTempC: 25.0,
    minThermalViaRiseC: 5.0,
    // 3. 高速与回流
    seTargetZ0Ohm: 50.0,
    dpTargetZdiffOhm: 90.0,
    impedanceTolPct: 10.0,
    maxSkewPs: 15.0,
    // 4. 缝合过孔与净空 (stored canonically in mm)
    stitchViaDrillMm: 0.25,
    stitchViaPadMm: 0.50,
    currentViaDrillMm: 0.30,
    currentViaPadMm: 0.60,
    clearanceMm: 0.15,
    antipadClearanceMm: 0.20,
    boardEdgeClearanceMm: 0.25,
    minTraceWidthMm: 0.158,
    defaultTraceWidthMm: 0.254,
    maxTraceWidthMm: 3.0,
  };

  const DESIGN_RULE_PRESETS = {
    standard_1oz: Object.assign({}, DEFAULT_DESIGN_RULES, {
      preset: 'standard_1oz',
      activeProfileName: 'copperThickness1oz',
    }),
    high_current_2oz: Object.assign({}, DEFAULT_DESIGN_RULES, {
      preset: 'high_current_2oz',
      activeProfileName: 'copperThickness2oz',
      dropWarnPct: 2.0,
      dropErrorPct: 4.0,
      jWarnAMm2: 45.0,
      jErrorAMm2: 90.0,
      currentViaDrillMm: 0.35,
      currentViaPadMm: 0.70,
      clearanceMm: 0.20,
      maxTraceWidthMm: 5.0,
    }),
    high_speed_strict: Object.assign({}, DEFAULT_DESIGN_RULES, {
      preset: 'high_speed_strict',
      activeProfileName: 'highSpeedStrict',
      seTargetZ0Ohm: 50.0,
      dpTargetZdiffOhm: 90.0,
      impedanceTolPct: 7.0,
      maxSkewPs: 8.0,
      stitchViaDrillMm: 0.20,
      stitchViaPadMm: 0.45,
      antipadClearanceMm: 0.25,
    }),
  };

  function loadStoredDesignRules() {
    try {
      const raw = window.localStorage && window.localStorage.getItem(DESIGN_RULES_STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object') {
          return copyDesignRules(parsed);
        }
      }
    } catch (_e) {
      // Ignore storage errors
    }
    return copyDesignRules(DEFAULT_DESIGN_RULES);
  }

  function copyDesignRules(source) {
    return { ...DEFAULT_DESIGN_RULES,...source,topologyStyle:TopologyStyles.normalize(source.topologyStyle) };
  }

  // Copper presets and display profiles share storage, but are independent choices.
  function changePhysicalPreset(preset) {
    draftDesignRules = { ...preset,unit:draftDesignRules.unit,topologyStyle:draftDesignRules.topologyStyle };
    $('rulesPresetSelect').value = preset.preset;
  }

  function saveStoredDesignRules(rules) {
    try {
      if (window.localStorage) {
        window.localStorage.setItem(DESIGN_RULES_STORAGE_KEY, JSON.stringify(rules));
      }
    } catch (_e) {
      // Ignore storage errors
    }
  }

  let activeDesignRules = loadStoredDesignRules();
  let draftDesignRules = copyDesignRules(activeDesignRules);
  let rulesModalTopTab = 'manage';
  let rulesModalSelectedNode = 'dc_ir';

  function getActiveDesignRules() {
    return activeDesignRules;
  }

  function buildRuleOverridesPayload() {
    const r = activeDesignRules;
    return {
      drop_warn_pct: Number(r.dropWarnPct),
      drop_error_pct: Number(r.dropErrorPct),
      j_warn_a_mm2: Number(r.jWarnAMm2),
      j_error_a_mm2: Number(r.jErrorAMm2),
      via_target_temp_rise_c: Number(r.viaTargetTempRiseC),
      ambient_temp_c: Number(r.ambientTempC),
      min_thermal_via_rise_c: Number(r.minThermalViaRiseC),
      stitch_via_drill_mm: Number(r.stitchViaDrillMm),
      stitch_via_pad_mm: Number(r.stitchViaPadMm),
      current_via_drill_mm: Number(r.currentViaDrillMm),
      current_via_pad_mm: Number(r.currentViaPadMm),
      clearance_mm: Number(r.clearanceMm),
      antipad_clearance_mm: Number(r.antipadClearanceMm),
      board_edge_clearance_mm: Number(r.boardEdgeClearanceMm),
      min_trace_width_mm: Number(r.minTraceWidthMm),
      max_trace_width_mm: Number(r.maxTraceWidthMm),
    };
  }

  const RULES_TREE_GROUPS = [
    {
      id: 'grp_topology', label: '板级拓扑',
      subs: [{ id:'sub_display',label:'显示颜色与线型',items:[
        { id:'topo_cards',label:'器件与角标',tab:'topology' },
        { id:'topo_lines',label:'通路与线束',tab:'topology' },
      ] }],
    },
    {
      id: 'grp_phys',
      label: '物理',
      subs: [
        {
          id: 'sub_dc',
          label: '导线与压降',
          items: [
            { id: 'dc_ir', label: 'copperThickness1oz', isDefault: true, tab: 'power' },
            { id: 'dc_ir_2oz', label: 'copperThickness2oz', isDefault: false, tab: 'power', presetKey: 'high_current_2oz' },
          ],
        },
        {
          id: 'sub_thermal',
          label: '过孔载流与温升',
          items: [
            { id: 'via_thermal', label: 'viaThermalStandard', isDefault: true, tab: 'power' },
          ],
        },
      ],
    },
    {
      id: 'grp_si',
      label: '高速与回流',
      subs: [
        {
          id: 'sub_imp',
          label: '阻抗与差分对',
          items: [
            { id: 'impedance', label: 'differentialPair', isDefault: true, tab: 'signal' },
          ],
        },
      ],
    },
    {
      id: 'grp_clearance',
      label: '间距与缝合孔',
      subs: [
        {
          id: 'sub_via_size',
          label: '过孔尺寸',
          items: [
            { id: 'via_size', label: 'viaSize', isDefault: true, tab: 'via' },
          ],
        },
        {
          id: 'sub_clear',
          label: '安全间距',
          items: [
            { id: 'clearance', label: 'safeClearance1', isDefault: true, tab: 'via' },
          ],
        },
      ],
    },
  ];

  function toDisplayDim(mmVal, unit) {
    const v = Number(mmVal);
    if (!Number.isFinite(v)) return '';
    return unit === 'mil' ? (v * MIL_PER_MM).toFixed(2) : v.toFixed(3);
  }

  function fromDisplayDim(rawVal, unit) {
    const v = parseFloat(rawVal);
    if (!Number.isFinite(v) || v <= 0) return null;
    return unit === 'mil' ? (v / MIL_PER_MM) : v;
  }

  function renderRulesTree() {
    const tree = $('rulesTreePane');
    if (!tree) return;
    const html = RULES_TREE_GROUPS.map((grp) => {
      const subsHtml = grp.subs.map((sub) => {
        const filteredItems = rulesModalTopTab === 'manage'
          ? sub.items
          : sub.items.filter((it) => it.tab === rulesModalTopTab);
        if (filteredItems.length === 0) return '';
        const itemsHtml = filteredItems.map((it) => {
          const act = rulesModalSelectedNode === it.id ? ' active' : '';
          const defTag = it.isDefault ? '<span class="jlc-tree-default-tag">[默认]</span>' : '';
          return '<button type="button" class="jlc-tree-item' + act + '" data-rule-node="' + it.id + '"' +
            (it.presetKey ? (' data-rule-preset="' + it.presetKey + '"') : '') + '>' +
            '<span>' + escapeHtml(it.label) + '</span>' + defTag + '</button>';
        }).join('');
        return '<div class="jlc-tree-sub-hdr"><span>▾ ' + escapeHtml(sub.label) + '</span></div>' + itemsHtml;
      }).join('');
      if (!subsHtml) return '';
      return '<div class="jlc-tree-group"><div class="jlc-tree-group-hdr">▾ ' + escapeHtml(grp.label) + '</div>' + subsHtml + '</div>';
    }).join('');
    tree.innerHTML = html;

    tree.querySelectorAll('.jlc-tree-item').forEach((btn) => {
      btn.addEventListener('click', () => {
        const nodeId = btn.getAttribute('data-rule-node');
        const presetKey = btn.getAttribute('data-rule-preset');
        rulesModalSelectedNode = nodeId;
        if (presetKey && DESIGN_RULE_PRESETS[presetKey]) {
          changePhysicalPreset(DESIGN_RULE_PRESETS[presetKey]);
        }
        renderRulesTree();
        renderRulesEditor();
      });
    });
  }

  function renderRulesEditor() {
    const pane = $('rulesEditorPane');
    if (!pane) return;
    const d = draftDesignRules;
    const styling = rulesModalSelectedNode==='topo_cards' || rulesModalSelectedNode==='topo_lines';
    $('rulesStyleNote').hidden = $('rulesStyleProfile').hidden = !styling;
    $('rulesPhysicalNote').hidden = $('rulesPresetSelect').hidden = styling;
    $('btnRulesResetDefault').textContent = styling ? '恢复默认样式' : '恢复默认';
    TopologyStyles.preview(d.topologyStyle);
    if (styling) {
      renderTopologyEditor(pane,d.topologyStyle,rulesModalSelectedNode==='topo_lines');
      return;
    }
    const u = d.unit || 'mm';
    const dimUnit = u === 'mil' ? 'mil' : 'mm';

    let secTitle = '直流压降与电流密度判定线';
    let tableHtml = '';
    let noteText = '';

    if (rulesModalSelectedNode === 'dc_ir' || rulesModalSelectedNode === 'dc_ir_2oz') {
      secTitle = '线宽范围与直流压降 / 电流密度';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>线宽规则 (所有铜层)</th><th>最小</th><th>默认</th><th>最大</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>导线宽度</td>' +
          '<td><input type="number" step="0.02" min="0.08" class="jlc-rules-cell-input" data-rdim="minTraceWidthMm" value="' + toDisplayDim(d.minTraceWidthMm, u) + '" /></td>' +
          '<td><input type="number" step="0.02" min="0.10" class="jlc-rules-cell-input" data-rdim="defaultTraceWidthMm" value="' + toDisplayDim(d.defaultTraceWidthMm, u) + '" /></td>' +
          '<td><input type="number" step="0.1" min="0.2" class="jlc-rules-cell-input" data-rdim="maxTraceWidthMm" value="' + toDisplayDim(d.maxTraceWidthMm, u) + '" /></td>' +
          '<td class="mono">' + dimUnit + '</td></tr>' +
        '</tbody></table>' +
        '<div class="jlc-rules-sec-title">直流压降与电流密度判定线</div>' +
        '<table class="jlc-rules-table"><thead><tr><th>检查项</th><th>警告阈值</th><th>严重阈值</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>电源压降占比 (ΔV / Vdd)</td>' +
          '<td><input type="number" step="0.5" min="0.5" class="jlc-rules-cell-input" data-rkey="dropWarnPct" value="' + Number(d.dropWarnPct).toFixed(1) + '" /></td>' +
          '<td><input type="number" step="0.5" min="1.0" class="jlc-rules-cell-input" data-rkey="dropErrorPct" value="' + Number(d.dropErrorPct).toFixed(1) + '" /></td>' +
          '<td class="mono">%</td></tr>' +
        '<tr><td>铜皮电流密度 (|J|)</td>' +
          '<td><input type="number" step="5" min="10" class="jlc-rules-cell-input" data-rkey="jWarnAMm2" value="' + Number(d.jWarnAMm2).toFixed(0) + '" /></td>' +
          '<td><input type="number" step="5" min="20" class="jlc-rules-cell-input" data-rkey="jErrorAMm2" value="' + Number(d.jErrorAMm2).toFixed(0) + '" /></td>' +
          '<td class="mono">A/mm²</td></tr>' +
        '</tbody></table>';
      noteText = '加宽走线建议会严格限制在 [最小, 最大] 线宽及 DRC 安全间距、板边净空范围内；参考 IPC-2152 1 oz 铜厚：65 A/mm² 约对应 10–15 °C 温升。';
    } else if (rulesModalSelectedNode === 'via_thermal') {
      secTitle = '过孔载流与电热耦合';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>参数项</th><th>默认 / 阈值</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>过孔允许温升预算 (ΔT)</td>' +
          '<td><input type="number" step="1" min="5" class="jlc-rules-cell-input" data-rkey="viaTargetTempRiseC" value="' + Number(d.viaTargetTempRiseC).toFixed(1) + '" /></td>' +
          '<td class="mono">°C</td></tr>' +
        '<tr><td>过孔负载率警告线</td>' +
          '<td><input type="number" step="5" min="30" class="jlc-rules-cell-input" data-rkey="viaWarnUtilPct" value="' + Number(d.viaWarnUtilPct).toFixed(0) + '" /></td>' +
          '<td class="mono">%</td></tr>' +
        '<tr><td>环境温度 (Ambient)</td>' +
          '<td><input type="number" step="5" min="0" class="jlc-rules-cell-input" data-rkey="ambientTempC" value="' + Number(d.ambientTempC).toFixed(0) + '" /></td>' +
          '<td class="mono">°C</td></tr>' +
        '<tr><td>触发散热过孔建议的最小温升</td>' +
          '<td><input type="number" step="1" min="1" class="jlc-rules-cell-input" data-rkey="minThermalViaRiseC" value="' + Number(d.minThermalViaRiseC).toFixed(1) + '" /></td>' +
          '<td class="mono">°C</td></tr>' +
        '</tbody></table>';
      noteText = '当板卡估算温升低于「最小温升」时，不自动推荐无意义的散热过孔。';
    } else if (rulesModalSelectedNode === 'impedance') {
      secTitle = '单端与差分阻抗规则';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>检查项</th><th>目标值</th><th>允许公差 / 上限</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>单端特征阻抗 (Z0)</td>' +
          '<td><input type="number" step="1" min="20" class="jlc-rules-cell-input" data-rkey="seTargetZ0Ohm" value="' + Number(d.seTargetZ0Ohm).toFixed(1) + '" /></td>' +
          '<td><input type="number" step="1" min="2" class="jlc-rules-cell-input" data-rkey="impedanceTolPct" value="' + Number(d.impedanceTolPct).toFixed(1) + '" /> %</td>' +
          '<td class="mono">Ω</td></tr>' +
        '<tr><td>差分阻抗 (Zdiff)</td>' +
          '<td><input type="number" step="5" min="50" class="jlc-rules-cell-input" data-rkey="dpTargetZdiffOhm" value="' + Number(d.dpTargetZdiffOhm).toFixed(1) + '" /></td>' +
          '<td><input type="number" step="1" min="1" class="jlc-rules-cell-input" data-rkey="maxSkewPs" value="' + Number(d.maxSkewPs).toFixed(1) + '" /> ps</td>' +
          '<td class="mono">Ω / ps</td></tr>' +
        '</tbody></table>';
      noteText = 'USB 差分对目标通常为 90 Ω，以太网/PCIe/HDMI 为 100 Ω；低速控制/调试线仅作参考。';
    } else if (rulesModalSelectedNode === 'via_size') {
      secTitle = '缝合与并联过孔尺寸';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>过孔类型</th><th>钻孔直径</th><th>焊盘外径</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>地回流缝合过孔</td>' +
          '<td><input type="number" step="0.05" min="0.15" class="jlc-rules-cell-input" data-rdim="stitchViaDrillMm" value="' + toDisplayDim(d.stitchViaDrillMm, u) + '" /></td>' +
          '<td><input type="number" step="0.05" min="0.30" class="jlc-rules-cell-input" data-rdim="stitchViaPadMm" value="' + toDisplayDim(d.stitchViaPadMm, u) + '" /></td>' +
          '<td class="mono">' + dimUnit + '</td></tr>' +
        '<tr><td>电源并联载流过孔</td>' +
          '<td><input type="number" step="0.05" min="0.15" class="jlc-rules-cell-input" data-rdim="currentViaDrillMm" value="' + toDisplayDim(d.currentViaDrillMm, u) + '" /></td>' +
          '<td><input type="number" step="0.05" min="0.30" class="jlc-rules-cell-input" data-rdim="currentViaPadMm" value="' + toDisplayDim(d.currentViaPadMm, u) + '" /></td>' +
          '<td class="mono">' + dimUnit + '</td></tr>' +
        '</tbody></table>';
      noteText = '自动生成的缝合过孔与并联过孔均会严格遵循此尺寸并在放置前进行 DRC 净空校验。';
    } else {
      secTitle = '安全间距与反焊盘净空';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>净空项</th><th>最小安全距离</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>外层铜皮 / 走线安全间距</td>' +
          '<td><input type="number" step="0.02" min="0.08" class="jlc-rules-cell-input" data-rdim="clearanceMm" value="' + toDisplayDim(d.clearanceMm, u) + '" /></td>' +
          '<td class="mono">' + dimUnit + '</td></tr>' +
        '<tr><td>内层反焊盘净空 (Antipad)</td>' +
          '<td><input type="number" step="0.02" min="0.10" class="jlc-rules-cell-input" data-rdim="antipadClearanceMm" value="' + toDisplayDim(d.antipadClearanceMm, u) + '" /></td>' +
          '<td class="mono">' + dimUnit + '</td></tr>' +
        '<tr><td>板边安全间距 (Board Edge)</td>' +
          '<td><input type="number" step="0.05" min="0.10" class="jlc-rules-cell-input" data-rdim="boardEdgeClearanceMm" value="' + toDisplayDim(d.boardEdgeClearanceMm, u) + '" /></td>' +
          '<td class="mono">' + dimUnit + '</td></tr>' +
        '</tbody></table>';
      noteText = '缝合孔选址算法会在满足此安全间距前提下，优先选择双层铜皮直连且回流电感最低的位置。';
    }

    function buildTelemetryToggleSectionHtml() {
      if (rulesModalTopTab !== 'manage') return '';
      const hasTel = typeof EpTelemetry !== 'undefined' && EpTelemetry;
      const priv = hasTel && typeof EpTelemetry.getPrivacyState === 'function'
        ? EpTelemetry.getPrivacyState()
        : { enabled: hasTel && typeof EpTelemetry.isEnabled === 'function' ? Boolean(EpTelemetry.isEnabled()) : true, locked_by_env: false, browser_dnt: false };
      const locked = Boolean(priv.browser_dnt || priv.locked_by_env);
      const checkedAttr = priv.enabled ? ' checked' : '';
      const disabledAttr = locked ? ' disabled' : '';
      let statusLabel = priv.enabled ? '已开启' : '已关闭';
      if (priv.browser_dnt) {
        statusLabel = '受免追踪偏好关闭';
      } else if (priv.locked_by_env && !priv.enabled) {
        statusLabel = '受环境变量关闭';
      }
      return (
        '<div id="rulesTelemetrySection" style="margin-top:var(--sp-3);">' +
          '<div class="jlc-rules-sec-title">匿名使用遥测</div>' +
          '<div style="padding:var(--sp-2) var(--sp-3);background:var(--bg-recessed);border:1px solid var(--border-control);border-radius:var(--radius);display:flex;flex-direction:column;gap:var(--sp-1);">' +
            '<label style="display:flex;align-items:center;justify-content:space-between;gap:var(--sp-2);font-size:var(--fs-body);color:var(--text-primary);cursor:' + (locked ? 'not-allowed' : 'pointer') + ';">' +
              '<span style="display:flex;align-items:center;gap:var(--sp-2);">' +
                '<input id="chkRulesTelemetryEnabled" type="checkbox"' + checkedAttr + disabledAttr + ' />' +
                '<span>启用匿名交互与功能使用遥测</span>' +
              '</span>' +
              '<span id="rulesTelemetryStatus" style="font-size:var(--fs-meta);color:' + (priv.enabled ? 'var(--verdict-pass-fg)' : 'var(--text-secondary)') + ';">' + escapeHtml(statusLabel) + '</span>' +
            '</label>' +
            '<div style="font-size:var(--fs-meta);color:var(--text-secondary);line-height:var(--lh-body);">' +
              '仅采集匿名随机实例标识、界面交互与耗时分桶，绝不采集板卡名称、网络名、位号或本地目录；关闭后立即停止本地汇聚与上报。' +
            '</div>' +
          '</div>' +
        '</div>'
      );
    }

    pane.innerHTML =
      '<div class="jlc-rules-form-row">' +
        '<span class="jlc-rules-form-label">名称:</span>' +
        '<input id="rulesProfileName" type="text" class="jlc-rules-name-input" value="' + escapeHtml(d.activeProfileName || 'copperThickness1oz') + '" />' +
        '<button id="btnRulesMarkDefault" type="button" class="jlc-rules-btn jlc-rules-btn-secondary">默认</button>' +
        (hasEda() && eda.pcb_Drc && typeof eda.pcb_Drc.getCurrentRuleConfiguration === 'function'
          ? '<button id="btnRulesSyncFromEda" type="button" class="jlc-rules-btn jlc-rules-btn-secondary" title="从嘉立创 EDA 当前 DRC 规则读取线宽与间距">从 EDA 同步</button>'
          : '') +
      '</div>' +
      '<div class="jlc-rules-form-row">' +
        '<span class="jlc-rules-form-label">单位:</span>' +
        '<select id="rulesUnitSelect" class="jlc-rules-unit-select">' +
          '<option value="mm"' + (u === 'mm' ? ' selected' : '') + '>mm</option>' +
          '<option value="mil"' + (u === 'mil' ? ' selected' : '') + '>mil</option>' +
        '</select>' +
      '</div>' +
      '<div class="jlc-rules-sec-title">' + escapeHtml(secTitle) + '</div>' +
      tableHtml +
      '<div class="jlc-rules-note">' + escapeHtml(noteText) + '</div>' +
      buildTelemetryToggleSectionHtml();

    const chkTel = $('chkRulesTelemetryEnabled');
    if (chkTel) {
      chkTel.addEventListener('change', async () => {
        const nextEnabled = Boolean(chkTel.checked);
        const stEl = $('rulesTelemetryStatus');
        if (stEl) {
          stEl.textContent = nextEnabled ? '正在开启…' : '正在关闭…';
          stEl.style.color = 'var(--text-secondary)';
        }
        if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.setEnabled === 'function') {
          const res = await EpTelemetry.setEnabled(nextEnabled);
          syncRulesTelemetryToggleUi(res && res.privacy ? res.privacy : null);
        } else {
          syncRulesTelemetryToggleUi(null);
        }
      });
    }

    const nameInp = $('rulesProfileName');
    if (nameInp) {
      nameInp.addEventListener('change', () => {
        draftDesignRules.activeProfileName = nameInp.value.trim() || 'customRule';
      });
    }
    const unitSel = $('rulesUnitSelect');
    if (unitSel) {
      unitSel.addEventListener('change', () => {
        draftDesignRules.unit = unitSel.value === 'mil' ? 'mil' : 'mm';
        renderRulesEditor();
      });
    }
    const btnDef = $('btnRulesMarkDefault');
    if (btnDef) {
      btnDef.addEventListener('click', () => {
        changePhysicalPreset(DEFAULT_DESIGN_RULES);
        renderRulesEditor();
      });
    }

    const btnSyncEda = $('btnRulesSyncFromEda');
    if (btnSyncEda) {
      btnSyncEda.addEventListener('click', async () => {
        try {
          const cfg = await eda.pcb_Drc.getCurrentRuleConfiguration();
          if (!cfg || typeof cfg !== 'object') {
            showBanner('未读取到嘉立创 EDA 当前 DRC 规则配置。', 'warn');
            return;
          }
          // Extract numeric mil/mm bounds if present in EDA rule JSON
          const rawStr = JSON.stringify(cfg);
          const minM = /"min(?:Width|LineWidth)"\s*:\s*([0-9.]+)/i.exec(rawStr);
          const maxM = /"max(?:Width|LineWidth)"\s*:\s*([0-9.]+)/i.exec(rawStr);
          const clrM = /"(?:clearance|safeClearance|trackToTrack)"\s*:\s*([0-9.]+)/i.exec(rawStr);
          if (minM && Number(minM[1]) > 0) draftDesignRules.minTraceWidthMm = Number((Number(minM[1]) / MIL_PER_MM).toFixed(4));
          if (maxM && Number(maxM[1]) > 0) draftDesignRules.maxTraceWidthMm = Number((Number(maxM[1]) / MIL_PER_MM).toFixed(4));
          if (clrM && Number(clrM[1]) > 0) draftDesignRules.clearanceMm = Number((Number(clrM[1]) / MIL_PER_MM).toFixed(4));
          draftDesignRules.preset = 'custom';
          if ($('rulesPresetSelect')) $('rulesPresetSelect').value = 'custom';
          renderRulesEditor();
          showBanner('已从嘉立创 EDA 同步当前 DRC 线宽与间距规则。', 'ok');
        } catch (err) {
          showErrorBanner(err, '同步 EDA 规则失败');
        }
      });
    }

    pane.querySelectorAll('[data-rkey]').forEach((inp) => {
      inp.addEventListener('change', () => {
        const k = inp.getAttribute('data-rkey');
        const v = parseFloat(inp.value);
        if (k && Number.isFinite(v)) {
          draftDesignRules[k] = v;
          draftDesignRules.preset = 'custom';
          if ($('rulesPresetSelect')) $('rulesPresetSelect').value = 'custom';
        }
      });
    });
    pane.querySelectorAll('[data-rdim]').forEach((inp) => {
      inp.addEventListener('change', () => {
        const k = inp.getAttribute('data-rdim');
        const mm = fromDisplayDim(inp.value, draftDesignRules.unit || 'mm');
        if (k && mm != null) {
          draftDesignRules[k] = Number(mm.toFixed(4));
          draftDesignRules.preset = 'custom';
          if ($('rulesPresetSelect')) $('rulesPresetSelect').value = 'custom';
        }
      });
    });
  }

  function applyDraftDesignRules(closeAfter) {
    const physicalChanged = Object.keys(DEFAULT_DESIGN_RULES).some(k =>
      k!=='topologyStyle' && activeDesignRules[k]!==draftDesignRules[k]);
    activeDesignRules = copyDesignRules(draftDesignRules);
    saveStoredDesignRules(activeDesignRules);
    if (closeAfter) closeDesignRulesModal();
    if (!physicalChanged) {
      showBanner('已应用设计规则，拓扑样式为「'+TopologyStyles.selected(activeDesignRules.topologyStyle).name+'」。','ok');
      return;
    }
    state.rulesDirty = true;
    invalidateBoardClientCache(state.geometryHash || state.boardToken);
    renderKpis();
    renderRightPane();
    scheduleHeatmapRender();
    showBanner('设计规则已应用（' + (activeDesignRules.activeProfileName || '自定义配置') + '），点击「同步并检查」将按新规则重算。', 'ok');
  }

  function syncRulesTelemetryToggleUi(privacyOverride) {
    const chk = $('chkRulesTelemetryEnabled');
    const stEl = $('rulesTelemetryStatus');
    if (!chk && !stEl) return;
    const hasTel = typeof EpTelemetry !== 'undefined' && EpTelemetry;
    const priv = privacyOverride || (
      hasTel && typeof EpTelemetry.getPrivacyState === 'function'
        ? EpTelemetry.getPrivacyState()
        : { enabled: hasTel && typeof EpTelemetry.isEnabled === 'function' ? Boolean(EpTelemetry.isEnabled()) : true, locked_by_env: false, browser_dnt: false }
    );
    const locked = Boolean(priv.browser_dnt || priv.locked_by_env);
    if (chk) {
      chk.checked = Boolean(priv.enabled);
      chk.disabled = locked;
    }
    if (stEl) {
      if (priv.browser_dnt) {
        stEl.textContent = '受免追踪偏好关闭';
      } else if (priv.locked_by_env && !priv.enabled) {
        stEl.textContent = '受环境变量关闭';
      } else {
        stEl.textContent = priv.enabled ? '已开启' : '已关闭';
      }
      stEl.style.color = priv.enabled ? 'var(--verdict-pass-fg)' : 'var(--text-secondary)';
    }
  }

  function openDesignRulesModal() {
    draftDesignRules = copyDesignRules(activeDesignRules);
    const bd = $('rulesModalBackdrop');
    if (!bd) return;
    if ($('rulesPresetSelect')) {
      $('rulesPresetSelect').value = DESIGN_RULE_PRESETS[draftDesignRules.preset] ? draftDesignRules.preset : 'custom';
    }
    renderRulesTree();
    renderRulesEditor();
    bd.classList.add('open');
    if (state.connected && typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.syncWithBridge === 'function') {
      EpTelemetry.syncWithBridge();
    }
  }

  function closeDesignRulesModal() {
    const bd = $('rulesModalBackdrop');
    if (bd) bd.classList.remove('open');
    TopologyStyles.preview(activeDesignRules.topologyStyle);
  }

  function bindDesignRulesModal() {
    const bd = $('rulesModalBackdrop');
    if (!bd) return;
    const closeX = $('btnRulesCloseX');
    const railRulesBtn = $('btnRailRules');
    if (railRulesBtn) railRulesBtn.addEventListener('click', openDesignRulesModal);
    const cancelBtn = $('btnRulesCancel');
    const applyBtn = $('btnRulesApply');
    const confirmBtn = $('btnRulesConfirm');
    const resetBtn = $('btnRulesResetDefault');
    const presetSel = $('rulesPresetSelect');
    const importBtn = $('btnRulesImport');
    const importInput = $('rulesImportFile');
    const exportBtn = $('btnRulesExport');

    if (closeX) closeX.addEventListener('click', closeDesignRulesModal);
    if (cancelBtn) cancelBtn.addEventListener('click', closeDesignRulesModal);
    bd.addEventListener('pointerdown',ev => {
      const picker = $('topoColorPicker');
      if (picker && !picker.contains(ev.target)) picker.hidden = true;
    },true);
    document.addEventListener('keydown',ev => {
      if (ev.key!=='Escape' || !bd.classList.contains('open')) return;
      ev.preventDefault();
      ev.stopPropagation();
      const picker = $('topoColorPicker');
      if (picker && !picker.hidden) picker.hidden = true;
      else closeDesignRulesModal();
    },true);
    bd.addEventListener('click', (ev) => {
      if (ev.target === bd) closeDesignRulesModal();
    });
    if (applyBtn) applyBtn.addEventListener('click', () => applyDraftDesignRules(false));
    if (confirmBtn) confirmBtn.addEventListener('click', () => applyDraftDesignRules(true));
    if (resetBtn) {
      resetBtn.addEventListener('click', () => {
        if (!$('rulesStyleProfile').hidden) draftDesignRules.topologyStyle.active = 0;
        else {
          draftDesignRules = { ...DEFAULT_DESIGN_RULES,topologyStyle:draftDesignRules.topologyStyle };
          if (presetSel) presetSel.value = 'standard_1oz';
        }
        renderRulesEditor();
      });
    }
    if (presetSel) {
      presetSel.addEventListener('change', () => {
        const key = presetSel.value;
        if (DESIGN_RULE_PRESETS[key]) {
          changePhysicalPreset(DESIGN_RULE_PRESETS[key]);
          renderRulesEditor();
        }
      });
    }
    if (importBtn && importInput) {
      importBtn.addEventListener('click', () => importInput.click());
      importInput.addEventListener('change', async () => {
        const file = importInput.files && importInput.files[0];
        importInput.value = '';
        if (!file) return;
        try {
          const text = await file.text();
          const parsed = JSON.parse(text);
          if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('配置文件格式无效');
          draftDesignRules = copyDesignRules({ ...parsed,preset:'custom',
            topologyStyle:parsed.topologyStyle ?? draftDesignRules.topologyStyle });
          if (presetSel) presetSel.value = 'custom';
          renderRulesEditor();
          showBanner('已载入设计规则配置：' + file.name, 'ok');
        } catch (err) {
          showErrorBanner(err, '导入设计规则失败');
        }
      });
    }
    if (exportBtn) {
      exportBtn.addEventListener('click', () => {
        const jsonStr = JSON.stringify(draftDesignRules, null, 2);
        const blob = new Blob([jsonStr], { type: 'application/json;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = 'eprjphys-design-rules.json';
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        showBanner('已导出设计规则配置：eprjphys-design-rules.json', 'ok');
      });
    }
    const topTabs = $('rulesTopTabs');
    if (topTabs) {
      topTabs.querySelectorAll('.jlc-rules-tab').forEach((tabBtn) => {
        tabBtn.addEventListener('click', () => {
          rulesModalTopTab = tabBtn.getAttribute('data-ruletab') || 'manage';
          topTabs.querySelectorAll('.jlc-rules-tab').forEach((b) => b.classList.toggle('active', b === tabBtn));
          if (rulesModalTopTab === 'power') rulesModalSelectedNode = 'dc_ir';
          else if (rulesModalTopTab === 'signal') rulesModalSelectedNode = 'impedance';
          else if (rulesModalTopTab === 'via') rulesModalSelectedNode = 'via_size';
          else if (rulesModalTopTab === 'topology') rulesModalSelectedNode = 'topo_cards';
          renderRulesTree();
          renderRulesEditor();
        });
      });
    }
    if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
      Bus.on('telemetry:config', (priv) => {
        const modal = $('rulesModalBackdrop');
        if (modal && modal.classList.contains('open') && rulesModalTopTab === 'manage') {
          syncRulesTelemetryToggleUi(priv);
        }
      });
    }
  }
