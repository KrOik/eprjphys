  // ===== Review BOM/Netlist Diff & Physics Attribution Helpers =====
  const WsReviewBom = (() => {
    function create(rt) {


    function collectBomNetlistRows(diff) {
      const rows = [];
      const bd = (diff && diff.bom_diff) || {};
      (bd.added || []).forEach((c) => {
        const ref = String(c.refdes || '');
        const value = String(c.value || '');
        const footprint = String(c.footprint || '');
        const lcscPart = String(c.lcsc_part || '');
        const layer = String(c.layer || '');
        const desc = (value || '—') + ' / ' + (footprint || '—') + (lcscPart ? ' / ' + lcscPart : '');
        const delta = layer || '—';
        rows.push({
          domain: 'bom',
          domainLabel: 'BOM',
          kind: 'added',
          ref,
          value,
          footprint,
          lcsc_part: lcscPart,
          layer,
          base_value: '',
          head_value: value,
          dx_mm: '',
          dy_mm: '',
          desc,
          delta,
          searchText: [ref, value, footprint, lcscPart, layer, desc, delta, 'bom', 'added', '新增'].join(' ').toLowerCase(),
        });
      });
      (bd.removed || []).forEach((c) => {
        const ref = String(c.refdes || '');
        const value = String(c.value || '');
        const footprint = String(c.footprint || '');
        const lcscPart = String(c.lcsc_part || '');
        const layer = String(c.layer || '');
        const desc = (value || '—') + ' / ' + (footprint || '—') + (lcscPart ? ' / ' + lcscPart : '');
        const delta = layer || '—';
        rows.push({
          domain: 'bom',
          domainLabel: 'BOM',
          kind: 'removed',
          ref,
          value,
          footprint,
          lcsc_part: lcscPart,
          layer,
          base_value: value,
          head_value: '',
          dx_mm: '',
          dy_mm: '',
          desc,
          delta,
          searchText: [ref, value, footprint, lcscPart, layer, desc, delta, 'bom', 'removed', '删除'].join(' ').toLowerCase(),
        });
      });
      (bd.modified || []).forEach((m) => {
        const ref = String(m.refdes || '');
        const fields = m.fields || {};
        const fieldEntries = Object.entries(fields);
        const headObj = m.head || {};
        const baseObj = m.base || {};
        const value = String(headObj.value ?? (fields.value && fields.value.head) ?? baseObj.value ?? '');
        const footprint = String(headObj.footprint ?? (fields.footprint && fields.footprint.head) ?? baseObj.footprint ?? '');
        const lcscPart = String(headObj.lcsc_part ?? (fields.lcsc_part && fields.lcsc_part.head) ?? baseObj.lcsc_part ?? '');
        const layer = String(headObj.layer ?? baseObj.layer ?? '');
        const baseVal = fields.value
          ? String(fields.value.base ?? '')
          : (fieldEntries.length > 0
              ? fieldEntries.map(([k, v]) => k + ':' + String(v?.base ?? '')).join('; ')
              : String(baseObj.value ?? ''));
        const headVal = fields.value
          ? String(fields.value.head ?? '')
          : (fieldEntries.length > 0
              ? fieldEntries.map(([k, v]) => k + ':' + String(v?.head ?? '')).join('; ')
              : String(headObj.value ?? ''));
        const desc = fieldEntries
          .map(([k, v]) => k + ': ' + v.base + ' → ' + v.head).join('; ');
        const delta = 'BOM 修改';
        rows.push({
          domain: 'bom',
          domainLabel: 'BOM',
          kind: 'modified',
          ref,
          value,
          footprint,
          lcsc_part: lcscPart,
          layer,
          base_value: baseVal,
          head_value: headVal,
          dx_mm: '',
          dy_mm: '',
          desc,
          delta,
          searchText: [ref, value, footprint, lcscPart, layer, baseVal, headVal, desc, delta, 'bom', 'modified', '修改'].join(' ').toLowerCase(),
        });
      });
      ((diff && diff.placement_diff) || []).forEach((mv) => {
        const ref = String(mv.refdes || '');
        const baseLayer = String(mv.base_layer || '');
        const headLayer = String(mv.head_layer || '');
        const layer = headLayer || baseLayer;
        const dx = mv.dx_mm != null ? mv.dx_mm : '';
        const dy = mv.dy_mm != null ? mv.dy_mm : '';
        const desc = mv.side_flipped ? ('翻面 ' + baseLayer + ' → ' + headLayer) : '坐标移动';
        const delta = 'dX=' + mv.dx_mm + ' dY=' + mv.dy_mm + ' mm';
        rows.push({
          domain: 'placement',
          domainLabel: '布局',
          kind: 'modified',
          ref,
          value: '',
          footprint: '',
          lcsc_part: '',
          layer,
          base_value: baseLayer,
          head_value: headLayer,
          dx_mm: dx,
          dy_mm: dy,
          desc,
          delta,
          searchText: [ref, layer, baseLayer, headLayer, desc, delta, 'placement', '布局', 'modified', '修改'].join(' ').toLowerCase(),
        });
      });
      const nd = (diff && diff.netlist_diff) || {};
      (nd.added_nets || []).forEach((n) => {
        const ref = String(n || '');
        rows.push({
          domain: 'netlist',
          domainLabel: '网表',
          kind: 'added',
          ref,
          value: '',
          footprint: '',
          lcsc_part: '',
          layer: '',
          base_value: '',
          head_value: ref,
          dx_mm: '',
          dy_mm: '',
          desc: '新增网络',
          delta: '网表',
          searchText: [ref, '新增网络', '网表', 'netlist', 'added', '新增'].join(' ').toLowerCase(),
        });
      });
      (nd.removed_nets || []).forEach((n) => {
        const ref = String(n || '');
        rows.push({
          domain: 'netlist',
          domainLabel: '网表',
          kind: 'removed',
          ref,
          value: '',
          footprint: '',
          lcsc_part: '',
          layer: '',
          base_value: ref,
          head_value: '',
          dx_mm: '',
          dy_mm: '',
          desc: '删除网络',
          delta: '网表',
          searchText: [ref, '删除网络', '网表', 'netlist', 'removed', '删除'].join(' ').toLowerCase(),
        });
      });
      (nd.pin_reassignments || []).forEach((p) => {
        const ref = String(p.pin_ref || '');
        const baseNet = String(p.base_net || 'NC');
        const headNet = String(p.head_net || 'NC');
        const desc = baseNet + ' → ' + headNet;
        rows.push({
          domain: 'netlist',
          domainLabel: '网表',
          kind: 'modified',
          ref,
          value: '',
          footprint: '',
          lcsc_part: '',
          layer: '',
          base_value: baseNet,
          head_value: headNet,
          dx_mm: '',
          dy_mm: '',
          desc,
          delta: '引脚重连',
          searchText: [ref, baseNet, headNet, desc, '引脚重连', '网表', 'netlist', 'modified', '修改'].join(' ').toLowerCase(),
        });
      });
      return rows;
    }


    function getFilteredBomRows(diff) {
      const allRows = collectBomNetlistRows(diff);
      const q = String(rt.revUi.bomQuery || '').trim().toLowerCase();
      const dom = rt.revUi.bomDomain || 'all';
      const kind = rt.revUi.bomKind || 'all';
      const filtered = allRows.filter((r) => {
        if (dom !== 'all' && r.domain !== dom) return false;
        if (kind !== 'all' && r.kind !== kind) return false;
        if (q && !r.searchText.includes(q)) return false;
        return true;
      });
      if (rt.revUi.bomSortCol) {
        const col = rt.revUi.bomSortCol;
        const dir = rt.revUi.bomSortDir === 'desc' ? -1 : 1;
        const kindRank = { added: 0, removed: 1, modified: 2 };
        filtered.sort((a, b) => {
          if (col === 'kind') {
            const ka = kindRank[a.kind] ?? 9;
            const kb = kindRank[b.kind] ?? 9;
            if (ka !== kb) return (ka - kb) * dir;
          }
          const va = String(a[col] || '');
          const vb = String(b[col] || '');
          const cmp = va.localeCompare(vb, undefined, { numeric: true, sensitivity: 'base' });
          if (cmp !== 0) return cmp * dir;
          return String(a.ref || '').localeCompare(String(b.ref || ''), undefined, { numeric: true, sensitivity: 'base' }) * dir;
        });
      }
      return { allRows, filtered };
    }


    function buildBomNetlistCsv(diff, opts) {
      const rows = opts && opts.all ? collectBomNetlistRows(diff) : getFilteredBomRows(diff).filtered;
      const escCsv = (v) => {
        const s = String(v == null ? '' : v);
        return /[",\r\n]/.test(s) ? ('"' + s.replace(/"/g, '""') + '"') : s;
      };
      const lines = ['domain,change_type,ref,value,footprint,lcsc_part,layer,base_value,head_value,dx_mm,dy_mm,detail'];
      rows.forEach((r) => {
        lines.push([
          r.domain, r.kind, r.ref, r.value, r.footprint, r.lcsc_part,
          r.layer, r.base_value, r.head_value, r.dx_mm, r.dy_mm, r.desc,
        ].map(escCsv).join(','));
      });
      return lines.join('\n') + '\n';
    }


    function exportBomNetlistCsv(opts) {
      const diff = vcsCurrentDiff();
      if (!diff || state.vcs.diffBusy) {
        showBanner('请先运行当前版本的对比，再导出 BOM 与网表变更。', 'warn');
        return;
      }
      const sanitizeRef = (ref) => String(ref || '')
        .replace(/^refs\/(heads|tags)\//, '')
        .slice(0, 24)
        .replace(/[^a-zA-Z0-9._-]/g, '_');
      const bLbl = sanitizeRef(state.vcs.diffBaseRef);
      const hLbl = sanitizeRef(state.vcs.diffHeadRef);
      const suffix = opts && opts.all ? '_all' : '';
      const fname = 'eprjphys_bom_' + bLbl + '_vs_' + hLbl + suffix + '.csv';
      downloadTextBlob(buildBomNetlistCsv(diff, opts), fname, 'text/csv;charset=utf-8');
      showBanner('BOM 与网表变更表已导出：' + fname, 'ok');
    }


    function inferPhysicsTab(metric) {
      const m = String(metric || '').toLowerCase();
      if (m.includes('via')) return 'vias';
      if (m.includes('return') || m.includes('split')) return 'splits';
      if (m.includes('impedance')) return 'impedance';
      return 'overview';
    }


    function navigateToPhysicsAttribution(attr) {
      if (!attr) return;
      const targetNet = attr.target && attr.target !== 'board' ? String(attr.target) : undefined;
      const tab = inferPhysicsTab(attr.metric);
      Router.navigate('physics', { net: targetNet, tab });
    }


    function buildAttrProvenance(attr, ctx) {
      const dp = vcsCurrentDiff()?.provenance || {};
      const cond = dp.conditions || (ctx && ctx.conditions) || {};
      const scope = attr && attr.target && attr.target !== 'board' ? 'net' : 'board';
      return {
        scope,
        net: scope === 'net' ? String(attr.target) : null,
        revision: {
          kind: state.vcs.diffHeadRef === '__WORKDIR__' ? 'working' : 'commit',
          sha: state.vcs.diffHeadRef === '__WORKDIR__'
            ? (ctx && ctx.revision && ctx.revision.sha)
            : state.vcs.diffHeadRef,
          dirty: state.vcs.diffHeadRef === '__WORKDIR__' ? Boolean(ctx && ctx.revision && ctx.revision.dirty) : false,
        },
        conditions: cond,
        source: dp.source || 'solved',
        computed_at: dp.computed_at || null,
      };
    }


    function renderAttrMetricAtom(attr, ctx, opts) {
      const o = opts || {};
      const rawKey = String(attr.metric || '');
      const catalogKey = rt.ATTR_METRIC_MAP[rawKey] || rawKey;
      const spec = AppStore.getMetricSpec(catalogKey);
      let unit = spec ? spec.unit : (attr.unit && attr.unit !== 'count' ? String(attr.unit) : '');
      if (unit === 'C') unit = '°C';
      const digits = spec && spec.digits != null ? spec.digits : 2;
      const baseNum = edsNum(attr.base_value);
      const headNum = edsNum(attr.head_value);
      const subtext = (baseNum != null && headNum != null)
        ? ('A ' + baseNum.toFixed(digits) + (unit ? ' ' + unit : '') + ' → B ' + headNum.toFixed(digits) + (unit ? ' ' + unit : ''))
        : '';
      const atomHtml = EDS.MetricAtom({
        metricKey: catalogKey,
        label: spec ? spec.label_zh : rawKey,
        value: headNum,
        baseline: baseNum,
        unit,
        digits,
        kind: spec ? spec.kind : 'absolute',
        subtext,
        compact: Boolean(o.compact),
        provenance: buildAttrProvenance(attr, ctx),
      });
      const causes = Array.isArray(attr.suspected_causes) ? attr.suspected_causes.slice(0, 4) : [];
      const causeHtml = causes.map((c) =>
        '<button type="button" class="ws-rev-cause-btn" data-cause-ecn="' + escapeHtml(c.ecn_id) + '">' +
        escapeHtml(c.ecn_id) + '</button>'
      ).join('');
      const openBtnHtml =
        '<button type="button" class="btn btn-xs ws-rev-open-phy" data-open-physics="' + escapeHtml(String(o.attrIndex != null ? o.attrIndex : 0)) + '">' +
          '打开物理热图 →' +
        '</button>';
      const inlineItems = causeHtml + openBtnHtml;
      const chipsIdx = atomHtml.lastIndexOf('<div class="eds-ma-chips">');
      let cardInnerHtml;
      if (chipsIdx !== -1 && atomHtml.endsWith('</div></div>')) {
        cardInnerHtml = atomHtml.slice(0, -12) + inlineItems + '</div></div>';
      } else if (atomHtml.endsWith('</div>')) {
        cardInnerHtml = atomHtml.slice(0, -6) + '<div class="eds-ma-chips">' + inlineItems + '</div></div>';
      } else {
        cardInnerHtml = atomHtml + '<div class="eds-ma-chips">' + inlineItems + '</div>';
      }
      const idxAttr = o.attrIndex != null ? ' data-attr-idx="' + o.attrIndex + '"' : '';
      return '<div class="ws-rev-attr-card"' + idxAttr + '>' + cardInnerHtml + '</div>';
    }

      return {
        collectBomNetlistRows,
        getFilteredBomRows,
        buildBomNetlistCsv,
        exportBomNetlistCsv,
        inferPhysicsTab,
        navigateToPhysicsAttribution,
        buildAttrProvenance,
        renderAttrMetricAtom,
      };
    }

    return { create };
  })();
