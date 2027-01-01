  // ===== JLC EDA Pro Style Design Rules Configuration (设计规则) =====
  const DESIGN_RULES_STORAGE_KEY = 'eprjphys_design_rules_v1';

  const DEFAULT_CANVAS_CONTROLS = {
    leftClick: 'select',
    leftDblClick: 'locate_eda',
    leftDrag: 'pan',
    middleDrag: 'pan',
    middleClick: 'fit_view',
    rightDrag: 'pan',
    rightClick: 'clear_selection',
    sideBackClick: 'view_back',
    sideForwardClick: 'view_forward',
    singleCharShortcutsEnabled: true,
    fitKey: 'k',
    clearKey: 'Escape',
    probeKey: 'm',
    searchKey: 'Ctrl+F',
    helpToggleKey: '?',
    reviewPrevEcnKey: '[',
    reviewNextEcnKey: ']',
    reviewRulerKey: 'm',
  };

  const CANVAS_SHORTCUT_KEYS = new Set([
    'fitKey',
    'clearKey',
    'probeKey',
    'searchKey',
    'helpToggleKey',
    'reviewPrevEcnKey',
    'reviewNextEcnKey',
    'reviewRulerKey',
  ]);

  function normalizeCanvasControls(raw) {
    const src = raw && typeof raw === 'object' ? raw : {};
    const out = Object.assign({}, DEFAULT_CANVAS_CONTROLS);
    const shortcutsApi = (typeof EDS !== 'undefined' && EDS && EDS.Shortcuts)
      || (typeof globalThis !== 'undefined' && globalThis.__EDS_SHORTCUTS__)
      || null;
    if (typeof src.singleCharShortcutsEnabled === 'boolean') {
      out.singleCharShortcutsEnabled = src.singleCharShortcutsEnabled;
    }
    for (const k of Object.keys(DEFAULT_CANVAS_CONTROLS)) {
      if (k === 'singleCharShortcutsEnabled') continue;
      if (CANVAS_SHORTCUT_KEYS.has(k)) {
        if (Object.prototype.hasOwnProperty.call(src, k) && typeof src[k] === 'string') {
          const trimmed = src[k].trim();
          if (trimmed === '') {
            out[k] = '';
          } else {
            out[k] = shortcutsApi && typeof shortcutsApi.normalizeChord === 'function'
              ? (shortcutsApi.normalizeChord(trimmed) || trimmed)
              : trimmed;
          }
        }
      } else if (typeof src[k] === 'string' && src[k].trim()) {
        out[k] = src[k].trim();
      }
    }
    return out;
  }

  const DEFAULT_DESIGN_RULES = {
    preset: 'standard_1oz',
    unit: 'mm',
    rulerUnit: 'mm',
    activeProfileName: '常规 1oz',
    topologyStyle: TopologyStyles.normalize(),
    canvasControls: normalizeCanvasControls(),
    // 1. 物理阈值：压降与电流密度
    dropWarnPct: 3.0,
    dropErrorPct: 5.0,
    jWarnAMm2: 65.0,
    jErrorAMm2: 120.0,
    hotspotMergeRadiusMm: 6.0,
    // 2. 过孔载流与电热
    viaTargetTempRiseC: 10.0,
    viaWarnUtilPct: 80.0,
    viaErrorUtilPct: 100.0,
    ambientTempC: 25.0,
    minThermalViaRiseC: 5.0,
    tempWarnC: 60.0,
    tempErrorC: 85.0,
    tempRiseWarnC: 25.0,
    tempRiseErrorC: 45.0,
    gndNoiseAnalogWarnMv: 10.0,
    gndNoiseAnalogErrorMv: 25.0,
    gndNoiseDigitalWarnMv: 30.0,
    gndNoiseDigitalErrorMv: 60.0,
    // 3. 信号完整性
    seTargetZ0Ohm: 50.0,
    dpTargetZdiffOhm: 90.0,
    impedanceTolPct: 10.0,
    maxSkewPs: 15.0,
    returnPathErrorScore: 5.0,
    returnPathMergeRadiusMm: 3.0,
    defaultEr: 4.5,
    minCoupledRatio: 0.5,
    detectCpwg: true,
    includeSoldermask: true,
    lowSpeedNetPattern: '',
    // 4. 缝合过孔与净空 (stored canonically in mm)
    stitchViaDrillMm: 0.25,
    stitchViaPadMm: 0.50,
    currentViaDrillMm: 0.30,
    currentViaPadMm: 0.60,
    clearanceMm: 0.15,
    holeClearanceMm: 0.20,
    antipadClearanceMm: 0.20,
    boardEdgeClearanceMm: 0.25,
    minTraceWidthMm: 0.158,
    defaultTraceWidthMm: 0.254,
    maxTraceWidthMm: 3.0,
    widenFactor: 1.5,
    maxPatchesPerKind: 10,
  };

  const RULE_THRESHOLD_PAIRS = [
    { node: 'drop', label: '直流压降', unit: '%', warn: 'dropWarnPct', warnMin: 0.5, severe: 'dropErrorPct', severeMin: 1, decimals: 1 },
    { node: 'density', label: '铜皮电流密度', unit: ' A/mm²', warn: 'jWarnAMm2', warnMin: 10, severe: 'jErrorAMm2', severeMin: 20, decimals: 0 },
    { node: 'via_thermal', label: '过孔负载率', unit: '%', warn: 'viaWarnUtilPct', warnMin: 30, severe: 'viaErrorUtilPct', severeMin: 50, decimals: 0 },
    { node: 'temp_gnd', label: '板温', unit: ' °C', warn: 'tempWarnC', warnMin: 20, severe: 'tempErrorC', severeMin: 30, decimals: 1 },
    { node: 'temp_gnd', label: '板温升', unit: ' K', warn: 'tempRiseWarnC', warnMin: 5, severe: 'tempRiseErrorC', severeMin: 10, decimals: 1 },
    { node: 'bounce', label: '模拟地弹噪声', unit: ' mV', warn: 'gndNoiseAnalogWarnMv', warnMin: 1, severe: 'gndNoiseAnalogErrorMv', severeMin: 2, decimals: 1 },
    { node: 'bounce', label: '数字地弹噪声', unit: ' mV', warn: 'gndNoiseDigitalWarnMv', warnMin: 2, severe: 'gndNoiseDigitalErrorMv', severeMin: 5, decimals: 1 },
  ];

  function thresholdError(rules) {
    for (const { node, label, unit, warn, warnMin, severe, severeMin } of RULE_THRESHOLD_PAIRS) {
      if (!Number.isFinite(rules[warn]) || rules[warn] < warnMin) {
        return { node, key: warn, message: `${label}的警告阈值请输入不小于 ${warnMin}${unit} 的有限数值。` };
      }
      if (!Number.isFinite(rules[severe]) || rules[severe] < severeMin) {
        return { node, key: severe, message: `${label}的严重阈值请输入不小于 ${severeMin}${unit} 的有限数值。` };
      }
      if (rules[warn] > rules[severe]) {
        return { node, key: severe, message: `${label}的严重阈值须大于或等于警告阈值。` };
      }
    }
    return null;
  }

  function storedThreshold(value, min) {
    const number = typeof value === 'string' && value.trim() ? Number(value) : value;
    return Number.isFinite(number) && number >= min ? number : null;
  }

  function restoreThresholds(rules, stored) {
    const defaults = getEffectiveDefaultDesignRules();
    for (const { warn, warnMin, severe, severeMin } of RULE_THRESHOLD_PAIRS) {
      let defaultWarn = storedThreshold(defaults[warn], warnMin);
      let defaultSevere = storedThreshold(defaults[severe], severeMin);
      if (defaultWarn === null || defaultSevere === null || defaultWarn > defaultSevere) {
        defaultWarn = DEFAULT_DESIGN_RULES[warn];
        defaultSevere = DEFAULT_DESIGN_RULES[severe];
      }
      const warnValue = storedThreshold(stored[warn], warnMin);
      const severeValue = storedThreshold(stored[severe], severeMin);
      if (warnValue !== null && severeValue !== null && warnValue > severeValue) {
        rules[warn] = defaultWarn;
        rules[severe] = defaultSevere;
      } else {
        rules[warn] = warnValue ?? Math.min(defaultWarn, severeValue ?? defaultSevere);
        rules[severe] = severeValue ?? Math.max(defaultSevere, warnValue ?? defaultWarn);
      }
    }
    return rules;
  }

  const DESIGN_RULE_PRESETS = {
    standard_1oz: Object.assign({}, DEFAULT_DESIGN_RULES, {
      preset: 'standard_1oz',
      activeProfileName: '常规 1oz',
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

  const OTA_DESIGN_RULE_KEY_MAP = {
    drop_warn_pct: 'dropWarnPct',
    drop_error_pct: 'dropErrorPct',
    j_warn_a_mm2: 'jWarnAMm2',
    j_error_a_mm2: 'jErrorAMm2',
    via_target_temp_rise_c: 'viaTargetTempRiseC',
    via_warn_util_pct: 'viaWarnUtilPct',
    via_error_util_pct: 'viaErrorUtilPct',
    ambient_temp_c: 'ambientTempC',
    min_thermal_via_rise_c: 'minThermalViaRiseC',
    temp_warn_c: 'tempWarnC',
    temp_error_c: 'tempErrorC',
    temp_rise_warn_c: 'tempRiseWarnC',
    temp_rise_error_c: 'tempRiseErrorC',
    gnd_noise_analog_warn_mv: 'gndNoiseAnalogWarnMv',
    gnd_noise_analog_error_mv: 'gndNoiseAnalogErrorMv',
    gnd_noise_digital_warn_mv: 'gndNoiseDigitalWarnMv',
    gnd_noise_digital_error_mv: 'gndNoiseDigitalErrorMv',
    se_target_ohm: 'seTargetZ0Ohm',
    dp_target_ohm: 'dpTargetZdiffOhm',
    tolerance_pct: 'impedanceTolPct',
    max_skew_ps: 'maxSkewPs',
    return_path_error_score: 'returnPathErrorScore',
    return_path_merge_radius_mm: 'returnPathMergeRadiusMm',
    hotspot_merge_radius_mm: 'hotspotMergeRadiusMm',
    default_er: 'defaultEr',
    min_coupled_ratio: 'minCoupledRatio',
    detect_cpwg: 'detectCpwg',
    include_soldermask: 'includeSoldermask',
    stitch_via_drill_mm: 'stitchViaDrillMm',
    stitch_via_pad_mm: 'stitchViaPadMm',
    current_via_drill_mm: 'currentViaDrillMm',
    current_via_pad_mm: 'currentViaPadMm',
    clearance_mm: 'clearanceMm',
    hole_clearance_mm: 'holeClearanceMm',
    antipad_clearance_mm: 'antipadClearanceMm',
    board_edge_clearance_mm: 'boardEdgeClearanceMm',
    min_trace_width_mm: 'minTraceWidthMm',
    default_trace_width_mm: 'defaultTraceWidthMm',
    max_trace_width_mm: 'maxTraceWidthMm',
    widen_factor: 'widenFactor',
    max_patches_per_kind: 'maxPatchesPerKind',
  };

  function getEffectiveDefaultDesignRules() {
    const base = Object.assign({}, DEFAULT_DESIGN_RULES);
    if (typeof EpOtaCatalogs === 'undefined' || !EpOtaCatalogs || typeof EpOtaCatalogs.getDomain !== 'function') {
      return base;
    }
    const otaRules = EpOtaCatalogs.getDomain('design_rules');
    if (!otaRules || typeof otaRules !== 'object' || Array.isArray(otaRules)) {
      return base;
    }
    for (const [rawKey, rawVal] of Object.entries(otaRules)) {
      const targetKey = Object.prototype.hasOwnProperty.call(DEFAULT_DESIGN_RULES, rawKey)
        ? rawKey
        : OTA_DESIGN_RULE_KEY_MAP[rawKey];
      if (!targetKey) continue;
      if (typeof DEFAULT_DESIGN_RULES[targetKey] === 'boolean' && typeof rawVal === 'boolean') {
        base[targetKey] = rawVal;
      } else if (typeof DEFAULT_DESIGN_RULES[targetKey] === 'number' && typeof rawVal === 'number' && Number.isFinite(rawVal)) {
        base[targetKey] = rawVal;
      }
    }
    return base;
  }

  function loadStoredDesignRules() {
    try {
      const raw = window.localStorage && window.localStorage.getItem(DESIGN_RULES_STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
          return restoreThresholds(copyDesignRules(parsed), parsed);
        }
      }
    } catch (_e) {
      // Ignore storage errors
    }
    return restoreThresholds(copyDesignRules({}), {});
  }

  function copyDesignRules(source) {
    const src = source && typeof source === 'object' ? source : {};
    return {
      ...getEffectiveDefaultDesignRules(),
      ...src,
      rulerUnit: src.rulerUnit === 'mil' ? 'mil' : 'mm',
      topologyStyle: TopologyStyles.normalize(src.topologyStyle),
      canvasControls: normalizeCanvasControls(src.canvasControls),
    };
  }

  // Copper presets and display profiles share storage, but are independent choices.
  function changePhysicalPreset(preset) {
    draftDesignRules = {
      ...preset,
      unit: draftDesignRules.unit,
      rulerUnit: draftDesignRules.rulerUnit,
      topologyStyle: draftDesignRules.topologyStyle,
      canvasControls: normalizeCanvasControls(draftDesignRules.canvasControls),
    };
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
  if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
    EpConfigBus.registerHandler('rules_config_ota_sync', {
      domains: ['ota_catalogs'],
      isActive: () => true,
      onInvalidate: () => {
        const bd = typeof $ === 'function' ? $('rulesModalBackdrop') : null;
        const keepDraft = Boolean(bd && bd.classList && bd.classList.contains('open') && hasUnsavedDesignRuleChanges());
        activeDesignRules = loadStoredDesignRules();
        if (!keepDraft) {
          draftDesignRules = copyDesignRules(activeDesignRules);
        }
      },
    });
  }
  let rulesModalTopTab = 'manage';
  let rulesModalSelectedNode = 'dc_ir';
  const collapsedRuleGroups = new Set();
  const collapsedRuleSubs = new Set();

  function getActiveDesignRules() {
    return activeDesignRules;
  }

  function getCanvasControls() {
    return normalizeCanvasControls(activeDesignRules && activeDesignRules.canvasControls);
  }

  function updateCanvasControls(patchOrFull, opts) {
    const o = opts && typeof opts === 'object' ? opts : {};
    const next = o.replace
      ? normalizeCanvasControls(patchOrFull)
      : normalizeCanvasControls(Object.assign({}, getCanvasControls(), patchOrFull || {}));
    activeDesignRules = copyDesignRules(Object.assign({}, activeDesignRules, { canvasControls: next }));
    draftDesignRules = copyDesignRules(Object.assign({}, draftDesignRules, { canvasControls: next }));
    saveStoredDesignRules(activeDesignRules);
    if (typeof Bus !== 'undefined' && Bus && typeof Bus.emit === 'function') {
      Bus.emit('canvas-controls-changed', next);
    }
    return next;
  }

  function updateTopologyStyle(nextStyle) {
    const normalized = TopologyStyles.normalize(nextStyle);
    activeDesignRules = copyDesignRules(Object.assign({}, activeDesignRules, { topologyStyle: normalized }));
    draftDesignRules = copyDesignRules(Object.assign({}, draftDesignRules, { topologyStyle: normalized }));
    saveStoredDesignRules(activeDesignRules);
    TopologyStyles.preview(normalized);
    return normalized;
  }

  function syncAmbientTempOverrideUi() {
    const ambInput = /** @type {HTMLInputElement | null} */ (typeof $ === 'function' ? $('phyAdvAmbientTempC') : null);
    const resetBtn = typeof $ === 'function' ? $('btnPhyAdvAmbientReset') : null;
    const canonical = Number(activeDesignRules && activeDesignRules.ambientTempC);
    const displayAmb = Number.isFinite(canonical) ? canonical : 25;
    if (ambInput) {
      ambInput.placeholder = '默认 ' + (Number.isInteger(displayAmb) ? String(displayAmb) : displayAmb.toFixed(1)) + ' °C';
    }
    if (resetBtn) {
      const hasOverride = Boolean(ambInput && String(ambInput.value || '').trim() !== '');
      resetBtn.hidden = !hasOverride;
    }
  }

  function setCanonicalAmbientTempC(tempC, opts) {
    const o = opts && typeof opts === 'object' ? opts : {};
    const num = Number(tempC);
    if (!Number.isFinite(num) || num < -40 || num > 150) return false;
    const changed = Number(activeDesignRules.ambientTempC) !== num;
    activeDesignRules = copyDesignRules(Object.assign({}, activeDesignRules, { ambientTempC: num }));
    draftDesignRules = copyDesignRules(Object.assign({}, draftDesignRules, { ambientTempC: num }));
    saveStoredDesignRules(activeDesignRules);
    if (typeof state !== 'undefined' && state && state.intentData && typeof state.intentData === 'object') {
      AppStore.patchIntent({ intentData: Object.assign({}, state.intentData, { ambient_temp_c: num }) }, { silent: true });
    }
    syncAmbientTempOverrideUi();
    if (changed && !o.silent && typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
      EpConfigBus.emitChange(o.domains || ['design_rules', 'power_intent'], { source: o.source || 'ambient_sync' });
    }
    return changed;
  }

  if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
    EpConfigBus.registerHandler('rules_config_ambient_ui_sync', {
      domains: ['design_rules', 'power_intent'],
      isActive: () => true,
      onInvalidate: () => {
        syncAmbientTempOverrideUi();
      },
    });
  }

  function buildRuleOverridesPayload() {
    const r = activeDesignRules;
    const out = {
      drop_warn_pct: Number(r.dropWarnPct),
      drop_error_pct: Number(r.dropErrorPct),
      j_warn_a_mm2: Number(r.jWarnAMm2),
      j_error_a_mm2: Number(r.jErrorAMm2),
      via_target_temp_rise_c: Number(r.viaTargetTempRiseC),
      via_warn_util_pct: Number(r.viaWarnUtilPct),
      via_error_util_pct: Number(r.viaErrorUtilPct),
      ambient_temp_c: Number(r.ambientTempC),
      min_thermal_via_rise_c: Number(r.minThermalViaRiseC),
      temp_warn_c: Number(r.tempWarnC),
      temp_error_c: Number(r.tempErrorC),
      temp_rise_warn_c: Number(r.tempRiseWarnC),
      temp_rise_error_c: Number(r.tempRiseErrorC),
      gnd_noise_analog_warn_mv: Number(r.gndNoiseAnalogWarnMv),
      gnd_noise_analog_error_mv: Number(r.gndNoiseAnalogErrorMv),
      gnd_noise_digital_warn_mv: Number(r.gndNoiseDigitalWarnMv),
      gnd_noise_digital_error_mv: Number(r.gndNoiseDigitalErrorMv),
      se_target_ohm: Number(r.seTargetZ0Ohm),
      dp_target_ohm: Number(r.dpTargetZdiffOhm),
      tolerance_pct: Number(r.impedanceTolPct),
      max_skew_ps: Number(r.maxSkewPs),
      return_path_error_score: Number(r.returnPathErrorScore),
      return_path_merge_radius_mm: Math.max(0, Number(r.returnPathMergeRadiusMm ?? 3.0)),
      hotspot_merge_radius_mm: Math.max(0, Number(r.hotspotMergeRadiusMm ?? 6.0)),
      default_er: Number(r.defaultEr),
      min_coupled_ratio: Number(r.minCoupledRatio),
      detect_cpwg: Boolean(r.detectCpwg),
      include_soldermask: Boolean(r.includeSoldermask),
      stitch_via_drill_mm: Number(r.stitchViaDrillMm),
      stitch_via_pad_mm: Number(r.stitchViaPadMm),
      current_via_drill_mm: Number(r.currentViaDrillMm),
      current_via_pad_mm: Number(r.currentViaPadMm),
      clearance_mm: Number(r.clearanceMm),
      hole_clearance_mm: Number(r.holeClearanceMm),
      antipad_clearance_mm: Number(r.antipadClearanceMm),
      board_edge_clearance_mm: Number(r.boardEdgeClearanceMm),
      min_trace_width_mm: Number(r.minTraceWidthMm),
      default_trace_width_mm: Number(r.defaultTraceWidthMm),
      max_trace_width_mm: Number(r.maxTraceWidthMm),
      widen_factor: Number(r.widenFactor),
      max_patches_per_kind: Math.max(1, Math.round(Number(r.maxPatchesPerKind) || 10)),
    };
    if (r.lowSpeedNetPattern && String(r.lowSpeedNetPattern).trim()) {
      out.low_speed_net_pattern = String(r.lowSpeedNetPattern).trim();
    }
    if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.getLayoutLimitsPayload === 'function') {
      const ll = ManifestRulesEditor.getLayoutLimitsPayload();
      if (ll && Object.keys(ll).length > 0) {
        out.layout_limits = ll;
      }
    }
    return out;
  }

  const copperPreviews = new Map([
    ['dc_ir_1oz', { label: '1 oz 铜厚标准', rules: DESIGN_RULE_PRESETS.standard_1oz }],
    ['dc_ir_2oz', { label: '2 oz 大电流铜厚', rules: DESIGN_RULE_PRESETS.high_current_2oz }],
  ]);

  const RULES_TREE_GROUPS = [
    {
      id: 'grp_phys',
      label: '物理',
      subs: [
        {
          id: 'sub_dc',
          label: '走线宽度与铜厚预设',
          items: [
            { id: 'dc_ir', label: '当前走线宽度', tab: 'power' },
            ...Array.from(copperPreviews, ([id, { label }]) => ({ id, label, tab: 'power' })),
          ],
        },
        {
          id: 'sub_thermal',
          label: '电源完整性',
          items: [
            { id: 'drop', label: '直流压降', tab: 'power' },
            { id: 'density', label: '铜皮电流密度', tab: 'power' },
            { id: 'via_thermal', label: '过孔载流', tab: 'power' },
            { id: 'thermal_setup', label: '散热条件', tab: 'power' },
            { id: 'temp_gnd', label: '板温限制', tab: 'power' },
            { id: 'bounce', label: '地弹噪声', tab: 'power' },
          ],
        },
      ],
    },
    {
      id: 'grp_si',
      label: '信号完整性',
      subs: [
        {
          id: 'sub_imp',
          label: '信号规则',
          items: [
            { id: 'impedance', label: '单端阻抗', tab: 'signal' },
            { id: 'diff_z', label: '差分阻抗', tab: 'signal' },
            { id: 'return_path_si', label: '回流跨分割', tab: 'signal' },
            { id: 'z_solver', label: '阻抗求解', tab: 'signal' },
            { id: 'reference_net', label: '低速参考网络', tab: 'signal' },
          ],
        },
      ],
    },
    {
      id: 'grp_clearance',
      label: '布线规则',
      subs: [
        {
          id: 'sub_via_size',
          label: '过孔尺寸',
          items: [
            { id: 'via_size', label: '缝合过孔', tab: 'via' },
            { id: 'parallel_via', label: '载流过孔', tab: 'via' },
          ],
        },
        {
          id: 'sub_clear',
          label: '布线约束',
          items: [
            ...(typeof traceWideningEnabled === 'function' && traceWideningEnabled() ? [{ id: 'patch_limits', label: '走线加宽', tab: 'via' }] : []),
            { id: 'patch_count', label: '补丁数量', tab: 'via' },
            { id: 'clearance', label: '铜皮间距', tab: 'via' },
            { id: 'hole_gap', label: '钻孔净空', tab: 'via' },
            { id: 'antipad', label: '反焊盘净空', tab: 'via' },
            { id: 'edge_gap', label: '板边净空', tab: 'via' },
          ],
        },
      ],
    },
    {
      id: 'grp_layout',
      label: '版图审查',
      subs: [
        {
          id: 'sub_layout_limits',
          label: '工程审查触发器',
          items: [
            { id: 'mf_layout_limits', label: '版图审查项', isDefault: true, tab: 'layout' },
          ],
        },
      ],
    },
    {
      id: 'grp_signoff',
      label: '项目签核',
      subs: [
        {
          id: 'sub_mf_core',
          label: '版本检查',
          items: [
            { id: 'mf_targets', label: '检查方案', tab: 'signoff' },
            { id: 'mf_project', label: '工程信息', tab: 'signoff' },
            { id: 'mf_branch', label: '发布分支要求', tab: 'signoff' },
            { id: 'mf_source', label: '电源文件', tab: 'signoff' },
          ],
        },
        {
          id: 'sub_mf_rules',
          label: '项目规则',
          items: [
            { id: 'mf_constraints', label: '板框限制', tab: 'signoff' },
            { id: 'mf_trace', label: '最小线宽', tab: 'signoff' },
            { id: 'mf_vias', label: '过孔数量', tab: 'signoff' },
            { id: 'mf_keepout', label: '禁布区', tab: 'signoff' },
            { id: 'mf_bom', label: 'BOM 必填字段', tab: 'signoff' },
            { id: 'mf_dnp', label: '必须贴装的网络', tab: 'signoff' },
          ],
        },
        {
          id: 'sub_mf_limits',
          label: '签核条件',
          items: [
            ...(ManifestRulesEditor.gateNodes || []),
            { id: 'mf_waivers', label: '规则豁免清单', isDefault: false, tab: 'signoff' },
            { id: 'mf_yaml', label: '文本配置编辑', isDefault: false, tab: 'signoff' },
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

  function fromDisplayDim(rawVal, unit, allowZero) {
    const v = parseFloat(rawVal);
    if (!Number.isFinite(v) || (allowZero ? v < 0 : v <= 0)) return null;
    return unit === 'mil' ? (v / MIL_PER_MM) : v;
  }

  let rulesTopTablist = null;

  function syncRulesTopTabs() {
    const topTabs = $('rulesTopTabs');
    if (!topTabs) return;
    if (rulesTopTablist) {
      rulesTopTablist.sync((b) => (b.getAttribute('data-ruletab') || 'manage') === rulesModalTopTab);
      return;
    }
    topTabs.querySelectorAll('[data-ruletab]').forEach((b) => {
      const act = (b.getAttribute('data-ruletab') || 'manage') === rulesModalTopTab;
      b.classList.toggle('active', act);
      b.setAttribute('aria-selected', act ? 'true' : 'false');
      b.setAttribute('tabindex', act ? '0' : '-1');
    });
  }

  function renderRulesTree(opts) {
    const tree = $('rulesTreePane');
    if (!tree) return;
    const prevScrollTop = tree.scrollTop;
    const query = $('wbRuleSearch')?.value.trim().toLowerCase() || '';
    let matchCount = 0;
    const html = RULES_TREE_GROUPS.map((grp) => {
      const grpCollapsed = !query && collapsedRuleGroups.has(grp.id);
      const subsHtml = grp.subs.map((sub) => {
        const filteredItems = sub.items.filter(it => query
          ? [grp.label,sub.label,it.label,it.id].join(' ').toLowerCase().includes(query)
          : rulesModalTopTab === 'manage' || it.tab === rulesModalTopTab);
        if (filteredItems.length === 0) return '';
        matchCount += filteredItems.length;
        const subCollapsed = !query && collapsedRuleSubs.has(sub.id);
        const itemsHtml = filteredItems.map((it) => {
          const act = rulesModalSelectedNode === it.id ? ' active' : '';
          const defTag = 'isDefault' in it && it.isDefault ? '<span class="jlc-tree-default-tag">[默认]</span>' : '';
          return '<button type="button" class="jlc-tree-item' + act + '" data-rule-node="' + it.id + '">' +
            '<span>' + escapeHtml(it.label) + '</span>' + defTag + '</button>';
        }).join('');
        return '<div class="jlc-tree-sub' + (subCollapsed ? ' collapsed' : '') + '">' +
          '<button type="button" class="jlc-tree-sub-hdr" data-rule-sub="' + escapeHtml(sub.id) + '" aria-expanded="' + (subCollapsed ? 'false' : 'true') + '">' +
            '<span class="jlc-tree-chevron" aria-hidden="true">' + (subCollapsed ? '▸' : '▾') + '</span>' +
            '<span>' + escapeHtml(sub.label) + '</span>' +
          '</button>' +
          '<div class="jlc-tree-sub-body">' + itemsHtml + '</div>' +
        '</div>';
      }).join('');
      if (!subsHtml) return '';
      return '<div class="jlc-tree-group' + (grpCollapsed ? ' collapsed' : '') + '">' +
        '<button type="button" class="jlc-tree-group-hdr" data-rule-group="' + escapeHtml(grp.id) + '" aria-expanded="' + (grpCollapsed ? 'false' : 'true') + '">' +
          '<span class="jlc-tree-chevron" aria-hidden="true">' + (grpCollapsed ? '▸' : '▾') + '</span>' +
          '<span>' + escapeHtml(grp.label) + '</span>' +
        '</button>' +
        '<div class="jlc-tree-group-body">' + subsHtml + '</div>' +
      '</div>';
    }).join('');
    const count = $('rulesModalBackdrop')?.querySelector('[data-rule-count]');
    if (count) count.textContent = query ? '匹配 ' + matchCount + ' 条' : '';
    tree.innerHTML = html || (query ? '<div class="wb-rule-empty">没有匹配的规则，请缩短关键词。' +
      '<button type="button" class="btn btn-xs" data-rule-clear>清空搜索</button></div>' : '');
    tree.querySelector('[data-rule-clear]')?.addEventListener('click', () => {
      const search = $('wbRuleSearch');
      search.value = '';
      renderRulesTree({ resetScroll: true });
      search.focus();
    });
    if (query) {
      tree.querySelectorAll('.jlc-tree-group-hdr,.jlc-tree-sub-hdr').forEach(btn=>{ /** @type {HTMLButtonElement} */ (btn).disabled = true; });
    }

    tree.querySelectorAll('.jlc-tree-group-hdr[data-rule-group]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const gid = btn.getAttribute('data-rule-group');
        if (!gid) return;
        if (collapsedRuleGroups.has(gid)) collapsedRuleGroups.delete(gid);
        else collapsedRuleGroups.add(gid);
        renderRulesTree();
      });
    });

    tree.querySelectorAll('.jlc-tree-sub-hdr[data-rule-sub]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const sid = btn.getAttribute('data-rule-sub');
        if (!sid) return;
        if (collapsedRuleSubs.has(sid)) collapsedRuleSubs.delete(sid);
        else collapsedRuleSubs.add(sid);
        renderRulesTree();
      });
    });

    tree.querySelectorAll('.jlc-tree-item').forEach((btn) => {
      btn.addEventListener('click', () => {
        const nodeId = btn.getAttribute('data-rule-node');
        rulesModalSelectedNode = nodeId;
        if (query) {
          $('wbRuleSearch').value = '';
          collapsedRuleGroups.delete(btn.closest('.jlc-tree-group').querySelector('[data-rule-group]').getAttribute('data-rule-group'));
          collapsedRuleSubs.delete(btn.closest('.jlc-tree-sub').querySelector('[data-rule-sub]').getAttribute('data-rule-sub'));
          rulesModalTopTab = findTabForRuleNode(nodeId);
          syncRulesTopTabs();
        }
        renderRulesTree();
        renderRulesEditor();
      });
    });

    if (opts && opts.resetScroll) {
      tree.scrollTop = 0;
    } else {
      tree.scrollTop = prevScrollTop;
    }
  }

  function renderCopperPreview(pane, preview, draft) {
    const unit = draft.unit === 'mil' ? 'mil' : 'mm';
    const rows = [
      ['最小线宽', 'minTraceWidthMm', unit],
      ['默认线宽', 'defaultTraceWidthMm', unit],
      ['最大线宽', 'maxTraceWidthMm', unit],
      ['压降警告阈值', 'dropWarnPct', '%'],
      ['压降严重阈值', 'dropErrorPct', '%'],
      ['电流密度警告阈值', 'jWarnAMm2', 'A/mm²'],
      ['电流密度严重阈值', 'jErrorAMm2', 'A/mm²'],
      ['载流过孔孔径', 'currentViaDrillMm', unit],
      ['载流过孔焊盘直径', 'currentViaPadMm', unit],
      ['安全间距', 'clearanceMm', unit],
    ];
    pane.innerHTML = '<div class="jlc-rules-sec-title">' + preview.label + ' · 只读预览</div>' +
      '<div class="jlc-rules-note">预览不会修改草稿。请在左下角下拉框切换方案，或打开「当前走线宽度」编辑线宽。应用和确认只保存草稿。</div>' +
      '<table class="jlc-rules-table"><thead><tr><th>规则</th><th>当前草稿</th><th>预设值</th><th>单位</th></tr></thead><tbody>' +
      rows.map(([label, key, suffix]) => {
        const format = value => suffix === unit ? toDisplayDim(value, unit) : Number(value);
        return '<tr><td>' + label + '</td><td>' + format(draft[key]) + '</td><td>' +
          format(preview.rules[key]) + '</td><td>' + suffix + '</td></tr>';
      }).join('') + '</tbody></table>';
  }

  let lastRenderedRuleNode = null;

  function renderThresholdInput(rules, key) {
    const pair = RULE_THRESHOLD_PAIRS.find(rule => rule.warn === key || rule.severe === key);
    const warning = key === pair.warn;
    const min = warning ? pair.warnMin : pair.severeMin;
    const label = pair.label + (warning ? '警告阈值' : '严重阈值');
    const value = rules[key];
    const rounded = Number.isFinite(value) ? value.toFixed(pair.decimals) : '';
    const display = rounded && Number(rounded) !== value ? String(value) : rounded;
    return EDS.TableControl({
      type: 'number',
      step: 'any',
      min,
      required: true,
      label,
      className: 'jlc-rules-cell-input',
      value: display,
      attrs: { 'data-rkey': key, 'data-threshold': true },
    });
  }

  function renderRulesEditor() {
    const pane = $('rulesEditorPane');
    if (!pane) return;
    const nodeChanged = lastRenderedRuleNode !== rulesModalSelectedNode;
    const prevEditorScrollTop = pane.scrollTop;
    lastRenderedRuleNode = rulesModalSelectedNode;
    const d = draftDesignRules;
    const isManifest = typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && ManifestRulesEditor.isManifestNode(rulesModalSelectedNode);
    if ($('rulesPhysicalNote')) $('rulesPhysicalNote').hidden = false;
    if ($('rulesPresetSelect')) $('rulesPresetSelect').hidden = isManifest;
    if ($('btnRulesResetDefault')) $('btnRulesResetDefault').textContent = '恢复默认';
    const preview = copperPreviews.get(rulesModalSelectedNode);
    if (preview) {
      renderCopperPreview(pane, preview, d);
      pane.scrollTop = nodeChanged ? 0 : prevEditorScrollTop;
      return;
    }
    if (isManifest) {
      ManifestRulesEditor.renderNode(pane, rulesModalSelectedNode);
      pane.scrollTop = nodeChanged ? 0 : prevEditorScrollTop;
      return;
    }
    const u = d.unit || 'mm';
    const dimUnit = u === 'mil' ? 'mil' : 'mm';

    let secTitle = '';
    let tableHtml = '';
    let noteText = '';

    if (rulesModalSelectedNode === 'dc_ir') {
      secTitle = '走线宽度';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>线宽规则 (所有铜层)</th><th>最小</th><th>默认</th><th>最大</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>导线宽度</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.02', min: '0.08', className: 'jlc-rules-cell-input', rowLabel: '导线宽度', colLabel: '最小', value: toDisplayDim(d.minTraceWidthMm, u), attrs: { 'data-rdim': 'minTraceWidthMm' } }) + '</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.02', min: '0.10', className: 'jlc-rules-cell-input', rowLabel: '导线宽度', colLabel: '默认', value: toDisplayDim(d.defaultTraceWidthMm, u), attrs: { 'data-rdim': 'defaultTraceWidthMm' } }) + '</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.1', min: '0.2', className: 'jlc-rules-cell-input', rowLabel: '导线宽度', colLabel: '最大', value: toDisplayDim(d.maxTraceWidthMm, u), attrs: { 'data-rdim': 'maxTraceWidthMm' } }) + '</td>' +
          '<td class="mono">' + dimUnit + '</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'drop') {
      secTitle = '直流压降';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>检查项</th><th>警告阈值</th><th>严重阈值</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>电源压降占比 (ΔV / Vdd)</td>' +
          '<td>' + renderThresholdInput(d, 'dropWarnPct') + '</td>' +
          '<td>' + renderThresholdInput(d, 'dropErrorPct') + '</td>' +
          '<td class="mono">%</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'density') {
      secTitle = '铜皮电流密度';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>检查项</th><th>警告阈值</th><th>严重阈值</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>铜皮电流密度 (|J|)</td>' +
          '<td>' + renderThresholdInput(d, 'jWarnAMm2') + '</td>' +
          '<td>' + renderThresholdInput(d, 'jErrorAMm2') + '</td>' +
          '<td class="mono">A/mm²</td></tr>' +
        '<tr><td>邻近热点合并距离</td>' +
          '<td colspan="2">' + EDS.TableControl({ type: 'number', step: '0.5', min: '0', className: 'jlc-rules-cell-input', rowLabel: '邻近热点合并距离', colLabel: '阈值', value: toDisplayDim(d.hotspotMergeRadiusMm ?? 6.0, u), attrs: { 'data-rdim': 'hotspotMergeRadiusMm', 'data-allow-zero': '1' } }) + '</td>' +
          '<td class="mono">' + dimUnit + '（0 = 不合并）</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'via_thermal') {
      secTitle = '过孔载流';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>参数项</th><th>默认 / 阈值</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>过孔允许温升预算 (ΔT)</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '1', min: '5', className: 'jlc-rules-cell-input', rowLabel: '过孔允许温升预算 (ΔT)', colLabel: '默认 / 阈值', value: Number(d.viaTargetTempRiseC).toFixed(1), attrs: { 'data-rkey': 'viaTargetTempRiseC' } }) + '</td>' +
          '<td class="mono">K</td></tr>' +
        '<tr><td>过孔负载率警告线</td>' +
          '<td>' + renderThresholdInput(d, 'viaWarnUtilPct') + '</td>' +
          '<td class="mono">%</td></tr>' +
        '<tr><td>过孔负载率严重线</td>' +
          '<td>' + renderThresholdInput(d, 'viaErrorUtilPct') + '</td>' +
          '<td class="mono">%</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'thermal_setup') {
      secTitle = '散热条件';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>参数项</th><th>默认 / 阈值</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>环境温度 (Ambient)</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '5', min: '0', className: 'jlc-rules-cell-input', rowLabel: '环境温度 (Ambient)', colLabel: '默认 / 阈值', value: Number(d.ambientTempC).toFixed(0), attrs: { 'data-rkey': 'ambientTempC' } }) + '</td>' +
          '<td class="mono">°C</td></tr>' +
        '<tr><td>触发散热过孔建议的最小温升</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '1', min: '1', className: 'jlc-rules-cell-input', rowLabel: '触发散热过孔建议的最小温升', colLabel: '默认 / 阈值', value: Number(d.minThermalViaRiseC).toFixed(1), attrs: { 'data-rkey': 'minThermalViaRiseC' } }) + '</td>' +
          '<td class="mono">K</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'temp_gnd') {
      secTitle = '板温限制';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>检查项</th><th>警告阈值</th><th>严重阈值</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>绝对板温 (Tmax)</td>' +
          '<td>' + renderThresholdInput(d, 'tempWarnC') + '</td>' +
          '<td>' + renderThresholdInput(d, 'tempErrorC') + '</td>' +
          '<td class="mono">°C</td></tr>' +
        '<tr><td>相对温升 (ΔT)</td>' +
          '<td>' + renderThresholdInput(d, 'tempRiseWarnC') + '</td>' +
          '<td>' + renderThresholdInput(d, 'tempRiseErrorC') + '</td>' +
          '<td class="mono">K</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'bounce') {
      secTitle = '地弹噪声';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>检查项</th><th>警告阈值</th><th>严重阈值</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>模拟地弹噪声</td>' +
          '<td>' + renderThresholdInput(d, 'gndNoiseAnalogWarnMv') + '</td>' +
          '<td>' + renderThresholdInput(d, 'gndNoiseAnalogErrorMv') + '</td>' +
          '<td class="mono">mV</td></tr>' +
        '<tr><td>数字地弹噪声</td>' +
          '<td>' + renderThresholdInput(d, 'gndNoiseDigitalWarnMv') + '</td>' +
          '<td>' + renderThresholdInput(d, 'gndNoiseDigitalErrorMv') + '</td>' +
          '<td class="mono">mV</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'impedance') {
      secTitle = '单端阻抗';
      const z0Label = typeof EDS !== 'undefined' && EDS && typeof EDS.TermText === 'function'
        ? EDS.TermText('z0', '单端特征阻抗 (Z0)')
        : escapeHtml('单端特征阻抗 (Z0)');
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>检查项</th><th>目标值</th><th>允许公差 / 上限</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>' + z0Label + '</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '1', min: '20', className: 'jlc-rules-cell-input', rowLabel: '单端特征阻抗 (Z0)', colLabel: '目标值', value: Number(d.seTargetZ0Ohm).toFixed(1), attrs: { 'data-rkey': 'seTargetZ0Ohm' } }) + '</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '1', min: '2', className: 'jlc-rules-cell-input', rowLabel: '单端特征阻抗 (Z0)', colLabel: '允许公差 (%)', value: Number(d.impedanceTolPct).toFixed(1), attrs: { 'data-rkey': 'impedanceTolPct' }, suffixHtml: ' %' }) + '</td>' +
          '<td class="mono">Ω</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'diff_z') {
      secTitle = '差分阻抗';
      const zdiffLabel = typeof EDS !== 'undefined' && EDS && typeof EDS.TermText === 'function'
        ? EDS.TermText('zdiff', '差分阻抗 (Zdiff)')
        : escapeHtml('差分阻抗 (Zdiff)');
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>检查项</th><th>目标值</th><th>允许公差 / 上限</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>' + zdiffLabel + '</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '5', min: '50', className: 'jlc-rules-cell-input', rowLabel: '差分阻抗 (Zdiff)', colLabel: '目标值', value: Number(d.dpTargetZdiffOhm).toFixed(1), attrs: { 'data-rkey': 'dpTargetZdiffOhm' } }) + '</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '1', min: '1', className: 'jlc-rules-cell-input', rowLabel: '差分阻抗 (Zdiff)', colLabel: '允许偏斜上限 (ps)', value: Number(d.maxSkewPs).toFixed(1), attrs: { 'data-rkey': 'maxSkewPs' }, suffixHtml: ' ps' }) + '</td>' +
          '<td class="mono">Ω / ps</td></tr>' +
        '</tbody></table>';
      noteText = 'USB 差分对目标通常为 90 Ω，以太网/PCIe/HDMI 为 100 Ω；低速控制/调试线仅作参考。';
    } else if (rulesModalSelectedNode === 'return_path_si') {
      secTitle = '回流跨分割';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>参数项</th><th>配置值</th><th>单位 / 说明</th></tr></thead><tbody>' +
        '<tr><td>跨分割严重度判定线</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.5', min: '0.5', className: 'jlc-rules-cell-input', rowLabel: '跨分割严重度判定线', colLabel: '配置值', value: Number(d.returnPathErrorScore).toFixed(1), attrs: { 'data-rkey': 'returnPathErrorScore' } }) + '</td>' +
          '<td class="mono">分</td></tr>' +
        '<tr><td>同线邻近触发合并距离</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.5', min: '0', className: 'jlc-rules-cell-input', rowLabel: '同线邻近触发合并距离', colLabel: '配置值', value: toDisplayDim(d.returnPathMergeRadiusMm ?? 3.0, u), attrs: { 'data-rdim': 'returnPathMergeRadiusMm', 'data-allow-zero': '1' } }) + '</td>' +
          '<td class="mono">' + dimUnit + '（0 = 不合并）</td></tr>' +
        '</tbody></table>';
      noteText = '同一条信号线在合并距离内多次触发过孔挖空或跨分割时，自动合并为一条记录并汇总跨距，避免重复告警堆叠。';
    } else if (rulesModalSelectedNode === 'z_solver') {
      secTitle = '阻抗求解';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>参数项</th><th>配置值</th><th>单位 / 说明</th></tr></thead><tbody>' +
        '<tr><td>默认介电常数 (εr)</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.1', min: '1.0', max: '20', className: 'jlc-rules-cell-input', rowLabel: '默认介电常数 (εr)', colLabel: '配置值', value: Number(d.defaultEr).toFixed(2), attrs: { 'data-rkey': 'defaultEr' } }) + '</td>' +
          '<td class="mono">FR-4 常用 4.2–4.6</td></tr>' +
        '<tr><td>差分对最小耦合比例</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.05', min: '0.05', max: '1.0', className: 'jlc-rules-cell-input', rowLabel: '差分对最小耦合比例', colLabel: '配置值', value: Number(d.minCoupledRatio).toFixed(2), attrs: { 'data-rkey': 'minCoupledRatio' } }) + '</td>' +
          '<td class="mono">0..1</td></tr>' +
        '<tr><td>自动检测共面波导 (CPWG)</td>' +
          '<td><label class="jlc-mf-chk"><input type="checkbox" data-rbool="detectCpwg"' + (d.detectCpwg !== false ? ' checked' : '') + ' /><span>启用</span></label></td>' +
          '<td class="mono">开关</td></tr>' +
        '<tr><td>阻抗计入阻焊层影响</td>' +
          '<td><label class="jlc-mf-chk"><input type="checkbox" data-rbool="includeSoldermask"' + (d.includeSoldermask !== false ? ' checked' : '') + ' /><span>启用</span></label></td>' +
          '<td class="mono">开关</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'reference_net') {
      secTitle = '低速参考网络';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>参数项</th><th>配置值</th><th>单位 / 说明</th></tr></thead><tbody>' +
        '<tr><td>低速参考网络匹配正则</td>' +
          '<td colspan="2">' + EDS.TableControl({ type: 'text', className: 'jlc-mf-input-wide mono', rowLabel: '低速参考网络匹配正则', colLabel: '配置值', placeholder: '留空使用内置低速过滤规则，如 ^(LED|BTN|I2C)', value: d.lowSpeedNetPattern || '', attrs: { 'data-rstr': 'lowSpeedNetPattern' } }) + '</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'via_size') {
      secTitle = '缝合过孔';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>过孔类型</th><th>钻孔直径</th><th>焊盘外径</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>地回流缝合过孔</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.05', min: '0.15', className: 'jlc-rules-cell-input', rowLabel: '地回流缝合过孔', colLabel: '钻孔直径', value: toDisplayDim(d.stitchViaDrillMm, u), attrs: { 'data-rdim': 'stitchViaDrillMm' } }) + '</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.05', min: '0.30', className: 'jlc-rules-cell-input', rowLabel: '地回流缝合过孔', colLabel: '焊盘外径', value: toDisplayDim(d.stitchViaPadMm, u), attrs: { 'data-rdim': 'stitchViaPadMm' } }) + '</td>' +
          '<td class="mono">' + dimUnit + '</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'parallel_via') {
      secTitle = '载流过孔';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>过孔类型</th><th>钻孔直径</th><th>焊盘外径</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>电源并联载流过孔</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.05', min: '0.15', className: 'jlc-rules-cell-input', rowLabel: '电源并联载流过孔', colLabel: '钻孔直径', value: toDisplayDim(d.currentViaDrillMm, u), attrs: { 'data-rdim': 'currentViaDrillMm' } }) + '</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.05', min: '0.30', className: 'jlc-rules-cell-input', rowLabel: '电源并联载流过孔', colLabel: '焊盘外径', value: toDisplayDim(d.currentViaPadMm, u), attrs: { 'data-rdim': 'currentViaPadMm' } }) + '</td>' +
          '<td class="mono">' + dimUnit + '</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'patch_limits') {
      secTitle = '走线加宽';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>参数项</th><th>默认 / 阈值</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>走线加宽目标倍率</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.1', min: '1.05', max: '5.0', className: 'jlc-rules-cell-input', rowLabel: '走线加宽目标倍率', colLabel: '默认 / 阈值', value: Number(d.widenFactor).toFixed(2), attrs: { 'data-rkey': 'widenFactor' } }) + '</td>' +
          '<td class="mono">x</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'patch_count') {
      secTitle = '补丁数量';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>参数项</th><th>默认 / 阈值</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>单类补丁最大推荐数量</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '1', min: '1', max: '50', className: 'jlc-rules-cell-input', rowLabel: '单类补丁最大推荐数量', colLabel: '默认 / 阈值', value: Number(d.maxPatchesPerKind).toFixed(0), attrs: { 'data-rkey': 'maxPatchesPerKind' } }) + '</td>' +
          '<td class="mono">条</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'clearance') {
      secTitle = '铜皮间距';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>净空项</th><th>最小安全距离</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>外层铜皮 / 走线安全间距</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.02', min: '0.08', className: 'jlc-rules-cell-input', rowLabel: '外层铜皮 / 走线安全间距', colLabel: '最小安全距离', value: toDisplayDim(d.clearanceMm, u), attrs: { 'data-rdim': 'clearanceMm' } }) + '</td>' +
          '<td class="mono">' + dimUnit + '</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'hole_gap') {
      secTitle = '钻孔净空';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>净空项</th><th>最小安全距离</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>钻孔到铜皮安全间距 (Hole Clearance)</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.02', min: '0.08', className: 'jlc-rules-cell-input', rowLabel: '钻孔到铜皮安全间距 (Hole Clearance)', colLabel: '最小安全距离', value: toDisplayDim(d.holeClearanceMm, u), attrs: { 'data-rdim': 'holeClearanceMm' } }) + '</td>' +
          '<td class="mono">' + dimUnit + '</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'antipad') {
      secTitle = '反焊盘净空';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>净空项</th><th>最小安全距离</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>' + EDS.TermText('antipad', '内层反焊盘净空 (Antipad)') + '</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.02', min: '0.10', className: 'jlc-rules-cell-input', rowLabel: '内层反焊盘净空 (Antipad)', colLabel: '最小安全距离', value: toDisplayDim(d.antipadClearanceMm, u), attrs: { 'data-rdim': 'antipadClearanceMm' } }) + '</td>' +
          '<td class="mono">' + dimUnit + '</td></tr>' +
        '</tbody></table>';
    } else if (rulesModalSelectedNode === 'edge_gap') {
      secTitle = '板边净空';
      tableHtml =
        '<table class="jlc-rules-table"><thead><tr><th>净空项</th><th>最小安全距离</th><th>单位</th></tr></thead><tbody>' +
        '<tr><td>板边安全间距 (Board Edge)</td>' +
          '<td>' + EDS.TableControl({ type: 'number', step: '0.05', min: '0.10', className: 'jlc-rules-cell-input', rowLabel: '板边安全间距 (Board Edge)', colLabel: '最小安全距离', value: toDisplayDim(d.boardEdgeClearanceMm, u), attrs: { 'data-rdim': 'boardEdgeClearanceMm' } }) + '</td>' +
          '<td class="mono">' + dimUnit + '</td></tr>' +
        '</tbody></table>';
    }

    pane.innerHTML =
      '<div class="jlc-rules-form-row">' +
        EDS.FormField({
          id: 'rulesProfileName',
          type: 'text',
          label: '名称:',
          labelClass: 'jlc-rules-form-label',
          className: 'jlc-rules-name-input',
          value: d.activeProfileName || '常规 1oz',
        }) +
        '<button id="btnRulesMarkDefault" type="button" class="jlc-rules-btn jlc-rules-btn-secondary">默认</button>' +
        (hasEda() && eda.pcb_Drc && typeof eda.pcb_Drc.getCurrentRuleConfiguration === 'function'
          ? '<button id="btnRulesSyncFromEda" type="button" class="jlc-rules-btn jlc-rules-btn-secondary" title="从嘉立创 EDA 当前 DRC 规则读取布线">从 EDA 同步</button>'
          : '') +
      '</div>' +
      '<div class="jlc-rules-form-row">' +
        EDS.FormField({
          id: 'rulesUnitSelect',
          tag: 'select',
          label: '单位:',
          labelClass: 'jlc-rules-form-label',
          className: 'jlc-rules-unit-select',
          optionsHtml:
            '<option value="mm"' + (u === 'mm' ? ' selected' : '') + '>mm</option>' +
            '<option value="mil"' + (u === 'mil' ? ' selected' : '') + '>mil</option>',
        }) +
        EDS.FormField({
          id: 'rulesRulerUnitSelect',
          tag: 'select',
          label: '画布刻度单位',
          className: 'jlc-rules-unit-select',
          optionsHtml:
            '<option value="mm">mm</option>' +
            '<option value="mil"' + (d.rulerUnit === 'mil' ? ' selected' : '') + '>mil</option>',
        }) +
      '</div>' +
      '<div class="jlc-rules-sec-title">' + escapeHtml(secTitle) + '</div>' +
      tableHtml +
      (noteText ? '<div class="jlc-rules-note">' + escapeHtml(noteText) + '</div>' : '');

    const nameInp = /** @type {HTMLInputElement} */ ($('rulesProfileName'));
    if (nameInp) {
      nameInp.addEventListener('change', () => {
        draftDesignRules.activeProfileName = nameInp.value.trim() || 'customRule';
      });
    }
    const unitSel = /** @type {HTMLSelectElement} */ ($('rulesUnitSelect'));
    if (unitSel) {
      unitSel.addEventListener('change', () => {
        draftDesignRules.unit = unitSel.value === 'mil' ? 'mil' : 'mm';
        renderRulesEditor();
      });
    }
    const rulerUnitSel = /** @type {HTMLSelectElement} */ ($('rulesRulerUnitSelect'));
    rulerUnitSel.addEventListener('change', () => {
      draftDesignRules.rulerUnit = rulerUnitSel.value === 'mil' ? 'mil' : 'mm';
    });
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
          if (!hasEda() || !eda.pcb_Drc || typeof eda.pcb_Drc.getCurrentRuleConfiguration !== 'function') {
            showBanner('请先在嘉立创 EDA 中打开一个 PCB 页面，然后再同步当前 DRC 规则。', 'warn', {
              title: '尚未打开 PCB 文档',
            });
            return;
          }
          const edaCtx = typeof readEdaProjectContext === 'function' ? await readEdaProjectContext() : {};
          if (edaCtx.probedPcb && !edaCtx.hasOpenPcb) {
            showBanner('当前未打开 PCB 页面，请在嘉立创 EDA 中切换到 PCB 文档后再同步 DRC 规则。', 'warn', {
              title: '尚未打开 PCB 文档',
            });
            return;
          }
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
          showBanner('已从嘉立创 EDA 同步当前 DRC 布线规则。', 'ok');
        } catch (err) {
          showErrorBanner(err, '同步 EDA 规则失败');
        }
      });
    }

    /** @type {NodeListOf<HTMLInputElement>} */ (pane.querySelectorAll('[data-rkey]')).forEach((inp) => {
      const k = inp.getAttribute('data-rkey');
      const isThreshold = inp.hasAttribute('data-threshold');
      inp.addEventListener(isThreshold ? 'input' : 'change', () => {
        const v = inp.valueAsNumber;
        if (k && (isThreshold || Number.isFinite(v))) {
          draftDesignRules[k] = v;
          draftDesignRules.preset = 'custom';
          if ($('rulesPresetSelect')) $('rulesPresetSelect').value = 'custom';
          if (isThreshold) showRulesConfigError('');
        }
      });
    });
    /** @type {NodeListOf<HTMLInputElement>} */ (pane.querySelectorAll('[data-rdim]')).forEach((inp) => {
      inp.addEventListener('change', () => {
        const k = inp.getAttribute('data-rdim');
        const allowZero = inp.getAttribute('data-allow-zero') === '1';
        const mm = fromDisplayDim(inp.value, draftDesignRules.unit || 'mm', allowZero);
        if (k && mm != null) {
          draftDesignRules[k] = Number(mm.toFixed(4));
          draftDesignRules.preset = 'custom';
          if ($('rulesPresetSelect')) $('rulesPresetSelect').value = 'custom';
        }
      });
    });
    /** @type {NodeListOf<HTMLInputElement | HTMLSelectElement>} */ (pane.querySelectorAll('[data-ckey]')).forEach((el) => {
      el.addEventListener('change', () => {
        const k = el.getAttribute('data-ckey');
        if (!k) return;
        const cc = normalizeCanvasControls(draftDesignRules.canvasControls);
        const val = String(el.value || '').trim();
        if (val) cc[k] = val;
        draftDesignRules.canvasControls = cc;
      });
    });
    /** @type {NodeListOf<HTMLInputElement>} */ (pane.querySelectorAll('[data-rbool]')).forEach((cb) => {
      cb.addEventListener('change', () => {
        const k = cb.getAttribute('data-rbool');
        if (k) {
          draftDesignRules[k] = Boolean(cb.checked);
          draftDesignRules.preset = 'custom';
          if ($('rulesPresetSelect')) $('rulesPresetSelect').value = 'custom';
        }
      });
    });
    /** @type {NodeListOf<HTMLInputElement>} */ (pane.querySelectorAll('[data-rstr]')).forEach((inp) => {
      inp.addEventListener('change', () => {
        const k = inp.getAttribute('data-rstr');
        if (k) {
          draftDesignRules[k] = inp.value.trim();
          draftDesignRules.preset = 'custom';
          if ($('rulesPresetSelect')) $('rulesPresetSelect').value = 'custom';
        }
      });
    });
    pane.scrollTop = nodeChanged ? 0 : prevEditorScrollTop;
  }

  function showRulesConfigError(message) {
    const alert = $('rulesConfigError');
    if (!alert) return;
    alert.textContent = message;
    alert.hidden = !message;
    $('rulesEditorPane')?.querySelector('[data-threshold][aria-invalid]')?.removeAttribute('aria-invalid');
  }

  function validateRulesDraft() {
    const error = thresholdError(draftDesignRules);
    showRulesConfigError(error?.message || '');
    if (!error) return true;
    if (rulesModalSelectedNode !== error.node) {
      rulesModalSelectedNode = error.node;
      rulesModalTopTab = findTabForRuleNode(error.node);
      if ($('wbRuleSearch')) $('wbRuleSearch').value = '';
      syncRulesTopTabs();
      renderRulesTree({ resetScroll: true });
      renderRulesEditor();
    }
    const field = /** @type {HTMLInputElement|null} */ ($('rulesEditorPane')?.querySelector(`[data-rkey="${error.key}"]`));
    field?.setAttribute('aria-invalid', 'true');
    field?.focus();
    return false;
  }

  async function applyDraftDesignRules(closeAfter) {
    if (!validateRulesDraft()) return;
    const rulerChanged = activeDesignRules.rulerUnit !== draftDesignRules.rulerUnit;
    const ambientChanged = Number(activeDesignRules.ambientTempC) !== Number(draftDesignRules.ambientTempC);
    const canvasControlsChanged = JSON.stringify(normalizeCanvasControls(activeDesignRules.canvasControls))
      !== JSON.stringify(normalizeCanvasControls(draftDesignRules.canvasControls));
    const topoStyleChanged = JSON.stringify(TopologyStyles.normalize(activeDesignRules.topologyStyle))
      !== JSON.stringify(TopologyStyles.normalize(draftDesignRules.topologyStyle));
    const physicalChanged = Object.keys(DEFAULT_DESIGN_RULES).some((k) =>
      k !== 'topologyStyle' && k !== 'rulerUnit' && k !== 'canvasControls' && activeDesignRules[k] !== draftDesignRules[k]
    );
    activeDesignRules = copyDesignRules(draftDesignRules);
    saveStoredDesignRules(activeDesignRules);
    if (rulerChanged) Bus.emit('pcb-ruler-unit', activeDesignRules.rulerUnit);
    if (canvasControlsChanged) Bus.emit('canvas-controls-changed', activeDesignRules.canvasControls);
    if (topoStyleChanged) TopologyStyles.preview(activeDesignRules.topologyStyle);
    if (ambientChanged && typeof state !== 'undefined' && state && state.intentData && typeof state.intentData === 'object') {
      AppStore.patchIntent({ intentData: Object.assign({}, state.intentData, { ambient_temp_c: Number(activeDesignRules.ambientTempC) }) }, { silent: true });
    }
    syncAmbientTempOverrideUi();

    const changedDomains = [];
    if (physicalChanged) changedDomains.push('design_rules');
    if (ambientChanged && changedDomains.indexOf('power_intent') < 0) changedDomains.push('power_intent');

    try {
      if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor) {
        const mfRes = await ManifestRulesEditor.saveManifestIfDirty();
        if (mfRes && mfRes.saved && Array.isArray(mfRes.changedDomains)) {
          mfRes.changedDomains.forEach((d) => { if (changedDomains.indexOf(d) < 0) changedDomains.push(d); });
        }
        const piRes = await ManifestRulesEditor.saveIntentIfDirty();
        if (piRes && piRes.saved && Array.isArray(piRes.changedDomains)) {
          piRes.changedDomains.forEach((d) => { if (changedDomains.indexOf(d) < 0) changedDomains.push(d); });
        }
      }
    } catch (err) {
      showErrorBanner(err, '保存项目配置失败');
      if (!closeAfter) renderRulesEditor();
      return;
    }

    if (closeAfter) closeDesignRulesModal();
    if (changedDomains.length === 0) {
      if (canvasControlsChanged) {
        showBanner('已应用画布交互与快捷键设置。', 'ok');
        return;
      }
      if (rulerChanged) {
        showBanner('已应用设计规则，画布刻度单位为 ' + activeDesignRules.rulerUnit + '。', 'ok');
        return;
      }
      showBanner('已应用设计规则，拓扑样式为「' + TopologyStyles.selected(activeDesignRules.topologyStyle).name + '」。', 'ok');
      return;
    }

    AppStore.patchUi({ rulesDirty: true });
    invalidateBoardClientCache(state.geometryHash || state.boardToken);
    if (typeof renderKpis === 'function') renderKpis();
    if (typeof renderRightPane === 'function') renderRightPane();
    if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
    if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
      EpConfigBus.emitChange(changedDomains, { source: 'rules_modal' });
    }
    const autoOn = typeof EpConfigBus !== 'undefined' && EpConfigBus && EpConfigBus.isAutoReloadEnabled();
    showBanner(
      autoOn
        ? '配置已保存并应用，正在自动热重载当前视图…'
        : ('设计规则已应用（' + (activeDesignRules.activeProfileName || '自定义配置') + '），点击「同步并检查」将按新规则重算。'),
      'ok'
    );
  }

  function hasRuleNode(nodeId) {
    for (let i = 0; i < RULES_TREE_GROUPS.length; i += 1) {
      const grp = RULES_TREE_GROUPS[i];
      for (let j = 0; j < grp.subs.length; j += 1) {
        const sub = grp.subs[j];
        for (let k = 0; k < sub.items.length; k += 1) {
          if (sub.items[k].id === nodeId) return true;
        }
      }
    }
    return false;
  }

  function findTabForRuleNode(nodeId) {
    for (let i = 0; i < RULES_TREE_GROUPS.length; i += 1) {
      const grp = RULES_TREE_GROUPS[i];
      for (let j = 0; j < grp.subs.length; j += 1) {
        const sub = grp.subs[j];
        for (let k = 0; k < sub.items.length; k += 1) {
          if (sub.items[k].id === nodeId) return sub.items[k].tab || 'manage';
        }
      }
    }
    return 'manage';
  }

  let rulesModalPrevFocus = null;

  function getRulesModalFocusables(container) {
    if (!container || typeof container.querySelectorAll !== 'function') return [];
    const nodes = container.querySelectorAll(
      'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])'
    );
    const out = [];
    for (let i = 0; i < nodes.length; i += 1) {
      const el = nodes[i];
      if (!el || el.hidden) continue;
      if (el.classList && el.classList.contains('hidden-file')) continue;
      if (typeof el.closest === 'function' && el.closest('[hidden]')) continue;
      if (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function') {
        const cs = window.getComputedStyle(el);
        if (cs && (cs.display === 'none' || cs.visibility === 'hidden')) continue;
      }
      if (typeof el.getClientRects === 'function' && el.getClientRects().length === 0) continue;
      out.push(el);
    }
    return out;
  }

  function saveTopologyStyleRule(nextStyle) {
    activeDesignRules.topologyStyle = TopologyStyles.normalize(nextStyle);
    draftDesignRules.topologyStyle = TopologyStyles.normalize(nextStyle);
    saveStoredDesignRules(activeDesignRules);
    TopologyStyles.preview(activeDesignRules.topologyStyle);
    showBanner('已应用拓扑样式「' + TopologyStyles.selected(activeDesignRules.topologyStyle).name + '」。', 'ok');
  }

  async function handoffToPowerIntentEditor() {
    const bd = $('rulesModalBackdrop');
    if (bd && bd.classList && bd.classList.contains('open')) {
      const closed = await requestCloseDesignRulesModal();
      if (!closed) return false;
    }
    if (typeof Router !== 'undefined' && Router && typeof Router.navigate === 'function') {
      Router.navigate('physics');
    } else if (typeof Router !== 'undefined' && Router && typeof Router.go === 'function') {
      Router.go('physics');
    }
    if (typeof openIntentDrawer === 'function') {
      openIntentDrawer({ fullSheet: true });
    } else if (!state.intentOpen && $('btnIntentToggle')) {
      $('btnIntentToggle').click();
    } else if (typeof PhysicsPanel !== 'undefined' && PhysicsPanel && typeof PhysicsPanel.drawer === 'function') {
      PhysicsPanel.drawer('intentDrawer', true);
    }
    return true;
  }

  async function handoffToTopologyStyleEditor(nodeId, opts) {
    const bd = $('rulesModalBackdrop');
    if (bd && bd.classList && bd.classList.contains('open')) {
      const closed = await requestCloseDesignRulesModal();
      if (!closed) return false;
    }
    if (typeof Router !== 'undefined' && Router && typeof Router.navigate === 'function') {
      Router.navigate('topology', { trigger: 'rules_handoff' });
    } else if (typeof TopologyWorkbench !== 'undefined' && TopologyWorkbench && typeof TopologyWorkbench.open === 'function' && (!TopologyWorkbench.isOpen || !TopologyWorkbench.isOpen())) {
      TopologyWorkbench.open();
    }
    if (typeof TopologyWorkbench !== 'undefined' && TopologyWorkbench && typeof TopologyWorkbench.openStyleEditor === 'function') {
      TopologyWorkbench.openStyleEditor(nodeId || 'topo_cards', opts);
    }
    return true;
  }

  const RULE_NODE_ALIASES = {
    si_imp: 'impedance',
  };

  function openDesignRulesModal(initialNode, opts) {
    const reqNode = typeof initialNode === 'string' ? initialNode.trim() : '';
    if (reqNode && reqNode.startsWith('pi_')) {
      handoffToPowerIntentEditor();
      return;
    }
    if (reqNode === 'topo_cards' || reqNode === 'topo_lines') {
      handoffToTopologyStyleEditor(reqNode, opts);
      return;
    }
    draftDesignRules = copyDesignRules(activeDesignRules);
    const bd = $('rulesModalBackdrop');
    if (!bd) return;
    showRulesConfigError('');
    const o = opts && typeof opts === 'object' ? opts : {};
    if (!bd.classList.contains('open') && typeof document !== 'undefined' && document.activeElement) {
      rulesModalPrevFocus = o.returnFocus || document.activeElement;
    }
    if ($('wbRuleSearch')) $('wbRuleSearch').value = '';
    if (typeof WorkspaceLayout !== 'undefined' && WorkspaceLayout.standard() && rulesModalTopTab === 'manage') {
      rulesModalTopTab = findTabForRuleNode(rulesModalSelectedNode);
    }
    if (typeof initialNode === 'string' && initialNode.trim()) {
      const rawRequested = initialNode.trim();
      const requested = Object.prototype.hasOwnProperty.call(RULE_NODE_ALIASES, rawRequested)
        ? RULE_NODE_ALIASES[rawRequested]
        : rawRequested;
      rulesModalSelectedNode = hasRuleNode(requested) ? requested : 'dc_ir';
      rulesModalTopTab = findTabForRuleNode(rulesModalSelectedNode);
    } else if (!hasRuleNode(rulesModalSelectedNode)) {
      rulesModalSelectedNode = 'dc_ir';
      rulesModalTopTab = findTabForRuleNode(rulesModalSelectedNode);
    }
    if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor) {
      ManifestRulesEditor.resetIntentDraftFromState();
      if (o.prefillWaiver) {
        ManifestRulesEditor.prefillWaiver(o.prefillWaiver);
      }
    }
    syncRulesTopTabs();
    if ($('rulesPresetSelect')) {
      $('rulesPresetSelect').value = DESIGN_RULE_PRESETS[draftDesignRules.preset] ? draftDesignRules.preset : 'custom';
    }
    renderRulesTree();
    renderRulesEditor();
    bd.classList.add('open');
    if (typeof bd.showModal === 'function' && !bd.open) {
      try {
        bd.showModal();
      } catch (_e) {
        bd.setAttribute?.('open', 'open');
      }
    }
    const dialog = /** @type {HTMLElement|null} */ (bd.querySelector?.('.jlc-rules-dialog'));
    const focusables = getRulesModalFocusables(dialog || bd);
    const firstFocus = focusables[0] || dialog;
    if (firstFocus && typeof firstFocus.focus === 'function') {
      try { firstFocus.focus(); } catch (_e) {}
    }

    if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.loadManifestFromBridge === 'function') {
      ManifestRulesEditor.loadManifestFromBridge().then(() => {
        if (bd.classList.contains('open') && ManifestRulesEditor.isManifestNode(rulesModalSelectedNode)) {
          renderRulesEditor();
        }
      }).catch(() => {});
    }
  }

  function closeTopologyColorPicker(restoreFocus = true) {
    const picker = $('topoColorPicker');
    if (!picker || picker.hidden) return;
    const opener = /** @type {HTMLElement|null} */ (picker.parentElement?.querySelector('[data-color][aria-expanded="true"]'));
    picker.hidden = true;
    if (opener) {
      opener.setAttribute('aria-expanded', 'false');
      if (restoreFocus) opener.focus();
    }
  }

  let rulesDiscardPromptOpen = false;

  function hasUnsavedDesignRuleChanges() {
    if (!draftDesignRules || !activeDesignRules) return false;
    if (draftDesignRules.rulerUnit !== activeDesignRules.rulerUnit) return true;
    if (
      JSON.stringify(normalizeCanvasControls(draftDesignRules.canvasControls))
      !== JSON.stringify(normalizeCanvasControls(activeDesignRules.canvasControls))
    ) {
      return true;
    }
    if (
      JSON.stringify(TopologyStyles.normalize(draftDesignRules.topologyStyle))
      !== JSON.stringify(TopologyStyles.normalize(activeDesignRules.topologyStyle))
    ) {
      return true;
    }
    const ruleChanged = Object.keys(DEFAULT_DESIGN_RULES).some((k) =>
      k !== 'topologyStyle' && k !== 'rulerUnit' && k !== 'canvasControls' && draftDesignRules[k] !== activeDesignRules[k]
    );
    if (ruleChanged) return true;
    if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.hasDirtyChanges === 'function') {
      return Boolean(ManifestRulesEditor.hasDirtyChanges());
    }
    return false;
  }

  function closeDesignRulesModal() {
    const bd = $('rulesModalBackdrop');
    closeTopologyColorPicker(false);
    const scopeOverlay = $('rulesScopeOverlay');
    if (scopeOverlay) scopeOverlay.hidden = true;
    if (bd) {
      bd.classList.remove('open');
      if (typeof bd.close === 'function' && bd.open) {
        try { bd.close(); } catch (_e) {}
      } else if (typeof bd.removeAttribute === 'function') {
        bd.removeAttribute('open');
      }
    }
    TopologyStyles.preview(activeDesignRules.topologyStyle);
    const prev = rulesModalPrevFocus;
    rulesModalPrevFocus = null;
    if (prev && prev.isConnected !== false && typeof prev.focus === 'function') {
      try { prev.focus(); } catch (_e) {}
    }
  }

  async function requestCloseDesignRulesModal() {
    const bd = $('rulesModalBackdrop');
    if (!bd || !bd.classList || !bd.classList.contains('open')) return true;
    const confirmBd = $('edsConfirmBackdrop');
    if (rulesDiscardPromptOpen || (confirmBd && confirmBd.classList && confirmBd.classList.contains('open'))) return false;
    if (!hasUnsavedDesignRuleChanges()) {
      closeDesignRulesModal();
      return true;
    }
    if (typeof openSettingsConfirmModal !== 'function') {
      draftDesignRules = copyDesignRules(activeDesignRules);
      if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.discardChanges === 'function') {
        ManifestRulesEditor.discardChanges();
      }
      closeDesignRulesModal();
      return true;
    }
    rulesDiscardPromptOpen = true;
    try {
      const ok = await openSettingsConfirmModal({
        title: '放弃未保存的规则更改？',
        message: '当前设计规则或项目配置有未保存的修改，关闭后这些更改将会丢失。',
        confirmLabel: '放弃更改',
        cancelLabel: '继续编辑',
      });
      if (ok) {
        draftDesignRules = copyDesignRules(activeDesignRules);
        if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.discardChanges === 'function') {
          ManifestRulesEditor.discardChanges();
        }
        closeDesignRulesModal();
        return true;
      }
      return false;
    } finally {
      rulesDiscardPromptOpen = false;
    }
  }

  function bindDesignRulesModal() {
    const bd = $('rulesModalBackdrop');
    if (!bd) return;
    const dialogEl = /** @type {HTMLElement} */ (bd.querySelector('.jlc-rules-dialog'));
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

    if (closeX) closeX.addEventListener('click', () => { void requestCloseDesignRulesModal(); });
    if (cancelBtn) cancelBtn.addEventListener('click', () => { void requestCloseDesignRulesModal(); });
    bd.addEventListener('pointerdown',ev => {
      const picker = $('topoColorPicker');
      if (picker && !picker.contains(/** @type {Node} */ (ev.target))) closeTopologyColorPicker(false);
    },true);
    document.addEventListener('keydown',ev => {
      if (!bd.classList || !bd.classList.contains('open')) return;
      const confirmBd = $('edsConfirmBackdrop');
      if (confirmBd && confirmBd.classList && confirmBd.classList.contains('open')) return;
      const scopeOverlay = $('rulesScopeOverlay');
      const activeScopeDialog = scopeOverlay && !scopeOverlay.hidden ? $('rulesScopeDialog') : null;
      const picker = $('topoColorPicker');
      const activePicker = picker && !picker.hidden ? picker : null;
      if (ev.key === 'Escape') {
        ev.preventDefault();
        ev.stopPropagation();
        ev.stopImmediatePropagation();
        if (activeScopeDialog) closeRulesScopeDialog();
        else if (activePicker) closeTopologyColorPicker();
        else void requestCloseDesignRulesModal();
        return;
      }
      if (ev.key === 'Tab') {
        const dialog = activeScopeDialog || activePicker || dialogEl || bd;
        const focusables = getRulesModalFocusables(dialog);
        if (!focusables.length) {
          ev.preventDefault();
          dialog.focus();
          return;
        }
        const active = typeof document !== 'undefined' ? document.activeElement : null;
        const idx = focusables.indexOf(active);
        if (ev.shiftKey) {
          if (idx <= 0) {
            ev.preventDefault();
            const last = focusables[focusables.length - 1];
            if (last && typeof last.focus === 'function') last.focus();
          }
        } else if (idx === -1 || idx >= focusables.length - 1) {
          ev.preventDefault();
          const first = focusables[0];
          if (first && typeof first.focus === 'function') first.focus();
        }
      }
    },true);
    bd.addEventListener('click', (ev) => {
      if (ev.target === bd) void requestCloseDesignRulesModal();
    });
    bd.addEventListener('cancel', (ev) => {
      ev.preventDefault();
      const scopeOverlay = $('rulesScopeOverlay');
      if (scopeOverlay && !scopeOverlay.hidden) {
        closeRulesScopeDialog();
        return;
      }
      const picker = $('topoColorPicker');
      if (picker && !picker.hidden) closeTopologyColorPicker();
      else void requestCloseDesignRulesModal();
    });
    if (applyBtn) applyBtn.addEventListener('click', () => applyDraftDesignRules(false));
    if (confirmBtn) confirmBtn.addEventListener('click', () => applyDraftDesignRules(true));
    function showUpdatedDraft() {
      showRulesConfigError('');
      if (copperPreviews.has(rulesModalSelectedNode)) {
        rulesModalSelectedNode = 'dc_ir';
        renderRulesTree();
      }
      renderRulesEditor();
    }

    const RULES_BUNDLE_SCHEMA_VERSION = 'eprjphys/rules-bundle/v2';
    const PHYSICAL_RULE_COUNT = Object.keys(DEFAULT_DESIGN_RULES).filter(
      (k) => k !== 'topologyStyle' && k !== 'canvasControls' && k !== 'preset' && k !== 'unit' && k !== 'rulerUnit' && k !== 'activeProfileName'
    ).length;

    const scopeOverlay = $('rulesScopeOverlay');
    const scopeDialog = $('rulesScopeDialog');
    const scopeTitle = $('rulesScopeTitle');
    const scopeMeta = $('rulesScopeMeta');
    const scopeWarnings = $('rulesScopeWarnings');
    const scopeFormatGroup = $('rulesExportFormatGroup');
    const btnScopeClose = $('btnRulesScopeClose');
    const btnScopeCancel = $('btnRulesScopeCancel');
    const btnScopeSubmit = /** @type {HTMLButtonElement | null} */ ($('btnRulesScopeSubmit'));
    const btnFormatBundle = /** @type {HTMLButtonElement | null} */ ($('btnRulesFormatBundle'));
    const btnFormatYaml = /** @type {HTMLButtonElement | null} */ ($('btnRulesFormatYaml'));
    const chkPhysical = /** @type {HTMLInputElement | null} */ ($('rulesScopeChkPhysical'));
    const chkLayout = /** @type {HTMLInputElement | null} */ ($('rulesScopeChkLayout'));
    const chkSignoff = /** @type {HTMLInputElement | null} */ ($('rulesScopeChkSignoff'));
    const subPhysical = $('rulesScopeSubPhysical');
    const subLayout = $('rulesScopeSubLayout');
    const subSignoff = $('rulesScopeSubSignoff');

    /** @type {'export' | 'import' | null} */
    let scopeDialogMode = null;
    /** @type {'bundle' | 'yaml'} */
    let exportFormat = 'bundle';
    let exportSavedChecks = { physical_rules: true, layout_limits: true, signoff_manifest: true };
    /** @type {any} */
    let pendingImportPreview = null;
    /** @type {HTMLElement | null} */
    let scopeReturnFocus = null;

    function triggerRulesTextDownload(filename, text, mimeType) {
      const blob = new Blob([text], { type: mimeType || 'application/json;charset=utf-8' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }

    function getActiveResetDomain() {
      if (rulesModalTopTab === 'layout' || (rulesModalTopTab === 'manage' && rulesModalSelectedNode === 'mf_layout_limits')) {
        return { id: 'layout_limits', label: '版图审查项' };
      }
      const isMf = typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && ManifestRulesEditor.isManifestNode(rulesModalSelectedNode);
      if (rulesModalTopTab === 'signoff' || (rulesModalTopTab === 'manage' && isMf && rulesModalSelectedNode !== 'mf_layout_limits')) {
        return { id: 'signoff_manifest', label: '项目签核配置' };
      }
      return { id: 'physical_rules', label: '物理设计规则' };
    }

    function getManifestExportSnapshot() {
      if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.getBundleExportData === 'function') {
        return ManifestRulesEditor.getBundleExportData();
      }
      return {
        layout_limits: {},
        signoff_manifest: { targets: {}, gates: {}, constraints: {}, waivers: [] },
        yaml_text: '',
        stats: { layoutCustomCount: 0, targetCount: 0, waiverCount: 0, has3dGate: false },
      };
    }

    function setScopeRowState(rowKey, chk, subEl, opts) {
      const row = scopeOverlay?.querySelector(`[data-scope-row="${rowKey}"]`);
      if (chk) {
        chk.disabled = Boolean(opts.disabled);
        chk.checked = Boolean(opts.checked);
      }
      if (row) {
        row.classList.toggle('is-disabled', Boolean(opts.disabled));
      }
      if (subEl && opts.sub !== undefined) {
        subEl.textContent = opts.sub;
      }
    }

    function syncScopeSubmitState() {
      if (!btnScopeSubmit) return;
      if (scopeDialogMode === 'export' && exportFormat === 'yaml') {
        btnScopeSubmit.disabled = false;
        return;
      }
      const anyChecked = Boolean(
        (chkPhysical && !chkPhysical.disabled && chkPhysical.checked) ||
        (chkLayout && !chkLayout.disabled && chkLayout.checked) ||
        (chkSignoff && !chkSignoff.disabled && chkSignoff.checked)
      );
      btnScopeSubmit.disabled = !anyChecked;
    }

    function syncExportFormatUi() {
      const isYaml = exportFormat === 'yaml';
      if (btnFormatBundle) {
        btnFormatBundle.classList.toggle('active', !isYaml);
        btnFormatBundle.setAttribute('aria-pressed', String(!isYaml));
      }
      if (btnFormatYaml) {
        btnFormatYaml.classList.toggle('active', isYaml);
        btnFormatYaml.setAttribute('aria-pressed', String(isYaml));
      }
      if (scopeDialogMode === 'export') {
        if (isYaml) {
          setScopeRowState('physical_rules', chkPhysical, null, { disabled: true, checked: false });
          setScopeRowState('layout_limits', chkLayout, null, { disabled: true, checked: false });
          setScopeRowState('signoff_manifest', chkSignoff, null, { disabled: true, checked: true });
        } else {
          setScopeRowState('physical_rules', chkPhysical, null, { disabled: false, checked: exportSavedChecks.physical_rules });
          setScopeRowState('layout_limits', chkLayout, null, { disabled: false, checked: exportSavedChecks.layout_limits });
          setScopeRowState('signoff_manifest', chkSignoff, null, { disabled: false, checked: exportSavedChecks.signoff_manifest });
        }
        syncScopeSubmitState();
      }
    }

    function closeRulesScopeDialog(restoreFocus = true) {
      if (scopeOverlay) scopeOverlay.hidden = true;
      scopeDialogMode = null;
      pendingImportPreview = null;
      const target = scopeReturnFocus;
      scopeReturnFocus = null;
      if (restoreFocus && target && target.isConnected !== false && typeof target.focus === 'function') {
        try { target.focus(); } catch (_e) {}
      }
    }

    function openExportScopeDialog() {
      if (!scopeOverlay) return;
      scopeReturnFocus = exportBtn || /** @type {HTMLElement | null} */ (document.activeElement);
      scopeDialogMode = 'export';
      pendingImportPreview = null;
      exportFormat = 'bundle';
      exportSavedChecks = { physical_rules: true, layout_limits: true, signoff_manifest: true };

      const mfSnap = getManifestExportSnapshot();
      if (scopeTitle) scopeTitle.textContent = '导出规则配置';
      if (scopeMeta) {
        scopeMeta.textContent = '';
        scopeMeta.hidden = true;
      }
      if (scopeWarnings) {
        scopeWarnings.textContent = '';
        scopeWarnings.hidden = true;
        scopeWarnings.classList.remove('is-error');
      }
      if (scopeFormatGroup) scopeFormatGroup.hidden = false;
      if (btnScopeSubmit) btnScopeSubmit.textContent = '导出文件';

      const layoutSub = mfSnap.stats.layoutCustomCount > 0
        ? `已自定义 ${mfSnap.stats.layoutCustomCount} 项`
        : '使用默认阈值（0 项自定义）';
      const signoffSub = `包含 3D 碰撞阈值与 ${mfSnap.stats.targetCount} 个检查方案` +
        (mfSnap.stats.waiverCount > 0 ? `、${mfSnap.stats.waiverCount} 条豁免` : '');

      setScopeRowState('physical_rules', chkPhysical, subPhysical, {
        disabled: false,
        checked: true,
        sub: `${PHYSICAL_RULE_COUNT} 项物理与过孔阈值`,
      });
      setScopeRowState('layout_limits', chkLayout, subLayout, {
        disabled: false,
        checked: true,
        sub: layoutSub,
      });
      setScopeRowState('signoff_manifest', chkSignoff, subSignoff, {
        disabled: false,
        checked: true,
        sub: signoffSub,
      });
      syncExportFormatUi();
      scopeOverlay.hidden = false;
      if (scopeDialog && typeof scopeDialog.focus === 'function') {
        try { scopeDialog.focus(); } catch (_e) {}
      }
    }

    function openImportScopeDialog(preview) {
      if (!scopeOverlay || !preview) return;
      scopeReturnFocus = importBtn || /** @type {HTMLElement | null} */ (document.activeElement);
      scopeDialogMode = 'import';
      pendingImportPreview = preview;

      if (scopeTitle) scopeTitle.textContent = '导入规则配置预览';
      if (scopeMeta) {
        scopeMeta.textContent = `文件：${preview.filename}（${preview.formatLabel}）`;
        scopeMeta.hidden = false;
      }
      if (scopeWarnings) {
        const warnList = Array.isArray(preview.warnings) ? preview.warnings.filter(Boolean) : [];
        if (warnList.length > 0) {
          scopeWarnings.textContent = warnList.join('\n');
          scopeWarnings.hidden = false;
          scopeWarnings.classList.toggle('is-error', Boolean(preview.hasErrorWarning));
        } else {
          scopeWarnings.textContent = '';
          scopeWarnings.hidden = true;
          scopeWarnings.classList.remove('is-error');
        }
      }
      if (scopeFormatGroup) scopeFormatGroup.hidden = true;
      if (btnScopeSubmit) btnScopeSubmit.textContent = '应用到草稿';

      const d = preview.domains;
      setScopeRowState('physical_rules', chkPhysical, subPhysical, {
        disabled: !d.physical_rules.available,
        checked: d.physical_rules.available,
        sub: d.physical_rules.sub,
      });
      setScopeRowState('layout_limits', chkLayout, subLayout, {
        disabled: !d.layout_limits.available,
        checked: d.layout_limits.available,
        sub: d.layout_limits.sub,
      });
      setScopeRowState('signoff_manifest', chkSignoff, subSignoff, {
        disabled: !d.signoff_manifest.available,
        checked: d.signoff_manifest.available,
        sub: d.signoff_manifest.sub,
      });
      syncScopeSubmitState();
      scopeOverlay.hidden = false;
      if (scopeDialog && typeof scopeDialog.focus === 'function') {
        try { scopeDialog.focus(); } catch (_e) {}
      }
    }

    async function parseImportedRulesFile(filename, text) {
      const lowerName = String(filename || '').toLowerCase();
      const isYamlExt = lowerName.endsWith('.yaml') || lowerName.endsWith('.yml');
      const trimmed = String(text == null ? '' : text).trim();
      if (!trimmed) {
        return { error: `设计规则文件「${filename}」内容为空。` };
      }

      if (isYamlExt) {
        if (typeof ManifestRulesEditor === 'undefined' || !ManifestRulesEditor || typeof ManifestRulesEditor.validateYamlText !== 'function') {
          return { error: `当前环境不支持解析 YAML 配置文件「${filename}」。` };
        }
        const validation = await ManifestRulesEditor.validateYamlText(text);
        if (!validation.ok) {
          const reason = (validation.errors || []).join('；') || 'YAML 校验失败。';
          return { error: `签核配置文件「${filename}」校验失败：${reason}` };
        }
        const mf = validation.manifest;
        const targetCount = mf && mf.targets && typeof mf.targets === 'object' ? Object.keys(mf.targets).length : 0;
        const waiverCount = mf && Array.isArray(mf.waivers) ? mf.waivers.length : 0;
        const llObj = mf && mf.layout_limits && typeof mf.layout_limits === 'object' ? mf.layout_limits : null;
        const llCount = llObj ? Object.keys(llObj).length : 0;
        const signoffSub = mf
          ? `${targetCount} 个检查方案、${waiverCount} 条豁免`
          : '检测到项目签核 YAML 配置（离线草稿）';
        return {
          format: 'yaml',
          formatLabel: '独立签核配置 (eprjphys.yaml)',
          filename,
          warnings: validation.warnings || [],
          hasErrorWarning: false,
          domains: {
            physical_rules: { available: false, sub: '此文件不包含物理设计规则' },
            layout_limits: {
              available: llCount > 0,
              sub: llCount > 0 ? `检测到 ${llCount} 项版图审查自定义配置` : '此文件不包含自定义版图审查项',
            },
            signoff_manifest: { available: true, sub: signoffSub },
          },
          payload: {
            manifest: mf,
            yaml_text: text,
            layout_limits: llCount > 0 ? llObj : null,
          },
        };
      }

      let parsed;
      try {
        parsed = JSON.parse(text);
      } catch (_err) {
        return { error: `设计规则文件「${filename}」包含无效的 JSON。请修复文件或重新导出配置。` };
      }
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        return { error: `设计规则文件「${filename}」的根节点须为 JSON 对象。` };
      }

      if (parsed.schema_version === RULES_BUNDLE_SCHEMA_VERSION) {
        const warnings = [];
        let hasErrorWarning = false;
        /** @type {any} */
        const payload = {};
        const domains = {
          physical_rules: { available: false, sub: '此规则包未包含物理设计规则' },
          layout_limits: { available: false, sub: '此规则包未包含版图审查项' },
          signoff_manifest: { available: false, sub: '此规则包未包含项目签核配置' },
        };

        if (Object.prototype.hasOwnProperty.call(parsed, 'physical_rules')) {
          const pr = parsed.physical_rules;
          if (!pr || typeof pr !== 'object' || Array.isArray(pr)) {
            warnings.push('物理设计规则节点格式无效（须为对象），已跳过。');
            hasErrorWarning = true;
          } else {
            const imported = copyDesignRules({
              ...pr,
              preset: 'custom',
              topologyStyle: pr.topologyStyle ?? draftDesignRules.topologyStyle,
              canvasControls: pr.canvasControls ?? draftDesignRules.canvasControls,
            });
            const invalid = thresholdError(imported);
            if (invalid) {
              warnings.push(`物理设计规则未通过校验：${invalid.message}`);
              hasErrorWarning = true;
            } else {
              payload.physical_rules = imported;
              const presentKeys = Object.keys(pr).filter((k) => Object.prototype.hasOwnProperty.call(DEFAULT_DESIGN_RULES, k)).length;
              domains.physical_rules = {
                available: true,
                sub: `检测到 ${presentKeys || PHYSICAL_RULE_COUNT} 项物理规则配置`,
              };
            }
          }
        }

        if (Object.prototype.hasOwnProperty.call(parsed, 'layout_limits')) {
          const ll = parsed.layout_limits;
          if (!ll || typeof ll !== 'object' || Array.isArray(ll)) {
            warnings.push('版图审查项节点格式无效（须为对象），已跳过。');
            hasErrorWarning = true;
          } else {
            payload.layout_limits = ll;
            const cnt = Object.keys(ll).length;
            domains.layout_limits = {
              available: true,
              sub: cnt > 0 ? `检测到 ${cnt} 项版图审查自定义配置` : '恢复版图审查默认阈值（0 项自定义）',
            };
          }
        }

        if (Object.prototype.hasOwnProperty.call(parsed, 'signoff_manifest')) {
          const sm = parsed.signoff_manifest;
          if (!sm || typeof sm !== 'object' || Array.isArray(sm)) {
            warnings.push('项目签核配置节点格式无效（须为对象），已跳过。');
            hasErrorWarning = true;
          } else {
            payload.signoff_manifest = sm;
            const targetCount = sm.targets && typeof sm.targets === 'object' ? Object.keys(sm.targets).length : 0;
            const waiverCount = Array.isArray(sm.waivers) ? sm.waivers.length : 0;
            const gateCount = sm.gates && typeof sm.gates === 'object' ? Object.keys(sm.gates).length : 0;
            domains.signoff_manifest = {
              available: true,
              sub: `${targetCount} 个检查方案、${gateCount} 项阈值配置、${waiverCount} 条豁免`,
            };
          }
        }

        if (!domains.physical_rules.available && !domains.layout_limits.available && !domains.signoff_manifest.available) {
          const detail = warnings.length > 0 ? warnings.join(' ') : '未检测到任何可导入的规则域。';
          return { error: `规则包「${filename}」无法导入。${detail}` };
        }

        return {
          format: 'v2_bundle',
          formatLabel: '统一规则包 (v2)',
          filename,
          warnings,
          hasErrorWarning,
          domains,
          payload,
        };
      }

      // Legacy flat eprjphys-design-rules.json
      const imported = copyDesignRules({
        ...parsed,
        preset: 'custom',
        topologyStyle: parsed.topologyStyle ?? draftDesignRules.topologyStyle,
        canvasControls: parsed.canvasControls ?? draftDesignRules.canvasControls,
      });
      const invalid = thresholdError(imported);
      if (invalid) {
        return { error: `设计规则文件「${filename}」无法导入。${invalid.message}` };
      }
      const matchedKeys = Object.keys(parsed).filter((k) => Object.prototype.hasOwnProperty.call(DEFAULT_DESIGN_RULES, k)).length;
      return {
        format: 'legacy_json',
        formatLabel: '旧版物理规则配置 (v1)',
        filename,
        warnings: [],
        hasErrorWarning: false,
        domains: {
          physical_rules: {
            available: true,
            sub: `检测到 ${matchedKeys || PHYSICAL_RULE_COUNT} 项物理规则配置`,
          },
          layout_limits: { available: false, sub: '旧版文件不包含版图审查项' },
          signoff_manifest: { available: false, sub: '旧版文件不包含项目签核配置' },
        },
        payload: { physical_rules: imported },
      };
    }

    if (btnScopeClose) btnScopeClose.addEventListener('click', () => closeRulesScopeDialog());
    if (btnScopeCancel) btnScopeCancel.addEventListener('click', () => closeRulesScopeDialog());
    if (scopeOverlay) {
      scopeOverlay.addEventListener('click', (ev) => {
        if (ev.target === scopeOverlay) closeRulesScopeDialog();
      });
    }
    [
      [chkPhysical, 'physical_rules'],
      [chkLayout, 'layout_limits'],
      [chkSignoff, 'signoff_manifest'],
    ].forEach(([chk, key]) => {
      if (!chk) return;
      /** @type {HTMLInputElement} */ (chk).addEventListener('change', () => {
        if (scopeDialogMode === 'export' && exportFormat === 'bundle') {
          exportSavedChecks[/** @type {string} */ (key)] = Boolean(/** @type {HTMLInputElement} */ (chk).checked);
        }
        syncScopeSubmitState();
      });
    });
    if (btnFormatBundle) {
      btnFormatBundle.addEventListener('click', () => {
        exportFormat = 'bundle';
        syncExportFormatUi();
      });
    }
    if (btnFormatYaml) {
      btnFormatYaml.addEventListener('click', () => {
        exportFormat = 'yaml';
        syncExportFormatUi();
      });
    }
    if (btnScopeSubmit) {
      btnScopeSubmit.addEventListener('click', () => {
        if (scopeDialogMode === 'export') {
          const mfSnap = getManifestExportSnapshot();
          if (exportFormat === 'yaml') {
            triggerRulesTextDownload('eprjphys.yaml', mfSnap.yaml_text, 'text/yaml;charset=utf-8');
            closeRulesScopeDialog();
            showBanner('已导出项目签核配置：eprjphys.yaml', 'ok');
            return;
          }
          const includePhysical = Boolean(chkPhysical && chkPhysical.checked);
          const includeLayout = Boolean(chkLayout && chkLayout.checked);
          const includeSignoff = Boolean(chkSignoff && chkSignoff.checked);
          if (!includePhysical && !includeLayout && !includeSignoff) return;
          if (includePhysical && !validateRulesDraft()) {
            closeRulesScopeDialog(false);
            return;
          }
          /** @type {Record<string, any>} */
          const bundle = {
            schema_version: RULES_BUNDLE_SCHEMA_VERSION,
            exported_at: new Date().toISOString(),
          };
          if (includePhysical) bundle.physical_rules = copyDesignRules(draftDesignRules);
          if (includeLayout) bundle.layout_limits = mfSnap.layout_limits;
          if (includeSignoff) bundle.signoff_manifest = mfSnap.signoff_manifest;
          triggerRulesTextDownload('eprjphys-rules-bundle.json', JSON.stringify(bundle, null, 2), 'application/json;charset=utf-8');
          closeRulesScopeDialog();
          showBanner('已导出统一规则包：eprjphys-rules-bundle.json', 'ok');
          return;
        }

        if (scopeDialogMode === 'import' && pendingImportPreview) {
          const preview = pendingImportPreview;
          const applyPhysical = Boolean(chkPhysical && !chkPhysical.disabled && chkPhysical.checked);
          const applyLayout = Boolean(chkLayout && !chkLayout.disabled && chkLayout.checked);
          const applySignoff = Boolean(chkSignoff && !chkSignoff.disabled && chkSignoff.checked);
          if (!applyPhysical && !applyLayout && !applySignoff) return;

          const appliedLabels = [];
          if (applyPhysical && preview.payload.physical_rules) {
            draftDesignRules = copyDesignRules(preview.payload.physical_rules);
            if (presetSel) presetSel.value = 'custom';
            appliedLabels.push('物理规则');
          }
          if ((applyLayout || applySignoff) && typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.importDraft === 'function') {
            ManifestRulesEditor.importDraft(preview.payload, {
              layout_limits: applyLayout,
              signoff_manifest: applySignoff,
            });
            if (applyLayout) appliedLabels.push('版图审查');
            if (applySignoff) appliedLabels.push('项目签核');
          }
          const importedName = preview.filename;
          closeRulesScopeDialog();
          showUpdatedDraft();
          showBanner(`已载入草稿（${appliedLabels.join('、')}）：${importedName}，点击「应用」或「确认」保存生效。`, 'ok');
        }
      });
    }

    if (resetBtn) {
      resetBtn.addEventListener('click', async () => {
        const domain = getActiveResetDomain();
        let accepted = false;
        let resetAll = false;
        if (typeof openSettingsConfirmModal === 'function') {
          const res = await openSettingsConfirmModal({
            title: `恢复「${domain.label}」默认规则？`,
            message: `将把「${domain.label}」的草稿重置为默认值；仅在点击「应用」或「确认」后保存生效。`,
            confirmLabel: '恢复默认',
            cancelLabel: '取消',
            checkboxLabel: '同时恢复全部规则域（物理规则、版图审查、项目签核）为默认值',
            checkboxChecked: false,
          });
          accepted = Boolean(res && typeof res === 'object' ? res.accepted : res);
          resetAll = Boolean(res && typeof res === 'object' && res.checked);
        }
        if (!accepted) return;

        if (resetAll || domain.id === 'physical_rules') {
          draftDesignRules = {
            ...DEFAULT_DESIGN_RULES,
            topologyStyle: draftDesignRules.topologyStyle,
            canvasControls: normalizeCanvasControls(draftDesignRules.canvasControls),
          };
          if (presetSel) presetSel.value = 'standard_1oz';
        }
        if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.resetDraft === 'function') {
          if (resetAll) {
            ManifestRulesEditor.resetDraft('all');
          } else if (domain.id === 'layout_limits') {
            ManifestRulesEditor.resetDraft('layout_limits');
          } else if (domain.id === 'signoff_manifest') {
            ManifestRulesEditor.resetDraft('signoff_manifest');
          }
        }
        showUpdatedDraft();
        showBanner(
          resetAll
            ? '已将全部规则域草稿恢复为默认值，点击「应用」或「确认」保存生效。'
            : `已将「${domain.label}」草稿恢复为默认值，点击「应用」或「确认」保存生效。`,
          'info'
        );
      });
    }
    if (presetSel) {
      presetSel.addEventListener('change', () => {
        const key = presetSel.value;
        if (DESIGN_RULE_PRESETS[key]) {
          changePhysicalPreset(DESIGN_RULE_PRESETS[key]);
        } else if (key === 'custom') {
          draftDesignRules.preset = 'custom';
        }
        showUpdatedDraft();
      });
    }
    if (importBtn && importInput) {
      importBtn.addEventListener('click', () => importInput.click());
      importInput.addEventListener('change', async () => {
        const file = importInput.files && importInput.files[0];
        importInput.value = '';
        if (!file) return;
        let text;
        try {
          text = await file.text();
        } catch (_err) {
          showRulesConfigError(`无法读取设计规则文件「${file.name}」。请重新选择本地文件。`);
          return;
        }
        showRulesConfigError('');
        const preview = await parseImportedRulesFile(file.name, text);
        if (preview.error) {
          showRulesConfigError(preview.error);
          return;
        }
        if (preview.format === 'legacy_json' && preview.payload && preview.payload.physical_rules) {
          draftDesignRules = copyDesignRules(preview.payload.physical_rules);
          if (presetSel) presetSel.value = 'custom';
          showUpdatedDraft();
          showBanner('已载入旧版设计规则配置草稿：' + file.name + '，点击「应用」或「确认」保存生效。', 'ok');
          return;
        }
        openImportScopeDialog(preview);
      });
    }
    if (exportBtn) {
      exportBtn.addEventListener('click', () => {
        showRulesConfigError('');
        openExportScopeDialog();
      });
    }
    const topTabs = $('rulesTopTabs');
    if (topTabs) {
      $('wbRuleSearch')?.addEventListener('input', () => renderRulesTree({ resetScroll: true }));
      rulesTopTablist = typeof EDS !== 'undefined' && EDS && typeof EDS.attachTablist === 'function'
        ? EDS.attachTablist(topTabs, {
          tabSelector: '[data-ruletab]',
          isSelected: (b) => (b.getAttribute('data-ruletab') || 'manage') === rulesModalTopTab,
        })
        : null;
      topTabs.querySelectorAll('.jlc-rules-tab').forEach((tabBtn) => {
        tabBtn.addEventListener('click', () => {
          if ($('wbRuleSearch')) $('wbRuleSearch').value = '';
          rulesModalTopTab = tabBtn.getAttribute('data-ruletab') || 'manage';
          syncRulesTopTabs();
          if (rulesModalTopTab === 'power') rulesModalSelectedNode = 'dc_ir';
          else if (rulesModalTopTab === 'signal') rulesModalSelectedNode = 'impedance';
          else if (rulesModalTopTab === 'via') rulesModalSelectedNode = 'via_size';
          else if (rulesModalTopTab === 'layout') rulesModalSelectedNode = 'mf_layout_limits';
          else if (rulesModalTopTab === 'signoff') rulesModalSelectedNode = 'mf_targets';
          renderRulesTree({ resetScroll: true });
          renderRulesEditor();
        });
      });
      syncRulesTopTabs();
    }
    if ($('btnRulesHandoffIntent')) {
      $('btnRulesHandoffIntent').addEventListener('click', () => { void handoffToPowerIntentEditor(); });
    }
    if ($('btnRulesHandoffTopology')) {
      $('btnRulesHandoffTopology').addEventListener('click', () => { void handoffToTopologyStyleEditor('topo_cards'); });
    }
    const btnMax = $('btnRulesMaximize');
    const syncMaximizeUi = (isMax) => {
      if (bd && bd.classList && typeof bd.classList.toggle === 'function') {
        bd.classList.toggle('rules-maximized', Boolean(isMax));
      }
      if (btnMax) {
        btnMax.textContent = isMax ? '❐' : '□';
        btnMax.title = isMax ? '还原窗口大小' : '最大化窗口';
        if (typeof btnMax.setAttribute === 'function') {
          btnMax.setAttribute('aria-pressed', String(Boolean(isMax)));
        }
      }
    };
    const toggleMaximize = () => {
      if (!dialogEl) return;
      const isMax = dialogEl.classList.toggle('maximized');
      syncMaximizeUi(isMax);
    };
    if (btnMax) btnMax.addEventListener('click', toggleMaximize);
    const headEl = dialogEl ? dialogEl.querySelector('.jlc-rules-head') : null;
    if (headEl) {
      headEl.addEventListener('dblclick', (ev) => {
        const target = /** @type {Element} */ (ev.target);
        if (target?.closest?.('button')) return;
        toggleMaximize();
      });
    }
    const resizeHandle = $('rulesResizeHandle');
    if (resizeHandle && dialogEl) {
      resizeHandle.addEventListener('pointerdown', (ev) => {
        ev.preventDefault();
        dialogEl.classList.remove('maximized');
        syncMaximizeUi(false);
        const rect = dialogEl.getBoundingClientRect();
        const startX = ev.clientX;
        const startY = ev.clientY;
        const startW = rect.width;
        const startH = rect.height;
        const onMove = (mEv) => {
          const minW = Math.max(0, Math.min(360, window.innerWidth - 24));
          const maxW = Math.max(minW, window.innerWidth - 24);
          const minH = Math.max(0, Math.min(420, window.innerHeight - 24));
          const maxH = Math.max(minH, window.innerHeight - 24);
          const nextW = Math.min(maxW, Math.max(minW, Math.round(startW + (mEv.clientX - startX) * 2)));
          const nextH = Math.min(maxH, Math.max(minH, Math.round(startH + (mEv.clientY - startY) * 2)));
          dialogEl.style.width = nextW + 'px';
          dialogEl.style.height = nextH + 'px';
        };
        const onUp = () => {
          window.removeEventListener('pointermove', onMove);
          window.removeEventListener('pointerup', onUp);
        };
        window.addEventListener('pointermove', onMove);
        window.addEventListener('pointerup', onUp);
      });
    }
  }
