// The three reference poses come from the extension, halfway closure
// and deepest pinch in the video. Vertical pointer position replaces time.
export function sampleGesture(down){
  return {
    fingers:down,
    thumb:.16+.68*down,
    palm:.12+down*(1.29-.46*down),
    wrist:5+24*(down-.5)
  }
}
