import { setupContours } from './contours.js'
import { initPostHog } from './posthog.js'
import { attachViewer } from './viewer.js'
import { wheelDirection } from './wheel.js'
import HandWorker from './stage.js?worker'

initPostHog()

const $ = selector => document.querySelector(selector)
const slides = [...document.querySelectorAll('.slide')]
const choices = [...document.querySelectorAll('[data-slide]')]
const thumbnails = slides.map(slide => $('.preview img[data-feature="' + slide.id + '"]'))
const screen = $('#display')
const nav = $('.controls nav')
const reduced = matchMedia('(prefers-reduced-motion: reduce)')
const finePointer = matchMedia('(hover: hover) and (pointer: fine)')
const connection = navigator.connection
const conserveData = connection?.saveData || /2g/.test(connection?.effectiveType)
const showingDialog = () => document.querySelector('dialog[open]') !== null
const wrap = index => (index + slides.length) % slides.length
let active = 0

for (const slide of slides) {
  const img = slide.querySelector('.art img')
  if (img.complete && img.naturalWidth) continue
  img.classList.add('developing')
  img.addEventListener('load', () => img.classList.remove('developing'), { once: true })
}

let pillFrame, pillBounds
function placeIndicator(animate = false) {
  cancelAnimationFrame(pillFrame)
  const item = choices[active]
  const x = item.offsetLeft
  const width = item.offsetWidth
  const h = item.offsetHeight
  const corner = parseFloat(getComputedStyle(item).borderTopLeftRadius)
  const start = pillBounds
  nav.style.setProperty('--pill-h', h + 'px')
  nav.style.setProperty('--top', item.offsetTop + 'px')

  function draw(left, right, stretch) {
    pillBounds = { left, right, stretch }
    const w = right - left
    nav.style.setProperty('--pill-x', left + 'px')
    nav.style.setProperty('--pill-w', w + 'px')
    nav.style.setProperty('--density', 1 - .15 * stretch)
    const r = Math.min(corner, h / 2, w / 2)
    const sag = Math.min(h * .105, (w / 2 - r) * .5) * stretch
    const cap = `A${r} ${r} 0 0 1`
    // Keep the same clip layer and cap radius even when the bridge is flat.
    if (sag < .001) {
      nav.style.setProperty('--neck', `path("M0 ${r} ${cap} ${r} 0 H${w-r} ${cap} ${w} ${r} V${h-r} ${cap} ${w-r} ${h} H${r} ${cap} 0 ${h-r} Z")`)
      return
    }
    // The connecting circle is externally tangent to both end caps.
    // Their centre distance D satisfies D² = span² + (D - sag)².
    const span = w / 2 - r
    const distance = (span * span + sag * sag) / (2 * sag)
    const radius = distance - r
    const x = r + r * span / distance
    const y = r * sag / distance
    const bridge = `A${radius} ${radius} 0 0 0`
    nav.style.setProperty('--neck', `path("M0 ${r} ${cap} ${x} ${y} ${bridge} ${w-x} ${y} ${cap} ${w} ${r} V${h-r} ${cap} ${w-x} ${h-y} ${bridge} ${x} ${h-y} ${cap} 0 ${h-r} Z")`)
  }
  if (!animate || !start || reduced.matches) return draw(x, x + width, 0)

  const began = performance.now()
  // The leading edge moves first. Both edges ease to rest without overshooting.
  const rightward = x + width / 2 > (start.left + start.right) / 2
  const travel = Math.abs(x + width / 2 - (start.left + start.right) / 2)
  // A bounded offset keeps both edges moving for the entire duration.
  // With bias < 1, neither progress curve can reverse or finish early.
  const bias = Math.min(.88, 176 / Math.max(1, travel))
  function tick(now) {
    const t = Math.max(0, (now - began) / 360)
    if (t >= 1) return draw(x, x + width, 0)
    const progress = t * t * (3 - 2 * t)
    const offset = bias * progress * (1 - progress)
    const lead = progress + offset
    const tail = progress - offset
    const left = start.left + (x - start.left) * (rightward ? tail : lead)
    const right = start.right + (x + width - start.right) * (rightward ? lead : tail)
    const peak = Math.min(1, travel / 135)
    const stretch = start.stretch * (1 - progress) ** 2 + peak * 4 * progress * (1 - progress) * (1 - start.stretch / 2)
    draw(left, right, stretch)
    pillFrame = requestAnimationFrame(tick)
  }
  pillFrame = requestAnimationFrame(tick)
}
new ResizeObserver(() => placeIndicator()).observe(nav)
placeIndicator()

