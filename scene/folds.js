// Material coordinates run along the fabric (s), across it (v) and from
// palm to back (d). The three points are sewn into the back panel; the
// gathering at the wrist and inside the joints compresses with the grip.
const bell=x=>Math.exp(-x*x)
function gather(x){
  return .8*bell(x+1.12)-bell(x)+.24*bell(x-1.48)
}
export function clothRelief([,,,s,v,d,thumb]){
  let height=0, shadow=0
  const dorsal=Math.max(0,d)*(1-thumb)
  const crease=(q,strength,mask)=>{
    height+=strength*mask*gather(q)
    shadow+=.09*mask*bell(q)
  }
  if(s<1.12){
    // A few short, asymmetric tucks where the cuff meets the wrist.
    crease((s-.075+.085*v-.032*v*v)/.036,3.8,bell((v-.58)/.47))
    crease((s-.15+.155*v)/.047,2.9,bell((v-.24)/.44))
    crease((s-.16-.1*v-.026*v*v)/.041,3.1,bell((v+.65)/.48))
    crease((s-.225-.185*v)/.034,2,bell((v+.45)/.29))
    // The thumb gusset stretches diagonally from the heel of the hand.
    crease((s-.5+.43*(v-.59))/.085,1.95,bell((v-.68)/.29)*Math.max(0,1-4*thumb))
    const length=Math.max(0,Math.min(1,(s-.22)*10,(.94-s)*9))
    for(const line of [-.48,0,.48]){
      const q=(v-line*(.56+.49*s))/.05
      height+=1.55*bell(q)*length*dorsal*Math.max(0,1-6*thumb)
    }
    for(const knuckle of [-.75,-.25,.25,.75]){
      height+=2.8*bell((v-knuckle)/.16)*bell((s-.92)/.24)*dorsal
    }
  }
  if(s>1.12){
    const side=bell((d+.16)/.62)
    crease((s-1.326-.047*v+.035*d)/.038,1.32,side)
    crease((s-1.39+.026*v-.055*d)/.026,.99,side*bell((v-.73)/.52))
    crease((s-1.67+.034*v-.028*d)/.032,.98,side)
  }
  return [height,shadow]
}
