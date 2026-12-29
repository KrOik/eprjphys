  // ===== Design Review Workspace (ws_review) — EDS v1 =====
  // Owns 2D PCB Diff canvas (Overlay/Swipe/Blink), ECN/BOM/Netlist drawer,
  // Physics Attribution MetricAtoms, Selected Change Inspector, and cross-workspace deep links.
  (() => {
    const revUi = {
      panel: null,
      activeTab: 'ecn', // 'ecn' | 'physics' | 'bom'
      drawerCollapsed: false,
      filtersCollapsed: false,
      drawerSplitter: null,
      showLabels: true,
      ecnQuery: '',
      lastHandledOpts: null,
      pendingDeepDiff: false,
      pendingSelect: null,
      preset: null,
      project: null,
      dragging: false,
      dragMoved: false,
      swipeDragging: false,
      dragStart: { x: 0, y: 0, ox: 0, oy: 0 },
      rafId: null,
      blinkTimerId: null,
      tokens: null,
      selectedEcnId: null,
    };

    const ATTR_METRIC_MAP = {
      ir_drop_mv: 'max_drop_mv',
      overloaded_vias: 'overloaded_vias_count',
    };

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
      if (!revUi.tokens) revUi.tokens = readReviewTokens();
      return revUi.tokens;
    }

    function layerColor(name) {
      const t = tok();
      const low = String(name || '').toLowerCase();
      if (low.includes('top') && low.includes('silk')) return t.layerSilkTop;
      if (low.includes('bot') && low.includes('silk')) return t.layerSilkBottom;
      if (low.includes('top') || low === 'f.cu' || low === 'l1') return t.layerTop;
      if (low.includes('bot') || low === 'b.cu') return t.layerBottom;
      if (low.includes('multi')) return t.layerMulti;
      if (low.includes('out')) return t.layerOutline;
      if (/in2|inner2|l3/.test(low)) return '#c084fc';
      if (/in3|inner3|l4/.test(low)) return '#38bdf8';
      if (/in4|inner4|l5/.test(low)) return '#fb923c';
      return t.layerInner;
    }

    function ensureFiltersState() {
      const f = state.vcs.filters;
      if (!f || typeof f !== 'object' || !f.layers || !f.kinds) {
        state.vcs.filters = {
          layers: {},
          kinds: {
            traces: true,
            pours: true,
            vias: true,
            pads: true,
            components: true,
            outline: true,
          },
        };
      }
      return state.vcs.filters;
    }

    function ensureIsolationState() {
      if (!state.vcs.diffIsolation || typeof state.vcs.diffIsolation !== 'object') {
        state.vcs.diffIsolation = { active: false, source: 'none' };
      }
      return state.vcs.diffIsolation;
    }

    function ensureRulerState() {
      if (!state.vcs.diffRuler || typeof state.vcs.diffRuler !== 'object') {
        state.vcs.diffRuler = { active: false, p1: null, p2: null, snapPoint: null };
      }
      return state.vcs.diffRuler;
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
        const raw = revUi.ecnQuery.trim();
        if (!raw) return null;
        return { mode: 'query', query: raw.toLowerCase(), label: raw };
      }
      if (iso.source === 'ecn') {
        const items = (diff && diff.ecn_items) || [];
        const ecn = items.find((e) => e.id === revUi.selectedEcnId) || null;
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
      const q = revUi.ecnQuery.trim().toLowerCase();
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

    function shortRef(ref) {
      if (!ref) return '未选择';
      if (ref === '__WORKDIR__') return '当前设计';
      if (ref === 'HEAD') return '最近保存的快照';
      return String(ref).length > 12 ? String(ref).slice(0, 8) : String(ref);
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
      const escCsv = (v) => {
        const s = String(v == null ? '' : v);
        return /[",\r\n]/.test(s) ? ('"' + s.replace(/"/g, '""') + '"') : s;
      };
      const lines = ['id,severity,category,refdes,net,layer,title,detail'];
      items.forEach((e) => {
        lines.push([
          e.id, e.severity, e.category, e.refdes || '', e.net || '',
          e.layer || '', e.title || '', e.detail || '',
        ].map(escCsv).join(','));
      });
      return lines.join('\n') + '\n';
    }

    function exportEcnCsv() {
      const diff = vcsCurrentDiff();
      if (!diff || state.vcs.diffBusy) {
        showBanner('请先运行当前版本的对比，再导出 ECN。', 'warn');
        return;
      }
      const bLbl = String(state.vcs.diffBaseRef).slice(0, 12).replace(/[^a-zA-Z0-9._-]/g, '_');
      const hLbl = String(state.vcs.diffHeadRef).slice(0, 12).replace(/[^a-zA-Z0-9._-]/g, '_');
      const fname = 'eprjphys_ecn_' + bLbl + '_vs_' + hLbl + '.csv';
      downloadTextBlob(buildEcnCsv(diff), fname, 'text/csv;charset=utf-8');
      showBanner('ECN 变更表已导出：' + fname, 'ok');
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
      const catalogKey = ATTR_METRIC_MAP[rawKey] || rawKey;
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

    // ===== Canvas Camera & Rendering =====
    function getCanvasEl() {
      if (!revUi.panel) return null;
      if ((state.vcs.diffMode || 'overlay') === 'side-by-side') {
        const cvA = revUi.panel.querySelector('#wsRevCanvasA');
        if (cvA) return cvA;
      }
      return revUi.panel.querySelector('#wsRevCanvas');
    }

    function getDualCanvasEls() {
      if (!revUi.panel) return [null, null];
      return [
        revUi.panel.querySelector('#wsRevCanvasA'),
        revUi.panel.querySelector('#wsRevCanvasB'),
      ];
    }

    function fitBbox(bbox, animate) {
      const cv = getCanvasEl();
      if (!cv || !bbox || bbox.length !== 4) return;
      const rect = cv.getBoundingClientRect();
      const w = Math.max(rect.width, 160);
      const h = Math.max(rect.height, 140);
      const bw = Math.max(bbox[2] - bbox[0], 1.5);
      const bh = Math.max(bbox[3] - bbox[1], 1.5);
      const pad = 0.14;
      const scale = Math.max(0.5, Math.min((w * (1 - 2 * pad)) / bw, (h * (1 - 2 * pad)) / bh, 180));
      const cx = 0.5 * (bbox[0] + bbox[2]);
      const cy = 0.5 * (bbox[1] + bbox[3]);
      const next = { scale, ox: w * 0.5 - cx * scale, oy: h * 0.5 - cy * scale };
      if (animate) {
        state.vcs.diffTargetCam = next;
      } else {
        state.vcs.diffCam = next;
        state.vcs.diffTargetCam = null;
      }
    }

    function focusBbox(bbox) {
      if (!bbox || bbox.length !== 4) return;
      const pad = Math.max(2.0, 0.4 * Math.max(bbox[2] - bbox[0], bbox[3] - bbox[1]));
      fitBbox([bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad], true);
      state.vcs.diffFocusBox = bbox;
    }

    function worldToScreen(wx, wy, h) {
      const c = state.vcs.diffCam;
      return [wx * c.scale + c.ox, h - (wy * c.scale + c.oy)];
    }

    function screenToWorld(sx, sy, h) {
      const c = state.vcs.diffCam;
      return [(sx - c.ox) / c.scale, ((h - sy) - c.oy) / c.scale];
    }

    function drawGrid(ctx, w, h) {
      const t = tok();
      const c = state.vcs.diffCam;
      let step = 1;
      if (c.scale < 2.5) step = 10;
      else if (c.scale < 7) step = 5;
      else if (c.scale > 28) step = 0.5;
      const [wx0, wy1] = screenToWorld(0, 0, h);
      const [wx1, wy0] = screenToWorld(w, h, h);
      const startX = Math.floor(wx0 / step) * step;
      const startY = Math.floor(wy0 / step) * step;
      ctx.lineWidth = 1;
      for (let x = startX; x <= wx1; x += step) {
        const [sx] = worldToScreen(x, 0, h);
        const major = Math.abs(Math.round(x / (step * 5)) * step * 5 - x) < 1e-4;
        ctx.strokeStyle = major ? t.pcbFrame : t.pcbGrid;
        ctx.globalAlpha = major ? 0.35 : 0.7;
        ctx.beginPath(); ctx.moveTo(sx, 0); ctx.lineTo(sx, h); ctx.stroke();
      }
      for (let y = startY; y <= wy1; y += step) {
        const [, sy] = worldToScreen(0, y, h);
        const major = Math.abs(Math.round(y / (step * 5)) * step * 5 - y) < 1e-4;
        ctx.strokeStyle = major ? t.pcbFrame : t.pcbGrid;
        ctx.globalAlpha = major ? 0.35 : 0.7;
        ctx.beginPath(); ctx.moveTo(0, sy); ctx.lineTo(w, sy); ctx.stroke();
      }
      ctx.globalAlpha = 1;
    }

    function drawPoly(ctx, pts, h, stroke, fillAlpha, lineW, dash) {
      if (!pts || pts.length < 2) return;
      ctx.save();
      if (dash) ctx.setLineDash(dash);
      ctx.beginPath();
      pts.forEach((p, idx) => {
        const [sx, sy] = worldToScreen(p[0], p[1], h);
        if (idx === 0) ctx.moveTo(sx, sy);
        else ctx.lineTo(sx, sy);
      });
      ctx.closePath();
      if (fillAlpha > 0 && stroke) {
        ctx.save();
        ctx.globalAlpha = fillAlpha;
        ctx.fillStyle = stroke;
        ctx.fill();
        ctx.restore();
      }
      if (stroke) {
        ctx.strokeStyle = stroke;
        ctx.lineWidth = lineW || 1.5;
        ctx.stroke();
      }
      ctx.restore();
    }

    function drawTrace(ctx, tr, h, color, alpha, dash, outlineMode) {
      const pts = tr.points || [];
      if (pts.length < 2) return;
      const lw = Math.max(1.5, (tr.width_mm || 0.2) * state.vcs.diffCam.scale);
      ctx.save();
      ctx.globalAlpha = alpha;
      ctx.strokeStyle = color;
      ctx.lineJoin = 'round';
      ctx.beginPath();
      pts.forEach((p, idx) => {
        const [sx, sy] = worldToScreen(p[0], p[1], h);
        if (idx === 0) ctx.moveTo(sx, sy);
        else ctx.lineTo(sx, sy);
      });
      if (outlineMode && lw > 5.0) {
        ctx.lineCap = dash ? 'butt' : 'round';
        ctx.lineWidth = lw;
        if (dash) ctx.setLineDash([Math.max(6, Math.round(lw * 0.55)), Math.max(4, Math.round(lw * 0.35))]);
        ctx.globalAlpha = alpha * (dash ? 0.24 : 0.16);
        ctx.stroke();
        ctx.globalAlpha = alpha;
        ctx.lineWidth = 1.8;
        if (dash) ctx.setLineDash([6, 4]);
        ctx.stroke();
      } else if (dash) {
        ctx.lineCap = 'butt';
        ctx.setLineDash([Math.max(5, Math.round(lw * 0.9)), Math.max(4, Math.round(lw * 0.6))]);
        ctx.lineWidth = lw;
        ctx.stroke();
      } else {
        ctx.lineCap = 'round';
        ctx.lineWidth = lw;
        ctx.stroke();
      }
      ctx.restore();
    }

    function drawVia(ctx, via, h, color, alpha, outlineOnly, dash) {
      const t = tok();
      const [sx, sy] = worldToScreen(via.x_mm, via.y_mm, h);
      const rO = Math.max(2.8, (via.outer_mm || 0.6) * 0.5 * state.vcs.diffCam.scale);
      const rD = Math.max(1.1, (via.drill_mm || 0.3) * 0.5 * state.vcs.diffCam.scale);
      ctx.save();
      ctx.globalAlpha = alpha;
      if (dash) ctx.setLineDash(dash);
      if (outlineOnly) {
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.7;
        ctx.beginPath(); ctx.arc(sx, sy, rO, 0, Math.PI * 2); ctx.stroke();
        ctx.setLineDash([]);
        ctx.strokeStyle = t.pcbText;
        ctx.lineWidth = 1.0;
        ctx.beginPath(); ctx.arc(sx, sy, rD, 0, Math.PI * 2); ctx.stroke();
      } else {
        ctx.fillStyle = color;
        ctx.beginPath(); ctx.arc(sx, sy, rO, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = t.pcbBg;
        ctx.beginPath(); ctx.arc(sx, sy, rD, 0, Math.PI * 2); ctx.fill();
      }
      ctx.restore();
    }

    function drawPad(ctx, pad, h, color, alpha, outlineOnly, dash) {
      const [sx, sy] = worldToScreen(pad.x_mm, pad.y_mm, h);
      const pw = Math.max(2.6, (pad.w_mm || 0.5) * state.vcs.diffCam.scale);
      const ph = Math.max(2.6, (pad.h_mm || 0.5) * state.vcs.diffCam.scale);
      ctx.save();
      ctx.globalAlpha = alpha;
      if (dash) ctx.setLineDash(dash);
      if (outlineOnly) {
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.5;
        ctx.strokeRect(sx - pw * 0.5, sy - ph * 0.5, pw, ph);
      } else {
        ctx.fillStyle = color;
        ctx.fillRect(sx - pw * 0.5, sy - ph * 0.5, pw, ph);
      }
      ctx.restore();
    }

    function drawComp(ctx, comp, h, color, alpha, dash) {
      const bb = comp.bbox_mm;
      if (!bb || bb.length !== 4) return;
      const t = tok();
      const [x0, y1] = worldToScreen(bb[0], bb[3], h);
      const [x1, y0] = worldToScreen(bb[2], bb[1], h);
      ctx.save();
      ctx.globalAlpha = alpha;
      if (dash) ctx.setLineDash(dash);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.4;
      ctx.strokeRect(x0, y1, Math.max(x1 - x0, 4), Math.max(y0 - y1, 4));
      if (revUi.showLabels && state.vcs.diffCam.scale >= 3.0 && comp.refdes) {
        ctx.setLineDash([]);
        ctx.fillStyle = color;
        ctx.font = '600 11px ' + t.fontMono;
        ctx.fillText(comp.refdes, x0 + 2, y1 - 3);
      }
      ctx.restore();
    }

    function renderSnapshotGeom(ctx, geom, w, h, overrideColor, alphaBoost) {
      if (!geom) return;
      const t = tok();
      const diff = vcsCurrentDiff();
      const iso = getActiveIsolationTarget(diff);
      const dimFactor = 0.1;
      if (kindVisible('outline')) {
        for (const ring of (geom.outline || [])) {
          drawPoly(ctx, ring, h, overrideColor || t.layerOutline, iso ? 0.01 : 0.03, 1.4);
        }
      }
      if (kindVisible('pours')) {
        for (const pr of (geom.pours || [])) {
          if (!layerVisible(pr.layer)) continue;
          const match = matchesIsolation(pr, iso);
          const col = match ? (overrideColor || layerColor(pr.layer)) : (overrideColor || t.unchanged);
          const fillA = match ? (0.12 * alphaBoost) : (0.015 * alphaBoost);
          drawPoly(ctx, pr.points, h, col, fillA, match ? 1.1 : 0.8);
        }
      }
      if (kindVisible('traces')) {
        for (const tr of (geom.traces || [])) {
          if (!layerVisible(tr.layer)) continue;
          const match = matchesIsolation(tr, iso);
          const col = match ? (overrideColor || layerColor(tr.layer)) : (overrideColor || t.unchanged);
          drawTrace(ctx, tr, h, col, match ? alphaBoost : (alphaBoost * dimFactor), null, false);
        }
      }
      if (kindVisible('pads')) {
        for (const pd of (geom.pads || [])) {
          if (!layerVisible(pd.layer)) continue;
          const match = matchesIsolation(pd, iso);
          const col = match ? (overrideColor || layerColor(pd.layer)) : (overrideColor || t.unchanged);
          drawPad(ctx, pd, h, col, match ? alphaBoost : (alphaBoost * dimFactor), false, null);
        }
      }
      if (kindVisible('vias')) {
        for (const v of (geom.vias || [])) {
          if (!layerVisible(v.layer)) continue;
          const match = matchesIsolation(v, iso);
          const col = match ? (overrideColor || t.layerMulti) : (overrideColor || t.unchanged);
          drawVia(ctx, v, h, col, match ? alphaBoost : (alphaBoost * dimFactor), false, null);
        }
      }
      if (kindVisible('components')) {
        for (const c of (geom.components || [])) {
          if (c.layer && !layerVisible(c.layer)) continue;
          const match = matchesIsolation(c, iso);
          const col = match ? (overrideColor || t.layerSilkTop) : (overrideColor || t.unchanged);
          drawComp(ctx, c, h, col, match ? (alphaBoost * 0.85) : (alphaBoost * dimFactor), null);
        }
      }
    }

    function renderDiffOverlay(ctx, diff, w, h) {
      const t = tok();
      const iso = getActiveIsolationTarget(diff);
      const dimA = 0.1;
      if (!state.vcs.diffOnly) {
        renderSnapshotGeom(ctx, diff.base_geometry, w, h, t.unchanged, t.unchangedAlpha);
      } else if (kindVisible('outline')) {
        for (const ring of ((diff.head_geometry || {}).outline || [])) {
          drawPoly(ctx, ring, h, t.pcbFrame, 0, 1.3);
        }
      }
      const remDash = [5, 3];
      for (const [layer, cats] of Object.entries(diff.layer_diff || {})) {
        if (!layerVisible(layer)) continue;
        if (kindVisible('pours')) {
          for (const p of ((cats.pours && cats.pours.removed) || [])) {
            const match = matchesIsolation(p, iso);
            drawPoly(ctx, p.points, h, match ? t.removed : t.unchanged, 0, match ? 1.7 : 0.8, remDash);
          }
          for (const p of ((cats.pours && cats.pours.added) || [])) {
            const match = matchesIsolation(p, iso);
            drawPoly(ctx, p.points, h, match ? t.added : t.unchanged, match ? 0.08 : 0.01, match ? 1.7 : 0.8);
          }
          for (const m of ((cats.pours && cats.pours.modified) || [])) {
            const match = matchesIsolation(m, iso);
            drawPoly(ctx, m.base.points, h, match ? t.removed : t.unchanged, 0, match ? 1.0 : 0.7, remDash);
            drawPoly(ctx, m.head.points, h, match ? t.modified : t.unchanged, match ? 0.08 : 0.01, match ? 1.7 : 0.8);
          }
        }
        if (kindVisible('traces')) {
          for (const tr of ((cats.traces && cats.traces.removed) || [])) {
            const match = matchesIsolation(tr, iso);
            drawTrace(ctx, tr, h, match ? t.removed : t.unchanged, match ? 0.95 : dimA, remDash, true);
          }
          for (const tr of ((cats.traces && cats.traces.added) || [])) {
            const match = matchesIsolation(tr, iso);
            drawTrace(ctx, tr, h, match ? t.added : t.unchanged, match ? 0.95 : dimA, null, true);
          }
          for (const m of ((cats.traces && cats.traces.modified) || [])) {
            const match = matchesIsolation(m, iso);
            drawTrace(ctx, m.base, h, match ? t.removed : t.unchanged, match ? 0.48 : dimA, remDash, true);
            drawTrace(ctx, m.head, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, null, true);
          }
        }
        if (kindVisible('pads')) {
          for (const p of ((cats.pads && cats.pads.removed) || [])) {
            const match = matchesIsolation(p, iso);
            drawPad(ctx, p, h, match ? t.removed : t.unchanged, match ? 0.95 : dimA, true, remDash);
          }
          for (const p of ((cats.pads && cats.pads.added) || [])) {
            const match = matchesIsolation(p, iso);
            drawPad(ctx, p, h, match ? t.added : t.unchanged, match ? 0.95 : dimA, true, null);
          }
          for (const m of ((cats.pads && cats.pads.modified) || [])) {
            const match = matchesIsolation(m, iso);
            drawPad(ctx, m.head, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, true, null);
          }
        }
        if (kindVisible('vias')) {
          for (const v of ((cats.vias && cats.vias.removed) || [])) {
            const match = matchesIsolation(v, iso);
            drawVia(ctx, v, h, match ? t.removed : t.unchanged, match ? 0.95 : dimA, true, remDash);
          }
          for (const v of ((cats.vias && cats.vias.added) || [])) {
            const match = matchesIsolation(v, iso);
            drawVia(ctx, v, h, match ? t.added : t.unchanged, match ? 0.95 : dimA, true, null);
          }
          for (const m of ((cats.vias && cats.vias.modified) || [])) {
            const match = matchesIsolation(m, iso);
            drawVia(ctx, m.head, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, true, null);
          }
        }
      }
      if (kindVisible('components')) {
        const bd = diff.bom_diff || {};
        for (const c of (bd.removed || [])) {
          if (c.layer && !layerVisible(c.layer)) continue;
          const match = matchesIsolation(c, iso);
          drawComp(ctx, c, h, match ? t.removed : t.unchanged, match ? 0.95 : dimA, remDash);
        }
        for (const c of (bd.added || [])) {
          if (c.layer && !layerVisible(c.layer)) continue;
          const match = matchesIsolation(c, iso);
          drawComp(ctx, c, h, match ? t.added : t.unchanged, match ? 0.95 : dimA, null);
        }
        for (const m of (bd.modified || [])) {
          const match = matchesIsolation(m, iso);
          drawComp(ctx, { refdes: m.refdes, bbox_mm: m.bbox_mm }, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, null);
        }
        for (const mv of (diff.placement_diff || [])) {
          const match = matchesIsolation(mv, iso);
          drawComp(ctx, { refdes: mv.refdes, bbox_mm: mv.bbox_mm }, h, match ? t.modified : t.unchanged, match ? 0.95 : dimA, null);
        }
      }
    }

    function drawCrosshair(ctx, w, h) {
      const cw = state.vcs.diffCursorWorld;
      if (!cw || cw.length < 2) return;
      const [sx, sy] = worldToScreen(cw[0], cw[1], h);
      const t = tok();
      ctx.save();
      ctx.strokeStyle = t.focus;
      ctx.globalAlpha = 0.65;
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(sx, 0);
      ctx.lineTo(sx, h);
      ctx.moveTo(0, sy);
      ctx.lineTo(w, sy);
      ctx.stroke();
      ctx.restore();
    }

    function findSnapPoint(diff, wx, wy) {
      if (!diff) return null;
      const tol = 10 / Math.max(state.vcs.diffCam.scale, 1);
      let bestDist = tol;
      let best = null;
      const checkGeom = (geom) => {
        if (!geom) return;
        if (kindVisible('vias')) {
          for (const v of (geom.vias || [])) {
            if (!layerVisible(v.layer)) continue;
            const d = Math.hypot((v.x_mm || 0) - wx, (v.y_mm || 0) - wy);
            if (d < bestDist) {
              bestDist = d;
              best = { x: Number(v.x_mm), y: Number(v.y_mm), label: v.net ? ('Via ' + v.net) : 'Via' };
            }
          }
        }
        if (kindVisible('pads')) {
          for (const p of (geom.pads || [])) {
            if (!layerVisible(p.layer)) continue;
            const d = Math.hypot((p.x_mm || 0) - wx, (p.y_mm || 0) - wy);
            if (d < bestDist) {
              bestDist = d;
              const lbl = p.refdes && p.pin ? (p.refdes + '.' + p.pin) : (p.net || 'Pad');
              best = { x: Number(p.x_mm), y: Number(p.y_mm), label: lbl };
            }
          }
        }
      };
      checkGeom(diff.head_geometry);
      checkGeom(diff.base_geometry);
      return best;
    }

    function getRulerSegment() {
      const r = ensureRulerState();
      if (!r.p1) return null;
      const end = r.p2 || (r.active ? (r.snapPoint || (state.vcs.diffCursorWorld ? { x: state.vcs.diffCursorWorld[0], y: state.vcs.diffCursorWorld[1] } : null)) : null);
      if (!end) return { p1: r.p1, p2: null, dx: 0, dy: 0, dist: 0 };
      const dx = end.x - r.p1.x;
      const dy = end.y - r.p1.y;
      return { p1: r.p1, p2: end, dx, dy, dist: Math.hypot(dx, dy) };
    }

    function updateRulerStatus() {
      const el = revUi.panel && revUi.panel.querySelector('#wsRevMeasure');
      if (!el) return;
      const r = ensureRulerState();
      const seg = getRulerSegment();
      if (seg && seg.p2) {
        el.textContent = '测距 ' + seg.dist.toFixed(2) + ' mm (dx ' + Math.abs(seg.dx).toFixed(2) + ', dy ' + Math.abs(seg.dy).toFixed(2) + ' mm)';
      } else if (r.active && seg && seg.p1) {
        el.textContent = '起点 (' + seg.p1.x.toFixed(2) + ', ' + seg.p1.y.toFixed(2) + ') mm — 点击终点';
      } else if (r.active) {
        el.textContent = '测距模式：点击两点（自动吸附焊盘/过孔）';
      } else {
        el.textContent = '';
      }
    }

    function drawRuler(ctx, h) {
      const r = ensureRulerState();
      const t = tok();
      ctx.save();
      if (r.active && r.snapPoint) {
        const [sx, sy] = worldToScreen(r.snapPoint.x, r.snapPoint.y, h);
        ctx.strokeStyle = t.focus;
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.arc(sx, sy, 6, 0, Math.PI * 2);
        ctx.stroke();
      }
      const seg = getRulerSegment();
      if (!seg) {
        ctx.restore();
        return;
      }
      const [x1, y1] = worldToScreen(seg.p1.x, seg.p1.y, h);
      ctx.fillStyle = t.focus;
      ctx.beginPath();
      ctx.arc(x1, y1, 3.5, 0, Math.PI * 2);
      ctx.fill();
      if (seg.p2) {
        const [x2, y2] = worldToScreen(seg.p2.x, seg.p2.y, h);
        ctx.strokeStyle = t.focus;
        ctx.globalAlpha = 0.45;
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();

        ctx.globalAlpha = 1;
        ctx.setLineDash([]);
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(x2, y2, 3.5, 0, Math.PI * 2);
        ctx.fill();

        const label = seg.dist.toFixed(2) + ' mm (dx ' + Math.abs(seg.dx).toFixed(2) + ', dy ' + Math.abs(seg.dy).toFixed(2) + ')';
        ctx.font = '600 11px ' + t.fontMono;
        const tw = ctx.measureText(label).width;
        const mx = 0.5 * (x1 + x2);
        const my = 0.5 * (y1 + y2) - 14;
        const padX = 6;
        const boxW = tw + padX * 2;
        const boxH = 18;
        ctx.fillStyle = 'rgba(15, 23, 42, 0.88)';
        ctx.fillRect(mx - boxW * 0.5, my - boxH * 0.5, boxW, boxH);
        ctx.strokeStyle = t.focus;
        ctx.lineWidth = 1;
        ctx.strokeRect(mx - boxW * 0.5, my - boxH * 0.5, boxW, boxH);
        ctx.fillStyle = '#f8fafc';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(label, mx, my);
      }
      ctx.restore();
    }

    function drawFocusRing(ctx, h) {
      const bb = state.vcs.diffFocusBox;
      if (!bb || bb.length !== 4) return;
      const t = tok();
      const [x0, y1] = worldToScreen(bb[0], bb[3], h);
      const [x1, y0] = worldToScreen(bb[2], bb[1], h);
      ctx.save();
      ctx.strokeStyle = t.focus;
      ctx.lineWidth = 2.0;
      ctx.setLineDash([6, 4]);
      ctx.strokeRect(x0 - 5, y1 - 5, Math.max(x1 - x0, 8) + 10, Math.max(y0 - y1, 8) + 10);
      ctx.restore();
    }

    function prepCanvas(cv) {
      const dpr = window.devicePixelRatio || 1;
      const rect = cv.getBoundingClientRect();
      if (rect.width < 2 || rect.height < 2) return null;
      const tw = Math.floor(rect.width * dpr);
      const th = Math.floor(rect.height * dpr);
      if (cv.width !== tw || cv.height !== th) {
        cv.width = tw;
        cv.height = th;
      }
      const ctx = cv.getContext('2d');
      if (!ctx) return null;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      return { ctx, w: rect.width, h: rect.height };
    }

    function drawFrame() {
      revUi.rafId = null;
      if (Router.current() !== 'review') return;
      const diff = vcsCurrentDiff();
      if (!diff) return;

      if (state.vcs.diffTargetCam) {
        const k = 0.25;
        const c = state.vcs.diffCam;
        const tc = state.vcs.diffTargetCam;
        c.scale += (tc.scale - c.scale) * k;
        c.ox += (tc.ox - c.ox) * k;
        c.oy += (tc.oy - c.oy) * k;
        if (Math.abs(c.scale - tc.scale) < 0.02 && Math.abs(c.ox - tc.ox) < 0.5 && Math.abs(c.oy - tc.oy) < 0.5) {
          state.vcs.diffCam = Object.assign({}, tc);
          state.vcs.diffTargetCam = null;
        }
      }

      const t = tok();
      const mode = state.vcs.diffMode || 'overlay';
      if (mode === 'side-by-side') {
        const [cvA, cvB] = getDualCanvasEls();
        if (!cvA || !cvB) return;
        const pA = prepCanvas(cvA);
        const pB = prepCanvas(cvB);
        if (!pA || !pB) {
          revUi.rafId = requestAnimationFrame(drawFrame);
          return;
        }
        pA.ctx.fillStyle = t.pcbBg;
        pA.ctx.fillRect(0, 0, pA.w, pA.h);
        drawGrid(pA.ctx, pA.w, pA.h);
        renderSnapshotGeom(pA.ctx, diff.base_geometry, pA.w, pA.h, null, 0.9);
        drawFocusRing(pA.ctx, pA.h);
        drawRuler(pA.ctx, pA.h);
        drawCrosshair(pA.ctx, pA.w, pA.h);

        pB.ctx.fillStyle = t.pcbBg;
        pB.ctx.fillRect(0, 0, pB.w, pB.h);
        drawGrid(pB.ctx, pB.w, pB.h);
        renderSnapshotGeom(pB.ctx, diff.head_geometry, pB.w, pB.h, null, 0.92);
        drawFocusRing(pB.ctx, pB.h);
        drawRuler(pB.ctx, pB.h);
        drawCrosshair(pB.ctx, pB.w, pB.h);
      } else {
        const cv = revUi.panel ? revUi.panel.querySelector('#wsRevCanvas') : null;
        if (!cv) return;
        const p = prepCanvas(cv);
        if (!p) {
          revUi.rafId = requestAnimationFrame(drawFrame);
          return;
        }
        const { ctx, w, h } = p;
        ctx.fillStyle = t.pcbBg;
        ctx.fillRect(0, 0, w, h);
        drawGrid(ctx, w, h);

        if (mode === 'overlay') {
          renderDiffOverlay(ctx, diff, w, h);
        } else if (mode === 'swipe') {
          const splitX = Math.round(w * (state.vcs.swipeFrac || 0.5));
          const handle = revUi.panel && revUi.panel.querySelector('#wsRevSwipeHandle');
          if (handle) handle.style.left = splitX + 'px';
          ctx.save();
          ctx.beginPath(); ctx.rect(0, 0, splitX, h); ctx.clip();
          renderSnapshotGeom(ctx, diff.base_geometry, w, h, null, 0.88);
          ctx.restore();
          ctx.save();
          ctx.beginPath(); ctx.rect(splitX, 0, w - splitX, h); ctx.clip();
          renderSnapshotGeom(ctx, diff.head_geometry, w, h, null, 0.92);
          ctx.restore();
        } else if (mode === 'blink') {
          if (state.vcs.blinkShowHead) {
            renderSnapshotGeom(ctx, diff.head_geometry, w, h, null, 0.92);
          } else {
            renderSnapshotGeom(ctx, diff.base_geometry, w, h, null, 0.88);
          }
        }
        drawFocusRing(ctx, h);
        drawRuler(ctx, h);
      }

      const zoomEl = revUi.panel && revUi.panel.querySelector('#wsRevZoom');
      if (zoomEl) zoomEl.textContent = '缩放 ' + Math.round((state.vcs.diffCam.scale / 6) * 100) + '%';

      if (state.vcs.diffTargetCam || revUi.dragging || revUi.swipeDragging || mode === 'blink') {
        revUi.rafId = requestAnimationFrame(drawFrame);
      }
    }

    function scheduleDraw() {
      if (revUi.rafId == null) {
        revUi.rafId = requestAnimationFrame(drawFrame);
      }
    }

    function refitAndDrawCanvas() {
      requestAnimationFrame(() => {
        if (state.vcs.diffData && !state.vcs.diffFocusBox && state.vcs.diffBoardBbox) {
          fitBbox(state.vcs.diffBoardBbox, false);
        }
        scheduleDraw();
      });
    }

    function stopBlinkLoop() {
      if (revUi.blinkTimerId != null) {
        clearInterval(revUi.blinkTimerId);
        revUi.blinkTimerId = null;
      }
    }

    function startBlinkLoop() {
      if ((state.vcs.diffMode || 'overlay') !== 'blink' || !state.vcs.blinkPlaying) {
        stopBlinkLoop();
        return;
      }
      if (revUi.blinkTimerId != null) return;
      revUi.blinkTimerId = setInterval(() => {
        if (Router.current() !== 'review' || state.vcs.diffMode !== 'blink' || !state.vcs.blinkPlaying) {
          stopBlinkLoop();
          return;
        }
        const now = performance.now();
        const intervalMs = 500 / Math.max(0.25, state.vcs.blinkHz || 1.5);
        if (now - (state.vcs.lastBlinkTick || 0) >= intervalMs) {
          state.vcs.lastBlinkTick = now;
          state.vcs.blinkShowHead = !state.vcs.blinkShowHead;
          const badge = revUi.panel && revUi.panel.querySelector('#wsRevBlinkRole');
          if (badge) {
            badge.textContent = state.vcs.blinkShowHead ? 'B' : 'A';
            badge.className = 'eds-role-badge ' + (state.vcs.blinkShowHead ? 'role-b' : 'role-a');
          }
          scheduleDraw();
        }
      }, 60);
    }

    function hitTestCanvas(wx, wy) {
      const diff = vcsCurrentDiff();
      if (!diff) return null;
      const tol = 8 / Math.max(state.vcs.diffCam.scale, 1);
      for (const ecn of (diff.ecn_items || [])) {
        const bb = ecn.bbox_mm;
        if (!bb || bb.length !== 4) continue;
        if (wx >= bb[0] - tol && wx <= bb[2] + tol && wy >= bb[1] - tol && wy <= bb[3] + tol) {
          return { kind: 'ecn', item: ecn };
        }
      }
      for (const c of ((diff.head_geometry || {}).components || [])) {
        const bb = c.bbox_mm;
        if (!bb || bb.length !== 4) continue;
        if (wx >= bb[0] && wx <= bb[2] && wy >= bb[1] && wy <= bb[3]) {
          return { kind: 'comp', item: c };
        }
      }
      return null;
    }

    // ===== Selection & Deep Link Resolution =====
    function selectEcnById(ecnId, shouldFocus, automatic = false) {
      const diff = vcsCurrentDiff();
      const items = (diff && diff.ecn_items) || [];
      const found = items.find((e) => e.id === ecnId) || null;
      if (!found) return false;
      revUi.selectedEcnId = found.id;
      const lbl = found.id + (found.refdes ? (' · ' + found.refdes) : (found.net ? (' · ' + found.net) : ''));
      AppStore.select({ ws: 'review', kind: 'ecn', id: found.id, item: found, label: lbl, automatic });
      if (shouldFocus && found.bbox_mm) {
        focusBbox(found.bbox_mm);
      } else if (found.bbox_mm) {
        state.vcs.diffFocusBox = found.bbox_mm;
      }
      updateSelectedTableRow();
      updateEcnStepperUi();
      updateIsolationUi();
      scheduleDraw();
      return true;
    }

    function updateEcnStepperUi() {
      if (!revUi.panel) return;
      const diff = vcsCurrentDiff();
      const filtered = getFilteredEcnItems(diff);
      const total = filtered.length;
      const idx = filtered.findIndex((e) => e.id === revUi.selectedEcnId);
      const text = (idx >= 0 ? (idx + 1) : 0) + ' / ' + total;
      ['#wsRevStepCount', '#wsRevDrawerStepCount'].forEach((sel) => {
        const el = revUi.panel.querySelector(sel);
        if (el) el.textContent = text;
      });
      ['#wsRevStepPrev', '#wsRevStepNext', '#wsRevDrawerStepPrev', '#wsRevDrawerStepNext'].forEach((sel) => {
        const btn = revUi.panel.querySelector(sel);
        if (btn instanceof HTMLButtonElement) btn.disabled = total === 0;
      });
    }

    function stepEcn(delta) {
      const diff = vcsCurrentDiff();
      const filtered = getFilteredEcnItems(diff);
      if (!filtered.length) return false;
      const idx = filtered.findIndex((e) => e.id === revUi.selectedEcnId);
      let nextIdx;
      if (idx === -1) {
        nextIdx = delta >= 0 ? 0 : filtered.length - 1;
      } else {
        nextIdx = (idx + delta + filtered.length) % filtered.length;
      }
      const ok = selectEcnById(filtered[nextIdx].id, true);
      if (ok && revUi.panel) {
        const row = revUi.panel.querySelector('tr[data-ecn-id].selected');
        if (row && typeof row.scrollIntoView === 'function') {
          row.scrollIntoView({ block: 'nearest' });
        }
      }
      return ok;
    }

    function updateIsolationUi() {
      if (!revUi.panel) return;
      const diff = vcsCurrentDiff();
      const iso = ensureIsolationState();
      const target = getActiveIsolationTarget(diff);
      const pill = revUi.panel.querySelector('#wsRevIsolatePill');
      const pillLabel = revUi.panel.querySelector('#wsRevIsolateLabel');
      if (pill && pillLabel) {
        if (target) {
          pillLabel.textContent = '隔离: ' + target.label;
          pill.style.display = '';
        } else {
          pill.style.display = 'none';
        }
      }
      const btnBar = revUi.panel.querySelector('#wsRevIsolateBtn');
      if (btnBar) btnBar.classList.toggle('active', Boolean(iso.active && target));
      const btnSearch = revUi.panel.querySelector('#wsRevIsolateSearch');
      if (btnSearch) btnSearch.classList.toggle('active', Boolean(iso.active && iso.source === 'search'));
    }

    function toggleRulerMode(forceState) {
      const r = ensureRulerState();
      r.active = typeof forceState === 'boolean' ? forceState : !r.active;
      if (!r.active) {
        r.p1 = null;
        r.p2 = null;
        r.snapPoint = null;
      }
      if (revUi.panel) {
        const btn = revUi.panel.querySelector('#wsRevRuler');
        if (btn) btn.classList.toggle('active', r.active);
        const stage = revUi.panel.querySelector('#wsRevStage');
        if (stage) stage.classList.toggle('measuring', r.active);
      }
      updateRulerStatus();
      scheduleDraw();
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
      if (AppStore.selection && AppStore.selection.ws === 'review' && AppStore.selection.kind !== 'ecn') {
        AppStore.selection = null;
      }
      // Fallback: if finding carries coordinates directly, highlight bbox even without ECN match
      if (typeof target === 'object') {
        if (Array.isArray(target.bbox_mm) && target.bbox_mm.length === 4) {
          focusBbox(target.bbox_mm);
          scheduleDraw();
          return true;
        }
        if (edsNum(target.x_mm) != null && edsNum(target.y_mm) != null) {
          const x = Number(target.x_mm);
          const y = Number(target.y_mm);
          focusBbox([x - 2.5, y - 2.5, x + 2.5, y + 2.5]);
          scheduleDraw();
          return true;
        }
      }
      return false;
    }

    function updateSelectedTableRow() {
      if (!revUi.panel) return;
      revUi.panel.querySelectorAll('tr[data-ecn-id]').forEach((tr) => {
        tr.classList.toggle('selected', tr.getAttribute('data-ecn-id') === revUi.selectedEcnId);
      });
    }

    async function runReviewDiff(opts) {
      if (!state.vcs.headCommit && !state.vcs.commits?.length && !state.vcs.statusBusy) {
        Router.navigate('versions');
        return;
      }
      const data = await vcsRunDiff(opts);
      if (data && data === vcsCurrentDiff()) {
        if (opts?.swap) {
          const selected = data.ecn_items?.find(item => item.id === revUi.selectedEcnId);
          revUi.selectedEcnId = null;
          if (AppStore.selection?.ws === 'review') AppStore.selection = null;
          if (selected) selectEcnById(selected.id, false, true);
        }
        if (revUi.pendingSelect) {
          const target = revUi.pendingSelect;
          revUi.pendingSelect = null;
          resolveDeepSelect(target);
        } else if ((data.ecn_items || []).length > 0 && !revUi.selectedEcnId) {
          selectEcnById(data.ecn_items[0].id, false, true);
        }
        if (Router.current() === 'review') {
          Router.refreshActive();
          setTimeout(() => {
            if (!state.vcs.diffFocusBox) fitBbox(state.vcs.diffBoardBbox, false);
            scheduleDraw();
          }, 0);
        }
      }
      return data;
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
      const resolve = ref => ref === 'HEAD' && head ? head : ref;
      for (const ref of [v.diffBaseRef, v.diffHeadRef, parent]) {
        if (ref && !items.some(i => i.ref === resolve(ref))) {
          items.push({ ref, group: '其他版本', name: ref === 'HEAD' ? '尚无快照' : shortRef(ref), detail: '', badge: '' });
        }
      }
      return { items, resolve, head, parent, clean };
    }

    function setPair(a, b) {
      const v = state.vcs;
      if (a === v.diffBaseRef && b === v.diffHeadRef) return;
      v.diffBaseRef = a;
      v.diffHeadRef = b;
      vcsSyncDiffState();
      v.diffFocusBox = null;
      revUi.selectedEcnId = null;
      if (AppStore.selection?.ws === 'review') AppStore.selection = null;
    }

    function renderPair(choices) {
      const v = state.vcs;
      const { items, resolve, head, parent } = choices;
      const disabled = v.diffBusy ? ' disabled' : '';
      const active = revUi.preset === 'custom' ? 'custom' : (v.diffBaseRef === 'HEAD' && v.diffHeadRef === WORK ? 'live' :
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

    function bindPair(panel, choices) {
      const v = state.vcs;
      function choose(mode, a, b, focus) {
        revUi.preset = mode;
        setPair(a, b);
        AppStore.refresh();
        Router.refreshActive();
        panel.querySelector(focus)?.focus();
      }
      panel.querySelectorAll('[data-preset]').forEach(btn => btn.onclick = () => {
        const mode = btn.dataset.preset;
        const pair = mode === 'live' ? ['HEAD', WORK] : mode === 'recent' ?
          [choices.parent, choices.head] : [v.diffBaseRef, v.diffHeadRef];
        choose(mode, ...pair, '[data-preset="' + mode + '"]');
      });
      panel.querySelector('#wsRevSwap').onclick = async () => {
        const { diffBaseRef: base, diffHeadRef: head } = v;
        if (v.diffBusy || !base || !head || choices.resolve(base) === choices.resolve(head)) return;
        const scope = vcsDiffScopeKey();
        const preset = revUi.preset;
        revUi.preset = 'custom';
        // Retain the previous canvas until the reverse comparison commits.
        const data = await runReviewDiff({ baseRef: head, headRef: base, swap: true });
        if (!data && !v.diffBusy && scope === vcsDiffScopeKey() && v.diffBaseRef === base && v.diffHeadRef === head) {
          revUi.preset = preset;
          AppStore.refresh();
          Router.refreshActive();
        }
        panel.querySelector('#wsRevSwap')?.focus();
      };
      for (const id of ['wsRevBaseSel', 'wsRevHeadSel']) {
        const trigger = panel.querySelector('#' + id);
        const list = panel.querySelector('#' + id + 'List');
        let positionFrame;
        list.onbeforetoggle = e => {
          cancelAnimationFrame(positionFrame);
          if (e.newState !== 'open') return;
          // The native toggle event can arrive after the first paint.
          list.style.visibility = 'hidden';
          positionFrame = requestAnimationFrame(positionList);
        };
        function positionList() {
          if (!list.matches(':popover-open')) return;
          const rect = trigger.getBoundingClientRect();
          const { width, height } = list.getBoundingClientRect();
          list.style.left = Math.max(4, Math.min(rect.left, innerWidth - width - 4)) + 'px';
          list.style.top = Math.max(4, Math.min(rect.bottom + 4, innerHeight - height - 4)) + 'px';
          list.style.visibility = '';
          const target = list.querySelector('[aria-pressed=true]') || list.querySelector('button');
          if (target) {
            target.focus({ preventScroll: true });
            target.scrollIntoView({ block: 'nearest' });
          }
        }
        list.onkeydown = e => {
          if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) return;
          e.preventDefault();
          const buttons = [...list.querySelectorAll('button')];
          const next = buttons.indexOf(e.target) + (e.key === 'ArrowDown' ? 1 : -1);
          buttons[e.key === 'Home' ? 0 : e.key === 'End' ? buttons.length - 1 :
            (next + buttons.length) % buttons.length].focus();
        };
        list.onclick = e => {
          const btn = e.target.closest('[data-choice]');
          if (!btn) return;
          const ref = choices.items[btn.dataset.choice].ref;
          choose('custom', id === 'wsRevBaseSel' ? ref : v.diffBaseRef, id === 'wsRevHeadSel' ? ref : v.diffHeadRef, '#' + id);
        };
      }
    }

    // ===== Drawer Content Renderers =====
    function renderEcnDrawerHtml(diff) {
      const items = (diff && diff.ecn_items) || [];
      const sevFilter = state.vcs.ecnSevFilter || 'all';
      const filtered = getFilteredEcnItems(diff);
      const iso = ensureIsolationState();
      const sevs = [
        { k: 'all', l: '全部' },
        { k: 'critical', l: '高风险' },
        { k: 'high', l: '高' },
        { k: 'medium', l: '中' },
        { k: 'low', l: '低' },
      ];
      const filterBar =
        '<div class="ws-rev-filter-row">' +
          '<div class="ws-rev-group">' +
            '<input type="search" id="wsRevEcnSearch" class="ws-rev-search" placeholder="筛选编号、位号、网络、描述…" value="' + escapeHtml(revUi.ecnQuery) + '">' +
            '<button type="button" class="btn btn-xs' + (iso.active && iso.source === 'search' ? ' active' : '') + '" id="wsRevIsolateSearch" title="按当前搜索词隔离画布中的匹配网络或位号">画布隔离</button>' +
          '</div>' +
          '<div class="ws-rev-chip-row">' +
            sevs.map((s) =>
              '<button type="button" class="ws-rev-chip' + (sevFilter === s.k ? ' active' : '') + '" data-ecn-sev="' + s.k + '">' + s.l + '</button>'
            ).join('') +
          '</div>' +
        '</div>';
      if (filtered.length === 0) {
        return filterBar + EDS.EmptyState({
          title: '无匹配的 ECN 变更',
          description: items.length === 0 ? '当前两个版本之间未检测到语义变更。' : '请调整筛选条件或清空搜索关键词。',
        });
      }
      const rows = filtered.map((e) => {
        const kind = inferChangeKind(e);
        const obj = [e.refdes, e.net, e.layer].filter(Boolean).join(' · ') || categoryZh(e.category);
        const selCls = revUi.selectedEcnId === e.id ? ' selected' : '';
        return '<tr class="clickable' + selCls + '" data-ecn-id="' + escapeHtml(e.id) + '">' +
          '<td class="ws-rev-mono">' + escapeHtml(e.id) + '</td>' +
          '<td>' + EDS.ChangeChip(kind) + '</td>' +
          '<td class="ws-rev-mono">' + escapeHtml(obj) + '</td>' +
          '<td>' + escapeHtml(e.title) + '</td>' +
          '<td>' + riskBadge(e.severity) + '</td>' +
        '</tr>';
      }).join('');
      return filterBar +
        '<table class="ws-rev-table">' +
          '<thead><tr><th>编号</th><th>变更</th><th>对象</th><th>说明</th><th>风险</th></tr></thead>' +
          '<tbody>' + rows + '</tbody>' +
        '</table>';
    }

    function renderPhysicsDrawerHtml(diff, ctx) {
      const attrs = (diff && diff.physics_attribution) || [];
      if (attrs.length === 0) {
        return EDS.EmptyState({
          title: '暂无物理归因数据',
          description: '运行包含物理求解的版本对比后，压降、温升与回流变化将自动归因到对应 ECN。',
        });
      }
      return '<div class="ws-rev-attr-grid">' +
        attrs.map((a, idx) => renderAttrMetricAtom(a, ctx, { compact: false, attrIndex: idx })).join('') +
      '</div>';
    }

    function renderBomDrawerHtml(diff) {
      const rows = [];
      const bd = (diff && diff.bom_diff) || {};
      (bd.added || []).forEach((c) => rows.push({
        ref: c.refdes, kind: 'added',
        desc: (c.value || '—') + ' / ' + (c.footprint || '—') + (c.lcsc_part ? ' / ' + c.lcsc_part : ''),
        delta: c.layer || '—',
      }));
      (bd.removed || []).forEach((c) => rows.push({
        ref: c.refdes, kind: 'removed',
        desc: (c.value || '—') + ' / ' + (c.footprint || '—'),
        delta: c.layer || '—',
      }));
      (bd.modified || []).forEach((m) => {
        const desc = Object.entries(m.fields || {})
          .map(([k, v]) => k + ': ' + v.base + ' → ' + v.head).join('; ');
        rows.push({ ref: m.refdes, kind: 'modified', desc, delta: 'BOM 修改' });
      });
      ((diff && diff.placement_diff) || []).forEach((mv) => rows.push({
        ref: mv.refdes, kind: 'modified',
        desc: mv.side_flipped ? ('翻面 ' + mv.base_layer + ' → ' + mv.head_layer) : '坐标移动',
        delta: 'dX=' + mv.dx_mm + ' dY=' + mv.dy_mm + ' mm',
      }));
      const nd = (diff && diff.netlist_diff) || {};
      (nd.added_nets || []).forEach((n) => rows.push({ ref: n, kind: 'added', desc: '新增网络', delta: '网表' }));
      (nd.removed_nets || []).forEach((n) => rows.push({ ref: n, kind: 'removed', desc: '删除网络', delta: '网表' }));
      (nd.pin_reassignments || []).forEach((p) => rows.push({
        ref: p.pin_ref, kind: 'modified',
        desc: (p.base_net || 'NC') + ' → ' + (p.head_net || 'NC'),
        delta: '引脚重连',
      }));

      if (rows.length === 0) {
        return EDS.EmptyState({
          title: '无 BOM、布局或网表变更',
          description: '当前对比的两个版本在元器件清单与网络拓扑上一致。',
        });
      }
      return '<table class="ws-rev-table">' +
        '<thead><tr><th>对象</th><th>变更</th><th>明细</th><th>偏移/类别</th></tr></thead>' +
        '<tbody>' +
        rows.map((r) =>
          '<tr class="clickable" data-bom-ref="' + escapeHtml(r.ref) + '">' +
            '<td class="ws-rev-mono"><strong>' + escapeHtml(r.ref) + '</strong></td>' +
            '<td>' + EDS.ChangeChip(r.kind) + '</td>' +
            '<td>' + escapeHtml(r.desc) + '</td>' +
            '<td class="ws-rev-mono">' + escapeHtml(r.delta) + '</td>' +
          '</tr>'
        ).join('') +
        '</tbody></table>';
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

    function renderReviewInspector(sel, ctx) {
      const clearStaleNonEcnHeader = () => {
        if (sel && sel.ws === 'review' && sel.kind !== 'ecn') {
          if (AppStore.selection === sel) AppStore.selection = null;
          const titleEl = $('edsInspectorTitle');
          if (titleEl) titleEl.textContent = '检查器';
        }
      };
      const diff = vcsCurrentDiff();
      if (!diff) {
        clearStaleNonEcnHeader();
        return EDS.EmptyState({
          title: '未运行设计对比',
          description: '选择基准版本和对比版本并点击「运行对比」后，在此检查选中变更的前后值与物理归因。',
        });
      }
      const allAttrs = Array.isArray(diff.physics_attribution) ? diff.physics_attribution : [];
      const ecn = (sel && sel.item && sel.kind === 'ecn')
        ? sel.item
        : ((diff.ecn_items || []).find((e) => e.id === revUi.selectedEcnId) || null);

      if (!ecn) {
        clearStaleNonEcnHeader();
        const overview = allAttrs.length > 0
          ? EDS.InspectorSection('物理归因概览', allAttrs.slice(0, 4).map((a, idx) =>
              renderAttrMetricAtom(a, ctx, { compact: false, attrIndex: idx })
            ).join(''))
          : '';
        return overview + EDS.EmptyState({
          title: '选择一个变更对象',
          description: '点击画布上的变更几何或下方 ECN 列表中的任意一行以查看详情。',
        });
      }

      const kind = inferChangeKind(ecn);
      const bbTxt = Array.isArray(ecn.bbox_mm) && ecn.bbox_mm.length === 4
        ? '[' + ecn.bbox_mm.map((v) => Number(v).toFixed(2)).join(', ') + '] mm'
        : '—';
      const headHtml =
        '<div class="ws-rev-ins-head">' +
          EDS.ChangeChip(kind) +
          riskBadge(ecn.severity) +
        '</div>' +
        '<div class="ws-rev-ins-title">' + escapeHtml(ecn.title) + '</div>' +
        '<div class="ws-rev-ins-desc">' + escapeHtml(ecn.detail) + '</div>' +
        '<dl class="eds-ins-kv">' +
          '<dt>编号</dt><dd class="mono">' + escapeHtml(ecn.id) + '</dd>' +
          '<dt>类别</dt><dd>' + escapeHtml(categoryZh(ecn.category)) + '</dd>' +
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

      const linkedIndices = [];
      allAttrs.forEach((a, idx) => {
        const hitCause = (a.suspected_causes || []).some((c) => c.ecn_id === ecn.id);
        const hitNet = ecn.net && a.target === ecn.net;
        if (hitCause || hitNet) linkedIndices.push(idx);
      });
      const shownIndices = linkedIndices.length > 0
        ? linkedIndices
        : allAttrs.slice(0, 2).map((_a, idx) => idx);
      const physTitle = linkedIndices.length > 0 ? '关联物理归因' : '整板物理影响';
      const physBody = shownIndices.length > 0
        ? shownIndices.map((idx) => renderAttrMetricAtom(allAttrs[idx], ctx, { compact: false, attrIndex: idx })).join('')
        : '<div class="ws-rev-ins-desc">本次对比未附带物理求解归因。</div>';

      const bm = diff.base_meta || {};
      const hm = diff.head_meta || {};
      const techHtml = EDS.TechDetails('技术详情', [
        { label: 'schema', value: diff.schema_version || '' },
        { label: 'base_canonical_hash', value: bm.canonical_sha256 || '' },
        { label: 'head_canonical_hash', value: hm.canonical_sha256 || '' },
        { label: 'raw_bbox_mm', value: ecn.bbox_mm ? JSON.stringify(ecn.bbox_mm) : '' },
      ]);

      return EDS.InspectorSection('变更概要', headHtml) +
        EDS.InspectorSection('变更前后对比', renderBeforeAfterHtml(ecn, diff)) +
        EDS.InspectorSection(physTitle, physBody) +
        techHtml;
    }

    function bindReviewInspector(body, sel) {
      const diff = vcsCurrentDiff();
      const attrs = (diff && diff.physics_attribution) || [];
      const btnFocus = body.querySelector('#btnInsRevFocus');
      if (btnFocus && sel && sel.item && sel.item.bbox_mm) {
        btnFocus.addEventListener('click', () => {
          focusBbox(sel.item.bbox_mm);
          scheduleDraw();
        });
      }
      const btnIso = body.querySelector('#btnInsRevIsolate');
      if (btnIso && sel && sel.item) {
        btnIso.addEventListener('click', () => {
          const iso = ensureIsolationState();
          iso.active = true;
          iso.source = 'ecn';
          updateIsolationUi();
          scheduleDraw();
        });
      }
      body.querySelectorAll('[data-open-physics]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const idx = Number(btn.getAttribute('data-open-physics'));
          if (attrs[idx]) navigateToPhysicsAttribution(attrs[idx]);
        });
      });
      body.querySelectorAll('[data-cause-ecn]').forEach((btn) => {
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          selectEcnById(btn.getAttribute('data-cause-ecn'), true);
        });
      });
    }

    // ===== Workspace Main Render & Event Binding =====
    function renderReviewWorkspace(panel, ctx, opts) {
      revUi.drawerSplitter?.destroy?.();
      revUi.drawerSplitter = null;
      revUi.panel = panel;
      revUi.tokens = readReviewTokens();

      const v = state.vcs;
      const scope = vcsDiffScopeKey();
      if (revUi.project !== scope) {
        revUi.project = scope;
        revUi.autoPair = false;
        revUi.preset = null;
        revUi.pendingDeepDiff = false;
        revUi.selectedEcnId = null;
        revUi.pendingSelect = null;
      }
      // Only the review workspace starts a diff for a deep link, once per navigation.
      if (opts && typeof opts === 'object' && opts !== revUi.lastHandledOpts) {
        revUi.lastHandledOpts = opts;
        revUi.pendingDeepDiff = false;
        revUi.pendingSelect = null;
        if (opts.baseRef || opts.headRef) {
          revUi.preset = 'custom';
          setPair(opts.baseRef || v.diffBaseRef, opts.headRef || v.diffHeadRef);
          if (!isDiffCurrent()) {
            revUi.pendingDeepDiff = true;
          }
        }
        if (opts.select) {
          if (isDiffCurrent()) {
            resolveDeepSelect(opts.select);
          } else {
            revUi.pendingSelect = opts.select;
            revUi.pendingDeepDiff = true;
            if (AppStore.selection && AppStore.selection.ws === 'review' && AppStore.selection.kind !== 'ecn') {
              AppStore.selection = null;
            }
          }
        }
      }

      // Only replace the initial project-wide suggestion, never an explicit comparison.
      const initial = v.initialDiffPair;
      v.reviewOwnsPair = true;
      v.initialDiffPair = null;
      if (!revUi.preset && !isDiffCurrent() && !v.diffBusy && !opts?.select &&
          initial && initial[0] === v.diffBaseRef && initial[1] === v.diffHeadRef) {
        setPair('HEAD', WORK);
      }
      const choices = reviewChoices();
      if (!v.diffBusy && !opts?.select && revUi.preset !== 'custom') {
        const auto = !revUi.preset && !isDiffCurrent() && (revUi.autoPair ||
          (v.diffBaseRef === 'HEAD' && v.diffHeadRef === WORK));
        if (auto || revUi.preset === 'recent') {
          const recent = choices.parent && (choices.clean || revUi.preset === 'recent');
          setPair(recent ? choices.parent : 'HEAD', recent ? choices.head : WORK);
          revUi.autoPair = auto;
          if (!recent && revUi.preset === 'recent') revUi.preset = null;
        }
      }
      // A comparison for a previous pair may still be finishing. Its diff-end
      // refresh will pick up the new pair. Never start a second in-flight request.
      if (revUi.pendingDeepDiff && ctx.project.connected && !v.diffBusy) {
        revUi.pendingDeepDiff = false;
        const { diffBaseRef, diffHeadRef } = v;
        setTimeout(() => {
          if (Router.current() !== 'review' || revUi.lastHandledOpts !== opts ||
              scope !== vcsDiffScopeKey() || diffBaseRef !== v.diffBaseRef || diffHeadRef !== v.diffHeadRef ||
              v.diffBusy || isDiffCurrent()) return;
          runReviewDiff();
        }, 0);
      }

      const diff = vcsCurrentDiff();
      const ecnCount = (diff && diff.ecn_items ? diff.ecn_items.length : 0);
      const attrCount = (diff && diff.physics_attribution ? diff.physics_attribution.length : 0);
      const bd = (diff && diff.bom_diff) || {};
      const bomCount = (bd.added || []).length + (bd.removed || []).length +
        (bd.modified || []).length + ((diff && diff.placement_diff) || []).length;
      const counts = countChangeSummary(diff);
      const mode = state.vcs.diffMode || 'overlay';
      const layers = syncLayerFilters(diff);
      const f = ensureFiltersState();
      const iso = ensureIsolationState();
      const isoTarget = getActiveIsolationTarget(diff);
      const ruler = ensureRulerState();
      const filteredEcns = getFilteredEcnItems(diff);
      const stepIdx = filteredEcns.findIndex((e) => e.id === revUi.selectedEcnId);
      const stepText = (stepIdx >= 0 ? (stepIdx + 1) : 0) + ' / ' + filteredEcns.length;
      const stepDisabled = filteredEcns.length === 0 ? ' disabled' : '';

      const layerStats = layers.map((lyr) => {
        const d = countLayerDelta(diff, lyr);
        return { name: lyr, vis: layerVisible(lyr), color: layerColor(lyr), delta: d };
      });
      const visibleLayerCount = layerStats.filter((l) => l.vis).length;
      const quickLayers = layerStats.slice(0, 6);
      const layerPopoverRows = layerStats.map((l) => {
        const d = l.delta;
        const deltaTxt = d.total > 0 ? ('+' + d.add + '/-' + d.rem + '/~' + d.mod) : '0';
        const disp = typeof formatLayerDisplay === 'function' ? formatLayerDisplay(l.name) : l.name;
        return '<label class="ws-rev-layer-row" title="' + escapeHtml(disp) + '">' +
          '<span class="ws-rev-layer-row-left">' +
            '<input type="checkbox" data-rev-layer="' + escapeHtml(l.name) + '"' + (l.vis ? ' checked' : '') + '>' +
            '<span class="ws-rev-swatch" style="background:' + escapeHtml(l.color) + '"></span>' +
            '<span class="ws-rev-layer-name">' + escapeHtml(l.name) + '</span>' +
          '</span>' +
          '<span class="ws-rev-layer-delta' + (d.total > 0 ? ' has-diff' : '') + '">' + escapeHtml(deltaTxt) + '</span>' +
        '</label>';
      }).join('');
      const quickChipsHtml = quickLayers.map((l) => {
        const d = l.delta;
        const cntHtml = d.total > 0 ? ('<span class="ws-rev-layer-cnt">' + d.total + '</span>') : '';
        return '<button type="button" class="ws-rev-layer-chip' + (l.vis ? ' active' : '') + '" data-rev-layer-chip="' + escapeHtml(l.name) + '" aria-pressed="' + String(l.vis) + '" title="' + escapeHtml(l.name + (d.total ? (' (+' + d.add + '/-' + d.rem + '/~' + d.mod + ')') : '')) + '">' +
          '<span class="ws-rev-swatch" style="background:' + escapeHtml(l.color) + '"></span>' +
          '<span>' + escapeHtml(l.name) + '</span>' +
          cntHtml +
        '</button>';
      }).join('');
      const kindDefs = [
        { k: 'traces', l: '走线' },
        { k: 'pours', l: '铺铜' },
        { k: 'vias', l: '过孔' },
        { k: 'pads', l: '焊盘' },
        { k: 'components', l: '器件' },
        { k: 'outline', l: '板框' },
      ];
      const kindsHtml = kindDefs.map((kd) =>
        '<label class="ws-rev-chk"><input type="checkbox" data-rev-kind="' + kd.k + '"' + (f.kinds[kd.k] !== false ? ' checked' : '') + '>' + kd.l + '</label>'
      ).join('');

      let drawerBodyHtml = '';
      if (!diff) {
        drawerBodyHtml = EDS.EmptyState({
          title: v.diffBusy ? '对比清单' : '尚无对比清单',
          description: v.diffBusy ? '' : ctx.project.connected
            ? '点击「运行对比」查看 ECN 变更、BOM 差异与物理归因。'
            : '读取 PCB 后会自动建立版本库并保存首个快照。',
        });
      } else if (revUi.activeTab === 'ecn') {
        drawerBodyHtml = renderEcnDrawerHtml(diff);
      } else if (revUi.activeTab === 'physics') {
        drawerBodyHtml = renderPhysicsDrawerHtml(diff, ctx);
      } else {
        drawerBodyHtml = renderBomDrawerHtml(diff);
      }

      const needsSnapshot = ctx.project.connected && !choices.head && !v.commits?.length && !v.statusBusy;
      const unchanged = choices.clean && choices.head && choices.resolve(v.diffBaseRef) === choices.head && v.diffHeadRef === WORK;
      const stageEmptyHtml = !diff
        ? '<div class="ws-rev-stage-empty">' + EDS.EmptyState({
            title: v.diffBusy ? '正在对比设计…' : needsSnapshot ? '尚未建立快照' :
              unchanged ? '当前设计与最近快照一致' : '尚未运行设计对比',
            description: v.diffBusy ? '' : !ctx.project.connected ? '打开 PCB，面板读取后会自动保存首个版本。' :
              needsSnapshot ? '前往版本管理，提交当前设计作为首个快照。' :
              unchanged ? '' :
              v.commits?.length === 1 ? '已建立初始快照，可与当前设计进行对比。' :
              '选择基准版本和对比版本，查看铜皮、过孔、元件与物理归因变化。',
            actionHtml: v.diffBusy ? '' : ctx.project.connected
              ? '<button type="button" class="btn btn-primary" id="wsRevEmptyRunBtn">' +
                (needsSnapshot ? '前往版本管理' : unchanged ? '重新检查' : '运行对比') + '</button>'
              : '<button type="button" class="btn btn-primary" id="wsRevEmptyConnectBtn">连接工程</button>',
          }) + '</div>'
        : '';

      panel.innerHTML =
        '<div class="ws-rev-root">' +
          '<div class="ws-rev-bar">' +
            renderPair(choices) +
            '<div class="ws-rev-group">' +
              '<div class="ws-rev-seg" role="tablist" aria-label="对比视图模式">' +
                '<button type="button" class="ws-rev-mode-btn' + (mode === 'overlay' ? ' active' : '') + '" data-rev-mode="overlay">Overlay</button>' +
                '<button type="button" class="ws-rev-mode-btn' + (mode === 'swipe' ? ' active' : '') + '" data-rev-mode="swipe">Swipe</button>' +
                '<button type="button" class="ws-rev-mode-btn' + (mode === 'blink' ? ' active' : '') + '" data-rev-mode="blink">Blink</button>' +
                '<button type="button" class="ws-rev-mode-btn' + (mode === 'side-by-side' ? ' active' : '') + '" data-rev-mode="side-by-side">Side-by-Side</button>' +
              '</div>' +
              '<div class="ws-rev-blink' + (mode === 'blink' ? ' show' : '') + '">' +
                '<button type="button" class="btn btn-xs" id="wsRevBlinkToggle">' + (state.vcs.blinkPlaying ? '暂停' : '播放') + '</button>' +
                '<input type="range" id="wsRevBlinkHz" min="0.5" max="4" step="0.5" value="' + escapeHtml(String(state.vcs.blinkHz || 1.5)) + '">' +
                '<span id="wsRevBlinkRole" class="eds-role-badge ' + (state.vcs.blinkShowHead ? 'role-b' : 'role-a') + '">' + (state.vcs.blinkShowHead ? 'B' : 'A') + '</span>' +
              '</div>' +
              '<div class="ws-rev-stepper" aria-label="ECN 变更步进">' +
                '<button type="button" class="btn btn-xs" id="wsRevStepPrev" title="上一项 ECN 变更 ([)"' + stepDisabled + '>‹</button>' +
                '<span id="wsRevStepCount" class="ws-rev-step-count">' + escapeHtml(stepText) + '</span>' +
                '<button type="button" class="btn btn-xs" id="wsRevStepNext" title="下一项 ECN 变更 (])"' + stepDisabled + '>›</button>' +
              '</div>' +
            '</div>' +
            '<div class="ws-rev-group">' +
              '<label class="ws-rev-chk" title="小于此位移阈值的元件坐标微调将被忽略">' +
                '<span>容差(mm)</span>' +
                '<input type="number" id="wsRevMoveTol" class="jlc-rules-cell-input" style="width:66px;" step="0.01" min="0" max="5" value="' + escapeHtml(String(state.vcs.moveToleranceMm != null ? state.vcs.moveToleranceMm : 0.05)) + '" />' +
              '</label>' +
              '<button type="button" class="btn btn-xs" id="wsRevFit">适配视图</button>' +
              '<button type="button" class="btn btn-xs' + (state.vcs.diffOnly ? ' active' : '') + '" id="wsRevDiffOnly">仅变更</button>' +
              '<button type="button" class="btn btn-xs' + (revUi.showLabels ? ' active' : '') + '" id="wsRevLabels">位号</button>' +
              '<button type="button" class="btn btn-xs' + (iso.active && isoTarget ? ' active' : '') + '" id="wsRevIsolateBtn" title="隔离当前选中 ECN 的网络/位号（Esc 清除）">隔离</button>' +
              '<button type="button" class="btn btn-xs' + (ruler.active ? ' active' : '') + '" id="wsRevRuler" title="点对点测距 (快捷键 M)">测距</button>' +
              '<button type="button" class="btn btn-xs ws-rev-adv-only' + (!revUi.filtersCollapsed ? ' active' : '') + '" id="wsRevToggleFilters" aria-controls="wsRevFilters" aria-expanded="' + String(!revUi.filtersCollapsed) + '" title="收起或展开图层筛选条">' + (revUi.filtersCollapsed ? '展开筛选 ▾' : '收起筛选 ▴') + '</button>' +
            '</div>' +
          '</div>' +

          '<div id="wsRevFilters" class="ws-rev-filters' + (revUi.filtersCollapsed ? ' collapsed' : '') + '">' +
            '<div class="ws-rev-chk-group">' +
              '<button type="button" class="btn btn-xs" id="wsRevLayersBtn" popovertarget="wsRevLayersPopover" title="按铜层与机械层精细筛选">图层 (<span id="wsRevLayersCount">' + visibleLayerCount + '/' + layerStats.length + '</span>) ▾</button>' +
              '<div popover="auto" id="wsRevLayersPopover" class="ws-rev-layers-pop" aria-label="图层筛选">' +
                '<div class="ws-rev-layers-pop-head">' +
                  '<span>铜层与机械层 (' + layerStats.length + ')</span>' +
                  '<div class="ws-rev-layers-pop-actions">' +
                    '<button type="button" class="btn btn-xs" id="wsRevLayersAll">全选</button>' +
                    '<button type="button" class="btn btn-xs" id="wsRevLayersNone">全不选</button>' +
                  '</div>' +
                '</div>' +
                '<div class="ws-rev-layers-pop-list">' + layerPopoverRows + '</div>' +
              '</div>' +
              quickChipsHtml +
              '<span class="ws-rev-filter-sep" aria-hidden="true"></span>' +
              kindsHtml +
              '<span id="wsRevIsolatePill" class="ws-rev-isolate-pill"' + (isoTarget ? '' : ' style="display:none"') + '>' +
                '<span id="wsRevIsolateLabel">' + (isoTarget ? escapeHtml('隔离: ' + isoTarget.label) : '') + '</span>' +
                '<button type="button" id="wsRevIsolateClear" title="清除画布隔离 (Esc)" aria-label="清除画布隔离">×</button>' +
              '</span>' +
            '</div>' +
            '<div class="ws-rev-legend">' +
              EDS.ChangeChip('added', String(counts.add)) +
              EDS.ChangeChip('removed', String(counts.rem)) +
              EDS.ChangeChip('modified', String(counts.mod)) +
              '<button type="button" class="btn btn-xs btn-ghost ws-rev-adv-only" id="wsRevHideFilters" title="收起图层筛选条" aria-label="收起图层筛选条">收起 ▴</button>' +
            '</div>' +
          '</div>' +

          '<div id="wsRevStage" class="ws-rev-stage' + (ruler.active ? ' measuring' : '') + '">' +
            '<canvas id="wsRevCanvas" class="ws-rev-canvas' + (mode === 'side-by-side' ? ' is-hidden' : '') + '"></canvas>' +
            '<div id="wsRevSplit" class="ws-rev-split' + (mode === 'side-by-side' ? ' show' : '') + '">' +
              '<div class="ws-rev-pane">' +
                '<canvas id="wsRevCanvasA" class="ws-rev-canvas"></canvas>' +
                '<span class="ws-rev-pane-tag">' + EDS.RoleBadge('A') + escapeHtml(shortRef(state.vcs.diffBaseRef)) + '</span>' +
              '</div>' +
              '<div class="ws-rev-pane">' +
                '<canvas id="wsRevCanvasB" class="ws-rev-canvas"></canvas>' +
                '<span class="ws-rev-pane-tag">' + EDS.RoleBadge('B') + escapeHtml(shortRef(state.vcs.diffHeadRef)) + '</span>' +
              '</div>' +
            '</div>' +
            '<div id="wsRevSwipeTags" class="ws-rev-swipe-tags' + (mode === 'swipe' && diff ? ' show' : '') + '">' +
              '<span class="ws-rev-pane-tag">' + EDS.RoleBadge('A') + escapeHtml(shortRef(state.vcs.diffBaseRef)) + '（左）</span>' +
              '<span class="ws-rev-pane-tag">' + EDS.RoleBadge('B') + escapeHtml(shortRef(state.vcs.diffHeadRef)) + '（右）</span>' +
            '</div>' +
            '<div id="wsRevSwipeHandle" class="ws-rev-swipe-handle' + (mode === 'swipe' && diff ? ' show' : '') + '" title="拖动对比 A 与 B">' +
              '<div class="ws-rev-swipe-knob">⇄</div>' +
            '</div>' +
            '<div id="wsRevHud" class="ws-rev-hud"></div>' +
            stageEmptyHtml +
          '</div>' +

          '<div class="ws-rev-canvas-status">' +
            '<span id="wsRevCoord">X 0.00 mm  Y 0.00 mm</span>' +
            '<span id="wsRevMeasure" class="ws-rev-measure"></span>' +
            '<span>模式 ' + escapeHtml(mode.toUpperCase()) + '</span>' +
            '<span id="wsRevZoom">缩放 100%</span>' +
          '</div>' +

          '<div id="wsRevDrawerSplitter" class="eds-splitter eds-splitter-v' + (revUi.drawerCollapsed ? ' is-hidden' : '') + '" title="拖动调整变更清单高度（双击恢复默认）"></div>' +
          '<section id="wsRevDrawer" class="ws-rev-drawer' + (revUi.drawerCollapsed ? ' collapsed' : '') + '">' +
            '<div class="ws-rev-drawer-bar">' +
              '<div class="ws-rev-tabs" role="tablist">' +
                '<button type="button" class="ws-rev-tab' + (revUi.activeTab === 'ecn' ? ' active' : '') + '" data-rev-tab="ecn">ECN 变更 (' + ecnCount + ')</button>' +
                '<button type="button" class="ws-rev-tab' + (revUi.activeTab === 'physics' ? ' active' : '') + '" data-rev-tab="physics">物理归因 (' + attrCount + ')</button>' +
                '<button type="button" class="ws-rev-tab' + (revUi.activeTab === 'bom' ? ' active' : '') + '" data-rev-tab="bom">BOM 与网表 (' + bomCount + ')</button>' +
              '</div>' +
              '<div class="ws-rev-drawer-right">' +
                '<div class="ws-rev-stepper" aria-label="ECN 抽屉步进">' +
                  '<button type="button" class="btn btn-xs" id="wsRevDrawerStepPrev" title="上一项 ECN 变更 ([)"' + stepDisabled + '>‹ 上一项</button>' +
                  '<span id="wsRevDrawerStepCount" class="ws-rev-step-count">' + escapeHtml(stepText) + '</span>' +
                  '<button type="button" class="btn btn-xs" id="wsRevDrawerStepNext" title="下一项 ECN 变更 (])"' + stepDisabled + '>下一项 ›</button>' +
                '</div>' +
                '<button type="button" class="btn btn-xs" id="wsRevToggleDrawer" aria-controls="wsRevDrawerBody" aria-expanded="' + String(!revUi.drawerCollapsed) + '">' + (revUi.drawerCollapsed ? '展开 ▴' : '收起 ▾') + '</button>' +
              '</div>' +
            '</div>' +
            '<div class="ws-rev-drawer-body" id="wsRevDrawerBody">' + drawerBodyHtml + '</div>' +
          '</section>' +
        '</div>';

      bindReviewEvents(panel, ctx, choices);
      updateRulerStatus();
      if (diff) {
        setTimeout(() => {
          if (!state.vcs.diffFocusBox) fitBbox(state.vcs.diffBoardBbox, false);
          scheduleDraw();
        }, 0);
      }
      startBlinkLoop();
    }

    function bindReviewEvents(panel, ctx, choices) {
      bindPair(panel, choices);

      const emptyRun = panel.querySelector('#wsRevEmptyRunBtn');
      if (emptyRun) emptyRun.addEventListener('click', () => runReviewDiff());
      const emptyConn = panel.querySelector('#wsRevEmptyConnectBtn');
      if (emptyConn) emptyConn.addEventListener('click', () => EDS.openConnectWizard());

      panel.querySelectorAll('[data-rev-mode]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const prevMode = state.vcs.diffMode || 'overlay';
          const nextMode = btn.getAttribute('data-rev-mode');
          state.vcs.diffMode = nextMode;
          if (state.vcs.diffMode !== 'blink') stopBlinkLoop();
          Router.refreshActive();
          if ((prevMode === 'side-by-side') !== (nextMode === 'side-by-side')) {
            requestAnimationFrame(() => {
              fitBbox(state.vcs.diffFocusBox || state.vcs.diffBoardBbox, false);
              scheduleDraw();
            });
          }
        });
      });

      const stepPrevBtns = [panel.querySelector('#wsRevStepPrev'), panel.querySelector('#wsRevDrawerStepPrev')];
      const stepNextBtns = [panel.querySelector('#wsRevStepNext'), panel.querySelector('#wsRevDrawerStepNext')];
      stepPrevBtns.forEach((b) => { if (b) b.addEventListener('click', () => stepEcn(-1)); });
      stepNextBtns.forEach((b) => { if (b) b.addEventListener('click', () => stepEcn(1)); });

      const rulerBtn = panel.querySelector('#wsRevRuler');
      if (rulerBtn) {
        rulerBtn.addEventListener('click', () => toggleRulerMode());
      }

      const isoBtn = panel.querySelector('#wsRevIsolateBtn');
      if (isoBtn) {
        isoBtn.addEventListener('click', () => {
          const iso = ensureIsolationState();
          const diff = vcsCurrentDiff();
          if (iso.active && getActiveIsolationTarget(diff)) {
            iso.active = false;
            iso.source = 'none';
          } else if (revUi.ecnQuery.trim()) {
            iso.active = true;
            iso.source = 'search';
          } else {
            iso.active = true;
            iso.source = 'ecn';
          }
          updateIsolationUi();
          scheduleDraw();
        });
      }
      const isoClear = panel.querySelector('#wsRevIsolateClear');
      if (isoClear) {
        isoClear.addEventListener('click', () => {
          const iso = ensureIsolationState();
          iso.active = false;
          iso.source = 'none';
          updateIsolationUi();
          scheduleDraw();
        });
      }

      const blinkToggle = panel.querySelector('#wsRevBlinkToggle');
      if (blinkToggle) {
        blinkToggle.addEventListener('click', () => {
          state.vcs.blinkPlaying = !state.vcs.blinkPlaying;
          blinkToggle.textContent = state.vcs.blinkPlaying ? '暂停' : '播放';
          if (state.vcs.blinkPlaying) startBlinkLoop();
          else stopBlinkLoop();
        });
      }
      const blinkHz = panel.querySelector('#wsRevBlinkHz');
      if (blinkHz) {
        blinkHz.addEventListener('input', () => {
          state.vcs.blinkHz = parseFloat(blinkHz.value) || 1.5;
        });
      }

      const moveTolInp = panel.querySelector('#wsRevMoveTol');
      if (moveTolInp) {
        moveTolInp.addEventListener('change', () => {
          const v = parseFloat(moveTolInp.value);
          if (Number.isFinite(v) && v >= 0) {
            state.vcs.moveToleranceMm = v;
            if (state.vcs.diffData && !state.vcs.diffBusy) {
              runReviewDiff();
            }
          }
        });
      }
      const fitBtn = panel.querySelector('#wsRevFit');
      if (fitBtn) {
        fitBtn.addEventListener('click', () => {
          state.vcs.diffFocusBox = null;
          fitBbox(state.vcs.diffBoardBbox, true);
          scheduleDraw();
        });
      }
      const diffOnlyBtn = panel.querySelector('#wsRevDiffOnly');
      if (diffOnlyBtn) {
        diffOnlyBtn.addEventListener('click', () => {
          state.vcs.diffOnly = !state.vcs.diffOnly;
          diffOnlyBtn.classList.toggle('active', state.vcs.diffOnly);
          scheduleDraw();
        });
      }
      const labelsBtn = panel.querySelector('#wsRevLabels');
      if (labelsBtn) {
        labelsBtn.addEventListener('click', () => {
          revUi.showLabels = !revUi.showLabels;
          labelsBtn.classList.toggle('active', revUi.showLabels);
          scheduleDraw();
        });
      }

      const syncLayerFilterDom = () => {
        const f = ensureFiltersState();
        const inputs = panel.querySelectorAll('[data-rev-layer]');
        let vis = 0;
        inputs.forEach((inp) => {
          if (!(inp instanceof HTMLInputElement)) return;
          const lyr = inp.getAttribute('data-rev-layer') || '';
          const on = f.layers[lyr] !== false;
          inp.checked = on;
          if (on) vis++;
        });
        panel.querySelectorAll('[data-rev-layer-chip]').forEach((chip) => {
          const lyr = chip.getAttribute('data-rev-layer-chip') || '';
          const on = f.layers[lyr] !== false;
          chip.classList.toggle('active', on);
          chip.setAttribute('aria-pressed', String(on));
        });
        const cntEl = panel.querySelector('#wsRevLayersCount');
        if (cntEl) cntEl.textContent = vis + '/' + inputs.length;
      };

      const layersTrigger = panel.querySelector('#wsRevLayersBtn');
      const layersPop = panel.querySelector('#wsRevLayersPopover');
      if (layersTrigger && layersPop) {
        let popFrame = 0;
        layersPop.addEventListener('beforetoggle', (ev) => {
          cancelAnimationFrame(popFrame);
          if (ev.newState !== 'open') return;
          layersPop.style.visibility = 'hidden';
          popFrame = requestAnimationFrame(() => {
            if (!layersPop.matches(':popover-open')) return;
            const rect = layersTrigger.getBoundingClientRect();
            const popRect = layersPop.getBoundingClientRect();
            layersPop.style.left = Math.max(4, Math.min(rect.left, window.innerWidth - popRect.width - 4)) + 'px';
            layersPop.style.top = Math.max(4, Math.min(rect.bottom + 4, window.innerHeight - popRect.height - 4)) + 'px';
            layersPop.style.visibility = '';
          });
        });
      }

      panel.querySelectorAll('[data-rev-layer]').forEach((inp) => {
        inp.addEventListener('change', () => {
          if (!(inp instanceof HTMLInputElement)) return;
          const lyr = inp.getAttribute('data-rev-layer');
          if (!lyr) return;
          const f = ensureFiltersState();
          f.layers[lyr] = Boolean(inp.checked);
          syncLayerFilterDom();
          scheduleDraw();
        });
      });

      panel.querySelectorAll('[data-rev-layer-chip]').forEach((chip) => {
        chip.addEventListener('click', () => {
          const lyr = chip.getAttribute('data-rev-layer-chip');
          if (!lyr) return;
          const f = ensureFiltersState();
          f.layers[lyr] = !(f.layers[lyr] !== false);
          syncLayerFilterDom();
          scheduleDraw();
        });
      });

      const layersAllBtn = panel.querySelector('#wsRevLayersAll');
      if (layersAllBtn) {
        layersAllBtn.addEventListener('click', () => {
          const f = ensureFiltersState();
          panel.querySelectorAll('[data-rev-layer]').forEach((inp) => {
            const lyr = inp.getAttribute('data-rev-layer');
            if (lyr) f.layers[lyr] = true;
          });
          syncLayerFilterDom();
          scheduleDraw();
        });
      }

      const layersNoneBtn = panel.querySelector('#wsRevLayersNone');
      if (layersNoneBtn) {
        layersNoneBtn.addEventListener('click', () => {
          const f = ensureFiltersState();
          panel.querySelectorAll('[data-rev-layer]').forEach((inp) => {
            const lyr = inp.getAttribute('data-rev-layer');
            if (lyr) f.layers[lyr] = false;
          });
          syncLayerFilterDom();
          scheduleDraw();
        });
      }

      panel.querySelectorAll('[data-rev-kind]').forEach((inp) => {
        inp.addEventListener('change', () => {
          if (!(inp instanceof HTMLInputElement)) return;
          const k = inp.getAttribute('data-rev-kind');
          if (!k) return;
          const f = ensureFiltersState();
          f.kinds[k] = Boolean(inp.checked);
          scheduleDraw();
        });
      });

      // Filters collapse (Advanced mode) & Standard mode options toggle canvas refit
      const setFiltersCollapsed = (collapsed) => {
        revUi.filtersCollapsed = Boolean(collapsed);
        const fBar = panel.querySelector('#wsRevFilters');
        if (fBar) fBar.classList.toggle('collapsed', revUi.filtersCollapsed);
        const fBtn = panel.querySelector('#wsRevToggleFilters');
        if (fBtn) {
          fBtn.classList.toggle('active', !revUi.filtersCollapsed);
          fBtn.setAttribute('aria-expanded', String(!revUi.filtersCollapsed));
          fBtn.textContent = revUi.filtersCollapsed ? '展开筛选 ▾' : '收起筛选 ▴';
        }
        refitAndDrawCanvas();
      };
      const toggleFiltersBtn = panel.querySelector('#wsRevToggleFilters');
      if (toggleFiltersBtn) {
        toggleFiltersBtn.addEventListener('click', () => setFiltersCollapsed(!revUi.filtersCollapsed));
      }
      const hideFiltersBtn = panel.querySelector('#wsRevHideFilters');
      if (hideFiltersBtn) {
        hideFiltersBtn.addEventListener('click', () => setFiltersCollapsed(true));
      }
      const rootEl = panel.querySelector('.ws-rev-root');
      if (rootEl) {
        rootEl.addEventListener('click', (ev) => {
          if (ev.target && ev.target.closest('#wbReviewOptions')) {
            refitAndDrawCanvas();
          }
        });
      }

      // Drawer tabs, vertical splitter & collapse
      panel.querySelectorAll('[data-rev-tab]').forEach((btn) => {
        btn.addEventListener('click', () => {
          revUi.activeTab = btn.getAttribute('data-rev-tab');
          revUi.drawerCollapsed = false;
          Router.refreshActive();
        });
      });
      const drawerSplitterEl = panel.querySelector('#wsRevDrawerSplitter');
      const drawerBodyEl = panel.querySelector('#wsRevDrawerBody');
      if (drawerSplitterEl && drawerBodyEl && typeof EDS !== 'undefined' && EDS && typeof EDS.attachSplitter === 'function') {
        revUi.drawerSplitter = EDS.attachSplitter(drawerSplitterEl, {
          direction: 'vertical',
          targetEl: drawerBodyEl,
          sizeEl: drawerBodyEl,
          cssVar: '--ws-rev-drawer-h',
          invert: true,
          min: 96,
          max: () => Math.max(200, Math.floor(((rootEl && rootEl.clientHeight) || 600) * 0.55)),
          storageKey: 'eds.split.reviewDrawer',
          onResize: () => scheduleDraw(),
        });
      }
      const toggleDrawer = panel.querySelector('#wsRevToggleDrawer');
      if (toggleDrawer) {
        toggleDrawer.addEventListener('click', () => {
          revUi.drawerCollapsed = !revUi.drawerCollapsed;
          const dr = panel.querySelector('#wsRevDrawer');
          if (dr) dr.classList.toggle('collapsed', revUi.drawerCollapsed);
          if (drawerSplitterEl) drawerSplitterEl.classList.toggle('is-hidden', revUi.drawerCollapsed);
          toggleDrawer.setAttribute('aria-expanded', String(!revUi.drawerCollapsed));
          toggleDrawer.textContent = revUi.drawerCollapsed ? '展开 ▴' : '收起 ▾';
          refitAndDrawCanvas();
        });
      }

      bindDrawerBodyEvents(panel);
      bindCanvasInteraction(panel);
    }

    const boundDrawers = new WeakSet();
    function bindDrawerBodyEvents(panel) {
      const body = panel.querySelector('#wsRevDrawerBody');
      if (!body || boundDrawers.has(body)) return;
      boundDrawers.add(body);
      let timer;
      body.addEventListener('input', ev => {
        const input = ev.target;
        if (input.id !== 'wsRevEcnSearch') return;
        revUi.ecnQuery = input.value;
        clearTimeout(timer);
        const diff = vcsCurrentDiff();
        timer = setTimeout(() => {
          if (!diff || diff !== state.vcs.diffData || !input.isConnected || !body.contains(input)) return;
          const focus = document.activeElement === input;
          const start = input.selectionStart, end = input.selectionEnd;
          body.innerHTML = renderEcnDrawerHtml(diff);
          updateEcnStepperUi();
          updateIsolationUi();
          if (ensureIsolationState().active && ensureIsolationState().source === 'search') {
            scheduleDraw();
          }
          const next = body.querySelector('#wsRevEcnSearch');
          if (focus && next) { next.focus(); next.setSelectionRange(start, end); }
        }, 120);
      });
      body.addEventListener('click', ev => {
        const el = ev.target.closest('#wsRevIsolateSearch,[data-ecn-sev],[data-open-physics],[data-cause-ecn],tr[data-ecn-id],tr[data-bom-ref]');
        if (!el || !body.contains(el)) return;
        const diff = vcsCurrentDiff();
        if (el.id === 'wsRevIsolateSearch') {
          const iso = ensureIsolationState();
          if (iso.active && iso.source === 'search') {
            iso.active = false;
            iso.source = 'none';
          } else {
            iso.active = true;
            iso.source = revUi.ecnQuery.trim() ? 'search' : 'ecn';
          }
          updateIsolationUi();
          scheduleDraw();
        } else if (el.hasAttribute('data-ecn-sev')) {
          clearTimeout(timer);
          state.vcs.ecnSevFilter = el.getAttribute('data-ecn-sev');
          if (diff) body.innerHTML = renderEcnDrawerHtml(diff);
          updateEcnStepperUi();
        } else if (el.hasAttribute('data-open-physics')) {
          ev.stopPropagation();
          const attr = diff?.physics_attribution?.[Number(el.getAttribute('data-open-physics'))];
          if (attr) navigateToPhysicsAttribution(attr);
        } else if (el.hasAttribute('data-cause-ecn')) {
          ev.stopPropagation();
          selectEcnById(el.getAttribute('data-cause-ecn'), true);
        } else if (el.hasAttribute('data-ecn-id')) {
          selectEcnById(el.getAttribute('data-ecn-id'), true);
        } else resolveDeepSelect(el.getAttribute('data-bom-ref'));
      });
    }

    function bindCanvasInteraction(panel) {
      const cv = panel.querySelector('#wsRevCanvas');
      const stage = panel.querySelector('#wsRevStage');
      const hud = panel.querySelector('#wsRevHud');
      const coordEl = panel.querySelector('#wsRevCoord');
      const swipeHandle = panel.querySelector('#wsRevSwipeHandle');
      revUi.stageObserver?.disconnect();
      if (!cv || !stage) return;
      // Opening the inspector or the comparison settings resizes the drawing
      // without resizing the window. Keep the pixel grid and hit testing aligned.
      if (typeof ResizeObserver !== 'undefined') {
        revUi.stageObserver = new ResizeObserver(scheduleDraw);
        revUi.stageObserver.observe(stage);
      }

      const reviewControls = () => (
        typeof getCanvasControls === 'function'
          ? getCanvasControls()
          : { leftDrag: 'pan', middleDrag: 'pan', middleClick: 'fit_view', rightDrag: 'pan', rightClick: 'clear_selection', sideBackClick: 'view_back', sideForwardClick: 'view_forward' }
      );
      const revHistory = [];
      let revHistIdx = -1;
      const pushRevHist = () => {
        const c = state.vcs && state.vcs.diffCam;
        if (!c || !Number.isFinite(c.scale)) return;
        const snap = { ox: c.ox, oy: c.oy, scale: c.scale };
        const cur = revHistory[revHistIdx];
        if (cur && Math.abs(cur.ox - snap.ox) < 0.5 && Math.abs(cur.oy - snap.oy) < 0.5 && Math.abs(cur.scale - snap.scale) / Math.max(cur.scale, 1e-6) < 0.01) return;
        if (revHistIdx < revHistory.length - 1) revHistory.splice(revHistIdx + 1);
        revHistory.push(snap);
        if (revHistory.length > 32) revHistory.shift();
        revHistIdx = revHistory.length - 1;
      };
      const navRevHist = (delta) => {
        const next = revHistIdx + (delta < 0 ? -1 : 1);
        if (next < 0 || next >= revHistory.length) return;
        revHistIdx = next;
        const snap = revHistory[next];
        state.vcs.diffTargetCam = null;
        state.vcs.diffCam.ox = snap.ox;
        state.vcs.diffCam.oy = snap.oy;
        state.vcs.diffCam.scale = snap.scale;
        scheduleDraw();
      };
      const runRevAuxAction = (action) => {
        if (!action || action === 'none') return;
        if (action === 'fit_view') {
          pushRevHist();
          state.vcs.diffFocusBox = null;
          fitBbox(state.vcs.diffBoardBbox, true);
          scheduleDraw();
          pushRevHist();
        } else if (action === 'view_back') {
          navRevHist(-1);
        } else if (action === 'view_forward') {
          navRevHist(1);
        } else if (action === 'clear_selection') {
          if (typeof AppStore !== 'undefined' && AppStore.clearSelection) AppStore.clearSelection('review');
          scheduleDraw();
        }
      };

      let revActiveBtn = -1;
      const bindSingleCanvas = (targetCv) => {
        targetCv.addEventListener('mousedown', (ev) => {
          if (!state.vcs.diffData) return;
          if (ev.button === 1 || ev.button === 3 || ev.button === 4) ev.preventDefault();
          const ctrl = reviewControls();
          revActiveBtn = ev.button;
          revUi.dragMoved = false;
          const isPanBtn = (ev.button === 0 && ctrl.leftDrag === 'pan')
            || (ev.button === 1 && ctrl.middleDrag === 'pan')
            || (ev.button === 2 && ctrl.rightDrag === 'pan');
          if (!isPanBtn) return;
          pushRevHist();
          revUi.dragging = true;
          state.vcs.diffTargetCam = null;
          stage.classList.add('dragging');
          revUi.dragStart = {
            x: ev.clientX,
            y: ev.clientY,
            ox: state.vcs.diffCam.ox,
            oy: state.vcs.diffCam.oy,
          };
        });
        targetCv.addEventListener('mouseup', (ev) => {
          if (ev.button === 3 || ev.button === 4) ev.preventDefault();
          const btn = revActiveBtn;
          revActiveBtn = -1;
          if (revUi.dragMoved) {
            pushRevHist();
            return;
          }
          if (btn >= 1 && ev.button === btn) {
            const ctrl = reviewControls();
            const act = btn === 1 ? ctrl.middleClick
              : btn === 2 ? ctrl.rightClick
              : btn === 3 ? ctrl.sideBackClick
              : btn === 4 ? ctrl.sideForwardClick : 'none';
            runRevAuxAction(act);
          }
        });
        targetCv.addEventListener('auxclick', (ev) => {
          if (ev.button === 1 || ev.button === 3 || ev.button === 4) ev.preventDefault();
        });
        targetCv.addEventListener('contextmenu', (ev) => {
          const ctrl = reviewControls();
          if (ctrl.rightDrag !== 'none' || ctrl.rightClick !== 'none') ev.preventDefault();
        });

        targetCv.addEventListener('mousemove', (ev) => {
          const diff = vcsCurrentDiff();
          if (!diff) return;
          const rect = targetCv.getBoundingClientRect();
          const stageRect = stage.getBoundingClientRect();
          const sx = ev.clientX - rect.left;
          const sy = ev.clientY - rect.top;
          if (revUi.dragging) {
            const dx = ev.clientX - revUi.dragStart.x;
            const dy = ev.clientY - revUi.dragStart.y;
            if (Math.abs(dx) > 3 || Math.abs(dy) > 3) revUi.dragMoved = true;
            state.vcs.diffCam.ox = revUi.dragStart.ox + dx;
            state.vcs.diffCam.oy = revUi.dragStart.oy - dy;
            scheduleDraw();
          }
          const [wx, wy] = screenToWorld(sx, sy, rect.height);
          state.vcs.diffCursorWorld = [wx, wy];
          if (coordEl) coordEl.textContent = 'X ' + wx.toFixed(2) + ' mm  Y ' + wy.toFixed(2) + ' mm';

          const ruler = ensureRulerState();
          if (ruler.active) {
            ruler.snapPoint = findSnapPoint(diff, wx, wy);
            updateRulerStatus();
            scheduleDraw();
          } else if ((state.vcs.diffMode || 'overlay') === 'side-by-side') {
            scheduleDraw();
          }

          if (hud) {
            const hit = (!revUi.dragging && !ruler.active) ? hitTestCanvas(wx, wy) : null;
            if (hit) {
              if (hit.kind === 'ecn') {
                hud.innerHTML = '<strong>' + escapeHtml(hit.item.id + ' · ' + hit.item.title) + '</strong>' +
                  '<div class="ws-rev-hud-sub">' + escapeHtml(hit.item.detail) + '</div>';
              } else {
                hud.innerHTML = '<strong>' + escapeHtml(hit.item.refdes + ' (' + (hit.item.value || '—') + ')') + '</strong>' +
                  '<div class="ws-rev-hud-sub">' + escapeHtml(hit.item.layer || '') + '</div>';
              }
              const stageX = ev.clientX - stageRect.left;
              const stageY = ev.clientY - stageRect.top;
              hud.style.left = Math.min(Math.max(8, stageRect.width - 268), stageX + 12) + 'px';
              hud.style.top = Math.max(8, stageY - 8) + 'px';
              hud.classList.add('show');
            } else {
              hud.classList.remove('show');
            }
          }
        });

        targetCv.addEventListener('mouseleave', () => {
          state.vcs.diffCursorWorld = null;
          if (hud) hud.classList.remove('show');
          if ((state.vcs.diffMode || 'overlay') === 'side-by-side' || ensureRulerState().active) {
            scheduleDraw();
          }
        });

        targetCv.addEventListener('click', (ev) => {
          const diff = vcsCurrentDiff();
          if (revUi.dragMoved || !diff) return;
          const rect = targetCv.getBoundingClientRect();
          const [wx, wy] = screenToWorld(ev.clientX - rect.left, ev.clientY - rect.top, rect.height);
          const ruler = ensureRulerState();
          if (ruler.active) {
            const snapped = findSnapPoint(diff, wx, wy);
            const pt = snapped || { x: wx, y: wy };
            if (!ruler.p1 || (ruler.p1 && ruler.p2)) {
              ruler.p1 = pt;
              ruler.p2 = null;
            } else {
              ruler.p2 = pt;
            }
            updateRulerStatus();
            scheduleDraw();
            return;
          }
          const hit = hitTestCanvas(wx, wy);
          if (hit && hit.kind === 'ecn') {
            selectEcnById(hit.item.id, false);
          } else if (hit && hit.kind === 'comp') {
            resolveDeepSelect(hit.item.refdes);
          }
        });

        targetCv.addEventListener('wheel', (ev) => {
          if (!state.vcs.diffData) return;
          ev.preventDefault();
          state.vcs.diffTargetCam = null;
          const rect = targetCv.getBoundingClientRect();
          const sx = ev.clientX - rect.left;
          const sy = ev.clientY - rect.top;
          const [wx, wy] = screenToWorld(sx, sy, rect.height);
          const factor = ev.deltaY < 0 ? 1.16 : 1 / 1.16;
          const nextScale = Math.max(0.4, Math.min(240, state.vcs.diffCam.scale * factor));
          state.vcs.diffCam.scale = nextScale;
          state.vcs.diffCam.ox = sx - wx * nextScale;
          state.vcs.diffCam.oy = (rect.height - sy) - wy * nextScale;
          scheduleDraw();
        }, { passive: false });
      };

      const cvA = panel.querySelector('#wsRevCanvasA');
      const cvB = panel.querySelector('#wsRevCanvasB');
      [cv, cvA, cvB].filter(Boolean).forEach(bindSingleCanvas);

      if (swipeHandle) {
        swipeHandle.addEventListener('mousedown', (ev) => {
          ev.stopPropagation();
          revUi.swipeDragging = true;
        });
      }
    }

    // Global mouseup/mousemove & theme/vcs bus hooks (registered once)
    window.addEventListener('mouseup', () => {
      revUi.dragging = false;
      revUi.swipeDragging = false;
      const stage = revUi.panel && revUi.panel.querySelector('#wsRevStage');
      if (stage) stage.classList.remove('dragging');
    });
    window.addEventListener('mousemove', (ev) => {
      if (!revUi.swipeDragging || !revUi.panel) return;
      const stage = revUi.panel.querySelector('#wsRevStage');
      if (!stage) return;
      const rect = stage.getBoundingClientRect();
      state.vcs.swipeFrac = Math.max(0.05, Math.min(0.95, (ev.clientX - rect.left) / Math.max(rect.width, 1)));
      scheduleDraw();
    });

    // Review-scoped keyboard shortcuts ([ / ] ECN step, M ruler, Escape clear ruler/isolation)
    document.addEventListener('keydown', (ev) => {
      if (Router.current() !== 'review') return;
      if (ev.defaultPrevented || ev.isComposing || ev.altKey || ev.ctrlKey || ev.metaKey) return;
      if ((ev.target instanceof HTMLElement && ev.target.isContentEditable) ||
          (ev.target instanceof Element && ev.target.closest('input, textarea, select, [role="textbox"]'))) {
        return;
      }
      if (ev.key === 'Escape') {
        const confirmBd = $('edsConfirmBackdrop');
        const connectBd = $('edsConnectBackdrop');
        if ((confirmBd && confirmBd.classList.contains('open')) ||
            (connectBd && connectBd.classList.contains('open'))) {
          return;
        }
        try {
          if (document.querySelector(':popover-open')) return;
        } catch (_e) {
          // Ignore environments without :popover-open selector support
        }
        const ruler = ensureRulerState();
        if (ruler.active || ruler.p1 || ruler.p2) {
          ev.preventDefault();
          toggleRulerMode(false);
          return;
        }
        const iso = ensureIsolationState();
        if (iso.active) {
          ev.preventDefault();
          iso.active = false;
          iso.source = 'none';
          updateIsolationUi();
          scheduleDraw();
        }
        return;
      }
      if (ev.key === '[') {
        ev.preventDefault();
        stepEcn(-1);
      } else if (ev.key === ']') {
        ev.preventDefault();
        stepEcn(1);
      } else if (ev.key === 'm' || ev.key === 'M') {
        ev.preventDefault();
        toggleRulerMode();
      }
    });

    Bus.on('theme', () => {
      revUi.tokens = readReviewTokens();
      if (Router.current() === 'review') scheduleDraw();
    });

    Bus.on('vcs:updated', (ev) => {
      if (Router.current() !== 'review') return;
      const reason = ev && ev.reason;
      const invalidated = ev?.diffChanged || reason === 'diff-invalidated';
      if (invalidated) revUi.selectedEcnId = null;
      if (invalidated || reason === 'refresh-end' || reason === 'diff-end' || reason === 'diff-start') {
        Router.refreshActive();
      } else {
        Router.updateToolbar();
        Router.updateBadges();
      }
    });

    if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
      EpConfigBus.registerHandler('review', ['design_rules', 'layout_limits', 'power_intent', 'vcs_diff'], () => {
        if (state.vcs.diffData && !state.vcs.diffBusy) {
          runReviewDiff();
        }
      });
    }

    Router.register('review', {
      title: '设计审查',
      getSubtitle(ctx) {
        if (!ctx.project.connected) return '连接工程后进行 2D 几何 Diff 与物理归因审查';
        const diff = vcsCurrentDiff();
        if (diff) {
          const sum = diff.summary || {};
          return 'A ' + shortRef(state.vcs.diffBaseRef) + ' → B ' + shortRef(state.vcs.diffHeadRef) +
            ' · ' + (sum.total_changes || 0) + ' 项变更';
        }
        return '查看 PCB 设计变更';
      },
      getPrimaryAction(ctx) {
        if (!ctx.project.connected) {
          return {
            label: '选择对比基线',
            title: '请先连接工程并选择对比基线',
            onClick: () => EDS.openConnectWizard(),
          };
        }
        if (state.vcs.diffBusy) {
          return { label: '运行对比', busy: true };
        }
        if (!state.vcs.headCommit && !state.vcs.commits?.length && !state.vcs.statusBusy) {
          return { label: '前往版本管理', onClick: () => Router.navigate('versions') };
        }
        if (!state.vcs.diffBaseRef || !state.vcs.diffHeadRef) {
          return {
            label: '选择对比基线',
            title: '在上方下拉框中选择基线 A 与目标版本 B',
            onClick: () => {
              const sel = revUi.panel && revUi.panel.querySelector('#wsRevBaseSel');
              if (sel) sel.focus();
            },
          };
        }
        if (!isDiffCurrent()) {
          return {
            label: '运行对比',
            title: '运行 2D 几何、BOM、网表与物理归因对比',
            onClick: () => runReviewDiff(),
          };
        }
        return {
          label: '导出 ECN',
          title: '导出 ECN 变更表 CSV',
          onClick: () => exportEcnCsv(),
        };
      },
      renderSecondaryActions(slot, ctx) {
        if (!ctx.project.connected) return;
        if (isDiffCurrent() && !state.vcs.diffBusy) {
          const btnRerun = document.createElement('button');
          btnRerun.type = 'button';
          btnRerun.className = 'btn btn-xs';
          btnRerun.textContent = '重新对比';
          btnRerun.disabled = Boolean(state.vcs.diffBusy);
          btnRerun.addEventListener('click', () => runReviewDiff());
          slot.appendChild(btnRerun);

          const btnHtml = document.createElement('button');
          btnHtml.type = 'button';
          btnHtml.className = 'btn btn-xs';
          btnHtml.textContent = state.vcs.diffExportBusy ? '导出中…' : '导出离线报告';
          btnHtml.disabled = Boolean(state.vcs.diffExportBusy);
          btnHtml.addEventListener('click', () => vcsExportVisualDiffHtml());
          slot.appendChild(btnHtml);
        } else {
          const btnRef = document.createElement('button');
          btnRef.type = 'button';
          btnRef.className = 'btn btn-xs';
          btnRef.textContent = '刷新版本';
          btnRef.disabled = Boolean(state.vcs.statusBusy);
          btnRef.addEventListener('click', () => vcsRefreshAll());
          slot.appendChild(btnRef);
        }
      },
      getBadge() {
        const diff = vcsCurrentDiff();
        if (!diff) return null;
        const sum = diff.summary || {};
        const rc = sum.risk_counts || {};
        if ((rc.critical || 0) > 0) return { text: String(rc.critical), level: 'fail' };
        if ((sum.total_changes || 0) > 0) {
          return { text: String(sum.total_changes), level: (rc.high || 0) > 0 ? 'warn' : 'info' };
        }
        return { text: '✓', level: 'pass' };
      },
      render: renderReviewWorkspace,
      renderInspector: renderReviewInspector,
      bindInspector: bindReviewInspector,
      unmount() {
        stopBlinkLoop();
        revUi.drawerSplitter?.destroy?.();
        revUi.drawerSplitter = null;
        revUi.stageObserver?.disconnect();
        if (revUi.rafId != null) {
          cancelAnimationFrame(revUi.rafId);
          revUi.rafId = null;
        }
      },
    });
  })();
