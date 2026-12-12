  // ===== Implicit Blind Watermark (EpWatermark) & Zero-PII Loopback Telemetry (EpTelemetry) =====
  // Pure offline vanilla JS (zero external URLs, zero raw hex colors, font-size >= 11px).
  // Loopback-only transport validated through getValidatedBridgeBase().

  var EpWatermark = (() => {
    const OVERLAY_ID = 'epWmOverlay';
    const DEFAULT_TILE_SIZE = 128;
    const DATA_URI_PNG_PREFIX = 'data:image/png;base64,';
    // Unicode Variation Selectors Supplement (U+E0100..U+E010F) in UTF-16 surrogate form
    const ZW_FRAMED_RE = /\u2060(?:\uDB40[\uDD00-\uDD0F]){32}\u2060/g;
    const ZW_BARE_RE = /(?:\uDB40[\uDD00-\uDD0F]){32}/g;
    const NUMERIC_CELL_RE = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/;

    let currentSpec = null;
    let tileImage = null;
    let tileImageReady = false;
    let tileImageUri = '';
    let cachedTileDelta = null;
    let cachedDeltaB64 = '';
    let overlayAttrObserver = null;
    let overlayBodyObserver = null;
    let lastAppliedCssText = '';
    let copyHookBound = false;
    let internalCopyDepth = 0;

    function createEmptySpec() {
      return {
        version: 1,
        tile_size: DEFAULT_TILE_SIZE,
        seal: '',
        screen_seal: '',
        zero_width_token: '',
        overlay_data_uri: '',
        overlay_png_base64: '',
        tile_delta_nibble_b64: '',
        install_fp: '',
        build_fp: '',
        epoch_minute: 0,
      };
    }

    function normalizeSpec(raw) {
      if (!raw || typeof raw !== 'object') return null;
      const tileSizeNum = Number(raw.tile_size);
      const tileSize = Number.isFinite(tileSizeNum) && tileSizeNum >= 16 && tileSizeNum <= 512
        ? Math.floor(tileSizeNum)
        : DEFAULT_TILE_SIZE;
      const overlayB64 = typeof raw.overlay_png_base64 === 'string' ? raw.overlay_png_base64.trim() : '';
      let overlayUri = typeof raw.overlay_data_uri === 'string' ? raw.overlay_data_uri.trim() : '';
      if (overlayUri && overlayUri.indexOf(DATA_URI_PNG_PREFIX) !== 0) {
        // Strictly reject non-data PNG URIs to preserve 100% offline invariant.
        overlayUri = '';
      }
      if (!overlayUri && overlayB64 && /^[A-Za-z0-9+/=]+$/.test(overlayB64)) {
        overlayUri = DATA_URI_PNG_PREFIX + overlayB64;
      }
      return {
        version: Number.isFinite(Number(raw.version)) ? Number(raw.version) : 1,
        tile_size: tileSize,
        seal: typeof raw.seal === 'string' ? raw.seal : '',
        screen_seal: typeof raw.screen_seal === 'string' ? raw.screen_seal : '',
        zero_width_token: typeof raw.zero_width_token === 'string' ? raw.zero_width_token : '',
        overlay_data_uri: overlayUri,
        overlay_png_base64: overlayB64,
        tile_delta_nibble_b64: typeof raw.tile_delta_nibble_b64 === 'string' ? raw.tile_delta_nibble_b64.trim() : '',
        install_fp: typeof raw.install_fp === 'string' ? raw.install_fp : '',
        build_fp: typeof raw.build_fp === 'string' ? raw.build_fp : '',
        epoch_minute: Number.isFinite(Number(raw.epoch_minute)) ? Number(raw.epoch_minute) : 0,
      };
    }

    function buildOverlayCssText() {
      const ts = (currentSpec && currentSpec.tile_size) || DEFAULT_TILE_SIZE;
      const uri = (currentSpec && currentSpec.overlay_data_uri) || '';
      return (
        'position:fixed !important;' +
        'inset:0 !important;' +
        'width:100% !important;' +
        'height:100% !important;' +
        'pointer-events:none !important;' +
        'user-select:none !important;' +
        'z-index:2147483640 !important;' +
        'opacity:1 !important;' +
        'visibility:visible !important;' +
        'display:block !important;' +
        'background-repeat:repeat !important;' +
        'background-position:0 0 !important;' +
        'background-size:' + ts + 'px ' + ts + 'px !important;' +
        (uri ? ('background-image:url("' + uri + '") !important;') : 'background-image:none !important;')
      );
    }

    function enforceOverlayElement(el) {
      if (!el) return;
      if (overlayAttrObserver) {
        try { overlayAttrObserver.disconnect(); } catch (_e) { /* ignore */ }
      }
      try {
        if (el.id !== OVERLAY_ID) el.id = OVERLAY_ID;
        if (el.getAttribute('aria-hidden') !== 'true') el.setAttribute('aria-hidden', 'true');
        if (el.hasAttribute('hidden')) el.removeAttribute('hidden');
        if (el.className) el.className = '';
        el.style.cssText = buildOverlayCssText();
        lastAppliedCssText = el.style.cssText;
      } catch (_e) {
        // Ignore DOM mutation errors in constrained environments
      }
      attachOverlayObservers(el);
    }

    function attachOverlayObservers(el) {
      if (typeof MutationObserver === 'undefined' || typeof document === 'undefined' || !document.body) {
        return;
      }
      if (!overlayAttrObserver) {
        overlayAttrObserver = new MutationObserver(() => {
          const cur = document.getElementById(OVERLAY_ID);
          if (!cur) {
            mountOverlay();
            return;
          }
          if (
            cur.style.cssText !== lastAppliedCssText ||
            cur.getAttribute('aria-hidden') !== 'true' ||
            cur.hasAttribute('hidden') ||
            cur.className !== ''
          ) {
            enforceOverlayElement(cur);
          }
        });
      }
      try {
        overlayAttrObserver.observe(el, {
          attributes: true,
          attributeFilter: ['style', 'class', 'hidden', 'id', 'aria-hidden'],
        });
      } catch (_e) {
        // Ignore observer errors
      }

      if (!overlayBodyObserver) {
        overlayBodyObserver = new MutationObserver(() => {
          if (!document.body) return;
          if (!document.getElementById(OVERLAY_ID)) {
            mountOverlay();
          }
        });
        try {
          overlayBodyObserver.observe(document.body, { childList: true });
        } catch (_e) {
          // Ignore observer errors
        }
      }
    }

    function mountOverlay() {
      if (typeof document === 'undefined') return false;
      if (!document.body) {
        if (document.readyState === 'loading') {
          document.addEventListener('DOMContentLoaded', () => { mountOverlay(); }, { once: true });
        }
        return false;
      }
      let el = document.getElementById(OVERLAY_ID);
      if (!el) {
        try {
          el = document.createElement('div');
          el.id = OVERLAY_ID;
          el.setAttribute('aria-hidden', 'true');
          document.body.appendChild(el);
          if (overlayBodyObserver && typeof overlayBodyObserver.takeRecords === 'function') {
            overlayBodyObserver.takeRecords();
          }
        } catch (_e) {
          return false;
        }
      }
      enforceOverlayElement(el);
      return true;
    }

    function loadTileImage(dataUri) {
      if (!dataUri || dataUri.indexOf(DATA_URI_PNG_PREFIX) !== 0) return;
      if (dataUri === tileImageUri && tileImageReady && tileImage) return;
      if (typeof Image === 'undefined') return;
      tileImageUri = dataUri;
      tileImageReady = false;
      try {
        const img = new Image();
        img.onload = () => {
          if (tileImageUri !== dataUri) return;
          tileImage = img;
          tileImageReady = true;
          if (typeof scheduleHeatmapRender === 'function') {
            scheduleHeatmapRender();
          }
          if (typeof TopologyWorkbench !== 'undefined' && TopologyWorkbench.isOpen()) TopologyWorkbench.redraw();
          if (typeof GndWorkbench !== 'undefined' && GndWorkbench && typeof GndWorkbench.isOpen === 'function' && GndWorkbench.isOpen() && typeof GndWorkbench.renderFieldCanvas === 'function') {
            GndWorkbench.renderFieldCanvas();
          }
        };
        img.onerror = () => {
          if (tileImageUri === dataUri) {
            tileImageReady = false;
          }
        };
        img.src = dataUri;
      } catch (_e) {
        tileImageReady = false;
      }
    }

    function unpackTileDelta() {
      const b64 = currentSpec && currentSpec.tile_delta_nibble_b64;
      if (!b64 || typeof atob !== 'function') return null;
      if (cachedTileDelta && cachedDeltaB64 === b64) return cachedTileDelta;
      try {
        const ts = currentSpec.tile_size || DEFAULT_TILE_SIZE;
        const raw = atob(b64);
        const expectedBytes = Math.floor((ts * ts) / 2);
        if (raw.length !== expectedBytes) return null;
        const out = new Int8Array(ts * ts);
        for (let i = 0; i < raw.length; i += 1) {
          const byteVal = raw.charCodeAt(i);
          out[i * 2] = ((byteVal >> 4) & 15) - 8;
          out[i * 2 + 1] = (byteVal & 15) - 8;
        }
        cachedTileDelta = out;
        cachedDeltaB64 = b64;
        return out;
      } catch (_e) {
        return null;
      }
    }

    function applySpec(spec) {
      const normalized = normalizeSpec(spec);
      if (!normalized) return currentSpec || createEmptySpec();
      currentSpec = normalized;
      if (normalized.tile_delta_nibble_b64 !== cachedDeltaB64) {
        cachedTileDelta = null;
        cachedDeltaB64 = '';
      }
      if (typeof document !== 'undefined' && document.documentElement && normalized.seal) {
        try {
          document.documentElement.setAttribute('data-ep-seal', normalized.seal);
        } catch (_e) {
          // Ignore attribute write error
        }
      }
      if (normalized.overlay_data_uri) {
        loadTileImage(normalized.overlay_data_uri);
      }
      mountOverlay();
      return currentSpec;
    }

    function getSpec() {
      return currentSpec ? Object.assign({}, currentSpec) : createEmptySpec();
    }

    function hasSpec() {
      return Boolean(currentSpec && (currentSpec.overlay_data_uri || currentSpec.zero_width_token || currentSpec.seal));
    }

    function stampCanvasTile(ctx, width, height) {
      if (!ctx || typeof ctx.createPattern !== 'function' || typeof ctx.fillRect !== 'function') {
        return false;
      }
      if (!tileImageReady || !tileImage) return false;
      const w = Number.isFinite(Number(width)) && Number(width) > 0
        ? Number(width)
        : (ctx.canvas ? Number(ctx.canvas.width) : 0);
      const h = Number.isFinite(Number(height)) && Number(height) > 0
        ? Number(height)
        : (ctx.canvas ? Number(ctx.canvas.height) : 0);
      if (!(w > 0 && h > 0)) return false;
      try {
        ctx.save();
        const pattern = ctx.createPattern(tileImage, 'repeat');
        if (!pattern) {
          ctx.restore();
          return false;
        }
        ctx.globalAlpha = 1;
        ctx.globalCompositeOperation = 'source-over';
        ctx.fillStyle = pattern;
        ctx.fillRect(0, 0, w, h);
        ctx.restore();
        return true;
      } catch (_e) {
        try { ctx.restore(); } catch (_e2) { /* ignore */ }
        return false;
      }
    }

    function applyToCanvas(canvas) {
      if (!canvas || typeof canvas.getContext !== 'function') return false;
      const ctx = canvas.getContext('2d');
      if (!ctx) return false;
      const w = canvas.width | 0;
      const h = canvas.height | 0;
      if (w < 1 || h < 1) return false;
      if (tileImageReady && tileImage) {
        ctx.save();
        if (typeof ctx.setTransform === 'function') ctx.setTransform(1, 0, 0, 1, 0, 0);
        const ok = stampCanvasTile(ctx, w, h);
        ctx.restore();
        if (ok) return true;
      }
      const delta = unpackTileDelta();
      if (!delta || typeof ctx.getImageData !== 'function' || typeof ctx.putImageData !== 'function') {
        return false;
      }
      try {
        const ts = (currentSpec && currentSpec.tile_size) || DEFAULT_TILE_SIZE;
        const img = ctx.getImageData(0, 0, w, h);
        const data = img.data;
        for (let y = 0; y < h; y += 1) {
          const rowOff = (y % ts) * ts;
          for (let x = 0; x < w; x += 1) {
            const dv = delta[rowOff + (x % ts)];
            if (!dv) continue;
            const idx = (y * w + x) * 4;
            const r = data[idx] + dv;
            const g = data[idx + 1] + dv;
            const b = data[idx + 2] + dv;
            data[idx] = r < 0 ? 0 : (r > 255 ? 255 : r);
            data[idx + 1] = g < 0 ? 0 : (g > 255 ? 255 : g);
            data[idx + 2] = b < 0 ? 0 : (b > 255 ? 255 : b);
          }
        }
        ctx.putImageData(img, 0, 0);
        return true;
      } catch (_e) {
        return false;
      }
    }

    function exportWatermarkedPng(canvas, filename) {
      if (!canvas || typeof document === 'undefined' || !document.createElement) return false;
      try {
        const w = canvas.width | 0;
        const h = canvas.height | 0;
        if (w < 1 || h < 1) return false;
        const outCanvas = document.createElement('canvas');
        outCanvas.width = w;
        outCanvas.height = h;
        const octx = outCanvas.getContext('2d');
        if (!octx) return false;
        octx.drawImage(canvas, 0, 0);
        applyToCanvas(outCanvas);
        const dataUrl = outCanvas.toDataURL('image/png');
        const a = document.createElement('a');
        a.href = dataUrl;
        a.download = filename || 'eprjphys-canvas.png';
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
          const ws = (typeof Router !== 'undefined' && Router && typeof Router.current === 'function')
            ? Router.current()
            : 'unknown';
          EpTelemetry.track('artifact.export', { ws, format: 'png' });
        }
        return true;
      } catch (_e) {
        return false;
      }
    }

    function stripTextWatermark(text) {
      return String(text == null ? '' : text)
        .replace(ZW_FRAMED_RE, '')
        .replace(ZW_BARE_RE, '');
    }

    function splitLinesKeepEnds(str) {
      const out = [];
      const re = /[^\r\n]*(?:\r\n|\n|$)/g;
      let m;
      while ((m = re.exec(str)) !== null) {
        if (m[0] === '' && m.index === str.length) break;
        out.push(m[0]);
        if (m[0] === '') re.lastIndex += 1;
      }
      return out;
    }

    function weaveText(text, opts) {
      const raw = String(text == null ? '' : text);
      const token = currentSpec && currentSpec.zero_width_token;
      if (!token) return raw;
      const base = stripTextWatermark(raw);
      if (!base) return token;

      const limit = Math.max(1, Number(opts && opts.maxAnchors) || 6);
      const lines = splitLinesKeepEnds(base);
      let inFence = false;
      const headingIndices = [];
      const proseIndices = [];

      for (let i = 0; i < lines.length; i += 1) {
        const trimmed = lines[i].trim();
        if (trimmed.indexOf('```') === 0 || trimmed.indexOf('~~~') === 0) {
          inFence = !inFence;
          continue;
        }
        if (inFence || !trimmed) continue;
        if (trimmed.charAt(0) === '#') {
          headingIndices.push(i);
        } else if (
          trimmed.charAt(0) !== '|' &&
          trimmed.indexOf('---') !== 0 &&
          trimmed.indexOf('===') !== 0 &&
          trimmed.indexOf('<!--') !== 0
        ) {
          proseIndices.push(i);
        }
      }

      const chosen = [];
      for (let i = 0; i < headingIndices.length && chosen.length < limit; i += 1) {
        chosen.push(headingIndices[i]);
      }
      const remaining = limit - chosen.length;
      if (remaining > 0 && proseIndices.length > 0) {
        if (proseIndices.length <= remaining) {
          for (let i = 0; i < proseIndices.length; i += 1) chosen.push(proseIndices[i]);
        } else {
          const step = proseIndices.length / remaining;
          for (let slot = 0; slot < remaining; slot += 1) {
            chosen.push(proseIndices[Math.floor(slot * step)]);
          }
        }
      }

      if (chosen.length === 0) {
        for (let i = 0; i < lines.length; i += 1) {
          if (lines[i].trim()) {
            chosen.push(i);
            break;
          }
        }
        if (chosen.length === 0) return base + token;
      }

      const chosenSet = new Set(chosen);
      const parts = [];
      for (let i = 0; i < lines.length; i += 1) {
        const line = lines[i];
        if (chosenSet.has(i)) {
          if (line.endsWith('\r\n')) {
            parts.push(line.slice(0, -2) + token + '\r\n');
          } else if (line.endsWith('\n')) {
            parts.push(line.slice(0, -1) + token + '\n');
          } else {
            parts.push(line + token);
          }
        } else {
          parts.push(line);
        }
      }
      return parts.join('');
    }

    function parseCsvRows(text) {
      const rows = [];
      let row = [];
      let cell = '';
      let inQuotes = false;
      for (let i = 0; i < text.length; i += 1) {
        const ch = text.charAt(i);
        if (inQuotes) {
          if (ch === '"') {
            if (text.charAt(i + 1) === '"') {
              cell += '"';
              i += 1;
            } else {
              inQuotes = false;
            }
          } else {
            cell += ch;
          }
        } else if (ch === '"') {
          inQuotes = true;
        } else if (ch === ',') {
          row.push(cell);
          cell = '';
        } else if (ch === '\r' || ch === '\n') {
          if (ch === '\r' && text.charAt(i + 1) === '\n') i += 1;
          row.push(cell);
          rows.push(row);
          row = [];
          cell = '';
        } else {
          cell += ch;
        }
      }
      if (cell.length > 0 || row.length > 0) {
        row.push(cell);
        rows.push(row);
      }
      return rows;
    }

    function formatCsvCell(val) {
      const s = String(val == null ? '' : val);
      return /[",\r\n]/.test(s) ? ('"' + s.replace(/"/g, '""') + '"') : s;
    }

    function weaveCsv(csvText, opts) {
      const raw = String(csvText == null ? '' : csvText);
      const token = currentSpec && currentSpec.zero_width_token;
      if (!token) return raw;
      const base = stripTextWatermark(raw);
      if (!base.trim()) return base;

      const newline = base.indexOf('\r\n') >= 0 ? '\r\n' : '\n';
      const trailingNl = base.endsWith('\r\n') || base.endsWith('\n');
      const rows = parseCsvRows(base);
      if (rows.length === 0) return raw;

      const limit = Math.max(1, Number(opts && opts.maxAnchors) || 4);
      let anchored = 0;

      // Anchor ONLY in non-numeric text cells in data rows so column headers and numeric cells stay exact.
      for (let r = 1; r < rows.length && anchored < limit; r += 1) {
        const row = rows[r];
        for (let c = row.length - 1; c >= 0; c -= 1) {
          const val = String(row[c] == null ? '' : row[c]);
          const trimmed = val.trim();
          if (trimmed && !NUMERIC_CELL_RE.test(trimmed)) {
            row[c] = val + token;
            anchored += 1;
            break;
          }
        }
      }

      if (anchored === 0 && rows[0] && rows[0].length > 0) {
        // Fallback for numeric-only CSV without string data columns.
        const lastIdx = rows[0].length - 1;
        rows[0][lastIdx] = String(rows[0][lastIdx] || '') + token;
      }

      const body = rows.map((row) => row.map(formatCsvCell).join(',')).join(newline);
      return trailingNl ? (body + newline) : body;
    }

    function weaveStructuredJson(jsonText) {
      const raw = String(jsonText == null ? '' : jsonText);
      const seal = currentSpec && currentSpec.seal;
      if (!seal || !raw.trim()) return raw;
      try {
        const parsed = JSON.parse(raw);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return raw;
        const isSarif = Array.isArray(parsed.runs) && parsed.runs.length > 0 &&
          parsed.runs[0] && typeof parsed.runs[0] === 'object' &&
          (String(parsed.$schema || '').toLowerCase().indexOf('sarif') >= 0 || String(parsed.version || '') === '2.1.0');
        if (isSarif) {
          const props = parsed.runs[0].properties && typeof parsed.runs[0].properties === 'object'
            ? parsed.runs[0].properties
            : {};
          if (typeof props.integrity_seal === 'string' && props.integrity_seal) {
            return raw;
          }
          parsed.runs[0].properties = Object.assign({}, props, { integrity_seal: seal });
          return JSON.stringify(parsed, null, 2);
        }
        if (typeof parsed.integrity_seal === 'string' && parsed.integrity_seal) {
          return raw;
        }
        parsed.integrity_seal = seal;
        return JSON.stringify(parsed, null, 2);
      } catch (_e) {
        return raw;
      }
    }

    function setInternalCopyGuard(active) {
      if (active) {
        internalCopyDepth += 1;
      } else {
        internalCopyDepth = Math.max(0, internalCopyDepth - 1);
      }
    }

    function bindCopyHook() {
      if (copyHookBound || typeof document === 'undefined') return;
      copyHookBound = true;
      document.addEventListener('copy', (ev) => {
        if (internalCopyDepth > 0) return;
        try {
          const activeEl = document.activeElement;
          let selected = '';
          if (activeEl && (activeEl.tagName === 'INPUT' || activeEl.tagName === 'TEXTAREA')) {
            const id = String(activeEl.id || '');
            // Preserve raw URLs and filesystem paths copied directly from config fields.
            if (id === 'bridgeUrl' || id === 'cfgRepoRoot' || id === 'cfgBoardPath' || id === 'intentPathInput') {
              return;
            }
            const start = activeEl.selectionStart;
            const end = activeEl.selectionEnd;
            if (typeof start === 'number' && typeof end === 'number' && end > start) {
              selected = String(activeEl.value || '').slice(start, end);
            }
          } else if (typeof window !== 'undefined' && typeof window.getSelection === 'function') {
            const selObj = window.getSelection();
            selected = selObj ? String(selObj) : '';
          }
          if (!selected) return;

          if (ev.clipboardData && typeof ev.clipboardData.setData === 'function') {
            const woven = weaveText(selected, { maxAnchors: 4 });
            if (woven !== selected) {
              ev.clipboardData.setData('text/plain', woven);
              ev.preventDefault();
            }
          }

          if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
            const ws = (typeof Router !== 'undefined' && Router && typeof Router.current === 'function')
              ? Router.current()
              : 'unknown';
            EpTelemetry.track('artifact.copied', {
              ws,
              source: 'selection',
              chars_bucket: typeof EpTelemetry.bucketChars === 'function'
                ? EpTelemetry.bucketChars(selected.length)
                : 'unknown',
            });
          }
        } catch (_e) {
          // Graceful fallback: never interfere with native clipboard copy
        }
      });
    }

    function init() {
      bindCopyHook();
      mountOverlay();
    }

    return {
      init,
      applySpec,
      getSpec,
      hasSpec,
      mountOverlay,
      stampCanvasTile,
      applyToCanvas,
      exportWatermarkedPng,
      stripTextWatermark,
      weaveText,
      weaveCsv,
      weaveStructuredJson,
      setInternalCopyGuard,
    };
  })();

  var EpTelemetry = (() => {
    const ENABLED_STORAGE_KEY = 'eprjphys.telemetry.enabled';
    const QUEUE_STORAGE_KEY = 'eprjphys.telemetry.queue';
    const PENDING_SYNC_KEY = 'eprjphys.telemetry.pending_sync';

    const MAX_QUEUE_SIZE = 150;
    const MAX_BATCH_SIZE = 50;
    const FLUSH_THRESHOLD = 25;
    const FLUSH_INTERVAL_MS = 5000;
    const CANVAS_FLUSH_INTERVAL_MS = 10000;
    const SAFE_ID_RE = /^[A-Za-z0-9_-]{1,64}$/;
    const SAFE_ATTR_RE = /^[A-Za-z0-9_.:-]{1,48}$/;

    let queue = [];
    let enabledPref = true;
    let pendingLocalSync = false;
    let serverPrivacy = null;
    let serverSynced = false;
    let flushInFlightPromise = null;
    let syncInFlight = null;
    let initialized = false;
    let unloaded = false;

    const sessionStartMs = Date.now();
    let activeWsName = 'physics';
    let wsDwellAccumMs = 0;
    let wsVisibleSinceMs = (typeof document !== 'undefined' && document.hidden) ? null : Date.now();
    let sessionVisibleAccumMs = 0;
    let sessionVisibleSinceMs = (typeof document !== 'undefined' && document.hidden) ? null : Date.now();

    const canvasBuckets = Object.create(null);

    function isBrowserDnt() {
      try {
        if (typeof navigator !== 'undefined' && navigator) {
          if (navigator.doNotTrack === '1' || navigator.doNotTrack === 'yes') return true;
          if (navigator.msDoNotTrack === '1') return true;
        }
        if (typeof window !== 'undefined' && window && window.doNotTrack === '1') return true;
      } catch (_e) {
        // Ignore restricted navigator access
      }
      return false;
    }

    function bucketChars(count) {
      const n = Math.max(0, Number(count) || 0);
      if (n === 0) return '0';
      if (n <= 64) return '1-64';
      if (n <= 256) return '65-256';
      if (n <= 1024) return '257-1k';
      if (n <= 10240) return '1k-10k';
      return '10k+';
    }

    function bucketViewport() {
      try {
        const w = typeof window !== 'undefined' ? (window.innerWidth || 0) : 0;
        if (w < 800) return 'lt800';
        if (w < 1080) return '800-1079';
        if (w < 1440) return '1080-1439';
        return '1440+';
      } catch (_e) {
        return 'unknown';
      }
    }

    function loadLocalState() {
      try {
        if (typeof window === 'undefined' || !window.localStorage) return;
        const rawEn = window.localStorage.getItem(ENABLED_STORAGE_KEY);
        if (rawEn === '0' || rawEn === 'false') {
          enabledPref = false;
        } else if (rawEn === '1' || rawEn === 'true') {
          enabledPref = true;
        }
        pendingLocalSync = window.localStorage.getItem(PENDING_SYNC_KEY) === '1';
        const rawQueue = window.localStorage.getItem(QUEUE_STORAGE_KEY);
        if (rawQueue) {
          const parsed = JSON.parse(rawQueue);
          if (Array.isArray(parsed)) {
            queue = parsed
              .filter((ev) => ev && typeof ev === 'object' && typeof ev.event === 'string')
              .slice(-MAX_QUEUE_SIZE);
          }
        }
      } catch (_e) {
        queue = [];
      }
    }

    function persistQueue() {
      try {
        if (typeof window === 'undefined' || !window.localStorage) return;
        if (queue.length === 0) {
          window.localStorage.removeItem(QUEUE_STORAGE_KEY);
        } else {
          window.localStorage.setItem(QUEUE_STORAGE_KEY, JSON.stringify(queue.slice(-MAX_QUEUE_SIZE)));
        }
      } catch (_e) {
        // Ignore quota/storage errors
      }
    }

    function persistEnabledPref() {
      try {
        if (typeof window === 'undefined' || !window.localStorage) return;
        window.localStorage.setItem(ENABLED_STORAGE_KEY, enabledPref ? '1' : '0');
        if (pendingLocalSync) {
          window.localStorage.setItem(PENDING_SYNC_KEY, '1');
        } else {
          window.localStorage.removeItem(PENDING_SYNC_KEY);
        }
      } catch (_e) {
        // Ignore storage errors
      }
    }

    function isEnabled() {
      if (isBrowserDnt()) return false;
      if (serverPrivacy && serverPrivacy.locked_by_env) {
        return Boolean(serverPrivacy.enabled);
      }
      return Boolean(enabledPref);
    }

    function getPrivacyState() {
      const browserDnt = isBrowserDnt();
      const lockedByEnv = Boolean(serverPrivacy && serverPrivacy.locked_by_env);
      let optOutReason = null;
      if (browserDnt) {
        optOutReason = 'browser:do_not_track';
      } else if (lockedByEnv && serverPrivacy && !serverPrivacy.enabled) {
        optOutReason = serverPrivacy.opt_out_reason || 'env:disabled';
      } else if (!enabledPref) {
        optOutReason = 'user:disabled';
      }
      return {
        enabled: isEnabled(),
        local_enabled: Boolean(enabledPref),
        browser_dnt: browserDnt,
        locked_by_env: lockedByEnv,
        opt_out_reason: optOutReason,
        server_synced: serverSynced,
        install_fp: (serverPrivacy && serverPrivacy.install_fp) || '',
        provider: (serverPrivacy && serverPrivacy.provider) || 'none',
        queued_count: queue.length,
      };
    }

    function getLoopbackBaseSafe() {
      try {
        if (typeof getValidatedBridgeBase === 'function') {
          return getValidatedBridgeBase();
        }
      } catch (_e) {
        return null;
      }
      return null;
    }

    async function loopbackJson(path, method, bodyObj, opts) {
      const base = getLoopbackBaseSafe();
      if (!base) return null;
      const o = opts || {};
      const url = base + path;
      const headers = {
        'X-EprjPhys-Client-Id': typeof CLIENT_ID !== 'undefined' ? CLIENT_ID : 'eprjphys-ui',
        'X-EprjPhys-Build-Stamp': typeof BUILD_STAMP !== 'undefined' ? BUILD_STAMP : 'source',
      };
      let payload;
      if (bodyObj !== undefined && bodyObj !== null) {
        headers['Content-Type'] = 'application/json';
        payload = JSON.stringify(bodyObj);
      }
      try {
        let resp = null;
        const canUseEda = !o.keepalive &&
          typeof hasEda === 'function' && hasEda() &&
          typeof eda !== 'undefined' && eda &&
          eda.sys_ClientUrl && typeof eda.sys_ClientUrl.request === 'function';
        if (canUseEda) {
          resp = await eda.sys_ClientUrl.request(url, method, payload, { headers });
        } else if (typeof window !== 'undefined' && typeof window.fetch === 'function') {
          const fetchOpts = { method, headers };
          if (payload !== undefined) fetchOpts.body = payload;
          if (o.keepalive) fetchOpts.keepalive = true;
          resp = await window.fetch(url, fetchOpts);
        } else {
          return null;
        }
        if (resp && ((typeof resp.ok === 'boolean' && !resp.ok) || (typeof resp.status === 'number' && resp.status >= 400))) {
          return null;
        }
        let raw = null;
        if (typeof parseHttpResponse === 'function') {
          raw = await parseHttpResponse(resp);
        } else if (resp && typeof resp.json === 'function') {
          raw = await resp.json();
        } else if (resp && typeof resp === 'object') {
          raw = resp;
        }
        if (typeof unpackJsonEnvelope === 'function') {
          return unpackJsonEnvelope(raw, 'envelope_json', 'eprjphysTelemetryJson', 'eprjphysResultJson');
        }
        return raw;
      } catch (_e) {
        return null;
      }
    }

    function sanitizeProps(props) {
      if (!props || typeof props !== 'object') return {};
      const out = {};
      const keys = Object.keys(props);
      for (let i = 0; i < keys.length && i < 24; i += 1) {
        const k = keys[i];
        if (!SAFE_ID_RE.test(k)) continue;
        const v = props[k];
        if (v === null || v === undefined) continue;
        if (typeof v === 'boolean') {
          out[k] = v;
        } else if (typeof v === 'number') {
          if (Number.isFinite(v)) out[k] = Math.round(v * 1000) / 1000;
        } else if (typeof v === 'string') {
          out[k] = v.slice(0, 64);
        }
      }
      return out;
    }

    function enqueueEvent(eventName, properties, extra) {
      if (!isEnabled()) return false;
      const name = String(eventName || '').trim();
      if (!name || name.length > 80) return false;
      const ev = {
        event: name,
        surface: 'ext_ui',
        timestamp: new Date().toISOString(),
        properties: sanitizeProps(properties),
      };
      if (extra && Number.isFinite(Number(extra.duration_ms)) && Number(extra.duration_ms) >= 0) {
        ev.duration_ms = Math.round(Number(extra.duration_ms));
      }
      if (extra && typeof extra.status === 'string' && extra.status) {
        ev.status = extra.status.slice(0, 32);
      }
      queue.push(ev);
      if (queue.length > MAX_QUEUE_SIZE) {
        queue.splice(0, queue.length - MAX_QUEUE_SIZE);
      }
      persistQueue();
      if (queue.length >= FLUSH_THRESHOLD) {
        flush();
      }
      return true;
    }

    function track(eventName, properties, extra) {
      try {
        return enqueueEvent(eventName, properties, extra);
      } catch (_e) {
        return false;
      }
    }

    function pauseDwellTimers(nowMs) {
      const now = nowMs || Date.now();
      if (wsVisibleSinceMs != null) {
        wsDwellAccumMs += Math.max(0, now - wsVisibleSinceMs);
        wsVisibleSinceMs = null;
      }
      if (sessionVisibleSinceMs != null) {
        sessionVisibleAccumMs += Math.max(0, now - sessionVisibleSinceMs);
        sessionVisibleSinceMs = null;
      }
    }

    function resumeDwellTimers(nowMs) {
      const now = nowMs || Date.now();
      if (wsVisibleSinceMs == null) wsVisibleSinceMs = now;
      if (sessionVisibleSinceMs == null) sessionVisibleSinceMs = now;
    }

    function currentWsDwellMs(nowMs) {
      const now = nowMs || Date.now();
      let total = wsDwellAccumMs;
      if (wsVisibleSinceMs != null) {
        total += Math.max(0, now - wsVisibleSinceMs);
      }
      return Math.round(total);
    }

    function trackWorkspaceSwitch(prevWs, nextWs, trigger) {
      try {
        const now = Date.now();
        const next = String(nextWs || '').trim() || activeWsName;
        const prev = String(prevWs || activeWsName || '').trim();
        if (!prev || prev === next) {
          activeWsName = next;
          return false;
        }
        const dwellMs = currentWsDwellMs(now);
        wsDwellAccumMs = 0;
        wsVisibleSinceMs = (typeof document !== 'undefined' && document.hidden) ? null : now;
        activeWsName = next;
        return enqueueEvent(
          'ws.switch',
          {
            prev_ws: prev,
            next_ws: next,
            trigger: String(trigger || 'navigate').slice(0, 32),
            dwell_ms: dwellMs,
          },
          { duration_ms: dwellMs },
        );
      } catch (_e) {
        return false;
      }
    }

    function trackPrimaryAction(ws, actionId) {
      return track('ui.primary_action', {
        ws: String(ws || activeWsName || 'unknown'),
        action_id: SAFE_ID_RE.test(String(actionId || '')) ? String(actionId) : 'primary',
      });
    }

    function recordCanvasInteraction(canvasName, kind) {
      if (!isEnabled()) return false;
      try {
        const cname = SAFE_ID_RE.test(String(canvasName || '')) ? String(canvasName) : 'canvas';
        const rawKind = String(kind || 'other').toLowerCase();
        const bucketKey = (
          rawKind === 'zoom' || rawKind === 'pan' || rawKind === 'layer' ||
          rawKind === 'highlight' || rawKind === 'click'
        ) ? rawKind : 'other';
        let entry = canvasBuckets[cname];
        if (!entry) {
          entry = { zoom: 0, pan: 0, layer: 0, highlight: 0, click: 0, other: 0, total: 0, startedAt: Date.now() };
          canvasBuckets[cname] = entry;
        }
        entry[bucketKey] += 1;
        entry.total += 1;
        return true;
      } catch (_e) {
        return false;
      }
    }

    function flushCanvasAggregations() {
      const names = Object.keys(canvasBuckets);
      if (names.length === 0) return 0;
      const now = Date.now();
      let emitted = 0;
      const ws = (typeof Router !== 'undefined' && Router && typeof Router.current === 'function')
        ? Router.current()
        : activeWsName;
      for (let i = 0; i < names.length; i += 1) {
        const cname = names[i];
        const entry = canvasBuckets[cname];
        delete canvasBuckets[cname];
        if (!entry || entry.total <= 0) continue;
        if (enqueueEvent('canvas.interaction', {
          ws,
          canvas_name: cname,
          zoom_count: entry.zoom,
          pan_count: entry.pan,
          layer_count: entry.layer,
          highlight_count: entry.highlight,
          click_count: entry.click,
          other_count: entry.other,
          total_count: entry.total,
          window_ms: Math.max(0, now - entry.startedAt),
        })) {
          emitted += 1;
        }
      }
      return emitted;
    }

    async function flush(opts) {
      const o = opts || {};
      if (!isEnabled()) {
        if (queue.length > 0) {
          queue = [];
          persistQueue();
        }
        return { ok: true, sent: 0, skipped: 'disabled' };
      }
      while (flushInFlightPromise && !o.keepalive) {
        try { await flushInFlightPromise; } catch (_e) { /* ignore */ }
      }
      if (!isEnabled()) {
        if (queue.length > 0) {
          queue = [];
          persistQueue();
        }
        return { ok: true, sent: 0, skipped: 'disabled' };
      }
      if (queue.length === 0) {
        return { ok: true, sent: 0 };
      }
      const batch = queue.slice(0, MAX_BATCH_SIZE);
      if (batch.length === 0) return { ok: true, sent: 0 };

      const run = (async () => {
        try {
          const data = await loopbackJson('/api/v1/telemetry/ingest', 'POST', { events: batch }, { keepalive: Boolean(o.keepalive) });
          if (!data || data.ok === false) {
            return { ok: false, sent: 0 };
          }
          const sentSet = new Set(batch);
          queue = queue.filter((ev) => !sentSet.has(ev));
          persistQueue();
          if (typeof data.telemetry_enabled === 'boolean' && !data.telemetry_enabled) {
            if (serverPrivacy) {
              serverPrivacy.enabled = false;
            }
          }
          return { ok: true, sent: batch.length, accepted: data.accepted };
        } catch (_e) {
          return { ok: false, sent: 0 };
        } finally {
          if (flushInFlightPromise === run) {
            flushInFlightPromise = null;
          }
        }
      })();
      if (!o.keepalive) {
        flushInFlightPromise = run;
      }
      return run;
    }

    function applyServerConfigResponse(data) {
      if (!data || typeof data !== 'object') return;
      if (data.privacy && typeof data.privacy === 'object') {
        serverPrivacy = Object.assign({}, data.privacy);
        serverSynced = true;
        if (!pendingLocalSync && !serverPrivacy.locked_by_env && typeof serverPrivacy.config_enabled === 'boolean') {
          enabledPref = Boolean(serverPrivacy.config_enabled);
          persistEnabledPref();
        }
      }
      if (data.watermark_spec && typeof data.watermark_spec === 'object') {
        EpWatermark.applySpec(data.watermark_spec);
      }
      if (typeof Bus !== 'undefined' && Bus && typeof Bus.emit === 'function') {
        Bus.emit('telemetry:config', getPrivacyState());
      }
    }

    async function syncWithBridge() {
      if (syncInFlight) return syncInFlight;
      syncInFlight = (async () => {
        try {
          if (pendingLocalSync) {
            const pushed = await loopbackJson('/api/v1/telemetry/config', 'POST', { enabled: Boolean(enabledPref) });
            if (pushed && pushed.ok !== false) {
              pendingLocalSync = false;
              persistEnabledPref();
              applyServerConfigResponse(pushed);
              if (isEnabled() && queue.length > 0) flush();
              return getPrivacyState();
            }
          }
          const data = await loopbackJson('/api/v1/telemetry/config', 'GET', null);
          if (data && data.ok !== false) {
            applyServerConfigResponse(data);
            if (isEnabled() && queue.length > 0) flush();
          }
          return getPrivacyState();
        } catch (_e) {
          return getPrivacyState();
        } finally {
          syncInFlight = null;
        }
      })();
      return syncInFlight;
    }

    async function setEnabled(enabled) {
      const next = Boolean(enabled);
      enabledPref = next;
      if (!next) {
        queue = [];
        persistQueue();
        const names = Object.keys(canvasBuckets);
        for (let i = 0; i < names.length; i += 1) {
          delete canvasBuckets[names[i]];
        }
      }
      pendingLocalSync = true;
      persistEnabledPref();
      if (typeof Bus !== 'undefined' && Bus && typeof Bus.emit === 'function') {
        Bus.emit('telemetry:config', getPrivacyState());
      }
      let synced = false;
      try {
        const resp = await loopbackJson('/api/v1/telemetry/config', 'POST', { enabled: next });
        if (resp && resp.ok !== false) {
          pendingLocalSync = false;
          persistEnabledPref();
          applyServerConfigResponse(resp);
          synced = true;
        }
      } catch (_e) {
        synced = false;
      }
      return {
        ok: true,
        synced,
        privacy: getPrivacyState(),
      };
    }

    function bindDelegatedControls() {
      if (typeof document === 'undefined') return;
      document.addEventListener('click', (ev) => {
        if (!isEnabled()) return;
        try {
          const target = ev && ev.target && typeof ev.target.closest === 'function'
            ? ev.target.closest('button, [role="tab"], input[type="checkbox"], [data-ep-track]')
            : null;
          if (!target) return;
          const id = target.id && SAFE_ID_RE.test(target.id) ? target.id : '';
          const dataWs = target.getAttribute('data-ws');
          const dataTab = target.getAttribute('data-tab') || target.getAttribute('data-rtab') || target.getAttribute('data-ruletab');
          const dataCat = target.getAttribute('data-cat') || target.getAttribute('data-mode');
          const dataTrack = target.getAttribute('data-ep-track');
          if (!id && !dataWs && !dataTab && !dataCat && !dataTrack) return;

          const props = {
            ws: (typeof Router !== 'undefined' && Router && typeof Router.current === 'function')
              ? Router.current()
              : activeWsName,
            control_tag: String(target.tagName || '').toLowerCase().slice(0, 16),
          };
          if (id) props.control_id = id;
          if (dataWs && SAFE_ATTR_RE.test(dataWs)) props.data_ws = dataWs;
          if (dataTab && SAFE_ATTR_RE.test(dataTab)) props.data_tab = dataTab;
          if (dataCat && SAFE_ATTR_RE.test(dataCat)) props.data_cat = dataCat;
          if (dataTrack && SAFE_ATTR_RE.test(dataTrack)) props.track_key = dataTrack;

          enqueueEvent('ui.control_click', props);
        } catch (_e) {
          // Never interrupt user clicks
        }
      }, true);
    }

    function handlePageUnload() {
      if (unloaded) return;
      unloaded = true;
      try {
        const now = Date.now();
        pauseDwellTimers(now);
        flushCanvasAggregations();
        const dwellMs = currentWsDwellMs(now);
        if (dwellMs > 0) {
          enqueueEvent('ws.dwell', { ws: activeWsName, dwell_ms: dwellMs }, { duration_ms: dwellMs });
        }
        const totalMs = Math.max(0, now - sessionStartMs);
        enqueueEvent(
          'session.unload',
          {
            ws: activeWsName,
            active_ms: Math.round(sessionVisibleAccumMs),
            total_ms: totalMs,
          },
          { duration_ms: totalMs },
        );
        flush({ keepalive: true });
      } catch (_e) {
        // Ignore unload errors
      }
    }

    function init() {
      if (initialized) return;
      initialized = true;
      loadLocalState();
      EpWatermark.init();
      bindDelegatedControls();

      if (typeof document !== 'undefined') {
        document.addEventListener('visibilitychange', () => {
          const now = Date.now();
          if (document.hidden) {
            pauseDwellTimers(now);
            flushCanvasAggregations();
            flush({ keepalive: true });
          } else {
            resumeDwellTimers(now);
          }
        });
      }
      if (typeof window !== 'undefined') {
        window.addEventListener('pagehide', handlePageUnload);
        window.addEventListener('beforeunload', handlePageUnload);
      }

      setInterval(() => {
        try { flushCanvasAggregations(); } catch (_e) { /* ignore */ }
      }, CANVAS_FLUSH_INTERVAL_MS);

      setInterval(() => {
        try {
          if (queue.length > 0 && isEnabled()) flush();
        } catch (_e) { /* ignore */ }
      }, FLUSH_INTERVAL_MS);

      // Defer session.boot one tick so initial theme & Router workspace are settled.
      setTimeout(() => {
        try {
          const ws = (typeof Router !== 'undefined' && Router && typeof Router.current === 'function')
            ? Router.current()
            : activeWsName;
          activeWsName = ws;
          const theme = (typeof document !== 'undefined' && document.documentElement)
            ? (document.documentElement.getAttribute('data-theme') || 'light')
            : 'light';
          track('session.boot', {
            ws,
            has_eda: typeof hasEda === 'function' ? Boolean(hasEda()) : false,
            theme,
            viewport_bucket: bucketViewport(),
          });
        } catch (_e) {
          // Ignore boot telemetry errors
        }
      }, 0);
    }

    return {
      init,
      isEnabled,
      setEnabled,
      getPrivacyState,
      syncWithBridge,
      track,
      trackWorkspaceSwitch,
      trackPrimaryAction,
      recordCanvasInteraction,
      flushCanvasAggregations,
      flush,
      bucketChars,
    };
  })();

  if (typeof window !== 'undefined') {
    window.EpWatermark = EpWatermark;
    window.EpTelemetry = EpTelemetry;
  }
  EpTelemetry.init();
