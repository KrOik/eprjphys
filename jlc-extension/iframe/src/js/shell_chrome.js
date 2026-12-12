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
        ? ((c.project.managed ? '已自动绑定当前工程：' : '已连接工程：') + (c.project.name || '当前 PCB'))
        : '读取 PCB 后自动绑定工程。';
    }

    const boardEl = $('boardInfo');
    if (boardEl) {
      if (c.board.loaded && state.boardSummary) {
        const s = state.boardSummary;
        const layersCount = Array.isArray(s.layers)
          ? s.layers.length
          : ((s.counts && s.counts.copper_layers) || s.copper_layer_count || 0);
        const layerPart = layersCount ? (' · ' + layersCount + '层') : '';
        boardEl.textContent = (c.board.displayName || 'PCB') + layerPart;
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
      const gitRev = state.gitRevision || (state.vcs && state.vcs.gitRevision) || null;
      const br = (gitRev && gitRev.branch) || c.revision.branch || '';
      const sha = (gitRev && gitRev.short_commit) || (c.revision.sha ? c.revision.sha.slice(0, 7) : '');
      const isDirty = Boolean((gitRev && gitRev.dirty) || c.revision.dirty);
      const dot = isDirty ? '<span class="eds-dirty-dot" title="当前分支有未提交改动"></span>' : '';
      if (gitRev && gitRev.display) {
        revEl.innerHTML = '<span class="mono">' + escapeHtml(gitRev.display) + '</span>';
      } else if (br || sha) {
        revEl.innerHTML = '<span class="mono">' + escapeHtml((br || 'HEAD') + (sha ? (' @' + sha) : '') + (isDirty ? '*' : '')) + '</span>';
      } else {
        revEl.innerHTML = '<span class="mono">HEAD (未提交)</span>' + dot;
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

    const staleEl = $('ctxStaleChip');
    if (staleEl) {
      if (state.boardDirty) {
        staleEl.style.display = '';
        staleEl.textContent = '⚠ 画布已变更';
        staleEl.title = c.freshness.stale || '画布已修改，请重新同步并检查';
      } else {
        staleEl.style.display = 'none';
      }
    }
  }

  function openConnectDrawer() {
    const bd = $('edsConnectBackdrop');
    if (!bd) return;
    if ($('cfgRepoRoot')) $('cfgRepoRoot').value = state.vcs.repoRoot || '';
    if ($('cfgBoardPath')) $('cfgBoardPath').value = state.vcs.boardPath || state.filename || '';
    if ($('cfgOwner')) $('cfgOwner').value = state.vcs.owner || state.defaultOwner || 'human:engineer';
    if ($('cfgThemeMode')) $('cfgThemeMode').value = currentThemeMode || 'auto';
    if ($('cfgAutoAnalyze')) $('cfgAutoAnalyze').checked = Boolean(state.autoAnalyzeOnLoad);
    if ($('cfgWorkspaceModeHint')) {
      $('cfgWorkspaceModeHint').textContent = state.vcs.workspaceManaged
        ? ('已自动绑定到 ' + (state.vcs.projectName || '当前 PCB'))
        : (state.vcs.managedRepoRoot
            ? '当前正在使用手动自定义目录（仅对当前工程生效）。'
            : (state.workspaceError || '读取 PCB 后自动绑定工程。'));
    }
    if ($('btnRestoreAutoWorkspace')) {
      $('btnRestoreAutoWorkspace').style.display =
        (!state.vcs.workspaceManaged && state.vcs.managedRepoRoot) ? '' : 'none';
    }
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
    const prevRepo = state.vcs.repoRoot;
    const prevBoard = state.vcs.boardPath;
    const prevOwner = state.vcs.owner;
    if ($('cfgRepoRoot')) state.vcs.repoRoot = $('cfgRepoRoot').value.trim();
    if ($('cfgBoardPath')) state.vcs.boardPath = $('cfgBoardPath').value.trim();
    if ($('cfgOwner')) {
      const nextOwner = $('cfgOwner').value.trim() || state.defaultOwner || 'human:engineer';
      if (nextOwner !== prevOwner) state.ownerCustomized = true;
      state.vcs.owner = nextOwner;
    }
    if ($('cfgThemeMode')) {
      const mode = $('cfgThemeMode').value;
      if (mode === 'auto') {
        applyTheme(detectSystemTheme(), 'auto');
        refreshHostThemeIfAuto();
      } else {
        applyTheme(mode, 'manual');
      }
    }
    if ($('cfgAutoAnalyze')) {
      state.autoAnalyzeOnLoad = Boolean($('cfgAutoAnalyze').checked);
      try {
        window.localStorage.setItem(AUTO_ANALYZE_STORAGE_KEY, state.autoAnalyzeOnLoad ? '1' : '0');
      } catch (_e) {
        // Ignore storage access errors
      }
    }
    const pathChanged = state.vcs.repoRoot !== prevRepo || state.vcs.boardPath !== prevBoard;
    const matchesManaged = Boolean(
      state.vcs.managedRepoRoot &&
      state.vcs.repoRoot === state.vcs.managedRepoRoot &&
      (!state.vcs.managedBoardPath || state.vcs.boardPath === state.vcs.managedBoardPath)
    );
    persistVcsInputs({ explicitOverride: pathChanged && !matchesManaged });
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
          if (typeof GndWorkbench !== 'undefined' && GndWorkbench && GndWorkbench.isOpen()) {
            GndWorkbench.close();
          }
          if (ws) Router.navigate(ws);
        });
      });
    }

    // Esc closes the connect drawer even while focus is inside one of its inputs;
    // Alt+1..5 switches workspaces, Alt+6 opens the independent GND return workbench.
    document.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') {
        const backdrop = $('edsConnectBackdrop');
        if (backdrop && backdrop.classList.contains('open')) {
          ev.preventDefault();
          closeConnectDrawer();
        }
        return;
      }
      if (!ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey) return;
      const m = /^Digit([1-9])$/.exec(ev.code || '');
      if (!m) return;
      const idx = Number(m[1]) - 1;
      if (idx < WS_ORDER.length) {
        ev.preventDefault();
        if (typeof GndWorkbench !== 'undefined' && GndWorkbench && GndWorkbench.isOpen()) {
          GndWorkbench.close();
        }
        Router.navigate(WS_ORDER[idx]);
      } else if (idx === WS_ORDER.length && typeof GndWorkbench !== 'undefined' && GndWorkbench) {
        ev.preventDefault();
        GndWorkbench.open();
      } else if (idx === WS_ORDER.length + 1) {
        ev.preventDefault();
        TopologyWorkbench.open('shortcut');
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
    if ($('btnRestoreAutoWorkspace')) {
      $('btnRestoreAutoWorkspace').addEventListener('click', async () => {
        closeConnectDrawer();
        if (typeof restoreAutoWorkspace === 'function') {
          await restoreAutoWorkspace();
        }
      });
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
