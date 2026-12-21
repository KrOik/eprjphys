  // Layout is a projection. Neither folding nor bundling changes the source netlist.
  function topologyLayout(nodes, edges, {route = [], vertical = false, group = false, expanded = new Set(), aspect = 1.4} = {}) {
    const spine = new Map(route.map((hop,i) => [hop.edge_id,{ ...hop, i }]));
    const keep = new Set(route.flatMap(h => [h.source_ref,h.target_ref]));
    const groups = new Map(), byRef = new Map(), boxes = [];
    for (const n of nodes) {
      const key = group && n.category_zh && n.rail?.load_refs.length!==0 &&
        !keep.has(n.refdes) && !expanded.has(n.category_zh) ? n.category_zh : n;
      if (!groups.has(key)) groups.set(key,[]);
      groups.get(key).push(n);
    }
    function addBox(members) {
      const box = { index:boxes.length, members, n:members[0], layer:0, before:new Set(), after:new Set(),
        incoming:[], outgoing:[], w:168, h:94 };
      boxes.push(box);
      for (const n of members) byRef.set(n.refdes,box);
    }
    for (const members of groups.values()) {
      if (members.length >= 3) addBox(members);
      else members.forEach(n => addBox([n]));
    }
    // Choose an acyclic ordering for placement only. Keep feedback paths and
    // both endpoint directions for rendering, even on a folded module.
    function reaches(a,b) {
      const todo = [a], seen = new Set(todo);
      while (todo.length) {
        const v = todo.pop();
        if (v === b) return true;
        v.after.forEach(w => { if (!seen.has(w)) { todo.push(w); seen.add(w); } });
      }
      return false;
    }
    const bundles = new Map();
    for (const edge of edges.slice().sort((a,b) => (spine.get(a.edge_id)?.i ?? Infinity) - (spine.get(b.edge_id)?.i ?? Infinity))) {
      const h = spine.get(edge.edge_id) || edge;
      const a = byRef.get(h.source_ref), b = byRef.get(h.target_ref);
      if (!a || !b || a === b) continue;
      const key = [Math.min(a.index,b.index),Math.max(a.index,b.index),edge.domain].join('/');
      if (!bundles.has(key)) {
        bundles.set(key,{ a,b,edges:[],domain:edge.domain });
        if (!reaches(b,a)) { a.after.add(b); b.before.add(a); }
      }
      bundles.get(key).edges.push(edge);
    }
    const queue = [], layers = [];
    for (const box of boxes) {
      box.remaining = box.before.size;
      if (!box.remaining) queue.push(box);
    }
    for (const box of queue) {
      const row = layers[box.layer] || (layers[box.layer] = []);
      box.order = row.length;
      row.push(box);
      for (const next of box.after) {
        next.layer = Math.max(next.layer,box.layer+1);
        if (!--next.remaining) queue.push(next);
      }
    }
    for (let sweep = 0; sweep < 4; sweep++) {
      for (const row of sweep % 2 ? layers.slice().reverse() : layers) {
        for (const b of row) {
          const near = [...(sweep % 2 ? b.after : b.before)];
          b.mean = near.length ? near.reduce((a,v) => a+v.order,0)/near.length : b.order;
        }
        row.sort((a,b) => a.mean-b.mean);
        row.forEach((b,i) => { b.order = i; });
      }
    }
    // All columns share row gutters. Long connections can always cross the
    // board in a gutter without passing through an unrelated card.
    const length = vertical ? 94 : 168, breadth = vertical ? 168 : 94;
    const step = length + (vertical ? 90 : 116), pitch = breadth + 46, pad = 28;
    const xy = (u,v) => vertical ? [v,u] : [u,v];
    const columns = [];
    let limit = 1, cost = Infinity;
    // Wrap a long rank only when extra columns actually improve fitted zoom.
    for (let cap=Math.max(1,...layers.map(row => row.length)); cap>=1; cap--) {
      const chunks = layers.map(row => Math.ceil(row.length/cap));
      const count = chunks.reduce((sum,k) => sum+k,0);
      const depth = Math.max(1,...layers.map((row,i) => Math.ceil(row.length/chunks[i])));
      const [w,h] = xy((count-1)*step+length,2*pad+(depth-1)*pitch+breadth);
      const score = Math.max(w/aspect,h);
      if (score<cost) { limit = cap; cost = score; }
    }
    for (const row of layers) {
      const size = Math.ceil(row.length/Math.ceil(row.length/limit));
      for (let i=0; i<row.length; i+=size) columns.push(row.slice(i,i+size));
    }
    // Keep a clear lane through skipped ranks of a selected cascade. No
    // unrelated card or collinear wire may sit on that lane.
    const anchors = columns.map(col => col.find(b => keep.has(b.n.refdes)));
    const reserve = anchors.filter(Boolean).length>1;
    if (!reserve) anchors.fill(undefined);
    const rows = Math.max(1,...columns.map((c,i) => c.length+Number(reserve && !anchors[i])));
    const centerRow = Math.floor((rows-1)/2);
    columns.forEach((col,i) => {
      const others = col.filter(b => b!==anchors[i]);
      let row = Math.floor((rows-others.length-Number(reserve))/2);
      for (const b of col) {
        b.col = i;
        if (reserve && row===centerRow) row++;
        b.row = b===anchors[i] ? centerRow : row++;
        b.u = i*step;
        b.v = pad+b.row*pitch;
        [b.x,b.y] = xy(b.u,b.v);
      }
    });
    const wires = [...bundles.values()];
    for (const wire of wires) {
      if (wire.a.col > wire.b.col) [wire.a,wire.b] = [wire.b,wire.a];
      wire.a.outgoing.push(wire);
      wire.b.incoming.push(wire);
      wire.startArrow = wire.edges.some(e => e.direction === 'bidirectional' || byRef.get(e.source_ref) === wire.b);
      wire.endArrow = wire.edges.some(e => e.direction === 'bidirectional' || byRef.get(e.source_ref) === wire.a);
      const e = wire.edges[0];
      // Only a shared physical net may have a junction dot. Parallel channels
      // in an interface or independent nets crossing a track are not shorts.
      wire.net = wire.edges.length === 1 && e.nets.length === 1 ? e.nets[0] : null;
      wire.bus = wire.edges.length > 1 || e.nets.length > 1;
      wire.onRoute = spine.has(e.edge_id);
    }
    for (const b of boxes) {
      for (const side of ['incoming','outgoing']) {
        const from = side === 'outgoing', other = from ? 'b' : 'a';
        const ports = new Map();
        for (const w of b[side].sort((x,y) => x[other].row-y[other].row)) {
          const key = b[side].length>2 ? w.domain : from && w.net && b.members.length===1 ? w.net : w;
          if (!ports.has(key)) ports.set(key,{ wires:[] });
          ports.get(key).wires.push(w);
        }
        let i=0;
        const ordered = [...ports.values()];
        const main = ordered.findIndex(p => p.wires.some(w => w.onRoute));
        const center = main<0 ? (ports.size-1)/2 : Math.floor(ports.size/2);
        if (main>=0) ordered.splice(center,0,ordered.splice(main,1)[0]);
        for (const port of ordered) {
          const offset = (i-center)*Math.min(17,(breadth/2-13)/Math.max(1,center));
          port.v = b.v+breadth/2+offset;
          for (const w of port.wires) w[from ? 'out' : 'in'] = port;
          i++;
        }
      }
    }
    const tracks = new Map(), lanes = new Map();
    function channel(col,port) {
      if (!tracks.has(col)) tracks.set(col, new Set());
      tracks.get(col).add(port);
    }
    for (const w of wires) {
      channel(w.a.col,w.out);
      if (w.b.col > w.a.col+1) channel(w.b.col-1,w.in);
    }
    for (const [col,ports] of tracks) {
      let i=0;
      for (const p of ports) p.u = col*step+length+14+(step-length-28)*(++i)/(ports.size+1);
    }
    for (const w of wires) {
      const start = w.a.u+length, end = w.b.u;
      const points = [[start,w.out.v],[w.out.u,w.out.v]];
      if (reserve && w.onRoute && w.out.v===w.in.v && w.b.col>w.a.col+1 &&
          !anchors.slice(w.a.col+1,w.b.col).some(Boolean)) {
        points.pop();
      } else if (w.b.col > w.a.col+1) {
        const r = Math.ceil((w.a.row+w.b.row)/2);
        const slot = lanes.get(r) || 0;
        lanes.set(r,slot+1);
        const v = pad+r*pitch-(pitch-breadth)/2+([0,-1,1,-2,2,-3,3][slot%7])*5;
        points.push([w.out.u,v],[w.in.u,v],[w.in.u,w.in.v]);
      } else points.push([w.out.u,w.in.v]);
      points.push([end,w.in.v]);
      w.elbow = points[2]?.[1] ?? w.out.v;
      if (points.length===4 && w.out.v===w.in.v) points.splice(1,2);
      w.points = points.map(([u,v]) => xy(u,v));
    }
    for (const w of wires) {
      if (w.out.wires.length<2 || !w.net || !w.out.wires.every(k => k.net===w.net)) continue;
      const levels = [w.out.v,...w.out.wires.map(k => k.elbow)];
      const min = Math.min(...levels), max = Math.max(...levels);
      w.junctions = [...new Set([w.out.v,w.elbow])].filter(v => min<v && v<max).map(v => xy(w.out.u,v));
    }
    const [width,height] = xy((columns.length-1)*step+length, 2*pad+(rows-1)*pitch+breadth);
    return {boxes,wires,width,height,vertical};
  }

  // In the expanded view each row follows an actual pin pair. A series
  // component may have differently named nets on its two sides.
  function topologyBusLayout(wire) {
    const rows = [];
    for (const e of wire.edges) {
      const reversed = wire.a.n.refdes !== e.source_ref;
      const arrow = e.direction === 'bidirectional' ? ' ↔ ' : reversed ? ' ← ' : ' → ';
      for (const [pairIndex,p] of e.pin_pairs.entries()) {
        const [a,b] = reversed ? ['target','source'] : ['source','target'];
        const left = p[a+'_net'], right = p[b+'_net'];
        rows.push({ edge:e, pairIndex, left:p[a+'_pin'], right:p[b+'_pin'],
          label:left === right ? left : left+arrow+right, reversed });
      }
    }
    const height = 70+rows.length*26, width = 732;
    const boxes = [wire.a,wire.b].map((box,i) => {
      const n = box.n;
      const names = new Map([...n.input_ports,...n.output_ports,...n.bidir_ports,...n.power_ports].map(p => [p.pin_number,p.pin_name]));
      const pins = rows.map(row => {
        const pin = i ? row.right : row.left;
        return [pin,names.get(pin) !== pin ? names.get(pin) : ''].filter(Boolean).join(' · ');
      });
      return { n,members:[n],x:i ? width-194 : 0,y:0,w:194,h:height,pins };
    });
    const wires = rows.map(({edge:e,pairIndex,label,reversed},i) => ({
      a:boxes[0],b:boxes[1],edges:[e],domain:e.domain,label,pairIndex,
      startArrow:reversed || e.direction === 'bidirectional',endArrow:!reversed || e.direction === 'bidirectional',
      points:[[194,64+i*26],[width-194,64+i*26]],
    }));
    return {boxes,wires,width,height,vertical:false,bus:true};
  }
