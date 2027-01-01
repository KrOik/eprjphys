import { test, before, after } from 'node:test'
import assert from 'node:assert/strict'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { existsSync } from 'node:fs'
import { chromium } from 'playwright'
import { preview } from 'vite'
import { wheelDirection } from '../wheel.js'

const features = ['thermal', 'return', 'signal', 'review', 'signoff']
const offline = pathToFileURL(resolve('Display.html')).href
const site = resolve('../docs/guide/.vitepress/dist')
let browser, server, url

before(async () => {
  browser = await chromium.launch()
  server = await preview({
    root: site, appType: 'mpa', build: { outDir: site },
    logLevel: 'silent', preview: { host: '127.0.0.1', port: 0 },
  })
  url = 'http://127.0.0.1:' + server.httpServer.address().port + '/'
})
after(async () => {
  await browser?.close()
  await server?.close()
})

async function openPage(t, location = url, options = {}) {
  const errors = []
  const page = await browser.newPage({ reducedMotion: 'reduce', ...options })
  t.after(async () => {
    await page.close()
    assert.deepEqual(errors, [])
  })
  page.setDefaultTimeout(5000)
  page.on('pageerror', error => errors.push(error.message))
  page.on('response', response => { if (response.status() >= 400) errors.push(response.url()) })
  page.on('request', request => {
    if (request.url().startsWith('http') && (location === offline || !request.url().startsWith(url))) {
      errors.push(request.url())
    }
  })
  await page.goto(location)
  await page.evaluate(() => document.fonts.ready)
  return page
}

async function expectFeature(page, id) {
  await page.locator('#' + id + ':not([hidden])').waitFor({ state: 'attached' })
  assert.equal(await page.locator('.slide:not([hidden])').count(), 1)
  assert.equal(await page.locator('nav [aria-pressed="true"]').getAttribute('data-slide'), id)
  const thumbnail = page.locator('.preview img:visible')
  assert.equal(await thumbnail.count(), 1)
  assert.equal(await thumbnail.getAttribute('data-feature'), id)
  assert.equal(await page.locator('.count b').innerText(), '0' + (features.indexOf(id) + 1))
  assert.equal(await page.evaluate(() => scrollX + scrollY), 0)
}

test('trackpad noise, gradual gestures, momentum and reversals', () => {
  const wheel = wheelDirection()
  assert.equal(wheel(3, 0), 0)
  assert.equal(wheel(12, 10), 0)
  assert.equal(wheel(14, 23), 1)
  for (let time = 30; time < 590; time += 14) assert.equal(wheel(5, time), 0)
  assert.equal(wheel(-90, 600), -1)
  assert.equal(wheel(-120, 800), -1)
  assert.equal(wheel(-120, 825), 0)
})

test('one landing page, first paint includes a thumbnail without guide code, screenshots, video or WebGL', async t => {
  for (const file of ['index.html', 'guide/index.html', 'getting-started/quickstart.html', 'licenses.txt', 'favicon.ico', 'icon-32.png', 'icon-64.png', 'apple-touch-icon.png', 'logo-nav.png', 'logo.png']) {
    assert.ok(existsSync(resolve(site, file)), file)
  }
  const page = await openPage(t)
  await expectFeature(page, 'thermal')
  const metrics = await page.evaluate(() => {
    const nav = performance.getEntriesByType('navigation')[0]
    const resources = performance.getEntriesByType('resource')
    const screenshots = [...document.querySelectorAll('.slide template')].map(el => el.content.querySelector('img').src)
    const thumbnails = [...document.querySelectorAll('.preview img')].map(img => img.src)
    const first = resources.filter(r => r.startTime < nav.loadEventEnd)
    return {
      bytes: nav.encodedBodySize + first.reduce((total, r) => total + r.encodedBodySize, 0),
      unwanted: resources.filter(r => screenshots.includes(r.name) || /stage-|\.mp4|\/assets\/(?!home\/)/.test(r.name)).map(r => r.name),
      previewFiles: first.filter(r => thumbnails.includes(r.name)).map(r => thumbnails.indexOf(r.name)),
      firstArt: document.querySelector('#thermal img').naturalWidth,
      brandLogo: document.querySelector('.brand img')?.naturalWidth,
      iconHref: document.querySelector('link[rel="icon"]')?.getAttribute('href'),
    }
  })
  assert.ok(metrics.firstArt > 1000)
  assert.equal(metrics.brandLogo, 96)
  assert.match(metrics.iconHref, /\.png$/)
  assert.deepEqual(metrics.previewFiles, [0])
  assert.deepEqual(metrics.unwanted, [])
  assert.ok(metrics.bytes < 230 * 1024, 'First load bytes: ' + metrics.bytes)
})

