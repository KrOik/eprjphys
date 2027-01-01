  // ===== Shared Board Readiness, Stackup Preset & Unified Calibration Drawer =====
  const PhysicsReadiness = (() => {
    const READINESS_REASONS = {
      nominal_voltage_v: '额定电压',
      max_current_a: '最大电流',
      source_refs: '供电端',
      load_refs: '负载端',
      loss_tangent: '损耗角正切',
      permittivity: '介电常数',
      thickness_m: '介质厚度',
      rated_voltage_v: '电容耐压',
      target_ohm: '目标阻抗',
      interface_profile: '接口类型',
    };

    const esc = (v) => (typeof escapeHtml === 'function' ? escapeHtml(String(v ?? '')) : String(v ?? ''));

    /** @type {AbortController | null} */
    let activeController = null;
    let requestSeq = 0;
    let syncingAmbient = false;
    let syncingStackup = false;

    function getBoardLayerCount() {
      if (state.boardSummary && Array.isArray(state.boardSummary.layers)) {
        return state.boardSummary.layers.length;
      }
      return Number(
        state.boardSummary?.counts?.copper_layers ||
        state.boardSummary?.copper_layer_count ||
        0
      );
    }

    function hasHeuristicDefaults() {
      const intentRails = Array.isArray(state.intentData?.rails) ? state.intentData.rails : [];
      const confirmedByNet = new Map();
      for (const r of intentRails) {
        if (r && r.net) confirmedByNet.set(r.net, r.confirmed === true);
      }

      const rolesMap = state.railRolesByNet && typeof state.railRolesByNet === 'object'
        ? state.railRolesByNet
        : {};
      for (const [net, comps] of Object.entries(rolesMap)) {
        if (!Array.isArray(comps) || confirmedByNet.get(net) === true) continue;
        const roleMeta = /** @type {any} */ (comps);
        if (roleMeta._autoEstimatedSupply && roleMeta._supplyProv?.source === 'heuristic_default') {
          return true;
        }
        for (const c of comps) {
          if (!c) continue;
          if (c.role === 'sink' && c._autoEstimatedCurrent && c._currentSource === 'heuristic_default') {
            return true;
          }
          if (c.role === 'source' && c._sourceProv?.source === 'heuristic_default') {
            return true;
          }
        }
      }

      for (const r of intentRails) {
        if (!r || r.confirmed === true) continue;
        const fp = r.field_provenance && typeof r.field_provenance === 'object' ? r.field_provenance : null;
        if (!fp) continue;
        for (const meta of Object.values(fp)) {
          if (meta && meta.source === 'heuristic_default') return true;
        }
      }
      return false;
    }

    function getBadgeState() {
      if (!state.boardToken) {
        return { text: '待检查', cls: 'info', title: '同步 PCB 后自动检查板卡参数准备度' };
      }
      if (state.readinessLoading && state.readinessBoardToken !== state.boardToken) {
        return { text: '检查中…', cls: 'info', title: '正在后台检查板卡参数准备度' };
      }
      const data = state.readinessBoardToken === state.boardToken ? state.readinessData : null;
      if (data && typeof data === 'object') {
        const missing = Number(data.missing_count ?? (Array.isArray(data.items) ? data.items.length : 0));
        if (missing > 0) {
          return {
            text: '待补 ' + missing + ' 项',
            cls: 'warn',
            title: '检测到 ' + missing + ' 项待补板级参数，点击打开板卡准备度与校准抽屉',
          };
        }
        return {
          text: '输入齐备',
          cls: 'ok',
          title: '板级关键参数已齐备，点击查看叠层、环境温度与校准项',
        };
      }
      if (state.readinessError) {
        return { text: '待重试', cls: 'warn', title: '准备度检查失败：' + state.readinessError };
      }
      return { text: '待检查', cls: 'info', title: '点击查看板卡参数准备度与校准设置' };
    }

    function updateToggleUi() {
      const badge = getBadgeState();
      const heuristic = Boolean(state.boardToken) && hasHeuristicDefaults();
      const expanded = Boolean(state.readinessOpen);
      const fullTitle = heuristic
        ? badge.title + '（含未确认的启发式默认电流）'
        : badge.title;

      const pairs = [
        ['btnReadinessToggle', 'readinessBadge', 'readinessHeuristicDot'],
        ['btnStdReadinessToggle', 'stdReadinessBadge', 'stdReadinessHeuristicDot'],
      ];
      for (const [btnId, badgeId, dotId] of pairs) {
        const btn = typeof $ === 'function' ? $(btnId) : null;
        if (btn) {
          btn.setAttribute('aria-expanded', String(expanded));
          btn.title = fullTitle;
          if (btn.dataset) {
            if (heuristic) btn.dataset.heuristicDefault = 'true';
            else delete btn.dataset.heuristicDefault;
          }
        }
        const bEl = typeof $ === 'function' ? $(badgeId) : null;
        if (bEl) {
          bEl.textContent = badge.text;
          bEl.className = 'badge ' + badge.cls;
        }
        const dotEl = typeof $ === 'function' ? $(dotId) : null;
        if (dotEl) {
          dotEl.hidden = !heuristic;
        }
      }

      const banner = typeof $ === 'function' ? $('readinessHeuristicBanner') : null;
      if (banner) {
        banner.hidden = !heuristic;
      }
    }

    async function fetchStackupPresets(opts) {
      const o = opts || {};
      if (!o.force && Array.isArray(state._stackupPresetsCache) && state._stackupPresetsCache.length) {
        return state._stackupPresetsCache;
      }
      if (typeof bridgeRequest === 'function' && state.connected !== false) {
        try {
          const resp = await bridgeRequest('/api/v1/stackup/presets', 'GET', null, { timeoutMs: 8000 });
          if (resp && Array.isArray(resp.presets)) {
            AppStore.patchReadiness({ _stackupPresetsCache: resp.presets }, { silent: true });
          }
        } catch (_e) { /* graceful offline fallback */ }
      }
      return Array.isArray(state._stackupPresetsCache) ? state._stackupPresetsCache : [];
    }

    async function populateStackupSelect(selectEl, badgeEl, detectedId, opts) {
      if (!selectEl) return;
      const o = opts || {};
      const layerCnt = getBoardLayerCount();
      const pref = detectedId || state.intentData?.stackup_preset || state.boardSummary?.stackup_preset || '';
      if (o.fetchRemote && !Array.isArray(state._stackupPresetsCache)) {
        await fetchStackupPresets();
      }
      const fromStudy = Array.isArray(o.stackups)
        ? o.stackups.filter((s) => s && s.preset).map((s) => ({ id: String(s.preset), label: String(s.label || s.preset) }))
        : [];
      const presets = Array.isArray(state._stackupPresetsCache) && state._stackupPresetsCache.length
        ? state._stackupPresetsCache
        : fromStudy;
      const isEdited = Boolean(selectEl.dataset && selectEl.dataset.edited === 'true');
      const curSelected = isEdited ? selectEl.value : (pref || selectEl.value || '');
      let optsHtml = '<option value="">自动识别</option>';
      let matched = !curSelected;
      for (const p of presets) {
        if (!p || !p.id) continue;
        const pid = String(p.id);
        const matchLayer = !layerCnt || !p.layer_count || Number(p.layer_count) === Number(layerCnt);
        if (!matchLayer && pid !== curSelected) continue;
        const lbl = p.label && p.label !== pid ? (p.label + ' (' + pid + ')') : pid;
        if (pid === curSelected) matched = true;
        optsHtml += '<option value="' + esc(pid) + '"' + (pid === curSelected ? ' selected' : '') + '>' + esc(lbl) + '</option>';
      }
      if (!matched && curSelected) {
        optsHtml += '<option value="' + esc(curSelected) + '" selected>' + esc(curSelected) + '</option>';
      }
      selectEl.innerHTML = optsHtml;
      if (badgeEl) {
        const autoTag = detectedId || state.boardSummary?.stackup_preset || '';
        if (isEdited && curSelected && typeof EpProvenance !== 'undefined' && EpProvenance) {
          badgeEl.innerHTML = EpProvenance.pillHtml('user', { fallbackBasis: '用户选择叠层预设' });
        } else if (autoTag && !isEdited && typeof EpProvenance !== 'undefined' && EpProvenance) {
          badgeEl.innerHTML = EpProvenance.pillHtml({ source: 'board_attribute', basis: '自动匹配叠层：' + autoTag });
        } else {
          badgeEl.innerHTML = '';
        }
      }
    }

    function ensureIntentObject() {
      if (!state.intentData || typeof state.intentData !== 'object') {
        AppStore.patchIntent({
          intentData: { schema_version: 1, ambient_temp_c: 25.0, ground_nets: ['GND'], rails: [], devices: [] },
        }, { silent: true });
      }
      return state.intentData;
    }

    function syncStackupPickers(presetId, opts) {
      if (syncingStackup) return;
      syncingStackup = true;
      try {
        const o = opts || {};
        const val = String(presetId || '').trim();
        const userEdited = Boolean(o.userEdited);
        if (o.updateIntent !== false) {
          const intent = ensureIntentObject();
          if (val) intent.stackup_preset = val;
          else delete intent.stackup_preset;
        }
        const drawerSel = /** @type {HTMLSelectElement | null} */ (typeof $ === 'function' ? $('readinessStackupPreset') : null);
        const drawerBadge = typeof $ === 'function' ? $('readinessStackupBadge') : null;
        /** @type {Array<[HTMLSelectElement, Element | null]>} */
        const targets = [];
        if (drawerSel && drawerSel !== o.sourceEl) targets.push([drawerSel, drawerBadge]);
        if (typeof document !== 'undefined' && document && typeof document.querySelectorAll === 'function') {
          /** @type {NodeListOf<HTMLSelectElement>} */ (document.querySelectorAll('[data-fb="stackup_preset"]')).forEach((el) => {
            if (el && el !== o.sourceEl) {
              const b = el.closest('.field-group')?.querySelector('[data-fb-preset-badge]') || null;
              targets.push([el, b]);
            }
          });
        }
        for (const [sel, badgeEl] of targets) {
          if (val && !Array.from(sel.options).some((opt) => opt.value === val)) {
            const opt = document.createElement('option');
            opt.value = val;
            opt.textContent = val;
            sel.appendChild(opt);
          }
          sel.value = val;
          if (sel.dataset) sel.dataset.edited = userEdited && val ? 'true' : '';
          if (badgeEl && typeof EpProvenance !== 'undefined' && EpProvenance) {
            badgeEl.innerHTML = userEdited && val
              ? EpProvenance.pillHtml('user', { fallbackBasis: '用户选择叠层预设' })
              : (!val && state.boardSummary?.stackup_preset
                  ? EpProvenance.pillHtml({ source: 'board_attribute', basis: '自动匹配叠层：' + state.boardSummary.stackup_preset })
                  : '');
          }
        }
        if (o.sourceEl && o.sourceEl.dataset) {
          o.sourceEl.dataset.edited = userEdited && val ? 'true' : '';
        }
        if (o.markDirty) {
          AppStore.patchIntent({ intentDirty: true, paramsEditedSinceSolve: true });
          if (typeof updateIntentToggleLabel === 'function') updateIntentToggleLabel();
          if (typeof syncPhysicsParamStaleTag === 'function') syncPhysicsParamStaleTag();
        }
      } finally {
        syncingStackup = false;
      }
    }

    function syncAmbientInputs(rawVal, opts) {
      if (syncingAmbient) return;
      syncingAmbient = true;
      try {
        const o = opts || {};
        const trimmed = rawVal == null ? '' : String(rawVal).trim();
        const num = trimmed === '' ? NaN : Number(trimmed);
        const valid = Number.isFinite(num) && num >= -40 && num <= 150;
        const valStr = valid ? String(num) : trimmed;

        if (valid && o.updateIntent !== false) {
          const intent = ensureIntentObject();
          intent.ambient_temp_c = num;
        }

        const rdEl = /** @type {HTMLInputElement | null} */ (typeof $ === 'function' ? $('readinessAmbientTempC') : null);
        const advEl = /** @type {HTMLInputElement | null} */ (typeof $ === 'function' ? $('phyAdvAmbientTempC') : null);
        const thEl = /** @type {HTMLInputElement | null} */ (typeof $ === 'function' ? $('thAmbient') : null);

        if (rdEl && o.sourceId !== 'readinessAmbientTempC' && rdEl.value !== valStr) {
          rdEl.value = valStr;
        }
        if (advEl && o.sourceId !== 'phyAdvAmbientTempC' && advEl.value !== valStr) {
          advEl.value = valStr;
          if (o.dispatch !== false) {
            advEl.dispatchEvent(new Event('change', { bubbles: true }));
          }
        }
        if (thEl && o.sourceId !== 'thAmbient' && valid && thEl.value !== valStr) {
          thEl.value = valStr;
          if (o.dispatch !== false) {
            thEl.dispatchEvent(new Event('change', { bubbles: true }));
          }
        }
        if (o.markDirty && valid) {
          AppStore.patchIntent({ intentDirty: true, paramsEditedSinceSolve: true });
          if (typeof updateIntentToggleLabel === 'function') updateIntentToggleLabel();
          if (typeof syncPhysicsParamStaleTag === 'function') syncPhysicsParamStaleTag();
        }
        if (typeof renderConditionsChip === 'function') renderConditionsChip();
      } finally {
        syncingAmbient = false;
      }
    }

    function syncFromIntent() {
      const preset = state.intentData?.stackup_preset || '';
      const drawerSel = /** @type {HTMLSelectElement | null} */ (typeof $ === 'function' ? $('readinessStackupPreset') : null);
      if (drawerSel) {
        const drawerBadge = typeof $ === 'function' ? $('readinessStackupBadge') : null;
        if (drawerSel.dataset) drawerSel.dataset.edited = preset ? 'true' : '';
        populateStackupSelect(drawerSel, drawerBadge, preset, { fetchRemote: false });
      }
      if (preset) {
        syncStackupPickers(preset, { updateIntent: false, userEdited: true, sourceEl: drawerSel });
      }
      const intentAmb = state.intentData?.ambient_temp_c;
      const advEl = /** @type {HTMLInputElement | null} */ (typeof $ === 'function' ? $('phyAdvAmbientTempC') : null);
      const thEl = /** @type {HTMLInputElement | null} */ (typeof $ === 'function' ? $('thAmbient') : null);
      const rdEl = /** @type {HTMLInputElement | null} */ (typeof $ === 'function' ? $('readinessAmbientTempC') : null);
      const resolvedAmb = Number.isFinite(Number(intentAmb))
        ? Number(intentAmb)
        : (advEl && advEl.value.trim() !== '' && Number.isFinite(Number(advEl.value))
            ? Number(advEl.value)
            : (thEl && Number.isFinite(thEl.valueAsNumber) ? thEl.valueAsNumber : 25));
      if (rdEl && (!document.activeElement || document.activeElement !== rdEl)) {
        rdEl.value = String(resolvedAmb);
      }
      updateToggleUi();
    }

    function findSuggestionForItem(it, suggestions) {
      if (!it || !Array.isArray(suggestions) || !suggestions.length) return null;
      const subj = String(it.subject || '').trim();
      const miss = String(it.missing || '').trim();
      const aliasMap = {
        target_ohm: ['target_ohm', 'target_zdiff_ohm', 'target_z0_ohm'],
        permittivity: ['stackup_preset', 'permittivity'],
        loss_tangent: ['stackup_preset', 'loss_tangent'],
        thickness_m: ['stackup_preset', 'thickness_m'],
        rated_voltage_v: ['rated_voltage_v', 'rated_v'],
        interface_profile: ['interface_profile'],
      };
      const fields = aliasMap[miss] || [miss];
      const exact = suggestions.find((s) => s && String(s.target || '').trim() === subj && fields.includes(String(s.field || '').trim()));
      if (exact) return exact;
      if (['permittivity', 'loss_tangent', 'thickness_m'].includes(miss)) {
        const stk = suggestions.find((s) => s && (String(s.field || '').trim() === 'stackup_preset' || String(s.category || '').toLowerCase() === 'stackup'));
        if (stk) return stk;
      }
      return null;
    }

    async function applySuggestedAutofill(suggestions, opts) {
      const o = opts || {};
      if (!state.boardToken || !Array.isArray(suggestions) || !suggestions.length) return 0;
      const base = JSON.parse(JSON.stringify(state.intentData || { schema_version: '0.2', rails: [], devices: [], models: {} }));
      base.rails = Array.isArray(base.rails) ? base.rails : [];
      base.devices = Array.isArray(base.devices) ? base.devices : [];
      base.models = base.models && typeof base.models === 'object' ? base.models : {};
      base.models.capacitors = base.models.capacitors && typeof base.models.capacitors === 'object' ? base.models.capacitors : {};
      let applied = 0;
      const powerFields = new Set(['nominal_voltage_v', 'max_current_a', 'supply_limit_a', 'source_refs', 'load_refs']);
      for (const s of suggestions) {
        if (!s || !s.field || s.value == null || s.value === '') continue;
        const cat = String(s.category || '').toLowerCase();
        const target = String(s.target || '').trim();
        const field = String(s.field || '').trim();
        // IMPORTANT: Check capacitor rated_voltage_v BEFORE power category (readiness emits cap ratings under category='power').
        if (field === 'rated_voltage_v' || field === 'rated_v' || cat === 'capacitor') {
          if (!target) continue;
          const cap = base.models.capacitors[target] || (base.models.capacitors[target] = {});
          if (cap.confirmed === true && cap.rated_v != null) continue;
          const rv = Number(s.value);
          if (Number.isFinite(rv) && rv > 0) {
            cap.rated_v = rv;
            applied += 1;
          }
        } else if (field === 'stackup_preset' || cat === 'stackup') {
          if (!base.stackup_preset && field === 'stackup_preset') {
            base.stackup_preset = String(s.value);
            applied += 1;
          }
        } else if (field === 'target_zdiff_ohm' || field === 'target_z0_ohm' || field === 'target_ohm' || cat === 'impedance') {
          if (!target) continue;
          const numVal = Number(s.value);
          if (!Number.isFinite(numVal) || numVal <= 0) continue;
          base.analysis = base.analysis && typeof base.analysis === 'object' ? base.analysis : {};
          base.analysis.impedance_targets = base.analysis.impedance_targets && typeof base.analysis.impedance_targets === 'object'
            ? base.analysis.impedance_targets : {};
          const curTgt = base.analysis.impedance_targets[target] || {};
          if (curTgt.confirmed === true && curTgt[field] != null) continue;
          base.analysis.impedance_targets[target] = Object.assign({}, curTgt, {
            [field]: numVal,
            source: s.source || 'interface_profile',
            basis: s.basis || '',
            confirmed: false,
          });
          applied += 1;
        } else if (field === 'interface_profile' || cat === 'channel') {
          if (!target) continue;
          base.analysis = base.analysis && typeof base.analysis === 'object' ? base.analysis : {};
          base.analysis.interface_profiles = base.analysis.interface_profiles && typeof base.analysis.interface_profiles === 'object'
            ? base.analysis.interface_profiles : {};
          if (!base.analysis.interface_profiles[target]) {
            base.analysis.interface_profiles[target] = String(s.value);
            applied += 1;
          }
        } else if (powerFields.has(field) || cat === 'power') {
          if (!target || !powerFields.has(field)) continue;
          let rail = base.rails.find((r) => r && r.net === target);
          if (!rail) {
            rail = { net: target, confirmed: false };
            base.rails.push(rail);
          }
          if (rail.confirmed === true && rail[field] != null && rail[field] !== '') continue;
          rail[field] = s.value;
          rail.confirmed = false;
          applied += 1;
        }
      }
      if (!applied) {
        if (typeof showBanner === 'function') showBanner('所有可补齐项均已存在或已确认，无需覆盖。', 'info');
        return 0;
      }
      try {
        const body = { board_token: state.boardToken, intent: base, save_to_disk: false };
        const resp = await bridgeRequest('/api/v1/intent', 'POST', body, { timeoutMs: 15000 });
        AppStore.patchIntent({
          intentData: (resp && resp.intent) ? resp.intent : base,
          intentDirty: true,
        });
        if (typeof renderIntentDrawer === 'function') renderIntentDrawer();
        if (typeof syncRailProvenanceChips === 'function') syncRailProvenanceChips();
        syncFromIntent();
        if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
          EpConfigBus.emitChange(['power_intent'], { source: 'readiness_autofill' });
        }
        if (typeof showBanner === 'function') showBanner('已补齐 ' + applied + ' 项草稿，核对后再保存。', 'ok');
        await checkBoardReadiness({ forceRefresh: true, triggerSource: 'autofill' });
        if (typeof o.onAfter === 'function') o.onAfter(applied);
        return applied;
      } catch (err) {
        if (typeof showErrorBanner === 'function') showErrorBanner(err, '补齐参数失败');
        return 0;
      }
    }

    async function dismissReadinessItem(itemKey, opts) {
      const o = opts || {};
      if (!state.boardToken || !itemKey) return false;
      const base = typeof buildIntentPayloadForSave === 'function'
        ? buildIntentPayloadForSave()
        : JSON.parse(JSON.stringify(state.intentData || { schema_version: '0.2' }));
      const previous = Array.isArray(base.dismissed_items)
        ? Object.fromEntries(base.dismissed_items.map((id) => [id, '已豁免']))
        : base.dismissed_items;
      base.dismissed_items = { ...previous, [itemKey]: '用户已在准备度检查中豁免该推断项' };
      try {
        const body = { board_token: state.boardToken, intent: base, save_to_disk: true };
        const pathEl = /** @type {HTMLInputElement | null} */ (typeof $ === 'function' ? $('intentPathInput') : null);
        const pathInput = pathEl ? pathEl.value.trim() : '';
        if (pathInput) body.intent_path = pathInput;
        const resp = await bridgeRequest('/api/v1/intent', 'POST', body, { timeoutMs: 15000 });
        if (resp && resp.intent) AppStore.patchIntent({ intentData: resp.intent });
        if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
          EpConfigBus.emitChange(['power_intent'], { source: 'readiness_dismiss' });
        }
        await checkBoardReadiness({ forceRefresh: true, triggerSource: 'dismiss' });
        if (typeof o.onAfter === 'function') o.onAfter();
        return true;
      } catch (err) {
        if (typeof showErrorBanner === 'function') showErrorBanner(err, '豁免推断项失败');
        return false;
      }
    }

    function isDiffPairSubject(subject) {
      const s = String(subject || '').trim();
      if (!s) return false;
      return /(?:^|[_.\-/])(?:diff|dp|dm|d[+-]|tx[pn]\d*|rx[pn]\d*|clk[pn]\d*|pos|neg)(?:$|[_.\-/])|(?:_p|_n|[+-])$|\/.*\b[pn]\b/i.test(s);
    }

    function renderReadinessTable(container, r, opts) {
      if (!container) return;
      const o = opts || {};
      const catVal = String(o.category || 'all');
      if (!r || typeof r !== 'object') {
        container.innerHTML = '<div class="cell-sub">尚未获取准备度结果。</div>';
        return;
      }
      const suggestions = Array.isArray(r.suggested_autofill) ? r.suggested_autofill : [];
      const autofillBarHtml = suggestions.length
        ? '<div class="ep-autofill-bar" style="margin-bottom:6px;">' +
            '<span class="cell-sub">依据器件手册与功率树推断，保留已确认配置</span>' +
            '<button type="button" class="btn btn-xs btn-primary" data-rd-autofill="1">补齐 ' + suggestions.length + ' 项</button>' +
          '</div>'
        : '';
      if (r.ready && !suggestions.length) {
        container.innerHTML = '<div class="cell-sub">未发现缺失项。</div>';
        return;
      }
      const items = (Array.isArray(r.items) ? r.items : []).filter((it) =>
        !catVal || catVal === 'all' ||
        catVal === (it.missing === 'rated_voltage_v' ? 'capacitor' : it.category)
      );
      if (!items.length && !suggestions.length) {
        container.textContent = '该类别没有待补参数。';
        return;
      }
      container.innerHTML = autofillBarHtml + (items.length
        ? '<table class="si-readiness-table"><thead><tr><th>对象</th><th>待补参数</th><th>智能建议</th><th>操作</th></tr></thead><tbody>' +
          items.map((it, idx) => {
            const missKey = String(it.missing || '');
            const dismissKey = it.id || it.dismiss_key;
            const sug = findSuggestionForItem(it, suggestions);
            const isSiTarget = missKey === 'target_ohm' || missKey === 'interface_profile';
            const isDiffTarget =
              sug?.field === 'target_zdiff_ohm' ||
              missKey === 'interface_profile' ||
              it.category === 'channel' ||
              isDiffPairSubject(it.subject);
            const targetNode = isSiTarget ? (isDiffTarget ? 'diff_z' : 'impedance') : 'pi_intent_full';
            const intentSubTab = missKey === 'rated_voltage_v' || it.category === 'capacitor'
              ? 'caps'
              : (it.category === 'regulator'
                ? 'regulators'
                : (it.category === 'load'
                  ? 'loads'
                  : (it.category === 'device' || missKey === 'dissipation_w' || missKey === 'theta_ja_c_per_w'
                    ? 'devices'
                    : 'rails')));
            const sugHtml = sug
              ? '<span class="mono">' + esc(String(sug.value)) + '</span>' +
                (typeof EpProvenance !== 'undefined' && EpProvenance ? EpProvenance.pillHtml(sug) : '')
              : '<span class="cell-sub">—</span>';
            return '<tr tabindex="0" data-params="' + esc((it.source === 'estimate' ? '推断项' : '板级参数') + ' · ' + missKey) + '">' +
              '<td class="mono">' + esc(it.subject || '') + '</td>' +
              '<td>' + esc(READINESS_REASONS[missKey] || missKey) + '</td>' +
              '<td>' + sugHtml + '</td>' +
              '<td style="white-space:nowrap;">' +
                '<button type="button" class="btn btn-xs" data-rd-fix="' + esc(targetNode) + '" data-rd-subtab="' + esc(intentSubTab) + '">去补齐</button> ' +
                (it.dismissible && dismissKey ? '<button type="button" class="btn btn-xs btn-ghost" data-rd-dismiss="' + esc(dismissKey) + '" data-rd-idx="' + idx + '">豁免推断项</button>' : '') +
              '</td>' +
            '</tr>';
          }).join('') +
          '</tbody></table>'
        : '<div class="cell-sub">该类别无硬性缺失项。</div>');

      const afBtn = /** @type {HTMLButtonElement | null} */ (container.querySelector('[data-rd-autofill]'));
      if (afBtn) afBtn.onclick = () => applySuggestedAutofill(suggestions, { onAfter: o.onAfterAutofill });
      /** @type {NodeListOf<HTMLButtonElement>} */ (container.querySelectorAll('[data-rd-fix]')).forEach((btn) => {
        btn.onclick = () => {
          const node = btn.getAttribute('data-rd-fix') || 'pi_intent_full';
          const subTab = btn.getAttribute('data-rd-subtab') || 'rails';
          if (node === 'pi_intent_full' || node.startsWith('pi_')) {
            if (typeof openIntentDrawer === 'function') {
              openIntentDrawer({ fullSheet: true, subTab, returnFocus: btn });
              return;
            }
          }
          if (typeof openDesignRulesModal === 'function') openDesignRulesModal(node, { returnFocus: btn });
        };
      });
      /** @type {NodeListOf<HTMLButtonElement>} */ (container.querySelectorAll('[data-rd-dismiss]')).forEach((btn) => {
        btn.onclick = () => dismissReadinessItem(btn.getAttribute('data-rd-dismiss'), { onAfter: o.onAfterDismiss });
      });
      if (typeof EDS !== 'undefined' && EDS?.annotateTerms) EDS.annotateTerms(container);
    }

    function renderDrawer() {
      const body = typeof $ === 'function' ? $('readinessDrawerBody') : null;
      if (!body) return;
      if (!state.boardToken) {
        body.innerHTML = '<div class="cell-sub">请先同步 PCB 或打开本地工程文件。</div>';
        updateToggleUi();
        return;
      }
      if (state.readinessLoading && state.readinessBoardToken !== state.boardToken) {
        body.innerHTML = '<div class="cell-sub">正在检查板卡参数准备度…</div>';
        updateToggleUi();
        return;
      }
      if (state.readinessError && state.readinessBoardToken !== state.boardToken) {
        const errObj = state.readinessErrorObj || {
          title: '准备度检查失败',
          message: String(state.readinessError),
          hints: [],
          detail: String(state.readinessError),
          code: '',
          level: 'err',
        };
        if (typeof EDS !== 'undefined' && EDS && typeof EDS.ErrorState === 'function') {
          body.innerHTML = EDS.ErrorState(errObj, {
            compact: true,
            actions: [{ label: '重试检查', primary: true, dataAction: 'readiness-retry' }],
          });
        } else {
          body.innerHTML =
            '<div class="cell-sub">准备度检查失败：' + esc(state.readinessError) + '</div>' +
            '<div style="margin-top:6px;"><button type="button" class="btn btn-xs btn-primary" data-error-action="readiness-retry">重试检查</button></div>';
        }
        const retryBtn = /** @type {HTMLButtonElement | null} */ (body.querySelector('[data-error-action="readiness-retry"]'));
        if (retryBtn) {
          retryBtn.addEventListener('click', () => {
            checkBoardReadiness({ forceRefresh: true, triggerSource: 'retry' });
          });
        }
        updateToggleUi();
        return;
      }
      const data = state.readinessBoardToken === state.boardToken ? state.readinessData : null;
      if (!data) {
        body.innerHTML = '<div class="cell-sub">正在准备检查数据…</div>';
        updateToggleUi();
        return;
      }
      const catSel = /** @type {HTMLSelectElement | null} */ (typeof $ === 'function' ? $('readinessCategory') : null);
      renderReadinessTable(body, data, {
        category: catSel ? catSel.value : 'all',
      });
      updateToggleUi();
    }

    function abortReadinessCheck() {
      if (activeController) {
        activeController.abort();
        activeController = null;
      }
      AppStore.patchReadiness({ readinessLoading: false }, { silent: true });
    }

    function resetState() {
      abortReadinessCheck();
      AppStore.patchReadiness({
        readinessData: null,
        readinessBoardToken: null,
        readinessError: '',
        readinessErrorObj: null,
        readinessLoading: false,
      });
      updateToggleUi();
      if (state.readinessOpen) renderDrawer();
    }

    async function checkBoardReadiness(opts) {
      const o = opts || {};
      const token = state.boardToken;
      if (!token) {
        resetState();
        return null;
      }
      if (!o.forceRefresh && state.readinessBoardToken === token && state.readinessData && !state.boardDirty) {
        updateToggleUi();
        if (state.readinessOpen) renderDrawer();
        return state.readinessData;
      }
      if (typeof bridgeRequest !== 'function') return null;

      abortReadinessCheck();
      const seq = ++requestSeq;
      const controller = new AbortController();
      activeController = controller;
      AppStore.patchReadiness({
        readinessLoading: true,
        readinessError: '',
        readinessErrorObj: null,
      });
      updateToggleUi();
      if (state.readinessOpen) renderDrawer();

      try {
        const reqBody = {
          board_token: token,
          config: { spectrum: false, category: 'all', include_layout: false },
        };
        if (o.forceRefresh) reqBody.force_refresh = true;
        const result = await bridgeRequest('/api/v1/board/readiness', 'POST', reqBody, {
          signal: controller.signal,
          timeoutMs: 30000,
        });
        if (controller.signal.aborted || seq !== requestSeq || token !== state.boardToken) {
          return null;
        }
        if (result && result.ok === false) {
          throw new Error(result.message || '未获得准备度结果');
        }
        AppStore.patchReadiness({
          readinessData: result,
          readinessBoardToken: token,
          readinessError: '',
          readinessErrorObj: null,
          readinessLoading: false,
        });
        updateToggleUi();
        if (state.readinessOpen) renderDrawer();
        return result;
      } catch (err) {
        if (controller.signal.aborted || seq !== requestSeq || token !== state.boardToken) {
          return null;
        }
        const errMsg = (err && err.message) ? String(err.message) : String(err || '未知错误');
        AppStore.patchReadiness({
          readinessLoading: false,
          readinessError: errMsg,
          readinessErrorObj: typeof normalizeError === 'function'
            ? normalizeError(err, '准备度检查失败')
            : {
                title: '准备度检查失败',
                message: errMsg,
                hints: [],
                detail: errMsg,
                code: '',
                level: 'err',
              },
        });
        updateToggleUi();
        if (state.readinessOpen) renderDrawer();
        return null;
      } finally {
        if (activeController === controller) activeController = null;
      }
    }

    async function saveCalibrationDraft() {
      if (!state.boardToken || typeof bridgeRequest !== 'function') return false;
      const base = typeof buildIntentPayloadForSave === 'function'
        ? buildIntentPayloadForSave()
        : JSON.parse(JSON.stringify(ensureIntentObject()));

      const stkSel = /** @type {HTMLSelectElement | null} */ (typeof $ === 'function' ? $('readinessStackupPreset') : null);
      if (stkSel) {
        const stkVal = stkSel.value.trim();
        if (stkVal) base.stackup_preset = stkVal;
        else delete base.stackup_preset;
      }
      const ambEl = /** @type {HTMLInputElement | null} */ (typeof $ === 'function' ? $('readinessAmbientTempC') : null);
      if (ambEl && ambEl.value.trim() !== '') {
        const ambVal = Number(ambEl.value.trim());
        if (Number.isFinite(ambVal) && ambVal >= -40 && ambVal <= 150) {
          base.ambient_temp_c = ambVal;
        }
      }

      const saveBtn = /** @type {HTMLButtonElement | null} */ (typeof $ === 'function' ? $('btnReadinessSave') : null);
      if (saveBtn) saveBtn.disabled = true;
      try {
        const body = { board_token: state.boardToken, intent: base, save_to_disk: true };
        const pathEl = /** @type {HTMLInputElement | null} */ (typeof $ === 'function' ? $('intentPathInput') : null);
        const pathInput = pathEl ? pathEl.value.trim() : '';
        if (pathInput) body.intent_path = pathInput;
        const resp = await bridgeRequest('/api/v1/intent', 'POST', body, { timeoutMs: 15000 });
        AppStore.patchIntent({
          intentData: (resp && resp.intent) ? resp.intent : base,
          intentDirty: false,
          intentSource: resp?.source || (resp?.saved_to_disk ? 'file' : 'memory'),
        });
        if (typeof updateIntentToggleLabel === 'function') updateIntentToggleLabel();
        if (typeof renderIntentDrawer === 'function') renderIntentDrawer();
        syncFromIntent();
        if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.emitChange === 'function') {
          EpConfigBus.emitChange(['power_intent'], { source: 'readiness_drawer_save' });
        }
        if (typeof showBanner === 'function') showBanner('已保存叠层、环境温度与校准配置。', 'ok');
        await checkBoardReadiness({ forceRefresh: true, triggerSource: 'save' });
        return true;
      } catch (err) {
        if (typeof showErrorBanner === 'function') showErrorBanner(err, '保存校准配置失败');
        return false;
      } finally {
        if (saveBtn) saveBtn.disabled = !state.boardToken;
      }
    }

    function toggleDrawer(forceOpen) {
      const next = forceOpen === undefined ? !state.readinessOpen : Boolean(forceOpen);
      AppStore.patchReadiness({ readinessOpen: next });
      const drawerEl = typeof $ === 'function' ? $('readinessDrawer') : null;
      if (drawerEl && drawerEl.classList) {
        drawerEl.classList.toggle('show', next);
      }
      if (next && typeof EDS !== 'undefined' && EDS?.SpotlightGuide?.isActive?.()) {
        EDS.SpotlightGuide.dismiss(false);
      }
      const isStandard = typeof PhysicsPanel !== 'undefined' && PhysicsPanel &&
        typeof PhysicsPanel.active === 'function' && PhysicsPanel.active();
      if (isStandard) {
        PhysicsPanel.drawer('readinessDrawer', next);
      } else {
        if (next && typeof closeOtherPhysicsDrawers === 'function') {
          closeOtherPhysicsDrawers('readinessDrawer');
        }
        if (typeof syncPhysicsDrawerChrome === 'function') {
          syncPhysicsDrawerChrome();
        }
      }
      updateToggleUi();
      if (next) {
        const saveBtn = /** @type {HTMLButtonElement | null} */ (typeof $ === 'function' ? $('btnReadinessSave') : null);
        if (saveBtn) saveBtn.disabled = !state.boardToken;
        syncFromIntent();
        const stkSel = /** @type {HTMLSelectElement | null} */ (typeof $ === 'function' ? $('readinessStackupPreset') : null);
        const stkBadge = typeof $ === 'function' ? $('readinessStackupBadge') : null;
        if (stkSel) {
          populateStackupSelect(stkSel, stkBadge, state.intentData?.stackup_preset || '', { fetchRemote: true });
        }
        renderDrawer();
        if (state.boardToken && state.readinessBoardToken !== state.boardToken && !state.readinessLoading) {
          checkBoardReadiness({ triggerSource: 'drawer_open' });
        }
      }
      if (typeof scheduleHeatmapRender === 'function') scheduleHeatmapRender();
    }

    function openPowerIntent() {
      toggleDrawer(false);
      if (!state.intentOpen) {
        const intentBtn = typeof $ === 'function' ? $('btnIntentToggle') : null;
        if (intentBtn && typeof intentBtn.click === 'function') {
          intentBtn.click();
        }
      }
    }

    function openModelImporter() {
      toggleDrawer(false);
      const trigger = typeof $ === 'function' ? $('btnReadinessOpenModels') : null;
      if (trigger && trigger.hasAttribute('data-integrity-open')) {
        // Click event bubbles to integrity_panel.js listener with data-integrity-focus="models"
        return;
      }
      const fallback = typeof document !== 'undefined'
        ? /** @type {HTMLElement | null} */ (document.querySelector('[data-integrity-open="zprofile"]'))
        : null;
      if (fallback && typeof fallback.click === 'function') fallback.click();
    }

    function bind() {
      const drawerEl = typeof $ === 'function' ? $('readinessDrawer') : null;
      if (drawerEl?.dataset?.readinessBound === '1') return;
      if (drawerEl?.dataset) drawerEl.dataset.readinessBound = '1';

      const toggleBtn = typeof $ === 'function' ? $('btnReadinessToggle') : null;
      if (toggleBtn) {
        toggleBtn.addEventListener('click', () => toggleDrawer());
      }

      const stkSel = /** @type {HTMLSelectElement | null} */ (typeof $ === 'function' ? $('readinessStackupPreset') : null);
      if (stkSel) {
        stkSel.addEventListener('focus', () => {
          const stkBadge = typeof $ === 'function' ? $('readinessStackupBadge') : null;
          populateStackupSelect(stkSel, stkBadge, state.intentData?.stackup_preset || '', { fetchRemote: true });
        });
        stkSel.addEventListener('change', () => {
          syncStackupPickers(stkSel.value, { sourceEl: stkSel, userEdited: true, markDirty: true });
          const stkBadge = typeof $ === 'function' ? $('readinessStackupBadge') : null;
          if (stkBadge && typeof EpProvenance !== 'undefined' && EpProvenance) {
            stkBadge.innerHTML = stkSel.value
              ? EpProvenance.pillHtml('user', { fallbackBasis: '用户选择叠层预设' })
              : (state.boardSummary?.stackup_preset
                  ? EpProvenance.pillHtml({ source: 'board_attribute', basis: '自动匹配叠层：' + state.boardSummary.stackup_preset })
                  : '');
          }
        });
      }

      const ambEl = /** @type {HTMLInputElement | null} */ (typeof $ === 'function' ? $('readinessAmbientTempC') : null);
      if (ambEl) {
        ambEl.addEventListener('change', () => {
          syncAmbientInputs(ambEl.value, { sourceId: 'readinessAmbientTempC', markDirty: true });
        });
      }

      const advAmbEl = /** @type {HTMLInputElement | null} */ (typeof $ === 'function' ? $('phyAdvAmbientTempC') : null);
      if (advAmbEl) {
        advAmbEl.addEventListener('change', () => {
          if (advAmbEl.value.trim() !== '') {
            syncAmbientInputs(advAmbEl.value, { sourceId: 'phyAdvAmbientTempC', markDirty: false });
          }
        });
      }

      const thAmbEl = /** @type {HTMLInputElement | null} */ (typeof $ === 'function' ? $('thAmbient') : null);
      if (thAmbEl) {
        thAmbEl.addEventListener('change', () => {
          if (thAmbEl.value.trim() !== '') {
            syncAmbientInputs(thAmbEl.value, { sourceId: 'thAmbient', markDirty: false });
          }
        });
      }

      const catSel = /** @type {HTMLSelectElement | null} */ (typeof $ === 'function' ? $('readinessCategory') : null);
      if (catSel) {
        catSel.addEventListener('change', () => renderDrawer());
      }

      const refreshBtn = typeof $ === 'function' ? $('btnReadinessRefresh') : null;
      if (refreshBtn) {
        refreshBtn.addEventListener('click', () => {
          checkBoardReadiness({ forceRefresh: true, triggerSource: 'manual' });
        });
      }

      const saveBtn = typeof $ === 'function' ? $('btnReadinessSave') : null;
      if (saveBtn) {
        saveBtn.addEventListener('click', () => {
          saveCalibrationDraft();
        });
      }

      const openIntentBtn = typeof $ === 'function' ? $('btnReadinessOpenIntent') : null;
      if (openIntentBtn) {
        openIntentBtn.addEventListener('click', () => openPowerIntent());
      }

      const openModelsBtn = typeof $ === 'function' ? $('btnReadinessOpenModels') : null;
      if (openModelsBtn) {
        openModelsBtn.addEventListener('click', () => openModelImporter());
      }

      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
        EpConfigBus.registerHandler('readiness', {
          domains: ['power_intent', 'design_rules'],
          isActive: () => Boolean(state.boardToken),
          onInvalidate: () => {
            syncFromIntent();
          },
          onReload: async (ev) => {
            const src = ev && ev.opts && ev.opts.source;
            if (src === 'readiness_autofill' || src === 'readiness_dismiss' || src === 'readiness_drawer_save') {
              return;
            }
            if (!state.boardToken) return;
            syncFromIntent();
            await checkBoardReadiness({ forceRefresh: true, triggerSource: 'config_bus' });
          },
        });
      }

      updateToggleUi();
    }

    return {
      READINESS_REASONS,
      hasHeuristicDefaults,
      updateToggleUi,
      fetchStackupPresets,
      populateStackupSelect,
      syncStackupPickers,
      syncAmbientInputs,
      syncFromIntent,
      findSuggestionForItem,
      applySuggestedAutofill,
      dismissReadinessItem,
      renderReadinessTable,
      renderDrawer,
      checkBoardReadiness,
      abortReadinessCheck,
      resetState,
      saveCalibrationDraft,
      toggleDrawer,
      openPowerIntent,
      openModelImporter,
      bind,
    };
  })();
