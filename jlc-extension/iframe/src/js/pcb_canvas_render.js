  // ===== 2D PCB Canvas Spatial Index & Vector Rendering Passes Composer =====
  const PcbCanvasRender = (() => {
    function _loadSibling(file, globalKey) {
      if (typeof loadSibling === 'function') return loadSibling(file, globalKey);
      if (typeof globalThis !== 'undefined' && globalThis[globalKey]) return globalThis[globalKey];
      return null;
    }

    /** @type {typeof PcbCanvasSpatial} */
    const _spatial = (typeof PcbCanvasSpatial !== 'undefined')
      ? PcbCanvasSpatial
      : _loadSibling('pcb_canvas_spatial.js', 'PcbCanvasSpatial');
    /** @type {typeof PcbCanvasRenderField} */
    const _fieldPasses = (typeof PcbCanvasRenderField !== 'undefined')
      ? PcbCanvasRenderField
      : _loadSibling('pcb_canvas_render_field.js', 'PcbCanvasRenderField');
    /** @type {typeof PcbCanvasRenderBoard} */
    const _boardPasses = (typeof PcbCanvasRenderBoard !== 'undefined')
      ? PcbCanvasRenderBoard
      : _loadSibling('pcb_canvas_render_board.js', 'PcbCanvasRenderBoard');
    /** @type {typeof PcbCanvasRenderCopper} */
    const _copperPasses = (typeof PcbCanvasRenderCopper !== 'undefined')
      ? PcbCanvasRenderCopper
      : _loadSibling('pcb_canvas_render_copper.js', 'PcbCanvasRenderCopper');
    /** @type {typeof PcbCanvasRenderComponents} */
    const _compPasses = (typeof PcbCanvasRenderComponents !== 'undefined')
      ? PcbCanvasRenderComponents
      : _loadSibling('pcb_canvas_render_components.js', 'PcbCanvasRenderComponents');
    /** @type {typeof PcbCanvasRenderOverlays} */
    const _overlayPasses = (typeof PcbCanvasRenderOverlays !== 'undefined')
      ? PcbCanvasRenderOverlays
      : _loadSibling('pcb_canvas_render_overlays.js', 'PcbCanvasRenderOverlays');

    const passes = Object.assign(
      {},
      _spatial.passes,
      _fieldPasses.passes,
      _boardPasses.passes,
      _copperPasses.passes,
      _compPasses.passes,
      _overlayPasses.passes,
    );

    function attachTo(proto) {
      Object.assign(proto, passes);
    }

    // Attach once so every engine inherits the same render passes and method signatures.
    const RenderBase = /** @type {new () => typeof passes} */ (class {});
    attachTo(RenderBase.prototype);

    const api = {
      RenderBase,
      attachTo,
      createSpatialGrid: _spatial.createSpatialGrid,
      ensureBucketSpatial: _spatial.ensureBucketSpatial,
      querySpatialRange: _spatial.querySpatialRange,
    };

    if (typeof globalThis !== 'undefined' && typeof window === 'undefined') {
      Object.assign(globalThis, { PcbCanvasRender: api });
    }
    if (typeof module !== 'undefined' && module.exports) {
      Object.assign(module, { exports: api });
    }
    return api;
  })();
