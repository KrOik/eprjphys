  // Older DOM hosts can expose the same-origin workbench directly. SDK-only
  // and origin-isolated hosts never need access to another document.
  function isStoreHostDomDisabled() {
    return typeof IS_STORE_BUILD !== 'undefined' && Boolean(IS_STORE_BUILD);
  }
  /** @type {HTMLIFrameElement | null} */
  let ownedPanelFrame = null;
  function localPanelFrame() {
    if (isStoreHostDomDisabled()) return null;
    let found = null;
    /* @@BEGIN_DEV_HOST_DOM */
    try {
      if (typeof document !== 'undefined') {
        const { parent: host } = window;
        if (host && host !== window) {
          if (ownedPanelFrame && ownedPanelFrame.isConnected !== false &&
              (!ownedPanelFrame.contentWindow || ownedPanelFrame.contentWindow === window)) {
            found = ownedPanelFrame;
          } else {
            const doc = host.document;
            if (doc.querySelectorAll?.('canvas').length ||
                doc.querySelector?.('iframe[data-eprjphys-panel-id="eprjphys_main_panel"]')) {
              const active = /** @type {HTMLIFrameElement | null} */ (doc.activeElement);
              ownedPanelFrame = active?.tagName === 'IFRAME' && (!active.contentWindow || active.contentWindow === window)
                ? active
                : Array.from(doc.querySelectorAll('iframe')).find(frame => frame.contentWindow === window) || null;
              found = ownedPanelFrame;
            }
          }
        }
      }
    } catch (_) { found = null; }
    /* @@END_DEV_HOST_DOM */
    return found;
  }

  const PANEL_COLLAPSE_MIN_PX = 80;

  function isElementVisuallyCollapsed(hostWin, frame) {
    if (!frame) return false;
    // A wrapper can legitimately have zero size (e.g. display:contents).
    // The iframe's own box already accounts for display:none ancestors.
    const rect = frame.getBoundingClientRect?.();
    if (rect && (rect.width < PANEL_COLLAPSE_MIN_PX || rect.height < PANEL_COLLAPSE_MIN_PX)) return true;
    const style = hostWin?.getComputedStyle?.(frame);
    return style?.display === 'none' || style?.visibility === 'hidden' || style?.opacity === '0';
  }

  // Used both by the SDK callback and the iframe when the entry runs in a worker.
  function findHostCanvasFocusTarget(hostDoc, excludeRoot) {
    let best = null;
    let bestArea = 0;
    const win = hostDoc.defaultView;
    for (const canvas of hostDoc.querySelectorAll?.('canvas') || []) {
      if (excludeRoot?.contains?.(canvas) || canvas.closest?.('[inert], [aria-hidden="true"]')) continue;
      const r = canvas.getBoundingClientRect();
      if (r.width < 120 || r.height < 120) continue;
      const style = win?.getComputedStyle(canvas);
      if (style && (style.visibility !== 'visible' || style.display === 'none' || style.opacity === '0')) continue;
      if (canvas.checkVisibility && !canvas.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue;
      const area = win
        ? Math.max(0, Math.min(r.right, win.innerWidth) - Math.max(0, r.left)) *
          Math.max(0, Math.min(r.bottom, win.innerHeight) - Math.max(0, r.top))
        : r.width * r.height;
      if (area > bestArea) {
        best = canvas;
        bestArea = area;
      }
    }
    if (!best || best.hasAttribute?.('tabindex') || best.tabIndex >= 0) return best;
    const parent = best.closest?.('[tabindex]');
    return parent && parent !== hostDoc.body && parent !== hostDoc.documentElement &&
      !parent.contains?.(excludeRoot) ? parent : best;
  }

  function focusPanelCanvas(target) {
    if (!target?.focus) return;
    if (isStoreHostDomDisabled()) return;
    /* @@BEGIN_DEV_HOST_DOM */
    // Bare canvases ignore focus(). Keep them out of the tab order and undo
    // the temporary attribute on blur unless the host took ownership of it.
    if (target.tagName === 'CANVAS' && target.tabIndex < 0 && !target.hasAttribute('tabindex')) {
      const cleanup = () => {
        target.removeEventListener('blur', cleanup);
        if (target.getAttribute('tabindex') === '-1') target.removeAttribute('tabindex');
      };
      target.setAttribute('tabindex', '-1');
      target.addEventListener('blur', cleanup);
      try { target.focus({ preventScroll: true }); }
      finally { if (target.ownerDocument.activeElement !== target) cleanup(); }
    } else {
      target.focus({ preventScroll: true });
    }
    /* @@END_DEV_HOST_DOM */
  }

  function dispatchEscapeToHostCanvas(hostWin, hostDoc, targetEl) {
    if (isStoreHostDomDisabled()) return false;
    let dispatched = false;
    /* @@BEGIN_DEV_HOST_DOM */
    const dispatchTarget = targetEl || (hostDoc && (hostDoc.activeElement || hostDoc.body)) || hostWin;
    if (dispatchTarget && typeof dispatchTarget.dispatchEvent === 'function') {
      const KeyEvt = (hostWin && hostWin.KeyboardEvent) || (typeof KeyboardEvent !== 'undefined' ? KeyboardEvent : null);
      if (KeyEvt) {
        const init = {
          key: 'Escape',
          code: 'Escape',
          keyCode: 27,
          which: 27,
          bubbles: true,
          cancelable: true,
          composed: true,
        };
        // The physical keyup will land on the newly focused canvas.
        const synthetic = new KeyEvt('keydown', init);
        try { synthetic.__eprjphysForwarded = true; } catch (err) { recordHostDiagnostic('focus', 'dispatchEscape.tagSynthetic', err); }
        try {
          Object.defineProperty(synthetic, 'keyCode', { value: 27 });
          Object.defineProperty(synthetic, 'which', { value: 27 });
        } catch (err) {
          recordHostDiagnostic('focus', 'dispatchEscape.defineKeyCode', err);
        }
        dispatchTarget.dispatchEvent(synthetic);
        dispatched = true;
      }
    }
    /* @@END_DEV_HOST_DOM */
    return dispatched;
  }

  function returnPanelFocus(hostWin, frame, root, localDoc, forwardEscape) {
    if (isStoreHostDomDisabled()) {
      try {
        localDoc?.activeElement?.blur?.();
      } catch (err) {
        recordHostDiagnostic('focus', 'returnPanelFocus.blurLocal', err);
      }
      return false;
    }
    let returned = false;
    /* @@BEGIN_DEV_HOST_DOM */
    const doc = hostWin?.document;
    if (doc && !doc.hidden && doc.hasFocus?.() !== false) {
      if (root === doc.body || root === doc.documentElement) root = null;
      const hostIsEditing = () => {
        const active = doc.activeElement;
        return active && active !== doc.body && active !== doc.documentElement &&
          active !== frame && active !== root && !root?.contains?.(active);
      };
      if (!hostIsEditing()) {
        try {
          const inner = localDoc ? window : frame?.contentWindow;
          (localDoc || inner?.document)?.activeElement?.blur?.();
          inner?.blur?.();
        } catch (_) { /* isolated or detached iframe */ }
        // Blur handlers can open a host editor synchronously.
        if (!hostIsEditing()) {
          const active = doc.activeElement;
          if (active && active !== doc.body && active !== doc.documentElement) active.blur?.();
          if (!hostIsEditing()) {
            let target = null;
            try {
              target = findHostCanvasFocusTarget(doc, root);
              focusPanelCanvas(target);
            } catch (_) { /* The board may have been removed during close. */ }
            if (doc.activeElement === target || !hostIsEditing()) {
              try { hostWin.focus?.(); } catch (err) { recordHostDiagnostic('focus', 'returnPanelFocus.focusHostWin', err); }
              forwardEscape?.(hostWin, doc, target);
              returned = true;
            }
          }
        }
      }
    }
    /* @@END_DEV_HOST_DOM */
    return returned;
  }
