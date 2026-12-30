// Interactive offline PCB demo viewer backed by PcbCanvasEngine and the
// precomputed Apache-2.0 reference board snapshot (zero local install required).

const SNAPSHOT_URL = new URL('../src/eprjphys/demo/demo_snapshot.json', import.meta.url)
const ENGINE_URLS = [
  new URL('../jlc-extension/iframe/src/js/core_utils.js', import.meta.url),
  new URL('../jlc-extension/iframe/src/js/pcb_canvas_palette.js', import.meta.url),
  new URL('../jlc-extension/iframe/src/js/pcb_canvas_field.js', import.meta.url),
  new URL('../jlc-extension/iframe/src/js/pcb_canvas_render.js', import.meta.url),
  new URL('../jlc-extension/iframe/src/js/pcb_canvas_engine.js', import.meta.url),
]

let cachedResources = null

async function loadResources() {
  if (cachedResources) return cachedResources
  const [snapshotResp, ...scriptResps] = await Promise.all([
    fetch(SNAPSHOT_URL),
    ...ENGINE_URLS.map(url => fetch(url)),
  ])
  if (!snapshotResp.ok) throw new Error('无法加载离线示例快照 (' + snapshotResp.status + ')')
  const scripts = await Promise.all(scriptResps.map(async (resp, idx) => {
    if (!resp.ok) throw new Error('无法加载渲染引擎模块 #' + (idx + 1))
    return resp.text()
  }))
  const snapshot = await snapshotResp.json()
  const factory = new Function(
    scripts.join('\n;\n') +
    '\nreturn { PcbCanvasPalette, PcbCanvasField, PcbCanvasRender, PcbCanvasEngine };'
  )
  const modules = factory()
  cachedResources = { snapshot, ...modules }
  return cachedResources
}

function finiteNum(v) {
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}

function fmt(v, digits = 1) {
  const n = finiteNum(v)
  return n == null ? '—' : n.toFixed(digits)
}

function extractFieldStats(hm, fieldKey) {
  const raw = hm && Array.isArray(hm[fieldKey]) ? hm[fieldKey] : null
  if (!raw || !raw.length) return null
  const arr = new Float32Array(raw.length)
  let vmin = Infinity
  let vmax = -Infinity
  for (let i = 0; i < raw.length; i += 1) {
    const val = raw[i]
    if (val === null || val === undefined || !Number.isFinite(Number(val))) {
      arr[i] = NaN
      continue
    }
    const n = Number(val)
    arr[i] = n
    if (n < vmin) vmin = n
    if (n > vmax) vmax = n
  }
  if (!Number.isFinite(vmin) || !Number.isFinite(vmax)) return null
  if (vmax <= vmin) vmax = vmin + 0.1
  return { arr, vmin, vmax }
}

function formatLayerLabel(name) {
  const low = String(name || '').toLowerCase()
  if (low.includes('top')) return '顶层 TopLayer'
  if (low.includes('bottom') || low.includes('bot')) return '底层 BottomLayer'
  return String(name || '铜层')
}

function railDisplayLabel(net) {
  if (net === '3V3') return '+3V3'
  if (net === '+5V') return '5V'
  return String(net || '')
}

let activeController = null