// Load the small UI preview with its illustration. The full screenshot stays
// inside the template until the user asks to inspect it at a larger scale.
function prepare(index, priority = 'low') {
  index = wrap(index)
  for (const image of [thumbnails[index], slides[index].querySelector('.art img')]) {
    if (priority === 'high' || image.loading === 'lazy') {
      image.fetchPriority = priority
      image.loading = 'eager'
    }
  }
}
function prepareAdjacent() {
  if (conserveData || document.hidden) return
  prepare(active + 1)
  prepare(active - 1)
}
const idle = window.requestIdleCallback || (callback => setTimeout(callback, 150))
window.addEventListener('load', () => idle(prepareAdjacent), { once: true })

// The outgoing slide remains visible only while the next one fades in.
// Keep a handle on both halves so even a rapid reversal starts cleanly.
let stopTransition
function transition(from, to, direction) {
  stopTransition?.()
  from.hidden = true
  from.setAttribute('aria-hidden', 'true')
  to.hidden = false
  to.removeAttribute('aria-hidden')
  if (reduced.matches || !from.animate) return

  from.classList.add('departing')
  const animations = []
  function animate(part, distance, exitTime, delay, duration) {
    const resting = { opacity: 1, translate: '0 0' }
    const leave = from.querySelector(part).animate([
      resting, { opacity: 0, translate: '0 ' + (-distance * direction * .64) + 'px' },
    ], { duration: exitTime, easing: 'ease-out', fill: 'forwards' })
    const enter = to.querySelector(part).animate([
      { opacity: 0, translate: '0 ' + (distance * direction) + 'px' }, resting,
    ], { duration, delay, easing: 'cubic-bezier(.16,.8,.24,1)', fill: 'backwards' })
    animations.push(leave, enter)
    return { leave, enter }
  }
  animate('.copy', 20, 135, 70, 360)
  const art = animate('.art', 34, 210, 32, 480)
  art.leave.onfinish = () => from.classList.remove('departing')
  stopTransition = art.enter.onfinish = () => {
    from.classList.remove('departing')
    for (const animation of animations) {
      animation.onfinish = null
      animation.cancel()
    }
    stopTransition = null
  }
}

function select(index, direction = Math.sign(index - active)) {
  index = wrap(index)
  if (index === active) return
  const previous = active
  const next = slides[index]
  prepare(index, 'high')
  thumbnails[previous].hidden = true
  thumbnails[index].hidden = false
  active = index
  choices[previous].setAttribute('aria-pressed', 'false')
  choices[index].setAttribute('aria-pressed', 'true')
  placeIndicator(true)
  transition(slides[previous], next, direction)
  $('.count b').textContent = String(index + 1).padStart(2, '0')
  idle(prepareAdjacent)
}
const step = direction => select(active + direction, direction)
$('.back').addEventListener('click', () => step(-1))
$('.forward').addEventListener('click', () => step(1))
choices.forEach((button, index) => {
  button.addEventListener('click', () => select(index))
  if (!conserveData) {
    button.addEventListener('pointerenter', () => prepare(index))
    button.addEventListener('focus', () => prepare(index))
  }
})

