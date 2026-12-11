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
        state.devicePowers = resp.intent.devices.map((d) => ({
          refdes: String(d.refdes || ''),
          dissipation_w: d.dissipation_w != null && Number.isFinite(Number(d.dissipation_w))
            ? String(d.dissipation_w)
            : '',
          theta_ja_c_per_w: d.theta_ja_c_per_w != null && Number.isFinite(Number(d.theta_ja_c_per_w))
            ? Number(d.theta_ja_c_per_w)
            : null,
          note: String(d.note || ''),
        }));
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
          max_current_a: r.max_current_a || 1.0,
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
      }
      entry.confirmed = true;
      railsByNet.set(net, entry);
    }
    base.rails = Array.from(railsByNet.values());
    base.devices = (state.devicePowers || [])
      .filter((d) => String(d.refdes || '').trim() && Number.isFinite(parseFloat(d.dissipation_w)) && parseFloat(d.dissipation_w) >= 0)
      .map((d) => ({
        refdes: String(d.refdes).trim(),
        dissipation_w: parseFloat(d.dissipation_w),
        theta_ja_c_per_w: d.theta_ja_c_per_w != null ? Number(d.theta_ja_c_per_w) : undefined,
        confirmed: true,
        note: String(d.note || '').trim(),
      }));
    return base;
  }

  async function loadIntentFromBridge(opts) {
    const o = opts || {};
    if (!state.boardToken) {
      if (!o.silent) showBanner('请先读取 PCB 后再加载 power-intent.yaml。', 'warn');
      return;
    }
    const net = $('railSelect') ? $('railSelect').value : '';
    const pathInput = $('intentPathInput') ? $('intentPathInput').value.trim() : '';
    const params = new URLSearchParams();
    params.set('board_token', state.boardToken);
    if (net) params.set('net', net);
    if (pathInput) params.set('intent_path', pathInput);
    try {
      const resp = await bridgeRequest('/api/v1/intent?' + params.toString(), 'GET', null, { timeoutMs: 15000 });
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
    if (hasExplicit) sumParts.push('已设电流合计 ' + explicitSum.toFixed(2) + ' A');
    sumEl.textContent = sumParts.join('  |  ');
    sumEl.title = sumEl.textContent;
    if (badgeEl) badgeEl.textContent = net + ' · ' + comps.length + ' 器件';

    const renderRoleRow = (c, idx) => {
      const isSrc = c.role === 'source';
      const isSnk = c.role === 'sink';
      const isIgn = c.role === 'ignore';
      const padTag = c.pad_count > 1 ? ' <span class="unit-label">×' + c.pad_count + '</span>' : '';
      const sinkInputs = isSnk
        ? '<input type="number" step="0.1" min="0" class="mini-num role-curr" data-idx="' + idx + '" value="' + escapeHtml(c.current_a) + '" placeholder="A" title="该负载器件独立电流 (A)，留空按总电流分配" />' +
          '<span class="unit-label">A</span>' +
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
    bodyEl.innerHTML = activeRows.join('') + ignoredGroupHtml;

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
    bodyEl.innerHTML = devs.map((d, idx) =>
      '<div class="dev-row">' +
        '<input type="text" class="mini-txt dev-ref" data-idx="' + idx + '" value="' + escapeHtml(d.refdes) + '" placeholder="如 U1" title="器件位号 (RefDes)" />' +
        '<input type="number" step="0.1" min="0" class="mini-num dev-watt" data-idx="' + idx + '" value="' + escapeHtml(d.dissipation_w) + '" placeholder="W" title="器件发热功耗 (Watts)" />' +
        '<span class="unit-label">W</span>' +
        '<input type="text" class="mini-note dev-note" data-idx="' + idx + '" value="' + escapeHtml(d.note) + '" placeholder="备注 (MCU/DCDC/MOS)" />' +
        '<button type="button" class="btn btn-xs btn-ghost dev-del" data-idx="' + idx + '" title="移除该器件">×</button>' +
      '</div>'
    ).join('');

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
    bodyEl.querySelectorAll('.dev-note').forEach((inp) => {
      inp.addEventListener('change', () => {
        const idx = Number(inp.getAttribute('data-idx'));
        if (!state.devicePowers[idx]) return;
        state.devicePowers[idx].note = inp.value.trim();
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

  function renderIntentDrawer() {
    renderRoleEditor();
    renderDevicePowerEditor();
    updateIntentToggleLabel();
  }

