  // ===== Bug 1: Clean Canvas Highlight Clear + Target Tracking =====
  async function clearEdaHighlights() {
    if (!hasEda()) {
      state.highlightedNets.clear();
      return;
    }
    // 1. Official EasyEDA Pro SDK: clear all net highlights
    if (eda.pcb_Net && typeof eda.pcb_Net.unhighlightAllNets === 'function') {
      try {
        await eda.pcb_Net.unhighlightAllNets();
      } catch (_e) {
        // Fallback below
      }
    }
    // 2. Fallback: explicitly unhighlight every tracked net
    if (state.highlightedNets.size > 0 && eda.pcb_Net && typeof eda.pcb_Net.unhighlightNet === 'function') {
      for (const prevNet of Array.from(state.highlightedNets)) {
        try {
          await eda.pcb_Net.unhighlightNet(prevNet);
        } catch (_e) {
          // Ignore individual net errors
        }
      }
    }
    state.highlightedNets.clear();
    // 3. Clear any residual primitive / net selection
    if (eda.pcb_SelectControl && typeof eda.pcb_SelectControl.clearSelected === 'function') {
      try {
        await eda.pcb_SelectControl.clearSelected();
      } catch (_e) {
        // Ignore
      }
    }
    if (eda.pcb_Net && typeof eda.pcb_Net.unselectAllNets === 'function') {
      try {
        await eda.pcb_Net.unselectAllNets();
      } catch (_e) {
        // Ignore
      }
    }
  }

  async function handleClearHighlightClick() {
    await clearEdaHighlights();
    state.activeTarget = null;
    syncActiveRowHighlight();
    scheduleHeatmapRender();
    showBanner('已清除画布网络高亮与当前定位标记。', 'info');
  }

  function syncActiveRowHighlight() {
    const body = $('rightBody');
    if (!body) return;
    const activeId = state.activeTarget ? state.activeTarget.id : null;
    body.querySelectorAll('tr[data-target-id]').forEach((tr) => {
      tr.classList.toggle('row-active', activeId != null && tr.getAttribute('data-target-id') === activeId);
    });
  }

  function switchLayerIfAvailable(layerName) {
    if (!layerName || !state.analysis || !Array.isArray(state.analysis.heatmaps)) return;
    const raw = String(layerName).trim();
    if (raw.includes('->')) {
      const endpoints = raw.split('->').map((s) => s.trim()).filter(Boolean);
      if (endpoints.includes(state.activeLayer)) return;
      for (const ep of endpoints) {
        const hit = state.analysis.heatmaps.find((h) => h.layer === ep);
        if (hit) {
          state.activeLayer = hit.layer;
          renderLayerTabs();
          return;
        }
      }
      return;
    }
    const found = state.analysis.heatmaps.find((h) => h.layer === raw);
    if (found && state.activeLayer !== found.layer) {
      state.activeLayer = found.layer;
      renderLayerTabs();
    }
  }

  async function locateInEda(net, zoomBoxMil, xMil, yMil, meta) {
    const m = meta || {};
    const xMilNum = xMil != null && xMil !== '' ? Number(xMil) : NaN;
    const yMilNum = yMil != null && yMil !== '' ? Number(yMil) : NaN;
    const xMmNum = m.xMm != null && Number.isFinite(Number(m.xMm))
      ? Number(m.xMm)
      : (Number.isFinite(xMilNum) ? xMilNum / MIL_PER_MM : NaN);
    const yMmNum = m.yMm != null && Number.isFinite(Number(m.yMm))
      ? Number(m.yMm)
      : (Number.isFinite(yMilNum) ? yMilNum / MIL_PER_MM : NaN);

    let box = null;
    if (Array.isArray(zoomBoxMil) && zoomBoxMil.length === 4 && zoomBoxMil.every((n) => n != null && Number.isFinite(Number(n)))) {
      box = zoomBoxMil.map(Number);
    } else if (Number.isFinite(xMilNum) && Number.isFinite(yMilNum)) {
      box = [
        xMilNum - ZOOM_HALF_MIL,
        xMilNum + ZOOM_HALF_MIL,
        yMilNum + ZOOM_HALF_MIL,
        yMilNum - ZOOM_HALF_MIL,
      ];
    }

    if (m.layer) {
      switchLayerIfAvailable(m.layer);
    }

    state.activeTarget = {
      id: m.targetId || null,
      net: net || '',
      layer: m.layer || null,
      xMm: Number.isFinite(xMmNum) ? xMmNum : null,
      yMm: Number.isFinite(yMmNum) ? yMmNum : null,
      xMil: Number.isFinite(xMilNum) ? xMilNum : null,
      yMil: Number.isFinite(yMilNum) ? yMilNum : null,
      label: m.label || net || '目标位置',
    };
    syncActiveRowHighlight();
    scheduleHeatmapRender();

    const coordStr = Number.isFinite(xMmNum) && Number.isFinite(yMmNum)
      ? ' (' + xMmNum.toFixed(2) + ', ' + yMmNum.toFixed(2) + ' mm)'
      : '';

    if (!canLocateBoardInEda()) {
      const readout = $('hoverReadout');
      if (readout) {
        readout.textContent = '已定位 ' + (net || '目标区域') + coordStr + '（未连接 JLC EDA 画布，仅在热图高亮）';
      }
      return;
    }

    try {
      const ctx = await readEdaProjectContext();
      if (state.loadedDocumentUuid && ctx.documentUuid !== state.loadedDocumentUuid) {
        showBanner('请切回读取时的 PCB，或重新读取当前 PCB。', 'warn');
        return;
      }
      // ALWAYS clear previous highlights before highlighting the new target
      await clearEdaHighlights();
      if (net && eda.pcb_Net && typeof eda.pcb_Net.highlightNet === 'function') {
        await eda.pcb_Net.highlightNet(net);
        state.highlightedNets.add(net);
      }
      if (box && eda.dmt_EditorControl && typeof eda.dmt_EditorControl.zoomToRegion === 'function') {
        await eda.dmt_EditorControl.zoomToRegion(box[0], box[1], box[2], box[3]);
      }
      const labelText = m.label ? m.label + ' · ' : '';
      showBanner('已清除旧高亮并定位到：' + labelText + (net || '目标区域') + coordStr, 'ok');
    } catch (err) {
      showErrorBanner(err, '画布定位失败');
    }
  }

