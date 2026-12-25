  // ===== Manifest & Power-Intent Rules Editor (Design Rules Modal Extension) =====
  // Manages eprjphys.yaml (project, targets, constraints, gates, waivers, layout_limits, raw YAML)
  // and power-intent.yaml v0.2 (visual + raw YAML) inside the Design Rules modal.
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
    let manifestPath = '';
    let manifestExists = false;
    let manifestDirty = false;
    let manifestYamlDirty = false;
    let manifestLoading = false;
    let manifestErrors = [];
    let selectedTargetName = '';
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

    let intentDraft = null;
    let intentYamlText = '';
    let intentDirty = false;
    let intentYamlMode = false;
    let intentSubTab = 'rails'; // 'rails' | 'devices' | 'regulators' | 'loads' | 'series' | 'caps' | 'dismissed'
    const presetUiState = {
      rails: { filter: '', selectedId: '' },
      devices: { filter: '', selectedId: '' },
      regulators: { filter: '', selectedId: '' },
      loads: { filter: '', selectedId: '' },
      series: { filter: '', selectedId: '' },
      caps: { filter: '', selectedId: '' },
    };
    let pendingWaiverPrefill = null;

    function loadStoredLayoutLimits() {
      try {
        const raw = window.localStorage && window.localStorage.getItem(LAYOUT_LIMITS_STORAGE_KEY);
        if (raw) {
          const parsed = JSON.parse(raw);
          if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) return parsed;
        }
      } catch (_e) { /* ignore */ }
      return {};
    }

    function saveStoredLayoutLimits(obj) {
      try {
        if (window.localStorage) {
          window.localStorage.setItem(LAYOUT_LIMITS_STORAGE_KEY, JSON.stringify(obj || {}));
        }
      } catch (_e) { /* ignore */ }
    }

    function deepClone(obj) {
      try {
        return JSON.parse(JSON.stringify(obj));
      } catch (_e) {
        return obj;
      }
    }

    const gateNodes = GATE_GROUPS.map(group => ({
      id: group.id === 'policy' ? 'mf_gates' : 'mf_gate_' + group.id,
      label: group.title, tab: 'signoff',
    }));

    function defaultManifestObject() {
      const boardName = (state && state.vcs && state.vcs.boardPath) || (state && state.filename) || 'board.epro2';
      const projName = state.projectName || state.vcs?.projectName || boardName.split(/[\\/]/).pop().replace(/\.[^.]+$/, '');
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
            description: '对比基线版本的设计变更，检查项目规则。无需物理求解。',
            stages: ['semantic_diff', 'constraints'],
            dx_mm: 0.5,
            coupled: false,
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
      out.layout_limits = Object.assign({}, localLayoutLimits, out.layout_limits && typeof out.layout_limits === 'object' ? out.layout_limits : {});
      return out;
    }

    function buildManifestContextPayload() {
      const payload = {};
      if (state.projectName || state.vcs?.projectName) payload.project_name = state.projectName || state.vcs.projectName;
      if (state && state.vcs && state.vcs.repoRoot) payload.repo_root = state.vcs.repoRoot;
      if (state && state.vcs && state.vcs.boardPath) payload.board_path = state.vcs.boardPath;
      if (state && state.boardToken) payload.board_token = state.boardToken;
      return payload;
    }

    function syncManifestSummaryToVcs() {
      if (!state || !state.vcs || !manifestData) return;
      const targets = manifestData.targets || {};
      const gates = manifestData.gates || {};
      const protectedBranches = (manifestData.project && Array.isArray(manifestData.project.protected_branches))
        ? manifestData.project.protected_branches.slice()
        : [];
      state.vcs.manifestTargets = targets;
      state.vcs.manifestGates = gates;
      state.vcs.protectedBranches = protectedBranches;
      state.vcs.manifestSummary = {
        targets,
        gates,
        protected_branches: protectedBranches,
        manifest_exists: manifestExists,
      };
    }

    async function loadManifestFromBridge(force) {
      if (manifestLoading && !force) return manifestData;
      if (!state || !state.connected) {
        if (!manifestData) manifestData = ensureManifestStructure(null);
        if (pendingWaiverPrefill) applyPendingWaiverPrefill();
        return manifestData;
      }
      manifestLoading = true;
      try {
        const resp = await bridgeRequest('/api/v1/ci/manifest/read', 'POST', buildManifestContextPayload(), { timeoutMs: 15000 });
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
        if (manifestData.targets[state.vcs?.ciTarget]) {
          selectedTargetName = state.vcs.ciTarget;
        } else if (!selectedTargetName || !manifestData.targets[selectedTargetName]) {
          selectedTargetName = manifestData.targets['pr-fast'] ? 'pr-fast' : Object.keys(manifestData.targets)[0];
        }
        if (pendingWaiverPrefill) {
          applyPendingWaiverPrefill();
        }
        syncManifestSummaryToVcs();
      } catch (err) {
        if (!manifestData) manifestData = ensureManifestStructure(null);
        manifestErrors = [err && err.message ? err.message : '读取项目配置失败'];
      } finally {
        manifestLoading = false;
      }
      return manifestData;
    }

    function applyPendingWaiverPrefill(keepForRefresh) {
      if (!pendingWaiverPrefill) return;
      if (!manifestData) manifestData = ensureManifestStructure(null);
      const p = pendingWaiverPrefill;
      if (!keepForRefresh) pendingWaiverPrefill = null;
      const ruleId = String(p.rule_id || '').trim();
      const scope = String(p.scope || '*').trim() || '*';
      const exists = Array.isArray(manifestData.waivers) && manifestData.waivers.some(
        (w) => w && String(w.rule_id || '').trim() === ruleId && String(w.scope || '*').trim() === scope
      );
      if (exists) return;
      const defaultExp = new Date(Date.now() + 30 * 86400 * 1000).toISOString().slice(0, 10);
      manifestData.waivers.push({
        rule_id: ruleId,
        scope,
        reason: String(p.reason || '').trim(),
        approved_by: String(p.approved_by || (state && state.vcs && state.vcs.owner) || 'human:engineer').trim(),
        expires_on: p.expires_on || defaultExp,
      });
      manifestDirty = true;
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

    function getLayoutLimitsPayload() {
      const src = (manifestData && manifestData.layout_limits) ? manifestData.layout_limits : localLayoutLimits;
      const out = {};
      if (!src || typeof src !== 'object') return out;
      const catalog = Array.isArray(layoutLimitsCatalog) && layoutLimitsCatalog.length > 0
        ? layoutLimitsCatalog
        : getFallbackLayoutLimitsWithOta();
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

    async function saveManifestIfDirty() {
      if (!manifestDirty && !manifestYamlDirty) return { saved: false, changedDomains: [] };
      if (!manifestData) manifestData = ensureManifestStructure(null);
      if (manifestData.layout_limits) {
        localLayoutLimits = deepClone(manifestData.layout_limits);
        saveStoredLayoutLimits(localLayoutLimits);
      }
      if (!state || !state.connected) {
        syncManifestSummaryToVcs();
        manifestDirty = false;
        manifestYamlDirty = false;
        return { saved: true, offline: true, changedDomains: ['manifest', 'layout_limits'] };
      }
      const payload = buildManifestContextPayload();
      if (manifestYamlDirty) {
        payload.yaml_text = manifestYamlText;
      } else {
        payload.manifest = manifestData;
      }
      const resp = await bridgeRequest('/api/v1/ci/manifest/save', 'POST', payload, { timeoutMs: 20000 });
      manifestExists = Boolean(resp && resp.exists !== false);
      if (resp && resp.path) manifestPath = resp.path;
      if (resp && resp.manifest) manifestData = ensureManifestStructure(resp.manifest);
      if (resp && typeof resp.yaml_text === 'string') manifestYamlText = resp.yaml_text;
      manifestErrors = Array.isArray(resp && resp.validation_errors) ? resp.validation_errors : [];
      const wasYaml = manifestYamlDirty;
      manifestDirty = false;
      manifestYamlDirty = false;
      syncManifestSummaryToVcs();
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

    // ---- Power Intent v0.2 helpers (aligned with canonical backend PowerIntent) ----
    function piNumOrNull(v) {
      if (v == null || v === '') return null;
      const n = Number(v);
      return Number.isFinite(n) ? n : null;
    }

    function piRound(v, digits) {
      if (v == null || !Number.isFinite(Number(v))) return null;
      return Number(Number(v).toPrecision(digits || 5));
    }

    function piParseFootprintMm(val) {
      if (Array.isArray(val) && val.length >= 2) {
        const a = Number(val[0]);
        const b = Number(val[1]);
        if (Number.isFinite(a) && a > 0 && Number.isFinite(b) && b > 0) return [a, b];
        return null;
      }
      if (typeof val === 'string' && val.trim()) {
        const parts = val.trim().split(/[xX×,\s]+/).map(Number);
        if (parts.length >= 2 && Number.isFinite(parts[0]) && parts[0] > 0 && Number.isFinite(parts[1]) && parts[1] > 0) {
          return [parts[0], parts[1]];
        }
      }
      return null;
    }

    function piFormatFootprintMm(val) {
      const fp = piParseFootprintMm(val);
      return fp ? (fp[0] + 'x' + fp[1]) : '';
    }

    function piNormalizeKind(kind) {
      const k = String(kind || 'switcher').trim().toLowerCase();
      if (k === 'source' || k === 'ldo' || k === 'switcher' || k === 'isolated') return k;
      return 'switcher';
    }

    function normalizeRailRow(r) {
      const out = Object.assign({}, r || {});
      out.net = String(out.net || '');
      out.nominal_voltage_v = piNumOrNull(out.nominal_voltage_v != null ? out.nominal_voltage_v : out.nominal_v);
      delete out.nominal_v;
      out.max_current_a = piNumOrNull(out.max_current_a);
      out.max_ir_drop_mv = piNumOrNull(out.max_ir_drop_mv);
      out.return_gnd_net = out.return_gnd_net != null ? String(out.return_gnd_net) : '';
      out.decoupling_cap_refs = Array.isArray(out.decoupling_cap_refs) ? out.decoupling_cap_refs.slice() : [];
      out.optional_load_refs = Array.isArray(out.optional_load_refs) ? out.optional_load_refs.slice() : [];
      return out;
    }

    function normalizeDeviceRow(d) {
      const out = Object.assign({}, d || {});
      out.refdes = String(out.refdes || '');
      out.package_family = out.package_family != null ? String(out.package_family) : '';
      out.dissipation_w = piNumOrNull(out.dissipation_w != null ? out.dissipation_w : out.power_w);
      out.theta_ja_c_per_w = piNumOrNull(out.theta_ja_c_per_w);
      out.theta_jb_c_per_w = piNumOrNull(out.theta_jb_c_per_w);
      out.theta_jc_c_per_w = piNumOrNull(out.theta_jc_c_per_w);
      out.heatsink_rth_c_per_w = piNumOrNull(
        out.heatsink_rth_c_per_w != null ? out.heatsink_rth_c_per_w : out.heatsink_theta_sa_c_per_w
      );
      out.tj_max_c = piNumOrNull(out.tj_max_c != null ? out.tj_max_c : out.t_j_max_c);
      const rawLayer = out.layer != null && String(out.layer).trim() ? String(out.layer).trim() : (out.mounting_side || 'Top');
      out.layer = rawLayer.toLowerCase() === 'bottom' ? 'Bottom' : 'Top';
      out.footprint_size_mm = piParseFootprintMm(out.footprint_size_mm);
      out.note = out.note != null ? String(out.note) : '';
      delete out.power_w;
      delete out.t_j_max_c;
      delete out.heatsink_theta_sa_c_per_w;
      delete out.mounting_side;
      delete out.package_area_mm2;
      delete out.board_share_frac;
      delete out.thermal_via_count;
      delete out.copper_pour_area_mm2;
      return out;
    }

    function normalizeRegulatorRow(rg) {
      const out = Object.assign({}, rg || {});
      out.refdes = String(out.refdes || '');
      out.kind = piNormalizeKind(out.kind);
      out.input_net = out.input_net != null ? String(out.input_net) : '';
      out.output_net = String(out.output_net || '');
      out.voltage_v = piNumOrNull(out.voltage_v != null ? out.voltage_v : out.v_out);
      if (out.efficiency_pct != null && out.efficiency_pct !== '') {
        out.efficiency_pct = piNumOrNull(out.efficiency_pct);
      } else if (out.efficiency != null && out.efficiency !== '') {
        const ef = Number(out.efficiency);
        out.efficiency_pct = Number.isFinite(ef) ? (ef <= 1.0 ? piRound(ef * 100, 4) : piRound(ef, 4)) : null;
      } else {
        out.efficiency_pct = null;
      }
      out.quiescent_current_a = piNumOrNull(out.quiescent_current_a);
      out.dropout_v = piNumOrNull(out.dropout_v);
      delete out.v_out;
      delete out.i_max_a;
      delete out.efficiency;
      return out;
    }

    function normalizeLoadRow(ld) {
      const out = Object.assign({}, ld || {});
      out.refdes = String(out.refdes || '');
      out.net = String(out.net || '');
      out.current_a = piNumOrNull(out.current_a);
      out.ground_net = out.ground_net ? String(out.ground_net) : 'GND';
      out.dc_tolerance = out.dc_tolerance != null ? out.dc_tolerance : '';
      out.ac_tolerance = out.ac_tolerance != null ? out.ac_tolerance : '';
      if (out.load_step && typeof out.load_step === 'object') {
        out.load_step = {
          step_a: piNumOrNull(out.load_step.step_a),
          slew_a_per_us: piNumOrNull(out.load_step.slew_a_per_us),
        };
      } else if (out.load_step_a != null && out.load_step_a !== '') {
        const sa = piNumOrNull(out.load_step_a);
        out.load_step = sa != null ? { step_a: sa, slew_a_per_us: 1.0 } : null;
      } else {
        out.load_step = null;
      }
      delete out.v_min;
      delete out.v_max;
      delete out.load_step_a;
      return out;
    }

    function normalizeSeriesRow(sl) {
      const out = Object.assign({}, sl || {});
      out.refdes = String(out.refdes || '');
      out.input_net = String(out.input_net != null ? out.input_net : (out.net_a || ''));
      out.output_net = String(out.output_net != null ? out.output_net : (out.net_b || ''));
      if (out.resistance_ohm != null && out.resistance_ohm !== '') {
        out.resistance_ohm = piNumOrNull(out.resistance_ohm);
      } else if (out.dcr_ohm != null && out.dcr_ohm !== '') {
        out.resistance_ohm = piNumOrNull(out.dcr_ohm);
      } else if (out.r_mohm != null && out.r_mohm !== '') {
        const rm = piNumOrNull(out.r_mohm);
        out.resistance_ohm = rm != null ? piRound(rm * 1e-3, 6) : 0;
      } else {
        out.resistance_ohm = 0;
      }
      if (out.esl_h != null && out.esl_h !== '') {
        out.esl_h = piNumOrNull(out.esl_h);
      } else if (out.esl_nh != null && out.esl_nh !== '') {
        const en = piNumOrNull(out.esl_nh);
        out.esl_h = en != null ? piRound(en * 1e-9, 6) : 0;
      } else {
        out.esl_h = 0;
      }
      delete out.net_a;
      delete out.net_b;
      delete out.r_mohm;
      delete out.dcr_ohm;
      delete out.esl_nh;
      delete out.i_max_a;
      return out;
    }

    function buildCapRowsFromIntent(src) {
      const rows = [];
      const byRef = new Map();
      const capModels = src && src.models && src.models.capacitors && typeof src.models.capacitors === 'object' && !Array.isArray(src.models.capacitors)
        ? src.models.capacitors
        : {};
      const biasMap = src && src.c_at_bias && typeof src.c_at_bias === 'object' && !Array.isArray(src.c_at_bias)
        ? src.c_at_bias
        : {};

      for (const [ref, m] of Object.entries(capModels)) {
        const obj = m && typeof m === 'object' ? m : {};
        const cNomUf = obj.nominal_f != null
          ? piRound(Number(obj.nominal_f) * 1e6, 5)
          : (obj.c_uf != null ? piNumOrNull(obj.c_uf) : (obj.c_nf != null ? piRound(Number(obj.c_nf) * 1e-3, 5) : null));
        const esrMohm = obj.esr_ohm != null
          ? piRound(Number(obj.esr_ohm) * 1e3, 5)
          : piNumOrNull(obj.esr_mohm);
        const eslNh = obj.esl_h != null
          ? piRound(Number(obj.esl_h) * 1e9, 5)
          : piNumOrNull(obj.esl_nh);
        const cEffUf = biasMap[ref] != null && Number.isFinite(Number(biasMap[ref]))
          ? piRound(Number(biasMap[ref]) * 1e6, 5)
          : null;
        const row = {
          refdes: String(ref || ''),
          part: obj.part != null ? String(obj.part) : '',
          dielectric: obj.dielectric != null ? String(obj.dielectric) : 'X7R',
          rated_v: piNumOrNull(obj.rated_v),
          c_nom_uf: cNomUf,
          bias_v: piNumOrNull(obj.bias_v),
          c_eff_uf: cEffUf,
          esr_mohm: esrMohm,
          esl_nh: eslNh,
          bias_curve: Array.isArray(obj.bias_curve) ? deepClone(obj.bias_curve) : [],
          _rawModel: deepClone(obj),
        };
        byRef.set(ref, row);
        rows.push(row);
      }

      for (const [ref, effF] of Object.entries(biasMap)) {
        if (byRef.has(ref)) continue;
        const cEffUf = effF != null && Number.isFinite(Number(effF)) ? piRound(Number(effF) * 1e6, 5) : null;
        rows.push({
          refdes: String(ref || ''),
          part: '',
          dielectric: 'X7R',
          rated_v: null,
          c_nom_uf: null,
          bias_v: null,
          c_eff_uf: cEffUf,
          esr_mohm: null,
          esl_nh: null,
          bias_curve: [],
          _rawModel: null,
        });
      }

      if (Array.isArray(src && src.c_at_bias)) {
        for (const c of src.c_at_bias) {
          if (!c || typeof c !== 'object') continue;
          const ref = String(c.refdes || c.part || '').trim();
          if (ref && byRef.has(ref)) continue;
          rows.push({
            refdes: ref,
            part: String(c.part || ''),
            dielectric: String(c.dielectric || 'X7R'),
            rated_v: piNumOrNull(c.rated_v),
            c_nom_uf: piNumOrNull(c.c_nom_uf != null ? c.c_nom_uf : c.c_uf),
            bias_v: piNumOrNull(c.bias_v),
            c_eff_uf: piNumOrNull(c.c_eff_uf != null ? c.c_eff_uf : c.c_uf),
            esr_mohm: piNumOrNull(c.esr_mohm),
            esl_nh: piNumOrNull(c.esl_nh),
            bias_curve: Array.isArray(c.bias_curve) ? deepClone(c.bias_curve) : [],
            _rawModel: null,
          });
        }
      }
      return rows;
    }

    function normalizeDismissedMap(raw) {
      const out = {};
      if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
        for (const [k, v] of Object.entries(raw)) {
          if (String(k || '').trim()) out[String(k).trim()] = String(v != null ? v : '');
        }
      } else if (Array.isArray(raw)) {
        for (const item of raw) {
          const k = String(item || '').trim();
          if (k) out[k] = 'dismissed';
        }
      }
      return out;
    }

    function buildCanonicalIntentForSave(draft) {
      const out = deepClone(draft || {});
      delete out._capRows;

      out.rails = (Array.isArray(draft.rails) ? draft.rails : [])
        .map((r) => {
          const c = normalizeRailRow(r);
          if (!c.return_gnd_net) delete c.return_gnd_net;
          return c;
        })
        .filter((r) => r.net.trim());

      out.devices = (Array.isArray(draft.devices) ? draft.devices : [])
        .map((d) => {
          const c = normalizeDeviceRow(d);
          for (const nk of ['dissipation_w', 'theta_ja_c_per_w', 'theta_jb_c_per_w', 'theta_jc_c_per_w', 'heatsink_rth_c_per_w', 'tj_max_c']) {
            if (c[nk] == null) delete c[nk];
          }
          if (!c.package_family) delete c.package_family;
          if (!c.layer) delete c.layer;
          if (!c.footprint_size_mm) delete c.footprint_size_mm;
          if (!c.note) delete c.note;
          return c;
        })
        .filter((d) => d.refdes.trim());

      out.regulators = (Array.isArray(draft.regulators) ? draft.regulators : [])
        .map((rg) => {
          const c = normalizeRegulatorRow(rg);
          if (c.kind === 'source' && !c.input_net.trim()) c.input_net = null;
          if (c.efficiency_pct == null || c.efficiency_pct <= 0) c.efficiency_pct = 100;
          if (c.quiescent_current_a == null) delete c.quiescent_current_a;
          if (c.dropout_v == null) delete c.dropout_v;
          return c;
        })
        .filter((rg) => rg.refdes.trim() && rg.output_net.trim() && rg.voltage_v != null && rg.voltage_v > 0);

      out.loads = (Array.isArray(draft.loads) ? draft.loads : [])
        .map((ld) => {
          const c = normalizeLoadRow(ld);
          if (c.current_a == null) c.current_a = 0;
          if (c.dc_tolerance === '' || c.dc_tolerance == null) delete c.dc_tolerance;
          if (c.ac_tolerance === '' || c.ac_tolerance == null) delete c.ac_tolerance;
          if (c.total_tolerance === '' || c.total_tolerance == null) delete c.total_tolerance;
          if (c.load_step && c.load_step.step_a != null && c.load_step.step_a !== 0) {
            const slew = c.load_step.slew_a_per_us != null && c.load_step.slew_a_per_us > 0
              ? c.load_step.slew_a_per_us
              : 1.0;
            c.load_step = { step_a: c.load_step.step_a, slew_a_per_us: slew };
          } else {
            delete c.load_step;
          }
          return c;
        })
        .filter((ld) => ld.refdes.trim() && ld.net.trim());

      out.series_links = (Array.isArray(draft.series_links) ? draft.series_links : [])
        .map((sl) => {
          const c = normalizeSeriesRow(sl);
          if (c.resistance_ohm == null || c.resistance_ohm < 0) c.resistance_ohm = 0;
          if (c.esl_h == null || c.esl_h < 0) c.esl_h = 0;
          if (!c.spice) delete c.spice;
          if (!c.diode) delete c.diode;
          return c;
        })
        .filter((sl) => sl.refdes.trim() && sl.input_net.trim() && sl.output_net.trim() && sl.input_net.trim() !== sl.output_net.trim());

      const models = (draft.models && typeof draft.models === 'object') ? deepClone(draft.models) : {};
      const capModelsOut = {};
      const cAtBiasOut = {};
      for (const row of (Array.isArray(draft._capRows) ? draft._capRows : [])) {
        const ref = String(row.refdes || '').trim();
        if (!ref) continue;
        if (row.c_nom_uf != null && row.c_nom_uf > 0) {
          const baseModel = (row._rawModel && typeof row._rawModel === 'object') ? deepClone(row._rawModel) : {};
          baseModel.nominal_f = Number((row.c_nom_uf * 1e-6).toPrecision(6));
          if (row.rated_v != null && row.rated_v > 0) baseModel.rated_v = row.rated_v;
          else delete baseModel.rated_v;
          baseModel.dielectric = String(row.dielectric || 'X7R').trim() || 'X7R';
          if (row.esr_mohm != null && row.esr_mohm >= 0) baseModel.esr_ohm = Number((row.esr_mohm * 1e-3).toPrecision(6));
          if (row.esl_nh != null && row.esl_nh >= 0) baseModel.esl_h = Number((row.esl_nh * 1e-9).toPrecision(6));
          if (row.part && String(row.part).trim()) baseModel.part = String(row.part).trim();
          if (Array.isArray(row.bias_curve) && row.bias_curve.length > 0) {
            baseModel.bias_curve = deepClone(row.bias_curve);
          }
          delete baseModel.bias_v;
          capModelsOut[ref] = baseModel;
        }
        if (row.c_eff_uf != null && row.c_eff_uf > 0) {
          cAtBiasOut[ref] = Number((row.c_eff_uf * 1e-6).toPrecision(6));
        }
      }
      if (Object.keys(capModelsOut).length > 0) {
        models.capacitors = capModelsOut;
      } else {
        delete models.capacitors;
      }
      out.models = models;
      out.c_at_bias = cAtBiasOut;
      out.dismissed_items = normalizeDismissedMap(draft.dismissed_items);
      return out;
    }

    function ensureIntentDraft() {
      if (intentDraft) return intentDraft;
      const src = (state && state.intentData && typeof state.intentData === 'object') ? deepClone(state.intentData) : {};
      intentDraft = {
        schema_version: src.schema_version || '0.2',
        ambient_temp_c: src.ambient_temp_c != null ? Number(src.ambient_temp_c) : 25.0,
        ground_nets: Array.isArray(src.ground_nets) ? src.ground_nets.slice() : ['GND'],
        stackup_preset: src.stackup_preset || '',
        rails: Array.isArray(src.rails) ? src.rails.map(normalizeRailRow) : [],
        devices: Array.isArray(src.devices) ? src.devices.map(normalizeDeviceRow) : [],
        regulators: Array.isArray(src.regulators) ? src.regulators.map(normalizeRegulatorRow) : [],
        loads: Array.isArray(src.loads) ? src.loads.map(normalizeLoadRow) : [],
        series_links: Array.isArray(src.series_links) ? src.series_links.map(normalizeSeriesRow) : [],
        _capRows: buildCapRowsFromIntent(src),
        c_at_bias: (src.c_at_bias && typeof src.c_at_bias === 'object' && !Array.isArray(src.c_at_bias)) ? deepClone(src.c_at_bias) : {},
        models: src.models && typeof src.models === 'object' ? deepClone(src.models) : {},
        dismissed_items: normalizeDismissedMap(src.dismissed_items),
      };
      // Preserve any extra v0.2 keys untouched (bucks, boosts, analysis, etc.)
      for (const [k, v] of Object.entries(src)) {
        if (!(k in intentDraft)) intentDraft[k] = deepClone(v);
      }
      return intentDraft;
    }

    function resetIntentDraftFromState() {
      intentDraft = null;
      intentDirty = false;
      intentYamlMode = false;
      intentYamlText = '';
    }

    async function loadIntentYamlFromBridge() {
      if (!state || !state.connected || !state.boardToken) return;
      try {
        const resp = await bridgeRequest('/api/v1/intent', 'POST', {
          board_token: state.boardToken,
          repo_root: (state.vcs && state.vcs.repoRoot) || undefined,
          board_path: (state.vcs && state.vcs.boardPath) || undefined,
          action: 'read',
        }, { timeoutMs: 12000 });
        if (resp && resp.intent && typeof resp.intent === 'object') {
          state.intentData = resp.intent;
          intentDraft = null;
          ensureIntentDraft();
        }
        if (resp && typeof resp.yaml_text === 'string') {
          intentYamlText = resp.yaml_text;
        }
      } catch (_e) {
        // Fallback to state.intentData
      }
    }

    async function saveIntentIfDirty() {
      if (!intentDirty) return { saved: false, changedDomains: [] };
      const payload = {
        board_token: (state && state.boardToken) || undefined,
        repo_root: (state && state.vcs && state.vcs.repoRoot) || undefined,
        board_path: (state && state.vcs && state.vcs.boardPath) || undefined,
        save: true,
      };
      if (state && state.intentPath) payload.intent_path = state.intentPath;
      if (intentYamlMode && intentYamlText.trim()) {
        payload.yaml_text = intentYamlText;
      } else {
        payload.intent = buildCanonicalIntentForSave(ensureIntentDraft());
      }
      if (!state || !state.connected) {
        if (state && intentDraft) {
          state.intentData = payload.intent ? deepClone(payload.intent) : buildCanonicalIntentForSave(intentDraft);
          state.intentDirty = false;
        }
        intentDirty = false;
        return { saved: true, offline: true, changedDomains: ['power_intent'] };
      }
      const resp = await bridgeRequest('/api/v1/intent', 'POST', payload, { timeoutMs: 15000 });
      if (resp && resp.intent) {
        state.intentData = resp.intent;
        intentDraft = null;
        ensureIntentDraft();
      } else if (intentDraft) {
        state.intentData = payload.intent ? deepClone(payload.intent) : buildCanonicalIntentForSave(intentDraft);
      }
      if (resp && resp.path) state.intentPath = resp.path;
      if (resp && typeof resp.yaml_text === 'string') intentYamlText = resp.yaml_text;
      state.intentSource = resp && resp.saved_path ? 'file' : (state.intentPath ? 'file' : 'memory');
      state.intentDirty = false;
      intentDirty = false;
      if (typeof updateIntentToggleLabel === 'function') updateIntentToggleLabel();
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
        EpTelemetry.track('rules.intent_save', { mode: intentYamlMode ? 'raw_yaml' : 'visual' });
      }
      return { saved: true, changedDomains: ['power_intent'] };
    }

    function isManifestNode(nodeId) {
      return typeof nodeId === 'string' && (nodeId.indexOf('mf_') === 0 || nodeId.startsWith('pi_'));
    }

    function renderErrorsBanner() {
      if (!manifestErrors || manifestErrors.length === 0) return '';
      return '<div class="jlc-mf-error-box">' +
        '<strong>配置校验提示：</strong>' +
        '<ul>' + manifestErrors.map((e) => '<li>' + escapeHtml(String(e)) + '</li>').join('') + '</ul>' +
      '</div>';
    }

    function renderStatusHeader(title, subtitle) {
      const badge = manifestExists
        ? '<span class="badge ok">已连接项目配置</span>'
        : '<span class="badge info">未创建（保存时自动写入）</span>';
      const dirtyTag = manifestDirty || manifestYamlDirty ? '<span class="badge warn">未保存</span>' : '';
      return '<div class="jlc-mf-head">' +
        '<div><div class="jlc-rules-sec-title" style="margin:0;">' + escapeHtml(title) + '</div>' +
        (subtitle ? '<div class="jlc-rules-note" style="margin-top:2px;">' + escapeHtml(subtitle) + '</div>' : '') +
        '</div>' +
        '<div class="jlc-mf-head-badges">' + badge + dirtyTag + '</div>' +
      '</div>' + renderErrorsBanner();
    }

    // ---- View 1: mf_project ----
    function renderProjectView(pane, nodeId) {
      const m = ensureManifestStructure(manifestData);
      manifestData = m;
      const p = m.project;
      const branchesHtml = (p.protected_branches || []).map((br, idx) =>
        '<span class="jlc-mf-chip">' + escapeHtml(br) +
          '<button type="button" class="jlc-mf-chip-del" data-del-pbr="' + idx + '" aria-label="移除">×</button>' +
        '</span>'
      ).join('');

      const table = '<table class="jlc-rules-table"><tbody>';
      if (nodeId === 'mf_branch') {
        const branches = new Set(['main', 'release/*', p.default_branch,
          ...(state.vcs?.branches || []).map(branch => branch.name || branch)]);
        const branchOptions = Array.from(branches).filter(Boolean).map(name =>
          '<option value="' + escapeHtml(String(name)) + '"></option>').join('');
        pane.innerHTML = '<datalist id="mfBranches">' + branchOptions + '</datalist>' +
          renderStatusHeader('分支保护', '在版本管理中指定需要通过签核的分支。') + table +
          '<tr><td>默认分支</td><td><input type="text" class="jlc-mf-input-wide" id="mfProjDefBranch" list="mfBranches" value="' + escapeHtml(p.default_branch || 'main') + '" /></td></tr>' +
        '</tbody></table>' +
        '<div class="jlc-rules-sec-title">受保护分支（支持通配符，如 release/*）</div>' +
        '<div class="jlc-mf-chips-wrap">' + (branchesHtml || '<span class="jlc-rules-note">暂无受保护分支</span>') + '</div>' +
        '<div class="jlc-rules-form-row" style="margin-top:var(--sp-2);">' +
          '<input type="text" id="mfNewProtectedBranch" list="mfBranches" class="jlc-rules-name-input" placeholder="如 main 或 release/*" />' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfAddPbr">添加保护分支</button>' +
        '</div>';

      } else if (nodeId === 'mf_source') {
        pane.innerHTML = renderStatusHeader('电源文件', '通常留空。使用外部文件时填写相对工程目录的 YAML 路径。供电参数请在「电源意图」中选择。') +
          '<datalist id="mfIntentPaths"><option value="power-intent.yaml"><option value="power_intent.yaml"></datalist>' + table +
          '<tr><td>配置文件路径</td><td><input type="text" class="jlc-mf-input-wide" id="mfProjIntent" list="mfIntentPaths" placeholder="自动查找 power-intent.yaml" value="' + escapeHtml(p.intent || '') + '" /></td></tr>' +
          '</tbody></table>';
      } else {
        pane.innerHTML = renderStatusHeader('工程信息', '新项目自动读取当前工程名称。已有项目沿用保存的名称。') + table +
          '<tr><td style="width:160px;">工程名称</td><td><input type="text" class="jlc-mf-input-wide" id="mfProjName" value="' + escapeHtml(p.name || '') + '" /></td></tr>' +
          '<tr><td>默认板卡文件</td><td><input type="text" class="jlc-mf-input-wide" id="mfProjBoard" value="' + escapeHtml(p.board || '') + '" /></td></tr>' +
          '<tr><td>板卡格式</td><td><select id="mfProjBackend" class="jlc-rules-unit-select">' +
            ['auto', 'jlc', 'kicad'].map((bk) => '<option value="' + bk + '"' + (p.backend === bk ? ' selected' : '') + '>' + ({auto:'自动识别',jlc:'嘉立创 EDA',kicad:'KiCad'})[bk] + '</option>').join('') +
          '</select></td></tr>' +
          '</tbody></table>';
      }

      const bindStr = (id, key, nullable) => {
        const el = pane.querySelector('#' + id);
        if (!el) return;
        el.addEventListener('change', () => {
          const val = el.value.trim();
          manifestData.project[key] = nullable ? (val || null) : val;
          manifestDirty = true;
        });
      };
      bindStr('mfProjName', 'name', false);
      bindStr('mfProjBoard', 'board', false);
      bindStr('mfProjBackend', 'backend', false);
      bindStr('mfProjIntent', 'intent', true);
      bindStr('mfProjDefBranch', 'default_branch', false);

      pane.querySelectorAll('[data-del-pbr]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const idx = Number(btn.getAttribute('data-del-pbr'));
          manifestData.project.protected_branches.splice(idx, 1);
          manifestDirty = true;
          renderProjectView(pane, nodeId);
        });
      });
      const btnAdd = pane.querySelector('#btnMfAddPbr');
      if (btnAdd) {
        btnAdd.addEventListener('click', () => {
          const inp = pane.querySelector('#mfNewProtectedBranch');
          const v = inp ? inp.value.trim() : '';
          if (!v) return;
          if (manifestData.project.protected_branches.indexOf(v) < 0) {
            manifestData.project.protected_branches.push(v);
            manifestDirty = true;
          }
          renderProjectView(pane, nodeId);
        });
      }
    }

    // ---- View 2: mf_targets ----
    function renderTargetsView(pane) {
      const m = ensureManifestStructure(manifestData);
      manifestData = m;
      const order = ['pr-fast', 'physics-full', 'tapeout-signoff'];
      const names = [...new Set([...order, ...Object.keys(m.targets)])].filter(n => m.targets[n]);
      if (!selectedTargetName || !m.targets[selectedTargetName]) {
        selectedTargetName = names[0] || 'pr-fast';
      }
      const tgt = m.targets[selectedTargetName] || {
        name: selectedTargetName,
        description: '',
        stages: ['integrity', 'constraints'],
        dx_mm: 0.5,
        coupled: false,
        include_return_path: true,
        include_impedance: true,
        write_visual_diff: false,
      };
      const isBuiltin = selectedTargetName === 'pr-fast' || selectedTargetName === 'physics-full' || selectedTargetName === 'tapeout-signoff'; // eds-allow: term

      const pillsHtml = names.map((nm) => {
        const lbl = checkTargetLabel(nm);
        const active = nm === selectedTargetName ? ' active' : '';
        return '<button type="button" class="jlc-mf-pill' + active + '" data-mf-tgt="' + escapeHtml(nm) + '">' + escapeHtml(lbl) + '</button>';
      }).join('');

      const stagesHtml = ALL_STAGES.map((st) => {
        const checked = Array.isArray(tgt.stages) && tgt.stages.indexOf(st.id) >= 0;
        return '<label class="jlc-mf-chk"><input type="checkbox" data-tgt-stage="' + st.id + '"' + (checked ? ' checked' : '') + ' /><span>' + escapeHtml(st.label) + '</span></label>';
      }).join('');

      pane.innerHTML =
        renderStatusHeader('检查方案', '勾选本方案要运行的检查。发现阻断问题时，版本管理可据此拦截合并。语义对比需要基线版本。') +
        '<div class="jlc-mf-pill-bar">' +
          pillsHtml +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfAddTarget">+ 新建方案</button>' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfCloneTarget">克隆当前</button>' +
          (isBuiltin ? '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnRestoreCheck">恢复本方案</button>' : '') +
          (!isBuiltin && names.length > 1
            ? '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfDelTarget">删除方案</button>'
            : '') +
        '</div>' +
        '<table class="jlc-rules-table"><tbody>' +
          (isBuiltin ? '' : '<tr><td>CI 调用名称</td><td class="mono" data-eds-tech>' + escapeHtml(selectedTargetName) + '</td></tr>') +
          '<tr><td style="width:160px;">用途</td><td><input type="text" class="jlc-mf-input-wide" id="mfTgtDesc" value="' + escapeHtml(tgt.description || '') + '" /></td></tr>' +
          '<tr><td>检查项</td><td><div class="jlc-mf-stage-grid">' + stagesHtml + '</div></td></tr>' +
          '<tr><td>物理网格精度 (mm)</td><td><input type="number" step="0.05" min="0.05" class="jlc-rules-cell-input" id="mfTgtDx" value="' + Number(tgt.dx_mm || 0.5).toFixed(2) + '" /></td></tr>' +
          '<tr><td>物理求解选项</td><td>' +
            '<div class="jlc-mf-stage-grid">' +
              '<label class="jlc-mf-chk"><input type="checkbox" id="mfTgtCoupled"' + (tgt.coupled ? ' checked' : '') + ' /><span>启用电热耦合</span></label>' +
              '<label class="jlc-mf-chk"><input type="checkbox" id="mfTgtRet"' + (tgt.include_return_path !== false ? ' checked' : '') + ' /><span>包含回流跨分割扫描</span></label>' +
              '<label class="jlc-mf-chk"><input type="checkbox" id="mfTgtImp"' + (tgt.include_impedance !== false ? ' checked' : '') + ' /><span>包含阻抗扫描</span></label>' +
              '<label class="jlc-mf-chk"><input type="checkbox" id="mfTgtVis"' + (tgt.write_visual_diff ? ' checked' : '') + ' /><span>输出离线 2D 对比</span></label>' +
            '</div>' +
          '</td></tr>' +
        '</tbody></table>';

      pane.querySelectorAll('[data-mf-tgt]').forEach((btn) => {
        btn.addEventListener('click', () => {
          selectedTargetName = btn.getAttribute('data-mf-tgt') || selectedTargetName;
          renderTargetsView(pane);
        });
      });

      pane.querySelector('#btnRestoreCheck')?.addEventListener('click', () => {
        manifestData.targets[selectedTargetName] = defaultManifestObject().targets[selectedTargetName];
        manifestDirty = true;
        renderTargetsView(pane);
      });

      const addCustomTarget = (baseCfg) => {
        let idx = 1;
        let newName = 'custom-check-' + idx;
        while (manifestData.targets[newName]) {
          idx += 1;
          newName = 'custom-check-' + idx;
        }
        const entered = typeof window.prompt === 'function' ? window.prompt('请输入新CI 调用名称（仅限字母、数字、连字符）：', newName) : newName;
        if (!entered) return;
        const clean = entered.trim().replace(/[^a-zA-Z0-9_-]/g, '-');
        if (!clean || manifestData.targets[clean]) {
          showBanner('CI 调用名称无效或已存在。', 'warn');
          return;
        }
        manifestData.targets[clean] = Object.assign({
          name: clean,
          description: '自定义签核方案',
          stages: ['integrity', 'bom_netlist', 'constraints'],
          dx_mm: 0.5,
          coupled: false,
          include_return_path: true,
          include_impedance: true,
          write_visual_diff: false,
        }, baseCfg ? deepClone(baseCfg) : {}, { name: clean });
        selectedTargetName = clean;
        manifestDirty = true;
        renderTargetsView(pane);
      };

      const btnAdd = pane.querySelector('#btnMfAddTarget');
      if (btnAdd) btnAdd.addEventListener('click', () => addCustomTarget(null));
      const btnClone = pane.querySelector('#btnMfCloneTarget');
      if (btnClone) btnClone.addEventListener('click', () => addCustomTarget(tgt));
      const btnDel = pane.querySelector('#btnMfDelTarget');
      if (btnDel) {
        btnDel.addEventListener('click', () => {
          delete manifestData.targets[selectedTargetName];
          selectedTargetName = Object.keys(manifestData.targets)[0] || '';
          manifestDirty = true;
          renderTargetsView(pane);
        });
      }

      const updateOptions = () => {
        const solve = tgt.stages.includes('physics');
        pane.querySelector('#mfTgtDx').closest('tr').hidden = !solve;
        pane.querySelector('#mfTgtCoupled').closest('tr').cells[0].textContent = solve ? '物理求解选项' : '对比报告';
        pane.querySelector('#mfTgtCoupled').closest('tr').hidden = !solve && !tgt.stages.includes('semantic_diff');
        ['mfTgtCoupled', 'mfTgtRet', 'mfTgtImp'].forEach(id => {
          pane.querySelector('#' + id).closest('label').hidden = !solve;
        });
        pane.querySelector('#mfTgtVis').closest('label').hidden = !tgt.stages.includes('semantic_diff');
      };
      updateOptions();
      const descEl = pane.querySelector('#mfTgtDesc');
      if (descEl) descEl.addEventListener('change', () => { tgt.description = descEl.value.trim(); manifestDirty = true; });
      const dxEl = pane.querySelector('#mfTgtDx');
      if (dxEl) dxEl.addEventListener('change', () => { const v = parseFloat(dxEl.value); if (Number.isFinite(v) && v > 0) { tgt.dx_mm = v; manifestDirty = true; } });
      const bindBool = (id, key) => {
        const el = pane.querySelector('#' + id);
        if (el) el.addEventListener('change', () => { tgt[key] = Boolean(el.checked); manifestDirty = true; });
      };
      bindBool('mfTgtCoupled', 'coupled');
      bindBool('mfTgtRet', 'include_return_path');
      bindBool('mfTgtImp', 'include_impedance');
      bindBool('mfTgtVis', 'write_visual_diff');

      pane.querySelectorAll('[data-tgt-stage]').forEach((cb) => {
        cb.addEventListener('change', () => {
          const stId = cb.getAttribute('data-tgt-stage');
          const cur = Array.isArray(tgt.stages) ? tgt.stages.slice() : [];
          if (cb.checked && cur.indexOf(stId) < 0) cur.push(stId);
          else if (!cb.checked) {
            const idx = cur.indexOf(stId);
            if (idx >= 0) cur.splice(idx, 1);
          }
          if (cb.checked && ['netcheck', 'bom_netlist'].includes(stId)) {
            const other = stId === 'netcheck' ? 'bom_netlist' : 'netcheck';
            if (cur.includes(other)) cur.splice(cur.indexOf(other), 1);
            pane.querySelector('[data-tgt-stage="' + other + '"]').checked = false;
          }
          tgt.stages = ALL_STAGES.map((s) => s.id).filter((id) => cur.indexOf(id) >= 0);
          updateOptions();
          manifestDirty = true;
        });
      });
    }

    // ---- View 3: mf_constraints ----
    const constraintPages = {
      mf_constraints: '板框限制', mf_trace: '最小线宽', mf_vias: '过孔数量',
      mf_keepout: '禁布区', mf_bom: 'BOM 必填字段', mf_dnp: '必须贴装的网络',
    };
    function renderConstraintsView(pane, nodeId) {
      const m = ensureManifestStructure(manifestData);
      manifestData = m;
      const c = m.constraints;
      const byNetEntries = Object.entries((c.min_trace_width_mm && c.min_trace_width_mm.by_net) || {});
      const viaEntries = Object.entries(c.min_via_count_per_net || {});
      const keepoutOn = c.forbidden_keepout_overlap !== false;
      const rows = {
        mf_constraints:
          '<tr><td style="vertical-align:top;">最大板宽</td><td style="vertical-align:top;"><input type="number" step="1" min="1" class="jlc-rules-cell-input" id="mfCWidth" placeholder="不限" value="' + (c.board_size_max_mm.width != null ? c.board_size_max_mm.width : '') + '" /></td><td class="mono" style="vertical-align:top;">mm</td></tr>' +
          '<tr><td style="vertical-align:top;">最大板高</td><td style="vertical-align:top;"><input type="number" step="1" min="1" class="jlc-rules-cell-input" id="mfCHeight" placeholder="不限" value="' + (c.board_size_max_mm.height != null ? c.board_size_max_mm.height : '') + '" /></td><td class="mono" style="vertical-align:top;">mm</td></tr>' +
          '<tr><td style="vertical-align:top;"><div>板边最小净空</div><div class="jlc-rules-note" style="margin-top:var(--sp-1);">铣刀分板常规 0.20–0.30 mm，V-CUT 建议 ≥ 0.40 mm；压边接插件焊盘自动豁免；留空则不检查</div></td><td style="vertical-align:top;"><input type="number" step="0.05" min="0" class="jlc-rules-cell-input" id="mfCEdge" placeholder="不限" value="' + (c.edge_clearance_mm != null ? c.edge_clearance_mm : '') + '" /></td><td class="mono" style="vertical-align:top;">mm</td></tr>',
        mf_trace:
          '<tr><td style="vertical-align:top;"><div>全局最小线宽</div><div class="jlc-rules-note" style="margin-top:var(--sp-1);">留空则不限制全局线宽，仍可由下方按网络规则单独约束</div></td><td style="vertical-align:top;"><input type="number" step="0.02" min="0.05" class="jlc-rules-cell-input" id="mfCTwDef" placeholder="不限" value="' + (c.min_trace_width_mm.default != null ? c.min_trace_width_mm.default : '') + '" /></td><td class="mono" style="vertical-align:top;">mm</td></tr>',
        mf_keepout:
          '<tr><td style="vertical-align:top;"><div style="display:flex;align-items:center;gap:var(--sp-1);flex-wrap:wrap;"><span>禁止图元侵入禁布区</span><span class="so-verdict-chip"></span></div><div class="jlc-rules-note" style="margin-top:var(--sp-1);">按禁布区勾选的禁铺铜/禁布线/禁过孔属性分别校验重叠面积（mm²）</div></td><td style="vertical-align:top;"><label class="jlc-mf-chk"><input type="checkbox" id="mfCKeepout"' + (keepoutOn ? ' checked' : '') + ' /><span>启用检查</span></label></td><td class="mono" style="vertical-align:top;">开关</td></tr>',
        mf_bom:
          '<tr><td style="vertical-align:top;">BOM 必填字段（逗号分隔）</td><td colspan="2" style="vertical-align:top;"><input type="text" class="jlc-mf-input-wide" id="mfCBomFields" placeholder="如参数值、封装或物料编号字段名" value="' + escapeHtml((c.required_bom_fields || []).join(', ')) + '" /></td></tr>',
        mf_dnp:
          '<tr><td style="vertical-align:top;">禁止不贴片（DNP）的关键网络（逗号分隔）</td><td colspan="2" style="vertical-align:top;"><input type="text" class="jlc-mf-input-wide" id="mfCDnpNets" placeholder="如 3V3, 5V, GND" value="' + escapeHtml((c.disallowed_dnp_nets || []).join(', ')) + '" /></td></tr>',
      };
      pane.innerHTML = renderStatusHeader(constraintPages[nodeId], '在「检查方案」中勾选「项目规则」后执行。') +
        (rows[nodeId] ?
        '<table class="jlc-rules-table" style="table-layout:fixed;"><thead><tr><th style="width:60%;">规则项</th><th style="width:26%;">数值 / 开关</th><th style="width:14%;">单位</th></tr></thead><tbody>' +
          rows[nodeId] + '</tbody></table>' : '');
      if (nodeId === 'mf_trace') pane.innerHTML +=
        '<div class="jlc-rules-sec-title">按网络最小线宽 (mm)</div>' +
        '<table class="jlc-rules-table"><thead><tr><th>网络名</th><th>最小线宽 (mm)</th><th>操作</th></tr></thead><tbody>' +
          (byNetEntries.length === 0
            ? '<tr><td colspan="3" class="jlc-rules-note">暂无按网络线宽覆盖</td></tr>'
            : byNetEntries.map(([net, val]) =>
                '<tr><td class="mono">' + escapeHtml(net) + '</td>' +
                '<td><input type="number" step="0.05" min="0.05" class="jlc-rules-cell-input" data-tw-net="' + escapeHtml(net) + '" value="' + Number(val) + '" /></td>' +
                '<td><button type="button" class="btn btn-xs" data-del-tw="' + escapeHtml(net) + '">删除</button></td></tr>'
              ).join('')) +
        '</tbody></table>' +
        '<div class="jlc-rules-form-row" style="margin-top:var(--sp-1);">' +
          '<input type="text" id="mfNewTwNet" class="jlc-rules-name-input" placeholder="网络名，如 VBUS" />' +
          '<input type="number" id="mfNewTwVal" step="0.05" min="0.05" class="jlc-rules-cell-input" placeholder="0.5" />' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfAddTw">添加线宽规则</button>' +
        '</div>';
      if (nodeId === 'mf_vias') pane.innerHTML +=
        '<div class="jlc-rules-sec-title">按网络最小过孔数</div>' +
        '<table class="jlc-rules-table"><thead><tr><th>网络名</th><th>最小过孔数</th><th>操作</th></tr></thead><tbody>' +
          (viaEntries.length === 0
            ? '<tr><td colspan="3" class="jlc-rules-note">暂无按网络过孔数要求</td></tr>'
            : viaEntries.map(([net, cnt]) =>
                '<tr><td class="mono">' + escapeHtml(net) + '</td>' +
                '<td><input type="number" step="1" min="0" class="jlc-rules-cell-input" data-via-net="' + escapeHtml(net) + '" value="' + Number(cnt) + '" /></td>' +
                '<td><button type="button" class="btn btn-xs" data-del-via="' + escapeHtml(net) + '">删除</button></td></tr>'
              ).join('')) +
        '</tbody></table>' +
        '<div class="jlc-rules-form-row" style="margin-top:var(--sp-1);">' +
          '<input type="text" id="mfNewViaNet" class="jlc-rules-name-input" placeholder="网络名，如 GND" />' +
          '<input type="number" id="mfNewViaCnt" step="1" min="1" class="jlc-rules-cell-input" placeholder="4" />' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfAddVia">添加过孔规则</button>' +
        '</div>';

      attachBoardChoices(pane);
      const parseOptNum = (el) => {
        const s = el ? el.value.trim() : '';
        if (!s) return null;
        const v = parseFloat(s);
        return Number.isFinite(v) ? v : null;
      };
      if (nodeId === 'mf_trace' || nodeId === 'mf_constraints') {
        const sync = document.createElement('button');
        sync.type = 'button';
        sync.className = 'jlc-rules-btn jlc-rules-btn-secondary';
        sync.textContent = nodeId === 'mf_trace' ? '使用布线规则的最小线宽' : '使用布线规则的板边净空';
        sync.onclick = () => {
          const rules = draftDesignRules || state.designRules;
          if (nodeId === 'mf_trace') c.min_trace_width_mm.default = rules.minTraceWidthMm;
          else c.edge_clearance_mm = rules.boardEdgeClearanceMm;
          manifestDirty = true;
          renderConstraintsView(pane, nodeId);
        };
        pane.appendChild(sync);
      }
      const wEl = pane.querySelector('#mfCWidth');
      if (wEl) wEl.addEventListener('change', () => { c.board_size_max_mm.width = parseOptNum(wEl); manifestDirty = true; });
      const hEl = pane.querySelector('#mfCHeight');
      if (hEl) hEl.addEventListener('change', () => { c.board_size_max_mm.height = parseOptNum(hEl); manifestDirty = true; });
      const eEl = pane.querySelector('#mfCEdge');
      if (eEl) eEl.addEventListener('change', () => { c.edge_clearance_mm = parseOptNum(eEl); manifestDirty = true; });
      const twEl = pane.querySelector('#mfCTwDef');
      if (twEl) twEl.addEventListener('change', () => { c.min_trace_width_mm.default = parseOptNum(twEl); manifestDirty = true; });
      const koEl = pane.querySelector('#mfCKeepout');
      if (koEl) {
        koEl.addEventListener('change', () => {
          c.forbidden_keepout_overlap = Boolean(koEl.checked);
          manifestDirty = true;
          renderConstraintsView(pane, nodeId);
        });
      }
      const bomEl = pane.querySelector('#mfCBomFields');
      if (bomEl) bomEl.addEventListener('change', () => { c.required_bom_fields = bomEl.value.split(',').map((s) => s.trim()).filter(Boolean); manifestDirty = true; });
      const dnpEl = pane.querySelector('#mfCDnpNets');
      if (dnpEl) dnpEl.addEventListener('change', () => { c.disallowed_dnp_nets = dnpEl.value.split(',').map((s) => s.trim()).filter(Boolean); manifestDirty = true; });

      pane.querySelectorAll('[data-tw-net]').forEach((inp) => {
        inp.addEventListener('change', () => {
          const v = parseFloat(inp.value);
          if (Number.isFinite(v) && v > 0) { c.min_trace_width_mm.by_net[inp.getAttribute('data-tw-net')] = v; manifestDirty = true; }
        });
      });
      pane.querySelectorAll('[data-del-tw]').forEach((btn) => {
        btn.addEventListener('click', () => {
          delete c.min_trace_width_mm.by_net[btn.getAttribute('data-del-tw')];
          manifestDirty = true;
          renderConstraintsView(pane, nodeId);
        });
      });
      const btnAddTw = pane.querySelector('#btnMfAddTw');
      if (btnAddTw) {
        btnAddTw.addEventListener('click', () => {
          const net = (pane.querySelector('#mfNewTwNet') || {}).value?.trim();
          const val = parseFloat((pane.querySelector('#mfNewTwVal') || {}).value);
          if (!net || !Number.isFinite(val) || val <= 0) return;
          c.min_trace_width_mm.by_net[net] = val;
          manifestDirty = true;
          renderConstraintsView(pane, nodeId);
        });
      }

      pane.querySelectorAll('[data-via-net]').forEach((inp) => {
        inp.addEventListener('change', () => {
          const v = parseInt(inp.value, 10);
          if (Number.isFinite(v) && v >= 0) { c.min_via_count_per_net[inp.getAttribute('data-via-net')] = v; manifestDirty = true; }
        });
      });
      pane.querySelectorAll('[data-del-via]').forEach((btn) => {
        btn.addEventListener('click', () => {
          delete c.min_via_count_per_net[btn.getAttribute('data-del-via')];
          manifestDirty = true;
          renderConstraintsView(pane, nodeId);
        });
      });
      const btnAddVia = pane.querySelector('#btnMfAddVia');
      if (btnAddVia) {
        btnAddVia.addEventListener('click', () => {
          const net = (pane.querySelector('#mfNewViaNet') || {}).value?.trim();
          const cnt = parseInt((pane.querySelector('#mfNewViaCnt') || {}).value, 10);
          if (!net || !Number.isFinite(cnt) || cnt < 0) return;
          c.min_via_count_per_net[net] = cnt;
          manifestDirty = true;
          renderConstraintsView(pane, nodeId);
        });
      }
    }

    // Each condition has its own navigation entry.
    function renderGatesView(pane, nodeId) {
      const m = ensureManifestStructure(manifestData);
      manifestData = m;
      const g = m.gates;

      const group = GATE_GROUPS[gateNodes.findIndex(node => node.id === nodeId)];
      const rows = group.items.map((item) => {
        const val = g[item.key];
        if (item.isBool) {
          return '<tr><td>' + escapeHtml(item.label) + '</td>' +
            '<td colspan="2"><label class="jlc-mf-chk"><input type="checkbox" data-gate-bool="' + item.key + '"' + (val ? ' checked' : '') + ' /><span>启用</span></label></td></tr>';
        }
        if (item.isStages) {
          const byCode = ['integrity', 'bom_netlist', 'semantic_diff', 'physics', 'constraints', 'native_drc', 'netcheck'];
          const cur = Array.isArray(val)
            ? val.map(ref => /^S\d+$/.test(ref) ? byCode[Number(ref.slice(1))] : ref.split(':').pop())
            : byCode.filter(id => id !== 'native_drc');
          const cbs = ALL_STAGES.map((st) =>
            '<label class="jlc-mf-chk"><input type="checkbox" data-gate-reqstage="' + st.id + '"' + (cur.indexOf(st.id) >= 0 ? ' checked' : '') + ' /><span>' + escapeHtml(st.label) + '</span></label>'
          ).join('');
          return '<tr><td>' + escapeHtml(item.label) + '</td><td colspan="2"><div class="jlc-mf-stage-grid">' + cbs + '</div></td></tr>';
        }
        const enabled = val !== null && val !== undefined && val !== '';
        return '<tr>' +
          '<td><label class="jlc-mf-chk"><input type="checkbox" data-gate-en="' + item.key + '"' + (enabled ? ' checked' : '') + ' /><span>' + escapeHtml(item.label) + '</span></label></td>' +
          '<td><input type="number" class="jlc-rules-cell-input" data-gate-num="' + item.key + '" data-gate-int="' + (item.isInt ? '1' : '0') + '"' +
            (item.step ? (' step="' + item.step + '"') : '') +
            (item.min != null ? (' min="' + item.min + '"') : '') +
            (item.max != null ? (' max="' + item.max + '"') : '') +
            (!enabled ? ' disabled' : '') +
            ' value="' + (enabled ? Number(val) : '') + '" placeholder="不启用" /></td>' +
          '<td class="mono">' + escapeHtml(item.unit || '') + '</td>' +
        '</tr>';
      }).join('');

      pane.innerHTML = renderStatusHeader(group.title, '仅在方案启用对应检查时生效。取消勾选可停用该条件。') +
        '<table class="jlc-rules-table"><thead><tr><th>检查项</th><th>设置</th><th>单位</th></tr></thead><tbody>' + rows + '</tbody></table>';

      pane.querySelectorAll('[data-gate-bool]').forEach((cb) => {
        cb.addEventListener('change', () => {
          g[cb.getAttribute('data-gate-bool')] = Boolean(cb.checked);
          manifestDirty = true;
        });
      });
      pane.querySelectorAll('[data-gate-reqstage]').forEach((cb) => {
        cb.addEventListener('change', () => {
          const picked = [];
          pane.querySelectorAll('[data-gate-reqstage]').forEach((el) => {
            if (el.checked) picked.push(el.getAttribute('data-gate-reqstage'));
          });
          g.required_stages = picked;
          manifestDirty = true;
        });
      });
      pane.querySelectorAll('[data-gate-en]').forEach((cb) => {
        cb.addEventListener('change', () => {
          const k = cb.getAttribute('data-gate-en');
          const inp = pane.querySelector('[data-gate-num="' + k + '"]');
          if (cb.checked) {
            if (inp) {
              inp.disabled = false;
              const v = inp.value.trim() === '' ? 0 : Number(inp.value);
              inp.value = String(v);
              g[k] = inp.getAttribute('data-gate-int') === '1' ? Math.round(v) : v;
              inp.focus();
            }
          } else {
            if (inp) { inp.disabled = true; inp.value = ''; }
            g[k] = null;
          }
          manifestDirty = true;
        });
      });
      pane.querySelectorAll('[data-gate-num]').forEach((inp) => {
        inp.addEventListener('change', () => {
          const k = inp.getAttribute('data-gate-num');
          const raw = inp.value.trim();
          if (raw === '') {
            g[k] = null;
          } else {
            const v = inp.getAttribute('data-gate-int') === '1' ? parseInt(raw, 10) : parseFloat(raw);
            if (Number.isFinite(v)) g[k] = v;
          }
          manifestDirty = true;
        });
      });
    }

    // ---- View 5: mf_waivers ----
    function renderWaiversView(pane) {
      const m = ensureManifestStructure(manifestData);
      manifestData = m;
      const waivers = m.waivers || [];

      const dlHtml = '<datalist id="mfWaiverRuleList">' +
        COMMON_WAIVER_RULE_IDS.map((rid) => '<option value="' + escapeHtml(rid) + '"></option>').join('') +
      '</datalist>';

      const rowsHtml = waivers.length === 0
        ? '<tr><td colspan="6" class="jlc-rules-note">暂无豁免记录；点击「新增豁免」或在签核发现检查器中点击「豁免此项…」。</td></tr>'
        : waivers.map((w, idx) =>
            '<tr>' +
              '<td><input type="text" list="mfWaiverRuleList" class="jlc-mf-cell-wide mono" data-w-idx="' + idx + '" data-w-key="rule_id" value="' + escapeHtml(w.rule_id || '') + '" placeholder="规则 ID" /></td>' +
              '<td><input type="text" class="jlc-mf-cell-mid mono" data-w-idx="' + idx + '" data-w-key="scope" value="' + escapeHtml(w.scope || '*') + '" placeholder="* 或网络/位号" /></td>' +
              '<td><input type="text" class="jlc-mf-cell-wide" data-w-idx="' + idx + '" data-w-key="reason" value="' + escapeHtml(w.reason || '') + '" placeholder="必填：豁免工程理由" /></td>' +
              '<td><input type="text" class="jlc-mf-cell-mid" data-w-idx="' + idx + '" data-w-key="approved_by" value="' + escapeHtml(w.approved_by || '') + '" placeholder="审批人" /></td>' +
              '<td><input type="date" class="jlc-mf-cell-mid" data-w-idx="' + idx + '" data-w-key="expires_on" value="' + escapeHtml(w.expires_on || '') + '" /></td>' +
              '<td><button type="button" class="btn btn-xs" data-w-del="' + idx + '">删除</button></td>' +
            '</tr>'
          ).join('');

      pane.innerHTML =
        renderStatusHeader('规则豁免清单', '对已知可控的签核违例登记豁免理由、到期日；保存后自动重跑签核并更新阻断结论。') +
        dlHtml +
        '<div class="jlc-rules-form-row">' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfAddWaiver">+ 新增豁免</button>' +
        '</div>' +
        '<table class="jlc-rules-table"><thead><tr><th>规则编号</th><th>范围</th><th>豁免理由</th><th>审批人</th><th>到期日</th><th>操作</th></tr></thead><tbody>' +
          rowsHtml +
        '</tbody></table>';

      const btnAdd = pane.querySelector('#btnMfAddWaiver');
      if (btnAdd) {
        btnAdd.addEventListener('click', () => {
          const defaultExp = new Date(Date.now() + 30 * 86400 * 1000).toISOString().slice(0, 10);
          m.waivers.push({
            rule_id: '',
            scope: '*',
            reason: '',
            approved_by: (state && state.vcs && state.vcs.owner) || 'human:engineer',
            expires_on: defaultExp,
          });
          manifestDirty = true;
          renderWaiversView(pane);
        });
      }
      pane.querySelectorAll('[data-w-idx]').forEach((inp) => {
        inp.addEventListener('change', () => {
          const idx = Number(inp.getAttribute('data-w-idx'));
          const key = inp.getAttribute('data-w-key');
          if (!m.waivers[idx]) return;
          const v = inp.value.trim();
          m.waivers[idx][key] = key === 'expires_on' ? (v || null) : v;
          manifestDirty = true;
        });
      });
      pane.querySelectorAll('[data-w-del]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const idx = Number(btn.getAttribute('data-w-del'));
          m.waivers.splice(idx, 1);
          manifestDirty = true;
          renderWaiversView(pane);
        });
      });
    }

    // ---- View 6: mf_layout_limits (all LAYOUT_LIMITS) ----
    function renderLayoutLimitsView(pane) {
      const m = ensureManifestStructure(manifestData);
      manifestData = m;
      const overrides = m.layout_limits || {};
      const catalog = Array.isArray(layoutLimitsCatalog) && layoutLimitsCatalog.length > 0
        ? layoutLimitsCatalog
        : getFallbackLayoutLimitsWithOta();

      const byId = new Map();
      const categoryOrder = [];
      const categoryMap = new Map();
      let enabledCount = 0;
      let defaultOnCount = 0;
      let optInCount = 0;
      let modifiedCount = 0;

      for (let i = 0; i < catalog.length; i += 1) {
        const item = catalog[i];
        if (!item || !item.id) continue;
        byId.set(item.id, item);
        const st = getLayoutLimitState(item, overrides);
        if (st.enabled) enabledCount += 1;
        if (st.defaultEnabled) defaultOnCount += 1;
        else optInCount += 1;
        if (st.isModified) modifiedCount += 1;

        const cat = item.category_zh || item.category || '其他';
        if (!categoryMap.has(cat)) {
          categoryOrder.push(cat);
          categoryMap.set(cat, []);
        }
        categoryMap.get(cat).push({ item, st });
      }

      const summaryHtml =
        '<div class="jlc-mf-chips-wrap" style="margin-bottom:var(--sp-2);">' +
          '<span class="so-verdict-chip">已启用 ' + enabledCount + ' / ' + byId.size + ' 项</span>' +
          '<span class="so-verdict-chip">默认开启 ' + defaultOnCount + ' 项</span>' +
          (optInCount > 0 ? '<span class="so-verdict-chip">按需开启 ' + optInCount + ' 项</span>' : '') +
          (modifiedCount > 0 ? '<span class="so-verdict-chip is-warn">已自定义 ' + modifiedCount + ' 项</span>' : '') +
        '</div>';

      const groupsHtml = categoryOrder.map((cat) => {
        const entries = categoryMap.get(cat) || [];
        const catEnabled = entries.reduce((acc, e) => acc + (e.st.enabled ? 1 : 0), 0);
        const isOpen = !collapsedLayoutCategories.has(cat);
        const rowsHtml = entries.map(({ item, st }) => {
          const pol = item.minimum ? '建议至少' : '建议不超过';
          const displayTitle = item.title_zh || item.title || item.id;
          const isIntUnit = item.unit === '颗' || item.unit === '条' || item.unit === '个' || item.unit === '处' || item.unit === '路';
          const stepAttr = isIntUnit ? '1' : '0.01';
          const optInBadge = !st.defaultEnabled
            ? '<span class="jlc-mf-optin-tag" title="默认关闭，按需勾选启用">按需开启</span>'
            : '';
          return '<tr' + (st.enabled ? '' : ' class="jlc-mf-row-disabled"') + '>' +
            '<td><label class="jlc-mf-chk"><input type="checkbox" data-ll-en="' + escapeHtml(item.id) + '"' + (st.enabled ? ' checked' : '') + ' />' +
              '<span>' + escapeHtml(displayTitle) + '</span>' + optInBadge + '</label></td>' +
            '<td>' + escapeHtml(pol) + '</td>' +
            '<td><input type="number" step="' + stepAttr + '" min="0" class="jlc-rules-cell-input" data-ll-val="' + escapeHtml(item.id) + '" value="' + st.val + '"' + (!st.enabled ? ' disabled' : '') + ' /></td>' +
            '<td class="mono">' + escapeHtml(item.unit || 'mm') + '</td>' +
            '<td class="mono">' + escapeHtml(String(item.default_value)) + '</td>' +
            '<td>' + (st.isModified ? '<button type="button" class="btn btn-xs" data-ll-rst="' + escapeHtml(item.id) + '">重置</button>' : '—') + '</td>' +
          '</tr>';
        }).join('');

        return '<details class="jlc-mf-group" data-ll-cat="' + escapeHtml(cat) + '"' + (isOpen ? ' open' : '') + '>' +
          '<summary class="jlc-mf-group-sum">' +
            '<span>' + escapeHtml(cat) + '</span>' +
            '<span class="jlc-mf-group-meta">已启用 ' + catEnabled + ' / ' + entries.length + '</span>' +
          '</summary>' +
          '<table class="jlc-rules-table"><thead><tr><th>检查项（勾选启用）</th><th>判定方向</th><th>当前阈值</th><th>单位</th><th>默认</th><th>操作</th></tr></thead><tbody>' +
            rowsHtml +
          '</tbody></table>' +
        '</details>';
      }).join('');

      pane.innerHTML =
        renderStatusHeader('版图审查项', '调整工程版图审查启发式触发线，启用按需审查项或关闭当前板卡不适用的检查项；修改后立即作用于后续检查。') +
        summaryHtml +
        groupsHtml;

      pane.querySelectorAll('details[data-ll-cat]').forEach((det) => {
        det.addEventListener('toggle', () => {
          const cat = det.getAttribute('data-ll-cat');
          if (!cat) return;
          if (det.open) collapsedLayoutCategories.delete(cat);
          else collapsedLayoutCategories.add(cat);
        });
      });

      pane.querySelectorAll('[data-ll-en]').forEach((cb) => {
        cb.addEventListener('change', () => {
          const id = cb.getAttribute('data-ll-en');
          const item = byId.get(id);
          const defaultEnabled = item ? getItemDefaultEnabled(item) : true;
          const defaultVal = item ? Number(item.default_value) : null;
          const prev = m.layout_limits[id];
          const cur = (prev && typeof prev === 'object') ? Object.assign({}, prev) : {};
          if (typeof prev === 'number' && Number.isFinite(prev)) cur.value = prev;
          cur.enabled = Boolean(cb.checked);
          const hasCustomVal = cur.value != null && cur.value !== '' && Number.isFinite(Number(cur.value)) &&
            (defaultVal == null || Math.abs(Number(cur.value) - defaultVal) > 1e-9);
          if (cur.enabled === defaultEnabled && !hasCustomVal) {
            delete m.layout_limits[id];
          } else {
            m.layout_limits[id] = cur;
          }
          localLayoutLimits = deepClone(m.layout_limits);
          saveStoredLayoutLimits(localLayoutLimits);
          manifestDirty = true;
          renderLayoutLimitsView(pane);
        });
      });
      pane.querySelectorAll('[data-ll-val]').forEach((inp) => {
        inp.addEventListener('change', () => {
          const id = inp.getAttribute('data-ll-val');
          const v = parseFloat(inp.value);
          if (!Number.isFinite(v) || v < 0) return;
          const item = byId.get(id);
          const st = item ? getLayoutLimitState(item, m.layout_limits) : { defaultEnabled: true, defaultVal: null, enabled: true };
          const prev = m.layout_limits[id];
          const cur = (prev && typeof prev === 'object') ? Object.assign({}, prev) : {};
          cur.enabled = st.enabled;
          cur.value = v;
          if (cur.enabled === st.defaultEnabled && st.defaultVal != null && Math.abs(v - st.defaultVal) <= 1e-9) {
            delete m.layout_limits[id];
          } else {
            m.layout_limits[id] = cur;
          }
          localLayoutLimits = deepClone(m.layout_limits);
          saveStoredLayoutLimits(localLayoutLimits);
          manifestDirty = true;
          renderLayoutLimitsView(pane);
        });
      });
      pane.querySelectorAll('[data-ll-rst]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const id = btn.getAttribute('data-ll-rst');
          delete m.layout_limits[id];
          localLayoutLimits = deepClone(m.layout_limits);
          saveStoredLayoutLimits(localLayoutLimits);
          manifestDirty = true;
          renderLayoutLimitsView(pane);
        });
      });
    }

    // ---- View 7: mf_yaml ----
    function renderYamlView(pane) {
      pane.innerHTML =
        renderStatusHeader('项目签核文本配置', '直接编辑项目签核文本配置；保存时会执行完整校验并原子写盘。') +
        '<div class="jlc-rules-form-row">' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfYamlReload">从磁盘重载</button>' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfYamlCopy">复制配置</button>' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfYamlReset">恢复默认模板</button>' +
        '</div>' +
        '<div data-eds-tech>' +
          '<textarea id="mfYamlTextarea" class="jlc-mf-yaml-area mono" spellcheck="false" aria-label="项目签核文本配置">' + escapeHtml(manifestYamlText || '') + '</textarea>' +
        '</div>';

      const ta = pane.querySelector('#mfYamlTextarea');
      if (ta) {
        ta.addEventListener('input', () => {
          manifestYamlText = ta.value;
          manifestYamlDirty = true;
        });
      }
      const btnReload = pane.querySelector('#btnMfYamlReload');
      if (btnReload) {
        btnReload.addEventListener('click', async () => {
          await loadManifestFromBridge(true);
          renderYamlView(pane);
          showBanner('已从磁盘重新加载项目签核配置。', 'info');
        });
      }
      const btnCopy = pane.querySelector('#btnMfYamlCopy');
      if (btnCopy) {
        btnCopy.addEventListener('click', async () => {
          const txt = ta ? ta.value : manifestYamlText;
          const ok = await copyTextToClipboard(txt || '', { format: 'text', source: 'manifest_config' });
          showBanner(ok ? '已复制项目签核配置到剪贴板。' : '复制失败。', ok ? 'ok' : 'warn');
        });
      }
      const btnReset = pane.querySelector('#btnMfYamlReset');
      if (btnReset) {
        btnReset.addEventListener('click', () => {
          manifestData = defaultManifestObject();
          manifestDirty = true;
          manifestYamlDirty = false;
          showBanner('已重置为默认项目配置，点击「应用」或「确认」写入磁盘。', 'info');
          renderYamlView(pane);
        });
      }
    }

    // ---- View 8: pi_intent_full (power-intent.yaml v0.2) ----
    function attachBoardChoices(pane) {
      const summary = state.boardSummary || {};
      const nets = new Set(summary.net_names || []);
      const refs = new Set(summary.component_refs || []);
      for (const rail of [...(state.rails || []), ...(state.intentData?.rails || [])]) {
        nets.add(typeof rail === 'string' ? rail : rail.net || rail.name);
      }
      for (const [net, parts] of Object.entries(state.railRolesByNet || {})) {
        nets.add(net);
        for (const part of parts) refs.add(part.refdes);
      }
      function choices(id, values) {
        const list = document.createElement('datalist');
        list.id = id;
        for (const value of values) {
          if (value) list.appendChild(new Option(value, value));
        }
        pane.appendChild(list);
      }
      choices('mfNets', nets);
      choices('mfRefs', refs);
      choices('mfVolts', [1, 1.2, 1.5, 1.8, 2.5, 3.3, 5, 9, 12, 24, 48]);
      choices('mfBomKeys', ['value', 'footprint', 'mpn']);
      pane.querySelectorAll('input[data-k], #piGndNets, #mfNewTwNet, #mfNewViaNet, #mfCDnpNets, #mfCBomFields').forEach(input => {
        const key = input.dataset.k || 'net';
        let id;
        if (input.id === 'mfCBomFields') id = 'mfBomKeys';
        else if (['net', 'input_net', 'output_net', 'net_a', 'net_b', 'return_gnd_net'].includes(key)) id = 'mfNets';
        else if (['refdes', 'decoupling_cap_refs', 'optional_load_refs'].includes(key)) id = 'mfRefs';
        else if (['nominal_voltage_v', 'voltage_v', 'bias_v', 'rated_v'].includes(key)) id = 'mfVolts';
        if (!id) return;
        input.setAttribute('list', id);
        if (input.type === 'text' && !input.placeholder) {
          input.placeholder = id === 'mfRefs' ? '选择位号' : id === 'mfBomKeys' ? '选择字段' : '选择网络';
        }
      });
    }

    const PRESET_TAB_META = {
      rails: { category: 'rails', arrKey: 'rails', addBtnId: 'btnPiAddRail' },
      devices: { category: 'devices', arrKey: 'devices', addBtnId: 'btnPiAddDev' },
      regulators: { category: 'regulators', arrKey: 'regulators', addBtnId: 'btnPiAddReg' },
      loads: { category: 'loads', arrKey: 'loads', addBtnId: 'btnPiAddLoad' },
      series: { category: 'series_links', arrKey: 'series_links', addBtnId: 'btnPiAddSeries' },
      caps: { category: 'capacitors', arrKey: '_capRows', addBtnId: 'btnPiAddCap' },
    };

    function buildRowFromPreset(subTab, preset) {
      const p = (preset && preset.params && typeof preset.params === 'object') ? preset.params : {};
      if (subTab === 'rails') {
        return normalizeRailRow({
          net: p.net || '',
          nominal_voltage_v: p.nominal_voltage_v,
          max_current_a: p.max_current_a != null ? p.max_current_a : 1.0,
          max_ir_drop_mv: p.max_ir_drop_mv != null ? p.max_ir_drop_mv : 50,
          return_gnd_net: p.return_gnd_net || 'GND',
          decoupling_cap_refs: [],
          optional_load_refs: [],
          note: p.note || preset.name || preset.label || '',
        });
      }
      if (subTab === 'devices') {
        return normalizeDeviceRow({
          refdes: '',
          package_family: p.package_family || '',
          dissipation_w: p.dissipation_w != null ? p.dissipation_w : 0.5,
          theta_ja_c_per_w: p.theta_ja_c_per_w,
          theta_jb_c_per_w: p.theta_jb_c_per_w,
          theta_jc_c_per_w: p.theta_jc_c_per_w,
          heatsink_rth_c_per_w: p.heatsink_rth_c_per_w,
          tj_max_c: p.tj_max_c != null ? p.tj_max_c : 125,
          layer: p.layer || 'Top',
          footprint_size_mm: p.footprint_size_mm,
          note: p.note || preset.name || preset.label || '',
        });
      }
      if (subTab === 'regulators') {
        return normalizeRegulatorRow({
          refdes: '',
          kind: p.kind || 'switcher',
          input_net: p.input_net || '',
          output_net: p.output_net || '',
          voltage_v: p.voltage_v != null ? p.voltage_v : 3.3,
          efficiency_pct: p.efficiency_pct != null ? p.efficiency_pct : 90,
          quiescent_current_a: p.quiescent_current_a,
          dropout_v: p.dropout_v,
        });
      }
      if (subTab === 'loads') {
        return normalizeLoadRow({
          refdes: '',
          net: p.net || '',
          current_a: p.current_a != null ? p.current_a : 0.2,
          ground_net: p.ground_net || 'GND',
          dc_tolerance: p.dc_tolerance != null ? p.dc_tolerance : '',
          ac_tolerance: p.ac_tolerance != null ? p.ac_tolerance : '',
          total_tolerance: p.total_tolerance != null ? p.total_tolerance : null,
          load_step: p.load_step ? deepClone(p.load_step) : null,
        });
      }
      if (subTab === 'series') {
        return normalizeSeriesRow({
          refdes: '',
          input_net: p.input_net || '',
          output_net: p.output_net || '',
          resistance_ohm: p.resistance_ohm != null ? p.resistance_ohm : (p.r_mohm != null ? p.r_mohm * 1e-3 : 0.05),
          esl_h: p.esl_h != null ? p.esl_h : (p.esl_nh != null ? p.esl_nh * 1e-9 : 0),
          diode: (p.diode && typeof p.diode === 'object') ? deepClone(p.diode) : (typeof p.diode === 'string' ? p.diode : null),
        });
      }
      // caps
      const cNomUf = p.c_uf != null
        ? Number(p.c_uf)
        : (p.nominal_f != null ? piRound(Number(p.nominal_f) * 1e6, 5) : 10);
      const biasV = p.default_bias_v != null
        ? Number(p.default_bias_v)
        : (p.bias_v != null ? Number(p.bias_v) : (p.rated_v != null && Number(p.rated_v) < 3.3 ? Number(p.rated_v) : 3.3));
      const cEffUf = (typeof EpIntentPresets !== 'undefined' && EpIntentPresets && typeof EpIntentPresets.evalBiasCapacitanceUf === 'function')
        ? EpIntentPresets.evalBiasCapacitanceUf(p, biasV)
        : cNomUf;
      const esrMohm = p.esr_mohm != null
        ? Number(p.esr_mohm)
        : (p.esr_ohm != null ? piRound(Number(p.esr_ohm) * 1e3, 5) : 10);
      const eslNh = p.esl_nh != null
        ? Number(p.esl_nh)
        : (p.esl_h != null ? piRound(Number(p.esl_h) * 1e9, 5) : 0.5);
      return {
        refdes: '',
        part: String(p.part || preset.id || ''),
        dielectric: String(p.dielectric || 'X7R'),
        rated_v: piNumOrNull(p.rated_v),
        c_nom_uf: cNomUf,
        bias_v: biasV,
        c_eff_uf: cEffUf != null ? cEffUf : cNomUf,
        esr_mohm: esrMohm,
        esl_nh: eslNh,
        bias_curve: Array.isArray(p.bias_curve) ? deepClone(p.bias_curve) : [],
        bias_voltage_curve: Array.isArray(p.bias_voltage_curve) ? deepClone(p.bias_voltage_curve) : [],
        _presetId: preset.id || '',
        _rawModel: null,
      };
    }

    function renderPresetToolbarHtml(subTab) {
      const meta = PRESET_TAB_META[subTab];
      if (!meta) return '';
      const ui = presetUiState[subTab] || { filter: '', selectedId: '' };
      const hasBoard = Boolean(typeof state !== 'undefined' && state && state.boardToken);
      return (
        '<div class="jlc-mf-preset-bar" data-preset-tab="' + escapeHtml(subTab) + '">' +
          '<input type="search" class="jlc-mf-cell-mid jlc-mf-preset-filter" id="piPresetFilter" placeholder="筛选型号/封装/标准/电压…" value="' + escapeHtml(ui.filter || '') + '" />' +
          '<select class="jlc-rules-unit-select jlc-mf-preset-select" id="piPresetSelect" aria-label="选择标准预设"></select>' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-primary jlc-mf-preset-btn" id="btnPiApplyPreset">+ 套用预设添加</button>' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary jlc-mf-preset-btn" id="' + meta.addBtnId + '">+ 自定义添加</button>' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary jlc-mf-preset-btn" id="btnPiSmartFillFromPcb"' + (hasBoard ? '' : ' disabled') + ' title="从当前同步的 PCB 自动识别并补全未确认项（不覆盖已确认行）">从当前 PCB 智能识别补全</button>' +
        '</div>' +
        '<div class="jlc-mf-preset-info" id="piPresetInfo" style="display:none;"></div>'
      );
    }

    async function smartFillIntentTabFromPcb(subTab, pane) {
      if (!state || !state.boardToken) {
        showBanner('请先同步 PCB 后再执行智能识别补全。', 'warn');
        return;
      }
      const intent = ensureIntentDraft();
      let srcIntent = state.intentData && typeof state.intentData === 'object' ? deepClone(state.intentData) : null;
      try {
        if (typeof bridgeRequest === 'function' && state.connected !== false) {
          const resp = await bridgeRequest('/api/v1/intent?board_token=' + encodeURIComponent(state.boardToken), 'GET', null, { timeoutMs: 15000 });
          if (resp && resp.intent && typeof resp.intent === 'object') {
            srcIntent = resp.intent;
          }
        }
      } catch (_e) { /* fall back to cached state.intentData */ }
      if (!srcIntent) {
        showBanner('未获取到当前 PCB 自动识别数据。', 'warn');
        return;
      }

      const mergeList = (targetArr, sourceArr, keyFn, normalizeFn) => {
        let added = 0;
        let updated = 0;
        const byKey = new Map();
        for (let i = 0; i < targetArr.length; i += 1) {
          const k = keyFn(targetArr[i]);
          if (k) byKey.set(k, targetArr[i]);
        }
        for (const raw of (sourceArr || [])) {
          if (!raw || typeof raw !== 'object') continue;
          const item = normalizeFn(raw);
          const k = keyFn(item);
          if (!k) continue;
          const existing = byKey.get(k);
          if (!existing) {
            item.confirmed = false;
            targetArr.push(item);
            byKey.set(k, item);
            added += 1;
          } else if (existing.confirmed !== true) {
            for (const [fk, fv] of Object.entries(item)) {
              if (fk === 'confirmed' || fv == null || fv === '' || (Array.isArray(fv) && !fv.length)) continue;
              if (existing[fk] == null || existing[fk] === '' || (Array.isArray(existing[fk]) && !existing[fk].length)) {
                existing[fk] = deepClone(fv);
                updated += 1;
              }
            }
          }
        }
        return added + updated;
      };

      let changed = 0;
      if (subTab === 'rails') {
        changed = mergeList(intent.rails, srcIntent.rails || state.rails || [], (r) => String(r.net || '').trim(), normalizeRailRow);
      } else if (subTab === 'devices') {
        const srcDevs = (srcIntent.devices || []).map((d) => {
          const copy = Object.assign({}, d);
          if ((copy.dissipation_w == null || copy.dissipation_w === '') && Number(copy.estimated_dissipation_w) > 0) {
            copy.dissipation_w = Number(copy.estimated_dissipation_w);
          }
          return copy;
        });
        changed = mergeList(intent.devices, srcDevs, (d) => String(d.refdes || '').trim(), normalizeDeviceRow);
      } else if (subTab === 'regulators') {
        changed = mergeList(intent.regulators, srcIntent.regulators || [], (rg) => (rg.refdes || '') + '|' + (rg.output_net || ''), normalizeRegulatorRow);
      } else if (subTab === 'loads') {
        changed = mergeList(intent.loads, srcIntent.loads || [], (ld) => (ld.refdes || '') + '|' + (ld.net || ''), normalizeLoadRow);
      } else if (subTab === 'series') {
        changed = mergeList(intent.series_links, srcIntent.series_links || [], (sl) => (sl.refdes || '') + '|' + (sl.output_net || ''), normalizeSeriesRow);
      } else if (subTab === 'caps') {
        const srcCaps = buildCapRowsFromIntent(srcIntent);
        if (!Array.isArray(intent._capRows)) intent._capRows = [];
        changed = mergeList(intent._capRows, srcCaps, (c) => String(c.refdes || '').trim(), (c) => Object.assign({}, c));
      }

      if (changed > 0) {
        intentDirty = true;
        renderIntentView(pane);
        showBanner('已从当前 PCB 智能识别补全 ' + changed + ' 处参数（已保留所有已确认条目）。', 'ok');
      } else {
        showBanner('当前标签页未发现新的可补全项（已有确认项均已保留）。', 'info');
      }
    }

    function renderIntentView(pane) {
      const intent = ensureIntentDraft();
      const [title, hint] = {
        rails: ['电源轨', '选择 PCB 供电网络或套用 JEDEC/USB-IF/PCI-SIG 标准预设。可自由修改额定电压、最大电流、允许压降与去耦电容。'],
        devices: ['器件热阻 (2R)', '选择器件位号或套用 JEDEC 封装热阻预设（θJA/θJB/θJC/Tjmax/外形），所有参数均支持手动微调。'],
        regulators: ['稳压器', '选择稳压器位号或套用常见 LDO/Buck/Boost 数据手册预设。效率按百分比填写（如 92），支持静态电流与压差。'],
        loads: ['负载电流', '选择用电器件位号或套用典型 MCU/DDR/PHY/外设负载预设，支持 DC/AC 容差与阶跃电流摆率。'],
        series: ['串联器件', '选择串联器件位号或套用磁珠/采样电阻/PPTC/肖特基预设。直流电阻按 mΩ、寄生电感按 nH 填写。'],
        caps: ['电容偏压特性', '选择电容位号或套用 Murata/Panasonic 数据手册预设。修改偏置电压时自动按偏压曲线计算有效容值，亦可手动覆盖。'],
        dismissed: ['已忽略提示', '移除条目后，下次检查会重新显示该提示。'],
        ground: ['回流地网', '选择实际地网。多个网络用英文逗号分隔。'],
        ambient: ['环境温度', '填写板卡运行环境的空气温度。'],
        stackup: ['板层结构', '默认读取当前板卡叠层，也可按层数、板厚筛选。'],
      }[intentSubTab];
      let bodyHtml = '';
      if (intentYamlMode) {
        bodyHtml =
          '<div class="jlc-rules-form-row">' +
            '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnPiYamlCopy">复制配置</button>' +
          '</div>' +
          '<div data-eds-tech>' +
            '<textarea id="piYamlTextarea" class="jlc-mf-yaml-area mono" spellcheck="false" aria-label="电源意图文本配置">' + escapeHtml(intentYamlText || '') + '</textarea>' +
          '</div>';
      } else {
        let tblHtml = '';
        const presetBar = renderPresetToolbarHtml(intentSubTab);
        if (intentSubTab === 'rails') {
          tblHtml =
            presetBar +
            '<div class="jlc-mf-scroll-x"><table class="jlc-rules-table jlc-mf-intent-table"><thead><tr>' +
              '<th>网络</th><th>标称电压(V)</th><th>最大电流(A)</th><th>最大压降(mV)</th><th>回流地网</th><th>去耦电容(逗号)</th><th>可选负载(逗号)</th><th>操作</th>' +
            '</tr></thead><tbody>' +
            (intent.rails.length === 0
              ? '<tr><td colspan="8" class="jlc-rules-note">暂无电源轨配置，可从上方选择标准预设或点击「+ 自定义添加」</td></tr>'
              : intent.rails.map((r, i) =>
                  '<tr>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="rails" data-i="' + i + '" data-k="net" value="' + escapeHtml(r.net || '') + '" /></td>' +
                    '<td><input type="number" step="0.05" class="jlc-rules-cell-input" data-pi-arr="rails" data-i="' + i + '" data-k="nominal_voltage_v" data-num="1" value="' + (r.nominal_voltage_v != null ? r.nominal_voltage_v : '') + '" /></td>' +
                    '<td><input type="number" step="0.1" min="0" class="jlc-rules-cell-input" data-pi-arr="rails" data-i="' + i + '" data-k="max_current_a" data-num="1" value="' + (r.max_current_a != null ? r.max_current_a : '') + '" /></td>' +
                    '<td><input type="number" step="1" min="0" class="jlc-rules-cell-input" data-pi-arr="rails" data-i="' + i + '" data-k="max_ir_drop_mv" data-num="1" value="' + (r.max_ir_drop_mv != null ? r.max_ir_drop_mv : '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="rails" data-i="' + i + '" data-k="return_gnd_net" value="' + escapeHtml(r.return_gnd_net || '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid" data-pi-arr="rails" data-i="' + i + '" data-k="decoupling_cap_refs" data-csv="1" value="' + escapeHtml((r.decoupling_cap_refs || []).join(', ')) + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid" data-pi-arr="rails" data-i="' + i + '" data-k="optional_load_refs" data-csv="1" value="' + escapeHtml((r.optional_load_refs || []).join(', ')) + '" /></td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="rails" data-i="' + i + '">删</button></td>' +
                  '</tr>'
                ).join('')) +
            '</tbody></table></div>';
        } else if (intentSubTab === 'devices') {
          tblHtml =
            presetBar +
            '<div class="jlc-mf-scroll-x"><table class="jlc-rules-table"><thead><tr>' +
              '<th>位号</th><th>封装族</th><th>功耗(W)</th><th>θJA</th><th>θJB</th><th>θJC</th><th>散热片Rth</th><th>Tjmax(°C)</th><th>所在层</th><th>外形(mm)</th><th>备注</th><th>操作</th>' +
            '</tr></thead><tbody>' +
            (intent.devices.length === 0
              ? '<tr><td colspan="12" class="jlc-rules-note">暂无器件 2R 热阻配置，可从上方选择 JEDEC 封装预设或点击「+ 自定义添加」</td></tr>'
              : intent.devices.map((d, i) => {
                  const layerNorm = String(d.layer || 'Top').toLowerCase() === 'bottom' ? 'Bottom' : 'Top';
                  return '<tr>' +
                    '<td><input type="text" class="jlc-mf-cell-sm mono" data-pi-arr="devices" data-i="' + i + '" data-k="refdes" value="' + escapeHtml(d.refdes || '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid" data-pi-arr="devices" data-i="' + i + '" data-k="package_family" placeholder="QFN/SOIC" value="' + escapeHtml(d.package_family || '') + '" /></td>' +
                    '<td><input type="number" step="0.05" min="0" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="dissipation_w" data-num="1" value="' + (d.dissipation_w != null ? d.dissipation_w : '') + '" /></td>' +
                    '<td><input type="number" step="1" min="0" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="theta_ja_c_per_w" data-num="1" value="' + (d.theta_ja_c_per_w != null ? d.theta_ja_c_per_w : '') + '" /></td>' +
                    '<td><input type="number" step="0.5" min="0" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="theta_jb_c_per_w" data-num="1" value="' + (d.theta_jb_c_per_w != null ? d.theta_jb_c_per_w : '') + '" /></td>' +
                    '<td><input type="number" step="0.5" min="0" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="theta_jc_c_per_w" data-num="1" value="' + (d.theta_jc_c_per_w != null ? d.theta_jc_c_per_w : '') + '" /></td>' +
                    '<td><input type="number" step="0.5" min="0" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="heatsink_rth_c_per_w" data-num="1" value="' + (d.heatsink_rth_c_per_w != null ? d.heatsink_rth_c_per_w : '') + '" /></td>' +
                    '<td><input type="number" step="5" min="25" max="200" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="tj_max_c" data-num="1" value="' + (d.tj_max_c != null ? d.tj_max_c : '') + '" /></td>' +
                    '<td><select class="jlc-rules-unit-select" data-pi-arr="devices" data-i="' + i + '" data-k="layer">' +
                      ['Top', 'Bottom'].map((sd) => '<option value="' + sd + '"' + (layerNorm === sd ? ' selected' : '') + '>' + sd + '</option>').join('') +
                    '</select></td>' +
                    '<td><input type="text" class="jlc-mf-cell-sm mono" data-pi-arr="devices" data-i="' + i + '" data-k="footprint_size_mm" data-fp="1" placeholder="5x5" value="' + escapeHtml(piFormatFootprintMm(d.footprint_size_mm)) + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid" data-pi-arr="devices" data-i="' + i + '" data-k="note" value="' + escapeHtml(d.note || '') + '" /></td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="devices" data-i="' + i + '">删</button></td>' +
                  '</tr>';
                }).join('')) +
            '</tbody></table></div>';
        } else if (intentSubTab === 'regulators') {
          tblHtml =
            presetBar +
            '<div class="jlc-mf-scroll-x"><table class="jlc-rules-table jlc-mf-intent-table"><thead><tr>' +
              '<th>位号</th><th>类型</th><th>输入网络</th><th>输出网络</th><th>输出电压(V)</th><th>效率(%)</th><th>静态电流(mA)</th><th>压差(V)</th><th>操作</th>' +
            '</tr></thead><tbody>' +
            (intent.regulators.length === 0
              ? '<tr><td colspan="9" class="jlc-rules-note">暂无稳压器配置，可从上方选择芯片预设或点击「+ 自定义添加」</td></tr>'
              : intent.regulators.map((rg, i) => {
                  const normKind = piNormalizeKind(rg.kind);
                  const iqMa = rg.quiescent_current_a != null ? piRound(rg.quiescent_current_a * 1e3, 4) : '';
                  return '<tr>' +
                    '<td><input type="text" class="jlc-mf-cell-sm mono" data-pi-arr="regulators" data-i="' + i + '" data-k="refdes" value="' + escapeHtml(rg.refdes || '') + '" /></td>' +
                    '<td><select class="jlc-rules-unit-select" data-pi-arr="regulators" data-i="' + i + '" data-k="kind">' +
                      REGULATOR_KINDS.map((rk) => '<option value="' + rk.value + '"' + (normKind === rk.value ? ' selected' : '') + '>' + escapeHtml(rk.label) + '</option>').join('') +
                    '</select></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="regulators" data-i="' + i + '" data-k="input_net" value="' + escapeHtml(rg.input_net || '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="regulators" data-i="' + i + '" data-k="output_net" value="' + escapeHtml(rg.output_net || '') + '" /></td>' +
                    '<td><input type="number" step="0.1" min="0" class="jlc-rules-cell-input" data-pi-arr="regulators" data-i="' + i + '" data-k="voltage_v" data-num="1" value="' + (rg.voltage_v != null ? rg.voltage_v : '') + '" /></td>' +
                    '<td><input type="number" step="1" min="1" max="100" class="jlc-rules-cell-input" data-pi-arr="regulators" data-i="' + i + '" data-k="efficiency_pct" data-num="1" value="' + (rg.efficiency_pct != null ? rg.efficiency_pct : '') + '" /></td>' +
                    '<td><input type="number" step="0.01" min="0" class="jlc-rules-cell-input" data-pi-arr="regulators" data-i="' + i + '" data-k="quiescent_current_a" data-scale="0.001" value="' + iqMa + '" /></td>' +
                    '<td><input type="number" step="0.05" min="0" class="jlc-rules-cell-input" data-pi-arr="regulators" data-i="' + i + '" data-k="dropout_v" data-num="1" value="' + (rg.dropout_v != null ? rg.dropout_v : '') + '" /></td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="regulators" data-i="' + i + '">删</button></td>' +
                  '</tr>';
                }).join('')) +
            '</tbody></table></div>';
        } else if (intentSubTab === 'loads') {
          tblHtml =
            presetBar +
            '<div class="jlc-mf-scroll-x"><table class="jlc-rules-table jlc-mf-intent-table"><thead><tr>' +
              '<th>位号</th><th>网络</th><th>电流(A)</th><th>DC容差</th><th>AC容差</th><th>阶跃电流(A)</th><th>摆率(A/μs)</th><th>操作</th>' +
            '</tr></thead><tbody>' +
            (intent.loads.length === 0
              ? '<tr><td colspan="8" class="jlc-rules-note">暂无负载配置，可从上方选择典型器件预设或点击「+ 自定义添加」</td></tr>'
              : intent.loads.map((ld, i) => {
                  const stepA = ld.load_step && ld.load_step.step_a != null ? ld.load_step.step_a : '';
                  const slew = ld.load_step && ld.load_step.slew_a_per_us != null ? ld.load_step.slew_a_per_us : '';
                  return '<tr>' +
                    '<td><input type="text" class="jlc-mf-cell-sm mono" data-pi-arr="loads" data-i="' + i + '" data-k="refdes" value="' + escapeHtml(ld.refdes || '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="loads" data-i="' + i + '" data-k="net" value="' + escapeHtml(ld.net || '') + '" /></td>' +
                    '<td><input type="number" step="any" min="0" class="jlc-rules-cell-input" data-pi-arr="loads" data-i="' + i + '" data-k="current_a" data-num="1" value="' + (ld.current_a != null ? ld.current_a : '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-sm mono" data-pi-arr="loads" data-i="' + i + '" data-k="dc_tolerance" placeholder="3%" value="' + escapeHtml(ld.dc_tolerance != null ? String(ld.dc_tolerance) : '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-sm mono" data-pi-arr="loads" data-i="' + i + '" data-k="ac_tolerance" placeholder="2%" value="' + escapeHtml(ld.ac_tolerance != null ? String(ld.ac_tolerance) : '') + '" /></td>' +
                    '<td><input type="number" step="any" min="0" class="jlc-rules-cell-input" data-pi-arr="loads" data-i="' + i + '" data-k="load_step.step_a" data-num="1" value="' + stepA + '" /></td>' +
                    '<td><input type="number" step="0.1" min="0" class="jlc-rules-cell-input" data-pi-arr="loads" data-i="' + i + '" data-k="load_step.slew_a_per_us" data-num="1" value="' + slew + '" /></td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="loads" data-i="' + i + '">删</button></td>' +
                  '</tr>';
                }).join('')) +
            '</tbody></table></div>';
        } else if (intentSubTab === 'series') {
          tblHtml =
            presetBar +
            '<div class="jlc-mf-scroll-x"><table class="jlc-rules-table jlc-mf-intent-table"><thead><tr>' +
              '<th>位号</th><th>输入网络</th><th>输出网络</th><th>串联电阻(mΩ)</th><th>寄生电感(nH)</th><th>操作</th>' +
            '</tr></thead><tbody>' +
            (intent.series_links.length === 0
              ? '<tr><td colspan="6" class="jlc-rules-note">暂无串联器件，可从上方选择磁珠/采样电阻/保险丝预设或点击「+ 自定义添加」</td></tr>'
              : intent.series_links.map((sl, i) => {
                  const rMohm = sl.resistance_ohm != null ? piRound(sl.resistance_ohm * 1e3, 5) : '';
                  const eslNh = sl.esl_h != null ? piRound(sl.esl_h * 1e9, 5) : '';
                  return '<tr>' +
                    '<td><input type="text" class="jlc-mf-cell-sm mono" data-pi-arr="series_links" data-i="' + i + '" data-k="refdes" value="' + escapeHtml(sl.refdes || '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="series_links" data-i="' + i + '" data-k="input_net" value="' + escapeHtml(sl.input_net || '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="series_links" data-i="' + i + '" data-k="output_net" value="' + escapeHtml(sl.output_net || '') + '" /></td>' +
                    '<td><input type="number" step="1" min="0" class="jlc-rules-cell-input" data-pi-arr="series_links" data-i="' + i + '" data-k="resistance_ohm" data-scale="0.001" value="' + rMohm + '" /></td>' +
                    '<td><input type="number" step="0.1" min="0" class="jlc-rules-cell-input" data-pi-arr="series_links" data-i="' + i + '" data-k="esl_h" data-scale="1e-9" value="' + eslNh + '" /></td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="series_links" data-i="' + i + '">删</button></td>' +
                  '</tr>';
                }).join('')) +
            '</tbody></table></div>';
        } else if (intentSubTab === 'caps') {
          const capRows = Array.isArray(intent._capRows) ? intent._capRows : (intent._capRows = []);
          tblHtml =
            presetBar +
            '<div class="jlc-mf-scroll-x"><table class="jlc-rules-table jlc-mf-intent-table"><thead><tr>' +
              '<th>位号</th><th>标称(μF)</th><th>介质</th><th>耐压(V)</th><th>偏置(V)</th><th>有效容值(μF)</th><th>ESR(mΩ)</th><th>ESL(nH)</th><th>操作</th>' +
            '</tr></thead><tbody>' +
            (capRows.length === 0
              ? '<tr><td colspan="9" class="jlc-rules-note">暂无电容偏压覆盖，可从上方选择 MLCC/聚合物电容预设或点击「+ 自定义添加」</td></tr>'
              : capRows.map((c, i) =>
                  '<tr>' +
                    '<td><input type="text" class="jlc-mf-cell-sm mono" data-pi-arr="_capRows" data-i="' + i + '" data-k="refdes" value="' + escapeHtml(c.refdes || '') + '" /></td>' +
                    '<td><input type="number" step="any" min="0" class="jlc-rules-cell-input" data-pi-arr="_capRows" data-i="' + i + '" data-k="c_nom_uf" data-num="1" value="' + (c.c_nom_uf != null ? c.c_nom_uf : '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-sm mono" data-pi-arr="_capRows" data-i="' + i + '" data-k="dielectric" placeholder="X7R" value="' + escapeHtml(c.dielectric || '') + '" /></td>' +
                    '<td><input type="number" step="any" min="0" class="jlc-rules-cell-input" data-pi-arr="_capRows" data-i="' + i + '" data-k="rated_v" data-num="1" value="' + (c.rated_v != null ? c.rated_v : '') + '" /></td>' +
                    '<td><input type="number" step="0.1" min="0" class="jlc-rules-cell-input" data-pi-arr="_capRows" data-i="' + i + '" data-k="bias_v" data-num="1" value="' + (c.bias_v != null ? c.bias_v : '') + '" /></td>' +
                    '<td><input type="number" step="any" min="0" class="jlc-rules-cell-input" data-pi-arr="_capRows" data-i="' + i + '" data-k="c_eff_uf" data-num="1" value="' + (c.c_eff_uf != null ? c.c_eff_uf : '') + '" /></td>' +
                    '<td><input type="number" step="any" min="0" class="jlc-rules-cell-input" data-pi-arr="_capRows" data-i="' + i + '" data-k="esr_mohm" data-num="1" value="' + (c.esr_mohm != null ? c.esr_mohm : '') + '" /></td>' +
                    '<td><input type="number" step="0.05" min="0" class="jlc-rules-cell-input" data-pi-arr="_capRows" data-i="' + i + '" data-k="esl_nh" data-num="1" value="' + (c.esl_nh != null ? c.esl_nh : '') + '" /></td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="_capRows" data-i="' + i + '">删</button></td>' +
                  '</tr>'
                ).join('')) +
            '</tbody></table></div>';
        } else {
          const dismissedEntries = Object.entries(normalizeDismissedMap(intent.dismissed_items));
          tblHtml =
            '<div class="jlc-mf-chips-wrap">' +
              (dismissedEntries.length === 0
                ? '<span class="jlc-rules-note">暂无已忽略的就绪推断项</span>'
                : dismissedEntries.map(([key, reason]) =>
                    '<span class="jlc-mf-chip mono" title="' + escapeHtml(reason || '') + '">' + escapeHtml(key) +
                      '<button type="button" class="jlc-mf-chip-del" data-pi-del-dis="' + escapeHtml(key) + '">×</button>' +
                    '</span>'
                  ).join('')) +
            '</div>';
        }

        const curPreset = String(intent.stackup_preset || '').trim();
        const singleRow = {
          ambient:
            '<tr><td style="width:150px;">环境温度 (°C)</td><td><input type="number" step="1" class="jlc-rules-cell-input" id="piAmbient" value="' + Number(intent.ambient_temp_c ?? 25) + '" /></td></tr>',
          stackup:
              '<tr><td style="width:100px;">叠层预设</td><td>' +
                '<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">' +
                  '<input type="search" class="jlc-mf-cell-mid" id="piStackupFilter" placeholder="筛选层数/板厚/型号…" style="width:140px;flex:0 0 140px;" />' +
                  '<select class="jlc-rules-unit-select" id="piStackup" style="flex:1;min-width:180px;">' +
                    '<option value="">默认（跟随当前板卡叠层）</option>' +
                    (curPreset ? '<option value="' + escapeHtml(curPreset) + '" selected>' + escapeHtml(curPreset) + '</option>' : '') +
                  '</select>' +
                '</div>' +
              '</td></tr>',
          ground:
            '<tr><td>地网络列表（逗号）</td><td colspan="3"><input type="text" class="jlc-mf-input-wide mono" id="piGndNets" value="' + escapeHtml((intent.ground_nets || []).join(', ')) + '" /></td></tr>',
        }[intentSubTab];
        bodyHtml = singleRow ? '<table class="jlc-rules-table"><tbody>' + singleRow + '</tbody></table>' : tblHtml;
      }

      pane.innerHTML =
        '<div class="jlc-mf-head">' +
          '<div><div class="jlc-rules-sec-title" style="margin:0;">' + title + '</div>' +
          '<div class="jlc-rules-note" style="margin-top:2px;">' + hint + '</div></div>' +
          '<div class="jlc-mf-head-badges">' +
            (intentDirty ? '<span class="badge warn">未保存</span>' : '') +
            '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnPiToggleYaml">' + (intentYamlMode ? '切换可视化编辑' : '编辑文本配置') + '</button>' +
          '</div>' +
        '</div>' + bodyHtml;

      const btnTog = pane.querySelector('#btnPiToggleYaml');
      if (btnTog) {
        btnTog.addEventListener('click', async () => {
          intentYamlMode = !intentYamlMode;
          if (intentYamlMode && !intentYamlText) {
            await loadIntentYamlFromBridge();
          }
          renderIntentView(pane);
        });
      }

      if (intentYamlMode) {
        const ta = pane.querySelector('#piYamlTextarea');
        if (ta) ta.addEventListener('input', () => { intentYamlText = ta.value; intentDirty = true; });
        const btnCp = pane.querySelector('#btnPiYamlCopy');
        if (btnCp) {
          btnCp.addEventListener('click', async () => {
            const ok = await copyTextToClipboard((ta ? ta.value : intentYamlText) || '', { format: 'text', source: 'power_intent_config' });
            showBanner(ok ? '已复制电源意图配置到剪贴板。' : '复制失败。', ok ? 'ok' : 'warn');
          });
        }
        return;
      }

      // Bind preset toolbar for the 6 preset-enabled tabs
      const presetMeta = PRESET_TAB_META[intentSubTab];
      if (presetMeta && typeof EpIntentPresets !== 'undefined' && EpIntentPresets) {
        const filterEl = pane.querySelector('#piPresetFilter');
        const selEl = pane.querySelector('#piPresetSelect');
        const infoEl = pane.querySelector('#piPresetInfo');
        const btnApply = pane.querySelector('#btnPiApplyPreset');
        const uiState = presetUiState[intentSubTab] || (presetUiState[intentSubTab] = { filter: '', selectedId: '' });

        const updatePresetInfo = (presetId) => {
          if (!infoEl) return;
          const preset = EpIntentPresets.findPresetById(presetMeta.category, presetId);
          if (!preset) {
            infoEl.style.display = 'none';
            infoEl.innerHTML = '';
            return;
          }
          const srcTxt = preset.source ? escapeHtml(preset.source) : '行业标准/数据手册';
          const sumTxt = preset.summary ? escapeHtml(preset.summary) : '';
          infoEl.style.display = 'flex';
          infoEl.innerHTML =
            '<span class="jlc-mf-preset-src-badge">出处</span>' +
            '<span class="jlc-mf-preset-src-text">' + srcTxt + '</span>' +
            (sumTxt ? '<span class="jlc-mf-preset-summary">' + sumTxt + '</span>' : '');
        };

        const populatePresetSelect = (query) => {
          if (!selEl) return;
          const filtered = EpIntentPresets.filterPresets(presetMeta.category, query);
          const grouped = EpIntentPresets.groupPresets(filtered);
          if (filtered.length === 0) {
            selEl.innerHTML = '<option value="">无匹配预设（可点击右侧「+ 自定义添加」）</option>';
            updatePresetInfo('');
            return;
          }
          let curId = uiState.selectedId;
          if (!filtered.some((p) => p.id === curId)) {
            curId = filtered[0].id;
            uiState.selectedId = curId;
          }
          selEl.innerHTML = grouped.map((g) =>
            '<optgroup label="' + escapeHtml(g.group) + '">' +
              g.items.map((p) =>
                '<option value="' + escapeHtml(p.id) + '"' + (p.id === curId ? ' selected' : '') + '>' +
                  escapeHtml(p.name || p.label || p.id) +
                '</option>'
              ).join('') +
            '</optgroup>'
          ).join('');
          updatePresetInfo(curId);
        };

        populatePresetSelect(uiState.filter);
        const tabAtRender = intentSubTab;
        EpIntentPresets.fetchPresets().then(() => {
          if (intentSubTab !== tabAtRender || !pane.contains(selEl)) return;
          populatePresetSelect(filterEl ? filterEl.value : uiState.filter);
        });

        if (filterEl) {
          filterEl.addEventListener('input', () => {
            uiState.filter = filterEl.value;
            populatePresetSelect(filterEl.value);
          });
        }
        if (selEl) {
          selEl.addEventListener('change', () => {
            uiState.selectedId = selEl.value;
            updatePresetInfo(selEl.value);
          });
        }
        if (btnApply) {
          btnApply.addEventListener('click', () => {
            const pid = selEl ? selEl.value : uiState.selectedId;
            const preset = EpIntentPresets.findPresetById(presetMeta.category, pid);
            if (!preset) return;
            const row = buildRowFromPreset(intentSubTab, preset);
            if (!Array.isArray(intent[presetMeta.arrKey])) intent[presetMeta.arrKey] = [];
            intent[presetMeta.arrKey].push(row);
            intentDirty = true;
            renderIntentView(pane);
          });
        }
        const btnSmartFill = pane.querySelector('#btnPiSmartFillFromPcb');
        if (btnSmartFill) {
          btnSmartFill.addEventListener('click', () => {
            smartFillIntentTabFromPcb(intentSubTab, pane);
          });
        }
      }

      const ambEl = pane.querySelector('#piAmbient');
      if (ambEl) ambEl.addEventListener('change', () => { const v = parseFloat(ambEl.value); if (Number.isFinite(v)) { intent.ambient_temp_c = v; intentDirty = true; } });
      const stkEl = pane.querySelector('#piStackup');
      const stkFilterEl = pane.querySelector('#piStackupFilter');
      if (stkEl) {
        const populateStackupOptions = (presets, query) => {
          const q = String(query || '').trim().toLowerCase();
          const curVal = String(intent.stackup_preset || '').trim();
          const filtered = (presets || []).filter((p) => {
            if (!q) return true;
            const hay = (String(p.id || '') + ' ' + String(p.label || '') + ' ' + String(p.vendor || '') + ' ' + String(p.prepreg_family || '') + ' ' + String(p.layer_count || '') + '层').toLowerCase();
            return hay.includes(q);
          });
          let optsHtml = '<option value="">默认（跟随当前板卡叠层）</option>';
          let matchedCur = !curVal;
          for (const p of filtered) {
            const pid = String(p.id || '');
            const selAttr = pid === curVal ? ' selected' : '';
            if (pid === curVal) matchedCur = true;
            optsHtml += '<option value="' + escapeHtml(pid) + '"' + selAttr + '>' + escapeHtml((p.label || pid) + ' (' + pid + ')') + '</option>';
          }
          if (!matchedCur && curVal) {
            optsHtml += '<option value="' + escapeHtml(curVal) + '" selected>' + escapeHtml(curVal) + '</option>';
          }
          stkEl.innerHTML = optsHtml;
        };
        const ensurePresets = async () => {
          if (!window.__epStackupPresetsCache) {
            try {
              const res = await bridgeRequest('/api/v1/stackup/presets', 'GET', null, { timeoutMs: 5000 });
              window.__epStackupPresetsCache = (res && Array.isArray(res.presets)) ? res.presets : [];
            } catch (_e) {
              window.__epStackupPresetsCache = [];
            }
          }
          populateStackupOptions(window.__epStackupPresetsCache, stkFilterEl ? stkFilterEl.value : '');
        };
        ensurePresets();
        if (stkFilterEl) {
          stkFilterEl.addEventListener('input', () => {
            populateStackupOptions(window.__epStackupPresetsCache || [], stkFilterEl.value);
          });
        }
        stkEl.addEventListener('change', () => { intent.stackup_preset = stkEl.value.trim() || null; intentDirty = true; });
      }
      const gndEl = pane.querySelector('#piGndNets');
      if (gndEl) gndEl.addEventListener('change', () => { intent.ground_nets = gndEl.value.split(',').map((s) => s.trim()).filter(Boolean); intentDirty = true; });

      attachBoardChoices(pane);
      const bindAdd = (btnId, arrKey, template) => {
        const btn = pane.querySelector('#' + btnId);
        if (btn) {
          btn.addEventListener('click', () => {
            if (!Array.isArray(intent[arrKey])) intent[arrKey] = [];
            intent[arrKey].push(deepClone(template));
            intentDirty = true;
            renderIntentView(pane);
          });
        }
      };
      bindAdd('btnPiAddRail', 'rails', normalizeRailRow({ net: '', nominal_voltage_v: 3.3, max_current_a: 1.0, max_ir_drop_mv: 50, return_gnd_net: 'GND', decoupling_cap_refs: [], optional_load_refs: [] }));
      bindAdd('btnPiAddDev', 'devices', normalizeDeviceRow({ refdes: '', package_family: '', dissipation_w: 0.5, theta_ja_c_per_w: 45, tj_max_c: 125, layer: 'Top' }));
      bindAdd('btnPiAddReg', 'regulators', normalizeRegulatorRow({ refdes: '', kind: 'switcher', input_net: '', output_net: '', voltage_v: 3.3, efficiency_pct: 90 }));
      bindAdd('btnPiAddLoad', 'loads', normalizeLoadRow({ refdes: '', net: '', current_a: 0.5, ground_net: 'GND' }));
      bindAdd('btnPiAddSeries', 'series_links', normalizeSeriesRow({ refdes: '', input_net: '', output_net: '', resistance_ohm: 0.01, esl_h: 0 }));
      bindAdd('btnPiAddCap', '_capRows', { refdes: '', part: '', dielectric: 'X7R', rated_v: 16, c_nom_uf: 10, bias_v: 3.3, c_eff_uf: 10, esr_mohm: 10, esl_nh: 0.5, bias_curve: [], _rawModel: null });

      pane.querySelectorAll('[data-pi-arr]').forEach((el) => {
        el.addEventListener('change', () => {
          const arrKey = el.getAttribute('data-pi-arr');
          const idx = Number(el.getAttribute('data-i'));
          const k = el.getAttribute('data-k');
          const row = intent[arrKey] && intent[arrKey][idx];
          if (!row) return;
          const scaleAttr = el.getAttribute('data-scale');
          if (el.getAttribute('data-csv') === '1') {
            row[k] = el.value.split(',').map((s) => s.trim()).filter(Boolean);
          } else if (el.getAttribute('data-fp') === '1') {
            row[k] = piParseFootprintMm(el.value);
          } else if (scaleAttr) {
            const scale = Number(scaleAttr);
            const raw = el.value.trim();
            const v = raw === '' ? null : parseFloat(raw);
            row[k] = (v != null && Number.isFinite(v)) ? piRound(v * scale, 6) : null;
          } else if (k.indexOf('load_step.') === 0) {
            const subKey = k.slice('load_step.'.length);
            const raw = el.value.trim();
            const v = raw === '' ? null : parseFloat(raw);
            if (!row.load_step || typeof row.load_step !== 'object') {
              row.load_step = { step_a: null, slew_a_per_us: null };
            }
            row.load_step[subKey] = (v != null && Number.isFinite(v)) ? v : null;
            if (row.load_step.step_a == null && row.load_step.slew_a_per_us == null) {
              row.load_step = null;
            }
          } else if (el.getAttribute('data-int') === '1') {
            const v = el.value.trim() === '' ? null : parseInt(el.value, 10);
            row[k] = Number.isFinite(v) ? v : null;
          } else if (el.getAttribute('data-num') === '1') {
            const v = el.value.trim() === '' ? null : parseFloat(el.value);
            row[k] = Number.isFinite(v) ? v : null;
          } else {
            row[k] = el.value.trim();
          }

          // Auto-recompute DC-bias effective capacitance when bias_v or c_nom_uf changes on a preset cap row
          if (arrKey === '_capRows' && (k === 'bias_v' || k === 'c_nom_uf') && typeof EpIntentPresets !== 'undefined' && EpIntentPresets) {
            const hasCurve = Array.isArray(row.bias_curve) && row.bias_curve.length > 0;
            const preset = (!hasCurve && row._presetId) ? EpIntentPresets.findPresetById('capacitors', row._presetId) : null;
            const curveSrc = hasCurve ? row : (preset ? Object.assign({}, preset.params, { c_uf: row.c_nom_uf }) : null);
            if (curveSrc && row.bias_v != null) {
              const eff = EpIntentPresets.evalBiasCapacitanceUf(curveSrc, row.bias_v);
              if (eff != null) {
                row.c_eff_uf = eff;
                const effEl = pane.querySelector('[data-pi-arr="_capRows"][data-i="' + idx + '"][data-k="c_eff_uf"]');
                if (effEl) effEl.value = String(eff);
              }
            }
          }
          intentDirty = true;
        });
      });

      pane.querySelectorAll('[data-pi-del]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const arrKey = btn.getAttribute('data-pi-del');
          const idx = Number(btn.getAttribute('data-i'));
          if (Array.isArray(intent[arrKey])) {
            intent[arrKey].splice(idx, 1);
            intentDirty = true;
            renderIntentView(pane);
          }
        });
      });

      pane.querySelectorAll('[data-pi-del-dis]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const key = btn.getAttribute('data-pi-del-dis');
          if (intent.dismissed_items && typeof intent.dismissed_items === 'object' && !Array.isArray(intent.dismissed_items)) {
            delete intent.dismissed_items[key];
          }
          intentDirty = true;
          renderIntentView(pane);
        });
      });
    }

    function renderNode(pane, nodeId) {
      if (!pane) return false;
      if (!isManifestNode(nodeId)) return false;
      if (['mf_project', 'mf_branch', 'mf_source'].includes(nodeId)) renderProjectView(pane, nodeId);
      else if (nodeId === 'mf_targets') renderTargetsView(pane);
      else if (constraintPages[nodeId]) renderConstraintsView(pane, nodeId);
      else if (gateNodes.some(node => node.id === nodeId)) renderGatesView(pane, nodeId);
      else if (nodeId === 'mf_waivers') renderWaiversView(pane);
      else if (nodeId === 'mf_layout_limits') renderLayoutLimitsView(pane);
      else if (nodeId === 'mf_yaml') renderYamlView(pane);
      else if (nodeId.startsWith('pi_')) {
        intentSubTab = nodeId === 'pi_intent_full' ? 'rails' : nodeId.slice(3);
        renderIntentView(pane);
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
      renderNode,
      prefillWaiver,
      getLayoutLimitsPayload,
      getEffectiveLayoutLimitsCatalog: () =>
        Array.isArray(layoutLimitsCatalog) && layoutLimitsCatalog.length > 0
          ? layoutLimitsCatalog.slice()
          : getFallbackLayoutLimitsWithOta(),
      syncManifestSummaryToVcs,
      hasDirtyChanges: () => Boolean(manifestDirty || manifestYamlDirty || intentDirty),
      getManifest: () => manifestData,
    };
  })();
