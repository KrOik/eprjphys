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
    const activeId = state.activeTarget ? state.activeTarget.id : null;
    const roots = [$('rightBody'), $('stdStitchList')].filter(Boolean);
    for (let i = 0; i < roots.length; i += 1) {
      roots[i].querySelectorAll('[data-target-id]').forEach((el) => {
        el.classList.toggle('row-active', activeId != null && el.getAttribute('data-target-id') === activeId);
      });
    }
  }

  function switchLayerIfAvailable(layerName) {
    if (!layerName || !state.analysis) return;
    const endpoints = String(layerName).split('->').map(s => s.trim()).filter(Boolean);
    if (state.activeLayer && endpoints.some(ep => layerNamesMatch(ep, state.activeLayer))) return;
    const layers = physicsLayerNames(currentPcbScene(), state.analysis.heatmaps || []);
    const found = layers.find(layer => endpoints.some(ep => layerNamesMatch(ep, layer)));
    if (found) {
      state.activeLayer = found;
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
      const b = zoomBoxMil.map(Number);
      const bLeft = Math.min(b[0], b[1]);
      const bRight = Math.max(b[0], b[1]);
      const bBottom = Math.min(b[2], b[3]);
      const bTop = Math.max(b[2], b[3]);
      // Clamp overly wide boxes (> 600 mil) so the viewport always zooms into the target.
      if ((bRight - bLeft) <= 600 && (bTop - bBottom) <= 600 && (bRight - bLeft) >= 20 && (bTop - bBottom) >= 20) {
        box = [bLeft, bRight, bTop, bBottom];
      }
    }
    if (!box && Number.isFinite(xMilNum) && Number.isFinite(yMilNum)) {
      const half = Number.isFinite(Number(m.zoomHalfMil)) ? Number(m.zoomHalfMil) : ZOOM_HALF_MIL;
      box = [
        xMilNum - half,
        xMilNum + half,
        yMilNum + half,
        yMilNum - half,
      ];
    }

    if (!m.skipInternalFocus) {
      if (m.layer) {
        switchLayerIfAvailable(m.layer);
      }

      state.activeTarget = {
        id: m.targetId || null,
        kind: m.kind || null,
        net: net || '',
        layer: m.layer || null,
        xMm: Number.isFinite(xMmNum) ? xMmNum : null,
        yMm: Number.isFinite(yMmNum) ? yMmNum : null,
        xMil: Number.isFinite(xMilNum) ? xMilNum : null,
        yMil: Number.isFinite(yMilNum) ? yMilNum : null,
        bboxMm: Array.isArray(m.bboxMm) ? m.bboxMm.slice() : null,
        refdes: m.refdes || (Array.isArray(m.refdesList) ? m.refdesList[0] : null) || null,
        label: m.label || net || '目标位置',
      };
      syncActiveRowHighlight();
      // Auto-zoom & center the panel's 2D PCB canvas synchronously BEFORE any host fold/hide.
      if (typeof focusPcbCanvasAt === 'function' && Number.isFinite(xMmNum) && Number.isFinite(yMmNum)) {
        focusPcbCanvasAt(xMmNum, yMmNum, m.focusSpanMm || 12.0);
      } else if (typeof scheduleHeatmapRender === 'function') {
        scheduleHeatmapRender();
      }
      if (typeof renderHeatmap === 'function') {
        renderHeatmap();
      }
    }

    const coordStr = Number.isFinite(xMmNum) && Number.isFinite(yMmNum)
      ? ' (' + xMmNum.toFixed(2) + ', ' + yMmNum.toFixed(2) + ' mm)'
      : '';

    if (!canLocateBoardInEda()) {
      const readout = $('hoverReadout');
      if (readout) {
        readout.textContent = '已聚焦 ' + (net || '目标区域') + coordStr + '（画布已自动缩放定位）';
      }
      return;
    }

    try {
      const ctx = await readEdaProjectContext();
      if (state.loadedDocumentUuid && ctx.documentUuid !== state.loadedDocumentUuid) {
        showBanner('请切回读取时的 PCB，或点击「同步并检查」重新读取当前 PCB。', 'warn');
        return;
      }
      // ALWAYS clear previous selection/highlights before focusing the new target
      await clearEdaHighlights();
      // Prefer JLC EDA native Shift+X cross-probe selection (avoids highlightNet cross-layer pad lock).
      // Guard: NEVER select an entire ground-pour net (e.g. GND/AGND/VSS) when locating a point/via,
      // because that abnormally selects every ground copper pour on the board. For stitching vias,
      // cross-probe the associated `signalNet` instead; otherwise zoom directly to the coordinate.
      const isGroundPourNet = (n) => /(?:^|[_-])(?:GND|AGND|DGND|PGND|VSS|GNDA|GNDD|GROUND)(?:$|[_-\d])/i.test(String(n || '').trim());
      const compList = Array.isArray(m.refdesList) ? m.refdesList.map(String)
        : m.refdes ? [String(m.refdes)] : [];
      let probeNet = net ? String(net) : '';
      let skippedGroundSelect = false;
      if (probeNet && isGroundPourNet(probeNet)) {
        if (m.signalNet && !isGroundPourNet(m.signalNet)) {
          probeNet = String(m.signalNet);
        } else {
          probeNet = '';
          skippedGroundSelect = true;
        }
      }
      const netList = Array.isArray(m.netList)
        ? m.netList.filter(n => n && !isGroundPourNet(n))
        : probeNet ? [probeNet] : [];
      let crossProbed = false;
      if (
        (compList.length > 0 || netList.length > 0) &&
        eda.pcb_SelectControl &&
        typeof eda.pcb_SelectControl.doCrossProbeSelect === 'function'
      ) {
        try {
          await eda.pcb_SelectControl.doCrossProbeSelect(compList, [], netList, true, true);
          crossProbed = true;
        } catch (_e) {
          crossProbed = false;
        }
      }
      if (!crossProbed && probeNet && eda.pcb_Net && typeof eda.pcb_Net.selectNet === 'function') {
        try {
          await eda.pcb_Net.selectNet(probeNet);
        } catch (_e) {
          // Ignore fallback errors
        }
      }
      // Auto-zoom & focus JLC EDA viewport tightly onto the target coordinates.
      // Wait briefly if cross-probe ran so its async net-fit does not overwrite our tight focus.
      const applyTightZoom = async () => {
        let zoomed = false;
        if (
          Number.isFinite(xMilNum) &&
          Number.isFinite(yMilNum) &&
          eda.dmt_EditorControl &&
          typeof eda.dmt_EditorControl.zoomTo === 'function'
        ) {
          try {
            const zRes = await eda.dmt_EditorControl.zoomTo(xMilNum, yMilNum, 8);
            zoomed = Boolean(zRes);
          } catch (_e) {
            zoomed = false;
          }
        }
        if (!zoomed && box && eda.dmt_EditorControl && typeof eda.dmt_EditorControl.zoomToRegion === 'function') {
          await eda.dmt_EditorControl.zoomToRegion(box[0], box[1], box[2], box[3]);
        }
      };
      if (crossProbed) {
        await new Promise((resolve) => setTimeout(resolve, 180));
      }
      await applyTightZoom();
      // Large multi-hundred-object nets (e.g. full GND plane) may finish EDA's async net-fit slightly later.
      if (crossProbed) {
        const expectedTarget = state.activeTarget;
        setTimeout(() => {
          if (state.activeTarget === expectedTarget) {
            applyTightZoom().catch(() => {});
          }
        }, 320);
      }
      const labelText = m.label ? m.label + ' · ' : '';
      const probeHint = (probeNet && net && probeNet !== net)
        ? ('（已高亮关联信号 ' + probeNet + '，避免全选地铜皮）')
        : (skippedGroundSelect ? '（已定位坐标，避免全选地铜皮）' : '');
      showBanner('已交叉定位并聚焦到：' + labelText + (net || '目标区域') + coordStr + probeHint, 'ok');
      if (!m.skipFold && typeof foldWorkbenchToPcb === 'function') {
        foldWorkbenchToPcb('已定位到 PCB 画布，点击顶栏 EprjPhys 可恢复面板');
      }
    } catch (err) {
      showErrorBanner(err, '画布定位失败');
    }
  }

  // Unified locate entry point shared by Overview, Hotspots, Vias, Return-Path Splits, Patches & Inspector.
  // Supports opts.mode = 'internal' (in-panel preview only) or 'eda' (default for explicit external cross-probe).
  function locateTarget(item, opts) {
    if (!item || typeof item !== 'object') return Promise.resolve();
    const o = opts || {};
    if (typeof InspectableItems !== 'undefined' && InspectableItems &&
        typeof InspectableController !== 'undefined' && InspectableController) {
      const entity = item instanceof InspectableItem
        ? item
        : InspectableItems.from(o.kind || 'item', item, o);
      if (o.mode === 'internal') {
        return Promise.resolve(InspectableController.preview(entity, o));
      }
      return InspectableController.locateInEda(entity, o);
    }
    const fallbackNet = (state.analysis && state.analysis.summary && state.analysis.summary.net)
      || ($('railSelect') ? $('railSelect').value : '')
      || '';
    const net = o.net != null ? o.net : (item.net || fallbackNet);
    const xMm = item.x_mm != null && Number.isFinite(Number(item.x_mm)) ? Number(item.x_mm) : null;
    const yMm = item.y_mm != null && Number.isFinite(Number(item.y_mm)) ? Number(item.y_mm) : null;
    const xMil = item.x_mil != null && Number.isFinite(Number(item.x_mil))
      ? Number(item.x_mil)
      : (xMm != null ? xMm * MIL_PER_MM : null);
    const yMil = item.y_mil != null && Number.isFinite(Number(item.y_mil))
      ? Number(item.y_mil)
      : (yMm != null ? yMm * MIL_PER_MM : null);
    if (o.mode === 'internal') {
      const layer = o.layer || item.layer || item.start_layer || null;
      if (layer) switchLayerIfAvailable(layer);
      state.activeTarget = {
        id: o.targetId || item.id || item.patch_id || item.via_id || null,
        net: net || '',
        layer,
        xMm,
        yMm,
        xMil,
        yMil,
        label: o.label || item.headline || item.title || item.kind_label || item.rule || net || '目标位置',
      };
      syncActiveRowHighlight();
      if (typeof focusPcbCanvasAt === 'function' && xMm != null && yMm != null) {
        focusPcbCanvasAt(xMm, yMm, o.focusSpanMm || 12.0);
      } else if (typeof scheduleHeatmapRender === 'function') {
        scheduleHeatmapRender();
      }
      return Promise.resolve();
    }
    return locateInEda(net, item.zoom_box_mil || o.zoomBoxMil || null, xMil, yMil, {
      targetId: o.targetId || item.id || item.patch_id || item.via_id || null,
      layer: o.layer || item.layer || item.start_layer || null,
      xMm,
      yMm,
      refdes: o.refdes || item.refdes || null,
      refdesList: Array.isArray(o.refdesList)
        ? o.refdesList
        : (Array.isArray(item.refdes_list) ? item.refdes_list : null),
      signalNet: o.signalNet || item.signal_net || null,
      label: o.label || item.headline || item.title || item.kind_label || item.rule || net || '目标位置',
      focusSpanMm: o.focusSpanMm || 12.0,
      zoomHalfMil: o.zoomHalfMil || ZOOM_HALF_MIL,
    });
  }

  // ===== Read-only Host 3D Mesh Collector for 3D Entity Collision Check =====
  function _uint8ToBase64(bytes) {
    let bin = '';
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(bin);
  }

  async function collectHost3DMeshForCollision() {
    if (!hasEda()) {
      return { ok: false, reason: 'no_eda_host', obj_zip_base64: null, eda_components: [] };
    }
    if (
      !eda.pcb_ManufactureData ||
      typeof eda.pcb_ManufactureData.get3DFile !== 'function'
    ) {
      return { ok: false, reason: 'get3d_unavailable', obj_zip_base64: null, eda_components: [] };
    }

    const exported = await eda.pcb_ManufactureData.get3DFile(
      'audit3d',
      'obj',
      ['Component Model'],
      'Parts',
      false
    );
    if (!exported) {
      return { ok: false, reason: 'empty_3d_export', obj_zip_base64: null, eda_components: [] };
    }

    let objZipBase64 = null;
    let objText = null;
    if (typeof exported === 'string') {
      if (exported.startsWith('v ') || exported.includes('\nv ') || exported.startsWith('#')) {
        objText = exported;
        objZipBase64 = _uint8ToBase64(new TextEncoder().encode(exported));
      } else {
        objZipBase64 = exported;
      }
    } else if (typeof fileOrBlobToBase64 === 'function' && (exported instanceof Blob || typeof exported.arrayBuffer === 'function')) {
      objZipBase64 = await fileOrBlobToBase64(exported);
    } else if (exported instanceof ArrayBuffer) {
      objZipBase64 = _uint8ToBase64(new Uint8Array(exported));
    } else if (ArrayBuffer.isView(exported)) {
      objZipBase64 = _uint8ToBase64(new Uint8Array(exported.buffer, exported.byteOffset, exported.byteLength));
    } else if (exported && typeof exported === 'object') {
      objZipBase64 = exported.obj_zip_base64 || exported.fileBase64 || exported.base64 || null;
      objText = exported.objText || exported.text || null;
    }

    const edaComponents = [];
    if (eda.pcb_PrimitiveComponent && typeof eda.pcb_PrimitiveComponent.getAll === 'function') {
      let rawComps = [];
      try {
        rawComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
      } catch (_e) {
        rawComps = [];
      }
      for (const c of rawComps) {
        if (!c) continue;
        const designator = typeof c.getState_Designator === 'function'
          ? c.getState_Designator() : (c.designator || '');
        const layer = typeof c.getState_Layer === 'function'
          ? c.getState_Layer() : (c.layer != null ? c.layer : null);
        const xMil = typeof c.getState_X === 'function' ? Number(c.getState_X()) : Number(c.x);
        const yMil = typeof c.getState_Y === 'function' ? Number(c.getState_Y()) : Number(c.y);
        const rot = typeof c.getState_Rotation === 'function'
          ? Number(c.getState_Rotation()) : Number(c.rotation || 0);
        const other = typeof c.getState_OtherProperty === 'function'
          ? (c.getState_OtherProperty() || {}) : (c.otherProperty || {});
        const modelUuid = (typeof c.getState_Model3DUuid === 'function'
          ? c.getState_Model3DUuid() : null) || other['3D Model'] || c.model3dUuid || '';
        const modelTitle = other['3D Model Title'] || c.model3dTitle || '';
        const modelTransform = other['3D Model Transform'] || c.model3dTransform || '';
        const pads = typeof c.getState_Pads === 'function' ? (c.getState_Pads() || []) : (c.pads || []);
        edaComponents.push({
          refdes: String(designator || ''),
          designator: String(designator || ''),
          layer,
          x_mil: Number.isFinite(xMil) ? xMil : null,
          y_mil: Number.isFinite(yMil) ? yMil : null,
          x_mm: Number.isFinite(xMil) ? Number((xMil / MIL_PER_MM).toFixed(4)) : null,
          y_mm: Number.isFinite(yMil) ? Number((yMil / MIL_PER_MM).toFixed(4)) : null,
          angle_deg: Number.isFinite(rot) ? rot : 0,
          pads: Array.isArray(pads) ? pads : [],
          model_3d_uuid: String(modelUuid || ''),
          model_3d_title: String(modelTitle || ''),
          model_3d_transform: String(modelTransform || ''),
        });
      }
    }

    return {
      ok: Boolean(objZipBase64 || objText),
      obj_zip_base64: objZipBase64,
      obj_text: objText,
      eda_components: edaComponents,
      component_count: edaComponents.length,
    };
  }

