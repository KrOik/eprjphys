  // The bundled task module is also the host's DRC implementation. Resolve
  // at call time so both paths use the active module after a task update.
  const PhysicsPatching = (() => {
    let activeDeps = null;

    function createFallbackStore(st) {
      const target = st && typeof st === 'object' ? st : {};
      const applyRoot = (patch) => {
        if (patch && typeof patch === 'object') Object.assign(target, patch);
        return target;
      };
      const applyVcs = (patch) => {
        if (patch && typeof patch === 'object') {
          if (!target.vcs || typeof target.vcs !== 'object') target.vcs = {};
          Object.assign(target.vcs, patch);
        }
        return target.vcs;
      };
      return {
        patchBoard: applyRoot,
        patchAnalysis: applyRoot,
        patchCanvas: applyRoot,
        patchEngine: applyRoot,
        patchVcs: applyVcs,
        patchSignoff: applyVcs,
        refresh() {},
      };
    }

    function buildDefaultDeps(overrides) {
      const o = overrides && typeof overrides === 'object' ? overrides : null;
      const st = o && o.state !== undefined ? o.state : (typeof state !== 'undefined' ? state : { vcs: {} });
      const store = (o && o.AppStore)
        || (typeof AppStore !== 'undefined' && AppStore && typeof AppStore.patchAnalysis === 'function' && (!o || o.state === undefined)
          ? AppStore
          : createFallbackStore(st));
      const base = {
        state: st,
        AppStore: store,
        $: typeof $ === 'function' ? $ : (id) => (typeof document !== 'undefined' ? document.getElementById(id) : null),
        PhysicsComparison: typeof PhysicsComparison !== 'undefined' ? PhysicsComparison : null,
        PhysicsPanel: typeof PhysicsPanel !== 'undefined' ? PhysicsPanel : null,
        EpTelemetry: typeof EpTelemetry !== 'undefined' ? EpTelemetry : null,
        EpConfigBus: typeof EpConfigBus !== 'undefined' ? EpConfigBus : null,
        buildRuleOverridesPayload: typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload : null,
        buildIntentPayloadForSave: typeof buildIntentPayloadForSave === 'function' ? buildIntentPayloadForSave : null,
        renderIntentDrawer: typeof renderIntentDrawer === 'function' ? renderIntentDrawer : null,
        setPhyIssuesFolded: typeof setPhyIssuesFolded === 'function' ? setPhyIssuesFolded : null,
        nativeStitchPatch: typeof nativeStitchPatch === 'function' ? nativeStitchPatch : nativeStitchPatchImpl,
        runPostPatchAutoRecheck: typeof runPostPatchAutoRecheck === 'function' ? runPostPatchAutoRecheck : runPostPatchAutoRecheckImpl,
        invalidateStitchPreview: typeof invalidateStitchPreview === 'function' ? invalidateStitchPreview : invalidateStitchPreviewImpl,
        syncStitchActions: typeof syncStitchActions === 'function' ? syncStitchActions : syncStitchActionsImpl,
        getSelectedCandidatePatches: typeof getSelectedCandidatePatches === 'function' ? getSelectedCandidatePatches : getSelectedCandidatePatchesImpl,
        formatLinePatchSpec: typeof formatLinePatchSpec === 'function' ? formatLinePatchSpec : formatLinePatchSpecImpl,
        computeStitchFreqHint: typeof computeStitchFreqHint === 'function' ? computeStitchFreqHint : computeStitchFreqHintImpl,
      };
      return o ? Object.assign(base, o) : base;
    }

    function resolveDeps(deps) {
      if (deps && typeof deps === 'object') {
        activeDeps = buildDefaultDeps(deps);
        return activeDeps;
      }
      if (activeDeps) return activeDeps;
      return buildDefaultDeps();
    }

    function resetDeps() {
      activeDeps = null;
    }

  function extractDrcInfo(raw) {
    return eprjphysTaskModule.extractDrcInfo(raw);
  }

  function countNewlyIntroducedDrcErrors(beforeInfo, afterInfo) {
    return eprjphysTaskModule.diffDrcInfo(beforeInfo, afterInfo).newErrors;
  }

  const STITCH_STEP_ZH = {
    pad: '焊盘扇出',
    power: '电源缝合',
    return: '换层回流',
    ground: '地缝合',
  };

  const STITCH_SUB_REASON_ZH = {
    missing_opposite_layer_copper: {
      reason: '对侧参考层缺少重叠的同网铜皮，无法形成双层缝合落点',
      remedy: '建议在对侧层补充同网铺铜并重铺铜，或适当放宽缝合间距',
    },
    board_edge_clearance: {
      reason: '距板框或槽孔边界净空不足，无法放下缝合过孔焊盘',
      remedy: '建议减小缝合过孔外径或放宽板边内缩间距',
    },
    narrow_copper_or_cutout: {
      reason: '双层重叠铜皮过窄或位于挖空边缘，焊盘环宽不足',
      remedy: '建议加宽局部双层重叠铺铜，或减小缝合过孔外径',
    },
    keepout_clearance: {
      reason: '受禁布区安全间距约束阻挡',
      remedy: '建议避开禁布区，或在 EDA 中核对禁布区边界',
    },
    pad_clearance: {
      reason: '与邻近器件焊盘安全间距不足',
      remedy: '建议减小缝合过孔外径，或适当增大缝合间距避开密集焊盘',
    },
    foreign_trace_clearance: {
      reason: '与邻近异网信号走线净空不足',
      remedy: '建议减小缝合过孔外径、微调邻近走线或放宽缝合间距',
    },
    via_spacing_deficit: {
      reason: '与周围已有过孔或通孔焊盘孔距/环宽间距不足',
      remedy: '该区域已有过孔覆盖，建议增大缝合间距或减小过孔外径',
    },
    foreign_pour_neck_split: {
      reason: '打孔隔离反焊盘会割断异网铺铜细颈，已自动拦截防断路',
      remedy: '建议加宽该层异网铺铜连接走廊，或减小过孔外径与安全间距',
    },
    clearance_or_spacing_blocked: {
      reason: '搜索半径内所有双层铜皮重叠点均受安全间距约束阻挡',
      remedy: '建议适当放宽缝合间距、减小过孔外径或清理邻近走线净空',
    },
    no_opposite_solid_copper: {
      reason: '焊盘周边 1.2 mm 扇出范围内他层无足够宽度的同网实铜落点',
      remedy: '建议在相邻内层或对侧层补充同网铺铜，或手动拉长扇出引线',
    },
    fanout_clearance_blocked: {
      reason: '焊盘周围器件与走线密集，扇出短线及过孔净空不足',
      remedy: '建议减小扇出过孔外径与线宽，或在 EDA 中微调邻近走线',
    },
    outside_reference_ground: {
      reason: '信号换层过孔位于参考地铺铜覆盖范围外，无法就近建立回流地孔',
      remedy: '建议扩展相邻参考层的地铺铜边界以覆盖该信号过孔区域',
    },
    return_distance_too_small: {
      reason: '回流目标距离过小，小于信号过孔与回流过孔的最小中心距',
      remedy: '建议适当增大回流覆盖距离或减小回流过孔焊盘外径',
    },
    missing_common_reference_overlap: {
      reason: '待衔接的多层参考地在回流搜索半径内无公共重叠地铜',
      remedy: '建议补齐对应参考层的重叠地铜，或适当放宽回流搜索距离',
    },
    return_geodesic_distance_exceeded: {
      reason: '信号过孔旁地铜被反焊盘或槽隙隔开，回流绕行距离超出目标上限',
      remedy: '建议适当放宽回流距离上限，或修补信号孔旁被割裂的地铺铜',
    },
  };

  const STITCH_REASON_CODE_ZH = {
    no_legal_stitch: {
      reason: '覆盖盲区周边受对侧同网铜皮缺失、邻近走线/焊盘/过孔净空或板边约束阻挡，无合法缝合孔位',
      remedy: '建议在对侧层补充同网地铜、减小缝合过孔外径或适当调整缝合间距',
    },
    no_clear_fanout_or_solid_landing: {
      reason: '焊盘周边 1.2 mm 内受邻近对象净空阻挡，或对侧/内层缺少同网实铜落点',
      remedy: '建议补充对侧/内层同网铺铜、减小扇出过孔外径或在 EDA 中微调周边走线',
    },
    OUTSIDE_GROUND: {
      reason: '信号换层过孔超出参考地平面铺铜边界，无法就近布置回流地孔',
      remedy: '建议扩大相邻参考层的 GND 铺铜范围后重新规划',
    },
    outside_ground: {
      reason: '信号换层过孔超出参考地平面铺铜边界，无法就近布置回流地孔',
      remedy: '建议扩大相邻参考层的 GND 铺铜范围后重新规划',
    },
    no_common_return_site: {
      reason: '信号换层过孔周边回流搜索半径内未找到同时连通各参考地层且满足净空的共用回流孔位',
      remedy: '建议适当增大回流搜索距离、减小过孔外径或补齐参考地层重叠铺铜',
    },
    outline_disjoint_from_copper: {
      reason: '板框外形与铺铜区域不相交',
      remedy: '请在 EDA 中核对板框层闭合轮廓与坐标原点',
    },
    disconnected_sinks: {
      reason: '电源网络存在未与供电端连通的孤立负载焊盘',
      remedy: '请先在 EDA 中检查未布通飞线或孤立铜皮',
    },
    duplicate_via: {
      reason: '该位置已存在同网络过孔，已跳过重复打孔',
      remedy: '无需重复添加，可适当增大缝合间距',
    },
    missing_coordinates: {
      reason: '缺少有效坐标参数',
      remedy: '同步 PCB 后重新规划',
    },
    unknown_via_layer: {
      reason: '过孔起止铜层与当前层叠不匹配',
      remedy: '同步 PCB 层叠后重新规划',
    },
    invalid_via_size: {
      reason: '过孔焊盘外径或钻孔尺寸不满足最小环宽约束',
      remedy: '请在规则配置中确保过孔焊盘外径大于钻孔直径',
    },
    missing_strap_support: {
      reason: '细颈两端缺少稳固的同网实铜搭接支撑区',
      remedy: '请在 EDA 中先重铺铜并检查局部铜皮连接后再试',
    },
    short_pad_escape: {
      reason: '焊盘引出短线受焊盘间距限制无法直接原位扩宽',
      remedy: '建议使用泪滴补铜或在焊盘外侧走廊区再加宽走线',
    },
  };

  function isRawInternalCode(text) {
    const s = String(text || '').trim();
    if (!s) return false;
    if (/[\u4e00-\u9fff]/.test(s)) return false;
    return /^[A-Za-z0-9_:-]+$/.test(s);
  }

  function buildStitchRuleHintSuffix(effectiveRules) {
    if (!effectiveRules || typeof effectiveRules !== 'object') return '';
    const parts = [];
    const sizes = Array.isArray(effectiveRules.via_sizes_mm) ? effectiveRules.via_sizes_mm : [];
    if (sizes.length > 0) {
      const smallest = sizes[sizes.length - 1];
      if (smallest && Number.isFinite(Number(smallest.pad_mm)) && Number.isFinite(Number(smallest.drill_mm))) {
        parts.push('最小过孔 ' + fmtNum(smallest.pad_mm, 2) + '/' + fmtNum(smallest.drill_mm, 2) + ' mm');
      }
    }
    if (Number.isFinite(Number(effectiveRules.clearance_mm))) {
      parts.push('安全间距 ' + fmtNum(effectiveRules.clearance_mm, 2) + ' mm');
    }
    return parts.length ? '（当前规则：' + parts.join('，') + '）' : '';
  }

  function formatStitchBlockReason(spot, effectiveRules) {
    if (spot == null) return '受设计规则或铺铜边界约束阻挡；建议调整缝合间距或减小过孔外径';
    if (typeof spot === 'string') {
      return formatStitchBlockReason({ reason: spot }, effectiveRules);
    }
    const p = (spot.params && typeof spot.params === 'object') ? spot.params : spot;
    const rawCode = String(spot.reason_code || p.reason_code || spot.reason || p.reason || '').trim();
    const subCode = String(spot.sub_reason || p.sub_reason || '').trim();
    const detailZh = String(spot.conflict_detail || p.conflict_detail || '').trim();
    const reasonZh = String(spot.reason_zh || p.reason_zh || '').trim();
    const remedyZh = String(spot.remedy_zh || p.remedy_zh || '').trim();
    const layerTxt = (spot.layer || p.layer) ? formatLayerDisplay(spot.layer || p.layer) : '';
    const stepKey = String(spot.step || p.step || '').trim();
    const stepTxt = STITCH_STEP_ZH[stepKey] || '';

    if (reasonZh && !isRawInternalCode(reasonZh)) {
      const head = detailZh && !isRawInternalCode(detailZh) && detailZh.length >= reasonZh.length
        ? detailZh
        : reasonZh;
      return remedyZh && !isRawInternalCode(remedyZh)
        ? (head + '；' + remedyZh)
        : head;
    }

    const subEntry = subCode ? STITCH_SUB_REASON_ZH[subCode] : null;
    if (subEntry) {
      const head = (detailZh && !isRawInternalCode(detailZh))
        ? detailZh
        : ((layerTxt ? layerTxt + '：' : '') + subEntry.reason);
      return head + '；' + subEntry.remedy + buildStitchRuleHintSuffix(effectiveRules);
    }

    if (rawCode && !isRawInternalCode(rawCode)) {
      return rawCode;
    }

    const codeEntry = STITCH_REASON_CODE_ZH[rawCode] || STITCH_REASON_CODE_ZH[rawCode.toLowerCase()];
    if (codeEntry) {
      const prefix = [stepTxt, layerTxt].filter(Boolean).join(' · ');
      return (prefix ? prefix + '：' : '') + codeEntry.reason + '；' + codeEntry.remedy + buildStitchRuleHintSuffix(effectiveRules);
    }

    const fallbackPrefix = [stepTxt, layerTxt].filter(Boolean).join(' · ');
    return (fallbackPrefix ? fallbackPrefix + '：' : '') +
      '当前位置受邻近铜皮净空、过孔环宽或对侧参考铜皮缺失约束阻挡；建议适当调整缝合间距、减小过孔外径或补充对侧同网铺铜' +
      buildStitchRuleHintSuffix(effectiveRules);
  }

  function normalizeStitchPlanForUi(plan) {
    if (!plan || typeof plan !== 'object') return plan;
    const out = Object.assign({}, plan);
    const rules = out.effective_rules || null;
    if (Array.isArray(out.blocked)) {
      out.blocked = out.blocked.map((item) => {
        if (!item || typeof item !== 'object') {
          return { reason_code: String(item || ''), reason: formatStitchBlockReason(item, rules) };
        }
        const rawCode = String(item.reason_code || item.reason || (item.params && item.params.reason) || '').trim();
        const formatted = formatStitchBlockReason(item, rules);
        const clone = Object.assign({}, item, {
          reason_code: rawCode,
          reason: formatted,
        });
        if (clone.params && typeof clone.params === 'object') {
          clone.params = Object.assign({}, clone.params, {
            reason_code: clone.params.reason_code || rawCode,
            reason: formatted,
          });
        }
        return clone;
      });
    }
    return out;
  }

  function translateDcPreviewErrorText(rawErr) {
    const s = String(rawErr || '').trim();
    if (!s) return '需执行完整网格重算';
    const low = s.toLowerCase();
    if (low.includes('cannot bind widening') || low.includes('do not match a study trace')) {
      return '细颈并联补铜或推挤扩线会改变网格铜皮拓扑，超出固定晶格增量预览范围';
    }
    if (low.includes('outside the existing mesh')) {
      return '新增过孔连接了原网格外的铜皮或焊盘区域';
    }
    if (low.includes('active island set')) {
      return '新增过孔桥接了原先独立的铜皮孤岛，连通域已改变';
    }
    if (low.includes('complete dc load case')) {
      return '固定晶格压降预览要求全部负载焊盘均与供电端导通';
    }
    if (low.includes('circular contact projections')) {
      return '圆形端口校准下修改铜皮几何需重建接触投影';
    }
    if (isRawInternalCode(s)) {
      return formatStitchBlockReason(s, null);
    }
    return s;
  }

  function resolveWhatIfLocalBenefit(compObj, fallbackPatches) {
    if (!compObj || typeof compObj !== 'object') return null;
    if (compObj.local_roi && typeof compObj.local_roi === 'object') {
      return compObj.local_roi;
    }
    const patches = Array.isArray(compObj._selectedPatches) && compObj._selectedPatches.length
      ? compObj._selectedPatches
      : (Array.isArray(fallbackPatches) ? fallbackPatches : []);
    if (!patches.length) return null;
    const p = patches[0];
    const params = (p && p.params && typeof p.params === 'object') ? p.params : {};
    const kind = String((p && p.kind) || '').toLowerCase();
    const targetW = Number(p.target_width_mm ?? params.target_width_mm ?? NaN);
    const neckW = Number(p.neck_width_mm ?? params.neck_width_mm ?? NaN);
    const origW = Number(p.original_width_mm ?? p.current_width_mm ?? params.original_width_mm ?? NaN);
    const lenMm = computeStrapLengthMm(p);
    const before = compObj.before || {};
    const after = compObj.after || {};
    const bDrop = Number(before.max_drop_mv);
    const aDrop = Number(after.max_drop_mv);
    const lowGlobal = Number.isFinite(bDrop) && Number.isFinite(aDrop) &&
      (Math.abs(aDrop - bDrop) < 0.1 || (bDrop > 1e-6 && Math.abs(aDrop - bDrop) / bDrop < 0.01));

    const bPeakJ = Number(before.peak_j_a_per_mm2);
    const aPeakJ = Number(after.peak_j_a_per_mm2);
    const globalReduced =
      (Number.isFinite(bDrop) && Number.isFinite(aDrop) && (aDrop - bDrop) < -1e-4) ||
      (Number.isFinite(bPeakJ) && Number.isFinite(aPeakJ) && (aPeakJ - bPeakJ) < -0.01);

    const out = {
      patch_id: p.patch_id || '',
      kind,
      kind_label_zh: kind === 'add_copper_strap' ? '细颈并联补铜' : (typeof translatePatchKind === 'function' ? translatePatchKind(kind) : '局部补强'),
      layer: p.layer || '',
      layer_display: p.layer ? formatLayerDisplay(p.layer, p.layer_display) : '',
      low_global_impact: lowGlobal,
      global_bottleneck_elsewhere: false,
      local_improved: globalReduced,
    };
    if (kind === 'add_copper_strap') {
      if (Number.isFinite(targetW) && targetW > 0) out.added_strap_width_mm = targetW;
      if (lenMm != null && Number.isFinite(lenMm)) out.strap_length_mm = lenMm;
      if (Number.isFinite(neckW) && neckW > 0 && Number.isFinite(targetW) && targetW > 0) {
        out.before_effective_width_mm = neckW;
        out.after_effective_width_mm = neckW + targetW;
        out.effective_width_gain_pct = ((targetW / neckW) * 100);
        out.effective_conductance_gain_pct = out.effective_width_gain_pct;
      }
      out.why_suggested_zh = '检测到局部铺铜咽喉细颈，通过并联补铜拓宽局部过流截面。';
    } else if (Number.isFinite(origW) && origW > 0 && Number.isFinite(targetW) && targetW > origW) {
      out.before_effective_width_mm = origW;
      out.after_effective_width_mm = targetW;
      out.effective_width_gain_pct = (((targetW - origW) / origW) * 100);
      out.effective_conductance_gain_pct = out.effective_width_gain_pct;
      out.why_suggested_zh = '拓宽窄走线高阻段以降低该区段局部电流密度与压降。';
    }
    if (lowGlobal) {
      out.diagnostic_note_zh = '当前修改对全网最大压降的整体影响较小，可结合热图核查主瓶颈位置。';
    }
    return out;
  }

  function formatWhatIfModelScopeText(compObj) {
    const sc = compObj && compObj.model_scope;
    if (sc && typeof sc === 'object' && sc.scope_note_zh) {
      return String(sc.scope_note_zh).replace(/^求解范围：/, '')
        .replace(/^已连通主铜区全量重算（已自动跳过未连通孤立焊盘 (.+)）。$/, '已连通主铜区全量重算。跳过孤立焊盘 $1。');
    }
    const skipped = (sc && Array.isArray(sc.skipped_sinks_display_zh) && sc.skipped_sinks_display_zh.length)
      ? sc.skipped_sinks_display_zh
      : ((sc && Array.isArray(sc.skipped_sinks) && sc.skipped_sinks.length)
        ? sc.skipped_sinks
        : ((compObj && compObj.trial_conditions && Array.isArray(compObj.trial_conditions.skipped_sinks))
          ? compObj.trial_conditions.skipped_sinks
          : []));
    if (skipped.length > 0) {
      const more = skipped.length > 4 ? ' 等 ' + skipped.length + ' 个焊盘' : '';
      return '已连通主铜区全量重算。跳过孤立焊盘 ' + skipped.slice(0, 4).join('、') + more + '，仅评估已导通主回路。';
    }
    return '已连通主铜区全量重算。改板前后重建网格，忽略孤立焊盘。';
  }

  function buildDcPreviewFailureRecord(err, net, priorWhatIf) {
    const rawMsg = String((err && (err.user_message || err.message || err.error)) || '压降预览未通过').trim();
    const code = String((err && (err.error_code || err.code)) || '').trim();
    const isDisconnect = code === 'DISCONNECTED_SINKS' || /不连通|未完全连通|disconnected/i.test(rawMsg);
    const skippedList = (priorWhatIf && priorWhatIf.model_scope && Array.isArray(priorWhatIf.model_scope.skipped_sinks_display_zh) && priorWhatIf.model_scope.skipped_sinks_display_zh.length)
      ? priorWhatIf.model_scope.skipped_sinks_display_zh
      : ((priorWhatIf && priorWhatIf.model_scope && Array.isArray(priorWhatIf.model_scope.skipped_sinks))
        ? priorWhatIf.model_scope.skipped_sinks
        : []);
    let scopeExplanation = '';
    if (isDisconnect) {
      const skippedHint = skippedList.length
        ? ('（此前「先试算」已自动跳过孤立焊盘 ' + skippedList.slice(0, 4).join('、') + '）')
        : '（此前「先试算」仅在已与供电端导通的主铜区求解，会自动跳过未布通孤立焊盘）';
      scopeExplanation = '模型范围差异：「预览压降」采用全负载引脚严格连通校验，要求网络上每个负载焊盘均与供电端形成闭合通路，不掩盖开路孤岛；而「先试算」采用已连通主铜区重算模型' + skippedHint + '。';
    } else if (code === 'REBUILD_REQUIRED') {
      scopeExplanation = '模型范围差异：「预览压降」仅支持固定晶格内的原位线宽与过孔电导增量预览；跨网格补铜或拓扑变化需由「先试算」执行完整网格重建。';
    } else {
      scopeExplanation = '模型范围提示：最近一次「预览压降」（固定晶格全引脚严格连通模型）未通过，下方保留的是早先「先试算」记录。';
    }
    return {
      kind: 'dc_via_study',
      boardToken: state.boardToken,
      net: net || '',
      error_code: code,
      isDisconnect,
      title: isDisconnect ? '最近一次「预览压降」未通过（检测到未连通孤立负载焊盘）' : '最近一次「预览压降」未通过',
      message: translateDcPreviewErrorText(rawMsg),
      scopeExplanation,
      previewScopeTag: '预览压降范围：全负载引脚严格连通校验',
      whatIfScopeTag: '先试算范围：已连通主铜区全量重算',
    };
  }

  function getActivePhysicsRailNet() {
    const analysisNet = state.analysis && state.analysis.summary && state.analysis.summary.net;
    if (analysisNet) return String(analysisNet);
    const railEl = typeof $ === 'function' ? $('railSelect') : null;
    return railEl && railEl.value ? String(railEl.value) : '';
  }

  function isPreviewFailureMatchingScope(failure, expectedNet) {
    if (!failure || typeof failure !== 'object') return false;
    if (failure.boardToken && state.boardToken && failure.boardToken !== state.boardToken) return false;
    const currentNet = getActivePhysicsRailNet();
    if (failure.net && currentNet && String(failure.net) !== String(currentNet)) return false;
    if (failure.net && expectedNet && String(failure.net) !== String(expectedNet)) return false;
    return true;
  }

  function markPriorWhatIfSuperseded(failureRecord, deps) {
    const d = resolveDeps(deps);
    if (!failureRecord) return;
    const wi = d.state.whatIfResult;
    const patch = { lastPreviewFailure: failureRecord };
    if (wi && typeof wi === 'object') {
      const wiNet = wi.net ? String(wi.net) : '';
      const failNet = failureRecord.net ? String(failureRecord.net) : '';
      const sameBoard = !wi.board_token || !failureRecord.boardToken ||
        wi.board_token === failureRecord.boardToken;
      if (sameBoard && (!wiNet || !failNet || wiNet === failNet)) {
        Object.assign(wi, { _supersededByFailedPreview: failureRecord });
      }
    }
    d.AppStore.patchAnalysis(patch);
    d.PhysicsComparison?.syncHistoricalState?.();
  }

  function clearPreviewFailureState(deps) {
    const d = resolveDeps(deps);
    const wi = d.state.whatIfResult;
    if (wi && typeof wi === 'object') {
      delete wi._supersededByFailedPreview;
    }
    d.AppStore.patchAnalysis({ lastPreviewFailure: null });
    d.PhysicsComparison?.syncHistoricalState?.();
  }

  function renderWhatIfLocalBenefitHtml(localInfo) {
    if (!localInfo || typeof localInfo !== 'object') return '';
    const cards = [];
    const bJ = Number(localInfo.before_local_peak_j_a_per_mm2);
    const aJ = Number(localInfo.after_local_peak_j_a_per_mm2);
    if (Number.isFinite(bJ) && Number.isFinite(aJ)) {
      const dJ = Number.isFinite(Number(localInfo.delta_local_peak_j_a_per_mm2))
        ? Number(localInfo.delta_local_peak_j_a_per_mm2)
        : (aJ - bJ);
      const pctJ = Number.isFinite(Number(localInfo.local_peak_j_pct))
        ? Number(localInfo.local_peak_j_pct)
        : (bJ > 1e-9 ? (dJ / bJ) * 100 : 0);
      const clsJ = dJ < -1e-4 ? 'good' : (dJ > 1e-4 ? 'bad' : 'muted');
      const signJ = dJ > 0 ? '+' : '';
      const digitsJ = (bJ < 10 || aJ < 10) ? 2 : 1;
      cards.push(
        '<div class="compare-metric">' +
          '<div class="compare-metric-label">局部细颈峰值电流密度</div>' +
          '<div class="compare-metric-val">' + fmtNum(bJ, digitsJ) + ' → ' + fmtNum(aJ, digitsJ) + ' A/mm²</div>' +
          '<div class="compare-delta ' + clsJ + '">' + escapeHtml(signJ + fmtNum(dJ, digitsJ) + ' A/mm²' + (bJ > 1e-9 ? ' (' + signJ + fmtNum(pctJ, 1) + '%)' : '')) + '</div>' +
        '</div>'
      );
    }

    const bV = Number(localInfo.before_local_drop_mv);
    const aV = Number(localInfo.after_local_drop_mv);
    if (Number.isFinite(bV) && Number.isFinite(aV)) {
      const dV = Number.isFinite(Number(localInfo.delta_local_drop_mv))
        ? Number(localInfo.delta_local_drop_mv)
        : (aV - bV);
      const pctV = Number.isFinite(Number(localInfo.local_drop_pct))
        ? Number(localInfo.local_drop_pct)
        : (bV > 1e-9 ? (dV / bV) * 100 : 0);
      const clsV = dV < -1e-5 ? 'good' : (dV > 1e-5 ? 'bad' : 'muted');
      const signV = dV > 0 ? '+' : '';
      const digitsV = (bV < 1 || aV < 1) ? 3 : 2;
      cards.push(
        '<div class="compare-metric">' +
          '<div class="compare-metric-label">局部细颈跨距压差</div>' +
          '<div class="compare-metric-val">' + fmtNum(bV, digitsV) + ' → ' + fmtNum(aV, digitsV) + ' mV</div>' +
          '<div class="compare-delta ' + clsV + '">' + escapeHtml(signV + fmtNum(dV, digitsV) + ' mV' + (bV > 1e-9 ? ' (' + signV + fmtNum(pctV, 1) + '%)' : '')) + '</div>' +
        '</div>'
      );
    }

    const bW = Number(localInfo.before_effective_width_mm);
    const aW = Number(localInfo.after_effective_width_mm);
    const strapW = Number(localInfo.added_strap_width_mm);
    const strapL = Number(localInfo.strap_length_mm);
    const condGain = Number(localInfo.effective_conductance_gain_pct);
    const nearZeroIdle = localInfo.local_improved === false &&
      Number.isFinite(bJ) && Number.isFinite(aJ) && bJ < 0.05 && aJ < 0.05;
    const geomDeltaCls = localInfo.local_improved === false ? 'muted' : 'good';
    if (Number.isFinite(bW) && Number.isFinite(aW) && aW > bW) {
      const gainPct = Number.isFinite(Number(localInfo.effective_width_gain_pct))
        ? Number(localInfo.effective_width_gain_pct)
        : (((aW - bW) / bW) * 100);
      const gainSuffix = nearZeroIdle
        ? ('几何截面 +' + fmtNum(gainPct, 1) + '%')
        : ('+' + fmtNum(gainPct, 1) + '% 等效电导');
      cards.push(
        '<div class="compare-metric">' +
          '<div class="compare-metric-label">局部等效过流宽度</div>' +
          '<div class="compare-metric-val">' + fmtNum(bW, 2) + ' → ' + fmtNum(aW, 2) + ' mm</div>' +
          '<div class="compare-delta ' + geomDeltaCls + '">+' + fmtNum(aW - bW, 2) + ' mm (' + gainSuffix + ')</div>' +
        '</div>'
      );
    } else if (Number.isFinite(strapW) && strapW > 0) {
      const lenPart = Number.isFinite(strapL) && strapL > 0 ? (' · 长 ' + fmtNum(strapL, 2) + ' mm') : '';
      const condPart = nearZeroIdle
        ? '新增并联铜皮（支路近零电流）'
        : (Number.isFinite(condGain) && condGain > 0.1
          ? ('局部等效电导 +' + fmtNum(condGain, 1) + '%')
          : '新增并联铜皮支路');
      cards.push(
        '<div class="compare-metric">' +
          '<div class="compare-metric-label">细颈并联补铜规格</div>' +
          '<div class="compare-metric-val">补铜宽 ' + fmtNum(strapW, 2) + ' mm' + escapeHtml(lenPart) + '</div>' +
          '<div class="compare-delta ' + geomDeltaCls + '">' + escapeHtml(condPart) + '</div>' +
        '</div>'
      );
    } else if (Number.isFinite(condGain) && condGain > 0.1) {
      cards.push(
        '<div class="compare-metric">' +
          '<div class="compare-metric-label">局部等效电导增益</div>' +
          '<div class="compare-metric-val">+' + fmtNum(condGain, 1) + '%</div>' +
          '<div class="compare-delta ' + geomDeltaCls + '">' + (nearZeroIdle ? '几何截面拓宽' : '局部咽喉阻抗降低') + '</div>' +
        '</div>'
      );
    }

    if (!cards.length) return '';
    const locParts = [];
    if (localInfo.kind_label_zh) locParts.push(localInfo.kind_label_zh);
    if (localInfo.layer_display || localInfo.layer) locParts.push(localInfo.layer_display || localInfo.layer);
    if (Array.isArray(localInfo.center_mm) && localInfo.center_mm.length >= 2) {
      locParts.push('(' + fmtNum(localInfo.center_mm[0], 2) + ', ' + fmtNum(localInfo.center_mm[1], 2) + ') mm');
    }
    const whyHtml = localInfo.why_suggested_zh
      ? '<div class="whatif-local-why" style="margin-top:4px;font-size:var(--fs-meta);color:var(--text-secondary);white-space:normal;overflow-wrap:anywhere;line-height:1.45;">建议原因：' + escapeHtml(localInfo.why_suggested_zh) + '</div>'
      : '';

    return '<div class="whatif-local-section" style="margin-top:6px;padding:6px 8px;background:var(--bg-recessed);border:1px solid var(--border-subtle);border-radius:var(--radius);">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px;">' +
        '<strong style="font-size:var(--fs-meta);">局部细颈收益</strong>' +
        (locParts.length ? '<span class="badge info mono">' + escapeHtml(locParts.join(' · ')) + '</span>' : '') +
      '</div>' +
      whyHtml +
      '<div class="compare-metrics" style="margin-top:6px;">' + cards.join('') + '</div>' +
    '</div>';
  }

  function renderFailedPreviewBannerCardHtml(failure) {
    if (!failure || typeof failure !== 'object') return '';
    return '<div class="compare-card" id="dcViaStudyFailedCard" style="margin-bottom:8px;border-left:3px solid var(--verdict-warn);background:var(--bg-recessed);">' +
      '<div class="compare-card-head" style="flex-wrap:wrap;gap:6px;">' +
        '<span style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">' +
          '<strong>' + escapeHtml(failure.title || '最近一次「预览压降」未通过') + '</strong>' +
          '<span class="badge warn">' + escapeHtml(failure.previewScopeTag || '预览压降范围：全负载引脚严格连通校验') + '</span>' +
        '</span>' +
        '<button type="button" class="btn btn-xs btn-ghost btn-clear-failed-preview">已知悉</button>' +
      '</div>' +
      '<div class="dc-failed-preview-msg" style="margin-top:4px;font-size:var(--fs-meta);color:var(--text-primary);white-space:normal;overflow-wrap:anywhere;line-height:1.45;">' + escapeHtml(failure.message || '') + '</div>' +
      (failure.scopeExplanation
        ? '<div class="dc-failed-preview-scope" style="margin-top:4px;font-size:var(--fs-meta);color:var(--text-secondary);white-space:normal;overflow-wrap:anywhere;line-height:1.45;">' + escapeHtml(failure.scopeExplanation) + '</div>'
        : '') +
    '</div>';
  }

  function formatWhatIfGlobalImpactBadgeHtml(localInfo) {
    if (!localInfo || typeof localInfo !== 'object') return '';
    if (localInfo.global_bottleneck_elsewhere) {
      return ' <span class="badge info">全局峰值受限于其他主瓶颈</span>';
    }
    if (localInfo.low_global_impact) {
      return ' <span class="badge info">全局总压降变化较小</span>';
    }
    return '';
  }

  let syncingComparisonDom = false;
  function syncPatchComparisonUi(targetRoot) {
    if (syncingComparisonDom) return;
    const root = targetRoot || (typeof $ === 'function' ? $('rightBody') : null);
    if (!root) return;
    const wi = state.whatIfResult;
    const ds = state.dcViaStudyResult;
    const currentNet = getActivePhysicsRailNet();
    const wiMatchesNet = Boolean(wi && (!wi.net || !currentNet || String(wi.net) === String(currentNet)));
    const wiSuperseded = (wiMatchesNet && wi._supersededByFailedPreview &&
      isPreviewFailureMatchingScope(wi._supersededByFailedPreview, wi.net || currentNet))
      ? wi._supersededByFailedPreview
      : null;
    const failure = wiSuperseded ||
      (isPreviewFailureMatchingScope(state.lastPreviewFailure, currentNet) ? state.lastPreviewFailure : null);
    const inPatchesView = state.activeRightTab === 'patches' || state.rightTab === 'patches';

    syncingComparisonDom = true;
    try {
      const hasQuery = typeof root.querySelector === 'function';
      const dcCard = hasQuery ? root.querySelector('#dcViaStudyCard') : null;
      const wiCard = hasQuery ? root.querySelector('.compare-card.whatif') : null;
      const patchToolbar = hasQuery ? root.querySelector('.patch-toolbar') : null;
      const existingFailedCard = hasQuery ? root.querySelector('#dcViaStudyFailedCard') : null;
      const hasRealDom = Boolean(wiCard || dcCard || patchToolbar || existingFailedCard);

      if (hasRealDom) {
        if (!failure && existingFailedCard) {
          existingFailedCard.remove();
        }
        if (dcCard && !dcCard.getAttribute('data-scope-tagged')) {
          dcCard.setAttribute('data-scope-tagged', '1');
          const dcHead = dcCard.querySelector('.compare-card-head');
          if (dcHead) {
            const scopeSpan = document.createElement('div');
            scopeSpan.className = 'dc-study-scope-tag';
            scopeSpan.style.marginTop = '4px';
            scopeSpan.style.fontSize = 'var(--fs-meta)';
            scopeSpan.style.color = 'var(--text-secondary)';
            scopeSpan.style.whiteSpace = 'normal';
            scopeSpan.style.overflowWrap = 'anywhere';
            scopeSpan.style.lineHeight = '1.45';
            scopeSpan.innerHTML = '<span class="badge info">模型范围：固定晶格全引脚严格连通预览</span> ' +
              escapeHtml((ds && ds.model_scope && ds.model_scope.scope_note_zh) || '要求网络上全部负载焊盘均与供电端导通，固定网格增量评估。');
            dcHead.insertAdjacentElement('afterend', scopeSpan);
          }
        }

        if (failure && !dcCard && !root.querySelector('#dcViaStudyFailedCard')) {
          if (wiCard) {
            wiCard.insertAdjacentHTML('beforebegin', renderFailedPreviewBannerCardHtml(failure));
          } else if (patchToolbar || inPatchesView) {
            const anchor = root.querySelector('#jointSynthCard') ||
              root.querySelector('.patch-apply-confirm') ||
              root.querySelector('#jointSynthDrawer') ||
              patchToolbar;
            if (anchor && typeof anchor.insertAdjacentHTML === 'function') {
              anchor.insertAdjacentHTML('afterend', renderFailedPreviewBannerCardHtml(failure));
            } else if (typeof root.insertAdjacentHTML === 'function') {
              root.insertAdjacentHTML('afterbegin', renderFailedPreviewBannerCardHtml(failure));
            }
          }
          const dismissBtn = root.querySelector('.btn-clear-failed-preview');
          if (dismissBtn) {
            dismissBtn.addEventListener('click', () => {
              clearPreviewFailureState();
              renderRightPane();
              syncPatchComparisonUi();
            });
          }
        }

        if (wiCard && wi && !wiCard.getAttribute('data-whatif-enriched')) {
          wiCard.setAttribute('data-whatif-enriched', '1');
          const localInfo = resolveWhatIfLocalBenefit(wi);
          const scopeText = formatWhatIfModelScopeText(wi);

          if (failure) {
            wiCard.setAttribute('data-historical-trial', '1');
            wiCard.style.opacity = '0.78';
            wiCard.style.background = 'var(--bg-recessed)';
            wiCard.style.borderLeft = '3px solid var(--verdict-warn)';
            const titleEl = wiCard.querySelector('.compare-card-title');
            if (titleEl) {
              const histLabel = failure.kind === 'dc_via_study'
                ? '历史试算记录（最近一次预览压降未通过）'
                : '历史试算记录（最近一次试算未通过）';
              titleEl.innerHTML =
                '<span class="badge warn">' + escapeHtml(histLabel) + '</span>' +
                '<span>原试算 ' + escapeHtml(String(wi.applied_patches_count ?? wi.injected_vias_count ?? 0)) + ' 项建议</span>';
            }
          }

          const headEl = wiCard.querySelector('.compare-card-head');
          const globalMetricsEl = wiCard.querySelector('.compare-metrics');
          if (headEl) {
            const scopeHtml =
              '<div class="whatif-scope-bar" style="margin-top:4px;font-size:var(--fs-meta);color:var(--text-secondary);display:flex;align-items:flex-start;gap:6px;flex-wrap:wrap;white-space:normal;overflow-wrap:anywhere;line-height:1.45;">' +
                '<span class="badge info">先试算</span>' +
                '<span style="white-space:normal;overflow-wrap:anywhere;min-width:0;">' + escapeHtml(scopeText) + '</span>' +
              '</div>';
            headEl.insertAdjacentHTML('afterend', scopeHtml);
          }

          if (globalMetricsEl) {
            const lowImpactBadge = formatWhatIfGlobalImpactBadgeHtml(localInfo);
            const globalHeaderHtml =
              '<div class="whatif-global-head" style="margin-top:8px;margin-bottom:4px;display:flex;align-items:center;gap:6px;flex-wrap:wrap;">' +
                '<strong style="font-size:var(--fs-meta);">全局电源轨变化</strong>' +
                lowImpactBadge +
              '</div>';
            globalMetricsEl.insertAdjacentHTML('beforebegin', globalHeaderHtml);

            const localHtml = renderWhatIfLocalBenefitHtml(localInfo);
            if (localHtml) {
              const globalHeadEl = wiCard.querySelector('.whatif-global-head');
              if (globalHeadEl) globalHeadEl.insertAdjacentHTML('beforebegin', localHtml);
            }

            if (localInfo && localInfo.diagnostic_note_zh) {
              const noteHtml =
                '<div class="whatif-bottleneck-note" style="margin-top:6px;padding:6px 8px;background:var(--bg-recessed);border-left:3px solid var(--accent);border-radius:var(--radius);font-size:var(--fs-meta);color:var(--text-secondary);white-space:normal;overflow-wrap:anywhere;line-height:1.45;">' +
                  '<strong>瓶颈诊断：</strong>' + escapeHtml(localInfo.diagnostic_note_zh) +
                '</div>';
              globalMetricsEl.insertAdjacentHTML('afterend', noteHtml);
            }
          }
        }
        return;
      }

      if (typeof root.innerHTML === 'string') {
        if (root.innerHTML.includes('compare-card whatif') &&
            !root.innerHTML.includes('data-whatif-enriched="1"') && wi) {
          const localInfo = resolveWhatIfLocalBenefit(wi);
          const scopeText = formatWhatIfModelScopeText(wi);
          const localHtml = renderWhatIfLocalBenefitHtml(localInfo);
          const lowImpactBadge = formatWhatIfGlobalImpactBadgeHtml(localInfo);
          const globalHeadHtml =
            '<div class="whatif-global-head" style="margin-top:8px;margin-bottom:4px;display:flex;align-items:center;gap:6px;flex-wrap:wrap;">' +
              '<strong style="font-size:var(--fs-meta);">全局电源轨变化</strong>' + lowImpactBadge +
            '</div>';
          const scopeBarHtml =
            '<div class="whatif-scope-bar" style="margin-top:4px;font-size:var(--fs-meta);color:var(--text-secondary);display:flex;align-items:flex-start;gap:6px;flex-wrap:wrap;white-space:normal;overflow-wrap:anywhere;line-height:1.45;">' +
              '<span class="badge info">先试算</span>' +
              '<span style="white-space:normal;overflow-wrap:anywhere;min-width:0;">' + escapeHtml(scopeText) + '</span>' +
            '</div>';
          const noteHtml = (localInfo && localInfo.diagnostic_note_zh)
            ? '<div class="whatif-bottleneck-note" style="margin-top:6px;padding:6px 8px;background:var(--bg-recessed);border-left:3px solid var(--accent);border-radius:var(--radius);font-size:var(--fs-meta);color:var(--text-secondary);white-space:normal;overflow-wrap:anywhere;line-height:1.45;"><strong>瓶颈诊断：</strong>' + escapeHtml(localInfo.diagnostic_note_zh) + '</div>'
            : '';

          let html = root.innerHTML;
          if (failure) {
            const histLabel = failure.kind === 'dc_via_study'
              ? '历史试算记录（最近一次预览压降未通过）'
              : '历史试算记录（最近一次试算未通过）';
            const failedCard = !html.includes('id="dcViaStudyCard"') ? renderFailedPreviewBannerCardHtml(failure) : '';
            html = html.replace(
              '<div class="compare-card whatif">',
              failedCard + '<div class="compare-card whatif" data-whatif-enriched="1" data-historical-trial="1" style="opacity:0.78;background:var(--bg-recessed);border-left:3px solid var(--verdict-warn);">'
            );
            html = html.replace(
              '<span class="badge info">先试算</span>',
              '<span class="badge warn">' + escapeHtml(histLabel) + '</span>'
            );
          } else {
            html = html.replace(
              '<div class="compare-card whatif">',
              '<div class="compare-card whatif" data-whatif-enriched="1">'
            );
          }
          html = html.replace(
            '<div class="compare-metrics">',
            scopeBarHtml + localHtml + globalHeadHtml + '<div class="compare-metrics">'
          );
          if (noteHtml) {
            const marker = '<div class="compare-metrics">';
            const mIdx = html.lastIndexOf(marker);
            if (mIdx >= 0) {
              const closeCardIdx = html.indexOf('</div></div>', mIdx);
              if (closeCardIdx >= 0) {
                html = html.slice(0, closeCardIdx + 6) + noteHtml + html.slice(closeCardIdx + 6);
              }
            }
          }
          root.innerHTML = html;
        } else if (failure &&
                   !root.innerHTML.includes('id="dcViaStudyFailedCard"') &&
                   !root.innerHTML.includes('id="dcViaStudyCard"') &&
                   (inPatchesView || root.innerHTML.includes('patch-toolbar'))) {
          const failedCard = renderFailedPreviewBannerCardHtml(failure);
          const html = root.innerHTML;
          const tblIdx = html.indexOf('<table');
          const wrapIdx = html.indexOf('<div class="table-wrap');
          const patchWrapIdx = html.indexOf('<div class="patch-table');
          const candidates = [patchWrapIdx, wrapIdx, tblIdx].filter((i) => i >= 0);
          if (candidates.length > 0) {
            const insertAt = Math.min(...candidates);
            root.innerHTML = html.slice(0, insertAt) + failedCard + html.slice(insertAt);
          } else if (html.includes('class="patch-toolbar"')) {
            const tbStart = html.indexOf('class="patch-toolbar"');
            const tbClose = html.indexOf('</div>', tbStart);
            if (tbClose >= 0) {
              root.innerHTML = html.slice(0, tbClose + 6) + failedCard + html.slice(tbClose + 6);
            } else {
              root.innerHTML = failedCard + html;
            }
          } else {
            root.innerHTML = failedCard + html;
          }
        }
      }
    } finally {
      syncingComparisonDom = false;
    }
  }
  function getSelectedCandidatePatchesImpl(opts) {
    return ((state.analysis && state.analysis.patches) || []).filter(
      (p) => (opts && opts.preview ? isPatchPreviewable(p) : isPatchSelectable(p)) && state.selectedPatchIds.has(p.patch_id) && !state.appliedPatchIds.has(p.patch_id)
    );
  }

  function buildCandidateViaPayload(patches) {
    return (patches || []).map((p) => ({
      patch_id: p.patch_id,
      kind: p.kind,
      net: p.net,
      x_mm: p.x_mm != null && Number.isFinite(Number(p.x_mm))
        ? Number(p.x_mm)
        : (Number(p.x_mil || 0) / MIL_PER_MM),
      y_mm: p.y_mm != null && Number.isFinite(Number(p.y_mm))
        ? Number(p.y_mm)
        : (Number(p.y_mil || 0) / MIL_PER_MM),
      x_mil: p.x_mil,
      y_mil: p.y_mil,
      drill_mm: p.drill_mm != null && Number.isFinite(Number(p.drill_mm))
        ? Number(p.drill_mm)
        : (p.hole_mil ? Number(p.hole_mil) / MIL_PER_MM : 0.3),
      pad_mm: p.pad_mm != null && Number.isFinite(Number(p.pad_mm))
        ? Number(p.pad_mm)
        : (p.diameter_mil ? Number(p.diameter_mil) / MIL_PER_MM : 0.6),
      hole_mil: p.hole_mil,
      diameter_mil: p.diameter_mil,
      start_layer: p.start_layer,
      end_layer: p.end_layer,
    }));
  }

  function inferShoveOffsetDirection(p) {
    const routes = Array.isArray(p && p.routes_mm)
      ? p.routes_mm
      : (p && p.params && Array.isArray(p.params.routes_mm) ? p.params.routes_mm : []);
    for (let i = 0; i < routes.length; i += 1) {
      const r = routes[i];
      if (!r || !Array.isArray(r.original) || r.original.length < 4 || !Array.isArray(r.points) || r.points.length < 3) {
        continue;
      }
      const ox = (Number(r.original[0]) + Number(r.original[2])) / 2;
      const oy = (Number(r.original[1]) + Number(r.original[3])) / 2;
      let bestDx = 0;
      let bestDy = 0;
      let bestDist = 0;
      for (let j = 1; j < r.points.length - 1; j += 1) {
        const pt = r.points[j];
        if (!Array.isArray(pt) || pt.length < 2) continue;
        const dx = Number(pt[0]) - ox;
        const dy = Number(pt[1]) - oy;
        const ax = Number(r.original[2]) - Number(r.original[0]);
        const ay = Number(r.original[3]) - Number(r.original[1]);
        const alen = Math.hypot(ax, ay);
        if (!(alen > 1e-6)) continue;
        const nx = -ay / alen;
        const ny = ax / alen;
        const signed = (Number(pt[0]) - Number(r.original[0])) * nx + (Number(pt[1]) - Number(r.original[1])) * ny;
        if (Math.abs(signed) > bestDist) {
          bestDist = Math.abs(signed);
          bestDx = signed * nx;
          bestDy = signed * ny;
        }
      }
      if (bestDist > 1e-4) {
        if (Math.abs(bestDx) >= Math.abs(bestDy)) {
          return bestDx >= 0 ? '+X 侧' : '-X 侧';
        }
        return bestDy >= 0 ? '+Y 侧' : '-Y 侧';
      }
    }
    return '';
  }

  function computeStrapLengthMm(p) {
    const routes = Array.isArray(p && p.routes_mm)
      ? p.routes_mm
      : (p && p.params && Array.isArray(p.params.routes_mm) ? p.params.routes_mm : []);
    if (routes.length > 0 && routes[0] && Array.isArray(routes[0].points) && routes[0].points.length >= 2) {
      let total = 0;
      const pts = routes[0].points;
      for (let i = 1; i < pts.length; i += 1) {
        total += Math.hypot(Number(pts[i][0]) - Number(pts[i - 1][0]), Number(pts[i][1]) - Number(pts[i - 1][1]));
      }
      if (Number.isFinite(total) && total > 0) return total;
    }
    if (Array.isArray(p && p.start_mm) && Array.isArray(p && p.end_mm)) {
      const d = Math.hypot(Number(p.end_mm[0]) - Number(p.start_mm[0]), Number(p.end_mm[1]) - Number(p.start_mm[1]));
      if (Number.isFinite(d) && d > 0) return d;
    }
    return null;
  }

  function formatLinePatchSpecImpl(p) {
    if (!p) return '';
    const kind = String(p.kind || '').toLowerCase();
    if (kind !== 'widen_trace' && kind !== 'shove_trace' && kind !== 'add_copper_strap') return '';
    const params = p.params && typeof p.params === 'object' ? p.params : {};
    const targetMm = p.target_width_mm != null
      ? Number(p.target_width_mm)
      : (params.target_width_mm != null
        ? Number(params.target_width_mm)
        : (p.target_width_mil != null ? Number(p.target_width_mil) / MIL_PER_MM : NaN));
    const origMm = p.original_width_mm != null
      ? Number(p.original_width_mm)
      : (p.current_width_mm != null
        ? Number(p.current_width_mm)
        : (params.original_width_mm != null ? Number(params.original_width_mm) : NaN));

    if (kind === 'shove_trace') {
      const widthPart = Number.isFinite(origMm) && Number.isFinite(targetMm)
        ? fmtNum(origMm, 2) + ' → ' + fmtNum(targetMm, 2) + ' mm'
        : (Number.isFinite(targetMm) ? '目标线宽 ' + fmtNum(targetMm, 2) + ' mm' : '线宽未提供');
      const offMm = p.max_offset_mm != null
        ? Number(p.max_offset_mm)
        : (params.max_offset_mm != null ? Number(params.max_offset_mm) : NaN);
      const routesList = Array.isArray(p.routes_mm)
        ? p.routes_mm
        : (Array.isArray(params.routes_mm) ? params.routes_mm : []);
      const fillCount = routesList.reduce(
        (acc, r) => acc + (r && Array.isArray(r.chamfers) ? r.chamfers.length : 0),
        0,
      );
      const dir = inferShoveOffsetDirection(p);
      const offPart = fillCount > 0
        ? (' · 焊盘边界泪滴铺铜 ' + fillCount + ' 处' +
          (Number.isFinite(offMm) && offMm > 1e-4 ? ' · 避让 ' + (dir ? dir + ' ' : '') + fmtNum(offMm, 2) + ' mm' : ''))
        : (Number.isFinite(offMm) && offMm > 0
          ? ' · 偏心让位 ' + (dir ? dir + ' ' : '') + fmtNum(offMm, 2) + ' mm · 45° 过渡'
          : ' · 45° 过渡');
      const segCnt = Number(p.segment_count || (routesList.length || 1));
      const chainNote = segCnt > 1 ? ' · ' + segCnt + ' 段' : '';
      const hasApi = typeof hasTraceApi === 'function' && hasTraceApi() &&
        typeof hasTraceCreateApi === 'function' && hasTraceCreateApi() &&
        (fillCount === 0 || (typeof hasFillApi === 'function' && hasFillApi()));
      const txNote = hasApi ? ' · DRC 校验应用' : ' · 手动调整';
      return (fillCount > 0 ? '泪滴铺铜加宽 · ' : '平滑加宽 · ') + widthPart + offPart + chainNote + txNote;
    }

    if (kind === 'add_copper_strap') {
      const lenMm = computeStrapLengthMm(p);
      const neckMm = p.neck_width_mm != null
        ? Number(p.neck_width_mm)
        : (params.neck_width_mm != null ? Number(params.neck_width_mm) : NaN);
      const layerTxt = p.layer ? formatLayerDisplay(p.layer, p.layer_display) : '';
      const parts = ['局部咽喉补铜'];
      if (Number.isFinite(targetMm)) parts.push('补铜宽 ' + fmtNum(targetMm, 2) + ' mm');
      if (lenMm != null) parts.push('长 ' + fmtNum(lenMm, 2) + ' mm');
      if (layerTxt) parts.push(layerTxt);
      if (Number.isFinite(neckMm) && neckMm > 0) parts.push('细颈 ' + fmtNum(neckMm, 2) + ' mm 补强');
      const txNote = (typeof hasTraceCreateApi === 'function' && hasTraceCreateApi())
        ? ' · DRC 校验应用'
        : ' · 手动调整';
      return parts.join(' · ') + txNote;
    }

    const wStr = Number.isFinite(targetMm)
      ? (Number.isFinite(origMm) ? fmtNum(origMm, 2) + ' → ' + fmtNum(targetMm, 2) + ' mm' : '目标线宽 ' + fmtNum(targetMm, 2) + ' mm')
      : '目标线宽未提供';
    const segCnt = Number(p.segment_count || (Array.isArray(p.segments_mm) ? p.segments_mm.length : 1));
    const chainNote = segCnt > 1 ? ' · 整条 ' + segCnt + ' 段走线' : '';
    const txNote = (typeof hasTraceApi === 'function' && hasTraceApi())
      ? ' · DRC 校验应用'
      : ' · 手动调整';
    return '加宽走线 · ' + wStr + chainNote + txNote;
  }

  function buildNativeApplyPatchPayload(p) {
    const kind = String((p && p.kind) || 'add_current_via').toLowerCase();
    if (kind === 'shove_trace' || kind === 'add_copper_strap') {
      const params = p.params && typeof p.params === 'object' ? p.params : {};
      return {
        patch_id: p.patch_id,
        kind,
        net: p.net,
        layer: p.layer,
        layer_id: p.layer_id != null ? p.layer_id : resolveLayerId(p),
        routes_mm: p.routes_mm || params.routes_mm,
        routes_mil: p.routes_mil || params.routes_mil,
        start_mm: p.start_mm || params.start_mm,
        end_mm: p.end_mm || params.end_mm,
        start_mil: p.start_mil,
        end_mil: p.end_mil,
        target_width_mm: p.target_width_mm != null ? p.target_width_mm : params.target_width_mm,
        target_width_mil: p.target_width_mil,
        original_width_mm: p.original_width_mm != null ? p.original_width_mm : p.current_width_mm,
        neck_width_mm: p.neck_width_mm != null ? p.neck_width_mm : params.neck_width_mm,
        max_offset_mm: p.max_offset_mm != null ? p.max_offset_mm : params.max_offset_mm,
        match_tol_mil: p.match_tol_mil,
      };
    }
    if (kind === 'widen_trace') {
      const wg = resolveWidenGeometry(p);
      return {
        patch_id: p.patch_id,
        kind,
        net: p.net,
        layer: p.layer,
        layer_id: p.layer_id != null ? p.layer_id : resolveLayerId(p),
        start_mil: wg.start ? [wg.start.x, wg.start.y] : p.start_mil,
        end_mil: wg.end ? [wg.end.x, wg.end.y] : p.end_mil,
        x_mil: wg.mid ? wg.mid.x : p.x_mil,
        y_mil: wg.mid ? wg.mid.y : p.y_mil,
        segments_mil: p.segments_mil,
        segments_mm: p.segments_mm,
        target_width_mil: Number.isFinite(wg.targetW) ? wg.targetW : p.target_width_mil,
        match_tol_mil: p.match_tol_mil,
      };
    }
    return {
      patch_id: p.patch_id,
      kind,
      net: p.net,
      x_mil: p.x_mil != null ? Number(p.x_mil) : (Number(p.x_mm || 0) * MIL_PER_MM),
      y_mil: p.y_mil != null ? Number(p.y_mil) : (Number(p.y_mm || 0) * MIL_PER_MM),
      hole_mil: p.hole_mil != null ? Number(p.hole_mil) : (Number(p.drill_mm || 0.3) * MIL_PER_MM),
      diameter_mil: p.diameter_mil != null ? Number(p.diameter_mil) : (Number(p.pad_mm || 0.6) * MIL_PER_MM),
      layer_id: p.layer_id,
      stub_width_mil: p.stub_width_mil,
      stub_points_mil: p.stub_points_mil,
    };
  }

  function resolveActiveElectricalInputs(targetNet) {
    const rawV = $('inputVoltage') ? parseFloat($('inputVoltage').value) : NaN;
    const rawIStr = ($('inputCurrent') && $('inputCurrent').value != null)
      ? String($('inputCurrent').value).trim()
      : '';
    const rawI = rawIStr !== '' ? parseFloat(rawIStr) : NaN;
    const rawDx = $('dxSelect') ? parseFloat($('dxSelect').value) : NaN;
    const solved = (state.analysis && state.analysis.__solvedInputs && typeof state.analysis.__solvedInputs === 'object')
      ? state.analysis.__solvedInputs
      : null;
    const sum = (state.analysis && state.analysis.summary && typeof state.analysis.summary === 'object')
      ? state.analysis.summary
      : null;
    const solvedNet = (solved && solved.net) || (sum && sum.net) || '';
    const sameNet = !targetNet || !solvedNet || String(targetNet) === String(solvedNet);
    const rail = Array.isArray(state.rails)
      ? state.rails.find((r) => r && String(r.net) === String(targetNet || solvedNet))
      : null;

    const voltageV = (Number.isFinite(rawV) && rawV > 0)
      ? rawV
      : ((sameNet && solved && Number.isFinite(Number(solved.voltageV)) && Number(solved.voltageV) > 0)
          ? Number(solved.voltageV)
          : ((sameNet && sum && Number.isFinite(Number(sum.voltage_v)) && Number(sum.voltage_v) > 0)
              ? Number(sum.voltage_v)
              : ((rail && Number.isFinite(Number(rail.nominal_voltage_v)) && Number(rail.nominal_voltage_v) > 0)
                  ? Number(rail.nominal_voltage_v)
                  : 3.3)));

    const isNormalized = rawIStr === '' && Boolean(
      (sameNet && solved && solved.isNormalized) ||
      (sameNet && sum && (sum.health_basis === 'unit_current_trial' || (sum.precheck && sum.precheck.mode === 'normalized')))
    );

    let currentA;
    if (Number.isFinite(rawI) && rawI > 0) {
      currentA = rawI;
    } else if (isNormalized) {
      currentA = (sameNet && sum && Number.isFinite(Number(sum.current_a)) && Number(sum.current_a) > 0)
        ? Number(sum.current_a)
        : undefined;
    } else if (sameNet && solved && Number.isFinite(Number(solved.currentA)) && Number(solved.currentA) > 0) {
      currentA = Number(solved.currentA);
    } else if (sameNet && sum && Number.isFinite(Number(sum.current_a)) && Number(sum.current_a) > 0) {
      currentA = Number(sum.current_a);
    } else if (rail && Number.isFinite(Number(rail.operating_current_a)) && Number(rail.operating_current_a) > 0) {
      currentA = Number(rail.operating_current_a);
    } else if (rail && Number.isFinite(Number(rail.max_current_a)) && Number(rail.max_current_a) > 0) {
      currentA = Number(rail.max_current_a);
    } else {
      currentA = 1.0;
    }

    const dxMm = (Number.isFinite(rawDx) && rawDx > 0)
      ? rawDx
      : ((solved && Number.isFinite(Number(solved.dxMm)) && Number(solved.dxMm) > 0)
          ? Number(solved.dxMm)
          : ((sum && Number.isFinite(Number(sum.actual_dx_mm)) && Number(sum.actual_dx_mm) > 0)
              ? Number(sum.actual_dx_mm)
              : 0.5));

    return {
      voltageV,
      currentA,
      dxMm,
      isNormalized,
      analysisMode: isNormalized && currentA === undefined ? 'normalized' : undefined,
      currentPurpose: sameNet ? (solved?.currentPurpose || sum?.precheck?.current_purpose) : undefined,
    };
  }

  function normalizeJointCatalogPayload(parsedCat) {
    if (!parsedCat || typeof parsedCat !== 'object') return null;
    const normalizeEntry = (rawEntry, fallbackMpn) => {
      if (!rawEntry || typeof rawEntry !== 'object' || Array.isArray(rawEntry)) return null;
      const mpn = String(rawEntry.mpn || rawEntry.part || fallbackMpn || '').trim();
      if (!mpn) return null;
      const spec = {};
      spec.manufacturer = (typeof rawEntry.manufacturer === 'string' && rawEntry.manufacturer.trim())
        ? rawEntry.manufacturer.trim()
        : 'Custom';
      const pkgMatch = String(rawEntry.package || rawEntry.footprint || mpn).match(/\b(0201|0402|0603|0805|1206|1210)\b/);
      spec.package = pkgMatch ? pkgMatch[1] : '0402';
      const nomF = rawEntry.nominal_f != null
        ? Number(rawEntry.nominal_f)
        : (rawEntry.c_f != null
            ? Number(rawEntry.c_f)
            : (rawEntry.c_uf != null
                ? Number(rawEntry.c_uf) * 1e-6
                : (rawEntry.c_nf != null
                    ? Number(rawEntry.c_nf) * 1e-9
                    : (rawEntry.c_pf != null ? Number(rawEntry.c_pf) * 1e-12 : NaN))));
      if (Number.isFinite(nomF) && nomF > 0) spec.nominal_f = nomF;
      const esrOhm = rawEntry.esr_ohm != null
        ? Number(rawEntry.esr_ohm)
        : (rawEntry.esr_mohm != null ? Number(rawEntry.esr_mohm) * 1e-3 : NaN);
      if (Number.isFinite(esrOhm) && esrOhm > 0) spec.esr_ohm = esrOhm;
      const eslH = rawEntry.esl_h != null
        ? Number(rawEntry.esl_h)
        : (rawEntry.esl_nh != null ? Number(rawEntry.esl_nh) * 1e-9 : NaN);
      if (Number.isFinite(eslH) && eslH > 0) spec.esl_h = eslH;
      const ratedV = rawEntry.rated_v != null ? Number(rawEntry.rated_v) : 16;
      if (Number.isFinite(ratedV) && ratedV > 0) spec.rated_v = ratedV;
      const diel = (typeof rawEntry.dielectric === 'string' && rawEntry.dielectric.trim())
        ? rawEntry.dielectric.trim()
        : 'X7R';
      spec.dielectric = diel;
      if (Array.isArray(rawEntry.bias_curve)) spec.bias_curve = rawEntry.bias_curve;
      if (Array.isArray(rawEntry.temperature_curve)) spec.temperature_curve = rawEntry.temperature_curve;
      if (rawEntry.kappa_rated != null && Number.isFinite(Number(rawEntry.kappa_rated))) {
        spec.kappa_rated = Number(rawEntry.kappa_rated);
      } else if (!spec.bias_curve && !['C0G', 'NP0'].includes(diel.toUpperCase())) {
        spec.kappa_rated = 0.7;
      }
      if (rawEntry.tolerance != null && rawEntry.tolerance !== '') spec.tolerance = rawEntry.tolerance;
      return [mpn, spec];
    };

    const out = {};
    if (Array.isArray(parsedCat)) {
      for (let i = 0; i < parsedCat.length; i += 1) {
        const pair = normalizeEntry(parsedCat[i], 'CUSTOM_CAP_' + (i + 1));
        if (pair) out[pair[0]] = pair[1];
      }
    } else {
      for (const [key, val] of Object.entries(parsedCat)) {
        const pair = normalizeEntry(val, key);
        if (pair) out[pair[0]] = pair[1];
      }
    }
    return Object.keys(out).length > 0 ? out : null;
  }

  async function handleWhatIfPrecheck() {
    if (state.offlineDemo && !state.connected) {
      if (typeof promptConnectEngineForLiveAction === 'function') {
        promptConnectEngineForLiveAction('运行改板试算');
      }
      return;
    }
    if (state.boardDirty) return showBanner('画布已变更，请重新同步。', 'warn');
    if (state.txRunning || state.whatIfRunning) return;
    if (!state.boardToken || !state.analysis) {
      showBanner('请先完成一次电源检查，再进行虚拟试算。', 'warn');
      return;
    }
    const patches = getSelectedCandidatePatches({ preview: true });
    const analysis = state.analysis;
    const boardToken = state.boardToken;
    const unchanged = () => state.analysis === analysis && state.boardToken === boardToken &&
      patches.length === getSelectedCandidatePatches({ preview: true }).length &&
      patches.every(p=>state.selectedPatchIds.has(p.patch_id));
    if (patches.length === 0) {
      showBanner('请先勾选要试算的改板建议。', 'warn');
      return;
    }
    const net = (state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
    const elec = resolveActiveElectricalInputs(net);
    const voltageV = elec.voltageV;
    const currentA = elec.currentA;
    const dxMm = elec.dxMm;
    const coupled = Boolean($('chkCoupled').checked);
    const includeLoopGnd = Boolean($('chkLoopGnd') && $('chkLoopGnd').checked);
    const t1 = typeof getT1SolverOptions === 'function'
      ? getT1SolverOptions()
      : { roiZoom: Boolean($('chkRoiZoom') && $('chkRoiZoom').checked), roiBcMode: 'schur', calibrateVias: false };
    const roiZoom = t1.roiZoom;
    const overrides = getActiveBoundaryOverrides(net);

    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel: '虚拟预演试算（' + net + '）',
      dxMm,
      triggerSource: 'manual',
      onResume: () => handleWhatIfPrecheck(),
    });
    if (!guard.allowed || !unchanged()) return;
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);

    const d = resolveDeps();
    d.AppStore.patchAnalysis({
      whatIfRunning: true,
      activeBusyTasks: (d.state.activeBusyTasks || 0) + 1,
    });
    updatePatchSelectionToolbarInPlace();
    showBanner('正在试算 ' + patches.length + ' 项改板建议' + (guard.performanceMode ? '（性能模式 · 全量求解）' : '') + '…', 'info');
    try {
      const ruleOverrides = d.buildRuleOverridesPayload ? d.buildRuleOverridesPayload() : null;
      const reqPayload = PerformanceGuard.applyPayload(Object.assign(
        {
          board_token: state.boardToken,
          net,
          voltage_v: voltageV,
          ...(currentA !== undefined ? { current_a: currentA } : {}),
          ...(elec.analysisMode ? { analysis_mode: elec.analysisMode } : {}),
          dx_mm: dxMm,
          coupled,
          include_loop_gnd: includeLoopGnd,
          roi_zoom: roiZoom,
          roi_bc_mode: roiZoom ? t1.roiBcMode : undefined,
          calibrate_vias: t1.calibrateVias,
          candidate_vias: buildCandidateViaPayload(patches.filter((p) => !isLinePatch(p))),
          include_return_path: true,
          candidate_patches: patches.filter(isLinePatch),
          rule_overrides: ruleOverrides || undefined,
        },
        overrides
      ), guard);
      const data = await bridgeRequest('/api/v1/what-if', 'POST', reqPayload, PerformanceGuard.mergeRequestOptions({}, guard));
      if (!unchanged()) {
        showBanner('当前 PCB、检查结果或选中的建议已变化，请重新试算。', 'warn');
        return;
      }
      data._selectedPatches = patches.map((p) => Object.assign({}, p));
      clearPreviewFailureState();
      d.AppStore.patchAnalysis({ whatIfResult: data, whatIfStale: false });
      const localInfo = resolveWhatIfLocalBenefit(data, patches);
      const paired = Boolean(d.PhysicsPanel && d.PhysicsPanel.compare(data, patches));
      const bDrop = data.before && data.before.max_drop_mv;
      const aDrop = data.after && data.after.max_drop_mv;
      const dPct = data.delta && data.delta.max_drop_pct;
      const pctText = dPct != null && Number.isFinite(Number(dPct))
        ? ' (' + (Number(dPct) > 0 ? '+' : '') + Number(dPct).toFixed(1) + '%)'
        : '';
      if (paired) hideBanner();
      else {
        let localBannerPart = '';
        if (localInfo && Number.isFinite(Number(localInfo.before_local_peak_j_a_per_mm2)) &&
            Number.isFinite(Number(localInfo.after_local_peak_j_a_per_mm2))) {
          const bj = Number(localInfo.before_local_peak_j_a_per_mm2);
          const aj = Number(localInfo.after_local_peak_j_a_per_mm2);
          const djPct = Number(localInfo.local_peak_j_pct);
          const djTxt = Number.isFinite(djPct) && Math.abs(djPct) >= 0.05
            ? ' (' + (djPct > 0 ? '+' : '') + fmtNum(djPct, 1) + '%)'
            : '';
          localBannerPart = '局部细颈峰值电流密度 ' + fmtNum(bj, 1) + ' → ' + fmtNum(aj, 1) + ' A/mm²' + djTxt + '；';
        } else if (localInfo && Number.isFinite(Number(localInfo.before_effective_width_mm)) &&
                   Number.isFinite(Number(localInfo.after_effective_width_mm))) {
          localBannerPart = '局部等效过流宽度 ' + fmtNum(localInfo.before_effective_width_mm, 2) + ' → ' + fmtNum(localInfo.after_effective_width_mm, 2) + ' mm；';
        }
        const bottleneckTail = (localInfo && localInfo.global_bottleneck_elsewhere)
          ? '（全网峰值瓶颈位于其他位置，详见下方局部收益与全局对比）。'
          : ((localInfo && localInfo.low_global_impact)
            ? '（全网总压降变化较小，详见下方局部与全局对比）。'
            : '。');
        showBanner(
          '试算完成：' + localBannerPart + '全局最大压降 ' + fmtNum(bDrop, 1) + ' → ' + fmtNum(aDrop, 1) + ' mV' + pctText + bottleneckTail,
          'ok'
        );
      }
      renderRightPane();
      syncPatchComparisonUi();
      scheduleHeatmapRender();
    } catch (err) {
      if (state.analysis !== analysis || state.boardToken !== boardToken) return;
      if (!err?.cancelled && err?.name !== 'AbortError' && state.whatIfResult) {
        markPriorWhatIfSuperseded({
          kind: 'what_if',
          boardToken: state.boardToken,
          net,
          error_code: String(err?.error_code || err?.code || ''),
          title: '最近一次「先试算」未通过',
          message: String(err?.user_message || err?.message || '试算失败'),
          scopeExplanation: '下方保留的是更早一次成功的试算记录，并非本次失败试算的输出。',
          previewScopeTag: '先试算范围：已连通主铜区全量重算',
          whatIfScopeTag: '先试算范围：已连通主铜区全量重算',
        });
        renderRightPane();
        syncPatchComparisonUi();
      }
      showErrorBanner(err, '试算失败', { onRetry: () => handleWhatIfPrecheck() });
    } finally {
      endPerfTask();
      d.AppStore.patchAnalysis({
        whatIfRunning: false,
        activeBusyTasks: Math.max(0, (d.state.activeBusyTasks || 0) - 1),
      });
      updatePatchSelectionToolbarInPlace();
    }
  }

  async function handleDcViaStudyPreview(customVias) {
    if (state.boardDirty) return showBanner('画布已变更，请重新同步。', 'warn');
    if (state.txRunning || state.dcViaStudyRunning) return;
    if (!state.boardToken || !state.analysis) {
      showBanner('请先完成一次电源检查，再预览压降。', 'warn');
      return;
    }
    const custom = Array.isArray(customVias) && customVias.length > 0;
    const patches = custom ? [] : getSelectedCandidatePatches({ preview: true });
    const widths = patches.filter(isLinePatch);
    const candidateVias = custom ? customVias : buildCandidateViaPayload(patches.filter((p) => !isLinePatch(p)));
    if (!candidateVias.length && !widths.length) {
      showBanner('请勾选至少 1 个走线优化、咽喉补铜或添加过孔的建议。', 'warn');
      return;
    }
    const net = (state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
    const elec = resolveActiveElectricalInputs(net);
    const voltageV = elec.voltageV;
    const currentA = elec.currentA;
    const dxMm = elec.dxMm;
    const overrides = getActiveBoundaryOverrides(net);

    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel: '直流过孔压降预览（' + net + '）',
      dxMm,
      triggerSource: 'manual',
      onResume: () => handleDcViaStudyPreview(customVias),
    });
    if (!guard.allowed) return;
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);

    const d = resolveDeps();
    const analysis = d.state.analysis;
    const boardToken = d.state.boardToken;
    d.AppStore.patchAnalysis({
      dcViaStudyRunning: true,
      activeBusyTasks: (d.state.activeBusyTasks || 0) + 1,
    });
    updatePatchSelectionToolbarInPlace();
    try {
      const adv = getPhysicsAdvSolverOptions();
      const reqPayload = PerformanceGuard.applyPayload(Object.assign(
        {
          board_token: state.boardToken,
          net,
          voltage_v: voltageV,
          ...(currentA !== undefined ? { current_a: currentA } : {}),
          ...(elec.analysisMode ? { analysis_mode: elec.analysisMode } : {}),
          dx_mm: dxMm,
          ambient_temp_c: adv.ambient_temp_c ?? 25.0,
          port_radius_mm: adv.port_radius_mm ?? undefined,
          candidate_vias: candidateVias,
          candidate_patches: widths,
        },
        overrides
      ), guard);
      const data = await bridgeRequest(
        '/api/v1/study/dc-via/preview',
        'POST',
        reqPayload,
        PerformanceGuard.mergeRequestOptions({ allowSoftErrorCodes: ['REBUILD_REQUIRED'] }, guard)
      );
      if (analysis !== state.analysis || reqPayload.board_token !== state.boardToken) return;
      if (!custom) {
        const selected = d.getSelectedCandidatePatches({ preview: true });
        if (selected.length !== patches.length || selected.some((p, i) => p.patch_id !== patches[i].patch_id)) return;
      }
      const needsRebuild = Boolean(data && (data.rebuild_required || data.error_code === 'REBUILD_REQUIRED'));
      if (needsRebuild) {
        const cleanRebuildMsg = data.user_message || translateDcPreviewErrorText(data.error) || '需完整重算';
        d.AppStore.patchAnalysis({
          dcViaStudyResult: Object.assign({ rebuild_required: true }, data, {
            error: cleanRebuildMsg,
            user_message: cleanRebuildMsg,
          }),
        });
        if (state.whatIfResult) {
          markPriorWhatIfSuperseded(buildDcPreviewFailureRecord(
            { error_code: 'REBUILD_REQUIRED', user_message: cleanRebuildMsg },
            net,
            state.whatIfResult
          ));
        }
        showBanner(
          '当前修改超出固定晶格增量预览范围（' + cleanRebuildMsg + '），请使用「先试算」执行完整重建。',
          'warn'
        );
      } else if (data && data.ok) {
        clearPreviewFailureState();
        d.AppStore.patchAnalysis({ dcViaStudyResult: data });
        const hitTag = data.study_cache_hit ? '复用分解' : '首次分解';
        showBanner(
          '压降预览（' + hitTag + ' · ' + fmtNum(data.elapsed_ms, 1) + ' ms）：压降 ' +
            fmtNum(data.baseline_drop_mv, 2) + ' → ' + fmtNum(data.updated_drop_mv, 2) +
            ' mV（' + safeSavedQuantity(data.saved_mv, 2, 'mV') + '）。',
          'ok'
        );
      } else {
        d.AppStore.patchAnalysis({ dcViaStudyResult: data });
      }
      renderRightPane();
      syncPatchComparisonUi();
    } catch (err) {
      if (analysis !== state.analysis || boardToken !== state.boardToken) return;
      if (!err?.cancelled && err?.name !== 'AbortError') {
        const failRecord = buildDcPreviewFailureRecord(err, net, state.whatIfResult);
        d.AppStore.patchAnalysis({ dcViaStudyResult: null });
        markPriorWhatIfSuperseded(failRecord);
        if (failRecord.isDisconnect && err && typeof err === 'object' && !String(err.user_message || err.message || '').includes('范围差异')) {
          const baseText = String(err.user_message || err.message || '电源网络存在孤立未连通焊盘');
          err.user_message = baseText + ' —— ' + failRecord.scopeExplanation;
          if (!Array.isArray(err.hints) || err.hints.length === 0) {
            err.hints = [
              '请在嘉立创 EDA 中检查报错焊盘是否存在未布通飞线、孤立铜皮或缺失换层过孔。',
              '下方早先的「先试算」面板为历史记录（仅含已连通主铜区）。',
            ];
          }
        }
        renderRightPane();
        syncPatchComparisonUi();
      }
      showErrorBanner(err, '压降预览失败', { onRetry: () => handleDcViaStudyPreview(customVias) });
    } finally {
      endPerfTask();
      d.AppStore.patchAnalysis({
        dcViaStudyRunning: false,
        activeBusyTasks: Math.max(0, (d.state.activeBusyTasks || 0) - 1),
      });
      updatePatchSelectionToolbarInPlace();
    }
  }

  async function handleJointSynthesisPreview() {
    if (state.boardDirty) return showBanner('画布已变更，请重新同步。', 'warn');
    if (state.txRunning || state.jointSynthesisRunning) return;
    if (!state.boardToken || !state.analysis) {
      showBanner('请先完成一次电源检查，再运行联合预算寻优。', 'warn');
      return;
    }
    const form = state.jointSynthForm || { K: 2, W: 2, M: 1, dropMv: '', includeReturnDc: false, includePdn: true };
    const kVal = parseInt(String(form.K), 10);
    const wVal = traceWideningEnabled() ? parseInt(String(form.W), 10) : 0;
    const mVal = parseInt(String(form.M), 10);
    const K = Number.isFinite(kVal) ? Math.max(0, Math.min(32, kVal)) : 0;
    const W = Number.isFinite(wVal) ? Math.max(0, Math.min(32, wVal)) : 0;
    const M = Number.isFinite(mVal) ? Math.max(0, Math.min(32, mVal)) : 0;
    if (K + W + M <= 0) {
      showBanner('请至少为过孔 (K)' + (traceWideningEnabled() ? '、加宽走线 (W)' : '') + ' 或电容换料 (M) 设置一项大于 0 的预算。', 'warn');
      return;
    }
    if (K + W + M > 48) {
      showBanner('联合预算总数 (K + W + M) 不能超过 48。', 'warn');
      return;
    }
    const dropStr = String(form.dropMv != null ? form.dropMv : '').trim();
    let targetDropMv = null;
    if (dropStr !== '') {
      const parsed = parseFloat(dropStr);
      if (!Number.isFinite(parsed) || parsed <= 0) {
        showBanner('目标压降须为大于 0 的正数 (mV)，或留空自动最小化。', 'warn');
        return;
      }
      targetDropMv = parsed;
    }

    const net = (state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
    const elec = resolveActiveElectricalInputs(net);
    const voltageV = elec.voltageV;
    const currentA = elec.currentA;
    const dxMm = elec.dxMm;
    const rawOverrides = getActiveBoundaryOverrides(net) || {};
    const safeOverrides = {};
    for (const k of ['source_refs', 'sink_refs', 'sink_currents', 'sink_weights']) {
      if (rawOverrides[k] !== undefined) safeOverrides[k] = rawOverrides[k];
    }

    const jointCfg = {
      budget: { K, W, M },
      include_return_dc: Boolean(form.includeReturnDc),
    };
    const targets = {};
    if (targetDropMv != null) targets.drop_mv = targetDropMv;
    const parseMaskVal = (raw) => {
      const s = String(raw || '').trim();
      if (!s) return null;
      if (s.startsWith('[') || s.startsWith('{')) {
        try { return JSON.parse(s); } catch (_e) { return null; }
      }
      const n = Number(s);
      return Number.isFinite(n) && n > 0 ? n : null;
    };
    const loopMask = parseMaskVal(form.loopMask);
    if (loopMask != null) targets.loop_mask = loopMask;
    const transferMask = parseMaskVal(form.transferMask);
    if (transferMask != null) targets.transfer_mask = transferMask;
    const pdnMask = parseMaskVal(form.pdnMask);
    if (pdnMask != null) targets.pdn_mask = pdnMask;
    if (Object.keys(targets).length > 0) jointCfg.targets = targets;

    const weights = {};
    for (const [fk, tk] of [['wDrop', 'dc'], ['wLoss', 'antiresonance'], ['wLoop', 'loop'], ['wTransfer', 'transfer'], ['wPdn', 'pdn']]) {
      const v = String(form[fk] != null ? form[fk] : '').trim();
      if (v !== '' && Number.isFinite(Number(v)) && Number(v) >= 0) weights[tk] = Number(v);
    }
    if (Object.keys(weights).length > 0) jointCfg.weights = weights;

    const acCfg = {};
    const acMin = parseFloat(form.acFminHz);
    const acMax = parseFloat(form.acFmaxHz);
    if (Number.isFinite(acMin) && acMin > 0 && Number.isFinite(acMax) && acMax > acMin) {
      acCfg.f_min_hz = acMin;
      acCfg.f_max_hz = acMax;
    }
    if (Object.keys(acCfg).length > 0) jointCfg.ac = acCfg;

    if (form.includePdn || pdnMask != null || String(form.sourceRMohm || '').trim() || String(form.sourceLNh || '').trim()) {
      const pdnFmin = parseFloat(form.pdnFminHz);
      const pdnFmax = parseFloat(form.pdnFmaxHz);
      const pdnCfg = {
        band_hz: [
          Number.isFinite(pdnFmin) && pdnFmin > 0 ? pdnFmin : 1e5,
          Number.isFinite(pdnFmax) && pdnFmax > 0 ? pdnFmax : 3e7,
        ],
      };
      const srcR = parseFloat(form.sourceRMohm);
      const srcL = parseFloat(form.sourceLNh);
      if (Number.isFinite(srcR)) {
        if (srcR <= 0) {
          showBanner('PDN 源内阻须为大于 0 的正数 (mΩ)，或留空使用默认源阻抗。', 'warn');
          return;
        }
        pdnCfg.source_r_ohm = srcR * 1e-3;
      }
      if (Number.isFinite(srcL) && srcL >= 0) pdnCfg.source_l_nh = srcL;
      jointCfg.pdn = pdnCfg;
    }
    const viaSourceMap = { grid: 'field', candidates: 'stitch', field: 'field', stitch: 'stitch', hybrid: 'hybrid' };
    if (form.viaSource && form.viaSource !== 'auto' && viaSourceMap[form.viaSource]) {
      jointCfg.via_source = viaSourceMap[form.viaSource];
    }
    const swPasses = parseInt(form.swapPasses, 10);
    if (Number.isFinite(swPasses) && swPasses >= 0) jointCfg.swap_passes = swPasses;
    const catRaw = String(form.mlccCatalogJson || '').trim();
    if (catRaw) {
      let parsedCat;
      try {
        parsedCat = JSON.parse(catRaw);
      } catch (_e) {
        showBanner('自定义 MLCC 料库 JSON 格式无效，请检查后重试。', 'warn');
        return;
      }
      const normCat = normalizeJointCatalogPayload(parsedCat);
      if (!normCat) {
        showBanner('自定义 MLCC 料库需包含正的容值、ESR 与 ESL（支持对象字典或数组格式）。', 'warn');
        return;
      }
      jointCfg.catalog = normCat;
    }

    const ruleOverrides = typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload() : null;
    const ambTemp = ruleOverrides && Number.isFinite(ruleOverrides.ambient_temp_c) ? ruleOverrides.ambient_temp_c : 25.0;

    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel: '联合预算寻优（' + net + '）',
      dxMm,
      triggerSource: 'manual',
      onResume: () => handleJointSynthesisPreview(),
    });
    if (!guard.allowed) return;
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);

    const d = resolveDeps();
    const analysisRef = d.state.analysis;
    const boardTokenRef = d.state.boardToken;
    d.AppStore.patchAnalysis({
      jointSynthesisRunning: true,
      activeBusyTasks: (d.state.activeBusyTasks || 0) + 1,
    });
    renderRightPane();
    showBanner(
      '正在执行联合预算寻优（过孔 K=' + K + ' · 扩线 W=' + W + ' · 换料 M=' + M + '）' +
      (guard.performanceMode ? '（性能模式 · 全量求解）' : '') + '…',
      'info'
    );

    try {
      const reqPayload = PerformanceGuard.applyPayload(Object.assign(
        {
          board_token: boardTokenRef,
          net,
          voltage_v: voltageV,
          ...(currentA !== undefined ? { current_a: currentA } : {}),
          ...(elec.analysisMode ? { analysis_mode: elec.analysisMode } : {}),
          dx_mm: dxMm,
          ambient_temp_c: ambTemp,
          joint_synthesis: jointCfg,
          rule_overrides: ruleOverrides || undefined,
        },
        safeOverrides
      ), guard);
      const data = await bridgeRequest(
        '/api/v1/study/dc-via/preview',
        'POST',
        reqPayload,
        PerformanceGuard.mergeRequestOptions({ timeoutMs: 120000, allowSoftErrorCodes: ['REBUILD_REQUIRED'] }, guard)
      );
      if (analysisRef !== state.analysis || boardTokenRef !== state.boardToken) return;
      const needsRebuild = Boolean(data && (data.rebuild_required || data.error_code === 'REBUILD_REQUIRED'));
      // A mixed plan's predicted metrics cannot be reused for a subset.
      if (Array.isArray(data?.patches) && data.patches.some(blockedWidening)) {
        d.AppStore.patchAnalysis({ jointSynthesisResult: null });
        scheduleHeatmapRender();
        return;
      }
      d.AppStore.patchAnalysis({
        jointSynthesisResult: needsRebuild ? Object.assign({ rebuild_required: true }, data) : data,
      });
      if (needsRebuild) {
        showBanner('联合寻优超出固定网格校验范围：' + (data.error || data.user_message || '请调整预算或精度后重试。'), 'warn');
      } else if (data && data.ok) {
        const bDrop = data.baseline && data.baseline.drop_mv;
        const aDrop = data.after && data.after.drop_mv;
        const used = data.used || {};
        showBanner(
          '联合预算寻优完成（已用 K=' + (used.K || 0) + (traceWideningEnabled() ? ' / W=' + (used.W || 0) : '') + ' / M=' + (used.M || 0) + '）：压降 ' +
          fmtNum(bDrop, 2) + ' → ' + fmtNum(aDrop, 2) + ' mV（' + safeSavedQuantity(data.saved_mv, 2, 'mV') + '）。',
          'ok'
        );
      }
      renderRightPane();
      scheduleHeatmapRender();
    } catch (err) {
      showErrorBanner(err, '联合预算寻优失败', { onRetry: () => handleJointSynthesisPreview() });
    } finally {
      endPerfTask();
      d.AppStore.patchAnalysis({
        jointSynthesisRunning: false,
        activeBusyTasks: Math.max(0, (d.state.activeBusyTasks || 0) - 1),
      });
      renderRightPane();
    }
  }

  function normalizeCapSpecForIntent(params, existing) {
    const src = (params && params.model_spec && typeof params.model_spec === 'object')
      ? params.model_spec
      : (params && typeof params === 'object' ? params : {});
    const prev = (existing && typeof existing === 'object') ? existing : {};
    const out = {};
    const nomF = src.nominal_f != null ? Number(src.nominal_f)
      : (params && params.nominal_f != null ? Number(params.nominal_f)
        : (params && params.c_nf != null ? Number(params.c_nf) * 1e-9
          : (prev.nominal_f != null ? Number(prev.nominal_f)
            : (prev.c_nf != null ? Number(prev.c_nf) * 1e-9 : NaN))));
    if (Number.isFinite(nomF) && nomF > 0) out.nominal_f = nomF;
    const ratedV = src.rated_v != null ? src.rated_v : (params && params.rated_v != null ? params.rated_v : prev.rated_v);
    if (ratedV != null && Number.isFinite(Number(ratedV)) && Number(ratedV) > 0) out.rated_v = Number(ratedV);
    const diel = src.dielectric != null ? src.dielectric : (params && params.dielectric != null ? params.dielectric : prev.dielectric);
    if (typeof diel === 'string' && diel.trim()) out.dielectric = diel.trim();
    const tol = src.tolerance != null ? src.tolerance : prev.tolerance;
    if (tol != null && tol !== '') out.tolerance = tol;
    const esrOhm = src.esr_ohm != null ? Number(src.esr_ohm)
      : (params && params.esr_ohm != null ? Number(params.esr_ohm)
        : (params && params.esr_mohm != null ? Number(params.esr_mohm) * 1e-3
          : (prev.esr_ohm != null ? Number(prev.esr_ohm)
            : (prev.esr_mohm != null ? Number(prev.esr_mohm) * 1e-3 : NaN))));
    if (Number.isFinite(esrOhm) && esrOhm >= 0) out.esr_ohm = esrOhm;
    const eslH = src.esl_h != null ? Number(src.esl_h)
      : (params && params.esl_h != null ? Number(params.esl_h)
        : (params && params.esl_nh != null ? Number(params.esl_nh) * 1e-9
          : (prev.esl_h != null ? Number(prev.esl_h)
            : (prev.esl_nh != null ? Number(prev.esl_nh) * 1e-9 : NaN))));
    if (Number.isFinite(eslH) && eslH >= 0) out.esl_h = eslH;
    if (Array.isArray(src.bias_curve)) out.bias_curve = src.bias_curve;
    else if (Array.isArray(prev.bias_curve)) out.bias_curve = prev.bias_curve;
    if (Array.isArray(src.temperature_curve)) out.temperature_curve = src.temperature_curve;
    else if (Array.isArray(prev.temperature_curve)) out.temperature_curve = prev.temperature_curve;
    const aging = src.aging_pct_decade != null ? src.aging_pct_decade : prev.aging_pct_decade;
    if (aging != null && Number.isFinite(Number(aging))) out.aging_pct_decade = Number(aging);
    const hours = src.hours != null ? src.hours : prev.hours;
    if (hours != null && Number.isFinite(Number(hours))) out.hours = Number(hours);
    const kappa = src.kappa_rated != null ? src.kappa_rated : prev.kappa_rated;
    if (kappa != null && Number.isFinite(Number(kappa))) out.kappa_rated = Number(kappa);
    const spice = src.spice != null ? src.spice : prev.spice;
    if (typeof spice === 'string' && spice.trim()) out.spice = spice.trim();
    const partStr = (typeof src.part === 'string' && src.part.trim())
      ? src.part.trim()
      : (params && typeof params.mpn === 'string' && params.mpn.trim()
        ? params.mpn.trim()
        : (params && typeof params.part === 'string' && params.part.trim()
          ? params.part.trim()
          : (typeof prev.part === 'string' && prev.part.trim() ? prev.part.trim() : '')));
    if (partStr) out.part = partStr;
    return out;
  }

  async function handleWriteJointMlccToIntent() {
    const js = state.jointSynthesisResult;
    if (!state.boardToken || !js) return;
    let nextIntent = js.updated_intent && typeof js.updated_intent === 'object'
      ? JSON.parse(JSON.stringify(js.updated_intent))
      : (typeof buildIntentPayloadForSave === 'function'
          ? buildIntentPayloadForSave()
          : JSON.parse(JSON.stringify(state.intentData || { schema_version: '0.2' })));
    if (!js.updated_intent && Array.isArray(js.patches)) {
      const mlccList = js.patches.filter((p) => p && (p.kind === 'fit_mlcc' || p.kind === 'replace_mlcc'));
      if (!nextIntent.models || typeof nextIntent.models !== 'object') nextIntent.models = {};
      if (!nextIntent.models.capacitors || typeof nextIntent.models.capacitors !== 'object') nextIntent.models.capacitors = {};
      for (const p of mlccList) {
        const params = p.params && typeof p.params === 'object' ? p.params : {};
        const ref = String(params.refdes || '').trim();
        if (!ref) continue;
        nextIntent.models.capacitors[ref] = normalizeCapSpecForIntent(params, nextIntent.models.capacitors[ref]);
        if (nextIntent.c_at_bias && typeof nextIntent.c_at_bias === 'object') {
          delete nextIntent.c_at_bias[ref];
        }
      }
    }
    try {
      const current = captureIntentRequest($('railSelect')?.value || '');
      const body = { board_token: state.boardToken, intent: nextIntent, save_to_disk: true };
      const pathInput = $('intentPathInput') ? $('intentPathInput').value.trim() : '';
      if (pathInput) body.intent_path = pathInput;
      const resp = await bridgeRequest('/api/v1/intent', 'POST', body, { timeoutMs: 15000 });
      if (!current() || js !== state.jointSynthesisResult) return;
      const d = resolveDeps();
      const intentPatch = { intentDirty: false };
      if (resp && resp.intent) intentPatch.intentData = resp.intent;
      if (resp && resp.saved_path) intentPatch.intentPath = resp.saved_path;
      d.AppStore.patchBoard(intentPatch);
      d.renderIntentDrawer?.();
      d.EpTelemetry?.track?.('extension.joint_write_intent', {});
      d.EpConfigBus?.emitChange?.(['power_intent'], { source: 'joint_synthesis', reason: 'write_mlcc_selection' });
      showBanner('已将电容选型写回电源意图' + (resp && resp.saved_path ? '（' + resp.saved_path + '）' : '') + '。', 'ok');
    } catch (err) {
      showErrorBanner(err, '写回电容选型至电源意图失败');
    }
  }

  async function runPostPatchAutoRecheckImpl(beforeSnap, appliedEntries, opts) {
    const d = resolveDeps();
    const o = opts || {};
    if (!beforeSnap || !canLocateBoardInEda()) return false;
    if (!hasEda() || !eda.sys_FileManager || typeof eda.sys_FileManager.getDocumentFile !== 'function') {
      return false;
    }
    showBanner('步骤 5/5：正在自动重读改板后 PCB 并复检对比...', 'info');
    const revision = state.canvasRevision;
    const read = (state.boardReadVersion || 0) + 1;
    d.AppStore.patchBoard({ boardReadVersion: read });
    const requestGen = state.requestGen;
    const current = () => read === state.boardReadVersion && revision === state.canvasRevision &&
      requestGen === state.requestGen && beforeSnap.boardToken === state.boardToken;
    const edaCtx = await readEdaProjectContext();
    const identity = beforeSnap.identity || state.loadedBoardIdentity;
    if (!current() || !sameCanvas(identity, edaCtx)) {
      throw new Error('请切回刚刚修复的 PCB 页面再复检。');
    }
    const exportBase = sanitizeExportBaseName(edaCtx.boardName || state.filename);
    const docFile = await eda.sys_FileManager.getDocumentFile(exportBase, undefined, 'epro2');
    if (!docFile) {
      throw new Error('未能重新导出改板后的 PCB 文档，请点击「重新读取」手动复检。');
    }
    const fname = (docFile && docFile.name) ? docFile.name : (exportBase + '.epro2');
    const buffer = await exportedFileBytes(docFile);
    const signature = await canvasSignature(buffer);
    const b64 = await fileOrBlobToBase64(buffer);
    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel: '改板后自动复检（' + (beforeSnap.net || 'PCB') + '）',
      dxMm: beforeSnap.dxMm,
      triggerSource: 'manual',
      onResume: () => runPostPatchAutoRecheck(beforeSnap, appliedEntries, opts),
    });
    if (!guard.allowed || !current() || !sameCanvas(identity, await readEdaProjectContext()) ||
        !current()) return false;
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);
    const reqBody = PerformanceGuard.applyPayload(Object.assign(
      {
        before_board_token: beforeSnap.boardToken,
        before_summary: beforeSnap.summary || undefined,
        content_base64: b64,
        filename: fname,
        project_uuid: identity.projectUuid,
        document_uuid: identity.documentUuid,
        project_name: identity.projectName,
        net: beforeSnap.net,
        voltage_v: beforeSnap.voltageV,
        ...(Number.isFinite(Number(beforeSnap.currentA)) && Number(beforeSnap.currentA) > 0
          ? { current_a: Number(beforeSnap.currentA) }
          : (beforeSnap.analysisMode ? { analysis_mode: beforeSnap.analysisMode } : {})),
        dx_mm: beforeSnap.dxMm,
        coupled: beforeSnap.coupled,
        include_loop_gnd: beforeSnap.includeLoopGnd,
        roi_zoom: beforeSnap.roiZoom,
        roi_bc_mode: beforeSnap.roiZoom ? (beforeSnap.roiBcMode || ($('selRoiBcMode') && $('selRoiBcMode').value) || 'schur') : undefined,
        calibrate_vias: beforeSnap.calibrateVias != null ? Boolean(beforeSnap.calibrateVias) : Boolean($('chkCalibrateVias') && $('chkCalibrateVias').checked),
        applied_patches: appliedEntries || beforeSnap.appliedPatches || [],
        rule_overrides: typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload() : undefined,
      },
      beforeSnap.overrides || {}
    ), guard);
    let rec;
    try {
      rec = await bridgeRequest('/api/v1/recheck', 'POST', reqBody, PerformanceGuard.mergeRequestOptions({}, guard));
    } finally {
      endPerfTask();
    }
    if (!rec?.board_token || !rec.analysis || typeof rec.analysis !== 'object' || rec.ok === false || !current() ||
        !sameCanvas(identity, await readEdaProjectContext()) || signature !== await readCanvasSignature(identity) ||
        !current() || !await VaultSecurity.sealUpload({ filename: fname, base64: b64, bytes: buffer, identity }, current) ||
        !current()) return false;
    invalidateSignoff();
    const recheckBoardPatch = {
      canvasSignature: signature,
      boardToken: rec.board_token,
      filename: fname,
      boardDirty: false,
    };
    if (rec.geometry_hash) recheckBoardPatch.geometryHash = rec.geometry_hash;
    d.AppStore.patchBoard(recheckBoardPatch);
    savePanelSessionPointer();
    updateDirtyUi();

    d.AppStore.patchAnalysis({
      comparisonResult: {
        mode: 'post_patch',
        net: beforeSnap.net,
        before_board_token: beforeSnap.boardToken,
        after_board_token: rec.board_token || state.boardToken,
        before: rec.before || beforeSnap.summary || {},
        after: rec.after || (rec.analysis && rec.analysis.summary) || {},
        delta: rec.delta || {},
        comparison: rec.comparison || null,
        applied_patches: appliedEntries || beforeSnap.appliedPatches || [],
      },
      dcViaStudyResult: null,
      jointSynthesisResult: null,
      whatIfResult: null,
      whatIfStale: false,
    });
    clearPreviewFailureState();

    applyAnalysisResult(rec.analysis, 'computed', beforeSnap.net, beforeSnap.coupled, {
      keepDrc: true,
      keepApplied: false,
      silentBanner: true,
    });

    const bDrop = state.comparisonResult.before.max_drop_mv;
    const aDrop = state.comparisonResult.after.max_drop_mv;
    const dPct = state.comparisonResult.delta.max_drop_pct;
    const bVias = state.comparisonResult.before.overloaded_vias_count;
    const aVias = state.comparisonResult.after.overloaded_vias_count;
    const pctStr = dPct != null && Number.isFinite(Number(dPct))
      ? ' (' + (Number(dPct) > 0 ? '+' : '') + Number(dPct).toFixed(1) + '%)'
      : '';
    const viaStr = bVias != null && aVias != null ? (' · 过载过孔 ' + bVias + ' → ' + aVias) : '';
    if (state.vcs.repoRoot) vcsRefreshAll({ silent: true });
    if (rec.workspace_error) {
      showBanner(rec.workspace_error, 'warn', { detail: rec.workspace_error_detail });
    } else if (!o.silentBanner) {
      showBanner(
        '补孔 + DRC + 自动复检闭环完成！ΔV: ' + fmtNum(bDrop, 1) + ' → ' + fmtNum(aDrop, 1) + ' mV' + pctStr + viaStr + (rec.workspace_snapshot ? '。已保存修复快照。' : '。'),
        'ok',
        {
          title: '改板当前值对比就绪',
          actionLabel: '导出离线报告',
          onAction: handleExportComparisonHtml,
        }
      );
    }
    return true;
  }

  async function handleExportComparisonHtml() {
    if (state.exportingReport) return;
    if (!state.boardToken && !state.comparisonResult) {
      showBanner('完成分析或改板复检后可导出对比报告。', 'warn');
      return;
    }
    const comp = state.comparisonResult || null;
    const wi = state.whatIfResult || null;
    const net = (comp && comp.net) || (wi && wi.net) || (state.analysis && state.analysis.summary && state.analysis.summary.net) || $('railSelect').value;
    const elec = resolveActiveElectricalInputs(net);
    const voltageV = elec.voltageV;
    const currentA = elec.currentA;
    const dxMm = elec.dxMm;
    const coupled = Boolean($('chkCoupled').checked);
    const overrides = getActiveBoundaryOverrides(net);

    const d = resolveDeps();
    d.AppStore.patchAnalysis({ exportingReport: true });
    const btn = $('btnExportComparisonHtml');
    if (btn) btn.disabled = true;
    showBanner('正在生成离线对比报告...', 'info');
    try {
      const payload = Object.assign(
        {
          before_board_token: (comp && comp.before_board_token) || state.boardToken,
          after_board_token: (comp && comp.after_board_token) || state.boardToken,
          board_token: state.boardToken,
          before_summary: (comp && comp.before) || (wi && wi.before) || (state.analysis && state.analysis.summary) || undefined,
          net,
          voltage_v: voltageV,
          ...(currentA !== undefined ? { current_a: currentA } : {}),
          ...(elec.analysisMode ? { analysis_mode: elec.analysisMode } : {}),
          dx_mm: dxMm,
          coupled,
          applied_patches: (comp && comp.applied_patches) || [],
          rule_overrides: d.buildRuleOverridesPayload ? d.buildRuleOverridesPayload() : undefined,
          format: 'json',
        },
        overrides
      );
      const resp = await bridgeRequest('/api/v1/report/comparison', 'POST', payload);
      const htmlContent = resp && typeof resp.html === 'string' ? resp.html : '';
      if (!htmlContent) {
        throw new Error('服务端未返回离线报告内容');
      }
      const safeNet = String(net || 'board').replace(/[^a-zA-Z0-9._-]+/g, '_');
      const filename = (resp && resp.filename) || ('eprjphys_comparison_' + safeNet + '.html');
      const blob = new Blob([htmlContent], { type: 'text/html;charset=utf-8' });
      const blobUrl = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = blobUrl;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(() => URL.revokeObjectURL(blobUrl), 2500);
      showBanner('已导出离线对比报告 · ' + filename, 'ok');
    } catch (err) {
      showErrorBanner(err, '导出离线对比报告失败');
    } finally {
      d.AppStore.patchAnalysis({ exportingReport: false });
      const b2 = $('btnExportComparisonHtml');
      if (b2) b2.disabled = false;
    }
  }

  function updateRailsTabBadge() {
    const badge = $('tabCntRails');
    if (!badge) return;
    const rep = state.railScanReport;
    if (!rep || !Array.isArray(rep.rails) || rep.rails.length === 0) {
      badge.style.display = 'none';
      return;
    }
    const errCnt = rep.rails.filter((r) => normalizeSeverity(r.health_level) === 'error').length;
    const warnCnt = rep.rails.filter((r) => normalizeSeverity(r.health_level) === 'warn').length;
    badge.style.display = 'inline-flex';
    badge.textContent = String(errCnt + warnCnt);
    badge.title = '已扫描 ' + rep.rails.length + ' 路，高风险 ' + errCnt + ' 路，待优化 ' + warnCnt + ' 路';
    badge.className = 'tab-count ' + (errCnt > 0 ? 'err' : warnCnt > 0 ? 'warn' :
      state.railScanRunning || rep.incomplete ? '' : 'ok');
  }

  function switchRightTab(tabName, deps) {
    const d = resolveDeps(deps);
    d.AppStore.patchAnalysis({ activeRightTab: tabName });
    if (d.setPhyIssuesFolded && d.$('phyDropView')?.classList?.contains('is-issues-folded')) {
      d.setPhyIssuesFolded(false);
    }
    d.$('rightTabs')?.querySelectorAll('.tab').forEach((t) => {
      t.classList.toggle('active', t.getAttribute('data-rtab') === tabName);
    });
    if (typeof renderRightPane === 'function') renderRightPane();
    syncPatchComparisonUi();
  }


  function computeStitchFreqHintImpl() {
    if (typeof state === 'undefined' || !state) return null;
    let fMaxMhz = 0;
    let riseNs = Infinity;
    let sourceLabel = '';
    const consider = (mhz, trNs, label) => {
      if (Number.isFinite(mhz) && mhz > fMaxMhz) {
        fMaxMhz = mhz;
        if (label) sourceLabel = label;
      }
      if (Number.isFinite(trNs) && trNs > 0 && trNs < riseNs) {
        riseNs = trNs;
        if (label && !sourceLabel) sourceLabel = label;
      }
    };
    const netHint = (name) => {
      const up = String(name || '').toUpperCase();
      if (/USB3|SSRX|SSTX|PCIE|HDMI|TMDS|SERDES|SGMII/.test(up)) consider(2500, 0.12, name);
      else if (/DDR4|DDR3|LPDDR|MIPI|CSI|DSI/.test(up)) consider(1200, 0.25, name);
      else if (/RGMII|RMII|ETH|MDI|MDIO|SDIO|QSPI/.test(up)) consider(350, 0.8, name);
      else if (/USB|D\+|D-|DP$|DM$|_DP|_DM/.test(up)) consider(240, 1.0, name);
      else if (/SPI|CLK|MCLK|SCLK|XTAL|OSC/.test(up)) consider(100, 2.0, name);
    };
    const imp = state.analysis && (state.analysis.impedance || state.analysis.impedance_checks);
    if (imp) {
      for (const dp of (imp.diff_pair_checks || imp.diff_pairs || imp.dp || [])) {
        netHint(dp.pair_name || dp.pos_net || '');
      }
      for (const se of (imp.single_ended_checks || imp.single_ended || imp.se || [])) {
        netHint(se.net || '');
      }
    }
    for (const n of (state.boardSummary?.signal_nets || state.boardSummary?.net_names || state.boardSummary?.nets || [])) {
      netHint(typeof n === 'string' ? n : (n?.net || n?.name || ''));
    }
    const switchers = state.intentData?.analysis?.switchers || [];
    for (const sw of switchers) {
      const fHz = Number(sw?.frequency_hz);
      const tr = Number(sw?.rise_ns);
      if (Number.isFinite(fHz) && fHz > 0) {
        const kneeMhz = Number.isFinite(tr) && tr > 0 ? Math.min(500, 350 / tr) : Math.max(20, (fHz / 1e6) * 10);
        consider(kneeMhz, Number.isFinite(tr) && tr > 0 ? tr : 5, sw.net || '开关节点');
      }
    }
    if (fMaxMhz <= 0 && !Number.isFinite(riseNs)) return null;
    if (Number.isFinite(riseNs) && riseNs > 0 && riseNs < 100) {
      fMaxMhz = Math.max(fMaxMhz, Math.round(350 / riseNs));
    } else if (fMaxMhz > 0) {
      riseNs = Number((350 / fMaxMhz).toFixed(2));
    }
    // λ/20 spacing hint in FR-4 (v ≈ 150 mm/ns)
    const lambda20Mm = fMaxMhz > 0 ? Math.max(0.8, Math.min(12, Number((150000 / (20 * fMaxMhz)).toFixed(1)))) : null;
    return {
      fMaxMhz: Math.round(fMaxMhz),
      riseNs: Number(riseNs.toFixed(2)),
      lambda20Mm,
      sourceLabel: sourceLabel || '高速/开关网络',
    };
  }

  function updateStitchAutoHint() {
    const drawer = $('stitchDrawer');
    if (!drawer) return;
    const hint = resolveDeps().computeStitchFreqHint();
    const mhzEl = $('stitchMHz');
    const riseEl = $('stitchRiseNs');
    let bar = $('stitchAutoHintBar');
    if (!hint) {
      if (bar) bar.hidden = true;
      return;
    }
    if (mhzEl && !mhzEl.value) mhzEl.placeholder = '建议 ' + hint.fMaxMhz;
    if (riseEl && !riseEl.value) riseEl.placeholder = '建议 ' + hint.riseNs;
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'stitchAutoHintBar';
      bar.className = 'ep-autofill-bar';
      bar.style.marginTop = '4px';
      const statusEl = $('stitchStatus');
      if (statusEl && statusEl.parentNode === drawer) drawer.insertBefore(bar, statusEl);
      else drawer.appendChild(bar);
    }
    bar.hidden = false;
    const provPill = (typeof EpProvenance !== 'undefined' && EpProvenance)
      ? EpProvenance.pillHtml({ source: 'interface_profile', basis: '根据板上检测到的 ' + hint.sourceLabel + ' 推算转折频率与 λ/20 地孔间距' })
      : '';
    bar.innerHTML =
      '<span>建议关注频段：<strong>' + escapeHtml(String(hint.fMaxMhz)) + ' MHz</strong> · 上升沿 <strong>' + escapeHtml(String(hint.riseNs)) + ' ns</strong>' +
      (hint.lambda20Mm ? (' · λ/20 ≈ ' + escapeHtml(String(hint.lambda20Mm)) + ' mm') : '') + '</span> ' +
      provPill + ' ' +
      '<button type="button" class="btn btn-xs" id="btnStitchApplyHint">填入建议</button>';
    const applyBtn = $('btnStitchApplyHint');
    if (applyBtn) {
      applyBtn.onclick = () => {
        if (mhzEl && mhzEl.dataset.edited !== 'true') mhzEl.value = String(hint.fMaxMhz);
        if (riseEl && riseEl.dataset.edited !== 'true') riseEl.value = String(hint.riseNs);
        invalidateStitchPreview('已填入建议值，请重新规划。', 'all');
      };
    }
  }

  function toggleStitchDrawer(show) {
    EpTelemetry.track('extension.stitch_drawer', {opened:show});
    if (show && typeof closeOtherPhysicsDrawers === 'function') {
      closeOtherPhysicsDrawers('stitchDrawer');
    }
    $('stitchDrawer').classList.toggle('show', show);
    $('btnStitchToggle').setAttribute('aria-expanded', String(show));
    if (show) updateStitchAutoHint();
    if (show && typeof EDS !== 'undefined' && EDS?.SpotlightGuide?.isActive?.()) {
      EDS.SpotlightGuide.dismiss(false);
    }
    if (typeof PhysicsPanel !== 'undefined') PhysicsPanel.drawer('stitchDrawer', show);
    if (typeof syncPhysicsDrawerChrome === 'function') syncPhysicsDrawerChrome();
    scheduleHeatmapRender();
  }

  function stitchRequest() {
    const req = {
      board_token: state.boardToken,
      ground_mm: Number($('stitchGround').value),
      power_mm: Number($('stitchPower').value),
      target_distance_mm: Number($('stitchReturn').value),
    };
    if ($('stitchMHz') && $('stitchMHz').value) req.f_max_mhz = Number($('stitchMHz').value);
    if ($('stitchRiseNs') && $('stitchRiseNs').value) {
      const rt = Number($('stitchRiseNs').value);
      if (Number.isFinite(rt) && rt > 0) req.rise_time_ns = rt;
    }
    if ($('stitchPixelMm') && $('stitchPixelMm').value) {
      const px = Number($('stitchPixelMm').value);
      if (Number.isFinite(px) && px > 0) req.pixel_mm = px;
    }
    if ($('stitchScope') && $('stitchScope').value) req.scope = $('stitchScope').value;
    const parseNetList = (id) => {
      const el = $(id);
      if (!el || !String(el.value || '').trim()) return null;
      const arr = String(el.value).split(/[,，\s]+/).map((s) => s.trim()).filter(Boolean);
      return arr.length > 0 ? arr : null;
    };
    const nets = parseNetList('stitchNets');
    if (nets) req.nets = nets;
    const gndNets = parseNetList('stitchGroundNets');
    if (gndNets) req.ground_nets = gndNets;
    const ruleOverrides = typeof buildRuleOverridesPayload === 'function' ? buildRuleOverridesPayload() : null;
    if (ruleOverrides) req.rule_overrides = ruleOverrides;
    return req;
  }

  function stitchSummary(report) {
    const info = [];
    if (report.coverage_scope !== 'pour') info.push('未服务 '+report.unserved_count+' 孔');
    if (report.coverage_scope !== 'return') info.push('待覆盖 '+fmtNum(report.uncovered_mm2,2)+
      ' mm² · 不可缝合 '+fmtNum(report.unstitchable_mm2,2)+' mm²');
    return info.join(' · ');
  }

  function safeSavedQuantity(value, digits, unit) {
    if (typeof savedQuantity === 'function') return savedQuantity(value, digits, unit);
    if (value == null || value === '' || !Number.isFinite(Number(value))) return '暂无可比数据';
    const n = Number(value);
    const amount = fmtNum(Math.abs(n), digits) + (unit === '%' ? '' : ' ') + unit;
    if (!n) return '无变化（' + amount + '）';
    return (n > 0 ? '减少 ' : '增加 ') + amount;
  }

  function stitchPhysicsSummary(plan) {
    const ph = plan.physics || {}, info = [];
    if (ph.delta_l_mount_nh != null) info.push('安装电感' + safeSavedQuantity(ph.delta_l_mount_nh, 3, 'nH'));
    for (const row of ph.power || []) {
      info.push(row.net+' 压降'+safeSavedQuantity(row.delta_v_drop_mv, 3, 'mV')+'，过孔利用率 '+
        fmtNum(row.before_utilization*100,1)+'% → '+fmtNum(row.after_utilization*100,1)+'%');
    }
    for (const port of ph.return_ports || []) {
      if (port.status==='compared') info.push(port.patch_id+' 回路电感'+
        safeSavedQuantity(port.saved_loop_nh, 3, 'nH')+'，转移阻抗'+safeSavedQuantity(port.saved_transfer_mohm, 2, 'mΩ'));
    }
    const unavailEntries = Object.entries(ph.power_unavailable || {});
    if (unavailEntries.length) {
      const hasDisc = unavailEntries.some(([, reason]) => String(reason || '').toLowerCase().includes('disconnected'));
      info.push(unavailEntries.length + ' 个电源缺少可比较的完整工况' + (hasDisc ? '（含孤立未连负载焊盘）' : ''));
    }
    return info.length ? info.join(' · ') : '缺少可比较的负载或参考端口';
  }

  function syncStitchActionsImpl() {
    const d = resolveDeps();
    d.PhysicsPanel?.updatePlan?.();
    const busy = Boolean(d.state.stitchRun || d.state.txRunning);
    const plan = d.state.stitchPlan;
    const ready = !busy && !d.state.boardDirty && plan?.board_token === d.state.boardToken && plan?.patch_count;
    $('btnStitchScan').disabled = busy;
    $('btnStitchPlan').disabled = busy;
    $('btnStitchApply').disabled = !ready || !canLocateBoardInEda();
    $('btnStitchEvaluate').disabled = !ready || !plan.preview_id ||
      !(plan.steps.pad || plan.steps.power || plan.steps.return);
    const power = /** @type {HTMLInputElement} */ (document.querySelector('[data-stitch-step="power"]')).checked;
    $('stitchHotspots').disabled = d.state.txRunning || !power;
    $('stitchPowerScope').disabled = d.state.txRunning || !power || !!$('stitchNets').value.trim();
  }

  function invalidateStitchPreviewImpl(message, scope = 'all') {
    const d = resolveDeps();
    if (!$('stitchDrawer') || d.state.stitchVersion == null) return;
    const patch = { stitchVersion: d.state.stitchVersion + 1 };
    d.state.stitchRun?.controller.abort();
    if (scope !== 'coverage') patch.stitchPlan = null;
    if (scope !== 'plan') {
      patch.stitchReport = null;
      $('stitchField').replaceChildren(new Option('常规物理场',''));
    }
    d.AppStore.patchAnalysis(patch);
    $('stitchStatus').textContent = message;
    d.syncStitchActions();
    scheduleHeatmapRender();
  }

  function markStitchStale(message) {
    const d = resolveDeps();
    if (!$('stitchDrawer') || d.state.stitchVersion == null) return;
    d.AppStore.patchAnalysis({ stitchVersion: d.state.stitchVersion + 1 });
    d.state.stitchRun?.controller.abort();
    if (d.state.stitchPlan || d.state.stitchReport) {
      $('stitchStatus').textContent = message || '⚠ 画布已变更，当前为上次结果。同步 PCB 后重新规划。';
    }
    d.syncStitchActions();
    scheduleHeatmapRender();
  }

  async function loadStitchMap() {
    const report = state.stitchReport;
    const field = $('stitchField');
    const m = report?.maps[field.value];
    if (!m || m.data || !report.map_id || m.loading) return;
    m.loading = true;
    try {
      const page = await bridgeRequest('/api/v1/stitch/map','POST',
        {board_token:report.board_token, map_id:report.map_id, index:m.index});
      if (state.stitchReport !== report || report.board_token !== state.boardToken ||
          report.maps[field.value] !== m) return;
      // Keep just the active layer decoded. Other layers remain lossless on the engine.
      for (const other of report.maps) delete other.data;
      m.data = page.data;
      renderHeatmap();
    } catch (err) {
      if (state.stitchReport === report && report.maps[field.value] === m) {
        field.value = '';
        showBanner(err.message, 'warn');
      }
    } finally { m.loading = false; }
  }

  function showStitchReport(report, plan) {
    const d = resolveDeps();
    plan = normalizeStitchPlanForUi(plan);
    const field = $('stitchField');
    if (report && report !== d.state.stitchReport) {
      const previous = field.value;
      field.replaceChildren(new Option('常规物理场',''));
      report.maps.forEach((m,i)=>field.add(new Option(
        (m.kind==='return_distance_mm'?'回流路径距离':'铺铜缝合覆盖')+' · '+m.net+' / '+m.layer, i)));
      if (report.maps.length) {
        field.value = report.maps[previous] ? previous : '0';
        d.AppStore.patchCanvas({ activeLayer: report.maps[field.value].layer });
      }
    }
    d.AppStore.patchAnalysis({ stitchReport: report, stitchPlan: plan });
    const info = report ? [stitchSummary(report), ...(report.coverage_scope === 'return' ? [] : ['地缝合半径 '+fmtNum(report.ground_mm,2)+' mm']),
      '紫纹无回流，灰纹不可缝合，粉环超距，叉号阻塞'] : [];
    if (plan) {
      const counts = Object.entries({pad:'扇出',power:'电源',return:'回流',ground:'地'})
        .filter(([key])=>key in plan.steps).map(([key,name])=>name+' '+plan.steps[key]);
      info.push('新增 '+plan.patch_count+' 孔（'+counts.join('、')+'），阻塞 '+plan.blocked.length+' 处');
      if ('power' in plan.steps && plan.power_nets) {
        info.push('电源范围 '+plan.power_nets.length+' 个网络'+(plan.hotspots?'（含热点加密）':''));
      }
      if (plan.physics) info.push('预计 '+stitchPhysicsSummary(plan));
    }
    if (report?.warnings?.length || plan?.warnings?.length) info.push('板框与铺铜不相交，请核对板框');
    $('stitchStatus').textContent = info.join(' · ');
    renderLayerTabs();
    renderHeatmap();
    loadStitchMap();
  }

  async function runStitchPreview(action) {
    if (state.stitchRun || state.txRunning) return;
    if (!state.boardToken || state.boardDirty) return showBanner('请先同步当前 PCB。','warn');
    const steps = [.../** @type {NodeListOf<HTMLInputElement>} */ (document.querySelectorAll('[data-stitch-step]:checked'))].map(el=>el.dataset.stitchStep);
    if (action === 'plan' && !steps.length) return showBanner('请至少选择一个步骤。','warn');
    const req = stitchRequest();
    const plan = state.stitchPlan;
    const version = state.stitchVersion;
    const labels = {coverage:'检查缝合覆盖', plan:'规划选中步骤', evaluate:'评估当前方案'};
    if (action === 'coverage') Object.assign(req, {include_fields:true, lazy_maps:true,
      coverage_scope:$('stitchCoverageScope').value});
    if (action === 'plan') Object.assign(req, {steps, with_physics:false,
      use_hotspots:steps.includes('power') && $('stitchHotspots').checked,
      power_scope:$('stitchPowerScope').value});
    if (action === 'evaluate') {
      if (!plan?.preview_id || plan.board_token !== state.boardToken) return;
      req.preview_id = plan.preview_id;
    }
    const guard = await PerformanceGuard.confirmBeforeSolve({
      taskLabel:labels[action], dxMm:req.pixel_mm || undefined, triggerSource:'manual',
      onResume:()=>runStitchPreview(action),
    });
    if (!guard.allowed || state.stitchRun || state.txRunning || version !== state.stitchVersion ||
        req.board_token !== state.boardToken || state.boardDirty) return;
    const d = resolveDeps();
    const run = {controller:new AbortController(), action};
    const startPatch = { stitchRun: run };
    if (action === 'plan') startPatch.stitchPlan = null;
    d.AppStore.patchAnalysis(startPatch);
    const current = ()=>run === state.stitchRun && version === state.stitchVersion &&
      req.board_token === state.boardToken && !state.boardDirty;
    const endPerfTask = PerformanceGuard.beginPerfTask(guard);
    const bar = $('stitchProgress');
    if (action === 'plan') {
      scheduleHeatmapRender();
    }
    d.syncStitchActions();
    const cancel = ()=>run.controller.abort();
    const progress = p=>{
      if (!current()) return;
      const queued = p.state === 'queued';
      ProgressiveRunner.paint(bar,p,{onCancel:cancel,
        label:queued ? labels[action]+' · 排队中' : p.current_label_zh || '正在'+labels[action]+'…',
        count:'已用 '+Math.floor((p.elapsed_ms || 0)/1000)+' 秒', indeterminate:queued});
    };
    try {
      $('stitchStatus').textContent = '';
      progress({state:'queued'});
      if (action !== 'evaluate') EpTelemetry.track('extension.stitch_'+action,{steps_count:steps.length});
      const data = await ProgressiveRunner.run({endpoint:'/api/v1/stitch/'+action,
        payload:req,guard,signal:run.controller.signal,onProgress:progress,timeoutMs:180000});
      if (!current() || run.controller.signal.aborted) return;
      if (data.board_token !== state.boardToken) throw new Error('板卡已更改，请重新同步。');
      if (action === 'evaluate') showStitchReport(state.stitchReport,{...plan,physics:data.physics});
      else if (action === 'plan') showStitchReport(state.stitchReport,data);
      else showStitchReport(data,state.stitchPlan);
    } catch(err) {
      if (current()) $('stitchStatus').textContent = err.cancelled || run.controller.signal.aborted
        ? '已取消'+labels[action]+'，未写入 PCB。' : err.message;
    } finally {
      endPerfTask();
      if (state.stitchRun === run) {
        d.AppStore.patchAnalysis({ stitchRun: null });
        ProgressiveRunner.paint(bar,null);
        d.syncStitchActions();
      }
    }
  }

  function nativeStitchPatchImpl(p) {
    const v = p.params;
    return {kind:p.kind,patch_id:p.patch_id,net:p.net,x_mil:v.x_mm*MIL_PER_MM,
      y_mil:v.y_mm*MIL_PER_MM,hole_mil:v.drill_mm*MIL_PER_MM,diameter_mil:v.pad_mm*MIL_PER_MM,
      layer_id:v.stub_layer_id || resolveLayerId({layer:(v.stub_layer||'').replace(/ /g,'')}),
      stub_width_mil:v.stub_width_mm*MIL_PER_MM,
      stub_points_mil:v.stub_points_mm?.map(pt=>pt.map(x=>x*MIL_PER_MM))};
  }

  async function applyStitchPlan() {
    const d = resolveDeps();
    const plan=state.stitchPlan, identity=state.loadedBoardIdentity;
    if (!plan?.patch_count || !identity || state.stitchRun || state.txRunning || !canLocateBoardInEda()) return;
    const token = state.boardToken;
    const current = ()=>plan===state.stitchPlan && token===state.boardToken && plan.board_token===token;
    if (!current() || state.boardDirty) return showBanner('PCB 已变更，请同步后重新规划。','warn');
    EpTelemetry.track('extension.stitch_apply',{patches_count:plan.patch_count});
    const net = state.analysis?.summary?.net || $('railSelect').value;
    const elec = resolveActiveElectricalInputs(net);
    const snap = {boardToken:token,identity,net,summary:state.analysis?.summary,
      voltageV:elec.voltageV,currentA:elec.currentA,analysisMode:elec.analysisMode,
      dxMm:elec.dxMm,coupled:$('chkCoupled').checked,
      includeLoopGnd:$('chkLoopGnd').checked,roiZoom:$('chkRoiZoom').checked,
      roiBcMode:($('selRoiBcMode') && $('selRoiBcMode').value) || 'schur',
      calibrateVias:Boolean($('chkCalibrateVias') && $('chkCalibrateVias').checked),
      overrides:net ? getActiveBoundaryOverrides(net) : {}};
    d.AppStore.patchAnalysis({ txRunning: true });
    setControlsLocked(true);
    /** @type {NodeListOf<HTMLInputElement|HTMLButtonElement|HTMLSelectElement>} */ ($('stitchDrawer').querySelectorAll('input,button:not(.phy-drawer-collapse),select')).forEach(b=>b.disabled=true);
    const status = $('stitchStatus');
    let committed = false;
    let write;
    try {
      write = await beginCanvasWrite(current);
      await write.assertCurrent();
      status.textContent = '正在重铺铜并检查新增违例…';
      const result = write.readResult(await write.task.handlers['/bridge/eprjphys/apply-patches']({
        patches:plan.patches.map(d.nativeStitchPatch),pruneOnDrcError:true}));
      await write.assertCurrent();
      if (!isConfirmedPatchResult(result)) {
        if (!result?.rolledBack || result.committed) {
          markCanvasDirty();
          throw new Error('未确认撤销，请检查画布并重新同步。');
        }
        throw new Error(result.error || (result.rolledBack ? '已撤销本批修改。' : '写入失败。'));
      }
      committed = true;
      d.AppStore.patchAnalysis({ stitchPlan: null });
      markCanvasDirty();
      const applied = (result.results || []).filter(r=>r.status==='applied').map(r=>plan.patches[r.index]);
      status.textContent = '已写入，正在重读 PCB…';
      if (net && snap.summary) {
        if (!await d.runPostPatchAutoRecheck(snap,applied)) throw new Error('请重新同步 PCB。');
      } else {
        const revision = state.canvasRevision;
        const readVersion = (state.boardReadVersion || 0) + 1;
        d.AppStore.patchBoard({ boardReadVersion: readVersion });
        const file = await eda.sys_FileManager.getDocumentFile('stitch',undefined,'epro2');
        if (!file) throw new Error('未读取到修改后的 PCB。');
        const bytes = await exportedFileBytes(file);
        const signature = await canvasSignature(bytes);
        const base64 = await fileOrBlobToBase64(bytes);
        if (revision !== state.canvasRevision || readVersion !== state.boardReadVersion ||
            !await inspectBoardBase64(file.name || 'stitch.epro2',base64,
              {identity,signature,readVersion,forceRefresh:true,silent:true})) {
          throw new Error('PCB 已变化，请重新同步。');
        }
      }
      d.invalidateStitchPreview('已写入 PCB。');
      const comparison = state.comparisonResult;
      const checked = comparison?.before_board_token===token &&
        comparison?.after_board_token===state.boardToken;
      const beforeDrop = checked ? comparison.before?.max_drop_mv : null;
      const afterDrop = checked ? comparison.after?.max_drop_mv : null;
      status.textContent = '已提交 '+result.appliedCount+' 孔，剔除 '+result.prunedCount+
        ' 孔，新增违例 0。可按需重新检查覆盖。'+
        (beforeDrop==null || afterDrop==null ? '' :
          ' · '+net+' 压降 '+fmtNum(beforeDrop,3)+' → '+fmtNum(afterDrop,3)+' mV');
    } catch(err) {
      if (state.boardToken === token && !committed) markCanvasDirty();
      status.textContent = (committed?'已写入，复检未完成。':'未确认提交。')+err.message;
    } finally {
      try { write?.release(); } finally { d.AppStore.patchAnalysis({ txRunning: false }); }
      setControlsLocked(false);
      /** @type {NodeListOf<HTMLInputElement|HTMLButtonElement|HTMLSelectElement>} */ ($('stitchDrawer').querySelectorAll('input,button:not(.phy-drawer-collapse),select')).forEach(b=>b.disabled=false);
      d.syncStitchActions();
    }
  }

  function bindStitchDrawer() {
    const d = resolveDeps();
    d.AppStore.patchAnalysis({ stitchVersion: 0 });
    $('btnStitchToggle').onclick = ()=>toggleStitchDrawer(!$('stitchDrawer').classList.contains('show'));
    $('rightBody').addEventListener('click',ev=>{
      if (ev.target instanceof Element && ev.target.closest('#btnPatchStitch')) toggleStitchDrawer(true);
    });
    $('btnStitchAll').onclick=()=>{
      /** @type {NodeListOf<HTMLInputElement>} */ (document.querySelectorAll('[data-stitch-step]')).forEach(c=>c.checked=true);
      d.invalidateStitchPreview('已全选，点击「规划选中步骤」。','plan');
    };
    $('btnStitchScan').onclick=()=>runStitchPreview('coverage');
    $('btnStitchPlan').onclick=()=>runStitchPreview('plan');
    $('btnStitchEvaluate').onclick=()=>runStitchPreview('evaluate');
    $('btnStitchApply').onclick=applyStitchPlan;
    d.syncStitchActions();
    const onStitchParamChange = (ev) => {
      if (ev.target.id === 'stitchField') return;
      if (ev.target.tagName !== 'INPUT' && ev.target.tagName !== 'SELECT') return;
      if (ev.target.id === 'stitchMHz' || ev.target.id === 'stitchRiseNs') {
        ev.target.dataset.edited = ev.target.value ? 'true' : '';
      }
      if (ev.target.id === 'stitchCoverageScope') {
        d.invalidateStitchPreview('覆盖范围已更改，请重新检查覆盖。','coverage');
        return;
      }
      const planOnly = ev.target.hasAttribute('data-stitch-step') ||
        ['stitchPowerScope','stitchHotspots'].includes(ev.target.id);
      d.invalidateStitchPreview('参数已更改，请重新规划。',planOnly?'plan':'all');
    };
    $('stitchDrawer').addEventListener('input', onStitchParamChange);
    $('stitchDrawer').addEventListener('change', onStitchParamChange);
    $('stitchField').onchange=()=>{
      EpTelemetry.track('extension.stitch_layer',{});
      const m=state.stitchReport?.maps[$('stitchField').value];
      if (m) resolveDeps().AppStore.patchCanvas({ activeLayer: m.layer });
      loadStitchMap();
      renderLayerTabs();
      renderHeatmap();
    };
  }

    return {
      resolveDeps, resetDeps,
      extractDrcInfo, countNewlyIntroducedDrcErrors, formatStitchBlockReason,
      resolveWhatIfLocalBenefit, formatWhatIfModelScopeText, syncPatchComparisonUi,
      getSelectedCandidatePatches: getSelectedCandidatePatchesImpl,
      formatLinePatchSpec: formatLinePatchSpecImpl,
      buildNativeApplyPatchPayload, resolveActiveElectricalInputs, normalizeJointCatalogPayload,
      handleWhatIfPrecheck, handleDcViaStudyPreview, handleJointSynthesisPreview,
      handleWriteJointMlccToIntent,
      runPostPatchAutoRecheck: runPostPatchAutoRecheckImpl,
      handleExportComparisonHtml, updateRailsTabBadge, switchRightTab, toggleStitchDrawer,
      syncStitchActions: syncStitchActionsImpl,
      invalidateStitchPreview: invalidateStitchPreviewImpl,
      markStitchStale, loadStitchMap,
      nativeStitchPatch: nativeStitchPatchImpl,
      applyStitchPlan, bindStitchDrawer,
      computeStitchFreqHint: computeStitchFreqHintImpl,
      updateStitchAutoHint, stitchPhysicsSummary,
    };
  })();

  var {
    extractDrcInfo, countNewlyIntroducedDrcErrors, formatStitchBlockReason,
    resolveWhatIfLocalBenefit, formatWhatIfModelScopeText, syncPatchComparisonUi,
    getSelectedCandidatePatches, formatLinePatchSpec, buildNativeApplyPatchPayload,
    resolveActiveElectricalInputs, normalizeJointCatalogPayload, handleWhatIfPrecheck,
    handleDcViaStudyPreview, handleJointSynthesisPreview, handleWriteJointMlccToIntent,
    runPostPatchAutoRecheck, handleExportComparisonHtml, updateRailsTabBadge, switchRightTab,
    toggleStitchDrawer, syncStitchActions, invalidateStitchPreview, markStitchStale,
    loadStitchMap, nativeStitchPatch, applyStitchPlan, bindStitchDrawer,
    computeStitchFreqHint, updateStitchAutoHint, stitchPhysicsSummary,
  } = PhysicsPatching;
