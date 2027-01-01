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

  const BlinkUtils = (() => {
    const MIN_HZ = 0.5;
    const DEFAULT_HZ = 1.0;
    const MAX_HZ = 2.0;
    const STEP_HZ = 0.25;
    const MIN_HALF_CYCLE_MS = 250;
    const REDUCED_MOTION_QUERY = '(prefers-reduced-motion: reduce)';

    /**
     * Clamp a blink frequency (Hz) into the WCAG 2.2 SC 2.3.1 safe range [0.5, 2.0].
     * Non-finite or non-positive values fall back to DEFAULT_HZ (1.0 Hz).
     * @param {unknown} rawHz
     * @returns {number}
     */
    function clampBlinkHz(rawHz) {
      const n = Number(rawHz);
      if (!Number.isFinite(n) || n <= 0) return DEFAULT_HZ;
      return Math.min(MAX_HZ, Math.max(MIN_HZ, n));
    }

    /**
     * Compute the safe half-cycle interval in milliseconds (minimum 250 ms for 2.0 Hz).
     * @param {unknown} rawHz
     * @returns {number}
     */
    function blinkHalfCycleMs(rawHz) {
      return Math.max(MIN_HALF_CYCLE_MS, 500 / clampBlinkHz(rawHz));
    }

    /**
     * Format a clamped blink frequency value string (e.g. '1.0', '0.75', '2.0').
     * @param {unknown} rawHz
     * @returns {string}
     */
    function formatBlinkHzValue(rawHz) {
      const hz = clampBlinkHz(rawHz);
      return Number.isInteger(hz * 2) ? hz.toFixed(1) : hz.toFixed(2);
    }

    /**
     * Format a clamped blink frequency with Hz unit (e.g. '1.0 Hz', '1.25 Hz').
     * @param {unknown} rawHz
     * @returns {string}
     */
    function formatBlinkHz(rawHz) {
      return formatBlinkHzValue(rawHz) + ' Hz';
    }

    /**
     * Return true when the user prefers reduced motion via media query.
     * @returns {boolean}
     */
    function prefersReducedMotion() {
      return typeof window !== 'undefined' &&
        typeof window.matchMedia === 'function' &&
        Boolean(window.matchMedia(REDUCED_MOTION_QUERY).matches);
    }

    /**
     * Return the initial blink playback state (paused when reduced motion is active).
     * @returns {boolean}
     */
    function defaultBlinkPlaying() {
      return !prefersReducedMotion();
    }

    /**
     * Subscribe to prefers-reduced-motion media query changes with legacy addListener fallback.
     * @param {(matches: boolean) => void} onChange
     * @returns {() => void}
     */
    function subscribeReducedMotion(onChange) {
      if (typeof window === 'undefined' || typeof window.matchMedia !== 'function' || typeof onChange !== 'function') {
        return () => {};
      }
      const mql = window.matchMedia(REDUCED_MOTION_QUERY);
      if (!mql) return () => {};
      const handler = (ev) => {
        onChange(Boolean(ev && typeof ev.matches === 'boolean' ? ev.matches : mql.matches));
      };
      if (typeof mql.addEventListener === 'function') {
        mql.addEventListener('change', handler);
        return () => {
          if (typeof mql.removeEventListener === 'function') {
            mql.removeEventListener('change', handler);
          }
        };
      }
      if (typeof mql.addListener === 'function') {
        mql.addListener(handler);
        return () => {
          if (typeof mql.removeListener === 'function') {
            mql.removeListener(handler);
          }
        };
      }
      return () => {};
    }

    return {
      MIN_HZ,
      DEFAULT_HZ,
      MAX_HZ,
      STEP_HZ,
      MIN_HALF_CYCLE_MS,
      REDUCED_MOTION_QUERY,
      clampBlinkHz,
      blinkHalfCycleMs,
      formatBlinkHzValue,
      formatBlinkHz,
      prefersReducedMotion,
      defaultBlinkPlaying,
      subscribeReducedMotion,
    };
  })();

  /**
   * Trigger a browser file download for a Blob (or fallback dataUrl) and always
   * release the created object URL via `URL.revokeObjectURL`.
   * @param {Blob | null | undefined} blob
   * @param {string} filename
   * @param {{ revokeDelayMs?: number, dataUrl?: string }} [opts]
   * @returns {boolean}
   */
  function downloadBlob(blob, filename, opts) {
    const o = opts || {};
    const hasBlob = Boolean(blob);
    const url = hasBlob ? URL.createObjectURL(/** @type {Blob} */ (blob)) : (o.dataUrl || '');
    if (!url) return false;
    const revokeDelayMs = Number.isFinite(o.revokeDelayMs) ? Number(o.revokeDelayMs) : 1500;
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    if (a.style) a.style.display = 'none';
    const body = document.body;
    try {
      if (body && typeof body.appendChild === 'function') body.appendChild(a);
      a.click();
    } finally {
      if (typeof a.remove === 'function') {
        a.remove();
      } else if (body && typeof body.removeChild === 'function' && a.parentNode === body) {
        body.removeChild(a);
      }
      if (hasBlob && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
        if (typeof setTimeout === 'function') {
          setTimeout(() => URL.revokeObjectURL(url), revokeDelayMs);
        } else {
          URL.revokeObjectURL(url);
        }
      }
    }
    return true;
  }

  /**
   * JSON-safe deep clone utility with graceful fallback.
   * @template T
   * @param {T} val
   * @returns {T}
   */
  function deepClone(val) {
    try {
      return JSON.parse(JSON.stringify(val));
    } catch (_e) {
      return val;
    }
  }

  /**
   * Safely read the panel `state` object if initialized, otherwise return `fallback` (default `null`).
   * @param {any} [fallback]
   * @returns {any}
   */
  function getStateSafe(fallback) {
    return typeof state !== 'undefined' && state ? state : (arguments.length > 0 ? fallback : null);
  }

  /**
   * Find the closest matching HTMLElement ancestor for a DOM event target.
   * @param {Event} event
   * @param {string} selector
   * @returns {HTMLElement | null}
   */
  function closestControl(event, selector) {
    const match = event && event.target instanceof Element ? event.target.closest(selector) : null;
    return match instanceof HTMLElement ? match : null;
  }

  /**
   * Resolve a sibling classic script in Node/CommonJS test environments when not already in scope.
   * @param {string} file
   * @param {string} globalKey
   * @returns {any}
   */
  function loadSibling(file, globalKey) {
    if (typeof globalThis !== 'undefined' && globalThis[globalKey]) return globalThis[globalKey];
    if (typeof require === 'function') {
      const candidates = ['./' + file, './jlc-extension/iframe/src/js/' + file, './iframe/src/js/' + file];
      for (let i = 0; i < candidates.length; i += 1) {
        try {
          const load = require;
          const loaded = load(candidates[i]);
          if (typeof globalThis !== 'undefined' && globalThis[globalKey]) return globalThis[globalKey];
          if (loaded && Object.keys(loaded).length > 0) return loaded;
        } catch (_e) { /* try next */ }
      }
    }
    return null;
  }
