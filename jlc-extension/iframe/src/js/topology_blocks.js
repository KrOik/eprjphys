  function matchOtaTopologyRule(n) {
    if (typeof EpOtaCatalogs === 'undefined' || !EpOtaCatalogs || typeof EpOtaCatalogs.getDomain !== 'function') {
      return null;
    }
    const rules = EpOtaCatalogs.getDomain('topology_block_rules');
    if (!Array.isArray(rules) || rules.length === 0) return null;
    const haystack = [n && n.category_zh, n && n.role_label_zh, n && n.kind, n && n.model].filter(Boolean).join(' ');
    if (!haystack) return null;
    for (let i = 0; i < rules.length; i += 1) {
      const r = rules[i];
      if (!r || typeof r.pattern !== 'string' || !r.pattern) continue;
      try {
        if (new RegExp(r.pattern, 'i').test(haystack)) {
          return r;
        }
      } catch (_e) {
        // Skip invalid OTA regex safely
      }
    }
    return null;
  }

  function topologyType(n) {
    const otaRule = matchOtaTopologyRule(n);
    if (otaRule && otaRule.block_type) return otaRule.block_type;
    if (n.kind==='clock_source' || /时钟缓冲|实时时钟/.test(n.category_zh)) return 'clock';
    if (n.kind==='connector') return 'io';
    if (/电源管理|充电管理|稳压器|降压转换|升压转换|升降压|隔离电源|理想二极管|限流开关|负载开关|电荷泵|电压基准|复位监控/.test(n.category_zh) || n.kind.startsWith('power_')) return 'supply';
    if (/存储|闪存|EEPROM/.test(n.category_zh)) return 'storage';
    if (/以太网|收发器|集线器|USB 转串口|USB 隔离|USB PD|无线通信|光耦|数字隔离|电平转换|音频编解码/.test(n.category_zh)) return 'link';
    if (n.kind==='mcu_soc' || /微控制器|FPGA|SoC/.test(n.category_zh)) return 'chip';
    if (/音频功放|半桥驱动|传感器|电流检测|运算放大器|数模转换|逻辑门/.test(n.category_zh)) return 'discrete';
    if (n.kind==='transceiver_ic') return 'link';
    return 'discrete';
  }

  // Work from the complete netlist, so toggling a layer does not swap the I/O sides.
  function topologyRoles(nodes,edges,preferred) {
    const roles = new Map(nodes.map(n => [n.refdes,{n,type:topologyType(n),links:[],distance:Infinity}]));
    for (const e of edges) {
      const a = roles.get(e.source_ref), b = roles.get(e.target_ref);
      if (!a || !b) continue;
      a.links.push({other:b,e,sign:1});
      b.links.push({other:a,e,sign:-1});
    }
    const candidates = [...roles.values()].filter(r => !r.n.rail);
    const score = r => (r.type==='chip' ? 10000 : r.type==='link' ? 1000 : 0) +
      r.n.input_ports.length+r.n.output_ports.length+r.n.bidir_ports.length+r.links.length;
    const hub = roles.get(preferred) || candidates.sort((a,b) => score(b)-score(a))[0];
    if (!hub) return roles;
    hub.side = 'center';
    hub.distance = 0;
    const queue = [hub];
    for (const r of queue) {
      for (const {other,e} of r.links) {
        if (e.domain!=='data' || other.distance!==Infinity) continue;
        other.distance = r.distance+1;
        queue.push(other);
      }
    }
    for (const r of [...roles.values()].sort((a,b) => a.distance-b.distance)) {
      if (r===hub) continue;
      const {n,type,links} = r;
      const data = links.filter(l => l.e.domain==='data');
      const otaRule = matchOtaTopologyRule(n);
      if (otaRule && otaRule.side && ['top','bottom','left','right'].includes(otaRule.side)) r.side = otaRule.side;
      else if (type==='clock') r.side = 'top';
      else if (type==='supply' || (!data.length && links.some(l => l.e.domain==='power' && l.sign===1))) r.side = 'bottom';
      else if (/指示灯|HDMI 接口|USB-A 接口|显示屏接口|音频功放|蜂鸣器/.test(n.category_zh)) r.side = 'right';
      else if (/按键|USB-C 接口|电源接口|电池座|麦克风|传感器/.test(n.category_zh)) r.side = 'left';
      else {
        const near = data.filter(l => l.other.distance<r.distance);
        const inherited = near.find(l => ['left','right'].includes(l.other.side));
        const vote = (near.length ? near : data).reduce((sum,l) =>
          sum+l.sign*(l.e.direction==='forward' ? 4 : 1),0);
        r.side = inherited?.other.side || (vote>0 ? 'left' : 'right');
      }
    }
    return roles;
  }

  function topologyBlockLayout(nodes,edges,{roles=null,route=[],group=false,expanded=new Set(),aspect=1.4}={}) {
    if (!roles) roles = topologyRoles(nodes,edges);
    const keep = new Set(route.flatMap(h => [h.source_ref,h.target_ref]));
    const sides = {center:[],left:[],right:[],top:[],bottom:[]};
    const boxes = [], byRef = new Map(), groups = new Map();
    for (const n of nodes) {
      const r = roles.get(n.refdes);
      const side = r?.side || 'bottom';
      const key = group && side!=='center' && n.rail?.load_refs.length!==0 && !keep.has(n.refdes) && !expanded.has(n.category_zh)
        ? side+'/'+n.category_zh : n;
      if (!groups.has(key)) groups.set(key,{side,members:[]});
      groups.get(key).members.push(n);
    }
    function add(side,members) {
      const n = members[0], hub = side==='center';
      const box = {n,members,side,hub,index:boxes.length,w:hub ? 218 : 172,h:hub ? 120 : 86,
        incoming:[],outgoing:[],ports:{left:[],right:[],top:[],bottom:[]}};
      boxes.push(box);
      sides[side].push(box);
      for (const m of members) byRef.set(m.refdes,box);
    }
    for (const {side,members} of groups.values()) {
      if (members.length>=3) add(side,members);
      else for (const n of members) add(side,[n]);
    }
    const rank = b => keep.has(b.n.refdes) ? -10 :
      (roles.get(b.n.refdes)?.distance ?? Infinity) + (topologyType(b.n)==='link' ? -.25 : 0);
    const cap = Math.max(4,Math.ceil(Math.sqrt(boxes.length*2/Math.max(.6,aspect))));
    const pitch = 156, step = 264;
    const span = Math.min(3,Math.max(sides.top.length,sides.bottom.length));
    const middle = Math.max(218,span*step-92);
    function put(b,x,row) {
      b.cx=x; b.cy=row*pitch;
      b.x=x-b.w/2; b.y=b.cy-b.h/2;
    }
    if (sides.center.length) put(sides.center[0],0,0);
    for (const side of ['top','bottom']) {
      const row = sides[side];
      row.forEach((b,i) => {
        const count = Math.min(span,row.length-Math.floor(i/span)*span);
        put(b,(i%span-(count-1)/2)*step,(1+Math.floor(i/span))*(side==='top' ? -1 : 1));
      });
    }
    for (const side of ['left','right']) {
      const list = sides[side].sort((a,b) => rank(a)-rank(b));
      const columns = [];
      for (const b of list) {
        const dist = roles.get(b.n.refdes)?.distance;
        let col = dist>=2 && Number.isFinite(dist) && list.length>1 ? 1 : 0;
        while (columns[col]?.length>=cap) col++;
        (columns[col] ||= []).push(b);
      }
      columns.filter(Boolean).forEach((col,i) => col.forEach((b,j) => {
        const row = Math.ceil(j/2)*(j%2 ? -1 : 1);
        put(b,(middle/2+92+b.w/2+i*step)*(side==='left' ? -1 : 1),row);
      }));
    }
    const bundles = new Map();
    for (const e of edges) {
      const a = byRef.get(e.source_ref), b = byRef.get(e.target_ref);
      if (!a || !b || a===b) continue;
      const key = [Math.min(a.index,b.index),Math.max(a.index,b.index),e.domain].join('/');
      if (!bundles.has(key)) bundles.set(key,{a,b,domain:e.domain,edges:[]});
      bundles.get(key).edges.push(e);
    }
    const wires = [...bundles.values()];
    // Port banks face the peer. Voltage and oscillator terminals of the hub
    // stay on their dedicated sides even when an I/O connector also feeds it.
    function face(a,b,domain) {
      if (a.hub && domain!=='data') return domain==='power' ? 'bottom' : 'top';
      if (a.side==='top' || a.side==='bottom') {
        if (a.cy===b.cy) return a.side;
        return a.cy<b.cy ? 'bottom' : 'top';
      }
      if (a.cx===b.cx || (domain!=='data' && a.cy!==b.cy)) return a.cy<b.cy ? 'bottom' : 'top';
      return a.cx<b.cx ? 'right' : 'left';
    }
    for (const w of wires) {
      const {a,b} = w;
      a.outgoing.push(w);
      b.incoming.push(w);
      w.startArrow = w.edges.some(e => !e.membership && (e.direction==='bidirectional' || byRef.get(e.source_ref)===b));
      w.endArrow = w.edges.some(e => !e.membership && (e.direction==='bidirectional' || byRef.get(e.source_ref)===a));
      w.bus = w.edges.length>1 || w.edges[0].nets.length>1;
      w.from = {face:face(a,b,w.domain),peer:b,wire:w};
      w.to = {face:face(b,a,w.domain),peer:a,wire:w};
      a.ports[w.from.face].push(w.from);
      b.ports[w.to.face].push(w.to);
    }
    const xLanes = new Set([-middle/2-46,middle/2+46]);
    for (const b of boxes) {
      if (['left','right'].includes(b.side)) {
        xLanes.add(b.cx-step/2); xLanes.add(b.cx+step/2);
      }
      for (const [face,ports] of Object.entries(b.ports)) {
        const vertical = face==='top' || face==='bottom';
        const sign = face==='top' || face==='left' ? -1 : 1;
        const dim = vertical ? b.w : b.h;
        const along = vertical ? 'cx' : 'cy';
        ports.sort((p,q) => p.peer[along]-q.peer[along]);
        // From the third connection onwards use one socket per domain.
        const sockets = new Map();
        for (const p of ports) {
          const key = ports.length>2 ? p.wire.domain : p;
          if (!sockets.has(key)) sockets.set(key,sockets.size);
          p.socket = sockets.get(key);
        }
        ports.forEach(p => {
          const offset = (p.socket-(sockets.size-1)/2)*Math.min(18,(dim-26)/Math.max(1,sockets.size-1));
          p.point = vertical ? [b.cx+offset,b.cy+sign*b.h/2] : [b.cx+sign*b.w/2,b.cy+offset];
          p.vertical = vertical;
          p.sign = sign;
        });
      }
    }
    // Route between horizontal gutters and full-height side channels. Middle
    // columns can be staggered, so their local gaps are never used as trunks.
    const lanes = [...xLanes];
    const nearest = (x,sign) => lanes.filter(l => (l-x)*sign>0).sort((a,b) => Math.abs(a-x)-Math.abs(b-x))[0];
    const margin = 58;
    const minX = Math.min(0,...boxes.map(b => b.x))-margin;
    const minY = Math.min(0,...boxes.map(b => b.y))-margin;
    const width = Math.max(0,...boxes.map(b => b.x+b.w))+margin-minX;
    const height = Math.max(0,...boxes.map(b => b.y+b.h))+margin-minY;
    for (const w of wires) {
      const {a,b,from:p,to:q} = w;
      const [x,y] = p.point, [u,v] = q.point;
      const offset = {clock:-10,data:0,power:10}[w.domain];
      const ax = nearest(x,p.sign)+offset, bx = nearest(u,q.sign)+offset;
      const ay = a.cy+p.sign*pitch/2+offset, by = b.cy+q.sign*pitch/2+offset;
      const path = [[x,y]];
      if (!p.vertical && !q.vertical) {
        if (Math.abs(x-u)<=100 || (a.cy===b.cy && !boxes.some(t => t!==a && t!==b && t.cy===a.cy &&
            t.cx>Math.min(x,u) && t.cx<Math.max(x,u)))) {
          const mid=(x+u)/2+offset;
          path.push([mid,y],[mid,v]);
        } else if (Math.abs(ax-bx)<1) path.push([ax,y],[ax,v]);
        else {
          const lane = a.cy+(a.cy<b.cy ? 1 : -1)*pitch/2+offset;
          path.push([ax,y],[ax,lane],[bx,lane],[bx,v]);
        }
      } else if (p.vertical && q.vertical) {
        if (ay===by) path.push([x,ay],[u,by]);
        else {
          const trunk = nearest(x,x>0 ? 1 : -1)+offset;
          path.push([x,ay],[trunk,ay],[trunk,by],[u,by]);
        }
      } else if (p.vertical) path.push([x,ay],[bx,ay],[bx,v]);
      else path.push([ax,y],[ax,by],[u,by]);
      path.push([u,v]);
      w.points = path.filter(([x,y],j) => !j || x!==path[j-1][0] || y!==path[j-1][1])
        .map(([x,y]) => [x-minX,y-minY]);
    }
    for (const b of boxes) { b.x-=minX; b.y-=minY; }
    return {boxes,wires,width,height,blocks:true,strokes:topologyHarnesses(wires)};
  }

  // Split at actual branch coordinates, then paint each covered span once.
  // This is visual bundling only. A shared span never creates a net junction.
  function topologyHarnesses(wires) {
    const lines = new Map(), strokes = [];
    for (const w of wires) {
      for (let i=1; i<w.points.length; i++) {
        const a = w.points[i-1], b = w.points[i];
        const axis = Number(a[0]===b[0]), fixed = a[1-axis];
        const key = [w.domain,axis,fixed].join('/');
        if (!lines.has(key)) lines.set(key,{axis,fixed,events:new Map()});
        const events = lines.get(key).events;
        const forward = a[axis]<b[axis];
        for (const [p,begin,arrow] of [[a,forward,i===1 && w.startArrow],
            [b,!forward,i===w.points.length-1 && w.endArrow]]) {
          const t = p[axis];
          if (!events.has(t)) events.set(t,{add:[],remove:[],start:false,end:false});
          const event = events.get(t);
          event[begin ? 'add' : 'remove'].push(w);
          if (arrow) event[begin ? 'start' : 'end'] = true;
        }
      }
    }
    const annotations = new Map();
    for (const {axis,fixed,events} of lines.values()) {
      const point = t => axis ? [fixed,t] : [t,fixed];
      const open = new Set();
      let last;
      for (const t of [...events.keys()].sort((a,b) => a-b)) {
        const event = events.get(t);
        if (open.size) {
          const branches = [...open];
          const w = branches[0];
          const edges = branches.length===1 ? w.edges : branches.flatMap(k => k.edges);
          const harness = branches.length>1;
          const stroke = {a:w.a,b:w.b,domain:w.domain,edges,points:[point(last),point(t)],
            startArrow:events.get(last).start,endArrow:event.end,bus:harness || w.bus,harness,
            length:t-last,hideLabel:true};
          strokes.push(stroke);
          const key = harness ? edges.map(e => e.edge_id).join('/') : w;
          if ((annotations.get(key)?.length || 0)<stroke.length) annotations.set(key,stroke);
        }
        event.remove.forEach(w => open.delete(w));
        event.add.forEach(w => open.add(w));
        last=t;
      }
    }
    for (const s of annotations.values()) s.hideLabel = false;
    return strokes;
  }
