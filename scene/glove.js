import * as T from 'three'
import {handSurface} from './hand.js'
import {clothRelief} from './folds.js'
import {materialForGlove} from './fabric.js'

function softenNormals(geo){
  const normals=geo.attributes.normal.array
  const mixed=normals.slice()
  const tri=geo.index.array
  for(let i=0;i<tri.length;i+=3){
    for(let j=0;j<3;j++){
      const a=3*tri[i+j],b=3*tri[i+(j+1)%3]
      for(let k=0;k<3;k++){
        mixed[a+k]+=.2*normals[b+k]
        mixed[b+k]+=.2*normals[a+k]
      }
    }
  }
  normals.set(mixed)
  geo.normalizeNormals()
}

function buildGeometry(){
  const {vertices,indices}=handSurface()
  const cloth=vertices.map(clothRelief)
  const geo=new T.BufferGeometry()
  geo.setIndex(indices)
  const attr=(name,values,n=3)=>geo.setAttribute(name,new T.Float32BufferAttribute(values,n))
  // Anchor all three poses at the same wrist. Keep base normals so the
  // depth of the folds can be tuned independently of finger flexion.
  for(const [id,offset,strength] of [['end',11,1.2],['mid',8,1.07],['start',0,1]]){
    attr('position',vertices.flatMap(p=>[(p[offset]-36)/70,(492-p[offset+1])/70,(p[offset+2]-152)/70]))
    geo.computeVertexNormals()
    softenNormals(geo)
    const {position,normal}=geo.attributes
    if(id!=='start')geo.setAttribute(id+'Position',position)
    geo.setAttribute(id+'Base',normal.clone())
    for(let i=0;i<vertices.length;i++){
      for(let j=0;j<3;j++) position.array[i*3+j]+=normal.array[i*3+j]*cloth[i][0]*strength/70
    }
    geo.computeVertexNormals()
    softenNormals(geo)
    if(id!=='start')geo.setAttribute(id+'Normal',normal.clone())
  }
  attr('cloth',vertices.flatMap((p,i)=>[p[3],p[6],p[7],cloth[i][1]]),4)
  attr('tailoring',vertices.flatMap(p=>[p[4],p[5]]),2)
  attr('fold',cloth.map(c=>c[0]/70),1)
  geo.computeBoundingSphere()
  return geo
}

export function glove(){
  const g=new T.Group(),geometry=buildGeometry()
  const motion={value:new T.Vector3()}, relief={value:1}
  for(const outline of [false,true]){
    const mesh=new T.Mesh(geometry,materialForGlove({motion,relief},outline))
    mesh.frustumCulled=false
    g.add(mesh)
  }
  return {g,motion,relief}
}