async function followGuide(page) {
  await page.getByRole('link', { name: '快速上手' }).click()
  await page.waitForURL(/\/getting-started\/quickstart\.html$/)
  assert.match(await page.locator('.vp-doc h1').innerText(), /首次物理预检/)
  const images = await page.locator('.vp-doc img').evaluateAll(async images => {
    await Promise.all(images.map(image => { image.loading = 'eager'; return image.decode() }))
    return images.length
  })
  assert.ok(images > 0)
}

test('quickstart is one click away and both guide navigation and logo return to the promotion', async t => {
  const page = await openPage(t)
  await followGuide(page)
  await page.locator('header a').filter({ hasText: /^首页$/ }).first().click()
  await expectFeature(page, 'thermal')
  assert.equal(page.url(), url)
  await page.goto(url + 'guide/')
  await page.locator('.VPHero').waitFor()
  const guideLogos = await page.evaluate(async () => {
    const navLogo = document.querySelector('.VPNavBarTitle .logo')
    const heroLogo = document.querySelector('.VPHero .VPImage')
    await Promise.all([navLogo.decode(), heroLogo.decode()])
    return { nav: navLogo.naturalWidth, hero: heroLogo.naturalWidth }
  })
  assert.deepEqual(guideLogos, { nav: 96, hero: 256 })
  await page.locator('.VPNavBarTitle a').click()
  await expectFeature(page, 'thermal')
  assert.equal(page.url(), url)
})

for (const width of [390, 946]) {
  test(`guide sidebar and back-to-top work at ${width}px`, async t => {
    const page = await openPage(t, url + 'getting-started/install-and-menu.html', {
      viewport: { width, height: 889 },
    })
    const bar = page.locator('.VPLocalNav')
    const top = bar.getByRole('button', { name: '回到顶部' })
    await top.waitFor()
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    await page.evaluate(() => window.scrollTo(0, 1300))
    await page.waitForFunction(() => scrollY > 500)
    await bar.getByRole('button', { name: '目录', exact: true }).click()
    const drawer = page.locator('.VPSidebar.open')
    await drawer.waitFor()
    await page.keyboard.press('Escape')
    await drawer.waitFor({ state: 'detached' })
    await top.click()
    await page.waitForFunction(() => scrollY === 0)
    await bar.getByRole('button', { name: '页面导航' }).click()
    await bar.locator('.outline-link').first().waitFor()
  })
}

test('the local preview opens the real guide and its screenshots without a network', async t => {
  const page = await openPage(t, offline)
  await page.context().setOffline(true)
  await followGuide(page)
  await page.getByRole('link', { name: '教程总览', exact: true }).click()
  await page.waitForURL(/\/guide\/index\.html$/)
  await page.getByRole('link', { name: '1.1 软件简介' }).waitFor()
  await page.locator('header a').filter({ hasText: '首页' }).click()
  await expectFeature(page, 'thermal')
})

test('the visible software screenshot follows all five slides without opening a dialog', async t => {
  const page = await openPage(t)
  for (const [index, id] of features.entries()) {
    if (index) await page.keyboard.press('ArrowRight')
    await expectFeature(page, id)
    const thumbnail = page.locator('.preview img:visible')
    assert.equal(await thumbnail.evaluate(async img => {
      await img.decode()
      return img.naturalWidth
    }), 396)
    assert.ok((await thumbnail.getAttribute('alt')).includes(await page.locator('#' + id + '-name').innerText()))
    assert.equal(await page.locator('dialog[open]').count(), 0)
  }
  const fullSizeLoaded = await page.evaluate(() => {
    const files = performance.getEntriesByType('resource').map(entry => entry.name)
    return [...document.querySelectorAll('.slide template')].some(t => files.includes(t.content.querySelector('img').src))
  })
  assert.equal(fullSizeLoaded, false)
})

