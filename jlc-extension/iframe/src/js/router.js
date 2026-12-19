  // ===== EDS Shell: router.js — 5 workspaces, keyboard 1-5, deep links, rail badges =====
  const WS_ORDER = ['physics', 'review', 'signoff', 'versions', 'analytics'];
  const WS_PANEL_IDS = {
    physics: 'wsPanelPhysics',
    review: 'wsPanelReview',
    signoff: 'wsPanelSignoff',
    versions: 'wsPanelVersions',
    analytics: 'wsPanelAnalytics',
  };
  const WS_BADGE_IDS = {
    physics: 'railBadgePhysics',
    review: 'railBadgeReview',
    signoff: 'railBadgeSignoff',
    versions: 'railBadgeVersions',
    analytics: 'railBadgeAnalytics',
  };

  const Router = (() => {
    const registry = new Map();
    const mounted = new Set();
    let activeWs = 'physics';
    let lastOpts = {};

    function getPanelEl(ws) {
      const id = WS_PANEL_IDS[ws];
      return id ? $(id) : null;
    }

    function updateRailUi() {
      const rail = $('edsRail');
      if (!rail) return;
      rail.querySelectorAll('.eds-rail-item[data-ws]').forEach((btn) => {
        const ws = btn.getAttribute('data-ws');
        const isAct = ws === activeWs;
        btn.classList.toggle('active', isAct);
        btn.setAttribute('aria-selected', isAct ? 'true' : 'false');
      });
      for (const ws of WS_ORDER) {
        const panel = getPanelEl(ws);
        if (panel) panel.classList.toggle('active', ws === activeWs);
      }
    }

    function updateBadges() {
      const ctx = AppStore.get();
      for (const ws of WS_ORDER) {
        const badgeEl = $(WS_BADGE_IDS[ws]);
        if (!badgeEl) continue;
        const mod = registry.get(ws);
        let badge = null;
        if (mod && typeof mod.getBadge === 'function') {
          try {
            badge = mod.getBadge(ctx);
          } catch (err) {
            console.error('[EprjPhys badge]', ws, err);
          }
        }
        if (badge && badge.text != null && String(badge.text) !== '') {
          const lvl = badge.level || 'info';
          badgeEl.textContent = String(badge.text);
          badgeEl.className = 'eds-rail-badge show ' + lvl;
        } else {
          badgeEl.textContent = '';
          badgeEl.className = 'eds-rail-badge';
        }
      }
    }

    function updateToolbar() {
      const mod = registry.get(activeWs);
      const ctx = AppStore.get();
      const titleEl = $('edsWsTitle');
      const subEl = $('edsWsSubtitle');
      const secSlot = $('edsWsSecondary');
      const primSlot = $('edsWsPrimarySlot');
      if (titleEl) titleEl.textContent = (mod && mod.title) || activeWs;
      if (subEl) {
        let subText = '';
        if (mod && typeof mod.getSubtitle === 'function') {
          try { subText = mod.getSubtitle(ctx) || ''; } catch (_e) { subText = ''; }
        } else if (mod && mod.subtitle) {
          subText = mod.subtitle;
        }
        subEl.textContent = subText;
      }
      if (secSlot) {
        secSlot.innerHTML = '';
        if (mod && typeof mod.renderSecondaryActions === 'function') {
          try { mod.renderSecondaryActions(secSlot, ctx); } catch (err) { console.error('[EprjPhys secActions]', err); }
        }
      }
      if (primSlot) {
        let cfg = null;
        if (mod && typeof mod.getPrimaryAction === 'function') {
          try { cfg = mod.getPrimaryAction(ctx); } catch (err) { console.error('[EprjPhys primaryAction]', err); }
        }
        if (cfg && typeof cfg.onClick === 'function') {
          const origOnClick = cfg.onClick;
          const wsAtMount = activeWs;
          const actionId = cfg.id || 'edsPrimaryActionBtn';
          cfg = Object.assign({}, cfg, {
            onClick: (ev) => {
              if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.track === 'function') {
                EpTelemetry.track('ui.primary_action', { ws: wsAtMount, action_id: actionId });
              }
              return origOnClick(ev);
            },
          });
        }
        EDS.mountPrimaryAction(primSlot, cfg);
      }
    }

    function renderInspector() {
      const body = $('edsInspectorBody');
      const titleEl = $('edsInspectorTitle');
      if (!body) return;
      const ctx = AppStore.get();
      const sel = AppStore.selection && (!AppStore.selection.ws || AppStore.selection.ws === activeWs)
        ? AppStore.selection
        : null;
      const mod = registry.get(activeWs);
      if (titleEl) {
        titleEl.textContent = sel && sel.label ? '检查器 · ' + sel.label : '检查器';
      }
      if (mod && typeof mod.renderInspector === 'function') {
        try {
          const out = mod.renderInspector(sel, ctx);
          if (out instanceof Node) {
            body.innerHTML = '';
            body.appendChild(out);
            return;
          }
          if (typeof out === 'string' && out.trim()) {
            body.innerHTML = out;
            if (typeof mod.bindInspector === 'function') {
              mod.bindInspector(body, sel, ctx);
            }
            return;
          }
        } catch (err) {
          console.error('[EprjPhys inspector]', activeWs, err);
        }
      }
      body.innerHTML = EDS.EmptyState({
        title: '未选中对象',
        description: '在画布或列表中选择一个对象以查看详细数值、凭据、归因与操作。',
      });
    }

    function renderActive(opts) {
      const mod = registry.get(activeWs);
      const panel = getPanelEl(activeWs);
      const ctx = AppStore.get();
      if (mod && panel) {
        if (!mounted.has(activeWs)) {
          mounted.add(activeWs);
          if (typeof mod.mount === 'function') {
            try { mod.mount(panel, ctx, opts || {}); } catch (err) { console.error('[EprjPhys mount]', activeWs, err); }
          }
        }
        if (typeof mod.render === 'function') {
          try {
            mod.render(panel, ctx, opts || {});
            if (typeof WorkspaceLayout !== 'undefined') WorkspaceLayout.mount(activeWs, panel);
          } catch (err) { console.error('[EprjPhys render]', activeWs, err); }
        }
      }
      updateToolbar();
      updateBadges();
      renderInspector();
    }

    function navigate(ws, opts) {
      if (!WS_PANEL_IDS[ws]) return false;
      const prev = activeWs;
      const prevMod = registry.get(prev);
      if (prev !== ws && typeof hideBanner === 'function') hideBanner();
      if (prev !== ws && prevMod && typeof prevMod.unmount === 'function') {
        const prevPanel = getPanelEl(prev);
        try { prevMod.unmount(prevPanel); } catch (_e) { /* ignore */ }
      }
      activeWs = ws;
      lastOpts = opts && typeof opts === 'object' ? opts : {};
      updateRailUi();
      if (lastOpts.select) {
        if (typeof lastOpts.select === 'object') {
          AppStore.selection = Object.assign({ ws }, lastOpts.select);
        } else {
          AppStore.selection = { ws, id: String(lastOpts.select), label: String(lastOpts.select) };
        }
      }
      renderActive(lastOpts);
      if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.flushIfStale === 'function') {
        EpConfigBus.flushIfStale(activeWs, { trigger: 'navigate' });
      }
      Bus.emit('navigate', { ws: activeWs, prev, opts: lastOpts });
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.trackWorkspaceSwitch === 'function') {
        const trigger = (lastOpts && typeof lastOpts.trigger === 'string' && lastOpts.trigger)
          ? lastOpts.trigger
          : (prev === activeWs ? 'refresh' : 'navigate');
        EpTelemetry.trackWorkspaceSwitch(prev, activeWs, trigger);
      }
      if (activeWs === 'physics') scheduleHeatmapRender();
      return true;
    }

    return {
      order: WS_ORDER.slice(),
      register(ws, def) {
        if (!WS_PANEL_IDS[ws]) throw new Error('Unknown workspace: ' + ws);
        registry.set(ws, def);
        mounted.delete(ws);
      },
      navigate,
      current() {
        return activeWs;
      },
      refreshActive() {
        renderActive(lastOpts);
      },
      updateToolbar,
      updateBadges,
      renderInspector,
    };
  })();
