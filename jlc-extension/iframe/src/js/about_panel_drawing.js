  // ===== 2D Top/Bottom Panel Planar Drawing Export Modal =====
  const AboutPanelDrawing = (() => {
    const FORMATS = AboutPanelDrawingCutouts.FORMATS;
    const CAT_NAMES = AboutPanelDrawingCutouts.CAT_NAMES;
    const SHAPE_OPTIONS = AboutPanelDrawingCutouts.SHAPE_OPTIONS;
    const SHAPE_NAMES = AboutPanelDrawingCutouts.SHAPE_NAMES;

    const moduleState = {
      initialized: false,
      customBoardSource: null,
      edaAttrByRef: Object.create(null),
      edaProbeInFlight: false,
      edaProbeGen: 0,
      boardSig: '',
      lastSceneRef: null,
      lastBoardToken: '',
      boardModel: null,
      side: 'top',
      origin: 'bottom-left',
      toleranceMm: 0.2,
      clearanceHeightMm: 2.0,
      format: 'DXF',
      wireframeExpanded: true,
      enabledCats: {
        button: true,
        led: true,
        switch: true,
        connector: true,
        hole: true,
      },
      rowOverrides: Object.create(null),
      overridesRev: 0,
    };

    let renderRafId = 0;
    /** @type {ReturnType<typeof setTimeout> | 0} */
    let heightDebounceTimer = 0;
    let lastTableGeom = null;
    let lastWireframeGeom = null;
    let panelTabsCtrl = null;

    function escHtml(str) {
      return AboutGeometryUtils.escHtml(str);
    }

    function cancelScheduledRender() {
      if (renderRafId && typeof cancelAnimationFrame === 'function') {
        cancelAnimationFrame(renderRafId);
      }
      renderRafId = 0;
      if (heightDebounceTimer) {
        clearTimeout(heightDebounceTimer);
        heightDebounceTimer = 0;
      }
    }

    function scheduleRenderModalUi(mode) {
      if (typeof document === 'undefined') return;
      if (mode === 'debounce') {
        if (heightDebounceTimer) clearTimeout(heightDebounceTimer);
        heightDebounceTimer = setTimeout(() => {
          heightDebounceTimer = 0;
          scheduleRenderModalUi('raf');
        }, 80);
        return;
      }
      if (typeof requestAnimationFrame !== 'function') {
        renderModalUi();
        return;
      }
      if (renderRafId) return;
      renderRafId = requestAnimationFrame(() => {
        renderRafId = 0;
        renderModalUi();
      });
    }

    function getFallbackBoardName() {
      if (typeof state !== 'undefined' && state) {
        return state.boardName
          || (state.boardSummary && state.boardSummary.board_name)
          || state.filename
          || '';
      }
      return '';
    }

    function unwrapScenePayload(raw) {
      return AboutPanelDrawingCutouts.unwrapScenePayload(raw, getFallbackBoardName());
    }

    function getLiveBoardPayload(explicitSource) {
      if (explicitSource && typeof explicitSource === 'object') {
        return unwrapScenePayload(explicitSource);
      }
      if (moduleState.customBoardSource && typeof moduleState.customBoardSource === 'object') {
        return unwrapScenePayload(moduleState.customBoardSource);
      }
      let sc = null;
      if (typeof currentPcbScene === 'function') {
        sc = currentPcbScene();
      }
      if (!sc && typeof state !== 'undefined' && state && state.pcbScene) {
        sc = state.pcbScene;
      }
      if (!sc && typeof window !== 'undefined' && window.state && window.state.pcbScene) {
        sc = window.state.pcbScene;
      }
      if (!sc || typeof sc !== 'object' || !Array.isArray(sc.bbox_mm) || sc.bbox_mm.length !== 4) {
        return null;
      }
      return unwrapScenePayload(sc);
    }

    // Optional live EasyEDA Pro component attribute probe for footprint / 3D height enrichment
    async function probeHostEdaComponentAttrs() {
      if (moduleState.edaProbeInFlight) return;
      const edaObj = (typeof window !== 'undefined' && window.eda) ? window.eda : null;
      if (!edaObj || !edaObj.pcb_PrimitiveComponent || typeof edaObj.pcb_PrimitiveComponent.getAll !== 'function') {
        return;
      }
      const reqGen = ++moduleState.edaProbeGen;
      const startToken = (typeof state !== 'undefined' && state && state.boardToken) ? String(state.boardToken) : '';
      moduleState.edaProbeInFlight = true;
      try {
        const list = (await edaObj.pcb_PrimitiveComponent.getAll()) || [];
        const curToken = (typeof state !== 'undefined' && state && state.boardToken) ? String(state.boardToken) : '';
        if (reqGen !== moduleState.edaProbeGen || curToken !== startToken) {
          return;
        }
        const map = Object.create(null);
        for (let i = 0; i < list.length; i += 1) {
          const c = list[i];
          if (!c) continue;
          const ref = String(
            typeof c.getState_Designator === 'function' ? c.getState_Designator() : (c.designator || '')
          ).trim();
          if (!ref) continue;
          const other = typeof c.getState_OtherProperty === 'function'
            ? (c.getState_OtherProperty() || {})
            : (c.otherProperty || {});
          const modelTitle = String(other['3D Model Title'] || c.model3dTitle || '');
          let parsedH = null;
          const mH = /(?:^|[-_])H(\d+(?:\.\d+)?)/i.exec(modelTitle);
          if (mH) {
            const hv = parseFloat(mH[1]);
            if (hv > 0.1 && hv < 80) parsedH = hv;
          }
          map[ref] = {
            footprint: String(other.FootprintName || other.Package || c.footprintName || ''),
            value: String(other.Value || other.Comment || c.value || ''),
            heightMm: parsedH,
          };
        }
        moduleState.edaAttrByRef = map;
        moduleState.boardSig = '';
        if (isOpen()) {
          ensureBoardModel(true);
          renderModalUi();
        }
      } catch (_e) {
        // Host SDK unavailable or read restricted; scene geometry alone remains authoritative
      } finally {
        moduleState.edaProbeInFlight = false;
      }
    }

    function recognizeCutouts(boardSource) {
      const payload = getLiveBoardPayload(boardSource);
      if (!payload) return null;
      return AboutPanelDrawingCutouts.recognizeCutouts(payload, moduleState.edaAttrByRef);
    }

    function ensureBoardModel(forceRefresh) {
      const payload = getLiveBoardPayload(null);
      if (!payload) {
        moduleState.boardModel = null;
        moduleState.boardSig = '';
        moduleState.lastSceneRef = null;
        return null;
      }
      const sc = payload.scene;
      const curToken = (typeof state !== 'undefined' && state && state.boardToken) ? String(state.boardToken) : '';
      const bbox = sc.bbox_mm.join(',');
      const compCount = Array.isArray(sc.components) ? sc.components.length : 0;
      const pcCount = Array.isArray(payload.panelCutouts) ? payload.panelCutouts.length : 0;
      const edaCount = Object.keys(moduleState.edaAttrByRef).length;
      const sig = [curToken, payload.boardName, bbox, compCount, pcCount, edaCount].join('|');
      if (forceRefresh || !moduleState.boardModel || moduleState.boardSig !== sig || moduleState.lastSceneRef !== sc) {
        moduleState.boardModel = AboutPanelDrawingCutouts.recognizeCutouts(payload, moduleState.edaAttrByRef);
        moduleState.boardSig = sig;
        moduleState.lastSceneRef = sc;
        moduleState.lastBoardToken = curToken;
      }
      return moduleState.boardModel;
    }

    function computePanelGeometry(overrideOpts) {
      const opts = (overrideOpts && typeof overrideOpts === 'object') ? overrideOpts : {};
      const model = opts.boardSource ? recognizeCutouts(opts.boardSource) : ensureBoardModel(false);
      const hasCustomOverrides = opts.rowOverrides !== undefined;
      return AboutPanelDrawingExport.computePanelGeometry(model, {
        side: (opts.side === 'bottom' || opts.side === 'top') ? opts.side : moduleState.side,
        origin: (opts.origin === 'center' || opts.origin === 'bottom-left') ? opts.origin : moduleState.origin,
        toleranceMm: opts.toleranceMm !== undefined ? opts.toleranceMm : moduleState.toleranceMm,
        clearanceHeightMm: opts.clearanceHeightMm !== undefined ? opts.clearanceHeightMm : moduleState.clearanceHeightMm,
        enabledCats: opts.enabledCats || moduleState.enabledCats,
        rowOverrides: hasCustomOverrides ? opts.rowOverrides : moduleState.rowOverrides,
        overridesRev: hasCustomOverrides ? null : moduleState.overridesRev,
      });
    }

    function generateDXF(overrideOpts) {
      return AboutPanelDrawingExport.generateDXF(computePanelGeometry(overrideOpts));
    }

    function generateSVG(overrideOpts) {
      return AboutPanelDrawingExport.generateSVG(computePanelGeometry(overrideOpts));
    }

    function generatePDF(overrideOpts) {
      return AboutPanelDrawingExport.generatePDF(computePanelGeometry(overrideOpts));
    }

    function generateGerber(overrideOpts) {
      return AboutPanelDrawingExport.generateGerber(computePanelGeometry(overrideOpts));
    }

    function generateCSV(overrideOpts) {
      return AboutPanelDrawingExport.generateCSV(computePanelGeometry(overrideOpts));
    }

    function generateFilePayload(format, overrideOpts) {
      const geom = computePanelGeometry(overrideOpts);
      return AboutPanelDrawingExport.generateFilePayload(format || moduleState.format, geom);
    }

    function injectStyles() {
      if (typeof document === 'undefined') return;
      if (document.getElementById('eprjphys-panel-drawing-css')) return;
      const style = document.createElement('style');
      style.id = 'eprjphys-panel-drawing-css';
      style.textContent = [
        '#panelExportModal { z-index: 960; }',
        '#panelExportModal .jlc-rules-dialog {',
        '  width: min(760px, 95vw);',
        '  height: auto;',
        '  min-width: min(340px, 95vw);',
        '  min-height: 0;',
        '  max-height: 88vh;',
        '  resize: none;',
        '}',
        '#panelExportModal .ep-panel-head-left {',
        '  display: inline-flex;',
        '  align-items: center;',
        '  gap: var(--sp-2);',
        '  min-width: 0;',
        '}',
        '#panelExportModal .ep-panel-board-pill {',
        '  display: inline-flex;',
        '  align-items: center;',
        '  height: 20px;',
        '  padding: 0 6px;',
        '  border: 1px solid var(--border-control);',
        '  border-radius: var(--radius);',
        '  background: var(--bg-control);',
        '  color: var(--text-secondary);',
        '  font-family: var(--font-mono);',
        '  font-size: var(--fs-meta);',
        '  white-space: nowrap;',
        '  overflow: hidden;',
        '  text-overflow: ellipsis;',
        '}',
        '#panelExportModal .ep-wf-toggle.active {',
        '  background: var(--int-selected-bg);',
        '  color: var(--accent-fg);',
        '  border-color: var(--accent);',
        '  font-weight: var(--fw-strong);',
        '}',
        '#panelExportModal .jlc-rules-tabs {',
        '  display: flex;',
        '  align-items: center;',
        '  gap: 2px;',
        '}',
        '#panelExportModal .ep-mirror-badge {',
        '  margin-left: auto;',
        '  margin-bottom: 4px;',
        '  display: inline-flex;',
        '  align-items: center;',
        '  height: 20px;',
        '  padding: 0 6px;',
        '  border-radius: var(--radius);',
        '  border: 1px solid var(--border-control);',
        '  background: var(--bg-recessed);',
        '  color: var(--text-secondary);',
        '  font-size: var(--fs-meta);',
        '  white-space: nowrap;',
        '}',
        '#panelExportModal .ep-mirror-badge.is-mirror {',
        '  background: var(--verdict-warn-bg);',
        '  color: var(--verdict-warn-fg);',
        '  border-color: var(--verdict-warn-border);',
        '  font-weight: var(--fw-strong);',
        '}',
        '#panelExportModal .about-modal-body {',
        '  padding: var(--sp-3);',
        '  display: flex;',
        '  flex-direction: column;',
        '  gap: var(--sp-2);',
        '  overflow-y: auto;',
        '  min-height: 0;',
        '}',
        '#panelExportModal .about-modal-body > * {',
        '  flex-shrink: 0;',
        '}',
        '#panelExportModal .about-modal-toolbar {',
        '  display: flex;',
        '  align-items: center;',
        '  justify-content: space-between;',
        '  gap: var(--sp-2);',
        '  flex-wrap: wrap;',
        '}',
        '#panelExportModal .about-chk-row {',
        '  display: flex;',
        '  flex-wrap: wrap;',
        '  gap: var(--sp-1) var(--sp-3);',
        '  font-size: var(--fs-meta);',
        '  color: var(--text-primary);',
        '}',
        '#panelExportModal .about-chk-row label {',
        '  display: inline-flex;',
        '  align-items: center;',
        '  gap: var(--sp-1);',
        '  cursor: pointer;',
        '}',
        '#panelExportModal .ep-count-summary {',
        '  font-size: var(--fs-meta);',
        '  color: var(--text-secondary);',
        '}',
        '#panelExportModal .ep-param-bar {',
        '  display: flex;',
        '  flex-wrap: wrap;',
        '  align-items: center;',
        '  gap: var(--sp-2) var(--sp-3);',
        '  padding: 6px var(--sp-2);',
        '  background: var(--bg-header);',
        '  border: 1px solid var(--border-seam);',
        '  border-radius: var(--radius);',
        '  font-size: var(--fs-meta);',
        '  color: var(--text-secondary);',
        '}',
        '#panelExportModal .ep-param-item {',
        '  display: inline-flex;',
        '  align-items: center;',
        '  gap: 5px;',
        '  white-space: nowrap;',
        '}',
        '#panelExportModal .ep-tol-slider {',
        '  width: 76px;',
        '  accent-color: var(--accent);',
        '}',
        '#panelExportModal .ep-tol-val {',
        '  color: var(--text-primary);',
        '  min-width: 54px;',
        '}',
        '#panelExportModal .ep-param-select,',
        '#panelExportModal .ep-param-num {',
        '  height: 22px;',
        '  padding: 0 6px;',
        '  font-size: var(--fs-meta);',
        '  border: 1px solid var(--border-control);',
        '  border-radius: var(--radius);',
        '  background: var(--bg-control);',
        '  color: var(--text-primary);',
        '}',
        '#panelExportModal .ep-param-num {',
        '  width: 56px;',
        '  font-family: var(--font-mono);',
        '}',
        '#panelExportModal .ep-wf-box {',
        '  border: 1px solid var(--border-seam);',
        '  border-radius: var(--radius);',
        '  background: var(--bg-recessed);',
        '  padding: var(--sp-2);',
        '}',
        '#panelExportModal .ep-wf-box[hidden] { display: none !important; }',
        '#panelExportModal .ep-panel-wf-svg {',
        '  display: block;',
        '  width: 100%;',
        '  max-height: 186px;',
        '}',
        '#panelExportModal .ep-wf-outline {',
        '  fill: none;',
        '  stroke: var(--text-primary);',
        '  stroke-width: 0.32;',
        '  stroke-linejoin: round;',
        '}',
        '#panelExportModal .ep-wf-cutout {',
        '  fill: var(--accent-subtle);',
        '  stroke: var(--text-primary);',
        '  stroke-width: 0.24;',
        '}',
        '#panelExportModal .ep-wf-notch-ghost {',
        '  fill: none;',
        '  stroke: var(--accent);',
        '  stroke-width: 0.2;',
        '  stroke-dasharray: 0.9 0.7;',
        '}',
        '#panelExportModal .ep-wf-axis {',
        '  stroke: var(--border-subtle);',
        '  stroke-width: 0.14;',
        '  stroke-dasharray: 1.2 1.0;',
        '}',
        '#panelExportModal .ep-wf-cross {',
        '  stroke: var(--text-muted);',
        '  stroke-width: 0.16;',
        '}',
        '#panelExportModal .ep-wf-dim {',
        '  stroke: var(--text-secondary);',
        '  stroke-width: 0.16;',
        '}',
        '#panelExportModal .ep-wf-origin {',
        '  fill: none;',
        '  stroke: var(--accent);',
        '  stroke-width: 0.22;',
        '}',
        '#panelExportModal .ep-wf-lbl {',
        '  fill: var(--text-primary);',
        '  font-family: var(--font-mono);',
        '}',
        '#panelExportModal .ep-wf-dim-txt {',
        '  fill: var(--text-secondary);',
        '  font-family: var(--font-mono);',
        '}',
        '#panelExportModal .ep-wf-stamp {',
        '  fill: var(--text-secondary);',
        '  font-family: var(--font-mono);',
        '}',
        '#panelExportModal .ep-table-scroll {',
        '  width: 100%;',
        '  overflow-x: auto;',
        '  border: 1px solid var(--border-seam);',
        '  border-radius: var(--radius);',
        '  background: var(--bg-recessed);',
        '}',
        '#panelExportModal .about-cutout-table {',
        '  width: 100%;',
        '  border: none;',
        '  border-collapse: collapse;',
        '  font-size: var(--fs-meta);',
        '}',
        '#panelExportModal .about-cutout-table th,',
        '#panelExportModal .about-cutout-table td {',
        '  text-align: left;',
        '  padding: 5px 6px;',
        '  border-bottom: 1px solid var(--border-subtle);',
        '  vertical-align: middle;',
        '  white-space: nowrap;',
        '}',
        '#panelExportModal .about-cutout-table th {',
        '  background: var(--bg-header);',
        '  color: var(--text-secondary);',
        '  font-weight: var(--fw-strong);',
        '}',
        '#panelExportModal .about-cutout-table tr:last-child td { border-bottom: none; }',
        '#panelExportModal .ep-col-chk { width: 28px; text-align: center !important; }',
        '#panelExportModal .ep-col-cat { width: 54px; }',
        '#panelExportModal .ep-col-shape { width: 88px; }',
        '#panelExportModal .ep-col-coord { width: 104px; }',
        '#panelExportModal .ep-col-size { width: 108px; }',
        '#panelExportModal .ep-col-height { width: 56px; color: var(--text-secondary); }',
        '#panelExportModal .ep-empty-cell {',
        '  text-align: center !important;',
        '  color: var(--text-muted);',
        '  padding: 16px var(--sp-2) !important;',
        '}',
        '#panelExportModal .ep-ref-strong { font-weight: var(--fw-strong); }',
        '#panelExportModal .ep-desc-muted { color: var(--text-secondary); }',
        '#panelExportModal .ep-row-muted td { opacity: 0.52; }',
        '#panelExportModal .ep-shape-select {',
        '  height: 22px;',
        '  padding: 0 4px;',
        '  font-size: var(--fs-meta);',
        '  border: 1px solid var(--border-control);',
        '  border-radius: var(--radius);',
        '  background: var(--bg-control);',
        '  color: var(--text-primary);',
        '}',
        '#panelExportModal .ep-tag-notch {',
        '  display: inline-block;',
        '  margin-left: 4px;',
        '  padding: 0 4px;',
        '  line-height: 16px;',
        '  border-radius: var(--radius);',
        '  border: 1px solid var(--accent);',
        '  background: var(--accent-subtle);',
        '  color: var(--accent-fg);',
        '  font-size: var(--fs-meta);',
        '}',
        '#panelExportModal .jlc-rules-foot { flex-wrap: wrap; }',
        '#panelExportModal #aboutPanelFmt { min-width: 210px; max-width: 100%; }',
      ].join('\n');
      document.head.appendChild(style);
    }

    function ensureModalDom() {
      if (typeof document === 'undefined' || !document.body) return null;
      injectStyles();

      let modal = document.getElementById('panelExportModal');
      if (!modal) {
        modal = document.createElement('dialog');
        modal.id = 'panelExportModal';
        modal.className = 'jlc-rules-backdrop';
        modal.setAttribute('role', 'dialog');
        modal.setAttribute('aria-modal', 'true');
        modal.setAttribute('aria-labelledby', 'panelModalTitle');
        document.body.appendChild(modal);
      } else if (modal.parentElement !== document.body) {
        document.body.appendChild(modal);
      }

      if (modal.dataset.eprjPanelUpgraded === '1') {
        return modal;
      }

      const fmtOptsHtml = FORMATS.map((f) => {
        const sel = f.id === moduleState.format ? ' selected' : '';
        return '<option value="' + f.id + '"' + sel + '>' + escHtml(f.label) + '</option>';
      }).join('');

      modal.innerHTML = [
        '<div class="jlc-rules-dialog" tabindex="-1">',
        '  <div class="jlc-rules-head">',
        '    <div class="ep-panel-head-left">',
        '      <span id="panelModalTitle" class="jlc-rules-title">导出顶/背板图纸</span>',
        '      <span id="panelBoardBadge" class="ep-panel-board-pill">未加载板卡</span>',
        '    </div>',
        '    <div class="jlc-rules-head-actions">',
        '      <button class="btn btn-xs ep-wf-toggle" id="btnTogglePanelWireframe" type="button" aria-expanded="false">预览线框</button>',
        '      <button class="btn btn-xs btn-ghost" id="btnClosePanelModalX" type="button" aria-label="关闭">×</button>',
        '    </div>',
        '  </div>',
        '  <div class="jlc-rules-tabs-bar">',
        '    <div id="panelSideTabs" class="jlc-rules-tabs" role="tablist" aria-label="面板视图">',
        '      <button class="jlc-rules-tab active" id="btnAboutSideTop" type="button" role="tab" aria-selected="true" tabindex="0" aria-controls="panelExportTabPanel" data-panel-side="top">顶板</button>',
        '      <button class="jlc-rules-tab" id="btnAboutSideBottom" type="button" role="tab" aria-selected="false" tabindex="-1" aria-controls="panelExportTabPanel" data-panel-side="bottom">背板</button>',
        '    </div>',
        '    <span id="panelMirrorBadge" class="ep-mirror-badge">正面视图</span>',
        '  </div>',
        '  <div id="panelExportTabPanel" class="about-modal-body" role="tabpanel" aria-labelledby="btnAboutSideTop">',
        '    <div class="about-modal-toolbar">',
        '      <div class="about-chk-row" aria-label="开口类别">',
        '        <label><input type="checkbox" checked data-about-cat="button" />按钮</label>',
        '        <label><input type="checkbox" checked data-about-cat="led" />指示灯</label>',
        '        <label><input type="checkbox" checked data-about-cat="switch" />开关</label>',
        '        <label><input type="checkbox" checked data-about-cat="connector" />接口</label>',
        '        <label><input type="checkbox" checked data-about-cat="hole" />安装孔</label>',
        '      </div>',
        '      <span id="panelSelectedCountText" class="mono num ep-count-summary">已选 0 项</span>',
        '    </div>',
        '    <div class="ep-param-bar">',
        '      <label class="ep-param-item" title="对按钮、指示灯、开关、接口叠加单边扩孔公差；安装孔保持标称孔径">',
        '        <span>割缝公差</span>',
        '        <input id="aboutTolSlider" class="ep-tol-slider" type="range" min="0" max="0.5" step="0.05" value="0.20" />',
        '        <span id="aboutTolVal" class="mono num ep-tol-val">+0.20 mm</span>',
        '      </label>',
        '      <label class="ep-param-item">',
        '        <span>坐标原点</span>',
        '        <select id="panelOriginSelect" class="ep-param-select" aria-label="坐标原点">',
        '          <option value="bottom-left">左下角原点</option>',
        '          <option value="center">板中心原点</option>',
        '        </select>',
        '      </label>',
        '      <label class="ep-param-item" title="过滤低于面板离板净空高度的扁平器件；指示灯透光孔与贯穿安装孔自动保留">',
        '        <span>离板高度 ≥</span>',
        '        <input id="panelHeightInput" class="ep-param-num num" type="number" min="0" max="15" step="0.5" value="2.0" aria-label="面板离板高度过滤" />',
        '        <span class="mono">mm</span>',
        '      </label>',
        '    </div>',
        '    <div id="panelWireframeWrap" class="ep-wf-box" hidden>',
        '      <div id="panelWireframeHost"></div>',
        '    </div>',
        '    <div class="ep-table-scroll">',
        '      <table class="about-cutout-table" aria-label="开口清单">',
        '        <thead>',
        '          <tr>',
        '            <th class="ep-col-chk"><input type="checkbox" id="chkPanelAllRows" checked aria-label="全选当前开口" /></th>',
        '            <th class="ep-col-cat">类别</th>',
        '            <th>位号 / 识别说明</th>',
        '            <th class="ep-col-shape">开孔形状</th>',
        '            <th class="ep-col-coord">坐标 (mm)</th>',
        '            <th class="ep-col-size">开孔尺寸</th>',
        '            <th class="ep-col-height">高度</th>',
        '          </tr>',
        '        </thead>',
        '        <tbody id="aboutCutoutTableBody"></tbody>',
        '      </table>',
        '    </div>',
        '  </div>',
        '  <div class="jlc-rules-foot">',
        '    <div class="jlc-rules-foot-left">',
        '      <select id="aboutPanelFmt" class="jlc-rules-preset-select" aria-label="导出格式">',
        fmtOptsHtml,
        '      </select>',
        '    </div>',
        '    <div class="jlc-rules-foot-right">',
        '      <button class="jlc-rules-btn jlc-rules-btn-secondary" id="btnCancelPanelModal" type="button">取消</button>',
        '      <button class="jlc-rules-btn jlc-rules-btn-primary" id="btnConfirmPanelExport" type="button">导出图纸</button>',
        '    </div>',
        '  </div>',
        '</div>',
      ].join('\n');

      modal.dataset.eprjPanelUpgraded = '1';
      AboutModal.configure(modal, 'btnClosePanelModalX', 'btnOpenPanelModal', close, { maximizable: true });
      lastTableGeom = null;
      lastWireframeGeom = null;
      bindModalEvents(modal);
      return modal;
    }

    function renderModalUi() {
      if (typeof document === 'undefined') return;
      const modal = document.getElementById('panelExportModal');
      if (!modal || modal.dataset.eprjPanelUpgraded !== '1') return;

      const geom = computePanelGeometry();
      const badge = document.getElementById('panelBoardBadge');
      if (badge) {
        badge.textContent = geom.hasBoard
          ? (geom.boardName + ' · ' + geom.widthMm.toFixed(1) + ' × ' + geom.heightMm.toFixed(1) + ' mm')
          : '未加载板卡';
      }

      const topBtn = document.getElementById('btnAboutSideTop');
      const botBtn = document.getElementById('btnAboutSideBottom');
      if (topBtn) {
        topBtn.classList.toggle('active', moduleState.side === 'top');
        topBtn.setAttribute('aria-selected', moduleState.side === 'top' ? 'true' : 'false');
        topBtn.setAttribute('tabindex', moduleState.side === 'top' ? '0' : '-1');
      }
      if (botBtn) {
        botBtn.classList.toggle('active', moduleState.side === 'bottom');
        botBtn.setAttribute('aria-selected', moduleState.side === 'bottom' ? 'true' : 'false');
        botBtn.setAttribute('tabindex', moduleState.side === 'bottom' ? '0' : '-1');
      }
      if (panelTabsCtrl) {
        panelTabsCtrl.sync(moduleState.side === 'bottom' ? botBtn : topBtn);
      }
      const tabPanel = document.getElementById('panelExportTabPanel');
      if (tabPanel) {
        tabPanel.setAttribute('aria-labelledby', moduleState.side === 'bottom' ? 'btnAboutSideBottom' : 'btnAboutSideTop');
      }

      const mirrorBadge = document.getElementById('panelMirrorBadge');
      if (mirrorBadge) {
        if (moduleState.side === 'bottom') {
          mirrorBadge.textContent = '背面视图（左右镜像）';
          mirrorBadge.classList.add('is-mirror');
        } else {
          mirrorBadge.textContent = '正面视图';
          mirrorBadge.classList.remove('is-mirror');
        }
      }

      const tolSlider = document.getElementById('aboutTolSlider');
      const tolVal = document.getElementById('aboutTolVal');
      if (tolSlider && document.activeElement !== tolSlider) tolSlider.value = String(moduleState.toleranceMm);
      if (tolVal) tolVal.textContent = '+' + moduleState.toleranceMm.toFixed(2) + ' mm';

      const originSel = document.getElementById('panelOriginSelect');
      if (originSel) originSel.value = moduleState.origin;

      const heightInput = document.getElementById('panelHeightInput');
      if (heightInput && document.activeElement !== heightInput) {
        heightInput.value = moduleState.clearanceHeightMm.toFixed(1);
      }

      const fmtSel = document.getElementById('aboutPanelFmt');
      if (fmtSel) fmtSel.value = moduleState.format;

      modal.querySelectorAll('input[data-about-cat]').forEach((chk) => {
        if (!(chk instanceof HTMLInputElement)) return;
        const cat = chk.dataset.aboutCat;
        chk.checked = Boolean(moduleState.enabledCats[cat]);
      });

      const countText = document.getElementById('panelSelectedCountText');
      if (countText) {
        countText.textContent = geom.hasBoard
          ? ('已选 ' + geom.activeCutouts.length + ' / ' + geom.candidateRows.length + ' 项')
          : '--';
      }

      const masterChk = document.getElementById('chkPanelAllRows');
      if (masterChk) {
        masterChk.disabled = !geom.hasBoard || geom.candidateRows.length === 0;
        masterChk.checked = geom.hasBoard && geom.candidateRows.length > 0 && geom.activeCutouts.length === geom.candidateRows.length;
        masterChk.indeterminate = geom.hasBoard && geom.activeCutouts.length > 0 && geom.activeCutouts.length < geom.candidateRows.length;
      }

      const confirmBtn = document.getElementById('btnConfirmPanelExport');
      if (confirmBtn) {
        confirmBtn.disabled = !geom.hasBoard;
      }

      const wfBtn = document.getElementById('btnTogglePanelWireframe');
      const wfWrap = document.getElementById('panelWireframeWrap');
      const wfHost = document.getElementById('panelWireframeHost');
      const showWf = Boolean(geom.hasBoard && moduleState.wireframeExpanded);
      if (wfBtn) {
        wfBtn.disabled = !geom.hasBoard;
        wfBtn.classList.toggle('active', showWf);
        wfBtn.setAttribute('aria-expanded', showWf ? 'true' : 'false');
      }
      if (wfWrap) {
        wfWrap.hidden = !showWf;
        if (showWf && wfHost && (lastWireframeGeom !== geom || !wfHost.firstChild)) {
          wfHost.innerHTML = AboutPanelDrawingExport.buildModalWireframeSvg(geom);
          lastWireframeGeom = geom;
        }
      }

      const exportBtn = /** @type {HTMLButtonElement | null} */ (document.getElementById('btnConfirmPanelExport'));
      if (exportBtn) {
        exportBtn.disabled = !geom.hasBoard;
        exportBtn.title = geom.hasBoard ? '' : '同步或加载 PCB 后可导出面板图纸';
      }

      const tbody = document.getElementById('aboutCutoutTableBody');
      if (!tbody) return;

      if (!geom.hasBoard) {
        lastTableGeom = null;
        tbody.innerHTML = '<tr><td colspan="7" class="ep-empty-cell">请先加载板卡后再导出面板图纸</td></tr>';
        return;
      }

      if (lastTableGeom === geom && tbody.childNodes.length > 0) {
        return;
      }
      lastTableGeom = geom;

      if (geom.candidateRows.length === 0) {
        tbody.innerHTML = '<tr><td colspan="7" class="ep-empty-cell">当前筛选条件下无匹配开口</td></tr>';
        return;
      }

      tbody.innerHTML = geom.candidateRows.map((r) => {
        const shapeOpts = SHAPE_OPTIONS.map((so) => {
          const sel = so.id === r.shape ? ' selected' : '';
          return '<option value="' + so.id + '"' + sel + '>' + so.label + '</option>';
        }).join('');
        const notchTag = r.shape === 'notch' ? '<span class="ep-tag-notch">板边豁口</span>' : '';
        const trCls = r.enabled ? '' : ' class="ep-row-muted"';
        return [
          '<tr' + trCls + ' data-row-id="' + escHtml(r.id) + '">',
          '  <td class="ep-col-chk"><input type="checkbox" class="ep-row-chk" data-cutout-id="' + escHtml(r.id) + '"' + (r.enabled ? ' checked' : '') + ' aria-label="选择 ' + escHtml(r.ref) + '" /></td>',
          '  <td>' + escHtml(r.catLabel) + '</td>',
          '  <td><span class="mono ep-ref-strong">' + escHtml(r.ref) + '</span> <span class="ep-desc-muted">' + escHtml(r.desc) + '</span>' + notchTag + '</td>',
          '  <td><select class="ep-shape-select" data-cutout-id="' + escHtml(r.id) + '" aria-label="' + escHtml(r.ref) + ' 开孔形状">' + shapeOpts + '</select></td>',
          '  <td class="mono num">(' + r.coordX.toFixed(2) + ', ' + r.coordY.toFixed(2) + ')</td>',
          '  <td class="mono num">' + escHtml(r.sizeDisplay) + '</td>',
          '  <td class="mono num ep-col-height">' + escHtml(r.heightLabel) + '</td>',
          '</tr>',
        ].join('');
      }).join('');
    }

    function notifyStatus(msg, level) {
      if (typeof showBanner === 'function' && level === 'warn') {
        showBanner(msg, 'warn');
        return;
      }
      if (typeof document !== 'undefined') {
        const pill = document.getElementById('connPill');
        if (pill && level !== 'warn') pill.textContent = msg;
      }
    }

    function exportFile(format, overrideOpts) {
      const payload = generateFilePayload(format || moduleState.format, overrideOpts);
      if (!payload) {
        notifyStatus('请先加载板卡后再导出面板图纸', 'warn');
        return null;
      }
      AboutGeometryUtils.triggerBrowserDownload(payload);
      if (typeof showBanner === 'function') {
        showBanner(
          '已导出' + (payload.side === 'bottom' ? '背板（左右镜像）' : '顶板') +
          '图纸：' + payload.filename + '（' + payload.cutoutCount + ' 处开口）',
          'info'
        );
      } else {
        notifyStatus('已导出 ' + payload.filename, 'info');
      }
      return payload;
    }

    function bindModalEvents(modal) {
      const closeBtn = modal.querySelector('#btnClosePanelModalX');
      const cancelBtn = modal.querySelector('#btnCancelPanelModal');
      if (closeBtn) closeBtn.addEventListener('click', close);
      if (cancelBtn) cancelBtn.addEventListener('click', close);
      modal.addEventListener('click', (ev) => {
        if (ev.target === modal) close();
      });

      const sideTabs = modal.querySelector('#panelSideTabs');
      if (sideTabs && typeof EDS !== 'undefined' && EDS && typeof EDS.attachTablist === 'function') {
        panelTabsCtrl = EDS.attachTablist(sideTabs, {
          onSelect: (tabEl) => setSide(tabEl.getAttribute('data-panel-side') === 'bottom' ? 'bottom' : 'top'),
        });
      }
      const topTab = modal.querySelector('#btnAboutSideTop');
      const botTab = modal.querySelector('#btnAboutSideBottom');
      if (topTab) topTab.addEventListener('click', () => setSide('top'));
      if (botTab) botTab.addEventListener('click', () => setSide('bottom'));

      const wfToggle = modal.querySelector('#btnTogglePanelWireframe');
      if (wfToggle) {
        wfToggle.addEventListener('click', () => setWireframeExpanded(!moduleState.wireframeExpanded));
      }

      modal.querySelectorAll('input[data-about-cat]').forEach((chk) => {
        if (!(chk instanceof HTMLInputElement)) return;
        chk.addEventListener('change', () => {
          moduleState.enabledCats[chk.dataset.aboutCat] = Boolean(chk.checked);
          cancelScheduledRender();
          renderModalUi();
        });
      });

      const tolSlider = modal.querySelector('#aboutTolSlider');
      if (tolSlider) {
        tolSlider.addEventListener('input', () => {
          moduleState.toleranceMm = AboutGeometryUtils.roundN(AboutGeometryUtils.clampNum(parseFloat(tolSlider.value), 0, 0.5), 2);
          const tolVal = document.getElementById('aboutTolVal');
          if (tolVal) tolVal.textContent = '+' + moduleState.toleranceMm.toFixed(2) + ' mm';
          scheduleRenderModalUi('raf');
        });
        tolSlider.addEventListener('change', () => {
          setTolerance(parseFloat(tolSlider.value));
        });
      }

      const originSel = modal.querySelector('#panelOriginSelect');
      if (originSel) {
        originSel.addEventListener('change', () => setOrigin(originSel.value));
      }

      const heightInput = modal.querySelector('#panelHeightInput');
      if (heightInput) {
        heightInput.addEventListener('input', () => {
          const v = parseFloat(heightInput.value);
          if (Number.isFinite(v)) {
            moduleState.clearanceHeightMm = AboutGeometryUtils.roundN(AboutGeometryUtils.clampNum(v, 0, 20), 2);
            scheduleRenderModalUi('debounce');
          }
        });
        heightInput.addEventListener('change', () => {
          setClearanceHeight(parseFloat(heightInput.value) || 0);
        });
      }

      const masterChk = modal.querySelector('#chkPanelAllRows');
      if (masterChk) {
        masterChk.addEventListener('change', () => {
          const checked = Boolean(masterChk.checked);
          const geom = computePanelGeometry();
          for (let i = 0; i < geom.candidateRows.length; i += 1) {
            const id = geom.candidateRows[i].id;
            if (!moduleState.rowOverrides[id]) moduleState.rowOverrides[id] = {};
            moduleState.rowOverrides[id].enabled = checked;
          }
          moduleState.overridesRev += 1;
          cancelScheduledRender();
          renderModalUi();
        });
      }

      const tbody = modal.querySelector('#aboutCutoutTableBody');
      if (tbody) {
        tbody.addEventListener('change', (ev) => {
          const t = ev.target;
          if (!t || !t.dataset || !t.dataset.cutoutId) return;
          const id = t.dataset.cutoutId;
          if (!moduleState.rowOverrides[id]) moduleState.rowOverrides[id] = {};
          if (t.classList.contains('ep-row-chk')) {
            moduleState.rowOverrides[id].enabled = Boolean(t.checked);
            moduleState.overridesRev += 1;
            cancelScheduledRender();
            renderModalUi();
          } else if (t.classList.contains('ep-shape-select')) {
            moduleState.rowOverrides[id].shape = t.value;
            moduleState.overridesRev += 1;
            cancelScheduledRender();
            renderModalUi();
          }
        });
      }

      const fmtSel = modal.querySelector('#aboutPanelFmt');
      if (fmtSel) {
        fmtSel.addEventListener('change', () => setFormat(fmtSel.value));
      }

      const confirmBtn = modal.querySelector('#btnConfirmPanelExport');
      if (confirmBtn) {
        confirmBtn.addEventListener('click', () => {
          const res = exportFile(moduleState.format);
          if (res) close();
        });
      }
    }

    function open(opts, opener) {
      if (opts && opts.boardSource) {
        setBoardData(opts.boardSource);
      } else {
        ensureBoardModel(true);
      }
      if (opts && opts.side) {
        moduleState.side = opts.side === 'bottom' ? 'bottom' : 'top';
      }
      moduleState.wireframeExpanded = !(opts && opts.expandWireframe === false);
      probeHostEdaComponentAttrs();
      const modal = ensureModalDom();
      if (modal) {
        cancelScheduledRender();
        renderModalUi();
        AboutModal.open(modal, opener);
      }
      return api;
    }

    function close() {
      cancelScheduledRender();
      if (typeof document === 'undefined') return api;
      const modal = document.getElementById('panelExportModal');
      AboutModal.close(modal);
      return api;
    }

    function isOpen() {
      if (typeof document === 'undefined') return false;
      const modal = document.getElementById('panelExportModal');
      return Boolean(modal && modal.classList.contains('open'));
    }

    function setSide(side) {
      moduleState.side = side === 'bottom' ? 'bottom' : 'top';
      cancelScheduledRender();
      renderModalUi();
      return moduleState.side;
    }

    function getSide() { return moduleState.side; }

    function setOrigin(origin) {
      moduleState.origin = origin === 'center' ? 'center' : 'bottom-left';
      cancelScheduledRender();
      renderModalUi();
      return moduleState.origin;
    }

    function getOrigin() { return moduleState.origin; }

    function setTolerance(mm) {
      moduleState.toleranceMm = AboutGeometryUtils.roundN(AboutGeometryUtils.clampNum(mm, 0, 0.5), 2);
      cancelScheduledRender();
      renderModalUi();
      return moduleState.toleranceMm;
    }

    function getTolerance() { return moduleState.toleranceMm; }

    function setClearanceHeight(mm) {
      moduleState.clearanceHeightMm = AboutGeometryUtils.roundN(AboutGeometryUtils.clampNum(mm, 0, 20), 2);
      cancelScheduledRender();
      renderModalUi();
      return moduleState.clearanceHeightMm;
    }

    function getClearanceHeight() { return moduleState.clearanceHeightMm; }

    function setWireframeExpanded(expanded) {
      moduleState.wireframeExpanded = Boolean(expanded);
      cancelScheduledRender();
      renderModalUi();
      return moduleState.wireframeExpanded;
    }

    function isWireframeExpanded() { return moduleState.wireframeExpanded; }

    function setFormat(fmt) {
      moduleState.format = AboutPanelDrawingCutouts.normalizeFormat(fmt);
      cancelScheduledRender();
      renderModalUi();
      return moduleState.format;
    }

    function getFormat() { return moduleState.format; }

    function setBoardData(boardSource) {
      moduleState.customBoardSource = boardSource || null;
      moduleState.rowOverrides = Object.create(null);
      moduleState.overridesRev += 1;
      lastTableGeom = null;
      lastWireframeGeom = null;
      ensureBoardModel(true);
      cancelScheduledRender();
      renderModalUi();
      return moduleState.boardModel;
    }

    function refreshFromScene() {
      lastTableGeom = null;
      lastWireframeGeom = null;
      ensureBoardModel(true);
      cancelScheduledRender();
      renderModalUi();
      return moduleState.boardModel;
    }

    function bind() {
      if (typeof document === 'undefined') return api;
      ensureModalDom();

      const openBtn = document.getElementById('btnOpenPanelModal');
      if (openBtn && !openBtn.dataset.eprjPanelBound) {
        openBtn.dataset.eprjPanelBound = '1';
        openBtn.addEventListener('click', (ev) => {
          ev.preventDefault();
          open(undefined, ev.currentTarget);
        });
      }

      if (!moduleState.initialized) {
        if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
          Bus.on('context', () => {
            const curToken = (typeof state !== 'undefined' && state && state.boardToken) ? String(state.boardToken) : '';
            if (curToken !== moduleState.lastBoardToken) {
              moduleState.lastBoardToken = curToken;
              moduleState.edaProbeGen += 1;
              moduleState.edaAttrByRef = Object.create(null);
              moduleState.rowOverrides = Object.create(null);
              moduleState.overridesRev += 1;
              moduleState.boardSig = '';
              moduleState.lastSceneRef = null;
              lastTableGeom = null;
              lastWireframeGeom = null;
            }
            if (isOpen()) refreshFromScene();
          });
        }
        moduleState.initialized = true;
      }

      return api;
    }

    const api = {
      FORMATS,
      CAT_NAMES,
      SHAPE_NAMES,
      bind,
      init: bind,
      open,
      close,
      isOpen,
      setSide,
      getSide,
      setOrigin,
      getOrigin,
      setTolerance,
      getTolerance,
      setClearanceHeight,
      getClearanceHeight,
      setWireframeExpanded,
      isWireframeExpanded,
      setFormat,
      getFormat,
      setBoardData,
      getActiveBoardData: () => ensureBoardModel(false),
      refreshFromScene,
      recognizeCutouts,
      computePanelGeometry,
      generateDXF,
      buildDxf: generateDXF,
      generateSVG,
      buildSvg: generateSVG,
      generatePDF,
      buildPdf: generatePDF,
      generateGerber,
      generateGKO: generateGerber,
      buildGerberGko: generateGerber,
      generateCSV,
      buildCsv: generateCSV,
      generateExport: generateFilePayload,
      generateFilePayload,
      exportFile,
    };

    return api;
  })();