test('wheel, controls and keyboard wrap around the same five slides', async t => {
  const page = await openPage(t, url, { reducedMotion: 'no-preference' })
  await page.mouse.wheel(0, 120)
  await expectFeature(page, 'return')
  await page.mouse.wheel(0, -120)
  await expectFeature(page, 'thermal')
  await page.locator('.back').click()
  await expectFeature(page, 'signoff')
  await page.locator('.forward').click()
  await expectFeature(page, 'thermal')
  await page.keyboard.press('ArrowLeft')
  await expectFeature(page, 'signoff')
  await page.keyboard.press('Home')
  await page.keyboard.press('PageDown')
  await expectFeature(page, 'return')
  await page.keyboard.press('End')
  await expectFeature(page, 'signoff')
  assert.equal(page.url(), url)
  // Interrupt a running transition, then come back to the first feature.
  await page.keyboard.press('ArrowRight')
  await expectFeature(page, 'thermal')
  await page.waitForFunction(() => !document.querySelector('.departing') &&
    !document.querySelector('.slides').getAnimations({ subtree: true }).length)
  const visible = await page.locator('.slide :is(.copy,.art)').evaluateAll(parts =>
    parts.filter(part => part.offsetHeight && getComputedStyle(part).opacity === '1')
      .map(part => part.closest('.slide').id))
  assert.deepEqual(visible, ['thermal', 'thermal'])
})

test('each screenshot has a subsection and icon-only zoom controls, including offline', async t => {
  const page = await openPage(t, offline)
  await page.context().setOffline(true)
  assert.equal(await page.locator('nav button').count(), 5)
  for (const id of features) {
    await page.locator('[data-slide="' + id + '"]').click()
    await expectFeature(page, id)
    await page.locator('.preview').click()
    await page.locator('#viewer[open] .photo img').evaluate(img => img.decode())
    assert.equal(await page.locator('#viewer-title').innerText(), await page.locator('#' + id + '-name').innerText())
    assert.equal(await page.locator('#viewer header small').count(), 0)
    const heading = await page.locator('#viewer section.caption > h3').innerText()
    assert.ok(heading.length > 1)
    assert.equal(await page.getByRole('region', { name: heading, exact: true }).count(), 1)
    assert.ok((await page.locator('#viewer section.caption > p').innerText()).length > heading.length)
    if (id === 'signal') assert.equal(heading, 'USB 差分对')
    const zoom = page.locator('.zoom')
    assert.equal((await zoom.textContent()).trim(), '')
    assert.equal(await zoom.getAttribute('title'), null)
    assert.equal(await zoom.getAttribute('aria-label'), '放大截图')
    assert.equal(await zoom.locator('.plus').evaluate(line => getComputedStyle(line).display !== 'none'), true)
    await page.locator('.zoom').click()
    assert.equal(await zoom.getAttribute('aria-label'), '缩小截图')
    assert.equal(await zoom.locator('.plus').evaluate(line => getComputedStyle(line).display), 'none')
    assert.equal(await zoom.getAttribute('aria-pressed'), 'true')
    assert.equal(await page.locator('.photo').getAttribute('data-zoomed'), 'true')
    await page.keyboard.press('ArrowRight')
    await page.mouse.wheel(0, 120)
    await expectFeature(page, id)
    await zoom.click()
    assert.equal(await zoom.getAttribute('aria-pressed'), 'false')
    assert.equal(await page.locator('.photo').getAttribute('data-zoomed'), 'false')
    await page.keyboard.press('Escape')
    assert.equal(await page.locator('dialog[open]').count(), 0)
    assert.equal(await page.locator('.preview:focus').count(), 1)
  }
  assert.equal(await page.locator('dialog#guide').count(), 0)
  assert.match(await page.locator('a.guide-link').getAttribute('href'), /getting-started\/quickstart\.html$/)
  assert.equal(page.url(), offline)
})

