  // ===== Sign-off Workspace (owned by @signoff) =====
  // Implements EDS §4.4 graded verdicts, StageCards S0-S5, blockers-first findings with
  // blocking-reason labels & deep links to 审查 / 物理, MetricAtom Inspector, PrimaryAction
  // state machine (运行签核 -> 定位首个阻断项 -> 导出签核报告), and secondary menu for CI templates.
  (() => {
    const STAGE_LABELS = {
      'S0:integrity': '完整性校验',
      'S6:netcheck': '原理图到 PCB 网络一致性',
      'S1:bom_netlist': '物料审核',
      'S2:semantic_diff': '语义 Diff',
      'S3:physics': '物理签核',
      'S4:constraints': '项目规则校验',
      'S5:native_drc': '原生 DRC',
    };

    const STAGE_SHORT_TITLES = {
      'S0:integrity': 'S0 完整性',
      'S6:netcheck': '原理图到 PCB 网络一致性',
      'S1:bom_netlist': 'S1 BOM/网表',
      'S2:semantic_diff': 'S2 语义 Diff',
      'S3:physics': 'S3 物理签核',
      'S4:constraints': 'S4 项目规则校验',
      'S5:native_drc': 'S5 原生 DRC',
    };

    function getDynamicTargetOptions() {
      const seen = new Set();
      const out = [];
      const pushTgt = (val, desc) => {
        if (!val || seen.has(val)) return;
        seen.add(val);
        const lbl = CHECK_TARGET_LABELS[val] || (desc ? (val + ' · ' + desc) : val);
        out.push({ value: val, label: lbl });
      };
      Object.keys(CHECK_TARGET_LABELS).forEach(name => pushTgt(name));
      const mfTargets = state.vcs && state.vcs.manifestTargets;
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
        if (S0_RULE_LABELS[rid]) return S0_RULE_LABELS[rid] + ' (' + rid + ')';
        if (rid.startsWith('FORMAT_')) return '格式审计 · ' + rid;
        return rid;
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
      GATE_MAX_IR_DROP_MV: { key: 'worst_ir_drop_mv', label: '最大压降', unit: 'mV', digits: 2, kind: 'absolute' },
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
      CONSTRAINT_MIN_TRACE_WIDTH: { key: null, label: '实测线宽', unit: 'mm', digits: 3, kind: 'absolute' },
      CONSTRAINT_EDGE_CLEARANCE: { key: null, label: '实测间距', unit: 'mm', digits: 3, kind: 'absolute' },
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
        const milPerMm = typeof MIL_PER_MM === 'number' ? MIL_PER_MM : 39.37007874;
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

    // Standalone, read-only geometry checks. A page switch only reads a finished snapshot.
    const gateNames = {padcheck:'焊盘检查', dfm:'可制造性检查'};
    let gateView = null;
    let gateHost = null;

    const DFM_GATE_SPECS_ZH = {
      D001: {
        name: '异网铜间距不足或同封装焊盘短路',
        unit: 'mm',
        op: 'min',
        why: '异网铜距过小或同封装内异网焊盘重叠会在蚀刻或回流焊时发生桥连短路。',
        fix: '拉开异网走线、过孔与焊盘间距并重建铺铜，或检查同封装焊盘网络映射。',
      },
      D002: {
        name: '走线宽度低于最小线宽',
        unit: 'mm',
        op: 'min',
        why: '过细走线在蚀刻公差下易发生侧蚀断线，或引起额外直流压降与发热。',
        fix: '将该段走线加宽至全局或网络最小线宽要求以上。',
      },
      D003: {
        name: '铜皮或过孔距板边过近',
        unit: 'mm',
        op: 'min',
        why: '走线、过孔或焊盘距板边过近，在数控铣刀或 V 割分板时易产生露铜毛刺或板边分层短路。',
        fix: '将靠近板边的过孔、走线或焊盘向板内平移，或加大铺铜内缩距离后重建铺铜。',
      },
      D004: {
        name: '多焊盘网络未完全连通',
        unit: '组',
        op: 'max',
        why: '同一网络存在孤立焊盘组或仅有空覆铜框未实际填充铜皮，制板后会导致开路。',
        fix: '补齐走线/过孔并在焊盘所在铜层重建铺铜，确认真实铜皮覆盖焊盘。',
      },
      D005: {
        name: '板框缺失或外轮廓退化',
        unit: 'mm',
        op: 'min',
        boardGlobal: true,
        noLocateReason: '板框缺失或退化属于全板级外形检查项，无单一局部违规坐标',
        why: '缺少闭合板框或轮廓尺寸过小会导致板厂无法识别有效加工外形。',
        fix: '在板框层绘制连续闭合且无自交的板外形轮廓。',
      },
      D006: {
        name: '参考地网络缺少覆铜平面',
        unit: '处',
        op: 'min',
        boardGlobal: true,
        noLocateReason: '全板参考地覆铜检查属于全板级规则，无单一局部违规坐标',
        why: '缺少参考地平面覆铜会显著拉长高频信号回流路径，加剧地弹噪声与电磁辐射。',
        fix: '在对应铜层为参考地网络添加覆铜区域并执行重建铺铜。',
      },
      D007: {
        name: '金属化焊盘未分配网络',
        unit: '个',
        op: 'zero',
        why: '未标注悬空的金属化焊盘缺少网络归属，可能掩盖原理图漏连问题。',
        fix: '同步原理图网表恢复焊盘网络；确需悬空的引脚请在原理图中放置不连接标记。',
      },
      D008: {
        name: '过孔外径或钻孔超出工艺范围',
        unit: 'mm',
        op: 'range',
        why: '过孔外径超出常规工艺范围或钻孔不小于外径，会导致孔环失效或触发特种工艺加价。',
        fix: '将过孔外径与钻孔调整至常规制板工艺范围，并保持外径显著大于钻孔。',
      },
      D009: {
        name: '金属化钻孔孔径低于制板下限',
        unit: 'mm',
        op: 'min',
        why: '过小钻孔会显著增加钻头断刀与孔壁电镀空洞风险，超出常规经济钻孔能力。',
        fix: '将过孔或插件焊盘的钻孔直径放大至 0.30 mm（12 mil）及以上。',
      },
      D010: {
        name: '过孔或焊盘孔环宽度不足',
        unit: 'mm',
        op: 'min',
        why: '孔环过窄在机械钻孔对位偏移时易发生破环断铜，造成层间导通失效。',
        fix: '增大过孔或插件焊盘外径，或适当减小钻孔直径以留足孔环。',
      },
      D011: {
        name: '丝印文字压盖露铜焊盘',
        unit: 'mm²',
        op: 'zero',
        why: '丝印油墨印在露铜焊盘上会阻碍焊锡润湿导致虚焊，裁切后也会使字符残缺。',
        fix: '平移或缩小丝印文字，使其避开露铜焊盘开窗区域。',
      },
      D012: {
        name: '同网走线存在锐角折弯',
        unit: '°',
        op: 'min',
        why: '小于 45° 的尖锐走线夹角容易在蚀刻时积聚药水产生酸角过蚀。',
        fix: '将该拐点改为 45° 斜角倒角或圆弧走线过渡。',
      },
      D013: {
        name: '同面器件封装体轮廓重叠',
        unit: 'mm²',
        op: 'zero',
        why: '同面相邻器件实体轮廓重叠会在贴片和焊接时发生机械干涉。',
        fix: '拉开重叠器件摆放间距或调整旋转朝向。',
      },
      D014: {
        name: '器件封装体超出板框边界',
        unit: 'mm²',
        op: 'zero',
        why: '非板边伸出型器件越出板框在拼板分板或装壳时易受损。',
        fix: '将器件移回有效板框范围内；若为板边接口请确认结构伸出余量。',
      },
    };

    const PADCHECK_GATE_SPECS_ZH = {
      SHORT: { name: '异网焊盘铜皮间距不足/短路', unit: 'mm', op: 'min' },
      PAD_VIA: { name: '异网焊盘与过孔间距不足', unit: 'mm', op: 'min' },
      HOLE_PAD: { name: '异网钻孔距焊盘过近', unit: 'mm', op: 'min' },
      HOLE_HOLE: { name: '相邻钻孔孔壁间距不足', unit: 'mm', op: 'min' },
      SAME_NET_OVERLAP: { name: '不同器件同网焊盘重叠', unit: 'mm²', op: 'zero' },
      SAME_NET_GAP: { name: '不同器件同网焊盘过近', unit: 'mm', op: 'min' },
      MASK_MERGE: { name: '异网阻焊开窗桥连合并', unit: 'mm', op: 'min' },
      MASK_DAM: { name: '异网阻焊桥绿油宽度不足', unit: 'mm', op: 'min' },
      BODY: { name: '器件本体下存在异物露铜/未盖油过孔', unit: 'mm²', op: 'zero' },
      CUTOUT: { name: '焊盘侵入或贴近板内挖槽', unit: 'mm', op: 'min' },
      EDGE: { name: '焊盘铜皮距板边过近', unit: 'mm', op: 'min' },
      HOLE_EDGE: { name: '插件钻孔距板边过近', unit: 'mm', op: 'min' },
      TRACK_CLEAR: { name: '异网走线间距不足', unit: 'mm', op: 'min' },
      INTRA: { name: '同封装相邻引脚间距过窄', unit: 'mm', op: 'min' },
    };

    function normalizeGateFinding(row, kind, absIndex) {
      const r = row && typeof row === 'object' ? row : {};
      const m = r.metrics && typeof r.metrics === 'object' ? r.metrics : {};
      const code = String(r.code || r.rule_id || '').trim().toUpperCase();
      const spec = DFM_GATE_SPECS_ZH[code] || PADCHECK_GATE_SPECS_ZH[code] || null;
      const ruleSpec = code ? AppStore.getRuleSpec(code) : null;
      const ruleTitleZh = String(
        m.rule_name_zh || r.rule_name || (spec && spec.name) || (ruleSpec && ruleSpec.name) || ''
      ).trim();
      const ruleDisplay = ruleTitleZh && ruleTitleZh !== code
        ? (code ? (code + ' · ' + ruleTitleZh) : ruleTitleZh)
        : (code || gateNames[kind] || '检查项');

      const refs = extractFindingRefdesList(r);
      const nets = extractFindingNetList(r);
      const coords = extractFindingCoordsMm(r);
      const bboxMm = extractFindingBboxMm(r);
      const coordText = coords
        ? ('(' + coords[0].toFixed(2) + ', ' + coords[1].toFixed(2) + ' mm)')
        : '';
      const layerRaw = r.layer || m.layer || '';
      const layerDisp = layerRaw
        ? (typeof formatLayerDisplay === 'function' ? formatLayerDisplay(layerRaw) : String(layerRaw))
        : '';

      // Derive specific object ID (e.g. V1, R1.1, T3) even on legacy/untranslated findings
      let objectId = String(m.object_id || m.via_id || r.object_id || '').trim();
      const rawMsg = String(r.message || '').trim();
      if (!objectId) {
        const padMatches = rawMsg.match(/\b([A-Za-z_]+\d+\.[A-Za-z0-9_]+)\b/g);
        if (padMatches && padMatches.length > 0) {
          objectId = Array.from(new Set(padMatches)).join(' ↔ ');
        } else if (/\bvia\b|过孔/i.test(rawMsg)) {
          objectId = 'VIA#' + (absIndex + 1);
        } else if (/\btrack\b|走线/i.test(rawMsg)) {
          objectId = 'TRK#' + (absIndex + 1);
        } else if (refs.length > 0) {
          objectId = refs.join(' ↔ ');
        } else if (nets.length > 0 && !(spec && spec.boardGlobal)) {
          objectId = 'NET:' + nets.join('/');
        }
      }

      let subjectZh = String(m.subject_zh || r.subject_zh || '').trim();
      if (!subjectZh) {
        if (objectId && /^V\d+$|^VIA#/i.test(objectId)) {
          subjectZh = '过孔 ' + objectId + (nets[0] ? ('（网络 ' + nets[0] + '）') : '');
        } else if (objectId && /^T\d+$|^TRK#/i.test(objectId)) {
          subjectZh = '走线 ' + objectId + (nets[0] ? ('（网络 ' + nets[0] + '）') : '');
        } else if (objectId && objectId.includes('.')) {
          subjectZh = '焊盘 ' + objectId + (nets[0] ? ('（网络 ' + nets[0] + '）') : '');
        } else if (refs.length > 0) {
          subjectZh = '器件 ' + refs.join(' ↔ ');
        } else if (nets.length > 0) {
          subjectZh = '网络 ' + nets.join(' / ');
        }
      }

      // Derive measured vs threshold values & formatted string
      let measured = edsNum(m.measured_value != null ? m.measured_value : r.measured);
      let threshold = edsNum(m.threshold_value != null ? m.threshold_value : r.limit);
      let unit = String(m.unit || r.unit || (spec && spec.unit) || '').trim();
      let limitOp = String(m.limit_op || r.limit_op || (spec && spec.op) || '').trim();
      let measuredText = String(m.measured_text_zh || r.measured_text || '').trim();
      if (measured == null) {
        if (edsNum(m.edge_gap_mm) != null) { measured = Number(m.edge_gap_mm); unit = unit || 'mm'; limitOp = limitOp || 'min'; }
        else if (edsNum(m.gap_mm) != null) { measured = Number(m.gap_mm); unit = unit || 'mm'; limitOp = limitOp || 'min'; }
        else if (edsNum(m.width_mm) != null && code === 'D002') { measured = Number(m.width_mm); unit = unit || 'mm'; limitOp = limitOp || 'min'; }
        else if (edsNum(m.drill_mm) != null && code === 'D009') { measured = Number(m.drill_mm); unit = unit || 'mm'; limitOp = limitOp || 'min'; }
        else if (edsNum(m.annular_ring_mm) != null) { measured = Number(m.annular_ring_mm); unit = unit || 'mm'; limitOp = limitOp || 'min'; }
        else if (edsNum(m.angle_deg) != null) { measured = Number(m.angle_deg); unit = unit || '°'; limitOp = limitOp || 'min'; }
        else if (edsNum(m.pad_mm) != null && code === 'D008') { measured = Number(m.pad_mm); unit = unit || 'mm'; limitOp = limitOp || 'range'; }
        else if (edsNum(m.overlap_area_mm2) != null) { measured = Number(m.overlap_area_mm2); unit = unit || 'mm²'; limitOp = limitOp || 'zero'; }
        else if (edsNum(m.outside_area_mm2) != null) { measured = Number(m.outside_area_mm2); unit = unit || 'mm²'; limitOp = limitOp || 'zero'; }
      }
      if (threshold == null) {
        if (edsNum(m.threshold_mm) != null) threshold = Number(m.threshold_mm);
        else if (edsNum(m.threshold_deg) != null) threshold = Number(m.threshold_deg);
        else if (limitOp === 'zero') threshold = 0;
      }
      if (!measuredText && measured != null) {
        const digits = unit === '°' ? 1 : (unit === '个' || unit === '组' || unit === '处' ? 0 : 3);
        const mFmt = measured.toFixed(digits) + (unit ? (' ' + unit) : '');
        if (threshold != null) {
          const opSym = limitOp === 'min' ? '≥ ' : (limitOp === 'max' ? '≤ ' : (limitOp === 'zero' ? '= ' : ''));
          measuredText = '实测 ' + mFmt + ' / 阈值 ' + opSym + threshold.toFixed(digits) + (unit ? (' ' + unit) : '');
        } else if (code === 'D008' && edsNum(m.drill_mm) != null) {
          measuredText = '实测外径 ' + mFmt + '（钻孔 ' + Number(m.drill_mm).toFixed(3) + ' mm）';
        } else {
          measuredText = '实测 ' + mFmt;
        }
      }

      // Synthesize clear Chinese message if backend sent legacy English on known DFM/Padcheck rules
      let displayMessage = String(m.message_zh || '').trim();
      if (!displayMessage) {
        const hasCjk = /[\u4e00-\u9fff]/.test(rawMsg);
        if (hasCjk || !spec) {
          // Preserve raw message verbatim for custom/unknown rules (e.g. P1/P2) or already-Chinese text,
          // while appending coordinates & measured/threshold if missing from short Chinese text.
          displayMessage = rawMsg || ruleDisplay;
          if (hasCjk && spec) {
            const parts = [displayMessage];
            if (objectId && !displayMessage.includes(objectId)) parts.unshift('[' + objectId + ']');
            if (coordText && !displayMessage.includes('(')) parts.push('坐标 ' + coordText);
            if (measuredText && !displayMessage.includes('阈值') && !displayMessage.includes('要求')) parts.push(measuredText);
            displayMessage = parts.join(' · ');
          }
        } else {
          const who = subjectZh || objectId || (nets[0] ? ('网络 ' + nets[0]) : '目标图元');
          const where = coordText ? ('（坐标 ' + coordText + (layerDisp ? ('，' + layerDisp) : '') + '）') : (layerDisp ? ('（' + layerDisp + '）') : '');
          displayMessage = who + where + '：' + (ruleTitleZh || code) + (measuredText ? ('（' + measuredText + '）') : '') + '。';
        }
      }

      const isBoardGlobal = Boolean(
        (m.location_scope === 'board_global' || (spec && spec.boardGlobal)) && !coords && !bboxMm && refs.length === 0
      );
      const noLocateReasonZh = String(
        m.no_locate_reason_zh || (spec && spec.noLocateReason) || (isBoardGlobal ? '全板级检查项，无单一局部违规坐标' : '当前条目未携带物理坐标')
      ).trim();
      const rawWhyZh = String(m.why_zh || r.why || (spec && spec.why) || (ruleSpec && ruleSpec.why) || '').trim();
      const whyZh = typeof stripStandardCitations === 'function' ? stripStandardCitations(rawWhyZh) : rawWhyZh;
      const fixZh = String(m.fix_zh || r.fix_hint || (spec && spec.fix) || (ruleSpec && ruleSpec.fix_hint) || (/[\u4e00-\u9fff]/.test(String(r.fix || '')) ? r.fix : '') || '').trim();
      const sev = String(r.severity || 'warning').toLowerCase();
      const fid = 'gate_' + kind + '_' + absIndex + '_' + (code || 'item');

      return Object.assign({}, r, {
        _fid: fid,
        _gateIndex: absIndex,
        rule_id: code || r.code || kind.toUpperCase(),
        rule_name: ruleDisplay,
        ruleTitleZh,
        headline: displayMessage,
        displayMessage,
        objectId,
        subject_zh: subjectZh || undefined,
        coordText,
        x_mm: coords ? coords[0] : null,
        y_mm: coords ? coords[1] : null,
        bbox_mm: bboxMm || undefined,
        net: nets.join(', '),
        nets,
        refdes: refs.join(', '),
        refdes_list: refs,
        layer: layerRaw || null,
        layerDisp,
        measured,
        limit: threshold,
        limit_op: limitOp || undefined,
        unit: unit || undefined,
        measured_text: measuredText || undefined,
        why: whyZh || undefined,
        fix_hint: fixZh || r.fix || undefined,
        stage: 'S4:constraints',
        blocks_signoff: sev === 'error',
        location_scope: isBoardGlobal ? 'board_global' : 'point',
        isBoardGlobal,
        noLocateReasonZh,
      });
    }

    function gateSource() {
      if (state.boardToken) return {board_token:state.boardToken};
      return state.vcs.boardPath ? {board_path:state.vcs.boardPath} : null;
    }

    function gateCurrent(run) {
      return gateView === run && JSON.stringify(gateSource()) === run.source;
    }

    function renderGeometryGates() {
      const source = gateSource();
      if (gateView && !gateCurrent(gateView)) {
        gateView.controller?.abort();
        gateView = null;
      }
      if (!source) return '';
      return '<section class="so-section" data-so-geometry>' +
        '<div class="so-section-head"><h3 class="so-section-title">单项制板检查</h3>' +
        '<div class="so-gate-actions"><button type="button" class="btn btn-xs" data-gate-run="padcheck">焊盘检查</button>' +
        '<button type="button" class="btn btn-xs" data-gate-run="dfm">可制造性检查 (DFM)</button></div></div>' +
        '<div class="so-section-sub">' + (source.board_token ? '使用已同步的 PCB' : '使用工程板文件') +
        '，单独运行；点击任意条目可展开规则说明并在右侧查看详情，点击「定位 / 跳转 EDA」可在画布聚焦。</div>' +
        '<div data-gate-bar></div><div data-gate-status role="status"></div><div data-gate-list></div></section>';
    }

    async function expandAllGateRows(run) {
      if (!run || run.busy || !gateCurrent(run)) return;
      if (run.localRows) {
        run.showAllLocal = true;
        run.rows = run.localRows.slice();
        run.page = 0;
        run.result = Object.assign({}, run.result, { page_size: run.localRows.length || 1 });
        paintGeometryGate();
        return;
      }
      const source = gateSource();
      if (!source) return;
      run.busy = run.reading = true;
      run.message = '正在加载全部检查项…';
      run.controller = new AbortController();
      paintGeometryGate();
      try {
        const full = await bridgeRequest('/api/v1/gate/' + run.kind, 'POST', {
          ...source,
          paged: false,
        }, { signal: run.controller.signal, timeoutMs: 120000 });
        if (!gateCurrent(run)) return;
        const allRows = Array.isArray(full && full.findings) ? full.findings : [];
        run.localRows = allRows;
        run.showAllLocal = true;
        run.page = 0;
        run.rows = allRows;
        run.result = Object.assign({}, full, {
          page_id: null,
          page_size: allRows.length || 1,
          findings_slice: { total: allRows.length, offset: 0, limit: allRows.length, returned: allRows.length, truncated: false },
        });
        run.message = '';
      } catch (err) {
        run.message = (err && err.message) || '展开全部检查项失败。';
      } finally {
        run.busy = run.reading = false;
        run.controller = null;
        paintGeometryGate();
      }
    }

    function paintGeometryGate() {
      if (!gateHost?.isConnected) return;
      const run = gateView;
      const bar = gateHost.querySelector('[data-gate-bar]');
      const status = gateHost.querySelector('[data-gate-status]');
      const list = gateHost.querySelector('[data-gate-list]');
      gateHost.querySelectorAll('[data-gate-run]').forEach(b => { b.disabled = !!run?.busy; });
      if (!run || !gateCurrent(run)) return;
      if (run.busy && !run.reading) {
        ProgressiveRunner.paint(bar, run.progress || {current_label_zh:gateNames[run.kind]}, {
          onCancel:() => run.controller?.abort(),
        });
      } else {
        ProgressiveRunner.paint(bar, null);
      }
      status.textContent = run.message || '';
      if (!run.result) {
        list.innerHTML = '';
        return;
      }
      const r = run.result;
      const counts = r.summary || {};
      const rows = Array.isArray(run.rows) ? run.rows : [];
      const total = r.findings_slice?.total ?? (run.localRows ? run.localRows.length : (Array.isArray(r.findings) ? r.findings.length : rows.length));
      const size = run.showAllLocal ? (total || 1) : (r.page_size || Math.max(total, rows.length, 1));
      const start = run.showAllLocal ? 0 : (run.page * size);
      const pages = run.showAllLocal ? 1 : Math.max(1, Math.ceil(total / size));
      const remaining = Math.max(0, total - rows.length);
      const label = r.runnable === false ? '条件不足' : (r.passed ? '无阻断项' : '存在阻断项');
      const errCount = counts.errors != null
        ? Number(counts.errors)
        : rows.filter((x) => String((x && x.severity) || '').toLowerCase() === 'error').length;
      const warnCount = counts.warnings != null
        ? Number(counts.warnings)
        : rows.filter((x) => /^warn/i.test(String((x && x.severity) || ''))).length;

      let html = '<div class="so-gate-summary-bar">' +
        '<div class="so-gate-actions" style="margin:0;">' +
          '<strong>' + escapeHtml(gateNames[run.kind] + ' · ' + label) + '</strong>' +
          '<span class="so-verdict-chip' + (errCount > 0 ? ' is-fail' : '') + '">错误 ' + errCount + '</span>' +
          '<span class="so-verdict-chip' + (warnCount > 0 ? ' is-warn' : '') + '">警告 ' + warnCount + '</span>' +
          '<span class="so-verdict-chip mono">共 ' + total + ' 项（当前显示 ' + rows.length + ' 项）</span>' +
          (counts.score != null ? '<span class="so-verdict-chip mono">DFM 评分 ' + Number(counts.score) + ' / 100</span>' : '') +
        '</div>' +
        '<div class="so-gate-summary-right">' +
          (remaining > 0
            ? '<button class="btn btn-xs btn-primary" type="button" data-gate-expand-all' + (run.busy ? ' disabled' : '') + '>展开全部（共 ' + total + ' 项，还有 ' + remaining + ' 项）</button>'
            : '') +
          '<button class="btn btn-xs btn-ghost" type="button" data-gate-toggle-collapse aria-expanded="' + String(!ui.gateResultsCollapsed) + '" title="' + (ui.gateResultsCollapsed ? '展开制板检查结果明细' : '收起制板检查结果明细') + '">' +
            (ui.gateResultsCollapsed ? '展开 ▾' : '收起 ▴') +
          '</button>' +
        '</div>' +
      '</div>' +
      '<div class="so-gate-results-body' + (ui.gateResultsCollapsed ? ' is-collapsed' : '') + '">';

      if (pages > 1 && (r.page_id || (run.localRows && !run.showAllLocal))) {
        html += '<div class="so-gate-actions"><button class="btn btn-xs" type="button" data-gate-prev' +
          (run.busy || !run.page ? ' disabled' : '') + '>上一页</button>' +
          '<label>第 <input type="number" class="num-input" min="1" max="' + pages +
          '" value="' + (run.page+1) + '" data-gate-page' + (run.busy ? ' disabled' : '') + '> / ' + pages +
          ' 页</label><button class="btn btn-xs" type="button" data-gate-next' +
          (run.busy || run.page+1>=pages ? ' disabled' : '') + '>下一页</button></div>';
      }

      const names = {error:'错误',warning:'警告',warn:'警告',info:'提示'};
      const normalizedRows = rows.map((row, i) => normalizeGateFinding(row, run.kind, start + i));
      run.normalizedRows = normalizedRows;

      if (normalizedRows.length === 0) {
        html += '<div class="so-pass-notice"><span>✓ ' + escapeHtml(gateNames[run.kind]) + '全部通过，未发现违规或警告项。</span><span class="mono">0 错误 · 0 警告</span></div>';
      } else {
        html += '<div class="so-gate-rows">' + normalizedRows.map((norm, i) => {
          const sev = String(norm.severity || 'warning').toLowerCase();
          const rowCls = sev === 'error' ? 'is-blocker' : (sev === 'info' ? 'is-info' : 'is-warn');
          const badgeLvl = sev === 'error' ? 'fail' : (sev === 'info' ? 'pass' : 'warn');
          const sevName = names[sev] || norm.severity || '警告';
          const isSel = ui.gateSelectedId === norm._fid || (AppStore.selection && AppStore.selection.id === norm._fid);
          const canLoc = canCrossProbeFinding(norm);
          const metaTokens = [
            norm.objectId ? ('对象 ' + norm.objectId) : '',
            norm.nets && norm.nets.length ? ('网络 ' + norm.nets.join('/')) : '',
            norm.layerDisp ? ('层 ' + norm.layerDisp) : '',
            norm.coordText ? ('坐标 ' + norm.coordText) : (norm.isBoardGlobal ? '范围 全板级（无局部坐标）' : ''),
            norm.measured_text || '',
          ].filter(Boolean);

          const actionHtml = canLoc
            ? '<button type="button" class="btn btn-xs so-gate-locate-btn" data-gate-locate="' + i + '" title="在 PCB 画布聚焦并跳转定位到该坐标/对象">定位 / 跳转 EDA</button>'
            : '<span class="so-verdict-chip" title="' + escapeHtml(norm.noLocateReasonZh) + '">全板级 · 无局部坐标</span>';

          const detailHtml = isSel && (norm.why || norm.fix_hint)
            ? '<div class="so-gate-row-detail">' +
                (norm.why ? '<div><strong>规则说明：</strong>' + escapeHtml(norm.why) + '</div>' : '') +
                (norm.fix_hint ? '<div><strong>整改建议：</strong>' + escapeHtml(norm.fix_hint) + '</div>' : '') +
              '</div>'
            : '';

          return '<div class="so-gate-row ' + rowCls + (isSel ? ' selected' : '') + '" data-gate-row="' + i + '" data-fid="' + escapeHtml(norm._fid) + '" tabindex="0" role="button">' +
            '<div class="so-finding-head">' +
              '<div class="so-finding-title">' +
                '<strong class="mono">' + (start + i + 1) + ' · ' + escapeHtml(sevName + ' ' + (norm.code || norm.rule_id)) + '</strong>' +
                (norm.ruleTitleZh ? '<span>' + escapeHtml(norm.ruleTitleZh) + '</span>' : '') +
                (norm.objectId ? '<span class="so-verdict-chip mono">' + escapeHtml(norm.objectId) + '</span>' : '') +
                (norm.coordText ? '<span class="so-verdict-chip mono">' + escapeHtml(norm.coordText) + '</span>' : '') +
              '</div>' +
              '<span class="so-finding-links">' + actionHtml + '</span>' +
            '</div>' +
            '<div class="so-finding-msg">' + escapeHtml(norm.displayMessage) + '</div>' +
            (metaTokens.length > 0 ? '<div class="so-finding-foot"><span class="so-finding-meta">' + escapeHtml(metaTokens.join(' · ')) + '</span></div>' : '') +
            detailHtml +
          '</div>';
        }).join('') + '</div>';
      }

      if (remaining > 0) {
        html += '<div class="so-gate-actions"><button class="btn btn-xs" type="button" data-gate-expand-all' +
          (run.busy ? ' disabled' : '') + '>展开全部（共 ' + total + ' 项，还有 ' + remaining + ' 项）</button></div>';
      }
      html += '</div>';

      list.innerHTML = html;
      const toggleGateBtn = typeof list.querySelector === 'function' ? list.querySelector('[data-gate-toggle-collapse]') : null;
      if (toggleGateBtn) {
        toggleGateBtn.onclick = () => {
          ui.gateResultsCollapsed = !ui.gateResultsCollapsed;
          const bodyEl = typeof list.querySelector === 'function' ? list.querySelector('.so-gate-results-body') : null;
          if (bodyEl && bodyEl.classList) bodyEl.classList.toggle('is-collapsed', ui.gateResultsCollapsed);
          toggleGateBtn.setAttribute('aria-expanded', String(!ui.gateResultsCollapsed));
          toggleGateBtn.textContent = ui.gateResultsCollapsed ? '展开 ▾' : '收起 ▴';
        };
      }
      const prev = list.querySelector('[data-gate-prev]');
      const next = list.querySelector('[data-gate-next]');
      const jump = list.querySelector('[data-gate-page]');
      if (prev) prev.onclick = () => loadGatePage(run,run.page-1);
      if (next) next.onclick = () => loadGatePage(run,run.page+1);
      if (jump) jump.onchange = () => {
        const n = Number(jump.value);
        if (Number.isInteger(n) && n >= 1 && n <= pages) loadGatePage(run,n-1);
        else jump.value = String(run.page+1);
      };
      list.querySelectorAll('[data-gate-expand-all]').forEach((btn) => {
        btn.onclick = () => expandAllGateRows(run);
      });
      list.querySelectorAll('.so-gate-locate-btn[data-gate-locate]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const idx = Number(btn.getAttribute('data-gate-locate'));
          const norm = normalizedRows[idx];
          if (norm) {
            ui.gateSelectedId = norm._fid;
            AppStore.select({ ws: 'signoff', kind: 'check_finding', id: norm._fid, item: norm, label: norm.rule_name });
            locateSignoffFindingInEda(norm);
          }
        });
      });
      list.querySelectorAll('.so-gate-row[data-gate-row]').forEach((rowEl) => {
        const idx = Number(rowEl.getAttribute('data-gate-row'));
        const norm = normalizedRows[idx];
        if (!norm) return;
        const pickRow = () => {
          const selectedFid = norm._fid;
          ui.gateSelectedId = selectedFid;
          AppStore.select({ ws: 'signoff', kind: 'check_finding', id: selectedFid, item: norm, label: norm.rule_name });
          if (typeof WorkspaceLayout !== 'undefined' && WorkspaceLayout && typeof WorkspaceLayout.setCollapsed === 'function' && WorkspaceLayout.collapsed()) {
            WorkspaceLayout.setCollapsed(false);
          }
          paintGeometryGate();
          const allRows = typeof list.querySelectorAll === 'function'
            ? Array.from(list.querySelectorAll('.so-gate-row[data-gate-row]'))
            : [];
          const restoredRow = allRows.find((el) => typeof el.getAttribute === 'function' && el.getAttribute('data-fid') === selectedFid)
            || allRows[idx]
            || (typeof list.querySelector === 'function' ? list.querySelector('.so-gate-row[data-gate-row="' + idx + '"]') : null);
          if (restoredRow && typeof restoredRow.focus === 'function') {
            try {
              restoredRow.focus({ preventScroll: true });
            } catch (_focusErr) {
              restoredRow.focus();
            }
          }
        };
        rowEl.addEventListener('click', (ev) => {
          if (ev.target && ev.target.closest('.so-gate-locate-btn')) return;
          pickRow();
        });
        rowEl.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter' || ev.key === ' ') {
            ev.preventDefault();
            pickRow();
          }
        });
      });
    }

    async function loadGatePage(run, index) {
      if (run.busy || !gateCurrent(run) || index === run.page) return;
      if (run.localRows) {
        const size = run.result.page_size;
        run.rows = run.localRows.slice(index * size, (index+1) * size);
        run.page = index;
        paintGeometryGate();
        return;
      }
      run.busy = run.reading = true;
      run.message = '正在读取结果页…';
      run.controller = new AbortController();
      paintGeometryGate();
      try {
        const reply = await bridgeRequest('/api/v1/results/page','POST',{
          ...gateSource(), kind:run.kind, page_id:run.result.page_id, index,
        },{signal:run.controller.signal,timeoutMs:30000});
        if (!gateCurrent(run)) return;
        if (reply.page_id !== run.result.page_id || reply.index !== index || !Array.isArray(reply.items)) {
          throw new Error('未能读取该页，请重新检查。');
        }
        run.rows = reply.items;
        run.page = index;
        run.message = '';
      } catch (err) {
        run.message = err.message || '未能读取该页。';
      } finally {
        run.busy = run.reading = false;
        run.controller = null;
        paintGeometryGate();
      }
    }

    async function runGeometryGate(kind) {
      const source = gateSource();
      if (!source || gateView?.busy || !gateNames[kind]) return;
      ui.gateResultsCollapsed = false;
      const run = {kind, source:JSON.stringify(source), busy:true, controller:new AbortController(), page:0};
      gateView = run;
      paintGeometryGate();
      try {
        const result = await ProgressiveRunner.run({
          endpoint:'/api/v1/gate/' + kind, payload:{...source,paged:true},
          signal:run.controller.signal, timeoutMs:120000,
          onProgress: p => {
            if (!gateCurrent(run)) { run.controller?.abort(); return; }
            run.progress = p;
            paintGeometryGate();
          },
        });
        if (!gateCurrent(run)) return;
        const rows = result.findings || [];
        // Keep the DOM bounded even when a legacy server sends all findings.
        if (!result.page_id && rows.length > 100) {
          run.localRows = rows;
          run.result = {...result, page_size:100};
          run.rows = rows.slice(0,100);
        } else {
          run.result = result;
          run.rows = rows;
        }
      } catch (err) {
        run.message = err.cancelled || run.controller.signal.aborted
          ? '已取消' + gateNames[kind] + '。' : (err.message || '检查失败。');
      } finally {
        run.busy = false;
        run.controller = null;
        paintGeometryGate();
      }
    }

    function bindGeometryGates(panel) {
      gateHost = panel.querySelector('[data-so-geometry]');
      if (!gateHost) return;
      gateHost.querySelectorAll('[data-gate-run]').forEach(b => {
        b.onclick = () => runGeometryGate(b.dataset.gateRun);
      });
      paintGeometryGate();
    }


    function classifyCollision3DCategory(f) {
      const m = f && f.metrics && typeof f.metrics === 'object' ? f.metrics : null;
      if (m && m.category && ['overlap', 'contact', 'missing_model', 'unmapped'].includes(String(m.category))) {
        return String(m.category);
      }
      const code = String((f && (f.code || f.rule_id)) || '').toUpperCase().replace(/^COLLISION3D_/, '');
      if (code === 'INTERSECTION') return 'overlap';
      if (code === 'NO_3D_MODEL') return 'missing_model';
      if (code === 'UNMAPPED') return 'unmapped';
      return 'contact'; // TOUCH, HEIGHT, OUT_OF_BOARD
    }

    function normalizeCollision3DFinding(f, idx) {
      const r = f && typeof f === 'object' ? f : {};
      const m = r.metrics && typeof r.metrics === 'object' ? r.metrics : {};
      const code = String(r.code || r.rule_id || 'COLLISION3D').toUpperCase().replace(/^COLLISION3D_/, '');
      const category = classifyCollision3DCategory(r);
      const refs = extractFindingRefdesList(r);
      const coords = extractFindingCoordsMm(r);
      const loc3 = Array.isArray(r.location_mm) && r.location_mm.length >= 3 && edsNum(r.location_mm[2]) != null
        ? Number(r.location_mm[2])
        : (edsNum(m.z_mm) != null ? Number(m.z_mm) : null);
      const coordText = coords
        ? ('(' + coords[0].toFixed(2) + ', ' + coords[1].toFixed(2) + (loc3 != null ? (', ' + loc3.toFixed(2)) : '') + ' mm)')
        : '';

      const catTitles = {
        overlap: '实体交叠干涉',
        contact: '安全间距/接触告警',
        missing_model: '3D 模型缺失/未绑定',
        unmapped: '未归属实体',
      };
      const codeTitles = {
        INTERSECTION: '三维实体交叠穿透',
        TOUCH: '三维表面零间隙接触',
        HEIGHT: m.kind === 'sink' ? '器件三维模型下沉侵入板面' : '器件三维模型悬空浮高',
        OUT_OF_BOARD: '器件三维外壳超出板边',
        NO_3D_MODEL: m.reason === 'not-exported' ? '已绑 3D 模型未导出实体' : '器件未绑定 3D 模型',
        UNMAPPED: '独立未归属 3D 实体网格',
      };
      const titleZh = codeTitles[code] || catTitles[category] || code;
      let msgZh = String(m.message_zh || '').trim();
      if (!msgZh) {
        const rawMsg = String(r.message || r.headline || '').trim();
        if (/[\u4e00-\u9fff]/.test(rawMsg)) {
          msgZh = rawMsg;
        } else if (code === 'INTERSECTION') {
          const vol = edsNum(m.shared_volume_mm3);
          msgZh = '器件 ' + (refs.join(' 与 ') || '实体') + ' 发生三维实体交叠穿透' +
            (coordText ? ('，位置 ' + coordText) : '') +
            (vol != null ? ('，共享干涉体积约 ' + vol.toFixed(4) + ' mm³') : '') + '。';
        } else if (code === 'TOUCH') {
          msgZh = '器件 ' + (refs.join(' 与 ') || '实体') + ' 三维外壳表面接触或装配间隙不足' +
            (coordText ? ('，位置 ' + coordText) : '') + '。';
        } else if (code === 'HEIGHT') {
          const clr = edsNum(m.clearance_mm);
          msgZh = '器件 ' + (refs[0] || '') + (m.kind === 'sink'
            ? (' 下沉侵入板面 ' + (clr != null ? Math.abs(clr).toFixed(3) + ' mm' : ''))
            : (' 悬空浮高 ' + (clr != null ? clr.toFixed(3) + ' mm' : ''))) +
            (coordText ? ('，位置 ' + coordText) : '') + '。';
        } else if (code === 'OUT_OF_BOARD') {
          const ov = edsNum(m.overhang_mm);
          msgZh = '器件 ' + (refs[0] || '') + ' 三维外壳超出板框边界' +
            (ov != null ? (' ' + ov.toFixed(3) + ' mm') : '') +
            (coordText ? ('，位置 ' + coordText) : '') + '。';
        } else if (code === 'NO_3D_MODEL') {
          msgZh = '器件 ' + (refs[0] || '') + (m.reason === 'not-exported'
            ? ' 已登记 3D 模型标识，但导出网格中未找到对应实体'
            : ' 未绑定 3D 模型，未纳入三维干涉覆盖') +
            (coordText ? ('（坐标 ' + coordText + '）') : '') + '。';
        } else if (code === 'UNMAPPED') {
          const sid = m.solid_id != null ? ('#' + m.solid_id) : '';
          msgZh = '独立 3D 实体网格 ' + sid + ' 未能归属到任何已贴装器件' +
            (coordText ? ('（中心 ' + coordText + '）') : '') + '。';
        } else {
          msgZh = rawMsg || titleZh;
        }
      }
      const fixZh = String(m.fix_zh || r.fix_hint || (/[\u4e00-\u9fff]/.test(String(r.fix || '')) ? r.fix : '') || '').trim();
      const sev = String(r.severity || 'warning').toLowerCase();
      return Object.assign({}, r, {
        _fid: r._fid || ('c3d_' + idx + '_' + code),
        _c3dIdx: idx,
        _category: category,
        _categoryLabelZh: catTitles[category] || category,
        code,
        rule_id: 'COLLISION3D_' + code,
        rule_name: code + ' · ' + titleZh,
        titleZh,
        headline: msgZh,
        displayMessage: msgZh,
        coordText,
        x_mm: coords ? coords[0] : null,
        y_mm: coords ? coords[1] : null,
        refdes: refs.join(', '),
        refdes_list: refs,
        fix_hint: fixZh || r.fix || undefined,
        blocks_signoff: sev === 'error',
      });
    }

    function summarizeCollision3D(res) {
      const r = res && typeof res === 'object' ? res : {};
      const sum = r.summary && typeof r.summary === 'object' ? r.summary : {};
      const rawFindings = Array.isArray(r.findings) ? r.findings : [];
      const normalized = rawFindings.map((f, idx) => normalizeCollision3DFinding(f, idx));
      const buckets = {
        overlap: normalized.filter((f) => f._category === 'overlap'),
        contact: normalized.filter((f) => f._category === 'contact'),
        missing_model: normalized.filter((f) => f._category === 'missing_model'),
        unmapped: normalized.filter((f) => f._category === 'unmapped'),
      };
      const cc = (r.category_counts && typeof r.category_counts === 'object')
        ? r.category_counts
        : (sum.category_counts && typeof sum.category_counts === 'object' ? sum.category_counts : null);

      const overlapCount = buckets.overlap.length || (cc && edsNum(cc.overlap) != null ? Number(cc.overlap) : 0);
      const contactCount = buckets.contact.length || (cc && edsNum(cc.contact) != null ? Number(cc.contact) : 0);
      const missingRefsTotal = (Array.isArray(r.missing_model_refs) ? r.missing_model_refs.length : 0)
        + (Array.isArray(r.not_exported_refs) ? r.not_exported_refs.length : 0);
      const missingModelCount = buckets.missing_model.length
        || (cc && edsNum(cc.missing_model) != null ? Number(cc.missing_model) : missingRefsTotal);
      const unmappedCount = buckets.unmapped.length
        || (cc && edsNum(cc.unmapped) != null
            ? Number(cc.unmapped)
            : (Array.isArray(r.unmapped_solid_ids) ? r.unmapped_solid_ids.length : (edsNum(sum.unmapped_solids) || 0)));

      const noModelSubCount = Array.isArray(r.missing_model_refs)
        ? r.missing_model_refs.length
        : (edsNum(sum.missing_no_model) != null
            ? Number(sum.missing_no_model)
            : buckets.missing_model.filter((f) => f.metrics && f.metrics.reason === 'no-model').length);
      const notExportedSubCount = Array.isArray(r.not_exported_refs)
        ? r.not_exported_refs.length
        : (edsNum(sum.missing_not_exported) != null
            ? Number(sum.missing_not_exported)
            : buckets.missing_model.filter((f) => f.metrics && f.metrics.reason === 'not-exported').length);

      const covRaw = edsNum(r.coverage_ratio != null ? r.coverage_ratio : sum.coverage_ratio);
      const totalComps = edsNum(r.total_components != null ? r.total_components : sum.components);
      const coveredComps = edsNum(r.covered_components != null ? r.covered_components : sum.matched);
      let covPctNum = covRaw != null
        ? Math.round(covRaw <= 1 ? covRaw * 100 : covRaw)
        : (totalComps != null && totalComps > 0 && coveredComps != null
            ? Math.round((coveredComps / totalComps) * 100)
            : (missingModelCount === 0 ? 100 : null));
      if (covPctNum != null) covPctNum = Math.max(0, Math.min(100, covPctNum));
      const covPctText = covPctNum != null ? (covPctNum + '%') : '—';

      const labels = {
        overlap: '实体交叠干涉 ' + overlapCount + ' 项',
        contact: '安全间距/接触告警 ' + contactCount + ' 项',
        missing_model: '3D 模型缺失/未绑定 ' + missingModelCount + ' 项（模型覆盖率 ' + covPctText + '）',
        unmapped: '未归属实体 ' + unmappedCount + ' 个',
      };
      return {
        normalized,
        buckets,
        overlapCount,
        contactCount,
        missingModelCount,
        unmappedCount,
        noModelSubCount,
        notExportedSubCount,
        totalComps,
        coveredComps,
        covPctNum,
        covPctText,
        labels,
      };
    }

    async function runCollision3DCheck() {
      if (ui.collision3dBusy) return;
      const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
      const inEda = typeof hasEda === 'function' && hasEda();
      if (!hasBoard && !inEda) {
        EDS.openConnectWizard();
        return;
      }
      ui.collision3dBusy = true;
      ui.collision3dError = null;
      ui.collision3dFilter = 'all';
      ui.collision3dCollapsed = false;
      Router.updateToolbar();
      Router.refreshActive();
      const t0 = Date.now();
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
        EpTelemetry.track('signoff.collision3d_run', {
          ws: 'signoff',
          strict: Boolean(ui.collision3dStrict),
          in_eda: Boolean(inEda),
        }, { status: 'ok' });
      }
      try {
        const body = { strict: Boolean(ui.collision3dStrict) };
        if (state.boardToken) {
          body.board_ref = state.boardToken;
        } else if (state.vcs.boardPath) {
          body.board_path = state.vcs.boardPath;
        }
        if (inEda && typeof collectHost3DMeshForCollision === 'function') {
          try {
            const hostMesh = await collectHost3DMeshForCollision();
            if (hostMesh && hostMesh.ok) {
              if (hostMesh.obj_zip_base64) {
                body.obj_zip_base64 = hostMesh.obj_zip_base64;
              } else if (hostMesh.obj_text) {
                body.obj_text = hostMesh.obj_text;
              }
              if (Array.isArray(hostMesh.eda_components) && hostMesh.eda_components.length > 0) {
                body.eda_components = hostMesh.eda_components;
              }
            }
          } catch (_collectErr) {
            // Fall back to cached .tmp/audit3d/board.obj or bridge-side CLI export.
          }
        }
        const resp = await bridgeRequest('/api/v1/gate/collision', 'POST', body, { timeoutMs: 120000 });
        ui.collision3dResult = resp && typeof resp === 'object' ? resp : null;
        const stats = summarizeCollision3D(ui.collision3dResult);
        const errCnt = stats.normalized.filter((x) => String(x.severity || '').toLowerCase() === 'error').length;
        if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
          EpTelemetry.track('signoff.collision3d_done', {
            ws: 'signoff',
            finding_count: stats.normalized.length,
            error_count: errCnt,
            overlap_count: stats.overlapCount,
            contact_count: stats.contactCount,
            missing_model_count: stats.missingModelCount,
            unmapped_count: stats.unmappedCount,
          }, { status: errCnt > 0 ? 'warn' : 'ok', duration_ms: Date.now() - t0 });
        }
        const breakdownSummary = [
          stats.labels.overlap,
          stats.labels.contact,
          stats.labels.missing_model,
          stats.labels.unmapped,
        ].join(' · ');
        if (stats.overlapCount > 0 || errCnt > 0) {
          showBanner('3D 实体干涉核验完成：' + breakdownSummary + '。点击条目可在画布定位。', 'warn');
        } else if (stats.contactCount > 0 || stats.missingModelCount > 0 || stats.unmappedCount > 0) {
          showBanner('3D 实体干涉核验完成（未发现硬穿透）：' + breakdownSummary + '。', 'info');
        } else {
          showBanner('3D 实体干涉核验通过：' + breakdownSummary + '。', 'ok');
        }
      } catch (err) {
        ui.collision3dError = String((err && err.message) || err || '3D 实体干涉核验失败');
        if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
          EpTelemetry.track('signoff.collision3d_done', { ws: 'signoff' }, { status: 'error', duration_ms: Date.now() - t0 });
        }
        showErrorBanner(err, '3D 实体干涉核验失败');
      } finally {
        ui.collision3dBusy = false;
        Router.updateToolbar();
        Router.refreshActive();
      }
    }

    const COLLISION3D_STRICT_CODES = new Set(['NO_3D_MODEL', 'TOUCH', 'HEIGHT', 'OUT_OF_BOARD', 'UNMAPPED']);

    function renderCollision3DRow(norm) {
      const sev = String(norm.severity || 'warning').toLowerCase();
      const strictPromoted = Boolean(ui.collision3dStrict) && COLLISION3D_STRICT_CODES.has(String(norm.code || '').toUpperCase());
      const isErr = sev === 'error' || strictPromoted;
      const isSel = Boolean(AppStore.selection && AppStore.selection.ws === 'signoff' && AppStore.selection.id === norm._fid);
      const refs = norm.refdes_list || [];
      const refText = refs.length > 0 ? refs.join(' ↔ ') : '';
      const locBtn = canCrossProbeFinding(norm)
        ? '<button type="button" class="btn btn-xs so-c3d-locate-btn" data-c3d-idx="' + norm._c3dIdx + '">画布定位</button>'
        : '';
      return '<div class="so-finding-row ' + (isErr ? 'is-blocker' : 'is-warn') + (isSel ? ' selected' : '') + '" data-c3d-idx="' + norm._c3dIdx + '" tabindex="0" role="button">' +
        '<div class="so-finding-head">' +
          '<div class="so-finding-title">' +
            EDS.VerdictBadge(isErr ? 'fail' : 'warn', { label: isErr ? '阻断' : '警告' }) +
            '<span class="so-finding-rule mono">' + escapeHtml(norm.code) + '</span>' +
            '<span>' + escapeHtml(norm.titleZh || norm._categoryLabelZh) + '</span>' +
            (refText ? '<span class="so-verdict-chip mono">' + escapeHtml(refText) + '</span>' : '') +
            (norm.coordText ? '<span class="so-verdict-chip mono">' + escapeHtml(norm.coordText) + '</span>' : '') +
          '</div>' +
          '<span class="so-finding-links">' + locBtn + '</span>' +
        '</div>' +
        '<div class="so-finding-msg">' + escapeHtml(norm.displayMessage) + '</div>' +
      '</div>';
    }

    function renderCollision3DSection() {
      if (!ui.collision3dResult && !ui.collision3dError && !ui.collision3dBusy) return '';
      if (ui.collision3dBusy && !ui.collision3dResult) {
        return '<section class="so-section" id="soCollision3dSection">' +
          '<div class="so-section-head">' +
            '<h3 class="so-section-title">3D 实体干涉核验</h3>' +
            '<span class="so-section-sub">正在采集 3D 模型网格并执行三维几何求交…</span>' +
          '</div>' +
        '</section>';
      }
      if (ui.collision3dError && !ui.collision3dResult) {
        return '<section class="so-section" id="soCollision3dSection">' +
          '<div class="so-section-head">' +
            '<h3 class="so-section-title">3D 实体干涉核验</h3>' +
            EDS.VerdictBadge('error', { label: '核验未完成' }) +
          '</div>' +
          '<div class="so-finding-msg">' + escapeHtml(ui.collision3dError) + '</div>' +
        '</section>';
      }
      const res = ui.collision3dResult || {};
      const stats = summarizeCollision3D(res);
      const errCnt = stats.normalized.filter((f) =>
        String(f.severity || '').toLowerCase() === 'error'
        || (Boolean(ui.collision3dStrict) && COLLISION3D_STRICT_CODES.has(String(f.code || '').toUpperCase()))
      ).length;
      const hasAnyWarn = stats.contactCount > 0 || stats.missingModelCount > 0 || stats.unmappedCount > 0;
      const strictFail = Boolean(ui.collision3dStrict) && hasAnyWarn;
      const verdictLvl = stats.overlapCount > 0
        ? 'fail'
        : ((errCnt > 0 || strictFail)
            ? 'fail'
            : (stats.missingModelCount > 0 || stats.unmappedCount > 0
                ? 'conditional'
                : (hasAnyWarn ? 'warn' : 'full')));
      const verdictLabel = stats.overlapCount > 0
        ? '存在实体干涉'
        : ((errCnt > 0 || strictFail)
            ? '严格模式未通过'
            : (stats.missingModelCount > 0
                ? '有条件通过（模型未全覆盖）'
                : (hasAnyWarn ? '存在间距/归属告警' : '3D 核验通过')));

      const activeFilter = ['all', 'overlap', 'contact', 'missing_model', 'unmapped'].includes(ui.collision3dFilter)
        ? ui.collision3dFilter
        : 'all';

      const missingSubParts = [];
      if (stats.coveredComps != null && stats.totalComps != null) {
        missingSubParts.push('已覆盖 ' + stats.coveredComps + '/' + stats.totalComps + ' 个器件');
      }
      if (stats.noModelSubCount > 0) missingSubParts.push('未绑模型 ' + stats.noModelSubCount + ' 项');
      if (stats.notExportedSubCount > 0) missingSubParts.push('已绑未导出 ' + stats.notExportedSubCount + ' 项');
      const missingSubText = missingSubParts.join(' · ') || '所有贴装器件均已导出 3D 实体';

      const summaryCardsHtml = '<div class="so-c3d-summary-grid" role="group" aria-label="3D 核验分类统计">' +
        '<button type="button" class="so-c3d-stat-card ' + (stats.overlapCount > 0 ? 'is-fail' : 'is-ok') + (activeFilter === 'overlap' ? ' active' : '') + '" data-c3d-filter="overlap">' +
          '<span class="so-c3d-stat-title">' + escapeHtml(stats.labels.overlap) + '</span>' +
          '<span class="so-c3d-stat-sub">共享体积 &gt; 0.001 mm³ 的实体硬穿透</span>' +
        '</button>' +
        '<button type="button" class="so-c3d-stat-card ' + (stats.contactCount > 0 ? 'is-warn' : 'is-ok') + (activeFilter === 'contact' ? ' active' : '') + '" data-c3d-filter="contact">' +
          '<span class="so-c3d-stat-title">' + escapeHtml(stats.labels.contact) + '</span>' +
          '<span class="so-c3d-stat-sub">表面零间隙接触、浮高下沉或越出板边</span>' +
        '</button>' +
        '<button type="button" class="so-c3d-stat-card ' + (stats.missingModelCount > 0 ? 'is-warn' : 'is-ok') + (activeFilter === 'missing_model' ? ' active' : '') + '" data-c3d-filter="missing_model">' +
          '<span class="so-c3d-stat-title">' + escapeHtml(stats.labels.missing_model) + '</span>' +
          '<span class="so-c3d-stat-sub">' + escapeHtml(missingSubText) + '</span>' +
        '</button>' +
        '<button type="button" class="so-c3d-stat-card ' + (stats.unmappedCount > 0 ? 'is-warn' : 'is-ok') + (activeFilter === 'unmapped' ? ' active' : '') + '" data-c3d-filter="unmapped">' +
          '<span class="so-c3d-stat-title">' + escapeHtml(stats.labels.unmapped) + '</span>' +
          '<span class="so-c3d-stat-sub">未匹配到器件焊盘范围的独立三维网格</span>' +
        '</button>' +
      '</div>';

      const filterPillsHtml = '<div class="so-findings-controls" role="tablist" aria-label="3D 核验分类筛选">' +
        '<button type="button" class="so-filter-pill' + (activeFilter === 'all' ? ' active' : '') + '" data-c3d-filter="all">全部类别（' + stats.normalized.length + '）</button>' +
        '<button type="button" class="so-filter-pill' + (activeFilter === 'overlap' ? ' active' : '') + '" data-c3d-filter="overlap">' + escapeHtml(stats.labels.overlap) + '</button>' +
        '<button type="button" class="so-filter-pill' + (activeFilter === 'contact' ? ' active' : '') + '" data-c3d-filter="contact">' + escapeHtml(stats.labels.contact) + '</button>' +
        '<button type="button" class="so-filter-pill' + (activeFilter === 'missing_model' ? ' active' : '') + '" data-c3d-filter="missing_model">' + escapeHtml(stats.labels.missing_model) + '</button>' +
        '<button type="button" class="so-filter-pill' + (activeFilter === 'unmapped' ? ' active' : '') + '" data-c3d-filter="unmapped">' + escapeHtml(stats.labels.unmapped) + '</button>' +
      '</div>';

      const categorySections = [
        { key: 'overlap', title: stats.labels.overlap, blocking: true, items: stats.buckets.overlap },
        { key: 'contact', title: stats.labels.contact, blocking: Boolean(ui.collision3dStrict), items: stats.buckets.contact },
        { key: 'missing_model', title: stats.labels.missing_model, blocking: Boolean(ui.collision3dStrict), items: stats.buckets.missing_model },
        { key: 'unmapped', title: stats.labels.unmapped, blocking: Boolean(ui.collision3dStrict), items: stats.buckets.unmapped },
      ];

      const totalCategoryCount = stats.overlapCount + stats.contactCount + stats.missingModelCount + stats.unmappedCount;
      let rowsHtml = '';
      if (stats.normalized.length === 0 && totalCategoryCount === 0) {
        rowsHtml = '<div class="so-pass-notice"><span>✓ 所有贴装器件均已绑定并导出 3D 实体，无交叠干涉、表面接触、浮高下沉或未归属实体。</span><span class="mono">' + escapeHtml('模型覆盖率 ' + stats.covPctText) + '</span></div>';
      } else if (stats.normalized.length === 0) {
        rowsHtml = '<div class="so-caveat-notice"><span>⚠ 当前核验汇总检出：' +
          escapeHtml([stats.labels.overlap, stats.labels.contact, stats.labels.missing_model, stats.labels.unmapped].join(' · ')) +
          '（当前结果未附带逐项明细条目，可重新点击「3D 干涉」获取完整明细列表）。</span></div>';
      } else if (activeFilter !== 'all') {
        const picked = categorySections.find((s) => s.key === activeFilter);
        if (!picked || picked.items.length === 0) {
          rowsHtml = '<div class="so-pass-notice"><span>✓ 当前分类（' + escapeHtml(picked ? picked.title : activeFilter) + '）无异常条目。</span><button type="button" class="btn btn-xs" data-c3d-filter="all">查看全部类别</button></div>';
        } else {
          rowsHtml = '<div class="so-finding-group">' +
            '<div class="so-group-label ' + (picked.blocking ? 'is-blocking' : 'is-nonblocking') + '">' +
              '<span>' + escapeHtml(picked.title) + '</span>' +
              '<span class="mono">' + picked.items.length + (picked.key === 'unmapped' ? ' 个' : ' 项') + '</span>' +
            '</div>' +
            '<div class="so-finding-list">' + picked.items.map(renderCollision3DRow).join('') + '</div>' +
          '</div>';
        }
      } else {
        rowsHtml = categorySections
          .filter((sec) => sec.items.length > 0)
          .map((sec) =>
            '<div class="so-finding-group" data-c3d-group="' + sec.key + '">' +
              '<div class="so-group-label ' + (sec.blocking ? 'is-blocking' : 'is-nonblocking') + '">' +
                '<span>' + escapeHtml(sec.title) + '</span>' +
                '<span class="mono">' + sec.items.length + (sec.key === 'unmapped' ? ' 个' : ' 项') + '</span>' +
              '</div>' +
              '<div class="so-finding-list">' + sec.items.map(renderCollision3DRow).join('') + '</div>' +
            '</div>'
          ).join('');
      }

      return '<section class="so-section' + (ui.collision3dCollapsed ? ' is-collapsed' : '') + '" id="soCollision3dSection">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">3D 实体干涉核验</h3>' +
          '<div class="so-verdict-meta">' +
            EDS.VerdictBadge(verdictLvl, { label: verdictLabel }) +
            '<span class="so-verdict-chip mono">模型覆盖率 ' + escapeHtml(stats.covPctText) + '</span>' +
            '<label class="so-verdict-chip" style="cursor:pointer;"><input type="checkbox" id="chkSoCollisionStrict"' + (ui.collision3dStrict ? ' checked' : '') + '> 严格模式（缺模型/接触阻断）</label>' +
            '<button type="button" class="btn btn-xs btn-ghost" id="btnSoToggleCollision3d" aria-expanded="' + String(!ui.collision3dCollapsed) + '" title="' + (ui.collision3dCollapsed ? '展开 3D 干涉核验明细' : '收起 3D 干涉核验明细') + '">' +
              (ui.collision3dCollapsed ? '展开 ▾' : '收起 ▴') +
            '</button>' +
          '</div>' +
        '</div>' +
        '<div class="so-c3d-body">' +
          summaryCardsHtml +
          (stats.normalized.length > 0 ? filterPillsHtml : '') +
          rowsHtml +
        '</div>' +
      '</section>';
    }

    function bindCollision3DEvents(panel) {
      bindGeometryGates(panel);
      const toggleC3d = panel && typeof panel.querySelector === 'function' ? panel.querySelector('#btnSoToggleCollision3d') : null;
      if (toggleC3d) {
        toggleC3d.addEventListener('click', () => {
          ui.collision3dCollapsed = !ui.collision3dCollapsed;
          const sec = panel.querySelector('#soCollision3dSection');
          if (sec && sec.classList) sec.classList.toggle('is-collapsed', ui.collision3dCollapsed);
          toggleC3d.setAttribute('aria-expanded', String(!ui.collision3dCollapsed));
          toggleC3d.textContent = ui.collision3dCollapsed ? '展开 ▾' : '收起 ▴';
        });
      }
      const chk = panel.querySelector('#chkSoCollisionStrict');
      if (chk) {
        chk.addEventListener('change', () => {
          ui.collision3dStrict = Boolean(chk.checked);
          const hasBoard = Boolean(state.boardToken || String((state.vcs && state.vcs.boardPath) || state.filename || '').trim());
          const inEda = typeof hasEda === 'function' && hasEda();
          Router.refreshActive();
          if (!ui.collision3dBusy && (hasBoard || inEda)) {
            runCollision3DCheck();
          }
        });
      }
      panel.querySelectorAll('#soCollision3dSection [data-c3d-filter]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const next = btn.getAttribute('data-c3d-filter') || 'all';
          ui.collision3dFilter = (ui.collision3dFilter === next && next !== 'all') ? 'all' : next;
          Router.refreshActive();
        });
      });
      const stats = summarizeCollision3D(ui.collision3dResult);
      const byIdx = new Map(stats.normalized.map((item) => [item._c3dIdx, item]));
      panel.querySelectorAll('.so-c3d-locate-btn[data-c3d-idx]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const idx = Number(btn.getAttribute('data-c3d-idx'));
          const norm = byIdx.get(idx);
          if (norm) {
            AppStore.select({ ws: 'signoff', kind: 'check_finding', id: norm._fid, item: norm, label: buildFindingLocateLabel(norm, norm.refdes_list || []) });
            locateSignoffFindingInEda(norm);
          }
        });
      });
      panel.querySelectorAll('#soCollision3dSection .so-finding-row[data-c3d-idx]').forEach((row) => {
        const idx = Number(row.getAttribute('data-c3d-idx'));
        const selectC3DRow = () => {
          const norm = byIdx.get(idx);
          if (norm) {
            AppStore.select({ ws: 'signoff', kind: 'check_finding', id: norm._fid, item: norm, label: buildFindingLocateLabel(norm, norm.refdes_list || []) });
            panel.querySelectorAll('#soCollision3dSection .so-finding-row').forEach((r) => r.classList.toggle('selected', r === row));
          }
        };
        row.addEventListener('click', (ev) => {
          if (ev.target && ev.target.closest('.so-c3d-locate-btn')) return;
          selectC3DRow();
        });
        row.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter' || ev.key === ' ') {
            ev.preventDefault();
            selectC3DRow();
          }
        });
      });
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
        waivedCount: raw && raw.waived_count != null ? Number(raw.waived_count) : waived.length,
        blockingCount: raw && raw.blocking_count != null ? Number(raw.blocking_count) : blockers.length,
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

    function currentSignoffReport() {
      if (!state.vcs.ciBusy) return state.vcs.ciReport;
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
      const blockers = taggedActive.filter((f) => isFindingBlocking(f));
      const nonBlockers = taggedActive.filter((f) => !isFindingBlocking(f)).concat(taggedWaived);
      return {
        all: blockers.concat(nonBlockers),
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
        return { key: null, label: '实测值', unit: u, digits: u === '个' ? 0 : 2, kind: 'absolute' };
      }
      const msg = String((f && f.message) || '');
      if (/\bmV\b/.test(msg)) return { key: 'worst_ir_drop_mv', label: '实测值', unit: 'mV', digits: 2, kind: 'absolute' };
      if (/°C/.test(msg)) return { key: 'worst_peak_temp_c', label: '实测温度 Tmax', unit: '°C', digits: 1, kind: 'absolute' };
      if (/\bK\b/.test(msg)) return { key: 'worst_temp_rise_c', label: '实测温升 ΔT', unit: 'K', digits: 2, kind: 'delta' };
      if (/\bmm\b/.test(msg)) return { key: null, label: '实测值', unit: 'mm', digits: 3, kind: 'absolute' };
      return { key: null, label: '实测值', unit: '', digits: 2, kind: 'absolute' };
    }

    function formatMs(ms) {
      const n = edsNum(ms);
      if (n == null) return '—';
      if (n >= 1000) return (n / 1000).toFixed(2) + ' s';
      return Math.round(n) + ' ms';
    }

    async function exportSignoffReport() {
      if (!await confirmSignoffExport()) return;
      const rep = state.vcs.ciReport;
      if (!rep) {
        showBanner('尚无可导出的签核报告，请先运行签核。', 'warn');
        return;
      }
      const em = state.vcs.ciEmitters || {};
      const boardBase = vcsNormalizeBase(rep.board || state.vcs.boardPath || 'board').replace(/\.[^.]+$/, '') || 'board';
      const target = rep.target || state.vcs.ciTarget || 'signoff';
      if (em.pr_comment_md) {
        downloadTextBlob(em.pr_comment_md, 'eprjphys-signoff-' + boardBase + '-' + target + '.md', 'text/markdown;charset=utf-8');
        showBanner('已导出签核报告（Markdown 汇总）。', 'ok');
      } else {
        downloadTextBlob(JSON.stringify(rep, null, 2), 'eprjphys-signoff-' + boardBase + '-' + target + '.json', 'application/json;charset=utf-8');
        showBanner('已导出签核报告（JSON）。', 'ok');
      }
    }

    function focusFirstBlocker(panel) {
      const rep = state.vcs.ciReport;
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

    function sanitizeSignoffCopy(text) {
      return String(text || '')
        .replace(/\btapeout-signoff\b/gi, '投板终审') // eds-allow: term
        .replace(/\bphysics-full\b/gi, '物理检查') // eds-allow: term
        .replace(/\bpr-fast\b/gi, '快速检查') // eds-allow: term
        .replace(/约束即代码/g, '项目规则校验') // eds-allow: copy
        .replace(/台账/g, '记录') // eds-allow: copy
        .replace(/门禁/g, '规则检查') // eds-allow: copy
        .replace(/高危/g, '高风险'); // eds-allow: copy
    }

    function renderVerdictBanner(report, signoff, groups) {
      const lvl = signoff.level;
      let detailLine = '';
      if (lvl === 'full') {
        detailLine = signoff.stagesExecuted + '/' + signoff.stagesTotal + ' 阶段全部执行并通过，满足流片签核要求。';
      } else if (lvl === 'conditional') {
        const skippedNames = signoff.optionalSkipped.map(stageDisplayName).join('、') || '可选阶段';
        detailLine = signoff.stagesExecuted + '/' + signoff.stagesTotal + ' 阶段已执行 · ' + skippedNames + ' 未执行（可选）';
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
          waiverRows.push(
            '<div class="so-waiver-item">' +
              '<span class="badge waived">⚑ ' + escapeHtml(findingRuleName(wf.rule_id ? wf : wb)) + '</span>' +
              '<span>' + escapeHtml(wb.reason || wf.message || '已登记豁免') + '</span>' +
              (wb.approved_by ? '<span class="so-verdict-chip">审批：' + escapeHtml(EDS.formatOwnerShort(wb.approved_by)) + '</span>' : '') +
              '<span class="so-waiver-exp">到期：' + escapeHtml(wb.expires_on || '未设定') + '</span>' +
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
                ? '<span class="' + hashChipCls + '" title="' + escapeHtml(integrityTooltip) + '">报告摘要哈希校验有效</span>'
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

    function findSkippedS6Stage(report) {
      const stages = Array.isArray(report && report.stages) ? report.stages : [];
      return stages.find((st) => {
        if (!st || typeof st !== 'object') return false;
        const sid = String(st.id || st.stage_id || st.name || '').toLowerCase();
        const isS6 = sid === 's6:netcheck' || sid === 'netcheck' || sid.includes('netcheck');
        if (!isS6) return false;
        const executed = st.executed !== undefined ? Boolean(st.executed) : String(st.status || '').toLowerCase() !== 'skipped';
        return !executed || String(st.status || '').toLowerCase() === 'skipped';
      }) || null;
    }

    const S6_DIAG_CODE_ZH = {
      ok: '已读取原理图引脚',
      ok_from_persistent_cache: '已复用工程本地持久化快照',
      pcb_tab_active_schematic_api_inaccessible: 'PCB 标签页下宿主限制读取原理图',
      project_has_no_schematics: '当前工程仅含独立 PCB（无原理图图页）',
      pcb_only_export_without_schematics: '仅含独立 PCB 归档（未包含原理图图页）',
      standalone_pcb_file: '独立导出的纯 PCB 文件（不含原理图）',
      pcb_only_archive: '仅含独立 PCB 归档（不含原理图）',
      archive_has_no_schematic_sheets: '工程归档未包含原理图图页',
      archive_has_no_schematics: '工程归档未包含原理图图页',
      missing_schematic_in_archive: '工程归档未包含原理图图页',
      schematic_sheets_empty: '原理图图页未检出有效器件引脚',
      schematic_sheets_contain_zero_pins: '原理图图页未检出有效器件引脚',
      sch_pins_empty: '原理图图页未检出有效器件引脚',
      schematic_api_unavailable: '宿主未返回原理图网表或引脚数据',
      schematic_pinout_unavailable: '未获取到原理图器件引脚网表',
      schematic_pinout_read_failed: '宿主原理图引脚读取失败',
      host_pinout_exception: '宿主原理图读取接口调用异常',
      kicad_pcb_only: 'KiCad 独立 PCB 文件（无嘉立创原理图）',
      board_path_missing: '未关联本地工程归档文件',
      board_file_not_found: '未找到本地工程归档文件',
      no_schematic_pins: '未读取到原理图器件引脚',
      skipped: '阶段未执行',
      error: '原理图读取异常',
      failed: '原理图读取失败',
      fail: '原理图读取失败',
    };

    const S6_DIAG_SOURCE_ZH = {
      board_archive: '本地工程归档',
      epro2_archive: '本地工程归档',
      host_project_archive: '宿主工程归档导出',
      host_sheets_source: '宿主多页原理图源码合并',
      sch_multi_sheet_pins: '宿主多页原理图逐页遍历合并',
      sch_primitive_pins: '宿主原理图图元引脚直读',
      host_eda_netlist: '宿主原理图网表接口',
      jlc_eda_netlist: '宿主嘉立创原理图网表',
      host_pinout: '宿主工程引脚读取通道',
      projectschematiccache: '工程持久化原理图缓存',
    };

    function isRawAsciiDiagToken(val) {
      const s = String(val || '').trim();
      return Boolean(s) && !/[\u4e00-\u9fff]/.test(s) && /^[A-Za-z0-9_.:()[\]/\s>-]+$/.test(s);
    }

    function translateS6DiagCodeZh(raw) {
      const key = String(raw || '').trim();
      if (!key) return '';
      const lower = key.toLowerCase();
      if (S6_DIAG_CODE_ZH[lower]) return S6_DIAG_CODE_ZH[lower];
      if (/[\u4e00-\u9fff]/.test(key)) return sanitizeSignoffCopy(key);
      return '原理图引脚数据未就绪';
    }

    function translateS6DiagSourceZh(raw) {
      const key = String(raw || '').trim();
      if (!key) return '';
      const lower = key.toLowerCase();
      if (S6_DIAG_SOURCE_ZH[lower]) return S6_DIAG_SOURCE_ZH[lower];
      if (lower.endsWith('_via_sheet_tab')) return '宿主多页图纸自动切换采集';
      if (lower.includes('getnetlist') || lower.includes('netlist')) return '宿主原理图网表接口';
      if (lower.includes('getprojectfile') || lower.includes('filemanager')) return '宿主工程文件导出接口';
      if (lower.includes('primitivecomponent') || lower.includes('primitive')) return '宿主原理图图元读取接口';
      if (lower.includes('opendocument') || lower.includes('editorcontrol')) return '宿主多页原理图切换读取';
      if (/[\u4e00-\u9fff]/.test(key)) return sanitizeSignoffCopy(key);
      return '宿主原理图读取通道';
    }

    function formatS6AttemptTech(a) {
      if (typeof a === 'string') return a.trim();
      if (!a || typeof a !== 'object') return '';
      const step = String(a.step || a.method || a.source || 'step').trim();
      let outcome = '';
      if (a.status != null && String(a.status).trim() !== '') {
        outcome = String(a.status).trim();
      } else if (a.result != null && String(a.result).trim() !== '') {
        outcome = String(a.result).trim();
      } else if (typeof a.ok === 'boolean') {
        outcome = a.ok ? 'ok' : 'failed';
      } else if (a.error || a.reason) {
        outcome = 'error';
      } else {
        outcome = 'attempted';
      }
      const extras = [];
      if (a.sheet) extras.push('sheet=' + String(a.sheet));
      const pc = edsNum(a.pin_count != null ? a.pin_count : a.pins);
      if (pc != null) extras.push('pins=' + pc);
      if (a.detail || a.error || a.reason) {
        extras.push(String(a.detail || a.error || a.reason).trim());
      }
      return step + ':' + outcome + (extras.length > 0 ? ' (' + extras.join(', ') + ')' : '');
    }

    function formatBlockingPolicyZh(policy) {
      const raw = String(policy || '').trim();
      const lower = raw.toLowerCase().replace(/\s+/g, '');
      if (!lower || lower === 'severity>=error' || lower === 'error' || lower === 'error_only') {
        return '仅严重错误阻断';
      }
      if (lower === 'severity>=warning' || lower === 'severity>=warn' || lower === 'strict') {
        return '警告与严重错误均阻断';
      }
      if (lower === 'none' || lower === 'advisory') {
        return '仅提示不阻断';
      }
      if (/[\u4e00-\u9fff]/.test(raw)) return sanitizeSignoffCopy(raw);
      return '仅严重错误阻断';
    }

    function extractS6DiagnosticInfo(stage, report) {
      const st = stage && typeof stage === 'object' ? stage : {};
      const sm = st.metrics && typeof st.metrics === 'object' ? st.metrics : {};
      const rep = report && typeof report === 'object' ? report : {};
      const rm = rep.metrics && typeof rep.metrics === 'object' ? rep.metrics : {};

      const rawDiag = (st.schematic_fetch_diag && typeof st.schematic_fetch_diag === 'object' ? st.schematic_fetch_diag : null)
        || (sm.schematic_fetch_diag && typeof sm.schematic_fetch_diag === 'object' ? sm.schematic_fetch_diag : null)
        || (rep.schematic_fetch_diag && typeof rep.schematic_fetch_diag === 'object' ? rep.schematic_fetch_diag : null)
        || (rm.schematic_fetch_diag && typeof rm.schematic_fetch_diag === 'object' ? rm.schematic_fetch_diag : null)
        || (typeof state !== 'undefined' && state && state.lastSchematicFetchDiag && typeof state.lastSchematicFetchDiag === 'object' ? state.lastSchematicFetchDiag : null)
        || st.schematic_fetch_diag
        || st.diagnostic_detail
        || sm.schematic_fetch_diag
        || sm.diagnostic_detail
        || rep.schematic_fetch_diag
        || rep.diagnostic_detail
        || rm.schematic_fetch_diag
        || rm.diagnostic_detail
        || (typeof state !== 'undefined' && state && state.lastSchematicFetchDiag)
        || null;

      const reasonParts = [];
      const fallbackCodes = [];
      const techEntries = [];
      const pushTech = (label, val) => {
        const v = String(val == null ? '' : val).trim();
        if (v && !techEntries.some((e) => e.label === label && e.value === v)) {
          techEntries.push({ label, value: v });
        }
      };
      const pushReason = (val, techLabel) => {
        const txt = sanitizeSignoffCopy(String(val || '').trim());
        if (!txt) return;
        if (isRawAsciiDiagToken(txt)) {
          fallbackCodes.push(txt);
          if (techLabel) pushTech(techLabel, txt);
          return;
        }
        if (!reasonParts.some((r) => r === txt || r.includes(txt))) {
          reasonParts.push(txt);
        }
      };
      pushReason(st.note, 'stage_note');
      if (typeof st.diagnostic_detail === 'string') {
        pushReason(st.diagnostic_detail, 'diagnostic_detail');
      }
      pushReason(st.reason, 'stage_reason');
      pushReason(st.skip_reason, 'skip_reason');
      pushReason(sm.skip_reason, 'metrics_skip_reason');

      const chips = [];
      const extraLines = [];
      if (typeof rawDiag === 'string') {
        pushReason(rawDiag, 'schematic_fetch_diag');
      } else if (Array.isArray(rawDiag)) {
        rawDiag.forEach((entry) => {
          if (typeof entry === 'string') {
            if (!isRawAsciiDiagToken(entry)) extraLines.push(sanitizeSignoffCopy(entry));
            else pushTech('diag_item', entry);
          } else if (entry && typeof entry === 'object') {
            pushReason(entry.reason_zh || entry.reason || entry.message || entry.detail, 'diag_entry');
          }
        });
      } else if (rawDiag && typeof rawDiag === 'object') {
        pushReason(
          rawDiag.reason_zh || rawDiag.message_zh || rawDiag.reason || rawDiag.message || rawDiag.detail || rawDiag.error,
          'diag_reason'
        );
        const rawCode = rawDiag.reason_code || rawDiag.code || rawDiag.status || (isRawAsciiDiagToken(st.reason) ? st.reason : '');
        if (rawCode) {
          pushTech('reason_code', rawCode);
          const codeZh = translateS6DiagCodeZh(rawCode);
          if (codeZh) chips.push('诊断结论：' + codeZh);
        }
        const rawSrc = rawDiag.source || rawDiag.api_path || rawDiag.method;
        if (rawSrc) {
          pushTech('source', rawSrc);
          const srcZh = translateS6DiagSourceZh(rawSrc);
          if (srcZh) chips.push('读取方式：' + srcZh);
        }
        if (rawDiag.project_name || rawDiag.project_title) {
          chips.push('当前工程：' + String(rawDiag.project_name || rawDiag.project_title));
        }
        if (rawDiag.project_uuid) {
          pushTech('project_uuid', rawDiag.project_uuid);
        }
        const sheetList = Array.isArray(rawDiag.sheets)
          ? rawDiag.sheets
          : (Array.isArray(rawDiag.sheet_names) ? rawDiag.sheet_names : (Array.isArray(rawDiag.pages) ? rawDiag.pages : null));
        const sheetCnt = edsNum(
          rawDiag.sheets_found != null
            ? rawDiag.sheets_found
            : (rawDiag.sheet_count != null ? rawDiag.sheet_count : (rawDiag.total_sheets != null ? rawDiag.total_sheets : (sheetList ? sheetList.length : null)))
        );
        if (sheetCnt != null) {
          chips.push('检出原理图页：' + sheetCnt + ' 页');
        }
        if (sheetList && sheetList.length > 0) {
          const names = sheetList.map((s) => {
            if (typeof s === 'string') return s;
            if (s && typeof s === 'object') {
              const nm = s.title || s.name || s.sheet_name || '图纸';
              const pc = edsNum(s.pin_count != null ? s.pin_count : s.pins);
              return pc != null ? (nm + '(' + pc + '引脚)') : nm;
            }
            return '';
          }).filter(Boolean);
          if (names.length > 0) {
            chips.push('图纸列表：' + names.slice(0, 8).join('、') + (names.length > 8 ? (' 等' + names.length + '页') : ''));
          }
        }
        const pinCnt = edsNum(rawDiag.pin_count != null ? rawDiag.pin_count : (rawDiag.pins_extracted != null ? rawDiag.pins_extracted : sm.schematic_pins_count));
        if (pinCnt != null) {
          chips.push('提取引脚数：' + pinCnt);
        }
        const hintRaw = rawDiag.hint_zh || rawDiag.hint || rawDiag.remedy;
        if (hintRaw) {
          if (!isRawAsciiDiagToken(hintRaw)) extraLines.push(sanitizeSignoffCopy(String(hintRaw)));
          else pushTech('diag_hint', hintRaw);
        }
        if (Array.isArray(rawDiag.warnings)) {
          rawDiag.warnings.forEach((w) => {
            if (!w) return;
            if (!isRawAsciiDiagToken(w)) extraLines.push(sanitizeSignoffCopy(String(w)));
            else pushTech('diag_warning', w);
          });
        }
        if (Array.isArray(rawDiag.attempts) && rawDiag.attempts.length > 0) {
          const attSummary = rawDiag.attempts.map(formatS6AttemptTech).filter(Boolean).join(' → ');
          if (attSummary) pushTech('attempts', attSummary);
        }
      }

      if (reasonParts.length === 0 && fallbackCodes.length > 0) {
        const translated = translateS6DiagCodeZh(fallbackCodes[0]);
        if (translated) reasonParts.push(translated + '，S6「原理图到 PCB 网络一致性」阶段未能执行。');
      }

      const primaryReason = reasonParts[0] || '未读取到原理图器件引脚网表，S6「原理图到 PCB 网络一致性」阶段未能执行。';
      const dedupedExtra = [];
      for (const line of reasonParts.slice(1).concat(extraLines)) {
        if (line && line !== primaryReason && !primaryReason.includes(line) && !dedupedExtra.includes(line)) {
          dedupedExtra.push(line);
        }
      }
      return {
        rawDiag,
        primaryReason,
        extraReasons: dedupedExtra,
        chips,
        techEntries,
      };
    }

    async function rerunS6WithSchematicRefresh(report) {
      if (state.vcs && state.vcs.ciBusy) return;
      const inEda = typeof hasEda === 'function' && hasEda();
      const hasBoard = Boolean(state.boardToken || String((state.vcs && state.vcs.boardPath) || state.filename || '').trim());
      if (!hasBoard && !inEda) {
        EDS.openConnectWizard();
        return;
      }
      if (typeof harvestHostProjectSchematicForSignoff === 'function') {
        try {
          const harvested = await harvestHostProjectSchematicForSignoff({ force: true });
          if (harvested && harvested.diag && state) {
            state.lastSchematicFetchDiag = harvested.diag;
          }
        } catch (_schErr) {
          // Proceed to project re-sync via vcsRunCiPipeline
        }
      }
      if (typeof vcsRunCiPipeline === 'function') {
        const target = (report && report.target) || (state.vcs && state.vcs.ciTarget) || 'pr-fast'; // eds-allow: term
        await vcsRunCiPipeline({ target, triggerSource: 'manual', forceSchematicRefresh: true });
      }
    }

    function renderS6SkippedDiagnosticCard(s6Stage, report, compact) {
      if (!s6Stage) return '';
      const required = s6Stage.required !== undefined ? Boolean(s6Stage.required) : true;
      const diag = extractS6DiagnosticInfo(s6Stage, report);
      const canRerun = !(state.vcs && state.vcs.ciBusy);
      const techBlock = (!compact && diag.techEntries.length > 0 && typeof EDS.TechDetails === 'function')
        ? EDS.TechDetails('技术详情', diag.techEntries)
        : '';

      const isCollapsed = !compact && Boolean(ui.s6DiagCollapsed);
      const toggleBtnHtml = !compact
        ? '<button type="button" class="btn btn-xs btn-ghost" data-so-toggle-s6-diag aria-expanded="' + String(!isCollapsed) + '" title="' + (isCollapsed ? '展开 S6 排查指引' : '收起 S6 排查指引') + '">' +
            (isCollapsed ? '展开 ▾' : '收起 ▴') +
          '</button>'
        : '';

      return '<section class="so-s6-diag-card' + (required ? ' is-blocking' : '') + (isCollapsed ? ' is-collapsed' : '') + '" data-so-s6-diag>' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">S6「原理图到 PCB 网络一致性」未执行诊断指引</h3>' +
          '<div class="so-finding-links">' +
            EDS.VerdictBadge(required ? 'fail' : 'warn', { label: required ? '必选未执行（阻断签核）' : '可选未执行' }) +
            '<button type="button" class="btn btn-xs btn-primary" data-so-rerun-s6' + (!canRerun ? ' disabled' : '') + '>重新读取原理图并复检</button>' +
            toggleBtnHtml +
          '</div>' +
        '</div>' +
        '<div class="so-finding-msg"><strong>未执行原因：</strong>' + escapeHtml(diag.primaryReason) + '</div>' +
        '<div class="so-s6-diag-body">' +
          (diag.chips.length > 0
            ? '<div class="so-s6-diag-meta">' + diag.chips.map((c) => '<span class="so-verdict-chip mono">' + escapeHtml(c) + '</span>').join('') + '</div>'
            : '') +
          (diag.extraReasons.length > 0
            ? '<div class="so-s6-diag-meta">' + diag.extraReasons.map((line) => '<span>' + escapeHtml(line) + '</span>').join(' · ') + '</div>'
            : '') +
          '<div class="so-s6-diag-note">' +
            '<strong>S5 DRC 仅检查 PCB 自身规则，不核对原理图与 PCB 网表一致性。</strong>' +
            '若原理图修改后未执行「从原理图更新 PCB」，S5 仍可能 0 错误，需通过 S6 逐引脚比对。' +
          '</div>' +
          '<ul class="so-s6-diag-list">' +
            '<li><strong>工程关联：</strong>请确认 PCB 与原理图属于同一工程（或连接完整 <code>.epro2</code> 工程文件），纯 PCB 文件不含原理图引脚数据。</li>' +
            '<li><strong>多页原理图：</strong>自动合并同工程下全部原理图页；编辑或新建图纸后请先保存（<code>Ctrl+S</code>）。</li>' +
            (compact ? '' : '<li><strong>刷新复检：</strong>保存原理图后点击「重新读取原理图并复检」。</li>') +
          '</ul>' +
          techBlock +
        '</div>' +
      '</section>';
    }
    function stageIsReady(st) {
      return st && st.status !== 'running' && st.status !== 'pending';
    }

    function renderStagePipeline(stages, sel) {
      const selStageId = sel && sel.kind === 'stage' ? sel.id : null;
      const executedCount = stages.filter((s) =>
        stageIsReady(s) && (s.executed !== undefined ? Boolean(s.executed) : String(s.status || '').toLowerCase() !== 'skipped')
      ).length;

      const cardsHtml = stages.map((st) => {
        const sid = String(st.id || st.stage_id || st.name || '');
        const executed = st.executed !== undefined ? Boolean(st.executed) : String(st.status || '').toLowerCase() !== 'skipped';
        const rawStatus = String(st.status || (executed ? 'pass' : 'skipped')).toLowerCase();
        const fCnt = st.finding_count != null ? st.finding_count : (st.findings_count != null ? st.findings_count : 0);
        const cardData = {
          id: stageShortCode(sid),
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
        // Keep short code in the top-left label while preserving full stage id on data-stage-id
        cardHtml = cardHtml.replace(
          '<span class="eds-stage-id">' + escapeHtml(sid) + '</span>',
          '<span class="eds-stage-id">' + escapeHtml(stageShortCode(sid)) + '</span>'
        );
        return cardHtml;
      }).join('');

      return '<section class="so-section">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">流水线阶段</h3>' +
          '<span class="so-section-sub">已执行 ' + executedCount + ' / ' + stages.length + ' · 点击阶段卡查看指标与发现</span>' +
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
      return '<section class="so-section">' +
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
      const reasonText = describeBlockingReason(f, targetName);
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

      return '<div class="so-finding-row ' + rowCls + (isSelected ? ' selected' : '') + '" data-fid="' + escapeHtml(f._fid) + '" tabindex="0" role="button">' +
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
        '<div class="so-finding-msg">' + escapeHtml(msgSummary) + '</div>' +
        (metaParts ? '<div class="so-finding-foot"><span class="so-finding-meta">' + escapeHtml(metaParts) + '</span></div>' : '') +
      '</div>';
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
        '<button type="button" class="so-filter-pill' + (!ui.stageFilter ? ' active' : '') + '" data-stage-filter="">全部阶段（' + groups.all.length + '）</button>' +
        stages.map((st) => {
          const sid = String(st.id || st.name || '');
          const cnt = groups.all.filter((f) => String(f.stage || '') === sid).length;
          if (cnt === 0 && ui.stageFilter !== sid) return '';
          return '<button type="button" class="so-filter-pill' + (ui.stageFilter === sid ? ' active' : '') + '" data-stage-filter="' + escapeHtml(sid) + '">' +
            escapeHtml(stageShortCode(sid)) + '（' + cnt + '）</button>';
        }).join('') +
      '</div>';

      const signoffInfo = deriveSignoffInfo(report);
      const reqSkippedNames = signoffInfo && signoffInfo.requiredSkipped.length > 0
        ? signoffInfo.requiredSkipped.map(stageDisplayName).join('、')
        : '';

      let bodyHtml = '';
      if (report._live && groups.all.length === 0) {
        bodyHtml = '<div class="so-section-sub">暂未收到发现项，其他检查仍在进行。</div>';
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
        bodyHtml = EDS.EmptyState({
          title: '当前阶段筛选无发现',
          description: stageDisplayName(ui.stageFilter) + ' 未报告违规或警告项。',
          actionHtml: '<button type="button" class="btn btn-xs" id="btnSoClearFilter">显示全部发现</button>',
        });
      } else {
        if (blockers.length > 0) {
          bodyHtml += '<div class="so-finding-group">' +
            '<div class="so-group-label is-blocking">' +
              '<span>阻断项（必须修复）</span>' +
              '<span class="mono">' + blockers.length + ' 项</span>' +
            '</div>' +
            '<div class="so-finding-list">' +
              blockers.map((f) => renderFindingRow(f, targetName, selFid === f._fid)).join('') +
            '</div>' +
          '</div>';
        }
        if (nonBlockers.length > 0) {
          bodyHtml += '<div class="so-finding-group">' +
            '<div class="so-group-label is-nonblocking">' +
              '<span>非阻断发现与豁免项</span>' +
              '<span class="mono">' + nonBlockers.length + ' 项</span>' +
            '</div>' +
            '<div class="so-finding-list">' +
              nonBlockers.map((f) => renderFindingRow(f, targetName, selFid === f._fid)).join('') +
            '</div>' +
          '</div>';
        }
      }

      return '<section class="so-section">' +
        '<div class="so-section-head">' +
          '<h3 class="so-section-title">发现与阻断项清单</h3>' +
          filterBar +
        '</div>' +
        bodyHtml +
      '</section>';
    }

    function formatWorkflowTemplateMeta(wfPath, allPaths) {
      const raw = String(wfPath || '').replace(/\\/g, '/');
      const fileName = raw.split('/').pop() || 'eprjphys-ci.yml';
      const low = raw.toLowerCase();
      let platform = '';
      if (low.startsWith('.github/') || low.includes('/.github/') || low.includes('github')) {
        platform = 'GitHub Actions';
      } else if (low.startsWith('.gitea/') || low.includes('/.gitea/') || low.includes('gitea')) {
        platform = 'Gitea Actions';
      } else if (low.includes('gitlab')) {
        platform = 'GitLab CI';
      }
      if (platform) {
        return {
          label: '下载 ' + platform + ' (' + fileName + ')',
          title: '下载 ' + platform + ' 流水线配置：' + raw,
          ariaLabel: '下载 ' + platform + ' 配置模板（' + raw + '）',
        };
      }
      const dupCount = (allPaths || []).filter((p) => String(p || '').replace(/\\/g, '/').split('/').pop() === fileName).length;
      const display = dupCount > 1 ? raw : fileName;
      return {
        label: '下载 ' + display,
        title: '下载 CI 流水线配置：' + raw,
        ariaLabel: '下载 CI 配置模板（' + raw + '）',
      };
    }

    function renderTemplatesDrawer() {
      const tpl = state.vcs.ciTemplates;
      if (!state.vcs.ciTplOpen || !tpl) return '';
      const wfPaths = Object.keys(tpl.workflows || {});
      return '<section class="so-tpl-card">' +
        '<div class="so-tpl-head">' +
          '<h3 class="so-section-title">CI 流水线配置模板</h3>' +
          '<button type="button" class="btn btn-xs btn-ghost" id="btnSoCloseTpl">收起</button>' +
        '</div>' +
        '<div class="so-tpl-actions">' +
          '<button type="button" class="btn btn-xs" id="btnSoCopyManifest">复制项目配置</button>' +
          '<button type="button" class="btn btn-xs" id="btnSoDlManifest">下载项目配置</button>' +
          wfPaths.map((wf) => {
            const meta = formatWorkflowTemplateMeta(wf, wfPaths);
            return '<button type="button" class="btn btn-xs so-dl-wf" data-wf="' + escapeHtml(wf) + '" title="' + escapeHtml(meta.title) + '" aria-label="' + escapeHtml(meta.ariaLabel) + '">' + escapeHtml(meta.label) + '</button>';
          }).join('') +
        '</div>' +
        '<pre class="so-tpl-pre">' + escapeHtml((tpl.manifest_yaml || '').slice(0, 3000)) + '</pre>' +
      '</section>';
    }

    const PROGRESS_STAGES = [
      { id: 'S6:netcheck', name: 'netcheck', status: 'pending' },
      { id: 'S0:integrity', name: 'integrity', status: 'pending' },
      { id: 'S1:bom_netlist', name: 'bom_netlist', status: 'pending' },
      { id: 'S2:semantic_diff', name: 'semantic_diff', status: 'pending' },
      { id: 'S3:physics', name: 'physics', status: 'pending' },
      { id: 'S4:constraints', name: 'constraints', status: 'pending' },
      { id: 'S5:native_drc', name: 'native_drc', status: 'pending' },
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
      const curLabel = curStageId ? stageDisplayName(curStageId) : '准备中';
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

      return '<section class="so-progress-card" id="soLiveProgress" aria-live="polite">' +
        '<div class="so-progress-head">' +
          '<div class="so-progress-title">' +
            '<span class="so-progress-dot" aria-hidden="true"></span>' +
            '<span>正在执行签核（' + escapeHtml(checkTargetLabel(state.vcs.ciTarget)) + '）· 当前阶段：' + escapeHtml(curLabel) + '</span>' +
          '</div>' +
          '<span class="so-progress-pct mono">' + done + '/' + total + ' · ' + pct + '%</span>' +
        '</div>' +
        '<div class="so-progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + pct + '">' +
          '<div class="so-progress-fill" style="width:' + Math.max(pct, 4) + '%"></div>' +
        '</div>' +
        '<div class="so-progress-meta">' +
          '<span>' + escapeHtml(detail) + '</span>' +
          '<span class="mono" id="soProgressClock">' + formatCiClock(prog) + '</span>' +
        '</div>' +
        (stepsHtml ? '<div class="so-progress-stages">' + stepsHtml + '</div>' : '') +
      '</section>';
    }

    const PIPELINE_FLOW_STEPS = [
      { code: 'S0', name: '文件完整性', desc: '校验工程与板卡数据完整可读', optional: false },
      { code: 'S1', name: '物料审核', desc: '检查 BOM、ERC、网络一致性', optional: false },
      { code: 'S2', name: '版图变更对比', desc: '与基线版本比对新增/删除/改动', optional: false },
      { code: 'S3', name: '物理求解', desc: '压降、温升、回流与阻抗阈值核验', optional: false },
      { code: 'S4', name: '项目规则校验', desc: '检查板框、线宽、禁布区、焊盘、BOM', optional: false },
      { code: 'S6', name: '网络一致性', desc: '逐引脚核对原理图到 PCB 的网络连接', optional: false },
      { code: 'S5', name: '原生 DRC', desc: '汇总设计规则违例并输出签核结论', optional: true },
    ];

    function renderPipelineGuideCard(panel) {
      const previous = panel.querySelector('.so-guide-details');
      const target = state.vcs.ciTarget || 'pr-fast';
      const open = previous?.dataset?.target !== target || previous.open;
      const arrowSvg = '<span class="so-flow-arrow" aria-hidden="true">' +
        '<svg viewBox="0 0 16 16"><path d="M3 8h10M9.5 4.5L13 8l-3.5 3.5"/></svg>' +
        '</span>';
      const required = state.vcs.manifestGates?.required_stages;
      const steps = selectedCheckStages().map(name => {
        const code = PROGRESS_STAGES.find(st => st.name === name)?.id.split(':')[0];
        const step = PIPELINE_FLOW_STEPS.find(item => item.code === code);
        if (!step || !Array.isArray(required)) return step;
        return { ...step, optional: !required.some(id => [name, code, code + ':' + name].includes(id)) };
      }).filter(Boolean);
      const nodesHtml = steps.map((step, idx) =>
        '<div class="so-flow-node' + (step.optional ? ' is-optional' : '') + '">' +
          '<div class="so-flow-node-top">' +
            '<span class="so-flow-code">' + escapeHtml(step.code) + '</span>' +
            '<span class="so-flow-opt">' + (step.optional ? '可选' : '必选') + '</span>' +
          '</div>' +
          '<div class="so-flow-name">' + escapeHtml(step.name) + '</div>' +
          '<div class="so-flow-desc">' + escapeHtml(step.desc) + '</div>' +
        '</div>' +
        (idx < steps.length - 1 ? arrowSvg : '')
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
          techEntries.push({ label: key, value: String(val != null ? val : '') });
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
            if (serialized) techEntries.push({ label: key, value: serialized });
          }
          continue;
        }
        // Deduplicate high_risk_changes when high_ecn is already rendered in the same stage
        if (key === 'high_risk_changes' && stageMetrics.high_ecn != null) continue;
        const spec = AppStore.getMetricSpec(key);
        if (!stageMetricLabels[key] && !spec && /^[a-z0-9_]+$/i.test(key)) {
          techEntries.push({ label: key, value: String(val) });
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

      const actionsHtml = EDS.InspectorSection('阶段操作',
        '<div class="eds-ins-actions">' +
          (!executed && isS6Netcheck
            ? '<button type="button" class="btn btn-xs btn-primary" data-so-rerun-s6' + (state.vcs && state.vcs.ciBusy ? ' disabled' : '') + '>重新读取原理图并复检</button>'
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
      const reasonText = describeBlockingReason(f, targetName);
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
        '<div style="color:var(--text-primary);font-weight:var(--fw-strong);word-break:break-word;">' + escapeHtml(insHeadline) + '</div>' +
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
          label: mSpec.label + '（实测）',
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
        metricsSection = EDS.InspectorSection('实测值与检查阈值',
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

      let waiverHtml = '';
      if (f._waived && f.waived_by) {
        const wb = f.waived_by;
        waiverHtml = EDS.InspectorSection('豁免记录',
          '<dl class="eds-ins-kv">' +
            '<dt>范围</dt><dd class="mono">' + escapeHtml(wb.scope || '*') + '</dd>' +
            '<dt>审批人</dt><dd>' + escapeHtml(EDS.formatOwnerShort(wb.approved_by || '')) + '</dd>' +
            '<dt>到期日</dt><dd class="mono">' + escapeHtml(wb.expires_on || '未设定') + '</dd>' +
            (wb.reason ? '<dt>理由</dt><dd>' + escapeHtml(wb.reason) + '</dd>' : '') +
          '</dl>'
        );
      }

      const link = getFindingDeepLink(f);
      const actionsHtml = EDS.InspectorSection('跨空间定位与豁免',
        '<div class="eds-ins-actions">' +
          (canCrossProbeFinding(f)
            ? '<button type="button" class="btn btn-xs btn-primary" id="btnInsSoLocateEda">画布交叉定位</button>'
            : '') +
          '<button type="button" class="btn btn-xs' + (canCrossProbeFinding(f) ? '' : ' btn-primary') + '" id="btnInsSoJump">' + escapeHtml(link.label) + '</button>' +
          (isS4Finding
            ? '<button type="button" class="btn btn-xs" id="btnInsSoEditRuleFromFinding">修改此项规则…</button>'
            : '') +
          (!f._waived && f.rule_id
            ? '<button type="button" class="btn btn-xs" id="btnInsSoWaiveFinding">豁免此项…</button>'
            : '') +
        '</div>'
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
          title: '未运行签核',
          description: '点击工具条右侧「运行签核」执行 多阶段检查；点击任意阶段卡或发现条目在此查看详情。',
        });
      }
      const prov = buildCiProvenance(report, ctx);
      const summaryKv = '<dl class="eds-ins-kv">' +
        '<dt>签核等级</dt><dd>' + EDS.VerdictBadge(signoff.level) + '</dd>' +
        '<dt>检查方案</dt><dd class="mono">' + escapeHtml(checkTargetLabel(report.target || state.vcs.ciTarget)) + '</dd>' +
        '<dt>已执行阶段</dt><dd class="mono">' + signoff.stagesExecuted + ' / ' + signoff.stagesTotal + '</dd>' +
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
          description: '点击左侧任意阶段卡或发现条目，在此查看实测值与阈值对比及定位操作。',
        }) +
        EDS.TechDetails('技术详情', techEntries);
    }

    function closeMoreMenu(wrapEl) {
      ui.menuOpen = false;
      const wrap = wrapEl || (typeof document !== 'undefined' && typeof document.querySelector === 'function' ? document.querySelector('.so-menu-wrap') : null);
      if (!wrap) return;
      const pop = wrap.querySelector('.so-menu-pop');
      if (pop) pop.classList.remove('open');
      const btn = wrap.querySelector('#btnSoMoreMenu');
      if (btn) btn.setAttribute('aria-expanded', 'false');
    }

    // Close secondary dropdown when clicking outside or pressing Escape
    document.addEventListener('click', (ev) => {
      if (!ui.menuOpen) return;
      const wrap = document.querySelector('.so-menu-wrap');
      if (wrap && !wrap.contains(ev.target)) {
        closeMoreMenu(wrap);
      }
    });
    document.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape' && ui.menuOpen) {
        closeMoreMenu();
      }
    });

    Bus.on('vcs:ci-tick', (prog) => {
      if (!state.vcs.ciBusy || Router.current() !== 'signoff') return;
      const node = document.getElementById('soProgressClock');
      if (node) node.textContent = formatCiClock(prog);
    });

    Bus.on('vcs:updated', (event) => {
      if (event && event.reason === 'ci-start') {
        ui.stageFilter = null;
        ui.lastReportRef = null;
        if (AppStore.selection && AppStore.selection.ws === 'signoff') AppStore.selection = null;
      }
      if (Router.current() === 'signoff') {
        Router.refreshActive();
      } else {
        Router.updateBadges();
      }
    });

    if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
      EpConfigBus.registerHandler('signoff', ['manifest', 'design_rules', 'layout_limits', 'power_intent'], () => {
        Router.updateToolbar();
        const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
        if (hasBoard && state.vcs.ciReport && !state.vcs.ciBusy) {
          vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' });
        } else if (Router.current() === 'signoff') {
          Router.refreshActive();
        }
      });
    }

    Router.register('signoff', {
      title: '硬件签核',
      getSubtitle(ctx) {
        if (state.vcs.ciBusy) return checkTargetLabel(state.vcs.ciTarget) + ' · 签核中';
        const rep = state.vcs.ciReport;
        if (!rep) {
          return ctx.board.displayName
            ? ('方案 ' + checkTargetLabel(state.vcs.ciTarget) + ' · 待运行签核')
            : '流水线阶段 · 分级签核判定 · 阻断项定位';
        }
        const so = deriveSignoffInfo(rep);
        const base = checkTargetLabel(rep.target || state.vcs.ciTarget) + ' · ' + so.stagesExecuted + '/' + so.stagesTotal + ' 阶段已执行';
        return state.boardDirty ? (base + ' · 画布已变更（上次结果）') : base;
      },
      getPrimaryAction(ctx) {
        const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
        if (state.vcs.ciBusy) {
          const pct = state.vcs.ciProgress && Number.isFinite(Number(state.vcs.ciProgress.percent))
            ? Math.round(Number(state.vcs.ciProgress.percent))
            : null;
          return {
            label: '运行签核',
            busy: true,
            busyLabel: pct != null ? ('签核中 ' + pct + '%…') : '签核运行中…',
          };
        }
        const rep = state.vcs.ciReport;
        if (!rep) {
          return {
            label: '运行签核',
            disabled: !hasBoard,
            disabledReason: '请先在「连接工程」中指定板文件',
            title: '执行多阶段硬件签核流水线',
            onClick: () => {
              if (!hasBoard) EDS.openConnectWizard();
              else vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' });
            },
          };
        }
        if (state.boardDirty) {
          return {
            label: '同步并重新签核',
            disabled: !hasBoard,
            title: '画布已变更，重新同步 PCB 并运行签核',
            onClick: () => vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' }),
          };
        }
        const so = deriveSignoffInfo(rep);
        const groups = collectFindings(rep);
        if ((so.level === 'fail' || so.level === 'error') && groups.blockers.length > 0) {
          return {
            label: '定位首个阻断项',
            title: '高亮并检视首个阻断签核的违例项',
            onClick: () => focusFirstBlocker(),
          };
        }
        if (so.level === 'fail' || so.level === 'error') {
          return {
            label: '重新运行签核',
            disabled: !hasBoard,
            onClick: () => vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' }),
          };
        }
        return {
          label: '导出签核报告',
          title: '下载本次签核的 Markdown / JSON 报告',
          onClick: exportSignoffReport,
        };
      },
      getBadge() {
        if (state.vcs.ciBusy) return { text: '…', level: 'info' };
        const rep = state.vcs.ciReport;
        if (!rep) return null;
        const so = deriveSignoffInfo(rep);
        if (!so) return null;
        if (so.level === 'fail' || so.level === 'error') {
          return { text: so.blockingCount > 0 ? String(so.blockingCount) : '✕', level: 'fail' };
        }
        if (so.level === 'warn') return { text: '!', level: 'warn' };
        if (so.level === 'waived') return { text: '⚑', level: 'info' };
        if (so.level === 'conditional' || so.level === 'full') return { text: '✓', level: 'pass' };
        return null;
      },
      renderSecondaryActions(slotEl) {
        const rep = state.vcs.ciReport;
        const hasEmitters = !state.vcs.ciBusy && Boolean(state.vcs.ciEmitters);
        const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
        const targetOptsHtml = getDynamicTargetOptions().map((o) =>
          '<option value="' + escapeHtml(o.value) + '"' + (state.vcs.ciTarget === o.value ? ' selected' : '') + '>' + escapeHtml(o.label) + '</option>'
        ).join('');

        slotEl.innerHTML =
          '<select id="soTargetSelect" class="so-target-select" aria-label="检查方案"' + (state.vcs.ciBusy ? ' disabled' : '') + '>' +
            targetOptsHtml +
          '</select>' +
          '<button type="button" class="btn btn-xs" id="btnSoCollision3d"' + (ui.collision3dBusy ? ' disabled' : '') + '>' + (ui.collision3dBusy ? '3D 核验中…' : '3D 实体干涉核验') + '</button>' +
          '<button type="button" class="btn btn-xs" id="btnSoEditRules">编辑项目规则</button>' +
          (rep
            ? '<button type="button" class="btn btn-xs" id="btnSoRerun"' + (state.vcs.ciBusy || !hasBoard ? ' disabled' : '') + '>重新签核</button>'
            : '') +
          '<div class="so-menu-wrap">' +
            '<button type="button" class="btn btn-xs" id="btnSoMoreMenu" aria-haspopup="menu" aria-expanded="' + (ui.menuOpen ? 'true' : 'false') + '">更多 ▾</button>' +
            '<div class="so-menu-pop' + (ui.menuOpen ? ' open' : '') + '" id="soMoreMenuPop" role="menu">' +
              '<div class="so-menu-heading">签核产物</div>' +
              '<button type="button" class="so-menu-item" id="btnSoCopyPrMd" role="menuitem"' + (!hasEmitters || state.boardDirty ? ' disabled' : '') + '><span>复制 PR 评审汇总</span><span class="mono">MD</span></button>' +
              '<button type="button" class="so-menu-item" id="btnSoDlSarif" role="menuitem"' + (!hasEmitters || state.boardDirty ? ' disabled' : '') + '><span>下载 SARIF 2.1.0</span><span class="mono">.sarif</span></button>' +
              '<button type="button" class="so-menu-item" id="btnSoDlJunit" role="menuitem"' + (!hasEmitters || state.boardDirty ? ' disabled' : '') + '><span>下载 JUnit XML</span><span class="mono">.xml</span></button>' +
              '<div class="so-menu-sep"></div>' +
              '<div class="so-menu-heading">流水线模板</div>' +
              '<button type="button" class="so-menu-item" id="btnSoGenTpl" role="menuitem"' + (state.vcs.ciTplBusy ? ' disabled' : '') + '><span>' + (state.vcs.ciTplBusy ? '正在生成模板…' : '生成 CI 配置模板') + '</span><span class="mono">配置</span></button>' +
            '</div>' +
          '</div>';

        const sel = slotEl.querySelector('#soTargetSelect');
        if (sel) {
          sel.addEventListener('change', () => {
            invalidateSignoff();
            state.vcs.ciTarget = sel.value;
            Router.updateToolbar();
          });
        }
        const btnCollision3d = slotEl.querySelector('#btnSoCollision3d');
        if (btnCollision3d) {
          const singleCheck = document.getElementById('wbCollision');
          if (singleCheck) {
            singleCheck.disabled = btnCollision3d.disabled;
            singleCheck.textContent = btnCollision3d.textContent;
          }
          btnCollision3d.addEventListener('click', () => {
            runCollision3DCheck();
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
          btnMenu.addEventListener('click', (ev) => {
            ev.stopPropagation();
            ui.menuOpen = !ui.menuOpen;
            pop.classList.toggle('open', ui.menuOpen);
            btnMenu.setAttribute('aria-expanded', ui.menuOpen ? 'true' : 'false');
          });
        }
        const closeMenu = () => {
          ui.menuOpen = false;
          if (pop) pop.classList.remove('open');
          if (btnMenu) btnMenu.setAttribute('aria-expanded', 'false');
        };
        const btnCopyPr = slotEl.querySelector('#btnSoCopyPrMd');
        if (btnCopyPr) {
          btnCopyPr.addEventListener('click', async () => {
            closeMenu();
            if (!await confirmSignoffExport()) return;
            const md = state.vcs.ciEmitters && state.vcs.ciEmitters.pr_comment_md;
            if (!md) return;
            const ok = await copyTextToClipboard(md);
            showBanner(ok ? '已复制 PR 评审汇总（Markdown）到剪贴板。' : '复制失败，请检查剪贴板权限。', ok ? 'ok' : 'warn');
          });
        }
        const btnSarif = slotEl.querySelector('#btnSoDlSarif');
        if (btnSarif) {
          btnSarif.addEventListener('click', async () => {
            closeMenu();
            if (!await confirmSignoffExport()) return;
            const s = state.vcs.ciEmitters && state.vcs.ciEmitters.sarif_json;
            if (s) {
              downloadTextBlob(s, 'eprjphys-ci.sarif.json', 'application/json;charset=utf-8');
              showBanner('已下载 SARIF 2.1.0 报告（eprjphys-ci.sarif.json）。', 'ok');
            }
          });
        }
        const btnJunit = slotEl.querySelector('#btnSoDlJunit');
        if (btnJunit) {
          btnJunit.addEventListener('click', async () => {
            closeMenu();
            if (!await confirmSignoffExport()) return;
            const x = state.vcs.ciEmitters && state.vcs.ciEmitters.junit_xml;
            if (x) {
              downloadTextBlob(x, 'eprjphys-ci.junit.xml', 'application/xml;charset=utf-8');
              showBanner('已下载 JUnit XML 测试报告（eprjphys-ci.junit.xml）。', 'ok');
            }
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
        const rep = currentSignoffReport();
        if (state.vcs.ciBusy && !rep) {
          panel.innerHTML = renderLoadingState();
          return;
        }
        if (!rep) {
          const hasBoard = Boolean(state.boardToken || String(state.vcs.boardPath || state.filename || '').trim());
          panel.innerHTML = '<div class="so-root"><button class="btn" type="button" data-integrity-open="margins">供电电压裕量分析</button>' +
            EDS.EmptyState({
              title: hasBoard ? '尚未运行硬件签核' : '请先连接工程与板文件',
              description: hasBoard
                ? '点击「运行签核」执行所选检查。可在设计规则的「检查方案」中调整检查项。'
                : '在顶部上下文栏点击「连接工程…」，指定工程目录与板文件后即可运行硬件签核。',
              actionHtml: hasBoard
                ? '<button type="button" class="btn btn-primary" id="btnSoEmptyRun">运行签核</button>'
                : '<button type="button" class="btn btn-primary" id="btnSoEmptyConnect">连接工程…</button>',
            }) +
            renderPipelineGuideCard(panel) +
            renderGeometryGates() +
            renderCollision3DSection() +
            renderTemplatesDrawer() +
          '</div>';

          const btnRun = panel.querySelector('#btnSoEmptyRun');
          if (btnRun) btnRun.addEventListener('click', () => vcsRunCiPipeline({ target: state.vcs.ciTarget || 'pr-fast' }));
          const btnConn = panel.querySelector('#btnSoEmptyConnect');
          if (btnConn) btnConn.addEventListener('click', () => EDS.openConnectWizard());
          bindCollision3DEvents(panel);
          bindTemplateDrawerEvents(panel);
          return;
        }

        const groups = collectFindings(rep);
        const byFindingId = new Map(groups.all.map((f) => [f._fid, f]));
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
          ? '<div class="si-warn-strip so-stale-strip" role="status" aria-live="polite" style="margin-bottom:var(--sp-2);"><span class="badge warn">画布已变更</span><span>当前显示上次签核结果（仅供参考），点击右上角「同步并重新签核」以同步最新画布并导出。</span></div>'
          : '';
        const header = rep._live
          ? renderLiveProgressBanner()
          : staleStrip +
            '<button class="btn" type="button" data-integrity-open="margins">供电电压裕量分析</button>' +
            renderVerdictBanner(rep, deriveSignoffInfo(rep), groups) +
            (skippedS6 ? renderS6SkippedDiagnosticCard(skippedS6, rep, false) : '');
        panel.innerHTML = '<div class="so-root">' +
          header +
          renderStagePipeline(stages, sel) +
          renderReportMetricsStrip(rep, ctx) +
          renderFindingsSection(rep, groups, sel) +
          (rep._live ? '' : renderPipelineGuideCard(panel) + renderGeometryGates() + renderCollision3DSection()) +
          (rep._live ? '' : renderTemplatesDrawer()) +
        '</div>';
        if (continuing) {
          const root = panel.querySelector('.so-root');
          if (root) root.scrollTop = rootTop;
          panel.scrollTop = panelTop;
        }

        // StageCard selection (click & keyboard)
        panel.querySelectorAll('.so-stage-grid .eds-stage-card[data-stage-id]').forEach((card) => {
          const sid = card.getAttribute('data-stage-id');
          const st = stages.find((s) => String(s.id || s.name || '') === sid);
          if (!stageIsReady(st)) return;
          const pick = () => {
            AppStore.select({ ws: 'signoff', kind: 'stage', id: sid, item: st, label: stageDisplayName(st) });
            panel.querySelectorAll('.so-stage-grid .eds-stage-card').forEach((c) => c.classList.toggle('selected', c === card));
            panel.querySelectorAll('.so-finding-row').forEach((r) => r.classList.remove('selected'));
          };
          card.addEventListener('click', pick);
          card.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              pick();
            }
          });
        });

        // Stage filter pills
        panel.querySelectorAll('.so-filter-pill[data-stage-filter]').forEach((pill) => {
          pill.addEventListener('click', () => {
            const v = pill.getAttribute('data-stage-filter') || '';
            ui.stageFilter = v || null;
            Router.refreshActive();
          });
        });
        const btnClearFilter = panel.querySelector('#btnSoClearFilter');
        if (btnClearFilter) {
          btnClearFilter.addEventListener('click', () => {
            ui.stageFilter = null;
            Router.refreshActive();
          });
        }

        // Finding row selection + deep-link button
        panel.querySelectorAll('.so-finding-row[data-fid]').forEach((row) => {
          const fid = row.getAttribute('data-fid');
          const finding = byFindingId.get(fid);
          if (!finding) return;
          const pick = () => {
            AppStore.select({ ws: 'signoff', kind: 'finding', id: fid, item: finding, label: findingRuleName(finding) });
            panel.querySelectorAll('.so-finding-row').forEach((r) => r.classList.toggle('selected', r === row));
            panel.querySelectorAll('.so-stage-grid .eds-stage-card').forEach((c) => c.classList.remove('selected'));
          };
          row.addEventListener('click', (ev) => {
            if (ev.target && ev.target.closest('.so-jump-btn, .so-locate-btn')) return;
            pick();
          });
          row.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter' || ev.key === ' ') {
              ev.preventDefault();
              pick();
            }
          });
        });

        panel.querySelectorAll('.so-locate-btn[data-fid]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const fid = btn.getAttribute('data-fid');
            const finding = byFindingId.get(fid);
            if (finding) locateSignoffFindingInEda(finding);
          });
        });

        panel.querySelectorAll('.so-jump-btn[data-fid]').forEach((btn) => {
          btn.addEventListener('click', (ev) => {
            ev.stopPropagation();
            const fid = btn.getAttribute('data-fid');
            const finding = byFindingId.get(fid);
            if (finding) navigateToFinding(finding);
          });
        });

        panel.querySelectorAll('[data-so-rerun-s6]').forEach((btn) => {
          btn.addEventListener('click', () => rerunS6WithSchematicRefresh(rep));
        });
        panel.querySelectorAll('[data-so-toggle-s6-diag]').forEach((btn) => {
          btn.addEventListener('click', () => {
            ui.s6DiagCollapsed = !ui.s6DiagCollapsed;
            const card = btn.closest ? btn.closest('[data-so-s6-diag]') : panel.querySelector('[data-so-s6-diag]');
            if (card && card.classList) card.classList.toggle('is-collapsed', ui.s6DiagCollapsed);
            btn.setAttribute('aria-expanded', String(!ui.s6DiagCollapsed));
            btn.textContent = ui.s6DiagCollapsed ? '展开 ▾' : '收起 ▴';
          });
        });

        bindCollision3DEvents(panel);
        bindTemplateDrawerEvents(panel);
      },
      renderInspector(sel, ctx) {
        const rep = currentSignoffReport();
        // Router also replaces the inspector on the queued context refresh,
        // separately from the workspace render. Snapshot each replacement.
        const body = document.getElementById?.('edsInspectorBody');
        const key = sel && sel.ws === 'signoff' && sel.item ? sel.kind + ':' + sel.id : null;
        ui.inspectorView = key && body?.firstElementChild?.dataset.soSelection === key
          ? {
              top: body.scrollTop,
              open: Array.from(body.querySelectorAll('details'), (node) => node.open),
            }
          : null;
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
        if (body.firstElementChild && sel && sel.ws === 'signoff' && sel.item) {
          body.firstElementChild.dataset.soSelection = sel.kind + ':' + sel.id;
        }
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
          btnLocateEda.addEventListener('click', () => locateSignoffFindingInEda(sel.item));
        }
        const btnJump = body.querySelector('#btnInsSoJump');
        if (btnJump && sel && sel.item) {
          btnJump.addEventListener('click', () => navigateToFinding(sel.item));
        }
        const btnWaive = body.querySelector('#btnInsSoWaiveFinding');
        if (btnWaive && sel && sel.item) {
          btnWaive.addEventListener('click', () => {
            const f = sel.item;
            const parsedLoc = parseFindingMessageAndLocation(f);
            if (typeof openDesignRulesModal === 'function') {
              openDesignRulesModal('mf_waivers', {
                prefillWaiver: {
                  rule_id: findingCode(f),
                  scope: f.net || f.refdes || parsedLoc.fileLoc || '*',
                  reason: '',
                },
              });
            }
          });
        }
        const btnEditRule = body.querySelector('#btnInsSoEditRuleFromFinding');
        if (btnEditRule && sel && sel.item) {
          btnEditRule.addEventListener('click', () => {
            const rid = String((sel.item && sel.item.rule_id) || '');
            if (typeof openDesignRulesModal === 'function') {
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

    function bindTemplateDrawerEvents(panel) {
      const btnClose = panel.querySelector('#btnSoCloseTpl');
      if (btnClose) {
        btnClose.addEventListener('click', () => {
          state.vcs.ciTplOpen = false;
          Router.refreshActive();
        });
      }
      const btnCopy = panel.querySelector('#btnSoCopyManifest');
      if (btnCopy) {
        btnCopy.addEventListener('click', async () => {
          const txt = state.vcs.ciTemplates && state.vcs.ciTemplates.manifest_yaml;
          if (!txt) return;
          const ok = await copyTextToClipboard(txt, { format: 'yaml', source: 'ci_template_manifest' });
          showBanner(ok ? '已复制 eprjphys.yaml 模板内容。' : '复制失败。', ok ? 'ok' : 'warn');
        });
      }
      const btnDl = panel.querySelector('#btnSoDlManifest');
      if (btnDl) {
        btnDl.addEventListener('click', () => {
          const txt = state.vcs.ciTemplates && state.vcs.ciTemplates.manifest_yaml;
          if (txt) downloadTextBlob(txt, 'eprjphys.yaml', 'text/yaml;charset=utf-8');
        });
      }
      panel.querySelectorAll('.so-dl-wf[data-wf]').forEach((b) => {
        b.addEventListener('click', () => {
          const wfPath = b.getAttribute('data-wf');
          const txt = state.vcs.ciTemplates && state.vcs.ciTemplates.workflows && state.vcs.ciTemplates.workflows[wfPath];
          if (txt) downloadTextBlob(txt, (wfPath || 'ci.yml').split('/').pop(), 'text/yaml;charset=utf-8');
        });
      });
    }
  })();
