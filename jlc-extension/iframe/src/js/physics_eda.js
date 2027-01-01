  // ===== Bug 1: Clean Canvas Highlight Clear + Target Tracking =====
  async function clearEdaHighlights() {
    const trackedNets = Array.from(state.highlightedNets);
    state.highlightedNets.clear();
    if (!hasEda()) {
      return;
    }
    const tasks = [];
    // 1. Official EasyEDA Pro SDK: clear all net highlights; only fall back to per-net unhighlight on failure/absence
    tasks.push((async () => {
      let clearedAll = false;
      if (eda.pcb_Net && typeof eda.pcb_Net.unhighlightAllNets === 'function') {
        try {
          await eda.pcb_Net.unhighlightAllNets();
          clearedAll = true;
        } catch (_e) {
          // Fallback below
        }
      }
      if (!clearedAll && trackedNets.length > 0 && eda.pcb_Net && typeof eda.pcb_Net.unhighlightNet === 'function') {
        await Promise.allSettled(
          trackedNets.map((prevNet) => Promise.resolve().then(() => eda.pcb_Net.unhighlightNet(prevNet)))
        );
      }
    })());
    // 2. Clear any residual primitive / net selection concurrently
    if (eda.pcb_SelectControl && typeof eda.pcb_SelectControl.clearSelected === 'function') {
      tasks.push(Promise.resolve().then(() => eda.pcb_SelectControl.clearSelected()));
    }
    if (eda.pcb_Net && typeof eda.pcb_Net.unselectAllNets === 'function') {
      tasks.push(Promise.resolve().then(() => eda.pcb_Net.unselectAllNets()));
    }
    // 3. Clear any temporary defect location indicator markers concurrently
    if (eda.dmt_EditorControl && typeof eda.dmt_EditorControl.removeIndicatorMarkers === 'function') {
      tasks.push(Promise.resolve().then(() => eda.dmt_EditorControl.removeIndicatorMarkers()));
    }
    await Promise.allSettled(tasks);
  }

  async function handleClearHighlightClick() {
    await clearEdaHighlights();
    AppStore.patchUi({ activeTarget: null }, { silent: true });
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
      AppStore.patchCanvas({ activeLayer: found }, { silent: true });
      renderLayerTabs();
    }
  }

  async function locateInEda(net, zoomBoxMil, xMil, yMil, meta) {
    const m = meta || {};
    let xMilNum = xMil != null && xMil !== '' ? Number(xMil) : NaN;
    let yMilNum = yMil != null && yMil !== '' ? Number(yMil) : NaN;
    let xMmNum = m.xMm != null && Number.isFinite(Number(m.xMm))
      ? Number(m.xMm)
      : (Number.isFinite(xMilNum) ? xMilNum / MIL_PER_MM : NaN);
    let yMmNum = m.yMm != null && Number.isFinite(Number(m.yMm))
      ? Number(m.yMm)
      : (Number.isFinite(yMilNum) ? yMilNum / MIL_PER_MM : NaN);
    if (!Number.isFinite(xMilNum) && Number.isFinite(xMmNum)) xMilNum = xMmNum * MIL_PER_MM;
    if (!Number.isFinite(yMilNum) && Number.isFinite(yMmNum)) yMilNum = yMmNum * MIL_PER_MM;

    const startMil = Array.isArray(m.startMil) && m.startMil.length >= 2
      ? [Number(m.startMil[0]), Number(m.startMil[1])]
      : (Array.isArray(m.startMm) && m.startMm.length >= 2
        ? [Number(m.startMm[0]) * MIL_PER_MM, Number(m.startMm[1]) * MIL_PER_MM]
        : null);
    const endMil = Array.isArray(m.endMil) && m.endMil.length >= 2
      ? [Number(m.endMil[0]), Number(m.endMil[1])]
      : (Array.isArray(m.endMm) && m.endMm.length >= 2
        ? [Number(m.endMm[0]) * MIL_PER_MM, Number(m.endMm[1]) * MIL_PER_MM]
        : null);
    if ((!Number.isFinite(xMilNum) || !Number.isFinite(yMilNum)) && startMil && endMil &&
        startMil.every(Number.isFinite) && endMil.every(Number.isFinite)) {
      xMilNum = 0.5 * (startMil[0] + endMil[0]);
      yMilNum = 0.5 * (startMil[1] + endMil[1]);
      xMmNum = xMilNum / MIL_PER_MM;
      yMmNum = yMilNum / MIL_PER_MM;
    }

    const lengthMmNum = m.lengthMm != null && Number.isFinite(Number(m.lengthMm))
      ? Number(m.lengthMm)
      : (startMil && endMil && startMil.every(Number.isFinite) && endMil.every(Number.isFinite)
        ? Math.hypot(endMil[0] - startMil[0], endMil[1] - startMil[1]) / MIL_PER_MM
        : NaN);
    const isReturnDefect = m.kind === 'split' ||
      m.kind === 'split_crossing' ||
      m.kind === 'antipad_void' ||
      m.kind === 'layer_transition' ||
      (Number.isFinite(lengthMmNum) && lengthMmNum > 0);

    let box = null;
    const maxViewportMil = 960; // ~24.4 mm max local ROI so whole-board net bboxes never zoom out
    if (Array.isArray(zoomBoxMil) && zoomBoxMil.length === 4 && zoomBoxMil.every((n) => n != null && Number.isFinite(Number(n)))) {
      const b = zoomBoxMil.map(Number);
      const bLeft = Math.min(b[0], b[1]);
      const bRight = Math.max(b[0], b[1]);
      const bBottom = Math.min(b[2], b[3]);
      const bTop = Math.max(b[2], b[3]);
      const bw = bRight - bLeft;
      const bh = bTop - bBottom;
      if (bw <= maxViewportMil && bh <= maxViewportMil && bw >= 20 && bh >= 20) {
        box = [bLeft, bRight, bTop, bBottom];
      }
    }
    if (isReturnDefect && Number.isFinite(xMilNum) && Number.isFinite(yMilNum)) {
      const gapSpanMm = Number.isFinite(lengthMmNum) && lengthMmNum > 0 ? lengthMmNum : 0;
      const desiredSpanMm = Math.min(24.0, Math.max(9.5, gapSpanMm * 2.5));
      const desiredHalfMil = 0.5 * desiredSpanMm * MIL_PER_MM;
      const segHalfXMil = startMil && endMil && startMil.every(Number.isFinite) && endMil.every(Number.isFinite)
        ? 0.5 * Math.abs(endMil[0] - startMil[0]) + 80
        : 0;
      const segHalfYMil = startMil && endMil && startMil.every(Number.isFinite) && endMil.every(Number.isFinite)
        ? 0.5 * Math.abs(endMil[1] - startMil[1]) + 80
        : 0;
      const halfX = Math.min(0.5 * maxViewportMil, Math.max(desiredHalfMil, segHalfXMil));
      const halfY = Math.min(0.5 * maxViewportMil, Math.max(desiredHalfMil, segHalfYMil));
      const curW = box ? (box[1] - box[0]) : 0;
      const curH = box ? (box[2] - box[3]) : 0;
      if (!box || Math.max(curW, curH) < desiredHalfMil * 1.6 || Math.max(curW, curH) > maxViewportMil) {
        box = [xMilNum - halfX, xMilNum + halfX, yMilNum + halfY, yMilNum - halfY];
      }
    }
    if (!box && Number.isFinite(xMilNum) && Number.isFinite(yMilNum)) {
      const focusHalfMil = Number.isFinite(Number(m.focusSpanMm)) && Number(m.focusSpanMm) > 0
        ? Math.min(0.5 * maxViewportMil, Math.max(ZOOM_HALF_MIL, 0.5 * Number(m.focusSpanMm) * MIL_PER_MM))
        : ZOOM_HALF_MIL;
      const half = Number.isFinite(Number(m.zoomHalfMil))
        ? Math.max(Number(m.zoomHalfMil), isReturnDefect ? focusHalfMil : Number(m.zoomHalfMil))
        : focusHalfMil;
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

      AppStore.patchUi({
        activeTarget: {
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
        },
      }, { silent: true });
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
      const targetName = (m.label && String(m.label).trim()) || net || m.refdes || '目标区域';
      const layerSuffixLocal = m.layer ? ' [' + String(m.layer).trim() + ']' : '';
      if (!m.skipInternalFocus) {
        const readout = $('hoverReadout');
        if (readout) {
          readout.textContent = '已聚焦 ' + (net || '目标区域') + coordStr + '（画布已自动缩放定位）';
        }
        if (typeof showBanner === 'function') {
          showBanner('已在面板画布聚焦：' + targetName + layerSuffixLocal + coordStr, 'info');
        }
      } else if (typeof showBanner === 'function') {
        showBanner(
          '目标坐标：' +
            targetName +
            layerSuffixLocal +
            coordStr +
            '（当前未连接同一块嘉立创 EDA PCB，在嘉立创 EDA 中打开该 PCB 后可直接跳转定位）',
          'info',
        );
      }
      return;
    }

    try {
      const ctx = await readEdaProjectContext();
      if (state.loadedDocumentUuid && ctx.documentUuid !== state.loadedDocumentUuid) {
        showBanner('请切回读取时的 PCB，或点击「同步并检查」重新读取当前 PCB。', 'warn');
        return;
      }
      // ALWAYS clear previous selection/highlights/markers before focusing the new target
      await clearEdaHighlights();
      const isGroundPourNet = (n) => /(?:^|[_-])(?:GND|AGND|DGND|PGND|VSS|GNDA|GNDD|GROUND)(?:$|[_-\d])/i.test(String(n || '').trim());
      const compList = Array.isArray(m.refdesList) ? m.refdesList.map(String).filter(Boolean)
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

      const hasLocalRoi = (Number.isFinite(xMilNum) && Number.isFinite(yMilNum)) || Boolean(box);
      const layerDisplay = m.layer ? String(m.layer).trim() : '';
      let locateRes = null;

      // Delegate localized primitive filtering + tight zoom + defect marker to bridge_client -> task_module
      if (typeof invokeHostLocate === 'function') {
        locateRes = await invokeHostLocate({
          net: probeNet,
          net_list: netList,
          refdes_list: compList,
          layer: layerDisplay,
          kind: m.kind || '',
          label: m.label || '',
          x_mil: Number.isFinite(xMilNum) ? xMilNum : null,
          y_mil: Number.isFinite(yMilNum) ? yMilNum : null,
          x_mm: Number.isFinite(xMmNum) ? xMmNum : null,
          y_mm: Number.isFinite(yMmNum) ? yMmNum : null,
          start_mil: startMil,
          end_mil: endMil,
          length_mm: Number.isFinite(lengthMmNum) ? lengthMmNum : null,
          zoom_box_mil: box,
          clear_previous: false,
          show_toast: true,
        });
      }

      // Fallback when running in a standalone sandbox where task_module / invokeHostLocate wasn't mounted
      let usedWholeNetCrossProbe = false;
      if (!locateRes || !locateRes.ok) {
        if (!hasLocalRoi) {
          // Pure net/component jump with NO coordinates: cross-probe is acceptable
          if (
            (compList.length > 0 || netList.length > 0) &&
            eda.pcb_SelectControl &&
            typeof eda.pcb_SelectControl.doCrossProbeSelect === 'function'
          ) {
            try {
              await eda.pcb_SelectControl.doCrossProbeSelect(compList, [], netList, true, true);
              usedWholeNetCrossProbe = true;
            } catch (_e) {
              usedWholeNetCrossProbe = false;
            }
          }
        } else if (
          compList.length > 0 &&
          netList.length === 0 &&
          eda.pcb_SelectControl &&
          typeof eda.pcb_SelectControl.doCrossProbeSelect === 'function'
        ) {
          // Component-only localized jump: never pass netList and disable auto-fit zoom (`false`)
          try {
            await eda.pcb_SelectControl.doCrossProbeSelect(compList, [], [], true, false);
          } catch (_e) {
            // Ignore
          }
        }
      }

      // Explicitly pan & zoom EasyEDA PCB viewport to the padded defect zoomBox AFTER selection
      // so any host selection callback never leaves the viewport zoomed out to the whole board.
      const applyTightZoom = async () => {
        let zoomed = false;
        if (box && eda.dmt_EditorControl && typeof eda.dmt_EditorControl.zoomToRegion === 'function') {
          try {
            const rRes = await eda.dmt_EditorControl.zoomToRegion(box[0], box[1], box[2], box[3]);
            zoomed = rRes !== false;
          } catch (_e) {
            zoomed = false;
          }
        }
        if (
          !zoomed &&
          Number.isFinite(xMilNum) &&
          Number.isFinite(yMilNum) &&
          eda.dmt_EditorControl &&
          typeof eda.dmt_EditorControl.zoomTo === 'function'
        ) {
          try {
            await eda.dmt_EditorControl.zoomTo(xMilNum, yMilNum, 8);
          } catch (_e2) {
            // Best-effort zoom fallback
          }
        }
      };

      if (usedWholeNetCrossProbe) {
        await new Promise((resolve) => setTimeout(resolve, 180));
      }
      await applyTightZoom();

      const selCount = locateRes && Number.isFinite(Number(locateRes.selectedCount))
        ? Number(locateRes.selectedCount)
        : 0;
      const totalNetPrims = locateRes && Number.isFinite(Number(locateRes.totalNetPrimitives))
        ? Number(locateRes.totalNetPrimitives)
        : 0;
      const labelText = m.label ? m.label + ' · ' : '';
      const layerSuffix = layerDisplay ? ' [' + layerDisplay + ']' : '';
      let probeHint = '';
      if (selCount > 0 && totalNetPrims > selCount) {
        probeHint = '（已精准选中局部图元 ' + selCount + '/' + totalNetPrims + ' 个，避免全网框选）';
      } else if (selCount > 0) {
        probeHint = '（已选中局部图元 ' + selCount + ' 个）';
      } else if (probeNet && net && probeNet !== net) {
        probeHint = '（已聚焦关联信号 ' + probeNet + ' 局部区域，避免全选地铜皮）';
      } else if (skippedGroundSelect) {
        probeHint = '（已定位局部坐标，避免全选地铜皮）';
      }
      showBanner('已定位并聚焦局部区域：' + labelText + (net || '目标区域') + layerSuffix + coordStr + probeHint, 'ok');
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
      AppStore.patchUi({
        activeTarget: {
          id: o.targetId || item.id || item.patch_id || item.via_id || null,
          net: net || '',
          layer,
          xMm,
          yMm,
          xMil,
          yMil,
          label: o.label || item.headline || item.title || item.kind_label || item.rule || net || '目标位置',
        },
      }, { silent: true });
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
      kind: o.kind || item.kind || null,
      layer: o.layer || item.layer || item.start_layer || null,
      xMm,
      yMm,
      startMm: o.startMm || item.start_mm || null,
      endMm: o.endMm || item.end_mm || null,
      startMil: o.startMil || item.start_mil || null,
      endMil: o.endMil || item.end_mil || null,
      lengthMm: o.lengthMm != null ? o.lengthMm : (item.length_mm != null ? item.length_mm : null),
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

    const st = typeof state === 'undefined' ? {} : state;
    const identity = st.loadedBoardIdentity;
    const revision = st.canvasRevision;
    const context = await readEdaProjectContext();
    const stale = { ok: false, reason: 'pcb_changed', message: '3D 核验需要已同步的活动 PCB。请核对工程和画布后重新同步。' };
    const isCurrent = async () => !st.boardDirty && revision === st.canvasRevision &&
      AboutExport3DCatalog.sameDocument(context, await readEdaProjectContext());
    if (st.sample || st.boardDirty || !context?.hasOpenPcb ||
      (st.boardToken && !AboutExport3DCatalog.sameDocument(identity, context))) return stale;
    const rawComps = await eda.pcb_PrimitiveComponent?.getAll?.();
    if (!Array.isArray(rawComps) || !rawComps.length) {
      return { ok: false, reason: 'missing_inventory', message: '未取得器件清单，无法检查模型覆盖率，已停止原生导出。' };
    }
    if (AboutExport3DCatalog.largeBoard(rawComps.length)) {
      return { ok: false, reason: 'native_3d_large_board',
        message: '大型板卡原生 OBJ 导出可能使 EDA 内存耗尽，未执行干涉核验。已有对应的器件网格时，可运行 eprjphys ci collision <板文件> --obj <OBJ 或 ZIP 文件>。' };
    }
    if (!await isCurrent()) return stale;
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
    if (!await isCurrent()) return stale;

    let objZipBase64 = null;
    let objText = null;
    if (typeof exported === 'string') {
      if (exported.startsWith('v ') || exported.includes('\nv ') || exported.startsWith('#')) {
        objText = exported;
        objZipBase64 = _uint8ToBase64(new TextEncoder().encode(exported));
      } else {
        objZipBase64 = exported;
      }
    } else if (typeof fileOrBlobToBase64 === 'function' && (exported instanceof Blob || ('arrayBuffer' in exported && typeof exported.arrayBuffer === 'function'))) {
      objZipBase64 = await fileOrBlobToBase64(exported);
    } else if (exported instanceof ArrayBuffer) {
      objZipBase64 = _uint8ToBase64(new Uint8Array(exported));
    } else if (ArrayBuffer.isView(exported)) {
      objZipBase64 = _uint8ToBase64(new Uint8Array(exported.buffer, exported.byteOffset, exported.byteLength));
    } else if (exported && typeof exported === 'object' && !(exported instanceof Blob)) {
      objZipBase64 = exported.obj_zip_base64 || exported.fileBase64 || exported.base64 || null;
      objText = exported.objText || exported.text || null;
    }

    const edaComponents = [];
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
      const hasModelGetter = typeof c.getState_Model3D === 'function';
      const model = hasModelGetter ? c.getState_Model3D() : null;
      const rawUuid = hasModelGetter ? model?.uuid || '' :
        c.getState_Model3DUuid?.() || other['3D Model'] || c.model3dUuid || '';
      const modelUuid = /^(?:jlc3d-|native-|null$|undefined$|0{32}$)/i.test(rawUuid) ? '' : rawUuid;
      const modelTitle = modelUuid ? model?.name || other['3D Model Title'] || c.model3dTitle || '' : '';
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

    return {
      ok: Boolean(objZipBase64 || objText),
      obj_zip_base64: objZipBase64,
      obj_text: objText,
      eda_components: edaComponents,
      component_count: edaComponents.length,
    };
  }