test('all layouts stay inside the viewport, including short phones and ultrawide screens', async t => {
  const page = await openPage(t)
  for (const [width, height] of [
    [320,480], [320,568], [375,667], [390,844], [414,896], [480,770], [575,530], [568,320], [844,390],
    [768,1024], [1024,768], [1366,768], [1440,900], [1920,1080], [3440,1440],
  ]) {
    await page.setViewportSize({ width, height })
    const outOfBounds = await page.evaluate(() => {
      const problems = []
      const rect = element => element.getBoundingClientRect()
      const root = document.documentElement
      if (root.scrollHeight > innerHeight || root.scrollWidth > innerWidth) problems.push('document scroll')
      const screen = rect(document.querySelector('.screen'))
      for (const button of document.querySelectorAll('nav button')) {
        button.click()
        const article = document.querySelector('.slide:not([hidden])')
        const caption = rect(article.querySelector('figcaption'))
        const text = rect(article.querySelector('.copy'))
        if (caption.left < text.right && caption.top < text.bottom) problems.push(article.id + ' overlap')
        const thumb = rect(document.querySelector('.preview img:not([hidden])'))
        const controls = rect(document.querySelector('.transport'))
        if (thumb.left > screen.left + screen.width * .1 || thumb.bottom < screen.bottom - screen.height * .1 ||
            thumb.width < 76 || thumb.height < 48 || thumb.right > controls.left - 4 || thumb.top < text.bottom + 3) {
          problems.push(article.id + ' thumbnail misplaced')
        }
        for (const node of document.querySelectorAll('.preview,.transport,.slide:not([hidden]) :is(.copy,figcaption)')) {
          const box = rect(node)
          if (box.left < screen.left - 1 || box.top < screen.top - 1 ||
              box.right > screen.right + 1 || box.bottom > screen.bottom + 1) {
            problems.push(article.id + ' ' + node.className)
          }
        }
      }
      for (const node of document.querySelectorAll('button, a')) {
        if (!node.offsetWidth) continue
        const box = rect(node)
        if (box.left < 0 || box.top < 0 || box.bottom > innerHeight || box.right > innerWidth) problems.push(node.innerText)
      }
      if (innerWidth <= 320) {
        const download = document.querySelector('.masthead .download')
        const downloadBox = rect(download)
        if (!download.offsetWidth || downloadBox.left < 0 || downloadBox.right > innerWidth) {
          problems.push('masthead download clipped')
        }
        for (const control of document.querySelectorAll('.masthead .links > a, .masthead .links > button')) {
          if (!control.offsetWidth) continue
          const box = rect(control)
          if (box.width < 24 || box.height < 24) {
            problems.push('masthead target < 24px: ' + control.innerText)
          }
        }
      }
      if (innerWidth >= 1280) {
        const brandBox = rect(document.querySelector('.masthead .brand'))
        const linksBox = rect(document.querySelector('.masthead .links'))
        if (Math.abs((brandBox.top + brandBox.height / 2) - (linksBox.top + linksBox.height / 2)) > 8) {
          problems.push('desktop masthead wrapped')
        }
      }
      return problems
    })
    assert.deepEqual(outOfBounds, [], width + 'x' + height + ' ' + outOfBounds.join(', '))
  }
})

test('horizontal and vertical touch swipes switch features without page movement', async t => {
  const page = await openPage(t, url, { isMobile: true, hasTouch: true, viewport: { width: 390, height: 844 } })
  const cdp = await page.context().newCDPSession(page)
  async function swipe(x, y, dx, dy) {
    const start = { x, y }
    const end = { x: x + dx, y: y + dy }
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [start] })
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [end] })
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
  }
  await swipe(290, 430, -180, 0)
  await expectFeature(page, 'return')
  await swipe(195, 320, 0, 180)
  await expectFeature(page, 'thermal')
})

