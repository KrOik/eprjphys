  // ===== EDS MenuButton: shared WAI-ARIA menu button keyboard, focus, and dismissal helper =====
  EDS.MenuButton = (() => {
    const menus = new WeakMap();
    const boundTriggers = new WeakMap();
    const openMenus = new Set();
    const itemSelector = '[role="menuitem"], [role="menuitemcheckbox"], [role="menuitemradio"]';
    let globalsBound = false;

    function isDisabledItem(el) {
      if (!(el instanceof HTMLElement)) return true;
      if (el instanceof HTMLButtonElement && el.disabled) return true;
      if (el.hasAttribute('disabled') || el.getAttribute('aria-disabled') === 'true') return true;
      if (el.hidden || el.closest('[hidden], [inert]')) return true;
      const style = typeof getComputedStyle === 'function' ? getComputedStyle(el) : null;
      if (style && (style.display === 'none' || style.visibility === 'hidden')) return true;
      return false;
    }

    function getAllItems(menu) {
      return menu ? [...menu.querySelectorAll(itemSelector)].filter((el) => el instanceof HTMLElement) : [];
    }

    function getEnabledItems(menu) {
      return getAllItems(menu).filter((el) => !isDisabledItem(el));
    }

    function normalizeItems(menu) {
      for (const item of getAllItems(menu)) {
        item.setAttribute('tabindex', '-1');
      }
    }

    function isMenuVisible(menu, entry) {
      if (!menu || !menu.isConnected) return false;
      const mode = entry ? entry.visibility : (menu.hasAttribute('hidden') ? 'hidden' : 'class');
      if (mode === 'hidden') return !menu.hidden;
      if (mode === 'both') return !menu.hidden && menu.classList.contains('open');
      return menu.classList.contains('open');
    }

    function setMenuVisible(menu, entry, visible) {
      const mode = entry ? entry.visibility : 'hidden';
      if (mode === 'hidden') {
        menu.hidden = !visible;
      } else if (mode === 'both') {
        menu.hidden = !visible;
        menu.classList.toggle('open', visible);
      } else {
        menu.classList.toggle('open', visible);
      }
    }

    function syncTriggerAttrs(menu, trigger, expanded) {
      if (!(trigger instanceof HTMLElement)) return;
      trigger.setAttribute('aria-haspopup', 'menu');
      if (menu && menu.id) trigger.setAttribute('aria-controls', menu.id);
      trigger.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    }

    function focusItem(menu, which) {
      const items = getEnabledItems(menu);
      if (items.length === 0) {
        menu.focus({ preventScroll: true });
        return null;
      }
      const target = which === 'last' ? items[items.length - 1] : items[0];
      target.focus({ preventScroll: true });
      return target;
    }

    function closeAll(opts) {
      for (const menu of [...openMenus]) {
        close(menu, opts);
      }
    }

    function bindGlobals() {
      if (globalsBound || typeof document === 'undefined' || !document.addEventListener) return;
      globalsBound = true;
      document.addEventListener('pointerdown', (ev) => {
        if (openMenus.size === 0) return;
        const target = ev.target;
        for (const menu of [...openMenus]) {
          const entry = menus.get(menu);
          if (!entry || !isMenuVisible(menu, entry)) {
            openMenus.delete(menu);
            continue;
          }
          if (target instanceof Node) {
            if (menu.contains(target)) continue;
            let onTrigger = false;
            for (const trig of entry.triggers) {
              if (trig.isConnected && trig.contains(target)) {
                onTrigger = true;
                break;
              }
            }
            if (onTrigger) continue;
          }
          close(menu, { restoreFocus: false });
        }
      }, true);

      document.addEventListener('keydown', (ev) => {
        if (ev.key !== 'Escape' || ev.defaultPrevented || ev.altKey || ev.ctrlKey || ev.metaKey) return;
        if (openMenus.size === 0) return;
        for (const menu of [...openMenus].reverse()) {
          const entry = menus.get(menu);
          if (!entry || !isMenuVisible(menu, entry)) {
            openMenus.delete(menu);
            continue;
          }
          ev.preventDefault();
          close(menu, { restoreFocus: true });
          return;
        }
      });

      if (typeof Bus !== 'undefined' && Bus && typeof Bus.on === 'function') {
        Bus.on('navigate', () => {
          closeAll({ restoreFocus: false });
        });
      }
    }

    function bindTrigger(menu, trigger) {
      if (!(menu instanceof HTMLElement) || !(trigger instanceof HTMLElement)) return;
      const entry = menus.get(menu);
      if (!entry) return;
      entry.triggers.add(trigger);
      const currentlyActive = isMenuVisible(menu, entry) && entry.activeTrigger === trigger;
      syncTriggerAttrs(menu, trigger, currentlyActive);

      const existing = boundTriggers.get(trigger);
      if (existing) {
        existing.menu = menu;
        return;
      }
      const stateRef = { menu };
      boundTriggers.set(trigger, stateRef);

      trigger.addEventListener('click', (ev) => {
        const targetMenu = stateRef.menu;
        const targetEntry = menus.get(targetMenu);
        if (!targetEntry) return;
        ev.stopPropagation();
        if (isMenuVisible(targetMenu, targetEntry) && targetEntry.activeTrigger === trigger) {
          close(targetMenu, { restoreFocus: false });
        } else {
          open(targetMenu, trigger, { focus: 'first' });
        }
      });

      trigger.addEventListener('keydown', (ev) => {
        if (ev.defaultPrevented || ev.altKey || ev.ctrlKey || ev.metaKey) return;
        const targetMenu = stateRef.menu;
        if (!menus.has(targetMenu)) return;
        if (ev.key === 'Enter' || ev.key === ' ' || ev.key === 'ArrowDown') {
          ev.preventDefault();
          open(targetMenu, trigger, { focus: 'first' });
        } else if (ev.key === 'ArrowUp') {
          ev.preventDefault();
          open(targetMenu, trigger, { focus: 'last' });
        }
      });
    }

    function configure(menu, opts) {
      if (!(menu instanceof HTMLElement)) return null;
      const o = opts && typeof opts === 'object' ? opts : {};
      const visibility = o.visibility || (menu.hasAttribute('hidden') ? 'hidden' : 'class');
      const closeOnSelect = o.closeOnSelect !== false;
      let entry = menus.get(menu);

      if (!menu.getAttribute('role')) menu.setAttribute('role', 'menu');
      if (!menu.hasAttribute('tabindex')) menu.setAttribute('tabindex', '-1');

      if (entry) {
        entry.visibility = visibility;
        entry.onOpen = typeof o.onOpen === 'function' ? o.onOpen : entry.onOpen;
        entry.onClose = typeof o.onClose === 'function' ? o.onClose : entry.onClose;
        entry.closeOnSelect = closeOnSelect;
      } else {
        entry = {
          menu,
          triggers: new Set(),
          activeTrigger: null,
          visibility,
          onOpen: typeof o.onOpen === 'function' ? o.onOpen : null,
          onClose: typeof o.onClose === 'function' ? o.onClose : null,
          closeOnSelect,
        };
        menus.set(menu, entry);
        bindGlobals();

        menu.addEventListener('keydown', (ev) => {
          if (!isMenuVisible(menu, entry)) return;
          if (ev.key === 'Escape' && !ev.altKey && !ev.ctrlKey && !ev.metaKey) {
            ev.preventDefault();
            ev.stopPropagation();
            close(menu, { restoreFocus: true });
            return;
          }
          if (ev.key === 'Tab' && !ev.altKey && !ev.ctrlKey && !ev.metaKey) {
            // Restore focus to the trigger without preventing default so browser Tab
            // traversal continues cleanly from the trigger to the next/previous control.
            const trig = entry.activeTrigger;
            close(menu, { restoreFocus: false });
            if (trig && trig.isConnected && !isDisabledItem(trig)) {
              trig.focus({ preventScroll: true });
            }
            return;
          }
          if (ev.altKey || ev.ctrlKey || ev.metaKey) return;

          const items = getEnabledItems(menu);
          const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
          const idx = active ? items.indexOf(active) : -1;

          if (ev.key === 'ArrowDown') {
            ev.preventDefault();
            if (items.length === 0) return;
            const next = idx >= 0 ? items[(idx + 1) % items.length] : items[0];
            next.focus({ preventScroll: true });
            return;
          }
          if (ev.key === 'ArrowUp') {
            ev.preventDefault();
            if (items.length === 0) return;
            const prev = idx >= 0 ? items[(idx - 1 + items.length) % items.length] : items[items.length - 1];
            prev.focus({ preventScroll: true });
            return;
          }
          if (ev.key === 'Home') {
            ev.preventDefault();
            if (items.length > 0) items[0].focus({ preventScroll: true });
            return;
          }
          if (ev.key === 'End') {
            ev.preventDefault();
            if (items.length > 0) items[items.length - 1].focus({ preventScroll: true });
            return;
          }
          if (ev.key === 'Enter' || ev.key === ' ') {
            const item = active && active.closest(itemSelector);
            if (item instanceof HTMLElement && menu.contains(item) && !isDisabledItem(item)) {
              ev.preventDefault();
              item.click();
            }
            return;
          }
          if (ev.key.length === 1 && ev.key !== ' ' && items.length > 0) {
            const ch = ev.key.toLowerCase();
            const start = idx >= 0 ? (idx + 1) % items.length : 0;
            for (let i = 0; i < items.length; i += 1) {
              const cand = items[(start + i) % items.length];
              const text = (cand.textContent || '').trim().toLowerCase();
              if (text.startsWith(ch)) {
                ev.preventDefault();
                cand.focus({ preventScroll: true });
                return;
              }
            }
          }
        });

        menu.addEventListener('click', (ev) => {
          if (!entry.closeOnSelect || !isMenuVisible(menu, entry)) return;
          const target = ev.target instanceof Element ? ev.target.closest(itemSelector) : null;
          if (!(target instanceof HTMLElement) || !menu.contains(target) || isDisabledItem(target)) return;
          const role = target.getAttribute('role');
          if (role === 'menuitemcheckbox' || role === 'menuitemradio') return;
          close(menu, { restoreFocus: false });
        });
      }

      if (o.trigger) bindTrigger(menu, o.trigger);
      if (o.triggers) {
        for (const trig of o.triggers) {
          bindTrigger(menu, trig);
        }
      }
      normalizeItems(menu);

      if (isMenuVisible(menu, entry)) {
        if (!entry.activeTrigger && o.trigger instanceof HTMLElement) {
          entry.activeTrigger = o.trigger;
          syncTriggerAttrs(menu, o.trigger, true);
        }
        openMenus.add(menu);
      }

      return entry;
    }

    function open(menu, trigger, opts) {
      if (!(menu instanceof HTMLElement)) return false;
      const entry = menus.get(menu);
      if (!entry) return false;
      const o = opts && typeof opts === 'object' ? opts : {};

      // Close any other open menus managed by MenuButton.
      for (const other of [...openMenus]) {
        if (other !== menu) close(other, { restoreFocus: false });
      }

      const prevTrigger = entry.activeTrigger;
      const nextTrigger = trigger instanceof HTMLElement
        ? trigger
        : (prevTrigger || [...entry.triggers][0] || null);

      if (prevTrigger && prevTrigger !== nextTrigger) {
        syncTriggerAttrs(menu, prevTrigger, false);
      }
      if (nextTrigger) {
        entry.triggers.add(nextTrigger);
        entry.activeTrigger = nextTrigger;
      }

      setMenuVisible(menu, entry, true);
      if (nextTrigger) syncTriggerAttrs(menu, nextTrigger, true);
      openMenus.add(menu);

      if (typeof entry.onOpen === 'function') {
        entry.onOpen(nextTrigger, menu);
      }

      normalizeItems(menu);
      if (o.focus !== false) {
        focusItem(menu, o.focus === 'last' ? 'last' : 'first');
      }
      return true;
    }

    function close(menu, opts) {
      if (!(menu instanceof HTMLElement)) return false;
      const entry = menus.get(menu);
      if (!entry) return false;
      const o = opts && typeof opts === 'object' ? opts : {};
      const wasOpen = isMenuVisible(menu, entry) || openMenus.has(menu);
      openMenus.delete(menu);

      const prevTrigger = entry.activeTrigger;
      setMenuVisible(menu, entry, false);
      for (const trig of entry.triggers) {
        if (trig.isConnected) syncTriggerAttrs(menu, trig, false);
      }
      entry.activeTrigger = null;

      if (wasOpen && typeof entry.onClose === 'function') {
        entry.onClose(prevTrigger, menu);
      }

      if (o.restoreFocus && prevTrigger && prevTrigger.isConnected && !isDisabledItem(prevTrigger)) {
        prevTrigger.focus({ preventScroll: true });
      }
      return wasOpen;
    }

    function isOpen(menu) {
      if (!(menu instanceof HTMLElement)) return false;
      const entry = menus.get(menu);
      return Boolean(entry && isMenuVisible(menu, entry));
    }

    function getActiveTrigger(menu) {
      const entry = menu ? menus.get(menu) : null;
      return entry ? entry.activeTrigger : null;
    }

    return { configure, bindTrigger, open, close, closeAll, isOpen, getActiveTrigger };
  })();
