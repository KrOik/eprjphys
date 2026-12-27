  const ThermalStudy = (() => {
    const esc = escapeHtml;
    const thInput = id => /** @type {HTMLInputElement} */ ($(id));
    const fmt = (n, digits=1) => Number.isFinite(n) ? n.toFixed(digits) : '—';
    const checked = on => on ? 'checked' : '';
    const option = (value, text) => `<option value="${esc(value)}">${esc(text)}</option>`;
    const line = (title, value) => `<div class="th-line"><span>${title}</span><b class="th-mono">${value}</b></div>`;
    const temp = v => Number.isFinite(v) ? fmt(v)+' °C' : '—';
    const watt = (v, digits=4) => Number.isFinite(v) ? fmt(v,digits)+' W' : '—';
    const rthPair = (jb, jc) => (Number.isFinite(jb) || Number.isFinite(jc)) ? fmt(jb)+' / '+fmt(jc)+' K/W' : '—';
    const amps = v => Number.isFinite(v) ? fmt(v,3)+' A' : '—';
    const hasRatings = r => Array.isArray(r?.rating_violations) && Array.isArray(r?.review_reasons);
    const deltaTemp = v => Number.isFinite(v) ? fmt(v,3)+' °C' : '—';
    const pitchText = v => Number.isFinite(v) ? String(Number(v.toPrecision(5)))+' mm' : '—';
    function meshVerified(data) {
      return data.mesh_converged===true && data.mesh_history?.length>=2 &&
        Number.isFinite(data.mesh_reference_mm) && Number.isFinite(data.mesh_delta_c) &&
        Number.isFinite(data.mesh_tolerance_c) && data.mesh_delta_c<=data.mesh_tolerance_c;
    }
    // Leave the selected field and its heat flows intact. Device labels and margins
    // use the finest available estimate, while errors on either grid remain visible.
    function deviceReading(row) {
      const fine=row.mesh_reference_temp_c;
      if (!Number.isFinite(fine)) return row;
      const junction=Number.isFinite(row.junction_temp_c);
      const selectedTemp=junction ? row.junction_temp_c : row.board_temp_c;
      const limit=row.tj_max_c;
      return {...row, selected_temp_c:selectedTemp,
        [junction?'junction_temp_c':'board_temp_c']:fine,
        margin_c:Number.isFinite(limit) ? limit-fine : null,
        over_temp:row.over_temp || row.margin_c<0 || (Number.isFinite(limit) && fine>limit)};
    }
    function meshReport() {
      const panel=$('thMeshReport');
      panel.hidden=!result;
      if (!result) return;
      const history=result.mesh_history || [];
      const ok=meshVerified(result);
      const label=ok?'网格已收敛':result.mesh_converged===false?'网格未收敛':'网格未复核';
      const summary=panel.querySelector('summary');
      if (!summary) return;
      summary.className=ok?'':'th-warn';
      summary.textContent=[label,'温度图 '+pitchText(result.dx_mm),'最细 '+pitchText(result.mesh_reference_mm),
        '末两档最大温差 '+deltaTemp(result.mesh_delta_c),'容差 '+deltaTemp(result.mesh_tolerance_c),
        result.mesh_stop_reason].filter(Boolean).join(' · ');
      panel.querySelector('div').innerHTML=history.length
        ? '<table><thead><tr><th>网格间距</th><th>最高板温</th><th>最高结温</th><th>与上一档最大温差</th></tr></thead><tbody>'+
          history.map(step=>'<tr><td>'+pitchText(step.dx_mm)+'</td><td>'+temp(step.peak_temp_c)+'</td><td>'+
            temp(step.max_junction_temp_c)+'</td><td>'+deltaTemp(step.step_delta_c)+'</td></tr>').join('')+'</tbody></table>'
        : '<small>没有网格复核记录，结果仅供参考。</small>';
    }
    function violations(r) {
      const reasons=[...(r.rating_violations || [])];
      if (reasons.length) return reasons;
      const exceeds=(value,limit)=>Number.isFinite(value) && Number.isFinite(limit) && value>limit+1e-9;
      if (r.over_temp || r.margin_c<0 || [r.tj_operating_max_c,r.tj_abs_max_c,r.tj_max_c].some(t=>exceeds(r.junction_temp_c,t))) reasons.push('结温超限');
      if (exceeds(r.power_w,r.pd_max_w)) reasons.push('耗散功率超限');
      const current=r.pad_heat_only ? null : (r.output_current_a ?? get(r.refdes)?.spec.output_current_a ?? r.estimated_iout_a);
      if ([r.iout_max_a,r.iout_abs_max_a].some(i=>exceeds(current,i))) reasons.push('输出电流超限');
      return [...new Set(reasons)];
    }
    function parseConnectorConductances(strict = false) {
      if (!thInput('thConnectorCooling').checked) return null;
      const el = /** @type {HTMLInputElement | null} */ ($('thConnK'));
      const raw = String(el?.value || '').trim();
      if (!raw) return null;
      const out = {};
      const parts = raw.split(/[,;\n]+/).map(s => s.trim()).filter(Boolean);
      for (const token of parts) {
        const m = /^([A-Za-z0-9_.-]+)\s*[=:]\s*([+-]?\d+(?:\.\d+)?)$/.exec(token);
        if (!m) {
          if (strict) throw new Error('端子热导格式应为 位号=数值 (W/K)，例如 J1=0.08, USB1=0.12。');
          return undefined;
        }
        const ref = m[1].trim();
        const val = Number(m[2]);
        if (!ref || !Number.isFinite(val) || val < 0 || val > 10000) {
          if (strict) throw new Error('端子热导需在 0 ~ 10000 W/K 之间（' + token + '）。');
          return undefined;
        }
        out[ref] = val;
      }
      return Object.keys(out).length ? out : null;
    }
    function hasCalibratedConnectorConductance() {
      const parsed = parseConnectorConductances(false);
      return Boolean(parsed && typeof parsed === 'object' && Object.keys(parsed).length);
    }
    function globalReview() {
      if (!result) return [];
      const reasons=[];
      if (state.boardDirty) reasons.push('板卡已变更');
      if (resultStale) reasons.push('参数已修改（未重新计算）');
      if (!result.boundary_converged) reasons.push('边界迭代未收敛');
      if (result.feedback_converged===false || (result.feedback_converged!==true && thInput('thJoule').checked)) reasons.push('电热反馈未收敛');
      if (thInput('thConnectorCooling').checked && !hasCalibratedConnectorConductance()) reasons.push('端子散热为估算值');
      if (!meshVerified(result)) reasons.push(result.mesh_converged===false?'自适应网格未收敛':'网格复核未完成');
      if (!Number.isFinite(result.heat_balance_error_w) || Math.abs(result.heat_balance_error_w)>Math.max(1e-7,1e-4*result.total_thermal_power_w)) reasons.push('热收支未核实');
      if (result.legacyRatings) reasons.push('引擎缺少额定值校核，请更新配套引擎');
      return reasons;
    }
    function review(r) {
      const reasons=[...(r.review_reasons || [])];
      if (r.pad_heat_only) return [...reasons,'焊盘热源仅校核板温，不能验证实际结温'];
      if (!r.rating_source) reasons.push('额定值来源待核对');
      if (!Number.isFinite(r.mesh_reference_temp_c) || !Number.isFinite(r.mesh_delta_c)) reasons.push('缺少器件网格复核值');
      if (r.thermal_source==='user' && !r.thermal_model_source?.trim()) reasons.push('手动热阻缺少标定依据');
      else if (!['user','datasheet_catalog'].includes(r.thermal_source) && !r.thermal_model_source?.trim()) reasons.push('热参数依据待核对');
      if (get(r.refdes)?.preset) reasons.push('功耗为预设或估算值');
      if (!Number.isFinite(r.margin_c) || !Number.isFinite(r.junction_temp_c)) reasons.push('结温或温限未知');
      return reasons;
    }
    function status(row) {
      if (!row) return ['待确认','th-warn'];
      if (violations(row).length) return [row.over_temp || row.margin_c<0 ? '超温':'超限','th-error'];
      if (row.pad_heat_only) return ['仅板温','th-warn'];
      if (globalReview().length || review(row).length) return ['待核对','th-warn'];
      return row.margin_c<10 ? ['裕量偏低','th-warn'] : ['已核项通过','th-good'];
    }
    function ldoPower(d,current) {
      const {vin_v:vin,vout_v:vout,iq_a:iq}=d;
      if (![current,vin,vout,iq].every(Number.isFinite) || vin<=vout || vout<=0 || iq<0) return null;
      return Number(((vin-vout)*current+vin*iq).toPrecision(10));
    }
    // Generic thermal study state (board-specific DAPLINK presets removed).
    let scene, catalog, view, owner, controller, result, selected, signature, jouleKey;
    let resistance = null, baseline = null, resultStale = false;
    /** @type {ReturnType<typeof setTimeout> | null} */
    let solveTimer = null;
    let lastSolveElapsedMs = 0, userToggledAutoSolve = false;
    let devices=[], defaults=[], packages=new Map(), face=0;
    let filter='all', table='rank', busy=false, loadFailed=false, userEditedJouleCurrent=false, revision=0, net;
    const STATUS_LABELS = {
      exact_mpn_verified: '精确料号已核',
      family_matched_suffix_unknown: '系列匹配(后缀未核)',
      footprint_only_unknown_mpn: '仅封装(料号未知)',
      conflict: '存在冲突',
      dnp_or_mechanical: '非热源/机械件',
      datasheet_operating_point: '手册工况',
      circuit_derived: '电源树推导',
      user_manual: '用户手动',
      assumed_scenario_only: '假设情景(估算)',
      zero_non_heat_source: '确认零发热',
      manufacturer_verified: '原厂2R已核',
      theta_ja_only_no_2r: '仅θJA(禁拆2R)',
      template_estimate: '通用模板估算',
      pad_heat_only: '仅焊盘热流',
      passive_body_model: '无源件本体',
      suffix_verified_operating: '后缀工作温限已核',
      abs_max_only: '仅绝对最大温限',
      template_default_estimate: '模板默认估算',
      passive_rating_verified: '被动件温限已核',
      ansys_independent_verified: 'Ansys独立已验',
      mesh_converged_only: '仅网格收敛',
      sanity_checked: '规则已检',
      unverified: '未验证',
      failed: '验证失败',
      unknown: '未知',
    };
    const TEMP_TYPE_LABELS = {
      junction: '结温上限',
      body: '本体温限',
      terminal: '端子温限',
      hotspot: '热点温限',
      winding: '绕组温限',
      core: '磁芯温限',
      ambient: '环境温限',
    };
    const root = () => $('thermalStudy');
    const active = () => !root().hidden;
    const current = () => boardSceneKey(state.boardToken);
    const inBoard = () => active() && owner===current();
    const here = () => inBoard() && !state.boardDirty;
    const get = ref => devices.find(d=>d.ref===ref);
    const reading = ref => Array.isArray(result?.devices) ? result.devices.find(r=>r?.refdes===ref) : undefined;
    const bottom = d => (scene?.layers?.length || 0)>1 && d?.layer===scene.layers.at(-1)?.name;
    const bottomIdx = () => Math.max(0, (scene?.layers?.length || 1) - 1);
    const layerIdxOf = layerName => {
      const idx = (scene?.layers || []).findIndex(l => l && l.name === layerName);
      return idx >= 0 ? idx : (bottom({ layer: layerName }) ? bottomIdx() : 0);
    };
    const side = d => bottom(d) ? '底层' : '顶层';
    const fmtSigned = (v, digits=1) => Number.isFinite(v) ? ((v > 0 ? '+' : '') + v.toFixed(digits)) : '—';
    const fmtDeltaHtml = (cur, base, lowerIsBetter=true, digits=1) => {
      if (!Number.isFinite(cur) || !Number.isFinite(base)) return '';
      const d = cur - base;
      const cls = Math.abs(d) < 0.05 ? '' : ((lowerIsBetter ? d < 0 : d > 0) ? 'th-good' : 'th-error');
      return `<span class="th-delta ${cls}">(${d > 0 ? '+' : ''}${d.toFixed(digits)})</span>`;
    };
    function resolveDefaultAmbientC() {
      const advEl = /** @type {HTMLInputElement | null} */ ($('phyAdvAmbientTempC'));
      const rawStr = String(advEl?.value || '').trim();
      const rawAmb = Number(rawStr);
      if (rawStr !== '' && Number.isFinite(rawAmb)) return rawAmb;
      const intentAmb = Number(state.intentData?.ambient_temp_c ?? 25);
      return Number.isFinite(intentAmb) ? intentAmb : 25;
    }
    function syncAmbientToPhysics() {
      const amb = $('thAmbient')?.valueAsNumber;
      if (!Number.isFinite(amb) || amb < -40 || amb > 150) return;
      const advEl = /** @type {HTMLInputElement | null} */ ($('phyAdvAmbientTempC'));
      if (advEl && (String(advEl.value ?? '').trim() === '' || Number(advEl.value) !== amb)) {
        advEl.value = String(amb);
        state.paramsEditedSinceSolve = true;
        if (typeof syncPhysicsParamStaleTag === 'function') syncPhysicsParamStaleTag();
      }
    }
    function captureBaseline(data) {
      if (!data) return null;
      const finestPeak = data.mesh_history?.at(-1)?.peak_temp_c ?? data.peak_temp_c;
      const rows = data.devices || [];
      const junctions = rows.filter(r => Number.isFinite(r.junction_temp_c)).sort((a, b) => b.junction_temp_c - a.junction_temp_c);
      const margins = rows.filter(r => Number.isFinite(r.margin_c)).sort((a, b) => a.margin_c - b.margin_c);
      const icMargins = margins.filter(r => !r.is_passive);
      const worst = icMargins[0] || margins[0];
      const devMap = new Map(rows.map(r => [r.refdes, {
        board_temp_c: r.board_temp_c,
        junction_temp_c: r.junction_temp_c,
        margin_c: r.margin_c,
        power_w: r.power_w,
      }]));
      return {
        peak_temp_c: finestPeak,
        max_junction_temp_c: junctions[0]?.junction_temp_c ?? null,
        lowest_margin_c: worst?.margin_c ?? null,
        total_power_w: data.device_power_w,
        ambient_c: data.solved_ambient_c,
        devices: devMap,
      };
    }
    const enabled = () => devices.filter(d=>d.enabled);
    const intentKey = () => JSON.stringify(state.devicePowers);
    const hoverAttr = v => Number.isFinite(v) ? ` data-hover-temp="${v}"` : '';
    const activeVoltageV = () => {
      const v = $('inputVoltage')?.valueAsNumber;
      if (Number.isFinite(v) && v > 0) return v;
      const sv = Number(state.analysis?.summary?.voltage_v ?? state.analysis?.summary?.nominal_voltage_v);
      return Number.isFinite(sv) && sv > 0 ? sv : 3.3;
    };
    const fallbackCurrentA = () => {
      const raw = String($('inputCurrent')?.value || '').trim();
      if (raw && Number.isFinite(Number(raw)) && Number(raw) > 0) return raw;
      const solved = Number(state.analysis?.summary?.current_a);
      return Number.isFinite(solved) && solved > 0 ? String(solved) : '';
    };
    const currentJouleKey = () => JSON.stringify([net, $('thCurrent')?.value, activeVoltageV(), trialPorts()]);

    // Use active boundary overrides from the current power intent.
    function trialPorts() {
      const {source_refs,sink_refs,sink_currents,sink_weights}=getActiveBoundaryOverrides(net);
      return {source_refs,sink_refs,sink_currents,sink_weights};
    }
    const message = (s='',cls='') => {
      $('thStatus').textContent=s; $('thStatus').className=cls; $('thStatus').hidden=!s;
    };
    function clearSolveTimer() {
      if (solveTimer !== null) {
        clearTimeout(solveTimer);
        solveTimer = null;
      }
    }
    function setCancelVisible(show) {
      const cancelBtn = /** @type {HTMLButtonElement | null} */ ($('thCancel'));
      if (cancelBtn) {
        cancelBtn.hidden = !show;
        cancelBtn.disabled = !show;
      }
    }
    function invalidate() {
      revision++;
      clearSolveTimer();
      controller?.abort();
      controller=null;
      if (resistance) resistance.pending=false;
      unlockTemperature();
    }
    function unlockTemperature() {
      busy=false;
      $('thSolve').textContent='▶ 快速热检';
      $('thSolve').disabled=false;
      setCancelVisible(false);
      root().removeAttribute('aria-busy');
    }
    function cancelSolve() {
      if (!busy && !solveTimer && resistance?.pending && result?.mesh_pending) {
        invalidate();
        refreshResistance();
        message('已暂停网格复核，保留所选网格温度场。','th-warn');
        return;
      }
      if (!busy && !solveTimer) return;
      invalidate();
      resultStale = Boolean(result);
      view?.setHoverTemp?.(null);
      message(result ? '已取消本次热检求解，当前保留上次温度场（参数未重算）。' : '已取消本次热检求解。', 'th-warn');
      render();
    }
    function changed(hint='参数已修改，点击「快速热检」更新温度场。', keepResult=false) {
      invalidate();
      if (keepResult && result) {
        resultStale = true;
      } else {
        result=null;
        resistance=null;
        resultStale=false;
      }
      view?.setHoverTemp?.(null);
      message(hint,'th-warn');
    }
    function scheduleSolve(delayMs=350) {
      if (!here() || !scene) return;
      invalidate();
      const ticket = revision;
      resultStale = Boolean(result);
      if (resistance) refreshResistance();
      busy = true;
      $('thSolve').textContent = '求解中…';
      $('thSolve').disabled = true;
      setCancelVisible(true);
      root().setAttribute('aria-busy', 'true');
      solveTimer = setTimeout(() => {
        solveTimer = null;
        if (ticket === revision && here() && scene) solve();
      }, delayMs);
    }
    const DEFAULT_HS = { finDensity: 4.0, conductivity: 200, finHeightMm: 6.0 };
    const AIR_SIDE_LABELS = { both: '双面吹风', top: '仅顶面', bottom: '仅底面' };
    const optNum = id => {
      const el = $(id);
      if (!el) return null;
      const raw = String(el.value ?? '').trim();
      if (!raw) return null;
      const v = Number(raw);
      return Number.isFinite(v) ? v : NaN;
    };
    function effectiveHeatsinkConvH(d) {
      const conv = $('thConvection')?.value || 'horizontal';
      const isBot = d ? bottom(d) : false;
      const radH = $('thRadiation')?.checked ? 5.5 * Math.max(0, Math.min(1, Number($('thEmissivity')?.value ?? 0.85) || 0.85)) : 0;
      if (conv === 'forced') {
        const airSide = $('thAirSide')?.value || 'both';
        const sideForced = airSide === 'both' || (isBot ? airSide === 'bottom' : airSide === 'top');
        const manualH = optNum(isBot ? 'thHBot' : 'thHTop');
        if (manualH != null && Number.isFinite(manualH) && manualH > 0) return manualH + radH;
        if (sideForced) {
          const u = Math.max(0.01, Number($('thWind')?.valueAsNumber) || 1.5);
          return (14 + 14 * Math.pow(u, 0.72)) + radH;
        }
      }
      return (conv === 'vertical' ? 14 : 12) + radH;
    }
    function estimateHeatsinkRth(d, finDensity, conductivity, finHeightMm) {
      const nf = Math.max(0.5, Math.min(25, Number(finDensity) || DEFAULT_HS.finDensity));
      const k = Math.max(1, Math.min(500, Number(conductivity) || DEFAULT_HS.conductivity));
      const hMm = Math.max(1, Math.min(80, Number(finHeightMm) || DEFAULT_HS.finHeightMm));
      const baseW = Math.max(14, Number(d?.w) || 14);
      const baseL = Math.max(14, Number(d?.h) || 14);
      const pitchMm = 10 / nf;
      const finThickMm = Math.min(0.38 * pitchMm, 0.9);
      const gapMm = Math.max(0.25, pitchMm - finThickMm);
      const finCount = Math.max(2, Math.round((baseW * nf) / 10));
      const hRaw = effectiveHeatsinkConvH(d);
      const forcedActive = $('thConvection')?.value === 'forced';
      // Narrow inter-fin gaps choke natural buoyancy airflow; forced air penetrates tighter fins.
      const chokeGapMm = forcedActive ? 0.9 : 2.2;
      const channelFactor = gapMm / (gapMm + chokeGapMm * 0.45);
      const hEff = Math.max(4, hRaw * channelFactor);
      const finH = hMm * 1e-3;
      const finT = Math.max(0.15, finThickMm) * 1e-3;
      const m = Math.sqrt((2 * hEff) / (k * finT));
      const mH = m * finH;
      const eta = mH > 1e-4 ? Math.tanh(mH) / mH : 1.0;
      const finAreaM2 = finCount * (2 * hMm * baseL + finThickMm * baseL) * 1e-6;
      const baseAreaM2 = baseW * baseL * 1e-6;
      const unfinAreaM2 = Math.max(0.15 * baseAreaM2, (baseW - finCount * finThickMm) * baseL * 1e-6);
      const effAreaM2 = unfinAreaM2 + eta * finAreaM2;
      const rConv = 1 / Math.max(1e-6, hEff * effAreaM2);
      const rTim = 0.00025 / (1.8 * baseAreaM2);
      return Number(Math.max(0.5, Math.min(200, rConv + rTim)).toFixed(1));
    }
    function syncAutoHeatsinkRth() {
      for (const d of devices) {
        const s = d?.spec;
        if (!s || !(Number(s.heatsink_rth_c_per_w) > 0) || s.heatsink_rth_manual) continue;
        s.heatsink_rth_c_per_w = estimateHeatsinkRth(
          d,
          s.heatsink_fin_density_per_cm ?? DEFAULT_HS.finDensity,
          s.heatsink_conductivity_w_per_mk ?? DEFAULT_HS.conductivity,
          s.heatsink_fin_height_mm ?? DEFAULT_HS.finHeightMm,
        );
      }
    }
    function getHeatsinkInfo(d, row) {
      const spec = d && d.spec;
      if (!spec || spec.pad_heat_only || !(Number(spec.heatsink_rth_c_per_w) > 0)) return null;
      const rth = Number(spec.heatsink_rth_c_per_w);
      const finDensity = Number(spec.heatsink_fin_density_per_cm) > 0 ? Number(spec.heatsink_fin_density_per_cm) : DEFAULT_HS.finDensity;
      const conductivity = Number(spec.heatsink_conductivity_w_per_mk) > 0 ? Number(spec.heatsink_conductivity_w_per_mk) : DEFAULT_HS.conductivity;
      const finHeightMm = Number(spec.heatsink_fin_height_mm) > 0 ? Number(spec.heatsink_fin_height_mm) : DEFAULT_HS.finHeightMm;
      const topW = Number.isFinite(row?.heat_to_top_w) ? Number(row.heat_to_top_w) : NaN;
      const totalW = Number.isFinite(row?.power_w) && row.power_w > 0 ? Number(row.power_w) : Number(spec.dissipation_w || 0);
      const ratioPct = Number.isFinite(topW) && totalW > 0 ? (topW / totalW) * 100 : NaN;
      return { rth, finDensity, conductivity, finHeightMm, topW, totalW, ratioPct };
    }
    function heatsinkTooltipText(hs) {
      if (!hs) return '';
      return '散热器片 · 片密度 ' + fmt(hs.finDensity, 1) + ' 片/cm · 热导率 ' + fmt(hs.conductivity, 0) +
        ' W/(m·K) · 鳍高 ' + fmt(hs.finHeightMm, 1) + ' mm · 热阻 ' + fmt(hs.rth, 1) + ' K/W' +
        (Number.isFinite(hs.ratioPct) ? ' · 散热率 ' + fmt(hs.ratioPct, 1) + '% (' + fmt(hs.topW, 3) + ' W)' : '');
    }
    function canSolve() {
      if (!scene || !here()) return false;
      const amb = $('thAmbient').valueAsNumber;
      if (!Number.isFinite(amb) || amb < -40 || amb > 150) return false;
      const emis = $('thEmissivity') ? $('thEmissivity').valueAsNumber : 0.85;
      if (!Number.isFinite(emis) || emis < 0 || emis > 1) return false;
      if ($('thConvection').value === 'forced') {
        const airLen = optNum('thAirLen');
        if (airLen != null && (!Number.isFinite(airLen) || airLen < 1 || airLen > 2000)) return false;
        const hTop = optNum('thHTop');
        const hBot = optNum('thHBot');
        for (const hv of [hTop, hBot]) {
          if (hv != null && (!Number.isFinite(hv) || hv < 1 || hv > 2000)) return false;
        }
        const hasManualH = (hTop != null && Number.isFinite(hTop)) || (hBot != null && Number.isFinite(hBot));
        const wind = optNum('thWind');
        if (hasManualH) {
          if (wind != null && (!Number.isFinite(wind) || wind < 0 || wind > 50)) return false;
        } else {
          if (!Number.isFinite(wind) || wind <= 0 || wind > 50) return false;
        }
      }
      if (thInput('thConnectorCooling').checked) {
        const parsedConn = parseConnectorConductances(false);
        if (parsedConn === undefined) return false;
      }
      const activeDevs = enabled();
      if (activeDevs.some(d => !(d.spec.dissipation_w > 0))) return false;
      const joule = thInput('thJoule').checked;
      if (!activeDevs.length && !joule) return false;
      if (joule && (!net || !($('thCurrent').valueAsNumber > 0))) return false;
      return true;
    }
    function isPowerShuntResistor(ref, val, fp) {
      if (/^R[-_]?S(?:H(?:UNT)?|ENSE|NS)\d*$/i.test(ref)) return true;
      if (!/^(?:R\d+|R_[A-Z0-9_]+)$/i.test(ref)) return false;
      if (/^0+(?:\.0+)?\s*(?:R|Ω|OHM)?$/i.test(val)) return false;
      // Reject kΩ / MΩ / GΩ resistors even in large 1210/2512 packages.
      if (/(?:\d|\.)\s*[kKMG](?:Ω|R|ohm|OHM|\b)/.test(val)) return false;
      if (/SHUNT|SENSE|ALLOY|康铜|锰铜|采样|水泥|铝壳/i.test(fp+' '+val)) return true;
      // Case-sensitive 'm' for milliohm so '1MΩ' is never treated as 1 mΩ.
      if (/^(?:[1-9]\d*(?:\.\d+)?|0\.\d*[1-9]\d*)\s*m(?:R|Ω|ohm|OHM)$/.test(val)) return true;
      if (/^R0\d*[1-9]\d*$/i.test(val)) return true;
      if (/^0\.(?:0\d*[1-9]|[1-4]\d*|50*)\s*(?:R|Ω|ohm)?$/i.test(val)) return true;
      if (/^(?:0\.\d*[1-9]\d*|1(?:\.0+)?)\s*(?:R|Ω|ohm)$/i.test(val) &&
          /(?:^|[^0-9])(?:1210|1812|2010|2512|2725|2728|3920|4527)(?:$|[^0-9])/.test(fp+' '+val)) return true;
      if (/\b(?:[1-9]\d*|\d+\.5|0\.5)\s*W\b/i.test(val)) return true;
      return false;
    }
    function isPowerDiode(ref, val, fp, fam) {
      if (/^(?:BR|DB|RECT)\d+/i.test(ref)) return true;
      if (!/^D\d+/i.test(ref)) return false;
      const pkg = fam+' '+fp;
      // Multi-pin small-outline diode arrays (SOT-23-5/6, SOT-363, SOT-563, SC-70, DFN-6/10) are ESD/signal arrays.
      if (/(?:SOT-?(?:23-[56]|353|363|563|143)|SC-?70|DFN-?(?:6|8|10|2510)|UDFN)/i.test(pkg)) return false;
      if (/(?:^|[^A-Z0-9])(?:SS[1-5]\d|SK[1-5]\d|SB[1-5]\d\d|B581[7-9]|1N581[7-9]|1N582[0-2]|1N400[1-7]|1N540\d|MBR\d+|SBR\d+|SR[1-5]\d\d|ES[1-5][A-Z]|US[1-5][A-Z]|RS[1-5][A-Z]|M[1-7](?:$|[^A-Z0-9])|S[1-5]M|B[2-5]40|PMEG\d+|PDS\d+|STPS\d+|C3D\d+)/i.test(val)) return true;
      if (/(?:^|[\s_./-])(?:SMA|SMB|SMC|DO-?214|SOD-?128|TO-?252|TO-?263|TO-?220|TO-?247|TO-?277|DPAK|D2PAK|PDFN|PowerDI|MBS|MBF|ABS|KBP|GBU|KBJ)(?:$|[\s_./-\d])/i.test(pkg)) return true;
      return false;
    }
    function thProvPill(source, confidence, basis, extraLabel) {
      if (typeof EpProvenance !== 'undefined' && EpProvenance && typeof EpProvenance.pillHtml === 'function') {
        return EpProvenance.pillHtml({ source, confidence, basis }, extraLabel ? { label: extraLabel } : {});
      }
      const src = String(source || '').trim().toLowerCase();
      if (!src && !extraLabel) return '';
      const map = {
        user: ['手动', 'ep-prov-user'],
        datasheet_catalog: ['手动校验', 'ep-prov-datasheet'],
        power_tree_derived: ['功率树', 'ep-prov-derived'],
        package_template: ['封装估算', 'ep-prov-assumed'],
        heuristic_default: ['默认试算', 'ep-prov-assumed'],
      };
      const [lbl, cls] = map[src] || [extraLabel || '默认试算', 'ep-prov-assumed'];
      const title = ['来源：' + lbl, basis || ''].filter(Boolean).join(' · ');
      return '<span class="ep-prov-pill ' + cls + '" title="' + esc(title) + '">' + esc(extraLabel || lbl) + '</span>';
    }
    function groupOf(c) {
      const ref = String(c.ref || '').trim();
      const val = String(c.value || '').trim();
      const fp = String(c.footprint || '').trim();
      const fam = String(c.family || '').trim();
      const role = String(c.role || '').trim().toLowerCase();
      const roleLabelZh = String(c.role_label_zh || '').trim();
      const meta = val+' '+fp;
      if (c.is_passive_protection===true || ['protection','esd','esd_protection','tvs','led','connector','capacitor','resistor','inductor','fuse','oscillator','test_point','non_heat_source','signal_diode','passive_signal'].includes(role)) {
        return '其他器件';
      }
      if (roleLabelZh && role !== 'other') return roleLabelZh;
      if (role==='shunt_resistor') return '功率电阻';
      if (role==='load_switch') return '负载开关';
      if (role==='ldo') return 'LDO 稳压器';
      if (role==='dcdc' || role==='switcher' || role==='power_regulator') return 'DC-DC 稳压器';
      if (role==='charger_pmic' || role==='charger') return '充电 / PMIC';
      if (role==='motor_gate_driver' || role==='motor_driver' || role==='gate_driver') return '电机 / 栅极驱动';
      if (role==='mosfet') return '功率管';
      if (role==='power_diode') return '功率二极管';
      if (role==='mcu' || role==='mcu_soc') return '主控 MCU';
      if (role==='eth_phy' || role==='usb_bridge' || role==='transceiver') return '通信 / 接口 IC';
      if (role==='analog_adc_dac' || role==='opamp_vref' || role==='audio') return '模拟 / 音频 IC';
      if (role==='rf_wireless') return '射频 / 无线';
      if (role==='memory') return '存储芯片';
      if (role==='sensor') return '传感器';
      // Exclude connectors, headers, switches, test points, crystals, fuses, mounting holes & fiducials.
      if (/^(?:J|P|CN|CON|USB|HDR|H|JP|SW|KEY|BTN|K|TP|MH|M|ANT|BT|BAT|BZ|LS|SPK|X|Y|XTAL|F|FB|FID)\d*$/i.test(ref)) return '其他器件';
      if (/(?:^|[\s_./-])(?:HDR|CONN|USB|TYPE-?C|RJ45|FPC|FFC|B2B|SMA-?K|MICRO-?SD|TF-?CARD|SIM|SW-?SMD|KEY-?SMD|TACT|TEST-?POINT|CRYSTAL|XTAL|OSC-?SMD|ANTENNA|BUZZER|HOLDER|MOUNT|FIDUCIAL)|测试点|排针|排母|按键|轻触开关|连接器|晶振/i.test(meta)) return '其他器件';
      // Exclude indicator LEDs (including LEDs designated D1..Dn).
      if (/^LED\d*/i.test(ref)) return '其他器件';
      if (/(?:^|[\s_./-])LED(?:\d|[\s_./-]|$)|发光二极管/i.test(meta) || /^(?:RED|GREEN|BLUE|YELLOW|WHITE|ORANGE|AMBER|RGB|IR|红|绿|蓝|黄|白|翠绿|橙)(?:[\s_-]*(?:LED|光|灯))?$/i.test(val)) return '其他器件';
      // Exclude ESD/TVS protection arrays, Zeners, and small-signal switching diodes.
      if (/(?:USBLC6|SRV05|PRTR5V|TPD\d|ESD|PESD|TVS|SMBJ|SMAJ|SMCJ|SMF\d|P6KE|1\.5KE|P4KE|RCLAMP|UCLAMP|SP05|IP42\d\d|NUP\d|AZC\d|CDSOT|SD\d{2}C)/i.test(meta)) return '其他器件';
      if (/^(?:1N4148|1N4448|LL4148|1SS\d+|BAV\d+|BAT54|BAT4[236]|BAS\d+|MMBD\d+|BZT52|MMBZ\d+|BZX\d+|1N47\d\d|2CW\d+|RB52\d|RB751)/i.test(val)) return '其他器件';
      // Genuine active & power heat sources.
      if (/^LDO\d*/i.test(ref) || /(?:AMS1117|LM1117|TLV1117|NCP1117|LD1117|XC62\d\d|ME62\d\d|HT7[35]\d\d|RT9013|RT9193|LP2985|LP5907|MIC52\d\d|MIC55\d\d|AP2112|AP73\d\d|TPS7[A0-9]\d+|MCP17\d\d|LM78\d\d|LM79\d\d|LM317|SPX3819|CJ62\d\d|MD53\d\d|SE85\d\d)/i.test(val)) return 'LDO 稳压器';
      if (/^(?:DC-?DC|BUCK|BOOST|PMU|PMIC)\d*/i.test(ref) || /(?:TPS5[46]\d+|TPS6[123]\d+|MP[12489]\d{3}|LM2596|LM2576|XL[1246]\d{3}|SY8[0123]\d\d|JW5\d{3}|MT2492|MT3608|ETA[1238]\d{3}|TLV62\d+|LMR[123]\d{4}|AOZ\d{4}|RT8\d{3}|BUCK|BOOST)/i.test(val)) return 'DC-DC 稳压器';
      if (/^(?:REG|VR|VREG)\d+/i.test(ref)) return '稳压器';
      if (/^MCU\d*/i.test(ref) || /^(?:STM32|GD32|CH32|AT32|APM32|CW32|HC32|MM32|ESP32|NRF52|RP2040|RP2350|LPC\d+|MK\d+|ATSAM|MSP430|TMS320|PIC\d+|ATMEGA|ATTINY)/i.test(val)) return '主控 MCU';
      if (/^(?:IC|U)\d+/i.test(ref)) return '集成电路';
      if (/^(?:MOS|Q)\d+/i.test(ref)) return '功率管';
      if (isPowerDiode(ref, val, fp, fam)) return '功率二极管';
      if (isPowerShuntResistor(ref, val, fp)) return '功率电阻';
      return '其他器件';
    }
    function buildDevices(data) {
      loadFailed=false;
      const parts=new Map((Array.isArray(scene?.components) ? scene.components : []).map(c=>[c.ref,c]));
      const saved=new Map((state.devicePowers || []).map(d=>[d.refdes,d]));
      const all=(Array.isArray(data?.components) ? data.components : []).filter(c=>parts.has(c.ref));
      packages=new Map((Array.isArray(data?.packages) ? data.packages : []).map(p=>[p.family,p]));
      catalog=all.map(c=>{
        const savedDevice=saved.get(c.ref);
        const d={...c, ...parts.get(c.ref), value:c.value, group:groupOf(c), ref:c.ref};
        const diss=Number(savedDevice?.dissipation_w);
        const estDiss=Number(c.estimated_dissipation_w);
        const hasSavedDiss = Number.isFinite(diss) && diss > 0;
        const hasSaved2R = Number(savedDevice?.theta_jb_c_per_w) > 0
          && Number(savedDevice?.theta_jc_c_per_w) > 0;
        const spec={...savedDevice,refdes:c.ref,package_family:savedDevice?.package_family || c.family || '',
          dissipation_w:hasSavedDiss ? diss : 0};
        if (!spec.thermal_model_source && savedDevice?.thermal_basis) {
          spec.thermal_model_source = String(savedDevice.thermal_basis);
        }
        if (c.pad_heat_only && !hasSaved2R && savedDevice?.pad_heat_only == null) {
          spec.pad_heat_only = true;
        }
        if (spec.theta_ja_c_per_w == null && Number.isFinite(Number(c.theta_ja)) && Number(c.theta_ja) > 0) {
          spec.theta_ja_c_per_w = Number(c.theta_ja);
        }
        if (spec.tj_max_c == null && Number.isFinite(Number(c.tj_max_c)) && Number(c.tj_max_c) > 0) {
          spec.tj_max_c = Number(c.tj_max_c);
        }
        if (scene.layers.some(l=>l.name===spec.layer)) d.layer=spec.layer;
        if (spec.heatsink_rth_c_per_w===0) spec.heatsink_rth_c_per_w=null;
        if (Number(spec.heatsink_rth_c_per_w) > 0 && savedDevice?.heatsink_rth_manual !== false) {
          spec.heatsink_rth_manual = true;
        }
        const name=c.value || c.family || (c.footprint || '').split('_')[0] || c.ref;
        return {...d,name,spec,enabled:spec.dissipation_w>0,assigned:hasSavedDiss,userEdited:hasSavedDiss,
          estimated_w:Number.isFinite(estDiss)&&estDiss>0?estDiss:0,
          power_source:hasSavedDiss ? 'user_manual' : (c.power_source || (Number.isFinite(estDiss)&&estDiss>0 ? 'power_tree_derived' : '')),
          power_confidence:c.power_confidence || '',
          power_basis:hasSavedDiss ? '用户手动设置 (user_manual)' : (c.power_basis || ''),
          thermal_source:c.thermal_source || (c.pad_heat_only ? 'pad_flux' : (c.family ? 'package_template' : '')),
          thermal_basis:c.thermal_basis || ''};
      });
      const candidates=catalog.filter(d=>d.assigned || d.estimated_w>0 || d.group!=='其他器件');
      for (const d of candidates) {
        if (d.assigned || d.userEdited || d.spec.dissipation_w > 0) continue;
        if (!(d.estimated_w > 0) || d.group==='其他器件') continue;
        d.spec.dissipation_w=d.estimated_w;
        d.enabled=true; d.preset=true;
      }
      defaults=candidates.sort((a,b)=>Number(b.enabled)-Number(a.enabled)
        || b.spec.dissipation_w-a.spec.dissipation_w
        || a.ref.localeCompare(b.ref,undefined,{numeric:true}));
      signature=intentKey();
      reset();
    }
    function reset() {
      invalidate();
      result=null; resistance=null; baseline=null; resultStale=false;
      lastSolveElapsedMs=0; userToggledAutoSolve=false; userEditedJouleCurrent=false;
      filter='all'; table='rank'; face=0;
      view?.setHoverTemp?.(null);
      devices=structuredClone(defaults);
      const hasPreset=devices.some(d=>d.preset);
      selected=devices.find(d=>d.enabled)?.ref || devices[0]?.ref;
      const te = (state.intentData && typeof state.intentData.thermal_env === 'object' && state.intentData.thermal_env) || null;
      $('thAmbient').value=String(resolveDefaultAmbientC());
      const teConv = te && ['horizontal', 'vertical', 'forced'].includes(String(te.convection || ''))
        ? String(te.convection) : 'horizontal';
      $('thConvection').value=teConv;
      const teWind = Number(te?.airflow_m_per_s);
      $('thWind').value=String(Number.isFinite(teWind) && teWind > 0 ? teWind : 1.5);
      if ($('thAirSide')) $('thAirSide').value=(te && ['both', 'top', 'bottom'].includes(String(te.airflow_side || ''))) ? String(te.airflow_side) : 'both';
      if ($('thAirLen')) $('thAirLen').value=(te && te.airflow_char_length_mm != null && Number.isFinite(Number(te.airflow_char_length_mm))) ? String(te.airflow_char_length_mm) : '';
      if ($('thHTop')) $('thHTop').value=(te && te.h_conv_top_w_per_m2k != null && Number.isFinite(Number(te.h_conv_top_w_per_m2k))) ? String(te.h_conv_top_w_per_m2k) : '';
      if ($('thHBot')) $('thHBot').value=(te && te.h_conv_bottom_w_per_m2k != null && Number.isFinite(Number(te.h_conv_bottom_w_per_m2k))) ? String(te.h_conv_bottom_w_per_m2k) : '';
      if ($('thEmissivity')) $('thEmissivity').value=(te && te.emissivity != null && Number.isFinite(Number(te.emissivity))) ? String(te.emissivity) : '0.85';
      const teConnMap = te && typeof te.connector_conductance_w_per_k === 'object' && te.connector_conductance_w_per_k
        ? Object.entries(te.connector_conductance_w_per_k).filter(([k, v]) => k && Number.isFinite(Number(v))).map(([k, v]) => `${k}=${v}`).join(', ')
        : '';
      if ($('thConnK')) /** @type {HTMLInputElement} */ ($('thConnK')).value=teConnMap;
      $('thPitch').value=$('dxSelect')?.value || '0.5';
      $('thCurrent').value=String(fallbackCurrentA());
      for (const id of ['thCopper','thVias']) /** @type {HTMLInputElement} */ ($(id)).checked=true;
      // First paint uses the selected pitch. Certification still requires
      // the server's full multi-grid check and its original tolerance.
      thInput('thMeshCheck').checked=false;
      thInput('thRadiation').checked = te && typeof te.radiation === 'boolean' ? te.radiation : true;
      thInput('thEdgeCooling').checked = te && typeof te.edge_cooling === 'boolean' ? te.edge_cooling : true;
      const autoEl = /** @type {HTMLInputElement | null} */ ($('thAutoSolve'));
      if (autoEl) autoEl.checked = true;
      thInput('thJoule').checked=false;
      thInput('thConnectorCooling').checked = Boolean(te && te.connector_cooling === true);
      syncAutoHeatsinkRth();
      view.fit();
      render();
      if (canSolve()) solve();
      else message(hasPreset?'已按电源树估算典型功耗。':'已识别板上发热候选器件。勾选器件并填写耗散功率，或开启当前网络焦耳热。');
    }
    function showDevice(ref, follow=true) {
      const d=get(ref);
      if (!d) return;
      selected=ref;
      if (follow) face=layerIdxOf(d.layer);
      if (filter==='on' && !d.enabled || filter==='pending' && d.spec.dissipation_w>0) filter='all';
      render();
      const hit=$('thList').querySelector('.active');
      if (hit) {
        const det=hit.closest('details');
        if (det) det.open=true;
        hit.scrollIntoView({block:'nearest'});
      }
      root().querySelector('.th-inspector').scrollTop=0;
    }
    function metrics() {
      const rows=result?.devices || [];
      const junctions=rows.filter(r=>Number.isFinite(r.junction_temp_c)).sort((a,b)=>b.junction_temp_c-a.junction_temp_c);
      const margins=rows.filter(r=>Number.isFinite(r.margin_c)).sort((a,b)=>a.margin_c-b.margin_c);
      const icMargins=margins.filter(r=>!r.is_passive);
      const passiveMargins=margins.filter(r=>r.is_passive);
      const hot=junctions[0];
      const worst=icMargins[0] || margins[0];
      const passiveWorst=passiveMargins[0];
      const total=enabled().reduce((p,d)=>p+(Number(d.spec.dissipation_w) || 0),0);
      const jouleW=Number(result?.joule_power_w) || 0;
      const warnings=rows.filter(r=>violations(r).length).length;
      const summaryClass=warnings?'th-error':rows.some(r=>status(r)[1]==='th-warn')?'th-warn':'';
      const amb=Number.isFinite(result?.solved_ambient_c) ? result.solved_ambient_c
        : (Number.isFinite($('thAmbient').valueAsNumber) ? $('thAmbient').valueAsNumber : 25);
      const finest=result?.mesh_history?.length>1;
      const peak=result?.mesh_history?.at(-1)?.peak_temp_c ?? result?.peak_temp_c;
      const rise=Number.isFinite(peak) ? Math.max(0,peak-amb) : null;
      const staleTag = resultStale ? ' · 待重算' : '';
      const powerNote='启用 '+enabled().length+' 项'
        +(jouleW>1e-5 ? ' · 铜损 +'+fmt(jouleW*1000,1)+' mW' : '')
        +(enabled().some(d=>d.preset) ? ' · 电源树估算' : '')
        +(baseline && Number.isFinite(baseline.total_power_w) ? ' · ΔP '+fmtSigned(total - baseline.total_power_w, 3)+' W' : '')
        +staleTag;
      let tbNote = rise!=null?'较环境 +'+fmt(rise)+' °C':'全板稳态温度场';
      if (baseline && Number.isFinite(peak) && Number.isFinite(baseline.peak_temp_c)) {
        tbNote += ' · ΔTb '+fmtSigned(peak - baseline.peak_temp_c)+' °C';
      }
      let tjNote = hot?hot.refdes+' · '+(get(hot.refdes)?.name||''):'等待器件热模型';
      if (baseline && hot && Number.isFinite(hot.junction_temp_c) && Number.isFinite(baseline.max_junction_temp_c)) {
        tjNote += ' · ΔTj '+fmtSigned(hot.junction_temp_c - baseline.max_junction_temp_c)+' °C';
      }
      let marginNote='未评估温限';
      if (worst) {
        marginNote=worst.refdes+' · '+(warnings?warnings+' 项超限':margins.length+' / '+rows.length+' 项有温限');
        if (icMargins.length && passiveWorst && passiveWorst.margin_c < worst.margin_c) {
          marginNote+=' · 无源 '+passiveWorst.refdes+' '+fmt(passiveWorst.margin_c)+' °C';
        }
        if (baseline && Number.isFinite(worst.margin_c) && Number.isFinite(baseline.lowest_margin_c)) {
          marginNote+=' · Δ裕量 '+fmtSigned(worst.margin_c - baseline.lowest_margin_c)+' °C';
        }
      }
      const metric=(label,value,unit,note,cls='',hoverTemp=null) =>
        `<div${hoverAttr(hoverTemp)}><span>${label}</span><b class="${cls}">${value}</b><em>${unit}</em><small title="${esc(note)}">${esc(note)}</small></div>`;
      $('thMetrics').innerHTML=
        metric('器件总功耗',fmt(total,3),'W',powerNote)+
        metric(finest?'最细网格最高板温':'最高板温 Tb',fmt(peak),'°C',tbNote,'',peak)+
        metric(finest?'最细网格最高结温':'最高结温 Tj',fmt(hot?.junction_temp_c),'°C',tjNote,summaryClass,hot?.junction_temp_c)+
        metric(finest?'最细网格最低裕量':'最低结温裕量',fmt(worst?.margin_c),'°C',marginNote,summaryClass);
      meshReport();
      const b=$('thBalance');
      b.hidden=!result;
      if (result) {
        const convergence=ok=>ok==null?'未知':ok?'收敛':'未收敛';
        const edge=result.edge_cooling, terminal=result.connector_cooling;
        const ra = Number(result.bottom_rayleigh);
        const raHtml = Number.isFinite(ra) && ra > 0
          ? line('底面 Ra', ra.toExponential(2)) +
            (ra < 1e6 ? '<small class="th-warn">底面自然对流 Ra ≈ ' + esc(ra.toExponential(2)) + ' (&lt; 10⁶)，低于关联式验证范围，换热量为外推估算。</small>' : '')
          : '';
        b.innerHTML='<strong>所选网格热收支与边界</strong>'+
          line('输入合计',watt(result.total_thermal_power_w))+
          line('向环境散热合计',watt(result.ambient_heat_w))+
          line('板面',watt(result.face_heat_w))+
          line('封装顶部',watt(result.top_package_heat_w))+
          line('板边',edge===false?'关闭':watt(result.edge_heat_w))+
          line('端子',terminal===false?'关闭':watt(result.board_sink_heat_w))+
          line('热平衡误差',watt(result.heat_balance_error_w,6))+
          line('顶 / 底 h',fmt(result.h_conv_top_w_per_m2k)+' / '+fmt(result.h_conv_bottom_w_per_m2k)+' W/m²·K')+
          line('边界迭代',convergence(result.boundary_converged))+
          line('电热反馈',thInput('thJoule').checked?fmt(result.feedback_iterations,0)+' 次 · '+convergence(result.feedback_converged):'关闭')+
          line('所选 / 最细',pitchText(result.dx_mm)+' / '+pitchText(result.mesh_reference_mm))+
          line('末两档最大温差',deltaTemp(result.mesh_delta_c))+
          raHtml;
      }
      const s=state.analysis?.summary;
      const prevDrop=Number(s?.max_drop_mv);
      $('thDrop').textContent=result?.drop_mv!=null
        ? net+' · 压降 '+fmt(result.drop_mv,3)+' mV · 焦耳热 '+fmt((result.joule_power_w||0)*1000,3)+' mW'
        : Number.isFinite(prevDrop) && s?.net===net ? net+' · 压降页上次结果 '+fmt(prevDrop,2)+' mV' : '';
    }
    function sourceList() {
      const list=$('thList'), scroll=list.scrollTop;
      const closed=new Set(Array.from(/** @type {NodeListOf<HTMLDetailsElement>} */ (list.querySelectorAll('details:not([open])')),e=>e.dataset.group));
      const groups=new Map();
      for (const d of devices) {
        if ((filter==='on' && !d.enabled) || (filter==='pending' && d.spec.dissipation_w>0)) continue;
        if (!groups.has(d.group)) groups.set(d.group,[]);
        groups.get(d.group).push(d);
      }
      $('thCount').textContent=enabled().length+' / '+devices.length;
      list.innerHTML=[...groups].map(([group,items])=>
        `<details data-group="${esc(group)}" ${closed.has(group)?'':'open'}><summary>${esc(group)} · ${items.length}</summary>`+
        items.map(d=>{
          const r=reading(d.ref);
          const tVal=r ? (r.junction_temp_c ?? r.board_temp_c) : null;
          const pPill = d.spec.dissipation_w > 0
            ? thProvPill(d.userEdited ? 'user' : (d.power_source || 'power_tree_derived'), d.power_confidence, d.power_basis)
            : '';
          return `<div class="th-row ${d.ref===selected?'active':''}" data-hover-ref="${esc(d.ref)}">
            <input type="checkbox" data-enable="${esc(d.ref)}" aria-label="启用 ${esc(d.ref)}" ${checked(d.enabled)}>
            <button type="button" data-ref="${esc(d.ref)}" title="${esc(d.name + (d.power_basis ? ' · ' + d.power_basis : ''))}">
              <b class="th-cut">${esc(d.ref)} · ${esc(d.name)}</b>
              <b class="th-mono ${r?status(r)[1]:''}">${Number.isFinite(tVal)?temp(tVal):''}</b>
              <small class="th-cut">${esc(d.spec.package_family||side(d))}</small>
              <small>${d.spec.dissipation_w>0?(fmt(d.spec.dissipation_w,3)+' W'+pPill):'待确认'}</small>
            </button></div>`;
        }).join('')+'</details>').join('') || '<p>没有符合条件的器件</p>';
      list.scrollTop=scroll;
      const included=new Set(devices.map(d=>d.ref));
      const rest=catalog.filter(d=>!included.has(d.ref)).sort((a,b)=>a.ref.localeCompare(b.ref,undefined,{numeric:true}));
      $('thAdd').innerHTML=option('','＋ 添加其他器件')+rest.map(d=>option(d.ref,d.ref+' · '+d.name)).join('');
      $('thAdd').disabled=$('thAdd').options.length<2;
    }
    function resistanceStatus() {
      if (!resistance || resultStale || state.boardDirty) return '';
      if (resistance.pending) return result?.mesh_pending ? '热阻与网格复核中…' : '热阻计算中…';
      return resistance.error ? '热阻计算失败' : '热阻计算已暂停';
    }
    function resistanceDetails(r) {
      if (!r) return '';
      const hint=resistanceStatus();
      return line('在板 θJA (自身/总)',hint || (fmt(r.theta_ja_self_c_per_w)+' / '+fmt(r.theta_ja_effective_c_per_w)+' K/W'))+
        line('交叉发热温升',hint?'—':temp(r.cross_heating_rise_c))+
        (Number.isFinite(r.max_power_at_ambient_w)?line('当前环境功耗上限',watt(r.max_power_at_ambient_w,3)):'')+
        (Number.isFinite(r.max_ambient_at_power_c)?line(r.derating_mode==='frequency'?'降频拐点 Ta,max':'热降额拐点 Ta,max',temp(r.max_ambient_at_power_c)):'');
    }
    function resistanceBanner() {
      const label=$('thResistanceStatus'), hint=resistanceStatus();
      setCancelVisible(Boolean(busy || solveTimer || (resistance?.pending && result?.mesh_pending)));
      if (label.textContent!==hint) label.textContent=hint;
      label.title=resistance?.error || '';
      $('thRetryResistance').hidden=!hint || resistance?.pending;
    }
    // A background response must never rebuild the power editor or reset the viewport.
    function refreshResistance() {
      resistanceBanner();
      const details=$('thDevice').querySelector('.th-resistance-details');
      if (details) details.innerHTML=resistanceDetails(reading(selected));
      if (table==='derating') rank();
      if (table==='rank') {
        for (const row of $('thTable').querySelectorAll('tr[data-ref]')) {
          const r=reading(row.getAttribute('data-ref'));
          if (!r) continue;
          row.querySelector('.th-self').textContent=fmt(r.theta_ja_self_c_per_w,2);
          row.querySelector('.th-cross').textContent=fmt(r.cross_heating_rise_c,2);
        }
      }
    }
    function inspector(readingsOnly=false) {
      const d=get(selected), el=$('thDevice');
      $('thRestore').disabled=!d;
      if (!d) { el.innerHTML='<div class="th-part">从左侧选择或添加器件以配置热源。</div>'; return; }
      const r=reading(d.ref), [label,cls]=status(r), spec=d.spec;
      const pads=!!spec.pad_heat_only;
      const pkg=packages.get(spec.package_family);
      const numeric=(title,key,placeholder='—')=>`<label>${title}<input type="number" min="0" step="any" data-spec="${key}" placeholder="${esc(placeholder)}" value="${esc(spec[key]??'')}"></label>`;
      const details=el.querySelector('details')?.open;
      const hasLimit=Number.isFinite(r?.margin_c) && Number.isFinite(r?.junction_temp_c) && Number.isFinite(r?.tj_max_c) && r.tj_max_c>0;
      const budget=hasLimit ? Math.max(0,Math.min(100,(r.junction_temp_c/r.tj_max_c)*100)) : 0;
      const twoR=!!pkg || !!(spec.theta_jb_c_per_w && spec.theta_jc_c_per_w);
      const modeTag=d.userEdited ? '手动设置' : (d.preset ? '自动估算' : spec.dissipation_w>0 ? '已设功耗' : '功耗待确认');
      const pProvBadge = spec.dissipation_w > 0
        ? thProvPill(d.userEdited ? 'user' : (d.power_source || 'power_tree_derived'), d.power_confidence, d.power_basis)
        : '';
      const thermalSource=pads?'pad_flux':r?.thermal_source || d.thermal_source;
      const thermalLabel=({pad_flux:'焊盘均匀热流',user:'手动热阻',package_template:'封装模板(估算)',surface:'表面模型',datasheet_catalog:'手册目录'})[thermalSource] || thermalSource || '待确认';
      const tProvBadge = ' · 热参数 '+esc(thermalLabel);
      const limits=hasRatings(r)?r:d;
      const st5 = r?.status || d.status || {};
      const stLabel = key => STATUS_LABELS[st5[key]] || st5[key] || '未知';
      const tType = r?.temp_type || d.temp_type || 'junction';
      const tTypeLabel = TEMP_TYPE_LABELS[tType] || '温限';
      const opLim = r?.operating_max_c ?? d.operating_max_c ?? limits?.tj_operating_max_c;
      const absLim = r?.abs_max_c ?? d.abs_max_c ?? limits?.tj_abs_max_c;
      const statusSummaryHtml = `<div class="th-status-5d" style="font-size:11px;opacity:.85;margin:4px 0">`
        + `身份:${esc(stLabel('identity_status'))} · 功耗:${esc(d.userEdited ? '用户手动' : stLabel('power_status'))} · `
        + `热模型:${esc(stLabel('thermal_model_status'))} · 温限:${esc(stLabel('temp_limit_status'))} · `
        + `验证:${esc(stLabel('verification_status'))}</div>`;
      const refined=Number.isFinite(r?.selected_temp_c);
      const hasJunction=Number.isFinite(r?.junction_temp_c);
      const fineTemp=r?.mesh_reference_temp_c;
      const source=esc(limits.rating_source || '额定值待核对');
      const sourceLink=/^https:\/\//i.test(limits.rating_url || '')
        ? '<a target="_blank" rel="noopener noreferrer" href="'+esc(limits.rating_url)+'">'+source+'</a>' : source;
      const canLink=ldoPower(d,1)!=null;
      const hs=getHeatsinkInfo(d,r);
      const forcedOn=$('thConvection')?.value==='forced';
      const readings=`<div class="th-part">
        <div class="th-line"><strong class="th-cut" title="${esc(d.name)}">${esc(d.ref)} · ${esc(d.name)}</strong><b class="${r?cls:''}">${r?label:d.enabled?'待计算':'未启用'}</b></div>
        <small class="th-cut" title="${esc(d.footprint)}">${side(d)} · ${esc(d.spec.package_family || d.footprint || '未指定封装')} · ${esc(modeTag)}${pProvBadge}</small>
        ${statusSummaryHtml}
        ${d.power_basis?`<small class="th-cut" title="${esc(d.power_basis)}">功耗依据：${esc(d.power_basis)}</small>`:''}
        ${d.fallback_reason?`<small class="th-warn" title="${esc(d.fallback_reason)}">回退说明：${esc(d.fallback_reason)}</small>`:''}
        ${r?violations(r).map(v=>'<small class="th-error">'+esc(v)+'</small>').join(''):''}
        ${r?review(r).map(v=>'<small class="th-warn">'+esc(v)+'</small>').join(''):''}
        <div class="th-reading"><span${hoverAttr(r?.board_temp_c)}><small>${refined?(hasJunction?'所选板温':'最细板温'):'板温 Tb'}</small><b>${temp(r?.board_temp_c)}${baseline?fmtDeltaHtml(r?.board_temp_c, baseline.devices.get(d.ref)?.board_temp_c, true):''}</b></span>
          <span class="spacer"></span><span${hoverAttr(r?.junction_temp_c)}><small>${refined&&hasJunction?'最细结温':'结温 Tj'}</small><b class="${r?cls:''}">${temp(r?.junction_temp_c)}${baseline?fmtDeltaHtml(r?.junction_temp_c, baseline.devices.get(d.ref)?.junction_temp_c, true):''}</b></span></div>
        ${refined?`<small>所选${hasJunction?'结温':'板温'} ${temp(r.selected_temp_c)} · 最细相对所选 ${fineTemp>r.selected_temp_c?'+':''}${deltaTemp(fineTemp-r.selected_temp_c)} · 末两档温差 ${deltaTemp(r.mesh_delta_c)}</small>`:''}
        ${r?.thermal_model_source?`<small>标定依据 · ${esc(r.thermal_model_source)}</small>`:''}
        ${Number.isFinite(r?.margin_c)?`<div class="th-meter"><i class="${cls}" style="width:${budget.toFixed(1)}%"></i></div>
          ${line('裕量 / 上限',(r.margin_c>=0?'+':'')+fmt(r.margin_c)+' °C'+(baseline?fmtDeltaHtml(r.margin_c, baseline.devices.get(d.ref)?.margin_c, false):'')+' / '+temp(r.tj_max_c))}`:''}
        <div class="th-ratings">
          ${line('耗散功率上限 Pd',watt(limits.pd_max_w,3))}
          ${line('工作'+tTypeLabel,temp(opLim))}
          ${line('绝对最大'+tTypeLabel,temp(absLim))}
          ${!pads && (canLink || limits.iout_max_a!=null || limits.iout_abs_max_a!=null)
            ? line(spec.output_current_a!=null?'输出电流':'推算输出电流',amps(spec.output_current_a??r?.estimated_iout_a))+
              line('额定 / 极限电流',amps(limits.iout_max_a)+' / '+amps(limits.iout_abs_max_a)):''}
          ${Number.isFinite(limits.theta_ja_datasheet)?line('手册 θJA（参考）',fmt(limits.theta_ja_datasheet)+' K/W'):''}
          <small>${sourceLink}</small>
        </div>
        ${hs?`<div class="th-hs-badge" title="${esc(heatsinkTooltipText(hs))}">散热器片 · ${fmt(hs.finDensity,1)} 片/cm · ${fmt(hs.conductivity,0)} W/m·K${Number.isFinite(hs.ratioPct)?' · 散热率 '+fmt(hs.ratioPct,1)+'%':''}</div>`:''}
        <small>${pads?'规定流入板内的功率均匀施加到焊盘，不计算实际结温。':r?.over_temp?'结温超出设定上限，请降低功耗或调整散热器片/风冷参数。':r?.model_kind==='surface'?'表面热源模型，未配置封装热阻时仅报告板温 Tb。':'封装热阻与温限按数据手册/典型值估算，请结合器件手册核对。'}${tProvBadge}</small>
      </div>`;
      if (readingsOnly) {
        const header=el.querySelector('.th-part:not(.th-edit)');
        if (header) header.outerHTML=readings;
        return;
      }
      el.innerHTML=readings+`<div class="th-part th-edit">
        <div class="th-line"><strong>功耗与封装</strong><label style="display:flex"><input type="checkbox" data-enable="${esc(d.ref)}" ${checked(d.enabled)}>参与计算</label></div>
        <label class="th-pad-only"><input type="checkbox" data-spec="pad_heat_only" ${checked(pads)}>仅校核板温（功率均匀施加到焊盘）</label>
        ${numeric(pads?'入板功率 (W)':'功耗 (W)','dissipation_w','待填写')}
        ${pads?'<small class="th-warn">请输入规定流入板内的功率。此模式不经过封装和散热器，不能验证实际结温。焊盘热源仅用于本次试算，不带回供电草稿。</small>':''}
        ${pads?'':canLink?numeric('输出电流 (A)','output_current_a','可选')+
          '<small>按 ('+fmt(d.vin_v,3)+' − '+fmt(d.vout_v,3)+') V × Iout + '+fmt(d.vin_v,3)+' V × '+fmt(d.iq_a*1000,3)+' mA 估算。直接改功耗可解除联动。</small>':
          d.role==='ldo'?'<small>缺少输入或输出电压，请直接填写耗散功率。</small>':''}
        <label>封装族<select data-spec="package_family">${option('','未指定')+Array.from(packages.keys(),k=>option(k,k)).join('')}</select></label>
        ${numeric('温限 (°C)','tj_max_c',pkg?.limit??'未指定')}
        <div class="th-line"><button class="btn btn-xs" type="button" data-trial="sink" ${twoR?'':'disabled'}>${hs?'移除散热器片':'添加散热器片'}</button>
          <button class="btn btn-xs" type="button" data-trial="air">${forcedOn?'切换自然对流':'开启强制风冷'}</button></div>
        ${hs?`<div class="th-hs-box" title="${esc(heatsinkTooltipText(hs))}">
          <div class="th-line"><strong>散热器片参数</strong><small class="th-mono">${Number.isFinite(hs.ratioPct)?'散热率 '+fmt(hs.ratioPct,1)+'%':'待求解'}</small></div>
          ${numeric('片密度 (片/cm)','heatsink_fin_density_per_cm',String(DEFAULT_HS.finDensity))}
          ${numeric('热导率 (W/m·K)','heatsink_conductivity_w_per_mk',String(DEFAULT_HS.conductivity))}
          ${numeric('鳍片高度 (mm)','heatsink_fin_height_mm',String(DEFAULT_HS.finHeightMm))}
          ${numeric('等效热阻 (K/W)','heatsink_rth_c_per_w','自动估算')}
        </div>`:numeric('散热器热阻 (K/W)','heatsink_rth_c_per_w','无')}
        <details ${details?'open':''}><summary>热模型与热流分配</summary>
          ${numeric('θJB (K/W)','theta_jb_c_per_w',r?.theta_jb??pkg?.jb??'未指定')}
          ${numeric('θJC 顶 (K/W)','theta_jc_c_per_w',r?.theta_jc??pkg?.jc??'未指定')}
          <label class="th-calibration">热阻标定依据（可选）
            <input type="text" maxlength="240" data-spec="thermal_model_source" placeholder="手册页码或实测记录编号" value="${esc(spec.thermal_model_source||'')}" ${spec.theta_jb_c_per_w && spec.theta_jc_c_per_w?'':'disabled'}>
          </label>
          <small ${pads?'hidden':''}>两项热阻均手动输入后可填写依据。未填写时仅作估算。热阻留空优先使用匹配的手册值，其次使用封装模板。</small>
          ${line('模型',pads?'焊盘均匀热流':r?.model_kind==='2r'?'JEDEC 2R':r?'表面模型':twoR?'JEDEC 2R (待求解)':'表面模型')}
          ${pads?'':line('θJB / θJC',rthPair(r?.theta_jb??spec.theta_jb_c_per_w??pkg?.jb, r?.theta_jc??spec.theta_jc_c_per_w??pkg?.jc))}
          <div class="th-resistance-details">${resistanceDetails(r)}</div>
          ${line('流向板内',watt(r?.heat_to_board_w,4))}
          ${line('流向顶部',watt(r?.heat_to_top_w,4))}
        </details>
      </div>`;
      el.querySelector('select').value=spec.package_family;
      const rthInput=/** @type {HTMLInputElement} */ (el.querySelector('[data-spec="heatsink_rth_c_per_w"]'));
      if (rthInput) rthInput.disabled=!twoR;
      if (pads) {
        for (const control of el.querySelectorAll('[data-trial="sink"],[data-spec]:not([data-spec="pad_heat_only"],[data-spec="dissipation_w"])')) {
          control.setAttribute('disabled','');
        }
      }
    }
    function renderDeratingChart() {
      if (resistanceStatus()) return '<p>'+resistanceStatus()+' 完成后显示热降额与降频曲线。</p>';
      const cand=(result?.devices||[]).filter(r=>Array.isArray(r.derating_curve) && r.derating_curve.length>=2);
      if (!cand.length) {
        return '<p>'+(busy?'正在求解热降额与降频包络…':result?'当前器件未配置结温上限 Tj,max，无法生成热降额/降频曲线。':'完成热检后展示各器件随环境温度的最大允许功耗与降频/限流曲线。')+'</p>';
      }
      const focus=cand.find(r=>r.refdes===selected)
        || [...cand].sort((a,b)=>(a.margin_c??Infinity)-(b.margin_c??Infinity))[0];
      const d=get(focus.refdes);
      const [verdict,color]=status(focus);
      const stroke=color==='th-error'?'var(--verdict-fail)':color==='th-warn'?'var(--verdict-warn)':'var(--verdict-pass)';
      const pts=(focus.derating_curve || []).filter(p=>p && Number.isFinite(p.ambient_c) && Number.isFinite(p.max_power_w));
      if (pts.length<2) {
        return '<p>当前器件热降额曲线数据不完整，无法绘制。</p>';
      }
      const isFreq=focus.derating_mode==='frequency';
      const ratioKey=isFreq ? 'freq_ratio_pct' : 'load_ratio_pct';
      const ratioTitle=isFreq ? '最高主频比 fmax/f0' : '允许负载比 Imax/I0';
      const amb=Number.isFinite(result?.solved_ambient_c) ? result.solved_ambient_c : 25;
      const knee=focus.max_ambient_at_power_c;
      const focusPower=Number.isFinite(focus.power_w) ? focus.power_w : 0;
      const tMin=pts[0].ambient_c, tMax=Math.max(tMin+1, pts[pts.length-1].ambient_c);
      const pTop=Math.max(focusPower*1.15, ...pts.map(p=>p.max_power_w), 0.05);
      const W=460, H=132, L=42, R=40, T=14, B=24;
      const pw=W-L-R, ph=H-T-B;
      const xOf=ta=>L+Math.max(0,Math.min(1,(ta-tMin)/(tMax-tMin)))*pw;
      const yP=p=>T+(1-Math.max(0,Math.min(1,(Number.isFinite(p)?p:0)/pTop)))*ph;
      const yR=pct=>T+(1-Math.max(0,Math.min(1,(Number.isFinite(pct)?pct:0)/100)))*ph;
      const pPath=pts.map((p,i)=>(i?'L':'M')+xOf(p.ambient_c).toFixed(1)+','+yP(p.max_power_w).toFixed(1)).join(' ');
      const rPath=pts.map((p,i)=>{
        const rawRatio=p[ratioKey]??p.power_derating_pct;
        return (i?'L':'M')+xOf(p.ambient_c).toFixed(1)+','+yR(Number.isFinite(rawRatio)?rawRatio:0).toFixed(1);
      }).join(' ');
      const xAmb=xOf(amb), yOp=yP(focusPower);
      const kneeInRange=Number.isFinite(knee) && knee>=tMin && knee<=tMax;
      const xKnee=kneeInRange ? xOf(knee) : null;
      const pills=cand.map(r=>
        `<button type="button" class="btn btn-xs" data-ref="${esc(r.refdes)}" aria-pressed="${r.refdes===focus.refdes}">${esc(r.refdes)} (${fmt(r.margin_c,0)}°C)</button>`
      ).join(' ');
      return `<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;padding:4px 8px 2px">
          ${pills}
          <small style="margin-left:auto" class="th-mono">
            <b class="${color}">${esc(focus.refdes)} · ${verdict}</b> · 所选网格曲线 · P=${fmt(focus.power_w,3)} W · Pmax(${fmt(amb,0)}°C)=${fmt(focus.max_power_at_ambient_w,3)} W · ${isFreq?'降频':'降额'}拐点 Ta,max=${fmt(knee,1)} °C
          </small>
        </div>
        <svg viewBox="0 0 ${W} ${H}" style="width:100%;max-height:138px;display:block;font-size:var(--fs-meta)" role="img" aria-label="${esc(focus.refdes)} 热降额与${isFreq?'降频':'限流'}曲线">
          <line x1="${L}" y1="${T}" x2="${L}" y2="${T+ph}" stroke="currentColor" stroke-opacity="0.25"/>
          <line x1="${L+pw}" y1="${T}" x2="${L+pw}" y2="${T+ph}" stroke="currentColor" stroke-opacity="0.25"/>
          <line x1="${L}" y1="${T+ph}" x2="${L+pw}" y2="${T+ph}" stroke="currentColor" stroke-opacity="0.3"/>
          <line x1="${L}" y1="${yR(50).toFixed(1)}" x2="${L+pw}" y2="${yR(50).toFixed(1)}" stroke="currentColor" stroke-opacity="0.12" stroke-dasharray="3,3"/>
          ${xKnee!=null?`<line x1="${xKnee.toFixed(1)}" y1="${T}" x2="${xKnee.toFixed(1)}" y2="${T+ph}" stroke="var(--verdict-warn)" stroke-width="1.2" stroke-dasharray="3,2"/>
            <text x="${Math.min(L+pw-4,Math.max(L+4,xKnee)).toFixed(1)}" y="${T+10}" fill="var(--verdict-warn)" text-anchor="middle">拐点 ${fmt(knee,0)}°C</text>`:''}
          <line x1="${xAmb.toFixed(1)}" y1="${T}" x2="${xAmb.toFixed(1)}" y2="${T+ph}" stroke="var(--field-focus)" stroke-opacity="0.65" stroke-dasharray="2,2"/>
          <path d="${pPath}" fill="none" stroke="${stroke}" stroke-width="1.8"/>
          <path d="${rPath}" fill="none" stroke="var(--verdict-warn)" stroke-width="1.6" stroke-dasharray="4,2"/>
          <circle cx="${xAmb.toFixed(1)}" cy="${yOp.toFixed(1)}" r="3.2" fill="${stroke}"/>
          <text x="${L-4}" y="${T+8}" fill="${stroke}" text-anchor="end">${fmt(pTop,2)}W</text>
          <text x="${L-4}" y="${T+ph}" fill="${stroke}" text-anchor="end">0W</text>
          <text x="${L+pw+4}" y="${T+8}" fill="var(--verdict-warn)">100%</text>
          <text x="${L+pw+4}" y="${yR(50)+3}" fill="var(--verdict-warn)">50%</text>
          <text x="${L+pw+4}" y="${T+ph}" fill="var(--verdict-warn)">0%</text>
          ${[0,25,50,75,100,125].filter(v=>v>=tMin&&v<=tMax).map(v=>
            `<text x="${xOf(v).toFixed(1)}" y="${H-5}" fill="currentColor" fill-opacity="0.7" text-anchor="middle">${v}°C</text>`
          ).join('')}
          <text x="${L+6}" y="${T+ph-5}" fill="${stroke}">— 允许功耗 Pmax(Ta)</text>
          <text x="${L+128}" y="${T+ph-5}" fill="var(--verdict-warn)">-- ${ratioTitle}</text>
        </svg>`;
    }
    function rank() {
      if (table==='derating') {
        $('thTable').innerHTML=renderDeratingChart();
        return;
      }
      let header, rows;
      if (table==='rank') {
        const fine=result?.mesh_history?.length>1;
        header=['器件','板面','封装','功耗 (W)','板温 Tb',fine?'最细结温':'结温 Tj',fine?'最细裕量':'裕量','状态','自身热阻 (K/W)','交叉温升 (°C)'];
        rows=[...(result?.devices||[])]
          .sort((a,b)=>(b.junction_temp_c??b.board_temp_c??-Infinity)-(a.junction_temp_c??a.board_temp_c??-Infinity))
          .map((r,i)=>{
            const d=get(r.refdes);
            if (!d) return null;
            const [label,cls]=status(r);
            const bDev=baseline?.devices?.get(d.ref);
            return [d.ref,`${i+1}　<b>${esc(d.ref)}</b> · ${esc(d.name)}`,side(d),esc(d.spec.package_family||'—'),
              fmt(r.power_w,3),
              `<span${hoverAttr(r.board_temp_c)}>${temp(r.board_temp_c)}${bDev?fmtDeltaHtml(r.board_temp_c,bDev.board_temp_c,true):''}</span>`,
              `<span${hoverAttr(r.junction_temp_c)}>${temp(r.junction_temp_c)}${bDev?fmtDeltaHtml(r.junction_temp_c,bDev.junction_temp_c,true):''}</span>`,
              temp(r.margin_c)+(bDev?fmtDeltaHtml(r.margin_c,bDev.margin_c,false):''),`<b class="${cls}">${label}</b>`,
              `<span class="th-resistance th-self">${fmt(r.theta_ja_self_c_per_w,2)}</span>`,
              `<span class="th-resistance th-cross">${fmt(r.cross_heating_rise_c,2)}</span>`];
          }).filter(Boolean);
      } else {
        header=['作用范围','措施','参数',''];
        rows=devices.filter(d=>d.enabled && !d.spec.pad_heat_only && Number(d.spec.heatsink_rth_c_per_w)>0).map(d=>{
          const r=reading(d.ref);
          const hs=getHeatsinkInfo(d,r);
          if (!hs) return null;
          const desc=`${fmt(hs.finDensity,1)} 片/cm · ${fmt(hs.conductivity,0)} W/m·K · ${fmt(hs.rth,1)} K/W` +
            (Number.isFinite(hs.ratioPct) ? ` · 散热率 ${fmt(hs.ratioPct,1)}%` : '');
          return [d.ref,esc(d.ref),'散热器片',`<span title="${esc(heatsinkTooltipText(hs))}">${esc(desc)}</span>`,'<button type="button" data-remove>移除</button>'];
        }).filter(Boolean);
        if ($('thConvection').value==='forced') {
          const airSide=AIR_SIDE_LABELS[$('thAirSide')?.value || 'both'] || '双面吹风';
          const airLen=optNum('thAirLen');
          const hTop=Number.isFinite(result?.h_conv_top_w_per_m2k) ? result.h_conv_top_w_per_m2k : optNum('thHTop');
          const hBot=Number.isFinite(result?.h_conv_bottom_w_per_m2k) ? result.h_conv_bottom_w_per_m2k : optNum('thHBot');
          const hPart=(Number.isFinite(hTop) || Number.isFinite(hBot))
            ? ` · h ${Number.isFinite(hTop)?fmt(hTop,1):'自动'}/${Number.isFinite(hBot)?fmt(hBot,1):'自动'} W/m²·K`
            : '';
          const airDesc=`${esc($('thWind').value)} m/s · ${airSide}`+(Number.isFinite(airLen)?` · L ${fmt(airLen,0)} mm`:'')+hPart;
          rows.unshift(['','全板','强制风冷',airDesc,'<button type="button" data-remove>恢复自然对流</button>']);
        }
      }
      $('thTable').innerHTML=rows.length?'<table><thead><tr>'+header.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+
        rows.map(([ref,...cells])=>`<tr tabindex="0" data-ref="${esc(ref)}" data-hover-ref="${esc(ref)}" class="${ref===selected?'active':''}">`+
          cells.map(v=>'<td>'+v+'</td>').join('')+'</tr>').join('')+'</tbody></table>':
        '<p>'+(table==='rank'?(busy?'正在求解温度场…':result?'本次仅计算直流铜损。':'完成热检后按结温从高到低排列。'):'暂无额外散热措施，可在右侧检查器中试加散热片或切换风冷。')+'</p>';
    }
    function render() {
      const isForced=$('thConvection').value==='forced';
      $('thWindBox').hidden=!isForced;
      if ($('thForcedBar')) $('thForcedBar').hidden=!isForced;
      if ($('thEmissivity')) $('thEmissivity').disabled=!$('thRadiation').checked;
      if ($('thConnBox')) $('thConnBox').hidden=!thInput('thConnectorCooling').checked;
      if ($('thForcedH')) {
        $('thForcedH').textContent=(isForced && Number.isFinite(result?.h_conv_top_w_per_m2k) && Number.isFinite(result?.h_conv_bottom_w_per_m2k))
          ? `当前换热系数: 顶 ${fmt(result.h_conv_top_w_per_m2k,1)} / 底 ${fmt(result.h_conv_bottom_w_per_m2k,1)} W/(m²·K)`
          : '';
      }
      $('thDC').hidden=!thInput('thJoule').checked;
      $('thNet').textContent=net || '未选网络';
      if (thInput('thJoule').checked && scene) {
        const ports=trialPorts();
        $('thPorts').textContent=(ports.source_refs||['自动']).join('、')+' → '+(ports.sink_refs||['自动']).join('、');
      }
      const baseBtn = /** @type {HTMLButtonElement | null} */ ($('thBaseline'));
      if (baseBtn) {
        baseBtn.disabled = !baseline && !result;
        baseBtn.textContent = baseline ? '清除基准' : '设为基准';
        baseBtn.setAttribute('aria-pressed', String(Boolean(baseline)));
      }
      $('thApply').disabled=!enabled().some(d=>!d.spec.pad_heat_only) || !result;
      $('thReset').disabled=!scene;
      $('thSolve').disabled=busy || (!scene && !loadFailed) || Boolean(state.boardDirty);
      if (loadFailed && !scene && !busy) $('thSolve').textContent='重新识别';
      else if (!busy) $('thSolve').textContent=thInput('thMeshCheck').checked ? '▶ 加密复核' : '▶ 快速热检';
      $('thSolve').title=state.boardDirty ? '画布已变更，请先在顶部点击「同步并检查」' : '';
      setCancelVisible(Boolean(busy || solveTimer));
      const layerCount = scene?.layers?.length || 0;
      /** @type {HTMLButtonElement} */ (root().querySelector('[data-face="1"]')).disabled=!scene || layerCount<2;
      const layerSel = /** @type {HTMLSelectElement | null} */ ($('thLayer'));
      if (layerSel) {
        const multiLayer = Boolean(scene && layerCount > 2);
        layerSel.hidden = !multiLayer;
        if (multiLayer) {
          const optsHtml = scene.layers.map((l, idx) => {
            const lbl = typeof formatLayerDisplay === 'function' ? formatLayerDisplay(l.name, l.display_name) : (l.display_name || l.name);
            return option(String(idx), lbl);
          }).join('');
          if (layerSel.innerHTML !== optsHtml) layerSel.innerHTML = optsHtml;
          layerSel.value = String(Math.min(layerCount - 1, Math.max(0, face)));
        }
      }
      /** @type {NodeListOf<HTMLButtonElement>} */ (root().querySelectorAll('[data-face]')).forEach(btn => {
        const f = Number(btn.dataset.face);
        const pressed = f === 0 ? face === 0 : (layerCount >= 2 && face === bottomIdx());
        btn.setAttribute('aria-pressed', String(pressed));
      });
      for (const [attr,value] of [['show',filter],['table',table]]) {
        /** @type {NodeListOf<HTMLButtonElement>} */ (root().querySelectorAll('[data-'+attr+']')).forEach(btn=>btn.setAttribute('aria-pressed',String(btn.dataset[attr]===String(value))));
      }
      metrics(); sourceList(); inspector(); rank(); resistanceBanner();
      view.update(scene,result,face,devices,selected);
    }
    function requestData() {
      const amb=$('thAmbient').valueAsNumber;
      if (!Number.isFinite(amb) || amb<-40 || amb>150) throw new Error('环境温度需在 -40 ~ 150 °C 之间。');
      const emis=$('thEmissivity') ? $('thEmissivity').valueAsNumber : 0.85;
      if (!Number.isFinite(emis) || emis<0 || emis>1) throw new Error('表面发射率 ε 需在 0 ~ 1 之间。');
      const conv=$('thConvection').value;
      const hTopPre=conv==='forced' ? optNum('thHTop') : null;
      const hBotPre=conv==='forced' ? optNum('thHBot') : null;
      const hasManualH=conv==='forced' && ((hTopPre!=null && Number.isFinite(hTopPre)) || (hBotPre!=null && Number.isFinite(hBotPre)));
      const windOpt=optNum('thWind');
      const wind=hasManualH ? windOpt : $('thWind').valueAsNumber;
      if (conv==='forced') {
        if (hasManualH) {
          if (wind!=null && (!Number.isFinite(wind) || wind<0 || wind>50)) throw new Error('强制风冷风速需在 0 ~ 50 m/s 之间。');
        } else if (!Number.isFinite(wind) || wind<=0 || wind>50) {
          throw new Error('强制风冷风速需在 0.01 ~ 50 m/s 之间。');
        }
      }
      const devicePayload = enabled().map(d => {
        const s = d.spec;
        const out = { refdes: s.refdes, dissipation_w: s.dissipation_w };
        if (s.pad_heat_only) return {...out,pad_heat_only:true};
        if (s.theta_jb_c_per_w && s.theta_jc_c_per_w && s.thermal_model_source?.trim()) {
          out.thermal_model_source=s.thermal_model_source.trim();
        }
        if (Number.isFinite(s.output_current_a)) out.output_current_a=s.output_current_a;
        if (s.package_family) out.package_family = s.package_family;
        if (s.layer) out.layer = s.layer;
        if (s.footprint_size_mm) out.footprint_size_mm = s.footprint_size_mm;
        for (const k of ['theta_ja_c_per_w','theta_jb_c_per_w','theta_jc_c_per_w','heatsink_rth_c_per_w','tj_max_c']) {
          if (s[k] != null && Number.isFinite(Number(s[k])) && Number(s[k]) > 0) out[k] = Number(s[k]);
        }
        return out;
      });
      const req={
        board_token:state.boardToken, ambient_temp_c:amb,
        convection:conv, airflow:wind,
        radiation:$('thRadiation').checked, emissivity:emis,
        dx_mm:Number($('thPitch').value) || 0.5,
        copper:$('thCopper').checked, vias:$('thVias').checked, joule:thInput('thJoule').checked,
        connector_cooling:thInput('thConnectorCooling').checked, edge_cooling:thInput('thEdgeCooling').checked,
        mesh_check:thInput('thMeshCheck').checked, devices:devicePayload,
      };
      if (scene && Array.isArray(scene.layers) && scene.layers.length > 2) {
        req.all_layers = true;
      }
      if (req.connector_cooling) {
        const connMap = parseConnectorConductances(true);
        req.connector_conductance_w_per_k = connMap ?? null;
      }
      if (conv==='forced') {
        req.airflow_side=$('thAirSide')?.value || 'both';
        const airLen=optNum('thAirLen');
        if (airLen!=null) {
          if (!Number.isFinite(airLen) || airLen<1 || airLen>2000) throw new Error('风道特征长度需在 1 ~ 2000 mm 之间。');
          req.airflow_char_length_mm=airLen;
        } else {
          req.airflow_char_length_mm=null;
        }
        const hTop=optNum('thHTop');
        if (hTop!=null) {
          if (!Number.isFinite(hTop) || hTop<1 || hTop>2000) throw new Error('顶面强制换热系数需在 1 ~ 2000 W/(m²·K) 之间。');
          req.h_conv_top_w_per_m2k=hTop;
        } else {
          req.h_conv_top_w_per_m2k=null;
        }
        const hBot=optNum('thHBot');
        if (hBot!=null) {
          if (!Number.isFinite(hBot) || hBot<1 || hBot>2000) throw new Error('底面强制换热系数需在 1 ~ 2000 W/(m²·K) 之间。');
          req.h_conv_bottom_w_per_m2k=hBot;
        } else {
          req.h_conv_bottom_w_per_m2k=null;
        }
      }
      const missing=req.devices.find(d=>!(d.dissipation_w>0));
      if (missing) throw new Error('请填写 '+missing.refdes+' 的功耗，或取消该器件。');
      if (!req.devices.length && !req.joule) throw new Error('请选择发热器件并填写功耗，或开启焦耳热。');
      if (req.joule) {
        const amps=$('thCurrent').valueAsNumber;
        if (!net || !(amps>0)) throw new Error('请先选择供电网络并填写焦耳热负载电流。');
        Object.assign(req,{net,current_a:amps,voltage_v:activeVoltageV(),...trialPorts()});
      }
      return req;
    }
    async function request(body) {
      controller=new AbortController();
      return bridgeRequest('/api/v1/board/thermal','POST',body,{signal:controller.signal,timeoutMs:body.mesh_check?600000:120000});
    }
    function stageRequest(req,stage) {
      const quick=stage==='temperature';
      return request({...req,stage,include_thermal_resistance:!quick,
        priority:quick?'interactive':'normal',supersede_key:('thermal:'+req.board_token).slice(0,128)});
    }
    const resistanceKeys=['theta_ja_self_c_per_w','theta_ja_effective_c_per_w','cross_heating_rise_c',
      'max_power_at_ambient_w','max_ambient_at_power_c','derating_mode','derating_curve'];
    const hasResistance=r=>Number.isFinite(r?.theta_ja_self_c_per_w) && Number.isFinite(r?.cross_heating_rise_c);
    // A complete cache hit can echo the requested stage. Numeric rows take precedence,
    // including zero cross-heating. Joule-only trials have no device rows to supplement.
    const pendingStage=data=>data.resistance_pending===true || data.thermal_stage==='temperature';
    async function completeResistance(ticket) {
      const job=resistance;
      const valid=()=>ticket===revision && job===resistance && here() && !resultStale;
      try {
        const data=await stageRequest(job.req,'resistance');
        if (!valid()) return;
        if (!data?.ok || data.board_token!==job.req.board_token || !Array.isArray(data.devices)) {
          throw new Error('未收到当前板卡的热阻结果。');
        }
        // Only a deferred grid review can amend the selected grid's readings.
        const refine=job.req.mesh_check && result.mesh_pending===true;
        if (refine && (data.mesh_pending!==false || !data.mesh_history?.length)) {
          throw new Error('网格复核未完成，请重试。');
        }
        const rows=new Map(data.devices.map(row=>[row.refdes,row]));
        const merged=result.devices.map(row=>{
          const extra=rows.get(row.refdes);
          const next={...row};
          for (const key of resistanceKeys) if (extra?.[key]!==undefined) next[key]=extra[key];
          if (refine) {
            for (const key of ['mesh_reference_temp_c','mesh_delta_c','rating_violations','review_reasons']) {
              if (extra?.[key]!==undefined) next[key]=extra[key];
            }
            return deviceReading(next);
          }
          return next;
        });
        if (!merged.every(hasResistance)) {
          throw new Error(pendingStage(data) ? '引擎仍在计算热阻，请稍后重试。' :
            '器件热阻或交叉温升不完整，请重试。');
        }
        result.devices=merged;
        result.resistance_pending=false;
        result.stage=result.thermal_stage='full';
        result.thermal_resistance_included=true;
        result.thermal_resistance_matrix=data.thermal_resistance_matrix;
        if (refine) {
          for (const key of ['mesh_pending','mesh_history','mesh_reference_mm','mesh_converged',
            'mesh_delta_c','mesh_stop_reason','mesh_tolerance_c']) result[key]=data[key];
        }
        resistance=null;
        if (refine) {
          metrics(); sourceList(); inspector(true); rank();
          solveNotes(job.req);
        }
      } catch (err) {
        if (!valid()) return;
        job.pending=false;
        job.error=err?.user_message || err?.message || '请重试热阻计算。';
      }
      if (ticket!==revision) return;
      controller=null;
      refreshResistance();
    }
    function retryResistance() {
      if (!resistance || resistance.pending || busy || resultStale || !here()) return;
      resistance.pending=true;
      resistance.error='';
      refreshResistance();
      void completeResistance(++revision);
    }
    function solveNotes(req) {
      const failed=result.devices.filter(r=>violations(r).length);
      const pending=result.devices.filter(r=>!violations(r).length && review(r).length);
      const notes=globalReview();
      if (!req.mesh_check && !meshVerified(result)) notes.push('勾选「自适应网格复核」可逐档检查温差');
      if (pending.length) notes.push(pending.length+' 项待核对，详见器件检查器');
      if (failed.length) notes.unshift(failed.length+' 项超限 · '+failed.slice(0,3).map(r=>r.refdes+' '+violations(r).join('、')).join(' · '));
      message(notes.join(' · '),failed.length?'th-error':'th-warn');
    }
    async function solve() {
      if (!here() || !scene) return;
      invalidate();
      const ticket=revision;
      resultStale=Boolean(result);
      view?.setHoverTemp?.(null);
      const t0 = Date.now();
      try {
        const req=structuredClone(requestData());
        busy=true; $('thSolve').textContent='求解中…'; $('thSolve').disabled=true;
        setCancelVisible(true);
        root().setAttribute('aria-busy','true');
        message('正在求解 2.5D 稳态温度场（网格 '+pitchText(req.dx_mm)+(req.mesh_check?' · 自适应网格收敛复核中，可点「取消」中止':'')+'）…');
        render();
        const data=await stageRequest(req,'temperature');
        if (!here() || ticket!==revision) return;
        if (!data.ok || data.board_token!==state.boardToken || !data.fields?.length) throw new Error('温度场未返回，请重新同步板卡。');
        const rawDevices = Array.isArray(data.devices) ? data.devices : [];
        const returnedRefs=new Set(rawDevices.map(row=>row?.refdes));
        if (req.devices.some(d=>!returnedRefs.has(d.refdes))) throw new Error('器件温度结果不完整，请重新求解。');
        for (const device of req.devices) {
          if (device.pad_heat_only && !rawDevices.some(row=>row.refdes===device.refdes && row.pad_heat_only===true && row.junction_temp_c==null)) {
            throw new Error('当前引擎未确认焊盘热源模式，请更新配套引擎后重试。');
          }
        }
        lastSolveElapsedMs = Math.max(0, Date.now() - t0);
        if (lastSolveElapsedMs >= (req.mesh_check ? 250 : 2000) && !userToggledAutoSolve) {
          const autoEl = /** @type {HTMLInputElement | null} */ ($('thAutoSolve'));
          if (autoEl) autoEl.checked = false;
        }
        data.solved_ambient_c=req.ambient_temp_c;
        data.legacyRatings=rawDevices.some(r=>!hasRatings(r));
        data.devices=rawDevices.map(deviceReading);
        result=data;
        resistance=rawDevices.every(hasResistance) && !data.mesh_pending ? null : {req,pending:true,error:''};
        if (pendingStage(data) && !resistance) {
          data.thermal_stage='full';
          data.resistance_pending=false;
        }
        resultStale=false;
        jouleKey=req.joule ? currentJouleKey() : null;
        solveNotes(req);
      } catch (err) {
        if (here() && ticket===revision) {
          if (err?.name === 'AbortError' || err?.cancelled) {
            message('已取消本次热检求解。', 'th-warn');
          } else {
            message(err.user_message || err.message,'th-error');
          }
        }
      } finally {
        if (ticket===revision) {
          controller=null;
          unlockTemperature();
          render();
          if (here() && resistance?.pending && !resultStale) void completeResistance(ticket);
        }
      }
    }
    function setThermalView(on) {
      root().hidden=!on;
      $('edsApp').classList.toggle('thermal-open',on);
      $('btnVoltageDrop').setAttribute('aria-pressed',String(!on));
      $('btnThermal').setAttribute('aria-pressed',String(on));
    }
    function close() {
      invalidate();
      view?.setHoverTemp?.(null);
      setThermalView(false);
      scheduleHeatmapRender();
    }
    async function open() {
      if (!state.boardToken || state.thermalUnavailableReason) return;
      if (state.boardDirty && !(owner===current() && scene)) {
        if (typeof showBanner === 'function') showBanner('画布已变更，请先点击「同步并检查」后再运行发热分析。', 'warn');
        return;
      }
      setThermalView(true);
      view?.setHoverTemp?.(null);
      if (owner===current() && scene && signature===intentKey()) {
        if (state.boardDirty) {
          message('画布已变更，当前显示上次发热计算结果；请先在顶部点击「同步并检查」后再重新求解。','th-warn');
          sync(); render();
          return;
        }
        net=$('railSelect').value;
        const advEl = /** @type {HTMLInputElement | null} */ ($('phyAdvAmbientTempC'));
        const advStr = String(advEl?.value || '').trim();
        if (advStr !== '' && Number.isFinite(Number(advStr)) && Number(advStr) !== $('thAmbient').valueAsNumber) {
          $('thAmbient').value = advStr;
          syncAutoHeatsinkRth();
          resultStale = Boolean(result);
        }
        if (thInput('thJoule').checked && !String($('thCurrent').value||'').trim()) {
          $('thCurrent').value=fallbackCurrentA();
        }
        const jouleChanged=thInput('thJoule').checked && jouleKey!==currentJouleKey();
        if (jouleChanged) resultStale = Boolean(result);
        sync(); render();
        if ((!result || resultStale) && !busy && thInput('thAutoSolve').checked && canSolve()) solve();
        else if (resistance && !resistance.error) retryResistance();
        return;
      }
      invalidate();
      loadFailed=false; userEditedJouleCurrent=false;
      owner=current(); net=$('railSelect').value;
      const ticket=revision;
      scene=null; catalog=[]; defaults=[]; devices=[]; selected=null;
      result=null; resistance=null; baseline=null; resultStale=false; jouleKey=null;
      message('正在读取板框、封装和热源…');
      render();
      try {
        const [board,data]=await Promise.all([ensureBoardScene(state.boardToken),request({board_token:state.boardToken,catalog:true})]);
        if (!here() || ticket!==revision) return;
        if (!board || !data.ok || data.board_token!==state.boardToken) throw new Error('未取得当前板卡的几何和封装信息。');
        scene=board;
        buildDevices(data);
      } catch (err) {
        if (here() && ticket===revision) {
          loadFailed=true;
          message((err.user_message || err.message)+' 请确认配套引擎已更新。','th-error');
          $('thSolve').disabled=false;
          $('thSolve').textContent='重新识别';
        }
      }
    }
    function sync() {
      const button=$('btnThermal');
      button.title=state.thermalUnavailableReason || '';
      button.textContent=state.thermalUnavailableReason ? '发热（暂不可用）' : '发热';
      if (state.thermalUnavailableReason) {
        button.disabled=true;
        if (active()) close();
        return;
      }
      button.disabled=!state.boardToken || !!state.txRunning || (Boolean(state.boardDirty) && !(owner===current() && scene));
      if (!active()) return;
      if (!inBoard() || Router.current()!=='physics') { close(); return; }
      if (state.boardDirty) {
        if (busy || resistance?.pending) invalidate();
        message('画布已变更，当前显示上次发热计算结果；请先在顶部点击「同步并检查」后再重新求解。','th-warn');
        render();
        return;
      }
      if (net!==$('railSelect').value) {
        net=$('railSelect').value;
        if (!userEditedJouleCurrent) {
          $('thCurrent').value=fallbackCurrentA();
        }
        if (thInput('thJoule').checked && scene) {
          afterParamEdit();
          return;
        }
        render();
      }
    }
    function afterParamEdit(opts) {
      const o = opts || {};
      if (state.boardDirty) {
        message('画布已变更，请先在顶部点击「同步并检查」后再重新求解。','th-warn');
        render();
        return;
      }
      if (canSolve()) {
        const autoEl = /** @type {HTMLInputElement | null} */ ($('thAutoSolve'));
        const autoOn = !autoEl || autoEl.checked;
        if (!autoOn) {
          changed(thInput('thMeshCheck').checked ? '参数已修改，点击「加密复核」检查网格收敛。' : '参数已修改，点击「快速热检」更新温度场。', true);
          render();
          return;
        }
        scheduleSolve();
        return;
      }
      const missing=enabled().find(d=>!(d.spec.dissipation_w>0));
      if (missing) {
        const hasExisting = Boolean(result);
        changed(
          '请填写 '+missing.refdes+' 的耗散功率 (W)'+(hasExisting?' 后点击「快速热检」（当前保留上次温度场）':'，或取消勾选该器件')+'。',
          true
        );
      } else if (thInput('thConnectorCooling').checked && parseConnectorConductances(false) === undefined) {
        changed('端子热导格式应为 位号=数值(W/K)，例如 J1=0.08, USB1=0.12。', true);
      } else if (thInput('thJoule').checked && (!net || !($('thCurrent').valueAsNumber>0))) {
        changed('请先选择供电网络并填写焦耳热负载电流 (A)。', true);
      } else if (!enabled().length && !$('thJoule').checked) {
        changed('请勾选至少一个发热器件并填写功耗，或开启焦耳热。', true);
      } else {
        changed(undefined, true);
      }
      render();
      if (o.focusWattInput) {
        /** @type {HTMLInputElement | null} */ ($('thDevice')?.querySelector('[data-spec="dissipation_w"]'))?.focus();
      }
    }
    function change(ev) {
      const input=ev.target;
      if (!scene || ['thTraces','thContours'].includes(input.id)) return;
      if (input.id==='thLayer') {
        face = Math.max(0, Math.min(bottomIdx(), Number(input.value) || 0));
        render();
        return;
      }
      if (input.id==='thAutoSolve') {
        userToggledAutoSolve = true;
        if (!input.checked && solveTimer !== null) {
          changed('自动重算已关闭，点击求解更新温度场。', true);
          render();
        } else if (input.checked && (resultStale || !result) && !busy && canSolve()) scheduleSolve();
        else render();
        return;
      }
      if (input.id==='thMeshCheck') {
        const autoEl = /** @type {HTMLInputElement | null} */ ($('thAutoSolve'));
        if (autoEl && !userToggledAutoSolve) {
          if (input.checked) autoEl.checked = false;
          else if (lastSolveElapsedMs < 2000) autoEl.checked = true;
        }
        return afterParamEdit();
      }
      if (input.id==='thAdd') {
        const item=catalog.find(d=>d.ref===input.value);
        input.value='';
        if (item) { devices.push(structuredClone(item)); filter='all'; showDevice(item.ref); }
        return;
      }
      if (input.id==='thJoule' && input.checked && !String($('thCurrent').value||'').trim()) {
        $('thCurrent').value=fallbackCurrentA();
      }
      if (input.id==='thCurrent') {
        userEditedJouleCurrent = Boolean(String(input.value || '').trim());
      }
      const ref=input.dataset.enable, key=input.dataset.spec;
      let focusWattInput = false;
      if (ref) {
        const d=get(ref);
        if (!d) return;
        d.enabled=input.checked; selected=ref;
        face=layerIdxOf(d.layer);
        focusWattInput = Boolean(d.enabled && !(d.spec.dissipation_w > 0));
      } else if (key) {
        const d=get(selected);
        if (!d) return;
        if (key==='pad_heat_only') {
          d.spec.pad_heat_only=input.checked;
        } else if (key==='thermal_model_source') {
          d.spec.thermal_model_source=input.value.trim();
        } else if (key==='package_family') {
          delete d.spec.thermal_model_source;
          d.spec.package_family=input.value;
          for (const k of ['theta_ja_c_per_w','theta_jb_c_per_w','theta_jc_c_per_w','tj_max_c','footprint_size_mm']) delete d.spec[k];
          if (!input.value) {
            for (const k of ['heatsink_rth_c_per_w','heatsink_fin_density_per_cm','heatsink_conductivity_w_per_mk','heatsink_fin_height_mm','heatsink_rth_manual']) delete d.spec[k];
          }
        } else {
          const val=input.valueAsNumber;
          if (input.validity.badInput || val<0 || ((key==='tj_max_c' || key.startsWith('theta_')) && val===0)) {
            input.setCustomValidity('请输入有效的正数或留空。');
            input.reportValidity();
            input.value=d.spec[key]??'';
            input.setCustomValidity('');
            return;
          }
          if (['theta_jb_c_per_w','theta_jc_c_per_w'].includes(key) && d.spec[key]!==val) delete d.spec.thermal_model_source;
          d.spec[key]=val>0?val:null;
          if (key==='output_current_a') {
            if (Number.isFinite(val)) {
              d.spec.output_current_a=val;
              d.spec.dissipation_w=ldoPower(d,val);
              d.enabled=d.spec.dissipation_w>0;
              d.preset=false; d.userEdited=true; d.power_source='user';
              d.power_basis='按输入的负载电流和目录电压估算';
            } else {
              d.power_basis='保留当前功耗，解除负载联动';
            }
          } else if (key==='heatsink_rth_c_per_w') {
            if (val>0) {
              d.spec.heatsink_rth_manual=true;
              if (!(d.spec.heatsink_fin_density_per_cm>0)) d.spec.heatsink_fin_density_per_cm=DEFAULT_HS.finDensity;
              if (!(d.spec.heatsink_conductivity_w_per_mk>0)) d.spec.heatsink_conductivity_w_per_mk=DEFAULT_HS.conductivity;
              if (!(d.spec.heatsink_fin_height_mm>0)) d.spec.heatsink_fin_height_mm=DEFAULT_HS.finHeightMm;
            } else {
              for (const k of ['heatsink_fin_density_per_cm','heatsink_conductivity_w_per_mk','heatsink_fin_height_mm','heatsink_rth_manual']) delete d.spec[k];
            }
          } else if (['heatsink_fin_density_per_cm','heatsink_conductivity_w_per_mk','heatsink_fin_height_mm'].includes(key)) {
            d.spec.heatsink_rth_manual=false;
            d.spec.heatsink_rth_c_per_w=estimateHeatsinkRth(
              d,
              d.spec.heatsink_fin_density_per_cm ?? DEFAULT_HS.finDensity,
              d.spec.heatsink_conductivity_w_per_mk ?? DEFAULT_HS.conductivity,
              d.spec.heatsink_fin_height_mm ?? DEFAULT_HS.finHeightMm,
            );
          } else if (key==='dissipation_w') {
            delete d.spec.output_current_a;
            d.enabled=val>0; d.preset=false; d.userEdited=true;
            d.power_source='user_manual';
            d.power_basis='用户手动编辑功耗';
          }
        }
      } else if (['thConvection','thWind','thAirSide','thAirLen','thHTop','thHBot','thRadiation','thEmissivity'].includes(input.id)) {
        syncAutoHeatsinkRth();
      } else if (input.id==='thAmbient') {
        syncAmbientToPhysics();
      }
      afterParamEdit({ focusWattInput });
    }
    function click(ev) {
      const target=ev.target.closest('button,[data-ref]');
      if (!target) return;
      const data=target.dataset, ref=target.closest('[data-ref]')?.dataset.ref;
      if ('remove' in data) {
        if (ref && get(ref)) {
          const spec=get(ref).spec;
          for (const k of ['heatsink_rth_c_per_w','heatsink_fin_density_per_cm','heatsink_conductivity_w_per_mk','heatsink_fin_height_mm','heatsink_rth_manual']) delete spec[k];
        } else {
          $('thConvection').value='horizontal';
          syncAutoHeatsinkRth();
        }
        return afterParamEdit();
      }
      if (ref) return showDevice(ref);
      if (data.face) face = Number(data.face) ? bottomIdx() : 0;
      else if (data.show) filter=data.show;
      else if (data.table) table=data.table;
      else if (data.trial) {
        if (data.trial==='air') {
          const isForced=$('thConvection').value==='forced';
          $('thConvection').value=isForced?'horizontal':'forced';
          if (!isForced && !(Number($('thWind').valueAsNumber)>0)) $('thWind').value=String(1.5);
          syncAutoHeatsinkRth();
        } else if (get(selected)) {
          const dev=get(selected);
          const spec=dev.spec;
          if (spec.heatsink_rth_c_per_w) {
            for (const k of ['heatsink_rth_c_per_w','heatsink_fin_density_per_cm','heatsink_conductivity_w_per_mk','heatsink_fin_height_mm','heatsink_rth_manual']) delete spec[k];
          } else {
            spec.heatsink_fin_density_per_cm=spec.heatsink_fin_density_per_cm || DEFAULT_HS.finDensity;
            spec.heatsink_conductivity_w_per_mk=spec.heatsink_conductivity_w_per_mk || DEFAULT_HS.conductivity;
            spec.heatsink_fin_height_mm=spec.heatsink_fin_height_mm || DEFAULT_HS.finHeightMm;
            spec.heatsink_rth_manual=false;
            spec.heatsink_rth_c_per_w=estimateHeatsinkRth(
              dev,
              spec.heatsink_fin_density_per_cm,
              spec.heatsink_conductivity_w_per_mk,
              spec.heatsink_fin_height_mm,
            );
          }
        }
        return afterParamEdit();
      } else if (target.id==='thRestore') {
        const cur=get(selected);
        const source=defaults.find(d=>d.ref===selected) || catalog.find(d=>d.ref===selected);
        if (cur && source) {
          devices[devices.indexOf(cur)]=structuredClone(source);
          return afterParamEdit();
        }
      } else return;
      render();
    }
    function resolveHoverTemp(node) {
      if (!node || typeof node.closest!=='function' || !result) return null;
      const tempEl=node.closest('[data-hover-temp]');
      if (tempEl && tempEl.dataset.hoverTemp!=='') {
        const v=Number(tempEl.dataset.hoverTemp);
        if (Number.isFinite(v)) return v;
      }
      const refEl=node.closest('[data-hover-ref],[data-ref]');
      const ref=refEl?.dataset.hoverRef || refEl?.dataset.ref;
      if (ref) {
        const r=reading(ref);
        const v=r?.junction_temp_c ?? r?.board_temp_c;
        if (Number.isFinite(v)) return v;
      }
      return null;
    }
    function bindHoverTemp(container) {
      if (!container) return;
      container.addEventListener('pointerover',ev=>{
        view?.setHoverTemp?.(resolveHoverTemp(ev.target));
      });
      container.addEventListener('pointerenter',ev=>{
        const v=resolveHoverTemp(ev.target);
        if (v!=null) view?.setHoverTemp?.(v);
      },true);
      container.addEventListener('pointerleave',ev=>{
        if (ev.target===container || !ev.relatedTarget || !container.contains(ev.relatedTarget)) {
          view?.setHoverTemp?.(null);
          return;
        }
        view?.setHoverTemp?.(resolveHoverTemp(ev.relatedTarget));
      },true);
    }
    function applyDraft() {
      if (!here() || !result || !enabled().length) return;
      const eligible=enabled().filter(d=>!d.spec.pad_heat_only);
      if (!eligible.length) return;
      const activeRefs=new Set(eligible.map(d=>d.ref));
      const other=(state.devicePowers||[]).filter(d=>!activeRefs.has(d.refdes));
      state.devicePowers=other.concat(eligible.map(d=>{
        const s=d.spec;
        const out={refdes:s.refdes,dissipation_w:String(s.dissipation_w)};
        if (s.package_family) out.package_family=s.package_family;
        if (s.layer) out.layer=s.layer;
        if (s.footprint_size_mm) out.footprint_size_mm=s.footprint_size_mm;
        if (s.thermal_model_source?.trim()) {
          const basisStr = s.thermal_model_source.trim();
          out.thermal_model_source = basisStr;
          out.thermal_basis = basisStr;
          out.thermal_source = 'user';
        }
        for (const k of ['theta_ja_c_per_w','theta_jb_c_per_w','theta_jc_c_per_w','heatsink_rth_c_per_w',
            'heatsink_fin_density_per_cm','heatsink_conductivity_w_per_mk','heatsink_fin_height_mm','tj_max_c']) {
          if (s[k]!=null && Number.isFinite(Number(s[k])) && Number(s[k])>0) out[k]=Number(s[k]);
        }
        if (Number(s.heatsink_rth_c_per_w) > 0 && typeof s.heatsink_rth_manual === 'boolean') {
          out.heatsink_rth_manual = s.heatsink_rth_manual;
        }
        return out;
      }));
      const amb = $('thAmbient')?.valueAsNumber;
      if (Number.isFinite(amb)) {
        if (state.intentData && typeof state.intentData === 'object') state.intentData.ambient_temp_c = amb;
        syncAmbientToPhysics();
      }
      state.intentDirty=true;
      state.paramsEditedSinceSolve=true;
      if (typeof syncPhysicsParamStaleTag === 'function') syncPhysicsParamStaleTag();
      updateIntentToggleLabel(); renderDevicePowerEditor();
      close();
      if (!state.intentOpen) $('btnIntentToggle').click();
    }
    function init() {
      const srcHeading = root()?.querySelector('.th-sources .th-heading');
      if (srcHeading && !$('thSmartEstimate')) {
        const estBtn = document.createElement('button');
        estBtn.id = 'thSmartEstimate';
        estBtn.type = 'button';
        estBtn.textContent = '智能估算功耗';
        estBtn.title = '基于功率树拓扑与数据手册自动估算所有未手动编辑器件的耗散功耗';
        estBtn.onclick = () => {
          let filled = 0;
          for (const d of devices) {
            if (d.userEdited || d.assigned || d.spec.output_current_a!=null) continue;
            if (d.estimated_w > 0 && d.group !== '其他器件') {
              d.spec.dissipation_w = d.estimated_w;
              d.enabled = true;
              d.preset = true;
              filled += 1;
            }
          }
          if (filled > 0) {
            changed('已按功率树与数据手册智能估算 ' + filled + ' 个器件功耗（已保留手动设定项），点击「快速热检」求解。', true);
            render();
          } else {
            message('暂无新的可自动估算器件功耗（手动设定项已保留）。', '');
          }
        };
        const resetBtn = $('thReset');
        if (resetBtn && resetBtn.parentNode === srcHeading) {
          srcHeading.insertBefore(estBtn, resetBtn);
        } else {
          srcHeading.appendChild(estBtn);
        }
      }
      view=createThermalCanvas(ref=>showDevice(ref,false),{
        getHeatsinkInfo,
        severity(row) {
          const cls=status(row)[1];
          return cls==='th-error'?'fail':cls==='th-good'?'ok':'warn';
        },
        onClear(){
          if (selected) { selected=null; render(); }
          if (typeof clearEdaHighlights==='function') clearEdaHighlights();
        },
        onCycleLayer(step){
          const n = scene?.layers?.length || 0;
          if (!scene || n < 2) return;
          face = (face + step + n) % n;
          render();
        },
        onCycleDevice(step){
          if (!devices.length) return;
          const idx=devices.findIndex(d=>d.ref===selected);
          const next=idx<0 ? 0 : (idx+step+devices.length)%devices.length;
          showDevice(devices[next].ref);
        },
      });
      $('btnVoltageDrop').onclick=()=>{ if (active()) close(); };
      $('btnThermal').onclick=()=>{ if (!active()) open(); };
      $('thSolve').onclick=()=>scene?solve():open();
      $('thRetryResistance').onclick=retryResistance;
      if ($('thCancel')) $('thCancel').onclick=cancelSolve;
      if ($('thBaseline')) $('thBaseline').onclick=()=>{
        if (baseline) baseline = null;
        else if (result) baseline = captureBaseline(result);
        render();
      };
      $('thReset').onclick=reset;
      const redrawThermalLayout = () => {
        if (typeof requestAnimationFrame === 'function') {
          requestAnimationFrame(() => view?.update?.(scene, result, face, devices, selected));
        } else {
          view?.update?.(scene, result, face, devices, selected);
        }
      };
      $('thFold').onclick=()=>{
        const folded=root().querySelector('.th-grid').classList.toggle('folded');
        $('thFold').textContent=folded?'展开':'收起';
        $('thFold').setAttribute('aria-expanded',String(!folded));
        redrawThermalLayout();
      };
      const setSourcesFolded=(folded)=>{
        const grid=root().querySelector('.th-grid');
        if (!grid) return;
        grid.classList.toggle('sources-folded',Boolean(folded));
        if ($('thSourcesFold')) $('thSourcesFold').setAttribute('aria-expanded',String(!folded));
        if ($('thShowSources')) $('thShowSources').hidden=!folded;
        redrawThermalLayout();
      };
      const setInspectorFolded=(folded)=>{
        const grid=root().querySelector('.th-grid');
        if (!grid) return;
        grid.classList.toggle('inspector-folded',Boolean(folded));
        if ($('thInspectorFold')) $('thInspectorFold').setAttribute('aria-expanded',String(!folded));
        if ($('thShowInspector')) $('thShowInspector').hidden=!folded;
        redrawThermalLayout();
      };
      if ($('thSourcesFold')) $('thSourcesFold').onclick=()=>setSourcesFolded(true);
      if ($('thShowSources')) $('thShowSources').onclick=()=>setSourcesFolded(false);
      if ($('thInspectorFold')) $('thInspectorFold').onclick=()=>setInspectorFolded(true);
      if ($('thShowInspector')) $('thShowInspector').onclick=()=>setInspectorFolded(false);
      if ($('thMetricsFold')) {
        $('thMetricsFold').onclick=()=>{
          const folded=root().classList.toggle('th-metrics-folded');
          $('thMetricsFold').textContent=folded?'指标 ▾':'指标 ▴';
          $('thMetricsFold').setAttribute('aria-expanded',String(!folded));
          redrawThermalLayout();
        };
      }
      $('thApply').onclick=applyDraft;
      root().addEventListener('change',change);
      root().addEventListener('click',click);
      for (const id of ['thList','thTable','thDevice','thMetrics']) bindHoverTemp($(id));
      $('thTable').onkeydown=ev=>{
        if (ev.target instanceof HTMLTableRowElement && ['Enter',' '].includes(ev.key)) { ev.preventDefault(); ev.target.click(); }
      };
      $('btnIntentToggle').addEventListener('click',()=>{ if (active()) close(); },true);
      for (const id of ['inputVoltage','inputCurrent']) $(id)?.addEventListener('change',()=>{
        if (!active() || !scene) return;
        if (id==='inputCurrent') {
          userEditedJouleCurrent = false;
          $('thCurrent').value=$(id).value;
        }
        if (!$('thJoule').checked) return;
        afterParamEdit();
      });
      $('phyAdvAmbientTempC')?.addEventListener('change', () => {
        if (!scene) return;
        const nextAmb = resolveDefaultAmbientC();
        if ($('thAmbient') && $('thAmbient').valueAsNumber !== nextAmb) {
          $('thAmbient').value = String(nextAmb);
          syncAutoHeatsinkRth();
          if (active()) afterParamEdit();
          else if (result) resultStale = true;
        }
      });
      Bus.on('context',sync);
      Bus.on('navigate',sync);
      sync();
    }
    return {init,sync};
  })();