test('both pill edges keep moving through the final third with stable corners', async t => {
  for (const viewport of [{ width: 1280, height: 800 }, { width: 390, height: 844 }]) {
    const page = await openPage(t, offline, { viewport, reducedMotion: 'no-preference' })
    await page.clock.install()
    await page.clock.pauseAt(new Date(Date.now() + 1500))
    const nav = page.locator('.controls nav')
    const read = () => nav.evaluate(el => {
      const left = parseFloat(el.style.getPropertyValue('--pill-x'))
      const right = left + parseFloat(el.style.getPropertyValue('--pill-w'))
      const path = getComputedStyle(el, '::before').clipPath
      return { left, right, radius: path.match(/M\s*0\s+([\d.]+)/)?.[1] }
    })
    const initial = await read()
    assert.ok(initial.radius)
    await nav.locator('button').nth(1).evaluate(button => button.click())
    await page.clock.runFor(240)
    let previous = await read()
    for (let i = 0; i < 6; i++) {
      await page.clock.runFor(16)
      const current = await read()
      assert.ok(current.left > previous.left && current.right > previous.right)
      assert.equal(current.radius, initial.radius)
      previous = current
    }
    await page.clock.runFor(80)
    const settled = await read()
    assert.equal(settled.radius, initial.radius)
    await page.clock.runFor(200)
    assert.deepEqual(await read(), settled)
  }
})

test('landing showcase preserves main landmark, dialog image alt text, focus contrast, and vertical reflow', async t => {
  const page = await openPage(t)

  assert.equal(await page.locator('main#display').getAttribute('aria-roledescription'), null)
  assert.equal(await page.locator('.screen').getAttribute('role'), 'region')
  assert.equal(await page.locator('.screen').getAttribute('aria-roledescription'), '轮播图')

  await page.locator('.preview').click()
  await page.locator('#viewer[open] .photo img').evaluate(img => img.decode())
  assert.equal(await page.locator('#viewer .photo').evaluate(el => el.tagName), 'FIGURE')
  assert.equal(await page.locator('#viewer .photo').getAttribute('aria-label'), null)
  assert.ok((await page.locator('#viewer .photo img').getAttribute('alt')).includes('35.8 °C'))
  await page.locator('#viewer .photo').click()
  assert.equal(await page.locator('#viewer .photo').getAttribute('data-zoomed'), 'true')
  assert.equal(await page.locator('#viewer .zoom').getAttribute('aria-pressed'), 'true')
  await page.keyboard.press('Escape')

  await page.locator('.forward').focus()
  await page.keyboard.press('Tab')
  const pressedFocus = await page.locator('nav button:focus').evaluate(el => ({
    blend: getComputedStyle(el).mixBlendMode,
    color: getComputedStyle(el).color,
  }))
  assert.equal(pressedFocus.blend, 'normal')
  assert.equal(pressedFocus.color, 'rgb(255, 255, 255)')
  await page.keyboard.press('Tab')
  const unpressedFocus = await page.locator('nav button:focus').evaluate(el => ({
    blend: getComputedStyle(el).mixBlendMode,
    color: getComputedStyle(el).color,
  }))
  assert.equal(unpressedFocus.blend, 'normal')
  assert.equal(unpressedFocus.color, 'rgb(35, 35, 32)')

  assert.notEqual(await page.locator('#thermal .copy h2').evaluate(el => getComputedStyle(el).whiteSpace), 'nowrap')
  assert.equal(await page.locator('.screen').evaluate(el => getComputedStyle(el).containerType), 'inline-size')
  await page.setViewportSize({ width: 320, height: 256 })
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
  assert.ok(await page.evaluate(() => document.documentElement.scrollHeight > window.innerHeight + 1))
  const reflow320 = await page.evaluate(() => {
    const download = document.querySelector('.masthead .download')
    const box = download.getBoundingClientRect()
    return {
      mastheadWrap: getComputedStyle(document.querySelector('.masthead')).flexWrap,
      linksWrap: getComputedStyle(document.querySelector('.masthead .links')).flexWrap,
      studioOverflow: getComputedStyle(document.querySelector('.studio')).overflow,
      downloadLeft: box.left,
      downloadRight: box.right,
      downloadWidth: box.width,
      downloadHeight: box.height,
    }
  })
  assert.equal(reflow320.mastheadWrap, 'wrap')
  assert.equal(reflow320.linksWrap, 'wrap')
  assert.equal(reflow320.studioOverflow, 'hidden')
  assert.ok(reflow320.downloadLeft >= 0 && reflow320.downloadRight <= 320)
  assert.ok(reflow320.downloadWidth >= 24 && reflow320.downloadHeight >= 24)
  await page.mouse.wheel(0, 120)
  await page.waitForFunction(() => window.scrollY > 0)
  assert.equal(await page.locator('.slide:not([hidden])').getAttribute('id'), 'thermal')
})

