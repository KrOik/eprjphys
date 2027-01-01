  // ===== EDS Spotlight: an anchored hint, never a modal or a click shield =====
  EDS.SpotlightGuide = (() => {
    const sessionDone = new Set();
    const storageKey = (id) => 'eprjphys_spotlight_' + id;
    let active = null;
    let frame = null;

    function completed(id) {
      if (sessionDone.has(id)) return true;
      try { return window.localStorage.getItem(storageKey(id)) === '1'; }
      catch (_) { return false; }
    }

    function reset(id) {
      sessionDone.delete(id);
      try { window.localStorage.removeItem(storageKey(id)); } catch (_) {}
    }

    function blocked() {
      return document.querySelector('dialog[open], dialog.open') ||
        document.querySelector('.eds-drawer-backdrop.show') ||
        document.querySelector('.eds-drawer-backdrop.open') ||
        document.querySelector('#stitchDrawer.show') ||
        document.querySelector('#advBar.show') ||
        document.querySelector('#intentDrawer.show');
    }

    function targetFor(step) {
      let el = step?.target;
      if (typeof el === 'string') {
        try { el = document.querySelector(el); } catch (_) { return null; }
      }
      if (!el?.getBoundingClientRect || el.isConnected === false) return null;
      const r = el.getBoundingClientRect();
      if (!r.width || !r.height || window.getComputedStyle?.(el).visibility === 'hidden') return null;
      return el;
    }

    function element(parent, tag, cls, text) {
      const el = document.createElement(tag);
      el.className = cls;
      if (text != null) el.textContent = text;
      parent.appendChild(el);
      return el;
    }

    // The shell scales #edsApp with a transform. Put both fixed nodes on body,
    // outside that transform, and use viewport coordinates for all measurements.
    function place() {
      const g = active;
      if (!g) return;
      const target = targetFor(g.steps[g.index]);
      if (!target || blocked()) return dismiss(false);
      if (target !== g.target) {
        if (g.target) g.resize?.unobserve(g.target);
        g.target = target;
        g.resize?.observe(target);
      }

      const view = window.visualViewport;
      const x = view?.offsetLeft || 0;
      const y = view?.offsetTop || 0;
      const w = view?.width || window.innerWidth;
      const h = view?.height || window.innerHeight;
      const r = target.getBoundingClientRect();
      const left = Math.max(x, r.left);
      const top = Math.max(y, r.top);
      const right = Math.min(x + w, r.right);
      const bottom = Math.min(y + h, r.bottom);
      if (right <= left || bottom <= top) return dismiss(false);
      Object.assign(g.ring.style, {
        left: left + 'px', top: top + 'px',
        width: (right - left) + 'px', height: (bottom - top) + 'px',
      });

      // Reserve the target before measuring long copy. Prefer 96px for the
      // heading and buttons; in a short viewport try a narrow side placement.
      const gap = 8;
      const below = y + h - bottom;
      const above = top - y;
      const vertical = Math.max(above, below) - 2 * gap;
      const horizontal = Math.max(left - x, x + w - right) - 2 * gap;
      const side = vertical < 96 && horizontal >= 160;
      const style = g.card.style;
      style.maxWidth = (side ? horizontal : Math.max(0, w - 2 * gap)) + 'px';
      style.maxHeight = (vertical >= 96 ? vertical : Math.max(0, h - 2 * gap)) + 'px';
      const box = g.card.getBoundingClientRect();
      let cx = (left + right - box.width) / 2;
      let cy = (top + bottom - box.height) / 2;
      if (below >= box.height + 2 * gap) cy = bottom + gap;
      else if (above >= box.height + 2 * gap) cy = top - box.height - gap;
      else if (x + w - right >= box.width + 2 * gap) cx = right + gap;
      else if (left - x >= box.width + 2 * gap) cx = left - box.width - gap;
      else cy = below >= above ? bottom + gap : top - box.height - gap;
      style.left = Math.max(x + gap, Math.min(cx, x + w - box.width - gap)) + 'px';
      style.top = Math.max(y + gap, Math.min(cy, y + h - box.height - gap)) + 'px';
    }

    function schedule() {
      if (!active || frame != null) return;
      frame = window.requestAnimationFrame(() => { frame = null; place(); });
    }

    function showStep() {
      const g = active;
      const step = g.steps[g.index];
      const last = g.index === g.steps.length - 1;
      g.count.textContent = (g.index + 1) + '/' + g.steps.length;
      g.title.textContent = step.title || '';
      g.body.textContent = step.body || '';
      g.next.textContent = last ? '完成' : '下一步';
      g.next.setAttribute('data-ep-track', last ? 'spotlight_finish' : 'spotlight_next');
      g.copy.scrollTop = 0;
      place();
    }

    function advance() {
      if (!active) return;
      if (active.index + 1 === active.steps.length) return dismiss(true);
      active.index += 1;
      showStep();
    }

    // Capture once, before a rail/tab handler can replace its own DOM.
    // Advance only when the active step explicitly opts in via advanceOnClick.
    // Neither cancel the host action nor let one click advance nested steps twice.
    function onClick(ev) {
      const step = active?.steps[active.index];
      if (step?.advanceOnClick && !active.card.contains(ev.target) && active.target?.contains(ev.target)) advance();
    }

    function onKey(ev) {
      if (ev.key === 'Escape' && !ev.isComposing && !ev.defaultPrevented && !blocked()) {
        ev.preventDefault();
        ev.stopPropagation();
        dismiss(true);
      }
    }

    /** @param {'addEventListener' | 'removeEventListener'} method */
    function listen(method, useFallbackKey) {
      document[method]('click', onClick, true);
      if (useFallbackKey) document[method]('keydown', onKey, true);
      document[method]('scroll', schedule, true);
      window[method]('resize', schedule);
      window.visualViewport?.[method]('resize', schedule);
      window.visualViewport?.[method]('scroll', schedule);
    }

    function dismiss(markDone = true) {
      const g = active;
      if (!g) return;
      active = null;
      listen('removeEventListener', !g.overlay);
      if (frame != null) window.cancelAnimationFrame(frame);
      frame = null;
      g.resize?.disconnect();
      g.mutations?.disconnect();
      g.overlay?.detach({ restoreFocus: 'if-inside' });
      g.ring.remove();
      g.card.remove();
      if (markDone) {
        sessionDone.add(g.id);
        try { window.localStorage.setItem(storageKey(g.id), '1'); } catch (_) {}
      }
      g.opts?.onDismiss?.(markDone);
    }

    function start(id, steps, opts) {
      if (!id || !Array.isArray(steps) || !document.body || blocked()) return false;
      const visible = steps.filter(targetFor);
      if (!visible.length) return false;
      dismiss(false);
      const priorFocus = document.activeElement;
      const ring = element(document.body, 'div', 'eds-spotlight-ring');
      ring.setAttribute('aria-hidden', 'true');
      const card = element(document.body, 'section', 'eds-spotlight-card');
      card.setAttribute('aria-label', '快速引导');
      const copy = element(card, 'div', 'eds-spotlight-copy');
      copy.setAttribute('aria-live', 'polite');
      copy.setAttribute('aria-atomic', 'true');
      const head = element(copy, 'div', 'eds-spotlight-head');
      const count = element(head, 'span', 'eds-spotlight-count');
      const title = element(head, 'strong', 'eds-spotlight-title');
      const body = element(copy, 'div', 'eds-spotlight-body');
      const actions = element(card, 'div', 'eds-spotlight-actions');
      const skip = element(actions, 'button', 'btn btn-ghost eds-spotlight-skip', '跳过 ✕');
      const next = element(actions, 'button', 'btn eds-spotlight-next');
      skip.type = next.type = 'button';
      skip.title = '跳过引导（Esc）';
      skip.setAttribute('aria-keyshortcuts', 'Escape');
      skip.setAttribute('data-ep-track', 'spotlight_skip');
      skip.addEventListener('click', () => dismiss(true));
      next.addEventListener('click', advance);
      const overlay = EDS.DialogFocus?.attachOverlay
        ? EDS.DialogFocus.attachOverlay(card, {
          opener: priorFocus,
          isOpen: () => active !== null && active.card === card && card.isConnected,
          close: () => dismiss(true),
        })
        : null;
      active = { id, steps: visible, index: 0, opts, ring, card, copy, count, title, body, next, overlay,
        resize: /** @type {ResizeObserver | null} */ (null),
        mutations: /** @type {MutationObserver | null} */ (null),
      };
      listen('addEventListener', !overlay);
      if (window.ResizeObserver) {
        active.resize = new window.ResizeObserver(schedule);
        active.resize.observe(card);
      }
      if (window.MutationObserver) {
        // A workspace/rail redraw can replace a target or open a dialog.
        // Ignore our own position updates so idle guides cost no frames.
        active.mutations = new window.MutationObserver((records) => {
          if (records.some(({ target }) => target !== ring && !card.contains(target))) schedule();
        });
        active.mutations.observe(document.body, {
          subtree: true, childList: true, attributes: true,
          attributeFilter: ['style', 'class', 'hidden', 'open'],
        });
      }
      showStep();
      return active !== null;
    }

    function maybeAutoStart(id, steps, opts) {
      return !active && !completed(id) && start(id, steps, opts);
    }

    return { start, maybeAutoStart, dismiss, reset, isActive: () => active !== null };
  })();