export async function openInteractiveDemo(dialog) {
  if (!dialog) return
  if (!dialog.open) dialog.showModal()

  if (activeController) {
    activeController.render()
    return activeController
  }

  const statusEl = dialog.querySelector('#demoCoordReadout')
  if (statusEl) statusEl.textContent = '正在加载预计算参考示例板快照…'

  const { snapshot, PcbCanvasEngine } = await loadResources()
  const canvas = dialog.querySelector('#demoPcbCanvas')
  const railBar = dialog.querySelector('#demoRailTabs')
  const layerBar = dialog.querySelector('#demoLayerTabs')
  const modeBar = dialog.querySelector('#demoModeTabs')
  const fitBtn = dialog.querySelector('#demoFitBtn')
  const boardTitleEl = dialog.querySelector('#demoBoardTitle')
  const legendMinEl = dialog.querySelector('#demoLegendMin')
  const legendMaxEl = dialog.querySelector('#demoLegendMax')
  const metricTempEl = dialog.querySelector('#demoMetricTemp')
  const metricDropEl = dialog.querySelector('#demoMetricDrop')
  const metricRiseEl = dialog.querySelector('#demoMetricRise')
  const condEl = dialog.querySelector('#demoLockedCond')
  const hotspotListEl = dialog.querySelector('#demoHotspotList')

  const engine = PcbCanvasEngine.create()
  const scene = snapshot.scene
  const analyses = snapshot.analyses || {}
  const rails = Array.isArray(snapshot.rails) && snapshot.rails.length
    ? snapshot.rails
    : Object.keys(analyses)

  const layerNames = Array.isArray(scene.layers)
    ? scene.layers.map(l => (typeof l === 'string' ? l : l.name)).filter(Boolean)
    : ['Top Layer', 'Bottom Layer']

  let activeRail = snapshot.default_rail && analyses[snapshot.default_rail]
    ? snapshot.default_rail
    : rails[0]
  let activeLayer = layerNames[0] || 'Top Layer'
  let activeMode = 'temp_c' // 'temp_c' | 'drop_mv'
  let activeHotspotIndex = -1
  let currentPlot = null
  let lastPointerReadoutAt = 0
  let pointerReadoutTimer = null

  function clearPendingPointerReadout() {
    if (pointerReadoutTimer != null) {
      clearTimeout(pointerReadoutTimer)
      pointerReadoutTimer = null
    }
  }

  if (boardTitleEl) {
    const filename = snapshot.inspect?.filename || 'eprjphys_reference_2layer.epro2'
    boardTitleEl.textContent = filename + ' · ' + layerNames.length + '层'
  }

  engine.setScene(scene, { fit: true })

  function currentAnalysis() {
    return analyses[activeRail] || null
  }

  function findHeatmap(analysis, layer) {
    const list = Array.isArray(analysis?.heatmaps) ? analysis.heatmaps : []
    return list.find(h => h.layer === layer) || list[0] || null
  }

  function computeSummaryMetrics(analysis) {
    const s = analysis?.summary || {}
    const amb = finiteNum(s.ambient_temp_c) ?? 25.0
    let maxTemp = finiteNum(s.peak_temp_c ?? s.max_temp_c)
    if (maxTemp == null && Array.isArray(analysis?.heatmaps)) {
      for (const hm of analysis.heatmaps) {
        const stats = extractFieldStats(hm, 'temp_c')
        if (stats && (maxTemp == null || stats.vmax > maxTemp)) maxTemp = stats.vmax
      }
    }
    const rise = finiteNum(s.peak_temp_rise_c ?? s.temp_rise_k) ?? (maxTemp != null ? Math.max(0, maxTemp - amb) : null)
    const drop = finiteNum(s.max_drop_mv)
    const currentA = finiteNum(s.current_a)
    return { amb, maxTemp, rise, drop, currentA }
  }

  function buildPlot() {
    const analysis = currentAnalysis()
    const hm = findHeatmap(analysis, activeLayer)
    const fieldKey = activeMode === 'temp_c' ? 'temp_c' : 'drop_mv'
    const unit = activeMode === 'temp_c' ? '°C' : 'mV'
    const stats = hm ? extractFieldStats(hm, fieldKey) : null
    if (!hm || !stats) {
      currentPlot = null
      return null
    }
    currentPlot = {
      hm,
      net: activeRail,
      mode: activeMode,
      maskMode: 'copper',
      fieldArr: stats.arr,
      vmin: stats.vmin,
      vmax: stats.vmax,
      unit,
      visible: true,
      opacity: 0.66,
      cacheKey: activeRail + ':' + hm.layer + ':' + activeMode,
    }
    return currentPlot
  }

  function updateLegendAndReadout(probeText) {
    if (currentPlot) {
      const digits = currentPlot.mode === 'temp_c' ? 1 : 2
      if (legendMinEl) legendMinEl.textContent = fmt(currentPlot.vmin, digits) + ' ' + currentPlot.unit
      if (legendMaxEl) legendMaxEl.textContent = fmt(currentPlot.vmax, digits) + ' ' + currentPlot.unit
    } else {
      if (legendMinEl) legendMinEl.textContent = '—'
      if (legendMaxEl) legendMaxEl.textContent = '—'
    }
    if (statusEl && probeText) {
      clearPendingPointerReadout()
      if (statusEl.textContent !== probeText) {
        statusEl.textContent = probeText
      }
    }
  }

  function renderCanvas() {
    if (!canvas || !dialog.open) return
    const plot = buildPlot()
    engine.setActiveLayer(activeLayer)
    engine.setHeatmapOverlay(plot)
    engine.setHighlights({ net: activeRail })
    engine.render(canvas, { theme: 'dark' })
    updateLegendAndReadout()
  }

  function renderRailButtons() {
    if (!railBar) return
    railBar.replaceChildren()
    for (const net of rails) {
      const btn = document.createElement('button')
      btn.type = 'button'
      btn.className = 'demo-seg-btn' + (net === activeRail ? ' is-active' : '')
      btn.dataset.demoRail = net
      btn.setAttribute('aria-pressed', String(net === activeRail))
      btn.textContent = railDisplayLabel(net)
      btn.addEventListener('click', () => {
        if (activeRail === net) return
        activeRail = net
        activeHotspotIndex = -1
        engine.setActiveTarget(null)
        const primary = currentAnalysis()?.summary?.primary_layer
        if (primary && layerNames.includes(primary)) activeLayer = primary
        syncAll()
      })
      railBar.appendChild(btn)
    }
  }

  function renderLayerButtons() {
    if (!layerBar) return
    layerBar.replaceChildren()
    for (const layer of layerNames) {
      const btn = document.createElement('button')
      btn.type = 'button'
      btn.className = 'demo-seg-btn' + (layer === activeLayer ? ' is-active' : '')
      btn.dataset.demoLayer = layer
      btn.setAttribute('aria-pressed', String(layer === activeLayer))
      btn.textContent = formatLayerLabel(layer)
      btn.addEventListener('click', () => {
        if (activeLayer === layer) return
        activeLayer = layer
        renderLayerButtons()
        renderCanvas()
      })
      layerBar.appendChild(btn)
    }
  }

  function renderModeButtons() {
    if (!modeBar) return
    for (const btn of modeBar.querySelectorAll('[data-demo-mode]')) {
      const isAct = btn.dataset.demoMode === activeMode
      btn.classList.toggle('is-active', isAct)
      btn.setAttribute('aria-pressed', String(isAct))
    }
  }

  function renderInspector() {
    const analysis = currentAnalysis()
    const metrics = computeSummaryMetrics(analysis)
    if (metricTempEl) metricTempEl.textContent = fmt(metrics.maxTemp, 1) + ' °C'
    if (metricDropEl) metricDropEl.textContent = fmt(metrics.drop, 2) + ' mV'
    if (metricRiseEl) metricRiseEl.textContent = metrics.rise != null ? ('+' + fmt(metrics.rise, 1) + ' K') : '—'
    if (condEl) {
      const loadText = metrics.currentA != null ? (Math.round(metrics.currentA * 1000) + ' mA') : '预设负载'
      condEl.textContent = '室温 ' + fmt(metrics.amb, 0) + ' °C · 负载 ' + loadText
    }
    if (!hotspotListEl) return
    hotspotListEl.replaceChildren()
    const hotspots = Array.isArray(analysis?.hotspots) ? analysis.hotspots.slice(0, 6) : []
    if (!hotspots.length) {
      const empty = document.createElement('div')
      empty.className = 'demo-hotspot-empty'
      empty.textContent = '当前网络无显著热点'
      hotspotListEl.appendChild(empty)
      return
    }
    hotspots.forEach((hs, idx) => {
      const btn = document.createElement('button')
      btn.type = 'button'
      btn.className = 'demo-hotspot-item' + (idx === activeHotspotIndex ? ' is-selected' : '')
      btn.dataset.demoHotspot = String(idx)
      const rank = hs.rank || (idx + 1)
      const layerDisp = hs.layer_display || formatLayerLabel(hs.layer)
      const valText = activeMode === 'temp_c' && finiteNum(hs.temp_c) != null
        ? fmt(hs.temp_c, 1) + ' °C'
        : fmt(hs.drop_mv, 2) + ' mV'
      btn.innerHTML =
        '<div class="demo-hotspot-left">' +
          '<span class="demo-hotspot-rank">#' + rank + '</span>' +
          '<span class="demo-hotspot-meta">' + layerDisp + ' · ' + fmt(hs.current_density_a_mm2, 1) + ' A/mm²</span>' +
        '</div>' +
        '<span class="demo-hotspot-val">' + valText + '</span>'
      btn.addEventListener('click', () => {
        activeHotspotIndex = idx
        if (hs.layer && layerNames.includes(hs.layer)) activeLayer = hs.layer
        const target = {
          id: 'demo-hs-' + rank,
          net: activeRail,
          layer: hs.layer || activeLayer,
          xMm: finiteNum(hs.x_mm),
          yMm: finiteNum(hs.y_mm),
          label: '热点 #' + rank,
        }
        engine.setActiveTarget(target)
        if (target.xMm != null && target.yMm != null && typeof engine.focusAt === 'function') {
          engine.focusAt(target.xMm, target.yMm)
        }
        renderLayerButtons()
        renderInspector()
        renderCanvas()
        updateLegendAndReadout(
          'X: ' + fmt(hs.x_mm, 1) + ' mm  Y: ' + fmt(hs.y_mm, 1) + ' mm · ' + valText
        )
      })
      hotspotListEl.appendChild(btn)
    })
  }

  function syncAll() {
    renderRailButtons()
    renderLayerButtons()
    renderModeButtons()
    renderInspector()
    renderCanvas()
    const hotspots = currentAnalysis()?.hotspots || []
    if (hotspots[0]) {
      const h = hotspots[0]
      const valText = activeMode === 'temp_c' && finiteNum(h.temp_c) != null
        ? fmt(h.temp_c, 1) + ' °C'
        : fmt(h.drop_mv, 2) + ' mV'
      updateLegendAndReadout('X: ' + fmt(h.x_mm, 1) + ' mm  Y: ' + fmt(h.y_mm, 1) + ' mm · ' + valText)
    } else {
      updateLegendAndReadout('拖动平移 · 滚轮缩放 · 悬停查看坐标与物理场数值')
    }
  }

  modeBar?.addEventListener('click', event => {
    const btn = event.target.closest('[data-demo-mode]')
    if (!btn) return
    const nextMode = btn.dataset.demoMode
    if (!nextMode || nextMode === activeMode) return
    activeMode = nextMode
    renderModeButtons()
    renderInspector()
    renderCanvas()
  })

  fitBtn?.addEventListener('click', () => {
    engine.fitToBoard()
    renderCanvas()
  })

  function sampleReadoutAt(px, py) {
    if (!currentPlot) return null
    const [xMm, yMm] = engine.screenToWorld(px, py)
    const { hm, fieldArr, unit, mode } = currentPlot
    const [ox, oy] = hm.origin_mm || [0, 0]
    const gx = (xMm - ox) / hm.dx_mm
    const gy = (yMm - oy) / (hm.dy_mm || hm.dx_mm)
    let valStr = ''
    if (gx >= 0 && gy >= 0 && gx < hm.nx && gy < hm.ny) {
      const v = PcbCanvasEngine.sampleScalar(fieldArr, hm.nx, hm.ny, gx - 0.5, gy - 0.5)
      if (Number.isFinite(v)) {
        valStr = ' · ' + fmt(v, mode === 'temp_c' ? 1 : 2) + ' ' + unit
      }
    }
    return 'X: ' + fmt(xMm, 1) + ' mm  Y: ' + fmt(yMm, 1) + ' mm' + valStr
  }

  engine.bindInteractions(canvas, {
    onCameraChange: renderCanvas,
  })

  canvas.addEventListener('keydown', event => {
    if (event.ctrlKey || event.metaKey || event.altKey) return
    const rect = canvas.getBoundingClientRect()
    const cx = (rect.width || canvas.clientWidth || 0) / 2
    const cy = (rect.height || canvas.clientHeight || 0) / 2
    const panDeltas = {
      ArrowLeft: [60, 0],
      ArrowRight: [-60, 0],
      ArrowUp: [0, 60],
      ArrowDown: [0, -60],
    }
    const delta = panDeltas[event.key]
    if (delta) {
      engine.panBy(delta[0], delta[1])
    } else if (event.key === '+' || event.key === '=') {
      engine.zoomAt(cx, cy, 1.25)
    } else if (event.key === '-') {
      engine.zoomAt(cx, cy, 1 / 1.25)
    } else if (event.key === '0') {
      engine.fitToBoard()
    } else {
      return
    }
    event.preventDefault()
    renderCanvas()
    const readout = sampleReadoutAt(cx, cy)
    if (readout) updateLegendAndReadout(readout)
  })

  canvas.addEventListener('pointermove', event => {
    if (!currentPlot) return
    const rect = canvas.getBoundingClientRect()
    const px = event.clientX - rect.left
    const py = event.clientY - rect.top
    const readout = sampleReadoutAt(px, py)
    if (!readout) return
    const now = performance.now()
    const elapsed = now - lastPointerReadoutAt
    const throttleMs = 120
    if (elapsed >= throttleMs) {
      lastPointerReadoutAt = now
      updateLegendAndReadout(readout)
    } else {
      clearPendingPointerReadout()
      pointerReadoutTimer = setTimeout(() => {
        pointerReadoutTimer = null
        lastPointerReadoutAt = performance.now()
        updateLegendAndReadout(readout)
      }, throttleMs - elapsed)
    }
  })

  if (typeof ResizeObserver !== 'undefined' && canvas.parentElement) {
    new ResizeObserver(() => {
      if (dialog.open) renderCanvas()
    }).observe(canvas.parentElement)
  }

  const initialPrimary = currentAnalysis()?.summary?.primary_layer
  if (initialPrimary && layerNames.includes(initialPrimary)) activeLayer = initialPrimary
  syncAll()
  // Ensure fit after dialog layout settles
  requestAnimationFrame(() => {
    engine.fitToBoard()
    renderCanvas()
  })

  activeController = {
    engine,
    render: () => {
      engine.fitToBoard()
      renderCanvas()
    },
  }
  return activeController
}
