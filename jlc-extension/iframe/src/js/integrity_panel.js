(() => {
    const titles={zprofile:'阻抗与阶跃',crosstalk:'开关电源噪声耦合',margins:'供电电压裕量分析'};
    // The form and its mirrored table use the same units. JSON and bridge keep Ω and Hz.
    const displayFactors = new Map([
      ['resistance_ohm', 1000], ['load_line_ohm', 1000],
      ['frequency_hz', 1e-3], ['loop_bandwidth_hz', 1e-3], ['f_max_hz', 1e-6],
    ]);
    function formValue(key, value) {
      if (value == null || value === '') return '';
      return displayFactors.has(key) ? Number((Number(value) * displayFactors.get(key)).toPrecision(15)) : value;
    }
    function nativeValue(key, value) {
      return displayFactors.has(key) ? Number((Number(value) / displayFactors.get(key)).toPrecision(15)) : Number(value);
    }

    const sweepFields = new Set(['f_min_hz','f_max_hz','n_points']);
    function effectiveSweep(cfg) {
      // Match pdn_ac's defaults and inclusive frequency count. The bridge accepts
      // both native ranges and individual form bounds. Keep the wire format intact.
      if (cfg.frequency_hz!=null && (!Array.isArray(cfg.frequency_hz) || cfg.frequency_hz.length!==2)) return cfg;
      const [lo,hi] = Array.isArray(cfg.frequency_hz) ? cfg.frequency_hz :
        [cfg.f_min_hz ?? 100, cfg.f_max_hz ?? 1e9];
      if (!(lo>0 && hi>lo) || !Number.isFinite(hi/lo)) return cfg;
      const n = cfg.n_points ?? Math.ceil(Math.log10(hi/lo)*(cfg.points_per_decade ?? 200))+1;
      const normalized = {...cfg};
      for (const key of [...sweepFields,'frequency_hz','points_per_decade']) delete normalized[key];
      return {...normalized,frequency_hz:[lo,hi],n_points:n};
    }
    function solveError(err) {
      // Earlier engines label both failures INVALID_PARAM. Read only the
      // recognized details and keep other diagnostics from the engine intact.
      if (!err.error_code || ['INVALID_PARAM','SOLVER_ERROR'].includes(err.error_code)) {
        const detail=String(err.technical_detail || err.message || '');
        const grid=detail.match(/=(\d+)\s+exceeds max_grid_cells=(\d+)/i);
        if (grid) return '当前网格共 '+grid[1]+' 格，超出上限 '+grid[2]+' 格。请增大网格步长后重算。';
        if (/disconnected (?:or stale )?hot loop/i.test(detail))
          return '高频电流回路断开或电源草稿已过期。请同步 PCB，重新识别并核对开关节点及回流连接。';
      }
      return err.user_message || err.message;
    }

    const sourceFields = new Set(['topology','vin_v','vout_v','current_a','frequency_hz','rise_ns','fall_ns','phases','qrr_nc','dead_ns','loop_nh']);
    // Keep field visibility, validation and the submitted parameters in sync.
    /** @type {Array<[string, string[], Array<[string, string]>]>} */
    const fieldGroups = [
      ['电源与负载', ['zprofile','margins'], [['net','电源网络'],['source_ref','电源位号'],['load_ref','负载位号']]],
      ['负载阶跃', ['zprofile'], [['step_a','阶跃 A'],['slew_a_per_us','斜率 A/µs'],['loop_bandwidth_hz','环路带宽 kHz']]],
      ['扫频范围', ['zprofile'], [['f_min_hz','起始频率 Hz'],['f_max_hz','终止频率 MHz'],['n_points','频点数']]],
      ['电压容差', ['margins'], [['total_tolerance','总容差 mV'],['dc_tolerance','直流容差 mV'],['ac_tolerance','交流容差 mV']]],
      ['稳压与纹波', ['margins'], [['dc_accuracy_pct_or_v','稳压精度 V 或 %'],['ripple_mv','纹波峰值 mV'],['load_line_ohm','负载线 mΩ']]],
      ['散热条件', ['margins'], [['ambient_temp_c','环境温度 °C'],['h_conv_w_m2k','对流系数 W/m²K'],['emissivity','热辐射率']]],
      ['直流求解', ['zprofile','margins'], [['dx_mm','网格 mm'],['mesh_backend','直流网格']]],
      ['开关源', ['crosstalk'], [['switch_net','开关网络'],['topology','开关拓扑'],['vin_v','输入电压 V'],['vout_v','输出电压 V'],['current_a','输出电流 A'],['phases','相数']]],
      ['开关波形与回路', ['crosstalk'], [['frequency_hz','开关频率 kHz'],['rise_ns','上升沿 ns'],['fall_ns','下降沿 ns'],['qrr_nc','恢复电荷 nC'],['dead_ns','死区 ns'],['loop_nh','回路电感 nH']]],
      ['空间扫描', ['crosstalk'], [['scan_radius_mm','搜索半径 mm'],['field_height_mm','切片高度 mm']]],
      ['接收端', ['crosstalk'], [['victim_net','接收网络'],['family','接收端类型'],['high_margin_mv','高态容限 mV'],['low_margin_mv','低态容限 mV']]],
    ];
    const tabFields = {zprofile:new Set(),crosstalk:new Set(),margins:new Set()};
    for (const [,tabs,fields] of fieldGroups) {
      for (const tab of tabs) for (const [key] of fields) tabFields[tab].add(key);
    }
    function renderField([key,title]) {
      const options = {
        topology: [['buck','Buck'],['boost','Boost'],['buck_boost','Buck-Boost']],
        family: [['cmos','CMOS'],['open_drain','开漏'],['series','串联端接'],['parallel','并联端接'],['lvds','LVDS'],['analog','模拟高阻'],['undriven','无驱动']],
        mesh_backend: [['fvm_cartesian','笛卡尔'],['tri_p1','三角形']],
      }[key];
      const input = options || /net|ref/.test(key)
        ? '<select name="'+key+'">'+(options ? '<option value="">使用配置</option>'+options.map(([v,t])=>'<option value="'+v+'">'+t+'</option>').join('') : '')+'</select>'
        : '<input placeholder="使用配置" name="'+key+'" '+(/accuracy|ripple/.test(key)?'':'type="number" min="'+(key==='ambient_temp_c'?'-273.15':'0')+'" step="any"')+'>';
      return '<label data-pi-field="'+key+'"><span class="ep-field-head">'+title+'<span data-pi-prov></span></span>'+input+'</label>';
    }
    /** @type {HTMLDialogElement & {_fill(): void, _defaults(): void, _resetView(): void, _lookup(refresh?: boolean): Promise<void>, _renderAutoBanner(): void}} */
    let dialog;
    let token, serial=0, last, active, lastCalc=null;
    const results = new Map();
    /** @type {AbortController | null} */
    let requestController=null;
    /** @type {Promise<void> | null} */
    let pendingLookup=null;
    function supersede() {
      serial++;
      requestController?.abort();
      requestController=null;
      return serial;
    }
    function forgetLookup() {
      lookupId++;
      pendingLookup=null;
    }
    let draftIntent = { regulators: [], loads: [], series_links: [], models: {} };
    function normalizeSeriesLink(sl) {
      if (!sl || typeof sl !== 'object') return { refdes: '', input_net: '', output_net: '', resistance_ohm: 0.05 };
      const out = Object.assign({}, sl);
      const inputNet = out.input_net != null ? String(out.input_net) : (out.net_a != null ? String(out.net_a) : '');
      const outputNet = out.output_net != null ? String(out.output_net) : (out.net_b != null ? String(out.net_b) : '');
      out.input_net = inputNet;
      out.output_net = outputNet;
      if (out.resistance_ohm == null) {
        if (out.dcr_ohm != null && out.dcr_ohm !== '') out.resistance_ohm = Number(out.dcr_ohm);
        else if (out.r_mohm != null && out.r_mohm !== '') out.resistance_ohm = Number(out.r_mohm) * 1e-3;
      }
      delete out.net_a;
      delete out.net_b;
      delete out.dcr_ohm;
      delete out.r_mohm;
      return out;
    }
    function normalizeSeriesLinks(list) {
      return Array.isArray(list) ? list.map((sl) => normalizeSeriesLink(sl)) : [];
    }
    let draftSwitchers = [];
    let draftVictims = [];

    // Build one board index for the analysis fields and all six device tables.
    let topology, choices, lookupId = 0, boardRead, projectIntent, projectData;
    const seriesStage = s => s.feeder_kind === 'filter_switch' && s.parent_rail_net;
    const isGround = net => topology?.net_directory?.[net]?.net_class === 'ground' ||
      projectData.ground_nets?.includes(net) || /^(?:[ADPS]?GND|VSS)\d*$/i.test(net);
    const SWITCH_CONTROL_TOKEN_RE = /(?:^|[_./-])(?:BOOT\d*|SELF_BOOT\d*|NRST|RST_?N?|RESET_?N?|KEY\d*|BTN\d*|BUTTON\d*|SWDIO|SWCLK|SWO|JTAG\w*|MODE\d*|SEL\d*|CFG\d*|WAKE\w*|INT_?N?|IRQ\w*|DET|EN|ENABLE|PGOOD|PG)(?:$|[_./-])/i;
    const SWITCH_NODE_TOKEN_RE = /(?:^|[_./-])(?:V?SW|LX|PHASE|PH)\d*(?:$|[_./-])/i;
    const isSwitchingPowerNet = net => Boolean(
      net && !isGround(net) && !SWITCH_CONTROL_TOKEN_RE.test(net) && SWITCH_NODE_TOKEN_RE.test(net)
    );
    const deviceKinds = {source:'输入源',ldo:'低压差线性稳压器 (LDO)',switcher:'开关稳压器',isolated:'隔离电源'};
    const receiverFields = ['family','high_margin_mv','low_margin_mv'];
    function boardChoices() {
      const nets = new Set(), refs = new Set(), power = new Set(), sources = new Set();
      const caps = new Set(), series = new Set(), switches = new Set(), victims = new Set();
      const feeds = new Map(), loads = new Map(), pins = new Map(), stages = topology?.power_tree || [];
      const add = (set, value) => { if (value) set.add(value); };
      const link = (map, key, value) => {
        if (!key || !value) return;
        if (!map.has(key)) map.set(key, new Set());
        map.get(key).add(value);
      };
      const load = (net, ref) => {
        add(power, net);
        link(loads, net, ref);
        add(refs, ref);
      };
      const intent = projectData, analysis = intent.analysis || {};
      const parts = new Map(), rails = new Map();
      const indexPart = part => {
        const ref = part.refdes || part.ref;
        if (!ref) return;
        const data = parts.get(ref) || {};
        const nominal = readCapacitance(part);
        for (const [key,value] of Object.entries(part)) {
          if (value != null && value !== '') data[key] = value;
        }
        if (nominal) data.nominal_f = nominal;
        parts.set(ref,data);
        refs.add(ref);
      };
      for (const part of intent.devices || []) indexPart(part);
      for (const part of state.pcbScene?.components || []) indexPart(part);
      for (const edge of topology?.edges || []) {
        for (const part of edge.series_components || []) indexPart(part);
        for (const part of edge.shunt_components || []) indexPart(part);
      }
      for (const node of topology?.nodes || []) indexPart(node);
      const probe = analysis.inference?.primary_probe;
      if (Array.isArray(probe)) load(...probe);
      for (const row of draftIntent.loads) load(row.net, row.refdes);
      for (const [net, currents] of Object.entries(analysis.inference?.load_flow_a || {})) {
        for (const ref of Object.keys(currents || {})) load(net, ref);
      }
      for (const rail of [...(intent.rails || []), ...(state.rails || [])]) {
        if (!rails.has(rail.net)) rails.set(rail.net, rail);
        add(power, rail.net);
        for (const ref of rail.source_refs || []) { add(sources, ref); link(feeds, rail.net, ref); }
        for (const ref of [...(rail.load_refs || []), ...(rail.sink_refs || [])]) load(rail.net,ref);
        for (const ref of [...Object.keys(rail.sink_currents || {}), ...Object.keys(rail.sink_weights || {})]) load(rail.net,ref.split('.')[0]);
        for (const ref of rail.decoupling_cap_refs || []) add(caps, ref);
      }
      for (const [net, roles] of Object.entries(state.railRolesByNet || {})) {
        for (const r of roles) {
          add(refs, r.refdes);
          if (r.role === 'sink') load(net, r.refdes);
          if (r.role === 'source') { add(sources, r.refdes); link(feeds, net, r.refdes); }
        }
      }
      for (const s of stages) {
        for (const [ref,values] of Object.entries(s.decoupling_cap_values || {})) {
          indexPart({ref, capValues:values});
        }
        add(power, s.rail_net);
        // Topology paths can reach a load through a resistor or switch.
        // Only advertise direct probes on a net with a known pad directory.
        const terminals = topology.net_directory?.[s.rail_net]?.pins;
        const direct = terminals?.length && new Set(terminals.map(pin=>pin.split('.')[0]));
        for (const ref of s.load_refs || []) if (!direct || direct.has(ref)) load(s.rail_net, ref);
        for (const ref of s.decoupling_cap_refs || []) add(caps, ref);
        for (const ref of s.inductor_or_bead_refs || []) add(series, ref);
        if (seriesStage(s)) add(series, s.feeder_ref);
        else { add(sources, s.feeder_ref); link(feeds, s.rail_net, s.feeder_ref); }
      }
      for (const r of draftIntent.regulators) {
        add(sources, r.refdes);
        link(feeds, r.output_net, r.refdes);
        add(power, r.input_net);
        add(power, r.output_net);
      }
      for (const r of draftIntent.series_links) {
        add(series, r.refdes);
        link(feeds,r.output_net,r.refdes);
        add(power, r.input_net);
        add(power, r.output_net);
      }
      for (const r of draftSwitchers) add(switches, r.net);
      for (const r of draftVictims) add(victims, r.net);
      for (const r of analysis.switchers || []) add(switches, r.net);
      add(switches,analysis.switch_net);
      for (const n of analysis.victims || []) add(victims, n);
      for (const n of Object.keys(analysis.receivers || {})) add(victims,n);
      for (const [net, info] of Object.entries(topology?.net_directory || {})) {
        nets.add(net);
        if (info.net_class === 'power') power.add(net);
        if (isSwitchingPowerNet(net)) switches.add(net);
        else if (!power.has(net) && !isGround(net)) victims.add(net);
        for (const pin of info.pins || []) {
          const ref = pin.split('.')[0];
          add(refs, ref);
          link(pins, ref, net);
          if (/^C\d/i.test(ref)) caps.add(ref);
          if (/^(FB|L)\d/i.test(ref)) series.add(ref);
        }
      }
      for (const group of [power, switches, victims]) for (const n of group) nets.add(n);
      for (const group of [sources, caps, series]) for (const r of group) refs.add(r);
      const sort = new Intl.Collator('zh', {numeric:true}).compare;
      return {nets:[...nets].sort(sort), refs:[...refs].sort(sort), power, sources, caps, series, switches, victims, pins, loads, feeds, stages, parts, rails};
    }

    function options(all, preferred, current, empty, exclude = new Set()) {
      const first = new Set(preferred);
      const option = v => {
        const hint=all===choices.refs ? describeDevice(v,'',true) : '';
        return '<option value="' + escapeHtml(v) + '"' + (hint ? ' title="'+escapeHtml(hint)+'"' : '') +
          (v === current ? ' selected' : '') + '>' + escapeHtml(v) + '</option>';
      };
      const group = (title, items) => {
        const html = items.filter(v => v && (!exclude.has(v) || current === v)).map(option).join('');
        return html ? '<optgroup label="' + title + '">' + html + '</optgroup>' : '';
      };
      return (empty ? '<option value="">' + empty + '</option>' : '') +
        group('智能识别', [...first]) +
        group('其他', [...new Set([...all, current])].filter(v => !first.has(v)));
    }
    function connected(ref) {
      return [...(choices.pins.get(ref) || [])].filter(n => !isGround(n));
    }
    function updateFields(form) {
      const f = form.elements, c = choices;
      const net = f.net.value;
      const auto = el => el.dataset.auto === 'true';
      const rail = $('railSelect')?.value;
      const fallback = projectData.analysis?.inference?.primary_probe?.[0] || (c.power.has(rail) && rail) ||
        draftIntent.loads[0]?.net || [...c.loads.keys()][0] || [...c.power][0];
      f.net.innerHTML = options(c.nets, c.power, auto(f.net) ? '' : net || fallback, '自动选择');
      const feeds = c.feeds.get(f.net.value) || new Set();
      const source = draftIntent.regulators.find(r=>r.output_net===f.net.value)?.refdes ||
        draftIntent.series_links.find(r=>r.output_net===f.net.value)?.refdes || (feeds.size===1 && [...feeds][0]);
      f.source_ref.innerHTML = options(c.refs, feeds, auto(f.source_ref) ? '' : f.source_ref.value || source || '', '自动选择');
      const loads = [...(c.loads.get(f.net.value) || [])];
      const ref=draftIntent.loads.find(r=>r.net===f.net.value)?.refdes;
      f.load_ref.innerHTML = options(c.refs, loads, auto(f.load_ref) ? '' : f.load_ref.value || ref || loads[0], '自动选择');
      f.switch_net.innerHTML = options(c.nets, c.switches, auto(f.switch_net) ? '' : f.switch_net.value || draftSwitchers[0]?.net, '自动选择');
      f.victim_net.innerHTML = options(c.nets, c.victims, auto(f.victim_net) ? '' : f.victim_net.value || draftVictims[0]?.net, '自动扫描');
    }
    function setSelection(el, value) {
      if (el.tagName === 'SELECT' && value && !Array.from(el.options).some(o => o.value === value)) el.add(new Option(value, value));
      el.value = value;
    }
    const isExternalEntryRef = ref => /^(?:(?:USB|P|J|CN|CON|DC|PWR|BAT|BT|FPC)\d+|XT(?:30|60|90)(?:[_-]?\d+)?)$/i.test(String(ref || '').trim());
    // Shared provenance pill helper with standalone fallback (when intent_presets.js is not loaded).
    function renderProvPill(prov, fallbackSource, fallbackBasis, extraClass) {
      if (typeof EpProvenance !== 'undefined' && EpProvenance && typeof EpProvenance.pillHtml === 'function') {
        return EpProvenance.pillHtml(prov, { fallbackSource, fallbackBasis, extraClass });
      }
      const src = String((prov && typeof prov === 'object' ? prov.source : prov) || fallbackSource || '').trim().toLowerCase();
      if (!src) return '';
      const basis = String((prov && typeof prov === 'object' ? (prov.basis || prov.reason || prov.datasheet_ref) : '') || fallbackBasis || '').trim();
      const map = {
        user: ['手动', 'ep-prov-user'],
        datasheet_catalog: ['手动校验', 'ep-prov-datasheet'],
        board_attribute: ['板卡拓扑', 'ep-prov-derived'],
        schematic_divider: ['板卡拓扑', 'ep-prov-derived'],
        power_tree_derived: ['功率树', 'ep-prov-derived'],
        interface_profile: ['接口规范', 'ep-prov-derived'],
        package_template: ['封装估算', 'ep-prov-assumed'],
        heuristic_default: ['默认试算', 'ep-prov-assumed'],
      };
      const [lbl, cls] = map[src] || ['默认试算', 'ep-prov-assumed'];
      const title = ['来源：' + lbl, basis].filter(Boolean).join(' · ');
      return '<span class="ep-prov-pill ' + cls + (extraClass ? ' ' + extraClass : '') + '" title="' + escapeHtml(title) + '">' + escapeHtml(lbl) + '</span>';
    }
    function pickRowProv(row, keys) {
      if (!row || typeof row !== 'object') return null;
      const fp = row.field_provenance;
      if (fp && typeof fp === 'object') {
        for (const k of keys) if (fp[k]) return fp[k];
      }
      if (row.source) return { source: row.source, confidence: row.confidence, basis: row.basis || row.datasheet_ref || '' };
      return null;
    }
    function formatInputRangeV(range) {
      if (typeof range === 'string') {
        const parsed = parseInputRangeV(range);
        return parsed.value ? (parsed.value[0] + '~' + parsed.value[1]) : range.trim();
      }
      return Array.isArray(range) && range.length === 2 && Number.isFinite(Number(range[0])) && Number.isFinite(Number(range[1]))
        ? Number(range[0]) + '~' + Number(range[1]) : '';
    }
    function parseInputRangeV(raw) {
      const s = String(raw ?? '').trim();
      if (!s) return { empty: true, value: null };
      const m = s.match(/^([+-]?\d+(?:\.\d+)?)\s*(?:[~～,，/]|(?<=\d)\s*[-–—]\s*|\.\.)\s*([+-]?\d+(?:\.\d+)?)$/);
      if (!m) return { empty: false, value: null };
      const lo = Number(m[1]), hi = Number(m[2]);
      if (!Number.isFinite(lo) || !Number.isFinite(hi) || lo >= hi) return { empty: false, value: null };
      return { empty: false, value: [lo, hi] };
    }
    function inferRegulatorRole(ref, stage) {
      if (stage && stage.feeder_kind) {
        const mapped = {connector:'source', ldo:'ldo', buck_boost:'switcher'}[stage.feeder_kind];
        if (mapped) return mapped;
      }
      const part = choices?.parts?.get(ref) || {};
      const pKind = String(part.kind || part.part_kind || '').toLowerCase();
      if (pKind === 'connector' || isExternalEntryRef(ref)) return 'source';
      const desc = [part.model, part.part_name, part.value, part.symbol, part.category_zh, part.role_label_zh, part.description]
        .filter(Boolean).join(' ');
      if (/隔离电源|隔离型|ISOLAT|[BF]\d{4}S/i.test(desc)) return 'isolated';
      if (/LDO|线性稳压|低压差|1117|LM78\d\d|ME621[12]|XC6206|XC6210|AP2112|RT9013|LP5907|SGM20(?:19|36)|TLV757|HE9073|BL9198/i.test(desc)) return 'ldo';
      if (pKind === 'power_converter' || /BUCK|BOOST|DC[-/ ]?DC|开关稳压|降压|升压|TPS54|TPS56|TPS61|TPS62|TPS82|MP1584|MP2307|MP8759|SY8|MT3608|LM2596|XL4015|ETA3410|JW5068/i.test(desc)) return 'switcher';
      return 'source';
    }
    function pickDevice(type, row) {
      const s = choices.stages.find(s => s.feeder_ref === row.refdes);
      const nets = connected(row.refdes);
      if (type === 'load') {
        const rails = [...choices.loads].filter(([,refs]) => refs.has(row.refdes)).map(([net]) => net);
        const valid = rails.length ? rails : nets;
        if (!valid.includes(row.net)) row.net = valid.find(n => choices.power.has(n)) || valid[0] || '';
        return;
      }
      row.output_net = s?.rail_net || nets[1] || nets[0] || '';
      row.input_net = s?.parent_rail_net || nets.find(n => n !== row.output_net) || '';
      if (type === 'reg') {
        row.kind = inferRegulatorRole(row.refdes, s);
        if (row.kind === 'source') row.input_net = '';
        if (s?.nominal_voltage_v != null) row.voltage_v = s.nominal_voltage_v;
      }
    }

    // Rebuild only untouched suggestions on a topology refresh. Keep these flags out of the intent.
    const generated = new WeakSet(), estimates = new WeakSet(), unresolved = new WeakSet(), omitted = new Set();
    const capMetaMap = new WeakMap();
    const fieldProvState = new Map();
    const identity = (type,row) => JSON.stringify([type,row.refdes,row.net || row.output_net]);
    const finite = v => v != null && v !== '' && !Array.isArray(v) && Number.isFinite(Number(v)) ? Number(v) : undefined;
    const valueOf = el => finite($(el)?.value);
    // Keep small currents nonzero and avoid exposing binary arithmetic tails.
    function roundedAmps(value, digits=6) {
      if (!Number.isFinite(value) || value<0) return undefined;
      return finite(value.toPrecision(digits)) ?? value;
    }
    function distributeCurrent(rows, total, weight, equalFallback=false) {
      if (!rows.length || !Number.isFinite(total) || total<0) return;
      const weights=rows.map(r=>Math.max(0,finite(weight(r)) ?? 0));
      const peak=weights.reduce((a,b)=>Math.max(a,b),0);
      if (!peak && !equalFallback) {
        for (const row of rows) row.current_a=0;
        return;
      }
      const ratios=weights.map(w=>peak ? w/peak : 1);
      let sum=ratios.reduce((a,b)=>a+b,0);
      // Assign the rounding residual to the largest load, never a tiny one.
      const balance=ratios.lastIndexOf(1);
      let left=total;
      rows.forEach((row,i)=>{
        if (i===balance) return;
        row.current_a=Math.min(left,roundedAmps(left*(ratios[i]/sum)));
        left=roundedAmps(left-row.current_a,15);
        sum-=ratios[i];
      });
      rows[balance].current_a=roundedAmps(left,15);
    }
    const currentRail = net => net && net===$('railSelect')?.value;
    function railVoltage(net) {
      if (!net) return;
      const volts = draftIntent.regulators.find(r=>r.output_net===net)?.voltage_v ||
        choices.rails.get(net)?.nominal_voltage_v || choices.stages.find(s=>s.rail_net===net)?.nominal_voltage_v;
      if (volts) return Number(volts);
      const m = net.match(/^([+-]?\d+(?:\.\d+)?)V(\d*)$/i);
      if (m) return Number(m[1]+(m[2] ? '.'+m[2] : ''));
      if (currentRail(net)) return valueOf('inputVoltage');
    }
    function knownCurrent(net,ref) {
      const role = state.railRolesByNet?.[net]?.find(r=>r.refdes===ref && r.role==='sink');
      return finite(role?.current_a) ?? finite(choices.rails.get(net)?.sink_currents?.[ref]) ??
        roundedAmps(finite(projectData.analysis?.inference?.load_flow_a?.[net]?.[ref]));
    }
    function readCapacitance(part) {
      if (!part) return;
      for (const value of [part.nominal_f,part.capacitance_f,part.capacitance_nf*1e-9,part.c_nf*1e-9,part.c_uf*1e-6]) {
        if (Number.isFinite(Number(value)) && value>0) return Number(value);
      }
      const attrs=part.attributes || {};
      const scales={p:1e-12,n:1e-9,u:1e-6,m:1e-3};
      for (const raw of [part.value,part.value_text,attrs.Capacitance,attrs.容值,attrs.Value,
                         ...(part.capValues || []),part.description,part.model]) {
        if (!raw) continue;
        const text=String(raw).toLowerCase().replace(/[µμ]/g,'u');
        const m=text.match(/(?:^|[^a-z0-9.])(\d*\.?\d+)\s*([pnum])(\d+)?f?(?![a-z0-9])/);
        if (!m) continue;
        const value=Number(m[1]+(m[3] ? '.'+m[3] : ''))*scales[m[2]];
        if (Number.isFinite(value) && value>0) return Number(value.toPrecision(12));
      }
    }
    function importTopologyTree(d, c, add) {
      const ground = net => c.rails.get(net)?.return_gnd_net || projectData.ground_nets?.[0] || 'GND';
      const driven = new Set([...d.regulators,...d.series_links].map(r=>r.output_net));
      const converters = new Set();
      const inductorOutputs = new Set();
      for (const s of c.stages) {
        const ref = s.feeder_ref, net = s.rail_net, parent = s.parent_rail_net;
        if (!ref || !net) continue;
        if (parent) converters.add(parent+'\n'+ref);
        if (s.feeder_kind==='buck_boost') {
          for (const coil of s.inductor_or_bead_refs || []) inductorOutputs.add(coil);
        }
        if (driven.has(net) || c.switches.has(net)) continue;
        if (seriesStage(s)) {
          if (c.switches.has(parent)) continue;
          const partInfo = c.parts.get(ref);
          const row = {refdes:ref,input_net:parent,output_net:net,confirmed:false};
          const resistance = finite(s.resistance_ohm) ?? finite(partInfo?.resistance_ohm);
          if (resistance!=null) row.resistance_ohm=resistance;
          if (s.field_provenance || partInfo?.field_provenance) {
            row.field_provenance = s.field_provenance || partInfo.field_provenance;
          }
          add(d.series_links,'sl',row);
          driven.add(net);
          continue;
        }
        const voltage = railVoltage(net);
        const kind = s.feeder_kind === 'filter_switch'
          ? inferRegulatorRole(ref, null)
          : {connector:'source',ldo:'ldo',buck_boost:'switcher',buck:'switcher',boost:'switcher',isolated:'isolated'}[s.feeder_kind] || inferRegulatorRole(ref, s);
        if (!kind) continue;
        const partInfo = c.parts.get(ref) || {};
        const row = {refdes:ref,kind,output_net:net,voltage_v:voltage,output_ground_net:ground(net),confirmed:false};
        for (const rk of ['efficiency_pct','dropout_v','input_range_v','quiescent_current_a','dc_accuracy_pct_or_v','loop_bandwidth_hz','iout_max_a','field_provenance']) {
          const val = s[rk] ?? partInfo[rk];
          if (val != null && val !== '') row[rk] = val;
        }
        if (!voltage || (kind!=='source' && !parent)) unresolved.add(row);
        if (kind!=='source') {
          row.input_net=parent || '';
          if (parent) {
            row.input_ground_net=ground(parent);
            if (row.input_ground_net!==row.output_ground_net) row.kind='isolated';
          }
        } else {
          row.input_net='';
        }
        if (kind==='switcher') {
          const terminal = s.inductor_or_bead_refs?.find(r=>c.pins.get(r)?.has(net));
          if (terminal && !c.pins.get(ref)?.has(net)) row.phases=[{refdes:terminal}];
        }
        add(d.regulators,'reg',row);
        driven.add(net);
      }
      // A rail role alone identifies a source only when there is a unique driver.
      for (const [net,refs] of c.feeds) {
        if (driven.has(net) || c.switches.has(net) || refs.size!==1) continue;
        const ref = [...refs][0];
        if (c.series.has(ref) || c.stages.some(s=>s.rail_net===net && s.feeder_ref)) continue;
        const inferredKind = inferRegulatorRole(ref, null);
        const candIn = inferredKind !== 'source'
          ? connected(ref).filter(n => n !== net && c.power.has(n) && !c.switches.has(n))
          : [];
        const inputNet = inferredKind === 'source' ? '' : (candIn.length === 1 ? candIn[0] : '');
        const row={refdes:ref,kind:inferredKind,input_net:inputNet,output_net:net,voltage_v:railVoltage(net),
          output_ground_net:ground(net),confirmed:false};
        if (inputNet) row.input_ground_net=ground(inputNet);
        if (!row.voltage_v || (inferredKind !== 'source' && !inputNet)) unresolved.add(row);
        add(d.regulators,'reg',row);
        driven.add(net);
      }
      for (const ref of c.series) {
        if (inductorOutputs.has(ref) || d.series_links.some(r=>r.refdes===ref)) continue;
        const nets = connected(ref);
        if (nets.length!==2 || !nets.every(n=>c.power.has(n) && !c.switches.has(n))) continue;
        const input_net=nets.find(n=>driven.has(n)), output_net=nets.find(n=>!driven.has(n));
        if (!input_net || !output_net) continue;
        add(d.series_links,'sl',{refdes:ref,input_net,output_net,confirmed:false});
        driven.add(output_net);
      }
      for (const r of [...d.regulators,...d.series_links]) if (r.input_net) converters.add(r.input_net+'\n'+r.refdes);
      for (const [net,refs] of c.loads) {
        const rail=c.rails.get(net);
        const pinsByRef=new Map();
        for (const [key,amps] of Object.entries(rail?.sink_currents || {})) {
          const [ref,pin]=key.split('.');
          if (!pin || finite(amps)==null) continue;
          if (!pinsByRef.has(ref)) pinsByRef.set(ref,[]);
          pinsByRef.get(ref).push({pins:[pin],current_a:Number(amps)});
        }
        const unknown=[];
        let assigned=0;
        for (const refdes of refs) {
          const existing=d.loads.find(l=>l.net===net && l.refdes===refdes);
          if (existing) { assigned+=Number(existing.current_a || 0); continue; }
          const groups=pinsByRef.get(refdes);
          const amps=groups ? roundedAmps(groups.reduce((a,g)=>a+g.current_a,0),15) : knownCurrent(net,refdes);
          if (!rail?.confirmed && !groups && c.pins.has(refdes) && !c.pins.get(refdes).has(net)) continue;
          if (converters.has(net+'\n'+refdes) || c.feeds.get(net)?.has(refdes) || c.caps.has(refdes) ||
              c.series.has(refdes) || isGround(net) || c.switches.has(net)) continue;
          if (amps==null && (rail?.optional_load_refs?.includes(refdes) ||
              c.parts.get(refdes)?.kind==='connector' || /^(?:R|TP|D|F|J|P)\d/i.test(refdes)) &&
              !rail?.confirmed && !rail?.load_refs?.includes(refdes)) continue;
          const row={refdes,net,ground_net:ground(net),confirmed:false};
          if (groups) row.pin_groups=groups;
          if (omitted.has(identity('load',row))) continue;
          if (amps!=null) { row.current_a=amps; assigned+=amps; }
          else unknown.push(row);
          add(d.loads,'load',row);
        }
        // A board-level current is a total. Do not assign the full amount to each sink.
        const budget=(currentRail(net) ? valueOf('inputCurrent') : undefined) ?? finite(rail?.max_current_a);
        const weight = row => finite(rail?.sink_weights?.[row.refdes]) ?? 1;
        const share=budget!=null ? Math.max(0,budget-assigned) : profiles.general.current;
        distributeCurrent(unknown,share,weight);
        for (const row of unknown) {
          if (budget==null || unknown.length>1) estimates.add(row);
        }
      }
    }
    function importDevices(form) {
      const d = draftIntent, f = form.elements;
      for (const rows of [d.regulators,d.loads,d.series_links,draftSwitchers,draftVictims]) {
        for (let i=rows.length-1;i>=0;i--) if (generated.has(rows[i])) rows.splice(i,1);
      }
      const models = d.models.capacitors ||= {};
      for (const [ref,model] of Object.entries(models)) if (generated.has(model)) delete models[ref];
      choices = boardChoices();
      const c = choices, analysis = projectData.analysis || {};
      const add = (rows,type,row) => {
        if (omitted.has(identity(type,row))) return;
        generated.add(row);
        rows.push(row);
      };
      // The engine has already followed converter paths and reflected branch currents.
      // Keep unrelated topology suggestions available in pickers, not as extra DC loads.
      const hasTree = analysis.inference?.method === 'auto_power_v1' &&
        projectData.regulators?.length && projectData.loads?.length;
      if (!hasTree) importTopologyTree(d, c, add);
      const decaps = new Set([...c.rails.values(),...c.stages].flatMap(r=>r.decoupling_cap_refs || []));
      for (const ref of c.caps) {
        const nets=[...(c.pins.get(ref) || [])];
        if (!decaps.has(ref) && !(nets.some(isGround) && nets.some(n=>c.power.has(n)))) continue;
        if (omitted.has('cap:'+ref)) continue;
        const part=c.parts.get(ref), nominal=readCapacitance(part);
        if (Object.hasOwn(models,ref)) {
          const existing=models[ref];
          if (existing && typeof existing==='object' && !readCapacitance(existing) && nominal) {
            existing.nominal_f=nominal;
            unresolved.delete(existing);
          }
          continue;
        }
        // Keep unresolved parts visible, without overriding the engine's board model.
        const model=nominal ? {nominal_f:nominal} : {};
        if (!nominal) unresolved.add(model);
        for (const key of ['esr_ohm','esl_h','rated_v','dielectric']) if (part?.[key]!=null) model[key]=part[key];
        if (part?.field_provenance) capMetaMap.set(model, part.field_provenance);
        generated.add(model);
        models[ref]=model;
      }
      const routed=state.pcbScene?.traces && new Set([...state.pcbScene.traces,...(state.pcbScene.pours || [])].map(t=>t.net));
      if (f.switch_net.dataset.auto!=='true') for (const net of c.switches) {
        const existing=draftSwitchers.find(r=>r.net===net);
        if (!existing && routed && !routed.has(net)) continue;
        const stage=c.stages.find(s=>['buck_boost','buck','boost','switcher'].includes(s.feeder_kind) &&
          (c.pins.get(s.feeder_ref)?.has(net) || s.inductor_or_bead_refs?.some(r=>c.pins.get(r)?.has(net))));
        const vin=railVoltage(stage?.parent_rail_net), vout=railVoltage(stage?.rail_net);
        const row=existing || {net};
        if (net===analysis.switch_net) {
          for (const key of sourceFields) if (analysis[key]!=null) row[key] ??= analysis[key];
        }
        if (stage) {
          for (const sk of ['frequency_hz','rise_ns','fall_ns','inductance_h','qrr_nc','dead_ns','loop_nh','field_provenance']) {
            if (stage[sk] != null && row[sk] == null) row[sk] = stage[sk];
          }
          if (stage.topology && !row.topology) row.topology = stage.topology;
        }
        if (vin>0) row.vin_v ??= vin;
        if (vout>0) row.vout_v ??= vout;
        if (vin && vout) row.topology ??= vin<vout ? 'boost' : 'buck';
        if (stage) {
          const amps=d.loads.filter(r=>r.net===stage.rail_net).reduce((n,r)=>n+r.current_a,0);
          if (amps>0) row.current_a ??= amps;
        }
        if (!existing) add(draftSwitchers,'sw',row);
      }
      if (f.victim_net.dataset.auto!=='true' && !analysis.victims?.length) {
        for (const [net,rcv] of Object.entries(analysis.receivers || {})) {
          if (!draftVictims.some(r=>r.net===net)) add(draftVictims,'vic',{...rcv,net});
        }
        const vcands = Array.isArray(analysis.victim_candidates)
          ? analysis.victim_candidates
          : (Array.isArray(projectData.victim_candidates) ? projectData.victim_candidates : []);
        for (const vc of vcands) {
          if (!vc || !vc.net || draftVictims.some(r=>r.net===vc.net)) continue;
          const row = {
            net: vc.net,
            family: vc.family || '',
            vdd_v: vc.vdd_v,
            high_margin_mv: vc.high_margin_mv,
            low_margin_mv: vc.low_margin_mv,
            source: vc.source,
            confidence: vc.confidence,
            basis: vc.basis,
          };
          add(draftVictims, 'vic', row);
        }
      }
      for (const [input,rows] of [[f.switch_net,draftSwitchers],[f.victim_net,draftVictims]]) {
        const i=rows.findIndex(r=>r.net===input.value);
        if (input.dataset.edited && i>0) rows.unshift(...rows.splice(i,1));
      }
      choices=boardChoices();
    }

    function tableIntent(form) {
      /** @type {{capacitors?: Record<string, object>}} */
      const models={...draftIntent.models};
      if (models.capacitors) {
        models.capacitors=Object.fromEntries(Object.entries(models.capacitors).filter(([,m])=>!unresolved.has(m)));
      }
      const regulators=draftIntent.regulators.filter(r=>!unresolved.has(r));
      // Margins also need the transient. Keep it on the selected load so a preset
      // cannot impose one load's step on every rail in the power tree.
      const f=form.elements, step_a=Number(f.step_a.value), slew_a_per_us=Number(f.slew_a_per_us.value);
      const loads=draftIntent.loads.map(r=>{
        if (r.net!==f.net.value || r.refdes!==f.load_ref.value || !step_a || !(slew_a_per_us>0)) return r;
        if (r.load_step && !previousCurrent.has(r) && !f.step_a.dataset.edited && !f.slew_a_per_us.dataset.edited) return r;
        return {...r,load_step:{step_a,slew_a_per_us}};
      });
      return {...draftIntent,regulators,loads,models,series_links:normalizeSeriesLinks(draftIntent.series_links)};
    }

    function parseAdvancedJson(form) {
      const raw = (form.elements.advanced && form.elements.advanced.value) || '{}';
      const parsed = JSON.parse(raw);
      if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') {
        throw Error('分析参数需要 JSON 对象。');
      }
      return parsed;
    }

    function syncFormFromConfig(form, a = {}) {
      if (Array.isArray(a.frequency_hz) && a.frequency_hz.length === 2) {
        const [lo, hi] = a.frequency_hz;
        a = { ...a, f_min_hz: lo, f_max_hz: hi };
        if (a.n_points == null && a.points_per_decade != null && lo > 0 && hi > lo) {
          a.n_points = Math.ceil(Math.log10(hi / lo) * a.points_per_decade) + 1;
        }
      }
      for (const key of ['f_min_hz','f_max_hz','n_points','dx_mm','mesh_backend','scan_radius_mm','field_height_mm']) {
        if (a[key]!=null && !form.elements[key].dataset.edited) {
          setSelection(form.elements[key],String(formValue(key,a[key])));
        }
      }
      draftSwitchers = Array.isArray(a.switchers) ? JSON.parse(JSON.stringify(a.switchers)) : [];
      draftVictims = (a.victims || []).map(net=>({...a.receivers?.[net],net}));
    }

    function writeDraft(form) {
      let cfg;
      try { cfg=parseAdvancedJson(form); } catch (_) { return; }
      cfg.intent={...cfg.intent,...tableIntent(form)};
      cfg.switchers=draftSwitchers;
      if (!draftVictims.length) delete cfg.victims;
      else {
        cfg.victims=draftVictims.map(v=>v.net).filter(Boolean);
        cfg.receivers ||= {};
        for (const v of draftVictims) {
          if (!v.net) continue;
          const rec={...cfg.receivers[v.net]};
          for (const key of receiverFields) {
            if (v[key]==null || v[key]==='') delete rec[key];
            else rec[key]=v[key];
          }
          cfg.receivers[v.net]=rec;
        }
      }
      form.elements.advanced.value=JSON.stringify(cfg,null,2);
    }

    function describeDevice(ref,role,brief=false) {
      if (!ref) return '';
      const part=choices.parts.get(ref) || {};
      const category=part.category_zh || part.role_label_zh || ({
        connector:'连接器',power_converter:'电源转换器',power_switch:'电源开关',mcu_soc:'微控制器 / SoC',
        transceiver_ic:'收发器',capacitor:'电容',inductor_bead:'电感 / 磁珠',fuse:'保险丝'
      })[part.kind || part.part_kind] || (/^LED\d/i.test(ref) ? '发光二极管' : '');
      const model=part.model || part.part_name || part.value || part.symbol ||
        draftIntent.models.capacitors?.[ref]?.part || part.supplier_part;
      const fields=brief ? [ref,model || category || role] : [
        ref,category,role,model,part.value,part.manufacturer,part.package || part.footprint_name ||
        part.footprint || part.package_family,part.supplier_part,part.description
      ];
      return [...new Set(fields.filter(v=>typeof v==='string' && v.trim()))].join(' · ');
    }
    function networkDevices(net) {
      const pins=topology?.net_directory?.[net]?.pins || [];
      const refs=[...new Set(pins.map(p=>p.split('.')[0]))];
      return [net,...refs.slice(0,4).map(r=>describeDevice(r,'',true)),refs.length>4?'…':''].filter(Boolean).join('　');
    }
    function showSharedInfo(form) {
      const f=form.elements, ref=f.source_ref.value, load=f.load_ref.value;
      const reg=draftIntent.regulators.find(r=>r.refdes===ref && r.output_net===f.net.value);
      const role=deviceKinds[reg?.kind] || (choices.series.has(ref)?'串联器件':'供电端');
      f.source_ref.title=describeDevice(ref,role);
      f.load_ref.title=describeDevice(load,'负载');
      f.switch_net.title=networkDevices(f.switch_net.value);
      f.victim_net.title=networkDevices(f.victim_net.value);
      f.topology.title=f.switch_net.title;
      f.family.title=f.victim_net.title;
      const volts=railVoltage(f.net.value);
      const info=[
        ['电源', [f.net.value,volts && volts+' V'].filter(Boolean).join(' · '),f.net.value],
        ['供电端',describeDevice(ref,role,true),f.source_ref.title],
        ['负载',describeDevice(load,'负载',true),f.load_ref.title],
        ['环境',f.ambient_temp_c.value && f.ambient_temp_c.value+' °C']
      ];
      const bar=form.querySelector('[data-pi-shared]');
      bar.querySelector('[data-pi-overview]').innerHTML=info.filter(([,v])=>v).map(([key,v,detail])=>
        '<span title="'+escapeHtml(detail || v)+'">'+key+' <b>'+escapeHtml(v)+'</b></span>').join('') ||
        '<span>等待识别电源网络与器件</span>';
      const note=form.querySelector('[data-profile-note]');
      const row=active==='crosstalk' ? draftSwitchers[0] : draftIntent.loads.find(r=>r.refdes===load && r.net===f.net.value);
      const amps=row?.current_a ?? knownCurrent(f.net.value,load);
      const trial=estimates.has(row) || previousCurrent.has(row);
      const pending=Object.values(draftIntent.models.capacitors || {}).filter(m=>unresolved.has(m)).length;
      const sources=draftIntent.regulators.filter(r=>unresolved.has(r)).length;
      note.textContent=[
        active==='crosstalk' ? f.switch_net.value : load,
        amps!=null ? (trial?'试算 ':'')+Number(Number(amps).toPrecision(8))+' A' : '',
        pending ? pending+' 个电容待核对容值' : '',
        sources ? sources+' 个电源待补参数，暂不提交' : '',
        (active!=='crosstalk' && !volts ? '容差按 3.3 V 试算。' : '')+'缺失参数按示例试算，请核对后保存。'
      ].filter(Boolean).join(' · ');
    }
    function bindDeviceInfo(form) {
      const bar=form.querySelector('[data-pi-shared]'), detail=bar.querySelector('[data-pi-detail]');
      const show = el => {
        const target=el?.closest?.('select[title],[data-pi-overview] span[title]');
        detail.textContent=target?.title || '';
        detail.hidden=!detail.textContent;
      };
      form.addEventListener('pointerover',e=>show(e.target));
      form.addEventListener('pointerleave',()=>show(null));
      form.addEventListener('focusin',e=>show(e.target));
      form.addEventListener('focusout',()=>show(null));
    }

    function renderStructuredIntentTables(form, onDirty) {
      const host = form.querySelector('[data-intent-tables]');
      if (!host) return;
      const regs = Array.isArray(draftIntent.regulators) ? draftIntent.regulators : [];
      const loads = Array.isArray(draftIntent.loads) ? draftIntent.loads : [];
      const seriesLinks = Array.isArray(draftIntent.series_links) ? draftIntent.series_links : [];
      const capModels = (draftIntent.models && draftIntent.models.capacitors && typeof draftIntent.models.capacitors === 'object')
        ? Object.entries(draftIntent.models.capacitors)
        : [];

      const c = choices, rail = form.elements.net.value;
      const usedCaps = new Set(capModels.map(([ref]) => ref));
      // Keep collapsed device tables small even on boards with thousands of pins.
      const expand = [];
      const cell = (type, i, key, row, opts = {}) => {
        if (type === 'reg' && key === 'input_net' && opts.isExternalSource) {
          return '<td class="pi-cell-na"><select class="pi-tbl-in pi-tbl-na" disabled data-reg-i="' + i + '" data-reg-k="input_net" aria-label="输入网络：不适用（外部输入）" title="板级外部供电入口无板上上游电源网络；如需配置板上稳压器，请先将「类型」切换为 LDO / 开关稳压 / 隔离电源"><option value="" selected>不适用（外部输入）</option></select></td>';
        }
        const isRef = key === 'refdes' || key === 'ref';
        let preferred;
        if (isRef) {
          preferred = {reg:c.sources, load:c.loads.get(row.net || rail), sl:c.series, cap:c.caps}[type] || [];
        } else if (type === 'sw' || type === 'vic') {
          preferred = type === 'sw' ? c.switches : c.victims;
        } else {
          const nets = connected(row.refdes).filter(n => !(type === 'reg' && key === 'input_net' && n === row.output_net));
          preferred = nets.length ? nets : c.power;
        }
        const all = isRef ? c.refs : c.nets;
        const emptyText = opts.emptyLabel != null ? opts.emptyLabel : (type === 'cap' ? '' : '请选择');
        const excl = type === 'cap' ? usedCaps : (type === 'reg' && key === 'input_net' && row.output_net ? new Set([row.output_net]) : undefined);
        const build = () => options(all, preferred, row[key], emptyText, excl);
        const lazy = all.length > 200 || all.length * (regs.length+loads.length+seriesLinks.length+capModels.length)>2500;
        if (lazy) expand.push(build);
        const html = lazy ? options([], [], row[key], emptyText) : build();
        const extraCls = opts.warnMissing ? ' pi-tbl-missing' : '';
        const extraHint = opts.warnMissing ? '<small class="pi-missing-net-tip">⚠ 请指定上游供电网络</small>' : '';
        return '<td><select class="pi-tbl-in' + extraCls + '" '+(lazy?'data-pi-lazy ':'')+'data-' + type + '-i="' + i + '" data-' + type + '-k="' + key + '">' + html + '</select>' + extraHint + '</td>';
      };
      const regRows = regs.map((r, i) => {
        let rk = String(r.kind || 'switcher').toLowerCase();
        if (rk === 'buck' || rk === 'boost' || rk === 'buck_boost' || !['source','ldo','switcher','isolated'].includes(rk)) rk = 'switcher';
        const isExtSource = rk === 'source';
        const missingUpstream = !isExtSource && !r.input_net;
        const regProv = pickRowProv(r, ['efficiency_pct','dropout_v','input_range_v','voltage_v','kind']);
        const regProvHtml = r.confirmed
          ? renderProvPill('user', 'user', '用户已核对确认', 'pi-tbl-prov')
          : (regProv ? renderProvPill(regProv, '', '', 'pi-tbl-prov') : '');
        return '<tr>' +
          cell('reg', i, 'refdes', r) +
          '<td><select class="pi-tbl-in" data-reg-i="' + i + '" data-reg-k="kind">' +
            [['source','输入源'],['ldo','LDO'],['switcher','开关稳压'],['isolated','隔离电源']].map(([k, lbl]) =>
              '<option value="' + k + '"' + (rk === k ? ' selected' : '') + '>' + lbl + '</option>'
            ).join('') +
          '</select>' + regProvHtml + '</td>' +
          cell('reg', i, 'input_net', r, {
            isExternalSource: isExtSource,
            emptyLabel: isExtSource ? '不适用（外部输入）' : '未识别（请指定上游网络）',
            warnMissing: missingUpstream,
          }) +
          cell('reg', i, 'output_net', r) +
          '<td><input type="number" step="any" class="pi-tbl-in pi-tbl-num" data-reg-i="' + i + '" data-reg-k="voltage_v" value="' + escapeHtml(r.voltage_v ?? '') + '" placeholder="待核对"></td>' +
          '<td><input type="number" step="any" min="0" max="100" class="pi-tbl-in pi-tbl-num" data-reg-i="' + i + '" data-reg-k="efficiency_pct" value="' + escapeHtml(r.efficiency_pct ?? '') + '" placeholder="默认"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num' + (rk !== 'ldo' ? ' pi-tbl-na' : '') + '" data-reg-i="' + i + '" data-reg-k="dropout_v" value="' + escapeHtml(rk === 'ldo' ? (r.dropout_v ?? '') : '') + '" placeholder="' + (rk === 'ldo' ? '如 0.3' : '—') + '" title="' + (rk === 'ldo' ? 'LDO 最小压差 (V)，用于核验 Vin >= Vout + Vdrop' : '仅 LDO 适用压差参数') + '"' + (rk !== 'ldo' ? ' disabled' : '') + '></td>' +
          '<td><input type="text" class="pi-tbl-in pi-tbl-range' + (isExtSource ? ' pi-tbl-na' : '') + '" data-reg-i="' + i + '" data-reg-k="input_range_v" value="' + escapeHtml(isExtSource ? '' : formatInputRangeV(r.input_range_v)) + '" placeholder="' + (isExtSource ? '—' : '如 4.5~18') + '" title="' + (isExtSource ? '外部输入端口无上游输入电压范围' : '允许输入电压范围 min~max (V)，如 4.5~18') + '"' + (isExtSource ? ' disabled' : '') + '></td>' +
          '<td class="pi-tbl-chk"><input type="checkbox" class="pi-tbl-in" data-reg-i="' + i + '" data-reg-k="confirmed" title="标记该电源器件参数已人工核对"' + (r.confirmed ? ' checked' : '') + '></td>' +
          '<td><button type="button" class="pi-tbl-del" data-reg-del="' + i + '" title="删除稳压器">×</button></td>' +
        '</tr>';
      }).join('');

      const loadRows = loads.map((l, i) => {
        const loadProv = pickRowProv(l, ['current_a','step_a','slew_a_per_us']);
        const loadBadge = manualCurrent.has(l) || l.confirmed
          ? renderProvPill('user', 'user', l.confirmed ? '用户已核对确认' : '手动编辑电流')
          : (estimates.has(l) || previousCurrent.has(l)
              ? '<small class="pi-estimate">试算</small>'
              : (loadProv ? renderProvPill(loadProv) : ''));
        return '<tr>' +
          cell('load', i, 'refdes', l) +
          cell('load', i, 'net', l) +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-load-i="' + i + '" data-load-k="current_a" value="' + escapeHtml(l.current_a != null ? l.current_a : '') + '" placeholder="待核对">' +
            loadBadge + '</td>' +
          '<td class="pi-tbl-chk"><input type="checkbox" class="pi-tbl-in" data-load-i="' + i + '" data-load-k="confirmed" title="标记该负载电流已人工核对"' + (l.confirmed ? ' checked' : '') + '></td>' +
          '<td><button type="button" class="pi-tbl-del" data-load-del="' + i + '" title="删除负载">×</button></td>' +
        '</tr>';
      }).join('');

      const slRows = seriesLinks.map((sl, i) => {
        const resVal = sl.resistance_ohm != null ? sl.resistance_ohm : (sl.dcr_ohm != null ? sl.dcr_ohm : '');
        const slProv = pickRowProv(sl, ['resistance_ohm']);
        const slBadge = sl.confirmed ? renderProvPill('user', 'user', '用户已核对') : (slProv ? renderProvPill(slProv) : '');
        return '<tr>' +
          cell('sl', i, 'refdes', sl) +
          cell('sl', i, 'input_net', sl) +
          cell('sl', i, 'output_net', sl) +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-sl-i="' + i + '" data-sl-k="resistance_ohm" value="' + escapeHtml(formValue('resistance_ohm', resVal)) + '" placeholder="待核对">' + slBadge + '</td>' +
          '<td class="pi-tbl-chk"><input type="checkbox" class="pi-tbl-in" data-sl-i="' + i + '" data-sl-k="confirmed" title="标记该串联器件参数已人工核对"' + (sl.confirmed ? ' checked' : '') + '></td>' +
          '<td><button type="button" class="pi-tbl-del" data-sl-del="' + i + '" title="删除串联器件">×</button></td>' +
        '</tr>';
      }).join('');

      const capRows = capModels.map(([ref, m], i) => {
        const obj = m && typeof m === 'object' ? m : {};
        const cNfVal = obj.nominal_f != null ? Number((Number(obj.nominal_f) * 1e9).toPrecision(6)) : (obj.c_nf != null ? obj.c_nf : '');
        const esrMohmVal = obj.esr_ohm != null ? Number((Number(obj.esr_ohm) * 1e3).toPrecision(6)) : (obj.esr_mohm != null ? obj.esr_mohm : '');
        const eslNhVal = obj.esl_h != null ? Number((Number(obj.esl_h) * 1e9).toPrecision(6)) : (obj.esl_nh != null ? obj.esl_nh : '');
        const capProv = pickRowProv(obj, ['nominal_f','esr_ohm','esl_h','dielectric']) || (capMetaMap.get(obj) ? (capMetaMap.get(obj).nominal_f || capMetaMap.get(obj).esr_ohm) : null);
        const capMetaNote = [obj.dielectric, obj.rated_v != null ? (obj.rated_v + 'V') : ''].filter(Boolean).join(' ');
        const capBadge = capProv ? renderProvPill(capProv) : (capMetaNote ? '<span class="ep-prov-pill ep-prov-derived" title="电容介质与耐压">' + escapeHtml(capMetaNote) + '</span>' : '');
        return '<tr>' +
          cell('cap', i, 'ref', {ref}) +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-cap-i="' + i + '" data-cap-k="c_nf" value="' + escapeHtml(cNfVal) + '" placeholder="待核对">' + capBadge + '</td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-cap-i="' + i + '" data-cap-k="esr_mohm" value="' + escapeHtml(esrMohmVal) + '" placeholder="默认"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-cap-i="' + i + '" data-cap-k="esl_nh" value="' + escapeHtml(eslNhVal) + '" placeholder="默认"></td>' +
          '<td><button type="button" class="pi-tbl-del" data-cap-del="' + escapeHtml(ref) + '" title="删除电容模型">×</button></td>' +
        '</tr>';
      }).join('');

      const swRows = draftSwitchers.map((sw, i) => {
        const swTopo = String(sw.topology || 'buck').toLowerCase();
        const swProv = pickRowProv(sw, ['frequency_hz','topology','rise_ns']);
        const swBadge = swProv ? renderProvPill(swProv) : '';
        return '<tr>' +
          cell('sw', i, 'net', sw) +
          '<td><select class="pi-tbl-in" data-sw-i="' + i + '" data-sw-k="topology">' +
            '<option value="buck"' + (swTopo === 'buck' || !['boost','buck_boost'].includes(swTopo) ? ' selected' : '') + '>Buck</option>' +
            '<option value="boost"' + (swTopo === 'boost' ? ' selected' : '') + '>Boost</option>' +
            '<option value="buck_boost"' + (swTopo === 'buck_boost' ? ' selected' : '') + '>Buck-Boost</option>' +
          '</select></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-sw-i="' + i + '" data-sw-k="vin_v" value="' + escapeHtml(sw.vin_v ?? '') + '" placeholder="12"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-sw-i="' + i + '" data-sw-k="vout_v" value="' + escapeHtml(sw.vout_v ?? '') + '" placeholder="3.3"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-sw-i="' + i + '" data-sw-k="frequency_hz" value="' + escapeHtml(formValue('frequency_hz', sw.frequency_hz)) + '" placeholder="500">' + swBadge + '</td>' +
          '<td><button type="button" class="pi-tbl-del" data-sw-del="' + i + '" title="删除开关源">×</button></td>' +
        '</tr>';
      }).join('');

      const vicRows = draftVictims.map((v, i) => {
        const vicProv = pickRowProv(v, ['family','high_margin_mv','low_margin_mv']);
        const vicBadge = vicProv ? renderProvPill(vicProv) : '';
        return '<tr>' +
          cell('vic', i, 'net', v) +
          '<td><select class="pi-tbl-in" data-vic-i="' + i + '" data-vic-k="family">' +
            [['','默认'],['cmos','CMOS'],['open_drain','开漏'],['series','串联端接'],['parallel','并联端接'],['lvds','LVDS'],['analog','模拟高阻'],['undriven','无驱动']].map(([k, lbl]) =>
              '<option value="' + k + '"' + (String(v.family || '') === k ? ' selected' : '') + '>' + lbl + '</option>'
            ).join('') +
          '</select>' + vicBadge + '</td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-vic-i="' + i + '" data-vic-k="high_margin_mv" value="' + escapeHtml(v.high_margin_mv ?? '') + '" placeholder="mV"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-vic-i="' + i + '" data-vic-k="low_margin_mv" value="' + escapeHtml(v.low_margin_mv ?? '') + '" placeholder="mV"></td>' +
          '<td><button type="button" class="pi-tbl-del" data-vic-del="' + i + '" title="删除接收线">×</button></td>' +
        '</tr>';
      }).join('');

      const pending = new Set();
      if (projectData.analysis?.inference?.method==='auto_power_v1') {
        const devices = [...regs,...seriesLinks];
        for (const stage of c.stages) {
          const net=stage.rail_net;
          const driven=devices.some(row=>row.output_net===net);
          if (!driven) pending.add(net+' · '+(stage.feeder_ref || '供电端')+' · 供电路径待核对');
          for (const ref of stage.load_refs || []) {
            if (loads.some(row=>row.net===net && row.refdes===ref)) continue;
            const reason = devices.some(row=>row.refdes===ref && row.input_net===net)
              ? '已按下游支路折算，避免重复加载'
              : c.pins.has(ref) && !c.pins.get(ref).has(net) ? '本网络没有该位号的直连焊盘'
              : !driven ? '上游路径待核对' : '负载电流和回流连接待核对';
            pending.add(net+' · '+ref+' · '+reason);
          }
        }
      }
      host.innerHTML = (pending.size ?
        '<details data-pi-pending><summary>未单独加载的拓扑候选（'+pending.size+'）</summary>'+
        '<p class="pi-hint">核对后可在下方添加电源和负载。间接连接的器件需按实际供电网络建模。</p>'+
        '<div class="pi-intent-tbl-wrap">'+[...pending].map(s=>escapeHtml(s)).join('<br>')+'</div></details>' : '')+
        '<div class="pi-intent-grid">' +
          '<div class="pi-intent-card">' +
            '<div class="pi-intent-card-hd"><span>稳压器 (' + regs.length + ')</span><span class="pi-card-hd-btns"><button type="button" data-confirm-all-intent title="将当前电源树所有稳压器、负载与串联器件标记为已核对">全部标记已核对</button><button type="button" data-add-reg>+ 添加稳压器</button></span></div>' +
            '<div class="pi-intent-tbl-wrap"><table><thead><tr><th>位号</th><th>类型</th><th>输入网络</th><th>输出网络</th><th>输出 V</th><th>效率 %</th><th>压差 V</th><th>输入范围 V</th><th>已核对</th><th></th></tr></thead>' +
            '<tbody>' + (regRows || '<tr><td colspan="10" class="pi-hint">暂无稳压器配置，可点击右上角添加</td></tr>') + '</tbody></table></div>' +
          '</div>' +
          '<div class="pi-intent-card">' +
            '<div class="pi-intent-card-hd"><span>负载电流 (' + loads.length + ')</span><button type="button" data-add-load>+ 添加负载</button></div>' +
            '<div class="pi-intent-tbl-wrap"><table><thead><tr><th>位号</th><th>电源网络</th><th>电流 A</th><th>已核对</th><th></th></tr></thead>' +
            '<tbody>' + (loadRows || '<tr><td colspan="5" class="pi-hint">暂无负载配置，可点击右上角添加</td></tr>') + '</tbody></table></div>' +
          '</div>' +
          '<div class="pi-intent-card">' +
            '<div class="pi-intent-card-hd"><span>串联器件 / 磁珠 (' + seriesLinks.length + ')</span><button type="button" data-add-sl>+ 添加串联件</button></div>' +
            '<div class="pi-intent-tbl-wrap"><table><thead><tr><th>位号</th><th>网络 A</th><th>网络 B</th><th>DCR mΩ</th><th>已核对</th><th></th></tr></thead>' +
            '<tbody>' + (slRows || '<tr><td colspan="6" class="pi-hint">暂无串联器件</td></tr>') + '</tbody></table></div>' +
          '</div>' +
          '<div class="pi-intent-card">' +
            '<div class="pi-intent-card-hd"><span>电容模型库 (' + capModels.length + ')</span><button type="button" data-add-cap>+ 添加电容模型</button></div>' +
            '<div class="pi-intent-tbl-wrap"><table><thead><tr><th>位号</th><th>容值 nF</th><th>ESR mΩ</th><th>ESL nH</th><th></th></tr></thead>' +
            '<tbody>' + (capRows || '<tr><td colspan="5" class="pi-hint">暂无自定义电容模型</td></tr>') + '</tbody></table></div>' +
          '</div>' +
          '<div class="pi-intent-card">' +
            '<div class="pi-intent-card-hd"><span>多开关干扰源 (' + draftSwitchers.length + ')</span><button type="button" data-add-sw>+ 添加开关源</button></div>' +
            '<div class="pi-intent-tbl-wrap"><table><thead><tr><th>开关网络</th><th>拓扑</th><th>Vin V</th><th>Vout V</th><th>频率 kHz</th><th></th></tr></thead>' +
            '<tbody>' + (swRows || '<tr><td colspan="6" class="pi-hint">沿用上方主开关源或自动识别</td></tr>') + '</tbody></table></div>' +
          '</div>' +
          '<div class="pi-intent-card">' +
          '<div class="pi-intent-card-hd"><span>受扰信号线 (' + draftVictims.length + ')</span><button type="button" data-add-vic>+ 添加接收线</button></div>' +
            '<div class="pi-intent-tbl-wrap"><table><thead><tr><th>接收网络</th><th>接收端类型</th><th>高态容限 mV</th><th>低态容限 mV</th><th></th></tr></thead>' +
            '<tbody>' + (vicRows || '<tr><td colspan="5" class="pi-hint">计算噪声耦合时自动扫描并填入受扰信号线</td></tr>') + '</tbody></table></div>' +
          '</div>' +
        '</div>';

      host.querySelectorAll('[data-pi-lazy]').forEach((el,i)=>{
        el.onfocus = el.onpointerdown = () => {
          el.innerHTML = expand[i]();
          el.onfocus = el.onpointerdown = null;
        };
      });
      const titleFor = el => {
        const k=el.dataset;
        if (k.regI!=null) {
          const r=regs[k.regI];
          return describeDevice(r.refdes,deviceKinds[r.kind] || '稳压器');
        }
        if (k.loadI!=null) return describeDevice(loads[k.loadI].refdes,'负载');
        if (k.slI!=null) return describeDevice(seriesLinks[k.slI].refdes,'串联器件');
        if (k.capI!=null) return describeDevice(capModels[k.capI][0],'去耦电容');
        return networkDevices((k.swI!=null ? draftSwitchers[k.swI] : draftVictims[k.vicI])?.net);
      };
      host.querySelectorAll('select').forEach(el=>{ el.title=titleFor(el); });
      host.onchange=e=>{
        if (e.target.matches('select')) e.target.closest('tr').querySelectorAll('select').forEach(el=>{ el.title=titleFor(el); });
      };
      const syncPrimary = type => {
        const sw = type === 'sw';
        const row = (sw ? draftSwitchers : draftVictims)[0];
        setSelection(form.elements[sw ? 'switch_net' : 'victim_net'], row?.net || '');
        for (const key of sw ? sourceFields : ['family','high_margin_mv','low_margin_mv']) {
          form.elements[key].value = formValue(key, row?.[key]);
        }
      };
      const syncJson = () => {
        writeDraft(form);
        showSharedInfo(form);
        if (onDirty) onDirty();
      };
      // A reclassified or deleted row must not reappear when recognition finishes.
      const tables = {reg:regs,load:loads,sl:seriesLinks,sw:draftSwitchers,vic:draftVictims};
      const markEdited = e => {
        const el=e.target;
        for (const [type,rows] of Object.entries(tables)) {
          const index=el.dataset[type+'I'] ?? el.dataset[type+'Del'];
          const row=rows[index];
          if (!row) continue;
          const key=el.dataset[type+'K'];
          generated.delete(row);
          if (!key || ['net','refdes','output_net'].includes(key)) omitted.add(identity(type,row));
          if (key==='current_a') {
            estimates.delete(row);
            manualCurrent.add(row);
            previousCurrent.delete(row);
          }
          return;
        }
        const ref=el.dataset.capDel ?? capModels[el.dataset.capI]?.[0];
        if (ref) {
          generated.delete(draftIntent.models.capacitors[ref]);
          if (el.dataset.capK==='ref' || el.dataset.capDel!=null) omitted.add('cap:'+ref);
        }
      };
      // Capture before the row handler changes its identity or redraws the table.
      for (const el of host.querySelectorAll('.pi-tbl-in,.pi-tbl-del')) {
        const evt = el.matches('button') ? 'click' : (el.dataset.capK === 'ref' ? 'change' : 'input');
        el.addEventListener(evt, markEdited, true);
      }

      for (const [field, rows, type] of /** @type {const} */ ([['switch_net', draftSwitchers, 'sw'], ['victim_net', draftVictims, 'vic']])) {
        form.elements[field].onchange = () => {
          const net = form.elements[field].value;
          form.elements[field].dataset.auto = String(!net);
          const index = rows.findIndex(r => r.net === net);
          if (!net) rows.length = 0;
          else if (index > 0) rows.unshift(...rows.splice(index, 1));
          else if (index < 0) rows.unshift({net});
          if (rows.length || !net) syncPrimary(type);
          if (type==='sw') fillConditions(form);
          syncJson();
          renderStructuredIntentTables(form, onDirty);
        };
      }
      host.querySelectorAll('[data-reg-i]').forEach(el => {
        el.oninput = el.onchange = () => {
          const idx = Number(el.dataset.regI);
          const key = el.dataset.regK;
          if (!draftIntent.regulators[idx]) return;
          const regRow = draftIntent.regulators[idx];
          if (el.type === 'checkbox') {
            regRow[key] = Boolean(el.checked);
          } else if (key === 'input_range_v') {
            const parsed = parseInputRangeV(el.value);
            if (parsed.empty) {
              delete regRow.input_range_v;
              el.setCustomValidity('');
            } else if (parsed.value) {
              regRow.input_range_v = parsed.value;
              el.setCustomValidity('');
            } else {
              delete regRow.input_range_v;
              el.setCustomValidity('请输入递增的输入电压范围，如 4.5~18');
            }
          } else if (el.type === 'number') {
            const v = el.value.trim();
            if (v === '') delete regRow[key];
            else regRow[key] = Number(v);
            if (key==='voltage_v') fillConditions(form);
          } else {
            regRow[key] = el.value.trim();
            if (key === 'refdes') pickDevice('reg', regRow);
            if (key === 'kind') {
              if (regRow.kind === 'source') {
                regRow.input_net = '';
                delete regRow.dropout_v;
                delete regRow.input_range_v;
              } else {
                if (regRow.kind !== 'ldo') delete regRow.dropout_v;
                if (!regRow.input_net) {
                  const cand = connected(regRow.refdes).filter(n => n !== regRow.output_net && choices.power.has(n) && !choices.switches.has(n));
                  if (cand.length === 1) regRow.input_net = cand[0];
                }
              }
            }
            if (key === 'refdes' || key === 'kind' || key.endsWith('net')) {
              choices = boardChoices();
              updateFields(form);
              renderStructuredIntentTables(form, onDirty);
            }
          }
          const reg=draftIntent.regulators[idx];
          if (reg.voltage_v && (reg.kind==='source' || reg.input_net)) unresolved.delete(reg);
          else unresolved.add(reg);
          syncJson();
        };
      });
      host.querySelectorAll('[data-load-i]').forEach(el => {
        el.oninput = el.onchange = () => {
          const idx = Number(el.dataset.loadI);
          const key = el.dataset.loadK;
          if (!draftIntent.loads[idx]) return;
          if (el.type === 'checkbox') {
            draftIntent.loads[idx][key] = Boolean(el.checked);
            if (el.checked) {
              estimates.delete(draftIntent.loads[idx]);
              previousCurrent.delete(draftIntent.loads[idx]);
            }
          } else if (el.type === 'number') {
            const v = el.value.trim();
            if (v === '') delete draftIntent.loads[idx][key];
            else setCurrent(draftIntent.loads[idx],Number(v));
            const chk = el.closest('tr')?.querySelector('[data-load-k="confirmed"]');
            if (chk) chk.checked = Boolean(draftIntent.loads[idx].confirmed);
            el.nextElementSibling?.remove();
            fillConditions(form);
          } else {
            draftIntent.loads[idx][key] = el.value.trim();
            const row = draftIntent.loads[idx];
            if (key === 'refdes') pickDevice('load', row);
            if (key === 'net') {
              const valid = c.loads.get(row.net);
              if (!valid?.has(row.refdes) && !connected(row.refdes).includes(row.net)) {
                row.refdes = valid?.values().next().value || '';
              }
            }
            if (key === 'refdes' || key.endsWith('net')) {
              choices = boardChoices();
              updateFields(form);
              renderStructuredIntentTables(form, onDirty);
            }
          }
          syncJson();
        };
      });
      host.querySelectorAll('[data-reg-del]').forEach(btn => {
        btn.onclick = () => {
          draftIntent.regulators.splice(Number(btn.dataset.regDel), 1);
          syncJson();
          renderStructuredIntentTables(form, onDirty);
        };
      });
      host.querySelectorAll('[data-load-del]').forEach(btn => {
        btn.onclick = () => {
          draftIntent.loads.splice(Number(btn.dataset.loadDel), 1);
          syncJson();
          renderStructuredIntentTables(form, onDirty);
        };
      });
      const confirmAllBtn = host.querySelector('[data-confirm-all-intent]');
      if (confirmAllBtn) confirmAllBtn.onclick = () => {
        for (const r of draftIntent.regulators) {
          generated.delete(r);
          r.confirmed = true;
        }
        for (const l of draftIntent.loads) {
          generated.delete(l);
          estimates.delete(l);
          previousCurrent.delete(l);
          l.confirmed = true;
        }
        for (const sl of draftIntent.series_links) {
          generated.delete(sl);
          sl.confirmed = true;
        }
        syncJson();
        renderStructuredIntentTables(form, onDirty);
      };
      const addReg = host.querySelector('[data-add-reg]');
      if (addReg) addReg.onclick = () => {
        const row = { refdes: '', kind: 'ldo', input_net: '', output_net: '', voltage_v: 3.3 };
        row.refdes = [...(c.sources)].find(ref => !draftIntent.regulators.some(r => r.refdes === ref)) || '';
        if (row.refdes) pickDevice('reg', row);
        if (!row.voltage_v || (row.kind !== 'source' && !row.input_net)) unresolved.add(row);
        draftIntent.regulators.push(row);
        syncJson();
        renderStructuredIntentTables(form, onDirty);
      };
      const addLoad = host.querySelector('[data-add-load]');
      if (addLoad) addLoad.onclick = () => {
        const row = { refdes: '', net: form.elements.net?.value?.trim() || '', current_a: 0.1 };
        row.refdes = [...(c.loads.get(rail) || [])].find(ref => !draftIntent.loads.some(r => r.refdes === ref && r.net === rail)) || '';
        if (row.refdes) pickDevice('load', row);
        draftIntent.loads.push(row);
        syncJson();
        renderStructuredIntentTables(form, onDirty);
      };
      host.querySelectorAll('[data-sl-i]').forEach((el) => {
        el.oninput = el.onchange = () => {
          const idx = Number(el.dataset.slI);
          const key = el.dataset.slK;
          if (!draftIntent.series_links[idx]) return;
          if (el.type === 'checkbox') {
            draftIntent.series_links[idx][key] = Boolean(el.checked);
          } else if (el.type === 'number') {
            const v = el.value.trim();
            if (v === '') delete draftIntent.series_links[idx][key];
            else draftIntent.series_links[idx][key] = nativeValue(key, v);
          } else {
            draftIntent.series_links[idx][key] = el.value.trim();
            if (key === 'refdes') pickDevice('sl', draftIntent.series_links[idx]);
            if (key === 'refdes' || key.endsWith('net')) {
              choices = boardChoices();
              updateFields(form);
              renderStructuredIntentTables(form, onDirty);
            }
          }
          syncJson();
        };
      });
      host.querySelectorAll('[data-sl-del]').forEach((btn) => {
        btn.onclick = () => {
          draftIntent.series_links.splice(Number(btn.dataset.slDel), 1);
          syncJson();
          renderStructuredIntentTables(form, onDirty);
        };
      });
      const addSl = host.querySelector('[data-add-sl]');
      if (addSl) addSl.onclick = () => {
        if (!Array.isArray(draftIntent.series_links)) draftIntent.series_links = [];
        const row = { refdes: '', input_net: '', output_net: '', resistance_ohm: 0.05 };
        row.refdes = [...(c.series)].find(ref => !draftIntent.series_links.some(r => r.refdes === ref)) || '';
        if (row.refdes) pickDevice('sl', row);
        draftIntent.series_links.push(row);
        syncJson();
        renderStructuredIntentTables(form, onDirty);
      };
      host.querySelectorAll('[data-cap-i]').forEach((el) => {
        const handleCapEdit = () => {
          const idx = Number(el.dataset.capI);
          const key = el.dataset.capK;
          if (!draftIntent.models || typeof draftIntent.models !== 'object') draftIntent.models = {};
          if (!draftIntent.models.capacitors || typeof draftIntent.models.capacitors !== 'object') draftIntent.models.capacitors = {};
          const keys = Object.keys(draftIntent.models.capacitors);
          const oldRef = keys[idx];
          if (oldRef == null) return;
          if (key === 'ref') {
            const newRef = el.value.trim() || oldRef;
            if (newRef !== oldRef) {
              draftIntent.models.capacitors[newRef] = draftIntent.models.capacitors[oldRef];
              delete draftIntent.models.capacitors[oldRef];
              syncJson();
              renderStructuredIntentTables(form, onDirty);
            }
          } else {
            const v = el.value.trim();
            const entry = draftIntent.models.capacitors[oldRef];
            const map = { c_nf: ['nominal_f', 1e-9], esr_mohm: ['esr_ohm', 1e-3], esl_nh: ['esl_h', 1e-9] };
            const mapped = map[key];
            if (mapped) {
              const [canonKey, scale] = mapped;
              delete entry[key];
              if (v === '') delete entry[canonKey];
              else entry[canonKey] = Number(v) * scale;
              if (key==='c_nf') {
                if (entry.nominal_f>0) unresolved.delete(entry);
                else unresolved.add(entry);
              }
            } else {
              if (v === '') delete entry[key];
              else entry[key] = Number(v);
            }
            syncJson();
          }
        };
        if (el.dataset.capK === 'ref') el.onchange = handleCapEdit;
        else el.oninput = el.onchange = handleCapEdit;
      });
      host.querySelectorAll('[data-cap-del]').forEach((btn) => {
        btn.onclick = () => {
          const ref = btn.dataset.capDel;
          if (draftIntent.models && draftIntent.models.capacitors) delete draftIntent.models.capacitors[ref];
          syncJson();
          renderStructuredIntentTables(form, onDirty);
        };
      });
      const addCap = host.querySelector('[data-add-cap]');
      if (addCap) addCap.disabled = !c.refs.some(ref => !usedCaps.has(ref));
      if (addCap) addCap.onclick = () => {
        if (!draftIntent.models || typeof draftIntent.models !== 'object') draftIntent.models = {};
        if (!draftIntent.models.capacitors || typeof draftIntent.models.capacitors !== 'object') draftIntent.models.capacitors = {};
        const k = [...c.caps, ...c.refs].find(ref => !usedCaps.has(ref));
        if (!k) return;
        draftIntent.models.capacitors[k] = { nominal_f: readCapacitance(c.parts.get(k)) ?? 100e-9, esr_ohm: 0.015, esl_h: 0.4e-9 };
        syncJson();
        renderStructuredIntentTables(form, onDirty);
      };
      host.querySelectorAll('[data-sw-i]').forEach((el) => {
        el.oninput = el.onchange = () => {
          const idx = Number(el.dataset.swI);
          const key = el.dataset.swK;
          if (!draftSwitchers[idx]) return;
          if (el.type === 'number') {
            const v = el.value.trim();
            if (v === '') delete draftSwitchers[idx][key];
            else draftSwitchers[idx][key] = nativeValue(key, v);
          } else {
            if (key === 'net' && draftSwitchers[idx].net !== el.value) delete draftSwitchers[idx].hot_loops;
            draftSwitchers[idx][key] = el.value.trim();
          }
          if (idx === 0) syncPrimary('sw');
          syncJson();
        };
      });
      host.querySelectorAll('[data-sw-del]').forEach((btn) => {
        btn.onclick = () => {
          draftSwitchers.splice(Number(btn.dataset.swDel), 1);
          syncPrimary('sw');
          syncJson();
          renderStructuredIntentTables(form, onDirty);
        };
      });
      const addSw = host.querySelector('[data-add-sw]');
      if (addSw) addSw.onclick = () => {
        draftSwitchers.push({ net: [...c.switches].find(n => !draftSwitchers.some(r => r.net === n)) || '', topology: 'buck', vin_v: 12, vout_v: 3.3, frequency_hz: 500000 });
        if (draftSwitchers.length === 1) syncPrimary('sw');
        syncJson();
        renderStructuredIntentTables(form, onDirty);
      };
      host.querySelectorAll('[data-vic-i]').forEach((el) => {
        el.oninput = el.onchange = () => {
          const idx = Number(el.dataset.vicI);
          const key = el.dataset.vicK;
          if (!draftVictims[idx]) return;
          draftVictims[idx][key] = el.type === 'number' && el.value.trim() !== '' ? Number(el.value) : el.value.trim();
          if (idx === 0) syncPrimary('vic');
          syncJson();
        };
      });
      host.querySelectorAll('[data-vic-del]').forEach((btn) => {
        btn.onclick = () => {
          draftVictims.splice(Number(btn.dataset.vicDel), 1);
          syncPrimary('vic');
          syncJson();
          renderStructuredIntentTables(form, onDirty);
        };
      });
      const addVic = host.querySelector('[data-add-vic]');
      if (addVic) addVic.onclick = () => {
        draftVictims.push({ net: [...c.victims].find(n => !draftVictims.some(r => r.net === n)) || '', family: 'cmos', high_margin_mv: '', low_margin_mv: '' });
        if (draftVictims.length === 1) syncPrimary('vic');
        syncJson();
        renderStructuredIntentTables(form, onDirty);
      };
    }

    // Trial values in A and A/µs. Explicit presets change the selected operating point,
    // while the same device, voltage and environment lookup is used for all modes.
    const profiles = {
      general:{label:'通用',current:0.5,step:0.25,slew:2.5},
      load:{label:'负载',current:2,step:1,slew:5},
      high:{label:'高功率',current:6,step:3,slew:15},
    };
    const manualCurrent=new WeakSet(), previousCurrent=new WeakMap();
    let profile='auto';
    function setCurrent(row,amps) {
      distributeCurrent(row.pin_groups || [],amps,g=>g.current_a,true);
      row.current_a=amps;
      row.confirmed=false;
    }
    function renderFieldProvenancePills(form) {
      form.querySelectorAll('label[data-pi-field]').forEach((label) => {
        const key = label.dataset.piField;
        const slot = label.querySelector('[data-pi-prov]');
        if (!slot) return;
        const el = form.elements[key];
        if (!el) { slot.innerHTML = ''; return; }
        if (el.dataset.edited === 'true') {
          slot.innerHTML = renderProvPill('user', 'user', '用户手动编辑');
          return;
        }
        const prov = fieldProvState.get(key);
        slot.innerHTML = prov ? renderProvPill(prov) : '';
      });
    }
    function fillConditions(form) {
      const f=form.elements, net=f.net.value, ref=f.load_ref.value;
      const row=draftIntent.loads.find(r=>r.net===net && r.refdes===ref);
      const reg=draftIntent.regulators.find(r=>r.output_net===net);
      const a=projectData.analysis || {}, preset=profiles[profile];
      const afProv = (a.autofill_provenance && typeof a.autofill_provenance === 'object')
        ? a.autofill_provenance
        : ((projectData.autofill_provenance && typeof projectData.autofill_provenance === 'object') ? projectData.autofill_provenance : {});
      const put=(key,value,prov)=>{
        if (f[key].dataset.edited) return;
        f[key].value=formValue(key,value);
        if (prov) fieldProvState.set(key, prov);
        else fieldProvState.delete(key);
      };
      for (const r of [...draftIntent.loads,...draftSwitchers]) {
        if (previousCurrent.has(r)) {
          Object.assign(r,previousCurrent.get(r));
          previousCurrent.delete(r);
        }
      }
      const sw=draftSwitchers[0];
      for (const r of draftSwitchers) {
        if (r.current_a==null) { r.current_a=profiles.general.current; estimates.add(r); }
        r.frequency_hz ??= 500000;
        r.rise_ns ??= 4;
        r.fall_ns ??= 6;
        r.phases ??= 1;
        r.topology ||= (r.vin_v && r.vout_v && r.vin_v<r.vout_v) ? 'boost' : 'buck';
      }
      if (preset) for (const r of [row,sw]) {
        if (!r || r.confirmed || manualCurrent.has(r)) continue;
        previousCurrent.set(r,{current_a:r.current_a, ...(r.pin_groups ? {pin_groups:r.pin_groups} : {})});
        if (r===row) {
          if (r.pin_groups) r.pin_groups=r.pin_groups.map(g=>({...g}));
          setCurrent(r,preset.current);
        } else r.current_a=preset.current;
      }
      const amps=row?.current_a ?? knownCurrent(net,ref) ?? a.current_a;
      const p=preset || (amps>5 ? profiles.high : amps>=2 ? profiles.load : profiles.general);
      const stepFallback=amps>0 ? Math.min(p.step,amps/2) : p.step;
      const useTrial=preset && !row?.confirmed;
      const backendStep = a.step_a ?? row?.load_step?.step_a ?? row?.step_a ?? afProv.step_a?.value;
      const backendSlew = a.slew_a_per_us ?? row?.load_step?.slew_a_per_us ?? row?.slew_a_per_us ?? afProv.slew_a_per_us?.value;
      put('step_a', useTrial ? stepFallback : (backendStep ?? stepFallback),
        useTrial ? {source:'heuristic_default', basis:'工况预设试算'} : (afProv.step_a || row?.field_provenance?.step_a || (backendStep!=null ? {source:'power_tree_derived', basis:'负载阶跃参数'} : {source:'heuristic_default', basis:'按负载电流 50% 试算'})));
      put('slew_a_per_us', useTrial ? p.slew : (backendSlew ?? p.slew),
        useTrial ? {source:'heuristic_default', basis:'工况预设试算'} : (afProv.slew_a_per_us || row?.field_provenance?.slew_a_per_us || (backendSlew!=null ? {source:'power_tree_derived', basis:'负载摆率参数'} : {source:'heuristic_default', basis:'默认阶跃斜率试算'})));
      const bwVal = a.loop_bandwidth_hz ?? reg?.loop_bandwidth_hz ?? afProv.loop_bandwidth_hz?.value;
      put('loop_bandwidth_hz', bwVal,
        bwVal!=null ? (afProv.loop_bandwidth_hz || reg?.field_provenance?.loop_bandwidth_hz || {source:'power_tree_derived', basis:'稳压器环路带宽'}) : null);
      put('load_line_ohm', a.load_line_ohm ?? reg?.load_line_ohm ?? afProv.load_line_ohm?.value,
        afProv.load_line_ohm || reg?.field_provenance?.load_line_ohm || null);
      const rules=typeof getActiveDesignRules==='function' ? getActiveDesignRules() : {};
      put('ambient_temp_c',a.ambient_temp_c ?? valueOf('phyAdvAmbientTempC') ?? rules?.ambientTempC ?? projectData.ambient_temp_c ?? 25, null);
      const thermal=a.thermal || {};
      const h=thermal.h_conv_top_w_per_m2k;
      put('h_conv_w_m2k',a.h_conv_w_m2k ?? (h===thermal.h_conv_bottom_w_per_m2k ? h : undefined), null);
      put('emissivity',a.emissivity ?? thermal.emissivity, null);
      const volts=Math.abs(railVoltage(net) || 3.3);
      const mv=ratio=>Number((volts*1000*ratio).toFixed(3));
      const rowTolPct = finite(row?.total_tolerance_pct ?? afProv.total_tolerance_pct?.value);
      /** @type {Array<[string, number]>} */
      const tolFallbacks = rowTolPct != null
        ? [['total_tolerance', rowTolPct/100], ['dc_tolerance', rowTolPct*0.6/100], ['ac_tolerance', rowTolPct*0.4/100]]
        : [['total_tolerance', 0.05], ['dc_tolerance', 0.03], ['ac_tolerance', 0.02]];
      for (const [key,ratio] of tolFallbacks) {
        const directVal = a[key] ?? row?.[key] ?? afProv[key]?.value;
        const value = directVal ?? mv(ratio);
        const tolProv = afProv[key] || row?.field_provenance?.[key] ||
          (rowTolPct != null ? (row?.field_provenance?.total_tolerance_pct || afProv.total_tolerance_pct || {source:'datasheet_catalog', basis:'按负载容差 ±'+rowTolPct+'% 换算'}) :
          (directVal != null ? {source:'power_tree_derived', basis:'电源意图容差'} : {source:'heuristic_default', basis:'按标称电压 '+Math.round(ratio*100)+'% 试算'}));
        put(key, finite(value), tolProv);
      }
      const accVal = a.dc_accuracy_pct_or_v ?? reg?.dc_accuracy_pct_or_v ?? afProv.dc_accuracy_pct_or_v?.value;
      put('dc_accuracy_pct_or_v', accVal ?? '1%',
        afProv.dc_accuracy_pct_or_v || reg?.field_provenance?.dc_accuracy_pct_or_v ||
        (accVal != null ? {source:'datasheet_catalog', basis:'稳压器输出精度'} : {source:'heuristic_default', basis:'默认 ±1% 稳压精度试算'}));
      const ripple = a.ripple_mv ?? afProv.ripple_mv?.value;
      put('ripple_mv', Array.isArray(ripple) ? ripple.join(', ') : ripple==null ? mv(0.005) : finite(ripple),
        afProv.ripple_mv || (ripple != null ? {source:'power_tree_derived', basis:'开关/LDO 纹波推算'} : {source:'heuristic_default', basis:'默认 0.5% 纹波试算'}));
      for (const key of sourceFields) {
        if (!f[key].dataset.edited) {
          f[key].value = formValue(key, sw?.[key]);
          const swP = sw?.field_provenance?.[key] || afProv[key];
          if (swP) fieldProvState.set(key, swP);
          else if (sw?.[key] != null && ['frequency_hz','rise_ns','fall_ns'].includes(key)) {
            fieldProvState.set(key, {source:'heuristic_default', basis:'开关节点默认参数'});
          } else {
            fieldProvState.delete(key);
          }
        }
      }
      const vic0 = draftVictims[0];
      for (const key of receiverFields) {
        if (!f[key].dataset.edited) {
          f[key].value = formValue(key, vic0?.[key]);
          const vP = vic0?.field_provenance?.[key] || (vic0?.source ? {source: vic0.source, confidence: vic0.confidence, basis: vic0.basis || ''} : null);
          if (vP && vic0?.[key] != null && vic0?.[key] !== '') fieldProvState.set(key, vP);
          else fieldProvState.delete(key);
        }
      }
      renderFieldProvenancePills(form);
    }

    function bindProfiles(form, invalidate) {
      const select=form.querySelector('[data-pi-profile]'), note=form.querySelector('[data-profile-note]');
      for (const [key,p] of Object.entries(profiles)) select.add(new Option(p.label,key));
      const risk=document.createElement('dialog');
      risk.className='pi-study pi-risk';
      risk.innerHTML='<form method="dialog"><strong>高功率试算风险确认</strong>'+
        '<p>不推荐在此工况或设计参数下使用本软件仿真。简化模型可能低估局部温升、瞬态电流和故障能量。依据结果直接上电，可能导致器件损坏、导线过热、起火或人身伤害。</p>'+
        '<p>结果仅供初步探索。请由专业人员独立核算并验证保护措施，切勿将结果作为上电或安全验收依据。</p>'+
        '<p data-risk-target></p><button value="cancel" autofocus>取消</button> <button value="accept">已知悉风险，仍应用试算参数</button></form>';
      document.body.appendChild(risk);
      select.onchange=()=>{
        const value=select.value, id=serial;
        select.value=profile;
        const commit=()=>{
          if (!dialog.open || token!==state.boardToken || id!==serial || boardRead!==state.boardReadVersion) return;
          try { parseAdvancedJson(form); }
          catch (_) { note.textContent='请先修正高级 JSON 或恢复工程默认配置。'; return; }
          profile=select.value=value;
          dialog._fill();
          invalidate();
        };
        if (value!=='high') { commit(); return; }
        risk.querySelector('[data-risk-target]').textContent='试算电流 '+profiles.high.current+' A，已确认及手动填写的电流保持不变。';
        risk.returnValue='';
        risk.onclose=()=>{ if (risk.returnValue==='accept') commit(); };
        risk.showModal();
      };
    }

    function open(action) {
      if (!state.boardToken) { showBanner('请先在物理工作空间同步 PCB。','warn'); return; }
      if (dialog?.open && active===action && token===state.boardToken && boardRead===state.boardReadVersion) return;
      if (!dialog) {
        dialog=/** @type {typeof dialog} */ (document.createElement('dialog'));
        dialog.className='pi-study pi-dialog';
        dialog.innerHTML='<header><strong>电源完整性</strong>'+
          Object.entries(titles).map(([id,t])=>'<button type="button" data-analysis="'+id+'">'+t+'</button>').join('')+
          '<button type="button" data-close>关闭</button></header>'+
          '<div class="pi-scroll">'+
          '<form id="piParameters" class="pi-controls" aria-label="计算参数" tabindex="-1">'+
          '<div class="pi-auto-banner" data-auto-banner hidden></div>'+
          '<div class="pi-shared" data-pi-shared aria-label="共享器件信息"><div data-pi-overview></div><div data-pi-detail hidden></div></div>'+
          '<div class="pi-profile"><label>工况预设<select data-pi-profile><option value="auto" selected>智能识别</option></select></label>'+
          '<span data-profile-note aria-live="polite"></span></div>'+
          '<div class="pi-groups">'+fieldGroups.map(([title,tabs,fields])=>
            '<fieldset data-tabs="'+tabs.join(' ')+'"><legend>'+title+'</legend><div class="pi-fields">'+fields.map(renderField).join('')+'</div></fieldset>'
          ).join('')+'</div>'+
          '<details class="pi-subdrawer" name="piExtras" data-intent-drawer><summary>电源树器件表</summary><div data-intent-tables></div></details>'+
          '<details class="pi-subdrawer" name="piExtras"><summary>高级 JSON</summary><p class="pi-hint">仅用于排查或批量导入。功率树和器件模型放在 intent 内。多个纹波峰值用英文逗号分隔，留空沿用当前工程。</p><textarea aria-label="分析参数 JSON" name="advanced" rows="8" spellcheck="false"></textarea></details>'+
          '<input type="file" multiple hidden data-model-files></form>'+
          '<section class="pi-main pi-stack" tabindex="-1" aria-label="计算结果" hidden></section></div>'+
          '<div class="pi-status" role="status"></div>'+
          '<footer class="pi-actions-row">'+
            '<button type="submit" form="piParameters" class="pi-run">计算</button><button type="button" data-save>保存配置到意图</button>'+
            '<button type="button" data-pi-smart-fill title="按数据手册与板卡拓扑重新智能填写所有未手动编辑和未确认的参数">智能填写 / 重新识别</button>'+
            '<button type="button" data-import>导入功率树与模型</button>'+
            '<button type="button" data-pi-jump title="也可滚动页面或拖动结果区空白处" hidden></button>'+
            '<button type="button" data-export disabled>导出结果</button>'+
          '</footer>';
        document.body.appendChild(dialog);
        const form=/** @type {HTMLFormElement & {elements: HTMLFormControlsCollection & {net: HTMLSelectElement, source_ref: HTMLSelectElement, load_ref: HTMLSelectElement, switch_net: HTMLSelectElement, victim_net: HTMLSelectElement, advanced: HTMLTextAreaElement, frequency_hz: HTMLInputElement, f_min_hz: HTMLInputElement, f_max_hz: HTMLInputElement, n_points: HTMLInputElement}}} */ (dialog.querySelector('form')), main=/** @type {HTMLElement} */ (dialog.querySelector('.pi-main'));
        const download=/** @type {HTMLButtonElement} */ (dialog.querySelector('[data-export]'));
        const runBtn=/** @type {HTMLButtonElement} */ (dialog.querySelector('.pi-run')), status=dialog.querySelector('.pi-status');
        const scroll=dialog.querySelector('.pi-scroll'), jump=/** @type {HTMLButtonElement} */ (dialog.querySelector('[data-pi-jump]'));
        // One scroll owner. The form stays editable above the results even on short screens.
        const atResults=()=>scroll.scrollTop + scroll.clientHeight / 2 >= main.offsetTop;
        const updateJump=()=>{
          if (main.hidden) return;
          const label=atResults() ? '调整参数 ↑' : '查看结果 ↓';
          if (jump.textContent!==label) jump.textContent=label;
        };
        const goTo=section=>{
          scroll.scrollTop=section.offsetTop;
          section.focus({preventScroll:true});
          updateJump();
        };
        scroll.addEventListener('scroll',updateJump);
        jump.onclick=()=>goTo(atResults() ? form : main);
        // Drag the background only. Charts, text, tables and controls keep their native gestures.
        let drag;
        main.addEventListener('pointerdown',e=>{
          if (e.pointerType!=='mouse' || e.button!==0 || !/** @type {Element} */ (e.target).matches('.pi-stack,.pi-grid,.pi-nums,.pi-bar,.pi-section')) return;
          e.preventDefault();
          main.setPointerCapture(e.pointerId);
          drag={id:e.pointerId,y:e.clientY,top:scroll.scrollTop};
          main.classList.add('pi-dragging');
        });
        main.addEventListener('pointermove',e=>{
          if (drag?.id===e.pointerId) scroll.scrollTop=drag.top+drag.y-e.clientY;
        });
        main.addEventListener('lostpointercapture',e=>{
          if (drag?.id!==e.pointerId) return;
          drag=null;
          main.classList.remove('pi-dragging');
        });
        form.addEventListener('invalid',e=>{
          const drawer=/** @type {Element} */ (e.target).closest('details');
          if (drawer) drawer.open=true;
        },true);
        const clearResult=()=>{
          last=null;
          lastCalc=null;
          download.disabled=true;
          jump.hidden=main.hidden=true;
          main.replaceChildren();
          main.classList.remove('pi-results-stale');
          delete main.dataset.stale;
          status.textContent='';
          runBtn.disabled=false;
          runBtn.textContent='计算';
        };
        // Structured rows live in the draft. Walking the live form collection
        // also visits every unnamed control in the component tables.
        const inputs=/** @type {NodeListOf<HTMLInputElement | HTMLSelectElement>} */ (
          form.querySelectorAll('[data-pi-field] [name]')
        );
        const config=(opts)=>{
          const forSave = Boolean(opts && opts.forSave);
          const cfg=parseAdvancedJson(form);
          for (const key of ['net','load_ref','source_ref','switch_net']) {
            if (!form.elements[key].value) delete cfg[key];
          }
          const allowed = forSave ? null : (tabFields[active] || null);
          const src={}, receiver={};
          for(const input of inputs) if(input.value.trim()) {
            const key=input.name;
            if (allowed && !allowed.has(key)) continue;
            const value=input.type==='number'?nativeValue(key, input.value):input.value.trim();
            if (sourceFields.has(key)) src[key]=value;
            else if (['family','high_margin_mv','low_margin_mv'].includes(key)) receiver[key]=value;
            else if (key==='ripple_mv') {
              const peaks=String(value).split(/[,，]/).map(v=>v.trim()?Number(v):NaN);
              if(peaks.some(x=>!Number.isFinite(x)||x<0)) throw Error('纹波峰值需要非负数。');
              cfg.ripple_mv=peaks;
            } else if(key!=='victim_net') cfg[key]=value;
          }
          if (forSave || active === 'zprofile') {
            const bounds = Array.isArray(cfg.frequency_hz) ? cfg.frequency_hz : null;
            const rangeEdited = [form.elements.f_min_hz, form.elements.f_max_hz]
              .some(field => field.dataset.edited && field.value.trim() !== '');
            if (rangeEdited || (!bounds && cfg.f_min_hz != null && cfg.f_max_hz != null)) {
              cfg.frequency_hz = [cfg.f_min_hz ?? bounds?.[0] ?? 100, cfg.f_max_hz ?? bounds?.[1] ?? 1e9];
            }
            if (Array.isArray(cfg.frequency_hz) && cfg.frequency_hz[0] >= cfg.frequency_hz[1]) {
              throw Error('阻抗与阶跃的终止频率必须大于起始频率。');
            }
            // Keep the imported density exact until the user edits the count.
            // The bridge converts inclusive point counts using pdn_ac rounding.
            const count = form.elements.n_points;
            const importedCount = bounds && cfg.points_per_decade!=null
              ? Math.ceil(Math.log10(bounds[1]/bounds[0])*cfg.points_per_decade)+1 : null;
            if (count.dataset.edited && count.value && count.valueAsNumber!==importedCount) delete cfg.points_per_decade;
            else if (cfg.points_per_decade != null) delete cfg.n_points;
          }
          const includeNoise = forSave || active === 'crosstalk';
          if (includeNoise) {
            if (!form.elements.switch_net.value) cfg.switchers=[];
            if (!form.elements.victim_net.value) delete cfg.victims;
            if(Object.keys(src).length || (cfg.switch_net && cfg.switchers?.length)) {
              cfg.switchers=cfg.switchers||[];
              const first=cfg.switchers[0]||{};
              const net=cfg.switch_net||first.net;
              if(!net) throw Error('请指定开关网络。');
              cfg.switchers[0]={...first,...src,net};
            }
            const victim=form.elements.victim_net.value.trim();
            if(victim) {
              cfg.victims=[...new Set([victim,...(cfg.victims || []).slice(1)])];
              cfg.receivers=cfg.receivers||{};
              cfg.receivers[victim]={...cfg.receivers[victim],...receiver};
            } else if(Object.keys(receiver).length) throw Error('请指定接收网络。');
          } else {
            delete cfg.switchers;
            delete cfg.switch_net;
            delete cfg.victims;
            delete cfg.receivers;
          }
          cfg.intent = {...cfg.intent,...tableIntent(form)};
          if (cfg.ambient_temp_c!=null) cfg.intent.ambient_temp_c=cfg.ambient_temp_c;
          if (cfg.emissivity!=null || cfg.h_conv_w_m2k!=null) {
            cfg.thermal={...cfg.thermal};
            if (cfg.emissivity!=null) cfg.thermal.emissivity=cfg.emissivity;
            if (cfg.h_conv_w_m2k!=null) {
              cfg.thermal.h_conv_top_w_per_m2k=cfg.h_conv_w_m2k;
              cfg.thermal.h_conv_bottom_w_per_m2k=cfg.h_conv_w_m2k;
            }
          }
          const probe=draftIntent.loads.find(row=>row.net===cfg.net && row.refdes===cfg.load_ref);
          if (probe && cfg.current_a!=null) cfg.current_a=probe.current_a;
          return cfg;
        };
        const captureCalcSnapshot = (act) => {
          const fields = [...(tabFields[act] || [])].sort().map(k => {
            const input = /** @type {HTMLInputElement | HTMLSelectElement} */ (form.elements[k]);
            if (input?.validity?.badInput) return [k,'invalid'];
            if (act==='zprofile' && sweepFields.has(k)) return [k,null];
            return [k, input?.type==='number' && input.value ? Number(input.value) : String(input?.value ?? '').trim()];
          });
          let cfgPart = null;
          try {
            cfgPart = config({ forSave: false });
            if (act==='zprofile') cfgPart = effectiveSweep(cfgPart);
          }
          catch (_) { cfgPart = { __raw_adv: String(form.elements.advanced?.value ?? '') }; }
          const swPart = act === 'crosstalk' ? draftSwitchers.map(r => ({
            net: r.net || '', topology: r.topology || '', vin_v: r.vin_v ?? null, vout_v: r.vout_v ?? null,
            current_a: r.current_a ?? null, frequency_hz: r.frequency_hz ?? null, rise_ns: r.rise_ns ?? null,
            fall_ns: r.fall_ns ?? null, phases: r.phases ?? null, qrr_nc: r.qrr_nc ?? null,
            dead_ns: r.dead_ns ?? null, loop_nh: r.loop_nh ?? null,
          })) : [];
          const vicPart = act === 'crosstalk' ? draftVictims.map(r => ({
            net: r.net || '', family: r.family || '', high_margin_mv: r.high_margin_mv ?? '', low_margin_mv: r.low_margin_mv ?? '',
          })) : [];
          let summaryLabel = titles[act] || act;
          if (act === 'crosstalk') {
            const rawFreq = String(form.elements.frequency_hz?.value ?? '').trim();
            const fallbackKhz = draftSwitchers[0]?.frequency_hz != null ? formValue('frequency_hz', draftSwitchers[0].frequency_hz) : '';
            const freqTxt = rawFreq || (fallbackKhz !== '' ? String(fallbackKhz) : '500');
            summaryLabel = freqTxt + ' kHz';
          } else {
            const parts = [form.elements.net?.value, form.elements.load_ref?.value].filter(Boolean);
            if (parts.length) summaryLabel = parts.join(' · ');
          }
          return {
            key: JSON.stringify({ act, profile, fields, swPart, vicPart, cfgPart }),
            summaryLabel,
          };
        };
        const showResult=calc=>{
          main.hidden=false;
          const view=IntegrityView.mount(main,calc.response,item=>{dialog.close();locateTarget(item);},{
            onRecalc:()=>form.requestSubmit(),
          });
          lastCalc={...calc,view};
          last=calc.response;
          jump.hidden=download.disabled=false;
          status.textContent='';
          goTo(main);
        };
        dialog._resetView=()=>{
          clearResult();
          scroll.scrollTop=0;
          for (const drawer of form.querySelectorAll('details')) drawer.open=false;
          const saved=results.get(active);
          if (saved && saved.snapshotKey===captureCalcSnapshot(active).key) showResult(saved);
        };
        const invalidate=()=>{
          supersede();
          status.textContent='';
          runBtn.disabled = false;
          if (lastCalc) {
            const nowSnap = captureCalcSnapshot(active);
            if (nowSnap.key !== lastCalc.snapshotKey) {
              last = null;
              download.disabled = true;
              runBtn.textContent = '重新计算';
              lastCalc.view?.setStale({
                label: lastCalc.summaryLabel,
                message: '参数已变更，以下为上次结果（' + lastCalc.summaryLabel + '）',
              });
            } else {
              last = lastCalc.response;
              download.disabled = false;
              runBtn.textContent = '计算';
              lastCalc.view?.setStale(null);
            }
            return;
          }
          last=null;download.disabled=true;
          runBtn.textContent = '计算';
        };
        const handleFormEdit=(e)=>{
          if (e.target.closest('[data-intent-tables],[data-pi-profile]')) return;
          const key=e.target.name;
          if (!key) return;
          if (e.type === 'change' && ['net','load_ref','source_ref','switch_net','victim_net'].includes(key)) return;
          const type=sourceFields.has(key) ? 'sw' : receiverFields.includes(key) ? 'vic' : '';
          if (key!=='advanced') {
            e.target.dataset.edited='true';
            renderFieldProvenancePills(form);
          }
          if (key==='step_a' || key==='slew_a_per_us') writeDraft(form);
          if (type) {
            const row=(type==='sw' ? draftSwitchers : draftVictims)[0];
            if (row) {
              generated.delete(row);
              if (key==='current_a') {
                estimates.delete(row);
                manualCurrent.add(row);
                previousCurrent.delete(row);
              }
              if (!e.target.value) delete row[key];
              else row[key]=e.target.type==='number'?nativeValue(key,e.target.value):e.target.value;
              writeDraft(form);
            }
            const peer=/** @type {HTMLInputElement | HTMLSelectElement} */ (form.querySelector('[data-'+type+'-i="0"][data-'+type+'-k="'+key+'"]'));
            if (peer) peer.value=e.target.value;
          }
          showSharedInfo(form);
          invalidate();
        };
        form.oninput = handleFormEdit;
        form.addEventListener('change', handleFormEdit);
        bindProfiles(form,invalidate);
        bindDeviceInfo(form);
        dialog._fill=()=>{
          fillConditions(form);
          writeDraft(form);
          renderStructuredIntentTables(form,invalidate);
          showSharedInfo(form);
        };
        const recognize=()=>{
          importDevices(form);
          const f=form.elements, a=projectData.analysis || {};
          for (const key of ['net','load_ref','source_ref','switch_net','victim_net']) {
            if (f[key].dataset.edited) continue;
            const saved=key==='switch_net' ? draftSwitchers[0]?.net : key==='victim_net' ? draftVictims[0]?.net :
              f.net.dataset.edited && a.net!==f.net.value ? '' : a[key];
            setSelection(f[key],saved || '');
          }
          updateFields(form);
          dialog._fill();
          renderAutoBanner();
        };
        const picker=/** @type {HTMLInputElement} */ (form.querySelector('[data-model-files]'));
        /** @type {HTMLButtonElement} */ (dialog.querySelector('[data-import]')).onclick=()=>picker.click();
        const renderStatusError = (err, context, actionCfg) => {
          if (err && (err.cancelled || err.canceled || err.name === 'AbortError')) {
            status.textContent = '';
            return;
          }
          const norm = typeof normalizeError === 'function'
            ? normalizeError(err, context)
            : {
                title: context || '操作未能完成',
                message: '请稍后重试。',
                hints: [],
                detail: String((err && err.message) || err || ''),
                code: '',
                level: 'err',
              };
          if (norm && norm.code === 'CANCELLED') {
            status.textContent = '';
            return;
          }
          const actions = actionCfg && actionCfg.label
            ? [{ label: actionCfg.label, primary: true, dataAction: 'pi-recover' }]
            : [];
          status.innerHTML = EDS.ErrorState(norm, { compact: true, actions });
          if (actionCfg && typeof actionCfg.onClick === 'function') {
            const btn = status.querySelector('[data-error-action="pi-recover"]');
            if (btn) btn.addEventListener('click', actionCfg.onClick);
          }
        };
        const smartFillBtn = /** @type {HTMLButtonElement} */ (dialog.querySelector('[data-pi-smart-fill]'));
        if (smartFillBtn) {
          smartFillBtn.onclick = async () => {
            if (smartFillBtn.disabled || runBtn.disabled || token !== state.boardToken || boardRead !== state.boardReadVersion) return;
            const id=supersede();
            const controller=new AbortController();
            requestController=controller;
            const origText = smartFillBtn.textContent;
            smartFillBtn.disabled = true;
            smartFillBtn.textContent = '智能识别中…';
            try {
              const mergeUnconfirmedRows = (targetList, incomingList, keyFn) => {
                if (!Array.isArray(incomingList)) return;
                const byKey = new Map();
                for (const row of targetList) {
                  if (row) byKey.set(keyFn(row), row);
                }
                for (const inc of incomingList) {
                  if (!inc || typeof inc !== 'object') continue;
                  const k = keyFn(inc);
                  const cur = byKey.get(k);
                  if (!cur) {
                    const copy = JSON.parse(JSON.stringify(inc));
                    copy.confirmed = false;
                    generated.add(copy);
                    targetList.push(copy);
                    byKey.set(k, copy);
                  } else if (!cur.confirmed && !manualCurrent.has(cur)) {
                    for (const [fk, fv] of Object.entries(inc)) {
                      if (fk === 'confirmed' || fv == null || fv === '') continue;
                      if (cur[fk] == null || cur[fk] === '' || generated.has(cur)) {
                        cur[fk] = JSON.parse(JSON.stringify(fv));
                      }
                    }
                  }
                }
              };
              if (pendingLookup) await pendingLookup;
              if (id!==serial || !dialog.open || token!==state.boardToken || boardRead!==state.boardReadVersion) return;
              const body={board_token:token, action:'autofill', intent:tableIntent(form)};
              const opts={signal:controller.signal};
              let reply;
              try {
                reply=await bridgeRequest('/api/v1/integrity','POST',body,opts);
              } catch (err) {
                // Only older engines lacking this action need the hydrate alias.
                if (controller.signal.aborted || id!==serial || !dialog.open ||
                    token!==state.boardToken || boardRead!==state.boardReadVersion ||
                    !([404,405].includes(err.httpStatus) ||
                      (err.httpStatus===400 && /unknown analysis|unknown action|unsupported action/i.test(err.message)))) throw err;
                reply=await bridgeRequest('/api/v1/integrity','POST',{...body,action:'hydrate'},opts);
              }
              if (id!==serial || !dialog.open || token !== state.boardToken || boardRead !== state.boardReadVersion) return;
              const hydrated = (reply && reply.draft_intent && typeof reply.draft_intent === 'object')
                ? reply.draft_intent
                : (reply && reply.intent && typeof reply.intent === 'object' ? reply.intent : {});
              const hydAnalysis = Object.assign({}, hydrated.analysis || {}, reply?.analysis || {});
              const provPayload = reply?.autofill_provenance || hydrated.autofill_provenance || hydAnalysis.autofill_provenance;
              if (provPayload) hydAnalysis.autofill_provenance = provPayload;
              const vicPayload = Array.isArray(reply?.victim_candidates)
                ? reply.victim_candidates
                : (Array.isArray(hydrated.victim_candidates) ? hydrated.victim_candidates : hydAnalysis.victim_candidates);
              if (Array.isArray(vicPayload)) hydAnalysis.victim_candidates = vicPayload;
              const swPayload = Array.isArray(reply?.switchers)
                ? reply.switchers
                : (Array.isArray(hydrated.switchers) ? hydrated.switchers : hydAnalysis.switchers);
              if (Array.isArray(swPayload)) hydAnalysis.switchers = swPayload;
              projectData = {
                ...projectData,
                ...hydrated,
                analysis: { ...(projectData.analysis || {}), ...hydAnalysis },
              };
              const regList = Array.isArray(reply?.regulators) ? reply.regulators : hydrated.regulators;
              const loadList = Array.isArray(reply?.loads) ? reply.loads : hydrated.loads;
              const linkList = Array.isArray(reply?.series_links) ? reply.series_links : hydrated.series_links;
              const capModels = (reply?.models && reply.models.capacitors) || (hydrated.models && hydrated.models.capacitors);
              mergeUnconfirmedRows(draftIntent.regulators, regList, r => (r.refdes || '') + '|' + (r.output_net || ''));
              mergeUnconfirmedRows(draftIntent.loads, loadList, l => (l.refdes || '') + '|' + (l.net || ''));
              mergeUnconfirmedRows(draftIntent.series_links, normalizeSeriesLinks(linkList), s => (s.refdes || '') + '|' + (s.output_net || ''));
              if (capModels && typeof capModels === 'object') {
                draftIntent.models.capacitors ||= {};
                for (const [cref, cmod] of Object.entries(capModels)) {
                  if (!Object.hasOwn(draftIntent.models.capacitors, cref) && !omitted.has('cap:' + cref)) {
                    const copy = JSON.parse(JSON.stringify(cmod));
                    generated.add(copy);
                    draftIntent.models.capacitors[cref] = copy;
                  }
                }
              }
              if (Array.isArray(hydAnalysis.switchers)) {
                mergeUnconfirmedRows(draftSwitchers, hydAnalysis.switchers, sw => sw.net || '');
              }
              if (Array.isArray(hydAnalysis.victim_candidates)) {
                mergeUnconfirmedRows(draftVictims, hydAnalysis.victim_candidates, v => v.net || '');
              }
              recognize();
              invalidate();
              status.textContent = '已完成智能识别与自动填写（已保留所有手动编辑及已核对参数）。';
              goTo(form);
            } catch (err) {
              if (id===serial && dialog.open) {
                if (controller.signal.aborted) { status.textContent = ''; return; }
                renderStatusError(err, '智能识别与自动填写失败', {
                  label: '重试智能识别',
                  onClick: () => smartFillBtn.click(),
                });
              }
            } finally {
              if (requestController===controller) requestController=null;
              smartFillBtn.disabled = false;
              smartFillBtn.textContent = origText;
            }
          };
        }
        picker.onchange=async()=>{
          if(!picker.files.length || token!==state.boardToken) return;
          // Import supersedes an in-flight solve, including when the file fails to parse.
          if (runBtn.disabled) invalidate();
          const id=supersede();
          const controller=new AbortController();
          requestController=controller;
          try {
            const cfg=parseAdvancedJson(form);
            const input=Array.from(picker.files);
            if(input.length>128||input.reduce((n,f)=>n+f.size,0)>8*1024*1024) throw Error('单次最多导入 128 个文件，共 8 MiB。');
            const files=await Promise.all(input.map(async f=>({name:f.name,text:await f.text()})));
            if(id!==serial) return;
            const reply=await bridgeRequest('/api/v1/integrity','POST',{board_token:token,action:'hydrate',intent:cfg.intent,files},{signal:controller.signal});
            if(id!==serial || token!==state.boardToken || reply.board_token!==token) return;
            const {analysis,...intent}=reply.intent;
            draftIntent = {
              regulators: Array.isArray(intent.regulators) ? JSON.parse(JSON.stringify(intent.regulators)) : [],
              loads: Array.isArray(intent.loads) ? JSON.parse(JSON.stringify(intent.loads)) : [],
              series_links: normalizeSeriesLinks(Array.isArray(intent.series_links) ? JSON.parse(JSON.stringify(intent.series_links)) : []),
              models: intent.models && typeof intent.models === 'object' ? JSON.parse(JSON.stringify(intent.models)) : {},
            };
            projectData={...intent,analysis:{...projectData.analysis,...analysis}};
            form.elements.advanced.value=JSON.stringify({...cfg,...analysis,intent},null,2);
            syncFormFromConfig(form, projectData.analysis);
            recognize();
            const tblDrawer = /** @type {HTMLDetailsElement} */ (form.querySelector('[data-intent-drawer]'));
            if (tblDrawer) tblDrawer.open = true;
            invalidate();
            status.textContent='已导入 '+files.length+' 个文件。请核对电源树器件表，保存后写入工程。';
            tblDrawer.scrollIntoView({block:'start'});
            EpTelemetry.trackPrimaryAction('physics','integrity_import');
          } catch(err) {
            if (id===serial) {
              if (controller.signal.aborted) { status.textContent = ''; return; }
              renderStatusError(err, '导入电源树文件失败', {
                label: '重新选择文件',
                onClick: () => picker.click(),
              });
            }
          }
          finally {
            if (requestController===controller) requestController=null;
            picker.value='';
          }
        };
        const renderAutoBanner=()=>{
          const banner=/** @type {HTMLElement} */ (form.querySelector('[data-auto-banner]'));
          banner.hidden=false;
          banner.innerHTML='<span class="pi-auto-banner-msg"></span><button type="button">恢复工程默认配置</button>';
          banner.firstChild.textContent = topology
            ? '已识别 '+choices.nets.length+' 个网络、'+choices.refs.length+' 个位号。器件表已自动填入，悬停位号或类型查看详情。'
            : '当前使用工程电源树。'+(topology === null ? '拓扑暂不可用，可点击「更新识别」重试。' : '正在读取板级拓扑…');
          const refresh=document.createElement('button');
          refresh.type='button';
          refresh.textContent='更新识别';
          refresh.dataset.piRefresh='';
          refresh.onclick=()=>dialog._lookup(true);
          banner.appendChild(refresh);
          banner.querySelector('button').onclick=()=>{dialog._defaults(); invalidate();};
        };
        form.elements.net.onchange=()=>{
          form.elements.net.dataset.auto=String(!form.elements.net.value);
          for (const el of [form.elements.load_ref,form.elements.source_ref]) {
            delete el.dataset.auto;
            delete el.dataset.edited;
            el.value='';
          }
          updateFields(form);
          dialog._fill();
          invalidate();
        };
        for (const el of [form.elements.load_ref,form.elements.source_ref]) el.onchange=()=>{
          el.dataset.auto=String(!el.value);
          dialog._fill();
          invalidate();
        };
        dialog._defaults=()=>{
          projectIntent=state.intentData;
          projectData=projectIntent || {};
          omitted.clear();
          profile='auto';
          const {regulators=[],loads=[],series_links=[],models={},analysis={}}=state.intentData||{};
          draftIntent=JSON.parse(JSON.stringify({regulators:regulators || [],loads:loads || [],series_links:normalizeSeriesLinks(series_links),models:models || {}}));
          form.reset();
          for (const drawer of form.querySelectorAll('details')) drawer.open=false;
          for (const el of /** @type {NodeListOf<HTMLElement>} */ (form.querySelectorAll('[data-auto],[data-edited]'))) {
            delete el.dataset.auto;
            delete el.dataset.edited;
          }
          form.elements.advanced.value=JSON.stringify({...analysis,intent:draftIntent},null,2);
          syncFormFromConfig(form,analysis);
          recognize();
        };
        const loadTopology=async(refresh)=>{
          if (refresh && (runBtn.disabled || smartFillBtn?.disabled)) return;
          const id=++lookupId, board=token, read=state.boardReadVersion, intent=state.intentData;
          const button=/** @type {HTMLButtonElement} */ (form.querySelector('[data-pi-refresh]'));
          if (button) { button.disabled=true; button.textContent='识别中…'; }
          let result;
          try { result=await TopologyWorkbench.forIntegrity(board, refresh); }
          catch (_) { result=null; }
          if (id!==lookupId || board!==state.boardToken || board!==token) return;
          if (read!==state.boardReadVersion || intent!==state.intentData) {
            renderAutoBanner();
            return;
          }
          if (result && result===topology && !refresh) { renderAutoBanner(); return; }
          if (!result && topology && refresh) {
            renderAutoBanner();
            form.querySelector('.pi-auto-banner-msg').textContent='识别更新失败，已保留上次结果，请重试。';
            return;
          }
          topology=result;
          recognize();
          if (lastCalc || refresh || runBtn.disabled) invalidate();
        };
        dialog._lookup=(refresh=false)=>{
          if (pendingLookup) return pendingLookup;
          const work=loadTopology(refresh).finally(()=>{
            if (pendingLookup===work) pendingLookup=null;
          });
          pendingLookup=work;
          return work;
        };
        dialog._renderAutoBanner=renderAutoBanner;
        /** @type {HTMLButtonElement} */ (dialog.querySelector('[data-close]')).onclick=()=>dialog.close();
        dialog.onclose=()=>{
          if (dialog.open) return;
          supersede();
          forgetLookup();
          clearResult();
        };
        /** @type {NodeListOf<HTMLButtonElement>} */ (dialog.querySelectorAll('[data-analysis]')).forEach(el=>el.onclick=()=>open(el.dataset.analysis));
        /** @type {HTMLButtonElement} */ (dialog.querySelector('[data-save]')).onclick=async()=>{
          if(token!==state.boardToken || boardRead!==state.boardReadVersion) return;
          const id=serial;
          const saveBtn = /** @type {HTMLButtonElement} */ (dialog.querySelector('[data-save]'));
          try {
            const {intent={},...analysis}=config({ forSave: true });
            AppStore.patchIntent({
              intentData: { ...state.intentData, ...intent, schema_version: '0.2', analysis },
              intentDirty: true,
            });
            if (saveBtn) saveBtn.disabled = true;
            await saveIntentToBridge();
            if (saveBtn) {
              const orig = saveBtn.textContent;
              saveBtn.textContent = '已保存 ✓';
              setTimeout(() => { saveBtn.textContent = orig; }, 1800);
            }
            EpTelemetry.trackPrimaryAction('physics','integrity_save');
            if (id===serial && dialog.open && active) {
              form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event('submit', { cancelable: true }));
            }
          } catch(e) {
            if (id===serial) {
              renderStatusError(e, '保存电源配置失败', {
                label: '重试保存',
                onClick: () => saveBtn?.click(),
              });
            }
          }
          finally { if (saveBtn) saveBtn.disabled = false; }
        };
        download.onclick=()=>{
          if (!last||token!==state.boardToken) return;
          const blob=new Blob([EpWatermark.weaveStructuredJson(JSON.stringify(last))],{type:'application/json'});
          const a=document.createElement('a');
          a.href=URL.createObjectURL(blob);a.download=active+'.json';a.click();
          setTimeout(()=>URL.revokeObjectURL(a.href),1000);
          EpTelemetry.track('artifact.export',{ws:'physics',format:'json'});
        };
        let checkingSerial=null;
        form.onsubmit=async e=>{
          e.preventDefault();
          if (token!==state.boardToken || boardRead!==state.boardReadVersion) {dialog.close();return;}
          if (runBtn.disabled || smartFillBtn?.disabled) return;
          // Do not build a request from half-populated fields. A later topology
          // response used to invalidate a running solve and re-enable the button.
          if (pendingLookup) {
            const waiting=serial;
            await pendingLookup;
            if (waiting!==serial || !dialog.open || runBtn.disabled || smartFillBtn?.disabled ||
                token!==state.boardToken || boardRead!==state.boardReadVersion) return;
          }
          if (checkingSerial===serial) return;
          const beforeGuard=serial;
          let cfg;
          try {
            cfg=config({ forSave: false });
          } catch(err) {
            const isSyntax = err instanceof SyntaxError;
            renderStatusError(err, '参数校验未通过', {
              label: isSyntax ? '定位高级配置' : '检查表单参数',
              onClick: () => {
                if (isSyntax) {
                  form.elements.advanced.closest('details').open = true;
                  form.elements.advanced.focus();
                } else {
                  goTo(form);
                }
              },
            });
            if (isSyntax) {
              form.elements.advanced.closest('details').open=true;
              form.elements.advanced.focus();
            } else goTo(form);
            return;
          }
          checkingSerial=beforeGuard;
          let guard;
          try {
            guard = await PerformanceGuard.confirmBeforeSolve({
              taskLabel: '电源完整性分析（' + (titles[active] || active) + '）',
              dxMm: cfg && cfg.dx_mm,
              triggerSource: 'manual',
              onResume: () => {
                if (beforeGuard===serial && dialog.open) {
                  form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event('submit', { cancelable: true }));
                }
              },
            });
          } catch (err) {
            if (beforeGuard===serial) {
              renderStatusError(err, '启动电源完整性求解失败', {
                label: '重试求解',
                onClick: () => {
                  if (dialog.open) {
                    form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event('submit', { cancelable: true }));
                  }
                },
              });
            }
            return;
          } finally {
            if (checkingSerial===beforeGuard) checkingSerial=null;
          }
          if (beforeGuard!==serial || !dialog.open || token!==state.boardToken || boardRead!==state.boardReadVersion) return;
          if (!guard.allowed) {
            status.textContent='已暂缓求解：大型工程未启动计算，准备好后可点击「计算」或「重新发起求解」。';
            return;
          }
          const endPerfTask = PerformanceGuard.beginPerfTask(guard);
          const id=supersede();
          const controller=new AbortController();
          requestController=controller;
          results.delete(active);
          // Recalculating from a plot must not leave the viewport at the last
          // row of a long device table. Keep the edit position for form submits.
          if (!main.hidden && scroll.scrollTop >= main.offsetTop - 1) goTo(form);
          clearResult();
          runBtn.disabled=true;
          runBtn.textContent=guard.performanceMode ? '性能模式 · 计算中…' : '计算中…';
          EpTelemetry.trackPrimaryAction('physics','integrity_run');
          try {
            const reqPayload = PerformanceGuard.applyPayload({board_token:token,action:active,config:cfg}, guard);
            const response=await bridgeRequest(
              '/api/v1/integrity',
              'POST',
              reqPayload,
              PerformanceGuard.mergeRequestOptions({timeoutMs:180000,signal:controller.signal}, guard)
            );
            if(id!==serial || !dialog.open || token!==state.boardToken || boardRead!==state.boardReadVersion || response.board_token!==token) return;
            const respProv = response.autofill_provenance || response.analysis?.autofill_provenance;
            const respVictims = Array.isArray(response.victim_candidates)
              ? response.victim_candidates
              : (Array.isArray(response.analysis?.victim_candidates) ? response.analysis.victim_candidates : null);
            if (respProv || respVictims) {
              projectData = {
                ...projectData,
                analysis: {
                  ...(projectData.analysis || {}),
                  ...(respProv ? { autofill_provenance: respProv } : {}),
                  ...(respVictims ? { victim_candidates: respVictims } : {}),
                },
              };
              renderFieldProvenancePills(form);
            }
            if (active==='crosstalk' && !cfg.victims?.length && !draftVictims.length) {
              // A signal in the directory alone is not evidence of noise coupling.
              const scanned=new Set((response.noise?.sources || []).flatMap(s=>(s.victims || []).map(v=>v.net)));
              for (const net of scanned) {
                if (!net || omitted.has(identity('vic',{net}))) continue;
                const row={...cfg.receivers?.[net],net};
                generated.add(row);
                draftVictims.push(row);
              }
              if (draftVictims.length) {
                delete form.elements.victim_net.dataset.auto;
                choices=boardChoices();
                updateFields(form);
                dialog._fill();
              }
            }
            const snap = captureCalcSnapshot(active);
            const calc={snapshotKey:snap.key,summaryLabel:snap.summaryLabel,response};
            showResult(calc);
            results.set(active,calc);
          } catch(err) {
            if (id===serial) {
              clearResult();
              if (controller.signal.aborted || err?.cancelled || err?.canceled || err?.name === 'AbortError') {
                status.textContent = '';
                return;
              }
              const mappedMsg = solveError(err);
              const solveErrInput = mappedMsg && mappedMsg !== (err && err.message)
                ? Object.assign({}, err, { user_message: mappedMsg })
                : err;
              renderStatusError(solveErrInput, '电源完整性求解失败', {
                label: '重试求解',
                onClick: () => {
                  if (dialog.open) {
                    form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event('submit', { cancelable: true }));
                  }
                },
              });
            }
          }
          finally {
            if (requestController===controller) requestController=null;
            endPerfTask();
            if(id===serial) {
              runBtn.disabled=false;
              runBtn.textContent='计算';
            }
          }
        };
      }
      if (token!==state.boardToken || boardRead!==state.boardReadVersion || (!dialog.open && projectIntent!==state.intentData)) {
        forgetLookup();
        token=state.boardToken;
        boardRead=state.boardReadVersion;
        topology=undefined;
        results.clear();
        dialog._defaults();
      }
      active=action;
      supersede();
      /** @type {NodeListOf<HTMLButtonElement>} */ (dialog.querySelectorAll('[data-analysis]')).forEach(el=>el.setAttribute('aria-pressed',String(action===el.dataset.analysis)));
      /** @type {NodeListOf<HTMLFieldSetElement>} */ (dialog.querySelectorAll('fieldset[data-tabs]')).forEach(group=>{
        group.hidden=group.disabled=!group.dataset.tabs.split(' ').includes(action);
      });
      if (dialog._renderAutoBanner) dialog._renderAutoBanner();
      showSharedInfo(dialog.querySelector('form'));
      const opening=!dialog.open;
      if (opening) dialog.showModal();
      dialog._resetView();
      if (opening || topology===undefined) dialog._lookup();
      EpTelemetry.trackPrimaryAction('physics','integrity_'+action);
    }
    document.addEventListener('click',e=>{
      if (!(e.target instanceof Element)) return;
      const target=e.target.closest('[data-integrity-open]');
      if(target instanceof HTMLElement) {
        open(target.dataset.integrityOpen);
        if (target.dataset.integrityFocus === 'models' && dialog) {
          const tblDrawer = /** @type {HTMLDetailsElement | null} */ (dialog.querySelector('[data-intent-drawer]'));
          if (tblDrawer) tblDrawer.open = true;
          const importBtn = /** @type {HTMLButtonElement | null} */ (dialog.querySelector('[data-import]'));
          if (importBtn && typeof importBtn.focus === 'function') {
            importBtn.focus({ preventScroll: false });
          }
        }
      }
    });
    if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
      Bus.on('context', () => {
        if (!dialog || !dialog.open) return;
        if (token!==state.boardToken || boardRead!==state.boardReadVersion) {
          supersede();
          forgetLookup();
          dialog.close();
          return;
        }
        if (!lastCalc || !state.boardDirty) return;
        last = null;
        const dlBtn = /** @type {HTMLButtonElement} */ (dialog.querySelector('[data-export]'));
        const rBtn = dialog.querySelector('.pi-run');
        if (dlBtn) dlBtn.disabled = true;
        if (rBtn) rBtn.textContent = '重新计算';
        lastCalc.view?.setStale({
          label: lastCalc.summaryLabel,
          message: '画布已变更，请先在主界面同步 PCB，再重新计算。',
        });
      });
    }
    if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
      EpConfigBus.registerHandler('integrity', {
        domains: ['power_intent', 'design_rules'],
        isActive: () => Boolean(dialog && dialog.open),
        onInvalidate: () => {
          forgetLookup();
          topology=undefined;
          supersede();
          results.clear();
          last = null;
          lastCalc = null;
          if (dialog) dialog._resetView();
        },
        onReload: async () => {
          if (!dialog || !dialog.open || token !== state.boardToken) return;
          const form = dialog.querySelector('form');
          if (form) {
            dialog._defaults();
            await dialog._lookup();
            // Reloading project settings refreshes the draft. Only an explicit
            // calculation or save should start a new full-board solve.
          }
        },
      });
    }
  })();
