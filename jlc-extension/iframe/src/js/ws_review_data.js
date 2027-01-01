  // ===== Review Tokens, Filters, Layer Colors & ECN/Pin Data =====
  const WsReviewData = (() => {
    function create(rt) {


    function readReviewTokens() {
      return {
        pcbBg: getCssToken('--pcb-bg'),
        pcbGrid: getCssToken('--pcb-grid'),
        pcbFrame: getCssToken('--pcb-frame'),
        pcbText: getCssToken('--pcb-text'),
        added: getCssToken('--change-added'),
        removed: getCssToken('--change-removed'),
        modified: getCssToken('--change-modified'),
        unchanged: getCssToken('--change-unchanged'),
        unchangedAlpha: parseFloat(getCssToken('--change-unchanged-opacity')) || 0.35,
        focus: getCssToken('--int-selected'),
        accentOn: getCssToken('--accent-on'),
        layerTop: getCssToken('--pcb-layer-top'),
        layerBottom: getCssToken('--pcb-layer-bottom'),
        layerInner: getCssToken('--pcb-layer-inner'),
        layerSilkTop: getCssToken('--pcb-layer-silk-top'),
        layerSilkBottom: getCssToken('--pcb-layer-silk-bottom'),
        layerOutline: getCssToken('--pcb-layer-outline'),
        layerMulti: getCssToken('--pcb-layer-multi'),
        fontMono: getCssToken('--font-mono'),
      };
    }


    function tok() {
      if (!rt.revUi.tokens) rt.revUi.tokens = readReviewTokens();
      return rt.revUi.tokens;
    }


    function parseReviewInnerLayerIndex(layerName) {
      const raw = String(layerName == null ? '' : layerName).trim();
      if (!raw) return null;
      const innerMatch = /inner(?:[\s_-]?layer)?[\s_-]?(\d+)/i.exec(raw);
      if (innerMatch) return Number(innerMatch[1]);
      const altMatch = /^(?:in|signal|plane|mid)[\s_-]?(\d+)$/i.exec(raw);
      if (altMatch) return Number(altMatch[1]);
      return null;
    }


    function classifyReviewLayerKind(layerName) {
      const low = String(layerName == null ? '' : layerName).trim().toLowerCase();
      const compact = low.replace(/[\s_-]+/g, '');
      if (
        !compact ||
        compact === 'top' ||
        compact === 'toplayer' ||
        compact === 'f.cu' ||
        compact === 'l1' ||
        low === '顶层'
      ) {
        return 'top';
      }
      if (
        compact === 'bottom' ||
        compact === 'bottomlayer' ||
        compact === 'b.cu' ||
        low === '底层'
      ) {
        return 'bottom';
      }
      return 'inner';
    }


    function layerColor(name) {
      const t = tok();
      const raw = String(name == null ? '' : name).trim();
      const low = raw.toLowerCase();
      if (low.includes('top') && low.includes('silk')) return t.layerSilkTop;
      if (low.includes('bot') && low.includes('silk')) return t.layerSilkBottom;
      if (low.includes('top') || (raw && classifyReviewLayerKind(raw) === 'top')) return t.layerTop;
      if (low.includes('bot') || classifyReviewLayerKind(raw) === 'bottom') return t.layerBottom;
      if (low.includes('multi')) return t.layerMulti;
      if (low.includes('out')) return t.layerOutline;
      const innerIdx = parseReviewInnerLayerIndex(raw);
      if (innerIdx === 2 || /l3/.test(low)) return 'rgb(192, 132, 252)';
      if (innerIdx === 3 || /l4/.test(low)) return 'rgb(56, 189, 248)';
      if (innerIdx === 4 || /l5/.test(low)) return 'rgb(251, 146, 60)';
      return t.layerInner;
    }


    function ensureFiltersState(deps) {
      const d = rt.resolveDeps(deps);
      const f = d.state.vcs.filters;
      if (!f || typeof f !== 'object' || !f.layers || !f.kinds) {
        d.AppStore.patchVcs({
          filters: {
            layers: {},
            kinds: {
              traces: true,
              pours: true,
              vias: true,
              pads: true,
              components: true,
              outline: true,
            },
          },
        });
      }
      return d.state.vcs.filters;
    }


    function ensureIsolationState(deps) {
      const d = rt.resolveDeps(deps);
      if (!d.state.vcs.diffIsolation || typeof d.state.vcs.diffIsolation !== 'object') {
        d.AppStore.patchVcs({ diffIsolation: { active: false, source: 'none' } });
      }
      return d.state.vcs.diffIsolation;
    }


    function ensureRulerState(deps) {
      const d = rt.resolveDeps(deps);
      if (!d.state.vcs.diffRuler || typeof d.state.vcs.diffRuler !== 'object') {
        d.AppStore.patchVcs({ diffRuler: { active: false, p1: null, p2: null, snapPoint: null } });
      }
      return d.state.vcs.diffRuler;
    }


    function collectLayers(diff) {
      const set = new Set(Object.keys((diff && diff.layer_diff) || {}));
      for (const g of [diff && diff.base_geometry, diff && diff.head_geometry]) {
        if (!g) continue;
        for (const k of ['traces', 'vias', 'pads', 'pours', 'keepouts', 'components']) {
          for (const it of (g[k] || [])) {
            if (it && it.layer) set.add(it.layer);
          }
        }
      }
      if (set.size === 0) set.add('TopLayer');
      return Array.from(set).sort();
    }


    function syncLayerFilters(diff) {
      const layers = collectLayers(diff);
      const f = ensureFiltersState();
      layers.forEach((lyr) => {
        if (!Object.prototype.hasOwnProperty.call(f.layers, lyr)) {
          f.layers[lyr] = true;
        }
      });
      return layers;
    }


    function countLayerDelta(diff, layerName) {
      const ld = (diff && diff.layer_diff && diff.layer_diff[layerName]) || {};
      let add = 0;
      let rem = 0;
      let mod = 0;
      for (const k of ['traces', 'vias', 'pads', 'pours', 'keepouts']) {
        if (ld[k]) {
          add += (ld[k].added || []).length;
          rem += (ld[k].removed || []).length;
          mod += (ld[k].modified || []).length;
        }
      }
      return { add, rem, mod, total: add + rem + mod };
    }


    function layerVisible(layerName) {
      if (!layerName) return true;
      const f = ensureFiltersState();
      if (Object.prototype.hasOwnProperty.call(f.layers, layerName)) {
        return Boolean(f.layers[layerName]);
      }
      return true;
    }


    function kindVisible(kind) {
      const f = ensureFiltersState();
      return f.kinds[kind] !== false;
    }


    function getActiveIsolationTarget(diff) {
      const iso = ensureIsolationState();
      if (!iso.active) return null;
      if (iso.source === 'search') {
        const raw = rt.revUi.ecnQuery.trim();
        if (!raw) return null;
        return { mode: 'query', query: raw.toLowerCase(), label: raw };
      }
      if (iso.source === 'ecn') {
        const items = (diff && diff.ecn_items) || [];
        const ecn = items.find((e) => e.id === rt.revUi.selectedEcnId) || null;
        if (!ecn) return null;
        const net = String(ecn.net || '').trim().toLowerCase();
        const refdes = String(ecn.refdes || '').trim().toLowerCase();
        if (!net && !refdes) return null;
        return {
          mode: 'ecn',
          net,
          refdes,
          label: [ecn.net, ecn.refdes].filter(Boolean).join(' · '),
        };
      }
      return null;
    }


    function matchesIsolation(item, target) {
      if (!target) return true;
      if (!item) return false;
      const checkOne = (obj) => {
        if (!obj || typeof obj !== 'object') return false;
        const iNet = String(obj.net || '').trim().toLowerCase();
        const iRef = String(obj.refdes || '').trim().toLowerCase();
        if (target.mode === 'query') {
          return Boolean((iNet && iNet.includes(target.query)) || (iRef && iRef.includes(target.query)));
        }
        return Boolean((target.net && iNet === target.net) || (target.refdes && iRef === target.refdes));
      };
      if (item.base || item.head) {
        return checkOne(item.base) || checkOne(item.head);
      }
      return checkOne(item);
    }


    function getFilteredEcnItems(diff) {
      const items = (diff && diff.ecn_items) || [];
      const sevFilter = state.vcs.ecnSevFilter || 'all';
      const q = rt.revUi.ecnQuery.trim().toLowerCase();
      return items.filter((e) => {
        if (sevFilter !== 'all' && e.severity !== sevFilter) return false;
        if (!q) return true;
        return [e.id, e.title, e.detail, e.refdes, e.net, e.layer, e.category]
          .join(' ').toLowerCase().includes(q);
      });
    }


    function inferChangeKind(ecn) {
      const t = String((ecn && ecn.title) || '').toLowerCase();
      if (t.includes('added')) return 'added';
      if (t.includes('removed')) return 'removed';
      return 'modified';
    }


    function categoryZh(cat) {
      const map = {
        bom: 'BOM',
        schematic: '原理图',
        placement: '布局',
        netlist: '网表',
        routing: '布线',
        via: '过孔',
        pour: '铺铜',
        keepout: '禁布区',
        stackup: '叠层',
        outline: '板框',
      };
      return map[cat] || cat || '其他';
    }


    function riskBadge(sev) {
      const s = String(sev || 'low').toLowerCase();
      if (s === 'critical') return '<span class="badge err">高风险</span>';
      if (s === 'high') return '<span class="badge warn">高</span>';
      if (s === 'medium') return '<span class="badge info">中</span>';
      return '<span class="badge skipped">低</span>';
    }


    function currentReviewData() {
      const r = state.vcs && state.vcs.reviewData;
      return (r && typeof r === 'object') ? r : { pins: [], ecn_statuses: {}, checklist: [], signoffs: [] };
    }


    function ecnReviewStatus(ecnId) {
      const st = currentReviewData().ecn_statuses?.[ecnId]?.status;
      return (st === 'approved' || st === 'needs_fix') ? st : 'pending';
    }


    function ecnReviewStatusLabel(st) {
      if (st === 'approved') return '已通过';
      if (st === 'needs_fix') return '需修改';
      return '待审';
    }


    function ecnReviewStatusBadge(st) {
      const safeSt = (st === 'approved' || st === 'needs_fix') ? st : 'pending';
      return '<span class="ws-rev-status-badge ws-rev-st-' + safeSt + '">' + escapeHtml(ecnReviewStatusLabel(safeSt)) + '</span>';
    }


    function countPinsForEcn(ecn) {
      if (!ecn) return 0;
      const pins = currentReviewData().pins || [];
      return pins.filter((p) =>
        (p.ecn_id && p.ecn_id === ecn.id) || (ecn.refdes && p.refdes && p.refdes === ecn.refdes)
      ).length;
    }


    function renderPinCardHtml(pin, idx) {
      const replies = Array.isArray(pin.replies) ? pin.replies : [];
      const repliesHtml = replies.map((r) =>
        '<div class="ws-rev-reply-item"><strong>' + escapeHtml(r.author || 'reviewer') + ':</strong> ' +
        escapeHtml(r.body || '') + '</div>'
      ).join('');
      const st = pin.status === 'resolved' ? 'resolved' : 'open';
      const isEditing = rt.revUi.editingPinId === pin.pin_id;
      const safeId = escapeHtml(pin.pin_id);
      if (isEditing) {
        return '<div class="ws-rev-pin-card is-editing" data-pin-card="' + safeId + '">' +
          '<div class="ws-rev-pin-meta">' +
            '<span><strong>#' + escapeHtml(String(idx)) + '</strong> ' + escapeHtml(pin.author || 'reviewer') +
            ' (' + escapeHtml(Number(pin.x_mm || 0).toFixed(2)) + ', ' + escapeHtml(Number(pin.y_mm || 0).toFixed(2)) + ' mm)</span>' +
            '<span class="ws-rev-status-badge ws-rev-st-' + st + '">' + (st === 'resolved' ? '已解决' : '待处理') + '</span>' +
          '</div>' +
          '<div class="ws-rev-inline-row" style="margin-top:4px;">' +
            '<input type="text" class="ws-rev-input" data-pin-edit-input="' + safeId + '" value="' + escapeHtml(pin.body || '') + '" style="flex:1;">' +
            '<button type="button" class="btn btn-xs btn-primary" data-pin-edit-save="' + safeId + '">保存</button>' +
            '<button type="button" class="btn btn-xs" data-pin-edit-cancel="' + safeId + '">取消</button>' +
          '</div>' +
        '</div>';
      }
      return '<div class="ws-rev-pin-card" data-pin-card="' + safeId + '">' +
        '<div class="ws-rev-pin-meta">' +
          '<span><strong>#' + escapeHtml(String(idx)) + '</strong> ' + escapeHtml(pin.author || 'reviewer') +
          ' (' + escapeHtml(Number(pin.x_mm || 0).toFixed(2)) + ', ' + escapeHtml(Number(pin.y_mm || 0).toFixed(2)) + ' mm)</span>' +
          '<span class="ws-rev-status-badge ws-rev-st-' + st + '">' + (st === 'resolved' ? '已解决' : '待处理') + '</span>' +
        '</div>' +
        '<div class="ws-rev-pin-body">' + escapeHtml(pin.body || '') + '</div>' +
        (repliesHtml ? '<div class="ws-rev-reply-list">' + repliesHtml + '</div>' : '') +
        '<div class="ws-rev-pin-actions">' +
          '<div class="ws-rev-inline-row">' +
            '<button type="button" class="btn btn-xs" data-pin-toggle="' + safeId + '" data-pin-next="' + (st === 'resolved' ? 'open' : 'resolved') + '">' +
              (st === 'resolved' ? '重新打开' : '标记已解决') +
            '</button>' +
            '<button type="button" class="btn btn-xs" data-pin-focus="' + safeId + '">定位</button>' +
            '<button type="button" class="btn btn-xs" data-pin-edit="' + safeId + '">编辑</button>' +
          '</div>' +
          '<button type="button" class="btn btn-xs ws-rev-btn-danger" data-pin-delete="' + safeId + '">删除</button>' +
        '</div>' +
        '<div class="ws-rev-inline-row" style="margin-top:4px;">' +
          '<input type="text" class="ws-rev-input" placeholder="输入回复…" data-pin-reply-input="' + safeId + '" style="flex:1;">' +
          '<button type="button" class="btn btn-xs" data-pin-reply-save="' + safeId + '">回复</button>' +
        '</div>' +
      '</div>';
    }


    function savePinEdit(pinId, nextBody) {
      const cleanBody = String(nextBody || '').trim();
      if (!pinId || !cleanBody) return;
      const pins = currentReviewData().pins || [];
      const pin = pins.find((p) => p.pin_id === pinId);
      if (!pin) return;
      rt.revUi.editingPinId = null;
      vcsUpsertReviewPin({
        pin_id: pin.pin_id,
        x_mm: pin.x_mm,
        y_mm: pin.y_mm,
        body: cleanBody,
        author: pin.author,
        ecn_id: pin.ecn_id,
        refdes: pin.refdes,
        layer: pin.layer,
        status: pin.status || 'open',
      });
    }


    async function handleDeletePin(pinId) {
      if (!pinId) return;
      const wasSelected = rt.revUi.selectedPinId === pinId;
      if (rt.revUi.editingPinId === pinId) rt.revUi.editingPinId = null;
      const resp = await vcsDeleteReviewPin(pinId);
      if (resp && resp.ok) {
        if (wasSelected) {
          rt.revUi.selectedPinId = null;
          const sel = AppStore.selection;
          if (sel && sel.kind === 'pin' && sel.id === pinId) {
            AppStore.clearSelection('review');
          }
        }
        Router.refreshActive();
        rt.scheduleDraw();
      }
    }


    function saveChecklistRename(itemId, nextLabel) {
      const cleanLabel = String(nextLabel || '').trim();
      if (!itemId || !cleanLabel) return;
      const cl = currentReviewData().checklist || [];
      const existing = cl.find((item) => item.item_id === itemId);
      rt.revUi.editingChecklistId = null;
      vcsUpdateReviewChecklist([{
        item_id: itemId,
        label: cleanLabel,
        checked: Boolean(existing && existing.checked),
      }]);
    }


    function handleAddChecklistItem(label) {
      const cleanLabel = String(label || '').trim();
      if (!cleanLabel) return;
      const itemId = 'chk_custom_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6);
      vcsUpdateReviewChecklist([{ item_id: itemId, label: cleanLabel, checked: false }]);
    }


    function bindPinCardEvents(container) {
      if (!container) return;
      container.querySelectorAll('[data-pin-toggle]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const pid = btn.getAttribute('data-pin-toggle');
          const next = btn.getAttribute('data-pin-next') || 'resolved';
          if (pid) vcsSetReviewPinStatus(pid, next);
        });
      });
      container.querySelectorAll('[data-pin-focus]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const pid = btn.getAttribute('data-pin-focus');
          if (pid) rt.selectPinById(pid, true);
        });
      });
      container.querySelectorAll('[data-pin-edit]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const pid = btn.getAttribute('data-pin-edit');
          if (!pid) return;
          rt.revUi.editingPinId = pid;
          Router.refreshActive();
          const inp = /** @type {HTMLInputElement | null} */ (document.querySelector('[data-pin-edit-input="' + pid + '"]'));
          if (inp) { inp.focus(); inp.select(); }
        });
      });
      container.querySelectorAll('[data-pin-edit-save]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const pid = btn.getAttribute('data-pin-edit-save');
          const inp = container.querySelector('[data-pin-edit-input="' + pid + '"]');
          if (pid && inp) savePinEdit(pid, inp.value);
        });
      });
      container.querySelectorAll('[data-pin-edit-cancel]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          rt.revUi.editingPinId = null;
          Router.refreshActive();
        });
      });
      container.querySelectorAll('[data-pin-edit-input]').forEach((inp) => {
        inp.addEventListener('keydown', (ev) => {
          const pid = inp.getAttribute('data-pin-edit-input');
          if (ev.key === 'Enter') {
            ev.preventDefault();
            if (pid) savePinEdit(pid, inp.value);
          } else if (ev.key === 'Escape') {
            ev.preventDefault();
            rt.revUi.editingPinId = null;
            Router.refreshActive();
          }
        });
      });
      container.querySelectorAll('[data-pin-delete]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const pid = btn.getAttribute('data-pin-delete');
          if (pid) handleDeletePin(pid);
        });
      });
      container.querySelectorAll('[data-pin-reply-save]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const pid = btn.getAttribute('data-pin-reply-save');
          const inp = container.querySelector('[data-pin-reply-input="' + pid + '"]');
          const text = inp ? inp.value.trim() : '';
          if (!pid || !text) return;
          if (inp) inp.value = '';
          vcsReplyReviewPin(pid, text);
        });
      });
    }


    function shortRef(ref) {
      if (!ref) return '未选择';
      if (ref === '__WORKDIR__') return '当前设计';
      if (ref === 'HEAD') return '最近保存的快照';
      const s = String(ref);
      if (s.startsWith('refs/heads/')) return s.slice('refs/heads/'.length);
      if (s.startsWith('refs/tags/')) return s.slice('refs/tags/'.length);
      return s.length > 12 && /^[0-9a-f]{12,}$/i.test(s) ? s.slice(0, 8) : s;
    }


    function isDiffCurrent() {
      return Boolean(vcsCurrentDiff());
    }


    function countChangeSummary(diff) {
      let add = 0;
      let rem = 0;
      let mod = 0;
      if (!diff) return { add, rem, mod };
      const bd = diff.bom_diff || {};
      add += (bd.added || []).length;
      rem += (bd.removed || []).length;
      mod += (bd.modified || []).length + (diff.placement_diff || []).length;
      const nd = diff.netlist_diff || {};
      add += (nd.added_nets || []).length;
      rem += (nd.removed_nets || []).length;
      mod += (nd.pin_reassignments || []).length;
      Object.values(diff.layer_diff || {}).forEach((cats) => {
        if (!cats || typeof cats !== 'object') return;
        Object.values(cats).forEach((k) => {
          if (!k || typeof k !== 'object') return;
          add += (k.added || []).length;
          rem += (k.removed || []).length;
          mod += (k.modified || []).length;
        });
      });
      return { add, rem, mod };
    }


    function buildEcnCsv(diff) {
      const items = (diff && diff.ecn_items) || [];
      const lines = ['id,severity,category,refdes,net,layer,title,detail'];
      items.forEach((e) => {
        lines.push([
          e.id, e.severity, e.category, e.refdes || '', e.net || '',
          e.layer || '', e.title || '', e.detail || '',
        ].map(EscapeUtils.escapeCsv).join(','));
      });
      return lines.join('\n') + '\n';
    }


    function exportEcnCsv() {
      const diff = vcsCurrentDiff();
      if (!diff || state.vcs.diffBusy) {
        showBanner('请先运行当前版本的对比，再导出 ECN。', 'warn');
        return;
      }
      const bLbl = formatRefFilenameSegment(state.vcs.diffBaseRef);
      const hLbl = formatRefFilenameSegment(state.vcs.diffHeadRef);
      const fname = 'eprjphys_ecn_' + bLbl + '_vs_' + hLbl + '.csv';
      downloadTextBlob(buildEcnCsv(diff), fname, 'text/csv;charset=utf-8');
      showBanner('ECN 变更表已导出：' + fname, 'ok');
    }

      return {
        readReviewTokens,
        tok,
        parseReviewInnerLayerIndex,
        classifyReviewLayerKind,
        layerColor,
        ensureFiltersState,
        ensureIsolationState,
        ensureRulerState,
        collectLayers,
        syncLayerFilters,
        countLayerDelta,
        layerVisible,
        kindVisible,
        getActiveIsolationTarget,
        matchesIsolation,
        getFilteredEcnItems,
        inferChangeKind,
        categoryZh,
        riskBadge,
        currentReviewData,
        ecnReviewStatus,
        ecnReviewStatusLabel,
        ecnReviewStatusBadge,
        countPinsForEcn,
        renderPinCardHtml,
        savePinEdit,
        handleDeletePin,
        saveChecklistRename,
        handleAddChecklistItem,
        bindPinCardEvents,
        shortRef,
        isDiffCurrent,
        countChangeSummary,
        buildEcnCsv,
        exportEcnCsv,
      };
    }

    return { create };
  })();
