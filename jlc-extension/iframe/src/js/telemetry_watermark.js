  // ===== Implicit Blind Watermark (EpWatermark) & Zero-PII Loopback Telemetry (EpTelemetry) =====
  // Pure offline vanilla JS (zero external URLs, zero raw hex colors, font-size >= 11px).
  // Loopback-only transport validated through getValidatedBridgeBase().

  // Source-level lock for implicit watermark settings UI:
  // 'unlocked' (default: user can toggle and edit encode fields)
  // 'readonly' (visible in Settings but disabled/grayed out)
  // 'hidden'   (hidden from Settings dialog)
  /** @type {'unlocked' | 'readonly' | 'hidden'} */
  const WATERMARK_SETTINGS_LOCK_MODE = 'unlocked';

  var EpWatermark = (() => {
    const OVERLAY_ID = 'epWmOverlay';
    const DEFAULT_TILE_SIZE = 128;
    const DATA_URI_PNG_PREFIX = 'data:image/png;base64,';
    const WM_ENABLED_STORAGE_KEY = 'eprjphys.watermark.enabled';
    const WM_IMAGE_STORAGE_KEY = 'eprjphys.watermark.image_enabled';
    const WM_ZW_STORAGE_KEY = 'eprjphys.watermark.zw_enabled';
    const WM_CLIPBOARD_STORAGE_KEY = 'eprjphys.watermark.clipboard_enabled';
    const WM_FIELDS_STORAGE_KEY = 'eprjphys.watermark.fields';
    // Unicode Variation Selectors Supplement (U+E0100..U+E010F) in UTF-16 surrogate form
    const ZW_FRAMED_RE = /\u2060(?:\uDB40[\uDD00-\uDD0F]){32}\u2060/g;
    const ZW_BARE_RE = /(?:\uDB40[\uDD00-\uDD0F]){32}/g;
    const NUMERIC_CELL_RE = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/;

    let imageWatermarkEnabled = false; // Default OFF
    let zeroWidthEnabled = false; // Default OFF (controls zero-width text & clipboard)
    let encodeFields = {
      build: '',
      channel: '',
      author: '',
      project: '',
      custom: '',
    };
    let currentSpec = null;
    let tileImage = null;
    let tileImageReady = false;
    let tileImageUri = '';
    const patternCache = typeof WeakMap === 'function' ? new WeakMap() : null;
    let cachedTileDelta = null;
    let cachedDeltaB64 = '';
    let overlayAttrObserver = null;
    let overlayBodyObserver = null;
    let lastAppliedCssText = '';
    let copyHookBound = false;
    let internalCopyDepth = 0;

    function getSettingsLockMode() {
      if (
        WATERMARK_SETTINGS_LOCK_MODE === 'readonly' ||
        WATERMARK_SETTINGS_LOCK_MODE === 'hidden'
      ) {
        return WATERMARK_SETTINGS_LOCK_MODE;
      }
      return 'unlocked';
    }

    function normalizeEncodeFields(raw) {
      const src = raw && typeof raw === 'object' ? raw : {};
      return {
        build: String(src.build != null ? src.build : '').trim().slice(0, 64),
        channel: String(src.channel != null ? src.channel : '').trim().slice(0, 48),
        author: String(src.author != null ? src.author : '').trim().slice(0, 64),
        project: String(src.project != null ? src.project : '').trim().slice(0, 64),
        custom: String(src.custom != null ? src.custom : '').trim().slice(0, 128),
      };
    }

    function hasCustomEncodeFields() {
      return Boolean(
        encodeFields.build ||
        encodeFields.channel ||
        encodeFields.author ||
        encodeFields.project ||
        encodeFields.custom
      );
    }

    function loadWatermarkPrefs() {
      try {
        if (typeof window === 'undefined' || !window.localStorage) return;
        const rawImg = window.localStorage.getItem(WM_IMAGE_STORAGE_KEY);
        const rawZw = window.localStorage.getItem(WM_ZW_STORAGE_KEY);
        if (rawImg !== null || rawZw !== null) {
          imageWatermarkEnabled = rawImg === '1' || rawImg === 'true';
          zeroWidthEnabled = rawZw === '1' || rawZw === 'true';
        } else {
          const rawEn = window.localStorage.getItem(WM_ENABLED_STORAGE_KEY);
          const rawClip = window.localStorage.getItem(WM_CLIPBOARD_STORAGE_KEY);
          imageWatermarkEnabled = rawEn === '1' || rawEn === 'true';
          zeroWidthEnabled = rawClip === '1' || rawClip === 'true' || imageWatermarkEnabled;
        }
        const rawFields = window.localStorage.getItem(WM_FIELDS_STORAGE_KEY);
        if (rawFields) {
          encodeFields = normalizeEncodeFields(JSON.parse(rawFields));
        }
      } catch (_e) {
        imageWatermarkEnabled = false;
        zeroWidthEnabled = false;
      }
    }

    function persistWatermarkPrefs() {
      try {
        if (typeof window === 'undefined' || !window.localStorage) return;
        window.localStorage.setItem(WM_IMAGE_STORAGE_KEY, imageWatermarkEnabled ? '1' : '0');
        window.localStorage.setItem(WM_ZW_STORAGE_KEY, zeroWidthEnabled ? '1' : '0');
        window.localStorage.setItem(WM_ENABLED_STORAGE_KEY, (imageWatermarkEnabled || zeroWidthEnabled) ? '1' : '0');
        window.localStorage.setItem(WM_CLIPBOARD_STORAGE_KEY, zeroWidthEnabled ? '1' : '0');
        window.localStorage.setItem(WM_FIELDS_STORAGE_KEY, JSON.stringify(encodeFields));
      } catch (_e) {
        // Ignore storage errors
      }
    }

    function computeDeterministicHex32(seedStr) {
      let h0 = 0x811c9dc5;
      let h1 = 0x9e3779b1;
      let h2 = 0x85ebca6b;
      let h3 = 0xc2b2ae35;
      const s = String(seedStr || 'eprjphys-wm');
      for (let i = 0; i < s.length; i += 1) {
        const c = s.charCodeAt(i);
        h0 = Math.imul(h0 ^ c, 0x01000193) >>> 0;
        h1 = Math.imul(h1 ^ (c + i), 0x85ebca6b) >>> 0;
        h2 = Math.imul(h2 ^ ((c << 3) | (i & 7)), 0xc2b2ae35) >>> 0;
        h3 = Math.imul(h3 ^ (h0 >>> 7) ^ c, 0x27d4eb2f) >>> 0;
      }
      return (
        h0.toString(16).padStart(8, '0') +
        h1.toString(16).padStart(8, '0') +
        h2.toString(16).padStart(8, '0') +
        h3.toString(16).padStart(8, '0')
      );
    }

    function hex32ToZeroWidthToken(hex32) {
      let out = '\u2060';
      for (let i = 0; i < 32; i += 1) {
        const nibble = parseInt(hex32.charAt(i), 16) & 15;
        out += '\uDB40' + String.fromCharCode(0xDD00 + nibble);
      }
      return out + '\u2060';
    }

    function buildEffectivePayloadSeed() {
      return JSON.stringify({
        base_seal: (currentSpec && currentSpec.seal) || '',
        install_fp: (currentSpec && currentSpec.install_fp) || '',
        build: encodeFields.build || (currentSpec && currentSpec.build_fp) || (typeof BUILD_STAMP !== 'undefined' ? BUILD_STAMP : 'source'),
        channel: encodeFields.channel,
        author: encodeFields.author,
        project: encodeFields.project,
        custom: encodeFields.custom,
      });
    }

    function getActiveZeroWidthToken() {
      if (!zeroWidthEnabled) return '';
      if (!hasCustomEncodeFields() && currentSpec && currentSpec.zero_width_token) {
        return currentSpec.zero_width_token;
      }
      return hex32ToZeroWidthToken(computeDeterministicHex32(buildEffectivePayloadSeed()));
    }

    function getActiveSeal() {
      if (!imageWatermarkEnabled && !zeroWidthEnabled) return '';
      if (!hasCustomEncodeFields() && currentSpec && currentSpec.seal) {
        return currentSpec.seal;
      }
      return 'EPWM1:' + computeDeterministicHex32(buildEffectivePayloadSeed());
    }

    function notifyWatermarkRedraw() {
      if (typeof scheduleHeatmapRender === 'function') {
        scheduleHeatmapRender();
      }
      if (typeof TopologyWorkbench !== 'undefined' && TopologyWorkbench && typeof TopologyWorkbench.isOpen === 'function' && TopologyWorkbench.isOpen()) {
        TopologyWorkbench.redraw();
      }
      if (typeof GndWorkbench !== 'undefined' && GndWorkbench && typeof GndWorkbench.isOpen === 'function' && GndWorkbench.isOpen() && typeof GndWorkbench.renderFieldCanvas === 'function') {
        GndWorkbench.renderFieldCanvas();
      }
      if (typeof Bus !== 'undefined' && Bus && typeof Bus.emit === 'function') {
        Bus.emit('watermark:config', getSettingsState());
      }
    }

    function unmountOverlay() {
      if (overlayAttrObserver) {
        try { overlayAttrObserver.disconnect(); } catch (_e) { /* ignore */ }
      }
      if (overlayBodyObserver) {
        try { overlayBodyObserver.disconnect(); } catch (_e) { /* ignore */ }
      }
      if (typeof document !== 'undefined') {
        try {
          const el = document.getElementById(OVERLAY_ID);
          if (el && el.parentNode) el.parentNode.removeChild(el);
          if (document.documentElement) document.documentElement.removeAttribute('data-ep-seal');
        } catch (_e) { /* ignore */ }
      }
    }

    function isImageEnabled() {
      return Boolean(imageWatermarkEnabled);
    }

    function isZeroWidthEnabled() {
      return Boolean(zeroWidthEnabled);
    }

    function isEnabled() {
      return Boolean(imageWatermarkEnabled || zeroWidthEnabled);
    }

    function isClipboardWatermarkEnabled() {
      return Boolean(zeroWidthEnabled);
    }

    function syncImageOverlayState() {
      if (imageWatermarkEnabled) {
        const seal = getActiveSeal();
        if (typeof document !== 'undefined' && document.documentElement && seal) {
          try { document.documentElement.setAttribute('data-ep-seal', seal); } catch (_e) { /* ignore */ }
        }
        mountOverlay();
      } else {
        unmountOverlay();
      }
      notifyWatermarkRedraw();
    }

    function setImageEnabled(next) {
      imageWatermarkEnabled = Boolean(next);
      persistWatermarkPrefs();
      syncImageOverlayState();
      if (globalThis.EpTelemetry && typeof globalThis.EpTelemetry.pushWatermarkConfig === 'function') {
        globalThis.EpTelemetry.pushWatermarkConfig();
      }
      return getSettingsState();
    }

    function setZeroWidthEnabled(next) {
      zeroWidthEnabled = Boolean(next);
      persistWatermarkPrefs();
      if (zeroWidthEnabled) {
        bindCopyHook();
      }
      if (typeof Bus !== 'undefined' && Bus && typeof Bus.emit === 'function') {
        Bus.emit('watermark:config', getSettingsState());
      }
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.pushWatermarkConfig === 'function') {
        EpTelemetry.pushWatermarkConfig();
      }
      return getSettingsState();
    }

    function setClipboardWatermarkEnabled(next) {
      return setZeroWidthEnabled(next);
    }

    function setEnabled(next) {
      const on = Boolean(next);
      imageWatermarkEnabled = on;
      zeroWidthEnabled = on;
      persistWatermarkPrefs();
      if (zeroWidthEnabled) {
        bindCopyHook();
      }
      syncImageOverlayState();
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.pushWatermarkConfig === 'function') {
        EpTelemetry.pushWatermarkConfig();
      }
      return getSettingsState();
    }

    function getEncodeFields() {
      return Object.assign({}, encodeFields);
    }

    function setEncodeFields(partial) {
      encodeFields = normalizeEncodeFields(Object.assign({}, encodeFields, partial || {}));
      persistWatermarkPrefs();
      if (imageWatermarkEnabled) {
        const seal = getActiveSeal();
        if (typeof document !== 'undefined' && document.documentElement && seal) {
          try { document.documentElement.setAttribute('data-ep-seal', seal); } catch (_e) { /* ignore */ }
        }
        mountOverlay();
      }
      notifyWatermarkRedraw();
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.pushWatermarkConfig === 'function') {
        EpTelemetry.pushWatermarkConfig();
      }
      return getSettingsState();
    }

    function applyServerWatermarkState(wmState) {
      if (!wmState || typeof wmState !== 'object') return getSettingsState();
      if (typeof wmState.image_enabled === 'boolean') {
        imageWatermarkEnabled = Boolean(wmState.image_enabled);
      } else if (typeof wmState.enabled === 'boolean') {
        imageWatermarkEnabled = Boolean(wmState.enabled);
      }
      if (typeof wmState.zero_width_enabled === 'boolean') {
        zeroWidthEnabled = Boolean(wmState.zero_width_enabled);
      } else if (typeof wmState.clipboard_enabled === 'boolean') {
        zeroWidthEnabled = Boolean(wmState.clipboard_enabled);
      }
      if (wmState.fields && typeof wmState.fields === 'object') {
        encodeFields = normalizeEncodeFields(wmState.fields);
      }
      persistWatermarkPrefs();
      if (zeroWidthEnabled) {
        bindCopyHook();
      }
      if (imageWatermarkEnabled) {
        const seal = getActiveSeal();
        if (typeof document !== 'undefined' && document.documentElement && seal) {
          try { document.documentElement.setAttribute('data-ep-seal', seal); } catch (_e) { /* ignore */ }
        }
        mountOverlay();
      } else {
        unmountOverlay();
      }
      notifyWatermarkRedraw();
      return getSettingsState();
    }

    function getSettingsState() {
      return {
        enabled: isEnabled(),
        imageEnabled: isImageEnabled(),
        zeroWidthEnabled: isZeroWidthEnabled(),
        clipboardWatermarkEnabled: isClipboardWatermarkEnabled(),
        lockMode: getSettingsLockMode(),
        fields: getEncodeFields(),
      };
    }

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
      if (overlayUri) {
        if (overlayUri.indexOf(DATA_URI_PNG_PREFIX) !== 0) {
          // Strictly reject non-data PNG URIs to preserve 100% offline invariant.
          overlayUri = '';
        } else {
          const uriPayload = overlayUri.slice(DATA_URI_PNG_PREFIX.length);
          if (!uriPayload || !/^[A-Za-z0-9+/=]+$/.test(uriPayload)) {
            overlayUri = '';
          }
        }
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
          if (typeof document === 'undefined') return;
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
          if (typeof document === 'undefined' || !document.body) return;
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
      if (!imageWatermarkEnabled) {
        unmountOverlay();
        return false;
      }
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
      if (typeof document !== 'undefined' && document.documentElement) {
        try {
          if (imageWatermarkEnabled && normalized.seal) {
            document.documentElement.setAttribute('data-ep-seal', getActiveSeal());
          } else if (!imageWatermarkEnabled) {
            document.documentElement.removeAttribute('data-ep-seal');
          }
        } catch (_e) {
          // Ignore attribute write error
        }
      }
      if (normalized.overlay_data_uri) {
        loadTileImage(normalized.overlay_data_uri);
      }
      if (imageWatermarkEnabled) {
        mountOverlay();
      } else {
        unmountOverlay();
      }
      return currentSpec;
    }

    function clearSpec() {
      currentSpec = null;
      cachedTileDelta = null;
      cachedDeltaB64 = '';
      tileImage = null;
      tileImageReady = false;
      tileImageUri = '';
      unmountOverlay();
    }

    function getSpec() {
      return currentSpec ? Object.assign({}, currentSpec) : createEmptySpec();
    }

    function hasSpec() {
      return Boolean(currentSpec && (currentSpec.overlay_data_uri || currentSpec.zero_width_token || currentSpec.seal));
    }

    function stampCanvasTile(ctx, width, height) {
      if (!imageWatermarkEnabled) return false;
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
        let pattern = null;
        if (patternCache) {
          const cached = patternCache.get(ctx);
          if (cached && cached.tileImage === tileImage) {
            pattern = cached.pattern;
          }
        }
        if (!pattern) {
          pattern = ctx.createPattern(tileImage, 'repeat');
          if (!pattern) {
            ctx.restore();
            return false;
          }
          if (patternCache) {
            patternCache.set(ctx, { tileImage, pattern });
          }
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
      if (!imageWatermarkEnabled) return false;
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
      if (!zeroWidthEnabled) return raw;
      const token = getActiveZeroWidthToken();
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
      if (!zeroWidthEnabled) return raw;
      const token = getActiveZeroWidthToken();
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
      if (!zeroWidthEnabled) return raw;
      const seal = getActiveSeal();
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
      if (!zeroWidthEnabled || copyHookBound || typeof document === 'undefined') return;
      copyHookBound = true;
      document.addEventListener('copy', (ev) => {
        if (internalCopyDepth > 0 || !zeroWidthEnabled) return;
        try {
          const activeEl = document.activeElement;
          let selected = '';
          if (activeEl && (activeEl.tagName === 'INPUT' || activeEl.tagName === 'TEXTAREA')) {
            const id = String(activeEl.id || '');
            // Preserve raw URLs and filesystem paths copied directly from config fields.
            if (id === 'engineBridgeUrl' || id === 'cfgRepoRoot' || id === 'cfgBoardPath' || id === 'intentPathInput') {
              return;
            }
            const field = /** @type {HTMLInputElement | HTMLTextAreaElement} */ (activeEl);
            const start = field.selectionStart;
            const end = field.selectionEnd;
            if (typeof start === 'number' && typeof end === 'number' && end > start) {
              selected = String(field.value || '').slice(start, end);
            }
          } else if (typeof window !== 'undefined' && typeof window.getSelection === 'function') {
            const selObj = window.getSelection();
            // A pasted setup command must have exactly the same bytes as the visible text.
            const node = selObj?.anchorNode;
            const el = node?.nodeType === 1 ? /** @type {Element} */ (node) : node?.parentElement;
            if (el?.closest?.('#engineDrawer .engineCmdCode, #engineAgentHint, #engineHint, #cfgDaemonLog, #cfgLauncherLog')) return;
            selected = selObj ? String(selObj) : '';
          }
          if (!selected) return;

          if (ev.clipboardData && typeof ev.clipboardData.setData === 'function') {
            const woven = weaveText(selected, { maxAnchors: 4, clipboard: true });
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
      loadWatermarkPrefs();
      if (zeroWidthEnabled) {
        bindCopyHook();
      }
      if (imageWatermarkEnabled) {
        mountOverlay();
      } else {
        unmountOverlay();
      }
    }

    return {
      init,
      applySpec,
      clearSpec,
      applyServerWatermarkState,
      getSpec,
      hasSpec,
      isEnabled,
      setEnabled,
      isImageEnabled,
      setImageEnabled,
      isZeroWidthEnabled,
      setZeroWidthEnabled,
      isClipboardWatermarkEnabled,
      setClipboardWatermarkEnabled,
      getEncodeFields,
      setEncodeFields,
      getSettingsLockMode,
      getSettingsState,
      mountOverlay,
      unmountOverlay,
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
    const CANVAS_FLUSH_INTERVAL_MS = 30000;
    const CLICK_FLUSH_INTERVAL_MS = 30000;
    const SAFE_ID_RE = /^[A-Za-z0-9_-]{1,64}$/;
    const SAFE_ATTR_RE = /^[A-Za-z0-9_.:-]{1,48}$/;
    const FORBIDDEN_KEY_RE = /(?:^|_)(?:path|file|filename|dir|directory|folder|email|mail|phone|user|username|userid|host|hostname|ip|ipv4|ipv6|addr|mac|serial|sn|token|secret|password|passwd|apikey|auth|cookie|credential|license|board|project|pcb|schematic|net|nets|rail|refdes|designator|component|part|footprint|pin|pad|via_id|raw|text|body|content|payload|geometry|coords|coordinates|clipboard|author|branch|repo|url|key)(?:$|_)/i;
    const SAFE_AGGREGATE_KEY_RE = /(?:_bucket|_count)$/i;
    const WIN_PATH_RE = /[A-Za-z]:[\\/][^\s"'<>|]+/g;
    const POSIX_PATH_RE = /\/(?:Users|home|root|tmp|var|etc|opt|mnt|Volumes)\/[^\s"'<>|]*/g;
    const EMAIL_RE = /\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g;
    const IPV4_RE = /\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b/g;
    const MAC_RE = /\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b/g;
    const TOKEN_RE = /\b(?:Bearer\s+[A-Za-z0-9._~+/=-]{8,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}|(?:sk|pk|phc|phx|ghp|glpat)[_-][A-Za-z0-9_-]{12,})\b/gi;
    const EDA_FILE_RE = /\b[A-Za-z0-9_.-]+\.(?:eprj3?|epro2|epcb2?|esch|kicad_pcb|kicad_sch|odb|aedb|aedt|siw)\b/gi;
    const PRC_ID_RE = /(?<![\dA-Za-z])[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?![\dA-Za-z])/g;
    const PRC_MOBILE_RE = /(?<![\dA-Za-z.])(?:\+?86[\s-]?)?1[3-9]\d{9}(?![\dA-Za-z.])/g;
    const MAX_RUNTIME_ERRORS_PER_SESSION = 10;
    let runtimeErrorsEmitted = 0;

    let queue = [];
    let enabledPref = false;
    let pendingLocalSync = false;
    let serverPrivacy = null;
    let serverSynced = false;
    let flushInFlightPromise = null;
    const inFlightEvents = new Set();
    let syncInFlight = null;
    let initialized = false;
    let unloaded = false;
    let cachedHostEdaVersion = '';

    const sessionStartMs = Date.now();
    let activeWsName = 'physics';
    let wsDwellAccumMs = 0;
    let wsVisibleSinceMs = (typeof document !== 'undefined' && document.hidden) ? null : Date.now();
    let sessionVisibleAccumMs = 0;
    let sessionVisibleSinceMs = (typeof document !== 'undefined' && document.hidden) ? null : Date.now();

    const canvasBuckets = Object.create(null);
    const clickBuckets = Object.create(null);

    function normalizeHostEdaVersionString(raw) {
      const m = String(raw || '').trim().match(/^v?(\d+\.\d+)/i);
      return m ? (m[1] + '.x') : '';
    }

    function probeHostEdaVersionAsync() {
      try {
        if (typeof hasEda !== 'function' || !hasEda() || typeof eda === 'undefined' || !eda) {
          return;
        }
        if (eda.sys_Environment && typeof eda.sys_Environment.getVersion === 'function') {
          const res = eda.sys_Environment.getVersion();
          if (res && typeof res.then === 'function') {
            res.then((val) => {
              const norm = normalizeHostEdaVersionString(val);
              if (norm) cachedHostEdaVersion = norm;
            }).catch(() => {});
          } else {
            const norm = normalizeHostEdaVersionString(res);
            if (norm) cachedHostEdaVersion = norm;
          }
        } else if (typeof eda.version === 'string') {
          const norm = normalizeHostEdaVersionString(eda.version);
          if (norm) cachedHostEdaVersion = norm;
        }
      } catch (_e) {
        // Ignore host API errors
      }
    }

    function detectHostEdaVersion() {
      if (cachedHostEdaVersion) return cachedHostEdaVersion;
      try {
        if (typeof hasEda !== 'function' || !hasEda() || typeof eda === 'undefined' || !eda) {
          return '';
        }
        if (eda.sys_Environment && typeof eda.sys_Environment.getVersion === 'function') {
          const res = eda.sys_Environment.getVersion();
          if (res && typeof res.then === 'function') {
            res.then((val) => {
              const norm = normalizeHostEdaVersionString(val);
              if (norm) cachedHostEdaVersion = norm;
            }).catch(() => {});
            return cachedHostEdaVersion;
          }
          const norm = normalizeHostEdaVersionString(res);
          if (norm) cachedHostEdaVersion = norm;
          return cachedHostEdaVersion;
        }
        if (typeof eda.version === 'string') {
          const norm = normalizeHostEdaVersionString(eda.version);
          if (norm) cachedHostEdaVersion = norm;
          return cachedHostEdaVersion;
        }
        return '';
      } catch (_e) {
        return '';
      }
    }

    function bucketLatencyMs(ms) {
      const n = Number(ms);
      if (!Number.isFinite(n) || n < 0) return 'unknown';
      if (n < 50) return '<50ms';
      if (n < 200) return '50-200ms';
      if (n < 1000) return '200ms-1s';
      if (n < 5000) return '1-5s';
      return '5s+';
    }

    function isBrowserDnt() {
      try {
        if (typeof navigator !== 'undefined' && navigator) {
          if (navigator.doNotTrack === '1' || navigator.doNotTrack === 'yes') return true;
          if ('msDoNotTrack' in navigator && navigator.msDoNotTrack === '1') return true;
        }
        if (typeof window !== 'undefined' && window && 'doNotTrack' in window && window.doNotTrack === '1') return true;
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
        const rawEnabled = window.localStorage.getItem(ENABLED_STORAGE_KEY);
        if (rawEnabled === '1' || rawEnabled === 'true') {
          enabledPref = true;
        } else {
          // Telemetry is opt-in (disabled by default) unless explicitly enabled locally or via server config.
          enabledPref = false;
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
          const base = getValidatedBridgeBase();
          if (typeof isLoopbackEndpointUrl === 'function' && !isLoopbackEndpointUrl(base)) {
            return null;
          }
          return base;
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
      const hostEdaVer = detectHostEdaVersion();
      if (hostEdaVer) {
        headers['X-EprjPhys-Host-Eda-Version'] = hostEdaVer;
      }
      if (typeof getBridgeSessionToken === 'function') {
        const bridgeToken = getBridgeSessionToken(base);
        if (bridgeToken) {
          headers['X-EprjPhys-Bridge-Token'] = bridgeToken;
        }
      }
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

    function sanitizeStringValue(raw) {
      return String(raw)
        .replace(WIN_PATH_RE, '<redacted_path>')
        .replace(POSIX_PATH_RE, '<redacted_path>')
        .replace(EMAIL_RE, '<redacted_email>')
        .replace(TOKEN_RE, '<redacted_token>')
        .replace(MAC_RE, '<redacted_mac>')
        .replace(IPV4_RE, '<redacted_ip>')
        .replace(PRC_ID_RE, '<redacted_id>')
        .replace(PRC_MOBILE_RE, '<redacted_phone>')
        .replace(EDA_FILE_RE, '<redacted_file>')
        .slice(0, 64);
    }

    function isSensitivePropKey(k) {
      if (!k || !SAFE_ID_RE.test(k)) return true;
      if (SAFE_AGGREGATE_KEY_RE.test(k)) return false;
      if (k.indexOf('return_path_') === 0) return false;
      return FORBIDDEN_KEY_RE.test(k);
    }

    function sanitizeProps(props) {
      if (!props || typeof props !== 'object') return {};
      const out = {};
      const keys = Object.keys(props);
      let kept = 0;
      for (let i = 0; i < keys.length && kept < 24; i += 1) {
        const k = keys[i];
        if (isSensitivePropKey(k)) continue;
        const v = props[k];
        if (v === null || v === undefined) continue;
        if (typeof v === 'boolean') {
          out[k] = v;
          kept += 1;
        } else if (typeof v === 'number') {
          if (Number.isFinite(v)) {
            out[k] = Math.round(v * 1000) / 1000;
            kept += 1;
          }
        } else if (typeof v === 'string') {
          out[k] = sanitizeStringValue(v);
          kept += 1;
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
      const batch = [];
      for (let i = 0; i < queue.length && batch.length < MAX_BATCH_SIZE; i += 1) {
        if (!inFlightEvents.has(queue[i])) {
          batch.push(queue[i]);
        }
      }
      if (batch.length === 0) return { ok: true, sent: 0 };
      for (let i = 0; i < batch.length; i += 1) {
        inFlightEvents.add(batch[i]);
      }

      const run = (async () => {
        try {
          const hostEdaVer = detectHostEdaVersion();
          const ingestBody = hostEdaVer ? { events: batch, host_eda_version: hostEdaVer } : { events: batch };
          const data = await loopbackJson('/api/v1/telemetry/ingest', 'POST', ingestBody, { keepalive: Boolean(o.keepalive) });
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
          for (let i = 0; i < batch.length; i += 1) {
            inFlightEvents.delete(batch[i]);
          }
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

    let pendingWatermarkSync = false;

    function buildWatermarkPostBody() {
      const st = (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.getSettingsState === 'function')
        ? EpWatermark.getSettingsState()
        : { enabled: false, clipboardWatermarkEnabled: false, fields: {} };
      return {
        watermark_enabled: Boolean(st.enabled),
        clipboard_watermark_enabled: Boolean(st.clipboardWatermarkEnabled),
        watermark_fields: Object.assign({}, st.fields || {}),
      };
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
      if (data.watermark && typeof data.watermark === 'object' && !pendingWatermarkSync) {
        if (typeof EpWatermark.applyServerWatermarkState === 'function') {
          EpWatermark.applyServerWatermarkState(data.watermark);
        }
      }
      if (data.watermark_spec && typeof data.watermark_spec === 'object') {
        EpWatermark.applySpec(data.watermark_spec);
      } else if (data.watermark && data.watermark.enabled === false) {
        if (typeof EpWatermark.clearSpec === 'function') {
          EpWatermark.clearSpec();
        }
      }
      if (typeof Bus !== 'undefined' && Bus && typeof Bus.emit === 'function') {
        Bus.emit('telemetry:config', getPrivacyState());
      }
    }

    async function pushWatermarkConfig() {
      pendingWatermarkSync = true;
      try {
        const pushed = await loopbackJson('/api/v1/telemetry/config', 'POST', buildWatermarkPostBody());
        if (pushed && pushed.ok !== false) {
          pendingWatermarkSync = false;
          applyServerConfigResponse(pushed);
          return { ok: true, synced: true, watermark: pushed.watermark || null };
        }
      } catch (_e) {
        // Keep pendingWatermarkSync true so next syncWithBridge() retries.
      }
      return { ok: true, synced: false };
    }

    async function syncWithBridge() {
      if (syncInFlight) return syncInFlight;
      syncInFlight = (async () => {
        try {
          if (pendingLocalSync || pendingWatermarkSync) {
            const postBody = Object.assign(
              {},
              pendingLocalSync ? { enabled: Boolean(enabledPref) } : {},
              pendingWatermarkSync ? buildWatermarkPostBody() : {}
            );
            const pushed = await loopbackJson('/api/v1/telemetry/config', 'POST', postBody);
            if (pushed && pushed.ok !== false) {
              pendingLocalSync = false;
              pendingWatermarkSync = false;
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

    function flushClickAggregations() {
      const keys = Object.keys(clickBuckets);
      if (keys.length === 0) return 0;
      const now = Date.now();
      let emitted = 0;
      for (let i = 0; i < keys.length; i += 1) {
        const k = keys[i];
        const entry = clickBuckets[k];
        delete clickBuckets[k];
        if (!entry || entry.click_count <= 0) continue;
        const props = Object.assign({}, entry.props, {
          click_count: entry.click_count,
          window_ms: Math.max(0, now - entry.startedAt),
        });
        if (enqueueEvent('ui.control_click', props)) {
          emitted += 1;
        }
      }
      return emitted;
    }

    function bindDelegatedControls() {
      if (typeof document === 'undefined') return;
      document.addEventListener('click', (ev) => {
        if (!isEnabled()) return;
        try {
          const source = /** @type {Element | null} */ (ev.target);
          const target = source?.closest?.('button, [role="tab"], input[type="checkbox"], [data-ep-track]');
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
          if (dataTrack && SAFE_ATTR_RE.test(dataTrack)) props.track_tag = dataTrack;

          const bucketKey = [
            props.ws,
            props.control_tag,
            props.control_id || '',
            props.data_ws || '',
            props.data_tab || '',
            props.data_cat || '',
            props.track_tag || '',
          ].join('|');
          let entry = clickBuckets[bucketKey];
          if (!entry) {
            entry = { props, click_count: 0, startedAt: Date.now() };
            clickBuckets[bucketKey] = entry;
          }
          entry.click_count += 1;
        } catch (_e) {
          // Never interrupt user clicks
        }
      }, true);
    }

    let canvasFlushTimer = null;
    let clickFlushTimer = null;
    let queueFlushTimer = null;

    function clearFlushTimers() {
      if (canvasFlushTimer !== null) {
        clearInterval(canvasFlushTimer);
        canvasFlushTimer = null;
      }
      if (clickFlushTimer !== null) {
        clearInterval(clickFlushTimer);
        clickFlushTimer = null;
      }
      if (queueFlushTimer !== null) {
        clearInterval(queueFlushTimer);
        queueFlushTimer = null;
      }
    }

    function destroy() {
      clearFlushTimers();
      if (typeof EpWatermark !== 'undefined' && EpWatermark && typeof EpWatermark.unmountOverlay === 'function') {
        EpWatermark.unmountOverlay();
      }
    }

    function handlePageUnload() {
      if (unloaded) return;
      unloaded = true;
      try {
        const now = Date.now();
        pauseDwellTimers(now);
        flushCanvasAggregations();
        flushClickAggregations();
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
      } finally {
        clearFlushTimers();
      }
    }

    function init() {
      if (initialized) return;
      initialized = true;
      loadLocalState();
      probeHostEdaVersionAsync();
      EpWatermark.init();
      bindDelegatedControls();

      if (typeof document !== 'undefined') {
        document.addEventListener('visibilitychange', () => {
          const now = Date.now();
          if (document.hidden) {
            pauseDwellTimers(now);
            flushCanvasAggregations();
            flushClickAggregations();
            flush({ keepalive: true });
          } else {
            resumeDwellTimers(now);
          }
        });
      }
      if (typeof window !== 'undefined') {
        window.addEventListener('pagehide', handlePageUnload);
        window.addEventListener('beforeunload', handlePageUnload);
        window.addEventListener('error', (ev) => {
          if (!isEnabled() || runtimeErrorsEmitted >= MAX_RUNTIME_ERRORS_PER_SESSION) return;
          runtimeErrorsEmitted += 1;
          try {
            const errName = (ev && ev.error && ev.error.name) ? String(ev.error.name) : 'Error';
            const safeName = SAFE_ID_RE.test(errName) ? errName : 'Error';
            const ws = (typeof Router !== 'undefined' && Router && typeof Router.current === 'function')
              ? Router.current()
              : activeWsName;
            enqueueEvent('ui.runtime_error', {
              ws,
              source: 'window_error',
              error_type: safeName,
            }, { status: 'error' });
          } catch (_e) { /* ignore */ }
        });
        window.addEventListener('unhandledrejection', (ev) => {
          if (!isEnabled() || runtimeErrorsEmitted >= MAX_RUNTIME_ERRORS_PER_SESSION) return;
          runtimeErrorsEmitted += 1;
          try {
            const reason = ev ? ev.reason : null;
            const errName = (reason && reason.name) ? String(reason.name) : 'UnhandledRejection';
            const safeName = SAFE_ID_RE.test(errName) ? errName : 'UnhandledRejection';
            const ws = (typeof Router !== 'undefined' && Router && typeof Router.current === 'function')
              ? Router.current()
              : activeWsName;
            enqueueEvent('ui.runtime_error', {
              ws,
              source: 'unhandled_rejection',
              error_type: safeName,
            }, { status: 'error' });
          } catch (_e) { /* ignore */ }
        });
      }

      clearFlushTimers();
      canvasFlushTimer = setInterval(() => {
        try { flushCanvasAggregations(); } catch (_e) { /* ignore */ }
      }, CANVAS_FLUSH_INTERVAL_MS);

      clickFlushTimer = setInterval(() => {
        try { flushClickAggregations(); } catch (_e) { /* ignore */ }
      }, CLICK_FLUSH_INTERVAL_MS);

      queueFlushTimer = setInterval(() => {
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
          const bootProps = {
            ws,
            has_eda: typeof hasEda === 'function' ? Boolean(hasEda()) : false,
            theme,
            viewport_bucket: bucketViewport(),
          };
          const hostEdaVer = detectHostEdaVersion();
          if (hostEdaVer) bootProps.host_eda_version = hostEdaVer;
          track('session.boot', bootProps);
        } catch (_e) {
          // Ignore boot telemetry errors
        }
      }, 0);
    }

    return {
      init,
      destroy,
      isEnabled,
      setEnabled,
      getPrivacyState,
      syncWithBridge,
      pushWatermarkConfig,
      track,
      trackWorkspaceSwitch,
      trackPrimaryAction,
      recordCanvasInteraction,
      flushCanvasAggregations,
      flushClickAggregations,
      detectHostEdaVersion,
      bucketLatencyMs,
      flush,
      bucketChars,
      sanitizeStringValue,
    };
  })();

  EpTelemetry.init();