const wheel = wheelDirection()
window.addEventListener('wheel', event => {
  if (event.ctrlKey || event.metaKey || event.altKey || showingDialog()) return
  if (document.documentElement.scrollHeight > window.innerHeight + 1) return
  const unit = [1, 32, innerHeight][event.deltaMode] || 1
  const delta = unit * (Math.abs(event.deltaY) >= Math.abs(event.deltaX) ? event.deltaY : event.deltaX)
  if (!delta) return
  event.preventDefault()
  const direction = wheel(delta, performance.now())
  if (direction) step(direction)
}, { passive: false })

window.addEventListener('keydown', event => {
  if (showingDialog() || event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return
  switch (event.key) {
    case 'Home': select(0); break
    case 'End': select(slides.length - 1); break
    case 'ArrowRight': case 'ArrowDown': case 'PageDown': step(1); break
    case 'ArrowLeft': case 'ArrowUp': case 'PageUp': step(-1); break
    case ' ':
      if (event.target.closest('button, a')) return
      step(event.shiftKey ? -1 : 1)
      break
    default: return
  }
  event.preventDefault()
  if (choices.includes(event.target)) choices[active].focus({ preventScroll: true })
})

let touch
screen.addEventListener('touchstart', event => {
  touch = event.touches.length === 1 ? event.touches[0] : null
}, { passive: true })
screen.addEventListener('touchcancel', () => { touch = null })
screen.addEventListener('touchend', event => {
  if (!touch || event.touches.length || window.visualViewport?.scale > 1) return
  const dx = touch.clientX - event.changedTouches[0].clientX
  const dy = touch.clientY - event.changedTouches[0].clientY
  touch = null
  const distance = Math.abs(dx) > Math.abs(dy) ? dx : dy
  if (Math.abs(distance) >= 40) {
    if (event.cancelable) event.preventDefault()
    step(Math.sign(distance))
  }
}, { passive: false })

attachViewer(() => slides[active])
const track = setupContours($('#contours path'))
const glove = $('.glove')
const canvas = $('#hand')
let worker, handRequested = false
const rest = { x: 0, y: .5 }
let pointer = rest
const canAnimate = () => !reduced.matches && finePointer.matches && !showingDialog() && !document.hidden
function mountGlove() {
  if (!canAnimate()) { handRequested = false; return }
  if (!canvas.transferControlToOffscreen) return
  // Keep both geometry generation and shader compilation off the UI thread.
  // The static pose is the fallback on browsers without worker WebGL.
  const resolution = () => Math.round(Math.min(800, canvas.clientWidth * Math.max(1.5, devicePixelRatio)))
  const observer = new ResizeObserver(() => worker?.postMessage({ width: resolution() }))
  let renderer
  function stop() {
    observer.disconnect()
    renderer?.terminate()
    worker = null
    glove.classList.remove('ready')
  }
  try {
    renderer = new HandWorker()
    renderer.onerror = stop
    renderer.onmessage = ({ data }) => {
      if (data === 'unsupported') return stop()
      glove.classList.toggle('ready', data === 'ready')
      if (data !== 'ready') return
      worker = renderer
      observer.observe(canvas)
      if (canAnimate()) worker.postMessage({ pointer })
    }
    const surface = canvas.transferControlToOffscreen()
    renderer.postMessage({ canvas: surface, width: resolution() }, [surface])
  } catch { stop() }
}
function moveHand(event) {
  if (!canAnimate() || !event.isPrimary || event.pointerType === 'touch') return
  pointer = { x: 2 * event.clientX / innerWidth - 1, y: event.clientY / innerHeight }
  track(pointer)
  if (worker) {
    worker.postMessage({ pointer })
  } else if (!handRequested && !conserveData && glove.offsetWidth) {
    handRequested = true
    idle(mountGlove)
  }
}
window.addEventListener('pointermove', moveHand, { passive: true })
for (const media of [reduced, finePointer]) {
  media.addEventListener('change', () => {
    if (!canAnimate()) {
      pointer = rest
      track(rest)
      worker?.postMessage({ reset: true })
    }
  })
}
