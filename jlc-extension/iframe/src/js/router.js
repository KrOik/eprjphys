  // ===== EDS Shell: router.js — unified routing for 5 workspaces & full-width views =====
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
  const VIEW_ALIASES = {
    about: 'mechanical_export',
  };

  const Router = (() => {
    const registry = new Map();
    const fullWidthRegistry = new Map();
    const mounted = new Set();
    let activeView = 'physics';
    let lastWs = 'physics';
    let lastOpts = {};

    function resolveViewId(id) {
      const key = String(id || '').trim();
      return VIEW_ALIASES[key] || key;
    }

    function isStandardWs(id) {
      return Boolean(WS_PANEL_IDS[id]);
    }

    function isFullWidthView(id) {
      return fullWidthRegistry.has(resolveViewId(id));
    }

    function getPanelEl(ws) {
      const id = WS_PANEL_IDS[ws];
      return id ? $(id) : null;
    }

    function clearStandaloneBodyClasses() {
      const body = document.querySelector('.eds-body');
      if (!body) return;
      for (const def of fullWidthRegistry.values()) {
        if (def && def.bodyClass) body.classList.remove(def.bodyClass);
      }
    }

    function updateRailUi() {
      const fullWidthActive = isFullWidthView(activeView);
      const rail = $('edsRail');
      if (rail) {
        rail.querySelectorAll('.eds-rail-item[data-ws]').forEach((btn) => {
          const ws = btn.getAttribute('data-ws');
          const isAct = !fullWidthActive && ws === activeView;
          btn.classList.toggle('active', isAct);
          if (isAct) btn.setAttribute('aria-current', 'page');
          else btn.removeAttribute('aria-current');
        });
        rail.querySelectorAll('.eds-rail-item[data-rail-view]').forEach((btn) => {
          const viewId = resolveViewId(btn.getAttribute('data-rail-view'));
          const isAct = fullWidthActive && viewId === activeView;
          btn.classList.toggle('active', isAct);
          btn.setAttribute('aria-pressed', isAct ? 'true' : 'false');
          if (isAct) btn.setAttribute('aria-current', 'page');
          else btn.removeAttribute('aria-current');
        });
      }
      const toolsBtn = $('btnRailTools');
      if (toolsBtn) {
        toolsBtn.classList.toggle('active', fullWidthActive);
      }
      const popover = $('edsToolsPopover');
      if (popover) {
        popover.querySelectorAll('[data-tool-view]').forEach((item) => {
          const viewId = resolveViewId(item.getAttribute('data-tool-view'));
          const isAct = fullWidthActive && viewId === activeView;
          item.classList.toggle('active', isAct);
          if (isAct) item.setAttribute('aria-current', 'true');
          else item.removeAttribute('aria-current');
        });
      }
      for (const ws of WS_ORDER) {
        const panel = getPanelEl(ws);
        if (panel) panel.classList.toggle('active', !fullWidthActive && ws === activeView);
      }
    }

    const SYMBOLIC_BADGE_LABELS = {
      '✓': '通过',
      '✕': '失败',
      '!': '告警',
      '⚑': '已豁免',
      '…': '检查中',
      '●': '未提交变更',
    };

    function isSymbolicBadgeText(text) {
      if (Object.prototype.hasOwnProperty.call(SYMBOLIC_BADGE_LABELS, text)) return true;
      return !/[\p{L}\p{N}]/u.test(text);
    }

    function syncRailBadgeLabel(badgeEl, badge) {
      if (!badgeEl) return;
      const btn = typeof badgeEl.closest === 'function' ? badgeEl.closest('.eds-rail-item') : null;
      const visibleLabel = btn
        ? String((btn.querySelector('.eds-rail-label') && btn.querySelector('.eds-rail-label').textContent) || '').trim()
        : '';
      const baseLabel = btn
        ? String(btn.getAttribute('data-base-label') || visibleLabel || btn.getAttribute('aria-label') || '').trim()
        : '';

      if (badge && badge.text != null && String(badge.text).trim() !== '') {
        const text = String(badge.text).trim();
        const lvl = badge.level || 'info';
        const symbolic = Boolean(badge.symbolic) || isSymbolicBadgeText(text);
        badgeEl.textContent = text;
        badgeEl.className = 'eds-rail-badge show ' + lvl;
        if (symbolic) {
          badgeEl.setAttribute('aria-hidden', 'true');
          if (btn && baseLabel) {
            const statusWord = String(
              badge.ariaLabel
              || SYMBOLIC_BADGE_LABELS[text]
              || (lvl === 'pass' ? '通过' : lvl === 'fail' ? '失败' : lvl === 'warn' ? '告警' : '状态更新')
            ).trim();
            btn.setAttribute('aria-label', statusWord ? (baseLabel + '（' + statusWord + '）') : baseLabel);
          }
        } else {
          badgeEl.removeAttribute('aria-hidden');
          if (btn && baseLabel) {
            // Preserve the exact visible label + badge text sequence for WCAG 2.2 SC 2.5.3 (G208/G211).
            const nextLabel = (visibleLabel && !baseLabel.endsWith(visibleLabel))
              ? (visibleLabel + ' ' + text + '（' + baseLabel + '）')
              : (baseLabel + ' ' + text);
            btn.setAttribute('aria-label', nextLabel);
          }
        }
      } else {
        badgeEl.textContent = '';
        badgeEl.className = 'eds-rail-badge';
        badgeEl.removeAttribute('aria-hidden');
        if (btn && baseLabel) {
          btn.setAttribute('aria-label', baseLabel);
        }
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
        syncRailBadgeLabel(badgeEl, badge);
      }
    }

    function updateToolbar() {
      if (isFullWidthView(activeView)) return;
      const mod = registry.get(activeView);
      const ctx = AppStore.get();
      const titleEl = $('edsWsTitle');
      const subEl = $('edsWsSubtitle');
      const secSlot = $('edsWsSecondary');
      const primSlot = $('edsWsPrimarySlot');
      if (titleEl) titleEl.textContent = (mod && mod.title) || activeView;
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
          const wsAtMount = activeView;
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
      if (isFullWidthView(activeView)) return;
      const body = $('edsInspectorBody');
      const titleEl = $('edsInspectorTitle');
      if (!body) return;
      const ctx = AppStore.get();
      const sel = AppStore.selection && (!AppStore.selection.ws || AppStore.selection.ws === activeView)
        ? AppStore.selection
        : null;
      const mod = registry.get(activeView);
      if (titleEl) {
        titleEl.textContent = sel && sel.label ? '检查器 · ' + sel.label : '检查器';
      }
      if (mod && typeof mod.renderInspector === 'function') {
        try {
          const out = mod.renderInspector(sel, ctx);
          if (out && typeof out === 'object' && out.__edsKeepInspector === true) {
            return;
          }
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
          console.error('[EprjPhys inspector]', activeView, err);
        }
      }
      if (titleEl) titleEl.textContent = '检查器';
      const hints = {
        versions: !ctx.project.connected ? '连接工程后可查看提交详情。'
          : state.vcs.commits?.length ? '选择一条提交记录，查看变更与签核结果。' : '保存首个版本后可查看提交详情。',
        analytics: !ctx.project.connected ? '连接工程后可查看历史趋势。'
          : state.vcs.ledger?.length ? '选择趋势图或对比表中的指标，查看预检明细。' : '运行预检后可查看指标明细。',
        signoff: state.vcs.ciReport ? '选择检查阶段或问题，查看检查依据。' : '运行预检后可查看检查依据。',
        physics: state.boardToken ? '选择电源网络并运行分析，查看物理量。' : '读取 PCB 后可查看电源网络的分析结果。',
        review: state.vcs.diffData ? '选择变更项，查看对比详情。' : '选择对比范围并运行审查后，可查看变更详情。',
      };
      body.innerHTML = hints[activeView] ? EDS.EmptyState({
        title: mod?.title || '检查器',
        description: hints[activeView],
      }) : '';
    }

    function renderActive(opts) {
      if (isFullWidthView(activeView)) {
        const fw = fullWidthRegistry.get(activeView);
        if (fw && typeof fw.refresh === 'function') {
          try { fw.refresh(opts || {}); } catch (err) { console.error('[EprjPhys fullWidth refresh]', activeView, err); }
        }
        updateBadges();
        return;
      }
      const mod = registry.get(activeView);
      const panel = getPanelEl(activeView);
      const ctx = AppStore.get();
      if (mod && panel) {
        if (!mounted.has(activeView)) {
          mounted.add(activeView);
          if (typeof mod.mount === 'function') {
            try { mod.mount(panel, ctx, opts || {}); } catch (err) { console.error('[EprjPhys mount]', activeView, err); }
          }
        }
        if (typeof mod.render === 'function') {
          try {
            mod.render(panel, ctx, opts || {});
            if (typeof WorkspaceLayout !== 'undefined') WorkspaceLayout.mount(activeView, panel);
          } catch (err) { console.error('[EprjPhys render]', activeView, err); }
        }
      }
      updateToolbar();
      updateBadges();
      renderInspector();
    }

    function navigate(ws, opts) {
      const target = resolveViewId(ws);
      const targetIsStandard = isStandardWs(target);
      const targetIsFull = isFullWidthView(target);
      if (!targetIsStandard && !targetIsFull) return false;

      const prev = activeView;
      const nextOpts = opts && typeof opts === 'object' ? opts : {};

      if (prev !== target) {
        if (typeof hideBanner === 'function') hideBanner();
        if (isFullWidthView(prev)) {
          const prevFw = fullWidthRegistry.get(prev);
          if (prevFw && typeof prevFw.deactivate === 'function') {
            try { prevFw.deactivate(); } catch (err) { console.error('[EprjPhys deactivate]', prev, err); }
          }
        } else {
          const prevMod = registry.get(prev);
          if (prevMod && typeof prevMod.unmount === 'function') {
            const prevPanel = getPanelEl(prev);
            try { prevMod.unmount(prevPanel); } catch (_e) { /* ignore */ }
          }
        }
      }

      clearStandaloneBodyClasses();
      activeView = target;
      if (targetIsStandard) lastWs = target;
      lastOpts = nextOpts;

      if (targetIsFull) {
        const fw = fullWidthRegistry.get(target);
        const body = document.querySelector('.eds-body');
        if (body && fw && fw.bodyClass) body.classList.add(fw.bodyClass);
        updateRailUi();
        if (fw && typeof fw.activate === 'function') {
          try { fw.activate(lastOpts, { alreadyOpen: prev === target }); } catch (err) { console.error('[EprjPhys activate]', target, err); }
        }
        updateBadges();
      } else {
        updateRailUi();
        if (lastOpts.select) {
          if (typeof lastOpts.select === 'object') {
            AppStore.selection = Object.assign({ ws: target }, lastOpts.select);
          } else {
            AppStore.selection = { ws: target, id: String(lastOpts.select), label: String(lastOpts.select) };
          }
        }
        renderActive(lastOpts);
        if (typeof EpConfigBus !== 'undefined' && EpConfigBus && typeof EpConfigBus.flushIfStale === 'function') {
          EpConfigBus.flushIfStale(activeView, { trigger: 'navigate' });
        }
        if (activeView === 'physics') scheduleHeatmapRender();
      }

      Bus.emit('navigate', { ws: activeView, prev, opts: lastOpts, isFullWidth: targetIsFull });
      if (typeof EpTelemetry !== 'undefined' && EpTelemetry && typeof EpTelemetry.trackWorkspaceSwitch === 'function') {
        const trigger = (lastOpts && typeof lastOpts.trigger === 'string' && lastOpts.trigger)
          ? lastOpts.trigger
          : (prev === activeView ? 'refresh' : 'navigate');
        EpTelemetry.trackWorkspaceSwitch(prev, activeView, trigger);
      }
      return true;
    }

    return {
      order: WS_ORDER.slice(),
      register(ws, def) {
        if (!WS_PANEL_IDS[ws]) throw new Error('Unknown workspace: ' + ws);
        registry.set(ws, def);
        mounted.delete(ws);
      },
      registerFullWidth(id, def) {
        const key = resolveViewId(id);
        if (!key || WS_PANEL_IDS[key]) throw new Error('Invalid full-width view: ' + id);
        fullWidthRegistry.set(key, def || {});
      },
      navigate,
      current() {
        return activeView;
      },
      lastWorkspace() {
        return lastWs;
      },
      isFullWidth(id) {
        return isFullWidthView(id === undefined ? activeView : id);
      },
      refreshActive() {
        renderActive(lastOpts);
      },
      updateToolbar,
      updateBadges,
      syncRailBadgeLabel,
      renderInspector,
    };
  })();
