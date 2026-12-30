  // ===== Shared Pure Utilities: Layer Classification, Physical Units, and Escaping =====

  const LayerUtils = (() => {
    /**
     * Parse the 1-based inner layer index from canonical EasyEDA / KiCad / alias names.
     * Matches `/inner(?:[\s_-]?layer)?[\s_-]?(\d+)/i` (e.g. `InnerLayer1`, `inner_layer_2`,
     * `Inner 3`, `inner2`) as well as `in2`, `signal1`, `plane2`, `mid1`.
     * @param {unknown} layerName
     * @returns {number | null}
     */
    function parseInnerLayerIndex(layerName) {
      const raw = String(layerName == null ? '' : layerName).trim();
      if (!raw) return null;
      const innerMatch = /inner(?:[\s_-]?layer)?[\s_-]?(\d+)/i.exec(raw);
      if (innerMatch) return Number(innerMatch[1]);
      const altMatch = /^(?:in|signal|plane|mid)[\s_-]?(\d+)$/i.exec(raw);
      if (altMatch) return Number(altMatch[1]);
      return null;
    }

    /**
     * Classify a PCB copper layer name into `'top'`, `'bottom'`, or `'inner'`.
     * Empty layer names default to `'top'` to match canvas and preview conventions.
     * @param {unknown} layerName
     * @returns {'top' | 'bottom' | 'inner'}
     */
    function classifyLayerKind(layerName) {
      const low = String(layerName == null ? '' : layerName).trim().toLowerCase();
      const compact = low.replace(/[\s_-]+/g, '');
      if (
        !compact ||
        compact === 'top' ||
        compact === 'toplayer' ||
        compact === 'f.cu' ||
        compact === 'l1' ||
        low === '顶层'
      ) {
        return 'top';
      }
      if (
        compact === 'bottom' ||
        compact === 'bottomlayer' ||
        compact === 'b.cu' ||
        low === '底层'
      ) {
        return 'bottom';
      }
      return 'inner';
    }

    /**
     * Return true if an item's layer matches the active (or fallback) layer.
     * Recognizes `multi`, `multilayer`, `all`, `through`, top/bottom aliases
     * (including `l1`, `f.cu`, `b.cu`, `顶层`, `底层`), and equivalent inner-layer indices.
     * @param {unknown} itemLayer
     * @param {unknown} activeLayer
     * @param {unknown} [fallbackLayer]
     * @returns {boolean}
     */
    function layerMatches(itemLayer, activeLayer, fallbackLayer) {
      if (!itemLayer) return true;
      const eff = activeLayer || fallbackLayer || null;
      if (!eff) return true;
      const a = String(itemLayer).trim().toLowerCase();
      const b = String(eff).trim().toLowerCase();
      if (a === b) return true;
      const ac = a.replace(/[\s_-]+/g, '');
      const bc = b.replace(/[\s_-]+/g, '');
      if (ac === bc) return true;
      if (ac === 'multi' || ac === 'multilayer' || ac === 'all' || ac === 'through') return true;
      if (bc === 'multi' || bc === 'multilayer' || bc === 'all' || bc === 'through') return true;
      const ak = classifyLayerKind(a);
      const bk = classifyLayerKind(b);
      if (ak === bk && (ak === 'top' || ak === 'bottom')) return true;
      const ai = parseInnerLayerIndex(a);
      const bi = parseInnerLayerIndex(b);
      return ai !== null && bi !== null && ai === bi;
    }

    /**
     * Format a PCB layer name for Chinese UI display, e.g. `InnerLayer1` -> `内层 1 (InnerLayer1)`.
     * @param {unknown} layerName
     * @param {unknown} [providedDisplay]
     * @returns {string}
     */
    function formatLayerDisplay(layerName, providedDisplay) {
      if (providedDisplay && String(providedDisplay).trim()) return String(providedDisplay).trim();
      const raw = String(layerName == null ? '' : layerName).trim();
      if (!raw) return '-';
      const low = raw.toLowerCase();
      const compact = low.replace(/[\s_-]+/g, '');
      if (
        compact === 'toplayer' ||
        compact === 'top' ||
        compact === 'f.cu' ||
        compact === 'l1' ||
        low === '顶层'
      ) {
        return low === '顶层' ? '顶层' : '顶层 (' + raw + ')';
      }
      if (
        compact === 'bottomlayer' ||
        compact === 'bottom' ||
        compact === 'b.cu' ||
        low === '底层'
      ) {
        return low === '底层' ? '底层' : '底层 (' + raw + ')';
      }
      const innerIdx = parseInnerLayerIndex(raw);
      if (innerIdx !== null) return '内层 ' + innerIdx + ' (' + raw + ')';
      const lMatch = /^l[\s_-]?(\d+)$/i.exec(raw);
      if (lMatch) return '内层 ' + lMatch[1] + ' (' + raw + ')';
      return raw;
    }

    /**
     * Classify a component/feature layer into an exterior board side (`'top'`, `'bottom'`, or `'both'`)
     * for panel-drawing cutout rendering.
     *
     * Note: Panel cutouts only exist on exterior faces (`'top'`, `'bottom'`, or `'both'`).
     * Inner copper layers (e.g. `InnerLayer1`–`InnerLayer4`) intentionally fall back to `'top'`
     * to preserve the panel-drawing cutout rendering contract.
     * @param {unknown} layerStr
     * @returns {'top' | 'bottom' | 'both'}
     */
    function classifySideFromLayer(layerStr) {
      const s = String(layerStr == null ? '' : layerStr).trim().toLowerCase();
      if (!s) return 'top';
      if (
        s.indexOf('multi') >= 0 ||
        s.indexOf('both') >= 0 ||
        s.indexOf('all') >= 0 ||
        s.indexOf('through') >= 0
      ) {
        return 'both';
      }
      if (
        classifyLayerKind(s) === 'bottom' ||
        s.indexOf('bottom') >= 0 ||
        s.indexOf('底') >= 0 ||
        s === 'back' ||
        s === '2'
      ) {
        return 'bottom';
      }
      return 'top';
    }

    return {
      parseInnerLayerIndex,
      classifyLayerKind,
      layerMatches,
      formatLayerDisplay,
      classifySideFromLayer,
    };
  })();

  const UnitUtils = (() => {
    const MM_PER_INCH = 25.4;
    const MM_PER_MIL = MM_PER_INCH / 1000;
    const MIL_PER_MM = 1000 / MM_PER_INCH;
    const PT_PER_MM = 72 / MM_PER_INCH;

    /**
     * Convert millimeters to mils.
     * @param {number} mm
     * @returns {number}
     */
    function mmToMil(mm) {
      return Number(mm) * MIL_PER_MM;
    }

    /**
     * Convert mils to millimeters.
     * @param {number} mil
     * @returns {number}
     */
    function milToMm(mil) {
      return Number(mil) * MM_PER_MIL;
    }

    /**
     * Convert millimeters to pixels at the given DPI.
     * @param {number} mm
     * @param {number} dpi
     * @returns {number}
     */
    function mmToPxAtDpi(mm, dpi) {
      return (Number(mm) / MM_PER_INCH) * Number(dpi);
    }

    return {
      MM_PER_INCH,
      MM_PER_MIL,
      MIL_PER_MM,
      PT_PER_MM,
      mmToMil,
      milToMm,
      mmToPxAtDpi,
    };
  })();

  const EscapeUtils = (() => {
    /**
     * Escape all 5 HTML special characters (`&`, `<`, `>`, `"`, `'`).
     * @param {unknown} val
     * @returns {string}
     */
    function escapeHtml(val) {
      return String(val == null ? '' : val)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }

    /**
     * Escape all 5 XML special characters (`&`, `<`, `>`, `"`, `'`).
     * @param {unknown} val
     * @returns {string}
     */
    function escapeXml(val) {
      return String(val == null ? '' : val)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&apos;');
    }

    /**
     * Escape a CSV cell value, quoting cells that contain `"`, `,`, `\r`, or `\n`.
     * @param {unknown} val
     * @returns {string}
     */
    function escapeCsv(val) {
      const s = String(val == null ? '' : val);
      return /[",\r\n]/.test(s) ? ('"' + s.replace(/"/g, '""') + '"') : s;
    }

    return {
      escapeHtml,
      escapeXml,
      escapeCsv,
    };
  })();
