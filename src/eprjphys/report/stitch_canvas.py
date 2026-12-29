"""Self-contained Y-up raster renderer shared with the LC EDA iframe build."""

STITCH_CANVAS_JS = r"""
const StitchCanvas = (() => {
  const cache = new WeakMap();
  function decode(m) {
    if (cache.has(m)) return cache.get(m);
    const raw = atob(m.data);
    const bytes = Uint8Array.from(raw, c => c.charCodeAt(0));
    const pixels = new DataView(bytes.buffer);
    const image = document.createElement('canvas');
    image.width = m.nx;
    image.height = m.ny;
    const ctx = image.getContext('2d');
    const styles = getComputedStyle(document.documentElement);
    const token = key => styles.getPropertyValue('--'+key).trim();
    const palette = Array.from({length:9},(_,i)=>token('heat-'+i));
    // Resolve each CSS token once, then write the full raster in a single draw.
    const values = new Float32Array(m.nx*m.ny).fill(NaN);
    const raster = ctx.createImageData(m.nx,m.ny);
    const words = new Uint32Array(raster.data.buffer);
    const swatches = [...palette,token('pcb-text'),token('heat-nodata')].map(fill=>{
      ctx.clearRect(0,0,1,1);
      ctx.fillStyle = fill;
      ctx.fillRect(0,0,1,1);
      return ctx.getImageData(0,0,1,1).data;
    });
    const colors = swatches.map(c=>new Uint32Array(c.buffer)[0]);
    // Interpolate in the same EDS scale on both surfaces. Reserve its near-black
    // endpoint for the background so small, fully covered pours remain legible.
    const ramp = new Uint32Array(257), rgba = new Uint8ClampedArray(ramp.buffer);
    for (let k=0;k<ramp.length;k++) {
      const level=k<=128 ? 1+3*Math.sqrt(k/128) : 5+3*(k-129)/127;
      const i=Math.floor(level), mix=level-i;
      for(let c=0;c<4;c++) rgba[4*k+c]=swatches[i][c]*(1-mix)+swatches[i+1][c]*mix;
    }
    let minX=m.nx, minY=m.ny, maxX=-1, maxY=-1;
    for (let j=0;j<m.ny;j++) {
      for (let i=0;i<m.nx;i++) {
        const k = j*m.nx+i, u = pixels.getUint16(2*k,true);
        if (u === 65535) continue;
        const d = u/100;
        let color;
        if (u === 65533) color = colors[(i+j)%7<2?9:10];
        else if (u === 65534 && m.kind==='return_distance_mm') {
          color = colors[(i-j)%6===0 ? 3 : 2];
        } else {
          const scale = d/m.target_mm;
          color = ramp[Math.min(256,Math.ceil(scale*128))];
        }
        if (u<65533) values[k] = d;
        words[(m.ny-j-1)*m.nx+i] = color;
        minX=Math.min(minX,i); maxX=Math.max(maxX,i);
        minY=Math.min(minY,j); maxY=Math.max(maxY,j);
      }
    }
    ctx.putImageData(raster,0,0);
    const bounds = maxX<0 ? null : [minX,minY,maxX+1,maxY+1];
    const result = {image,values,token,pixels,bounds};
    cache.set(m,result);
    return result;
  }
  function draw(canvas,report,m,project,plan,alpha=1,dpr=1) {
    const ctx = canvas.getContext('2d');
    const styles = getComputedStyle(document.documentElement);
    const token = key => styles.getPropertyValue('--'+key).trim();
    const scale = Math.abs(project(1,0)[0]-project(0,0)[0]);
    ctx.save();
    ctx.setTransform(dpr,0,0,dpr,0,0);
    if (m) {
      const {image} = decode(m);
      const [ox,oy] = m.origin_mm;
      const [left,bottom] = project(ox,oy);
      const [right,top] = project(ox+m.nx*m.dx_mm,oy+m.ny*m.dx_mm);
      ctx.imageSmoothingEnabled = false;
      ctx.globalAlpha = alpha;
      ctx.drawImage(image,left,top,right-left,bottom-top);
      ctx.globalAlpha = 1;
    }
    function ring(x,y,r,color,width) {
      ctx.strokeStyle = token(color);
      ctx.lineWidth = width;
      ctx.beginPath();
      ctx.arc(...project(x,y),Math.max(2,r*scale),0,2*Math.PI);
      ctx.stroke();
    }
    for (const [n,x,y,d] of (m && report.holes) || []) {
      if (n===m.net) ring(x,y,d/2,'pcb-layer-multi',1.5);
    }
    for (const t of (m && report.targets) || []) {
      if (t.ends.some(e=>!e.served && (!e.ref_layer ||
           (e.ref_layer===m.layer && e.ground_net===m.net)))) {
        ring(t.x_mm,t.y_mm,.58,'pcb-layer-outline',2.5);
      }
    }
    for (const patch of plan?.patches || []) {
      const p = patch.params;
      if (!p) continue;
      const color = p.stub_points_mm?'pcb-layer-silk-top':
        p.stitch_role==='return_via'?'heat-8':'pcb-layer-silk-bottom';
      if (p.stub_points_mm) {
        ctx.strokeStyle = token(color);
        ctx.lineWidth = Math.max(2,scale*p.stub_width_mm);
        ctx.beginPath();
        p.stub_points_mm.forEach((pt,i)=>ctx[i?'lineTo':'moveTo'](...project(...pt)));
        ctx.stroke();
      }
      ring(p.x_mm,p.y_mm,p.pad_mm/2,color,2);
    }
    for (const b of plan?.blocked || []) {
      const [x,y] = project(b.x_mm,b.y_mm);
      ctx.strokeStyle = token('pcb-layer-outline');
      ctx.beginPath();
      ctx.moveTo(x-4,y-4); ctx.lineTo(x+4,y+4);
      ctx.moveTo(x-4,y+4); ctx.lineTo(x+4,y-4); ctx.stroke();
    }
    ctx.restore();
  }
  return {draw,decode};
})();
"""

