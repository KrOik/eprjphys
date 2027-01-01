  // ===== Review Selection, Deep-Link Resolution & Revision Pair Helpers =====
  const WsReviewSelection = (() => {
    function create(rt) {


    function selectPinById(pinId, shouldFocus) {
      const pins = rt.currentReviewData().pins || [];
      const idx = pins.findIndex((p) => p.pin_id === pinId);
      if (idx === -1) return false;
      const pin = pins[idx];
      rt.revUi.selectedPinId = pin.pin_id;
      rt.revUi.selectedEcnId = null;
      AppStore.select({ ws: 'review', kind: 'pin', id: pin.pin_id, item: pin, label: '图钉 #' + (idx + 1) });
      if (shouldFocus) {
        const x = Number(pin.x_mm || 0);
        const y = Number(pin.y_mm || 0);
        rt.focusBbox([x - 2, y - 2, x + 2, y + 2]);
      }
      rt.scheduleDraw();
      return true;
    }


    // ===== Selection & Deep Link Resolution =====
    function selectEcnById(ecnId, shouldFocus, automatic = false) {
      const diff = vcsCurrentDiff();
      const items = (diff && diff.ecn_items) || [];
      const found = items.find((e) => e.id === ecnId) || null;
      if (!found) return false;
      rt.revUi.selectedPinId = null;
      rt.revUi.selectedEcnId = found.id;
      const lbl = found.id + (found.refdes ? (' · ' + found.refdes) : (found.net ? (' · ' + found.net) : ''));
      AppStore.select({ ws: 'review', kind: 'ecn', id: found.id, item: found, label: lbl, automatic });
      if (shouldFocus && found.bbox_mm) {
        rt.focusBbox(found.bbox_mm);
      } else if (found.bbox_mm) {
        rt.resolveDeps().AppStore.patchVcs({ diffFocusBox: found.bbox_mm }, { silent: true });
      }
      updateSelectedTableRow();
      updateEcnStepperUi();
      updateIsolationUi();
      rt.scheduleDraw();
      return true;
    }


    function updateEcnStepperUi() {
      if (!rt.revUi.panel) return;
      const diff = vcsCurrentDiff();
      const filtered = rt.getFilteredEcnItems(diff);
      const total = filtered.length;
      const idx = filtered.findIndex((e) => e.id === rt.revUi.selectedEcnId);
      const text = (idx >= 0 ? (idx + 1) : 0) + ' / ' + total;
      ['#wsRevStepCount', '#wsRevDrawerStepCount'].forEach((sel) => {
        const el = rt.revUi.panel.querySelector(sel);
        if (el) el.textContent = text;
      });
      ['#wsRevStepPrev', '#wsRevStepNext', '#wsRevDrawerStepPrev', '#wsRevDrawerStepNext'].forEach((sel) => {
        const btn = rt.revUi.panel.querySelector(sel);
        if (btn instanceof HTMLButtonElement) btn.disabled = total === 0;
      });
    }


    function stepEcn(delta) {
      const diff = vcsCurrentDiff();
      const filtered = rt.getFilteredEcnItems(diff);
      if (!filtered.length) return false;
      const idx = filtered.findIndex((e) => e.id === rt.revUi.selectedEcnId);
      let nextIdx;
      if (idx === -1) {
        nextIdx = delta >= 0 ? 0 : filtered.length - 1;
      } else {
        nextIdx = (idx + delta + filtered.length) % filtered.length;
      }
      const ok = selectEcnById(filtered[nextIdx].id, true);
      if (ok && rt.revUi.panel) {
        const row = rt.revUi.panel.querySelector('tr[data-ecn-id].selected');
        if (row && typeof row.scrollIntoView === 'function') {
          row.scrollIntoView({ block: 'nearest' });
        }
      }
      return ok;
    }


    function updateIsolationUi() {
      if (!rt.revUi.panel) return;
      const diff = vcsCurrentDiff();
      const iso = rt.ensureIsolationState();
      const target = rt.getActiveIsolationTarget(diff);
      const pill = rt.revUi.panel.querySelector('#wsRevIsolatePill');
      const pillLabel = rt.revUi.panel.querySelector('#wsRevIsolateLabel');
      if (pill && pillLabel) {
        if (target) {
          pillLabel.textContent = '隔离: ' + target.label;
          pill.style.display = '';
        } else {
          pill.style.display = 'none';
        }
      }
      const btnBar = rt.revUi.panel.querySelector('#wsRevIsolateBtn');
      if (btnBar) EDS.syncToggleButton(btnBar, Boolean(iso.active && target));
      const btnSearch = rt.revUi.panel.querySelector('#wsRevIsolateSearch');
      if (btnSearch) EDS.syncToggleButton(btnSearch, Boolean(iso.active && iso.source === 'search'));
    }


    function toggleRulerMode(forceState) {
      const r = rt.ensureRulerState();
      r.active = typeof forceState === 'boolean' ? forceState : !r.active;
      if (!r.active) {
        r.p1 = null;
        r.p2 = null;
        r.snapPoint = null;
      }
      if (rt.revUi.panel) {
        const btn = rt.revUi.panel.querySelector('#wsRevRuler');
        if (btn) EDS.syncToggleButton(btn, r.active);
        const stage = rt.revUi.panel.querySelector('#wsRevStage');
        if (stage) stage.classList.toggle('measuring', r.active);
      }
      rt.updateRulerStatus();
      rt.scheduleDraw();
    }


    function resolveDeepSelect(target) {
      const diff = vcsCurrentDiff();
      if (!diff || !target) return false;
      const items = diff.ecn_items || [];
      let match = null;
      if (typeof target === 'string') {
        const q = target.trim().toLowerCase();
        match = items.find((e) => String(e.id || '').toLowerCase() === q)
          || items.find((e) => String(e.refdes || '').toLowerCase() === q)
          || items.find((e) => String(e.net || '').toLowerCase() === q)
          || items.find((e) => String(e.title || '').toLowerCase().includes(q));
      } else if (typeof target === 'object') {
        const idQ = String(target.ecn_id || target.id || '').toLowerCase();
        const refQ = String(target.refdes || '').toLowerCase();
        const netQ = String(target.net || '').toLowerCase();
        const lyrQ = String(target.layer || '').toLowerCase();
        if (idQ) match = items.find((e) => String(e.id || '').toLowerCase() === idQ);
        if (!match && refQ) match = items.find((e) => String(e.refdes || '').toLowerCase() === refQ);
        if (!match && netQ && lyrQ) {
          match = items.find((e) => String(e.net || '').toLowerCase() === netQ && String(e.layer || '').toLowerCase() === lyrQ);
        }
        if (!match && netQ) match = items.find((e) => String(e.net || '').toLowerCase() === netQ);
        if (!match && edsNum(target.x_mm) != null && edsNum(target.y_mm) != null) {
          const tx = Number(target.x_mm);
          const ty = Number(target.y_mm);
          let bestDist = Infinity;
          for (const e of items) {
            if (!Array.isArray(e.bbox_mm) || e.bbox_mm.length !== 4) continue;
            const cx = 0.5 * (e.bbox_mm[0] + e.bbox_mm[2]);
            const cy = 0.5 * (e.bbox_mm[1] + e.bbox_mm[3]);
            const d = Math.hypot(cx - tx, cy - ty);
            if (d < bestDist) { bestDist = d; match = e; }
          }
        }
      }
      if (match) {
        selectEcnById(match.id, true);
        return true;
      }
      // Clear stale non-ECN selection (e.g. Signoff finding deep-link) when no ECN matched
      if (AppStore.selection && AppStore.selection.ws === 'review' &&
          AppStore.selection.kind !== 'ecn' && AppStore.selection.kind !== 'pin') {
        AppStore.selection = null;
      }
      // Fallback: if finding carries coordinates directly, highlight bbox even without ECN match
      if (typeof target === 'object') {
        if (Array.isArray(target.bbox_mm) && target.bbox_mm.length === 4) {
          rt.focusBbox(target.bbox_mm);
          rt.scheduleDraw();
          return true;
        }
        if (edsNum(target.x_mm) != null && edsNum(target.y_mm) != null) {
          const x = Number(target.x_mm);
          const y = Number(target.y_mm);
          rt.focusBbox([x - 2.5, y - 2.5, x + 2.5, y + 2.5]);
          rt.scheduleDraw();
          return true;
        }
      }
      return false;
    }


    function updateSelectedTableRow() {
      if (!rt.revUi.panel) return;
      rt.revUi.panel.querySelectorAll('tr[data-ecn-id]').forEach((tr) => {
        const isSelected = tr.getAttribute('data-ecn-id') === rt.revUi.selectedEcnId;
        tr.classList.toggle('selected', isSelected);
        const trigger = tr.querySelector('button[data-ecn-trigger]');
        if (trigger) trigger.setAttribute('aria-pressed', String(isSelected));
      });
      rt.revUi.panel.querySelectorAll('tr[data-sch-id]').forEach((tr) => {
        const isSelected = tr.getAttribute('data-sch-id') === rt.revUi.selectedSchId;
        tr.classList.toggle('selected', isSelected);
        const trigger = tr.querySelector('button[data-sch-trigger]');
        if (trigger) trigger.setAttribute('aria-pressed', String(isSelected));
      });
    }


    const WORK = '__WORKDIR__';

    const presets = { live: '当前修改', recent: '最近两次快照', custom: '自定义对比' };


    function reviewChoices() {
      const v = state.vcs;
      const status = v.boardStatus || {};
      const dirty = state.boardDirty || status.dirty || ['modified', 'metadata_only_change', 'untracked'].includes(status.state);
      const clean = !dirty && status.state === 'clean';
      const head = v.headCommit?.commit_id;
      const history = new Map((v.commits || []).filter(c => c?.commit_id).map(c => [c.commit_id, c]));
      if (head) history.set(head, { ...v.headCommit, ...history.get(head) });
      const parent = history.get(head)?.parent_ids?.[0];
      const items = [{
        ref: WORK, group: '当前工作', name: '当前设计', badge: '当前',
        detail: dirty ? '有未提交修改' : clean ? '与最近快照一致' : '运行时读取 PCB',
      }];
      const branchNames = new Set();
      for (const br of v.branches || []) {
        if (!br?.name || br.commit_id === null) continue;
        branchNames.add(br.name);
        items.push({
          ref: 'refs/heads/' + br.name,
          group: '分支',
          name: br.name,
          badge: [br.is_current && '当前', br.is_protected && '保护'].filter(Boolean).join(' · '),
          detail: br.commit_id ? String(br.commit_id).slice(0, 8) : '',
          hint: ['分支 ' + br.name, br.commit_id || ''].filter(Boolean).join(' · '),
        });
      }
      const time = c => Date.parse(c.timestamp_utc) || 0;
      for (const c of [...history.values()].sort((a, b) => time(b) - time(a))) {
        const first = c.parent_ids?.length === 0;
        const latest = c.commit_id === head;
        const name = String(c.message || '').replace(/^自动基线[：:]\s*/, '').trim() || '未命名快照';
        items.push({
          ref: c.commit_id, group: '已保存的快照', name,
          badge: [latest && '最新', first && '初始'].filter(Boolean).join(' · '),
          detail: [vcsFormatShortTime(c.timestamp_utc), c.commit_id.slice(0, 8)].filter(Boolean).join(' · '),
          hint: [c.branch || v.branch, name, c.commit_id].filter(Boolean).join(' · '),
        });
      }
      for (const tag of v.tags || []) {
        if (tag?.name) items.push({ ref: tag.name, group: '版本标签', name: tag.name, badge: '标签', detail: String(tag.commit_id || '').slice(0, 8) });
      }
      const resolve = ref => {
        if (ref === 'HEAD' && head) return head;
        if (ref && branchNames.has(ref)) return 'refs/heads/' + ref;
        return ref;
      };
      for (const ref of [v.diffBaseRef, v.diffHeadRef, parent]) {
        if (ref && !items.some(i => i.ref === resolve(ref))) {
          items.push({ ref, group: '其他版本', name: ref === 'HEAD' ? '尚无快照' : rt.shortRef(ref), detail: '', badge: '' });
        }
      }
      return { items, resolve, head, parent, clean };
    }


    function renderPair(choices) {
      const v = state.vcs;
      const { items, resolve, head, parent } = choices;
      const disabled = v.diffBusy ? ' disabled' : '';
      const active = rt.revUi.preset === 'custom' ? 'custom' : (v.diffBaseRef === 'HEAD' && v.diffHeadRef === WORK ? 'live' :
        parent && v.diffBaseRef === parent && resolve(v.diffHeadRef) === head ? 'recent' : 'custom');
      const modes = Object.entries(presets).map(([key, label]) =>
        '<button type="button" data-preset="' + key + '" aria-pressed="' + (active === key) + '"' +
        (key === 'recent' && !parent ? ' disabled title="需要至少两次快照"' : disabled) + '>' + label + '</button>').join('');
      function picker(id, role, label, ref) {
        const selected = items.find(i => i.ref === resolve(ref));
        const rows = items.map((item, index) => {
          if (item.ref === 'HEAD') return '';
          const section = items[index - 1]?.group === item.group ? '' : '<div class="rev-section">' + item.group + '</div>';
          return section + '<button type="button" data-choice="' + index + '" aria-pressed="' + (item === selected) +
            '" title="' + escapeHtml(item.hint || item.detail) + '"><span>' + (item === selected ? '✓' : '') +
            '</span><span class="rev-caption"><strong>' + escapeHtml(item.name) + '</strong><small>' +
            escapeHtml(item.detail) + '</small></span><span class="rev-status">' + item.badge + '</span></button>';
        }).join('');
        const name = ref === 'HEAD' && head ? '最近保存的快照' : selected?.name || '选择版本';
        const detail = ref === 'HEAD' && head ? selected?.name : selected?.detail;
        return '<div class="rev-picker"><button type="button" class="ws-rev-select" id="' + id +
          '" popovertarget="' + id + 'List" title="' + escapeHtml(selected?.hint || detail || name) + '"' + disabled + '>' +
          EDS.RoleBadge(role) + '<span class="rev-caption"><small>' + label + '</small><strong>' + escapeHtml(name) +
          '</strong><small>' + escapeHtml(detail || '—') + '</small></span>▾</button>' +
          '<div popover="auto" class="rev-list" id="' + id + 'List" aria-label="' + label + '">' + rows + '</div></div>';
      }
      return '<div class="rev-comparison"><div class="rev-presets">' + modes + '</div><div class="rev-pair">' +
        picker('wsRevBaseSel', 'A', '基准版本', v.diffBaseRef) +
        '<button type="button" class="btn" id="wsRevSwap" title="交换对比方向" aria-label="交换对比方向"' + disabled + '>⇄</button>' +
        picker('wsRevHeadSel', 'B', '对比版本', v.diffHeadRef) + '</div></div>';
    }

      return {
        selectPinById,
        selectEcnById,
        updateEcnStepperUi,
        stepEcn,
        updateIsolationUi,
        toggleRulerMode,
        resolveDeepSelect,
        updateSelectedTableRow,
        WORK,
        presets,
        reviewChoices,
        renderPair,
      };
    }

    return { create };
  })();
