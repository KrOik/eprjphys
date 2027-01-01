  // ===== Shared Display-Scale Popover Controller (Physics & Thermal Canvases) =====
  const CanvasScaleController = (() => {
    const DEFAULT_PALETTE_ID = 'physics_heat';
    const MIN_OPACITY = 0.1;
    const MAX_OPACITY = 1.0;

    /** @type {Set<() => void>} */
    const openClosers = new Set();

    function getPaletteEntry(id) {
      if (typeof PcbCanvasEngine !== 'undefined' && PcbCanvasEngine && typeof PcbCanvasEngine.getScalarPalette === 'function') {
        return PcbCanvasEngine.getScalarPalette(id);
      }
      return {
        id: DEFAULT_PALETTE_ID,
        label: '热力 (默认)',
        sample: null,
        cssGradient: () => '',
      };
    }

    function getPaletteList() {
      if (typeof PcbCanvasEngine !== 'undefined' && PcbCanvasEngine && typeof PcbCanvasEngine.listScalarPalettes === 'function') {
        return PcbCanvasEngine.listScalarPalettes();
      }
      return [getPaletteEntry(DEFAULT_PALETTE_ID)];
    }

    /** @type {WeakMap<object, { length: number, percentiles: Map<string, { min: number, max: number } | null>, minPos: number | undefined }>} */
    const fieldStatsCache = new WeakMap();

    /**
     * Get or initialize per-array cache entry, invalidated if array length changes.
     * @param {ArrayLike<number> | null | undefined} values
     */
    function getFieldStatsEntry(values) {
      if (!values || typeof values !== 'object') return null;
      let entry = fieldStatsCache.get(values);
      if (!entry || entry.length !== values.length) {
        entry = { length: values.length, percentiles: new Map(), minPos: undefined };
        fieldStatsCache.set(values, entry);
      }
      return entry;
    }

    /**
     * Compute percentile bounds [low, high] from finite values in an array / TypedArray.
     * @param {ArrayLike<number> | null | undefined} values
     * @param {number} [lowP]
     * @param {number} [highP]
     * @returns {{ min: number, max: number } | null}
     */
    function computePercentileBounds(values, lowP = 0.02, highP = 0.98) {
      if (!values || !values.length) return null;
      const entry = getFieldStatsEntry(values);
      const cacheKey = lowP + ':' + highP;
      if (entry && entry.percentiles.has(cacheKey)) {
        const cached = entry.percentiles.get(cacheKey);
        return cached ? { min: cached.min, max: cached.max } : null;
      }
      let count = 0;
      for (let i = 0; i < values.length; i += 1) {
        if (Number.isFinite(values[i])) count += 1;
      }
      if (count === 0) {
        if (entry) entry.percentiles.set(cacheKey, null);
        return null;
      }
      const sorted = new Float64Array(count);
      let cursor = 0;
      for (let i = 0; i < values.length; i += 1) {
        const v = values[i];
        if (Number.isFinite(v)) sorted[cursor++] = v;
      }
      sorted.sort();
      let result;
      if (count === 1) {
        result = { min: sorted[0], max: sorted[0] };
      } else {
        const pick = (p) => {
          const pos = Math.max(0, Math.min(1, p)) * (count - 1);
          const lo = Math.floor(pos);
          const hi = Math.min(count - 1, Math.ceil(pos));
          if (lo === hi) return sorted[lo];
          return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo);
        };
        const min = pick(lowP);
        const max = pick(highP);
        result = !(max > min) ? { min: sorted[0], max: sorted[count - 1] } : { min, max };
      }
      if (entry) entry.percentiles.set(cacheKey, result);
      return { min: result.min, max: result.max };
    }

    /**
     * Compute positive log floor when vmin <= 0 in logarithmic scale mode.
     * Uses the smallest positive finite sample strictly below vmax, or vmax * 1e-3 fallback.
     * @param {ArrayLike<number> | null | undefined} values
     * @param {number} vmax
     * @returns {number}
     */
    function computeLogFloor(values, vmax) {
      if (!(vmax > 0)) return 0;
      let minPos = Infinity;
      if (values && values.length) {
        const entry = getFieldStatsEntry(values);
        if (entry && entry.minPos !== undefined) {
          minPos = entry.minPos;
        } else {
          for (let i = 0; i < values.length; i += 1) {
            const v = values[i];
            if (Number.isFinite(v) && v > 0 && v < minPos) {
              minPos = v;
            }
          }
          if (entry) entry.minPos = minPos;
        }
      }
      const fallback = vmax * 1e-3;
      if (Number.isFinite(minPos) && minPos > 0 && minPos < vmax) {
        return minPos;
      }
      return fallback;
    }

    /**
     * Validate manual Min / Max input strings.
     * @param {string | number | null | undefined} minRaw
     * @param {string | number | null | undefined} maxRaw
     * @param {boolean} [logScale]
     * @returns {{ ok: boolean, min: number | null, max: number | null, error: string }}
     */
    function validateManualBounds(minRaw, maxRaw, logScale = false) {
      const sMin = String(minRaw == null ? '' : minRaw).trim();
      const sMax = String(maxRaw == null ? '' : maxRaw).trim();
      if (!sMin || !sMax) {
        return { ok: false, min: null, max: null, error: '请输入有效的下限和上限数值' };
      }
      const min = Number(sMin);
      const max = Number(sMax);
      if (!Number.isFinite(min) || !Number.isFinite(max)) {
        return { ok: false, min: null, max: null, error: '下限和上限必须为有效数字' };
      }
      if (min >= max) {
        return { ok: false, min: null, max: null, error: '下限须严格小于上限' };
      }
      if (logScale && (min <= 0 || max <= 0)) {
        return { ok: false, min: null, max: null, error: '对数刻度下下限和上限均须大于 0' };
      }
      return { ok: true, min, max, error: '' };
    }

    function createDefaultModeState() {
      return {
        rangeMode: 'auto',
        manualMin: null,
        manualMax: null,
        logScale: false,
        opacity: null,
        paletteId: DEFAULT_PALETTE_ID,
      };
    }

    function formatInputNumber(v) {
      if (!Number.isFinite(v)) return '';
      const abs = Math.abs(v);
      if (abs === 0) return '0';
      if (abs >= 100) return String(Number(v.toFixed(1)));
      if (abs >= 1) return String(Number(v.toFixed(2)));
      if (abs >= 0.01) return String(Number(v.toFixed(3)));
      return String(Number(v.toPrecision(3)));
    }

    /**
     * Pure resolution of effective display-scale values for a given mode state & field context.
     * @param {{ rangeMode: string, manualMin: number | null, manualMax: number | null, logScale: boolean, opacity: number | null, paletteId: string }} modeState
     * @param {{ fieldArr?: ArrayLike<number> | null, rawMin: number, rawMax: number, hasData: boolean, defaultOpacity: number, minSpan?: number }} ctx
     */
    function resolveScaleState(modeState, ctx) {
      const rangeMode = modeState.rangeMode === 'p98' || modeState.rangeMode === 'manual'
        ? modeState.rangeMode
        : 'auto';
      const defaultOpacity = Math.max(MIN_OPACITY, Math.min(MAX_OPACITY, Number.isFinite(ctx.defaultOpacity) ? ctx.defaultOpacity : 0.58));
      const opacity = modeState.opacity != null && Number.isFinite(modeState.opacity)
        ? Math.max(MIN_OPACITY, Math.min(MAX_OPACITY, modeState.opacity))
        : defaultOpacity;
      const palette = getPaletteEntry(modeState.paletteId);
      const wantLog = Boolean(modeState.logScale);

      let vmin = Number.isFinite(ctx.rawMin) ? ctx.rawMin : 0;
      let vmax = Number.isFinite(ctx.rawMax) ? ctx.rawMax : 1;

      if (ctx.hasData) {
        if (rangeMode === 'p98') {
          const pct = computePercentileBounds(ctx.fieldArr, 0.02, 0.98);
          if (pct && Number.isFinite(pct.min) && Number.isFinite(pct.max) && pct.max > pct.min) {
            vmin = pct.min;
            vmax = pct.max;
          }
        } else if (rangeMode === 'manual'
          && Number.isFinite(modeState.manualMin)
          && Number.isFinite(modeState.manualMax)
          && modeState.manualMax > modeState.manualMin) {
          vmin = modeState.manualMin;
          vmax = modeState.manualMax;
        }
      }

      if (ctx.minSpan > 0 && rangeMode === 'auto' && vmax < vmin + ctx.minSpan) {
        vmax = vmin + ctx.minSpan;
      }

      let effectiveLog = false;
      if (wantLog && ctx.hasData && vmax > 0) {
        if (rangeMode !== 'manual' && !(vmin > 0)) {
          vmin = computeLogFloor(ctx.fieldArr, vmax);
        }
        if (vmin > 0 && vmax > vmin) {
          effectiveLog = true;
        }
      }

      let logFallbackReason = '';
      if (wantLog && !effectiveLog) {
        if (!ctx.hasData) {
          logFallbackReason = '当前无有效场数据，已回退为线性刻度';
        } else if (!(vmax > 0)) {
          logFallbackReason = '当前场数据不含正值，已回退为线性刻度';
        } else if (rangeMode === 'manual' && !(vmin > 0)) {
          logFallbackReason = '手动下限须大于 0，已回退为线性刻度';
        } else {
          logFallbackReason = '当前数据范围不支持对数刻度，已回退为线性刻度';
        }
      }

      const badges = [];
      if (rangeMode === 'p98') badges.push('P98');
      else if (rangeMode === 'manual') badges.push('手动');
      if (effectiveLog) badges.push('对数');
      const opacityChanged = modeState.opacity != null && Math.abs(opacity - defaultOpacity) > 0.005;
      const paletteChanged = palette.id !== DEFAULT_PALETTE_ID;
      const isCustom = badges.length > 0 || opacityChanged || paletteChanged;
      const badgeText = badges.length > 0 ? badges.join('·') : (isCustom ? '•' : '');

      return {
        rangeMode,
        vmin,
        vmax,
        logScale: effectiveLog,
        wantLog,
        logFallbackReason,
        opacity,
        defaultOpacity,
        paletteId: palette.id,
        colorRamp: palette.sample,
        cssGradient: palette.cssGradient('var(--legend-angle, 90deg)'),
        isCustom,
        badgeText,
      };
    }

    function closeAll(except) {
      for (const closer of Array.from(openClosers)) {
        if (closer !== except) closer();
      }
    }

    /**
     * Create a shared display-scale popover controller bound to a toolbar trigger button and legend gradient.
     * @param {{
     *   id: string,
     *   getTrigger: () => HTMLElement | null,
     *   getLegendGrad: () => HTMLElement | null,
     *   defaultOpacity?: number | (() => number),
     *   onChange?: () => void,
     * }} options
     */
    function create(options) {
      const opts = options || /** @type {any} */ ({});
      /** @type {Map<string, ReturnType<typeof createDefaultModeState>>} */
      const modeStates = new Map();
      let activeMode = 'drop_mv';
      let lastContext = {
        mode: activeMode,
        unit: '',
        rawMin: 0,
        rawMax: 1,
        vmin: 0,
        vmax: 1,
        hasData: false,
        defaultOpacity: 0.58,
        logScale: false,
        logFallbackReason: '',
      };

      /** @type {HTMLDivElement | null} */
      let popEl = null;
      let isOpen = false;
      let triggerBound = null;
      let validationError = '';

      function getModeState(mode) {
        const key = String(mode || activeMode || 'default');
        let st = modeStates.get(key);
        if (!st) {
          st = createDefaultModeState();
          modeStates.set(key, st);
        }
        return st;
      }

      function resolveDefaultOpacity() {
        if (typeof opts.defaultOpacity === 'function') {
          const val = opts.defaultOpacity();
          return Number.isFinite(val) ? val : 0.58;
        }
        return Number.isFinite(opts.defaultOpacity) ? opts.defaultOpacity : 0.58;
      }

      function emitChange() {
        if (typeof opts.onChange === 'function') opts.onChange();
      }

      /** @type {HTMLElement | null} */
      let lastGradEl = null;
      let lastGradCss = '';
      let lastGradApplied = '';

      function syncTriggerBadge(resolved) {
        const btn = typeof opts.getTrigger === 'function' ? opts.getTrigger() : null;
        if (!btn) return;
        const nextActive = Boolean(resolved && resolved.isCustom);
        if (btn.classList.contains('is-active') !== nextActive) {
          btn.classList.toggle('is-active', nextActive);
        }
        const nextExpanded = isOpen ? 'true' : 'false';
        if (btn.getAttribute('aria-expanded') !== nextExpanded) {
          btn.setAttribute('aria-expanded', nextExpanded);
        }
        const badge = btn.querySelector('.scale-pop-badge');
        if (badge instanceof HTMLElement) {
          const nextText = resolved ? resolved.badgeText : '';
          const nextHidden = !(resolved && resolved.badgeText);
          if (badge.textContent !== nextText) {
            badge.textContent = nextText;
          }
          if (badge.hidden !== nextHidden) {
            badge.hidden = nextHidden;
          }
        }
      }

      function syncLegendGradient(paletteId, cssOverride) {
        const grad = typeof opts.getLegendGrad === 'function' ? opts.getLegendGrad() : null;
        if (!grad || !grad.style) return;
        const css = cssOverride != null
          ? cssOverride
          : getPaletteEntry(paletteId).cssGradient('var(--legend-angle, 90deg)');
        if (!css) return;
        if (grad === lastGradEl && css === lastGradCss && grad.style.background === lastGradApplied) {
          return;
        }
        if (grad.style.background !== css) {
          grad.style.background = css;
        }
        lastGradEl = grad;
        lastGradCss = css;
        lastGradApplied = grad.style.background;
      }

      function close() {
        if (!isOpen) return;
        isOpen = false;
        openClosers.delete(close);
        if (popEl) {
          popEl.classList.remove('open');
          popEl.hidden = true;
        }
        const btn = typeof opts.getTrigger === 'function' ? opts.getTrigger() : null;
        if (btn) btn.setAttribute('aria-expanded', 'false');
      }

      function positionPopover() {
        if (!popEl || !isOpen) return;
        const btn = typeof opts.getTrigger === 'function' ? opts.getTrigger() : null;
        if (!btn || typeof btn.getBoundingClientRect !== 'function') return;
        const rect = btn.getBoundingClientRect();
        const popW = popEl.offsetWidth || 268;
        const popH = popEl.offsetHeight || 260;
        const vw = typeof window !== 'undefined' ? window.innerWidth : 1080;
        const vh = typeof window !== 'undefined' ? window.innerHeight : 720;
        const left = Math.max(6, Math.min(rect.left, vw - popW - 6));
        let top = rect.bottom + 4;
        if (top + popH > vh - 6 && rect.top - popH - 4 >= 6) {
          top = rect.top - popH - 4;
        } else {
          top = Math.max(6, Math.min(top, vh - popH - 6));
        }
        popEl.style.left = Math.round(left) + 'px';
        popEl.style.top = Math.round(top) + 'px';
      }

      function syncPopoverUi(preserveInputs = false) {
        if (!popEl) return;
        const st = getModeState(activeMode);
        const effOpacity = st.opacity != null ? st.opacity : lastContext.defaultOpacity;
        const pct = Math.round(effOpacity * 100);

        popEl.querySelectorAll('[data-scale-range]').forEach((el) => {
          const on = el.getAttribute('data-scale-range') === st.rangeMode;
          el.classList.toggle('active', on);
          el.setAttribute('aria-pressed', on ? 'true' : 'false');
        });
        const effectiveLog = Boolean(lastContext.logScale);
        popEl.querySelectorAll('[data-scale-axis]').forEach((el) => {
          const isLogBtn = el.getAttribute('data-scale-axis') === 'log';
          const on = isLogBtn === effectiveLog;
          el.classList.toggle('active', on);
          el.setAttribute('aria-pressed', on ? 'true' : 'false');
        });

        const noticeEl = popEl.querySelector('[data-scale-notice]');
        if (noticeEl instanceof HTMLElement) {
          const fallbackMsg = st.logScale && !effectiveLog
            ? (lastContext.logFallbackReason || '当前场数据不支持对数刻度，已回退为线性刻度')
            : '';
          if (noticeEl.textContent !== fallbackMsg) {
            noticeEl.textContent = fallbackMsg;
          }
          const nextHidden = !fallbackMsg;
          if (noticeEl.hidden !== nextHidden) {
            noticeEl.hidden = nextHidden;
          }
        }

        const manualBox = popEl.querySelector('[data-scale-manual-box]');
        if (manualBox instanceof HTMLElement) {
          manualBox.hidden = st.rangeMode !== 'manual';
        }
        const unitEls = popEl.querySelectorAll('[data-scale-unit]');
        unitEls.forEach((u) => { u.textContent = lastContext.unit || ''; });

        const minInput = /** @type {HTMLInputElement | null} */ (popEl.querySelector('[data-scale-min]'));
        const maxInput = /** @type {HTMLInputElement | null} */ (popEl.querySelector('[data-scale-max]'));
        if (!preserveInputs && minInput && maxInput) {
          const activeEl = typeof document !== 'undefined' ? document.activeElement : null;
          if (activeEl !== minInput) {
            minInput.value = formatInputNumber(st.manualMin != null ? st.manualMin : lastContext.vmin);
          }
          if (activeEl !== maxInput) {
            maxInput.value = formatInputNumber(st.manualMax != null ? st.manualMax : lastContext.vmax);
          }
        }
        if (minInput) minInput.classList.toggle('is-invalid', Boolean(validationError));
        if (maxInput) maxInput.classList.toggle('is-invalid', Boolean(validationError));

        const errEl = popEl.querySelector('[data-scale-error]');
        if (errEl instanceof HTMLElement) {
          errEl.textContent = validationError;
          errEl.hidden = !validationError;
        }

        const opSlider = /** @type {HTMLInputElement | null} */ (popEl.querySelector('[data-scale-opacity]'));
        const opVal = popEl.querySelector('[data-scale-opacity-val]');
        if (opSlider) opSlider.value = String(pct);
        if (opVal) opVal.textContent = pct + '%';

        popEl.querySelectorAll('[data-scale-palette]').forEach((el) => {
          const on = el.getAttribute('data-scale-palette') === st.paletteId;
          el.classList.toggle('active', on);
          el.setAttribute('aria-pressed', on ? 'true' : 'false');
        });
      }

      function applyManualInputs() {
        if (!popEl) return;
        const st = getModeState(activeMode);
        const minInput = /** @type {HTMLInputElement | null} */ (popEl.querySelector('[data-scale-min]'));
        const maxInput = /** @type {HTMLInputElement | null} */ (popEl.querySelector('[data-scale-max]'));
        const check = validateManualBounds(minInput?.value, maxInput?.value, st.logScale);
        if (!check.ok) {
          validationError = check.error;
          syncPopoverUi(true);
          return;
        }
        validationError = '';
        st.rangeMode = 'manual';
        st.manualMin = check.min;
        st.manualMax = check.max;
        syncPopoverUi(true);
        emitChange();
      }

      function ensurePopover() {
        if (typeof document === 'undefined' || !document.body) return popEl;
        if (popEl) {
          if (!popEl.isConnected) document.body.appendChild(popEl);
          return popEl;
        }
        const popId = (opts.id || 'scale') + 'Popover';
        const existing = document.getElementById(popId);
        if (existing) existing.remove();
        const el = document.createElement('div');
        el.id = popId;
        el.className = 'so-menu-pop scale-pop';
        el.setAttribute('role', 'dialog');
        el.setAttribute('aria-label', '色阶与显示设置');
        el.hidden = true;

        const palettesHtml = getPaletteList().map((p) => {
          const grad = p.cssGradient('90deg');
          return (
            '<button type="button" class="scale-pal-btn" data-scale-palette="' + p.id + '" aria-pressed="false">' +
              '<span class="scale-pal-swatch" style="background:' + grad + '"></span>' +
              '<span class="scale-pal-name">' + (typeof escapeHtml === 'function' ? escapeHtml(p.label) : p.label) + '</span>' +
            '</button>'
          );
        }).join('');

        el.innerHTML =
          '<div class="scale-pop-head">' +
            '<span class="scale-pop-title">色阶显示</span>' +
            '<button type="button" class="btn btn-xs scale-pop-reset" data-scale-reset>重置</button>' +
          '</div>' +
          '<div class="scale-pop-section">' +
            '<div class="scale-pop-label">范围</div>' +
            '<div class="scale-seg" role="group" aria-label="范围模式">' +
              '<button type="button" class="scale-seg-btn" data-scale-range="auto" aria-pressed="true">自动</button>' +
              '<button type="button" class="scale-seg-btn" data-scale-range="p98" aria-pressed="false">P2-P98</button>' +
              '<button type="button" class="scale-seg-btn" data-scale-range="manual" aria-pressed="false">手动</button>' +
            '</div>' +
            '<div class="scale-manual-box" data-scale-manual-box hidden>' +
              '<label class="scale-num-field">' +
                '<span>下限</span>' +
                '<input type="number" step="any" data-scale-min aria-label="色阶下限" />' +
                '<em data-scale-unit></em>' +
              '</label>' +
              '<label class="scale-num-field">' +
                '<span>上限</span>' +
                '<input type="number" step="any" data-scale-max aria-label="色阶上限" />' +
                '<em data-scale-unit></em>' +
              '</label>' +
              '<div class="scale-pop-error" data-scale-error role="alert" hidden></div>' +
            '</div>' +
          '</div>' +
          '<div class="scale-pop-section">' +
            '<div class="scale-pop-label">刻度</div>' +
            '<div class="scale-seg" role="group" aria-label="刻度类型">' +
              '<button type="button" class="scale-seg-btn" data-scale-axis="linear" aria-pressed="true">线性</button>' +
              '<button type="button" class="scale-seg-btn" data-scale-axis="log" aria-pressed="false">对数</button>' +
            '</div>' +
            '<div class="scale-pop-notice" data-scale-notice role="status" hidden></div>' +
          '</div>' +
          '<div class="scale-pop-section">' +
            '<div class="scale-pop-row">' +
              '<span class="scale-pop-label">不透明度</span>' +
              '<span class="scale-pop-val" data-scale-opacity-val>58%</span>' +
            '</div>' +
            '<input type="range" class="scale-pop-slider" data-scale-opacity min="10" max="100" step="1" value="58" aria-label="热力图不透明度" />' +
          '</div>' +
          '<div class="scale-pop-section">' +
            '<div class="scale-pop-label">配色</div>' +
            '<div class="scale-pal-grid" role="group" aria-label="配色方案">' + palettesHtml + '</div>' +
          '</div>';

        el.addEventListener('click', (ev) => {
          const target = ev.target instanceof Element ? ev.target : null;
          if (!target) return;
          const st = getModeState(activeMode);

          const rangeBtn = target.closest('[data-scale-range]');
          if (rangeBtn) {
            const next = rangeBtn.getAttribute('data-scale-range') || 'auto';
            validationError = '';
            st.rangeMode = next;
            if (next === 'manual') {
              if (st.manualMin == null || !Number.isFinite(st.manualMin)) st.manualMin = lastContext.vmin;
              if (st.manualMax == null || !Number.isFinite(st.manualMax) || st.manualMax <= st.manualMin) {
                st.manualMax = lastContext.vmax > st.manualMin ? lastContext.vmax : st.manualMin + 1;
              }
            }
            syncPopoverUi(false);
            positionPopover();
            emitChange();
            return;
          }

          const axisBtn = target.closest('[data-scale-axis]');
          if (axisBtn) {
            const nextLog = axisBtn.getAttribute('data-scale-axis') === 'log';
            if (nextLog && st.rangeMode === 'manual') {
              const minInput = /** @type {HTMLInputElement | null} */ (el.querySelector('[data-scale-min]'));
              const maxInput = /** @type {HTMLInputElement | null} */ (el.querySelector('[data-scale-max]'));
              const rawMin = minInput && minInput.value !== '' ? minInput.value : st.manualMin;
              const rawMax = maxInput && maxInput.value !== '' ? maxInput.value : st.manualMax;
              const check = validateManualBounds(rawMin, rawMax, true);
              if (!check.ok) {
                validationError = check.error;
                syncPopoverUi(true);
                return;
              }
              st.manualMin = check.min;
              st.manualMax = check.max;
            }
            validationError = '';
            st.logScale = nextLog;
            if (!nextLog) {
              lastContext.logScale = false;
              lastContext.logFallbackReason = '';
            } else if (!lastContext.hasData) {
              lastContext.logScale = false;
              lastContext.logFallbackReason = '当前无有效场数据，已回退为线性刻度';
            } else if (!(lastContext.vmax > 0)) {
              lastContext.logScale = false;
              lastContext.logFallbackReason = '当前场数据不含正值，已回退为线性刻度';
            } else {
              lastContext.logScale = true;
              lastContext.logFallbackReason = '';
            }
            syncPopoverUi(false);
            positionPopover();
            emitChange();
            return;
          }

          const palBtn = target.closest('[data-scale-palette]');
          if (palBtn) {
            const nextPal = palBtn.getAttribute('data-scale-palette') || DEFAULT_PALETTE_ID;
            st.paletteId = getPaletteEntry(nextPal).id;
            syncLegendGradient(st.paletteId);
            syncPopoverUi(true);
            emitChange();
            return;
          }

          if (target.closest('[data-scale-reset]')) {
            reset(activeMode);
          }
        });

        const minInput = el.querySelector('[data-scale-min]');
        const maxInput = el.querySelector('[data-scale-max]');
        if (minInput) {
          minInput.addEventListener('input', applyManualInputs);
          minInput.addEventListener('change', applyManualInputs);
        }
        if (maxInput) {
          maxInput.addEventListener('input', applyManualInputs);
          maxInput.addEventListener('change', applyManualInputs);
        }

        const opSlider = /** @type {HTMLInputElement | null} */ (el.querySelector('[data-scale-opacity]'));
        if (opSlider) {
          opSlider.addEventListener('input', () => {
            const pct = Math.max(10, Math.min(100, Number(opSlider.value) || 58));
            const st = getModeState(activeMode);
            st.opacity = pct / 100;
            const opVal = el.querySelector('[data-scale-opacity-val]');
            if (opVal) opVal.textContent = pct + '%';
            emitChange();
          });
        }

        document.body.appendChild(el);
        popEl = el;
        return popEl;
      }

      function open() {
        const el = ensurePopover();
        if (!el) return;
        closeAll(close);
        isOpen = true;
        openClosers.add(close);
        syncPopoverUi(false);
        el.hidden = false;
        el.classList.add('open');
        positionPopover();
        const btn = typeof opts.getTrigger === 'function' ? opts.getTrigger() : null;
        if (btn) btn.setAttribute('aria-expanded', 'true');
      }

      function toggle() {
        if (isOpen) close();
        else open();
      }

      function bindTrigger() {
        const btn = typeof opts.getTrigger === 'function' ? opts.getTrigger() : null;
        if (!btn || btn === triggerBound || typeof btn.addEventListener !== 'function') return;
        triggerBound = btn;
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          toggle();
        });
      }

      function reset(mode) {
        const key = String(mode || activeMode || 'default');
        modeStates.set(key, createDefaultModeState());
        validationError = '';
        if (key === activeMode) {
          lastContext.logScale = false;
          lastContext.logFallbackReason = '';
        }
        syncLegendGradient(DEFAULT_PALETTE_ID);
        syncPopoverUi(false);
        positionPopover();
        emitChange();
      }

      /**
       * Resolve effective display scale for the current render pass and synchronize UI/legend/badge.
       * @param {{ mode?: string, fieldArr?: ArrayLike<number> | null, rawMin: number, rawMax: number, hasData: boolean, unit?: string, defaultOpacity?: number, minSpan?: number }} ctx
       */
      function resolve(ctx) {
        bindTrigger();
        const mode = String(ctx.mode || activeMode || 'default');
        const modeChanged = mode !== activeMode;
        activeMode = mode;
        if (modeChanged) validationError = '';

        const st = getModeState(mode);
        const defOp = ctx.defaultOpacity != null && Number.isFinite(ctx.defaultOpacity)
          ? ctx.defaultOpacity
          : resolveDefaultOpacity();
        const resolved = resolveScaleState(st, {
          fieldArr: ctx.fieldArr,
          rawMin: ctx.rawMin,
          rawMax: ctx.rawMax,
          hasData: Boolean(ctx.hasData),
          defaultOpacity: defOp,
          minSpan: ctx.minSpan,
        });

        lastContext = {
          mode,
          unit: ctx.unit || '',
          rawMin: ctx.rawMin,
          rawMax: ctx.rawMax,
          vmin: resolved.vmin,
          vmax: resolved.vmax,
          hasData: Boolean(ctx.hasData),
          defaultOpacity: defOp,
          logScale: resolved.logScale,
          logFallbackReason: resolved.logFallbackReason,
        };

        syncLegendGradient(resolved.paletteId, resolved.cssGradient);
        syncTriggerBadge(resolved);
        if (isOpen) {
          syncPopoverUi(!modeChanged && Boolean(validationError));
        }
        return resolved;
      }

      function getState(mode) {
        return { ...getModeState(mode || activeMode) };
      }

      function setState(mode, patch) {
        const st = getModeState(mode || activeMode);
        if (patch && typeof patch === 'object') {
          if (patch.rangeMode === 'auto' || patch.rangeMode === 'p98' || patch.rangeMode === 'manual') {
            st.rangeMode = patch.rangeMode;
          }
          if ('manualMin' in patch) st.manualMin = patch.manualMin;
          if ('manualMax' in patch) st.manualMax = patch.manualMax;
          if ('logScale' in patch) st.logScale = Boolean(patch.logScale);
          if ('opacity' in patch) {
            st.opacity = patch.opacity == null
              ? null
              : Math.max(MIN_OPACITY, Math.min(MAX_OPACITY, Number(patch.opacity)));
          }
          if ('paletteId' in patch) st.paletteId = getPaletteEntry(patch.paletteId).id;
        }
        validationError = '';
        if (String(mode || activeMode || 'default') === activeMode && !st.logScale) {
          lastContext.logScale = false;
          lastContext.logFallbackReason = '';
        }
        if (isOpen) syncPopoverUi(false);
        emitChange();
      }

      if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
        document.addEventListener('pointerdown', (ev) => {
          if (!isOpen || !popEl) return;
          const target = ev.target instanceof Node ? ev.target : null;
          if (!target) return;
          const btn = typeof opts.getTrigger === 'function' ? opts.getTrigger() : null;
          if (popEl.contains(target) || (btn && btn.contains(target))) return;
          close();
        });
        document.addEventListener('keydown', (ev) => {
          if (!isOpen || ev.key !== 'Escape') return;
          close();
          const btn = typeof opts.getTrigger === 'function' ? opts.getTrigger() : null;
          if (btn && typeof btn.focus === 'function') btn.focus({ preventScroll: true });
        });
      }
      if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
        window.addEventListener('resize', () => {
          if (isOpen) positionPopover();
        });
      }

      bindTrigger();

      return {
        resolve,
        open,
        close,
        toggle,
        reset,
        getState,
        setState,
        isOpen: () => isOpen,
        getPopoverElement: () => ensurePopover(),
        getActiveMode: () => activeMode,
      };
    }

    return {
      DEFAULT_PALETTE_ID,
      computePercentileBounds,
      computeLogFloor,
      validateManualBounds,
      resolveScaleState,
      create,
      closeAll,
    };
  })();
