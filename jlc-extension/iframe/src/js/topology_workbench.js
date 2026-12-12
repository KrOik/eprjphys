  // Layer assignment uses an acyclic subset of the graph for positioning only.
  // Feedback and bidirectional connections remain visible and selectable.
  function TopologyGraph(canvas, onSelect, onLocate) {
    const ctx = canvas.getContext('2d');
    const width = 166, height = 108, pitch = 306, step = 144;
    let boxes = new Map(), links = [], bounds, selected = new Set(), chosen = new Set();
    let zoom = 1, dx = 0, dy = 0, drag, frame, hits = [];
    const interaction = kind => EpTelemetry.recordCanvasInteraction('topology', kind);
    const styles = { power: ['--series-4', []], data: ['--series-1', [7, 3]], clock: ['--series-3', [6, 3, 1, 3]] };

    function layout(nodes, edges, route = []) {
      boxes = new Map(nodes.map(n => [n.refdes, { n, layer: 0, before: new Set(), after: new Set() }]));
      // Orient reversible channels along the selected cascade. The pin pairs stay
      // in the original edge object for inspection and cross-probing.
      const spine = new Map(route.map((hop,i) => [hop.edge_id,{ ...hop, i }]));
      links = edges.filter(e => boxes.has(e.source_ref) && boxes.has(e.target_ref))
        .sort((a,b) => (spine.get(a.edge_id)?.i ?? Infinity) - (spine.get(b.edge_id)?.i ?? Infinity));
      function endpoints(e) {
        const hop = spine.get(e.edge_id) || e;
        return [boxes.get(hop.source_ref), boxes.get(hop.target_ref)];
      }
      function reaches(a, b) {
        const todo = [a], seen = new Set(todo);
        while (todo.length) {
          const v = todo.pop();
          if (v === b) return true;
          v.after.forEach(w => { if (!seen.has(w)) { todo.push(w); seen.add(w); } });
        }
        return false;
      }
      for (const e of links) {
        const [a,b] = endpoints(e);
        if (reaches(b, a)) continue;
        a.after.add(b);
        b.before.add(a);
      }
      const queue = [], layers = [];
      for (const box of boxes.values()) {
        box.remaining = box.before.size;
        if (!box.remaining) queue.push(box);
      }
      for (const box of queue) {
        const row = layers[box.layer] || (layers[box.layer] = []);
        box.order = row.length;
        row.push(box);
        for (const next of box.after) {
          next.layer = Math.max(next.layer, box.layer + 1);
          if (!--next.remaining) queue.push(next);
        }
      }
      for (let sweep = 0; sweep < 4; sweep++) {
        for (const row of sweep % 2 ? layers.slice().reverse() : layers) {
          for (const b of row) {
            const near = [...(sweep % 2 ? b.after : b.before)];
            b.mean = near.length ? near.reduce((s, v) => s + v.order, 0) / near.length : b.order;
          }
          row.sort((a, b) => a.mean - b.mean);
          row.forEach((b, i) => { b.order = i; });
        }
      }
      for (const e of links) {
        const [start,end] = endpoints(e);
        if (!start.outputs) start.outputs = new Map();
        start.outputs.set(e.edge_id,end);
      }
      const rows = Math.max(1, ...layers.map(l => l.length));
      layers.forEach((row, i) => row.forEach((b, j) => {
        b.x = i * pitch;
        b.y = (j + (rows - row.length) / 2) * step;
      }));
      bounds = { w: Math.max(0, layers.length - 1) * pitch + width, h: (rows - 1) * step + height };
      fit();
    }

    function fit() {
      if (!bounds || !canvas.clientWidth) return;
      zoom = Math.max(.025, Math.min(1.3, (canvas.clientWidth - 32) / bounds.w, (canvas.clientHeight - 32) / bounds.h));
      dx = (canvas.clientWidth - zoom * bounds.w) / 2;
      dy = (canvas.clientHeight - zoom * bounds.h) / 2;
      requestDraw();
    }
    function requestDraw() {
      if (!frame) frame = requestAnimationFrame(() => { frame = null; draw(); });
    }
    function highlight(refs, ids) {
      selected = new Set(refs);
      chosen = new Set(ids);
      requestDraw();
    }

    function draw() {
      const w = canvas.clientWidth, h = canvas.clientHeight;
      if (!w || !h) return;
      const dpr = window.devicePixelRatio || 1;
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      const css = getComputedStyle(canvas);
      const color = name => css.getPropertyValue(name).trim();
      const paper = color('--bg-recessed'), ink = color('--text-primary');
      const muted = color('--text-secondary'), accent = color('--accent-fg');
      const meta = parseFloat(color('--fs-meta')), ui = color('--font-ui');
      const font = (size, bold) => (bold ? '600 ' : '') + Math.max(meta, size * zoom) + 'px ' + ui;
      function rect(x, y, w, h, fill, stroke, radius = 3) {
        ctx.beginPath();
        ctx.roundRect(x, y, w, h, radius);
        ctx.fillStyle = fill;
        ctx.fill();
        if (stroke) { ctx.strokeStyle = stroke; ctx.stroke(); }
      }
      function label(text, x, y, max, paint, right = false) {
        if (!text || max < meta) return;
        let s = text;
        if (ctx.measureText(s).width > max) {
          while (s.length && ctx.measureText(s + '…').width > max) s = s.slice(0, -1);
          s += '…';
        }
        ctx.fillStyle = paint;
        ctx.textAlign = right ? 'right' : 'left';
        ctx.fillText(s, x, y);
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.fillStyle = paper;
      ctx.fillRect(0, 0, w, h);
      ctx.textBaseline = 'middle';
      hits = [];
      const bw = width * zoom, bh = height * zoom, badges = [];
      const paths = links.slice().sort((a, b) => Number(chosen.has(a.edge_id)) - Number(chosen.has(b.edge_id)));
      const occupied = [];
      boxes.forEach(b => {
        b.left = dx + b.x * zoom;
        b.top = dy + b.y * zoom;
        occupied.push([b.left, b.top, bw, bh]);
      });
      for (const e of paths) {
        const left = boxes.get(e.source_ref), right = boxes.get(e.target_ref);
        const [a,b] = left.outputs?.has(e.edge_id) ? [left,right] : [right,left];
        const active = chosen.has(e.edge_id);
        const [token, dash] = styles[e.domain], paint = color(token);
        const x1 = a.left + bw, x2 = b.left, y1 = a.top + bh * .66, y2 = b.top + bh * .66;
        const bend = Math.max(24 * zoom, Math.abs(x2 - x1) * .45);
        ctx.globalAlpha = active ? 1 : chosen.size ? .31 : .72;
        ctx.lineWidth = active ? 2.6 : 1.35;
        ctx.setLineDash(dash);
        ctx.strokeStyle = paint;
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.bezierCurveTo(x1 + bend, y1, x2 - bend, y2, x2, y2);
        ctx.stroke();
        ctx.setLineDash([]);
        function arrow(x, y, sign) {
          ctx.beginPath();
          ctx.moveTo(x - sign * 8, y - 4);
          ctx.lineTo(x - sign * 2, y);
          ctx.lineTo(x - sign * 8, y + 4);
          ctx.stroke();
        }
        if (zoom > .25 || active) {
          arrow(x2, y2, 1);
          if (e.direction === 'bidirectional') arrow(x1, y1, -1);
        }
        if ((zoom > .45 && (!chosen.size || zoom > .85)) || active) badges.unshift({ e, paint, active, x: (x1+x2)/2, y: (y1+y2)/2 });
      }
      ctx.lineWidth = 1;
      ctx.font = font(11, true);
      for (const { e, paint, active, x, y } of badges) {
        const counts = e.component_counts;
        const suffix = ' · 串' + counts.series + ' 并' + counts.shunt;
        const text = e.label + suffix;
        const size = Math.min(Math.max(120, zoom * 134), ctx.measureText(text).width + 14);
        const tall = Math.max(20, zoom * 21);
        const l = x - size/2;
        const top = [0, -1, 1, -2, 2, -3, 3].map(i => y - tall/2 + i*(tall+3)).find(t =>
          !occupied.some(([a,b,c,d]) => l < a+c+2 && l+size+2 > a && t < b+d+2 && t+tall+2 > b));
        if (top === undefined) continue;
        occupied.push([l,top,size,tall]);
        ctx.globalAlpha = chosen.size && !active ? .5 : 1;
        rect(l, top, size, tall, paper, paint, tall/2);
        label(e.label, l+6, top+tall/2, size-12-ctx.measureText(suffix).width, paint);
        label(suffix, l+size-6, top+tall/2, size-12, paint, true);
        hits.push({ x:l, y:top, w:size, h:tall, edge:e, title:text + '\n' + e.nets.join(' · ') });
      }
      ctx.globalAlpha = 1;
      for (const {n,left:x,top:y} of boxes.values()) {
        if (x > w || y > h || x+bw < 0 || y+bh < 0) continue;
        const active = selected.has(n.refdes);
        ctx.lineWidth = active ? 2 : 1;
        rect(x,y,bw,bh,paper,active ? accent : color('--border-control-hi'));
        const inset = Math.max(4, 8*zoom);
        const header = zoom < .38 ? bh : Math.max(19, 26*zoom);
        rect(x+1,y+1,bw-2,header-2,active ? color('--int-selected-bg') : color('--bg-header'));
        ctx.font = font(14,true);
        const used = ctx.measureText(n.refdes).width;
        label(n.refdes,x+inset,y+header/2,bw-inset*2,active ? accent : ink);
        ctx.font = font(11,false);
        const category = n.category_zh || n.role_label_zh;
        const inline = bw-inset*3-used >= ctx.measureText(category).width;
        if (inline) label(category,x+bw-inset,y+header/2,bw-inset*3-used,active ? accent : muted,true);
        if (zoom >= .38) {
          const caption = n.kind === 'clock_source' ? n.value : n.model || n.value;
          label(inline ? caption : category,x+inset,y+header+11*zoom+3,bw-inset*2,ink);
          const ports = [
            [...n.input_ports,...n.power_ports.filter(p => p.direction === 'power_in')],
            [...n.output_ports,...n.bidir_ports,...n.power_ports.filter(p => p.direction === 'power_out')],
          ];
          ports.forEach((side,i) => {
            const px = i ? x+bw : x;
            const py = y+bh*.66;
            ctx.fillStyle = active ? accent : muted;
            ctx.beginPath(); ctx.arc(px,py,3,0,Math.PI*2); ctx.fill();
            if (zoom < .45) return;
            const labels = side.map(p => p.bus_group || p.net || p.pin_name);
            const main = side.find(p => p.bus_group)?.bus_group || labels.find(v => !v.startsWith('$'));
            const tx = px + (i ? -inset : inset);
            label((i ? (zoom < .7 ? '出 ' : '出/双 ') : '入 ') + side.length,tx,Math.max(y+header+24,py),bw/2-inset,muted,i);
            if (zoom < .65) return;
            label(main || labels[0],tx,py+Math.max(14,17*zoom),bw/2-inset,ink,i);
          });
        }
        hits.push({ x, y, w:bw, h:bh, node:n, title:[n.refdes,category,n.model,n.supplier_part,n.package || n.footprint].filter(Boolean).join(' · ') });
      }
      $('topoZoom').textContent = Math.round(zoom*100) + '%';
      EpWatermark.stampCanvasTile(ctx);
    }
    const hit = ev => hits.find(b => ev.offsetX>=b.x && ev.offsetX<=b.x+b.w && ev.offsetY>=b.y && ev.offsetY<=b.y+b.h);
    canvas.addEventListener('wheel', ev => {
      ev.preventDefault();
      const next = Math.max(.025,Math.min(3, zoom*Math.exp(-ev.deltaY*.0015)));
      dx = ev.offsetX - (ev.offsetX-dx)*next/zoom;
      dy = ev.offsetY - (ev.offsetY-dy)*next/zoom;
      zoom = next;
      requestDraw(); interaction('zoom');
    }, { passive:false });
    canvas.addEventListener('pointerdown', ev => {
      canvas.setPointerCapture(ev.pointerId);
      drag = { x:ev.clientX, y:ev.clientY, dx, dy };
    });
    canvas.addEventListener('pointermove', ev => {
      if (!drag) {
        const item = hit(ev);
        canvas.title = item ? item.title : '';
        return;
      }
      dx = drag.dx + ev.clientX - drag.x;
      dy = drag.dy + ev.clientY - drag.y;
      requestDraw();
    });
    canvas.addEventListener('pointercancel', () => { drag = null; });
    canvas.addEventListener('pointerup', ev => {
      if (!drag) return;
      const click = Math.hypot(dx-drag.dx,dy-drag.dy) < 4;
      drag = null;
      if (click && hit(ev)) onSelect(hit(ev));
      interaction(click ? 'click' : 'pan');
    });
    canvas.addEventListener('dblclick', ev => { if (hit(ev)) onLocate(); });
    new ResizeObserver(fit).observe(canvas);
    new MutationObserver(requestDraw).observe(document.documentElement, { attributes:true, attributeFilter:['data-theme'] });
    return { layout, highlight, fit, requestDraw };
  }


  const TopologyWorkbench = (() => {
    let graph, opened = false, data, source, currentToken, generation = 0;
    let viewNodes = [], viewEdges = [], directory = false;
    let mode = 'all', selection, rows = [], query = null, results = [];
    const esc = escapeHtml;
    const list = values => values.map(v => esc(String(v))).join('、') || '—';
    const unique = values => [...new Set(values.filter(Boolean))];
    const domains = { all:'级联通路', power:'电源轨', data:'数据通路', clock:'时钟分支', query:'寻路结果' };
    const directions = { input:'输入', output:'输出', bidirectional:'双向', passive:'无源', power_in:'受电', power_out:'供电', ground:'地' };
    const exports = { md:'Md', csv:'Csv', json:'Json' };
    const request = payload => bridgeRequest('/api/v1/topology/extract', 'POST', payload, { timeoutMs:60000 });
    const passSeries = () => $('chkTopoPassSeries').checked;

    function metrics() {
      const s = data && data.summary;
      const values = [
        ['topo_core_nodes_count', '核心器件', s && s.core_nodes],
        ['topo_power_rails_count', '电源轨', s && s.power_rails],
        ['topo_data_paths_count', '数据通路', s && s.data_paths],
        ['topo_selected_components_count', '选中元件', selection && selection.refs.length],
      ];
      $('topoMetrics').innerHTML = values.map(([metricKey,label,value]) =>
        EDS.MetricAtom({ metricKey,label,value,digits:0,compact:true,scopeLabel:metricKey.includes('selected') ? '当前' : '全板' })
      ).join('');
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
      const info = rail ? '第 ' + (item.depth + 1) + ' 级 · 去耦 ' + item.decoupling_cap_refs.length + ' · 负载 ' + item.load_refs.length
                        : item.source_value + ' · 负载电容 ' + item.load_cap_refs.length;
      const details = rail
        ? [['电感 / 磁珠',item.inductor_or_bead_refs],['保护',item.protection_refs],['去耦',item.decoupling_cap_refs],['负载',item.load_refs]]
        : [['时钟网络',item.nets],['负载电容',item.load_cap_refs],['阻尼电阻',item.damping_resistor_refs],['下游',item.downstream_fanout.map(f => f.target_ref)]];
      return { title, info, refs:unique(refs), nets, ids:links.map(e => e.edge_id), details };
    }
    function select(item, focus = false) {
      if (focus && item.node) {
        const edges = viewEdges.filter(e => e.source_ref === item.node.refdes || e.target_ref === item.node.refdes);
        const refs = new Set([item.node.refdes, ...edges.flatMap(e => [e.source_ref,e.target_ref])]);
        graph.layout(viewNodes.filter(n => refs.has(n.refdes)),edges);
      } else if (focus && item.ids.length) {
        const edges = viewEdges.filter(e => item.ids.includes(e.edge_id));
        const refs = new Set(edges.flatMap(e => [e.source_ref, e.target_ref]));
        graph.layout(viewNodes.filter(n => refs.has(n.refdes)), edges, item.hops);
      }
      selection = item;
      graph.highlight(item ? item.refs : [], item ? item.ids : []);
      $('btnTopoLocate').disabled = !item || !canLocateBoardInEda();
      $('btnTopoLocate').title = canLocateBoardInEda() ? '定位当前选择' : '同步当前 EDA 工程后可定位';
      $('topoPaths').querySelectorAll('button').forEach((b,i) => b.setAttribute('aria-pressed',String(rows[i] === item)));
      metrics();
      let html = '选择器件查看引脚，或选择通路查看逐跳元件。';
      if (item) {
        html = '<strong>' + esc(item.title) + '</strong><span class="topo-note">' + esc(item.info) + '</span>';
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
          html += '<div class="topo-note">附近去耦 ' + list(n.local_decoupling_refs) + '</div>' +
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
      $('topoDetails').scrollTop = 0;
    }
    function locate() {
      if (!selection || !canLocateBoardInEda() || currentToken !== state.boardToken) return;
      const nets = selection.nets.filter(n => data.net_directory[n]?.net_class !== 'ground');
      const n = selection.node;
      EpTelemetry.recordCanvasInteraction('topology','highlight');
      locateInEda(nets[0] || '', null, n && n.x_mm != null ? n.x_mm * MIL_PER_MM : null,
        n && n.y_mm != null ? n.y_mm * MIL_PER_MM : null,
        { refdesList:selection.refs, netList:nets, label:selection.title, layer:n && n.layer });
    }
    function render() {
      const search = $('topoSearchInput').value.trim().toUpperCase();
      const match = text => !search || text.toUpperCase().includes(search);
      $('topoQuery').hidden = mode !== 'query';
      $('topoModes').querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed',String(mode === b.dataset.mode)));
      $('topoListTitle').textContent = directory ? '器件目录' : domains[mode];
      $('btnTopoDirectory').textContent = directory ? '返回通路' : '器件目录';
      $('btnTopoDirectory').setAttribute('aria-pressed',String(directory));
      for (const ext of Object.values(exports)) $('btnTopoExport'+ext).disabled = !data;
      const badge = $('railBadgeTopology');
      badge.textContent = data ? String(data.nodes.length) : '';
      badge.className = 'eds-rail-badge' + (data ? ' show info' : '');
      $('topoTech').textContent = data ? [data.source_kind, ...data.parse_warnings].join(' · ') : '';
      let edges = [], nodes = [];
      rows = [];
      let message = '读取工程后，点击「解析板级拓扑」查看器件连接。';
      if (data) {
        const queryIds = new Set(results.flatMap(p => p.edge_ids));
        edges = data.edges.filter(e => (mode === 'all' || mode === e.domain || (mode === 'query' && queryIds.has(e.edge_id))) &&
          (passSeries() || !e.series_components.length));
        const ids = new Set(edges.map(e => e.edge_id));
        if (mode === 'power' || mode === 'clock') {
          rows = data[mode+'_tree'].filter(s => passSeries() || !(s.damping_resistor_refs || []).length).map(s => branch(s,edges));
        } else {
          rows = (mode === 'query' ? results : data.data_paths).filter(p => p.edge_ids.every(id => ids.has(id))).map(asPath);
        }
        if (!rows.length && mode !== 'query') rows = edges.map(asEdge);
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
        nodes = data.nodes.filter(n => visible.has(n.refdes) || (mode === 'all' && matches.has(n.refdes)));
        if (directory) {
          rows = nodes.filter(n => matches.has(n.refdes)).sort((a,b) => a.category_zh.localeCompare(b.category_zh,'zh-CN')).map(asNode);
        }
        message = nodes.length ? '' : mode === 'query' ? (query ? '未找到符合条件的通路' : '选择起点和终点后查找通路') : '当前视图没有匹配的器件连接';
      }
      $('topoMessage').textContent = message;
      $('topoListCount').textContent = String(rows.length);
      $('topoPaths').innerHTML = rows.map((r,i) => '<button type="button" class="topo-row" data-index="'+i+'"><span>' +
        (r.node ? esc(r.node.supplier_part) : r.refs.length + ' 颗') + '</span><strong>' + esc(r.title) + '</strong><small>' + esc(r.info) +
        (r.hint ? ' · ' + esc(r.hint) : '') + '</small></button>').join('');
      $('topoPaths').scrollTop = 0;
      viewNodes = nodes;
      viewEdges = edges;
      graph.layout(nodes,edges,rows[0]?.hops);
      select(rows[0]);
    }
    function invalidate() {
      generation++;
      data = source = query = null;
      results = [];
      $('topoSource').textContent = state.boardToken ? '工程已读取 · 待解析' : '等待读取工程';
      $('btnTopoExtract').disabled = false;
      $('btnTopoExtract').textContent = '解析板级拓扑';
      $('topoFromSelect').value = $('topoSearchInput').value = '';
      $('topoStarts').innerHTML = $('topoToSelect').innerHTML = '';
      $('topoCategory').innerHTML = '<option value="">全部类目</option>';
      directory = false;
      render();
    }
    async function extract() {
      const ticket = ++generation, token = state.boardToken;
      $('btnTopoExtract').disabled = true;
      $('topoSource').textContent = '正在解析器件与网络…';
      try {
        const input = {};
        if (!token || canLocateBoardInEda()) {
          const live = await readHostProjectPinoutSafe();
          if (live) input.eda_netlist = live;
        }
        if (token) input.board_token = token;
        if (!token && !input.eda_netlist) throw new Error('请先同步当前 PCB 或打开本地工程。');
        const reply = await request(input);
        if (ticket !== generation || token !== state.boardToken) return;
        data = reply;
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
        const option = v => '<option value="'+esc(v)+'">'+esc(v)+'</option>';
        $('topoStarts').innerHTML = refs.concat(Object.keys(data.net_directory).filter(n => data.net_directory[n].net_class !== 'ground')).map(option).join('');
        $('topoToSelect').innerHTML = data.nodes.map(n => '<option value="'+esc(n.refdes)+'">'+esc(n.refdes+' · '+n.category_zh)+'</option>').join('');
        const chain = data.data_paths[0]?.node_chain || refs;
        $('topoFromSelect').value = chain[0] || '';
        $('topoToSelect').value = chain[chain.length-1] || '';
        render();
      } catch (err) {
        if (ticket === generation) $('topoSource').textContent = err.message || '解析失败';
      } finally {
        if (ticket === generation) $('btnTopoExtract').disabled = false;
      }
    }
    async function find() {
      if (!data) return;
      if ($('btnTopoExtract').disabled) return;
      const ticket = ++generation;
      const params = { from_ref:$('topoFromSelect').value.trim(), to_ref:$('topoToSelect').value,
        max_hops:Number($('topoHops').value), include_power_in_query:$('topoPowerQuery').checked };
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
      } catch (err) { showErrorBanner(err,'寻路失败'); }
    }
    async function download(ext) {
      if (!data) return;
      try {
        const reply = await request({ ...source, ...(mode === 'query' ? query : {domain:mode}),
          pass_series:passSeries(), export_format:ext });
        const text = ext === 'json' ? JSON.stringify(reply.report,null,2) : reply.report;
        downloadTextBlob(text, 'board_topology.'+ext, {md:'text/markdown',csv:'text/csv',json:'application/json'}[ext]);
      } catch (err) { showErrorBanner(err,'导出失败'); }
    }

    function toggle(value) {
      opened = value;
      document.querySelector('.eds-body').classList.toggle('topo-standalone-active',value);
      $('btnRailTopology').classList.toggle('active',value);
      $('btnRailTopology').setAttribute('aria-pressed',String(value));
    }
    function close() {
      if (!opened) return;
      toggle(false);
      EpTelemetry.trackWorkspaceSwitch('topology',Router.current(),'rail');
    }
    function open(trigger = 'rail') {
      if (opened) return;
      const prev = GndWorkbench.isOpen() ? 'gnd_return' : Router.current();
      GndWorkbench.close();
      toggle(true);
      $('edsRail').querySelectorAll('[data-ws]').forEach(b => {
        b.classList.remove('active');
        b.setAttribute('aria-selected','false');
      });
      if (data && currentToken !== state.boardToken) invalidate();
      graph.fit();
      EpTelemetry.trackWorkspaceSwitch(prev,'topology',trigger);
    }
    function bind() {
      graph = TopologyGraph($('topoGraphCanvas'), hit => {
        const n = hit.node;
        select(n ? asNode(n) : asEdge(hit.edge));
      }, locate);
      $('btnRailTopology').addEventListener('click',() => open());
      $('btnTopoExtract').addEventListener('click',extract);
      $('btnTopoFit').addEventListener('click',() => graph.layout(viewNodes,viewEdges,selection?.hops));
      $('btnTopoLocate').addEventListener('click',locate);
      $('topoModes').addEventListener('click',ev => {
        if (!ev.target.dataset.mode) return;
        mode = ev.target.dataset.mode;
        directory = false;
        $('topoCategory').value = '';
        EpTelemetry.track('topology.view',{ view:mode });
        render();
      });
      $('topoPaths').addEventListener('click',ev => {
        const row = ev.target.closest('[data-index]');
        if (row) {
          select(rows[Number(row.dataset.index)],true);
          EpTelemetry.track('topology.select',{ view:mode });
        }
      });
      $('topoPaths').addEventListener('dblclick',locate);
      $('topoSearchInput').addEventListener('input',render);
      $('topoCategory').addEventListener('change',() => {
        directory = Boolean($('topoCategory').value);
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
      $('topoQuery').addEventListener('submit',ev => { ev.preventDefault(); find(); });
      for (const [ext,id] of Object.entries(exports)) $('btnTopoExport'+id).addEventListener('click',() => download(ext));
      Bus.on('context',() => { if (data && currentToken !== state.boardToken) invalidate(); });
      Bus.on('navigate',close);
      invalidate();
    }
    return { open, close, bind, invalidate, isOpen:() => opened, redraw:() => graph?.requestDraw() };
  })();
