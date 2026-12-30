  // ===== EDS DialogFocus: shared focus trap, Escape dismissal, and opener restoration =====
  EDS.DialogFocus = (() => {
    const dialogs = new WeakMap();
    const openStack = [];
    const tabSelector = 'a[href], button, input:not([type="hidden"]), select, textarea, summary, [tabindex]';
    let docEscapeBound = false;

    function isAvailable(el) {
      return el instanceof HTMLElement && el.isConnected && !el.matches(':disabled') && !el.closest('[hidden], [inert]') &&
        el.getClientRects().length > 0 && getComputedStyle(el).visibility === 'visible';
    }

    function isOpen(dialog, entry) {
      if (!dialog || dialog.isConnected === false) return false;
      if (entry && entry.kind === 'overlay') {
        return typeof entry.isOpen === 'function' ? Boolean(entry.isOpen()) : !dialog.hidden;
      }
      const mode = entry ? entry.visibility : (dialog.hasAttribute('hidden') ? 'hidden' : 'class');
      if (mode === 'hidden') return !dialog.hidden;
      return dialog.classList.contains('open') || Boolean(dialog.open) || (dialog.tagName === 'DIALOG' && dialog.hasAttribute('open'));
    }

    function restoreFocusTarget(target) {
      if (!target || target === document.body || !isAvailable(target)) return false;
      try {
        target.focus({ preventScroll: true });
        return true;
      } catch (_e) {
        return false;
      }
    }

    function focusInitial(dialog, initialId) {
      const initial = initialId ? document.getElementById(initialId) : null;
      if (initial && isAvailable(initial)) {
        initial.focus({ preventScroll: true });
      }
      if (!dialog.contains(document.activeElement)) {
        const first = [...dialog.querySelectorAll(tabSelector)].find((el) => el.tabIndex >= 0 && isAvailable(el));
        if (first) first.focus({ preventScroll: true });
      }
      if (!dialog.contains(document.activeElement)) {
        dialog.focus({ preventScroll: true });
      }
    }

    function bindDocumentEscape() {
      if (docEscapeBound || typeof document === 'undefined' || !document.addEventListener) return;
      docEscapeBound = true;
      document.addEventListener('keydown', (ev) => {
        if (ev.key !== 'Escape' || ev.defaultPrevented || ev.isComposing || ev.altKey || ev.ctrlKey || ev.metaKey) return;
        for (let i = openStack.length - 1; i >= 0; i -= 1) {
          const dialog = openStack[i];
          const entry = dialogs.get(dialog);
          if (!entry || !isOpen(dialog, entry)) {
            openStack.splice(i, 1);
            continue;
          }
          if (typeof entry.close === 'function') {
            ev.preventDefault();
            ev.stopPropagation();
            entry.close('escape');
          }
          return;
        }
      }, true);
    }

    function attachOverlay(el, opts) {
      if (!el || typeof el.addEventListener !== 'function') {
        return { detach() {}, restoreOpener() { return false; } };
      }
      const o = opts && typeof opts === 'object' ? opts : {};
      bindDocumentEscape();

      const opener = o.opener !== undefined ? o.opener : document.activeElement;
      const anchor = o.anchor || null;
      const dismissOnFocusOut = Boolean(o.dismissOnFocusOut);
      let detached = false;

      const entry = {
        kind: 'overlay',
        opener,
        anchor,
        isOpen: typeof o.isOpen === 'function' ? o.isOpen : () => el.isConnected && !el.hidden,
        close: (reason) => {
          if (typeof o.close === 'function') o.close(reason);
        },
      };
      dialogs.set(el, entry);
      const existingIdx = openStack.indexOf(el);
      if (existingIdx !== -1) openStack.splice(existingIdx, 1);
      openStack.push(el);

      const isInsideOverlayOrAnchor = (node) => Boolean(
        node instanceof Node && (el.contains(node) || (anchor && anchor.contains(node)))
      );

      const onFocusOut = (ev) => {
        if (detached || !dismissOnFocusOut || !isOpen(el, entry)) return;
        const next = ev.relatedTarget;
        if (next) {
          if (isInsideOverlayOrAnchor(next)) return;
          entry.close('focusout');
          return;
        }
        queueMicrotask(() => {
          if (detached || !isOpen(el, entry)) return;
          const active = document.activeElement;
          if (active && isInsideOverlayOrAnchor(active)) return;
          entry.close('focusout');
        });
      };

      if (dismissOnFocusOut) {
        el.addEventListener('focusout', onFocusOut);
      }

      function restoreOpener() {
        return restoreFocusTarget(entry.anchor || entry.opener);
      }

      function detach(detachOpts) {
        if (detached) return;
        detached = true;
        if (dismissOnFocusOut) {
          el.removeEventListener('focusout', onFocusOut);
        }
        const idx = openStack.indexOf(el);
        if (idx !== -1) openStack.splice(idx, 1);
        dialogs.delete(el);

        const d = detachOpts && typeof detachOpts === 'object' ? detachOpts : {};
        const mode = d.restoreFocus !== undefined ? d.restoreFocus : 'if-inside';
        if (mode === false) return;
        if (mode === 'always') {
          restoreFocusTarget(entry.anchor || entry.opener);
          return;
        }
        const active = document.activeElement;
        if (el.contains(active) || active === document.body) {
          restoreFocusTarget(entry.opener);
        }
      }

      return { detach, restoreOpener };
    }

    function configure(dialog, initialId, triggerId, closeFn, opts) {
      if (!dialog || typeof dialog.addEventListener !== 'function') return;
      const o = opts && typeof opts === 'object' ? opts : {};
      const visibility = o.visibility || (dialog.hasAttribute('hidden') ? 'hidden' : 'class');
      const existing = dialogs.get(dialog);
      if (existing) {
        existing.initialId = initialId;
        existing.triggerId = triggerId;
        existing.close = closeFn;
        existing.visibility = visibility;
        return;
      }
      const entry = { initialId, triggerId, close: closeFn, visibility, opener: null };
      dialogs.set(dialog, entry);
      bindDocumentEscape();
      if (dialog.tagName === 'DIALOG' && initialId) {
        dialog.querySelector('#' + initialId)?.setAttribute('autofocus', '');
      } else if (dialog.tagName !== 'DIALOG' && !dialog.hasAttribute('tabindex')) {
        dialog.setAttribute('tabindex', '-1');
      }
      dialog.addEventListener('cancel', (ev) => {
        ev.preventDefault();
        if (typeof entry.close === 'function') entry.close();
      });
      dialog.addEventListener('keydown', (ev) => {
        // Leave the control's key handling and browser defaults available inside the dialog.
        ev.stopPropagation();
        if (ev.key === 'Escape' && !ev.defaultPrevented && !ev.altKey && !ev.ctrlKey && !ev.metaKey) {
          if (isOpen(dialog, entry) && typeof entry.close === 'function') {
            ev.preventDefault();
            entry.close();
          }
          return;
        }
        if (ev.key !== 'Tab' || ev.defaultPrevented || ev.altKey || ev.ctrlKey || ev.metaKey) return;
        const candidates = [...dialog.querySelectorAll(tabSelector)];
        const isTabStop = (el) => el.tabIndex >= 0 && isAvailable(el);
        if (!ev.shiftKey) candidates.reverse();
        const current = document.activeElement;
        const edge = candidates.find(isTabStop);
        if (!edge) {
          ev.preventDefault();
          dialog.focus({ preventScroll: true });
          return;
        }
        if (current !== edge && current !== dialog && dialog.contains(current)) return;
        ev.preventDefault();
        candidates.reverse().find(isTabStop)?.focus();
      });
      dialog.addEventListener('focusout', (ev) => {
        if (ev.relatedTarget) return;
        queueMicrotask(() => {
          // Removing or disabling a focused control can leave focus on the document body.
          if (isOpen(dialog, entry) && document.hasFocus() && document.activeElement === document.body) {
            focusInitial(dialog, entry.initialId);
          }
        });
      });
    }

    function open(dialog, opener) {
      if (!dialog) return;
      const entry = dialogs.get(dialog);
      const visibility = entry ? entry.visibility : (dialog.hasAttribute('hidden') ? 'hidden' : 'class');
      if (entry && isOpen(dialog, entry)) {
        focusInitial(dialog, entry.initialId);
        return;
      }
      if (entry) {
        entry.opener = opener || document.activeElement;
      }
      if (visibility === 'hidden') {
        dialog.hidden = false;
      } else {
        dialog.classList.add('open');
      }
      if (dialog.tagName === 'DIALOG' && !dialog.open) {
        if (typeof dialog.showModal === 'function') {
          try {
            dialog.showModal();
          } catch (_e) {
            dialog.setAttribute?.('open', 'open');
          }
        } else {
          dialog.setAttribute?.('open', 'open');
        }
      }
      if (!entry) return;
      const idx = openStack.indexOf(dialog);
      if (idx !== -1) openStack.splice(idx, 1);
      openStack.push(dialog);
      focusInitial(dialog, entry.initialId);
    }

    function close(dialog) {
      if (!dialog) return;
      const entry = dialogs.get(dialog);
      if (!entry) {
        if (typeof dialog.close === 'function' && dialog.open) {
          try { dialog.close(); } catch (_e) {}
        }
        if (dialog.tagName === 'DIALOG' && dialog.hasAttribute?.('open')) {
          dialog.removeAttribute?.('open');
        }
        dialog.classList.remove('open');
        return;
      }
      if (!isOpen(dialog, entry)) return;
      const idx = openStack.indexOf(dialog);
      if (idx !== -1) openStack.splice(idx, 1);
      const active = document.activeElement;
      const restore = dialog.contains(active) || active === document.body;
      if (typeof dialog.close === 'function' && dialog.open) {
        try { dialog.close(); } catch (_e) {}
      }
      if (dialog.tagName === 'DIALOG' && dialog.hasAttribute?.('open')) {
        dialog.removeAttribute?.('open');
      }
      if (entry.visibility === 'hidden') {
        dialog.hidden = true;
      } else {
        dialog.classList.remove('open');
      }
      if (restore) {
        const opener = entry.opener && entry.opener !== document.body && isAvailable(entry.opener)
          ? entry.opener
          : (entry.triggerId ? document.getElementById(entry.triggerId) : null);
        opener?.focus({ preventScroll: true });
      }
      entry.opener = null;
    }

    return { configure, open, close, attachOverlay };
  })();
