(() => {
    const titles={zprofile:'阻抗与阶跃',crosstalk:'开关串扰',margins:'电压容差'};
    const sourceFields = new Set(['topology','vin_v','vout_v','current_a','frequency_hz','rise_ns','fall_ns','phases','qrr_nc','dead_ns','loop_nh']);
    const tabFields = {
      zprofile: new Set(['net','load_ref','step_a','slew_a_per_us','loop_bandwidth_hz','f_min_hz','f_max_hz','n_points','dx_mm','mesh_backend']),
      crosstalk: new Set([...sourceFields,'switch_net','scan_radius_mm','field_height_mm','victim_net','family','high_margin_mv','low_margin_mv']),
      margins: new Set(['net','load_ref','total_tolerance','dc_tolerance','ac_tolerance','dc_accuracy_pct_or_v','ripple_mv','load_line_ohm','ambient_temp_c','h_conv_w_m2k','emissivity','dx_mm','mesh_backend']),
    };
    let dialog, token, serial=0, last, active;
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

    function parseAdvancedJson(form) {
      const raw = (form.elements.advanced && form.elements.advanced.value) || '{}';
      const parsed = JSON.parse(raw);
      if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') {
        throw Error('分析参数需要 JSON 对象。');
      }
      return parsed;
    }

    function syncFormFromConfig(form, analysisObj) {
      const a = analysisObj && typeof analysisObj === 'object' ? analysisObj : {};
      const scalarKeys = [
        'net','load_ref','step_a','slew_a_per_us','loop_bandwidth_hz',
        'f_min_hz','f_max_hz','n_points','ambient_temp_c','h_conv_w_m2k','emissivity',
        'total_tolerance','dc_tolerance','ac_tolerance','dc_accuracy_pct_or_v',
        'load_line_ohm','dx_mm','mesh_backend','scan_radius_mm','field_height_mm',
      ];
      for (const k of scalarKeys) {
        if (form.elements[k] && a[k] != null && a[k] !== '') {
          form.elements[k].value = String(a[k]);
        }
      }
      if (form.elements.ripple_mv && a.ripple_mv != null) {
        form.elements.ripple_mv.value = Array.isArray(a.ripple_mv) ? a.ripple_mv.join(', ') : String(a.ripple_mv);
      }
      const sw0 = Array.isArray(a.switchers) && a.switchers[0] && typeof a.switchers[0] === 'object' ? a.switchers[0] : null;
      draftSwitchers = Array.isArray(a.switchers) ? JSON.parse(JSON.stringify(a.switchers)) : [];
      draftVictims = Array.isArray(a.victims)
        ? a.victims.map((vn) => {
            const rcv = (a.receivers && a.receivers[vn]) || {};
            return { net: String(vn), family: rcv.family || '', high_margin_mv: rcv.high_margin_mv ?? '', low_margin_mv: rcv.low_margin_mv ?? '' };
          })
        : [];
      if (sw0) {
        if (form.elements.switch_net && sw0.net) form.elements.switch_net.value = String(sw0.net);
        for (const k of sourceFields) {
          if (form.elements[k] && sw0[k] != null && sw0[k] !== '') {
            form.elements[k].value = String(sw0[k]);
          }
        }
      }
      const firstVictim = Array.isArray(a.victims) && a.victims[0] ? String(a.victims[0]) : '';
      if (firstVictim && form.elements.victim_net) {
        form.elements.victim_net.value = firstVictim;
        const rcv = a.receivers && a.receivers[firstVictim];
        if (rcv && typeof rcv === 'object') {
          for (const k of ['family','high_margin_mv','low_margin_mv']) {
            if (form.elements[k] && rcv[k] != null && rcv[k] !== '') {
              form.elements[k].value = String(rcv[k]);
            }
          }
        }
      }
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

      const regRows = regs.map((r, i) => {
        let rk = String(r.kind || 'switcher').toLowerCase();
        if (rk === 'buck' || rk === 'boost' || !['source','ldo','switcher','isolated'].includes(rk)) rk = 'switcher';
        return '<tr>' +
          '<td><input type="text" class="pi-tbl-in" data-reg-i="' + i + '" data-reg-k="refdes" value="' + escapeHtml(r.refdes || '') + '" placeholder="U1"></td>' +
          '<td><select class="pi-tbl-in" data-reg-i="' + i + '" data-reg-k="kind">' +
            [['source','输入源'],['ldo','LDO'],['switcher','开关稳压'],['isolated','隔离电源']].map(([k, lbl]) =>
              '<option value="' + k + '"' + (rk === k ? ' selected' : '') + '>' + lbl + '</option>'
            ).join('') +
          '</select></td>' +
          '<td><input type="text" class="pi-tbl-in" data-reg-i="' + i + '" data-reg-k="input_net" value="' + escapeHtml(r.input_net || '') + '" placeholder="+5V"></td>' +
          '<td><input type="text" class="pi-tbl-in" data-reg-i="' + i + '" data-reg-k="output_net" value="' + escapeHtml(r.output_net || '') + '" placeholder="+3V3"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-reg-i="' + i + '" data-reg-k="voltage_v" value="' + escapeHtml(r.voltage_v != null ? r.voltage_v : '') + '" placeholder="3.3"></td>' +
          '<td><input type="number" step="any" min="0" max="100" class="pi-tbl-in pi-tbl-num" data-reg-i="' + i + '" data-reg-k="efficiency_pct" value="' + escapeHtml(r.efficiency_pct != null ? r.efficiency_pct : '') + '" placeholder="90"></td>' +
          '<td><button type="button" class="pi-tbl-del" data-reg-del="' + i + '" title="删除稳压器">×</button></td>' +
        '</tr>';
      }).join('');

      const loadRows = loads.map((l, i) => (
        '<tr>' +
          '<td><input type="text" class="pi-tbl-in" data-load-i="' + i + '" data-load-k="refdes" value="' + escapeHtml(l.refdes || '') + '" placeholder="U2"></td>' +
          '<td><input type="text" class="pi-tbl-in" data-load-i="' + i + '" data-load-k="net" value="' + escapeHtml(l.net || '') + '" placeholder="+3V3"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-load-i="' + i + '" data-load-k="current_a" value="' + escapeHtml(l.current_a != null ? l.current_a : '') + '" placeholder="0.25"></td>' +
          '<td><button type="button" class="pi-tbl-del" data-load-del="' + i + '" title="删除负载">×</button></td>' +
        '</tr>'
      )).join('');

      const slRows = seriesLinks.map((sl, i) => {
        const resVal = sl.resistance_ohm != null ? sl.resistance_ohm : (sl.dcr_ohm != null ? sl.dcr_ohm : '');
        return '<tr>' +
          '<td><input type="text" class="pi-tbl-in" data-sl-i="' + i + '" data-sl-k="refdes" value="' + escapeHtml(sl.refdes || '') + '" placeholder="FB1"></td>' +
          '<td><input type="text" class="pi-tbl-in" data-sl-i="' + i + '" data-sl-k="input_net" value="' + escapeHtml(sl.input_net || sl.net_a || '') + '" placeholder="+3V3"></td>' +
          '<td><input type="text" class="pi-tbl-in" data-sl-i="' + i + '" data-sl-k="output_net" value="' + escapeHtml(sl.output_net || sl.net_b || '') + '" placeholder="AVDD"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-sl-i="' + i + '" data-sl-k="resistance_ohm" value="' + escapeHtml(resVal) + '" placeholder="0.05"></td>' +
          '<td><button type="button" class="pi-tbl-del" data-sl-del="' + i + '" title="删除串联器件">×</button></td>' +
        '</tr>';
      }).join('');

      const capRows = capModels.map(([ref, m], i) => {
        const obj = m && typeof m === 'object' ? m : {};
        const cNfVal = obj.nominal_f != null ? Number((Number(obj.nominal_f) * 1e9).toPrecision(6)) : (obj.c_nf != null ? obj.c_nf : '');
        const esrMohmVal = obj.esr_ohm != null ? Number((Number(obj.esr_ohm) * 1e3).toPrecision(6)) : (obj.esr_mohm != null ? obj.esr_mohm : '');
        const eslNhVal = obj.esl_h != null ? Number((Number(obj.esl_h) * 1e9).toPrecision(6)) : (obj.esl_nh != null ? obj.esl_nh : '');
        return '<tr>' +
          '<td><input type="text" class="pi-tbl-in" data-cap-i="' + i + '" data-cap-k="ref" value="' + escapeHtml(ref) + '" placeholder="C1"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-cap-i="' + i + '" data-cap-k="c_nf" value="' + escapeHtml(cNfVal) + '" placeholder="100"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-cap-i="' + i + '" data-cap-k="esr_mohm" value="' + escapeHtml(esrMohmVal) + '" placeholder="15"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-cap-i="' + i + '" data-cap-k="esl_nh" value="' + escapeHtml(eslNhVal) + '" placeholder="0.4"></td>' +
          '<td><button type="button" class="pi-tbl-del" data-cap-del="' + escapeHtml(ref) + '" title="删除电容模型">×</button></td>' +
        '</tr>';
      }).join('');

      const swRows = draftSwitchers.map((sw, i) => (
        '<tr>' +
          '<td><input type="text" class="pi-tbl-in" data-sw-i="' + i + '" data-sw-k="net" value="' + escapeHtml(sw.net || '') + '" placeholder="SW1"></td>' +
          '<td><select class="pi-tbl-in" data-sw-i="' + i + '" data-sw-k="topology"><option value="buck"' + (sw.topology !== 'boost' ? ' selected' : '') + '>Buck</option><option value="boost"' + (sw.topology === 'boost' ? ' selected' : '') + '>Boost</option></select></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-sw-i="' + i + '" data-sw-k="vin_v" value="' + escapeHtml(sw.vin_v ?? '') + '" placeholder="12"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-sw-i="' + i + '" data-sw-k="vout_v" value="' + escapeHtml(sw.vout_v ?? '') + '" placeholder="3.3"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-sw-i="' + i + '" data-sw-k="frequency_hz" value="' + escapeHtml(sw.frequency_hz ?? '') + '" placeholder="500000"></td>' +
          '<td><button type="button" class="pi-tbl-del" data-sw-del="' + i + '" title="删除开关源">×</button></td>' +
        '</tr>'
      )).join('');

      const vicRows = draftVictims.map((v, i) => (
        '<tr>' +
          '<td><input type="text" class="pi-tbl-in" data-vic-i="' + i + '" data-vic-k="net" value="' + escapeHtml(v.net || '') + '" placeholder="ADC_IN"></td>' +
          '<td><select class="pi-tbl-in" data-vic-i="' + i + '" data-vic-k="family">' +
            [['','默认'],['cmos','CMOS'],['open_drain','开漏'],['series','串联端接'],['parallel','并联端接'],['lvds','LVDS'],['analog','模拟高阻'],['undriven','无驱动']].map(([k, lbl]) =>
              '<option value="' + k + '"' + (String(v.family || '') === k ? ' selected' : '') + '>' + lbl + '</option>'
            ).join('') +
          '</select></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-vic-i="' + i + '" data-vic-k="high_margin_mv" value="' + escapeHtml(v.high_margin_mv ?? '') + '" placeholder="mV"></td>' +
          '<td><input type="number" step="any" min="0" class="pi-tbl-in pi-tbl-num" data-vic-i="' + i + '" data-vic-k="low_margin_mv" value="' + escapeHtml(v.low_margin_mv ?? '') + '" placeholder="mV"></td>' +
          '<td><button type="button" class="pi-tbl-del" data-vic-del="' + i + '" title="删除受害线">×</button></td>' +
        '</tr>'
      )).join('');

      host.innerHTML =
        '<div class="pi-intent-grid">' +
          '<div class="pi-intent-card">' +
            '<div class="pi-intent-card-hd"><span>稳压器 (' + regs.length + ')</span><button type="button" data-add-reg>+ 添加稳压器</button></div>' +
            '<div class="pi-intent-tbl-wrap"><table><thead><tr><th>位号</th><th>类型</th><th>输入网络</th><th>输出网络</th><th>输出 V</th><th>效率 %</th><th></th></tr></thead>' +
            '<tbody>' + (regRows || '<tr><td colspan="7" class="pi-hint">暂无稳压器配置，可点击右上角添加</td></tr>') + '</tbody></table></div>' +
          '</div>' +
          '<div class="pi-intent-card">' +
            '<div class="pi-intent-card-hd"><span>负载电流 (' + loads.length + ')</span><button type="button" data-add-load>+ 添加负载</button></div>' +
            '<div class="pi-intent-tbl-wrap"><table><thead><tr><th>位号</th><th>电源网络</th><th>电流 A</th><th></th></tr></thead>' +
            '<tbody>' + (loadRows || '<tr><td colspan="4" class="pi-hint">暂无负载配置，可点击右上角添加</td></tr>') + '</tbody></table></div>' +
          '</div>' +
          '<div class="pi-intent-card">' +
            '<div class="pi-intent-card-hd"><span>串联器件 / 磁珠 (' + seriesLinks.length + ')</span><button type="button" data-add-sl>+ 添加串联件</button></div>' +
            '<div class="pi-intent-tbl-wrap"><table><thead><tr><th>位号</th><th>网络 A</th><th>网络 B</th><th>DCR Ω</th><th></th></tr></thead>' +
            '<tbody>' + (slRows || '<tr><td colspan="5" class="pi-hint">暂无串联器件</td></tr>') + '</tbody></table></div>' +
          '</div>' +
          '<div class="pi-intent-card">' +
            '<div class="pi-intent-card-hd"><span>电容模型库 (' + capModels.length + ')</span><button type="button" data-add-cap>+ 添加电容模型</button></div>' +
            '<div class="pi-intent-tbl-wrap"><table><thead><tr><th>位号</th><th>容值 nF</th><th>ESR mΩ</th><th>ESL nH</th><th></th></tr></thead>' +
            '<tbody>' + (capRows || '<tr><td colspan="5" class="pi-hint">暂无自定义电容模型</td></tr>') + '</tbody></table></div>' +
          '</div>' +
          '<div class="pi-intent-card">' +
            '<div class="pi-intent-card-hd"><span>多开关干扰源 (' + draftSwitchers.length + ')</span><button type="button" data-add-sw>+ 添加开关源</button></div>' +
            '<div class="pi-intent-tbl-wrap"><table><thead><tr><th>开关网络</th><th>拓扑</th><th>Vin V</th><th>Vout V</th><th>频率 Hz</th><th></th></tr></thead>' +
            '<tbody>' + (swRows || '<tr><td colspan="6" class="pi-hint">沿用上方主开关源或自动识别</td></tr>') + '</tbody></table></div>' +
          '</div>' +
          '<div class="pi-intent-card">' +
            '<div class="pi-intent-card-hd"><span>多受害接收线 (' + draftVictims.length + ')</span><button type="button" data-add-vic>+ 添加受害线</button></div>' +
            '<div class="pi-intent-tbl-wrap"><table><thead><tr><th>接收网络</th><th>接收端类型</th><th>高态容限 mV</th><th>低态容限 mV</th><th></th></tr></thead>' +
            '<tbody>' + (vicRows || '<tr><td colspan="5" class="pi-hint">沿用上方主接收线或自动识别</td></tr>') + '</tbody></table></div>' +
          '</div>' +
        '</div>';

      const syncJson = () => {
        try {
          const cur = parseAdvancedJson(form);
          cur.intent = {
            ...(cur.intent && typeof cur.intent === 'object' ? cur.intent : {}),
            regulators: draftIntent.regulators,
            loads: draftIntent.loads,
            series_links: normalizeSeriesLinks(draftIntent.series_links),
            models: draftIntent.models,
          };
          if (draftSwitchers.length) cur.switchers = draftSwitchers;
          if (draftVictims.length) {
            cur.victims = draftVictims.map((v) => v.net).filter(Boolean);
            cur.receivers = cur.receivers || {};
            for (const v of draftVictims) {
              if (!v.net) continue;
              const rec = Object.assign({}, cur.receivers[v.net] || {});
              if (v.family) rec.family = v.family;
              if (v.high_margin_mv !== '' && v.high_margin_mv != null) rec.high_margin_mv = Number(v.high_margin_mv);
              if (v.low_margin_mv !== '' && v.low_margin_mv != null) rec.low_margin_mv = Number(v.low_margin_mv);
              cur.receivers[v.net] = rec;
            }
          }
          form.elements.advanced.value = JSON.stringify(cur, null, 2);
        } catch (_e) { /* keep user JSON if invalid */ }
        if (onDirty) onDirty();
      };

      host.querySelectorAll('[data-reg-i]').forEach(el => {
        el.oninput = el.onchange = () => {
          const idx = Number(el.dataset.regI);
          const key = el.dataset.regK;
          if (!draftIntent.regulators[idx]) return;
          if (el.type === 'number') {
            const v = el.value.trim();
            if (v === '') delete draftIntent.regulators[idx][key];
            else draftIntent.regulators[idx][key] = Number(v);
          } else {
            draftIntent.regulators[idx][key] = el.value.trim();
          }
          syncJson();
        };
      });
      host.querySelectorAll('[data-load-i]').forEach(el => {
        el.oninput = el.onchange = () => {
          const idx = Number(el.dataset.loadI);
          const key = el.dataset.loadK;
          if (!draftIntent.loads[idx]) return;
          if (el.type === 'number') {
            const v = el.value.trim();
            if (v === '') delete draftIntent.loads[idx][key];
            else draftIntent.loads[idx][key] = Number(v);
          } else {
            draftIntent.loads[idx][key] = el.value.trim();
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
      const addReg = host.querySelector('[data-add-reg]');
      if (addReg) addReg.onclick = () => {
        draftIntent.regulators.push({ refdes: '', kind: 'ldo', input_net: '', output_net: '', voltage_v: 3.3 });
        syncJson();
        renderStructuredIntentTables(form, onDirty);
      };
      const addLoad = host.querySelector('[data-add-load]');
      if (addLoad) addLoad.onclick = () => {
        draftIntent.loads.push({ refdes: '', net: form.elements.net?.value?.trim() || '', current_a: 0.1 });
        syncJson();
        renderStructuredIntentTables(form, onDirty);
      };
      host.querySelectorAll('[data-sl-i]').forEach((el) => {
        el.oninput = el.onchange = () => {
          const idx = Number(el.dataset.slI);
          const key = el.dataset.slK;
          if (!draftIntent.series_links[idx]) return;
          if (el.type === 'number') {
            const v = el.value.trim();
            if (v === '') delete draftIntent.series_links[idx][key];
            else draftIntent.series_links[idx][key] = Number(v);
          } else {
            draftIntent.series_links[idx][key] = el.value.trim();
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
        draftIntent.series_links.push({ refdes: '', input_net: '', output_net: '', resistance_ohm: 0.05 });
        syncJson();
        renderStructuredIntentTables(form, onDirty);
      };
      host.querySelectorAll('[data-cap-i]').forEach((el) => {
        el.onchange = () => {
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
            } else {
              if (v === '') delete entry[key];
              else entry[key] = Number(v);
            }
            syncJson();
          }
        };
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
      if (addCap) addCap.onclick = () => {
        if (!draftIntent.models || typeof draftIntent.models !== 'object') draftIntent.models = {};
        if (!draftIntent.models.capacitors || typeof draftIntent.models.capacitors !== 'object') draftIntent.models.capacitors = {};
        let k = 'C_NEW';
        let n = 1;
        while (draftIntent.models.capacitors[k]) { n += 1; k = 'C_NEW_' + n; }
        draftIntent.models.capacitors[k] = { nominal_f: 100e-9, esr_ohm: 0.015, esl_h: 0.4e-9 };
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
            else draftSwitchers[idx][key] = Number(v);
          } else {
            draftSwitchers[idx][key] = el.value.trim();
          }
          syncJson();
        };
      });
      host.querySelectorAll('[data-sw-del]').forEach((btn) => {
        btn.onclick = () => {
          draftSwitchers.splice(Number(btn.dataset.swDel), 1);
          syncJson();
          renderStructuredIntentTables(form, onDirty);
        };
      });
      const addSw = host.querySelector('[data-add-sw]');
      if (addSw) addSw.onclick = () => {
        draftSwitchers.push({ net: '', topology: 'buck', vin_v: 12, vout_v: 3.3, frequency_hz: 500000 });
        syncJson();
        renderStructuredIntentTables(form, onDirty);
      };
      host.querySelectorAll('[data-vic-i]').forEach((el) => {
        el.oninput = el.onchange = () => {
          const idx = Number(el.dataset.vicI);
          const key = el.dataset.vicK;
          if (!draftVictims[idx]) return;
          draftVictims[idx][key] = el.type === 'number' && el.value.trim() !== '' ? Number(el.value) : el.value.trim();
          syncJson();
        };
      });
      host.querySelectorAll('[data-vic-del]').forEach((btn) => {
        btn.onclick = () => {
          draftVictims.splice(Number(btn.dataset.vicDel), 1);
          syncJson();
          renderStructuredIntentTables(form, onDirty);
        };
      });
      const addVic = host.querySelector('[data-add-vic]');
      if (addVic) addVic.onclick = () => {
        draftVictims.push({ net: '', family: 'cmos', high_margin_mv: '', low_margin_mv: '' });
        syncJson();
        renderStructuredIntentTables(form, onDirty);
      };
    }

    function open(action) {
      if (!state.boardToken) { showBanner('请先在物理工作空间同步 PCB。','warn'); return; }
      if (!dialog) {
        dialog=document.createElement('dialog');
        dialog.className='pi-study pi-dialog';
        dialog.innerHTML='<header><strong>电源完整性</strong>'+
          Object.entries(titles).map(([id,t])=>'<button type="button" data-analysis="'+id+'">'+t+'</button>').join('')+
          '<button type="button" data-close>关闭</button></header>'+
          '<form class="pi-bar pi-controls">'+
          '<div class="pi-auto-banner" data-auto-banner hidden></div>'+
          [['net','电源网络'],['load_ref','负载位号'],['step_a','阶跃 A'],['slew_a_per_us','斜率 A/µs'],['loop_bandwidth_hz','环路带宽 Hz'],
           ['f_min_hz','起始频率 Hz'],['f_max_hz','终止频率 Hz'],['n_points','频点数'],
           ['total_tolerance','总容差 mV'],['dc_tolerance','直流容差 mV'],['ac_tolerance','交流容差 mV'],
           ['dc_accuracy_pct_or_v','稳压精度 V 或 %'],['ripple_mv','纹波峰值 mV'],['load_line_ohm','负载线 Ω'],
           ['ambient_temp_c','环境温度 °C'],['h_conv_w_m2k','对流系数 W/m²K'],['emissivity','热辐射率'],['dx_mm','网格 mm'],
           ['switch_net','开关网络'],['vin_v','输入电压 V'],['vout_v','输出电压 V'],['current_a','输出电流 A'],['frequency_hz','开关频率 Hz'],['phases','相数'],
           ['rise_ns','上升沿 ns'],['fall_ns','下降沿 ns'],['qrr_nc','恢复电荷 nC'],['dead_ns','死区 ns'],['loop_nh','回路电感 nH'],
           ['scan_radius_mm','搜索半径 mm'],['field_height_mm','切片高度 mm'],['victim_net','接收网络'],['high_margin_mv','高态容限 mV'],['low_margin_mv','低态容限 mV']].map(([k,t])=>
             '<label data-pi-field="'+k+'">'+t+'<input placeholder="使用配置" name="'+k+'" '+(/net|ref|accuracy|ripple/.test(k)?'':'type="number" min="0" step="any"')+'></label>').join('')+
          '<label data-pi-field="topology">开关拓扑<select name="topology"><option value="">使用配置</option><option value="buck">Buck</option><option value="boost">Boost</option></select></label>'+
          '<label data-pi-field="family">接收端<select name="family"><option value="">使用配置</option><option value="cmos">CMOS</option><option value="open_drain">开漏</option><option value="series">串联端接</option><option value="parallel">并联端接</option><option value="lvds">LVDS</option><option value="analog">模拟高阻</option><option value="undriven">无驱动</option></select></label>'+
          '<label data-pi-field="mesh_backend">直流网格<select name="mesh_backend"><option value="">使用配置</option><option value="fvm_cartesian">笛卡尔</option><option value="tri_p1">三角形</option></select></label>'+
          '<div class="pi-actions-row">'+
            '<button type="submit" class="pi-run">计算</button><button type="button" data-save>保存配置到意图</button>'+
            '<button type="button" data-import>导入功率树与模型</button><input type="file" multiple hidden data-model-files>'+
            '<button type="button" data-export disabled>导出结果</button>'+
          '</div>'+
          '<details class="pi-subdrawer" data-intent-drawer><summary>电源树器件表（稳压器 / 负载，可直接表格编辑）</summary><div data-intent-tables></div></details>'+
          '<details class="pi-subdrawer"><summary>高级 JSON（仅排查 / 批量导入用，常规参数请直接在上方表单填写）</summary><p class="pi-hint">功率树和器件模型放在 intent 内。多个纹波峰值用英文逗号分隔，留空沿用当前工程。</p><textarea aria-label="分析参数 JSON" name="advanced" rows="8" spellcheck="false"></textarea></details>'+
          '</form><div class="pi-main pi-stack"></div>';
        document.body.appendChild(dialog);
        const form=dialog.querySelector('form'), main=dialog.querySelector('.pi-main');
        const download=dialog.querySelector('[data-export]');
        const config=(opts)=>{
          const forSave = Boolean(opts && opts.forSave);
          const cfg=parseAdvancedJson(form);
          const allowed = forSave ? null : (tabFields[active] || null);
          const src={}, receiver={};
          for(const input of form.elements) if(input.name && input.name!=='advanced' && input.value.trim()) {
            const key=input.name;
            if (allowed && !allowed.has(key)) continue;
            const value=input.type==='number'?Number(input.value):input.value.trim();
            if (sourceFields.has(key)) src[key]=value;
            else if (['family','high_margin_mv','low_margin_mv'].includes(key)) receiver[key]=value;
            else if (key==='ripple_mv') {
              const peaks=value.split(/[,，]/).map(v=>v.trim()?Number(v):NaN);
              if(peaks.some(x=>!Number.isFinite(x)||x<0)) throw Error('纹波峰值需要非负数。');
              cfg.ripple_mv=peaks;
            } else if(key!=='victim_net') cfg[key]=value;
          }
          const includeNoise = forSave || active === 'crosstalk';
          if (includeNoise) {
            if(Object.keys(src).length || (cfg.switch_net && cfg.switchers?.length)) {
              cfg.switchers=cfg.switchers||[];
              const first=cfg.switchers[0]||{};
              const net=cfg.switch_net||first.net;
              if(!net) throw Error('请指定开关网络。');
              cfg.switchers[0]={...first,...src,net};
            }
            const victim=form.elements.victim_net.value.trim();
            if(victim) {
              cfg.victims=[victim];
              cfg.receivers=cfg.receivers||{};
              cfg.receivers[victim]={...cfg.receivers[victim],...receiver};
            } else if(Object.keys(receiver).length) throw Error('请指定接收网络。');
          } else {
            delete cfg.switchers;
            delete cfg.switch_net;
            delete cfg.victims;
            delete cfg.receivers;
          }
          cfg.intent = {
            ...(cfg.intent && typeof cfg.intent === 'object' ? cfg.intent : {}),
            regulators: draftIntent.regulators,
            loads: draftIntent.loads,
            series_links: normalizeSeriesLinks(draftIntent.series_links),
            models: draftIntent.models,
          };
          return cfg;
        };
        const invalidate=()=>{
          serial++;last=null;download.disabled=true;
          form.querySelector('.pi-run').disabled=false;
          if (!main.querySelector('.pi-section')) {
            main.textContent='设置已更新，点击「计算」查看结果。';
          }
        };
        form.oninput=(e)=>{
          if (e && e.target && e.target.closest && e.target.closest('[data-intent-tables]')) return;
          invalidate();
        };
        const picker=form.querySelector('[data-model-files]');
        form.querySelector('[data-import]').onclick=()=>picker.click();
        picker.onchange=async()=>{
          if(!picker.files.length || token!==state.boardToken) return;
          const id=++serial;
          try {
            const cfg=parseAdvancedJson(form);
            const input=Array.from(picker.files);
            if(input.length>128||input.reduce((n,f)=>n+f.size,0)>8*1024*1024) throw Error('单次最多导入 128 个文件，共 8 MiB。');
            const files=await Promise.all(input.map(async f=>({name:f.name,text:await f.text()})));
            if(id!==serial) return;
            const reply=await bridgeRequest('/api/v1/integrity','POST',{board_token:token,action:'hydrate',intent:cfg.intent,files});
            if(id!==serial || token!==state.boardToken || reply.board_token!==token) return;
            const {analysis,...intent}=reply.intent;
            draftIntent = {
              regulators: Array.isArray(intent.regulators) ? JSON.parse(JSON.stringify(intent.regulators)) : [],
              loads: Array.isArray(intent.loads) ? JSON.parse(JSON.stringify(intent.loads)) : [],
              series_links: normalizeSeriesLinks(Array.isArray(intent.series_links) ? JSON.parse(JSON.stringify(intent.series_links)) : []),
              models: intent.models && typeof intent.models === 'object' ? JSON.parse(JSON.stringify(intent.models)) : {},
            };
            form.elements.advanced.value=JSON.stringify({...analysis,...cfg,intent},null,2);
            syncFormFromConfig(form, analysis);
            renderStructuredIntentTables(form, invalidate);
            const tblDrawer = form.querySelector('[data-intent-drawer]');
            if (tblDrawer) tblDrawer.open = true;
            renderAutoBanner();
            main.textContent='已导入 '+files.length+' 个文件。可在上方「电源树器件表」直接核对修改，保存后写入工程。';
            EpTelemetry.trackPrimaryAction('physics','integrity_import');
          } catch(err) { if(id===serial) main.textContent=err.message; }
          finally { picker.value=''; }
        };
        const collectAutoData=()=>{
          const intentData=state.intentData||{};
          const inference=intentData.analysis?.inference||null;
          const loads=Array.isArray(intentData.loads)?intentData.loads:[];
          const switchers=Array.isArray(intentData.analysis?.switchers)?intentData.analysis.switchers:[];
          const seen=new Set();
          const probes=[];
          const pushProbe=(net,refdes,tag)=>{
            if(!net||!refdes) return;
            const k=net+'\u0000'+refdes;
            if(seen.has(k)) return;
            seen.add(k);
            probes.push({net,refdes,tag:tag||''});
          };
          const pp=Array.isArray(inference?.primary_probe)&&inference.primary_probe.length>=2?inference.primary_probe:null;
          if(pp) pushProbe(String(pp[0]),String(pp[1]),'默认');
          for(const l of loads) {
            if(l&&l.net&&l.refdes) {
              const cur=Number.isFinite(Number(l.current_a))?Number(l.current_a).toFixed(3)+' A':'';
              pushProbe(String(l.net),String(l.refdes),cur);
            }
          }
          const loadFlow=inference?.load_flow_a&&typeof inference.load_flow_a==='object'?inference.load_flow_a:null;
          if(loadFlow) {
            for(const [net,refMap] of Object.entries(loadFlow)) {
              if(!refMap||typeof refMap!=='object') continue;
              for(const [refdes,amps] of Object.entries(refMap)) {
                const cur=Number.isFinite(Number(amps))?'上游折算 '+Number(amps).toFixed(3)+' A':'上游折算';
                pushProbe(String(net),String(refdes),cur);
              }
            }
          }
          return {inference,pp,probes,switchers};
        };
        const renderAutoBanner=()=>{
          const banner=form.querySelector('[data-auto-banner]');
          if(!banner) return;
          const {inference,pp,probes,switchers}=collectAutoData();
          if(active==='crosstalk') {
            const swNets=switchers.filter(s=>s&&s.net);
            if(swNets.length) {
              if(!form.elements.switch_net.value.trim()) {
                form.elements.switch_net.value=String(swNets[0].net);
              }
              const curSw=form.elements.switch_net.value.trim();
              const opts=swNets.map(s=>{
                const net=String(s.net);
                const topo=s.topology?' ('+String(s.topology).toUpperCase()+')':'';
                const loops=Array.isArray(s.hot_loops)&&s.hot_loops.length?' · '+s.hot_loops.length+' 段热回路':'';
                return '<option value="'+escapeHtml(net)+'"'+(curSw===net?' selected':'')+'>'+escapeHtml(net+topo+loops)+'</option>';
              }).join('');
              banner.hidden=false;
              banner.innerHTML='<span class="pi-auto-banner-msg">已从自动电源树识别 '+swNets.length+' 路开关节点，可直接点击「计算」或切换开关网络：</span>'+
                '<select class="pi-auto-pick" data-switch-pick aria-label="快捷选择自动识别的开关网络">'+opts+'</select>';
              const sel=banner.querySelector('[data-switch-pick]');
              if(sel) sel.onchange=()=>{
                form.elements.switch_net.value=sel.value;
                invalidate();
              };
              return;
            }
            if(inference) {
              banner.hidden=false;
              banner.innerHTML='<span class="pi-auto-banner-msg">自动电源树未发现可追踪的开关节点，可手动填写开关网络进行预览。</span>';
              return;
            }
            banner.hidden=true;
            banner.innerHTML='';
            return;
          }
          if(!inference && !probes.length) {
            banner.hidden=true;
            banner.innerHTML='';
            return;
          }
          const msg=pp
            ? '已从工程自动重建电源树（默认探针：'+escapeHtml(pp[0])+' · '+escapeHtml(pp[1])+'），可直接点击「计算」'
            : '已从工程自动识别 '+probes.length+' 个供电探针，可快捷选择或直接点击「计算」';
          const curKey=form.elements.net.value.trim()+'\u0000'+form.elements.load_ref.value.trim();
          const opts=['<option value="">— 快捷切换推断探针 —</option>'].concat(
            probes.map(p=>{
              const val=p.net+'\u0000'+p.refdes;
              const txt=p.net+' · '+p.refdes+(p.tag?' ('+p.tag+')':'');
              return '<option value="'+escapeHtml(val)+'"'+(curKey===val?' selected':'')+'>'+escapeHtml(txt)+'</option>';
            })
          ).join('');
          banner.hidden=false;
          banner.innerHTML='<span class="pi-auto-banner-msg">'+msg+'</span>'+
            (probes.length?'<select class="pi-auto-pick" data-probe-pick aria-label="快捷切换自动推断探针">'+opts+'</select>':'');
          const sel=banner.querySelector('[data-probe-pick]');
          if(sel) sel.onchange=()=>{
            if(!sel.value) return;
            const [net,refdes]=sel.value.split('\u0000');
            form.elements.net.value=net||'';
            form.elements.load_ref.value=refdes||'';
            invalidate();
          };
        };
        dialog._renderAutoBanner=renderAutoBanner;
        dialog._renderTables=()=>renderStructuredIntentTables(form, invalidate);
        dialog.querySelector('[data-close]').onclick=()=>dialog.close();
        dialog.onclose=()=>{serial++;form.querySelector('.pi-run').disabled=false;};
        dialog.querySelectorAll('[data-analysis]').forEach(el=>el.onclick=()=>open(el.dataset.analysis));
        dialog.querySelector('[data-save]').onclick=async()=>{
          if(token!==state.boardToken) return;
          const saveBtn = dialog.querySelector('[data-save]');
          try {
            const {intent={},...analysis}=config({ forSave: true });
            state.intentData={...state.intentData,...intent,schema_version:'0.2',analysis};
            state.intentDirty=true;
            if (saveBtn) saveBtn.disabled = true;
            await saveIntentToBridge();
            if (saveBtn) {
              const orig = saveBtn.textContent;
              saveBtn.textContent = '已保存 ✓';
              setTimeout(() => { saveBtn.textContent = orig; }, 1800);
            }
            EpTelemetry.trackPrimaryAction('physics','integrity_save');
            if (dialog.open && active) {
              form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event('submit', { cancelable: true }));
            }
          } catch(e) { main.textContent=e.message; }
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
        form.onsubmit=async e=>{
          e.preventDefault();
          if (token!==state.boardToken) {dialog.close();return;}
          let cfg;
          try {
            cfg=config({ forSave: false });
          } catch(err) {
            main.textContent=err.message;
            return;
          }
          const guard = await PerformanceGuard.confirmBeforeSolve({
            taskLabel: '电源完整性分析（' + (titles[active] || active) + '）',
            dxMm: cfg && cfg.dx_mm,
            triggerSource: 'manual',
            onResume: () => {
              if (dialog && dialog.open) {
                form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event('submit', { cancelable: true }));
              }
            },
          });
          if (!guard.allowed) {
            main.textContent='已暂缓求解：大型工程未启动计算，准备好后可点击「计算」或「重新发起求解」。';
            return;
          }
          const endPerfTask = PerformanceGuard.beginPerfTask(guard);
          const id=++serial;
          const submit=form.querySelector('.pi-run');
          submit.disabled=true;last=null;download.disabled=true;
          main.textContent=guard.performanceMode ? '性能模式 · 正在计算…' : '正在计算…';
          EpTelemetry.trackPrimaryAction('physics','integrity_run');
          try {
            const reqPayload = PerformanceGuard.applyPayload({board_token:token,action:active,config:cfg}, guard);
            const response=await bridgeRequest(
              '/api/v1/integrity',
              'POST',
              reqPayload,
              PerformanceGuard.mergeRequestOptions({timeoutMs:180000}, guard)
            );
            if(id!==serial || token!==state.boardToken || response.board_token!==token) return;
            last=response;download.disabled=false;
            IntegrityView.mount(main,response,item=>{dialog.close();locateTarget(item);});
          } catch(err) { if(id===serial) main.textContent=err.message; }
          finally {
            endPerfTask();
            if(id===serial) submit.disabled=false;
          }
        };
      }
      if (token!==state.boardToken) {
        token=state.boardToken;
        const form=dialog.querySelector('form');
        form.reset();
        const {regulators,loads,series_links,models,analysis}=state.intentData||{};
        draftIntent = {
          regulators: Array.isArray(regulators) ? JSON.parse(JSON.stringify(regulators)) : [],
          loads: Array.isArray(loads) ? JSON.parse(JSON.stringify(loads)) : [],
          series_links: normalizeSeriesLinks(Array.isArray(series_links) ? JSON.parse(JSON.stringify(series_links)) : []),
          models: models && typeof models === 'object' ? JSON.parse(JSON.stringify(models)) : {},
        };
        form.elements.advanced.value=JSON.stringify({...analysis,intent:draftIntent},null,2);
        syncFormFromConfig(form, analysis);
        const pp=Array.isArray(analysis?.inference?.primary_probe)&&analysis.inference.primary_probe.length>=2
          ? analysis.inference.primary_probe : null;
        if (pp) {
          if (!form.elements.net.value.trim()) form.elements.net.value=String(pp[0]);
          if (!form.elements.load_ref.value.trim()) form.elements.load_ref.value=String(pp[1]);
        } else if (!form.elements.net.value.trim()) {
          form.elements.net.value=$('railSelect')?.value||'';
        }
        if (dialog._renderTables) dialog._renderTables();
      }
      active=action;serial++;last=null;
      dialog.querySelector('[data-export]').disabled=true;
      dialog.querySelector('.pi-run').disabled=false;
      dialog.querySelectorAll('[data-analysis]').forEach(el=>el.setAttribute('aria-pressed',String(action===el.dataset.analysis)));
      const visibleFields = tabFields[action] || tabFields.zprofile;
      dialog.querySelectorAll('label[data-pi-field]').forEach(label=>{
        const name=label.dataset.piField;
        label.style.display=visibleFields.has(name)?'':'none';
      });
      if (dialog._renderAutoBanner) dialog._renderAutoBanner();
      dialog.querySelector('.pi-main').textContent='核对上方表单参数后点击「计算」。稳压器与负载可在下方器件表中直接编辑，无需手动修改 JSON。';
      if(!dialog.open) dialog.showModal();
      EpTelemetry.trackPrimaryAction('physics','integrity_'+action);
    }
    document.addEventListener('click',e=>{
      const target=e.target.closest?.('[data-integrity-open]');
      if(target) open(target.dataset.integrityOpen);
    });
    if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
      EpConfigBus.registerHandler('integrity', {
        domains: ['power_intent', 'design_rules'],
        isActive: () => Boolean(dialog && dialog.open),
        onInvalidate: () => {
          serial++;
          last = null;
        },
        onReload: () => {
          if (!dialog || !dialog.open || token !== state.boardToken) return;
          const form = dialog.querySelector('form');
          const { regulators, loads, series_links, models, analysis } = state.intentData || {};
          draftIntent = {
            regulators: Array.isArray(regulators) ? JSON.parse(JSON.stringify(regulators)) : [],
            loads: Array.isArray(loads) ? JSON.parse(JSON.stringify(loads)) : [],
            series_links: normalizeSeriesLinks(Array.isArray(series_links) ? JSON.parse(JSON.stringify(series_links)) : []),
            models: models && typeof models === 'object' ? JSON.parse(JSON.stringify(models)) : {},
          };
          if (form) {
            form.elements.advanced.value = JSON.stringify({ ...analysis, intent: draftIntent }, null, 2);
            syncFormFromConfig(form, analysis);
            if (dialog._renderTables) dialog._renderTables();
            if (dialog._renderAutoBanner) dialog._renderAutoBanner();
            if (active) {
              form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event('submit', { cancelable: true }));
            }
          }
        },
      });
    }
  })();
