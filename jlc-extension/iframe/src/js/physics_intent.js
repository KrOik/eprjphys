  // ===== Phase 2: Visual Boundary Condition Editor & power-intent.yaml =====
  const ROLE_NICE_CURRENT_STEPS = [0.02, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.5, 0.8, 1, 1.5, 2, 3, 5, 8, 10, 15, 20, 30, 50];

  function snapNiceRoleCurrent(val, minVal = 0.02) {
    const target = Math.max(minVal, Number(val) || minVal);
    for (const step of ROLE_NICE_CURRENT_STEPS) {
      if (step >= target - 1e-9) return step;
    }
    return Number(target.toPrecision(3));
  }

  function fmtRoleNum(val) {
    const num = Number(val);
    if (!Number.isFinite(num) || num <= 0) return '';
    return String(Number(num.toPrecision(4)));
  }

  function findPcbComponentMeta(ref) {
    const list = state.pcbScene && Array.isArray(state.pcbScene.components) ? state.pcbScene.components : [];
    return list.find((c) => c && (c.refdes === ref || c.ref === ref)) || null;
  }

  function estimateClientSinkDefaults(ref, net, vRail) {
    const meta = findPcbComponentMeta(ref) || {};
    const desc = [ref, meta.model, meta.part_name, meta.value, meta.package, meta.footprint_name, meta.footprint, meta.description]
      .filter(Boolean).join(' ');
    const upperNet = String(net || '').toUpperCase();
    if (/WS281\d|SK6812|APA102|XL-1010RGB|XL-1615RGB/i.test(desc)) {
      return { cur: 0.015, lim: 0.06, source: 'heuristic_default', basis: 'RGB 灯珠典型电流 15 mA（上限 60 mA）' };
    }
    if (/^LED\d/i.test(ref) || /(?<![A-Z])LED[-_ ]?(?:SMD|TH|0[2468]0[1235]|1206)|发光二极管|指示灯/i.test(desc)) {
      return { cur: 0.005, lim: 0.02, source: 'heuristic_default', basis: '指示灯默认电流 5 mA（上限 20 mA）' };
    }
    if (/^(?:BZ|BUZ|BUZZER|LS|SPK)\d/i.test(ref) || /BUZZER|蜂鸣器|扬声器/i.test(desc)) {
      return { cur: 0.03, lim: 0.06, source: 'heuristic_default', basis: '蜂鸣器默认电流 30 mA（上限 60 mA）' };
    }
    if (/^(?:RLY|RELAY)\d/i.test(ref) || /RELAY|继电器/i.test(desc)) {
      return { cur: 0.04, lim: 0.08, source: 'heuristic_default', basis: '继电器线圈默认电流 40 mA（上限 80 mA）' };
    }
    if (/^(?:OC|OPT)\d/i.test(ref) || /PC817|EL817|TLP\d{3,4}|光耦/i.test(desc)) {
      return { cur: 0.005, lim: 0.02, source: 'heuristic_default', basis: '光耦支路默认电流 5 mA（上限 20 mA）' };
    }
    if (/^(?:OLED|LCD|TFT|DISP)\d/i.test(ref) || /OLED|TFT|显示屏/i.test(desc)) {
      return { cur: 0.04, lim: 0.15, source: 'heuristic_default', basis: '显示模块默认电流 40 mA（上限 150 mA）' };
    }
    if (/^(?:OSC|Y|X)\d/i.test(ref)) {
      return { cur: 0.008, lim: 0.02, source: 'heuristic_default', basis: '有源晶振默认电流 8 mA（上限 20 mA）' };
    }
    if (/^(?:Q|M|VT)\d/i.test(ref)) {
      return { cur: 0.02, lim: 0.1, source: 'heuristic_default', basis: '晶体管/开关支路默认电流 20 mA（上限 100 mA）' };
    }
    if (/^(?:J|H|HDR|CN|CON|P|FPC|USB)\d/i.test(ref)) {
      if (upperNet.endsWith('VBAT')) {
        return { cur: 0.001, lim: 0.02, source: 'heuristic_default', basis: '备份电池接口默认电流 1 mA' };
      }
      return { cur: 0.05, lim: 0.5, source: 'heuristic_default', basis: '外接接口默认电流 50 mA（上限 500 mA）' };
    }
    if (/^R\d/i.test(ref)) {
      return { cur: 0.005, lim: 0.02, source: 'heuristic_default', basis: '电阻负载支路默认电流 5 mA（上限 20 mA）' };
    }
    if (/^(?:U|IC)\d/i.test(ref)) {
      if (upperNet.endsWith('VBAT')) {
        return { cur: 0.000002, lim: 0.005, source: 'heuristic_default', basis: '备份域待机电流 2 µA' };
      }
      const v = Number(vRail) || 3.3;
      return v < 1.5
        ? { cur: 0.15, lim: 0.5, source: 'heuristic_default', basis: '低压核心 IC 默认电流 150 mA' }
        : { cur: 0.035, lim: 0.15, source: 'heuristic_default', basis: 'IC 负载默认工作电流 35 mA（上限 150 mA）' };
    }
    return { cur: 0.01, lim: 0.05, source: 'heuristic_default', basis: '负载支路默认电流 10 mA（上限 50 mA）' };
  }

  function estimateClientSourceDefaults(ref, net, totalSinkA) {
    const meta = findPcbComponentMeta(ref) || {};
    const fp = String(meta.package || meta.footprint_name || meta.footprint || '');
    const desc = [ref, meta.model, meta.part_name, meta.value, fp, meta.description].filter(Boolean).join(' ');
    const upperNet = String(net || '').toUpperCase();
    if (/^USB\d/i.test(ref) || /USB/i.test(desc) || upperNet.includes('VBUS')) {
      if (/TYPE[-_ ]?C|USB[-_ ]?C\b|USBC/i.test(desc)) {
        return { rating: 1.5, label: 'USB Type-C 供电入口', source: 'interface_profile', basis: 'USB Type-C 默认供电预算 1.5 A' };
      }
      return { rating: 0.5, label: 'USB 供电入口', source: 'interface_profile', basis: 'USB 2.0 VBUS 默认供电预算 0.5 A' };
    }
    if (/XT90/i.test(desc)) return { rating: 45, label: '大电流电源接口', source: 'interface_profile', basis: 'XT90 额定供电预算 45 A' };
    if (/XT60/i.test(desc)) return { rating: 30, label: '大电流电源接口', source: 'interface_profile', basis: 'XT60 额定供电预算 30 A' };
    if (/XT30/i.test(desc)) return { rating: 15, label: '大电流电源接口', source: 'interface_profile', basis: 'XT30 额定供电预算 15 A' };
    if (/^(?:DC|PWR)\d/i.test(ref) || /DC[-_ ]?(?:JACK|005|044)|BARREL|KF301|电源插座/i.test(desc)) {
      return { rating: snapNiceRoleCurrent(Math.max(2.0, totalSinkA * 1.5)), label: '外部直流电源接口', source: 'interface_profile', basis: 'DC 电源接口默认供电预算' };
    }
    if (upperNet.endsWith('VBAT') && totalSinkA <= 0.01) {
      return { rating: 0.05, label: '备份电池供电口', source: 'heuristic_default', basis: '备份电池轨默认预算 50 mA' };
    }
    if (/^(?:BAT|BT)\d/i.test(ref)) {
      return { rating: snapNiceRoleCurrent(Math.max(1.0, totalSinkA * 1.5)), label: '电池供电入口', source: 'interface_profile', basis: '电池供电入口默认预算' };
    }
    if (/^(?:J|CN|CON|P|H|HDR|FPC)\d/i.test(ref)) {
      return { rating: snapNiceRoleCurrent(Math.max(1.0, totalSinkA * 1.5)), label: '外部连接器供电端', source: 'heuristic_default', basis: '外部连接器默认供电预算' };
    }
    if (/SOT[-_ ]?223/i.test(fp)) {
      return { rating: 1.0, label: '线性稳压器 (SOT-223)', source: 'package_template', basis: 'SOT-223 稳压器默认预算 1.0 A' };
    }
    if (/SOT[-_ ]?89/i.test(fp)) {
      return { rating: 0.5, label: '线性稳压器 (SOT-89)', source: 'package_template', basis: 'SOT-89 稳压器默认预算 0.5 A' };
    }
    if (/^(?:Q|M|VT)\d/i.test(ref)) {
      return { rating: snapNiceRoleCurrent(Math.max(1.0, totalSinkA * 1.5)), label: '电源开关管', source: 'package_template', basis: '分立功率开关管默认供电预算' };
    }
    if (/^(?:L|FB)\d/i.test(ref)) {
      return { rating: snapNiceRoleCurrent(Math.max(1.0, totalSinkA * 1.5)), label: '滤波电感/磁珠供电端', source: 'package_template', basis: '电感/磁珠支路默认供电预算' };
    }
    if (/^LDO\d/i.test(ref) || /LDO|1117|ME621|XC620|AP2112|RT9013/i.test(desc)) {
      return { rating: snapNiceRoleCurrent(Math.max(0.5, totalSinkA * 1.25)), label: 'LDO 稳压输出', source: 'package_template', basis: 'LDO 稳压器默认供电预算' };
    }
    return { rating: snapNiceRoleCurrent(Math.max(1.0, totalSinkA * 1.5)), label: '板载电源芯片', source: 'heuristic_default', basis: '根据电源轨拓扑自动估算供电预算' };
  }

  /**
   * @typedef {{ supplyEdit?: string, _autoEstimatedSupply?: boolean, _clearedSupply?: boolean,
   *   _serverEstSupplyA?: number, _serverSupplySource?: string, _serverSupplyBasis?: string,
   *   _supplyProv?: {source: string, basis: string} }} RailSupplyMetadata
   */
  function hydrateRailRoleDefaults(net, comps, railHint) {
    if (!Array.isArray(comps) || !net) return comps;
    const rail = railHint || state.intentData?.rails?.find((r) => r && r.net === net) || state.rails.find((r) => r && r.net === net) || {};
    const inf = state.intentData?.analysis?.inference || {};
    const roleDefaults = inf.role_defaults?.[net] || rail.role_defaults || {};
    const loadFlowForNet = inf.load_flow_a?.[net] || {};
    const regs = Array.isArray(state.intentData?.regulators) ? state.intentData.regulators : [];
    const regForNet = regs.find((rg) => rg && rg.output_net === net);
    const vRail = Number(rail.nominal_voltage_v) > 0 ? Number(rail.nominal_voltage_v) : 3.3;

    // 1. Fill sink currents & branch limits
    let totalSinkA = 0;
    const sinkList = [];
    for (const c of comps) {
      if (!c || !c.refdes) continue;
      if (c.role !== 'sink') continue;
      sinkList.push(c);

      const explicitCurr = rail.sink_currents && rail.sink_currents[c.refdes] != null && Number(rail.sink_currents[c.refdes]) > 0
        ? Number(rail.sink_currents[c.refdes])
        : null;
      const flowCurr = Number(loadFlowForNet[c.refdes]);
      const defCurr = Number(c.estimated_current_a ?? roleDefaults.load_currents_a?.[c.refdes]);
      const fallback = estimateClientSinkDefaults(c.refdes, net, vRail);

      if ((c.current_a === '' || c.current_a == null || c._autoEstimatedCurrent) && !c._clearedCurrent) {
        if (explicitCurr != null && !c._autoEstimatedCurrent) {
          c.current_a = fmtRoleNum(explicitCurr);
          c._autoEstimatedCurrent = false;
        } else {
          const bestCurr = (Number.isFinite(flowCurr) && flowCurr > 0)
            ? flowCurr
            : ((Number.isFinite(defCurr) && defCurr > 0) ? defCurr : fallback.cur);
          c.current_a = fmtRoleNum(bestCurr);
          c._autoEstimatedCurrent = true;
          c._currentSource = (Number.isFinite(flowCurr) && flowCurr > 0)
            ? (roleDefaults.load_sources?.[c.refdes] || 'power_tree_derived')
            : (c.current_source || roleDefaults.load_sources?.[c.refdes] || fallback.source);
          c._currentBasis = c.current_basis || roleDefaults.load_bases?.[c.refdes] || fallback.basis;
        }
      }
      const curNum = parseFloat(c.current_a);
      if (Number.isFinite(curNum) && curNum > 0) totalSinkA += curNum;

      const explicitLim = rail.load_limits_a && rail.load_limits_a[c.refdes] != null && Number(rail.load_limits_a[c.refdes]) > 0
        ? Number(rail.load_limits_a[c.refdes])
        : (c.limit_a != null && Number(c.limit_a) > 0 ? Number(c.limit_a) : null);
      const defLim = Number(c.estimated_limit_a ?? roleDefaults.load_limits_a?.[c.refdes]);
      if ((c.limitEdit === undefined || (c.limitEdit === '' && c._autoEstimatedLimit) || c._autoEstimatedLimit) && !c._clearedLimit) {
        if (explicitLim != null) {
          c.limitEdit = fmtRoleNum(explicitLim);
          c._autoEstimatedLimit = false;
        } else {
          const baseCur = Number.isFinite(curNum) && curNum > 0 ? curNum : fallback.cur;
          const bestLim = (Number.isFinite(defLim) && defLim > 0)
            ? Math.max(defLim, Number(baseCur.toPrecision(4)))
            : Math.max(fallback.lim, snapNiceRoleCurrent(baseCur * 2));
          c.limitEdit = fmtRoleNum(bestLim);
          c._autoEstimatedLimit = true;
        }
      }
    }

    // 2. Fill relative weights across active sinks so weight is never blank
    const posCurrs = sinkList
      .map((c) => parseFloat(c.current_a))
      .filter((v) => Number.isFinite(v) && v > 0);
    const allEqual = sinkList.length <= 1 || posCurrs.length === 0 || (Math.max(...posCurrs) <= Math.min(...posCurrs) * 1.02);
    const minI = posCurrs.length ? Math.min(...posCurrs) : 1;
    const maxI = posCurrs.length ? Math.max(...posCurrs) : 1;
    const sumI = posCurrs.reduce((a, b) => a + b, 0) || 1;
    for (const c of sinkList) {
      const explicitWt = rail.sink_weights && rail.sink_weights[c.refdes] != null && Number(rail.sink_weights[c.refdes]) > 0
        ? Number(rail.sink_weights[c.refdes])
        : null;
      if ((c.weight === '' || c.weight == null || c._autoEstimatedWeight) && !c._clearedWeight) {
        if (explicitWt != null && !c._autoEstimatedWeight) {
          c.weight = fmtRoleNum(explicitWt);
          c._autoEstimatedWeight = false;
        } else {
          const defWt = Number(c.estimated_weight ?? roleDefaults.sink_weights?.[c.refdes]);
          let wtVal = 1;
          if (!allEqual) {
            const cur = parseFloat(c.current_a);
            if (Number.isFinite(cur) && cur > 0) {
              wtVal = (maxI / minI <= 50) ? Number((cur / minI).toPrecision(3)) : Number((cur / sumI).toPrecision(3));
            } else if (Number.isFinite(defWt) && defWt > 0) {
              wtVal = defWt;
            }
          }
          c.weight = String(wtVal);
          c._autoEstimatedWeight = true;
        }
      }
    }

    // 3. Fill source component metadata & rail-wide supply budget
    let bestClientSource = null;
    for (const c of comps) {
      if (!c || c.role !== 'source') continue;
      const sMeta = roleDefaults.source_roles?.[c.refdes];
      const clientSrc = estimateClientSourceDefaults(c.refdes, net, totalSinkA);
      c._sourceLabelZh = c.source_label_zh || sMeta?.label_zh || (regForNet && regForNet.refdes === c.refdes
        ? ({ source: '外部供电入口', ldo: 'LDO 稳压输出', switcher: '开关稳压输出', isolated: '隔离电源输出' }[regForNet.kind] || '稳压输出')
        : clientSrc.label);
      const sRating = Number(c.source_rating_a ?? sMeta?.rating_a ?? (regForNet && regForNet.refdes === c.refdes ? regForNet.iout_max_a : null) ?? clientSrc.rating);
      c._sourceRatingA = Number.isFinite(sRating) && sRating > 0 ? sRating : null;
      c._sourceProv = c.source_provenance || (sMeta ? { source: sMeta.source, basis: sMeta.basis } : { source: clientSrc.source, basis: clientSrc.basis });
      if (!bestClientSource || (c._sourceRatingA && (!bestClientSource.rating || c._sourceProv?.source === 'datasheet_catalog'))) {
        bestClientSource = { rating: c._sourceRatingA || clientSrc.rating, source: c._sourceProv?.source || clientSrc.source, basis: c._sourceProv?.basis || clientSrc.basis };
      }
    }

    const explicitSupply = Number(rail.supply_limit_a ?? inf.supply_limit_a?.[net] ?? regForNet?.iout_max_a);
    const supply = /** @type {RailSupplyMetadata & unknown[]} */ (comps);
    const estSupply = Number(supply._serverEstSupplyA ?? roleDefaults.supply_limit_a ?? bestClientSource?.rating ?? snapNiceRoleCurrent(Math.max(1.0, totalSinkA * 1.5)));
    if ((supply.supplyEdit === undefined || supply._autoEstimatedSupply) && !supply._clearedSupply) {
      if (Number.isFinite(explicitSupply) && explicitSupply > 0) {
        supply.supplyEdit = fmtRoleNum(explicitSupply);
        supply._autoEstimatedSupply = rail.confirmed !== true;
        supply._supplyProv = regForNet?.field_provenance?.iout_max_a ||
          rail?.field_provenance?.supply_limit_a ||
          rail?.current_provenance ||
          inf.current_provenance?.[net] ||
          { source: 'datasheet_catalog', basis: '稳压器额定输出上限' };
      } else if (Number.isFinite(estSupply) && estSupply > 0) {
        supply.supplyEdit = fmtRoleNum(estSupply);
        supply._autoEstimatedSupply = true;
        supply._supplyProv = {
          source: supply._serverSupplySource || roleDefaults.supply_source || bestClientSource?.source || 'heuristic_default',
          basis: supply._serverSupplyBasis || roleDefaults.supply_basis || bestClientSource?.basis || '自动识别供电预算',
        };
      }
    }
    return comps;
  }

  function seedRailRolesFromRails(rails) {
    const map = {};
    for (const r of (rails || [])) {
      if (!r || !r.net) continue;
      const srcs = Array.isArray(r.source_refs) ? r.source_refs : [];
      const snks = Array.isArray(r.sink_refs)
        ? r.sink_refs
        : (Array.isArray(r.load_refs) ? r.load_refs : []);
      const caps = Array.isArray(r.decoupling_cap_refs) ? r.decoupling_cap_refs : [];
      const sinkCurr = (r.sink_currents && typeof r.sink_currents === 'object') ? r.sink_currents : {};
      const sinkW = (r.sink_weights && typeof r.sink_weights === 'object') ? r.sink_weights : {};
      const loadLim = (r.load_limits_a && typeof r.load_limits_a === 'object') ? r.load_limits_a : {};
      const seen = new Set();
      const comps = [];
      for (const ref of srcs) {
        if (!ref || seen.has(ref)) continue;
        seen.add(ref);
        comps.push({ refdes: ref, role: 'source', pad_count: 1, current_a: '', weight: '' });
      }
      for (const ref of snks) {
        if (!ref || seen.has(ref)) continue;
        seen.add(ref);
        const hasCurr = sinkCurr[ref] != null && Number(sinkCurr[ref]) > 0;
        const hasWt = sinkW[ref] != null && Number(sinkW[ref]) > 0;
        const hasLim = loadLim[ref] != null && Number(loadLim[ref]) > 0;
        comps.push({
          refdes: ref,
          role: 'sink',
          pad_count: 1,
          current_a: hasCurr ? String(sinkCurr[ref]) : '',
          _autoEstimatedCurrent: !hasCurr,
          limitEdit: hasLim ? String(loadLim[ref]) : undefined,
          _autoEstimatedLimit: !hasLim,
          weight: hasWt ? String(sinkW[ref]) : '',
          _autoEstimatedWeight: !hasWt,
        });
      }
      for (const ref of caps) {
        if (!ref || seen.has(ref)) continue;
        seen.add(ref);
        comps.push({ refdes: ref, role: 'ignore', pad_count: 1, current_a: '', weight: '' });
      }
      hydrateRailRoleDefaults(r.net, comps, r);
      map[r.net] = comps;
    }
    return map;
  }

  // A draft can legitimately have BOTH dissipation_w and estimated_dissipation_w.
  // The presence of a number does not turn a catalog or power-tree estimate into user input.
  function devicePowerOrigin(d) {
    const asPower = v => v != null && String(v).trim() && Number.isFinite(Number(v)) && Number(v) >= 0
      ? Number(v) : null;
    const explicit = asPower(d?.dissipation_w);
    const estimate = asPower(d?.estimated_dissipation_w);
    const field = d?.field_provenance?.dissipation_w || d?.field_provenance?.estimated_dissipation_w;
    const src = String(d?.power_source || field?.source || '').trim().toLowerCase();
    const edited = explicit != null && estimate != null &&
      Math.abs(explicit - estimate) > Math.max(1e-9, 1e-6 * Math.max(explicit, estimate));
    const measured = explicit != null && src === 'measured';
    const manual = explicit != null && !measured && (['user', 'user_manual', 'manual'].includes(src) ||
      edited || (!src && estimate == null && !d?._autoEstimatedPower));
    const estimated = !manual && !measured && (explicit != null || estimate != null);
    const source = measured ? 'measured' : manual ? 'user_manual' : estimated ? (src || 'power_tree_derived') : '';
    // Older versions wrote confirmed=true for every automatic row. Explicit
    // acceptance stores only the selected wattage, its origin and calculation basis.
    const selectedPoint = estimated && explicit != null && d?.confirmed === true && estimate == null;
    return { explicit, estimate, source, estimated, selectedPoint, edited };
  }

  function clearBoardPowerIntent() {
    AppStore.patchIntent({
      intentData: null,
      intentPath: '',
      intentSource: 'draft',
      intentDirty: false,
      railRolesByNet: {},
      devicePowers: [],
    });
    const pathInput = $('intentPathInput');
    if (pathInput) pathInput.value = '';
  }

  function applyIntentResponseToState(resp, targetNet) {
    if (!resp || typeof resp !== 'object') return;
    AppStore.patchIntent({ intentSource: resp.source || 'draft' }, { silent: true });
    if (typeof resp.intent_path === 'string' && resp.intent_path) {
      AppStore.patchIntent({ intentPath: resp.intent_path }, { silent: true });
      const pathEl = $('intentPathInput');
      if (pathEl && !pathEl.value.trim()) {
        pathEl.value = resp.intent_path;
      }
    }
    if (resp.intent && typeof resp.intent === 'object') {
      const intentPatch = { intentData: resp.intent };
      if (Array.isArray(resp.intent.rails)) {
        const fromIntent = seedRailRolesFromRails(resp.intent.rails);
        const nextRoles = Object.assign({}, state.railRolesByNet);
        let rolesChanged = false;
        for (const [n, comps] of Object.entries(fromIntent)) {
          if (comps.length > 0) {
            nextRoles[n] = comps;
            rolesChanged = true;
          }
        }
        if (rolesChanged) intentPatch.railRolesByNet = nextRoles;
      }
      if (Array.isArray(resp.intent.devices)) {
        intentPatch.devicePowers = resp.intent.devices.map((d) => {
          const numOrNull = (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null);
          const fp = Array.isArray(d.footprint_size_mm) && d.footprint_size_mm.length >= 2
            ? [Number(d.footprint_size_mm[0]), Number(d.footprint_size_mm[1])]
            : null;
          const { explicit, estimate, source, estimated, selectedPoint, edited } = devicePowerOrigin(d);
          return Object.assign({}, d, {
            refdes: String(d.refdes || ''),
            dissipation_w: String(explicit ?? estimate ?? ''),
            estimated_dissipation_w: estimate,
            power_source: source,
            power_confidence: edited ? '' : d.power_confidence || '',
            power_basis: edited ? '用户修改器件功耗' : d.power_basis || '',
            _autoEstimatedPower: estimated && !selectedPoint,
            confirmed: Boolean(d.confirmed && (!estimated || selectedPoint)),
            theta_ja_c_per_w: numOrNull(d.theta_ja_c_per_w),
            theta_jb_c_per_w: numOrNull(d.theta_jb_c_per_w),
            theta_jc_c_per_w: numOrNull(d.theta_jc_c_per_w),
            theta_jc_bottom_c_per_w: numOrNull(d.theta_jc_bottom_c_per_w),
            psi_jt_c_per_w: numOrNull(d.psi_jt_c_per_w),
            psi_jb_c_per_w: numOrNull(d.psi_jb_c_per_w),
            interconnect_mode: (d.interconnect_mode === 'auto' || d.interconnect_mode === 'legacy_2r') ? d.interconnect_mode : '',
            interconnect: (d.interconnect && typeof d.interconnect === 'object') ? Object.assign({}, d.interconnect) : null,
            heatsink_rth_c_per_w: numOrNull(d.heatsink_rth_c_per_w),
            heatsink_fin_density_per_cm: numOrNull(d.heatsink_fin_density_per_cm),
            heatsink_conductivity_w_per_mk: numOrNull(d.heatsink_conductivity_w_per_mk),
            heatsink_fin_height_mm: numOrNull(d.heatsink_fin_height_mm),
            tj_max_c: numOrNull(d.tj_max_c),
            thermal_model_source: String(d.thermal_model_source ?? (d.thermal_source === 'user' ? d.thermal_basis : '') ?? ''),
            package_family: d.package_family != null ? String(d.package_family) : '',
            layer: d.layer != null ? String(d.layer) : '',
            footprint_size_mm: fp && fp.every(Number.isFinite) ? fp : null,
            note: String(d.note || ''),
          });
        });
      }
      AppStore.patchIntent(intentPatch, { silent: true });
    }
    const ar = resp.active_rail_roles;
    if (ar && ar.net && Array.isArray(ar.components) && ar.components.length > 0) {
      const mapped = ar.components.map((c) => {
        const rawRole = String(c.role || '').toLowerCase();
        const role = rawRole === 'source' ? 'source' : (rawRole === 'sink' || rawRole === 'load' ? 'sink' : 'ignore');
        const hasExplicitCurr = c.current_a != null && Number.isFinite(Number(c.current_a)) && Number(c.current_a) > 0;
        const hasExplicitLim = c.limit_a != null && Number.isFinite(Number(c.limit_a)) && Number(c.limit_a) > 0;
        const hasExplicitWt = c.weight != null && Number.isFinite(Number(c.weight)) && Number(c.weight) > 0;
        return {
          refdes: String(c.refdes || ''),
          role,
          pad_count: Number(c.pad_count || 1),
          current_a: hasExplicitCurr ? String(c.current_a) : '',
          _autoEstimatedCurrent: !hasExplicitCurr,
          estimated_current_a: c.estimated_current_a,
          current_source: c.current_source,
          current_basis: c.current_basis,
          limit_a: c.limit_a,
          limitEdit: hasExplicitLim ? String(c.limit_a) : undefined,
          _autoEstimatedLimit: !hasExplicitLim,
          estimated_limit_a: c.estimated_limit_a,
          weight: hasExplicitWt ? String(c.weight) : '',
          _autoEstimatedWeight: !hasExplicitWt,
          estimated_weight: c.estimated_weight,
          source_label_zh: c.source_label_zh,
          source_rating_a: c.source_rating_a,
          source_provenance: c.source_provenance,
        };
      });
      if (ar.estimated_supply_limit_a != null && Number(ar.estimated_supply_limit_a) > 0) {
        mapped._serverEstSupplyA = Number(ar.estimated_supply_limit_a);
        mapped._serverSupplySource = ar.supply_source;
        mapped._serverSupplyBasis = ar.supply_basis;
      }
      hydrateRailRoleDefaults(ar.net, mapped, ar);
      AppStore.patchIntent({ railRolesByNet: Object.assign({}, state.railRolesByNet, { [ar.net]: mapped }) }, { silent: true });
    } else if (ar && ar.net) {
      const seeded = seedRailRolesFromRails([ar]);
      if (seeded[ar.net] && seeded[ar.net].length > 0) {
        AppStore.patchIntent({ railRolesByNet: Object.assign({}, state.railRolesByNet, { [ar.net]: seeded[ar.net] }) }, { silent: true });
      }
    }
    for (const [n, comps] of Object.entries(state.railRolesByNet || {})) {
      hydrateRailRoleDefaults(n, comps);
    }
    if (targetNet && !state.railRolesByNet[targetNet]) {
      const r = state.rails.find((x) => x.net === targetNet);
      if (r) {
        AppStore.patchIntent({ railRolesByNet: Object.assign({}, state.railRolesByNet, { [targetNet]: seedRailRolesFromRails([r])[targetNet] || [] }) }, { silent: true });
      }
    }
    AppStore.patchIntent({ intentDirty: false });
    if (targetNet) syncDeclaredRailTotal(targetNet, state.intentData?.rails?.find(r => r.net === targetNet));
    updateIntentToggleLabel();
    renderIntentDrawer();
    if (typeof syncRailProvenanceChips === 'function') syncRailProvenanceChips();
  }

  function collectDeviceThermalEntries() {
    const devMap = {};
    const devThermalOverrides = {};
    for (const d of (state.devicePowers || [])) {
      const ref = String(d.refdes || '').trim();
      if (!ref) continue;
      const { explicit, estimated, selectedPoint } = devicePowerOrigin(d);
      const pw = estimated && !selectedPoint ? null : explicit;
      if (Number.isFinite(pw) && pw > 0) {
        devMap[ref] = pw;
      }
      const spec = {};
      if (Number.isFinite(pw) && pw >= 0) spec.dissipation_w = pw;
      const automaticModel = ['datasheet_catalog','package_template','template_estimate'].includes(d.thermal_source);
      const hasInterconnectOverride = Boolean(
        d.interconnect_mode === 'legacy_2r' ||
        d.interconnect_mode === 'auto' ||
        (d.interconnect && typeof d.interconnect === 'object' && Object.keys(d.interconnect).length > 0) ||
        d.theta_jc_bottom_c_per_w != null ||
        d.psi_jt_c_per_w != null ||
        d.psi_jb_c_per_w != null
      );
      if (automaticModel && !d.heatsink_rth_c_per_w && !d.pad_heat_only && !hasInterconnectOverride) {
        if (pw === 0 && state.intentDirty) devThermalOverrides[ref] = spec;
        continue;
      }
      for (const nk of ['theta_ja_c_per_w', 'theta_jb_c_per_w', 'theta_jc_c_per_w', 'theta_jc_bottom_c_per_w', 'psi_jt_c_per_w', 'psi_jb_c_per_w', 'heatsink_rth_c_per_w', 'tj_max_c']) {
        if (d[nk] != null && d[nk] !== '' && Number.isFinite(Number(d[nk])) && Number(d[nk]) > 0) {
          spec[nk] = Number(d[nk]);
        }
      }
      if (d.interconnect_mode === 'auto' || d.interconnect_mode === 'legacy_2r') {
        spec.interconnect_mode = d.interconnect_mode;
      }
      if (d.interconnect && typeof d.interconnect === 'object') {
        const cleanIc = {};
        for (const [ik, iv] of Object.entries(d.interconnect)) {
          if (iv != null && iv !== '') cleanIc[ik] = iv;
        }
        if (Object.keys(cleanIc).length > 0) spec.interconnect = cleanIc;
      }
      if (d.package_family && String(d.package_family).trim()) spec.package_family = String(d.package_family).trim();
      if (d.layer && String(d.layer).trim()) spec.layer = String(d.layer).trim();
      if (Array.isArray(d.footprint_size_mm) && d.footprint_size_mm.length >= 2 &&
          d.footprint_size_mm.every((x) => Number.isFinite(Number(x)) && Number(x) > 0)) {
        spec.footprint_size_mm = [Number(d.footprint_size_mm[0]), Number(d.footprint_size_mm[1])];
      }
      const srcStr = String(d.thermal_model_source || (d.thermal_source==='user' && d.thermal_basis) || '').trim();
      if (srcStr) spec.thermal_model_source = srcStr;
      if (d.pad_heat_only === true) spec.pad_heat_only = true;
      const hasThermalModelFields = Object.keys(spec).some((k) => k !== 'dissipation_w');
      if (hasThermalModelFields || (state.intentDirty && Object.keys(spec).length > 0)) {
        devThermalOverrides[ref] = spec;
      }
    }
    return { devMap, devThermalOverrides };
  }

  function getDeviceThermalOverridesSignature() {
    const { devMap, devThermalOverrides } = collectDeviceThermalEntries();
    const keys = Array.from(new Set([...Object.keys(devMap), ...Object.keys(devThermalOverrides)])).sort();
    if (!keys.length) return '';
    return JSON.stringify(keys.map((ref) => [ref, devMap[ref] ?? null, devThermalOverrides[ref] ?? null]));
  }

  // A complete load map defines the operating current until the total is edited.
  // Unknown loads stay unknown (the blank toolbar input requests a unit-current trial).
  function declaredRailTotal(rail) {
    const loads = rail?.load_refs || rail?.sink_refs;
    const currents = rail?.sink_currents;
    if (!loads?.length || !currents || !loads.every(ref => Number(currents[ref]) > 0)) return null;
    return loads.reduce((sum, ref) => sum + Number(currents[ref]), 0);
  }

  function scaledLoadCurrents(refs, currents, requested) {
    const total = declaredRailTotal({ load_refs: refs, sink_currents: currents });
    if (!total || !(requested > 0) || Math.abs(requested - total) < 1e-12) return null;
    return Object.fromEntries(refs.map(ref => [ref, currents[ref] * requested / total]));
  }

  function syncDeclaredRailTotal(net, rail) {
    const input = $('inputCurrent');
    if (!input || input.dataset?.userEdited || $('railSelect')?.value !== net) return;
    const total = declaredRailTotal(rail) ?? rail?.max_current_a;
    if (Number(total) > 0) input.value = String(Number(Number(total).toPrecision(12)));
  }

  function getActiveBoundaryOverrides(net, trialCurrent = null) {
    const out = {};
    const comps = net ? state.railRolesByNet[net] : null;
    if (Array.isArray(comps) && comps.length > 0) {
      const srcRefs = [];
      const snkRefs = [];
      const sinkCurrents = {};
      const sinkWeights = {};
      const anyManualCurr = comps.some((c) => c && c.role === 'sink' && !c._autoEstimatedCurrent && Number(parseFloat(c.current_a)) > 0);
      const anyManualWt = comps.some((c) => c && c.role === 'sink' && !c._autoEstimatedWeight && Number(parseFloat(c.weight)) > 0);
      const includeCurrents = anyManualCurr || state.intentSource === 'file' || state.intentSource === 'memory';
      const includeWeights = anyManualWt || state.intentSource === 'file' || state.intentSource === 'memory';
      for (const c of comps) {
        if (!c || !c.refdes) continue;
        if (c.role === 'source') {
          srcRefs.push(c.refdes);
        } else if (c.role === 'sink') {
          snkRefs.push(c.refdes);
          if (includeCurrents && (!c._autoEstimatedCurrent || anyManualCurr)) {
            const cur = parseFloat(c.current_a);
            if (Number.isFinite(cur) && cur > 0) {
              sinkCurrents[c.refdes] = cur;
            }
          }
          if (includeWeights && (!c._autoEstimatedWeight || anyManualWt)) {
            const wt = parseFloat(c.weight);
            if (Number.isFinite(wt) && wt > 0) {
              sinkWeights[c.refdes] = wt;
            }
          }
        }
      }
      if (srcRefs.length > 0) out.source_refs = srcRefs;
      if (snkRefs.length > 0) out.sink_refs = snkRefs;
      if (Object.keys(sinkCurrents).length > 0) out.sink_currents = sinkCurrents;
      if (Object.keys(sinkWeights).length > 0) out.sink_weights = sinkWeights;
    }
    // Preserve the per-load proportions when a toolbar total replaces a saved total.
    const saved = state.intentData?.rails?.find(r => r.net === net);
    const refs = out.sink_refs || saved?.load_refs;
    const currents = out.sink_currents || saved?.sink_currents;
    const requested = trialCurrent ?? (net === $('railSelect')?.value ? Number($('inputCurrent')?.value) : 0);
    const scaled = scaledLoadCurrents(refs, currents, requested);
    if (scaled) out.sink_currents = scaled;
    const { devMap, devThermalOverrides } = collectDeviceThermalEntries();
    if (Object.keys(devMap).length > 0) {
      out.device_powers_w = devMap;
    }
    if (Object.keys(devThermalOverrides).length > 0) {
      out.device_thermal_overrides = devThermalOverrides;
    }
    return out;
  }

  function setTrialCurrent(rail, amps) {
    if (!amps) {
      delete rail.max_current_a;
      if (rail.sink_currents) rail.sink_weights = rail.sink_currents;
      delete rail.sink_currents;
      rail.confirmed = false;
      return;
    }
    rail.max_current_a = amps;
    rail.field_provenance = { ...rail.field_provenance, max_current_a: {
      purpose: 'copper_stress', value: amps, source: 'user_manual', basis: '用户指定铜路试算电流',
    } };
  }

  // Non-persistent snapshot shared by the scan, review and CI. Do not mark
  // auto-filled estimates as confirmed or write the user's intent file here.
  function livePhysicsIntent(ambientTempC, scanEdits = null) {
    const saved = state.intentData;
    const net = $('railSelect')?.value;
    if (!saved && !net) return null;
    const rails = (saved?.rails || state.rails || []).map(rail => ({ ...rail }));
    // Replay the other rails' trials only in the temporary scan request.
    for (const [otherNet, edit] of scanEdits || []) {
      if (otherNet === net) continue;
      let rail = rails.find(r => r.net === otherNet);
      if (!rail) {
        rail = { net: otherNet };
        rails.push(rail);
      }
      if (edit.inputVoltage != null) rail.nominal_voltage_v = Number(edit.inputVoltage);
      if (edit.inputCurrent != null) setTrialCurrent(rail, Number(edit.inputCurrent));
    }
    const overrides = getActiveBoundaryOverrides(net);
    let active = rails.find(rail => rail.net === net);
    if (!active && net && (state.rails || []).some(r => r.net === net)) {
      active = { net };
      rails.push(active);
    }
    if (active) {
      const voltage = Number($('inputVoltage')?.value);
      const current = Number($('inputCurrent')?.value);
      if (voltage > 0) active.nominal_voltage_v = voltage;
      if (current > 0 && $('inputCurrent')?.dataset?.userEdited) setTrialCurrent(active, current);
      else if (current > 0) active.max_current_a = current;
      if (overrides.source_refs) active.source_refs = overrides.source_refs;
      if (overrides.sink_refs) active.load_refs = active.sink_refs = overrides.sink_refs;
      if (overrides.sink_currents) active.sink_currents = overrides.sink_currents;
      if (overrides.sink_weights) active.sink_weights = overrides.sink_weights;
      if (!current && $('inputCurrent')?.dataset?.userEdited) {
        setTrialCurrent(active, 0);
      }
    }
    const devices = new Map((saved?.devices || []).map(d => [d.refdes, { ...d }]));
    for (const [refdes, power] of Object.entries(overrides.device_powers_w || {})) {
      devices.set(refdes, { ...devices.get(refdes), refdes, dissipation_w: power });
    }
    for (const [refdes, spec] of Object.entries(overrides.device_thermal_overrides || {})) {
      devices.set(refdes, { ...devices.get(refdes), refdes, ...spec });
    }
    return { schema_version: 1, ...saved, ambient_temp_c: ambientTempC, rails, devices: [...devices.values()] };
  }

  function buildIntentPayloadForSave() {
    const base = state.intentData && typeof state.intentData === 'object'
      ? JSON.parse(JSON.stringify(state.intentData))
      : { schema_version: 1, ambient_temp_c: 25.0, ground_nets: ['GND'], rails: [], devices: [] };
    const railsByNet = new Map();
    for (const r of (Array.isArray(base.rails) ? base.rails : [])) {
      if (r && r.net) railsByNet.set(r.net, Object.assign({}, r));
    }
    for (const r of (state.rails || [])) {
      if (r && r.net && !railsByNet.has(r.net)) {
        railsByNet.set(r.net, {
          net: r.net,
          nominal_voltage_v: r.nominal_voltage_v || 3.3,
          ...(r.max_current_a > 0 ? {max_current_a: r.max_current_a} : {}),
          ...(r.supply_limit_a > 0 ? {supply_limit_a: r.supply_limit_a} : {}),
          ...(r.load_limits_a ? {load_limits_a: r.load_limits_a} : {}),
          source_refs: Array.isArray(r.source_refs) ? r.source_refs.slice() : [],
          load_refs: Array.isArray(r.load_refs) ? r.load_refs.slice() : [],
          sink_refs: Array.isArray(r.sink_refs) ? r.sink_refs.slice() : (Array.isArray(r.load_refs) ? r.load_refs.slice() : []),
        });
      }
    }
    const activeNet = $('railSelect') ? $('railSelect').value : '';
    const heatTransfer = (state.devicePowers || []).some(d => d._thermalTrial);
    for (const [net, comps] of Object.entries(state.railRolesByNet || {})) {
      const entry = railsByNet.get(net) || { net };
      // An open rail and a heat-only edit convey no information about actual branch
      // loads. Keep the saved DC intent intact unless its own controls were edited.
      if (heatTransfer && !comps?._userTouched) continue;
      const editDcTotal = net === activeNet && !heatTransfer && Boolean($('inputCurrent')?.dataset?.userEdited);
      const srcRefs = [];
      const snkRefs = [];
      const sinkCurrents = {};
      const sinkWeights = {};
      for (const c of (comps || [])) {
        if (!c || !c.refdes) continue;
        if (c.role === 'source') srcRefs.push(c.refdes);
        else if (c.role === 'sink') {
          snkRefs.push(c.refdes);
          if (!c._autoEstimatedCurrent) {
            const cur = parseFloat(c.current_a);
            if (Number.isFinite(cur) && cur > 0) sinkCurrents[c.refdes] = cur;
          }
          if (!c._autoEstimatedWeight) {
            const wt = parseFloat(c.weight);
            if (Number.isFinite(wt) && wt > 0) sinkWeights[c.refdes] = wt;
          }
        }
      }
      const limits = Object.assign({}, entry.load_limits_a);
      for (const c of comps) {
        if (c.limitEdit === undefined) continue;
        if (c._autoEstimatedLimit) continue;
        if (c.limitEdit === '' || c.role !== 'sink') delete limits[c.refdes];
        else limits[c.refdes] = Number(c.limitEdit);
      }
      if (Object.keys(limits).length) entry.load_limits_a = limits;
      else delete entry.load_limits_a;
      if (comps.supplyEdit !== undefined && !comps._autoEstimatedSupply) {
        if (comps.supplyEdit === '') delete entry.supply_limit_a;
        else entry.supply_limit_a = Number(comps.supplyEdit);
      }
      entry.source_refs = srcRefs;
      entry.load_refs = snkRefs;
      entry.sink_refs = snkRefs;
      if (Object.keys(sinkCurrents).length > 0) entry.sink_currents = sinkCurrents;
      else delete entry.sink_currents;
      if (Object.keys(sinkWeights).length > 0) entry.sink_weights = sinkWeights;
      else delete entry.sink_weights;
      if (net === activeNet && !heatTransfer) {
        const vVal = parseFloat($('inputVoltage').value);
        const iVal = parseFloat($('inputCurrent').value);
        if (Number.isFinite(vVal) && vVal > 0) entry.nominal_voltage_v = vVal;
        if (editDcTotal && Number.isFinite(iVal) && iVal > 0) {
          setTrialCurrent(entry, iVal);
          const scaled = scaledLoadCurrents(snkRefs, sinkCurrents, iVal);
          if (scaled) entry.sink_currents = scaled;
        } else if (editDcTotal && !$('inputCurrent').value.trim()) {
          delete entry.max_current_a;
          if (entry.field_provenance) delete entry.field_provenance.max_current_a;
        }
      }
      if (editDcTotal || comps?._userTouched) entry.confirmed = true;
      railsByNet.set(net, entry);
    }
    base.rails = Array.from(railsByNet.values());
    if (Array.isArray(base.regulators)) {
      base.regulators = base.regulators.map((reg) => {
        if (!reg || typeof reg !== 'object') return reg;
        const copy = Object.assign({}, reg);
        const k = String(copy.kind || '').toLowerCase();
        if (k === 'buck' || k === 'boost') copy.kind = 'switcher';
        else if (!['source', 'ldo', 'switcher', 'isolated'].includes(k)) copy.kind = 'switcher';
        return copy;
      });
    }
    base.devices = (state.devicePowers || [])
      .filter((d) => String(d.refdes || '').trim() && Number.isFinite(parseFloat(d.dissipation_w)) && parseFloat(d.dissipation_w) >= 0)
      .map((d) => {
        const origin = devicePowerOrigin(d);
        const out = Object.assign({}, d, {
          refdes: String(d.refdes).trim(),
          dissipation_w: parseFloat(d.dissipation_w),
          confirmed: !origin.estimated || origin.selectedPoint,
          power_source: origin.source,
          note: String(d.note || '').trim(),
        });
        delete out._autoEstimatedPower;
        delete out._thermalTrial;
        if (out.confirmed) delete out.estimated_dissipation_w;
        for (const nk of ['theta_ja_c_per_w', 'theta_jb_c_per_w', 'theta_jc_c_per_w', 'theta_jc_bottom_c_per_w',
            'psi_jt_c_per_w', 'psi_jb_c_per_w', 'heatsink_rth_c_per_w',
            'heatsink_fin_density_per_cm', 'heatsink_conductivity_w_per_mk', 'heatsink_fin_height_mm', 'tj_max_c']) {
          if (out[nk] != null && out[nk] !== '' && Number.isFinite(Number(out[nk]))) out[nk] = Number(out[nk]);
          else delete out[nk];
        }
        if (out.interconnect_mode !== 'auto' && out.interconnect_mode !== 'legacy_2r') {
          delete out.interconnect_mode;
        }
        if (out.interconnect && typeof out.interconnect === 'object') {
          const cleanIc = {};
          for (const [ik, iv] of Object.entries(out.interconnect)) {
            if (iv != null && iv !== '') cleanIc[ik] = iv;
          }
          if (Object.keys(cleanIc).length > 0) out.interconnect = cleanIc;
          else delete out.interconnect;
        } else {
          delete out.interconnect;
        }
        if (out.thermal_model_source && String(out.thermal_model_source).trim()) {
          const basisStr = String(out.thermal_model_source).trim();
          out.thermal_model_source = basisStr;
          out.thermal_basis = basisStr;
          out.thermal_source = 'user';
        } else {
          delete out.thermal_model_source;
        }
        if (out.package_family && String(out.package_family).trim()) out.package_family = String(out.package_family).trim();
        else delete out.package_family;
        if (out.layer && String(out.layer).trim()) out.layer = String(out.layer).trim();
        else delete out.layer;
        if (Array.isArray(out.footprint_size_mm) && out.footprint_size_mm.length >= 2 && out.footprint_size_mm.every((x) => Number.isFinite(Number(x)) && Number(x) > 0)) {
          out.footprint_size_mm = [Number(out.footprint_size_mm[0]), Number(out.footprint_size_mm[1])];
        } else {
          delete out.footprint_size_mm;
        }
        return out;
      });
    return base;
  }

  let intentRequestVersion = 0;
  let branchCurrentEditVersion = 0;

  function invalidBranchCurrent() {
    for (const [net, roles] of Object.entries(state.railRolesByNet || {})) {
      const branch = roles.find(c => c.role === 'sink' && c._invalidCurrentInput !== undefined);
      if (branch) return { net, refdes: branch.refdes };
    }
    return null;
  }

  function branchCurrentWarning(net, refdes) {
    return '「' + net + '」的 ' + refdes + ' 支路电流需为非负数字，或留空后自动分配。';
  }

  function captureIntentRequest(net) {
    const version = ++intentRequestVersion;
    const token = state.boardToken;
    const selection = state.railSelectionVersion;
    const read = state.boardReadVersion;
    return () => version === intentRequestVersion && token === state.boardToken &&
      selection === state.railSelectionVersion && read === state.boardReadVersion &&
      !state.boardDirty && net === ($('railSelect')?.value || '');
  }

  function prefetchIntentFromBridge(opts) {
    const o = opts || {};
    if (!o.boardToken) return null;
    const params = new URLSearchParams();
    params.set('board_token', o.boardToken);
    if (o.net) params.set('net', o.net);
    if (o.reset) params.set('reset', '1');
    else if (o.intentPath) params.set('intent_path', o.intentPath);
    const promise = bridgeRequest('/api/v1/intent?' + params.toString(), 'GET', null, { timeoutMs: 15000 });
    promise.catch(() => {});
    return {
      boardToken: o.boardToken,
      net: o.net || '',
      intentPath: o.intentPath || '',
      reset: Boolean(o.reset),
      promise,
    };
  }

  async function loadIntentFromBridge(opts) {
    const o = opts || {};
    if (!state.boardToken) {
      if (!o.silent) showBanner('同步 PCB 后可加载电源意图。', 'warn');
      return false;
    }
    // Never overwrite unsaved manual edits during silent background loads unless explicitly resetting
    if (o.silent && !o.reset && state.intentDirty) return false;
    const net = $('railSelect') ? $('railSelect').value : '';
    const pathInput = !o.reset && $('intentPathInput') ? $('intentPathInput').value.trim() : '';
    const current = captureIntentRequest(net);
    const editVersion = branchCurrentEditVersion;
    const params = new URLSearchParams();
    params.set('board_token', state.boardToken);
    if (net) params.set('net', net);
    if (o.reset) params.set('reset', '1');
    else if (pathInput) params.set('intent_path', pathInput);
    const canUsePrefetch = Boolean(
      o.prefetched &&
      o.prefetched.promise &&
      o.prefetched.boardToken === state.boardToken &&
      o.prefetched.net === net &&
      o.prefetched.intentPath === pathInput &&
      Boolean(o.prefetched.reset) === Boolean(o.reset)
    );
    try {
      const resp = canUsePrefetch
        ? await o.prefetched.promise
        : await bridgeRequest('/api/v1/intent?' + params.toString(), 'GET', null, { timeoutMs: 15000 });
      if (!current() || editVersion !== branchCurrentEditVersion
          || (o.silent && !o.reset && state.intentDirty)
          || (!o.reset && pathInput !== ($('intentPathInput')?.value.trim() || ''))) return false;
      if (o.reset) {
        clearBoardPowerIntent();
        AppStore.patchIntent({ railRolesByNet: seedRailRolesFromRails(state.rails) }, { silent: true });
      }
      applyIntentResponseToState(resp, net);
      if (resp && resp.intent && Number.isFinite(Number(resp.intent.ambient_temp_c)) && typeof setCanonicalAmbientTempC === 'function') {
        setCanonicalAmbientTempC(Number(resp.intent.ambient_temp_c), { silent: true });
      }
      if (!o.silent) {
        const srcText = resp.source === 'file'
          ? ('文件 ' + (resp.intent_path || 'power-intent.yaml'))
          : (resp.source === 'memory' ? '当前工程手动配置' : '当前工程自动识别');
        showBanner('已加载电源意图与边界条件 · ' + srcText, 'ok');
      }
      return true;
    } catch (err) {
      if ((!o.silent || o.reset) && current()) {
        showErrorBanner(err, '加载 power-intent.yaml 失败');
      }
      return false;
    }
  }

  async function saveIntentToBridge() {
    if (state.offlineDemo && !state.connected) {
      if (typeof promptConnectEngineForLiveAction === 'function') {
        promptConnectEngineForLiveAction('保存供电意图配置');
      }
      return;
    }
    if (!state.boardToken) {
      showBanner('同步 PCB 后可保存电源意图。', 'warn');
      return;
    }
    const invalidCurrent = invalidBranchCurrent();
    if (invalidCurrent) {
      showBanner(branchCurrentWarning(invalidCurrent.net, invalidCurrent.refdes), 'warn');
      const field = /** @type {HTMLInputElement} */ ($('roleEditorBody')?.querySelector('.role-curr[aria-invalid="true"]'));
      field?.focus();
      return;
    }
    const net = $('railSelect') ? $('railSelect').value : '';
    const pathInput = $('intentPathInput') ? $('intentPathInput').value.trim() : '';
    const current = captureIntentRequest(net);
    const editVersion = branchCurrentEditVersion;
    const boardToken = state.boardToken;
    const readVersion = state.boardReadVersion;
    const intentPayload = buildIntentPayloadForSave();
    $('btnSaveIntent').disabled = true;
    try {
      const body = {
        board_token: boardToken,
        intent: intentPayload,
        save_to_disk: true,
      };
      if (pathInput) body.intent_path = pathInput;
      const resp = await bridgeRequest('/api/v1/intent', 'POST', body, { timeoutMs: 15000 });
      if (!current()) return;
      const editedAfterSave = editVersion !== branchCurrentEditVersion;
      for (const row of state.devicePowers || []) delete row._thermalTrial;
      const savePatch = {
        intentDirty: editedAfterSave,
        intentSource: resp.saved_path ? 'file' : 'memory',
      };
      if (resp.saved_path) {
        savePatch.intentPath = resp.saved_path;
        if ($('intentPathInput') && !$('intentPathInput').value.trim()) {
          $('intentPathInput').value = resp.saved_path;
        }
      }
      if (resp.intent) savePatch.intentData = resp.intent;
      AppStore.patchIntent(savePatch);
      invalidateBoardClientCache(state.geometryHash || state.boardToken);
      updateIntentToggleLabel();
      renderIntentDrawer();
      if (editedAfterSave) {
        showBanner('已保存提交时的电源意图，后续支路电流修改尚未保存。', 'info');
        return;
      }
      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
        EpConfigBus.emitChange(['power_intent'], { source: 'intent_drawer' });
      }
      const targetMsg = resp.saved_path ? ('已保存到 ' + resp.saved_path) : '仅在当前工程内存中生效';
      showBanner('电源意图与边界条件' + targetMsg + '。', 'ok');
    } catch (err) {
      if (current()) showErrorBanner(err, '保存 power-intent.yaml 失败');
    } finally {
      if (!state.txRunning && boardToken === state.boardToken && readVersion === state.boardReadVersion) {
        $('btnSaveIntent').disabled = false;
      }
    }
  }

  function renderRoleEditor() {
    const sumEl = $('roleEditorSummary');
    const bodyEl = $('roleEditorBody');
    const badgeEl = $('roleEditorBadge');
    if (!sumEl || !bodyEl) return;

    const net = $('railSelect') ? $('railSelect').value : '';
    if (!state.boardToken || !net) {
      sumEl.textContent = '请先读取 PCB 并选择电源网络';
      bodyEl.innerHTML = '';
      if (badgeEl) badgeEl.textContent = '未加载';
      return;
    }

    let comps = state.railRolesByNet[net];
    if (!Array.isArray(comps)) {
      const r = state.rails.find((x) => x.net === net);
      comps = r ? (seedRailRolesFromRails([r])[net] || []) : [];
      AppStore.patchIntent({ railRolesByNet: Object.assign({}, state.railRolesByNet, { [net]: comps }) }, { silent: true });
    } else {
      hydrateRailRoleDefaults(net, comps);
    }

    if (comps.length === 0) {
      sumEl.textContent = '网络 ' + net + ' 暂未识别到器件焊盘角色';
      bodyEl.innerHTML = '<div class="field-label" style="padding:4px 0;">可点击「加载 power-intent.yaml」从引擎同步焊盘角色。</div>';
      if (badgeEl) badgeEl.textContent = '0 器件';
      return;
    }

    const srcs = comps.filter((c) => c.role === 'source').map((c) => c.refdes);
    const snks = comps.filter((c) => c.role === 'sink');
    let explicitSum = 0;
    let hasExplicit = false;
    let allAutoCurr = true;
    for (const s of snks) {
      const v = parseFloat(s.current_a);
      if (Number.isFinite(v) && v > 0) {
        explicitSum += v;
        hasExplicit = true;
        if (!s._autoEstimatedCurrent) allAutoCurr = false;
      }
    }
    const sumParts = [
      '源(' + srcs.length + '): ' + (srcs.slice(0, 3).join(',') || '未指定'),
      '载(' + snks.length + '): ' + (snks.slice(0, 4).map((x) => x.refdes).join(',') || '未指定'),
    ];
    if (comps.supplyEdit !== undefined && comps.supplyEdit !== '') {
      sumParts[0] += ' (预算 ' + EDS.currents([Number(comps.supplyEdit)]) + ')';
    }
    if (hasExplicit) {
      sumParts.push((allAutoCurr ? '估算电流合计 ' : '已设电流合计 ') + EDS.currents([explicitSum]));
    }
    sumEl.textContent = sumParts.join('  |  ');
    sumEl.title = sumEl.textContent;
    if (badgeEl) badgeEl.textContent = net + ' · ' + comps.length + ' 器件';

    const rail = state.intentData?.rails?.find(r => r.net === net) || state.rails.find(r => r.net === net);
    const inf = state.intentData?.analysis?.inference || {};
    const regForNet = (state.intentData?.regulators || []).find(rg => rg && rg.output_net === net);
    const supply = comps.supplyEdit !== undefined ? comps.supplyEdit : '';
    const supplyProvObj = comps._supplyProv ||
      regForNet?.field_provenance?.iout_max_a ||
      rail?.field_provenance?.supply_limit_a ||
      rail?.current_provenance ||
      inf.current_provenance?.[net] ||
      { source: 'heuristic_default', basis: '自动识别供电预算' };
    const supplyProvHtml = (supply !== '' && typeof EpProvenance !== 'undefined' && EpProvenance)
      ? (comps._autoEstimatedSupply
          ? EpProvenance.pillHtml(supplyProvObj)
          : EpProvenance.pillHtml('user', { fallbackBasis: '用户指定供电预算' }))
      : '';
    const budgetHtml = '<label class="role-row" title="全轨最大允许供电电流，仅用于限值检查">全轨供电限值 (A)' +
      '<input type="number" step="any" min="0" class="mini-num role-limit" value="' +
      escapeHtml(String(supply)) + '" placeholder="自动识别" />' + supplyProvHtml + '保存后复算</label>';
    const renderRoleRow = (c, idx) => {
      const isSrc = c.role === 'source';
      const isSnk = c.role === 'sink';
      const isIgn = c.role === 'ignore';
      const padTag = c.pad_count > 1 ? ' <span class="unit-label">×' + c.pad_count + '</span>' : '';
      const shownCurr = c.current_a != null ? String(c.current_a) : '';
      const currentInput = c._invalidCurrentInput ?? shownCurr;
      const shownLim = c.limitEdit !== undefined && c.limitEdit !== null
        ? String(c.limitEdit)
        : String(rail?.load_limits_a?.[c.refdes] ?? '');
      const shownWt = c.weight != null ? String(c.weight) : '';
      const isAutoCurr = Boolean(isSnk && c._autoEstimatedCurrent && shownCurr !== '');
      const loadRowMatch = (state.intentData?.loads || []).find((l) => l && l.net === net && l.refdes === c.refdes);
      const loadCurrProv = loadRowMatch?.field_provenance?.current_a ||
        inf.load_provenance?.[net]?.[c.refdes]?.current_a ||
        inf.load_provenance?.[`${c.refdes}.${net}`]?.current_a ||
        inf.load_provenance?.[c.refdes]?.current_a ||
        (c._currentSource ? { source: c._currentSource, basis: c._currentBasis || '自动估算负载电流' } : null);
      const currProvHtml = isSnk && shownCurr !== '' && typeof EpProvenance !== 'undefined' && EpProvenance
        ? (isAutoCurr
            ? (loadCurrProv
                ? EpProvenance.pillHtml(loadCurrProv)
                : EpProvenance.pillHtml({ source: 'power_tree_derived', basis: '自动估算电流（可手动修改）' }, { label: '自动估算' }))
            : EpProvenance.pillHtml('user', { fallbackBasis: '已指定负载电流' }))
        : '';
      let sourceMetaHtml = '';
      if (isSrc) {
        const srcLabel = c._sourceLabelZh || '供电端';
        const srcRatingTxt = c._sourceRatingA != null && Number.isFinite(Number(c._sourceRatingA))
          ? (' · ' + EDS.currents([Number(c._sourceRatingA)]))
          : '';
        const srcPill = (c._sourceProv && typeof EpProvenance !== 'undefined' && EpProvenance)
          ? (' ' + EpProvenance.pillHtml(c._sourceProv))
          : '';
        sourceMetaHtml = '<span class="unit-label" style="margin-left:4px;">' + escapeHtml(srcLabel + srcRatingTxt) + '</span>' + srcPill;
      }
      const sinkInputs = isSnk
        ? '<input type="number" step="any" min="0" class="mini-num role-curr" data-idx="' + idx + '" value="' + escapeHtml(currentInput) + '"' +
          (c._invalidCurrentInput !== undefined ? ' aria-invalid="true"' : '') +
          ' placeholder="支路 A" title="铜路试算的支路电流 (A)，自动估算值需核实。器件实际功耗在热检中单独填写。" />' +
          '<span class="unit-label">A</span>' + currProvHtml +
          '<input type="number" step="any" min="0" class="mini-num role-limit" data-idx="' + idx +
          '" value="' + escapeHtml(shownLim) +
          '" placeholder="限值 A" title="本轨该支路输入电流限值 (A)，保存后复算" />' +
          '<input type="number" step="any" min="0" class="mini-num role-wt" data-idx="' + idx + '" value="' + escapeHtml(shownWt) + '" placeholder="权重" title="相对电流分配权重" />'
        : (isSrc ? sourceMetaHtml : '');
      return '<div class="role-row">' +
        '<span class="role-ref">' + escapeHtml(c.refdes) + padTag + '</span>' +
        '<span class="role-seg">' +
          '<button type="button" class="role-btn' + (isSrc ? ' active-source' : '') + '" data-idx="' + idx + '" data-role="source">供电端</button>' +
          '<button type="button" class="role-btn' + (isSnk ? ' active-sink' : '') + '" data-idx="' + idx + '" data-role="sink">用电端</button>' +
          '<button type="button" class="role-btn' + (isIgn ? ' active-ignore' : '') + '" data-idx="' + idx + '" data-role="ignore">忽略</button>' +
        '</span>' +
        sinkInputs +
        '</div>';
    };

    const activeRows = [];
    const ignoredRows = [];
    comps.forEach((c, idx) => {
      if (c.role === 'ignore') ignoredRows.push(renderRoleRow(c, idx));
      else activeRows.push(renderRoleRow(c, idx));
    });
    const ignoredGroupHtml = ignoredRows.length > 0
      ? '<details class="role-ignored-group"><summary class="field-label" style="cursor:pointer;padding:4px 0;">已忽略（' + ignoredRows.length + '）</summary>' +
        ignoredRows.join('') + '</details>'
      : '';
    bodyEl.innerHTML = budgetHtml + activeRows.join('') + ignoredGroupHtml;
    const updateSummaryInPlace = () => {
      const curSrcs = comps.filter((c) => c.role === 'source').map((c) => c.refdes);
      const curSnks = comps.filter((c) => c.role === 'sink');
      let sumI = 0;
      let hasI = false;
      let allAuto = true;
      for (const s of curSnks) {
        const v = parseFloat(s.current_a);
        if (Number.isFinite(v) && v > 0) {
          sumI += v;
          hasI = true;
          if (!s._autoEstimatedCurrent) allAuto = false;
        }
      }
      const parts = [
        '源(' + curSrcs.length + '): ' + (curSrcs.slice(0, 3).join(',') || '未指定'),
        '载(' + curSnks.length + '): ' + (curSnks.slice(0, 4).map((x) => x.refdes).join(',') || '未指定'),
      ];
      if (comps.supplyEdit !== undefined && comps.supplyEdit !== '' && Number(comps.supplyEdit) > 0) {
        parts[0] += ' (预算 ' + EDS.currents([Number(comps.supplyEdit)]) + ')';
      }
      if (hasI) {
        parts.push((allAuto ? '估算电流合计 ' : '已设电流合计 ') + EDS.currents([sumI]));
      }
      sumEl.textContent = parts.join('  |  ');
      sumEl.title = sumEl.textContent;
    };

    const markManualParamEdited = () => {
      comps._userTouched = true;
      AppStore.patchIntent({ intentDirty: true, paramsEditedSinceSolve: true });
      if (typeof syncPhysicsParamStaleTag === 'function') syncPhysicsParamStaleTag();
      updateIntentToggleLabel();
      updateSummaryInPlace();
    };

    const setManualPillNear = (inp, fallbackBasis) => {
      if (typeof EpProvenance === 'undefined' || !EpProvenance) return;
      const row = inp.closest('.role-row');
      if (!row) return;
      const existing = row.querySelector('.ep-prov-pill');
      if (inp.value.trim() === '') {
        if (existing) existing.remove();
        return;
      }
      const html = EpProvenance.pillHtml('user', { fallbackBasis });
      if (existing) {
        existing.outerHTML = html;
      }
    };

    /** @type {NodeListOf<HTMLInputElement>} */ (bodyEl.querySelectorAll('.role-limit')).forEach(inp => {
      const syncLimitValue = () => {
        if (inp.hasAttribute('data-idx')) {
          const target = comps[Number(inp.dataset.idx)];
          if (target) {
            target.limitEdit = inp.value.trim();
            target._autoEstimatedLimit = false;
            target._clearedLimit = target.limitEdit === '';
          }
        } else {
          comps.supplyEdit = inp.value.trim();
          comps._autoEstimatedSupply = false;
          comps._clearedSupply = comps.supplyEdit === '';
          setManualPillNear(inp, '用户指定供电预算');
        }
        markManualParamEdited();
      };
      inp.addEventListener('input', syncLimitValue);
      inp.addEventListener('change', () => {
        if (inp.validity.badInput || (inp.value && !(Number(inp.value) > 0))) {
          showBanner('电流限值应大于零，未知时留空。', 'warn');
          renderRoleEditor();
          return;
        }
        syncLimitValue();
      });
    });

    bodyEl.querySelectorAll('.role-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const idx = Number(btn.getAttribute('data-idx'));
        const nextRole = btn.getAttribute('data-role');
        if (!comps[idx] || comps[idx].role === nextRole) return;
        comps._userTouched = true;
        comps[idx].role = nextRole;
        delete comps[idx]._invalidCurrentInput;
        if (nextRole === 'sink') {
          comps[idx]._clearedCurrent = false;
          comps[idx]._clearedLimit = false;
          comps[idx]._clearedWeight = false;
        }
        hydrateRailRoleDefaults(net, comps);
        AppStore.patchIntent({ intentDirty: true, paramsEditedSinceSolve: true });
        if (typeof syncPhysicsParamStaleTag === 'function') syncPhysicsParamStaleTag();
        updateIntentToggleLabel();
        renderRoleEditor();
      });
    });
    /** @type {NodeListOf<HTMLInputElement>} */ (bodyEl.querySelectorAll('.role-curr')).forEach((inp) => {
      const branch = comps[Number(inp.dataset.idx)];
      const warning = branchCurrentWarning(net, branch.refdes);
      if (branch._invalidCurrentInput !== undefined) inp.setCustomValidity(warning);
      const syncCurrValue = () => {
        const value = inp.value.trim();
        const invalid = inp.validity.badInput || (value !== '' && (!Number.isFinite(Number(value)) || Number(value) < 0));
        branchCurrentEditVersion += 1;
        inp.setCustomValidity(invalid ? warning : '');
        if (invalid) {
          branch._invalidCurrentInput = value;
          inp.setAttribute('aria-invalid', 'true');
          AppStore.patchIntent({ intentDirty: true });
          updateIntentToggleLabel();
          return;
        }
        delete branch._invalidCurrentInput;
        inp.removeAttribute('aria-invalid');
        branch.current_a = value;
        branch._autoEstimatedCurrent = false;
        branch._clearedCurrent = value === '';
        const sinks = comps.filter(c => c.role === 'sink');
        syncDeclaredRailTotal(net, {
          load_refs: sinks.map(c => c.refdes),
          sink_currents: Object.fromEntries(sinks.map(c => [c.refdes, c.current_a])),
        });
        setManualPillNear(inp, '已指定负载电流');
        markManualParamEdited();
      };
      inp.addEventListener('input', syncCurrValue);
      inp.addEventListener('change', () => {
        syncCurrValue();
        if (branch._invalidCurrentInput !== undefined) showBanner(warning, 'warn');
      });
    });
    /** @type {NodeListOf<HTMLInputElement>} */ (bodyEl.querySelectorAll('.role-wt')).forEach((inp) => {
      const syncWtValue = () => {
        const idx = Number(inp.getAttribute('data-idx'));
        if (!comps[idx]) return;
        comps[idx].weight = inp.value.trim();
        comps[idx]._autoEstimatedWeight = false;
        comps[idx]._clearedWeight = comps[idx].weight === '';
        markManualParamEdited();
      };
      inp.addEventListener('input', syncWtValue);
      inp.addEventListener('change', syncWtValue);
    });
  }

  function renderDevicePowerEditor() {
    const bodyEl = $('devicePowerBody');
    if (!bodyEl) return;
    const devs = state.devicePowers || [];
    if (devs.length === 0) {
      bodyEl.innerHTML = '<div class="field-label" style="padding:4px 0;white-space:normal;line-height:1.5;">暂无发热器件功耗配置。点「+ 添加器件」填写 MCU / DCDC / MOSFET 发热功耗 (W)，勾选「同时评估温升」即可参与热分析。</div>';
      return;
    }
    const devPresetGroups = (typeof EpIntentPresets !== 'undefined' && EpIntentPresets && typeof EpIntentPresets.groupPresets === 'function')
      ? EpIntentPresets.groupPresets(EpIntentPresets.getPresetsSync('devices'))
      : [];
    const devPresetOptionsHtml = devPresetGroups.length > 0
      ? ('<option value="">快速套用 JEDEC 封装热阻预设…</option>' +
        devPresetGroups.map((g) =>
          '<optgroup label="' + escapeHtml(g.group) + '">' +
            g.items.map((p) => '<option value="' + escapeHtml(p.id) + '">' + escapeHtml(p.name || p.label || p.id) + '</option>').join('') +
          '</optgroup>'
        ).join(''))
      : '';

    bodyEl.innerHTML = devs.map((d, idx) => {
      const fpStr = Array.isArray(d.footprint_size_mm) && d.footprint_size_mm.length >= 2
        ? (d.footprint_size_mm[0] + 'x' + d.footprint_size_mm[1])
        : '';
      const presetBarHtml = devPresetOptionsHtml
        ? '<div class="dev-preset-bar">' +
            '<span class="unit-label">封装预设</span>' +
            '<select class="dev-preset-select dev-2r-preset" data-idx="' + idx + '" aria-label="2R 封装预设">' + devPresetOptionsHtml + '</select>' +
          '</div>'
        : '';
      const devProvHtml = (typeof EpProvenance !== 'undefined' && EpProvenance && d.dissipation_w !== '' && d.dissipation_w != null)
        ? (d._autoEstimatedPower
            ? EpProvenance.pillHtml({ source: d.power_source || 'power_tree_derived', confidence: d.power_confidence, basis: d.power_basis || '功率树自动估算（可手动修改）' }, { label: '自动估算' })
            : EpProvenance.pillHtml(d.power_source || 'user', { fallbackBasis: d.power_basis || '用户配置功耗' }))
        : '';
      return '<div class="dev-row-wrap" style="margin-bottom:4px;">' +
        '<div class="dev-row">' +
          '<input type="text" class="mini-txt dev-ref" data-idx="' + idx + '" value="' + escapeHtml(d.refdes) + '" placeholder="如 U1" title="器件位号 (RefDes)" />' +
          '<input type="number" step="0.1" min="0" class="mini-num dev-watt" data-idx="' + idx + '" value="' + escapeHtml(d.dissipation_w) + '" placeholder="W" title="器件发热功耗 (Watts)" />' +
          '<span class="unit-label">W</span>' + devProvHtml +
          '<input type="number" step="1" min="0" class="mini-num dev-theta" data-idx="' + idx + '" value="' + escapeHtml(d.theta_ja_c_per_w != null ? String(d.theta_ja_c_per_w) : '') + '" placeholder="θJA" title="热阻 θJA (°C/W，留空按封装估算)" />' +
          '<span class="unit-label">°C/W</span>' +
          '<input type="text" class="mini-note dev-note" data-idx="' + idx + '" value="' + escapeHtml(d.note) + '" placeholder="备注 (MCU/DCDC/MOS)" />' +
          '<button type="button" class="btn btn-xs btn-ghost dev-del" data-idx="' + idx + '" title="移除该器件">×</button>' +
        '</div>' +
        '<details style="margin:2px 0 0 8px;font-size:var(--fs-meta);">' +
          '<summary style="cursor:pointer;color:var(--text-secondary);">2R 热模型与封装参数（θJB / θJC / 散热片 / Tj_max / 封装）</summary>' +
          '<div style="display:flex;flex-wrap:wrap;gap:4px 8px;align-items:center;padding:4px 0;">' +
            presetBarHtml +
            '<label class="field-group"><span>θJB</span><input type="number" step="0.5" min="0" class="mini-num dev-2r-num" data-idx="' + idx + '" data-k="theta_jb_c_per_w" value="' + escapeHtml(d.theta_jb_c_per_w != null ? String(d.theta_jb_c_per_w) : '') + '" placeholder="°C/W" /></label>' +
            '<label class="field-group"><span>θJC顶</span><input type="number" step="0.5" min="0" class="mini-num dev-2r-num" data-idx="' + idx + '" data-k="theta_jc_c_per_w" value="' + escapeHtml(d.theta_jc_c_per_w != null ? String(d.theta_jc_c_per_w) : '') + '" placeholder="°C/W" /></label>' +
            '<label class="field-group"><span>θJC底</span><input type="number" step="0.5" min="0" class="mini-num dev-2r-num" data-idx="' + idx + '" data-k="theta_jc_bottom_c_per_w" value="' + escapeHtml(d.theta_jc_bottom_c_per_w != null ? String(d.theta_jc_bottom_c_per_w) : '') + '" placeholder="°C/W" /></label>' +
            '<label class="field-group"><span>ΨJT</span><input type="number" step="0.1" min="0" class="mini-num dev-2r-num" data-idx="' + idx + '" data-k="psi_jt_c_per_w" value="' + escapeHtml(d.psi_jt_c_per_w != null ? String(d.psi_jt_c_per_w) : '') + '" placeholder="°C/W" /></label>' +
            '<label class="field-group"><span>ΨJB</span><input type="number" step="0.5" min="0" class="mini-num dev-2r-num" data-idx="' + idx + '" data-k="psi_jb_c_per_w" value="' + escapeHtml(d.psi_jb_c_per_w != null ? String(d.psi_jb_c_per_w) : '') + '" placeholder="°C/W" /></label>' +
            '<label class="field-group"><span>互连模式</span><select class="mini-txt dev-2r-sel" data-idx="' + idx + '" data-k="interconnect_mode"><option value=""' + (!d.interconnect_mode ? ' selected' : '') + '>自动多节点</option><option value="legacy_2r"' + (d.interconnect_mode === 'legacy_2r' ? ' selected' : '') + '>传统 2R</option></select></label>' +
            '<label class="field-group"><span>空洞率</span><input type="number" step="0.05" min="0" max="1" class="mini-num dev-ic-num" data-idx="' + idx + '" data-ic="void_fraction" value="' + escapeHtml(d.interconnect?.void_fraction != null ? String(d.interconnect.void_fraction) : '') + '" placeholder="0~1" /></label>' +
            '<label class="field-group"><span>钢网覆盖</span><input type="number" step="0.05" min="0.05" max="1" class="mini-num dev-ic-num" data-idx="' + idx + '" data-ic="stencil_coverage" value="' + escapeHtml(d.interconnect?.stencil_coverage != null ? String(d.interconnect.stencil_coverage) : '') + '" placeholder="0.75" /></label>' +
            '<label class="field-group"><span>引线合金</span><select class="mini-txt dev-ic-sel" data-idx="' + idx + '" data-ic="leadframe_alloy"><option value=""' + (!d.interconnect?.leadframe_alloy ? ' selected' : '') + '>默认铜</option><option value="copper"' + (d.interconnect?.leadframe_alloy === 'copper' ? ' selected' : '') + '>铜</option><option value="alloy42"' + (d.interconnect?.leadframe_alloy === 'alloy42' ? ' selected' : '') + '>42合金</option></select></label>' +
            '<label class="field-group"><span>散热片Rth</span><input type="number" step="0.5" min="0" class="mini-num dev-2r-num" data-idx="' + idx + '" data-k="heatsink_rth_c_per_w" value="' + escapeHtml(d.heatsink_rth_c_per_w != null ? String(d.heatsink_rth_c_per_w) : '') + '" placeholder="°C/W" /></label>' +
            '<label class="field-group"><span>Tj_max</span><input type="number" step="5" min="25" max="200" class="mini-num dev-2r-num" data-idx="' + idx + '" data-k="tj_max_c" value="' + escapeHtml(d.tj_max_c != null ? String(d.tj_max_c) : '') + '" placeholder="°C" /></label>' +
            '<label class="field-group"><span>封装族</span><input type="text" class="mini-txt dev-2r-txt" data-idx="' + idx + '" data-k="package_family" value="' + escapeHtml(d.package_family || '') + '" placeholder="QFN/SOIC" /></label>' +
            '<label class="field-group"><span>所在层</span><input type="text" class="mini-txt dev-2r-txt" data-idx="' + idx + '" data-k="layer" value="' + escapeHtml(d.layer || '') + '" placeholder="Top/Bottom" /></label>' +
            '<label class="field-group"><span>外形(mm)</span><input type="text" class="mini-txt dev-2r-fp" data-idx="' + idx + '" value="' + escapeHtml(fpStr) + '" placeholder="如 5x5" /></label>' +
          '</div>' +
        '</details>' +
      '</div>';
    }).join('');

    const markDeviceThermalDirty = (rerender = false) => {
      AppStore.patchIntent({ intentDirty: true, paramsEditedSinceSolve: true });
      if (typeof syncPhysicsParamStaleTag === 'function') syncPhysicsParamStaleTag();
      updateIntentToggleLabel();
      if (rerender) renderDevicePowerEditor();
    };

    /** @type {NodeListOf<HTMLSelectElement>} */ (bodyEl.querySelectorAll('.dev-2r-preset')).forEach((sel) => {
      sel.addEventListener('change', () => {
        const idx = Number(sel.getAttribute('data-idx'));
        const pid = sel.value;
        if (!pid || !state.devicePowers[idx] || typeof EpIntentPresets === 'undefined' || !EpIntentPresets) return;
        const preset = EpIntentPresets.findPresetById('devices', pid);
        if (!preset || !preset.params) return;
        const p = preset.params;
        const dev = state.devicePowers[idx];
        if (p.theta_ja_c_per_w != null) dev.theta_ja_c_per_w = Number(p.theta_ja_c_per_w);
        if (p.theta_jb_c_per_w != null) dev.theta_jb_c_per_w = Number(p.theta_jb_c_per_w);
        if (p.theta_jc_c_per_w != null) dev.theta_jc_c_per_w = Number(p.theta_jc_c_per_w);
        if (p.tj_max_c != null) dev.tj_max_c = Number(p.tj_max_c);
        if (p.package_family) dev.package_family = String(p.package_family);
        if (Array.isArray(p.footprint_size_mm) && p.footprint_size_mm.length >= 2) {
          dev.footprint_size_mm = [Number(p.footprint_size_mm[0]), Number(p.footprint_size_mm[1])];
        }
        markDeviceThermalDirty(true);
      });
    });

    const updateDevicePowerRow = (idx, mutator) => {
      const current = state.devicePowers && state.devicePowers[idx];
      if (!current) return false;
      const nextList = state.devicePowers.slice();
      const nextRow = Object.assign({}, current);
      mutator(nextRow);
      nextList[idx] = nextRow;
      AppStore.patchIntent({ devicePowers: nextList }, { silent: true });
      return true;
    };

    /** @type {NodeListOf<HTMLInputElement>} */ (bodyEl.querySelectorAll('.dev-ref')).forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        if (!updateDevicePowerRow(idx, (row) => { row.refdes = inp.value.trim(); })) return;
        markDeviceThermalDirty(false);
      });
    });
    /** @type {NodeListOf<HTMLInputElement>} */ (bodyEl.querySelectorAll('.dev-watt')).forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        if (!updateDevicePowerRow(idx, (row) => {
          row.dissipation_w = inp.value.trim();
          row._autoEstimatedPower = false;
          delete row.estimated_dissipation_w;
          row.power_source = 'user_manual';
          row.power_confidence = '';
          row.power_basis = '用户手动输入';
        })) return;
        markDeviceThermalDirty(true);
      });
    });
    /** @type {NodeListOf<HTMLInputElement>} */ (bodyEl.querySelectorAll('.dev-theta')).forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        const raw = inp.value.trim();
        const numVal = parseFloat(raw);
        if (!updateDevicePowerRow(idx, (row) => {
          row.theta_ja_c_per_w = (raw !== '' && Number.isFinite(numVal) && numVal > 0) ? numVal : null;
        })) return;
        markDeviceThermalDirty(false);
      });
    });
    /** @type {NodeListOf<HTMLInputElement>} */ (bodyEl.querySelectorAll('.dev-note')).forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        if (!updateDevicePowerRow(idx, (row) => { row.note = inp.value.trim(); })) return;
        AppStore.patchIntent({ intentDirty: true });
        updateIntentToggleLabel();
      });
    });
    /** @type {NodeListOf<HTMLInputElement>} */ (bodyEl.querySelectorAll('.dev-2r-num')).forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        const k = inp.getAttribute('data-k');
        if (!k) return;
        const raw = inp.value.trim();
        const numVal = parseFloat(raw);
        if (!updateDevicePowerRow(idx, (row) => {
          row[k] = (raw !== '' && Number.isFinite(numVal) && numVal >= 0) ? numVal : null;
          if (k === 'theta_jb_c_per_w' || k === 'theta_jc_c_per_w') {
            if (row.thermal_source !== 'user') {
              row.thermal_basis = '';
              row.thermal_model_source = '';
            }
            row.thermal_source = 'user';
          }
        })) return;
        markDeviceThermalDirty(false);
      });
    });
    /** @type {NodeListOf<HTMLInputElement>} */ (bodyEl.querySelectorAll('.dev-2r-txt')).forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        const k = inp.getAttribute('data-k');
        if (!k) return;
        if (!updateDevicePowerRow(idx, (row) => { row[k] = inp.value.trim(); })) return;
        markDeviceThermalDirty(false);
      });
    });
    /** @type {NodeListOf<HTMLSelectElement>} */ (bodyEl.querySelectorAll('.dev-2r-sel')).forEach((sel) => {
      sel.addEventListener('change', () => {
        const idx = Number(sel.getAttribute('data-idx'));
        const k = sel.getAttribute('data-k');
        if (!k) return;
        if (!updateDevicePowerRow(idx, (row) => { row[k] = sel.value || ''; })) return;
        markDeviceThermalDirty(false);
      });
    });
    /** @type {NodeListOf<HTMLInputElement>} */ (bodyEl.querySelectorAll('.dev-ic-num')).forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        const icKey = inp.getAttribute('data-ic');
        if (!icKey) return;
        const raw = inp.value.trim();
        const numVal = parseFloat(raw);
        if (!updateDevicePowerRow(idx, (dev) => {
          const ic = Object.assign({}, dev.interconnect || {});
          if (raw !== '' && Number.isFinite(numVal) && numVal >= 0 && numVal <= 1 && (icKey !== 'stencil_coverage' || numVal > 0)) {
            ic[icKey] = numVal;
          } else {
            delete ic[icKey];
          }
          dev.interconnect = Object.keys(ic).length > 0 ? ic : null;
        })) return;
        markDeviceThermalDirty(false);
      });
    });
    /** @type {NodeListOf<HTMLSelectElement>} */ (bodyEl.querySelectorAll('.dev-ic-sel')).forEach((sel) => {
      sel.addEventListener('change', () => {
        const idx = Number(sel.getAttribute('data-idx'));
        const icKey = sel.getAttribute('data-ic');
        if (!icKey) return;
        if (!updateDevicePowerRow(idx, (dev) => {
          const ic = Object.assign({}, dev.interconnect || {});
          if (sel.value === 'copper' || sel.value === 'alloy42') ic[icKey] = sel.value;
          else delete ic[icKey];
          dev.interconnect = Object.keys(ic).length > 0 ? ic : null;
        })) return;
        markDeviceThermalDirty(false);
      });
    });
    /** @type {NodeListOf<HTMLInputElement>} */ (bodyEl.querySelectorAll('.dev-2r-fp')).forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        const parts = inp.value.trim().split(/[xX×,\s]+/).map(Number);
        if (!updateDevicePowerRow(idx, (row) => {
          row.footprint_size_mm = (parts.length >= 2 && Number.isFinite(parts[0]) && parts[0] > 0 && Number.isFinite(parts[1]) && parts[1] > 0)
            ? [parts[0], parts[1]]
            : null;
        })) return;
        markDeviceThermalDirty(false);
      });
    });
    bodyEl.querySelectorAll('.dev-del').forEach((btn) => {
      btn.addEventListener('click', () => {
        const idx = Number(btn.getAttribute('data-idx'));
        state.devicePowers.splice(idx, 1);
        markDeviceThermalDirty(true);
      });
    });
  }

  function fmtAutoCurrent(amps) {
    return EDS.currents([amps]);
  }

  function parseProvenanceEntry(entry) {
    if (entry && typeof entry === 'object') {
      return {
        subject: String(entry.subject || entry.refdes || '—'),
        confidence: String(entry.confidence || 'medium').toLowerCase(),
        reason: String(entry.reason || entry.basis || ''),
      };
    }
    const raw = String(entry || '').trim();
    const m = raw.match(/^(.+?)\s+\[confidence=(\w+)\]\s*(.*)$/i);
    if (m) {
      return { subject: m[1].trim(), confidence: m[2].toLowerCase(), reason: m[3].trim() };
    }
    return { subject: '—', confidence: 'medium', reason: raw };
  }

  function renderAutoPowerTreeSummary() {
    const drawer = $('intentDrawer');
    if (!drawer) return;
    let container = /** @type {HTMLDetailsElement} */ ($('autoPowerTreeSummary'));
    if (!container) {
      container = document.createElement('details');
      container.id = 'autoPowerTreeSummary';
      container.className = 'intent-sec apt-summary';
      container.open = true;
      const grid = drawer.querySelector('.intent-grid');
      if (grid) drawer.insertBefore(container, grid);
      else drawer.appendChild(container);
    }

    const intent = state.intentData && typeof state.intentData === 'object' ? state.intentData : null;
    const inference = intent && intent.analysis && typeof intent.analysis.inference === 'object'
      ? intent.analysis.inference
      : null;
    const regulators = intent && Array.isArray(intent.regulators) ? intent.regulators : [];
    const provenance = intent && Array.isArray(intent.provenance) ? intent.provenance : [];

    if (!inference && regulators.length === 0) {
      container.style.display = 'none';
      container.innerHTML = '';
      return;
    }
    container.style.display = '';

    const cov = (inference && inference.coverage && typeof inference.coverage === 'object') ? inference.coverage : {};
    const convSeen = cov.converters_seen != null ? cov.converters_seen : regulators.length;
    const convResolved = cov.converters_resolved != null
      ? cov.converters_resolved
      : regulators.filter((r) => r && r.input_net).length;
    const seriesCount = cov.series_links != null
      ? cov.series_links
      : (Array.isArray(intent.series_links) ? intent.series_links.length : 0);
    const loadCount = cov.loads != null
      ? cov.loads
      : (Array.isArray(intent.loads) ? intent.loads.length : 0);
    const capModeled = cov.capacitors_modeled != null
      ? cov.capacitors_modeled
      : Object.keys((intent.models && intent.models.capacitors) || {}).length;
    const capLabel = cov.capacitors_seen != null ? (capModeled + '/' + cov.capacitors_seen) : String(capModeled);
    const routedSw = cov.routed_switchers != null ? cov.routed_switchers : 0;
    const hotBranches = cov.hot_branches != null ? cov.hot_branches : 0;

    const badges = [
      '<span class="apt-badge">转换级 <strong>' + escapeHtml(convResolved + '/' + convSeen) + '</strong></span>',
      '<span class="apt-badge">串联支路 <strong>' + escapeHtml(String(seriesCount)) + '</strong></span>',
      '<span class="apt-badge">负载 <strong>' + escapeHtml(String(loadCount)) + '</strong></span>',
      '<span class="apt-badge">电容模型 <strong>' + escapeHtml(capLabel) + '</strong></span>',
    ];
    if (routedSw > 0 || hotBranches > 0 || (cov.switchers && cov.switchers > 0)) {
      badges.push(
        '<span class="apt-badge">开关热回路 <strong>' + escapeHtml(routedSw + ' 路 / ' + hotBranches + ' 支路') + '</strong></span>'
      );
    }
    if (inference && Array.isArray(inference.primary_probe) && inference.primary_probe.length >= 2) {
      badges.push(
        '<span class="apt-badge apt-badge-accent">默认探针 <strong>' +
        escapeHtml(inference.primary_probe[0] + ' · ' + inference.primary_probe[1]) +
        '</strong></span>'
      );
    }

    const kindMap = { source: '输入源', ldo: 'LDO', switcher: '开关稳压', isolated: '隔离电源' };
    let regTableHtml = '';
    if (regulators.length > 0) {
      const regRows = regulators.map((r, idx) => {
        const ref = escapeHtml(r.refdes || '—');
        let rawKind = String(r.kind || 'switcher').toLowerCase();
        if (rawKind === 'buck' || rawKind === 'boost' || !kindMap[rawKind]) rawKind = 'switcher';
        const pathLabel = r.input_net
          ? (escapeHtml(r.input_net) + ' → ' + escapeHtml(r.output_net || '—'))
          : (rawKind === 'source' ? '' : '— → ') + escapeHtml(r.output_net || '—');
        const voltVal = r.voltage_v != null && Number.isFinite(Number(r.voltage_v))
          ? String(r.voltage_v)
          : '';
        const effVal = r.efficiency_pct != null && Number.isFinite(Number(r.efficiency_pct))
          ? String(r.efficiency_pct)
          : '';
        const kindOpts = [['source', '输入源'], ['ldo', 'LDO'], ['switcher', '开关稳压'], ['isolated', '隔离电源']]
          .map(([k, lbl]) => '<option value="' + k + '"' + (rawKind === k ? ' selected' : '') + '>' + lbl + '</option>')
          .join('');
        return '<tr><td>' + ref + '</td>' +
          '<td><select class="num-input apt-reg-in" style="width:76px;" data-apt-reg-i="' + idx + '" data-apt-reg-k="kind" aria-label="稳压器类型">' + kindOpts + '</select></td>' +
          '<td class="apt-mono">' + pathLabel + '</td>' +
          '<td class="apt-num"><input type="number" step="0.1" min="0" class="num-input apt-reg-in" style="width:62px;" data-apt-reg-i="' + idx + '" data-apt-reg-k="voltage_v" value="' + escapeHtml(voltVal) + '" placeholder="V" aria-label="输出电压 V" /></td>' +
          '<td class="apt-num"><input type="number" step="1" min="0" max="100" class="num-input apt-reg-in" style="width:54px;" data-apt-reg-i="' + idx + '" data-apt-reg-k="efficiency_pct" value="' + escapeHtml(effVal) + '" placeholder="' + (rawKind === 'ldo' ? '直通' : '%') + '" aria-label="效率 %" /></td></tr>';
      }).join('');
      regTableHtml =
        '<div class="apt-block">' +
          '<div class="apt-block-title">稳压级联（可修改电压和效率）</div>' +
          '<table class="apt-table"><thead><tr><th>器件</th><th>类型</th><th>输入 → 输出</th><th class="apt-num">电压 V</th><th class="apt-num">效率 %</th></tr></thead>' +
          '<tbody>' + regRows + '</tbody></table>' +
        '</div>';
    }

    const loadFlow = inference && inference.load_flow_a && typeof inference.load_flow_a === 'object'
      ? inference.load_flow_a
      : null;
    let flowTableHtml = '';
    if (loadFlow && Object.keys(loadFlow).length > 0) {
      const flowRows = Object.entries(loadFlow).map(([net, refMap]) => {
        const entries = refMap && typeof refMap === 'object' ? Object.entries(refMap) : [];
        const total = entries.reduce((sum, [, val]) => sum + (Number.isFinite(Number(val)) ? Number(val) : 0), 0);
        const detail = entries.map(([ref, val]) => escapeHtml(ref) + ' ' + escapeHtml(fmtAutoCurrent(val))).join(' · ');
        return '<tr><td class="apt-mono">' + escapeHtml(net) + '</td><td class="apt-num">' +
          escapeHtml(fmtAutoCurrent(total)) + '</td><td class="apt-detail">' + (detail || '—') + '</td></tr>';
      }).join('');
      flowTableHtml =
        '<div class="apt-block">' +
          '<div class="apt-block-title">各轨下游折算电流</div>' +
          '<table class="apt-table"><thead><tr><th>电源网络</th><th class="apt-num">折算合计</th><th>下游器件明细</th></tr></thead>' +
          '<tbody>' + flowRows + '</tbody></table>' +
        '</div>';
    }

    let provHtml = '';
    if (provenance.length > 0) {
      const confMeta = {
        high: { cls: 'apt-conf-high', label: '高' },
        medium: { cls: 'apt-conf-medium', label: '中' },
        low: { cls: 'apt-conf-low', label: '低' },
      };
      const items = provenance.map((entry) => {
        const parsed = parseProvenanceEntry(entry);
        const cm = confMeta[parsed.confidence] || confMeta.medium;
        return '<li class="apt-prov-item">' +
          '<span class="apt-prov-subj apt-mono">' + escapeHtml(parsed.subject) + '</span>' +
          '<span class="apt-conf ' + cm.cls + '">置信度：' + cm.label + '</span>' +
          '<span class="apt-prov-reason">' + escapeHtml(parsed.reason || '—') + '</span>' +
        '</li>';
      }).join('');
      provHtml =
        '<details class="apt-prov">' +
          '<summary>推断依据与置信度（' + provenance.length + ' 条）</summary>' +
          '<ul class="apt-prov-list">' + items + '</ul>' +
        '</details>';
    }

    const summaryTag = inference && inference.method ? '自动推断 · 仅供初筛' : (regulators.length + ' 级稳压');
    container.innerHTML =
      '<summary>' +
        '<span>电源树与识别依据</span>' +
        '<span class="field-label">' + escapeHtml(summaryTag) + '</span>' +
      '</summary>' +
      '<div class="intent-sec-body apt-body">' +
        '<div class="apt-badges">' + badges.join('') + '</div>' +
        (regTableHtml || flowTableHtml ? '<div class="apt-grid">' + regTableHtml + flowTableHtml + '</div>' : '') +
        provHtml +
      '</div>';

    /** @type {NodeListOf<HTMLInputElement>} */ (container.querySelectorAll('.apt-reg-in')).forEach((el) => {
      const handler = () => {
        const idx = Number(el.getAttribute('data-apt-reg-i'));
        const key = el.getAttribute('data-apt-reg-k');
        if (!state.intentData || !Array.isArray(state.intentData.regulators) || !state.intentData.regulators[idx]) return;
        const target = state.intentData.regulators[idx];
        if (el.type === 'number') {
          const raw = el.value.trim();
          if (raw === '') delete target[key];
          else if (Number.isFinite(Number(raw))) target[key] = Number(raw);
        } else {
          target[key] = el.value.trim();
        }
        AppStore.patchIntent({ intentDirty: true });
        updateIntentToggleLabel();
      };
      el.addEventListener('change', handler);
      el.addEventListener('input', handler);
    });
  }

  function smartFillIntentDrawer() {
    if (!state.boardToken) return;
    let filledCount = 0;
    for (const [net, comps] of Object.entries(state.railRolesByNet || {})) {
      if (!Array.isArray(comps)) continue;
      const supply = /** @type {RailSupplyMetadata & unknown[]} */ (comps);
      if (supply._clearedSupply || supply.supplyEdit === '' || supply.supplyEdit === undefined) {
        supply._clearedSupply = false;
        supply._autoEstimatedSupply = true;
        filledCount += 1;
      }
      for (const c of comps) {
        if (!c || c.role !== 'sink') continue;
        if (c._clearedCurrent || c.current_a === '' || c.current_a == null) {
          c._clearedCurrent = false;
          c._autoEstimatedCurrent = true;
          filledCount += 1;
        }
        if (c._clearedLimit || c.limitEdit === '' || c.limitEdit === undefined) {
          c._clearedLimit = false;
          c._autoEstimatedLimit = true;
          filledCount += 1;
        }
        if (c._clearedWeight || c.weight === '' || c.weight == null) {
          c._clearedWeight = false;
          c._autoEstimatedWeight = true;
          filledCount += 1;
        }
      }
      hydrateRailRoleDefaults(net, comps);
    }
    for (const d of (state.devicePowers || [])) {
      if (!d || d.confirmed) continue;
      if (d.dissipation_w !== '' && d.dissipation_w != null && !d._autoEstimatedPower) continue;
      const estW = Number(d.estimated_dissipation_w);
      if (Number.isFinite(estW) && estW > 0) {
        d.dissipation_w = String(estW);
        d._autoEstimatedPower = true;
        filledCount += 1;
      }
    }
    if (filledCount > 0) {
      AppStore.patchIntent({ intentDirty: true });
      renderIntentDrawer();
      if (typeof syncRailProvenanceChips === 'function') syncRailProvenanceChips();
      showBanner('已补齐供电与负载参数，保留手动配置。', 'ok');
    } else {
      showBanner('没有可自动补齐的参数。', 'info');
    }
  }

  function ensureSmartFillIntentButton() {
    const toolbar = document.querySelector('#intentDrawer .intent-toolbar');
    if (!toolbar || $('btnSmartFillIntent')) return;
    const btn = document.createElement('button');
    btn.id = 'btnSmartFillIntent';
    btn.className = 'btn btn-xs';
    btn.type = 'button';
    btn.textContent = '智能填写全部';
    btn.title = '自动填入供电预算、下游负载估算电流与器件估算功耗（不覆盖已手动编辑的参数）';
    btn.onclick = smartFillIntentDrawer;
    const anchor = $('btnResetIntent');
    if (anchor && anchor.parentNode === toolbar) toolbar.insertBefore(btn, anchor);
    else toolbar.appendChild(btn);
  }

  let intentDrawerReturnFocus = null;
  let intentFullSheetOpen = false;
  let intentFullSheetTab = 'rails';
  let intentFullSheetBound = false;
  let intentFullTabsCtrl = null;

  function renderFullIntentSheet() {
    const sheet = $('intentFullSheet');
    const body = $('intentFullSheetBody');
    const toggleBtn = $('btnIntentFullMode');
    if (toggleBtn) {
      if (typeof toggleBtn.setAttribute === 'function') {
        toggleBtn.setAttribute('aria-expanded', String(intentFullSheetOpen));
      }
      toggleBtn.textContent = intentFullSheetOpen ? '收起完整意图 ▴' : '完整电源意图 ▾';
    }
    if (!sheet) return;
    sheet.hidden = !intentFullSheetOpen;
    if (!intentFullSheetOpen || !body) return;
    const tabsEl = $('intentFullTabs');
    if (intentFullTabsCtrl) {
      intentFullTabsCtrl.sync((tabBtn) => typeof tabBtn.getAttribute === 'function' && tabBtn.getAttribute('data-pi-subtab') === intentFullSheetTab);
    } else if (tabsEl && typeof tabsEl.querySelectorAll === 'function') {
      tabsEl.querySelectorAll('[data-pi-subtab]').forEach((tabBtn) => {
        const isAct = typeof tabBtn.getAttribute === 'function' && tabBtn.getAttribute('data-pi-subtab') === intentFullSheetTab;
        tabBtn.classList?.toggle?.('active', isAct);
        if (typeof tabBtn.setAttribute === 'function') {
          tabBtn.setAttribute('aria-selected', String(isAct));
          tabBtn.setAttribute('tabindex', isAct ? '0' : '-1');
        }
      });
    }
    if (typeof ManifestRulesIntent !== 'undefined' && ManifestRulesIntent && typeof ManifestRulesIntent.renderIntentView === 'function') {
      if (typeof ManifestRulesIntent.setSubTab === 'function') {
        ManifestRulesIntent.setSubTab(intentFullSheetTab);
      }
      ManifestRulesIntent.renderIntentView(body, {});
    }
  }

  function bindIntentFullSheetOnce() {
    if (intentFullSheetBound) return;
    const btnToggle = $('btnIntentFullMode');
    const tabsEl = $('intentFullTabs');
    const btnSaveFull = $('btnSaveFullIntent');
    if (!btnToggle && !tabsEl && !btnSaveFull) return;
    intentFullSheetBound = true;
    if (btnToggle && typeof btnToggle.addEventListener === 'function') {
      btnToggle.addEventListener('click', () => {
        intentFullSheetOpen = !intentFullSheetOpen;
        if (intentFullSheetOpen && typeof ManifestRulesIntent !== 'undefined' && ManifestRulesIntent && typeof ManifestRulesIntent.resetIntentDraftFromState === 'function') {
          if (!ManifestRulesIntent.isDirty()) ManifestRulesIntent.resetIntentDraftFromState();
        }
        renderFullIntentSheet();
      });
    }
    if (tabsEl && typeof tabsEl.querySelectorAll === 'function') {
      if (typeof EDS !== 'undefined' && EDS && typeof EDS.attachTablist === 'function') {
        intentFullTabsCtrl = EDS.attachTablist(tabsEl, {
          tabSelector: '[data-pi-subtab]',
          isSelected: (tabBtn) => tabBtn.getAttribute('data-pi-subtab') === intentFullSheetTab,
          onSelect: (tabBtn) => {
            intentFullSheetTab = tabBtn.getAttribute('data-pi-subtab') || 'rails';
            renderFullIntentSheet();
          },
        });
      }
      tabsEl.querySelectorAll('[data-pi-subtab]').forEach((tabBtn) => {
        if (typeof tabBtn.addEventListener !== 'function') return;
        tabBtn.addEventListener('click', () => {
          intentFullSheetTab = tabBtn.getAttribute('data-pi-subtab') || 'rails';
          renderFullIntentSheet();
        });
      });
    }
    if (btnSaveFull && typeof btnSaveFull.addEventListener === 'function') {
      btnSaveFull.addEventListener('click', async () => {
        if (typeof ManifestRulesIntent === 'undefined' || !ManifestRulesIntent || typeof ManifestRulesIntent.saveIntentIfDirty !== 'function') return;
        try {
          const res = await ManifestRulesIntent.saveIntentIfDirty();
          if (res && res.saved) {
            if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
              EpConfigBus.emitChange(res.changedDomains || ['power_intent'], { source: 'intent_drawer_full' });
            }
            renderIntentDrawer();
            showBanner('已保存完整电源意图配置。', 'ok');
          } else {
            showBanner('完整电源意图暂无未保存修改。', 'info');
          }
        } catch (err) {
          showErrorBanner(err, '保存完整电源意图失败');
        }
      });
    }
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('keydown', (ev) => {
        if (ev.key !== 'Escape' || !state.intentOpen) return;
        if ($('rulesModalBackdrop')?.classList?.contains('open')) return;
        if ($('edsConnectBackdrop')?.classList?.contains('open')) return;
        if ($('edsConfirmBackdrop')?.classList?.contains('open')) return;
        ev.preventDefault();
        ev.stopPropagation();
        closeIntentDrawer({ restoreFocus: true });
      });
    }
  }

  function openIntentDrawer(opts) {
    const o = opts && typeof opts === 'object' ? opts : {};
    if (!state.intentOpen) {
      intentDrawerReturnFocus = o.returnFocus || (typeof document !== 'undefined' ? document.activeElement : null) || $('btnIntentToggle');
    } else if (o.returnFocus) {
      intentDrawerReturnFocus = o.returnFocus;
    }
    AppStore.patchIntent({ intentOpen: true });
    $('intentDrawer')?.classList?.add('show');
    if (typeof EDS !== 'undefined' && EDS?.SpotlightGuide?.isActive?.()) {
      EDS.SpotlightGuide.dismiss(false);
    }
    if (o.fullSheet || o.subTab) {
      intentFullSheetOpen = true;
      if (o.subTab && o.subTab !== 'ambient') {
        intentFullSheetTab = String(o.subTab);
      }
      if (typeof ManifestRulesIntent !== 'undefined' && ManifestRulesIntent && typeof ManifestRulesIntent.resetIntentDraftFromState === 'function') {
        if (!ManifestRulesIntent.isDirty()) ManifestRulesIntent.resetIntentDraftFromState();
      }
    }
    updateIntentToggleLabel();
    renderIntentDrawer();
    if (typeof PhysicsPanel !== 'undefined' && PhysicsPanel && typeof PhysicsPanel.drawer === 'function') {
      PhysicsPanel.drawer('intentDrawer', true);
    }
    if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
    $('intentDrawer')?.scrollIntoView?.({ block: 'nearest' });
  }

  function closeIntentDrawer(opts) {
    const o = opts && typeof opts === 'object' ? opts : {};
    if (!state.intentOpen) return;
    AppStore.patchIntent({ intentOpen: false });
    $('intentDrawer')?.classList?.remove('show');
    updateIntentToggleLabel();
    if (typeof PhysicsPanel !== 'undefined' && PhysicsPanel && typeof PhysicsPanel.drawer === 'function') {
      PhysicsPanel.drawer('intentDrawer', false);
    }
    if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
    const target = intentDrawerReturnFocus || $('btnIntentToggle');
    intentDrawerReturnFocus = null;
    if (o.restoreFocus !== false && target && target.isConnected !== false && typeof target.focus === 'function') {
      try { target.focus(); } catch (_e) {}
    }
  }

  function renderIntentDrawer() {
    ensureSmartFillIntentButton();
    bindIntentFullSheetOnce();
    const smartFill = /** @type {HTMLButtonElement} */ ($('btnSmartFillIntent'));
    if (smartFill) smartFill.disabled = !state.boardToken;
    renderAutoPowerTreeSummary();
    renderRoleEditor();
    renderDevicePowerEditor();
    renderFullIntentSheet();
    updateIntentToggleLabel();
  }

