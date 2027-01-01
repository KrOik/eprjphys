  const ThermalStudy = (() => {
    const esc = escapeHtml;
    let chassisContacts = [];
    let edgeClamps = [];
    let transientDefaultWaveform = null;
    const thInput = id => /** @type {HTMLInputElement} */ ($(id));
    const fmt = (n, digits=1) => {
      if (!Number.isFinite(n)) return '—';
      const shown=n.toFixed(digits);
      return Number(shown)===0 ? (0).toFixed(digits) : shown;
    };
    const checked = on => on ? 'checked' : '';
    const option = (value, text) => `<option value="${esc(value)}">${esc(text)}</option>`;
    const line = (title, value) => `<div class="th-line"><span>${title}</span><b class="th-mono">${value}</b></div>`;
    const temp = v => Number.isFinite(v) ? fmt(v)+' °C' : '—';
    const watt = (v, digits=4) => Number.isFinite(v) ? fmt(v,digits)+' W' : '—';
    const powerValue = v => Number.isFinite(v) && v>0 && v<0.1 ? String(Number(v.toPrecision(4))) : fmt(v,3);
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
    const boardOnly = row => row?.temperature_kind==='board_only' || row?.pad_heat_only ||
      row?.model_kind==='surface' || !Number.isFinite(row?.junction_temp_c);
    // Leave the selected field and its heat flows intact. Device labels and margins
    // use the finest available estimate, while errors on either grid remain visible.
    function deviceReading(row) {
      const junction=!boardOnly(row);
      if (!junction) {
        // A package limit is a junction limit, never a board-temperature margin.
        row={...row, junction_temp_c:null, margin_c:null, over_temp:false};
      }
      const fine=row.mesh_reference_temp_c;
      if (!Number.isFinite(fine)) return row;
      const selectedTemp=junction ? row.junction_temp_c : row.board_temp_c;
      const limit=junction ? row.tj_max_c : null;
      return {...row, selected_temp_c:selectedTemp,
        [junction?'junction_temp_c':'board_temp_c']:fine,
        margin_c:Number.isFinite(limit) ? limit-fine : null,
        over_temp:row.over_temp || row.margin_c<0 || (Number.isFinite(limit) && fine>limit)};
    }
    function meshReport() {
      const panel=$('thMeshReport');
      panel.hidden=!result || result.mode==='transient';
      if (!result || result.mode==='transient') return;
      const history=result.mesh_history || [];
      const ok=meshVerified(result);
      const label=ok?'网格已收敛':result.mesh_converged===false?'网格未收敛':'网格未复核';
      const summary=panel.querySelector('summary');
      if (!summary) return;
      summary.className=result.mesh_converged===false?'th-warn':'';
      summary.textContent=!Number.isFinite(result.mesh_reference_mm) && result.mesh_converged==null
        ? pitchText(result.dx_mm)+(result.mesh_pending?' · 网格复核中…':' · 网格未复核，可勾选「自适应网格复核」检查温差')
        : [label,'温度图 '+pitchText(result.dx_mm),'最细 '+pitchText(result.mesh_reference_mm),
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
      const current=r.output_current_a ?? solvedDevice(r.refdes)?.output_current_a ?? r.estimated_iout_a;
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
    function globalReview(includeMesh=true) {
      if (!result) return [];
      const reasons=[];
      const req=result.solved_request;
      const missing=result.solved_missing_sources;
      if (missing.length) {
        const examples=missing.slice(0,3).join('、');
        reasons.push(examples+(missing.length>3?' 等 '+missing.length+' 项':'')+' 功耗未填写，结果仅覆盖已启用热源');
      }
      if (state.boardDirty) reasons.push('板卡已变更');
      if (resultStale) reasons.push('参数已修改，需重算');
      if (!result.boundary_converged) reasons.push('边界迭代未收敛');
      if (req.joule && result.feedback_converged!==true) reasons.push('电热反馈未收敛');
      if (req.connector_cooling && !req.connector_conductance_w_per_k) reasons.push('端子散热为估算值');
      if (includeMesh && !meshVerified(result)) reasons.push(result.mesh_converged===false?'自适应网格未收敛':'网格复核未完成');
      if (result.heat_balance_ok===false || !Number.isFinite(result.heat_balance_error_w) ||
          !Number.isFinite(result.total_thermal_power_w) ||
          Math.abs(result.heat_balance_error_w)>Math.max(1e-7,1e-4*result.total_thermal_power_w)) reasons.push('热收支未核实');
      if (result.legacyRatings) reasons.push('引擎缺少额定值校核，请更新配套引擎');
      return reasons;
    }
    const ratingSourceHint='额定值来源待核对';
    function review(r) {
      const reasons=[...(r.review_reasons || [])];
      if (result?.solved_estimates.has(r.refdes)) reasons.push('功耗为估算值，需核对实际工况');
      if (boardOnly(r)) return [...new Set(reasons)];
      if (!r.rating_source) reasons.push(ratingSourceHint);
      if (!Number.isFinite(r.mesh_reference_temp_c) || !Number.isFinite(r.mesh_delta_c)) reasons.push('缺少器件网格复核值');
      if (r.thermal_source==='user' && !r.thermal_model_source?.trim()) reasons.push('手动热阻缺少标定依据');
      else if (!['user','datasheet_catalog'].includes(r.thermal_source) && !r.thermal_model_source?.trim()) reasons.push('热参数依据待核对');
      if (!Number.isFinite(r.margin_c) || !Number.isFinite(r.junction_temp_c)) reasons.push('结温或温限未知');
      return [...new Set(reasons)];
    }
    function status(row) {
      if (!row) return ['待确认','th-warn'];
      if (violations(row).length) return [row.over_temp || row.margin_c<0 ? '超温':'超限','th-error'];
      if (boardOnly(row)) return ['仅板温','th-warn'];
      if (globalReview().length || review(row).length) return ['待核对','th-warn'];
      return row.margin_c<10 ? ['裕量偏低','th-warn'] : ['已核项通过','th-good'];
    }
    function ldoPower(d,current) {
      const {vin_v:vin,vout_v:vout,iq_a:iq}=d;
      if (![current,vin,vout,iq].every(Number.isFinite) || vin<=vout || vout<=0 || iq<0) return null;
      return Number(((vin-vout)*current+vin*iq).toPrecision(10));
    }
    function useOperatingPoint(d,watts,basis) {
      d.spec.dissipation_w=watts;
      d.enabled=watts>0;
      d.assigned=true;
      d.userEdited=false;
      d.preset=true;
      d.power_source='circuit_derived';
      d.power_basis=basis;
      d.power_confidence='medium';
    }
    function currentPower(d) {
      const s=d.spec;
      if (d.current_model==='ldo' && Number.isFinite(s.output_current_a)) {
        const watts=ldoPower(d,s.output_current_a);
        if (watts!=null) return {watts,basis:'实际输出 '+s.output_current_a+' A，压差 '+fmt(d.vin_v-d.vout_v,3)+' V，静态电流 '+fmt(d.iq_a*1000,3)+' mA'};
      }
      const amps=s.operating_current_a;
      if (!(amps>0)) return null;
      if (d.current_model==='load' && s.operating_voltage_v>0) {
        return {watts:s.operating_voltage_v*amps,basis:'单路负载 '+s.operating_voltage_v+' V × '+amps+' A'};
      }
      if (d.current_model==='resistive' && s.resistance_ohm>0) {
        return {watts:amps*amps*s.resistance_ohm,basis:'导通损耗 ('+amps+' A RMS)² × '+s.resistance_ohm+' Ω'};
      }
      return null;
    }
    const currentByNet=new Map();
    const railEnabledByNet=new Map();
    const railGndByNet=new Map();
    let userEditedRailSelection=false;
    let scene, catalog, view, owner, controller, result, selected, signature, jouleKey;
    let resistance = null, baseline = null, resultStale = false;
    /** @type {ReturnType<typeof setTimeout> | null} */
    let solveTimer = null;
    let elapsedTimer = null;
    let lastSolveElapsedMs = 0, userToggledAutoSolve = false;
    let naturalMode='horizontal', localAmbient=false;
    let devices=[], defaults=[], packages=new Map(), face=0;
    let sinkDraft=null;
    let filter='all', table='rank', busy=false, loadFailed=false, revision=0, net;
    const closedGroups=new Set();
    let transientSnapIdx=-1;
    /** @type {ReturnType<typeof setInterval> | null} */
    let scrubPlayTimer=null;
    let scrubRafId=0;
    /** @type {number | null} */
    let scrubPendingIdx=null;
    /** @type {ReturnType<typeof setTimeout> | null} */
    let scrubSettleTimer=null;
    let scrubActive=false;
    let transientChartResult=null;
    /** @type {string | null} */
    let transientChartSelected=null;
    const SCRUB_SETTLE_DELAY_MS=150;
    const isTransientMode = () => ($('thMode')?.value || 'steady') === 'transient';
    const fmtTimeS = sec => {
      if (!Number.isFinite(sec)) return '—';
      const a = Math.abs(sec);
      if (a > 0 && a < 1e-3) return fmt(sec * 1e6, 1) + ' µs';
      if (a > 0 && a < 1) return fmt(sec * 1e3, 2) + ' ms';
      return fmt(sec, a < 10 ? 3 : 2) + ' s';
    };
    const WAVEFORM_LABELS = {
      constant: '恒定功耗',
      step: '阶跃上电',
      pulse: '单次脉冲',
      duty_cycle: '周期占空比',
      cooldown: '断电冷却',
    };
    function ensureWaveform(spec) {
      if (!spec.waveform || typeof spec.waveform !== 'object') {
        spec.waveform = { kind: 'constant', scale: 1.0, idle_scale: 0.0 };
      }
      return spec.waveform;
    }
    function cleanWaveformForRequest(wf) {
      if (!wf || !wf.kind || wf.kind === 'constant') return null;
      const out = { kind: wf.kind };
      if (Number.isFinite(Number(wf.scale))) out.scale = Number(wf.scale);
      if (Number.isFinite(Number(wf.idle_scale))) out.idle_scale = Number(wf.idle_scale);
      if (wf.kind === 'step' && Number.isFinite(Number(wf.t_start_s))) out.t_start_s = Number(wf.t_start_s);
      if (wf.kind === 'pulse') {
        if (Number.isFinite(Number(wf.t_start_s))) out.t_start_s = Number(wf.t_start_s);
        if (Number.isFinite(Number(wf.pulse_width_s))) out.pulse_width_s = Number(wf.pulse_width_s);
      }
      if (wf.kind === 'duty_cycle') {
        if (Number.isFinite(Number(wf.t_start_s))) out.t_start_s = Number(wf.t_start_s);
        if (Number.isFinite(Number(wf.period_s))) out.period_s = Number(wf.period_s);
        if (Number.isFinite(Number(wf.duty_cycle))) out.duty_cycle = Number(wf.duty_cycle);
      }
      if (wf.kind === 'cooldown' && Number.isFinite(Number(wf.t_off_s))) out.t_off_s = Number(wf.t_off_s);
      return out;
    }
    function applyTransientPreset(preset) {
      const setVal = (id, v) => { const el = $(id); if (el) el.value = String(v); };
      let wf = null;
      if (preset === 'step') {
        setVal('thDurationS', 10); setVal('thNSteps', 40); setVal('thInitialState', 'ambient'); setVal('thSnapshots', 8);
        wf = { kind: 'step', t_start_s: 0.5, scale: 1.0, idle_scale: 0.0 };
      } else if (preset === 'pulse_50ms') {
        setVal('thDurationS', 0.2); setVal('thNSteps', 40); setVal('thInitialState', 'ambient'); setVal('thSnapshots', 8);
        wf = { kind: 'pulse', t_start_s: 0.01, pulse_width_s: 0.05, scale: 2.0, idle_scale: 0.0 };
      } else if (preset === 'duty_20') {
        setVal('thDurationS', 5); setVal('thNSteps', 50); setVal('thInitialState', 'ambient'); setVal('thSnapshots', 10);
        wf = { kind: 'duty_cycle', t_start_s: 0.0, period_s: 1.0, duty_cycle: 0.2, scale: 1.5, idle_scale: 0.0 };
      } else if (preset === 'cooldown') {
        setVal('thDurationS', 30); setVal('thNSteps', 40); setVal('thInitialState', 'steady_preheat'); setVal('thSnapshots', 8);
        wf = { kind: 'cooldown', t_off_s: 0.0, scale: 1.0, idle_scale: 0.0 };
      }
      transientDefaultWaveform = wf ? { ...wf } : null;
      if (wf) {
        for (const d of enabled()) d.spec.waveform = { ...wf };
      }
    }
    function cancelPendingScrub() {
      if (scrubRafId) {
        if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(scrubRafId);
        scrubRafId = 0;
      }
      scrubPendingIdx = null;
      if (scrubSettleTimer !== null) {
        clearTimeout(scrubSettleTimer);
        scrubSettleTimer = null;
      }
    }
    function scheduleScrubSettle() {
      if (scrubSettleTimer !== null) clearTimeout(scrubSettleTimer);
      scrubSettleTimer = setTimeout(() => {
        scrubSettleTimer = null;
        settleScrub();
      }, SCRUB_SETTLE_DELAY_MS);
    }
    function settleScrub(explicitIdx) {
      const hadPending = scrubActive || scrubRafId !== 0 || scrubSettleTimer !== null || scrubPendingIdx !== null;
      const pendingIdx = scrubPendingIdx;
      cancelPendingScrub();
      scrubActive = false;
      const snaps = result?.mode === 'transient' && Array.isArray(result.transient?.snapshots)
        ? result.transient.snapshots
        : [];
      if (!snaps.length) return;
      const rawIdx = explicitIdx != null ? explicitIdx : (pendingIdx != null ? pendingIdx : transientSnapIdx);
      const clampedIdx = Math.max(0, Math.min(snaps.length - 1, Math.round(rawIdx)));
      if (!hadPending && clampedIdx === transientSnapIdx) return;
      setScrubIndex(clampedIdx, { scrubbing: false });
    }
    function stopScrubPlay(opts) {
      const wasPlaying = scrubPlayTimer !== null;
      const wasScrubbing = scrubActive;
      if (scrubPlayTimer !== null) {
        clearInterval(scrubPlayTimer);
        scrubPlayTimer = null;
      }
      cancelPendingScrub();
      scrubActive = false;
      const playBtn = $('thScrubPlay');
      if (playBtn) {
        playBtn.setAttribute('aria-pressed', 'false');
        playBtn.textContent = '▶ 播放';
      }
      if ((!opts || opts.settle !== false) && (wasPlaying || wasScrubbing)) {
        const snaps = result?.mode === 'transient' && Array.isArray(result.transient?.snapshots)
          ? result.transient.snapshots
          : [];
        if (snaps.length) {
          setScrubIndex(transientSnapIdx >= 0 ? transientSnapIdx : snaps.length - 1, { scrubbing: false });
        }
      }
    }
    function activeCanvasResult() {
      if (!result) return null;
      const snaps = result.mode === 'transient' && Array.isArray(result.transient?.snapshots)
        ? result.transient.snapshots
        : null;
      if (!snaps || !snaps.length) return result;
      const idx = transientSnapIdx >= 0 && transientSnapIdx < snaps.length ? transientSnapIdx : snaps.length - 1;
      const snap = snaps[idx];
      if (!snap || !Array.isArray(snap.fields) || !snap.fields.length) return result;
      const out = {
        ...result,
        fields: snap.fields,
        solid_voxels: Array.isArray(snap.solid_voxels) ? snap.solid_voxels : result.solid_voxels,
        _snapshot_index: idx,
        peak_temp_c: Number.isFinite(snap.peak_temp_c) ? snap.peak_temp_c : result.peak_temp_c,
        min_temp_c: Number.isFinite(snap.min_temp_c) ? snap.min_temp_c : result.min_temp_c,
      };
      const lockEl = /** @type {HTMLInputElement | null} */ ($('thScrubLockScale'));
      if (!lockEl || lockEl.checked) {
        const sMin = result.transient?.snapshot_scale_min_c;
        const sMax = result.transient?.snapshot_scale_max_c;
        if (Number.isFinite(sMin) && Number.isFinite(sMax) && sMax > sMin) {
          out._locked_scale_min_c = sMin;
          out._locked_scale_max_c = sMax;
        }
      }
      return out;
    }
    function syncScrubberUI() {
      const bar = $('thScrubberBar');
      if (!bar) return;
      const snaps = result?.mode === 'transient' && Array.isArray(result.transient?.snapshots)
        ? result.transient.snapshots
        : [];
      bar.hidden = snaps.length === 0;
      if (!snaps.length) {
        stopScrubPlay({ settle: false });
        return;
      }
      const idx = transientSnapIdx >= 0 && transientSnapIdx < snaps.length ? transientSnapIdx : snaps.length - 1;
      transientSnapIdx = idx;
      const range = /** @type {HTMLInputElement | null} */ ($('thScrubRange'));
      if (range) {
        range.min = '0';
        range.max = String(Math.max(0, snaps.length - 1));
        range.value = String(idx);
        range.disabled = snaps.length <= 1;
      }
      const snap = snaps[idx];
      const lbl = $('thScrubTime');
      if (lbl && snap) {
        lbl.textContent = 't = ' + fmtTimeS(snap.time_s) + ' · 峰值 ' + temp(snap.peak_temp_c) + ' · 帧 ' + (idx + 1) + '/' + snaps.length;
      }
    }
    function formatTransientScrubValueText(snap, idx, total) {
      if (!snap) return '无可用瞬态快照';
      return 't = ' + fmtTimeS(snap.time_s) + '，峰值 ' + temp(snap.peak_temp_c) + '，帧 ' + (idx + 1) + '/' + total;
    }
    function updateTransientPlayhead() {
      if (table !== 'transient') return false;
      if (!result || transientChartResult !== result || transientChartSelected !== (selected || null)) {
        return false;
      }
      const tableEl = $('thTable');
      const svg = tableEl ? /** @type {SVGElement | null} */ (tableEl.querySelector('.th-transient-svg')) : null;
      if (!svg) return false;
      const snaps = result.mode === 'transient' && Array.isArray(result.transient?.snapshots)
        ? result.transient.snapshots
        : [];
      if (!snaps.length) return false;
      const idx = Math.max(0, Math.min(snaps.length - 1, transientSnapIdx >= 0 ? transientSnapIdx : snaps.length - 1));
      const snap = snaps[idx];
      const cursor = svg.querySelector('.th-transient-cursor');
      if (!cursor) return false;
      if (!snap || !Number.isFinite(snap.time_s)) return false;
      const tMin = Number(svg.dataset.tMin ?? svg.getAttribute('data-t-min'));
      const tMax = Number(svg.dataset.tMax ?? svg.getAttribute('data-t-max'));
      const plotL = Number(svg.dataset.plotLeft ?? svg.getAttribute('data-plot-left'));
      const plotW = Number(svg.dataset.plotWidth ?? svg.getAttribute('data-plot-width'));
      if (!Number.isFinite(tMin) || !Number.isFinite(tMax) || !(tMax > tMin)
        || !Number.isFinite(plotL) || !Number.isFinite(plotW) || !(plotW > 0)) {
        return false;
      }
      const xStr = (plotL + ((snap.time_s - tMin) / (tMax - tMin)) * plotW).toFixed(1);
      cursor.setAttribute('x1', xStr);
      cursor.setAttribute('x2', xStr);
      svg.setAttribute('aria-valuemin', '0');
      svg.setAttribute('aria-valuemax', String(Math.max(0, snaps.length - 1)));
      svg.setAttribute('aria-valuenow', String(idx));
      svg.setAttribute('aria-valuetext', formatTransientScrubValueText(snap, idx, snaps.length));
      return true;
    }
    function setScrubIndex(nextIdx, opts) {
      const snaps = result?.mode === 'transient' && Array.isArray(result.transient?.snapshots)
        ? result.transient.snapshots
        : [];
      if (!snaps.length) return;
      const scrubbing = Boolean(opts && opts.scrubbing);
      transientSnapIdx = Math.max(0, Math.min(snaps.length - 1, Math.round(nextIdx)));
      syncScrubberUI();
      view?.update?.(scene, activeCanvasResult(), face, devices, selected, { scrubbing });
      if (table === 'transient' && !updateTransientPlayhead()) rank();
    }
    const STATUS_LABELS = {
      component_area:'器件区域均匀入板',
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
    const solvedDevice = ref => result?.solved_request.devices.find(d=>d.refdes===ref);
    const bottom = d => (scene?.layers?.length || 0)>1 && d?.layer===scene.layers.at(-1)?.name;
    const bottomIdx = () => Math.max(0, (scene?.layers?.length || 1) - 1);
    const layerIdxOf = layerName => {
      const idx = (scene?.layers || []).findIndex(l => l && l.name === layerName);
      return idx >= 0 ? idx : (bottom({ layer: layerName }) ? bottomIdx() : 0);
    };
    const side = d => bottom(d) ? '底层' : '顶层';
    const fmtSigned = (v, digits=1) => {
      if (!Number.isFinite(v)) return '—';
      const shown=fmt(v,digits);
      return (Number(shown)>0 ? '+' : '') + shown;
    };
    const fmtDeltaHtml = (cur, base, lowerIsBetter=true, digits=1) => {
      if (!Number.isFinite(cur) || !Number.isFinite(base)) return '';
      const d = cur - base;
      const cls = Math.abs(d) < 0.05 ? '' : ((lowerIsBetter ? d < 0 : d > 0) ? 'th-good' : 'th-error');
      return `<span class="th-delta ${cls}">较基准 ${fmtSigned(d,digits)} °C</span>`;
    };
    function resolveDefaultAmbientC() {
      const advEl = /** @type {HTMLInputElement | null} */ ($('phyAdvAmbientTempC'));
      const rawStr = String(advEl?.value || '').trim();
      const rawAmb = Number(rawStr);
      if (rawStr !== '' && Number.isFinite(rawAmb)) return rawAmb;
      const ruleAmb = typeof getActiveDesignRules === 'function' ? Number(getActiveDesignRules()?.ambientTempC) : NaN;
      if (Number.isFinite(ruleAmb)) return ruleAmb;
      const intentAmb = Number(state.intentData?.ambient_temp_c ?? 25);
      return Number.isFinite(intentAmb) ? intentAmb : 25;
    }
    function syncAmbientToPhysics() {
      const amb = $('thAmbient')?.valueAsNumber;
      if (!Number.isFinite(amb) || amb < -40 || amb > 150) return;
      const advEl = /** @type {HTMLInputElement | null} */ ($('phyAdvAmbientTempC'));
      if (advEl && (String(advEl.value ?? '').trim() === '' || Number(advEl.value) !== amb)) {
        advEl.value = String(amb);
        AppStore.patchIntent({ paramsEditedSinceSolve: true });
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
        rise_c: Number.isFinite(finestPeak) ? finestPeak-data.solved_ambient_c : null,
        cooling: data.solved_cooling,
        electrical: electricalDescription(data.solved_request),
        max_junction_temp_c: junctions[0]?.junction_temp_c ?? null,
        lowest_margin_c: worst?.margin_c ?? null,
        total_power_w: solvedPower(data),
        ambient_c: data.solved_ambient_c,
        devices: devMap,
      };
    }
    const enabled = () => devices.filter(d=>d.enabled);
    // A user-selected operating point is also a preset, but has been accepted.
    const unconfirmedEstimate = d => d.preset && !d.assigned;
    const pendingPower = d => !(d.spec.dissipation_w>0) || (d.enabled && unconfirmedEstimate(d));
    const missingSources = () => devices.filter(d=>d.needs_power_input && !d.enabled && !d.assigned);
    const intentKey = () => JSON.stringify(state.devicePowers);
    const hoverAttr = v => Number.isFinite(v) ? ` data-hover-temp="${v}"` : '';
    const activeVoltageV = () => {
      const v = $('inputVoltage')?.valueAsNumber;
      if (Number.isFinite(v) && v > 0) return v;
      const sv = Number(state.analysis?.summary?.voltage_v ?? state.analysis?.summary?.nominal_voltage_v);
      return Number.isFinite(sv) && sv > 0 ? sv : 3.3;
    };
    const railInfoFor = railNet => state.rails?.find(r=>r?.net===railNet)
      || state.intentData?.rails?.find(r=>r?.net===railNet) || null;
    const railInfo = () => railInfoFor(net);
    function availableJouleRails() {
      const seen=new Set();
      const out=[];
      const push = r => {
        const name=String(r?.net || '').trim();
        if (!name || seen.has(name)) return;
        seen.add(name);
        out.push(r);
      };
      for (const r of (state.rails || [])) push(r);
      for (const r of (state.intentData?.rails || [])) push(r);
      if (net && !seen.has(net)) out.push({net});
      return out;
    }
    function railCurrentValue(railNet) {
      // Never copy the voltage-drop toolbar, stress budget or a previous DC run.
      const saved=currentByNet.get(railNet);
      if (saved !== undefined) return saved.value;
      const declared=railInfoFor(railNet)?.operating_current_a;
      return declared>0 ? String(declared) : '';
    }
    function ensureRailState(railNet) {
      if (!railEnabledByNet.has(railNet)) railEnabledByNet.set(railNet, railNet===net);
      if (!railGndByNet.has(railNet)) railGndByNet.set(railNet, true);
      const current=railCurrentValue(railNet);
      const saved=currentByNet.get(railNet);
      return {
        net: railNet,
        enabled: Boolean(railEnabledByNet.get(railNet)),
        current,
        estimated: Boolean(saved?.estimated),
        include_loop_gnd: Boolean(railGndByNet.get(railNet)),
      };
    }
    function syncJouleRailDefaults(resetAll=false) {
      const rails=availableJouleRails();
      if (resetAll) {
        railEnabledByNet.clear();
        railGndByNet.clear();
        userEditedRailSelection=false;
      }
      if (!userEditedRailSelection) {
        for (const r of rails) railEnabledByNet.set(r.net, r.net===net);
        if (net) railEnabledByNet.set(net, true);
      }
      for (const r of rails) ensureRailState(r.net);
    }
    function enabledJouleRails() {
      return availableJouleRails().map(r=>ensureRailState(r.net)).filter(r=>r.enabled);
    }
    function invalidEnabledJouleRail() {
      return enabledJouleRails().find(r=>!(Number(r.current)>0)) || null;
    }
    function railVoltageV(railNet) {
      if (railNet===net) return activeVoltageV();
      const v=Number(railInfoFor(railNet)?.nominal_voltage_v);
      return Number.isFinite(v) && v>0 ? v : 3.3;
    }
    function trialPortsForNet(railNet, amps) {
      const {source_refs,sink_refs,sink_currents,sink_weights}=getActiveBoundaryOverrides(railNet,Number(amps));
      return {source_refs,sink_refs,sink_currents,sink_weights};
    }
    function fmtCopperLoss(w) {
      const val=Number(w);
      if (!Number.isFinite(val) || val<=0) return '0.00 W';
      return val>=0.1 ? fmt(val,2)+' W' : fmt(val*1000,1)+' mW';
    }
    function renderJouleRails() {
      const box=$('thDC');
      if (!box) return;
      const jouleOn=thInput('thJoule').checked;
      box.hidden=!jouleOn;
      if (!jouleOn) return;
      const rails=availableJouleRails();
      const states=rails.map(r=>ensureRailState(r.net));
      const enabledCount=states.filter(s=>s.enabled).length;
      const selectAll=/** @type {HTMLInputElement | null} */ ($('thRailsSelectAll'));
      if (selectAll) {
        selectAll.checked=states.length>0 && enabledCount===states.length;
        selectAll.indeterminate=enabledCount>0 && enabledCount<states.length;
      }
      const countEl=$('thRailsCount');
      if (countEl) countEl.textContent=`(${enabledCount}/${states.length})`;
      const suggestBtn=$('thUseSuggested');
      if (suggestBtn) {
        const targets=enabledCount>0 ? states.filter(s=>s.enabled) : states;
        const canSuggest=targets.some(s=>{
          const sug=railInfoFor(s.net)?.suggested_current_a;
          return sug>0 && Number(s.current)!==sug;
        });
        suggestBtn.hidden=!canSuggest;
        if (canSuggest && targets.length===1) {
          const sug=railInfoFor(targets[0].net)?.suggested_current_a;
          suggestBtn.textContent=sug>0 ? '采用估算 '+sug+' A' : '采用估算电流';
        } else {
          suggestBtn.textContent='采用估算电流';
        }
      }
      const list=$('thRailList');
      if (list) {
        const existingRows=Array.from(list.querySelectorAll('.th-rail-row'));
        const sameOrder=existingRows.length===states.length
          && existingRows.every((row,i)=>row.getAttribute('data-rail-net')===states[i].net);
        if (!sameOrder) {
          list.innerHTML=states.map(s=>{
            const info=railInfoFor(s.net);
            const ports=trialPortsForNet(s.net, Number(s.current));
            const src=ports.source_refs?.join('、'), snk=ports.sink_refs?.join('、');
            const portHint=src || snk ? `${src || '自动供电端'} → ${snk || '自动负载端'}` : '自动识别供电端和负载端';
            const stressHint=info?.stress_current_a>0 ? ` · 压力测试 ${info.stress_current_a} A（未代入）` : '';
            const title=`${s.net} · ${portHint}${stressHint}`;
            return `<div class="th-rail-row${s.enabled?'':' is-off'}" role="listitem" data-rail-net="${esc(s.net)}">`+
              `<label class="th-rail-name" title="${esc(title)}">`+
                `<input type="checkbox" data-rail-enable="${esc(s.net)}"${s.enabled?' checked':''}>`+
                `<span class="th-rail-net">${esc(s.net)}</span>`+
              `</label>`+
              `<div class="th-rail-controls">`+
                `<span class="th-rail-curr-wrap">`+
                  `<input type="number" class="th-rail-curr" data-rail-current="${esc(s.net)}" min="0.000001" step="any" placeholder="电流" aria-label="${esc(s.net)} 工作电流" value="${esc(s.current)}">`+
                  `<span>A</span>`+
                `</span>`+
                `<label class="th-rail-gnd" title="同时计入 ${esc(s.net)} 的地回流铜损">`+
                  `<input type="checkbox" data-rail-gnd="${esc(s.net)}"${s.include_loop_gnd?' checked':''}>`+
                  `<span>含地</span>`+
                `</label>`+
              `</div>`+
            `</div>`;
          }).join('');
        } else {
          for (let i=0; i<states.length; i++) {
            const s=states[i], row=existingRows[i];
            row.classList.toggle('is-off', !s.enabled);
            const en=/** @type {HTMLInputElement | null} */ (row.querySelector('[data-rail-enable]'));
            if (en) en.checked=s.enabled;
            const cur=/** @type {HTMLInputElement | null} */ (row.querySelector('[data-rail-current]'));
            if (cur && document.activeElement!==cur && cur.value!==s.current) cur.value=s.current;
            const gnd=/** @type {HTMLInputElement | null} */ (row.querySelector('[data-rail-gnd]'));
            if (gnd) gnd.checked=s.include_loop_gnd;
          }
        }
      }
      const summary=$('thJouleSummary');
      if (summary) {
        const req=result?.solved_request;
        const solvedJoule=Boolean(result && req?.joule && (Number(result.joule_power_w)>0 || result.joule_rails?.length));
        const missing=invalidEnabledJouleRail();
        let line1;
        if (solvedJoule) {
          const totalW=Number(result.joule_power_w) || 0;
          const groundW=Number(result.ground_joule_power_w) || 0;
          const supplyW=Number.isFinite(Number(result.supply_joule_power_w))
            ? Number(result.supply_joule_power_w) : Math.max(0, totalW - groundW);
          line1=`累计铜损: <b class="th-rail-loss-val">${esc(fmtCopperLoss(totalW))}</b> (供电 ${esc(fmtCopperLoss(supplyW))} + 地回流 ${esc(fmtCopperLoss(groundW))})`;
        } else if (enabledCount===0) {
          line1='请至少勾选一个供电网络';
        } else if (missing) {
          line1=`请为 ${esc(missing.net)} 填写工作电流 (A)`;
        } else {
          line1=`已选 ${enabledCount}/${states.length} 路供电网络`;
        }
        summary.innerHTML=`<div class="th-rail-loss">${line1}</div><div class="th-rail-note">各网络铜损独立求解后叠加至热场</div>`;
      }
    }
    function jouleInputs() {
      const entries=enabledJouleRails().map(r=>{
        const amps=Number(r.current);
        return {
          net: r.net,
          current_a: amps,
          voltage_v: railVoltageV(r.net),
          ...trialPortsForNet(r.net, amps),
          include_loop_gnd: r.include_loop_gnd,
        };
      });
      if (entries.length===1) {
        return { ...entries[0], joule_rails: entries };
      }
      return { joule_rails: entries };
    }
    const currentJouleKey = () => thInput('thJoule').checked ? JSON.stringify(jouleInputs()) : null;
    const electricalDescription = req => {
      if (!req.joule) return '未计入焦耳热';
      if (Array.isArray(req.joule_rails) && req.joule_rails.length > 1) {
        return req.joule_rails.map(r=>r.net+' '+r.current_a+' A'+(r.include_loop_gnd?'+地':'')).join(' + ');
      }
      const single = Array.isArray(req.joule_rails) && req.joule_rails.length === 1 ? req.joule_rails[0] : req;
      return single.net+' · '+single.current_a+' A · '+(single.include_loop_gnd?'含地回流':'仅供电铜损');
    };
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
      stopScrubPlay({ settle: false });
      controller?.abort();
      controller=null;
      if (resistance) resistance.pending=false;
      unlockTemperature();
    }
    function unlockTemperature() {
      if (elapsedTimer!==null) clearInterval(elapsedTimer);
      elapsedTimer=null;
      busy=false;
      $('thSolve').textContent=isTransientMode() ? '▶ 瞬态求解' : '▶ 快速热检';
      $('thSolve').disabled=false;
      setCancelVisible(false);
      root().removeAttribute('aria-busy');
    }
    function cancelSolve() {
      if (!busy && !solveTimer && resistance?.pending) {
        resistance.paused=true;
        invalidate();
        refreshResistance();
        message(result?.mesh_pending?'已暂停网格复核，保留所选网格温度场。':'已取消热阻计算，保留已完成的温度场。','th-warn');
        return;
      }
      if (!busy && !solveTimer) return;
      invalidate();
      resultStale = Boolean(result);
      view?.setHoverTemp?.(null);
      message(result ? '已取消本次热检求解，当前保留上次温度场（参数未重算）。' : '已取消本次热检求解。', 'th-warn');
      render();
    }
    const staleBoardHint='画布已变更，请同步后重新求解。';
    function changed(hint=thInput('thMeshCheck').checked ? '参数已修改，点击「加密复核」。' : '参数已修改，点击「快速热检」。', keepResult=false) {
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
      busy = true;
      $('thSolve').textContent = '求解中…';
      $('thSolve').disabled = true;
      setCancelVisible(true);
      root().setAttribute('aria-busy', 'true');
      solveTimer = setTimeout(() => {
        solveTimer = null;
        if (ticket === revision && here() && scene) solve();
      }, delayMs);
      if ($('thForcedH')) $('thForcedH').textContent='';
      metrics();
      if (resistance) refreshResistance();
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
      const radH = $('thRadiation')?.checked ? 5.5 * Math.max(0, Math.min(1, optNum('thEmissivity') ?? 0.85)) : 0;
      if (conv === 'vacuum') {
        return radH;
      }
      if (conv === 'constant') {
        const manualH = optNum(isBot ? 'thHBot' : 'thHTop');
        const hVal = manualH != null && Number.isFinite(manualH) && manualH >= 0 ? manualH : (isBot ? 8 : 10);
        return hVal + radH;
      }
      if (conv === 'forced') {
        const airSide = $('thAirSide')?.value || 'both';
        const sideForced = airSide === 'both' || (isBot ? airSide === 'bottom' : airSide === 'top');
        const manualH = optNum(isBot ? 'thHBot' : 'thHTop');
        if (manualH != null && Number.isFinite(manualH) && manualH >= 0) return manualH + radH;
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
      const conv = $('thConvection')?.value || 'horizontal';
      const hRaw = effectiveHeatsinkConvH(d);
      const forcedActive = conv === 'forced';
      const isVacuum = conv === 'vacuum';
      // Narrow inter-fin gaps choke natural buoyancy airflow; forced air penetrates tighter fins.
      const chokeGapMm = forcedActive ? 0.9 : 2.2;
      const channelFactor = gapMm / (gapMm + chokeGapMm * 0.45);
      const hEff = isVacuum ? Math.max(0, hRaw * channelFactor) : Math.max(4, hRaw * channelFactor);
      const finH = hMm * 1e-3;
      const finT = Math.max(0.15, finThickMm) * 1e-3;
      const m = hEff > 0 ? Math.sqrt((2 * hEff) / (k * finT)) : 0;
      const mH = m * finH;
      const eta = mH > 1e-4 ? Math.tanh(mH) / mH : 1.0;
      const finAreaM2 = finCount * (2 * hMm * baseL + finThickMm * baseL) * 1e-6;
      const baseAreaM2 = baseW * baseL * 1e-6;
      const unfinAreaM2 = Math.max(0.15 * baseAreaM2, (baseW - finCount * finThickMm) * baseL * 1e-6);
      const effAreaM2 = unfinAreaM2 + eta * finAreaM2;
      const rConv = hEff > 0 ? 1 / Math.max(1e-6, hEff * effAreaM2) : 200;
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
      if (!spec?.use_package_model || spec.pad_heat_only || !(Number(spec.heatsink_rth_c_per_w) > 0)) return null;
      const rth = Number(spec.heatsink_rth_c_per_w);
      const finDensity = Number(spec.heatsink_fin_density_per_cm) > 0 ? Number(spec.heatsink_fin_density_per_cm) : DEFAULT_HS.finDensity;
      const conductivity = Number(spec.heatsink_conductivity_w_per_mk) > 0 ? Number(spec.heatsink_conductivity_w_per_mk) : DEFAULT_HS.conductivity;
      const finHeightMm = Number(spec.heatsink_fin_height_mm) > 0 ? Number(spec.heatsink_fin_height_mm) : DEFAULT_HS.finHeightMm;
      const topW = !resultStale && !state.boardDirty && Number.isFinite(row?.heat_to_top_w) ? Number(row.heat_to_top_w) : NaN;
      const totalW = Number.isFinite(row?.power_w) && row.power_w > 0 ? Number(row.power_w) : Number(spec.dissipation_w || 0);
      const ratioPct = Number.isFinite(topW) && totalW > 0 ? (topW / totalW) * 100 : NaN;
      return { rth, finDensity, conductivity, finHeightMm, topW, totalW, ratioPct };
    }
    function heatsinkTooltipText(hs) {
      if (!hs) return '';
      return '散热片 · 鳍片密度 ' + fmt(hs.finDensity, 1) + ' 片/cm · 热导率 ' + fmt(hs.conductivity, 0) +
        ' W/(m·K) · 鳍高 ' + fmt(hs.finHeightMm, 1) + ' mm · 热阻 ' + fmt(hs.rth, 1) + ' K/W' +
        (Number.isFinite(hs.ratioPct) ? ' · 散热率 ' + fmt(hs.ratioPct, 1) + '% (' + fmt(hs.topW, 3) + ' W)' : '');
    }
    function activeEmissivity() {
      return thInput('thRadiation').checked && $('thEmissivity') ? $('thEmissivity').valueAsNumber : 0.85;
    }
    function canSolve() {
      if (!scene || !here()) return false;
      const amb = $('thAmbient').valueAsNumber;
      if (!Number.isFinite(amb) || amb < -40 || amb > 150) return false;
      const emis = activeEmissivity();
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
          if (!Number.isFinite(wind) || wind < 0.01 || wind > 50) return false;
        }
      }
      if (thInput('thConnectorCooling').checked) {
        const parsedConn = parseConnectorConductances(false);
        if (parsedConn === undefined) return false;
      }
      if (isTransientMode()) {
        const dur = $('thDurationS')?.valueAsNumber;
        if (!Number.isFinite(dur) || dur <= 0 || dur > 86400) return false;
        const nSteps = $('thNSteps')?.valueAsNumber;
        if (!Number.isFinite(nSteps) || nSteps < 1 || nSteps > 500) return false;
        const snaps = $('thSnapshots')?.valueAsNumber;
        if (!Number.isFinite(snaps) || snaps < 0 || snaps > 24) return false;
        if (($('thInitialState')?.value || 'ambient') === 'scalar') {
          const t0 = $('thInitialTempC')?.valueAsNumber;
          if (!Number.isFinite(t0) || t0 < -40 || t0 > 300) return false;
        }
      }
      const activeDevs = enabled();
      if (activeDevs.some(d => !(d.spec.dissipation_w > 0))) return false;
      const joule = thInput('thJoule').checked;
      if (!activeDevs.length && !joule) return false;
      if (joule && (!enabledJouleRails().length || Boolean(invalidEnabledJouleRail()))) return false;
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
      if (basis?.length>80) basis='';
      if (typeof EpProvenance !== 'undefined' && EpProvenance && typeof EpProvenance.pillHtml === 'function') {
        return EpProvenance.pillHtml({ source, confidence, basis }, extraLabel ? { label: extraLabel } : {});
      }
      const src = String(source || '').trim().toLowerCase();
      if (!src && !extraLabel) return '';
      const map = {
        user: ['手动', 'ep-prov-user'],
        user_manual: ['手动', 'ep-prov-user'],
        measured: ['实测', 'ep-prov-user'], // eds-allow: copy
        datasheet_catalog: ['数据手册', 'ep-prov-datasheet'],
        assumed_scenario: ['假设工况', 'ep-prov-assumed'],
        circuit_derived: ['工况推算', 'ep-prov-derived'],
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
      if (role==='soc') return '主控 SoC';
      if (role==='mcu' || role==='mcu_soc') return '主控 MCU / SoC';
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
    function cleanInterconnect(ic) {
      if (!ic || typeof ic !== 'object') return null;
      const out = {};
      if (ic.void_fraction != null && ic.void_fraction !== '' && Number.isFinite(Number(ic.void_fraction))) {
        const v = Number(ic.void_fraction);
        if (v >= 0 && v <= 1) out.void_fraction = v;
      }
      if (ic.stencil_coverage != null && ic.stencil_coverage !== '' && Number.isFinite(Number(ic.stencil_coverage))) {
        const v = Number(ic.stencil_coverage);
        if (v > 0 && v <= 1) out.stencil_coverage = v;
      }
      if (ic.leadframe_alloy === 'copper' || ic.leadframe_alloy === 'alloy42') {
        out.leadframe_alloy = ic.leadframe_alloy;
      }
      for (const [k, v] of Object.entries(ic)) {
        if (k in out || k === 'void_fraction' || k === 'stencil_coverage' || k === 'leadframe_alloy') continue;
        if (v != null && v !== '') out[k] = v;
      }
      return Object.keys(out).length ? out : null;
    }
    const TOPOLOGY_LABELS = {
      epad_leads: '多节点 EPAD+引脚 (epad_leads)',
      bga: '多节点 BGA 焊球 (bga)',
      leaded: '多节点引脚封装 (leaded)',
      legacy_2r: 'JEDEC 2R (legacy_2r)',
      surface: '表面模型 (surface)',
    };
    function thermalSpec(c,saved,origin) {
      const s={refdes:c.ref,package_family:c.family || '',dissipation_w:0};
      // Discard generated package overrides from the general DC draft. They must
      // not turn a catalog's board-only component into a "user-calibrated" 2R part.
      const manualModel=saved?.thermal_source==='user' || saved?.thermal_source==='user_manual' ||
        (!saved?.thermal_source && (!origin.estimated || saved?.thermal_model_source));
      if (manualModel && saved) {
        for (const k of ['package_family','layer','footprint_size_mm','theta_ja_c_per_w','theta_jb_c_per_w',
          'theta_jc_c_per_w','theta_jc_bottom_c_per_w','psi_jt_c_per_w','psi_jb_c_per_w','tj_max_c','thermal_model_source']) {
          if (saved[k]!=null && saved[k]!=='') s[k]=saved[k];
        }
        if (saved.interconnect_mode === 'auto' || saved.interconnect_mode === 'legacy_2r') {
          s.interconnect_mode = saved.interconnect_mode;
        }
        const ic = cleanInterconnect(saved.interconnect);
        if (ic) s.interconnect = ic;
        if (!s.thermal_model_source && saved.thermal_source==='user' && saved.thermal_basis) {
          s.thermal_model_source=String(saved.thermal_basis);
        }
      }
      if (Number(saved?.heatsink_rth_c_per_w)>0) {
        for (const k of ['heatsink_rth_c_per_w','heatsink_fin_density_per_cm',
          'heatsink_conductivity_w_per_mk','heatsink_fin_height_mm']) {
          if (saved[k]>0) s[k]=Number(saved[k]);
        }
        s.heatsink_rth_manual=saved.heatsink_rth_manual!==false;
      }
      if (manualModel && saved?.pad_heat_only) s.pad_heat_only=true;
      if (!s.pad_heat_only && ((s.theta_jb_c_per_w>0 && s.theta_jc_c_per_w>0) || s.heatsink_rth_c_per_w>0)) s.use_package_model=true;
      if (c.current_model==='load' && c.operating_voltage_v>0) s.operating_voltage_v=Number(c.operating_voltage_v);
      if (c.current_model==='resistive' && c.resistance_ohm>0) s.resistance_ohm=Number(c.resistance_ohm);
      return s;
    }
    function buildDevices(data) {
      loadFailed=false;
      const parts=new Map((Array.isArray(scene?.components) ? scene.components : []).map(c=>[c.ref,c]));
      const saved=new Map((state.devicePowers || []).map(d=>[d.refdes,d]));
      const all=(Array.isArray(data?.components) ? data.components : []).filter(c=>parts.has(c.ref));
      packages=new Map((Array.isArray(data?.packages) ? data.packages : []).map(p=>[p.family,p]));
      catalog=all.map(c=>{
        const savedDevice=saved.get(c.ref);
        const d={...parts.get(c.ref),...c,group:groupOf(c)};
        if (d.current_model===undefined && d.role==='ldo' && ldoPower(d,1)!=null) d.current_model='ldo';
        const origin=devicePowerOrigin(savedDevice);
        // After import the thermal catalog is authoritative. Only explicit edits still
        // in the unsaved drawer (or a legacy engine without auto_enable_heat) supersede it.
        const hasDraft=(state.intentDirty || typeof c.auto_enable_heat!=='boolean') &&
          origin.explicit!=null && (!origin.estimated || origin.selectedPoint);
        const estDiss=Number(c.estimated_dissipation_w);
        const autoW=Number.isFinite(estDiss) && estDiss>0 && (c.auto_enable_heat || c.is_heat_candidate!==false) &&
          !['non_heat_source','test_point'].includes(c.role) ? estDiss : 0;
        const spec=thermalSpec(c,savedDevice,origin);
        spec.dissipation_w=hasDraft ? origin.explicit : c.auto_enable_heat===true && autoW>0 ? autoW : null;
        const source=hasDraft ? origin.source : (c.power_source || (autoW>0 ? 'power_tree_derived' : ''));
        const manual=['user','user_manual'].includes(source);
        const assigned=hasDraft || manual || source==='measured' || (c.power_confirmed ??
          (origin.selectedPoint && origin.explicit===spec.dissipation_w && source===origin.source));
        if (scene.layers.some(l=>l.name===spec.layer)) d.layer=spec.layer;
        const name=c.value || c.family || (c.footprint || '').split('_')[0] || c.ref;
        return {...d,name,spec,enabled:spec.dissipation_w>0,assigned,userEdited:manual,
          preset:!manual && spec.dissipation_w>0, estimated_w:autoW,
          power_source:source,
          power_confidence:(hasDraft ? savedDevice.power_confidence : c.power_confidence) || '',
          power_basis:hasDraft ? (savedDevice.power_basis || (manual ? '用户填写器件功耗' : '已选试算工况')) : (c.power_basis || ''),
          thermal_source:c.thermal_source || (c.pad_heat_only ? 'pad_flux' : (c.family ? 'package_template' : '')),
          thermal_basis:c.thermal_basis || ''};
      });
      const candidates=catalog.filter(d=>d.assigned || d.needs_power_input || d.estimated_w>0 || d.group!=='其他器件');
      defaults=candidates.sort((a,b)=>Number(b.enabled)-Number(a.enabled)
        || Number(Boolean(b.needs_power_input))-Number(Boolean(a.needs_power_input))
        || Number(['mcu','soc','mcu_soc'].includes(b.role))-Number(['mcu','soc','mcu_soc'].includes(a.role))
        || b.spec.dissipation_w-a.spec.dissipation_w
        || a.ref.localeCompare(b.ref,undefined,{numeric:true}));
      signature=intentKey();
      reset();
    }
    function reset() {
      invalidate();
      result=null; resistance=null; baseline=null; resultStale=false;
      transientSnapIdx=-1;
      transientChartResult=null; transientChartSelected=null;
      transientDefaultWaveform=null;
      lastSolveElapsedMs=0; userToggledAutoSolve=false; currentByNet.clear();
      filter='all'; table='rank'; face=0;
      closedGroups.clear();
      $('thList').replaceChildren();
      if ($('thMode')) $('thMode').value='steady';
      if ($('thTransientPreset')) $('thTransientPreset').value='custom';
      if ($('thDurationS')) $('thDurationS').value='10';
      if ($('thNSteps')) $('thNSteps').value='40';
      if ($('thInitialState')) $('thInitialState').value='ambient';
      if ($('thInitialTempC')) $('thInitialTempC').value='40';
      if ($('thSnapshots')) $('thSnapshots').value='8';
      view?.setHoverTemp?.(null);
      devices=structuredClone(defaults);
      const hasPreset=devices.some(d=>d.preset);
      selected=devices.find(d=>d.enabled && unconfirmedEstimate(d))?.ref ||
        missingSources()[0]?.ref || devices.find(d=>d.enabled)?.ref || devices[0]?.ref;
      const te = (state.intentData && typeof state.intentData.thermal_env === 'object' && state.intentData.thermal_env) || null;
      localAmbient=false;
      $('thAmbient').value=String(resolveDefaultAmbientC());
      const teConv = te && ['horizontal', 'vertical', 'forced', 'constant', 'vacuum'].includes(String(te.convection || ''))
        ? String(te.convection) : 'horizontal';
      $('thConvection').value=teConv;
      naturalMode=teConv==='vertical'?'vertical':'horizontal';
      const teWind = Number(te?.airflow_m_per_s);
      $('thWind').value=String(Number.isFinite(teWind) && teWind > 0 ? teWind : 1.5);
      if ($('thAirSide')) $('thAirSide').value=(te && ['both', 'top', 'bottom'].includes(String(te.airflow_side || ''))) ? String(te.airflow_side) : 'both';
      if ($('thAirLen')) $('thAirLen').value=(te && te.airflow_char_length_mm != null && Number.isFinite(Number(te.airflow_char_length_mm))) ? String(te.airflow_char_length_mm) : '';
      if ($('thHTop')) $('thHTop').value=(te && te.h_conv_top_w_per_m2k != null && Number.isFinite(Number(te.h_conv_top_w_per_m2k))) ? String(te.h_conv_top_w_per_m2k) : '';
      if ($('thHBot')) $('thHBot').value=(te && te.h_conv_bottom_w_per_m2k != null && Number.isFinite(Number(te.h_conv_bottom_w_per_m2k))) ? String(te.h_conv_bottom_w_per_m2k) : '';
      if ($('thEmissivity')) $('thEmissivity').value=(te && te.emissivity != null && Number.isFinite(Number(te.emissivity))) ? String(te.emissivity) : '0.85';
      if ($('thRadSink')) $('thRadSink').value=(te && te.radiation_sink_temp_c != null && Number.isFinite(Number(te.radiation_sink_temp_c))) ? String(te.radiation_sink_temp_c) : '';
      chassisContacts = Array.isArray(te?.chassis_contacts) ? structuredClone(te.chassis_contacts) : [];
      edgeClamps = Array.isArray(te?.edge_clamps) ? structuredClone(te.edge_clamps) : [];
      const teConnMap = te && typeof te.connector_conductance_w_per_k === 'object' && te.connector_conductance_w_per_k
        ? Object.entries(te.connector_conductance_w_per_k).filter(([k, v]) => k && Number.isFinite(Number(v))).map(([k, v]) => `${k}=${v}`).join(', ')
        : '';
      if ($('thConnK')) /** @type {HTMLInputElement} */ ($('thConnK')).value=teConnMap;
      $('thPitch').value=$('dxSelect')?.value || '0.5';
      syncJouleRailDefaults(true);
      for (const id of ['thCopper','thVias']) /** @type {HTMLInputElement} */ ($(id)).checked=true;
      // First paint uses the selected pitch. Certification still requires
      // the server's full multi-grid check and its original tolerance.
      thInput('thMeshCheck').checked=false;
      thInput('thRadiation').checked = te && typeof te.radiation === 'boolean' ? te.radiation : true;
      thInput('thEdgeCooling').checked = te && typeof te.edge_cooling === 'boolean' ? te.edge_cooling : true;
      const autoEl = /** @type {HTMLInputElement | null} */ ($('thAutoSolve'));
      if (autoEl) autoEl.checked = true;
      thInput('thJoule').checked=false;
      jouleKey=null;
      thInput('thConnectorCooling').checked = Boolean(te && te.connector_cooling === true);
      syncAutoHeatsinkRth();
      view.fit();
      render();
      if (canSolve()) solve();
      else message(hasPreset?'请核对器件工况与边界条件。':'选择发热器件，在检查器填写实际耗散功率 (W) 或工作电流 (A)。未知功耗的器件未计入。');
    }
    function showDevice(ref, follow=true) {
      const d=get(ref);
      if (!d) return;
      selected=ref;
      if (follow) face=layerIdxOf(d.layer);
      if (filter==='on' && !d.enabled || filter==='pending' && !pendingPower(d)) filter='all';
      render();
      const hit=$('thList').querySelector('.active');
      if (hit) {
        const det=hit.closest('details');
        if (det) det.open=true;
        hit.scrollIntoView?.({block:'nearest'});
      }
      root().querySelector('.th-inspector').scrollTop=0;
    }
    function solvedPower(data) {
      if (Number.isFinite(data?.device_power_w)) return data.device_power_w;
      const rows=data?.devices;
      if (!Array.isArray(rows) || rows.some(r=>!Number.isFinite(r.power_w))) return null;
      return rows.reduce((total,r)=>total+r.power_w,0);
    }
    function metrics() {
      const rows=result?.devices || [];
      const req=result?.solved_request;
      const stale=Boolean(result && (resultStale || state.boardDirty));
      const junctions=rows.filter(r=>Number.isFinite(r.junction_temp_c)).sort((a,b)=>b.junction_temp_c-a.junction_temp_c);
      const margins=rows.filter(r=>Number.isFinite(r.margin_c)).sort((a,b)=>a.margin_c-b.margin_c);
      const icMargins=margins.filter(r=>!r.is_passive);
      const passiveMargins=margins.filter(r=>r.is_passive);
      const hot=junctions[0];
      const worst=icMargins[0] || margins[0];
      const passiveWorst=passiveMargins[0];
      const total=solvedPower(result) ?? (req?.devices || enabled().map(d=>d.spec))
        .reduce((p,d)=>p+(Number(d.dissipation_w) || 0),0);
      const jouleW=Number(result?.joule_power_w) || 0;
      const warnings=rows.filter(r=>violations(r).length).length;
      const summaryClass=warnings?'th-error':rows.some(r=>status(r)[1]==='th-warn')?'th-warn':'';
      const amb=Number.isFinite(result?.solved_ambient_c) ? result.solved_ambient_c
        : (Number.isFinite($('thAmbient').valueAsNumber) ? $('thAmbient').valueAsNumber : 25);
      const finest=result?.mesh_history?.length>1;
      const peak=result?.mesh_history?.at(-1)?.peak_temp_c ?? result?.peak_temp_c;
      const rise=Number.isFinite(peak) ? peak-amb : null;
      const estimates=result?.solved_unconfirmed_count ?? enabled().filter(unconfirmedEstimate).length;
      const powerNote=(stale?'上次结果 · 待重算':'启用 '+(req?.devices.length ?? enabled().length)+' 项')
        +(jouleW>1e-5 ? ' · 铜损 +'+fmt(jouleW*1000,1)+' mW' : '')
        +(estimates ? ' · '+estimates+' 项估算未确认' : '');
      const tbNote = rise!=null ? (stale?'上次':'')+'环境 '+temp(amb)+(hot?' · 温升 '+fmtSigned(rise)+' °C':'') : '全板稳态温度场';
      const tjNote = hot?hot.refdes+' · '+(get(hot.refdes)?.name||''):(rows.length?'仅板温，缺少结温模型':'等待器件热模型');
      let marginNote='未评估结温裕量';
      if (worst) {
        marginNote=worst.refdes+' · '+(warnings?warnings+' 项超限':margins.length+' / '+rows.length+' 项有温限');
        if (icMargins.length && passiveWorst && passiveWorst.margin_c < worst.margin_c) {
          marginNote+=' · 无源 '+passiveWorst.refdes+' '+fmt(passiveWorst.margin_c)+' °C';
        }
      }
      const comparison=(name,value,base,unit='°C',digits=1) =>
        baseline && result && Number.isFinite(value) && Number.isFinite(base)
          ? `<small class="th-vs-base" title="${esc('基准环境 '+temp(baseline.ambient_c)+' · '+baseline.cooling+' · '+baseline.electrical)}">较基准 ${name} ${fmtSigned(value-base,digits)} ${unit}</small>` : '';
      const metric=(label,value,unit,note,delta,cls='',hoverTemp=null) =>
        `<div${hoverAttr(hoverTemp)}><span>${label}</span><b class="${cls}">${value}</b><em>${unit}</em><small title="${esc(note)}">${esc(note)}</small>${delta}</div>`;
      const cooling=result?.solved_cooling || coolingDescription();
      const metrics=metric('器件总功耗',!result && !(total>0)?'—':powerValue(total),'W',powerNote,comparison('ΔP',total,baseline?.total_power_w,'W',3))+
        metric(finest?'最细网格最高板温':'最高板温 Tb',fmt(peak),'°C',tbNote,comparison('ΔTb',peak,baseline?.peak_temp_c),'',peak);
      $('thMetrics').innerHTML=metrics+(hot ?
        metric(finest?'最细网格最高估算结温':'最高估算结温 Tj',fmt(hot.junction_temp_c),'°C',tjNote,
          comparison('ΔTj',hot.junction_temp_c,baseline?.max_junction_temp_c),summaryClass,hot.junction_temp_c)+
        metric(finest?'最细网格最低结温裕量':'最低结温裕量',fmt(worst?.margin_c),worst?'°C':'',marginNote,
          comparison('Δ裕量',worst?.margin_c,baseline?.lowest_margin_c),summaryClass)
        : metric('相对环境温升',fmtSigned(rise),'°C','最高板温 − 环境温度',comparison('温升变化',rise,baseline?.rise_c))+
          metric('散热方式',esc(cooling),'',baseline?'基准 '+baseline.cooling+' · '+temp(baseline.ambient_c):'','','th-cooling'));
      meshReport();
      const b=$('thBalance');
      b.hidden=!result;
      if (result) {
        const convergence=ok=>ok==null?'未知':ok?'收敛':'未收敛';
        const edge=result.edge_cooling ?? req.edge_cooling, terminal=result.connector_cooling ?? req.connector_cooling;
        const ra = Number(result.bottom_rayleigh);
        const raHtml = Number.isFinite(ra) && ra > 0
          ? line('底面 Ra', ra.toExponential(2)) +
            (ra < 1e6 ? '<small class="th-warn">Ra 低于关联式验证下限 10⁶，底面换热量为外推估算。</small>' : '')
          : '';
        b.innerHTML='<strong>'+(stale?'上次结果 · ':'')+'所选网格热收支与边界</strong>'+
          line('求解环境',temp(amb))+
          (req.joule?line('供电工况',esc(electricalDescription(req))):'')+
          line('输入合计',watt(result.total_thermal_power_w))+
          line('向环境散热合计',watt(result.ambient_heat_w))+
          line('板面',watt(result.face_heat_w))+
          (Number.isFinite(result.face_convection_heat_w)?line('板面对流',watt(result.face_convection_heat_w)):'')+
          (Number.isFinite(result.face_radiation_heat_w)?line('板面辐射',watt(result.face_radiation_heat_w)):'')+
          line('封装顶部',watt(result.top_package_heat_w))+
          ((result.solid_results && Object.keys(result.solid_results).length > 0) ||
            (Number.isFinite(result.solid_convection_heat_w) && Math.abs(result.solid_convection_heat_w) > 0) ||
            (Number.isFinite(result.solid_radiation_heat_w) && Math.abs(result.solid_radiation_heat_w) > 0)
            ? line('3D 实体对流/辐射',watt((Number(result.solid_convection_heat_w)||0)+(Number(result.solid_radiation_heat_w)||0)))
            : '')+
          ((Number.isFinite(result.solid_fixed_bc_heat_w) && Math.abs(result.solid_fixed_bc_heat_w) > 0)
            ? line('3D 实体定温边界',watt(result.solid_fixed_bc_heat_w)) : '')+
          line('板边',edge===false?'关闭':watt(result.edge_heat_w))+
          line('端子',terminal===false?'关闭':watt(result.board_sink_heat_w))+
          ((Number.isFinite(result.chassis_heat_w) && (Math.abs(result.chassis_heat_w) > 0 || (req?.chassis_contacts?.length > 0)))
            ? line('机壳/冷板',watt(result.chassis_heat_w)) : '')+
          ((Array.isArray(result.clamp_heat_w) && result.clamp_heat_w.length > 0)
            ? line('板边夹持',watt(result.clamp_heat_w.reduce((a,v)=>a+(Number(v)||0),0))) : '')+
          line('热平衡误差',watt(result.heat_balance_error_w,6))+
          (Number.isFinite(result.heat_balance_relative_error) ? line('相对误差',fmt(result.heat_balance_relative_error*100,4)+'%') : '')+
          line('顶 / 底 h',fmt(result.h_conv_top_w_per_m2k)+' / '+fmt(result.h_conv_bottom_w_per_m2k)+' W/m²·K')+
          line('边界迭代',convergence(result.boundary_converged)+(Number.isFinite(result.boundary_iterations) ? ' · '+result.boundary_iterations+' 次' : ''))+
          line('电热反馈',req.joule?fmt(result.feedback_iterations,0)+' 次 · '+convergence(result.feedback_converged):'关闭')+
          (result.return_net || (Number(result.ground_joule_power_w) > 0) ? line('供电铜损',fmt((result.supply_joule_power_w||0)*1000,3)+' mW')+
            line('回流铜损'+(result.return_net ? ' · '+esc(result.return_net) : ''),fmt((result.ground_joule_power_w||0)*1000,3)+' mW'+
              (result.ground_return_estimated?'（端子估算）':'')) : '')+
          (Array.isArray(result.joule_rails) && result.joule_rails.length > 1
            ? result.joule_rails.map(r=>line(esc(r.net)+' 铜损',fmt((r.joule_power_w||0)*1000,3)+' mW')).join('') : '')+
          (result.solver_used ? line('求解器',esc(result.solver_used)) : '')+
          (Number.isFinite(result.solver_nodes) ? line('未知量',result.solver_nodes.toLocaleString()) : '')+
          (Number.isFinite(result.grid_cells) ? line('网格数',result.grid_cells.toLocaleString()) : '')+
          (Number.isFinite(result.estimated_workspace_mib) ? line('预计工作内存',fmt(result.estimated_workspace_mib,0)+' MiB') : '')+
          line('温度场用时',fmt(lastSolveElapsedMs/1000,2)+' s')+
          line('所选 / 最细',pitchText(result.dx_mm)+' / '+pitchText(result.mesh_reference_mm))+
          line('末两档最大温差',deltaTemp(result.mesh_delta_c))+
          (result.solid_results && Object.keys(result.solid_results).length > 0
            ? Object.values(result.solid_results).map(sr => {
                const qSolid = (Number(sr.convection_heat_w)||0) + (Number(sr.radiation_heat_w)||0) + (Number(sr.fixed_bc_heat_w)||0);
                return line('3D · ' + esc(sr.name || sr.refdes || 'solid'),
                  temp(sr.peak_temp_c) + ' (均 ' + temp(sr.mean_temp_c) + ' · ' + watt(qSolid) + ')');
              }).join('')
            : '')+
          (Array.isArray(result.solid_3d_warnings) && result.solid_3d_warnings.length > 0
            ? result.solid_3d_warnings.map(w => '<small class="th-warn">' + esc(w) + '</small>').join('')
            : '')+
          raHtml;
      }
      const s=state.analysis?.summary;
      const prevDrop=s?.max_drop_mv==null ? NaN : Number(s.max_drop_mv);
      const isMultiJoule=Array.isArray(req?.joule_rails) && req.joule_rails.length>1;
      const dropNetLabel=isMultiJoule ? req.joule_rails.length+' 路供电' : (req?.net || req?.joule_rails?.[0]?.net || '');
      $('thDrop').textContent=req?.joule && Number.isFinite(result.drop_mv)
        ? (stale?'上次结果 · ':'')+dropNetLabel+' · '+(isMultiJoule?'最大压降 ':'压降 ')+fmt(result.drop_mv,3)+' mV · 焦耳热 '+fmt((result.joule_power_w||0)*1000,3)+' mW'
        : Number.isFinite(prevDrop) && s?.net===net ? net+' · 压降页上次结果 '+fmt(prevDrop,2)+' mV' : '';
    }
    function sourceList() {
      const list=$('thList'), scroll=list.scrollTop;
      // Remember changes only for visible groups, keeping filtered-out groups intact.
      for (const section of list.querySelectorAll('details')) {
        if (section.open) closedGroups.delete(section.dataset.group);
        else closedGroups.add(section.dataset.group);
      }
      const groups=new Map();
      for (const d of devices) {
        if ((filter==='on' && !d.enabled) || (filter==='pending' && !pendingPower(d))) continue;
        if (!groups.has(d.group)) groups.set(d.group,[]);
        groups.get(d.group).push(d);
      }
      $('thCount').textContent=enabled().length+' / '+devices.length;
      const pendingButton=/** @type {HTMLButtonElement | null} */ (root().querySelector('[data-show="pending"]'));
      const missing=missingSources();
      if (pendingButton) {
        const count=devices.filter(pendingPower).length;
        pendingButton.textContent='待确认'+(count?' · '+count:'');
        pendingButton.title='筛选功耗缺失或估算值待确认的器件，按实际负载调整'+
          (missing.length?' · 尚未计入的主要热源 '+missing.slice(0,6).map(d=>d.ref).join('、'):'');
      }
      root().querySelectorAll('button[data-groups]').forEach(btn=>btn.toggleAttribute('disabled',!groups.size));
      list.innerHTML=[...groups].map(([group,items])=>
        `<details data-group="${esc(group)}" ${closedGroups.has(group)?'':'open'}><summary>${esc(group)} · ${items.length}</summary>`+
        items.map(d=>{
          const r=reading(d.ref);
          const tVal=r ? (r.junction_temp_c ?? r.board_temp_c) : null;
          const auto=unconfirmedEstimate(d) && d.spec.dissipation_w>0;
          const pPill = !auto && d.spec.dissipation_w > 0
            ? thProvPill(d.userEdited ? 'user' : (d.power_source || 'power_tree_derived'), d.power_confidence, d.power_basis)
            : '';
          const powerText=d.spec.dissipation_w>0 ? powerValue(d.spec.dissipation_w)+' W' : d.needs_power_input?'填功耗':'待确认';
          return `<div class="th-row ${d.ref===selected?'active':''}" data-hover-ref="${esc(d.ref)}">
            <input type="checkbox" data-enable="${esc(d.ref)}" aria-label="启用 ${esc(d.ref)}" ${checked(d.enabled)}>
            <button type="button" data-ref="${esc(d.ref)}" title="${esc(d.name)}">
              <b class="th-cut">${esc(d.ref)} · ${esc(d.name)}</b>
              <b class="th-mono ${r?status(r)[1]:''}">${Number.isFinite(tVal)?(boardOnly(r)?'板温 ':'结温 ')+temp(tVal):''}</b>
              <small class="th-cut">${esc(d.spec.package_family||side(d))}</small>
              <small>${powerText}${auto?' · 待确认':pPill?`<span class="th-list-prov">${pPill}</span>`:''}</small>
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
      if (resistance.deferred) return '温度场已完成，热阻可选';
      return resistance.error ? '热阻计算失败' : '热阻计算已暂停';
    }
    function resistanceDetails(r) {
      if (!r) return '';
      const hint=resistanceStatus();
      return line(boardOnly(r)?'入板热阻 (自身/总)':'在板 θJA (自身/总)',hint || (fmt(r.theta_ja_self_c_per_w)+' / '+fmt(r.theta_ja_effective_c_per_w)+' K/W'))+
        line('交叉发热温升',hint?'—':temp(r.cross_heating_rise_c))+
        (!boardOnly(r) && Number.isFinite(r.max_power_at_ambient_w)?line('当前环境功耗上限',watt(r.max_power_at_ambient_w,3)):'')+
        (!boardOnly(r) && Number.isFinite(r.max_ambient_at_power_c)?line(r.derating_mode==='frequency'?'降频拐点 Ta,max':'热降额拐点 Ta,max',temp(r.max_ambient_at_power_c)):'');
    }
    function resistanceBanner() {
      const label=$('thResistanceStatus'), hint=resistanceStatus();
      setCancelVisible(Boolean(busy || solveTimer || resistance?.pending));
      if (label.textContent!==hint) label.textContent=hint;
      label.title=resistance?.error || (resistance?.deferred ? '大板优先返回板温。热阻矩阵按需单独计算。' : '');
      $('thRetryResistance').textContent=resistance?.deferred?'补算热阻':'重试热阻';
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
    function currentInputs(d,numeric) {
      const hint=!d.assigned && d.enabled && Number.isFinite(d.operating_current_a)
        ? (d.power_source==='assumed_scenario'?'假设 ':'已知 ')+d.operating_current_a : '可选';
      if (d.current_model==='ldo' && ldoPower(d,1)!=null) {
        return numeric('输出电流 (A)','output_current_a',hint)+
          '<small>实际输出电流 × '+fmt(d.vin_v-d.vout_v,3)+' V 压差，另计静态损耗。填功耗可解除联动。</small>';
      }
      if (d.current_model==='load') {
        return numeric('工作电流 (A)','operating_current_a',hint)+
          numeric('工作电压 (V)','operating_voltage_v','单路电压')+
          '<small>单路负载按电压 × 工作电流估算。多路供电请直接填器件总耗散功率。</small>';
      }
      if (d.current_model==='resistive') {
        return numeric('有效电流 (A)','operating_current_a',hint)+
          numeric('导通电阻 (Ω)','resistance_ohm','实际电阻')+
          '<small>按有效电流的平方 × 电阻估算导通损耗。如有开关损耗，请直接填总耗散功率。</small>';
      }
      return '<small>请直接填写器件自身的耗散功率，排除转送给下游负载的功率。</small>';
    }
    function sinkUnavailable(d) {
      if (!d) return '请先选择器件';
      if (d.spec.pad_heat_only) return '请先关闭焊盘热流模式';
      if (d.status?.thermal_model_status==='passive_body_model' ||
          ['shunt_resistor','resistor','capacitor','inductor','fuse','connector','oscillator','test_point','non_heat_source','other'].includes(d.role)) {
        return '此器件不支持顶部散热片';
      }
      return '';
    }
    function hasThermalPair(d) {
      const s=d.spec;
      return (s.theta_jb_c_per_w>0 && s.theta_jc_c_per_w>0) ||
        ((!s.package_family || s.package_family===d.family) &&
         d.theta_jb_source==='datasheet_catalog' && d.theta_jc_source==='datasheet_catalog' &&
         d.theta_jb>0 && d.theta_jc>0);
    }
    function coolingActions(d, inTable=false) {
      const forced=$('thConvection').value==='forced';
      const hs=d && getHeatsinkInfo(d,reading(d.ref));
      const reason=sinkUnavailable(d);
      const text=hs?'移除散热片':'添加散热片';
      return `<div class="th-cooling-actions">
        <button class="btn btn-xs" type="button" data-trial="sink" ${reason?'disabled':''} title="${esc(reason || text)}">${inTable && d?esc(d.ref)+' · ':''}${text}</button>
        <button class="btn btn-xs" type="button" data-trial="air">${forced?'恢复自然对流':'开启风冷'}</button>
      </div>`;
    }
    function sinkSetup(d) {
      if (!sinkDraft || sinkDraft.device!==d) return '';
      const field=(title,key,placeholder)=>`<label>${title}<input type="number" required step="any" min="0" data-sink-param="${key}" placeholder="${esc(placeholder)}" value="${esc(sinkDraft[key]??'')}"></label>`;
      return `<div class="th-hs-box">
        <strong>${esc(d.ref)} · 鳍片式散热片</strong>
        <small>请按手册或实测值填写结到板、结到外壳的热阻。</small><!-- eds-allow: copy -->
        ${field('θJB (K/W)','jb','结到板')}
        ${field('θJC 顶 (K/W)','jc','结到外壳')}
        ${field('鳍片高度 (mm)','height','')}
        ${field('鳍片密度 (片/cm)','density','')}
        ${field('热导率 (W/m·K)','conductivity','')}
        <div class="th-cooling-actions">
          <button class="btn btn-xs" type="button" data-trial="sink-cancel">取消</button>
          <button class="btn btn-xs btn-primary" type="button" data-trial="sink-apply">应用散热片</button>
        </div>
      </div>`;
    }
    function inspector(readingsOnly=false) {
      const d=get(selected), el=$('thDevice');
      if (sinkDraft && (sinkDraft.device!==d || sinkUnavailable(d))) sinkDraft=null;
      $('thRestore').disabled=!d;
      if (!d) { el.innerHTML='<div class="th-part">从左侧选择或添加器件以配置热源。</div>'; return; }
      const r=reading(d.ref), [label,cls]=status(r), spec=d.spec;
      const pads=!!spec.pad_heat_only;
      const advanced=!pads && !!spec.use_package_model;
      const pkg=packages.get(spec.package_family);
      const numeric=(title,key,placeholder='—')=>`<label>${title}<input type="number" min="0" step="any" data-spec="${key}" placeholder="${esc(placeholder)}" value="${esc(spec[key]??'')}"></label>`;
      const sameDevice=el.querySelector('[data-enable]')?.getAttribute('data-enable')===d.ref;
      const details=sameDevice && el.querySelector('.th-model')?.hasAttribute('open');
      const moreOpen=sameDevice && el.querySelector('.th-basis')?.hasAttribute('open');
      const powerOpen=sameDevice && el.querySelector('.th-power-basis')?.hasAttribute('open');
      const hasLimit=Number.isFinite(r?.margin_c) && Number.isFinite(r?.junction_temp_c) && Number.isFinite(r?.tj_max_c) && r.tj_max_c>0;
      const budget=hasLimit ? Math.max(0,Math.min(100,(r.junction_temp_c/r.tj_max_c)*100)) : 0;
      const twoR=advanced && (d.status?.thermal_model_status==='manufacturer_verified' ||
        !!(spec.theta_jb_c_per_w && spec.theta_jc_c_per_w) || Number.isFinite(r?.junction_temp_c) || !!spec.heatsink_rth_c_per_w);
      const pProvBadge = spec.dissipation_w > 0
        ? thProvPill(d.userEdited ? 'user' : (d.power_source || 'power_tree_derived'), d.power_confidence, d.power_basis)
        : '';
      const thermalSource=r?.thermal_source || (pads?'pad_flux':!advanced?'component_area':d.thermal_source);
      const thermalLabel=({component_area:'器件区域',pad_flux:'焊盘热流',user:'手动热阻',package_template:'封装模板(估算)',surface:'表面模型',datasheet_catalog:'手册目录'})[thermalSource] || thermalSource || '待确认';
      const limits=hasRatings(r)?r:d;
      const st5 = r?.status || d.status || {};
      const stLabel = key => STATUS_LABELS[st5[key]] || st5[key] || '未知';
      const tType = r?.temp_type || d.temp_type || 'junction';
      const tTypeLabel = TEMP_TYPE_LABELS[tType] || '温限';
      const opLim = r?.operating_max_c ?? d.operating_max_c ?? limits?.tj_operating_max_c;
      const absLim = r?.abs_max_c ?? d.abs_max_c ?? limits?.tj_abs_max_c;
      const statusParts=[], unknown=[];
      for (const [name,key] of [['身份','identity_status'],['热模型','thermal_model_status'],
        ['温限','temp_limit_status'],['验证状态','verification_status']]) {
        const value=stLabel(key);
        if (value==='未知') unknown.push(name);
        else statusParts.push(key==='verification_status'?value:name+'：'+value);
      }
      if (unknown.length) statusParts.push(unknown.join('、')+'未知');
      const statusSummaryHtml = '<div class="th-status-5d">'+esc(statusParts.join(' · '))+'</div>';
      const refined=Number.isFinite(r?.selected_temp_c);
      const hasJunction=Number.isFinite(r?.junction_temp_c);
      const fineTemp=r?.mesh_reference_temp_c;
      const reviewNotes=r?review(r):[];
      const source=esc(limits.rating_source || (reviewNotes.includes(ratingSourceHint)?'':ratingSourceHint));
      const sourceLink=/^https:\/\//i.test(limits.rating_url || '')
        ? '<a target="_blank" rel="noopener noreferrer" href="'+esc(limits.rating_url)+'">'+(source || '查看额定值资料')+'</a>' : source;
      const canLink=d.current_model==='ldo' && ldoPower(d,1)!=null;
      const hs=getHeatsinkInfo(d,r);
      const ambient=result?.solved_ambient_c;
      const rise=v=>Number.isFinite(v) && Number.isFinite(ambient)
        ? `<small>环境温升 ${fmtSigned(v-ambient)} °C</small>` : '';
      const confidence=({high:'高置信度',medium:'中置信度',low:'低置信度'})[d.power_confidence];
      const onlyBoard=r ? boardOnly(r) : !advanced;
      const modelNote=onlyBoard
        ? ((r ? r.pad_heat_only || r.heat_source_kind==='pad_flux' : pads) ? '焊盘热流不能验证实际结温。' :
           advanced && d.status?.thermal_model_status==='theta_ja_only_no_2r'?'仅有 θJA，无法推算本板结温。':'器件区域均匀入板，结果为附近板温。')
        : r?.over_temp?'估算结温超出设定上限，请核对工作功耗与散热条件。'
        : r?.temperature_kind==='junction_estimate'?'结温采用估算热阻，需用手册或实测数据复核。' // eds-allow: copy
        :'根据封装热阻估算结温，请核对热参数和温限依据。';
      const tempClass=r && !resultStale ? cls : '';
      const readings=`<div class="th-part">
        <div class="th-line"><strong>${resultStale?'上次结果 · ':''}环境 ${temp(ambient??$('thAmbient').valueAsNumber)}</strong><b class="${tempClass}">${r?label:d.enabled?'待计算':'未启用'}</b></div>
        ${r?violations(r).map(v=>'<small class="th-error">'+esc(v)+'</small>').join(''):''}
        <div class="th-reading">
          <span${hoverAttr(r?.board_temp_c)}><small>${refined?(hasJunction?'所选板温':'最细板温'):'附近板温 Tb'}</small>
            <b>${temp(r?.board_temp_c)}</b>${rise(r?.board_temp_c)}
            ${baseline?fmtDeltaHtml(r?.board_temp_c, baseline.devices.get(d.ref)?.board_temp_c, true):''}</span>
          <span${hoverAttr(r?.junction_temp_c)}><small>${refined&&hasJunction?'最细结温 (估算)':'估算结温 Tj'}</small>
            <b class="${tempClass}">${onlyBoard?'不可用':temp(r?.junction_temp_c)}</b>${rise(r?.junction_temp_c)}
            ${baseline?fmtDeltaHtml(r?.junction_temp_c, baseline.devices.get(d.ref)?.junction_temp_c, true):''}</span>
        </div>
        <small>${modelNote}${Number.isFinite(r?.source_area_mm2)?' 热源面积 '+fmt(r.source_area_mm2,2)+' mm²':''}</small>
        ${refined?`<small>所选${hasJunction?'结温':'板温'} ${temp(r.selected_temp_c)} · 最细相对所选 ${fineTemp>r.selected_temp_c?'+':''}${deltaTemp(fineTemp-r.selected_temp_c)} · 末两档温差 ${deltaTemp(r.mesh_delta_c)}</small>`:''}
        ${r?.thermal_model_source?`<small>标定依据 · ${esc(r.thermal_model_source)}</small>`:''}
        ${Number.isFinite(r?.margin_c)?`<div class="th-meter"><i class="${cls}" style="width:${budget.toFixed(1)}%"></i></div>
          ${line('裕量 / 上限',(r.margin_c>=0?'+':'')+fmt(r.margin_c)+' °C'+(baseline?fmtDeltaHtml(r.margin_c, baseline.devices.get(d.ref)?.margin_c, false):'')+' / '+temp(r.tj_max_c))}`:''}
        ${result?.mode==='transient' && r ? (
          (Number.isFinite(r.t_reach_tj_max_s)
            ? line('到达 Tj,max 时间', `<span class="th-error">${fmtTimeS(r.t_reach_tj_max_s)}</span>`)
            : (Number.isFinite(r.tj_max_c) ? line('到达 Tj,max 时间', '未触及') : '')) +
          (Number.isFinite(r.final_junction_temp_c)
            ? line('末态结温 / 板温', temp(r.final_junction_temp_c) + ' / ' + temp(r.final_board_temp_c))
            : (Number.isFinite(r.final_board_temp_c) ? line('末态板温', temp(r.final_board_temp_c)) : ''))
        ) : ''}
        <details class="th-basis" ${moreOpen?'open':''}><summary>参数依据与待核对项${confidence?' · '+confidence:''}</summary>
        ${statusSummaryHtml}
        ${!onlyBoard && thermalSource!=='surface'?`<small>热阻来源：${esc(thermalLabel)}</small>`:''}
        ${d.fallback_reason?`<small class="th-warn">回退说明 · ${esc(d.fallback_reason)}</small>`:''}
        ${reviewNotes.map(v=>'<small class="th-warn">'+esc(v)+'</small>').join('')}
        <div class="th-ratings">
          ${line('耗散功率上限 Pd',watt(limits.pd_max_w,3))}
          ${line('工作'+tTypeLabel,temp(opLim))}
          ${line('绝对最大'+tTypeLabel,temp(absLim))}
          ${canLink || limits.iout_max_a!=null || limits.iout_abs_max_a!=null
            ? line(spec.output_current_a!=null?'实际输出电流':'推算输出电流',amps(spec.output_current_a??r?.estimated_iout_a))+
              line('额定 / 绝对最大电流',amps(limits.iout_max_a)+' / '+amps(limits.iout_abs_max_a)):''}
          ${Number.isFinite(limits.theta_ja_datasheet)?line('手册 θJA（参考）',fmt(limits.theta_ja_datasheet)+' K/W'):''}
          ${sourceLink?'<small>'+sourceLink+'</small>':''}
        </div>
        </details>
      </div>`;
      if (readingsOnly) {
        const header=el.querySelector('.th-part:not(.th-edit)');
        if (header) header.outerHTML=readings;
        return;
      }
      el.innerHTML=`<div class="th-part th-edit th-power">
        <div class="th-line"><strong class="th-cut" title="${esc(d.name)}">${esc(d.ref)} · ${esc(d.name)}</strong>
          <label style="display:flex"><input type="checkbox" data-enable="${esc(d.ref)}" ${checked(d.enabled)}>参与计算</label></div>
        <small title="${esc(d.footprint)}">${side(d)} · ${esc(d.spec.package_family || d.footprint || '未指定封装')} · ${pProvBadge || esc(d.status?.power_status ? stLabel('power_status') : '功耗待确认')}</small>
        ${numeric(pads?'入板功率 (W)':'耗散功率 (W)','dissipation_w','实际功耗')}
        ${isTransientMode() ? (() => {
          const wf = spec.waveform || { kind: 'constant', scale: 1.0, idle_scale: 0.0 };
          const kind = wf.kind || 'constant';
          const wfNum = (title, key, defVal) => `<label>${title}<input type="number" min="0" step="any" data-wf="${key}" value="${esc(wf[key] ?? defVal)}"></label>`;
          return `<div class="th-wf-box">
            <div class="th-line"><strong>瞬态功耗波形</strong><small class="th-mono">${esc(WAVEFORM_LABELS[kind] || kind)}</small></div>
            <label>波形类型<select data-wf="kind">
              ${option('constant','恒定功耗')}
              ${option('step','阶跃上电')}
              ${option('pulse','单次脉冲')}
              ${option('duty_cycle','周期占空比')}
              ${option('cooldown','断电冷却')}
            </select></label>
            ${kind==='step' ? wfNum('起始时间 (s)','t_start_s',0.5)+wfNum('有效倍率','scale',1.0)+wfNum('空闲倍率','idle_scale',0.0) : ''}
            ${kind==='pulse' ? wfNum('脉冲起始 (s)','t_start_s',0.01)+wfNum('脉冲宽度 (s)','pulse_width_s',0.05)+wfNum('峰值倍率','scale',2.0)+wfNum('空闲倍率','idle_scale',0.0) : ''}
            ${kind==='duty_cycle' ? wfNum('周期 (s)','period_s',1.0)+wfNum('占空比 (0~1)','duty_cycle',0.2)+wfNum('导通倍率','scale',1.5)+wfNum('空闲倍率','idle_scale',0.0) : ''}
            ${kind==='cooldown' ? wfNum('关断时间 (s)','t_off_s',0.0)+wfNum('关断前倍率','scale',1.0)+wfNum('关断后倍率','idle_scale',0.0) : ''}
            ${numeric('结热容 Cth,j (J/K)','junction_capacitance_j_per_k','按封装默认')}
          </div>`;
        })() : ''}
        ${coolingActions(d)}
        ${sinkSetup(d)}
        ${hs?`<div class="th-hs-box" title="${esc(heatsinkTooltipText(hs))}">
          <div class="th-line"><strong>散热片参数</strong><small class="th-mono">${Number.isFinite(hs.ratioPct)?'散热率 '+fmt(hs.ratioPct,1)+'%':''}</small></div>
          ${numeric('鳍片高度 (mm)','heatsink_fin_height_mm',String(DEFAULT_HS.finHeightMm))}
          ${numeric('鳍片密度 (片/cm)','heatsink_fin_density_per_cm',String(DEFAULT_HS.finDensity))}
          ${numeric('热导率 (W/m·K)','heatsink_conductivity_w_per_mk',String(DEFAULT_HS.conductivity))}
          ${numeric('等效热阻 (K/W)','heatsink_rth_c_per_w','自动估算')}
        </div>`:''}
        ${d.power_basis?`<details class="th-power-basis" ${powerOpen?'open':''}><summary>功耗依据${d.power_basis.includes('供电分摊')?'与供电分摊':''}</summary><small>${esc(d.power_basis)}</small></details>`:''}
        ${currentInputs(d,numeric)}
        ${!d.assigned && !d.enabled && d.estimated_w>0?`<button class="btn btn-xs" data-trial="estimate" type="button">采用估算 ${watt(d.estimated_w,5)}</button>`:''}
      </div>`+readings+`<div class="th-part th-edit">
        <strong>热模型</strong>
        <label class="th-pad-only"><input type="checkbox" data-spec="pad_heat_only" ${checked(pads)}>按焊盘接触面积分配热流</label>
        ${pads?'<small class="th-warn">只填写流向板内的功率，不计封装和散热器。此设置仅用于本次试算，不带回供电草稿。</small>':''}
        <label class="th-pad-only"><input type="checkbox" data-spec="use_package_model" ${checked(advanced)}>高级封装模型（估算结温）</label>
        <div class="th-package" ${advanced?'':'hidden'}>
        <label>封装族<select data-spec="package_family">${option('','未指定')+Array.from(packages.keys(),k=>option(k,k)).join('')}</select></label>
        ${numeric('温限 (°C)','tj_max_c',d.tj_max_c??pkg?.limit??'未指定')}
        ${hs?'':numeric('散热片热阻 (K/W)','heatsink_rth_c_per_w','无')}
        </div>
        <details class="th-model" ${details?'open':''}><summary>热模型与热流分配</summary>
          <div ${advanced?'':'hidden'}>
          ${numeric('θJB (K/W)','theta_jb_c_per_w',r?.theta_jb??'未指定')}
          ${numeric('θJC 顶 (K/W)','theta_jc_c_per_w',r?.theta_jc??'未指定')}
          ${numeric('θJC 底 (K/W)','theta_jc_bottom_c_per_w',r?.theta_jc_bottom??'按封装默认')}
          ${numeric('ΨJT (K/W)','psi_jt_c_per_w',r?.psi_jt_spec_c_per_w??r?.psi_jt??'未指定')}
          ${numeric('ΨJB (K/W)','psi_jb_c_per_w',r?.psi_jb_spec_c_per_w??r?.psi_jb??'未指定')}
          <label>互连网络模式<select data-spec="interconnect_mode">
            ${option('','自动多节点 (auto)')}
            ${option('legacy_2r','传统 2R (legacy_2r)')}
          </select></label>
          <label>焊料空洞率 (0~1)<input type="number" min="0" max="1" step="0.05" data-ic="void_fraction" value="${esc(spec.interconnect?.void_fraction ?? '')}" placeholder="0"></label>
          <label>钢网覆盖率 (0~1)<input type="number" min="0.05" max="1" step="0.05" data-ic="stencil_coverage" value="${esc(spec.interconnect?.stencil_coverage ?? '')}" placeholder="0.75"></label>
          <label>引线框架合金<select data-ic="leadframe_alloy">
            ${option('','默认铜 (copper)')}
            ${option('copper','铜 (copper)')}
            ${option('alloy42','42合金 (alloy42)')}
          </select></label>
          <label class="th-calibration">热阻标定依据（可选）
            <input type="text" maxlength="240" data-spec="thermal_model_source" placeholder="手册页码或实测记录编号" value="${esc(spec.thermal_model_source||'')}" ${spec.theta_jb_c_per_w && spec.theta_jc_c_per_w?'':'disabled'}><!-- eds-allow: copy -->
          </label>
          <small ${pads?'hidden':''}>手动填写 θJB、θJC 后可补充标定依据。缺少依据时仅作估算，单独使用 θJA 无法推算本板结温。</small>
          </div>
          ${line('模型',onlyBoard?esc(thermalLabel):r?.network_topology && TOPOLOGY_LABELS[r.network_topology]?TOPOLOGY_LABELS[r.network_topology]:r?.model_kind==='2r'?'JEDEC 2R':r?'表面模型':twoR?'JEDEC 2R (待求解)':'表面模型')}
          ${onlyBoard?'':line('θJB / θJC',rthPair(r?.theta_jb??spec.theta_jb_c_per_w??pkg?.jb, r?.theta_jc??spec.theta_jc_c_per_w??pkg?.jc))}
          ${!onlyBoard && Number.isFinite(r?.case_top_temp_c)?line('顶壳温度 Tc,top',temp(r.case_top_temp_c)):''}
          <div class="th-resistance-details">${resistanceDetails(r)}</div>
          ${line('流向板内',watt(r?.heat_to_board_w,4))}
          ${line('流向顶部',watt(r?.heat_to_top_w,4))}
          ${!onlyBoard && Number.isFinite(r?.heat_to_epad_w)?line('EPAD 散热',watt(r.heat_to_epad_w,4)):''}
          ${!onlyBoard && Number.isFinite(r?.heat_to_leads_w)?line('引脚散热',watt(r.heat_to_leads_w,4)):''}
          ${!onlyBoard && Number.isFinite(r?.heat_to_balls_inner_w)?line('内圈焊球',watt(r.heat_to_balls_inner_w,4)):''}
          ${!onlyBoard && Number.isFinite(r?.heat_to_balls_outer_w)?line('外圈焊球',watt(r.heat_to_balls_outer_w,4)):''}
          ${!onlyBoard && Number.isFinite(r?.psi_jt_implied_c_per_w)?line('等效 ΨJT',fmt(r.psi_jt_implied_c_per_w,2)+' K/W'+(Number.isFinite(r?.psi_jt_spec_c_per_w)?' (手册 '+fmt(r.psi_jt_spec_c_per_w,2)+')':'')):''}
          ${!onlyBoard && Number.isFinite(r?.psi_jb_implied_c_per_w)?line('等效 ΨJB',fmt(r.psi_jb_implied_c_per_w,2)+' K/W'+(Number.isFinite(r?.psi_jb_spec_c_per_w)?' (手册 '+fmt(r.psi_jb_spec_c_per_w,2)+')':'')):''}
        </details>
      </div>`;
      /** @type {HTMLSelectElement} */ (el.querySelector('[data-spec="package_family"]')).value=spec.package_family;
      const icModeSel=/** @type {HTMLSelectElement | null} */ (el.querySelector('[data-spec="interconnect_mode"]'));
      if (icModeSel) icModeSel.value=spec.interconnect_mode==='legacy_2r' ? 'legacy_2r' : '';
      const icAlloySel=/** @type {HTMLSelectElement | null} */ (el.querySelector('[data-ic="leadframe_alloy"]'));
      if (icAlloySel) icAlloySel.value=spec.interconnect?.leadframe_alloy || '';
      const wfKindSel=/** @type {HTMLSelectElement | null} */ (el.querySelector('[data-wf="kind"]'));
      if (wfKindSel) wfKindSel.value=spec.waveform?.kind || 'constant';
      const rthInput=/** @type {HTMLInputElement} */ (el.querySelector('[data-spec="heatsink_rth_c_per_w"]'));
      if (rthInput) rthInput.disabled=!twoR;
      if (pads) {
        for (const control of el.querySelectorAll('.th-package [data-spec],.th-model [data-spec],.th-model [data-ic],[data-spec="use_package_model"]')) {
          control.setAttribute('disabled','');
        }
      }
    }
    function renderDeratingChart() {
      if (resistanceStatus()) return '<p>'+resistanceStatus()+' 完成后显示热降额与降频曲线。</p>';
      const cand=(result?.devices||[]).filter(r=>!boardOnly(r) && Array.isArray(r.derating_curve) && r.derating_curve.length>=2);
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
    function renderTransientChart() {
      const tr = result?.mode === 'transient' ? result.transient : null;
      if (!tr || !Array.isArray(tr.times_s) || tr.times_s.length < 2) {
        return '<p>' + (busy ? '正在求解瞬态温度历程 T(t)…' : '切换到瞬态热分析并点击「瞬态求解」后展示各器件结温/板温随时间变化曲线。') + '</p>';
      }
      const times = tr.times_s;
      const tMin = times[0];
      const tMax = Math.max(tMin + 1e-9, times[times.length - 1]);
      const peakArr = Array.isArray(tr.peak_temp_c) ? tr.peak_temp_c : [];
      const devJ = tr.device_junction_temps_c || {};
      const devB = tr.device_board_temps_c || {};
      const rows = result.devices || [];
      const ss = typeof SeriesStyles !== 'undefined' && SeriesStyles ? SeriesStyles : null;
      const fallbackTokens = ['--series-1', '--series-2', '--series-3', '--series-4', '--series-5', '--series-6'];
      const fallbackDashes = ['', '6 3', '2 2', '8 3 2 3', '10 3', '4 2 2 2'];
      const fallbackMarkers = ['circle', 'square', 'diamond', 'triangle', 'circle', 'square'];
      const sortedRefs = [...rows]
        .sort((a, b) => (b.refdes === selected ? 1 : 0) - (a.refdes === selected ? 1 : 0)
          || ((b.junction_temp_c ?? b.board_temp_c ?? -Infinity) - (a.junction_temp_c ?? a.board_temp_c ?? -Infinity)))
        .slice(0, 4);
      const series = sortedRefs.map((row, idx) => {
        const ref = row.refdes;
        const arr = Array.isArray(devJ[ref]) && devJ[ref].length === times.length
          ? devJ[ref]
          : (Array.isArray(devB[ref]) && devB[ref].length === times.length ? devB[ref] : null);
        if (!arr) return null;
        const style = ss
          ? ss.getStyle(idx)
          : {
              cssVar: 'var(' + fallbackTokens[idx % fallbackTokens.length] + ')',
              dash: fallbackDashes[idx % fallbackDashes.length],
              marker: fallbackMarkers[idx % fallbackMarkers.length],
            };
        return {
          ref,
          kind: Array.isArray(devJ[ref]) ? 'Tj' : 'Tb',
          arr,
          styleIdx: idx,
          color: style.cssVar,
          dash: style.dash,
          marker: style.marker,
          tjMax: Number.isFinite(row.tj_max_c) ? row.tj_max_c : null,
          tReach: Number.isFinite(row.t_reach_tj_max_s) ? row.t_reach_tj_max_s : null,
          isSelected: ref === selected,
        };
      }).filter(Boolean);

      let yMin = Infinity, yMax = -Infinity;
      for (const v of peakArr) {
        if (Number.isFinite(v)) { yMin = Math.min(yMin, v); yMax = Math.max(yMax, v); }
      }
      for (const s of series) {
        for (const v of s.arr) {
          if (Number.isFinite(v)) { yMin = Math.min(yMin, v); yMax = Math.max(yMax, v); }
        }
        if (Number.isFinite(s.tjMax)) yMax = Math.max(yMax, s.tjMax);
      }
      if (!Number.isFinite(yMin) || !Number.isFinite(yMax)) { yMin = 20; yMax = 100; }
      const padY = Math.max(2, (yMax - yMin) * 0.08);
      yMin = Math.floor(yMin - padY);
      yMax = Math.ceil(yMax + padY);
      const ySpan = Math.max(1, yMax - yMin);

      const W = 640, H = 136, L = 48, R = 28, T = 12, B = 24;
      const pw = W - L - R, ph = H - T - B;
      const xOf = t => L + ((t - tMin) / (tMax - tMin)) * pw;
      const yOf = v => T + ph - ((v - yMin) / ySpan) * ph;
      const pathOf = arr => arr.map((v, i) => (i === 0 ? 'M' : 'L') + xOf(times[i]).toFixed(1) + ',' + yOf(v).toFixed(1)).join(' ');

      const snaps = Array.isArray(tr.snapshots) ? tr.snapshots : [];
      const activeIdx = snaps.length
        ? Math.max(0, Math.min(snaps.length - 1, transientSnapIdx >= 0 ? transientSnapIdx : snaps.length - 1))
        : 0;
      const activeSnap = snaps.length ? snaps[activeIdx] : null;
      const cursorX = activeSnap && Number.isFinite(activeSnap.time_s) ? xOf(activeSnap.time_s) : null;
      const focusLimit = series.find(s => s.isSelected && s.tjMax != null) || series.find(s => s.tjMax != null) || null;
      const yTicks = [yMin, yMin + ySpan * 0.5, yMax];
      const xTicks = [
        { t: tMin, anchor: 'start' },
        { t: tMin + (tMax - tMin) * 0.5, anchor: 'middle' },
        { t: tMax, anchor: 'end' },
      ];

      const peakSwatch = '<svg class="th-lg-swatch" width="20" height="10" viewBox="0 0 20 10" aria-hidden="true">' +
        '<line x1="1" y1="5" x2="19" y2="5" stroke="var(--text-secondary)" stroke-width="1.5" stroke-dasharray="3 2"/>' +
        '</svg>';
      const legendItems = [
        `<span class="th-lg-item">${peakSwatch}板温峰值 Tb,peak (${temp(peakArr.length ? Math.max(...peakArr) : NaN)})</span>`,
        ...series.map(s => {
          const pk = Math.max(...s.arr);
          const reachTxt = s.tReach != null ? ` · 超温 ${fmtTimeS(s.tReach)}` : '';
          const swatch = ss
            ? ss.legendSwatchSvg(s.styleIdx, { inlineStyle: true })
            : `<svg class="th-lg-swatch" width="20" height="10" viewBox="0 0 20 10" aria-hidden="true"><line x1="1" y1="5" x2="19" y2="5" stroke="${s.color}" stroke-width="2"${s.dash ? ` stroke-dasharray="${s.dash}"` : ''}/></svg>`;
          return `<span class="th-lg-item">${swatch}${esc(s.ref)} ${s.kind} (${temp(pk)}${reachTxt})</span>`;
        }),
      ].join('');

      const seriesMarkersSvg = series.map(s => {
        const count = Math.min(6, times.length);
        const parts = [];
        for (let m = 0; m < count; m += 1) {
          const i = count === 1 ? 0 : Math.round((m * (times.length - 1)) / (count - 1));
          const v = s.arr[i];
          if (!Number.isFinite(v)) continue;
          const cx = xOf(times[i]);
          const cy = yOf(v);
          if (ss) {
            parts.push(ss.markerSvg(s.marker, cx, cy, { fill: s.color, stroke: 'var(--bg-recessed)', strokeWidth: 1 }, s.isSelected ? 0.95 : 0.8));
          } else {
            parts.push(`<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="2.6" fill="${s.color}" stroke="var(--bg-recessed)" stroke-width="1"/>`);
          }
        }
        return parts.join('');
      }).join('');

      const svgAriaAttrs = snaps.length
        ? `tabindex="0" role="slider" aria-label="瞬态温度响应曲线时间轴" aria-valuemin="0" aria-valuemax="${Math.max(0, snaps.length - 1)}" aria-valuenow="${activeIdx}" aria-valuetext="${esc(formatTransientScrubValueText(activeSnap, activeIdx, snaps.length))}"`
        : 'role="img" aria-label="瞬态温度响应曲线"';

      return `<div class="th-transient-chart">
        <div class="th-transient-legend">${legendItems}</div>
        <svg class="th-transient-svg" viewBox="0 0 ${W} ${H}" data-t-min="${tMin}" data-t-max="${tMax}" data-plot-left="${L}" data-plot-width="${pw}" ${svgAriaAttrs}>
          ${yTicks.map(v => `<line x1="${L}" y1="${yOf(v).toFixed(1)}" x2="${L + pw}" y2="${yOf(v).toFixed(1)}" stroke="currentColor" stroke-opacity="0.12"/>
            <text x="${L - 4}" y="${(yOf(v) + 3).toFixed(1)}" fill="currentColor" fill-opacity="0.7" text-anchor="end" font-size="11">${fmt(v, 0)}°C</text>`).join('')}
          ${xTicks.map(x => `<text x="${xOf(x.t).toFixed(1)}" y="${H - 6}" fill="currentColor" fill-opacity="0.7" text-anchor="${x.anchor}" font-size="11">${esc(fmtTimeS(x.t))}</text>`).join('')}
          ${focusLimit ? `<line x1="${L}" y1="${yOf(focusLimit.tjMax).toFixed(1)}" x2="${L + pw}" y2="${yOf(focusLimit.tjMax).toFixed(1)}" stroke="var(--verdict-fail-fg)" stroke-width="1.2" stroke-dasharray="4,3"/>
            <text x="${L + pw - 4}" y="${Math.max(T + 11, yOf(focusLimit.tjMax) - 3).toFixed(1)}" fill="var(--verdict-fail-fg)" text-anchor="end" font-size="11">${esc(focusLimit.ref)} Tj,max ${fmt(focusLimit.tjMax, 0)}°C</text>` : ''}
          ${peakArr.length === times.length ? `<path d="${pathOf(peakArr)}" fill="none" stroke="var(--text-secondary)" stroke-width="1.2" stroke-dasharray="3,2"/>` : ''}
          ${series.map(s => `<path d="${pathOf(s.arr)}" fill="none" stroke="${s.color}" stroke-width="${s.isSelected ? '2.2' : '1.5'}"${s.dash ? ` stroke-dasharray="${s.dash}"` : ''}/>`).join('')}
          ${seriesMarkersSvg}
          ${series.filter(s => s.tReach != null && s.tjMax != null).map(s =>
            `<circle cx="${xOf(s.tReach).toFixed(1)}" cy="${yOf(s.tjMax).toFixed(1)}" r="3.5" fill="var(--verdict-fail-fg)"/>`
          ).join('')}
          ${cursorX != null ? `<line class="th-transient-cursor" x1="${cursorX.toFixed(1)}" y1="${T}" x2="${cursorX.toFixed(1)}" y2="${T + ph}" stroke="var(--field-focus)" stroke-width="1.4" stroke-dasharray="2,2"/>` : ''}
        </svg>
      </div>`;
    }
    function syncTableExportButtons(hasRows) {
      const btnMain = /** @type {HTMLButtonElement | null} */ ($('thExportTable'));
      const btnSvg = /** @type {HTMLButtonElement | null} */ ($('thExportDeratingSvg'));
      if (btnMain) {
        if (table === 'derating' || table === 'transient') {
          btnMain.textContent = '导出 PNG';
          btnMain.title = table === 'transient' ? '导出当前瞬态温度曲线为 PNG 图片' : '导出当前热降额曲线为 PNG 图片';
          btnMain.disabled = !hasRows;
        } else {
          btnMain.textContent = '导出 CSV';
          btnMain.title = table === 'cooling' ? '导出当前散热措施表为 CSV' : '导出当前温度排行表为 CSV';
          btnMain.disabled = !hasRows;
        }
      }
      if (btnSvg) {
        btnSvg.hidden = table !== 'derating' && table !== 'transient';
        btnSvg.disabled = (table !== 'derating' && table !== 'transient') || !hasRows;
      }
    }
    let reportExporting = false;
    function exportThermalHtmlReport(mode = 'html') {
      if (!result || !state.boardToken) {
        message('完成热检后可导出完整报告。', 'th-warn');
        if (typeof showBanner === 'function') showBanner('完成热检后可导出完整报告。', 'warn');
        return Promise.resolve(null);
      }
      if (typeof PhysicsExport === 'undefined' || !PhysicsExport || typeof PhysicsExport.exportHtmlReport !== 'function') {
        return Promise.resolve(null);
      }
      if (reportExporting) return Promise.resolve(null);
      const amb = Number.isFinite(result.solved_ambient_c)
        ? result.solved_ambient_c
        : ($('thAmbient')?.valueAsNumber ?? 25);
      const dxMm = Number($('thPitch')?.value) || 0.5;
      const targetNet = net || state.analysis?.summary?.net || $('railSelect')?.value || '';
      const devicePowersW = {};
      for (const d of enabled()) {
        if (d && d.ref && !d.spec?.pad_heat_only && Number.isFinite(Number(d.spec?.dissipation_w)) && Number(d.spec.dissipation_w) > 0) {
          devicePowersW[d.ref] = Number(d.spec.dissipation_w);
        }
      }
      const payload = {
        board_token: state.boardToken,
        ...(targetNet ? { net: targetNet } : {}),
        dx_mm: dxMm,
        coupled: true,
        ...(Number.isFinite(amb) ? { ambient_temp_c: amb } : {}),
        ...(Object.keys(devicePowersW).length ? { device_powers_w: devicePowersW } : {}),
      };
      const triggerBtn = /** @type {HTMLButtonElement | null} */ ($('thExportReport'));
      return PhysicsExport.exportHtmlReport({
        mode,
        payload,
        boardName: state.filename || 'board',
        net: targetNet || 'thermal',
        triggerButton: triggerBtn,
        onStatus: (msg, level) => message(msg, level === 'err' ? 'th-bad' : level === 'warn' ? 'th-warn' : 'th-good'),
        onBusyChange: (isBusy) => {
          reportExporting = Boolean(isBusy);
        },
        shouldKeepDisabled: () => !result || !state.boardToken || busy || reportExporting,
      });
    }
    function exportThermalHeatmapPng() {
      const ctx = view && typeof view.getExportContext === 'function' ? view.getExportContext() : null;
      if (!ctx || !ctx.canvas || !ctx.hasField || !result) {
        message('完成热检后可导出板温热图快照。', 'th-warn');
        if (typeof showBanner === 'function') showBanner('完成热检后可导出板温热图快照。', 'warn');
        return Promise.resolve(null);
      }
      if (typeof PhysicsExport === 'undefined' || !PhysicsExport) return Promise.resolve(null);
      const boardSlug = PhysicsExport.sanitizeFilenameSegment(state.filename || 'board', 'board');
      const layerRaw = ctx.layerName || (face === 0 ? 'top' : 'bottom');
      const layerObj = Array.isArray(scene?.layers) ? scene.layers.find((l) => l && l.name === layerRaw) : null;
      const layerLabel = typeof formatLayerDisplay === 'function'
        ? formatLayerDisplay(layerRaw, layerObj?.display_name)
        : (layerObj?.display_name || layerRaw);
      const minLabel = $('thScaleMin')?.textContent || (ctx.scaleLow.toFixed(1) + ' °C');
      const maxLabel = $('thScaleMax')?.textContent || (ctx.scaleHigh.toFixed(1) + ' °C');
      const amb = Number.isFinite(result.solved_ambient_c) ? result.solved_ambient_c : $('thAmbient')?.valueAsNumber;
      const ambText = Number.isFinite(amb) ? ('环境: ' + fmt(amb, 1) + ' °C') : '';
      const convText = '对流: ' + coolingDescription();
      const emisText = thInput('thRadiation')?.checked ? ('辐射 ε=' + fmt(activeEmissivity(), 2)) : '无辐射';
      const safeLayer = PhysicsExport.sanitizeFilenameSegment(layerRaw, 'layer');
      return PhysicsExport.exportCanvasPngSnapshot({
        canvas: ctx.canvas,
        filename: 'eprjphys_' + boardSlug + '_thermal_' + safeLayer + '.png',
        legend: {
          visible: true,
          minLabel,
          maxLabel,
          unit: '°C',
          colorRamp: ctx.colorRamp,
          logScale: Boolean(ctx.scaleLog),
        },
        metadata: [
          '热检板温分布',
          '铜层: ' + layerLabel,
          ambText,
          convText,
          emisText,
          '范围: ' + minLabel + ' ~ ' + maxLabel,
        ].filter(Boolean),
        onStatus: (msg, level) => message(msg, level === 'warn' ? 'th-warn' : 'th-good'),
      });
    }
    function projectThermalRankDevices() {
      const fine = result?.mesh_history?.length > 1;
      const allDevs = (result?.devices || []).map((r) => {
        const d = get(r.refdes);
        if (!d) return null;
        const [label, cls] = status(r);
        const sideLabel = side(d);
        const waiver = typeof WaiverPopover !== 'undefined' && WaiverPopover
          ? WaiverPopover.matchWaiver(WaiverPopover.resolveWaiverTarget(r, 'device_thermal', { ruleId: 'PHY_DEVICE_TJ', refdes: d.ref }))
          : null;
        const sevKey = cls === 'th-error' ? 'error' : cls === 'th-warn' ? 'warn' : 'ok';
        const deltaTemp = Number.isFinite(r.board_temp_c) && Number.isFinite(result?.solved_ambient_c)
          ? r.board_temp_c - result.solved_ambient_c
          : null;
        return { r, d, label, cls, sevKey, sideLabel, deltaTemp, waiver };
      }).filter(Boolean);

      const tblCtrl = typeof PhysicsTableController !== 'undefined' ? PhysicsTableController : null;
      const rankColumns = [
        { key: 'refdes', label: '器件', type: 'string', defaultDir: 'asc', sortValue: (e) => e.d.ref },
        { key: 'side', label: '板面', type: 'string', defaultDir: 'asc', sortValue: (e) => e.sideLabel },
        { key: 'package', label: '封装', type: 'string', defaultDir: 'asc', sortValue: (e) => e.d.spec?.package_family || '' },
        { key: 'power_w', label: '功耗 (W)', type: 'number', defaultDir: 'desc', sortValue: (e) => e.r.power_w },
        { key: 'board_temp_c', label: '附近板温 Tb', type: 'number', defaultDir: 'desc', sortValue: (e) => e.r.board_temp_c },
        { key: 'delta_temp_c', label: '相对环境温升', type: 'number', defaultDir: 'desc', sortValue: (e) => e.deltaTemp },
        { key: 'junction_temp_c', label: fine ? '最细结温 (估算)' : '估算结温 Tj', type: 'number', defaultDir: 'desc', sortValue: (e) => e.r.junction_temp_c },
        { key: 'margin_c', label: fine ? '最细裕量' : '裕量', type: 'number', defaultDir: 'asc', sortValue: (e) => e.r.margin_c },
        { key: 'status', label: '状态', type: 'severity', defaultDir: 'desc', sortValue: (e) => e.sevKey },
        { key: 'theta_ja_self_c_per_w', label: '自身热阻 (K/W)', type: 'number', defaultDir: 'desc', sortValue: (e) => e.r.theta_ja_self_c_per_w },
        { key: 'cross_heating_rise_c', label: '交叉温升 (°C)', type: 'number', defaultDir: 'desc', sortValue: (e) => e.r.cross_heating_rise_c },
        { key: 'actions', label: '操作', sortable: false },
      ];
      if (!allDevs.length) {
        return {
          allDevs,
          filtered: [],
          tblCtrl,
          tabState: { sort: { key: 'board_temp_c', dir: 'desc' }, q: '', side: '', severity: '', hideWaived: false },
          rankColumns,
        };
      }

      const tabState = tblCtrl
        ? tblCtrl.getState('thermal_rank', { defaultSort: { key: 'board_temp_c', dir: 'desc' } })
        : { sort: { key: 'board_temp_c', dir: 'desc' }, q: '', side: '', severity: '', hideWaived: false };

      let filtered = allDevs.filter((entry) => {
        if (tabState.hideWaived && entry.waiver) return false;
        if (tabState.side && entry.sideLabel !== tabState.side) return false;
        if (tabState.severity && entry.sevKey !== tabState.severity) return false;
        if (tabState.q && tblCtrl && !tblCtrl.matchesQuery(tabState.q, [
          entry.d.ref, entry.d.name, entry.d.spec?.package_family, entry.sideLabel, entry.label,
        ])) return false;
        return true;
      });

      if (tblCtrl) {
        filtered = tblCtrl.sortRows(filtered, rankColumns, tabState.sort);
      } else {
        filtered.sort((a, b) => (b.r.board_temp_c ?? -Infinity) - (a.r.board_temp_c ?? -Infinity));
      }
      return { allDevs, filtered, tblCtrl, tabState, rankColumns };
    }
    function exportThermalTableOrChart(format) {
      if (typeof PhysicsExport === 'undefined' || !PhysicsExport) return null;
      const boardSlug = PhysicsExport.sanitizeFilenameSegment(state.filename || 'board', 'board');
      const onStatus = (msg, level) => message(msg, level === 'warn' ? 'th-warn' : 'th-good');
      const numOrEmpty = (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : '');
      if (table === 'derating' || table === 'transient') {
        const svgEl = $('thTable')?.querySelector('svg');
        if (!svgEl) {
          const chartName = table === 'transient' ? '瞬态温度曲线' : '热降额曲线';
          onStatus('当前没有可导出的' + chartName + '。', 'warn');
          if (typeof showBanner === 'function') showBanner('当前没有可导出的' + chartName + '。', 'warn');
          return null;
        }
        const focusRef = PhysicsExport.sanitizeFilenameSegment(selected || 'device', 'device');
        const prefix = table === 'transient' ? '_transient_' : '_derating_';
        const svgOptions = table === 'transient'
          ? { chartLabel: '瞬态温度曲线', svgLabel: '瞬态温度曲线矢量图', pngLabel: '瞬态温度曲线图表' }
          : { chartLabel: '热降额曲线', svgLabel: '热降额矢量图', pngLabel: '热降额图表' };
        if (format === 'svg') {
          return PhysicsExport.exportSvgAsSvg(svgEl, 'eprjphys_' + boardSlug + prefix + focusRef + '.svg', onStatus, svgOptions);
        }
        return PhysicsExport.exportSvgAsPng(svgEl, 'eprjphys_' + boardSlug + prefix + focusRef + '.png', onStatus, svgOptions);
      }
      if (table === 'rank') {
        const { allDevs, filtered } = projectThermalRankDevices();
        const csvRows = filtered.map((entry, i) => {
          const { r, d, label, sideLabel, deltaTemp } = entry;
          const tbRise = deltaTemp != null ? Number(deltaTemp.toFixed(3)) : '';
          return [
            i + 1,
            d.ref,
            d.name || '',
            sideLabel,
            d.spec?.package_family || '',
            numOrEmpty(r.power_w),
            numOrEmpty(r.board_temp_c),
            tbRise,
            numOrEmpty(r.junction_temp_c),
            numOrEmpty(r.margin_c),
            label,
            numOrEmpty(r.theta_ja_self_c_per_w),
            numOrEmpty(r.cross_heating_rise_c),
          ];
        });
        const filterNote = filtered.length < allDevs.length
          ? ('已按当前筛选导出 ' + filtered.length + ' / ' + allDevs.length + ' 个器件')
          : '';
        return PhysicsExport.exportCsv({
          headers: [
            'rank', 'refdes', 'name', 'side', 'package_family', 'power_w',
            'board_temp_c', 'board_temp_rise_c', 'junction_temp_c', 'margin_c',
            'status', 'theta_ja_self_c_per_w', 'cross_heating_rise_c',
          ],
          rows: csvRows,
          filename: 'eprjphys_' + boardSlug + '_thermal_ranking.csv',
          statusNote: filterNote,
          onStatus,
        });
      }
      const coolingRows = [];
      if ($('thConvection').value === 'forced') {
        const airSide = AIR_SIDE_LABELS[$('thAirSide')?.value || 'both'] || '双面吹风';
        const airLen = optNum('thAirLen');
        const currentResult = !resultStale && !state.boardDirty;
        const hTop = currentResult && Number.isFinite(result?.h_conv_top_w_per_m2k) ? result.h_conv_top_w_per_m2k : optNum('thHTop');
        const hBot = currentResult && Number.isFinite(result?.h_conv_bottom_w_per_m2k) ? result.h_conv_bottom_w_per_m2k : optNum('thHBot');
        const hPart = (Number.isFinite(hTop) || Number.isFinite(hBot))
          ? ` · h ${Number.isFinite(hTop) ? fmt(hTop, 1) : '自动'}/${Number.isFinite(hBot) ? fmt(hBot, 1) : '自动'} W/m²·K`
          : '';
        const airDesc = `${$('thWind').value} m/s · ${airSide}` + (Number.isFinite(airLen) ? ` · L ${fmt(airLen, 0)} mm` : '') + hPart;
        coolingRows.push([
          '全板', '强制风冷', airDesc,
          '', '', '', '',
          numOrEmpty($('thWind').value), airSide, numOrEmpty(hTop), numOrEmpty(hBot),
        ]);
      }
      devices.filter((d) => d.enabled && d.spec.use_package_model && !d.spec.pad_heat_only && Number(d.spec.heatsink_rth_c_per_w) > 0).forEach((d) => {
        const r = reading(d.ref);
        const hs = getHeatsinkInfo(d, r);
        if (!hs) return;
        const desc = `${fmt(hs.finDensity, 1)} 片/cm · ${fmt(hs.conductivity, 0)} W/m·K · ${fmt(hs.rth, 1)} K/W` +
          (Number.isFinite(hs.ratioPct) ? ` · 散热率 ${fmt(hs.ratioPct, 1)}%` : '');
        coolingRows.push([
          d.ref, '散热片', desc,
          numOrEmpty(hs.rth), numOrEmpty(hs.finDensity), numOrEmpty(hs.conductivity), numOrEmpty(hs.ratioPct),
          '', '', '', '',
        ]);
      });
      return PhysicsExport.exportCsv({
        headers: [
          'scope', 'measure', 'parameters',
          'heatsink_rth_c_per_w', 'fin_density_per_cm', 'conductivity_w_per_mk', 'heat_ratio_pct',
          'airflow_m_s', 'air_side', 'h_top_w_per_m2k', 'h_bottom_w_per_m2k',
        ],
        rows: coolingRows,
        filename: 'eprjphys_' + boardSlug + '_thermal_cooling.csv',
        onStatus,
      });
    }
    function renderSolid3dTable() {
      const solids = Array.isArray(result?.solid_3d_results) ? result.solid_3d_results : [];
      const warns = Array.isArray(result?.solid_3d_warnings) ? result.solid_3d_warnings : [];
      const warnHtml = warns.length
        ? `<div class="th-3d-warnings"><strong>3D 实体告警 (${warns.length})</strong><ul>${warns.map(w => `<li>${esc(String(w))}</li>`).join('')}</ul></div>`
        : '';
      if (!solids.length) {
        return warnHtml + '<p>' + (busy ? '正在求解 3D 实体温度场…' : '暂无 3D 实体导热结果。请在上方「3D 导热」栏配置 STEP/OBJ 路径或启用 KiCad 封装 3D 发现后重新求解。') + '</p>';
      }
      const rowsHtml = solids.map(s => {
        const names = Array.isArray(s.solid_names) ? s.solid_names.join(', ') : '';
        const sWarns = Array.isArray(s.warnings) && s.warnings.length ? s.warnings.join('; ') : '—';
        return `<tr>` +
          `<td class="th-mono">${esc(s.refdes || '—')}</td>` +
          `<td>${esc(names || '—')}</td>` +
          `<td class="th-mono">${Number.isFinite(s.voxel_count) ? s.voxel_count : '—'}</td>` +
          `<td class="th-mono">${Number.isFinite(s.peak_temp_c) ? fmt(s.peak_temp_c, 2) + ' °C' : '—'}</td>` +
          `<td class="th-mono">${Number.isFinite(s.mean_temp_c) ? fmt(s.mean_temp_c, 2) + ' °C' : '—'}</td>` +
          `<td class="th-mono">${Number.isFinite(s.die_peak_temp_c) ? fmt(s.die_peak_temp_c, 2) + ' °C' : '—'}</td>` +
          `<td class="th-mono">${Number.isFinite(s.pcb_contact_temp_c) ? fmt(s.pcb_contact_temp_c, 2) + ' °C' : '—'}</td>` +
          `<td class="th-mono">${Number.isFinite(s.pcb_contact_area_mm2) ? fmt(s.pcb_contact_area_mm2, 2) + ' mm²' : '—'}</td>` +
          `<td class="th-mono">${Number.isFinite(s.heat_to_board_w) ? fmt(s.heat_to_board_w, 3) + ' W' : '—'}</td>` +
          `<td class="th-mono">${Number.isFinite(s.heat_to_ambient_w) ? fmt(s.heat_to_ambient_w, 3) + ' W' : '—'}</td>` +
          `<td>${esc(sWarns)}</td>` +
          `</tr>`;
      }).join('');
      return warnHtml +
        `<table class="th-table"><thead><tr>` +
        `<th>位号/实体</th><th>几何体</th><th>体素</th><th>峰值温度</th><th>均温</th><th>芯片结温</th><th>PCB 接触温</th><th>接触面积</th><th>导至 PCB</th><th>散至环境</th><th>诊断</th>` +
        `</tr></thead><tbody>${rowsHtml}</tbody></table>`;
    }
    function rank() {
      if (table==='solid3d') {
        $('thTable').innerHTML=renderSolid3dTable();
        syncTableExportButtons(false);
        return;
      }
      if (table==='transient') {
        $('thTable').innerHTML=renderTransientChart();
        const mountedSvg=$('thTable')?.querySelector('svg.th-transient-svg');
        transientChartResult=mountedSvg ? result : null;
        transientChartSelected=mountedSvg ? (selected || null) : null;
        syncTableExportButtons(Boolean(mountedSvg));
        return;
      }
      transientChartResult=null;
      transientChartSelected=null;
      if (table==='derating') {
        $('thTable').innerHTML=renderDeratingChart();
        syncTableExportButtons(Boolean($('thTable')?.querySelector('svg')));
        return;
      }
      if (table==='rank') {
        const { allDevs, filtered, tblCtrl, tabState, rankColumns } = projectThermalRankDevices();

        if (!allDevs.length) {
          $('thTable').innerHTML='<p>'+(busy?'正在求解温度场…':result?'本次仅计算直流铜损。':'完成热检后按器件附近板温从高到低排列。')+'</p>';
          syncTableExportButtons(false);
          return;
        }

        const sideOpts=[...new Set(allDevs.map(e=>e.sideLabel))].map(s=>[s,s]);
        const toolbarHtml=tblCtrl
          ? tblCtrl.renderToolbar({
              tabKey: 'thermal_rank',
              state: tabState,
              searchPlaceholder: '搜索位号、器件名或封装…',
              showHideWaived: true,
              facets: [
                { key: 'side', placeholder: '全部板面', options: sideOpts },
                {
                  key: 'severity',
                  placeholder: '全部状态',
                  preserveOrder: true,
                  options: [['error', '超温 / 超限'], ['warn', '待核对 / 偏低'], ['ok', '已核项通过']],
                },
              ],
              counterText: '显示 ' + filtered.length + ' / 共 ' + allDevs.length + ' 个器件',
            })
          : '';
        const theadHtml=tblCtrl
          ? tblCtrl.renderHeaderRow(rankColumns, tabState.sort)
          : '<tr>'+rankColumns.map(c=>'<th>'+esc(c.label)+'</th>').join('')+'</tr>';
        const tbodyHtml=filtered.map((entry,i)=>{
          const { r, d, label, cls, sevKey, sideLabel, deltaTemp, waiver }=entry;
          const bDev=baseline?.devices?.get(d.ref);
          let actCell='';
          if (waiver && typeof WaiverPopover!=='undefined' && WaiverPopover) {
            actCell=WaiverPopover.renderWaivedBadge(waiver);
          } else if (sevKey!=='ok' && typeof WaiverPopover!=='undefined' && WaiverPopover) {
            actCell='<button type="button" class="btn btn-xs btn-waive" data-th-waive="'+esc(d.ref)+'" data-waive-rule="PHY_DEVICE_TJ" data-waive-scope="'+esc(d.ref)+'" aria-expanded="false" title="为此器件结温添加签核豁免">豁免…</button>';
          }
          const cells=[
            `${i+1}　<b>${esc(d.ref)}</b> · ${esc(d.name)}`,
            esc(sideLabel),
            esc(d.spec.package_family||'—'),
            powerValue(r.power_w),
            `<span${hoverAttr(r.board_temp_c)}>${temp(r.board_temp_c)}${bDev?fmtDeltaHtml(r.board_temp_c,bDev.board_temp_c,true):''}</span>`,
            deltaTemp!=null?fmtSigned(deltaTemp)+' °C':'—',
            `<span${hoverAttr(r.junction_temp_c)}>${temp(r.junction_temp_c)}${bDev?fmtDeltaHtml(r.junction_temp_c,bDev.junction_temp_c,true):''}</span>`,
            temp(r.margin_c)+(bDev?fmtDeltaHtml(r.margin_c,bDev.margin_c,false):''),
            `<b class="${cls}">${label}</b>`,
            `<span class="th-resistance th-self" title="${boardOnly(r)?'入板热阻':'在板 θJA'}">${fmt(r.theta_ja_self_c_per_w,2)}</span>`,
            `<span class="th-resistance th-cross">${fmt(r.cross_heating_rise_c,2)}</span>`,
            actCell,
          ];
          const rowCls=(d.ref===selected?'active':'')+(waiver?' row-waived':'');
          return `<tr tabindex="0" data-ref="${esc(d.ref)}" data-hover-ref="${esc(d.ref)}" class="${rowCls.trim()}">`+
            cells.map(v=>'<td>'+v+'</td>').join('')+'</tr>';
        }).join('');
        const tableContainer=$('thTable');
        tableContainer.innerHTML=toolbarHtml+(filtered.length
          ? '<table class="th-rank-table"><thead>'+theadHtml+'</thead><tbody>'+tbodyHtml+'</tbody></table>'
          : '<p>没有符合当前筛选条件的器件。</p>');
        if (tblCtrl) {
          tblCtrl.bindToolbar(tableContainer, 'thermal_rank', tabState, () => rank(), { debounceMs: 120 });
          tblCtrl.bindSortHeaders(tableContainer, tabState, () => rank());
        }
        tableContainer.querySelectorAll('[data-th-waive]').forEach(btn=>{
          btn.addEventListener('click', ev=>{
            ev.stopPropagation();
            if (typeof WaiverPopover!=='undefined' && WaiverPopover) {
              WaiverPopover.openPopover(btn, {
                rule_id: btn.getAttribute('data-waive-rule') || 'PHY_DEVICE_TJ',
                scope: btn.getAttribute('data-waive-scope') || btn.getAttribute('data-th-waive') || '*',
              }, {
                source: 'thermal_table_waiver',
                onSaved: () => rank(),
              });
            }
          });
        });
        syncTableExportButtons(filtered.length > 0);
        return;
      }
      const header=['作用范围','措施','参数',''];
      const rows=devices.filter(d=>d.enabled && d.spec.use_package_model && !d.spec.pad_heat_only && Number(d.spec.heatsink_rth_c_per_w)>0).map(d=>{
        const r=reading(d.ref);
        const hs=getHeatsinkInfo(d,r);
        if (!hs) return null;
        const desc=`${fmt(hs.finDensity,1)} 片/cm · ${fmt(hs.conductivity,0)} W/m·K · ${fmt(hs.rth,1)} K/W` +
          (Number.isFinite(hs.ratioPct) ? ` · 散热率 ${fmt(hs.ratioPct,1)}%` : '');
        return [d.ref,esc(d.ref),'散热片',`<span title="${esc(heatsinkTooltipText(hs))}">${esc(desc)}</span>`,'<button type="button" data-remove>移除</button>'];
      }).filter(Boolean);
      if ($('thConvection').value==='forced') {
        const airSide=AIR_SIDE_LABELS[$('thAirSide')?.value || 'both'] || '双面吹风';
        const airLen=optNum('thAirLen');
        const currentResult=!resultStale && !state.boardDirty;
        const hTop=currentResult && Number.isFinite(result?.h_conv_top_w_per_m2k) ? result.h_conv_top_w_per_m2k : optNum('thHTop');
        const hBot=currentResult && Number.isFinite(result?.h_conv_bottom_w_per_m2k) ? result.h_conv_bottom_w_per_m2k : optNum('thHBot');
        const hPart=(Number.isFinite(hTop) || Number.isFinite(hBot))
          ? ` · h ${Number.isFinite(hTop)?fmt(hTop,1):'自动'}/${Number.isFinite(hBot)?fmt(hBot,1):'自动'} W/m²·K`
          : '';
        const airDesc=`${esc($('thWind').value)} m/s · ${airSide}`+(Number.isFinite(airLen)?` · L ${fmt(airLen,0)} mm`:'')+hPart;
        rows.unshift(['','全板','强制风冷',airDesc,'<button type="button" data-remove>恢复自然对流</button>']);
      }
      const actions=table==='cooling'?coolingActions(get(selected),true):'';
      $('thTable').innerHTML=actions+(rows.length?'<table><thead><tr>'+header.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+
        rows.map(([ref,...cells])=>`<tr tabindex="0" data-ref="${esc(ref)}" data-hover-ref="${esc(ref)}" class="${ref===selected?'active':''}">`+
          cells.map(v=>'<td>'+v+'</td>').join('')+'</tr>').join('')+'</tbody></table>':
        table==='rank'?'<p>'+(busy?'正在求解温度场…':result?'本次仅计算直流铜损。':'完成热检后按器件附近板温从高到低排列。')+'</p>':'');
      syncTableExportButtons(rows.length > 0);
    }
    function coolingDescription(req=null) {
      const mode=req?.convection ?? $('thConvection').value;
      if (mode==='vacuum') {
        const rs=req ? req.radiation_sink_temp_c : optNum('thRadSink');
        return Number.isFinite(rs) ? '真空 · 冷壁 '+fmt(rs,0)+' °C' : '真空 · 无对流';
      }
      if (mode==='constant') {
        const hTop=req ? req.h_conv_top_w_per_m2k : optNum('thHTop');
        const hBot=req ? req.h_conv_bottom_w_per_m2k : optNum('thHBot');
        return `恒定 h (${Number.isFinite(hTop)?fmt(hTop,1):'10'}/${Number.isFinite(hBot)?fmt(hBot,1):'8'})`;
      }
      if (mode==='forced') {
        const hTop=req ? req.h_conv_top_w_per_m2k : optNum('thHTop');
        const hBot=req ? req.h_conv_bottom_w_per_m2k : optNum('thHBot');
        if (hTop>=0 || hBot>=0) return '风冷 · 指定 h';
        return '风冷 '+fmt(req ? req.airflow : $('thWind').valueAsNumber,2)+' m/s';
      }
      return mode==='vertical' ? '自然对流 · 竖直' : '自然对流 · 水平';
    }
    function renderChassisAndClamps() {
      const chList = $('thChassisList');
      if (chList) {
        chList.innerHTML = chassisContacts.length
          ? chassisContacts.map((c, idx) => {
              const rect = Array.isArray(c.rect_mm) ? c.rect_mm : [0, 0, 10, 10];
              const chName = c.name || `CH${idx+1}`;
              return `<div class="th-bc-row" data-chassis-idx="${idx}">` +
                `<input type="text" data-ch-field="name" value="${esc(chName)}" aria-label="名称" placeholder="名称">` +
                `<input type="text" data-ch-field="layer" value="${esc(c.layer || 'BottomLayer')}" aria-label="层" placeholder="BottomLayer">` +
                `<input type="text" data-ch-field="rect_mm" value="${esc(rect.join(','))}" aria-label="矩形 cx,cy,w,h (mm)" placeholder="cx,cy,w,h">` +
                `<input type="number" step="any" min="0.000001" data-ch-field="r_tim_m2k_per_w" value="${c.r_tim_m2k_per_w ?? ''}" aria-label="R_tim (m²K/W)" placeholder="R_tim">` +
                `<input type="number" step="any" min="-270" max="500" data-ch-field="sink_temp_c" value="${c.sink_temp_c ?? 25}" aria-label="冷板温度 °C" placeholder="°C">` +
                `<button class="btn btn-xs" type="button" data-del-chassis="${idx}" aria-label="删除机壳接触 ${esc(chName)}" title="删除机壳接触 ${esc(chName)}"><span aria-hidden="true">×</span></button>` +
                `</div>`;
            }).join('')
          : '<small>未配置机壳/冷板接触。</small>';
      }
      const clList = $('thClampList');
      if (clList) {
        clList.innerHTML = edgeClamps.length
          ? edgeClamps.map((c, idx) => {
              const st = Array.isArray(c.start_mm) ? c.start_mm : [0, 0];
              const en = Array.isArray(c.end_mm) ? c.end_mm : [0, 10];
              const layersStr = Array.isArray(c.layers) ? c.layers.join(',') : '';
              return `<div class="th-bc-row" data-clamp-idx="${idx}">` +
                `<input type="text" data-cl-field="start_mm" value="${esc(st.join(','))}" aria-label="起点 x,y (mm)" placeholder="x1,y1">` +
                `<input type="text" data-cl-field="end_mm" value="${esc(en.join(','))}" aria-label="终点 x,y (mm)" placeholder="x2,y2">` +
                `<input type="number" step="any" min="0.1" data-cl-field="strip_width_mm" value="${c.strip_width_mm ?? 2}" aria-label="宽度 mm" placeholder="宽 mm">` +
                `<input type="number" step="any" min="-270" max="500" data-cl-field="temperature_c" value="${c.temperature_c ?? 25}" aria-label="夹持温度 °C" placeholder="°C">` +
                `<input type="text" data-cl-field="layers" value="${esc(layersStr)}" aria-label="层(留空全部)" placeholder="全部层">` +
                `<button class="btn btn-xs" type="button" data-del-clamp="${idx}" aria-label="删除板边夹持 #${idx + 1}" title="删除板边夹持 #${idx + 1}"><span aria-hidden="true">×</span></button>` +
                `</div>`;
            }).join('')
          : '<small>未配置板边等温夹持。</small>';
      }
    }
    function render() {
      if (!root().hidden && typeof renderConditionsChip === 'function') renderConditionsChip();
      const convMode=$('thConvection').value;
      const isForced=convMode==='forced';
      const isConstant=convMode==='constant';
      const isTr=isTransientMode();
      $('thWindBox').hidden=!isForced;
      if ($('thForcedBar')) $('thForcedBar').hidden=!(isForced || isConstant);
      if ($('thForcedBarTitle')) $('thForcedBarTitle').textContent=isConstant ? '恒定换热系数' : '风冷参数';
      if ($('thAirSideWrap')) $('thAirSideWrap').hidden=!isForced;
      if ($('thAirLenWrap')) $('thAirLenWrap').hidden=!isForced;
      if ($('thTransientBar')) $('thTransientBar').hidden=!isTr;
      if ($('thInitialTempWrap')) $('thInitialTempWrap').hidden=($('thInitialState')?.value || 'ambient')!=='scalar';
      if ($('thTabTransient')) $('thTabTransient').hidden=!isTr && result?.mode!=='transient';
      if (!isTr && result?.mode!=='transient' && table==='transient') table='rank';
      const hasSolid3d = Boolean(
        (Array.isArray(result?.solid_3d_results) && result.solid_3d_results.length) ||
        (Array.isArray(result?.solid_3d_warnings) && result.solid_3d_warnings.length)
      );
      if ($('thTabSolid3d')) $('thTabSolid3d').hidden=!hasSolid3d;
      if (!hasSolid3d && table==='solid3d') table='rank';
      if ($('th3dSummary')) {
        const sCount = Array.isArray(result?.solid_3d_results) ? result.solid_3d_results.length : 0;
        const wCount = Array.isArray(result?.solid_3d_warnings) ? result.solid_3d_warnings.length : 0;
        $('th3dSummary').textContent = (hasSolid3d && !resultStale && !state.boardDirty)
          ? `已耦合 ${sCount} 个 3D 实体${wCount ? ` · ${wCount} 条告警` : ''}`
          : '';
      }
      // Catalog loading restores board-specific defaults. Do not accept edits it would overwrite.
      for (const field of root().querySelectorAll('.th-controls input, .th-controls select, #thForcedBar input, #thForcedBar select, #thTransientBar input, #thTransientBar select, #th3dBar input, #thPhysics input')) {
        /** @type {HTMLInputElement | HTMLSelectElement} */ (field).disabled = !scene;
      }
      if ($('thMeshCheck') && isTr) /** @type {HTMLInputElement} */ ($('thMeshCheck')).disabled = true;
      if ($('thTransientSummary')) {
        const tr = result?.mode === 'transient' ? result.transient : null;
        $('thTransientSummary').textContent = (isTr && tr && !resultStale && !state.boardDirty)
          ? `时长 ${fmtTimeS(tr.duration_s)} · ${tr.n_steps} 步 · Cth ${fmt(tr.total_heat_capacity_j_per_k, 2)} J/K · 预条件 ${tr.preconditioner_builds} 次`
          : '';
      }
      if ($('thEmissivity')) $('thEmissivity').disabled=!scene || !$('thRadiation').checked;
      if ($('thRadSink')) $('thRadSink').disabled=!scene || !$('thRadiation').checked;
      if ($('thConnBox')) $('thConnBox').hidden=!thInput('thConnectorCooling').checked;
      renderChassisAndClamps();
      if ($('thForcedH')) {
        $('thForcedH').textContent=((isForced || isConstant) && !resultStale && !state.boardDirty && Number.isFinite(result?.h_conv_top_w_per_m2k) && Number.isFinite(result?.h_conv_bottom_w_per_m2k))
          ? `当前换热系数: 顶 ${fmt(result.h_conv_top_w_per_m2k,1)} / 底 ${fmt(result.h_conv_bottom_w_per_m2k,1)} W/(m²·K)`
          : '';
      }
      renderJouleRails();
      const baseBtn = /** @type {HTMLButtonElement | null} */ ($('thBaseline'));
      if (baseBtn) {
        baseBtn.disabled = !baseline && (!result || resultStale || busy || state.boardDirty);
        baseBtn.textContent = baseline ? '清除基准' : '设为基准';
        baseBtn.setAttribute('aria-pressed', String(Boolean(baseline)));
      }
      const compareBtn=/** @type {HTMLButtonElement | null} */ ($('thCompareAir'));
      if (compareBtn) {
        compareBtn.disabled=!result || resultStale || busy || Boolean(state.boardDirty);
        compareBtn.textContent=isForced?'对比自然对流':'对比风冷';
      }
      $('thApply').disabled=!enabled().some(d=>!d.spec.pad_heat_only) || !result || resultStale || busy || Boolean(state.boardDirty);
      $('thReset').disabled=!scene;
      $('thSolve').disabled=busy || (!scene && !loadFailed) || Boolean(state.boardDirty);
      if (loadFailed && !scene && !busy) $('thSolve').textContent='重新识别';
      else if (!busy) $('thSolve').textContent=isTr ? '▶ 瞬态求解' : (thInput('thMeshCheck').checked ? '▶ 加密复核' : '▶ 快速热检');
      $('thSolve').title=state.boardDirty ? staleBoardHint : '';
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
      metrics(); sourceList(); inspector(); rank(); resistanceBanner(); syncScrubberUI();
      view.update(scene,activeCanvasResult(),face,devices,selected);
      const exportPngBtn = /** @type {HTMLButtonElement | null} */ ($('thExportPng'));
      if (exportPngBtn) {
        const expCtx = view && typeof view.getExportContext === 'function' ? view.getExportContext() : null;
        exportPngBtn.disabled = !result || !expCtx?.hasField || busy;
      }
      const exportReportBtn = /** @type {HTMLButtonElement | null} */ ($('thExportReport'));
      if (exportReportBtn) {
        exportReportBtn.disabled = !result || !state.boardToken || busy || reportExporting;
      }
    }
    function requestData() {
      const amb=$('thAmbient').valueAsNumber;
      if (!Number.isFinite(amb) || amb<-40 || amb>150) throw new Error('环境温度需在 -40 ~ 150 °C 之间。');
      const emis=activeEmissivity();
      if (!Number.isFinite(emis) || emis<0 || emis>1) throw new Error('表面发射率 ε 需在 0 ~ 1 之间。');
      const conv=$('thConvection').value;
      const hTopPre=(conv==='forced' || conv==='constant') ? optNum('thHTop') : null;
      const hBotPre=(conv==='forced' || conv==='constant') ? optNum('thHBot') : null;
      const hasManualH=conv==='forced' && ((hTopPre!=null && Number.isFinite(hTopPre)) || (hBotPre!=null && Number.isFinite(hBotPre)));
      const windOpt=optNum('thWind');
      const wind=hasManualH ? windOpt : $('thWind').valueAsNumber;
      if (conv==='forced') {
        if (hasManualH) {
          if (wind!=null && (!Number.isFinite(wind) || wind<0 || wind>50)) throw new Error('强制风冷风速需在 0 ~ 50 m/s 之间。');
        } else if (!Number.isFinite(wind) || wind<0.01 || wind>50) {
          throw new Error('强制风冷风速需在 0.01 ~ 50 m/s 之间。');
        }
      }
      const radSink=optNum('thRadSink');
      if (radSink!=null && (!Number.isFinite(radSink) || radSink<-270 || radSink>500)) {
        throw new Error('辐射冷壁温度需在 -270 ~ 500 °C 之间。');
      }
      const devicePayload = enabled().map(d => {
        const s = d.spec;
        const out = { refdes: s.refdes, dissipation_w: s.dissipation_w };
        if (d.power_source) out.power_source = d.power_source;
        if (d.power_basis) out.power_basis = d.power_basis;
        if (d.power_confidence) out.power_confidence = d.power_confidence;
        if (Number.isFinite(s.output_current_a)) out.output_current_a=s.output_current_a;
        if (Number.isFinite(s.operating_current_a)) {
          if (!currentPower(d)) throw new Error(missingPowerHint(d));
          out.operating_current_a=s.operating_current_a;
          if (d.current_model==='load') out.operating_voltage_v=s.operating_voltage_v;
          if (d.current_model==='resistive') out.resistance_ohm=s.resistance_ohm;
        }
        if (isTransientMode()) {
          const cleanWf = cleanWaveformForRequest(s.waveform);
          if (cleanWf) out.waveform = cleanWf;
          if (!s.pad_heat_only && s.junction_capacitance_j_per_k != null && s.junction_capacitance_j_per_k !== '' && Number.isFinite(Number(s.junction_capacitance_j_per_k)) && Number(s.junction_capacitance_j_per_k) >= 0) {
            out.junction_capacitance_j_per_k = Number(s.junction_capacitance_j_per_k);
          }
        }
        if (s.pad_heat_only) return {...out,pad_heat_only:true};
        if (!s.use_package_model) return out;
        out.use_package_model=true;
        if (s.theta_jb_c_per_w && s.theta_jc_c_per_w && s.thermal_model_source?.trim()) {
          out.thermal_model_source=s.thermal_model_source.trim();
        }
        if (s.package_family) out.package_family = s.package_family;
        if (s.layer) out.layer = s.layer;
        if (s.footprint_size_mm) out.footprint_size_mm = s.footprint_size_mm;
        for (const k of ['theta_ja_c_per_w','theta_jb_c_per_w','theta_jc_c_per_w','theta_jc_bottom_c_per_w',
          'psi_jt_c_per_w','psi_jb_c_per_w','heatsink_rth_c_per_w','tj_max_c']) {
          if (s[k] != null && Number.isFinite(Number(s[k])) && Number(s[k]) > 0) out[k] = Number(s[k]);
        }
        if (!s.heatsink_rth_manual && Number(s.heatsink_fin_height_mm) > 0) {
          for (const k of [
            'heatsink_fin_height_mm',
            'heatsink_fin_density_per_cm',
            'heatsink_conductivity_w_per_mk',
            'heatsink_base_thickness_mm',
            'heatsink_fin_thickness_mm',
          ]) {
            if (s[k] != null && Number.isFinite(Number(s[k])) && Number(s[k]) > 0) out[k] = Number(s[k]);
          }
        }
        if (s.interconnect_mode === 'auto' || s.interconnect_mode === 'legacy_2r') {
          out.interconnect_mode = s.interconnect_mode;
        }
        const ic = cleanInterconnect(s.interconnect);
        if (ic) out.interconnect = ic;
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
      if (isTransientMode()) {
        const dur = $('thDurationS')?.valueAsNumber;
        if (!Number.isFinite(dur) || dur <= 0 || dur > 86400) throw new Error('瞬态总时长需在 0 ~ 86400 s 之间。');
        const nSteps = Math.round($('thNSteps')?.valueAsNumber || 0);
        if (!Number.isFinite(nSteps) || nSteps < 1 || nSteps > 500) throw new Error('瞬态步数需在 1 ~ 500 之间。');
        const snaps = Math.round($('thSnapshots')?.valueAsNumber ?? 8);
        if (!Number.isFinite(snaps) || snaps < 0 || snaps > 24) throw new Error('快照数量需在 0 ~ 24 之间。');
        const initState = $('thInitialState')?.value || 'ambient';
        const trOpts = {
          duration_s: dur,
          n_steps: nSteps,
          initial_state: initState,
          max_snapshots: snaps,
          time_grid_mode: 'piecewise_uniform',
        };
        if (initState === 'scalar') {
          const t0 = $('thInitialTempC')?.valueAsNumber;
          if (!Number.isFinite(t0) || t0 < -40 || t0 > 300) throw new Error('初始板温需在 -40 ~ 300 °C 之间。');
          trOpts.initial_temp_c = t0;
        }
        const activeTrWf = cleanWaveformForRequest(transientDefaultWaveform);
        if (activeTrWf) {
          trOpts.waveform = activeTrWf;
        }
        if (req.joule) {
          const devWfs = devicePayload.map(d => d.waveform).filter(Boolean);
          const jouleWf = activeTrWf || (
            devWfs.length > 0 && devWfs.every(w => JSON.stringify(w) === JSON.stringify(devWfs[0]))
              ? { ...devWfs[0] }
              : null
          );
          if (jouleWf) {
            trOpts.joule_waveform = jouleWf;
            if (!trOpts.waveform) trOpts.waveform = { ...jouleWf };
          }
        }
        req.mode = 'transient';
        req.mesh_check = false;
        req.transient = trOpts;
      }
      if (scene && Array.isArray(scene.layers) && scene.layers.length > 2) {
        req.all_layers = true;
      }
      if (req.connector_cooling) {
        const connMap = parseConnectorConductances(true);
        req.connector_conductance_w_per_k = connMap ?? null;
      }
      if (radSink!=null) {
        req.radiation_sink_temp_c=radSink;
      }
      if (chassisContacts.length) {
        req.chassis_contacts=structuredClone(chassisContacts);
      }
      if (edgeClamps.length) {
        req.edge_clamps=structuredClone(edgeClamps);
      }
      const stepPath = String(/** @type {HTMLInputElement | null} */ ($('thStepPath'))?.value || '').trim();
      const objPath = String(/** @type {HTMLInputElement | null} */ ($('thObjPath'))?.value || '').trim();
      const discoverKicad = Boolean(/** @type {HTMLInputElement | null} */ ($('thDiscoverKicad'))?.checked);
      const kicadDirsRaw = String(/** @type {HTMLInputElement | null} */ ($('thKicad3dDirs'))?.value || '').trim();
      if (stepPath) req.step_path = stepPath;
      if (objPath) req.obj_path = objPath;
      if (discoverKicad) req.discover_kicad_models = true;
      if (kicadDirsRaw) {
        const dirs = kicadDirsRaw.split(',').map(s => s.trim()).filter(Boolean);
        if (dirs.length) req.kicad_3dmodel_dirs = dirs;
      }
      const timThick = optNum('thTimThickMm');
      const timK = optNum('thTimK');
      if (timThick != null || timK != null) {
        if (timThick != null && (!Number.isFinite(timThick) || timThick < 0 || timThick > 50)) {
          throw new Error('TIM 厚度需在 0 ~ 50 mm 之间。');
        }
        if (timK != null && (!Number.isFinite(timK) || timK <= 0 || timK > 500)) {
          throw new Error('TIM 导热系数需在 0 ~ 500 W/(m·K) 之间。');
        }
        req.solid_3d_tim = {
          thickness_mm: timThick ?? 0,
          k_w_per_mk: timK ?? 3.0,
        };
      }
      if (conv==='forced' || conv==='constant') {
        if (conv==='forced') {
          req.airflow_side=$('thAirSide')?.value || 'both';
          const airLen=optNum('thAirLen');
          if (airLen!=null) {
            if (!Number.isFinite(airLen) || airLen<1 || airLen>2000) throw new Error('风道特征长度需在 1 ~ 2000 mm 之间。');
            req.airflow_char_length_mm=airLen;
          } else {
            req.airflow_char_length_mm=null;
          }
        }
        const hTop=optNum('thHTop');
        if (hTop!=null) {
          if (!Number.isFinite(hTop) || hTop<0 || hTop>2000) throw new Error('顶面对流换热系数需在 0 ~ 2000 W/(m²·K) 之间。');
          req.h_conv_top_w_per_m2k=hTop;
        } else {
          req.h_conv_top_w_per_m2k=null;
        }
        const hBot=optNum('thHBot');
        if (hBot!=null) {
          if (!Number.isFinite(hBot) || hBot<0 || hBot>2000) throw new Error('底面对流换热系数需在 0 ~ 2000 W/(m²·K) 之间。');
          req.h_conv_bottom_w_per_m2k=hBot;
        } else {
          req.h_conv_bottom_w_per_m2k=null;
        }
      }
      const missing=req.devices.find(d=>!(d.dissipation_w>0));
      if (missing) throw new Error(missingPowerHint(get(missing.refdes)));
      if (!req.devices.length && !req.joule) throw new Error('请选择发热器件并填写功耗，或开启焦耳热。');
      if (req.joule) {
        const electrical=jouleInputs();
        if (!Array.isArray(electrical.joule_rails) || !electrical.joule_rails.length) {
          throw new Error('请至少勾选一个供电网络。');
        }
        const badRail=electrical.joule_rails.find(r=>!r.net || !(r.current_a>0));
        if (badRail) throw new Error('请先为已勾选网络填写大于 0 的焦耳热负载电流。');
        Object.assign(req,electrical);
      }
      return req;
    }
    function largeStudy(body,data=null) {
      const summary=state.boardSummary;
      const layers=scene?.layers?.length || summary?.layers?.length || summary?.counts?.copper_layers || summary?.copper_layer_count || 0;
      return layers>=8 || body.devices?.length>=32 || summary?.counts?.pads>=3000 ||
        data?.solver_nodes>=250000 || data?.grid_cells>=250000;
    }
    function thermalTimeout(body) {
      const large=body.mesh_check || largeStudy(body,body.stage==='resistance'?result:null);
      const minimum=large?(body.stage==='resistance'?900000:600000):120000;
      return Math.max(minimum,Math.min(600000,(Number(state.bridgeTimeoutSec)||120)*1000));
    }
    async function request(body) {
      controller=new AbortController();
      const timeoutMs=thermalTimeout(body);
      try {
        return await bridgeRequest('/api/v1/board/thermal','POST',body,{signal:controller.signal,timeoutMs});
      } catch (err) {
        if (!(err?.timedOut || err?.name==='TimeoutError' || err?.code==='TIMEOUT')) throw err;
        const stage=body.catalog?'热源识别':body.stage==='resistance'?'热阻与网格复核':'温度场求解';
        const hint=body.catalog?'请重新识别。':body.stage==='resistance'?'温度场已保留，可单独重试。':
          '建议先选择较粗网格并关闭自适应复核，再重新计算。';
        throw new Error(stage+'超时（'+fmt(timeoutMs/1000,0)+' 秒）。'+hint);
      }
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
      const valid=()=>job===resistance && !resultStale && acceptsResult(ticket);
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
      resistance.paused=resistance.deferred=false;
      resistance.error='';
      refreshResistance();
      void completeResistance(++revision);
    }
    function solveNotes(req) {
      const failed=result.devices.filter(r=>violations(r).length);
      const pending=result.devices.filter(r=>!boardOnly(r) && !violations(r).length && review(r).length);
      const notes=globalReview(req.mesh_check || result.mesh_converged===false);
      if (pending.length) notes.push(pending.length+' 项待核对，详见器件检查器');
      if (failed.length) notes.unshift(failed.length+' 项超限 · '+failed.slice(0,3).map(r=>r.refdes+' '+violations(r).join('、')).join(' · '));
      const tone=failed.length?'th-error':notes.length?'th-warn':'';
      message(notes.join(' · '),tone);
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
        jouleKey=currentJouleKey();
        const missing=missingSources().map(d=>d.ref);
        const estimates=new Set(enabled().filter(d=>d.preset).map(d=>d.ref));
        const unconfirmed=enabled().filter(unconfirmedEstimate).length;
        busy=true; $('thSolve').textContent='求解中…'; $('thSolve').disabled=true;
        setCancelVisible(true);
        root().setAttribute('aria-busy','true');
        message((req.mode==='transient'?'正在进行瞬态热求解':(req.joule?'正在计算电热耦合':'正在计算板温'))+'（'+pitchText(req.dx_mm)+(req.mesh_check?' · 网格复核':'')+'）…');
        elapsedTimer=setInterval(()=>{
          $('thSolve').textContent='计算中 '+Math.floor((Date.now()-t0)/1000)+' s';
        },1000);
        render();
        const data=await stageRequest(req,'temperature');
        if (!acceptsResult(ticket)) return;
        if (!data.ok || data.board_token!==req.board_token || !data.fields?.length) throw new Error('温度场未返回，请重新同步板卡。');
        const rawDevices = Array.isArray(data.devices) ? data.devices : [];
        const returnedRefs=new Set(rawDevices.map(row=>row?.refdes));
        if (req.devices.some(d=>!returnedRefs.has(d.refdes))) throw new Error('器件温度结果不完整，请重新求解。');
        for (const device of req.devices) {
          if (device.pad_heat_only && !rawDevices.some(row=>row.refdes===device.refdes && row.pad_heat_only===true && row.junction_temp_c==null)) {
            throw new Error('当前引擎未确认焊盘热源模式，请更新配套引擎后重试。');
          }
        }
        if (Number.isFinite(data.ambient_temp_c) && Math.abs(data.ambient_temp_c-req.ambient_temp_c)>1e-6) {
          throw new Error('返回结果与当前热检环境温度不一致，请重新求解。');
        }
        lastSolveElapsedMs = Math.max(0, Date.now() - t0);
        if (lastSolveElapsedMs >= (req.mesh_check ? 250 : 2000) && !userToggledAutoSolve) {
          const autoEl = /** @type {HTMLInputElement | null} */ ($('thAutoSolve'));
          if (autoEl) autoEl.checked = false;
        }
        data.solved_ambient_c=data.ambient_temp_c ?? req.ambient_temp_c;
        data.solved_cooling=coolingDescription(req);
        data.solved_request=req;
        data.solved_missing_sources=missing;
        data.solved_estimates=estimates;
        data.solved_unconfirmed_count=unconfirmed;
        data.legacyRatings=rawDevices.some(r=>!hasRatings(r));
        data.devices=rawDevices.map(deviceReading);
        result=data;
        if (req.mode==='transient') {
          const snaps = Array.isArray(data.transient?.snapshots) ? data.transient.snapshots : [];
          transientSnapIdx = snaps.length ? snaps.length - 1 : -1;
          if ($('thTabTransient')) table = 'transient';
          resistance = null;
          data.thermal_stage='full';
          data.resistance_pending=false;
        } else {
          transientSnapIdx = -1;
          const deferred=!req.mesh_check && !data.mesh_pending && largeStudy(req,data);
          resistance=rawDevices.every(hasResistance) && !data.mesh_pending ? null : {req,pending:!deferred,deferred,error:''};
          if (pendingStage(data) && !resistance) {
            data.thermal_stage='full';
            data.resistance_pending=false;
          }
        }
        resultStale=false;
        solveNotes(req);
      } catch (err) {
        if (acceptsResult(ticket)) {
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
      if (typeof renderConditionsChip === 'function') renderConditionsChip();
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
        if (typeof showBanner === 'function') showBanner(staleBoardHint, 'warn');
        return;
      }
      const background=state.analysisRun;
      if (background?.triggerSource==='rail_switch' && !background.partial) {
        background.yieldedToThermal=true;
        background.controller.abort();
      }
      setThermalView(true);
      view?.setHoverTemp?.(null);
      if (owner===current() && scene && signature===intentKey()) {
        if (state.boardDirty) {
          message(staleBoardHint,'th-warn');
          sync(); render();
          return;
        }
        net=$('railSelect').value;
        const advEl = /** @type {HTMLInputElement | null} */ ($('phyAdvAmbientTempC'));
        const advStr = String(advEl?.value || '').trim();
        if (!localAmbient && advStr !== '' && Number.isFinite(Number(advStr)) && Number(advStr) !== $('thAmbient').valueAsNumber) {
          $('thAmbient').value = advStr;
          syncAutoHeatsinkRth();
          resultStale = Boolean(result);
        }
        syncJouleRailDefaults(false);
        const nextJouleKey=currentJouleKey();
        if (jouleKey!==nextJouleKey) resultStale = Boolean(result);
        jouleKey=nextJouleKey;
        sync(); render();
        if ((!result || resultStale) && !busy && thInput('thAutoSolve').checked && canSolve()) solve();
        else if (resistance && !resistance.error && !resistance.deferred && !resistance.paused) retryResistance();
        return;
      }
      invalidate();
      loadFailed=false;
      owner=current(); net=$('railSelect').value;
      const ticket=revision;
      scene=null; catalog=[]; defaults=[]; devices=[]; selected=null;
      result=null; resistance=null; baseline=null; resultStale=false; jouleKey=null;
      transientChartResult=null; transientChartSelected=null;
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
    function acceptsResult(ticket) {
      if (ticket!==revision || !here()) return false;
      if (currentJouleKey()===jouleKey && (!thInput('thJoule').checked || userEditedRailSelection || net===$('railSelect').value)) return true;
      sync();
      return false;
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
        message(staleBoardHint,'th-warn');
        render();
        return;
      }
      const netChanged=net!==$('railSelect').value;
      if (netChanged) {
        net=$('railSelect').value;
        syncJouleRailDefaults(false);
      }
      if (scene && currentJouleKey()!==jouleKey) {
        afterParamEdit();
        if (solveTimer) render();
      } else if (netChanged) render();
    }
    function missingPowerHint(d) {
      if (d.spec.operating_current_a>0 && d.current_model==='load') return '请补充 '+d.ref+' 的实际工作电压 (V)，或直接填写功耗 (W)。';
      if (d.spec.operating_current_a>0 && d.current_model==='resistive') return '请补充 '+d.ref+' 的导通电阻 (Ω)，或直接填写功耗 (W)。';
      return '请填写 '+d.ref+' 的耗散功率 (W) 或工作电流 (A)，或取消勾选该器件。';
    }
    function afterParamEdit(opts) {
      jouleKey=currentJouleKey();
      if (typeof renderConditionsChip === 'function') renderConditionsChip();
      const o = opts || {};
      if (state.boardDirty) {
        message(staleBoardHint,'th-warn');
        render();
        return;
      }
      if (canSolve()) {
        const autoEl = /** @type {HTMLInputElement | null} */ ($('thAutoSolve'));
        const autoOn = !autoEl || autoEl.checked;
        if (!autoOn) {
          changed(undefined, true);
          render();
          return;
        }
        scheduleSolve();
        return;
      }
      const missing=enabled().find(d=>!(d.spec.dissipation_w>0));
      if (missing) {
        changed(missingPowerHint(missing)+(result?'当前保留上次温度场。':''),true);
      } else if (thInput('thConnectorCooling').checked && parseConnectorConductances(false) === undefined) {
        changed('端子热导格式应为 位号=数值(W/K)，例如 J1=0.08, USB1=0.12。', true);
      } else if (thInput('thJoule').checked && !enabledJouleRails().length) {
        changed('请至少勾选一个供电网络。', true);
      } else if (thInput('thJoule').checked && invalidEnabledJouleRail()) {
        changed('请为已勾选网络填写焦耳热负载电流 (A)。', true);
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
      if (input.closest && input.closest('#thTable')) return;
      if (input.dataset.sinkParam) return;
      if (!scene || ['thTraces','thContours'].includes(input.id)) return;
      if (input.id==='thScrubRange') {
        settleScrub(Number(input.value) || 0);
        return;
      }
      if (input.id==='thScrubLockScale') {
        cancelPendingScrub();
        scrubActive = false;
        view?.update?.(scene, activeCanvasResult(), face, devices, selected);
        return;
      }
      if (input.id==='thMode') {
        stopScrubPlay({ settle: false });
        if (isTransientMode() && $('thTabTransient')) table='transient';
        else if (!isTransientMode() && table==='transient') table='rank';
        afterParamEdit();
        render();
        return;
      }
      if (input.id==='thTransientPreset') {
        if (input.value !== 'custom') applyTransientPreset(input.value);
        afterParamEdit();
        render();
        return;
      }
      if (['thStepPath','thObjPath','thDiscoverKicad','thKicad3dDirs','thTimThickMm','thTimK'].includes(input.id)) {
        afterParamEdit();
        return;
      }
      if (input.id==='thDurationS' || ['thNSteps','thInitialState','thInitialTempC','thSnapshots'].includes(input.id)) {
        if ($('thTransientPreset')) $('thTransientPreset').value='custom';
        afterParamEdit();
        if (input.id==='thInitialState') render();
        return;
      }
      if (input.dataset.wf) {
        const d=get(selected);
        if (!d) return;
        const wf=ensureWaveform(d.spec);
        const wKey=input.dataset.wf;
        if (wKey==='kind') {
          wf.kind=input.value;
          if (wf.kind==='step') { wf.t_start_s ??= 0.5; wf.scale ??= 1.0; wf.idle_scale ??= 0.0; }
          if (wf.kind==='pulse') { wf.t_start_s ??= 0.01; wf.pulse_width_s ??= 0.05; wf.scale ??= 2.0; wf.idle_scale ??= 0.0; }
          if (wf.kind==='duty_cycle') { wf.t_start_s ??= 0.0; wf.period_s ??= 1.0; wf.duty_cycle ??= 0.2; wf.scale ??= 1.5; wf.idle_scale ??= 0.0; }
          if (wf.kind==='cooldown') { wf.t_off_s ??= 0.0; wf.scale ??= 1.0; wf.idle_scale ??= 0.0; }
        } else {
          const val=input.valueAsNumber;
          if (!Number.isFinite(val) || val<0 || (wKey==='duty_cycle' && val>1)) {
            input.setCustomValidity(wKey==='duty_cycle' ? '占空比需在 0 ~ 1 之间。' : '请输入非负数值。');
            input.reportValidity();
            input.setCustomValidity('');
            return;
          }
          wf[wKey]=val;
        }
        transientDefaultWaveform = null;
        if ($('thTransientPreset')) $('thTransientPreset').value='custom';
        afterParamEdit();
        if (wKey==='kind') render();
        return;
      }
      if (input.id==='thLayer') {
        face = Math.max(0, Math.min(bottomIdx(), Number(input.value) || 0));
        render();
        return;
      }
      if (input.id==='thAutoSolve') {
        userToggledAutoSolve = true;
        if (!input.checked && solveTimer !== null) {
          changed('自动重算已关闭。', true);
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
      if (input.id==='thRailsSelectAll') {
        userEditedRailSelection=true;
        for (const r of availableJouleRails()) railEnabledByNet.set(r.net, input.checked);
        return afterParamEdit();
      }
      if (input.dataset.railEnable) {
        userEditedRailSelection=true;
        railEnabledByNet.set(input.dataset.railEnable, input.checked);
        return afterParamEdit();
      }
      if (input.dataset.railCurrent) {
        const rNet=input.dataset.railCurrent;
        currentByNet.set(rNet,{value:input.value,estimated:false});
        if (railEnabledByNet.get(rNet)) return afterParamEdit();
        renderJouleRails();
        return;
      }
      if (input.dataset.railGnd) {
        const rNet=input.dataset.railGnd;
        railGndByNet.set(rNet, input.checked);
        if (railEnabledByNet.get(rNet)) return afterParamEdit();
        renderJouleRails();
        return;
      }
      const ref=input.dataset.enable, key=input.dataset.spec, icKey=input.dataset.ic;
      let focusWattInput = false;
      if (icKey) {
        const d=get(selected);
        if (!d) return;
        const ic = Object.assign({}, d.spec.interconnect || {});
        if (icKey === 'leadframe_alloy') {
          if (input.value === 'copper' || input.value === 'alloy42') ic.leadframe_alloy = input.value;
          else delete ic.leadframe_alloy;
        } else {
          const rawStr = String(input.value || '').trim();
          if (rawStr === '') {
            delete ic[icKey];
          } else {
            const val = input.valueAsNumber;
            const bad = input.validity.badInput || !Number.isFinite(val) ||
              (icKey === 'void_fraction' && (val < 0 || val > 1)) ||
              (icKey === 'stencil_coverage' && (val <= 0 || val > 1));
            if (bad) {
              input.setCustomValidity(icKey === 'void_fraction' ? '请输入 0 ~ 1 之间的空洞率。' : '请输入 (0, 1] 之间的覆盖率。');
              input.reportValidity();
              input.value = d.spec.interconnect?.[icKey] ?? '';
              input.setCustomValidity('');
              return;
            }
            ic[icKey] = val;
          }
        }
        const cleaned = cleanInterconnect(ic);
        if (cleaned) d.spec.interconnect = cleaned;
        else delete d.spec.interconnect;
      } else if (ref) {
        const d=get(ref);
        if (!d) return;
        d.enabled=input.checked; selected=ref;
        face=layerIdxOf(d.layer);
        focusWattInput = Boolean(d.enabled && !(d.spec.dissipation_w > 0));
      } else if (key) {
        const d=get(selected);
        if (!d) return;
        if (key==='pad_heat_only' || key==='use_package_model') {
          d.spec[key]=input.checked;
        } else if (key==='thermal_model_source') {
          d.spec.thermal_model_source=input.value.trim();
        } else if (key==='interconnect_mode') {
          if (input.value === 'auto' || input.value === 'legacy_2r') d.spec.interconnect_mode = input.value;
          else delete d.spec.interconnect_mode;
        } else if (key==='package_family') {
          delete d.spec.thermal_model_source;
          d.spec.package_family=input.value;
          for (const k of ['theta_ja_c_per_w','theta_jb_c_per_w','theta_jc_c_per_w','theta_jc_bottom_c_per_w','psi_jt_c_per_w','psi_jb_c_per_w','tj_max_c','footprint_size_mm']) delete d.spec[k];
          sinkDraft=null;
          removeSink(d.spec);
        } else {
          const val=input.valueAsNumber;
          if (input.validity.badInput || val<0 || ((['tj_max_c','operating_current_a','operating_voltage_v','resistance_ohm'].includes(key) || key.startsWith('theta_') || key.startsWith('psi_')) && val===0)) {
            input.setCustomValidity('请输入有效的正数或留空。');
            input.reportValidity();
            input.value=d.spec[key]??'';
            input.setCustomValidity('');
            return;
          }
          if (['theta_jb_c_per_w','theta_jc_c_per_w'].includes(key) && d.spec[key]!==val) {
            delete d.spec.thermal_model_source;
            if (!(val>0)) removeSink(d.spec);
          }
          if (key==='junction_capacitance_j_per_k') {
            d.spec[key]=Number.isFinite(val) && val>=0 ? val : null;
          } else {
            d.spec[key]=val>0?val:null;
          }
          if (['output_current_a','operating_current_a','operating_voltage_v','resistance_ohm'].includes(key)) {
            if (key==='output_current_a' && val===0) d.spec.output_current_a=0;
            // Supply voltage and resistance are inert until a current is specified.
            if (['operating_voltage_v','resistance_ohm'].includes(key) && !d.spec.operating_current_a) return;
            const op=currentPower(d);
            if (op && Number.isFinite(op.watts)) {
              useOperatingPoint(d,Number(op.watts.toPrecision(12)),op.basis);
            } else {
              d.spec.dissipation_w=null;
              d.enabled=true;
              d.preset=d.userEdited=d.assigned=false;
              d.power_basis=d.power_source=d.power_confidence='';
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
            delete d.spec.operating_current_a;
            d.enabled=val>0; d.preset=false; d.userEdited=d.assigned=Number.isFinite(val);
            d.power_source=d.userEdited ? 'user_manual' : '';
            d.power_confidence='';
            d.power_basis=d.userEdited ? '用户填写器件耗散功率' : '';
          }
        }
      } else if (input.dataset.chField) {
        const row = input.closest('[data-chassis-idx]');
        const idx = row ? Number(row.dataset.chassisIdx) : -1;
        const item = chassisContacts[idx];
        if (item) {
          const f = input.dataset.chField;
          if (f === 'rect_mm') {
            const parts = String(input.value || '').split(',').map(v => Number(v.trim()));
            if (parts.length === 4 && parts.every(Number.isFinite)) item.rect_mm = parts;
          } else if (f === 'r_tim_m2k_per_w' || f === 'sink_temp_c') {
            const v = Number(input.value);
            if (Number.isFinite(v)) item[f] = v;
          } else {
            item[f] = String(input.value || '').trim();
          }
        }
      } else if (input.dataset.clField) {
        const row = input.closest('[data-clamp-idx]');
        const idx = row ? Number(row.dataset.clampIdx) : -1;
        const item = edgeClamps[idx];
        if (item) {
          const f = input.dataset.clField;
          if (f === 'start_mm' || f === 'end_mm') {
            const parts = String(input.value || '').split(',').map(v => Number(v.trim()));
            if (parts.length === 2 && parts.every(Number.isFinite)) item[f] = parts;
          } else if (f === 'layers') {
            const parts = String(input.value || '').split(',').map(s => s.trim()).filter(Boolean);
            item.layers = parts.length ? parts : null;
          } else {
            const v = Number(input.value);
            if (Number.isFinite(v)) item[f] = v;
          }
        }
      } else if (['thConvection','thWind','thAirSide','thAirLen','thHTop','thHBot','thRadiation','thEmissivity','thRadSink'].includes(input.id)) {
        if (input.id==='thConvection' && (input.value==='horizontal' || input.value==='vertical')) naturalMode=input.value;
        syncAutoHeatsinkRth();
        if (input.id==='thConvection' || input.id==='thRadiation') render();
      } else if (input.id==='thAmbient') {
        localAmbient=true;
        syncAutoHeatsinkRth();
      }
      afterParamEdit({ focusWattInput });
    }
    function switchCooling() {
      const forced=$('thConvection').value==='forced';
      if (!forced) naturalMode=$('thConvection').value;
      $('thConvection').value=forced ? naturalMode : 'forced';
      if (!forced && !($('thWind').valueAsNumber>0) && !(optNum('thHTop')>0 || optNum('thHBot')>0)) {
        $('thWind').value='1.5';
      }
      syncAutoHeatsinkRth();
    }
    function removeSink(spec) {
      for (const k of ['heatsink_rth_c_per_w','heatsink_fin_density_per_cm','heatsink_conductivity_w_per_mk','heatsink_fin_height_mm','heatsink_rth_manual']) delete spec[k];
    }
    function editSink(action) {
      const d=get(selected);
      if (sinkUnavailable(d)) return;
      const s=d.spec;
      if (action==='sink-cancel') {
        sinkDraft=null;
        inspector();
        return;
      }
      if (root().querySelector('.inspector-folded')) $('thShowInspector')?.click();
      const panel=root().querySelector('.th-inspector');
      panel.scrollTop=0;
      if (action==='sink-apply') {
        if (sinkDraft?.device!==d) return;
        for (const field of /** @type {NodeListOf<HTMLInputElement>} */ ($('thDevice').querySelectorAll('input[data-sink-param]'))) {
          if (!(field.valueAsNumber>0) || !field.validity.valid) {
            field.setCustomValidity('请输入大于 0 的数值。');
            field.reportValidity();
            field.setCustomValidity('');
            return;
          }
          sinkDraft[field.dataset.sinkParam]=field.valueAsNumber;
        }
        s.theta_jb_c_per_w=sinkDraft.jb;
        s.theta_jc_c_per_w=sinkDraft.jc;
        delete s.thermal_model_source;
      } else if (getHeatsinkInfo(d,reading(d.ref))) {
        removeSink(s);
        afterParamEdit();
        if (solveTimer) render();
        return;
      } else if (!hasThermalPair(d)) {
        // Keep partial edits out of the active thermal model until both resistances are valid.
        sinkDraft ??= {device:d, jb:s.theta_jb_c_per_w, jc:s.theta_jc_c_per_w,
          height:DEFAULT_HS.finHeightMm, density:DEFAULT_HS.finDensity, conductivity:DEFAULT_HS.conductivity};
        inspector();
        /** @type {HTMLInputElement | null} */ ($('thDevice').querySelector('input[data-sink-param]'))?.focus();
        return;
      }
      s.use_package_model=true;
      if (!s.heatsink_rth_c_per_w || sinkDraft) {
        s.heatsink_fin_density_per_cm=sinkDraft?.density ?? DEFAULT_HS.finDensity;
        s.heatsink_conductivity_w_per_mk=sinkDraft?.conductivity ?? DEFAULT_HS.conductivity;
        s.heatsink_fin_height_mm=sinkDraft?.height ?? DEFAULT_HS.finHeightMm;
        s.heatsink_rth_manual=false;
        s.heatsink_rth_c_per_w=estimateHeatsinkRth(d,s.heatsink_fin_density_per_cm,s.heatsink_conductivity_w_per_mk,s.heatsink_fin_height_mm);
      }
      sinkDraft=null;
      afterParamEdit();
      if (solveTimer) render();
    }
    function click(ev) {
      if (ev.target && ev.target.closest && ev.target.closest('[data-tbl-toolbar], [data-th-waive], th.sortable')) return;
      const target=ev.target.closest('button,[data-ref]');
      if (!target) return;
      const data=target.dataset, ref=target.closest('[data-ref]')?.dataset.ref;
      if (data.groups) {
        for (const section of $('thList').querySelectorAll('details')) section.open=data.groups==='expand';
        return;
      }
      if ('remove' in data) {
        if (ref && get(ref)) {
          removeSink(get(ref).spec);
        } else {
          $('thConvection').value=naturalMode;
          syncAutoHeatsinkRth();
        }
        return afterParamEdit();
      }
      if (target.id === 'thAddChassis') {
        chassisContacts.push({
          name: `CH${chassisContacts.length + 1}`,
          layer: 'BottomLayer',
          rect_mm: [10, 10, 10, 10],
          r_tim_m2k_per_w: 0.001,
          sink_temp_c: Number($('thAmbient')?.valueAsNumber) || 25,
        });
        render();
        return afterParamEdit();
      }
      if (target.id === 'thAddClamp') {
        edgeClamps.push({
          start_mm: [0, 0],
          end_mm: [0, 20],
          strip_width_mm: 2,
          temperature_c: Number($('thAmbient')?.valueAsNumber) || 25,
          layers: null,
        });
        render();
        return afterParamEdit();
      }
      if ('delChassis' in data) {
        const idx = Number(data.delChassis);
        if (Number.isInteger(idx) && idx >= 0 && idx < chassisContacts.length) {
          chassisContacts.splice(idx, 1);
          render();
          return afterParamEdit();
        }
      }
      if ('delClamp' in data) {
        const idx = Number(data.delClamp);
        if (Number.isInteger(idx) && idx >= 0 && idx < edgeClamps.length) {
          edgeClamps.splice(idx, 1);
          render();
          return afterParamEdit();
        }
      }
      if (ref) return showDevice(ref);
      if (data.face) face = Number(data.face) ? bottomIdx() : 0;
      else if (data.show) {
        filter=data.show;
        if (filter==='pending') {
          const first=missingSources()[0] || devices.find(pendingPower);
          if (first) return showDevice(first.ref);
        }
      }
      else if (data.table) table=data.table;
      else if (data.trial) {
        if (data.trial==='estimate') {
          const dev=get(selected), source=defaults.find(x=>x.ref===selected) || catalog.find(x=>x.ref===selected);
          if (!dev || dev.assigned || !(dev.estimated_w>0)) return;
          dev.spec.dissipation_w=dev.estimated_w;
          delete dev.spec.output_current_a;
          delete dev.spec.operating_current_a;
          dev.assigned=dev.enabled=dev.preset=true;
          dev.power_source=source.power_source;
          dev.power_basis=source.power_basis;
          dev.power_confidence=source.power_confidence;
        } else if (data.trial==='air') {
          switchCooling();
          afterParamEdit();
          if (solveTimer) render();
          return;
        } else if (data.trial.startsWith('sink')) {
          return editSink(data.trial);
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
      if (!here() || !result || resultStale || busy || !enabled().length) return;
      const eligible=enabled().filter(d=>!d.spec.pad_heat_only);
      if (!eligible.length) return;
      const activeRefs=new Set(eligible.map(d=>d.ref));
      const other=(state.devicePowers||[]).filter(d=>!activeRefs.has(d.refdes));
      const nextDevicePowers=other.concat(eligible.map(d=>{
        const s=d.spec;
        const previous=(state.devicePowers || []).find(row=>row.refdes===s.refdes);
        const out={refdes:s.refdes,dissipation_w:String(s.dissipation_w),
          power_source:d.power_source,power_basis:d.power_basis,power_confidence:d.power_confidence,
          confirmed:!!d.assigned,_autoEstimatedPower:!d.assigned,_thermalTrial:true,note:previous?.note||''};
        if (!d.assigned) out.estimated_dissipation_w=s.dissipation_w;
        if (!s.use_package_model) return out;
        if (s.theta_jb_c_per_w && s.theta_jc_c_per_w) out.thermal_source='user';
        if (s.package_family) out.package_family=s.package_family;
        if (s.layer) out.layer=s.layer;
        if (s.footprint_size_mm) out.footprint_size_mm=s.footprint_size_mm;
        if (s.thermal_model_source?.trim()) {
          const basisStr = s.thermal_model_source.trim();
          out.thermal_model_source = basisStr;
          out.thermal_basis = basisStr;
          out.thermal_source = 'user';
        }
        for (const k of ['theta_ja_c_per_w','theta_jb_c_per_w','theta_jc_c_per_w','theta_jc_bottom_c_per_w',
            'psi_jt_c_per_w','psi_jb_c_per_w','heatsink_rth_c_per_w',
            'heatsink_fin_density_per_cm','heatsink_conductivity_w_per_mk','heatsink_fin_height_mm','tj_max_c']) {
          if (s[k]!=null && Number.isFinite(Number(s[k])) && Number(s[k])>0) out[k]=Number(s[k]);
        }
        if (s.interconnect_mode === 'auto' || s.interconnect_mode === 'legacy_2r') {
          out.interconnect_mode = s.interconnect_mode;
        }
        const ic = cleanInterconnect(s.interconnect);
        if (ic) out.interconnect = ic;
        if (Number(s.heatsink_rth_c_per_w) > 0 && typeof s.heatsink_rth_manual === 'boolean') {
          out.heatsink_rth_manual = s.heatsink_rth_manual;
        }
        return out;
      }));
      const intentPatch = {
        devicePowers: nextDevicePowers,
        intentDirty: true,
        paramsEditedSinceSolve: true,
      };
      const amb = $('thAmbient')?.valueAsNumber;
      if (Number.isFinite(amb)) {
        if (state.intentData && typeof state.intentData === 'object') {
          intentPatch.intentData = Object.assign({}, state.intentData, { ambient_temp_c: amb });
        }
        AppStore.patchIntent(intentPatch);
        syncAmbientToPhysics();
      } else {
        AppStore.patchIntent(intentPatch);
      }
      if (typeof syncPhysicsParamStaleTag === 'function') syncPhysicsParamStaleTag();
      updateIntentToggleLabel(); renderDevicePowerEditor();
      close();
      if (!state.intentOpen) $('btnIntentToggle').click();
    }
    function init() {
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
        else if (result && !resultStale && !busy && !state.boardDirty) baseline = captureBaseline(result);
        render();
      };
      if ($('thCompareAir')) $('thCompareAir').onclick=()=>{
        if (!here() || !result || resultStale || busy) return;
        if (!baseline) baseline=captureBaseline(result);
        switchCooling();
        void solve();
      };
      if ($('thUseSuggested')) $('thUseSuggested').onclick=()=>{
        if (!here()) return;
        const all=availableJouleRails().map(r=>ensureRailState(r.net));
        const activeRails=all.filter(r=>r.enabled);
        const targets=activeRails.length ? activeRails : all;
        let updated=false;
        for (const r of targets) {
          const suggested=railInfoFor(r.net)?.suggested_current_a;
          if (suggested>0 && Number(r.current)!==suggested) {
            currentByNet.set(r.net,{value:String(suggested),estimated:true});
            updated=true;
          }
        }
        if (updated) afterParamEdit();
      };
      $('thReset').onclick=reset;
      if ($('th3dToggle')) {
        $('th3dToggle').onclick = () => {
          const bar = $('th3dBar');
          const btn = $('th3dToggle');
          if (!bar || !btn) return;
          const open = bar.hidden;
          bar.hidden = !open;
          btn.setAttribute('aria-expanded', String(open));
          btn.textContent = open ? '3D 导热 ▴' : '3D 导热 ▾';
          redrawThermalLayout();
        };
      }
      if ($('thExportPng')) $('thExportPng').onclick=()=>exportThermalHeatmapPng();
      if ($('thExportReport') && $('thReportExportMenu') && typeof PhysicsExport !== 'undefined' && PhysicsExport?.bindReportExportMenu) {
        PhysicsExport.bindReportExportMenu({
          triggerBtn: $('thExportReport'),
          menuEl: $('thReportExportMenu'),
          onExportHtml: () => exportThermalHtmlReport('html'),
          onPrintPdf: () => exportThermalHtmlReport('print'),
        });
      }
      if ($('thExportTable')) $('thExportTable').onclick=()=>exportThermalTableOrChart('primary');
      if ($('thExportDeratingSvg')) $('thExportDeratingSvg').onclick=()=>exportThermalTableOrChart('svg');
      const redrawThermalLayout = () => {
        if (typeof requestAnimationFrame === 'function') {
          requestAnimationFrame(() => view?.update?.(scene, activeCanvasResult(), face, devices, selected));
        } else {
          view?.update?.(scene, activeCanvasResult(), face, devices, selected);
        }
      };
      if ($('thScrubRange')) {
        const scrubRange = /** @type {HTMLInputElement} */ ($('thScrubRange'));
        scrubRange.addEventListener('input', ev => {
          if (scrubPlayTimer !== null) stopScrubPlay({ settle: false });
          const snaps = result?.mode === 'transient' && Array.isArray(result.transient?.snapshots)
            ? result.transient.snapshots
            : [];
          if (!snaps.length) return;
          const rawIdx = Number(/** @type {HTMLInputElement} */ (ev.target).value) || 0;
          const clampedIdx = Math.max(0, Math.min(snaps.length - 1, Math.round(rawIdx)));
          transientSnapIdx = clampedIdx;
          scrubPendingIdx = clampedIdx;
          scrubActive = true;
          syncScrubberUI();
          scheduleScrubSettle();
          if (typeof requestAnimationFrame === 'function') {
            if (!scrubRafId) {
              scrubRafId = requestAnimationFrame(() => {
                scrubRafId = 0;
                const idx = scrubPendingIdx;
                scrubPendingIdx = null;
                if (idx == null || !scrubActive) return;
                setScrubIndex(idx, { scrubbing: true });
              });
            }
          } else {
            scrubPendingIdx = null;
            setScrubIndex(clampedIdx, { scrubbing: true });
          }
        });
        const finishScrub = () => {
          if (scrubActive || scrubRafId || scrubSettleTimer !== null) {
            settleScrub(Number(scrubRange.value) || 0);
          }
        };
        scrubRange.addEventListener('pointerup', finishScrub);
        scrubRange.addEventListener('mouseup', finishScrub);
        scrubRange.addEventListener('touchend', finishScrub);
      }
      if ($('thScrubPlay')) {
        $('thScrubPlay').onclick = () => {
          const snaps = result?.mode === 'transient' && Array.isArray(result.transient?.snapshots)
            ? result.transient.snapshots
            : [];
          if (snaps.length <= 1) return;
          if (scrubPlayTimer !== null) {
            stopScrubPlay();
            return;
          }
          cancelPendingScrub();
          scrubActive = false;
          const btn = $('thScrubPlay');
          if (btn) {
            btn.setAttribute('aria-pressed', 'true');
            btn.textContent = '⏸ 暂停';
          }
          scrubPlayTimer = setInterval(() => {
            const list = result?.mode === 'transient' && Array.isArray(result.transient?.snapshots)
              ? result.transient.snapshots
              : [];
            if (list.length <= 1) { stopScrubPlay(); return; }
            setScrubIndex((transientSnapIdx + 1) % list.length, { scrubbing: false });
          }, 450);
        };
      }
      $('thTable')?.addEventListener('click', ev => {
        const target = ev.target instanceof Element ? ev.target : null;
        const svg = target ? /** @type {SVGElement | null} */ (target.closest('.th-transient-svg')) : null;
        if (!svg) return;
        const snaps = result?.mode === 'transient' && Array.isArray(result.transient?.snapshots)
          ? result.transient.snapshots
          : [];
        if (!snaps.length) return;
        const rect = svg.getBoundingClientRect();
        if (!(rect.width > 0)) return;
        const tMin = Number(svg.dataset.tMin), tMax = Number(svg.dataset.tMax);
        const plotL = Number(svg.dataset.plotLeft) || 46, plotW = Number(svg.dataset.plotWidth) || 578;
        const viewX = ((ev.clientX - rect.left) / rect.width) * 640;
        const frac = Math.max(0, Math.min(1, (viewX - plotL) / plotW));
        const targetT = tMin + frac * (tMax - tMin);
        let bestIdx = 0, bestDiff = Infinity;
        snaps.forEach((s, i) => {
          const diff = Math.abs(Number(s.time_s) - targetT);
          if (diff < bestDiff) { bestDiff = diff; bestIdx = i; }
        });
        stopScrubPlay({ settle: false });
        setScrubIndex(bestIdx, { scrubbing: false });
      });
      $('thTable')?.addEventListener('keydown', ev => {
        const target = ev.target instanceof Element ? ev.target : null;
        const svg = target ? /** @type {SVGElement | null} */ (target.closest('.th-transient-svg')) : null;
        if (!svg) return;
        const snaps = result?.mode === 'transient' && Array.isArray(result.transient?.snapshots)
          ? result.transient.snapshots
          : [];
        if (!snaps.length) return;
        const cur = transientSnapIdx >= 0 && transientSnapIdx < snaps.length ? transientSnapIdx : snaps.length - 1;
        const pageStep = Math.max(1, Math.round(snaps.length / 4));
        let next = null;
        if (ev.key === 'ArrowLeft') next = cur - 1;
        else if (ev.key === 'ArrowRight') next = cur + 1;
        else if (ev.key === 'Home') next = 0;
        else if (ev.key === 'End') next = snaps.length - 1;
        else if (ev.key === 'PageUp') next = cur + pageStep;
        else if (ev.key === 'PageDown') next = cur - pageStep;
        if (next === null) return;
        ev.preventDefault();
        stopScrubPlay();
        setScrubIndex(next);
      });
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
      $('thDevice').addEventListener('input',ev=>{
        const field=/** @type {HTMLInputElement} */ (ev.target);
        if (sinkDraft && field.dataset.sinkParam) sinkDraft[field.dataset.sinkParam]=field.value;
      });
      root().addEventListener('click',click);
      for (const id of ['thList','thTable','thDevice','thMetrics']) bindHoverTemp($(id));
      $('thTable').onkeydown=ev=>{
        if (ev.target instanceof HTMLTableRowElement && ['Enter',' '].includes(ev.key)) { ev.preventDefault(); ev.target.click(); }
      };
      $('btnIntentToggle').addEventListener('click',()=>{ if (active()) close(); },true);
      $('thAmbient')?.addEventListener('input',()=>{
        if (active() && typeof renderConditionsChip==='function') renderConditionsChip();
      });
      $('inputVoltage')?.addEventListener('change',()=>{
        if (active() && scene && thInput('thJoule').checked) afterParamEdit();
      });
      $('phyAdvAmbientTempC')?.addEventListener('change', () => {
        if (!scene || localAmbient) return;
        const nextAmb = resolveDefaultAmbientC();
        if ($('thAmbient') && $('thAmbient').valueAsNumber !== nextAmb) {
          $('thAmbient').value = String(nextAmb);
          syncAutoHeatsinkRth();
          if (active()) afterParamEdit();
          else if (result) resultStale = true;
        }
      });
      if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
        window.addEventListener('pagehide', () => stopScrubPlay({ settle: false }));
      }
      Bus.on('context',sync);
      Bus.on('navigate',sync);
      sync();
    }
    return {init,sync};
  })();
