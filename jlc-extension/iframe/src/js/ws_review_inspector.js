  // ===== Review Selected Change Inspector Renderer & Binder =====
  const WsReviewInspector = (() => {
    function create(rt) {
      const diffFingerprintIds = new WeakMap();
      let nextDiffFingerprintId = 1;

      function getDiffFingerprintId(diff) {
        if (!diff || typeof diff !== 'object') return 0;
        let id = diffFingerprintIds.get(diff);
        if (!id) {
          id = nextDiffFingerprintId++;
          diffFingerprintIds.set(diff, id);
        }
        return id;
      }

      function safeJsonFingerprint(val) {
        try {
          return JSON.stringify(val);
        } catch (_e) {
          return '';
        }
      }


    // ===== Inspector Renderer =====
    function renderBeforeAfterHtml(ecn, diff) {
      const rows = [];
      const bv = ecn.base_value;
      const hv = ecn.head_value;
      const fmtVal = (v) => (v == null ? '—' : (typeof v === 'object' ? JSON.stringify(v) : String(v)));
      if (bv && typeof bv === 'object' && hv && typeof hv === 'object') {
        const keys = Array.from(new Set(Object.keys(bv).concat(Object.keys(hv)))).sort();
        keys.forEach((k) => rows.push([k, fmtVal(bv[k]), fmtVal(hv[k])]));
      } else if (bv != null || hv != null) {
        rows.push(['值', fmtVal(bv), fmtVal(hv)]);
      }
      if (ecn.refdes && diff && Array.isArray(diff.placement_diff)) {
        const mv = diff.placement_diff.find((p) => p.refdes === ecn.refdes);
        if (mv) {
          rows.push(['位移', '0', 'dX=' + mv.dx_mm + ' dY=' + mv.dy_mm + ' mm']);
          if (mv.drot_deg) rows.push(['旋转', '0°', mv.drot_deg + '°']);
        }
      }
      if (rows.length === 0) {
        return '<div class="ws-rev-ins-desc">' + escapeHtml(ecn.detail || '无字段级前后对照值。') + '</div>';
      }
      return '<table class="ws-rev-ab-table">' +
        '<thead><tr><th>属性</th><th>' + EDS.RoleBadge('A', 'A 基线') + '</th><th>' + EDS.RoleBadge('B', 'B 当前') + '</th></tr></thead>' +
        '<tbody>' +
        rows.map((r) => '<tr><td>' + escapeHtml(r[0]) + '</td><td>' + escapeHtml(r[1]) + '</td><td>' + escapeHtml(r[2]) + '</td></tr>').join('') +
        '</tbody></table>';
    }


    function computeReviewInspectorMeta(sel, ctx) {
      const diff = vcsCurrentDiff();
      if (!diff) {
        return { key: 'no-diff', fingerprint: 'no-diff', diff: null, pins: [], activePin: null, activePinIdx: -1, ecn: null, allAttrs: [], shownIndices: [], linkedIndices: [], linkedPins: [], curEcnSt: 'pending' };
      }
      const bm = diff.base_meta || {};
      const hm = diff.head_meta || {};
      const diffSig = getDiffFingerprintId(diff) + '|' + String(diff.schema_version || '') + '|' + String(bm.canonical_sha256 || '') + '|' + String(hm.canonical_sha256 || '');
      const pins = rt.currentReviewData().pins || [];
      const activePinId = (sel && sel.kind === 'pin') ? sel.id : rt.revUi.selectedPinId;
      if (activePinId) {
        const pinIdx = pins.findIndex((p) => p.pin_id === activePinId);
        if (pinIdx !== -1) {
          const pin = pins[pinIdx];
          const key = 'pin:' + String(pin.pin_id);
          const isEditingPin = rt.revUi.editingPinId === pin.pin_id;
          const fingerprint = key + '|' + diffSig + '|' + pinIdx + '|' + (isEditingPin ? 'edit' : 'view') + '|' + safeJsonFingerprint(pin);
          return { key, fingerprint, diff, pins, activePin: pin, activePinIdx: pinIdx, ecn: null, allAttrs: [], shownIndices: [], linkedIndices: [], linkedPins: [], curEcnSt: 'pending' };
        }
      }
      const allAttrs = Array.isArray(diff.physics_attribution) ? diff.physics_attribution : [];
      const ecn = (sel && sel.item && sel.kind === 'ecn')
        ? sel.item
        : ((diff.ecn_items || []).find((e) => e.id === rt.revUi.selectedEcnId) || null);
      const attrCtxFp = String(state.vcs.diffHeadRef || '') + '|'
        + (state.vcs.diffHeadRef === '__WORKDIR__'
          ? (String((ctx && ctx.revision && ctx.revision.sha) || '') + '|' + String(Boolean(ctx && ctx.revision && ctx.revision.dirty)))
          : '')
        + '|' + safeJsonFingerprint(diff.provenance || null)
        + '|' + (diff.provenance && diff.provenance.conditions ? '' : safeJsonFingerprint((ctx && ctx.conditions) || null));

      if (!ecn) {
        const key = 'empty';
        const fingerprint = key + '|' + diffSig + '|' + safeJsonFingerprint(allAttrs.slice(0, 4)) + '|' + (allAttrs.length > 0 ? attrCtxFp : '');
        return { key, fingerprint, diff, pins, activePin: null, activePinIdx: -1, ecn: null, allAttrs, shownIndices: [], linkedIndices: [], linkedPins: [], curEcnSt: 'pending' };
      }

      const linkedIndices = [];
      allAttrs.forEach((a, idx) => {
        const hitCause = (a.suspected_causes || []).some((c) => c.ecn_id === ecn.id);
        const hitNet = ecn.net && a.target === ecn.net;
        if (hitCause || hitNet) linkedIndices.push(idx);
      });
      const shownIndices = linkedIndices.length > 0
        ? linkedIndices
        : allAttrs.slice(0, 2).map((_a, idx) => idx);
      const curEcnSt = rt.ecnReviewStatus(ecn.id);
      const linkedPins = pins
        .map((p, i) => ({ pin: p, idx: i + 1 }))
        .filter((x) => (x.pin.ecn_id && x.pin.ecn_id === ecn.id) || (ecn.refdes && x.pin.refdes === ecn.refdes));
      const placementEntry = (ecn.refdes && Array.isArray(diff.placement_diff))
        ? (diff.placement_diff.find((p) => p.refdes === ecn.refdes) || null)
        : null;
      const shownAttrs = shownIndices.map((idx) => ({ idx, attr: allAttrs[idx] }));
      const editingLinkedPin = linkedPins.some((x) => x.pin.pin_id === rt.revUi.editingPinId) ? String(rt.revUi.editingPinId) : '';
      const key = 'ecn:' + String(ecn.id);
      const fingerprint = key + '|' + diffSig + '|' + curEcnSt + '|'
        + safeJsonFingerprint(ecn) + '|'
        + safeJsonFingerprint(placementEntry) + '|'
        + editingLinkedPin + '|'
        + safeJsonFingerprint(linkedPins) + '|'
        + safeJsonFingerprint(shownAttrs) + '|'
        + (shownIndices.length > 0 ? attrCtxFp : '');
      return { key, fingerprint, diff, pins, activePin: null, activePinIdx: -1, ecn, allAttrs, shownIndices, linkedIndices, linkedPins, curEcnSt };
    }


    function renderReviewInspector(sel, ctx) {
      const clearStaleNonEcnHeader = () => {
        if (sel && sel.ws === 'review' && sel.kind !== 'ecn' && sel.kind !== 'pin') {
          if (AppStore.selection === sel) AppStore.selection = null;
          const titleEl = $('edsInspectorTitle');
          if (titleEl) titleEl.textContent = '检查器';
        }
      };
      const insMeta = computeReviewInspectorMeta(sel, ctx);
      if (!insMeta.diff || (!insMeta.activePin && !insMeta.ecn)) {
        clearStaleNonEcnHeader();
      }
      const body = (typeof $ === 'function' ? $('edsInspectorBody') : null)
        || (typeof document !== 'undefined' && typeof document.getElementById === 'function' ? document.getElementById('edsInspectorBody') : null);
      const firstChild = /** @type {HTMLElement | null} */ (body?.firstElementChild || null);
      if (firstChild && firstChild.dataset && firstChild.dataset.revInspectorKey === insMeta.key && rt.revUi.inspectorFingerprint === insMeta.fingerprint) {
        return { __edsKeepInspector: true };
      }
      rt.revUi.inspectorFingerprint = insMeta.fingerprint;

      const diff = insMeta.diff;
      if (!diff) {
        return EDS.EmptyState({
          title: '未运行设计对比',
          description: '选择基准版本和对比版本并点击「运行对比」后，在此检查选中变更的前后值与物理归因。',
        });
      }
      if (insMeta.activePin) {
        return EDS.InspectorSection('空间图钉批注 #' + (insMeta.activePinIdx + 1), rt.renderPinCardHtml(insMeta.activePin, insMeta.activePinIdx + 1));
      }
      const allAttrs = insMeta.allAttrs;
      const ecn = insMeta.ecn;

      if (!ecn) {
        const overview = allAttrs.length > 0
          ? EDS.InspectorSection('物理归因概览', allAttrs.slice(0, 4).map((a, idx) =>
              rt.renderAttrMetricAtom(a, ctx, { compact: false, attrIndex: idx })
            ).join(''))
          : '';
        return overview + EDS.EmptyState({
          title: '选择一个变更对象',
          description: '点击画布上的变更几何或下方 ECN 列表中的任意一行以查看详情。',
        });
      }

      const kind = rt.inferChangeKind(ecn);
      const bbTxt = Array.isArray(ecn.bbox_mm) && ecn.bbox_mm.length === 4
        ? '[' + ecn.bbox_mm.map((v) => Number(v).toFixed(2)).join(', ') + '] mm'
        : '—';
      const headHtml =
        '<div class="ws-rev-ins-head">' +
          EDS.ChangeChip(kind) +
          rt.riskBadge(ecn.severity) +
        '</div>' +
        '<div class="ws-rev-ins-title">' + escapeHtml(ecn.title) + '</div>' +
        '<div class="ws-rev-ins-desc">' + escapeHtml(ecn.detail) + '</div>' +
        '<dl class="eds-ins-kv">' +
          '<dt>编号</dt><dd class="mono">' + escapeHtml(ecn.id) + '</dd>' +
          '<dt>类别</dt><dd>' + escapeHtml(rt.categoryZh(ecn.category)) + '</dd>' +
          (ecn.sheet_name ? '<dt>图页</dt><dd class="mono">' + escapeHtml(ecn.sheet_name) + '</dd>' : '') +
          (ecn.refdes ? '<dt>位号</dt><dd class="mono">' + escapeHtml(ecn.refdes) + '</dd>' : '') +
          (ecn.net ? '<dt>网络</dt><dd class="mono">' + escapeHtml(ecn.net) + '</dd>' : '') +
          (ecn.layer ? '<dt>铜层</dt><dd>' + escapeHtml(formatLayerDisplay(ecn.layer)) + '</dd>' : '') +
          '<dt>坐标框</dt><dd class="mono">' + escapeHtml(bbTxt) + '</dd>' +
        '</dl>' +
        ((ecn.bbox_mm || ecn.net || ecn.refdes)
          ? '<div class="eds-ins-actions">' +
              (ecn.bbox_mm ? '<button type="button" class="btn btn-xs" id="btnInsRevFocus">定位画布</button>' : '') +
              ((ecn.net || ecn.refdes) ? '<button type="button" class="btn btn-xs" id="btnInsRevIsolate">隔离此对象</button>' : '') +
            '</div>'
          : '');

      const linkedIndices = insMeta.linkedIndices;
      const shownIndices = insMeta.shownIndices;
      const physTitle = linkedIndices.length > 0 ? '关联物理归因' : '整板物理影响';
      const physBody = shownIndices.length > 0
        ? shownIndices.map((idx) => rt.renderAttrMetricAtom(allAttrs[idx], ctx, { compact: false, attrIndex: idx })).join('')
        : '<div class="ws-rev-ins-desc">本次对比未附带物理求解归因。</div>';

      const bm = diff.base_meta || {};
      const hm = diff.head_meta || {};
      const techHtml = EDS.TechDetails('技术详情', [
        { label: 'schema', value: diff.schema_version || '' },
        { label: 'base_canonical_hash', value: bm.canonical_sha256 || '' },
        { label: 'head_canonical_hash', value: hm.canonical_sha256 || '' },
        { label: 'raw_bbox_mm', value: ecn.bbox_mm ? JSON.stringify(ecn.bbox_mm) : '' },
      ]);

      const curEcnSt = insMeta.curEcnSt;
      const linkedPins = insMeta.linkedPins;
      const reviewSectionHtml =
        '<div class="ws-rev-inline-row" style="margin-bottom:6px;">' +
          rt.ecnReviewStatusBadge(curEcnSt) +
          '<button type="button" class="btn btn-xs' + (curEcnSt === 'pending' ? ' active' : '') + '" data-ins-ecn-st="pending">待审</button>' +
          '<button type="button" class="btn btn-xs' + (curEcnSt === 'approved' ? ' active' : '') + '" data-ins-ecn-st="approved">通过</button>' +
          '<button type="button" class="btn btn-xs' + (curEcnSt === 'needs_fix' ? ' active' : '') + '" data-ins-ecn-st="needs_fix">需修改</button>' +
        '</div>' +
        linkedPins.map((x) => rt.renderPinCardHtml(x.pin, x.idx)).join('') +
        '<div class="ws-rev-inline-row" style="margin-top:6px;">' +
          '<input type="text" id="wsRevInsCommentInput" class="ws-rev-input" placeholder="为此变更添加批注…" style="flex:1;">' +
          '<button type="button" id="wsRevInsCommentSave" class="btn btn-xs btn-primary">添加批注</button>' +
        '</div>';

      return EDS.InspectorSection('变更概要', headHtml) +
        EDS.InspectorSection('审查状态与批注', reviewSectionHtml) +
        EDS.InspectorSection('变更前后对比', renderBeforeAfterHtml(ecn, diff)) +
        EDS.InspectorSection(physTitle, physBody) +
        techHtml;
    }


    function bindReviewInspector(body, sel, ctx) {
      const insMeta = computeReviewInspectorMeta(sel, ctx);
      if (body && body.firstElementChild) {
        const el = /** @type {HTMLElement} */ (body.firstElementChild);
        el.dataset.revInspectorKey = insMeta.key;
      }
      rt.revUi.inspectorFingerprint = insMeta.fingerprint;
      const diff = insMeta.diff;
      const attrs = (diff && diff.physics_attribution) || [];
      const ecn = insMeta.ecn;
      const btnFocus = body.querySelector('#btnInsRevFocus');
      if (btnFocus && ecn && ecn.bbox_mm) {
        btnFocus.addEventListener('click', () => {
          rt.focusBbox(ecn.bbox_mm);
          rt.scheduleDraw();
        });
      }
      rt.bindPinCardEvents(body);
      if (ecn) {
        body.querySelectorAll('[data-ins-ecn-st]').forEach((btn) => {
          btn.addEventListener('click', () => {
            const st = btn.getAttribute('data-ins-ecn-st');
            if (st) vcsSetEcnReviewStatus(ecn.id, st);
          });
        });
        const cmtSave = body.querySelector('#wsRevInsCommentSave');
        const cmtInp = body.querySelector('#wsRevInsCommentInput');
        if (cmtSave && cmtInp) {
          cmtSave.addEventListener('click', () => {
            const text = cmtInp.value.trim();
            if (!text) return;
            const bb = ecn.bbox_mm;
            const cx = (Array.isArray(bb) && bb.length === 4) ? 0.5 * (bb[0] + bb[2]) : 0;
            const cy = (Array.isArray(bb) && bb.length === 4) ? 0.5 * (bb[1] + bb[3]) : 0;
            cmtInp.value = '';
            vcsUpsertReviewPin({
              x_mm: cx,
              y_mm: cy,
              body: text,
              ecn_id: ecn.id,
              refdes: ecn.refdes || null,
              layer: ecn.layer || null,
            });
          });
        }
      }
      const btnIso = body.querySelector('#btnInsRevIsolate');
      if (btnIso && sel && sel.item) {
        btnIso.addEventListener('click', () => {
          const iso = rt.ensureIsolationState();
          iso.active = true;
          iso.source = 'ecn';
          rt.updateIsolationUi();
          rt.invalidateOffscreenCaches(false);
          rt.scheduleDraw();
        });
      }
      body.querySelectorAll('[data-open-physics]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const idx = Number(btn.getAttribute('data-open-physics'));
          if (attrs[idx]) rt.navigateToPhysicsAttribution(attrs[idx]);
        });
      });
      body.querySelectorAll('[data-cause-ecn]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          rt.selectEcnById(btn.getAttribute('data-cause-ecn'), true);
        });
      });
    }

      return {
        renderBeforeAfterHtml,
        renderReviewInspector,
        bindReviewInspector,
      };
    }

    return { create };
  })();
