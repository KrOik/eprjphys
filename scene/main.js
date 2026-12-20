import { setupContours } from './contours.js'
import { attachViewer } from './viewer.js'
import { wheelDirection } from './wheel.js'
import HandWorker from './stage.js?worker'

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

function placeIndicator(animate = false) {
  const item = choices[active]
  nav.classList.toggle('moving', animate)
  nav.style.setProperty('--pill-x', item.offsetLeft + 'px')
  nav.style.setProperty('--pill-w', item.offsetWidth + 'px')
  nav.style.setProperty('--pill-h', item.offsetHeight + 'px')
  nav.style.setProperty('--top', item.offsetTop + 'px')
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
