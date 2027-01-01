  // ===== EDS.CanvasSearch: shared Ctrl+F canvas search-to-zoom popover =====
  (() => {
    /** @type {Set<() => void>} */
    const openClosers = new Set();

    function safeEscapeHtml(str) {
      if (typeof escapeHtml === 'function') return escapeHtml(str);
      return String(str == null ? '' : str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
    }

    function formatLayerList(layers) {
      if (!Array.isArray(layers) || layers.length === 0) return '';
      const fmt = (name) => (typeof formatLayerDisplay === 'function' ? formatLayerDisplay(name) : String(name || ''));
      if (layers.length <= 2) return layers.map(fmt).join(' / ');
      return fmt(layers[0]) + ' / ' + fmt(layers[1]) + ' +' + (layers.length - 2);
    }

    function closeAll() {
      Array.from(openClosers).forEach((fn) => {
        try { fn(); } catch (_err) { /* ignore */ }
      });
    }

    /**
     * Create a shared toolbar-anchored search-to-zoom popover controller.
     * @param {{
     *   id?: string,
     *   getTrigger?: () => HTMLElement | null,
     *   getEngine?: () => any,
     *   getExtraMeta?: (item: any) => string,
     *   onSelect?: (item: any) => void,
     *   onClose?: () => void,
     *   maxResults?: number,
     * }} options
     */
    function create(options) {
      const opts = options && typeof options === 'object' ? options : {};
      const maxResults = Number.isFinite(Number(opts.maxResults)) && Number(opts.maxResults) > 0
        ? Math.floor(Number(opts.maxResults))
        : 10;

      /** @type {HTMLDivElement | null} */
      let popEl = null;
      /** @type {HTMLInputElement | null} */
      let inputEl = null;
      /** @type {HTMLButtonElement | null} */
      let clearBtn = null;
      /** @type {HTMLDivElement | null} */
      let listEl = null;

      let openState = false;
      let activeIndex = 0;
      /** @type {any[]} */
      let currentResults = [];
      let queryText = '';
      let boundListeners = false;

      function getTrigger() {
        return typeof opts.getTrigger === 'function' ? opts.getTrigger() : null;
      }

      function getEngine() {
        return typeof opts.getEngine === 'function' ? opts.getEngine() : null;
      }

      function hasLoadedScene() {
        const engine = getEngine();
        const sc = engine && typeof engine.getScene === 'function'
          ? engine.getScene()
          : (engine && engine.scene);
        return Boolean(sc && !sc.gridOnly);
      }

      function syncTriggerState(isOpen) {
        const trig = getTrigger();
        if (!trig) return;
        trig.classList.toggle('is-active', Boolean(isOpen));
        trig.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
      }

      function positionPopover() {
        if (!popEl || !openState) return;
        const trig = getTrigger();
        const vw = typeof window !== 'undefined' && Number.isFinite(window.innerWidth) ? window.innerWidth : 960;
        const vh = typeof window !== 'undefined' && Number.isFinite(window.innerHeight) ? window.innerHeight : 640;
        const popW = popEl.offsetWidth || 320;
        const popH = popEl.offsetHeight || 260;
        const margin = 8;

        let left = margin;
        let top = 48;
        if (trig && typeof trig.getBoundingClientRect === 'function') {
          const rect = trig.getBoundingClientRect();
          if (rect && (rect.width > 0 || rect.height > 0)) {
            left = rect.left;
            top = rect.bottom + 4;
            if (left + popW > vw - margin) {
              left = Math.max(margin, rect.right - popW);
            }
            if (top + popH > vh - margin && rect.top - popH - 4 >= margin) {
              top = rect.top - popH - 4;
            }
          }
        }
        left = Math.max(margin, Math.min(left, Math.max(margin, vw - popW - margin)));
        top = Math.max(margin, Math.min(top, Math.max(margin, vh - popH - margin)));
        popEl.style.left = Math.round(left) + 'px';
        popEl.style.top = Math.round(top) + 'px';
      }

      function buildRowMeta(item) {
        const parts = [];
        const layerTxt = formatLayerList(item.layers);
        if (layerTxt) parts.push(layerTxt);
        if (Number.isFinite(item.padCount) && item.padCount > 0) {
          parts.push(item.padCount + ' 焊盘');
        }
        if (typeof opts.getExtraMeta === 'function') {
          const extra = String(opts.getExtraMeta(item) || '').trim();
          if (extra) parts.push(extra);
        }
        return parts.join(' · ') || '全板坐标';
      }

      function syncActiveRowDom() {
        if (!listEl) return;
        const rows = listEl.querySelectorAll('.canvas-search-row');
        rows.forEach((row, idx) => {
          const isAct = idx === activeIndex;
          row.classList.toggle('is-active', isAct);
          row.setAttribute('aria-selected', isAct ? 'true' : 'false');
          if (isAct && typeof row.scrollIntoView === 'function') {
            row.scrollIntoView({ block: 'nearest' });
          }
        });
      }

      function renderResults() {
        if (!listEl) return;
        if (clearBtn) {
          clearBtn.hidden = !queryText;
        }
        const engine = getEngine();
        if (!hasLoadedScene() || !engine || typeof engine.searchTargets !== 'function') {
          currentResults = [];
          activeIndex = 0;
          listEl.innerHTML = '<div class="canvas-search-empty" role="status">当前尚未加载板卡几何数据</div>';
          return;
        }
        const items = engine.searchTargets(queryText, { limit: maxResults });
        currentResults = Array.isArray(items) ? items : [];
        if (currentResults.length === 0) {
          activeIndex = 0;
          const qTrim = String(queryText || '').trim();
          const msg = qTrim
            ? ('未找到与 “' + safeEscapeHtml(qTrim) + '” 匹配的元件或网络')
            : '当前板卡暂无可搜索的元件或网络';
          listEl.innerHTML = '<div class="canvas-search-empty" role="status">' + msg + '</div>';
          return;
        }
        if (activeIndex < 0 || activeIndex >= currentResults.length) {
          activeIndex = 0;
        }
        listEl.innerHTML = currentResults.map((item, idx) => {
          const isAct = idx === activeIndex;
          const kindLabel = item.kind === 'net' ? '网络' : '元件';
          const kindCls = item.kind === 'net' ? 'is-net' : 'is-component';
          const meta = buildRowMeta(item);
          return (
            '<button type="button" class="canvas-search-row' + (isAct ? ' is-active' : '') + '" role="option" aria-selected="' + (isAct ? 'true' : 'false') + '" data-search-idx="' + idx + '">' +
              '<span class="canvas-search-row-main">' +
                '<span class="canvas-search-row-head">' +
                  '<span class="canvas-search-name">' + safeEscapeHtml(item.name) + '</span>' +
                  '<span class="canvas-search-kind ' + kindCls + '">' + kindLabel + '</span>' +
                '</span>' +
                '<span class="canvas-search-meta">' + safeEscapeHtml(meta) + '</span>' +
              '</span>' +
              '<span class="canvas-search-enter" aria-hidden="true">↵</span>' +
            '</button>'
          );
        }).join('');
      }

      function commitSelection(index) {
        if (!currentResults.length) return false;
        const idx = Number.isInteger(index) && index >= 0 && index < currentResults.length
          ? index
          : activeIndex;
        const item = currentResults[idx];
        if (!item) return false;
        if (typeof opts.onSelect === 'function') {
          opts.onSelect(item);
        }
        close(false);
        return true;
      }

      function onDocPointerDown(ev) {
        if (!openState || !popEl) return;
        const target = /** @type {Node | null} */ (ev.target);
        if (target && popEl.contains(target)) return;
        const trig = getTrigger();
        if (trig && target && trig.contains(target)) return;
        close(false);
      }

      function onDocKeyDown(ev) {
        if (!openState) return;
        if (ev.key === 'Escape') {
          ev.preventDefault();
          ev.stopPropagation();
          close(true);
        }
      }

      function onViewportChange() {
        if (openState) positionPopover();
      }

      function attachListeners() {
        if (boundListeners || typeof document === 'undefined') return;
        boundListeners = true;
        document.addEventListener('mousedown', onDocPointerDown, true);
        document.addEventListener('keydown', onDocKeyDown, true);
        if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
          window.addEventListener('resize', onViewportChange, { passive: true });
          window.addEventListener('scroll', onViewportChange, { passive: true, capture: true });
        }
      }

      function detachListeners() {
        if (!boundListeners || typeof document === 'undefined') return;
        boundListeners = false;
        document.removeEventListener('mousedown', onDocPointerDown, true);
        document.removeEventListener('keydown', onDocKeyDown, true);
        if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
          window.removeEventListener('resize', onViewportChange);
          window.removeEventListener('scroll', onViewportChange, { capture: true });
        }
      }

      function ensurePopover() {
        if (popEl || typeof document === 'undefined' || !document.body) return popEl;
        const popId = (opts.id || 'canvasSearch') + 'Popover';
        const existing = document.getElementById(popId);
        if (existing) existing.remove();

        const el = document.createElement('div');
        el.id = popId;
        el.className = 'so-menu-pop canvas-search-pop';
        el.setAttribute('role', 'dialog');
        el.setAttribute('aria-label', '查找元件或网络');
        el.hidden = true;

        el.innerHTML =
          '<div class="canvas-search-input-row">' +
            '<span class="canvas-search-icon" aria-hidden="true">' +
              '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">' +
                '<circle cx="7" cy="7" r="4.5"></circle>' +
                '<line x1="10.5" y1="10.5" x2="14" y2="14"></line>' +
              '</svg>' +
            '</span>' +
            '<input type="text" class="canvas-search-input" placeholder="输入位号或网络名（如 U12、VCC）" aria-label="搜索元件或网络" autocomplete="off" spellcheck="false" />' +
            '<button type="button" class="canvas-search-clear" title="清空输入" aria-label="清空输入" hidden>×</button>' +
            '<kbd class="eds-kbd canvas-search-esc">Esc</kbd>' +
          '</div>' +
          '<div class="canvas-search-list" role="listbox" aria-label="搜索结果"></div>' +
          '<div class="canvas-search-foot">' +
            '<span>↑/↓ 选择 · Enter 定位缩放 · Esc 关闭</span>' +
          '</div>';

        inputEl = /** @type {HTMLInputElement | null} */ (el.querySelector('.canvas-search-input'));
        clearBtn = /** @type {HTMLButtonElement | null} */ (el.querySelector('.canvas-search-clear'));
        listEl = /** @type {HTMLDivElement | null} */ (el.querySelector('.canvas-search-list'));

        if (inputEl) {
          inputEl.addEventListener('input', () => {
            queryText = inputEl ? inputEl.value : '';
            activeIndex = 0;
            renderResults();
          });
          inputEl.addEventListener('keydown', (ev) => {
            if (ev.key === 'ArrowDown') {
              ev.preventDefault();
              if (currentResults.length > 0) {
                activeIndex = (activeIndex + 1) % currentResults.length;
                syncActiveRowDom();
              }
            } else if (ev.key === 'ArrowUp') {
              ev.preventDefault();
              if (currentResults.length > 0) {
                activeIndex = (activeIndex - 1 + currentResults.length) % currentResults.length;
                syncActiveRowDom();
              }
            } else if (ev.key === 'Enter') {
              ev.preventDefault();
              commitSelection(activeIndex);
            } else if (ev.key === 'Escape') {
              ev.preventDefault();
              ev.stopPropagation();
              close(true);
            }
          });
        }

        if (clearBtn) {
          clearBtn.addEventListener('click', () => {
            queryText = '';
            activeIndex = 0;
            if (inputEl) {
              inputEl.value = '';
              inputEl.focus();
            }
            renderResults();
          });
        }

        if (listEl) {
          listEl.addEventListener('click', (ev) => {
            const target = /** @type {HTMLElement | null} */ (ev.target);
            const btn = target && typeof target.closest === 'function'
              ? target.closest('.canvas-search-row')
              : null;
            if (!btn) return;
            const idx = Number(btn.getAttribute('data-search-idx'));
            if (Number.isInteger(idx)) commitSelection(idx);
          });
          listEl.addEventListener('mousemove', (ev) => {
            const target = /** @type {HTMLElement | null} */ (ev.target);
            const btn = target && typeof target.closest === 'function'
              ? target.closest('.canvas-search-row')
              : null;
            if (!btn) return;
            const idx = Number(btn.getAttribute('data-search-idx'));
            if (Number.isInteger(idx) && idx !== activeIndex) {
              activeIndex = idx;
              syncActiveRowDom();
            }
          });
        }

        document.body.appendChild(el);
        popEl = el;
        return popEl;
      }

      const closeSelf = () => close(false);

      function open() {
        closeAll();
        const el = ensurePopover();
        if (!el) return;
        openState = true;
        openClosers.add(closeSelf);
        el.hidden = false;
        el.classList.add('open');
        syncTriggerState(true);
        if (inputEl) {
          inputEl.value = queryText;
        }
        renderResults();
        positionPopover();
        attachListeners();
        if (inputEl && typeof inputEl.focus === 'function') {
          inputEl.focus();
          if (queryText && typeof inputEl.select === 'function') {
            inputEl.select();
          }
        }
      }

      function close(restoreFocus) {
        if (!openState) return;
        openState = false;
        openClosers.delete(closeSelf);
        detachListeners();
        if (popEl) {
          popEl.classList.remove('open');
          popEl.hidden = true;
        }
        syncTriggerState(false);
        if (restoreFocus) {
          const trig = getTrigger();
          if (trig && typeof trig.focus === 'function') trig.focus();
        }
        if (typeof opts.onClose === 'function') opts.onClose();
      }

      function toggle() {
        if (openState) close(false);
        else open();
      }

      function setQuery(q) {
        queryText = String(q == null ? '' : q);
        activeIndex = 0;
        if (inputEl) inputEl.value = queryText;
        if (openState) renderResults();
      }

      function refresh() {
        if (openState) {
          renderResults();
          positionPopover();
        }
      }

      function destroy() {
        close(false);
        if (popEl && popEl.parentNode) {
          popEl.parentNode.removeChild(popEl);
        }
        popEl = null;
        inputEl = null;
        clearBtn = null;
        listEl = null;
      }

      return {
        open,
        close,
        toggle,
        isOpen: () => openState,
        setQuery,
        refresh,
        destroy,
        getResults: () => currentResults.slice(),
      };
    }

    const api = { create, closeAll };
    if (typeof EDS !== 'undefined' && EDS) {
      EDS.CanvasSearch = api;
    }
    if (typeof globalThis !== 'undefined') {
      globalThis.__EDS_CANVAS_SEARCH__ = api;
    }
  })();
