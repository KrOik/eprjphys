import * as T from 'three'

// Filtered, low-contrast cotton weave. Sampling in garment coordinates
// keeps the yarn fixed to the surface while the joints bend.
function cotton(){
  const n=256, pixels=new Uint8Array(n*n)
  let seed=7327
  for(let i=0;i<pixels.length;i++){
    seed=seed*16807%2147483647
    const x=i%n,y=i>>8
    const ribs=Math.cos(Math.PI*x*.5+.55*Math.sin(y*Math.PI*.25))
    const loops=Math.sin(y*Math.PI*.5+Math.sin(x*Math.PI*.25))
    pixels[i]=128+40*ribs+23*loops+90*(seed/2147483647-.5)
  }
  const map=new T.DataTexture(pixels,n,n,T.RedFormat)
  map.wrapS=map.wrapT=T.RepeatWrapping
  map.minFilter=T.LinearMipMapLinearFilter
  map.magFilter=T.LinearFilter
  map.generateMipmaps=true
  map.needsUpdate=true
  return map
}
const weave={value:cotton()}

export function materialForGlove(uniforms,outline){
  return new T.ShaderMaterial({
    side:outline ? T.BackSide : T.FrontSide,
    uniforms:{...uniforms,weave},
    defines:outline?{INK:1}:{},
    vertexShader:`
      attribute vec3 endPosition,midPosition;
      attribute vec3 startBase,midBase,endBase;
      attribute vec3 midNormal,endNormal;
      attribute vec4 cloth;
      attribute vec2 tailoring;
      attribute float fold;
      #ifdef ARTICULATED
        attribute vec3 rest;
      #endif
      uniform vec3 motion;
      uniform float relief;
      varying vec3 vN;
      varying vec4 vFabric;
      varying vec2 vTailor;
      varying vec2 vYarn;
      void main(){
        float s=cloth.x;
        #ifdef ARTICULATED
        vec3 p=position, base=normal, n=normal;
        vec3 yarn=rest;
        #else
        vec3 yarn=position;
        float f=mix(motion.z,motion.x,smoothstep(.93,1.76,s));
        float t=mix(f,motion.y,cloth.y);
        // Interpolate through extended, passing and curled poses at the
        // recorded phases for each part of the hand.
        vec3 weights=vec3((1.-t)*(1.-2.*t),4.*t*(1.-t),t*(2.*t-1.));
        vec3 p=mat3(position,midPosition,endPosition)*weights;
        vec3 base=mat3(startBase,midBase,endBase)*weights;
        vec3 bent=mat3(normal,midNormal,endNormal)*weights;
        vec3 n=normalize(mix(base,bent,relief));
        p+=base*fold*(relief-1.)*(1.+.2*t);
        #endif
        vFabric=vec4(s,cloth.y,cloth.z,cloth.w*relief);
        vTailor=tailoring;
        vYarn=vec2(yarn.x+.37*yarn.z,yarn.y-.6*yarn.z)*.36;
        vN=normalMatrix*n;
        #ifdef INK
          p+=normalize(mix(base,n,.28))*(.029-.01*n.y);
        #endif
        gl_Position=projectionMatrix*modelViewMatrix*vec4(p,1.);
      }`,
    fragmentShader:`
      varying vec3 vN;
      varying vec4 vFabric;
      varying vec2 vTailor;
      varying vec2 vYarn;
      uniform sampler2D weave;
      float gaussian(float x){return exp(-x*x);}
      float seam(float q,float w){
        // White raised welt with a soft occluded edge and a narrow lit lip.
        float x=q/max(w,.021);
        return .117*gaussian(x+.35)-.168*gaussian(x-.84)-.04*gaussian(x-1.9);
      }
      void main(){
        #ifdef INK
          gl_FragColor=vec4(.145,.112,.15,1.);
        #else
          vec3 N=normalize(vN);
          float s=vFabric.x, v=vTailor.x, d=vTailor.y;
          float occlusion=vFabric.z+vFabric.w;
          float key=dot(N,normalize(vec3(-.66,.79,.37)));
          float diffuse=clamp(.44+.64*key-occlusion,.0,1.);
          float band=smoothstep(.33,.48,key-.68*occlusion);
          vec3 reflected=vec3(.58,.54,.615);
          vec3 pearl=vec3(1.,.988,.988);
          vec3 color=mix(reflected,pearl,.76*diffuse+.24*band);
          color+=.064*pow(1.-clamp(N.z,.0,1.),3.);
          color-=.19*occlusion;

          float thread=0.;
          float width=max(.024,.68*fwidth(v));
          for(int i=-1;i<=1;i++){
            float side=float(i);
            float q=v-side*.48*(.56+.49*s);
            float ends=smoothstep(.23,.32,s)*(1.-smoothstep(.81,.94,s+.04*abs(side)));
            thread+=seam(q,width)*ends*smoothstep(.5,.85,d)*(1.-smoothstep(.0,.12,vFabric.y));
          }
          // Double stitched cuff and the narrow side seam, visible only on
          // the thumb-facing side of the fingertips.
          thread+=seam((s+.105)*2.7,.023)*.72;
          thread+=seam((s+.15)*2.7,.023)*.28;
          thread+=seam(d-.04,.049)*smoothstep(1.12,1.34,s)*(1.-smoothstep(1.88,2.07,s))*smoothstep(.76,.98,v)*.61;
          float gusset=seam(vFabric.y-.18,.047)*smoothstep(.08,.46,d);
          thread+=.49*gusset;
          float fiber=texture2D(weave,vYarn).r-.5;
          color+=thread+.097*fiber-.012;
          gl_FragColor=vec4(color,1.);
        #endif
      }`
  })
}
