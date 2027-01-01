  // ===== 1:1 Physical Scale Preview & Auto-Adaptive Screen Calibration =====
  const AboutScalePreview = (() => {
    const Scene = AboutScalePreviewScene;
    const View = AboutScalePreviewView;
    const {
      MM_PER_INCH,
      DEFAULT_PPI,
      MIN_PPI,
      MAX_PPI,
      MIN_BOARD_MM,
      MAX_BOARD_MM,
      DEFAULT_EMPTY_W_MM,
      DEFAULT_EMPTY_H_MM,
      ISO_CARD_R_MM,
      CAL_STORAGE_KEY,
      CAL_META_STORAGE_KEY,
      CAL_REFS,
      formatPhysicalLength,
      normalizeUnitToken,
      convertToMm,
      convertFromMm,
      formatInUnit,
      parseDimensionInput,
      selectAutoCalibrationRef,
      classifyLayerRole,
      getSceneBbox,
      transformSceneForOrientation,
      extractPanelCutoutsFromScene,
      buildBlankVectorFrameScene,
      detectGndNetName,
      synthesizeFieldOverlay,
      runSelfTests,
    } = Scene;

    function createController() {
      const hasDom = typeof document !== 'undefined' && typeof document.getElementById === 'function';

      function loadSavedCalibration() {
        try {
          if (typeof localStorage === 'undefined') return null;
          const rawPpi = Number(localStorage.getItem(CAL_STORAGE_KEY));
          if (!Number.isFinite(rawPpi) || rawPpi < MIN_PPI || rawPpi > MAX_PPI) return null;
          let meta = null;
          const rawMeta = localStorage.getItem(CAL_META_STORAGE_KEY);
          if (rawMeta) {
            try { meta = JSON.parse(rawMeta); } catch (_e) { meta = null; }
          }
          return {
            ppi: rawPpi,
            dpr: meta && Number.isFinite(Number(meta.dpr)) ? Number(meta.dpr) : null,
            screenW: meta && Number.isFinite(Number(meta.screenW)) ? Number(meta.screenW) : null,
            screenH: meta && Number.isFinite(Number(meta.screenH)) ? Number(meta.screenH) : null,
          };
        } catch (_e) {
          return null;
        }
      }

      const savedCal = loadSavedCalibration();
      const curDpr = () => (typeof window !== 'undefined' && Number(window.devicePixelRatio)) || 1;
      const curScreenW = () => (typeof window !== 'undefined' && window.screen && Number(window.screen.width)) || 0;
      const curScreenH = () => (typeof window !== 'undefined' && window.screen && Number(window.screen.height)) || 0;

      const previewState = {
        mounted: false,
        busBound: false,
        preset: 'current',
        boardName: '未加载板卡',
        hasLiveBoard: false,
        rawW: DEFAULT_EMPTY_W_MM,
        rawH: DEFAULT_EMPTY_H_MM,
        rawBbox: [0, 0, DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM],
        rawScene: null,
        rawCutouts: [],
        isCustomDims: false,
        unit: 'mm',
        refOverlay: 'none',
        rotation: 0,
        viewSide: 'top',
        layer: 'base',
        ppi: savedCal ? savedCal.ppi : DEFAULT_PPI,
        isCalibrated: Boolean(savedCal),
        calibratedDpr: savedCal && savedCal.dpr ? savedCal.dpr : curDpr(),
        calibratedScreenW: savedCal && savedCal.screenW ? savedCal.screenW : curScreenW(),
        calibratedScreenH: savedCal && savedCal.screenH ? savedCal.screenH : curScreenH(),
        mockDprOverride: null,
        zoomDrifted: false,
        offsetX: 18,
        offsetY: 18,
        dragging: false,
        dragStartX: 0,
        dragStartY: 0,
        originStartX: 0,
        originStartY: 0,
        modalPpi: savedCal ? savedCal.ppi : DEFAULT_PPI,
        calMode: 'auto',
        effectiveCalRef: 'card_h',
        calEdgeDrag: null,
      };

      let pcbEngine = null;
      let fieldOverlayCache = { key: '', scene: null, spec: null };
      let fallbackFrameCache = { key: '', scene: null };
      let viewportRo = null;
      let calBodyRo = null;
      let dprMql = null;
      let dprMqlHandler = null;
      let listenersActive = false;
      let renderRafId = 0;
      let calRafId = 0;
      let openRenderRafId = 0;
      let openCalRafId = 0;

      function cancelRenderRafs() {
        if (typeof cancelAnimationFrame === 'function') {
          if (renderRafId) cancelAnimationFrame(renderRafId);
          if (openRenderRafId) cancelAnimationFrame(openRenderRafId);
        }
        renderRafId = 0;
        openRenderRafId = 0;
      }

      function cancelCalRafs() {
        if (typeof cancelAnimationFrame === 'function') {
          if (calRafId) cancelAnimationFrame(calRafId);
          if (openCalRafId) cancelAnimationFrame(openCalRafId);
        }
        calRafId = 0;
        openCalRafId = 0;
      }

      function scheduleRender() {
        if (!hasDom) return;
        if (typeof requestAnimationFrame !== 'function') {
          render();
          return;
        }
        if (renderRafId) return;
        renderRafId = requestAnimationFrame(() => {
          renderRafId = 0;
          render();
        });
      }

      function scheduleCalibrationView() {
        if (!hasDom) return;
        if (typeof requestAnimationFrame !== 'function') {
          updateCalibrationView();
          return;
        }
        if (calRafId) return;
        calRafId = requestAnimationFrame(() => {
          calRafId = 0;
          updateCalibrationView();
        });
      }

      function resolveLiveScene() {
        if (typeof currentPcbScene === 'function') {
          const cur = currentPcbScene();
          if (cur && typeof cur === 'object' && !cur.gridOnly) return cur;
        }
        if (typeof state !== 'undefined' && state && state.pcbScene && typeof state.pcbScene === 'object' && !state.pcbScene.gridOnly) {
          return state.pcbScene;
        }
        if (typeof window !== 'undefined' && window.state && window.state.pcbScene && typeof window.state.pcbScene === 'object') {
          return window.state.pcbScene;
        }
        return null;
      }

      function resolveLiveBoardName(sc) {
        if (typeof state !== 'undefined' && state && state.boardName && String(state.boardName).trim()) {
          return String(state.boardName).trim();
        }
        if (sc && sc.board_name && String(sc.board_name).trim()) {
          return String(sc.board_name).trim();
        }
        return '当前板卡';
      }

      function getEffectiveDpr() {
        if (previewState.mockDprOverride != null && Number.isFinite(Number(previewState.mockDprOverride))) {
          return Number(previewState.mockDprOverride);
        }
        return curDpr();
      }

      function pxPerMm() {
        return previewState.ppi / MM_PER_INCH;
      }

      function orientedDims() {
        return previewState.rotation === 90
          ? { w: previewState.rawH, h: previewState.rawW }
          : { w: previewState.rawW, h: previewState.rawH };
      }

      function getOrientedScene() {
        let base = previewState.rawScene;
        if (!base) {
          const lbl = previewState.isCustomDims ? '自定义尺寸' : '未加载板卡（示例尺寸）';
          const key = lbl + '|' + previewState.rawW + '|' + previewState.rawH;
          if (fallbackFrameCache.key !== key || !fallbackFrameCache.scene) {
            fallbackFrameCache = {
              key,
              scene: buildBlankVectorFrameScene(lbl, previewState.rawW, previewState.rawH),
            };
          }
          base = fallbackFrameCache.scene;
        }
        return transformSceneForOrientation(base, previewState.rotation, previewState.viewSide);
      }

      function ensurePcbEngine() {
        if (pcbEngine) {
          if (typeof state !== 'undefined' && state && state.edaLayerColors && typeof pcbEngine.setLayerColors === 'function') {
            pcbEngine.setLayerColors(state.edaLayerColors);
          }
          return pcbEngine;
        }
        const EngineCtor = (typeof PcbCanvasEngine !== 'undefined' && PcbCanvasEngine)
          || (typeof window !== 'undefined' && (window.PcbCanvasEngine || window.EprjPcbCanvasEngine))
          || (typeof globalThis !== 'undefined' && /** @type {Pick<Window, 'PcbCanvasEngine'>} */ (globalThis).PcbCanvasEngine)
          || null;
        if (!EngineCtor || typeof EngineCtor.create !== 'function') return null;
        pcbEngine = EngineCtor.create({ minScale: 0.25, maxScale: 140 });
        pcbEngine._drawRulers = function () {};
        if (typeof pcbEngine._computeLod === 'function') {
          const origComputeLod = pcbEngine._computeLod.bind(pcbEngine);
          pcbEngine._computeLod = function (cw, ch, nativeDpr) {
            const lod = origComputeLod(cw, ch, nativeDpr);
            if (!this._interacting && lod) {
              const hi = Math.max(1, Number(nativeDpr) || 1);
              lod.dpr = hi;
              lod.baseDpr = hi;
              lod.polyMinStepPx = Math.min(lod.polyMinStepPx, 0.45);
              lod.padRectThresholdPx = Math.min(lod.padRectThresholdPx, 1.8);
            }
            return lod;
          };
        }
        if (typeof state !== 'undefined' && state && state.edaLayerColors && typeof pcbEngine.setLayerColors === 'function') {
          pcbEngine.setLayerColors(state.edaLayerColors);
        }
        return pcbEngine;
      }

      function pickActiveCopperLayer(orientedScene) {
        const layers = (orientedScene && Array.isArray(orientedScene.layers)) ? orientedScene.layers : [];
        if (layers.length === 0) return previewState.viewSide === 'bottom' ? 'BottomLayer' : 'TopLayer';
        const wantRole = previewState.viewSide === 'bottom' ? 'bottom' : 'top';
        for (let i = 0; i < layers.length; i += 1) {
          if (layers[i] && classifyLayerRole(layers[i].name) === wantRole) {
            return layers[i].name;
          }
        }
        return previewState.viewSide === 'bottom'
          ? (layers[layers.length - 1].name || 'BottomLayer')
          : (layers[0].name || 'TopLayer');
      }

      function getCssVar(name, fallback) {
        if (!hasDom || typeof getComputedStyle !== 'function') return fallback;
        const v = getComputedStyle(document.documentElement).getPropertyValue(name);
        return v && v.trim() ? v.trim() : fallback;
      }

      function syncCanvasSize(canvas) {
        const parent = canvas.parentElement;
        const rect = parent ? parent.getBoundingClientRect() : { width: 300, height: 200 };
        const cw = Math.max(10, Math.floor(rect.width || 300));
        const ch = Math.max(10, Math.floor(rect.height || 200));
        const dpr = getEffectiveDpr();
        const pw = Math.max(1, Math.floor(cw * dpr));
        const ph = Math.max(1, Math.floor(ch * dpr));
        if (canvas.width !== pw || canvas.height !== ph) {
          canvas.width = pw;
          canvas.height = ph;
        }
        const ctx = canvas.getContext('2d');
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        return { ctx, cw, ch, dpr };
      }

      function worldToScreen(xMm, yMm) {
        const scale = pxPerMm();
        const { h } = orientedDims();
        return [previewState.offsetX + xMm * scale, previewState.offsetY + (h - yMm) * scale];
      }

      function screenToWorld(px, py) {
        const scale = pxPerMm();
        const { h } = orientedDims();
        return [(px - previewState.offsetX) / scale, h - (py - previewState.offsetY) / scale];
      }

      function drawRulers() {
        if (!hasDom) return;
        const { w: boardW, h: boardH } = orientedDims();
        View.drawRulers({
          topRulerCanvas: document.getElementById('topRulerCanvas'),
          leftRulerCanvas: document.getElementById('leftRulerCanvas'),
          syncCanvasSize,
          scale: pxPerMm(),
          boardW,
          boardH,
          offsetX: previewState.offsetX,
          offsetY: previewState.offsetY,
          getCssVar,
        });
      }

      function drawVectorFallbackScene(ctx, cw, ch, orientedScene, scale) {
        const { w: boardW, h: boardH } = orientedDims();
        View.drawVectorFallbackScene(ctx, cw, ch, orientedScene, scale, {
          boardW,
          boardH,
          offsetX: previewState.offsetX,
          offsetY: previewState.offsetY,
          layer: previewState.layer,
          viewSide: previewState.viewSide,
          worldToScreen,
          getCssVar,
        });
      }

      function drawPanelOpeningOverlay(ctx, scale, orientedScene) {
        const { w: boardW, h: boardH } = orientedDims();
        View.drawPanelOpeningOverlay(ctx, scale, orientedScene, {
          boardW,
          boardH,
          offsetX: previewState.offsetX,
          offsetY: previewState.offsetY,
          rawCutouts: previewState.rawCutouts,
          rawBbox: previewState.rawBbox,
          rotation: previewState.rotation,
          viewSide: previewState.viewSide,
          worldToScreen,
        });
      }

      function drawPhysicalReferenceOverlay(ctx, scale) {
        View.drawPhysicalReferenceOverlay(ctx, scale, {
          refOverlay: previewState.refOverlay,
          offsetX: previewState.offsetX,
          offsetY: previewState.offsetY,
        });
      }

      function updateOverflowBadge(elId, valId, mm) {
        if (!hasDom) return;
        const el = document.getElementById(elId);
        const valEl = document.getElementById(valId);
        if (!el || !valEl) return;
        if (mm > 0.05) {
          el.classList.add('visible');
          valEl.textContent = formatPhysicalLength(mm);
        } else {
          el.classList.remove('visible');
        }
      }

      let copySizeButton;
      let copySizeTimer;
      let copySizeRequest = 0;

      function syncInputsFromDims(commit = false) {
        if (!hasDom) return;
        if (copySizeButton) {
          copySizeRequest++;
          clearTimeout(copySizeTimer);
          copySizeButton.textContent = '复制尺寸';
          // The renderer supplies a placeholder rectangle when a scene has no usable bounds.
          const bounds = previewState.rawScene?.bbox_mm;
          const measured = previewState.hasLiveBoard && !previewState.rawScene?.gridOnly
            && Array.isArray(bounds) && bounds.length === 4 && bounds.every(v => Number.isFinite(Number(v)))
            && Number(bounds[2]) > Number(bounds[0]) && Number(bounds[3]) > Number(bounds[1]);
          copySizeButton.disabled = !previewState.isCustomDims && !measured;
        }
        const wEl = document.getElementById('inputWidthMm');
        const hEl = document.getElementById('inputHeightMm');
        const unitEl = document.getElementById('spUnitSelect');
        if (unitEl) unitEl.value = previewState.unit;
        if (wEl && (commit || document.activeElement !== wEl)) {
          wEl.value = formatInUnit(previewState.rawW, previewState.unit);
        }
        if (hEl && (commit || document.activeElement !== hEl)) {
          hEl.value = formatInUnit(previewState.rawH, previewState.unit);
        }
      }

      function updateDriftUI() {
        if (!hasDom) return;
        const calBadge = document.getElementById('calStatusBadge');
        const driftBtn = document.getElementById('btnDriftRecal');
        const curBtn = document.getElementById('btnPresetCurrent');
        if (calBadge) {
          calBadge.textContent = previewState.isCalibrated ? '已校准' : '未校准';
          calBadge.className = previewState.isCalibrated ? 'badge pass mono' : 'badge mono';
        }
        if (driftBtn) {
          driftBtn.hidden = !previewState.zoomDrifted;
        }
        if (curBtn) {
          curBtn.classList.toggle('active', !previewState.isCustomDims && previewState.hasLiveBoard);
        }
      }

      function checkZoomAndDprDrift() {
        if (!previewState.isCalibrated) {
          previewState.zoomDrifted = false;
          updateDriftUI();
          return false;
        }
        const dprNow = getEffectiveDpr();
        const swNow = curScreenW();
        const shNow = curScreenH();
        const vvScale = (typeof window !== 'undefined' && window.visualViewport && Number(window.visualViewport.scale)) || 1;
        const dprChanged = Math.abs(dprNow - previewState.calibratedDpr) > 0.008;
        const screenChanged = previewState.calibratedScreenW > 0 && swNow > 0
          && (swNow !== previewState.calibratedScreenW || shNow !== previewState.calibratedScreenH);
        const pinchChanged = Math.abs(vvScale - 1) > 0.02;
        previewState.zoomDrifted = Boolean(dprChanged || screenChanged || pinchChanged);
        updateDriftUI();
        return previewState.zoomDrifted;
      }

      function dimensionText(w, h) {
        const unit = previewState.unit;
        return formatInUnit(w, unit) + ' × ' + formatInUnit(h, unit) + ' ' + unit;
      }

      function render() {
        if (!hasDom) return;
        const previewCanvas = document.getElementById('previewCanvas');
        if (!previewCanvas) return;

        const parentRect = previewCanvas.parentElement
          ? previewCanvas.parentElement.getBoundingClientRect()
          : { width: 640, height: 420 };
        const cw = Math.max(40, Math.floor(parentRect.width || 640));
        const ch = Math.max(40, Math.floor(parentRect.height || 420));
        const scale = pxPerMm();
        const { w: boardW, h: boardH } = orientedDims();
        const orientedScene = getOrientedScene();
        const engine = ensurePcbEngine();

        if (engine && orientedScene) {
          const activeLayer = pickActiveCopperLayer(orientedScene);
          if (engine.getScene() !== orientedScene) {
            engine.setScene(orientedScene, { fit: false });
          }
          engine.setActiveLayer(activeLayer);

          if (previewState.layer === 'physics') {
            engine.setViewOptions({ profile: 'standard' });
            engine.clearHighlights();
            const fKey = ['physics', previewState.boardName, boardW, boardH, previewState.rotation, previewState.viewSide, activeLayer].join('|');
            if (fieldOverlayCache.key !== fKey || fieldOverlayCache.scene !== orientedScene) {
              fieldOverlayCache = { key: fKey, scene: orientedScene, spec: synthesizeFieldOverlay(orientedScene, activeLayer, 'physics') };
            }
            engine.setHeatmapOverlay(fieldOverlayCache.spec);
          } else if (previewState.layer === 'return') {
            const gndNet = detectGndNetName(orientedScene);
            engine.setViewOptions({
              profile: 'gnd_field',
              focusNet: gndNet,
              showReferenceTraces: true,
              showComponentOutlines: true,
            });
            const fKey = ['return', previewState.boardName, boardW, boardH, previewState.rotation, previewState.viewSide, activeLayer].join('|');
            if (fieldOverlayCache.key !== fKey || fieldOverlayCache.scene !== orientedScene) {
              fieldOverlayCache = { key: fKey, scene: orientedScene, spec: synthesizeFieldOverlay(orientedScene, activeLayer, 'return') };
            }
            engine.setHeatmapOverlay(fieldOverlayCache.spec);
          } else {
            engine.setViewOptions({ profile: 'standard' });
            engine.setHeatmapOverlay(null);
            engine.clearHighlights();
          }

          engine.viewport.width = cw;
          engine.viewport.height = ch;
          engine.cam.isFitted = false;
          engine.cam.scale = scale;
          engine.cam.offsetX = previewState.offsetX;
          engine.cam.offsetY = previewState.offsetY;

          engine.render(previewCanvas, {
            width: cw,
            height: ch,
            theme: {
              bg: getCssVar('--pcb-bg', 'rgb(20, 20, 20)'),
              grid: getCssVar('--pcb-grid', 'rgba(255, 255, 255, 0.08)'),
            },
          });
        } else {
          syncCanvasSize(previewCanvas);
          const ctx = previewCanvas.getContext('2d');
          drawVectorFallbackScene(ctx, cw, ch, orientedScene, scale);
        }

        const ctx = previewCanvas.getContext('2d');
        if (ctx) {
          const rx = previewCanvas.width / Math.max(1, cw);
          const ry = previewCanvas.height / Math.max(1, ch);
          ctx.save();
          ctx.setTransform(rx, 0, 0, ry, 0, 0);

          if (previewState.layer === 'panel') {
            drawPanelOpeningOverlay(ctx, scale, orientedScene);
          }
          drawPhysicalReferenceOverlay(ctx, scale);

          const bx0 = previewState.offsetX;
          const by0 = previewState.offsetY;
          const bwPx = boardW * scale;
          const bhPx = boardH * scale;
          const dimText = dimensionText(boardW, boardH);
          ctx.font = '11px Consolas, monospace';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          const dimCx = bx0 + Math.min(bwPx * 0.5, Math.max(24, (cw - bx0) * 0.5));
          const dimCy = by0 >= 18 ? (by0 - 10) : (by0 + Math.min(13, bhPx * 0.16));
          const dimTw = ctx.measureText(dimText).width;
          ctx.fillStyle = 'rgba(20, 24, 30, 0.84)';
          ctx.fillRect(dimCx - dimTw * 0.5 - 5, dimCy - 8, dimTw + 10, 16);
          ctx.strokeStyle = 'rgba(134, 214, 168, 0.45)';
          ctx.lineWidth = 1;
          ctx.strokeRect(dimCx - dimTw * 0.5 - 5, dimCy - 8, dimTw + 10, 16);
          ctx.fillStyle = 'rgba(242, 246, 252, 0.96)';
          ctx.fillText(dimText, dimCx, dimCy);
          ctx.restore();
        }

        drawRulers();

        const bwPx = boardW * scale;
        const bhPx = boardH * scale;
        const ovLeftMm = Math.max(0, -previewState.offsetX / scale);
        const ovTopMm = Math.max(0, -previewState.offsetY / scale);
        const ovRightMm = Math.max(0, (previewState.offsetX + bwPx - cw) / scale);
        const ovBottomMm = Math.max(0, (previewState.offsetY + bhPx - ch) / scale);

        updateOverflowBadge('ovLeft', 'ovLeftVal', ovLeftMm);
        updateOverflowBadge('ovTop', 'ovTopVal', ovTopMm);
        updateOverflowBadge('ovRight', 'ovRightVal', ovRightMm);
        updateOverflowBadge('ovBottom', 'ovBottomVal', ovBottomMm);

        const dimText = dimensionText(boardW, boardH);
        const titleEl = document.getElementById('boardTitleLabel');
        const badgeEl = document.getElementById('boardDimBadge');
        const ppiEl = document.getElementById('ppiReadout');
        const vpEl = document.getElementById('statusViewportSize');
        const ovSumEl = document.getElementById('statusOverflowSummary');
        const orientEl = document.getElementById('statusOrientationInfo');
        const cornerEl = document.getElementById('rulerCorner');

        if (titleEl) titleEl.textContent = previewState.boardName;
        if (badgeEl) badgeEl.textContent = dimText;
        if (ppiEl) ppiEl.textContent = previewState.ppi.toFixed(1) + ' PPI / ' + scale.toFixed(2) + ' px/mm';
        if (vpEl) {
          vpEl.textContent = '视窗 ' + dimensionText(cw / scale, ch / scale);
        }
        if (orientEl) {
          orientEl.textContent = previewState.rotation + '° · ' + (previewState.viewSide === 'bottom' ? '底视镜像' : '顶视');
        }
        if (cornerEl) {
          const maxVisMm = Math.max((cw - previewState.offsetX) / scale, (ch - previewState.offsetY) / scale);
          cornerEl.textContent = maxVisMm > 100 ? 'mm/cm' : 'mm';
        }

        const overflows = [];
        if (ovRightMm > 0.05) overflows.push('右 ' + formatPhysicalLength(ovRightMm));
        if (ovBottomMm > 0.05) overflows.push('下 ' + formatPhysicalLength(ovBottomMm));
        if (ovLeftMm > 0.05) overflows.push('左 ' + formatPhysicalLength(ovLeftMm));
        if (ovTopMm > 0.05) overflows.push('上 ' + formatPhysicalLength(ovTopMm));
        if (ovSumEl) ovSumEl.textContent = overflows.length ? overflows.join(' / ') : '无';
        updateDriftUI();
      }

      function updateCalibrationView() {
        if (!hasDom) return;
        const calBody = document.getElementById('calModalBody');
        const calStage = document.getElementById('calStage');
        const box = document.getElementById('bankCardBox');
        if (!calBody || !calStage || !box) return;

        const bodyRect = calBody.getBoundingClientRect();
        const stageRect = calStage.getBoundingClientRect();
        const winW = (typeof window !== 'undefined' && window.innerWidth) || 1024;
        const winH = (typeof window !== 'undefined' && window.innerHeight) || 768;

        const innerW = bodyRect.width > 40 ? (bodyRect.width - 24) : Math.min(656, Math.floor(winW * 0.95) - 24);
        const stageW = stageRect.width > 40 ? stageRect.width : innerW;
        const stageH = stageRect.height > 40 ? stageRect.height : Math.max(220, Math.min(410, Math.floor(winH * 0.53)));

        const autoKey = selectAutoCalibrationRef(innerW, stageW, stageH, previewState.modalPpi);
        const effKey = previewState.calMode === 'auto'
          ? autoKey
          : (CAL_REFS[previewState.calMode] ? previewState.calMode : autoKey);
        previewState.effectiveCalRef = effKey;
        const ref = CAL_REFS[effKey];

        const scale = previewState.modalPpi / MM_PER_INCH;
        const wPx = ref.wMm * scale;
        const hPx = ref.hMm * scale;

        box.classList.remove('is-card', 'is-coin', 'is-ruler');
        const topGraphic = document.getElementById('calRefGraphicTop');
        const dimLabel = document.getElementById('calRefDimText');
        const pxLabel = document.getElementById('calCardPxLabel');

        if (ref.shape === 'card_h' || ref.shape === 'card_v') {
          box.classList.add('is-card');
          box.style.borderRadius = (ISO_CARD_R_MM * scale).toFixed(1) + 'px';
          if (topGraphic) {
            topGraphic.className = 'sp-bank-chip';
            topGraphic.innerHTML = '';
            topGraphic.style.display = 'block';
            topGraphic.style.width = Math.max(16, 11.5 * scale).toFixed(1) + 'px';
            topGraphic.style.height = Math.max(12, 8.8 * scale).toFixed(1) + 'px';
          }
        } else if (ref.shape === 'coin') {
          box.classList.add('is-coin');
          box.style.borderRadius = '50%';
          if (topGraphic) {
            topGraphic.className = '';
            topGraphic.innerHTML = '';
            topGraphic.style.display = 'none';
          }
        } else {
          box.classList.add('is-ruler');
          box.style.borderRadius = '2px';
          if (topGraphic) {
            topGraphic.className = '';
            topGraphic.style.display = 'block';
            topGraphic.style.width = '100%';
            topGraphic.style.height = '26px';
            topGraphic.innerHTML = View.renderRulerTicksSvg(wPx, previewState.modalPpi);
          }
        }

        box.style.width = wPx.toFixed(1) + 'px';
        box.style.height = hPx.toFixed(1) + 'px';

        if (dimLabel) {
          dimLabel.textContent = ref.badgeText;
        }
        if (pxLabel) {
          pxLabel.textContent = ref.shape === 'coin'
            ? Math.round(wPx) + ' px'
            : Math.round(wPx) + ' × ' + Math.round(hPx) + ' px';
          pxLabel.style.display = (ref.shape === 'ruler' && hPx < 54) ? 'none' : 'block';
        }

        const autoBadge = document.getElementById('calAutoAdaptBadge');
        if (autoBadge) {
          autoBadge.textContent = previewState.calMode === 'auto'
            ? '自动适配：' + ref.label
            : '手动参照：' + ref.label;
        }
        const specLine = document.getElementById('calRefSpecText');
        if (specLine) {
          specLine.textContent = ref.specText;
        }
        const ppiLabel = document.getElementById('calModalPpiLabel');
        if (ppiLabel) {
          ppiLabel.textContent = previewState.modalPpi.toFixed(1) + ' PPI';
        }
        const slider = document.getElementById('calModalSlider');
        if (slider && document.activeElement !== slider) {
          slider.value = String(previewState.modalPpi);
        }
        const footDpr = document.getElementById('calFootDprInfo');
        if (footDpr) {
          footDpr.textContent = 'DPR ' + getEffectiveDpr().toFixed(2) + ' · ' + (previewState.modalPpi / MM_PER_INCH).toFixed(2) + ' px/mm';
        }

        document.querySelectorAll('#calModal [data-cal-mode]').forEach((btn) => {
          btn.classList.toggle('active', btn.getAttribute('data-cal-mode') === previewState.calMode);
        });
      }

      function syncFromLiveBoard(resetPan) {
        const liveScene = resolveLiveScene();
        if (liveScene) {
          const bbox = getSceneBbox(liveScene, DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM);
          const w = Number((bbox[2] - bbox[0]).toFixed(3));
          const h = Number((bbox[3] - bbox[1]).toFixed(3));
          previewState.hasLiveBoard = true;
          previewState.isCustomDims = false;
          previewState.preset = 'current';
          previewState.boardName = resolveLiveBoardName(liveScene);
          previewState.rawW = w;
          previewState.rawH = h;
          previewState.rawBbox = bbox;
          previewState.rawScene = liveScene;
          previewState.rawCutouts = extractPanelCutoutsFromScene(liveScene);
        } else {
          previewState.hasLiveBoard = false;
          if (!previewState.isCustomDims) {
            previewState.preset = 'current';
            previewState.boardName = '未加载板卡（示例尺寸）';
            previewState.rawW = DEFAULT_EMPTY_W_MM;
            previewState.rawH = DEFAULT_EMPTY_H_MM;
            previewState.rawBbox = [0, 0, DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM];
            previewState.rawScene = buildBlankVectorFrameScene('未加载板卡（示例尺寸）', DEFAULT_EMPTY_W_MM, DEFAULT_EMPTY_H_MM);
            previewState.rawCutouts = [];
          }
        }
        if (resetPan) {
          previewState.offsetX = 18;
          previewState.offsetY = 18;
        }
        fieldOverlayCache.key = '';
        fieldOverlayCache.scene = null;
        if (hasDom) {
          syncInputsFromDims();
          updateDriftUI();
          cancelRenderRafs();
          render();
        }
      }

      function setBoardPreset(key) {
        if (key === 'current' || !key) {
          previewState.isCustomDims = false;
          syncFromLiveBoard(true);
          if (!previewState.hasLiveBoard && typeof state !== 'undefined' && state && state.boardToken && typeof ensureBoardScene === 'function') {
            ensureBoardScene(state.boardToken);
          }
        }
      }

      function applyCustomDimensionsMm(wMm, hMm, nextUnit) {
        // Omitted axes retain the PCB measurement, even outside the manual input range.
        const dimension = (value, previous) => value == null ? previous :
          Number(AboutGeometryUtils.clampNum(Number(value) || previous, MIN_BOARD_MM, MAX_BOARD_MM).toFixed(3));
        if (nextUnit) {
          previewState.unit = normalizeUnitToken(nextUnit, previewState.unit);
        }
        previewState.isCustomDims = true;
        previewState.preset = 'custom';
        previewState.boardName = '自定义尺寸';
        previewState.rawW = dimension(wMm, previewState.rawW);
        previewState.rawH = dimension(hMm, previewState.rawH);
        previewState.rawBbox = [0, 0, previewState.rawW, previewState.rawH];
        previewState.rawScene = buildBlankVectorFrameScene('自定义尺寸', previewState.rawW, previewState.rawH);
        previewState.rawCutouts = [];
        fieldOverlayCache.key = '';
        fieldOverlayCache.scene = null;

        if (hasDom) {
          syncInputsFromDims(true);
          updateDriftUI();
          cancelRenderRafs();
          render();
        }
      }

      function handleDimInputCommit(which) {
        if (!hasDom) return;
        const wEl = document.getElementById('inputWidthMm');
        const hEl = document.getElementById('inputHeightMm');
        if (!wEl || !hEl) return;
        const rawText = which === 'h' ? hEl.value : wEl.value;
        const parsed = parseDimensionInput(rawText, previewState.unit);
        if (!parsed) {
          syncInputsFromDims(true);
          return;
        }
        if (parsed.kind === 'pair') {
          applyCustomDimensionsMm(parsed.wMm, parsed.hMm, parsed.explicitUnit ? parsed.unit : previewState.unit);
          return;
        }
        // A suffix converts this entry only. The selector controls the display unit.
        applyCustomDimensionsMm(which === 'w' ? parsed.mm : null, which === 'h' ? parsed.mm : null);
      }

      function unbindDprWatcher() {
        if (dprMql && dprMqlHandler) {
          try { dprMql.removeEventListener('change', dprMqlHandler); } catch (_e) {}
        }
        dprMql = null;
        dprMqlHandler = null;
      }

      function bindDprWatcher() {
        if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
        unbindDprWatcher();
        const dpr = curDpr();
        dprMql = window.matchMedia('(resolution: ' + dpr + 'dppx)');
        dprMqlHandler = () => {
          checkZoomAndDprDrift();
          if (listenersActive) bindDprWatcher();
          scheduleRender();
        };
        try { dprMql.addEventListener('change', dprMqlHandler); } catch (_e) {}
      }

      function onViewportResized() {
        checkZoomAndDprDrift();
        const backdrop = hasDom && document.getElementById('scalePreviewBackdrop');
        if (backdrop && backdrop.classList.contains('open')) scheduleRender();
        const calModal = hasDom && document.getElementById('calModal');
        if (calModal && calModal.classList.contains('open')) scheduleCalibrationView();
      }

      function attachActiveListeners() {
        if (!hasDom || listenersActive) return;
        listenersActive = true;
        if (typeof window !== 'undefined') {
          window.addEventListener('resize', onViewportResized);
          if (window.visualViewport) {
            window.visualViewport.addEventListener('resize', onViewportResized);
          }
        }
        if (typeof ResizeObserver !== 'undefined') {
          const canvasWrap = document.getElementById('canvasWrap');
          const calBody = document.getElementById('calModalBody');
          const calStage = document.getElementById('calStage');
          if (viewportRo) viewportRo.disconnect();
          if (canvasWrap) {
            viewportRo = new ResizeObserver(() => {
              const bd = document.getElementById('scalePreviewBackdrop');
              if (bd && bd.classList.contains('open')) scheduleRender();
            });
            viewportRo.observe(canvasWrap);
          }
          if (calBodyRo) calBodyRo.disconnect();
          if (calBody || calStage) {
            calBodyRo = new ResizeObserver(() => {
              const cm = document.getElementById('calModal');
              if (cm && cm.classList.contains('open')) scheduleCalibrationView();
            });
            if (calBody) calBodyRo.observe(calBody);
            if (calStage) calBodyRo.observe(calStage);
          }
        }
        bindDprWatcher();
      }

      function teardownActiveListeners() {
        cancelRenderRafs();
        cancelCalRafs();
        previewState.dragging = false;
        previewState.calEdgeDrag = null;
        if (pcbEngine) pcbEngine._interacting = false;
        if (hasDom) {
          const canvasWrap = document.getElementById('canvasWrap');
          if (canvasWrap) canvasWrap.classList.remove('is-dragging');
        }
        if (viewportRo) {
          viewportRo.disconnect();
          viewportRo = null;
        }
        if (calBodyRo) {
          calBodyRo.disconnect();
          calBodyRo = null;
        }
        unbindDprWatcher();
        if (listenersActive && typeof window !== 'undefined') {
          window.removeEventListener('resize', onViewportResized);
          if (window.visualViewport) {
            window.visualViewport.removeEventListener('resize', onViewportResized);
          }
        }
        listenersActive = false;
      }

      function bindHostBus() {
        if (previewState.busBound) return;
        if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
          previewState.busBound = true;
          Bus.on('pcb-scene-ready', () => {
            if (!previewState.isCustomDims) {
              syncFromLiveBoard(false);
            }
          });
          Bus.on('context', () => {
            if (!previewState.isCustomDims) {
              syncFromLiveBoard(false);
            }
          });
          Bus.on('theme', () => {
            const bd = hasDom && document.getElementById('scalePreviewBackdrop');
            if (bd && bd.classList.contains('open')) scheduleRender();
          });
        }
      }

      function openScalePreview(opts, opener) {
        mount();
        if (!hasDom) return;
        if (opts && opts.widthMm && opts.heightMm) {
          applyCustomDimensionsMm(opts.widthMm, opts.heightMm, opts.unit || previewState.unit);
        } else if (!previewState.isCustomDims || resolveLiveScene()) {
          syncFromLiveBoard(true);
          if (!previewState.hasLiveBoard && typeof state !== 'undefined' && state && state.boardToken && typeof ensureBoardScene === 'function') {
            ensureBoardScene(state.boardToken);
          }
        }
        checkZoomAndDprDrift();
        const backdrop = document.getElementById('scalePreviewBackdrop');
        if (backdrop) {
          AboutModal.open(backdrop, opener);
        }
        attachActiveListeners();
        cancelRenderRafs();
        render();
        if (typeof requestAnimationFrame === 'function') {
          openRenderRafId = requestAnimationFrame(() => {
            openRenderRafId = 0;
            render();
          });
        }
      }

      function closeScalePreview() {
        if (!hasDom) return;
        AboutModal.close(document.getElementById('calModal'));
        AboutModal.close(document.getElementById('scalePreviewBackdrop'));
        teardownActiveListeners();
        if (pcbEngine && typeof pcbEngine.releaseBuffers === 'function') {
          pcbEngine.releaseBuffers();
        }
      }

      function openCalibrationModal(opener) {
        mount();
        if (!hasDom) return;
        previewState.modalPpi = previewState.ppi;
        const calModal = document.getElementById('calModal');
        if (!calModal) return;
        AboutModal.open(calModal, opener);
        attachActiveListeners();
        cancelCalRafs();
        updateCalibrationView();
        if (typeof requestAnimationFrame === 'function') {
          openCalRafId = requestAnimationFrame(() => {
            openCalRafId = 0;
            updateCalibrationView();
          });
        }
      }

      function closeCalibrationModal() {
        if (!hasDom) return;
        cancelCalRafs();
        previewState.calEdgeDrag = null;
        AboutModal.close(document.getElementById('calModal'));
        const backdrop = document.getElementById('scalePreviewBackdrop');
        if (!backdrop || !backdrop.classList.contains('open')) {
          teardownActiveListeners();
        }
      }

      function applyCalibration(nextPpi) {
        const val = AboutGeometryUtils.clampNum(
          Number(nextPpi != null ? nextPpi : previewState.modalPpi) || DEFAULT_PPI,
          MIN_PPI,
          MAX_PPI
        );
        previewState.ppi = Number(val.toFixed(2));
        previewState.modalPpi = previewState.ppi;
        previewState.isCalibrated = true;
        previewState.calibratedDpr = getEffectiveDpr();
        previewState.calibratedScreenW = curScreenW();
        previewState.calibratedScreenH = curScreenH();
        previewState.zoomDrifted = false;

        try {
          if (typeof localStorage !== 'undefined') {
            localStorage.setItem(CAL_STORAGE_KEY, String(previewState.ppi));
            localStorage.setItem(CAL_META_STORAGE_KEY, JSON.stringify({
              ppi: previewState.ppi,
              dpr: previewState.calibratedDpr,
              screenW: previewState.calibratedScreenW,
              screenH: previewState.calibratedScreenH,
              ts: Date.now(),
            }));
          }
        } catch (_e) {}

        if (hasDom) {
          const ppiSlider = document.getElementById('ppiSlider');
          if (ppiSlider) ppiSlider.value = String(previewState.ppi);
          updateDriftUI();
          closeCalibrationModal();
          cancelRenderRafs();
          render();
        }
      }

      function resetCalibration() {
        previewState.ppi = DEFAULT_PPI;
        previewState.modalPpi = DEFAULT_PPI;
        previewState.isCalibrated = false;
        previewState.zoomDrifted = false;
        try {
          if (typeof localStorage !== 'undefined') {
            localStorage.removeItem(CAL_STORAGE_KEY);
            localStorage.removeItem(CAL_META_STORAGE_KEY);
          }
        } catch (_e) {}
        if (hasDom) {
          const ppiSlider = document.getElementById('ppiSlider');
          if (ppiSlider) ppiSlider.value = String(DEFAULT_PPI);
          cancelCalRafs();
          cancelRenderRafs();
          updateCalibrationView();
          updateDriftUI();
          render();
        }
      }

      function bindOpenTrigger() {
        if (!hasDom) return;
        const openBtn = document.getElementById('btnOpenScalePreview');
        if (openBtn && !openBtn.dataset.eprjScaleBound) {
          openBtn.dataset.eprjScaleBound = '1';
          openBtn.addEventListener('click', (ev) => {
            ev.preventDefault();
            ev.stopImmediatePropagation();
            openScalePreview(undefined, ev.currentTarget);
          }, true);
        }
      }

      function mount() {
        if (!hasDom) return api;
        bindHostBus();
        bindOpenTrigger();

        if (previewState.mounted && document.getElementById('scalePreviewBackdrop') && document.getElementById('btnPresetCurrent')) {
          return api;
        }

        teardownActiveListeners();

        let styleEl = document.getElementById('eprj-scale-preview-styles');
        if (!styleEl) {
          styleEl = document.createElement('style');
          styleEl.id = 'eprj-scale-preview-styles';
          styleEl.textContent = View.MODULE_CSS;
          document.head.appendChild(styleEl);
        }

        const freshBackdrop = document.createElement('dialog');
        freshBackdrop.id = 'scalePreviewBackdrop';
        freshBackdrop.className = 'jlc-rules-backdrop';
        freshBackdrop.setAttribute('role', 'dialog');
        freshBackdrop.setAttribute('aria-modal', 'true');
        freshBackdrop.setAttribute('aria-label', '真实尺寸预览');
        freshBackdrop.innerHTML = View.buildScalePreviewHtml();

        const oldBackdrop = document.getElementById('scalePreviewBackdrop');
        const wasOpen = Boolean(oldBackdrop && oldBackdrop.classList.contains('open'));
        if (oldBackdrop) oldBackdrop.remove();
        document.body.appendChild(freshBackdrop);
        AboutModal.configure(freshBackdrop, 'btnCloseScalePreview', 'btnOpenScalePreview', closeScalePreview, { maximizable: true });

        const freshCalModal = document.createElement('dialog');
        freshCalModal.id = 'calModal';
        freshCalModal.className = 'jlc-rules-backdrop';
        freshCalModal.setAttribute('role', 'dialog');
        freshCalModal.setAttribute('aria-modal', 'true');
        freshCalModal.setAttribute('aria-labelledby', 'calModalTitle');
        freshCalModal.innerHTML = View.buildCalModalHtml();

        const oldCal = document.getElementById('calModal');
        const calWasOpen = Boolean(oldCal && oldCal.classList.contains('open'));
        if (oldCal) oldCal.remove();
        document.body.appendChild(freshCalModal);
        AboutModal.configure(freshCalModal, 'btnCloseCal', 'btnOpenCal', closeCalibrationModal);

        document.getElementById('btnCloseScalePreview').addEventListener('click', closeScalePreview);
        freshBackdrop.addEventListener('click', (ev) => {
          if (ev.target === freshBackdrop) closeScalePreview();
        });
        document.getElementById('btnResetOrigin').addEventListener('click', () => {
          previewState.offsetX = 18;
          previewState.offsetY = 18;
          cancelRenderRafs();
          render();
        });

        document.getElementById('btnPresetCurrent').addEventListener('click', () => {
          setBoardPreset('current');
        });

        const wInput = document.getElementById('inputWidthMm');
        const hInput = document.getElementById('inputHeightMm');
        const unitSelect = document.getElementById('spUnitSelect');
        copySizeButton = freshBackdrop.querySelector('[data-sp-copy-size]');
        copySizeButton.addEventListener('click', async () => {
          const { rawW, rawH, unit } = previewState;
          const size = formatInUnit(rawW, unit) + ' × ' + formatInUnit(rawH, unit) + ' ' + unit;
          const request = ++copySizeRequest;
          clearTimeout(copySizeTimer);
          const copied = await copyTextToClipboard(size, { skipWatermark: true, source: 'board_dimensions' });
          if (request !== copySizeRequest) return;
          copySizeButton.textContent = copied ? '已复制' : '复制失败';
          copySizeTimer = setTimeout(() => { copySizeButton.textContent = '复制尺寸'; }, 1600);
        });

        for (const input of [wInput, hInput]) {
          input.addEventListener('change', () => handleDimInputCommit(input === wInput ? 'w' : 'h'));
          input.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter' && !ev.isComposing) {
              ev.preventDefault();
              // Blurring dispatches change, so a rounded display is never committed twice.
              input.blur();
              input.focus({ preventScroll: true });
            }
          });
        }
        const onPairPaste = (ev) => {
          const pasted = ev.clipboardData && ev.clipboardData.getData('text');
          const parsed = parseDimensionInput(pasted, previewState.unit);
          if (parsed && parsed.kind === 'pair') {
            ev.preventDefault();
            applyCustomDimensionsMm(parsed.wMm, parsed.hMm, parsed.explicitUnit ? parsed.unit : previewState.unit);
          }
        };
        wInput.addEventListener('paste', onPairPaste);
        hInput.addEventListener('paste', onPairPaste);

        unitSelect.addEventListener('change', () => {
          previewState.unit = normalizeUnitToken(unitSelect.value, 'mm');
          syncInputsFromDims();
          scheduleRender();
        });

        const refSelect = document.getElementById('spRefOverlaySelect');
        refSelect.addEventListener('change', () => {
          previewState.refOverlay = refSelect.value || 'none';
          cancelRenderRafs();
          render();
        });

        freshBackdrop.querySelectorAll('[data-rot]').forEach((btn) => {
          btn.addEventListener('click', () => {
            previewState.rotation = Number(btn.getAttribute('data-rot')) === 90 ? 90 : 0;
            freshBackdrop.querySelectorAll('[data-rot]').forEach((b) => b.classList.toggle('active', b === btn));
            cancelRenderRafs();
            render();
          });
        });

        freshBackdrop.querySelectorAll('[data-side]').forEach((btn) => {
          btn.addEventListener('click', () => {
            previewState.viewSide = btn.getAttribute('data-side') === 'bottom' ? 'bottom' : 'top';
            freshBackdrop.querySelectorAll('[data-side]').forEach((b) => b.classList.toggle('active', b === btn));
            cancelRenderRafs();
            render();
          });
        });

        freshBackdrop.querySelectorAll('[data-layer]').forEach((btn) => {
          btn.addEventListener('click', () => {
            previewState.layer = btn.getAttribute('data-layer') || 'base';
            freshBackdrop.querySelectorAll('[data-layer]').forEach((b) => b.classList.toggle('active', b === btn));
            cancelRenderRafs();
            render();
          });
        });

        const ppiSlider = document.getElementById('ppiSlider');
        ppiSlider.value = String(previewState.ppi);
        ppiSlider.addEventListener('input', () => {
          previewState.ppi = Number(ppiSlider.value) || DEFAULT_PPI;
          scheduleRender();
        });
        ppiSlider.addEventListener('change', () => {
          previewState.ppi = Number(ppiSlider.value) || DEFAULT_PPI;
          cancelRenderRafs();
          render();
        });

        document.getElementById('btnOpenCal').addEventListener('click', (ev) => openCalibrationModal(ev.currentTarget));
        document.getElementById('btnDriftRecal').addEventListener('click', (ev) => openCalibrationModal(ev.currentTarget));
        document.getElementById('btnResetPpi').addEventListener('click', resetCalibration);

        const canvasWrap = document.getElementById('canvasWrap');
        const previewCanvas = document.getElementById('previewCanvas');
        if (typeof globalThis !== 'undefined' && globalThis.EDS && typeof globalThis.EDS.attachCanvasSemantics === 'function') {
          globalThis.EDS.attachCanvasSemantics(document.getElementById('topRulerCanvas'), { label: '顶部毫米标尺', focusable: false });
          globalThis.EDS.attachCanvasSemantics(document.getElementById('leftRulerCanvas'), { label: '左侧毫米标尺', focusable: false });
          globalThis.EDS.attachCanvasSemantics(previewCanvas, { label: '1:1 物理尺寸 PCB 预览画布', focusable: true });
        }

        canvasWrap.addEventListener('pointerdown', (ev) => {
          if (ev.button !== 0 && ev.button !== 1 && ev.pointerType === 'mouse') return;
          previewState.dragging = true;
          previewState.dragStartX = ev.clientX;
          previewState.dragStartY = ev.clientY;
          previewState.originStartX = previewState.offsetX;
          previewState.originStartY = previewState.offsetY;
          canvasWrap.classList.add('is-dragging');
          if (pcbEngine) pcbEngine._interacting = true;
          try { canvasWrap.setPointerCapture(ev.pointerId); } catch (_e) {}
        });

        canvasWrap.addEventListener('pointermove', (ev) => {
          const rect = previewCanvas.getBoundingClientRect();
          const [wx, wy] = screenToWorld(ev.clientX - rect.left, ev.clientY - rect.top);
          const coordEl = document.getElementById('statusCursorCoord');
          if (coordEl) {
            coordEl.textContent = 'X ' + formatPhysicalLength(wx) + '  Y ' + formatPhysicalLength(wy);
          }
          if (!previewState.dragging) return;
          previewState.offsetX = previewState.originStartX + (ev.clientX - previewState.dragStartX);
          previewState.offsetY = previewState.originStartY + (ev.clientY - previewState.dragStartY);
          scheduleRender();
        });

        const stopPan = (ev) => {
          if (!previewState.dragging) return;
          previewState.dragging = false;
          canvasWrap.classList.remove('is-dragging');
          if (pcbEngine) pcbEngine._interacting = false;
          try { canvasWrap.releasePointerCapture(ev.pointerId); } catch (_e) {}
          cancelRenderRafs();
          render();
        };
        canvasWrap.addEventListener('pointerup', stopPan);
        canvasWrap.addEventListener('pointercancel', stopPan);
        canvasWrap.addEventListener('dblclick', () => {
          previewState.offsetX = 18;
          previewState.offsetY = 18;
          cancelRenderRafs();
          render();
        });

        document.getElementById('btnCloseCal').addEventListener('click', closeCalibrationModal);
        document.getElementById('btnCancelCal').addEventListener('click', closeCalibrationModal);
        freshCalModal.addEventListener('click', (ev) => {
          if (ev.target === freshCalModal) closeCalibrationModal();
        });

        freshCalModal.querySelectorAll('[data-cal-mode]').forEach((btn) => {
          btn.addEventListener('click', () => {
            previewState.calMode = btn.getAttribute('data-cal-mode') || 'auto';
            cancelCalRafs();
            updateCalibrationView();
          });
        });

        const calModalSlider = document.getElementById('calModalSlider');
        calModalSlider.addEventListener('input', () => {
          previewState.modalPpi = AboutGeometryUtils.clampNum(Number(calModalSlider.value) || DEFAULT_PPI, MIN_PPI, MAX_PPI);
          scheduleCalibrationView();
        });
        calModalSlider.addEventListener('change', () => {
          previewState.modalPpi = AboutGeometryUtils.clampNum(Number(calModalSlider.value) || DEFAULT_PPI, MIN_PPI, MAX_PPI);
          cancelCalRafs();
          updateCalibrationView();
        });

        document.getElementById('btnResetCalModal').addEventListener('click', () => {
          previewState.modalPpi = DEFAULT_PPI;
          calModalSlider.value = String(DEFAULT_PPI);
          cancelCalRafs();
          updateCalibrationView();
        });

        document.getElementById('btnApplyCal').addEventListener('click', () => {
          applyCalibration(previewState.modalPpi);
        });

        const bankCardBox = document.getElementById('bankCardBox');
        const calStage = document.getElementById('calStage');

        bankCardBox.addEventListener('pointerdown', (ev) => {
          const handle = ev.target instanceof Element ? ev.target.closest('[data-cal-drag]') : null;
          const boxRect = bankCardBox.getBoundingClientRect();
          let axis = handle ? handle.getAttribute('data-cal-drag') : null;
          if (!axis) {
            const nearRight = Math.abs(ev.clientX - boxRect.right) <= 16;
            const nearBottom = Math.abs(ev.clientY - boxRect.bottom) <= 16;
            if (nearRight && nearBottom) axis = 'corner';
            else if (nearRight) axis = 'right';
            else if (nearBottom) axis = 'bottom';
            else return;
          }
          ev.preventDefault();
          ev.stopPropagation();
          const stageRect = calStage.getBoundingClientRect();
          previewState.calEdgeDrag = {
            pointerId: ev.pointerId,
            axis,
            refKey: previewState.effectiveCalRef,
            centerX: stageRect.left + stageRect.width * 0.5,
            centerY: stageRect.top + stageRect.height * 0.5,
            offsetRight: ev.clientX - boxRect.right,
            offsetBottom: ev.clientY - boxRect.bottom,
          };
          try { bankCardBox.setPointerCapture(ev.pointerId); } catch (_e) {}
        });

        bankCardBox.addEventListener('pointermove', (ev) => {
          const drag = previewState.calEdgeDrag;
          if (!drag) return;
          ev.preventDefault();
          const ref = CAL_REFS[drag.refKey] || CAL_REFS.card_h;
          let nextPpi = previewState.modalPpi;
          if (drag.axis === 'right') {
            const halfW = Math.max(20, (ev.clientX - drag.offsetRight) - drag.centerX);
            nextPpi = ((halfW * 2) / ref.wMm) * MM_PER_INCH;
          } else if (drag.axis === 'bottom') {
            const halfH = Math.max(20, (ev.clientY - drag.offsetBottom) - drag.centerY);
            nextPpi = ((halfH * 2) / ref.hMm) * MM_PER_INCH;
          } else {
            const halfW = Math.max(20, (ev.clientX - drag.offsetRight) - drag.centerX);
            const halfH = Math.max(20, (ev.clientY - drag.offsetBottom) - drag.centerY);
            const ppiX = ((halfW * 2) / ref.wMm) * MM_PER_INCH;
            const ppiY = ((halfH * 2) / ref.hMm) * MM_PER_INCH;
            nextPpi = (ppiX + ppiY) * 0.5;
          }
          previewState.modalPpi = AboutGeometryUtils.clampNum(Number(nextPpi.toFixed(1)), MIN_PPI, MAX_PPI);
          scheduleCalibrationView();
        });

        const stopCalEdgeDrag = (ev) => {
          if (!previewState.calEdgeDrag) return;
          try { bankCardBox.releasePointerCapture(ev.pointerId); } catch (_e) {}
          previewState.calEdgeDrag = null;
          cancelCalRafs();
          updateCalibrationView();
        };
        bankCardBox.addEventListener('pointerup', stopCalEdgeDrag);
        bankCardBox.addEventListener('pointercancel', stopCalEdgeDrag);

        previewState.mounted = true;
        if (wasOpen) AboutModal.open(freshBackdrop);
        if (calWasOpen) AboutModal.open(freshCalModal);
        if (wasOpen || calWasOpen) {
          attachActiveListeners();
        }
        syncFromLiveBoard(true);
        checkZoomAndDprDrift();
        return api;
      }

      const api = {
        mount,
        init: mount,
        bind: mount,
        open: openScalePreview,
        close: closeScalePreview,
        openCalibration: openCalibrationModal,
        closeCalibration: closeCalibrationModal,
        applyCalibration,
        resetCalibration,
        setBoardPreset,
        setCustomDimensionsMm: applyCustomDimensionsMm,
        setUnit(u) {
          previewState.unit = normalizeUnitToken(u, 'mm');
          syncInputsFromDims();
          if (hasDom) scheduleRender();
        },
        setRotation(deg) {
          previewState.rotation = Number(deg) === 90 ? 90 : 0;
          if (hasDom) {
            document.querySelectorAll('#scalePreviewBackdrop [data-rot]').forEach((b) => {
              b.classList.toggle('active', Number(b.getAttribute('data-rot')) === previewState.rotation);
            });
            cancelRenderRafs();
            render();
          }
        },
        setViewSide(side) {
          previewState.viewSide = side === 'bottom' ? 'bottom' : 'top';
          if (hasDom) {
            document.querySelectorAll('#scalePreviewBackdrop [data-side]').forEach((b) => {
              b.classList.toggle('active', b.getAttribute('data-side') === previewState.viewSide);
            });
            cancelRenderRafs();
            render();
          }
        },
        setLayer(layer) {
          previewState.layer = layer || 'base';
          if (hasDom) {
            document.querySelectorAll('#scalePreviewBackdrop [data-layer]').forEach((b) => {
              b.classList.toggle('active', b.getAttribute('data-layer') === previewState.layer);
            });
            cancelRenderRafs();
            render();
          }
        },
        setReferenceOverlay(refKey) {
          previewState.refOverlay = refKey || 'none';
          if (hasDom) {
            const sel = document.getElementById('spRefOverlaySelect');
            if (sel) sel.value = previewState.refOverlay;
            cancelRenderRafs();
            render();
          }
        },
        simulateDprChange(mockDpr) {
          previewState.mockDprOverride = mockDpr;
          const drifted = checkZoomAndDprDrift();
          cancelRenderRafs();
          render();
          return drifted;
        },
        refresh() {
          if (!previewState.isCustomDims) {
            syncFromLiveBoard(false);
          } else {
            cancelRenderRafs();
            render();
          }
        },
        getState() {
          return Object.assign({}, previewState, {
            orientedW: orientedDims().w,
            orientedH: orientedDims().h,
            pxPerMm: pxPerMm(),
            hasPcbCanvasEngine: Boolean(ensurePcbEngine()),
          });
        },
        formatPhysicalLength,
        parseDimensionInput,
        convertToMm,
        convertFromMm,
        formatInUnit,
        selectAutoCalibrationRef,
        transformSceneForOrientation,
        extractPanelCutoutsFromScene,
        runSelfTests,
      };

      if (hasDom) {
        if (document.readyState === 'loading') {
          document.addEventListener('DOMContentLoaded', () => mount());
        } else {
          mount();
        }
      }

      return api;
    }

    return createController();
  })();
