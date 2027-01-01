  const TopologyWorkbench = (() => {
    /** @param {Event} event @param {string} selector */
    function closestControl(event, selector) {
      const match = event.target instanceof Element ? event.target.closest(selector) : null;
      return match instanceof HTMLElement ? match : null;
    }

    let graph, opened = false, data, source, currentToken, generation = 0, extracting = false, exporting = false;
    /** @type {(nodeId?: string, opts?: { returnFocus?: HTMLElement | null }) => void} */
    let openStyleEditor = () => {};
    let viewNodes = [], viewEdges = [], directory = false;
    let mode = 'all', selection, rows = [], query = null, results = [];
    let focusItem = null, layers, center = '';
    let queryCollapsed = false, pathsCollapsed = false;
    const panel = $('topologyWorkbenchPanel');
    const narrow = matchMedia('(max-width: 959px)');
    const standardView = () => typeof WorkspaceLayout !== 'undefined' && WorkspaceLayout.standard();
    const esc = escapeHtml;
    const list = values => values.map(v => esc(String(v))).join('、') || '—';
    const unique = values => [...new Set(values.filter(Boolean))];
    const domains = { all:'级联通路', power:'电源轨', data:'数据通路', clock:'时钟分支', query:'寻路结果' };
    const directions = { input:'输入', output:'输出', bidirectional:'双向', passive:'无源', power_in:'受电', power_out:'供电', ground:'地' };
    const exports = { md:'Md', csv:'Csv', json:'Json' };
    const request = (payload, opts) => bridgeRequest('/api/v1/topology/extract', 'POST', payload, Object.assign({ timeoutMs:60000 }, opts || {}));
    const passSeries = () => $('chkTopoPassSeries').checked;
    const defaultRadiusMm = 10;
    let findAfterExtract = false, pendingFind = null;

    function radiusMm() {
      const field = /** @type {HTMLInputElement} */ ($('topoDecapRadiusMm'));
      if (field?.validity?.badInput) return NaN;
      return field?.value?.trim() ? Number(field.value) : defaultRadiusMm;
    }
    function radiusChanged() {
      return radiusMm() !== (data?.decap_proximity_mm ?? defaultRadiusMm);
    }
    const EXPORT_GUARD_KEY = 'topology.export';
    /** @returns {HTMLButtonElement[]} */
    function exportMenuButtons() {
      const out = [];
      for (const id of Object.values(exports)) {
        const el = /** @type {HTMLButtonElement | null} */ ($('btnTopoExport' + id));
        if (el) out.push(el);
      }
      return out;
    }
    function updateExport() {
      const btn = $('btnTopoExport');
      if (!btn) return;
      const waiting = extracting || pendingFind === generation;
      const changed = radiusChanged();
      const disabled = !data || waiting || changed || exporting;
      btn.disabled = disabled;
      if (exporting) {
        btn.setAttribute('aria-busy', 'true');
      } else {
        btn.removeAttribute('aria-busy');
      }
      btn.title = exporting ? '正在导出拓扑报告…' :
        !data ? '请先点击「解析板级拓扑」生成拓扑后再导出' :
        waiting ? '拓扑解析与寻路完成后可导出' : changed ? '请按新的去耦邻近半径重新解析' :
          '导出拓扑报告（Markdown / CSV / JSON）';
      btn.setAttribute('aria-label', btn.disabled ? btn.title : '导出拓扑报告');
      for (const item of exportMenuButtons()) {
        item.disabled = disabled;
        if (exporting) {
          item.setAttribute('aria-busy', 'true');
        } else {
          item.removeAttribute('aria-busy');
        }
      }
    }
    function createTopoCombobox(inputId, listId, toggleId, onValueChange) {
      let options = [];
      let filtered = [];
      let openState = false;
      let showingAll = false;
      let activeIndex = -1;

      const getInput = () => /** @type {HTMLInputElement | null} */ ($(inputId));
      const getList = () => $(listId);
      const getToggle = () => $(toggleId);

      function renderList(filterText) {
        const listEl = getList();
        const inputEl = getInput();
        if (!listEl || !inputEl) return;
        const q = String(filterText || '').trim().toLowerCase();
        filtered = q
          ? options.filter(opt =>
              opt.value.toLowerCase().includes(q) ||
              (opt.meta && opt.meta.toLowerCase().includes(q)))
          : options.slice();
        if (activeIndex >= filtered.length) activeIndex = filtered.length - 1;
        const curVal = inputEl.value.trim();
        if (filtered.length === 0) {
          listEl.innerHTML = '<div class="topo-combo-empty">无匹配候选项</div>';
          return;
        }
        listEl.innerHTML = filtered.slice(0, 120).map((opt, idx) =>
          '<button type="button" class="topo-combo-item' + (idx === activeIndex ? ' is-active' : '') +
          '" role="option" data-combo-idx="' + idx + '" aria-selected="' + String(opt.value === curVal) + '">' +
            '<span>' + esc(opt.label) + '</span>' +
            (opt.meta ? '<span class="topo-combo-item-meta">' + esc(opt.meta) + '</span>' : '') +
          '</button>'
        ).join('');
      }

      function openMenu(showAll = false) {
        const inputEl = getInput();
        const listEl = getList();
        const toggleEl = getToggle();
        if (!inputEl || !listEl || options.length === 0) return;
        openState = true;
        showingAll = Boolean(showAll);
        activeIndex = -1;
        renderList(showingAll ? '' : inputEl.value);
        listEl.hidden = false;
        inputEl.setAttribute('aria-expanded', 'true');
        if (toggleEl) toggleEl.setAttribute('aria-expanded', 'true');
      }

      function closeMenu() {
        const inputEl = getInput();
        const listEl = getList();
        const toggleEl = getToggle();
        openState = false;
        activeIndex = -1;
        if (listEl) listEl.hidden = true;
        if (inputEl) inputEl.setAttribute('aria-expanded', 'false');
        if (toggleEl) toggleEl.setAttribute('aria-expanded', 'false');
      }

      function selectOption(opt) {
        const inputEl = getInput();
        if (!inputEl || !opt) return;
        inputEl.value = opt.value;
        closeMenu();
        if (typeof onValueChange === 'function') onValueChange(opt.value);
      }

      function bindEvents() {
        const inputEl = getInput();
        const listEl = getList();
        const toggleEl = getToggle();
        if (!inputEl || !listEl) return;
        inputEl.addEventListener('focus', () => openMenu(true));
        inputEl.addEventListener('click', () => openMenu(true));
        inputEl.addEventListener('input', () => {
          if (typeof onValueChange === 'function') onValueChange(inputEl.value);
          if (options.length > 0) {
            openState = true;
            showingAll = false;
            activeIndex = -1;
            renderList(inputEl.value);
            listEl.hidden = false;
            inputEl.setAttribute('aria-expanded', 'true');
            if (toggleEl) toggleEl.setAttribute('aria-expanded', 'true');
          }
        });
        inputEl.addEventListener('keydown', ev => {
          if (ev.key === 'ArrowDown') {
            ev.preventDefault();
            if (!openState) { openMenu(true); activeIndex = 0; renderList(''); return; }
            if (filtered.length > 0) {
              activeIndex = (activeIndex + 1) % Math.min(filtered.length, 120);
              renderList(showingAll ? '' : inputEl.value);
            }
          } else if (ev.key === 'ArrowUp') {
            ev.preventDefault();
            if (!openState) { openMenu(true); return; }
            const len = Math.min(filtered.length, 120);
            if (len > 0) {
              activeIndex = activeIndex <= 0 ? len - 1 : activeIndex - 1;
              renderList(showingAll ? '' : inputEl.value);
            }
          } else if (ev.key === 'Enter' && openState && activeIndex >= 0 && filtered[activeIndex]) {
            ev.preventDefault();
            selectOption(filtered[activeIndex]);
          } else if (ev.key === 'Escape' && openState) {
            ev.preventDefault();
            closeMenu();
          }
        });
        if (toggleEl) {
          toggleEl.addEventListener('mousedown', ev => ev.preventDefault());
          toggleEl.addEventListener('click', ev => {
            ev.stopPropagation();
            if (openState) closeMenu();
            else { inputEl.focus(); openMenu(true); }
          });
        }
        listEl.addEventListener('mousedown', ev => ev.preventDefault());
        listEl.addEventListener('click', ev => {
          const item = closestControl(ev, '[data-combo-idx]');
          if (!item) return;
          const opt = filtered[Number(item.dataset.comboIdx)];
          if (opt) selectOption(opt);
        });
        document.addEventListener('click', ev => {
          if (!openState) return;
          const wrap = inputEl.closest('.topo-combo');
          if (wrap && ev.target instanceof Node && !wrap.contains(ev.target)) closeMenu();
        });
      }

      return {
        bind: bindEvents,
        setOptions(nextOpts) {
          options = Array.isArray(nextOpts) ? nextOpts : [];
          if (openState) renderList(getInput()?.value || '');
        },
        open: openMenu,
        close: closeMenu,
      };
    }

    function syncFindButton() {
      const btn = /** @type {HTMLButtonElement | null} */ ($('btnTopoFind'));
      if (!btn) return;
      const busy = extracting || pendingFind === generation;
      const fromVal = ($('topoFromSelect')?.value || '').trim();
      const toVal = ($('topoToSelect')?.value || '').trim();
      btn.textContent = pendingFind === generation ? '查找中…' : '查找通路';
      btn.disabled = !data || busy || !fromVal || !toVal;
      btn.title = !data
        ? '解析板级拓扑后可查找通路'
        : busy
          ? '正在解析或查找通路…'
          : (!fromVal || !toVal ? '请先选择起点和终点' : '查找从起点到终点的连通路径');
    }

    const fromCombo = createTopoCombobox('topoFromSelect', 'topoFromList', 'btnTopoFromToggle', () => {
      syncFindButton();
      updateQuerySummary();
    });
    const toCombo = createTopoCombobox('topoToSelect', 'topoToList', 'btnTopoToToggle', () => {
      syncFindButton();
      updateQuerySummary();
    });

    function setExtracting(active) {
      extracting = active;
      $('btnTopoExtract').disabled = active;
      const field = /** @type {HTMLInputElement} */ ($('topoDecapRadiusMm'));
      if (field) field.disabled = active;
      if (!active) findAfterExtract = false;
      updateExport();
      syncFindButton();
    }

    function metrics() {
      const s = data && data.summary;
      $('topoMetrics').innerHTML = s ? [
        ['核心器件',s.core_nodes],['电源轨',s.power_rails],['数据通路',s.data_paths],['选中',selection?.refs.length || 0],
      ].map(([label,value]) => '<span>'+label+' <b>'+Number(value)+'</b></span>').join('') : '';
    }
    function asNode(n) {
      const refs = [n.refdes];
      return { node:n, title:n.category_zh + ' · ' + n.refdes, info:n.model || n.value || n.package || n.footprint,
        refs, ids:[], nets:[] };
    }
    function asPath(p) {
      return { title:p.node_chain.join(' → '), ids:p.edge_ids, refs:p.all_refs,
        nets:unique(p.hops.flatMap(h => h.nets)), hops:p.hops,
        info:'核心 ' + p.core_refs.length + ' · 串联 ' + p.series_refs.length + ' · 并联 ' + p.shunt_refs.length,
        hint:p.hops.map(h => h.label).join(' → ') };
    }
    function asEdge(e) {
      const hop = { ...e, series_refs:e.series_components.map(x => x.refdes), shunt_refs:e.shunt_components.map(x => x.refdes) };
      return { title:e.source_ref + (e.direction === 'forward' ? ' → ' : ' ↔ ') + e.target_ref, ids:[e.edge_id],
        refs:[e.source_ref,e.target_ref,...hop.series_refs,...hop.shunt_refs], nets:e.nets, hops:[hop], info:e.label };
    }
    function branch(item, edges) {
      const rail = item.rail_net;
      const refs = rail
        ? [item.feeder_ref,...item.inductor_or_bead_refs,...item.protection_refs,...item.decoupling_cap_refs,...item.load_refs]
        : [item.source_ref,...item.primary_targets,...item.load_cap_refs,...item.damping_resistor_refs,...item.downstream_fanout.map(f => f.target_ref)];
      const nets = rail ? [rail] : item.nets;
      const links = edges.filter(e => e.nets.some(n => nets.includes(n)) && (rail || refs.includes(e.source_ref)));
      const title = rail ? [item.parent_rail_net, item.feeder_ref, rail].filter(Boolean).join(' → ')
                         : item.source_ref + ' → ' + item.primary_targets.join('、');
      const info = rail ? (item.nominal_voltage_v==null ? '电压未标明' : item.nominal_voltage_v+' V')+
        (item.feeder_ref ? ' · 第 '+(item.depth+1)+' 级' : ' · 供电源未识别')+' · 去耦 ' + item.decoupling_cap_refs.length + ' · 负载 ' + item.load_refs.length
                        : item.source_value + ' · 负载电容 ' + item.load_cap_refs.length;
      const details = rail
        ? [['电感 / 磁珠',item.inductor_or_bead_refs],['保护',item.protection_refs],['去耦',item.decoupling_cap_refs],['负载',item.load_refs]]
        : [['时钟网络',item.nets],['负载电容',item.load_cap_refs],['阻尼电阻',item.damping_resistor_refs],['下游',item.downstream_fanout.map(f => f.target_ref)]];
      return { title, info, refs:unique(refs), nets, ids:links.map(e => e.edge_id), details,rail };
    }
    function arrange(item = null,wire = null,auto = false) {
      focusItem = item;
      $('btnTopoBack').hidden = !item;
      if (wire) {
        graph.layout([],[],[],wire);
      } else if (item?.node || item?.group) {
        const origins = new Set(item.refs);
        const edges = viewEdges.filter(e => origins.has(e.source_ref) || origins.has(e.target_ref));
        const refs = new Set([...origins,...edges.flatMap(e => [e.source_ref,e.target_ref])]);
        graph.layout(viewNodes.filter(n => refs.has(n.refdes)),edges,[],null,auto);
      } else if (item?.ids.length || item?.rail) {
        const edges = viewEdges.filter(e => item.ids.includes(e.edge_id));
        const refs = new Set(edges.flatMap(e => [e.source_ref, e.target_ref]));
        graph.layout(viewNodes.filter(n => refs.has(n.refdes) || (item.rail && n.rail?.rail_net===item.rail)),edges,item.hops,null,auto);
      } else {
        graph.layout(viewNodes,viewEdges,selection?.hops,null,auto);
      }
    }
    function focusSelection(item) {
      if (item.node || item.group) graph.expanded.add(item.group || item.node.category_zh);
      arrange(item);
    }
    function select(item, focus = false, keepMark = false) {
      if (!keepMark) layers.clear();
      selection = item;
      panel.classList.toggle('wb-has-selection',!!item);
      if (standardView() && item && !panel.classList.contains('maximized')) inspector(true);
      if (focus && item) focusSelection(item);
      const marked = layers.highlight(viewEdges);
      const rails = layers.markedRails();
      const markedRefs = unique([...marked.flatMap(e => [e.source_ref,e.target_ref]),
        ...rails.flatMap(s => ['@'+s.stage_id,s.feeder_ref,...s.load_refs])]);
      graph.highlight(layers.active() ? markedRefs : item?.refs || [],layers.active() ? marked.map(e => e.edge_id) : item?.ids || []);
      $('btnTopoFocus').disabled = !item;
      $('btnTopoClear').disabled = !item && !layers.active();
      $('btnTopoCenter').hidden = !item?.node;
      $('btnTopoLocate').disabled = !item || !!item.bundle || !canLocateBoardInEda();
      $('btnTopoLocate').title = !canLocateBoardInEda()
        ? '同步当前 EDA 工程后可定位'
        : (!item || item.bundle ? '请先选择单个器件或通路后定位' : '定位当前选择');
      $('topoPaths').querySelectorAll('button').forEach((b,i) => b.setAttribute('aria-pressed',String(rows[i] === item)));
      metrics();
      let html = '选择器件查看引脚，或选择通路查看逐跳元件。';
      if (layers.active()) html = '当前高亮 '+marked.length+' 组连接。点击连线查看网络和引脚。';
      if (rails.length) html += rails.map(s => '<div class="topo-hop">'+esc(s.rail_net)+' · '+
        (s.feeder_ref ? '供电 '+esc(s.feeder_ref) : '供电源未识别')+' · 负载 '+s.load_refs.length+'</div>').join('');
      if (item) {
        html = '<strong>' + esc(item.title) + '</strong><span class="topo-note">' + esc(item.info) + '</span>';
        if (item.bundle) {
          html += item.bundle.map((e,i) => '<button class="topo-row" type="button" data-branch="'+i+'"><strong>'+
            esc(e.label)+'</strong> · '+esc((e.membership?.rail_net || e.source_ref)+(e.direction==='bidirectional' ? ' ↔ ' : ' → ')+e.target_ref)+
            '<small>'+list(e.nets)+'</small></button>').join('');
        }
        if (item.node) {
          const n = item.node;
          const basis = { catalog:'工程类目 / 功能', attributes:'器件属性匹配', model:'型号推断', pinout:'引脚或位号推断', role:'连接角色推断' };
          const fields = [['类目依据',basis[n.category_source]],['厂商',n.manufacturer],['立创编号',n.supplier_part],
            ['封装',n.package || n.footprint],['商品名',n.part_name],['参数',n.value !== n.model ? n.value : '']];
          html += '<dl class="topo-product">' + fields.filter(([,v]) => v).map(([k,v]) => '<dt>'+k+'</dt><dd>'+esc(v)+'</dd>').join('') + '</dl>';
          if (n.description || n.footprint) {
            html += '<details><summary>器件属性</summary>' + list([n.description,n.footprint,n.symbol].filter(Boolean)) + '</details>';
          }
          const ports = [...n.input_ports,...n.output_ports,...n.bidir_ports,...n.power_ports];
          const nearby = n.local_decoupling_refs || [];
          const radius = data.decap_proximity_mm ?? defaultRadiusMm;
          html += '<div class="topo-note">附近去耦（中心距 ≤ ' + esc(String(radius)) + ' mm）· ' +
            (n.x_mm == null || n.y_mm == null ? '缺少 PCB 坐标' : nearby.length + ' 颗 ' + list(nearby)) + '</div>' +
            (n.same_page_decoupling_refs?.length
              ? '<div class="topo-note">同页候选（缺坐标，未计入附近去耦）' + list(n.same_page_decoupling_refs) + '</div>' : '') +
            '<table><thead><tr><th>方向</th><th>引脚</th><th>网络</th></tr></thead><tbody>' +
            ports.map(p => '<tr><td>' + esc(directions[p.direction]) + '</td><td>' + esc(p.pin_number+' '+p.pin_name) +
              '</td><td>' + esc(p.net) + '</td></tr>').join('') + '</tbody></table>';
        }
        for (const [key,values] of item.details || []) html += '<div class="topo-hop">' + key + ' · ' + list(values) + '</div>';
        for (const h of item.hops || []) {
          const pairs = h.pin_pairs.map(p => h.source_ref + '.' + p.source_pin + ' → ' + h.target_ref + '.' + p.target_pin);
          html += '<div class="topo-hop"><b>' + esc(h.source_ref+' → '+h.target_ref+' · '+h.label) + '</b>' +
            '<span class="topo-note">' + list(h.nets) + '</span><div>串联 ' + h.series_refs.length + ' · ' + list(h.series_refs) +
            '</div><div>并联 ' + h.shunt_refs.length + ' · ' + list(h.shunt_refs) +
            '</div><details><summary>引脚对 (' + pairs.length + ')</summary>' + list(pairs) + '</details></div>';
        }
      }
      $('topoDetails').innerHTML = html;
      if (item?.nets?.length && state.boardToken) mountBoardStudies($('topoDetails'),item.nets);
      $('topoDetails').scrollTop = 0;
    }
    function pick(hit) {
      if (!hit) return select(null);
      if (hit.box) {
        const {n,members} = hit.box;
        if (n.rail && members.length===1) return select(branch(n.rail,viewEdges));
        if (n.rail) return pickBundle(viewEdges.filter(e => members.some(m => m.refdes===e.source_ref)));
        if (members.length===1) return select(asNode(n));
        return select({title:n.category_zh+' · '+members.length+' 颗',info:'双击分组展开器件',group:n.category_zh,
          refs:members.map(m => m.refdes),ids:[],nets:[],details:members.map(m => [esc(m.refdes),[m.model || m.value]])});
      }
      const edges = hit.wire.edges;
      if (hit.wire.harness || edges.length>2) return pickBundle(edges);
      if (hit.edge.membership) return select(branch(hit.edge.membership,viewEdges));
      if (edges.length===1) return select(asEdge(hit.edge));
      const parts = edges.map(asEdge);
      select({ title:edges.length+' 组连接',info:'双击连线展开引脚对',hops:parts.flatMap(p => p.hops),
        ids:parts.flatMap(p => p.ids),refs:unique(parts.flatMap(p => p.refs)),nets:unique(parts.flatMap(p => p.nets)) });
    }
    function pickBundle(edges) {
      const refs = unique(edges.flatMap(e => e.membership ? e.membership.load_refs : [e.source_ref,e.target_ref]));
      select({title:edges.length+' 组连接',info:'选择支路查看引脚、网络和元件',bundle:edges,
        ids:edges.map(e => e.edge_id),refs,nets:unique(edges.flatMap(e => e.nets))});
      if (!panel.classList.contains('maximized')) inspector(true);
    }
    function expand(hit) {
      if (hit.wire?.harness) {
        if (selection?.bundle) arrange(selection);
        return;
      }
      const boxes = hit.box ? [hit.box] : [hit.wire.a,hit.wire.b];
      const folded = boxes.filter(b => b.members.length>1);
      if (folded.length) {
        folded.forEach(b => graph.expanded.add(b.n.category_zh));
        arrange(focusItem);
      } else if (hit.wire?.edges.some(e => e.pin_pairs.length)) {
        arrange(selection,hit.wire);
      } else if (selection) focusSelection(selection);
    }
    async function locate() {
      if (!selection || selection.bundle || !canLocateBoardInEda() || currentToken !== state.boardToken) return;
      const nets = selection.nets.filter(n => data.net_directory[n]?.net_class !== 'ground');
      const n = selection.node;
      EpTelemetry.recordCanvasInteraction('topology','highlight');
      closeMenus();
      if (panel.classList.contains('maximized')) maximize(false);
      await locateInEda(nets[0] || '', null, n && n.x_mm != null ? n.x_mm * MIL_PER_MM : null,
        n && n.y_mm != null ? n.y_mm * MIL_PER_MM : null,
        { refdesList:selection.refs, netList:nets, label:selection.title, layer:n && n.layer });
    }
    function updateQuerySummary() {
      const el = $('topoQuerySummaryText');
      if (!el) return;
      if (query) {
        const parts = [query.from_ref + ' → ' + query.to_ref, '≤' + query.max_hops + ' 跳', results.length + ' 条通路'];
        if (query.net_filter) parts.push('网络 ' + query.net_filter);
        if (query.include_power_in_query) parts.push('含电源');
        if (source?.decap_proximity_mm != null) parts.push('去耦半径 ' + source.decap_proximity_mm + ' mm');
        el.textContent = parts.join(' · ');
      } else {
        const from = ($('topoFromSelect')?.value || '').trim();
        const to = ($('topoToSelect')?.value || '').trim();
        el.textContent = (from || to)
          ? ('寻路：' + (from || '未选起点') + ' → ' + (to || '未选终点'))
          : '通路寻路条件已收起';
      }
    }
    function setQueryCollapsed(collapsed) {
      queryCollapsed = Boolean(collapsed);
      const qEl = $('topoQuery');
      if (qEl) qEl.classList.toggle('is-collapsed', queryCollapsed);
      const btnCol = $('btnTopoQueryCollapse');
      if (btnCol) btnCol.setAttribute('aria-expanded', String(!queryCollapsed));
      const btnExp = $('btnTopoQueryExpand');
      if (btnExp) btnExp.setAttribute('aria-expanded', String(!queryCollapsed));
      updateQuerySummary();
      if (graph && typeof graph.resize === 'function') graph.resize();
    }
    function setPathsCollapsed(collapsed) {
      pathsCollapsed = Boolean(collapsed);
      const pathsEl = $('topoPaths');
      if (pathsEl) pathsEl.classList.toggle('is-collapsed', pathsCollapsed);
      const insEl = $('topoInspector');
      if (insEl) insEl.classList.toggle('paths-collapsed', pathsCollapsed);
      const btn = $('btnTopoTogglePaths');
      if (btn) {
        btn.setAttribute('aria-expanded', String(!pathsCollapsed));
        btn.textContent = pathsCollapsed ? '展开 ▾' : '收起 ▴';
      }
    }
    function syncEmptyState() {
      const host = $('topoEmptyState');
      if (!host) return;
      const showEmpty = !state.boardToken && !data;
      host.hidden = !showEmpty;
      if (!showEmpty) return;
      if (!host.querySelector('[data-eds-board-actions]')) {
        host.innerHTML = EDS.EmptyState({
          title: '尚未加载 PCB 工程',
          description: '同步当前 PCB、打开本地工程或体验内置示例板后，即可解析电源树、数据流级联与器件通路。',
          actionHtml: EDS.BoardLoadActions({ autoAnalyze: false }),
        });
        EDS.bindBoardLoadActions(host, { autoAnalyze: false });
      } else {
        EDS.syncBoardLoadActions(host);
      }
    }

    function render() {
      const search = $('topoSearchInput').value.trim().toUpperCase();
      const match = text => !search || text.toUpperCase().includes(search);
      $('topoQuery').hidden = mode !== 'query';
      updateQuerySummary();
      $('topoModes').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed',String(mode === b.dataset.mode)));
      $('topoListTitle').textContent = directory ? '器件目录' : domains[mode];
      $('btnTopoDirectory').textContent = directory ? '返回通路' : '器件目录';
      $('btnTopoDirectory').setAttribute('aria-pressed',String(directory));
      updateExport();
      const badge = $('toolsBadgeTopology');
      if (badge) {
        badge.textContent = data ? String(data.nodes.length) : '';
        badge.className = 'eds-tools-item-badge' + (data ? ' show info' : '');
      }
      $('topoTech').textContent = data ? [data.source_kind, ...data.parse_warnings].join(' · ') : '';
      let edges = [], nodes = [];
      rows = [];
      let message = state.boardToken ? '点击「解析板级拓扑」查看器件连接。' : '';
      if (data) {
        const queryIds = new Set(results.flatMap(p => p.edge_ids));
        edges = data.edges.filter(e => layers.accept(e) && (mode!=='query' || queryIds.has(e.edge_id)) &&
          (passSeries() || !e.series_components.length));
        const stages = mode==='query' ? [] : data.power_tree.filter(layers.stage);
        const extra = [];
        // With no proven feeder, a rail is a named net with loads, never an
        // inferred device. These view-only lines cannot seed electrical searches.
        if (mode==='power' || layers.filters.power.size) {
          for (const s of stages) {
            if (s.feeder_ref && s.load_refs.length) continue;
            const refdes = '@'+s.stage_id;
            extra.push({refdes,rail:s,kind:'power_converter',category_zh:'电源轨',
              model:s.feeder_ref ? '供电 '+s.feeder_ref : '供电源未识别',
              input_ports:[],output_ports:[],bidir_ports:[],power_ports:[]});
            for (const ref of s.load_refs) edges.push({edge_id:refdes+'/'+ref,source_ref:refdes,target_ref:ref,
              label:s.rail_net,nets:[s.rail_net],domain:'power',membership:s,component_counts:{series:0,shunt:0},
              pin_pairs:[],series_components:[],shunt_components:[]});
          }
        }
        const ids = new Set(edges.map(e => e.edge_id));
        if (mode==='power') {
          rows = stages.map(s => branch(s,edges)).filter(r => r.ids.length || passSeries());
        } else if (mode==='clock') {
          rows = data.clock_tree.map(s => branch(s,edges)).filter(r => r.ids.length);
        } else if (mode!=='query' && (layers.filters.data.size || (mode==='all' && layers.filtered()))) {
          rows = edges.filter(e => !e.membership).map(asEdge);
          $('topoListTitle').textContent = directory ? '器件目录' : '筛选连接';
        } else {
          rows = (mode === 'query' ? results : data.data_paths).filter(p => p.edge_ids.every(id => ids.has(id))).map(asPath);
        }
        if (!rows.length && mode !== 'query') rows = edges.filter(e => !e.membership).map(asEdge);
        const category = $('topoCategory').value;
        const matches = new Set(data.nodes.filter(n => (!category || n.category_zh === category) &&
          match([n.refdes,n.value,n.symbol,n.footprint,n.model,n.manufacturer,n.category_zh,n.supplier_part,n.part_name].join(' '))).map(n => n.refdes));
        rows = rows.filter(r => r.refs.some(ref => matches.has(ref)) || (!category && match([r.title,r.info,r.hint,...r.refs,...r.nets].join(' '))));
        if (category) edges = edges.filter(e => matches.has(e.source_ref) || matches.has(e.target_ref));
        if (search) {
          const related = new Set(directory ? [] : rows.flatMap(r => r.ids));
          edges = edges.filter(e => related.has(e.edge_id) || matches.has(e.source_ref) || matches.has(e.target_ref) ||
            match([e.label,...e.nets,...e.series_components.map(c => c.refdes),...e.shunt_components.map(c => c.refdes)].join(' ')));
        }
        const visible = new Set(edges.flatMap(e => [e.source_ref,e.target_ref]));
        nodes = data.nodes.filter(n => visible.has(n.refdes) || (mode==='all' && !layers.filtered() && matches.has(n.refdes)));
        nodes.push(...extra.filter(n => visible.has(n.refdes) || (!n.rail.load_refs.length &&
          passSeries() && !category && match(n.rail.rail_net))));
        if (directory) {
          rows = nodes.filter(n => matches.has(n.refdes)).sort((a,b) => a.category_zh.localeCompare(b.category_zh,'zh-CN')).map(asNode);
        }
        if (nodes.length) message = '';
        else if (mode === 'query') {
          if (!query) message = '选择起点和终点后查找通路';
          else message = results.length
            ? '当前显示筛选隐藏了寻路结果，请调整底栏图层或上方筛选条件。'
            : '未找到符合条件的通路';
        } else {
          message = layers.visible.size ? '当前视图没有匹配的器件连接' : '所有通路均已隐藏，点击底栏「全部」恢复。';
        }
      }
      $('topoMessage').textContent = message;
      syncEmptyState();
      $('topoListCount').textContent = String(rows.length);
      $('topoPaths').innerHTML = rows.map((r,i) => '<button type="button" class="topo-row" data-index="'+i+'"><span>' +
        (r.node ? esc(r.node.supplier_part) : r.refs.length + ' 颗') + '</span><strong>' + esc(r.title) + '</strong><small>' + esc(r.info) +
        (r.hint ? ' · ' + esc(r.hint) : '') + '</small></button>').join('');
      $('topoPaths').scrollTop = 0;
      viewNodes = nodes;
      viewEdges = edges;
      const initial = mode==='query' || ((mode==='power' || mode==='clock') && rows.length===1);
      select(initial && !layers.active() ? rows[0] : null,false,true);
      updateMap();
      arrange();
    }
    // One board per workbench. Share in-flight extraction, including with a reopened PI dialog.
    let integrityCache;
    function cacheTopology(token, read, intent, promise) {
      const entry = {token, read, intent, promise};
      integrityCache = entry;
      promise.catch(() => { if (integrityCache === entry) integrityCache = null; });
      return promise;
    }
    function invalidate() {
      integrityCache = null;
      generation++;
      data = source = query = null;
      setExtracting(false);
      center = '';
      layers.load({edges:[],power_tree:[]});
      graph.setRoles(null);
      graph.setTopology(null);
      results = [];
      $('topoSource').textContent = state.boardToken ? '工程已读取 · 待解析' : '等待读取工程';
      $('btnTopoExtract').textContent = '解析板级拓扑';
      $('topoFromSelect').value = $('topoToSelect').value = $('topoSearchInput').value = '';
      fromCombo.setOptions([]);
      toCombo.setOptions([]);
      syncFindButton();
      $('topoCategory').innerHTML = '<option value="">全部类目</option>';
      directory = false;
      setQueryCollapsed(false);
      graph.expanded.clear();
      graph.cancel();
      maximize(false);
      render();
    }
    function markStale() {
      integrityCache = null;
      generation++;
      setExtracting(false);
      if (data && $('topoSource')) {
        $('topoSource').textContent = '⚠ 画布已变更 · 显示上次拓扑结果（同步 PCB 后可重新解析）';
      }
    }
    async function extract(opts) {
      if (extracting) return;
      const radius = radiusMm();
      if (!Number.isFinite(radius) || radius < 0.5 || radius > 100) {
        updateExport();
        showBanner('去耦邻近半径范围为 0.5 至 100 mm。', 'warn');
        return;
      }
      const keepEndpoints = opts?.radiusOnly && data && currentToken === state.boardToken;
      setExtracting(true);
      findAfterExtract = Boolean(opts?.find ||
        (keepEndpoints && mode === 'query' && (query || pendingFind === generation)));
      let success = false;
      const ticket = ++generation;
      let endPerfTask = () => {};
      try {
        const o = opts && typeof opts === 'object' ? opts : {};
        const guard = await PerformanceGuard.confirmBeforeSolve({
          taskLabel: '板级拓扑提取',
          triggerSource: o.triggerSource || 'manual',
          onResume: () => extract({ ...o, triggerSource: 'manual' }),
        });
        if (ticket !== generation) return;
        if (!guard.allowed) {
          $('topoSource').textContent = '已暂缓拓扑解析（大型工程）';
          return;
        }
        endPerfTask = PerformanceGuard.beginPerfTask(guard);
        const token = state.boardToken;
        const read = state.boardReadVersion, intent = state.intentData;
        $('topoSource').textContent = guard.performanceMode ? '性能模式 · 正在解析器件与网络…' : '正在解析器件与网络…';
        const input = {};
        if (!token || canLocateBoardInEda()) {
          const live = await readHostProjectPinoutSafe();
          if (live) input.eda_netlist = live;
        }
        if (token) input.board_token = token;
        if (radius !== defaultRadiusMm) input.decap_proximity_mm = radius;
        if (!token && !input.eda_netlist) throw new Error('请先同步当前 PCB 或打开本地工程。');
        const reply = await request(
          PerformanceGuard.applyPayload(Object.assign({}, input), guard),
          PerformanceGuard.mergeRequestOptions({ timeoutMs:60000 }, guard)
        );
        if (ticket !== generation || token !== state.boardToken) return;
        if ((reply.decap_proximity_mm ?? defaultRadiusMm) !== radius) {
          $('topoSource').textContent = '求解引擎未确认所选去耦邻近半径，请更新引擎后重新解析。';
          return;
        }
        data = reply;
        graph.setTopology(data);
        if (token && input.decap_proximity_mm == null && read === state.boardReadVersion && intent === state.intentData) {
          cacheTopology(token, read, intent, Promise.resolve(data));
        }
        center = '';
        graph.setRoles(topologyRoles(data.nodes,data.edges));
        layers.load(data);
        layers.reset(mode);
        graph.expanded.clear();
        $('topoGroup').checked = reply.nodes.length>24;
        $('btnTopoMap').setAttribute('aria-pressed',String(reply.nodes.length>24));
        source = input;
        query = null;
        results = [];
        currentToken = token;
        $('topoSearchInput').value = '';
        $('topoSource').textContent = reply.project_name + ' · ' + (reply.source_kind === 'pcb_pad_fallback' ? 'PCB 焊盘' : token ? '原理图 + PCB' : '原理图');
        $('btnTopoExtract').textContent = '重新解析';
        const refs = data.nodes.map(n => n.refdes);
        const groups = new Map();
        data.nodes.forEach(n => groups.set(n.category_zh, (groups.get(n.category_zh) || 0)+1));
        $('topoCategory').innerHTML = '<option value="">全部类目</option>' + [...groups].sort((a,b) => b[1]-a[1])
          .map(([name,count]) => '<option value="'+esc(name)+'">'+esc(name)+' ('+count+')</option>').join('');
        const startOpts = data.nodes.map(n => ({ value: n.refdes, label: n.refdes, meta: n.category_zh || '器件' }))
          .concat(Object.keys(data.net_directory).filter(n => data.net_directory[n].net_class !== 'ground')
            .map(net => ({ value: net, label: net, meta: '网络' })));
        const toOpts = data.nodes.map(n => ({ value: n.refdes, label: n.refdes, meta: n.category_zh || '器件' }));
        fromCombo.setOptions(startOpts);
        toCombo.setOptions(toOpts);
        const previousTo = keepEndpoints && $('topoToSelect').value.trim();
        const chain = data.data_paths[0]?.node_chain || refs;
        if (!keepEndpoints) $('topoFromSelect').value = chain[0] || '';
        $('topoToSelect').value = previousTo && refs.includes(previousTo) ? previousTo : chain[chain.length-1] || '';
        syncFindButton();
        render();
        success = true;
      } catch (err) {
        if (ticket === generation) {
          const info = typeof normalizeError === 'function' ? normalizeError(err, '拓扑解析失败') : null;
          $('topoSource').textContent = (info && info.message) || '拓扑解析失败，请先打开工程并同步当前 PCB。';
        }
      } finally {
        endPerfTask();
        if (ticket === generation) {
          const rerun = success && findAfterExtract && mode === 'query';
          setExtracting(false);
          if (rerun && $('topoFromSelect').value.trim() && $('topoToSelect').value) find();
        }
      }
    }
    async function find() {
      if (!data) return;
      if (extracting) {
        findAfterExtract = true;
        return;
      }
      if (radiusChanged()) return extract({radiusOnly:true, find:true});
      const fromRef = $('topoFromSelect').value.trim();
      const toRef = $('topoToSelect').value.trim();
      if (!fromRef || !toRef) {
        const missing = !fromRef ? $('topoFromSelect') : $('topoToSelect');
        if (typeof showBanner === 'function') {
          showBanner(!fromRef ? '请选择或输入寻路起点（器件或网络）。' : '请选择或输入寻路终点器件。', 'warn');
        }
        missing?.focus();
        return;
      }
      fromCombo.close();
      toCombo.close();
      const ticket = ++generation;
      pendingFind = ticket;
      updateExport();
      syncFindButton();
      const limitRaw = /** @type {HTMLInputElement} */ ($('topoQueryLimit')) ? Math.round(Number(/** @type {HTMLInputElement} */ ($('topoQueryLimit')).value)) : 50;
      const limit = Number.isFinite(limitRaw) ? Math.max(1, Math.min(200, limitRaw)) : 50;
      const netFilter = /** @type {HTMLInputElement} */ ($('topoQueryNetFilter')) ? String(/** @type {HTMLInputElement} */ ($('topoQueryNetFilter')).value || '').trim() : '';
      const params = {
        from_ref: fromRef,
        to_ref: toRef,
        max_hops: Number($('topoHops').value),
        limit,
        net_filter: netFilter || undefined,
        include_power_in_query: $('topoPowerQuery').checked,
      };
      try {
        const reply = await request({ ...source, ...params, pass_series:passSeries(), query_only:true });
        if (ticket !== generation) return;
        if (reply.content_hash !== data.content_hash) { invalidate(); return; }
        $('topoSearchInput').value = '';
        directory = false;
        $('topoCategory').value = '';
        query = params;
        results = reply.query_paths;
        render();
      } catch (err) {
        if (ticket === generation) showErrorBanner(err, '寻路失败', { onRetry: () => find() });
      } finally {
        if (pendingFind === ticket) {
          pendingFind = null;
          updateExport();
          syncFindButton();
        }
      }
    }
    async function download(ext) {
      if (!data || extracting || pendingFind === generation || radiusChanged() || exporting) return;
      const ticket = generation;
      const btn = $('btnTopoExport');
      const items = exportMenuButtons();
      const run = async () => {
        const reply = await request({ ...source, ...(mode === 'query' ? query : {domain:mode}),
          pass_series:passSeries(), export_format:ext });
        if (ticket !== generation) return;
        const text = ext === 'json' ? JSON.stringify(reply.report,null,2) : reply.report;
        downloadTextBlob(text, 'board_topology.'+ext, {md:'text/markdown',csv:'text/csv',json:'application/json'}[ext]);
      };
      const onBusyChange = (busy) => {
        exporting = busy;
        updateExport();
      };
      const onError = (err) => {
        if (ticket === generation) showErrorBanner(err, '导出失败', { onRetry: () => download(ext) });
      };
      if (typeof EDS !== 'undefined' && EDS && typeof EDS.runAsyncAction === 'function') {
        await EDS.runAsyncAction(EXPORT_GUARD_KEY, run, {
          button: btn,
          buttons: items,
          busyLabel: '导出中…',
          onBusyChange,
          onError,
        });
        return;
      }
      const prevText = btn ? btn.textContent : '';
      onBusyChange(true);
      if (btn) btn.textContent = '导出中…';
      try {
        await run();
      } catch (err) {
        onError(err);
      } finally {
        if (btn) btn.textContent = prevText;
        onBusyChange(false);
      }
    }

    function inspector(show) {
      panel.classList.toggle('inspector-off',!show);
      $('btnTopoInspector').setAttribute('aria-expanded',String(show));
      const list = $('wbTopoList');
      if (list) {
        list.setAttribute('aria-expanded',String(show));
        list.classList.toggle('active',show);
      }
    }
    function syncLayout() {
      inspector(standardView() ? !!selection : !narrow.matches);
    }
    function maximize(value) {
      panel.classList.toggle('maximized',value);
      $('btnTopoMax').setAttribute('aria-pressed',String(value));
      $('btnTopoInspector').disabled = value;
    }
    function updateMap() {
      $('topoMap').hidden = !viewNodes.length || $('btnTopoMap').getAttribute('aria-pressed')!=='true';
    }
    function closeMenus() {
      for (const btn of panel.querySelectorAll('.topo-pop > button[aria-expanded="true"]')) {
        btn.setAttribute('aria-expanded','false');
        $(btn.getAttribute('aria-controls')).hidden = true;
      }
    }
    function bindTools() {
      const icons = {
        Select:'M4 3l15 10-7 1 4 6-3 1-4-6-5 5Z',
        Pan:'M6 12V6a1.5 1.5 0 0 1 3 0v5-7a1.5 1.5 0 0 1 3 0v7-6a1.5 1.5 0 0 1 3 0v7-4a1.5 1.5 0 0 1 3 0v7q0 6-5 6h-2q-3 0-5-4l-3-5q0-3 3 0l2 2',
        Box:'M8 3H3v5m0 4v5h4M12 3h5v4M17 17l5 5m-4-9a5 5 0 1 1-10 0 5 5 0 1 1 10 0M11 13h4m-2-2v4',
        Minus:'M4 12h16',Plus:'M4 12h16M12 4v16',
        Fit:'M9 3H3v6m12-6h6v6M3 15v6h6m6 0h6v-6M7 8h10v8H7Z',
        Focus:'M12 2v5m0 10v5M2 12h5m10 0h5M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0M11 12h2',
        Layout:'M3 9h6v6H3ZM15 3h6v6h-6ZM15 15h6v6h-6ZM9 12h3V6h3m-3 6v6h3',
        Display:'M2 12Q12-3 22 12Q12 27 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
        Map:'M2 6l7-3 6 3 7-3v15l-7 3-6-3-7 3ZM9 3v15M15 6v15',
        Clear:'M3 14L15 2l7 7-12 12H9ZM8 9l7 7m-5 5h11',
        Inspector:'M2 4h20v16H2ZM15 4v16M18 8h1m-1 4h1',
        Max:'M3 9V3h6m6 0h6v6M3 15v6h6m6 0h6v-6M3 3l6 6m12-6-6 6M3 21l6-6m12 6-6-6',
      };
      for (const [id,path] of Object.entries(icons)) {
        const button = $('btnTopo'+id);
        button.setAttribute('aria-label',button.title);
        button.innerHTML = '<svg width="16" height="16" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="'+path+'"/></svg>';
      }
      for (const btn of panel.querySelectorAll('.topo-pop > button[aria-controls]')) {
        btn.addEventListener('click',() => {
          const menu = $(btn.getAttribute('aria-controls')), show = menu.hidden;
          closeMenus();
          menu.hidden = !show;
          btn.setAttribute('aria-expanded',String(show));
        });
      }
      document.addEventListener('pointerdown',ev => {
        if (opened && !closestControl(ev, '.topo-pop')) closeMenus();
      });
      document.addEventListener('keydown',ev => {
        if (!opened || ev.key!=='Escape' || ev.defaultPrevented) return;
        if (panel.querySelector('.topo-menu:not([hidden])')) closeMenus();
        else if (panel.classList.contains('maximized')) maximize(false);
        else if (narrow.matches && !panel.classList.contains('inspector-off')) inspector(false);
        else graph.cancel();
      });
      const fitAll = () => { closeMenus(); arrange(); };
      for (const id of ['Fit','Back']) $('btnTopo'+id).addEventListener('click',fitAll);
      $('btnTopoArrange').addEventListener('click',() => {
        closeMenus();
        arrange(focusItem,null,true);
      });
      $('btnTopoFocus').addEventListener('click',() => select(selection,true));
      $('btnTopoClear').addEventListener('click',() => select(null));
      $('topoLayoutMenu').addEventListener('change',ev => {
        if (/** @type {HTMLElement} */ (ev.target).id==='topoGroup') graph.expanded.clear();
        closeMenus();
        arrange(focusItem);
      });
      $('btnTopoMap').addEventListener('click',ev => {
        const btn = /** @type {HTMLButtonElement} */ (ev.currentTarget);
        btn.setAttribute('aria-pressed',String(btn.getAttribute('aria-pressed')!=='true'));
        updateMap();
        graph.resize();
      });
      $('btnTopoInspector').addEventListener('click',() => inspector(panel.classList.contains('inspector-off')));
      $('btnTopoHideInspector').addEventListener('click',() => inspector(false));
      $('btnTopoMax').addEventListener('click',() => maximize(!panel.classList.contains('maximized')));
      narrow.addEventListener('change',syncLayout);
      syncLayout();
    }
    function toggle(value) {
      opened = Boolean(value);
    }
    function deactivate() {
      if (!opened) return;
      closeMenus();
      if (graph && typeof graph.disconnectObservers === 'function') graph.disconnectObservers();
      toggle(false);
    }
    function activate() {
      if (opened) return;
      toggle(true);
      if (graph && typeof graph.connectObservers === 'function') graph.connectObservers();
      if (data && currentToken !== state.boardToken) invalidate();
      else syncEmptyState();
      graph.fit();
      if (state.autoAnalyzeOnLoad && state.boardToken && (!data || currentToken !== state.boardToken) && !$('btnTopoExtract').disabled) {
        extract({ triggerSource: 'auto' });
      }
    }
    function close() {
      if (!opened) return;
      if (typeof Router !== 'undefined' && Router && Router.current() === 'topology') {
        Router.navigate(Router.lastWorkspace(), { trigger: 'close' });
        return;
      }
      deactivate();
    }
    function open(trigger = 'tools') {
      const opts = typeof trigger === 'object' && trigger !== null
        ? trigger
        : { trigger: typeof trigger === 'string' && trigger ? trigger : 'tools' };
      if (typeof Router !== 'undefined' && Router && typeof Router.navigate === 'function') {
        Router.navigate('topology', opts);
        return;
      }
      activate();
    }
    function bind() {
      graph = TopologyGraph($('topoGraphCanvas'),pick,expand);
      if (!opened && graph && typeof graph.disconnectObservers === 'function') graph.disconnectObservers();
      layers = TopologyFilters((action,item) => {
        EpTelemetry.recordCanvasInteraction('topology',action==='mark' ? 'highlight' : 'layer');
        if (action==='mark') {
          if (focusItem) arrange();
          select(null,false,true);
          return;
        }
        if (action==='only' || action==='reset') {
          closeMenus();
          mode = item?.domain || 'all';
          directory = false;
          $('topoCategory').value = $('topoSearchInput').value = '';
        } else if (mode!=='query' && [...layers.visible].some(d => d!==mode)) mode='all';
        render();
      });
      Bus.on('topology:style',style => {
        $('topoTypes').innerHTML = Object.entries(TopologyStyles.types).map(([key,label]) =>
          '<span>'+TopologyStyles.marker(style.cards[key],style.size*.65)+esc(label)+'</span>').join('');
        for (const [key,label] of Object.entries(TopologyStyles.domains)) {
          const button = $('topoLayers').querySelector('.topo-key.'+key);
          button.innerHTML = TopologyStyles.sample(style.lines[key],20)+label;
        }
        graph.requestDraw();
      });
      TopologyStyles.preview(getActiveDesignRules().topologyStyle);
      let topoStyleTab = 'cards';
      let topoStyleReturnFocus = null;
      const stylePopover = $('topoStylePopover');
      const styleBody = $('topoStyleEditorBody');
      const styleProfileSel = /** @type {HTMLSelectElement | null} */ ($('topoStyleProfileSelect'));

      function renderTopoStylePopover() {
        if (!stylePopover || !styleBody || stylePopover.hidden) return;
        stylePopover.querySelectorAll('[data-topo-style-tab]').forEach((tabBtn) => {
          const isAct = tabBtn.getAttribute('data-topo-style-tab') === topoStyleTab;
          tabBtn.classList.toggle('active', isAct);
          tabBtn.setAttribute('aria-selected', String(isAct));
        });
        const cfg = TopologyStyles.normalize(getActiveDesignRules().topologyStyle);
        if (typeof renderTopologyEditor === 'function') {
          renderTopologyEditor(styleBody, cfg, topoStyleTab === 'lines', {
            selectEl: styleProfileSel,
            onChange: (nextCfg) => {
              if (typeof updateTopologyStyle === 'function') updateTopologyStyle(nextCfg);
              else TopologyStyles.preview(nextCfg);
            },
          });
        }
      }

      function closeTopoStylePopover(restoreFocus = true) {
        if (!stylePopover || stylePopover.hidden) return;
        if (typeof closeTopologyColorPicker === 'function') closeTopologyColorPicker(false);
        stylePopover.hidden = true;
        if (restoreFocus && topoStyleReturnFocus && topoStyleReturnFocus.isConnected !== false && typeof topoStyleReturnFocus.focus === 'function') {
          try { topoStyleReturnFocus.focus(); } catch (_e) {}
        }
        topoStyleReturnFocus = null;
      }

      function openTopoStylePopover(returnFocusEl) {
        if (!stylePopover) return;
        topoStyleReturnFocus = returnFocusEl || $('btnTopoDisplay') || $('btnTopoStyles');
        stylePopover.hidden = false;
        renderTopoStylePopover();
        const firstFocus = /** @type {HTMLElement | null} */ (stylePopover.querySelector('[data-topo-style-tab].active') || $('btnTopoStyleClose'));
        if (firstFocus && typeof firstFocus.focus === 'function') {
          try { firstFocus.focus(); } catch (_e) {}
        }
      }

      $('btnTopoStyles').addEventListener('click', () => {
        closeMenus();
        if (stylePopover && !stylePopover.hidden) closeTopoStylePopover(true);
        else openTopoStylePopover($('btnTopoDisplay'));
      });
      openStyleEditor = () => openTopoStylePopover($('btnTopoDisplay'));
      if ($('btnTopoStyleClose')) {
        $('btnTopoStyleClose').addEventListener('click', () => closeTopoStylePopover(true));
      }
      if ($('btnTopoStyleReset')) {
        $('btnTopoStyleReset').addEventListener('click', () => {
          const cfg = TopologyStyles.normalize(getActiveDesignRules().topologyStyle);
          cfg.active = 0;
          if (typeof updateTopologyStyle === 'function') updateTopologyStyle(cfg);
          else TopologyStyles.preview(cfg);
          renderTopoStylePopover();
        });
      }
      if (stylePopover) {
        stylePopover.querySelectorAll('[data-topo-style-tab]').forEach((tabBtn) => {
          tabBtn.addEventListener('click', () => {
            topoStyleTab = tabBtn.getAttribute('data-topo-style-tab') === 'lines' ? 'lines' : 'cards';
            renderTopoStylePopover();
          });
        });
        stylePopover.addEventListener('pointerdown', (ev) => {
          const picker = $('topoColorPicker');
          if (picker && !picker.hidden && !picker.contains(/** @type {Node} */ (ev.target))) {
            if (typeof closeTopologyColorPicker === 'function') closeTopologyColorPicker(false);
          }
        }, true);
      }
      document.addEventListener('keydown', (ev) => {
        if (ev.key !== 'Escape' || !stylePopover || stylePopover.hidden) return;
        const picker = $('topoColorPicker');
        ev.preventDefault();
        ev.stopPropagation();
        if (picker && !picker.hidden && typeof closeTopologyColorPicker === 'function') {
          closeTopologyColorPicker(true);
        } else {
          closeTopoStylePopover(true);
        }
      }, true);
      $('btnTopoCenter').addEventListener('click',() => {
        if (!selection?.node || !data) return;
        center = selection.node.refdes;
        graph.setRoles(topologyRoles(data.nodes,data.edges,center));
        $('topoBlocks').checked = true;
        arrange();
      });
      bindTools();
      const workarea = panel && panel.querySelector('.topo-workarea');
      const topoIns = $('topoInspector');
      if (workarea && topoIns && !$('topoSplitHandle') && typeof EDS !== 'undefined' && EDS && typeof EDS.attachSplitter === 'function') {
        const handle = document.createElement('div');
        handle.id = 'topoSplitHandle';
        handle.className = 'eds-splitter eds-splitter-h';
        handle.title = '拖动调整拓扑画布与检查器宽度（双击恢复默认）';
        handle.setAttribute('aria-label', '调整拓扑画布与检查器宽度');
        workarea.insertBefore(handle, topoIns);
        EDS.attachSplitter(handle, {
          direction: 'horizontal',
          targetEl: workarea,
          sizeEl: topoIns,
          cssVar: '--topo-inspector-w',
          label: '调整拓扑画布与检查器宽度',
          invert: true,
          min: 220,
          max: () => Math.max(320, Math.floor((workarea.clientWidth || 900) * 0.58)),
          storageKey: 'eds.split.topoInspector',
          onResize: () => {
            if (graph && typeof graph.resize === 'function') graph.resize();
          },
        });
      }
      const pathsEl = $('topoPaths');
      const pathsSplitHandle = $('topoPathsSplitHandle');
      if (topoIns && pathsEl && pathsSplitHandle && typeof EDS !== 'undefined' && EDS && typeof EDS.attachSplitter === 'function') {
        EDS.attachSplitter(pathsSplitHandle, {
          direction: 'vertical',
          targetEl: pathsEl,
          sizeEl: pathsEl,
          cssVar: '--topo-paths-h',
          label: '调整通路列表高度',
          activeClass: 'is-resized',
          min: 80,
          max: () => Math.max(180, Math.floor((topoIns.clientHeight || 500) * 0.72)),
          storageKey: 'eds.split.topoPaths',
        });
      }
      if ($('btnTopoTogglePaths')) {
        $('btnTopoTogglePaths').addEventListener('click', () => setPathsCollapsed(!pathsCollapsed));
      }
      if ($('btnTopoQueryCollapse')) {
        $('btnTopoQueryCollapse').addEventListener('click', () => setQueryCollapsed(true));
      }
      if ($('btnTopoQueryExpand')) {
        $('btnTopoQueryExpand').addEventListener('click', () => setQueryCollapsed(false));
      }
      if (typeof Router !== 'undefined' && Router && typeof Router.registerFullWidth === 'function') {
        Router.registerFullWidth('topology', {
          title: '板级拓扑',
          bodyClass: 'topo-standalone-active',
          activate,
          deactivate,
          isOpen: () => opened,
        });
      }
      $('btnTopoExtract').addEventListener('click',() => extract({ triggerSource: 'manual' }));
      $('btnTopoLocate').addEventListener('click',locate);
      $('topoDetails').addEventListener('click',ev => {
        const row = closestControl(ev, '[data-branch]');
        if (!row || !selection?.bundle) return;
        const e = selection.bundle[Number(row.dataset.branch)];
        select(e.membership ? branch(e.membership,viewEdges) : asEdge(e),true);
      });
      $('topoModes').addEventListener('click',ev => {
        if (!(ev.target instanceof HTMLElement)) return;
        if (!ev.target.dataset.mode) return;
        mode = ev.target.dataset.mode;
        layers.reset(mode);
        directory = false;
        $('topoCategory').value = '';
        EpTelemetry.track('topology.view',{ view:mode });
        render();
      });
      $('topoPaths').addEventListener('click',ev => {
        const row = closestControl(ev, '[data-index]');
        if (row) {
          select(rows[Number(row.dataset.index)],true);
          EpTelemetry.track('topology.select',{ view:mode });
        }
      });
      $('topoPaths').addEventListener('dblclick',locate);
      $('topoSearchInput').addEventListener('input',()=>{
        if (standardView() && $('topoSearchInput').value) inspector(true);
        render();
      });
      $('topoCategory').addEventListener('change',() => {
        directory = Boolean($('topoCategory').value);
        if (standardView() && directory) inspector(true);
        EpTelemetry.track('topology.category',{ filtered:directory });
        render();
      });
      $('btnTopoDirectory').addEventListener('click',() => {
        directory = !directory;
        if (!directory) $('topoCategory').value = '';
        render();
      });
      $('chkTopoPassSeries').addEventListener('change',() => {
        EpTelemetry.track('topology.series',{ enabled:passSeries() });
        if (mode === 'query' && query) find();
        else render();
      });
      $('topoHops').innerHTML = Array.from({length:8},(_,i) => '<option>'+(i+1)+'</option>').join('');
      $('topoHops').value = '6';
      const qForm = $('topoQuery');
      if (qForm && !$('topoQueryLimit')) {
        const extraWrap = document.createElement('div');
        extraWrap.className = 'topo-query-extra';
        extraWrap.innerHTML =
          '<label class="field-group"><span>返回条数</span><input id="topoQueryLimit" class="num-input" type="number" min="1" max="200" step="1" value="50" style="width:54px;" aria-label="最大返回条数" /></label>' +
          '<label class="field-group"><span>网络筛选</span><input id="topoQueryNetFilter" class="num-input" type="text" placeholder="可选网络名" style="width:96px;" aria-label="寻路网络筛选" /></label>' +
          '<label class="field-group" title="以器件中心距筛选同一供电网络的附近去耦。留空为 10 mm，不改变电源轨去耦总数。"><span>去耦邻近半径(mm)</span><input id="topoDecapRadiusMm" class="num-input" type="number" min="0.5" max="100" step="any" placeholder="10" style="width:58px;" aria-label="去耦邻近半径毫米" /></label>';
        const collapseBtn = $('btnTopoQueryCollapse');
        if (collapseBtn && collapseBtn.parentNode === qForm) {
          qForm.insertBefore(extraWrap, collapseBtn);
        } else {
          qForm.appendChild(extraWrap);
        }
        const rerunQueryIfActive = () => {
          if (mode === 'query' && data && $('topoFromSelect').value.trim() && $('topoToSelect').value) {
            find();
          }
        };
        $('topoQueryLimit').addEventListener('change', rerunQueryIfActive);
        $('topoQueryNetFilter').addEventListener('change', rerunQueryIfActive);
        $('topoDecapRadiusMm').addEventListener('input', updateExport);
        $('topoDecapRadiusMm').addEventListener('change', () => {
          if (data && radiusChanged()) extract({radiusOnly:true});
        });
      }
      fromCombo.bind();
      toCombo.bind();
      syncFindButton();
      $('topoQuery').addEventListener('submit',ev => { ev.preventDefault(); find(); });
      for (const [ext,id] of Object.entries(exports)) $('btnTopoExport'+id).addEventListener('click',() => {
        closeMenus();
        download(ext);
      });
      Bus.on('context',() => {
        if (data && currentToken !== state.boardToken) invalidate();
        else if (!data) {
          $('topoSource').textContent = state.boardToken ? '工程已读取 · 待解析' : '等待读取工程';
          render();
        }
        if (opened && state.autoAnalyzeOnLoad && state.boardToken && currentToken !== state.boardToken && !$('btnTopoExtract').disabled) {
          extract({ triggerSource: 'auto' });
        }
      });
      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.registerHandler === 'function') {
        EpConfigBus.registerHandler('topology', {
          domains: ['power_intent', 'topology_query'],
          isActive: () => opened,
          onInvalidate: () => {
            integrityCache = null;
            if (!opened) invalidate();
          },
          onReload: () => {
            if (opened && state.boardToken && !$('btnTopoExtract').disabled) {
              extract({ triggerSource: 'auto' });
            }
          },
        });
      }
      invalidate();
    }
    function forIntegrity(token, refresh = false) {
      const read = state.boardReadVersion, intent = state.intentData, entry = integrityCache;
      if (!refresh && entry?.token === token && entry.read === read && entry.intent === intent) {
        return entry.promise;
      }
      return cacheTopology(token, read, intent, request({board_token:token}));
    }
    return { forIntegrity, open, close, bind, invalidate, markStale, syncLayout, openStyleEditor:(n,o)=>openStyleEditor?.(n,o), isOpen:() => opened, redraw:() => graph?.requestDraw() };
  })();
