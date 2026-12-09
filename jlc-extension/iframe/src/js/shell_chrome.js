  // ===== EDS Shell Chrome: ContextBar, Inspector Collapse/Auto-Collapse, Connect Project Drawer =====
  const INSPECTOR_COLLAPSE_BREAKPOINT = 960;
  let inspectorUserCollapsed = null; // null = auto by width; true/false = explicit user choice

  function syncInspectorCollapseState() {
    const aside = $('edsInspector');
    if (!aside) return;
    const narrow = window.innerWidth < INSPECTOR_COLLAPSE_BREAKPOINT;
    const shouldCollapse = inspectorUserCollapsed != null ? inspectorUserCollapsed : narrow;
    aside.classList.toggle('collapsed', shouldCollapse);
    scheduleHeatmapRender();
  }

  function setInspectorCollapsed(collapsed) {
    inspectorUserCollapsed = Boolean(collapsed);
    syncInspectorCollapseState();
  }

  function renderContextBar(ctx) {
    const c = ctx || AppStore.get();
    const projNameEl = $('ctxProjectName');
    const projBtn = $('ctxProjectBtn');
    if (projNameEl) {
      projNameEl.textContent = c.project.connected ? (c.project.name || '已连接工程') : '连接工程…';
    }
    if (projBtn) {
      projBtn.title = c.project.connected
        ? ('已连接工程：' + c.project.repoRoot + '（点击修改工程或引擎设置）')
        : '点击配置工程目录、板文件与本地求解引擎';
    }

    const boardEl = $('boardInfo');
    if (boardEl) {
      if (c.board.loaded && state.boardSummary) {
        const s = state.boardSummary;
        const layersCount = Array.isArray(s.layers)
          ? s.layers.length
          : ((s.counts && s.counts.copper_layers) || s.copper_layer_count || 0);
        const railCnt = Array.isArray(state.rails) ? state.rails.length : 0;
        const layerPart = layersCount ? (' · ' + layersCount + '层') : '';
        const railPart = railCnt ? (' · ' + railCnt + '轨') : '';
        boardEl.textContent = (c.board.displayName || 'PCB') + layerPart + railPart;
        boardEl.title = boardEl.textContent;
      } else if (c.board.displayName) {
        boardEl.textContent = c.board.displayName;
        boardEl.title = c.board.displayName;
      } else {
        boardEl.textContent = '未加载板卡';
        boardEl.title = '未加载板卡';
      }
    }

    const revEl = $('ctxRevisionChip');
    if (revEl) {
      const br = c.revision.branch;
      const sha = c.revision.sha ? c.revision.sha.slice(0, 7) : '';
      const dot = c.revision.dirty ? '<span class="eds-dirty-dot" title="工作区有未提交改动"></span>' : '';
      if (br || sha) {
        revEl.innerHTML = '<span class="mono">' + escapeHtml((br || 'HEAD') + (sha ? (' @' + sha) : '')) + '</span>' + dot;
      } else {
        revEl.innerHTML = '<span>工作区</span>' + dot;
      }
    }

    const baseEl = $('ctxBaselineChip');
    if (baseEl) {
      if (c.baseline.ref) {
        const refShort = c.baseline.ref.length > 14 ? c.baseline.ref.slice(0, 7) : c.baseline.ref;
        baseEl.innerHTML = '对比 ' + EDS.RoleBadge('A', refShort);
      } else {
        baseEl.textContent = '基线 未选';
      }
    }

    const condEl = $('ctxConditionsChip');
    if (condEl) {
      const condTxt = EDS.formatConditionsChip(c.conditions) || '默认工况';
      condEl.textContent = '工况 ' + condTxt;
    }

    const lockEl = $('ctxLockChip');
    if (lockEl) {
      if (c.lock.status === 'mine') {
        lockEl.className = 'eds-ctx-chip lock-mine';
        const rem = c.lock.remainingSec > 0 ? (' · 剩余 ' + EDS.formatDuration(c.lock.remainingSec)) : '';
        lockEl.textContent = EDS.formatOwnerShort(c.lock.owner) + ' 持有' + rem;
        lockEl.title = (c.lock.id ? ('锁编号: ' + c.lock.id + ' · ') : '') + (c.lock.reason || '当前已锁定');
      } else if (c.lock.status === 'conflict') {
        lockEl.className = 'eds-ctx-chip lock-conflict';
        const rem = c.lock.remainingSec > 0 ? (' · 剩余 ' + EDS.formatDuration(c.lock.remainingSec)) : '';
        lockEl.textContent = '锁冲突: ' + EDS.formatOwnerShort(c.lock.owner) + rem;
        lockEl.title = (c.lock.id ? ('锁编号: ' + c.lock.id + ' · ') : '') + '由其他协作者锁定';
      } else {
        lockEl.className = 'eds-ctx-chip';
        lockEl.textContent = '未加锁';
        lockEl.title = '当前板卡未加锁';
      }
    }

    const freshEl = $('ctxFreshnessChip');
    if (freshEl) {
      if (c.freshness.stale) {
        freshEl.className = 'eds-ctx-chip stale';
        freshEl.textContent = '⚠ 已过期';
        freshEl.title = c.freshness.stale;
      } else if (c.freshness.hasResult) {
        freshEl.className = 'eds-ctx-chip';
        freshEl.textContent = EDS.formatSourceChip(c.freshness.source, c.freshness.computedAt);
        freshEl.title = '当前分析结果来源与时间';
      } else {
        freshEl.className = 'eds-ctx-chip';
        freshEl.textContent = '尚无结果';
        freshEl.title = '尚未运行电热分析';
      }
    }
  }

  function openConnectDrawer() {
    const bd = $('edsConnectBackdrop');
    if (!bd) return;
    if ($('cfgRepoRoot')) $('cfgRepoRoot').value = state.vcs.repoRoot || '';
    if ($('cfgBoardPath')) $('cfgBoardPath').value = state.vcs.boardPath || state.filename || '';
    if ($('cfgOwner')) $('cfgOwner').value = state.vcs.owner || 'human:engineer';
    if ($('cfgThemeMode')) $('cfgThemeMode').value = currentThemeMode || 'auto';
    if ($('cfgTechSummary')) {
      $('cfgTechSummary').textContent = '引擎地址：' + (($('bridgeUrl') && $('bridgeUrl').value) || DEFAULT_BRIDGE_URL);
    }
    bd.classList.add('open');
    if ($('cfgRepoRoot')) $('cfgRepoRoot').focus();
  }

  function closeConnectDrawer() {
    const bd = $('edsConnectBackdrop');
    if (bd) bd.classList.remove('open');
  }

  async function saveConnectDrawerAndRefresh() {
    if ($('cfgRepoRoot')) state.vcs.repoRoot = $('cfgRepoRoot').value.trim();
    if ($('cfgBoardPath')) state.vcs.boardPath = $('cfgBoardPath').value.trim();
    if ($('cfgOwner')) state.vcs.owner = $('cfgOwner').value.trim() || 'human:engineer';
    if ($('cfgThemeMode')) {
      const mode = $('cfgThemeMode').value;
      if (mode === 'auto') {
        applyTheme(detectSystemTheme(), 'auto');
        refreshHostThemeIfAuto();
      } else {
        applyTheme(mode, 'manual');
      }
    }
    persistVcsInputs();
    closeConnectDrawer();
    AppStore.refresh();
    if (state.vcs.repoRoot) {
      await vcsRefreshAll({ silent: false });
    }
  }

  function bindShellChrome() {
    // Rail workspace navigation
    const rail = $('edsRail');
    if (rail) {
      rail.querySelectorAll('.eds-rail-item[data-ws]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const ws = btn.getAttribute('data-ws');
          if (ws) Router.navigate(ws);
        });
      });
    }

    // Keyboard shortcuts 1-5 to switch workspaces (skip when typing inside inputs)
    document.addEventListener('keydown', (ev) => {
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
      const tag = ev.target && ev.target.tagName ? ev.target.tagName.toUpperCase() : '';
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || (ev.target && ev.target.isContentEditable)) {
        return;
      }
      if (ev.key === 'Escape') {
        closeConnectDrawer();
        return;
      }
      const idx = Number(ev.key) - 1;
      if (Number.isInteger(idx) && idx >= 0 && idx < WS_ORDER.length) {
        ev.preventDefault();
        Router.navigate(WS_ORDER[idx]);
      }
    });

    // Inspector collapse / expand
    if ($('btnInspectorCollapse')) {
      $('btnInspectorCollapse').addEventListener('click', () => setInspectorCollapsed(true));
    }
    if ($('btnInspectorExpand')) {
      $('btnInspectorExpand').addEventListener('click', () => setInspectorCollapsed(false));
    }

    // Connect Project drawer triggers
    if ($('ctxProjectBtn')) $('ctxProjectBtn').addEventListener('click', openConnectDrawer);
    if ($('btnOpenSettings')) $('btnOpenSettings').addEventListener('click', openConnectDrawer);
    if ($('btnCloseConnectDrawer')) $('btnCloseConnectDrawer').addEventListener('click', closeConnectDrawer);
    if ($('btnCancelConnectDrawer')) $('btnCancelConnectDrawer').addEventListener('click', closeConnectDrawer);
    if ($('edsConnectBackdrop')) {
      $('edsConnectBackdrop').addEventListener('click', (ev) => {
        if (ev.target === $('edsConnectBackdrop')) closeConnectDrawer();
      });
    }
    if ($('btnSaveConnectDrawer')) {
      $('btnSaveConnectDrawer').addEventListener('click', saveConnectDrawerAndRefresh);
    }
    if ($('btnDrawerInitRepo')) {
      $('btnDrawerInitRepo').addEventListener('click', async () => {
        if ($('cfgRepoRoot')) state.vcs.repoRoot = $('cfgRepoRoot').value.trim();
        if ($('cfgBoardPath')) state.vcs.boardPath = $('cfgBoardPath').value.trim();
        if ($('cfgOwner')) state.vcs.owner = $('cfgOwner').value.trim() || 'human:engineer';
        persistVcsInputs();
        closeConnectDrawer();
        await vcsInitRepo();
      });
    }

    // Live ContextBar + Inspector + Toolbar reactivity
    Bus.on('context', (ctx) => {
      renderContextBar(ctx);
      Router.updateToolbar();
      Router.updateBadges();
      Router.renderInspector();
    });
    Bus.on('select', () => {
      Router.renderInspector();
    });

    window.addEventListener('resize', syncInspectorCollapseState);
    syncInspectorCollapseState();
  }
