  // ===== Shared EDS Series-Style Helper =====
  // Zero-dependency color-blind accessible curve encoding shared across
  // MultiCurveChart (gnd_charts.js), transient thermal T(t) (physics_thermal.js),
  // and 1D thermal cross-section profiles (thermal_section.js).
  // All colors reference EDS --series-1..6 CSS custom properties (no raw hex values).
  const SeriesStyles = (function createSeriesStyles() {
    /** @type {readonly string[]} */
    const SERIES_TOKENS = Object.freeze([
      '--series-1',
      '--series-2',
      '--series-3',
      '--series-4',
      '--series-5',
      '--series-6',
    ]);
    /** @type {readonly string[]} */
    const SERIES_DASH = Object.freeze(['', '6 3', '2 2', '8 3 2 3', '10 3', '4 2 2 2']);
    /** @type {readonly (readonly number[])[]} */
    const SERIES_DASH_ARRAYS = Object.freeze([
      Object.freeze([]),
      Object.freeze([6, 3]),
      Object.freeze([2, 2]),
      Object.freeze([8, 3, 2, 3]),
      Object.freeze([10, 3]),
      Object.freeze([4, 2, 2, 2]),
    ]);
    /** @type {readonly ('circle' | 'square' | 'diamond' | 'triangle')[]} */
    const SERIES_MARKERS = Object.freeze([
      'circle',
      'square',
      'diamond',
      'triangle',
      'circle',
      'square',
    ]);

    /**
     * Normalize a series index into [0, SERIES_TOKENS.length - 1].
     * @param {number} idx
     * @returns {number}
     */
    function normIndex(idx) {
      const n = SERIES_TOKENS.length;
      const k = Math.trunc(Number(idx) || 0);
      return ((k % n) + n) % n;
    }

    /**
     * Return canonical EDS style metadata for a series index.
     * @param {number} idx
     */
    function getStyle(idx) {
      const i = normIndex(idx);
      const token = SERIES_TOKENS[i];
      return {
        index: i,
        token,
        cssVar: 'var(' + token + ')',
        className: 's-' + i,
        dash: SERIES_DASH[i],
        dashArray: /** @type {number[]} */ ([...SERIES_DASH_ARRAYS[i]]),
        marker: SERIES_MARKERS[i],
      };
    }

    /**
     * Resolve the computed CSS color value for a series token on the document root.
     * Falls back to `var(--series-N)` when computed styles are unavailable.
     * @param {number} idx
     * @param {CSSStyleDeclaration | null} [computedStyle]
     * @returns {string}
     */
    function resolveColor(idx, computedStyle) {
      const style = getStyle(idx);
      const cs = computedStyle !== undefined
        ? computedStyle
        : (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function' && typeof document !== 'undefined' && document.documentElement
          ? window.getComputedStyle(document.documentElement)
          : null);
      const val = cs ? cs.getPropertyValue(style.token).trim() : '';
      return val || style.cssVar;
    }

    /**
     * Render an SVG marker shape (`circle`, `square`, `diamond`, or `triangle`).
     * Supports either a class suffix string (e.g. `'s-0'` for `.eds-mc-pt`) or an
     * options object `{ fill, stroke, className }` for inline CSS-variable styling.
     * @param {string} kind
     * @param {number} cx
     * @param {number} cy
     * @param {string | { fill?: string, stroke?: string, strokeWidth?: number, className?: string }} [clsOrOpts]
     * @param {number} [rScale]
     * @returns {string}
     */
    function markerSvg(kind, cx, cy, clsOrOpts, rScale) {
      const x = Number(cx);
      const y = Number(cy);
      const s = Number(rScale) || 1;
      let attr = '';
      if (typeof clsOrOpts === 'string') {
        attr = 'class="eds-mc-pt ' + clsOrOpts + '"';
      } else if (clsOrOpts && typeof clsOrOpts === 'object') {
        const parts = [];
        if (clsOrOpts.className) parts.push('class="' + clsOrOpts.className + '"');
        if (clsOrOpts.fill) parts.push('fill="' + clsOrOpts.fill + '"');
        if (clsOrOpts.stroke) parts.push('stroke="' + clsOrOpts.stroke + '"');
        if (clsOrOpts.strokeWidth != null) parts.push('stroke-width="' + clsOrOpts.strokeWidth + '"');
        else if (clsOrOpts.stroke) parts.push('stroke-width="1"');
        attr = parts.join(' ');
      }
      const attrPrefix = attr ? (attr + ' ') : '';
      if (kind === 'square') {
        const half = 3 * s;
        return '<rect ' + attrPrefix + 'x="' + (x - half).toFixed(1) + '" y="' + (y - half).toFixed(1) + '" width="' + (half * 2).toFixed(1) + '" height="' + (half * 2).toFixed(1) + '"/>';
      }
      if (kind === 'diamond') {
        const d = 3.8 * s;
        const pts = [
          x.toFixed(1) + ',' + (y - d).toFixed(1),
          (x + d).toFixed(1) + ',' + y.toFixed(1),
          x.toFixed(1) + ',' + (y + d).toFixed(1),
          (x - d).toFixed(1) + ',' + y.toFixed(1),
        ].join(' ');
        return '<polygon ' + attrPrefix + 'points="' + pts + '"/>';
      }
      if (kind === 'triangle') {
        const dx = 3.6 * s;
        const dyTop = 3.8 * s;
        const dyBot = 3.2 * s;
        const pts = [
          x.toFixed(1) + ',' + (y - dyTop).toFixed(1),
          (x + dx).toFixed(1) + ',' + (y + dyBot).toFixed(1),
          (x - dx).toFixed(1) + ',' + (y + dyBot).toFixed(1),
        ].join(' ');
        return '<polygon ' + attrPrefix + 'points="' + pts + '"/>';
      }
      return '<circle ' + attrPrefix + 'cx="' + x.toFixed(1) + '" cy="' + y.toFixed(1) + '" r="' + (3.2 * s).toFixed(1) + '"/>';
    }

    /**
     * Render a 20x10 SVG legend swatch showing line color, dash pattern, and marker shape.
     * Pass `{ inlineStyle: true }` when rendering outside `.eds-mc-wrap` stylesheets.
     * @param {number} idx
     * @param {{ inlineStyle?: boolean }} [opts]
     * @returns {string}
     */
    function legendSwatchSvg(idx, opts) {
      const style = getStyle(idx);
      const dashAttr = style.dash ? ' stroke-dasharray="' + style.dash + '"' : '';
      if (opts && opts.inlineStyle) {
        return '<svg class="th-lg-swatch" width="20" height="10" viewBox="0 0 20 10" aria-hidden="true">' +
          '<line x1="1" y1="5" x2="19" y2="5" stroke="' + style.cssVar + '" stroke-width="2" fill="none"' + dashAttr + '/>' +
          markerSvg(style.marker, 10, 5, { fill: style.cssVar, stroke: 'var(--bg-recessed)', strokeWidth: 1 }, 0.85) +
        '</svg>';
      }
      return '<svg width="20" height="10" viewBox="0 0 20 10" aria-hidden="true">' +
        '<line class="eds-mc-line ' + style.className + '" x1="1" y1="5" x2="19" y2="5"' + dashAttr + '/>' +
        markerSvg(style.marker, 10, 5, style.className) +
      '</svg>';
    }

    /**
     * Draw a matching series point marker on a 2D Canvas context.
     * @param {CanvasRenderingContext2D} ctx
     * @param {string} kind
     * @param {number} x
     * @param {number} y
     * @param {number} radius
     * @param {string} fillColor
     * @param {string} [strokeColor]
     */
    function drawCanvasMarker(ctx, kind, x, y, radius, fillColor, strokeColor) {
      const r = Number(radius) || 3;
      ctx.save();
      if (typeof ctx.setLineDash === 'function') ctx.setLineDash([]);
      ctx.fillStyle = fillColor;
      if (strokeColor) {
        ctx.strokeStyle = strokeColor;
        ctx.lineWidth = 1;
      }
      ctx.beginPath();
      if (kind === 'square') {
        ctx.rect(x - r, y - r, r * 2, r * 2);
      } else if (kind === 'diamond') {
        const d = r * 1.2;
        ctx.moveTo(x, y - d);
        ctx.lineTo(x + d, y);
        ctx.lineTo(x, y + d);
        ctx.lineTo(x - d, y);
        ctx.closePath();
      } else if (kind === 'triangle') {
        const dx = r * 1.15;
        const dyTop = r * 1.2;
        const dyBot = r;
        ctx.moveTo(x, y - dyTop);
        ctx.lineTo(x + dx, y + dyBot);
        ctx.lineTo(x - dx, y + dyBot);
        ctx.closePath();
      } else {
        ctx.arc(x, y, r, 0, Math.PI * 2);
      }
      ctx.fill();
      if (strokeColor) ctx.stroke();
      ctx.restore();
    }

    return Object.freeze({
      SERIES_TOKENS,
      SERIES_DASH,
      SERIES_DASH_ARRAYS,
      SERIES_MARKERS,
      getStyle,
      resolveColor,
      markerSvg,
      legendSwatchSvg,
      drawCanvasMarker,
    });
  })();
