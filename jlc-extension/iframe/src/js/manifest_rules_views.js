  // ===== Manifest Rules Views (eprjphys.yaml Visual & Raw YAML Renderers) =====
  // Pure view renderers for Design Rules modal manifest tabs:
  // project, branch, source, targets, constraints, gates, waivers, layout_limits, yaml.
  const ManifestRulesViews = (() => {
    const CONSTRAINT_PAGES = {
      mf_constraints: '板框限制',
      mf_trace: '最小线宽',
      mf_vias: '过孔数量',
      mf_keepout: '禁布区',
      mf_bom: 'BOM 必填字段',
      mf_dnp: '必须贴装的网络',
    };

    function getStateSafe() {
      return typeof state !== 'undefined' && state ? state : {};
    }

    function esc(s) {
      return EscapeUtils.escapeHtml(s);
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
        o.list ? 'list="' + esc(o.list) + '"' : '',
        o.step != null ? 'step="' + esc(o.step) + '"' : '',
        o.min != null ? 'min="' + esc(o.min) + '"' : '',
        o.max != null ? 'max="' + esc(o.max) + '"' : '',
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
        o.list ? 'list="' + esc(o.list) + '"' : '',
        o.step != null ? 'step="' + esc(o.step) + '"' : '',
        o.min != null ? 'min="' + esc(o.min) + '"' : '',
        o.max != null ? 'max="' + esc(o.max) + '"' : '',
        o.placeholder ? 'placeholder="' + esc(o.placeholder) + '"' : '',
        o.disabled ? 'disabled' : '',
        aria ? 'aria-label="' + esc(aria) + '"' : '',
        o.tag !== 'select' && o.value != null ? 'value="' + esc(o.value) + '"' : '',
        ...extra,
      ].filter(Boolean).join(' ');
      if (o.tag === 'select') return '<select ' + attrs + '>' + (o.optionsHtml || '') + '</select>';
      return '<input ' + attrs + ' />';
    }

    function notifyBanner(msg, level) {
      if (typeof showBanner === 'function') showBanner(msg, level);
    }

    function renderErrorsBanner(ctx) {
      const errors = ctx && typeof ctx.getManifestErrors === 'function' ? ctx.getManifestErrors() : [];
      if (!errors || errors.length === 0) return '';
      return '<div class="jlc-mf-error-box">' +
        '<strong>配置校验提示：</strong>' +
        '<ul>' + errors.map((e) => '<li>' + esc(String(e)) + '</li>').join('') + '</ul>' +
      '</div>';
    }

    function renderStatusHeader(ctx, title, subtitle) {
      const exists = Boolean(ctx && typeof ctx.getManifestExists === 'function' && ctx.getManifestExists());
      const dirty = Boolean(
        ctx &&
        ((typeof ctx.getManifestDirty === 'function' && ctx.getManifestDirty()) ||
          (typeof ctx.getManifestYamlDirty === 'function' && ctx.getManifestYamlDirty())),
      );
      const badge = exists
        ? '<span class="badge ok">已连接项目配置</span>'
        : '<span class="badge info">未创建（保存时自动写入）</span>';
      const dirtyTag = dirty ? '<span class="badge warn">未保存</span>' : '';
      return '<div class="jlc-mf-head">' +
        '<div><div class="jlc-rules-sec-title" style="margin:0;">' + esc(title) + '</div>' +
        (subtitle ? '<div class="jlc-rules-note" style="margin-top:2px;">' + esc(subtitle) + '</div>' : '') +
        '</div>' +
        '<div class="jlc-mf-head-badges">' + badge + dirtyTag + '</div>' +
      '</div>' + renderErrorsBanner(ctx);
    }

    function attachBoardChoices(pane) {
      if (!pane || typeof document === 'undefined' || !document || typeof document.createElement !== 'function') {
        return;
      }
      const st = getStateSafe();
      const summary = st.boardSummary || {};
      const nets = new Set(summary.net_names || []);
      const refs = new Set(summary.component_refs || []);
      for (const rail of [...(st.rails || []), ...(st.intentData?.rails || [])]) {
        nets.add(typeof rail === 'string' ? rail : rail.net || rail.name);
      }
      for (const [net, parts] of Object.entries(st.railRolesByNet || {})) {
        nets.add(net);
        for (const part of parts) refs.add(part.refdes);
      }
      function choices(id, values) {
        const list = document.createElement('datalist');
        list.id = id;
        for (const value of values) {
          if (!value) continue;
          if (typeof Option === 'function') {
            list.appendChild(new Option(value, value));
          } else {
            const opt = document.createElement('option');
            opt.value = String(value);
            list.appendChild(opt);
          }
        }
        pane.appendChild(list);
      }
      choices('mfNets', nets);
      choices('mfRefs', refs);
      choices('mfVolts', [1, 1.2, 1.5, 1.8, 2.5, 3.3, 5, 9, 12, 24, 48]);
      choices('mfBomKeys', ['value', 'footprint', 'mpn']);
      pane.querySelectorAll('input[data-k], #piGndNets, #mfNewTwNet, #mfNewViaNet, #mfCDnpNets, #mfCBomFields').forEach((input) => {
        const key = input.dataset ? (input.dataset.k || 'net') : 'net';
        let id;
        if (input.id === 'mfCBomFields') id = 'mfBomKeys';
        else if (['net', 'input_net', 'output_net', 'net_a', 'net_b', 'return_gnd_net'].includes(key)) id = 'mfNets';
        else if (['refdes', 'decoupling_cap_refs', 'optional_load_refs'].includes(key)) id = 'mfRefs';
        else if (['nominal_voltage_v', 'voltage_v', 'bias_v', 'rated_v'].includes(key)) id = 'mfVolts';
        if (!id) return;
        input.setAttribute('list', id);
        if (input.type === 'text' && !input.placeholder) {
          input.placeholder = id === 'mfRefs' ? '选择位号' : id === 'mfBomKeys' ? '选择字段' : '选择网络';
        }
      });
    }

    // ---- View 1: mf_project / mf_branch / mf_source ----
    function renderProjectView(pane, nodeId, ctx) {
      const st = getStateSafe();
      const m = ctx.ensureManifestStructure(ctx.getManifestData());
      ctx.setManifestData(m);
      const p = m.project;
      const branchesHtml = (p.protected_branches || []).map((br, idx) =>
        '<span class="jlc-mf-chip">' + esc(br) +
          '<button type="button" class="jlc-mf-chip-del" data-del-pbr="' + idx + '" aria-label="移除">×</button>' +
        '</span>',
      ).join('');

      const table = '<table class="jlc-rules-table"><tbody>';
      if (nodeId === 'mf_branch') {
        const branches = new Set([
          'main',
          'release/*',
          p.default_branch,
          ...(st.vcs?.branches || []).map((branch) => branch.name || branch),
        ]);
        const branchOptions = Array.from(branches).filter(Boolean).map((name) =>
          '<option value="' + esc(String(name)) + '"></option>',
        ).join('');
        pane.innerHTML = '<datalist id="mfBranches">' + branchOptions + '</datalist>' +
          renderStatusHeader(ctx, '发布分支要求', '在版本管理中指定需要通过签核的分支。') + table +
          '<tr><td><label for="mfProjDefBranch">默认分支</label></td><td><input type="text" class="jlc-mf-input-wide" id="mfProjDefBranch" list="mfBranches" value="' + esc(p.default_branch || 'main') + '" /></td></tr>' +
        '</tbody></table>' +
        '<div class="jlc-rules-sec-title">受保护分支（支持通配符，如 release/*）</div>' +
        '<div class="jlc-mf-chips-wrap">' + (branchesHtml || '<span class="jlc-rules-note">暂无受保护分支</span>') + '</div>' +
        '<div class="jlc-rules-form-row" style="margin-top:var(--sp-2);">' +
          edsFormField({
            id: 'mfNewProtectedBranch',
            type: 'text',
            label: '新增受保护分支',
            srOnly: true,
            list: 'mfBranches',
            className: 'jlc-rules-name-input',
            placeholder: '如 main 或 release/*',
          }) +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfAddPbr">添加保护分支</button>' +
        '</div>';
      } else if (nodeId === 'mf_source') {
        pane.innerHTML = renderStatusHeader(ctx, '电源文件', '通常留空。使用外部文件时填写相对工程目录的 YAML 路径。供电参数请在「电源意图」中选择。') +
          '<datalist id="mfIntentPaths"><option value="power-intent.yaml"><option value="power_intent.yaml"></datalist>' + table +
          '<tr><td><label for="mfProjIntent">配置文件路径</label></td><td><input type="text" class="jlc-mf-input-wide" id="mfProjIntent" list="mfIntentPaths" placeholder="自动查找 power-intent.yaml" value="' + esc(p.intent || '') + '" /></td></tr>' +
          '</tbody></table>';
      } else {
        pane.innerHTML = renderStatusHeader(ctx, '工程信息', '新项目自动读取当前工程名称。已有项目沿用保存的名称。') + table +
          '<tr><td style="width:160px;"><label for="mfProjName">工程名称</label></td><td><input type="text" class="jlc-mf-input-wide" id="mfProjName" value="' + esc(p.name || '') + '" /></td></tr>' +
          '<tr><td><label for="mfProjBoard">默认板卡文件</label></td><td><input type="text" class="jlc-mf-input-wide" id="mfProjBoard" value="' + esc(p.board || '') + '" /></td></tr>' +
          '<tr><td><label for="mfProjBackend">板卡格式</label></td><td><select id="mfProjBackend" class="jlc-rules-unit-select">' +
            ['auto', 'jlc'].map((bk) => '<option value="' + bk + '"' + (p.backend === bk ? ' selected' : '') + '>' + ({ auto: '自动识别', jlc: '嘉立创 EDA' })[bk] + '</option>').join('') +
          '</select></td></tr>' +
          '</tbody></table>';
      }

      const bindStr = (id, key, nullable) => {
        const el = pane.querySelector('#' + id);
        if (!el) return;
        el.addEventListener('change', () => {
          const val = el.value.trim();
          const cur = ctx.getManifestData();
          cur.project[key] = nullable ? (val || null) : val;
          ctx.setManifestDirty(true);
        });
      };
      bindStr('mfProjName', 'name', false);
      bindStr('mfProjBoard', 'board', false);
      bindStr('mfProjBackend', 'backend', false);
      bindStr('mfProjIntent', 'intent', true);
      bindStr('mfProjDefBranch', 'default_branch', false);

      pane.querySelectorAll('[data-del-pbr]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const idx = Number(btn.getAttribute('data-del-pbr'));
          const cur = ctx.getManifestData();
          cur.project.protected_branches.splice(idx, 1);
          ctx.setManifestDirty(true);
          renderProjectView(pane, nodeId, ctx);
        });
      });
      const btnAdd = pane.querySelector('#btnMfAddPbr');
      if (btnAdd) {
        btnAdd.addEventListener('click', () => {
          const inp = pane.querySelector('#mfNewProtectedBranch');
          const v = inp ? inp.value.trim() : '';
          if (!v) return;
          const cur = ctx.getManifestData();
          if (cur.project.protected_branches.indexOf(v) < 0) {
            cur.project.protected_branches.push(v);
            ctx.setManifestDirty(true);
          }
          renderProjectView(pane, nodeId, ctx);
        });
      }
    }

    // ---- View 2: mf_targets ----
    function renderTargetsView(pane, ctx) {
      const m = ctx.ensureManifestStructure(ctx.getManifestData());
      ctx.setManifestData(m);
      const order = ['pr-fast', 'physics-full', 'tapeout-signoff']; // eds-allow: term
      const names = [...new Set([...order, ...Object.keys(m.targets)])].filter((n) => m.targets[n]);
      let selectedTargetName = ctx.getSelectedTargetName();
      if (!selectedTargetName || !m.targets[selectedTargetName]) {
        selectedTargetName = names[0] || 'pr-fast'; // eds-allow: term
        ctx.setSelectedTargetName(selectedTargetName);
      }
      const tgt = m.targets[selectedTargetName] || {
        name: selectedTargetName,
        description: '',
        stages: ['integrity', 'constraints'],
        dx_mm: 0.5,
        coupled: false,
        include_return_path: true,
        include_impedance: true,
        write_visual_diff: false,
      };
      const isBuiltin = selectedTargetName === 'pr-fast' || selectedTargetName === 'physics-full' || selectedTargetName === 'tapeout-signoff'; // eds-allow: term
      const allStages = ctx.ALL_STAGES || [];

      const pillsHtml = names.map((nm) => {
        const lbl = typeof checkTargetLabel === 'function' ? checkTargetLabel(nm) : nm;
        const active = nm === selectedTargetName ? ' active' : '';
        return '<button type="button" class="jlc-mf-pill' + active + '" data-mf-tgt="' + esc(nm) + '">' + esc(lbl) + '</button>';
      }).join('');

      const stagesHtml = allStages.map((st) => {
        const required = selectedTargetName === 'physics-full' && st.id === 'physics';
        const checked = required || (Array.isArray(tgt.stages) && tgt.stages.indexOf(st.id) >= 0);
        return '<label class="jlc-mf-chk"><input type="checkbox" data-tgt-stage="' + st.id + '"' +
          (checked ? ' checked' : '') + (required ? ' disabled' : '') + ' /><span>' + esc(st.label) + '</span></label>';
      }).join('');

      pane.innerHTML =
        renderStatusHeader(ctx, '检查方案', '勾选本方案要运行的检查。发现阻断问题时，版本管理会提示阻断发布。语义对比需要基线版本。') +
        '<div class="jlc-mf-pill-bar">' +
          pillsHtml +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfAddTarget">+ 新建方案</button>' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfCloneTarget">克隆当前</button>' +
          (isBuiltin ? '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnRestoreCheck">恢复本方案</button>' : '') +
          (!isBuiltin && names.length > 1
            ? '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfDelTarget">删除方案</button>'
            : '') +
        '</div>' +
        '<table class="jlc-rules-table"><tbody>' +
          (isBuiltin ? '' : '<tr><td>CI 调用名称</td><td class="mono" data-eds-tech>' + esc(selectedTargetName) + '</td></tr>') +
          '<tr><td style="width:160px;"><label for="mfTgtDesc">用途</label></td><td><input type="text" class="jlc-mf-input-wide" id="mfTgtDesc" value="' + esc(tgt.description || '') + '" /></td></tr>' +
          '<tr><td>检查项</td><td><div class="jlc-mf-stage-grid">' + stagesHtml + '</div></td></tr>' +
          '<tr><td><label for="mfTgtDx">物理网格精度 (mm)</label></td><td><input type="number" step="0.05" min="0.05" class="jlc-rules-cell-input" id="mfTgtDx" value="' + Number(tgt.dx_mm || 0.5).toFixed(2) + '" /></td></tr>' +
          '<tr><td>物理求解选项</td><td>' +
            '<div class="jlc-mf-stage-grid">' +
              '<label class="jlc-mf-chk"><input type="checkbox" id="mfTgtCoupled"' + (tgt.coupled ? ' checked' : '') + ' /><span>启用电热耦合</span></label>' +
              '<label class="jlc-mf-chk"><input type="checkbox" id="mfTgtRet"' + (tgt.include_return_path !== false ? ' checked' : '') + ' /><span>包含回流跨分割扫描</span></label>' +
              '<label class="jlc-mf-chk"><input type="checkbox" id="mfTgtImp"' + (tgt.include_impedance !== false ? ' checked' : '') + ' /><span>包含阻抗扫描</span></label>' +
              '<label class="jlc-mf-chk"><input type="checkbox" id="mfTgtVis"' + (tgt.write_visual_diff ? ' checked' : '') + ' /><span>输出离线 2D 对比</span></label>' +
            '</div>' +
          '</td></tr>' +
        '</tbody></table>';

      pane.querySelectorAll('[data-mf-tgt]').forEach((btn) => {
        btn.addEventListener('click', () => {
          ctx.setSelectedTargetName(btn.getAttribute('data-mf-tgt') || selectedTargetName);
          renderTargetsView(pane, ctx);
        });
      });

      pane.querySelector('#btnRestoreCheck')?.addEventListener('click', () => {
        const cur = ctx.getManifestData();
        cur.targets[selectedTargetName] = ctx.defaultManifestObject().targets[selectedTargetName];
        ctx.setManifestDirty(true);
        renderTargetsView(pane, ctx);
      });

      const addCustomTarget = async (baseCfg) => {
        const cur = ctx.getManifestData();
        let idx = 1;
        let newName = 'custom-check-' + idx;
        while (cur.targets[newName]) {
          idx += 1;
          newName = 'custom-check-' + idx;
        }
        const entered = typeof openSettingsPromptModal === 'function'
          ? await openSettingsPromptModal({
              title: baseCfg ? '克隆签核方案' : '新建自定义签核方案',
              message: '请输入新的检查方案名称（仅限字母、数字和连字符）：',
              defaultValue: newName,
              placeholder: newName,
              confirmLabel: '创建',
              cancelLabel: '取消',
            })
          : newName;
        if (entered == null || !String(entered).trim()) return;
        const clean = String(entered).trim().replace(/[^a-zA-Z0-9_-]/g, '-');
        if (!clean || cur.targets[clean]) {
          notifyBanner('检查方案名称无效或已存在。', 'warn');
          return;
        }
        cur.targets[clean] = Object.assign({
          name: clean,
          description: '自定义签核方案',
          stages: ['integrity', 'bom_netlist', 'constraints'],
          dx_mm: 0.5,
          coupled: false,
          include_return_path: true,
          include_impedance: true,
          write_visual_diff: false,
        }, baseCfg ? ctx.deepClone(baseCfg) : {}, { name: clean });
        ctx.setSelectedTargetName(clean);
        ctx.setManifestDirty(true);
        renderTargetsView(pane, ctx);
      };

      const btnAdd = pane.querySelector('#btnMfAddTarget');
      if (btnAdd) btnAdd.addEventListener('click', () => addCustomTarget(null));
      const btnClone = pane.querySelector('#btnMfCloneTarget');
      if (btnClone) btnClone.addEventListener('click', () => addCustomTarget(tgt));
      const btnDel = pane.querySelector('#btnMfDelTarget');
      if (btnDel) {
        btnDel.addEventListener('click', () => {
          const cur = ctx.getManifestData();
          delete cur.targets[selectedTargetName];
          ctx.setSelectedTargetName(Object.keys(cur.targets)[0] || '');
          ctx.setManifestDirty(true);
          renderTargetsView(pane, ctx);
        });
      }

      const updateOptions = () => {
        const solve = Array.isArray(tgt.stages) && tgt.stages.includes('physics');
        const hasDiff = Array.isArray(tgt.stages) && tgt.stages.includes('semantic_diff');
        const dxRow = pane.querySelector('#mfTgtDx')?.closest('tr');
        if (dxRow) dxRow.hidden = !solve;
        const optRow = pane.querySelector('#mfTgtCoupled')?.closest('tr');
        if (optRow) {
          if (optRow.cells && optRow.cells[0]) optRow.cells[0].textContent = solve ? '物理求解选项' : '对比报告';
          optRow.hidden = !solve && !hasDiff;
        }
        ['mfTgtCoupled', 'mfTgtRet', 'mfTgtImp'].forEach((id) => {
          const lbl = pane.querySelector('#' + id)?.closest('label');
          if (lbl) lbl.hidden = !solve;
        });
        const visLbl = pane.querySelector('#mfTgtVis')?.closest('label');
        if (visLbl) visLbl.hidden = !hasDiff;
      };
      updateOptions();
      const descEl = pane.querySelector('#mfTgtDesc');
      if (descEl) descEl.addEventListener('change', () => { tgt.description = descEl.value.trim(); ctx.setManifestDirty(true); });
      const dxEl = pane.querySelector('#mfTgtDx');
      if (dxEl) dxEl.addEventListener('change', () => { const v = parseFloat(dxEl.value); if (Number.isFinite(v) && v > 0) { tgt.dx_mm = v; ctx.setManifestDirty(true); } });
      const bindBool = (id, key) => {
        const el = pane.querySelector('#' + id);
        if (el) el.addEventListener('change', () => { tgt[key] = Boolean(el.checked); ctx.setManifestDirty(true); });
      };
      bindBool('mfTgtCoupled', 'coupled');
      bindBool('mfTgtRet', 'include_return_path');
      bindBool('mfTgtImp', 'include_impedance');
      bindBool('mfTgtVis', 'write_visual_diff');

      pane.querySelectorAll('[data-tgt-stage]').forEach((cb) => {
        cb.addEventListener('change', () => {
          const stId = cb.getAttribute('data-tgt-stage');
          const curStages = Array.isArray(tgt.stages) ? tgt.stages.slice() : [];
          if (cb.checked && curStages.indexOf(stId) < 0) curStages.push(stId);
          else if (!cb.checked) {
            const idx = curStages.indexOf(stId);
            if (idx >= 0) curStages.splice(idx, 1);
          }
          if (cb.checked && ['netcheck', 'bom_netlist'].includes(stId)) {
            const other = stId === 'netcheck' ? 'bom_netlist' : 'netcheck';
            if (curStages.includes(other)) curStages.splice(curStages.indexOf(other), 1);
            const otherEl = pane.querySelector('[data-tgt-stage="' + other + '"]');
            if (otherEl) otherEl.checked = false;
          }
          tgt.stages = allStages.map((s) => s.id).filter((id) => curStages.indexOf(id) >= 0);
          updateOptions();
          ctx.setManifestDirty(true);
        });
      });
    }

    // ---- View 3: mf_constraints / mf_trace / mf_vias / mf_keepout / mf_bom / mf_dnp ----
    function renderConstraintsView(pane, nodeId, ctx) {
      const st = getStateSafe();
      const m = ctx.ensureManifestStructure(ctx.getManifestData());
      ctx.setManifestData(m);
      const c = m.constraints;
      const byNetEntries = Object.entries((c.min_trace_width_mm && c.min_trace_width_mm.by_net) || {});
      const viaEntries = Object.entries(c.min_via_count_per_net || {});
      const keepoutOn = c.forbidden_keepout_overlap !== false;
      const rows = {
        mf_constraints:
          '<tr><td style="vertical-align:top;"><label for="mfCWidth">最大板宽</label></td><td style="vertical-align:top;"><input type="number" step="1" min="1" class="jlc-rules-cell-input" id="mfCWidth" placeholder="不限" value="' + (c.board_size_max_mm.width != null ? c.board_size_max_mm.width : '') + '" /></td><td class="mono" style="vertical-align:top;">mm</td></tr>' +
          '<tr><td style="vertical-align:top;"><label for="mfCHeight">最大板高</label></td><td style="vertical-align:top;"><input type="number" step="1" min="1" class="jlc-rules-cell-input" id="mfCHeight" placeholder="不限" value="' + (c.board_size_max_mm.height != null ? c.board_size_max_mm.height : '') + '" /></td><td class="mono" style="vertical-align:top;">mm</td></tr>' +
          '<tr><td style="vertical-align:top;"><div><label for="mfCEdge">板边最小净空</label></div><div class="jlc-rules-note" style="margin-top:var(--sp-1);">铣刀分板常规 0.20–0.30 mm，V-CUT 建议 ≥ 0.40 mm；压边接插件焊盘自动豁免；留空则不检查</div></td><td style="vertical-align:top;"><input type="number" step="0.05" min="0" class="jlc-rules-cell-input" id="mfCEdge" placeholder="不限" value="' + (c.edge_clearance_mm != null ? c.edge_clearance_mm : '') + '" /></td><td class="mono" style="vertical-align:top;">mm</td></tr>',
        mf_trace:
          '<tr><td style="vertical-align:top;"><div><label for="mfCTwDef">全局最小线宽</label></div><div class="jlc-rules-note" style="margin-top:var(--sp-1);">留空则不限制全局线宽，仍可由下方按网络规则单独约束</div></td><td style="vertical-align:top;"><input type="number" step="0.02" min="0.05" class="jlc-rules-cell-input" id="mfCTwDef" placeholder="不限" value="' + (c.min_trace_width_mm.default != null ? c.min_trace_width_mm.default : '') + '" /></td><td class="mono" style="vertical-align:top;">mm</td></tr>',
        mf_keepout:
          '<tr><td style="vertical-align:top;"><div style="display:flex;align-items:center;gap:var(--sp-1);flex-wrap:wrap;"><span>禁止图元侵入禁布区</span><span class="so-verdict-chip"></span></div><div class="jlc-rules-note" style="margin-top:var(--sp-1);">按禁布区勾选的禁铺铜/禁布线/禁过孔属性分别校验重叠面积（mm²）</div></td><td style="vertical-align:top;"><label class="jlc-mf-chk"><input type="checkbox" id="mfCKeepout"' + (keepoutOn ? ' checked' : '') + ' /><span>启用检查</span></label></td><td class="mono" style="vertical-align:top;">开关</td></tr>',
        mf_bom:
          '<tr><td style="vertical-align:top;"><label for="mfCBomFields">BOM 必填字段（逗号分隔）</label></td><td colspan="2" style="vertical-align:top;"><input type="text" class="jlc-mf-input-wide" id="mfCBomFields" placeholder="如参数值、封装或物料编号字段名" value="' + esc((c.required_bom_fields || []).join(', ')) + '" /></td></tr>',
        mf_dnp:
          '<tr><td style="vertical-align:top;"><label for="mfCDnpNets">禁止不贴片（DNP）的关键网络（逗号分隔）</label></td><td colspan="2" style="vertical-align:top;"><input type="text" class="jlc-mf-input-wide" id="mfCDnpNets" placeholder="如 3V3, 5V, GND" value="' + esc((c.disallowed_dnp_nets || []).join(', ')) + '" /></td></tr>',
      };
      pane.innerHTML = renderStatusHeader(ctx, CONSTRAINT_PAGES[nodeId] || '项目规则', '在「检查方案」中勾选「项目规则」后执行。') +
        (rows[nodeId]
          ? '<table class="jlc-rules-table" style="table-layout:fixed;"><thead><tr><th style="width:60%;">规则项</th><th style="width:26%;">数值 / 开关</th><th style="width:14%;">单位</th></tr></thead><tbody>' +
            rows[nodeId] + '</tbody></table>'
          : '');
      if (nodeId === 'mf_trace') {
        pane.innerHTML +=
          '<div class="jlc-rules-sec-title">按网络最小线宽 (mm)</div>' +
          '<table class="jlc-rules-table"><thead><tr><th>网络名</th><th>最小线宽 (mm)</th><th>操作</th></tr></thead><tbody>' +
            (byNetEntries.length === 0
              ? '<tr><td colspan="3" class="jlc-rules-note">暂无按网络线宽覆盖</td></tr>'
              : byNetEntries.map(([net, val]) =>
                  '<tr><td class="mono">' + esc(net) + '</td>' +
                  '<td>' + edsTableControl({ type: 'number', step: '0.05', min: '0.05', className: 'jlc-rules-cell-input', rowLabel: net, colLabel: '最小线宽 (mm)', value: Number(val), attrs: { 'data-tw-net': net } }) + '</td>' +
                  '<td><button type="button" class="btn btn-xs" data-del-tw="' + esc(net) + '">删除</button></td></tr>',
                ).join('')) +
          '</tbody></table>' +
          '<div class="jlc-rules-form-row" style="margin-top:var(--sp-1);">' +
            edsFormField({ id: 'mfNewTwNet', type: 'text', label: '新增线宽规则网络名', srOnly: true, className: 'jlc-rules-name-input', placeholder: '网络名，如 VBUS' }) +
            edsFormField({ id: 'mfNewTwVal', type: 'number', label: '新增最小线宽 (mm)', srOnly: true, step: '0.05', min: '0.05', className: 'jlc-rules-cell-input', placeholder: '0.5' }) +
            '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfAddTw">添加线宽规则</button>' +
          '</div>';
      }
      if (nodeId === 'mf_vias') {
        pane.innerHTML +=
          '<div class="jlc-rules-sec-title">按网络最小过孔数</div>' +
          '<table class="jlc-rules-table"><thead><tr><th>网络名</th><th>最小过孔数</th><th>操作</th></tr></thead><tbody>' +
            (viaEntries.length === 0
              ? '<tr><td colspan="3" class="jlc-rules-note">暂无按网络过孔数要求</td></tr>'
              : viaEntries.map(([net, cnt]) =>
                  '<tr><td class="mono">' + esc(net) + '</td>' +
                  '<td>' + edsTableControl({ type: 'number', step: '1', min: '0', className: 'jlc-rules-cell-input', rowLabel: net, colLabel: '最小过孔数', value: Number(cnt), attrs: { 'data-via-net': net } }) + '</td>' +
                  '<td><button type="button" class="btn btn-xs" data-del-via="' + esc(net) + '">删除</button></td></tr>',
                ).join('')) +
          '</tbody></table>' +
          '<div class="jlc-rules-form-row" style="margin-top:var(--sp-1);">' +
            edsFormField({ id: 'mfNewViaNet', type: 'text', label: '新增过孔规则网络名', srOnly: true, className: 'jlc-rules-name-input', placeholder: '网络名，如 GND' }) +
            edsFormField({ id: 'mfNewViaCnt', type: 'number', label: '新增最小过孔数', srOnly: true, step: '1', min: '1', className: 'jlc-rules-cell-input', placeholder: '4' }) +
            '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfAddVia">添加过孔规则</button>' +
          '</div>';
      }

      attachBoardChoices(pane);
      const parseOptNum = (el) => {
        const s = el ? el.value.trim() : '';
        if (!s) return null;
        const v = parseFloat(s);
        return Number.isFinite(v) ? v : null;
      };
      if ((nodeId === 'mf_trace' || nodeId === 'mf_constraints') && typeof document !== 'undefined' && document && typeof document.createElement === 'function') {
        const sync = document.createElement('button');
        sync.type = 'button';
        sync.className = 'jlc-rules-btn jlc-rules-btn-secondary';
        sync.textContent = nodeId === 'mf_trace' ? '使用布线规则的最小线宽' : '使用布线规则的板边净空';
        sync.onclick = () => {
          const rules = (typeof draftDesignRules !== 'undefined' && draftDesignRules) || st.designRules || {};
          if (nodeId === 'mf_trace') c.min_trace_width_mm.default = rules.minTraceWidthMm;
          else c.edge_clearance_mm = rules.boardEdgeClearanceMm;
          ctx.setManifestDirty(true);
          renderConstraintsView(pane, nodeId, ctx);
        };
        pane.appendChild(sync);
      }
      const wEl = pane.querySelector('#mfCWidth');
      if (wEl) wEl.addEventListener('change', () => { c.board_size_max_mm.width = parseOptNum(wEl); ctx.setManifestDirty(true); });
      const hEl = pane.querySelector('#mfCHeight');
      if (hEl) hEl.addEventListener('change', () => { c.board_size_max_mm.height = parseOptNum(hEl); ctx.setManifestDirty(true); });
      const eEl = pane.querySelector('#mfCEdge');
      if (eEl) eEl.addEventListener('change', () => { c.edge_clearance_mm = parseOptNum(eEl); ctx.setManifestDirty(true); });
      const twEl = pane.querySelector('#mfCTwDef');
      if (twEl) twEl.addEventListener('change', () => { c.min_trace_width_mm.default = parseOptNum(twEl); ctx.setManifestDirty(true); });
      const koEl = pane.querySelector('#mfCKeepout');
      if (koEl) {
        koEl.addEventListener('change', () => {
          c.forbidden_keepout_overlap = Boolean(koEl.checked);
          ctx.setManifestDirty(true);
          renderConstraintsView(pane, nodeId, ctx);
        });
      }
      const bomEl = pane.querySelector('#mfCBomFields');
      if (bomEl) bomEl.addEventListener('change', () => { c.required_bom_fields = bomEl.value.split(',').map((s) => s.trim()).filter(Boolean); ctx.setManifestDirty(true); });
      const dnpEl = pane.querySelector('#mfCDnpNets');
      if (dnpEl) dnpEl.addEventListener('change', () => { c.disallowed_dnp_nets = dnpEl.value.split(',').map((s) => s.trim()).filter(Boolean); ctx.setManifestDirty(true); });

      pane.querySelectorAll('[data-tw-net]').forEach((inp) => {
        inp.addEventListener('change', () => {
          const v = parseFloat(inp.value);
          if (Number.isFinite(v) && v > 0) { c.min_trace_width_mm.by_net[inp.getAttribute('data-tw-net')] = v; ctx.setManifestDirty(true); }
        });
      });
      pane.querySelectorAll('[data-del-tw]').forEach((btn) => {
        btn.addEventListener('click', () => {
          delete c.min_trace_width_mm.by_net[btn.getAttribute('data-del-tw')];
          ctx.setManifestDirty(true);
          renderConstraintsView(pane, nodeId, ctx);
        });
      });
      const btnAddTw = pane.querySelector('#btnMfAddTw');
      if (btnAddTw) {
        btnAddTw.addEventListener('click', () => {
          const net = (pane.querySelector('#mfNewTwNet') || {}).value?.trim();
          const val = parseFloat((pane.querySelector('#mfNewTwVal') || {}).value);
          if (!net || !Number.isFinite(val) || val <= 0) return;
          c.min_trace_width_mm.by_net[net] = val;
          ctx.setManifestDirty(true);
          renderConstraintsView(pane, nodeId, ctx);
        });
      }

      pane.querySelectorAll('[data-via-net]').forEach((inp) => {
        inp.addEventListener('change', () => {
          const v = parseInt(inp.value, 10);
          if (Number.isFinite(v) && v >= 0) { c.min_via_count_per_net[inp.getAttribute('data-via-net')] = v; ctx.setManifestDirty(true); }
        });
      });
      pane.querySelectorAll('[data-del-via]').forEach((btn) => {
        btn.addEventListener('click', () => {
          delete c.min_via_count_per_net[btn.getAttribute('data-del-via')];
          ctx.setManifestDirty(true);
          renderConstraintsView(pane, nodeId, ctx);
        });
      });
      const btnAddVia = pane.querySelector('#btnMfAddVia');
      if (btnAddVia) {
        btnAddVia.addEventListener('click', () => {
          const net = (pane.querySelector('#mfNewViaNet') || {}).value?.trim();
          const cnt = parseInt((pane.querySelector('#mfNewViaCnt') || {}).value, 10);
          if (!net || !Number.isFinite(cnt) || cnt < 0) return;
          c.min_via_count_per_net[net] = cnt;
          ctx.setManifestDirty(true);
          renderConstraintsView(pane, nodeId, ctx);
        });
      }
    }

    // ---- View 4: mf_gates / mf_gate_* ----
    function renderGatesView(pane, nodeId, ctx) {
      const m = ctx.ensureManifestStructure(ctx.getManifestData());
      ctx.setManifestData(m);
      const g = m.gates;
      const gateGroups = ctx.GATE_GROUPS || [];
      const gateNodes = ctx.gateNodes || [];
      const allStages = ctx.ALL_STAGES || [];

      const groupIdx = gateNodes.findIndex((node) => node.id === nodeId);
      const group = gateGroups[groupIdx >= 0 ? groupIdx : 0];
      if (!group) return;

      const rows = group.items.map((item) => {
        const val = g[item.key];
        if (item.isBool) {
          return '<tr><td>' + esc(item.label) + '</td>' +
            '<td colspan="2"><label class="jlc-mf-chk"><input type="checkbox" data-gate-bool="' + item.key + '"' + (val ? ' checked' : '') + ' /><span>启用</span></label></td></tr>';
        }
        if (item.isStages) {
          const byCode = ['integrity', 'bom_netlist', 'semantic_diff', 'physics', 'constraints', 'native_drc', 'netcheck'];
          const cur = Array.isArray(val)
            ? val.map((ref) => (/^S\d+$/.test(ref) ? byCode[Number(ref.slice(1))] : ref.split(':').pop()))
            : byCode.filter((id) => id !== 'native_drc');
          const cbs = allStages.map((st) =>
            '<label class="jlc-mf-chk"><input type="checkbox" data-gate-reqstage="' + st.id + '"' + (cur.indexOf(st.id) >= 0 ? ' checked' : '') + ' /><span>' + esc(st.label) + '</span></label>',
          ).join('');
          return '<tr><td>' + esc(item.label) + '</td><td colspan="2"><div class="jlc-mf-stage-grid">' + cbs + '</div></td></tr>';
        }
        const enabled = val !== null && val !== undefined && val !== '';
        return '<tr>' +
          '<td><label class="jlc-mf-chk"><input type="checkbox" data-gate-en="' + item.key + '"' + (enabled ? ' checked' : '') + ' /><span>' + esc(item.label) + '</span></label></td>' +
          '<td>' + edsTableControl({
            type: 'number',
            className: 'jlc-rules-cell-input',
            rowLabel: item.label,
            colLabel: '设置',
            step: item.step,
            min: item.min,
            max: item.max,
            disabled: !enabled,
            value: enabled ? Number(val) : '',
            placeholder: '不启用',
            attrs: { 'data-gate-num': item.key, 'data-gate-int': item.isInt ? '1' : '0' },
          }) + '</td>' +
          '<td class="mono">' + esc(item.unit || '') + '</td>' +
        '</tr>';
      }).join('');

      pane.innerHTML = renderStatusHeader(ctx, group.title, '仅在方案启用对应检查时生效。取消勾选可停用该条件。') +
        '<table class="jlc-rules-table"><thead><tr><th>检查项</th><th>设置</th><th>单位</th></tr></thead><tbody>' + rows + '</tbody></table>';

      pane.querySelectorAll('[data-gate-bool]').forEach((cb) => {
        cb.addEventListener('change', () => {
          g[cb.getAttribute('data-gate-bool')] = Boolean(cb.checked);
          ctx.setManifestDirty(true);
        });
      });
      pane.querySelectorAll('[data-gate-reqstage]').forEach((cb) => {
        cb.addEventListener('change', () => {
          const picked = [];
          pane.querySelectorAll('[data-gate-reqstage]').forEach((el) => {
            if (el.checked) picked.push(el.getAttribute('data-gate-reqstage'));
          });
          g.required_stages = picked;
          ctx.setManifestDirty(true);
        });
      });
      pane.querySelectorAll('[data-gate-en]').forEach((cb) => {
        cb.addEventListener('change', () => {
          const k = cb.getAttribute('data-gate-en');
          const inp = pane.querySelector('[data-gate-num="' + k + '"]');
          if (cb.checked) {
            if (inp) {
              inp.disabled = false;
              const v = inp.value.trim() === '' ? 0 : Number(inp.value);
              inp.value = String(v);
              g[k] = inp.getAttribute('data-gate-int') === '1' ? Math.round(v) : v;
              inp.focus();
            }
          } else {
            if (inp) { inp.disabled = true; inp.value = ''; }
            g[k] = null;
          }
          ctx.setManifestDirty(true);
        });
      });
      pane.querySelectorAll('[data-gate-num]').forEach((inp) => {
        inp.addEventListener('change', () => {
          const k = inp.getAttribute('data-gate-num');
          const raw = inp.value.trim();
          if (raw === '') {
            g[k] = null;
          } else {
            const v = inp.getAttribute('data-gate-int') === '1' ? parseInt(raw, 10) : parseFloat(raw);
            if (Number.isFinite(v)) g[k] = v;
          }
          ctx.setManifestDirty(true);
        });
      });
    }

    // ---- View 5: mf_waivers ----
    const WAIVER_EXPIRING_SOON_DAYS = 14;
    let waiverStatusFilter = 'all';
    let waiverSearchQuery = '';

    function computeWaiverExpiryPlusDays(currentExpiresOn, days = 30) {
      const todayIso = new Date().toISOString().slice(0, 10);
      const cur = String(currentExpiresOn || '').trim();
      const baseIso = (/^\d{4}-\d{2}-\d{2}$/.test(cur) && cur > todayIso) ? cur : todayIso;
      const baseMs = Date.parse(baseIso + 'T00:00:00Z');
      return new Date(baseMs + days * 86400 * 1000).toISOString().slice(0, 10);
    }

    function classifyWaiverStatus(waiver, todayIso) {
      const exp = String((waiver && waiver.expires_on) || '').trim();
      if (!/^\d{4}-\d{2}-\d{2}$/.test(exp)) {
        return { key: 'active', label: '有效', cls: 'is-active' };
      }
      if (exp < todayIso) {
        return { key: 'expired', label: '已过期', cls: 'is-expired' };
      }
      const diffDays = Math.round((Date.parse(exp + 'T00:00:00Z') - Date.parse(todayIso + 'T00:00:00Z')) / 86400000);
      if (diffDays <= WAIVER_EXPIRING_SOON_DAYS) {
        return { key: 'expiring', label: '即将到期', cls: 'is-expiring' };
      }
      return { key: 'active', label: '有效', cls: 'is-active' };
    }

    function renderWaiversView(pane, ctx, opts) {
      const st = getStateSafe();
      const m = ctx.ensureManifestStructure(ctx.getManifestData());
      ctx.setManifestData(m);
      const waivers = m.waivers || [];
      const waiverRuleIds = ctx.COMMON_WAIVER_RULE_IDS || [];
      const todayIso = new Date().toISOString().slice(0, 10);

      const dlHtml = '<datalist id="mfWaiverRuleList">' +
        waiverRuleIds.map((rid) => '<option value="' + esc(rid) + '"></option>').join('') +
      '</datalist>';

      const counts = { all: waivers.length, active: 0, expiring: 0, expired: 0 };
      const enriched = waivers.map((w, idx) => {
        const status = classifyWaiverStatus(w, todayIso);
        counts[status.key] += 1;
        return { w, idx, status };
      });

      const q = waiverSearchQuery.trim().toLowerCase();
      const visible = enriched.filter(({ w, status }) => {
        if (waiverStatusFilter !== 'all' && status.key !== waiverStatusFilter) return false;
        if (q) {
          const hay = [w.rule_id, w.scope, w.reason, w.approved_by].map((v) => String(v || '').toLowerCase()).join(' ');
          if (!hay.includes(q)) return false;
        }
        return true;
      });

      const pills = [
        { key: 'all', label: '全部' },
        { key: 'active', label: '有效' },
        { key: 'expiring', label: '即将到期' },
        { key: 'expired', label: '已过期' },
      ];
      const pillsHtml = '<div class="jlc-waiver-pills" role="group" aria-label="按到期状态筛选豁免">' +
        pills.map((p) => {
          const active = waiverStatusFilter === p.key;
          return '<button type="button" class="jlc-waiver-pill' + (active ? ' is-active' : '') + '" data-w-filter="' + p.key + '" aria-pressed="' + (active ? 'true' : 'false') + '">' +
            esc(p.label) + ' <span class="jlc-waiver-pill-count">' + counts[p.key] + '</span>' +
          '</button>';
        }).join('') +
      '</div>';

      let rowsHtml = '';
      if (waivers.length === 0) {
        rowsHtml = '<tr><td colspan="7" class="jlc-rules-note">暂无豁免记录；点击「新增豁免」或在签核发现检查器中点击「豁免此项…」。</td></tr>';
      } else if (visible.length === 0) {
        rowsHtml = '<tr><td colspan="7" class="jlc-rules-note">当前筛选条件下无匹配豁免记录。</td></tr>';
      } else {
        rowsHtml = visible.map(({ w, idx, status }) => {
          const rowLbl = w.rule_id || ('豁免 #' + (idx + 1));
          return '<tr data-waiver-status="' + status.key + '">' +
            '<td>' + edsTableControl({ type: 'text', list: 'mfWaiverRuleList', className: 'jlc-mf-cell-wide mono', rowLabel: rowLbl, colLabel: '规则编号', value: w.rule_id || '', placeholder: '规则 ID', attrs: { 'data-w-idx': idx, 'data-w-key': 'rule_id' } }) + '</td>' +
            '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-mid mono', rowLabel: rowLbl, colLabel: '范围', value: w.scope || '*', placeholder: '* 或网络/位号', attrs: { 'data-w-idx': idx, 'data-w-key': 'scope' } }) + '</td>' +
            '<td><span class="jlc-waiver-status-badge ' + status.cls + '" data-w-status-badge="' + status.key + '">' + esc(status.label) + '</span></td>' +
            '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-wide', rowLabel: rowLbl, colLabel: '豁免理由', value: w.reason || '', placeholder: '必填：豁免工程理由', attrs: { 'data-w-idx': idx, 'data-w-key': 'reason' } }) + '</td>' +
            '<td>' + edsTableControl({ type: 'text', className: 'jlc-mf-cell-mid', rowLabel: rowLbl, colLabel: '审批人', value: w.approved_by || '', placeholder: '审批人', attrs: { 'data-w-idx': idx, 'data-w-key': 'approved_by' } }) + '</td>' +
            '<td>' + edsTableControl({ type: 'date', className: 'jlc-mf-cell-mid', rowLabel: rowLbl, colLabel: '到期日', value: w.expires_on || '', attrs: { 'data-w-idx': idx, 'data-w-key': 'expires_on' } }) + '</td>' +
            '<td><div class="jlc-waiver-row-actions">' +
              '<button type="button" class="btn btn-xs" data-w-renew="' + idx + '" title="将该豁免到期日延期 30 天">+30天</button>' +
              '<button type="button" class="btn btn-xs jlc-waiver-del-btn" data-w-del="' + idx + '">删除</button>' +
            '</div></td>' +
          '</tr>';
        }).join('');
      }

      pane.innerHTML =
        renderStatusHeader(ctx, '规则豁免清单', '对已知可控的签核违例登记豁免理由、到期日；保存后自动重跑签核并更新阻断结论。') +
        dlHtml +
        '<div class="jlc-rules-form-row jlc-waiver-toolbar">' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfAddWaiver">+ 新增豁免</button>' +
          pillsHtml +
          '<input type="search" id="inpMfWaiverSearch" class="jlc-rules-name-input jlc-waiver-search" value="' + esc(waiverSearchQuery) + '" placeholder="搜索规则或范围…" aria-label="搜索规则或范围" />' +
        '</div>' +
        '<table class="jlc-rules-table"><thead><tr><th>规则编号</th><th>范围</th><th>状态</th><th>豁免理由</th><th>审批人</th><th>到期日</th><th>操作</th></tr></thead><tbody>' +
          rowsHtml +
        '</tbody></table>';

      const searchInp = /** @type {HTMLInputElement | null} */ (pane.querySelector('#inpMfWaiverSearch'));
      if (searchInp) {
        if (opts && opts.restoreSearchFocus) {
          searchInp.focus();
          const pos = opts.selectionStart != null ? opts.selectionStart : searchInp.value.length;
          try { searchInp.setSelectionRange(pos, pos); } catch (_e) {}
        }
        searchInp.addEventListener('input', () => {
          waiverSearchQuery = searchInp.value;
          renderWaiversView(pane, ctx, { restoreSearchFocus: true, selectionStart: searchInp.selectionStart });
        });
      }

      pane.querySelectorAll('[data-w-filter]').forEach((btn) => {
        btn.addEventListener('click', () => {
          waiverStatusFilter = btn.getAttribute('data-w-filter') || 'all';
          renderWaiversView(pane, ctx);
        });
      });

      const btnAdd = pane.querySelector('#btnMfAddWaiver');
      if (btnAdd) {
        btnAdd.addEventListener('click', () => {
          const nowIso = new Date().toISOString();
          const defaultExp = computeWaiverExpiryPlusDays(null, 30);
          m.waivers.push({
            rule_id: '',
            scope: '*',
            reason: '',
            approved_by: (st.vcs && st.vcs.owner) || 'human:engineer',
            expires_on: defaultExp,
            created_at: nowIso,
            updated_at: nowIso,
          });
          if (waiverStatusFilter !== 'all' && waiverStatusFilter !== 'active') {
            waiverStatusFilter = 'all';
          }
          ctx.setManifestDirty(true);
          renderWaiversView(pane, ctx);
        });
      }
      pane.querySelectorAll('[data-w-idx]').forEach((inp) => {
        inp.addEventListener('change', () => {
          const idx = Number(inp.getAttribute('data-w-idx'));
          const key = inp.getAttribute('data-w-key');
          if (!m.waivers[idx]) return;
          const v = inp.value.trim();
          m.waivers[idx][key] = key === 'expires_on' ? (v || null) : v;
          m.waivers[idx].updated_at = new Date().toISOString();
          ctx.setManifestDirty(true);
          if (key === 'expires_on') {
            renderWaiversView(pane, ctx);
          }
        });
      });
      pane.querySelectorAll('[data-w-renew]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const idx = Number(btn.getAttribute('data-w-renew'));
          if (!m.waivers[idx]) return;
          m.waivers[idx].expires_on = computeWaiverExpiryPlusDays(m.waivers[idx].expires_on, 30);
          m.waivers[idx].updated_at = new Date().toISOString();
          ctx.setManifestDirty(true);
          renderWaiversView(pane, ctx);
        });
      });
      pane.querySelectorAll('[data-w-del]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const idx = Number(btn.getAttribute('data-w-del'));
          m.waivers.splice(idx, 1);
          ctx.setManifestDirty(true);
          renderWaiversView(pane, ctx);
        });
      });
    }

    // ---- View 6: mf_layout_limits (all LAYOUT_LIMITS) ----
    function renderLayoutLimitsView(pane, ctx) {
      const m = ctx.ensureManifestStructure(ctx.getManifestData());
      ctx.setManifestData(m);
      const overrides = m.layout_limits || {};
      const catalog = ctx.getEffectiveLayoutLimitsCatalog();
      const collapsed = ctx.getCollapsedLayoutCategories();

      const byId = new Map();
      const categoryOrder = [];
      const categoryMap = new Map();
      let enabledCount = 0;
      let defaultOnCount = 0;
      let optInCount = 0;
      let modifiedCount = 0;

      for (let i = 0; i < catalog.length; i += 1) {
        const item = catalog[i];
        if (!item || !item.id) continue;
        byId.set(item.id, item);
        const stLim = ctx.getLayoutLimitState(item, overrides);
        if (stLim.enabled) enabledCount += 1;
        if (stLim.defaultEnabled) defaultOnCount += 1;
        else optInCount += 1;
        if (stLim.isModified) modifiedCount += 1;

        const cat = item.category_zh || item.category || '其他';
        if (!categoryMap.has(cat)) {
          categoryOrder.push(cat);
          categoryMap.set(cat, []);
        }
        categoryMap.get(cat).push({ item, st: stLim });
      }

      const summaryHtml =
        '<div class="jlc-mf-chips-wrap" style="margin-bottom:var(--sp-2);">' +
          '<span class="so-verdict-chip">已启用 ' + enabledCount + ' / ' + byId.size + ' 项</span>' +
          '<span class="so-verdict-chip">默认开启 ' + defaultOnCount + ' 项</span>' +
          (optInCount > 0 ? '<span class="so-verdict-chip">默认关闭 ' + optInCount + ' 项</span>' : '') +
          (modifiedCount > 0 ? '<span class="so-verdict-chip is-warn">已自定义 ' + modifiedCount + ' 项</span>' : '') +
        '</div>';

      const groupsHtml = categoryOrder.map((cat) => {
        const entries = categoryMap.get(cat) || [];
        const catEnabled = entries.reduce((acc, e) => acc + (e.st.enabled ? 1 : 0), 0);
        const isOpen = !collapsed.has(cat);
        const rowsHtml = entries.map(({ item, st: stLim }) => {
          const pol = item.minimum ? '建议至少' : '建议不超过';
          const displayTitle = item.title_zh || item.title || item.id;
          const isIntUnit = item.unit === '颗' || item.unit === '条' || item.unit === '个' || item.unit === '处' || item.unit === '路';
          const stepAttr = isIntUnit ? '1' : '0.01';
          const optInBadge = !stLim.defaultEnabled
            ? '<span class="jlc-mf-optin-tag" title="勾选后启用">默认关闭</span>'
            : '';
          return '<tr' + (stLim.enabled ? '' : ' class="jlc-mf-row-disabled"') + '>' +
            '<td><label class="jlc-mf-chk"><input type="checkbox" data-ll-en="' + esc(item.id) + '"' + (stLim.enabled ? ' checked' : '') + ' />' +
              '<span>' + esc(displayTitle) + '</span>' + optInBadge + '</label></td>' +
            '<td>' + esc(pol) + '</td>' +
            '<td>' + edsTableControl({ type: 'number', step: stepAttr, min: '0', className: 'jlc-rules-cell-input', rowLabel: displayTitle, colLabel: '当前阈值', value: stLim.val, disabled: !stLim.enabled, attrs: { 'data-ll-val': item.id } }) + '</td>' +
            '<td class="mono">' + esc(item.unit || 'mm') + '</td>' +
            '<td class="mono">' + esc(String(item.default_value)) + '</td>' +
            '<td>' + (stLim.isModified ? '<button type="button" class="btn btn-xs" data-ll-rst="' + esc(item.id) + '">重置</button>' : '—') + '</td>' +
          '</tr>';
        }).join('');

        return '<details class="jlc-mf-group" data-ll-cat="' + esc(cat) + '"' + (isOpen ? ' open' : '') + '>' +
          '<summary class="jlc-mf-group-sum">' +
            '<span>' + esc(cat) + '</span>' +
            '<span class="jlc-mf-group-meta">已启用 ' + catEnabled + ' / ' + entries.length + '</span>' +
          '</summary>' +
          '<table class="jlc-rules-table"><thead><tr><th>检查项</th><th>判定方向</th><th>当前阈值</th><th>单位</th><th>默认</th><th>操作</th></tr></thead><tbody>' +
            rowsHtml +
          '</tbody></table>' +
        '</details>';
      }).join('');

      pane.innerHTML =
        renderStatusHeader(ctx, '版图审查项', '勾选检查项并调整触发阈值，下一次检查生效。') +
        summaryHtml +
        groupsHtml;

      pane.querySelectorAll('details[data-ll-cat]').forEach((det) => {
        det.addEventListener('toggle', () => {
          const cat = det.getAttribute('data-ll-cat');
          if (!cat) return;
          if (det.open) collapsed.delete(cat);
          else collapsed.add(cat);
        });
      });

      pane.querySelectorAll('[data-ll-en]').forEach((cb) => {
        cb.addEventListener('change', () => {
          const id = cb.getAttribute('data-ll-en');
          const item = byId.get(id);
          const defaultEnabled = item ? ctx.getItemDefaultEnabled(item) : true;
          const defaultVal = item ? Number(item.default_value) : null;
          const prev = m.layout_limits[id];
          const cur = (prev && typeof prev === 'object') ? Object.assign({}, prev) : {};
          if (typeof prev === 'number' && Number.isFinite(prev)) cur.value = prev;
          cur.enabled = Boolean(cb.checked);
          const hasCustomVal = cur.value != null && cur.value !== '' && Number.isFinite(Number(cur.value)) &&
            (defaultVal == null || Math.abs(Number(cur.value) - defaultVal) > 1e-9);
          if (cur.enabled === defaultEnabled && !hasCustomVal) {
            delete m.layout_limits[id];
          } else {
            m.layout_limits[id] = cur;
          }
          ctx.persistLocalLayoutLimits(m.layout_limits);
          ctx.setManifestDirty(true);
          renderLayoutLimitsView(pane, ctx);
        });
      });
      pane.querySelectorAll('[data-ll-val]').forEach((inp) => {
        inp.addEventListener('change', () => {
          const id = inp.getAttribute('data-ll-val');
          const v = parseFloat(inp.value);
          if (!Number.isFinite(v) || v < 0) return;
          const item = byId.get(id);
          const stLim = item ? ctx.getLayoutLimitState(item, m.layout_limits) : { defaultEnabled: true, defaultVal: null, enabled: true };
          const prev = m.layout_limits[id];
          const cur = (prev && typeof prev === 'object') ? Object.assign({}, prev) : {};
          cur.enabled = stLim.enabled;
          cur.value = v;
          if (cur.enabled === stLim.defaultEnabled && stLim.defaultVal != null && Math.abs(v - stLim.defaultVal) <= 1e-9) {
            delete m.layout_limits[id];
          } else {
            m.layout_limits[id] = cur;
          }
          ctx.persistLocalLayoutLimits(m.layout_limits);
          ctx.setManifestDirty(true);
          renderLayoutLimitsView(pane, ctx);
        });
      });
      pane.querySelectorAll('[data-ll-rst]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const id = btn.getAttribute('data-ll-rst');
          delete m.layout_limits[id];
          ctx.persistLocalLayoutLimits(m.layout_limits);
          ctx.setManifestDirty(true);
          renderLayoutLimitsView(pane, ctx);
        });
      });
    }

    // ---- View 7: mf_yaml ----
    function renderYamlView(pane, ctx) {
      const yamlText = ctx.getManifestYamlText() || '';
      pane.innerHTML =
        renderStatusHeader(ctx, '项目签核文本配置', '直接编辑项目签核文本配置；保存时会执行完整校验并原子写盘。') +
        '<div class="jlc-rules-form-row">' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfYamlReload">从磁盘重载</button>' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfYamlCopy">复制配置</button>' +
          '<button type="button" class="jlc-rules-btn jlc-rules-btn-secondary" id="btnMfYamlReset">恢复默认模板</button>' +
        '</div>' +
        '<div data-eds-tech>' +
          '<textarea id="mfYamlTextarea" class="jlc-mf-yaml-area mono" spellcheck="false" aria-label="项目签核文本配置">' + esc(yamlText) + '</textarea>' +
        '</div>';

      const ta = pane.querySelector('#mfYamlTextarea');
      if (ta) {
        ta.addEventListener('input', () => {
          ctx.setManifestYamlText(ta.value);
          ctx.setManifestYamlDirty(true);
        });
      }
      const btnReload = pane.querySelector('#btnMfYamlReload');
      if (btnReload) {
        btnReload.addEventListener('click', async () => {
          await ctx.loadManifestFromBridge(true);
          renderYamlView(pane, ctx);
          notifyBanner('已从磁盘重新加载项目签核配置。', 'info');
        });
      }
      const btnCopy = pane.querySelector('#btnMfYamlCopy');
      if (btnCopy) {
        btnCopy.addEventListener('click', async () => {
          const txt = ta ? ta.value : ctx.getManifestYamlText();
          const ok = typeof copyTextToClipboard === 'function'
            ? await copyTextToClipboard(txt || '', { format: 'text', source: 'manifest_config' })
            : false;
          notifyBanner(ok ? '已复制项目签核配置到剪贴板。' : '复制失败。', ok ? 'ok' : 'warn');
        });
      }
      const btnReset = pane.querySelector('#btnMfYamlReset');
      if (btnReset) {
        btnReset.addEventListener('click', () => {
          ctx.setManifestData(ctx.defaultManifestObject());
          ctx.setManifestDirty(true);
          ctx.setManifestYamlDirty(false);
          notifyBanner('已重置为默认项目配置，点击「应用」或「确认」写入磁盘。', 'info');
          renderYamlView(pane, ctx);
        });
      }
    }

    return {
      CONSTRAINT_PAGES,
      renderErrorsBanner,
      renderStatusHeader,
      renderProjectView,
      renderTargetsView,
      renderConstraintsView,
      renderGatesView,
      renderWaiversView,
      renderLayoutLimitsView,
      renderYamlView,
      attachBoardChoices,
    };
  })();

  if (typeof module !== 'undefined' && module && module.exports) {
    Object.assign(module, { exports: ManifestRulesViews });
  } else if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
    Object.assign(globalThis, { ManifestRulesViews });
  }
