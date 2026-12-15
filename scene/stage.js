import { Group, MathUtils, OrthographicCamera, Scene, WebGLRenderer } from 'three'
import { glove } from './glove.js'
import { sampleGesture } from './gesture.js'
import { turnModels } from './view.js'

// The canvas covers the glove only, leaving the rest of the display in HTML.
// The camera matches the pre-rendered 680px square, including the wrist pivot.
function mountGlove(canvas, width) {
  const options = { alpha: true, antialias: true, powerPreference: 'low-power' }
  const context = canvas.getContext('webgl2', options)
  if (!context) return null
  const renderer = new WebGLRenderer({ canvas, context, ...options })
  const scene = new Scene()
  const camera = new OrthographicCamera(0, 680, 680, 0, .1, 2000)
  camera.position.z = 1050
  const { g: hand, motion, relief } = glove()
  const anchor = new Group()
  scene.add(hand)
  relief.value = 1.25
  const current = { x: 0, y: .5 }
  const target = { ...current }
  let frame, last = 0

  function draw() {
    const pose = sampleGesture(current.y)
    const bend = v => MathUtils.clamp(v - .11, 0, 1)
    motion.value.set(bend(pose.fingers), bend(pose.thumb), bend(pose.palm))
    hand.scale.setScalar(70 * 1660 / 1150)
    // As the fingers straighten, lower the wrist to keep the fingertip
    // below the software preview. The resting pose matches the poster.
    const extension = Math.max(0, .5 - current.y)
    hand.position.set(113.6, 94.4 - pose.wrist * 1660 / 1150 - extension * 252, 0)
    hand.rotation.set(0, 0, 0)
    anchor.position.set(1200, 300, -132)
    anchor.rotation.set(0, 0, 0)
    turnModels(hand, anchor, motion.value.z, current.x, 12)
    renderer.render(scene, camera)
  }

  function resize(nextWidth) {
    if (!nextWidth || context.isContextLost()) return
    width = nextWidth
    renderer.setSize(width, width, false)
    draw()
    self.postMessage('ready')
  }
  function tick(time) {
    const easing = 1 - Math.exp(-.018 * MathUtils.clamp(time - last, 0, 100))
    last = time
    current.x += (target.x - current.x) * easing
    current.y += (target.y - current.y) * easing
    const done = Math.abs(target.x - current.x) + Math.abs(target.y - current.y) < .001
    if (done) Object.assign(current, target)
    draw()
    frame = done ? 0 : requestAnimationFrame(tick)
  }
  function move(pointer) {
    Object.assign(target, pointer)
    if (!frame) {
      last = performance.now()
      frame = requestAnimationFrame(tick)
    }
  }
  function reset() {
    cancelAnimationFrame(frame)
    frame = 0
    Object.assign(current, { x: 0, y: .5 })
    Object.assign(target, current)
    draw()
  }
  canvas.addEventListener('webglcontextlost', () => self.postMessage('lost'))
  canvas.addEventListener('webglcontextrestored', () => resize(width))
  resize(width)
  return ({ pointer, width: size, reset: resetPose }) => {
    if (size && size !== width) resize(size)
    if (pointer) move(pointer)
    if (resetPose) reset()
  }
}

let update
self.onmessage = ({ data }) => {
  if (data.canvas) {
    update = mountGlove(data.canvas, data.width)
    if (!update) self.postMessage('unsupported')
  } else {
    update?.(data)
  }
}
