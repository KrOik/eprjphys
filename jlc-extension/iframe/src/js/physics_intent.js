  // ===== Phase 2: Visual Boundary Condition Editor & power-intent.yaml =====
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
        comps.push({
          refdes: ref,
          role: 'sink',
          pad_count: 1,
          current_a: sinkCurr[ref] != null ? String(sinkCurr[ref]) : '',
          weight: sinkW[ref] != null ? String(sinkW[ref]) : '',
        });
      }
      for (const ref of caps) {
        if (!ref || seen.has(ref)) continue;
        seen.add(ref);
        comps.push({ refdes: ref, role: 'ignore', pad_count: 1, current_a: '', weight: '' });
      }
      map[r.net] = comps;
    }
    return map;
  }

  function applyIntentResponseToState(resp, targetNet) {
    if (!resp || typeof resp !== 'object') return;
    state.intentSource = resp.source || 'draft';
    if (typeof resp.intent_path === 'string' && resp.intent_path) {
      state.intentPath = resp.intent_path;
      const pathEl = $('intentPathInput');
      if (pathEl && !pathEl.value.trim()) {
        pathEl.value = resp.intent_path;
      }
    }
    if (resp.intent && typeof resp.intent === 'object') {
      state.intentData = resp.intent;
      if (Array.isArray(resp.intent.rails)) {
        const fromIntent = seedRailRolesFromRails(resp.intent.rails);
        for (const [n, comps] of Object.entries(fromIntent)) {
          if (comps.length > 0) state.railRolesByNet[n] = comps;
        }
      }
      if (Array.isArray(resp.intent.devices)) {
        state.devicePowers = resp.intent.devices.map((d) => {
          const numOrNull = (v) => (v != null && v !== '' && Number.isFinite(Number(v)) ? Number(v) : null);
          const fp = Array.isArray(d.footprint_size_mm) && d.footprint_size_mm.length >= 2
            ? [Number(d.footprint_size_mm[0]), Number(d.footprint_size_mm[1])]
            : null;
          return Object.assign({}, d, {
            refdes: String(d.refdes || ''),
            dissipation_w: d.dissipation_w != null && Number.isFinite(Number(d.dissipation_w))
              ? String(d.dissipation_w)
              : '',
            theta_ja_c_per_w: numOrNull(d.theta_ja_c_per_w),
            theta_jb_c_per_w: numOrNull(d.theta_jb_c_per_w),
            theta_jc_c_per_w: numOrNull(d.theta_jc_c_per_w),
            heatsink_rth_c_per_w: numOrNull(d.heatsink_rth_c_per_w),
            tj_max_c: numOrNull(d.tj_max_c),
            package_family: d.package_family != null ? String(d.package_family) : '',
            layer: d.layer != null ? String(d.layer) : '',
            footprint_size_mm: fp && fp.every(Number.isFinite) ? fp : null,
            note: String(d.note || ''),
          });
        });
      }
    }
    const ar = resp.active_rail_roles;
    if (ar && ar.net && Array.isArray(ar.components) && ar.components.length > 0) {
      state.railRolesByNet[ar.net] = ar.components.map((c) => {
        const rawRole = String(c.role || '').toLowerCase();
        const role = rawRole === 'source' ? 'source' : (rawRole === 'sink' || rawRole === 'load' ? 'sink' : 'ignore');
        return {
          refdes: String(c.refdes || ''),
          role,
          pad_count: Number(c.pad_count || 1),
          current_a: c.current_a != null && Number.isFinite(Number(c.current_a)) ? String(c.current_a) : '',
          weight: c.weight != null && Number.isFinite(Number(c.weight)) ? String(c.weight) : '',
        };
      });
    } else if (ar && ar.net) {
      const seeded = seedRailRolesFromRails([ar]);
      if (seeded[ar.net] && seeded[ar.net].length > 0) {
        state.railRolesByNet[ar.net] = seeded[ar.net];
      }
    }
    if (targetNet && !state.railRolesByNet[targetNet]) {
      const r = state.rails.find((x) => x.net === targetNet);
      if (r) {
        state.railRolesByNet[targetNet] = seedRailRolesFromRails([r])[targetNet] || [];
      }
    }
    state.intentDirty = false;
    updateIntentToggleLabel();
    renderIntentDrawer();
  }

  function getActiveBoundaryOverrides(net) {
    const out = {};
    const comps = net ? state.railRolesByNet[net] : null;
    if (Array.isArray(comps) && comps.length > 0) {
      const srcRefs = [];
      const snkRefs = [];
      const sinkCurrents = {};
      const sinkWeights = {};
      for (const c of comps) {
        if (!c || !c.refdes) continue;
        if (c.role === 'source') {
          srcRefs.push(c.refdes);
        } else if (c.role === 'sink') {
          snkRefs.push(c.refdes);
          const cur = parseFloat(c.current_a);
          if (Number.isFinite(cur) && cur > 0) {
            sinkCurrents[c.refdes] = cur;
          }
          const wt = parseFloat(c.weight);
          if (Number.isFinite(wt) && wt > 0) {
            sinkWeights[c.refdes] = wt;
          }
        }
      }
      if (srcRefs.length > 0) out.source_refs = srcRefs;
      if (snkRefs.length > 0) out.sink_refs = snkRefs;
      if (Object.keys(sinkCurrents).length > 0) out.sink_currents = sinkCurrents;
      if (Object.keys(sinkWeights).length > 0) out.sink_weights = sinkWeights;
    }
    const devMap = {};
    for (const d of (state.devicePowers || [])) {
      const ref = String(d.refdes || '').trim();
      const pw = parseFloat(d.dissipation_w);
      if (ref && Number.isFinite(pw) && pw > 0) {
        devMap[ref] = pw;
      }
    }
    if (Object.keys(devMap).length > 0) {
      out.device_powers_w = devMap;
    }
    return out;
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
    for (const [net, comps] of Object.entries(state.railRolesByNet || {})) {
      const entry = railsByNet.get(net) || { net };
      const srcRefs = [];
      const snkRefs = [];
      const sinkCurrents = {};
      const sinkWeights = {};
      for (const c of (comps || [])) {
        if (!c || !c.refdes) continue;
        if (c.role === 'source') srcRefs.push(c.refdes);
        else if (c.role === 'sink') {
          snkRefs.push(c.refdes);
          const cur = parseFloat(c.current_a);
          if (Number.isFinite(cur) && cur > 0) sinkCurrents[c.refdes] = cur;
          const wt = parseFloat(c.weight);
          if (Number.isFinite(wt) && wt > 0) sinkWeights[c.refdes] = wt;
        }
      }
      const limits = Object.assign({}, entry.load_limits_a);
      for (const c of comps) {
        if (c.limitEdit === undefined) continue;
        if (c.limitEdit === '') delete limits[c.refdes];
        else limits[c.refdes] = Number(c.limitEdit);
      }
      if (Object.keys(limits).length) entry.load_limits_a = limits;
      else delete entry.load_limits_a;
      if (comps.supplyEdit !== undefined) {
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
      if (net === activeNet) {
        const vVal = parseFloat($('inputVoltage').value);
        const iVal = parseFloat($('inputCurrent').value);
        if (Number.isFinite(vVal) && vVal > 0) entry.nominal_voltage_v = vVal;
        if (Number.isFinite(iVal) && iVal > 0) entry.max_current_a = iVal;
        else if (!$('inputCurrent').value.trim()) delete entry.max_current_a;
      }
      entry.confirmed = true;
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
        const out = Object.assign({}, d, {
          refdes: String(d.refdes).trim(),
          dissipation_w: parseFloat(d.dissipation_w),
          confirmed: true,
          note: String(d.note || '').trim(),
        });
        for (const nk of ['theta_ja_c_per_w', 'theta_jb_c_per_w', 'theta_jc_c_per_w', 'heatsink_rth_c_per_w', 'tj_max_c']) {
          if (out[nk] != null && out[nk] !== '' && Number.isFinite(Number(out[nk]))) out[nk] = Number(out[nk]);
          else delete out[nk];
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
  function captureIntentRequest(net) {
    const version = ++intentRequestVersion;
    const token = state.boardToken;
    const selection = state.railSelectionVersion;
    const read = state.boardReadVersion;
    return () => version === intentRequestVersion && token === state.boardToken &&
      selection === state.railSelectionVersion && read === state.boardReadVersion &&
      !state.boardDirty && net === ($('railSelect')?.value || '');
  }

  async function loadIntentFromBridge(opts) {
    const o = opts || {};
    if (!state.boardToken) {
      if (!o.silent) showBanner('请先读取 PCB 后再加载 power-intent.yaml。', 'warn');
      return;
    }
    const net = $('railSelect') ? $('railSelect').value : '';
    const pathInput = $('intentPathInput') ? $('intentPathInput').value.trim() : '';
    const current = captureIntentRequest(net);
    const params = new URLSearchParams();
    params.set('board_token', state.boardToken);
    if (net) params.set('net', net);
    if (pathInput) params.set('intent_path', pathInput);
    try {
      const resp = await bridgeRequest('/api/v1/intent?' + params.toString(), 'GET', null, { timeoutMs: 15000 });
      if (!current()) return;
      applyIntentResponseToState(resp, net);
      if (!o.silent) {
        const srcText = resp.source === 'file' ? ('文件 ' + (resp.intent_path || 'power-intent.yaml')) : '当前工程自动识别';
        showBanner('已加载边界条件与电源意图（来源：' + srcText + '）。', 'ok');
      }
    } catch (err) {
      if (!o.silent) {
        showErrorBanner(err, '加载 power-intent.yaml 失败');
      }
    }
  }

  async function saveIntentToBridge() {
    if (!state.boardToken) {
      showBanner('请先读取 PCB 后再保存 power-intent.yaml。', 'warn');
      return;
    }
    const net = $('railSelect') ? $('railSelect').value : '';
    const pathInput = $('intentPathInput') ? $('intentPathInput').value.trim() : '';
    const current = captureIntentRequest(net);
    const intentPayload = buildIntentPayloadForSave();
    $('btnSaveIntent').disabled = true;
    try {
      const body = {
        board_token: state.boardToken,
        intent: intentPayload,
        save_to_disk: true,
      };
      if (pathInput) body.intent_path = pathInput;
      const resp = await bridgeRequest('/api/v1/intent', 'POST', body, { timeoutMs: 15000 });
      if (!current()) return;
      state.intentDirty = false;
      state.intentSource = resp.saved_path ? 'file' : 'memory';
      if (resp.saved_path) {
        state.intentPath = resp.saved_path;
        if ($('intentPathInput') && !$('intentPathInput').value.trim()) {
          $('intentPathInput').value = resp.saved_path;
        }
      }
      if (resp.intent) state.intentData = resp.intent;
      invalidateBoardClientCache(state.geometryHash || state.boardToken);
      updateIntentToggleLabel();
      renderIntentDrawer();
      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
        EpConfigBus.emitChange(['power_intent'], { source: 'intent_drawer' });
      }
      const targetMsg = resp.saved_path ? ('已保存到 ' + resp.saved_path) : '已应用到当前工程内存缓存';
      showBanner('边界条件与 power-intent.yaml ' + targetMsg + '，后续检查将自动生效。', 'ok');
    } catch (err) {
      showErrorBanner(err, '保存 power-intent.yaml 失败');
    } finally {
      if (!state.txRunning) $('btnSaveIntent').disabled = !state.boardToken;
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
      state.railRolesByNet[net] = comps;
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
    for (const s of snks) {
      const v = parseFloat(s.current_a);
      if (Number.isFinite(v) && v > 0) {
        explicitSum += v;
        hasExplicit = true;
      }
    }
    const sumParts = [
      '源(' + srcs.length + '): ' + (srcs.slice(0, 3).join(',') || '未指定'),
      '载(' + snks.length + '): ' + (snks.slice(0, 4).map((x) => x.refdes).join(',') || '未指定'),
    ];
    if (hasExplicit) sumParts.push('已设电流合计 ' + EDS.currents([explicitSum]));
    sumEl.textContent = sumParts.join('  |  ');
    sumEl.title = sumEl.textContent;
    if (badgeEl) badgeEl.textContent = net + ' · ' + comps.length + ' 器件';

    const rail = state.intentData?.rails?.find(r => r.net === net) || state.rails.find(r => r.net === net);
    const supply = comps.supplyEdit ?? rail?.supply_limit_a ?? '';
    const budgetHtml = '<label class="role-row">全轨供电预算 (A)' +
      '<input type="number" step="any" min="0" class="mini-num role-limit" value="' +
      escapeHtml(String(supply)) + '" placeholder="未知" />保存后复算</label>';
    const renderRoleRow = (c, idx) => {
      const isSrc = c.role === 'source';
      const isSnk = c.role === 'sink';
      const isIgn = c.role === 'ignore';
      const padTag = c.pad_count > 1 ? ' <span class="unit-label">×' + c.pad_count + '</span>' : '';
      const sinkInputs = isSnk
        ? '<input type="number" step="0.1" min="0" class="mini-num role-curr" data-idx="' + idx + '" value="' + escapeHtml(c.current_a) + '" placeholder="A" title="该负载器件独立电流 (A)，留空按总电流分配" />' +
          '<span class="unit-label">A</span>' +
          '<input type="number" step="any" min="0" class="mini-num role-limit" data-idx="' + idx +
          '" value="' + escapeHtml(String(c.limitEdit ?? rail?.load_limits_a?.[c.refdes] ?? '')) +
          '" placeholder="限值" title="本轨该支路输入电流限值 (A)，保存后复算" />' +
          '<input type="number" step="0.1" min="0" class="mini-num role-wt" data-idx="' + idx + '" value="' + escapeHtml(c.weight) + '" placeholder="权重" title="相对电流权重（可选）" />'
        : '<span class="unit-label" style="margin-left:4px;">' + (isSrc ? '供电端' : '不计入负载') + '</span>';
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
      ? '<details class="role-ignored-group"><summary class="field-label" style="cursor:pointer;padding:4px 0;">已自动忽略的滤波电容/辅助器件 (' + ignoredRows.length + ' 个，点击展开调整)</summary>' +
        ignoredRows.join('') + '</details>'
      : '';
    bodyEl.innerHTML = budgetHtml + activeRows.join('') + ignoredGroupHtml;
    bodyEl.querySelectorAll('.role-limit').forEach(inp => {
      inp.addEventListener('change', () => {
        if (inp.validity.badInput || (inp.value && !(Number(inp.value) > 0))) {
          showBanner('电流限值应大于零，未知时留空。', 'warn');
          renderRoleEditor();
          return;
        }
        if (inp.hasAttribute('data-idx')) comps[Number(inp.dataset.idx)].limitEdit = inp.value;
        else comps.supplyEdit = inp.value;
        state.intentDirty = true;
        updateIntentToggleLabel();
      });
    });

    bodyEl.querySelectorAll('.role-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const idx = Number(btn.getAttribute('data-idx'));
        const nextRole = btn.getAttribute('data-role');
        if (!comps[idx] || comps[idx].role === nextRole) return;
        comps[idx].role = nextRole;
        state.intentDirty = true;
        updateIntentToggleLabel();
        renderRoleEditor();
      });
    });
    bodyEl.querySelectorAll('.role-curr').forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        if (!comps[idx]) return;
        comps[idx].current_a = inp.value.trim();
        state.intentDirty = true;
        updateIntentToggleLabel();
        renderRoleEditor();
      });
    });
    bodyEl.querySelectorAll('.role-wt').forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        if (!comps[idx]) return;
        comps[idx].weight = inp.value.trim();
        state.intentDirty = true;
        updateIntentToggleLabel();
      });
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
      return '<div class="dev-row-wrap" style="margin-bottom:4px;">' +
        '<div class="dev-row">' +
          '<input type="text" class="mini-txt dev-ref" data-idx="' + idx + '" value="' + escapeHtml(d.refdes) + '" placeholder="如 U1" title="器件位号 (RefDes)" />' +
          '<input type="number" step="0.1" min="0" class="mini-num dev-watt" data-idx="' + idx + '" value="' + escapeHtml(d.dissipation_w) + '" placeholder="W" title="器件发热功耗 (Watts)" />' +
          '<span class="unit-label">W</span>' +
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
            '<label class="field-group"><span>θJC</span><input type="number" step="0.5" min="0" class="mini-num dev-2r-num" data-idx="' + idx + '" data-k="theta_jc_c_per_w" value="' + escapeHtml(d.theta_jc_c_per_w != null ? String(d.theta_jc_c_per_w) : '') + '" placeholder="°C/W" /></label>' +
            '<label class="field-group"><span>散热片Rth</span><input type="number" step="0.5" min="0" class="mini-num dev-2r-num" data-idx="' + idx + '" data-k="heatsink_rth_c_per_w" value="' + escapeHtml(d.heatsink_rth_c_per_w != null ? String(d.heatsink_rth_c_per_w) : '') + '" placeholder="°C/W" /></label>' +
            '<label class="field-group"><span>Tj_max</span><input type="number" step="5" min="25" max="200" class="mini-num dev-2r-num" data-idx="' + idx + '" data-k="tj_max_c" value="' + escapeHtml(d.tj_max_c != null ? String(d.tj_max_c) : '') + '" placeholder="°C" /></label>' +
            '<label class="field-group"><span>封装族</span><input type="text" class="mini-txt dev-2r-txt" data-idx="' + idx + '" data-k="package_family" value="' + escapeHtml(d.package_family || '') + '" placeholder="QFN/SOIC" /></label>' +
            '<label class="field-group"><span>所在层</span><input type="text" class="mini-txt dev-2r-txt" data-idx="' + idx + '" data-k="layer" value="' + escapeHtml(d.layer || '') + '" placeholder="Top/Bottom" /></label>' +
            '<label class="field-group"><span>外形(mm)</span><input type="text" class="mini-txt dev-2r-fp" data-idx="' + idx + '" value="' + escapeHtml(fpStr) + '" placeholder="如 5x5" /></label>' +
          '</div>' +
        '</details>' +
      '</div>';
    }).join('');

    bodyEl.querySelectorAll('.dev-2r-preset').forEach((sel) => {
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
        state.intentDirty = true;
        updateIntentToggleLabel();
        renderDevicePowerEditor();
      });
    });

    bodyEl.querySelectorAll('.dev-ref').forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        if (!state.devicePowers[idx]) return;
        state.devicePowers[idx].refdes = inp.value.trim();
        state.intentDirty = true;
        updateIntentToggleLabel();
      });
    });
    bodyEl.querySelectorAll('.dev-watt').forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        if (!state.devicePowers[idx]) return;
        state.devicePowers[idx].dissipation_w = inp.value.trim();
        state.intentDirty = true;
        updateIntentToggleLabel();
      });
    });
    bodyEl.querySelectorAll('.dev-theta').forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        if (!state.devicePowers[idx]) return;
        const raw = inp.value.trim();
        const numVal = parseFloat(raw);
        state.devicePowers[idx].theta_ja_c_per_w = (raw !== '' && Number.isFinite(numVal) && numVal > 0) ? numVal : null;
        state.intentDirty = true;
        updateIntentToggleLabel();
      });
    });
    bodyEl.querySelectorAll('.dev-note').forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        if (!state.devicePowers[idx]) return;
        state.devicePowers[idx].note = inp.value.trim();
        state.intentDirty = true;
        updateIntentToggleLabel();
      });
    });
    bodyEl.querySelectorAll('.dev-2r-num').forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        const k = inp.getAttribute('data-k');
        if (!state.devicePowers[idx] || !k) return;
        const raw = inp.value.trim();
        const numVal = parseFloat(raw);
        state.devicePowers[idx][k] = (raw !== '' && Number.isFinite(numVal) && numVal >= 0) ? numVal : null;
        state.intentDirty = true;
        updateIntentToggleLabel();
      });
    });
    bodyEl.querySelectorAll('.dev-2r-txt').forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        const k = inp.getAttribute('data-k');
        if (!state.devicePowers[idx] || !k) return;
        state.devicePowers[idx][k] = inp.value.trim();
        state.intentDirty = true;
        updateIntentToggleLabel();
      });
    });
    bodyEl.querySelectorAll('.dev-2r-fp').forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        if (!state.devicePowers[idx]) return;
        const parts = inp.value.trim().split(/[xX×,\s]+/).map(Number);
        state.devicePowers[idx].footprint_size_mm = (parts.length >= 2 && Number.isFinite(parts[0]) && parts[0] > 0 && Number.isFinite(parts[1]) && parts[1] > 0)
          ? [parts[0], parts[1]]
          : null;
        state.intentDirty = true;
        updateIntentToggleLabel();
      });
    });
    bodyEl.querySelectorAll('.dev-del').forEach((btn) => {
      btn.addEventListener('click', () => {
        const idx = Number(btn.getAttribute('data-idx'));
        state.devicePowers.splice(idx, 1);
        state.intentDirty = true;
        updateIntentToggleLabel();
        renderDevicePowerEditor();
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
    let container = $('autoPowerTreeSummary');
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
          : ('输入源 → ' + escapeHtml(r.output_net || '—'));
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
          '<div class="apt-block-title">自动识别稳压级联（可直接修改电压 / 效率）</div>' +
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

    const summaryTag = inference && inference.method ? '自动识别初筛' : (regulators.length + ' 级稳压');
    container.innerHTML =
      '<summary>' +
        '<span>自动推断电源树与证据摘要</span>' +
        '<span class="field-label">' + escapeHtml(summaryTag) + '</span>' +
      '</summary>' +
      '<div class="intent-sec-body apt-body">' +
        '<div class="apt-badges">' + badges.join('') + '</div>' +
        (regTableHtml || flowTableHtml ? '<div class="apt-grid">' + regTableHtml + flowTableHtml + '</div>' : '') +
        provHtml +
      '</div>';

    container.querySelectorAll('.apt-reg-in').forEach((el) => {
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
        state.intentDirty = true;
        updateIntentToggleLabel();
      };
      el.addEventListener('change', handler);
      el.addEventListener('input', handler);
    });
  }

  function renderIntentDrawer() {
    renderAutoPowerTreeSummary();
    renderRoleEditor();
    renderDevicePowerEditor();
    updateIntentToggleLabel();
  }

