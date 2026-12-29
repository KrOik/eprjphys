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
    engine.setScene(scene, { fit: !geometry || geometry !== viewportGeometry });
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
    state.edaLayerColors = result;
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
        state.pcbScene = res.scene;
        state.pcbSceneToken = key;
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

  function samplePcbViewport(pr, ev, opts) {
    if (!pr) return null;
    const rect = pr.canvas.getBoundingClientRect();
    const px = ev.clientX - rect.left, py = ev.clientY - rect.top;
    const { engine, hm, fieldArr, unit } = pr;
    const [xMm, yMm] = engine.screenToWorld(px, py);
    let val = null;
    if (hm && fieldArr) {
      const [ox, oy] = hm.origin_mm || [0, 0];
      const x = (xMm - ox) / hm.dx_mm;
      const y = (yMm - oy) / (hm.dy_mm || hm.dx_mm);
      const mask = engine.getCopperMask();
      let onCopper;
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
      if (onCopper && x >= 0 && y >= 0 && x < hm.nx && y < hm.ny) {
        const v = PcbCanvasEngine.sampleScalar(fieldArr, hm.nx, hm.ny, x - 0.5, y - 0.5);
        if (Number.isFinite(v)) val = v;
      }
    }
    const wantHit = !opts || opts.hitTest !== false;
    return {
      px, py, xMm, yMm, xMil: xMm * MIL_PER_MM, yMil: yMm * MIL_PER_MM,
      val, unit, feature: wantHit ? engine.hitTestFeature(px, py) : null,
    };
  }
