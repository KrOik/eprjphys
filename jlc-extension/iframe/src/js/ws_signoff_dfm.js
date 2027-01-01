  // ===== Sign-off Standalone Geometry Gates (Padcheck & Copper DFM) =====
  const WsSignoffDfm = (() => {
    const gateNames = { padcheck: '焊盘检查', dfm: '可制造性检查' };
    let gateView = null;
    let gateHost = null;
    let gateRunGen = 0;
    let activeDeps = null;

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

    function resolveDeps(deps) {
      if (deps && typeof deps === 'object') {
        activeDeps = deps;
        return deps;
      }
      if (activeDeps) return activeDeps;
      return {
        state: typeof state !== 'undefined' ? state : { vcs: {} },
        ui: { gateResultsCollapsed: false, gateSelectedId: null },
        AppStore: typeof AppStore !== 'undefined' ? AppStore : { getRuleSpec: () => null, select() {} },
        EDS: typeof EDS !== 'undefined' ? EDS : {},
        ProgressiveRunner: typeof ProgressiveRunner !== 'undefined' ? ProgressiveRunner : null,
        WorkspaceLayout: typeof WorkspaceLayout !== 'undefined' ? WorkspaceLayout : null,
        bridgeRequest: typeof bridgeRequest !== 'undefined' ? bridgeRequest : null,
        normalizeError: typeof normalizeError === 'function' ? normalizeError : null,
        escapeHtml: typeof escapeHtml === 'function' ? escapeHtml : String,
        edsNum: typeof edsNum === 'function' ? edsNum : (v) => (v != null && v !== '' && typeof v !== 'boolean' && Number.isFinite(Number(v)) ? Number(v) : null),
        formatLayerDisplay: typeof formatLayerDisplay === 'function' ? formatLayerDisplay : String,
        stripStandardCitations: typeof stripStandardCitations === 'function' ? stripStandardCitations : null,
      };
    }

    function fallbackRefdesList(f) {
      if (!f || typeof f !== 'object') return [];
      const out = [];
      const pushRef = (v) => {
        if (v == null) return;
        if (Array.isArray(v)) { v.forEach(pushRef); return; }
        String(v).split(',').map((s) => s.trim()).filter(Boolean).forEach((s) => {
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

    function fallbackNetList(f) {
      if (!f || typeof f !== 'object') return [];
      const out = [];
      const pushNet = (v) => {
        if (v == null) return;
        if (Array.isArray(v)) { v.forEach(pushNet); return; }
        String(v).split(',').map((s) => s.trim()).filter(Boolean).forEach((s) => {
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

    function fallbackBboxMm(f, numFn) {
      if (!f || typeof f !== 'object') return null;
      const m = f.metrics && typeof f.metrics === 'object' ? f.metrics : null;
      let cand = null;
      if (Array.isArray(f.overlap_bbox_mm) && f.overlap_bbox_mm.length === 4) cand = f.overlap_bbox_mm;
      else if (Array.isArray(f.keepout_bbox_mm) && f.keepout_bbox_mm.length === 4) cand = f.keepout_bbox_mm;
      else if (Array.isArray(f.bbox_mm) && f.bbox_mm.length === 4) cand = f.bbox_mm;
      else if (m && Array.isArray(m.bbox_mm) && m.bbox_mm.length === 4) cand = m.bbox_mm;
      if (!cand) return null;
      const nums = cand.map((v) => numFn(v));
      return nums.every((n) => n != null) ? nums : null;
    }

    function fallbackCoordsMm(f, numFn) {
      if (!f || typeof f !== 'object') return null;
      if (numFn(f.x_mm) != null && numFn(f.y_mm) != null) return [Number(f.x_mm), Number(f.y_mm)];
      const m = f.metrics && typeof f.metrics === 'object' ? f.metrics : null;
      for (const arr of [f.at_mm, f.location_mm, f.center_mm, m && m.at_mm, m && m.location_mm]) {
        if (Array.isArray(arr) && arr.length >= 2 && numFn(arr[0]) != null && numFn(arr[1]) != null) {
          return [Number(arr[0]), Number(arr[1])];
        }
      }
      const bbox = fallbackBboxMm(f, numFn);
      return bbox ? [0.5 * (bbox[0] + bbox[2]), 0.5 * (bbox[1] + bbox[3])] : null;
    }

    function formatObjectTokenZh(tok, refs) {
      const s = String(tok || '').trim();
      if (!s) return '';
      if (/^V\d+$|^VIA#/i.test(s)) return '过孔 ' + s;
      if (/^T\d+$|^TRK#/i.test(s)) return '走线 ' + s;
      if (/^P\d+$/i.test(s)) return '铜皮 ' + s;
      if (s.includes('.')) return '焊盘 ' + s;
      if (Array.isArray(refs) && refs.includes(s)) return '器件 ' + s;
      return s;
    }

    function normalizeGateFinding(row, kind, absIndex, deps, ruleCatalog, opts) {
      const d = resolveDeps(deps);
      const numFn = d.edsNum;
      const r = row && typeof row === 'object' ? row : {};
      const m = r.metrics && typeof r.metrics === 'object' ? r.metrics : {};
      const isWaived = Boolean((opts && opts.waived) || r._waived || r.waived_by);
      const code = String(r.code || r.rule_id || '').trim().toUpperCase();
      const canonicalRuleId = (kind === 'padcheck' && code && !code.startsWith('PADCHECK_'))
        ? ('PADCHECK_' + code)
        : (code || r.code || kind.toUpperCase());
      const catEntry = (ruleCatalog && typeof ruleCatalog === 'object' && code && ruleCatalog[code] && typeof ruleCatalog[code] === 'object')
        ? ruleCatalog[code]
        : null;
      const spec = DFM_GATE_SPECS_ZH[code] || PADCHECK_GATE_SPECS_ZH[code] || null;
      const ruleSpec = code && d.AppStore && typeof d.AppStore.getRuleSpec === 'function'
        ? d.AppStore.getRuleSpec(code)
        : null;
      const ruleTitleZh = String(
        m.rule_name_zh || (catEntry && catEntry.rule_name_zh) || r.rule_name || (spec && spec.name) || (ruleSpec && ruleSpec.name) || ''
      ).trim();
      const ruleDisplay = ruleTitleZh && ruleTitleZh !== code
        ? (code ? (code + ' · ' + ruleTitleZh) : ruleTitleZh)
        : (code || gateNames[kind] || '检查项');

      const refs = typeof d.extractFindingRefdesList === 'function' ? d.extractFindingRefdesList(r) : fallbackRefdesList(r);
      const nets = typeof d.extractFindingNetList === 'function' ? d.extractFindingNetList(r) : fallbackNetList(r);
      const coords = typeof d.extractFindingCoordsMm === 'function' ? d.extractFindingCoordsMm(r) : fallbackCoordsMm(r, numFn);
      const bboxMm = typeof d.extractFindingBboxMm === 'function' ? d.extractFindingBboxMm(r) : fallbackBboxMm(r, numFn);
      const coordText = coords
        ? ('(' + coords[0].toFixed(2) + ', ' + coords[1].toFixed(2) + ' mm)')
        : '';
      const layerRaw = r.layer || m.layer || '';
      const layerDisp = layerRaw
        ? (typeof d.formatLayerDisplay === 'function' ? d.formatLayerDisplay(layerRaw) : String(layerRaw))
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
        if (objectId && objectId.includes('↔')) {
          const parts = objectId.split(/\s*↔\s*/).filter(Boolean).map((tok) => formatObjectTokenZh(tok, refs));
          if (parts.length > 0) {
            subjectZh = parts.join(' ↔ ') + (nets.length > 0 ? ('（网络 ' + nets.join(' / ') + '）') : '');
          }
        } else if (objectId && /^V\d+$|^VIA#/i.test(objectId)) {
          subjectZh = '过孔 ' + objectId + (nets[0] ? ('（网络 ' + nets[0] + '）') : '');
        } else if (objectId && /^T\d+$|^TRK#/i.test(objectId)) {
          subjectZh = '走线 ' + objectId + (nets[0] ? ('（网络 ' + nets[0] + '）') : '');
        } else if (objectId && /^P\d+$/i.test(objectId)) {
          subjectZh = '铜皮 ' + objectId + (nets[0] ? ('（网络 ' + nets[0] + '）') : '');
        } else if (objectId && /^T\d+∠T\d+$/i.test(objectId)) {
          subjectZh = '走线拐点 ' + objectId + (nets[0] ? ('（网络 ' + nets[0] + '）') : '');
        } else if (objectId && objectId.includes('.')) {
          subjectZh = '焊盘 ' + objectId + (nets[0] ? ('（网络 ' + nets[0] + '）') : '');
        } else if (refs.length > 0) {
          subjectZh = '器件 ' + refs.join(' ↔ ');
        } else if (nets.length > 0) {
          subjectZh = '网络 ' + nets.join(' / ');
        }
      }

      // Derive measured vs threshold values & formatted string
      let measured = numFn(m.measured_value != null ? m.measured_value : r.measured);
      let threshold = numFn(m.threshold_value != null ? m.threshold_value : r.limit);
      let unit = String(m.unit || r.unit || (spec && spec.unit) || '').trim();
      let limitOp = String(m.limit_op || r.limit_op || (spec && spec.op) || '').trim();
      let measuredText = String(m.measured_text_zh || r.measured_text || '').trim();
      if (measured == null) {
        if (numFn(m.edge_gap_mm) != null) { measured = Number(m.edge_gap_mm); unit = unit || 'mm'; limitOp = limitOp || 'min'; }
        else if (numFn(m.gap_mm) != null) { measured = Number(m.gap_mm); unit = unit || 'mm'; limitOp = limitOp || 'min'; }
        else if (numFn(m.width_mm) != null && code === 'D002') { measured = Number(m.width_mm); unit = unit || 'mm'; limitOp = limitOp || 'min'; }
        else if (numFn(m.drill_mm) != null && code === 'D009') { measured = Number(m.drill_mm); unit = unit || 'mm'; limitOp = limitOp || 'min'; }
        else if (numFn(m.annular_ring_mm) != null) { measured = Number(m.annular_ring_mm); unit = unit || 'mm'; limitOp = limitOp || 'min'; }
        else if (numFn(m.angle_deg) != null) { measured = Number(m.angle_deg); unit = unit || '°'; limitOp = limitOp || 'min'; }
        else if (numFn(m.pad_mm) != null && code === 'D008') { measured = Number(m.pad_mm); unit = unit || 'mm'; limitOp = limitOp || 'range'; }
        else if (numFn(m.overlap_area_mm2) != null) { measured = Number(m.overlap_area_mm2); unit = unit || 'mm²'; limitOp = limitOp || 'zero'; }
        else if (numFn(m.outside_area_mm2) != null) { measured = Number(m.outside_area_mm2); unit = unit || 'mm²'; limitOp = limitOp || 'zero'; }
      }
      if (threshold == null) {
        if (numFn(m.threshold_mm) != null) threshold = Number(m.threshold_mm);
        else if (numFn(m.threshold_deg) != null) threshold = Number(m.threshold_deg);
        else if (limitOp === 'zero') threshold = 0;
      }
      if (!measuredText && measured != null) {
        const digits = unit === '°' ? 1 : (unit === '个' || unit === '组' || unit === '处' ? 0 : 3);
        const mFmt = measured.toFixed(digits) + (unit ? (' ' + unit) : '');
        if (threshold != null) {
          const opSym = limitOp === 'min' ? '≥ ' : (limitOp === 'max' ? '≤ ' : (limitOp === 'zero' ? '= ' : ''));
          measuredText = '提取值 ' + mFmt + ' / 阈值 ' + opSym + threshold.toFixed(digits) + (unit ? (' ' + unit) : '');
        } else if (code === 'D008' && numFn(m.drill_mm) != null) {
          measuredText = '提取外径 ' + mFmt + '（钻孔 ' + Number(m.drill_mm).toFixed(3) + ' mm）';
        } else {
          measuredText = '提取值 ' + mFmt;
        }
      }

      // Synthesize clear Chinese message if backend sent legacy English on known DFM/Padcheck rules
      let displayMessage = String(m.message_zh || '').trim();
      if (!displayMessage) {
        const hasCjk = /[\u4e00-\u9fff]/.test(rawMsg);
        if (hasCjk || !spec) {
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
      const rawWhyZh = String(m.why_zh || (catEntry && catEntry.why_zh) || r.why || (spec && spec.why) || (ruleSpec && ruleSpec.why) || '').trim();
      const whyZh = typeof d.stripStandardCitations === 'function' ? d.stripStandardCitations(rawWhyZh) : rawWhyZh;
      const fixZh = String(m.fix_zh || (catEntry && catEntry.fix_zh) || r.fix_hint || (spec && spec.fix) || (ruleSpec && ruleSpec.fix_hint) || (/[\u4e00-\u9fff]/.test(String(r.fix || '')) ? r.fix : '') || '').trim();
      const sev = String(r.severity || 'warning').toLowerCase();
      const fid = (isWaived ? 'gate_w_' : 'gate_') + kind + '_' + absIndex + '_' + (code || 'item');

      return Object.assign({}, r, {
        _fid: fid,
        _gateIndex: absIndex,
        _waived: isWaived,
        waived_by: r.waived_by || undefined,
        rule_id: canonicalRuleId,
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
        net: nets.join(','),
        nets,
        refdes: refs.join(','),
        refdes_list: refs,
        layer: layerRaw || null,
        layerDisp,
        measured,
        limit: threshold,
        limit_op: limitOp || undefined,
        unit: unit || undefined,
        measured_text: measuredText || undefined,
        why: whyZh || undefined,
        fix_hint: fixZh || r.fix || (catEntry && catEntry.fix) || undefined,
        stage: 'S4:constraints',
        blocks_signoff: isWaived ? false : sev === 'error',
        blocking_reason: isWaived ? 'waived' : (sev === 'error' ? 'severity_error' : 'severity_below_error'),
        location_scope: isBoardGlobal ? 'board_global' : 'point',
        isBoardGlobal,
        noLocateReasonZh,
      });
    }

    function gateSource(deps) {
      const d = resolveDeps(deps);
      const st = d.state || {};
      if (st.boardToken) return { board_token: st.boardToken };
      return st.vcs && st.vcs.boardPath ? { board_path: st.vcs.boardPath } : null;
    }

    function gateManifestParams(deps) {
      const d = resolveDeps(deps);
      const vcs = (d.state && d.state.vcs) || {};
      const params = {};
      if (vcs.repoRoot) params.repo_root = vcs.repoRoot;
      if (vcs.manifestPath) params.manifest_path = vcs.manifestPath;
      return params;
    }

    function gateCurrent(run, deps) {
      const d = resolveDeps(deps);
      if (!run || gateView !== run) return false;
      if (run.gen != null && run.gen !== gateRunGen) return false;
      const curToken = (d.state && d.state.boardToken) || null;
      if (run.boardToken !== undefined && run.boardToken !== curToken) return false;
      return JSON.stringify(gateSource(d)) === run.source;
    }

    function abortPending() {
      gateRunGen += 1;
      if (gateView && gateView.controller) {
        try { gateView.controller.abort(); } catch (_e) { /* ignore */ }
        gateView.controller = null;
      }
      if (gateView) gateView.busy = false;
      gateView = null;
    }

    function renderGeometryGates(deps) {
      const d = resolveDeps(deps);
      const source = gateSource(d);
      if (gateView && !gateCurrent(gateView, d)) {
        abortPending();
      }
      if (!source) return '';
      const padTip = '核查焊盘与孔径尺寸、阻焊桥、热焊盘连接及器件封装焊盘一致性，避免虚焊、连锡或钻孔偏位。';
      const dfmTip = '核查线宽/线距、孔环、铜皮到板边距离、丝印压焊盘等板厂加工工艺红线，降低制板与贴片风险。';
      return '<section class="so-section" data-so-geometry>' +
        '<div class="so-section-head"><h3 class="so-section-title">单项制板检查</h3>' +
        '<div class="so-gate-actions">' +
        '<button type="button" class="btn btn-xs" data-gate-run="padcheck" data-check-tip="' + padTip + '" title="' + padTip + '" aria-label="焊盘检查：' + padTip + '">焊盘检查</button>' +
        '<button type="button" class="btn btn-xs" data-gate-run="dfm" data-check-tip="' + dfmTip + '" title="' + dfmTip + '" aria-label="可制造性检查 (DFM)：' + dfmTip + '">可制造性检查 (DFM)</button>' +
        '</div></div>' +
        '<div class="so-section-sub">' + (source.board_token ? '使用已同步的 PCB' : '使用工程板文件') +
        '，单独运行；点击任意条目可展开规则说明并在右侧查看详情，点击「定位 / 跳转 EDA」可在画布聚焦。</div>' +
        '<div data-gate-bar></div><div data-gate-status role="status"></div><div data-gate-list></div></section>';
    }

    function normalizeGateError(err, context, d) {
      if (typeof d.normalizeError === 'function') {
        return d.normalizeError(err, context);
      }
      const raw = String((err && (err.user_message || err.message)) || err || '').trim();
      return {
        title: context || '制板检查失败',
        message: '操作未能完成，请重试。',
        hints: [],
        detail: raw,
        code: (err && (err.error_code || err.code)) || '',
        level: 'err',
      };
    }

    async function expandAllGateRows(run, deps) {
      const d = resolveDeps(deps);
      if (!run || run.busy || !gateCurrent(run, d)) return;
      if (run.localRows) {
        run.showAllLocal = true;
        run.rows = run.localRows.slice();
        run.page = 0;
        run.error = null;
        run.result = Object.assign({}, run.result, { page_size: run.localRows.length || 1 });
        paintGeometryGate(d);
        return;
      }
      const source = gateSource(d);
      if (!source || typeof d.bridgeRequest !== 'function') return;
      const opGen = ++run.opGen;
      const controller = new AbortController();
      run.busy = run.reading = true;
      run.error = null;
      run.message = '正在加载全部检查项…';
      run.controller = controller;
      paintGeometryGate(d);
      try {
        const full = await d.bridgeRequest('/api/v1/gate/' + run.kind, 'POST', {
          ...source,
          ...gateManifestParams(d),
          paged: false,
        }, { signal: controller.signal, timeoutMs: 120000 });
        if (!gateCurrent(run, d) || run.opGen !== opGen || controller.signal.aborted) return;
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
        run.error = null;
      } catch (err) {
        if (!gateCurrent(run, d) || run.opGen !== opGen || controller.signal.aborted || (err && (err.cancelled || err.canceled || err.name === 'AbortError'))) {
          if (gateCurrent(run, d) && run.opGen === opGen) {
            run.message = '';
            run.error = null;
          }
          return;
        }
        const normErr = normalizeGateError(err, '展开全部检查项失败', d);
        if (normErr.code === 'CANCELLED') {
          run.message = '';
          run.error = null;
          return;
        }
        run.message = '';
        run.error = {
          normalized: normErr,
          retryAction: 'expand_all',
          retryLabel: '重试展开全部',
        };
      } finally {
        if (run.opGen === opGen) {
          run.busy = run.reading = false;
          if (run.controller === controller) run.controller = null;
          if (gateCurrent(run, d)) paintGeometryGate(d);
        }
      }
    }

    function paintGeometryGate(deps) {
      const d = resolveDeps(deps);
      if (!gateHost?.isConnected) return;
      const run = gateView;
      const bar = gateHost.querySelector('[data-gate-bar]');
      const status = gateHost.querySelector('[data-gate-status]');
      const list = gateHost.querySelector('[data-gate-list]');
      gateHost.querySelectorAll('[data-gate-run]').forEach((b) => { b.disabled = !!run?.busy; });
      if (!run || !gateCurrent(run, d)) return;
      if (d.ProgressiveRunner && typeof d.ProgressiveRunner.paint === 'function') {
        if (run.busy) {
          if (run.reading) {
            const readingLabel = run.message || gateNames[run.kind];
            d.ProgressiveRunner.paint(bar, { state: 'running', current_label_zh: readingLabel }, {
              indeterminate: true,
              label: readingLabel,
              onCancel: () => run.controller?.abort(),
            });
          } else {
            d.ProgressiveRunner.paint(bar, run.progress || { current_label_zh: gateNames[run.kind] }, {
              onCancel: () => run.controller?.abort(),
            });
          }
        } else {
          d.ProgressiveRunner.paint(bar, null);
        }
      }
      if (status) {
        if (run.error && run.error.normalized) {
          const errState = run.error;
          const actions = [
            { label: errState.retryLabel || '重试', primary: true, dataAction: 'gate-retry' },
          ];
          if (d.EDS && typeof d.EDS.ErrorState === 'function') {
            status.innerHTML = d.EDS.ErrorState(errState.normalized, { compact: true, actions });
          } else {
            status.innerHTML = '<div class="eds-error-state is-compact" role="alert">' +
              '<div class="eds-error-title">' + d.escapeHtml(errState.normalized.title || '操作未能完成') + '</div>' +
              '<div class="eds-error-msg">' + d.escapeHtml(errState.normalized.message || '') + '</div>' +
              '<div class="eds-error-actions"><button type="button" class="btn btn-xs btn-primary" data-error-action="gate-retry">' +
                d.escapeHtml(errState.retryLabel || '重试') + '</button></div></div>';
          }
          const retryBtn = typeof status.querySelector === 'function'
            ? status.querySelector('[data-error-action="gate-retry"]')
            : null;
          if (retryBtn) {
            retryBtn.onclick = () => {
              if (errState.retryAction === 'expand_all') expandAllGateRows(run, d);
              else if (errState.retryAction === 'load_page') loadGatePage(run, errState.retryPage, d);
              else runGeometryGate(errState.retryKind || run.kind, d);
            };
          }
        } else {
          status.textContent = run.message || '';
        }
      }
      if (!list) return;
      if (!run.result) {
        list.innerHTML = '';
        return;
      }
      const r = run.result;
      const esc = d.escapeHtml;
      const ui = d.ui || {};
      const counts = r.summary || {};
      const rows = Array.isArray(run.rows) ? run.rows : [];
      const waivedRaw = Array.isArray(r.waived_findings) ? r.waived_findings : [];
      const total = r.findings_slice?.total ?? (run.localRows ? run.localRows.length : (Array.isArray(r.findings) ? r.findings.length : rows.length));
      const size = run.showAllLocal ? (total || 1) : (r.page_size || Math.max(total, rows.length, 1));
      const start = run.showAllLocal ? 0 : (run.page * size);
      const pages = run.showAllLocal ? 1 : Math.max(1, Math.ceil(total / size));
      const remaining = Math.max(0, total - rows.length);
      const errCount = counts.errors != null
        ? Number(counts.errors)
        : rows.filter((x) => String((x && x.severity) || '').toLowerCase() === 'error').length;
      const warnCount = counts.warnings != null
        ? Number(counts.warnings)
        : rows.filter((x) => /^warn/i.test(String((x && x.severity) || ''))).length;
      const waivedCount = counts.waived != null ? Number(counts.waived) : waivedRaw.length;
      const label = r.runnable === false
        ? '条件不足'
        : (!r.passed
            ? '存在阻断项'
            : (waivedCount > 0 ? '已豁免通过' : '无阻断项'));

      const validGateFilters = ['all', 'active', 'waived'];
      const gateFilter = waivedCount > 0 && validGateFilters.includes(ui.gateFilter)
        ? ui.gateFilter
        : 'all';

      let html = '<div class="so-gate-summary-bar">' +
        '<div class="so-gate-actions" style="margin:0;">' +
          '<strong>' + esc(gateNames[run.kind] + ' · ' + label) + '</strong>' +
          '<span class="so-verdict-chip' + (errCount > 0 ? ' is-fail' : '') + '">错误 ' + errCount + '</span>' +
          '<span class="so-verdict-chip' + (warnCount > 0 ? ' is-warn' : '') + '">警告 ' + warnCount + '</span>' +
          (waivedCount > 0 ? '<span class="so-verdict-chip is-waived">已豁免 ' + waivedCount + '</span>' : '') +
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

      if (waivedCount > 0) {
        html += '<div class="so-findings-controls" role="tablist" aria-label="制板检查筛选">' +
          '<button type="button" class="so-filter-pill' + (gateFilter === 'all' ? ' active' : '') + '" role="tab" aria-selected="' + (gateFilter === 'all' ? 'true' : 'false') + '" data-gate-filter="all">全部（' + (total + waivedCount) + '）</button>' +
          '<button type="button" class="so-filter-pill' + (gateFilter === 'active' ? ' active' : '') + '" role="tab" aria-selected="' + (gateFilter === 'active' ? 'true' : 'false') + '" data-gate-filter="active">有效（' + total + '）</button>' +
          '<button type="button" class="so-filter-pill' + (gateFilter === 'waived' ? ' active' : '') + '" role="tab" aria-selected="' + (gateFilter === 'waived' ? 'true' : 'false') + '" data-gate-filter="waived">已豁免（' + waivedCount + '）</button>' +
        '</div>';
      }

      if (gateFilter !== 'waived' && pages > 1 && (r.page_id || (run.localRows && !run.showAllLocal))) {
        html += '<div class="so-gate-actions"><button class="btn btn-xs" type="button" data-gate-prev' +
          (run.busy || !run.page ? ' disabled' : '') + '>上一页</button>' +
          '<label>第 <input type="number" class="num-input" min="1" max="' + pages +
          '" value="' + (run.page + 1) + '" data-gate-page' + (run.busy ? ' disabled' : '') + '> / ' + pages +
          ' 页</label><button class="btn btn-xs" type="button" data-gate-next' +
          (run.busy || run.page + 1 >= pages ? ' disabled' : '') + '>下一页</button></div>';
      }

      const names = { error: '错误', warning: '警告', warn: '警告', info: '提示' };
      const ruleCatalog = r.rule_catalog && typeof r.rule_catalog === 'object' ? r.rule_catalog : null;
      const normalizedRows = rows.map((row, i) => normalizeGateFinding(row, run.kind, start + i, d, ruleCatalog, { waived: false }));
      const normalizedWaivedRows = waivedRaw.map((row, i) => normalizeGateFinding(row, run.kind, i, d, ruleCatalog, { waived: true }));
      run.normalizedRows = normalizedRows;
      run.normalizedWaivedRows = normalizedWaivedRows;

      const renderGateRowItem = (norm, rowKey, numLabel) => {
        const isWaived = Boolean(norm._waived);
        const sev = String(norm.severity || 'warning').toLowerCase();
        const rowCls = isWaived ? 'is-waived' : (sev === 'error' ? 'is-blocker' : (sev === 'info' ? 'is-info' : 'is-warn'));
        const sevName = isWaived ? '已豁免' : (names[sev] || norm.severity || '警告');
        const isSel = ui.gateSelectedId === norm._fid || (d.AppStore && d.AppStore.selection && d.AppStore.selection.id === norm._fid);
        const canLoc = typeof d.canCrossProbeFinding === 'function' ? d.canCrossProbeFinding(norm) : false;
        const metaTokens = [
          norm.objectId ? ('对象 ' + norm.objectId) : '',
          norm.nets && norm.nets.length ? ('网络 ' + norm.nets.join('/')) : '',
          norm.layerDisp ? ('层 ' + norm.layerDisp) : '',
          norm.coordText ? ('坐标 ' + norm.coordText) : (norm.isBoardGlobal ? '范围 全板级（无局部坐标）' : ''),
          norm.measured_text || '',
        ].filter(Boolean);
        const expText = isWaived && norm.waived_by && norm.waived_by.expires_on
          ? ('到期 ' + norm.waived_by.expires_on)
          : '';
        const waivedBadge = isWaived && d.EDS && typeof d.EDS.VerdictBadge === 'function'
          ? d.EDS.VerdictBadge('waived', { label: '已豁免' })
          : '';

        const actionHtml = canLoc
          ? '<button type="button" class="btn btn-xs so-gate-locate-btn" data-gate-locate="' + esc(rowKey) + '" title="在 PCB 画布聚焦并跳转定位到该坐标/对象">定位 / 跳转 EDA</button>'
          : '<span class="so-verdict-chip" title="' + esc(norm.noLocateReasonZh) + '">全板级 · 无局部坐标</span>';

        const detailHtml = isSel && (norm.why || norm.fix_hint)
          ? '<div class="so-gate-row-detail">' +
              (norm.why ? '<div><strong>规则说明：</strong>' + esc(norm.why) + '</div>' : '') +
              (norm.fix_hint ? '<div><strong>整改建议：</strong>' + esc(norm.fix_hint) + '</div>' : '') +
            '</div>'
          : '';

        return '<div class="so-gate-row ' + rowCls + (isSel ? ' selected' : '') + '" data-gate-row="' + esc(rowKey) + '" data-fid="' + esc(norm._fid) + '" tabindex="0" role="button">' +
          '<div class="so-finding-head">' +
            '<div class="so-finding-title">' +
              waivedBadge +
              '<strong class="mono">' + numLabel + ' · ' + esc((isWaived ? '' : (sevName + ' ')) + (norm.code || norm.rule_id)) + '</strong>' +
              (norm.ruleTitleZh ? '<span>' + esc(norm.ruleTitleZh) + '</span>' : '') +
              (norm.objectId ? '<span class="so-verdict-chip mono">' + esc(norm.objectId) + '</span>' : '') +
              (norm.coordText ? '<span class="so-verdict-chip mono">' + esc(norm.coordText) + '</span>' : '') +
              (expText ? '<span class="so-verdict-chip mono">' + esc(expText) + '</span>' : '') +
            '</div>' +
            '<span class="so-finding-links">' + actionHtml + '</span>' +
          '</div>' +
          '<div class="so-finding-msg">' + esc(norm.displayMessage) + '</div>' +
          (metaTokens.length > 0 ? '<div class="so-finding-foot"><span class="so-finding-meta">' + esc(metaTokens.join(' · ')) + '</span></div>' : '') +
          detailHtml +
        '</div>';
      };

      if (gateFilter !== 'waived') {
        if (normalizedRows.length === 0) {
          html += '<div class="so-pass-notice"><span>✓ ' + esc(gateNames[run.kind]) +
            (waivedCount > 0 ? ('无未豁免违规项（已豁免 ' + waivedCount + ' 项）。') : '全部通过，未发现违规或警告项。') +
            '</span><span class="mono">0 错误 · 0 警告' + (waivedCount > 0 ? (' · ' + waivedCount + ' 已豁免') : '') + '</span></div>';
        } else {
          html += '<div class="so-gate-rows">' + normalizedRows.map((norm, i) => renderGateRowItem(norm, String(i), String(start + i + 1))).join('') + '</div>';
        }
      }

      if (normalizedWaivedRows.length > 0 && gateFilter !== 'active') {
        const openWaived = gateFilter === 'waived' || normalizedRows.length === 0;
        html += '<details class="so-finding-group" data-gate-group="waived"' + (openWaived ? ' open' : '') + '>' +
          '<summary data-so-group-count="waived">已豁免（' + normalizedWaivedRows.length + '）</summary>' +
          '<div class="so-gate-rows" data-so-finding-list="waived">' +
            normalizedWaivedRows.map((norm, i) => renderGateRowItem(norm, 'w_' + i, 'W' + (i + 1))).join('') +
          '</div>' +
        '</details>';
      }

      if (gateFilter !== 'waived' && remaining > 0) {
        html += '<div class="so-gate-actions"><button class="btn btn-xs" type="button" data-gate-expand-all' +
          (run.busy ? ' disabled' : '') + '>展开全部（共 ' + total + ' 项，还有 ' + remaining + ' 项）</button></div>';
      }
      html += '</div>';

      list.innerHTML = html;
      const rowLookup = new Map();
      normalizedRows.forEach((norm, i) => rowLookup.set(String(i), norm));
      normalizedWaivedRows.forEach((norm, i) => rowLookup.set('w_' + i, norm));

      list.querySelectorAll('[data-gate-filter]').forEach((btn) => {
        btn.onclick = () => {
          const next = btn.getAttribute('data-gate-filter') || 'all';
          ui.gateFilter = (ui.gateFilter === next && next !== 'all') ? 'all' : next;
          paintGeometryGate(d);
        };
      });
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
      if (prev) prev.onclick = () => loadGatePage(run, run.page - 1, d);
      if (next) next.onclick = () => loadGatePage(run, run.page + 1, d);
      if (jump) jump.onchange = () => {
        const n = Number(jump.value);
        if (Number.isInteger(n) && n >= 1 && n <= pages) loadGatePage(run, n - 1, d);
        else jump.value = String(run.page + 1);
      };
      list.querySelectorAll('[data-gate-expand-all]').forEach((btn) => {
        btn.onclick = () => expandAllGateRows(run, d);
      });
      list.querySelectorAll('.so-gate-locate-btn[data-gate-locate]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const key = String(btn.getAttribute('data-gate-locate') || '');
          const norm = rowLookup.get(key);
          if (norm) {
            ui.gateSelectedId = norm._fid;
            d.AppStore?.select?.({ ws: 'signoff', kind: 'check_finding', id: norm._fid, item: norm, label: norm.rule_name });
            d.locateSignoffFindingInEda?.(norm);
          }
        });
      });
      list.querySelectorAll('.so-gate-row[data-gate-row]').forEach((rowEl) => {
        const key = String(rowEl.getAttribute('data-gate-row') || '');
        const norm = rowLookup.get(key);
        if (!norm) return;
        const pickRow = () => {
          const selectedFid = norm._fid;
          ui.gateSelectedId = selectedFid;
          d.AppStore?.select?.({ ws: 'signoff', kind: 'check_finding', id: selectedFid, item: norm, label: norm.rule_name });
          if (d.WorkspaceLayout && typeof d.WorkspaceLayout.setCollapsed === 'function' && d.WorkspaceLayout.collapsed()) {
            d.WorkspaceLayout.setCollapsed(false);
          }
          paintGeometryGate(d);
          const allRows = typeof list.querySelectorAll === 'function'
            ? Array.from(list.querySelectorAll('.so-gate-row[data-gate-row]'))
            : [];
          const restoredRow = allRows.find((el) => typeof el.getAttribute === 'function' && el.getAttribute('data-fid') === selectedFid)
            || (typeof list.querySelector === 'function' ? list.querySelector('.so-gate-row[data-gate-row="' + key + '"]') : null);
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

    async function loadGatePage(run, index, deps) {
      const d = resolveDeps(deps);
      if (!run || run.busy || !gateCurrent(run, d) || index === run.page) return;
      if (run.localRows) {
        const size = run.result.page_size;
        run.rows = run.localRows.slice(index * size, (index + 1) * size);
        run.page = index;
        paintGeometryGate(d);
        return;
      }
      if (typeof d.bridgeRequest !== 'function') return;
      const opGen = ++run.opGen;
      const controller = new AbortController();
      run.busy = run.reading = true;
      run.error = null;
      run.message = '正在读取结果页…';
      run.controller = controller;
      paintGeometryGate(d);
      try {
        const reply = await d.bridgeRequest('/api/v1/results/page', 'POST', {
          ...gateSource(d), kind: run.kind, page_id: run.result.page_id, index,
        }, { signal: controller.signal, timeoutMs: 30000 });
        if (!gateCurrent(run, d) || run.opGen !== opGen || controller.signal.aborted) return;
        if (reply.page_id !== run.result.page_id || reply.index !== index || !Array.isArray(reply.items)) {
          throw new Error('未能读取该页，请重新检查。');
        }
        run.rows = reply.items;
        run.page = index;
        run.message = '';
        run.error = null;
      } catch (err) {
        if (!gateCurrent(run, d) || run.opGen !== opGen || controller.signal.aborted || (err && (err.cancelled || err.canceled || err.name === 'AbortError'))) {
          if (gateCurrent(run, d) && run.opGen === opGen) {
            run.message = '';
            run.error = null;
          }
          return;
        }
        const normErr = normalizeGateError(err, '读取结果页失败', d);
        if (normErr.code === 'CANCELLED') {
          run.message = '';
          run.error = null;
          return;
        }
        run.message = '';
        run.error = {
          normalized: normErr,
          retryAction: 'load_page',
          retryPage: index,
          retryLabel: '重试加载第 ' + (index + 1) + ' 页',
        };
      } finally {
        if (run.opGen === opGen) {
          run.busy = run.reading = false;
          if (run.controller === controller) run.controller = null;
          if (gateCurrent(run, d)) paintGeometryGate(d);
        }
      }
    }

    async function runGeometryGate(kind, deps) {
      const d = resolveDeps(deps);
      const source = gateSource(d);
      if (!source || !gateNames[kind] || !d.ProgressiveRunner || typeof d.ProgressiveRunner.run !== 'function') return;
      if (gateView && !gateCurrent(gateView, d)) {
        abortPending();
      }
      if (gateView?.busy) return;
      if (d.ui) d.ui.gateResultsCollapsed = false;
      const gen = ++gateRunGen;
      const controller = new AbortController();
      const run = {
        kind,
        source: JSON.stringify(source),
        boardToken: (d.state && d.state.boardToken) || null,
        gen,
        opGen: 0,
        busy: true,
        controller,
        page: 0,
        error: null,
        message: '',
      };
      gateView = run;
      paintGeometryGate(d);
      try {
        const result = await d.ProgressiveRunner.run({
          endpoint: '/api/v1/gate/' + kind,
          payload: { ...source, ...gateManifestParams(d), paged: true },
          signal: controller.signal,
          timeoutMs: 120000,
          onProgress: (p) => {
            if (!gateCurrent(run, d)) {
              try { controller.abort(); } catch (_e) { /* ignore */ }
              return;
            }
            run.progress = p;
            paintGeometryGate(d);
          },
        });
        if (!gateCurrent(run, d) || controller.signal.aborted) return;
        const rows = (result && result.findings) || [];
        // Keep the DOM bounded even when a legacy server sends all findings.
        if (!result.page_id && rows.length > 100) {
          run.localRows = rows;
          run.result = { ...result, page_size: 100 };
          run.rows = rows.slice(0, 100);
        } else {
          run.result = result;
          run.rows = rows;
        }
        run.error = null;
        run.message = '';
        // Keep right-hand inspector synced if the selected finding moved to waived_findings.
        const sel = d.AppStore && d.AppStore.selection;
        if (sel && sel.ws === 'signoff' && sel.kind === 'check_finding' && sel.item && String(sel.item._fid || '').startsWith('gate_')) {
          const prevItem = sel.item;
          const ruleCatalog = result && result.rule_catalog && typeof result.rule_catalog === 'object' ? result.rule_catalog : null;
          const normActive = run.rows.map((row, i) => normalizeGateFinding(row, run.kind, i, d, ruleCatalog, { waived: false }));
          const normWaived = (Array.isArray(result && result.waived_findings) ? result.waived_findings : [])
            .map((row, i) => normalizeGateFinding(row, run.kind, i, d, ruleCatalog, { waived: true }));
          const allNorm = normActive.concat(normWaived);
          const matched = allNorm.find((it) => it._fid === prevItem._fid)
            || allNorm.find((it) => it.rule_id === prevItem.rule_id && String(it.refdes || '') === String(prevItem.refdes || '') && String(it.net || '') === String(prevItem.net || ''));
          if (matched) {
            if (d.ui) d.ui.gateSelectedId = matched._fid;
            d.AppStore?.select?.({ ws: 'signoff', kind: 'check_finding', id: matched._fid, item: matched, label: matched.rule_name });
          }
        }
      } catch (err) {
        if (!gateCurrent(run, d)) return;
        if ((err && (err.cancelled || err.canceled || err.name === 'AbortError')) || controller.signal.aborted) {
          run.error = null;
          run.message = '已取消' + gateNames[kind] + '。';
          return;
        }
        const normErr = normalizeGateError(err, gateNames[kind] + '失败', d);
        if (normErr.code === 'CANCELLED') {
          run.error = null;
          run.message = '已取消' + gateNames[kind] + '。';
          return;
        }
        run.message = '';
        run.error = {
          normalized: normErr,
          retryAction: 'run_gate',
          retryKind: kind,
          retryLabel: '重试' + gateNames[kind],
        };
      } finally {
        run.busy = false;
        if (run.controller === controller) run.controller = null;
        if (gateCurrent(run, d)) paintGeometryGate(d);
      }
    }

    function bindGeometryGates(panel, deps) {
      const d = resolveDeps(deps);
      gateHost = panel && typeof panel.querySelector === 'function' ? panel.querySelector('[data-so-geometry]') : null;
      if (!gateHost) return;
      gateHost.querySelectorAll('[data-gate-run]').forEach((b) => {
        b.onclick = () => runGeometryGate(b.dataset.gateRun, d);
      });
      paintGeometryGate(d);
    }

    function hasActiveGate(deps) {
      const d = resolveDeps(deps);
      return Boolean(gateView && gateView.result && gateCurrent(gateView, d));
    }

    function refreshActiveGate(deps) {
      const d = resolveDeps(deps);
      if (!gateView || gateView.busy || !gateView.result || !gateCurrent(gateView, d)) return false;
      runGeometryGate(gateView.kind, d);
      return true;
    }

    return {
      DFM_GATE_SPECS_ZH,
      PADCHECK_GATE_SPECS_ZH,
      normalizeGateFinding,
      gateSource,
      gateCurrent,
      hasActiveGate,
      refreshActiveGate,
      renderGeometryGates,
      expandAllGateRows,
      paintGeometryGate,
      loadGatePage,
      runGeometryGate,
      bindGeometryGates,
      abortPending,
    };
  })();

  if (typeof module !== 'undefined' && module && module.exports && (typeof globalThis === 'undefined' || module !== globalThis.module)) {
    Object.assign(module, { exports: WsSignoffDfm });
  }
  if (typeof globalThis !== 'undefined' && typeof process !== 'undefined' && process.versions && process.versions.node) {
    Object.assign(globalThis, { WsSignoffDfm });
  }
