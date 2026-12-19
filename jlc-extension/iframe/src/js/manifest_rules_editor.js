  // ===== Manifest & Power-Intent Rules Editor (Design Rules Modal Extension) =====
  // Manages eprjphys.yaml (project, targets, constraints, 28 gates, waivers, 17 layout_limits, raw YAML)
  // and power-intent.yaml v0.2 (visual + raw YAML) inside the Design Rules modal.
  const ManifestRulesEditor = (() => {
    const ALL_STAGES = [
      { id: 'integrity', label: 'S0 完整性' },
      { id: 'bom_netlist', label: 'S1 BOM/网表' },
      { id: 'semantic_diff', label: 'S2 语义对比' },
      { id: 'physics', label: 'S3 物理检查' },
      { id: 'constraints', label: 'S4 项目规则' },
      { id: 'native_drc', label: 'S5 原生 DRC' },
    ];

    const GATE_GROUPS = [
      {
        id: 'ecn_layout',
        title: '变更与版图审查',
        items: [
          { key: 'max_critical_ecn', label: '最大严重变更数', unit: '项', isInt: true, step: '1', min: '0' },
          { key: 'max_high_ecn', label: '最大高风险变更数', unit: '项', isInt: true, step: '1', min: '0' },
          { key: 'max_layout_findings', label: '最大未豁免版图发现数', unit: '项', isInt: true, step: '1', min: '0' },
        ],
      },
      {
        id: 'dc_thermal',
        title: '直流压降、温升与回流',
        items: [
          { key: 'max_ir_drop_mv', label: '最大绝对压降', unit: 'mV', step: '1', min: '0' },
          { key: 'max_ir_drop_regression_pct', label: '压降最大回归比例', unit: '%', step: '0.5', min: '0' },
          { key: 'max_ir_drop_regression_mv', label: '压降最大回归增量', unit: 'mV', step: '1', min: '0' },
          { key: 'max_temp_rise_c', label: '最大允许温升 (ΔT)', unit: '°C', step: '1', min: '0' },
          { key: 'max_return_split_increase', label: '跨分割最大新增数', unit: '处', isInt: true, step: '1', min: '0' },
        ],
      },
      {
        id: 'pi_pdn',
        title: '电源完整性 (PDN / 串扰 / 容差)',
        items: [
          { key: 'min_pdn_worst_z_margin_db', label: 'PDN 阻抗最小裕量', unit: 'dB', step: '0.5' },
          { key: 'max_pdn_transient_undershoot_mv', label: '阶跃响应最大跌落', unit: 'mV', step: '1', min: '0' },
          { key: 'min_switcher_victim_margin_pct', label: '开关串扰最小裕量', unit: '%', step: '1' },
          { key: 'min_tolerance_stack_worst_margin_mv', label: '电压容差栈最小裕量', unit: 'mV', step: '1' },
          { key: 'worst_ic_pdn_ratio', label: 'IC 端口 PDN 最大比值', unit: 'x', step: '0.05', min: '0' },
        ],
      },
      {
        id: 'si_channel',
        title: '高速通道、阻抗与串扰',
        items: [
          { key: 'max_impedance_violations', label: '最大阻抗违例数', unit: '项', isInt: true, step: '1', min: '0' },
          { key: 'fab_band_violations_count', label: '制程波动带违例上限', unit: '项', step: '1', min: '0' },
          { key: 'worst_lane_insertion_loss_db', label: '通道最差插损上限', unit: 'dB', step: '0.5' },
          { key: 'min_lane_eye_height_mv', label: '通道最小眼高', unit: 'mV', step: '5', min: '0' },
          { key: 'max_next_pct', label: '近端串扰 (NEXT) 上限', unit: '%', step: '0.5', min: '0' },
          { key: 'max_fext_pct', label: '远端串扰 (FEXT) 上限', unit: '%', step: '0.5', min: '0' },
          { key: 'max_lane_scd21_db', label: '模态转换 SCD21 上限', unit: 'dB', step: '1' },
          { key: 'max_lane_sdc21_db', label: '模态转换 SDC21 上限', unit: 'dB', step: '1' },
          { key: 'min_lane_sdd21_db', label: '差分插损 SDD21 下限', unit: 'dB', step: '0.5' },
          { key: 'max_lane_sdd11_db', label: '差分回损 SDD11 上限', unit: 'dB', step: '1' },
          { key: 'min_lane_pda_height_mv', label: 'PDA 最小眼高', unit: 'mV', step: '5', min: '0' },
          { key: 'min_lane_pda_width_ui', label: 'PDA 最小眼宽 (0..1)', unit: 'UI', step: '0.05', min: '0', max: '1' },
        ],
      },
      {
        id: 's4_linked',
        title: 'S4 默认基础规则与制造联动',
        defaultOpen: true,
        items: [
          { key: 'enable_padcheck', label: '启用焊盘与阻焊多边形检查（默认开启）', isBool: true },
          { key: 'max_padcheck_errors', label: '焊盘检查阻断错误上限', unit: '项', isInt: true, step: '1', min: '0' },
          { key: 'enable_dfm_precheck', label: '启用铜皮制造预检', isBool: true },
          { key: 'min_dfm_score', label: '铜皮制造预检最低得分', unit: '分', isInt: true, step: '1', min: '0', max: '100' },
        ],
      },
      {
        id: 'policy',
        title: '流程与严格策略',
        items: [
          { key: 'fail_on_parse_warnings', label: '存在解析告警时阻断签核', isBool: true },
          { key: 'fail_on_expired_waivers', label: '存在已过期豁免时阻断签核', isBool: true },
          { key: 'required_stages', label: '强制必选阶段（留空使用默认 S0–S4）', isStages: true },
        ],
      },
    ];

    const FALLBACK_LAYOUT_LIMITS = [
      { id: 'LAY_PROTECTION_STUB', title: 'ESD 防护器件支路长度', category: 'ESD/端口防护', default_value: 1.0, unit: 'mm', minimum: false },
      { id: 'LAY_PROTECTION_ORDER', title: 'ESD 防护器件端口顺序偏移', category: 'ESD/端口防护', default_value: 0.5, unit: 'mm', minimum: false },
      { id: 'LAY_PROTECTION_RETURN', title: 'ESD 防护器件回流地孔距离', category: 'ESD/端口防护', default_value: 2.0, unit: 'mm', minimum: false },
      { id: 'LAY_DECOUPLING_MISSING', title: '电源引脚最小去耦电容数', category: '去耦电容', default_value: 1, unit: '颗', minimum: true },
      { id: 'LAY_DECOUPLING_OPEN', title: '去耦电容最小连通回路数', category: '去耦电容', default_value: 1, unit: '条', minimum: true },
      { id: 'LAY_DECOUPLING_LENGTH', title: '去耦电容到电源引脚最大走线长', category: '去耦电容', default_value: 10.0, unit: 'mm', minimum: false },
      { id: 'LAY_DECOUPLING_AREA', title: '去耦回路最大面积', category: '去耦电容', default_value: 6.0, unit: 'mm²', minimum: false },
      { id: 'LAY_FEEDBACK_LENGTH', title: '开关电源反馈线最大长度', category: '电源反馈与采样', default_value: 3.0, unit: 'mm', minimum: false },
      { id: 'LAY_FEEDBACK_CLEARANCE', title: '反馈线与噪声节点最小间距', category: '电源反馈与采样', default_value: 0.5, unit: 'mm', minimum: true },
      { id: 'LAY_SHUNT_SHARED', title: '电流采样共享路径最大长度', category: '电源反馈与采样', default_value: 0.2, unit: 'mm', minimum: false },
      { id: 'LAY_THERMAL_VIAS', title: '散热焊盘最小散热过孔数', category: '散热与铜皮', default_value: 1, unit: '个', minimum: true },
      { id: 'LAY_POUR_NECK', title: '铺铜最小颈宽', category: '散热与铜皮', default_value: 0.3, unit: 'mm', minimum: true },
      { id: 'LAY_PAD_SPOKES', title: '热焊盘连接桥最小总宽', category: '散热与铜皮', default_value: 0.6, unit: 'mm', minimum: true },
      { id: 'LAY_SENSITIVE_CLEARANCE', title: '敏感网络最小隔离间距', category: '隔离与安全', default_value: 0.5, unit: 'mm', minimum: true },
      { id: 'LAY_CRYSTAL_VIA', title: '晶振内部允许过孔数上限', category: '隔离与安全', default_value: 0, unit: '个', minimum: false },
      { id: 'LAY_CRYSTAL_NEXT_LAYER_VOID', title: '晶振下一层允许覆铜面积上限', category: '隔离与安全', default_value: 0, unit: 'mm²', minimum: false },
      { id: 'LAY_CRYSTAL_THIN_POUR', title: '晶振内部铺铜最小宽度', category: '隔离与安全', default_value: 0.3, unit: 'mm', minimum: true },
      { id: 'BATTERY_B_MINUS_DIRECT_GND_SHORT', title: '电池 B- 直连 GND 异常上限', category: '隔离与安全', default_value: 0, unit: '处', minimum: false },
      { id: 'EXTERNAL_PORT_MISSING_ESD_PROTECTION', title: '外部端口缺 ESD 防护上限', category: 'ESD/端口防护', default_value: 0, unit: '条', minimum: false },
      { id: 'EXTERNAL_HEADER_UNPROTECTED_POWER', title: '外部排针未保护电源上限', category: 'ESD/端口防护', default_value: 0, unit: '路', minimum: false },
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
          }
          if (typeof spec.title === 'string' && spec.title) cur.title = spec.title;
          if (typeof spec.category === 'string' && spec.category) cur.category = spec.category;
          if (typeof spec.unit === 'string' && spec.unit) cur.unit = spec.unit;
          if (typeof spec.minimum === 'boolean') cur.minimum = spec.minimum;
        } else if (spec.value != null && Number.isFinite(Number(spec.value))) {
          byId.set(id, base.length);
          base.push({
            id,
            title: (typeof spec.title === 'string' && spec.title) || id,
            category: (typeof spec.category === 'string' && spec.category) || 'OTA 规则',
            default_value: Number(spec.value),
            unit: (typeof spec.unit === 'string' && spec.unit) || 'mm',
            minimum: Boolean(spec.minimum),
            enabled: spec.enabled !== false,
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

    function defaultManifestObject() {
      const boardName = (state && state.vcs && state.vcs.boardPath) || (state && state.filename) || 'board.epro2';
      const projName = (state && state.vcs && state.vcs.projectName) || (state && state.projectName) || 'hardware-project';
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
            description: '快速预检与项目规则检查',
            stages: ['integrity', 'bom_netlist', 'semantic_diff', 'constraints'],
            dx_mm: 0.5,
            coupled: false,
            include_return_path: true,
            include_impedance: true,
            write_visual_diff: false,
          },
          'physics-full': {
            name: 'physics-full',
            description: '完整物理、阻抗、回流与项目规则检查',
            stages: ['integrity', 'bom_netlist', 'semantic_diff', 'physics', 'constraints'],
            dx_mm: 0.5,
            coupled: false,
            include_return_path: true,
            include_impedance: true,
            write_visual_diff: true,
          },
          'tapeout-signoff': {
            name: 'tapeout-signoff',
            description: '投板终审（含可选原生 DRC）',
            stages: ['integrity', 'bom_netlist', 'semantic_diff', 'physics', 'constraints', 'native_drc'],
            dx_mm: 0.5,
            coupled: false,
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
        if (!selectedTargetName || !manifestData.targets[selectedTargetName]) {
          selectedTargetName = Object.keys(manifestData.targets)[0] || 'tapeout-signoff';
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

    function getLayoutLimitsPayload() {
      const src = (manifestData && manifestData.layout_limits) ? manifestData.layout_limits : localLayoutLimits;
      const out = {};
      if (!src || typeof src !== 'object') return out;
      for (const [k, v] of Object.entries(src)) {
        if (!v || typeof v !== 'object') continue;
        const entry = {};
        if (v.enabled === false) entry.enabled = false;
        else entry.enabled = true;
        if (v.value != null && v.value !== '' && Number.isFinite(Number(v.value))) {
          entry.value = Number(v.value);
        }
        if (entry.enabled === false || entry.value !== undefined) {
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

    // ---- Power Intent v0.2 helpers ----
    function ensureIntentDraft() {
      if (intentDraft) return intentDraft;
      const src = (state && state.intentData && typeof state.intentData === 'object') ? deepClone(state.intentData) : {};
      intentDraft = {
        schema_version: src.schema_version || '0.2',
        ambient_temp_c: src.ambient_temp_c != null ? Number(src.ambient_temp_c) : 25.0,
        ground_nets: Array.isArray(src.ground_nets) ? src.ground_nets.slice() : ['GND'],
        stackup_preset: src.stackup_preset || '',
        rails: Array.isArray(src.rails) ? src.rails.map((r) => Object.assign({}, r)) : [],
        devices: Array.isArray(src.devices) ? src.devices.map((d) => Object.assign({}, d)) : [],
        regulators: Array.isArray(src.regulators) ? src.regulators.map((rg) => Object.assign({}, rg)) : [],
        loads: Array.isArray(src.loads) ? src.loads.map((ld) => Object.assign({}, ld)) : [],
        series_links: Array.isArray(src.series_links) ? src.series_links.map((sl) => Object.assign({}, sl)) : [],
        c_at_bias: Array.isArray(src.c_at_bias) ? src.c_at_bias.map((c) => Object.assign({}, c)) : [],
        models: src.models && typeof src.models === 'object' ? deepClone(src.models) : {},
        dismissed_items: Array.isArray(src.dismissed_items) ? src.dismissed_items.slice() : [],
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
        payload.intent = ensureIntentDraft();
      }
      if (!state || !state.connected) {
        if (state && intentDraft) {
          state.intentData = deepClone(intentDraft);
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
        state.intentData = deepClone(intentDraft);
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
      return typeof nodeId === 'string' && (nodeId.indexOf('mf_') === 0 || nodeId === 'pi_intent_full');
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
    function renderProjectView(pane) {
      const m = ensureManifestStructure(manifestData);
      manifestData = m;
      const p = m.project;
      const branchesHtml = (p.protected_branches || []).map((br, idx) =>
        '<span class="jlc-mf-chip">' + escapeHtml(br) +
          '<button type="button" class="jlc-mf-chip-del" data-del-pbr="' + idx + '" aria-label="移除">×</button>' +
        '</span>'
      ).join('');

      pane.innerHTML =
        renderStatusHeader('工程与分支保护', '配置项目基础信息、默认板卡、后端类型与受保护分支规则。') +
        '<table class="jlc-rules-table"><tbody>' +
          '<tr><td style="width:160px;">工程名称</td><td><input type="text" class="jlc-mf-input-wide" id="mfProjName" value="' + escapeHtml(p.name || '') + '" /></td></tr>' +
          '<tr><td>默认板卡文件</td><td><input type="text" class="jlc-mf-input-wide" id="mfProjBoard" value="' + escapeHtml(p.board || '') + '" /></td></tr>' +
          '<tr><td>解析后端</td><td><select id="mfProjBackend" class="jlc-rules-unit-select">' +
            ['auto', 'jlc', 'kicad'].map((bk) => '<option value="' + bk + '"' + (p.backend === bk ? ' selected' : '') + '>' + bk + '</option>').join('') +
          '</select></td></tr>' +
          '<tr><td>电源意图配置（可选）</td><td><input type="text" class="jlc-mf-input-wide" id="mfProjIntent" placeholder="留空自动解析项目电源意图" value="' + escapeHtml(p.intent || '') + '" /></td></tr>' +
          '<tr><td>默认分支</td><td><input type="text" class="jlc-mf-input-wide" id="mfProjDefBranch" value="' + escapeHtml(p.default_branch || 'main') + '" /></td></tr>' +
        '</tbody></table>' +
        '<div class="jlc-rules-sec-title">受保护分支（支持通配符，如 release/*）</div>' +
        '<div class="jlc-mf-chips-wrap">' + (branchesHtml || '<span class="jlc-rules-note">暂无受保护分支</span>') + '</div>' +
        '<div class="jlc-rules-form-row" style="margin-top:var(--sp-2);">' +
          '<input type="text" id="mfNewProtectedBranch" class="jlc-rules-name-input" placeholder="如 main 或 release/*" />' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfAddPbr">添加保护分支</button>' +
        '</div>';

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
          renderProjectView(pane);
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
          renderProjectView(pane);
        });
      }
    }

    // ---- View 2: mf_targets ----
    function renderTargetsView(pane) {
      const m = ensureManifestStructure(manifestData);
      manifestData = m;
      const names = Object.keys(m.targets || {});
      if (!selectedTargetName || !m.targets[selectedTargetName]) {
        selectedTargetName = names[0] || 'tapeout-signoff';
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
        renderStatusHeader('签核目标方案', '编辑内置目标或新增、克隆、删除自定义签核目标，并配置各目标包含的阶段与物理求解参数。') +
        '<div class="jlc-mf-pill-bar">' +
          pillsHtml +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfAddTarget">+ 新建目标</button>' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfCloneTarget">克隆当前</button>' +
          (!isBuiltin && names.length > 1
            ? '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfDelTarget">删除目标</button>'
            : '') +
        '</div>' +
        '<table class="jlc-rules-table"><tbody>' +
          '<tr><td style="width:160px;">目标标识</td><td class="mono" data-eds-tech>' + escapeHtml(selectedTargetName) + '</td></tr>' +
          '<tr><td>方案说明</td><td><input type="text" class="jlc-mf-input-wide" id="mfTgtDesc" value="' + escapeHtml(tgt.description || '') + '" /></td></tr>' +
          '<tr><td>执行阶段 (S0–S5)</td><td><div class="jlc-mf-stage-grid">' + stagesHtml + '</div></td></tr>' +
          '<tr><td>物理网格精度 (mm)</td><td><input type="number" step="0.05" min="0.05" class="jlc-rules-cell-input" id="mfTgtDx" value="' + Number(tgt.dx_mm || 0.5).toFixed(2) + '" /></td></tr>' +
          '<tr><td>求解开关</td><td>' +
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

      const addCustomTarget = (baseCfg) => {
        let idx = 1;
        let newName = 'custom-check-' + idx;
        while (manifestData.targets[newName]) {
          idx += 1;
          newName = 'custom-check-' + idx;
        }
        const entered = typeof window.prompt === 'function' ? window.prompt('请输入新目标标识（仅限字母、数字、连字符）：', newName) : newName;
        if (!entered) return;
        const clean = entered.trim().replace(/[^a-zA-Z0-9_-]/g, '-');
        if (!clean || manifestData.targets[clean]) {
          showBanner('目标标识无效或已存在。', 'warn');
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
          // Preserve canonical S0..S5 order
          tgt.stages = ALL_STAGES.map((s) => s.id).filter((id) => cur.indexOf(id) >= 0);
          manifestDirty = true;
        });
      });
    }

    // ---- View 3: mf_constraints ----
    function renderConstraintsView(pane) {
      const m = ensureManifestStructure(manifestData);
      manifestData = m;
      const c = m.constraints;
      const byNetEntries = Object.entries((c.min_trace_width_mm && c.min_trace_width_mm.by_net) || {});
      const viaEntries = Object.entries(c.min_via_count_per_net || {});
      const keepoutOn = c.forbidden_keepout_overlap !== false;
      const padcheckOn = Boolean(m.gates && m.gates.enable_padcheck !== false);
      const dfmOn = Boolean(m.gates && m.gates.enable_dfm_precheck);

      pane.innerHTML =
        renderStatusHeader('S4 几何与 BOM 规则', '配置板框尺寸、板边间距、网络最小线宽、最小过孔数、禁布区重叠及 BOM 必填字段。') +
        '<div style="margin-bottom:var(--sp-2);padding:var(--sp-2) var(--sp-3);border:1px solid var(--border-control);border-left:4px solid var(--accent);border-radius:var(--radius);background:var(--bg-recessed);">' +
          '<div style="display:flex;align-items:center;justify-content:space-between;gap:var(--sp-2);flex-wrap:wrap;">' +
            '<strong style="font-size:var(--fs-body);color:var(--text-primary);">默认基础规则与联动检查</strong>' +
            '<button type="button" class="btn btn-xs" id="btnMfJumpToGates">前往 28 项签核判定线调整开关…</button>' +
          '</div>' +
          '<div class="jlc-rules-note" style="margin-top:var(--sp-1);">即使下方尺寸、净空与线宽均留空（不限），S4 阶段仍会自动执行默认基础几何与焊盘检查，防止禁布区误侵入或焊盘重叠漏检：</div>' +
          '<div class="jlc-mf-chips-wrap" style="margin-top:var(--sp-2);">' +
            '<span class="so-verdict-chip">禁止图元侵入禁布区：' + (keepoutOn ? '默认开启' : '已关闭') + '</span>' +
            '<span class="so-verdict-chip">焊盘与阻焊多边形检查：' + (padcheckOn ? '默认开启' : '已关闭') + '</span>' +
            '<span class="so-verdict-chip">铜皮制造预检：' + (dfmOn ? '已开启' : '默认关闭') + '</span>' +
          '</div>' +
        '</div>' +
        '<div class="jlc-rules-form-row">' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfSyncFromPhys">同步当前物理规则线宽/边距</button>' +
        '</div>' +
        '<table class="jlc-rules-table" style="table-layout:fixed;"><thead><tr><th style="width:60%;">规则项</th><th style="width:26%;">数值 / 开关</th><th style="width:14%;">单位</th></tr></thead><tbody>' +
          '<tr><td style="vertical-align:top;">最大板宽</td><td style="vertical-align:top;"><input type="number" step="1" min="1" class="jlc-rules-cell-input" id="mfCWidth" placeholder="不限" value="' + (c.board_size_max_mm.width != null ? c.board_size_max_mm.width : '') + '" /></td><td class="mono" style="vertical-align:top;">mm</td></tr>' +
          '<tr><td style="vertical-align:top;">最大板高</td><td style="vertical-align:top;"><input type="number" step="1" min="1" class="jlc-rules-cell-input" id="mfCHeight" placeholder="不限" value="' + (c.board_size_max_mm.height != null ? c.board_size_max_mm.height : '') + '" /></td><td class="mono" style="vertical-align:top;">mm</td></tr>' +
          '<tr><td style="vertical-align:top;"><div>板边最小净空</div><div class="jlc-rules-note" style="margin-top:var(--sp-1);">铣刀分板常规 0.20–0.30 mm，V-CUT 建议 ≥ 0.40 mm；压边接插件焊盘自动豁免；留空则不检查</div></td><td style="vertical-align:top;"><input type="number" step="0.05" min="0" class="jlc-rules-cell-input" id="mfCEdge" placeholder="不限" value="' + (c.edge_clearance_mm != null ? c.edge_clearance_mm : '') + '" /></td><td class="mono" style="vertical-align:top;">mm</td></tr>' +
          '<tr><td style="vertical-align:top;"><div>全局最小线宽</div><div class="jlc-rules-note" style="margin-top:var(--sp-1);">留空则不限制全局线宽，仍可由下方按网络规则单独约束</div></td><td style="vertical-align:top;"><input type="number" step="0.02" min="0.05" class="jlc-rules-cell-input" id="mfCTwDef" placeholder="不限" value="' + (c.min_trace_width_mm.default != null ? c.min_trace_width_mm.default : '') + '" /></td><td class="mono" style="vertical-align:top;">mm</td></tr>' +
          '<tr><td style="vertical-align:top;"><div style="display:flex;align-items:center;gap:var(--sp-1);flex-wrap:wrap;"><span>禁止图元侵入禁布区</span><span class="so-verdict-chip">默认基础规则</span></div><div class="jlc-rules-note" style="margin-top:var(--sp-1);">按禁布区勾选的禁铺铜/禁布线/禁过孔属性分别校验重叠面积（mm²）</div></td><td style="vertical-align:top;"><label class="jlc-mf-chk"><input type="checkbox" id="mfCKeepout"' + (keepoutOn ? ' checked' : '') + ' /><span>启用检查</span></label></td><td class="mono" style="vertical-align:top;">开关</td></tr>' +
          '<tr><td style="vertical-align:top;">BOM 必填字段（逗号分隔）</td><td colspan="2" style="vertical-align:top;"><input type="text" class="jlc-mf-input-wide" id="mfCBomFields" placeholder="如参数值、封装或物料编号字段名" value="' + escapeHtml((c.required_bom_fields || []).join(', ')) + '" /></td></tr>' +
          '<tr><td style="vertical-align:top;">禁止不贴片（DNP）的关键网络（逗号分隔）</td><td colspan="2" style="vertical-align:top;"><input type="text" class="jlc-mf-input-wide" id="mfCDnpNets" placeholder="如 3V3, 5V, GND" value="' + escapeHtml((c.disallowed_dnp_nets || []).join(', ')) + '" /></td></tr>' +
        '</tbody></table>' +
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
        '</div>' +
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

      const parseOptNum = (el) => {
        const s = el ? el.value.trim() : '';
        if (!s) return null;
        const v = parseFloat(s);
        return Number.isFinite(v) ? v : null;
      };
      const btnSync = pane.querySelector('#btnMfSyncFromPhys');
      if (btnSync) {
        btnSync.addEventListener('click', () => {
          const r = typeof getActiveDesignRules === 'function' ? getActiveDesignRules() : {};
          if (r.minTraceWidthMm != null) c.min_trace_width_mm.default = Number(r.minTraceWidthMm);
          if (r.boardEdgeClearanceMm != null) c.edge_clearance_mm = Number(r.boardEdgeClearanceMm);
          manifestDirty = true;
          renderConstraintsView(pane);
          showBanner('已从当前物理设计规则同步最小线宽与板边净空。', 'ok');
        });
      }
      const wEl = pane.querySelector('#mfCWidth');
      if (wEl) wEl.addEventListener('change', () => { c.board_size_max_mm.width = parseOptNum(wEl); manifestDirty = true; });
      const hEl = pane.querySelector('#mfCHeight');
      if (hEl) hEl.addEventListener('change', () => { c.board_size_max_mm.height = parseOptNum(hEl); manifestDirty = true; });
      const eEl = pane.querySelector('#mfCEdge');
      if (eEl) eEl.addEventListener('change', () => { c.edge_clearance_mm = parseOptNum(eEl); manifestDirty = true; });
      const twEl = pane.querySelector('#mfCTwDef');
      if (twEl) twEl.addEventListener('change', () => { c.min_trace_width_mm.default = parseOptNum(twEl); manifestDirty = true; });
      const btnJumpGates = pane.querySelector('#btnMfJumpToGates');
      if (btnJumpGates) {
        btnJumpGates.addEventListener('click', () => {
          const tree = document.getElementById('rulesTreePane');
          if (tree) {
            const grpHdr = tree.querySelector('.jlc-tree-group.collapsed [data-rule-group="grp_signoff"]');
            if (grpHdr) grpHdr.click();
            const subHdr = tree.querySelector('.jlc-tree-sub.collapsed [data-rule-sub="sub_mf_rules"]');
            if (subHdr) subHdr.click();
            const gateNode = tree.querySelector('.jlc-tree-item[data-rule-node="mf_gates"]');
            if (gateNode) {
              gateNode.click();
              return;
            }
          }
          renderGatesView(pane);
        });
      }
      const koEl = pane.querySelector('#mfCKeepout');
      if (koEl) {
        koEl.addEventListener('change', () => {
          c.forbidden_keepout_overlap = Boolean(koEl.checked);
          manifestDirty = true;
          renderConstraintsView(pane);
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
          renderConstraintsView(pane);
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
          renderConstraintsView(pane);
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
          renderConstraintsView(pane);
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
          renderConstraintsView(pane);
        });
      }
    }

    // ---- View 4: mf_gates (all 28 GatesConfig thresholds) ----
    function renderGatesView(pane) {
      const m = ensureManifestStructure(manifestData);
      manifestData = m;
      const g = m.gates;

      const groupsHtml = GATE_GROUPS.map((grp, gIdx) => {
        const rows = grp.items.map((item) => {
          const val = g[item.key];
          if (item.isBool) {
            return '<tr><td>' + escapeHtml(item.label) + '</td>' +
              '<td colspan="2"><label class="jlc-mf-chk"><input type="checkbox" data-gate-bool="' + item.key + '"' + (val ? ' checked' : '') + ' /><span>启用</span></label></td></tr>';
          }
          if (item.isStages) {
            const cur = Array.isArray(val) ? val : [];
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
        return '<details class="jlc-mf-group"' + (gIdx < 2 || grp.defaultOpen ? ' open' : '') + '>' +
          '<summary class="jlc-mf-group-sum">' + escapeHtml(grp.title) + ' (' + grp.items.length + ')</summary>' +
          '<table class="jlc-rules-table"><thead><tr><th>检查项（勾选启用）</th><th>阈值</th><th>单位</th></tr></thead><tbody>' + rows + '</tbody></table>' +
        '</details>';
      }).join('');

      pane.innerHTML =
        renderStatusHeader('签核判定线（全量 28 项）', '取消勾选表示该项不启用（null）；修改后保存立即同步至签核流水线与趋势图参考线。') +
        groupsHtml;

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
          g.required_stages = picked.length > 0 ? picked : null;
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
        renderStatusHeader('规则豁免清单', '对已知可控的签核违例登记带理由与到期日的豁免；保存后自动重跑签核并更新阻断结论。') +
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

    // ---- View 6: mf_layout_limits (all 17 LAYOUT_LIMITS) ----
    function renderLayoutLimitsView(pane) {
      const m = ensureManifestStructure(manifestData);
      manifestData = m;
      const overrides = m.layout_limits || {};
      const catalog = Array.isArray(layoutLimitsCatalog) && layoutLimitsCatalog.length > 0
        ? layoutLimitsCatalog
        : getFallbackLayoutLimitsWithOta();

      const rowsHtml = catalog.map((item) => {
        const ov = overrides[item.id] || {};
        const enabled = ov.enabled !== false;
        const val = ov.value != null ? Number(ov.value) : Number(item.default_value);
        const pol = item.minimum ? '建议至少' : '建议不超过';
        const isModified = ov.enabled === false || (ov.value != null && Number(ov.value) !== Number(item.default_value));
        const displayTitle = item.title_zh || item.title || item.id;
        const displayCategory = item.category_zh || item.category || '';
        return '<tr' + (enabled ? '' : ' class="jlc-mf-row-disabled"') + '>' +
          '<td><label class="jlc-mf-chk"><input type="checkbox" data-ll-en="' + escapeHtml(item.id) + '"' + (enabled ? ' checked' : '') + ' />' +
            '<span>' + escapeHtml(displayTitle) + '</span></label>' +
            (displayCategory ? '<div class="jlc-mf-sub-id">' + escapeHtml(displayCategory) + '</div>' : '') + '</td>' +
          '<td>' + escapeHtml(pol) + '</td>' +
          '<td><input type="number" step="0.1" min="0" class="jlc-rules-cell-input" data-ll-val="' + escapeHtml(item.id) + '" value="' + val + '"' + (!enabled ? ' disabled' : '') + ' /></td>' +
          '<td class="mono">' + escapeHtml(item.unit || 'mm') + '</td>' +
          '<td class="mono">' + escapeHtml(String(item.default_value)) + '</td>' +
          '<td>' + (isModified ? '<button type="button" class="btn btn-xs" data-ll-rst="' + escapeHtml(item.id) + '">重置</button>' : '—') + '</td>' +
        '</tr>';
      }).join('');

      pane.innerHTML =
        renderStatusHeader('版图审查触发阈值（全量 17 项）', '调整工程版图审查启发式触发线，或关闭当前板卡不适用的检查项；修改后立即作用于物理预检与硬件签核。') +
        '<table class="jlc-rules-table"><thead><tr><th>检查项（勾选启用）</th><th>判定方向</th><th>当前阈值</th><th>单位</th><th>默认</th><th>操作</th></tr></thead><tbody>' +
          rowsHtml +
        '</tbody></table>';

      pane.querySelectorAll('[data-ll-en]').forEach((cb) => {
        cb.addEventListener('change', () => {
          const id = cb.getAttribute('data-ll-en');
          const cur = Object.assign({}, m.layout_limits[id] || {});
          cur.enabled = Boolean(cb.checked);
          m.layout_limits[id] = cur;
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
          const cur = Object.assign({ enabled: true }, m.layout_limits[id] || {});
          cur.value = v;
          m.layout_limits[id] = cur;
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
    function renderIntentView(pane) {
      const intent = ensureIntentDraft();
      const subTabs = [
        { id: 'rails', label: '电源轨 (' + intent.rails.length + ')' },
        { id: 'devices', label: '器件热阻 2R (' + intent.devices.length + ')' },
        { id: 'regulators', label: '稳压器 (' + intent.regulators.length + ')' },
        { id: 'loads', label: '负载 (' + intent.loads.length + ')' },
        { id: 'series', label: '串联器件 (' + intent.series_links.length + ')' },
        { id: 'caps', label: '偏压电容 (' + intent.c_at_bias.length + ')' },
        { id: 'dismissed', label: '已忽略提示 (' + intent.dismissed_items.length + ')' },
      ];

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
        const subBar = '<div class="jlc-mf-pill-bar">' +
          subTabs.map((t) =>
            '<button type="button" class="jlc-mf-pill' + (intentSubTab === t.id ? ' active' : '') + '" data-pi-tab="' + t.id + '">' + escapeHtml(t.label) + '</button>'
          ).join('') +
        '</div>';

        let tblHtml = '';
        if (intentSubTab === 'rails') {
          tblHtml =
            '<div class="jlc-rules-form-row"><button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnPiAddRail">+ 添加电源轨</button></div>' +
            '<table class="jlc-rules-table jlc-mf-intent-table"><thead><tr><th>网络</th><th>标称电压(V)</th><th>最大压降(mV)</th><th>回流地网</th><th>去耦电容(逗号)</th><th>可选负载(逗号)</th><th>操作</th></tr></thead><tbody>' +
            (intent.rails.length === 0
              ? '<tr><td colspan="7" class="jlc-rules-note">暂无电源轨配置</td></tr>'
              : intent.rails.map((r, i) =>
                  '<tr>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="rails" data-i="' + i + '" data-k="net" value="' + escapeHtml(r.net || '') + '" /></td>' +
                    '<td><input type="number" step="0.1" class="jlc-rules-cell-input" data-pi-arr="rails" data-i="' + i + '" data-k="nominal_v" data-num="1" value="' + (r.nominal_v != null ? r.nominal_v : '') + '" /></td>' +
                    '<td><input type="number" step="1" class="jlc-rules-cell-input" data-pi-arr="rails" data-i="' + i + '" data-k="max_ir_drop_mv" data-num="1" value="' + (r.max_ir_drop_mv != null ? r.max_ir_drop_mv : '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="rails" data-i="' + i + '" data-k="return_gnd_net" value="' + escapeHtml(r.return_gnd_net || '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid" data-pi-arr="rails" data-i="' + i + '" data-k="decoupling_cap_refs" data-csv="1" value="' + escapeHtml((r.decoupling_cap_refs || []).join(', ')) + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid" data-pi-arr="rails" data-i="' + i + '" data-k="optional_load_refs" data-csv="1" value="' + escapeHtml((r.optional_load_refs || []).join(', ')) + '" /></td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="rails" data-i="' + i + '">删</button></td>' +
                  '</tr>'
                ).join('')) +
            '</tbody></table>';
        } else if (intentSubTab === 'devices') {
          tblHtml =
            '<div class="jlc-rules-form-row"><button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnPiAddDev">+ 添加器件热模型</button></div>' +
            '<div class="jlc-mf-scroll-x"><table class="jlc-rules-table"><thead><tr>' +
              '<th>位号</th><th>功耗(W)</th><th>θJA</th><th>θJB</th><th>θJC</th><th>Tjmax(°C)</th><th>封装面积(mm²)</th><th>面别</th><th>散热片θSA</th><th>板传热占比</th><th>散热孔数</th><th>铺铜面积(mm²)</th><th>备注</th><th>操作</th>' +
            '</tr></thead><tbody>' +
            (intent.devices.length === 0
              ? '<tr><td colspan="14" class="jlc-rules-note">暂无器件 2R 热阻配置</td></tr>'
              : intent.devices.map((d, i) =>
                  '<tr>' +
                    '<td><input type="text" class="jlc-mf-cell-sm mono" data-pi-arr="devices" data-i="' + i + '" data-k="refdes" value="' + escapeHtml(d.refdes || '') + '" /></td>' +
                    '<td><input type="number" step="0.05" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="dissipation_w" data-num="1" value="' + (d.dissipation_w != null ? d.dissipation_w : '') + '" /></td>' +
                    '<td><input type="number" step="1" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="theta_ja_c_per_w" data-num="1" value="' + (d.theta_ja_c_per_w != null ? d.theta_ja_c_per_w : '') + '" /></td>' +
                    '<td><input type="number" step="1" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="theta_jb_c_per_w" data-num="1" value="' + (d.theta_jb_c_per_w != null ? d.theta_jb_c_per_w : '') + '" /></td>' +
                    '<td><input type="number" step="1" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="theta_jc_c_per_w" data-num="1" value="' + (d.theta_jc_c_per_w != null ? d.theta_jc_c_per_w : '') + '" /></td>' +
                    '<td><input type="number" step="5" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="t_j_max_c" data-num="1" value="' + (d.t_j_max_c != null ? d.t_j_max_c : '') + '" /></td>' +
                    '<td><input type="number" step="1" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="package_area_mm2" data-num="1" value="' + (d.package_area_mm2 != null ? d.package_area_mm2 : '') + '" /></td>' +
                    '<td><select class="jlc-rules-unit-select" data-pi-arr="devices" data-i="' + i + '" data-k="mounting_side">' +
                      ['top', 'bottom'].map((sd) => '<option value="' + sd + '"' + ((d.mounting_side || 'top') === sd ? ' selected' : '') + '>' + sd + '</option>').join('') +
                    '</select></td>' +
                    '<td><input type="number" step="1" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="heatsink_theta_sa_c_per_w" data-num="1" value="' + (d.heatsink_theta_sa_c_per_w != null ? d.heatsink_theta_sa_c_per_w : '') + '" /></td>' +
                    '<td><input type="number" step="0.05" min="0" max="1" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="board_share_frac" data-num="1" value="' + (d.board_share_frac != null ? d.board_share_frac : '') + '" /></td>' +
                    '<td><input type="number" step="1" min="0" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="thermal_via_count" data-int="1" value="' + (d.thermal_via_count != null ? d.thermal_via_count : '') + '" /></td>' +
                    '<td><input type="number" step="1" min="0" class="jlc-rules-cell-input" data-pi-arr="devices" data-i="' + i + '" data-k="copper_pour_area_mm2" data-num="1" value="' + (d.copper_pour_area_mm2 != null ? d.copper_pour_area_mm2 : '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid" data-pi-arr="devices" data-i="' + i + '" data-k="note" value="' + escapeHtml(d.note || '') + '" /></td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="devices" data-i="' + i + '">删</button></td>' +
                  '</tr>'
                ).join('')) +
            '</tbody></table></div>';
        } else if (intentSubTab === 'regulators') {
          tblHtml =
            '<div class="jlc-rules-form-row"><button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnPiAddReg">+ 添加稳压器</button></div>' +
            '<table class="jlc-rules-table jlc-mf-intent-table"><thead><tr><th>位号</th><th>类型</th><th>输入网络</th><th>输出网络</th><th>输出电压(V)</th><th>最大电流(A)</th><th>效率</th><th>操作</th></tr></thead><tbody>' +
            (intent.regulators.length === 0
              ? '<tr><td colspan="8" class="jlc-rules-note">暂无稳压器配置</td></tr>'
              : intent.regulators.map((rg, i) => {
                  const normKind = (rg.kind === 'buck' || rg.kind === 'boost') ? 'switcher' : (rg.kind || 'switcher');
                  return '<tr>' +
                    '<td><input type="text" class="jlc-mf-cell-sm mono" data-pi-arr="regulators" data-i="' + i + '" data-k="refdes" value="' + escapeHtml(rg.refdes || '') + '" /></td>' +
                    '<td><select class="jlc-rules-unit-select" data-pi-arr="regulators" data-i="' + i + '" data-k="kind">' +
                      REGULATOR_KINDS.map((rk) => '<option value="' + rk.value + '"' + (normKind === rk.value ? ' selected' : '') + '>' + escapeHtml(rk.label) + '</option>').join('') +
                    '</select></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="regulators" data-i="' + i + '" data-k="input_net" value="' + escapeHtml(rg.input_net || '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="regulators" data-i="' + i + '" data-k="output_net" value="' + escapeHtml(rg.output_net || '') + '" /></td>' +
                    '<td><input type="number" step="0.1" class="jlc-rules-cell-input" data-pi-arr="regulators" data-i="' + i + '" data-k="v_out" data-num="1" value="' + (rg.v_out != null ? rg.v_out : '') + '" /></td>' +
                    '<td><input type="number" step="0.1" class="jlc-rules-cell-input" data-pi-arr="regulators" data-i="' + i + '" data-k="i_max_a" data-num="1" value="' + (rg.i_max_a != null ? rg.i_max_a : '') + '" /></td>' +
                    '<td><input type="number" step="0.02" min="0.1" max="1" class="jlc-rules-cell-input" data-pi-arr="regulators" data-i="' + i + '" data-k="efficiency" data-num="1" value="' + (rg.efficiency != null ? rg.efficiency : '') + '" /></td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="regulators" data-i="' + i + '">删</button></td>' +
                  '</tr>';
                }).join('')) +
            '</tbody></table>';
        } else if (intentSubTab === 'loads') {
          tblHtml =
            '<div class="jlc-rules-form-row"><button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnPiAddLoad">+ 添加负载</button></div>' +
            '<table class="jlc-rules-table jlc-mf-intent-table"><thead><tr><th>位号</th><th>网络</th><th>电流(A)</th><th>最低电压(V)</th><th>最高电压(V)</th><th>阶跃电流(A)</th><th>操作</th></tr></thead><tbody>' +
            (intent.loads.length === 0
              ? '<tr><td colspan="7" class="jlc-rules-note">暂无负载配置</td></tr>'
              : intent.loads.map((ld, i) =>
                  '<tr>' +
                    '<td><input type="text" class="jlc-mf-cell-sm mono" data-pi-arr="loads" data-i="' + i + '" data-k="refdes" value="' + escapeHtml(ld.refdes || '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="loads" data-i="' + i + '" data-k="net" value="' + escapeHtml(ld.net || '') + '" /></td>' +
                    '<td><input type="number" step="0.1" class="jlc-rules-cell-input" data-pi-arr="loads" data-i="' + i + '" data-k="current_a" data-num="1" value="' + (ld.current_a != null ? ld.current_a : '') + '" /></td>' +
                    '<td><input type="number" step="0.05" class="jlc-rules-cell-input" data-pi-arr="loads" data-i="' + i + '" data-k="v_min" data-num="1" value="' + (ld.v_min != null ? ld.v_min : '') + '" /></td>' +
                    '<td><input type="number" step="0.05" class="jlc-rules-cell-input" data-pi-arr="loads" data-i="' + i + '" data-k="v_max" data-num="1" value="' + (ld.v_max != null ? ld.v_max : '') + '" /></td>' +
                    '<td><input type="number" step="0.1" class="jlc-rules-cell-input" data-pi-arr="loads" data-i="' + i + '" data-k="load_step_a" data-num="1" value="' + (ld.load_step_a != null ? ld.load_step_a : '') + '" /></td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="loads" data-i="' + i + '">删</button></td>' +
                  '</tr>'
                ).join('')) +
            '</tbody></table>';
        } else if (intentSubTab === 'series') {
          tblHtml =
            '<div class="jlc-rules-form-row"><button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnPiAddSeries">+ 添加串联器件</button></div>' +
            '<table class="jlc-rules-table jlc-mf-intent-table"><thead><tr><th>位号</th><th>网络 A</th><th>网络 B</th><th>串联电阻(mΩ)</th><th>额定电流(A)</th><th>操作</th></tr></thead><tbody>' +
            (intent.series_links.length === 0
              ? '<tr><td colspan="6" class="jlc-rules-note">暂无串联器件（如磁珠、采样电阻、保险丝）</td></tr>'
              : intent.series_links.map((sl, i) =>
                  '<tr>' +
                    '<td><input type="text" class="jlc-mf-cell-sm mono" data-pi-arr="series_links" data-i="' + i + '" data-k="refdes" value="' + escapeHtml(sl.refdes || '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="series_links" data-i="' + i + '" data-k="net_a" value="' + escapeHtml(sl.net_a || '') + '" /></td>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="series_links" data-i="' + i + '" data-k="net_b" value="' + escapeHtml(sl.net_b || '') + '" /></td>' +
                    '<td><input type="number" step="1" class="jlc-rules-cell-input" data-pi-arr="series_links" data-i="' + i + '" data-k="r_mohm" data-num="1" value="' + (sl.r_mohm != null ? sl.r_mohm : '') + '" /></td>' +
                    '<td><input type="number" step="0.1" class="jlc-rules-cell-input" data-pi-arr="series_links" data-i="' + i + '" data-k="i_max_a" data-num="1" value="' + (sl.i_max_a != null ? sl.i_max_a : '') + '" /></td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="series_links" data-i="' + i + '">删</button></td>' +
                  '</tr>'
                ).join('')) +
            '</tbody></table>';
        } else if (intentSubTab === 'caps') {
          tblHtml =
            '<div class="jlc-rules-form-row"><button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnPiAddCap">+ 添加偏压电容</button></div>' +
            '<table class="jlc-rules-table jlc-mf-intent-table"><thead><tr><th>位号/型号</th><th>有效容值(μF)</th><th>ESR(mΩ)</th><th>ESL(nH)</th><th>偏置电压(V)</th><th>操作</th></tr></thead><tbody>' +
            (intent.c_at_bias.length === 0
              ? '<tr><td colspan="6" class="jlc-rules-note">暂无直流偏压有效容值覆盖</td></tr>'
              : intent.c_at_bias.map((c, i) =>
                  '<tr>' +
                    '<td><input type="text" class="jlc-mf-cell-mid mono" data-pi-arr="c_at_bias" data-i="' + i + '" data-k="refdes" value="' + escapeHtml(c.refdes || c.part || '') + '" /></td>' +
                    '<td><input type="number" step="0.1" class="jlc-rules-cell-input" data-pi-arr="c_at_bias" data-i="' + i + '" data-k="c_uf" data-num="1" value="' + (c.c_uf != null ? c.c_uf : '') + '" /></td>' +
                    '<td><input type="number" step="1" class="jlc-rules-cell-input" data-pi-arr="c_at_bias" data-i="' + i + '" data-k="esr_mohm" data-num="1" value="' + (c.esr_mohm != null ? c.esr_mohm : '') + '" /></td>' +
                    '<td><input type="number" step="0.1" class="jlc-rules-cell-input" data-pi-arr="c_at_bias" data-i="' + i + '" data-k="esl_nh" data-num="1" value="' + (c.esl_nh != null ? c.esl_nh : '') + '" /></td>' +
                    '<td><input type="number" step="0.5" class="jlc-rules-cell-input" data-pi-arr="c_at_bias" data-i="' + i + '" data-k="bias_v" data-num="1" value="' + (c.bias_v != null ? c.bias_v : '') + '" /></td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="c_at_bias" data-i="' + i + '">删</button></td>' +
                  '</tr>'
                ).join('')) +
            '</tbody></table>';
        } else {
          tblHtml =
            '<div class="jlc-rules-form-row">' +
              '<input type="text" id="piNewDismiss" class="jlc-rules-name-input" placeholder="就绪检查推断项 ID" />' +
              '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnPiAddDismiss">添加忽略项</button>' +
            '</div>' +
            '<div class="jlc-mf-chips-wrap">' +
              (intent.dismissed_items.length === 0
                ? '<span class="jlc-rules-note">暂无已忽略的就绪推断项</span>'
                : intent.dismissed_items.map((id, i) =>
                    '<span class="jlc-mf-chip mono">' + escapeHtml(String(id)) +
                      '<button type="button" class="jlc-mf-chip-del" data-pi-del-dis="' + i + '">×</button>' +
                    '</span>'
                  ).join('')) +
            '</div>';
        }

        const curPreset = String(intent.stackup_preset || '').trim();
        bodyHtml =
          '<table class="jlc-rules-table"><tbody>' +
            '<tr><td style="width:150px;">环境温度 (°C)</td><td><input type="number" step="1" class="jlc-rules-cell-input" id="piAmbient" value="' + Number(intent.ambient_temp_c || 25) + '" /></td>' +
              '<td style="width:100px;">叠层预设</td><td>' +
                '<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">' +
                  '<input type="search" class="jlc-mf-cell-mid" id="piStackupFilter" placeholder="筛选层数/板厚/型号…" style="width:140px;flex:0 0 140px;" />' +
                  '<select class="jlc-rules-unit-select" id="piStackup" style="flex:1;min-width:180px;">' +
                    '<option value="">默认（跟随当前板卡叠层）</option>' +
                    (curPreset ? '<option value="' + escapeHtml(curPreset) + '" selected>' + escapeHtml(curPreset) + '</option>' : '') +
                  '</select>' +
                '</div>' +
              '</td></tr>' +
            '<tr><td>地网络列表（逗号）</td><td colspan="3"><input type="text" class="jlc-mf-input-wide mono" id="piGndNets" value="' + escapeHtml((intent.ground_nets || []).join(', ')) + '" /></td></tr>' +
          '</tbody></table>' +
          subBar + tblHtml;
      }

      pane.innerHTML =
        '<div class="jlc-mf-head">' +
          '<div><div class="jlc-rules-sec-title" style="margin:0;">电源意图全量配置</div>' +
          '<div class="jlc-rules-note" style="margin-top:2px;">保存时自动写入项目目录或托管工作区，并立即同步至物理分析、签核与设计对比。</div></div>' +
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

      pane.querySelectorAll('[data-pi-tab]').forEach((btn) => {
        btn.addEventListener('click', () => {
          intentSubTab = btn.getAttribute('data-pi-tab') || 'rails';
          renderIntentView(pane);
        });
      });

      const bindAdd = (btnId, arrKey, template) => {
        const btn = pane.querySelector('#' + btnId);
        if (btn) {
          btn.addEventListener('click', () => {
            intent[arrKey].push(deepClone(template));
            intentDirty = true;
            renderIntentView(pane);
          });
        }
      };
      bindAdd('btnPiAddRail', 'rails', { net: '', nominal_v: 3.3, max_ir_drop_mv: 50, return_gnd_net: 'GND', decoupling_cap_refs: [], optional_load_refs: [] });
      bindAdd('btnPiAddDev', 'devices', { refdes: '', dissipation_w: 0.5, theta_ja_c_per_w: 45, mounting_side: 'top' });
      bindAdd('btnPiAddReg', 'regulators', { refdes: '', kind: 'switcher', input_net: '5V', output_net: '3V3', v_out: 3.3, i_max_a: 2.0, efficiency: 0.9 });
      bindAdd('btnPiAddLoad', 'loads', { refdes: '', net: '3V3', current_a: 0.5 });
      bindAdd('btnPiAddSeries', 'series_links', { refdes: '', net_a: '', net_b: '', r_mohm: 10, i_max_a: 2.0 });
      bindAdd('btnPiAddCap', 'c_at_bias', { refdes: '', c_uf: 10, esr_mohm: 5, esl_nh: 0.5, bias_v: 3.3 });

      pane.querySelectorAll('[data-pi-arr]').forEach((el) => {
        el.addEventListener('change', () => {
          const arrKey = el.getAttribute('data-pi-arr');
          const idx = Number(el.getAttribute('data-i'));
          const k = el.getAttribute('data-k');
          const row = intent[arrKey] && intent[arrKey][idx];
          if (!row) return;
          if (el.getAttribute('data-csv') === '1') {
            row[k] = el.value.split(',').map((s) => s.trim()).filter(Boolean);
          } else if (el.getAttribute('data-int') === '1') {
            const v = el.value.trim() === '' ? null : parseInt(el.value, 10);
            row[k] = Number.isFinite(v) ? v : null;
          } else if (el.getAttribute('data-num') === '1') {
            const v = el.value.trim() === '' ? null : parseFloat(el.value);
            row[k] = Number.isFinite(v) ? v : null;
          } else {
            row[k] = el.value.trim();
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

      const btnAddDis = pane.querySelector('#btnPiAddDismiss');
      if (btnAddDis) {
        btnAddDis.addEventListener('click', () => {
          const inp = pane.querySelector('#piNewDismiss');
          const v = inp ? inp.value.trim() : '';
          if (v && intent.dismissed_items.indexOf(v) < 0) {
            intent.dismissed_items.push(v);
            intentDirty = true;
          }
          renderIntentView(pane);
        });
      }
      pane.querySelectorAll('[data-pi-del-dis]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const idx = Number(btn.getAttribute('data-pi-del-dis'));
          intent.dismissed_items.splice(idx, 1);
          intentDirty = true;
          renderIntentView(pane);
        });
      });
    }

    function renderNode(pane, nodeId) {
      if (!pane) return false;
      if (!isManifestNode(nodeId)) return false;
      if (nodeId === 'mf_project') renderProjectView(pane);
      else if (nodeId === 'mf_targets') renderTargetsView(pane);
      else if (nodeId === 'mf_constraints') renderConstraintsView(pane);
      else if (nodeId === 'mf_gates') renderGatesView(pane);
      else if (nodeId === 'mf_waivers') renderWaiversView(pane);
      else if (nodeId === 'mf_layout_limits') renderLayoutLimitsView(pane);
      else if (nodeId === 'mf_yaml') renderYamlView(pane);
      else if (nodeId === 'pi_intent_full') renderIntentView(pane);
      return true;
    }

    return {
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