test('interactive PCB demo modal supports keyboard navigation, ARIA status, 24px targets, and 320px reflow', async t => {
  const page = await openPage(t, url, { viewport: { width: 1280, height: 800 } })

  await page.locator('#btnInteractiveDemo').click()
  await page.locator('#demoViewer[open]').waitFor()
  await page.locator('#demoRailTabs .demo-seg-btn').first().waitFor()
  await page.waitForFunction(() => {
    const el = document.querySelector('#demoCoordReadout')
    return el && el.textContent && !el.textContent.includes('正在加载')
  })

  const canvas = page.locator('#demoPcbCanvas')
  const readout = page.locator('#demoCoordReadout')

  // SC 4.1.2 & SC 4.1.3: Canvas semantics and live status region
  assert.equal(await canvas.getAttribute('tabindex'), '0')
  assert.equal(await canvas.getAttribute('role'), 'img')
  const ariaLabel = await canvas.getAttribute('aria-label')
  assert.ok(ariaLabel && ariaLabel.includes('方向键') && ariaLabel.includes('0'), 'Unexpected canvas aria-label: ' + ariaLabel)
  assert.equal(await readout.getAttribute('role'), 'status')
  assert.equal(await readout.getAttribute('aria-live'), 'polite')

  // SC 2.4.7: Keyboard focus moves to canvas with inset focus-visible ring
  await page.locator('#demoFitBtn').focus()
  await page.keyboard.press('Tab')
  assert.equal(await canvas.evaluate(el => document.activeElement === el), true)
  const focusRing = await canvas.evaluate(el => {
    const cs = getComputedStyle(el)
    return {
      matchesFocusVisible: el.matches(':focus-visible'),
      outlineStyle: cs.outlineStyle,
      outlineColor: cs.outlineColor,
      outlineOffset: cs.outlineOffset,
    }
  })
  assert.equal(focusRing.matchesFocusVisible, true)
  assert.equal(focusRing.outlineStyle, 'solid')
  assert.equal(focusRing.outlineColor, 'rgb(37, 110, 172)')
  assert.equal(focusRing.outlineOffset, '-3px')

  // SC 2.1.1: Keyboard pan, zoom, reset, and center scalar readout
  const snapshotCanvas = () => canvas.evaluate(el => el.toDataURL())
  await page.keyboard.press('0')
  const fittedReadout = await readout.textContent()
  const fittedFrame = await snapshotCanvas()
  assert.match(fittedReadout, /^X:\s*-?\d+\.\d+\s*mm\s+Y:\s*-?\d+\.\d+\s*mm/)

  await page.keyboard.press('ArrowRight')
  const afterRightReadout = await readout.textContent()
  const afterRightFrame = await snapshotCanvas()
  assert.notEqual(afterRightReadout, fittedReadout)
  assert.notEqual(afterRightFrame, fittedFrame)

  await page.keyboard.press('ArrowDown')
  const afterDownReadout = await readout.textContent()
  assert.notEqual(afterDownReadout, afterRightReadout)

  await page.keyboard.press('ArrowLeft')
  await page.keyboard.press('ArrowUp')
  assert.equal(await readout.textContent(), fittedReadout)

  await page.keyboard.press('+')
  const afterZoomInFrame = await snapshotCanvas()
  assert.notEqual(afterZoomInFrame, fittedFrame)

  await page.keyboard.press('=')
  const afterZoomInAgainFrame = await snapshotCanvas()
  assert.notEqual(afterZoomInAgainFrame, afterZoomInFrame)

  await page.keyboard.press('-')
  const afterZoomOutFrame = await snapshotCanvas()
  assert.notEqual(afterZoomOutFrame, afterZoomInAgainFrame)

  await page.keyboard.press('ArrowRight')
  assert.notEqual(await readout.textContent(), fittedReadout)
  const beforeResetFrame = await snapshotCanvas()

  await page.keyboard.press('0')
  assert.equal(await readout.textContent(), fittedReadout)
  const afterResetFrame = await snapshotCanvas()
  assert.notEqual(afterResetFrame, beforeResetFrame)

  // Modifier keys should not be hijacked by canvas zoom/pan
  await page.keyboard.press('Control+=')
  assert.equal(await snapshotCanvas(), afterResetFrame)

  // SC 2.5.8: Minimum 24x24 CSS px target size on segmented buttons
  const desktopSegSizes = await page.locator('#demoViewer .demo-seg-btn').evaluateAll(buttons =>
    buttons.filter(b => b.offsetWidth > 0 && b.offsetHeight > 0).map(b => {
      const r = b.getBoundingClientRect()
      return { text: b.textContent.trim(), width: r.width, height: r.height }
    })
  )
  assert.ok(desktopSegSizes.length >= 4)
  for (const btn of desktopSegSizes) {
    assert.ok(btn.height >= 24, `${btn.text} height ${btn.height} < 24`)
    assert.ok(btn.width >= 24, `${btn.text} width ${btn.width} < 24`)
  }

  // SC 1.4.10: Narrow 320px viewport reflow without clipping inside overflow: hidden dialog
  await page.setViewportSize({ width: 320, height: 640 })
  const narrowLayout = await page.evaluate(() => {
    const dialog = document.querySelector('#demoViewer')
    const head = dialog.querySelector('.demo-head')
    const inspector = dialog.querySelector('.demo-inspector')
    const dialogRect = dialog.getBoundingClientRect()
    const clipped = []
    for (const el of dialog.querySelectorAll('.demo-head button, .demo-head a, .demo-toolbar button')) {
      if (!el.offsetWidth || !el.offsetHeight) continue
      const r = el.getBoundingClientRect()
      if (r.left < dialogRect.left - 1 || r.right > dialogRect.right + 1) {
        clipped.push({ text: el.textContent.trim() || el.getAttribute('aria-label'), left: r.left, right: r.right, dialogLeft: dialogRect.left, dialogRight: dialogRect.right })
      }
    }
    const segSizes = [...dialog.querySelectorAll('.demo-seg-btn')]
      .filter(b => b.offsetWidth > 0 && b.offsetHeight > 0)
      .map(b => {
        const r = b.getBoundingClientRect()
        return { text: b.textContent.trim(), width: r.width, height: r.height }
      })
    return {
      headFlexWrap: getComputedStyle(head).flexWrap,
      inspectorMinWidth: getComputedStyle(inspector).minWidth,
      dialogOverflowX: dialog.scrollWidth > dialog.clientWidth + 1,
      clipped,
      segSizes,
    }
  })
  assert.equal(narrowLayout.headFlexWrap, 'wrap')
  assert.equal(narrowLayout.inspectorMinWidth, '0px')
  assert.equal(narrowLayout.dialogOverflowX, false)
  assert.deepEqual(narrowLayout.clipped, [])
  for (const btn of narrowLayout.segSizes) {
    assert.ok(btn.height >= 24, `320px ${btn.text} height ${btn.height} < 24`)
    assert.ok(btn.width >= 24, `320px ${btn.text} width ${btn.width} < 24`)
  }

  // Escape still closes the native dialog normally
  await page.keyboard.press('Escape')
  assert.equal(await page.locator('#demoViewer[open]').count(), 0)
})
