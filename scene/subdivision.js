// Catmull-Clark subdivision of a closed quad cage. Subdivide the rest pose,
// flexed pose and occlusion together so the knuckles stay welded in motion.
export function subdivide(points, faces) {
  const n = points.length
  const dim = points[0].length
  const result = Array.from({length:n}, () => new Float32Array(dim))
  const valence = new Uint8Array(n)
  const edges = new Map()
  const quads = []
  function add(target, source, weight) {
    for (let j=0; j<dim; j++) target[j] += source[j]*weight
  }
  for (const face of faces) {
    const center = new Float32Array(dim)
    const id = result.push(center)-1
    for (const v of face) add(center,points[v],.25)
    const ring = []
    for (let i=0; i<4; i++) {
      const v = face[i], w = face[(i+1)%4]
      valence[v]++
      add(result[v],center,1)
      add(result[v],points[w],1)
      const key = Math.min(v,w)*n + Math.max(v,w)
      let edge = edges.get(key)
      if (edge === undefined) {
        edge = result.push(new Float32Array(dim))-1
        edges.set(key,edge)
        add(result[edge],points[v],.25)
        add(result[edge],points[w],.25)
      }
      add(result[edge],center,.25)
      ring.push(edge)
    }
    for(let i=0;i<4;i++) quads.push([face[i],ring[i],id,ring[(i+3)%4]])
  }
  for (let i=0; i<n; i++) {
    const k = valence[i]
    if(!k) { result[i].set(points[i]); continue }
    for (let j=0; j<dim; j++) result[i][j] = result[i][j]/(k*k) + points[i][j]*(1-2/k)
  }
  return [result,quads]
}
