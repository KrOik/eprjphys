  // ===== Power-Intent v0.2 Rules Editor (Normalization, Draft, Bridge I/O, View) =====
  // Manages power-intent.yaml v0.2 visual tables, industry presets, PCB smart-fill,
  // canonical serialization, and concurrent-safe / board-scoped bridge persistence.
  const ManifestRulesIntent = (() => {
    const DEFAULT_REGULATOR_KINDS = [
      { value: 'source', label: '外部电源输入 (source)' },
      { value: 'ldo', label: '线性稳压器 (ldo)' },
      { value: 'switcher', label: '开关电源 (switcher)' },
      { value: 'isolated', label: '隔离电源 (isolated)' },
    ];

    const PRESET_TAB_META = {
      rails: { category: 'rails', arrKey: 'rails', addBtnId: 'btnPiAddRail' },
      devices: { category: 'devices', arrKey: 'devices', addBtnId: 'btnPiAddDev' },
      regulators: { category: 'regulators', arrKey: 'regulators', addBtnId: 'btnPiAddReg' },
      loads: { category: 'loads', arrKey: 'loads', addBtnId: 'btnPiAddLoad' },
      series: { category: 'series_links', arrKey: 'series_links', addBtnId: 'btnPiAddSeries' },
      caps: { category: 'capacitors', arrKey: '_capRows', addBtnId: 'btnPiAddCap' },
    };

    let intentDraft = null;
    let intentYamlText = '';
    let intentDirty = false;
    let intentYamlMode = false;
    let intentSubTab = 'rails';
    let intentEditVersion = 0;
    let intentLoadGen = 0;
    let smartFillGen = 0;
    let intentSaveInFlight = null;

    const presetUiState = {
      rails: { filter: '', selectedId: '' },
      devices: { filter: '', selectedId: '' },
      regulators: { filter: '', selectedId: '' },
      loads: { filter: '', selectedId: '' },
      series: { filter: '', selectedId: '' },
      caps: { filter: '', selectedId: '' },
    };

    function getStateSafe() {
      return typeof state !== 'undefined' && state ? state : null;
    }

    function esc(s) {
      if (typeof escapeHtml === 'function') return escapeHtml(s);
      return String(s == null ? '' : s)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }

    function notifyBanner(msg, level) {
      if (typeof showBanner === 'function') showBanner(msg, level);
    }

    function deepClone(obj) {
      try {
        return JSON.parse(JSON.stringify(obj));
      } catch (_e) {
        return obj;
      }
    }

    function snapshotBoardContext() {
      const st = getStateSafe();
      return {
        boardToken: (st && st.boardToken) || '',
        bridgeGeneration: (st && st.bridgeGeneration) || 0,
        repoRoot: (st && st.vcs && st.vcs.repoRoot) || '',
        boardPath: (st && st.vcs && st.vcs.boardPath) || '',
      };
    }

    function isSameBoardContext(snap) {
      const cur = snapshotBoardContext();
      return (
        cur.boardToken === snap.boardToken &&
        cur.bridgeGeneration === snap.bridgeGeneration &&
        cur.repoRoot === snap.repoRoot &&
        cur.boardPath === snap.boardPath
      );
    }

    function markIntentDirty() {
      intentDirty = true;
      intentEditVersion += 1;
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
        out.heatsink_rth_c_per_w != null ? out.heatsink_rth_c_per_w : out.heatsink_theta_sa_c_per_w,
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
      const st = getStateSafe();
      const src = (st && st.intentData && typeof st.intentData === 'object') ? deepClone(st.intentData) : {};
      const canonicalAmb = typeof getActiveDesignRules === 'function'
        ? Number(getActiveDesignRules()?.ambientTempC)
        : NaN;
      intentDraft = {
        schema_version: src.schema_version || '0.2',
        ambient_temp_c: Number.isFinite(canonicalAmb) ? canonicalAmb : (src.ambient_temp_c != null ? Number(src.ambient_temp_c) : 25.0),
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
      intentLoadGen += 1;
      smartFillGen += 1;
      intentDraft = null;
      intentDirty = false;
      intentYamlMode = false;
      intentYamlText = '';
    }

    async function loadIntentYamlFromBridge() {
      const st = getStateSafe();
      if (!st || !st.connected || !st.boardToken || typeof bridgeRequest !== 'function') return;
      const reqGen = ++intentLoadGen;
      const startCtx = snapshotBoardContext();
      const startEditVer = intentEditVersion;
      try {
        const resp = await bridgeRequest('/api/v1/intent', 'POST', {
          board_token: st.boardToken,
          repo_root: (st.vcs && st.vcs.repoRoot) || undefined,
          board_path: (st.vcs && st.vcs.boardPath) || undefined,
          action: 'read',
        }, { timeoutMs: 12000 });
        if (reqGen !== intentLoadGen || !isSameBoardContext(startCtx)) return;
        if (intentEditVersion === startEditVer) {
          if (resp && resp.intent && typeof resp.intent === 'object') {
            st.intentData = resp.intent;
            intentDraft = null;
            ensureIntentDraft();
          }
          if (resp && typeof resp.yaml_text === 'string') {
            intentYamlText = resp.yaml_text;
          }
        }
      } catch (_e) {
        // Fallback to state.intentData
      }
    }

    async function executeIntentSaveOnce() {
      const st = getStateSafe();
      if (!intentDirty) return { saved: false, changedDomains: [] };
      const savedVersion = intentEditVersion;
      const wasYaml = Boolean(intentYamlMode);
      const startCtx = snapshotBoardContext();
      const payload = {
        board_token: (st && st.boardToken) || undefined,
        repo_root: (st && st.vcs && st.vcs.repoRoot) || undefined,
        board_path: (st && st.vcs && st.vcs.boardPath) || undefined,
        save: true,
      };
      if (st && st.intentPath) payload.intent_path = st.intentPath;
      if (wasYaml && intentYamlText.trim()) {
        payload.yaml_text = intentYamlText;
      } else {
        payload.intent = buildCanonicalIntentForSave(ensureIntentDraft());
      }
      if (!st || !st.connected || typeof bridgeRequest !== 'function') {
        if (st && intentDraft) {
          st.intentData = payload.intent ? deepClone(payload.intent) : buildCanonicalIntentForSave(intentDraft);
          st.intentDirty = false;
        }
        if (intentEditVersion === savedVersion) intentDirty = false;
        return { saved: true, offline: true, changedDomains: ['power_intent'] };
      }
      const resp = await bridgeRequest('/api/v1/intent', 'POST', payload, { timeoutMs: 15000 });
      if (!isSameBoardContext(startCtx)) {
        if (intentEditVersion === savedVersion) {
          intentDirty = false;
          intentDraft = null;
        }
        return { saved: true, stale: true, changedDomains: ['power_intent'] };
      }
      const noNewerEdits = intentEditVersion === savedVersion;
      if (noNewerEdits) {
        if (resp && resp.intent) {
          st.intentData = resp.intent;
          intentDraft = null;
          ensureIntentDraft();
        } else if (intentDraft) {
          st.intentData = payload.intent ? deepClone(payload.intent) : buildCanonicalIntentForSave(intentDraft);
        }
        if (resp && resp.path) st.intentPath = resp.path;
        if (resp && typeof resp.yaml_text === 'string') intentYamlText = resp.yaml_text;
        st.intentSource = resp && resp.saved_path ? 'file' : (st.intentPath ? 'file' : 'memory');
        st.intentDirty = false;
        intentDirty = false;
      }
      if (typeof updateIntentToggleLabel === 'function') updateIntentToggleLabel();
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
        EpTelemetry.track('rules.intent_save', { mode: wasYaml ? 'raw_yaml' : 'visual' });
      }
      return { saved: true, changedDomains: ['power_intent'] };
    }

    async function saveIntentIfDirty() {
      if (intentSaveInFlight) {
        const firstRes = await intentSaveInFlight;
        if (!intentDirty) return firstRes;
      }
      if (!intentDirty) return { saved: false, changedDomains: [] };
      const pending = (async () => {
        let lastRes = { saved: false, changedDomains: [] };
        while (intentDirty) {
          const prevVer = intentEditVersion;
          lastRes = await executeIntentSaveOnce();
          if (intentEditVersion === prevVer) break;
        }
        return lastRes;
      })();
      intentSaveInFlight = pending;
      try {
        return await pending;
      } finally {
        if (intentSaveInFlight === pending) intentSaveInFlight = null;
      }
    }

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
      const st = getStateSafe();
      const ui = presetUiState[subTab] || { filter: '', selectedId: '' };
      const hasBoard = Boolean(st && st.boardToken);
      return (
        '<div class="jlc-mf-preset-bar" data-preset-tab="' + esc(subTab) + '">' +
          edsFormField({
            id: 'piPresetFilter',
            type: 'search',
            className: 'jlc-mf-cell-mid jlc-mf-preset-filter',
            label: '筛选标准预设',
            srOnly: true,
            placeholder: '筛选型号/封装/标准/电压…',
            value: ui.filter || '',
          }) +
          '<select class="jlc-rules-unit-select jlc-mf-preset-select" id="piPresetSelect" aria-label="选择标准预设"></select>' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-primary jlc-mf-preset-btn" id="btnPiApplyPreset">+ 套用预设添加</button>' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary jlc-mf-preset-btn" id="' + meta.addBtnId + '">+ 自定义添加</button>' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary jlc-mf-preset-btn" id="btnPiSmartFillFromPcb"' + (hasBoard ? '' : ' disabled') + ' title="' + (hasBoard ? '只补齐未确认项，保留已确认行。' : '同步 PCB 后可自动补齐。') + '">从 PCB 自动补齐</button>' +
        '</div>' +
        '<div class="jlc-mf-preset-info" id="piPresetInfo" style="display:none;"></div>'
      );
    }

    function edsFormField(opts) {
      if (typeof EDS !== 'undefined' && EDS && typeof EDS.FormField === 'function') {
        return EDS.FormField(opts);
      }
      const o = opts || {};
      const id = o.id || '';
      const cls = [o.srOnly ? 'sr-only' : '', o.labelClass || ''].filter(Boolean).join(' ');
      const attrs = [
        o.type ? 'type="' + esc(o.type) + '"' : 'type="text"',
        id ? 'id="' + esc(id) + '"' : '',
        o.className ? 'class="' + esc(o.className) + '"' : '',
        o.style ? 'style="' + esc(o.style) + '"' : '',
        o.placeholder ? 'placeholder="' + esc(o.placeholder) + '"' : '',
        o.value != null ? 'value="' + esc(o.value) + '"' : '',
      ].filter(Boolean).join(' ');
      return '<label' + (cls ? ' class="' + esc(cls) + '"' : '') + (id ? ' for="' + esc(id) + '"' : '') + '>' + esc(o.label || '') + '</label>' +
        '<input ' + attrs + ' />';
    }

    function edsTableControl(opts) {
      if (typeof EDS !== 'undefined' && EDS && typeof EDS.TableControl === 'function') {
        return EDS.TableControl(opts);
      }
      const o = opts || {};
      const aria = o.label || [o.rowLabel, o.colLabel].filter(Boolean).join(' - ');
      const extra = Object.entries(o.attrs || {}).map(([k, v]) =>
        v === true ? k : (v == null || v === false ? '' : k + '="' + esc(v) + '"'),
      ).filter(Boolean);
      const attrs = [
        o.tag === 'select' ? '' : ('type="' + esc(o.type || 'text') + '"'),
        o.id ? 'id="' + esc(o.id) + '"' : '',
        o.className ? 'class="' + esc(o.className) + '"' : '',
        o.step != null ? 'step="' + esc(o.step) + '"' : '',
        o.min != null ? 'min="' + esc(o.min) + '"' : '',
        o.max != null ? 'max="' + esc(o.max) + '"' : '',
        o.placeholder ? 'placeholder="' + esc(o.placeholder) + '"' : '',
        aria ? 'aria-label="' + esc(aria) + '"' : '',
        o.tag !== 'select' && o.value != null ? 'value="' + esc(o.value) + '"' : '',
        ...extra,
      ].filter(Boolean).join(' ');
      if (o.tag === 'select') return '<select ' + attrs + '>' + (o.optionsHtml || '') + '</select>';
      return '<input ' + attrs + ' />';
    }

    async function smartFillIntentTabFromPcb(subTab, pane, ctx) {
      const st = getStateSafe();
      if (!st || !st.boardToken) {
        notifyBanner('同步 PCB 后可自动补齐。', 'warn');
        return;
      }
      const reqGen = ++smartFillGen;
      const startCtx = snapshotBoardContext();
      const intent = ensureIntentDraft();
      let srcIntent = st.intentData && typeof st.intentData === 'object' ? deepClone(st.intentData) : null;
      try {
        if (typeof bridgeRequest === 'function' && st.connected !== false) {
          const resp = await bridgeRequest('/api/v1/intent?board_token=' + encodeURIComponent(st.boardToken), 'GET', null, { timeoutMs: 15000 });
          if (reqGen !== smartFillGen || !isSameBoardContext(startCtx)) return;
          if (resp && resp.intent && typeof resp.intent === 'object') {
            srcIntent = resp.intent;
          }
        }
      } catch (_e) { /* fall back to cached state.intentData */ }
      if (reqGen !== smartFillGen || !isSameBoardContext(startCtx)) return;
      if (!srcIntent) {
        notifyBanner('未获取到当前 PCB 自动识别数据。', 'warn');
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
        changed = mergeList(intent.rails, srcIntent.rails || st.rails || [], (r) => String(r.net || '').trim(), normalizeRailRow);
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
        markIntentDirty();
        if (pane) renderIntentView(pane, ctx);
        notifyBanner('已补齐 ' + changed + ' 处参数，已确认项保持不变。', 'ok');
      } else {
        notifyBanner('当前标签页未发现新的可补全项（已有确认项均已保留）。', 'info');
      }
    }

    function renderIntentView(pane, ctx) {
      const c = ctx && typeof ctx === 'object' ? ctx : {};
      const regulatorKinds = Array.isArray(c.REGULATOR_KINDS) ? c.REGULATOR_KINDS : DEFAULT_REGULATOR_KINDS;
      const attachChoices = typeof c.attachBoardChoices === 'function'
        ? c.attachBoardChoices
        : (typeof ManifestRulesViews !== 'undefined' && ManifestRulesViews && typeof ManifestRulesViews.attachBoardChoices === 'function'
            ? ManifestRulesViews.attachBoardChoices
            : () => {});

      const intent = ensureIntentDraft();
      const metaPair = {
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
      }[intentSubTab] || ['电源轨', ''];
      const [title, hint] = metaPair;

      let bodyHtml = '';
      if (intentYamlMode) {
        bodyHtml =
          '<div class="jlc-rules-form-row">' +
            '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnPiYamlCopy">复制配置</button>' +
          '</div>' +
          '<div data-eds-tech>' +
            '<textarea id="piYamlTextarea" class="jlc-mf-yaml-area mono" spellcheck="false" aria-label="电源意图文本配置">' + esc(intentYamlText || '') + '</textarea>' +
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
              : intent.rails.map((r, i) => {
                  const rowLbl = r.net || ('电源轨 #' + (i + 1));
                  return '<tr>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-mid mono', rowLabel: rowLbl, colLabel: '网络', value: r.net || '', attrs: { 'data-pi-arr': 'rails', 'data-i': i, 'data-k': 'net' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '0.05', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '标称电压(V)', value: r.nominal_voltage_v != null ? r.nominal_voltage_v : '', attrs: { 'data-pi-arr': 'rails', 'data-i': i, 'data-k': 'nominal_voltage_v', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '0.1', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '最大电流(A)', value: r.max_current_a != null ? r.max_current_a : '', attrs: { 'data-pi-arr': 'rails', 'data-i': i, 'data-k': 'max_current_a', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '1', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '最大压降(mV)', value: r.max_ir_drop_mv != null ? r.max_ir_drop_mv : '', attrs: { 'data-pi-arr': 'rails', 'data-i': i, 'data-k': 'max_ir_drop_mv', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-mid mono', rowLabel: rowLbl, colLabel: '回流地网', value: r.return_gnd_net || '', attrs: { 'data-pi-arr': 'rails', 'data-i': i, 'data-k': 'return_gnd_net' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-mid', rowLabel: rowLbl, colLabel: '去耦电容', value: (r.decoupling_cap_refs || []).join(', '), attrs: { 'data-pi-arr': 'rails', 'data-i': i, 'data-k': 'decoupling_cap_refs', 'data-csv': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-mid', rowLabel: rowLbl, colLabel: '可选负载', value: (r.optional_load_refs || []).join(', '), attrs: { 'data-pi-arr': 'rails', 'data-i': i, 'data-k': 'optional_load_refs', 'data-csv': '1' } }) + '</td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="rails" data-i="' + i + '">删</button></td>' +
                  '</tr>';
                }).join('')) +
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
                  const rowLbl = d.refdes || ('器件 #' + (i + 1));
                  return '<tr>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-sm mono', rowLabel: rowLbl, colLabel: '位号', value: d.refdes || '', attrs: { 'data-pi-arr': 'devices', 'data-i': i, 'data-k': 'refdes' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-mid', rowLabel: rowLbl, colLabel: '封装族', placeholder: 'QFN/SOIC', value: d.package_family || '', attrs: { 'data-pi-arr': 'devices', 'data-i': i, 'data-k': 'package_family' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '0.05', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '功耗(W)', value: d.dissipation_w != null ? d.dissipation_w : '', attrs: { 'data-pi-arr': 'devices', 'data-i': i, 'data-k': 'dissipation_w', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '1', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: 'θJA', value: d.theta_ja_c_per_w != null ? d.theta_ja_c_per_w : '', attrs: { 'data-pi-arr': 'devices', 'data-i': i, 'data-k': 'theta_ja_c_per_w', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '0.5', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: 'θJB', value: d.theta_jb_c_per_w != null ? d.theta_jb_c_per_w : '', attrs: { 'data-pi-arr': 'devices', 'data-i': i, 'data-k': 'theta_jb_c_per_w', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '0.5', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: 'θJC', value: d.theta_jc_c_per_w != null ? d.theta_jc_c_per_w : '', attrs: { 'data-pi-arr': 'devices', 'data-i': i, 'data-k': 'theta_jc_c_per_w', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '0.5', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '散热片Rth', value: d.heatsink_rth_c_per_w != null ? d.heatsink_rth_c_per_w : '', attrs: { 'data-pi-arr': 'devices', 'data-i': i, 'data-k': 'heatsink_rth_c_per_w', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '5', min: '25', max: '200', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: 'Tjmax(°C)', value: d.tj_max_c != null ? d.tj_max_c : '', attrs: { 'data-pi-arr': 'devices', 'data-i': i, 'data-k': 'tj_max_c', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ tag: 'select', className: 'jlc-rules-unit-select', rowLabel: rowLbl, colLabel: '所在层', attrs: { 'data-pi-arr': 'devices', 'data-i': i, 'data-k': 'layer' }, optionsHtml: ['Top', 'Bottom'].map((sd) => '<option value="' + sd + '"' + (layerNorm === sd ? ' selected' : '') + '>' + sd + '</option>').join('') }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-sm mono', rowLabel: rowLbl, colLabel: '外形(mm)', placeholder: '5x5', value: piFormatFootprintMm(d.footprint_size_mm), attrs: { 'data-pi-arr': 'devices', 'data-i': i, 'data-k': 'footprint_size_mm', 'data-fp': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-mid', rowLabel: rowLbl, colLabel: '备注', value: d.note || '', attrs: { 'data-pi-arr': 'devices', 'data-i': i, 'data-k': 'note' } }) + '</td>' +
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
                  const rowLbl = rg.refdes || ('稳压器 #' + (i + 1));
                  return '<tr>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-sm mono', rowLabel: rowLbl, colLabel: '位号', value: rg.refdes || '', attrs: { 'data-pi-arr': 'regulators', 'data-i': i, 'data-k': 'refdes' } }) + '</td>' +
                    '<td>' + edsTableControl({ tag: 'select', className: 'jlc-rules-unit-select', rowLabel: rowLbl, colLabel: '类型', attrs: { 'data-pi-arr': 'regulators', 'data-i': i, 'data-k': 'kind' }, optionsHtml: regulatorKinds.map((rk) => '<option value="' + rk.value + '"' + (normKind === rk.value ? ' selected' : '') + '>' + esc(rk.label) + '</option>').join('') }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-mid mono', rowLabel: rowLbl, colLabel: '输入网络', value: rg.input_net || '', attrs: { 'data-pi-arr': 'regulators', 'data-i': i, 'data-k': 'input_net' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-mid mono', rowLabel: rowLbl, colLabel: '输出网络', value: rg.output_net || '', attrs: { 'data-pi-arr': 'regulators', 'data-i': i, 'data-k': 'output_net' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '0.1', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '输出电压(V)', value: rg.voltage_v != null ? rg.voltage_v : '', attrs: { 'data-pi-arr': 'regulators', 'data-i': i, 'data-k': 'voltage_v', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '1', min: '1', max: '100', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '效率(%)', value: rg.efficiency_pct != null ? rg.efficiency_pct : '', attrs: { 'data-pi-arr': 'regulators', 'data-i': i, 'data-k': 'efficiency_pct', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '0.01', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '静态电流(mA)', value: iqMa, attrs: { 'data-pi-arr': 'regulators', 'data-i': i, 'data-k': 'quiescent_current_a', 'data-scale': '0.001' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '0.05', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '压差(V)', value: rg.dropout_v != null ? rg.dropout_v : '', attrs: { 'data-pi-arr': 'regulators', 'data-i': i, 'data-k': 'dropout_v', 'data-num': '1' } }) + '</td>' +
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
                  const rowLbl = ld.refdes || ('负载 #' + (i + 1));
                  return '<tr>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-sm mono', rowLabel: rowLbl, colLabel: '位号', value: ld.refdes || '', attrs: { 'data-pi-arr': 'loads', 'data-i': i, 'data-k': 'refdes' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-mid mono', rowLabel: rowLbl, colLabel: '网络', value: ld.net || '', attrs: { 'data-pi-arr': 'loads', 'data-i': i, 'data-k': 'net' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: 'any', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '电流(A)', value: ld.current_a != null ? ld.current_a : '', attrs: { 'data-pi-arr': 'loads', 'data-i': i, 'data-k': 'current_a', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-sm mono', rowLabel: rowLbl, colLabel: 'DC容差', placeholder: '3%', value: ld.dc_tolerance != null ? String(ld.dc_tolerance) : '', attrs: { 'data-pi-arr': 'loads', 'data-i': i, 'data-k': 'dc_tolerance' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-sm mono', rowLabel: rowLbl, colLabel: 'AC容差', placeholder: '2%', value: ld.ac_tolerance != null ? String(ld.ac_tolerance) : '', attrs: { 'data-pi-arr': 'loads', 'data-i': i, 'data-k': 'ac_tolerance' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: 'any', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '阶跃电流(A)', value: stepA, attrs: { 'data-pi-arr': 'loads', 'data-i': i, 'data-k': 'load_step.step_a', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '0.1', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '摆率(A/μs)', value: slew, attrs: { 'data-pi-arr': 'loads', 'data-i': i, 'data-k': 'load_step.slew_a_per_us', 'data-num': '1' } }) + '</td>' +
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
                  const rowLbl = sl.refdes || ('串联器件 #' + (i + 1));
                  return '<tr>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-sm mono', rowLabel: rowLbl, colLabel: '位号', value: sl.refdes || '', attrs: { 'data-pi-arr': 'series_links', 'data-i': i, 'data-k': 'refdes' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-mid mono', rowLabel: rowLbl, colLabel: '输入网络', value: sl.input_net || '', attrs: { 'data-pi-arr': 'series_links', 'data-i': i, 'data-k': 'input_net' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-mid mono', rowLabel: rowLbl, colLabel: '输出网络', value: sl.output_net || '', attrs: { 'data-pi-arr': 'series_links', 'data-i': i, 'data-k': 'output_net' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '1', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '串联电阻(mΩ)', value: rMohm, attrs: { 'data-pi-arr': 'series_links', 'data-i': i, 'data-k': 'resistance_ohm', 'data-scale': '0.001' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '0.1', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '寄生电感(nH)', value: eslNh, attrs: { 'data-pi-arr': 'series_links', 'data-i': i, 'data-k': 'esl_h', 'data-scale': '1e-9' } }) + '</td>' +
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
              : capRows.map((cap, i) => {
                  const rowLbl = cap.refdes || ('电容 #' + (i + 1));
                  return '<tr>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-sm mono', rowLabel: rowLbl, colLabel: '位号', value: cap.refdes || '', attrs: { 'data-pi-arr': '_capRows', 'data-i': i, 'data-k': 'refdes' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: 'any', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '标称(μF)', value: cap.c_nom_uf != null ? cap.c_nom_uf : '', attrs: { 'data-pi-arr': '_capRows', 'data-i': i, 'data-k': 'c_nom_uf', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-sm mono', rowLabel: rowLbl, colLabel: '介质', placeholder: 'X7R', value: cap.dielectric || '', attrs: { 'data-pi-arr': '_capRows', 'data-i': i, 'data-k': 'dielectric' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: 'any', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '耐压(V)', value: cap.rated_v != null ? cap.rated_v : '', attrs: { 'data-pi-arr': '_capRows', 'data-i': i, 'data-k': 'rated_v', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '0.1', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '偏置(V)', value: cap.bias_v != null ? cap.bias_v : '', attrs: { 'data-pi-arr': '_capRows', 'data-i': i, 'data-k': 'bias_v', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: 'any', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: '有效容值(μF)', value: cap.c_eff_uf != null ? cap.c_eff_uf : '', attrs: { 'data-pi-arr': '_capRows', 'data-i': i, 'data-k': 'c_eff_uf', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: 'any', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: 'ESR(mΩ)', value: cap.esr_mohm != null ? cap.esr_mohm : '', attrs: { 'data-pi-arr': '_capRows', 'data-i': i, 'data-k': 'esr_mohm', 'data-num': '1' } }) + '</td>' +
                    '<td>' + edsTableControl({ type: 'number', step: '0.05', min: '0', className: 'jlc-rules-cell-input', rowLabel: rowLbl, colLabel: 'ESL(nH)', value: cap.esl_nh != null ? cap.esl_nh : '', attrs: { 'data-pi-arr': '_capRows', 'data-i': i, 'data-k': 'esl_nh', 'data-num': '1' } }) + '</td>' +
                    '<td><button type="button" class="btn btn-xs" data-pi-del="_capRows" data-i="' + i + '">删</button></td>' +
                  '</tr>';
                }).join('')) +
            '</tbody></table></div>';
        } else {
          const dismissedEntries = Object.entries(normalizeDismissedMap(intent.dismissed_items));
          tblHtml =
            '<div class="jlc-mf-chips-wrap">' +
              (dismissedEntries.length === 0
                ? '<span class="jlc-rules-note">暂无已忽略的就绪推断项</span>'
                : dismissedEntries.map(([key, reason]) =>
                    '<span class="jlc-mf-chip mono" title="' + esc(reason || '') + '">' + esc(key) +
                      '<button type="button" class="jlc-mf-chip-del" data-pi-del-dis="' + esc(key) + '">×</button>' +
                    '</span>',
                  ).join('')) +
            '</div>';
        }

        const curPreset = String(intent.stackup_preset || '').trim();
        const singleRow = {
          ambient:
            '<tr><td style="width:150px;"><label for="piAmbient">环境温度 (°C)</label></td><td><input type="number" step="1" class="jlc-rules-cell-input" id="piAmbient" value="' + Number(intent.ambient_temp_c ?? 25) + '" /></td></tr>',
          stackup:
            '<tr><td style="width:100px;"><label for="piStackup">叠层预设</label></td><td>' +
              '<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">' +
                edsFormField({
                  id: 'piStackupFilter',
                  type: 'search',
                  className: 'jlc-mf-cell-mid',
                  label: '筛选叠层预设',
                  srOnly: true,
                  placeholder: '筛选层数/板厚/型号…',
                  style: 'width:140px;flex:0 0 140px;',
                }) +
                '<select class="jlc-rules-unit-select" id="piStackup" style="flex:1;min-width:180px;">' +
                  '<option value="">默认（跟随当前板卡叠层）</option>' +
                  (curPreset ? '<option value="' + esc(curPreset) + '" selected>' + esc(curPreset) + '</option>' : '') +
                '</select>' +
              '</div>' +
            '</td></tr>',
          ground:
            '<tr><td><label for="piGndNets">地网络列表（逗号）</label></td><td colspan="3"><input type="text" class="jlc-mf-input-wide mono" id="piGndNets" value="' + esc((intent.ground_nets || []).join(', ')) + '" /></td></tr>',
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
          renderIntentView(pane, ctx);
        });
      }

      if (intentYamlMode) {
        const ta = pane.querySelector('#piYamlTextarea');
        if (ta) ta.addEventListener('input', () => { intentYamlText = ta.value; markIntentDirty(); });
        const btnCp = pane.querySelector('#btnPiYamlCopy');
        if (btnCp) {
          btnCp.addEventListener('click', async () => {
            const ok = typeof copyTextToClipboard === 'function'
              ? await copyTextToClipboard((ta ? ta.value : intentYamlText) || '', { format: 'text', source: 'power_intent_config' })
              : false;
            notifyBanner(ok ? '已复制电源意图配置到剪贴板。' : '复制失败。', ok ? 'ok' : 'warn');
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
          const srcTxt = preset.source ? esc(preset.source) : '行业标准/数据手册';
          const sumTxt = preset.summary ? esc(preset.summary) : '';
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
            '<optgroup label="' + esc(g.group) + '">' +
              g.items.map((p) =>
                '<option value="' + esc(p.id) + '"' + (p.id === curId ? ' selected' : '') + '>' +
                  esc(p.name || p.label || p.id) +
                '</option>',
              ).join('') +
            '</optgroup>',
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
            markIntentDirty();
            renderIntentView(pane, ctx);
          });
        }
        const btnSmartFill = pane.querySelector('#btnPiSmartFillFromPcb');
        if (btnSmartFill) {
          btnSmartFill.addEventListener('click', () => {
            smartFillIntentTabFromPcb(intentSubTab, pane, ctx);
          });
        }
      }

      const ambEl = pane.querySelector('#piAmbient');
      if (ambEl) ambEl.addEventListener('change', () => { const v = parseFloat(ambEl.value); if (Number.isFinite(v)) { intent.ambient_temp_c = v; markIntentDirty(); } });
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
            optsHtml += '<option value="' + esc(pid) + '"' + selAttr + '>' + esc((p.label || pid) + ' (' + pid + ')') + '</option>';
          }
          if (!matchedCur && curVal) {
            optsHtml += '<option value="' + esc(curVal) + '" selected>' + esc(curVal) + '</option>';
          }
          stkEl.innerHTML = optsHtml;
        };
        const ensurePresets = async () => {
          /** @type {Window & {__epStackupPresetsCache?: object[]}} */
          const win = typeof window !== 'undefined' ? window : null;
          if (win && !win.__epStackupPresetsCache) {
            try {
              const res = typeof bridgeRequest === 'function'
                ? await bridgeRequest('/api/v1/stackup/presets', 'GET', null, { timeoutMs: 5000 })
                : null;
              win.__epStackupPresetsCache = (res && Array.isArray(res.presets)) ? res.presets : [];
            } catch (_e) {
              win.__epStackupPresetsCache = [];
            }
          }
          if (!pane.contains(stkEl)) return;
          populateStackupOptions((win && win.__epStackupPresetsCache) || [], stkFilterEl ? stkFilterEl.value : '');
        };
        ensurePresets();
        if (stkFilterEl) {
          stkFilterEl.addEventListener('input', () => {
            /** @type {Window & {__epStackupPresetsCache?: object[]}} */
            const win = typeof window !== 'undefined' ? window : null;
            populateStackupOptions((win && win.__epStackupPresetsCache) || [], stkFilterEl.value);
          });
        }
        stkEl.addEventListener('change', () => { intent.stackup_preset = stkEl.value.trim() || null; markIntentDirty(); });
      }
      const gndEl = pane.querySelector('#piGndNets');
      if (gndEl) gndEl.addEventListener('change', () => { intent.ground_nets = gndEl.value.split(',').map((s) => s.trim()).filter(Boolean); markIntentDirty(); });

      attachChoices(pane);
      const bindAdd = (btnId, arrKey, template) => {
        const btn = pane.querySelector('#' + btnId);
        if (btn) {
          btn.addEventListener('click', () => {
            if (!Array.isArray(intent[arrKey])) intent[arrKey] = [];
            intent[arrKey].push(deepClone(template));
            markIntentDirty();
            renderIntentView(pane, ctx);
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
          markIntentDirty();
        });
      });

      pane.querySelectorAll('[data-pi-del]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const arrKey = btn.getAttribute('data-pi-del');
          const idx = Number(btn.getAttribute('data-i'));
          if (Array.isArray(intent[arrKey])) {
            intent[arrKey].splice(idx, 1);
            markIntentDirty();
            renderIntentView(pane, ctx);
          }
        });
      });

      pane.querySelectorAll('[data-pi-del-dis]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const key = btn.getAttribute('data-pi-del-dis');
          if (intent.dismissed_items && typeof intent.dismissed_items === 'object' && !Array.isArray(intent.dismissed_items)) {
            delete intent.dismissed_items[key];
          }
          markIntentDirty();
          renderIntentView(pane, ctx);
        });
      });
    }

    return {
      PRESET_TAB_META,
      piNumOrNull,
      piRound,
      piParseFootprintMm,
      piFormatFootprintMm,
      piNormalizeKind,
      normalizeRailRow,
      normalizeDeviceRow,
      normalizeRegulatorRow,
      normalizeLoadRow,
      normalizeSeriesRow,
      buildCapRowsFromIntent,
      normalizeDismissedMap,
      buildCanonicalIntentForSave,
      ensureIntentDraft,
      resetIntentDraftFromState,
      loadIntentYamlFromBridge,
      saveIntentIfDirty,
      buildRowFromPreset,
      renderPresetToolbarHtml,
      smartFillIntentTabFromPcb,
      renderIntentView,
      isDirty: () => Boolean(intentDirty),
      getSubTab: () => intentSubTab,
      setSubTab: (tab) => { intentSubTab = String(tab || 'rails'); },
    };
  })();

  if (typeof module !== 'undefined' && module && module.exports) {
    Object.assign(module, { exports: ManifestRulesIntent });
  } else if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
    Object.assign(globalThis, { ManifestRulesIntent });
  }
