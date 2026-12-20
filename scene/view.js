import {Vector3,Quaternion,MathUtils} from 'three'

// Both models share the same world coordinates and yaw transform. The
// wrist is the hand mesh origin, so find the palm before taking the midpoint.
const palm=new Vector3(),pivot=new Vector3(),up=new Vector3(0,1,0)
const yaw=new Quaternion()
export function turnModels(hand,contours,flex,horizontal,limit){
  // The centre section of the hand cage moves down as the fingers curl.
  palm.set((130-36)/70,(492-407-22*flex)/70,(57-152)/70)
  palm.multiply(hand.scale).applyQuaternion(hand.quaternion).add(hand.position)
  pivot.lerpVectors(palm,contours.position,.5)
  const degrees=MathUtils.clamp(horizontal,-1,1)*MathUtils.clamp(limit,0,12)
  yaw.setFromAxisAngle(up,MathUtils.degToRad(degrees))
  for(const model of [hand,contours]){
    model.position.sub(pivot).applyQuaternion(yaw).add(pivot)
    model.quaternion.premultiply(yaw)
  }
}
