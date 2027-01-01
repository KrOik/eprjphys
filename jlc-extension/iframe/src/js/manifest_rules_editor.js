  // ===== Manifest & Power-Intent Rules Editor (Design Rules Modal Extension) =====
  // Coordinates eprjphys.yaml constants, OTA layout-limit catalog, manifest state,
  // concurrent-safe / board-scoped bridge load & save, waiver prefill, and delegation
  // to ManifestRulesViews (manifest_rules_views.js) & ManifestRulesIntent (manifest_rules_intent.js).
  const ManifestRulesEditor = (() => {
    const ALL_STAGES = [
      { id: 'netcheck', label: '原理图到 PCB 网络一致性' },
      { id: 'integrity', label: '完整性' },
      { id: 'bom_netlist', label: '物料审核（含 ERC、网络核对）' },
      { id: 'semantic_diff', label: '语义对比' },
      { id: 'physics', label: '物理求解' },
      { id: 'constraints', label: '项目规则' },
      { id: 'native_drc', label: '原生 DRC' },
    ];

    const GATE_GROUPS = [
      { id: 'ecn', title: '设计变更', items: [
          { key: 'max_critical_ecn', label: '最大严重变更数', unit: '项', isInt: true, step: '1', min: '0' },
          { key: 'max_high_ecn', label: '最大高风险变更数', unit: '项', isInt: true, step: '1', min: '0' },
      ] },
      { id: 'layout', title: '版图风险', items: [
          { key: 'max_layout_findings', label: '最大未豁免版图发现数', unit: '项', isInt: true, step: '1', min: '0' },
      ] },
      { id: 'drop', title: '压降限值', items: [
          { key: 'max_ir_drop_mv', label: '最大绝对压降', unit: 'mV', step: '1', min: '0' },
          { key: 'max_ir_drop_regression_pct', label: '压降最大回归比例', unit: '%', step: '0.5', min: '0' },
          { key: 'max_ir_drop_regression_mv', label: '压降最大回归增量', unit: 'mV', step: '1', min: '0' },
      ] },
      { id: 'temp', title: '温升限值', items: [
          { key: 'max_temp_rise_c', label: '最大允许温升 (ΔT)', unit: 'K', step: '1', min: '0' },
      ] },
      { id: 'return', title: '回流跨分割', items: [
          { key: 'max_return_split_increase', label: '跨分割最大新增数', unit: '处', isInt: true, step: '1', min: '0' },
      ] },
      { id: 'pdn', title: '电源阻抗', items: [
          { key: 'min_pdn_worst_z_margin_db', label: 'PDN 阻抗最小裕量', unit: 'dB', step: '0.5' },
          { key: 'max_pdn_transient_undershoot_mv', label: '阶跃响应最大跌落', unit: 'mV', step: '1', min: '0' },
      ] },
      { id: 'noise', title: '开关电源噪声耦合', items: [
          { key: 'min_switcher_victim_margin_pct', label: '受扰信号最小噪声裕量', unit: '%', step: '1' },
      ] },
      { id: 'margin', title: '电压裕量', items: [
          { key: 'min_tolerance_stack_worst_margin_mv', label: '供电电压最小裕量', unit: 'mV', step: '1' },
      ] },
      { id: 'ic', title: '芯片供电', items: [
          { key: 'worst_ic_pdn_ratio', label: 'IC 端口 PDN 最大比值', unit: 'x', step: '0.05', min: '0' },
      ] },
      { id: 'impedance', title: '阻抗超限', items: [
          { key: 'max_impedance_violations', label: '最大阻抗违例数', unit: '项', isInt: true, step: '1', min: '0' },
          { key: 'fab_band_violations_count', label: '制程波动带违例上限', unit: '项', step: '1', min: '0' },
      ] },
      { id: 'channel', title: '高速通道', items: [
          { key: 'worst_lane_insertion_loss_db', label: '通道最差插损上限', unit: 'dB', step: '0.5' },
          { key: 'min_lane_eye_height_mv', label: '通道最小眼高', unit: 'mV', step: '5', min: '0' },
      ] },
      { id: 'xtalk', title: '串扰限值', items: [
          { key: 'max_next_pct', label: '近端串扰 (NEXT) 上限', unit: '%', step: '0.5', min: '0' },
          { key: 'max_fext_pct', label: '远端串扰 (FEXT) 上限', unit: '%', step: '0.5', min: '0' },
      ] },
      { id: 'mode', title: '模式转换', items: [
          { key: 'max_lane_scd21_db', label: '模态转换 SCD21 上限', unit: 'dB', step: '1' },
          { key: 'max_lane_sdc21_db', label: '模态转换 SDC21 上限', unit: 'dB', step: '1' },
      ] },
      { id: 'loss', title: '通道损耗', items: [
          { key: 'min_lane_sdd21_db', label: '差分插损 SDD21 下限', unit: 'dB', step: '0.5' },
          { key: 'max_lane_sdd11_db', label: '差分回损 SDD11 上限', unit: 'dB', step: '1' },
      ] },
      { id: 'eye', title: '眼图裕量', items: [
          { key: 'min_lane_pda_height_mv', label: 'PDA 最小眼高', unit: 'mV', step: '5', min: '0' },
          { key: 'min_lane_pda_width_ui', label: 'PDA 最小眼宽 (0..1)', unit: 'UI', step: '0.05', min: '0', max: '1' },
      ] },
      { id: 'pad', title: '焊盘检查', items: [
          { key: 'enable_padcheck', label: '检查焊盘阻焊开窗', isBool: true },
          { key: 'max_padcheck_errors', label: '焊盘检查阻断错误上限', unit: '项', isInt: true, step: '1', min: '0' },
      ] },
      { id: 'dfm', title: '可制造性', items: [
          { key: 'enable_dfm_precheck', label: '启用铜皮制造预检', isBool: true },
          { key: 'min_dfm_score', label: '铜皮制造预检最低得分', unit: '分', isInt: true, step: '1', min: '0', max: '100' },
      ] },
      { id: '3d', title: '3D 碰撞', items: [
          { key: 'enable_3d_collision', label: '启用 3D 碰撞检查', isBool: true },
          { key: 'strict_3d_models', label: '严格要求 3D 模型覆盖', isBool: true },
      ] },
      { id: 'policy', title: '阻断策略', items: [
          { key: 'fail_on_parse_warnings', label: '存在解析告警时阻断签核', isBool: true },
          { key: 'fail_on_expired_waivers', label: '存在已过期豁免时阻断签核', isBool: true },
          { key: 'required_stages', label: '跳过以下检查时阻断签核（仅限已选检查）', isStages: true },
      ] },
    ];

    const FALLBACK_LAYOUT_LIMITS = [
      { id: 'LAY_PROTECTION_STUB', title: 'ESD 防护器件支路长度', category: 'ESD/端口防护', default_value: 1.0, unit: 'mm', minimum: false, default_enabled: true },
      { id: 'LAY_PROTECTION_ORDER', title: 'ESD 防护器件端口顺序偏移', category: 'ESD/端口防护', default_value: 0.5, unit: 'mm', minimum: false, default_enabled: true },
      { id: 'LAY_PROTECTION_RETURN', title: 'ESD 防护器件回流地孔距离', category: 'ESD/端口防护', default_value: 2.0, unit: 'mm', minimum: false, default_enabled: true },
      { id: 'LAY_DECOUPLING_MISSING', title: '电源引脚最小去耦电容数', category: '去耦电容', default_value: 1, unit: '颗', minimum: true, default_enabled: true },
      { id: 'LAY_DECOUPLING_OPEN', title: '去耦电容最小连通回路数', category: '去耦电容', default_value: 1, unit: '条', minimum: true, default_enabled: true },
      { id: 'LAY_DECOUPLING_LENGTH', title: '去耦电容到电源引脚最大走线长', category: '去耦电容', default_value: 10.0, unit: 'mm', minimum: false, default_enabled: true },
      { id: 'LAY_DECOUPLING_AREA', title: '去耦回路最大面积', category: '去耦电容', default_value: 6.0, unit: 'mm²', minimum: false, default_enabled: true },
      { id: 'LAY_FEEDBACK_LENGTH', title: '开关电源反馈线最大长度', category: '反馈采样', default_value: 3.0, unit: 'mm', minimum: false, default_enabled: true },
      { id: 'LAY_FEEDBACK_CLEARANCE', title: '反馈线距噪声节点最小间距', category: '反馈采样', default_value: 0.5, unit: 'mm', minimum: true, default_enabled: true },
      { id: 'LAY_SHUNT_SHARED', title: '电流采样共享路径最大长度', category: '反馈采样', default_value: 0.2, unit: 'mm', minimum: false, default_enabled: true },
      { id: 'LAY_THERMAL_VIAS', title: '散热焊盘最小散热过孔数', category: '散热设计', default_value: 1, unit: '个', minimum: true, default_enabled: true },
      { id: 'LAY_POUR_NECK', title: '铺铜最小颈宽', category: '散热设计', default_value: 0.3, unit: 'mm', minimum: true, default_enabled: true },
      { id: 'LAY_PAD_SPOKES', title: '热焊盘连接桥最小总宽', category: '散热设计', default_value: 0.6, unit: 'mm', minimum: true, default_enabled: true },
      { id: 'LAY_SENSITIVE_CLEARANCE', title: '敏感网络最小隔离间距', category: '安全隔离', default_value: 0.5, unit: 'mm', minimum: true, default_enabled: true },
      { id: 'LAY_CRYSTAL_VIA', title: '晶振内部允许过孔数上限', category: '安全隔离', default_value: 0, unit: '个', minimum: false, default_enabled: true },
      { id: 'LAY_CRYSTAL_NEXT_LAYER_VOID', title: '晶振下一层允许覆铜面积上限', category: '安全隔离', default_value: 0, unit: 'mm²', minimum: false, default_enabled: true },
      { id: 'LAY_CRYSTAL_THIN_POUR', title: '晶振内部铺铜最小宽度', category: '安全隔离', default_value: 0.3, unit: 'mm', minimum: true, default_enabled: true },
      { id: 'BATTERY_B_MINUS_DIRECT_GND_SHORT', title: '电池 B- 直连 GND 异常上限', category: '安全隔离', default_value: 0, unit: '处', minimum: false, default_enabled: true },
      { id: 'EXTERNAL_PORT_MISSING_ESD_PROTECTION', title: '外部端口缺 ESD 防护上限', category: 'ESD/端口防护', default_value: 0, unit: '条', minimum: false, default_enabled: true },
      { id: 'EXTERNAL_HEADER_UNPROTECTED_POWER', title: '外部排针未保护电源上限', category: 'ESD/端口防护', default_value: 0, unit: '路', minimum: false, default_enabled: true },
      { id: 'LAY_ACUTE_ANGLE', title: '锐角走线（酸蚀陷阱）', category: '走线工艺', default_value: 90.0, unit: 'deg', minimum: true, default_enabled: true },
      { id: 'LAY_VIA_IN_PAD', title: '未塞孔盘中孔/吸锡净距', category: '焊盘工艺', default_value: 0.2, unit: 'mm', minimum: true, default_enabled: true },
      { id: 'LAY_COPPER_EDGE_CLEARANCE', title: '铜皮/走线距板边净距', category: '走线工艺', default_value: 0.5, unit: 'mm', minimum: true, default_enabled: true },
      { id: 'LAY_TOMBSTONE_ASYMMETRY', title: '小封装阻容热不对称（立碑风险）', category: '焊盘工艺', default_value: 2.5, unit: '倍', minimum: false, default_enabled: true },
      { id: 'LAY_MOUNTING_HOLE_KEEPOUT', title: '安装孔周边器件禁布距', category: '装配工艺', default_value: 1.5, unit: 'mm', minimum: true, default_enabled: true },
      { id: 'LAY_COMPONENT_EDGE_CLEARANCE', title: '贴片器件距板边工艺距', category: '装配工艺', default_value: 3.0, unit: 'mm', minimum: true, default_enabled: false },
      { id: 'LAY_3W_CROSSTALK_SPACING', title: '高速/时钟线 3W 串扰间距', category: '信号完整性', default_value: 2.0, unit: '倍线宽', minimum: true, default_enabled: false },
      { id: 'LAY_20H_PLANE_PULLBACK', title: '电源层相对地层 20H 内缩', category: '信号完整性', default_value: 20.0, unit: 'H', minimum: true, default_enabled: false },
      { id: 'LAY_HS_PLANE_SPLIT_CROSSING', title: '高速信号跨参考平面分割', category: '信号完整性', default_value: 0.5, unit: 'mm', minimum: false, default_enabled: false },
      { id: 'LAY_RETURN_VIA_DISTANCE', title: '高速换层伴随回流地过孔距', category: '信号完整性', default_value: 2.54, unit: 'mm', minimum: false, default_enabled: false },
      { id: 'LAY_HS_STUB_LENGTH', title: '高速信号分支残桩（Stub）长', category: '信号完整性', default_value: 2.0, unit: 'mm', minimum: false, default_enabled: false },
      { id: 'LAY_DIFF_INTRA_SKEW', title: '差分对内等长偏差', category: '信号完整性', default_value: 0.13, unit: 'mm', minimum: false, default_enabled: false },
    ];

    const COMMON_WAIVER_RULE_IDS = [
      'CONSTRAINT_EDGE_CLEARANCE',
      'CONSTRAINT_MIN_TRACE_WIDTH',
      'CONSTRAINT_BOARD_SIZE_WIDTH',
      'CONSTRAINT_BOARD_SIZE_HEIGHT',
      'CONSTRAINT_MIN_VIA_COUNT',
      'CONSTRAINT_KEEPOUT_OVERLAP',
      'CONSTRAINT_REQUIRED_BOM_FIELD',
      'CONSTRAINT_DISALLOWED_DNP',
      'CONSTRAINT_DISALLOWED_DNP_NET',
      'PADCHECK_SAME_NET_OVERLAP',
      'PADCHECK_SHORT',
      'PADCHECK_MASK_MERGE',
      'D001',
      'D002',
      'D003',
      'D004',
      'D005',
      'D006',
      'D007',
      'D008',
      'D009',
      'D010',
      'D011',
      'D012',
      'D013',
      'D014',
      'COLLISION3D_INTERSECTION',
      'COLLISION3D_TOUCH',
      'COLLISION3D_HEIGHT',
      'COLLISION3D_OUT_OF_BOARD',
      'COLLISION3D_UNMAPPED',
      'COLLISION3D_NO_3D_MODEL',
      'NO_3D_MODEL',
      'GATE_MAX_IR_DROP_MV',
      'GATE_MAX_TEMP_RISE_C',
      'GATE_MAX_IMPEDANCE_VIOLATIONS',
      'GATE_RETURN_SPLIT_INCREASE',
      'GATE_MAX_CRITICAL_ECN',
      'GATE_MAX_HIGH_ECN',
      'LAY_PROTECTION_STUB',
      'LAY_DECOUPLING_LENGTH',
      'LAY_FEEDBACK_LENGTH',
      'LAY_POUR_NECK',
      'LAY_CRYSTAL_VIA',
      'LAY_CRYSTAL_NEXT_LAYER_VOID',
      'LAY_CRYSTAL_THIN_POUR',
      'EXTERNAL_PORT_MISSING_ESD_PROTECTION',
      'LAY_ACUTE_ANGLE',
      'LAY_VIA_IN_PAD',
      'LAY_COPPER_EDGE_CLEARANCE',
      'LAY_TOMBSTONE_ASYMMETRY',
      'LAY_MOUNTING_HOLE_KEEPOUT',
      'LAY_COMPONENT_EDGE_CLEARANCE',
      'LAY_3W_CROSSTALK_SPACING',
      'LAY_20H_PLANE_PULLBACK',
      'LAY_HS_PLANE_SPLIT_CROSSING',
      'LAY_RETURN_VIA_DISTANCE',
      'LAY_HS_STUB_LENGTH',
      'LAY_DIFF_INTRA_SKEW',
    ];

    const REGULATOR_KINDS = [
      { value: 'source', label: '外部电源输入 (source)' },
      { value: 'ldo', label: '线性稳压器 (ldo)' },
      { value: 'switcher', label: '开关电源 (switcher)' },
      { value: 'isolated', label: '隔离电源 (isolated)' },
    ];

    const LAYOUT_LIMITS_STORAGE_KEY = 'eprjphys_layout_limits_v1';

    let manifestData = null;
    let manifestYamlText = '';
    let savedManifestSnapshot = null;
    let savedYamlSnapshot = '';
    let manifestPath = '';
    let manifestExists = false;
    let manifestDirty = false;
    let manifestYamlDirty = false;
    let manifestLoading = false;
    let manifestErrors = [];
    let selectedTargetName = '';
    let pendingWaiverPrefill = null;

    let manifestEditVersion = 0;
    let manifestLoadGen = 0;
    let manifestLoadInFlight = null;
    let manifestLoadInFlightCtx = null;
    let manifestSaveInFlight = null;

    let _lazyViewsMod = null;
    let _lazyIntentMod = null;

    function getViewsMod() {
      if (typeof ManifestRulesViews !== 'undefined' && ManifestRulesViews) return ManifestRulesViews;
      if (_lazyViewsMod) return _lazyViewsMod;
      if (typeof require === 'function') {
        try {
          const loadModule = require;
          const mod = loadModule('./manifest_rules_views.js');
          if (mod && typeof mod.renderProjectView === 'function') {
            _lazyViewsMod = mod;
            return mod;
          }
          const registry = /** @type {typeof globalThis & {ManifestRulesViews?: typeof ManifestRulesViews}} */ (globalThis);
          if (typeof globalThis !== 'undefined' && registry.ManifestRulesViews) {
            _lazyViewsMod = registry.ManifestRulesViews;
            return _lazyViewsMod;
          }
        } catch (_eReq) { /* standalone VM without module resolution */ }
      }
      return null;
    }

    function getIntentMod() {
      if (typeof ManifestRulesIntent !== 'undefined' && ManifestRulesIntent) return ManifestRulesIntent;
      if (_lazyIntentMod) return _lazyIntentMod;
      if (typeof require === 'function') {
        try {
          const loadModule = require;
          const mod = loadModule('./manifest_rules_intent.js');
          if (mod && typeof mod.renderIntentView === 'function') {
            _lazyIntentMod = mod;
            return mod;
          }
          const registry = /** @type {typeof globalThis & {ManifestRulesIntent?: typeof ManifestRulesIntent}} */ (globalThis);
          if (typeof globalThis !== 'undefined' && registry.ManifestRulesIntent) {
            _lazyIntentMod = registry.ManifestRulesIntent;
            return _lazyIntentMod;
          }
        } catch (_eReq) { /* standalone VM without module resolution */ }
      }
      return null;
    }

    function getStateSafe() {
      return typeof state !== 'undefined' && state ? state : null;
    }

    function getFallbackLayoutLimitsWithOta() {
      const base = FALLBACK_LAYOUT_LIMITS.map((item) => Object.assign({}, item));
      if (typeof EpOtaCatalogs === 'undefined' || !EpOtaCatalogs || typeof EpOtaCatalogs.getDomain !== 'function') {
        return base;
      }
      const otaLimits = EpOtaCatalogs.getDomain('layout_limits');
      if (!otaLimits || typeof otaLimits !== 'object' || Array.isArray(otaLimits)) {
        return base;
      }
      const byId = new Map();
      for (let i = 0; i < base.length; i += 1) {
        byId.set(base[i].id, i);
      }
      for (const [code, spec] of Object.entries(otaLimits)) {
        const id = String(code || '').trim();
        if (!id || !spec || typeof spec !== 'object') continue;
        if (byId.has(id)) {
          const cur = base[byId.get(id)];
          if (spec.value != null && Number.isFinite(Number(spec.value))) {
            cur.default_value = Number(spec.value);
          }
          if (typeof spec.enabled === 'boolean') {
            cur.enabled = spec.enabled;
            cur.default_enabled = spec.enabled;
          }
          if (typeof spec.default_enabled === 'boolean') {
            cur.default_enabled = spec.default_enabled;
          }
          if (typeof spec.title === 'string' && spec.title) cur.title = spec.title;
          if (typeof spec.category === 'string' && spec.category) cur.category = spec.category;
          if (typeof spec.unit === 'string' && spec.unit) cur.unit = spec.unit;
          if (typeof spec.minimum === 'boolean') cur.minimum = spec.minimum;
        } else if (spec.value != null && Number.isFinite(Number(spec.value))) {
          byId.set(id, base.length);
          const defEn = typeof spec.default_enabled === 'boolean' ? spec.default_enabled : spec.enabled !== false;
          base.push({
            id,
            title: (typeof spec.title === 'string' && spec.title) || id,
            category: (typeof spec.category === 'string' && spec.category) || 'OTA 规则',
            default_value: Number(spec.value),
            unit: (typeof spec.unit === 'string' && spec.unit) || 'mm',
            minimum: Boolean(spec.minimum),
            enabled: spec.enabled !== false,
            default_enabled: defEn,
          });
        }
      }
      return base;
    }

    function loadStoredLayoutLimits() {
      try {
        const raw = typeof window !== 'undefined' && window && window.localStorage
          ? window.localStorage.getItem(LAYOUT_LIMITS_STORAGE_KEY)
          : null;
        if (raw) {
          const parsed = JSON.parse(raw);
          if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return parsed;
        }
      } catch (_e) { /* ignore */ }
      return {};
    }

    function saveStoredLayoutLimits(obj) {
      try {
        if (typeof window !== 'undefined' && window && window.localStorage) {
          window.localStorage.setItem(LAYOUT_LIMITS_STORAGE_KEY, JSON.stringify(obj || {}));
        }
      } catch (_e) { /* ignore */ }
    }

    let layoutLimitsFromServer = false;
    let layoutLimitsCatalog = getFallbackLayoutLimitsWithOta();
    let localLayoutLimits = loadStoredLayoutLimits();

    if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
      EpConfigBus.registerHandler('manifest_layout_limits_ota_sync', {
        domains: ['ota_catalogs'],
        isActive: () => true,
        onInvalidate: () => {
          if (!layoutLimitsFromServer) {
            layoutLimitsCatalog = getFallbackLayoutLimitsWithOta();
          }
        },
      });
    }

    function deepClone(obj) {
      try {
        return JSON.parse(JSON.stringify(obj));
      } catch (_e) {
        return obj;
      }
    }

    const gateNodes = GATE_GROUPS.map((group) => ({
      id: group.id === 'policy' ? 'mf_gates' : 'mf_gate_' + group.id,
      label: group.title,
      tab: 'signoff',
    }));

    function defaultManifestObject() {
      const st = getStateSafe();
      const boardName = (st && st.vcs && st.vcs.boardPath) || (st && st.filename) || 'board.epro2';
      const projName = (st && (st.projectName || st.vcs?.projectName)) || boardName.split(/[\\/]/).pop().replace(/\.[^.]+$/, '');
      return {
        schema_version: 'eprjphys/manifest/v1',
        project: {
          name: projName,
          board: boardName,
          backend: 'auto',
          intent: null,
          default_branch: 'main',
          protected_branches: ['main', 'release/*'],
        },
        targets: {
          'pr-fast': {
            name: 'pr-fast',
            description: '日常检查 PCB 网络连接是否符合原理图，运行原生 DRC。',
            stages: ['netcheck', 'native_drc'],
            dx_mm: 0.5,
            coupled: false,
            include_return_path: false,
            include_impedance: false,
            write_visual_diff: false,
          },
          'physics-full': {
            name: 'physics-full',
            description: '对比基线版本的设计变更，执行电源压降、温升与项目规则检查。',
            stages: ['semantic_diff', 'physics', 'constraints'],
            dx_mm: 0.5,
            coupled: true,
            include_return_path: false,
            include_impedance: false,
            write_visual_diff: false,
          },
          'tapeout-signoff': {
            name: 'tapeout-signoff',
            description: '投板前运行全套检查，包含电热耦合、回流扫描、阻抗扫描、原生 DRC。',
            stages: ['integrity', 'bom_netlist', 'semantic_diff', 'physics', 'constraints', 'native_drc'],
            dx_mm: 0.5,
            coupled: true,
            include_return_path: true,
            include_impedance: true,
            write_visual_diff: true,
          },
        },
        gates: {
          max_critical_ecn: 0,
          max_high_ecn: null,
          max_ir_drop_mv: null,
          max_ir_drop_regression_pct: 5.0,
          max_ir_drop_regression_mv: 10.0,
          max_return_split_increase: 0,
          max_impedance_violations: null,
          max_temp_rise_c: null,
          fail_on_parse_warnings: false,
          fail_on_expired_waivers: true,
          required_stages: null,
          enable_padcheck: true,
          max_padcheck_errors: 0,
          enable_dfm_precheck: false,
          min_dfm_score: null,
          enable_3d_collision: false,
          strict_3d_models: false,
        },
        constraints: {
          board_size_max_mm: { width: null, height: null },
          edge_clearance_mm: null,
          min_trace_width_mm: { default: null, by_net: {} },
          min_via_count_per_net: {},
          forbidden_keepout_overlap: true,
          required_bom_fields: [],
          disallowed_dnp_nets: [],
        },
        waivers: [],
        rules: {},
        layout_limits: deepClone(localLayoutLimits),
      };
    }

    function ensureManifestStructure(m) {
      const base = defaultManifestObject();
      const out = m && typeof m === 'object' ? deepClone(m) : base;
      out.schema_version = out.schema_version || 'eprjphys/manifest/v1';
      out.project = Object.assign({}, base.project, out.project || {});
      if (out.project.name === 'hardware-project') out.project.name = base.project.name;
      if (!Array.isArray(out.project.protected_branches)) out.project.protected_branches = ['main', 'release/*'];
      if (!out.targets || typeof out.targets !== 'object' || Object.keys(out.targets).length === 0) {
        out.targets = base.targets;
      }
      out.gates = Object.assign({}, base.gates, out.gates || {});
      const c = out.constraints && typeof out.constraints === 'object' ? out.constraints : {};
      out.constraints = {
        board_size_max_mm: Object.assign({ width: null, height: null }, c.board_size_max_mm || {}),
        edge_clearance_mm: c.edge_clearance_mm != null ? c.edge_clearance_mm : null,
        min_trace_width_mm: {
          default: c.min_trace_width_mm && c.min_trace_width_mm.default != null ? c.min_trace_width_mm.default : null,
          by_net: Object.assign({}, (c.min_trace_width_mm && c.min_trace_width_mm.by_net) || {}),
        },
        min_via_count_per_net: Object.assign({}, c.min_via_count_per_net || {}),
        forbidden_keepout_overlap: c.forbidden_keepout_overlap !== false,
        required_bom_fields: Array.isArray(c.required_bom_fields) ? c.required_bom_fields.slice() : [],
        disallowed_dnp_nets: Array.isArray(c.disallowed_dnp_nets) ? c.disallowed_dnp_nets.slice() : [],
      };
      out.waivers = Array.isArray(out.waivers) ? out.waivers.slice() : [];
      out.rules = out.rules && typeof out.rules === 'object' ? out.rules : {};
      const hasExplicitLayoutLimits = Boolean(
        m && typeof m === 'object' && Object.prototype.hasOwnProperty.call(m, 'layout_limits') &&
        m.layout_limits && typeof m.layout_limits === 'object' && !Array.isArray(m.layout_limits)
      );
      out.layout_limits = hasExplicitLayoutLimits
        ? deepClone(m.layout_limits)
        : Object.assign({}, localLayoutLimits, out.layout_limits && typeof out.layout_limits === 'object' ? out.layout_limits : {});
      return out;
    }

    function snapshotManifestBoardContext() {
      const st = getStateSafe();
      return {
        boardToken: (st && st.boardToken) || '',
        bridgeGeneration: (st && st.bridgeGeneration) || 0,
        repoRoot: (st && st.vcs && st.vcs.repoRoot) || '',
        boardPath: (st && st.vcs && st.vcs.boardPath) || '',
      };
    }

    function isSameManifestBoardContext(snap) {
      const cur = snapshotManifestBoardContext();
      return (
        cur.boardToken === snap.boardToken &&
        cur.bridgeGeneration === snap.bridgeGeneration &&
        cur.repoRoot === snap.repoRoot &&
        cur.boardPath === snap.boardPath
      );
    }

    function buildManifestContextPayload() {
      const st = getStateSafe();
      const payload = {};
      if (st && (st.projectName || st.vcs?.projectName)) payload.project_name = st.projectName || st.vcs.projectName;
      if (st && st.vcs && st.vcs.repoRoot) payload.repo_root = st.vcs.repoRoot;
      if (st && st.vcs && st.vcs.boardPath) payload.board_path = st.vcs.boardPath;
      if (st && st.boardToken) payload.board_token = st.boardToken;
      return payload;
    }

    function syncManifestSummaryToVcs() {
      const st = getStateSafe();
      if (!st || !st.vcs || !manifestData) return;
      const targets = manifestData.targets || {};
      const gates = manifestData.gates || {};
      const protectedBranches = (manifestData.project && Array.isArray(manifestData.project.protected_branches))
        ? manifestData.project.protected_branches.slice()
        : [];
      st.vcs.manifestTargets = targets;
      st.vcs.manifestGates = gates;
      st.vcs.protectedBranches = protectedBranches;
      st.vcs.manifestSummary = {
        targets,
        gates,
        protected_branches: protectedBranches,
        manifest_exists: manifestExists,
      };
    }

    function setManifestDirtyFlag(val) {
      manifestDirty = Boolean(val);
      if (manifestDirty) manifestEditVersion += 1;
    }

    function setManifestYamlDirtyFlag(val) {
      manifestYamlDirty = Boolean(val);
      if (manifestYamlDirty) manifestEditVersion += 1;
    }

    async function loadManifestFromBridge(force) {
      if (
        manifestLoadInFlight &&
        !force &&
        manifestLoadInFlightCtx &&
        isSameManifestBoardContext(manifestLoadInFlightCtx)
      ) {
        return manifestLoadInFlight;
      }
      const st = getStateSafe();
      if (!st || !st.connected || typeof bridgeRequest !== 'function') {
        if (!manifestData) manifestData = ensureManifestStructure(null);
        if (pendingWaiverPrefill) applyPendingWaiverPrefill();
        return manifestData;
      }
      const reqGen = ++manifestLoadGen;
      const startCtx = snapshotManifestBoardContext();
      const startEditVer = manifestEditVersion;
      manifestLoading = true;
      manifestLoadInFlightCtx = startCtx;
      const pending = (async () => {
        try {
          const resp = await bridgeRequest('/api/v1/ci/manifest/read', 'POST', buildManifestContextPayload(), { timeoutMs: 15000 });
          if (reqGen !== manifestLoadGen || !isSameManifestBoardContext(startCtx)) {
            return manifestData;
          }
          if (!force && manifestEditVersion !== startEditVer) {
            return manifestData;
          }
          manifestExists = Boolean(resp && resp.exists);
          manifestPath = (resp && resp.path) || '';
          manifestYamlText = (resp && typeof resp.yaml_text === 'string') ? resp.yaml_text : '';
          manifestErrors = Array.isArray(resp && resp.validation_errors) ? resp.validation_errors : [];
          if (Array.isArray(resp && resp.layout_limits_catalog) && resp.layout_limits_catalog.length > 0) {
            layoutLimitsFromServer = true;
            layoutLimitsCatalog = resp.layout_limits_catalog;
          }
          manifestData = ensureManifestStructure(resp && resp.manifest ? resp.manifest : null);
          if (manifestData.layout_limits && Object.keys(manifestData.layout_limits).length > 0) {
            localLayoutLimits = deepClone(manifestData.layout_limits);
            saveStoredLayoutLimits(localLayoutLimits);
          }
          manifestDirty = false;
          manifestYamlDirty = false;
          savedManifestSnapshot = deepClone(manifestData);
          savedYamlSnapshot = manifestYamlText;
          if (manifestData.targets[st.vcs?.ciTarget]) {
            selectedTargetName = st.vcs.ciTarget;
          } else if (!selectedTargetName || !manifestData.targets[selectedTargetName]) {
            selectedTargetName = manifestData.targets['pr-fast'] ? 'pr-fast' : Object.keys(manifestData.targets)[0]; // eds-allow: term
          }
          if (pendingWaiverPrefill) {
            applyPendingWaiverPrefill();
          }
          syncManifestSummaryToVcs();
        } catch (err) {
          if (reqGen === manifestLoadGen && isSameManifestBoardContext(startCtx)) {
            if (!manifestData) manifestData = ensureManifestStructure(null);
            manifestErrors = [err && err.message ? err.message : '读取项目配置失败'];
          }
        } finally {
          if (reqGen === manifestLoadGen) {
            manifestLoading = false;
          }
          if (manifestLoadInFlight === pending) {
            manifestLoadInFlight = null;
            manifestLoadInFlightCtx = null;
          }
        }
        return manifestData;
      })();
      manifestLoadInFlight = pending;
      return pending;
    }

    function applyPendingWaiverPrefill(keepForRefresh) {
      if (!pendingWaiverPrefill) return;
      if (!manifestData) manifestData = ensureManifestStructure(null);
      const st = getStateSafe();
      const p = pendingWaiverPrefill;
      if (!keepForRefresh) pendingWaiverPrefill = null;
      const ruleId = String(p.rule_id || '').trim();
      const scope = String(p.scope || '*').trim() || '*';
      const exists = Array.isArray(manifestData.waivers) && manifestData.waivers.some(
        (w) => w && String(w.rule_id || '').trim() === ruleId && String(w.scope || '*').trim() === scope,
      );
      if (exists) return;
      const defaultExp = new Date(Date.now() + 30 * 86400 * 1000).toISOString().slice(0, 10);
      manifestData.waivers.push({
        rule_id: ruleId,
        scope,
        reason: String(p.reason || '').trim(),
        approved_by: String(p.approved_by || (st && st.vcs && st.vcs.owner) || 'human:engineer').trim(),
        expires_on: p.expires_on || defaultExp,
      });
      setManifestDirtyFlag(true);
    }

    function prefillWaiver(item) {
      pendingWaiverPrefill = item && typeof item === 'object' ? Object.assign({}, item) : null;
      if (manifestData && pendingWaiverPrefill) {
        // Preserve pendingWaiverPrefill across the async loadManifestFromBridge() call
        // triggered by openDesignRulesModal(), so server hydration does not wipe the draft row.
        applyPendingWaiverPrefill(true);
      }
    }

    const collapsedLayoutCategories = new Set();

    function getItemDefaultEnabled(item) {
      if (item && typeof item.default_enabled === 'boolean') return item.default_enabled;
      if (item && typeof item.enabled === 'boolean') return item.enabled;
      return true;
    }

    function getLayoutLimitState(item, overrides) {
      const defaultEnabled = getItemDefaultEnabled(item);
      const defaultVal = Number(item.default_value);
      const ov = overrides && Object.prototype.hasOwnProperty.call(overrides, item.id)
        ? overrides[item.id]
        : null;
      let enabled = defaultEnabled;
      let val = defaultVal;
      if (typeof ov === 'boolean') {
        enabled = ov;
      } else if (typeof ov === 'number' && Number.isFinite(ov)) {
        enabled = true;
        val = ov;
      } else if (ov && typeof ov === 'object') {
        if (typeof ov.enabled === 'boolean') enabled = ov.enabled;
        if (ov.value != null && ov.value !== '' && Number.isFinite(Number(ov.value))) {
          val = Number(ov.value);
        }
      }
      const isModified = enabled !== defaultEnabled || Math.abs(val - defaultVal) > 1e-9;
      return { defaultEnabled, defaultVal, enabled, val, isModified };
    }

    function getEffectiveLayoutLimitsCatalog() {
      return Array.isArray(layoutLimitsCatalog) && layoutLimitsCatalog.length > 0
        ? layoutLimitsCatalog.slice()
        : getFallbackLayoutLimitsWithOta();
    }

    function getLayoutLimitsPayload() {
      const src = (manifestData && manifestData.layout_limits) ? manifestData.layout_limits : localLayoutLimits;
      const out = {};
      if (!src || typeof src !== 'object') return out;
      const catalog = getEffectiveLayoutLimitsCatalog();
      const byId = new Map();
      for (let i = 0; i < catalog.length; i += 1) {
        if (catalog[i] && catalog[i].id) byId.set(catalog[i].id, catalog[i]);
      }
      for (const [k, v] of Object.entries(src)) {
        if (v == null) continue;
        const item = byId.get(k);
        const defaultEnabled = item ? getItemDefaultEnabled(item) : true;
        const entry = {};
        if (typeof v === 'boolean') {
          entry.enabled = v;
        } else if (typeof v === 'number' && Number.isFinite(v)) {
          entry.enabled = true;
          entry.value = v;
        } else if (typeof v === 'object') {
          entry.enabled = typeof v.enabled === 'boolean' ? v.enabled : defaultEnabled;
          if (v.value != null && v.value !== '' && Number.isFinite(Number(v.value))) {
            entry.value = Number(v.value);
          }
        } else {
          continue;
        }
        if (entry.enabled !== defaultEnabled || entry.value !== undefined) {
          out[k] = entry;
        }
      }
      return out;
    }

    async function executeManifestSaveOnce() {
      if (!manifestDirty && !manifestYamlDirty) return { saved: false, changedDomains: [] };
      const st = getStateSafe();
      if (!manifestData) manifestData = ensureManifestStructure(null);
      if (manifestData.layout_limits) {
        localLayoutLimits = deepClone(manifestData.layout_limits);
        saveStoredLayoutLimits(localLayoutLimits);
      }
      const savedEditVer = manifestEditVersion;
      const wasYaml = manifestYamlDirty;
      const startCtx = snapshotManifestBoardContext();
      if (!st || !st.connected || typeof bridgeRequest !== 'function') {
        syncManifestSummaryToVcs();
        if (manifestEditVersion === savedEditVer) {
          manifestDirty = false;
          manifestYamlDirty = false;
          savedManifestSnapshot = deepClone(manifestData);
          savedYamlSnapshot = manifestYamlText;
        }
        return { saved: true, offline: true, changedDomains: ['manifest', 'layout_limits'] };
      }
      const payload = buildManifestContextPayload();
      if (wasYaml) {
        payload.yaml_text = manifestYamlText;
      } else {
        payload.manifest = deepClone(manifestData);
      }
      const resp = await bridgeRequest('/api/v1/ci/manifest/save', 'POST', payload, { timeoutMs: 20000 });
      if (!isSameManifestBoardContext(startCtx)) {
        if (manifestEditVersion === savedEditVer) {
          manifestDirty = false;
          manifestYamlDirty = false;
        }
        return { saved: true, stale: true, changedDomains: ['manifest', 'layout_limits'] };
      }
      const noNewerEdits = manifestEditVersion === savedEditVer;
      if (noNewerEdits) {
        manifestExists = Boolean(resp && resp.exists !== false);
        if (resp && resp.path) manifestPath = resp.path;
        if (resp && resp.manifest) manifestData = ensureManifestStructure(resp.manifest);
        if (resp && typeof resp.yaml_text === 'string') manifestYamlText = resp.yaml_text;
        manifestErrors = Array.isArray(resp && resp.validation_errors) ? resp.validation_errors : [];
        manifestDirty = false;
        manifestYamlDirty = false;
        savedManifestSnapshot = deepClone(manifestData);
        savedYamlSnapshot = manifestYamlText;
        syncManifestSummaryToVcs();
      }
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
        const tCnt = Object.keys((manifestData && manifestData.targets) || {}).length;
        const wCnt = Array.isArray(manifestData && manifestData.waivers) ? manifestData.waivers.length : 0;
        EpTelemetry.track('rules.manifest_save', {
          mode: wasYaml ? 'raw_yaml' : 'visual',
          targets_count_bucket: typeof EpTelemetry.bucketCount === 'function' ? EpTelemetry.bucketCount(tCnt) : String(tCnt),
          waivers_count_bucket: typeof EpTelemetry.bucketCount === 'function' ? EpTelemetry.bucketCount(wCnt) : String(wCnt),
        });
      }
      return { saved: true, changedDomains: ['manifest', 'layout_limits'] };
    }

    async function saveManifestIfDirty() {
      if (manifestSaveInFlight) {
        const prevRes = await manifestSaveInFlight;
        if (!manifestDirty && !manifestYamlDirty) return prevRes;
      }
      if (!manifestDirty && !manifestYamlDirty) return { saved: false, changedDomains: [] };
      const pending = (async () => {
        let lastRes = { saved: false, changedDomains: [] };
        while (manifestDirty || manifestYamlDirty) {
          const prevVer = manifestEditVersion;
          lastRes = await executeManifestSaveOnce();
          if (manifestEditVersion === prevVer) break;
        }
        return lastRes;
      })();
      manifestSaveInFlight = pending;
      try {
        return await pending;
      } finally {
        if (manifestSaveInFlight === pending) manifestSaveInFlight = null;
      }
    }

    async function saveIntentIfDirty() {
      const intentMod = getIntentMod();
      if (intentMod && typeof intentMod.saveIntentIfDirty === 'function') {
        return intentMod.saveIntentIfDirty();
      }
      return { saved: false, changedDomains: [] };
    }

    function resetIntentDraftFromState() {
      const intentMod = getIntentMod();
      if (intentMod && typeof intentMod.resetIntentDraftFromState === 'function') {
        intentMod.resetIntentDraftFromState();
      }
    }

    function computeExtendedExpiry(currentExpiresOn, days = 30) {
      const nDays = Number.isFinite(Number(days)) ? Number(days) : 30;
      const todayIso = new Date().toISOString().slice(0, 10);
      const cur = String(currentExpiresOn || '').trim();
      const baseIso = (/^\d{4}-\d{2}-\d{2}$/.test(cur) && cur > todayIso) ? cur : todayIso;
      const baseMs = Date.parse(baseIso + 'T00:00:00Z');
      return new Date(baseMs + nDays * 86400 * 1000).toISOString().slice(0, 10);
    }

    function findWaiverIndex(waivers, matchOrIndex) {
      if (!Array.isArray(waivers) || waivers.length === 0) return -1;
      if (typeof matchOrIndex === 'number') {
        return Number.isInteger(matchOrIndex) && matchOrIndex >= 0 && matchOrIndex < waivers.length
          ? matchOrIndex
          : -1;
      }
      if (!matchOrIndex || typeof matchOrIndex !== 'object') return -1;
      const mRule = String(matchOrIndex.rule_id || '').trim().toUpperCase();
      const mScope = String(matchOrIndex.scope || '*').trim() || '*';
      const mExp = String(matchOrIndex.expires_on || '').trim();
      const mBy = String(matchOrIndex.approved_by || '').trim();
      const mReason = String(matchOrIndex.reason || '').trim();
      if (!mRule) return -1;

      const normRule = (w) => String((w && w.rule_id) || '').trim().toUpperCase();
      const normScope = (w) => String((w && w.scope) || '*').trim() || '*';
      const normExp = (w) => String((w && w.expires_on) || '').trim();
      const normBy = (w) => String((w && w.approved_by) || '').trim();
      const normReason = (w) => String((w && w.reason) || '').trim();

      let idx = waivers.findIndex((w) =>
        normRule(w) === mRule &&
        normScope(w) === mScope &&
        normExp(w) === mExp &&
        normBy(w) === mBy &&
        normReason(w) === mReason
      );
      if (idx >= 0) return idx;
      if (mExp) {
        idx = waivers.findIndex((w) =>
          normRule(w) === mRule &&
          normScope(w) === mScope &&
          normExp(w) === mExp
        );
        if (idx >= 0) return idx;
      }
      return waivers.findIndex((w) => normRule(w) === mRule && normScope(w) === mScope);
    }

    async function ensureManifestLoadedForWaiver() {
      const st = getStateSafe();
      if (!manifestData && st && st.connected && typeof loadManifestFromBridge === 'function') {
        try {
          await loadManifestFromBridge();
        } catch (_e) {
          // Proceed with local manifest structure when bridge manifest does not yet exist
        }
      }
      manifestData = ensureManifestStructure(manifestData);
      return st;
    }

    async function addWaiverAndSave(item) {
      const st = await ensureManifestLoadedForWaiver();
      const p = item && typeof item === 'object' ? item : {};
      const nowIso = new Date().toISOString();
      const defaultExp = computeExtendedExpiry(null, 30);
      const waiver = {
        rule_id: String(p.rule_id || '').trim(),
        scope: String(p.scope || '*').trim() || '*',
        reason: String(p.reason || '').trim(),
        approved_by: String(p.approved_by || (st && st.vcs && st.vcs.owner) || 'human:engineer').trim() || 'human:engineer',
        expires_on: p.expires_on ? String(p.expires_on).trim() : defaultExp,
        created_at: p.created_at ? String(p.created_at).trim() : nowIso,
        updated_at: nowIso,
      };
      manifestData.waivers.push(waiver);
      setManifestDirtyFlag(true);
      const res = await saveManifestIfDirty();
      return Object.assign({ waiver }, res);
    }

    async function updateWaiverAndSave(matchOrIndex, patch) {
      await ensureManifestLoadedForWaiver();
      const idx = findWaiverIndex(manifestData.waivers, matchOrIndex);
      if (idx < 0) {
        throw new Error('未找到匹配的豁免记录');
      }
      const prev = manifestData.waivers[idx] || {};
      const p = patch && typeof patch === 'object' ? patch : {};
      const nowIso = new Date().toISOString();
      const has = (k) => Object.prototype.hasOwnProperty.call(p, k);
      const nextExp = has('expires_on')
        ? (p.expires_on ? String(p.expires_on).trim() : null)
        : (prev.expires_on || null);
      const updated = {
        rule_id: has('rule_id') ? String(p.rule_id || '').trim() : String(prev.rule_id || '').trim(),
        scope: has('scope') ? (String(p.scope || '*').trim() || '*') : (String(prev.scope || '*').trim() || '*'),
        reason: has('reason') ? String(p.reason || '').trim() : String(prev.reason || '').trim(),
        approved_by: has('approved_by') ? String(p.approved_by || '').trim() : String(prev.approved_by || '').trim(),
        expires_on: nextExp,
      };
      const createdAt = prev.created_at || (p.created_at ? String(p.created_at).trim() : '');
      if (createdAt) updated.created_at = createdAt;
      updated.updated_at = nowIso;
      manifestData.waivers[idx] = updated;
      setManifestDirtyFlag(true);
      const res = await saveManifestIfDirty();
      return Object.assign({ waiver: updated, index: idx }, res);
    }

    async function removeWaiverAndSave(matchOrIndex) {
      await ensureManifestLoadedForWaiver();
      const idx = findWaiverIndex(manifestData.waivers, matchOrIndex);
      if (idx < 0) {
        throw new Error('未找到匹配的豁免记录');
      }
      const [removed] = manifestData.waivers.splice(idx, 1);
      setManifestDirtyFlag(true);
      const res = await saveManifestIfDirty();
      return Object.assign({ removed, index: idx }, res);
    }

    function ensureDraftSnapshot() {
      if (!manifestData) {
        manifestData = ensureManifestStructure(null);
      }
      if (!savedManifestSnapshot) {
        savedManifestSnapshot = deepClone(manifestData);
        savedYamlSnapshot = manifestYamlText;
      }
    }

    function yamlScalar(val) {
      if (val === null || val === undefined) return 'null';
      if (typeof val === 'boolean') return val ? 'true' : 'false';
      if (typeof val === 'number') return Number.isFinite(val) ? String(val) : 'null';
      const s = String(val);
      if (
        s === '' ||
        /^(true|false|null|yes|no|on|off|~)$/i.test(s) ||
        /^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$/.test(s) ||
        /[:#{}[\],&*?|<>=!%@\x60\x27\x22\\\n\r\t]/.test(s) ||
        /^\s|\s$/.test(s)
      ) {
        return JSON.stringify(s);
      }
      return s;
    }

    function serializeYamlValue(val, indent) {
      const pad = ' '.repeat(indent);
      if (val === null || val === undefined || typeof val !== 'object') {
        return yamlScalar(val);
      }
      if (Array.isArray(val)) {
        if (val.length === 0) return '[]';
        return val.map((item) => {
          if (item !== null && typeof item === 'object' && !Array.isArray(item)) {
            const entries = Object.entries(item);
            if (entries.length === 0) return pad + '- {}';
            return entries.map(([k, v], idx) => {
              const prefix = idx === 0 ? (pad + '- ') : (pad + '  ');
              if (v !== null && typeof v === 'object') {
                const emptyArr = Array.isArray(v) && v.length === 0;
                const emptyObj = !Array.isArray(v) && Object.keys(v).length === 0;
                if (emptyArr || emptyObj) return prefix + yamlScalar(k) + ': ' + (emptyArr ? '[]' : '{}');
                return prefix + yamlScalar(k) + ':\n' + serializeYamlValue(v, indent + 4);
              }
              return prefix + yamlScalar(k) + ': ' + yamlScalar(v);
            }).join('\n');
          }
          return pad + '- ' + yamlScalar(item);
        }).join('\n');
      }
      const entries = Object.entries(val);
      if (entries.length === 0) return '{}';
      return entries.map(([k, v]) => {
        if (v !== null && typeof v === 'object') {
          const emptyArr = Array.isArray(v) && v.length === 0;
          const emptyObj = !Array.isArray(v) && Object.keys(v).length === 0;
          if (emptyArr || emptyObj) return pad + yamlScalar(k) + ': ' + (emptyArr ? '[]' : '{}');
          return pad + yamlScalar(k) + ':\n' + serializeYamlValue(v, indent + 2);
        }
        return pad + yamlScalar(k) + ': ' + yamlScalar(v);
      }).join('\n');
    }

    function serializeManifestToYaml(manifestObj) {
      const m = ensureManifestStructure(manifestObj);
      return serializeYamlValue(m, 0) + '\n';
    }

    function getBundleExportData() {
      const m = ensureManifestStructure(manifestData);
      const layoutLimits = getLayoutLimitsPayload();
      const signoffManifest = {
        targets: deepClone(m.targets || {}),
        gates: deepClone(m.gates || {}),
        constraints: deepClone(m.constraints || {}),
        waivers: deepClone(Array.isArray(m.waivers) ? m.waivers : []),
      };
      const targetCount = Object.keys(signoffManifest.targets).length;
      const waiverCount = signoffManifest.waivers.length;
      const layoutCustomCount = Object.keys(layoutLimits).length;
      const yamlText = (manifestYamlDirty && manifestYamlText.trim())
        ? manifestYamlText
        : ((!manifestDirty && manifestYamlText.trim()) ? manifestYamlText : serializeManifestToYaml(m));
      return {
        layout_limits: layoutLimits,
        signoff_manifest: signoffManifest,
        yaml_text: yamlText,
        stats: {
          layoutCustomCount,
          targetCount,
          waiverCount,
          has3dGate: Boolean(signoffManifest.gates && (signoffManifest.gates.enable_3d_collision || signoffManifest.gates.strict_3d_models)),
        },
      };
    }

    function resetDraft(scope) {
      const mode = scope || 'all';
      ensureDraftSnapshot();
      const cur = ensureManifestStructure(manifestData);
      const defaults = defaultManifestObject();
      if (mode === 'layout_limits') {
        cur.layout_limits = {};
        manifestData = cur;
      } else if (mode === 'signoff_manifest') {
        defaults.layout_limits = deepClone(cur.layout_limits || {});
        manifestData = defaults;
      } else {
        defaults.layout_limits = {};
        manifestData = defaults;
      }
      manifestYamlText = serializeManifestToYaml(manifestData);
      manifestYamlDirty = false;
      setManifestDirtyFlag(true);
      if (manifestData.targets && (!selectedTargetName || !manifestData.targets[selectedTargetName])) {
        selectedTargetName = manifestData.targets['pr-fast'] ? 'pr-fast' : Object.keys(manifestData.targets)[0]; // eds-allow: term
      }
      return deepClone(manifestData);
    }

    function importDraft(payload, scopes) {
      const p = payload && typeof payload === 'object' ? payload : {};
      const s = scopes && typeof scopes === 'object' ? scopes : {};
      ensureDraftSnapshot();
      const cur = ensureManifestStructure(manifestData);
      let mutated = false;
      let yamlOnly = false;

      if (s.signoff_manifest) {
        if (typeof p.yaml_text === 'string' && p.yaml_text.trim() && !p.manifest && !p.signoff_manifest) {
          manifestYamlText = p.yaml_text;
          yamlOnly = true;
          mutated = true;
        } else {
          const src = p.manifest && typeof p.manifest === 'object'
            ? p.manifest
            : (p.signoff_manifest && typeof p.signoff_manifest === 'object' ? p.signoff_manifest : null);
          if (src) {
            const merged = ensureManifestStructure({
              ...cur,
              ...(src.project && typeof src.project === 'object' ? { project: src.project } : {}),
              ...(src.targets && typeof src.targets === 'object' ? { targets: src.targets } : {}),
              ...(src.gates && typeof src.gates === 'object' ? { gates: src.gates } : {}),
              ...(src.constraints && typeof src.constraints === 'object' ? { constraints: src.constraints } : {}),
              ...(Array.isArray(src.waivers) ? { waivers: src.waivers } : {}),
              ...(src.rules && typeof src.rules === 'object' ? { rules: src.rules } : {}),
              layout_limits: cur.layout_limits,
            });
            cur.project = merged.project;
            cur.targets = merged.targets;
            cur.gates = merged.gates;
            cur.constraints = merged.constraints;
            cur.waivers = merged.waivers;
            cur.rules = merged.rules;
            mutated = true;
          }
          if (typeof p.yaml_text === 'string' && p.yaml_text.trim()) {
            manifestYamlText = p.yaml_text;
          } else if (mutated) {
            manifestYamlText = serializeManifestToYaml(cur);
          }
        }
      }

      if (s.layout_limits && p.layout_limits && typeof p.layout_limits === 'object' && !Array.isArray(p.layout_limits)) {
        cur.layout_limits = deepClone(p.layout_limits);
        mutated = true;
      }

      if (mutated) {
        manifestData = cur;
        if (yamlOnly) {
          manifestDirty = false;
          setManifestYamlDirtyFlag(true);
        } else {
          manifestYamlDirty = false;
          setManifestDirtyFlag(true);
        }
        if (manifestData.targets && (!selectedTargetName || !manifestData.targets[selectedTargetName])) {
          selectedTargetName = manifestData.targets['pr-fast'] ? 'pr-fast' : Object.keys(manifestData.targets)[0]; // eds-allow: term
        }
      }
      return mutated;
    }

    async function validateYamlText(yamlText) {
      const raw = String(yamlText == null ? '' : yamlText);
      if (!raw.trim()) {
        return { ok: false, offline: false, manifest: null, warnings: [], errors: ['YAML 文件内容为空。'] };
      }
      const st = getStateSafe();
      if (st && st.connected && typeof bridgeRequest === 'function') {
        try {
          const payload = Object.assign(buildManifestContextPayload(), {
            mode: 'yaml',
            yaml_text: raw,
            dry_run: true,
          });
          const resp = await bridgeRequest('/api/v1/ci/manifest/save', 'POST', payload, { timeoutMs: 15000 });
          const valErrors = Array.isArray(resp && resp.validation_errors) ? resp.validation_errors : [];
          return {
            ok: valErrors.length === 0,
            offline: false,
            manifest: resp && resp.manifest ? ensureManifestStructure(resp.manifest) : null,
            warnings: [],
            errors: valErrors,
          };
        } catch (err) {
          const details = err && err.details && Array.isArray(err.details.validation_errors)
            ? err.details.validation_errors
            : null;
          const msg = (err && err.message) ? String(err.message) : 'YAML 校验失败。';
          return {
            ok: false,
            offline: false,
            manifest: null,
            warnings: [],
            errors: details && details.length > 0 ? details : [msg],
          };
        }
      }
      // Offline lightweight syntax & top-level section check
      const hasMappingLine = /^\s*[A-Za-z0-9_-]+\s*:/m.test(raw);
      if (!hasMappingLine) {
        return {
          ok: false,
          offline: true,
          manifest: null,
          warnings: [],
          errors: ['未能识别有效的 YAML 键值配置，请检查文件格式。'],
        };
      }
      return {
        ok: true,
        offline: true,
        manifest: null,
        warnings: ['当前未连接本地引擎，将在点击「应用」或「确认」保存时执行完整服务端校验。'],
        errors: [],
      };
    }

    function discardChanges() {
      if (savedManifestSnapshot) {
        manifestData = deepClone(savedManifestSnapshot);
        manifestYamlText = savedYamlSnapshot;
      }
      savedManifestSnapshot = null;
      savedYamlSnapshot = '';
      manifestDirty = false;
      manifestYamlDirty = false;
      pendingWaiverPrefill = null;
      resetIntentDraftFromState();
    }

    function isManifestNode(nodeId) {
      return typeof nodeId === 'string' && nodeId.indexOf('mf_') === 0;
    }

    function buildViewContext() {
      return {
        ALL_STAGES,
        GATE_GROUPS,
        COMMON_WAIVER_RULE_IDS,
        REGULATOR_KINDS,
        gateNodes,
        deepClone,
        defaultManifestObject,
        ensureManifestStructure,
        getManifestData: () => manifestData,
        setManifestData: (m) => { manifestData = m; },
        getManifestExists: () => manifestExists,
        getManifestErrors: () => manifestErrors,
        getManifestDirty: () => manifestDirty,
        setManifestDirty: setManifestDirtyFlag,
        getManifestYamlText: () => manifestYamlText,
        setManifestYamlText: (txt) => { manifestYamlText = String(txt == null ? '' : txt); },
        getManifestYamlDirty: () => manifestYamlDirty,
        setManifestYamlDirty: setManifestYamlDirtyFlag,
        getSelectedTargetName: () => selectedTargetName,
        setSelectedTargetName: (nm) => { selectedTargetName = nm; },
        getEffectiveLayoutLimitsCatalog,
        getItemDefaultEnabled,
        getLayoutLimitState,
        getCollapsedLayoutCategories: () => collapsedLayoutCategories,
        persistLocalLayoutLimits: (limits) => {
          localLayoutLimits = deepClone(limits || {});
          saveStoredLayoutLimits(localLayoutLimits);
        },
        loadManifestFromBridge,
      };
    }

    function renderNode(pane, nodeId) {
      if (!pane) return false;
      if (!isManifestNode(nodeId)) return false;
      const viewsMod = getViewsMod();
      const intentMod = getIntentMod();
      const viewCtx = buildViewContext();
      if (['mf_project', 'mf_branch', 'mf_source'].includes(nodeId)) {
        if (viewsMod && typeof viewsMod.renderProjectView === 'function') viewsMod.renderProjectView(pane, nodeId, viewCtx);
      } else if (nodeId === 'mf_targets') {
        if (viewsMod && typeof viewsMod.renderTargetsView === 'function') viewsMod.renderTargetsView(pane, viewCtx);
      } else if (viewsMod && viewsMod.CONSTRAINT_PAGES && viewsMod.CONSTRAINT_PAGES[nodeId]) {
        if (typeof viewsMod.renderConstraintsView === 'function') viewsMod.renderConstraintsView(pane, nodeId, viewCtx);
      } else if (gateNodes.some((node) => node.id === nodeId)) {
        if (viewsMod && typeof viewsMod.renderGatesView === 'function') viewsMod.renderGatesView(pane, nodeId, viewCtx);
      } else if (nodeId === 'mf_waivers') {
        if (viewsMod && typeof viewsMod.renderWaiversView === 'function') viewsMod.renderWaiversView(pane, viewCtx);
      } else if (nodeId === 'mf_layout_limits') {
        if (viewsMod && typeof viewsMod.renderLayoutLimitsView === 'function') viewsMod.renderLayoutLimitsView(pane, viewCtx);
      } else if (nodeId === 'mf_yaml') {
        if (viewsMod && typeof viewsMod.renderYamlView === 'function') viewsMod.renderYamlView(pane, viewCtx);
      } else if (nodeId.startsWith('pi_')) {
        if (intentMod && typeof intentMod.setSubTab === 'function' && typeof intentMod.renderIntentView === 'function') {
          intentMod.setSubTab(nodeId === 'pi_intent_full' ? 'rails' : nodeId.slice(3));
          intentMod.renderIntentView(pane, {
            REGULATOR_KINDS,
            attachBoardChoices: viewsMod && typeof viewsMod.attachBoardChoices === 'function'
              ? viewsMod.attachBoardChoices
              : () => {},
          });
        }
      }
      return true;
    }

    return {
      gateNodes,
      getProject: () => ({ ...defaultManifestObject().project, ...manifestData?.project }),
      isManifestNode,
      loadManifestFromBridge,
      saveManifestIfDirty,
      saveIntentIfDirty,
      resetIntentDraftFromState,
      discardChanges,
      resetDraft,
      importDraft,
      getBundleExportData,
      serializeManifestToYaml,
      validateYamlText,
      renderNode,
      prefillWaiver,
      addWaiverAndSave,
      updateWaiverAndSave,
      removeWaiverAndSave,
      computeExtendedExpiry,
      getLayoutLimitsPayload,
      getEffectiveLayoutLimitsCatalog,
      syncManifestSummaryToVcs,
      hasDirtyChanges: () => {
        const intentMod = getIntentMod();
        const piDirty = Boolean(intentMod && typeof intentMod.isDirty === 'function' && intentMod.isDirty());
        return Boolean(manifestDirty || manifestYamlDirty || piDirty);
      },
      getManifest: () => manifestData,
    };
  })();

  if (typeof module !== 'undefined' && module && module.exports) {
    Object.assign(module, { exports: ManifestRulesEditor });
  } else if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
    Object.assign(globalThis, { ManifestRulesEditor });
  }
