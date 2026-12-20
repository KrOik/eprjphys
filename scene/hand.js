import { Vector3, CatmullRomCurve3 } from 'three'
import { subdivide } from './subdivision.js'

const V=(...args)=>new Vector3(...args)

// Dorsal view of a left glove. Coordinates follow a 460 x 818 reference
// frame, with depth towards the viewer. The extra columns carry cloth
// coordinates, thumb influence and occlusion across the subdivision.
export function cage(t,pose){
  const points=[], faces=[]
  const add=(v,...attrs)=>points.push([...v.toArray(),...attrs])-1
  function join(a,b,opening=false){
    for(let i=0;i<a.length;i++){
      if(opening && i>=8 && i<12) continue
      const j=(i+1)%a.length
      faces.push([a[i],a[j],b[j],b[i]])
    }
  }
  function cap(loop,pole){
    for(let i=0;i<loop.length;i+=2)
      faces.push([loop[i],loop[i+1],loop[(i+2)%loop.length],pole])
  }
  function palm(s,center,across,back){
    const row=[]
    for(let i=0;i<20;i++){
      const j=Math.min(i,20-i)
      const v=j===0?-1:j===10?1:(j-5)/4.5
      const d=(1-v*v)**.44*(i<10?1:-1)
      const p=center.clone().addScaledVector(across,v).addScaledVector(back,d)
      row.push(add(p,s,v,d,0,0))
    }
    return row
  }

  // Wrist stays seated while the four knuckles rise and fall together.
  const arm=[
    palm(-1.4,V(-231,717,355),V(77,81,82),V(-8,-48,48)),
    palm(-1.3,V(-204,692,339),V(75,80,82),V(-8,-48,48)),
    palm(-.21,V(8,514,166),V(59,65,79),V(-8,-42,43)),
    palm(-.12,V(23,503,158),V(60,67,82),V(-7,-44,44)),
    palm(-.07,V(27,499,156),V(63,70,84),V(-7,-46,46)),
    palm(-.04,V(32,495,154),V(62,68,82),V(-7,-46,46)),
    palm(0,V(36,492,152),V(54,59,79),V(-6,-42,42)),
    palm(.07,V(47,483,140),V(53,57,81),V(-5,-39,43)),
    palm(.23,V(78,455+t*6,103),V(53,64,86),V(-6,-38,44)),
    palm(.48,V(130,407+t*22,57),V(58,72-t*8,106),V(-11,-43,45)),
    palm(.74,V(161,359+t*46,1),V(56,66-t*21,122),V(-14+t*16,-39,41))
  ]
  cap([...arm[0]].reverse(),add(V(-245,730,370),-1.5,0,0,0,0))
  for(let i=1;i<arm.length;i++) join(arm[i-1],arm[i],i>=9)
  const [a,b,c]=arm.slice(-3)
  // Keep the saddle open in both poses, with its apex at the web of the
  // index finger. The thumb ring departs tangentially from this edge.
  function shape(id,x,y,z){points[id].splice(0,3,x,y,z)}
  shape(c[10],222,383+34*t,116)
  shape(c[9],208,369+37*t,141)
  shape(c[8],176,360+41*t,121)
  shape(c[11],209,397+34*t,93)
  shape(b[8],146,409+23*t,181)
  shape(a[9],123,485+10*t,212)
  shape(a[10],135,511+8*t,195)
  const thumb=[c[10],c[9],c[8],b[8],a[8],a[9],a[10],a[11],a[12],b[12],c[12],c[11]]

  // Little, ring, middle and index. Each row is one digit with a knuckle,
  // two interphalangeal joints and the pad. Tips curl into depth.
  const rays=[
    [[134,301,-178],[179,264,-208],[208,252,-234],[227,246,-250]],
    [[157,278,-120],[216,240,-161],[253,232,-193],[270,229,-221]],
    [[182,273,-57],[236,235,-106],[269,228,-145],[288,226,-169]],
    [[203,293,7],[251,248,-35],[280,230,-72],[294,219,-101]]
  ]
  const bent=[
    [[127,355,-180],[175,365,-217],[205,386,-248],[210,399,-266]],
    [[155,338,-116],[213,355,-162],[241,384,-200],[246,402,-219]],
    [[193,339,-55],[244,354,-109],[266,386,-149],[269,401,-174]],
    [[211,359,11],[257,365,-42],[279,383,-78],[281,391,-108]]
  ]
  const paths=pose?.paths ?? rays.map((row,i)=>row.map((src,j)=>{
    const p=V(...src).lerp(V(...bent[i][j]),t)
    const arc=4*t*(1-t)
    p.x+=[0,4,9,13][j]*arc
    p.y+=[4,2,1,-1][j]*arc
    p.z+=[0,7,13,21][j]*arc
    return p
  }))

  // Three shared crotches connect the knuckles into one continuous surface.
  if(pose) pose.fitPalm(points)
  const across=pose?.across ?? V(.37,.3,.91).normalize()
  const edges=[], back=[], underside=[], webs=[]
  const roots=paths.map(path=>path[0])
  for(let i=0;i<5;i++){
    const m=i===0?roots[0].clone().addScaledVector(across,-24):
            i===4?roots[3].clone().addScaledVector(across,28):
            roots[i-1].clone().lerp(roots[i],.5)
    edges.push(m)
    const v=i*.5-1
    webs.push(add(m.clone().add(pose?.web ?? V(11,-9+12*t,-11)),1.055,v,0,0,i>0&&i<4?.54:.05))
    if(i && i<4){
      const n=pose?.normal ?? V(-.38+.63*t,-.85,.42).normalize()
      back.push(add(m.clone().addScaledVector(n,26),1,v,.94,0,.125))
      underside.push(add(m.clone().addScaledVector(n,-26),1,v,-.94,0,.28))
    }
  }
  const tops=[],bottoms=[]
  for(let i=0;i<4;i++){
    const n=pose?.normal ?? V(-.35+t*.59,-.88,.43).normalize()
    const v=i*.5-.75
    tops.push(add(roots[i].clone().addScaledVector(n,i?38:31),1,v,1,0,0))
    bottoms.push(add(roots[i].clone().addScaledVector(n,i?-32:-28),1,v,-1,0,.16))
  }
  const sides=[0,3].map((i)=>{
    const p=edges[i?4:0]
    const n=pose?.normal ?? V(-.32+t*.56,-.88,.43).normalize()
    return [1,-1].map(sign=>add(p.clone().addScaledVector(n,sign*19),1,i?.95:-.95,sign*.61,0,0))
  })
  const dorsal=[sides[0][0],tops[0],back[0],tops[1],back[1],tops[2],back[2],tops[3],sides[1][0]]
  const volar=[sides[0][1],bottoms[0],underside[0],bottoms[1],underside[1],bottoms[2],underside[2],bottoms[3],sides[1][1]]
  join(c,[webs[0],...dorsal,webs[4],...volar.slice().reverse()])

  function digit(ring,nodes,radius,isThumb=false){
    const curve=pose?.garmentCurve?.(nodes,isThumb) ?? new CatmullRomCurve3(nodes,false,'catmullrom',.46)
    const start=isThumb?0:.11
    const n=ring.length
    // Short paired rings on both sides of a joint make the glove compress
    // into a valley and lift at the neighbouring folds.
    const sections=[[start,isThumb?1.31:1.12],[.21,1.01],[.285,1],[.31,1.02],[.335,1.01],
      [.365,.995],[.425,.972],[.56,.92],[.618,.93],[.64,.946],[.667,.944],
      [.70,.921],[.78,.87],[.9,.814],[.99,.744],[1.048,.55],[1.08,.32]]
    const side=isThumb?(pose?.thumbSide ?? V(.42,.9,.06)):across
    let prev=ring
    for(const [u,r] of sections){
      const dir=pose && !isThumb ? pose.tangent(curve,u) : curve.getTangent(Math.min(1,u))
      const center=curve.getPoint(Math.min(1,u))
      if(u>1)center.addScaledVector(dir,radius*(u-1)*7.9)
      const front=dir.clone().cross(side).normalize()
      const lateral=front.clone().cross(dir)
      const row=[]
      for(let i=0;i<n;i++){
        const theta=i*2*Math.PI/n, v=-Math.cos(theta), d=Math.sin(theta)
        const width=radius*(r+(u<.9?(r-1)*.25*t:0))
        const p=center.clone().addScaledVector(lateral,width*v).addScaledVector(front,width*d)
        const shade=(isThumb?0:.08)+(1-d)*.045
        row.push(add(p,1+u,v,d,isThumb?1:0,shade))
      }
      join(prev,row)
      prev=row
    }
    cap(prev,add(curve.getPoint(1).addScaledVector(curve.getTangent(1),radius*.74),2.105,0,0,isThumb?1:0,.03))
  }
  paths.forEach((path,i)=>{
    const j=i*2
    digit([webs[i],dorsal[j],dorsal[j+1],dorsal[j+2],webs[i+1],volar[j+2],volar[j+1],volar[j]],path,[21.4,24,25,24.5][i])
  })
  digit(thumb,pose?.thumb ?? [
    V(207,454+21*t,168),V(256-7*t,438+26*t,150),
    V(303-15*t,407+39*t,121),V(326-18*t,383+49*t,85)
  ],31.5,true)
  return [points,faces]
}

export function handSurface(){
  const [open,faces]=cage(0)
  const [middle]=cage(.5), [closed]=cage(1)
  const used=[...new Set(faces.flat())]
  const remap=new Map(used.map((j,i)=>[j,i]))
  let vertices=used.map(i=>[...open[i],...middle[i].slice(0,3),...closed[i].slice(0,3)])
  let quads=faces.map(face=>face.map(i=>remap.get(i)))
  for(let i=0;i<3;i++) [vertices,quads]=subdivide(vertices,quads)
  return {vertices,indices:quads.flatMap(([a,b,c,d])=>[a,b,c,a,c,d])}
}
