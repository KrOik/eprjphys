  // ===== Sign-off Workspace (owned by @signoff) =====
  // Implements EDS §4.4 graded verdicts, StageCards S0-S5, blockers-first findings with
  // blocking-reason labels & deep links to 审查 / 物理, MetricAtom Inspector, PrimaryAction
  // state machine (运行预检 -> 定位首个阻断项 -> 导出预检报告), and secondary menu for CI templates.
  const WsSignoff = (() => {
    const { resolveDeps, resetDeps } = AppStore.createDepsResolver(() => ({
      Router: typeof Router !== 'undefined' ? Router : { register() {}, current() { return ''; }, navigate() {}, updateToolbar() {}, refreshActive() {} },
      EDS: typeof EDS !== 'undefined' ? EDS : {},
      Bus: typeof Bus !== 'undefined' ? Bus : null,
      CHECK_TARGET_LABELS: typeof CHECK_TARGET_LABELS !== 'undefined' ? CHECK_TARGET_LABELS : {},
      vcsRunCiPipeline: typeof vcsRunCiPipeline === 'function' ? vcsRunCiPipeline : () => {},
      selectCiTarget: typeof selectCiTarget === 'function' ? selectCiTarget : () => {},
      showBanner: typeof showBanner === 'function' ? showBanner : () => {},
    }));
    const STAGE_LABELS = {
      'S6:netcheck': '原理图到 PCB 网络一致性',
      'S0:integrity': '完整性校验',
      'S1:bom_netlist': '物料审核',
      'S2:semantic_diff': '版图变更对比',
      'S3:physics': '物理签核',
      'S4:constraints': '项目规则校验',
      'S5:native_drc': '原生 DRC',
    };

    const STAGE_SHORT_TITLES = {
      'S6:netcheck': '网络一致性',
      'S0:integrity': '完整性校验',
      'S1:bom_netlist': '物料审核',
      'S2:semantic_diff': '版图变更对比',
      'S3:physics': '物理签核',
      'S4:constraints': '项目规则校验',
      'S5:native_drc': '原生 DRC',
    };

    function getDynamicTargetOptions(deps) {
      const d = resolveDeps(deps);
      const targetLabels = d.CHECK_TARGET_LABELS || {};
      const seen = new Set();
      const out = [];
      const pushTgt = (val, desc) => {
        if (!val || seen.has(val)) return;
        seen.add(val);
        const lbl = targetLabels[val] || (desc ? (val + ' · ' + desc) : val);
        out.push({ value: val, label: lbl });
      };
      Object.keys(targetLabels).forEach(name => pushTgt(name));
      const mfTargets = d.state && d.state.vcs && d.state.vcs.manifestTargets;
      if (mfTargets && typeof mfTargets === 'object') {
        for (const [k, cfg] of Object.entries(mfTargets)) {
          pushTgt(k, cfg && cfg.description ? String(cfg.description).slice(0, 18) : '');
        }
      }
      return out;
    }

    const PLACEHOLDER_RULE_NAME = '签核检查项';

    const S0_RULE_LABELS = {
      INTEGRITY_PARSE_WARNING: '文件解析告警',
      INTEGRITY_PARSE_ERROR: '文件解析失败',
      INTEGRITY_SOURCE_MUTATED: '只读源文件被修改',
    };

    function findingCode(f) {
      return String((f && (f.rule_id || f.code)) || '').trim();
    }

    function findingRuleName(f) {
      if (!f || typeof f !== 'object') return PLACEHOLDER_RULE_NAME;
      const rid = findingCode(f);
      const rawName = String(f.rule_name || '').trim();
      const rule = rid ? AppStore.getRuleSpec(rid) : null;
      if (rawName && rawName !== PLACEHOLDER_RULE_NAME) return rawName;
      if (rule && rule.name && rule.name !== PLACEHOLDER_RULE_NAME) return rule.name;
      if (rid) {
        if (S0_RULE_LABELS[rid]) return S0_RULE_LABELS[rid];
        if (rid.startsWith('FORMAT_')) return '工程文件格式异常';
        return '自定义检查规则';
      }
      return PLACEHOLDER_RULE_NAME;
    }

    function parseFindingMessageAndLocation(f) {
      const rawMsg = String((f && f.message) || '').trim();
      let summary = rawMsg;
      let fileLoc = String((f && (f.file_loc || f.location || f.file_rel)) || '').trim();
      if (f && f.file_rel && f.line_no != null && !fileLoc.includes(':')) {
        fileLoc = String(f.file_rel) + ':' + String(f.line_no);
      }
      if (!fileLoc && rawMsg) {
        const m = rawMsg.match(/\s*\(([^()\r\n]+?:\d+(?::\d+)?)\)\s*$/);
        if (m) {
          fileLoc = m[1];
          summary = rawMsg.slice(0, m.index).trim();
        }
      }
      return { summary, fileLoc };
    }

    const INTEGRITY_GATES = {
      GATE_MIN_PDN_WORST_Z_MARGIN_DB: {key:'pdn_worst_z_margin_db',label:'阻抗最小裕量',unit:'dB',digits:3,kind:'absolute'},
      GATE_MAX_PDN_TRANSIENT_UNDERSHOOT_MV: {key:'pdn_transient_undershoot_mv',label:'阶跃最大跌落',unit:'mV',digits:3,kind:'absolute'},
      GATE_MIN_SWITCHER_VICTIM_MARGIN_PCT: {key:'switcher_victim_margin_pct',label:'串扰最小裕量',unit:'%',digits:3,kind:'absolute'},
      GATE_MIN_TOLERANCE_STACK_WORST_MARGIN_MV: {key:'tolerance_stack_worst_margin_mv',label:'容差最小裕量',unit:'mV',digits:3,kind:'absolute'},
    };
    function integrityMetrics(metrics, provenance, compact) {
      return Object.values(INTEGRITY_GATES).filter(s=>edsNum(metrics[s.key])!=null)
        .map(s=>EDS.MetricAtom({...s,metricKey:s.key,value:metrics[s.key],provenance,compact}));
    }
    const RULE_METRIC_MAP = {
      ...INTEGRITY_GATES,
      GATE_MAX_IR_DROP_MV: { key: 'worst_ir_drop_mv', label: '正极最大压降', unit: 'mV', digits: 3, kind: 'absolute' },
      GATE_MAX_TEMP_RISE_C: { key: 'worst_temp_rise_c', label: '最大温升 ΔT', unit: 'K', digits: 2, kind: 'delta' },
      PHY_IR_DROP: { key: null, label: '压降占比', unit: '%', digits: 2, kind: 'absolute' },
      PHY_VIA_LOAD: { key: null, label: '过孔负载率', unit: '%', digits: 2, kind: 'absolute' },
      PHY_TEMP_MAX: { key: 'worst_peak_temp_c', label: '最高温度 Tmax', unit: '°C', digits: 1, kind: 'absolute' },
      PHY_CURRENT_DENSITY: { key: 'peak_j_a_per_mm2', label: '峰值电流密度', unit: 'A/mm²', digits: 2, kind: 'absolute' },
      GATE_MAX_IMPEDANCE_VIOLATIONS: { key: 'impedance_violations', label: '阻抗违例', unit: '项', digits: 0, kind: 'absolute' },
      GATE_IR_DROP_REGRESSION_MV: { key: 'worst_ir_drop_mv', label: '压降回归量', unit: 'mV', digits: 2, kind: 'delta' },
      GATE_IR_DROP_REGRESSION_PCT: { key: null, label: '压降回归率', unit: '%', digits: 2, kind: 'delta' },
      GATE_RETURN_SPLIT_INCREASE: { key: 'return_path_delta', label: '跨分割增量', unit: '处', digits: 0, kind: 'delta' },
      GATE_MAX_CRITICAL_ECN: { key: 'critical_ecn', label: '高风险变更', unit: '项', digits: 0, kind: 'absolute' },
      GATE_MAX_HIGH_ECN: { key: 'high_ecn', label: '高风险变更', unit: '项', digits: 0, kind: 'absolute' },
      CONSTRAINT_MIN_TRACE_WIDTH: { key: null, label: '提取线宽', unit: 'mm', digits: 3, kind: 'absolute' },
      CONSTRAINT_EDGE_CLEARANCE: { key: null, label: '提取间距', unit: 'mm', digits: 3, kind: 'absolute' },
      CONSTRAINT_BOARD_SIZE_WIDTH: { key: null, label: '板宽', unit: 'mm', digits: 2, kind: 'absolute' },
      CONSTRAINT_BOARD_SIZE_HEIGHT: { key: null, label: '板高', unit: 'mm', digits: 2, kind: 'absolute' },
      CONSTRAINT_MIN_VIA_COUNT: { key: null, label: '网络过孔数', unit: '个', digits: 0, kind: 'absolute' },
      CONSTRAINT_KEEPOUT_OVERLAP: { key: null, label: '重叠面积', unit: 'mm²', digits: 2, kind: 'absolute' },
    };

    const ui = {
      stageFilter: null, // null = all stages, or stage id e.g. 'S3:physics'
      menuOpen: false,
      lastReportRef: null,
      inspectorView: null,
      inspectorFingerprint: null,
      exportBusy: false,
      collision3dBusy: false,
      collision3dResult: null,
      collision3dError: null,
      collision3dStrict: false,
      collision3dFilter: 'all',
      collision3dCollapsed: false,
      gateResultsCollapsed: false,
      s6DiagCollapsed: false,
      gateSelectedId: null,
    };

    const delegatedPanels = new WeakSet();
    const liveState = {
      /** @type {HTMLElement | null} */
      panel: null,
      mountedLive: false,
      mountedLoading: false,
      /** @type {string | null} */
      boardToken: null,
      /** @type {string | null} */
      target: null,
      /** @type {string | null} */
      stageFilter: null,
      /** @type {any} */
      currentReport: null,
      /** @type {Map<string, any>} */
      byFindingId: new Map(),
      /** @type {Map<string, any>} */
      stageById: new Map(),
      /** @type {Map<string, string>} */
      stageFingerprints: new Map(),
      /** @type {Map<string, Element>} */
      stageNodes: new Map(),
      stageSummaryText: '',
      metricsFingerprint: '',
      filterBarFingerprint: '',
      /** @type {Set<string>} */
      renderedFindingIds: new Set(),
      /** @type {Map<string, Element>} */
      findingNodes: new Map(),
      /** @type {'empty' | 'filtered-empty' | 'list' | null} */
      findingsMode: null,
      /** @type {string | null} */
      selectedFindingId: null,
      /** @type {string | null} */
      selectedStageId: null,
    };

    function resetLivePatchState() {
      liveState.mountedLive = false;
      liveState.mountedLoading = false;
      liveState.boardToken = null;
      liveState.target = null;
      liveState.stageFilter = null;
      liveState.currentReport = null;
      liveState.byFindingId = new Map();
      liveState.stageById = new Map();
      liveState.stageFingerprints = new Map();
      liveState.stageNodes = new Map();
      liveState.stageSummaryText = '';
      liveState.metricsFingerprint = '';
      liveState.filterBarFingerprint = '';
      liveState.renderedFindingIds = new Set();
      liveState.findingNodes = new Map();
      liveState.findingsMode = null;
      liveState.selectedFindingId = null;
      liveState.selectedStageId = null;
      ui.inspectorFingerprint = null;
    }

    function extractFindingRefdesList(f) {
      if (!f || typeof f !== 'object') return [];
      const out = [];
      const pushRef = (v) => {
        if (v == null) return;
        if (Array.isArray(v)) {
          v.forEach(pushRef);
          return;
        }
        String(v)
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean)
          .forEach((s) => {
            if (!out.includes(s)) out.push(s);
          });
      };
      pushRef(f.refs);
      pushRef(f.refdes_list);
      pushRef(f.refdes_pair);
      pushRef(f.components);
      pushRef(f.refdes_a);
      pushRef(f.refdes_b);
      pushRef(f.refdes);
      return out;
    }

    function extractFindingNetList(f) {
      if (!f || typeof f !== 'object') return [];
      const out = [];
      const pushNet = (v) => {
        if (v == null) return;
        if (Array.isArray(v)) {
          v.forEach(pushNet);
          return;
        }
        String(v)
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean)
          .forEach((s) => {
            if (!out.includes(s)) out.push(s);
          });
      };
      pushNet(f.nets);
      pushNet(f.net_list);
      pushNet(f.net);
      if (f.metrics && typeof f.metrics === 'object') {
        pushNet(f.metrics.nets);
        pushNet(f.metrics.net);
      }
      return out;
    }

    function extractFindingBboxMm(f) {
      if (!f || typeof f !== 'object') return null;
      const m = f.metrics && typeof f.metrics === 'object' ? f.metrics : null;
      let cand = null;
      if (Array.isArray(f.overlap_bbox_mm) && f.overlap_bbox_mm.length === 4) cand = f.overlap_bbox_mm;
      else if (Array.isArray(f.keepout_bbox_mm) && f.keepout_bbox_mm.length === 4) cand = f.keepout_bbox_mm;
      else if (Array.isArray(f.bbox_mm) && f.bbox_mm.length === 4) cand = f.bbox_mm;
      else if (m && Array.isArray(m.bbox_mm) && m.bbox_mm.length === 4) cand = m.bbox_mm;
      else if (m && Array.isArray(m.overlap_aabb_min) && m.overlap_aabb_min.length >= 2 && Array.isArray(m.overlap_aabb_max) && m.overlap_aabb_max.length >= 2) {
        cand = [m.overlap_aabb_min[0], m.overlap_aabb_min[1], m.overlap_aabb_max[0], m.overlap_aabb_max[1]];
      } else if (m && Array.isArray(m.component_aabb_xy) && m.component_aabb_xy.length === 4) {
        cand = m.component_aabb_xy;
      }
      if (!cand) return null;
      const nums = cand.map((v) => edsNum(v));
      return nums.every((n) => n != null) ? nums : null;
    }

    function extractFindingCoordsMm(f) {
      if (!f || typeof f !== 'object') return null;
      if (edsNum(f.x_mm) != null && edsNum(f.y_mm) != null) {
        return [Number(f.x_mm), Number(f.y_mm)];
      }
      const m = f.metrics && typeof f.metrics === 'object' ? f.metrics : null;
      const candidates = [
        f.at_mm,
        f.location_mm,
        f.center_mm,
        m && m.at_mm,
        m && m.location_mm,
      ];
      for (let i = 0; i < candidates.length; i += 1) {
        const arr = candidates[i];
        if (Array.isArray(arr) && arr.length >= 2 && edsNum(arr[0]) != null && edsNum(arr[1]) != null) {
          return [Number(arr[0]), Number(arr[1])];
        }
      }
      const bbox = extractFindingBboxMm(f);
      if (bbox) {
        return [0.5 * (bbox[0] + bbox[2]), 0.5 * (bbox[1] + bbox[3])];
      }
      return null;
    }

    function canCrossProbeFinding(f) {
      if (!f || typeof f !== 'object') return false;
      const m = f.metrics && typeof f.metrics === 'object' ? f.metrics : null;
      const refs = extractFindingRefdesList(f);
      const coords = extractFindingCoordsMm(f);
      const bbox = extractFindingBboxMm(f);
      if ((f.location_scope === 'board_global' || (m && m.location_scope === 'board_global')) && !coords && !bbox && refs.length === 0) {
        return false;
      }
      return refs.length > 0 || coords != null || bbox != null;
    }

    function buildFindingLocateLabel(f, refs) {
      const ruleName = findingRuleName(f);
      if (f && f.subject_zh && f.target_zh) {
        return String(f.subject_zh) + ' → ' + String(f.target_zh);
      }
      if (f && f.subject_zh) {
        return ruleName + ' · ' + String(f.subject_zh);
      }
      const m = f && f.metrics && typeof f.metrics === 'object' ? f.metrics : null;
      if (m && m.subject_zh) {
        return ruleName + ' · ' + String(m.subject_zh);
      }
      if (m && m.object_id) {
        return ruleName + ' · ' + String(m.object_id);
      }
      return ruleName + (refs.length > 0 ? (' · ' + refs.join(' ↔ ')) : '');
    }

    function locateSignoffFindingInEda(f) {
      if (!f || typeof locateTarget !== 'function') return;
      const refs = extractFindingRefdesList(f);
      const nets = extractFindingNetList(f);
      const primaryNet = f.net || nets[0] || '';
      const coords = extractFindingCoordsMm(f);
      const bboxMm = extractFindingBboxMm(f);
      const locateLabel = buildFindingLocateLabel(f, refs);
      const normPayload = Object.assign({}, f, {
        x_mm: coords ? coords[0] : null,
        y_mm: coords ? coords[1] : null,
        bbox_mm: bboxMm || undefined,
        net: primaryNet,
        refdes: refs[0] || null,
        refdes_list: refs,
      });
      let xMm = coords ? coords[0] : null;
      let yMm = coords ? coords[1] : null;
      let zoomBoxMil = null;
      let focusSpanMm = 12.0;
      if (typeof InspectableItems !== 'undefined' && InspectableItems) {
        const entity = InspectableItems.from('signoff_finding', normPayload, {
          xMm,
          yMm,
          bboxMm,
          net: primaryNet,
          netList: nets.length ? nets : undefined,
          label: locateLabel,
          refdesList: refs,
          refdes: refs[0] || null,
        });
        xMm = entity.xMm;
        yMm = entity.yMm;
        zoomBoxMil = entity.zoomBoxMil;
        focusSpanMm = entity.focusSpanMm;
      } else if (bboxMm) {
        const spanW = Math.max(Math.abs(bboxMm[2] - bboxMm[0]), 0.5);
        const spanH = Math.max(Math.abs(bboxMm[3] - bboxMm[1]), 0.5);
        const padMm = Math.max(1.5, Math.min(Math.max(spanW, spanH) * 0.6, 4.0));
        focusSpanMm = Math.max(6.0, Math.min(Math.max(spanW, spanH) + padMm * 2.0, 24.0));
        const milPerMm = UnitUtils.MIL_PER_MM;
        zoomBoxMil = [
          (bboxMm[0] - padMm) * milPerMm,
          (bboxMm[2] + padMm) * milPerMm,
          (bboxMm[1] - padMm) * milPerMm,
          (bboxMm[3] + padMm) * milPerMm,
        ];
      }
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
        EpTelemetry.track('signoff.finding_locate', {
          ws: 'signoff',
          has_coords: xMm != null && yMm != null,
          comp_count: refs.length,
        }, { status: 'ok' });
      }
      locateTarget(
        {
          id: f._fid || f.code || f.rule_id || 'signoff_finding',
          _fid: f._fid,
          net: primaryNet,
          layer: f.layer || null,
          x_mm: xMm,
          y_mm: yMm,
          bbox_mm: bboxMm,
          zoom_box_mil: zoomBoxMil,
          refdes: refs[0] || null,
          refdes_list: refs,
          headline: locateLabel,
        },
        {
          kind: 'signoff_finding',
          hasInternalCanvas: false,
          mode: 'eda',
          xMm,
          yMm,
          bboxMm,
          net: primaryNet,
          netList: nets.length ? nets : undefined,
          refdes: refs[0] || null,
          refdesList: refs,
          label: locateLabel,
          zoomBoxMil,
          focusSpanMm,
        }
      );
    }

    // Standalone geometry checks (DFM / Padcheck), 3D collision, and S6 / CI templates
    // are decomposed into WsSignoffDfm, WsSignoff3d, and WsSignoffS6.
    let cachedDfmMod = null;
    let cachedC3dMod = null;
    let cachedS6Mod = null;

    function resolveSignoffSubmodule(globalRef, globalName, relPath) {
      if (globalRef) return globalRef;
      if (typeof globalThis !== 'undefined' && globalThis[globalName]) return globalThis[globalName];
      if (typeof require === 'function') {
        for (const p of ['./' + relPath, './jlc-extension/iframe/src/js/' + relPath]) {
          try {
            const loadModule = require;
            const mod = loadModule(p);
            if (mod && typeof mod === 'object' && Object.keys(mod).length > 0) return mod;
            if (typeof globalThis !== 'undefined' && globalThis[globalName]) return globalThis[globalName];
          } catch (_e) { /* ignore */ }
        }
      }
      return null;
    }

    function dfmMod() {
      if (typeof WsSignoffDfm !== 'undefined' && WsSignoffDfm) return WsSignoffDfm;
      if (!cachedDfmMod) cachedDfmMod = resolveSignoffSubmodule(null, 'WsSignoffDfm', 'ws_signoff_dfm.js');
      return cachedDfmMod;
    }

    function c3dMod() {
      if (typeof WsSignoff3d !== 'undefined' && WsSignoff3d) return WsSignoff3d;
      if (!cachedC3dMod) cachedC3dMod = resolveSignoffSubmodule(null, 'WsSignoff3d', 'ws_signoff_3d.js');
      return cachedC3dMod;
    }

    function s6Mod() {
      if (typeof WsSignoffS6 !== 'undefined' && WsSignoffS6) return WsSignoffS6;
      if (!cachedS6Mod) cachedS6Mod = resolveSignoffSubmodule(null, 'WsSignoffS6', 'ws_signoff_s6.js');
      return cachedS6Mod;
    }

    function buildSubmoduleDeps() {
      return {
        state,
        ui,
        AppStore,
        EDS,
        Router,
        escapeHtml,
        edsNum,
        ProgressiveRunner: typeof ProgressiveRunner !== 'undefined' ? ProgressiveRunner : null,
        WorkspaceLayout: typeof WorkspaceLayout !== 'undefined' ? WorkspaceLayout : null,
        EpTelemetry: typeof EpTelemetry !== 'undefined' ? EpTelemetry : null,
        bridgeRequest: typeof bridgeRequest === 'function' ? bridgeRequest : null,
        showBanner: typeof showBanner === 'function' ? showBanner : () => {},
        showErrorBanner: typeof showErrorBanner === 'function' ? showErrorBanner : () => {},
        normalizeError: typeof normalizeError === 'function' ? normalizeError : null,
        formatLayerDisplay: typeof formatLayerDisplay === 'function' ? formatLayerDisplay : String,
        stripStandardCitations: typeof stripStandardCitations === 'function' ? stripStandardCitations : null,
        hasEda: typeof hasEda === 'function' ? hasEda : () => false,
        collectHost3DMeshForCollision: typeof collectHost3DMeshForCollision === 'function' ? collectHost3DMeshForCollision : null,
        harvestHostProjectSchematicForSignoff: typeof harvestHostProjectSchematicForSignoff === 'function' ? harvestHostProjectSchematicForSignoff : null,
        vcsRunCiPipeline: typeof vcsRunCiPipeline === 'function' ? vcsRunCiPipeline : null,
        copyTextToClipboard: typeof copyTextToClipboard === 'function' ? copyTextToClipboard : null,
        downloadTextBlob: typeof downloadTextBlob === 'function' ? downloadTextBlob : null,
        extractFindingRefdesList,
        extractFindingNetList,
        extractFindingCoordsMm,
        extractFindingBboxMm,
        canCrossProbeFinding,
        buildFindingLocateLabel,
        locateSignoffFindingInEda,
        sanitizeSignoffCopy,
      };
    }

    function renderGeometryGates() {
      const mod = dfmMod();
      return mod && typeof mod.renderGeometryGates === 'function'
        ? mod.renderGeometryGates(buildSubmoduleDeps())
        : '';
    }

    function bindGeometryGates(panel) {
      const mod = dfmMod();
      if (mod && typeof mod.bindGeometryGates === 'function') {
        mod.bindGeometryGates(panel, buildSubmoduleDeps());
      }
    }

    function runCollision3DCheck(opts) {
      const mod = c3dMod();
      if (mod && typeof mod.runCollision3DCheck === 'function') {
        return mod.runCollision3DCheck(buildSubmoduleDeps(), opts);
      }
      return undefined;
    }

    function renderCollision3DSection() {
      const mod = c3dMod();
      return mod && typeof mod.renderCollision3DSection === 'function'
        ? mod.renderCollision3DSection(buildSubmoduleDeps())
        : '';
    }

    function bindCollision3DEvents(panel) {
      bindGeometryGates(panel);
      const mod = c3dMod();
      if (mod && typeof mod.bindCollision3DEvents === 'function') {
        mod.bindCollision3DEvents(panel, buildSubmoduleDeps());
      }
    }

    function findSkippedS6Stage(report) {
      const mod = s6Mod();
      return mod && typeof mod.findSkippedS6Stage === 'function'
        ? mod.findSkippedS6Stage(report)
        : null;
    }

    function formatBlockingPolicyZh(policy) {
      const mod = s6Mod();
      if (mod && typeof mod.formatBlockingPolicyZh === 'function') {
        return mod.formatBlockingPolicyZh(policy, buildSubmoduleDeps());
      }
      const lower = String(policy || '').trim().toLowerCase().replace(/\s+/g, '');
      if (lower === 'severity>=warning' || lower === 'severity>=warn' || lower === 'strict') {
        return '警告与严重错误均阻断';
      }
      if (lower === 'none' || lower === 'advisory') return '仅提示不阻断';
      return '仅严重错误阻断';
    }

    function extractS6DiagnosticInfo(stage, report) {
      const mod = s6Mod();
      if (mod && typeof mod.extractS6DiagnosticInfo === 'function') {
        return mod.extractS6DiagnosticInfo(stage, report, buildSubmoduleDeps());
      }
      return { rawDiag: null, primaryReason: '', extraReasons: [], chips: [], techEntries: [] };
    }

    function rerunS6WithSchematicRefresh(report) {
      const mod = s6Mod();
      if (mod && typeof mod.rerunS6WithSchematicRefresh === 'function') {
        return mod.rerunS6WithSchematicRefresh(report, buildSubmoduleDeps());
      }
      return undefined;
    }

    function renderS6SkippedDiagnosticCard(s6Stage, report, compact) {
      const mod = s6Mod();
      return mod && typeof mod.renderS6SkippedDiagnosticCard === 'function'
        ? mod.renderS6SkippedDiagnosticCard(s6Stage, report, compact, buildSubmoduleDeps())
        : '';
    }

    function renderTemplatesDrawer() {
      const mod = s6Mod();
      return mod && typeof mod.renderTemplatesDrawer === 'function'
        ? mod.renderTemplatesDrawer(buildSubmoduleDeps())
        : '';
    }

    function bindTemplateDrawerEvents(panel) {
      const mod = s6Mod();
      if (mod && typeof mod.bindTemplateDrawerEvents === 'function') {
        mod.bindTemplateDrawerEvents(panel, buildSubmoduleDeps());
      }
    }

    function stageDisplayName(stageOrId) {
      if (!stageOrId) return '未知阶段';
      if (typeof stageOrId === 'string') {
        return STAGE_SHORT_TITLES[stageOrId] || stageOrId;
      }
      const id = String(stageOrId.id || stageOrId.stage_id || '');
      return STAGE_SHORT_TITLES[id] || stageOrId.label_zh || stageOrId.name || id || '阶段';
    }

    function stageCardName(stage) {
      const id = String((stage && (stage.id || stage.stage_id)) || '');
      return STAGE_LABELS[id] || (stage && (stage.label_zh || stage.name)) || id || '阶段';
    }

    function stageShortCode(stageOrId) {
      const raw = typeof stageOrId === 'string'
        ? stageOrId
        : String((stageOrId && (stageOrId.id || stageOrId.stage_id || stageOrId.name)) || '');
      const idx = raw.indexOf(':');
      return idx > 0 ? raw.slice(0, idx) : raw;
    }

    function deriveSignoffInfo(report) {
      if (!report || typeof report !== 'object') return null;
      const stages = Array.isArray(report.stages) ? report.stages : [];
      const active = Array.isArray(report.findings) ? report.findings : [];
      const waived = Array.isArray(report.waived_findings) ? report.waived_findings : [];
      const raw = report.signoff && typeof report.signoff === 'object' ? report.signoff : null;

      const executedStages = stages.filter((s) =>
        s && (s.executed !== undefined ? Boolean(s.executed) : String(s.status || '').toLowerCase() !== 'skipped')
      );
      const optSkipped = raw && Array.isArray(raw.optional_skipped)
        ? raw.optional_skipped
        : stages
            .filter((s) => s && s.required === false && (s.executed === false || String(s.status || '').toLowerCase() === 'skipped'))
            .map((s) => s.id || s.name);
      const reqSkipped = raw && Array.isArray(raw.required_skipped)
        ? raw.required_skipped
        : stages
            .filter((s) => s && s.required !== false && (s.executed === false || String(s.status || '').toLowerCase() === 'skipped'))
            .map((s) => s.id || s.name);

      const blockers = active.filter((f) => isFindingBlocking(f));
      let level = raw && raw.level ? String(raw.level).toLowerCase() : null;
      if (!level) {
        const st = String(report.status || '').toLowerCase();
        if (st === 'error' || report.source_integrity_verified === false) level = 'error';
        else if (st === 'fail' || blockers.length > 0 || reqSkipped.length > 0) level = 'fail';
        else if (waived.length > 0) level = 'waived';
        else if (st === 'warn' || active.length > 0) level = 'warn';
        else if (optSkipped.length > 0) level = 'conditional';
        else level = 'full';
      }

      return {
        level,
        stagesExecuted: raw && raw.stages_executed != null ? Number(raw.stages_executed) : executedStages.length,
        stagesTotal: raw && raw.stages_total != null ? Number(raw.stages_total) : stages.length,
        optionalSkipped: optSkipped,
        requiredSkipped: reqSkipped,
        waivedCount: Array.isArray(report.waived_findings) ? waived.length : Number(raw?.waived_count || 0),
        blockingCount: Array.isArray(report.findings) ? blockers.length : Number(raw?.blocking_count || 0),
        blockingPolicy: (raw && raw.blocking_policy) || 'severity>=error',
        requireFullSignoff: Boolean(raw && raw.require_full_signoff),
      };
    }

    function isFindingBlocking(f) {
      if (!f || f._waived) return false;
      if (f.blocks_signoff !== undefined && f.blocks_signoff !== null) return Boolean(f.blocks_signoff);
      const sev = String(f.severity || '').toLowerCase();
      return sev === 'error' || sev === 'critical';
    }

    function describeBlockingReason(f) {
      const reason = String((f && f.blocking_reason) || '').toLowerCase();
      if (f && (f._waived || reason === 'waived')) {
        const exp = f.waived_by && f.waived_by.expires_on ? (' · 到期 ' + f.waived_by.expires_on) : '';
        return '已豁免' + exp;
      }
      const rawSev = String((f && f.severity) || '').toLowerCase();
      if (rawSev === 'pass' || rawSev === 'ok' || (f && f.severity_text === '通过')) {
        return '通过';
      }
      if (isFindingBlocking(f) || reason === 'severity_error') {
        return '严重';
      }
      return (f && f.severity_text) || (rawSev === 'info' || rawSev === 'note' ? '提示' : '警告');
    }

    function completedSignoffReport() {
      const { ciReport, ciBinding, ciTarget } = state.vcs;
      const target = ciReport?.target || ciBinding?.target;
      return target && ciTarget && target !== ciTarget ? null : ciReport;
    }

    function currentSignoffReport() {
      if (!state.vcs.ciBusy) return completedSignoffReport();
      const p = state.vcs.ciProgress;
      if (!p || !Array.isArray(p.partial_stages) || !p.partial_stages.length) return null;
      // Never blend data or a verdict from a previous run into a live report.
      return {
        _live: true,
        target: state.vcs.ciTarget,
        stages: p.partial_stages,
        findings: p.partial_findings || [],
        waived_findings: p.partial_waived_findings || [],
        metrics: p.partial_metrics || {},
      };
    }

    function collectFindings(report) {
      if (!report) return { all: [], blockers: [], nonBlockers: [], waived: [] };
      const active = Array.isArray(report.findings) ? report.findings : [];
      const waivedRaw = Array.isArray(report.waived_findings) ? report.waived_findings : [];
      // A newly arriving blocker can precede any warning. The final report
      // returns to rule order; neither transition should move the selection.
      const occurrences = new Map();
      const tag = (f, waived) => {
        const group = waived ? 'wav' : (isFindingBlocking(f) ? 'blk' : 'act');
        const key = [group, f.stage, f.rule_id, f.net, f.refdes].map((s) => encodeURIComponent(s || '')).join('/');
        const n = occurrences.get(key) || 0;
        occurrences.set(key, n + 1);
        return Object.assign({}, f, { _fid: key + '/' + n, _waived: waived });
      };
      const taggedActive = active.map((f) => tag(f, false));
      const taggedWaived = waivedRaw.map((f) => tag(f, true));
      const activeByStage = new Map();
      for (const finding of taggedActive) {
        const id = String(finding.stage || '');
        activeByStage.set(id, (activeByStage.get(id) || 0) + 1);
      }
      const blockers = taggedActive.filter((f) => isFindingBlocking(f));
      const nonBlockers = taggedActive.filter((f) => !isFindingBlocking(f));
      return {
        all: blockers.concat(nonBlockers),
        activeByStage,
        blockers,
        nonBlockers,
        waived: taggedWaived,
      };
    }

    function isPhysicsFinding(f) {
      if (!f) return false;
      const st = String(f.stage || '').toLowerCase();
      const rid = String(f.rule_id || '').toUpperCase();
      return st.includes('physics') || st.startsWith('s3') || rid.startsWith('PHY_');
    }

    function getFindingDeepLink(f) {
      if (isPhysicsFinding(f)) {
        const rid = String((f && f.rule_id) || '').toUpperCase();
        let tab = 'overview';
        if (rid.includes('IMPEDANCE')) tab = 'impedance';
        else if (rid.includes('RETURN') || rid.includes('SPLIT')) tab = 'splits';
        else if (rid.includes('VIA')) tab = 'vias';
        return {
          ws: 'physics',
          label: '在物理空间查看',
          opts: {
            tab,
            net: f.net || undefined,
            select: {
              kind: 'signoff_finding',
              id: f._fid || f.rule_id,
              item: f,
              label: findingRuleName(f) + (f.net ? (' · ' + f.net) : ''),
            },
          },
        };
      }
      const objKey = f.refdes || f.net || f.rule_id || f._fid;
      return {
        ws: 'review',
        label: '在审查空间定位',
        opts: {
          select: {
            kind: 'finding',
            id: String(objKey || ''),
            item: f,
            label: f.subject_zh || f.refdes || f.net || findingRuleName(f),
            refdes: f.refdes || null,
            net: f.net || null,
            layer: f.layer || null,
            x_mm: f.x_mm,
            y_mm: f.y_mm,
            bbox_mm: extractFindingBboxMm(f),
          },
        },
      };
    }

    function navigateToFinding(f) {
      if (!f) return;
      const link = getFindingDeepLink(f);
      Router.navigate(link.ws, link.opts);
    }

    function buildCiProvenance(report, ctx) {
      const prov = (report && report.provenance && typeof report.provenance === 'object')
        ? Object.assign({}, report.provenance)
        : {};
      if (!prov.scope) prov.scope = 'board';
      const railCnt = report && report.metrics && edsNum(report.metrics.rails_scanned);
      if (prov.scope === 'board' && railCnt != null && railCnt > 0 && !prov.railCount) {
        prov.railCount = railCnt;
      }
      if (!prov.revision) {
        prov.revision = {
          kind: ctx.revision.sha ? 'commit' : 'working',
          sha: ctx.revision.sha || null,
          dirty: ctx.revision.dirty,
        };
      }
      if (!prov.conditions && report && report.conditions) {
        prov.conditions = report.conditions;
      }
      if (!prov.source) prov.source = 'solved';
      if (state.boardDirty) prov.stale = '画布已变更，当前显示上次签核结果';
      return prov;
    }

    function inferMetricSpecForFinding(f) {
      const rid = String((f && (f.rule_id || f.rule_code)) || '').toUpperCase();
      if (rid === 'PHY_TEMP' && f.unit === 'K') return RULE_METRIC_MAP.GATE_MAX_TEMP_RISE_C;
      const canonical = AppStore.getRuleSpec(rid)?.code || rid;
      if (RULE_METRIC_MAP[canonical]) return RULE_METRIC_MAP[canonical];
      if (RULE_METRIC_MAP[rid]) return RULE_METRIC_MAP[rid];
      if (f && f.unit) {
        const u = String(f.unit);
        return { key: null, label: '当前值', unit: u, digits: u === '个' ? 0 : 2, kind: 'absolute' };
      }
      const msg = String((f && f.message) || '');
      if (/\bmV\b/.test(msg)) return { key: 'worst_ir_drop_mv', label: '仿真值', unit: 'mV', digits: 2, kind: 'absolute' };
      if (/°C/.test(msg)) return { key: 'worst_peak_temp_c', label: '仿真温度 Tmax', unit: '°C', digits: 1, kind: 'absolute' };
      if (/\bK\b/.test(msg)) return { key: 'worst_temp_rise_c', label: '仿真温升 ΔT', unit: 'K', digits: 2, kind: 'delta' };
      if (/\bmm\b/.test(msg)) return { key: null, label: '提取值', unit: 'mm', digits: 3, kind: 'absolute' };
      return { key: null, label: '估算值', unit: '', digits: 2, kind: 'absolute' };
    }

    function formatMs(ms) {
      const n = edsNum(ms);
      if (n == null) return '—';
      if (n >= 1000) return (n / 1000).toFixed(2) + ' s';
      return Math.round(n) + ' ms';
    }

    const SIGNOFF_EXPORT_GUARD_KEY = 'signoff.export';

    async function runSignoffExport(task, errorPrefix) {
      if (ui.exportBusy) return;
      const onBusyChange = (busy) => {
        ui.exportBusy = busy;
        Router.updateToolbar();
      };
      const onError = (err) => {
        if (typeof showErrorBanner === 'function') {
          showErrorBanner(err, errorPrefix || '导出签核产物失败');
        } else if (typeof showBanner === 'function') {
          showBanner((errorPrefix || '导出签核产物失败') + '：' + (err && err.message ? err.message : String(err)), 'err');
        }
      };
      if (typeof EDS !== 'undefined' && EDS && typeof EDS.runAsyncAction === 'function') {
        await EDS.runAsyncAction(SIGNOFF_EXPORT_GUARD_KEY, task, {
          onBusyChange,
          onError,
        });
        return;
      }
      onBusyChange(true);
      try {
        await task();
      } catch (err) {
        onError(err);
      } finally {
        onBusyChange(false);
      }
    }

    async function exportSignoffReport() {
      return runSignoffExport(async () => {
        if (!await confirmSignoffExport()) return;
        const rep = completedSignoffReport();
        if (!rep) {
          showBanner('尚无可导出的预检报告，请先运行预检。', 'warn');
          return;
        }
        const em = state.vcs.ciEmitters || {};
        const boardBase = vcsNormalizeBase(rep.board || state.vcs.boardPath || 'board').replace(/\.[^.]+$/, '') || 'board';
        const target = rep.target || state.vcs.ciTarget || 'signoff';
        if (em.pr_comment_md) {
          downloadTextBlob(em.pr_comment_md, 'eprjphys-signoff-' + boardBase + '-' + target + '.md', 'text/markdown;charset=utf-8');
          showBanner('已导出预检报告（Markdown 汇总）。', 'ok');
        } else {
          downloadTextBlob(JSON.stringify(rep, null, 2), 'eprjphys-signoff-' + boardBase + '-' + target + '.json', 'application/json;charset=utf-8');
          showBanner('已导出预检报告（JSON）。', 'ok');
        }
      }, '导出预检报告失败');
    }

    function focusFirstBlocker(panel) {
      const rep = completedSignoffReport();
      const groups = collectFindings(rep);
      const first = groups.blockers[0] || groups.all[0];
      if (!first) return;
      ui.stageFilter = null;
      AppStore.select({
        ws: 'signoff',
        kind: 'finding',
        id: first._fid,
        item: first,
        label: findingRuleName(first),
      });
      Router.refreshActive();
      const targetPanel = panel || $('wsPanelSignoff');
      if (targetPanel) {
        const el = targetPanel.querySelector('.so-finding-row[data-fid="' + first._fid + '"]');
        if (el && typeof el.scrollIntoView === 'function') {
          el.scrollIntoView({ block: 'center', behavior: 'smooth' });
        }
      }
    }

    function safeCheckDisplayText(text) {
      return typeof checkDisplayText === 'function' ? checkDisplayText(text) : String(text == null ? '' : text);
    }

    function sanitizeSignoffCopy(text) {
      return safeCheckDisplayText(text)
        .replace(/约束即代码/g, '项目规则校验') // eds-allow: copy
        .replace(/台账/g, '记录') // eds-allow: copy
        .replace(/门禁/g, '规则检查') // eds-allow: copy
        .replace(/高危/g, '高风险'); // eds-allow: copy
    }

    function computeWaiverExtendedExpiry(currentExpiresOn, days = 30) {
      if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.computeExtendedExpiry === 'function') {
        return ManifestRulesEditor.computeExtendedExpiry(currentExpiresOn, days);
      }
      const nDays = Number.isFinite(Number(days)) ? Number(days) : 30;
      const todayIso = new Date().toISOString().slice(0, 10);
      const cur = String(currentExpiresOn || '').trim();
      const baseIso = (/^\d{4}-\d{2}-\d{2}$/.test(cur) && cur > todayIso) ? cur : todayIso;
      const baseMs = Date.parse(baseIso + 'T00:00:00Z');
      return new Date(baseMs + nDays * 86400 * 1000).toISOString().slice(0, 10);
    }

    function formatWaiverTimestamp(ts) {
      const s = String(ts || '').trim();
      if (!s) return '';
      const m = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/.exec(s);
      if (m) return m[1] + ' ' + m[2];
      return s.slice(0, 10);
    }

    function resolveExpiredWaiverTarget(f) {
      if (!f || typeof f !== 'object') return { waiver: null, resolved: false, fromFallback: true };
      if (f.expired_waiver && typeof f.expired_waiver === 'object' && f.expired_waiver.rule_id) {
        return { waiver: f.expired_waiver, resolved: true, fromFallback: false };
      }
      const msg = String(f.message || '');
      const m = /Waiver for rule '([^']+)'\s*\(scope '([^']+)'(?:,\s*approved_by '([^']*)')?\)\s*expired on (\d{4}-\d{2}-\d{2})/i.exec(msg);
      if (!m) return { waiver: null, resolved: false, fromFallback: true };
      const parsed = {
        rule_id: m[1].trim(),
        scope: (m[2] || '*').trim() || '*',
        approved_by: (m[3] || '').trim(),
        expires_on: m[4].trim(),
        reason: '',
      };
      const mf = (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.getManifest === 'function')
        ? ManifestRulesEditor.getManifest()
        : null;
      const list = mf && Array.isArray(mf.waivers) ? mf.waivers : [];
      const normRule = (v) => String(v || '').trim().toUpperCase();
      const normScope = (v) => String(v || '*').trim() || '*';
      const matched =
        list.find((w) => w && normRule(w.rule_id) === normRule(parsed.rule_id) && normScope(w.scope) === normScope(parsed.scope) && String(w.expires_on || '').trim() === parsed.expires_on) ||
        list.find((w) => w && normRule(w.rule_id) === normRule(parsed.rule_id) && normScope(w.scope) === normScope(parsed.scope));
      if (matched) {
        return { waiver: matched, resolved: true, fromFallback: true };
      }
      return { waiver: parsed, resolved: false, fromFallback: true };
    }

    function emitWaiverChange(res, source) {
      const domains = Array.isArray(res && res.changedDomains) && res.changedDomains.length
        ? res.changedDomains
        : ['manifest'];
      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
        EpConfigBus.emitChange(domains, { source });
      }
    }

    async function runQuickExtendWaiver(targetWaiver, btnEl, opts) {
      const o = opts || {};
      if (!targetWaiver || typeof ManifestRulesEditor === 'undefined' || !ManifestRulesEditor || typeof ManifestRulesEditor.updateWaiverAndSave !== 'function') {
        if (typeof showBanner === 'function') showBanner('豁免配置模块未就绪', 'err');
        return;
      }
      const nextExp = computeWaiverExtendedExpiry(targetWaiver.expires_on, 30);
      if (btnEl) btnEl.disabled = true;
      try {
        const res = await ManifestRulesEditor.updateWaiverAndSave(targetWaiver, { expires_on: nextExp });
        emitWaiverChange(res, o.source || 'signoff_waiver_extend');
        if (typeof showBanner === 'function') {
          const verb = o.isRenew ? '已续期豁免' : '已延期豁免';
          showBanner(verb + '（' + (targetWaiver.rule_id || '') + '）至 ' + nextExp + '，正在刷新签核状态…', 'ok');
        }
      } catch (err) {
        if (btnEl) btnEl.disabled = false;
        const msg = '更新豁免失败：' + ((err && err.message) || String(err));
        if (typeof showErrorBanner === 'function') showErrorBanner(msg);
        else if (typeof showBanner === 'function') showBanner(msg, 'err');
      }
    }

    async function runQuickRevokeWaiver(targetWaiver, btnEl, opts) {
      const o = opts || {};
      if (!targetWaiver || typeof ManifestRulesEditor === 'undefined' || !ManifestRulesEditor || typeof ManifestRulesEditor.removeWaiverAndSave !== 'function') {
        if (typeof showBanner === 'function') showBanner('豁免配置模块未就绪', 'err');
        return;
      }
      if (btnEl) btnEl.disabled = true;
      try {
        const res = await ManifestRulesEditor.removeWaiverAndSave(targetWaiver);
        emitWaiverChange(res, o.source || 'signoff_waiver_revoke');
        if (typeof showBanner === 'function') {
          const verb = o.isDelete ? '已删除过期豁免' : '已撤销豁免';
          showBanner(verb + '（' + (targetWaiver.rule_id || '') + '），正在刷新签核状态…', 'ok');
        }
      } catch (err) {
        if (btnEl) btnEl.disabled = false;
        const msg = '撤销豁免失败：' + ((err && err.message) || String(err));
        if (typeof showErrorBanner === 'function') showErrorBanner(msg);
        else if (typeof showBanner === 'function') showBanner(msg, 'err');
      }
    }

    function renderVerdictBanner(report, signoff, groups) {
      const lvl = signoff.level;
      let detailLine = '';
      if (lvl === 'full') {
        detailLine = '全部阶段通过，满足流片签核要求。';
      } else if (lvl === 'conditional') {
        const skippedNames = signoff.optionalSkipped.map(stageDisplayName).join('、');
        detailLine = skippedNames ? '未执行可选阶段：' + skippedNames : '部分可选阶段未执行。';
      } else if (lvl === 'waived') {
        detailLine = '借助 ' + signoff.waivedCount + ' 项有效豁免通过签核（到期前需复核）。';
      } else if (lvl === 'warn') {
        detailLine = '存在 ' + groups.nonBlockers.length + ' 项警告发现 · 警告不阻断（仅严重错误阻断）';
      } else if (lvl === 'fail') {
        if (signoff.requiredSkipped.length > 0 && groups.blockers.length === 0) {
          detailLine = '必选阶段未执行：' + signoff.requiredSkipped.map(stageDisplayName).join('、');
        } else {
          detailLine = '发现 ' + groups.blockers.length + ' 项阻断违例，必须修复后才能通过 ' + checkTargetLabel(report.target || state.vcs.ciTarget) + '。';
        }
      } else {
        detailLine = report.source_integrity_verified === false
          ? '源文件完整性校验失败，签核已中断。'
          : '签核流水线执行异常，请展开技术详情排查。';
      }
      detailLine = sanitizeSignoffCopy(detailLine);

      const waiverRows = [];
      if (lvl === 'waived' || groups.waived.length > 0) {
        for (const wf of groups.waived) {
          const wb = wf.waived_by || {};
          const fid = wf._fid || '';
          waiverRows.push(
            '<div class="so-waiver-item" data-so-waiver-fid="' + escapeHtml(fid) + '" role="button" tabindex="0" title="点击在检查器中查看此豁免详情">' +
              '<div class="so-waiver-item-info">' +
                '<span class="badge waived">⚑ ' + escapeHtml(findingRuleName(wf.rule_id ? wf : wb)) + '</span>' +
                '<span class="so-waiver-reason">' + escapeHtml(sanitizeSignoffCopy(wb.reason || wf.message || '已登记豁免')) + '</span>' +
                (wb.approved_by ? '<span class="so-verdict-chip">审批：' + escapeHtml(EDS.formatOwnerShort(wb.approved_by)) + '</span>' : '') +
                '<span class="so-waiver-exp">到期：' + escapeHtml(wb.expires_on || '未设定') + '</span>' +
              '</div>' +
              '<div class="so-waiver-item-actions">' +
                '<button type="button" class="btn btn-xs" data-so-waiver-extend="' + escapeHtml(fid) + '" title="将该豁免到期日延期 30 天">+30天</button>' +
                '<button type="button" class="btn btn-xs so-waiver-revoke-btn" data-so-waiver-revoke="' + escapeHtml(fid) + '" title="撤销该豁免并重新签核">撤销</button>' +
              '</div>' +
            '</div>'
          );
        }
      }

      const s0Stage = (Array.isArray(report.stages) ? report.stages : []).find((s) => {
        const sid = String((s && (s.id || s.stage_id || s.name)) || '').toLowerCase();
        return sid === 's0:integrity' || sid === 'integrity' || sid.startsWith('s0:');
      });
      const s0Status = s0Stage ? String(s0Stage.status || '').toLowerCase() : '';
      const s0Failed = s0Status === 'fail' || s0Status === 'error'
        || groups.blockers.some((f) => String((f && f.stage) || '').toLowerCase().includes('integrity'));

      const integrityTooltip = '仅校验源文件与报告摘要哈希一致（不涵盖 DRC 或网表检查）';
      const hashChipCls = (lvl === 'fail' || lvl === 'error') ? 'so-verdict-chip' : 'so-verdict-chip is-ok';
      const integrityChip = report.source_integrity_verified === false
        ? '<span class="so-verdict-chip is-fail" title="源文件摘要哈希不匹配或已被修改">报告摘要哈希校验异常</span>'
        : (s0Failed
            ? '<span class="so-verdict-chip is-fail" title="S0 文件结构解析或完整性检查未通过">完整性校验未通过</span>'
            : (report.source_integrity_verified === true
                ? '<span class="' + hashChipCls + '" title="' + escapeHtml(integrityTooltip) + '">报告完整性校验通过</span>'
                : ''));

      const blockerChip = groups.blockers.length > 0
        ? '<span class="so-verdict-chip is-fail">' + groups.blockers.length + ' 项阻断</span>'
        : '<span class="so-verdict-chip">0 项阻断</span>';

      const nonBlockerChip = groups.nonBlockers.length > 0
        ? '<span class="so-verdict-chip is-warn">' + groups.nonBlockers.length + ' 项非阻断</span>'
        : '';

      return '<section class="so-verdict-banner lvl-' + escapeHtml(lvl) + '" aria-live="polite">' +
        '<div class="so-verdict-main">' +
          '<div class="so-verdict-top">' +
            EDS.VerdictBadge(lvl, { size: 'display' }) +
            '<span class="so-verdict-detail">' + escapeHtml(detailLine) + '</span>' +
          '</div>' +
          '<div class="so-verdict-meta">' +
            '<span class="so-verdict-chip mono">方案：' + escapeHtml(checkTargetLabel(report.target || state.vcs.ciTarget)) + '</span>' +
            blockerChip +
            nonBlockerChip +
            integrityChip +
          '</div>' +
          (waiverRows.length > 0 ? '<div class="so-waiver-list">' + waiverRows.join('') + '</div>' : '') +
        '</div>' +
      '</section>';
    }

    function stageIsReady(st) {
      return st && st.status !== 'running' && st.status !== 'pending';
    }

    function renderSingleStageCardHtml(st, selStageId, groups, stepIdx) {
      const sid = String(st.id || st.stage_id || st.name || '');
      const executed = st.executed !== undefined ? Boolean(st.executed) : String(st.status || '').toLowerCase() !== 'skipped';
      const rawStatus = String(st.status || (executed ? 'pass' : 'skipped')).toLowerCase();
      const fCnt = groups.activeByStage.get(sid) || 0;
      const stepLabel = typeof stepIdx === 'number' && stepIdx >= 0 ? ('步骤 ' + (stepIdx + 1)) : stageShortCode(sid);
      const cardData = {
        id: stepLabel,
        stage_id: sid,
        label_zh: stageCardName(st),
        required: st.required !== undefined ? Boolean(st.required) : true,
        executed,
        status: rawStatus,
        duration_ms: st.duration_ms,
        findings_count: fCnt,
      };
      // StageCard interprets executed=false as skipped. Pending/running
      // stages have no verdict yet and are deliberately not interactive.
      if (!stageIsReady(st)) {
        const running = rawStatus === 'running';
        return '<div class="eds-stage-card ' + (running ? 'is-running' : 'is-pending') + '" data-stage-id="' + escapeHtml(sid) + '" aria-disabled="true">' +
          '<div class="eds-stage-top">' +
            '<span class="eds-stage-id">' + escapeHtml(cardData.id) + '</span>' +
            '<span class="eds-stage-req' + (cardData.required ? ' is-required' : '') + '">' + (cardData.required ? '必选' : '可选') + '</span>' +
          '</div>' +
          '<div class="eds-stage-name">' + escapeHtml(cardData.label_zh) + '</div>' +
          '<div class="eds-stage-meta">' +
            (running ? '<span class="so-progress-dot" aria-hidden="true"></span>运行中' : '待执行') +
          '</div>' +
        '</div>';
      }
      let cardHtml = EDS.StageCard(cardData, { selected: selStageId === sid });
      const statusCls = !executed ? ' is-skipped' : (rawStatus === 'fail' || rawStatus === 'error' ? ' is-fail' : (rawStatus === 'warn' ? ' is-warn' : ''));
      if (statusCls) {
        cardHtml = cardHtml.replace('class="eds-stage-card', 'class="eds-stage-card' + statusCls);
      }
      // Keep sequential step label in the top-left badge while preserving full stage id on data-stage-id
      cardHtml = cardHtml.replace(
        '<span class="eds-stage-id">' + escapeHtml(sid) + '</span>',
        '<span class="eds-stage-id">' + escapeHtml(stepLabel) + '</span>'
      );
      return cardHtml;
    }

    function computeStageFingerprint(st, fCnt, isSelected) {
      const sid = String(st.id || st.stage_id || st.name || '');
      const executed = st.executed !== undefined ? Boolean(st.executed) : String(st.status || '').toLowerCase() !== 'skipped';
      const rawStatus = String(st.status || (executed ? 'pass' : 'skipped')).toLowerCase();
      return [
        sid,
        rawStatus,
        executed ? '1' : '0',
        st.required !== false ? '1' : '0',
        st.duration_ms != null ? String(st.duration_ms) : '',
        String(fCnt || 0),
        isSelected ? '1' : '0',
        stageCardName(st),
      ].join('|');
    }

    const STAGE_DISPLAY_ORDER = ['integrity', 'bom_netlist', 'semantic_diff', 'physics', 'constraints', 'native_drc', 'netcheck'];
    function stageOrderIndex(stageOrName) {
      const canon = canonicalStageName(stageOrName);
      const idx = STAGE_DISPLAY_ORDER.indexOf(canon);
      return idx >= 0 ? idx : 99;
    }

    function renderStagePipeline(stages, sel, groups) {
      const selStageId = sel && sel.kind === 'stage' ? sel.id : null;
      const orderedStages = stages.slice().sort((a, b) => stageOrderIndex(a) - stageOrderIndex(b));
      const executedCount = orderedStages.filter((s) =>
        stageIsReady(s) && (s.executed !== undefined ? Boolean(s.executed) : String(s.status || '').toLowerCase() !== 'skipped')
      ).length;

      const cardsHtml = orderedStages.map((st, idx) => renderSingleStageCardHtml(st, selStageId, groups, idx)).join('');

      return '<section class="so-section" data-so-section="stages">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">检查阶段</h3>' +
          '<span class="so-section-sub" data-so-stage-summary="1">已执行 ' + executedCount + ' / ' + orderedStages.length + ' · 点击阶段卡查看指标与发现</span>' +
        '</div>' +
        '<div class="so-stage-grid">' + cardsHtml + '</div>' +
      '</section>';
    }

    function renderReportMetricsStrip(report, ctx) {
      const m = report && report.metrics && typeof report.metrics === 'object' ? report.metrics : null;
      if (!m) return '';
      const prov = buildCiProvenance(report, ctx);
      const atoms = integrityMetrics(m, prov, false);
      if (edsNum(m.worst_ir_drop_mv) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'worst_ir_drop_mv',
          value: m.worst_ir_drop_mv,
          provenance: prov,
          compact: false,
        }));
      }
      if (edsNum(m.worst_temp_rise_c) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'worst_temp_rise_c',
          label: '最大温升 ΔT',
          unit: 'K',
          kind: 'delta',
          value: m.worst_temp_rise_c,
          provenance: prov,
          compact: false,
        }));
      }
      if (edsNum(m.impedance_violations) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'impedance_violations',
          label: '阻抗违例',
          unit: '项',
          value: m.impedance_violations,
          provenance: prov,
          compact: true,
        }));
      }
      if (edsNum(m.constraint_violations) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'constraint_violations',
          value: m.constraint_violations,
          severity: Number(m.constraint_violations) > 0 ? 'fail' : 'pass',
          provenance: prov,
          compact: true,
        }));
      }
      if (edsNum(m.critical_ecn) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'critical_ecn',
          value: m.critical_ecn,
          severity: Number(m.critical_ecn) > 0 ? 'fail' : 'pass',
          provenance: prov,
          compact: true,
        }));
      }
      if (edsNum(m.components) != null) {
        atoms.push(EDS.MetricAtom({
          metricKey: 'components',
          value: m.components,
          provenance: prov,
          compact: true,
        }));
      }
      if (atoms.length === 0) return '';
      return '<section class="so-section" data-so-section="metrics">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">签核关键指标</h3>' +
          '<span class="so-section-sub">全板汇总 · 来源与工况随指标绑定</span>' +
        '</div>' +
        '<div class="so-kpi-grid">' + atoms.join('') + '</div>' +
      '</section>';
    }

    function renderFindingRow(f, targetName, isSelected) {
      const blocking = isFindingBlocking(f);
      const rowCls = f._waived ? 'is-waived' : (blocking ? 'is-blocker' : 'is-warn');
      const badgeLvl = f._waived ? 'waived' : (blocking ? 'fail' : 'warn');
      const badgeLabel = f._waived ? '已豁免' : (blocking ? '阻断' : '警告');
      const reasonText = describeBlockingReason(f);
      const coord = (edsNum(f.x_mm) != null && edsNum(f.y_mm) != null)
        ? '(' + Number(f.x_mm).toFixed(1) + ', ' + Number(f.y_mm).toFixed(1) + ') mm'
        : '';
      const ruleName = findingRuleName(f);
      const rawHeadline = String(f.headline || '').trim();
      const headline = rawHeadline === PLACEHOLDER_RULE_NAME ? '' : rawHeadline;
      const stripRulePrefix = (txt) => {
        if (!txt || !ruleName) return txt;
        for (const sep of ['：', ':']) {
          const pfx = ruleName + sep;
          if (txt.startsWith(pfx)) return txt.slice(pfx.length).trim();
        }
        return txt;
      };
      const cleanHeadline = stripRulePrefix(headline);
      const measuredText = String(f.measured_text || '').trim();
      const parsedMsg = parseFindingMessageAndLocation(f);
      let msgSummary = '';
      if (cleanHeadline && cleanHeadline !== ruleName && measuredText) {
        msgSummary = cleanHeadline.includes(measuredText) ? cleanHeadline : (cleanHeadline + ' · ' + measuredText);
      } else if (f.subject_zh && measuredText && (!cleanHeadline || cleanHeadline === ruleName)) {
        const subjPart = f.target_zh ? (f.subject_zh + ' 侵入 ' + f.target_zh) : String(f.subject_zh);
        msgSummary = subjPart + ' · ' + measuredText;
      } else {
        msgSummary = cleanHeadline || measuredText || parsedMsg.summary || String(f.message || '').trim() || ruleName;
      }
      const nearbyRefs = Array.isArray(f.nearby_refdes) ? f.nearby_refdes.filter(Boolean) : [];
      const nearbyText = nearbyRefs.length > 0 && (!f.target_zh || !nearbyRefs.every((r) => String(f.target_zh).includes(String(r))))
        ? ('附近器件 ' + nearbyRefs.join('/'))
        : '';
      const metaParts = [
        f.stage ? stageDisplayName(f.stage) : '',
        parsedMsg.fileLoc || '',
        f.subject_zh || '',
        f.target_zh || '',
        nearbyText,
        (f.net && (!f.subject_zh || !String(f.subject_zh).includes(String(f.net)))) ? f.net : '',
        (f.refdes && (!f.subject_zh || !String(f.subject_zh).includes(String(f.refdes)))) ? f.refdes : '',
        f.layer ? formatLayerDisplay(f.layer) : '',
        coord,
      ].filter(Boolean).join(' · ');
      const link = getFindingDeepLink(f);

      return '<div class="so-finding-row ' + rowCls + (isSelected ? ' selected' : '') + '" data-fid="' + escapeHtml(f._fid) + '" data-rule-id="' + escapeHtml(findingCode(f)) + '" tabindex="0" role="button">' +
        '<div class="so-finding-head">' +
          '<div class="so-finding-title">' +
            EDS.VerdictBadge(badgeLvl, { label: badgeLabel }) +
            '<span class="so-finding-rule">' + escapeHtml(ruleName) + '</span>' +
            (f.is_default_rule ? '<span class="so-verdict-chip">默认基础规则</span>' : '') +
            '<span class="so-finding-reason' + (blocking ? ' is-blocking' : '') + '" title="' + escapeHtml(reasonText) + '">' + escapeHtml(reasonText) + '</span>' +
          '</div>' +
          '<span class="so-finding-links">' +
            (canCrossProbeFinding(f)
              ? '<button type="button" class="btn btn-xs so-locate-btn" data-fid="' + escapeHtml(f._fid) + '">画布定位</button>'
              : '') +
            '<button type="button" class="btn btn-xs so-jump-btn" data-fid="' + escapeHtml(f._fid) + '">' + escapeHtml(link.label) + '</button>' +
          '</span>' +
        '</div>' +
        '<div class="so-finding-msg">' + escapeHtml(sanitizeSignoffCopy(msgSummary)) + '</div>' +
        (metaParts ? '<div class="so-finding-foot"><span class="so-finding-meta">' + escapeHtml(metaParts) + '</span></div>' : '') +
      '</div>';
    }

    function renderFindingsFilterPillsHtml(stages, groups) {
      return '<button type="button" class="so-filter-pill' + (!ui.stageFilter ? ' active' : '') + '" data-stage-filter="">全部阶段（' + groups.all.length + '）</button>' +
        stages.map((st) => {
          const sid = String(st.id || st.stage_id || st.name || '');
          const cnt = groups.activeByStage.get(sid) || 0;
          if (cnt === 0 && ui.stageFilter !== sid) return '';
          return '<button type="button" class="so-filter-pill' + (ui.stageFilter === sid ? ' active' : '') + '" data-stage-filter="' + escapeHtml(sid) + '">' +
            escapeHtml(stageDisplayName(sid)) + '（' + cnt + '）</button>';
        }).join('');
    }

    function computeFilterBarFingerprint(stages, groups) {
      return String(groups.all.length) + '|' + String(ui.stageFilter || '') + '|' + stages.map((st) => {
        const sid = String(st.id || st.stage_id || st.name || '');
        return sid + ':' + (groups.activeByStage.get(sid) || 0);
      }).join(',');
    }

    function renderFindingsSection(report, groups, sel) {
      const stages = Array.isArray(report.stages) ? report.stages : [];
      const targetName = report.target || state.vcs.ciTarget || 'pr-fast';
      const selFid = sel && sel.kind === 'finding' ? sel.id : null;

      const filterFn = (f) => !ui.stageFilter || String(f.stage || '') === ui.stageFilter;
      const blockers = groups.blockers.filter(filterFn);
      const nonBlockers = groups.nonBlockers.filter(filterFn);
      const totalFiltered = blockers.length + nonBlockers.length;

      const filterBar = '<div class="so-findings-controls">' +
        renderFindingsFilterPillsHtml(stages, groups) +
      '</div>';

      const signoffInfo = deriveSignoffInfo(report);
      const reqSkippedNames = signoffInfo && signoffInfo.requiredSkipped.length > 0
        ? signoffInfo.requiredSkipped.map(stageDisplayName).join('、')
        : '';

      let bodyHtml = '';
      if (report._live && groups.all.length === 0) {
        bodyHtml = '<div class="so-section-sub" data-so-findings-empty="1">暂未收到发现项，其他检查仍在进行。</div>';
      } else if (groups.all.length === 0 && reqSkippedNames) {
        bodyHtml = '<div class="so-caveat-notice">' +
          '<span>⚠ 已执行的阶段暂未报告违规项，但必选阶段（' + escapeHtml(reqSkippedNames) + '）尚未执行，当前签核未通过（请按上方诊断指引补齐后复检）。</span>' +
          '<span class="mono">已执行阶段 0 阻断 · 必选未执行 ' + signoffInfo.requiredSkipped.length + ' 项</span>' +
        '</div>';
      } else if (groups.all.length === 0) {
        bodyHtml = '<div class="so-pass-notice">' +
          '<span>✓ 所有已执行签核阶段均未发现违规项。</span>' +
          '<span class="mono">0 阻断 · 0 警告</span>' +
        '</div>';
      } else if (totalFiltered === 0) {
        bodyHtml = '<div data-so-findings-filtered-empty="1">' + EDS.EmptyState({
          title: '当前阶段筛选无发现',
          description: stageDisplayName(ui.stageFilter) + ' 未报告违规或警告项。',
          actionHtml: '<button type="button" class="btn btn-xs" id="btnSoClearFilter">显示全部发现</button>',
        }) + '</div>';
      } else {
        if (blockers.length > 0) {
          bodyHtml += '<div class="so-finding-group" data-so-finding-group="blockers">' +
            '<div class="so-group-label is-blocking">' +
              '<span>阻断项（必须修复）</span>' +
              '<span class="mono" data-so-group-count="blockers">' + blockers.length + ' 项</span>' +
            '</div>' +
            '<div class="so-finding-list" data-so-finding-list="blockers">' +
              blockers.map((f) => renderFindingRow(f, targetName, selFid === f._fid)).join('') +
            '</div>' +
          '</div>';
        }
        if (nonBlockers.length > 0) {
          bodyHtml += '<div class="so-finding-group" data-so-finding-group="nonBlockers">' +
            '<div class="so-group-label is-nonblocking">' +
              '<span>非阻断发现</span>' +
              '<span class="mono" data-so-group-count="nonBlockers">' + nonBlockers.length + ' 项</span>' +
            '</div>' +
            '<div class="so-finding-list" data-so-finding-list="nonBlockers">' +
              nonBlockers.map((f) => renderFindingRow(f, targetName, selFid === f._fid)).join('') +
            '</div>' +
          '</div>';
        }
      }

      const waived = groups.waived.filter(filterFn);
      if (waived.length) {
        bodyHtml += '<details class="so-finding-group" data-so-finding-group="waived"><summary data-so-group-count="waived">已豁免（' + waived.length +
          '）</summary><div class="so-finding-list" data-so-finding-list="waived">' +
          waived.map(f => renderFindingRow(f, targetName, selFid === f._fid)).join('') +
          '</div></details>';
      }
      return '<section class="so-section" data-so-section="findings">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">发现与阻断项清单</h3>' +
          filterBar +
        '</div>' +
        '<div data-so-findings-body="1">' + bodyHtml + '</div>' +
      '</section>';
    }

    const PROGRESS_STAGES = [
      { id: 'S5:native_drc', name: 'native_drc', status: 'pending' },
      { id: 'S0:integrity', name: 'integrity', status: 'pending' },
      { id: 'S1:bom_netlist', name: 'bom_netlist', status: 'pending' },
      { id: 'S2:semantic_diff', name: 'semantic_diff', status: 'pending' },
      { id: 'S3:physics', name: 'physics', status: 'pending' },
      { id: 'S4:constraints', name: 'constraints', status: 'pending' },
      { id: 'S6:netcheck', name: 'netcheck', status: 'pending' },
    ];

    function formatCiClock(prog) {
      const elapsed = Math.floor(Math.max(0, Number(prog.elapsed_ms) || 0) / 1000);
      const eta = Number.isFinite(prog.eta_ms) ? Math.ceil(prog.eta_ms / 1000) : null;
      const remaining = (eta == null || eta === 0) && !(prog.percent >= 99)
        ? '正在估算剩余时间…'
        : (eta > 0 ? '预计剩余 ~' + eta + 's' : '即将完成…');
      return '已耗时 ' + elapsed + 's · ' + remaining;
    }

    function renderLiveProgressBanner() {
      const prog = (state.vcs && state.vcs.ciProgress && typeof state.vcs.ciProgress === 'object')
        ? state.vcs.ciProgress
        : {};
      const pct = Math.max(0, Math.min(100, Number(prog.percent) || 0));
      const pendingStages = selectedCheckStages().map(name =>
        PROGRESS_STAGES.find(stage => stage.name === name)).filter(Boolean);
      const total = Number(prog.total_stages) || pendingStages.length;
      const done = Math.min(total, Math.max(0, Number(prog.completed_stages) || 0));
      const curStageId = prog.current_stage_id || prog.current_stage || '';
      const curLabel = pct >= 100 ? '整理签核报告' : (curStageId ? stageDisplayName(curStageId) : '准备中');
      const rawStages = Array.isArray(prog.stages) && prog.stages.length > 0
        ? prog.stages
        : pendingStages;

      const liveCards = Array.isArray(prog.partial_stages) && prog.partial_stages.length;
      const detail = sanitizeSignoffCopy(prog.current_detail_zh);
      const stepsHtml = liveCards ? '' : rawStages.map((st) => {
        const sid = String((st && (st.id || st.stage_id || st.name)) || '');
        const status = String((st && st.status) || 'pending').toLowerCase();
        const cls = status === 'running' ? 'is-running'
          : (status === 'pass' ? 'is-pass'
          : (status === 'warn' ? 'is-warn'
          : (status === 'fail' || status === 'error' ? 'is-fail'
          : (status === 'skipped' ? 'is-skipped' : 'is-pending'))));
        const icon = status === 'running' ? '◉'
          : (status === 'pass' ? '✓'
          : (status === 'warn' ? '!'
          : (status === 'fail' || status === 'error' ? '✕'
          : (status === 'skipped' ? '⊘' : '○'))));
        return '<span class="so-progress-step ' + cls + '" title="' + escapeHtml(stageDisplayName(sid) + ' · ' + status) + '">' +
          '<span aria-hidden="true">' + icon + '</span>' +
          '<span>' + escapeHtml(stageDisplayName(sid)) + '</span>' +
        '</span>';
      }).join('');

      const activeJobId = (state.vcs && state.vcs.ciJobId) ? String(state.vcs.ciJobId) : '';
      const canCancel = Boolean(state.vcs && (state.vcs.ciBusy || activeJobId));
      const cancelBtnHtml = '<button type="button" class="btn btn-xs" id="btnSoCancelCi" data-so-cancel-ci="' + escapeHtml(activeJobId) + '"' +
        (canCancel ? '' : ' disabled') +
        ' title="取消运行中的签核任务">取消签核</button>';

      return '<section class="so-progress-card" id="soLiveProgress" aria-live="polite">' +
        '<div class="so-progress-head">' +
          '<div class="so-progress-title">' +
            '<span class="so-progress-dot" aria-hidden="true"></span>' +
            '<span id="soProgressStageLabel">正在执行签核（' + escapeHtml(checkTargetLabel(state.vcs.ciTarget)) + '）· 当前阶段：' + escapeHtml(curLabel) + '</span>' +
          '</div>' +
          '<div class="so-progress-actions">' +
            '<span class="so-progress-pct mono" id="soProgressPct">' + done + '/' + total + ' · ' + pct + '%</span>' +
            cancelBtnHtml +
          '</div>' +
        '</div>' +
        '<div class="so-progress-track" id="soProgressTrack" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + pct + '">' +
          '<div class="so-progress-fill" id="soProgressFill" style="width:' + Math.max(pct, 4) + '%"></div>' +
        '</div>' +
        '<div class="so-progress-meta">' +
          '<span id="soProgressDetail">' + escapeHtml(detail) + '</span>' +
          '<span class="mono" id="soProgressClock">' + formatCiClock(prog) + '</span>' +
        '</div>' +
        (stepsHtml ? '<div class="so-progress-stages">' + stepsHtml + '</div>' : '') +
      '</section>';
    }

    function bindLiveCancelButton(panel, opts) {
      const btnCancel = /** @type {HTMLButtonElement | null} */ (
        panel.querySelector('#btnSoCancelCi, [data-so-cancel-ci]')
      );
      if (!btnCancel) return;
      if (btnCancel.dataset.soCancelBound !== '1') {
        btnCancel.dataset.soCancelBound = '1';
        btnCancel.addEventListener('click', async () => {
          if (btnCancel.dataset.soCancelling === '1') return;
          const jid = (state.vcs && state.vcs.ciJobId) || btnCancel.getAttribute('data-so-cancel-ci') || '';
          const canUseVcsCancel = typeof vcsCancelCiPipeline === 'function';
          if (!canUseVcsCancel && !jid) return;
          btnCancel.dataset.soCancelling = '1';
          btnCancel.disabled = true;
          btnCancel.textContent = '正在取消…';
          if (canUseVcsCancel) {
            await vcsCancelCiPipeline();
          } else if (typeof bridgeRequest === 'function') {
            try {
              await bridgeRequest('/api/v1/jobs/cancel', 'POST', { id: jid, job_id: jid });
            } catch (_cancelErr) { /* ignore */ }
          }
        });
      }
      if (opts && opts.refocus && typeof btnCancel.focus === 'function') {
        btnCancel.focus({ preventScroll: true });
      }
    }

    function canonicalStageName(stageOrId) {
      const rawName = (stageOrId && typeof stageOrId === 'object')
        ? String(stageOrId.name || stageOrId.id || '').trim()
        : String(stageOrId || '').trim();
      if (!rawName) return '';
      const stripped = rawName.includes(':') ? rawName.split(':').slice(1).join(':') : rawName;
      const valid = ['integrity', 'bom_netlist', 'semantic_diff', 'physics', 'constraints', 'native_drc', 'netcheck'];
      if (valid.includes(stripped)) return stripped;
      const byCode = {
        S0: 'integrity',
        S1: 'bom_netlist',
        S2: 'semantic_diff',
        S3: 'physics',
        S4: 'constraints',
        S5: 'native_drc',
        S6: 'netcheck',
      };
      return byCode[rawName.toUpperCase()] || '';
    }

    const PIPELINE_FLOW_STEPS = [
      { code: 'S0', name: '文件完整性', desc: '校验工程与板卡数据完整可读', optional: false },
      { code: 'S1', name: '物料审核', desc: '检查 BOM、ERC、网络一致性', optional: false },
      { code: 'S2', name: '版图变更对比', desc: '与基线版本比对新增/删除/改动', optional: false },
      { code: 'S3', name: '物理求解', desc: '压降、温升、回流与阻抗阈值核验', optional: false },
      { code: 'S4', name: '项目规则校验', desc: '检查板框、线宽、禁布区、焊盘、BOM', optional: false },
            { code: 'S5', name: '原生 DRC', desc: '汇总设计规则违例并输出签核结论', optional: true },
{ code: 'S6', name: '网络一致性', desc: '逐引脚核对原理图到 PCB 的网络连接', optional: false },
    ];

    function renderPipelineGuideCard(panel) {
      const previous = panel.querySelector('.so-guide-details');
      const target = state.vcs.ciTarget || 'pr-fast';
      const open = previous?.dataset?.target !== target || previous.open;
      const arrowSvg = '<span class="so-flow-arrow" aria-hidden="true">' +
        '<svg viewBox="0 0 16 16"><path d="M3 8h10M9.5 4.5L13 8l-3.5 3.5"/></svg>' +
        '</span>';
      const required = state.vcs.manifestGates?.required_stages;
      const steps = selectedCheckStages().slice().sort((a, b) => stageOrderIndex(a) - stageOrderIndex(b)).map(name => {
        const code = PROGRESS_STAGES.find(st => st.name === name)?.id.split(':')[0];
        const step = PIPELINE_FLOW_STEPS.find(item => item.code === code);
        if (!step || !Array.isArray(required)) return step;
        return { ...step, optional: !required.some(id => [name, code, code + ':' + name].includes(id)) };
      }).filter(Boolean);
      const nodesHtml = steps.map((step, idx) =>
        '<div class="so-flow-node' + (step.optional ? ' is-optional' : '') + '" role="listitem">' +
          '<div class="so-flow-node-top">' +
            '<span class="so-flow-code">步骤 ' + (idx + 1) + '</span>' +
            '<span class="so-flow-opt">' + (step.optional ? '可选' : '必选') + '</span>' +
          '</div>' +
          '<div class="so-flow-name">' + escapeHtml(step.name) + '</div>' +
          '<div class="so-flow-desc">' + escapeHtml(step.desc) + '</div>' +
          (idx < steps.length - 1 ? arrowSvg : '') +
        '</div>'
      ).join('');

      const cardHtml = '<div class="so-guide-card">' +
        '<div class="so-guide-head">' +
          '<h3 class="so-guide-title">本次检查 · ' + escapeHtml(checkTargetLabel(state.vcs.ciTarget)) + '</h3>' +
        '</div>' +
        '<p class="so-guide-desc">运行所选检查，查看阻断问题。版本管理可用检查结果判断是否允许合并。</p>' +
        '<div class="so-flow-track" role="list" aria-label="所选检查流程">' +
          nodesHtml +
        '</div>' +
      '</div>';

      return '<details class="so-guide-details" data-target="' + escapeHtml(target) + '"' + (open ? ' open' : '') + '>' +
        '<summary>' +
          '<span>流水线说明 · ' + escapeHtml(checkTargetLabel(state.vcs.ciTarget)) + '</span>' +
          '<span class="so-guide-summary-toggle" aria-hidden="true"></span>' +
        '</summary>' +
        cardHtml +
      '</details>';
    }

    function renderLoadingState() {
      return '<div class="so-root">' + renderLiveProgressBanner() + '</div>';
    }

    function renderStageInspector(stage, report, ctx) {
      const sid = String(stage.id || stage.name || '');
      const executed = stage.executed !== undefined ? Boolean(stage.executed) : String(stage.status || '').toLowerCase() !== 'skipped';
      const required = stage.required !== undefined ? Boolean(stage.required) : true;
      const rawStatus = String(stage.status || (executed ? 'pass' : 'skipped')).toLowerCase();
      const verdictLvl = !executed ? 'skipped' : (rawStatus === 'pass' ? 'pass' : rawStatus);
      const prov = buildCiProvenance(report, ctx);
      const groups = collectFindings(report);
      const stageFindings = groups.all.filter((f) => String(f.stage || '') === sid);
      const stageMetrics = stage.metrics && typeof stage.metrics === 'object' ? stage.metrics : {};
      const isConstraintsStage = sid.includes('constraints');
      let defaultRulesActive = false;
      if (isConstraintsStage) {
        if (stageMetrics.default_base_rules_active !== undefined) {
          defaultRulesActive = Boolean(stageMetrics.default_base_rules_active);
        } else if (typeof ManifestRulesEditor !== 'undefined' && ManifestRulesEditor && typeof ManifestRulesEditor.getManifest === 'function') {
          const mf = ManifestRulesEditor.getManifest();
          const koOn = !mf || !mf.constraints || mf.constraints.forbidden_keepout_overlap !== false;
          const pcOn = !mf || !mf.gates || mf.gates.enable_padcheck !== false;
          defaultRulesActive = koOn || pcOn;
        } else {
          defaultRulesActive = executed;
        }
      }

      const rawNote = String(stage.note || '').trim();
      let humanNote = rawNote;
      if (!executed && rawNote.toLowerCase().includes('integrity parse failed')) {
        humanNote = '因板文件完整性解析未通过，本阶段已跳过。';
      } else if (!executed && sid.includes('native_drc') && !/[\u4e00-\u9fff]/.test(rawNote)) {
        humanNote = required
          ? '本次签核要求执行原生 DRC，当前未执行，无法通过签核。'
          : '本次未执行原生 DRC（可选阶段）。';
      } else if (rawNote && !/[\u4e00-\u9fff]/.test(rawNote)) {
        humanNote = '';
      }

      const headHtml =
        '<div class="so-verdict-top">' +
          EDS.VerdictBadge(verdictLvl, { label: !executed ? '未执行' : undefined }) +
          '<span class="eds-stage-req' + (required ? ' is-required' : '') + '">' + (required ? '必选阶段' : '可选阶段') + '</span>' +
          (isConstraintsStage && defaultRulesActive ? '<span class="so-verdict-chip">默认基础规则已启用</span>' : '') +
        '</div>' +
        '<dl class="eds-ins-kv">' +
          '<dt>阶段</dt><dd>' + escapeHtml(stageDisplayName(stage)) + '</dd>' +
          '<dt>执行耗时</dt><dd class="mono">' + escapeHtml(formatMs(stage.duration_ms)) + '</dd>' +
          '<dt>发现数</dt><dd class="mono">' + stageFindings.length + ' 项</dd>' +
          (isConstraintsStage
            ? ('<dt>默认基础规则</dt><dd>' +
                (defaultRulesActive
                  ? '已启用（禁止侵入禁布区 + 焊盘与阻焊多边形检查；未自定义配置时仍自动保护）'
                  : '已关闭（仅执行显式配置的几何与 BOM 规则）') +
              '</dd>')
            : '') +
          (humanNote ? '<dt>说明</dt><dd>' + escapeHtml(humanNote) + '</dd>' : '') +
        '</dl>';

      const metricAtoms = [];
      const techEntries = [
        { label: 'stage_id', value: sid },
        { label: 'required', value: String(required) },
        { label: 'executed', value: String(executed) },
        { label: 'status', value: rawStatus },
      ];
      if (rawNote && rawNote !== humanNote) {
        techEntries.push({ label: 'raw_note', value: rawNote });
      }
      const stageMetricLabels = {
        low_ecn: '低风险变更',
        medium_ecn: '中风险变更',
        high_ecn: '高风险变更',
        high_risk_changes: '高风险变更',
        critical_ecn: '高风险变更',
        layout_checks_count: '版图检查项数',
        layout_findings_count: '版图发现数',
        layout_skipped_count: '版图跳过项数',
        layout_unwaived_count: '未豁免发现数',
        constraint_violations: '项目规则违例',
        padcheck_errors: '焊盘检查错误',
        padcheck_warnings: '焊盘检查警告',
        dfm_score: '制造预检得分',
        dfm_errors: '制造预检错误',
        dfm_warnings: '制造预检警告',
        assertions_checked: '已检设计断言',
        assertions_skipped: '跳过设计断言',
        assertions_errors: '设计断言错误',
        drc_errors: '原生 DRC 错误',
        drc_warnings: '原生 DRC 警告',
        collision_3d_errors: '3D 干涉错误',
        collision_3d_warnings: '3D 干涉警告',
        collision_3d_coverage_ratio: '3D 模型覆盖率',
        parse_warnings_count: '解析告警数',
        rails_scanned: '扫描电源轨数',
        impedance_violations: '阻抗违例数',
        return_path_delta: '跨分割增量',
        electrical_netcheck_errors: '网络一致性错误',
        auto_rename_net_count: '端点一致的自动命名网络',
        auto_rename_pin_count: '已核对的自动命名网络引脚',
        explicit_alias_count: '原理图短接符号别名',
        pcb_alias_count: '铜连接已核对的 PCB 别名',
        superseded_pad_net_count: '已被当前封装替代的旧焊盘记录',
        non_pin_count: '非引脚的封装过孔与安装孔',
        schematic_sheets_count: '检出原理图页数',
        schematic_pins_count: '提取原理图引脚数',
        traces: '走线段数',
        vias: '过孔数',
        pads: '焊盘数',
      };
      const seenMetricKeys = new Set();
      for (const key of Object.keys(stageMetrics)) {
        if (key === 'schematic_fetch_diag') continue;
        const val = stageMetrics[key];
        if (key.includes('sha') || key.includes('hash') || typeof val === 'boolean') {
          techEntries.push({ label: safeCheckDisplayText(key), value: String(val != null ? val : '') });
          continue;
        }
        const num = edsNum(val);
        if (num == null) {
          if (val != null && val !== '') {
            let serialized = '';
            if (typeof val === 'object') {
              try {
                serialized = JSON.stringify(val);
              } catch (_eJson) {
                serialized = '';
              }
            } else {
              serialized = String(val);
            }
            if (serialized) techEntries.push({ label: safeCheckDisplayText(key), value: serialized });
          }
          continue;
        }
        // Deduplicate high_risk_changes when high_ecn is already rendered in the same stage
        if (key === 'high_risk_changes' && stageMetrics.high_ecn != null) continue;
        const spec = AppStore.getMetricSpec(key);
        const metricLabelsDict = typeof CHECK_METRIC_LABELS !== 'undefined' && CHECK_METRIC_LABELS ? CHECK_METRIC_LABELS : {};
        if (!stageMetricLabels[key] && !metricLabelsDict[key] && !spec && /^[a-z0-9_]+$/i.test(key)) {
          techEntries.push({ label: safeCheckDisplayText(key), value: String(val) });
          continue;
        }
        const rawLabel = stageMetricLabels[key] || (spec ? spec.label_zh : key);
        const displayLabel = sanitizeSignoffCopy(rawLabel);
        if (seenMetricKeys.has(displayLabel)) continue;
        seenMetricKeys.add(displayLabel);
        metricAtoms.push(EDS.MetricAtom({
          metricKey: spec ? spec.key : undefined,
          label: displayLabel,
          unit: spec ? spec.unit : '',
          digits: spec && spec.digits != null ? spec.digits : (Number.isInteger(num) ? 0 : 2),
          kind: spec ? spec.kind : 'absolute',
          value: num,
          provenance: prov,
          compact: true,
        }));
      }

      if (report && report.source_sha256) {
        techEntries.push({ label: 'source_digest', value: report.source_sha256 });
      }
      if (report && report.conditions_hash) {
        techEntries.push({ label: 'conditions_hash', value: report.conditions_hash });
      }

      const isS6Netcheck = sid.includes('netcheck');
      const s6DiagSection = (!executed && isS6Netcheck)
        ? EDS.InspectorSection('S6 未执行诊断与排查清单', renderS6SkippedDiagnosticCard(stage, report, true))
        : '';
      if (!executed && isS6Netcheck) {
        const s6Diag = extractS6DiagnosticInfo(stage, report);
        if (Array.isArray(s6Diag.techEntries)) {
          s6Diag.techEntries.forEach((entry) => {
            if (entry && entry.value) techEntries.push(entry);
          });
        }
        if (s6Diag.rawDiag && typeof s6Diag.rawDiag === 'object') {
          try {
            techEntries.push({ label: 'schematic_fetch_diag', value: JSON.stringify(s6Diag.rawDiag) });
          } catch (_eDiag) {
            techEntries.push({ label: 'schematic_fetch_diag', value: String(s6Diag.primaryReason) });
          }
        }
      }

      const stageKey = canonicalStageName(stage);
      const canRerunStage = Boolean(stageKey) && !(state.vcs && state.vcs.ciBusy);
      const actionsHtml = EDS.InspectorSection('阶段操作',
        '<div class="eds-ins-actions">' +
          (!executed && isS6Netcheck
            ? '<button type="button" class="btn btn-xs btn-primary" data-so-rerun-s6' + (state.vcs && state.vcs.ciBusy ? ' disabled' : '') + '>重新读取原理图并复检</button>'
            : '') +
          (stageKey
            ? '<button type="button" class="btn btn-xs' + (executed || !isS6Netcheck ? ' btn-primary' : '') + '" id="btnInsSoRerunStage" data-so-rerun-stage="' + escapeHtml(stageKey) + '"' + (!canRerunStage ? ' disabled' : '') + '>仅复检此阶段</button>'
            : '') +
          '<button type="button" class="btn btn-xs" id="btnInsSoFilterStage">' +
            (ui.stageFilter === sid ? '显示全部阶段发现' : '仅筛选此阶段发现') +
          '</button>' +
          (sid.includes('constraints')
            ? '<button type="button" class="btn btn-xs btn-primary" id="btnInsSoEditConstraints">编辑项目规则</button>'
            : '') +
          (sid.includes('physics')
            ? '<button type="button" class="btn btn-xs" id="btnInsSoOpenPhysics">前往物理空间</button>'
            : (sid.includes('diff')
                ? '<button type="button" class="btn btn-xs" id="btnInsSoOpenReview">前往审查空间</button>'
                : '')) +
        '</div>'
      );

      const findingRows = stageFindings.slice(0, 5).map((finding) => {
        const rName = findingRuleName(finding);
        const rawH = String(finding.headline || '').trim();
        const detail = (rawH && rawH !== PLACEHOLDER_RULE_NAME && rawH !== rName)
          ? rawH
          : (finding.subject_zh
              ? (rName + '：' + finding.subject_zh + (finding.target_zh ? (' 侵入 ' + finding.target_zh) : ''))
              : (rName + (finding.measured_text ? (' · ' + finding.measured_text) : (parseFindingMessageAndLocation(finding).summary ? (' · ' + parseFindingMessageAndLocation(finding).summary) : ''))));
        const locBtn = canCrossProbeFinding(finding)
          ? ' <button type="button" class="btn btn-xs so-stage-locate-btn" data-stage-locate-fid="' + escapeHtml(finding._fid || '') + '">定位</button>'
          : '';
        return '<li style="display:flex;align-items:flex-start;justify-content:space-between;gap:var(--sp-1);">' +
          '<span>' + escapeHtml(sanitizeSignoffCopy(detail)) + '</span>' +
          locBtn +
        '</li>';
      }).join('');
      const extra = stageFindings.length > 5 ? '<li>其余 ' + (stageFindings.length - 5) + ' 项可通过阶段筛选查看。</li>' : '';
      return EDS.InspectorSection('阶段概要', headHtml) +
        s6DiagSection +
        (findingRows ? EDS.InspectorSection('阶段发现', '<ul class="so-ins-findings">' + findingRows + extra + '</ul>') : '') +
        (metricAtoms.length > 0 ? EDS.InspectorSection('阶段指标', metricAtoms.join('')) : '') +
        actionsHtml +
        EDS.TechDetails('技术详情', techEntries);
    }

    function renderFindingInspector(f, report, ctx) {
      const blocking = isFindingBlocking(f);
      const badgeLvl = f._waived ? 'waived' : (blocking ? 'fail' : 'warn');
      const badgeLabel = f._waived ? '已豁免' : (blocking ? '阻断签核' : '非阻断警告');
      const targetName = (report && report.target) || state.vcs.ciTarget || 'pr-fast';
      const reasonText = describeBlockingReason(f);
      const prov = buildCiProvenance(report, ctx);
      if (f.net) {
        prov.scope = 'net';
        prov.net = f.net;
      }
      const ridStr = String(f.rule_id || '');
      const ridUpper = ridStr.toUpperCase();
      const isS4Finding = String(f.stage || '').includes('constraints')
        || ridUpper.startsWith('CONSTRAINT_')
        || ridUpper.startsWith('PADCHECK_')
        || /^D\d{3}$/.test(ridUpper);
      const ruleSpec = AppStore.getRuleSpec(f.rule_id);
      const fixText = f.fix_hint || (ruleSpec && ruleSpec.fix_hint) || '';
      const rawWhyText = f.why || (ruleSpec && ruleSpec.why) || '';
      const whyText = typeof stripStandardCitations === 'function' ? stripStandardCitations(rawWhyText) : rawWhyText;
      const parsedInsMsg = parseFindingMessageAndLocation(f);
      const rawInsHeadline = String(f.headline || '').trim();
      const insHeadline = (rawInsHeadline && rawInsHeadline !== PLACEHOLDER_RULE_NAME)
        ? rawInsHeadline
        : (parsedInsMsg.summary || String(f.message || '').trim() || findingRuleName(f));

      const headHtml =
        '<div class="so-verdict-top">' +
          EDS.VerdictBadge(badgeLvl, { label: badgeLabel }) +
          '<strong class="mono">' + escapeHtml(findingRuleName(f)) + '</strong>' +
          (f.is_default_rule ? '<span class="so-verdict-chip">默认基础规则</span>' : '') +
        '</div>' +
        '<div class="so-ins-reason-box' + (f._waived ? ' is-waived' : (blocking ? ' is-blocking' : '')) + '">' +
          escapeHtml(reasonText) +
        '</div>' +
        '<div style="color:var(--text-primary);font-weight:var(--fw-strong);word-break:break-word;">' + escapeHtml(sanitizeSignoffCopy(insHeadline)) + '</div>' +
        (f.measured_text ? '<div class="mono" style="font-size:var(--fs-meta);color:var(--text-secondary);margin-top:var(--sp-1);">' + escapeHtml(f.measured_text) + '</div>' : '') +
        (fixText ? '<div class="cell-fix" style="margin-top:var(--sp-1);">' + escapeHtml(fixText) + '</div>' : '') +
        (whyText
          ? '<details' + ((blocking || isS4Finding) ? ' open' : '') + ' style="margin-top:var(--sp-1);"><summary style="cursor:pointer;font-weight:var(--fw-strong);color:var(--text-secondary);">为什么会报此项</summary><div style="margin-top:var(--sp-1);color:var(--text-secondary);line-height:var(--lh-body);">' + escapeHtml(whyText) + '</div></details>'
          : '');

      // Measured vs Limit as MetricAtoms
      const mSpec = inferMetricSpecForFinding(f);
      const hasMeasured = f.measured !== null && f.measured !== undefined && f.measured !== '';
      const hasLimit = f.limit !== null && f.limit !== undefined && f.limit !== '';
      let metricsSection = '';
      if (hasMeasured || hasLimit) {
        const mNum = edsNum(f.measured);
        const lNum = edsNum(f.limit);
        const limitLabel = f.limit_op === 'min'
          ? '要求下限（≥）'
          : (f.limit_op === 'max'
              ? '允许上限（≤）'
              : (f.limit_op === 'zero' ? '允许重叠（= 0）' : '判定线'));
        let measuredDisplay = mNum == null ? String(f.measured != null ? f.measured : '—') : undefined;
        if (ridUpper === 'CONSTRAINT_KEEPOUT_OVERLAP' && mNum != null) {
          if (mNum > 0 && mNum < 0.01) {
            measuredDisplay = '< 0.01';
          } else if (mNum === 0) {
            measuredDisplay = '擦边 < 0.01';
          }
        }
        const measuredAtom = EDS.MetricAtom({
          metricKey: mSpec.key || undefined,
          label: mSpec.label + '（当前值）',
          unit: (mNum != null || ridUpper === 'CONSTRAINT_KEEPOUT_OVERLAP') ? mSpec.unit : '',
          digits: mSpec.digits,
          kind: mSpec.kind,
          value: mNum,
          displayValue: measuredDisplay,
          severity: blocking ? 'fail' : (f._waived ? undefined : 'warn'),
          provenance: prov,
          compact: true,
        });
        const limitAtom = EDS.MetricAtom({
          label: limitLabel,
          unit: lNum != null ? mSpec.unit : '',
          digits: mSpec.digits,
          value: lNum,
          displayValue: lNum == null ? String(f.limit != null ? f.limit : '—') : undefined,
          provenance: prov,
          compact: true,
        });
        metricsSection = EDS.InspectorSection('当前值与检查阈值',
          '<div class="so-ins-pair">' + measuredAtom + limitAtom + '</div>'
        );
      }

      const insCoords = extractFindingCoordsMm(f);
      const coord = insCoords
        ? '(' + insCoords[0].toFixed(2) + ', ' + insCoords[1].toFixed(2) + ') mm'
        : (f.isBoardGlobal ? '全板级（无局部坐标）' : '—');
      const targetLabel = ridUpper === 'CONSTRAINT_KEEPOUT_OVERLAP' ? '进入的禁止区域' : '受限区域';
      const insNearby = Array.isArray(f.nearby_refdes) ? f.nearby_refdes.filter(Boolean) : [];
      const insObjectId = f.objectId || (f.metrics && f.metrics.object_id) || '';
      const locHtml = '<dl class="eds-ins-kv">' +
        '<dt>所属阶段</dt><dd>' + escapeHtml(stageDisplayName(f.stage || '')) + '</dd>' +
        (parsedInsMsg.fileLoc ? '<dt>文件位置</dt><dd class="mono">' + escapeHtml(parsedInsMsg.fileLoc) + '</dd>' : '') +
        (insObjectId ? '<dt>对象标识</dt><dd class="mono">' + escapeHtml(String(insObjectId)) + '</dd>' : '') +
        (f.subject_zh ? '<dt>违规对象</dt><dd>' + escapeHtml(f.subject_zh) + '</dd>' : '') +
        (f.target_zh ? '<dt>' + targetLabel + '</dt><dd>' + escapeHtml(f.target_zh) + '</dd>' : '') +
        (insNearby.length > 0 ? '<dt>附近器件</dt><dd class="mono">' + escapeHtml(insNearby.join('、')) + '</dd>' : '') +
        (f.rule_source_zh ? '<dt>规则来源</dt><dd>' + escapeHtml(f.rule_source_zh) + '</dd>' : '') +
        (f.net ? '<dt>网络</dt><dd class="mono">' + escapeHtml(f.net) + '</dd>' : '') +
        (f.refdes ? '<dt>位号</dt><dd class="mono">' + escapeHtml(f.refdes) + '</dd>' : '') +
        (f.layer ? '<dt>铜层</dt><dd>' + escapeHtml(formatLayerDisplay(f.layer)) + '</dd>' : '') +
        '<dt>坐标</dt><dd class="mono">' + escapeHtml(coord) + '</dd>' +
        (f.isBoardGlobal && f.noLocateReasonZh ? '<dt>定位说明</dt><dd>' + escapeHtml(f.noLocateReasonZh) + '</dd>' : '') +
      '</dl>';

      const isExpiredWaiverFinding = !f._waived && ridUpper === 'WAIVER_EXPIRED';
      const expiredWaiverInfo = isExpiredWaiverFinding ? resolveExpiredWaiverTarget(f) : null;
      let waiverHtml = '';
      if (f._waived && f.waived_by) {
        const wb = f.waived_by;
        waiverHtml = EDS.InspectorSection('豁免记录',
          '<dl class="eds-ins-kv">' +
            '<dt>范围</dt><dd class="mono">' + escapeHtml(wb.scope || '*') + '</dd>' +
            '<dt>审批人</dt><dd>' + escapeHtml(EDS.formatOwnerShort(wb.approved_by || '')) + '</dd>' +
            '<dt>到期日</dt><dd class="mono">' + escapeHtml(wb.expires_on || '未设定') + '</dd>' +
            (wb.created_at ? '<dt>创建时间</dt><dd class="mono" title="' + escapeHtml(wb.created_at) + '">' + escapeHtml(formatWaiverTimestamp(wb.created_at)) + '</dd>' : '') +
            (wb.updated_at ? '<dt>更新时间</dt><dd class="mono" title="' + escapeHtml(wb.updated_at) + '">' + escapeHtml(formatWaiverTimestamp(wb.updated_at)) + '</dd>' : '') +
            (wb.reason ? '<dt>理由</dt><dd>' + escapeHtml(wb.reason) + '</dd>' : '') +
          '</dl>'
        );
      } else if (isExpiredWaiverFinding && expiredWaiverInfo && expiredWaiverInfo.waiver) {
        const ew = expiredWaiverInfo.waiver;
        waiverHtml = EDS.InspectorSection('已过期豁免',
          '<dl class="eds-ins-kv">' +
            '<dt>原规则</dt><dd class="mono">' + escapeHtml(ew.rule_id || '') + '</dd>' +
            '<dt>范围</dt><dd class="mono">' + escapeHtml(ew.scope || '*') + '</dd>' +
            '<dt>审批人</dt><dd>' + escapeHtml(EDS.formatOwnerShort(ew.approved_by || '')) + '</dd>' +
            '<dt>到期日</dt><dd class="mono">' + escapeHtml(ew.expires_on || '未设定') + '</dd>' +
            (ew.created_at ? '<dt>创建时间</dt><dd class="mono" title="' + escapeHtml(ew.created_at) + '">' + escapeHtml(formatWaiverTimestamp(ew.created_at)) + '</dd>' : '') +
            (ew.updated_at ? '<dt>更新时间</dt><dd class="mono" title="' + escapeHtml(ew.updated_at) + '">' + escapeHtml(formatWaiverTimestamp(ew.updated_at)) + '</dd>' : '') +
            (ew.reason ? '<dt>理由</dt><dd>' + escapeHtml(ew.reason) + '</dd>' : '') +
          '</dl>'
        );
      }

      const link = getFindingDeepLink(f);
      let waiverActionButtons = '';
      if (f._waived && f.waived_by) {
        waiverActionButtons =
          '<button type="button" class="btn btn-xs" id="btnInsSoEditWaiver" aria-controls="soWaiverDrawer" aria-expanded="false">编辑豁免…</button>' +
          '<button type="button" class="btn btn-xs" id="btnInsSoExtendWaiver">延期 +30 天</button>' +
          '<button type="button" class="btn btn-xs so-waiver-revoke-btn" id="btnInsSoRevokeWaiver">撤销豁免</button>';
      } else if (isExpiredWaiverFinding) {
        const canMutateExpired = Boolean(expiredWaiverInfo && expiredWaiverInfo.resolved && expiredWaiverInfo.waiver);
        const disabledAttr = canMutateExpired
          ? ''
          : ' disabled title="后端报告缺少过期豁免元数据，且未在当前清单中匹配到对应豁免，请前往设计规则中管理"';
        waiverActionButtons =
          '<button type="button" class="btn btn-xs" id="btnInsSoRenewExpiredWaiver"' + disabledAttr + '>续期 +30 天</button>' +
          '<button type="button" class="btn btn-xs" id="btnInsSoEditExpiredWaiver" aria-controls="soWaiverDrawer" aria-expanded="false"' + disabledAttr + '>编辑豁免…</button>' +
          '<button type="button" class="btn btn-xs so-waiver-revoke-btn" id="btnInsSoDeleteExpiredWaiver"' + disabledAttr + '>删除豁免</button>';
      } else if (!f._waived && f.rule_id) {
        waiverActionButtons =
          '<button type="button" class="btn btn-xs" id="btnInsSoWaiveFinding" aria-controls="soWaiverDrawer" aria-expanded="false">豁免此项…</button>';
      }

      const actionsHtml = EDS.InspectorSection('跨空间定位与豁免',
        '<div class="eds-ins-actions">' +
          (canCrossProbeFinding(f)
            ? '<button type="button" class="btn btn-xs btn-primary" id="btnInsSoLocateEda">画布交叉定位</button>'
            : '') +
          '<button type="button" class="btn btn-xs' + (canCrossProbeFinding(f) ? '' : ' btn-primary') + '" id="btnInsSoJump">' + escapeHtml(link.label) + '</button>' +
          (isS4Finding
            ? '<button type="button" class="btn btn-xs" id="btnInsSoEditRuleFromFinding">修改此项规则…</button>'
            : '') +
          waiverActionButtons +
        '</div>' +
        '<div id="soWaiverDrawer" class="so-waiver-drawer" role="dialog" aria-modal="false" aria-labelledby="soWaiverDrawerTitle" hidden></div>'
      );

      const techHtml = EDS.TechDetails('技术详情', [
        { label: 'rule_id', value: f.rule_id || '' },
        { label: 'stage', value: f.stage || '' },
        { label: '检查原文', value: f.message || '' },
        { label: 'severity', value: f.severity || '' },
        { label: 'blocks_signoff', value: String(blocking) },
        { label: 'blocking_reason', value: f.blocking_reason || '' },
        { label: 'measured_raw', value: f.measured != null ? String(f.measured) : '' },
        { label: 'limit_raw', value: f.limit != null ? String(f.limit) : '' },
        { label: 'limit_op', value: f.limit_op || '' },
        { label: 'unit', value: f.unit || '' },
        { label: 'conditions_hash', value: (report && report.conditions_hash) || '' },
      ]);

      return EDS.InspectorSection('发现概要', headHtml) +
        metricsSection +
        EDS.InspectorSection('定位信息', locHtml) +
        waiverHtml +
        actionsHtml +
        techHtml;
    }

    function renderDefaultSignoffInspector(report, signoff, ctx) {
      if (!report || !signoff) {
        return EDS.EmptyState({
          title: '未运行预检',
          description: '点击工具条右侧「运行预检」执行多阶段检查；点击任意阶段卡或发现条目在此查看详情。',
        });
      }
      const prov = buildCiProvenance(report, ctx);
      const summaryKv = '<dl class="eds-ins-kv">' +
        '<dt>签核等级</dt><dd>' + EDS.VerdictBadge(signoff.level) + '</dd>' +
        '<dt>检查方案</dt><dd class="mono">' + escapeHtml(checkTargetLabel(report.target || state.vcs.ciTarget)) + '</dd>' +
        '<dt>阻断策略</dt><dd>' + escapeHtml(formatBlockingPolicyZh(signoff.blockingPolicy)) + '</dd>' +
        '<dt>总耗时</dt><dd class="mono">' + escapeHtml(formatMs(report.duration_ms)) + '</dd>' +
      '</dl>';

      const m = report.metrics || {};
      const atoms = integrityMetrics(m, prov, true);
      if (edsNum(m.worst_ir_drop_mv) != null) {
        atoms.push(EDS.MetricAtom({ metricKey: 'worst_ir_drop_mv', value: m.worst_ir_drop_mv, provenance: prov, compact: true }));
      }
      if (edsNum(m.worst_temp_rise_c) != null) {
        atoms.push(EDS.MetricAtom({ metricKey: 'worst_temp_rise_c', label: '最大温升 ΔT', unit: 'K', kind: 'delta', value: m.worst_temp_rise_c, provenance: prov, compact: true }));
      }

      const techEntries = [
        { label: 'schema_version', value: report.schema_version || '' },
        { label: 'exit_code', value: report.exit_code != null ? String(report.exit_code) : '' },
        { label: 'signoff.level', value: signoff.level },
        { label: 'blocking_policy', value: signoff.blockingPolicy || '' },
        { label: 'optional_skipped', value: signoff.optionalSkipped.join(', ') },
        { label: 'required_skipped', value: signoff.requiredSkipped.join(', ') },
        { label: 'source_integrity_verified', value: String(Boolean(report.source_integrity_verified)) },
        { label: 'source_sha256', value: report.source_sha256 || '' }, // eds-allow: term
        { label: 'conditions_hash', value: report.conditions_hash || '' },
      ];

      return EDS.InspectorSection('本次签核概要', summaryKv) +
        (atoms.length > 0 ? EDS.InspectorSection('全板物理摘要', atoms.join('')) : '') +
        EDS.EmptyState({
          title: '选择阶段或发现',
          description: '点击左侧任意阶段卡或发现条目，在此查看当前值与阈值对比及定位操作。',
        }) +
        EDS.TechDetails('技术详情', techEntries);
    }

    function closeMoreMenu(wrapEl, opts) {
      ui.menuOpen = false;
      const wrap = wrapEl || (typeof document !== 'undefined' && typeof document.querySelector === 'function' ? document.querySelector('.so-menu-wrap') : null);
      if (!wrap) return;
      const pop = wrap.querySelector('.so-menu-pop');
      if (pop instanceof HTMLElement && typeof EDS !== 'undefined' && EDS?.MenuButton) {
        EDS.MenuButton.close(pop, opts);
        return;
      }
      if (pop) pop.classList.remove('open');
      const btn = wrap.querySelector('#btnSoMoreMenu');
      if (btn) btn.setAttribute('aria-expanded', 'false');
    }

    // Fallback outside-click and Escape dismissal when EDS.MenuButton is unavailable
    document.addEventListener('click', (ev) => {
      if (typeof EDS !== 'undefined' && EDS?.MenuButton) return;
      if (!ui.menuOpen) return;
      const wrap = document.querySelector('.so-menu-wrap');
      if (wrap && !wrap.contains(/** @type {Node} */ (ev.target))) {
        closeMoreMenu(wrap);
      }
    });
    document.addEventListener('keydown', (ev) => {
      if (typeof EDS !== 'undefined' && EDS?.MenuButton) return;
      if (ev.key === 'Escape' && ui.menuOpen) {
        closeMoreMenu();
      }
    });

    Bus.on('vcs:ci-tick', (prog) => {
      if (!state.vcs.ciBusy || Router.current() !== 'signoff') return;
      const node = document.getElementById('soProgressClock');
      if (node) node.textContent = formatCiClock(prog);
    });

    function createElementFromHtml(html) {
      const tpl = document.createElement('template');
      tpl.innerHTML = html.trim();
      return tpl.content.firstElementChild;
    }

    function safeJsonFingerprint(val) {
      try {
        return JSON.stringify(val);
      } catch (_e) {
        return '';
      }
    }

    function computeMetricsFingerprint(report, ctx) {
      const m = report && report.metrics && typeof report.metrics === 'object' ? report.metrics : null;
      if (!m) return 'none';
      return safeJsonFingerprint(m) + '|' + String((ctx && ctx.revision && ctx.revision.sha) || '') + '|' + String(Boolean(state.boardDirty));
    }

    function computeInspectorKeyAndFingerprint(sel, rep) {
      const hasSel = Boolean(sel && sel.ws === 'signoff' && sel.item);
      if (state.vcs.ciBusy && (!hasSel || (sel.kind !== 'check_finding' && !rep))) {
        return { key: 'live-empty', fingerprint: 'live-empty' };
      }
      if (hasSel && (sel.kind === 'finding' || sel.kind === 'check_finding')) {
        const key = sel.kind + ':' + sel.id;
        const fp = key + '|' + safeJsonFingerprint(sel.item) + '|' + String((rep && rep.conditions_hash) || '') + '|' + String(Boolean(state.boardDirty));
        return { key, fingerprint: fp };
      }
      if (hasSel && sel.kind === 'stage') {
        const key = sel.kind + ':' + sel.id;
        const sid = String((sel.item && (sel.item.id || sel.item.name)) || sel.id || '');
        const groups = collectFindings(rep);
        const stageFids = groups.all.filter((f) => String(f.stage || '') === sid).map((f) => f._fid);
        const fp = key + '|' + safeJsonFingerprint(sel.item) + '|' + stageFids.length + ':' + stageFids.slice(0, 5).join(',') + '|' + String(ui.stageFilter || '') + '|' + String(Boolean(state.vcs && state.vcs.ciBusy)) + '|' + String(Boolean(state.boardDirty));
        return { key, fingerprint: fp };
      }
      const key = 'default';
      const fp = 'default|' + safeJsonFingerprint(rep ? {
        status: rep.status,
        target: rep.target,
        duration_ms: rep.duration_ms,
        signoff: rep.signoff,
        metrics: rep.metrics,
        source_sha256: rep.source_sha256,
        conditions_hash: rep.conditions_hash,
      } : null) + '|' + String(Boolean(state.boardDirty));
      return { key, fingerprint: fp };
    }

    function getSignoffPanel() {
      const byId = (typeof $ === 'function' ? $('wsPanelSignoff') : null)
        || (typeof document !== 'undefined' && typeof document.getElementById === 'function' ? document.getElementById('wsPanelSignoff') : null);
      return /** @type {HTMLElement | null} */ (byId || liveState.panel || null);
    }

    function updatePanelSelectionClasses(panel, nextKind, nextId) {
      const prevSelected = panel.querySelectorAll('.so-stage-grid .eds-stage-card.selected, .so-finding-row.selected');
      prevSelected.forEach((el) => el.classList.remove('selected'));
      if (nextKind === 'stage' && nextId) {
        const node = liveState.stageNodes.get(nextId)
          || Array.from(panel.querySelectorAll('.so-stage-grid .eds-stage-card[data-stage-id]'))
            .find((c) => c.getAttribute('data-stage-id') === nextId);
        if (node) node.classList.add('selected');
      } else if (nextKind === 'finding' && nextId) {
        const node = liveState.findingNodes.get(nextId)
          || Array.from(panel.querySelectorAll('.so-finding-row[data-fid]'))
            .find((r) => r.getAttribute('data-fid') === nextId);
        if (node) node.classList.add('selected');
      }
      // Keep stage fingerprints aligned with selection so live patches don't rebuild selected cards.
      if (liveState.stageFingerprints.size > 0 && liveState.currentReport) {
        const prevSid = liveState.selectedStageId;
        const nextSid = nextKind === 'stage' ? nextId : null;
        if (prevSid !== nextSid) {
          const rep = liveState.currentReport;
          const groups = collectFindings(rep);
          for (const sid of [prevSid, nextSid]) {
            if (!sid) continue;
            const st = liveState.stageById.get(sid);
            if (st) {
              liveState.stageFingerprints.set(
                sid,
                computeStageFingerprint(st, groups.activeByStage.get(sid) || 0, nextSid === sid)
              );
            }
          }
        }
      }
      liveState.selectedStageId = nextKind === 'stage' ? nextId : null;
      liveState.selectedFindingId = nextKind === 'finding' ? nextId : null;
    }

    function pickStageInPanel(panel, sid, st) {
      updatePanelSelectionClasses(panel, 'stage', sid);
      AppStore.select({ ws: 'signoff', kind: 'stage', id: sid, item: st, label: stageDisplayName(st) });
    }

    function pickFindingInPanel(panel, fid, finding) {
      updatePanelSelectionClasses(panel, 'finding', fid);
      AppStore.select({ ws: 'signoff', kind: 'finding', id: fid, item: finding, label: findingRuleName(finding) });
    }

    function handlePanelClick(panel, ev) {
      const target = /** @type {Element | null} */ (ev.target && typeof /** @type {any} */ (ev.target).closest === 'function' ? ev.target : null);
      if (!target) return;

      const btnEmptyRun = target.closest('#btnSoEmptyRun');
      if (btnEmptyRun && panel.contains(btnEmptyRun)) {
        vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' });
        return;
      }
      const btnEmptyConn = target.closest('#btnSoEmptyConnect');
      if (btnEmptyConn && panel.contains(btnEmptyConn)) {
        EDS.openConnectWizard();
        return;
      }

      const locateBtn = target.closest('.so-locate-btn[data-fid]');
      if (locateBtn && panel.contains(locateBtn)) {
        ev.stopPropagation();
        const fid = locateBtn.getAttribute('data-fid') || '';
        const finding = liveState.byFindingId.get(fid);
        if (!finding) return;
        pickFindingInPanel(panel, fid, finding);
        locateSignoffFindingInEda(finding);
        return;
      }

      const jumpBtn = target.closest('.so-jump-btn[data-fid]');
      if (jumpBtn && panel.contains(jumpBtn)) {
        ev.stopPropagation();
        const fid = jumpBtn.getAttribute('data-fid') || '';
        const finding = liveState.byFindingId.get(fid);
        if (finding) navigateToFinding(finding);
        return;
      }

      const waiverExtendBtn = /** @type {HTMLButtonElement | null} */ (target.closest('[data-so-waiver-extend]'));
      if (waiverExtendBtn && panel.contains(waiverExtendBtn)) {
        ev.stopPropagation();
        const fid = waiverExtendBtn.getAttribute('data-so-waiver-extend') || '';
        const wf = liveState.byFindingId.get(fid);
        if (wf && wf.waived_by) {
          runQuickExtendWaiver(wf.waived_by, waiverExtendBtn, { source: 'signoff_banner_waiver_extend' });
        }
        return;
      }

      const waiverRevokeBtn = /** @type {HTMLButtonElement | null} */ (target.closest('[data-so-waiver-revoke]'));
      if (waiverRevokeBtn && panel.contains(waiverRevokeBtn)) {
        ev.stopPropagation();
        const fid = waiverRevokeBtn.getAttribute('data-so-waiver-revoke') || '';
        const wf = liveState.byFindingId.get(fid);
        if (wf && wf.waived_by) {
          runQuickRevokeWaiver(wf.waived_by, waiverRevokeBtn, { source: 'signoff_banner_waiver_revoke' });
        }
        return;
      }

      const waiverChip = target.closest('.so-waiver-item[data-so-waiver-fid]');
      if (waiverChip && panel.contains(waiverChip)) {
        const fid = waiverChip.getAttribute('data-so-waiver-fid') || '';
        const wf = liveState.byFindingId.get(fid);
        if (wf) pickFindingInPanel(panel, fid, wf);
        return;
      }

      const findingRow = target.closest('.so-finding-row[data-fid]');
      if (findingRow && panel.contains(findingRow)) {
        const fid = findingRow.getAttribute('data-fid') || '';
        const finding = liveState.byFindingId.get(fid);
        if (finding) pickFindingInPanel(panel, fid, finding);
        return;
      }

      const stageCard = target.closest('.so-stage-grid .eds-stage-card[data-stage-id]');
      if (stageCard && panel.contains(stageCard)) {
        const sid = stageCard.getAttribute('data-stage-id') || '';
        const st = liveState.stageById.get(sid);
        if (stageIsReady(st)) pickStageInPanel(panel, sid, st);
        return;
      }

      const filterPill = target.closest('.so-filter-pill[data-stage-filter]');
      if (filterPill && panel.contains(filterPill)) {
        const v = filterPill.getAttribute('data-stage-filter') || '';
        ui.stageFilter = v || null;
        Router.refreshActive();
        return;
      }

      const btnClearFilter = target.closest('#btnSoClearFilter');
      if (btnClearFilter && panel.contains(btnClearFilter)) {
        ui.stageFilter = null;
        Router.refreshActive();
        return;
      }

      const btnRerunS6 = target.closest('[data-so-rerun-s6]');
      if (btnRerunS6 && panel.contains(btnRerunS6)) {
        rerunS6WithSchematicRefresh(liveState.currentReport || currentSignoffReport());
        return;
      }

      const btnToggleS6 = target.closest('[data-so-toggle-s6-diag]');
      if (btnToggleS6 && panel.contains(btnToggleS6)) {
        ui.s6DiagCollapsed = !ui.s6DiagCollapsed;
        const card = btnToggleS6.closest('[data-so-s6-diag]') || panel.querySelector('[data-so-s6-diag]');
        if (card && card.classList) card.classList.toggle('is-collapsed', ui.s6DiagCollapsed);
        btnToggleS6.setAttribute('aria-expanded', String(!ui.s6DiagCollapsed));
        btnToggleS6.textContent = ui.s6DiagCollapsed ? '展开 ▾' : '收起 ▴';
      }
    }

    function handlePanelKeydown(panel, ev) {
      if (ev.key !== 'Enter' && ev.key !== ' ') return;
      const target = /** @type {Element | null} */ (ev.target && typeof /** @type {any} */ (ev.target).closest === 'function' ? ev.target : null);
      if (!target) return;

      const stageCard = target.closest('.so-stage-grid .eds-stage-card[data-stage-id]');
      if (stageCard && panel.contains(stageCard)) {
        const sid = stageCard.getAttribute('data-stage-id') || '';
        const st = liveState.stageById.get(sid);
        if (!stageIsReady(st)) return;
        ev.preventDefault();
        pickStageInPanel(panel, sid, st);
        return;
      }

      if (target.matches('.so-waiver-item[data-so-waiver-fid]') && panel.contains(target)) {
        const fid = target.getAttribute('data-so-waiver-fid') || '';
        const wf = liveState.byFindingId.get(fid);
        if (!wf) return;
        ev.preventDefault();
        pickFindingInPanel(panel, fid, wf);
        return;
      }

      if (target.matches('.so-finding-row[data-fid]') && panel.contains(target)) {
        const fid = target.getAttribute('data-fid') || '';
        const finding = liveState.byFindingId.get(fid);
        if (!finding) return;
        ev.preventDefault();
        pickFindingInPanel(panel, fid, finding);
      }
    }

    function ensurePanelDelegation(panel) {
      if (!panel || typeof panel.addEventListener !== 'function' || delegatedPanels.has(panel)) return;
      delegatedPanels.add(panel);
      panel.addEventListener('click', (ev) => handlePanelClick(panel, ev));
      panel.addEventListener('keydown', (ev) => handlePanelKeydown(panel, ev));
    }

    function patchLiveProgressBanner(panel) {
      const banner = panel.querySelector('#soLiveProgress');
      if (!banner) return false;
      const prog = (state.vcs && state.vcs.ciProgress && typeof state.vcs.ciProgress === 'object')
        ? state.vcs.ciProgress
        : {};
      const pct = Math.max(0, Math.min(100, Number(prog.percent) || 0));
      const pendingStages = selectedCheckStages().map(name =>
        PROGRESS_STAGES.find(stage => stage.name === name)).filter(Boolean);
      const total = Number(prog.total_stages) || pendingStages.length;
      const done = Math.min(total, Math.max(0, Number(prog.completed_stages) || 0));
      const curStageId = prog.current_stage_id || prog.current_stage || '';
      const curLabel = pct >= 100 ? '整理签核报告' : (curStageId ? stageDisplayName(curStageId) : '准备中');
      const detail = sanitizeSignoffCopy(prog.current_detail_zh);

      const stageLabelEl = banner.querySelector('#soProgressStageLabel');
      const nextStageLabel = '正在执行签核（' + checkTargetLabel(state.vcs.ciTarget) + '）· 当前阶段：' + curLabel;
      if (stageLabelEl && stageLabelEl.textContent !== nextStageLabel) {
        stageLabelEl.textContent = nextStageLabel;
      }

      const pctEl = banner.querySelector('#soProgressPct');
      const nextPct = done + '/' + total + ' · ' + pct + '%';
      if (pctEl && pctEl.textContent !== nextPct) {
        pctEl.textContent = nextPct;
      }

      const trackEl = banner.querySelector('#soProgressTrack');
      if (trackEl && trackEl.getAttribute('aria-valuenow') !== String(pct)) {
        trackEl.setAttribute('aria-valuenow', String(pct));
      }

      const fillEl = /** @type {HTMLElement | null} */ (banner.querySelector('#soProgressFill'));
      const nextWidth = Math.max(pct, 4) + '%';
      if (fillEl && fillEl.style.width !== nextWidth) {
        fillEl.style.width = nextWidth;
      }

      const detailEl = banner.querySelector('#soProgressDetail');
      if (detailEl && detailEl.textContent !== detail) {
        detailEl.textContent = detail;
      }

      const clockEl = banner.querySelector('#soProgressClock');
      const nextClock = formatCiClock(prog);
      if (clockEl && clockEl.textContent !== nextClock) {
        clockEl.textContent = nextClock;
      }

      const cancelBtn = /** @type {HTMLButtonElement | null} */ (banner.querySelector('#btnSoCancelCi'));
      if (cancelBtn) {
        const activeJobId = (state.vcs && state.vcs.ciJobId) ? String(state.vcs.ciJobId) : '';
        if (cancelBtn.getAttribute('data-so-cancel-ci') !== activeJobId) {
          cancelBtn.setAttribute('data-so-cancel-ci', activeJobId);
        }
        const isCancelling = cancelBtn.dataset.soCancelling === '1';
        const shouldDisable = isCancelling || !(state.vcs && (state.vcs.ciBusy || activeJobId));
        if (cancelBtn.disabled !== shouldDisable) {
          cancelBtn.disabled = shouldDisable;
        }
      }
      return true;
    }

    function patchLiveStages(panel, stages, sel, groups) {
      const stagesSection = panel.querySelector('[data-so-section="stages"]');
      const grid = stagesSection && stagesSection.querySelector('.so-stage-grid');
      if (!stagesSection || !grid) return false;

      const selStageId = sel && sel.kind === 'stage' ? sel.id : null;
      const executedCount = stages.filter((s) =>
        stageIsReady(s) && (s.executed !== undefined ? Boolean(s.executed) : String(s.status || '').toLowerCase() !== 'skipped')
      ).length;
      const summaryText = '已执行 ' + executedCount + ' / ' + stages.length + ' · 点击阶段卡查看指标与发现';
      if (summaryText !== liveState.stageSummaryText) {
        const subEl = stagesSection.querySelector('[data-so-stage-summary]');
        if (subEl) subEl.textContent = summaryText;
        liveState.stageSummaryText = summaryText;
      }

      const seenStageIds = new Set();
      for (let idx = 0; idx < stages.length; idx++) {
        const st = stages[idx];
        const sid = String(st.id || st.stage_id || st.name || '');
        seenStageIds.add(sid);
        const fCnt = groups.activeByStage.get(sid) || 0;
        const fp = computeStageFingerprint(st, fCnt, selStageId === sid);
        const existingNode = liveState.stageNodes.get(sid) || null;
        if (existingNode && existingNode.parentNode === grid && liveState.stageFingerprints.get(sid) === fp) {
          continue;
        }
        const nextCard = createElementFromHtml(renderSingleStageCardHtml(st, selStageId, groups, idx));
        if (!nextCard) continue;
        if (existingNode && existingNode.parentNode === grid) {
          existingNode.replaceWith(nextCard);
        } else {
          grid.appendChild(nextCard);
        }
        liveState.stageNodes.set(sid, nextCard);
        liveState.stageFingerprints.set(sid, fp);
      }

      for (const [sid, node] of Array.from(liveState.stageNodes.entries())) {
        if (!seenStageIds.has(sid)) {
          if (node.parentNode === grid) node.remove();
          liveState.stageNodes.delete(sid);
          liveState.stageFingerprints.delete(sid);
        }
      }
      return true;
    }

    function patchLiveMetrics(panel, rep, ctx) {
      const nextFp = computeMetricsFingerprint(rep, ctx);
      if (nextFp === liveState.metricsFingerprint) return;
      liveState.metricsFingerprint = nextFp;

      const existing = panel.querySelector('[data-so-section="metrics"]');
      const html = renderReportMetricsStrip(rep, ctx);
      if (!html) {
        if (existing) existing.remove();
        return;
      }
      const nextSection = createElementFromHtml(html);
      if (!nextSection) return;
      if (existing) {
        existing.replaceWith(nextSection);
      } else {
        const stagesSection = panel.querySelector('[data-so-section="stages"]');
        if (stagesSection && stagesSection.parentNode) {
          stagesSection.insertAdjacentElement('afterend', nextSection);
        }
      }
    }

    function ensureFindingGroupNode(bodyEl, groupKey, count) {
      let groupEl = bodyEl.querySelector('[data-so-finding-group="' + groupKey + '"]');
      if (groupEl) {
        const countEl = groupEl.querySelector('[data-so-group-count="' + groupKey + '"]');
        const nextCountText = groupKey === 'waived' ? ('已豁免（' + count + '）') : (count + ' 项');
        if (countEl && countEl.textContent !== nextCountText) {
          countEl.textContent = nextCountText;
        }
        return groupEl;
      }
      let html = '';
      if (groupKey === 'blockers') {
        html = '<div class="so-finding-group" data-so-finding-group="blockers">' +
          '<div class="so-group-label is-blocking">' +
            '<span>阻断项（必须修复）</span>' +
            '<span class="mono" data-so-group-count="blockers">' + count + ' 项</span>' +
          '</div>' +
          '<div class="so-finding-list" data-so-finding-list="blockers"></div>' +
        '</div>';
      } else if (groupKey === 'nonBlockers') {
        html = '<div class="so-finding-group" data-so-finding-group="nonBlockers">' +
          '<div class="so-group-label is-nonblocking">' +
            '<span>非阻断发现</span>' +
            '<span class="mono" data-so-group-count="nonBlockers">' + count + ' 项</span>' +
          '</div>' +
          '<div class="so-finding-list" data-so-finding-list="nonBlockers"></div>' +
        '</div>';
      } else {
        html = '<details class="so-finding-group" data-so-finding-group="waived">' +
          '<summary data-so-group-count="waived">已豁免（' + count + '）</summary>' +
          '<div class="so-finding-list" data-so-finding-list="waived"></div>' +
        '</details>';
      }
      groupEl = createElementFromHtml(html);
      if (!groupEl) return null;
      if (groupKey === 'blockers') {
        const before = bodyEl.querySelector('[data-so-finding-group="nonBlockers"]')
          || bodyEl.querySelector('[data-so-finding-group="waived"]');
        if (before) bodyEl.insertBefore(groupEl, before);
        else bodyEl.appendChild(groupEl);
      } else if (groupKey === 'nonBlockers') {
        const waivedEl = bodyEl.querySelector('[data-so-finding-group="waived"]');
        if (waivedEl) bodyEl.insertBefore(groupEl, waivedEl);
        else bodyEl.appendChild(groupEl);
      } else {
        bodyEl.appendChild(groupEl);
      }
      return groupEl;
    }

    function patchLiveFindings(panel, rep, stages, groups, sel) {
      const findingsSection = panel.querySelector('[data-so-section="findings"]');
      const bodyEl = findingsSection && findingsSection.querySelector('[data-so-findings-body]');
      if (!findingsSection || !bodyEl) return false;

      const nextFilterFp = computeFilterBarFingerprint(stages, groups);
      if (nextFilterFp !== liveState.filterBarFingerprint) {
        const controls = findingsSection.querySelector('.so-findings-controls');
        if (controls) {
          controls.innerHTML = renderFindingsFilterPillsHtml(stages, groups);
        }
        liveState.filterBarFingerprint = nextFilterFp;
      }

      const targetName = rep.target || state.vcs.ciTarget || 'pr-fast';
      const selFid = sel && sel.kind === 'finding' ? sel.id : null;
      const filterFn = (f) => !ui.stageFilter || String(f.stage || '') === ui.stageFilter;
      const blockers = groups.blockers.filter(filterFn);
      const nonBlockers = groups.nonBlockers.filter(filterFn);
      const waived = groups.waived.filter(filterFn);
      const totalFiltered = blockers.length + nonBlockers.length;

      if (groups.all.length === 0) {
        if (liveState.findingsMode !== 'empty') {
          bodyEl.innerHTML = '<div class="so-section-sub" data-so-findings-empty="1">暂未收到发现项，其他检查仍在进行。</div>';
          liveState.renderedFindingIds.clear();
          liveState.findingNodes.clear();
          liveState.findingsMode = 'empty';
        }
      } else if (totalFiltered === 0) {
        if (liveState.findingsMode !== 'filtered-empty') {
          bodyEl.innerHTML = '<div data-so-findings-filtered-empty="1">' + EDS.EmptyState({
            title: '当前阶段筛选无发现',
            description: stageDisplayName(ui.stageFilter) + ' 未报告违规或警告项。',
            actionHtml: '<button type="button" class="btn btn-xs" id="btnSoClearFilter">显示全部发现</button>',
          }) + '</div>';
          liveState.renderedFindingIds.clear();
          liveState.findingNodes.clear();
          liveState.findingsMode = 'filtered-empty';
        }
      } else {
        if (liveState.findingsMode !== 'list') {
          const emptyNode = bodyEl.querySelector('[data-so-findings-empty], [data-so-findings-filtered-empty]');
          if (emptyNode) emptyNode.remove();
          liveState.findingsMode = 'list';
        }
      }

      const activeFids = new Set();
      /** @type {Array<['blockers' | 'nonBlockers' | 'waived', any[]]>} */
      const groupEntries = [
        ['blockers', blockers],
        ['nonBlockers', nonBlockers],
        ['waived', waived],
      ];

      for (const [groupKey, items] of groupEntries) {
        if (items.length === 0) {
          const existingGroup = bodyEl.querySelector('[data-so-finding-group="' + groupKey + '"]');
          if (existingGroup) existingGroup.remove();
          continue;
        }
        const groupEl = ensureFindingGroupNode(bodyEl, groupKey, items.length);
        const listEl = groupEl && groupEl.querySelector('[data-so-finding-list="' + groupKey + '"]');
        if (!listEl) continue;

        const frag = document.createDocumentFragment();
        let added = 0;
        for (const f of items) {
          const fid = f._fid;
          activeFids.add(fid);
          if (liveState.renderedFindingIds.has(fid)) {
            const existingRow = liveState.findingNodes.get(fid);
            if (existingRow && existingRow.parentNode === listEl) {
              continue;
            }
          }
          const rowEl = createElementFromHtml(renderFindingRow(f, targetName, selFid === fid));
          if (!rowEl) continue;
          liveState.renderedFindingIds.add(fid);
          liveState.findingNodes.set(fid, rowEl);
          frag.appendChild(rowEl);
          added += 1;
        }
        if (added > 0) {
          listEl.appendChild(frag);
        }
      }

      // Prune any previously rendered rows that are no longer in the filtered list
      for (const fid of Array.from(liveState.renderedFindingIds)) {
        if (!activeFids.has(fid)) {
          const node = liveState.findingNodes.get(fid);
          if (node && node.parentNode) node.remove();
          liveState.renderedFindingIds.delete(fid);
          liveState.findingNodes.delete(fid);
        }
      }

      if (selFid !== liveState.selectedFindingId) {
        if (liveState.selectedFindingId) {
          const prevNode = liveState.findingNodes.get(liveState.selectedFindingId);
          if (prevNode) prevNode.classList.remove('selected');
        }
        if (selFid) {
          const nextNode = liveState.findingNodes.get(selFid);
          if (nextNode) nextNode.classList.add('selected');
        }
        liveState.selectedFindingId = selFid;
      }

      return true;
    }

    function canPatchLiveSignoff(panel) {
      if (!panel || !state.vcs.ciBusy) return false;
      const curToken = state.boardToken || null;
      const curTarget = state.vcs.ciTarget || 'pr-fast';
      const curFilter = ui.stageFilter || null;
      if (liveState.panel !== panel) return false;
      if (liveState.boardToken !== curToken) return false;
      if (liveState.target !== curTarget) return false;
      if (liveState.stageFilter !== curFilter) return false;

      const rep = currentSignoffReport();
      if (!rep) {
        return liveState.mountedLoading && Boolean(panel.querySelector('.so-root #soLiveProgress'));
      }
      if (!rep._live) return false;
      return liveState.mountedLive
        && Boolean(panel.querySelector('.so-root'))
        && Boolean(panel.querySelector('#soLiveProgress'))
        && Boolean(panel.querySelector('.so-stage-grid'))
        && Boolean(panel.querySelector('[data-so-section="findings"]'));
    }

    function patchLiveSignoffView(panel) {
      const rep = currentSignoffReport();
      if (!rep) {
        return liveState.mountedLoading && patchLiveProgressBanner(panel);
      }
      if (!rep._live) return false;

      const ctx = typeof AppStore !== 'undefined' && typeof AppStore.get === 'function'
        ? AppStore.get()
        : { board: {}, revision: {} };
      const groups = collectFindings(rep);
      const byFindingId = new Map(groups.all.concat(groups.waived).map((f) => [f._fid, f]));
      const stages = Array.isArray(rep.stages) ? rep.stages : [];
      const stageById = new Map();
      for (const stage of stages) {
        const id = String(stage.id || stage.name || '');
        if (!stageById.has(id)) stageById.set(id, stage);
      }

      liveState.currentReport = rep;
      liveState.byFindingId = byFindingId;
      liveState.stageById = stageById;
      ui.lastReportRef = rep;

      const previous = AppStore.selection && AppStore.selection.ws === 'signoff' ? AppStore.selection : null;
      if (previous && previous.kind !== 'check_finding') {
        const item = previous.kind === 'finding'
          ? byFindingId.get(previous.id)
          : stages.find((s) => stageIsReady(s) && String(s.id || s.name) === previous.id);
        AppStore.selection = item ? Object.assign({}, previous, { item }) : null;
      }
      const sel = AppStore.selection && AppStore.selection.ws === 'signoff' ? AppStore.selection : null;

      if (!patchLiveProgressBanner(panel)) return false;
      if (!patchLiveStages(panel, stages, sel, groups)) return false;
      patchLiveMetrics(panel, rep, ctx);
      if (!patchLiveFindings(panel, rep, stages, groups, sel)) return false;

      const nextIns = computeInspectorKeyAndFingerprint(sel, rep);
      if (nextIns.fingerprint !== ui.inspectorFingerprint && typeof Router.renderInspector === 'function') {
        Router.renderInspector();
      }
      return true;
    }

    let lastSignoffBoardToken = state.boardToken || null;
    Bus.on('context', () => {
      const nextToken = state.boardToken || null;
      if (nextToken !== lastSignoffBoardToken) {
        lastSignoffBoardToken = nextToken;
        resetLivePatchState();
        dfmMod()?.abortPending?.();
        c3dMod()?.resetForBoardChange?.(buildSubmoduleDeps());
      }
    });

    Bus.on('vcs:updated', (event) => {
      if (event && event.reason === 'ci-start') {
        ui.stageFilter = null;
        ui.lastReportRef = null;
        resetLivePatchState();
        if (AppStore.selection && AppStore.selection.ws === 'signoff') AppStore.selection = null;
      }
      if (Router.current() === 'signoff') {
        if (event && event.reason === 'ci-progress') {
          const panel = getSignoffPanel();
          if (panel && canPatchLiveSignoff(panel) && patchLiveSignoffView(panel)) {
            return;
          }
        }
        Router.refreshActive();
      } else {
        Router.updateBadges();
      }
    });

    if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
      EpConfigBus.registerHandler('signoff', ['manifest', 'design_rules', 'layout_limits', 'power_intent'], (ev) => {
        Router.updateToolbar();
        const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
        const domains = Array.isArray(ev && ev.domains) ? ev.domains : [];
        const hasManifest = domains.includes('manifest');
        const rep = completedSignoffReport();
        let triggeredStandalone = false;
        if (hasManifest) {
          const dfm = dfmMod();
          if (dfm && typeof dfm.refreshActiveGate === 'function' && dfm.refreshActiveGate(buildSubmoduleDeps())) {
            triggeredStandalone = true;
          }
          if (ui.collision3dResult && !ui.collision3dBusy) {
            runCollision3DCheck({ force: true, reuseMesh: true });
            triggeredStandalone = true;
          }
        }
        if (hasBoard && rep && !state.vcs.ciBusy) {
          const target = state.vcs.ciTarget || 'pr-fast';
          const stages = [];
          if (!hasManifest && domains.length > 0) {
            if (domains.includes('design_rules') || domains.includes('layout_limits')) {
              stages.push('constraints');
            }
            if (domains.includes('power_intent')) {
              stages.push('physics');
            }
          }
          const baseJobId = (!state.boardDirty && state.vcs.ciLastJobId && (!rep.target || rep.target === target))
            ? state.vcs.ciLastJobId
            : undefined;
          const runOpts = { target };
          if (stages.length > 0 && baseJobId) {
            runOpts.stages = stages;
            runOpts.baseJobId = baseJobId;
          }
          vcsRunCiPipeline(runOpts);
        } else if (!triggeredStandalone && Router.current() === 'signoff') {
          Router.refreshActive();
        }
      });
    }

    function renderDisclaimerFooter() {
      const disclaimer = (typeof EDS_PROVENANCE_COPY !== 'undefined' && EDS_PROVENANCE_COPY && EDS_PROVENANCE_COPY.disclaimer_zh)
        ? EDS_PROVENANCE_COPY.disclaimer_zh
        : '注：分析结果为确定性模型预检估算，不代替实测或投板签核。'; // eds-allow: copy
      return '<p class="so-disclaimer-footer">' + escapeHtml(disclaimer) + '</p>';
    }

    function provenanceLabel(key, fallback) {
      return (typeof EDS_PROVENANCE_COPY !== 'undefined' && EDS_PROVENANCE_COPY && EDS_PROVENANCE_COPY.labels && EDS_PROVENANCE_COPY.labels[key])
        ? EDS_PROVENANCE_COPY.labels[key]
        : fallback;
    }

    function hasLiveSignoffBoard() {
      if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) {
        return false;
      }
      return Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
    }

    Router.register('signoff', {
      title: '硬件签核',
      getSubtitle(ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return '离线演示模式（只读）';
        if (state.vcs.ciBusy) return checkTargetLabel(state.vcs.ciTarget) + ' · 检查中';
        const rep = completedSignoffReport();
        if (!rep) {
          return ctx.board.displayName
            ? ('方案 ' + checkTargetLabel(state.vcs.ciTarget) + ' · 待运行签核')
            : '检查阶段 · 分级签核判定 · 阻断项定位';
        }
        const base = checkTargetLabel(rep.target || state.vcs.ciTarget);
        return state.boardDirty ? (base + ' · 画布已变更（上次结果）') : base;
      },
      getPrimaryAction(ctx) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return null;
        const hasBoard = hasLiveSignoffBoard();
        if (state.vcs.ciBusy) {
          const pct = state.vcs.ciProgress && Number.isFinite(Number(state.vcs.ciProgress.percent))
            ? Math.round(Number(state.vcs.ciProgress.percent))
            : null;
          return {
            label: '运行预检',
            busy: true,
            busyLabel: pct >= 100 ? '正在整理预检报告…' : (pct != null ? ('预检中 ' + pct + '%…') : '预检运行中…'),
          };
        }
        const rep = completedSignoffReport();
        if (!rep) {
          return {
            label: '运行预检',
            disabled: !hasBoard,
            disabledReason: '请先在「连接工程」中指定板文件',
            title: '执行多阶段' + provenanceLabel('hardware_precheck_zh', '硬件预检') + '流水线',
            onClick: () => {
              if (!hasBoard) EDS.openConnectWizard();
              else vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' });
            },
          };
        }
        if (state.boardDirty) {
          return {
            label: '同步并重新预检',
            disabled: !hasBoard,
            title: '画布已变更，重新同步 PCB 并运行预检',
            onClick: () => vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' }),
          };
        }
        const so = deriveSignoffInfo(rep);
        const groups = collectFindings(rep);
        if ((so.level === 'fail' || so.level === 'error') && groups.blockers.length > 0) {
          return {
            label: '定位首个阻断项',
            title: '高亮并检视首个阻断预检的违例项',
            onClick: () => focusFirstBlocker(),
          };
        }
        if (so.level === 'fail' || so.level === 'error') {
          return {
            label: '重新运行预检',
            disabled: !hasBoard,
            onClick: () => vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' }),
          };
        }
        return {
          label: '导出预检报告',
          title: '下载本次预检的 Markdown / JSON 报告',
          busy: Boolean(ui.exportBusy),
          busyLabel: '导出中…',
          onClick: exportSignoffReport,
        };
      },
      getBadge() {
        if (state.vcs.ciBusy) return { text: '…', level: 'info', symbolic: true, ariaLabel: '检查中' };
        const rep = completedSignoffReport();
        if (!rep) return null;
        const so = deriveSignoffInfo(rep);
        if (!so) return null;
        if (so.level === 'fail' || so.level === 'error') {
          return so.blockingCount > 0
            ? { text: String(so.blockingCount), level: 'fail' }
            : { text: '✕', level: 'fail', symbolic: true, ariaLabel: '失败' };
        }
        if (so.level === 'warn') return { text: '!', level: 'warn', symbolic: true, ariaLabel: '告警' };
        if (so.level === 'waived') return { text: '⚑', level: 'info', symbolic: true, ariaLabel: '已豁免' };
        if (so.level === 'conditional' || so.level === 'full') return { text: '✓', level: 'pass', symbolic: true, ariaLabel: '通过' };
        return null;
      },
      renderSecondaryActions(slotEl) {
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) return;
        const rep = completedSignoffReport();
        const hasEmitters = !state.vcs.ciBusy && Boolean(rep && state.vcs.ciEmitters);
        const hasBoard = hasLiveSignoffBoard();
        const targetOptsHtml = getDynamicTargetOptions().map((o) =>
          '<option value="' + escapeHtml(o.value) + '"' + (state.vcs.ciTarget === o.value ? ' selected' : '') + '>' + escapeHtml(o.label) + '</option>'
        ).join('');

        const exportDisabledAttr = (!hasEmitters || state.boardDirty || ui.exportBusy) ? ' disabled' : '';
        const exportAriaBusyAttr = ui.exportBusy ? ' aria-busy="true"' : '';

        const collisionTip = '基于器件 3D 封装与板框/限高区核查元器件之间及与外壳的空间碰撞干涉。';
        slotEl.innerHTML =
          '<select id="soTargetSelect" class="so-target-select" aria-label="检查方案"' + (state.vcs.ciBusy ? ' disabled' : '') + '>' +
            targetOptsHtml +
          '</select>' +
          '<button type="button" class="btn btn-xs" id="btnSoCollision3d" data-check-tip="' + collisionTip + '" data-check-tip-align="right" title="' + collisionTip + '" aria-label="3D 实体干涉核验：' + collisionTip + '"' + (ui.collision3dBusy ? ' disabled' : '') + '>' + (ui.collision3dBusy ? '3D 核验中…' : '3D 实体干涉核验') + '</button>' +
          '<button type="button" class="btn btn-xs" id="btnSoMechanicalExport" title="打开板卡导出与工具（3D 模型、顶/背板图纸与 1:1 尺寸预览）">板卡工具</button>' +
          '<button type="button" class="btn btn-xs" id="btnSoEditRules">编辑项目规则</button>' +
          (rep
            ? '<button type="button" class="btn btn-xs" id="btnSoRerun"' + (state.vcs.ciBusy || !hasBoard ? ' disabled' : '') + '>重新检查</button>'
            : '') +
          '<div class="so-menu-wrap">' +
            '<button type="button" class="btn btn-xs" id="btnSoMoreMenu" aria-haspopup="menu" aria-controls="soMoreMenuPop" aria-expanded="' + (ui.menuOpen ? 'true' : 'false') + '">更多 ▾</button>' +
            '<div class="so-menu-pop' + (ui.menuOpen ? ' open' : '') + '" id="soMoreMenuPop" role="menu" aria-label="更多操作">' +
              '<div class="so-menu-group" role="group" aria-labelledby="soMoreGrpArtifacts">' +
                '<div class="so-menu-heading" id="soMoreGrpArtifacts">签核产物</div>' +
                '<button type="button" class="so-menu-item" id="btnSoCopyPrMd" role="menuitem" tabindex="-1"' + exportDisabledAttr + exportAriaBusyAttr + '><span>复制评审摘要</span><span class="mono">.md</span></button>' +
                '<button type="button" class="so-menu-item" id="btnSoDlSarif" role="menuitem" tabindex="-1"' + exportDisabledAttr + exportAriaBusyAttr + '><span>导出标准问题清单</span><span class="mono">.sarif</span></button>' +
                '<button type="button" class="so-menu-item" id="btnSoDlJunit" role="menuitem" tabindex="-1"' + exportDisabledAttr + exportAriaBusyAttr + '><span>导出测试结果</span><span class="mono">.xml</span></button>' +
              '</div>' +
              '<div class="so-menu-sep" role="separator"></div>' +
              '<div class="so-menu-group" role="group" aria-labelledby="soMoreGrpTemplates">' +
                '<div class="so-menu-heading" id="soMoreGrpTemplates">自动化模板</div>' +
                '<button type="button" class="so-menu-item" id="btnSoGenTpl" role="menuitem" tabindex="-1"' + (state.vcs.ciTplBusy ? ' disabled' : '') + '><span>' + (state.vcs.ciTplBusy ? '正在生成模板…' : '生成自动化检查模板') + '</span><span class="mono">配置</span></button>' +
              '</div>' +
            '</div>' +
          '</div>';

        const sel = slotEl.querySelector('#soTargetSelect');
        if (sel) {
          sel.addEventListener('change', () => {
            if (state.vcs.ciBusy || sel.value === state.vcs.ciTarget) return;
            selectCiTarget(sel.value);
            ui.stageFilter = null;
            ui.lastReportRef = null;
            if (AppStore.selection?.ws === 'signoff') AppStore.selection = null;
            Router.refreshActive();
            Router.updateToolbar();
          });
        }
        const btnCollision3d = slotEl.querySelector('#btnSoCollision3d');
        if (btnCollision3d) {
          const singleCheck = /** @type {HTMLButtonElement} */ (document.getElementById('wbCollision'));
          if (singleCheck) {
            singleCheck.disabled = btnCollision3d.disabled;
            singleCheck.textContent = btnCollision3d.textContent;
          }
          btnCollision3d.addEventListener('click', () => {
            runCollision3DCheck();
          });
        }
        const btnMechExport = slotEl.querySelector('#btnSoMechanicalExport');
        if (btnMechExport) {
          btnMechExport.addEventListener('click', () => {
            Router.navigate('mechanical_export', { trigger: 'signoff_link' });
          });
        }
        const btnEditRules = slotEl.querySelector('#btnSoEditRules');
        if (btnEditRules) {
          btnEditRules.addEventListener('click', () => {
            if (typeof openDesignRulesModal === 'function') openDesignRulesModal('mf_targets');
          });
        }
        const btnRerun = slotEl.querySelector('#btnSoRerun');
        if (btnRerun) {
          btnRerun.addEventListener('click', () => {
            vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' });
          });
        }
        const btnMenu = slotEl.querySelector('#btnSoMoreMenu');
        const pop = slotEl.querySelector('#soMoreMenuPop');
        if (btnMenu && pop) {
          if (typeof HTMLElement !== 'undefined' && btnMenu instanceof HTMLElement && pop instanceof HTMLElement && typeof EDS !== 'undefined' && EDS?.MenuButton) {
            EDS.MenuButton.configure(pop, {
              trigger: btnMenu,
              visibility: 'class',
              onOpen: () => { ui.menuOpen = true; },
              onClose: () => { ui.menuOpen = false; },
            });
          } else {
            btnMenu.addEventListener('click', (ev) => {
              ev.stopPropagation();
              ui.menuOpen = !ui.menuOpen;
              pop.classList.toggle('open', ui.menuOpen);
              btnMenu.setAttribute('aria-expanded', ui.menuOpen ? 'true' : 'false');
            });
          }
        }
        const closeMenu = () => {
          ui.menuOpen = false;
          if (typeof HTMLElement !== 'undefined' && pop instanceof HTMLElement && typeof EDS !== 'undefined' && EDS?.MenuButton) {
            EDS.MenuButton.close(pop, { restoreFocus: false });
            return;
          }
          if (pop) pop.classList.remove('open');
          if (btnMenu) btnMenu.setAttribute('aria-expanded', 'false');
        };
        const btnCopyPr = slotEl.querySelector('#btnSoCopyPrMd');
        if (btnCopyPr) {
          btnCopyPr.addEventListener('click', () => {
            closeMenu();
            runSignoffExport(async () => {
              if (!await confirmSignoffExport()) return;
              const md = state.vcs.ciEmitters && state.vcs.ciEmitters.pr_comment_md;
              if (!md) return;
              const ok = await copyTextToClipboard(md);
              showBanner(ok ? '已复制评审摘要（Markdown）到剪贴板。' : '复制失败，请检查剪贴板权限。', ok ? 'ok' : 'warn');
            }, '复制评审摘要失败');
          });
        }
        const btnSarif = slotEl.querySelector('#btnSoDlSarif');
        if (btnSarif) {
          btnSarif.addEventListener('click', () => {
            closeMenu();
            runSignoffExport(async () => {
              if (!await confirmSignoffExport()) return;
              const s = state.vcs.ciEmitters && state.vcs.ciEmitters.sarif_json;
              if (s) {
                downloadTextBlob(s, 'eprjphys-ci.sarif.json', 'application/json;charset=utf-8');
                showBanner('已导出标准问题清单（eprjphys-ci.sarif.json）。', 'ok');
              }
            }, '下载 SARIF 报告失败');
          });
        }
        const btnJunit = slotEl.querySelector('#btnSoDlJunit');
        if (btnJunit) {
          btnJunit.addEventListener('click', () => {
            closeMenu();
            runSignoffExport(async () => {
              if (!await confirmSignoffExport()) return;
              const x = state.vcs.ciEmitters && state.vcs.ciEmitters.junit_xml;
              if (x) {
                downloadTextBlob(x, 'eprjphys-ci.junit.xml', 'application/xml;charset=utf-8');
                showBanner('已导出测试结果报告（eprjphys-ci.junit.xml）。', 'ok');
              }
            }, '导出测试结果报告失败');
          });
        }
        const btnGenTpl = slotEl.querySelector('#btnSoGenTpl');
        if (btnGenTpl) {
          btnGenTpl.addEventListener('click', async () => {
            closeMenu();
            await vcsGenerateCiTemplates();
            Router.refreshActive();
          });
        }
      },
      render(panel, ctx) {
        ensurePanelDelegation(panel);
        if (typeof EDS !== 'undefined' && EDS.isOfflineDemoMode && EDS.isOfflineDemoMode()) {
          resetLivePatchState();
          liveState.panel = panel;
          panel.innerHTML = '<div class="so-root">' +
            EDS.OfflineDemoGuard({
              workspace: '硬件签核',
              description: '当前处于离线演示预览模式（只读），多阶段硬件预检与签核报告需要连接本地引擎后才可运行。可返回物理分析继续体验示例板，或连接本地引擎启用完整功能。',
            }) +
          '</div>';
          EDS.bindOfflineDemoGuard(panel);
          return;
        }
        lastSignoffBoardToken = state.boardToken || null;
        const prevCancelBtn = panel.querySelector('#btnSoCancelCi, [data-so-cancel-ci]');
        const refocusCancel = Boolean(prevCancelBtn && prevCancelBtn === document.activeElement);
        const rep = currentSignoffReport();
        if (state.vcs.ciBusy && !rep) {
          resetLivePatchState();
          liveState.panel = panel;
          liveState.mountedLoading = true;
          liveState.boardToken = state.boardToken || null;
          liveState.target = state.vcs.ciTarget || 'pr-fast';
          liveState.stageFilter = ui.stageFilter || null;
          panel.innerHTML = renderLoadingState();
          bindLiveCancelButton(panel, { refocus: refocusCancel });
          return;
        }
        if (!rep) {
          resetLivePatchState();
          liveState.panel = panel;
          const hasBoard = hasLiveSignoffBoard();
          const marginsTip = '估算各电源轨到用电芯片的压降与供电裕量，识别欠压、走线过细或过孔不足风险。';
          panel.innerHTML = '<div class="so-root"><button class="btn" type="button" data-integrity-open="margins" data-check-tip="' + marginsTip + '" data-check-tip-align="right" title="' + marginsTip + '" aria-label="供电电压裕量分析：' + marginsTip + '">供电电压裕量分析</button>' +
            EDS.EmptyState({
              title: hasBoard ? '尚未运行当前方案' : '尚未加载 PCB 工程',
              description: hasBoard
                ? (state.vcs.ciReport
                  ? '已保留上次签核结果。切回「' + checkTargetLabel(state.vcs.ciReport.target || state.vcs.ciBinding?.target) + '」即可查看。'
                  : '点击「运行签核」执行所选检查。可在设计规则的「检查方案」中调整检查项。')
                : '同步当前 PCB、打开本地工程或体验内置示例板后，即可运行硬件签核。',
              actionHtml: hasBoard
                ? '<button type="button" class="btn btn-primary" id="btnSoEmptyRun">运行预检</button>'
                : (typeof EDS.BoardLoadActions === 'function' ? EDS.BoardLoadActions({ autoAnalyze: false }) : ''),
            }) +
            renderPipelineGuideCard(panel) +
            renderGeometryGates() +
            renderCollision3DSection() +
            renderTemplatesDrawer() +
            renderDisclaimerFooter() +
          '</div>';

          if (typeof EDS.bindBoardLoadActions === 'function') {
            EDS.bindBoardLoadActions(panel, { autoAnalyze: false });
          }
          bindCollision3DEvents(panel);
          bindTemplateDrawerEvents(panel);
          return;
        }

        const groups = collectFindings(rep);
        const byFindingId = new Map(groups.all.concat(groups.waived).map((f) => [f._fid, f]));
        const stages = Array.isArray(rep.stages) ? rep.stages : [];
        const continuing = rep._live || (ui.lastReportRef && ui.lastReportRef._live);
        const previousRoot = continuing && panel.querySelector('.so-root');
        const rootTop = previousRoot ? previousRoot.scrollTop : 0;
        const panelTop = panel.scrollTop;
        const previous = AppStore.selection && AppStore.selection.ws === 'signoff' ? AppStore.selection : null;
        if (continuing && previous && previous.kind !== 'check_finding') {
          // Rebind to this frame, not an object from a previous poll.
          const item = previous.kind === 'finding'
            ? byFindingId.get(previous.id)
            : stages.find((s) => stageIsReady(s) && String(s.id || s.name) === previous.id);
          AppStore.selection = item ? Object.assign({}, previous, { item }) : null;
        }
        if (!rep._live && ui.lastReportRef !== rep && !(continuing && previous && AppStore.selection)) {
          if (!continuing) ui.stageFilter = null;
          if (groups.blockers.length > 0) {
            const firstB = groups.blockers[0];
            AppStore.selection = { ws: 'signoff', kind: 'finding', id: firstB._fid, item: firstB, label: findingRuleName(firstB) };
          } else {
            const skippedSt = stages.find((s) => s && (s.executed === false || String(s.status || '').toLowerCase() === 'skipped'));
            const pickSt = skippedSt || stages.find((s) => s && String(s.id || '').includes('physics')) || stages[0];
            if (pickSt) {
              AppStore.selection = { ws: 'signoff', kind: 'stage', id: String(pickSt.id || pickSt.name), item: pickSt, label: stageDisplayName(pickSt) };
            }
          }
        }

        ui.lastReportRef = rep;
        const sel = AppStore.selection && AppStore.selection.ws === 'signoff' ? AppStore.selection : null;
        const skippedS6 = rep._live ? null : findSkippedS6Stage(rep);
        const staleStrip = !rep._live && state.boardDirty
          ? '<div class="si-warn-strip so-stale-strip" role="status" aria-live="polite" style="margin-bottom:var(--sp-2);"><span class="badge warn">画布已变更</span><span>当前显示上次预检结果（仅供参考），点击右上角「同步并重新预检」以同步最新画布并导出。</span></div>'
          : '';
        const marginsTip2 = '估算各电源轨到用电芯片的压降与供电裕量，识别欠压、走线过细或过孔不足风险。';
        const header = rep._live
          ? renderLiveProgressBanner()
          : staleStrip +
            '<button class="btn" type="button" data-integrity-open="margins" data-check-tip="' + marginsTip2 + '" data-check-tip-align="right" title="' + marginsTip2 + '" aria-label="供电电压裕量分析：' + marginsTip2 + '">供电电压裕量分析</button>' +
            renderVerdictBanner(rep, deriveSignoffInfo(rep), groups) +
            (skippedS6 ? renderS6SkippedDiagnosticCard(skippedS6, rep, false) : '');
        panel.innerHTML = '<div class="so-root">' +
          header +
          renderStagePipeline(stages, sel, groups) +
          renderReportMetricsStrip(rep, ctx) +
          renderFindingsSection(rep, groups, sel) +
          (rep._live ? '' : renderPipelineGuideCard(panel) + renderGeometryGates() + renderCollision3DSection()) +
          (rep._live ? '' : renderTemplatesDrawer()) +
          renderDisclaimerFooter() +
        '</div>';
        if (continuing) {
          const root = panel.querySelector('.so-root');
          if (root) root.scrollTop = rootTop;
          panel.scrollTop = panelTop;
        }

        const stageById = new Map();
        for (const stage of stages) {
          const id = String(stage.id || stage.name || '');
          if (!stageById.has(id)) stageById.set(id, stage);
        }

        // Populate module state for delegated handlers and incremental live patches.
        liveState.panel = panel;
        liveState.mountedLive = Boolean(rep._live);
        liveState.mountedLoading = false;
        liveState.boardToken = state.boardToken || null;
        liveState.target = rep.target || state.vcs.ciTarget || 'pr-fast';
        liveState.stageFilter = ui.stageFilter || null;
        liveState.currentReport = rep;
        liveState.byFindingId = byFindingId;
        liveState.stageById = stageById;
        liveState.selectedStageId = sel && sel.kind === 'stage' ? sel.id : null;
        liveState.selectedFindingId = sel && sel.kind === 'finding' ? sel.id : null;

        liveState.stageFingerprints = new Map();
        liveState.stageNodes = new Map();
        const selStageId = liveState.selectedStageId;
        const executedCount = stages.filter((s) =>
          stageIsReady(s) && (s.executed !== undefined ? Boolean(s.executed) : String(s.status || '').toLowerCase() !== 'skipped')
        ).length;
        liveState.stageSummaryText = '已执行 ' + executedCount + ' / ' + stages.length + ' · 点击阶段卡查看指标与发现';
        panel.querySelectorAll('.so-stage-grid .eds-stage-card[data-stage-id]').forEach((card) => {
          const sid = card.getAttribute('data-stage-id') || '';
          const st = stageById.get(sid);
          if (st) {
            liveState.stageNodes.set(sid, card);
            liveState.stageFingerprints.set(
              sid,
              computeStageFingerprint(st, groups.activeByStage.get(sid) || 0, selStageId === sid)
            );
          }
        });

        liveState.metricsFingerprint = computeMetricsFingerprint(rep, ctx);
        liveState.filterBarFingerprint = computeFilterBarFingerprint(stages, groups);
        liveState.renderedFindingIds = new Set();
        liveState.findingNodes = new Map();
        panel.querySelectorAll('.so-finding-row[data-fid]').forEach((row) => {
          const fid = row.getAttribute('data-fid') || '';
          if (fid) {
            liveState.renderedFindingIds.add(fid);
            liveState.findingNodes.set(fid, row);
          }
        });
        if (groups.all.length === 0) {
          liveState.findingsMode = 'empty';
        } else {
          const filterFn = (f) => !ui.stageFilter || String(f.stage || '') === ui.stageFilter;
          const totalFiltered = groups.blockers.filter(filterFn).length + groups.nonBlockers.filter(filterFn).length;
          liveState.findingsMode = totalFiltered === 0 ? 'filtered-empty' : 'list';
        }

        if (rep._live) {
          bindLiveCancelButton(panel, { refocus: refocusCancel });
        } else {
          bindCollision3DEvents(panel);
          bindTemplateDrawerEvents(panel);
        }
      },
      renderInspector(sel, ctx) {
        const rep = currentSignoffReport();
        const body = document.getElementById?.('edsInspectorBody');
        const insMeta = computeInspectorKeyAndFingerprint(sel, rep);
        const firstChild = /** @type {HTMLElement | null} */ (body?.firstElementChild || null);
        if (state.vcs.ciBusy && firstChild && firstChild.dataset.soInspectorKey === insMeta.key && ui.inspectorFingerprint === insMeta.fingerprint) {
          return { __edsKeepInspector: true };
        }
        // Router also replaces the inspector on the queued context refresh,
        // separately from the workspace render. Snapshot each replacement.
        const key = sel && sel.ws === 'signoff' && sel.item ? sel.kind + ':' + sel.id : null;
        ui.inspectorView = key && firstChild?.dataset.soSelection === key
          ? {
              top: body.scrollTop,
              open: Array.from(body.querySelectorAll('details'), (node) => node.open),
            }
          : null;
        ui.inspectorFingerprint = insMeta.fingerprint;
        if (state.vcs.ciBusy && (!sel || sel.ws !== 'signoff' || !sel.item || (sel.kind !== 'check_finding' && !rep))) {
          return EDS.EmptyState({
            title: '签核进行中',
            description: '点击已完成的阶段或发现项，即可查看详情。',
          });
        }
        if (sel && sel.ws === 'signoff' && (sel.kind === 'finding' || sel.kind === 'check_finding') && sel.item) {
          return renderFindingInspector(sel.item, rep, ctx);
        }
        if (sel && sel.ws === 'signoff' && sel.kind === 'stage' && sel.item) {
          return renderStageInspector(sel.item, rep, ctx);
        }
        return renderDefaultSignoffInspector(rep, deriveSignoffInfo(rep), ctx);
      },
      bindInspector(body, sel) {
        const rep = currentSignoffReport();
        const insMeta = computeInspectorKeyAndFingerprint(sel, rep);
        if (body.firstElementChild) {
          const el = /** @type {HTMLElement} */ (body.firstElementChild);
          el.dataset.soInspectorKey = insMeta.key;
          if (sel && sel.ws === 'signoff' && sel.item) {
            el.dataset.soSelection = sel.kind + ':' + sel.id;
          }
        }
        ui.inspectorFingerprint = insMeta.fingerprint;
        const resolveSelectedItem = () => {
          if (AppStore.selection && AppStore.selection.ws === 'signoff' && sel
            && AppStore.selection.kind === sel.kind && AppStore.selection.id === sel.id && AppStore.selection.item) {
            return AppStore.selection.item;
          }
          return sel && sel.item;
        };
        const view = ui.inspectorView;
        ui.inspectorView = null;
        if (view) {
          // Restore disclosure height before scrollTop; otherwise it is clamped.
          body.querySelectorAll('details').forEach((node, i) => {
            if (i < view.open.length) node.open = view.open[i];
          });
          body.scrollTop = view.top;
        }
        const btnLocateEda = body.querySelector('#btnInsSoLocateEda');
        if (btnLocateEda && sel && sel.item) {
          btnLocateEda.addEventListener('click', () => locateSignoffFindingInEda(resolveSelectedItem()));
        }
        const btnJump = body.querySelector('#btnInsSoJump');
        if (btnJump && sel && sel.item) {
          btnJump.addEventListener('click', () => navigateToFinding(resolveSelectedItem()));
        }
        const btnWaive = body.querySelector('#btnInsSoWaiveFinding');
        const btnEditWaiver = /** @type {HTMLButtonElement | null} */ (body.querySelector('#btnInsSoEditWaiver'));
        const btnExtendWaiver = /** @type {HTMLButtonElement | null} */ (body.querySelector('#btnInsSoExtendWaiver'));
        const btnRevokeWaiver = /** @type {HTMLButtonElement | null} */ (body.querySelector('#btnInsSoRevokeWaiver'));
        const btnRenewExpired = /** @type {HTMLButtonElement | null} */ (body.querySelector('#btnInsSoRenewExpiredWaiver'));
        const btnEditExpired = /** @type {HTMLButtonElement | null} */ (body.querySelector('#btnInsSoEditExpiredWaiver'));
        const btnDeleteExpired = /** @type {HTMLButtonElement | null} */ (body.querySelector('#btnInsSoDeleteExpiredWaiver'));
        const waiverDrawer = body.querySelector('#soWaiverDrawer');
        if (waiverDrawer && sel && sel.item) {
          let unmountWaiverForm = null;
          let drawerOpener = null;
          const closeWaiverDrawer = (restoreFocus = true) => {
            waiverDrawer.hidden = true;
            waiverDrawer.innerHTML = '';
            if (drawerOpener) drawerOpener.setAttribute('aria-expanded', 'false');
            if (unmountWaiverForm) {
              unmountWaiverForm();
              unmountWaiverForm = null;
            }
            const openerToFocus = drawerOpener;
            drawerOpener = null;
            if (restoreFocus && openerToFocus && openerToFocus.isConnected !== false && typeof openerToFocus.focus === 'function') {
              try { openerToFocus.focus(); } catch (_e) {}
            }
          };
          const mountDrawerForm = (opener, prefill, extraOpts) => {
            waiverDrawer.hidden = false;
            if (drawerOpener && drawerOpener !== opener) {
              drawerOpener.setAttribute('aria-expanded', 'false');
            }
            drawerOpener = opener;
            if (opener) opener.setAttribute('aria-expanded', 'true');
            if (unmountWaiverForm) {
              unmountWaiverForm();
              unmountWaiverForm = null;
            }
            if (typeof WaiverPopover !== 'undefined' && WaiverPopover && typeof WaiverPopover.mountForm === 'function') {
              unmountWaiverForm = WaiverPopover.mountForm(
                waiverDrawer,
                prefill,
                Object.assign({
                  titleId: 'soWaiverDrawerTitle',
                  formId: 'soWaiverForm',
                  ruleIdInputId: 'soWaiverRuleId',
                  scopeInputId: 'soWaiverScope',
                  reasonInputId: 'soWaiverReason',
                  approverInputId: 'soWaiverApprover',
                  expiresInputId: 'soWaiverExpires',
                  errorId: 'soWaiverError',
                  closeBtnId: 'btnSoWaiverClose',
                  cancelBtnId: 'btnSoWaiverCancel',
                  saveBtnId: 'btnSoWaiverSave',
                  source: 'signoff_waiver_drawer',
                  onClose: (restore) => closeWaiverDrawer(restore),
                }, extraOpts || {})
              );
            }
          };

          if (btnWaive) {
            btnWaive.addEventListener('click', () => {
              if (!waiverDrawer.hidden && drawerOpener === btnWaive) {
                closeWaiverDrawer(true);
                return;
              }
              const f = resolveSelectedItem();
              const parsedLoc = parseFindingMessageAndLocation(f);
              const prefillRuleId = findingCode(f);
              const prefillScope = f.net || f.refdes || parsedLoc.fileLoc || '*';
              const prefillApprover = (state.vcs && state.vcs.owner) || state.defaultOwner || 'human:engineer';
              const defaultExp = computeWaiverExtendedExpiry(null, 30);
              mountDrawerForm(
                btnWaive,
                {
                  rule_id: prefillRuleId,
                  scope: prefillScope,
                  approved_by: prefillApprover,
                  expires_on: defaultExp,
                },
                {
                  successBanner: '已添加豁免（' + prefillRuleId + '），正在刷新签核状态…',
                }
              );
            });
          }

          if (btnEditWaiver) {
            btnEditWaiver.addEventListener('click', () => {
              if (!waiverDrawer.hidden && drawerOpener === btnEditWaiver) {
                closeWaiverDrawer(true);
                return;
              }
              const f = resolveSelectedItem();
              const wb = f && f.waived_by;
              if (!wb) return;
              mountDrawerForm(
                btnEditWaiver,
                wb,
                {
                  mode: 'edit',
                  match: wb,
                  title: '编辑签核豁免',
                  submitLabel: '保存修改',
                  source: 'signoff_waiver_edit',
                  successBanner: '已更新豁免（' + (wb.rule_id || findingCode(f)) + '），正在刷新签核状态…',
                }
              );
            });
          }

          if (btnExtendWaiver) {
            btnExtendWaiver.addEventListener('click', () => {
              const f = resolveSelectedItem();
              if (f && f.waived_by) {
                runQuickExtendWaiver(f.waived_by, btnExtendWaiver, { source: 'signoff_inspector_waiver_extend' });
              }
            });
          }

          if (btnRevokeWaiver) {
            btnRevokeWaiver.addEventListener('click', () => {
              const f = resolveSelectedItem();
              if (f && f.waived_by) {
                runQuickRevokeWaiver(f.waived_by, btnRevokeWaiver, { source: 'signoff_inspector_waiver_revoke' });
              }
            });
          }

          if (btnRenewExpired) {
            btnRenewExpired.addEventListener('click', () => {
              const f = resolveSelectedItem();
              const info = resolveExpiredWaiverTarget(f);
              if (info && info.resolved && info.waiver) {
                runQuickExtendWaiver(info.waiver, btnRenewExpired, {
                  source: 'signoff_expired_waiver_renew',
                  isRenew: true,
                });
              }
            });
          }

          if (btnEditExpired) {
            btnEditExpired.addEventListener('click', () => {
              if (!waiverDrawer.hidden && drawerOpener === btnEditExpired) {
                closeWaiverDrawer(true);
                return;
              }
              const f = resolveSelectedItem();
              const info = resolveExpiredWaiverTarget(f);
              if (!info || !info.resolved || !info.waiver) return;
              const ew = info.waiver;
              mountDrawerForm(
                btnEditExpired,
                Object.assign({}, ew, { expires_on: computeWaiverExtendedExpiry(ew.expires_on, 30) }),
                {
                  mode: 'edit',
                  match: ew,
                  title: '编辑并续期过期豁免',
                  submitLabel: '保存修改',
                  source: 'signoff_expired_waiver_edit',
                  successBanner: '已更新过期豁免（' + (ew.rule_id || '') + '），正在刷新签核状态…',
                }
              );
            });
          }

          if (btnDeleteExpired) {
            btnDeleteExpired.addEventListener('click', () => {
              const f = resolveSelectedItem();
              const info = resolveExpiredWaiverTarget(f);
              if (info && info.resolved && info.waiver) {
                runQuickRevokeWaiver(info.waiver, btnDeleteExpired, {
                  source: 'signoff_expired_waiver_delete',
                  isDelete: true,
                });
              }
            });
          }
        }
        const btnEditRule = body.querySelector('#btnInsSoEditRuleFromFinding');
        if (btnEditRule && sel && sel.item) {
          btnEditRule.addEventListener('click', () => {
            const f = resolveSelectedItem();
            const rid = String((f && f.rule_id) || '');
            if (typeof openDesignRulesModal === 'function') {
              /** @type {Array<[RegExp, string]>} */
              const routes = [
                [/PADCHECK/, 'mf_gate_pad'],
                [/DFM|^D\d{3}/, 'mf_gate_dfm'],
                [/MIN_TRACE_WIDTH/, 'mf_trace'],
                [/MIN_VIA_COUNT/, 'mf_vias'],
                [/KEEPOUT/, 'mf_keepout'],
                [/DNP_NET/, 'mf_dnp'],
                [/BOM/, 'mf_bom'],
                [/IR_DROP/, 'mf_gate_drop'],
                [/TEMP_RISE/, 'mf_gate_temp'],
                [/RETURN_SPLIT/, 'mf_gate_return'],
                [/IMPEDANCE/, 'mf_gate_impedance'],
                [/LAYOUT_FINDINGS/, 'mf_gate_layout'],
                [/ECN/, 'mf_gate_ecn'],
              ];
              openDesignRulesModal(routes.find(([pattern]) => pattern.test(rid))?.[1] || 'mf_constraints');
            }
          });
        }
        const btnEditC = body.querySelector('#btnInsSoEditConstraints');
        if (btnEditC) {
          btnEditC.addEventListener('click', () => {
            if (typeof openDesignRulesModal === 'function') openDesignRulesModal('mf_constraints');
          });
        }
        const btnFilter = body.querySelector('#btnInsSoFilterStage');
        if (btnFilter && sel && sel.kind === 'stage') {
          btnFilter.addEventListener('click', () => {
            ui.stageFilter = ui.stageFilter === sel.id ? null : sel.id;
            Router.refreshActive();
          });
        }
        const btnPhy = body.querySelector('#btnInsSoOpenPhysics');
        if (btnPhy) {
          btnPhy.addEventListener('click', () => Router.navigate('physics'));
        }
        const btnRev = body.querySelector('#btnInsSoOpenReview');
        if (btnRev) {
          btnRev.addEventListener('click', () => Router.navigate('review'));
        }
        const btnRerunStage = body.querySelector('[data-so-rerun-stage]');
        if (btnRerunStage) {
          btnRerunStage.addEventListener('click', () => {
            const stageName = btnRerunStage.getAttribute('data-so-rerun-stage');
            if (!stageName || (state.vcs && state.vcs.ciBusy)) return;
            const rep = currentSignoffReport();
            if (stageName === 'netcheck') {
              rerunS6WithSchematicRefresh(rep);
              return;
            }
            const target = (rep && rep.target) || (state.vcs && state.vcs.ciTarget) || 'pr-fast';
            const baseJobId = (!state.boardDirty && state.vcs && state.vcs.ciLastJobId && (!rep || !rep.target || rep.target === target))
              ? state.vcs.ciLastJobId
              : undefined;
            const runOpts = { target, stages: [stageName], triggerSource: 'manual' };
            if (baseJobId) runOpts.baseJobId = baseJobId;
            vcsRunCiPipeline(runOpts);
          });
        }
        const s6RerunBtns = body.querySelectorAll('[data-so-rerun-s6]');
        if (s6RerunBtns && s6RerunBtns.length > 0) {
          const rep = currentSignoffReport();
          s6RerunBtns.forEach((btn) => {
            btn.addEventListener('click', () => rerunS6WithSchematicRefresh(rep));
          });
        }
        const stageLocBtns = body.querySelectorAll('.so-stage-locate-btn[data-stage-locate-fid]');
        if (stageLocBtns && stageLocBtns.length > 0) {
          const rep = currentSignoffReport();
          const allFindings = collectFindings(rep).all;
          const byId = new Map(allFindings.map((item) => [item._fid, item]));
          stageLocBtns.forEach((btn) => {
            btn.addEventListener('click', (ev) => {
              ev.stopPropagation();
              const fid = btn.getAttribute('data-stage-locate-fid');
              const finding = byId.get(fid);
              if (finding) locateSignoffFindingInEda(finding);
            });
          });
        }
      },
    });

    return {
      resolveDeps,
      resetDeps,
      getDynamicTargetOptions,
      findingCode,
      findingRuleName,
    };
  })();
