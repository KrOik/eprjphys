// Project the edges of the stacked copper planes without loading WebGL.
// Render only the sides that intersect the screen, coalescing pointer events.
export function setupContours(path) {
  let current = { x: 0, y: .5 }
  let frame
  function draw() {
    frame = 0
    const unit = Math.min(innerWidth / 13, innerHeight / 8.6)
    const x = innerWidth - unit * (.47 + current.x * .19)
    const radius = 2.65 * unit
    const rise = radius * .55
    const skew = radius * (.05 + current.x * .12)
    const gap = unit * (1.35 - current.y * .61)
    const center = innerHeight * .51
    const layers = Math.ceil((innerHeight / 2 + rise) / gap)
    let d = ''
    for (let i = -layers; i <= layers; i++) {
      const y = center + gap * i
      d += 'M' + (x - radius) + ' ' + y + 'L' + (x - skew) + ' ' + (y - rise) +
        'L' + (x + radius) + ' ' + y + 'L' + (x + skew) + ' ' + (y + rise) + 'Z'
    }
    path.setAttribute('d', d)
    path.setAttribute('stroke-width', Math.max(1.1, unit * .019))
  }
  function schedule() { frame ||= requestAnimationFrame(draw) }
  window.addEventListener('resize', schedule)
  draw()
  return pointer => {
    current = pointer
    schedule()
  }
}
