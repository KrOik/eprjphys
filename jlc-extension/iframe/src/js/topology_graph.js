  // Index the full board once. Filtering and grouping can hide an endpoint.
  function topologyPinTraces({nodes,edges,net_directory:directory = {}}) {
    const ports = new Map(), lines = new Map(), rails = new Map();
    for (const n of nodes) {
      for (const p of [...n.input_ports,...n.output_ports,...n.bidir_ports,...n.power_ports]) {
        if (!p.pin_number) continue;
        const id = n.refdes+'.'+p.pin_number;
        const text = [id,p.pin_name!==p.pin_number && p.pin_name,p.net].filter(Boolean).join(' · ');
        ports.set(id,{n,p,text,paths:new Set(),direct:new Set(),indirect:false});
      }
    }
    // Ground is not a signal edge. Only resolve the resistor on a private LED leg.
    for (const [net,d] of Object.entries(directory)) {
      if (!['ground','power'].includes(d.net_class)) continue;
      for (const id of d.pins) {
        const ref = id.slice(0,id.lastIndexOf('.'));
        if (!rails.has(ref)) rails.set(ref,[]);
        rails.get(ref).push({id,net,kind:d.net_class});
      }
    }
    for (const [id,t] of ports) {
      const d = directory[t.p.net];
      if (!d || d.pins.length!==2 || !d.pins.includes(id) || !['ground','power_in'].includes(t.p.direction)) continue;
      if (['ground','power'].includes(d.net_class)) continue;
      const other = d.pins.find(x => x!==id);
      if (!other) continue;
      const ref = other.slice(0,other.lastIndexOf('.')), ends = rails.get(ref);
      if (!d.shunt_refs.includes(ref) || ends?.length!==1 || ends[0].kind!==(t.p.direction==='ground'?'ground':'power')) continue;
      t.paths.add(other+' — '+ends[0].id+' · '+ends[0].net);
      t.indirect = true;
    }
    for (const e of edges) {
      const rows = [];
      for (const pair of e.pin_pairs) {
        const a = e.source_ref+'.'+pair.source_pin, b = e.target_ref+'.'+pair.target_pin;
        const x = ports.get(a), y = ports.get(b);
        if (!x || !y || x.p.net!==pair.source_net || y.p.net!==pair.target_net) {
          rows.push('');
          continue;
        }
        const indirect = x.p.net!==y.p.net;
        // A bundled edge can have different series parts for each pin pair.
        const links = indirect ? (e.series_components || []).filter(c =>
          c.nets.includes(x.p.net) && c.nets.includes(y.p.net)) : [];
        const via = links.length===1 ? links[0].refdes+' — ' : '';
        rows.push(x.text+' — '+via+y.text);
        for (const [local,peer,ref] of [[x,y,b],[y,x,a]]) {
          local.paths.add(via+peer.text);
          local.indirect ||= indirect;
          if (!indirect && e.domain!=='power' && ['mcu_soc','transceiver_ic','power_converter','power_switch'].includes(peer.n.kind)) {
            local.direct.add(ref);
          }
        }
      }
      lines.set(e.edge_id,rows);
    }
    return {ports,lines};
  }

  // Incoming/outgoing are layout sides. A selected edge can run backwards
  // across a card or share a bundle with a completely different port.
  function topologyPortColumns(box, chosen, traces) {
    const n = box.n;
    const indicator = n.category_zh === '电源指示灯';
    const control = n.category_zh==='指示灯' && n.input_ports.length===1 &&
      n.power_ports.length===1 && !n.output_ports.length && !n.bidir_ports.length;
    const lowSide = control && n.power_ports[0].direction==='power_in';
    const columns = control ? (lowSide ? [n.power_ports,n.input_ports] : [n.input_ports,n.power_ports]) : [
      [...n.input_ports,...n.power_ports.filter(p => p.direction === 'power_in')],
      [...n.output_ports,...n.bidir_ports,...n.power_ports.filter(p => p.direction === (indicator ? 'ground' : 'power_out'))],
    ];
    const labels = new Map();
    if (chosen.size) {
      for (const wire of [...box.incoming,...box.outgoing]) {
        for (const e of wire.edges) {
          if (!chosen.has(e.edge_id)) continue;
          const side = e.source_ref === n.refdes ? 'source' : 'target';
          if (e[side+'_ref'] !== n.refdes) continue;
          for (const pair of e.pin_pairs) labels.set(pair[side+'_pin'],e.label);
        }
      }
    }
    return columns.map((pins,i) => {
      const title = indicator || control ? (i ? '回流' : lowSide || indicator ? '受电' : '输入') : (i ? '出/双' : '入');
      const pin = pins.find(p => labels.has(p.pin_number)) || pins.find(p => p.bus_group) || pins[0];
      const result = {title:title+' '+pins.length,name:pin && (labels.get(pin.pin_number) || pin.bus_group || pin.net)};
      const t = pin && traces?.ports.get(n.refdes+'.'+pin.pin_number);
      if (t && t.p.net===pin.net) {
        if (t.indirect || indicator || control) result.name = pin.net;
        if (!t.indirect && t.direct.size===1 && n.category_zh==='指示灯') result.name = [...t.direct][0];
        result.tooltip = [t.text,...Array.from(t.paths,s=>'↳ '+s)].join('\n');
      }
      return result;
    });
  }

  function TopologyGraph(canvas, onSelect, onExpand) {
    const ctx = canvas.getContext('2d'), map = $('topoMap'), mini = map.getContext('2d');
    const interaction = kind => EpTelemetry.recordCanvasInteraction('topology',kind);
    const expanded = new Set();
    const tip = $('topoHover');
    const TEXT_CACHE_LIMIT = 2000;
    const GRID_CELL = 64;
    let clickReady = false, firstTarget, hoverPoint;
    let roles, traces, drawOrder = [];
    const sizes = new WeakMap(), textWidths = new Map();
    let portColumnsCache = new WeakMap();
    function measureSurface(surface) {
      const w = surface.clientWidth, h = surface.clientHeight;
      const dpr = window.devicePixelRatio || 1;
      const prev = sizes.get(surface);
      const changed = !prev || prev.w !== w || prev.h !== h || prev.dpr !== dpr;
      const next = {w,h,dpr};
      sizes.set(surface,next);
      return {w,h,dpr,changed};
    }
    function canvasSize() {
      const dim = sizes.get(canvas);
      return dim && dim.w && dim.h ? dim : measureSurface(canvas);
    }
    function getPortColumns(box) {
      let cols = portColumnsCache.get(box);
      if (!cols) {
        cols = topologyPortColumns(box,chosen,traces);
        portColumnsCache.set(box,cols);
      }
      return cols;
    }
    let scene, selected = new Set(), chosen = new Set(), hits = [];
    let sceneVersion = 0, selectionVersion = 0, themeVersion = 0;
    /** @type {CSSStyleDeclaration | null} */
    let themeCss = null;
    const themePalette = new Map();
    const labelCache = new Map();
    /** @type {CanvasPattern | null} */
    let gridTile = null;
    let gridKey = '';
    /** @type {HTMLCanvasElement | null} */
    let miniBuffer = null;
    let miniCacheKey = '';
    function color(name) {
      if (name[0] === '#') return name;
      if (!themePalette.has(name)) {
        if (!themeCss) themeCss = getComputedStyle(canvas);
        themePalette.set(name, themeCss.getPropertyValue(name).trim());
      }
      return themePalette.get(name);
    }
    function invalidateTheme() {
      themeCss = null;
      themePalette.clear();
      textWidths.clear();
      labelCache.clear();
      gridTile = null;
      gridKey = '';
      miniCacheKey = '';
      themeVersion++;
    }
    function gridPattern(step, gridColor) {
      const size = Math.max(1, Math.round(step));
      const key = size + '|' + gridColor;
      if (gridTile && gridKey === key) return gridTile;
      const tile = document.createElement('canvas');
      tile.width = size;
      tile.height = size;
      const tctx = tile.getContext('2d');
      if (tctx) {
        tctx.fillStyle = gridColor;
        tctx.fillRect(0, 0, 1.2, 1.2);
      }
      const pattern = typeof ctx.createPattern === 'function' ? ctx.createPattern(tile, 'repeat') : null;
      gridTile = pattern;
      gridKey = key;
      return pattern;
    }
    function createSpatialIndex(cellSize = 96) {
      const cells = new Map();
      const cellKey = (gx, gy) => (gx >= -33554432 && gx < 33554432 && gy >= -33554432 && gy < 33554432)
        ? (gx + 33554432) * 67108864 + (gy + 33554432)
        : gx + ',' + gy;
      function insert(rect) {
        const [a, b, c, d] = rect;
        const x0 = Math.floor(a / cellSize), x1 = Math.floor((a + c) / cellSize);
        const y0 = Math.floor(b / cellSize), y1 = Math.floor((b + d) / cellSize);
        for (let gx = x0; gx <= x1; gx++) {
          for (let gy = y0; gy <= y1; gy++) {
            const key = cellKey(gx, gy);
            let bucket = cells.get(key);
            if (!bucket) { bucket = []; cells.set(key, bucket); }
            bucket.push(rect);
          }
        }
      }
      function overlaps(x, y, bw, tall) {
        const x0 = Math.floor((x - 1) / cellSize), x1 = Math.floor((x + bw + 1) / cellSize);
        const y0 = Math.floor((y - 1) / cellSize), y1 = Math.floor((y + tall + 1) / cellSize);
        for (let gx = x0; gx <= x1; gx++) {
          for (let gy = y0; gy <= y1; gy++) {
            const bucket = cells.get(cellKey(gx, gy));
            if (!bucket) continue;
            for (let i = 0; i < bucket.length; i++) {
              const [a, b, c, d] = bucket[i];
              if (x < a + c + 1 && x + bw + 1 > a && y < b + d + 1 && y + tall + 1 > b) return true;
            }
          }
        }
        return false;
      }
      return { insert, overlaps };
    }
    function setTopology(data) {
      traces = data && topologyPinTraces(data);
      portColumnsCache = new WeakMap();
      labelCache.clear();
    }
    function setRoles(next) { roles = next; }
    let zoom = 1, dx = 0, dy = 0, drag, frame, mapView, mapDrag, fitted = true;
    function requestDraw() {
      if (!frame) frame = requestAnimationFrame(() => { frame = null; draw(); });
    }
    function fit() {
      const {w,h} = measureSurface(canvas);
      if (!scene || !w) return;
      const top = $('topoTools').offsetHeight + 18;
      function place(pw,ph) {
        zoom = scene.boxes.length ? Math.max(.025,Math.min(1.25,(pw-36)/scene.width,(ph-top-16)/scene.height)) : 1;
        if (scene.bus) zoom = Math.max(zoom,Math.min(.8,(pw-36)/scene.width));
        dx = (pw-scene.width*zoom)/2;
        dy = Math.max(top,(ph+top-16-scene.height*zoom)/2);
      }
      place(w,h);
      if (!map.hidden && scene.boxes.some(b =>
        dx+(b.x+b.w)*zoom>map.offsetLeft-6 && dy+(b.y+b.h)*zoom>map.offsetTop-6)) {
        if (scene.bus || map.offsetLeft/scene.width > (map.offsetTop-top)/scene.height) place(map.offsetLeft,h);
        else place(w,map.offsetTop);
      }
      fitted = true;
      requestDraw();
    }
    function layout(nodes,edges,route,wire,auto = false) {
      firstTarget = null;
      const {w,h} = measureSurface(canvas);
      const options = {
        route,vertical:$('topoVertical').checked,group:$('topoGroup').checked,expanded,
        aspect:Math.max(.5,(w-36)/Math.max(1,h-68)),
      };
      const blocks = $('topoBlocks').checked;
      scene = wire ? topologyBusLayout(wire) : blocks ?
        topologyBlockLayout(nodes,edges,{...options,roles}) : topologyLayout(nodes,edges,options);
      if (auto && !wire && !blocks) {
        const alternate = topologyLayout(nodes,edges,{...options,vertical:!options.vertical});
        const cost = view => Math.max(view.width/options.aspect,view.height);
        if (cost(alternate)<cost(scene)) scene = alternate;
        $(scene.vertical ? 'topoVertical' : 'topoHorizontal').checked = true;
      }
      if (!scene.bus && !scene.blocks) scene.strokes = topologyHarnesses(scene.wires);
      portColumnsCache = new WeakMap();
      sceneVersion++;
      labelCache.clear();
      miniCacheKey = '';
      prepareWires();
      hits = [];
      fit();
    }
    function highlight(refs,ids) {
      selected = new Set(refs);
      chosen = new Set(ids);
      portColumnsCache = new WeakMap();
      selectionVersion++;
      miniCacheKey = '';
      prepareWires();
      requestDraw();
    }
    function prepareWires() {
      if (!scene) return;
      // Cache order, pre-sorted world segments, and hit text across pan / zoom frames.
      const front = [], back = [];
      for (const wire of scene.strokes || scene.wires) {
        const selectedEdge = wire.edges.find(e => chosen.has(e.edge_id));
        const edge = selectedEdge || wire.edges[0];
        const bundled = wire.edges.length>2;
        const suffix = wire.edges.length>1 ? ' ×'+wire.edges.length : '';
        const clockNet = edge.domain==='clock' && edge.nets.find(n => !n.startsWith('$'));
        const family = {data:'数据',clock:'时钟',power:'电源'}[wire.domain];
        const same = wire.edges.every(e => e.label===edge.label);
        const name = wire.label || (same ? clockNet || edge.label : family)+suffix;
        const title = wire.label || [...new Set([name,...wire.edges.flatMap(e => [e.label,...e.nets])])].slice(0,8).join(' · ');
        const rows = wire.edges.flatMap(e => traces?.lines.get(e.edge_id) || []);
        const details = scene.bus ? rows.slice(wire.pairIndex,wire.pairIndex+1) : rows.slice(0,8);
        if (!scene.bus && rows.length>8) details.push('另有 '+(rows.length-8)+' 对引脚');
        const hit = { wire,edge,title:[title,...details].join('\n')+(wire.harness ? '\n单击查看各支路' : wire.bus && !scene.bus ? '\n双击展开连接' : '') };
        wire.thick = bundled;
        const worldSegments = [];
        for (let i = 1; i < wire.points.length; i++) {
          const [x1, y1] = wire.points[i - 1], [x2, y2] = wire.points[i];
          if (x1 !== x2 || y1 !== y2) {
            worldSegments.push({ x: Math.min(x1, x2), y: Math.min(y1, y2), w: Math.abs(x1 - x2), h: Math.abs(y1 - y2) });
          }
        }
        const sortedSegments = worldSegments.slice().sort((a, b) => b.w - a.w || b.h - a.h);
        (selectedEdge ? front : back).push({wire,edge,active:!!selectedEdge,hit,name,worldSegments,sortedSegments});
      }
      drawOrder = back.concat(front);
    }
    function scale(value,x,y) {
      if (x === undefined || y === undefined) {
        const dim = canvasSize();
        if (x === undefined) x = dim.w/2;
        if (y === undefined) y = dim.h/2;
      }
      const next = Math.max(.025,Math.min(4,value));
      dx = x-(x-dx)*next/zoom;
      dy = y-(y-dy)*next/zoom;
      zoom = next;
      fitted = false;
      requestDraw();
      interaction('zoom');
    }
    function prepare(c) {
      const surface = c.canvas;
      let dim = sizes.get(surface);
      if (!dim || !dim.w || !dim.h) dim = measureSurface(surface);
      const dpr = window.devicePixelRatio || 1;
      if (dim.dpr !== dpr) {
        dim.dpr = dpr;
        if (surface === map) miniCacheKey = '';
      }
      const {w,h} = dim;
      const pw = Math.round(w*dpr), ph = Math.round(h*dpr);
      if (surface.width !== pw) surface.width = pw;
      if (surface.height !== ph) surface.height = ph;
      c.setTransform(dpr,0,0,dpr,0,0);
      c.clearRect(0,0,w,h);
      return [w,h,dpr];
    }
    function drawStaticMinimap(target, x, y, s, wireColor, boxColor, selColor) {
      target.save();
      target.translate(x, y);
      target.scale(s, s);
      target.strokeStyle = wireColor;
      target.lineWidth = 1 / s;
      target.beginPath();
      for (const wire of scene.strokes || scene.wires) {
        target.moveTo(wire.points[0][0], wire.points[0][1]);
        for (let i = 1; i < wire.points.length; i++) target.lineTo(wire.points[i][0], wire.points[i][1]);
      }
      target.stroke();
      for (const b of scene.boxes) {
        target.fillStyle = b.members.some(n => selected.has(n.refdes)) ? selColor : boxColor;
        target.fillRect(b.x, b.y, b.w, b.h);
      }
      target.restore();
    }
    function paintMap(w,h) {
      if (map.hidden) { miniCacheKey = ''; return; }
      const [mw,mh,dpr] = prepare(mini);
      if (mw <= 0 || mh <= 0) return;
      const s = Math.min((mw-12)/scene.width,(mh-12)/scene.height);
      const x = (mw-scene.width*s)/2, y = (mh-scene.height*s)/2;
      mapView = {x,y,s};
      const wireColor = color('--border-control-hi');
      const boxColor = color('--text-muted');
      const selColor = color(TopologyStyles.current.selection);
      const pw = Math.round(mw * dpr), ph = Math.round(mh * dpr);
      const cacheKey = [sceneVersion, selectionVersion, themeVersion, pw, ph, wireColor, boxColor, selColor].join('|');
      if (pw > 0 && ph > 0) {
        if (!miniBuffer) miniBuffer = document.createElement('canvas');
        const bctx = miniBuffer.getContext('2d');
        if (bctx && typeof mini.drawImage === 'function') {
          if (miniCacheKey !== cacheKey) {
            if (miniBuffer.width !== pw) miniBuffer.width = pw;
            if (miniBuffer.height !== ph) miniBuffer.height = ph;
            bctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            bctx.clearRect(0, 0, mw, mh);
            drawStaticMinimap(bctx, x, y, s, wireColor, boxColor, selColor);
            miniCacheKey = cacheKey;
          }
          mini.drawImage(miniBuffer, 0, 0, mw, mh);
        } else {
          drawStaticMinimap(mini, x, y, s, wireColor, boxColor, selColor);
        }
      }
      const left = Math.max(2,x-dx*s/zoom), top = Math.max(2,y-dy*s/zoom);
      const right = Math.min(mw-2,x+(w-dx)*s/zoom), bottom = Math.min(mh-2,y+(h-dy)*s/zoom);
      if (right>left && bottom>top) {
        mini.strokeStyle = color('--accent-fg');
        mini.fillStyle = color('--accent-subtle');
        mini.fillRect(left,top,right-left,bottom-top);
        mini.strokeRect(left,top,right-left,bottom-top);
      }
      EpWatermark.stampCanvasTile(mini);
    }
    function draw() {
      if (!scene) return clearHover();
      const dim = canvasSize();
      if (!dim.w || !dim.h) return clearHover();
      const [w,h] = prepare(ctx);
      const style = TopologyStyles.current;
      const bg = color('--bg-canvas');
      const muted = color('--text-secondary'), accent = color('--accent-fg');
      const meta = parseFloat(color('--fs-meta')), ui = color('--font-ui');
      const font = (size,bold) => (bold ? '600 ' : '') + Math.max(meta,size*Math.min(zoom,1.65)) + 'px ' + ui;
      let currentFont = '';
      function setFont(f) {
        if (currentFont !== f) { ctx.font = f; currentFont = f; }
      }
      function measureWidth(text) {
        const key = currentFont + '\0' + text;
        const cached = textWidths.get(key);
        if (cached !== undefined) return cached;
        const width = ctx.measureText(text).width;
        if (textWidths.size >= TEXT_CACHE_LIMIT) textWidths.clear();
        textWidths.set(key,width);
        return width;
      }
      function rect(x,y,bw,bh,fill,border) {
        ctx.fillStyle = fill;
        ctx.fillRect(x,y,bw,bh);
        if (border) { ctx.strokeStyle = border; ctx.strokeRect(x,y,bw,bh); }
      }
      function label(text,x,y,max,paint,align='left') {
        if (!text || max < meta) return;
        const key = currentFont + '\0' + text + '\0' + Math.floor(max);
        let s = labelCache.get(key);
        if (s === undefined) {
          s = text;
          if (measureWidth(s) > max) {
            let lo = 0, hi = text.length;
            while (lo < hi) {
              const mid = (lo + hi + 1) >> 1;
              if (measureWidth(text.slice(0, mid) + '…') <= max) lo = mid;
              else hi = mid - 1;
            }
            s = text.slice(0, lo) + '…';
          }
          if (labelCache.size >= 4096) labelCache.clear();
          labelCache.set(key, s);
        }
        ctx.fillStyle = paint;
        ctx.textAlign = align;
        ctx.fillText(s,x,y);
      }
      function dot(x,y,r,paint) {
        ctx.fillStyle = paint;
        ctx.beginPath(); ctx.arc(x,y,r,0,Math.PI*2); ctx.fill();
      }
      rect(0,0,w,h,bg);
      ctx.textBaseline = 'middle';
      if ($('topoGrid').checked) {
        let step = 20*zoom;
        while (step < 13) step *= 2;
        while (step > 30) step /= 2;
        const tileStep = Math.max(1, Math.round(step));
        const gridColor = color('--border-seam');
        const pattern = gridPattern(tileStep, gridColor);
        const ox = ((dx % tileStep) + tileStep) % tileStep;
        const oy = ((dy % tileStep) + tileStep) % tileStep;
        if (pattern) {
          ctx.save();
          ctx.translate(ox, oy);
          ctx.fillStyle = pattern;
          ctx.fillRect(-ox, -oy, w, h);
          ctx.restore();
        } else {
          ctx.fillStyle = gridColor;
          for (let x=ox; x<w; x+=tileStep) {
            for (let y=oy; y<h; y+=tileStep) ctx.fillRect(Math.round(x),Math.round(y),1.2,1.2);
          }
        }
      }
      hits = [];
      const bounds = scene.boxes.map(b => [dx+b.x*zoom,dy+b.y*zoom,b.w*zoom,b.h*zoom]);
      const annotations = [];
      const screen = ([x,y]) => [dx+x*zoom,dy+y*zoom];
      for (const {wire,edge,active,hit,name,worldSegments,sortedSegments} of drawOrder) {
        const points = wire.points.map(screen);
        if (points.every(p => p[0]<0) || points.every(p => p[0]>w) ||
            points.every(p => p[1]<0) || points.every(p => p[1]>h)) continue;
        const route = style.lines[wire.domain], paint = color(route.color);
        ctx.globalAlpha = active ? 1 : chosen.size ? .19 : scene.wires.length>45 ? .54 : .84;
        ctx.lineWidth = route.width+(active ? 1.35 : 0)+(wire.thick ? 1.65 : wire.bus ? .55 : 0);
        ctx.setLineDash(TopologyStyles.dash(route));
        ctx.strokeStyle = paint;
        ctx.beginPath();
        ctx.moveTo(...points[0]);
        for (let i=1; i<points.length; i++) ctx.lineTo(points[i][0],points[i][1]);
        ctx.stroke();
        ctx.setLineDash([]);
        const size = Math.min(7,11*zoom);
        function arrow([x,y],[px,py]) {
          const sx = Math.sign(x-px), sy = Math.sign(y-py);
          ctx.beginPath();
          ctx.moveTo(x,y);
          ctx.lineTo(x-size*(sx+.55*sy),y-size*(sy+.55*sx));
          ctx.lineTo(x-size*(sx-.55*sy),y-size*(sy-.55*sx));
          ctx.fillStyle = paint;
          ctx.fill();
        }
        if (wire.startArrow) arrow(points[0],points[1]);
        if (wire.endArrow) arrow(points[points.length-1],points[points.length-2]);
        for (const point of wire.junctions || []) dot(...screen(point),Math.min(3,5*zoom),paint);
        for (const s of worldSegments) hits.push({...hit,x:dx+s.x*zoom-4,y:dy+s.y*zoom-4,w:s.w*zoom+8,h:s.h*zoom+8});
        if (wire.hideLabel || (!active && !scene.bus && (name.startsWith('$') || (scene.wires.length>40 && zoom<.65 && !wire.thick)))) continue;
        if (active || scene.bus || ((zoom>=.4 || wire.thick) && !chosen.size)) annotations.push({name,paint,active,edge,hit,sortedSegments});
      }
      ctx.globalAlpha = 1;
      ctx.lineWidth = 1;
      if (annotations.length) {
        const occupied = createSpatialIndex(GRID_CELL);
        for (let i = 0; i < bounds.length; i++) occupied.insert(bounds[i]);
        for (let ai = annotations.length - 1; ai >= 0; ai--) {
          const {name,paint,active,edge,hit,sortedSegments} = annotations[ai];
          if (scene.bus && zoom < .54) continue;
          const counts = edge.component_counts;
          const count = !scene.bus && hit.wire.edges.length===1 && zoom>=.55 && $('topoPassives').checked && (counts.series || counts.shunt)
            && (edge.domain!=='power' || scene.wires.length===1)
            && (active || (zoom>.94 && hit.wire.edges.length===1)) ? '串'+counts.series+' 并'+counts.shunt : '';
          const lines = [$('topoNames').checked ? name : '',count].filter(Boolean);
          if (!lines.length) continue;
          setFont(font(11,active));
          const size = Math.max(...lines.map(measureWidth))+8;
          const lineHeight = Math.max(meta,11*Math.min(zoom,1.65))+3;
          const tall = lineHeight*lines.length;
          for (const ws of sortedSegments) {
            const sw = ws.w * zoom, sh = ws.h * zoom;
            if (sw && sw < 22 || sh && sh < tall+6) continue;
            const sx = dx + ws.x * zoom, sy = dy + ws.y * zoom;
            const compact = active && hit.wire.onRoute && sw>=27 && size>sw-5;
            const bw = scene.bus ? Math.min(size,sw-12) : compact ? sw-5 : size;
            const x = sx+(sw-bw)/2;
            const y = sw && !scene.bus ? sy-tall-3 : sy+(sh-tall)/2;
            if (occupied.overlaps(x, y, bw, tall)) continue;
            occupied.insert([x,y,bw,tall]);
            rect(x,y,bw,tall,bg);
            lines.forEach((s,i) => {
              const cy = y+(i+.5)*lineHeight;
              if (compact && measureWidth(s) < bw*1.45) {
                ctx.textAlign = 'center';
                ctx.fillStyle = i ? muted : paint;
                ctx.fillText(s,x+bw/2,cy,bw-1);
              } else label(s,x+bw/2,cy,bw-3,i ? muted : paint,'center');
            });
            hits.push({...hit,x,y,w:bw,h:tall});
            break;
          }
        }
      }
      scene.boxes.forEach((b,index) => {
        const [x,y,bw,bh] = bounds[index];
        if (x>w || y>h || x+bw<0 || y+bh<0) return;
        const grouped = b.members.length>1, n = b.n, active = b.members.some(v => selected.has(v.refdes));
        const category = n.category_zh || n.role_label_zh, type = topologyType(n);
        const card = style.cards[type], paper = color(card.fill);
        const customText = card.fill[0]==='#' ? TopologyStyles.contrast(paper) : null;
        const ink = customText || color('--text-primary'), muted = customText || color('--text-secondary');
        const title = grouped ? category+' · '+b.members.map(v => v.rail?.rail_net || v.refdes).join('、')+'\n双击展开分组' :
          [n.rail?.rail_net || n.refdes,category,n.model,n.supplier_part,n.package || n.footprint].filter(Boolean).join(' · ')+'\n双击查看上下游';
        hits.push({x,y,w:bw,h:bh,box:b,title:title+'\n类型 · '+TopologyStyles.types[type]});
        const line = color(active ? style.selection : TopologyStyles.border(card,b.hub));
        const tint = active ? color('--int-selected-bg') : color('--bg-header');
        ctx.setLineDash(TopologyStyles.dash(card));
        if (grouped) rect(x+3,y+3,bw,bh,paper,line);
        rect(x,y,bw,bh,paper);
        const compact = bh < 28 && !b.pins;
        const header = compact ? bh*.5 : Math.max(16,26*zoom);
        rect(x,y,bw,header,tint);
        ctx.lineWidth = active ? 2.5 : b.hub ? 2 : 1;
        ctx.strokeStyle = line; ctx.strokeRect(x,y,bw,bh);
        ctx.lineWidth = 1;
        ctx.setLineDash([]);
        const corner = card.shape==='none' ? 0 : Math.min(style.size+4,Math.max(7,style.size*zoom),bh*.33);
        if (corner) {
          const right = x+bw-1, bottom = y+bh-1;
          ctx.fillStyle = color(card.badge);
          if (card.shape==='square') ctx.fillRect(right-corner,bottom-corner,corner,corner);
          else if (card.shape==='dot') dot(right-corner/2,bottom-corner/2,corner/2,ctx.fillStyle);
          else {
            ctx.beginPath();
            ctx.moveTo(right-corner,bottom);
            ctx.lineTo(right,bottom-corner);
            ctx.lineTo(right,bottom);
            ctx.closePath(); ctx.fill();
          }
        }
        setFont(font(14,true));
        const inset = Math.max(4,8*zoom), id = grouped ? category : n.rail?.rail_net || n.refdes;
        const tag = grouped ? '×'+b.members.length : category;
        if (compact) {
          if (bh>=meta+1 && bw>=meta*2) {
            ctx.fillStyle = active ? accent : color('--text-primary');
            ctx.textAlign = 'center';
            const two = bh>=meta*2;
            ctx.fillText(grouped && !two ? id.slice(0,2)+tag : id,x+bw/2,y+bh*(two ? .26 : .5),bw-5);
            if (two) {
              setFont(font(11,false));
              label(grouped ? tag : category,x+bw/2-2,y+bh*.75,bw-7,muted,'center');
            }
          }
          return;
        }
        const used = measureWidth(id);
        label(id,x+inset,y+header/2,bw-inset*2,active ? accent : color('--text-primary'));
        setFont(font(11,false));
        const room = bw-3*inset-used;
        const inline = room>=measureWidth(tag);
        if (inline) label(tag,x+bw-inset,y+header/2,room,active ? accent : color('--text-secondary'),'right');
        const model = n.kind === 'clock_source' ? n.value : n.model || n.value;
        const caption = grouped ? (inline ? b.members.map(m => m.rail?.rail_net || m.refdes).join('、') : tag) :
          (inline ? model || n.footprint : category);
        if (b.hub) {
          setFont(font(17,true));
          const primary = n.model || category;
          ctx.textAlign = 'center';
          ctx.fillStyle = ink;
          const cy = y+header+(bh-header)*(bh>=55 ? .32 : .5);
          if (measureWidth(primary)<bw*1.3) ctx.fillText(primary,x+bw/2,cy,bw-2*inset);
          else label(primary,x+bw/2,cy,bw-2*inset,ink,'center');
          setFont(font(11,false));
          if (bh>=55) label(inline ? '中心器件' : category,x+bw/2,y+header+(bh-header)*.71,bw-2*inset,muted,'center');
          return;
        }
        label(caption,x+inset,y+header+Math.min((bh-header)/2,Math.max(9,14*zoom)),bw-2*inset-3,ink);
        if (zoom<.58 && !b.pins) return;
        if (grouped) {
          label('双击展开',x+inset,y+bh*.79,bw-2*inset,muted);
        } else if (n.rail) {
          label('负载 '+n.rail.load_refs.length+' · 去耦 '+n.rail.decoupling_cap_refs.length,x+inset,y+bh*.79,bw-2*inset,muted);
        } else if (b.pins) {
          if (zoom>=.54 && $('topoPorts').checked) b.pins.forEach((pin,i) => {
            label(pin,x+(index ? inset : bw-inset),y+(64+i*26)*zoom,bw-2*inset,muted,index ? 'left':'right');
          });
        } else if ($('topoPorts').checked) {
          getPortColumns(b).forEach(({title,name,tooltip},i) => {
            const px = i ? x+bw-inset-corner*(card.shape==='triangle' ? .5 : 1) : x+inset, align = i ? 'right' : 'left';
            label(title,px,y+bh*(zoom>=.82 ? .65 : .80),bw/2-inset,muted,align);
            if (zoom>=.82 && $('topoNames').checked) label(name,px,y+bh*.85,bw/2-inset,ink,align);
            if (tooltip) hits.push({x:x+i*bw/2,y:y+bh*.55,w:bw/2,h:bh*.45,box:b,title:tooltip,port:true});
          });
        }
      });
      if (drag?.kind === 'box') {
        ctx.setLineDash([4,3]);
        rect(drag.x,drag.y,drag.ex-drag.x,drag.ey-drag.y,color('--accent-subtle'),accent);
        ctx.setLineDash([]);
      }
      $('topoZoom').textContent = Math.round(zoom*100)+'%';
      EpWatermark.stampCanvasTile(ctx);
      paintMap(w,h);
      if (hoverPoint) hover(hoverPoint);
    }
    function hit({offsetX:x,offsetY:y}) {
      for (let i=hits.length-1; i>=0; i--) {
        const b = hits[i];
        if (x>=b.x && x<=b.x+b.w && y>=b.y && y<=b.y+b.h) return b;
      }
    }
    function clearHover() {
      hoverPoint = null;
      if (!tip.hidden) tip.hidden = true;
      if (!drag) canvas.style.cursor = '';
    }
    function hover({offsetX:x,offsetY:y}) {
      hoverPoint = {offsetX:x,offsetY:y};
      const item = canvas.dataset.tool==='Select' && hit(hoverPoint);
      if (!item) return clearHover();
      if (!tip.hidden && tip.textContent===item.title) return;
      const {w,h} = canvasSize();
      const left = x < w/2, below = y < h/2;
      tip.style.left = (x+(left ? 12 : -12))+'px';
      tip.style.top = (y+(below ? 12 : -12))+'px';
      tip.style.transform = 'translate('+(left ? 0 : '-100%')+','+(below ? 0 : '-100%')+')';
      tip.textContent = item.title;
      tip.hidden = false;
      canvas.style.cursor = 'pointer';
    }
    canvas.addEventListener('pointerleave',clearHover);
    function tool(name) {
      clearHover();
      firstTarget = null;
      canvas.dataset.tool = name;
      for (const t of ['Select','Pan','Box']) $('btnTopo'+t).setAttribute('aria-pressed',String(name===t));
    }
    canvas.addEventListener('wheel',ev => {
      ev.preventDefault();
      scale(zoom*Math.exp(-ev.deltaY*.0015),ev.offsetX,ev.offsetY);
    },{ passive:false });
    const topoControls = () => (
      typeof getCanvasControls === 'function'
        ? getCanvasControls()
        : { leftDrag: 'pan', middleDrag: 'pan', middleClick: 'fit_view', rightDrag: 'pan', rightClick: 'clear_selection', sideBackClick: 'view_back', sideForwardClick: 'view_forward' }
    );
    canvas.addEventListener('pointerdown',ev => {
      clearHover();
      clickReady = false;
      if (ev.button === 1 || ev.button === 3 || ev.button === 4) ev.preventDefault();
      if (ev.button === 3 || ev.button === 4) {
        const ctrl = topoControls();
        const act = ev.button === 3 ? ctrl.sideBackClick : ctrl.sideForwardClick;
        if (act === 'fit_view') fit();
        else if (act === 'clear_selection') onSelect(null);
        else if (act === 'zoom_in') scale(zoom * 1.25);
        else if (act === 'zoom_out') scale(zoom / 1.25);
        return;
      }
      if (ev.button > 2) return;
      const ctrl = topoControls();
      const toolMode = canvas.dataset.tool.toLowerCase();
      let kind = null;
      if (ev.button === 1) kind = ctrl.middleDrag === 'pan' ? 'pan' : 'aux';
      else if (ev.button === 2) kind = ctrl.rightDrag === 'pan' ? 'pan' : 'aux';
      else if (ev.button === 0) {
        if (toolMode === 'box') kind = 'box';
        else if (toolMode === 'pan') kind = 'pan';
        else kind = 'select';
      }
      if (!kind) return;
      canvas.setPointerCapture(ev.pointerId);
      drag = {kind,btn:ev.button,x:ev.offsetX,y:ev.offsetY,ex:ev.offsetX,ey:ev.offsetY,dx,dy,
        moved:false,panOnDrag:ctrl.leftDrag==='pan'};
    });
    canvas.addEventListener('auxclick',ev => {
      if (ev.button === 1 || ev.button === 3 || ev.button === 4) ev.preventDefault();
    });
    canvas.addEventListener('contextmenu',ev => {
      const ctrl = topoControls();
      if (ctrl.rightDrag !== 'none' || ctrl.rightClick !== 'none') ev.preventDefault();
    });
    canvas.addEventListener('pointermove',ev => {
      if (!drag) return hover(ev);
      drag.ex = ev.offsetX;
      drag.ey = ev.offsetY;
      if (!drag.moved) {
        if (Math.hypot(drag.ex-drag.x,drag.ey-drag.y)<4) return;
        drag.moved = true;
        if (drag.kind==='select' && drag.panOnDrag) drag.kind = 'pan';
        canvas.dataset.drag = drag.kind;
      }
      if (drag.kind==='pan') {
        dx = drag.dx+drag.ex-drag.x;
        dy = drag.dy+drag.ey-drag.y;
        fitted = false;
        canvas.style.cursor = 'grabbing';
      }
      if (drag.kind==='pan' || drag.kind==='box') requestDraw();
    });
    function endDrag() {
      if (drag?.kind==='box' && drag.moved) requestDraw();
      drag = null;
      delete canvas.dataset.drag;
      canvas.style.cursor = '';
    }
    canvas.addEventListener('pointercancel',endDrag);
    canvas.addEventListener('pointerup',ev => {
      if (!drag) return;
      const {x,y,kind,btn,moved} = drag, x2 = ev.offsetX, y2 = ev.offsetY;
      endDrag();
      const shortClick = !moved && Math.hypot(x2-x,y2-y) < 4;
      if (!shortClick) firstTarget = null;
      if (kind === 'box') {
        const bw = Math.abs(x2-x), bh = Math.abs(y2-y);
        if (Math.min(bw,bh)>5) {
          const dim = canvasSize(), cx = dim.w/2, cy = dim.h/2;
          dx += cx-(x+x2)/2; dy += cy-(y+y2)/2;
          scale(zoom*Math.min(2*cx/bw,2*cy/bh)*.9);
        }
        tool('Select');
      } else if (btn === 0 && kind === 'select' && shortClick) {
        clickReady = true;
      } else if ((btn === 1 || btn === 2) && shortClick) {
        const ctrl = topoControls();
        const act = btn === 1 ? ctrl.middleClick : ctrl.rightClick;
        if (act === 'fit_view') fit();
        else if (act === 'clear_selection') onSelect(null);
        else if (act === 'zoom_in') scale(zoom * 1.25);
        else if (act === 'zoom_out') scale(zoom / 1.25);
      } else if (kind === 'pan' && !shortClick) interaction('pan');
    });
    canvas.addEventListener('click',ev => {
      if (!clickReady || ev.button!==0) return;
      clickReady = false;
      // Opening the inspector can refit the graph between the two clicks.
      if (ev.detail===2 && firstTarget) {
        const target = firstTarget;
        firstTarget = null;
        onExpand(target);
        return;
      }
      firstTarget = hit(ev);
      onSelect(firstTarget);
      interaction('click');
    });
    function moveMap(ev) {
      if (!mapView) return;
      const {x,y,s} = mapView, dim = canvasSize();
      dx = dim.w/2-(ev.offsetX-x)*zoom/s;
      dy = dim.h/2-(ev.offsetY-y)*zoom/s;
      fitted = false;
      requestDraw();
    }
    map.addEventListener('pointerdown',ev => {
      map.setPointerCapture(ev.pointerId);
      mapDrag = true;
      moveMap(ev);
      interaction('pan');
    });
    map.addEventListener('pointermove',ev => { if (mapDrag) moveMap(ev); });
    map.addEventListener('lostpointercapture',() => { mapDrag = false; });
    for (const t of ['Select','Pan','Box']) $('btnTopo'+t).addEventListener('click',() => tool(t));
    $('btnTopoMinus').addEventListener('click',() => scale(zoom/1.25));
    $('btnTopoPlus').addEventListener('click',() => scale(zoom*1.25));
    $('btnTopoReset').addEventListener('click',() => scale(1));
    $('topoDisplayMenu').addEventListener('change',requestDraw);
    tool('Select');
    const resize = () => {
      measureSurface(canvas);
      if (measureSurface(map).changed) miniCacheKey = '';
      fitted ? fit() : requestDraw();
    };
    const resizeObserver = new ResizeObserver(entries => {
      let canvasChanged = false, mapChanged = false;
      for (const entry of entries) {
        if (entry.target === canvas) {
          if (measureSurface(canvas).changed) canvasChanged = true;
        } else if (entry.target === map) {
          if (measureSurface(map).changed) mapChanged = true;
        }
      }
      if (mapChanged) miniCacheKey = '';
      if (canvasChanged) fitted ? fit() : requestDraw();
      else if (mapChanged) requestDraw();
    });
    resizeObserver.observe(canvas);
    resizeObserver.observe(map);
    new MutationObserver(() => { invalidateTheme(); requestDraw(); })
      .observe(document.documentElement,{ attributes:true,attributeFilter:['data-theme'] });
    return {layout,highlight,fit,resize,requestDraw,setRoles,setTopology,expanded,cancel:() => { endDrag(); tool('Select'); }};
  }
