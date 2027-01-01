  // Both page controllers supply their own canvas, layer and field data. This
  // module alone owns the board scene, camera, copper mask and hit coordinates.
  const pcbEngineInstance = PcbCanvasEngine.create();
  const sceneRequests = new Map();
  let gridScene = null;

  // A late vector scene can replace a grid fallback, or a token can be
  // renewed for the same board. Only a different board needs a camera reset.
  let viewportGeometry = null;
  function setViewportScene(engine, scene) {
    const geometry = state.geometryHash || state.boardToken;
    const boardChanged = Boolean(geometry && viewportGeometry && geometry !== viewportGeometry);
    if (boardChanged && typeof engine.clearProbe === 'function') {
      engine.clearProbe();
    }
    engine.setScene(scene, {
      fit: !geometry || geometry !== viewportGeometry,
      preserveProbe: !boardChanged,
    });
    if (scene) viewportGeometry = geometry;
  }

  function getPcbCanvasEngine() {
    return pcbEngineInstance;
  }

  const viewportDisposers = new WeakMap();

  function bindPcbViewport(canvas, redraw, onDblClick, onAction) {
    if (canvas) {
      const prevDispose = viewportDisposers.get(canvas);
      if (typeof prevDispose === 'function') prevDispose();
    }
    const unbindInteractions = pcbEngineInstance.bindInteractions(canvas, { onCameraChange: redraw, onDblClick, onAction });
    let resizeObserver = null;
    if (typeof ResizeObserver !== 'undefined' && canvas && canvas.parentElement) {
      resizeObserver = new ResizeObserver(redraw);
      resizeObserver.observe(canvas.parentElement);
    }
    const offSceneReady = Bus.on('pcb-scene-ready', redraw);
    const offRulerUnit = Bus.on('pcb-ruler-unit', redraw);
    let disposed = false;
    function dispose() {
      if (disposed) return;
      disposed = true;
      if (canvas && viewportDisposers.get(canvas) === dispose) {
        viewportDisposers.delete(canvas);
      }
      if (typeof unbindInteractions === 'function') unbindInteractions();
      if (resizeObserver) {
        resizeObserver.disconnect();
        resizeObserver = null;
      }
      if (typeof offSceneReady === 'function') offSceneReady();
      if (typeof offRulerUnit === 'function') offRulerUnit();
    }
    if (canvas) viewportDisposers.set(canvas, dispose);
    return dispose;
  }

  async function syncEdaLayerColors() {
    if (!hasEda() || !eda.pcb_Layer) return null;
    const byName = {};
    const byId = {};
    try {
      let layers = null;
      if (typeof eda.pcb_Layer.getAllLayers === 'function') {
        layers = await eda.pcb_Layer.getAllLayers();
      }
      if (Array.isArray(layers)) {
        for (let i = 0; i < layers.length; i += 4) {
          const results = await Promise.all(layers.slice(i, i + 4).map(async ly => {
            if (!ly || typeof ly !== 'object') return null;
            const lid = ly.id != null ? ly.id : ly.layerId;
            const name = String(ly.name || ly.layerName || ly.customName || '').trim();
            let col = ly.color || ly.layerColor || ly.rgba || '';
            if (!col && lid != null && typeof eda.pcb_Layer.getLayerColor === 'function') {
              try {
                col = await eda.pcb_Layer.getLayerColor(lid);
              } catch (_e) { /* ignore */ }
            }
            return { lid, name, col };
          }));
          for (const result of results) {
            if (!result) continue;
            const { lid, name, col } = result;
            if (typeof col === 'string' && col.trim()) {
              const c = col.trim();
              if (name) byName[name.toLowerCase()] = c;
              if (lid != null) byId[String(lid)] = c;
            }
          }
        }
      }
    } catch (_err) {
      // Host API optional; falls back to .epcb2 color or JLC EDA defaults
    }
    const result = { byName, byId };
    AppStore.patchCanvas({ edaLayerColors: result }, { silent: true });
    const engine = getPcbCanvasEngine();
    if (engine && typeof engine.setLayerColors === 'function') {
      engine.setLayerColors(result);
    }
    return result;
  }

  function boardSceneKey(token) {
    return token ? token + ':' + (state.geometryHash || '') : null;
  }

  async function ensureBoardScene(boardToken, opts) {
    const token = boardToken || state.boardToken;
    if (!token) return null;
    if (state.offlineDemo && state.pcbScene) {
      return state.pcbScene;
    }
    const o = opts || {};
    const key = boardSceneKey(token);
    if (!o.force && state.pcbScene && state.pcbSceneToken === key) {
      return state.pcbScene;
    }
    if (!sceneRequests.has(key)) {
      const request = loadBoardScene(token, key).finally(() => sceneRequests.delete(key));
      sceneRequests.set(key, request);
    }
    return sceneRequests.get(key);
  }

  async function loadBoardScene(token, key) {
    try {
      const res = await bridgeRequest(
        '/api/v1/board/scene?board_token=' + encodeURIComponent(token),
        'GET',
        null,
        { timeoutMs: 15000 },
      );
      if (boardSceneKey(state.boardToken) !== key) return null;
      if (res && res.ok && res.scene && typeof res.scene === 'object') {
        AppStore.patchCanvas({ pcbScene: res.scene, pcbSceneToken: key }, { silent: true });
        const engine = getPcbCanvasEngine();
        if (engine) {
          setViewportScene(engine, res.scene);
        }
        await syncEdaLayerColors();
        Bus.emit('pcb-scene-ready', key);
        return res.scene;
      }
    } catch (_err) {
      // Graceful fallback to heatmap-only rendering when scene endpoint is unavailable
    }
    return null;
  }

  function currentPcbScene() {
    return state.pcbSceneToken === boardSceneKey(state.boardToken) ? state.pcbScene : null;
  }

  function renderPcbViewport(canvas, { layer, plot, theme, highlights = undefined, target = undefined, viewOptions = undefined, scene: sceneOverride = undefined }) {
    const rect = canvas.parentElement.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return null;
    const engine = getPcbCanvasEngine();
    const scene = sceneOverride !== undefined ? sceneOverride : currentPcbScene();
    const key = boardSceneKey(state.boardToken);
    if (state.boardToken && !scene) ensureBoardScene(state.boardToken);
    // Solver bounds can stand in for a missing outline, with exactly the same
    // render passes, camera transforms and bilinear sampling as vector boards.
    if (!gridScene || gridScene.key !== key) gridScene = { gridOnly: true, key };
    const hm = plot && plot.hm;
    const board = scene || (hm ? gridScene : null);
    if (engine.getScene() !== board) setViewportScene(engine, board);
    const resolvedLayer = layer
      || (hm && hm.layer)
      || engine.activeLayer
      || (scene && Array.isArray(scene.layers) && scene.layers[0] && scene.layers[0].name)
      || null;
    engine.setActiveLayer(resolvedLayer);
    engine.setViewOptions(viewOptions || null);
    engine.setHeatmapOverlay(plot);
    engine.setHighlights(highlights || {});
    engine.setActiveTarget(target || null);
    engine.render(canvas, { theme });
    if (!board) return null;
    return { engine, canvas, hm, fieldArr: plot && plot.fieldArr, unit: plot ? plot.unit : '' };
  }

  function samplePcbViewport(pr, ev, opts = undefined) {
    if (!pr) return null;
    const rect = (opts && opts.rect) || pr.canvas.getBoundingClientRect();
    const px = ev.clientX - rect.left, py = ev.clientY - rect.top;
    const { engine, hm, fieldArr, unit } = pr;
    const [xMm, yMm] = engine.screenToWorld(px, py);
    let val = null;
    let flowAngleDeg = null;
    if (hm && fieldArr) {
      const [ox, oy] = hm.origin_mm || [0, 0];
      const x = (xMm - ox) / hm.dx_mm;
      const y = (yMm - oy) / (hm.dy_mm || hm.dx_mm);
      let onCopper;
      if (typeof engine.copperMaskSample === 'function') {
        const sample = engine.copperMaskSample();
        if (sample) {
          const { width, height } = engine.viewport;
          if (width > 0 && height > 0) {
            const sx = Math.floor((px / width) * sample.width);
            const sy = Math.floor((py / height) * sample.height);
            onCopper = sx >= 0 && sy >= 0 && sx < sample.width && sy < sample.height
              && sample.data[((sy * sample.width + sx) << 2) + 3] > 100;
          } else {
            onCopper = false;
          }
        } else {
          onCopper = Number.isFinite(fieldArr[Math.floor(y) * hm.nx + Math.floor(x)]);
        }
      } else {
        const mask = engine.getCopperMask();
        if (mask) {
          if (typeof engine.isCopperAt === 'function') {
            onCopper = engine.isCopperAt(px, py);
          } else {
            const dpr = engine.viewport.dpr;
            const mx = Math.floor(px * dpr), my = Math.floor(py * dpr);
            const inMask = Boolean(mx >= 0 && my >= 0 && mx < mask.width && my < mask.height);
            const pixel = inMask ? (my * mask.width + mx) : -1;
            onCopper = inMask && engine.copperPixels()[4 * pixel + 3] > 100;
          }
        } else {
          onCopper = Number.isFinite(fieldArr[Math.floor(y) * hm.nx + Math.floor(x)]);
        }
      }
      if (onCopper && x >= 0 && y >= 0 && x < hm.nx && y < hm.ny) {
        const v = PcbCanvasEngine.sampleScalar(fieldArr, hm.nx, hm.ny, x - 0.5, y - 0.5);
        if (Number.isFinite(v)) val = v;
        if (Array.isArray(hm.jx_a_mm2) && Array.isArray(hm.jy_a_mm2) &&
            hm.jx_a_mm2.length === hm.nx * hm.ny && hm.jy_a_mm2.length === hm.nx * hm.ny) {
          const jx = PcbCanvasEngine.sampleScalar(hm.jx_a_mm2, hm.nx, hm.ny, x - 0.5, y - 0.5);
          const jy = PcbCanvasEngine.sampleScalar(hm.jy_a_mm2, hm.nx, hm.ny, x - 0.5, y - 0.5);
          if (Number.isFinite(jx) && Number.isFinite(jy) && Math.hypot(jx, jy) > 1e-9) {
            flowAngleDeg = Math.atan2(jy, jx) * (180 / Math.PI);
          }
        }
      }
    }
    const wantHit = !opts || opts.hitTest !== false;
    return {
      px, py, xMm, yMm, xMil: xMm * MIL_PER_MM, yMil: yMm * MIL_PER_MM,
      val, unit, flowAngleDeg, feature: wantHit ? engine.hitTestFeature(px, py) : null,
    };
  }

  function formatProbeValue(val, unit, digits) {
    if (val === null || val === undefined || !Number.isFinite(val)) return 'N/A';
    return val.toFixed(digits) + (unit ? (' ' + unit) : '');
  }

  function formatProbeCopyText(meas, opts) {
    if (!meas || !meas.a) return '';
    const isThermal = Boolean(opts && opts.variant === 'thermal');
    const digits = isThermal ? 1 : 2;
    const labelA = isThermal ? 'Tb(A)' : 'A';
    const labelB = isThermal ? 'Tb(B)' : 'B';
    const labelDelta = isThermal ? 'Delta Tb' : 'Delta';
    const a = meas.a;
    const lines = [
      labelA + ': ' + formatProbeValue(a.value, a.unit || meas.unit, digits) +
        ' @ (' + a.xMm.toFixed(2) + ', ' + a.yMm.toFixed(2) + ') mm' +
        ' / (' + a.xMil.toFixed(1) + ', ' + a.yMil.toFixed(1) + ') mil' +
        (a.snapLabel ? (' [' + a.snapLabel + ']') : ''),
    ];
    if (meas.b) {
      const b = meas.b;
      lines.push(
        labelB + ': ' + formatProbeValue(b.value, b.unit || meas.unit, digits) +
          ' @ (' + b.xMm.toFixed(2) + ', ' + b.yMm.toFixed(2) + ') mm' +
          ' / (' + b.xMil.toFixed(1) + ', ' + b.yMil.toFixed(1) + ') mil' +
          (b.snapLabel ? (' [' + b.snapLabel + ']') : ''),
      );
      if (meas.delta !== null && Number.isFinite(meas.delta)) {
        const sign = meas.delta > 0 ? '+' : '';
        lines.push(labelDelta + ': ' + sign + meas.delta.toFixed(digits) + (meas.unit ? (' ' + meas.unit) : ''));
      }
      lines.push(
        'dx: ' + meas.dxMm.toFixed(2) + ' mm (' + meas.dxMil.toFixed(1) + ' mil), ' +
        'dy: ' + meas.dyMm.toFixed(2) + ' mm (' + meas.dyMil.toFixed(1) + ' mil), ' +
        'd: ' + meas.dMm.toFixed(2) + ' mm (' + meas.dMil.toFixed(1) + ' mil)',
      );
    }
    return lines.join(' | ');
  }

  function renderProbeFooter(cfg) {
    const { container, metricsEl, hoverEl, measurement, variant } = cfg || {};
    if (!container || !metricsEl) return false;
    if (!measurement || !measurement.a) {
      container.hidden = true;
      delete container.dataset.copyText;
      if (hoverEl) hoverEl.hidden = false;
      return false;
    }
    const isThermal = variant === 'thermal';
    const digits = isThermal ? 1 : 2;
    const labelA = isThermal ? 'Tb(A)' : 'A';
    const labelB = isThermal ? 'Tb(B)' : 'B';
    const labelDelta = isThermal ? 'ΔTb' : 'Δ';

    const makeSpan = (text, cls, title) => {
      const sp = document.createElement('span');
      if (cls) sp.className = cls;
      if (title) sp.title = title;
      sp.textContent = text;
      return sp;
    };

    const nodes = [];
    const a = measurement.a;
    const crossLayer = Boolean(measurement.isCrossLayer || (a && measurement.b && a.layer && measurement.b.layer && a.layer !== measurement.b.layer));
    const aLayerTag = crossLayer && a.layer ? ('[' + a.layer + '] ') : '';
    const aValText = formatProbeValue(a.value, a.unit || measurement.unit, digits);
    const aCoord = '(' + a.xMm.toFixed(2) + ', ' + a.yMm.toFixed(2) + ')';
    nodes.push(makeSpan(
      labelA + ' ' + aLayerTag + aValText + ' ' + aCoord,
      'probe-seg probe-seg-a' + (a.value === null ? ' probe-val-na' : ''),
      a.snapLabel ? ('吸附: ' + a.snapLabel) : (a.layer ? ('层: ' + a.layer) : ''),
    ));

    if (!measurement.b) {
      nodes.push(makeSpan('点击设置 B 点', 'probe-seg probe-seg-hint', ''));
    } else {
      const b = measurement.b;
      const bLayerTag = crossLayer && b.layer ? ('[' + b.layer + '] ') : '';
      const bValText = formatProbeValue(b.value, b.unit || measurement.unit, digits);
      const bCoord = '(' + b.xMm.toFixed(2) + ', ' + b.yMm.toFixed(2) + ')';
      nodes.push(makeSpan(
        labelB + ' ' + bLayerTag + bValText + ' ' + bCoord,
        'probe-seg probe-seg-b' + (b.value === null ? ' probe-val-na' : ''),
        b.snapLabel ? ('吸附: ' + b.snapLabel) : (b.layer ? ('层: ' + b.layer) : ''),
      ));
      if (measurement.delta !== null && Number.isFinite(measurement.delta)) {
        const sign = measurement.delta > 0 ? '+' : '';
        nodes.push(makeSpan(
          labelDelta + ' ' + sign + measurement.delta.toFixed(digits) + (measurement.unit ? (' ' + measurement.unit) : ''),
          'probe-seg probe-seg-delta',
          '',
        ));
      }
      nodes.push(makeSpan(
        'dx ' + measurement.dxMm.toFixed(2) + ', dy ' + measurement.dyMm.toFixed(2) +
        ', d ' + measurement.dMm.toFixed(2) + ' mm (' + measurement.dMil.toFixed(1) + ' mil)',
        'probe-seg probe-seg-dist',
        '',
      ));
    }

    metricsEl.replaceChildren(...nodes);
    container.dataset.copyText = formatProbeCopyText(measurement, { variant });
    container.hidden = false;
    if (hoverEl) hoverEl.hidden = true;
    return true;
  }

  function syncProbeUiState(engine) {
    const eng = engine || getPcbCanvasEngine();
    const active = Boolean(eng && typeof eng.isProbeMode === 'function' && eng.isProbeMode());
    for (const id of ['btnCanvasProbe', 'btnStdCanvasProbe', 'thProbe']) {
      const btn = typeof $ === 'function' ? $(id) : null;
      if (btn) btn.setAttribute('aria-pressed', String(active));
    }
    for (const cid of ['heatmapCanvas', 'thCanvas']) {
      const cv = typeof $ === 'function' ? $(cid) : null;
      if (cv && cv.classList) {
        cv.classList.toggle('is-probe-mode', active);
        if (active) cv.style.cursor = 'crosshair';
      }
    }
    return active;
  }
