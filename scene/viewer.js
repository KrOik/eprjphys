// The native dialog keeps focus and scrolling on the one page. Screenshot markup
// is copied from the current feature only after the preview is requested.
export function attachViewer(currentSlide) {
  const viewer = document.querySelector('#viewer')
  const photo = viewer.querySelector('.photo')
  const control = viewer.querySelector('.zoom')
  let zoom = 1
  let focus
  let offset = { x: 0, y: 0 }
  let drag, moved

  function position(x, y) {
    const image = photo.querySelector('img')
    if (!image) return
    const clamp = (value, limit) => Math.max(-limit, Math.min(value, limit))
    const boundX = Math.max(0, (image.clientWidth * zoom - photo.clientWidth) / 2)
    const boundY = Math.max(0, (image.clientHeight * zoom - photo.clientHeight) / 2)
    offset = { x: clamp(x, boundX), y: clamp(y, boundY) }
    image.style.transform = 'translate(' + offset.x + 'px,' + offset.y + 'px) scale(' + zoom + ')'
  }
  function magnify(scale, event) {
    zoom = scale
    control.setAttribute('aria-label', zoom > 1 ? '缩小截图' : '放大截图')
    control.setAttribute('aria-pressed', String(zoom > 1))
    photo.dataset.zoomed = String(zoom > 1)
    const bounds = photo.getBoundingClientRect()
    const image = photo.querySelector('img')
    if (!image) return
    const x = event?.detail ? bounds.left + bounds.width / 2 - event.clientX : (.5 - focus[0]) * image.clientWidth
    const y = event?.detail ? bounds.top + bounds.height / 2 - event.clientY : (.5 - focus[1]) * image.clientHeight
    position(x * zoom, y * zoom)
  }
  function toggleZoom(event) {
    const image = photo.querySelector('img')
    if (!image || !image.naturalWidth) return
    const ratio = image.naturalWidth / Math.max(1, image.clientWidth)
    magnify(zoom > 1 ? 1 : Math.max(2, Math.min(4, ratio)), event)
  }
  control.addEventListener('click', () => toggleZoom())
  photo.addEventListener('click', event => {
    if (moved && event.detail) return
    toggleZoom(event)
  })
  photo.addEventListener('pointerdown', event => {
    moved = false
    if (zoom <= 1 || !event.isPrimary) return
    photo.setPointerCapture(event.pointerId)
    drag = { x: event.clientX - offset.x, y: event.clientY - offset.y }
  })
  photo.addEventListener('pointermove', event => {
    if (!drag || !event.isPrimary) return
    const x = event.clientX - drag.x
    const y = event.clientY - drag.y
    moved ||= Math.hypot(x - offset.x, y - offset.y) > 4
    if (moved) position(x, y)
  })
  photo.addEventListener('lostpointercapture', () => { drag = null })
  viewer.addEventListener('keydown', event => {
    if (zoom <= 1) return
    const changes = { ArrowLeft: [60, 0], ArrowRight: [-60, 0], ArrowUp: [0, 60], ArrowDown: [0, -60] }
    const delta = changes[event.key]
    if (delta) {
      event.preventDefault()
      position(offset.x + delta[0], offset.y + delta[1])
    }
  })
  window.addEventListener('resize', () => { if (viewer.open) magnify(1) })

  document.querySelector('.preview').addEventListener('click', () => {
    const slide = currentSlide()
    const template = slide.querySelector('template')
    focus = template.dataset.focus.split(' ').map(Number)
    const fragment = template.content.cloneNode(true)
    const image = fragment.querySelector('img')
    image.draggable = false
    viewer.style.setProperty('--ratio', image.width / image.height)
    photo.setAttribute('aria-busy', 'true')
    control.disabled = true
    image.addEventListener('load', () => {
      if (!photo.contains(image)) return
      photo.removeAttribute('aria-busy')
      control.disabled = false
    }, { once: true })
    image.addEventListener('error', () => {
      if (!photo.contains(image)) return
      photo.removeAttribute('aria-busy')
      photo.replaceChildren('截图暂时无法加载')
    }, { once: true })
    viewer.querySelector('h2').textContent = slide.querySelector('.eyebrow span').textContent
    fragment.querySelector('h3').id = 'viewer-topic'
    viewer.querySelector('.caption').replaceChildren(...fragment.querySelectorAll('h3, p'))
    photo.replaceChildren(image)
    viewer.showModal()
    magnify(1)
  })
  viewer.querySelector('.close').addEventListener('click', () => viewer.close())
  viewer.addEventListener('click', event => {
    if (event.target !== viewer) return
    const rect = viewer.getBoundingClientRect()
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) viewer.close()
  })

  const demoDialog = document.querySelector('#demoViewer')
  const demoTriggers = document.querySelectorAll('#btnInteractiveDemo, [data-open-demo-viewer]')
  if (demoDialog && demoTriggers.length) {
    demoDialog.querySelector('.demo-close')?.addEventListener('click', () => demoDialog.close())
    demoDialog.addEventListener('click', event => {
      if (event.target !== demoDialog) return
      const rect = demoDialog.getBoundingClientRect()
      if (event.clientX < rect.left || event.clientX > rect.right ||
          event.clientY < rect.top || event.clientY > rect.bottom) demoDialog.close()
    })
    for (const trigger of demoTriggers) {
      trigger.addEventListener('click', async () => {
        try {
          const mod = await import('./demo_viewer.js')
          await mod.openInteractiveDemo(demoDialog)
        } catch (err) {
          const readout = demoDialog.querySelector('#demoCoordReadout')
          if (readout) readout.textContent = '交互式演示加载失败：' + (err?.message || err)
        }
      })
    }
  }
}
