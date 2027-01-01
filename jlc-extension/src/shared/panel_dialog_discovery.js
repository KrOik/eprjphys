  function safeContains(parent, child) {
    if (!parent || !child) return false;
    if (parent === child) return true;
    try {
      return typeof parent.contains === 'function' && Boolean(parent.contains(child));
    } catch (_e) {
      return false;
    }
  }

  function safeRect(el) {
    if (!el || typeof el.getBoundingClientRect !== 'function') return null;
    try {
      const r = el.getBoundingClientRect();
      if (!r || !Number.isFinite(r.width) || !Number.isFinite(r.height)) return null;
      const left = Number.isFinite(r.left) ? r.left : 0;
      const top = Number.isFinite(r.top) ? r.top : 0;
      const right = Number.isFinite(r.right) ? r.right : left + r.width;
      const bottom = Number.isFinite(r.bottom) ? r.bottom : top + r.height;
      return { left, top, right, bottom, width: r.width, height: r.height };
    } catch (_e) {
      return null;
    }
  }

  function isOurPanelIframe(f, panelId) {
    if (!f) return false;
    try {
      const fid = String(f.id || '');
      if (panelId && fid === panelId) return true;
      if (typeof f.getAttribute === 'function') {
        const tagged = String(f.getAttribute('data-eprjphys-panel-id') || '');
        if (panelId && tagged === panelId) return true;
        const dataId = String(f.getAttribute('data-id') || f.getAttribute('name') || '');
        if (panelId && dataId === panelId) return true;
      }
      const src = String(((typeof f.getAttribute === 'function' && f.getAttribute('src')) || f.src) || '');
      // Many unrelated extensions also use /iframe/index.html.
      if (panelId && src.indexOf(panelId) >= 0) {
        return true;
      }
      const cw = f.contentWindow;
      if (cw) {
        if (cw.EprjPhysShell) return true;
        const cdoc = cw.document;
        if (cdoc) {
          if (typeof cdoc.getElementById === 'function' && cdoc.getElementById('edsApp')) return true;
          if (typeof cdoc.title === 'string' && cdoc.title.indexOf('EprjPhys') >= 0) return true;
        }
      }
    } catch (_eCheck) {
      // Cross-origin iframe
    }
    return false;
  }

  function findDialogByTitleText(hostDoc) {
    if (!hostDoc || typeof hostDoc.querySelectorAll !== 'function') return { iframe: null, container: null };
    try {
      const candidates = hostDoc.querySelectorAll(
        HEADER_SELECTOR + ', [class*="title"], span, div, h1, h2, h3, h4',
      );
      for (let i = 0; i < candidates.length; i += 1) {
        const el = candidates[i];
        if (!el) continue;
        const txt = String(el.textContent || '').trim();
        if (txt !== 'EprjPhys') continue;
        // A menu entry can also say EprjPhys. Never take over an unrelated
        // frame just because it shares a workspace ancestor with that entry.
        const header = el.closest?.(HEADER_SELECTOR);
        if (!header) continue;
        let cur = el.parentElement;
        for (let depth = 0; cur && depth < 8; depth += 1) {
          if (cur.tagName === 'BODY' || cur.tagName === 'HTML') break;
          const frames = cur.querySelectorAll?.('iframe');
          if (frames?.length) {
            if (frames.length === 1 && safeContains(cur, header) && cur.matches?.(DIALOG_CONTAINER_SELECTOR)) {
              return { iframe: frames[0], container: cur };
            }
            break;
          }
          cur = cur.parentElement;
        }
      }
    } catch (_eTitle) {
      // Ignore selector/DOM lookup errors
    }
    return { iframe: null, container: null };
  }

  function findHostPanelIframe(hostDoc, panelId) {
    if (layoutFrame) return { iframe: layoutFrame, container: layoutFrame.parentElement };
    if (!hostDoc) return { iframe: null, container: null };
    let iframe = null;
    let container = null;
    try {
      if (panelId && typeof hostDoc.querySelector === 'function') {
        try {
          iframe = hostDoc.querySelector('iframe[data-eprjphys-panel-id="' + panelId + '"]');
        } catch (err) {
          recordHostDiagnostic('dom', 'findHostPanelIframe.tagSelector', err);
        }
      }
      if (!iframe && panelId && typeof hostDoc.getElementById === 'function') {
        const byId = hostDoc.getElementById(panelId) || hostDoc.getElementById(panelId + '_dialog_box');
        if (byId) {
          if (byId.tagName === 'IFRAME') {
            iframe = byId;
          } else {
            container = byId;
            iframe = typeof byId.querySelector === 'function' ? byId.querySelector('iframe') : null;
          }
        }
      }
      if (!iframe && typeof hostDoc.querySelectorAll === 'function') {
        const iframes = hostDoc.querySelectorAll('iframe');
        for (let i = 0; i < iframes.length; i += 1) {
          if (isOurPanelIframe(iframes[i], panelId)) {
            iframe = iframes[i];
            break;
          }
        }
      }
      if (!iframe && !container) {
        const byTitle = findDialogByTitleText(hostDoc);
        iframe = byTitle.iframe;
        container = byTitle.container;
      }
      if (iframe && !container && typeof iframe.closest === 'function') {
        container = iframe.closest(DIALOG_CONTAINER_SELECTOR) || iframe.parentElement;
      }
      if (iframe && !container && iframe.parentElement) {
        container = iframe.parentElement;
      }
    } catch (_eFind) {
      // Ignore host DOM lookup errors
    }
    return { iframe, container };
  }

  function getHostWindowAndDoc(panelId) {
    if (layoutFrame) return { hostWin: layoutFrame.ownerDocument.defaultView, hostDoc: layoutFrame.ownerDocument };
    if (typeof window !== 'undefined' && window.document) {
      return { hostWin: window, hostDoc: window.document };
    }
    return { hostWin: null, hostDoc: null };
  }

  function collectHeaderButtons(header) {
    if (!header || typeof header.querySelectorAll !== 'function') return [];
    let raw;
    try {
      raw = header.querySelectorAll(
        'button, [role="button"], [class*="btn"], [class*="min"], [class*="max"], [class*="close"]',
      );
    } catch (_e) {
      return [];
    }
    const list = [];
    for (let i = 0; i < raw.length; i += 1) {
      const el = raw[i];
      if (!el || el === header) continue;
      list.push(el);
    }
    // Keep outer clickable control elements, excluding nested icons/spans inside a button.
    const controls = list.filter((el) => {
      // Skip wrappers such as btn-group containing multiple independent controls.
      const children = list.filter((child) => child !== el && safeContains(el, child));
      return children.every((child) => safeContains(children[0], child));
    });
    return controls.filter((el) => !controls.some((other) => other !== el && safeContains(other, el)));
  }

  function getButtonSignature(btn) {
    if (!btn) return '';
    return [
      typeof btn.className === 'string' ? btn.className : '',
      (typeof btn.getAttribute === 'function' &&
        (btn.getAttribute('title') ||
          btn.getAttribute('aria-label') ||
          btn.getAttribute('data-action') ||
          btn.getAttribute('data-type') ||
          btn.getAttribute('data-test'))) ||
        '',
      btn.title || '',
      String(btn.textContent || '').trim(),
    ].join(' ');
  }

  function findHeaderInsideDialog(dialog, iframe) {
    if (!dialog) return null;
    if (typeof dialog.querySelectorAll === 'function') {
      try {
        const candidates = dialog.querySelectorAll(HEADER_SELECTOR);
        for (let i = 0; i < candidates.length; i += 1) {
          const c = candidates[i];
          if (c && c !== dialog && c !== iframe && !safeContains(c, iframe)) {
            return c;
          }
        }
      } catch (_eHdr) {
        // Ignore
      }
    }
    if (dialog.children) {
      const kids = Array.from(dialog.children);
      for (let i = 0; i < kids.length; i += 1) {
        const k = kids[i];
        if (!k || k === iframe || safeContains(k, iframe)) continue;
        const txt = String(k.textContent || '').trim();
        if (txt.indexOf('EprjPhys') >= 0 || collectHeaderButtons(k).length > 0) {
          return k;
        }
      }
      for (let i = 0; i < kids.length; i += 1) {
        const k = kids[i];
        if (!k || k === iframe || safeContains(k, iframe)) continue;
        return k;
      }
    }
    return null;
  }

  function isFullViewportBackdrop(el, viewportWidth, viewportHeight) {
    const r = safeRect(el);
    if (!r) return false;
    return r.width >= viewportWidth - 2 && r.height >= viewportHeight - 2;
  }

  function resolveHostDialogParts(hostWin, hostDoc, panelId) {
    const { iframe, container } = findHostPanelIframe(hostDoc, panelId);
    const { viewportWidth, viewportHeight } = getViewportSize(hostWin, hostDoc);
    // EDA 4.1.126: the SDK's id identifies the host, not the iframe. The fold
    // handler hides the body, then changes inner width and outer left synchronously.
    const box = hostDoc.getElementById?.(panelId + '_dialog_box') ||
      iframe?.closest?.('[id$="' + panelId + '_dialog_box"]');
    if (box && box.querySelector && safeContains(box, iframe)) {
      const body = iframe?.parentElement;
      const header = body?.previousElementSibling || body?.parentElement?.children?.[0];
      const collapseBtn = header && header.querySelector('[data-test="fold-up"], [data-test="fold-down"]');
      if (body && collapseBtn && safeContains(body, iframe)) {
        const controlsEl = collapseBtn.parentElement === header ? null : collapseBtn.parentElement;
        const titleEl = Array.from(header.children).find(child => child.matches('.dialog-title') || child.querySelector('.dialog-title'));
        const buttons = Array.from((controlsEl || header).children).filter(child => child !== titleEl);
        const closeBtn = header.querySelector('[data-test="close"], [data-test="close-dialog"], [aria-label="关闭"], [aria-label="Close"], [title="关闭"], [title="Close"]') ||
          buttons.find((b) => /close|关闭/i.test(getButtonSignature(b))) || null;
        if (closeBtn && !buttons.some(button => safeContains(button, closeBtn))) {
          buttons.push(closeBtn);
        }
        const maxBtn = header.querySelector('[data-test="maximize"], [aria-label="最大化"], [aria-label="Maximize"], [title="最大化"], [title="Maximize"]') ||
          buttons.find((b) => b !== collapseBtn && b !== closeBtn && /max|最大化/i.test(getButtonSignature(b))) || null;
        return {
          iframe, dialog: box, nativeDialog: body.parentElement, body, header, controlsEl, collapseBtn,
          maxBtn, closeBtn, titleEl, buttons,
          extraElements: [],
        };
      }
    }
    let dialog = container;
    if (dialog && dialog.tagName === 'IFRAME') {
      dialog =
        (typeof dialog.closest === 'function' && dialog.closest(DIALOG_CONTAINER_SELECTOR)) ||
        dialog.parentElement ||
        null;
    }

    // Walk ancestors of iframe/container to find the real floating dialog root that
    // contains the header/titlebar AND owns the dialog width/position (not an inner body
    // wrapper and not a full-viewport modal backdrop).
    const startNode = (iframe && iframe.parentElement) || dialog;
    if (startNode && startNode.tagName !== 'BODY' && startNode.tagName !== 'HTML') {
      let bestWithHeader = null;
      let bestPositioned = null;
      let cur = startNode;
      for (let depth = 0; cur && depth < 10; depth += 1) {
        if (cur.tagName === 'BODY' || cur.tagName === 'HTML') break;
        const hdr = findHeaderInsideDialog(cur, iframe);
        if (hdr) {
          const isBackdrop =
            bestWithHeader !== null && isFullViewportBackdrop(cur, viewportWidth, viewportHeight);
          if (isBackdrop) break;
          if (!bestWithHeader) bestWithHeader = cur;
          let isPositioned = false;
          try {
            const cs =
              hostWin && typeof hostWin.getComputedStyle === 'function'
                ? hostWin.getComputedStyle(cur)
                : null;
            if (cs && (cs.position === 'fixed' || cs.position === 'absolute')) {
              isPositioned = true;
            }
          } catch (err) {
            recordHostDiagnostic('dom', 'resolveHostDialogParts.computedStyle', err);
          }
          const hasExplicitWidth = Boolean(cur.style && cur.style.width);
          if (isPositioned || hasExplicitWidth) {
            bestPositioned = cur;
            // Once we hit a fixed/absolute container with the header, stop walking up.
            if (isPositioned) break;
          }
        }
        cur = cur.parentElement;
      }
      if (bestPositioned) {
        dialog = bestPositioned;
      } else if (bestWithHeader) {
        dialog = bestWithHeader;
      }
    }

    const header = findHeaderInsideDialog(dialog, iframe);
    let allButtons = collectHeaderButtons(header);
    // Some hosts render anonymous icon divs with no role or button class.
    if (header && header.children && allButtons.length < 3) {
      const siblings = Array.from(header.children).filter((el) => !/EprjPhys/.test(el.textContent));
      const items = siblings.length === 1 ? Array.from(siblings[0].children || []) : siblings;
      if (items.length === 3) allButtons = items;
    }

    // Keep only minimize/collapse, maximize, and close buttons visible in collapsed bar.
    let allowedButtons = allButtons;
    const extraElements = [];
    if (allButtons.length > 3) {
      const kept = [];
      for (let i = 0; i < allButtons.length; i += 1) {
        const b = allButtons[i];
        const sig = getButtonSignature(b);
        if (/min|collapse|fold|restore|expand|max|close|收起|展开|最小化|最大化|关闭/i.test(sig)) {
          kept.push(b);
        }
      }
      allowedButtons = kept.length === 3 ? kept : allButtons.slice(-3);
      for (let i = 0; i < allButtons.length; i += 1) {
        if (allowedButtons.indexOf(allButtons[i]) < 0) {
          extraElements.push(allButtons[i]);
        }
      }
    }

    let controlsEl = null;
    let titleEl = null;
    if (header && header.children) {
      const hKids = Array.from(header.children);
      for (let i = 0; i < hKids.length; i += 1) {
        const k = hKids[i];
        if (!k) continue;
        const containsButtons = allowedButtons.filter((b) => safeContains(k, b));
        if (
          !controlsEl &&
          containsButtons.length >= 1 &&
          !(containsButtons.length === 1 && containsButtons[0] === k)
        ) {
          const txt = String(k.textContent || '').trim();
          if (txt.indexOf('EprjPhys') < 0) {
            controlsEl = k;
            continue;
          }
        }
      }
      for (let i = 0; i < hKids.length; i += 1) {
        const k = hKids[i];
        if (!k || k === controlsEl || allowedButtons.indexOf(k) >= 0) continue;
        const txt = String(k.textContent || '').trim();
        if (txt) {
          titleEl = k;
          if (txt.indexOf('EprjPhys') >= 0) break;
        }
      }
      // Hide any extra header children (e.g., logos, status badges, subtitles, extra toolbars)
      // so the collapsed bar displays ONLY the name + minimize/maximize/close.
      for (let i = 0; i < hKids.length; i += 1) {
        const k = hKids[i];
        if (!k || k === titleEl || k === controlsEl || allowedButtons.indexOf(k) >= 0) continue;
        if (extraElements.indexOf(k) < 0) {
          extraElements.push(k);
        }
      }
    }

    let collapseBtn = null;
    let maxBtn = null;
    let closeBtn = null;
    if (allowedButtons.length > 0) {
      for (let i = 0; i < allowedButtons.length; i += 1) {
        const b = allowedButtons[i];
        const sig = getButtonSignature(b);
        if (!collapseBtn && /min|collapse|fold|restore|expand|收起|展开|最小化/i.test(sig)) {
          collapseBtn = b;
        } else if (!closeBtn && /close|关闭|×|✕/i.test(sig)) {
          closeBtn = b;
        } else if (!maxBtn && /max|最大化/i.test(sig)) {
          maxBtn = b;
        }
      }
      if (!collapseBtn) {
        collapseBtn = allowedButtons[0];
      }
    }

    return {
      iframe,
      dialog,
      body: iframe ? iframe.parentElement : null,
      header,
      titleEl,
      controlsEl,
      buttons: allowedButtons,
      extraElements,
      collapseBtn,
      maxBtn,
      closeBtn,
    };
  }

  function measureTitleIntrinsicWidth(hostDoc, titleEl) {
    if (!titleEl) return 0;
    try {
      if (hostDoc && typeof hostDoc.createRange === 'function' && titleEl.firstChild) {
        const range = hostDoc.createRange();
        range.selectNodeContents(titleEl);
        const rr = safeRect(range);
        if (rr && rr.width > 0) return rr.width;
      }
    } catch (_eRange) {
      // Fall back to element rect below
    }
    const r = safeRect(titleEl);
    if (r && r.width > 0 && r.width < 260) return r.width;
    return 0;
  }

  function measureControlsWidth(controlsEl, buttons) {
    const group = safeRect(controlsEl);
    const measured = group && group.width > 0 && group.width < 240 ? group.width : 0;
    if (Array.isArray(buttons) && buttons.length > 0) {
      let sum = 0;
      let count = 0;
      for (let i = 0; i < buttons.length; i += 1) {
        const r = safeRect(buttons[i]);
        if (r && r.width > 0) {
          sum += r.width;
          count += 1;
        }
      }
      if (count > 0) {
        // EDA can pack icons flush. The compact header adds a 2px flex gap.
        return Math.max(measured, sum + Math.max(0, count - 1) * (controlsEl ? 2 : 4));
      }
    }
    return measured;
  }

