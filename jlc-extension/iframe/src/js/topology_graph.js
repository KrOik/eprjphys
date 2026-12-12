  function TopologyGraph(canvas, onSelect, onExpand) {
    const ctx = canvas.getContext('2d'), map = $('topoMap'), mini = map.getContext('2d');
    const interaction = kind => EpTelemetry.recordCanvasInteraction('topology',kind);
    const styles = { power:['--series-4',[]],data:['--series-1',[7,3]],clock:['--series-3',[6,3,1,3]] };
    const expanded = new Set();
    let scene, selected = new Set(), chosen = new Set(), hits = [];
    let zoom = 1, dx = 0, dy = 0, drag, frame, mapView, mapDrag, fitted = true;
    function requestDraw() {
      if (!frame) frame = requestAnimationFrame(() => { frame = null; draw(); });
    }
    function fit() {
      if (!scene || !canvas.clientWidth) return;
      const top = $('topoTools').offsetHeight + 18;
      function place(w,h) {
        zoom = scene.boxes.length ? Math.max(.025,Math.min(1.25,(w-36)/scene.width,(h-top-16)/scene.height)) : 1;
        if (scene.bus) zoom = Math.max(zoom,Math.min(.8,(w-36)/scene.width));
        dx = (w-scene.width*zoom)/2;
        dy = Math.max(top,(h+top-16-scene.height*zoom)/2);
      }
      const w = canvas.clientWidth, h = canvas.clientHeight;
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
      const options = {
        route,vertical:$('topoVertical').checked,group:$('topoGroup').checked,expanded,
        aspect:Math.max(.5,(canvas.clientWidth-36)/Math.max(1,canvas.clientHeight-68)),
      };
      scene = wire ? topologyBusLayout(wire) : topologyLayout(nodes,edges,options);
      if (auto && !wire) {
        const alternate = topologyLayout(nodes,edges,{...options,vertical:!options.vertical});
        const cost = view => Math.max(view.width/options.aspect,view.height);
        if (cost(alternate)<cost(scene)) scene = alternate;
        $(scene.vertical ? 'topoVertical' : 'topoHorizontal').checked = true;
      }
      hits = [];
      fit();
    }
    function highlight(refs,ids) {
      selected = new Set(refs);
      chosen = new Set(ids);
      requestDraw();
    }
    function scale(value,x=canvas.clientWidth/2,y=canvas.clientHeight/2) {
      const next = Math.max(.025,Math.min(4,value));
      dx = x-(x-dx)*next/zoom;
      dy = y-(y-dy)*next/zoom;
      zoom = next;
      fitted = false;
      requestDraw();
      interaction('zoom');
    }
    function prepare(c) {
      const surface = c.canvas, w = surface.clientWidth, h = surface.clientHeight;
      const dpr = window.devicePixelRatio || 1;
      if (surface.width !== Math.round(w*dpr)) surface.width = Math.round(w*dpr);
      if (surface.height !== Math.round(h*dpr)) surface.height = Math.round(h*dpr);
      c.setTransform(dpr,0,0,dpr,0,0);
      c.clearRect(0,0,w,h);
      return [w,h];
    }
    function paintMap(color,w,h) {
      if (map.hidden) return;
      const [mw,mh] = prepare(mini);
      const s = Math.min((mw-12)/scene.width,(mh-12)/scene.height);
      const x = (mw-scene.width*s)/2, y = (mh-scene.height*s)/2;
      mapView = {x,y,s};
      mini.save();
      mini.translate(x,y);
      mini.scale(s,s);
      mini.strokeStyle = color('--border-control-hi');
      mini.lineWidth = 1/s;
      mini.beginPath();
      for (const wire of scene.wires) {
        mini.moveTo(...wire.points[0]);
        for (const p of wire.points.slice(1)) mini.lineTo(...p);
      }
      mini.stroke();
      for (const b of scene.boxes) {
        mini.fillStyle = color(b.members.some(n => selected.has(n.refdes)) ? '--accent-fg' : '--text-muted');
        mini.fillRect(b.x,b.y,b.w,b.h);
      }
      mini.restore();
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
      if (!scene || !canvas.clientWidth || !canvas.clientHeight) return;
      const [w,h] = prepare(ctx);
      const css = getComputedStyle(canvas);
      const color = name => css.getPropertyValue(name).trim();
      const paper = color('--bg-recessed'), ink = color('--text-primary'), bg = color('--bg-canvas');
      const muted = color('--text-secondary'), accent = color('--accent-fg');
      const meta = parseFloat(color('--fs-meta')), ui = color('--font-ui');
      const font = (size,bold) => (bold ? '600 ' : '') + Math.max(meta,size*Math.min(zoom,1.65)) + 'px ' + ui;
      function rect(x,y,bw,bh,fill,border) {
        ctx.fillStyle = fill;
        ctx.fillRect(x,y,bw,bh);
        if (border) { ctx.strokeStyle = border; ctx.strokeRect(x,y,bw,bh); }
      }
      function label(text,x,y,max,paint,align='left') {
        if (!text || max < meta) return;
        let s = text;
        if (ctx.measureText(s).width > max) {
          while (s.length && ctx.measureText(s+'…').width > max) s = s.slice(0,-1);
          s += '…';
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
        ctx.fillStyle = color('--border-seam');
        for (let x=dx%step; x<w; x+=step) {
          for (let y=dy%step; y<h; y+=step) ctx.fillRect(Math.round(x),Math.round(y),1.2,1.2);
        }
      }
      hits = [];
      const bounds = scene.boxes.map(b => [dx+b.x*zoom,dy+b.y*zoom,b.w*zoom,b.h*zoom]);
      const occupied = bounds.slice(), annotations = [];
      const activeWire = wire => wire.edges.some(e => chosen.has(e.edge_id));
      const wires = scene.wires.slice().sort((a,b) => Number(activeWire(a))-Number(activeWire(b)));
      const screen = ([x,y]) => [dx+x*zoom,dy+y*zoom];
      for (const wire of wires) {
        const active = activeWire(wire), points = wire.points.map(screen);
        const edge = wire.edges.find(e => chosen.has(e.edge_id)) || wire.edges[0];
        const [token,dash] = styles[wire.domain], paint = color(token);
        ctx.globalAlpha = active ? 1 : chosen.size ? .36 : .8;
        ctx.lineWidth = (active ? 2 : 1.15)+(wire.bus ? .9 : 0);
        ctx.setLineDash(dash);
        ctx.strokeStyle = paint;
        ctx.beginPath();
        ctx.moveTo(...points[0]);
        const segments = [];
        for (let i=1; i<points.length; i++) {
          const [x1,y1] = points[i-1], [x2,y2] = points[i];
          ctx.lineTo(x2,y2);
          if (x1 !== x2 || y1 !== y2) segments.push({x:Math.min(x1,x2),y:Math.min(y1,y2),w:Math.abs(x1-x2),h:Math.abs(y1-y2)});
        }
        ctx.stroke();
        ctx.setLineDash([]);
        const size = Math.min(7,11*zoom);
        function arrow([x,y],sign) {
          ctx.beginPath();
          ctx.moveTo(x,y);
          if (scene.vertical) {
            ctx.lineTo(x-size*.55,y-sign*size); ctx.lineTo(x+size*.55,y-sign*size);
          } else {
            ctx.lineTo(x-sign*size,y-size*.55); ctx.lineTo(x-sign*size,y+size*.55);
          }
          ctx.fillStyle = paint;
          ctx.fill();
        }
        if (wire.startArrow) arrow(points[0],-1);
        if (wire.endArrow) arrow(points[points.length-1],1);
        for (const point of wire.junctions || []) dot(...screen(point),Math.min(3,5*zoom),paint);
        const suffix = !active && wire.edges.length>1 ? ' +'+(wire.edges.length-1) : '';
        const clockNet = edge.domain==='clock' && edge.nets.find(n => !n.startsWith('$'));
        const name = wire.label || (clockNet || edge.label) + suffix;
        const title = wire.label || [name,...new Set(wire.edges.flatMap(e => e.nets))].join(' · ');
        const hit = { wire, edge, title:title+(wire.bus && !scene.bus ? '\n双击展开连接' : '') };
        for (const s of segments) hits.push({...hit,x:s.x-4,y:s.y-4,w:s.w+8,h:s.h+8});
        annotations.unshift({name,paint,active,edge,hit,segments});
      }
      ctx.globalAlpha = 1;
      ctx.lineWidth = 1;
      for (const {name,paint,active,edge,hit,segments} of annotations) {
        if (!active && !scene.bus && (zoom<.42 || (chosen.size && zoom<.76))) continue;
        if (scene.bus && zoom < .54) continue;
        const counts = edge.component_counts;
        const count = !scene.bus && zoom>=.55 && $('topoPassives').checked && (counts.series || counts.shunt)
          && (active || (zoom>.94 && hit.wire.edges.length===1)) ? '串'+counts.series+' 并'+counts.shunt : '';
        const lines = [$('topoNames').checked ? name : '',count].filter(Boolean);
        if (!lines.length) continue;
        ctx.font = font(11,active);
        const size = Math.max(...lines.map(s => ctx.measureText(s).width))+8;
        const lineHeight = Math.max(meta,11*Math.min(zoom,1.65))+3;
        const tall = lineHeight*lines.length;
        for (const seg of segments.sort((a,b) => b.w-a.w || b.h-a.h)) {
          if (seg.w && seg.w < 22 || seg.h && seg.h < tall+6) continue;
          const compact = active && hit.wire.onRoute && seg.w>=27 && size>seg.w-5;
          const bw = scene.bus ? Math.min(size,seg.w-12) : compact ? seg.w-5 : size;
          const x = seg.x+(seg.w-bw)/2;
          const y = seg.w && !scene.bus ? seg.y-tall-3 : seg.y+(seg.h-tall)/2;
          if (occupied.some(([a,b,c,d]) => x<a+c+1 && x+bw+1>a && y<b+d+1 && y+tall+1>b)) continue;
          occupied.push([x,y,bw,tall]);
          rect(x,y,bw,tall,bg);
          lines.forEach((s,i) => {
            const cy = y+(i+.5)*lineHeight;
            if (compact && ctx.measureText(s).width < bw*1.45) {
              ctx.textAlign = 'center';
              ctx.fillStyle = i ? muted : paint;
              ctx.fillText(s,x+bw/2,cy,bw-1);
            } else label(s,x+bw/2,cy,bw-3,i ? muted : paint,'center');
          });
          hits.push({...hit,x,y,w:bw,h:tall});
          break;
        }
      }
      scene.boxes.forEach((b,index) => {
        const [x,y,bw,bh] = bounds[index];
        if (x>w || y>h || x+bw<0 || y+bh<0) return;
        const grouped = b.members.length>1, n = b.n, active = b.members.some(v => selected.has(v.refdes));
        const category = n.category_zh || n.role_label_zh;
        const title = grouped ? category+' · '+b.members.map(v => v.refdes).join('、')+'\n双击展开分组' :
          [n.refdes,category,n.model,n.supplier_part,n.package || n.footprint].filter(Boolean).join(' · ')+'\n双击查看上下游';
        hits.push({x,y,w:bw,h:bh,box:b,title});
        const line = active ? accent : color('--border-control-hi');
        const tint = active ? color('--int-selected-bg') : color('--bg-header');
        if (grouped) rect(x+3,y+3,bw,bh,paper,line);
        rect(x,y,bw,bh,paper);
        const compact = zoom < .31 && !b.pins;
        const header = compact ? bh : Math.max(17,26*zoom);
        rect(x,y,bw,header,tint);
        ctx.lineWidth = active ? 2 : 1;
        ctx.strokeStyle = line; ctx.strokeRect(x,y,bw,bh);
        ctx.lineWidth = 1;
        ctx.font = font(14,true);
        const inset = Math.max(4,8*zoom), id = grouped ? category : n.refdes;
        const tag = grouped ? '×'+b.members.length : category;
        if (compact) {
          const s = grouped ? id.slice(0,2)+'×'+b.members.length : id;
          if (bh>=meta+1 && bw>=meta*2) {
            ctx.fillStyle = active ? accent : ink;
            ctx.textAlign = 'center';
            ctx.fillText(s,x+bw/2,y+bh/2,bw-5);
          }
          return;
        }
        const used = ctx.measureText(id).width;
        label(id,x+inset,y+header/2,bw-inset*2,active ? accent : ink);
        ctx.font = font(11,false);
        const room = bw-3*inset-used;
        const inline = room>=ctx.measureText(tag).width;
        if (inline) label(tag,x+bw-inset,y+header/2,room,active ? accent : muted,'right');
        const model = n.kind === 'clock_source' ? n.value : n.model || n.value;
        const caption = grouped ? (inline ? b.members.map(m => m.refdes).join('、') : tag) : (inline ? model : category);
        label(caption,x+inset,y+header+Math.min((bh-header)/2,Math.max(9,14*zoom)),bw-2*inset,ink);
        if (zoom<.58 && !b.pins) return;
        if (grouped) {
          label('双击展开',x+inset,y+bh*.79,bw-2*inset,muted);
        } else if (b.pins) {
          if (zoom>=.54 && $('topoPorts').checked) b.pins.forEach((pin,i) => {
            label(pin,x+(index ? inset : bw-inset),y+(64+i*26)*zoom,bw-2*inset,muted,index ? 'left':'right');
          });
        } else if ($('topoPorts').checked) {
          const columns = [
            [...n.input_ports,...n.power_ports.filter(p => p.direction === 'power_in')],
            [...n.output_ports,...n.bidir_ports,...n.power_ports.filter(p => p.direction === 'power_out')],
          ];
          columns.forEach((pins,i) => {
            const px = i ? x+bw-inset : x+inset, align = i ? 'right' : 'left';
            const wire = b[i ? 'outgoing' : 'incoming'].find(activeWire);
            const e = wire?.edges.find(e => chosen.has(e.edge_id));
            const group = e?.label || pins.find(p => p.bus_group)?.bus_group;
            label((i ? '出/双 ' : '入 ')+pins.length,px,y+bh*(zoom>=.82 ? .65 : .80),bw/2-inset,muted,align);
            if (zoom>=.82 && $('topoNames').checked) label(group || pins[0]?.net,px,y+bh*.85,bw/2-inset,ink,align);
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
      paintMap(color,w,h);
    }
    function hit(ev) {
      for (let i=hits.length-1; i>=0; i--) {
        const b = hits[i];
        if (ev.offsetX>=b.x && ev.offsetX<=b.x+b.w && ev.offsetY>=b.y && ev.offsetY<=b.y+b.h) return b;
      }
    }
    function tool(name) {
      canvas.dataset.tool = name;
      for (const t of ['Select','Pan','Box']) $('btnTopo'+t).setAttribute('aria-pressed',String(name===t));
    }
    canvas.addEventListener('wheel',ev => {
      ev.preventDefault();
      scale(zoom*Math.exp(-ev.deltaY*.0015),ev.offsetX,ev.offsetY);
    },{ passive:false });
    canvas.addEventListener('pointerdown',ev => {
      if (ev.button>1) return;
      canvas.setPointerCapture(ev.pointerId);
      const kind = ev.button===1 ? 'pan' : canvas.dataset.tool.toLowerCase();
      drag = {kind,x:ev.offsetX,y:ev.offsetY,ex:ev.offsetX,ey:ev.offsetY,dx,dy};
      canvas.dataset.drag = kind;
    });
    canvas.addEventListener('pointermove',ev => {
      if (!drag) {
        const item = hit(ev);
        canvas.title = item?.title || '滚轮缩放 · 拖动平移 · 双击器件查看上下游';
        canvas.style.cursor = item && canvas.dataset.tool==='Select' ? 'pointer' : '';
        return;
      }
      drag.ex = ev.offsetX;
      drag.ey = ev.offsetY;
      if (drag.kind!=='box') {
        dx = drag.dx+drag.ex-drag.x;
        dy = drag.dy+drag.ey-drag.y;
        if (Math.hypot(dx-drag.dx,dy-drag.dy)>3) fitted = false;
        canvas.style.cursor = 'grabbing';
      }
      requestDraw();
    });
    function endDrag() {
      drag = null;
      delete canvas.dataset.drag;
      canvas.style.cursor = '';
      requestDraw();
    }
    canvas.addEventListener('pointercancel',endDrag);
    canvas.addEventListener('pointerup',ev => {
      if (!drag) return;
      const {x,y,kind} = drag, x2 = ev.offsetX, y2 = ev.offsetY;
      endDrag();
      if (kind === 'box') {
        const bw = Math.abs(x2-x), bh = Math.abs(y2-y);
        if (Math.min(bw,bh)>5) {
          const cx = canvas.clientWidth/2, cy = canvas.clientHeight/2;
          dx += cx-(x+x2)/2; dy += cy-(y+y2)/2;
          scale(zoom*Math.min(2*cx/bw,2*cy/bh)*.9);
        }
        tool('Select');
      } else if (kind==='select' && Math.hypot(x2-x,y2-y)<4) {
        const target = hit(ev);
        onSelect(target);
        interaction('click');
      } else interaction('pan');
    });
    canvas.addEventListener('dblclick',ev => {
      if (canvas.dataset.tool!=='Select') return;
      const target = hit(ev);
      if (target) onExpand(target);
    });
    function moveMap(ev) {
      if (!mapView) return;
      const {x,y,s} = mapView;
      dx = canvas.clientWidth/2-(ev.offsetX-x)*zoom/s;
      dy = canvas.clientHeight/2-(ev.offsetY-y)*zoom/s;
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
    const resize = () => fitted ? fit() : requestDraw();
    new ResizeObserver(resize).observe(canvas);
    new MutationObserver(requestDraw).observe(document.documentElement,{ attributes:true,attributeFilter:['data-theme'] });
    return {layout,highlight,fit,resize,requestDraw,expanded,cancel:() => { endDrag(); tool('Select'); }};
  }
