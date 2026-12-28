  const AboutModal = (() => {
    const dialogs = new WeakMap();
    const tabSelector = 'a[href], button, input:not([type="hidden"]), select, textarea, summary, [tabindex]';

    function isAvailable(el) {
      return el instanceof HTMLElement && !el.matches(':disabled') && !el.closest('[hidden], [inert]') &&
        el.getClientRects().length > 0 && getComputedStyle(el).visibility === 'visible';
    }

    function enableMaximize(dialog) {
      const surface = dialog.querySelector('.jlc-rules-dialog');
      const header = surface.querySelector('.jlc-rules-head');
      const actions = header.querySelector('.jlc-rules-head-actions');
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn btn-xs btn-ghost about-maximize';
      actions.insertBefore(button, actions.lastElementChild);
      function sync() {
        const expanded = surface.classList.contains('maximized');
        button.title = expanded ? '还原窗口' : '最大化窗口';
        button.setAttribute('aria-label', button.title);
        const path = expanded ? 'M5 4V2H14V11H12 M2 5H11V14H2Z' : 'M2 2H14V14H2Z';
        button.innerHTML = `<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="${path}" fill="none" stroke="currentColor" stroke-width="1.3"/></svg>`;
      }
      function toggle() {
        surface.classList.toggle('maximized');
        sync();
      }
      sync();
      button.addEventListener('click', toggle);
      header.addEventListener('dblclick', (ev) => {
        if (!ev.target.closest('.jlc-rules-head-actions')) toggle();
      });
    }

    function configure(dialog, initialId, triggerId, close, { maximizable = false } = {}) {
      if (maximizable) enableMaximize(dialog);
      dialogs.set(dialog, { initialId, triggerId, opener: null });
      dialog.querySelector('#' + initialId)?.setAttribute('autofocus', '');
      dialog.addEventListener('cancel', (ev) => {
        ev.preventDefault();
        close();
      });
      dialog.addEventListener('keydown', (ev) => {
        // Leave the control's key handling and browser defaults available inside the dialog.
        ev.stopPropagation();
        if (ev.key !== 'Tab' || ev.defaultPrevented || ev.altKey || ev.ctrlKey || ev.metaKey) return;
        const candidates = [...dialog.querySelectorAll(tabSelector)];
        const isTabStop = (el) => el.tabIndex >= 0 && isAvailable(el);
        if (!ev.shiftKey) candidates.reverse();
        const current = document.activeElement;
        const edge = candidates.find(isTabStop);
        if (current !== edge && current !== dialog && dialog.contains(current)) return;
        ev.preventDefault();
        candidates.reverse().find(isTabStop)?.focus();
      });
      dialog.addEventListener('focusout', (ev) => {
        if (ev.relatedTarget) return;
        queueMicrotask(() => {
          // Removing or disabling a focused control can leave focus on the document body.
          if (dialog.open && document.hasFocus() && document.activeElement === document.body) {
            focusInitial(dialog, initialId);
          }
        });
      });
    }

    function focusInitial(dialog, initialId) {
      const initial = document.getElementById(initialId);
      initial?.focus({ preventScroll: true });
      if (!dialog.contains(document.activeElement)) dialog.focus({ preventScroll: true });
    }

    function open(dialog, opener) {
      if (dialog.classList.contains('open')) return;
      const entry = dialogs.get(dialog);
      entry.opener = opener || document.activeElement;
      dialog.classList.add('open');
      dialog.showModal?.();
      focusInitial(dialog, entry.initialId);
    }

    function close(dialog) {
      if (!dialog?.classList.contains('open')) return;
      const entry = dialogs.get(dialog);
      const active = document.activeElement;
      const restore = dialog.contains(active) || active === document.body;
      dialog.close?.();
      dialog.classList.remove('open');
      if (restore) {
        const opener = entry.opener !== document.body && isAvailable(entry.opener)
          ? entry.opener : document.getElementById(entry.triggerId);
        opener?.focus({ preventScroll: true });
      }
      entry.opener = null;
    }

    return { configure, open, close };
  })();
